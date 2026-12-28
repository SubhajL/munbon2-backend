"""Path bootstrap + required-env bootstrap (PR 4.2 / 4.4a-1 / W2-S1e)."""

import os
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

# Passwordless dummy upstream URLs so tests never require a developer .env.
os.environ.setdefault("POSTGRES_URL", "postgresql://ci-dummy@127.0.0.1:59999/ci_unused")
os.environ.setdefault("REDIS_URL", "redis://ci-dummy:6379/4")
os.environ.setdefault("ROS_SERVICE_URL", "http://ci-dummy")
os.environ.setdefault("GIS_SERVICE_URL", "http://ci-dummy")
os.environ.setdefault("FLOW_MONITORING_URL", "http://ci-dummy")
os.environ.setdefault("ROS_GIS_URL", "http://ci-dummy")
os.environ.setdefault("WEATHER_SERVICE_URL", "http://ci-dummy")
os.environ.setdefault("AUTH_SERVICE_URL", "http://ci-dummy")

# A 47-byte, non-repeating, non-denylisted secret so the strong-secret validator
# accepts the test process regardless of the developer .env's JWT_SECRET_KEY.
os.environ.setdefault(
    "JWT_SECRET_KEY", "test-scheduler-jwt-secret-key-0123456789abcdef"
)
os.environ.setdefault("JWT_ISSUER", "munbon-auth-test")
os.environ.setdefault("JWT_AUDIENCE", "munbon-scheduler-test")
os.environ.setdefault("JWT_ACCESS_TOKEN_TYPE", "access")
os.environ.setdefault("JWT_CLAIM_POLICY_MODE", "compat")
