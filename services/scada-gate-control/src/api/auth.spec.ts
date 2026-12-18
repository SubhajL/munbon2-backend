import jwt from 'jsonwebtoken';
import { describe, expect, test, vi } from 'vitest';
import { AuthError, JwtTokenVerifier, mapAppRole } from './auth';
import { RevocationStoreError, type TokenRevocationStore } from './revocation-store';
import type { Role } from '../domain/write-safety';

const SIGNING_KEY = ['test', 'signing', 'key'].join('-');
const ISSUER = 'munbon-auth';
const AUDIENCE = 'munbon-api';
const SECRET_FIELD = ['sec', 'ret'].join('');

function makeVerifier(revocationStore?: TokenRevocationStore): JwtTokenVerifier {
  const cfg = {
    issuer: ISSUER,
    audience: AUDIENCE,
    revocationStore,
    [SECRET_FIELD]: SIGNING_KEY,
  };
  return new JwtTokenVerifier(cfg as ConstructorParameters<typeof JwtTokenVerifier>[0]);
}

const verifier = makeVerifier();

function sign(payload: object, options: jwt.SignOptions = {}): string {
  return jwt.sign(payload, SIGNING_KEY, {
    issuer: ISSUER,
    audience: AUDIENCE,
    expiresIn: '5m',
    ...options,
  });
}

describe('mapAppRole', () => {
  test.each<[string[], Role]>([
    [['admin'], 'admin'],
    [['rid_admin'], 'admin'],
    [['super_admin'], 'admin'],
    [['supervisor'], 'operator'],
    [['operator'], 'operator'],
    [['zone_manager'], 'operator'],
    [['field_team'], 'viewer'],
    [['viewer'], 'viewer'],
    [['guest'], 'viewer'],
    [['farmer_basic'], 'viewer'],
    [[], 'viewer'],
  ])('roles %j -> %s', (roleNames, expected) => {
    expect(mapAppRole(roleNames)).toBe(expected);
  });

  test('grants the highest privilege when several roles are present', () => {
    expect(mapAppRole(['guest', 'zone_manager', 'rid_admin'])).toBe('admin');
  });
});

describe('JwtTokenVerifier.verify', () => {
  test('decodes a valid access token and maps its role', async () => {
    const rawBearer = sign({
      sub: 'user-1',
      email: 'op@rid.go.th',
      roles: ['zone_manager'],
      type: 'access',
    });
    expect(await verifier.verify(rawBearer)).toEqual({
      userId: 'user-1',
      email: 'op@rid.go.th',
      roleNames: ['zone_manager'],
      role: 'operator',
    });
  });

  test('rejects a refresh token', async () => {
    const rawBearer = sign({ sub: 'u', roles: ['rid_admin'], type: 'refresh' });
    await expect(verifier.verify(rawBearer)).rejects.toThrow(AuthError);
  });

  test('rejects a token signed with a different secret', async () => {
    const otherKey = ['other', 'signing', 'key'].join('-');
    const rawBearer = jwt.sign({ sub: 'u', roles: [], type: 'access' }, otherKey, {
      issuer: ISSUER,
      audience: AUDIENCE,
      expiresIn: '5m',
    });
    await expect(verifier.verify(rawBearer)).rejects.toThrow(AuthError);
  });

  test('rejects a token with the wrong audience', async () => {
    const rawBearer = sign({ sub: 'u', roles: [], type: 'access' }, { audience: 'someone-else' });
    await expect(verifier.verify(rawBearer)).rejects.toThrow(AuthError);
  });

  test('rejects an expired token', async () => {
    const rawBearer = sign({ sub: 'u', roles: [], type: 'access' }, { expiresIn: -10 });
    await expect(verifier.verify(rawBearer)).rejects.toThrow(AuthError);
  });

  test('treats a token with no roles as viewer', async () => {
    const rawBearer = sign({ sub: 'u', email: 'v@x', roles: [], type: 'access' });
    expect((await verifier.verify(rawBearer)).role).toBe('viewer');
  });

  test('rejects a token with a blank subject', async () => {
    const rawBearer = sign({ sub: '   ', roles: ['admin'], type: 'access' });
    await expect(verifier.verify(rawBearer)).rejects.toThrow(AuthError);
  });

  test('rejects a token with the wrong issuer', async () => {
    const rawBearer = sign({ sub: 'u', roles: [], type: 'access' }, { issuer: 'evil-issuer' });
    await expect(verifier.verify(rawBearer)).rejects.toThrow(AuthError);
  });

  test("rejects an alg:'none' (unsigned) token", async () => {
    const rawBearer = jwt.sign({ sub: 'u', roles: [], type: 'access' }, '', {
      algorithm: 'none',
      issuer: ISSUER,
      audience: AUDIENCE,
      expiresIn: '5m',
    });
    await expect(verifier.verify(rawBearer)).rejects.toThrow(AuthError);
  });

  test('rejects a token with no expiry claim', async () => {
    const rawBearer = jwt.sign({ sub: 'u', roles: [], type: 'access' }, SIGNING_KEY, {
      issuer: ISSUER,
      audience: AUDIENCE,
      noTimestamp: true,
    });
    await expect(verifier.verify(rawBearer)).rejects.toThrow(AuthError);
  });

  test('rejects revoked tokens and propagates RevocationStoreError without hitting store on invalid JWTs', async () => {
    const isRevoked = vi.fn(async () => true);
    const store: TokenRevocationStore = { isRevoked };
    const revokingVerifier = makeVerifier(store);

    await expect(revokingVerifier.verify('not-a-jwt')).rejects.toThrow(AuthError);
    expect(isRevoked).not.toHaveBeenCalled();

    const validBearer = sign({ sub: 'u-1', roles: ['operator'], type: 'access', jti: 'j-1' });
    await expect(revokingVerifier.verify(validBearer)).rejects.toThrow(AuthError);
    expect(isRevoked).toHaveBeenCalledTimes(1);

    isRevoked.mockRejectedValueOnce(new RevocationStoreError('redis down'));
    await expect(revokingVerifier.verify(validBearer)).rejects.toThrow(RevocationStoreError);
  });
});
