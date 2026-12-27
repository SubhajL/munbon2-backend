from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

import httpx
from strawberry.fastapi import BaseContext

from .clients.scheduler_principal_client import SchedulerPrincipalClient
from .core import get_logger
from .dataloaders import AWDStatusLoader, DemandLoader, PlotLoader, SectionLoader
from .db import DatabaseManager
from .schemas.planning_depth import EffectivePrincipalProjection

logger = get_logger(__name__)


@dataclass
class DataLoaders:
    """Container for all DataLoader instances"""

    section_loader: SectionLoader
    plot_loader: PlotLoader
    demand_loader: DemandLoader
    awd_loader: AWDStatusLoader


@dataclass
class GraphQLContext(BaseContext):
    """Context object passed to all GraphQL resolvers"""

    db: Optional[DatabaseManager]
    dataloaders: Optional[DataLoaders]
    client_type: str = "web"
    user_agent: Optional[str] = None
    request_id: Optional[str] = None
    principal: Optional[EffectivePrincipalProjection] = None
    principal_client: Optional[SchedulerPrincipalClient] = None
    runtime: Optional[Any] = None
    settings: Optional[Any] = None
    redis_client: Optional[Any] = None

    def __post_init__(self) -> None:
        super().__init__()

    @property
    def user_id(self) -> Optional[str]:
        return self.principal.subject if self.principal is not None else None


async def build_context(
    request: Optional[Dict[str, Any]] = None,
    db_manager: Optional[DatabaseManager] = None,
    principal: Optional[EffectivePrincipalProjection] = None,
    principal_client: Optional[SchedulerPrincipalClient] = None,
    *,
    runtime: Optional[Any] = None,
    settings: Optional[Any] = None,
    awd_http_client: Optional[httpx.AsyncClient] = None,
    settings_getter: Optional[Callable[[], Any]] = None,
    redis_client: Optional[Any] = None,
) -> GraphQLContext:
    """Build GraphQL context with DataLoaders and request info."""
    active_settings = settings
    if active_settings is None and runtime is not None:
        active_settings = runtime.active_settings()
    active_awd_client = awd_http_client
    if active_awd_client is None and runtime is not None:
        active_awd_client = runtime.http_clients.awd
    active_getter = settings_getter
    if active_getter is None and runtime is not None:
        active_getter = runtime.active_settings

    dataloaders = (
        DataLoaders(
            section_loader=SectionLoader(db_manager),
            plot_loader=PlotLoader(db_manager),
            demand_loader=DemandLoader(db_manager),
            awd_loader=AWDStatusLoader(
                db_manager,
                http_client=active_awd_client,
                settings_getter=active_getter,
            ),
        )
        if db_manager is not None
        else None
    )

    client_type = "web"
    user_agent = None
    request_id = None

    if request:
        headers = request.get("headers", {})
        user_agent = headers.get("user-agent", "")
        request_id = headers.get("x-request-id")

        if "mobile" in user_agent.lower():
            client_type = "mobile"
        elif "api" in user_agent.lower() or "curl" in user_agent.lower():
            client_type = "api"

    logger.info(
        "Building GraphQL context",
        client_type=client_type,
        request_id=request_id,
    )

    return GraphQLContext(
        db=db_manager,
        dataloaders=dataloaders,
        client_type=client_type,
        user_agent=user_agent,
        request_id=request_id,
        principal=principal,
        principal_client=principal_client,
        runtime=runtime,
        settings=active_settings,
        redis_client=redis_client,
    )


async def cleanup_context(context: GraphQLContext) -> None:
    """Cleanup context resources"""
    if context.dataloaders and context.dataloaders.awd_loader:
        await context.dataloaders.awd_loader.close()
    logger.info("GraphQL context cleaned up", request_id=context.request_id)
