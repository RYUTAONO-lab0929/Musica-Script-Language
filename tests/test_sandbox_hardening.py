"""#190: the Mach service denies shared by the plugin worker and engraver profiles, and the
probe that checks a `mach-lookup` deny is really enforced.

The sandbox is accident protection, not a security boundary (ADR-0005, docs/SECURITY.md);
these tests pin down exactly what it denies.

How the denies are tested without touching the user's state: a tiny Python script calls
`bootstrap_look_up` (libSystem, via ctypes) for each service name and prints the result. A
lookup only asks launchd for a port; no message is ever sent to the service, so neither the
clipboard nor the keychain nor DNS is used, inside or outside the sandbox. Under a deny the
lookup fails with BOOTSTRAP_NOT_PRIVILEGED (1100).

There is deliberately no `pbcopy` / `pbpaste` test. Writing a sentinel with `pbcopy` inside
the sandbox would be safe only if `pbcopy` could reach the pasteboard through no service
other than the ones denied; that cannot be guaranteed (the service names are private), and a
regression would overwrite the user's real clipboard. The lookup test checks the same rule
without that risk.
"""

from __future__ import annotations

import errno
import os
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from musicascript import confine
from musicascript.runtime.plugin import executor as E

macos_only = pytest.mark.skipif(sys.platform != "darwin", reason="sandbox-exec is macOS only")

NOT_PRIVILEGED = 0x44C  # BOOTSTRAP_NOT_PRIVILEGED (1100): denied by the sandbox
UNKNOWN_SERVICE = 0x44E  # BOOTSTRAP_UNKNOWN_SERVICE (1102): no such service in this session
LOOKUP = """
import ctypes, sys
lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
bp = ctypes.c_uint.in_dll(lib, "bootstrap_port")
task = ctypes.c_uint.in_dll(lib, "mach_task_self_")
for name in sys.argv[1:]:
    port = ctypes.c_uint(0)
    kr = lib.bootstrap_look_up(bp, name.encode(), ctypes.byref(port))
    if port.value:
        lib.mach_port_deallocate(task, port)
    print(name, kr)
"""
DENIED = (
    "com.apple.cfprefsd.agent",
    "com.apple.cfprefsd.daemon",
    "com.apple.pasteboard.1",
    "com.apple.nsurlsessiond",
    "com.apple.SecurityServer",
    "com.apple.dnssd.service",
)
# evaluated and left reachable (#190): denying LaunchServices stopped MuseScore from writing
# a PDF; distnoted stays allowed by design
STILL_REACHABLE = ("com.apple.coreservices.launchservicesd", "com.apple.lsd.mapdb")
PROFILES: dict[str, Callable[[str], str]] = {
    "plugin": E.sandbox_profile,
    "engraver": confine.write_confined_profile,
}


def _lookup(names: tuple[str, ...], profile: str | None = None) -> dict[str, int]:
    cmd = [sys.executable, "-I", "-c", LOOKUP, *names]
    if profile is not None:
        cmd = [confine.SANDBOX_EXEC, "-p", profile, *cmd]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=True).stdout
    return {n: int(kr) for n, kr in (line.split() for line in out.splitlines())}


def _mach_rule(profile: str) -> str:
    (line,) = [ln for ln in profile.splitlines() if ln.startswith("(deny mach-lookup")]
    return line


def test_both_profiles_use_the_one_shared_deny_list() -> None:
    rule = f"(deny mach-lookup {' '.join(confine.DENIED_MACH_SERVICES)})"
    for make in PROFILES.values():
        assert _mach_rule(make("/x")) == rule
    for svc in DENIED:
        if not svc.startswith("com.apple.pasteboard."):
            assert f'(global-name "{svc}")' in rule
    assert '(global-name-prefix "com.apple.pasteboard.")' in rule  # .1, .find, ...
    assert "lsd" not in rule and "launchservicesd" not in rule
    assert "distributed_notifications" not in rule


def test_network_rules_differ_only_as_documented() -> None:
    plugin, engraver = E.sandbox_profile("/x"), confine.write_confined_profile("/x")
    assert "(deny network-outbound)\n" in engraver  # everything, Unix sockets included
    assert "(deny network-outbound (remote ip))\n" in plugin
    assert f'(deny network-outbound (literal "{confine.MDNS_SOCKET}"))' in plugin
    assert "(deny network-outbound)\n" not in plugin


@macos_only
@pytest.mark.parametrize("kind", sorted(PROFILES))
def test_denied_mach_services_cannot_be_looked_up(tmp_path: Path, kind: str) -> None:
    outside = _lookup(DENIED + STILL_REACHABLE)
    inside = _lookup(DENIED + STILL_REACHABLE, PROFILES[kind](str(tmp_path)))
    present = [n for n in DENIED if outside[n] == 0]
    # cfprefsd exists in every session, so the test always checks something
    assert "com.apple.cfprefsd.agent" in present, outside
    for name in present:
        assert inside[name] == NOT_PRIVILEGED, (name, inside[name])
    for name in DENIED:
        assert inside[name] in (NOT_PRIVILEGED, UNKNOWN_SERVICE), (name, inside[name])
    # documented as reachable: if this changes, ADR-0005 and SECURITY.md must change too
    for name in STILL_REACHABLE:
        assert inside[name] == outside[name], (name, inside[name], outside[name])


@macos_only
def test_pasteboard_is_denied_by_prefix(tmp_path: Path) -> None:
    """Every pasteboard service name, not just `.1`, is covered."""
    names = ("com.apple.pasteboard.1", "com.apple.pasteboard.musicascript-test-190")
    inside = _lookup(names, E.sandbox_profile(str(tmp_path)))
    assert set(inside.values()) <= {NOT_PRIVILEGED, UNKNOWN_SERVICE}
    if _lookup(names[:1])[names[0]] == 0:  # a GUI session: the clipboard service exists
        assert inside[names[0]] == NOT_PRIVILEGED


@macos_only
def test_plugin_worker_cannot_connect_to_the_mdnsresponder_socket(tmp_path: Path) -> None:
    """Unix-domain sockets are not covered by `(remote ip)`; DNS goes through this one. The
    connect is made without sending anything, so no DNS query happens either way."""
    if not os.path.exists(confine.MDNS_SOCKET):
        pytest.skip("no mDNSResponder socket on this machine")
    code = (
        "import socket, sys\n"
        "s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "try:\n    s.connect(sys.argv[1])\nexcept OSError as e:\n    print(e.errno)\n"
        "else:\n    print(0)\nfinally:\n    s.close()\n"
    )
    cmd = [sys.executable, "-I", "-c", code, confine.MDNS_SOCKET]
    prof = E.sandbox_profile(str(tmp_path))
    run = [confine.SANDBOX_EXEC, "-p", prof, *cmd]
    out = subprocess.run(run, capture_output=True, text=True, timeout=60, check=True).stdout
    assert int(out) in (errno.EPERM, errno.EACCES), out
    # the plain process can connect: the rule, not a missing socket, is what blocked it
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(confine.MDNS_SOCKET)
    except OSError as e:
        pytest.skip(f"mDNSResponder socket not connectable outside the sandbox either ({e})")
    finally:
        s.close()


# ------------------------------------------------------------------ probe (fail closed)
def _without_mach_denies(write_dir: str) -> str:
    """The engraver profile minus its `mach-lookup` rule: writes confined, Mach open."""
    return confine.write_confined_profile(write_dir).replace(
        _mach_rule(confine.write_confined_profile(write_dir)) + "\n", ""
    )


@macos_only
@pytest.mark.parametrize("kind", sorted(PROFILES))
def test_probe_accepts_the_real_profiles(kind: str) -> None:
    assert confine.probe_write_confinement(confine.SANDBOX_EXEC, PROFILES[kind]) is None


@macos_only
def test_probe_fails_closed_when_the_mach_deny_is_not_enforced() -> None:
    why = confine.probe_write_confinement(confine.SANDBOX_EXEC, _without_mach_denies)
    assert why is not None and "Mach service" in why


@macos_only
def test_plugin_jobs_are_refused_when_the_mach_deny_is_not_enforced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(E, "sandbox_profile", _without_mach_denies)
    monkeypatch.setattr(E, "_probe_cache", {})
    with pytest.raises(E.ConfinementUnavailableError, match="Mach service"):
        E.check_confinement(confine.SANDBOX_EXEC)


@macos_only
def test_probe_fails_closed_without_its_preferences_writer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(confine, "DEFAULTS", str(tmp_path / "no-such-defaults"))
    why = confine.probe_write_confinement(confine.SANDBOX_EXEC, confine.write_confined_profile)
    assert why is not None and "missing" in why


# ------------------------------------------------------------------ probe positive control (#211)
@pytest.mark.parametrize("kind", sorted(PROFILES))
def test_without_mach_denies_drops_only_the_mach_rule(kind: str) -> None:
    prof = PROFILES[kind]("/tmp/job")
    stripped = confine.without_mach_denies(prof)
    assert "mach-lookup" not in stripped
    assert stripped == prof.replace(_mach_rule(prof) + "\n", "")
    assert "(deny file-write*)" in stripped  # the control write stays confined


@macos_only
def test_probe_fails_closed_when_the_writer_silently_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `true` exits 0 and writes nothing, like `defaults` would under a deny: without the
    # positive control the probe would wrongly report the deny as enforced.
    monkeypatch.setattr(confine, "DEFAULTS", "/usr/bin/true")
    why = confine.probe_write_confinement(confine.SANDBOX_EXEC, confine.write_confined_profile)
    assert why is not None and "even without them" in why
