"""Hindustani rag and tal tools (issue #19): data and deterministic checkers.

Scope: these tools describe *Hindustani* (North Indian classical) concepts and are scoped to
`HINDUSTANI_STYLES`; the IR entry points refuse pieces that declare another `meta.style`
(a piece that declares no `meta.style` is accepted).
They never apply common-practice notions (keys, chords, functional harmony), and the
common-practice rulesets/tools refuse Hindustani pieces in turn (they are scoped to
`COMMON_PRACTICE_STYLES` and 12-EDO). Everything here is deterministic.

**Svara notation (our own, ASCII).** One token per note, separated by spaces or commas::

    S r R g G m M P d D n N      Sa, komal Re, Re, komal Ga, Ga, Ma, tivra Ma, Pa,
                                 komal Dha, Dha, komal Ni, Ni   (classes 0..11 above Sa)
    N.  = lower octave (mandra)   S' = upper octave (tar)   ('..' / "''" for two octaves)

Lower case marks komal (flattened) Re/Ga/Dha/Ni; `m` is shuddh Ma and `M` tivra (raised)
Ma. A *svara* is an int: octave * 12 + class (middle octave = 0..11). The twelve classes are
named positions, not equal-tempered pitches; how they are tuned is a separate choice
(`JI_5LIMIT_SVARA_RATIOS`, 12-EDO, or any 12-step tuning of the piece).

**Rag data** (`RAGAS`) is transcribed from the specifications in Clarke (2024), *Rāgs Around
the Clock* (Open Book Publishers, CC BY-NC-SA 4.0), §2.5.1 (Bhairav), §2.5.5 (Bhīmpalāsī)
and §2.5.9 (Yaman); Clarke derives most of them from Bhatkhande's *Kramik pustak mālikā*
and gives the version taught to Vijay Rajput for Yaman. Comma segmentation and the octave
marks of the source are kept where the text extraction preserved them; see each entry. These
are *one* documented version of each rag: other sources differ (e.g. vādī/saṃvādī of
Bhairav), which the knowledge profiles record.

**Grammar check** (`check_raga_sequence`): for a melodic line given as svaras,

- a note whose class does not occur in the rag's āroh, avroh or pakaḍ is *foreign*;
- an ascending step must land on a class of the āroh, a descending step on a class of the
  avroh, unless the same two classes in the same direction occur consecutively in a pakaḍ
  phrase (the pakaḍ licenses its own turns);
- *statistics*: duration-weighted share of each class, the share and rank of the vādī and
  saṃvādī, and how often a pakaḍ phrase occurs (exact class sequence after merging
  immediate repetitions).

This is a deliberately small model: membership of the āroh/avroh is checked per pitch
class, not per position (so e.g. the omission of Sā in the ascent of Yaman as taught by
Vijay Rajput is not enforced, because the ascent ends on upper Sā), vakra (zig-zag) rules,
phrase-level grammar, ornaments, register and tempo are not modelled, and statistics are not
a judgement of quality. Ornaments are recorded as data only (`Ornament`).

**Tāl** (`TALAS`): tīntāl 16 = 4+4+4+4, ektāl 12 = 2+2+2+2+2+2, jhaptāl 10 = 2+3+2+3,
rūpak 7 = 3+2+2, with tālī (clap) / khālī (wave) and their usual numerals, following
Srinivasamurthy et al. (2017, Frontiers in Digital Humanities 4:20, Table 1 and Fig. 1;
CC BY) and Clarke (2024, §1.4: Figs 1.4.1-1.4.2). Rūpak begins with khālī on sam.
`validate_tala_rhythm` places a duration sequence (in mātrās) on the cycle and reports where
each onset falls; `tala_check_track` does the same for a Music IR track.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Literal

from musicascript.echo import shorten
from musicascript.ir.models import MusicIR, Tuning
from musicascript.theory.core import RulesetScopeError, TheoryError
from musicascript.theory.posttonal import check_style_scope
from musicascript.theory.view import ScoreView, tuning_key
from musicascript.tuning import log2_ratio
from musicascript.tuning.intervals import as_fraction, ratio_to_cents

HINDUSTANI_STYLES = frozenset(
    {"hindustani", "hindustani_classical", "khayal", "dhrupad", "north_indian_classical"}
)
# 12-step tunings in which the twelve svara classes can be located.
SVARA_TUNINGS = frozenset({"edo12", "ratios12", "cents12"})

SVARA_LETTERS = ("S", "r", "R", "g", "G", "m", "M", "P", "d", "D", "n", "N")
SVARA_NAMES = (
    "Sa",
    "komal Re",
    "Re",
    "komal Ga",
    "Ga",
    "Ma",
    "tivra Ma",
    "Pa",
    "komal Dha",
    "Dha",
    "komal Ni",
    "Ni",
)
_CLASS = {c: i for i, c in enumerate(SVARA_LETTERS)}
_TOKEN = re.compile(r"^([SrRgGmMPdDnN])(\.+|'+)?$")

# A 12-note 5-limit just-intonation model of the svara classes (S r R g G m M P d D n N).
# This is MusicaScript's own modelling choice, not a description of what performers sing:
# each ratio is 2^a 3^b 5^c (prime limit 5). Serrà et al. (ISMIR 2011) compare sung
# Hindustani intervals with a 12-note 5-limit JI model and 12-EDO and find a strong
# equal-tempered influence with traces of JI; Jairazbhoy & Stone (1963) and Rao & van der
# Meer (2010) discuss the gap between 22-śruti theory and practice. See culture.hindustani.
JI_5LIMIT_SVARA_RATIOS: tuple[Fraction, ...] = tuple(
    Fraction(x)
    for x in (
        "1",
        "16/15",
        "9/8",
        "6/5",
        "5/4",
        "4/3",
        "45/32",
        "3/2",
        "8/5",
        "5/3",
        "9/5",
        "15/8",
    )
)


# ------------------------------------------------------------------ svaras
def parse_svaras(text: str) -> tuple[int, ...]:
    """Parse `"N. R G M D N S'"` into svaras (octave * 12 + class). Commas/semicolons are
    separators only."""
    out: list[int] = []
    for tok in re.split(r"[\s,;]+", text.strip()):
        if not tok:
            continue
        m = _TOKEN.match(tok)
        if not m:
            raise TheoryError(
                f"invalid svara token {shorten(repr(tok))} (use S r R g G m M P d D n N)"
            )
        marks = m.group(2) or ""
        octave = -len(marks) if marks.startswith(".") else len(marks)
        out.append(octave * 12 + _CLASS[m.group(1)])
    return tuple(out)


def svara_class(svara: int) -> int:
    return svara % 12


def format_svaras(svaras: Iterable[int]) -> str:
    parts = []
    for s in svaras:
        octave, c = divmod(s, 12)
        mark = "." * -octave if octave < 0 else "'" * octave
        parts.append(SVARA_LETTERS[c] + mark)
    return " ".join(parts)


def ji_svara_tuning(tonic_hz: float, *, reference_hz: float = 440.0) -> Tuning:
    """An IR tuning with the 5-limit model above; degree pitch `^k` = svara class k."""
    steps = [float(r) for r in JI_5LIMIT_SVARA_RATIOS]
    return Tuning(kind="ratios", steps=steps, reference_hz=reference_hz, tonic_hz=tonic_hz)


def svara_tuning_table() -> list[dict[str, Any]]:
    """Each svara class: 5-limit ratio, its cents, the 12-EDO cents and the difference."""
    rows = []
    for i, r in enumerate(JI_5LIMIT_SVARA_RATIOS):
        c = ratio_to_cents(r)
        rows.append(
            {
                "svara": SVARA_LETTERS[i],
                "name": SVARA_NAMES[i],
                "ratio": f"{r.numerator}/{r.denominator}",
                "cents": round(c, 3),
                "edo12_cents": 100 * i,
                "ji_minus_edo12": round(c - 100 * i, 3),
            }
        )
    return rows


# ------------------------------------------------------------------ rag data
OrnamentKind = Literal["andolan", "kan", "mind", "inflection"]


@dataclass(frozen=True)
class Ornament:
    """A characteristic ornament described as data (not rendered, not checked)."""

    kind: OrnamentKind
    on: str  # svara token(s) the ornament concerns, in our notation
    note: str


@dataclass(frozen=True)
class Raga:
    id: str
    name: str
    thaat: str
    aroha: tuple[int, ...]
    avaroha: tuple[int, ...]
    pakad: tuple[tuple[int, ...], ...]
    vadi: int  # svara class
    samvadi: int
    jati: str
    samay: str  # conventional performing time (a convention, not a rule of the music)
    ornaments: tuple[Ornament, ...] = ()
    source: str = ""

    @property
    def aroha_classes(self) -> frozenset[int]:
        return frozenset(s % 12 for s in self.aroha)

    @property
    def avaroha_classes(self) -> frozenset[int]:
        return frozenset(s % 12 for s in self.avaroha)

    @property
    def classes(self) -> frozenset[int]:
        pk = {s % 12 for p in self.pakad for s in p}
        return self.aroha_classes | self.avaroha_classes | frozenset(pk)

    def pakad_moves(self) -> frozenset[tuple[int, int, int]]:
        """(from class, to class, direction) of consecutive pakaḍ notes."""
        moves = set()
        for p in self.pakad:
            for a, b in zip(p, p[1:], strict=False):
                if a != b:
                    moves.add((a % 12, b % 12, 1 if b > a else -1))
        return frozenset(moves)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "thaat": self.thaat,
            "aroha": format_svaras(self.aroha),
            "avaroha": format_svaras(self.avaroha),
            "pakad": [format_svaras(p) for p in self.pakad],
            "vadi": SVARA_LETTERS[self.vadi],
            "samvadi": SVARA_LETTERS[self.samvadi],
            "jati": self.jati,
            "samay": self.samay,
            "ornaments": [o.__dict__ for o in self.ornaments],
            "source": self.source,
        }


def _raga(
    id: str,
    name: str,
    thaat: str,
    aroha: str,
    avaroha: str,
    pakad: Sequence[str],
    vadi: str,
    samvadi: str,
    jati: str,
    samay: str,
    ornaments: Sequence[Ornament] = (),
    source: str = "",
) -> Raga:
    return Raga(
        id=id,
        name=name,
        thaat=thaat,
        aroha=parse_svaras(aroha),
        avaroha=parse_svaras(avaroha),
        pakad=tuple(parse_svaras(p) for p in pakad),
        vadi=_CLASS[vadi],
        samvadi=_CLASS[samvadi],
        jati=jati,
        samay=samay,
        ornaments=tuple(ornaments),
        source=source,
    )


RAGAS: dict[str, Raga] = {
    r.id: r
    for r in (
        _raga(
            "yaman",
            "Yaman",
            "Kalyan",
            # Version taught to Vijay Rajput: Sa and Pa omitted in ascent.
            "N. R G M D N S'",
            "S' N D P M G R S",
            ["N. R G", "P M G R S"],
            vadi="G",
            samvadi="N",
            jati="shadav-sampurna",
            samay="first quarter (prahar) of the night",
            source="SRC-CLARKE-2024 §2.5.9 (version of Vijay Rajput)",
        ),
        _raga(
            "yaman_bhatkhande",
            "Yaman (Bhatkhande's version)",
            "Kalyan",
            "S R G, M P, D, N S'",
            "S' N D, P, M G, R S",
            ["N. R G R, S, P M G, R, S"],
            vadi="G",
            samvadi="N",
            jati="sampurna",
            samay="first quarter (prahar) of the night",
            source="SRC-CLARKE-2024 §2.5.9 (Bhatkhande's version, as cited by Clarke)",
        ),
        _raga(
            "bhairav",
            "Bhairav",
            "Bhairav",
            "S r G m, P d, N S'",
            "S' N d, P m G, r, S",
            ["S, G, m P, d, P"],
            vadi="r",
            samvadi="d",
            jati="sampurna-sampurna",
            samay="first quarter (prahar) of the day",
            ornaments=(
                Ornament("andolan", "r d", "slow oscillation on komal Re and komal Dha"),
                Ornament("kan", "G>r N>d", "grace note from Ga onto komal Re, Ni onto komal Dha"),
            ),
            source="SRC-CLARKE-2024 §2.5.1 (after Bhatkhande), §1.8",
        ),
        _raga(
            "bhimpalasi",
            "Bhimpalasi",
            "Kafi",
            # Lower-octave komal Ni at the start as in the source's aroh (N with a dot below).
            "n. S g m, P, n S'",
            "S' n D P m, g R S",
            # Source pakad "N S M, MG, PM, G, MGRS"; lower octave for the first Ni follows the
            # aroh (the octave mark is not legible in the extracted text).
            ["n. S m, m g, P m, g, m g R S"],
            vadi="m",
            samvadi="S",
            jati="audav-sampurna",
            samay="third quarter (prahar) of the day",
            ornaments=(
                Ornament("mind", "m>g", "slow glide from Ma down to komal Ga"),
                Ornament("kan", "n>D (via P)", "in descent komal Ni may reach Dha via a kan on Pa"),
                Ornament("kan", "g>R (via S)", "komal Ga may reach Re via a kan on Sa"),
                Ornament(
                    "inflection",
                    "n",
                    "komal Ni slightly sharper from above, slightly flatter from below",
                ),
            ),
            source="SRC-CLARKE-2024 §2.5.5 (after Bhatkhande)",
        ),
    )
}


def get_raga(raga: str | Raga) -> Raga:
    if isinstance(raga, Raga):
        return raga
    key = raga.strip().lower().replace("ī", "i").replace("ā", "a").replace(" ", "_")
    if key not in RAGAS:
        raise TheoryError(f"unknown rag {shorten(repr(raga))}; known: {sorted(RAGAS)}")
    return RAGAS[key]


# ------------------------------------------------------------------ grammar check
@dataclass(frozen=True)
class GrammarIssue:
    index: int  # index into the checked sequence
    rule: Literal["foreign_svara", "ascent", "descent"]
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "rule": self.rule, "message": self.message}


@dataclass(frozen=True)
class RagaReport:
    raga: str
    notes: int
    issues: tuple[GrammarIssue, ...]
    class_share: dict[str, float]  # duration-weighted share per svara letter (sum 1)
    vadi_share: float
    samvadi_share: float
    vadi_rank: int  # 1 = most prominent class by weighted duration
    samvadi_rank: int
    pakad_occurrences: int
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def conforms(self) -> bool:
        return not self.issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "raga": self.raga,
            "notes": self.notes,
            "conforms": self.conforms,
            "issues": [i.to_dict() for i in self.issues],
            "class_share": self.class_share,
            "vadi_share": self.vadi_share,
            "samvadi_share": self.samvadi_share,
            "vadi_rank": self.vadi_rank,
            "samvadi_rank": self.samvadi_rank,
            "pakad_occurrences": self.pakad_occurrences,
            **self.extra,
        }


def check_raga_sequence(
    svaras: Sequence[int] | str,
    raga: str | Raga,
    durations: Sequence[float] | None = None,
) -> RagaReport:
    """Check a melodic line (svaras or svara text) against a rag's āroh/avroh constraints and
    compute vādī/saṃvādī emphasis statistics. `durations` weight the statistics (default:
    every note weighs 1)."""
    rg = get_raga(raga)
    seq = parse_svaras(svaras) if isinstance(svaras, str) else _as_svaras(svaras)
    if durations is None:
        weights = [1.0] * len(seq)
    else:
        weights = [float(d) for d in durations]
        if len(weights) != len(seq):
            raise TheoryError("durations must have one entry per svara")
        if any(not math.isfinite(w) or w < 0 for w in weights):
            raise TheoryError("durations must be finite and non-negative")

    allowed, up, down = rg.classes, rg.aroha_classes, rg.avaroha_classes
    licensed = rg.pakad_moves()
    issues: list[GrammarIssue] = []
    for i, s in enumerate(seq):
        c = s % 12
        if c not in allowed:
            issues.append(
                GrammarIssue(i, "foreign_svara", f"{SVARA_NAMES[c]} is not used in {rg.name}")
            )
            continue
        if i == 0 or s == seq[i - 1]:
            continue
        prev = seq[i - 1]
        direction = 1 if s > prev else -1
        if (prev % 12, c, direction) in licensed:
            continue
        if direction > 0 and c not in up:
            issues.append(
                GrammarIssue(i, "ascent", f"{SVARA_NAMES[c]} is not part of the āroh of {rg.name}")
            )
        elif direction < 0 and c not in down:
            issues.append(
                GrammarIssue(
                    i, "descent", f"{SVARA_NAMES[c]} is not part of the avroh of {rg.name}"
                )
            )

    total = sum(weights)
    share = [0.0] * 12
    for s, w in zip(seq, weights, strict=True):
        share[s % 12] += w
    if total > 0:
        share = [x / total for x in share]
    order = sorted(range(12), key=lambda k: (-share[k], k))
    present = [k for k in order if share[k] > 0]

    def rank(k: int) -> int:
        return present.index(k) + 1 if k in present else 0

    return RagaReport(
        raga=rg.id,
        notes=len(seq),
        issues=tuple(issues),
        class_share={SVARA_LETTERS[k]: round(share[k], 6) for k in present},
        vadi_share=round(share[rg.vadi], 6),
        samvadi_share=round(share[rg.samvadi], 6),
        vadi_rank=rank(rg.vadi),
        samvadi_rank=rank(rg.samvadi),
        pakad_occurrences=count_pakad(seq, rg),
    )


def _as_svaras(values: Sequence[object]) -> tuple[int, ...]:
    """Integer svaras only: non-integral, non-finite or non-numeric values are rejected."""
    out: list[int] = []
    for v in values:
        if isinstance(v, bool) or not isinstance(v, int | float | Fraction):
            raise TheoryError(f"svara must be an integer, got {v!r}")
        if isinstance(v, float) and not math.isfinite(v):
            raise TheoryError(f"svara must be an integer, got {v!r}")
        if v != int(v):
            raise TheoryError(f"svara must be an integer, got {v!r}")
        out.append(int(v))
    return tuple(out)


def _merge_repeats(classes: Sequence[int]) -> list[int]:
    out: list[int] = []
    for c in classes:
        if not out or out[-1] != c:
            out.append(c)
    return out


def count_pakad(svaras: Sequence[int], raga: str | Raga) -> int:
    """Occurrences of any pakaḍ phrase (class sequence, immediate repeats merged)."""
    rg = get_raga(raga)
    line = _merge_repeats([s % 12 for s in svaras])
    n = 0
    for phrase in rg.pakad:
        p = _merge_repeats([s % 12 for s in phrase])
        n += sum(1 for i in range(len(line) - len(p) + 1) if line[i : i + len(p)] == p)
    return n


def _svara_positions(t: Tuning) -> list[float]:
    """Cents of the 12 svara classes above Sā in the piece's tuning (12-step tunings only)."""
    key = tuning_key(t)
    if key not in SVARA_TUNINGS:
        raise RulesetScopeError(
            f"rag analysis needs a 12-step tuning ({sorted(SVARA_TUNINGS)}); this piece uses {key}"
        )
    if t.kind == "edo":
        return [100.0 * k for k in range(12)]
    if t.kind == "ratios":
        return [ratio_to_cents(as_fraction(x)) for x in t.steps]
    # Used as is, like `tuning.degree_frequency`: degree k sounds steps[k] cents above Sā.
    return [float(x) for x in t.steps]


def raga_grammar_from_track(
    ir: MusicIR, track: str, raga: str | Raga, *, tolerance_cents: float = 30.0
) -> dict[str, Any]:
    """Grammar check + emphasis statistics for a Music IR track's melodic line.

    Sā is the tuning's `tonic_hz` (the base of degree pitches `^n`). Each note is located at
    the nearest of the tuning's 12 svara positions; notes further than `tolerance_cents`
    from every position are reported as `off_grid` and left out (never snapped).
    `tolerance_cents` must be finite and in [0, 50): from 50 cents on, neighbouring 12-EDO
    positions would overlap and every note would be snapped.

    A piece that declares no `meta.style` is accepted; one that declares a style outside
    `HINDUSTANI_STYLES` is refused (`RulesetScopeError`).
    """
    if not (math.isfinite(tolerance_cents) and 0 <= tolerance_cents < 50):
        raise TheoryError(f"tolerance_cents must be finite and in [0, 50), got {tolerance_cents}")
    check_style_scope(ir, HINDUSTANI_STYLES, "rag grammar analysis")
    positions = _svara_positions(ir.tuning)
    sa = ir.tuning.tonic_hz
    line = ScoreView(ir).track(track).melodic_line()
    svaras: list[int] = []
    durs: list[float] = []
    off_grid: list[dict[str, Any]] = []
    for n in line:
        cents = 1200.0 * log2_ratio(n.freq, sa)
        octave = math.floor(cents / 1200.0 + 1e-9)
        within = cents - 1200.0 * octave
        best_k, best_d = 0, float("inf")
        for k, p in enumerate([*positions, 1200.0 + positions[0]]):
            if abs(within - p) < best_d:
                best_k, best_d = k, abs(within - p)
        if best_d > tolerance_cents:
            off_grid.append({"index": n.index, "start": n.start, "cents_above_sa": cents})
            continue
        svaras.append((octave + (1 if best_k == 12 else 0)) * 12 + best_k % 12)
        durs.append(n.dur)
    report = check_raga_sequence(svaras, raga, durs).to_dict()
    report.update(
        {
            "track": track,
            "svaras": format_svaras(svaras),
            "off_grid": off_grid,
            "tolerance_cents": tolerance_cents,
            "sa_hz": sa,
            "weights": "note duration in seconds",
        }
    )
    return report


# ------------------------------------------------------------------ tal
ClapKind = Literal["tali", "khali"]


@dataclass(frozen=True)
class Vibhag:
    length: int  # mātrās
    clap: ClapKind  # tālī (clap) or khālī (wave)
    label: str  # numeral as notated: x (sam), 2, 3, 0 (khālī) ...


@dataclass(frozen=True)
class Tala:
    id: str
    name: str
    vibhags: tuple[Vibhag, ...]

    @property
    def matras(self) -> int:
        return sum(v.length for v in self.vibhags)

    @property
    def grouping(self) -> tuple[int, ...]:
        return tuple(v.length for v in self.vibhags)

    @property
    def vibhag_starts(self) -> tuple[int, ...]:
        """1-based mātrā numbers on which each vibhāg begins (the first is sam = 1)."""
        starts, m = [], 1
        for v in self.vibhags:
            starts.append(m)
            m += v.length
        return tuple(starts)

    @property
    def khali_matras(self) -> tuple[int, ...]:
        return tuple(
            s for s, v in zip(self.vibhag_starts, self.vibhags, strict=True) if v.clap == "khali"
        )

    @property
    def tali_matras(self) -> tuple[int, ...]:
        return tuple(
            s for s, v in zip(self.vibhag_starts, self.vibhags, strict=True) if v.clap == "tali"
        )

    def vibhag_of(self, matra: int) -> int:
        """0-based vibhāg index containing 1-based mātrā `matra` (1..matras)."""
        if not 1 <= matra <= self.matras:
            raise TheoryError(f"mātrā {matra} outside 1..{self.matras} of {self.name}")
        for i, s in enumerate(self.vibhag_starts):
            if matra < s + self.vibhags[i].length:
                return i
        raise AssertionError("unreachable")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "matras": self.matras,
            "grouping": list(self.grouping),
            "vibhag_starts": list(self.vibhag_starts),
            "claps": [v.clap for v in self.vibhags],
            "labels": [v.label for v in self.vibhags],
        }


def _tala(id: str, name: str, spec: Sequence[tuple[int, ClapKind, str]]) -> Tala:
    return Tala(id, name, tuple(Vibhag(n, c, lab) for n, c, lab in spec))


TALAS: dict[str, Tala] = {
    t.id: t
    for t in (
        _tala(
            "tintal",
            "Tīntāl",
            [(4, "tali", "x"), (4, "tali", "2"), (4, "khali", "0"), (4, "tali", "3")],
        ),
        _tala(
            "ektal",
            "Ektāl",
            [
                (2, "tali", "x"),
                (2, "khali", "0"),
                (2, "tali", "2"),
                (2, "khali", "0"),
                (2, "tali", "3"),
                (2, "tali", "4"),
            ],
        ),
        _tala(
            "jhaptal",
            "Jhaptāl",
            [(2, "tali", "x"), (3, "tali", "2"), (2, "khali", "0"), (3, "tali", "3")],
        ),
        # Sam of rūpak is shown with a wave (khālī): "x/0" (Srinivasamurthy et al. 2017,
        # Table 2(D); Clarke 2024, §1.4).
        _tala("rupak", "Rūpak tāl", [(3, "khali", "x/0"), (2, "tali", "1"), (2, "tali", "2")]),
    )
}
_TALA_ALIASES = {"teental": "tintal", "tin_tal": "tintal", "trital": "tintal", "rupaktal": "rupak"}


def get_tala(tala: str | Tala) -> Tala:
    if isinstance(tala, Tala):
        return tala
    key = (
        tala.strip()
        .lower()
        .replace("ī", "i")
        .replace("ā", "a")
        .replace("ū", "u")
        .replace(" ", "_")
        .removesuffix("_tal")
    )
    key = _TALA_ALIASES.get(key, key)
    if key not in TALAS:
        raise TheoryError(f"unknown tāl {shorten(repr(tala))}; known: {sorted(TALAS)}")
    return TALAS[key]


@dataclass(frozen=True)
class TalaPosition:
    onset: Fraction  # mātrās from sam of the first cycle
    cycle: int  # 0-based āvartan
    matra: int  # 1-based mātrā within the cycle
    offset: Fraction  # fraction of a mātrā after that mātrā's start (0 = on the beat)
    vibhag: int  # 0-based vibhāg index
    label: str  # the vibhāg's numeral (x, 2, 0, ...)
    on_sam: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "onset": str(self.onset),
            "cycle": self.cycle,
            "matra": self.matra,
            "offset": str(self.offset),
            "vibhag": self.vibhag,
            "label": self.label,
            "on_sam": self.on_sam,
        }


@dataclass(frozen=True)
class TalaReport:
    tala: str
    total_matras: Fraction
    cycles: Fraction
    positions: tuple[TalaPosition, ...]
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        return {
            "tala": self.tala,
            "ok": self.ok,
            "total_matras": str(self.total_matras),
            "cycles": str(self.cycles),
            "onsets_on_sam": sum(p.on_sam for p in self.positions),
            "positions": [p.to_dict() for p in self.positions],
            "problems": list(self.problems),
        }


def _locate(tala: Tala, onset: Fraction) -> TalaPosition:
    cycle, within = divmod(onset, tala.matras)
    whole = math.floor(within)
    matra = int(whole) + 1
    vi = tala.vibhag_of(matra)
    return TalaPosition(
        onset=onset,
        cycle=int(cycle),
        matra=matra,
        offset=Fraction(within) - whole,
        vibhag=vi,
        label=tala.vibhags[vi].label,
        on_sam=within == 0,
    )


def validate_tala_rhythm(
    durations: Sequence[object],
    tala: str | Tala,
    *,
    start_matra: int = 1,
    complete_cycles: bool = True,
    end_on_sam: bool = False,
) -> TalaReport:
    """Place a rhythm (durations in mātrās; ints, Fractions, "3/2" strings or floats via their
    decimal repr) on a tāl cycle starting at mātrā `start_matra`.

    Problems reported: non-positive durations; with `complete_cycles`, a rhythm that does not
    fill a whole number of cycles from its start; with `end_on_sam`, a rhythm whose end does
    not fall on a sam (the usual landing point of a tihāī or a mukhṛā is sam, but this is a
    choice of the caller, not a rule of every phrase).
    """
    t = get_tala(tala)
    if not 1 <= start_matra <= t.matras:
        raise TheoryError(f"start_matra must be in 1..{t.matras}")
    problems: list[str] = []
    durs: list[Fraction] = []
    for i, d in enumerate(durations):
        try:
            f = as_fraction(d)
        except (ValueError, ZeroDivisionError, TypeError):
            problems.append(f"duration {i} ({d!r}) is not a positive number of mātrās")
            continue
        durs.append(f)
    start = Fraction(start_matra - 1)
    positions, cursor = [], start
    for d in durs:
        positions.append(_locate(t, cursor))
        cursor += d
    total = cursor - start
    cycles = total / t.matras
    if complete_cycles and cycles.denominator != 1:
        problems.append(
            f"{total} mātrās is not a whole number of {t.name} cycles ({t.matras} mātrās each)"
        )
    if end_on_sam and cursor % t.matras != 0:
        problems.append(f"the rhythm ends at mātrā {_locate(t, cursor).matra}, not on sam")
    return TalaReport(t.id, total, cycles, tuple(positions), tuple(problems))


def _exact(x: float) -> Fraction:
    """A float beat position as an exact Fraction through its decimal repr (0 allowed)."""
    return Fraction(repr(float(x)))


def tala_check_track(
    ir: MusicIR, track: str, tala: str | Tala, *, sam_beat: float = 0.0, matra_beats: float = 1.0
) -> dict[str, Any]:
    """Locate the onsets of a Music IR track on a tāl cycle.

    One mātrā = `matra_beats` beats of the piece; sam of the first cycle is at `sam_beat`.
    Onsets come from each note's source beat (kept by the compiler); a note without a source
    beat is reported in `problems`. Reported: per onset (cycle, mātrā, offset, vibhāg) and
    the number of onsets per vibhāg label; onsets before `sam_beat` are reported as problems.

    A piece that declares no `meta.style` is accepted; one that declares a style outside
    `HINDUSTANI_STYLES` is refused (`RulesetScopeError`).
    """
    check_style_scope(ir, HINDUSTANI_STYLES, "tāl analysis")
    t = get_tala(tala)
    if not (matra_beats > 0 and math.isfinite(matra_beats)):
        raise TheoryError("matra_beats must be a positive number")
    if not math.isfinite(sam_beat):
        raise TheoryError(f"sam_beat must be a finite number, got {sam_beat}")
    problems: list[str] = []
    positions: list[TalaPosition] = []
    for n in ScoreView(ir).track(track).melodic_line():
        if n.beat is None:
            problems.append(f"note {n.index} has no source beat")
            continue
        onset = (_exact(n.beat) - _exact(sam_beat)) / _exact(matra_beats)
        if onset < 0:
            problems.append(f"note {n.index} starts before sam")
            continue
        positions.append(_locate(t, onset))
    per_label: dict[str, int] = {}
    for p in positions:
        per_label[p.label] = per_label.get(p.label, 0) + 1
    return {
        "track": track,
        "tala": t.to_dict(),
        "onsets": len(positions),
        "onsets_on_sam": sum(p.on_sam for p in positions),
        "onsets_on_matra": sum(p.offset == 0 for p in positions),
        "per_vibhag_label": per_label,
        "positions": [p.to_dict() for p in positions],
        "problems": problems,
    }
