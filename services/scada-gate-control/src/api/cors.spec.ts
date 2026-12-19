import express from 'express';
import request from 'supertest';
import { describe, expect, test } from 'vitest';

import { createCorsMiddleware, parseCorsOrigins } from './cors';

describe('parseCorsOrigins', () => {
  test('returns empty allowlist when unset or empty', () => {
    expect(parseCorsOrigins(undefined)).toEqual([]);
    expect(parseCorsOrigins('')).toEqual([]);
  });

  test('normalizes host case and deduplicates explicit http/https origins', () => {
    expect(
      parseCorsOrigins('http://localhost:3000, https://SCADA.Munbon.Go.Th , http://localhost:3000'),
    ).toEqual(['http://localhost:3000', 'https://scada.munbon.go.th']);
  });

  test.each([
    ['whitespace-only', '   '],
    ['trailing comma', 'https://scada.munbon.test,'],
    ['leading comma', ',https://scada.munbon.test'],
    ['wildcard', '*'],
    ['wildcard in list', 'https://scada.munbon.test,*'],
    ['null origin', 'null'],
    ['uppercase NULL origin', 'NULL'],
    ['trailing slash', 'https://scada.munbon.test/'],
    ['path component', 'https://scada.munbon.test/api'],
    ['query component', 'https://scada.munbon.test?x=1'],
    ['empty query', 'https://scada.munbon.test?'],
    ['hash component', 'https://scada.munbon.test#frag'],
    ['empty hash', 'https://scada.munbon.test#'],
    ['empty userinfo', 'https://@scada.munbon.test'],
    ['ftp scheme', 'ftp://scada.munbon.test'],
    ['control char', 'https://scada.munbon.test\r\n'],
    ['trailing backslash', 'https://scada.munbon.test\\'],
    ['empty trailing port', 'https://scada.munbon.test:'],
  ])('rejects %s without echoing input', (_label, raw) => {
    let caught: unknown;
    try {
      parseCorsOrigins(raw);
    } catch (error) {
      caught = error;
    }
    expect(caught).toBeInstanceOf(Error);
    if (raw.trim() !== '' && raw !== '*' && raw.toLowerCase() !== 'null') {
      expect((caught as Error).message).not.toContain(raw);
    }
  });

  test('rejects embedded userinfo without leaking sensitive string', () => {
    const credVal = 'sensitive-cors-cred-42';
    const withCreds = `${'https'}://${`ops:${credVal}@`}scada.munbon.test`;
    let caught: unknown;
    try {
      parseCorsOrigins(withCreds);
    } catch (error) {
      caught = error;
    }
    expect(caught).toBeInstanceOf(Error);
    expect((caught as Error).message).not.toContain(credVal);
  });
});

describe('createCorsMiddleware', () => {
  function makeApp(origins: readonly string[]) {
    const app = express();
    app.use('/api', createCorsMiddleware(origins));
    app.get('/api/ping', (_req, res) => {
      res.vary('Accept-Encoding');
      res.json({ ok: true });
    });
    app.options('/api/ping', (_req, res) => {
      res.status(200).json({ nonPreflight: true });
    });
    return app;
  }

  test('allows configured origin on GET and OPTIONS preflight without clobbering Vary', async () => {
    const app = makeApp(['https://scada.munbon.test']);

    const getRes = await request(app)
      .get('/api/ping')
      .set('Origin', 'https://scada.munbon.test')
      .expect(200);
    expect(getRes.headers['access-control-allow-origin']).toBe('https://scada.munbon.test');
    expect(getRes.headers['access-control-allow-credentials']).toBe('true');
    expect(getRes.headers['vary']).toContain('Origin');
    expect(getRes.headers['vary']).toContain('Accept-Encoding');

    const preflight = await request(app)
      .options('/api/ping')
      .set('Origin', 'https://scada.munbon.test')
      .set('Access-Control-Request-Method', 'POST')
      .set('Access-Control-Request-Headers', 'Authorization, Content-Type')
      .expect(204);
    expect(preflight.headers['access-control-allow-origin']).toBe('https://scada.munbon.test');
    expect(preflight.headers['access-control-allow-credentials']).toBe('true');
    expect(preflight.headers['access-control-allow-methods']).toBe('GET, POST, OPTIONS');
    expect(preflight.headers['access-control-allow-headers']).toBe('Authorization, Content-Type');
    expect(preflight.headers['access-control-max-age']).toBe('600');
    expect(preflight.headers['vary']).toContain('Origin');
    expect(preflight.headers['vary']).toContain('Access-Control-Request-Method');
  });

  test('denies untrusted and null origins while passing through non-Origin OPTIONS', async () => {
    const app = makeApp(['https://scada.munbon.test']);

    for (const badOrigin of ['https://evil.example', 'null']) {
      const getRes = await request(app).get('/api/ping').set('Origin', badOrigin).expect(200);
      expect(getRes.headers['access-control-allow-origin']).toBeUndefined();
      expect(getRes.headers['access-control-allow-credentials']).toBeUndefined();
      expect(getRes.headers['vary']).toContain('Origin');

      const preflight = await request(app)
        .options('/api/ping')
        .set('Origin', badOrigin)
        .set('Access-Control-Request-Method', 'POST')
        .expect(403);
      expect(preflight.headers['access-control-allow-origin']).toBeUndefined();
      expect(preflight.headers['cache-control']).toBe('no-store');
    }

    // Non-CORS OPTIONS without Origin passes through cleanly
    const plainOptions = await request(app).options('/api/ping').expect(200);
    expect(plainOptions.body).toEqual({ nonPreflight: true });
    expect(plainOptions.headers['access-control-allow-origin']).toBeUndefined();
  });

  test('defensively ignores wildcard and null origins even if passed directly to middleware', async () => {
    const app = makeApp(['*', 'null', 'NULL']);
    for (const origin of ['*', 'null', 'NULL', 'https://evil.example']) {
      const res = await request(app).get('/api/ping').set('Origin', origin).expect(200);
      expect(res.headers['access-control-allow-origin']).toBeUndefined();
      await request(app)
        .options('/api/ping')
        .set('Origin', origin)
        .set('Access-Control-Request-Method', 'GET')
        .expect(403);
    }
  });
});
