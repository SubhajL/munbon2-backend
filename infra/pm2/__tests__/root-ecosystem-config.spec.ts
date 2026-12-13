import * as path from 'path';

const ROOT_ECOSYSTEM = path.resolve(__dirname, '../../../ecosystem.config.js');

const REQUIRED_NAMES = [
  'POSTGRES_URL',
  'GIS_DATABASE_URL',
  'TIMESCALE_URL',
  'TIMESCALE_HOST',
  'TIMESCALE_PASSWORD',
  'MSSQL_HOST',
  'MSSQL_PASSWORD',
  'ROS_API_URL',
] as const;

const SYNTHETIC_ENV: Record<string, string> = Object.fromEntries(
  REQUIRED_NAMES.map(name => [name, `synthetic-${name.toLowerCase()}`]),
);

function loadRootEcosystem(): unknown {
  let loaded: unknown;
  jest.isolateModules(() => {
    loaded = jest.requireActual(ROOT_ECOSYSTEM);
  });
  return loaded;
}

describe('root ecosystem.config.js requiredEnv', () => {
  const saved: Record<string, string | undefined> = {};

  beforeEach(() => {
    for (const name of REQUIRED_NAMES) {
      saved[name] = process.env[name];
      process.env[name] = SYNTHETIC_ENV[name];
    }
  });

  afterEach(() => {
    for (const name of REQUIRED_NAMES) {
      if (saved[name] === undefined) delete process.env[name];
      else process.env[name] = saved[name];
    }
  });

  it('loads when every required value is present', () => {
    expect(() => loadRootEcosystem()).not.toThrow();
  });

  it.each(REQUIRED_NAMES)('rejects unset %s', name => {
    delete process.env[name];
    expect(() => loadRootEcosystem()).toThrow(new RegExp(`${name} must be set`));
  });

  it.each(REQUIRED_NAMES.flatMap(name => ['   ', '\t', '\n'].map(blank => [name, blank])))(
    'rejects %s set to whitespace-only %j as unset',
    (name, blank) => {
      process.env[name] = blank;
      expect(() => loadRootEcosystem()).toThrow(new RegExp(`${name} must be set`));
    },
  );
});
