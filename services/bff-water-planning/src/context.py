from dataclasses import dataclass
from typing import Any, Dict, Optional

from strawberry.fastapi import BaseContext

from clients.scheduler_principal_client import SchedulerPrincipalClient
from core import get_logger
from dataloaders import AWDStatusLoader, DemandLoader, PlotLoader, SectionLoader
from db import DatabaseManager
from schemas.planning_depth import EffectivePrincipalProjection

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
    client_type: str = "web"  # web, mobile, api
    user_agent: Optional[str] = None
    request_id: Optional[str] = None
    principal: Optional[EffectivePrincipalProjection] = None
    principal_client: Optional[SchedulerPrincipalClient] = None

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
) -> GraphQLContext:
    """
    Build GraphQL context with DataLoaders and request info.
    Reuses the lifespan-owned DatabaseManager without creating per-request pools.
    """
    dataloaders = (
        DataLoaders(
            section_loader=SectionLoader(db_manager),
            plot_loader=PlotLoader(db_manager),
            demand_loader=DemandLoader(db_manager),
            awd_loader=AWDStatusLoader(db_manager),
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
    )


async def cleanup_context(context: GraphQLContext):
    """Cleanup context resources"""
    if context.dataloaders and context.dataloaders.awd_loader:
        await context.dataloaders.awd_loader.close()

    logger.info("GraphQL context cleaned up", request_id=context.request_id)
