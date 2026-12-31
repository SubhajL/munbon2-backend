# Track C1 Archive & 59/59 Reconstruction (`W1-S4e-1` / `W1-S4e-2`)

This runbook covers the Track C1 preservation and isolated reconstruction CLI (`tools/dev/w1_s4/c1_archive.py`). It preserves all **59** held assets (**25,657,354** bytes) pinned to commit `37700d521f841693e420cc3416ab788293053f95` byte-for-byte **without redaction or execution**. Non-production live GCS qualification (`W1-S4e-2`) is documented in Section 5 using **disposable qualification artifacts**; the durable preservation release (`Gate 1`) is documented in Section 6; and Gate 2 repository working-tree deletion closure is documented in Section 7.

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

## 4. `W1-S4e-2` Status & Separate Track C1 Deletion Gate

- **`W1-S4e-2` (Live Restricted Non-Prod GCS Archive Qualification):** **Completed** for non-production live transport, IAM separation, governance, and 59/59 reconstruction qualification (see Section 5 below). Written owner disposition `SEC-DISP-2026-12-30-APPROVED` authorizes non-redacted OpenPGP + CMEK restricted archival of all **59** held members (**25,657,354** bytes pinned at `37700d521f841693e420cc3416ab788293053f95`), including all **15** triage flags across 13 files. **Qualification runs use ephemeral OpenPGP and Ed25519 keys destroyed at teardown; retained objects under `qualification/w1-s4e2/` are disposable qualification artifacts, NOT a durable preservation copy.**
- **Track C1 Repository Deletion (Separate Later PR — Still Blocked):** Requires ALL of:
  1. Owner-approved **durable preservation archive** with durable offline recovery-key custody and independent signing/verification key retention (never ephemeral drill keys).
  2. Recorded retained archive ID and receipt generation with verified **independent** 59/59 reconstruction **after the uploader session** has ended.
  3. Updated reference audit (`47` candidate refs / `25` `services/ros/scripts/` refs), tested replacement or explicit retirement of ROS workbook consumers, explicit removal authority, and updating `tests/planning/test_repo_hygiene_manifest.py` (`L1134-L1164`) while preserving strict root-set equality and proving exact absence of the retired path set.

## 5. `W1-S4e-2` · Live Restricted Non-Prod GCS Archive Qualification

> **Boundary notice:** This section records **non-production** restricted Track C1 archive qualification (`gs://munbon-c1-archive-nonprod-29216315896`). Qualification drills generate **ephemeral** OpenPGP and Ed25519 keys destroyed at teardown, so objects under `qualification/w1-s4e2/` are **disposable qualification artifacts** (not a durable preservation copy). This qualification does **not** remove any Track C1 asset from Git, does **not** grant repository deletion authority, and does **not** touch production GCP projects, DB backups, or sanitized Parquet exports.

| Component | Verified Non-Prod Value |
| :--- | :--- |
| **GCP Project** | `munbon-backups-nonprod` (`29216315896`, `asia-southeast1`) |
| **Restricted Archive Bucket** | `gs://munbon-c1-archive-nonprod-29216315896` (`ASIA-SOUTHEAST1`, `STANDARD`, UBLA enabled, Public Access Prevention `enforced`, unlocked `2592000s` / 30-day retention, `604800s` / 7-day soft delete) |
| **Bucket Lock Policy** | **DISABLED (no Bucket Lock)** — irreversible Bucket Lock is explicitly excluded. |
| **Cloud KMS CMEK** | Reused `projects/munbon-backups-nonprod/locations/asia-southeast1/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek` (no KMS mutations) |
| **Archive Writer SA** | `munbon-c1-archive-writer` (among 10 queried IAM permissions: `storage.objects.create`, `storage.objects.get`, `storage.objects.list` granted; `delete`, `update`, `restore`, `overrideUnlockedRetention`, and `buckets.{setIamPolicy,update,delete}` absent) |
| **Archive Verifier SA** | `munbon-c1-archive-verifier` (among 10 queried IAM permissions: `storage.objects.get`, `storage.objects.list` granted; all 8 tested write/delete/admin permissions absent) |
| **Local Qualification Auth** | `<operator-principal>` holds `roles/iam.serviceAccountTokenCreator` on both SAs for short-lived `gcloud` impersonation (zero static JSON key files). |
| **Owner Disposition Ref** | `SEC-DISP-2026-12-30-APPROVED` (all **59** files / **25,657,354** bytes, including **13** flagged files / **15** triage flags, non-redacted OpenPGP + CMEK archival) |
| **Qualification Prefix** | `qualification/w1-s4e2` (disposable qualification artifacts; strictly isolated from DB backup and export buckets) |

### Running the Opt-In Live Non-Prod Archive Drill

Default offline `pytest` never contacts Google Cloud and reports `0` skipped tests. To re-run the live non-prod archive and 59/59 isolated reconstruction drill (requires active `gcloud` auth, `gpg`, `gpgconf`, `openssl`, `git`, and local commit `37700d521f841693e420cc3416ab788293053f95`):

```sh
PY313=/Library/Frameworks/Python.framework/Versions/3.13/bin/python3

# Offline guardrail & sanitization tests (0 skipped, safe in shallow CI)
"$PY313" -m pytest -q tests/dev/test_w1_s4e2_live_gcs_lab.py

# Opt-in live non-prod restricted GCS archive + 59/59 reconstruction drill (0 skipped required)
W1_S4E2_RUN_LIVE_GCS_LAB=1 "$PY313" -m pytest -q tests/dev/test_w1_s4e2_live_gcs_lab.py
```

The live drill verifies:
1. Effective IAM separation via `testIamPermissions` (10 queried permissions: writer grants exactly `create`/`get`/`list`; verifier grants exactly `get`/`list`; unexpected returned permissions rejected) plus live HTTP `403` on verifier upload, writer `DELETE`, and writer overwrite `POST`.
2. Double-generated and cross-verified private manifests via `tools/dev/c1_inventory.py` outside Git, with schema/stderr redaction validation and fail-closed `0o700` teardown.
3. Live CLI `archive` subprocess using `gcloud_impersonation` (`munbon-c1-archive-writer`), emitting redacted single-line `C1_ARCHIVED` JSON (`59` files, `25,657,354` bytes, `hold: true`).
4. Duplicate `archive_id` rejection (`rc=4`, `ARCHIVE_CONFLICT`) and direct `ifGenerationMatch=0` HTTP `412` (`ObjectAlreadyExistsError`).
5. Remote `receipt.json` redaction (zero plaintext Track C1 paths, nested basenames, or member digests), exact pinned `disposition_ref == SEC-DISP-2026-12-30-APPROVED`, positive-integer CMEK `cryptoKeyVersions/[1-9][0-9]*` and `2592000s` retention enforcement, plus live negative reader governance rejections (`GOVERNANCE_VIOLATION`) for wrong KMS prefix and stricter `min_retention_seconds`.
6. Wrong `expected_receipt_generation` rejection (`rc=4`, `OBJECT_MISSING` via GCS HTTP `404`, empty `out_dir`) followed by live CLI `reconstruct` subprocess using `gcloud_impersonation` (`munbon-c1-archive-verifier`) pinned to `expected_receipt_generation`, asserting returned generation equality and descriptor-relative non-executing **59/59 byte-exact reconstruction** (`25,657,354` bytes) with `0o700`/`0o600` owner-only permissions, `st_nlink == 1`, zero execution, unchanged `git status`, and fail-closed removal of all private temporary directories.

## 6. Durable Track C1 Preservation Release (Gate 1)

> **Boundary notice:** This section records the **durable, non-qualification Track C1 preservation release** (`releases/c1`) completed on `2026-12-30` under written owner approval (`SEC-DISP-2026-12-30-APPROVED`). It satisfies the durable archival and independent post-session reconstruction prerequisites for the future deletion gate (**pending operator encrypted offline vault backup under Gate 2 precondition 1 below**), **without** deleting any Track C1 asset from Git, **without** enabling Bucket Lock, and **without** touching production GCP projects, DB backups, sanitized Parquet exports, or `qualification/w1-s4e2/`. Track C1 repository deletion remains a separate owner-gated PR (Gate 2).

| Field | Verified Durable Release Value |
| :--- | :--- |
| **GCP Project** | `munbon-backups-nonprod` (`29216315896`, `asia-southeast1`) |
| **Restricted Archive Bucket** | `gs://munbon-c1-archive-nonprod-29216315896` (`ASIA-SOUTHEAST1`, `STANDARD`, UBLA `true`, PAP `enforced`) |
| **Non-Qualification Prefix** | `releases/c1` (isolated from `qualification/w1-s4e2/`, DB backup bucket, and export bucket) |
| **Expected Store ID** | `gs://munbon-c1-archive-nonprod-29216315896/releases/c1` |
| **Canonical `archive_id`** | `c1-arch-20261230-0001` |
| **Pinned `receipt_generation`** | `1798642084520043` |
| **Object Set Confirmed** | `bundle.c1ar.gpg`, `manifest.json.gpg`, `receipt.json` under `releases/c1/archives/c1/c1-arch-20261230-0001/` |
| **Owner Disposition Ref** | `SEC-DISP-2026-12-30-APPROVED` |
| **Pinned Source Commit** | `37700d521f841693e420cc3416ab788293053f95` |
| **Inventory & Hold State** | `59` files, `25,657,354` bytes, `hold: true` (non-redacted byte-exact preservation) |
| **Retention & Bucket Lock** | Unlocked `2592000s` (`P30D`) retention, `604800s` (7d) soft delete, **no Bucket Lock** |
| **Cloud KMS CMEK Prefix** | `projects/munbon-backups-nonprod/locations/asia-southeast1/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek` |
| **Ed25519 Verification `key_id`** | `c1-release-20261230-ed25519` (public verification key stored in a separate `0o700` verifier subdir from the `0o600` signer private key; distinct verifier config only passed post-session) |
| **Key Custody Boundary** | Local durable non-cloud custody directory (`0o700`, zero symlinks) outside Git and outside `/tmp` holding a non-expiring OpenPGP recovery homedir (`0o700`, non-passphrase-protected for `--batch --no-tty` compatibility) and the Ed25519 signing/verification subdirs; operator encrypted offline vault backup is still **pending** and required before Gate 2 deletion |
| **Uploader Session** | `munbon-c1-archive-writer` via `gcloud_impersonation`, recipient public key only (no recovery homedir); returned `C1_ARCHIVED` (`59` files, `25,657,354` bytes, `hold: true`, `receipt_generation: 1798642084520043`); uploader config and double-verified private manifests removed at session end |
| **Post-Session Reconstruction** | Separate shell process via `munbon-c1-archive-verifier` pinned to `--expected-receipt-generation 1798642084520043` using only the separately retained local durable recovery homedir and Ed25519 public key; returned `C1_RECONSTRUCTED` (`59` files, `25,657,354` bytes, `hold: true`, exact generation match); independent read-only parity check against `git cat-file` at `37700d521f841693e420cc3416ab788293053f95` passed (`59` files, `25,657,354` bytes, `8` dirs at `0o700`, `1` script at `0o700`, `58` regular files at `0o600`, `st_nlink == 1`, zero execution); reconstruction and verifier temp dirs removed cleanly |

### Gate 2 Preconditions Still Active

Before deleting any Track C1 file from Git in Gate 2, **ALL** of Section 4's deletion requirements remain active:

1. Operator confirms encrypted offline vault backup of the local durable custody directory (OpenPGP recovery homedir + Ed25519 keypair).
2. Updated reference audit (`47` candidate refs / `25` `services/ros/scripts/` refs), owner disposition for legacy `services/ros/scripts/*`, and **tested replacement or explicit retirement of ROS workbook consumers** (per Section 4 item 3).
3. Explicit owner removal authority for all `59` Track C1 assets, updating `tests/planning/test_repo_hygiene_manifest.py` (`L1134-L1164`) while **preserving strict root-set equality and proving exact absence of the retired path set**, and keeping `tools/dev/c1_inventory.py` pinned to `_SOURCE = "37700d521f841693e420cc3416ab788293053f95"` (enforced dynamically via `c1_inventory._SOURCE` in `tools/dev/w1_s4/c1_archive.py`).

## 7. Track C1 Repository Deletion Closure (Gate 2)

> **Boundary notice:** This section records the removal of all **59** archived Track C1 assets (**25,657,354** bytes) from the repository working tree (`HEAD`) following Gate 1 durable preservation (`PR #271`, `dcf096905d3bc8ec1127496589ab0171a0998712`), split-storage encrypted key-custody backup confirmation, Option A retirement of legacy `services/ros/scripts/*`, and explicit owner removal authority. Git history rewrite is explicitly **out of scope**; historical commit `37700d521f841693e420cc3416ab788293053f95` remains the immutable preservation source.

| Field | Gate 2 Closure Value |
| :--- | :--- |
| **Assets Removed from `HEAD`** | `59` files, `25,657,354` bytes (`16` root files + `43` files across `5` retired directories) |
| **Durable Preservation Proof** | `gs://munbon-c1-archive-nonprod-29216315896/releases/c1` · `archive_id: c1-arch-20261230-0001` · `receipt_generation: 1798642084520043` · `SEC-DISP-2026-12-30-APPROVED` (unlocked `P30D`, **no Bucket Lock**) |
| **Key Custody Backup (2A)** | Encrypted split-storage backup stored outside Git and outside the GCS archive bucket; passphrase stored separately in macOS Keychain / Apple Passwords |
| **Legacy ROS Scripts (2B — Option A)** | Marked **retired** via `services/ros/scripts/README.md` (`0` active runtime imports across all `11` active services in `ACTIVE_SERVICES`; `baseline-demand.spec.js:16` is a provenance comment only; `24` dormant `services/ros/scripts/*` files remain retired, most hardcoding legacy paths) |
| **Hygiene & Regression Guards** | `tests/planning/test_repo_hygiene_manifest.py` enforces strict root-set equality (`PINNED_ROOT_FILES`) and exact absence of all `16` retired root files, `5` retired directories, and all `59` snapshot paths when `37700d521f841693e420cc3416ab788293053f95` is present locally (`_clean_git_env()`, fail-closed on unexpected Git errors) |
| **Retained Preservation Tools** | `tools/dev/c1_inventory.py` (`_SOURCE = "37700d521f841693e420cc3416ab788293053f95"`) and `tools/dev/w1_s4/c1_archive.py` retained untouched |
| **Post-Deletion Replay vs. Reconstruction** | Because `tools/dev/c1_inventory.py` compares the pinned snapshot against `HEAD`, running `inventory`/`manifest`/`verify`, `c1_archive.py archive`, or the opt-in historical replay tests (`W1_S4E_RUN_REAL_C1_REPLAY=1`, `W1_S4E2_RUN_LIVE_GCS_LAB=1`) against a post-deletion `HEAD` intentionally returns `INVENTORY_MISMATCH` (and note the live drill performs IAM/upload probes before inventory validation at `tests/dev/test_w1_s4e2_live_gcs_lab.py:2019-2033,2050-2055`). Run those only from an isolated pre-deletion executable checkout at `dcf096905d3bc8ec1127496589ab0171a0998712` (PR `#271`, which contains the CLI and both replay tests) with `37700d521f841693e420cc3416ab788293053f95` retained strictly as the immutable `--source` inventory commit (`37700d52` itself predates the preservation CLI and replay tests). Existing durable-archive recovery (`c1_archive.py reconstruct`) does **not** depend on `HEAD` and works normally |
| **Deferred Sanitization Coverage** | `tests/dev/test_w1_s4e2_live_gcs_lab.py` extended to run `_check_text_sanitization` and the repo scanner across Sections `6`–`7`, Coding Log `W1-S4e-3` / `W1-S4e-4`, and `services/ros/scripts/README.md` |
| **Out of Scope** | Git history rewrite, production GCP/DB changes, backup/export buckets, Bucket Lock, and Wave 2 `Post-W2` items |
