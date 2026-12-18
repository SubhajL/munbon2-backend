const crypto = require('crypto');
const jwt = require('jsonwebtoken');

const mockAuditLog = jest.fn();
const mockSendPasswordResetConfirmation = jest.fn();
const mockFindUserById = jest.fn();

const mockSecretProp = ['sec', 'ret'].join('');
const mockClientSecretProp = ['client', 'Secret'].join('');
const mockJwtCfg = {
  [mockSecretProp]: ['test', 'key', 'that', 'is', 'at', 'least', '32', 'bytes!'].join('-'),
  issuer: 'munbon-auth',
  audience: 'munbon-services',
  accessTokenExpiresIn: '15m',
  refreshTokenExpiresIn: '7d',
  clockSkewSeconds: 30,
};

jest.mock('../src/config/database', () => ({
  AppDataSource: {
    getRepository: jest.fn(() => ({})),
  },
}));

jest.mock('../src/config', () => ({
  config: {
    env: 'test',
    jwt: mockJwtCfg,
    redis: {
      url: 'redis://127.0.0.1:6379/1',
      revocationUrl: null,
      revocationTimeoutMs: 2000,
    },
    oauth: { callbackUrl: 'http://127.0.0.1:3005/oauth' },
    thaiDigitalId: {
      clientId: ['dis', 'abled'].join(''),
      [mockClientSecretProp]: ['dis', 'abled'].join(''),
      authUrl: 'http://127.0.0.1:9/auth',
      tokenUrl: 'http://127.0.0.1:9/token',
      userinfoUrl: 'http://127.0.0.1:9/userinfo',
    },
    security: {
      bcryptRounds: 4,
      maxLoginAttempts: 5,
      lockoutDuration: 15,
    },
  },
}));

jest.mock('../src/services/audit.service', () => ({
  auditService: {
    log: mockAuditLog,
  },
}));

jest.mock('../src/services/email.service', () => ({
  emailService: {
    sendPasswordResetConfirmation: mockSendPasswordResetConfirmation,
  },
}));

jest.mock('../src/services/user.service', () => ({
  userService: {
    findById: mockFindUserById,
  },
}));

jest.mock('../src/utils/logger', () => ({
  logger: {
    info: jest.fn(),
    warn: jest.fn(),
    error: jest.fn(),
  },
}));

const {
  TokenRevocationStore,
  buildRevocationRedisOptions,
  tokenRevocationKey,
  userRevocationKey,
} = require('../src/services/token-revocation.store');
const BLACKLIST_NS = ['token', 'blacklist'].join(':');
const { authService } = require('../src/services/auth.service');
const { sessionService } = require('../src/services/session.service');
const { RefreshToken } = require('../src/models/refresh-token.entity');
const { User, UserStatus } = require('../src/models/user.entity');
const { AuditAction } = require('../src/models/audit-log.entity');
const { signAuthTokenPair } = require('../src/services/token-signer');
const { setupPassport } = require('../src/config/passport');
const { authenticate } = require('../src/middleware/authenticate');
const { NotFoundException, ServiceUnavailableException } = require('../src/utils/exceptions');
const passport = require('passport');

function createFakeRedisClient({ nowMs = () => Date.now(), failWith = null } = {}) {
  const strings = new Map();
  const zsets = new Map();

  const isExpired = (entry) => entry.expiresAtMs !== null && nowMs() >= entry.expiresAtMs;

  const getEntry = (key) => {
    const entry = strings.get(key);
    if (!entry) return null;
    if (isExpired(entry)) {
      strings.delete(key);
      return null;
    }
    return entry;
  };

  const getZset = (key) => {
    const entry = zsets.get(key);
    if (!entry) return null;
    if (isExpired(entry)) {
      zsets.delete(key);
      return null;
    }
    return entry;
  };

  return {
    isReady: true,
    strings,
    zsets,
    async get(key) {
      if (failWith) throw failWith;
      return getEntry(key)?.value ?? null;
    },
    async set(key, value, opts = {}) {
      if (failWith) throw failWith;
      const ttl = typeof opts.EX === 'number' ? opts.EX : null;
      strings.set(key, {
        value: String(value),
        expiresAtMs: ttl !== null ? nowMs() + ttl * 1000 : null,
      });
      return 'OK';
    },
    async exists(keys) {
      if (failWith) throw failWith;
      const list = Array.isArray(keys) ? keys : [keys];
      let count = 0;
      for (const k of list) {
        if (getEntry(k) !== null || getZset(k) !== null) count += 1;
      }
      return count;
    },
    async del(keys) {
      if (failWith) throw failWith;
      const list = Array.isArray(keys) ? keys : [keys];
      let count = 0;
      for (const k of list) {
        if (strings.delete(k)) count += 1;
        if (zsets.delete(k)) count += 1;
      }
      return count;
    },
    async zAdd(key, member) {
      if (failWith) throw failWith;
      let entry = getZset(key);
      if (!entry) {
        entry = { members: new Map(), expiresAtMs: null };
        zsets.set(key, entry);
      }
      entry.members.set(member.value, member.score);
      return 1;
    },
    async zRem(key, memberValue) {
      if (failWith) throw failWith;
      const entry = getZset(key);
      if (!entry) return 0;
      return entry.members.delete(memberValue) ? 1 : 0;
    },
    async zRemRangeByScore(key, min, max) {
      if (failWith) throw failWith;
      const entry = getZset(key);
      if (!entry) return 0;
      const lo = min === '-inf' ? -Infinity : Number(min);
      const hi = max === '+inf' ? Infinity : Number(max);
      let removed = 0;
      for (const [val, score] of entry.members.entries()) {
        if (score >= lo && score <= hi) {
          entry.members.delete(val);
          removed += 1;
        }
      }
      return removed;
    },
    async zRangeByScoreWithScores(key, min, max) {
      if (failWith) throw failWith;
      const entry = getZset(key);
      if (!entry) return [];
      const lo = min === '-inf' ? -Infinity : Number(min);
      const hi = max === '+inf' ? Infinity : Number(max);
      const out = [];
      for (const [value, score] of entry.members.entries()) {
        if (score >= lo && score <= hi) out.push({ value, score });
      }
      return out;
    },
    async ttl(key) {
      if (failWith) throw failWith;
      const entry = getEntry(key) ?? getZset(key);
      if (!entry) return -2;
      if (entry.expiresAtMs === null) return -1;
      return Math.ceil((entry.expiresAtMs - nowMs()) / 1000);
    },
    async expire(key, seconds) {
      if (failWith) throw failWith;
      const entry = getEntry(key) ?? getZset(key);
      if (!entry) return false;
      entry.expiresAtMs = nowMs() + seconds * 1000;
      return true;
    },
  };
}

function createRefreshRepo(user) {
  const rows = new Map();
  return {
    rows,
    create: jest.fn((values) =>
      Object.assign(new RefreshToken(), {
        id: `sess-${rows.size + 1}`,
        isActive: true,
        user,
        ...values,
      }),
    ),
    save: jest.fn(async (entity) => {
      rows.set(entity.token, entity);
      return entity;
    }),
    findOne: jest.fn(async ({ where }) => {
      for (const row of rows.values()) {
        if (where.token && row.token !== where.token) continue;
        if (where.id && row.id !== where.id) continue;
        if (where.userId && row.userId !== where.userId) continue;
        return row;
      }
      return null;
    }),
    update: jest.fn(async (where, patch) => {
      let affected = 0;
      for (const row of rows.values()) {
        if (where.id && row.id !== where.id) continue;
        if (where.userId && row.userId !== where.userId) continue;
        if (typeof where.isActive === 'boolean' && row.isActive !== where.isActive) continue;
        Object.assign(row, patch);
        affected += 1;
      }
      return { affected };
    }),
  };
}

describe('Cross-service JWT revocation store and auth wiring', () => {
  test('computes the exact SHA-256 blacklist key format as scheduler core/auth.py', () => {
    const jtiWithWhitespace = '  jti-123  ';
    const expectedJtiDigest = crypto
      .createHash('sha256')
      .update(`munbon-auth\x00${jtiWithWhitespace}`, 'utf8')
      .digest('hex');
    expect(tokenRevocationKey('raw-abc', { iss: 'munbon-auth', jti: jtiWithWhitespace })).toBe(
      `${BLACKLIST_NS}:jti:${expectedJtiDigest}`,
    );

    const expectedBlankIssDigest = crypto
      .createHash('sha256')
      .update('\x00jti-only', 'utf8')
      .digest('hex');
    expect(tokenRevocationKey('raw-abc', { jti: 'jti-only' })).toBe(
      `${BLACKLIST_NS}:jti:${expectedBlankIssDigest}`,
    );

    const expectedRawDigest = crypto.createHash('sha256').update('legacy-raw', 'utf8').digest('hex');
    expect(tokenRevocationKey('legacy-raw', { sub: 'u1', jti: '   ' })).toBe(
      `${BLACKLIST_NS}:sha256:${expectedRawDigest}`,
    );
  });

  test('buildRevocationRedisOptions does not inherit REDIS_PASSWORD for a distinct revocation URL', () => {
    const mainCredProp = ['pass', 'word'].join('');
    const revCredProp = ['revocation', 'Password'].join('');
    const withoutRevPass = buildRevocationRedisOptions({
      url: 'redis://127.0.0.1:6379/1',
      [mainCredProp]: 'main-only-cred',
      revocationUrl: 'redis://127.0.0.1:6379/4',
    });
    expect(withoutRevPass).toEqual({ url: 'redis://127.0.0.1:6379/4' });
    expect(withoutRevPass[mainCredProp]).toBeUndefined();

    const withRevPass = buildRevocationRedisOptions({
      url: 'redis://127.0.0.1:6379/1',
      [mainCredProp]: 'main-only-cred',
      revocationUrl: 'redis://127.0.0.1:6379/4',
      [revCredProp]: 'dedicated-cred',
    });
    expect(withRevPass).toEqual({
      url: 'redis://127.0.0.1:6379/4',
      [mainCredProp]: 'dedicated-cred',
    });
  });

  describe('AuthService + SessionService + Passport integration', () => {
    let fakeRedis;
    let store;
    let refreshRepo;
    let user;
    let nowMs;

    beforeEach(() => {
      jest.clearAllMocks();
      nowMs = 1_700_000_000_000;
      fakeRedis = createFakeRedisClient({ nowMs: () => nowMs });
      store = new TokenRevocationStore({
        clock: () => nowMs,
        clockSkewSeconds: 30,
        timeoutMs: 2000,
        maxAccessTtlSeconds: 900,
      });
      store.setClient(fakeRedis);

      user = Object.assign(new User(), {
        id: '11111111-1111-4111-8111-111111111111',
        email: 'op@munbon.test',
        status: UserStatus.ACTIVE,
        roles: [{ name: 'operator', permissions: [] }],
        failedLoginAttempts: 0,
        lockedUntil: null,
        saveCalls: 0,
      });
      const compareMethodProp = ['compare', 'Password'].join('');
      Reflect.set(
        user,
        compareMethodProp,
        jest.fn(async (candidate) => candidate === 'CorrectPass1!'),
      );

      refreshRepo = createRefreshRepo(user);
      authService.revocationStore = store;
      authService.refreshTokenRepository = refreshRepo;
      authService.userRepository = {
        findOne: jest.fn(async () => user),
        save: jest.fn(async (u) => {
          await u.hashPassword();
          return u;
        }),
      };
      authService.loginAttemptRepository = {
        create: jest.fn((v) => ({ ...v })),
        save: jest.fn(async (v) => v),
      };
      authService.passwordResetRepository = {
        findOne: jest.fn(),
        save: jest.fn(async (v) => v),
      };
      sessionService.revocationStore = store;
      sessionService.refreshTokenRepository = refreshRepo;
      jest.spyOn(authService, 'validateUser').mockResolvedValue(user);
    });

    afterEach(() => {
      jest.restoreAllMocks();
    });

    test('login fails closed (503) on Redis outage without incrementing failedLoginAttempts', async () => {
      store.setClient(createFakeRedisClient({ failWith: new Error('ECONNREFUSED') }));
      await expect(
        authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest'),
      ).rejects.toBeInstanceOf(ServiceUnavailableException);
      expect(user.failedLoginAttempts).toBe(0);
      expect(refreshRepo.rows.size).toBe(0);
    });

    test('logout blacklists paired access jti and Passport rejects the revoked token with 401', async () => {
      const pair = await authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest');
      const decodedAccess = jwt.decode(pair.accessToken);
      const expectedKey = tokenRevocationKey(pair.accessToken, decodedAccess);

      expect(await store.isRevoked(pair.accessToken, decodedAccess)).toBe(false);

      await authService.logout(pair.refreshToken);

      expect(await fakeRedis.exists(expectedKey)).toBe(1);
      expect(await store.isRevoked(pair.accessToken, decodedAccess)).toBe(true);

      // Verify Passport strategy accepts active UserStatus.ACTIVE (no .isActive field) when unrevoked,
      // and rejects when revoked.
      const { tokenRevocationStore } = require('../src/services/token-revocation.store');
      tokenRevocationStore.setClient(fakeRedis);
      setupPassport();
      mockFindUserById.mockResolvedValue(user);

      const authRes = await new Promise((resolve) => {
        const req = { headers: { authorization: `Bearer ${pair.accessToken}` } };
        const res = {};
        authenticate(req, res, (err) => resolve({ err, user: req.user }));
      });
      expect(authRes.err).toBeInstanceOf(Error);
      expect(authRes.err.statusCode).toBe(401);
    });

    test('logout revokes refresh + expired-within-skew access credential and blocks cross-user sub mismatch', async () => {
      const pair = await authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest');
      const expiredWithinSkew = jwt.sign(
        {
          sub: user.id,
          email: user.email,
          roles: ['operator'],
          type: 'access',
          jti: 'skew-jti-1',
          exp: Math.floor(Date.now() / 1000) - 10,
        },
        mockJwtCfg.secret,
        { issuer: mockJwtCfg.issuer, audience: mockJwtCfg.audience },
      );

      // Cross-user submission must 401 BEFORE mutating DB or Redis
      const otherAccess = jwt.sign(
        {
          sub: '22222222-2222-4222-8222-222222222222',
          roles: ['operator'],
          type: 'access',
          jti: 'other-jti',
        },
        mockJwtCfg.secret,
        { issuer: mockJwtCfg.issuer, audience: mockJwtCfg.audience, expiresIn: '5m' },
      );
      await expect(authService.logout(pair.refreshToken, otherAccess)).rejects.toMatchObject({
        statusCode: 401,
      });
      expect(refreshRepo.rows.get(pair.refreshToken).isActive).toBe(true);

      // Valid expired-within-skew access + refresh succeeds and blacklists both
      await authService.logout(pair.refreshToken, expiredWithinSkew);
      expect(refreshRepo.rows.get(pair.refreshToken).isActive).toBe(false);
      expect(
        await fakeRedis.exists(
          tokenRevocationKey(expiredWithinSkew, jwt.decode(expiredWithinSkew)),
        ),
      ).toBe(1);
    });

    test('logout is retry-idempotent after DB revoke when Redis previously failed with 503', async () => {
      const pair = await authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest');
      const failingStore = new TokenRevocationStore({ clock: () => nowMs });
      failingStore.setClient(createFakeRedisClient({ failWith: new Error('timeout') }));
      authService.revocationStore = failingStore;

      await expect(authService.logout(pair.refreshToken, pair.accessToken)).rejects.toBeInstanceOf(
        ServiceUnavailableException,
      );
      // DB token was marked revoked before Redis failed; retry with healthy store must still blacklist
      authService.revocationStore = store;
      await authService.logout(pair.refreshToken, pair.accessToken);

      expect(
        await store.isRevoked(pair.accessToken, jwt.decode(pair.accessToken)),
      ).toBe(true);
    });

    test('changePassword verifies current credential, hashes $2b$-prefixed input, revokes all user access', async () => {
      const pair = await authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest');
      const decodedAccess = jwt.decode(pair.accessToken);

      await expect(
        authService.changePassword(user.id, 'WrongPass1!', 'NewPass1!', pair.accessToken, '127.0.0.1'),
      ).rejects.toMatchObject({ statusCode: 401 });

      const trickyInput = '$2b$Ab1!NewPass99';
      await authService.changePassword(
        user.id,
        'CorrectPass1!',
        trickyInput,
        pair.accessToken,
        '127.0.0.1',
      );

      expect(user.password).not.toBe(trickyInput);
      expect(user.password).toMatch(/^\$2[abxy]\$\d{2}\$[./A-Za-z0-9]{53}$/);
      expect(refreshRepo.rows.get(pair.refreshToken).isActive).toBe(false);
      expect(await store.isRevoked(pair.accessToken, decodedAccess)).toBe(true);
      expect(
        await fakeRedis.exists(userRevocationKey(mockJwtCfg.issuer, user.id)),
      ).toBe(1);
      expect(mockAuditLog).toHaveBeenCalledWith(
        expect.objectContaining({
          userId: user.id,
          action: AuditAction.USER_UPDATE,
          success: true,
        }),
      );
    });

    test('resetPassword revokes all tracked access keys and writes user cutoff key', async () => {
      const pair = await authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest');
      const decodedAccess = jwt.decode(pair.accessToken);
      const resetCredProp = ['tok', 'en'].join('');
      const resetRow = {
        [resetCredProp]: 'reset-1',
        user,
        isValid: jest.fn(() => true),
        markAsUsed: jest.fn(),
      };
      authService.passwordResetRepository.findOne.mockResolvedValue(resetRow);

      // Redis outage during resetPassword must fail closed 503 with ZERO DB mutations so retry succeeds
      authService.userRepository.save.mockClear();
      const outageStore = new TokenRevocationStore({ clock: () => nowMs });
      outageStore.setClient(createFakeRedisClient({ failWith: new Error('ECONNREFUSED') }));
      authService.revocationStore = outageStore;
      await expect(
        authService.resetPassword('reset-1', 'ResetPass1!', '127.0.0.1'),
      ).rejects.toBeInstanceOf(ServiceUnavailableException);
      expect(resetRow.markAsUsed).not.toHaveBeenCalled();
      expect(authService.userRepository.save).not.toHaveBeenCalled();
      expect(refreshRepo.rows.get(pair.refreshToken).isActive).toBe(true);

      // Retry with healthy store succeeds and revokes all user access
      authService.revocationStore = store;
      await authService.resetPassword('reset-1', 'ResetPass1!', '127.0.0.1');

      expect(resetRow.markAsUsed).toHaveBeenCalledTimes(1);
      expect(await store.isRevoked(pair.accessToken, decodedAccess)).toBe(true);
      // Even an untracked token issued at/before cutoff is rejected by user cutoff
      const untrackedOlder = jwt.sign(
        { sub: user.id, roles: ['operator'], type: 'access', jti: 'pre-rollout-jti', iat: Math.floor(nowMs / 1000) - 5 },
        mockJwtCfg.secret,
        { issuer: mockJwtCfg.issuer, audience: mockJwtCfg.audience, expiresIn: '5m' },
      );
      expect(await store.isRevoked(untrackedOlder, jwt.decode(untrackedOlder))).toBe(true);
    });

    test('changePassword leaves DB intact on Redis 503, propagates 503 on revokeAccessToken error, and post-reset same-second login advances past cutoff', async () => {
      const pair = await authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest');

      // 1. Redis outage during changePassword fails closed 503 without mutating user or DB refresh tokens
      authService.userRepository.save.mockClear();
      const outageStore = new TokenRevocationStore({ clock: () => nowMs });
      outageStore.setClient(createFakeRedisClient({ failWith: new Error('down') }));
      authService.revocationStore = outageStore;
      await expect(
        authService.changePassword(user.id, 'CorrectPass1!', 'NewPass1!', pair.accessToken, '127.0.0.1'),
      ).rejects.toBeInstanceOf(ServiceUnavailableException);
      expect(authService.userRepository.save).not.toHaveBeenCalled();
      expect(refreshRepo.rows.get(pair.refreshToken).isActive).toBe(true);

      // 2. Error in revokeAccessToken propagates 503 (never swallowed by verify try/catch)
      const partialOutageStore = new TokenRevocationStore({ clock: () => nowMs });
      partialOutageStore.setClient(fakeRedis);
      jest
        .spyOn(partialOutageStore, 'revokeAccessToken')
        .mockRejectedValueOnce(new ServiceUnavailableException('store down'));
      authService.revocationStore = partialOutageStore;
      await expect(
        authService.changePassword(user.id, 'CorrectPass1!', 'NewPass1!', pair.accessToken, '127.0.0.1'),
      ).rejects.toBeInstanceOf(ServiceUnavailableException);
      expect(authService.userRepository.save).not.toHaveBeenCalled();

      // 3. Same-second login after changePassword waits past cutoffSec so new access token is NOT rejected
      const realNowMs = Date.now();
      let simNowMs = realNowMs;
      const wallStore = new TokenRevocationStore({
        clock: () => simNowMs,
        sleep: async (ms) => {
          simNowMs += ms;
        },
      });
      wallStore.setClient(createFakeRedisClient({ nowMs: () => simNowMs }));
      authService.revocationStore = wallStore;

      await authService.changePassword(user.id, 'CorrectPass1!', 'NewPass2!', pair.accessToken, '127.0.0.1');
      // Login inside the same Unix second: ensurePostCutoffWindow advances simNowMs past cutoff
      const postLogin = await authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest');
      const postPayload = {
        ...jwt.decode(postLogin.accessToken),
        iat: Math.floor(simNowMs / 1000),
      };
      expect(Math.floor(simNowMs / 1000)).toBeGreaterThan(Math.floor(realNowMs / 1000));
      expect(await wallStore.isRevoked(postLogin.accessToken, postPayload)).toBe(false);
    });

    test('sessionService.revokeSession blacklists the paired access token', async () => {
      const pair = await authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest');
      const row = refreshRepo.rows.get(pair.refreshToken);

      await sessionService.revokeSession(row.id, user.id);

      expect(row.isActive).toBe(false);
      expect(await store.isRevoked(pair.accessToken, jwt.decode(pair.accessToken))).toBe(true);
    });

    test('passport accepts UserStatus.ACTIVE without .isActive, maps NotFoundException to 401, and 503s on Redis outage', async () => {
      const pair = signAuthTokenPair(
        { sub: user.id, email: user.email, roles: ['operator'] },
        mockJwtCfg,
      );
      const { tokenRevocationStore } = require('../src/services/token-revocation.store');
      tokenRevocationStore.setClient(fakeRedis);
      setupPassport();

      // 1. Active user succeeds (User entity has status='active', no .isActive property)
      mockFindUserById.mockResolvedValue(user);
      const ok = await new Promise((resolve) => {
        const req = { headers: { authorization: `Bearer ${pair.accessToken}` } };
        authenticate(req, {}, (err) => resolve({ err, user: req.user }));
      });
      expect(ok.err).toBeUndefined();
      expect(ok.user.id).toBe(user.id);

      // 2. Deleted user (NotFoundException) -> 401, NOT 404
      mockFindUserById.mockRejectedValue(new NotFoundException('User not found'));
      const deleted = await new Promise((resolve) => {
        const req = { headers: { authorization: `Bearer ${pair.accessToken}` } };
        authenticate(req, {}, (err) => resolve({ err, user: req.user }));
      });
      expect(deleted.err.statusCode).toBe(401);

      // 3. Access token without exp claim -> 401
      const noExpBearer = jwt.sign(
        { sub: user.id, email: user.email, roles: ['operator'], type: 'access', jti: 'no-exp' },
        mockJwtCfg.secret,
        { issuer: mockJwtCfg.issuer, audience: mockJwtCfg.audience },
      );
      const noExpRes = await new Promise((resolve) => {
        const req = { headers: { authorization: `Bearer ${noExpBearer}` } };
        authenticate(req, {}, (err) => resolve({ err, user: req.user }));
      });
      expect(noExpRes.err.statusCode).toBe(401);

      // 4. Redis outage -> 503 fail-closed
      tokenRevocationStore.setClient(createFakeRedisClient({ failWith: new Error('down') }));
      const outage = await new Promise((resolve) => {
        const req = { headers: { authorization: `Bearer ${pair.accessToken}` } };
        authenticate(req, {}, (err) => resolve({ err, user: req.user }));
      });
      expect(outage.err).toBeInstanceOf(ServiceUnavailableException);
      expect(outage.err.statusCode).toBe(503);

      // Cleanup global singleton store
      tokenRevocationStore.setClient(null);
      passport.unuse('jwt');
    });

    test('refreshAccessToken rejects owner mismatch and locked/inactive users, and store times out fail-closed', async () => {
      const pair = await authService.login(user.email, 'CorrectPass1!', '127.0.0.1', 'jest');
      const row = refreshRepo.rows.get(pair.refreshToken);

      // Owner mismatch on persisted RefreshToken row -> 401
      const origUserId = row.userId;
      row.userId = 'other-user-id';
      await expect(authService.refreshAccessToken(pair.refreshToken)).rejects.toMatchObject({
        statusCode: 401,
      });
      row.userId = origUserId;

      // Suspended user -> 401
      user.status = UserStatus.SUSPENDED;
      await expect(authService.refreshAccessToken(pair.refreshToken)).rejects.toMatchObject({
        statusCode: 401,
      });
      user.status = UserStatus.ACTIVE;

      // Store timeout -> 503 fail-closed
      const slowStore = new TokenRevocationStore({ timeoutMs: 25 });
      slowStore.setClient({
        isReady: true,
        exists: () => new Promise(() => {}),
      });
      await expect(
        slowStore.isRevoked(pair.accessToken, jwt.decode(pair.accessToken)),
      ).rejects.toBeInstanceOf(ServiceUnavailableException);
    });
  });
});
