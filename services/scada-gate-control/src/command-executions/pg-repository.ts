import { AsyncLocalStorage } from 'async_hooks';
import { createHash } from 'crypto';
import type { Pool, PoolClient } from 'pg';

import { ExecutionLockTimeoutError, KeyedExecutionQueue } from './keyed-lock';
import type {
  CommandExecutionRepository,
  ExecutionOutcomeRecord,
  ExecutionPurpose,
  ExecutionReservation,
  ReserveOutcome,
} from './types';

const DEFAULT_LOCK_TIMEOUT_MS = 15_000;
const DEFAULT_LOCK_POLL_INTERVAL_MS = 25;
const DEFAULT_UNLOCK_TIMEOUT_MS = 5_000;

export type PostgresCommandExecutionRepositoryOptions = {
  readonly lockTimeoutMs?: number;
  readonly lockPollIntervalMs?: number;
  readonly unlockTimeoutMs?: number;
};

/**
 * Deterministic pair of signed 32-bit integers for Postgres
 * `pg_try_advisory_lock(int4, int4)` / `pg_advisory_unlock(int4, int4)`.
 */
export function advisoryLockKeys(idempotencyKey: string): readonly [number, number] {
  const digest = createHash('sha256')
    .update(`scada:command-execution:${idempotencyKey}`, 'utf8')
    .digest();
  return [digest.readInt32BE(0), digest.readInt32BE(4)];
}

function delay(ms: number): Promise<void> {
  return new Promise<void>((resolve) => setTimeout(resolve, ms));
}

function connectWithDeadline(pool: Pool, timeoutMs: number): Promise<PoolClient> {
  if (timeoutMs <= 0) {
    return Promise.reject(new ExecutionLockTimeoutError());
  }
  return new Promise<PoolClient>((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new ExecutionLockTimeoutError());
    }, timeoutMs);

    pool.connect().then(
      (client) => {
        if (settled) {
          client.on('error', () => undefined);
          client.release(new ExecutionLockTimeoutError());
          return;
        }
        settled = true;
        clearTimeout(timer);
        resolve(client);
      },
      (err) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        reject(err);
      },
    );
  });
}

function tryAdvisoryLockWithDeadline(
  client: PoolClient,
  key1: number,
  key2: number,
  timeoutMs: number,
  onTimeout: () => void,
): Promise<boolean> {
  if (timeoutMs <= 0) {
    onTimeout();
    return Promise.reject(new ExecutionLockTimeoutError());
  }
  return new Promise<boolean>((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      onTimeout();
      reject(new ExecutionLockTimeoutError());
    }, timeoutMs);

    client
      .query<{
        acquired: boolean;
      }>('SELECT pg_try_advisory_lock($1::int4, $2::int4) AS acquired', [key1, key2])
      .then(
        (res) => {
          if (settled) {
            onTimeout();
            return;
          }
          settled = true;
          clearTimeout(timer);
          resolve(res.rows[0]?.acquired === true);
        },
        (err) => {
          if (settled) {
            onTimeout();
            return;
          }
          settled = true;
          clearTimeout(timer);
          reject(err);
        },
      );
  });
}

function unlockAdvisoryLockWithDeadline(
  client: PoolClient,
  key1: number,
  key2: number,
  timeoutMs: number,
): Promise<boolean> {
  if (timeoutMs <= 0) {
    return Promise.reject(new ExecutionLockTimeoutError('timed out releasing execution lock'));
  }
  return new Promise<boolean>((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new ExecutionLockTimeoutError('timed out releasing execution lock'));
    }, timeoutMs);

    client
      .query<{
        unlocked: boolean;
      }>('SELECT pg_advisory_unlock($1::int4, $2::int4) AS unlocked', [key1, key2])
      .then(
        (res) => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          resolve(res.rows[0]?.unlocked === true);
        },
        (err) => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          reject(err);
        },
      );
  });
}

const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS scada_command_execution_reservations (
  idempotency_key TEXT PRIMARY KEY,
  intent_id UUID NOT NULL,
  grant_id UUID NOT NULL,
  authority_not_after TIMESTAMPTZ NOT NULL,
  original_intent_content_hash CHAR(64) NOT NULL,
  execution_intent_content_hash CHAR(64) NOT NULL,
  purpose TEXT NOT NULL CHECK (purpose IN ('operator_approved', 'fail_safe_close')),
  reserved_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS scada_command_execution_outcomes (
  idempotency_key TEXT PRIMARY KEY REFERENCES scada_command_execution_reservations(idempotency_key),
  receipt_document TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE OR REPLACE FUNCTION scada_command_execution_rows_are_immutable()
RETURNS trigger AS $function$
BEGIN
  RAISE EXCEPTION 'machine execution evidence is immutable';
END;
$function$ LANGUAGE plpgsql;
DO $triggers$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgname = 'scada_command_execution_reservations_immutable'
      AND tgrelid = 'scada_command_execution_reservations'::regclass
  ) THEN
    CREATE TRIGGER scada_command_execution_reservations_immutable
      BEFORE UPDATE OR DELETE ON scada_command_execution_reservations
      FOR EACH ROW EXECUTE FUNCTION scada_command_execution_rows_are_immutable();
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgname = 'scada_command_execution_outcomes_immutable'
      AND tgrelid = 'scada_command_execution_outcomes'::regclass
  ) THEN
    CREATE TRIGGER scada_command_execution_outcomes_immutable
      BEFORE UPDATE OR DELETE ON scada_command_execution_outcomes
      FOR EACH ROW EXECUTE FUNCTION scada_command_execution_rows_are_immutable();
  END IF;
END;
$triggers$;`;

type ReservationRow = {
  idempotency_key: string;
  intent_id: string;
  grant_id: string;
  authority_not_after: Date | string;
  original_intent_content_hash: string;
  execution_intent_content_hash: string;
  purpose: string;
  reserved_at: Date | string;
};

const RESERVATION_COLUMNS = `idempotency_key, intent_id, grant_id, authority_not_after,
  original_intent_content_hash, execution_intent_content_hash, purpose, reserved_at`;

function reservationFromRow(row: ReservationRow): ExecutionReservation {
  return {
    ...row,
    authority_not_after:
      row.authority_not_after instanceof Date
        ? row.authority_not_after.toISOString()
        : String(row.authority_not_after),
    purpose: row.purpose as ExecutionPurpose,
    reserved_at:
      row.reserved_at instanceof Date ? row.reserved_at.toISOString() : String(row.reserved_at),
  };
}

export class PostgresCommandExecutionRepository implements CommandExecutionRepository {
  private readonly activeClient = new AsyncLocalStorage<PoolClient>();
  private readonly inProcessQueue = new KeyedExecutionQueue();
  private readonly lockTimeoutMs: number;
  private readonly lockPollIntervalMs: number;
  private readonly unlockTimeoutMs: number;

  constructor(
    private readonly pool: Pool,
    opts: PostgresCommandExecutionRepositoryOptions = {},
  ) {
    this.lockTimeoutMs = opts.lockTimeoutMs ?? DEFAULT_LOCK_TIMEOUT_MS;
    this.lockPollIntervalMs = opts.lockPollIntervalMs ?? DEFAULT_LOCK_POLL_INTERVAL_MS;
    this.unlockTimeoutMs =
      opts.unlockTimeoutMs ?? Math.min(this.lockTimeoutMs, DEFAULT_UNLOCK_TIMEOUT_MS);
  }

  private runner(): Pool | PoolClient {
    return this.activeClient.getStore() ?? this.pool;
  }

  async ensureSchema(): Promise<void> {
    await this.pool.query(SCHEMA_SQL);
  }

  async withIdempotencyLock<T>(idempotencyKey: string, fn: () => Promise<T>): Promise<T> {
    const deadlineMs = Date.now() + this.lockTimeoutMs;
    const [key1, key2] = advisoryLockKeys(idempotencyKey);

    return this.inProcessQueue.run(idempotencyKey, this.lockTimeoutMs, async () => {
      for (;;) {
        const remainingForConnect = deadlineMs - Date.now();
        if (remainingForConnect <= 0) {
          throw new ExecutionLockTimeoutError();
        }
        const client = await connectWithDeadline(this.pool, remainingForConnect);
        let clientError: Error | null = null;
        let released = false;
        const onClientError = (err: Error): void => {
          clientError = err;
        };
        client.on('error', onClientError);

        const releaseHealthy = (): void => {
          if (released) return;
          released = true;
          client.off('error', onClientError);
          client.release();
        };

        const destroyClient = (err: Error): void => {
          if (released) return;
          released = true;
          client.off('error', onClientError);
          client.on('error', () => undefined);
          client.release(err);
        };

        const remainingForLock = deadlineMs - Date.now();
        if (remainingForLock <= 0) {
          destroyClient(new ExecutionLockTimeoutError());
          throw new ExecutionLockTimeoutError();
        }

        let acquired = false;
        try {
          acquired = await tryAdvisoryLockWithDeadline(client, key1, key2, remainingForLock, () =>
            destroyClient(new ExecutionLockTimeoutError()),
          );
        } catch (err) {
          destroyClient(err instanceof Error ? err : new Error(String(err)));
          throw err;
        }

        if (acquired) {
          try {
            return await this.activeClient.run(client, fn);
          } finally {
            let destroyErr: Error | null = clientError;
            if (!destroyErr) {
              try {
                const unlocked = await unlockAdvisoryLockWithDeadline(
                  client,
                  key1,
                  key2,
                  this.unlockTimeoutMs,
                );
                if (!unlocked) {
                  destroyErr = new Error('advisory lock unlock returned false');
                }
              } catch (unlockError) {
                destroyErr =
                  unlockError instanceof Error ? unlockError : new Error(String(unlockError));
              }
            }
            if (destroyErr) {
              destroyClient(destroyErr);
            } else {
              releaseHealthy();
            }
          }
        }

        if (clientError) {
          destroyClient(clientError);
        } else {
          releaseHealthy();
        }

        const remainingForSleep = deadlineMs - Date.now();
        if (remainingForSleep <= 0) {
          throw new ExecutionLockTimeoutError();
        }
        await delay(Math.min(this.lockPollIntervalMs, remainingForSleep));
      }
    });
  }

  async getReservation(idempotencyKey: string): Promise<ExecutionReservation | null> {
    const row = (
      await this.runner().query<ReservationRow>(
        `SELECT ${RESERVATION_COLUMNS} FROM scada_command_execution_reservations
         WHERE idempotency_key = $1`,
        [idempotencyKey],
      )
    ).rows[0];
    return row ? reservationFromRow(row) : null;
  }

  async reserveIfAbsent(reservation: ExecutionReservation): Promise<ReserveOutcome> {
    const values = [
      reservation.idempotency_key,
      reservation.intent_id,
      reservation.grant_id,
      reservation.authority_not_after,
      reservation.original_intent_content_hash,
      reservation.execution_intent_content_hash,
      reservation.purpose,
      reservation.reserved_at,
    ];
    const inserted = (
      await this.runner().query<ReservationRow>(
        `INSERT INTO scada_command_execution_reservations (${RESERVATION_COLUMNS})
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
         ON CONFLICT (idempotency_key) DO NOTHING
         RETURNING ${RESERVATION_COLUMNS}`,
        values,
      )
    ).rows[0];
    if (inserted) return { inserted: true, stored: reservationFromRow(inserted) };
    const existing = await this.getReservation(reservation.idempotency_key);
    if (!existing) throw new Error('reservation conflicted but winner could not be read');
    return { inserted: false, stored: existing };
  }

  async getOutcome(idempotencyKey: string): Promise<ExecutionOutcomeRecord | null> {
    const row = (
      await this.runner().query<ExecutionOutcomeRecord>(
        `SELECT idempotency_key, receipt_document FROM scada_command_execution_outcomes
         WHERE idempotency_key = $1`,
        [idempotencyKey],
      )
    ).rows[0];
    return row ?? null;
  }

  async insertOutcomeIfAbsent(outcome: ExecutionOutcomeRecord): Promise<ExecutionOutcomeRecord> {
    const inserted = (
      await this.runner().query<ExecutionOutcomeRecord>(
        `INSERT INTO scada_command_execution_outcomes (idempotency_key, receipt_document)
         VALUES ($1, $2) ON CONFLICT (idempotency_key) DO NOTHING
         RETURNING idempotency_key, receipt_document`,
        [outcome.idempotency_key, outcome.receipt_document],
      )
    ).rows[0];
    if (inserted) return inserted;
    const existing = await this.getOutcome(outcome.idempotency_key);
    if (!existing) throw new Error('outcome conflicted but winner could not be read');
    return existing;
  }
}
