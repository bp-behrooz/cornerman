"""Serial, bounded, per-agent deduped speech queue."""

import threading
import time

from daemon.core.env import DaemonEnv

from .tts_config import TtsConfig


class SpeechQueue:
    """The only queue: one utterance at a time, bounded, deduped per agent.

    Consumers submit eligible blocked/error records. Priority is error then
    blocked, oldest first. A newer record from the same agent replaces that
    agent's pending item. PTT clears the queue and cancels the active
    utterance, so speech can never overlap the microphone.
    """

    MIN_INTERVAL = 3.0
    MAX_PENDING = 4

    def __init__(self, speaker):
        self.speaker = speaker
        self._cond = threading.Condition(threading.Lock())
        self._pending = []
        self._active = None
        self._spoken = {}       # session -> (session, id, seq) last spoken
        self._last_at = 0.0
        self._stop = False
        self._thread = None

    def start(self):
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            self._thread = threading.Thread(target=self._worker, daemon=True,
                                            name="cornerman-speech")
            self._thread.start()

    def stop(self):
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        self.speaker.cancel()

    @staticmethod
    def _key(session, record):
        return (session, record.get("id"), record.get("seq"))

    def submit(self, session, record, text):
        key = self._key(session, record)
        with self._cond:
            if self._spoken.get(session) == key:
                return False
            if self._active is not None and self._key(self._active["session"], self._active) == key:
                return False
            self._pending = [p for p in self._pending
                             if p["session"] != session]
            self._pending.append({
                "session": session, "id": record.get("id"),
                "state": record.get("state"), "seq": record.get("seq"),
                "text": text, "at": time.time(),
            })
            self._pending.sort(key=lambda p: (
                0 if p["state"] == "error" else 1, p["at"]))
            if len(self._pending) > self.MAX_PENDING:
                drop_at = next((i for i, p in enumerate(self._pending)
                                if p["state"] != "error"), 0)
                dropped = self._pending.pop(drop_at)
                DaemonEnv.log(f"tts: queue full, dropped {dropped['session']} "
                              f"{dropped['state']} seq={dropped['seq']}")
            self._cond.notify_all()
        return True

    def drop_session(self, session):
        with self._cond:
            before = len(self._pending)
            self._pending = [p for p in self._pending
                             if p["session"] != session]
            dropped = before - len(self._pending)
            active = self._active
            if active is not None and active["session"] == session:
                self._active = None
                dropped += 1
                self._cond.notify_all()
        if active is not None and active["session"] == session:
            self.speaker.cancel()
        return dropped

    def drop_record(self, session, record_id):
        """A specific record was acknowledged; never speak it afterwards."""
        with self._cond:
            before = len(self._pending)
            self._pending = [p for p in self._pending
                             if not (p["session"] == session
                                     and p["id"] == record_id)]
            dropped = before - len(self._pending)
            active = self._active
            if (active is not None and active["session"] == session
                    and active["id"] == record_id):
                self._active = None
                dropped += 1
                self._cond.notify_all()
        if (active is not None and active["session"] == session
                and active["id"] == record_id):
            self.speaker.cancel()
        return dropped

    def clear(self):
        with self._cond:
            count = len(self._pending)
            self._pending = []
            active = self._active
            if active is not None:
                self._active = None
                count += 1
                self._cond.notify_all()
        if active is not None:
            self.speaker.cancel()
        return count

    def speak_now(self, text, session="cornerman_test_voice"):
        """Diagnostic/test utterance: replace the queue and speak immediately."""
        with self._cond:
            self._pending = [{
                "session": session, "id": None, "state": "error",
                "seq": time.time(), "text": text, "at": 0.0,
            }]
            self._active = None
            self._last_at = 0.0
            self._cond.notify_all()
        self.speaker.cancel()

    def snapshot(self):
        with self._cond:
            return {
                "speaking": ({"session": self._active["session"],
                              "text": self._active["text"]}
                             if self._active else None),
                "pending": [{"session": p["session"], "state": p["state"],
                             "seq": p["seq"]} for p in self._pending],
            }

    def _worker(self):
        while True:
            with self._cond:
                while not self._stop and not self._pending:
                    self._cond.wait()
                if self._stop:
                    return
                item = self._pending.pop(0)
                self._active = item
            with self._cond:
                while self._active is item and not self._stop:
                    wait = self.MIN_INTERVAL - (time.time() - self._last_at)
                    if wait <= 0:
                        break
                    self._cond.wait(timeout=wait)
                if self._stop:
                    self._active = None
                    return
                if self._active is not item:
                    continue
                gen = self.speaker.generation() if hasattr(self.speaker, "generation") else None
            try:
                DaemonEnv.log(f"tts: speaking {item['text']!r}")
                if gen is not None:
                    ok = self.speaker.speak(
                        item["text"], volume=TtsConfig.current_volume(), generation=gen
                    )
                else:
                    ok = self.speaker.speak(item["text"], volume=TtsConfig.current_volume())
            except Exception as e:
                DaemonEnv.log(f"tts: speak error: {e}")
                ok = False
            with self._cond:
                if self._active is item:
                    self._active = None
                if ok:
                    self._spoken[item["session"]] = self._key(
                        item["session"], item)
                    self._last_at = time.time()
                self._cond.notify_all()
