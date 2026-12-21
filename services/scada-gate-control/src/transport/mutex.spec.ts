import { describe, expect, test } from 'vitest';
import { Mutex } from './mutex';

const delay = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

describe('Mutex', () => {
  test('runs tasks one at a time in submission order, never interleaving', async () => {
    const mutex = new Mutex();
    const log: string[] = [];
    const task = (id: string) => async () => {
      log.push(`start:${id}`);
      await delay(1);
      log.push(`end:${id}`);
    };

    await Promise.all([mutex.run(task('a')), mutex.run(task('b')), mutex.run(task('c'))]);

    expect(log).toEqual(['start:a', 'end:a', 'start:b', 'end:b', 'start:c', 'end:c']);
  });

  test('returns each task result to its own caller', async () => {
    const mutex = new Mutex();
    const [a, b] = await Promise.all([mutex.run(async () => 'a'), mutex.run(async () => 'b')]);
    expect([a, b]).toEqual(['a', 'b']);
  });

  test('a rejected task does not block subsequent tasks', async () => {
    const mutex = new Mutex();
    const failed = mutex.run(async () => {
      throw new Error('boom');
    });
    await expect(failed).rejects.toThrow('boom');
    await expect(mutex.run(async () => 'ok')).resolves.toBe('ok');
  });

  test('is execution-context reentrant per Mutex instance while still serializing siblings', async () => {
    const mutex = new Mutex();
    const log: string[] = [];

    const first = mutex.run(async () => {
      log.push('outer1:start');
      const nested = await mutex.run(async () => {
        log.push('inner1');
        return 'inner-ok';
      });
      log.push('outer1:end');
      return nested;
    });
    const second = mutex.run(async () => {
      log.push('outer2');
      return 'second-ok';
    });

    await expect(Promise.all([first, second])).resolves.toEqual(['inner-ok', 'second-ok']);
    expect(log).toEqual(['outer1:start', 'inner1', 'outer1:end', 'outer2']);
  });

  test('serializes concurrent sibling re-entrant calls FIFO without deadlocking nested depth-3 calls', async () => {
    const mutex = new Mutex();
    const log: string[] = [];

    await mutex.run(async () => {
      log.push('outer:start');
      await Promise.all([
        mutex.run(async () => {
          log.push('sibA:start');
          await delay(5);
          await mutex.run(async () => {
            log.push('sibA:nested');
          });
          log.push('sibA:end');
        }),
        mutex.run(async () => {
          log.push('sibB:start');
          await delay(1);
          log.push('sibB:end');
        }),
      ]);
      log.push('outer:end');
    });

    expect(log).toEqual([
      'outer:start',
      'sibA:start',
      'sibA:nested',
      'sibA:end',
      'sibB:start',
      'sibB:end',
      'outer:end',
    ]);
  });

  test('isolates copy-on-write frame stores across sibling branches on distinct Mutex instances', async () => {
    const m1 = new Mutex();
    const m2 = new Mutex();
    const order: string[] = [];

    await Promise.all([
      m1.run(async () => {
        order.push('b1:m1');
        await m2.run(async () => {
          order.push('b1:m2:start');
          await delay(5);
          order.push('b1:m2:end');
        });
      }),
      m2.run(async () => {
        await delay(1);
        order.push('b2:m2:start');
        await delay(1);
        order.push('b2:m2:end');
      }),
    ]);

    const b1Start = order.indexOf('b1:m2:start');
    const b1End = order.indexOf('b1:m2:end');
    const b2Start = order.indexOf('b2:m2:start');
    const b2End = order.indexOf('b2:m2:end');
    // Regardless of which branch acquires m2 first, critical sections MUST NOT overlap
    expect(b1End < b2Start || b2End < b1Start).toBe(true);
  });
});
