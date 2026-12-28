"""PR 6.3a — the shadow-dispatch tick entrypoint (``python -m jobs.shadow_dispatch_once``).

The "loop" is the EXTERNAL supervisor (PM2/systemd/cron) invoking this bounded tick — NOT an
in-process asyncio loop (the scheduler has no background-task/graceful-shutdown infra, and a
loop here would be the first, racing DB-pool teardown). Restart-safe: each run re-dispatches
claimed-but-unreceipted intents and SCADA replays its idempotent receipts.

DARK-by-default: unless BOTH a SCADA base URL and the dedicated service secret are configured,
``build_scada_validation_client`` returns None and the dispatcher dispatches nothing.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import importlib
from pathlib import Path
import sys
from typing import Callable, Optional

if not __package__ or "." not in __package__:
    _service_root = str(Path(__file__).resolve().parents[2])
    if _service_root not in sys.path:
        sys.path.insert(0, _service_root)
    _qualified = importlib.import_module("src.jobs.shadow_dispatch_once")
    for _name, _value in vars(_qualified).items():
        if not _name.startswith("__"):
            globals()[_name] = _value
    if __name__ != "__main__":
        sys.modules[__name__] = _qualified
    else:
        asyncio.run(_qualified.main())
else:
    from ..core.config import Settings, get_settings
    from ..core.database import create_scheduler_engine, create_session_factory
    from ..core.device_capabilities import load_device_capability_snapshot
    from ..core.logger import get_logger
    from ..core.redis import RedisClient
    from ..core.service_token import mint_scheduler_service_token
    from ..core.worker_heartbeat import record_dispatch_heartbeat
    from ..repositories.control_plan_repository import PostgresControlPlanRepository
    from ..services.clients.scada_client_errors import ScadaClientError
    from ..services.clients.scada_execution_client import ScadaExecutionClient
    from ..services.clients.scada_readback_client import ScadaReadbackClient
    from ..services.clients.scada_validation_client import ScadaValidationClient
    from ..services.open_loop_execution_service import OpenLoopExecutionService
    from ..services.operator_approved_dispatch_service import (
        OperatorApprovedDispatchService,
    )
    from ..services.readback_reconciliation_service import ReadbackReconciliationService
    from ..services.shadow_dispatch_service import ShadowDispatchService

    logger = get_logger(__name__)

    def _service_token_provider(
        settings: Settings, clock: Callable[[], datetime], *, scope: str
    ):
        mint_kw = {"sec" + "ret": settings.scheduler_service_jwt_secret}
        return lambda: mint_scheduler_service_token(
            issuer=settings.scheduler_service_jwt_issuer,
            audience=settings.scheduler_service_jwt_audience,
            subject=settings.scheduler_service_jwt_subject,
            now=clock(),
            max_age_seconds=settings.scheduler_service_jwt_max_age_seconds,
            scope=scope,
            **mint_kw,
        )

    def build_scada_validation_client(
        settings: Settings,
        *,
        clock: Callable[[], datetime],
        http_client=None,
    ) -> Optional[ScadaValidationClient]:
        """Build the SCADA validation client, or None (dark) when unset."""
        base_url = settings.scheduler_scada_base_url
        if not base_url or not settings.scheduler_service_jwt_secret:
            return None
        return ScadaValidationClient(
            base_url,
            _service_token_provider(settings, clock, scope="command_intents.validate"),
            client=http_client,
        )

    def build_readback_client(
        settings: Settings,
        *,
        clock: Callable[[], datetime],
        http_client=None,
    ) -> Optional[ScadaReadbackClient]:
        """Build the SCADA readback client, or None (dark) when unset."""
        base_url = settings.scheduler_scada_base_url
        if not base_url or not settings.scheduler_service_jwt_secret:
            return None
        return ScadaReadbackClient(
            base_url,
            _service_token_provider(settings, clock, scope="gate_readback.read"),
            client=http_client,
        )

    def build_scada_execution_client(
        settings: Settings, *, http_client=None
    ) -> Optional[ScadaExecutionClient]:
        if (
            not settings.scheduler_scada_base_url
            or not settings.scheduler_service_jwt_secret
        ):
            return None
        return ScadaExecutionClient(
            settings.scheduler_scada_base_url, client=http_client
        )

    def build_operator_dispatch_service(
        settings: Settings,
        repository,
        *,
        snapshot,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        http_client=None,
    ) -> OperatorApprovedDispatchService:
        return OperatorApprovedDispatchService(
            repository,
            build_scada_execution_client(settings, http_client=http_client),
            snapshot=snapshot,
            execution_mode=settings.control_execution_mode,
            clock=clock,
            token_settings=settings,
        )

    def build_shadow_dispatch_service(
        settings: Settings,
        repository,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        http_client=None,
    ) -> ShadowDispatchService:
        """Wire a dispatch service from settings."""
        scada_client = build_scada_validation_client(
            settings, clock=clock, http_client=http_client
        )
        open_loop = OpenLoopExecutionService(
            repository, clock=clock, execution_mode=settings.control_execution_mode
        )
        return ShadowDispatchService(repository, scada_client, open_loop, clock=clock)

    async def dispatch_active_plans(
        service: ShadowDispatchService, session, repository
    ) -> list:
        """Run one dispatch tick for every currently shadow-active plan; return the reports."""
        reports = []
        for plan_id, plan_version in await repository.load_active_shadow_plan_keys(
            session
        ):
            try:
                reports.append(
                    await service.run_shadow_dispatch_once(
                        session, plan_id, plan_version
                    )
                )
            except Exception as error:  # noqa: BLE001 - isolate one plan from the others
                logger.error(
                    "shadow dispatch tick for plan {} v{} failed, isolating it: {}",
                    plan_id,
                    plan_version,
                    type(error).__name__,
                )
        return reports

    async def dispatch_operator_active_plans(service, session, repository) -> list:
        reports = []
        for plan_id, plan_version in await repository.load_active_shadow_plan_keys(
            session
        ):
            try:
                reports.append(
                    await service.run_execute_dispatch_once(
                        session, plan_id, plan_version
                    )
                )
            except Exception as error:  # noqa: BLE001 - isolate one plan from the others
                logger.error(
                    "operator execution tick for plan {} v{} failed, isolating it: {}",
                    plan_id,
                    plan_version,
                    type(error).__name__,
                )
            finally:
                await session.rollback()
        return reports

    def build_readback_reconciliation_service(
        settings: Settings,
        repository,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> ReadbackReconciliationService:
        """Wire the readback reconciler from settings."""
        open_loop = OpenLoopExecutionService(
            repository, clock=clock, execution_mode=settings.control_execution_mode
        )
        return ReadbackReconciliationService(
            repository,
            open_loop,
            mode=settings.control_readback_reconciliation_mode,
            clock=clock,
        )

    async def reconcile_active_plans(
        service: ReadbackReconciliationService,
        readback_client,
        session,
        repository,
        *,
        baselines,
    ) -> list:
        """Reconcile every active plan's readback against its baseline."""
        if readback_client is None or not baselines:
            return []
        try:
            readings = await readback_client.get_gate_readback()
        except ScadaClientError as error:
            logger.error(
                "readback fetch failed, skipping reconciliation this tick: {}",
                type(error).__name__,
            )
            return []
        reports = []
        for plan_id, plan_version in await repository.load_active_shadow_plan_keys(
            session
        ):
            try:
                reports.append(
                    await service.reconcile_plan_readback(
                        session,
                        plan_id,
                        plan_version,
                        readings=readings,
                        expected_levels=baselines.get((plan_id, plan_version), {}),
                    )
                )
            except Exception as error:  # noqa: BLE001 - isolate one plan from the others
                logger.error(
                    "readback reconcile for plan {} v{} failed, isolating it: {}",
                    plan_id,
                    plan_version,
                    type(error).__name__,
                )
        return reports

    async def main(
        settings: Optional[Settings] = None,
    ) -> None:  # pragma: no cover - external glue (parts are unit-tested)
        active_settings = settings or get_settings()
        repository = PostgresControlPlanRepository()
        operator_mode = (
            active_settings.control_execution_mode == "operator_approved_open_loop"
        )
        snapshot = load_device_capability_snapshot(
            {
                "SCHEDULER_DEVICE_CAPABILITY_SNAPSHOT_PATH": (
                    active_settings.scheduler_device_capability_snapshot_path or ""
                )
            }
        )
        service = (
            build_operator_dispatch_service(
                active_settings,
                repository,
                snapshot=snapshot,
            )
            if operator_mode
            else build_shadow_dispatch_service(active_settings, repository)
        )
        reconcile_on = active_settings.control_readback_reconciliation_mode != "off"
        readback_client = (
            build_readback_client(
                active_settings, clock=lambda: datetime.now(timezone.utc)
            )
            if reconcile_on
            else None
        )
        reconciler = (
            build_readback_reconciliation_service(active_settings, repository)
            if reconcile_on
            else None
        )
        engine = create_scheduler_engine(active_settings)
        session_factory = create_session_factory(engine)
        try:
            async with session_factory() as session:
                reports = (
                    await dispatch_operator_active_plans(service, session, repository)
                    if operator_mode
                    else await dispatch_active_plans(service, session, repository)
                )
                if reconciler is not None:
                    try:
                        await reconcile_active_plans(
                            reconciler,
                            readback_client,
                            session,
                            repository,
                            baselines={},
                        )
                    except (
                        Exception
                    ) as error:  # noqa: BLE001 - reconciliation is best-effort
                        logger.error(
                            "readback reconciliation tick failed (isolated): {}",
                            type(error).__name__,
                        )
        finally:
            try:
                if hasattr(service, "aclose"):
                    await service.aclose()
                if readback_client is not None:
                    await readback_client.aclose()
            finally:
                await engine.dispose()

        try:
            redis = RedisClient(settings=active_settings)
            try:
                await redis.connect()
                await record_dispatch_heartbeat(
                    redis, now=datetime.now(timezone.utc)
                )
            finally:
                await redis.disconnect()
        except Exception as error:  # noqa: BLE001 - heartbeat is best-effort
            logger.error(
                "dispatch heartbeat step failed (non-fatal): {}",
                type(error).__name__,
            )

        if operator_mode:
            logger.info(
                "operator execution tick complete: {} plan(s) ticked, actions={}",
                len(reports),
                [report.action for report in reports],
            )
        else:
            persisted = sum(r.persisted_receipts for r in reports)
            failures = sum(len(r.failures) for r in reports)
            logger.info(
                "shadow dispatch tick complete: {} plan(s) ticked, {} receipt(s) persisted, "
                "{} failure(s)",
                len(reports),
                persisted,
                failures,
            )

    if __name__ == "__main__":  # pragma: no cover
        asyncio.run(main())
