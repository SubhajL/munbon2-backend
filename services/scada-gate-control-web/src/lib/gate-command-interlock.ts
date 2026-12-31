"use client";

export type CommandKind = "level" | "horn";

export type PendingCommand = {
  readonly status: "pending";
  readonly kind: CommandKind;
  readonly attemptId: string;
  readonly revision: number;
};

export type UncertainCommand = {
  readonly status: "uncertain";
  readonly kind: CommandKind;
  readonly attemptId: string;
  readonly revision: number;
  readonly statusReadWatermark: number;
  readonly diagnostic: string | null;
};

export type CommandState = PendingCommand | UncertainCommand;

export type CommandOutcome =
  | { readonly status: "known" }
  | { readonly status: "uncertain"; readonly diagnostic: string | null };

export type InterlockStorage = {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
};

export type InterlockLockManager = {
  request<T>(
    name: string,
    callback: (lock: { name: string } | null) => Promise<T> | T,
  ): Promise<T>;
  request<T>(
    name: string,
    options: { ifAvailable?: boolean },
    callback: (lock: { name: string } | null) => Promise<T> | T,
  ): Promise<T>;
};

export type InterlockWindowTarget = {
  addEventListener(type: string, listener: (event: unknown) => void): void;
  removeEventListener(type: string, listener: (event: unknown) => void): void;
};

export type GateCommandInterlockDeps = {
  readonly tabId?: string;
  readonly storage?: InterlockStorage | null;
  readonly locks?: InterlockLockManager | null;
  readonly windowTarget?: InterlockWindowTarget | null;
};

type PersistedRecord = {
  readonly v: 1;
  readonly status: "pending" | "uncertain";
  readonly kind: CommandKind;
  readonly attemptId: string;
  readonly originTabId: string;
  readonly revision: number;
};

type ParseStorageResult =
  | { readonly kind: "absent" }
  | { readonly kind: "valid"; readonly record: PersistedRecord }
  | { readonly kind: "corrupt" }
  | { readonly kind: "blocked" };

type TxResult<T> =
  | { readonly ok: true; readonly value: T }
  | { readonly ok: false };

const STORAGE_PREFIX = "sgc:gate-command-interlock:v1:";
const TX_LOCK_PREFIX = "sgc-gate-cmd-tx:v1:";
const OWNER_LOCK_PREFIX = "sgc-gate-cmd-owner:v1:";
const GATE_OWNER_LOCK_PREFIX = "sgc-gate-cmd-gate-owner:v1:";
const CORRUPT_ATTEMPT_ID = "corrupt-storage-record";
const LIVE_OWNER_MISSING_STORAGE_ID = "live-owner-storage-cleared";

function makeRandomId(prefix: string): string {
  if (
    typeof crypto !== "undefined" &&
    typeof crypto.randomUUID === "function"
  ) {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

function storageKey(gateId: string): string {
  return `${STORAGE_PREFIX}${encodeURIComponent(gateId)}`;
}

function gateIdFromStorageKey(key: string): string | null {
  if (!key.startsWith(STORAGE_PREFIX)) return null;
  try {
    return decodeURIComponent(key.slice(STORAGE_PREFIX.length));
  } catch {
    return null;
  }
}

function ownerLockName(gateId: string, attemptId: string): string {
  return `${OWNER_LOCK_PREFIX}${encodeURIComponent(gateId)}:${attemptId}`;
}

function gateOwnerLockName(gateId: string): string {
  return `${GATE_OWNER_LOCK_PREFIX}${encodeURIComponent(gateId)}`;
}

function txLockName(gateId: string): string {
  return `${TX_LOCK_PREFIX}${encodeURIComponent(gateId)}`;
}

function isPersistedRecord(value: unknown): value is PersistedRecord {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const obj = value as Record<string, unknown>;
  return (
    obj.v === 1 &&
    (obj.status === "pending" || obj.status === "uncertain") &&
    (obj.kind === "level" || obj.kind === "horn") &&
    typeof obj.attemptId === "string" &&
    obj.attemptId.length > 0 &&
    typeof obj.originTabId === "string" &&
    obj.originTabId.length > 0 &&
    typeof obj.revision === "number" &&
    Number.isInteger(obj.revision) &&
    obj.revision >= 1
  );
}

export type GateCommandInterlock = {
  subscribeGateCommands(listener: () => void): () => void;
  getGateCommand(gateId: string): CommandState | null;
  isGateInterlockReady(gateId: string): boolean;
  ensureGateHydrated(gateId: string): Promise<void>;
  reconcileGate(gateId: string): Promise<void>;
  startGateStatusRead(): number;
  beginGateCommand(
    gateId: string,
    kind: CommandKind,
    canProceed?: () => boolean,
  ): Promise<string | null>;
  cancelGateCommand(gateId: string, attemptId: string): Promise<boolean>;
  settleGateCommand(
    gateId: string,
    attemptId: string,
    outcome: CommandOutcome,
  ): Promise<boolean>;
  acknowledgeGateCommand(
    gateId: string,
    uncertain: UncertainCommand,
    canProceed?: () => boolean,
  ): Promise<boolean>;
  dispose(): void;
};

export function createGateCommandInterlock(
  deps: GateCommandInterlockDeps = {},
): GateCommandInterlock {
  const tabId = deps.tabId ?? makeRandomId("tab");
  const explicitStorage = deps.storage !== undefined;
  const resolveStorage = (): InterlockStorage | null => {
    if (explicitStorage) return deps.storage ?? null;
    if (typeof window === "undefined") return null;
    try {
      const candidate = window.localStorage as unknown as
        | Partial<InterlockStorage>
        | undefined;
      if (
        candidate &&
        typeof candidate.getItem === "function" &&
        typeof candidate.setItem === "function" &&
        typeof candidate.removeItem === "function"
      ) {
        return candidate as InterlockStorage;
      }
      return null;
    } catch {
      return null;
    }
  };

  const explicitLocks = deps.locks !== undefined;
  const resolveLocks = (): InterlockLockManager | null => {
    if (explicitLocks) return deps.locks ?? null;
    if (typeof navigator === "undefined") return null;
    try {
      const candidate = (
        navigator as unknown as { locks?: Partial<InterlockLockManager> }
      ).locks;
      return candidate && typeof candidate.request === "function"
        ? (candidate as InterlockLockManager)
        : null;
    } catch {
      return null;
    }
  };

  const windowTarget: InterlockWindowTarget | null =
    deps.windowTarget !== undefined
      ? deps.windowTarget
      : typeof window !== "undefined"
        ? (window as unknown as InterlockWindowTarget)
        : null;

  // Immutable cached snapshots served to useSyncExternalStore without render-time I/O.
  const snapshots = new Map<string, CommandState | null>();
  const hydratedGates = new Set<string>();
  const blockedGates = new Set<string>();
  const inMemoryDiagnostics = new Map<string, string | null>();
  const ownPendingRecords = new Map<string, PersistedRecord>();
  const ownerLockReleases = new Map<string, () => void>();
  const activeAcquisitions = new Set<string>();
  const inTabQueue = new Map<string, Promise<unknown>>();
  const listeners = new Set<() => void>();
  let latestStatusRead = 0;
  let localCounter = 0;
  let pageHidden = false;
  let disposed = false;

  function notifyListeners(): void {
    for (const listener of listeners) listener();
  }

  function isReady(gateId: string): boolean {
    return (
      hydratedGates.has(gateId) &&
      !blockedGates.has(gateId) &&
      resolveStorage() !== null &&
      resolveLocks() !== null
    );
  }

  function readStorage(gateId: string): ParseStorageResult {
    const activeStorage = resolveStorage();
    if (!activeStorage) return { kind: "blocked" };
    let raw: string | null;
    try {
      raw = activeStorage.getItem(storageKey(gateId));
    } catch {
      return { kind: "blocked" };
    }
    if (raw === null) return { kind: "absent" };
    try {
      const parsed: unknown = JSON.parse(raw);
      return isPersistedRecord(parsed)
        ? { kind: "valid", record: parsed }
        : { kind: "corrupt" };
    } catch {
      return { kind: "corrupt" };
    }
  }

  function writeStorage(gateId: string, record: PersistedRecord): boolean {
    const activeStorage = resolveStorage();
    if (!activeStorage) return false;
    try {
      activeStorage.setItem(storageKey(gateId), JSON.stringify(record));
      return true;
    } catch {
      return false;
    }
  }

  function deleteStorage(gateId: string): boolean {
    const activeStorage = resolveStorage();
    if (!activeStorage) return false;
    try {
      activeStorage.removeItem(storageKey(gateId));
      return true;
    } catch {
      return false;
    }
  }

  function releaseOwnerLocks(gateId: string, attemptId: string): void {
    const key = `${gateId}::${attemptId}`;
    const release = ownerLockReleases.get(key);
    if (release) {
      ownerLockReleases.delete(key);
      release();
    }
  }

  async function acquireSingleHeldLock(
    locks: InterlockLockManager,
    name: string,
  ): Promise<(() => void) | null> {
    return new Promise<(() => void) | null>((resolve) => {
      let settled = false;
      void locks
        .request(name, { ifAvailable: true }, (lock) => {
          if (!lock) {
            if (!settled) {
              settled = true;
              resolve(null);
            }
            return;
          }
          return new Promise<void>((releaseLock) => {
            if (!settled) {
              settled = true;
              resolve(releaseLock);
            }
          });
        })
        .catch(() => {
          if (!settled) {
            settled = true;
            resolve(null);
          }
        });
    });
  }

  /**
   * Acquire BOTH an independently discoverable per-gate active owner lock and
   * an attempt-specific owner lock so clearing storage cannot hide a live owner.
   */
  async function acquireOwnerLocks(
    locks: InterlockLockManager,
    gateId: string,
    attemptId: string,
  ): Promise<boolean> {
    const releaseGate = await acquireSingleHeldLock(
      locks,
      gateOwnerLockName(gateId),
    );
    if (!releaseGate) return false;
    const releaseAttempt = await acquireSingleHeldLock(
      locks,
      ownerLockName(gateId, attemptId),
    );
    if (!releaseAttempt) {
      releaseGate();
      return false;
    }
    const key = `${gateId}::${attemptId}`;
    ownerLockReleases.set(key, () => {
      releaseAttempt();
      releaseGate();
    });
    return true;
  }

  async function isLockHeld(
    locks: InterlockLockManager,
    name: string,
  ): Promise<boolean> {
    try {
      return await locks.request(
        name,
        { ifAvailable: true },
        (lock) => lock === null,
      );
    } catch {
      // Fail conservative: treat as held if lock probe itself throws.
      return true;
    }
  }

  async function withGateTx<T>(gateId: string, fn: () => Promise<T>): Promise<T> {
    const prev = inTabQueue.get(gateId) ?? Promise.resolve();
    let releaseLocal!: () => void;
    const next = new Promise<void>((resolve) => {
      releaseLocal = resolve;
    });
    inTabQueue.set(gateId, next);
    await prev;
    try {
      return await fn();
    } finally {
      releaseLocal();
      if (inTabQueue.get(gateId) === next) {
        inTabQueue.delete(gateId);
      }
    }
  }

  async function withCrossTabTx<T>(
    gateId: string,
    fn: (locks: InterlockLockManager) => Promise<T>,
  ): Promise<TxResult<T>> {
    return withGateTx(gateId, async (): Promise<TxResult<T>> => {
      const locks = resolveLocks();
      if (!locks) {
        const prevReady = isReady(gateId);
        blockedGates.add(gateId);
        hydratedGates.add(gateId);
        if (prevReady !== isReady(gateId)) notifyListeners();
        return { ok: false };
      }
      try {
        const value = await locks.request(txLockName(gateId), async () =>
          fn(locks),
        );
        return { ok: true, value };
      } catch {
        blockedGates.add(gateId);
        hydratedGates.add(gateId);
        notifyListeners();
        return { ok: false };
      }
    });
  }

  function applySnapshot(
    gateId: string,
    next: CommandState | null,
  ): boolean {
    const prev = snapshots.get(gateId) ?? null;
    if (prev === next) return false;
    if (
      prev !== null &&
      next !== null &&
      prev.status === next.status &&
      prev.kind === next.kind &&
      prev.attemptId === next.attemptId &&
      prev.revision === next.revision &&
      (prev.status !== "uncertain" ||
        (next.status === "uncertain" &&
          prev.statusReadWatermark === next.statusReadWatermark &&
          prev.diagnostic === next.diagnostic))
    ) {
      return false;
    }
    if (next === null) {
      snapshots.delete(gateId);
      inMemoryDiagnostics.delete(gateId);
    } else {
      snapshots.set(gateId, next);
    }
    return true;
  }

  function toCommandState(
    gateId: string,
    parsed: ParseStorageResult,
  ): CommandState | null {
    const prev = snapshots.get(gateId) ?? null;
    if (parsed.kind === "absent") return null;
    if (parsed.kind === "blocked") {
      blockedGates.add(gateId);
      return prev;
    }
    blockedGates.delete(gateId);
    if (parsed.kind === "corrupt") {
      if (
        prev?.status === "uncertain" &&
        prev.attemptId === CORRUPT_ATTEMPT_ID
      ) {
        return prev;
      }
      return {
        status: "uncertain",
        kind: "level",
        attemptId: CORRUPT_ATTEMPT_ID,
        revision: (prev?.revision ?? 0) + 1,
        statusReadWatermark: latestStatusRead,
        diagnostic: null,
      };
    }
    const { record } = parsed;
    if (record.status === "pending") {
      return {
        status: "pending",
        kind: record.kind,
        attemptId: record.attemptId,
        revision: record.revision,
      };
    }
    // Entering or updating uncertain: preserve watermark ONLY when the exact
    // same (attemptId, revision) was already uncertain in this tab.
    const sameUncertain =
      prev?.status === "uncertain" &&
      prev.attemptId === record.attemptId &&
      prev.revision === record.revision;
    const diagnostic =
      record.originTabId === tabId
        ? (inMemoryDiagnostics.get(gateId) ?? null)
        : null;
    return {
      status: "uncertain",
      kind: record.kind,
      attemptId: record.attemptId,
      revision: record.revision,
      statusReadWatermark: sameUncertain
        ? prev.statusReadWatermark
        : latestStatusRead,
      diagnostic,
    };
  }

  async function reconcileGateLocked(
    gateId: string,
    locks: InterlockLockManager,
  ): Promise<void> {
    const prevReady = isReady(gateId);
    const parsed = readStorage(gateId);
    if (parsed.kind === "blocked") {
      blockedGates.add(gateId);
      hydratedGates.add(gateId);
      if (prevReady !== isReady(gateId)) notifyListeners();
      return;
    }
    blockedGates.delete(gateId);

    // If storage disappeared while a live owner lock is still held for this gate,
    // fail closed as pending rather than treating the gate as unlocked.
    if (parsed.kind === "absent") {
      const liveGateOwner = await isLockHeld(locks, gateOwnerLockName(gateId));
      if (liveGateOwner) {
        const syntheticPending: PendingCommand = {
          status: "pending",
          kind: ownPendingRecords.get(gateId)?.kind ?? "level",
          attemptId:
            ownPendingRecords.get(gateId)?.attemptId ??
            LIVE_OWNER_MISSING_STORAGE_ID,
          revision: 1,
        };
        const changed = applySnapshot(gateId, syntheticPending);
        hydratedGates.add(gateId);
        if (changed || prevReady !== isReady(gateId)) notifyListeners();
        return;
      }
    }

    if (parsed.kind === "valid" && parsed.record.status === "pending") {
      const ownActive =
        parsed.record.originTabId === tabId &&
        ownPendingRecords.get(gateId)?.attemptId === parsed.record.attemptId;
      const alive =
        parsed.record.originTabId === tabId
          ? ownActive
          : await isLockHeld(
              locks,
              ownerLockName(gateId, parsed.record.attemptId),
            );
      if (!alive) {
        const promoted: PersistedRecord = {
          v: 1,
          status: "uncertain",
          kind: parsed.record.kind,
          attemptId: parsed.record.attemptId,
          originTabId: parsed.record.originTabId,
          revision: parsed.record.revision + 1,
        };
        if (writeStorage(gateId, promoted)) {
          const changed = applySnapshot(
            gateId,
            toCommandState(gateId, { kind: "valid", record: promoted }),
          );
          hydratedGates.add(gateId);
          if (changed || prevReady !== isReady(gateId)) notifyListeners();
          return;
        }
        blockedGates.add(gateId);
        hydratedGates.add(gateId);
        notifyListeners();
        return;
      }
    }

    const changed = applySnapshot(gateId, toCommandState(gateId, parsed));
    hydratedGates.add(gateId);
    if (changed || prevReady !== isReady(gateId)) notifyListeners();
  }

  function handleStorageEvent(event: unknown): void {
    if (disposed) return;
    const storageEvent = event as {
      key?: string | null;
      newValue?: string | null;
    } | null;
    if (!storageEvent) return;
    if (storageEvent.key === null || storageEvent.key === undefined) {
      // Storage cleared globally: reconcile every tracked gate against live owner locks.
      for (const gateId of [...hydratedGates]) {
        void reconcileGate(gateId);
      }
      return;
    }
    const gateId = gateIdFromStorageKey(storageEvent.key);
    if (!gateId) return;
    if (storageEvent.newValue === null || storageEvent.newValue === undefined) {
      // Key removal must be verified against the per-gate live owner lock.
      void reconcileGate(gateId);
      return;
    }
    const parsed = readStorage(gateId);
    if (applySnapshot(gateId, toCommandState(gateId, parsed))) {
      notifyListeners();
    }
  }

  function handlePageHide(): void {
    pageHidden = true;
    let changed = false;
    for (const [gateId, record] of [...ownPendingRecords.entries()]) {
      const current = readStorage(gateId);
      const nextRevision =
        current.kind === "valid" && current.record.attemptId === record.attemptId
          ? current.record.revision + 1
          : record.revision + 1;
      const promoted: PersistedRecord = {
        v: 1,
        status: "uncertain",
        kind: record.kind,
        attemptId: record.attemptId,
        originTabId: tabId,
        revision: nextRevision,
      };
      writeStorage(gateId, promoted);
      ownPendingRecords.delete(gateId);
      releaseOwnerLocks(gateId, record.attemptId);
      if (
        applySnapshot(
          gateId,
          toCommandState(gateId, { kind: "valid", record: promoted }),
        )
      ) {
        changed = true;
      }
    }
    if (changed) notifyListeners();
  }

  function handlePageShow(): void {
    if (disposed) return;
    pageHidden = false;
    for (const gateId of [...hydratedGates]) {
      void reconcileGate(gateId);
    }
  }

  if (windowTarget) {
    windowTarget.addEventListener("storage", handleStorageEvent);
    windowTarget.addEventListener("pagehide", handlePageHide);
    windowTarget.addEventListener("pageshow", handlePageShow);
  }

  async function reconcileGate(gateId: string): Promise<void> {
    if (disposed) return;
    await withCrossTabTx(gateId, (locks) => reconcileGateLocked(gateId, locks));
  }

  return {
    subscribeGateCommands(listener: () => void): () => void {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },

    getGateCommand(gateId: string): CommandState | null {
      return snapshots.get(gateId) ?? null;
    },

    isGateInterlockReady(gateId: string): boolean {
      return isReady(gateId);
    },

    async ensureGateHydrated(gateId: string): Promise<void> {
      if (disposed) return;
      await withCrossTabTx(gateId, (locks) =>
        reconcileGateLocked(gateId, locks),
      );
    },

    reconcileGate,

    startGateStatusRead(): number {
      latestStatusRead += 1;
      return latestStatusRead;
    },

    async beginGateCommand(
      gateId: string,
      kind: CommandKind,
      canProceed?: () => boolean,
    ): Promise<string | null> {
      if (disposed || pageHidden || activeAcquisitions.has(gateId)) return null;
      activeAcquisitions.add(gateId);
      try {
        const result = await withCrossTabTx(gateId, async (locks) => {
          await reconcileGateLocked(gateId, locks);
          if (disposed || pageHidden) return null;
          if (canProceed && !canProceed()) return null;
          if (!isReady(gateId)) return null;
          if (snapshots.get(gateId) != null) return null;

          const attemptId = `${tabId}:${++localCounter}:${makeRandomId("cmd")}`;
          const lockAcquired = await acquireOwnerLocks(locks, gateId, attemptId);
          if (!lockAcquired) return null;

          const record: PersistedRecord = {
            v: 1,
            status: "pending",
            kind,
            attemptId,
            originTabId: tabId,
            revision: 1,
          };
          if (!writeStorage(gateId, record)) {
            releaseOwnerLocks(gateId, attemptId);
            blockedGates.add(gateId);
            notifyListeners();
            return null;
          }
          ownPendingRecords.set(gateId, record);
          applySnapshot(
            gateId,
            toCommandState(gateId, { kind: "valid", record }),
          );
          notifyListeners();
          return attemptId;
        });
        return result.ok ? result.value : null;
      } finally {
        activeAcquisitions.delete(gateId);
      }
    },

    async cancelGateCommand(
      gateId: string,
      attemptId: string,
    ): Promise<boolean> {
      const result = await withCrossTabTx(gateId, async (locks) => {
        const own = ownPendingRecords.get(gateId);
        if (!own || own.attemptId !== attemptId) {
          releaseOwnerLocks(gateId, attemptId);
          await reconcileGateLocked(gateId, locks);
          return false;
        }
        ownPendingRecords.delete(gateId);
        releaseOwnerLocks(gateId, attemptId);
        const current = readStorage(gateId);
        if (
          current.kind === "valid" &&
          current.record.status === "pending" &&
          current.record.attemptId === attemptId &&
          current.record.originTabId === tabId
        ) {
          if (!deleteStorage(gateId)) {
            blockedGates.add(gateId);
            notifyListeners();
            return false;
          }
        }
        applySnapshot(gateId, null);
        notifyListeners();
        return true;
      });
      return result.ok ? result.value : false;
    },

    async settleGateCommand(
      gateId: string,
      attemptId: string,
      outcome: CommandOutcome,
    ): Promise<boolean> {
      const result = await withCrossTabTx(gateId, async (locks) => {
        const ownRecord = ownPendingRecords.get(gateId);
        const ownsAttempt = ownRecord?.attemptId === attemptId;
        const current = readStorage(gateId);
        const matchesPersisted =
          current.kind === "valid" &&
          current.record.status === "pending" &&
          current.record.attemptId === attemptId &&
          current.record.originTabId === tabId;

        if (!matchesPersisted && !(ownsAttempt && current.kind === "absent")) {
          releaseOwnerLocks(gateId, attemptId);
          if (ownsAttempt) ownPendingRecords.delete(gateId);
          await reconcileGateLocked(gateId, locks);
          return false;
        }

        const kind = matchesPersisted ? current.record.kind : ownRecord!.kind;
        const nextRevision = matchesPersisted
          ? current.record.revision + 1
          : (ownRecord?.revision ?? 1) + 1;

        ownPendingRecords.delete(gateId);
        releaseOwnerLocks(gateId, attemptId);

        if (outcome.status === "known") {
          if (matchesPersisted && !deleteStorage(gateId)) {
            blockedGates.add(gateId);
            notifyListeners();
            return false;
          }
          applySnapshot(gateId, null);
          notifyListeners();
          return true;
        }

        inMemoryDiagnostics.set(gateId, outcome.diagnostic);
        const nextRecord: PersistedRecord = {
          v: 1,
          status: "uncertain",
          kind,
          attemptId,
          originTabId: tabId,
          revision: nextRevision,
        };
        if (!writeStorage(gateId, nextRecord)) {
          applySnapshot(gateId, {
            status: "uncertain",
            kind,
            attemptId,
            revision: nextRecord.revision,
            statusReadWatermark: latestStatusRead,
            diagnostic: outcome.diagnostic,
          });
          blockedGates.add(gateId);
          notifyListeners();
          return true;
        }
        applySnapshot(
          gateId,
          toCommandState(gateId, { kind: "valid", record: nextRecord }),
        );
        notifyListeners();
        return true;
      });
      return result.ok ? result.value : false;
    },

    async acknowledgeGateCommand(
      gateId: string,
      uncertain: UncertainCommand,
      canProceed?: () => boolean,
    ): Promise<boolean> {
      if (disposed || pageHidden) return false;
      const result = await withCrossTabTx(gateId, async (locks) => {
        if (disposed || pageHidden) return false;
        if (canProceed && !canProceed()) return false;
        const cached = snapshots.get(gateId) ?? null;
        if (cached !== uncertain) return false;

        const current = readStorage(gateId);
        if (uncertain.attemptId === CORRUPT_ATTEMPT_ID) {
          if (current.kind !== "corrupt") {
            await reconcileGateLocked(gateId, locks);
            return false;
          }
          if (!deleteStorage(gateId)) return false;
          applySnapshot(gateId, null);
          notifyListeners();
          return true;
        }

        if (
          current.kind !== "valid" ||
          current.record.status !== "uncertain" ||
          current.record.attemptId !== uncertain.attemptId ||
          current.record.revision !== uncertain.revision
        ) {
          await reconcileGateLocked(gateId, locks);
          return false;
        }

        if (!deleteStorage(gateId)) return false;
        applySnapshot(gateId, null);
        notifyListeners();
        return true;
      });
      return result.ok ? result.value : false;
    },

    dispose(): void {
      disposed = true;
      if (windowTarget) {
        windowTarget.removeEventListener("storage", handleStorageEvent);
        windowTarget.removeEventListener("pagehide", handlePageHide);
        windowTarget.removeEventListener("pageshow", handlePageShow);
      }
      for (const release of ownerLockReleases.values()) release();
      ownerLockReleases.clear();
      ownPendingRecords.clear();
      listeners.clear();
    },
  };
}

const defaultInterlock = createGateCommandInterlock();

export const subscribeGateCommands = defaultInterlock.subscribeGateCommands;
export const getGateCommand = defaultInterlock.getGateCommand;
export const isGateInterlockReady = defaultInterlock.isGateInterlockReady;
export const ensureGateHydrated = defaultInterlock.ensureGateHydrated;
export const reconcileGate = defaultInterlock.reconcileGate;
export const startGateStatusRead = defaultInterlock.startGateStatusRead;
export const beginGateCommand = defaultInterlock.beginGateCommand;
export const cancelGateCommand = defaultInterlock.cancelGateCommand;
export const settleGateCommand = defaultInterlock.settleGateCommand;
export const acknowledgeGateCommand = defaultInterlock.acknowledgeGateCommand;
