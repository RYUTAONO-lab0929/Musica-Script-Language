import pytest

from musicascript.ir.models import MusicIR, NoteEvent, SynthEvent
from musicascript.lang.compiler import TempoMap, check_source, compile_source
from musicascript.lang.diagnostics import MusicaError

BASE = 'piece "t" {{ {decl} instrument s = synth.sine() part p on s {{ {body} }} }}'


def comp(body: str, decl: str = "tempo 120") -> MusicIR:
    return compile_source(BASE.format(decl=decl, body=body))[0]


def notes(ir: MusicIR) -> list[NoteEvent]:
    return [e for t in ir.tracks for e in t.events if isinstance(e, NoteEvent)]


def test_beats_to_seconds_constant_tempo() -> None:
    ir = comp("at 2b: seq [A4:1b, C5:2b]")
    n = notes(ir)
    assert n[0].start == pytest.approx(1.0) and n[0].dur == pytest.approx(0.5)
    assert n[1].start == pytest.approx(1.5) and n[1].dur == pytest.approx(1.0)
    assert n[0].freq == pytest.approx(440.0)
    assert n[0].source.beat == pytest.approx(2.0)


def test_metric_and_absolute_time_mix() -> None:
    ir = comp("at 1s: seq [A4:500ms, A4:1b]")
    n = notes(ir)
    assert n[1].start == pytest.approx(1.5) and n[1].dur == pytest.approx(0.5)


def test_tempo_ramp_roundtrip() -> None:
    tm = TempoMap(60, 120, 8)
    for b in (0, 1, 3.5, 8, 12):
        assert tm.beats(tm.seconds(b)) == pytest.approx(b)
    # accelerando: 8 beats take less than 8 s but more than 4 s
    assert 4 < tm.seconds(8) < 8


def test_microtones_and_hz() -> None:
    ir = comp("at 0s: seq [A4+50c:1b, 300hz:1b]")
    n = notes(ir)
    assert n[0].freq == pytest.approx(440 * 2 ** (50 / 1200))
    assert n[1].freq == 300


def test_edo_tuning_19() -> None:
    ir = comp("at 0s: seq [A4:1b, ^1:1b]", decl="tempo 60 tuning edo(19, a4: 432hz)")
    n = notes(ir)
    assert n[0].freq == pytest.approx(432)
    assert ir.tuning.divisions == 19


def test_just_intonation_ratios() -> None:
    decl = (
        "tuning ratios([1, 1.0667, 1.125, 1.2, 1.25, 1.3333, 1.40625, 1.5, 1.6, 1.6667, 1.8, 1.875],"
        " a4: 440hz)"
    )
    ir = comp("at 0s: seq [C4:1b, G4:1b, A4:1b]", decl=decl)
    c4, g4, a4 = (e.freq for e in notes(ir))
    assert a4 == pytest.approx(440)
    assert g4 / c4 == pytest.approx(1.5)


def test_degree_pitch_non_12_scale() -> None:
    decl = "tuning cents([0, 90, 204, 294, 408, 498, 588, 702, 792], tonic: 240hz)"
    ir = comp("at 0s: seq [^0:1b, ^7:1b, ^9:1b]", decl=decl)
    f = [e.freq for e in notes(ir)]
    assert f[0] == pytest.approx(240)
    assert f[1] == pytest.approx(240 * 2 ** (702 / 1200))
    assert f[2] == pytest.approx(480)


def test_note_names_rejected_for_non_12_scale() -> None:
    with pytest.raises(MusicaError) as e:
        comp("at 0s: seq [C4:1b]", decl="tuning cents([0, 240, 480, 720, 960])")
    assert any(d.code == "MS242" for d in e.value.diagnostics)


def test_transforms() -> None:
    src = (
        'piece "t" { tempo 60 let m = seq [C4:1b, E4:2b] instrument s = synth.sine() '
        "part p on s { at 0b: concat(transpose(m, 12st), retrograde(m), invert(m, E4), augment(m, 2)) } }"
    )
    n = notes(compile_source(src)[0])
    c4 = 261.6255653
    e4 = 329.6275569
    assert n[0].freq == pytest.approx(2 * c4)
    assert n[2].freq == pytest.approx(e4) and n[3].freq == pytest.approx(c4)
    assert n[4].freq == pytest.approx(e4 * e4 / c4)  # inversion around E4
    assert n[7].dur == pytest.approx(4.0)


def test_chords_and_repeat() -> None:
    ir = comp("repeat 3 every 1b from 0b: chord [C4, E4, G4]:1b")
    n = notes(ir)
    assert len(n) == 9
    assert sorted({e.start for e in n}) == pytest.approx([0, 0.5, 1.0])


def test_tone_is_not_a_note() -> None:
    ir = comp("at 0s: tone 2s")
    ev = ir.tracks[0].events[0]
    assert isinstance(ev, SynthEvent) and ev.freq is None and ev.dur == 2


def test_controls_and_ranges() -> None:
    ir = comp("at 0s: tone 2s gain: curve(0s: -60dB, 1s: -6dB) interp exp pan: 0.5")
    c = {c.target: c for c in ir.tracks[0].controls}
    assert c["gain"].points == [(0.0, -60.0), (1.0, -6.0)] and c["gain"].interp == "exp"
    assert c["pan"].points == [(0.0, 0.5)]
    diags = check_source(BASE.format(decl="", body="at 0s: tone 1s pan: 3"))
    assert any(d.code == "MS284" for d in diags)


@pytest.mark.parametrize(
    "src,code",
    [
        ('piece "x" { instrument s = synth.sine() part p on nope { at 0s: tone 1s } }', "MS202"),
        (
            'piece "x" { instrument s = synth.sine() part p on s -> nobus { at 0s: tone 1s } }',
            "MS203",
        ),
        ('piece "x" { instrument s = synth.foo() part p on s { at 0s: tone 1s } }', "MS220"),
        ('piece "x" { instrument s = synth.fm(rate: 2) part p on s { at 0s: tone 1s } }', "MS222"),
        (
            'piece "x" { instrument s = synth.fm(index: 900) part p on s { at 0s: tone 1s } }',
            "MS226",
        ),
        ('piece "x" { instrument s = synth.sine() part p on s { at 0s: missing } }', "MS250"),
        ('piece "x" { instrument s = synth.sine() part p on s { at 0s: seq [C4:2hz] } }', "MS231"),
        ('piece "x" { }', "MS302"),
        (
            'piece "x" { length 2000s instrument s = synth.sine() part p on s { at 0s: tone 1s } }',
            "MS902",
        ),
        (
            'piece "x" { let a = b let b = a instrument s = synth.sine() part p on s { at 0s: a } }',
            "MS903",
        ),
    ],
)
def test_semantic_errors(src: str, code: str) -> None:
    codes = [d.code for d in check_source(src)]
    assert code in codes, codes


def test_errors_carry_hints() -> None:
    diags = check_source(
        'piece "x" { instrument s = synth.fm(rate: 2) part p on s { at 0s: tone 1s } }'
    )
    assert diags[0].hint and "ratio" in diags[0].hint


def test_length_warning_truncates() -> None:
    _, diags = compile_source(BASE.format(decl="length 1s", body="at 0s: tone 3s"))
    assert [d.code for d in diags] == ["MS301"]


def test_deterministic_compile(hello_src: str) -> None:
    assert compile_source(hello_src)[0].to_json() == compile_source(hello_src)[0].to_json()


# ---------------------------------------------------------------- #137: meter values (MS215)
@pytest.mark.parametrize(
    ("meter", "messages"),
    [
        ("0/4", ["meter count 0 must be a whole number in 1..255"]),
        ("3/0", ["meter unit 0 must be a whole number in 1..255"]),
        ("-3/4", ["meter count -3 must be a whole number in 1..255"]),
        ("3/-4", ["meter unit -4 must be a whole number in 1..255"]),
        ("256/4", ["meter count 256 must be a whole number in 1..255"]),
        ("4/100000000000", ["meter unit 1e+11 must be a whole number in 1..255"]),
        ("3.5/4", ["meter count 3.5 must be a whole number in 1..255"]),
        (
            "0/0.5",
            [
                "meter count 0 must be a whole number in 1..255",
                "meter unit 0.5 must be a whole number in 1..255",
            ],
        ),
    ],
)
def test_meter_out_of_range_is_ms215(meter: str, messages: list[str]) -> None:
    diags = check_source(BASE.format(decl=f"meter {meter}", body="at 0s: tone 1s"))
    ms215 = [d for d in diags if d.code == "MS215"]
    assert [d.message for d in ms215] == messages
    assert all(d.severity == "error" and d.line == 1 and d.hint for d in ms215)


@pytest.mark.parametrize(
    ("meter", "want"),
    [("1/1", (1, 1)), ("255/255", (255, 255)), ("4.0/4", (4, 4)), ("4/3", (4, 3)), ("7/8", (7, 8))],
)
def test_meter_in_range_compiles(meter: str, want: tuple[int, int]) -> None:
    """Whole numbers 1..255; the unit need not be a power of two (irrational meters)."""
    ir, diags = compile_source(BASE.format(decl=f"meter {meter}", body="at 0s: tone 1s"))
    assert ir.meter == want and not diags
