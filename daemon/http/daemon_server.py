"""DaemonServer: HTTP/WebSocket server lifecycle and CLI entrypoint."""

import os
import signal
import sys
import threading
from http.server import ThreadingHTTPServer

from daemon.core.env import DaemonEnv
from daemon.core.sessions import Sessions
from daemon.core.ui_state import UiState
from daemon.input.stick_input import StickInput
from daemon.rex import RexManager
from daemon.voice import Recorder, Speaker, VoiceController

from .handler import Handler


class DaemonServer:
    """Wires subsystems together and runs the ThreadingHTTPServer."""

    @staticmethod
    def main(argv=None, version=None):
        if not version:
            raise ValueError("version is required")
        argv = sys.argv if argv is None else argv
        port = int(argv[1]) if len(argv) > 1 else 8734
        host = argv[2] if len(argv) > 2 else "127.0.0.1"
        token = DaemonEnv.cm_env(None, "TOKEN") or None

        if not StickInput.is_loopback(host) and not token:
            print(f"cornerman: refusing to bind {host} without CORNERMAN_TOKEN",
                  file=sys.stderr, flush=True)
            return 2

        recorder = Recorder()
        speaker = Speaker()
        voice = VoiceController(recorder, speaker)
        voice.start()
        rex = RexManager(voice=voice, log=DaemonEnv.log)
        sessions = Sessions(rex=rex, voice=voice)
        ui = UiState()
        stick = StickInput(sessions, voice)

        def factory(*a, **kw):
            return Handler(
                *a,
                sessions=sessions,
                token=token,
                ui=ui,
                voice=voice,
                stick=stick,
                version=version,
                **kw,
            )

        srv = ThreadingHTTPServer((host, port), factory)
        DaemonEnv.log(f"cornerman {version} listening on http://{host}:{port}")
        stick.start()
        xdg = os.environ.get("XDG_RUNTIME_DIR")
        DaemonEnv.log(
            f"audio env: uid={os.getuid()} user={os.environ.get('USER')} "
            f"XDG_RUNTIME_DIR={xdg} pipewire_socket="
            f"{bool(xdg and os.path.exists(os.path.join(xdg, 'pipewire-0')))}")

        shutting_down = threading.Event()

        def shutdown(_signum, _frame):
            if not shutting_down.is_set():
                shutting_down.set()
                threading.Thread(target=srv.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, shutdown)
        signal.signal(signal.SIGINT, shutdown)
        try:
            srv.serve_forever()
        finally:
            if shutting_down.is_set():
                DaemonEnv.log("shutdown signal received; stopping sessions")
            stick.stop()
            voice.speech.stop()
            voice.recorder.stop()
            sessions.stop_all()
            srv.server_close()
        return 0
