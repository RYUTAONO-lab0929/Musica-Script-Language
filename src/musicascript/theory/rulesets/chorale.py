"""`common_practice.chorale`: four-part (Bach-chorale-style) voice-leading rules, 12-EDO tonal.

Scope: tuning `edo12` only; style tags in `COMMON_PRACTICE_STYLES` (a piece that declares
e.g. `style: "medieval"` or `"serialism"` is refused before any rule runs). Every rule also
carries those tags in `Rule.scope`. Each track is one voice (highest note per slice, see
`ScoreView`); only notes within 10 cents of the 12-EDO grid are analysed.

The rules are classroom conventions of four-part chorale writing as taught in common
harmony textbooks; the thresholds below are those conventions, not measurements of a corpus,
and Bach's own chorales contain exceptions to most of them. Use `meta { allow: ... }` for
intentional exceptions.

- hard `parallel_fifths`, `parallel_octaves`: as in `common_practice.basic` (same direction,
  same perfect interval mod octave, unisons included).
- soft `contrary_parallels`: the same perfect fifth/octave/unison reached by contrary motion
  (e.g. P5 -> P12). Kept separate from the hard rule because it is treated more leniently.
- soft `voice_crossing`: adjacent sounding voices inverted.
- soft `spacing`: adjacent *upper* voices (all pairs except the one whose lower voice is the
  lowest voice of the texture) more than an octave apart.
- soft `overlap`: between adjacent voices, a voice moves past the previous note of its
  neighbour (upper voice below the lower voice's previous note or vice versa). Not reported
  where the two voices are crossed (`voice_crossing` covers that). Like the parallels, motion
  is never compared across an off-grid (microtonal) note.
- soft `leading_tone`: needs `meta.key`. When a dominant-function chord (V, V7, vii°, vii°7,
  viiø7 of the key, by `musicascript.theory.harmony`) moves directly to a non-applied I/i or
  VI, an *outer* voice (the highest / lowest voice of the whole texture by voice order, not
  merely the highest one sounding at that moment) that has the leading tone must move up to
  the tonic. Inner voices are exempt (the "frustrated" leading tone falling to the fifth is a
  common chorale idiom). A leading tone that is held into the next chord is not checked. Soft
  because the chord labels come from a per-onset analysis that does not filter non-chord
  tones. Without `meta.key` this rule reports nothing.
- soft `voice_range`: notes outside a voice's range. Range per track: `meta.range_<track>`
  ([low, high] Hz, for an instrument or a specific singer) if set; else the conventional SATB
  range of the voice named by `meta.voice_<track>` ("soprano" / "alto" / "tenor" / "bass") or
  by the track id itself. `VOICE_RANGES` are a widely used classroom convention; textbooks
  differ by a step or two. Tracks with neither are not range-checked.
"""

from __future__ import annotations

from collections.abc import Callable

from musicascript.echo import shorten
from musicascript.ir.models import MetaValue
from musicascript.theory.core import Rule, RuleKind, Ruleset, TheoryError, Violation, is_range_pair
from musicascript.theory.harmony import (
    COMMON_PRACTICE_STYLES,
    HarmonyLabel,
    Key,
    analyze_view,
    parse_key,
)
from musicascript.theory.rulesets.common_practice import (
    VoiceOrder,
    crossing,
    parallels,
    split_off_grid,
)
from musicascript.theory.view import NoteView, ScoreView, midi_name

NAME = "common_practice.chorale"
MAX_UPPER_SPACING = 12  # semitones between adjacent upper voices

# Conventional SATB ranges as MIDI numbers (C4 = 60): soprano C4-G5, alto G3-D5,
# tenor C3-G4, bass E2-C4. A classroom convention, not a cited measurement.
VOICE_RANGES: dict[str, tuple[int, int]] = {
    "soprano": (60, 79),
    "alto": (55, 74),
    "tenor": (48, 67),
    "bass": (40, 60),
}


def _fifths(view: ScoreView) -> list[Violation]:
    return parallels(view, 7, "fifths", f"{NAME}.parallel_fifths")


def _octaves(view: ScoreView) -> list[Violation]:
    return parallels(view, 0, "octaves/unisons", f"{NAME}.parallel_octaves")


def _contrary(view: ScoreView) -> list[Violation]:
    rid = f"{NAME}.contrary_parallels"
    return parallels(view, 7, "fifths", rid, contrary=True) + parallels(
        view, 0, "octaves/unisons", rid, contrary=True
    )


def _crossing(view: ScoreView) -> list[Violation]:
    return crossing(view, f"{NAME}.voice_crossing")


def _voices(view: ScoreView) -> tuple[VoiceOrder, list[str]]:
    """Voice order from on-grid slices and all analysed voices, highest first."""
    slices = view.grid_slices
    order = VoiceOrder(view, slices)
    return order, order.sort([t.id for t in view.tracks if any(t.id in s.notes for s in slices)])


def _spacing(view: ScoreView) -> list[Violation]:
    slices = view.grid_slices
    order, voices = _voices(view)
    if len(voices) < 3:
        return []
    lowest = voices[-1]
    out: list[Violation] = []
    seen: set[tuple[int, int]] = set()
    for s in slices:
        sounding = order.sort(list(s.notes))
        for upper, lower in zip(sounding, sounding[1:], strict=False):
            if lower == lowest:
                continue
            u, lo = s.notes[upper], s.notes[lower]
            gap = u.midi - lo.midi
            if gap <= MAX_UPPER_SPACING or (u.index, lo.index) in seen:
                continue
            seen.add((u.index, lo.index))
            out.append(
                Violation(
                    rule=f"{NAME}.spacing",
                    kind="soft",
                    location=u.location(),
                    related=(lo.location(),),
                    reason=(
                        f"spacing at {s.time:g}s: '{upper}' ({midi_name(u.midi)}) and "
                        f"'{lower}' ({midi_name(lo.midi)}) are {gap} semitones apart; "
                        f"adjacent upper voices are kept within an octave"
                    ),
                    fix_candidates=(
                        f"move '{lower}' up an octave or to a higher chord tone",
                        f"move '{upper}' down to a chord tone within an octave of '{lower}'",
                    ),
                )
            )
    return out


def _overlap(view: ScoreView) -> list[Violation]:
    _, voices = _voices(view)
    pairs = list(zip(voices, voices[1:], strict=False))
    last: dict[tuple[str, str], tuple[NoteView, NoteView]] = {}
    out: list[Violation] = []
    for s in view.slices:
        notes = split_off_grid(s, last)
        for upper, lower in pairs:
            if upper not in notes or lower not in notes:
                continue
            u2, l2 = notes[upper], notes[lower]
            prev = last.get((upper, lower))
            last[(upper, lower)] = (u2, l2)
            if prev is None or u2.midi < l2.midi:
                continue  # first common sonority, or crossed (reported by voice_crossing)
            u1, l1 = prev
            if u2.index != u1.index and u2.midi < l1.midi:
                moved, mover, other, past = u2, upper, lower, l1
                direction = "below"
            elif l2.index != l1.index and l2.midi > u1.midi:
                moved, mover, other, past = l2, lower, upper, u1
                direction = "above"
            else:
                continue
            out.append(
                Violation(
                    rule=f"{NAME}.overlap",
                    kind="soft",
                    location=moved.location(),
                    related=(past.location(),),
                    reason=(
                        f"voice overlap at {s.time:g}s: '{mover}' moves to "
                        f"{midi_name(moved.midi)}, {direction} the previous note of "
                        f"'{other}' ({midi_name(past.midi)})"
                    ),
                    fix_candidates=(
                        f"keep '{mover}' on the near side of the previous note of '{other}'",
                        f"choose a different chord tone for '{mover}'",
                    ),
                )
            )
    return out


def _is_dominant(label: HarmonyLabel, key: Key) -> bool:
    c, roman = label.chord, label.roman
    if c is None or roman is None or "/" in roman:
        return False
    degree = key.degree(c.root)
    if degree == 7:
        return c.quality in ("major", "dominant7")
    if degree == 11:
        return c.quality in ("diminished", "diminished7", "half-diminished7")
    return False


def _is_resolution(label: HarmonyLabel, key: Key) -> bool:
    c, roman = label.chord, label.roman
    if c is None or roman is None or "/" in roman:
        return False  # applied chords (e.g. V7/IV) are not a resolution of V
    degree = key.degree(c.root)
    submediant = 9 if key.mode == "major" else 8
    return degree in (0, submediant)


def _leading_tone(view: ScoreView) -> list[Violation]:
    raw = view.meta.get("key")
    if raw is None:
        return []
    key = parse_key(raw)
    labels = analyze_view(view, key)  # one label per `view.slices` entry
    slices = view.slices
    _, voices = _voices(view)
    if not voices:
        return []
    outer = tuple(dict.fromkeys((voices[0], voices[-1])))  # global highest / lowest voice
    out: list[Violation] = []
    for i in range(len(labels) - 1):
        a, b = labels[i], labels[i + 1]
        if not (_is_dominant(a, key) and _is_resolution(b, key)):
            continue
        notes = slices[i].notes
        for voice in outer:
            if voice not in notes:
                continue
            lt = notes[voice]
            nxt = slices[i + 1].notes.get(voice)
            if lt.midi % 12 != key.leading_tone or nxt is None or nxt.index == lt.index:
                continue
            if nxt.midi == lt.midi + 1:
                continue
            out.append(
                Violation(
                    rule=f"{NAME}.leading_tone",
                    kind="soft",
                    location=nxt.location(),
                    related=(lt.location(),),
                    reason=(
                        f"leading tone {midi_name(lt.midi)} in outer voice '{voice}' "
                        f"({a.roman} -> {b.roman} in {key.name}) moves to "
                        f"{midi_name(nxt.midi)} instead of rising to the tonic "
                        f"{midi_name(lt.midi + 1)}"
                    ),
                    fix_candidates=(
                        f"move '{voice}' up a semitone to {midi_name(lt.midi + 1)}",
                        "give the leading tone to an inner voice",
                    ),
                )
            )
    return out


def _range_for(meta: dict[str, MetaValue], track: str) -> tuple[float, float, str] | None:
    key = f"range_{track}"
    if key in meta:
        v = meta[key]
        if not (is_range_pair(v) and 0 < v[0] < v[1]):
            raise TheoryError(f"meta {key} must be [low, high] in Hz with 0 < low < high")
        return float(v[0]), float(v[1]), f"meta {key}"
    role = meta.get(f"voice_{track}", track)
    name = str(role).strip().lower()
    if name not in VOICE_RANGES:
        if f"voice_{track}" in meta:
            raise TheoryError(
                f"meta voice_{track} must be one of {sorted(VOICE_RANGES)}, "
                f"got {shorten(repr(role))}"
            )
        return None
    lo, hi = VOICE_RANGES[name]
    return float(lo), float(hi), f"conventional {name} range"


def _voice_range(view: ScoreView) -> list[Violation]:
    out: list[Violation] = []
    ref = view.ir.tuning.reference_hz
    ref_label = view.ir.tuning.reference_label.strip()
    for t in view.tracks:
        rng = _range_for(view.meta, t.id)
        if rng is None:
            continue
        lo, hi, src = rng
        is_hz = src.startswith("meta")
        for n in t.notes:
            if not n.on_12edo_grid:
                continue
            value = n.freq if is_hz else float(n.midi)
            if lo <= value <= hi:
                continue
            side = "below" if value < lo else "above"
            if is_hz:
                bounds = f"{lo:g}-{hi:g} Hz"
            else:
                bounds = f"{midi_name(int(lo))}-{midi_name(int(hi))}"
            out.append(
                Violation(
                    rule=f"{NAME}.voice_range",
                    kind="soft",
                    location=n.location(),
                    reason=(
                        f"{midi_name(n.midi)} ({n.freq:.2f} Hz, {ref_label} = {ref:g} Hz) "
                        f"in '{t.id}' is {side} the range {bounds} ({src})"
                    ),
                    fix_candidates=(
                        "transpose the note by an octave into the range",
                        "give the note to a voice whose range covers it",
                        f"set `range_{t.id}: [low, high]` (Hz) in meta for a specific "
                        "instrument or singer",
                    ),
                )
            )
    return out


def _rule(
    suffix: str, kind: RuleKind, description: str, check: Callable[[ScoreView], list[Violation]]
) -> Rule:
    return Rule(
        id=f"{NAME}.{suffix}",
        ruleset=NAME,
        kind=kind,
        description=description,
        check=check,
        scope=COMMON_PRACTICE_STYLES,
    )


RULESET = Ruleset(
    name=NAME,
    description=(
        "Four-part chorale voice leading: parallels (hard), contrary parallels, crossing, "
        "spacing, overlap, leading-tone resolution and voice ranges (soft); 12-EDO tonal."
    ),
    tunings=frozenset({"edo12"}),
    styles=COMMON_PRACTICE_STYLES,
    uses_12edo=True,
    rules=(
        _rule(
            "parallel_fifths", "hard", "no parallel perfect fifths between any two voices", _fifths
        ),
        _rule(
            "parallel_octaves",
            "hard",
            "no parallel octaves or unisons between any two voices",
            _octaves,
        ),
        _rule(
            "contrary_parallels",
            "soft",
            "no perfect fifths/octaves/unisons repeated by contrary motion",
            _contrary,
        ),
        _rule("voice_crossing", "soft", "adjacent voices should not cross", _crossing),
        _rule("spacing", "soft", "adjacent upper voices no more than an octave apart", _spacing),
        _rule(
            "overlap",
            "soft",
            "a voice should not move past the previous note of an adjacent voice",
            _overlap,
        ),
        _rule(
            "leading_tone",
            "soft",
            "leading tone in an outer voice rises to the tonic in V-I / V-vi (needs meta.key)",
            _leading_tone,
        ),
        _rule(
            "voice_range",
            "soft",
            "notes within the voice's range (meta range_<track> in Hz, else SATB convention)",
            _voice_range,
        ),
    ),
    notes=(
        'leading_tone needs meta key (e.g. key: "C major"); without it, it reports nothing',
        "voice_range checks only tracks named/declared soprano/alto/tenor/bass or with "
        "meta range_<track>",
    ),
)
