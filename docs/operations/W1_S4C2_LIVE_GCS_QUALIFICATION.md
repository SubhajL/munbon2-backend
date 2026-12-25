# W1-S4c-2 · Live Non-Prod GCP/GCS Backup & Restore Qualification

> **Boundary notice:** This slice qualifies **non-production** encrypted PostgreSQL (`munbon_dev` + `sensor_data`) backup, CMEK/retention enforcement, IAM writer/verifier separation, and isolated disposable PG 15 restore against a real GCS bucket (`gs://munbon-backups-nonprod-db-29216315896`). It **does not certify** production database recoverability, production RPO/RTO, Wave 2 Compute Engine VM hosting, live backup scheduling, or external alert delivery.

## 1. Provisioned Non-Prod GCP/GCS Foundation

| Component | Verified Non-Prod Value |
| :--- | :--- |
| **GCP Project** | `munbon-backups-nonprod` (`29216315896`, `asia-southeast1`) |
| **Enabled APIs** | `storage.googleapis.com`, `cloudkms.googleapis.com`, `iam.googleapis.com`, `iamcredentials.googleapis.com` |
| **Cloud KMS CMEK** | `projects/munbon-backups-nonprod/locations/asia-southeast1/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek` (software symmetric key; GCS service agent `service-29216315896@gs-project-accounts.iam.gserviceaccount.com` authorized) |
| **GCS Backup Bucket** | `gs://munbon-backups-nonprod-db-29216315896` (`ASIA-SOUTHEAST1`, `STANDARD`, UBLA enabled, Public Access Prevention `enforced`, CMEK default key, **unlocked** `2592000` seconds / 30-day retention, 7-day soft delete) |
| **Bucket Lock Policy** | **DISABLED (no Bucket Lock)** — irreversible Bucket Lock is explicitly excluded per `W1-S4-DREP.md §9`. |
| **Backup Writer SA** | `munbon-backup-writer@munbon-backups-nonprod.iam.gserviceaccount.com` (`roles/storage.objectCreator` + `roles/storage.objectViewer` on bucket only — no delete/overwrite) |
| **Backup Verifier SA** | `munbon-backup-verifier@munbon-backups-nonprod.iam.gserviceaccount.com` (`roles/storage.objectViewer` on bucket only — strictly read-only) |
| **Local Qualification Auth** | `<operator-principal>` holds `roles/iam.serviceAccountTokenCreator` on both SAs for short-lived impersonated tokens (zero static service-account JSON key files). |

## 2. Operational Targets & Activation Gate (`2A`)

- **Backup cadence target:** Daily (manual / on-demand qualification only in `W1-S4c-2`)
- **RPO target:** `24h`
- **RTO target:** `60m` (`3,600,000` ms)
- **Non-prod monthly budget cap:** `$10/month` (qualification runs use prefix `qualification/w1-s4c2` with ~330 KiB fixtures so 6 runs remain `< 5 MiB` total during the 30-day retention window)
- **Live scheduler & external alerts:** **OFF** in `W1-S4c-2` — deferred until Wave 2 GCP Compute Engine VM deployment under separate owner authorization.

## 3. Authentication & Governance Adapters

- **`tools/dev/w1_s4/gcp_auth.py`**
  - `GceMetadataTokenProvider`: pinned to `http://169.254.169.254` (opt-in loopback for tests), requires `Metadata-Flavor: Google` on request and response, `Accept-Encoding: identity`, strict JSON parsing, and lock-guarded monotonic caching for future Wave 2 GCE VMs.
  - `GcloudImpersonatedTokenProvider`: invokes `gcloud auth print-access-token --impersonate-service-account=<SA> --lifetime=<N>s --quiet` (`shell=False`, allowlisted env, zero static JSON keys) for local non-prod operator drills.
- **`tools/dev/w1_s4/gcs_store.py`**
  - When `expected_kms_key_prefix` is configured, passes `&kmsKeyName=` on create-only resumable upload init and verifies `{prefix}/cryptoKeyVersions/[1-9][0-9]*` on finalize and metadata inspection.
  - When `require_object_retention=True` (with optional `min_retention_seconds`), verifies actual `timeCreated` and `retentionExpirationTime` on every object and pins `read_object` media downloads to the inspected generation.
- **`tools/dev/w1_s4/backup_job.py`**
  - Supports `gcs.auth.mode` (`env`, `gce_metadata`, `gcloud_impersonation`) mutually exclusive with legacy `gcs.token_env`, plus `expected_kms_key_prefix`, `require_object_retention`, and `min_retention_seconds`.

## 4. Running the Opt-In Live Non-Prod Qualification Drill

Default offline `pytest` never contacts Google Cloud. To execute the live non-prod drill (requires active `gcloud auth login`, Docker daemon, cached pinned `timescale/timescaledb-ha` PG 15 image, `gpg`, and `openssl`):

```sh
PY313=/Library/Frameworks/Python.framework/Versions/3.13/bin/python3

# Offline hermetic adapters + governance + PR #253 hardening suite
"$PY313" -m pytest -q tests/dev/test_w1_s4_backup_set.py tests/dev/test_w1_s4c_adapters.py

# Opt-in live non-prod GCS + air-gapped PG 15 Docker qualification (0 skipped required)
W1_S4C2_RUN_LIVE_GCS_LAB=1 "$PY313" -m pytest -q tests/dev/test_w1_s4c2_live_gcs_lab.py
```

When `W1_S4C2_RUN_LIVE_GCS_LAB=1` is set, any missing prerequisite fails immediately (never a passing skip). The drill proves:
1. Live encrypted paired backup (`munbon_dev` > 256 KiB exercising real GCS HTTP `308` chunking + `sensor_data`) via `munbon-backup-writer` with CMEK & `2592000s` object retention verified on all 3 objects.
2. Duplicate `run_id` returns `412` → `ErrorCode.RUN_CONFLICT`.
3. IAM separation: `munbon-backup-verifier` upload fails (`403`), `munbon-backup-writer` `DELETE` fails (`403`), and `munbon-backup-writer` unguarded overwrite `POST` fails (`403`).
4. Live negative reader governance rejects mismatched `expected_kms_key_prefix` and stricter `min_retention_seconds`.
5. Isolated restore via `munbon-backup-verifier` (separate verification public key & GPG secret keyring) into a fresh air-gapped PG 15 container with PostGIS + TimescaleDB verification and timed recovery `< 60m` RTO, plus tainted DB cleanup on simulated `timescaledb_post_restore()` failure (`simulate_post_hook_failure=True`).
6. Real `backup_job` CLI `backup` and `restore-check` subprocess roundtrip using `gcs.auth.mode = "gcloud_impersonation"`.
