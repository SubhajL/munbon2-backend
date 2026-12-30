# W1-S4d · Sanitized Daily Water-Level Parquet Export

> **Boundary notice:** `W1-S4d` + `W1-S4d-2` qualify **offline/hermetic**, **disposable PostgreSQL 15 Docker lab**, **live non-prod GCS** (`gs://munbon-exports-nonprod-29216315896`), and **`pyarrow` `27.0.0` Parquet v1 deserialization** for sanitized daily water-level exports, create-only publication with `day_claims`, CMEK/retention governance, IAM separation, and read-only consumer verification. This **does not** grant production DB access, certify production schema/units sign-off, enable Bucket Lock, schedule live cron jobs, or certify Track C1 archival (`W1-S4e-2`).

## 1. Approved Source Schema Contracts (Read-Only Projection Only)

`PgExportSource` verifies `public.water_level_readings` via `pg_catalog.pg_attribute` + `format_type` inside `BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; SET LOCAL search_path = pg_catalog; SET LOCAL TIME ZONE 'UTC';` and projects **only** `(time, sensor_id, level_cm::text, level_cm IS NULL)`.

| Contract ID | Repository Source | Expected Table Columns | `naive_time_assumed_utc` |
| :--- | :--- | :--- | :--- |
| `lab_timestamptz_float8_v1` | `tools/dev/fixtures/smartfarm_sensor_lab_schema.sql` | `time TIMESTAMPTZ`, `sensor_id TEXT`, `level_cm DOUBLE PRECISION`, `location_lat`, `location_lng` | `false` |
| `sensor_service_naive_utc_numeric52_v1` | `services/sensor-data/src/repository/timescale.repository.ts` | `time TIMESTAMP`, `sensor_id VARCHAR(255)`, `location_lat`, `location_lng`, `level_cm NUMERIC(5,2)`, `voltage`, `rssi`, `temperature`, `quality_score` | `true` (written via `toUTCTimestamp`) |

Neither contract grants production release authority; data-owner sign-off on the live production schema and units is required before any production export run.

## 2. Privacy, Aggregation & Differencing Policy

- **Completed UTC days only:** Half-open window `[window_start_utc, window_end_utc)`, `1..366` whole days, `window_end_utc <= today_utc`.
- **Nulls & duplicates:** `NULL` `level_cm` rows are excluded (never imputed to `0.00`). Duplicate `(sensor_id, time)` rows fail closed (`DUPLICATE_READING`). Non-finite (`NaN`/`sNaN`/`±Inf`, including PG `'NaN'::numeric`) or out-of-range readings fail closed (`INVALID_READING`).
- **Output columns (strictly 6 `REQUIRED` Parquet v1 columns, no `min`/`max`, no `sensor_id`, no coordinates):** `utc_day` (`INT32` + `DATE`), `reading_count` (`INT64`), `distinct_sensor_count` (`INT64`), `level_cm_mean` (`DOUBLE`), `level_cm_stddev` (`DOUBLE`, population stddev around unrounded `Decimal` mean), `level_cm_p50` (`DOUBLE`, continuous median). All metrics are computed in exact `Decimal`, rounded `ROUND_HALF_EVEN` to `0.01`, with `-0.00` normalized to `0.00`.
- **Small-group & dominance suppression:** Defaults are `min_distinct_sensors = 5` (floor `>= 3`), `min_readings = 10`, and `max_single_sensor_share_bps = 3500` (`35%`, hard ceiling `<= 4000` so no single sensor can force `p50`). Policy must satisfy `min_distinct_sensors * max_single_sensor_share_bps >= 10_000`. Any failing non-empty UTC day withholds the entire release.
- **Strictly disjoint releases (`day_claims`):** Overlapping UTC days are rejected both in-memory (`prior_releases`) and atomically in the export store via create-only `exports/water_level_daily/day_claims/{YYYY-MM-DD}.json` pre-flight probes (before uploading `data.parquet`) and create-only claim writes (before signing `receipt.json`).

## 3. Parquet v1 Wire Profile & Consumer Isolation

- Zero-dependency deterministic Apache Parquet v1 (`PAR1` header/footer, Thrift Compact `FileMetaData` version `1`, `UNCOMPRESSED`, `PLAIN` values, `RLE` level encodings, `ConvertedType.DATE` + `LogicalType.DATE`, `created_by = "munbon-w1-s4d/1"`, exact 5 allowlisted `key_value_metadata` keys, zero `Statistics`/`file_path`/`crc`, zero byte slack).
- `inspect_parquet_bytes` fails closed on any unlisted Thrift field ID, byte slack, `-0.0`, `NaN`/`±Inf`, or forbidden substring.
- Offline Colab consumers receive **only** sanitized `.parquet` files (and optional signed `receipt.json`) — never DB credentials, control tokens, signing keys, raw Track C1 artifacts, or backups.
- Export store isolation rejects `backup`, `backups`, `c1-archive`, `c1_archive`, `archive-hold`, and `runs` tokens, requires explicit positive `expected_store_id`, and requires `gs://` export buckets to contain `"export"`.

## 4. Operator CLI & Verification Commands

```sh
PY313=/Library/Frameworks/Python.framework/Versions/3.13/bin/python3

# Local export from JSON fixture -> 0700 operator directory
"$PY313" -B -m tools.dev.w1_s4.export_daily export \
  --config /abs/path/export_config.json \
  --window-start 2026-12-01 \
  --window-end 2026-12-02 \
  --out-dir /abs/path/priv-out

# Offline unauthenticated Parquet inspection
"$PY313" -B -m tools.dev.w1_s4.export_daily verify \
  --parquet /abs/path/priv-out/data.parquet

# Offline authenticated Parquet + Ed25519 receipt verification
# (receipt.json accompanies releases downloaded from an authenticated export store; local --out-dir writes data.parquet only)
"$PY313" -B -m tools.dev.w1_s4.export_daily verify \
  --parquet /abs/path/priv-out/data.parquet \
  --receipt /abs/path/priv-out/receipt.json \
  --config /abs/path/verify_config.json

# Offline hermetic test suite (0 skipped)
"$PY313" -m pytest -q tests/dev/test_w1_s4d_export_daily.py

# Opt-in air-gapped PG 15 Docker lab drill (0 skipped)
W1_S4D_RUN_DOCKER_LAB=1 "$PY313" -m pytest -q tests/dev/test_w1_s4d_disposable_lab.py

# Opt-in external PyArrow interoperability check (run in pyarrow/Colab env)
W1_S4D_VERIFY_PYARROW=1 "$PY313" -m pytest -q tests/dev/test_w1_s4d_pyarrow_interop.py
```

## 5. `W1-S4d-2` Live Non-Prod GCS Qualification

| Component | Verified Non-Prod Value |
| :--- | :--- |
| **GCP Project** | `munbon-backups-nonprod` (`29216315896`, `asia-southeast1`) |
| **Export Bucket** | `gs://munbon-exports-nonprod-29216315896` (`ASIA-SOUTHEAST1`, `STANDARD`, UBLA enabled, PAP `enforced`, CMEK default key, **unlocked** `2592000` seconds / 30-day retention, 7-day soft delete; strictly isolated from `gs://munbon-backups-nonprod-db-29216315896`) |
| **Bucket Lock Policy** | **DISABLED (no Bucket Lock)** |
| **Cloud KMS CMEK** | `projects/munbon-backups-nonprod/locations/asia-southeast1/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek` (reused existing non-prod key) |
| **Export Writer SA** | `munbon-export-writer` in project `munbon-backups-nonprod` (`roles/storage.objectCreator` + `roles/storage.objectViewer` on export bucket only — no delete/overwrite) |
| **Export Reader SA** | `munbon-export-reader` in project `munbon-backups-nonprod` (`roles/storage.objectViewer` on export bucket only — strictly read-only) |
| **Local Qualification Auth** | `<operator-principal>` holds `roles/iam.serviceAccountTokenCreator` on both SAs for short-lived `gcloud` impersonation (zero static JSON key files) |

`tools/dev/w1_s4/export_daily.py` (`_build_export_store`) accepts the optional GCS governance config keys `expected_kms_key_prefix`, `require_object_retention`, and `min_retention_seconds` and forwards them to `GcsStoreConfig`, matching `backup_job.py`.

```sh
# Opt-in live non-prod GCS + disposable PG 15 + pyarrow qualification (both flags required, 0 skipped)
W1_S4D_RUN_LIVE_GCS_LAB=1 W1_S4D_VERIFY_PYARROW=1 /path/to/pyarrow-venv/bin/python \
  -m pytest -q tests/dev/test_w1_s4d2_live_gcs_lab.py tests/dev/test_w1_s4d_pyarrow_interop.py
```

The live drill verifies create-only upload of `data.parquet`, `day_claims/{YYYY-MM-DD}.json`, and Ed25519 `receipt.json` with CMEK & `>= 2592000s` retention; sequential Step 1 pre-flight rejection of overlapping UTC days (`DIFFERENCING_RISK`) and duplicate `release_id` (`RUN_CONFLICT`) inside `publish_export()` plus independent server-side `ifGenerationMatch=0` HTTP `412` (`ObjectAlreadyExistsError`) enforcement via direct `create_object()` calls; effective IAM separation via GCS `testIamPermissions` (writer has `create`/`get` and lacks `delete`/`update`; reader has `get` and lacks `create`/`delete`/`update`) alongside live HTTP `403` probes (reader upload, writer `DELETE`, writer unguarded overwrite); negative reader governance mismatch rejections; raw-byte forbidden-content/canary scans and real `pyarrow` `27.0.0` deserialization of BOTH API-published and CLI-published GCS-downloaded Parquet v1 bytes (6 `REQUIRED` columns, exact types/values, 5 allowlisted metadata keys, zero forbidden strings); CLI `export` / `verify` roundtrip via `gcloud_impersonation`; and strict fail-closed Docker container & temp directory teardown.

### Remaining Pre-Production Gates (Out of Scope Here)

1. Data-owner sign-off on live production `public.water_level_readings` schema, units, and suppression thresholds before querying any production database.
2. Separate Google Colab runtime check if a different `pyarrow` version or notebook environment is used downstream.
