# ADR-0005: Plugin host for the VST3/AU runtime (`runtime/plugin`)

Date: 2026-12-09 (updated for #48: HTTP API, sandbox-exec failure mode, MPE requirement) · Status: accepted (AU path measured on the development Mac under write confinement; VST3 path implemented but not yet exercised against a real VST3)

## Context

MS-050 (#23) must render Music IR through one owned instrument and one owned effect, offline,
on the development Mac (Apple Silicon, arm64; macOS reported by Python as Darwin 25.6). MusicaScript is
**MIT**. Spec §H asks us to compare hosts on license, Apple Silicon, offline rendering and
VST3/AU support, and the project rules forbid GPL code in core modules.

### Options (license data from PyPI metadata / vendor pages, accessed 2026-12-08/09)

| Option | License | Apple Silicon | Offline render from Python | VST3 | AU | Measured here |
|---|---|---|---|---|---|---|
| **pedalboard** (Spotify) | **GPL-3.0** (PyPI classifier) | arm64 wheels (cp312) | yes (`process`, MIDI list for instruments) | yes | yes | VST3: an open-source VST3 loaded in ~10.7 s. **AU: loading a system AU hung > 60 s with 100 % CPU in native code, on both 0.9.16 (pinned) and 0.9.26 (latest)**, while `auval` validated the same AU in < 1 s |
| **DawDreamer** | **GPL-3.0** (PyPI classifier) | arm64 wheels (cp311–313) | yes (render graph) | yes | yes (macOS) | not installed (not needed after the AU result below) |
| **Own JUCE-based host** | JUCE 8: AGPL-3.0 or paid commercial licence | yes | yes (we would write it) | yes | yes | not attempted: needs a C++ build, plus AGPL or a paid licence |
| **Apple AVAudioEngine via PyObjC** | PyObjC: **MIT**; AVFoundation is part of macOS | yes (native) | yes: `enableManualRenderingMode(.offline)` | **no** | yes (v2 + v3) | **works**: Apple AU instrument + Apple AU effect loaded, rendered and automated offline (numbers in the PR / `docs/evidence`) |
| **Max / Max for Live** | proprietary | yes | no headless offline render from Python | via Live | via Live | — |
| **Ableton Live** (ADR-0004) | proprietary | yes | **no** render/export in the LOM (ADR-0004) | yes | yes | — |

Both Python VST3 hosts available today (pedalboard, DawDreamer) are GPL-3.0. A JUCE host
would be AGPL-3.0 or need a paid licence (forbidden: no paid software).

## Decision

1. **Interface first.** `musicascript.runtime.plugin` defines a host-neutral backend protocol
   (`PluginBackend.load(spec) -> LoadedPlugin` with `parameters()`, `render_instrument()`,
   `process_effect()`). Core modules (`lang`, `ir`, `runtime.standalone`, `assets`, `cli`,
   and `runtime.plugin` itself) import **no** host library; a test enforces this.
2. **AU backend: AVAudioEngine through PyObjC (MIT)** — optional extra `musicascript[au]`
   (`pyobjc-framework-AVFoundation`, macOS only). This is the default for `au` registry assets.
3. **VST3 backend: pedalboard (GPL-3.0)** — optional extra `musicascript[plugins]`, imported
   only inside the plugin worker process when a `vst3` asset is rendered. Installing that
   extra is the user's choice; the MIT code of MusicaScript does not depend on it. Anyone
   distributing an environment that includes pedalboard must follow the GPL-3.0 for that
   combination. DawDreamer would be equivalent (also GPL-3.0) and is not added.
4. **Process isolation and write confinement.** Every plugin job (load → enumerate →
   bind → render) runs in a fresh worker process (`executor.SubprocessExecutor`). What is
   guaranteed, exactly:
   - **Timeout:** each job gets `min(60 s, remaining render budget − reserve)`. On timeout
     the worker's whole process group (it is started in a new session) is SIGKILLed, the
     plugin is reported unavailable once, cached as such for the rest of the render (stem
     re-renders never relaunch it), and the fallback (if enabled) still has time to run.
   - **Import hygiene:** the worker is started as `python -P -m …` with its working
     directory set to a fresh private temp directory, so modules in the caller's current
     or script directory (e.g. a stray `numpy.py`) are never imported. Nothing is added to
     the worker's `sys.path` unless a caller passes explicit paths (tests only).
   - **Environment:** only `LANG`/`LC_*` are passed through; `PATH=/usr/bin:/bin`; `HOME`,
     `TMPDIR` and `XDG_{CONFIG,CACHE,DATA,STATE}_HOME` point into the job directory.
     Secrets in the parent environment are not inherited.
   - **This is accident protection, not a security boundary (#190).** The confinement
     stops a well-meaning plugin from saving settings into the user's Library, phoning
     home, or touching the clipboard or keychain by accident. It does **not** contain a
     malicious plugin: the plugin is native code in the worker process, reads are not
     confined, and the services listed under "still reachable" below let it act outside
     the sandbox. **Install only plugins you trust**; loading a plugin means trusting it
     roughly like any other application you run.
   - **macOS write confinement:** the worker runs under `/usr/bin/sandbox-exec` with a
     profile that denies every file write except inside the job directory (and
     `/dev/null`) and denies outbound IP networking. A plugin that tries to save settings
     or presets elsewhere gets "operation not permitted" (it may then fail; that is
     reported as unavailable). Reads are not restricted. `sandbox-exec` is deprecated by
     Apple; see 8. for what happens if it disappears or stops working (plugin jobs are
     refused, never run unconfined).
   - **Parent death (#48):** the worker watches its parent and, if the parent dies (e.g. an
     HTTP API render job that was cancelled or timed out is SIGKILLed with its own process
     group, which does not include the worker's new session), SIGKILLs its own process
     group. A SIGALRM set to the job timeout + 30 s ends the worker even if vendor code
     holds the GIL and starves the watchdog thread.
   - **What the confinement does NOT cover (macOS):**
     - *Out-of-process AUv3.* The AU host asks for in-process loading
       (`kAudioComponentInstantiation_LoadInProcess`). AUv2 plugins always load in-process.
       An AUv3 app extension may still be loaded by the system as a separate extension
       process. That process is outside the worker's sandbox profile and outside its
       process group, so neither the write confinement nor the SIGKILL-on-timeout applies
       to it; the system tears it down when the worker exits. Each AU plugin entry in the
       render report has `au_loaded_in_process` (true/false, or null when the OS does not
       say), so an out-of-process load is visible.
     - *Preferences (closed in #48).* `CFPreferences` / `NSUserDefaults` writes are
       performed by `cfprefsd` via Mach IPC, not by the worker, so the file-write rules do not
       cover them. In the #48 smoke run a commercial VST3 instrument created its preferences
       file in the user's real `~/Library/Preferences` that way. The profile now also denies
       `mach-lookup` of `com.apple.cfprefsd.daemon` / `com.apple.cfprefsd.agent`: a plugin's
       preference reads find nothing and its writes are dropped (re-run: no change in the
       real Preferences folder; `test_sandbox_blocks_preference_writes`).
     - *Mach services and sockets (#190).* The profile is `(allow default)` plus denies, so
       everything not denied is reachable. One list, `confine.DENIED_MACH_SERVICES`, is
       used by the plugin worker and the PDF engravers. A denied lookup fails with
       `BOOTSTRAP_NOT_PRIVILEGED` (1100); `tests/test_sandbox_hardening.py` checks each one
       with `bootstrap_look_up` inside the real sandbox (a lookup sends no message, so the
       test never touches the clipboard, keychain or DNS).

       | Denied | Why | Evidence |
       |---|---|---|
       | `com.apple.cfprefsd.daemon` / `.agent` | preferences written into the real Library (#48) | probe, lookup test, `test_sandbox_blocks_preference_writes` |
       | `com.apple.pasteboard.*` (prefix: `.1`, `.find`, …) | clipboard read/write | lookup test |
       | `com.apple.nsurlsessiond` | networking done by the daemon, outside the IP deny | lookup test |
       | `com.apple.SecurityServer` (securityd) | keychain items written for the real user | lookup test |
       | `com.apple.dnssd.service` and the `/private/var/run/mDNSResponder` socket | DNS is a channel out even with IP denied | lookup test, socket-connect test |
       | all outbound IP (plugins); all outbound network incl. Unix sockets (engravers) | network | profile tests |

       Still reachable, on purpose or because denying it broke things:

       | Reachable | Why it stays | Consequence |
       |---|---|---|
       | LaunchServices (`com.apple.lsd.*`, `com.apple.coreservices.launchservicesd`) | With it denied, the real MuseScore 4 wrote no PDF at all (2026-12-09, Darwin 25.6); AppKit-based plugins likely depend on it the same way (not tested with real plugins). | A plugin can ask LaunchServices to open a URL or an app, which then runs **outside** the sandbox. |
       | `distnoted` and other system services (audio, window server, licensing daemons, …) | Needed by AU/VST3 hosts and frameworks; not enumerated. | A plugin can talk to them; what they do on its behalf is not confined. |
       | Unix-domain sockets (plugins only) | `(remote ip)` does not cover them; hosts and frameworks use them for local IPC. Only the mDNSResponder socket is denied. | Local services listening on a Unix socket are reachable. |
       | Process execution | A `process-exec` allow-list was evaluated and not added: the engravers start wrapper scripts and helpers that depend on the install (Homebrew's `mscore` is a bash wrapper, LilyPond runs `musicxml2ly` with Python and Ghostscript), and for plugins it would not close the LaunchServices route above, which works in-process. Children inherit the sandbox. | A plugin or engraver can start other programs; they stay under the same profile. |
       | File reads | The engravers need their installations; plugins need their bundles, presets and licences. | A plugin can read anything the user can; IP is denied, but LaunchServices (opening a URL) or a reachable local service could still carry it out. |
       | Process-group escape | Vendor code can `setsid`, double-fork or reset the alarm (predates #183). | A determined plugin can outlive its timeout. |

       The securityd deny was checked with the engraver tests, the fake-host plugin tests,
       the real MuseScore 4 and Apple's own AUs (`auval -v aufx dely appl`,
       `auval -v aumu dls  appl`) under the new profile. It was **not** checked against
       commercial plugins, some of which keep licence data in the keychain: run the opt-in
       real-plugin smoke test (`tests/test_plugin_smoke_local.py`) before relying on it.
     - *AUv2 components marked `sandboxSafe = false`.* In a process under `sandbox-exec`,
       AudioToolbox does not offer AU components that do not declare themselves sandbox-safe;
       instantiating one fails with OSStatus -3000 (invalid component). Many commercial AUv2
       plugins are not marked sandbox-safe (in #48 a commercial AU instrument failed this
       way), so they cannot be rendered by the AU backend under this confinement; their VST3
       version, if installed, loads through the VST3 backend. Removing the sandbox to load
       them is not an option.

       *Why licensed AUs "hang at TESTING OPEN TIMES: COLD" (#211, measured 2026-12-09,
       Darwin 25.6, arm64).* It is the sandbox itself, not the temporary HOME, not licensing
       and not any single rule. A stack sample of the hung `auval` shows
       `AudioComponentInstanceNew` → `ACSandboxHelper::askToOpenComponent` blocked in
       `xpc_connection_send_message_with_reply_sync` to `com.apple.audio.SandboxHelper` (an
       AudioToolbox XPC service launchd spawns per client). The plugin binary is never even
       mapped into the process (0.02 s CPU, no plugin image in `lsof`). Observed (7 AUs
       tested): AudioToolbox takes this path for every component that does not declare
       `sandboxSafe = true` whenever the host process is sandboxed at all; the helper never answered a `sandbox-exec` client here.
       Best explanation (inferred, not proven): the helper's binary references the
       `com.apple.security.temporary-exception.audio-unit-host` entitlement, which a
       `sandbox-exec` process cannot have. `auval` opens synchronously and waits forever; our
       AVFoundation host instantiates asynchronously and gets an error or hits its 20 s
       `INSTANTIATE_TIMEOUT_S` instead, so render jobs fail rather than hang.

       `auval -v` with a 90 s cap (process group killed), each under `sandbox-exec`.
       "main" is the plugin profile (`executor.sandbox_profile`); real HOME is read-only
       under it (file writes outside the job dir and cfprefsd are denied).

       | AU (`sandboxSafe`) | main, temp HOME | main, real HOME | main minus #206 denies, temp HOME | other variants, temp HOME |
       |---|---|---|---|---|
       | Apple delay effect (true) | pass, 0.4 s | pass | pass | — |
       | Audio Damage effect, commercial, licensed (true) | pass, 0.4 s | pass | pass | — |
       | iZotope effect (true) | pass, 0.7 s | — | — | — |
       | UAD effect (key absent) | hang at COLD | hang | hang | hang with IP allowed; with `/private/var/folders` + `/Users/Shared` writable; with only file-write confinement + cfprefsd deny; with writes allowed everywhere except the real home |
       | NI effect (false) | hang at COLD | — | — | — |
       | Arturia instrument (key absent) | hang at COLD | — | — | — |
       | Freeware effect, no licensing (key absent) | hang at COLD | — | — | — |

       No `deny(1)` line was logged for any run: on this macOS the kernel does not report
       denials of `sandbox-exec` processes (a denied `touch` is not reported either), so the
       bisection was done by profile variants and a stack sample instead. Not run: `auval`
       without any sandbox. The user's rule is that plugins run only under `sandbox-exec`, and
       an unsandboxed process with a temporary HOME still writes preferences and keychain
       items into the real `~/Library` through cfprefsd/securityd (#48), so a "no sandbox"
       baseline cannot be made read-only.

       Consequences: none of the tested profile variants fixed it, and since the request
       never reaches the plugin, no plugin-side allowance can (a license daemon lookup, read
       access to a vendor folder or the keychain); none was added. With `sandbox-exec`, the
       components that declare `sandboxSafe = true` are expected to render (auval passes
       under the main profile; a render through our AVFoundation host is still pending the
       `au`-extra smoke run, tracked in #48). Options for the others (#48):
       their VST3 version; or an App Sandbox helper that carries the `audio-unit-host`
       entitlement (decision 8, follow-up). Out-of-process loading
       (`kAudioComponentInstantiation_LoadOutOfProcess`) would run the plugin in Apple's
       hosting service, **outside** our sandbox, so it is not an option either. The
       SecurityServer deny (#206) did not affect either sandbox-safe commercial or Apple AU
       above; the opt-in smoke test (`tests/test_plugin_smoke_local.py`) still needs a venv
       with the `au` extra to be run against a licensed plugin.
   - **Other platforms:** no write confinement (only the environment/HOME redirection
     above); the report's `plugin_isolation` field says which mode was used.
   - **Data path:** audio crosses the process boundary as float32 `.npy` files in the job
     directory (plugin renders are capped at 600 s); results come back as JSON, never
     pickle, because the worker runs vendor code. The job directory is removed afterwards.
5. **MIDI is internal only.** The IR keeps Hz. When no microtonal note (more than ±1 cent
   from 12-EDO) overlaps another note, every note goes to MIDI channel 1 (so single-channel
   and omni instruments play everything); a lone microtonal note is bent there and the bend
   is reset before the next note. When some microtonal note overlaps another, every note,
   12-EDO notes at bend 8192 included, goes to a member channel (2–16, skipping the GM drum
   channel 10), which needs a multi-timbral or MPE-capable instrument. Channel 1 then
   carries no notes and no bend, because in MPE (lower zone) channel 1 is the zone master
   and its bend would detune every member-channel note (#193, #205). A microtonal note takes
   a free member channel first. A 12-EDO note (bend 8192) also takes a free channel, one
   per note, while more channels are free than a *reserve*; under that pressure it shares a
   sounding channel at bend 8192, the one that ends last (#212). The reserve is the number
   of distinct bends among the microtonal notes that are still to be placed and start
   before the 12-EDO note ends. Those are the notes that could need a free channel
   while the 12-EDO note holds one (later notes find it free again), and notes with one
   bend can share with each other, so each bend counts once. A fixed reserve (say, always
   keep 4 channels) was rejected: it would make a 12-EDO chord share channels even when no
   microtonal note is near, and would still be too small for a dense microtonal cluster.
   So a 12-EDO chord of up to 14 notes with no microtonal note starting during it gets one
   channel per note. The reserve is a per-note heuristic: several long 12-EDO notes can
   each pass it and together take channels that a later microtonal note needs, which then
   steals a voice (a cut on every synth, not only on monophonic-member MPE synths). So
   every multi-channel plan is made twice, spread as above and packed (12-EDO notes share
   first, the policy before #212), and the spread plan is used only if it steals, drops
   and shares no more notes than the packed one. A cut from stealing is never traded for
   less sharing. A property test checks, against a frozen copy of the pre-#212 planner,
   that no plan steals, drops or shares more than before, over three generators (the
   fuzz generator, dense continuous starts, and bursts of large chords on a few frames).
   Measured on 4 000 plans per generator and seed (seeds 212, 1, 2), shared notes fell
   from about 10 700 to 1 000 (fuzz), 34 400 to 14 700 (dense) and 57 500 to 48 200
   (bursts), with stolen and dropped notes equal or lower and no plan worse;
   single-channel plans are byte-identical. With no free channel a microtonal
   note shares a channel already bent to the same value; otherwise a voice that started on
   an earlier frame is stolen (`stolen_voices`). A voice is never stolen on the frame it
   started, because its note-off would sort before its note-on and leave it hanging (#205);
   such a note is dropped instead, and a note repeating the same key, bend and start on one
   channel is merged into it. Both count as `dropped_notes` in the report, with a warning.
   **Remaining caveat:** when notes do share a member channel, their pitch is right, but MPE
   synths that play each member channel monophonically cut the earlier note when the next
   one starts. The report counts
   these notes as `shared_notes`, with a warning. `dropped_notes` and `shared_notes` are
   recomputed by the parent from the deterministic plan; the worker's `dropped_notes` is
   allow-listed and validated (a non-negative int below 10^9) like the other MIDI counts,
   but never reported.
   Every note-on gets a note-off (notes still sounding at the end of the render end with
   it). RPN 0 sets the bend range (±2 semitones) on each bent channel before its
   first bend; instruments that ignore RPN 0 keep their own range (reported as an
   assumption). No MPE configuration (RPN 6) is sent. Velocity-0 notes are skipped.
6. **Parameters are never invented.** Parameter keys/ranges/units come from the loaded
   plugin at run time, are stored only in the local registry (`~/.musicascript` /
   `MUSICASCRIPT_HOME`), and IR params/curves that the plugin did not report, or values
   outside the reported range, are compile-like errors (no fallback).
7. **Unavailable ≠ silent.** Default: fail with a diagnostic. `--plugin-fallback standalone`
   substitutes `synth.sine` / bypasses the effect and lists each substitution in the report
   (`fallbacks`) and, since #48, as a line in `warnings`. Overlapping microtonal notes (see 5.)
   add `requires: "multitimbral or MPE-capable instrument"` to the instrument's report entry
   and a warning that names the channels used; a single-channel instrument would otherwise
   play them at the wrong pitch without any sign in the report.
8. **`sandbox-exec` deprecation (#48).**
   *Risk.* `/usr/bin/sandbox-exec` and the SBPL profile language have been marked deprecated
   in the man page since macOS 10.12 (Sierra) and are undocumented as an API. Apple still
   ships it (it is present and working on the development Mac, Darwin 25.6) and uses SBPL
   internally, but a future macOS could remove the binary, make `sandbox_init` refuse
   custom profiles, or silently ignore rules. The last case is the dangerous one: a plugin
   would run believing it is confined.
   *Alternatives evaluated:*

   | Option | What it would take | Verdict |
   |---|---|---|
   | **App Sandbox helper** (a small signed helper app / XPC service with `com.apple.security.app-sandbox`) | An Xcode/Swift (or ObjC) build, code signing with entitlements, and a container per helper. The container redirects `HOME` and blocks writes outside it, which is what we want, but out-of-process AUv3 and `cfprefsd` gaps stay the same; ad-hoc signing works locally, distribution needs a Developer ID (paid). AU plugins loaded into a sandboxed host also need `com.apple.security.temporary-exception.*` entitlements for many vendors. | Best long-term replacement for AU on macOS; not done now (no build toolchain in the project, no new dependencies). Tracked as follow-up. |
   | **Separate macOS user account** for the worker | `sudo`/admin setup on every machine, a launchd helper to switch users. Plugin licences are usually per user, so plugins would not be authorized. | Rejected: needs admin rights, breaks licensed plugins. |
   | **Endpoint Security / system extension** | Apple-granted entitlement, notarized system extension. | Rejected: far beyond a local tool. |
   | **Linux namespaces / Landlock / containers** | Works on Linux only; AU does not exist there and most commercial VST3s are macOS/Windows. | Not applicable to the macOS hosts; Linux keeps env/HOME redirection only (documented above). |
   | **Environment/HOME redirection only** (what other platforms get) | Already in place. | Not sufficient on its own: a plugin can write to absolute paths. Used only where it is documented as the mode (`plugin_isolation` says so). |

   *Failure mode (implemented).* Before the first plugin job on macOS, `executor.check_confinement`
   runs a probe through `sandbox-exec` with the same profile shape for a scratch job dir: the
   probe touches one file inside and one outside the job dir. Confinement is accepted only if
   the inside file exists (the confined command really ran) **and** the outside file does not
   (the write rule is enforced). Since #190 it then runs `/usr/bin/defaults write` for a
   throwaway plist *inside* the scratch dir, with a temporary HOME: the sandboxed process may
   write there, so only cfprefsd (outside the sandbox) can create that file, and only if the
   `mach-lookup` deny is ignored. If the file appears, or `defaults` is missing, the probe
   fails. Because `defaults` exits 0 under the deny too, a missing file alone cannot tell
   "denied" from "the writer silently did nothing", so since #211 the probe also runs a
   positive control: the same write under the profile minus its `mach-lookup` rule must
   create its plist (still inside the scratch dir), or the probe fails closed. `~/Library` is never touched. Missing binary, non-zero failure, a hang (> 10 s), or a
   profile that is silently ignored all raise `ConfinementUnavailableError` (a
   `PluginUnavailableError`) with the reason; the probe result is cached per process. The
   plugin worker is then never started. With the default `fallback="error"` the render fails
   with that message; with `--plugin-fallback standalone` (CLI) / `plugin_fallback:
   "standalone"` (HTTP API) the plugin is replaced/bypassed and the substitution is reported.
   There is no switch to run plugins unconfined on macOS. Tests cover all three broken cases
   with a stand-in binary (`tests/test_plugin_hardening.py`).
9. **Plugin discovery (#48).** `musica plugins discover` lists the plugins in the standard
   macOS folders (`/Library/Audio/Plug-Ins/{Components,VST3}` and the same under `~/Library`,
   which Ableton Live also scans when no custom folder is set) plus every configured root:
   registry id, name, format, vendor (AU: the "Vendor: Name" convention; VST3:
   `moduleinfo.json` or the Info.plist copyright holder), never a path. `system_plugins =
   true` in `config.toml` turns those folders into scan roots so `plugin.<id>` resolves; a
   custom plugin folder (e.g. one set in Live) is added as a `[[roots]]` entry. Live's binary
   preference file is not parsed. AU bundles without a component description (empty
   installer leftovers) are left out. A VST3 bundle that holds several plugins needs
   `component`; the error lists the names.
10. **HTTP API (#48).** Render jobs whose IR uses `plugin.*` devices are rendered by this
   runtime inside the job's process with the same `SubprocessExecutor` as `musica render`
   (fresh worker per plugin job, allow-listed env, temp HOME, `sandbox-exec` on macOS,
   per-plugin timeout, parent-death kill). The request may choose `plugin_fallback`
   (`error` default, or `standalone`); it can never choose the host backend or disable
   confinement (unknown fields are rejected). `Settings.plugin_host_ref` exists so tests can
   use a fake host; it is server configuration, not request data. Fallbacks and the MPE
   requirement appear in `result.render.fallbacks` / `plugins` and in
   `result.render.warnings`, which the Studio job panel already lists.

## Consequences

- AU instruments/effects work on macOS with MIT-only dependencies; VST3 needs the GPL extra.
- The VST3 path is implemented but **not exercised against a real VST3 in this change**.
  During the host evaluation (before write confinement existed) an open-source VST3 loaded
  under pedalboard wrote its own settings file into the user's documents folder; that is
  why confinement was added and why third-party plugins are not loaded by the tests. Commercial VST3s (e.g.
  instruments needing activation) are untested; they are expected to be killed by the
  timeout if they wait on a dialog.
- AU support in pedalboard should be re-checked on future releases; if it is fixed, nothing
  changes for users of the AVAudioEngine backend.
- Automation is sampled every 64 frames (≈1.3 ms at 48 kHz) for AU; the pedalboard
  backend applies changes on 512-frame chunk boundaries. The report gives
  `automation_step_frames` for each automated plugin. IR 0.1.0 has no control curves for bus effects, so plugin
  effect automation is reachable through the runtime API but not yet from the language.
- Plugin instrument output is stereo; on non-stereo pieces it is downmixed and spatialised
  like standalone stereo voices. Plugin effects support 1- and 2-channel pieces only.
  With a speaker layout (IR 0.3.0, MS-023) it is folded to mono and panned by 2-D VBAP with distance
  attenuation like any standalone track; see MUSIC_IR_SPEC "Spatial". IR 0.3.0 gives the bare track control
  targets `elevation` / `distance` the meaning "spatial trajectory"; a plugin parameter keyed `distance` or
  `elevation` is addressed with `device` = the instrument id (language: `<instrument>.distance`). The 0.2.0 → 0.3.0
  migration rewrites such 0.2.0 controls to that form instead of rejecting them, and plugin parameter keys are
  unchanged (only `gain`, `pan`, `azimuth`, `component` are reserved, for instruments and effects alike), so
  `Bus.controls` on a plugin effect's `distance` keep working.
- **Compile-time behaviour change (MS-023, #57):** a plugin bus effect in a piece with more than 2
  channels is now compile error MS208, whether or not the piece declares `speakers`. Before, such a
  source compiled (so `musica check` and non-render exports accepted it) and failed only when the
  plugin runtime rendered the bus (`RenderError` "supports 1- or 2-channel pieces only"). The render
  outcome is unchanged; only the point of failure moved earlier. A hand-written IR still reaches the
  runtime check. Mono and stereo pieces are not affected.
- `<instrument>.gain|pan|azimuth` is compile error MS280 (#57): those names are mixer controls,
  never forwarded to a plugin, so the qualified form used to compile to a device-qualified mixer
  control that skipped the layout checks (`pan` with `speakers`, MS206) and whose `pan` /
  `azimuth` the layout path silently ignored. A plugin parameter whose reported name maps to one
  of these keys gets a suffix and stays addressable: usually `gain_2`, but `unique_keys` assigns
  suffixes in the order the plugin reports its parameters, so it can be `gain_3` (for example when
  "Gain 2" is reported before "Gain"); for a plugin instrument
  `musica plugins params <id> --role instrument [--component <name>]` lists the exact keys (the
  command defaults to `--role effect`).
- The reserved key `component` (#115) is likewise compile error MS280 as a control on a plugin
  instrument, bare or as `<instrument>.component`: it selects the AU component / VST3 sub-plugin
  when the host loads the plugin and is never forwarded to it, so such a control used to compile
  and fail only at render time (no reported parameter `component`). The compiler keeps its own
  copies of `MIXER_TARGETS` and `RESERVED_KEYS` (the language never imports the runtime); a test
  asserts they stay equal.
