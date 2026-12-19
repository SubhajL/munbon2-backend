import { describe, expect, test } from '@jest/globals';
import {
  validateSmartfarmPreflight,
  type SmartfarmPreflightInput,
} from '../smartfarm-deployment-preflight';

const COMMIT = 'a'.repeat(40);
const CHECKSUM = 'b'.repeat(64);

function validInput(overrides: Partial<SmartfarmPreflightInput> = {}): SmartfarmPreflightInput {
  return {
    expectedCommit: COMMIT,
    actualCommit: COMMIT,
    trackedTreeClean: true,
    trackedOutboxMigrations: { '001_sensor_delivery_state': CHECKSUM },
    appliedOutboxMigrations: { '001_sensor_delivery_state': CHECKSUM },
    producerTriggersPresent: {
      trigger_outbox_moisture_reading: true,
      trigger_outbox_water_level_reading: true,
    },
    sourceColumnsPresent: {
      moisture_surface_pct: true,
      level_cm: true,
    },
    requiredFiles: {
      'services/smartfarm-water-control/src/index.js': true,
      'services/smartfarm-water-control/scripts/start-smartfarm-workers.js': true,
      'services/smartfarm-water-control/scripts/listen-worker.js': true,
      'services/smartfarm-water-control/scripts/run-waterlevel-listener.js': true,
      'services/smartfarm-water-control/scripts/start-zip-watcher.js': true,
    },
    processes: [
      {
        name: 'smartfarm-api',
        script: 'src/index.js',
        cwd: '/opt/munbon/release/services/smartfarm-water-control',
        env: {
          SMARTFARM_RUNTIME_MODE: 'api',
          SMARTFARM_ALLOW_VALVE_COMMANDS: 'false',
          SMARTFARM_HTTP_HOST: '127.0.0.1',
          SMARTFARM_SKIP_DOTENV: 'true',
          ENABLE_OUTBOX_POLLER: 'false',
          ENABLE_DB_LISTENER: 'false',
          ENABLE_CONTROL_CRON: 'false',
          ENABLE_PLANNING_CRON: 'false',
          ENABLE_PROGRESS_CRON: 'false',
          OUTBOX_CLEANUP_ENABLED: 'false',
        },
      },
      {
        name: 'smartfarm-workers',
        script: 'scripts/start-smartfarm-workers.js',
        cwd: '/opt/munbon/release/services/smartfarm-water-control',
        env: {
          SMARTFARM_ALLOW_VALVE_COMMANDS: 'false',
          SMARTFARM_SKIP_DOTENV: 'true',
          ENABLE_OUTBOX_POLLER: 'true',
        },
      },
    ],
    ...overrides,
  };
}

describe('validateSmartfarmPreflight (P02-D)', () => {
  test('approves clean dark topology with matching outbox manifest and triggers without leaking env values', () => {
    const report = validateSmartfarmPreflight(validInput());
    expect(report).toEqual({
      approved: true,
      role: 'smartfarm',
      commit: COMMIT,
      latestOutboxMigration: '001_sensor_delivery_state',
      processNames: ['smartfarm-api', 'smartfarm-workers'],
      commandGates: {
        SMARTFARM_ALLOW_VALVE_COMMANDS: 'false',
        SMARTFARM_HTTP_HOST: '127.0.0.1',
      },
    });
  });

  test('rejects missing producer triggers or Scheduler 0013 substitution', () => {
    expect(() =>
      validateSmartfarmPreflight(
        validInput({
          producerTriggersPresent: {
            trigger_outbox_moisture_reading: true,
            trigger_outbox_water_level_reading: false,
          },
        }),
      ),
    ).toThrow(/trigger/i);

    expect(() =>
      validateSmartfarmPreflight(
        validInput({
          appliedOutboxMigrations: { '0013_operator_approved_execution': CHECKSUM },
        }),
      ),
    ).toThrow(/migration/i);
  });

  test('rejects non-loopback API host, armed valve flag, or duplicate consumer ownership', () => {
    expect(() =>
      validateSmartfarmPreflight(
        validInput({
          processes: [
            {
              name: 'smartfarm-api',
              script: 'src/index.js',
              env: {
                SMARTFARM_ALLOW_VALVE_COMMANDS: 'true',
                SMARTFARM_HTTP_HOST: '127.0.0.1',
                SMARTFARM_SKIP_DOTENV: 'true',
                ENABLE_OUTBOX_POLLER: 'false',
                ENABLE_DB_LISTENER: 'false',
              },
            },
            validInput().processes[1],
          ],
        }),
      ),
    ).toThrow(/dark/i);

    expect(() =>
      validateSmartfarmPreflight(
        validInput({
          processes: [
            {
              name: 'smartfarm-api',
              script: 'src/index.js',
              env: {
                SMARTFARM_RUNTIME_MODE: 'api',
                SMARTFARM_ALLOW_VALVE_COMMANDS: 'false',
                SMARTFARM_HTTP_HOST: '0.0.0.0',
                SMARTFARM_SKIP_DOTENV: 'true',
                ENABLE_OUTBOX_POLLER: 'false',
                ENABLE_DB_LISTENER: 'false',
                ENABLE_CONTROL_CRON: 'false',
                ENABLE_PLANNING_CRON: 'false',
                ENABLE_PROGRESS_CRON: 'false',
                OUTBOX_CLEANUP_ENABLED: 'false',
              },
            },
            validInput().processes[1],
          ],
        }),
      ),
    ).toThrow(/loopback/i);

    expect(() =>
      validateSmartfarmPreflight(
        validInput({
          processes: [
            {
              name: 'smartfarm-api',
              script: 'src/index.js',
              env: {
                SMARTFARM_RUNTIME_MODE: 'combined',
                SMARTFARM_ALLOW_VALVE_COMMANDS: 'false',
                SMARTFARM_HTTP_HOST: '127.0.0.1',
                SMARTFARM_SKIP_DOTENV: 'true',
                ENABLE_OUTBOX_POLLER: 'false',
                ENABLE_DB_LISTENER: 'false',
                ENABLE_CONTROL_CRON: 'true',
                ENABLE_PLANNING_CRON: 'false',
                ENABLE_PROGRESS_CRON: 'false',
                OUTBOX_CLEANUP_ENABLED: 'false',
              },
            },
            validInput().processes[1],
          ],
        }),
      ),
    ).toThrow(/dark/i);

    expect(() =>
      validateSmartfarmPreflight(
        validInput({
          processes: [
            {
              name: 'smartfarm-api',
              script: 'src/index.js',
              env: {
                SMARTFARM_RUNTIME_MODE: 'api',
                SMARTFARM_ALLOW_VALVE_COMMANDS: 'false',
                SMARTFARM_HTTP_HOST: '127.0.0.1',
                SMARTFARM_SKIP_DOTENV: 'true',
                ENABLE_OUTBOX_POLLER: 'true',
                ENABLE_DB_LISTENER: 'false',
                ENABLE_CONTROL_CRON: 'false',
                ENABLE_PLANNING_CRON: 'false',
                ENABLE_PROGRESS_CRON: 'false',
                OUTBOX_CLEANUP_ENABLED: 'false',
              },
            },
            validInput().processes[1],
          ],
        }),
      ),
    ).toThrow(/consumer/i);
  });
});
