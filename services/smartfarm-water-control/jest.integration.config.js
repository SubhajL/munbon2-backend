module.exports = {
  preset: 'ts-jest',
  testEnvironment: 'node',
  testMatch: [
    '<rootDir>/src/services/__tests__/outbox.integration.spec.js',
    '<rootDir>/src/repository/__tests__/timescaleRepository.outbox.spec.js',
    '<rootDir>/src/repository/__tests__/baseline-demand.spec.js',
    '<rootDir>/src/migrations/__tests__/plot_configurations_constraint.spec.js',
    '**/*.integration.spec.js',
    '**/*.integration.spec.ts'
  ],
  testPathIgnorePatterns: [
    '/node_modules/',
    '\\.lab\\.spec\\.(js|ts)$'
  ],
  testTimeout: 30000
};
