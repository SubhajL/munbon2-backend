import { createHash } from 'crypto';
import * as net from 'net';
import * as tls from 'tls';
import type jwt from 'jsonwebtoken';

const BLACKLIST_NS = ['token', 'blacklist'].join(':');
const RESP_INT_PATTERN = /^-?\d+$/;

export class RevocationStoreError extends Error {
  constructor(message = 'token revocation store is unavailable') {
    super(message);
    this.name = 'RevocationStoreError';
  }
}

export interface TokenRevocationStore {
  isRevoked(rawJwt: string, payload: jwt.JwtPayload): Promise<boolean>;
  ping?(): Promise<void>;
  close?(): Promise<void> | void;
}

export type ParsedRedisEndpoint = {
  readonly tls: boolean;
  readonly host: string;
  readonly port: number;
  readonly db: number;
  readonly username: string;
  readonly authPass: string;
};

function sha256Hex(value: string): string {
  return createHash('sha256').update(value, 'utf8').digest('hex');
}

function isNonBlankString(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

/**
 * Matches services/scheduler/src/core/auth.py:token_revocation_key byte-for-byte.
 * Never trims jti or iss before hashing; never embeds raw tokens or raw jtis.
 */
export function tokenRevocationKey(
  rawJwt: string,
  payload: { readonly jti?: unknown; readonly iss?: unknown },
): string {
  if (isNonBlankString(payload.jti)) {
    const issuerPart = typeof payload.iss === 'string' ? payload.iss : '';
    return `${BLACKLIST_NS}:jti:${sha256Hex(`${issuerPart}\x00${payload.jti}`)}`;
  }
  return `${BLACKLIST_NS}:sha256:${sha256Hex(rawJwt)}`;
}

export function userRevocationKey(issuer: unknown, subject: string): string {
  const issuerPart = typeof issuer === 'string' ? issuer : '';
  return `${BLACKLIST_NS}:user:${sha256Hex(`${issuerPart}\x00${subject}`)}`;
}

export function parseRedisUrl(rawUrl: string): ParsedRedisEndpoint {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error('Invalid REVOCATION_REDIS_URL format');
  }
  if (parsed.protocol !== 'redis:' && parsed.protocol !== 'rediss:') {
    throw new Error('REVOCATION_REDIS_URL must use redis:// or rediss://');
  }
  if (!parsed.hostname) {
    throw new Error('REVOCATION_REDIS_URL must specify a host');
  }
  const port = parsed.port === '' ? 6379 : Number(parsed.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('REVOCATION_REDIS_URL specifies an invalid port');
  }
  let db = 0;
  if (parsed.pathname !== '' && parsed.pathname !== '/') {
    const match = /^\/(\d+)$/.exec(parsed.pathname);
    if (!match) {
      throw new Error('REVOCATION_REDIS_URL must specify a non-negative integer DB path');
    }
    db = Number(match[1]);
  }
  let username = '';
  let authPass = '';
  try {
    username = parsed.username ? decodeURIComponent(parsed.username) : '';
    authPass = parsed.password ? decodeURIComponent(parsed.password) : '';
  } catch {
    throw new Error('REVOCATION_REDIS_URL contains invalid percent-encoded credentials');
  }
  return {
    tls: parsed.protocol === 'rediss:',
    host: parsed.hostname.replace(/^\[|\]$/g, ''),
    port,
    db,
    username,
    authPass,
  };
}

function encodeRespCommand(args: readonly string[]): Buffer {
  const parts: Buffer[] = [Buffer.from(`*${args.length}\r\n`, 'utf8')];
  for (const arg of args) {
    const body = Buffer.from(arg, 'utf8');
    parts.push(Buffer.from(`$${body.length}\r\n`, 'utf8'), body, Buffer.from('\r\n', 'utf8'));
  }
  return Buffer.concat(parts);
}

type RespValue =
  | { readonly kind: 'simple'; readonly value: string }
  | { readonly kind: 'error'; readonly value: string }
  | { readonly kind: 'integer'; readonly value: number }
  | { readonly kind: 'bulk'; readonly value: string | null }
  | { readonly kind: 'array'; readonly value: RespValue[] | null };

function parseRespInt(header: string): number {
  if (!RESP_INT_PATTERN.test(header)) {
    throw new RevocationStoreError('token revocation store is unavailable');
  }
  const num = Number(header);
  if (!Number.isSafeInteger(num)) {
    throw new RevocationStoreError('token revocation store is unavailable');
  }
  return num;
}

function parseRespValue(
  buf: Buffer,
  offset: number,
): { value: RespValue; nextOffset: number } | null {
  if (offset >= buf.length) return null;
  const prefix = String.fromCharCode(buf[offset]!);
  const lineEnd = buf.indexOf('\r\n', offset + 1);
  if (lineEnd === -1) return null;
  const header = buf.subarray(offset + 1, lineEnd).toString('utf8');

  if (prefix === '+') {
    return { value: { kind: 'simple', value: header }, nextOffset: lineEnd + 2 };
  }
  if (prefix === '-') {
    return { value: { kind: 'error', value: header }, nextOffset: lineEnd + 2 };
  }
  if (prefix === ':') {
    return { value: { kind: 'integer', value: parseRespInt(header) }, nextOffset: lineEnd + 2 };
  }
  if (prefix === '$') {
    const len = parseRespInt(header);
    if (len < -1) {
      throw new RevocationStoreError('token revocation store is unavailable');
    }
    if (len === -1) {
      return { value: { kind: 'bulk', value: null }, nextOffset: lineEnd + 2 };
    }
    const dataStart = lineEnd + 2;
    const dataEnd = dataStart + len;
    if (dataEnd + 2 > buf.length) return null;
    if (buf[dataEnd] !== 0x0d || buf[dataEnd + 1] !== 0x0a) {
      throw new RevocationStoreError('token revocation store is unavailable');
    }
    return {
      value: { kind: 'bulk', value: buf.subarray(dataStart, dataEnd).toString('utf8') },
      nextOffset: dataEnd + 2,
    };
  }
  if (prefix === '*') {
    const count = parseRespInt(header);
    if (count < -1) {
      throw new RevocationStoreError('token revocation store is unavailable');
    }
    if (count === -1) {
      return { value: { kind: 'array', value: null }, nextOffset: lineEnd + 2 };
    }
    let cursor = lineEnd + 2;
    const items: RespValue[] = [];
    for (let i = 0; i < count; i += 1) {
      const item = parseRespValue(buf, cursor);
      if (!item) return null;
      items.push(item.value);
      cursor = item.nextOffset;
    }
    return { value: { kind: 'array', value: items }, nextOffset: cursor };
  }
  throw new RevocationStoreError('token revocation store is unavailable');
}

export class RedisRevocationStore implements TokenRevocationStore {
  public readonly endpoint: ParsedRedisEndpoint;
  private readonly activeSockets = new Set<net.Socket>();
  private closed = false;

  constructor(
    rawUrl: string,
    private readonly timeoutMs = 2_000,
  ) {
    this.endpoint = parseRedisUrl(rawUrl);
  }

  private buildPrefixCommands(): string[][] {
    const commands: string[][] = [];
    if (this.endpoint.authPass !== '' || this.endpoint.username !== '') {
      if (this.endpoint.username === '' || this.endpoint.username === 'default') {
        commands.push(['AUTH', this.endpoint.authPass]);
      } else {
        commands.push(['AUTH', this.endpoint.username, this.endpoint.authPass]);
      }
    }
    if (this.endpoint.db !== 0) {
      commands.push(['SELECT', String(this.endpoint.db)]);
    }
    return commands;
  }

  private assertPrefixOk(replies: readonly RespValue[], prefixCount: number): void {
    for (let i = 0; i < prefixCount; i += 1) {
      const reply = replies[i];
      if (!reply || reply.kind !== 'simple' || reply.value !== 'OK') {
        throw new RevocationStoreError('token revocation store is unavailable');
      }
    }
  }

  async ping(): Promise<void> {
    if (this.closed) {
      throw new RevocationStoreError('token revocation store is unavailable');
    }
    const commands = this.buildPrefixCommands();
    const pingIndex = commands.length;
    commands.push(['PING']);
    const replies = await this.executePipeline(commands);
    this.assertPrefixOk(replies, pingIndex);
    const pongReply = replies[pingIndex];
    if (
      !pongReply ||
      (pongReply.kind !== 'simple' && pongReply.kind !== 'bulk') ||
      pongReply.value !== 'PONG'
    ) {
      throw new RevocationStoreError('token revocation store is unavailable');
    }
  }

  async isRevoked(rawJwt: string, payload: jwt.JwtPayload): Promise<boolean> {
    if (this.closed) {
      throw new RevocationStoreError('token revocation store is unavailable');
    }
    const commands = this.buildPrefixCommands();
    const prefixCount = commands.length;

    const hashedKey = tokenRevocationKey(rawJwt, payload);
    const legacyKey = `${BLACKLIST_NS}:${rawJwt}`;
    const existsIndex = commands.length;
    commands.push(['EXISTS', hashedKey, legacyKey]);

    let cutoffIndex: number | null = null;
    if (isNonBlankString(payload.sub)) {
      cutoffIndex = commands.length;
      commands.push(['GET', userRevocationKey(payload.iss, payload.sub)]);
    }

    const replies = await this.executePipeline(commands);
    this.assertPrefixOk(replies, prefixCount);
    const existsReply = replies[existsIndex];
    if (!existsReply || existsReply.kind !== 'integer') {
      throw new RevocationStoreError('token revocation store is unavailable');
    }
    if (existsReply.value > 0) {
      return true;
    }
    if (cutoffIndex !== null) {
      const cutoffReply = replies[cutoffIndex];
      if (!cutoffReply || cutoffReply.kind !== 'bulk') {
        throw new RevocationStoreError('token revocation store is unavailable');
      }
      if (cutoffReply.value !== null) {
        const cutoffSec = Number(cutoffReply.value);
        if (
          Number.isFinite(cutoffSec) &&
          (typeof payload.iat !== 'number' || payload.iat <= cutoffSec)
        ) {
          return true;
        }
      }
    }
    return false;
  }

  async close(): Promise<void> {
    this.closed = true;
    for (const socket of this.activeSockets) {
      socket.destroy();
    }
    this.activeSockets.clear();
  }

  private executePipeline(commands: readonly string[][]): Promise<RespValue[]> {
    const wirePayload = Buffer.concat(commands.map(encodeRespCommand));
    const expectedCount = commands.length;

    return new Promise<RespValue[]>((resolve, reject) => {
      let settled = false;
      let recvBuf = Buffer.alloc(0);

      const socket: net.Socket = this.endpoint.tls
        ? tls.connect({
            host: this.endpoint.host,
            port: this.endpoint.port,
            ...(net.isIP(this.endpoint.host) === 0 ? { servername: this.endpoint.host } : {}),
          })
        : net.createConnection({
            host: this.endpoint.host,
            port: this.endpoint.port,
          });

      this.activeSockets.add(socket);

      const finish = (err?: Error, replies?: RespValue[]): void => {
        if (settled) return;
        settled = true;
        clearTimeout(deadlineTimer);
        this.activeSockets.delete(socket);
        socket.removeAllListeners();
        socket.on('error', () => undefined);
        socket.destroy();
        if (err) {
          reject(err);
        } else {
          resolve(replies ?? []);
        }
      };

      const deadlineTimer = setTimeout(() => {
        finish(new RevocationStoreError('token revocation store is unavailable'));
      }, this.timeoutMs);

      const connectEvent = this.endpoint.tls ? 'secureConnect' : 'connect';
      socket.once(connectEvent, () => {
        if (!settled) {
          socket.write(wirePayload);
        }
      });

      socket.on('data', (chunk: Buffer) => {
        if (settled) return;
        recvBuf = Buffer.concat([recvBuf, chunk]);
        try {
          const replies: RespValue[] = [];
          let cursor = 0;
          while (replies.length < expectedCount) {
            const parsed = parseRespValue(recvBuf, cursor);
            if (!parsed) break;
            if (parsed.value.kind === 'error') {
              finish(new RevocationStoreError('token revocation store is unavailable'));
              return;
            }
            replies.push(parsed.value);
            cursor = parsed.nextOffset;
          }
          if (replies.length === expectedCount) {
            finish(undefined, replies);
          }
        } catch {
          finish(new RevocationStoreError('token revocation store is unavailable'));
        }
      });

      socket.once('error', () => {
        finish(new RevocationStoreError('token revocation store is unavailable'));
      });
      socket.once('close', () => {
        finish(new RevocationStoreError('token revocation store is unavailable'));
      });
    });
  }
}
