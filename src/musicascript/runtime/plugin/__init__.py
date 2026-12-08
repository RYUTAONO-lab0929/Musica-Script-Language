"""Plugin runtime: render Music IR through real VST3/AU instruments and effects, offline.

Core modules never import a plugin host library; hosts are loaded lazily inside a worker
process (see `executor.py` and docs/adr/0005-plugin-host.md).
"""

from .base import (
    ParamInfo,
    PluginError,
    PluginParamError,
    PluginSpec,
    PluginTimeoutError,
    PluginUnavailableError,
)
from .executor import InProcessExecutor, Job, JobResult, SubprocessExecutor
from .renderer import ENGINE_ID, render, uses_plugins

__all__ = [
    "ENGINE_ID",
    "InProcessExecutor",
    "Job",
    "JobResult",
    "ParamInfo",
    "PluginError",
    "PluginParamError",
    "PluginSpec",
    "PluginTimeoutError",
    "PluginUnavailableError",
    "SubprocessExecutor",
    "render",
    "uses_plugins",
]
