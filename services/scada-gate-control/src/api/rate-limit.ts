/**
 * In-memory sliding-window rate limiter for command endpoints, so a valid (or
 * stolen) operator token cannot hammer actuator writes. Keyed per user+gate.
 */
import type { NextFunction, Request, Response } from 'express';

export type RateLimitConfig = {
  readonly windowMs: number;
  readonly max: number;
};

export class SlidingWindowRateLimiter {
  private readonly hits = new Map<string, number[]>();
  private lastPrunedAt: number | null = null;

  constructor(
    private readonly config: RateLimitConfig,
    private readonly now: () => number = () => Date.now(),
  ) {}

  get size(): number {
    return this.hits.size;
  }

  private pruneExpired(current: number, cutoff: number): boolean {
    if (this.lastPrunedAt !== null && current - this.lastPrunedAt < this.config.windowMs) {
      return false;
    }
    this.lastPrunedAt = current;
    for (const [key, timestamps] of this.hits.entries()) {
      const recent = timestamps.filter((time) => time > cutoff);
      if (recent.length === 0) {
        this.hits.delete(key);
      } else if (recent.length !== timestamps.length) {
        this.hits.set(key, recent);
      }
    }
    return true;
  }

  /** Records a hit and returns true if it is within the limit, false if over. */
  check(key: string): boolean {
    const current = this.now();
    const cutoff = current - this.config.windowMs;
    const didPrune = this.pruneExpired(current, cutoff);
    const existing = this.hits.get(key);
    const recent = existing ? (didPrune ? existing : existing.filter((time) => time > cutoff)) : [];
    if (recent.length >= this.config.max) {
      this.hits.set(key, recent);
      return false;
    }
    recent.push(current);
    this.hits.set(key, recent);
    return true;
  }
}

export function commandRateLimit(
  limiter: SlidingWindowRateLimiter,
  keyOf: (req: Request) => string,
) {
  return (req: Request, res: Response, next: NextFunction): void => {
    if (!limiter.check(keyOf(req))) {
      res.status(429).json({ error: 'too many commands, slow down' });
      return;
    }
    next();
  };
}
