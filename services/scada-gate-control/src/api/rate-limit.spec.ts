import { describe, expect, test } from 'vitest';
import { SlidingWindowRateLimiter } from './rate-limit';

describe('SlidingWindowRateLimiter', () => {
  test('allows up to max within the window, then blocks', () => {
    const now = 0;
    const limiter = new SlidingWindowRateLimiter({ windowMs: 1_000, max: 2 }, () => now);

    expect(limiter.check('u:g')).toBe(true);
    expect(limiter.check('u:g')).toBe(true);
    expect(limiter.check('u:g')).toBe(false); // 3rd within window is blocked
  });

  test('keys are independent', () => {
    const now = 0;
    const limiter = new SlidingWindowRateLimiter({ windowMs: 1_000, max: 1 }, () => now);
    expect(limiter.check('a')).toBe(true);
    expect(limiter.check('b')).toBe(true); // different key, own budget
    expect(limiter.check('a')).toBe(false);
  });

  test('budget recovers after the window slides past old hits', () => {
    let now = 0;
    const limiter = new SlidingWindowRateLimiter({ windowMs: 1_000, max: 1 }, () => now);
    expect(limiter.check('u')).toBe(true);
    expect(limiter.check('u')).toBe(false);
    now = 1_001; // first hit now outside the window
    expect(limiter.check('u')).toBe(true);
  });

  test('throttles full-map pruning to once per window and removes expired keys after windowMs', () => {
    let now = 0;
    const limiter = new SlidingWindowRateLimiter({ windowMs: 1_000, max: 2 }, () => now);
    limiter.check('stale-1');
    limiter.check('stale-2');
    expect(limiter.size).toBe(2);
    // Within the same window, no premature prune sweep happens
    now = 500;
    limiter.check('mid');
    expect(limiter.size).toBe(3);
    // Once windowMs passes from last prune, stale-1 and stale-2 are pruned while mid stays
    now = 1_001;
    limiter.check('fresh');
    expect(limiter.size).toBe(2);
    // After mid also expires and next prune fires, only newest remains
    now = 2_002;
    limiter.check('newest');
    expect(limiter.size).toBe(1);
  });

  test('reuses pruned bucket cleanly on prune ticks without losing remaining active hits', () => {
    let now = 0;
    const limiter = new SlidingWindowRateLimiter({ windowMs: 1_000, max: 2 }, () => now);
    expect(limiter.check('k')).toBe(true);
    now = 500;
    expect(limiter.check('k')).toBe(true);
    expect(limiter.check('k')).toBe(false);
    now = 1_001;
    expect(limiter.check('k')).toBe(true);
    expect(limiter.check('k')).toBe(false);
    // Throttled tick (didPrune === false) where only t=500 expired (cutoff = 600)
    now = 1_600;
    expect(limiter.check('k')).toBe(true);
    expect(limiter.check('k')).toBe(false);
  });
});
