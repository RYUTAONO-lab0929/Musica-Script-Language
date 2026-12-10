"""Ableton Live runtime adapter (ADR-0004, issue #25).

Music IR -> `plan_from_ir` (pure) -> `apply_plan` through a `LiveBackend`. The primary
backend is `BridgeBackend`, the client of the MusicaScript bridge Remote Script in
`integrations/ableton/MusicaScript/`. Tested in CI against fakes; verified against
Live 12.4.16 by the ADR-0004 smoke test (docs/evidence/15-ableton-live.md).

Layering: this package reads Music IR (`musicascript.ir`) and the shared IR readers in
`musicascript.export` (tempo map, pitch grid); it never imports `musicascript.lang`.
"""

from .backend import BridgeBackend, FakeBackend, LiveBackend
from .plan import plan_from_ir
from .runner import ApplyReport, apply_plan
from .types import (
    MANUAL_STEPS,
    AbletonError,
    AuthError,
    BridgeError,
    Capabilities,
    Degradation,
    LivePlan,
    NotTestSetError,
    TestSetMarker,
    UnsupportedError,
)

__all__ = [
    "MANUAL_STEPS",
    "AbletonError",
    "ApplyReport",
    "AuthError",
    "BridgeBackend",
    "BridgeError",
    "Capabilities",
    "Degradation",
    "FakeBackend",
    "LiveBackend",
    "LivePlan",
    "NotTestSetError",
    "TestSetMarker",
    "UnsupportedError",
    "apply_plan",
    "plan_from_ir",
]
