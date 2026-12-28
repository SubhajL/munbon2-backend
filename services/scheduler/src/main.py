"""Standalone lazy facade for the Scheduler FastAPI service."""

from __future__ import annotations

import importlib
from pathlib import Path
import sys
from typing import Any, Dict

if __package__ in (None, ""):
    _service_root = str(Path(__file__).resolve().parents[1])
    if _service_root not in sys.path:
        sys.path.insert(0, _service_root)
    _qualified = importlib.import_module("src.main")
    if __name__ != "__main__":
        sys.modules[__name__] = _qualified
    else:
        import uvicorn

        _s = _qualified.settings
        uvicorn.run(
            "src.main:app",
            host="0.0.0.0",
            port=_s.service_port,
            reload=_s.environment == "development",
            log_level=_s.log_level.lower(),
        )
else:
    from .app_factory import create_app
    from .core.config import get_settings
    from .core.database import (
        _get_default_engine,
        _get_default_session_factory,
    )

    _app_cache: Any = None

    def _get_app() -> Any:
        global _app_cache
        if _app_cache is None:
            _app_cache = create_app(
                get_settings(),
                run_startup_ddl=True,
                configure_logging=True,
                isolated_runtime=False,
                engine_override_getter=lambda: globals().get("engine"),
            )
        return _app_cache

    async def health_check() -> Dict[str, Any]:
        """Side-effect-free liveness check helper."""
        s = get_settings()
        return {
            "status": "healthy",
            "service": s.app_name,
            "version": s.app_version,
        }

    def __getattr__(name: str) -> Any:
        if name == "app":
            return _get_app()
        if name == "settings":
            return get_settings()
        if name == "runtime":
            return _get_app().state.runtime
        if name == "lifespan":
            return _get_app().router.lifespan_context
        if name == "engine":
            return _get_default_engine()
        if name == "AsyncSessionLocal":
            return _get_default_session_factory()
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    if __name__ == "__main__":
        import uvicorn

        _s = get_settings()
        uvicorn.run(
            "src.main:app",
            host="0.0.0.0",
            port=_s.service_port,
            reload=_s.environment == "development",
            log_level=_s.log_level.lower(),
        )
