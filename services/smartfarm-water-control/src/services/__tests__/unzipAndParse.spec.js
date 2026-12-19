const { describe, it, expect } = require('@jest/globals');

const mockPoolEnd = jest.fn().mockResolvedValue(undefined);
jest.mock('pg', () => ({
  Pool: jest.fn(() => ({
    query: jest.fn().mockResolvedValue({ rows: [] }),
    end: mockPoolEnd
  }))
}));

jest.mock('adm-zip', () => {
  return jest.fn(() => ({ extractAllTo: () => {} }));
});

jest.mock('../moistureShapeIngest', () => ({
  MoistureShapeIngest: class {
    constructor() {}
    async _importFromDir() { return 3; }
  }
}));

const fs = require('fs');
const path = require('path');
const os = require('os');
const { unzipAndParse } = require('../unzipAndParse');

describe('unzipAndParse', () => {
  it('rejects wrong filename', async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'sf-zip-bad-'));
    const bad = path.join(tmpDir, 'bad.zip');
    try {
      fs.writeFileSync(bad, 'fake');
      await expect(unzipAndParse(bad)).rejects.toThrow(/pattern/);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it('extracts and imports sensors and closes both pools', async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'sf-zip-ok-'));
    const zipPath = path.join(tmpDir, '20250101-moisturesensors.zip');
    let res;
    try {
      mockPoolEnd.mockClear();
      fs.writeFileSync(zipPath, 'fake');
      res = await unzipAndParse(zipPath);
      expect(res.count).toBe(3);
      expect(fs.existsSync(res.tempDir)).toBe(true);
      expect(mockPoolEnd).toHaveBeenCalledTimes(2);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
      if (res && res.tempDir) {
        fs.rmSync(res.tempDir, { recursive: true, force: true });
      }
    }
  });
});
