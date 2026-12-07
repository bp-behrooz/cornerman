"""RexHost: maintains one persistent connection to a Rex server and syncs its blocks."""

import queue
import shlex
import threading

from .block_session import RexBlockSession
from .control_client import RexControlClient
from .endpoint import Endpoint
from .ssh_tunnel import SshTunnel


class RexHost:
    """Maintains one persistent connection to a Rex server and syncs its blocks."""

    def __init__(self, host_id, label, endpoint, voice=None, log=Endpoint.default_log,
                 manager=None):
        self.id = host_id
        self.label = label
        self.endpoint = endpoint
        self.parsed = Endpoint.parse_endpoint(endpoint)
        self.voice = voice
        self.log = log
        self._manager = manager

        self.control = None
        self.tunnel = None
        self._active_ep = None
        self._reconnect_token = None
        self.connected = False
        self.server_version = None
        self.error = None

        self._lock = threading.Lock()
        self._conn_lock = threading.Lock()
        self._sessions = {}        # Cornerman name -> RexBlockSession
        self._by_block = {}        # rex block_id -> RexBlockSession
        self._rex_session_labels = {}  # rex session_id -> label
        self._session_order = []       # ordered list of rex session_id
        self._session_block_order = {} # rex session_id -> [block_id, ...]
        self._view_revisions = {}      # rex session_id -> highest seen revision

        self._stop = threading.Event()
        self._wake = threading.Event()
        self._rpc_q = queue.Queue()
        self._rpc_thread = threading.Thread(target=self._rpc_worker, daemon=True)
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        if not self._rpc_thread.is_alive():
            self._rpc_thread.start()
        if not self._thread.is_alive():
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        self._rpc_q.put(None)
        self._teardown_connection(clean=True)
        cur = threading.current_thread()
        if self._thread.is_alive() and cur is not self._thread:
            self._thread.join(timeout=3.0)
        if self._rpc_thread.is_alive() and cur is not self._rpc_thread:
            self._rpc_thread.join(timeout=2.0)
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._by_block.clear()
            self._session_order.clear()
            self._session_block_order.clear()
            self._view_revisions.clear()
        for s in sessions:
            s.mark_closed()

    def active_endpoint(self):
        return self._active_ep

    def is_active_preview(self, session_name):
        return bool(self._manager and self._manager.is_active_preview(session_name))

    def sessions(self):
        with self._lock:
            ordered = {}
            seen_names = set()
            for sid in self._session_order:
                for bid in self._session_block_order.get(sid, ()):
                    sess = self._by_block.get(bid)
                    if sess is not None and sess.name not in seen_names:
                        ordered[sess.name] = sess
                        seen_names.add(sess.name)
            for name, sess in self._sessions.items():
                if name not in seen_names:
                    ordered[name] = sess
            return ordered

    def get_session(self, name):
        with self._lock:
            return self._sessions.get(name)

    def info(self):
        with self._lock:
            live = sum(1 for s in self._sessions.values() if s.is_alive())
        return {
            "id": self.id,
            "label": self.label,
            "endpoint": self.endpoint,
            "connected": self.connected,
            "server_version": self.server_version,
            "error": self.error,
            "blocks": live,
        }

    def spawn(self, cmd=None, cwd=None, label=None):
        ctrl = self.control
        if ctrl is None or not self.connected:
            raise RuntimeError(self.error or f"Rex host {self.label} not connected")
        options = {}
        if cmd:
            if isinstance(cmd, str):
                options["command"] = shlex.split(cmd)
            elif isinstance(cmd, list):
                options["command"] = [str(c) for c in cmd]
            options["exit"] = {"on_completion": False}
        if cwd:
            options["cwd"] = str(cwd)
        req = {
            "initial_windows": [{
                "layout": {
                    "block": {
                        "flavor": "com.superlogical.terminal.shell",
                        **({"options": options} if options else {}),
                    }
                }
            }]
        }
        if label:
            req["label"] = str(label)[:128]
        res, _ = ctrl.call("session.create", req, timeout=10.0)
        sid = res["session_id"]
        bid = res["initial_windows"][0]["block_ids"][0]
        with self._lock:
            if sid not in self._session_order:
                self._session_order.append(sid)
            order = self._session_block_order.setdefault(sid, [])
            if bid not in order:
                order.append(bid)
        sess = self._ensure_block(sid, bid, label or sid, "shell")
        if sess is None:
            raise RuntimeError("rex host stopped")
        return {
            "ok": True,
            "session": sess.name,
            "rex_session_id": sid,
            "rex_block_id": bid,
        }

    def _session_key(self, block_id):
        # Max 64 chars (UiState limit), URL-safe [a-z0-9_-].
        return f"rex_{self.id}_{Endpoint.short_id(block_id, 16)}"[:64]

    def _teardown_connection(self, clean=True):
        with self._conn_lock:
            self.connected = False
            ctrl = self.control
            self.control = None
            tunnel = self.tunnel
            self.tunnel = None
            self._active_ep = None
        if ctrl is not None:
            ctrl.close(clean=clean)
        if tunnel is not None:
            tunnel.close()

    def _on_control_close(self, reason):
        with self._conn_lock:
            self.connected = False
            self.error = reason
        self._wake.set()

    def _run(self):
        backoff = 1.0
        last_error = None
        while not self._stop.is_set():
            try:
                if self.parsed["scheme"] == "ssh":
                    tunnel = SshTunnel(self.parsed, log=self.log)
                    with self._conn_lock:
                        if self._stop.is_set():
                            break
                        self.tunnel = tunnel
                    active_ep = tunnel.open(timeout=15.0)
                    with self._conn_lock:
                        if self._stop.is_set():
                            break
                        self._active_ep = active_ep
                else:
                    active_ep = self.parsed
                    with self._conn_lock:
                        if self._stop.is_set():
                            break
                        self._active_ep = active_ep

                ctrl = RexControlClient(
                    active_ep,
                    on_event=self._handle_event,
                    on_close=self._on_control_close,
                    reconnect_token=self._reconnect_token,
                    client_label="cornerman",
                    log=self.log,
                )
                welcome = ctrl.connect(timeout=10.0)
                with self._conn_lock:
                    if self._stop.is_set():
                        ctrl.close(clean=True)
                        break
                    self.control = ctrl
                    self._reconnect_token = ctrl.reconnect_token
                    self.connected = True
                    self.error = None
                backoff = 1.0
                last_error = None

                self._sync_initial(ctrl, welcome)
                if self._manager is not None and not self._stop.is_set():
                    self._manager.reclaim_preview_for_host(self)
                self.log(f"rex host {self.label!r} connected ({self.endpoint})")

                while not self._stop.is_set() and self.connected:
                    self._wake.wait(timeout=1.0)
                    self._wake.clear()
            except Exception as e:
                if not self._stop.is_set():
                    err = str(e)
                    self.error = err
                    self.connected = False
                    if err != last_error:
                        last_error = err
                        self.log(f"rex host {self.label!r} error: {err}")
            finally:
                self._teardown_connection(clean=self._stop.is_set())

            if self._stop.is_set():
                break
            self._stop.wait(timeout=backoff)
            backoff = min(15.0, backoff * 2.0)

    def _sync_initial(self, ctrl, _welcome):
        with self._lock:
            existing = list(self._sessions.values())
            pre_existing_bids = set(self._by_block.keys())
        for s in existing:
            s.reset_ownership()
        try:
            ver, _ = ctrl.call("server.version", timeout=5.0)
            self.server_version = (ver or {}).get("rex_version")
        except Exception:
            pass

        res, _ = ctrl.call("session.attach_all", {"event_scope": "all"}, timeout=10.0)
        sessions = (res or {}).get("sessions") or []
        initial_order = [s.get("session_id") for s in sessions if s.get("session_id")]
        active_sids = set(initial_order)
        with self._lock:
            self._session_order = initial_order
            for old_sid in list(self._session_block_order):
                if old_sid not in active_sids:
                    self._session_block_order.pop(old_sid, None)
            for old_sid in list(self._view_revisions):
                if old_sid not in active_sids:
                    self._view_revisions.pop(old_sid, None)
        seen_blocks = set()
        failed_sids = set()
        for s in sessions:
            if self._stop.is_set():
                return
            sid = s.get("session_id")
            slabel = s.get("label") or sid
            if not sid:
                continue
            bids, ok = self._discover_session_blocks(ctrl, sid, slabel)
            seen_blocks.update(bids)
            if not ok:
                failed_sids.add(sid)

        # Drop pre-existing blocks that disappeared while disconnected,
        # skipping any whose session discovery failed transiently.
        with self._lock:
            stale = [
                bid for bid in pre_existing_bids
                if bid in self._by_block
                and bid not in seen_blocks
                and self._by_block[bid].rex_session_id not in failed_sids
            ]
        for bid in stale:
            self._remove_block(bid)

    def _sync_session_view(self, ctrl, sid, min_revision=None):
        if ctrl is None or not sid:
            return None
        if min_revision is not None:
            with self._lock:
                if self._view_revisions.get(sid, -1) >= min_revision:
                    return None
        try:
            view, _ = ctrl.call("session.view", {"session_id": sid}, timeout=8.0)
        except Exception as e:
            self.log(f"rex session.view {sid} failed: {e}")
            return None
        rev = int((view or {}).get("revision") or 0)
        ordered_blocks = []
        seen = set()
        for win in (view or {}).get("windows") or []:
            for layer in win.get("layers") or []:
                for blk in layer.get("blocks") or []:
                    bid = blk.get("block_id")
                    if not bid or bid in seen:
                        continue
                    seen.add(bid)
                    ordered_blocks.append(blk)
        block_order = [
            b["block_id"] for b in ordered_blocks
            if b.get("creator_name") == "com.superlogical.terminal"
        ]
        with self._lock:
            if rev < self._view_revisions.get(sid, -1):
                return None
            self._view_revisions[sid] = rev
            self._session_block_order[sid] = block_order
        return ordered_blocks

    def _discover_session_blocks(self, ctrl, sid, slabel):
        with self._lock:
            self._rex_session_labels[sid] = slabel
            if sid not in self._session_order:
                self._session_order.append(sid)
        view_blocks = self._sync_session_view(ctrl, sid)
        ok = view_blocks is not None
        seen = set()
        blocks_by_id = {}
        ordered_ids = []
        for blk in view_blocks or ():
            if blk.get("creator_name") != "com.superlogical.terminal":
                continue
            bid = blk.get("block_id")
            if bid and bid not in blocks_by_id:
                blocks_by_id[bid] = blk
                ordered_ids.append(bid)
        try:
            blist, _ = ctrl.call("session.list_blocks", {"session_id": sid}, timeout=8.0)
            for blk in (blist or {}).get("blocks") or []:
                if blk.get("creator_name") != "com.superlogical.terminal":
                    continue
                bid = blk.get("block_id")
                if bid and bid not in blocks_by_id:
                    blocks_by_id[bid] = blk
                    ordered_ids.append(bid)
        except Exception as e:
            ok = False
            self.log(f"rex list_blocks {sid} failed: {e}")
        for bid in ordered_ids:
            if self._stop.is_set():
                break
            blk = blocks_by_id[bid]
            seen.add(bid)
            sess = self._ensure_block(sid, bid, slabel, blk.get("label") or "shell")
            if sess is not None:
                self._hydrate_block(ctrl, sess)
        return seen, ok

    def _discover_block(self, ctrl, sid, bid):
        if not bid or ctrl is None or self._stop.is_set():
            return None
        try:
            desc, _ = ctrl.call("session.describe_block", {
                "session_id": sid, "block_id": bid,
            }, timeout=5.0)
        except Exception:
            return None
        blk = (desc or {}).get("block") or {}
        if blk.get("creator_name") != "com.superlogical.terminal":
            return None
        with self._lock:
            slabel = self._rex_session_labels.get(sid, sid)
        sess = self._ensure_block(sid, bid, slabel, blk.get("label") or "shell")
        if sess is not None:
            self._hydrate_block(ctrl, sess)
        return sess

    def _hydrate_block(self, ctrl, sess):
        sid, bid = sess.rex_session_id, sess.rex_block_id
        try:
            st, _ = ctrl.call("com.superlogical.terminal.program_status", {
                "session_id": sid, "block_id": bid,
            }, timeout=5.0)
            sess.seed_statuses((st or {}).get("records") or [])
        except Exception:
            pass
        try:
            sz, _ = ctrl.call("com.superlogical.terminal.size", {
                "session_id": sid, "block_id": bid,
            }, timeout=5.0)
            if sz:
                sess._on_stream_resize(int(sz.get("columns") or 80), int(sz.get("rows") or 24))
        except Exception:
            pass
        try:
            ti, _ = ctrl.call("com.superlogical.terminal.title", {
                "session_id": sid, "block_id": bid,
            }, timeout=5.0)
            if ti and ti.get("title"):
                with sess.lock:
                    sess.title = ti["title"]
        except Exception:
            pass
        try:
            pw, _ = ctrl.call("com.superlogical.terminal.pwd", {
                "session_id": sid, "block_id": bid,
            }, timeout=5.0)
            if pw and pw.get("pwd"):
                with sess.lock:
                    sess.cwd = pw["pwd"]
        except Exception:
            pass
        try:
            md, _ = ctrl.call("com.superlogical.terminal.modes", {
                "session_id": sid, "block_id": bid,
            }, timeout=5.0)
            with sess.lock:
                for m in (md or {}).get("modes") or []:
                    if not m.get("ansi") and m.get("number") in (47, 1000, 1002, 1003, 1006, 1047, 1049, 2004):
                        if m.get("set"):
                            sess.modes.add(m["number"])
                        else:
                            sess.modes.discard(m["number"])
        except Exception:
            pass

    def _ensure_block(self, sid, bid, slabel, blabel):
        key = self._session_key(bid)
        with self._lock:
            if self._stop.is_set():
                return None
            existing = self._by_block.get(bid)
            if existing is not None:
                existing.rex_session_label = slabel or existing.rex_session_label
                if blabel:
                    existing.block_label = blabel
                return existing
            sess = RexBlockSession(
                key, self, sid, bid,
                rex_session_label=slabel, block_label=blabel,
                voice=self.voice, log=self.log,
            )
            self._sessions[key] = sess
            self._by_block[bid] = sess
            return sess

    def _remove_block(self, bid):
        with self._lock:
            sess = self._by_block.pop(bid, None)
            if sess is not None:
                self._sessions.pop(sess.name, None)
        if sess is not None:
            sess.mark_closed()

    def _rpc_worker(self):
        while not self._stop.is_set():
            task = self._rpc_q.get()
            if task is None:
                return
            ctrl = self.control
            if ctrl is None or self._stop.is_set():
                continue
            kind = task[0]
            try:
                if kind == "discover_session":
                    _, sid, slabel = task
                    self._discover_session_blocks(ctrl, sid, slabel)
                elif kind == "discover_block":
                    _, sid, bid = task
                    self._discover_block(ctrl, sid, bid)
                elif kind == "sync_view":
                    _, sid, rev = task
                    blocks = self._sync_session_view(
                        ctrl, sid, min_revision=int(rev) if rev is not None else None,
                    )
                    if blocks and not self._stop.is_set():
                        with self._lock:
                            slabel = self._rex_session_labels.get(sid, sid)
                        for blk in blocks:
                            if blk.get("creator_name") != "com.superlogical.terminal":
                                continue
                            bid = blk.get("block_id")
                            if not bid:
                                continue
                            with self._lock:
                                known = bid in self._by_block
                            if not known:
                                sess = self._ensure_block(sid, bid, slabel, blk.get("label") or "shell")
                                if sess is not None:
                                    self._hydrate_block(ctrl, sess)
            except Exception as e:
                if not self._stop.is_set():
                    self.log(f"rex rpc worker ({kind}) error: {e}")

    def _handle_event(self, ev):
        etype = ev.get("type")
        payload = ev.get("payload") or {}

        if etype == "session_created":
            s = payload.get("session") or {}
            sid = s.get("session_id")
            if sid:
                slabel = s.get("label") or sid
                with self._lock:
                    if sid not in self._session_order:
                        self._session_order.append(sid)
                    self._rex_session_labels[sid] = slabel
                self._rpc_q.put(("discover_session", sid, slabel))
            return

        if etype == "session_moved":
            sid = payload.get("session_id")
            before_id = payload.get("before_session_id")
            if not sid:
                return
            with self._lock:
                if sid in self._session_order:
                    self._session_order.remove(sid)
                if before_id and before_id in self._session_order:
                    idx = self._session_order.index(before_id)
                    self._session_order.insert(idx, sid)
                else:
                    self._session_order.append(sid)
            return

        if etype == "session_destroyed":
            sid = payload.get("session_id")
            if not sid:
                return
            with self._lock:
                self._rex_session_labels.pop(sid, None)
                if sid in self._session_order:
                    self._session_order.remove(sid)
                self._session_block_order.pop(sid, None)
                self._view_revisions.pop(sid, None)
                bids = [bid for bid, sess in self._by_block.items() if sess.rex_session_id == sid]
            for bid in bids:
                self._remove_block(bid)
            return

        if etype != "session_event":
            return

        sid = payload.get("session_id")
        inner = payload.get("event") or {}
        itype = inner.get("type")
        ipayload = inner.get("payload") or {}

        if itype == "session_label_changed":
            label = ipayload.get("label") or sid
            with self._lock:
                self._rex_session_labels[sid] = label
                matches = [s for s in self._by_block.values() if s.rex_session_id == sid]
            for s in matches:
                with s.lock:
                    s.rex_session_label = label
            return

        if itype == "session_view_changed":
            rev = ipayload.get("revision")
            self._rpc_q.put(("sync_view", sid, rev))
            return

        if itype == "block_created":
            bid = ipayload.get("block_id")
            if bid:
                self._rpc_q.put(("discover_block", sid, bid))
            return

        if itype == "block_closed":
            bid = ipayload.get("block_id")
            if bid:
                self._remove_block(bid)
            return

        if itype == "block_owner_changed":
            bid = ipayload.get("block_id")
            owner = ipayload.get("owner")
            ctrl = self.control
            my_id = ctrl.client_id if ctrl is not None else None
            if bid and (not my_id or owner != my_id):
                with self._lock:
                    sess = self._by_block.get(bid)
                if sess is not None:
                    sess.reset_ownership()
            return

        if itype == "block_event":
            bid = ipayload.get("block_id")
            if not bid:
                return
            with self._lock:
                sess = self._by_block.get(bid)
            if sess is None:
                self._rpc_q.put(("discover_block", sid, bid))
                return
            bname = ipayload.get("name")
            bdata = ipayload.get("payload") or {}
            if bname == "program_status_changed":
                sess.apply_rex_status(bdata.get("id", ""), bdata.get("record"))
            elif bname == "program_status_removed":
                sess.remove_rex_statuses(bdata.get("ids"))
            elif bname == "title_changed":
                with sess.lock:
                    sess.title = bdata.get("title") or ""
            elif bname == "pwd_changed":
                with sess.lock:
                    sess.cwd = bdata.get("pwd") or ""
            elif bname == "size_changed":
                sess._on_stream_resize(
                    int(bdata.get("columns") or sess.cols),
                    int(bdata.get("rows") or sess.rows),
                )
            elif bname == "child_exited":
                sess.mark_exited(bdata.get("exit_code"))
