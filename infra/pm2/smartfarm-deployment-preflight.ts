import { createHash } from 'crypto';
import * as fs from 'fs';
import * as path from 'path';

export type SmartfarmProcessSpec = {
  readonly name: string;
  readonly script: string;
  readonly cwd?: string;
  readonly env?: Record<string, string>;
};

export type SmartfarmPreflightInput = {
  readonly expectedCommit: string;
  readonly actualCommit: string;
  readonly trackedTreeClean: boolean;
  readonly trackedOutboxMigrations: Readonly<Record<string, string>>;
  readonly appliedOutboxMigrations: Readonly<Record<string, string>>;
  readonly producerTriggersPresent: Readonly<Record<string, boolean>>;
  readonly sourceColumnsPresent: Readonly<Record<string, boolean>>;
  readonly requiredFiles: Readonly<Record<string, boolean>>;
  readonly processes: readonly SmartfarmProcessSpec[];
};

export type SmartfarmPreflightReport = {
  readonly approved: true;
  readonly role: 'smartfarm';
  readonly commit: string;
  readonly latestOutboxMigration: string | null;
  readonly processNames: readonly string[];
  readonly commandGates: {
    readonly SMARTFARM_ALLOW_VALVE_COMMANDS: 'false';
    readonly SMARTFARM_HTTP_HOST: '127.0.0.1';
  };
};

const SHA256 = /^[0-9a-f]{64}$/;
const COMMIT_SHA = /^[0-9a-f]{40}$/;
const REQUIRED_OUTBOX_MIGRATION = '001_sensor_delivery_state';
const REQUIRED_TRIGGERS = [
  'trigger_outbox_moisture_reading',
  'trigger_outbox_water_level_reading',
] as const;
const REQUIRED_SOURCE_COLUMNS = ['moisture_surface_pct', 'level_cm'] as const;

export function readTrackedOutboxMigrationManifest(repoRoot: string): Record<string, string> {
  const directory = path.join(
    repoRoot,
    'services',
    'smartfarm-water-control',
    'migrations',
    'outbox',
  );
  const ids = fs
    .readdirSync(directory)
    .filter(name => name.endsWith('.up.sql'))
    .map(name => name.slice(0, -'.up.sql'.length))
    .sort();
  const computed = Object.fromEntries(
    ids.map(id => {
      const up = fs.readFileSync(path.join(directory, `${id}.up.sql`), 'utf8');
      const downPath = path.join(directory, `${id}.down.sql`);
      if (!fs.existsSync(downPath)) {
        throw new Error('tracked outbox migration pair is incomplete');
      }
      const down = fs.readFileSync(downPath, 'utf8');
      return [id, createHash('sha256').update(`up\0${up}\0down\0${down}`).digest('hex')];
    }),
  );
  const manifestPath = path.join(directory, 'manifest.json');
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8')) as Record<string, string>;
  const computedEntries = Object.entries(computed).sort(([l], [r]) => l.localeCompare(r));
  const manifestEntries = Object.entries(manifest).sort(([l], [r]) => l.localeCompare(r));
  if (JSON.stringify(computedEntries) !== JSON.stringify(manifestEntries)) {
    throw new Error('tracked outbox migration manifest.json drift');
  }
  return computed;
}

function assertOutboxMigrationParity(
  tracked: Readonly<Record<string, string>>,
  applied: Readonly<Record<string, string>>,
): string[] {
  const trackedEntries = Object.entries(tracked).sort(([left], [right]) =>
    left.localeCompare(right),
  );
  const appliedEntries = Object.entries(applied).sort(([left], [right]) =>
    left.localeCompare(right),
  );
  if (
    trackedEntries.length === 0 ||
    !trackedEntries.some(([id]) => id === REQUIRED_OUTBOX_MIGRATION) ||
    trackedEntries.some(([, checksum]) => !SHA256.test(checksum)) ||
    JSON.stringify(trackedEntries) !== JSON.stringify(appliedEntries)
  ) {
    throw new Error('outbox migration manifest mismatch');
  }
  return trackedEntries.map(([id]) => id);
}

function uniqueProcess(
  processes: readonly SmartfarmProcessSpec[],
  name: string,
): SmartfarmProcessSpec {
  const matches = processes.filter(candidate => candidate.name === name);
  if (matches.length !== 1) {
    throw new Error(`required ${name} process must be unique`);
  }
  return matches[0];
}

export function validateSmartfarmPreflight(
  input: SmartfarmPreflightInput,
): SmartfarmPreflightReport {
  if (!COMMIT_SHA.test(input.expectedCommit) || !COMMIT_SHA.test(input.actualCommit)) {
    throw new Error('release commit must be a full lowercase SHA');
  }
  if (input.expectedCommit !== input.actualCommit) {
    throw new Error('release commit mismatch');
  }
  if (!input.trackedTreeClean) {
    throw new Error('tracked release tree is dirty');
  }
  if (
    Object.keys(input.requiredFiles).length === 0 ||
    Object.values(input.requiredFiles).some(present => !present)
  ) {
    throw new Error('required smartfarm release file is missing');
  }

  const migrationIds = assertOutboxMigrationParity(
    input.trackedOutboxMigrations,
    input.appliedOutboxMigrations,
  );

  for (const trigger of REQUIRED_TRIGGERS) {
    if (input.producerTriggersPresent[trigger] !== true) {
      throw new Error(`required producer trigger missing: ${trigger}`);
    }
  }
  for (const column of REQUIRED_SOURCE_COLUMNS) {
    if (input.sourceColumnsPresent[column] !== true) {
      throw new Error(`required source column missing: ${column}`);
    }
  }

  if (input.processes.length !== 2) {
    throw new Error('smartfarm PM2 topology must contain exactly two processes');
  }

  const api = uniqueProcess(input.processes, 'smartfarm-api');
  const workers = uniqueProcess(input.processes, 'smartfarm-workers');

  if (
    api.script !== 'src/index.js' ||
    api.env?.SMARTFARM_ALLOW_VALVE_COMMANDS !== 'false' ||
    api.env?.SMARTFARM_SKIP_DOTENV !== 'true' ||
    api.env?.SMARTFARM_RUNTIME_MODE !== 'api' ||
    api.env?.ENABLE_CONTROL_CRON !== 'false' ||
    api.env?.ENABLE_PLANNING_CRON !== 'false' ||
    api.env?.ENABLE_PROGRESS_CRON !== 'false' ||
    api.env?.OUTBOX_CLEANUP_ENABLED !== 'false'
  ) {
    throw new Error('smartfarm-api is not dark');
  }
  if (api.cwd && !api.cwd.endsWith(path.join('services', 'smartfarm-water-control'))) {
    throw new Error('smartfarm-api cwd must target services/smartfarm-water-control');
  }
  if (workers.cwd && !workers.cwd.endsWith(path.join('services', 'smartfarm-water-control'))) {
    throw new Error('smartfarm-workers cwd must target services/smartfarm-water-control');
  }
  if (api.env?.SMARTFARM_HTTP_HOST !== '127.0.0.1') {
    throw new Error('smartfarm-api listener must be loopback only');
  }
  if (api.env?.ENABLE_OUTBOX_POLLER !== 'false' || api.env?.ENABLE_DB_LISTENER !== 'false') {
    throw new Error('smartfarm-api must not duplicate sensor consumer ownership');
  }
  if (
    workers.script !== 'scripts/start-smartfarm-workers.js' ||
    workers.env?.SMARTFARM_ALLOW_VALVE_COMMANDS !== 'false' ||
    workers.env?.SMARTFARM_SKIP_DOTENV !== 'true' ||
    workers.env?.ENABLE_OUTBOX_POLLER !== 'true'
  ) {
    throw new Error('smartfarm-workers is not dark or lacks single outbox consumer ownership');
  }

  for (const proc of [api, workers]) {
    if (proc.env && Object.keys(proc.env).some(key => key.startsWith('MSSQL_'))) {
      throw new Error('dark smartfarm process must not carry MSSQL environment variables');
    }
  }

  return {
    approved: true,
    role: 'smartfarm',
    commit: input.actualCommit,
    latestOutboxMigration: migrationIds.at(-1) ?? null,
    processNames: [api.name, workers.name],
    commandGates: {
      SMARTFARM_ALLOW_VALVE_COMMANDS: 'false',
      SMARTFARM_HTTP_HOST: '127.0.0.1',
    },
  };
}
