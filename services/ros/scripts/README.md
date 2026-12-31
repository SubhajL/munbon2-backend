# Legacy ROS Scripts — Retired Workbook Notice (Gate 2 / Option A)

`services/ros` is a **legacy/dormant service** superseded by `services/ros-gis-integration` (see `CONTEXT.md`). Zero active runtime imports across all **11** active services reference the historical Track C1 workbook or export assets.

## Track C1 Asset Retirement

All **59** historical Track C1 assets (**25,657,354** bytes, pinned to source commit `37700d521f841693e420cc3416ab788293053f95`) have been:

1. Preserved byte-for-byte in the restricted non-production GCS archive:
   - Bucket / prefix: `gs://munbon-c1-archive-nonprod-29216315896/releases/c1`
   - Canonical `archive_id`: `c1-arch-20261230-0001`
   - Pinned `receipt_generation`: `1798642084520043`
   - Disposition ref: `SEC-DISP-2026-12-30-APPROVED`
   - Retention policy: unlocked `2592000s` (`P30D`), **no Bucket Lock**
2. Independently reconstructed 59/59 byte-exact post-session with owner-confirmed split-storage encrypted backup of the local durable key-custody directory.
3. Removed from the repository working tree in Gate 2 (historical commit `37700d521f841693e420cc3416ab788293053f95` remains unchanged).

## Script Status

All historical workbook extraction, comparison, verification, and export scripts in `services/ros/scripts/` are **retired** (Option A).

- No retired Track C1 workbook remains tracked in this repository (other unrelated `.xlsx` files remain under repository hygiene control).
- Most historical scripts in this directory **hardcode legacy workbook paths** rather than accepting a runtime CLI path argument; only `extract-excel-test-data.{js,ts}` read CLI arguments.
- Do not modify these dormant scripts in place to commit workbook data. Any ad-hoc historical inspection must reconstruct the durable archive **outside Git** via `tools/dev/w1_s4/c1_archive.py reconstruct` and use an external, explicitly configured inspection workflow (or adapt a temporary copy outside Git).
- Do not commit reconstructed Track C1 files back into Git.
