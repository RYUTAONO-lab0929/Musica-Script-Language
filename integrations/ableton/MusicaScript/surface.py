"""The Control Surface Live instantiates. Only this module imports Live's own modules.

Exercised on Live 12.4.16 by the ADR-0004 smoke test (docs/evidence/15-ableton-live.md):
the `_Framework.ControlSurface` base class, `song()`, `update_display()` being called
periodically (the bridge served requests) and `log_message` (lines in Live's Log.txt).
MIDI clips with notes were written, but whether through `Live.Clip.MidiNoteSpecification`
or the legacy `set_notes` path was not recorded; `show_message` was not checked.
"""

# `_Framework` ships with Live's MIDI Remote Scripts (present in Live 12.4.16). If it is
# missing, the import fails and Live does not load the script (it then never listens and
# writes no token).
from _Framework.ControlSurface import ControlSurface

from . import config
from .commands import LiveCommands
from .protocol import Dispatcher
from .server import BridgeServer


def _note_spec_factory():
    try:
        import Live  # noqa: F401  (Live's embedded module)

        spec = Live.Clip.MidiNoteSpecification
    except Exception:
        return None

    def make(pitch, start, duration, velocity):
        return spec(pitch=pitch, start_time=start, duration=duration, velocity=velocity, mute=False)

    return make


def _live_version():
    try:
        import Live

        app = Live.Application.get_application()
        return "%d.%d.%d" % (
            app.get_major_version(),
            app.get_minor_version(),
            app.get_bugfix_version(),
        )
    except Exception:
        return None


class MusicaScriptSurface(ControlSurface):
    def __init__(self, c_instance):
        ControlSurface.__init__(self, c_instance)
        self._server = None
        self._dir = config.ableton_dir()
        try:
            cfg, warnings = config.load_config(self._dir)
            for w in warnings:
                self.log_message("MusicaScript: " + w)
            token = config.new_token()
            config.write_token(self._dir, token)
            commands = LiveCommands(self.song(), _note_spec_factory(), _live_version())
            dispatcher = Dispatcher(token, cfg["test_set_name"], commands, self.log_message)
            self._server = BridgeServer(
                dispatcher, config.DEFAULT_HOST, cfg["port"], self.log_message
            )
            port = self._server.start()
            self.log_message("MusicaScript bridge listening on 127.0.0.1:%d" % port)
            self.show_message("MusicaScript bridge ready on port %d" % port)
        except Exception as exc:
            # fail closed: no server, no token left behind
            self._server = None
            config.remove_token(self._dir)
            self.log_message("MusicaScript bridge did not start: %s" % type(exc).__name__)
            self.show_message("MusicaScript bridge did not start (see Log.txt)")

    def update_display(self):
        ControlSurface.update_display(self)
        if self._server is None:
            return
        try:
            self._server.poll()
        except Exception as exc:
            self.log_message("MusicaScript bridge poll error: %s" % type(exc).__name__)

    def disconnect(self):
        if self._server is not None:
            self._server.stop()
            self._server = None
        config.remove_token(self._dir)
        ControlSurface.disconnect(self)
