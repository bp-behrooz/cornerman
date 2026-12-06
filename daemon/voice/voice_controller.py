"""VoiceController: owns the mic, the speaker, and their transitions."""

import threading
import time

from daemon.core.env import DaemonEnv

from .errors import AlreadyRecording, RecorderFailed
from .speech_queue import SpeechQueue
from .speech_text import SpeechText
from .tts_config import TtsConfig


class VoiceController:
    """The one owner of the mic, the speaker, and their transitions.

    Agents publish OSC records; only this controller may turn one into audio.
    PTT is exclusive and preemptive: starting a take cancels speech and clears
    the queue, and announcements during recording/transcription are dropped.
    See docs/state.md for the transition table.
    """

    def __init__(self, recorder, speaker):
        self.recorder = recorder
        self.speaker = speaker
        self.speech = SpeechQueue(speaker)
        self._lock = threading.Lock()
        self._ptt_lock = threading.Lock()
        self._recording_session = None
        self._transcribing_session = None
        self._focused = None
        self._starting = False
        self._take_id = 0
        self._last_announced = {}   # session -> (id, state, text)

    def start(self):
        self.speech.start()

    # --- focus ---------------------------------------------------------
    def focus(self, session):
        session = str(session or "").strip() or None
        with self._lock:
            self._focused = session
        if session:
            dropped = self.speech.drop_session(session)
            if dropped:
                DaemonEnv.log(f"tts: dropped {dropped} pending item(s) for focused {session}")
        return session

    def focused(self):
        with self._lock:
            return self._focused

    def is_recording(self):
        with self._lock:
            return bool(self._recording_session)

    # --- announcements -------------------------------------------------
    def observe(self, session, record):
        """Handle the session's current worst record."""
        if record and record.get("state") in ("blocked", "error"):
            return self.announce(session, record)
        self.forget(session)
        self.speech.drop_session(session)
        return False

    def forget(self, session):
        """A record was acked/cleared/killed: allow the next one to speak."""
        with self._lock:
            self._last_announced.pop(session, None)

    def announce(self, session, record):
        if not record or record.get("state") not in ("blocked", "error"):
            return False
        if not TtsConfig.tts_enabled():
            return False
        text = SpeechText.speakable(SpeechText.speech_text(record))
        useful = bool(text) and (record.get("state") == "error"
                                 or SpeechText.worth_speaking(text))
        if not useful:
            DaemonEnv.log(f"tts: skip {text!r} ({record.get('state')})")
            return False
        with self._lock:
            if self._recording_session or self._transcribing_session:
                DaemonEnv.log(f"tts: skip {text!r} (mic active: {session})")
                return False
            if self._focused and self._focused == session:
                DaemonEnv.log(f"tts: skip {text!r} (focused: {session})")
                return False
            signature = (record.get("id"), record.get("state"), text)
            if self._last_announced.get(session) == signature:
                DaemonEnv.log(f"tts: skip {text!r} (already spoken)")
                return False
            if self.speech.submit(session, record, text):
                self._last_announced[session] = signature
                return True
            return False

    # --- PTT -----------------------------------------------------------
    def _start_recording_locked(self, session, source=None):
        with self._lock:
            if self._recording_session:
                raise AlreadyRecording("already recording")
            self._take_id += 1
            take_id = self._take_id
            self._recording_session = session
            self._starting = True
        self.speech.clear()
        self.speaker.cancel()
        try:
            self.recorder.start(source)
        except Exception:
            with self._lock:
                if self._take_id == take_id:
                    self._recording_session = None
                    self._starting = False
            raise
        return take_id

    def _finish_start_check(self, take_id):
        deadline = time.time() + 0.15
        while time.time() < deadline:
            with self._lock:
                if self._take_id != take_id:
                    return True
            if not self.recorder.recording:
                break
            time.sleep(0.02)
        with self._lock:
            if self._take_id != take_id:
                return True
            self._starting = False
        with self._ptt_lock:
            with self._lock:
                if self._take_id != take_id:
                    return True
            if not self.recorder.recording and self.recorder.exit_code not in (0, None):
                self.recorder.stop()
                err = self.recorder.error or f"recorder exited ({self.recorder.exit_code})"
                with self._lock:
                    if self._take_id == take_id:
                        self._recording_session = None
                DaemonEnv.log(f"ptt: start failed: {err}")
                raise RecorderFailed(err)
        return True

    def start_recording(self, session, source=None):
        with self._ptt_lock:
            take_id = self._start_recording_locked(session, source)
        return self._finish_start_check(take_id)

    def _stop_recording_locked(self, session=None):
        with self._lock:
            self._take_id += 1
            self._starting = False
            session = self._recording_session or session
            self._recording_session = None
            self._transcribing_session = session
        pcm = self.recorder.stop()
        return session, pcm

    def stop_recording(self, session=None):
        """Release the mic and enter transcribing; caller must call finish()."""
        with self._ptt_lock:
            return self._stop_recording_locked(session)

    def toggle_recording(self, session, source=None):
        """Atomically stop an active take or start a new one."""
        with self._ptt_lock:
            with self._lock:
                active = bool(self._recording_session)
            if active:
                rec_name, pcm = self._stop_recording_locked(session)
                return "stop", rec_name, pcm
            if session is None:
                return "no_session", None, None
            take_id = self._start_recording_locked(session, source)
        self._finish_start_check(take_id)
        return "start", session, None

    def finish(self):
        with self._lock:
            self._transcribing_session = None

    # --- observation ---------------------------------------------------
    def snapshot(self):
        with self._lock:
            recording = self._recording_session
            transcribing = self._transcribing_session
            focused = self._focused
            starting = self._starting
        if recording and not starting and not self.recorder.recording:
            with self._lock:
                if self._recording_session == recording and not self._starting:
                    self._recording_session = None
            recording = None
        speech = self.speech.snapshot()
        if recording:
            mode, session = "recording", recording
        elif transcribing:
            mode, session = "transcribing", transcribing
        elif speech["speaking"]:
            mode, session = "speaking", speech["speaking"]["session"]
        else:
            mode, session = "idle", None
        return {"mode": mode, "session": session,
                "recording": bool(recording),
                "focused": focused,
                "speaking": speech["speaking"],
                "pending": speech["pending"],
                "tts": TtsConfig.tts_status()}

    def test_voice(self, text="Cornerman voice test"):
        with self._lock:
            if self._recording_session or self._transcribing_session:
                return {"ok": False, "available": True,
                        "error": "mic active; cannot test voice while recording"}
        text = SpeechText.speakable(text or "Cornerman voice test")
        vol = TtsConfig.current_volume()
        if not TtsConfig.tts_argv(text, volume=vol):
            return {"ok": False, "available": False,
                    "error": "no TTS engine (CORNERMAN_TTS_CMD / spd-say / espeak)",
                    "volume": vol}
        self.speech.speak_now(text)
        return {"ok": True, "available": True, "engine": TtsConfig.tts_engine(),
                "text": text, "volume": vol}
