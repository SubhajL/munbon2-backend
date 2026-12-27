from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Optional

from fastapi import Depends, HTTPException, Request, WebSocket, status
from graphql import GraphQLError
from starlette.requests import HTTPConnection
import strawberry
from strawberry.exceptions import ConnectionRejectionError
from strawberry.extensions import MaskErrors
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
from strawberry.types import ExecutionResult
from strawberry.types.unset import UNSET
from water_planning_core.api.auth import (
    GraphQLAuthorizationError,
    _TRUSTED_GRAPHQL_AUTH_MESSAGES,
)

from ..clients.scheduler_principal_client import SchedulerPrincipalClient
from ..config import get_settings
from ..context import GraphQLContext, build_context, cleanup_context
from ..core import get_logger
from .aggregated_queries import AggregatedQueries
from .auth import (
    NoStoreAPIRoute,
    extract_bearer_credential,
    get_scheduler_principal_client,
    load_principal_for_role,
    require_graphql_role,
)
from .awd_mutations import AWDMutations
from .crop_season_mutations import CropSeasonMutations
from .crop_season_queries import CropSeasonQueries
from .graphql_enhanced import Query as EnhancedQuery
from .graphql_schema import Mutation as BaseMutation
from .subscriptions import Subscription
from .water_demand_queries import WaterDemandQueries

_gql_logger = get_logger(__name__)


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


def _should_mask_error(error: Any) -> bool:
    orig = getattr(error, "original_error", None)
    if orig is None:
        return False
    if (
        type(orig) is GraphQLAuthorizationError
        and str(orig) in _TRUSTED_GRAPHQL_AUTH_MESSAGES
        and not getattr(orig, "extensions", None)
        and not getattr(error, "extensions", None)
    ):
        return False
    return True


class _RequestMaskErrors(MaskErrors):
    """Class-based MaskErrors so every execution gets a fresh instance."""

    def __init__(self, execution_context: Any = None) -> None:
        super().__init__(should_mask_error=_should_mask_error)
        self.execution_context = execution_context


def _mask_graphql_error(error: Any) -> GraphQLError:
    if not _should_mask_error(error):
        return error
    orig = getattr(error, "original_error", None)
    if orig is not None:
        _gql_logger.error("GraphQL execution error", error_type=type(orig).__name__)
    return GraphQLError(
        "Unexpected error.",
        nodes=getattr(error, "nodes", None),
        source=getattr(error, "source", None),
        positions=getattr(error, "positions", None),
        path=getattr(error, "path", None),
    )


def _sanitize_execution_result(result: Any) -> Any:
    errors = getattr(result, "errors", None)
    if errors:
        masked = [_mask_graphql_error(err) for err in errors]
        result.errors = masked
    initial = getattr(result, "initial_result", None)
    if initial is not None and getattr(initial, "errors", None):
        initial.errors = [_mask_graphql_error(err) for err in initial.errors]
    return result


class _SanitizedSchema(strawberry.Schema):
    """Masks errors on HTTP, subscription, and streamed frames before serialization."""

    def process_errors(self, errors: Any, execution_context: Any = None) -> None:
        del execution_context
        for err in errors:
            orig = getattr(err, "original_error", None)
            if orig is not None:
                _gql_logger.error(
                    "GraphQL execution error", error_type=type(orig).__name__
                )

    async def execute(self, *args: Any, **kwargs: Any) -> ExecutionResult:
        result = await super().execute(*args, **kwargs)
        return _sanitize_execution_result(result)

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        result = await super().stream(*args, **kwargs)
        if not hasattr(result, "__aiter__"):
            return _sanitize_execution_result(result)

        async def _masked_stream():
            try:
                async for item in result:
                    yield _sanitize_execution_result(item)
            except Exception as exc:
                _gql_logger.error(
                    "GraphQL stream error", error_type=type(exc).__name__
                )
                yield ExecutionResult(
                    data=None,
                    errors=[GraphQLError("Unexpected error.")],
                )

        return _masked_stream()


def build_graphql_schema() -> strawberry.Schema:
    """Create a fresh Strawberry schema with per-request MaskErrors & sanitized logging."""
    return _SanitizedSchema(
        query=Query,
        mutation=Mutation,
        subscription=Subscription,
        extensions=[_RequestMaskErrors],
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
    """Enforce WS_1008_POLICY_VIOLATION and repeated-init guard on legacy graphql-ws."""

    async def handle_connection_init(
        self, message: LegacyConnectionInitMessage
    ) -> None:
        if getattr(self, "_connection_init_received", False):
            await self.websocket.close(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Too many initialisation requests",
            )
            return
        self._connection_init_received = True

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
        except Exception as exc:
            _gql_logger.error(
                "WebSocket authentication error", error_type=type(exc).__name__
            )
            raise ConnectionRejectionError({"detail": "Not authenticated"}) from exc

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


def create_graphql_app(
    *,
    graphql_schema: Optional[strawberry.Schema] = None,
    settings_getter: Optional[Callable[[], Any]] = None,
) -> GraphQLRouter:
    """Create GraphQL router with HTTP & WS auth, masking, and app-scoped context."""
    active_schema = graphql_schema if graphql_schema is not None else build_graphql_schema()
    active_getter = settings_getter if callable(settings_getter) else get_settings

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
        runtime = getattr(connection.app.state, "runtime", None)
        state_getter = getattr(connection.app.state, "settings_getter", None)
        req_settings = state_getter() if callable(state_getter) else active_getter()
        borrowed_redis = getattr(runtime, "_borrowed_redis_client", None)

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
                runtime=runtime,
                settings=req_settings,
                redis_client=borrowed_redis,
            )
            connection.state.graphql_context = context
            return context

        return await build_context(
            request_info,
            db_manager=db_manager,
            principal=None,
            principal_client=principal_client,
            runtime=runtime,
            settings=req_settings,
            redis_client=borrowed_redis,
        )

    is_dev = active_getter().environment == "development"
    graphql_ide = "graphiql" if is_dev else None

    return AuthenticatedGraphQLRouter(
        active_schema,
        path="/graphql",
        context_getter=get_context,
        graphql_ide=graphql_ide,
        route_class=NoStoreAPIRoute,
    )


def register_graphql_context_cleanup(app) -> None:
    """Attach guaranteed pure-ASGI GraphQL context cleanup (runs post-response)."""

    class _GraphQLContextCleanupMiddleware:
        def __init__(self, app):
            self._asgi_app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                await self._asgi_app(scope, receive, send)
                return
            state = scope.setdefault("state", {})
            try:
                await self._asgi_app(scope, receive, send)
            finally:
                context = state.get("graphql_context")
                if context is not None:
                    state["graphql_context"] = None
                    await cleanup_context(context)

    app.add_middleware(_GraphQLContextCleanupMiddleware)


_cached_default_schema: Optional[strawberry.Schema] = None


def __getattr__(name: str) -> Any:
    global _cached_default_schema
    if name == "schema":
        if _cached_default_schema is None:
            _cached_default_schema = build_graphql_schema()
        return _cached_default_schema
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "build_graphql_schema",
    "create_graphql_app",
    "register_graphql_context_cleanup",
]
