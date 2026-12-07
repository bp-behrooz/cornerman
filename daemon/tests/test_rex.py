"""Unit and live-server integration tests for daemon/rex.py."""

import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from daemon.osc7501 import RecordStore  # noqa: E402
from daemon.rex import (  # noqa: E402
    Endpoint,
    RexBlockSession,
    RexControlClient,
    RexHost,
    RexManager,
    RexTerminalStream,
    SshKnownHosts,
    SshTunnel,
    WsClient,
)
from daemon.rex import ssh_known_hosts as ssh_kh_mod  # noqa: E402
from daemon.rex import ssh_tunnel as ssh_tunnel_mod  # noqa: E402

DAEMON = ROOT / "daemon" / "cornerman.py"
FIXTURES = ROOT / "fixtures"
REX_BIN = shutil.which("rex") or os.path.expanduser("~/.local/bin/rex")
HAVE_REX = bool(REX_BIN and os.access(REX_BIN, os.X_OK))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestEndpointParsing(unittest.TestCase):
    def test_ssh_formats(self):
        ep = Endpoint.parse_endpoint("ssh://alice@build.example.com:2222/tmp/r.sock")
        self.assertEqual(ep["scheme"], "ssh")
        self.assertEqual(ep["target"], "alice@build.example.com")
        self.assertEqual(ep["port"], 2222)
        self.assertEqual(ep["socket"], "/tmp/r.sock")

        ep2 = Endpoint.parse_endpoint("ssh://workhorse")
        self.assertEqual(ep2["scheme"], "ssh")
        self.assertEqual(ep2["target"], "workhorse")
        self.assertIsNone(ep2["port"])
        self.assertIsNone(ep2["socket"])

    def test_http_https_unix_and_bare(self):
        self.assertEqual(
            Endpoint.parse_endpoint("http://127.0.0.1:7297")["scheme"], "http"
        )
        self.assertEqual(
            Endpoint.parse_endpoint("https://mac.tail123.ts.net")["port"], 443
        )
        self.assertEqual(
            Endpoint.parse_endpoint("unix:///tmp/rex.sock")["path"], "/tmp/rex.sock"
        )
        bare_ip = Endpoint.parse_endpoint("10.0.0.5")
        self.assertEqual((bare_ip["scheme"], bare_ip["port"]), ("http", 7297))
        bare_ts = Endpoint.parse_endpoint("mac.tail123.ts.net")
        self.assertEqual((bare_ts["scheme"], bare_ts["port"]), ("https", 443))

    def test_rejects_empty_or_bad(self):
        with self.assertRaises(ValueError):
            Endpoint.parse_endpoint("")
        with self.assertRaises(ValueError):
            Endpoint.parse_endpoint("ftp://bad")


class TestTerminalStreamParser(unittest.TestCase):
    def test_skips_ghostsnp_and_extracts_split_apc_markers(self):
        seen_bytes = []
        seen_resizes = []
        seen_exits = []

        class FakeCtrl:
            def call(self, method, payload=None, timeout=5.0):
                if method == "com.superlogical.terminal.format":
                    return {"content": "seeded screen"}, 1
                return {}, 1

        class FakeHost:
            control = FakeCtrl()

        stream = RexTerminalStream(
            FakeHost(), "session:1", "block:1",
            on_bytes=lambda b, reset=False: seen_bytes.append((b, reset)),
            on_resize=lambda c, r: seen_resizes.append((c, r)),
            on_exit=lambda code: seen_exits.append(code),
        )
        stream._nonce = 42
        stream._marker = b"\x1b_rex1;42;"

        part1 = b"GHOSTSNP\x01\x00binary-junk\x1b_rex1;42;"
        part2 = b'{"type":"resize","cols":100,"rows":32}\x1b\\live output '
        part3 = b"\x1b_rex1;999;{\"type\":\"child_exited\",\"exit_code\":7}\x1b\\"
        part4 = b'more\x1b_rex1;42;{"type":"child_exited","exit_code":0}\x1b\\'

        stream._feed(part1)
        self.assertEqual(seen_bytes, [])
        stream._feed(part2)
        self.assertEqual(seen_resizes, [(100, 32)])
        # First element is the seed from format; second is live output after marker.
        self.assertTrue(seen_bytes[0][1])
        self.assertIn(b"seeded screen", seen_bytes[0][0])
        self.assertEqual(seen_bytes[1], (b"live output ", False))

        # Foreign nonce (999) printed by a program is passed through, not parsed.
        stream._feed(part3)
        self.assertEqual(seen_exits, [])
        self.assertIn(b"rex1;999;", seen_bytes[2][0])

        stream._feed(part4)
        self.assertEqual(seen_exits, [0])


class TestRecordStoreProjection(unittest.TestCase):
    def test_apply_record_and_remove_ids(self):
        store = RecordStore()
        self.assertTrue(store.apply_record("", "working", {"app": "claude", "msg": "Thinking"}))
        self.assertEqual(store.worst()["state"], "working")
        self.assertTrue(store.apply_record("sub", "blocked", {"kind": "permission", "msg": "Run?"}))
        self.assertEqual(store.worst()["state"], "blocked")
        self.assertEqual(store.worst()["app"], "claude")
        self.assertTrue(store.remove_ids(["sub"]))
        self.assertEqual(store.worst()["state"], "working")


class TestSshTunnelDiscovery(unittest.TestCase):
    def test_direct_shell_agnostic_probe_succeeds(self):
        tunnel = SshTunnel(Endpoint.parse_endpoint("ssh://workhorse"))
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"endpoint": "unix:///run/user/1000/rex/server.sock"}),
                stderr="",
            )

        with mock.patch.object(ssh_tunnel_mod.subprocess, "run", side_effect=fake_run):
            sock = tunnel.discover_socket()
        self.assertEqual(sock, "/run/user/1000/rex/server.sock")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][-4:], ["rex", "server", "status", "--json"])

    def test_autostarts_when_server_stopped(self):
        tunnel = SshTunnel(Endpoint.parse_endpoint("ssh://workhorse"))
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            if len(calls) == 1:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no server running")
            if len(calls) == 2:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(
                cmd, 0,
                stdout=json.dumps({"listeners": [{"transport": "unix", "addresses": ["/tmp/r.sock"]}]}),
                stderr="",
            )

        with mock.patch.object(ssh_tunnel_mod.subprocess, "run", side_effect=fake_run):
            sock = tunnel.discover_socket()
        self.assertEqual(sock, "/tmp/r.sock")
        self.assertEqual(calls[1][-3:], ["rex", "server", "start"])

    def test_falls_back_to_sh_c_when_default_path_missing_rex(self):
        tunnel = SshTunnel(Endpoint.parse_endpoint("ssh://workhorse"))
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            if len(calls) == 1:
                return subprocess.CompletedProcess(cmd, 127, stdout="", stderr="fish: Unknown command: rex")
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"endpoint": "unix:///run/user/1000/rex/server.sock"}),
                stderr="",
            )

        with mock.patch.object(ssh_tunnel_mod.subprocess, "run", side_effect=fake_run):
            sock = tunnel.discover_socket()
        self.assertEqual(sock, "/run/user/1000/rex/server.sock")
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1][-1].startswith("/bin/sh -c '"))

    def test_preserves_ssh_255_and_missing_errors(self):
        tunnel = SshTunnel(Endpoint.parse_endpoint("ssh://workhorse"))

        def fake_255(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 255, stdout="", stderr="Permission denied (publickey).")

        with mock.patch.object(ssh_tunnel_mod.subprocess, "run", side_effect=fake_255):
            with self.assertRaisesRegex(RuntimeError, "Permission denied"):
                tunnel.discover_socket()

        def fake_missing(cmd, **kw):
            if cmd[-1].startswith("/bin/sh"):
                return subprocess.CompletedProcess(cmd, 127, stdout="", stderr="REX_MISSING")
            return subprocess.CompletedProcess(cmd, 127, stdout="", stderr="rex: command not found")

        with mock.patch.object(ssh_tunnel_mod.subprocess, "run", side_effect=fake_missing):
            with self.assertRaisesRegex(RuntimeError, "rex not found on workhorse"):
                tunnel.discover_socket()


class TestSshHostKeyHelpers(unittest.TestCase):
    def test_extract_ssh_target(self):
        self.assertEqual(
            SshKnownHosts.extract_ssh_target("ssh -t workhorse 'cd ~/proj/app && pi'"),
            ("workhorse", None),
        )
        self.assertEqual(
            SshKnownHosts.extract_ssh_target("/usr/bin/ssh -p 2222 -o BatchMode=yes alice@box top"),
            ("alice@box", 2222),
        )
        self.assertEqual(
            SshKnownHosts.extract_ssh_target("ssh -At -p2200 -- ssh://bob@host:2222 ls"),
            ("bob@host", 2200),
        )
        self.assertIsNone(SshKnownHosts.extract_ssh_target("bash -l"))
        self.assertIsNone(SshKnownHosts.extract_ssh_target(""))

    def test_probe_and_trust_real_keypair(self):
        with tempfile.TemporaryDirectory() as tmp:
            priv = Path(tmp) / "id_ed25519"
            subprocess.run(
                ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(priv)],
                check=True, capture_output=True, text=True,
            )
            pub_parts = Path(f"{priv}.pub").read_text().strip().split()
            ktype, kb64 = pub_parts[0], pub_parts[1]
            ssh_dir = Path(tmp) / ".ssh"
            ssh_dir.mkdir(mode=0o700, exist_ok=True)
            kh_file = ssh_dir / "known_hosts"

            resolved = {
                "target": "workhorse",
                "hostname": "workhorse",
                "port": 22,
                "host_token": "workhorse",
                "strict": "ask",
                "proxyjump": "none",
                "proxycommand": "none",
                "primary_known_hosts": str(kh_file),
                "all_known_hosts": [str(kh_file)],
            }
            orig_run = subprocess.run

            def fake_run(cmd, **kw):
                if cmd and cmd[0] == "ssh-keyscan":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=f"workhorse {ktype} {kb64}\n", stderr="",
                    )
                return orig_run(cmd, **kw)

            with mock.patch.dict(os.environ, {"HOME": tmp}):
                with mock.patch.object(SshKnownHosts, "resolve_ssh_host", return_value=resolved):
                    with mock.patch.object(ssh_kh_mod.subprocess, "run", side_effect=fake_run):
                        probe = SshKnownHosts.probe_unknown_ssh_host("workhorse")
                        self.assertFalse(probe["known"])
                        self.assertEqual(probe["host"], "workhorse")
                        self.assertEqual(probe["key_type"], "ssh-ed25519")
                        self.assertTrue(probe["fingerprint"].startswith("SHA256:"))

                        with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
                            SshKnownHosts.trust_ssh_host_key(
                                probe["known_hosts_line"],
                                expected_fingerprint="SHA256:wrong",
                                known_hosts_file=str(kh_file),
                            )

                        saved = SshKnownHosts.trust_ssh_host_key(
                            probe["known_hosts_line"],
                            expected_fingerprint=probe["fingerprint"],
                            known_hosts_file=str(kh_file),
                        )
                        self.assertTrue(saved["ok"])

                        probe_after = SshKnownHosts.probe_unknown_ssh_host("workhorse")
                        self.assertTrue(probe_after["known"])

                        with self.assertRaisesRegex(ValueError, "already exists"):
                            SshKnownHosts.trust_ssh_host_key(
                                probe["known_hosts_line"],
                                expected_fingerprint=probe["fingerprint"],
                                known_hosts_file=str(kh_file),
                            )


@unittest.skipUnless(HAVE_REX, "requires rex binary")
class TestLiveRexIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.rex_sock = os.path.join(cls.tmp.name, "rex.sock")
        cls.rex_state = os.path.join(cls.tmp.name, "rex-state")
        os.makedirs(cls.rex_state, exist_ok=True)
        cls.rex_port = free_port()
        cls.rex_proc = subprocess.Popen(
            [
                REX_BIN, "server", "run",
                "--listen", f"unix://{cls.rex_sock}",
                "--extra-listen", f"http://127.0.0.1:{cls.rex_port}",
                "--allow-anonymous",
                "--state-dir", cls.rex_state,
                "--restore=false",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", cls.rex_port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            out = cls.rex_proc.stdout.read() if cls.rex_proc.stdout else ""
            cls.rex_proc.terminate()
            raise RuntimeError(f"rex server did not start: {out}")

    @classmethod
    def tearDownClass(cls):
        cls.rex_proc.terminate()
        try:
            cls.rex_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.rex_proc.kill()
            cls.rex_proc.wait(timeout=5)
        cls.tmp.cleanup()

    def setUp(self):
        self.port = free_port()
        self.proc = subprocess.Popen(
            [sys.executable, str(DAEMON), str(self.port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.time() + 8
        while time.time() < deadline:
            try:
                if self.get("/health")["ok"]:
                    return
            except Exception:
                time.sleep(0.05)
        self.fail("cornerman daemon did not start")

    def tearDown(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)

    def get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as r:
            return json.loads(r.read())

    def post(self, path, payload):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def _ws_connect(self, path):
        import base64
        s = socket.socket()
        s.settimeout(5)
        s.connect(("127.0.0.1", self.port))
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        s.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = s.recv(4096)
            if not chunk:
                break
            resp += chunk
        leftover = resp.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in resp else b""
        return s, leftover

    @staticmethod
    def _ws_read_frame(s, buf):
        def read_n(n):
            nonlocal buf
            while len(buf) < n:
                chunk = s.recv(65536)
                if not chunk:
                    raise EOFError("ws eof")
                buf += chunk
            out, buf = buf[:n], buf[n:]
            return out
        h = read_n(2)
        op = h[0] & 0x0F
        ln = h[1] & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", read_n(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", read_n(8))[0]
        return op, read_n(ln), buf

    def test_test_host_http_and_unix(self):
        r1 = self.post("/rex/hosts/test", {"endpoint": f"http://127.0.0.1:{self.rex_port}"})
        self.assertTrue(r1["ok"], r1)
        self.assertTrue(r1["version"])

        r2 = self.post("/rex/hosts/test", {"endpoint": f"unix://{self.rex_sock}"})
        self.assertTrue(r2["ok"], r2)

    def test_register_spawn_status_stream_input_and_kill(self):
        reg = self.post("/rex/hosts", {
            "id": "testhost",
            "label": "TestVM",
            "endpoint": f"unix://{self.rex_sock}",
        })
        self.assertTrue(reg["ok"])

        deadline = time.time() + 5
        while time.time() < deadline:
            hosts = self.get("/rex/hosts")["hosts"]
            if hosts and hosts[0]["connected"]:
                break
            time.sleep(0.05)
        self.assertTrue(hosts[0]["connected"])

        spawned = self.post("/rex/spawn", {
            "host_id": "testhost",
            "label": "AgentWork",
            "cmd": [sys.executable, "-u", str(FIXTURES / "fake_agent.py")],
        })
        self.assertTrue(spawned["ok"])
        sess_name = spawned["session"]

        # Wait until Rex emits blocked OSC 7501 status into Cornerman.
        deadline = time.time() + 8
        st = None
        while time.time() < deadline:
            st = self.get(f"/status?session={sess_name}")
            if st["records"] and st["records"][0]["state"] == "blocked":
                break
            time.sleep(0.05)
        self.assertIsNotNone(st)
        self.assertEqual(st["records"][0]["state"], "blocked")
        self.assertEqual(st["records"][0]["kind"], "permission")
        self.assertEqual(st["records"][0]["msg"], "Apply 3 changes?")

        sessions = self.get("/sessions")["sessions"]
        row = next(s for s in sessions if s["session"] == sess_name)
        self.assertEqual(row["source"], "rex")
        self.assertEqual(row["host_label"], "TestVM")
        self.assertEqual(row["rex_session_label"], "AgentWork")
        self.assertTrue(bool(row["rex_block_label"]))
        self.assertTrue(row["alive"])

        # Connect WS /term and confirm GHOSTSNP is stripped and VT output arrives.
        ws, buf = self._ws_connect(f"/term?session={sess_name}&replay=1")
        try:
            seen_output = b""
            got_status = False
            deadline = time.time() + 6
            while time.time() < deadline:
                op, data, buf = self._ws_read_frame(ws, buf)
                if op == 0x1:
                    msg = json.loads(data.decode())
                    if msg.get("type") == "status":
                        got_status = True
                elif op == 0x2:
                    seen_output += data
                    if b"Apply 3 changes?" in seen_output or b"reading config" in seen_output:
                        break
            self.assertTrue(got_status)
            self.assertNotIn(b"GHOSTSNP", seen_output)
            self.assertNotIn(b"\x1b_rex1;", seen_output)
            self.assertIn(b"reading config", seen_output)

            # Send input through Cornerman -> Rex block -> fake_agent transitions to done.
            self.post("/input", {"session": sess_name, "text": "yes", "enter": True})
            deadline = time.time() + 6
            while time.time() < deadline:
                st = self.get(f"/status?session={sess_name}")
                if st["records"] and st["records"][0]["state"] == "done":
                    break
                time.sleep(0.05)
            self.assertEqual(st["records"][0]["state"], "done")
            self.assertIn("Applied", st["records"][0]["msg"])
        finally:
            ws.close()

        # Kill closes the Rex block and removes it from Cornerman sessions.
        killed = self.post("/kill", {"session": sess_name})
        self.assertTrue(killed["ok"])
        deadline = time.time() + 5
        while time.time() < deadline:
            if sess_name not in self.get("/health")["sessions"]:
                break
            time.sleep(0.05)
        self.assertNotIn(sess_name, self.get("/health")["sessions"])

        rem = self.post("/rex/hosts/remove", {"id": "testhost"})
        self.assertTrue(rem["removed"])

    def test_external_session_discovery_and_post_key(self):
        self.post("/rex/hosts", {
            "id": "ext",
            "label": "ExtVM",
            "endpoint": f"unix://{self.rex_sock}",
        })
        deadline = time.time() + 5
        while time.time() < deadline:
            hosts = self.get("/rex/hosts")["hosts"]
            if hosts and hosts[0]["connected"]:
                break
            time.sleep(0.05)
        self.assertTrue(hosts[0]["connected"])

        key_log = os.path.join(self.tmp.name, "keys.txt")
        script = (
            "import base64, sys, tty, termios, time\n"
            "def st(s, m=''):\n"
            "  b = base64.b64encode(m.encode()).decode()\n"
            "  sys.stdout.write(f'\\x1b]7501;state={s}:msg={b}\\x1b\\\\'); sys.stdout.flush()\n"
            "st('working', 'Compiling')\n"
            "time.sleep(0.2)\n"
            "st('idle', 'Ready')\n"
            "fd = sys.stdin.fileno()\n"
            "old = termios.tcgetattr(fd)\n"
            "try:\n"
            "  tty.setraw(fd)\n"
            "  buf = b''\n"
            "  while True:\n"
            "    ch = sys.stdin.buffer.read(1)\n"
            "    if not ch: break\n"
            "    buf += ch\n"
            "    if b'\\r' in buf: break\n"
            f"  open({key_log!r}, 'wb').write(buf)\n"
            "finally:\n"
            "  termios.tcsetattr(fd, termios.TCSADRAIN, old)\n"
        )
        subprocess.run(
            [
                REX_BIN, "-S", f"unix://{self.rex_sock}",
                "new", "ext-test", "--", sys.executable, "-u", "-c", script,
            ],
            check=True, capture_output=True, text=True,
        )

        # Cornerman discovers the externally created session via session_created.
        sess_row = None
        deadline = time.time() + 6
        while time.time() < deadline:
            for row in self.get("/sessions")["sessions"]:
                if row.get("source") == "rex" and row.get("host_id") == "ext":
                    if row.get("finished") and row["finished"].get("state") == "done":
                        sess_row = row
                        break
            if sess_row is not None:
                break
            time.sleep(0.05)
        self.assertIsNotNone(sess_row, "external Rex session + finished event not observed")
        self.assertEqual(sess_row["finished"]["msg"], "Ready")

        # Send arrow keys + enter via POST /key and verify the process receives them.
        sname = sess_row["session"]
        self.post("/key", {"session": sname, "key": "up", "repeat": 2})
        self.post("/key", {"session": sname, "key": "enter", "repeat": 1})

        deadline = time.time() + 5
        while time.time() < deadline and not os.path.exists(key_log):
            time.sleep(0.05)
        self.assertTrue(os.path.exists(key_log), "keys did not reach Rex block")
        self.assertEqual(Path(key_log).read_bytes(), b"\x1b[A\x1b[A\r")

        self.post("/kill", {"session": sname})
        self.post("/rex/hosts/remove", {"id": "ext"})

    def test_preview_claims_resize_and_releases_back_to_desktop(self):
        self.post("/rex/hosts", {
            "id": "resizetest",
            "label": "ResizeVM",
            "endpoint": f"http://127.0.0.1:{self.rex_port}",
        })
        deadline = time.time() + 5
        while time.time() < deadline:
            hosts = self.get("/rex/hosts")["hosts"]
            if hosts and hosts[0]["connected"]:
                break
            time.sleep(0.05)
        self.assertTrue(hosts[0]["connected"])

        spawned = self.post("/rex/spawn", {
            "host_id": "resizetest",
            "label": "resize-pane",
        })
        self.assertTrue(spawned["ok"])
        sname = spawned["session"]
        sid = spawned["rex_session_id"]
        bid = spawned["rex_block_id"]

        desktop = RexControlClient(
            Endpoint.parse_endpoint(f"http://127.0.0.1:{self.rex_port}"),
            client_label="desktop-test",
        )
        desktop.connect(timeout=5.0)
        try:
            desktop.call("session.attach", {"session_id": sid}, timeout=5.0)
            desktop.call("com.superlogical.terminal.resize", {
                "session_id": sid,
                "block_id": bid,
                "args": {"columns": 200, "rows": 60},
            }, timeout=5.0)
            desktop.call("session.own_block", {
                "session_id": sid,
                "block_ids": [bid],
                "mode": "take",
            }, timeout=5.0)

            def server_size():
                res, _ = desktop.call("com.superlogical.terminal.size", {
                    "session_id": sid, "block_id": bid,
                }, timeout=5.0)
                return int(res["columns"]), int(res["rows"])

            self.assertEqual(server_size(), (200, 60))

            # Previewing claims ownership and resizes block to Cornerman's 120x30.
            self.post("/ui", {
                "mode": "preview", "preview": sname, "session": sname,
            })
            deadline = time.time() + 6
            while time.time() < deadline:
                sz = server_size()
                st = self.get(f"/status?session={sname}")
                if sz == (120, 30) and (st["cols"], st["rows"]) == (120, 30):
                    break
                time.sleep(0.08)
            self.assertEqual(server_size(), (120, 30))
            st = self.get(f"/status?session={sname}")
            self.assertEqual((st["cols"], st["rows"]), (120, 30))

            # Closing preview releases ownership so desktop's 200x60 restores.
            self.post("/ui", {"mode": "hidden", "preview": None})
            deadline = time.time() + 6
            while time.time() < deadline:
                if server_size() == (200, 60):
                    break
                time.sleep(0.08)
            self.assertEqual(server_size(), (200, 60))

            # If Cornerman owns preview (120x30) and desktop steals ownership
            # back (200x60), re-previewing must still take ownership back -> 120x30.
            self.post("/ui", {
                "mode": "preview", "preview": sname, "session": sname,
            })
            deadline = time.time() + 6
            while time.time() < deadline:
                if server_size() == (120, 30):
                    break
                time.sleep(0.08)
            self.assertEqual(server_size(), (120, 30))

            desktop.call("session.own_block", {
                "session_id": sid,
                "block_ids": [bid],
                "mode": "take",
            }, timeout=5.0)
            deadline = time.time() + 5
            while time.time() < deadline:
                if server_size() == (200, 60):
                    break
                time.sleep(0.08)
            self.assertEqual(server_size(), (200, 60))

            self.post("/ui", {"mode": "hidden", "preview": None})
            self.post("/ui", {
                "mode": "preview", "preview": sname, "session": sname,
            })
            deadline = time.time() + 6
            while time.time() < deadline:
                if server_size() == (120, 30):
                    break
                time.sleep(0.08)
            self.assertEqual(server_size(), (120, 30))

            self.post("/ui", {"mode": "hidden", "preview": None})
            deadline = time.time() + 6
            while time.time() < deadline:
                if server_size() == (200, 60):
                    break
                time.sleep(0.08)
            self.assertEqual(server_size(), (200, 60))
        finally:
            desktop.close(clean=True)
            self.post("/kill", {"session": sname})
            self.post("/rex/hosts/remove", {"id": "resizetest"})

    def test_session_and_tab_order_matches_rex_view(self):
        self.post("/rex/hosts", {
            "id": "ordertest",
            "label": "OrderVM",
            "endpoint": f"http://127.0.0.1:{self.rex_port}",
        })
        deadline = time.time() + 5
        while time.time() < deadline:
            hosts = self.get("/rex/hosts")["hosts"]
            if hosts and hosts[0]["connected"]:
                break
            time.sleep(0.05)
        self.assertTrue(hosts[0]["connected"])

        ctrl = RexControlClient(
            Endpoint.parse_endpoint(f"http://127.0.0.1:{self.rex_port}"),
            client_label="order-helper",
        )
        ctrl.connect(timeout=5.0)
        sid = None
        try:
            ctrl.call("session.attach_all", {"event_scope": "all"}, timeout=5.0)
            res, _ = ctrl.call("session.create", {
                "label": "tabs-order",
                "initial_windows": [{
                    "label": "tab-1",
                    "layout": {"block": {"flavor": "com.superlogical.terminal.shell"}},
                }],
            }, timeout=5.0)
            sid = res["session_id"]
            ctrl.call("session.new_window", {
                "session_id": sid,
                "label": "tab-2",
                "layout": {"block": {"flavor": "com.superlogical.terminal.shell"}},
            }, timeout=5.0)
            ctrl.call("session.new_window", {
                "session_id": sid,
                "label": "tab-3",
                "layout": {"block": {"flavor": "com.superlogical.terminal.shell"}},
            }, timeout=5.0)

            view, _ = ctrl.call("session.view", {"session_id": sid}, timeout=5.0)
            windows = view.get("windows") or []
            self.assertEqual(len(windows), 3)
            w1, w2, w3 = [w["window_id"] for w in windows]
            b1, b2, b3 = [
                w["layers"][0]["blocks"][0]["block_id"] for w in windows
            ]

            def host_blocks():
                return [
                    r["rex_block_id"]
                    for r in self.get("/sessions")["sessions"]
                    if r.get("host_id") == "ordertest" and r.get("rex_session_id") == sid
                ]

            deadline = time.time() + 6
            while time.time() < deadline:
                if host_blocks() == [b1, b2, b3]:
                    break
                time.sleep(0.08)
            self.assertEqual(host_blocks(), [b1, b2, b3])

            # Move tab-3 before tab-1 and confirm Cornerman follows session.view order.
            ctrl.call("session.move_window", {
                "session_id": sid,
                "window_id": w3,
                "before_window_id": w1,
            }, timeout=5.0)

            deadline = time.time() + 6
            while time.time() < deadline:
                if host_blocks() == [b3, b1, b2]:
                    break
                time.sleep(0.08)
            self.assertEqual(host_blocks(), [b3, b1, b2])
        finally:
            if sid:
                try:
                    ctrl.call("session.destroy", {"session_id": sid}, timeout=5.0)
                except Exception:
                    pass
            ctrl.close(clean=True)
            self.post("/rex/hosts/remove", {"id": "ordertest"})


class TestRexSecurityAndConcurrency(unittest.TestCase):
    def test_ssh_option_injection_and_ipv6_and_tailscale(self):
        for bad in (
            "ssh://-oProxyCommand=id",
            "ssh://-user@example.com",
            "ssh://user@-example.com",
            "ssh://user@host\nid",
        ):
            with self.assertRaises(ValueError):
                Endpoint.parse_endpoint(bad)

        with self.assertRaises(ValueError):
            SshTunnel({"scheme": "ssh", "target": "-oProxyCommand=id"})
        with self.assertRaises(ValueError):
            SshKnownHosts.resolve_ssh_host("-oProxyCommand=id")

        # Bare IPv6 literals parse cleanly without treating last hextet as port.
        ep_v6 = Endpoint.parse_endpoint("::1")
        self.assertEqual((ep_v6["scheme"], ep_v6["host"], ep_v6["port"]), ("http", "::1", 7297))
        ep_v6_full = Endpoint.parse_endpoint("fd7a:115c:a1e0::1")
        self.assertEqual((ep_v6_full["scheme"], ep_v6_full["host"], ep_v6_full["port"]),
                         ("http", "fd7a:115c:a1e0::1", 7297))

        # Tailscale CGNAT 100.64.0.0/10 remains local.
        self.assertTrue(Endpoint.is_local_host("100.64.0.1"))

    def test_known_hosts_injection_and_path_restrictions(self):
        with tempfile.TemporaryDirectory() as tmp:
            priv = Path(tmp) / "id_ed25519"
            subprocess.run(
                ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(priv)],
                check=True, capture_output=True, text=True,
            )
            pub_parts = Path(f"{priv}.pub").read_text().strip().split()
            ktype, kb64 = pub_parts[0], pub_parts[1]

            for bad_line in (
                f"@cert-authority * {ktype} {kb64}",
                f"* {ktype} {kb64}",
                f"host?.example.com {ktype} {kb64}",
                f"!bad,good {ktype} {kb64}",
                f"|1|hash {ktype} {kb64}",
                f"host ssh-dss {kb64}",
            ):
                with self.assertRaises(ValueError):
                    SshKnownHosts.fingerprint_key_line(bad_line)

            good_line = f"workhorse {ktype} {kb64}"
            _, _, fp = SshKnownHosts.fingerprint_key_line(good_line)

            with mock.patch.dict(os.environ, {"HOME": tmp}):
                ssh_dir = Path(tmp) / ".ssh"
                ssh_dir.mkdir(mode=0o700, exist_ok=True)
                with self.assertRaisesRegex(ValueError, "expected_fingerprint"):
                    SshKnownHosts.trust_ssh_host_key(good_line, expected_fingerprint="")
                with self.assertRaisesRegex(ValueError, "inside ~/.ssh"):
                    SshKnownHosts.trust_ssh_host_key(
                        good_line, expected_fingerprint=fp,
                        known_hosts_file=str(Path(tmp) / "other_file"),
                    )
                with self.assertRaisesRegex(ValueError, "known_hosts file"):
                    SshKnownHosts.trust_ssh_host_key(
                        good_line, expected_fingerprint=fp,
                        known_hosts_file=str(ssh_dir / "authorized_keys"),
                    )
                sym = ssh_dir / "known_hosts_sym"
                sym.symlink_to(ssh_dir / "authorized_keys")
                with self.assertRaisesRegex(ValueError, "symlink"):
                    SshKnownHosts.trust_ssh_host_key(
                        good_line, expected_fingerprint=fp,
                        known_hosts_file=str(sym),
                    )

    def test_extract_ssh_options_and_expand_paths(self):
        res = SshKnownHosts.extract_ssh_options(
            "ssh -F /tmp/cfg -J jumpbox -p 2222 -o IdentityFile=/tmp/k -o ProxyCommand=evil workhorse"
        )
        self.assertEqual(res, (
            "workhorse", 2222,
            ["-F", "/tmp/cfg", "-J", "jumpbox", "-o", "IdentityFile=/tmp/k"],
        ))
        self.assertEqual(SshKnownHosts._expand_paths("/dev/null ~/.ssh/known_hosts"),
                         [os.path.expanduser("~/.ssh/known_hosts")])

    def test_terminal_stream_apc_carry_cap_and_bad_json(self):
        seen = []
        stream = RexTerminalStream(
            mock.MagicMock(), "s1", "b1",
            on_bytes=lambda b, reset=False: seen.append(b),
        )
        stream._nonce = 1
        stream._marker = b"\x1b_rex1;1;"
        stream._skipping_snapshot = False
        # Non-dict JSON APC is ignored safely.
        stream._feed(b"\x1b_rex1;1;[1,2,3]\x1b\\ok")
        self.assertEqual(seen, [b"ok"])
        # Unterminated APC > 64 KiB drops the broken prefix and emits live bytes.
        seen.clear()
        stream._feed(b"\x1b_rex1;1;" + b"x" * 70000)
        self.assertTrue(len(seen) > 0)
        self.assertEqual(stream._carry, b"")

    def test_ws_client_pending_and_frame_validation(self):
        class FakeTlsSock:
            def __init__(self, frames):
                self._frames = list(frames)
                self.closed = False

            def pending(self):
                return 1 if self._frames else 0

            def recv(self, n):
                return self._frames.pop(0) if self._frames else b""

            def sendall(self, data):
                pass

            def shutdown(self, how):
                pass

            def close(self):
                self.closed = True

        # pending() > 0 avoids select.select() and reads buffered TLS frame.
        ws = WsClient(FakeTlsSock([b"\x81\x02hi"]))
        with mock.patch("daemon.rex.ws_client.select.select", side_effect=AssertionError("should not select")):
            self.assertEqual(ws.recv(timeout=1.0), ("text", "hi"))

        # Fragmented ping control frame is rejected per RFC 6455.
        ws2 = WsClient(FakeTlsSock([b"\x09\x00"]))
        self.assertIsNone(ws2.recv(timeout=1.0))

    def test_block_session_release_preview_preserves_owned_on_error(self):
        class FailCtrl:
            def call(self, method, payload=None, timeout=5.0):
                if method == "session.disown_block":
                    raise RuntimeError("rpc failed")
                return {}, 1

        host = mock.MagicMock()
        host.control = FailCtrl()
        sess = RexBlockSession("rex_h_b1", host, "s1", "b1")
        self.assertTrue(sess.claim_preview(80, 24))
        self.assertTrue(sess._owned)
        self.assertFalse(sess.release_preview())
        self.assertTrue(sess._owned)

    def test_rex_host_stale_rev_and_transient_sync(self):
        host = RexHost("h1", "H1", "http://127.0.0.1:7297")
        ctrl = mock.MagicMock()
        ctrl.call.side_effect = [
            ({"revision": 5, "windows": []}, 1),
            ({"revision": 3, "windows": [{"layers": [{"blocks": [{"block_id": "b1", "creator_name": "com.superlogical.terminal"}]}]}]}, 2),
        ]
        self.assertEqual(host._sync_session_view(ctrl, "s1"), [])
        self.assertIsNone(host._sync_session_view(ctrl, "s1"))

    def test_rex_host_deduplicates_consecutive_error_logs(self):
        logs = []
        host = RexHost("h1", "box", "http://127.0.0.1:7297", log=logs.append)
        attempts = {"n": 0}

        class FakeCtrl:
            def __init__(self, *_a, **_kw):
                self.reconnect_token = "tok"

            def connect(self, timeout=10.0):
                attempts["n"] += 1
                n = attempts["n"]
                if n in (1, 2):
                    raise ConnectionError("network unreachable")
                if n == 3:
                    raise ConnectionError("connection refused")
                if n == 4:
                    return {"type": "welcome"}
                if n == 5:
                    raise ConnectionError("network unreachable")
                host._stop.set()
                raise ConnectionError("stopped")

            def close(self, clean=True):
                pass

        with mock.patch("daemon.rex.rex_host.RexControlClient", FakeCtrl), \
                mock.patch.object(host, "_sync_initial", side_effect=lambda *_a: host._on_control_close("dropped")), \
                mock.patch.object(host._stop, "wait", return_value=False):
            host._run()

        self.assertEqual(logs, [
            "rex host 'box' error: network unreachable",
            "rex host 'box' error: connection refused",
            "rex host 'box' connected (http://127.0.0.1:7297)",
            "rex host 'box' error: network unreachable",
        ])

    def test_terminal_stream_deduplicates_consecutive_error_logs(self):
        logs = []
        host = mock.MagicMock()
        host.active_endpoint.return_value = {"scheme": "http", "host": "127.0.0.1", "port": 7297}
        ctrl = mock.MagicMock()
        host.control = ctrl
        stream = RexTerminalStream(
            host, "s1", "b1",
            on_bytes=lambda *_a, **_kw: None,
            log=logs.append,
        )

        attempts = {"n": 0}

        def fake_call(method, payload=None, timeout=8.0):
            attempts["n"] += 1
            n = attempts["n"]
            if n in (1, 2):
                raise ConnectionError("socket down")
            if n == 3:
                raise ConnectionError("timeout")
            stream._stop.set()
            raise ConnectionError("stopped")

        ctrl.call.side_effect = fake_call
        with mock.patch.object(stream._stop, "wait", return_value=False):
            stream._run()

        self.assertEqual(logs, [
            "rex data stream b1: socket down",
            "rex data stream b1: timeout",
        ])


if __name__ == "__main__":
    unittest.main(verbosity=2)
