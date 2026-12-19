module.exports = {
  preset: 'ts-jest',
  testEnvironment: 'node',
  testMatch: [
    '**/*.spec.js',
    '**/*.spec.ts'
  ],
  testPathIgnorePatterns: [
    '/node_modules/',
    'outbox\\.integration\\.spec\\.js$',
    'timescaleRepository\\.outbox\\.spec\\.js$',
    'baseline-demand\\.spec\\.js$',
    'plot_configurations_constraint\\.spec\\.js$',
    '\\.integration\\.spec\\.(js|ts)$',
    '\\.lab\\.spec\\.(js|ts)$'
  ],
  collectCoverageFrom: [
    'src/**/*.{js,ts}',
    '!src/**/*.d.ts',
    '!src/index.js'
  ]
};
