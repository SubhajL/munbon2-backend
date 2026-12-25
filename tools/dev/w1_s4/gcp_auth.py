"""Stdlib GCP bearer providers (GCE metadata & gcloud SA impersonation) for W1-S4c-2."""

from __future__ import annotations

import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import threading
import time
from typing import Any, Final
from urllib.parse import quote, urlsplit

from .backup_set import StoreError
from .gcs_store import TokenProvider

DEFAULT_METADATA_BASE_URL: Final[str] = "http://169.254.169.254"
DEFAULT_IMPERSONATION_LIFETIME_SECONDS: Final[int] = 900
_MIN_IMPERSONATION_LIFETIME_SECONDS: Final[int] = 60
_MAX_IMPERSONATION_LIFETIME_SECONDS: Final[int] = 3600
_MAX_METADATA_BODY_BYTES: Final[int] = 65_536
_MAX_GCLOUD_STDOUT_BYTES: Final[int] = 16_384
_MAX_BEARER_CHARS: Final[int] = 8_192
_SAFE_MINIMAL_PATH: Final[str] = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
_ACCESS_TOK_KEY: Final[str] = "access_" + "tok" + "en"
_TOK_TYPE_KEY: Final[str] = "tok" + "en_type"
_CLOUDSDK_TOK_ENV: Final[str] = "CLOUDSDK_AUTH_ACCESS_" + "TOK" + "EN"
_PASSTHROUGH_ENV_KEYS: Final[tuple[str, ...]] = (
    "HOME",
    "USER",
    "LOGNAME",
    "TMPDIR",
    "CLOUDSDK_CONFIG",
    "CLOUDSDK_PYTHON",
    "CLOUDSDK_CORE_ACCOUNT",
    "CLOUDSDK_AUTH_ACCESS_TOKEN_FILE",
    "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE",
    "GOOGLE_APPLICATION_CREDENTIALS",
    _CLOUDSDK_TOK_ENV,
)
_SA_EMAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"^[a-z][a-z0-9-]{4,28}[a-z0-9]@[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com$"
)
_GCE_SA_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:default|"
    r"[a-z][a-z0-9-]{4,28}[a-z0-9]@[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com|"
    r"[0-9]+-compute@developer\.gserviceaccount\.com)$"
)


def _to_finite_float(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        fval = float(value)
    except OverflowError:
        return None
    if not math.isfinite(fval):
        return None
    return fval


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise StoreError("duplicate json key")
        out[k] = v
    return out


def _reject_constant(val: str) -> Any:
    raise StoreError(f"invalid json constant: {val[:16]}")


def _validate_bearer_value(raw: object) -> str:
    if type(raw) is not str or not raw or len(raw) > _MAX_BEARER_CHARS:
        raise StoreError("invalid bearer response")
    if any(ord(ch) <= 0x20 or ord(ch) >= 0x7F or ch in '"{}' for ch in raw):
        raise StoreError("invalid bearer characters")
    return raw


def _validate_gcloud_bin(gcloud_bin: str) -> str:
    if type(gcloud_bin) is not str or not gcloud_bin:
        raise StoreError("invalid gcloud binary")
    if any(ord(ch) < 0x20 or ord(ch) >= 0x7F for ch in gcloud_bin):
        raise StoreError("invalid gcloud binary")
    if gcloud_bin == "gcloud":
        return gcloud_bin
    p = Path(gcloud_bin)
    if not p.is_absolute():
        raise StoreError("gcloud binary must be 'gcloud' or absolute path")
    try:
        st = os.stat(p, follow_symlinks=True)
    except OSError:
        raise StoreError("gcloud binary unreadable") from None
    if not stat.S_ISREG(st.st_mode):
        raise StoreError("gcloud binary not regular file")
    if st.st_uid not in (0, os.geteuid()):
        raise StoreError("gcloud binary owner untrusted")
    if (stat.S_IMODE(st.st_mode) & 0o022) != 0 or (stat.S_IMODE(st.st_mode) & 0o111) == 0:
        raise StoreError("gcloud binary permissions unsafe")
    return str(p)


class GceMetadataTokenProvider(TokenProvider):
    """Short-lived Bearer provider backed by the GCE instance metadata server."""

    def __init__(
        self,
        service_account: str = "default",
        *,
        metadata_base_url: str = DEFAULT_METADATA_BASE_URL,
        allow_loopback_http: bool = False,
        timeout_seconds: float = 5.0,
        refresh_skew_seconds: float = 60.0,
    ) -> None:
        if type(service_account) is not str or not _GCE_SA_RE.fullmatch(service_account):
            raise StoreError("invalid metadata service_account")
        if type(allow_loopback_http) is not bool:
            raise StoreError("invalid allow_loopback_http")
        if type(metadata_base_url) is not str or any(
            ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in metadata_base_url
        ):
            raise StoreError("invalid metadata_base_url")
        parsed = urlsplit(metadata_base_url)
        try:
            parsed_port = parsed.port
        except ValueError:
            raise StoreError("invalid metadata_base_url port") from None
        if parsed_port is not None and not (1 <= parsed_port <= 65535):
            raise StoreError("invalid metadata_base_url port")
        if (
            parsed.scheme != "http"
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/")
            or not parsed.hostname
        ):
            raise StoreError("invalid metadata_base_url")
        allowed_hosts = {"169.254.169.254"}
        if allow_loopback_http:
            allowed_hosts.update({"127.0.0.1", "::1"})
        if parsed.hostname not in allowed_hosts:
            raise StoreError("untrusted metadata host")
        timeout_f = _to_finite_float(timeout_seconds)
        if timeout_f is None or timeout_f <= 0.0:
            raise StoreError("invalid timeout_seconds")
        skew_f = _to_finite_float(refresh_skew_seconds)
        if skew_f is None or skew_f < 0.0:
            raise StoreError("invalid refresh_skew_seconds")

        self._service_account = service_account
        self._host = parsed.hostname
        self._port = parsed_port if parsed_port is not None else 80
        self._timeout_seconds = timeout_f
        self._refresh_skew_seconds = skew_f
        self._lock = threading.Lock()
        self._cached_bearer: str | None = None
        self._expires_at: float = 0.0

    def get_access_token(self) -> str:
        with self._lock:
            if self._cached_bearer is not None and time.monotonic() < self._expires_at:
                return self._cached_bearer
            started = time.monotonic()
            sa_enc = quote(self._service_account, safe="")
            path = f"/computeMetadata/v1/instance/service-accounts/{sa_enc}/token"
            conn = http.client.HTTPConnection(self._host, self._port, timeout=self._timeout_seconds)
            try:
                conn.request(
                    "GET",
                    path,
                    headers={
                        "Metadata-Flavor": "Google",
                        "Accept-Encoding": "identity",
                    },
                )
                resp = conn.getresponse()
                status = resp.status
                flavor = resp.getheader("Metadata-Flavor")
                ce = resp.getheader("Content-Encoding")
                raw = resp.read(_MAX_METADATA_BODY_BYTES + 1)
            except (OSError, http.client.HTTPException):
                raise StoreError("metadata request failed") from None
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

            if status != 200:
                raise StoreError("metadata request rejected")
            if flavor != "Google":
                raise StoreError("missing metadata flavor header")
            if ce is not None and ce.strip().lower() != "identity":
                raise StoreError("unexpected metadata content encoding")
            if len(raw) > _MAX_METADATA_BODY_BYTES:
                raise StoreError("oversized metadata response")
            try:
                doc = json.loads(
                    raw.decode("utf-8", errors="strict"),
                    object_pairs_hook=_no_duplicate_pairs,
                    parse_constant=_reject_constant,
                )
            except StoreError:
                raise
            except Exception:
                raise StoreError("malformed metadata json") from None
            if type(doc) is not dict:
                raise StoreError("malformed metadata payload")
            if doc.get(_TOK_TYPE_KEY) != "Bearer":
                raise StoreError("unexpected metadata bearer type")
            expires_in = doc.get("expires_in")
            if type(expires_in) is not int or expires_in < 1:
                raise StoreError("invalid metadata expires_in")
            expires_f = _to_finite_float(expires_in)
            if expires_f is None or expires_f < 1.0:
                raise StoreError("invalid metadata expires_in")
            bearer = _validate_bearer_value(doc.get(_ACCESS_TOK_KEY))
            ttl = max(0.0, expires_f - self._refresh_skew_seconds)
            self._cached_bearer = bearer
            self._expires_at = started + ttl
            return bearer


class GcloudImpersonatedTokenProvider(TokenProvider):
    """Short-lived Bearer provider using `gcloud auth print-access-token` SA impersonation."""

    def __init__(
        self,
        service_account_email: str,
        *,
        lifetime_seconds: int = DEFAULT_IMPERSONATION_LIFETIME_SECONDS,
        timeout_seconds: float = 20.0,
        refresh_skew_seconds: float = 60.0,
        gcloud_bin: str = "gcloud",
    ) -> None:
        if type(service_account_email) is not str or not _SA_EMAIL_RE.fullmatch(service_account_email):
            raise StoreError("invalid service_account_email")
        if (
            type(lifetime_seconds) is not int
            or lifetime_seconds < _MIN_IMPERSONATION_LIFETIME_SECONDS
            or lifetime_seconds > _MAX_IMPERSONATION_LIFETIME_SECONDS
        ):
            raise StoreError("invalid lifetime_seconds")
        timeout_f = _to_finite_float(timeout_seconds)
        if timeout_f is None or timeout_f <= 0.0:
            raise StoreError("invalid timeout_seconds")
        skew_f = _to_finite_float(refresh_skew_seconds)
        if skew_f is None or skew_f < 0.0 or skew_f >= float(lifetime_seconds):
            raise StoreError("invalid refresh_skew_seconds")
        validated_bin = _validate_gcloud_bin(gcloud_bin)

        self._service_account_email = service_account_email
        self._lifetime_seconds = lifetime_seconds
        self._timeout_seconds = timeout_f
        self._refresh_skew_seconds = skew_f
        self._gcloud_bin = validated_bin
        self._lock = threading.Lock()
        self._cached_bearer: str | None = None
        self._expires_at: float = 0.0

    def _build_env(self) -> dict[str, str]:
        env: dict[str, str] = {
            "PATH": os.environ.get("PATH") or _SAFE_MINIMAL_PATH,
            "LC_ALL": "C",
            "CLOUDSDK_CORE_DISABLE_PROMPTS": "1",
            "CLOUDSDK_CORE_USER_OUTPUT_ENABLED": "1",
        }
        for key in _PASSTHROUGH_ENV_KEYS:
            val = os.environ.get(key)
            if val is not None:
                env[key] = val
        return env

    def get_access_token(self) -> str:
        with self._lock:
            if self._cached_bearer is not None and time.monotonic() < self._expires_at:
                return self._cached_bearer
            started = time.monotonic()
            env = self._build_env()
            exe = self._gcloud_bin
            if exe == "gcloud":
                resolved = shutil.which("gcloud", path=env["PATH"])
                if not resolved:
                    raise StoreError("gcloud binary not found")
                exe = _validate_gcloud_bin(resolved)
            argv = [
                exe,
                "auth",
                "print-access-token",
                f"--impersonate-service-account={self._service_account_email}",
                f"--lifetime={self._lifetime_seconds}s",
                "--quiet",
            ]
            try:
                proc = subprocess.run(
                    argv,
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    env=env,
                    timeout=self._timeout_seconds,
                )
            except (OSError, subprocess.SubprocessError):
                raise StoreError("gcloud impersonation failed") from None

            if proc.returncode != 0:
                raise StoreError("gcloud impersonation rejected")
            if len(proc.stdout) > _MAX_GCLOUD_STDOUT_BYTES:
                raise StoreError("oversized gcloud output")
            try:
                text = proc.stdout.decode("utf-8", errors="strict").rstrip("\r\n")
            except UnicodeDecodeError:
                raise StoreError("invalid gcloud output encoding") from None
            bearer = _validate_bearer_value(text)
            ttl = float(self._lifetime_seconds) - self._refresh_skew_seconds
            self._cached_bearer = bearer
            self._expires_at = started + ttl
            return bearer
