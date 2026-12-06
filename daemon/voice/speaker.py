"""Cancellable single-process TTS speaker."""

import os
import signal
import subprocess
import threading

from daemon.core.env import DaemonEnv

from .tts_config import TtsConfig


class Speaker:
    """Runs exactly one TTS engine process at a time, cancellable.

    Policy lives in VoiceController; this class only owns the subprocess so a
    take can terminate an utterance immediately and so two announcements can
    never overlap.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._generation = 0

    def generation(self):
        with self._lock:
            return self._generation

    def cancel(self):
        with self._lock:
            self._generation += 1
            proc, self._proc = self._proc, None
        self._kill(proc)

    def speak(self, text, volume=None, generation=None):
        """Speak one line synchronously; returns False if cancelled/unavailable."""
        vol = TtsConfig.current_volume() if volume is None else volume
        argv = TtsConfig.tts_argv(text, volume=vol)
        if not argv:
            return False
        with self._lock:
            if generation is None:
                generation = self._generation
            elif generation != self._generation:
                return False
        env = os.environ.copy()
        vol_str = str(vol)
        env["CORNERMAN_TTS_VOLUME"] = vol_str
        env["CORNEMAN_TTS_VOLUME"] = vol_str
        try:
            proc = subprocess.Popen(
                argv, env=env, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        with self._lock:
            cancelled = generation != self._generation
            if not cancelled:
                self._proc = proc
        if cancelled:
            self._kill(proc)
            return False
        timed_out = False
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            timed_out = True
            DaemonEnv.log("tts: engine timed out after 30s")
            self._kill(proc)
        else:
            if proc.returncode not in (0, None):
                DaemonEnv.log(f"tts: engine exited {proc.returncode}")
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
        return (not timed_out) and (generation == self._generation)

    @staticmethod
    def _kill(proc):
        if proc is None:
            return
        try:
            pgid = os.getpgid(proc.pid)
        except OSError:
            pgid = None
        try:
            if pgid is not None:
                os.killpg(pgid, signal.SIGTERM)
            else:
                proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                if pgid is not None:
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    proc.kill()
                proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
