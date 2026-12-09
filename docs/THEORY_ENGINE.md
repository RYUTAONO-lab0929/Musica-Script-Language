# Theory Engine (MS-030 core)

`musicascript.theory` validates Music IR against switchable, *scoped* rulesets and returns
JSON reports for the AI agent (Compose → Compile → **Validate** → Render → Analyze → Revise).
It depends only on `musicascript.ir` and `musicascript.tuning` — never on `lang` or `runtime`.

## Rule model

| Concept | Fields |
|---|---|
| `Rule` | `id` (namespaced by ruleset), `ruleset`, `kind`, `description`, `check(view) -> list[Violation]`, optional `scope` style tags (enforced: a rule whose tags exclude the piece's declared `meta.style` is skipped and reported with `applied: false`) |
| `Violation` | `rule`, `kind`, `severity`, `location`, `related` locations, `reason`, `fix_candidates`, `excepted` |
| `Location` | `track`, `event_index` (index into the IR track's `events`), `time` (s), `beat`, `line` (from `NoteEvent.source`) |
| `Ruleset` | `name`, `rules`, `tunings` (keys like `edo12`, `None` = any), `styles` (tags, `None` = any), `uses_12edo` |

Kinds and severities: `hard` → error (fails validation), `soft` → warning,
`statistical` / `aesthetic` → info. No built-in statistical/aesthetic rules exist yet; the
kinds are part of the model and always appear in the report counts.

**Intentional exceptions.** A piece declares `meta { allow: "rule.id, other.rule" }`
(`prefix.*` matches every rule under a prefix). Matching violations stay in the report with
`excepted: true`, `severity: "excepted"` and do not fail validation.

## Scope enforcement

Before any rule runs, `validate()` refuses (raises `RulesetScopeError`) when:

- the ruleset declares `tunings` and the IR tuning key is not in it
  (`edo<n>`, `ratios<k>`, `cents<k>`; e.g. a 12-EDO tonal ruleset on a 19-EDO or
  just-intonation piece), or
- the ruleset declares `styles`, the piece sets `meta.style`, and that tag is not in scope.

**Style tags** (`normalize_style`, `style_tags`, `style_in_scope` in `theory.core`):

- A tag is compared in canonical form: lower case, runs of spaces / `-` / `_` folded to one
  `_` (`"Common Practice"`, `"common-practice"`, `"COMMON__practice"` → `common_practice`).
  `Rule.scope`, `Ruleset.styles`, the analysis-tool scopes of the knowledge bindings and a
  knowledge profile's `scope.styles` (`twelve-tone` = `twelve_tone`) are normalised the
  same way.
- A style may be one string or a list/tuple of tags (`["Baroque", "common practice"]`, as a
  Python caller, a `style=` argument or a `.msc` `meta { style: [...] }` passes it; Music IR
  0.6.0 keeps meta lists of strings). A list is in scope only if **every** tag is
  in scope — `["baroque", "serial"]` is refused by common-practice rulesets — the same subset
  rule the knowledge loader applies to profiles. One-tag lists behave like the string.
- An empty list declares a style without naming one and is refused by every style-scoped
  ruleset or tool, with a hint to name at least one tag. (Before issue #111 the compiler kept
  only numbers in `meta` lists, so `meta { style: ["baroque"] }` arrived empty; it now arrives
  as `["baroque"]`, and a list mixing numbers and strings is compile error MS214.)
- Fugue and canon construction write the style into the generated IR's `meta.style`: a
  single tag as a string, several tags (all common-practice tags, since anything else is
  refused) as the sorted list of normalised tags.

This is how "Baroque rules are not applied to modern music" is enforced: a refusal, not a
silently misleading report. If `meta.style` is absent, only the tuning gate applies.

## ScoreView

Built from Music IR: per track, note events sorted by onset; pitch as frequency (Hz) plus a
*derived* nearest 12-EDO step (MIDI numbering, computed relative to the piece's own
`tuning.reference_hz` **and `tuning.reference_label`**: `edo(12, a4: 415hz)` still names its
A4 as 69, and a hand-written IR with `reference_label: "C4"` names its `reference_hz` as 60)
and its cents deviation. The label is a spelled note (`A4`, `C4`, `Bb3`, `F#5`; the letter
may be lower case, `a4`). It is read on every tuning (on `edo19` a `C4` label also gives 60),
but only 12-EDO rulesets use the derived steps. Note names in reasons, roman numerals and
pitch classes follow the label, and the `voice_range` reason names the reference as
`<label> = <Hz>`.

A label that is not a note name (`""`, `"A"`, `"A10"`, `"concert A"`) never stops analysis:
the steps then assume `reference_hz` is A4 (MIDI 69). On a 12-EDO piece
`ScoreView.reference_problem` says so, a 12-EDO ruleset's report carries it as one
`diagnostics` entry (severity `info`; the key is present only then), and the APIs whose
result *is* pitch classes or note names (`analyze_harmony`, `pitch_classes`,
`fugue.subject_from_track`) raise `TheoryError` instead of guessing. Interval rules
(parallels, crossing, spacing, overlap) and `generic.ranges` do not depend on the label;
`leading_tone`, `row_adherence` and the conventional SATB `voice_range` do, which is what
the diagnostic warns about.

The 12-EDO derivations may only be used by rulesets with `uses_12edo=True`, which must
declare `tunings={"edo12"}` (checked at construction).

Inside a 12-EDO piece, notes more than **10 cents** off the grid (`C5+49c`, `530hz`, ...) are
never rounded into 12-EDO: `ScoreView.grid_slices` excludes them, and the report lists them
under `not_analysed` (severity `info`, with location and cents deviation).

### Off-grid notes between grid notes

An off-grid note is never rounded, but what it does to the grid notes *around* it depends on
what each rule compares (decided in #41):

| Rules | What they compare | Off-grid note in between |
|---|---|---|
| `parallel_fifths` / `parallel_octaves` / `contrary_parallels` (basic, chorale), chorale `overlap` | motion of two voices between consecutive common sonorities | **breaks the chain**: the voice pair is not compared across it. The rules judge how the voices *moved*; through a microtone the motion between the grid notes is not the motion that was heard, and the 12-EDO rules cannot classify the microtone itself. (A rest does not break the chain: parallels across a rest are flagged, see below.) |
| chorale `leading_tone`, roman numerals | adjacent onsets | the slice holding the off-grid note gets `roman: null`, so a dominant → tonic step through it is not checked |
| `voice_crossing`, `spacing`, `voice_range` | one sonority / one note at a time | not affected: the off-grid note is just absent from its slice |
| `serial.twelve_tone.row_adherence` | order of pitch classes in a voice | an **unknown pitch class**: each candidate row form may skip it (an extra note) or take it as its next member (a microtonally inflected row note), but only if that member is one of the two 12-EDO pitch classes it lies between (`Ab4+45c` may be Ab or A, never C). It never causes a violation, and the grid notes on either side are not forced to be consecutive row members; a wrong grid note after it is still reported. Repeated pitch classes are recognised across it (`G4, G4+30c, G4`) |
| `generic.ranges` (`out_of_range`, `extreme_leap`) | frequencies | tuning-neutral: off-grid notes are analysed like any other note |

Before #41 the serial rule dropped off-grid notes and compared the neighbouring grid notes
as consecutive, so an inflected row member (`Ab4+45c` for the row's Ab) made the next,
correct note a violation.

Vertical slices are the onset-synchronous sonorities across tracks; each track contributes its
highest sounding note (a track = one voice). They are built in one sweep over sorted onsets
with a per-track pointer and a max-heap of active notes (O(N log N)); measured: 50,000 notes
in 4 tracks validate in ~0.29 s (`common_practice.basic`) and ~0.08 s (`generic.ranges`).
`SynthEvent`/`AudioEvent` are not part of the view.

## Built-in rulesets

| Ruleset | Scope | Rules |
|---|---|---|
| `generic.ranges` | any tuning, any style | hard `out_of_range`: note Hz within `meta.range_<track>: [lo, hi]`, else `meta.range`, else 20 Hz–20 kHz. soft `extreme_leap`: > 2 octaves between consecutive notes of a track's melodic line (frequency ratio, tuning-neutral) |
| `common_practice.basic` | `edo12`; styles `common_practice`, `tonal`, `baroque`, `classical`, `romantic` | hard `parallel_fifths`, `parallel_octaves` (incl. compound/unison): two voices move in the same direction from one perfect interval to the same one at their next common sonority. soft `voice_crossing` between voices adjacent among those currently sounding |
| `common_practice.chorale` | same as `common_practice.basic`; every rule carries those style tags in `Rule.scope` | four-part chorale conventions (see below) |
| `serial.twelve_tone` | `edo12`; styles `serial`, `twelve_tone`, `dodecaphonic`, `second_viennese_school`, `integral_serialism` (also in every `Rule.scope`) | soft `row_adherence`: each track's melodic line is followed statement by statement as complete P/I/R/RI forms of `meta.row` (repeated pcs ignored; the next statement may share the last note — elision; a final partial statement must begin a form). One violation per deviation, then resync at the next complete statement; the notes in between are not checked, and the violation's reason gives their number ("N later note(s) unchecked until the next complete statement at T s", whose first note is in `related` unless it is the deviating note; N counts row notes, not repeated pitch classes or off-grid notes) or says the track never resynchronised ("not resynchronised before the end of the track: N later note(s) unchecked"), so a second deviation or trailing non-row material stays visible. A final incomplete statement after a deviation does not resynchronise; its notes are counted as unchecked. Needs `meta.row` (list or `"0 e 7 ..."` string) |

In `common_practice.basic`, which of two voices is "upper" is decided from the slices where
both sound (higher on average there; ties → declared track order), so a voice that only runs
high while the other rests does not create false crossings. Parallels compare each pair of
voices with the *last slice where both sounded*, so **parallels across a rest (in one or both
voices) are flagged**; use `meta { allow: ... }` if that is intended.

### `common_practice.chorale` (MS-031, #13)

Classroom conventions of four-part (Bach-chorale-style) writing. The thresholds are those
conventions, not corpus measurements; Bach's chorales contain exceptions to most of them,
so everything except the parallels is `soft`. No source is cited for the numbers because
textbooks differ in detail; they are documented as conventions.

| Rule | Kind | Check |
|---|---|---|
| `parallel_fifths`, `parallel_octaves` | hard | as in `common_practice.basic` |
| `contrary_parallels` | soft | the same perfect fifth / octave / unison (mod octave) reached by contrary motion, e.g. P5 → P12 |
| `voice_crossing` | soft | adjacent sounding voices inverted |
| `spacing` | soft | adjacent upper voices > 12 semitones apart (the pair above the lowest voice is exempt) |
| `overlap` | soft | between voices adjacent in the overall voice order, a voice moves past its neighbour's previous note (not reported when the two voices are crossed in that sonority; `voice_crossing` reports it) |
| `leading_tone` | soft | needs `meta.key`. V / V7 / vii° / vii°7 / viiø7 moving directly to I/i or VI: an *outer* voice (the highest / lowest voice of the whole texture by voice order, not merely the highest one currently sounding) holding the leading tone must rise a semitone to the tonic. Applied chords (`V7/IV`, ...) are not resolutions. Inner voices are exempt (frustrated leading tone); a held leading tone is not checked. Without a key the rule reports nothing |
| `voice_range` | soft | per track: `meta.range_<track>: [lo, hi]` (Hz, e.g. an instrument) if set; else the conventional SATB range of the voice named by `meta.voice_<track>` or the track id (`soprano` C4–G5, `alto` G3–D5, `tenor` C3–G4, `bass` E2–C4). Other tracks are not range-checked |

### Roman-numeral analysis (`musicascript.theory.harmony`)

`analyze_harmony(ir, key=None)` labels every 12-EDO grid slice (key from `meta.key`, e.g.
`"C major"`, `"f# minor"`, `"Bb"`, `"e"`) with a roman numeral and figure (`I`, `ii°6`, `V65`,
`IM7`, `viiø7`, `V7/V`, `vii°65/ii`, `bII6`). Chords are matched to tertian templates by
pitch-class set (root and third required; the fifth may be missing unless it defines the
quality); ties prefer fewer missing tones, triads, diatonic roots, then root in the bass.
Minor keys accept both the raised and the natural seventh degree, and the raised sixth in
IV and ii (melodic minor); a major tonic triad in minor is `I` (Picardy third), not
`V/iv`. Symmetric chords have no unique root without spelling: a diminished seventh is
read as the leading-tone chord of the tonic, else of V, ii, vi, IV, iii (major) /
V, iv, III, VI, VII (minor), in that order (`F#-A-C-Eb` in C → `vii°7/V`); an augmented
triad prefers the root I, V, IV (major) / III, V, i (minor). Chromatic dominant and
leading-tone chords of diatonic major/minor triads are labelled as applied chords.
Refused (`RulesetScopeError`) on non-12-EDO tunings and for any declared non-common-practice
style.

Slices that contain an off-grid note (> 10 cents from 12-EDO) are not rounded: they get
`roman: null` and list those notes under `off_grid`. The same holds for the voice-leading
rules: a voice sounding an off-grid note breaks the "previous common sonority" chain, so
parallels/overlap are never computed across it.

Limitations: per-onset labelling, not a harmonic reduction — non-chord tones are not filtered,
so such slices get a different label or `None`; no pitch spelling in IR, so enharmonic
chords are not distinguished (a German sixth `Ab-C-Eb-F#` in C is labelled `bVI7`, an
Italian sixth likewise; a diminished seventh may be applied to a different degree than
the spelling intends); no automatic key finding or
modulation tracking (one key per call).

## Post-tonal and non-12 tools (MS-032, #14)

Pure, deterministic functions; the IR entry points gate on tuning/style like `analyze_harmony`.

| Module | Contents |
|---|---|
| `theory.pcset` | `normal_form`, `prime_form` (`algorithm="forte"` default, or `"rahn"`), `interval_class_vector`, `forte_number`, `forte_prime_form`, `z_partner`, `transpose`, `invert`, `complement`. Any `modulus` (e.g. 19 for 19-EDO steps); Forte names only for 12 |
| `theory.serial` | `validate_row`, `row_form(row, "RI4")`, `row_forms` (48 labelled forms), `row_matrix`, `identify_row_form`, `relative_label` |
| `theory.modes` | `Scale.edo(n, steps)` / `Scale.from_ratios` (exact `Fraction`s) / `Scale.from_cents` / `Scale.from_tuning(ir.tuning)`; `mode(k)` rotations, `steps()`, `contains(pitch, tonic)`; `diatonic_mode_name` (5L 2s step pattern → ionian … locrian, in any EDO or ratio tuning); `diatonic_mode(name, edo, large, small)` |
| `theory.rhythm` | `augment`, `diminish`, `retrograde`, `rotate`, `is_nonretrogradable`, `added_value` (Messiaen); `isorhythm(color, talea, rests=, talea_factors=)`, `detect_isorhythm`, `talea_period`, `smallest_period` |
| `theory.posttonal` | `pitch_classes(ir, track)` (12-EDO only), `isorhythm_from_track(ir, track)` (any tuning; refused for declared non-medieval styles), `SERIAL_STYLES`, `MEDIEVAL_STYLES` |
| `tuning.intervals` | `ratio_to_cents`, `cents_to_ratio`, `nearest_edo_step` (step + error in cents), `octave_reduce`, `reduce_ratio`, `prime_limit`, `odd_limit`, `stack` |

Conventions and limits:

- **Row labels** are by pitch class: `P<n>`/`I<n>` begin on n, `R<n>`/`RI<n>` are their
  retrogrades (end on n). A row given starting on E is `P4`. `relative_label` converts to the
  "given row = P0" convention.
- **Prime forms**: Forte (1973) and Rahn (1980) tie-breaks differ for exactly 5-20, 6-Z29,
  6-31, 7-Z18, 7-20, 8-26 (checked exhaustively in `tests/test_posttonal.py`). The Forte
  table for cardinalities 3-6 is typed in from Forte's list; 7-9 are derived by his
  complement rule; the tests verify it partitions all 224 set classes, that every entry is
  its own Forte prime form, and that Z-labels are exactly the ICV-sharing classes. The
  Forte prime forms are those produced by Forte's algorithm as implemented here. 7-Z18
  (0123589 here; Rahn 0145679) is *computed*, not quoted: it is the Forte-algorithm prime
  form of the complement of the typed 5-Z18 (01457), and its ICV equals that of 7-Z38
  (`test_forte_7_z18_is_computed_not_quoted`). Whether Forte (1973) prints 0123589 for
  7-Z18 is **[verify]**: no printed copy was available when this was checked (MS-032a, #59),
  so neither this entry nor any other derived (7-9) entry should be quoted as "Forte's
  printed table" until it is compared with the book.
- **No silent rounding**: pc-set and row functions take integer pitch classes; a fractional
  value or an off-grid note (> 10 cents) raises `OffGridError`. Non-12 material is analysed
  with an explicit modulus on integer EDO steps.
- **Isorhythm detection** only reports non-trivial taleae: period >= 2 with >= 2 distinct
  (duration, rest) values, stated at least twice. Scaled (diminished/augmented) statements
  are accepted only for factors 1/3, 1/2, 2/3, 3/2, 2, 3 relative to the first statement,
  changing only between sections of >= 2 statements, at most 4 sections (so four
  sections in the proportions 6:4:2:3, factors 1, 2/3, 1/3, 1/2, are accepted; the issue
  that raised the limit cites the tenor of Du Fay's *Nuper rosarum flores* as laid
  out this way **[verify]**). Periods are searched with at most 3 sections first and only
  then with 4, so the higher limit never changes a result that was valid under 3 (a
  two-section block stated twice stays one period with two statements; tests
  `test_raising_the_section_limit_keeps_earlier_results` and
  `test_section_limit_structured_random_comparison`), and it adds no detections on 3000
  seeded random rhythms (`test_raising_the_section_limit_adds_no_random_false_positives`). So `[1]*8` or
  value pairs like `[2, 2, 1, 1, 1, 1, 2, 2]` are *not* isorhythmic. These thresholds are
  heuristics of this implementation. From IR, durations are float seconds converted to the
  closest fraction with denominator <= 10^6 (recovers 1/3 s exactly; durations within about
  10^-7 s of a simple ratio are treated as that ratio); tempo changes hide a talea that is
  constant in beats.
- **Grid tolerance** (`GRID_TOLERANCE_CENTS = 10`): far above float noise, but below the
  13.7-cent deviation of a just major third (5/4), so just-intonation or quarter-tone
  pitches are never read as 12-EDO pitch classes.
- `diatonic_mode_name` names step patterns (modern rotation names), not medieval modal
  practice (finals, ambitus, reciting tones are not modelled).

## Fugue and canon construction (MS-033, #15)

`musicascript.theory.fugue` builds contrapuntal material and returns **Music IR** (one track
per voice, frequencies in Hz, `NoteEvent.params.role` = `subject` / `answer` /
`countersubject` / `free` / `episode` / `leader` / `follower n`). Every result is validated
with `common_practice.chorale` and carries that report (`result.report`: same `rule`, `kind`,
`location` {track, event_index, time, beat, line}, `reason`, `fix_candidates` as `musica
validate`). MIDI numbers are only the internal 12-EDO search grid.

| Function | What it does |
|---|---|
| `answer(subject, key, kind)` | `real`: subject up a perfect fifth. `tonal`: in the *head* (opening run of tonic/dominant notes) 5̂ is answered by 1̂ and 1̂ by 5̂; the rest up a fifth. `auto`: tonal iff the head contains 5̂ |
| `sequence(fragment, key, repeats, step)` | diatonic sequence (episode material) |
| `exposition(subject, key, ...)` | entries alternate subject/answer in `entry_order` (default alto, soprano, tenor, bass; each placed by octave into the voice's conventional range); the previous voice continues with the countersubject, earlier voices with free counterpoint; optional episode (`episode_repeats`) |
| `canon(key, beats, voices, interval_steps, lag_beats, inversion, augmentation)` | searches a leader whose strict imitations (diatonic interval, lag, diatonic inversion around the first note, integer augmentation) satisfy the constraints |
| `canon_from_leader(leader, key, ...)` | the strict canon of a given leader, no search, validated (may fail) |
| `subject_from_track(ir, track)` | reads a subject back from a 12-EDO common-practice IR |

**Search** (`musicascript.theory.counterpoint`): pure-Python beam search (no solver
dependency; OR-Tools is not a dependency of this project). Each line is searched note by
note against fixed voices and *derived* voices (transformations of the line itself: the
countersubject transposed for each entry it accompanies, canon followers). Hard constraints:
the hard parallel rules of `common_practice.*` reproduced exactly (same comparison of
consecutive common sonorities, also across rests), consonance on the beat, passing-tone
dissonance off the beat, voice order, melodic intervals (no tritone, sevenths, augmented
second). The countersubject is additionally kept within an octave of its partner, with
fourths and fifths against it treated as dissonances and parallel fourths forbidden, so it is
usable above and below the subject (invertible at the octave); it is searched against all
its entries (answer and subject versions) at once. Soft preferences (steps, leap recovery,
imperfect consonances, spacing, voice ranges) only rank candidates. The countersubject never
rests except during the tonal head; if no rhythm (complementary, two per beat, one per beat)
fits every entry, the call raises `SearchFailed` — measured for the example subject: 16 of
the 24 SATB entry orders succeed, the others raise (e.g. a bass countersubject under a
soprano answer). Free voices may rest for at most a quarter of their notes (reported as
`rest_notes`); if a free voice still has no solution it rests for that entry and the result
says so (`rests`). Bounds: `SearchLimits(beam_width=24, max_nodes=200_000, max_seconds=20)`
(hard caps 5,000,000 nodes / 300 s) bound the **whole call**: every search and retry of one
`exposition`/`canon` draws on one `SearchBudget` (shared node count and deadline, clock
checked every 64 nodes); `result.nodes` is the total. A free voice tries at most four
attempts (wider beam, half notes, crossing allowed at a cost), the countersubject three
rhythms with two beam widths each, a canon two beam widths. Reaching a limit raises
`SearchLimitError`; an empty beam raises `SearchFailed`. With the same inputs and seed the
output is identical (the seed only drives the tie-breaking jitter). Arguments are checked
at the API edge (`TheoryError`): MIDI pitches 0–127, finite bpm in (0, 1000], integer seeds,
counts and steps, voices in score order.

**Scope.** All entry points take `style` and `tuning` and raise `RulesetScopeError` outside
`COMMON_PRACTICE_STYLES` or for any tuning other than `edo12`. In the knowledge bindings the
tools are `theory.fugue.answer`, `.sequence`, `.exposition`, `.canon`, `.canon_from_leader`,
each scoped to `edo12` + common-practice styles, so a profile declaring e.g. a medieval
style or `edo19` cannot bind them (the loader reports an error). `composer.bach.fugue` binds
`answer`, `exposition` and `sequence` to its claims about expositions and invertible
counterpoint (claims sourced to SRC-LEDBETTER-2002 in that profile); the tools are modelling
aids, not analyses of Bach's fugues.

**Modelling choices (not cited).** The tonal-answer head rule above; a countersubject that
starts after the tonal head (rounded up to a beat), because against a mutated head the same
line cannot fit both the subject and the answer; countersubject rhythm (one note per beat
where the partner moves faster, else two); free counterpoint in quarter notes; episodes in
the voice that entered first; harmonic minor for fugues, natural minor for canons; in
fugue episodes the 6th/7th degrees of minor are treated as one degree in either form for
diatonic transposition, while in canons a leader note outside the natural-minor scale keeps
its alteration in the followers. In C major, G A B C is answered C E F# G (only the opening
G belongs to the head). A subject made only of tonic and dominant notes makes the whole
subject a tonal head; `exposition` then raises `TheoryError` (use `answer_kind="real"`).
`subject_from_track` keeps gaps as rests and refuses rhythms off a 1/8-beat grid instead of
rounding them.
The output satisfies the *hard* chorale rules; soft rules (spacing, overlap, ranges,
leading-tone resolution) are reported, not guaranteed. No cadence planning or harmonic
rhythm is modelled.

## CLI

```bash
uv run musica validate piece.msc --ruleset common_practice.basic          # human-readable
uv run musica validate piece.ir.json --ruleset generic.ranges --json      # JSON report
```

Exit codes: `0` passed, `1` unexcepted hard violations, `2` unknown ruleset / out of scope,
or an invalid Music IR file (reported on stderr as `validate error: invalid Music IR:
<field>: <reason>`; the input values are not repeated).

## Report (JSON)

`report_version`, `piece`, `ruleset`, `scope`, `tuning`, `passed`, `counts`
(`hard`/`soft`/`statistical`/`aesthetic` = unexcepted, plus `excepted`), `rules`, `allow`,
`violations[]` (sorted by time, then track, then rule), `not_analysed[]` (12-EDO rulesets
only: off-grid notes that were skipped; also counted in `counts.not_analysed`).

## Limitations

- Polyphonic tracks are reduced to the highest note per slice; inner notes of a chord track
  are not checked for parallels.
- Off-grid notes are not analysed microtonally; a voice whose note is off-grid is absent from
  that slice for 12-EDO rules (see "Off-grid notes between grid notes" for chains).
- Range meta values must be in Hz (note names inside meta lists are not compiled to Hz).
- Validation reports rule conformance only; it does not and cannot certify artistic value or
  what a historical composer "would" have accepted.
