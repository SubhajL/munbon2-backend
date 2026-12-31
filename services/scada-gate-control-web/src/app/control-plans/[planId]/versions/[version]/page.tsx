"use client";

import { useMemo, useState } from "react";
import { useParams } from "next/navigation";
import { usePolling } from "@/hooks/usePolling";
import { useAuth } from "@/components/AuthProvider";
import { RequireAuth } from "@/components/RequireAuth";
import {
  ControlPlanDetail,
  type ControlPlanDetailData,
} from "@/components/ControlPlanDetail";
import { ControlAuthorityPanel } from "@/components/ControlAuthorityPanel";
import type { AuthorityActionSubmission } from "@/components/AuthorityActionDialog";
import { createControlAuthorityClient } from "@/lib/control-authority-api";
import type { ControlAuthorityDashboard } from "@/lib/control-authority-proxy";
import {
  createControlPlansClient,
  type ExecutionState,
} from "@/lib/control-plans-api";

const POLL_MS = 5000;
const UUID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const POSITIVE_DECIMAL_INT = /^[1-9]\d*$/;

type PlanProjectionData = Omit<ControlPlanDetailData, "executionState">;
type AuthorityProjectionData = {
  authority: ControlAuthorityDashboard;
  executionState: ExecutionState;
};

function parsePlanParams(
  rawPlanId: string | undefined,
  rawVersion: string | undefined,
): { planId: string; version: number } | null {
  if (
    typeof rawPlanId !== "string" ||
    !UUID.test(rawPlanId) ||
    typeof rawVersion !== "string" ||
    !POSITIVE_DECIMAL_INT.test(rawVersion)
  ) {
    return null;
  }
  const version = Number(rawVersion);
  if (!Number.isSafeInteger(version) || version <= 0) return null;
  return { planId: rawPlanId.toLowerCase(), version };
}

export default function ControlPlanDetailPage() {
  const params = useParams<{ planId: string; version: string }>();
  const parsed = parsePlanParams(params.planId, params.version);
  return (
    <RequireAuth>
      {parsed ? (
        /* key on the route so a client-side navigation to another plan RESETS poll & dialog state. */
        <DetailContent
          key={`${parsed.planId}:${parsed.version}`}
          planId={parsed.planId}
          version={parsed.version}
        />
      ) : (
        <main className="p-4">
          <h1 className="text-lg font-semibold">Shadow control plan</h1>
          <p
            role="alert"
            className="text-sm"
            style={{ color: "var(--color-offline)" }}
          >
            Invalid plan identifier or version.
          </p>
        </main>
      )}
    </RequireAuth>
  );
}

function DetailContent({
  planId,
  version,
}: {
  planId: string;
  version: number;
}) {
  const { getToken, refresh, session } = useAuth();
  const [mutationPending, setMutationPending] = useState(false);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const client = useMemo(
    () => createControlPlansClient({ getToken, onUnauthorized: refresh }),
    [getToken, refresh],
  );
  const authorityClient = useMemo(
    () => createControlAuthorityClient({ getToken, onUnauthorized: refresh }),
    [getToken, refresh],
  );
  const pollKey = `${planId}:${version}`;

  const planPoll = usePolling<PlanProjectionData>(
    async (signal) => {
      const snapshot = await client.getDetailSnapshot(planId, version, signal);
      return {
        planId: snapshot.plan_id,
        planVersion: snapshot.plan_version,
        lifecycleState: snapshot.lifecycle_state,
        coverage: snapshot.coverage,
        timeline: snapshot.timeline,
        observations: snapshot.observations,
      };
    },
    POLL_MS,
    true,
    pollKey,
  );
  const authorityPoll = usePolling<AuthorityProjectionData>(
    async (signal) => {
      const [authority, executionState] = await Promise.all([
        authorityClient.read(planId, version, signal),
        client.getDetailExecutionState(planId, version, signal),
      ]);
      return { authority, executionState };
    },
    POLL_MS,
    true,
    pollKey,
  );

  const handleAction = async (
    submission: AuthorityActionSubmission,
  ): Promise<void> => {
    setMutationPending(true);
    setMutationError(null);
    try {
      await authorityClient.mutate(
        submission.mutation,
        submission.confirmation,
        submission.stepUpCode,
      );
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "Authority action failed";
      setMutationError(message);
      throw error;
    } finally {
      setMutationPending(false);
    }
  };

  return (
    <main className="p-4">
      <h1 className="text-lg font-semibold">Shadow control plan</h1>
      {planPoll.error && (
        <p
          role="alert"
          className="mt-1 text-sm"
          style={{ color: "var(--color-offline)" }}
        >
          {planPoll.data
            ? "Last refresh failed — the figures below may be STALE."
            : `Failed to load shadow plan: ${planPoll.error.message}`}
        </p>
      )}
      {authorityPoll.error && !authorityPoll.data && (
        <p
          role="alert"
          className="mt-1 text-sm"
          style={{ color: "var(--color-offline)" }}
        >
          Failed to load execution authority: {authorityPoll.error.message}
        </p>
      )}
      {planPoll.loading && !planPoll.data && (
        <p role="status" className="mt-1 text-sm text-fg-muted">
          Loading shadow plan…
        </p>
      )}
      {planPoll.data && authorityPoll.data && (
        <div
          className="mt-3"
          aria-busy={planPoll.error || authorityPoll.error ? true : undefined}
          data-stale={planPoll.error || authorityPoll.error ? "true" : undefined}
        >
          <ControlPlanDetail
            data={{
              ...planPoll.data,
              executionState: authorityPoll.data.executionState,
            }}
            stale={planPoll.error !== null || authorityPoll.error !== null}
          />
        </div>
      )}
      {authorityPoll.data && (
        <div className="mt-4">
          <ControlAuthorityPanel
            dashboard={authorityPoll.data.authority}
            role={session?.user.role ?? "viewer"}
            isHeld={authorityPoll.data.executionState.is_held}
            stale={authorityPoll.error !== null}
            pending={mutationPending}
            error={mutationError}
            onAction={handleAction}
          />
        </div>
      )}
    </main>
  );
}
