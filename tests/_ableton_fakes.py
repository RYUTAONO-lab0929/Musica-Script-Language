"""A fake Live `song` for the MusicaScript bridge tests (#25). It mimics only the LOM
attributes the bridge's command handlers read and write; it says nothing about Live itself."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_PARENT = ROOT / "integrations" / "ableton"
if str(BRIDGE_PARENT) not in sys.path:
    sys.path.insert(0, str(BRIDGE_PARENT))

# The bridge modules, loaded after the path is set (the bridge is not an installed package).
bridge_config = importlib.import_module("MusicaScript.config")
protocol = importlib.import_module("MusicaScript.protocol")
server = importlib.import_module("MusicaScript.server")
commands = importlib.import_module("MusicaScript.commands")
guard = importlib.import_module("MusicaScript.guard")

SENTINEL = "__MUSICASCRIPT_TEST_SET__"
TEST_SET = "/Users/someone/Music/MusicaScript-Test.als"


class FakeParam:
    def __init__(self, name: str, lo: float, hi: float, value: float) -> None:
        self.name, self.min, self.max, self.value = name, lo, hi, value
        self.is_quantized = False


class FakeDevice:
    def __init__(self, name: str) -> None:
        self.name = name
        self.parameters = [FakeParam("Device On", 0.0, 1.0, 1.0), FakeParam("Volume", -70, 6, 0)]


class FakeClip:
    def __init__(self, start: float, length: float) -> None:
        self.start_time, self.length = start, length
        self.notes: list[Any] = []

    def add_new_notes(self, specs: tuple[Any, ...]) -> None:
        self.notes.extend(specs)

    def get_notes_extended(self, p0: int, span: int, t0: float, dt: float) -> list[Any]:
        return list(self.notes)


class FakeRouting:
    def __init__(self, name: str) -> None:
        self.display_name = name


class FakeTrack:
    def __init__(self, name: str, midi: bool = True) -> None:
        self.name = name
        self.has_midi_input = midi
        self.devices: list[FakeDevice] = []
        self.arrangement_clips: list[FakeClip] = []
        self.available_output_routing_types = [FakeRouting("Master"), FakeRouting("Sends Only")]
        self.output_routing_type = self.available_output_routing_types[0]

    def create_midi_clip(self, start: float, length: float) -> FakeClip:
        clip = FakeClip(start, length)
        self.arrangement_clips.append(clip)
        return clip

    def insert_device(self, name: str, index: int) -> None:
        self.devices.insert(index, FakeDevice(name))


class FakeSong:
    def __init__(self, file_path: str = TEST_SET, sentinel: str = SENTINEL) -> None:
        self.file_path = file_path
        self.tracks: list[FakeTrack] = [FakeTrack(sentinel)]
        self.tempo = 120.0
        self.signature_numerator = 4
        self.signature_denominator = 4
        self.can_undo = True
        self.undo_count = 0

    def create_midi_track(self, index: int) -> None:
        self.tracks.insert(index, FakeTrack("MIDI", True))

    def create_audio_track(self, index: int) -> None:
        self.tracks.insert(index, FakeTrack("Audio", False))

    def undo(self) -> None:
        self.undo_count += 1


def note_spec(pitch: int, start: float, duration: float, velocity: int) -> tuple[Any, ...]:
    return (pitch, start, duration, velocity)
