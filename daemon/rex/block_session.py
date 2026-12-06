"""RexBlockSession (duck-typed Cornerman Session backed by a Rex terminal block)."""

import json
import re
import threading
import time

from daemon.osc7501 import RecordStore

from .endpoint import ENTER_DELAY, KEYS, REX_PREVIEW_COLS, REX_PREVIEW_ROWS, RING, Endpoint
from .terminal_stream import RexTerminalStream

_MODE_RE = re.compile(rb"\x1b\[\?([0-9;]+)([hl])")


class RexBlockSession:
    """Projects one remote Rex terminal block as a Cornerman session."""

    def __init__(self, name, host, rex_session_id, rex_block_id,
                 rex_session_label="", block_label="shell",
                 voice=None, log=Endpoint.default_log):
        self.name = name
        self.host = host
        self.rex_session_id = rex_session_id
        self.rex_block_id = rex_block_id
        self.rex_session_label = rex_session_label or rex_session_id
        self.block_label = block_label or "shell"
        self.voice = voice
        self.log = log

        self.store = RecordStore()
        self.output = b""
        self.alive = True
        self.exit = None
        self.cols = 120
        self.rows = 30
        self.theme = "dark"
        self.title = ""
        self.cwd = ""
        self.lock = threading.Lock()
        self.subs = []
        self._subs_lock = threading.Lock()
        self.finished = None
        self._finished_seq = 0
        self._mode_tail = b""
        self.modes = set()
        self._stream = None
        self._owned = False
        self._desired_size = None
        self._own_gen = 0
        self._own_lock = threading.Lock()
        self._write_lock = threading.Lock()

    def is_alive(self):
        with self.lock:
            return bool(self.alive)

    def writable(self):
        with self.lock:
            return bool(self.alive and self.host.control is not None)

    def tab_label(self):
        if self.block_label and self.block_label.lower() != "shell":
            return self.block_label
        if self.title:
            return self.title
        return self.block_label or self.rex_block_id or "shell"

    def display_label(self):
        if self.block_label and self.block_label.lower() != "shell":
            return f"{self.rex_session_label} · {self.block_label}"
        if self.title:
            return f"{self.rex_session_label} · {self.title}"
        return self.rex_session_label

    def summary_extra(self):
        with self.lock:
            return {
                "source": "rex",
                "host_id": self.host.id,
                "host_label": self.host.label,
                "rex_session_id": self.rex_session_id,
                "rex_session_label": self.rex_session_label,
                "rex_block_id": self.rex_block_id,
                "rex_block_label": self.tab_label(),
                "label": self.display_label(),
                "title": self.title,
                "cwd": self.cwd,
            }

    def worst(self):
        with self.lock:
            return self.store.worst()

    def status(self):
        with self.lock:
            return {
                "seq": self.store.seq,
                "session": self.name,
                "alive": self.alive,
                "exit": self.exit,
                "records": self.store.snapshot(),
                "finished": self.finished,
                "cols": self.cols,
                "rows": self.rows,
                "theme": self.theme,
            }

    def tail(self):
        with self.lock:
            if self.output:
                return self.output.decode("utf-8", "replace")
        ctrl = self.host.control
        if ctrl is not None and self.is_alive():
            try:
                res, _ = ctrl.call("com.superlogical.terminal.format", {
                    "session_id": self.rex_session_id,
                    "block_id": self.rex_block_id,
                    "args": {"format": "text", "trim": True},
                }, timeout=3.0)
                return (res or {}).get("content") or ""
            except Exception:
                pass
        return ""

    def mouse_enabled(self):
        with self.lock:
            return any(code in self.modes for code in (1000, 1002, 1003))

    def _track_modes(self, data):
        if not data:
            return
        buf = self._mode_tail + data
        for numbers, set_mode in _MODE_RE.findall(buf):
            on = set_mode == b"h"
            for number in numbers.split(b";"):
                try:
                    code = int(number)
                except ValueError:
                    continue
                if code in (47, 1000, 1002, 1003, 1006, 1047, 1049, 2004):
                    if on:
                        self.modes.add(code)
                    else:
                        self.modes.discard(code)
        self._mode_tail = buf[-32:]

    def _broadcast_status(self):
        payload = json.dumps({"type": "status", **self.status()})
        with self._subs_lock:
            subs = list(self.subs)
        for s in subs:
            s.send_text(payload)

    def _broadcast_exit(self, code):
        payload = json.dumps({"type": "exit", "code": code})
        with self._subs_lock:
            subs = list(self.subs)
        for s in subs:
            s.send_text(payload)

    def broadcast_scroll(self, delta):
        payload = json.dumps({"type": "scroll", "delta": delta,
                              "mouse": self.mouse_enabled()})
        with self._subs_lock:
            subs = list(self.subs)
        for s in subs:
            s.send_text(payload)

    def _note_finished(self, before, after):
        if after and after.get("state") in ("working", "blocked", "error", "done"):
            self.finished = None
        if not before or before.get("state") not in ("working", "blocked"):
            return
        if not after or after.get("state") != "idle":
            return
        self._finished_seq += 1
        self.finished = {
            "id": "finished",
            "state": "done",
            "msg": after.get("msg") or before.get("msg") or "finished",
            "title": after.get("title") or before.get("title"),
            "seq": self.store.seq,
            "finished_seq": self._finished_seq,
            "at": time.time(),
        }
        self.log(f"rex session {self.name}: finished (idle) — {self.finished['msg']!r}")

    def apply_rex_status(self, rid, record):
        if not isinstance(record, dict) or "state" not in record:
            return
        with self.lock:
            before = self.store.worst()
            changed = self.store.apply_record(rid or "", record["state"], record)
            if changed:
                self._note_finished(before, self.store.worst())
            worst = self.store.worst()
        if changed:
            self._broadcast_status()
            if self.voice is not None:
                self.voice.observe(self.name, worst)

    def remove_rex_statuses(self, ids):
        with self.lock:
            changed = self.store.remove_ids(ids)
        if changed:
            self._broadcast_status()

    def seed_statuses(self, records):
        """Apply snapshot from `com.superlogical.terminal.program_status`."""
        with self.lock:
            changed = False
            for rec in records or ():
                if not isinstance(rec, dict) or "state" not in rec:
                    continue
                rid = rec.get("id") or ""
                if self.store.apply_record(rid, rec["state"], rec):
                    changed = True
            worst = self.store.worst()
        if changed:
            self._broadcast_status()
            if self.voice is not None:
                self.voice.observe(self.name, worst)

    def mark_exited(self, code):
        with self.lock:
            self.store.drop_transient()
            self.exit = code
            self.alive = False
        self._broadcast_status()
        self._broadcast_exit(code)
        if self.voice is not None:
            self.voice.forget(self.name)
            self.voice.speech.drop_session(self.name)

    def mark_closed(self):
        self.reset_ownership()
        with self.lock:
            self.store.clear()
            self.alive = False
        self._broadcast_status()
        self._broadcast_exit(self.exit)
        if self.voice is not None:
            self.voice.forget(self.name)
            self.voice.speech.drop_session(self.name)
        self._stop_stream()

    def write(self, text, enter=True, paste=None):
        with self._write_lock:
            ctrl = self.host.control
            if ctrl is None or not self.is_alive():
                raise BrokenPipeError("rex session gone")
            text = str(text or "")
            if enter and text:
                # Use Rex's `paste` event so Rex handles bracketed paste (mode 2004)
                # accurately even when no preview stream is open, then send CR separately.
                ctrl.call("block.event", {
                    "session_id": self.rex_session_id,
                    "block_id": self.rex_block_id,
                    "event": {"type": "paste", "payload": {"text": text}},
                }, timeout=5.0)
                time.sleep(ENTER_DELAY)
                ctrl.call("com.superlogical.terminal.write", {
                    "session_id": self.rex_session_id,
                    "block_id": self.rex_block_id,
                    "args": {"data": "\r"},
                }, timeout=5.0)
                return
            data = "\r" if enter else text
            if not data:
                return
            ctrl.call("com.superlogical.terminal.write", {
                "session_id": self.rex_session_id,
                "block_id": self.rex_block_id,
                "args": {"data": data},
            }, timeout=5.0)

    def send_key(self, key, repeat=1):
        seq = KEYS[key] * repeat
        self.write(seq, enter=False)

    def reset_ownership(self):
        with self._own_lock:
            self._own_gen += 1
            self._owned = False
            self._desired_size = None

    def claim_preview(self, cols=REX_PREVIEW_COLS, rows=REX_PREVIEW_ROWS):
        """Claim Rex block ownership and resize it to the Cornerman preview grid."""
        cols = max(20, min(500, int(cols)))
        rows = max(5, min(200, int(rows)))
        with self._own_lock:
            ctrl = self.host.control
            if ctrl is None or not self.is_alive():
                return False
            if self._owned and self._desired_size == (cols, rows):
                return True
            was_owned = self._owned
            gen = self._own_gen

        try:
            if not was_owned:
                ctrl.call("session.attach", {"session_id": self.rex_session_id}, timeout=5.0)
            ctrl.call("com.superlogical.terminal.resize", {
                "session_id": self.rex_session_id,
                "block_id": self.rex_block_id,
                "args": {"columns": cols, "rows": rows},
            }, timeout=5.0)
            ctrl.call("session.own_block", {
                "session_id": self.rex_session_id,
                "block_ids": [self.rex_block_id],
                "mode": "take",
            }, timeout=5.0)
        except Exception as e:
            self.log(f"rex claim_preview {self.rex_block_id} failed: {e}")
            return False

        with self._own_lock:
            if self._own_gen != gen or not self.is_alive():
                try:
                    ctrl.call("session.disown_block", {
                        "session_id": self.rex_session_id,
                        "block_ids": [self.rex_block_id],
                    }, timeout=5.0)
                except Exception:
                    pass
                return False
            self._owned = True
            self._desired_size = (cols, rows)
            return True

    def release_preview(self):
        """Give up block ownership so the desktop Rex client regains its own size."""
        with self._own_lock:
            if not self._owned:
                return False
            ctrl = self.host.control
            if ctrl is None:
                self._own_gen += 1
                self._owned = False
                self._desired_size = None
                return False
            gen = self._own_gen

        try:
            ctrl.call("session.disown_block", {
                "session_id": self.rex_session_id,
                "block_ids": [self.rex_block_id],
            }, timeout=5.0)
        except Exception as e:
            self.log(f"rex release_preview {self.rex_block_id} failed: {e}")
            return False

        with self._own_lock:
            if self._own_gen == gen:
                self._own_gen += 1
                self._owned = False
                self._desired_size = None
        return True

    def resize(self, cols, rows):
        self.claim_preview(cols, rows)

    def ack(self, rid=None, finished=False):
        with self.lock:
            if finished:
                changed = self.store.clear_finished()
                if self.finished is not None:
                    self.finished = None
                    changed = True
            elif rid is not None:
                key = "" if rid == "(root)" else str(rid)
                changed = self.store.apply_record(key, "clear")
            else:
                changed = False
        if changed:
            self._broadcast_status()
        return changed

    def kill(self):
        ctrl = self.host.control
        if ctrl is None:
            return False
        try:
            ctrl.call("block.close", {
                "session_id": self.rex_session_id,
                "block_id": self.rex_block_id,
            }, timeout=5.0)
            return True
        except Exception as e:
            self.log(f"rex block.close {self.rex_block_id} failed: {e}")
            return False

    def _on_stream_bytes(self, data, reset=False):
        if not data:
            return
        with self.lock:
            self._track_modes(data)
            if reset:
                self.output = data[-RING:]
            else:
                self.output = (self.output + data)[-RING:]
        with self._subs_lock:
            subs = list(self.subs)
        for s in subs:
            s.send_binary(data)

    def _on_stream_resize(self, cols, rows):
        changed = False
        with self.lock:
            if (self.cols, self.rows) != (cols, rows):
                self.cols, self.rows = cols, rows
                changed = True
        if changed:
            self._broadcast_status()

    def _on_stream_theme(self, obj):
        scheme = str(obj.get("scheme") or "").strip().lower()
        if scheme not in ("dark", "light"):
            return
        changed = False
        with self.lock:
            if self.theme != scheme:
                self.theme = scheme
                changed = True
        if changed:
            self._broadcast_status()

    def _ensure_stream_locked(self):
        if self._stream is not None or not self.is_alive() or not self.subs:
            return None
        stream = RexTerminalStream(
            self.host,
            self.rex_session_id,
            self.rex_block_id,
            on_bytes=self._on_stream_bytes,
            on_resize=self._on_stream_resize,
            on_theme=self._on_stream_theme,
            on_exit=self.mark_exited,
            log=self.log,
        )
        self._stream = stream
        stream.start()
        return stream

    def _stop_stream(self):
        with self._subs_lock:
            stream = self._stream
            self._stream = None
        if stream is not None:
            stream.stop()

    def add_sub(self, ws, replay=False):
        with self._subs_lock:
            already_streaming = self._stream is not None
        with self.lock:
            history = self.output if (replay and already_streaming) else b""
        if history:
            ws.send_binary(history)
        ws.send_text(json.dumps({"type": "status", **self.status()}))
        with self._subs_lock:
            self.subs.append(ws)
            self._ensure_stream_locked()

    def remove_sub(self, ws):
        stream_to_stop = None
        empty = False
        with self._subs_lock:
            if ws in self.subs:
                self.subs.remove(ws)
            empty = len(self.subs) == 0
            if empty and self._stream is not None:
                stream_to_stop = self._stream
                self._stream = None
        if stream_to_stop is not None:
            stream_to_stop.stop()
        if empty and not self.host.is_active_preview(self.name):
            self.release_preview()

    def stop(self):
        self._stop_stream()
