"""RexManager: owns all registered Rex hosts and exposes their blocks to Cornerman."""

import queue
import threading

from .control_client import RexControlClient
from .endpoint import REX_PREVIEW_COLS, REX_PREVIEW_ROWS, Endpoint
from .rex_host import RexHost
from .ssh_tunnel import SshTunnel


class RexManager:
    """Owns all registered Rex hosts and exposes their blocks to Cornerman."""

    def __init__(self, voice=None, log=Endpoint.default_log):
        self.voice = voice
        self.log = log
        self._hosts = {}  # host_id -> RexHost
        self._lock = threading.Lock()
        self._active_preview = None
        self._active_preview_size = (REX_PREVIEW_COLS, REX_PREVIEW_ROWS)
        self._preview_q = queue.Queue()
        self._preview_thread = threading.Thread(
            target=self._preview_worker, daemon=True
        )
        self._preview_thread.start()

    def is_active_preview(self, session_name):
        with self._lock:
            return bool(session_name and self._active_preview == session_name)

    def set_active_preview(self, session_name, cols=REX_PREVIEW_COLS, rows=REX_PREVIEW_ROWS):
        name = str(session_name or "").strip() or None
        size = (max(20, min(500, int(cols))), max(5, min(200, int(rows))))
        with self._lock:
            if name == self._active_preview and (
                name is None or self._active_preview_size == size
            ):
                return
            prev = self._active_preview
            self._active_preview = name
            self._active_preview_size = size
            self._preview_q.put(("switch", prev, name, size[0], size[1]))

    def reclaim_preview_for_host(self, host):
        with self._lock:
            name = self._active_preview
            cols, rows = self._active_preview_size
        if name and host.get_session(name) is not None:
            self._preview_q.put(("claim", name, cols, rows))

    def _preview_worker(self):
        while True:
            item = self._preview_q.get()
            if item is None:
                return
            kind = item[0]
            try:
                if kind == "switch":
                    _, prev, name, cols, rows = item
                    if prev and prev != name and not self.is_active_preview(prev):
                        ps = self.get_session(prev)
                        if ps is not None:
                            ps.release_preview()
                    if name and self.is_active_preview(name):
                        ns = self.get_session(name)
                        if ns is not None:
                            ns.claim_preview(cols, rows)
                elif kind == "claim":
                    _, name, cols, rows = item
                    if self.is_active_preview(name):
                        ns = self.get_session(name)
                        if ns is not None:
                            ns.claim_preview(cols, rows)
            except Exception as e:
                self.log(f"rex preview worker error: {e}")

    def list_hosts(self):
        with self._lock:
            hosts = list(self._hosts.values())
        return [h.info() for h in sorted(hosts, key=lambda h: h.label.lower())]

    def put_host(self, label, endpoint, host_id=""):
        label = str(label or "").strip()[:64]
        endpoint = str(endpoint or "").strip()
        if not label:
            raise ValueError("label required")
        Endpoint.parse_endpoint(endpoint)
        hid = str(host_id or "").strip()[:32] or Endpoint.host_id_for(label, endpoint)

        host = RexHost(hid, label, endpoint, voice=self.voice, log=self.log, manager=self)
        with self._lock:
            old = self._hosts.get(hid)
            self._hosts[hid] = host
        if old is not None:
            old.stop()
        host.start()
        return host.info()

    def remove_host(self, host_id):
        hid = str(host_id or "").strip()
        with self._lock:
            host = self._hosts.pop(hid, None)
        if host is None:
            return False
        host.stop()
        return True

    def test_host(self, endpoint, timeout=12.0):
        ep = Endpoint.parse_endpoint(endpoint)
        tunnel = None
        ctrl = None
        try:
            if ep["scheme"] == "ssh":
                tunnel = SshTunnel(ep, log=self.log)
                active = tunnel.open(timeout=timeout)
            else:
                active = ep
            ctrl = RexControlClient(active, client_label="cornerman-test", log=self.log)
            ctrl.connect(timeout=min(timeout, 10.0))
            ver, _ = ctrl.call("server.version", timeout=5.0)
            slist, _ = ctrl.call("session.list", timeout=5.0)
            return {
                "ok": True,
                "version": (ver or {}).get("rex_version"),
                "platform": (ver or {}).get("platform"),
                "sessions": len((slist or {}).get("sessions") or []),
            }
        finally:
            if ctrl is not None:
                ctrl.close(clean=True)
            if tunnel is not None:
                tunnel.close()

    def spawn_session(self, host_id, cmd=None, cwd=None, label=None):
        with self._lock:
            host = self._hosts.get(str(host_id or "").strip())
        if host is None:
            raise KeyError("unknown rex host")
        return host.spawn(cmd=cmd, cwd=cwd, label=label)

    def get_session(self, name):
        with self._lock:
            hosts = list(self._hosts.values())
        for h in hosts:
            s = h.get_session(name)
            if s is not None:
                return s
        return None

    def all_sessions(self):
        out = {}
        with self._lock:
            hosts = sorted(self._hosts.values(), key=lambda h: h.label.lower())
        for h in hosts:
            out.update(h.sessions())
        return out

    def stop_all(self):
        with self._lock:
            active = self._active_preview
            self._active_preview = None
        if active:
            sess = self.get_session(active)
            if sess is not None:
                sess.release_preview()
        self._preview_q.put(None)
        with self._lock:
            hosts = list(self._hosts.values())
            self._hosts.clear()
        for h in hosts:
            h.stop()
