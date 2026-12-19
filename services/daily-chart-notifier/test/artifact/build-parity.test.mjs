import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const serviceDir = path.resolve(__dirname, "../..");
const builderPath = path.join(serviceDir, "scripts", "build-clean.mjs");

function listFilesRecursive(dir, base = dir) {
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...listFilesRecursive(full, base));
    } else {
      results.push(path.relative(base, full).replace(/\\/g, "/"));
    }
  }
  return results.sort();
}

function withTempOutDir(fn) {
  const tempRoot = fs.mkdtempSync(
    path.join(serviceDir, ".dist-parity-test-"),
  );
  const outDir = path.join(tempRoot, "dist");
  try {
    return fn(outDir, tempRoot);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
}

describe("daily-chart-notifier build parity", () => {
  test("clean build removes stale telegram artifact and emits only source-owned email files without touching live dist/", async () => {
    const { buildCleanArtifact } = await import(pathToFileURL(builderPath).href);

    withTempOutDir((outDir) => {
      fs.mkdirSync(outDir, { recursive: true });
      fs.writeFileSync(
        path.join(outDir, "telegram.js"),
        "module.exports = { stale: true };\n",
      );

      buildCleanArtifact({ serviceDir, outDir });

      const emitted = listFilesRecursive(outDir);
      const emittedJs = emitted.filter((file) => file.endsWith(".js"));
      assert.deepEqual(emittedJs, [
        "config.js",
        "email.js",
        "index.js",
        "log-fetcher.js",
        "log-window.js",
        "runner.js",
        "scheduler.js",
        "screenshot.js",
        "types.js",
        "utils/logger.js",
        "utils/temp.js",
        "utils/time.js",
      ]);
      assert.equal(fs.existsSync(path.join(outDir, "telegram.js")), false);
    });
  });

  test("clean build succeeds with no pre-existing outDir and importing built index.js is inert", async () => {
    const { buildCleanArtifact } = await import(pathToFileURL(builderPath).href);

    withTempOutDir((outDir) => {
      assert.equal(fs.existsSync(outDir), false);

      buildCleanArtifact({ serviceDir, outDir });
      assert.equal(fs.existsSync(path.join(outDir, "index.js")), true);

      const entryPath = path.join(outDir, "index.js");
      const stdout = execFileSync(
        process.execPath,
        [
          "-e",
          `const mod = require(${JSON.stringify(entryPath)}); console.log(JSON.stringify({ schedule: mod.DAILY_CRON_SCHEDULE, hasCreate: typeof mod.createReportScheduler === 'function', hasRun: typeof mod.runDailyJob === 'function' }));`,
        ],
        {
          cwd: serviceDir,
          encoding: "utf8",
          timeout: 10_000,
        },
      ).trim();

      assert.deepEqual(JSON.parse(stdout), {
        schedule: "0 13 * * *",
        hasCreate: true,
        hasRun: true,
      });
    });
  });

  test("build-clean CLI runs even when invoked through a symlinked path without touching live dist/", () => {
    const tempServiceRoot = fs.mkdtempSync(
      path.join(os.tmpdir(), "notifier-cli-svc-"),
    );
    const linkDir = fs.mkdtempSync(path.join(os.tmpdir(), "notifier-link-"));
    try {
      fs.mkdirSync(path.join(tempServiceRoot, "scripts"), { recursive: true });
      const copiedScript = path.join(
        tempServiceRoot,
        "scripts",
        "build-clean.mjs",
      );
      fs.copyFileSync(builderPath, copiedScript);
      fs.symlinkSync(
        path.join(serviceDir, "node_modules"),
        path.join(tempServiceRoot, "node_modules"),
      );
      fs.symlinkSync(
        path.join(serviceDir, "src"),
        path.join(tempServiceRoot, "src"),
      );
      fs.copyFileSync(
        path.join(serviceDir, "tsconfig.json"),
        path.join(tempServiceRoot, "tsconfig.json"),
      );

      const linkPath = path.join(linkDir, "build-clean-link.mjs");
      fs.symlinkSync(copiedScript, linkPath);

      execFileSync(process.execPath, [linkPath], {
        cwd: tempServiceRoot,
        encoding: "utf8",
        timeout: 15_000,
      });

      assert.equal(
        fs.existsSync(path.join(tempServiceRoot, "dist", "index.js")),
        true,
      );
    } finally {
      fs.rmSync(tempServiceRoot, { recursive: true, force: true });
      fs.rmSync(linkDir, { recursive: true, force: true });
    }
  });

  test("preserves existing outDir when build fails", async () => {
    const { buildCleanArtifact } = await import(pathToFileURL(builderPath).href);
    const badServiceDir = fs.mkdtempSync(
      path.join(os.tmpdir(), "notifier-bad-svc-"),
    );
    try {
      fs.symlinkSync(
        path.join(serviceDir, "node_modules"),
        path.join(badServiceDir, "node_modules"),
      );
      fs.writeFileSync(
        path.join(badServiceDir, "tsconfig.json"),
        JSON.stringify({
          compilerOptions: { module: "commonjs", target: "ES2022" },
          include: ["src/**/*"],
        }),
      );
      fs.mkdirSync(path.join(badServiceDir, "src"), { recursive: true });
      fs.writeFileSync(
        path.join(badServiceDir, "src", "index.ts"),
        "export const broken: number = 'nope';\n",
      );
      const outDir = path.join(badServiceDir, "dist");
      fs.mkdirSync(outDir, { recursive: true });
      const sentinel = path.join(outDir, "sentinel.js");
      fs.writeFileSync(sentinel, "module.exports = { keep: true };\n");

      assert.throws(() =>
        buildCleanArtifact({ serviceDir: badServiceDir, outDir }),
      );
      assert.equal(fs.existsSync(sentinel), true);
      assert.equal(
        fs.readFileSync(sentinel, "utf8"),
        "module.exports = { keep: true };\n",
      );
    } finally {
      fs.rmSync(badServiceDir, { recursive: true, force: true });
    }
  });

  test("every declared package script resolves locally installed tooling", () => {
    const pkg = JSON.parse(
      fs.readFileSync(path.join(serviceDir, "package.json"), "utf8"),
    );
    const binDir = path.join(serviceDir, "node_modules", ".bin");
    const requiredBins = new Set([
      "ts-node",
      "tsc",
      "vitest",
      "eslint",
      "prettier",
    ]);

    for (const bin of requiredBins) {
      assert.equal(
        fs.existsSync(path.join(binDir, bin)),
        true,
        `Missing local binary in node_modules/.bin: ${bin}`,
      );
    }

    assert.equal(
      fs.existsSync(
        path.join(serviceDir, "node_modules", "@vitest", "coverage-v8"),
      ),
      true,
      "Missing @vitest/coverage-v8 for test:coverage",
    );
    assert.equal(pkg.scripts.build, "node scripts/build-clean.mjs");
    assert.equal(pkg.scripts["build:clean"], "node scripts/build-clean.mjs");
    assert.equal(
      pkg.scripts["test:artifact"],
      "node --test test/artifact/build-parity.test.mjs",
    );
  });
});
