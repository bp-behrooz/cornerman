"""Microphone recorder capturing raw s16le PCM into memory."""

import os
import select
import subprocess
import tempfile
import threading
import time

from daemon.core.env import DaemonEnv

from .audio_sources import AudioSources
from .audio_wav import SAMPLE_RATE, SAMPLE_WIDTH
from .errors import AlreadyRecording, NoRecorder

MAX_PTT_SECONDS = 30.0  # watchdog: a PTT that never gets a stop must not keep the mic


class Recorder:
    """One mic per host: capture raw s16le into memory until stop()."""

    def __init__(self):
        self._lock = threading.Lock()
        self.proc = None
        self.chunks = []
        self.started = 0.0
        self._thread = None
        self.errfile = None
        self.error = ""
        self.exit_code = None

    @property
    def recording(self):
        return self.proc is not None

    def start(self, source=None):
        resolved, note = AudioSources.resolve_source(source)
        if note:
            DaemonEnv.log(f"ptt: {note}")
        if resolved is None and note:
            argv = AudioSources._recorder_argv(None, use_env=False)
        else:
            argv = AudioSources.recorder_argv(resolved)
        if not argv:
            raise NoRecorder("no audio recorder (pw-record/parec/gst-launch-1.0/ffmpeg)")
        with self._lock:
            if self.proc is not None:
                raise AlreadyRecording("already recording")
            if self.errfile is not None:
                try:
                    self.errfile.close()
                except OSError:
                    pass
                self.errfile = None
            errfile = tempfile.TemporaryFile()
            try:
                proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=errfile)
            except Exception:
                try:
                    errfile.close()
                except OSError:
                    pass
                raise
            chunks = []
            self.errfile = errfile
            self.proc, self.chunks, self.started = proc, chunks, time.time()
            self.error = ""
            self.exit_code = None
            self._thread = threading.Thread(
                target=self._read, args=(proc, self.started, chunks), daemon=True,
            )
            self._thread.start()

    def _read(self, proc, started, chunks):
        deadline = started + MAX_PTT_SECONDS
        try:
            while True:
                left = deadline - time.time()
                if left <= 0:
                    break
                ready, _, _ = select.select([proc.stdout], [], [], min(left, 0.2))
                if not ready:
                    continue
                chunk = os.read(proc.stdout.fileno(), SAMPLE_RATE * SAMPLE_WIDTH // 10)
                if not chunk:
                    break
                chunks.append(chunk)
        except (OSError, ValueError):
            pass  # stopped while selecting/reading: the pipe is gone
        finally:
            self._reap(proc)

    def _reap(self, proc):
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        try:
            if proc.stdout:
                proc.stdout.close()
        except OSError:
            pass
        with self._lock:
            if self.proc is proc:
                self.exit_code = proc.returncode
                self.proc = None

    def stop(self):
        with self._lock:
            proc = self.proc
            thread = self._thread
            errfile = self.errfile
            chunks = self.chunks
            self.proc = None
            self._thread = None
            self.errfile = None
            self.chunks = []
            self.started = 0.0
        if proc is not None:
            self._reap(proc)
            with self._lock:
                if self.proc is None:
                    self.exit_code = proc.returncode
        if thread is not None:
            thread.join(timeout=2)
        if errfile is not None:
            try:
                errfile.seek(0)
                err = errfile.read()[-400:].decode(errors="replace").strip()
                with self._lock:
                    self.error = err
            finally:
                try:
                    errfile.close()
                except OSError:
                    pass
        return b"".join(chunks)
