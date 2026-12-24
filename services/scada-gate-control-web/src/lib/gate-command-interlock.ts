"use client";

type CommandKind = "level" | "horn";

type PendingCommand = {
  readonly status: "pending";
  readonly kind: CommandKind;
  readonly attemptId: symbol;
};

type UncertainCommand = {
  readonly status: "uncertain";
  readonly kind: CommandKind;
  readonly attemptId: symbol;
  readonly statusReadWatermark: number;
  readonly diagnostic: string | null;
};

type CommandState = PendingCommand | UncertainCommand;

type CommandOutcome =
  | { readonly status: "known" }
  | { readonly status: "uncertain"; readonly diagnostic: string | null };

const commands = new Map<string, CommandState>();
const listeners = new Set<() => void>();
let latestStatusRead = 0;

function notifyListeners(): void {
  for (const listener of listeners) listener();
}

export function subscribeGateCommands(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getGateCommand(gateId: string): CommandState | null {
  return commands.get(gateId) ?? null;
}

export function startGateStatusRead(): number {
  latestStatusRead += 1;
  return latestStatusRead;
}

export function beginGateCommand(
  gateId: string,
  kind: CommandKind,
): symbol | null {
  if (commands.has(gateId)) return null;
  const attemptId = Symbol(gateId);
  commands.set(gateId, { status: "pending", kind, attemptId });
  notifyListeners();
  return attemptId;
}

export function settleGateCommand(
  gateId: string,
  attemptId: symbol,
  outcome: CommandOutcome,
): boolean {
  const pending = commands.get(gateId);
  if (!pending || pending.status !== "pending" || pending.attemptId !== attemptId) {
    return false;
  }
  if (outcome.status === "known") {
    commands.delete(gateId);
  } else {
    commands.set(gateId, {
      status: "uncertain",
      kind: pending.kind,
      attemptId,
      statusReadWatermark: latestStatusRead,
      diagnostic: outcome.diagnostic,
    });
  }
  notifyListeners();
  return true;
}

export function acknowledgeGateCommand(
  gateId: string,
  uncertain: UncertainCommand,
): boolean {
  if (commands.get(gateId) !== uncertain) return false;
  commands.delete(gateId);
  notifyListeners();
  return true;
}
