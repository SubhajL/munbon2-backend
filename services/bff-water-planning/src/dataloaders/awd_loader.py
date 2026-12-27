from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

import httpx

from ..config import get_settings
from .base_loader import BaseDataLoader


class AWDStatusLoader(BaseDataLoader):
    """DataLoader for batch loading AWD status (lazy, borrowed HTTP client safe)."""

    def __init__(
        self,
        db_manager: Any,
        *,
        http_client: Optional[httpx.AsyncClient] = None,
        settings_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(db_manager)
        self._http_client = http_client
        self._owns_client = http_client is None
        self._settings_getter = settings_getter if callable(settings_getter) else get_settings
        self.client: Optional[httpx.AsyncClient] = http_client
        self.timeout = httpx.Timeout(30.0, connect=5.0)

    def _base_url(self) -> str:
        return str(self._settings_getter().awd_control_url).rstrip("/")

    def _get_client(self) -> httpx.AsyncClient:
        if self.client is None:
            self.client = httpx.AsyncClient(
                base_url=self._base_url(),
                timeout=self.timeout,
            )
            self._owns_client = True
        return self.client

    async def batch_load_fn(self, plot_ids: List[str]) -> List[Optional[Dict]]:
        if not plot_ids:
            return []
        self.logger.info("Batch loading AWD status", plot_count=len(plot_ids))
        try:
            url = f"{self._base_url()}/api/v1/awd/batch-status"
            response = await self._get_client().post(
                url, json={"plot_ids": plot_ids}, timeout=self.timeout
            )
            response.raise_for_status()
            awd_statuses = response.json().get("statuses", [])
            status_map = {
                status["plot_id"]: {
                    "plot_id": status["plot_id"],
                    "is_active": status.get("is_active", False),
                    "current_phase": status.get("current_phase", "unknown"),
                    "moisture_level": status.get("moisture_level"),
                    "last_irrigation": status.get("last_irrigation"),
                    "next_check": status.get("next_check"),
                    "recommendation": status.get("recommendation", ""),
                    "expected_savings": status.get("expected_savings", 0),
                }
                for status in awd_statuses
            }
            return [status_map.get(plot_id) for plot_id in plot_ids]
        except Exception as e:
            self.logger.error(
                "Failed to load AWD statuses", error_type=type(e).__name__
            )
            return [None] * len(plot_ids)

    async def close(self) -> None:
        if not self._owns_client or self.client is None:
            return
        client = self.client
        self.client = None
        await client.aclose()
