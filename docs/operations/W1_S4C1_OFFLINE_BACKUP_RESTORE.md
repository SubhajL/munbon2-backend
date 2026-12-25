# W1-S4c-1 · Offline / Disposable-Container Backup & Isolated Restore

> **Scope & boundary notice:** `W1-S4c-1` verifies the offline backup, GCS HTTP wire-protocol, OpenPGP/Ed25519 custody, and disposable PostgreSQL 15 restore adapters locally against a loopback fake GCS server and air-gapped Docker containers. It **does not certify** live Google Cloud Storage durability, CMEK encryption, bucket retention policies, IAM/Workload Identity authentication, production database recoverability, backup scheduling, alerting, or production RPO/RTO. Live cloud and database lab qualification belong to **`W1-S4c-2`** under separate authorization.

## 1. Architecture & Components

The `W1-S4c-1` adapters compose `tools/dev/w1_s4/backup_set.py` verbatim (zero modifications to `W1-S4b`, zero third-party Python dependencies, Python 3.11+ stdlib):

- **`tools/dev/w1_s4/crypto.py`**
  - **Stream encryption (`openpgp-gpg/v1`):** `GpgStreamCipher` uses local `gpg 2.4+` asymmetric OpenPGP (`--cipher-algo AES256 --digest-algo SHA512 --compress-algo none`).
    - *Capture (writer):* Keyless `--recipient-file <pubkey> --no-keyring --no-autostart --disable-dirmngr --no-options --batch --no-tty --trust-model always` inside an ephemeral empty `0700` homedir (zero private keys, zero persistent daemons). Pre-validates `<pubkey>` via `--show-keys --with-colons`, rejecting any secret key record (`sec:`/`ssb:`) and requiring exactly one primary key matching `gpg-fpr:<40-HEX>`.
    - *Restore (reader):* Allocates a short (`< 36`-char) `0700` `GNUPGHOME` directly under `/private/tmp` (macOS) or `/tmp` (Linux) to respect Darwin's 104-byte `sun_path` limit, reads `[GNUPG:]` status lines on a dedicated `--status-fd` pipe, requires `DECRYPTION_KEY` matching `member.encryption_recipient_id`, `BEGIN_DECRYPTION`, authenticated integrity (`GOODMDC` or non-zero AEAD `DECRYPTION_INFO`), `DECRYPTION_OKAY`, and `END_DECRYPTION`, and unconditionally executes `gpgconf --homedir <dir> --kill all` on exit.
  - **Receipt signing (`ed25519-openssl/v1`):** `OpenSSLEd25519Signer` and `OpenSSLEd25519Verifier` use local `openssl pkeyutl` with `OPENSSL_CONF=/dev/null` and scrubbed environments.
    - Pure-Python RFC 8410 DER validation enforces exact 48-byte Ed25519 PKCS#8 v1 private keys and 44-byte SPKI public keys, rejecting RSA/ECDSA key confusion.
    - Public message bytes and raw 64-byte signatures are materialized to `O_EXCL` `0600` temp files inside a private `0700` directory for `-in`/`-sigfile`, while validated DER keys are piped via `-keyform DER -inkey /dev/stdin` (no private key temp copies).
    - Signatures use canonical 86-char base64url (no padding) verified round-trip; `OpenSSLEd25519Verifier` enforces an explicit `(algorithm, key_id)` allowlist before any I/O.
- **`tools/dev/w1_s4/pg_capture.py`**
  - Enforces **PostgreSQL 15 compatibility**: runs `pg_dump --version` and `psql -X -A -t -w` (`server_version_num` + `pg_extension.extversion`) and fails closed whenever `client_major < server_major` (for example, host Homebrew `pg_dump 14.15` targeting a PostgreSQL 15 server is rejected before any store call).
  - Lazily starts `gpg` only after confirming `>= 5` bytes matching `b"PGDMP"` from `pg_dump.stdout`. Clean 0-byte `pg_dump` exits cleanly with zero yielded chunks so `backup_set.capture_pair` raises `EMPTY_MEMBER` with zero GCS writes.
  - Multiplexes `pg_dump` and `gpg` pipes in a single-threaded `selectors.DefaultSelector` loop (zero background pump threads, zero plaintext written to disk, `64 KiB` read-register backpressure threshold / bounded `~128 KiB` in-flight buffer).
  - Unconditionally closes pipes and terminates/reaps both child process groups (`SIGTERM` -> `SIGKILL` -> `waitpid`) in `__exit__` on early abort.
  - Captures independent logical snapshots (no cross-database atomicity claim) with monotonic UTC timestamps and configurable `max_pair_skew_seconds`.
- **`tools/dev/w1_s4/gcs_store.py`**
  - Implements `ObjectStore` over GCS JSON API v1 (`store_id = gs://{bucket}[/{prefix}]`).
  - Requires `https://` with TLS verification by default; `allow_insecure_loopback_http=True` is permitted strictly for literal `127.0.0.1` or `::1`.
  - Uses create-only resumable uploads (`ifGenerationMatch=0`), pins `Location` origin and `/upload/` path prefix (preventing SSRF/token exfiltration), buffers with a 1-byte holdback so exact `N * 256 KiB` objects finalize cleanly, parses strict `308` `Range` headers, cancels uncommitted sessions via `DELETE` on mid-stream errors, maps `412` on `POST` or finalizing `PUT` to `ObjectAlreadyExistsError`, and maps network drops/`408`/`429`/`5xx`/malformed 200 JSON during/after finalizing `PUT` to `AmbiguousWriteError`.
  - Reads pinned generations via `GET /storage/v1/b/{bucket}/o/{percent_encoded_key}?alt=media[&generation=G]` with `Accept-Encoding: identity`, `404` -> `ObjectNotFoundError`, ASCII decimal `"size"`/`Content-Length` truncation detection, and guaranteed HTTP close on `__exit__`.
- **`tools/dev/w1_s4/pg_restore_check.py`**
  - Wraps the store in `StagingReadStore` passed to `backup_set.read_pair` so receipt authentication precedes member reads and each member is downloaded **once** directly into an `O_CREAT | O_EXCL | O_RDWR | O_NOFOLLOW` `0600` fd inside a `dir_fd`-pinned `0700` staging directory.
  - Verifies `fstat`, `samestat`, byte length, and local SHA-256 on the kept-open fd before invoking `gpg` or `pg_restore`.
  - Rejects non-loopback hosts, protected database names, non-`w1_s4c_restore_*` names, duplicate targets, and non-empty target databases.
  - Streams `staged_fd -> gpg.stdin` and direct OS pipe `gpg.stdout -> pg_restore.stdin` (zero plaintext on disk and zero plaintext on the Python heap) using `--no-owner --no-privileges --exit-on-error`.
  - For `munbon_dev`: installs pinned `postgis` extension, restores with `--single-transaction`, and runs PostGIS verification queries.
  - For `sensor_data`: installs pinned `timescaledb` extension version, runs `SELECT timescaledb_pre_restore()`, performs serial `pg_restore --jobs=1`, runs `SELECT timescaledb_post_restore()`, and asserts `timescaledb.restoring` is `off`.
  - Any restore, post-hook, or verification failure drops the tainted disposable database via `DROP DATABASE IF EXISTS <db> WITH (FORCE)`.
- **`tools/dev/w1_s4/backup_job.py`**
  - CLI entry point (from repo root): `python3 -B -m tools.dev.w1_s4.backup_job backup --config /abs/path/config.json` or `restore-check --config /abs/path/config.json --run-id <run_id> [--expected-receipt-generation <gen>]` (if invoking with `-I`, supply `sys.path` or an installed package).
  - Rejects inline secret keys (including compound keys such as `db_password`, `access_token`, or `private_key`) and unknown fields in JSON config; requires env-var indirection (`password_env`, `token_env`).
  - Emits exactly one redacted compact JSON line + LF (`0` success, `2` usage/config, `3` protocol/crypto/restore failure, `4` store/IO failure).

## 2. Running the Offline Suite & Disposable PG 15 Docker Lab

```sh
PY313=/Library/Frameworks/Python.framework/Versions/3.13/bin/python3

# Fast hermetic offline suite (stub PG, real gpg 2.4+, real openssl 3.6+, loopback FakeGcsServer)
"$PY313" -m pytest -q tests/dev/test_w1_s4_backup_set.py tests/dev/test_w1_s4c_adapters.py

# Real air-gapped PG 15 PostGIS + TimescaleDB disposable container drill (0 skipped required)
W1_S4C_RUN_DOCKER_LAB=1 "$PY313" -m pytest -q tests/dev/test_w1_s4c_disposable_lab.py
```

When `W1_S4C_RUN_DOCKER_LAB=1` is set, missing Docker daemon, missing pinned digest `timescale/timescaledb-ha@sha256:3a447f43528da6f6126d303041a28e2fd438b0f82c0c08053a259cfa9ea9c1b9`, or missing `gpg`/`openssl` **fails the test immediately** (never a passing skip).

## 3. PostgreSQL Version Compatibility Rule

Host Homebrew PostgreSQL client `14.15` cannot dump PostgreSQL 15 servers. `pg_capture.py` checks `client_major >= server_major` before capture and fails closed if mismatched. For disposable lab runs, pass container-pinned `/usr/lib/postgresql/15/bin` via `tool_prefix` with valueless `-e PGPASSWORD` so credentials never appear in process `argv`.

## 4. `W1-S4c-2` Live-Operations Prerequisites (Out of Scope Here)

The following owner decisions and separate authorizations are required before any live cloud or database operation:
- Approved GCP project, bucket, location, CMEK key, and object retention policy (excluding irreversible Bucket Lock).
- Production Workload Identity / ADC `TokenProvider` and separate signing vs verification identities.
- Approved non-production/production database lab identities, pinned server/client/extension versions, and backup schedule.
- Approved RPO, RTO, budget, and alert recipients.
