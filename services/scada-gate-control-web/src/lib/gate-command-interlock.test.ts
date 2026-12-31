import { describe, expect, test, vi } from "vitest";
import {
  createGateCommandInterlock,
  type InterlockLockManager,
  type InterlockStorage,
  type InterlockWindowTarget,
} from "./gate-command-interlock";

function createMemoryStorage(): InterlockStorage & {
  readonly data: Map<string, string>;
} {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => {
      data.set(key, value);
    },
    removeItem: (key) => {
      data.delete(key);
    },
  };
}

/** Shared cross-tab Web Locks simulator supporting exclusive queues and ifAvailable. */
function createSharedLockManager(): InterlockLockManager & {
  releaseAllOwnedBy(ownerTag: string): void;
} {
  type HeldLock = {
    release: () => void;
    ownerTag?: string;
  };
  const held = new Map<string, HeldLock>();
  const waiters = new Map<string, Array<() => void>>();

  function acquireNext(name: string): void {
    const queue = waiters.get(name);
    if (!queue || queue.length === 0) return;
    const next = queue.shift()!;
    if (queue.length === 0) waiters.delete(name);
    next();
  }

  return {
    request<T>(
      name: string,
      optionsOrCb:
        | { ifAvailable?: boolean }
        | ((lock: { name: string } | null) => Promise<T> | T),
      maybeCb?: (lock: { name: string } | null) => Promise<T> | T,
    ): Promise<T> {
      const options =
        typeof optionsOrCb === "function" ? {} : optionsOrCb;
      const callback =
        typeof optionsOrCb === "function" ? optionsOrCb : maybeCb!;

      const runWithLock = async (): Promise<T> => {
        let released = false;
        const release = () => {
          if (released) return;
          released = true;
          if (held.get(name)?.release === release) {
            held.delete(name);
            acquireNext(name);
          }
        };
        held.set(name, { release });
        try {
          return await callback({ name });
        } finally {
          release();
        }
      };

      if (!held.has(name)) {
        return runWithLock();
      }
      if (options.ifAvailable) {
        return Promise.resolve(callback(null));
      }
      return new Promise<T>((resolve, reject) => {
        const queue = waiters.get(name) ?? [];
        queue.push(() => {
          void runWithLock().then(resolve, reject);
        });
        waiters.set(name, queue);
      });
    },
    releaseAllOwnedBy(prefix: string): void {
      for (const [name, entry] of [...held.entries()]) {
        if (name.includes(prefix)) {
          entry.release();
        }
      }
    },
  };
}

function createEventBus(): {
  makeTarget(): InterlockWindowTarget;
  emitStorage(source: InterlockWindowTarget, key: string, newValue: string | null): void;
  emitPageHide(target: InterlockWindowTarget): void;
  emitBeforeUnload(target: InterlockWindowTarget): void;
  emitPageShow(target: InterlockWindowTarget, persisted: boolean): void;
} {
  type Handler = (event: unknown) => void;
  const targets = new Map<InterlockWindowTarget, Map<string, Set<Handler>>>();

  function makeTarget(): InterlockWindowTarget {
    const map = new Map<string, Set<Handler>>();
    const target: InterlockWindowTarget = {
      addEventListener(type, listener) {
        const set = map.get(type) ?? new Set<Handler>();
        set.add(listener as Handler);
        map.set(type, set);
      },
      removeEventListener(type, listener) {
        map.get(type)?.delete(listener as Handler);
      },
    };
    targets.set(target, map);
    return target;
  }

  return {
    makeTarget,
    emitStorage(source, key, newValue) {
      for (const [target, map] of targets.entries()) {
        if (target === source) continue;
        for (const handler of map.get("storage") ?? []) {
          handler({ key, newValue });
        }
      }
    },
    emitPageHide(target) {
      for (const handler of targets.get(target)?.get("pagehide") ?? []) {
        handler({});
      }
    },
    emitBeforeUnload(target) {
      for (const handler of targets.get(target)?.get("beforeunload") ?? []) {
        handler({});
      }
    },
    emitPageShow(target, persisted) {
      for (const handler of targets.get(target)?.get("pageshow") ?? []) {
        handler({ persisted });
      }
    },
  };
}

function createSharedStorageWithEvents(
  bus: ReturnType<typeof createEventBus>,
  base: ReturnType<typeof createMemoryStorage>,
  target: InterlockWindowTarget,
): InterlockStorage {
  return {
    getItem: (key) => base.getItem(key),
    setItem: (key, value) => {
      base.setItem(key, value);
      bus.emitStorage(target, key, value);
    },
    removeItem: (key) => {
      base.removeItem(key);
      bus.emitStorage(target, key, null);
    },
  };
}

describe("createGateCommandInterlock cross-tab and reload persistence", () => {
  test("serializes simultaneous same-gate command acquisitions across two tabs with exactly one winner and independent gates proceed", async () => {
    const base = createMemoryStorage();
    const locks = createSharedLockManager();
    const bus = createEventBus();
    const winA = bus.makeTarget();
    const winB = bus.makeTarget();

    const tabA = createGateCommandInterlock({
      tabId: "tab-a",
      storage: createSharedStorageWithEvents(bus, base, winA),
      locks,
      windowTarget: winA,
    });
    const tabB = createGateCommandInterlock({
      tabId: "tab-b",
      storage: createSharedStorageWithEvents(bus, base, winB),
      locks,
      windowTarget: winB,
    });

    await Promise.all([
      tabA.ensureGateHydrated("gate-1"),
      tabB.ensureGateHydrated("gate-1"),
      tabA.ensureGateHydrated("gate-2"),
      tabB.ensureGateHydrated("gate-2"),
    ]);

    const [attemptA, attemptB] = await Promise.all([
      tabA.beginGateCommand("gate-1", "level"),
      tabB.beginGateCommand("gate-1", "horn"),
    ]);

    const winners = [attemptA, attemptB].filter((id) => id !== null);
    expect(winners).toHaveLength(1);
    expect(tabA.getGateCommand("gate-1")?.status).toBe("pending");
    expect(tabB.getGateCommand("gate-1")?.status).toBe("pending");

    // Independent gate-2 can proceed simultaneously.
    const otherGate = await tabB.beginGateCommand("gate-2", "horn");
    expect(otherGate).not.toBeNull();

    // Clean up locks.
    if (attemptA) await tabA.settleGateCommand("gate-1", attemptA, { status: "known" });
    if (attemptB) await tabB.settleGateCommand("gate-1", attemptB, { status: "known" });
    await tabB.settleGateCommand("gate-2", otherGate!, { status: "known" });
    tabA.dispose();
    tabB.dispose();
  });

  test("live owner held past 30s cannot be prematurely promoted by another tab; crashed owner lock release recovers as uncertain", async () => {
    vi.useFakeTimers();
    try {
      const base = createMemoryStorage();
      const locks = createSharedLockManager();
      const bus = createEventBus();
      const winA = bus.makeTarget();
      const winB = bus.makeTarget();

      const tabA = createGateCommandInterlock({
        tabId: "tab-a",
        storage: createSharedStorageWithEvents(bus, base, winA),
        locks,
        windowTarget: winA,
      });
      const tabB = createGateCommandInterlock({
        tabId: "tab-b",
        storage: createSharedStorageWithEvents(bus, base, winB),
        locks,
        windowTarget: winB,
      });

      await tabA.ensureGateHydrated("gate-1");
      await tabB.ensureGateHydrated("gate-1");

      const attemptId = await tabA.beginGateCommand("gate-1", "level");
      expect(attemptId).not.toBeNull();

      // Advance well past 30 seconds while Tab A still holds its owner lock.
      vi.advanceTimersByTime(60_000);
      await tabB.reconcileGate("gate-1");
      expect(tabB.getGateCommand("gate-1")?.status).toBe("pending");

      // Simulate Tab A hard crash (browser releases Tab A's held owner lock without pagehide).
      locks.releaseAllOwnedBy(attemptId!);

      await tabB.reconcileGate("gate-1");
      expect(tabB.getGateCommand("gate-1")?.status).toBe("uncertain");

      // Stale settlement from crashed Tab A must not clear the recovered uncertain record.
      expect(
        await tabA.settleGateCommand("gate-1", attemptId!, { status: "known" }),
      ).toBe(false);
      expect(tabB.getGateCommand("gate-1")?.status).toBe("uncertain");

      tabA.dispose();
      tabB.dispose();
    } finally {
      vi.useRealTimers();
    }
  });

  test("rebinds local watermark when remote tab transitions from pending to uncertain so earlier status read cannot acknowledge", async () => {
    const base = createMemoryStorage();
    const locks = createSharedLockManager();
    const bus = createEventBus();
    const winA = bus.makeTarget();
    const winB = bus.makeTarget();

    const tabA = createGateCommandInterlock({
      tabId: "tab-a",
      storage: createSharedStorageWithEvents(bus, base, winA),
      locks,
      windowTarget: winA,
    });
    const tabB = createGateCommandInterlock({
      tabId: "tab-b",
      storage: createSharedStorageWithEvents(bus, base, winB),
      locks,
      windowTarget: winB,
    });

    await tabA.ensureGateHydrated("gate-1");
    await tabB.ensureGateHydrated("gate-1");

    const attemptId = await tabA.beginGateCommand("gate-1", "horn");
    expect(tabB.getGateCommand("gate-1")?.status).toBe("pending");

    // Tab B starts status read #1 BEFORE Tab A fails.
    const readBeforeFailure = tabB.startGateStatusRead();
    expect(readBeforeFailure).toBe(1);

    await tabA.settleGateCommand("gate-1", attemptId!, {
      status: "uncertain",
      diagnostic: "timeout",
    });

    const uncertainInB = tabB.getGateCommand("gate-1");
    expect(uncertainInB?.status).toBe("uncertain");
    if (uncertainInB?.status !== "uncertain") throw new Error("expected uncertain");

    // Read #1 started before uncertainty -> MUST NOT satisfy watermark.
    expect(readBeforeFailure > uncertainInB.statusReadWatermark).toBe(false);

    // Read #2 started AFTER uncertainty -> satisfies watermark and acknowledges across both tabs.
    const readAfterFailure = tabB.startGateStatusRead();
    expect(readAfterFailure > uncertainInB.statusReadWatermark).toBe(true);
    expect(await tabB.acknowledgeGateCommand("gate-1", uncertainInB)).toBe(true);
    expect(tabB.getGateCommand("gate-1")).toBeNull();
    expect(tabA.getGateCommand("gate-1")).toBeNull();

    tabA.dispose();
    tabB.dispose();
  });

  test("pagehide promotes own pending command to uncertain and survives full reload hydration", async () => {
    const base = createMemoryStorage();
    const locks = createSharedLockManager();
    const bus = createEventBus();
    const winA = bus.makeTarget();

    const tabA = createGateCommandInterlock({
      tabId: "tab-a",
      storage: createSharedStorageWithEvents(bus, base, winA),
      locks,
      windowTarget: winA,
    });
    await tabA.ensureGateHydrated("gate-1");
    const attemptId = await tabA.beginGateCommand("gate-1", "level");
    expect(attemptId).not.toBeNull();

    // Tab unloads mid-flight via pagehide (must immediately transition snapshot & release locks without manual release).
    bus.emitPageHide(winA);
    expect(tabA.getGateCommand("gate-1")?.status).toBe("uncertain");
    tabA.dispose();

    // Fresh reloaded tab starts with empty memory and reads persisted storage.
    const winReloaded = bus.makeTarget();
    const reloaded = createGateCommandInterlock({
      tabId: "tab-reloaded",
      storage: createSharedStorageWithEvents(bus, base, winReloaded),
      locks,
      windowTarget: winReloaded,
    });
    expect(reloaded.isGateInterlockReady("gate-1")).toBe(false);
    await reloaded.ensureGateHydrated("gate-1");
    expect(reloaded.isGateInterlockReady("gate-1")).toBe(true);

    const state = reloaded.getGateCommand("gate-1");
    expect(state?.status).toBe("uncertain");
    // Persisted storage never stores raw diagnostic strings or tokens.
    const rawStored = base.getItem("sgc:gate-command-interlock:v1:gate-1");
    expect(rawStored).not.toBeNull();
    expect(JSON.parse(rawStored!)).not.toHaveProperty("diagnostic");
    reloaded.dispose();
  });

  test("fails closed on corrupted storage payload and blocked storage", async () => {
    const base = createMemoryStorage();
    base.setItem("sgc:gate-command-interlock:v1:corrupt-gate", "{not-valid-json");
    const locks = createSharedLockManager();
    const bus = createEventBus();
    const win = bus.makeTarget();

    const tab = createGateCommandInterlock({
      tabId: "tab-corrupt",
      storage: createSharedStorageWithEvents(bus, base, win),
      locks,
      windowTarget: win,
    });
    await tab.ensureGateHydrated("corrupt-gate");
    const corruptState = tab.getGateCommand("corrupt-gate");
    expect(corruptState?.status).toBe("uncertain");
    expect(await tab.beginGateCommand("corrupt-gate", "horn")).toBeNull();
    if (corruptState?.status === "uncertain") {
      expect(await tab.acknowledgeGateCommand("corrupt-gate", corruptState)).toBe(true);
      expect(tab.getGateCommand("corrupt-gate")).toBeNull();
    }
    tab.dispose();

    const throwingStorage: InterlockStorage = {
      getItem: () => {
        throw new Error("SecurityError");
      },
      setItem: () => {
        throw new Error("QuotaExceededError");
      },
      removeItem: () => {
        throw new Error("SecurityError");
      },
    };
    const blockedTab = createGateCommandInterlock({
      tabId: "tab-blocked",
      storage: throwingStorage,
      locks,
      windowTarget: bus.makeTarget(),
    });
    await blockedTab.ensureGateHydrated("blocked-gate");
    expect(await blockedTab.beginGateCommand("blocked-gate", "level")).toBeNull();
    blockedTab.dispose();
  });

  test("fails closed when Web Locks are unavailable or reject (zero simultaneous dispatches)", async () => {
    const base = createMemoryStorage();
    const bus = createEventBus();
    const winA = bus.makeTarget();
    const winB = bus.makeTarget();
    const tabA = createGateCommandInterlock({
      tabId: "tab-a",
      storage: createSharedStorageWithEvents(bus, base, winA),
      locks: null,
      windowTarget: winA,
    });
    const tabB = createGateCommandInterlock({
      tabId: "tab-b",
      storage: createSharedStorageWithEvents(bus, base, winB),
      locks: null,
      windowTarget: winB,
    });
    await Promise.all([
      tabA.ensureGateHydrated("gate-1"),
      tabB.ensureGateHydrated("gate-1"),
    ]);
    expect(tabA.isGateInterlockReady("gate-1")).toBe(false);
    expect(tabB.isGateInterlockReady("gate-1")).toBe(false);
    const [a, b] = await Promise.all([
      tabA.beginGateCommand("gate-1", "level"),
      tabB.beginGateCommand("gate-1", "horn"),
    ]);
    expect(a).toBeNull();
    expect(b).toBeNull();
    tabA.dispose();
    tabB.dispose();

    const rejectingLocks: InterlockLockManager = {
      request: () => Promise.reject(new Error("SecurityError")),
    };
    const rejectedTab = createGateCommandInterlock({
      tabId: "tab-reject",
      storage: base,
      locks: rejectingLocks,
      windowTarget: bus.makeTarget(),
    });
    await rejectedTab.ensureGateHydrated("gate-1");
    expect(rejectedTab.isGateInterlockReady("gate-1")).toBe(false);
    expect(await rejectedTab.beginGateCommand("gate-1", "level")).toBeNull();
    rejectedTab.dispose();
  });

  test("cancelled beforeunload does not release live owner lock; clearing storage cannot bypass live owner", async () => {
    const base = createMemoryStorage();
    const locks = createSharedLockManager();
    const bus = createEventBus();
    const winA = bus.makeTarget();
    const winB = bus.makeTarget();
    const tabA = createGateCommandInterlock({
      tabId: "tab-a",
      storage: createSharedStorageWithEvents(bus, base, winA),
      locks,
      windowTarget: winA,
    });
    const tabB = createGateCommandInterlock({
      tabId: "tab-b",
      storage: createSharedStorageWithEvents(bus, base, winB),
      locks,
      windowTarget: winB,
    });
    await Promise.all([
      tabA.ensureGateHydrated("gate-1"),
      tabB.ensureGateHydrated("gate-1"),
    ]);

    const attemptId = await tabA.beginGateCommand("gate-1", "level");
    expect(attemptId).not.toBeNull();

    // Cancelled beforeunload must leave live owner intact.
    bus.emitBeforeUnload(winA);
    await tabB.reconcileGate("gate-1");
    expect(tabB.getGateCommand("gate-1")?.status).toBe("pending");
    expect(await tabB.beginGateCommand("gate-1", "horn")).toBeNull();

    // Wiping localStorage while Tab A holds the live owner lock MUST NOT unlock Tab B.
    base.data.clear();
    bus.emitStorage(winA, "sgc:gate-command-interlock:v1:gate-1", null);
    await tabB.reconcileGate("gate-1");
    expect(tabB.getGateCommand("gate-1")?.status).toBe("pending");
    expect(await tabB.beginGateCommand("gate-1", "horn")).toBeNull();

    // Tab A settling uncertain re-persists uncertainty so Tab B sees uncertain.
    expect(
      await tabA.settleGateCommand("gate-1", attemptId!, {
        status: "uncertain",
        diagnostic: "fault",
      }),
    ).toBe(true);
    expect(tabB.getGateCommand("gate-1")?.status).toBe("uncertain");

    tabA.dispose();
    tabB.dispose();
  });

  test("failed settlement storage write recovers as uncertain (never permanent pending) and blocked-to-ready notifies subscribers", async () => {
    const base = createMemoryStorage();
    const locks = createSharedLockManager();
    const bus = createEventBus();
    const win = bus.makeTarget();
    let failSet = false;
    let failGet = false;
    const flakyStorage: InterlockStorage = {
      getItem: (k) => {
        if (failGet) throw new Error("transient get");
        return base.getItem(k);
      },
      setItem: (k, v) => {
        if (failSet) throw new Error("QuotaExceededError");
        base.setItem(k, v);
      },
      removeItem: (k) => base.removeItem(k),
    };
    const tab = createGateCommandInterlock({
      tabId: "tab-flaky",
      storage: flakyStorage,
      locks,
      windowTarget: win,
    });
    await tab.ensureGateHydrated("gate-1");
    const attemptId = await tab.beginGateCommand("gate-1", "horn");
    expect(attemptId).not.toBeNull();

    failSet = true;
    await tab.settleGateCommand("gate-1", attemptId!, {
      status: "uncertain",
      diagnostic: "timeout",
    });
    expect(tab.getGateCommand("gate-1")?.status).toBe("uncertain");
    expect(tab.isGateInterlockReady("gate-1")).toBe(false);

    // Storage recovers -> reconcileGate promotes orphaned own pending to uncertain AND notifies readiness change.
    failSet = false;
    const listener = vi.fn();
    tab.subscribeGateCommands(listener);
    await tab.reconcileGate("gate-1");
    expect(tab.isGateInterlockReady("gate-1")).toBe(true);
    expect(tab.getGateCommand("gate-1")?.status).toBe("uncertain");
    expect(listener).toHaveBeenCalled();

    // Blocked-to-ready when command snapshot stays null also notifies subscribers.
    const state = tab.getGateCommand("gate-1");
    if (state?.status === "uncertain") {
      expect(await tab.acknowledgeGateCommand("gate-1", state)).toBe(true);
    }
    failGet = true;
    await tab.reconcileGate("gate-1");
    expect(tab.isGateInterlockReady("gate-1")).toBe(false);
    listener.mockClear();
    failGet = false;
    await tab.reconcileGate("gate-1");
    expect(tab.isGateInterlockReady("gate-1")).toBe(true);
    expect(listener).toHaveBeenCalled();
    tab.dispose();
  });

  test("queued acquisition and acknowledgement re-check canProceed and pagehide inside txLock", async () => {
    const base = createMemoryStorage();
    const locks = createSharedLockManager();
    const bus = createEventBus();
    const win = bus.makeTarget();
    const tab = createGateCommandInterlock({
      tabId: "tab-recheck",
      storage: createSharedStorageWithEvents(bus, base, win),
      locks,
      windowTarget: win,
    });
    await tab.ensureGateHydrated("gate-1");

    // Hold the gate txLock externally while beginGateCommand queues, then flip eligibility false.
    let releaseTx!: () => void;
    const txHeld = locks.request("sgc-gate-cmd-tx:v1:gate-1", () => new Promise<void>((r) => {
      releaseTx = r;
    }));
    let eligible = true;
    const pendingAcquire = tab.beginGateCommand("gate-1", "level", () => eligible);
    eligible = false;
    releaseTx();
    await txHeld;
    expect(await pendingAcquire).toBeNull();
    expect(tab.getGateCommand("gate-1")).toBeNull();

    // Same for queued acknowledgeGateCommand when role eligibility drops before txLock is granted.
    eligible = true;
    const attemptId = await tab.beginGateCommand("gate-1", "horn");
    await tab.settleGateCommand("gate-1", attemptId!, {
      status: "uncertain",
      diagnostic: null,
    });
    const uncertain = tab.getGateCommand("gate-1");
    expect(uncertain?.status).toBe("uncertain");
    let releaseAckTx!: () => void;
    const ackTxHeld = locks.request("sgc-gate-cmd-tx:v1:gate-1", () => new Promise<void>((r) => {
      releaseAckTx = r;
    }));
    let roleStillAllowed = true;
    const pendingAck = tab.acknowledgeGateCommand(
      "gate-1",
      uncertain as Extract<typeof uncertain, { status: "uncertain" }>,
      () => roleStillAllowed,
    );
    roleStillAllowed = false;
    releaseAckTx();
    await ackTxHeld;
    expect(await pendingAck).toBe(false);
    expect(tab.getGateCommand("gate-1")?.status).toBe("uncertain");
    tab.dispose();
  });
});
