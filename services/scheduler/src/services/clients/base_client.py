from abc import ABC
from typing import Any, Dict, Optional
from urllib.parse import urljoin

import httpx

from ...core.config import Settings, get_settings
from ...core.logger import get_logger

logger = get_logger(__name__)


class BaseServiceClient(ABC):
    """Base class for service clients supporting owned and borrowed httpx.AsyncClient."""

    def __init__(
        self,
        base_url: str,
        service_name: str,
        *,
        client: Optional[httpx.AsyncClient] = None,
        settings: Optional[Settings] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.service_name = service_name
        self._settings = settings
        self.timeout = httpx.Timeout(30.0, connect=5.0)
        self._client: Optional[httpx.AsyncClient] = client
        self._owns_client = client is None

    @property
    def client(self) -> httpx.AsyncClient:
        """Lazy initialization of owned HTTP client (follow_redirects=False)."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
                headers=self._get_default_headers(),
                follow_redirects=False,
            )
            self._owns_client = True
        return self._client

    def _get_default_headers(self) -> Dict[str, str]:
        """Get default headers for requests"""
        active_settings = self._settings or get_settings()
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Service-Name": active_settings.service_name,
        }

    def _resolve_url(self, endpoint: str) -> str:
        if endpoint.startswith(("http://", "https://")):
            return endpoint
        if not self.base_url:
            return endpoint
        return urljoin(self.base_url + "/", endpoint.lstrip("/"))

    async def _make_request(
        self,
        method: str,
        endpoint: str,
        **kwargs,
    ) -> Dict[str, Any]:
        """Make HTTP request joining base_url and merging default headers per call."""
        headers = dict(self._get_default_headers())
        extra_headers = kwargs.pop("headers", None)
        if extra_headers:
            headers.update(extra_headers)
        url = self._resolve_url(endpoint)
        try:
            response = await self.client.request(
                method=method,
                url=url,
                headers=headers,
                follow_redirects=False,
                **kwargs,
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            logger.error(
                "{} request failed with HTTP status {}",
                self.service_name,
                e.response.status_code,
            )
            raise
        except httpx.RequestError as e:
            logger.error("{} request error: {}", self.service_name, type(e).__name__)
            raise
        except Exception as e:
            logger.error(
                "Unexpected error calling {}: {}",
                self.service_name,
                type(e).__name__,
            )
            raise

    async def get(self, endpoint: str, params: Optional[Dict] = None) -> Dict[str, Any]:
        return await self._make_request("GET", endpoint, params=params)

    async def post(self, endpoint: str, data: Optional[Dict] = None) -> Dict[str, Any]:
        return await self._make_request("POST", endpoint, json=data)

    async def put(self, endpoint: str, data: Optional[Dict] = None) -> Dict[str, Any]:
        return await self._make_request("PUT", endpoint, json=data)

    async def delete(self, endpoint: str) -> Dict[str, Any]:
        return await self._make_request("DELETE", endpoint)

    async def close(self):
        """Close owned HTTP client only; never closes borrowed clients."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()


# Backwards-compatible alias
BaseClient = BaseServiceClient
