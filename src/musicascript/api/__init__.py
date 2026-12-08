"""Local HTTP API (FastAPI) for the MusicaScript UI."""

from .app import create_app, is_loopback, serve
from .settings import Settings

__all__ = ["Settings", "create_app", "is_loopback", "serve"]
