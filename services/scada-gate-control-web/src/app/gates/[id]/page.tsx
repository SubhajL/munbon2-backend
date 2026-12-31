"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useParams } from "next/navigation";
import {
  ApiError,
  createApiClient,
  type CommandResult,
  type GateLevel,
  type GateStatus,
} from "@/lib/api";
import { validateGateId } from "@/lib/gates";
import {
  acknowledgeGateCommand,
  beginGateCommand,
  cancelGateCommand,
  ensureGateHydrated,
  getGateCommand,
  isGateInterlockReady,
  reconcileGate,
  settleGateCommand,
  startGateStatusRead,
  subscribeGateCommands,
  type UncertainCommand,
} from "@/lib/gate-command-interlock";
import { usePolling } from "@/hooks/usePolling";
import { canCommand as canCommandRole } from "@/lib/role";
import { useAuth } from "@/components/AuthProvider";
import { RequireAuth } from "@/components/RequireAuth";
import { GateDetailHeader } from "@/components/GateDetailHeader";
import { LevelSensors } from "@/components/LevelSensors";
import { SidePanel } from "@/components/SidePanel";
import { ConfirmCommandModal } from "@/components/ConfirmCommandModal";

const POLL_MS = 3000;

function resultMessage(result: CommandResult): string {
  if (result.status === "accepted") {
    return result.pending
      ? "สั่งงานแล้ว กำลังดำเนินการ… (pending)"
      : "สั่งงานสำเร็จ (accepted)";
  }
  if (result.status === "rejected")
    return `ถูกปฏิเสธ (rejected): ${result.reason}`;
  return `ผิดพลาด (error): ${result.error}`;
}

function registerEvidence(status: GateStatus): string {
  return status.registers
    ? `configured:${status.registers.opGate}:${status.registers.gateCf}`
    : "legacy";
}

export default function GateDetailPage() {
  const params = useParams<{ id: string }>();
  let gateId: string | null = null;
  try {
    gateId = validateGateId(decodeURIComponent(params.id));
  } catch {
    gateId = null;
  }
  return (
    <RequireAuth>
      {gateId ? (
        <GateDetailContent key={gateId} gateId={gateId} />
      ) : (
        <main role="alert">Invalid gate ID</main>
      )}
    </RequireAuth>
  );
}

function GateDetailContent({ gateId }: { gateId: string }) {
  const { session, getToken, refresh } = useAuth();
  const client = useMemo(
    () => createApiClient({ getToken, onUnauthorized: refresh }),
    [getToken, refresh],
  );
  const hasRole = canCommandRole(session?.user.role ?? "viewer");

  useEffect(() => {
    void ensureGateHydrated(gateId);
  }, [gateId]);

  const commandState = useSyncExternalStore(
    subscribeGateCommands,
    useCallback(() => getGateCommand(gateId), [gateId]),
    () => null,
  );
  const interlockReady = useSyncExternalStore(
    subscribeGateCommands,
    useCallback(() => isGateInterlockReady(gateId), [gateId]),
    () => false,
  );

  // Periodically reconcile remote pending ownership while locked so a crashed
  // peer tab recovers into uncertain without polling loops or timers when idle.
  useEffect(() => {
    if (commandState?.status !== "pending") return;
    const id = setInterval(() => {
      void reconcileGate(gateId);
    }, POLL_MS);
    return () => clearInterval(id);
  }, [commandState?.status, gateId]);

  const latestCompletedRequest = useRef(0);
  const latestStatus = useRef<GateStatus | null>(null);
  const latestReadFailed = useRef(false);
  const statusPoll = usePolling(
    async (signal) => {
      const request = startGateStatusRead();
      try {
        const data = await client.getGateStatus(gateId, signal);
        if (!signal.aborted && request > latestCompletedRequest.current) {
          latestCompletedRequest.current = request;
          latestStatus.current = data;
          latestReadFailed.current = false;
        }
        return { data, request };
      } catch (error) {
        if (!signal.aborted && request > latestCompletedRequest.current) {
          latestCompletedRequest.current = request;
          latestReadFailed.current = true;
        }
        throw error;
      }
    },
    POLL_MS,
    true,
    gateId,
  );
  const status =
    statusPoll.data?.data.id === gateId ? statusPoll.data.data : null;
  const currentStatus = statusPoll.error ? null : status;
  const gateName = status?.name ?? gateId;
  const currentLevel = (status?.gateLevel.value?.level ??
    null) as GateLevel | null;
  const [message, setMessage] = useState<string | null>(null);
  const unknownOutcome =
    commandState?.status === "uncertain" ? commandState : null;
  const commandPending =
    commandState?.status === "pending" && commandState.kind === "level";
  const hornPending =
    commandState?.status === "pending" && commandState.kind === "horn";
  const mayCommand =
    interlockReady && hasRole && currentStatus !== null && commandState === null;
  const mayAcknowledge =
    interlockReady &&
    hasRole &&
    unknownOutcome !== null &&
    currentStatus !== null &&
    statusPoll.data !== null &&
    statusPoll.data.request > unknownOutcome.statusReadWatermark &&
    currentStatus.connection === "ok";
  const registers = currentStatus?.registers;
  const evidenceKey =
    !currentStatus || !hasRole
      ? "unavailable"
      : registerEvidence(currentStatus);

  // Live eligibility snapshot refreshed after commit so queued async lock
  // acquisitions and acknowledgements re-verify mount/role/status/evidence.
  const liveRef = useRef({
    mounted: true,
    hasRole,
    currentStatus,
    evidenceKey,
    pollRequest: statusPoll.data?.request ?? 0,
  });
  useEffect(() => {
    liveRef.current = {
      mounted: true,
      hasRole,
      currentStatus,
      evidenceKey,
      pollRequest: statusPoll.data?.request ?? 0,
    };
  }, [hasRole, currentStatus, evidenceKey, statusPoll.data?.request]);
  useEffect(() => {
    liveRef.current.mounted = true;
    return () => {
      liveRef.current.mounted = false;
    };
  }, []);

  function isLiveCommandEligible(expectedEvidenceKey: string): boolean {
    const live = liveRef.current;
    const latest = latestStatus.current;
    return (
      live.mounted &&
      live.hasRole &&
      live.currentStatus !== null &&
      live.evidenceKey === expectedEvidenceKey &&
      !latestReadFailed.current &&
      latest?.id === gateId &&
      registerEvidence(latest) === expectedEvidenceKey
    );
  }

  function isLiveAcknowledgeEligible(target: UncertainCommand): boolean {
    const live = liveRef.current;
    return (
      live.mounted &&
      live.hasRole &&
      live.currentStatus !== null &&
      live.currentStatus.connection === "ok" &&
      live.pollRequest > target.statusReadWatermark &&
      !latestReadFailed.current &&
      latestStatus.current === live.currentStatus &&
      live.pollRequest === latestCompletedRequest.current
    );
  }

  async function executeCommand(
    kind: "level" | "horn",
    send: () => Promise<CommandResult>,
  ): Promise<void> {
    const expectedEvidenceKey = evidenceKey;
    if (!mayCommand || !isLiveCommandEligible(expectedEvidenceKey)) return;
    const attemptId = await beginGateCommand(gateId, kind, () =>
      isLiveCommandEligible(expectedEvidenceKey),
    );
    if (!attemptId) return;
    if (!isLiveCommandEligible(expectedEvidenceKey)) {
      await cancelGateCommand(gateId, attemptId);
      return;
    }
    try {
      const result = await send();
      if (result.status === "error") {
        if (
          await settleGateCommand(gateId, attemptId, {
            status: "uncertain",
            diagnostic: result.error,
          })
        ) {
          setMessage(null);
        }
      } else if (
        await settleGateCommand(gateId, attemptId, { status: "known" })
      ) {
        setMessage(resultMessage(result));
      }
    } catch (error) {
      if (error instanceof ApiError && error.knownCommandDenial) {
        if (await settleGateCommand(gateId, attemptId, { status: "known" })) {
          setMessage(`ผิดพลาด (error): ${error.message}`);
        }
      } else if (
        await settleGateCommand(gateId, attemptId, {
          status: "uncertain",
          diagnostic: null,
        })
      ) {
        setMessage(null);
      }
    }
  }

  function confirmLevel(level: GateLevel): Promise<void> {
    return executeCommand("level", () =>
      client.commandLevel(gateId, level, true),
    );
  }

  function commandHorn(enabled: boolean): Promise<void> {
    return executeCommand("horn", () =>
      client.commandHorn(gateId, enabled, true),
    );
  }

  return (
    <main className="flex h-dvh flex-col">
      <GateDetailHeader name={gateName} status={status} />

      <div className="flex flex-1 gap-4 overflow-hidden p-4">
        <section className="relative flex-1 overflow-hidden rounded-2xl border border-border bg-surface-low">
          <div
            className="absolute inset-0 opacity-15"
            style={{
              backgroundImage:
                "linear-gradient(var(--color-border) 1px, transparent 1px), linear-gradient(90deg, var(--color-border) 1px, transparent 1px)",
              backgroundSize: "24px 24px",
            }}
          />
          <span className="absolute bottom-3 left-3 text-xs text-fg-muted">
            ภาพประตูน้ำ (gate image — placeholder)
          </span>
          <p className="absolute left-3 top-3 text-[11px] text-fg-muted">
            คลิกขวาหรือคลิกระดับเพื่อสั่งงาน (right-click or click a level to
            command)
          </p>
          <div className="absolute right-4 top-1/2 w-[280px] -translate-y-1/2">
            <GateLevelControls
              key={evidenceKey}
              gateName={gateName}
              currentLevel={currentLevel}
              registers={registers}
              canCommand={mayCommand}
              pending={commandPending}
              onConfirm={confirmLevel}
            />
          </div>
        </section>

        <SidePanel
          status={status}
          canCommand={mayCommand}
          hornPending={hornPending}
          onHorn={commandHorn}
        />
      </div>

      {message ? (
        <div
          role="status"
          className="absolute bottom-4 left-1/2 -translate-x-1/2 rounded-lg border border-border bg-surface px-4 py-2 text-xs text-fg shadow-lg"
        >
          {message}
        </div>
      ) : null}

      {unknownOutcome ? (
        <div
          role="alert"
          className="absolute bottom-4 right-4 max-w-sm rounded-lg border border-border bg-surface p-4 text-sm text-fg shadow-lg"
        >
          <p>
            ผลการสั่งงานไม่แน่นอน (Command outcome unknown).
            คำสั่งอาจถูกดำเนินการแล้ว กรุณาตรวจสอบสถานะประตูน้ำก่อนยืนยัน (The
            command may have taken effect. Check gate status before
            acknowledging.)
          </p>
          {unknownOutcome.diagnostic !== null ? (
            <p className="mt-2">{unknownOutcome.diagnostic}</p>
          ) : null}
          <button
            type="button"
            disabled={!mayAcknowledge}
            onClick={() => {
              if (mayAcknowledge && isLiveAcknowledgeEligible(unknownOutcome)) {
                void acknowledgeGateCommand(gateId, unknownOutcome, () =>
                  isLiveAcknowledgeEligible(unknownOutcome),
                );
              }
            }}
            className="mt-3 rounded-md border border-border px-3 py-2 disabled:opacity-50"
          >
            ตรวจสอบสถานะประตูแล้ว (I checked gate status)
          </button>
        </div>
      ) : null}
    </main>
  );
}

function GateLevelControls({
  gateName,
  currentLevel,
  registers,
  canCommand,
  pending,
  onConfirm,
}: {
  gateName: string;
  currentLevel: GateLevel | null;
  registers: GateStatus["registers"];
  canCommand: boolean;
  pending: boolean;
  onConfirm: (level: GateLevel) => Promise<void>;
}) {
  const [selectedLevel, setSelectedLevel] = useState<GateLevel | null>(null);
  async function confirm() {
    if (selectedLevel === null || !canCommand) return;
    await onConfirm(selectedLevel);
    setSelectedLevel(null);
  }
  return (
    <>
      <LevelSensors
        currentLevel={currentLevel}
        canCommand={canCommand}
        onCommand={(level) => {
          if (canCommand) setSelectedLevel(level);
        }}
      />
      <ConfirmCommandModal
        open={selectedLevel !== null}
        gateName={gateName}
        level={selectedLevel}
        registers={registers}
        pending={pending || !canCommand}
        onConfirm={confirm}
        onCancel={() => setSelectedLevel(null)}
      />
    </>
  );
}
