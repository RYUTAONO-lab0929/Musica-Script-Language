"""Deterministic, NON-AI provider for tests and offline dry runs of the multi-role agent.

It answers each role (identified from the `ROLE:` line of the system prompt) from a queue of
scripted replies, falling back to fixed canned replies. It understands nothing; results are
labelled `is_ai = False` and must never be reported as AI composition.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .roles import role_of

CANNED_PROGRAM = """piece "Scripted sketch" {
  meta { seed: 3, generator: "scripted-fake" }
  tempo 90
  tuning edo(12, a4: 440hz)
  length 6s
  let motif = seq [D4:1b, F4:1b, A4:1b, G4:2b]
  instrument bell = synth.additive(partials: [1, 0.4, 0.2], decay: 2s, release: 500ms)
  bus room = fx.reverb(size: 0.6, mix: 0.25)
  part a on bell -> room {
    at 0b: motif vel 0.7
    at 5b: transpose(motif, 5st) vel 0.6
  }
}
"""


def _json(obj: object) -> str:
    return "```json\n" + json.dumps(obj) + "\n```"


def canned(role: str) -> str:
    if role == "historian":
        return _json({"context": "scripted", "claims_used": [], "cautions": ["scripted reply"]})
    if role == "theorist":
        return _json({"ruleset": "generic.ranges", "tempo_bpm": 90, "constraints": []})
    if role == "orchestrator":
        return _json({"parts": [{"name": "a", "function": "melody"}], "asset_ids": []})
    if role == "sound_designer":
        return _json({"instruments": [{"name": "bell", "kind": "synth.additive", "params": {}}]})
    if role == "performance_designer":
        return _json({"dynamics": ["vel 0.6-0.7"], "articulation": [], "spatial": []})
    if role in ("composer", "arranger"):
        return (
            _json({"summary": "canned", "changes": []})
            + "\n```musicascript\n"
            + (CANNED_PROGRAM + "```")
        )
    if role == "critic":
        return _json({"observations": [], "verdict": "accept", "confidence": "low"})
    raise KeyError(role)


@dataclass
class ScriptedRoleProvider:
    """`script[role]` is a queue of replies for that role; when it is empty, `canned(role)`."""

    script: Mapping[str, Sequence[str]] = field(default_factory=dict)
    name: str = "scripted-fake"
    is_ai: bool = False
    calls: list[tuple[str, str]] = field(default_factory=list)
    _pos: dict[str, int] = field(default_factory=dict)

    def complete(self, system: str, prompt: str) -> str:
        role = role_of(system) or "?"
        self.calls.append((role, prompt))
        queue = self.script.get(role, ())
        i = self._pos.get(role, 0)
        self._pos[role] = i + 1
        return queue[i] if i < len(queue) else canned(role)
