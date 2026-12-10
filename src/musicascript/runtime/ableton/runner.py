"""Apply a `LivePlan` through a `LiveBackend` and report what happened.

Write batches: the song settings (tempo, meter) are one batch and each planned track is one
batch. `verify_test_set()` runs before every batch (the user may switch Sets between calls);
if it fails, nothing more is written and the report says why. The bridge re-checks the
guard server-side on every write command as well.

The report lists every operation with its arguments and read-back value, plus the plan's
Degradations and any the backend adds at run time (an `UnsupportedError` becomes a
Degradation, never a silent skip). Render and save always remain manual steps.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .backend import LiveBackend
from .types import (
    MANUAL_STEPS,
    BridgeError,
    Degradation,
    LivePlan,
    NotTestSetError,
    PlannedTrack,
    UnsupportedError,
)


@dataclass
class ApplyReport:
    operations: list[dict[str, Any]] = field(default_factory=list)
    degradations: list[Degradation] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    aborted: str | None = None
    manual_steps: tuple[str, ...] = MANUAL_STEPS

    @property
    def ok(self) -> bool:
        return self.aborted is None and not any(o["status"] == "error" for o in self.operations)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "aborted": self.aborted,
            "operations": self.operations,
            "degradations": [d.to_dict() for d in self.degradations],
            "warnings": self.warnings,
            "manual_steps": list(self.manual_steps),
        }


# Error codes that mean the connection itself is gone: the run cannot continue after them.
CONNECTION_CODES = frozenset({"closed", "unreachable", "timeout", "protocol", "auth", "too_large"})
# A set_param read-back further than this from the sent value is reported.
READBACK_REL_TOL = 1e-4
READBACK_ABS_TOL = 1e-6


class _Abort(Exception):
    pass


class _Runner:
    def __init__(self, backend: LiveBackend, report: ApplyReport) -> None:
        self.backend = backend
        self.report = report

    def batch(self, name: str) -> None:
        try:
            self.backend.verify_test_set()
        except NotTestSetError as e:
            self.report.aborted = f"test Set guard failed before {name}: {e}"
            raise _Abort from None
        except BridgeError as e:  # e.g. the connection broke: keep what was done so far
            self.report.aborted = f"stopped before {name}: {e.code}: {e}"
            raise _Abort from None
        self.report.operations.append({"op": "verify_test_set", "batch": name, "status": "ok"})

    def op(self, op: str, args: dict[str, Any], fn: Any, track: str | None = None) -> Any:
        entry: dict[str, Any] = {"op": op, "args": args}
        self.report.operations.append(entry)
        try:
            result = fn()
        except NotTestSetError as e:
            entry["status"] = "refused"
            self.report.aborted = f"the bridge refused {op}: {e}"
            raise _Abort from None
        except UnsupportedError as e:
            entry["status"] = "unsupported"
            self.report.degradations.append(Degradation(op, f"unsupported at run time: {e}", track))
            return None
        except BridgeError as e:
            entry["status"] = "error"
            entry["error"] = f"{e.code}: {e}"
            if e.code in CONNECTION_CODES:  # nothing more can be sent: stop, keep the report
                self.report.aborted = f"stopped at {op}: {e.code}: {e}"
                raise _Abort from None
            return None
        entry["status"] = "ok"
        entry["readback"] = _plain(result)
        return result

    def track(self, t: PlannedTrack) -> None:
        b = self.backend
        self.batch(f"track {t.name}")
        ref = self.op(
            "create_track",
            {"kind": t.kind, "name": t.name},
            lambda: b.create_track(t.kind, t.name),
            t.ir_track,
        )
        if ref is None:
            return
        if t.device is not None:
            device = t.device
            dev = self.op(
                "insert_device",
                {"track": t.name, "device": t.device.name},
                lambda: b.insert_device(ref, device),
                t.ir_track,
            )
            listed = None
            if dev is not None and t.params:
                listed = self.op(
                    "list_params", {"device": t.device.name}, lambda: b.list_params(dev), t.ir_track
                )
            if listed is not None:
                known = {p.name for p in listed}
                for name, value in t.params:
                    if name not in known:  # never send a name the device did not report
                        self.report.degradations.append(
                            Degradation("param", f"{t.device.name} has no parameter {name!r}")
                        )
                        continue
                    back = self.op(
                        "set_param",
                        {"device": t.device.name, "name": name, "value": value},
                        lambda n=name, v=value: b.set_param(dev, n, v),
                        t.ir_track,
                    )
                    if back is not None and not math.isclose(
                        back, value, rel_tol=READBACK_REL_TOL, abs_tol=READBACK_ABS_TOL
                    ):
                        self.report.degradations.append(
                            Degradation(
                                "param_readback",
                                f"{t.device.name} {name!r}: sent {value:g}, Live reports "
                                f"{back:g} (quantised or clamped)",
                                t.ir_track,
                            )
                        )
        for c in t.clips:
            self.op(
                "create_midi_clip",
                {
                    "track": t.name,
                    "start_beat": c.start_beat,
                    "length_beats": c.length_beats,
                    "notes": len(c.notes),
                },
                lambda c=c: b.create_midi_clip(ref, c.start_beat, c.length_beats, c.notes),
                t.ir_track,
            )
        if t.output_routing is not None:
            target = t.output_routing
            self.op(
                "set_output_routing",
                {"track": t.name, "target": target},
                lambda: b.set_output_routing(ref, target),
                t.ir_track,
            )


def _plain(value: Any) -> Any:
    """A JSON-friendly read-back value."""
    if hasattr(value, "__dataclass_fields__"):
        return {k: _plain(getattr(value, k)) for k in value.__dataclass_fields__ if k != "notes"}
    if isinstance(value, tuple | list):
        return [_plain(v) for v in value]
    return value


def apply_plan(plan: LivePlan, backend: LiveBackend) -> ApplyReport:
    """Apply `plan` through a connected `backend` (connect() must have succeeded)."""
    report = ApplyReport(degradations=list(plan.degradations), warnings=list(plan.warnings))
    run = _Runner(backend, report)
    try:
        if plan.tempo_bpm is not None or plan.signature is not None:
            run.batch("song settings")
            if plan.tempo_bpm is not None:
                bpm = plan.tempo_bpm
                run.op("set_tempo", {"bpm": bpm}, lambda: backend.set_tempo(bpm))
            if plan.signature is not None:
                num, den = plan.signature
                run.op(
                    "set_signature",
                    {"numerator": num, "denominator": den},
                    lambda: backend.set_signature(num, den),
                )
        for t in plan.tracks:
            run.track(t)
    except _Abort:
        pass
    except BridgeError as e:  # defensive: any other bridge failure still returns the report
        report.aborted = f"stopped: {e.code}: {e}"
    return report
