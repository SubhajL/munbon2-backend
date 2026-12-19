module.exports = {
  preset: 'ts-jest',
  testEnvironment: 'node',
  testMatch: [
    '**/*.lab.spec.js',
    '**/*.lab.spec.ts'
  ],
  testPathIgnorePatterns: [
    '/node_modules/'
  ],
  testTimeout: 30000
};
