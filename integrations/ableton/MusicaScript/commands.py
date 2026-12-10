"""The fixed command allow-list. This is the only module that touches the Live Object Model.

Every handler takes plain JSON values, validates them, and talks to a duck-typed `song`
object, so CI drives it with a fake song (tests/test_ableton_bridge.py). There is no `eval`,
no `getattr` with a caller-chosen name, and no generic LOM path access: each command reads
and writes only the attributes named in its own code.

Which LOM attributes exist in Live 12's Python Remote Script API is [unverified]; the names
follow the Cycling '74 LOM reference (Song, Track, Clip, Device, DeviceParameter) cited in
ADR-0004. `capabilities` probes them with `hasattr` instead of assuming them.
"""

import math

from .config import SENTINEL_TRACK_NAME
from .guard import public_result

MAX_NAME_LEN = 64
MAX_NOTES = 4096
MAX_BEATS = 100000.0  # clip start and length limit (about 7 hours at 240 bpm)
MAX_DEVICES_PER_TRACK = 64
TRACK_KINDS = ("midi", "audio")
SIGNATURE_DENOMINATORS = (1, 2, 4, 8, 16)

# Native Live devices `insert_device` accepts (Live 12 device reference). `Track.insert_device`
# takes native devices only and needs Live 12.3+ per the LOM reference [unverified here].
NATIVE_DEVICES = frozenset(
    [
        # instruments
        "Analog", "Collision", "Drift", "Drum Rack", "Drum Sampler", "Electric",
        "External Instrument", "Impulse", "Meld", "Operator", "Sampler", "Simpler",
        "Tension", "Wavetable",
        # audio effects
        "Delay", "Echo", "Filter Delay", "Grain Delay", "Compressor", "Gate",
        "Glue Compressor", "Limiter", "Multiband Dynamics", "Channel EQ", "EQ Eight",
        "EQ Three", "Amp", "Cabinet", "Drum Buss", "Dynamic Tube", "Erosion", "Overdrive",
        "Pedal", "Redux", "Roar", "Saturator", "Vinyl Distortion", "Auto Filter", "Auto Pan",
        "Auto Shift", "Chorus-Ensemble", "Corpus", "Phaser-Flanger", "Resonators", "Shifter",
        "Hybrid Reverb", "Reverb", "Spectral Resonator", "Spectral Time", "Vocoder",
        "Beat Repeat", "Looper", "Spectrum", "Tuner", "Utility",
        # MIDI effects
        "Arpeggiator", "CC Control", "Chord", "Note Length", "Pitch", "Random", "Scale",
        "Velocity",
    ]
)  # fmt: skip


class CommandError(Exception):
    """A refused or failed command. `code` is part of the wire protocol."""

    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.message = message


def _bad(message):
    return CommandError("bad_request", message)


# ------------------------------------------------------------------ argument validation
def _number(args, key, lo, hi):
    v = args.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise _bad(key + " must be a number")
    v = float(v)
    if not math.isfinite(v) or v < lo or v > hi:
        raise _bad(key + " is out of range")
    return v


def _int(args, key, lo, hi):
    v = args.get(key)
    if isinstance(v, bool) or not isinstance(v, int) or v < lo or v > hi:
        raise _bad(key + " must be an integer in range")
    return v


def _name(value, key):
    if not isinstance(value, str) or not value or len(value) > MAX_NAME_LEN:
        raise _bad(key + " must be a non-empty string of at most 64 characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise _bad(key + " must not contain control characters")
    return value


def _dict(args, key):
    v = args.get(key)
    if not isinstance(v, dict):
        raise _bad(key + " must be an object")
    return v


class LiveCommands:
    """Handlers for the allow-listed commands, bound to one `song`.

    `note_spec` builds one note for `Clip.add_new_notes` (Live 11+ API, in Live it is
    `Live.Clip.MidiNoteSpecification`); without it the legacy `Clip.set_notes` tuples are
    used if the clip has that method. `live_version` is a string for `hello`."""

    # name -> (method name, needs the Test Set guard). Reads that expose the Set's content
    # (list_params) are guarded too: without a passing guard only hello/info and
    # capabilities run (ADR-0004 "Rules"); verify_test_set answers `not_test_set` then.
    COMMANDS = {
        "hello": ("cmd_hello", False),
        "info": ("cmd_hello", False),
        "capabilities": ("cmd_capabilities", False),
        "verify_test_set": ("cmd_verify_test_set", True),
        "set_tempo": ("cmd_set_tempo", True),
        "set_signature": ("cmd_set_signature", True),
        "create_track": ("cmd_create_track", True),
        "create_midi_clip": ("cmd_create_midi_clip", True),
        "insert_device": ("cmd_insert_device", True),
        "list_params": ("cmd_list_params", True),
        "set_param": ("cmd_set_param", True),
        "set_output_routing": ("cmd_set_output_routing", True),
        "undo": ("cmd_undo", True),
    }

    def __init__(self, song, note_spec=None, live_version=None):
        self.song = song
        self.note_spec = note_spec
        self.live_version = live_version

    # -------------------------------------------------------------- references
    def _tracks(self):
        return list(self.song.tracks)

    def _track(self, args, key="track", write=True):
        """The track a `{"index": i, "name": n}` reference names. The name must still match
        (the user may have edited the Set), and writes never touch the sentinel track 0."""
        ref = _dict(args, key)
        index = _int(ref, "index", 0, 10000)
        name = _name(ref.get("name"), "track name")
        tracks = self._tracks()
        if index >= len(tracks) or tracks[index].name != name:
            raise CommandError("not_found", "no track with that index and name")
        if write and index == 0:
            raise CommandError("bad_request", "the sentinel track is never modified")
        return index, tracks[index]

    def _device(self, args, write=True):
        ref = _dict(args, "device")
        track_index, track = self._track(ref, "track", write=write)
        index = _int(ref, "index", 0, MAX_DEVICES_PER_TRACK)
        name = _name(ref.get("name"), "device name")
        devices = list(track.devices)
        if index >= len(devices) or devices[index].name != name:
            raise CommandError("not_found", "no device with that index and name")
        return track_index, track, index, devices[index]

    # -------------------------------------------------------------- read-only
    def cmd_hello(self, args, guard):
        return {
            "bridge": "musicascript",
            "protocol": 1,
            "live_version": self.live_version,
            "test_set": public_result(guard),
        }

    def cmd_verify_test_set(self, args, guard):
        # The protocol layer has already checked the guard; failure never reaches here.
        return {"test_set": public_result(guard)}

    def cmd_capabilities(self, args, guard):
        song = self.song
        tracks = self._tracks()
        track = tracks[0] if tracks else None
        return {
            "create_midi_track": hasattr(song, "create_midi_track"),
            "create_audio_track": hasattr(song, "create_audio_track"),
            "set_tempo": hasattr(song, "tempo"),
            "set_signature": hasattr(song, "signature_numerator"),
            "undo": hasattr(song, "undo"),
            "create_midi_clip": track is not None and hasattr(track, "create_midi_clip"),
            "insert_device": track is not None and hasattr(track, "insert_device"),
            "set_output_routing": track is not None
            and hasattr(track, "available_output_routing_types"),
            "create_audio_clip": False,  # not in bridge v1 (audio assets are not resolved)
            "write_automation": False,  # envelope writing is [unverified] (ADR-0004)
            "tuning_system": False,  # strategy (b) of ADR-0004 is not implemented yet
        }

    # -------------------------------------------------------------- writes
    def cmd_set_tempo(self, args, guard):
        self.song.tempo = _number(args, "bpm", 20.0, 999.0)
        return {"bpm": float(self.song.tempo)}

    def cmd_set_signature(self, args, guard):
        num = _int(args, "numerator", 1, 99)
        den = _int(args, "denominator", 1, 16)
        if den not in SIGNATURE_DENOMINATORS:
            raise _bad("denominator must be 1, 2, 4, 8 or 16")
        self.song.signature_numerator = num
        self.song.signature_denominator = den
        return {
            "numerator": int(self.song.signature_numerator),
            "denominator": int(self.song.signature_denominator),
        }

    def cmd_create_track(self, args, guard):
        kind = args.get("kind")
        if kind not in TRACK_KINDS:
            raise _bad("kind must be midi or audio")
        name = _name(args.get("name"), "name")
        if name == SENTINEL_TRACK_NAME:
            raise _bad("that name is reserved for the sentinel track")
        index = len(self._tracks())  # append after the last track
        if kind == "midi":
            self.song.create_midi_track(index)
        else:
            self.song.create_audio_track(index)
        tracks = self._tracks()
        if len(tracks) <= index:
            raise CommandError("live_error", "Live did not create the track")
        tracks[index].name = name
        return {"track": {"index": index, "name": tracks[index].name, "kind": kind}}

    def _notes(self, args):
        notes = args.get("notes")
        if not isinstance(notes, list):
            raise _bad("notes must be a list")
        if len(notes) > MAX_NOTES:
            raise CommandError("too_large", "too many notes in one clip")
        out = []
        for n in notes:
            if not isinstance(n, dict):
                raise _bad("each note must be an object")
            out.append(
                (
                    _int(n, "pitch", 0, 127),
                    _number(n, "start", 0.0, MAX_BEATS),
                    _number(n, "duration", 1e-6, MAX_BEATS),
                    _int(n, "velocity", 1, 127),
                )
            )
        return out

    def _add_notes(self, clip, notes):
        if self.note_spec is not None and hasattr(clip, "add_new_notes"):
            specs = tuple(self.note_spec(p, s, d, v) for (p, s, d, v) in notes)
            clip.add_new_notes(specs)
        elif hasattr(clip, "set_notes"):
            clip.set_notes(tuple((p, s, d, v, False) for (p, s, d, v) in notes))
        else:
            raise CommandError("unsupported", "this Live version offers no note-writing API")

    @staticmethod
    def _count_notes(clip):
        # [unverified] get_notes_extended(from_pitch, pitch_span, from_time, time_span)
        length = float(clip.length)
        if hasattr(clip, "get_notes_extended"):
            return len(list(clip.get_notes_extended(0, 128, 0.0, length)))
        if hasattr(clip, "get_notes"):
            return len(list(clip.get_notes(0.0, 0, length, 128)))
        return None

    def cmd_create_midi_clip(self, args, guard):
        _, track = self._track(args)
        start = _number(args, "start", 0.0, MAX_BEATS)
        length = _number(args, "length", 1e-3, MAX_BEATS)
        notes = self._notes(args)
        if not hasattr(track, "create_midi_clip"):
            raise CommandError("unsupported", "Track.create_midi_clip is not available")
        if not getattr(track, "has_midi_input", True):
            raise _bad("the track is not a MIDI track")
        clip = track.create_midi_clip(start, length)
        if clip is None:  # [unverified] whether Live returns the new clip
            for c in list(getattr(track, "arrangement_clips", [])):
                if abs(float(c.start_time) - start) < 1e-9:
                    clip = c
        if clip is None:
            raise CommandError("live_error", "the new clip was not found")
        self._add_notes(clip, notes)
        return {
            "clip": {"start": float(clip.start_time), "length": float(clip.length)},
            "note_count": self._count_notes(clip),
        }

    def cmd_insert_device(self, args, guard):
        track_index, track = self._track(args)
        name = _name(args.get("device"), "device")
        if name not in NATIVE_DEVICES:
            raise _bad("not an allow-listed native Live device")
        if not hasattr(track, "insert_device"):
            raise CommandError("unsupported", "Track.insert_device is not available")
        count = len(list(track.devices))
        if count >= MAX_DEVICES_PER_TRACK:
            raise CommandError("too_large", "too many devices on this track")
        index = args.get("index", count)
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index <= count:
            raise _bad("index must be an integer position in the device chain")
        track.insert_device(name, index)
        devices = list(track.devices)
        if len(devices) <= index:
            raise CommandError("live_error", "Live did not insert the device")
        return {
            "device": {
                "track": {"index": track_index, "name": track.name},
                "index": index,
                "name": devices[index].name,
            }
        }

    @staticmethod
    def _param_info(i, p):
        return {
            "index": i,
            "name": p.name,
            "value": float(p.value),
            "min": float(p.min),
            "max": float(p.max),
            "is_quantized": bool(getattr(p, "is_quantized", False)),
        }

    def cmd_list_params(self, args, guard):
        _, _, _, device = self._device(args, write=False)
        params = list(device.parameters)
        return {"params": [self._param_info(i, p) for i, p in enumerate(params)]}

    def cmd_set_param(self, args, guard):
        _, _, _, device = self._device(args)
        name = _name(args.get("name"), "name")
        value = _number(args, "value", -1e12, 1e12)
        # only names the device itself reports (no invented plug-in parameters); a name
        # that appears twice is ambiguous and refused
        matches = [p for p in list(device.parameters) if p.name == name]
        if len(matches) != 1:
            raise CommandError("not_found", "the device has no unique parameter of that name")
        param = matches[0]
        if value < float(param.min) or value > float(param.max):
            raise _bad("value is outside the parameter's range")
        param.value = value
        return {"name": name, "value": float(param.value)}

    def cmd_set_output_routing(self, args, guard):
        _, track = self._track(args)
        target = _name(args.get("target"), "target")
        if not hasattr(track, "available_output_routing_types"):
            raise CommandError("unsupported", "output routing is not available")
        options = [r for r in list(track.available_output_routing_types)]
        chosen = [r for r in options if r.display_name == target]
        if len(chosen) != 1:
            raise CommandError("not_found", "no unique output routing with that name")
        track.output_routing_type = chosen[0]
        return {"output": track.output_routing_type.display_name}

    def cmd_undo(self, args, guard):
        song = self.song
        if not hasattr(song, "undo"):
            raise CommandError("unsupported", "Song.undo is not available")
        if hasattr(song, "can_undo") and not song.can_undo:
            return {"undone": False}
        song.undo()
        return {"undone": True}
