# Check the C1 archive hold offline

Use this check to compare 59 held files (25,657,354 bytes) with their committed originals at the W1-S3b merge. The operator owns both private manifests until cleanup. A match leaves the **archive and deletion hold** in force. This inventory contains no recoverable copy of the data.

## Run from the trusted checkout root

Use a trusted Git installation supporting `--no-lazy-fetch` (verified with Git 2.55.0), Python 3.11 or later, and full local history. The tool compares the pinned source with one snapshot of HEAD. It ignores the working copy, index, ignored files and later HEAD changes. Stop on any error. Never run, extract, post or upload the held files. Keep the manifest outside Git and out of tickets and logs. It includes sensitive member names and whole-file digests.

Launch the command with the default child-exit signal disposition visible to the CLI. The CLI refuses to start Git if its observed SIGCHLD disposition is not SIG_DFL (for example, SIG_IGN inherited across exec, or a custom handler installed by an in-process caller; a parent process’s caught handler normally resets to default across exec). It needs a waitable child and either Python’s waitid with WNOWAIT or macOS kqueue process events. macOS Python 3.11 uses the latter when waitid is absent. An unsupported setup returns GIT_FAILURE. The CLI runs each Git command in its own process group and signals that group to clean up helpers before releasing the child identity on timeout, overrun, nonzero exit, or whenever the wait strategy cannot observe an exit status directly (on a known-successful waitid exit, group signaling is skipped).

On the designated Mac run the following in a separate shell. On Linux choose a trusted Python 3.11+ executable and set PARENT to /tmp.

```sh
set -eu
umask 077
PY=/Library/Frameworks/Python.framework/Versions/3.13/bin/python3
PARENT=/private/tmp
SRC=37700d521f841693e420cc3416ab788293053f95
ROOT="$(pwd -P)"
test "$ROOT" -ef . || exit 3
TOOL=tools/dev/c1_inventory.py
"$PY" -I -B "$TOOL" inventory --repo "$ROOT" --source "$SRC"
OUT1="$(mktemp -d "$PARENT/munbon-c1.XXXXXXXX")"
OUT2="$(mktemp -d "$PARENT/munbon-c1.XXXXXXXX")"
for OUT in "$OUT1" "$OUT2"; do
  "$PY" -I -B "$TOOL" manifest --repo "$ROOT" --source "$SRC" --out-dir "$OUT"
  "$PY" -I -B "$TOOL" verify --repo "$ROOT" --source "$SRC" --manifest "$OUT/c1-manifest.json"
done
cmp -s "$OUT1/c1-manifest.json" "$OUT2/c1-manifest.json"
```

Use the physical checkout root. The identity check stops before invoking the tool if the shell strips trailing newlines and selects a different directory. Keep standard output open. An absent output stream causes exit 4 before any file creation. Do not redirect the check with a Git configuration or set up an external worktree, alternate object store or Git metadata location in the private directories. Use freshly created directories under your exclusive control. Cooperating callers use an advisory directory lock. The tool checks file and directory identity, but another program with your account privileges can bypass locks or change a name between system calls. Stop if any other process may be changing these paths. No local tool can discover arbitrary external registrations from unrelated repositories.

Each directory must be empty, owned by the operator, mode 0700 and directly under the specified temporary parent. Its name must end in eight ASCII letters or digits after `munbon-c1.`. Publication creates a single mode 0600 file without replacement. Verification regenerates canonical UTF-8 JSON from raw blobs and compares every byte, including modes, paths, lengths, SHA-256 digests and final newline.

Expect exit 0 and INVENTORIED, then MANIFEST_CREATED and LOCAL_VERIFIED twice. Each result must show 59 files, 25657354 bytes and hold true. Require a successful comparison. Record only counts and verdicts. If qualifying a release, complete the independent full-history check before cleanup.

```sh
C1_REAL_MANIFEST="$OUT1/c1-manifest.json" "$PY" -m pytest -q tests/dev/test_c1_inventory.py -k test_c1_runbook
```

After successful verification and any required evidence retention, confirm both directories are still under your exclusive control. If either location changed, stop and retain it for inspection. Otherwise remove only the two results you created in this shell and their empty directories.

```sh
for OUT in "$OUT1" "$OUT2"; do
  rm -- "$OUT/c1-manifest.json"
  rmdir -- "$OUT"
done
```

## Handle a failed check

Exit 2 indicates USAGE. Check the exact arguments. Exit 3 indicates SOURCE_MISMATCH, INVENTORY_MISMATCH or MANIFEST_MISMATCH. Stop and escalate to the repository and data owners. Never adjust the source or shrink the selection to get a match. Exit 4 indicates GIT_FAILURE, UNSAFE_PATH, EXISTS or IO_FAILURE. Check trusted local prerequisites and permissions. Never overwrite an existing file. If publication may have succeeded, verify the complete result again before relying on it. Retain ambiguous evidence privately for the security owner. Never clean unfamiliar files.

Recheck the current hold before any future preservation action. Security and data owners must clear the original contents and destination separately. Actual restricted archival, isolated recovery of every member, resolution of ROS workbook consumers and explicit removal authority remain outstanding. The GIS entries are sidecars only. No database, cloud, deployment or field operation is part of this check.
