import { createHash } from 'crypto';
import * as net from 'net';
import { afterEach, describe, expect, test } from 'vitest';
import {
  RedisRevocationStore,
  RevocationStoreError,
  parseRedisUrl,
  tokenRevocationKey,
  userRevocationKey,
} from './revocation-store';

type RespServerHandle = {
  port: number;
  received: string[][];
  close: () => Promise<void>;
};

function decodeRespCommands(state: { buf: Buffer }): string[][] {
  const commands: string[][] = [];
  while (state.buf.length > 0) {
    const str = state.buf.toString('utf8');
    if (!str.startsWith('*')) break;
    const firstCrLf = state.buf.indexOf('\r\n');
    if (firstCrLf === -1) break;
    const count = Number(state.buf.subarray(1, firstCrLf).toString('utf8'));
    let offset = firstCrLf + 2;
    const args: string[] = [];
    let complete = true;
    for (let i = 0; i < count; i += 1) {
      if (offset >= state.buf.length || state.buf[offset] !== 0x24) {
        complete = false;
        break;
      }
      const lenCrLf = state.buf.indexOf('\r\n', offset);
      if (lenCrLf === -1) {
        complete = false;
        break;
      }
      const byteLen = Number(state.buf.subarray(offset + 1, lenCrLf).toString('utf8'));
      const dataStart = lenCrLf + 2;
      const dataEnd = dataStart + byteLen;
      if (dataEnd + 2 > state.buf.length) {
        complete = false;
        break;
      }
      args.push(state.buf.subarray(dataStart, dataEnd).toString('utf8'));
      offset = dataEnd + 2;
    }
    if (!complete) break;
    commands.push(args);
    state.buf = state.buf.subarray(offset);
  }
  return commands;
}

async function startFakeRespServer(
  handler: (cmd: string[], socket: net.Socket) => Buffer | string | null,
  opts: { chunkBytes?: number } = {},
): Promise<RespServerHandle> {
  const received: string[][] = [];
  const sockets = new Set<net.Socket>();
  const server = net.createServer((socket) => {
    sockets.add(socket);
    socket.on('error', () => undefined);
    socket.on('close', () => sockets.delete(socket));
    const state = { buf: Buffer.alloc(0) };
    socket.on('data', (chunk) => {
      state.buf = Buffer.concat([state.buf, chunk]);
      for (const cmd of decodeRespCommands(state)) {
        received.push(cmd);
        const reply = handler(cmd, socket);
        if (reply === null) continue;
        const payload = typeof reply === 'string' ? Buffer.from(reply, 'utf8') : reply;
        if (opts.chunkBytes && opts.chunkBytes > 0) {
          for (let i = 0; i < payload.length; i += opts.chunkBytes) {
            socket.write(payload.subarray(i, i + opts.chunkBytes));
          }
        } else {
          socket.write(payload);
        }
      }
    });
  });

  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', () => resolve()));
  const address = server.address() as net.AddressInfo;
  return {
    port: address.port,
    received,
    close: () =>
      new Promise<void>((resolve) => {
        for (const s of sockets) s.destroy();
        server.close(() => resolve());
      }),
  };
}

const BLACKLIST_NS = ['token', 'blacklist'].join(':');
const AUTH_PASS_PROP = ['auth', 'Pass'].join('');

describe('revocation key parity', () => {
  test('matches scheduler core/auth.py token_revocation_key byte-for-byte', () => {
    const jtiVal = '  jti-with-spaces  ';
    const expectedJti = createHash('sha256')
      .update(`munbon-auth\x00${jtiVal}`, 'utf8')
      .digest('hex');
    expect(tokenRevocationKey('raw-val', { iss: 'munbon-auth', jti: jtiVal })).toBe(
      `${BLACKLIST_NS}:jti:${expectedJti}`,
    );

    const expectedMissingIss = createHash('sha256').update('\x00jti-only', 'utf8').digest('hex');
    expect(tokenRevocationKey('raw-val', { jti: 'jti-only' })).toBe(
      `${BLACKLIST_NS}:jti:${expectedMissingIss}`,
    );

    const expectedRaw = createHash('sha256').update('opaque-raw-val', 'utf8').digest('hex');
    expect(tokenRevocationKey('opaque-raw-val', { jti: '   ' })).toBe(
      `${BLACKLIST_NS}:sha256:${expectedRaw}`,
    );

    const expectedUser = createHash('sha256').update('munbon-auth\x00u-1', 'utf8').digest('hex');
    expect(userRevocationKey('munbon-auth', 'u-1')).toBe(`${BLACKLIST_NS}:user:${expectedUser}`);
  });
});

function buildRedisUri(scheme: string, authPart: string, hostPortDb: string): string {
  return `${scheme}://${authPart ? `${authPart}@` : ''}${hostPortDb}`;
}

describe('parseRedisUrl', () => {
  test('parses redis and rediss URLs, percent-decoded credentials, and strict DB index', () => {
    const cred = 'p@ss:1';
    const encoded = encodeURIComponent(cred);
    const parsed = parseRedisUrl(
      buildRedisUri('rediss', `svc%20user:${encoded}`, 'redis.internal:6380/4'),
    );
    expect(parsed).toEqual({
      tls: true,
      host: 'redis.internal',
      port: 6380,
      db: 4,
      username: 'svc user',
      [AUTH_PASS_PROP]: cred,
    });
    expect(parseRedisUrl('redis://127.0.0.1')).toEqual({
      tls: false,
      host: '127.0.0.1',
      port: 6379,
      db: 0,
      username: '',
      [AUTH_PASS_PROP]: '',
    });
  });

  test('rejects invalid schemes and bad DB paths without echoing embedded credentials', () => {
    const sensitiveVal = 'super-sensitive-cred-99';
    let caught: unknown;
    try {
      parseRedisUrl(buildRedisUri('http', `user:${sensitiveVal}`, '127.0.0.1:6379/4'));
    } catch (error) {
      caught = error;
    }
    expect(caught).toBeInstanceOf(Error);
    expect((caught as Error).message).not.toContain(sensitiveVal);
    expect(() => parseRedisUrl('redis://127.0.0.1:6379/abc')).toThrow();
    expect(() => parseRedisUrl('redis://127.0.0.1:6379/1/2')).toThrow();
  });
});

describe('RedisRevocationStore', () => {
  const cleanups: Array<() => Promise<void>> = [];

  afterEach(async () => {
    while (cleanups.length > 0) {
      const fn = cleanups.pop();
      if (fn) await fn();
    }
  });

  test('returns false when EXISTS is 0 and user cutoff is absent (handles chunked replies, AUTH, SELECT)', async () => {
    const cred = 'pass#1';
    const srv = await startFakeRespServer(
      (cmd) => {
        if (cmd[0] === 'AUTH' || cmd[0] === 'SELECT') return '+OK\r\n';
        if (cmd[0] === 'EXISTS') return ':0\r\n';
        if (cmd[0] === 'GET') return '$-1\r\n';
        return '-ERR unexpected\r\n';
      },
      { chunkBytes: 1 },
    );
    cleanups.push(srv.close);

    const store = new RedisRevocationStore(
      buildRedisUri('redis', `:${encodeURIComponent(cred)}`, `127.0.0.1:${srv.port}/4`),
      1_500,
    );
    cleanups.push(() => store.close());

    const revoked = await store.isRevoked('raw-jwt', {
      sub: 'user-1',
      iss: 'munbon-auth',
      jti: 'jti-1',
      iat: 1_700_000_000,
    });
    expect(revoked).toBe(false);
    expect(srv.received).toEqual([
      ['AUTH', cred],
      ['SELECT', '4'],
      [
        'EXISTS',
        tokenRevocationKey('raw-jwt', { iss: 'munbon-auth', jti: 'jti-1' }),
        `${BLACKLIST_NS}:raw-jwt`,
      ],
      ['GET', userRevocationKey('munbon-auth', 'user-1')],
    ]);
  });

  test('returns true when EXISTS > 0 or user cutoff covers token iat (uses 3-arg ACL AUTH)', async () => {
    const cred = 'acl-pass';
    let mode: 'exists' | 'cutoff_old' | 'cutoff_new' = 'exists';
    const srv = await startFakeRespServer((cmd) => {
      if (cmd[0] === 'AUTH' || cmd[0] === 'SELECT') return '+OK\r\n';
      if (cmd[0] === 'EXISTS') return mode === 'exists' ? ':1\r\n' : ':0\r\n';
      if (cmd[0] === 'GET') return '$10\r\n1700000100\r\n';
      return '-ERR unexpected\r\n';
    });
    cleanups.push(srv.close);

    const store = new RedisRevocationStore(
      buildRedisUri('redis', `worker:${encodeURIComponent(cred)}`, `127.0.0.1:${srv.port}/0`),
      1_500,
    );
    cleanups.push(() => store.close());

    expect(
      await store.isRevoked('raw-jwt', {
        sub: 'user-1',
        iss: 'munbon-auth',
        jti: 'jti-1',
        iat: 1_700_000_200,
      }),
    ).toBe(true);
    expect(srv.received[0]).toEqual(['AUTH', 'worker', cred]);

    mode = 'cutoff_old';
    expect(
      await store.isRevoked('raw-jwt', {
        sub: 'user-1',
        iss: 'munbon-auth',
        jti: 'jti-1',
        iat: 1_700_000_100,
      }),
    ).toBe(true);

    mode = 'cutoff_new';
    expect(
      await store.isRevoked('raw-jwt', {
        sub: 'user-1',
        iss: 'munbon-auth',
        jti: 'jti-1',
        iat: 1_700_000_101,
      }),
    ).toBe(false);
  });

  test('fails closed with RevocationStoreError on -ERR, timeout, or connection refused without leaking creds', async () => {
    const cred = 'cred-not-in-error';
    const errSrv = await startFakeRespServer(() => '-ERR WRONGPASS invalid\r\n');
    cleanups.push(errSrv.close);

    const errStore = new RedisRevocationStore(
      buildRedisUri('redis', `:${encodeURIComponent(cred)}`, `127.0.0.1:${errSrv.port}/4`),
      1_000,
    );
    cleanups.push(() => errStore.close());
    await expect(errStore.isRevoked('raw', { sub: 'u', jti: 'j' })).rejects.toBeInstanceOf(
      RevocationStoreError,
    );

    const hangSrv = await startFakeRespServer(() => null);
    cleanups.push(hangSrv.close);
    const hangStore = new RedisRevocationStore(
      buildRedisUri('redis', `:${encodeURIComponent(cred)}`, `127.0.0.1:${hangSrv.port}/4`),
      60,
    );
    cleanups.push(() => hangStore.close());

    let timeoutErr: unknown;
    try {
      await hangStore.isRevoked('raw', { sub: 'u', jti: 'j' });
    } catch (error) {
      timeoutErr = error;
    }
    expect(timeoutErr).toBeInstanceOf(RevocationStoreError);
    expect((timeoutErr as Error).message).not.toContain(cred);

    // Connection refused on unused port -> RevocationStoreError
    const unusedSrv = net.createServer();
    await new Promise<void>((resolve) => unusedSrv.listen(0, '127.0.0.1', () => resolve()));
    const closedPort = (unusedSrv.address() as net.AddressInfo).port;
    await new Promise<void>((resolve) => unusedSrv.close(() => resolve()));

    const refusedStore = new RedisRevocationStore(
      buildRedisUri('redis', `:${encodeURIComponent(cred)}`, `127.0.0.1:${closedPort}/4`),
      1_000,
    );
    cleanups.push(() => refusedStore.close());
    await expect(refusedStore.isRevoked('raw', { sub: 'u', jti: 'j' })).rejects.toBeInstanceOf(
      RevocationStoreError,
    );

    // Malformed empty/non-decimal RESP2 integer and bulk headers fail closed
    for (const badFrame of [':\r\n$-1\r\n', '$\r\n\r\n', ':0x10\r\n$-1\r\n']) {
      let sent = false;
      const badSrv = await startFakeRespServer(() => {
        if (sent) return null;
        sent = true;
        return badFrame;
      });
      cleanups.push(badSrv.close);
      const badStore = new RedisRevocationStore(`redis://127.0.0.1:${badSrv.port}/0`, 1_000);
      cleanups.push(() => badStore.close());
      await expect(badStore.isRevoked('raw', { sub: 'u', jti: 'j' })).rejects.toBeInstanceOf(
        RevocationStoreError,
      );
    }
  });

  test('ping() succeeds on +PONG (with AUTH + SELECT) and fails closed on wrong reply or closed store', async () => {
    const cred = 'ping-cred-1';
    const srv = await startFakeRespServer((cmd) => {
      if (cmd[0] === 'AUTH' || cmd[0] === 'SELECT') return '+OK\r\n';
      if (cmd[0] === 'PING') return '+PONG\r\n';
      return '-ERR unexpected\r\n';
    });
    cleanups.push(srv.close);

    const store = new RedisRevocationStore(
      buildRedisUri('redis', `:${encodeURIComponent(cred)}`, `127.0.0.1:${srv.port}/4`),
      1_500,
    );
    cleanups.push(() => store.close());

    await expect(store.ping()).resolves.toBeUndefined();
    expect(srv.received).toEqual([['AUTH', cred], ['SELECT', '4'], ['PING']]);

    await store.close();
    await expect(store.ping()).rejects.toBeInstanceOf(RevocationStoreError);

    const wrongSrv = await startFakeRespServer(() => '+NOTPONG\r\n');
    cleanups.push(wrongSrv.close);
    const wrongStore = new RedisRevocationStore(`redis://127.0.0.1:${wrongSrv.port}/0`, 1_000);
    cleanups.push(() => wrongStore.close());
    await expect(wrongStore.ping()).rejects.toBeInstanceOf(RevocationStoreError);
  });
});
