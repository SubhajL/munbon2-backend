from datetime import datetime
from typing import Any

from fastapi import Depends, HTTPException, Request, WebSocket, status
from starlette.background import BackgroundTasks
from starlette.requests import HTTPConnection
import strawberry
from strawberry.exceptions import ConnectionRejectionError
from strawberry.fastapi import GraphQLRouter
from strawberry.scalars import JSON
from strawberry.subscriptions.protocols.graphql_transport_ws.handlers import (
    BaseGraphQLTransportWSHandler,
)
from strawberry.subscriptions.protocols.graphql_transport_ws.types import (
    ConnectionInitMessage,
)
from strawberry.subscriptions.protocols.graphql_ws.handlers import (
    BaseGraphQLWSHandler,
)
from strawberry.subscriptions.protocols.graphql_ws.types import (
    ConnectionInitMessage as LegacyConnectionInitMessage,
    StartMessage as LegacyStartMessage,
)
from strawberry.types.unset import UNSET

from api.auth import (
    NoStoreAPIRoute,
    extract_bearer_credential,
    get_scheduler_principal_client,
    load_principal_for_role,
    require_graphql_role,
)
from clients.scheduler_principal_client import SchedulerPrincipalClient
from config import settings
from context import GraphQLContext, build_context, cleanup_context

# Import all query types
from .aggregated_queries import AggregatedQueries
from .awd_mutations import AWDMutations
from .crop_season_mutations import CropSeasonMutations
from .crop_season_queries import CropSeasonQueries
from .graphql_enhanced import Query as EnhancedQuery

# Import mutations
from .graphql_schema import Mutation as BaseMutation

# Import subscriptions
from .subscriptions import Subscription
from .water_demand_queries import WaterDemandQueries


@strawberry.type
class Query(EnhancedQuery, AggregatedQueries):
    """Combined query type with all available queries"""

    water_demands: WaterDemandQueries = strawberry.field(
        resolver=lambda: WaterDemandQueries()
    )
    crop_season: CropSeasonQueries = strawberry.field(
        resolver=lambda: CropSeasonQueries()
    )


@strawberry.type
class Mutation(BaseMutation, AWDMutations):
    """Combined mutation type with all available mutations"""

    crop_season: CropSeasonMutations = strawberry.field(
        resolver=lambda: CropSeasonMutations()
    )

    @strawberry.mutation
    async def trigger_what_if_scenario(
        self,
        info: strawberry.Info[GraphQLContext],
        scenario_name: str,
        parameters: JSON,
    ) -> JSON:
        """Trigger a what-if scenario calculation"""
        require_graphql_role(info, "supervisor")
        import uuid

        job_id = str(uuid.uuid4())

        return {
            "job_id": job_id,
            "status": "started",
            "message": f"What-if scenario '{scenario_name}' started",
            "subscribe_to": f"job:progress:{job_id}",
        }

    @strawberry.mutation
    async def override_demand_calculation(
        self,
        info: strawberry.Info[GraphQLContext],
        section_id: str,
        override_value: float,
        reason: str,
        valid_until: datetime,
    ) -> JSON:
        """Override automatic demand calculation with manual value"""
        principal = require_graphql_role(info, "supervisor")
        return {
            "success": True,
            "section_id": section_id,
            "override_value": override_value,
            "reason": reason,
            "valid_until": valid_until.isoformat(),
            "created_by": principal.subject,
            "created_at": datetime.utcnow().isoformat(),
        }


schema = strawberry.Schema(
    query=Query,
    mutation=Mutation,
    subscription=Subscription,
)


class _AuthenticatedTransportWSHandler(BaseGraphQLTransportWSHandler):
    """Enforce WS_1008_POLICY_VIOLATION close code on rejected GraphQL-Transport-WS auth."""

    async def handle_connection_init(self, message: ConnectionInitMessage) -> None:
        if self.connection_timed_out:
            return
        if self.connection_init_timeout_task:
            self.connection_init_timeout_task.cancel()

        payload = message.get("payload", {})
        if not isinstance(payload, dict):
            await self.websocket.close(
                code=4400, reason="Invalid connection init payload"
            )
            return
        if self.connection_init_received:
            await self.websocket.close(
                code=4429, reason="Too many initialisation requests"
            )
            return

        self.connection_init_received = True
        self.context.connection_params = payload

        try:
            connection_ack_payload = await self.view.on_ws_connect(self.context)
        except ConnectionRejectionError:
            await self.websocket.close(
                code=status.WS_1008_POLICY_VIOLATION, reason="Unauthorized"
            )
            return

        if connection_ack_payload is UNSET or connection_ack_payload is None:
            await self.send_message({"type": "connection_ack"})
        else:
            await self.send_message(
                {"type": "connection_ack", "payload": connection_ack_payload}
            )
        self.connection_acknowledged = True


class _AuthenticatedLegacyWSHandler(BaseGraphQLWSHandler):
    """Enforce WS_1008_POLICY_VIOLATION close code on rejected legacy graphql-ws auth."""

    async def handle_connection_init(
        self, message: LegacyConnectionInitMessage
    ) -> None:
        payload = message.get("payload")
        if payload is not None and not isinstance(payload, dict):
            await self.send_message({"type": "connection_error"})
            await self.websocket.close(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Invalid connection init payload",
            )
            return

        self.context.connection_params = payload

        try:
            connection_ack_payload = await self.view.on_ws_connect(self.context)
        except ConnectionRejectionError:
            await self.websocket.close(
                code=status.WS_1008_POLICY_VIOLATION, reason="Unauthorized"
            )
            return

        if connection_ack_payload is UNSET or connection_ack_payload is None:
            await self.send_message({"type": "connection_ack"})
        else:
            await self.send_message(
                {"type": "connection_ack", "payload": connection_ack_payload}
            )
        self.connection_acknowledged = True

    async def handle_start(self, message: LegacyStartMessage) -> None:
        if not getattr(self, "connection_acknowledged", False):
            await self.websocket.close(
                code=status.WS_1008_POLICY_VIOLATION, reason="Unauthorized"
            )
            return
        await super().handle_start(message)


class AuthenticatedGraphQLRouter(GraphQLRouter):
    graphql_transport_ws_handler_class = _AuthenticatedTransportWSHandler
    graphql_ws_handler_class = _AuthenticatedLegacyWSHandler

    async def on_ws_connect(self, context: GraphQLContext):
        auth_header = None
        params = getattr(context, "connection_params", None)
        if isinstance(params, dict):
            auth_header = params.get("Authorization") or params.get("authorization")
        if not auth_header and context.request is not None:
            auth_header = context.request.headers.get("authorization")

        bearer_credential = extract_bearer_credential(auth_header)
        if bearer_credential is None or context.principal_client is None:
            raise ConnectionRejectionError({"detail": "Not authenticated"})

        try:
            principal = await load_principal_for_role(
                bearer_credential,
                context.principal_client,
                "operator",
            )
        except HTTPException as exc:
            raise ConnectionRejectionError({"detail": exc.detail}) from exc

        context.principal = principal
        return UNSET

    async def run(
        self,
        request: Request | WebSocket,
        context: Any = UNSET,
        root_value: Any = UNSET,
    ):
        if self.is_websocket_request(request):
            try:
                return await super().run(
                    request=request,
                    context=context,
                    root_value=root_value,
                )
            finally:
                if isinstance(context, GraphQLContext):
                    await cleanup_context(context)
        return await super().run(
            request=request,
            context=context,
            root_value=root_value,
        )


def create_graphql_app() -> GraphQLRouter:
    """Create GraphQL router with HTTP & WS auth and proper context injection"""

    async def get_context(
        connection: HTTPConnection,
        principal_client: SchedulerPrincipalClient = Depends(
            get_scheduler_principal_client
        ),
    ) -> GraphQLContext:
        request_info = {
            "headers": dict(connection.headers),
            "method": getattr(connection, "method", "WEBSOCKET"),
            "url": str(connection.url),
        }
        db_manager = getattr(connection.app.state, "db_manager", None)

        if isinstance(connection, Request):
            bearer_credential = extract_bearer_credential(
                connection.headers.get("authorization")
            )
            if bearer_credential is None:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Not authenticated",
                )
            principal = await load_principal_for_role(
                bearer_credential,
                principal_client,
                "operator",
            )
            context = await build_context(
                request_info,
                db_manager=db_manager,
                principal=principal,
                principal_client=principal_client,
            )
            connection.state.graphql_context = context
            return context

        return await build_context(
            request_info,
            db_manager=db_manager,
            principal=None,
            principal_client=principal_client,
        )

    graphql_ide = "graphiql" if settings.environment == "development" else None

    return AuthenticatedGraphQLRouter(
        schema,
        path="/graphql",
        context_getter=get_context,
        graphql_ide=graphql_ide,
        route_class=NoStoreAPIRoute,
    )


def register_graphql_context_cleanup(app):
    """Attach per-request GraphQL context cleanup to the FastAPI app."""

    @app.middleware("http")
    async def cleanup_middleware(request, call_next):
        response = await call_next(request)

        context = getattr(request.state, "graphql_context", None)
        if context is not None:
            tasks = BackgroundTasks()
            if response.background is not None:
                tasks.add_task(response.background)
            tasks.add_task(cleanup_context, context)
            response.background = tasks

        return response


__all__ = ["schema", "create_graphql_app", "register_graphql_context_cleanup"]
