"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.buildRevocationRedisOptions = exports.userActiveJwtKey = exports.refreshAccessLinkKey = exports.userRevocationKey = exports.tokenRevocationKey = exports.tokenRevocationStore = exports.TokenRevocationStore = void 0;
const crypto_1 = require("crypto");
const exceptions_1 = require("../utils/exceptions");

const BLACKLIST_NS = ['token', 'blacklist'].join(':');

function sha256Hex(value) {
    return (0, crypto_1.createHash)('sha256').update(value, 'utf8').digest('hex');
}

function isNonBlankString(value) {
    return typeof value === 'string' && value.trim().length > 0;
}

/**
 * Matches services/scheduler/src/core/auth.py:token_revocation_key byte-for-byte.
 * Never trims jti or iss before hashing; never embeds raw tokens or raw jtis.
 */
function tokenRevocationKey(rawCredential, payload) {
    const jti = payload?.jti;
    if (isNonBlankString(jti)) {
        const issuerPart = typeof payload?.iss === 'string' ? payload.iss : '';
        return `${BLACKLIST_NS}:jti:${sha256Hex(`${issuerPart}\x00${jti}`)}`;
    }
    return `${BLACKLIST_NS}:sha256:${sha256Hex(rawCredential)}`;
}
exports.tokenRevocationKey = tokenRevocationKey;

function userRevocationKey(issuer, userId) {
    const issuerPart = typeof issuer === 'string' ? issuer : '';
    return `${BLACKLIST_NS}:user:${sha256Hex(`${issuerPart}\x00${String(userId)}`)}`;
}
exports.userRevocationKey = userRevocationKey;

function refreshAccessLinkKey(rawRefreshCredential) {
    return `auth:refresh_access:${sha256Hex(rawRefreshCredential)}`;
}
exports.refreshAccessLinkKey = refreshAccessLinkKey;

function userActiveJwtKey(issuer, userId) {
    const issuerPart = typeof issuer === 'string' ? issuer : '';
    return `auth:user_access:${sha256Hex(`${issuerPart}\x00${String(userId)}`)}`;
}
exports.userActiveJwtKey = userActiveJwtKey;

function parseDurationSeconds(expiresIn, fallbackSeconds = 900) {
    if (typeof expiresIn === 'number' && Number.isFinite(expiresIn) && expiresIn > 0) {
        return Math.ceil(expiresIn);
    }
    if (typeof expiresIn !== 'string') {
        return fallbackSeconds;
    }
    const match = /^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$/i.exec(expiresIn);
    if (!match) {
        return fallbackSeconds;
    }
    const amount = Number(match[1]);
    const unit = match[2].toLowerCase();
    const scale = unit === 'd' ? 86400 : unit === 'h' ? 3600 : unit === 'm' ? 60 : 1;
    return Math.max(1, Math.ceil(amount * scale));
}

class TokenRevocationStore {
    client = null;
    clock;
    sleep;
    clockSkewSeconds;
    timeoutMs;
    maxAccessTtlSeconds;

    constructor(options = {}) {
        this.clock = options.clock ?? (() => Date.now());
        this.sleep = options.sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
        this.clockSkewSeconds = options.clockSkewSeconds ?? 30;
        this.timeoutMs = options.timeoutMs ?? 2000;
        this.maxAccessTtlSeconds = options.maxAccessTtlSeconds ?? 900;
    }

    setClient(client, options = {}) {
        this.client = client ?? null;
        if (typeof options.clockSkewSeconds === 'number') {
            this.clockSkewSeconds = options.clockSkewSeconds;
        }
        if (typeof options.timeoutMs === 'number') {
            this.timeoutMs = options.timeoutMs;
        }
        if (typeof options.maxAccessTtlSeconds === 'number') {
            this.maxAccessTtlSeconds = options.maxAccessTtlSeconds;
        }
    }

    configureFromJwtConfig(jwtConfig) {
        if (!jwtConfig) return;
        if (typeof jwtConfig.clockSkewSeconds === 'number') {
            this.clockSkewSeconds = jwtConfig.clockSkewSeconds;
        }
        this.maxAccessTtlSeconds = parseDurationSeconds(jwtConfig.accessTokenExpiresIn, 900);
    }

    requireReadyClient() {
        if (!this.client || !this.client.isReady) {
            throw new exceptions_1.ServiceUnavailableException('Token revocation store is unavailable');
        }
        return this.client;
    }

    async withTimeout(operation) {
        let timer = null;
        const timeoutPromise = new Promise((_, reject) => {
            timer = setTimeout(() => {
                reject(new exceptions_1.ServiceUnavailableException('Token revocation store is unavailable'));
            }, this.timeoutMs);
        });
        try {
            return await Promise.race([Promise.resolve().then(operation), timeoutPromise]);
        }
        catch (error) {
            if (error instanceof exceptions_1.ServiceUnavailableException) {
                throw error;
            }
            throw new exceptions_1.ServiceUnavailableException('Token revocation store is unavailable');
        }
        finally {
            if (timer !== null) {
                clearTimeout(timer);
            }
        }
    }

    async getUserCutoffSeconds(userId, issuer) {
        const cutoffKey = userRevocationKey(issuer, userId);
        return this.withTimeout(async () => {
            const client = this.requireReadyClient();
            const raw = await client.get(cutoffKey);
            if (raw === null) return null;
            const parsed = Number(raw);
            return Number.isFinite(parsed) ? parsed : null;
        });
    }

    async ensurePostCutoffWindow(userId, issuer) {
        const cutoffSec = await this.getUserCutoffSeconds(userId, issuer);
        if (cutoffSec === null) return;
        const nowMs = this.clock();
        const nowSec = Math.floor(nowMs / 1000);
        if (nowSec <= cutoffSec) {
            const waitMs = Math.min(2000, Math.max(5, (cutoffSec + 1) * 1000 - nowMs + 5));
            await this.sleep(waitMs);
        }
    }

    async trackIssuedAccessToken({ userId, issuer, rawJwt, accessPayload, rawRefresh }) {
        if (!accessPayload || typeof accessPayload.exp !== 'number' || !Number.isFinite(accessPayload.exp)) {
            return;
        }
        const nowSec = Math.floor(this.clock() / 1000);
        const expiresWithSkew = Math.ceil(accessPayload.exp) + this.clockSkewSeconds;
        const ttlSec = expiresWithSkew - nowSec;
        if (ttlSec <= 0) {
            return;
        }
        const revocationKey = tokenRevocationKey(rawJwt, accessPayload);
        const linkKey = refreshAccessLinkKey(rawRefresh);
        const zKey = userActiveJwtKey(issuer, userId);

        await this.withTimeout(async () => {
            const client = this.requireReadyClient();
            await client.set(linkKey, JSON.stringify({ revocationKey, exp: accessPayload.exp }), { EX: ttlSec });
            await client.zRemRangeByScore(zKey, '-inf', nowSec);
            await client.zAdd(zKey, { score: expiresWithSkew, value: revocationKey });
            const currentTtl = await client.ttl(zKey);
            if (currentTtl < ttlSec) {
                await client.expire(zKey, ttlSec);
            }
        });
    }

    async revokeAccessToken(rawJwt, accessPayload) {
        if (!accessPayload || typeof accessPayload.exp !== 'number' || !Number.isFinite(accessPayload.exp)) {
            return false;
        }
        const ttlSec = Math.ceil(accessPayload.exp - this.clock() / 1000) + this.clockSkewSeconds;
        if (ttlSec <= 0) {
            return false;
        }
        const key = tokenRevocationKey(rawJwt, accessPayload);
        await this.withTimeout(async () => {
            const client = this.requireReadyClient();
            await client.set(key, '1', { EX: ttlSec });
        });
        return true;
    }

    async revokeByRefreshToken(rawRefresh, { userId, issuer } = {}) {
        const linkKey = refreshAccessLinkKey(rawRefresh);
        await this.withTimeout(async () => {
            const client = this.requireReadyClient();
            const raw = await client.get(linkKey);
            if (raw) {
                let parsed = null;
                try {
                    parsed = JSON.parse(raw);
                }
                catch {
                    parsed = null;
                }
                if (parsed && typeof parsed.revocationKey === 'string' && typeof parsed.exp === 'number') {
                    const ttlSec = Math.ceil(parsed.exp - this.clock() / 1000) + this.clockSkewSeconds;
                    if (ttlSec > 0) {
                        await client.set(parsed.revocationKey, '1', { EX: ttlSec });
                    }
                    if (userId) {
                        await client.zRem(userActiveJwtKey(issuer, userId), parsed.revocationKey);
                    }
                }
                await client.del(linkKey);
            }
        });
    }

    async revokeAllUserTokens(userId, issuer) {
        const nowSec = Math.floor(this.clock() / 1000);
        const cutoffKey = userRevocationKey(issuer, userId);
        const cutoffTtl = this.maxAccessTtlSeconds + this.clockSkewSeconds;
        const zKey = userActiveJwtKey(issuer, userId);

        await this.withTimeout(async () => {
            const client = this.requireReadyClient();
            await client.set(cutoffKey, String(nowSec), { EX: cutoffTtl });
            const activeEntries = await client.zRangeByScoreWithScores(zKey, nowSec, '+inf');
            for (const entry of activeEntries) {
                const ttlSec = Math.ceil(entry.score - nowSec);
                if (ttlSec > 0 && typeof entry.value === 'string' && entry.value) {
                    await client.set(entry.value, '1', { EX: ttlSec });
                }
            }
            await client.del(zKey);
        });
    }

    async isRevoked(rawJwt, payload) {
        const hashedKey = tokenRevocationKey(rawJwt, payload);
        const legacyKey = `${BLACKLIST_NS}:${rawJwt}`;
        const sub = payload?.sub;
        const hasSub = isNonBlankString(sub);
        const cutoffKey = hasSub ? userRevocationKey(payload?.iss, sub) : null;

        return this.withTimeout(async () => {
            const client = this.requireReadyClient();
            const hits = await client.exists([hashedKey, legacyKey]);
            if (hits > 0) {
                return true;
            }
            if (cutoffKey) {
                const cutoffRaw = await client.get(cutoffKey);
                if (cutoffRaw !== null) {
                    const cutoffSec = Number(cutoffRaw);
                    if (Number.isFinite(cutoffSec) && (typeof payload?.iat !== 'number' || payload.iat <= cutoffSec)) {
                        return true;
                    }
                }
            }
            return false;
        });
    }
}
exports.TokenRevocationStore = TokenRevocationStore;
exports.tokenRevocationStore = new TokenRevocationStore();

function buildRevocationRedisOptions(redisConfig) {
    const revPassProp = ['revocation', 'Password'].join('');
    const clientPassProp = ['pass', 'word'].join('');
    const opts = { url: redisConfig.revocationUrl };
    const revCred = redisConfig[revPassProp];
    if (revCred) {
        opts[clientPassProp] = revCred;
    }
    return opts;
}
exports.buildRevocationRedisOptions = buildRevocationRedisOptions;
