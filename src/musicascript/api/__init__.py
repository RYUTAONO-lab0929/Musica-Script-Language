"""Local HTTP API (FastAPI) for the MusicaScript UI.

The public names are imported lazily (PEP 562). A job worker is started with the `spawn`
method, so it imports this package before it runs `worker.run`; loading FastAPI and the
whole app here would delay the worker's `setsid()` and parent watchdog by seconds, and a
server that dies inside that window would leave an orphan worker behind.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .app import create_app, is_loopback, serve
    from .settings import Settings

__all__ = ["Settings", "create_app", "is_loopback", "serve"]

_LAZY = {
    "Settings": ".settings",
    "create_app": ".app",
    "is_loopback": ".app",
    "serve": ".app",
}


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module, __name__), name)
    globals()[name] = value  # cache: later lookups skip __getattr__
    return value
