"""Phase 3B W1-S1a/W1-S1b/W1-S1c repository hygiene manifest and live-reference guards.

Uses ``git --literal-pathspecs ls-files`` rather than filesystem existence for
gitignored IDE/tool directories (e.g. ``.claude/``, ``.cursor/``, ``.roo/``,
``.taskmaster/``) and build caches so untracked local files never cause
false-positive failures.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCANNER_PATH = ROOT / "tools/security/scan_tracked_secrets.py"

ACTIVE_SERVICES = (
    "auth",
    "bff-water-planning",
    "canal-control-api",
    "daily-chart-notifier",
    "flow-monitoring",
    "ros-gis-integration",
    "scada-gate-control",
    "scada-gate-control-web",
    "scheduler",
    "sensor-data",
    "smartfarm-water-control",
)

PINNED_LEGACY_SERVICES = (
    "awd-control",
    "gis",
    "rid-ms",
    "ros",
    "water-accounting",
)

S1C_PURGED_SERVICES = (
    "bff-water-control",
    "external-api",
    "sensor-location-mapping",
)

PROTECTED_LOCKFILES = (
    "services/auth/package-lock.json",
    "infra/pm2/package-lock.json",
    "services/scada-gate-control/package-lock.json",
    "services/scada-gate-control-web/package-lock.json",
    "ops/control-plan-read-local/dependency-roots/package-lock.json",
    "services/sensor-data/package-lock.json",
)

PINNED_ROOT_FILES = (
    ".dockerignore",
    ".env.example",
    ".gitattributes",
    ".gitignore",
    "AGENTS.md",
    "CLAUDE.md",
    "CONTEXT.md",
    "Makefile",
    "PR_PHASE_PLAN.md",
    "README.md",
    "WARP.md",
    "canal_sections_6zones_final.json",
    "ecosystem.config.js",
    "pm2-services.ecosystem.config.js",
    "SCADA Section Detailed Information 2025-07-13 V0.95 SL.xlsx",
    "frontend-config.js",
    "frontend-moisture-graphs.html",
    "frontend-water-level-graphs.html",
)

S1A_PURGED_CODE_DIRS = (
    "services/gravity-optimizer",
    "services/mock-server",
    "services/moisture-monitoring",
    "services/scada-integration",
    "services/sensor-network-management",
    "services/water-level-monitoring",
    "services/water-simulation",
    "services/weather-monitoring",
    "infrastructure",
    "shared/python",
    "guidelines",
    "templates",
)

S1A_PURGED_GITIGNORED_OR_TOOL_DIRS = (
    "k8s",
    "debug-utils",
    "mobile-apps",
    "tasks",
    ".claude",
    ".cursor",
    ".roo",
    ".taskmaster",
    "docs/test-venv",
)

S1A_PURGED_EXACT_FILES = (
    "services/bff-water-planning/start_with_mock.sh",
    "services/bff-water-planning/test_mock_integration.py",
)

S1A_PURGED_PREFIXES = (
    *S1A_PURGED_CODE_DIRS,
    *S1A_PURGED_GITIGNORED_OR_TOOL_DIRS,
    *S1A_PURGED_EXACT_FILES,
)

S1A_FORBIDDEN_FRAGMENTS = (
    "services/gravity-optimizer",
    "services/mock-server",
    "../mock-server",
    "services/moisture-monitoring",
    "services/scada-integration",
    "services/sensor-network-management",
    "services/water-level-monitoring",
    "services/water-simulation",
    "services/weather-monitoring",
    "infrastructure/kubernetes",
    "infrastructure/kong",
    "infrastructure/aws",
    "k8s/",
    "shared/python",
    "munbon_shared",
    "munbon-shared",
    "guidelines/",
    "templates/",
    "debug-utils/",
    "mobile-apps/",
    "docs/test-venv",
    ".roo/",
    ".taskmaster/",
    "start_with_mock.sh",
    "test_mock_integration.py",
)

HYGIENE_SLICE_SELF_SCAN_PATHS = (
    "Makefile",
    "CLAUDE.md",
    "services/sensor-data/CLAUDE.md",
    "services/sensor-data/package.json",
    "services/smartfarm-water-control/migrations/run-005-migration.sh",
    "tests/planning/test_repo_hygiene_manifest.py",
    "tests/security/test_s01_required_host.py",
    "tests/security/test_s01_runtime_credentials.py",
    "tests/security/test_s01_external_api_keys.py",
)

S1B_S01_ROOT_FILES = (
    "deploy-external-api-v2-ec2.sh",
    "fix-github-actions-deployment.sh",
    "lambda-proxy-function-fixed.js",
    "lambda-proxy-function.js",
    "load-credentials.sh",
    "load-ec2-config.sh",
    "pm2-ecosystem.config.js",
    "start-services-pm2.sh",
    "test-ec2-connection.py",
    "test-services.sh",
    "test-updated-endpoints.sh",
    "update-ec2-ip.sh",
)

S1B_ARCHIVE_HOLD_ROOT_FILES = (
    "1816803.jpg",
    "Book1.xlsx",
    "Functional Requirements and Techinal Specifications for AI-based Automatic Control of Munbon Irrigation Project 2025-05-21 V0.1 SL.docx",
    "Munbon_API_Postman_Collection.json",
    "RTU Name and Location Phase 1 and 2 2025-08-11 V0.2 SL.xlsx",
    "SCADA Section Detailed Information 2023-12-06 V0.5 SL (3).xlsx",
    "SCADA Section Detailed Information 2024-01-15 V0.9 SL.xlsx",
    "SW Only PCA RID LNR1(25M) 2025-07-13 V0.5 SL.xlsx",
    "Water_Gate_Controller_V_1_2 (1).ipynb",
    "aos_weather_data_2024-07-04_to_2024-10-31.xlsx",
    "irrigation network.png",
    "ros_excel_structure.json",
    "royal_gazette_architecture.pptx",
    "royal_gazette_architecture.py",
    "water_gate_controller_v_1_2.py",
    "คบ.มูลบน_ROS_ฤดูฝน(2568).xlsm",
)

C1_RETIRED_DIRS = (
    "csv_exports",
    "Smartfarm_20251013_V0.4_PM",
    "Waterlevel__update71025",
    "ridmb_parcelland_yieldgistda_vw__xx 2",
    "พิกัด_SV_F_อุปกรณ์วัดความชื้น_2025-10-13 V0.2_PM",
)

S1B_PURGED_ROOT_FILES = (
    ".roomodes",
    ".trivyignore",
    ".windsurfrules",
    "API_MANUAL_FRONTEND_COMPLETE.md",
    "AWS_LAMBDA_INVESTIGATION_REPORT.md",
    "COMPLETE-FIX-GUIDE.txt",
    "CORRECTED_MAC_ADDRESS_REPORT.md",
    "EC2_API_SOLUTION_DETAILED.md",
    "ENDPOINT_QUICK_REFERENCE.md",
    "EXTERNAL_API_FINAL_STATUS.md",
    "EXTERNAL_API_MULTI_DB_IMPLEMENTATION.md",
    "EXTERNAL_API_STATUS_REPORT.md",
    "EXTERNAL_API_V2_EC2_COMPARISON.md",
    "EXTERNAL_API_V2_FINAL_SOLUTION.md",
    "FINAL-STATUS-REPORT.txt",
    "FIX-bff-water-planning.txt",
    "FIX-ros-gis-integration.txt",
    "FIX-water-accounting.txt",
    "IMMEDIATE_DB_FIX.md",
    "LAMBDA_CLOUDWATCH_FINDINGS.md",
    "LAMBDA_EC2_CONNECTIVITY_SOLUTION.md",
    "LAMBDA_EC2_PROXY_STATUS.md",
    "LAMBDA_FIX_PLAN.md",
    "MAC_ADDRESS_WATER_LEVEL_REPORT.md",
    "MOISTURE_GRAPHS_ARCHITECTURE.md",
    "MSSQL_CONFIGURATION_FIX.md",
    "PROGRAMMING_PRINCIPLES",
    "SECURITY-FIXES-SUMMARY.md",
    "SECURITY_REMEDIATION_CHECKLIST.md",
    "SENSOR_ENDPOINT_TOKENS.md",
    "SERVICE_HEALTH_DASHBOARD_IMPLEMENTATION.md",
    "SESSION_SUMMARY-2025-10-13-22:32.md",
    "UNIFIED_SENSOR_ENDPOINTS.md",
    "WATER_DEMAND_CALCULATION_DOCUMENTATION.md",
    "WATER_LEVEL_ANALYSIS_SUMMARY.md",
    "WATER_LEVEL_GRAPHS_ARCHITECTURE.md",
    "WATER_LEVEL_ISSUE_RESOLVED.md",
    "analyze-subtasks.js",
    "analyze-tasks.js",
    "analyze-unfinished-tasks.js",
    "check-aos-data.js",
    "check-aos-latest.js",
    "check-aos-structure.js",
    "check-data-ingestion.sql",
    "check-ec2-status.py",
    "check-ec2-status.sh",
    "check-numeric-conversions.js",
    "check_processes.py",
    "check_processes.sh",
    "claude-export-continuous-pm2.json",
    "claude-export-continuous.js",
    "claude-export-pm2.config.js",
    "clean-git-history.sh",
    "com.munbon.claude-export.plist",
    "convert-all-services.sh",
    "convert-to-javascript.sh",
    "convert-ts-to-js-universal.sh",
    "create-admin-user.sh",
    "create-dockerfiles.sh",
    "debug",
    "deploy-all.sh",
    "deploy-cloud-apis.sh",
    "diagnose-consumer.sh",
    "diagnostic-query.sql",
    "encode-ssh-key.sh",
    "export-claude-conversations.sh",
    "export_aos_data.py",
    "fix-npm-dependencies.sh",
    "fix-shapefile-service.js",
    "frontend-health-dashboard.html",
    "get-tunnel-urls.sh",
    "import_ridplan_water_level_data.py",
    "index.html",
    "list-mssql-tables.js",
    "mock_server_test_report.json",
    "pm2-monitoring-services.config.js",
    "pm2-status.sh",
    "remote-setup.sh",
    "remove-hardcoded-credentials.sh",
    "setup-all-services.sh",
    "setup-conversation-cron.sh",
    "setup-local-environment.sh",
    "setup-test-environment.sh",
    "start-all-microservices.sh",
    "start-all-services.sh",
    "stop-all-microservices.sh",
    "taskmaster.config.json",
    "test-all-microservices.sh",
    "test-api-simple.sh",
    "test-docker-locally.sh",
    "test-endpoints.sh",
    "test-exact-connection.py",
    "test-mssql-connection.js",
    "test-redis-event-integration.sh",
    "test-ridplan-message.sh",
    "test-scada-ros-endpoints.sh",
    "test-sensor-id-mapping.ts",
    "test-sensor-id-simple.js",
    "test-shape-upload.sh",
    "test-zip-upload.sh",
    "test_mock_server.py",
    "test_scheduler_comprehensive.py",
    "unfinished-tasks-summary.js",
    "update-all-lambda-functions-fixed.sh",
    "update-aws-credentials.sh",
    "update-lambda-credentials.sh",
    "update-lambda-functions-fixed.sh",
    "update-lambda-functions.sh",
    "update_bff_tasks.py",
    "update_task_status.py",
    "verify-external-api-v2.sh",
    "verify-in-dbeaver.sql",
    "view-conversations.sh",
    "view-docs.sh",
    "~$SCADA Section Detailed Information 2025-07-13 V0.95 SL.xlsx",
    "~$aos_weather_data_2024-07-04_to_2024-10-31.xlsx",
)

S1B_PURGED_TEMP_SHAPEFILE_FILES = (
    "temp_shapefile_check/copy_to_ros_plots.js",
    "temp_shapefile_check/import_parcels_to_ros.py",
    "temp_shapefile_check/import_to_ros_plots.sql",
    "temp_shapefile_check/import_with_submember.sql",
    "temp_shapefile_check/update_zones.sql",
    "temp_shapefile_check/update_zones_fixed.sql",
    "temp_shapefile_check/upload_geopackage_to_ros.js",
)

S1C_KEEP_SCRIPTS = (
    "scripts/check-machine-boundary-contracts.sh",
)

S1C_PURGED_SCRIPTS = (
    "scripts/complete-migration-to-ec2.sh",
    "scripts/debug-server.sh",
    "scripts/deploy-all-services.sh",
    "scripts/deploy-to-ec2-docker.sh",
    "scripts/deploy-via-docker-commands.sh",
    "scripts/dispatch-sensor-data-tests-ec2.sh",
    "scripts/start-all-docker-services.sh",
)

S1B_PURGED_SCRIPTS = (
    "scripts/aws/setup-aws-infrastructure.sh",
    "scripts/aws/setup-ec2-instance.sh",
    "scripts/aws/setup-ecr.sh",
    "scripts/aws/setup-ecs-services.sh",
    "scripts/create-awd-tables.sql",
    "scripts/create-ec2-schemas.sql",
    "scripts/db/mongo/01-init-mongo.js",
    "scripts/db/postgres/01-init-postgis.sql",
    "scripts/db/postgres/02-gis-tables.sql",
    "scripts/db/postgres/03-auth-tables.sql",
    "scripts/db/postgres/04-sample-data-fixed.sql",
    "scripts/db/postgres/04-sample-data.sql",
    "scripts/db/postgres/05-gis-upload-tables.sql",
    "scripts/db/timescale/00-init-extensions.sql",
    "scripts/db/timescale/01-create-schemas.sql",
    "scripts/deploy-frontend-s3-cloudfront.sh",
    "scripts/deploy-sensor-data-api.sh",
    "scripts/deploy-to-ec2.sh",
    "scripts/docker/build-all.sh",
    "scripts/docker/scan-images.sh",
    "scripts/example_prd.txt",
    "scripts/influxdb/init-influxdb.sh",
    "scripts/install-postgres-ec2.sh",
    "scripts/kafka/create-topics.sh",
    "scripts/load-test-ec2.js",
    "scripts/prd.txt",
    "scripts/redis/init-redis.sh",
    "scripts/redis/redis.conf",
    "scripts/setup-service-env.sh",
    "scripts/test-all-services-local.sh",
)

S1B_SD_KEEP_TOP = (
    ".env.example",
    ".eslintrc.json",
    "CLAUDE.md",
    "MOISTURE_DATA_ANALYSIS_AND_SMOOTHING_RECOMMENDATIONS.md",
    "ecosystem.config.js",
    "ecosystem.consumer.config.js",
    "ecosystem.ec2.config.js",
    "jest.config.js",
    "jest.integration.config.js",
    "package-lock.json",
    "package.json",
    "pm2-permanent-tunnel.json",
    "tsconfig.json",
    "tsconfig.typecheck.json",
    "update-tunnel-url.js",
)

W3_S1B_SD_ADDED_TOP = (
    ".dockerignore",
    "Dockerfile",
)

S1B_SD_S01_TOP = (
    "check-ec2-logs.sh",
    "deploy-ec2-free.sh",
    "deploy-http-server.sh",
    "deploy-moisture-http-complete.sh",
    "deploy-oracle-cloud.sh",
    "deploy-to-ec2.sh",
    "diagnose-gateway-0001.sh",
    "test-deployed-api.sh",
    "test-gateway-0001-acceptance.sh",
    "test-moisture-with-sensors.sh",
)

S1B_SD_PURGED_TOP = (
    "COPY_PASTE_DNS_RECORDS.txt",
    "GATEWAY_0001_INVESTIGATION_REPORT.md",
    "HTTP_8080_VERIFICATION_REPORT.md",
    "auto-update-tunnel.sh",
    "check-all-sensors.js",
    "check-data-flow.sh",
    "check-data.js",
    "check-flood-sensor.js",
    "check-hypertable-status.ts",
    "check-lambda-logs.js",
    "check-moisture-200-ok.js",
    "check-moisture-e2e.js",
    "check-moisture-table.ts",
    "check-recent-moisture.js",
    "check-recent-moisture.ts",
    "check-registration.js",
    "check-sensor-registration.sh",
    "check-sensor-timestamps.js",
    "check-sqs-by-type.js",
    "check-sqs-types-simple.js",
    "check-sqs-water-level-count.js",
    "check-sqs.js",
    "check-tables-simple.ts",
    "check-water-level-data.js",
    "check-water-level-e2e.js",
    "check-water-level-today.js",
    "cloudflare-tunnel.service",
    "cloudflared-wrapper.sh",
    "debug-water-level-consumer.ts",
    "deploy-fly-io.sh",
    "deploy-oracle-free-tier.sh",
    "deploy-railway.sh",
    "deploy-render.sh",
    "find-ec2-region.sh",
    "find-mac-addresses.js",
    "find-sensor-25050005.js",
    "find-water-level-messages.js",
    "fix-ec2-hypertables.sql",
    "fix-moisture-processor.js",
    "fix-timescaledb.ts",
    "generate-api-keys.sh",
    "init-db.sql",
    "investigate-table-differences.js",
    "keep-alive-package.json",
    "keep-alive-service.js",
    "kill-consumer.sh",
    "lambda-to-oracle.js",
    "legacy-http-server.js",
    "moisture-e2e-readiness-check.sh",
    "monitor-moisture-requests.js",
    "monitor-oracle-api.sh",
    "monitor-sqs-progress.js",
    "monitor-tunnel-health.sh",
    "munbon-api-viewer.html",
    "network-monitor-30min.sh",
    "nginx-legacy-tls.conf",
    "oracle-aws-integration.js",
    "oracle-security-setup.sh",
    "pm2-consumer.json",
    "pm2-health-monitor.json",
    "pm2-moisture-tunnel.json",
    "pm2-permanent-tunnel-robust.json",
    "pm2-production.json",
    "pm2-tunnel-config.json",
    "pm2-tunnel.json",
    "process-all-sqs.js",
    "process-moisture-new-format.js",
    "process-sqs-messages.js",
    "process-sqs-with-awd-naming.js",
    "process-water-level-sqs.js",
    "process-water-level-with-registration.js",
    "quick-deploy-oracle.sh",
    "quick-fix-tunnel.sh",
    "quick-queue-check.js",
    "quick-tunnel.sh",
    "raw_profile.txt",
    "recreate-hypertables.sql",
    "recreate-trigger.js",
    "register-moisture-sensor.sh",
    "register-water-sensor.sql",
    "render-keep-alive.sh",
    "render.yaml",
    "run-consumer.sh",
    "run-sqs-analysis.sh",
    "search-sensors.js",
    "send-water-level-test.ts",
    "setup-cloudflare-tunnel.sh",
    "setup-free-domain-cloudflare.sh",
    "setup-free-dynamic-api-keys.sh",
    "setup-http-endpoint.sh",
    "setup-moisture-tunnel.sh",
    "setup-moonup-databases.sh",
    "setup-mssql-tunnel.sh",
    "setup-permanent-tunnel.sh",
    "simple-http-relay.js",
    "smoothed_profile.txt",
    "start-consumer.sh",
    "start-moisture-tunnel.sh",
    "start-server-with-test-keys.sh",
    "start-water-level-tunnel.sh",
    "test-api.js",
    "test-db-connection.ts",
    "test-db-direct.js",
    "test-direct-telemetry.js",
    "test-dual-tunnel.sh",
    "test-error-handling.js",
    "test-final-fix.js",
    "test-fixed-moisture.js",
    "test-flood-sensor.js",
    "test-health.js",
    "test-local-proxy.js",
    "test-moisture-auto-register.sh",
    "test-moisture-cloudflare.js",
    "test-moisture-data.sh",
    "test-moisture-sensor.js",
    "test-moisture-sensor.json",
    "test-mssql-access.sh",
    "test-mssql-connection.js",
    "test-new-moisture-format.js",
    "test-new-moisture-sensor.sh",
    "test-proxy-api.sh",
    "test-public-api.sh",
    "test-raw-insert.ts",
    "test-render-deployment.sh",
    "test-send-data.js",
    "test-single-sensor.js",
    "test-timescale-insert.sql",
    "test-trigger-insert.js",
    "test-trigger-status.js",
    "test-tunnel-connection.sh",
    "test-water-level-api.js",
    "test-water-level-token.js",
    "trace-moisture-flow.js",
    "tunnel-external-url.txt",
    "tunnel-url.txt",
    "update-lambda-oracle-endpoint.sh",
    "update-param-simple.js",
    "update-tunnel-parameter.js",
    "validate-moisture-format.js",
    "verify-trigger.js",
    "view-sensor-data.js",
)

S1B_SD_PURGED_SUBDIRS_FILES = (
    "services/sensor-data/api/unified.js",
    "services/sensor-data/patches/simple-http-server-accept-empty.ts",
    "services/sensor-data/patches/simple-http-server-validated.ts",
    "services/sensor-data/vercel-deployment/.gitignore",
    "services/sensor-data/vercel-deployment/api/ingest/[token]/telemetry.ts",
    "services/sensor-data/vercel-deployment/api/ingest/rid-ms/upload.ts",
    "services/sensor-data/vercel-deployment/api/water-levels/latest.ts",
    "services/sensor-data/vercel-deployment/package.json",
    "services/sensor-data/vercel-deployment/vercel.json",
)

S1B_SD_PURGED_SUBDIRS = (
    "services/sensor-data/vercel-deployment",
    "services/sensor-data/api",
    "services/sensor-data/patches",
)

S1B_FORBIDDEN_FRAGMENTS = (
    ".trivyignore",
    "test-send-data.js",
    "check-data.js",
    "check-sqs.js",
    "scripts/docker/",
    "scripts/aws/",
    "scripts/db/",
    "scripts/redis/",
    "scripts/kafka/",
    "scripts/influxdb/",
    "scripts/deploy-to-ec2.sh",
    "vercel-deployment/",
    "api/unified.js",
    "patches/simple-http-server-accept-empty",
    "patches/simple-http-server-validated",
    "temp_shapefile_check/copy_to_ros_plots.js",
    "temp_shapefile_check/import_parcels_to_ros.py",
    "temp_shapefile_check/import_to_ros_plots.sql",
    "temp_shapefile_check/import_with_submember.sql",
    "temp_shapefile_check/update_zones.sql",
    "temp_shapefile_check/update_zones_fixed.sql",
    "temp_shapefile_check/upload_geopackage_to_ros.js",
)

PINNED_DASHBOARD_HTMLS = (
    "frontend-moisture-graphs.html",
    "frontend-water-level-graphs.html",
)

S1C_ACTIVE_WORKFLOWS = (
    ".github/workflows/ci-required-gate.yml",
    ".github/workflows/control-plane-hardening-tests.yml",
    ".github/workflows/flow-monitoring-tests.yml",
    ".github/workflows/secret-scan.yml",
    ".github/workflows/sensor-data-cloud-jobs.yml",
    ".github/workflows/service-quality-gates.yml",
)

S1C_PURGED_WORKFLOWS = (
    ".github/workflows/build-and-push.yml.disabled",
    ".github/workflows/build-with-shared.yml.disabled",
    ".github/workflows/debug-build-context.yml.disabled",
    ".github/workflows/deploy-aws.yml.disabled",
    ".github/workflows/deploy-docker-hub.yml.disabled",
    ".github/workflows/deploy-ec2-docker-only.yml.disabled",
    ".github/workflows/deploy-ec2-docker.yml.disabled",
    ".github/workflows/deploy-ec2-simple.yml.disabled",
    ".github/workflows/deploy-ec2.yml.disabled",
    ".github/workflows/deploy-to-docker-hub.yml.disabled",
    ".github/workflows/diagnose-ssh-issue.yml.disabled",
    ".github/workflows/disabled-workflows.txt",
    ".github/workflows/docker-build.yml.disabled",
    ".github/workflows/docker-hub-deploy-final.yml.disabled",
    ".github/workflows/fix-docker-builds.yml.disabled",
    ".github/workflows/test-aws-connection.yml.disabled",
    ".github/workflows/test-ec2-connection.yml.disabled",
    ".github/workflows/test-single-service.yml.disabled",
)

S1C_FORBIDDEN_FRAGMENTS = (
    "services/bff-water-control",
    "../bff-water-control",
    "services/external-api",
    "../external-api",
    "services/sensor-location-mapping",
    "../sensor-location-mapping",
    "temp_shapefile_check/test_moisture_e2e",
    "deploy-external-api-v2-ec2.sh",
    "fix-github-actions-deployment.sh",
    "lambda-proxy-function-fixed",
    "lambda-proxy-function",
    "load-credentials.sh",
    "load-ec2-config.sh",
    "pm2-ecosystem.config",
    "start-services-pm2.sh",
    "test-services.sh",
    "test-updated-endpoints.sh",
    "update-ec2-ip.sh",
    "check-ec2-logs.sh",
    "deploy-ec2-free.sh",
    "deploy-http-server.sh",
    "deploy-moisture-http-complete.sh",
    "deploy-oracle-cloud.sh",
    "services/sensor-data/deploy-to-ec2.sh",
    "diagnose-gateway-0001.sh",
    "test-deployed-api.sh",
    "test-gateway-0001-acceptance.sh",
    "test-moisture-with-sensors.sh",
    "complete-migration-to-ec2.sh",
    "debug-server.sh",
    "deploy-all-services.sh",
    "deploy-to-ec2-docker.sh",
    "deploy-via-docker-commands.sh",
    "dispatch-sensor-data-tests-ec2.sh",
    "start-all-docker-services.sh",
    *(Path(p).name for p in S1C_PURGED_WORKFLOWS),
)


LIVE_CODE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".mjs",
    ".cjs",
    ".json",
    ".yml",
    ".yaml",
    ".sh",
    ".sql",
}

HASH_COMMENT_SUFFIXES = {".py", ".sh", ".yml", ".yaml", ".txt", ".toml"}
SLASH_COMMENT_SUFFIXES = {".ts", ".tsx", ".js", ".mjs", ".cjs"}
ACTIVE_ROOT_CONFIGS = {"Makefile", "ecosystem.config.js", "pm2-services.ecosystem.config.js"}


def _clean_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )
    return env


def tracked_paths(root: Path, *pathspecs: str) -> list[str]:
    """Return sorted index-tracked paths matching literal ``pathspecs``."""
    command = ["git", "--literal-pathspecs", "-C", str(root), "ls-files", "-z"]
    if pathspecs:
        command.append("--")
        command.extend(pathspecs)
    output = subprocess.check_output(command, env=_clean_git_env())
    if not output:
        return []
    return sorted(
        entry.decode("utf-8", errors="surrogateescape")
        for entry in output.split(b"\x00")
        if entry
    )


def unignored_untracked_paths(root: Path, *pathspecs: str) -> list[str]:
    """Return sorted unignored untracked paths matching literal ``pathspecs``."""
    command = [
        "git",
        "--literal-pathspecs",
        "-c",
        f"core.excludesFile={os.devnull}",
        "-C",
        str(root),
        "ls-files",
        "--others",
        "--exclude-standard",
        "-z",
    ]
    if pathspecs:
        command.append("--")
        command.extend(pathspecs)
    output = subprocess.check_output(command, env=_clean_git_env())
    if not output:
        return []
    return sorted(
        entry.decode("utf-8", errors="surrogateescape")
        for entry in output.split(b"\x00")
        if entry
    )


def _is_active_service_root_file(name: str, suffix: str) -> bool:
    if name in {"package.json", "Dockerfile", "pyproject.toml"}:
        return True
    if name.startswith("requirements") and suffix == ".txt":
        return True
    if name.startswith("ecosystem") and name.endswith(".config.js"):
        return True
    if name.startswith("tsconfig") and suffix == ".json":
        return True
    if name.startswith("next.config."):
        return True
    if name.startswith("docker-compose") and suffix in {".yml", ".yaml"}:
        return True
    return suffix in {".sh", ".py"}


def _is_live_code_path(rel_path: str) -> bool:
    if rel_path in ACTIVE_ROOT_CONFIGS:
        return True
    path = Path(rel_path)
    if path.name == "package-lock.json":
        return False
    if rel_path.startswith(("ops/", "infra/", "scripts/", "tools/", "contracts/")):
        return path.suffix in LIVE_CODE_SUFFIXES
    if rel_path.startswith("packages/"):
        parts = path.parts
        if len(parts) >= 3 and parts[2] == "tests":
            return False
        return path.suffix in LIVE_CODE_SUFFIXES or path.name == "pyproject.toml"
    if rel_path.startswith(".github/workflows/"):
        return path.suffix in {".yml", ".yaml"}
    parts = path.parts
    if len(parts) >= 3 and parts[0] == "services" and parts[1] in ACTIVE_SERVICES:
        if len(parts) == 3:
            return _is_active_service_root_file(path.name, path.suffix)
        if parts[2] in {"src", "scripts", "migrations", "config", "_build"}:
            return path.suffix in LIVE_CODE_SUFFIXES
    return False


def live_code_files(root: Path) -> list[Path]:
    """Enumerate tracked executable/config files in active control-plane surfaces."""
    return [root / rel for rel in tracked_paths(root) if _is_live_code_path(rel)]


def _strip_comment(line: str, path: Path) -> str:
    """Strip line comments while preserving ``#``, ``//``, and ``--`` inside quotes."""
    if path.name == "Makefile" or path.name == "Dockerfile" or path.suffix in HASH_COMMENT_SUFFIXES:
        marker = "#"
    elif path.suffix in SLASH_COMMENT_SUFFIXES:
        marker = "//"
    elif path.suffix == ".sql":
        marker = "--"
    else:
        return line

    quote: str | None = None
    escaped = False
    index = 0
    length = len(line)
    while index < length:
        ch = line[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if quote is not None:
            if ch == "\\" and quote in {'"', "'", "`"}:
                escaped = True
            elif ch == quote:
                quote = None
            index += 1
            continue
        if ch in {'"', "'", "`"}:
            quote = ch
            index += 1
            continue
        if marker == "#" and ch == "#":
            if (
                (
                    path.name == "Dockerfile"
                    or path.suffix in {".txt", ".yml", ".yaml", ".sh"}
                )
                and index > 0
                and not line[index - 1].isspace()
            ):
                index += 1
                continue
            return line[:index]
        if marker == "//" and line[index : index + 2] == "//":
            return line[:index]
        if marker == "--" and line[index : index + 2] == "--":
            return line[:index]
        index += 1
    return line


def _fragment_pattern(fragment: str) -> re.Pattern[str]:
    if fragment.endswith("/"):
        return re.compile(rf"(?<![A-Za-z0-9_.\-]){re.escape(fragment)}")
    return re.compile(
        rf"(?<![A-Za-z0-9_.\-]){re.escape(fragment)}(?![A-Za-z0-9_\-])"
    )


def find_purged_references(root: Path, fragments: tuple[str, ...]) -> list[str]:
    """Scan non-comment lines of active executable/config files for purged path fragments."""
    patterns = [(fragment, _fragment_pattern(fragment)) for fragment in fragments]
    offenders: list[str] = []
    for path in live_code_files(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, raw_line in enumerate(text.splitlines(), 1):
            code = _strip_comment(raw_line, path)
            if not code.strip():
                continue
            for fragment, pattern in patterns:
                if pattern.search(code):
                    offenders.append(f"{rel}:{lineno}:{fragment}")
    return offenders


def _load_scanner():
    module_name = "w1_s1a_scan_tracked_secrets"
    spec = importlib.util.spec_from_file_location(module_name, SCANNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_w1_s1a_purged_trees_are_not_tracked():
    remaining = tracked_paths(ROOT, *S1A_PURGED_PREFIXES)
    assert remaining == [], (
        f"W1-S1a purged paths remain tracked ({len(remaining)} files); "
        f"sample: {remaining[:10]}"
    )
    stray = unignored_untracked_paths(
        ROOT, *S1A_PURGED_CODE_DIRS, *S1A_PURGED_EXACT_FILES
    )
    assert stray == [], (
        f"W1-S1a purged code paths have unignored leftovers on disk: {stray[:10]}"
    )


def test_makefile_is_clean_and_slice_files_have_zero_blocked_secret_findings():
    makefile = ROOT / "Makefile"
    text = makefile.read_text(encoding="utf-8")
    targets = [
        match.group(1)
        for line in text.splitlines()
        if (match := re.match(r"^([A-Za-z0-9_.-]+)\s*:", line))
        and match.group(1) != ".PHONY"
    ]
    assert targets == ["help", "test-root", "check-contracts"], (
        f"unexpected Makefile targets: {targets}"
    )
    for stale_fragment in (
        "infrastructure/kubernetes",
        "docker-compose",
        "kubectl",
        "templates",
        "services/*/*",
    ):
        assert stale_fragment not in text, (
            f"Makefile still contains stale fragment: {stale_fragment}"
        )

    scanner = _load_scanner()
    head_oid = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        env=_clean_git_env(),
        text=True,
    ).strip()
    policy = scanner._load_policy(ROOT, head_oid, object_id_length=len(head_oid))
    blocked: list[tuple[str, int, str, str]] = []
    for rel_path in HYGIENE_SLICE_SELF_SCAN_PATHS:
        findings = scanner._classify_blob(
            rel_path, (ROOT / rel_path).read_bytes(), policy, frozenset()
        )
        blocked.extend(
            (finding.file, finding.line, finding.rule, finding.status)
            for finding in findings
            if finding.status == "blocked"
        )
    assert sorted(blocked) == [], (
        f"W1-S1a/W1-S1b/W1-S1c slice files have blocked secret-scan findings: {sorted(blocked)}"
    )


def test_keepers_and_claude_md_accuracy():
    expected_services = set(ACTIVE_SERVICES) | set(PINNED_LEGACY_SERVICES)
    actual_services = {
        Path(rel).parts[1]
        for rel in tracked_paths(ROOT, "services")
        if len(Path(rel).parts) >= 2
    }
    assert actual_services == expected_services, (
        f"tracked services/* mismatch: "
        f"extra={sorted(actual_services - expected_services)}, "
        f"missing={sorted(expected_services - actual_services)}"
    )
    assert tracked_paths(ROOT, "shared/nodejs/package.json") == [
        "shared/nodejs/package.json"
    ]
    assert len(tracked_paths(ROOT, "services/sensor-data/data")) >= 26
    missing_lockfiles = [
        rel for rel in PROTECTED_LOCKFILES if not tracked_paths(ROOT, rel)
    ]
    assert missing_lockfiles == [], f"protected lockfiles missing: {missing_lockfiles}"
    missing_root = [rel for rel in PINNED_ROOT_FILES if not tracked_paths(ROOT, rel)]
    assert missing_root == [], f"pinned root files missing: {missing_root}"

    claude = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    for stale_claim in (
        "48 microservices",
        "typescript-common",
        "~18 services",
        "~9 services",
        "18 tracked dirs",
        "8 pinned legacy",
        "remaining 8 tracked",
        ".disabled",
        "mostly manual/disabled",
        "Wave 1C",
        "W1-S1c",
        "bff-water-control",
        "external-api",
        "sensor-location-mapping",
    ):
        assert stale_claim not in claude, f"CLAUDE.md retains stale claim: {stale_claim}"
    assert f"{len(expected_services)} tracked dirs" in claude
    assert "5 pinned legacy/dormant" in claude
    assert "remaining 5 tracked" in claude
    assert "shared/nodejs" in claude
    assert "services/gis" in claude
    for service in sorted(expected_services):
        assert service in claude, f"CLAUDE.md missing tracked service: {service}"


def test_no_live_code_references_to_w1_s1a_purged_paths():
    offenders = find_purged_references(ROOT, S1A_FORBIDDEN_FRAGMENTS)
    assert offenders == [], f"active code references purged W1-S1a paths: {offenders}"


def test_tracked_paths_and_live_scanner_handle_edge_cases(tmp_path, monkeypatch):
    repo = tmp_path / "scratch"
    repo.mkdir()
    git_env = _clean_git_env()
    subprocess.run(["git", "init", "--quiet", str(repo)], env=git_env, check=True)
    # Global excludes must not hide unignored leftovers in purged dirs
    fake_home = tmp_path / "home"
    (fake_home / ".config/git").mkdir(parents=True)
    (fake_home / ".config/git/ignore").write_text("*.py\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(fake_home))
    (repo / ".gitignore").write_text(
        ".claude/\n**/node_modules/\n", encoding="utf-8"
    )
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.json").write_text("{}\n", encoding="utf-8")
    (repo / "services/mock-server/node_modules/pkg").mkdir(parents=True)
    (repo / "services/mock-server/node_modules/pkg/index.js").write_text(
        "module.exports = {};\n", encoding="utf-8"
    )

    assert tracked_paths(repo, ".claude") == []
    assert unignored_untracked_paths(repo, "services/mock-server") == []

    (repo / "services/mock-server/stray.py").write_text("x = 1\n", encoding="utf-8")
    assert unignored_untracked_paths(repo, "services/mock-server") == [
        "services/mock-server/stray.py"
    ]

    (repo / ".claude/leaked.json").write_text("{}\n", encoding="utf-8")
    bracket_file = repo / "services/scada-gate-control-web/src/[gateId].ts"
    bracket_file.parent.mkdir(parents=True)
    bracket_file.write_text("export const x = 1;\n", encoding="utf-8")

    # Quote-masked '#' and '//' plus .sql / requirements.txt / Dockerfile / ecosystem.config.js coverage
    dockerfile = repo / "services/flow-monitoring/Dockerfile"
    dockerfile.parent.mkdir(parents=True)
    dockerfile.write_text(
        "RUN pip install git+https://example.invalid/repo.git#subdirectory=shared/python\n"
        "# services/weather-monitoring\n"
        "COPY . /app # services/weather-monitoring\n",
        encoding="utf-8",
    )
    req = repo / "services/bff-water-planning/requirements.txt"
    req.parent.mkdir(parents=True)
    req.write_text(
        "munbon-shared==1.0.0\n"
        "git+https://example.invalid/repo.git#subdirectory=shared/python\n"
        "# services/weather-monitoring\n"
        "requests==2.32.0 # services/weather-monitoring\n",
        encoding="utf-8",
    )
    sh_file = repo / "services/bff-water-planning/run.sh"
    sh_file.write_text(
        "echo git+https://example.invalid/repo.git#subdirectory=shared/python\n"
        "echo ok # services/weather-monitoring\n",
        encoding="utf-8",
    )
    yml_file = repo / ".github/workflows/sample.yml"
    yml_file.parent.mkdir(parents=True)
    yml_file.write_text(
        "run: pip install git+https://example.invalid/repo.git#subdirectory=shared/python\n"
        "# services/weather-monitoring\n",
        encoding="utf-8",
    )
    sql = repo / "services/bff-water-planning/migrations/001.sql"
    sql.parent.mkdir(parents=True)
    sql.write_text("-- shared/python\nSELECT 'shared/python';\n", encoding="utf-8")
    eco = repo / "services/sensor-data/ecosystem.config.js"
    eco.parent.mkdir(parents=True)
    eco.write_text(
        'const url = "http://x#frag"; const p = "../mock-server";\n'
        'const q = "//comment-like" + "services/mock-server";\n'
        "// services/weather-monitoring\n",
        encoding="utf-8",
    )
    py_file = repo / "services/scheduler/src/mod.py"
    py_file.parent.mkdir(parents=True)
    py_file.write_text(
        'x = "a#b"; y = "services/mock-server"\n# services/weather-monitoring\n',
        encoding="utf-8",
    )

    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "add",
            "-f",
            ".claude/leaked.json",
            "services/scada-gate-control-web/src/[gateId].ts",
            "services/flow-monitoring/Dockerfile",
            "services/bff-water-planning/requirements.txt",
            "services/bff-water-planning/run.sh",
            ".github/workflows/sample.yml",
            "services/bff-water-planning/migrations/001.sql",
            "services/sensor-data/ecosystem.config.js",
            "services/scheduler/src/mod.py",
        ],
        env=git_env,
        check=True,
    )

    assert tracked_paths(repo, ".claude") == [".claude/leaked.json"]
    assert tracked_paths(
        repo, "services/scada-gate-control-web/src/[gateId].ts"
    ) == ["services/scada-gate-control-web/src/[gateId].ts"]
    offenders = find_purged_references(repo, S1A_FORBIDDEN_FRAGMENTS)
    assert offenders == [
        ".github/workflows/sample.yml:1:shared/python",
        "services/bff-water-planning/migrations/001.sql:2:shared/python",
        "services/bff-water-planning/requirements.txt:1:munbon-shared",
        "services/bff-water-planning/requirements.txt:2:shared/python",
        "services/bff-water-planning/run.sh:1:shared/python",
        "services/flow-monitoring/Dockerfile:1:shared/python",
        "services/scheduler/src/mod.py:1:services/mock-server",
        "services/sensor-data/ecosystem.config.js:1:../mock-server",
        "services/sensor-data/ecosystem.config.js:2:services/mock-server",
    ]
    patch_file = repo / "services/sensor-data/src/check.ts"
    patch_file.parent.mkdir(parents=True)
    patch_file.write_text(
        'import "patches/simple-http-server-accept-empty.ts";\n'
        'import "patches/simple-http-server-validated.ts";\n',
        encoding="utf-8",
    )
    script_file = repo / "scripts/check.sh"
    script_file.parent.mkdir(parents=True)
    script_file.write_text(
        "source load-credentials.sh\n# deploy-ec2.yml.disabled\n",
        encoding="utf-8",
    )
    wf_file = repo / ".github/workflows/ref.yml"
    wf_file.write_text("run: echo deploy-ec2.yml.disabled\n", encoding="utf-8")
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "add",
            "-f",
            "services/sensor-data/src/check.ts",
            "scripts/check.sh",
            ".github/workflows/ref.yml",
        ],
        env=git_env,
        check=True,
    )
    assert find_purged_references(repo, S1B_FORBIDDEN_FRAGMENTS) == [
        "services/sensor-data/src/check.ts:1:patches/simple-http-server-accept-empty",
        "services/sensor-data/src/check.ts:2:patches/simple-http-server-validated",
    ]
    assert find_purged_references(repo, S1C_FORBIDDEN_FRAGMENTS) == [
        ".github/workflows/ref.yml:1:deploy-ec2.yml.disabled",
        "scripts/check.sh:1:load-credentials.sh",
    ]


def test_w1_s1b_root_scripts_and_temp_shapefile_partition():
    pinned = set(PINNED_ROOT_FILES)
    s01 = set(S1B_S01_ROOT_FILES)
    archive_hold = set(S1B_ARCHIVE_HOLD_ROOT_FILES)
    purged = set(S1B_PURGED_ROOT_FILES)

    assert not (pinned & s01)
    assert not (pinned & archive_hold)
    assert not (pinned & purged)
    assert not (s01 & archive_hold)
    assert not (s01 & purged)
    assert not (archive_hold & purged)
    assert len(pinned) + len(s01) + len(archive_hold) + len(purged) == 162

    remaining_root = tracked_paths(ROOT, *S1B_PURGED_ROOT_FILES)
    assert remaining_root == [], (
        f"W1-S1b purged root files remain tracked ({len(remaining_root)}); "
        f"sample: {remaining_root[:10]}"
    )
    stray_root = unignored_untracked_paths(ROOT, *S1B_PURGED_ROOT_FILES)
    assert stray_root == [], (
        f"W1-S1b purged root files have unignored leftovers: {stray_root[:10]}"
    )

    actual_top = {rel for rel in tracked_paths(ROOT) if "/" not in rel}
    expected_top = pinned
    if actual_top != expected_top:
        extra = actual_top - expected_top
        missing = sorted(expected_top - actual_top)
        extra_retired = len(extra & archive_hold)
        extra_other = sorted(extra - archive_hold)
        raise AssertionError(
            f"tracked root files mismatch: "
            f"extra_other={extra_other}, extra_retired_count={extra_retired}, missing={missing}"
        )

    remaining_c1_root = tracked_paths(ROOT, *S1B_ARCHIVE_HOLD_ROOT_FILES)
    if remaining_c1_root:
        raise AssertionError(
            f"W1-S4 retired Track C1 root files remain tracked ({len(remaining_c1_root)})"
        )
    if any(os.path.lexists(ROOT / rel) for rel in S1B_ARCHIVE_HOLD_ROOT_FILES):
        count = sum(1 for rel in S1B_ARCHIVE_HOLD_ROOT_FILES if os.path.lexists(ROOT / rel))
        raise AssertionError(f"W1-S4 retired Track C1 root files remain on disk ({count})")

    remaining_c1_dirs = tracked_paths(ROOT, *C1_RETIRED_DIRS)
    if remaining_c1_dirs:
        raise AssertionError(
            f"W1-S4 retired Track C1 directories remain tracked ({len(remaining_c1_dirs)})"
        )
    if any(os.path.lexists(ROOT / d) for d in C1_RETIRED_DIRS):
        count = sum(1 for d in C1_RETIRED_DIRS if os.path.lexists(ROOT / d))
        raise AssertionError(f"W1-S4 retired Track C1 directories remain on disk ({count})")

    remaining_tsc = tracked_paths(ROOT, *S1B_PURGED_TEMP_SHAPEFILE_FILES)
    assert remaining_tsc == [], (
        f"W1-S1b purged temp_shapefile_check files remain tracked: {remaining_tsc}"
    )
    assert (
        unignored_untracked_paths(
            ROOT, *S1B_PURGED_TEMP_SHAPEFILE_FILES, *S1B_PURGED_SCRIPTS, *S1C_PURGED_SCRIPTS
        )
        == []
    )
    assert tracked_paths(ROOT, "temp_shapefile_check") == []
    assert not os.path.lexists(ROOT / "temp_shapefile_check/test_moisture_e2e.js")

    remaining_scripts = tracked_paths(ROOT, *S1B_PURGED_SCRIPTS, *S1C_PURGED_SCRIPTS)
    assert remaining_scripts == [], (
        f"W1-S1b/W1-S1c purged scripts remain tracked ({len(remaining_scripts)}); "
        f"sample: {remaining_scripts[:10]}"
    )
    assert tracked_paths(ROOT, "scripts") == list(S1C_KEEP_SCRIPTS)


def test_no_live_code_references_to_w1_s1b_purged_paths():
    offenders = find_purged_references(ROOT, S1B_FORBIDDEN_FRAGMENTS)
    assert offenders == [], f"active code references purged W1-S1b paths: {offenders}"
    for html_rel in PINNED_DASHBOARD_HTMLS:
        html = (ROOT / html_rel).read_text(encoding="utf-8")
        for match in re.finditer(r'<script[^>]+src=["\']([^"\']+)["\']', html):
            src = match.group(1)
            if src.startswith(("http://", "https://", "//")):
                continue
            assert tracked_paths(ROOT, src) == [src], (
                f"{html_rel} loads untracked local script: {src}"
            )


def _c1_source_commit_present(repo: Path, commit: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo), "--no-lazy-fetch", "--no-replace-objects", "cat-file", "-t", commit],
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        if proc.stderr.strip():
            raise AssertionError(f"git cat-file emitted unexpected stderr: {proc.stderr.strip()}")
        if proc.stdout.strip() != "commit":
            raise AssertionError(f"unexpected object type for pinned C1 source: {proc.stdout!r}")
        return True
    err_lines = [ln.strip().lower() for ln in proc.stderr.splitlines() if ln.strip()]
    allowed_missing = {
        f"fatal: not a valid object name {commit.lower()}",
        "fatal: git cat-file: could not get object info",
    }
    if len(err_lines) == 1 and err_lines[0] in allowed_missing:
        return False
    raise AssertionError(f"git cat-file failed unexpectedly (rc={proc.returncode}): {proc.stderr.strip()}")


def test_w1_s4_track_c1_59_assets_retired_and_tools_pinned():
    assert len(ACTIVE_SERVICES) == 11
    assert tracked_paths(ROOT, "tools/dev/c1_inventory.py") == ["tools/dev/c1_inventory.py"]
    assert tracked_paths(ROOT, "tools/dev/w1_s4/c1_archive.py") == ["tools/dev/w1_s4/c1_archive.py"]
    readme_rel = "services/ros/scripts/README.md"
    assert tracked_paths(ROOT, readme_rel) == [readme_rel]
    readme_text = (ROOT / readme_rel).read_text(encoding="utf-8").lower()
    assert "retired" in readme_text
    assert "hardcode" in readme_text
    assert "no retired track c1 workbook" in readme_text

    mod_name = "_c1_inventory_hygiene_check"
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / "tools/dev/c1_inventory.py")
    assert spec is not None and spec.loader is not None
    c1_mod = importlib.util.module_from_spec(spec)
    prev = sys.modules.get(mod_name)
    sys.modules[mod_name] = c1_mod
    try:
        spec.loader.exec_module(c1_mod)
        assert c1_mod._SOURCE == "37700d521f841693e420cc3416ab788293053f95"
        if _c1_source_commit_present(ROOT, c1_mod._SOURCE):
            pinned_entries = c1_mod._snapshot(ROOT, c1_mod._SOURCE)
            assert len(pinned_entries) == 59
            assert sum(entry.size for entry in pinned_entries.values()) == 25_657_354
            retired_59 = tuple(sorted(pinned_entries.keys()))
            remaining = tracked_paths(ROOT, *retired_59)
            if remaining:
                raise AssertionError(f"retired Track C1 assets remain tracked ({len(remaining)})")
            leftover_count = sum(1 for p in retired_59 if os.path.lexists(ROOT / p))
            if leftover_count:
                raise AssertionError(f"retired Track C1 assets remain on disk ({leftover_count})")
    finally:
        if prev is None:
            sys.modules.pop(mod_name, None)
        else:
            sys.modules[mod_name] = prev


def test_w1_s1b_sensor_data_hygiene_and_package_scripts():
    keep_top = set(S1B_SD_KEEP_TOP)
    s01_top = set(S1B_SD_S01_TOP)
    purged_top = set(S1B_SD_PURGED_TOP)
    w3_s1b_top = set(W3_S1B_SD_ADDED_TOP)

    assert not (keep_top & s01_top)
    assert not (keep_top & purged_top)
    assert not (s01_top & purged_top)
    assert not (w3_s1b_top & keep_top)
    assert not (w3_s1b_top & s01_top)
    assert not (w3_s1b_top & purged_top)
    assert len(keep_top) + len(s01_top) + len(purged_top) == 166
    assert len(set(S1B_SD_PURGED_SUBDIRS_FILES)) == 9

    purged_sd_paths = [f"services/sensor-data/{name}" for name in S1B_SD_PURGED_TOP]
    remaining_sd = tracked_paths(
        ROOT, *purged_sd_paths, *S1B_SD_PURGED_SUBDIRS, *S1B_SD_PURGED_SUBDIRS_FILES
    )
    assert remaining_sd == [], (
        f"W1-S1b purged sensor-data files remain tracked ({len(remaining_sd)}); "
        f"sample: {remaining_sd[:10]}"
    )
    stray_sd = unignored_untracked_paths(
        ROOT, *purged_sd_paths, *S1B_SD_PURGED_SUBDIRS, *S1B_SD_PURGED_SUBDIRS_FILES
    )
    assert stray_sd == [], (
        f"W1-S1b purged sensor-data files have unignored leftovers: {stray_sd[:10]}"
    )

    actual_sd_top = {
        Path(rel).name
        for rel in tracked_paths(ROOT, "services/sensor-data")
        if len(Path(rel).parts) == 3
    }
    expected_sd_top = keep_top | w3_s1b_top
    assert actual_sd_top == expected_sd_top, (
        f"tracked sensor-data top-level mismatch: "
        f"extra={sorted(actual_sd_top - expected_sd_top)}, "
        f"missing={sorted(expected_sd_top - actual_sd_top)}"
    )
    sd_claude = (ROOT / "services/sensor-data/CLAUDE.md").read_text(encoding="utf-8")
    assert "~150 root scripts" not in sd_claude
    for retired_sd_script in S1B_SD_S01_TOP:
        assert retired_sd_script not in sd_claude, (
            f"services/sensor-data/CLAUDE.md references retired script: {retired_sd_script}"
        )

    pkg = json.loads((ROOT / "services/sensor-data/package.json").read_text(encoding="utf-8"))
    scripts = pkg["scripts"]
    expected_scripts = {
        "start",
        "dev",
        "consumer",
        "consumer:dev",
        "build",
        "typecheck",
        "test",
        "test:unit",
        "test:integration",
        "test:watch",
        "lint",
        "clean",
    }
    assert set(scripts) == expected_scripts, (
        f"unexpected sensor-data scripts: "
        f"extra={sorted(set(scripts) - expected_scripts)}, "
        f"missing={sorted(expected_scripts - set(scripts))}"
    )


def test_w1_s1c_purged_paths_and_workflows_partition():
    purged_service_dirs = tuple(f"services/{svc}" for svc in S1C_PURGED_SERVICES)
    assert len(purged_service_dirs) == 3
    assert len(S1B_S01_ROOT_FILES) == 12
    assert len(S1B_SD_S01_TOP) == 10
    assert len(S1C_PURGED_SCRIPTS) == 7
    assert len(S1C_ACTIVE_WORKFLOWS) == 6
    assert len(S1C_PURGED_WORKFLOWS) == 18
    assert not (set(S1C_ACTIVE_WORKFLOWS) & set(S1C_PURGED_WORKFLOWS))
    assert len(S1C_FORBIDDEN_FRAGMENTS) == 53

    purged_sd_s01 = tuple(f"services/sensor-data/{name}" for name in S1B_SD_S01_TOP)
    linked_dirs = [d for d in purged_service_dirs if os.path.islink(ROOT / d)]
    assert linked_dirs == [], (
        f"W1-S1c purged service dirs must not be symlinks: {linked_dirs}"
    )
    remaining_dirs = tracked_paths(ROOT, *purged_service_dirs, *S1C_PURGED_WORKFLOWS)
    assert remaining_dirs == [], (
        f"W1-S1c purged service/workflow paths remain tracked ({len(remaining_dirs)}); "
        f"sample: {remaining_dirs[:10]}"
    )
    stray_dirs = unignored_untracked_paths(
        ROOT, *purged_service_dirs, *S1C_PURGED_WORKFLOWS
    )
    assert stray_dirs == [], (
        f"W1-S1c purged service/workflow paths have unignored leftovers: {stray_dirs[:10]}"
    )

    concrete_files = (
        *S1B_S01_ROOT_FILES,
        *purged_sd_s01,
        *S1C_PURGED_SCRIPTS,
        *S1C_PURGED_WORKFLOWS,
        "temp_shapefile_check/test_moisture_e2e.js",
    )
    remaining_files = tracked_paths(ROOT, *concrete_files)
    assert remaining_files == [], (
        f"W1-S1c purged files remain tracked ({len(remaining_files)}); "
        f"sample: {remaining_files[:10]}"
    )
    present_files = [rel for rel in concrete_files if os.path.lexists(ROOT / rel)]
    assert present_files == [], (
        f"W1-S1c purged files remain on disk: {present_files[:10]}"
    )

    assert tracked_paths(ROOT, ".github/workflows") == list(S1C_ACTIVE_WORKFLOWS)


def test_no_live_code_references_to_w1_s1c_purged_paths():
    offenders = find_purged_references(ROOT, S1C_FORBIDDEN_FRAGMENTS)
    assert offenders == [], f"active code references purged W1-S1c paths: {offenders}"


S2A_PURGED_FLOW_FILES = (
    "services/flow-monitoring/src/db/influxdb_client.py",
    "services/flow-monitoring/src/services/kafka_consumer.py",
    "services/flow-monitoring/tests/unit/test_influx_connect.py",
)
S2A_FORBIDDEN_FLOW_FRAGMENTS = (
    "influxdb_client",
    "kafka_consumer",
    "aiokafka",
    "InfluxDBDisabledError",
    "InfluxDBClient",
    "KafkaConsumerService",
)


def test_w1_s2a_influx_kafka_removed():
    remaining = tracked_paths(ROOT, *S2A_PURGED_FLOW_FILES)
    assert remaining == [], f"W1-S2a purged files remain tracked: {remaining}"
    present = [rel for rel in S2A_PURGED_FLOW_FILES if os.path.lexists(ROOT / rel)]
    assert present == [], f"W1-S2a purged files remain on disk: {present}"

    flow_files = [
        ROOT / rel
        for rel in tracked_paths(ROOT, "services/flow-monitoring/src")
        if rel.endswith(".py")
    ]
    offenders: list[tuple[str, str]] = []
    for path in flow_files:
        rel = path.relative_to(ROOT).as_posix()
        for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            code = _strip_comment(raw_line, path)
            for fragment in S2A_FORBIDDEN_FLOW_FRAGMENTS:
                if fragment in code:
                    offenders.append((rel, fragment))
    assert offenders == [], f"flow-monitoring retains retired InfluxDB/Kafka refs: {offenders}"

    for rel in (".github/workflows/flow-monitoring-tests.yml", "pm2-services.ecosystem.config.js"):
        path = ROOT / rel
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            code = _strip_comment(raw_line, path)
            assert "INFLUXDB_" not in code, f"{rel} retains retired INFLUXDB_ ref: {raw_line}"


def test_live_code_paths_include_water_planning_core_package():
    assert _is_live_code_path(
        "packages/water-planning-core/src/water_planning_core/db/models.py"
    )
    assert _is_live_code_path("packages/water-planning-core/pyproject.toml")
    assert _is_live_code_path("packages/water-planning-core/_build/pep517_backend.py")
    assert not _is_live_code_path(
        "packages/water-planning-core/tests/test_zero_upward_imports.py"
    )
    pkg_dir = ROOT / "packages" / "water-planning-core"
    disk_files = {
        path.relative_to(ROOT).as_posix()
        for path in pkg_dir.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    matched = {rel for rel in disk_files if _is_live_code_path(rel)}
    for required in (
        "packages/water-planning-core/pyproject.toml",
        "packages/water-planning-core/_build/pep517_backend.py",
        "packages/water-planning-core/src/water_planning_core/db/models.py",
    ):
        assert required in matched


def test_live_code_paths_include_canal_control_api_package():
    for rel in (
        "services/canal-control-api/pyproject.toml",
        "services/canal-control-api/_build/pep517_backend.py",
        "services/canal-control-api/src/canal_control_api/settings.py",
    ):
        assert _is_live_code_path(rel), f"expected live code path: {rel}"
    assert not _is_live_code_path(
        "services/canal-control-api/tests/unit/test_settings.py"
    )
