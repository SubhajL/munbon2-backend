# Sensor Chart PRs (`#1`, `#2`, `#3`) & `LEGACY-SF` Disposition (`P07`)

**Audit / disposition date:** 2026-12-13, Asia/Bangkok
**Baseline `main`:** `99a00692a3343c1207f0c6eb616beb780651b9e7`

---

## 1. Stacked Nov 2025 Draft PRs (`#1`, `#2`, `#3`)

| PR | Remote Branch | Head SHA | Verdict |
| --- | --- | --- | --- |
| **#1** | `11-17-feat_sensor-data_add_water_level_smoothing_with_hampel_filter_ema` | `78307c7a3df365ffd93c95b5f85f08a9ceeb109d` | **Superseded / Already Landed (`0` unique desired hunks)** |
| **#2** | `11-18-frontend-water-level-graphs_fixed` | `223ca859a75ee1a6ca76631ce6f2d45d87391628` | **Superseded / Already Landed (`0` unique desired hunks)** |
| **#3** | `11-18-fix_sensor-data_fix_timestamp_format_and_update_frontend_x-axis_for_moisture_water-level_graphs` | `23e91e0e5603735796248c0e7f13f9bb12a97f77` | **Superseded / Already Landed (`0` unique desired hunks)** |

### Evidence Summary
- Squash commit `fdc102abc399042f50a3f303aa25b25f390b6cf7` (`feat(sensor-data): water level graphs with smoothing and timestamp fixes`, 2025-11-18) on `main` has **0 diff** against PR `#3`'s head (`23e91e0e5603735796248c0e7f13f9bb12a97f77`), proving all three stacked PRs landed verbatim on `main`.
- All remaining differences between those three branches and current `main` (`99a00692a3343c1207f0c6eb616beb780651b9e7`) are newer `main` feature, hardening, and S01 source-security redaction commits. **0 unique desired hunks** remain in `#1`, `#2`, or `#3`.

### Owner-Authorized Closure Sequence (External `gh` Execution)
Authorized by the project owner on 2026-12-13. Execute externally after verifying live GitHub `state`, `isDraft`, and comments via `gh pr view`:
1. Verify `#3`, `#2`, `#1` state/comments via `gh pr view`.
2. Close in reverse stack order **`#3 -> #2 -> #1`** referencing squash commit `fdc102ab`.
3. Delete the 3 remote branches (`11-17-feat_sensor-data_add_water_level_smoothing_with_hampel_filter_ema`, `11-18-frontend-water-level-graphs_fixed`, `11-18-fix_sensor-data_fix_timestamp_format_and_update_frontend_x-axis_for_moisture_water-level_graphs`).

---

## 2. `LEGACY-SF` (`services/smart-farm-water-control/.env.example`) Retirement

- **Retired tracked path:** `services/smart-farm-water-control/.env.example` (sole tracked file in that directory; `0` executable callers across the repository; `0` secret-scanner findings).
- **Canonical replacement:** `services/smartfarm-water-control/.env.example` supersedes its non-secret contract variables (`AWD_*`, `TIMESCALE_*`, `MSSQL_*`, `CONTROL_LOOP_INTERVAL_MINUTES`, `PLANNING_INTERVAL_HOURS`, `WATER_FLOW_RATE_LPM`, and plot/moisture/valve configuration).
- **Action taken:** Removed via `git rm services/smart-farm-water-control/.env.example` and updated `CONTEXT.md` and `docs/development/DEVELOPMENT_COMPLETION_REGISTER.md`. Local ignored files in the primary checkout are preserved untouched.
