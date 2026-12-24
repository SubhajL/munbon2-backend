# W1-S4b · Backup Set Completeness Protocol

> **Boundary notice:** Synthetic tests in `tests/dev/test_w1_s4_backup_set.py` provide **protocol verification only** against an in-memory create-only generational store. They do **not** execute `pg_dump`/`pg_restore`, contact Google Cloud Storage, verify encryption/key custody, or prove database recoverability. Only isolated **restore evidence** under `W1-S4c` (with approved lab databases, PostGIS/TimescaleDB checks, and pinned GCS retention/readback) establishes recoverability.

## 1. Purpose & Public API (`tools/dev/w1_s4/backup_set.py`)

`tools/dev/w1_s4/backup_set.py` implements the offline, zero-dependency (Python 3.11+ stdlib) completeness coordinator for paired encrypted database backups (`munbon_dev`, then `sensor_data`):

- **`capture_pair(run_id, capture, store, *, signer, max_member_bytes=...) -> PublishedBackupPair`**
  - Keyword-only `signer` enforces separation between the writer's signing identity and the reader's verification identity.
  - Pre-pulls the first non-empty `bytes` chunk before invoking `store.create_object` so 0-byte streams or startup failures produce zero store writes.
  - Calls `stream.finalize()` and validates `MemberMetadata` (including `run_id` and `database` echo) *before* yielding `StopIteration` to `store.create_object`, so mid-stream capture crashes abort uncommitted.
  - Verifies exact `key`, `generation`, bounded `size_bytes`, and lowercase-hex `ciphertext_sha256` by pinned-generation readback (`read_object(key, expected_generation=created.generation)`) after each member write.
  - Enforces distinct `source_label` and distinct `ciphertext_sha256` across `[munbon_dev, sensor_data]`.
  - Signs and writes `runs/{run_id}/receipt.json` **last**, then confirms it via pinned-generation readback.
- **`read_pair(run_id, store, *, verifier, expected_receipt_generation=None, max_member_bytes=...) -> VerifiedBackupPair`**
  - Reads exact `runs/{run_id}/receipt.json` (buffered up to `65,536` bytes; aborts before buffering byte `65,537` and verifies declared `size_bytes` matches streamed bytes when provided) — zero listing and zero `latest` aliases.
  - Strictly decodes canonical UTF-8 JSON (no duplicate keys, floats, `NaN`/`Infinity`, lone UTF-16 surrogates, deep recursion, or non-canonical formatting).
  - Verifies `verifier.verify(...) is True` **before** trusting `run_id`, `store_id`, or `members` and **before** issuing any member read. `ReceiptVerifier.verify(...)` implementations MUST enforce an allowlist of approved `(algorithm, key_id)` pairs to prevent algorithm/key confusion.
  - Validates `run_id`, `store_id`, exact member order `("munbon_dev", "sensor_data")`, exact object keys, distinct `source_label` and `ciphertext_sha256`, and metadata/UTC RFC3339 timestamps.
  - Reads back both members pinned to their receipt generations with bounded size checks and closes every stream on both success and early abort.

Generation identity (`PublishedBackupPair`), retention evidence, writer authenticity (`VerifiedBackupPair`), successful decryption, and actual database restore remain distinct evidence states.

## 2. Canonical Key Layout & Authenticated Receipt Schema v1

- Member keys:
  - `runs/{run_id}/members/munbon_dev.dump.enc`
  - `runs/{run_id}/members/sensor_data.dump.enc`
- Receipt key:
  - `runs/{run_id}/receipt.json`
- Run ID constraints: opaque ASCII `^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$`, rejecting `".."` anywhere and case-insensitive reserved aliases (`latest`, `current`, `head`, `last` exact or followed by `-`, `_`, `.`).
- Store ID constraints: `^[a-z][a-z0-9+.-]{1,15}://[A-Za-z0-9][A-Za-z0-9._/-]{0,110}$` (no `@`, `?`, `#`, `..`, trailing `/`, or `//` in the path). This prevents replaying a valid receipt from one bucket/environment into another.
- Canonical JSON encoding: UTF-8, `sort_keys=True`, `ensure_ascii=False`, `separators=(",", ":")`, `allow_nan=False`, single trailing LF, maximum `65,536` bytes.
- Signing domain prefix: `b"munbon.w1_s4.backup_receipt/v1\x00"` prepended to canonical `payload` bytes.
- Signed payload schema: `munbon.w1_s4.backup_receipt/v1` with exact keys: `schema`, `run_id`, `store_id`, `signing_algorithm`, `signing_key_id`, `members` (ordered `[munbon_dev, sensor_data]`, each containing `database`, `source_label`, `object_key`, `generation`, `ciphertext_bytes`, `ciphertext_sha256`, `capture_started_at`, `capture_completed_at`, `db_engine_version`, `dump_tool_version`, `encryption_format`, `encryption_recipient_id`).
- Outer envelope schema: `munbon.w1_s4.authenticated_receipt/v1` with exact keys: `schema`, `payload`, `auth` (`{"signature": "<printable-ascii>"}`). Algorithm and key ID live exclusively inside signed `payload`.

## 3. Concurrency, Lost Acknowledgements & Retry Rules

- `ObjectStore` intentionally exposes **no** list, delete, or overwrite methods.
- `ObjectAlreadyExistsError` on member 1, member 2, or receipt fails closed with `RUN_CONFLICT`, leaving existing objects untouched.
- `AmbiguousWriteError` (lost acknowledgement) on member 1 or member 2 fails closed with `STORE_WRITE_FAILED`, leaving any committed bytes intact with no receipt.
- `AmbiguousWriteError` on `receipt.json` performs one bounded exact-key read (buffered up to `len(expected_bytes)`; aborts before buffering byte `len(expected_bytes) + 1`, zero overwrite, zero listing). Only if the stored object exists, has a valid generation `G`, matches the locally signed bytes byte-for-byte, and passes a follow-up pinned-generation read at `G` does `capture_pair` return `PublishedBackupPair`. Otherwise it fails closed with `RECEIPT_AMBIGUOUS_UNCONFIRMED`.
- **Retry contract:** Failed attempts leave evidence intact. Every retry MUST allocate a brand-new `run_id` and capture **both** members fresh.

## 4. Redacted Error Taxonomy (`BackupProtocolError`)

All failures raise `BackupProtocolError(code)` with `from None` (suppressing `__context__` and keeping `__cause__ is None`) so raw DSNs, credentials, ciphertext, or adapter tracebacks never escape:

- Validation: `INVALID_RUN_ID`, `INVALID_STORE_ID`, `INVALID_METADATA`
- Capture/write: `CAPTURE_FAILED`, `EMPTY_MEMBER`, `RUN_CONFLICT`, `STORE_WRITE_FAILED`, `RECEIPT_AMBIGUOUS_UNCONFIRMED`, `RECEIPT_SIGN_FAILED`
- Read/verify: `STORE_READ_FAILED`, `OBJECT_MISSING`, `RECEIPT_TOO_LARGE`, `RECEIPT_CORRUPT`, `RECEIPT_NON_CANONICAL`, `RECEIPT_SCHEMA_INVALID`, `RECEIPT_AUTH_FAILED`, `RUN_MISMATCH`, `STORE_MISMATCH`, `MEMBER_SET_INVALID`, `MEMBER_TOO_LARGE`, `GENERATION_MISMATCH`, `INTEGRITY_MISMATCH`

## 5. Planned `W1-S4c` Adapter Wiring (Not Implemented Here)

- **`backup_job.py`:** Allocates opaque `run_id`, invokes `pg_capture.py` → `capture_pair(...)` → `gcs_store.py` with a dedicated signing identity.
- **`pg_capture.py`:** Streams bounded custom-format `pg_dump` directly through encryption (zero plaintext on disk), verifies **non-empty `pg_dump` plaintext** (because authenticated stream encryptors emit non-empty headers/MACs with distinct digests even for 0 bytes of plaintext), reaps child processes inside `finalize()`, fails closed on non-zero exit from either stage before `create_object` commits, and unconditionally closes pipes, terminates, and reaps unfinalized child processes in `open_member.__exit__` on early abort (`RUN_CONFLICT`, `MEMBER_TOO_LARGE`, `EMPTY_MEMBER`, `STORE_WRITE_FAILED`).
- **`gcs_store.py`:** Implements `ObjectStore` with create-only generation preconditions (`ifGenerationMatch=0`), aborts uncommitted if `chunks` raises, closes HTTP streams on context-manager exit, and returns pinned-generation reads (`generation=<G>`). If GCS returns 404 for a mismatched pinned generation, `gcs_store.py` raises `ObjectNotFoundError` (`OBJECT_MISSING`); any stream returned with a mismatched generation fails closed as `GENERATION_MISMATCH`.
- **`pg_restore_check.py`:** Calls `read_pair(...)` with a separate verification identity (and optional `expected_receipt_generation`). **No streaming-before-verification:** `pg_restore_check.py` MUST stage each ciphertext member to a private descriptor-pinned mode `0600` file inside an exclusive mode `0700` directory, verify pinned generation + exact byte length + ciphertext SHA-256 first, and only then invoke decryption and isolated `pg_restore` (including PostGIS checks for `munbon_dev` and TimescaleDB pre/post restore hooks for `sensor_data`).
