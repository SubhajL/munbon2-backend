import { execFileSync } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import { getSmartfarmProcesses } from './build-smartfarm-config';
import {
  readTrackedOutboxMigrationManifest,
  validateSmartfarmPreflight,
} from './smartfarm-deployment-preflight';

const REPO_ROOT = path.resolve(
  __dirname,
  path.basename(__dirname) === 'dist' ? '../../..' : '../..',
);

const REQUIRED_PATHS = [
  'services/smartfarm-water-control/src/index.js',
  'services/smartfarm-water-control/src/runtime/smartfarmRuntime.js',
  'services/smartfarm-water-control/scripts/start-smartfarm-workers.js',
  'services/smartfarm-water-control/scripts/listen-worker.js',
  'services/smartfarm-water-control/scripts/run-waterlevel-listener.js',
  'services/smartfarm-water-control/scripts/start-zip-watcher.js',
  'services/smartfarm-water-control/scripts/apply-outbox-migrations.js',
  'services/smartfarm-water-control/migrations/outbox/manifest.json',
  'infra/pm2/dist/build-smartfarm-config.js',
] as const;

function argument(name: string): string | undefined {
  const index = process.argv.indexOf(`--${name}`);
  return index === -1 ? undefined : process.argv[index + 1];
}

function readJson(pathname: string): unknown {
  const stat = fs.statSync(pathname);
  if (!stat.isFile() || stat.size > 1024 * 1024) {
    throw new Error('evidence file is invalid');
  }
  return JSON.parse(fs.readFileSync(pathname, 'utf8')) as unknown;
}

function runReadOnlyTimescalePsql(query: string): string {
  const connection = process.env.TIMESCALE_URL;
  if (!connection) {
    throw new Error('TIMESCALE_URL is required for live read-only outbox database probe');
  }
  let parsed: URL;
  try {
    parsed = new URL(connection);
  } catch {
    throw new Error('TIMESCALE_URL is invalid');
  }
  if (!['postgres:', 'postgresql:'].includes(parsed.protocol) || !parsed.hostname) {
    throw new Error('TIMESCALE_URL is invalid');
  }
  const inheritedEnv = { ...process.env };
  delete inheritedEnv.TIMESCALE_URL;
  delete inheritedEnv.PGHOSTADDR;
  delete inheritedEnv.PGSERVICE;
  delete inheritedEnv.PGSERVICEFILE;
  delete inheritedEnv.PGPASSFILE;
  const childEnv: NodeJS.ProcessEnv = Object.fromEntries([
    ...Object.entries(inheritedEnv),
    ['PGHOST', parsed.hostname],
    ['PGPORT', parsed.port || '5432'],
    ['PGUSER', decodeURIComponent(parsed.username)],
    ['PGPASSWORD', decodeURIComponent(parsed.password)],
    ['PGDATABASE', decodeURIComponent(parsed.pathname.replace(/^\//u, ''))],
    ['PGOPTIONS', '-c default_transaction_read_only=on -c statement_timeout=2000'],
  ]);
  try {
    return execFileSync('psql', ['--no-psqlrc', '-X', '-At', '-F', '\t', '-c', query], {
      encoding: 'utf8',
      timeout: 5_000,
      maxBuffer: 64 * 1_024,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: childEnv,
    });
  } catch {
    throw new Error('read-only outbox database probe failed');
  }
}

function appliedOutboxMigrations(pathname?: string): Record<string, string> {
  if (pathname) {
    const source = readJson(pathname);
    if (Array.isArray(source)) {
      return Object.fromEntries(
        source.map(row => {
          const value = row as { migration_id?: unknown; checksum?: unknown };
          if (typeof value.migration_id !== 'string' || typeof value.checksum !== 'string') {
            throw new Error('applied outbox migration evidence is invalid');
          }
          return [value.migration_id, value.checksum];
        }),
      );
    }
    if (typeof source === 'object' && source !== null) {
      return source as Record<string, string>;
    }
    throw new Error('applied outbox migration evidence is invalid');
  }
  const rows = runReadOnlyTimescalePsql(
    'SELECT migration_id, checksum FROM water_control_smartfarm.outbox_schema_migrations ORDER BY migration_id',
  );
  return Object.fromEntries(
    rows
      .trim()
      .split('\n')
      .filter(Boolean)
      .map(line => {
        const columns = line.split('\t');
        if (columns.length !== 2) {
          throw new Error('applied outbox migration evidence is invalid');
        }
        return columns;
      }),
  );
}

function producerEvidence(pathname?: string): {
  triggers: Record<string, boolean>;
  columns: Record<string, boolean>;
} {
  if (pathname) {
    const raw = readJson(pathname);
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
      throw new Error('producer evidence file must be a JSON object');
    }
    const source = raw as {
      triggers?: Record<string, boolean>;
      columns?: Record<string, boolean>;
    };
    return {
      triggers: source.triggers || {},
      columns: source.columns || {},
    };
  }
  const triggerRows = runReadOnlyTimescalePsql(
    "SELECT tgname FROM pg_trigger WHERE ((tgrelid = to_regclass('public.moisture_readings') AND tgname = 'trigger_outbox_moisture_reading') OR (tgrelid = to_regclass('public.water_level_readings') AND tgname = 'trigger_outbox_water_level_reading')) AND NOT tgisinternal AND tgenabled <> 'D'",
  );
  const presentTriggers = new Set(triggerRows.trim().split('\n').filter(Boolean));
  const columnRows = runReadOnlyTimescalePsql(
    "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND ((table_name = 'moisture_readings' AND column_name = 'moisture_surface_pct') OR (table_name = 'water_level_readings' AND column_name = 'level_cm'))",
  );
  const presentColumns = new Set(columnRows.trim().split('\n').filter(Boolean));
  return {
    triggers: {
      trigger_outbox_moisture_reading: presentTriggers.has('trigger_outbox_moisture_reading'),
      trigger_outbox_water_level_reading: presentTriggers.has('trigger_outbox_water_level_reading'),
    },
    columns: {
      moisture_surface_pct: presentColumns.has('moisture_surface_pct'),
      level_cm: presentColumns.has('level_cm'),
    },
  };
}

function git(...args: string[]): string {
  try {
    return execFileSync('git', args, {
      cwd: REPO_ROOT,
      encoding: 'utf8',
      timeout: 5_000,
      maxBuffer: 64 * 1024,
      stdio: ['ignore', 'pipe', 'pipe'],
    }).trim();
  } catch {
    throw new Error('release git probe failed');
  }
}

function fileExists(relative: string): boolean {
  const fullPath = path.join(REPO_ROOT, relative);
  return fs.existsSync(fullPath) && fs.lstatSync(fullPath).isFile();
}

function main(): void {
  const expectedCommit = argument('expected-commit');
  if (!expectedCommit) {
    throw new Error('--expected-commit is required');
  }
  const producer = producerEvidence(argument('producer-evidence'));
  const report = validateSmartfarmPreflight({
    expectedCommit,
    actualCommit: git('rev-parse', 'HEAD'),
    trackedTreeClean: git('status', '--porcelain', '--untracked-files=no') === '',
    trackedOutboxMigrations: readTrackedOutboxMigrationManifest(REPO_ROOT),
    appliedOutboxMigrations: appliedOutboxMigrations(argument('applied-migrations')),
    producerTriggersPresent: producer.triggers,
    sourceColumnsPresent: producer.columns,
    requiredFiles: Object.fromEntries(
      REQUIRED_PATHS.map(relative => [relative, fileExists(relative)]),
    ),
    processes: getSmartfarmProcesses(),
  });
  process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
}

try {
  main();
} catch (error) {
  process.stderr.write(
    `smartfarm preflight failed: ${error instanceof Error ? error.message : 'unknown failure'}\n`,
  );
  process.exitCode = 1;
}
