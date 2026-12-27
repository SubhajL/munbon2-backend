"""Demand event publisher for Redis coordination (injectable, sanitized logs)."""

from __future__ import annotations

from datetime import datetime
import json
import logging
from typing import Any, Dict, List, Optional

from ..config.redis import RedisConfig, get_redis_config

logger = logging.getLogger(__name__)


class DemandEventPublisher:
    """Publishes water demand calculation events to Redis."""

    def __init__(self, *, redis_config_obj: Optional[RedisConfig] = None) -> None:
        self._redis_config = redis_config_obj
        self.enabled = True
        self.channel_prefix = "water:demands:"

    def _active_redis_config(self) -> RedisConfig:
        if self._redis_config is not None:
            return self._redis_config
        return get_redis_config()

    async def publish_zone_demand_ready(
        self,
        zone_id: str,
        week_start: str,
        demand_summary: Dict[str, Any],
    ) -> bool:
        rc = self._active_redis_config()
        if not self.enabled or not rc.is_connected:
            return False
        try:
            event_data = {
                "event_type": "zone_demand_ready",
                "zone_id": zone_id,
                "week_start": week_start,
                "total_demand_m3": demand_summary.get("total_demand_m3", 0),
                "section_count": demand_summary.get("section_count", 0),
                "timestamp": datetime.utcnow().isoformat(),
                "source": "water_planning_bff",
            }
            channel = f"{self.channel_prefix}updated"
            message = json.dumps(event_data)
            if rc.publisher:
                await rc.publisher.publish(channel, message)
                logger.info(
                    "Published zone demand event",
                    extra={"zone_id": zone_id, "week_start": week_start},
                )
                return True
        except Exception as exc:
            logger.error(
                "Failed to publish zone demand event",
                extra={"error_type": type(exc).__name__},
            )
        return False

    async def publish_section_demand_ready(
        self,
        section_id: str,
        week_start: str,
        demand_m3: float,
    ) -> bool:
        rc = self._active_redis_config()
        if not self.enabled or not rc.is_connected:
            return False
        try:
            zone_id = section_id[:5] if len(section_id) >= 5 else section_id
            event_data = {
                "event_type": "section_demand_ready",
                "section_id": section_id,
                "zone_id": zone_id,
                "week_start": week_start,
                "demand_m3": demand_m3,
                "timestamp": datetime.utcnow().isoformat(),
                "source": "water_planning_bff",
            }
            channel = f"{self.channel_prefix}updated"
            message = json.dumps(event_data)
            if rc.publisher:
                await rc.publisher.publish(channel, message)
                logger.debug(
                    "Published section demand event",
                    extra={"section_id": section_id},
                )
                return True
        except Exception as exc:
            logger.error(
                "Failed to publish section demand event",
                extra={"error_type": type(exc).__name__},
            )
        return False

    async def publish_batch_demands_ready(
        self,
        week_start: str,
        zone_list: List[Dict[str, Any]],
    ) -> bool:
        rc = self._active_redis_config()
        if not self.enabled or not rc.is_connected:
            return False
        try:
            event_data = {
                "event_type": "batch_demands_ready",
                "week_start": week_start,
                "zone_count": len(zone_list),
                "zones": [
                    {
                        "zone_id": zone["zone_id"],
                        "total_demand_m3": zone.get("total_demand_m3", 0),
                        "section_count": zone.get("section_count", 0),
                    }
                    for zone in zone_list
                ],
                "timestamp": datetime.utcnow().isoformat(),
                "source": "water_planning_bff",
            }
            channel = f"{self.channel_prefix}batch"
            message = json.dumps(event_data)
            if rc.publisher:
                await rc.publisher.publish(channel, message)
                logger.info(
                    "Published batch demands event",
                    extra={"zone_count": len(zone_list), "week_start": week_start},
                )
                return True
        except Exception as exc:
            logger.error(
                "Failed to publish batch demands event",
                extra={"error_type": type(exc).__name__},
            )
        return False

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        logger.info(
            "Demand event publishing toggled",
            extra={"enabled": enabled},
        )


_publisher_singleton: Optional[DemandEventPublisher] = None


def get_demand_event_publisher() -> DemandEventPublisher:
    global _publisher_singleton
    if _publisher_singleton is None:
        _publisher_singleton = DemandEventPublisher()
    return _publisher_singleton


def __getattr__(name: str) -> Any:
    if name == "demand_event_publisher":
        return get_demand_event_publisher()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["DemandEventPublisher", "get_demand_event_publisher"]
