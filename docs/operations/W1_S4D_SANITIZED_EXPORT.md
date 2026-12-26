# W1-S4d · Sanitized Daily Water-Level Parquet Export

> **Boundary notice:** `W1-S4d` qualifies **offline/hermetic** and **disposable PostgreSQL 15 Docker lab** sanitized daily water-level Parquet export, create-only publication with `day_claims`, and read-only consumer verification. It **does not** provision live GCP/GCS export buckets, query production databases, schedule cron jobs, or certify live `pyarrow`/Google Colab runtime interoperability (which remains open under `W1_S4D_VERIFY_PYARROW=1` / `W1-S4d-2`).

## 1. Approved Source Schema Contracts (Read-Only Projection Only)

`PgExportSource` verifies `public.water_level_readings` via `pg_catalog.pg_attribute` + `format_type` inside `BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; SET LOCAL search_path = pg_catalog; SET LOCAL TIME ZONE 'UTC';` and projects **only** `(time, sensor_id, level_cm::text, level_cm IS NULL)`.

| Contract ID | Repository Source | Expected Table Columns | `naive_time_assumed_utc` |
| :--- | :--- | :--- | :--- |
| `lab_timestamptz_float8_v1` | `tools/dev/fixtures/smartfarm_sensor_lab_schema.sql` | `time TIMESTAMPTZ`, `sensor_id TEXT`, `level_cm DOUBLE PRECISION`, `location_lat`, `location_lng` | `false` |
| `sensor_service_naive_utc_numeric52_v1` | `services/sensor-data/src/repository/timescale.repository.ts` | `time TIMESTAMP`, `sensor_id VARCHAR(255)`, `location_lat`, `location_lng`, `level_cm NUMERIC(5,2)`, `voltage`, `rssi`, `temperature`, `quality_score` | `true` (written via `toUTCTimestamp`) |

Neither contract grants production release authority; data-owner sign-off on the live production schema and units is required before any `W1-S4d-2` run.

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

## 5. Deferred `W1-S4d-2` Prerequisites (Out of Scope Here)

1. Data-owner sign-off on live production `public.water_level_readings` schema, units, and suppression thresholds.
2. Dedicated non-prod GCS export bucket (e.g. `gs://munbon-exports-nonprod-...`) separate from `gs://munbon-backups-nonprod-db-29216315896`, with separate `munbon-export-writer` and `munbon-colab-reader` identities.
3. Execution of `W1_S4D_VERIFY_PYARROW=1 pytest -q tests/dev/test_w1_s4d_pyarrow_interop.py` inside a `pyarrow`-equipped environment / Google Colab before any live release.
