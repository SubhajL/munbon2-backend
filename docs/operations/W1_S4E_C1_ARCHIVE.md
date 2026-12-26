# Track C1 Offline Archive & 59/59 Reconstruction (`W1-S4e-1`)

This runbook covers the offline/hermetic Track C1 preservation and isolated reconstruction CLI (`tools/dev/w1_s4/c1_archive.py`). It preserves all **59** held assets (**25,657,354** bytes) pinned to commit `37700d521f841693e420cc3416ab788293053f95` byte-for-byte **without redaction or execution**. The **archive and deletion hold remains active** until separate `W1-S4e-2` and deletion gates are explicitly authorized and completed.

## 1. Prerequisites

- Python 3.11+ (verified on Python `3.13.1` and `3.11.12`), zero third-party dependencies.
- Trusted Git installation supporting `--no-lazy-fetch` (verified with Git `2.55.0`).
- Inherited `SIGCHLD` disposition must be `SIG_DFL` (required by `tools/dev/c1_inventory.py`).
- `gpg 2.4+` and `openssl 3.6+` on `PATH` for OpenPGP encryption/decryption and Ed25519 receipt authentication.
- Exact canonical absolute paths for `--config`, `--repo`, `--manifest`, and `--out-dir` (for example `/private/tmp/...` on macOS, never `/tmp/...` symlink aliases).

## 2. Archive Format & Security Guarantees

- **Deterministic Binary Container (`MBC1AR01`):** Stores exact UTF-8 NFC paths, Git modes (`100644` / `100755`), byte lengths (`0..16 MiB`), raw file bytes, per-entry SHA-256, and a whole-bundle SHA-256 trailer with `ENDC1AR1` exact EOF. Rejects symlinks, hard links, NFD/casefold collisions, file-vs-directory collisions, traversal segments, and trailing bytes.
- **3-Object Create-Only Storage Layout (`archives/c1/{archive_id}/`):**
  1. `manifest.json.gpg` — OpenPGP-encrypted canonical `munbon.c1.local/v1` manifest (all 59 exact paths, modes, lengths, SHA-256s).
  2. `bundle.c1ar.gpg` — OpenPGP-encrypted `MBC1AR01` bundle streamed directly from committed Git OIDs with zero plaintext bundle on disk.
  3. `receipt.json` — Ed25519-signed canonical float-free receipt (`munbon.w1_s4.c1_archive_receipt/v1`, domain-separated, `<= 65,536` bytes) binding generations, CMEK key versions, retention expiration/duration, and ciphertext/plaintext digests. **Contains zero plaintext Track C1 filenames.**
- **Store Isolation & Mandatory Governance:** Requires an explicit `expected_store_id`, requires `"archive"` in the bucket/authority name, rejects `export`, `exports`, `backup`, `backups`, `colab`, `runs`, `public`, and `sanitized` tokens, and mandates `require_object_retention: true` with `min_retention_seconds >= 1` and exact KMS cryptoKey version validation on all three objects (CLI requires `expected_kms_key_prefix`; all three objects must share the same cryptoKey base, permitting KMS key-version rotation).
- **Non-Executing Owner-Only Reconstruction:** Reconstructs into an empty, real-UID-owned `0o700` directory outside any Git repo or metadata directory (`HEAD`+`objects` or `HEAD`+`commondir`). Applies `umask`-proof `os.fchmod`: `0o700` on subdirectories and `csv_exports/export_munbon_dev.sh` (`100755`), `0o600` on the other 58 regular files (`100644`). Handles `umask(0o177)` cross-platform; extreme `umask(0o777)` (masking owner-read `0o400`) requires `fchmodat(..., AT_SYMLINK_NOFOLLOW)` support (Darwin/BSD). Runs an independent second-pass `dir_fd` audit (`O_NOFOLLOW | O_NONBLOCK`, `st_nlink == 1`, `(ctime_ns, mtime_ns)` stability) verifying exact byte equality with the decrypted manifest, and rolls back created entries on any failure.
- **Redacted CLI Output:** Emits one compact JSON line with `hold: true` and counts/verdicts only (`archive_id`, `bytes`, `files`, `hold`, `receipt_generation`, `status`) — **zero SHA-256 digests, filenames, or paths**. Exit codes: `0` success, `2` usage/config/ID/disposition, `3` mismatch/auth/governance/integrity, `4` git/unsafe-path/store/crypto-tool/conflict/IO.

## 3. Offline CLI Usage

Config files must be strictly disjoint between `archive` (`gcs`, `gpg` public recipient only, `signer`) and `reconstruct` (`gcs`, `gpg` with `recovery_homedir_source`, `verifier`) with no inline credentials.

```sh
PY313=/Library/Frameworks/Python.framework/Versions/3.13/bin/python3
SRC=37700d521f841693e420cc3416ab788293053f95

# 1. Generate and verify the private manifest via tools/dev/c1_inventory.py (see C1_ARCHIVE_HOLD.md)

# 2. Archive to a pre-approved isolated archive store
"$PY313" -B -m tools.dev.w1_s4.c1_archive archive \
  --config /abs/path/archive_config.json \
  --repo /abs/path/munbon2-backend \
  --source "$SRC" \
  --manifest /private/tmp/munbon-c1.XXXXXXXX/c1-manifest.json \
  --archive-id c1-arch-20261226-0001 \
  --disposition-ref SEC-DISP-2026-12-26-APPROVED

# 3. Reconstruct all 59 files into an empty 0700 directory (never execute reconstructed files)
"$PY313" -B -m tools.dev.w1_s4.c1_archive reconstruct \
  --config /abs/path/reconstruct_config.json \
  --archive-id c1-arch-20261226-0001 \
  --out-dir /private/tmp/munbon-c1-out.XXXXXXXX \
  --expected-receipt-generation <GEN>

# Offline synthetic test suite (0 skipped, safe in shallow CI)
"$PY313" -m pytest -q tests/dev/test_w1_s4e_c1_archive.py

# Full-history real 59/59 replay (25,657,354 B from 37700d52 against loopback GCS)
W1_S4E_RUN_REAL_C1_REPLAY=1 "$PY313" -m pytest -q tests/dev/test_w1_s4e_c1_archive.py -k test_s4e_real_59_file_replay
```

## 4. Deferred `W1-S4e-2` & Separate C1 Deletion Gates

- **`W1-S4e-2` (Live Restricted GCS Archive Upload):** Blocked until:
  1. Written security and data-owner disposition of all **59** held members, including all **15** triage flags across 13 files (confirming exact non-redacted archival).
  2. Separate authorization to provision a dedicated restricted immutable GCS archive bucket (separate from backups and exports), with CMEK, object retention, UBLA, PAP `enforced`, and separated archive-writer vs archive-verifier service accounts (zero static JSON keys).
  3. Live 59/59 upload and isolated reconstruction drill verified against that bucket.
- **Track C1 Repository Deletion (Separate Later PR):** Requires verified `W1-S4e-2` preservation proof, updated reference audit (`47` candidate refs / `25` `services/ros/scripts/` refs), tested replacement or explicit retirement of ROS workbook consumers, explicit removal authority, and updating `tests/planning/test_repo_hygiene_manifest.py` (`L1134-L1164`) while preserving strict root-set equality and proving exact absence of the retired path set.
