__all__ = ["settings"]


def __getattr__(name: str):
    if name == "settings":
        from .settings import get_legacy_settings

        return get_legacy_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
