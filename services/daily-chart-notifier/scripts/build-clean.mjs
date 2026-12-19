import { execFileSync } from "node:child_process";
import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import { fileURLToPath } from "node:url";

const EXPECTED_JS_FILES = [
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
];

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

export function buildCleanArtifact({ serviceDir, outDir }) {
  const resolvedServiceDir = path.resolve(serviceDir);
  const resolvedOutDir = path.resolve(outDir);
  const parentDir = path.dirname(resolvedOutDir);
  const suffix = `${process.pid}-${crypto.randomBytes(6).toString("hex")}`;
  const stagingDir = path.join(parentDir, `.dist-staging-${suffix}`);
  const backupDir = path.join(parentDir, `.dist-prev-${suffix}`);
  const tscBin = path.join(
    resolvedServiceDir,
    "node_modules",
    ".bin",
    process.platform === "win32" ? "tsc.cmd" : "tsc",
  );
  const tsconfigPath = path.join(resolvedServiceDir, "tsconfig.json");

  if (!fs.existsSync(tscBin)) {
    throw new Error(`Missing local TypeScript compiler: ${tscBin}`);
  }

  fs.mkdirSync(stagingDir, { recursive: true });
  let movedPrevious = false;
  let swappedNew = false;

  try {
    execFileSync(
      tscBin,
      ["-p", tsconfigPath, "--outDir", stagingDir],
      {
        cwd: resolvedServiceDir,
        stdio: "inherit",
      },
    );

    const emittedFiles = listFilesRecursive(stagingDir);
    const emittedJs = emittedFiles.filter((file) => file.endsWith(".js"));
    const unexpectedJs = emittedJs.filter(
      (file) => !EXPECTED_JS_FILES.includes(file),
    );
    const missingJs = EXPECTED_JS_FILES.filter(
      (file) => !emittedJs.includes(file),
    );

    if (unexpectedJs.length > 0 || missingJs.length > 0) {
      throw new Error(
        `Clean build manifest mismatch. Unexpected: [${unexpectedJs.join(", ")}], Missing: [${missingJs.join(", ")}]`,
      );
    }

    if (fs.existsSync(resolvedOutDir)) {
      fs.renameSync(resolvedOutDir, backupDir);
      movedPrevious = true;
    }

    fs.renameSync(stagingDir, resolvedOutDir);
    swappedNew = true;

    if (movedPrevious && fs.existsSync(backupDir)) {
      fs.rmSync(backupDir, { recursive: true, force: true });
      movedPrevious = false;
    }
  } catch (error) {
    if (!swappedNew && movedPrevious && fs.existsSync(backupDir)) {
      fs.renameSync(backupDir, resolvedOutDir);
      movedPrevious = false;
    }
    throw error;
  } finally {
    if (fs.existsSync(stagingDir)) {
      fs.rmSync(stagingDir, { recursive: true, force: true });
    }
    if (swappedNew && movedPrevious && fs.existsSync(backupDir)) {
      fs.rmSync(backupDir, { recursive: true, force: true });
    }
  }
}

function isDirectCliInvocation() {
  if (!process.argv[1]) {
    return false;
  }
  try {
    const invoked = fs.realpathSync(process.argv[1]);
    const current = fs.realpathSync(fileURLToPath(import.meta.url));
    return invoked === current;
  } catch {
    return false;
  }
}

if (isDirectCliInvocation()) {
  const scriptDir = path.dirname(fileURLToPath(import.meta.url));
  const serviceDir = path.resolve(scriptDir, "..");
  buildCleanArtifact({
    serviceDir,
    outDir: path.join(serviceDir, "dist"),
  });
}
