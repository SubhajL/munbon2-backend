import crypto from 'crypto';
import type { Request } from 'express';

export function verifySharedHeaderSecret(
  providedValue: unknown,
  configuredValue: string | undefined
): boolean {
  if (!configuredValue || configuredValue.trim() === '') {
    return false;
  }
  if (typeof providedValue !== 'string' || providedValue.length === 0) {
    return false;
  }
  const providedBuf = Buffer.from(providedValue, 'utf8');
  const configuredBuf = Buffer.from(configuredValue, 'utf8');
  if (providedBuf.length !== configuredBuf.length) {
    return false;
  }
  return crypto.timingSafeEqual(providedBuf, configuredBuf);
}

export function isAuthorizedAdminRequest(req: Request): boolean {
  const providedValue = req.headers['x-admin-token'];
  return verifySharedHeaderSecret(providedValue, process.env.ADMIN_TOKEN);
}
