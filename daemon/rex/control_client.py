"""Rex control channel (`rex.control.v1`) RPC + event client."""

import json
import queue
import threading

from .endpoint import REX_API_REVISION, Endpoint
from .errors import RexApiError
from .ws_client import WsClient


class RexControlClient:
    """Thread-safe RPC + event client over `/api/control`."""

    def __init__(self, endpoint, on_event=None, on_close=None,
                 reconnect_token=None, client_label=None, log=Endpoint.default_log):
        self.endpoint = endpoint
        self.on_event = on_event
        self.on_close = on_close
        self.reconnect_token = reconnect_token
        self.client_label = client_label or "cornerman"
        self.log = log
        self.ws = None
        self.welcome = None
        self.client_id = None
        self.api_revision = 0
        self._next_id = 1
        self._id_lock = threading.Lock()
        self._pending = {}
        self._pending_lock = threading.Lock()
        self._events = queue.Queue(maxsize=4096)
        self._stop = threading.Event()
        self._reader_thread = None
        self._event_thread = None

    def connect(self, timeout=10.0):
        ws = WsClient.connect(
            self.endpoint, "/api/control", subprotocol="rex.control.v1", timeout=timeout
        )
        try:
            hello = {
                "type": "hello",
                "api_revision": REX_API_REVISION,
                "client": {
                    "kind": "app",
                    "platform": "linux",
                    "name": "cornerman",
                    "label": str(self.client_label)[:40],
                },
            }
            if self.reconnect_token:
                hello["reconnect_token"] = self.reconnect_token
            # Keep hello compact (< 512 bytes) as requested by the protocol.
            ws.send_text(json.dumps(hello, separators=(",", ":")))

            msg = ws.recv(timeout=timeout)
            if not msg or msg[0] != "text":
                raise ConnectionError("expected welcome from Rex server")
            welcome = json.loads(msg[1])
            if not isinstance(welcome, dict) or welcome.get("type") != "welcome":
                mtype = welcome.get("type") if isinstance(welcome, dict) else type(welcome).__name__
                raise ConnectionError(f"unexpected handshake message: {mtype!r}")
        except Exception:
            ws.close()
            raise

        self.ws = ws
        self.welcome = welcome
        self.api_revision = int(welcome.get("api_revision") or 0)
        client = welcome.get("client")
        if not isinstance(client, dict):
            client = {}
        self.client_id = client.get("id") or client.get("client_id")
        if client.get("reconnect_token"):
            self.reconnect_token = client["reconnect_token"]

        self._stop.clear()
        self._event_thread = threading.Thread(target=self._event_loop, daemon=True)
        self._event_thread.start()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()
        return welcome

    def call(self, method, payload=None, timeout=10.0):
        ws = self.ws
        if ws is None or ws.closed:
            raise ConnectionError("control connection closed")
        with self._id_lock:
            req_id = str(self._next_id)
            self._next_id += 1
        entry = {"event": threading.Event(), "response": None, "error": None}
        with self._pending_lock:
            self._pending[req_id] = entry
        req = {"type": "request", "id": req_id, "method": method}
        if payload is not None:
            req["payload"] = payload
        try:
            ws.send_text(json.dumps(req))
        except Exception:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise
        if not entry["event"].wait(timeout=timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise TimeoutError(f"Rex RPC {method} timed out")
        if entry["error"] is not None:
            raise entry["error"]
        resp = entry["response"]
        if "error" in resp and isinstance(resp["error"], dict):
            err = resp["error"]
            raise RexApiError(
                err.get("code", "internal"),
                err.get("message", "error"),
                int(err.get("status", 500)),
            )
        return resp.get("payload"), int(resp.get("seq") or 0)

    def _fail_all(self, exc):
        with self._pending_lock:
            items = list(self._pending.values())
            self._pending.clear()
        for entry in items:
            entry["error"] = exc
            entry["event"].set()

    def _read_loop(self):
        reason = "closed"
        try:
            while not self._stop.is_set():
                ws = self.ws
                if ws is None:
                    break
                try:
                    msg = ws.recv(timeout=1.0)
                except TimeoutError:
                    continue
                if msg is None:
                    break
                kind, raw = msg
                if kind != "text":
                    continue
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                mtype = obj.get("type")
                if mtype == "response":
                    rid = obj.get("id")
                    with self._pending_lock:
                        entry = self._pending.pop(rid, None)
                    if entry is not None:
                        entry["response"] = obj
                        entry["event"].set()
                elif mtype == "event":
                    payload = obj.get("payload")
                    if isinstance(payload, dict):
                        try:
                            self._events.put_nowait(payload)
                        except queue.Full:
                            pass
        except Exception as e:
            reason = str(e)
        finally:
            self._fail_all(ConnectionError(reason))
            try:
                self._events.put_nowait(None)
            except queue.Full:
                pass
            if self.on_close and not self._stop.is_set():
                self.on_close(reason)

    def _event_loop(self):
        while not self._stop.is_set():
            try:
                ev = self._events.get(timeout=0.5)
            except queue.Empty:
                continue
            if ev is None:
                break
            if self.on_event:
                try:
                    self.on_event(ev)
                except Exception as e:
                    self.log(f"rex event handler error: {e}")

    def close(self, clean=True):
        self._stop.set()
        ws = self.ws
        self.ws = None
        if ws is not None:
            if clean:
                ws.close(1000, "bye")
            else:
                try:
                    ws.sock.close()
                except OSError:
                    pass
        try:
            self._events.put_nowait(None)
        except queue.Full:
            pass
        self._fail_all(ConnectionError("stopped"))
