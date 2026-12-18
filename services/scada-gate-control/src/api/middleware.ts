import type { NextFunction, Request, Response } from 'express';
import { AuthError, type AuthenticatedUser, type TokenVerifier } from './auth';
import { RevocationStoreError } from './revocation-store';
import type { Role } from '../domain/write-safety';

declare global {
  // eslint-disable-next-line @typescript-eslint/no-namespace
  namespace Express {
    interface Request {
      auth?: AuthenticatedUser;
    }
  }
}

/** Extract the token from an `Authorization: Bearer <token>` header, or null. Shared by
 * the operator (`requireAuth`) and scheduler-service (`requireServiceAuth`) middleware so
 * the header-parsing rule cannot diverge across the two auth surfaces. */
export function extractBearerToken(req: Request): string | null {
  const match = /^Bearer (.+)$/i.exec(req.header('authorization') ?? '');
  return match?.[1] ?? null;
}

/** Express middleware: require a valid Bearer access token; attaches req.auth. */
export function requireAuth(verifier: TokenVerifier) {
  return async (req: Request, res: Response, next: NextFunction): Promise<void> => {
    const token = extractBearerToken(req);
    if (!token) {
      res.status(401).json({ error: 'missing bearer token' });
      return;
    }
    try {
      req.auth = await verifier.verify(token);
    } catch (error) {
      if (error instanceof AuthError) {
        res.status(401).json({ error: error.message });
        return;
      }
      if (error instanceof RevocationStoreError) {
        res.status(503).json({ error: 'token revocation store is unavailable' });
        return;
      }
      next(error);
      return;
    }
    next();
  };
}

const ROLE_RANK: Record<Role, number> = { viewer: 0, operator: 1, admin: 2 };

/**
 * Express middleware: require the authenticated user's mapped app role to be at
 * least `minRole` (viewer < operator < admin). MUST run AFTER `requireAuth`, which
 * populates `req.auth`. Responds 403 for an authenticated-but-under-privileged
 * caller; missing `req.auth` also 403s (defense-in-depth if mis-wired).
 */
export function requireRole(minRole: Role) {
  return (req: Request, res: Response, next: NextFunction): void => {
    const role = req.auth?.role;
    if (role === undefined || ROLE_RANK[role] < ROLE_RANK[minRole]) {
      res.status(403).json({ error: `requires ${minRole} role or higher` });
      return;
    }
    next();
  };
}
