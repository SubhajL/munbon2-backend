"""Standalone entrypoint delegating to FlowRuntime and create_app.

Keeps module import lazy (no import-time Settings/DatabaseManager/collector side
effects) while preserving standalone compatibility symbols: ``app``, ``settings``,
``db_manager``, ``lifespan``, ``_docs_urls``, ``_load_prediction_engine_descriptor``,
``build_prediction_engine_descriptor``, ``health_check``, and ``readiness_check``.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any, Optional

import structlog

if __package__ in (None, ""):
    _service_root = str(Path(__file__).resolve().parents[1])
    if _service_root not in sys.path:
        sys.path.insert(0, _service_root)
    from src.app_factory import _docs_urls, create_app  # type: ignore[no-redef]
    from src.config.settings import get_settings  # type: ignore[no-redef]
    from src.core.prediction_engine import (  # type: ignore[no-redef]
        build_prediction_engine_descriptor,
        verify_prediction_engine_descriptor,
    )
    from src.core.readiness import check_flow_readiness  # type: ignore[no-redef]
else:
    from .app_factory import _docs_urls, create_app
    from .config.settings import get_settings
    from .core.prediction_engine import (
        build_prediction_engine_descriptor,
        verify_prediction_engine_descriptor,
    )
    from .core.readiness import check_flow_readiness

logger = structlog.get_logger()

_standalone_bundle: Optional[dict[str, Any]] = None
gate_controller = None


def _load_prediction_engine_descriptor(descriptor_path: str, service_root: str):
    """Load the committed engine descriptor and verify against live source bytes.

    Uses call-time lookup of ``build_prediction_engine_descriptor`` so standalone
    tests that monkeypatch ``main.build_prediction_engine_descriptor`` keep working.
    """
    result = verify_prediction_engine_descriptor(
        Path(descriptor_path),
        builder=build_prediction_engine_descriptor,
        root=Path(service_root),
    )
    if result.status != "ok":
        if result.status == "drifted":
            logger.error(
                "Prediction engine descriptor drifted from source; refusing to "
                "serve a stale identity (re-pin the descriptor)",
                path=descriptor_path,
                status=result.status,
            )
        else:
            logger.warning(
                "Prediction engine descriptor unavailable",
                path=descriptor_path,
                status=result.status,
                reason=result.reason,
            )
        return None
    descriptor = result.descriptor
    logger.info(
        "Prediction engine descriptor loaded",
        engine_id=descriptor["engine_id"],
        build_digest=descriptor["build_digest"],
    )
    return descriptor


def _get_standalone_bundle() -> dict[str, Any]:
    global _standalone_bundle
    if _standalone_bundle is None:
        settings = get_settings()
        app = create_app(
            settings,
            bind_module_globals=True,
            configure_logging=True,
            require_prediction_engine_readiness=False,
            descriptor_loader=_load_prediction_engine_descriptor,
        )
        runtime = app.state.runtime
        _standalone_bundle = {
            "settings": settings,
            "app": app,
            "runtime": runtime,
            "db_manager": runtime.db_manager,
            "lifespan": app.router.lifespan_context,
        }
    return _standalone_bundle


async def health_check() -> dict[str, str]:
    """Process liveness ONLY — never claims dependency health."""
    if _standalone_bundle is not None:
        service_name = _standalone_bundle["settings"].service_name
    else:
        service_name = os.environ.get("SERVICE_NAME", "flow-monitoring")
    return {
        "status": "healthy",
        "service": service_name,
        "version": "1.0.0",
    }


async def readiness_check():
    """Fail-closed dependency-truth readiness for standalone Flow Monitoring."""
    from fastapi.responses import JSONResponse

    bundle = _get_standalone_bundle()
    result = await check_flow_readiness(
        bundle["app"], getattr(bundle["app"].state, "db_manager", None)
    )
    body = {
        "status": "ready" if result.ready else "not ready",
        "checks": result.checks,
    }
    if not result.ready:
        return JSONResponse(status_code=503, content=body)
    return body


def __getattr__(name: str) -> Any:
    if name in ("app", "settings", "db_manager", "lifespan", "runtime"):
        return _get_standalone_bundle()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "_docs_urls",
    "_load_prediction_engine_descriptor",
    "build_prediction_engine_descriptor",
    "health_check",
    "readiness_check",
]


if __name__ == "__main__":
    import uvicorn

    _settings = get_settings()
    uvicorn.run(
        "src.main:app",
        host="0.0.0.0",
        port=_settings.port,
        reload=_settings.environment == "development",
        log_level=_settings.log_level.lower(),
    )
