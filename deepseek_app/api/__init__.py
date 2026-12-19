"""FastAPI adapter for the Juben application services."""

from .app import create_app, create_default_app


def __getattr__(name: str):
    if name == "app":
        return create_default_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["app", "create_app", "create_default_app"]
