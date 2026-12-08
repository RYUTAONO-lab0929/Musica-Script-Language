"""Language/IR size limits (#78, follow-up to #70): name length (MS209), repeated
diagnostics from sections played many times, and the IR-wide audio `cuts:` budget (MS298)."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from musicascript.lang.compiler import (
    MAX_NAME_LEN,
    MAX_SLICE_TIMES,
    check_source,
    compile_source,
)
from musicascript.lang.diagnostics import MusicaError

SAMPLER = 'instrument s = sampler(asset: "audio_00000000000000000001")'


def _codes(src: str) -> list[str]:
    return [d.code for d in check_source(src)]


def _cuts(n: int) -> str:
    return ", ".join(f"{(i + 1) * 0.0001:.4f}" for i in range(n))


# ---------------------------------------------------------------- 1. name length (MS209)
def _named(section: str, part: str = "p") -> str:
    return (
        f'piece "x" {{ instrument i = synth.sine() part {part} on i {{ }} '
        f"section {section} {{ {part} {{ at 0s: seq [C4:1b] }} }} form [{section} * 3] }}"
    )


def test_section_name_at_the_limit_compiles() -> None:
    name = "S" * MAX_NAME_LEN
    ir, _ = compile_source(_named(name))
    assert [s.name for s in ir.form] == [name] * 3


def test_long_section_name_is_rejected_without_echoing_it() -> None:
    name = "S" * 100_000
    diags = check_source(_named(name))
    errors = [d for d in diags if d.severity == "error"]
    assert [d.code for d in errors] == ["MS209"]
    assert "100000 characters" in errors[0].message
    assert len(errors[0].message) < 200  # the name itself is not copied into the message


def test_long_part_name_is_rejected() -> None:
    assert "MS209" in _codes(_named("A", part="p" * (MAX_NAME_LEN + 1)))


# ---------------------------------------------------------------- 2. repeated diagnostics
def _flood(repeat: int, times: int, audio: str) -> str:
    return (
        f'piece "x" {{ tempo 1000 {SAMPLER} instrument t = synth.sine() '
        "part p on s { } part q on t { } "
        f"section A {{ p {{ repeat {repeat} every 1ms from 0s: {audio} }} "
        "q { at 0s: seq [C4:1s] } } "
        f"form [A * {times}] }}"
    )


def test_invalid_audio_in_repeated_section_is_reported_once() -> None:
    # the #78 reproducer at a smaller scale: one error, not repeat x times errors
    src = _flood(200, 25, f"audio(slice: 0, cuts: [{_cuts(4200)}], dur: 1ms)")
    diags = check_source(src)
    assert [d.code for d in diags] == ["MS292"]


def test_warning_in_repeated_section_is_reported_once_and_events_are_kept() -> None:
    # MS297 (bare ratio) and MS296 (2 ms default fades longer than half of 1 ms), once each
    ir, diags = compile_source(_flood(50, 4, "audio(pitch: 3, dur: 1ms)"))
    assert [d.code for d in diags] == ["MS297", "MS296"]
    assert len(ir.tracks[0].events) == 50 * 4


def test_bad_audio_let_used_on_two_instruments_still_fails() -> None:
    # the same call site is checked per part instrument; a duplicate error (deduplicated
    # in the diagnostics) must still stop the second event from being compiled
    src = (
        f'piece "x" {{ {SAMPLER} instrument s2 = sampler(asset: "audio_00000000000000000002") '
        "let hit = audio(dur: 1s, stretch: 100) "
        "part a on s { at 0s: hit } part b on s2 { at 0s: hit } }"
    )
    with pytest.raises(MusicaError) as ei:
        compile_source(src)
    # MS302: neither part got an event
    assert [d.code for d in ei.value.diagnostics] == ["MS290", "MS302"]


def test_identical_note_errors_in_repeated_section_are_reported_once() -> None:
    src = (
        'piece "x" { instrument i = synth.sine() part p on i { } '
        "section A { p { at 0s: seq [C4:1b] vel 2 } } form [A * 100] }"
    )
    assert _codes(src) == ["MS270"]


# ---------------------------------------------------------------- 3. cuts budget (MS298)
def _sliced(events: int, cuts: int) -> str:
    return (
        f'piece "x" {{ {SAMPLER} part p on s {{ repeat {events} every 1s from 0s: '
        f"audio(slice: 0, cuts: [{_cuts(cuts)}], dur: 0.5s) }} }}"
    )


def test_cuts_up_to_the_budget_compile() -> None:
    per_event = 4095  # the IR maximum for one list (MAX_SLICES - 1)
    events = MAX_SLICE_TIMES // per_event
    ir, _ = compile_source(_sliced(events, per_event))
    assert sum(len(e.slice.times) for e in ir.tracks[0].events) <= MAX_SLICE_TIMES  # type: ignore[union-attr]


def test_cuts_over_the_budget_are_rejected() -> None:
    per_event = 4095
    events = MAX_SLICE_TIMES // per_event + 1
    assert _codes(_sliced(events, per_event)) == ["MS298"]


def test_issue_78_reproducer_200_events_of_3999_cuts_is_rejected() -> None:
    assert _codes(_sliced(200, 3999)) == ["MS298"]


# ---------------------------------------------------------------- properties
@settings(max_examples=25, deadline=None)
@given(st.integers(1, 40), st.integers(1, 30))
def test_one_diagnostic_per_bad_audio_site_however_often_it_plays(r: int, k: int) -> None:
    src = _flood(r, k, "audio(slice: 0, cuts: [0.5, 0.2], dur: 1ms)")
    assert _codes(src) == ["MS292"]


@settings(max_examples=25, deadline=None)
@given(st.integers(1, 3 * MAX_NAME_LEN))
def test_name_limit_is_exact(n: int) -> None:
    codes = _codes(_named("S" * n))
    assert ("MS209" in codes) == (n > MAX_NAME_LEN)
    assert codes in ([], ["MS209"])
