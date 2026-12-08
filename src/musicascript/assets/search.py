"""Natural-language sample search over measured descriptors (no embeddings, no ML).

A query is split into words; each known word (see `VOCABULARY`, documented in
`docs/SAMPLE_ANALYSIS.md`) maps to one or more *rules* on measured descriptors. A rule is a
range [lo, hi] with a linear soft margin: membership is 1 inside the range and falls to 0 at
`soft` outside it (in octaves for log-frequency rules). A term's score is the weighted mean
of its rules' memberships; `not X` / `no X` / `without X` uses 1 - score. A sample's score is
the mean over the query's known terms. Every result carries the measured values behind it.

Unknown words are reported back (`unknown_terms`), never guessed. Descriptor values that
are missing (e.g. no decay within the analysed span) use the rule's `missing` membership.
"""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .analysis import analysed_assets

MATCH_THRESHOLD = 0.5  # a rule with membership >= this is listed as "matched"


@dataclass(frozen=True)
class Rule:
    descriptor: str
    lo: float | None = None
    hi: float | None = None
    soft: float = 0.0
    log: bool = False  # compare log2(values); `soft` is then in octaves
    weight: float = 1.0
    missing: float = 0.0  # membership when the descriptor is None / absent

    def membership(self, value: Any) -> float | None:
        if value is None or isinstance(value, bool) or not isinstance(value, int | float):
            return None
        v, lo, hi = float(value), self.lo, self.hi
        if self.log:
            if v <= 0:
                return None
            v = math.log2(v)
            lo = math.log2(lo) if lo is not None else None
            hi = math.log2(hi) if hi is not None else None
        dist = 0.0
        if lo is not None and v < lo:
            dist = lo - v
        elif hi is not None and v > hi:
            dist = v - hi
        if dist == 0.0:
            return 1.0
        return max(0.0, 1.0 - dist / self.soft) if self.soft > 0 else 0.0

    def describe(self) -> str:
        unit = _UNITS.get(self.descriptor, "")
        if self.lo is not None and self.hi is not None:
            return f"{self.lo:g}..{self.hi:g}{unit}"
        if self.lo is not None:
            return f">= {self.lo:g}{unit}"
        return f"<= {self.hi:g}{unit}"


@dataclass(frozen=True)
class Term:
    name: str
    meaning: str
    rules: tuple[Rule, ...]
    aliases: tuple[str, ...] = field(default_factory=tuple)


_UNITS = {
    "spectral_centroid_hz": " Hz",
    "spectral_rolloff_hz": " Hz",
    "attack_s": " s",
    "decay_s": " s",
    "duration_s": " s",
    "onset_rate_hz": " /s",
    "rms_dbfs": " dBFS",
    "peak_dbfs": " dBFS",
    "dynamic_range_db": " dB",
}

C, R = "spectral_centroid_hz", "spectral_rolloff_hz"
FLAT, HARM, INH = "spectral_flatness", "harmonicity", "inharmonicity"
SUS, ONS, TEMPO = "sustain_ratio", "onset_rate_hz", "tempo_confidence"

_TERMS: tuple[Term, ...] = (
    Term(
        "dark",
        "little high-frequency energy",
        (Rule(C, hi=800, soft=1.0, log=True), Rule(R, hi=2000, soft=1.0, log=True, weight=0.5)),
        ("dull", "murky", "muffled"),
    ),
    Term(
        "bright",
        "strong high-frequency energy",
        (Rule(C, lo=3000, soft=1.0, log=True), Rule(R, lo=6000, soft=1.0, log=True, weight=0.5)),
        ("brilliant", "crisp", "airy"),
    ),
    Term("warm", "energy centred in the low mids", (Rule(C, 250, 1200, soft=0.5, log=True),)),
    Term("deep", "energy centred very low", (Rule(C, hi=300, soft=1.0, log=True),), ("bass",)),
    Term("high", "energy centred very high", (Rule(C, lo=4000, soft=1.0, log=True),)),
    Term(
        "sustained",
        "level stays near its maximum, few new onsets",
        (Rule(SUS, lo=0.7, soft=0.3), Rule(ONS, hi=1.0, soft=1.0, weight=0.5)),
        ("sustain", "sustaining", "held", "pad", "drone", "steady"),
    ),
    Term(
        "percussive",
        "fast attack, short sustain",
        (
            Rule("attack_s", hi=0.01, soft=0.03),
            Rule(SUS, hi=0.35, soft=0.25),
            Rule("decay_s", hi=1.5, soft=1.0, weight=0.5),
        ),
        ("punchy", "hit", "struck", "plucked"),
    ),
    Term(
        "granular",
        "noise-like fine-grained texture (flat spectrum, not periodic)",
        (Rule(FLAT, lo=0.3, soft=0.2), Rule(HARM, hi=0.5, soft=0.25)),
        ("grainy", "grain", "grains"),
    ),
    Term(
        "noisy",
        "flat, noise-like spectrum, not periodic",
        (Rule(FLAT, lo=0.4, soft=0.2), Rule(HARM, hi=0.4, soft=0.25)),
        ("noise", "hiss", "hissy", "breathy"),
    ),
    Term(
        "tonal",
        "periodic with a clear pitch",
        (
            Rule(HARM, lo=0.8, soft=0.2),
            Rule("pitch_confidence", lo=0.5, soft=0.3),
            Rule(FLAT, hi=0.1, soft=0.2, weight=0.5),
        ),
        ("pitched", "melodic"),
    ),
    Term(
        "harmonic",
        "partials on an integer series",
        (Rule(INH, hi=0.15, soft=0.15), Rule(FLAT, hi=0.1, soft=0.2, weight=0.5)),
    ),
    Term(
        "metallic",
        "sparse partials off the harmonic series (bell/plate/bar-like)",
        (Rule(INH, lo=0.35, soft=0.2), Rule(FLAT, hi=0.1, soft=0.15)),
        ("metal", "bell", "bell-like", "clangy", "inharmonic"),
    ),
    Term(
        "soft",
        "gentle attack and moderate level",
        (Rule("attack_s", lo=0.03, soft=0.03), Rule("peak_dbfs", hi=-12, soft=6, weight=0.5)),
        ("gentle", "delicate", "fragile", "smooth"),
    ),
    Term(
        "resonant",
        "sparse spectrum that rings on (or decays slowly)",
        (Rule(FLAT, hi=0.1, soft=0.15), Rule("decay_s", lo=0.5, soft=0.4, missing=1.0)),
        ("resonance", "ringing", "ring"),
    ),
    Term("loud", "high level", (Rule("rms_dbfs", lo=-18, soft=6),)),
    Term("quiet", "low level", (Rule("rms_dbfs", hi=-30, soft=6),)),
    Term(
        "rain-like",
        "many irregular noisy onsets",
        (Rule(ONS, lo=5.0, soft=3.0), Rule(TEMPO, hi=0.3, soft=0.2), Rule(FLAT, lo=0.3, soft=0.2)),
        ("rain", "rainy", "crackle", "crackling", "dripping"),
    ),
    Term(
        "non-periodic",
        "neither a steady pulse nor a periodic waveform",
        (Rule(TEMPO, hi=0.3, soft=0.2), Rule(HARM, hi=0.5, soft=0.25)),
        ("aperiodic", "irregular", "nonperiodic", "chaotic"),
    ),
    Term(
        "rhythmic",
        "regular onsets with a measurable tempo",
        (Rule(TEMPO, lo=0.5, soft=0.25), Rule(ONS, lo=1.0, soft=0.75)),
        ("beat", "pulse", "pulsing", "loop", "groove"),
    ),
    Term(
        "clicky",
        "very short noisy transients",
        (Rule("attack_s", hi=0.005, soft=0.02), Rule(SUS, hi=0.3, soft=0.2), Rule(FLAT, lo=0.3)),
        ("click", "clicks", "transient", "transients", "ticking"),
    ),
    Term(
        "texture",
        "sustained, unpitched material",
        (Rule("pitch_confidence", hi=0.5, soft=0.3), Rule(SUS, lo=0.5, soft=0.3)),
        ("textural", "texture-like", "atmosphere", "ambience"),
    ),
    Term("short", "short sample", (Rule("duration_s", hi=1.0, soft=1.0),)),
    Term("long", "long sample", (Rule("duration_s", lo=4.0, soft=2.0),)),
    Term("dynamic", "large level changes", (Rule("dynamic_range_db", lo=20, soft=10),)),
)

VOCABULARY: dict[str, Term] = {t.name: t for t in _TERMS}
_LOOKUP: dict[str, Term] = {}
for _t in _TERMS:
    for _w in (_t.name, *_t.aliases):
        assert _w not in _LOOKUP, f"duplicate vocabulary word {_w}"
        _LOOKUP[_w] = _t

STOPWORDS = frozenset(
    "a an the and but or with of very quite slightly rather somewhat sound sounds sample "
    "samples something some kind sort type that is in on for like".split()
)
NEGATIONS = frozenset({"not", "no", "without", "non"})
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_QUERY_CHARS = 200


@dataclass
class ParsedQuery:
    terms: list[tuple[Term, bool]]  # (term, negated)
    unknown: list[str]


def parse_query(query: str) -> ParsedQuery:
    words = _TOKEN_RE.findall(query[:MAX_QUERY_CHARS].casefold())
    terms: list[tuple[Term, bool]] = []
    unknown: list[str] = []
    negation: str | None = None  # pending negation word, applies to the next known term only
    i = 0
    while i < len(words):
        w = words[i]
        nxt = words[i + 1] if i + 1 < len(words) else None
        # two-word forms: "rain like" -> "rain-like", "non periodic" -> "non-periodic"
        if nxt is not None and f"{w}-{nxt}" in _LOOKUP:
            w, i = f"{w}-{nxt}", i + 1
        i += 1
        if w in NEGATIONS:
            if negation is not None:  # "not not x": the first one is dangling
                unknown.append(negation)
            negation = w
            continue
        term = _LOOKUP.get(w)
        if term is None and w.endswith("-like"):
            term = _LOOKUP.get(w[: -len("-like")])
        if term is None:
            if w in STOPWORDS:
                continue  # "not very bright" still negates "bright"
            unknown.append(w)
            if negation is not None:  # "not piano bright": the negation went to "piano"
                negation = None
            continue
        if all(t.name != term.name for t, _ in terms):
            terms.append((term, negation is not None))
        negation = None
    if negation is not None:  # trailing negation with nothing to negate
        unknown.append(negation)
    return ParsedQuery(terms, unknown)


def _score_term(term: Term, negated: bool, feats: dict[str, Any]) -> dict[str, Any]:
    total_w, acc, evidence = 0.0, 0.0, []
    for rule in term.rules:
        value = feats.get(rule.descriptor)
        m = rule.membership(value)
        measured = m is not None
        if m is None:
            m = rule.missing
        total_w += rule.weight
        acc += rule.weight * m
        cond = rule.describe()
        evidence.append(
            {
                "descriptor": rule.descriptor,
                "value": value if measured else None,
                "condition": f"not ({cond})" if negated else cond,
                "membership": round(1.0 - m if negated else m, 3),
                # a value that was not measured never counts as matched evidence (it may
                # still contribute its `missing` membership to the score)
                "matched": measured and ((m >= MATCH_THRESHOLD) != negated),
            }
        )
    score = acc / total_w if total_w else 0.0
    if negated:
        score = 1.0 - score
    return {
        "term": term.name,
        "negated": negated,
        "score": round(score, 3),
        "evidence": evidence,
    }


def score_features(parsed: ParsedQuery, feats: dict[str, Any]) -> tuple[float, list[Any]]:
    per_term = [_score_term(t, neg, feats) for t, neg in parsed.terms]
    if not per_term:
        return 0.0, []
    return sum(p["score"] for p in per_term) / len(per_term), per_term


def explain(per_term: list[dict[str, Any]]) -> str:
    """One line: which measured descriptors matched (+) or did not (-) for each term."""
    parts = []
    for p in per_term:
        bits = []
        for e in p["evidence"]:
            v = e["value"]
            shown = "n/a" if v is None else (f"{v:g}" if isinstance(v, int | float) else str(v))
            sign = "+" if e["matched"] else "-"
            bits.append(f"{sign}{e['descriptor']}={shown} ({e['condition']})")
        name = f"not {p['term']}" if p["negated"] else p["term"]
        parts.append(f"{name} {p['score']:.2f}: " + ", ".join(bits))
    return "; ".join(parts)


def search(con: sqlite3.Connection, query: str, limit: int = 10) -> dict[str, Any]:
    """Rank analysed audio assets for `query`. Results contain ids, names and measured
    descriptors only (no paths)."""
    parsed = parse_query(query)
    out: dict[str, Any] = {
        "query": query[:MAX_QUERY_CHARS],
        "terms": [("not " if neg else "") + t.name for t, neg in parsed.terms],
        "unknown_terms": parsed.unknown,
        # share of the query's content words that the vocabulary understood
        "coverage": round(len(parsed.terms) / max(1, len(parsed.terms) + len(parsed.unknown)), 3),
        "results": [],
    }
    if not parsed.terms:
        return out
    scored = []
    for asset, feats in analysed_assets(con):
        if feats.get("silent"):
            continue
        score, per_term = score_features(parsed, feats)
        scored.append((score, asset, per_term))
    scored.sort(key=lambda s: (-s[0], s[1]["name"], s[1]["id"]))
    out["results"] = [
        {
            "id": asset["id"],
            "name": asset["name"],
            "score": round(score, 3),
            "matched": [e["descriptor"] for p in per_term for e in p["evidence"] if e["matched"]],
            "explanation": explain(per_term),
            "terms": per_term,
        }
        for score, asset, per_term in scored[: max(1, limit)]
        if score > 0
    ]
    return out
