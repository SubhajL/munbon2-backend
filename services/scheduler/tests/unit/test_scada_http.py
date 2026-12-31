"""Unit tests for W2-S2-PORT: strict host-only HTTP base URL and port validation."""

from __future__ import annotations

import traceback
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from src.api.v1 import operator_controls as oc_mod
from src.services.clients.auth_step_up_client import AuthStepUpClient
from src.services.clients.scada_execution_client import ScadaExecutionClient
from src.services.clients.scada_http import (
    require_hostonly_base_url,
    require_hostonly_http_base_url,
)
from src.services.clients.scada_operator_client import ScadaOperatorClient
from src.services.clients.scada_readback_client import ScadaReadbackClient
from src.services.clients.scada_validation_client import ScadaValidationClient

CANARY = "URL_CRED_CANARY_9f3a1c"


def _assert_clean_value_error(exc: BaseException, *, forbidden: str = CANARY) -> None:
    assert exc.__cause__ is None
    assert exc.__context__ is None
    rendered = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    assert forbidden not in str(exc)
    assert forbidden not in rendered


class TestRequireHostonlyHttpBaseUrl:
    @pytest.mark.parametrize(
        ("raw_url", "expected"),
        [
            ("http://scada.local", "http://scada.local"),
            ("https://scada.local:8443/", "https://scada.local:8443"),
            ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
            ("http://[::1]:8080", "http://[::1]:8080"),
            ("http://[::1]:8080/", "http://[::1]:8080"),
            ("http://[fe80::1%25eth0]:8080", "http://[fe80::1%25eth0]:8080"),
            ("https://auth.local:1", "https://auth.local:1"),
            ("https://auth.local:65535", "https://auth.local:65535"),
        ],
    )
    def test_accepts_valid_hostonly_urls(self, raw_url: str, expected: str) -> None:
        assert require_hostonly_http_base_url(raw_url, "SCADA") == expected
        assert require_hostonly_base_url(raw_url) == expected

    @pytest.mark.parametrize(
        "bad_url",
        [
            "",
            "   ",
            "ftp://scada.local",
            "scada.local:8080",
            "http://scada.local:abc",
            "https://auth.local:80a",
            "http://scada.local:99999",
            "http://scada.local:65536",
            "http://scada.local:0",
            "http://scada.local:-1",
            "http://scada.local:",
            "http://[::1]:",
            "http://:8080",
            "http://[::1",
            " http://scada.local",
            "http://scada.local ",
            "http://scada.local\n",
            "http://scada.local\r\n:8080",
            "http://@scada.local",
            "http://scada.local/api",
            "http://scada.local?x=1",
            "http://scada.local#frag",
            "http://scada.local/api/gates",
            "http://scada.local:8080/api",
            "http://scada.local?",
            "http://scada.local:8080?",
            "http://scada.local:8080?/",
            "http://scada.local#",
            "http://scada.local:8080#",
            "http://scada.local:8080#/",
            "http://scada.local;foo",
            "http://scada.local/;param",
            "http://scada.local :8080",
            "http://scada.local\\path",
            "http://scada.local%00:8080",
            "http://scada.local%25:8080",
            "http://scada.local%2f:8080",
            "http://scada.local:8080//",
            "http://scada.local\u0085",
        ],
    )
    def test_rejects_malformed_urls_and_ports_without_echoing_url(
        self, bad_url: str
    ) -> None:
        with pytest.raises(ValueError) as exc_info:
            require_hostonly_http_base_url(bad_url, "SCADA")
        _assert_clean_value_error(exc_info.value)
        if bad_url.strip():
            assert bad_url not in str(exc_info.value)

    def test_rejects_non_string_base_url(self) -> None:
        with pytest.raises(ValueError) as exc_info:
            require_hostonly_http_base_url(None, "SCADA")  # type: ignore[arg-type]
        _assert_clean_value_error(exc_info.value)

    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://" + "usr:" + CANARY + "@scada.local:abc",
            "http://" + "usr:" + CANARY + "@scada.local:99999",
            "http://" + "usr:" + CANARY + "@scada.local",
            "http://scada.local/" + CANARY,
            "http://scada.local?tok=" + CANARY,
            "http://scada.local#" + CANARY,
            "not-a-url-" + CANARY,
            "http://[::1" + CANARY,
            "http://scada.local:" + CANARY,
        ],
    )
    def test_never_leaks_credentials_or_raw_url_on_error(self, bad_url: str) -> None:
        with pytest.raises(ValueError) as exc_info:
            require_hostonly_http_base_url(bad_url, "Auth")
        _assert_clean_value_error(exc_info.value, forbidden=CANARY)
        assert bad_url not in str(exc_info.value)


class TestClientConstructorsAndFastApiBoundaries:
    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://scada.local:abc",
            "http://scada.local:99999",
            "http://scada.local:",
        ],
    )
    @pytest.mark.parametrize(
        "factory",
        [
            lambda url: AuthStepUpClient(url),
            lambda url: ScadaOperatorClient(url),
            lambda url: ScadaExecutionClient(url),
            lambda url: ScadaValidationClient(url, lambda: "unit-tok"),
            lambda url: ScadaReadbackClient(url, lambda: "unit-tok"),
        ],
    )
    def test_all_five_clients_reject_invalid_ports(
        self, factory, bad_url: str
    ) -> None:
        with pytest.raises(ValueError) as exc_info:
            factory(bad_url)
        _assert_clean_value_error(exc_info.value)
        assert bad_url not in str(exc_info.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://auth.local:99999",
            "http://auth.local:abc",
            "http://" + "usr:" + CANARY + "@auth.local:abc",
        ],
    )
    async def test_get_auth_step_up_client_maps_invalid_port_to_detached_503(
        self, monkeypatch: pytest.MonkeyPatch, bad_url: str
    ) -> None:
        monkeypatch.setattr(
            oc_mod,
            "resolve_active_settings",
            lambda conn: SimpleNamespace(auth_service_url=bad_url),
        )
        monkeypatch.setattr(oc_mod, "resolve_runtime", lambda conn: None)
        req = SimpleNamespace(
            headers={},
            app=SimpleNamespace(state=SimpleNamespace()),
        )
        with pytest.raises(HTTPException) as exc_info:
            await anext(oc_mod.get_auth_step_up_client(req))
        assert exc_info.value.status_code == 503
        assert exc_info.value.detail == "Auth step-up configuration is invalid"
        _assert_clean_value_error(exc_info.value)
        assert bad_url not in str(exc_info.value.detail)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://scada.local:abc",
            "http://scada.local:99999",
            "http://" + "usr:" + CANARY + "@scada.local:99999",
        ],
    )
    async def test_get_scada_operator_client_maps_invalid_port_to_detached_503(
        self, monkeypatch: pytest.MonkeyPatch, bad_url: str
    ) -> None:
        monkeypatch.setattr(
            oc_mod,
            "resolve_active_settings",
            lambda conn: SimpleNamespace(scheduler_scada_base_url=bad_url),
        )
        monkeypatch.setattr(oc_mod, "resolve_runtime", lambda conn: None)
        req = SimpleNamespace(
            headers={},
            app=SimpleNamespace(state=SimpleNamespace()),
        )
        with pytest.raises(HTTPException) as exc_info:
            await anext(oc_mod.get_scada_operator_client(req))
        assert exc_info.value.status_code == 503
        assert exc_info.value.detail == "live SCADA configuration is invalid"
        _assert_clean_value_error(exc_info.value)
        assert bad_url not in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_auth_step_up_client_request_target_stays_fixed_path(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.raw_path.decode("ascii"))
            return httpx.Response(200, json={"success": True})

        client = AuthStepUpClient(
            "http://auth.local:8080/",
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        await client.verify_step_up("unit-token", "123456")
        assert seen == ["/api/v1/auth/verify-2fa"]
