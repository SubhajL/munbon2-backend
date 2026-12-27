from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import json
from typing import Any, AsyncGenerator, Optional, Sequence

import redis.asyncio as redis
import strawberry
from strawberry.scalars import JSON

from ..config import get_settings
from ..context import GraphQLContext
from ..core import get_logger
from .auth import require_graphql_role

logger = get_logger(__name__)


@asynccontextmanager
async def _pubsub_session(
    *,
    channels: Sequence[str],
    redis_url: str,
    redis_client: Optional[Any] = None,
):
    """Ownership-aware Redis + PubSub lifecycle closing handles independently."""
    owns_client = redis_client is None
    client = redis_client
    pubsub = None
    try:
        if client is None:
            client = await redis.from_url(redis_url)
        pubsub = client.pubsub()
        await pubsub.subscribe(*channels)
        yield pubsub
    finally:
        if pubsub is not None:
            try:
                await pubsub.unsubscribe(*channels)
            except Exception:
                pass
            try:
                await pubsub.close()
            except Exception:
                pass
        if owns_client and client is not None:
            try:
                await client.close()
            except Exception:
                pass


def _resolve_context_redis(info: strawberry.Info[GraphQLContext]) -> tuple[str, Optional[Any]]:
    ctx = info.context
    ctx_settings = getattr(ctx, "settings", None)
    redis_url = (
        ctx_settings.redis_url
        if ctx_settings is not None and getattr(ctx_settings, "redis_url", None)
        else get_settings().redis_url
    )
    borrowed = getattr(ctx, "redis_client", None)
    return str(redis_url), borrowed


@strawberry.type
class DemandUpdate:
    section_id: str
    level_type: str
    method: str
    gross_demand_m3: float
    net_demand_m3: float
    calculation_time: datetime
    trigger: str


@strawberry.type
class AWDRecommendation:
    zone_id: str
    plot_id: Optional[str]
    recommended_state: str
    moisture_level: Optional[float]
    reason: str
    expected_impact_m3: float
    timestamp: datetime


@strawberry.type
class CalculationProgress:
    job_id: str
    job_type: str
    percentage: float
    current_step: str
    estimated_completion: Optional[datetime]
    message: str


@strawberry.type
class SystemAlert:
    alert_id: str
    severity: str
    category: str
    title: str
    message: str
    affected_zones: list[str]
    timestamp: datetime


@strawberry.type
class Subscription:
    """GraphQL subscriptions for real-time updates"""

    @strawberry.subscription
    async def demand_updates(
        self,
        info: strawberry.Info[GraphQLContext],
        section_id: Optional[str] = None,
        zone_id: Optional[str] = None,
    ) -> AsyncGenerator[DemandUpdate, None]:
        require_graphql_role(info, "operator")
        redis_url, borrowed = _resolve_context_redis(info)
        channels: list[str] = []
        if section_id:
            channels.append(f"demand:section:{section_id}")
        if zone_id:
            channels.append(f"demand:zone:{zone_id}")
        if not channels:
            channels.append("demand:all")

        async with _pubsub_session(
            channels=channels, redis_url=redis_url, redis_client=borrowed
        ) as pubsub:
            logger.info(
                "Subscription started",
                type="demand_updates",
                channels=channels,
                client_type=info.context.client_type,
            )
            async for message in pubsub.listen():
                if message["type"] == "message":
                    try:
                        data = json.loads(message["data"])
                        yield DemandUpdate(
                            section_id=data["section_id"],
                            level_type=data["level_type"],
                            method=data["method"],
                            gross_demand_m3=data["gross_demand_m3"],
                            net_demand_m3=data["net_demand_m3"],
                            calculation_time=datetime.fromisoformat(data["calculation_time"]),
                            trigger=data.get("trigger", "unknown"),
                        )
                    except Exception as e:
                        logger.error(
                            "Failed to parse demand update",
                            error_type=type(e).__name__,
                        )

    @strawberry.subscription
    async def awd_recommendations(
        self,
        info: strawberry.Info[GraphQLContext],
        zone_id: str,
    ) -> AsyncGenerator[AWDRecommendation, None]:
        require_graphql_role(info, "operator")
        redis_url, borrowed = _resolve_context_redis(info)
        channel = f"awd:zone:{zone_id}"
        async with _pubsub_session(
            channels=(channel,), redis_url=redis_url, redis_client=borrowed
        ) as pubsub:
            logger.info(
                "Subscription started",
                type="awd_recommendations",
                zone_id=zone_id,
                client_type=info.context.client_type,
            )
            async for message in pubsub.listen():
                if message["type"] == "message":
                    try:
                        data = json.loads(message["data"])
                        yield AWDRecommendation(
                            zone_id=zone_id,
                            plot_id=data.get("plot_id"),
                            recommended_state=data["recommended_state"],
                            moisture_level=data.get("moisture_level"),
                            reason=data["reason"],
                            expected_impact_m3=data.get("expected_impact_m3", 0),
                            timestamp=datetime.fromisoformat(data["timestamp"]),
                        )
                    except Exception as e:
                        logger.error(
                            "Failed to parse AWD recommendation",
                            error_type=type(e).__name__,
                        )

    @strawberry.subscription
    async def calculation_progress(
        self,
        info: strawberry.Info[GraphQLContext],
        job_id: str,
    ) -> AsyncGenerator[CalculationProgress, None]:
        require_graphql_role(info, "operator")
        redis_url, borrowed = _resolve_context_redis(info)
        channel = f"job:progress:{job_id}"
        async with _pubsub_session(
            channels=(channel,), redis_url=redis_url, redis_client=borrowed
        ) as pubsub:
            logger.info(
                "Subscription started",
                type="calculation_progress",
                job_id=job_id,
                client_type=info.context.client_type,
            )
            yield CalculationProgress(
                job_id=job_id,
                job_type="initializing",
                percentage=0.0,
                current_step="Starting calculation",
                estimated_completion=None,
                message="Job initialized",
            )
            async for message in pubsub.listen():
                if message["type"] == "message":
                    try:
                        data = json.loads(message["data"])
                        if data.get("status") == "complete":
                            yield CalculationProgress(
                                job_id=job_id,
                                job_type=data["job_type"],
                                percentage=100.0,
                                current_step="Complete",
                                estimated_completion=datetime.now(),
                                message=data.get("message", "Job completed successfully"),
                            )
                            break
                        yield CalculationProgress(
                            job_id=job_id,
                            job_type=data["job_type"],
                            percentage=data["percentage"],
                            current_step=data["current_step"],
                            estimated_completion=datetime.fromisoformat(data["eta"])
                            if data.get("eta")
                            else None,
                            message=data.get("message", ""),
                        )
                    except Exception as e:
                        logger.error(
                            "Failed to parse progress update",
                            error_type=type(e).__name__,
                        )

    @strawberry.subscription
    async def system_alerts(
        self,
        info: strawberry.Info[GraphQLContext],
        severity_filter: Optional[str] = None,
        category_filter: Optional[str] = None,
    ) -> AsyncGenerator[SystemAlert, None]:
        require_graphql_role(info, "operator")
        redis_url, borrowed = _resolve_context_redis(info)
        async with _pubsub_session(
            channels=("alerts:system",), redis_url=redis_url, redis_client=borrowed
        ) as pubsub:
            logger.info(
                "Subscription started",
                type="system_alerts",
                severity_filter=severity_filter,
                category_filter=category_filter,
                client_type=info.context.client_type,
            )
            async for message in pubsub.listen():
                if message["type"] == "message":
                    try:
                        data = json.loads(message["data"])
                        if severity_filter and data["severity"] != severity_filter:
                            continue
                        if category_filter and data["category"] != category_filter:
                            continue
                        yield SystemAlert(
                            alert_id=data["alert_id"],
                            severity=data["severity"],
                            category=data["category"],
                            title=data["title"],
                            message=data["message"],
                            affected_zones=data.get("affected_zones", []),
                            timestamp=datetime.fromisoformat(data["timestamp"]),
                        )
                    except Exception as e:
                        logger.error(
                            "Failed to parse system alert",
                            error_type=type(e).__name__,
                        )

    @strawberry.subscription
    async def water_flow_updates(
        self,
        info: strawberry.Info[GraphQLContext],
        gate_id: str,
    ) -> AsyncGenerator[JSON, None]:
        require_graphql_role(info, "operator")
        redis_url, borrowed = _resolve_context_redis(info)
        channel = f"flow:gate:{gate_id}"
        async with _pubsub_session(
            channels=(channel,), redis_url=redis_url, redis_client=borrowed
        ) as pubsub:
            async for message in pubsub.listen():
                if message["type"] == "message":
                    try:
                        data = json.loads(message["data"])
                        yield {
                            "gate_id": gate_id,
                            "flow_rate_m3s": data["flow_rate"],
                            "total_volume_m3": data["total_volume"],
                            "timestamp": datetime.fromisoformat(data["timestamp"]),
                        }
                    except Exception as e:
                        logger.error(
                            "Failed to parse flow update",
                            error_type=type(e).__name__,
                        )


async def publish_demand_update(
    section_id: str,
    level_type: str,
    method: str,
    gross_demand_m3: float,
    net_demand_m3: float,
    trigger: str = "scheduled",
    *,
    redis_url: Optional[str] = None,
    redis_client: Optional[Any] = None,
) -> None:
    """Publish demand update to Redis with guaranteed owned-client cleanup."""
    owns_client = redis_client is None
    client = redis_client
    try:
        if client is None:
            resolved_url = redis_url if redis_url is not None else get_settings().redis_url
            client = await redis.from_url(resolved_url)
        data = {
            "section_id": section_id,
            "level_type": level_type,
            "method": method,
            "gross_demand_m3": gross_demand_m3,
            "net_demand_m3": net_demand_m3,
            "calculation_time": datetime.utcnow().isoformat(),
            "trigger": trigger,
        }
        channels = [
            f"demand:{level_type}:{section_id}",
            "demand:all",
        ]
        for channel in channels:
            await client.publish(channel, json.dumps(data))
    finally:
        if owns_client and client is not None:
            try:
                await client.close()
            except Exception:
                pass
