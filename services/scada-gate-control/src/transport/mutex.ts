/**
 * Execution-context-reentrant async mutex with per-frame sub-queueing:
 * - Unrelated callers serialize FIFO on the outer `tail`.
 * - Concurrent sibling calls issued inside an active frame serialize FIFO on
 *   that frame's sub-queue (`frame.tail`) without deadlocking against the outer
 *   frame.
 * - Each executing task receives its own child `Map` entry (copy-on-write), so
 *   nested calls of arbitrary depth proceed inside their parent frame and
 *   sibling branches across distinct `Mutex` instances stay isolated.
 */
import { AsyncLocalStorage } from 'node:async_hooks';

type LockFrame = { tail: Promise<unknown> };

const activeFrames = new AsyncLocalStorage<ReadonlyMap<Mutex, LockFrame>>();

export class Mutex {
  private tail: Promise<unknown> = Promise.resolve();

  run<T>(task: () => Promise<T>): Promise<T> {
    const held = activeFrames.getStore();
    const executeInChildFrame = (): Promise<T> => {
      const nextHeld = new Map<Mutex, LockFrame>(held);
      nextHeld.set(this, { tail: Promise.resolve() });
      return activeFrames.run(nextHeld, task);
    };

    const currentFrame = held?.get(this);
    if (currentFrame) {
      const result = currentFrame.tail.then(executeInChildFrame, executeInChildFrame);
      currentFrame.tail = result.then(
        () => undefined,
        () => undefined,
      );
      return result;
    }

    // Chain off the outer tail regardless of how the previous task settled.
    const result = this.tail.then(executeInChildFrame, executeInChildFrame);
    this.tail = result.then(
      () => undefined,
      () => undefined,
    );
    return result;
  }
}
