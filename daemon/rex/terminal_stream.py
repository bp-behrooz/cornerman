"""Rex terminal data stream (`rex.data.terminal.v1`)."""

import base64
import json
import struct
import threading

from .endpoint import Endpoint
from .errors import RexApiError
from .ws_client import WsClient

_MAX_APC_CARRY = 65536


class RexTerminalStream:
    """Lazy `/api/data` reader for one Rex terminal block.

    Skips the opening `GHOSTSNP` binary snapshot (which only Ghostty can read),
    seeds the subscriber/ring-buffer once via `com.superlogical.terminal.format`,
    then strips nonce-tagged Rex APC markers and emits live VT output bytes.
    """

    def __init__(self, host, rex_session_id, block_id,
                 on_bytes, on_resize=None, on_theme=None, on_exit=None,
                 log=Endpoint.default_log):
        self.host = host
        self.rex_session_id = rex_session_id
        self.block_id = block_id
        self.on_bytes = on_bytes
        self.on_resize = on_resize
        self.on_theme = on_theme
        self.on_exit = on_exit
        self.log = log

        self._stop = threading.Event()
        self._thread = None
        self._ws_lock = threading.Lock()
        self._ws = None
        self._token = None
        self._nonce = None
        self._marker = b""
        self._bytes_received = 0
        self._skipping_snapshot = True
        self._stream_size = None
        self._carry = b""
        self._seeded = threading.Event()

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._seeded.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def wait_seeded(self, timeout=2.0):
        return self._seeded.wait(timeout=timeout)

    def stop(self):
        with self._ws_lock:
            self._stop.set()
            ws = self._ws
            self._ws = None
        if ws is not None:
            ws.close(1000, "")
        self._seeded.set()

    def _run(self):
        fresh = True
        last_error = None
        while not self._stop.is_set():
            endpoint = self.host.active_endpoint()
            ctrl = self.host.control
            if endpoint is None or ctrl is None:
                self._stop.wait(0.5)
                continue
            try:
                if fresh or not self._token:
                    ctrl.call("session.attach", {"session_id": self.rex_session_id}, timeout=8.0)
                    payload, _ = ctrl.call("data.connect", {
                        "session_id": self.rex_session_id,
                        "block_id": self.block_id,
                        "data_ref_id": "terminal",
                        "subprotocol": "rex.data.terminal.v1",
                    }, timeout=8.0)
                    ticket_b64 = payload["ticket"]
                    raw_ticket = base64.urlsafe_b64decode(
                        ticket_b64 + "=" * (-len(ticket_b64) % 4)
                    )
                    self._bytes_received = 0
                    self._skipping_snapshot = True
                    self._stream_size = None
                    self._carry = b""
                    self._nonce = None
                    self._marker = b""
                    handshake = b"\x01" + raw_ticket
                else:
                    handshake = struct.pack("<B16sQ", 0x02, self._token, self._bytes_received)

                ws = WsClient.connect(
                    endpoint, "/api/data", subprotocol="rex.data.terminal.v1", timeout=8.0
                )
                with self._ws_lock:
                    if self._stop.is_set():
                        ws_to_close = ws
                        ws = None
                    else:
                        self._ws = ws
                        ws_to_close = None
                if ws_to_close is not None:
                    ws_to_close.close(1000, "")
                    break
                ws.send_binary(handshake)
                msg = ws.recv(timeout=8.0)
                if not msg or msg[0] != "binary":
                    ws.close()
                    fresh = True
                    self._stop.wait(0.5)
                    continue
                welcome = msg[1]
                if not welcome or welcome[0] != 0x81 or len(welcome) < 32:
                    self._token = None
                    ws.close()
                    fresh = True
                    self._stop.wait(0.5)
                    continue

                self._token = welcome[1:17]
                last_error = None
                nonce = struct.unpack_from("<Q", welcome, 24)[0]
                self._nonce = nonce
                self._marker = f"\x1b_rex1;{nonce};".encode("ascii")

                while not self._stop.is_set():
                    try:
                        frame = ws.recv(timeout=1.0)
                    except TimeoutError:
                        continue
                    if frame is None:
                        break
                    kind, data = frame
                    if kind != "binary" or not data:
                        continue
                    self._feed(data)
                    self._bytes_received += len(data)

                if self._stop.is_set():
                    break
                fresh = False
            except RexApiError as e:
                if e.code in ("not_found", "session_not_found"):
                    break
                fresh = True
                err = str(e)
                if err != last_error:
                    last_error = err
                    self.log(f"rex data stream {self.block_id}: {err}")
            except Exception as e:
                if not self._stop.is_set():
                    err = str(e)
                    if err != last_error:
                        last_error = err
                        self.log(f"rex data stream {self.block_id}: {err}")
                fresh = False
            finally:
                with self._ws_lock:
                    ws = self._ws
                    self._ws = None
                if ws is not None:
                    ws.close(1000 if self._stop.is_set() else 1001, "")
            if not self._stop.is_set():
                self._stop.wait(0.8)
        self._seeded.set()

    def _feed(self, chunk):
        buf = (self._carry + chunk) if self._carry else chunk
        self._carry = b""
        marker = self._marker
        while buf:
            idx = buf.find(marker)
            if idx < 0:
                keep = Endpoint.partial_suffix(buf, marker)
                emit_len = len(buf) - keep
                if not self._skipping_snapshot and emit_len > 0:
                    self.on_bytes(buf[:emit_len])
                self._carry = buf[emit_len:]
                return
            if not self._skipping_snapshot and idx > 0:
                self.on_bytes(buf[:idx])
            st = buf.find(b"\x1b\\", idx + len(marker))
            if st < 0:
                tail = buf[idx:]
                if len(tail) > _MAX_APC_CARRY:
                    buf = buf[idx + len(marker):]
                    continue
                self._carry = tail
                return
            json_bytes = buf[idx + len(marker):st]
            self._handle_apc(json_bytes)
            buf = buf[st + 2:]

    def _handle_apc(self, raw):
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            return
        if not isinstance(obj, dict):
            return
        mtype = obj.get("type")
        if mtype == "resize":
            try:
                cols = max(1, min(1000, int(obj.get("cols") or 80)))
                rows = max(1, min(500, int(obj.get("rows") or 24)))
            except (TypeError, ValueError):
                return
            size_changed = self._stream_size != (cols, rows)
            self._stream_size = (cols, rows)
            if self.on_resize:
                self.on_resize(cols, rows)
            if self._skipping_snapshot:
                self._skipping_snapshot = False
                self._seed_screen()
            elif size_changed:
                self._seed_screen()
        elif mtype == "theme":
            if self.on_theme:
                self.on_theme(obj)
        elif mtype == "child_exited":
            if self.on_exit:
                self.on_exit(obj.get("exit_code"))

    def _seed_screen(self):
        """Fetch an exact VT redraw of the current screen once GHOSTSNP finishes."""
        ctrl = self.host.control
        if ctrl is not None:
            try:
                res, _ = ctrl.call("com.superlogical.terminal.format", {
                    "session_id": self.rex_session_id,
                    "block_id": self.block_id,
                    "args": {
                        "format": "vt",
                        "extra_cursor": True,
                        "extra_modes": True,
                        "extra_style": True,
                        "extra_scrolling_region": True,
                        "extra_charsets": True,
                        "extra_keyboard": True,
                        "extra_tabstops": True,
                    },
                }, timeout=5.0)
                content = (res or {}).get("content") or ""
                # Full soft/screen reset before applying Rex's VT snapshot.
                seed = b"\x1b[2J\x1b[H" + content.encode("utf-8", "replace")
                self.on_bytes(seed, reset=True)
            except Exception as e:
                self.log(f"rex format seed {self.block_id} failed: {e}")
        self._seeded.set()
