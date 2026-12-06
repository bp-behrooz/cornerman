"""L2 tests: the daemon process, end to end, with the shipped fixtures.

    python3 -m unittest discover -s daemon/tests
"""

import importlib.util
import io
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DAEMON = ROOT / "daemon" / "cornerman.py"
FIXTURES = ROOT / "fixtures"
FAKE_RECORDER = f"{sys.executable} -u {FIXTURES / 'fake_recorder.py'}"
HAVE_NUMPY = importlib.util.find_spec("numpy") is not None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DaemonCase(unittest.TestCase):
    token = None
    extra_env = {}

    def setUp(self):
        self.port = free_port()
        self._ws_leftover = b""
        env = dict(os.environ)
        env.update(self.extra_env)
        if self.token:
            env["CORNEMAN_TOKEN"] = self.token
        self.proc = subprocess.Popen(
            [sys.executable, str(DAEMON), str(self.port)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )
        deadline = time.time() + 8
        while time.time() < deadline:
            try:
                if self.get("/health")["ok"]:
                    return
            except Exception:
                time.sleep(0.05)
        self.fail(f"daemon did not start: {self.proc.stdout.read() if self.proc.stdout else ''}")

    def tearDown(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def auth(self, headers=None):
        headers = dict(headers or {})
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def get(self, path, headers=None, auth=True):
        req = urllib.request.Request(
            self.base + path, headers=self.auth(headers) if auth else (headers or {}))
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read())

    def post(self, path, payload, headers=None, auth=True):
        merged = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode(),
            headers=self.auth(merged) if auth else merged,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read())

    def post_raw(self, path, body, content_type):
        req = urllib.request.Request(
            self.base + path, data=body,
            headers=self.auth({"Content-Type": content_type}), method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def spawn(self, fixture, **extra):
        return self.post("/spawn", {"cmd": [sys.executable, "-u", str(FIXTURES / fixture)], **extra})

    def wait_for(self, predicate, timeout=8, interval=0.05):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.get("/status")
            if predicate(last):
                return last
            time.sleep(interval)
        self.fail(f"condition not met; last status: {json.dumps(last)[:400]}")

    def _ws_connect(self, path="/term?session=main"):
        import base64
        import os
        s = socket.socket()
        s.settimeout(5)
        s.connect(("127.0.0.1", self.port))
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\n"
               f"Host: 127.0.0.1:{self.port}\r\n"
               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        s.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = s.recv(4096)
            if not chunk:
                break
            resp += chunk
        # anything after the handshake header belongs to the first WS frame
        leftover = resp.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in resp else b""
        resp = resp.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
        self._ws_leftover = leftover
        return s, resp

    def state(self, status):
        records = status["records"]
        return records[0]["state"] if records else None


class TestStatus(DaemonCase):
    def test_health_and_empty_status(self):
        health = self.get("/health")
        self.assertTrue(health["ok"])
        self.assertEqual(health["sessions"], [])
        self.assertEqual(health["stt"]["engine"], "faster-whisper")
        self.assertIn("available", health["stt"])
        s = self.get("/status")
        self.assertEqual(s["records"], [])
        self.assertFalse(s["alive"])

    def test_health_lists_sessions(self):
        self.spawn("fake_agent.py")
        self.assertEqual(self.get("/health")["sessions"], ["main"])

    def test_input_status_reports_the_controller_reader(self):
        status = self.get("/input/status")
        self.assertTrue(status["ok"])
        self.assertIn("active", status)
        self.assertIn("devices", status)
        self.assertIn(status["source"], ("evdev", "none"))

    def test_spawn_twice_conflicts(self):
        self.spawn("fake_agent.py")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.spawn("fake_agent.py")
        self.assertEqual(ctx.exception.code, 409)


class TestAgentFlow(DaemonCase):
    def test_blocked_then_input_then_done(self):
        self.spawn("fake_agent.py")
        s = self.wait_for(lambda s: self.state(s) == "blocked")
        rec = s["records"][0]
        self.assertEqual(rec["kind"], "permission")
        self.assertEqual(rec["msg"], "Apply 3 changes?")
        self.assertEqual(rec["app"], "demo")
        self.assertGreater(s["seq"], 0)

        self.post("/input", {"text": "yes", "enter": True})
        s = self.wait_for(lambda s: self.state(s) == "done")
        self.assertIn("Applied", s["records"][0]["msg"])

        tail = self.get("/tail")["tail"]
        self.assertIn("reading config", tail)
        self.assertNotIn("\x1b]7501", tail)
        self.assertNotIn("]7501", tail)

    def test_status_seq_is_monotonic(self):
        self.spawn("agent_states.py", env={"PYTHONUNBUFFERED": "1"})
        seen = []
        deadline = time.time() + 2
        while time.time() < deadline:
            seen.append(self.get("/status")["seq"])
            time.sleep(0.05)
        self.assertEqual(seen, sorted(seen))


class TestAck(DaemonCase):
    def test_ack_drops_a_finished_record(self):
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "blocked")
        self.post("/input", {"text": "yes", "enter": True})
        self.wait_for(lambda s: self.state(s) == "done")
        out = self.post("/ack", {"id": "(root)"})
        self.assertTrue(out["changed"])
        self.assertEqual(self.get("/status")["records"], [])

    def test_ack_finished_only_drops_done_and_error(self):
        self.spawn("agent_tree.py")
        self.wait_for(lambda s: any(r["state"] == "blocked" for r in s["records"]))
        out = self.post("/ack", {"finished": True})
        self.assertFalse(out["changed"])
        self.assertTrue(self.get("/status")["records"])

        out = self.post("/ack", {"id": "eu-west"})
        self.assertTrue(out["changed"])
        ids = [r["id"] for r in self.get("/status")["records"]]
        self.assertNotIn("eu-west", ids)
        self.assertIn("us-east", ids)

    def test_ack_needs_an_id_or_finished(self):
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "blocked")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/ack", {})
        self.assertEqual(ctx.exception.code, 400)
        self.assertTrue(self.get("/status")["records"])


class TestYesNoOverride(DaemonCase):
    extra_env = {"CORNEMAN_YESNO": '{"demo": {"yes": "approve", "no": "deny"}}',
                 "CORNEMAN_RECORDER": FAKE_RECORDER + " tone",
                 "PYTHONPATH": str(ROOT / "daemon" / "tests" / "fake_stt")}

    @unittest.skipUnless(HAVE_NUMPY, "voice tests need numpy for the engine decode")
    def test_app_override_changes_the_word(self):
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "blocked")
        self.post("/ptt/start", {})
        time.sleep(0.3)
        out = self.post("/ptt/stop", {})
        self.assertEqual(out["sent"], "approve")
        self.wait_for(lambda s: any("you said 'approve'" in (r.get("msg") or "")
                                    for r in s["records"]), timeout=5)


class TestTts(DaemonCase):
    extra_env = {
        "CORNEMAN_TTS": "1",
        "CORNEMAN_TTS_CMD": (
            f"{sys.executable} -c \"import sys; open('/tmp/cornerman-tts.txt','a')"
            f".write(sys.argv[1] + chr(10))\" {{text}}"
        ),
    }

    def test_tts_endpoint_reports_engine_and_toggles(self):
        out = self.get("/tts")
        self.assertTrue(out["enabled"])
        self.assertTrue(out["available"])
        self.assertEqual(out["engine"], "custom")
        self.assertEqual(out["volume"], 80)
        self.assertFalse(self.post("/tts", {"enabled": False})["enabled"])
        self.assertFalse(self.get("/tts")["enabled"])
        self.assertTrue(self.post("/tts", {"enabled": True})["enabled"])
        self.assertEqual(self.post("/tts", {"volume": 55})["volume"], 55)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/tts", {"enabled": "yes"})
        self.assertEqual(ctx.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/tts", {"volume": 101})
        self.assertEqual(ctx.exception.code, 400)

    def test_tts_test_speaks_even_when_disabled(self):
        path = "/tmp/cornerman-tts.txt"
        try:
            os.unlink(path)
        except OSError:
            pass
        self.post("/tts", {"enabled": False})
        out = self.post("/tts/test", {"text": "say this"})
        self.assertTrue(out["ok"])
        deadline = time.time() + 5
        while time.time() < deadline and not os.path.exists(path):
            time.sleep(0.05)
        self.assertIn("say this", Path(path).read_text())

    def test_blocked_is_spoken_and_working_is_not(self):
        path = "/tmp/cornerman-tts.txt"
        try:
            os.unlink(path)
        except OSError:
            pass
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "blocked")
        # The same record that is spoken must stay visible to the overlay:
        # TTS alone is not a notification.
        status = self.get("/status")
        self.assertTrue(
            any(r.get("state") == "blocked" for r in status.get("records") or []),
            "blocked request must also be a card source")
        deadline = time.time() + 5
        while time.time() < deadline and not os.path.exists(path):
            time.sleep(0.05)
        spoken = open(path).read() if os.path.exists(path) else ""
        self.assertIn("Apply 3 changes?", spoken)

        self.post("/input", {"text": "yes", "enter": True})
        self.wait_for(lambda s: self.state(s) == "done")
        time.sleep(0.3)
        self.assertNotIn("Applying", open(path).read())


class TestSources(DaemonCase):
    extra_env = {"PATH": f"{FIXTURES / 'bin'}:{os.environ.get('PATH', '')}"}

    def test_lists_sources_and_the_default(self):
        out = self.get("/sources")
        self.assertEqual(out["default"], "alsa_input.test")
        self.assertEqual(out["default_label"], "Test Microphone")
        self.assertEqual(out["sink"], "alsa_output.test")
        names = [s["name"] for s in out["sources"]]
        self.assertIn("alsa_input.test", names)
        labels = {s["name"]: s["label"] for s in out["sources"]}
        self.assertEqual(labels["alsa_input.test"], "Test Microphone")
        self.assertEqual(labels["alsa_output.hdmi.monitor"], "Monitor of HDMI Output")
        monitors = [s for s in out["sources"] if s["monitor"]]
        self.assertEqual([m["name"] for m in monitors], ["alsa_output.hdmi.monitor"])


class TestSourceLabels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from daemon.voice import AudioSources
        cls.mod = AudioSources

    def test_description_is_the_human_label(self):
        desc = self.mod.parse_pactl_descriptions(
            "Source #1\n\tState: RUNNING\n\tName: alsa_input.x\n"
            "\tDescription: USB Microphone\n\tDriver: PipeWire\n")
        srcs = self.mod.parse_pactl_sources(
            "1\talsa_input.x\tPipeWire\ts16le 1ch 48000Hz\tIDLE\n", desc)
        self.assertEqual(srcs[0]["label"], "USB Microphone")

    def test_pretty_fallback_for_a_node_name(self):
        self.assertEqual(
            self.mod.pretty_source_name(
                "alsa_input.usb-Moondrop_USB-C_Audio-00.mono-fallback"),
            "Moondrop USB-C Audio-00")
        self.assertEqual(self.mod.pretty_source_name("alsa_output.hdmi.monitor"),
                         "hdmi")

    def test_missing_description_falls_back(self):
        srcs = self.mod.parse_pactl_sources(
            "2\talsa_input.test\tPipeWire\ts16le 1ch 48000Hz\tIDLE\n")
        self.assertEqual(srcs[0]["label"], "test")


class TestShutdown(DaemonCase):
    def _child_that_writes_on_hup(self):
        path = tempfile.mktemp(prefix="cornerman-hup-")
        code = (
            "import os, signal, time\n"
            f"p = {path!r}\n"
            "signal.signal(signal.SIGHUP, lambda *a: ("
            "open(p, 'w').write('hup'), os._exit(0)))\n"
            "print('ready', flush=True)\n"
            "time.sleep(60)\n"
        )
        self.post("/spawn", {"cmd": [sys.executable, "-u", "-c", code]})
        deadline = time.time() + 5
        while time.time() < deadline and "ready" not in self.get("/tail")["tail"]:
            time.sleep(0.05)
        self.assertIn("ready", self.get("/tail")["tail"])
        self.addCleanup(lambda: os.unlink(path) if os.path.exists(path) else None)
        return path

    def test_shutdown_stops_the_daemon(self):
        self.assertTrue(self.post("/shutdown", {})["ok"])
        self.proc.wait(timeout=5)  # the port is free for a replacement

    def test_sigterm_hangs_up_the_child(self):
        path = self._child_that_writes_on_hup()
        self.proc.terminate()
        self.proc.wait(timeout=5)
        deadline = time.time() + 3
        while time.time() < deadline and not os.path.exists(path):
            time.sleep(0.05)
        self.assertTrue(os.path.exists(path), "child did not receive SIGHUP")
        self.assertEqual(Path(path).read_text(), "hup")


class TestKill(DaemonCase):
    def test_kill_ends_the_session_and_clears_records(self):
        self.post("/spawn", {"cmd": [sys.executable, "-u", "-c",
                                     "import time; print('up', flush=True); time.sleep(60)"]})
        self.wait_for(lambda s: "up" in self.get("/tail")["tail"])
        self.assertTrue(self.post("/kill", {})["ok"])
        time.sleep(0.4)
        status = self.get("/status")
        self.assertFalse(status["alive"])
        self.assertEqual(status["records"], [])
        # the name is free again
        self.assertTrue(self.post("/spawn", {"cmd": ["bash"]})["ok"])

    def test_kill_without_a_session_conflicts(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/kill", {})
        self.assertEqual(ctx.exception.code, 409)


class TestSessions(DaemonCase):
    def test_named_sessions_run_independently(self):
        self.post("/spawn", {"session": "review", "cmd": [
            sys.executable, "-u", str(FIXTURES / "fake_agent.py")]})
        self.post("/spawn", {"session": "build", "cmd": [
            sys.executable, "-u", "-c",
            "import time; print('build', flush=True); time.sleep(60)"]})

        deadline = time.time() + 8
        while time.time() < deadline:
            review = self.get("/status?session=review")
            if any(r["state"] == "blocked" for r in review["records"]):
                break
            time.sleep(0.05)
        else:
            self.fail("review never reached blocked")

        sessions = {s["session"]: s for s in self.get("/sessions")["sessions"]}
        self.assertEqual(set(sessions), {"review", "build"})
        self.assertTrue(sessions["review"]["alive"])
        self.assertEqual(sessions["review"]["worst"]["state"], "blocked")
        self.assertTrue(sessions["build"]["alive"])

        # Talking to one pty leaves the other running.
        self.post("/input", {"session": "review", "text": "yes", "enter": True})
        deadline = time.time() + 5
        while time.time() < deadline:
            review = self.get("/status?session=review")
            if any(r["state"] == "done" for r in review["records"]):
                break
            time.sleep(0.05)
        self.assertTrue(self.get("/status?session=build")["alive"])


class TestFinished(DaemonCase):
    """A working/blocked -> idle transition is a completion, not silence."""

    def test_working_to_idle_emits_a_finished_event(self):
        code = (
            "import base64, sys, time\n"
            "def st(s, m):\n"
            "    msg = base64.b64encode(m.encode()).decode()\n"
            "    sys.stdout.write('\\x1b]7501;state=%s:msg=%s\\x1b\\\\' % (s, msg))\n"
            "    sys.stdout.flush()\n"
            "st('working', 'Reading')\n"
            "time.sleep(0.2)\n"
            "st('idle', 'All done')\n"
            "time.sleep(0.2)\n"
            "st('idle', 'All done again')\n"
            "time.sleep(5)\n"
        )
        self.post("/spawn", {"cmd": [sys.executable, "-u", "-c", code]})
        deadline = time.time() + 5
        row = None
        while time.time() < deadline:
            row = next((s for s in self.get("/sessions")["sessions"]
                        if s["session"] == "main"), None)
            if row and row.get("finished"):
                break
            time.sleep(0.05)
        self.assertIsNotNone(row)
        self.assertEqual(row["finished"]["state"], "done")
        self.assertEqual(row["finished"]["msg"], "All done")
        self.assertEqual(row["finished"]["finished_seq"], 1)

        # A repeated idle is not a second completion.
        time.sleep(0.5)
        row = next(s for s in self.get("/sessions")["sessions"]
                   if s["session"] == "main")
        self.assertEqual(row["finished"]["finished_seq"], 1)

        # Dismissing the completion must not leave a stale done card behind.
        self.post("/ack", {"finished": True})
        row = next(s for s in self.get("/sessions")["sessions"]
                   if s["session"] == "main")
        self.assertIsNone(row["finished"])


class TestLogging(DaemonCase):
    def test_spawn_and_exit_tail_are_logged(self):
        self.post("/spawn", {"cmd": [
            sys.executable, "-u", "-c",
            "import sys; print('hello-log', flush=True); sys.exit(3)"]})
        self.wait_for(lambda s: s["exit"] == 3)
        self.proc.terminate()
        self.proc.wait(timeout=5)
        log = self.proc.stdout.read()
        self.assertIn("spawn pid=", log)
        self.assertIn("hello-log", log)
        self.assertIn("exit code=3", log)


class TestRendering(DaemonCase):
    def test_binary_output_is_clean_and_wide_chars_survive(self):
        self.spawn("agent_binary.py")
        self.wait_for(lambda s: self.state(s) == "done", timeout=10)
        tail = self.get("/tail")["tail"]
        self.assertNotIn("]7501", tail)
        self.assertIn("before-middle after-middle", tail)
        self.assertIn("日本語", tail)
        self.assertIn("\x1b[1;32m", tail)  # ANSI passes through untouched
        # the emoji lives inside the base64 msg, not in the raw stream
        self.assertIn("🎉", self.get("/status")["records"][0]["msg"])

    def test_tree_worst_record_and_app_inheritance(self):
        self.spawn("agent_tree.py")
        s = self.wait_for(lambda s: any(r["state"] == "blocked" for r in s["records"]))
        ids = {r["id"]: r for r in s["records"]}
        self.assertIn("eu-west", ids)
        self.assertEqual(ids["eu-west"]["app"], "deploy")  # inherited from root
        self.assertEqual(ids["us-east"]["progress"], 40)

    def test_resize_delivers_sigwinch(self):
        path = tempfile.mktemp(prefix="cornerman-winch-")
        code = (
            "import os, signal, time\n"
            f"p = {path!r}\n"
            "signal.signal(signal.SIGWINCH, lambda *a: open(p, 'w').write('winch'))\n"
            "print('winch-ready', flush=True)\n"
            "time.sleep(60)\n"
        )
        self.addCleanup(lambda: os.unlink(path) if os.path.exists(path) else None)
        self.post("/spawn", {"cmd": [sys.executable, "-u", "-c", code]})
        deadline = time.time() + 5
        while time.time() < deadline and "winch-ready" not in self.get("/tail")["tail"]:
            time.sleep(0.05)
        self.assertIn("winch-ready", self.get("/tail")["tail"])
        self.post("/resize", {"cols": 100, "rows": 30})
        deadline = time.time() + 3
        while time.time() < deadline and not os.path.exists(path):
            time.sleep(0.05)
        self.assertTrue(os.path.exists(path), "child did not receive SIGWINCH")

    def test_resize_reaches_the_child(self):
        code = ("import shutil,sys; sys.stdin.readline();"
                "print('SIZE', shutil.get_terminal_size(), flush=True)")
        self.post("/spawn", {"cmd": [sys.executable, "-u", "-c", code]})
        self.assertTrue(self.post("/resize", {"cols": 100, "rows": 30})["ok"])
        time.sleep(0.2)
        self.post("/input", {"text": "go", "enter": True})
        deadline = time.time() + 5
        while time.time() < deadline:
            if "SIZE" in self.get("/tail")["tail"]:
                break
            time.sleep(0.05)
        tail = self.get("/tail")["tail"]
        self.assertIn("columns=100", tail)
        self.assertIn("lines=30", tail)

    def test_submitted_text_is_a_bracketed_paste_and_enter_is_separate(self):
        """Claude Code's composer treats text+CR in one read as a paste.

        The trailing CR then lands as a newline in the input box instead of
        submitting, so the transcript must be one paste block and Enter must
        arrive as its own key event.
        """
        code = (
            "import os, sys, time, tty\n"
            "tty.setraw(0)\n"
            "os.write(1, b'\\x1b[?2004h')\n"
            "time.sleep(0.3)\n"
            "a = os.read(0, 1024)\n"
            "time.sleep(0.06)\n"
            "b = os.read(0, 1024)\n"
            "os.write(1, b'GOT:'+a.hex().encode()+b'+'+b.hex().encode()+b'\\n')\n"
            "time.sleep(1)\n"
        )
        self.post("/spawn", {"session": "paste",
                             "cmd": [sys.executable, "-u", "-c", code]})
        time.sleep(0.6)
        self.post("/input", {"session": "paste", "text": "hello world",
                             "enter": True})
        deadline = time.time() + 5
        tail = ""
        while time.time() < deadline:
            tail = self.get("/tail?session=paste").get("tail", "")
            if "GOT:" in tail:
                break
            time.sleep(0.05)
        self.assertIn("GOT:", tail)
        got = tail.split("GOT:", 1)[1].splitlines()[0]
        pasted, enter = got.split("+", 1)
        self.assertEqual(bytes.fromhex(pasted),
                         b"\x1b[200~hello world\x1b[201~")
        self.assertEqual(bytes.fromhex(enter), b"\r")

    def test_enter_is_a_carriage_return_for_raw_tuis(self):
        code = ("import sys, tty; tty.setraw(sys.stdin.fileno());"
                "b = sys.stdin.buffer.read(2); print(list(b), flush=True)")
        self.post("/spawn", {"cmd": [sys.executable, "-u", "-c", code]})
        time.sleep(0.2)
        self.post("/input", {"text": "a", "enter": True})
        deadline = time.time() + 5
        while time.time() < deadline:
            if "[97, 13]" in self.get("/tail")["tail"]:
                break
            time.sleep(0.05)
        self.assertIn("[97, 13]", self.get("/tail")["tail"])

    def test_spam_is_coalesced_not_crashing(self):
        self.spawn("agent_spam.py")
        self.wait_for(lambda s: self.state(s) == "done", timeout=20)
        self.assertEqual(self.get("/status")["records"][0]["app"], "spam")


class TestWebSocket(DaemonCase):
    """L2: the /term WS endpoint — handshake, status-on-join, input injection."""

    def _recv_frame(self, s):
        def _exact(n):
            nonlocal_pending = self._ws_leftover
            buf = self._ws_leftover
            self._ws_leftover = b""
            while len(buf) < n:
                chunk = s.recv(n - len(buf))
                if not chunk:
                    raise ConnectionError("closed")
                buf += chunk
            if len(buf) > n:
                self._ws_leftover = buf[n:]
                buf = buf[:n]
            return buf
        hdr = _exact(2)
        opcode = hdr[0] & 0x0F
        length = hdr[1] & 0x7F
        if length == 126:
            length = int.from_bytes(_exact(2), "big")
        elif length == 127:
            length = int.from_bytes(_exact(8), "big")
        payload = _exact(length) if length else b""
        return opcode, payload

    def _send_text(self, s, text):
        import os
        data = text.encode()
        mask = os.urandom(4)
        s.sendall(bytes([0x81, 0x80 | len(data)]) + mask +
                  bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def test_handshake_and_status_on_join(self):
        self.spawn("fake_agent.py")
        s, resp = self._ws_connect()
        self.assertIn(b"101", resp.split(b"\r\n")[0])
        op, payload = self._recv_frame(s)
        self.assertEqual(op, 0x1)  # text frame
        msg = json.loads(payload)
        self.assertEqual(msg["type"], "status")
        self.assertIn("records", msg)
        s.close()

    def test_status_frame_carries_the_pty_grid(self):
        self.post("/spawn", {"session": "sized", "cols": 100, "rows": 24,
                             "cmd": [sys.executable, "-u", "-c",
                                     "import time; time.sleep(60)"]})
        s, _ = self._ws_connect("/term?session=sized")
        op, payload = self._recv_frame(s)
        self.assertEqual(op, 0x1)
        frame = json.loads(payload)
        self.assertEqual((frame["cols"], frame["rows"]), (100, 24))
        s.close()

    def test_replay_sends_the_recent_pty_output_on_first_connect(self):
        self.post("/spawn", {"cmd": [
            sys.executable, "-u", "-c",
            "import time; print('replay-marker', flush=True); time.sleep(60)"]})
        deadline = time.time() + 5
        while time.time() < deadline and "replay-marker" not in self.get("/tail")["tail"]:
            time.sleep(0.05)

        s, resp = self._ws_connect("/term?session=main&replay=1")
        self.assertIn(b"101", resp.split(b"\r\n")[0])
        op, payload = self._recv_frame(s)
        self.assertEqual(op, 0x2)  # binary history first
        self.assertIn(b"replay-marker", payload)
        s.close()

        # A reconnect (no replay flag) starts with status and keeps the buffer.
        s, _ = self._ws_connect("/term?session=main")
        op, payload = self._recv_frame(s)
        self.assertEqual(op, 0x1)
        self.assertEqual(json.loads(payload)["type"], "status")
        s.close()

    def test_attach_asks_a_full_screen_tui_to_repaint(self):
        # Reproduces the "only the diff is visible" bug: a TUI paints once,
        # then emits diffs. A reattached client only has the byte-ring tail,
        # so it needs a real size change to make the app paint every cell.
        code = (
            "import os, signal, sys, time\n"
            "last = os.get_terminal_size()\n"
            "def on_winch(*_):\n"
            "    global last\n"
            "    now = os.get_terminal_size()\n"
            "    if now != last:\n"
            "        last = now\n"
            "        print('REPAINT', now.columns, now.lines, flush=True)\n"
            "signal.signal(signal.SIGWINCH, on_winch)\n"
            "print('REPAINT-READY', flush=True)\n"
            "while True: time.sleep(1)\n"
        )
        self.post("/spawn", {"cols": 100, "rows": 30,
                             "cmd": [sys.executable, "-u", "-c", code]})
        deadline = time.time() + 5
        while time.time() < deadline and "REPAINT-READY" not in self.get("/tail")["tail"]:
            time.sleep(0.05)
        self.assertIn("REPAINT-READY", self.get("/tail")["tail"])

        s, _ = self._ws_connect("/term?session=main&replay=1")
        s.settimeout(3)
        seen = b""
        try:
            while b"REPAINT 100 30" not in seen:
                op, payload = self._recv_frame(s)
                if op == 0x2:
                    seen += payload
        except socket.timeout:
            pass
        s.close()
        self.assertIn(b"REPAINT 100 30", seen,
                      "attach must trigger a full-screen repaint")

    def test_ws_input_reaches_child(self):
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "blocked")
        s, _ = self._ws_connect()
        self._recv_frame(s)  # status-on-join
        self._send_text(s, json.dumps({"type": "input", "text": "yes", "enter": True}))
        s.close()  # release the WS so the daemon's broadcasts never block on it
        self.wait_for(lambda s: self.state(s) == "done", timeout=10)
        self.assertIn("Applied", self.get("/status")["records"][0]["msg"])
        s.close()

    def test_scroll_relays_to_terminal_clients(self):
        self.spawn("fake_agent.py")
        s, _ = self._ws_connect()
        self._recv_frame(s)  # status-on-join
        self.post("/scroll", {"delta": 7})
        s.settimeout(3)
        scroll = None
        try:
            for _ in range(20):
                op, payload = self._recv_frame(s)
                if op != 0x1:
                    continue
                msg = json.loads(payload)
                if msg.get("type") == "scroll":
                    scroll = msg
                    break
        except socket.timeout:
            pass
        s.close()
        self.assertIsNotNone(scroll, "scroll frame never reached the client")
        self.assertEqual(scroll["delta"], 7)

    def test_key_types_named_keys_and_repeats(self):
        self.post("/spawn", {"cmd": [sys.executable, "-u",
                                     str(FIXTURES / "key_agent.py")]})

        def tail():
            return self.get("/tail")["tail"]

        deadline = time.time() + 5
        while time.time() < deadline and "ready" not in tail():
            time.sleep(0.05)
        self.assertIn("ready", tail(), "key_agent must enter raw mode")
        self.assertTrue(self.post("/key", {"key": "up"})["ok"])
        deadline = time.time() + 5
        while time.time() < deadline and "<1b><5b><41>" not in tail():
            time.sleep(0.05)
        self.assertIn("<1b><5b><41>", tail(), "up must send ESC [ A")
        self.post("/key", {"key": "down"})
        self.post("/key", {"key": "enter", "repeat": 2})
        deadline = time.time() + 5
        while time.time() < deadline and "<0d><0d>" not in tail():
            time.sleep(0.05)
        self.assertIn("<1b><5b><42>", tail(), "down must send ESC [ B")
        self.assertIn("<0d><0d>", tail(), "repeat must send Enter twice")
        self.assertEqual(
            self.post("/key", {"key": "enter", "repeat": 3})["repeat"], 3)

    def test_key_validates_name_repeat_and_session(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/key", {"key": "up"})
        self.assertEqual(ctx.exception.code, 409)  # no live session
        self.spawn("fake_agent.py")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/key", {"key": "sideways"})
        self.assertEqual(ctx.exception.code, 400)
        for repeat in (0, 51, "x"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.post("/key", {"key": "enter", "repeat": repeat})
            self.assertEqual(ctx.exception.code, 400)

    def test_scroll_validates_delta_and_session(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/scroll", {"delta": 5})
        self.assertEqual(ctx.exception.code, 409)  # no live session
        self.spawn("fake_agent.py")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/scroll", {"delta": "sideways"})
        self.assertEqual(ctx.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/scroll", {"delta": 201})
        self.assertEqual(ctx.exception.code, 400)

    def test_ws_rejects_missing_session(self):
        s, resp = self._ws_connect("/term?session=nope")
        self.assertIn(b"409", resp.split(b"\r\n")[0])
        s.close()


class TestUiState(DaemonCase):
    """L2: /ui is the renderer-agnostic mailbox for the native overlay."""

    def test_defaults_and_partial_updates(self):
        ui = self.get("/ui")
        self.assertEqual(ui["mode"], "hidden")
        self.assertEqual(ui["session"], "main")
        self.assertIsNone(ui["bounds"])
        self.assertEqual(ui["alerts"], [])
        self.assertEqual(ui["seq"], 0)

        updated = self.post("/ui", {
            "mode": "preview", "session": "oc", "preview": "review",
            "bounds": {"x": 12, "y": 20, "width": 400, "height": 240},
            "alerts": [
                {"session": "review", "label": "Review", "state": "error",
                 "message": "tests failed",
                 "bounds": {"x": 8, "y": 8, "width": 380, "height": 52}},
                {"session": "oc", "label": "OC", "state": "blocked",
                 "message": "may I?"},
                {"session": "x", "label": "X", "state": "working",
                 "message": "ignored"},
            ],
            "render_w": 800, "render_h": 600,
            "screen_w": 1500, "screen_h": 844,
            "qam_w": 342, "qam_candidates": 0, "qam_source": "window40",
            "build": "abc1234", "opacity": 0.55, "scale": 1.25, "qam": True, "dpr": 2,
        })
        self.assertEqual(updated["mode"], "preview")
        self.assertEqual(updated["preview"], "review")
        self.assertEqual(updated["bounds"],
                         {"x": 12, "y": 20, "width": 400, "height": 240})
        self.assertEqual(updated["scale"], 1.25)
        self.assertEqual(updated["render_w"], 800)
        self.assertEqual(updated["render_h"], 600)
        self.assertEqual(updated["screen_w"], 1500)
        self.assertEqual(updated["screen_h"], 844)
        self.assertEqual(updated["qam_w"], 342)
        self.assertEqual(updated["qam_candidates"], 0)
        self.assertEqual(updated["qam_source"], "window40")
        self.assertEqual(updated["build"], "abc1234")
        self.assertEqual(updated["opacity"], 0.55)
        self.assertTrue(updated["qam"])
        self.assertEqual(updated["seq"], 1)
        self.assertEqual(len(updated["alerts"]), 2)
        self.assertEqual(updated["alerts"][0]["state"], "error")
        self.assertEqual(updated["alerts"][0]["bounds"],
                         {"x": 8, "y": 8, "width": 380, "height": 52})
        self.assertIsNone(updated["alerts"][1]["bounds"])

        # A later partial update keeps the rest of the mailbox.
        hidden = self.post("/ui", {"mode": "hidden", "qam": False})
        self.assertEqual(hidden["mode"], "hidden")
        self.assertEqual(hidden["session"], "oc")
        self.assertEqual(hidden["preview"], "review")
        self.assertEqual(hidden["bounds"]["width"], 400)
        self.assertGreater(hidden["seq"], 1)

    def test_bad_mode_is_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/ui", {"mode": "fullscreen"})
        self.assertEqual(ctx.exception.code, 400)

    def test_status_carries_the_pty_grid(self):
        self.post("/spawn", {"session": "sized", "cols": 100, "rows": 24,
                             "cmd": [sys.executable, "-u", "-c",
                                     "import time; time.sleep(60)"]})
        status = self.get("/status?session=sized")
        self.assertEqual((status["cols"], status["rows"]), (100, 24))


class TestAuth(DaemonCase):
    """L2: CORNEMAN_TOKEN protects state, output and input; /health stays open."""

    token = "s3cret"

    def test_health_is_open(self):
        self.assertTrue(self.get("/health")["ok"])

    def test_state_and_tail_require_the_token(self):
        for path in ("/status", "/tail", "/sessions", "/tts", "/voice", "/ui"):
            for headers in ({}, {"Authorization": "Bearer wrong"}):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self.get(path, headers=headers, auth=False)
                self.assertEqual(ctx.exception.code, 401)
        self.assertIn("records", self.get("/status"))
        self.assertIn("tail", self.get("/tail"))
        self.assertIn("sessions", self.get("/sessions"))
        self.assertIn("enabled", self.get("/tts"))
        self.assertIn("mode", self.get("/ui"))

    def test_ws_requires_the_token(self):
        s, resp = self._ws_connect("/term?session=main")
        self.assertIn(b"401", resp.split(b"\r\n")[0])
        s.close()
        s, resp = self._ws_connect("/term?session=main&token=s3cret")
        self.assertIn(b"409", resp.split(b"\r\n")[0])  # authorized, no session
        s.close()


class TestRemoteBind(unittest.TestCase):
    def test_refuses_a_public_bind_without_a_token(self):
        env = dict(os.environ)
        env.pop("CORNERMAN_TOKEN", None)
        env.pop("CORNEMAN_TOKEN", None)
        proc = subprocess.run(
            [sys.executable, str(DAEMON), str(free_port()), "0.0.0.0"],
            env=env, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("CORNERMAN_TOKEN", proc.stderr)


@unittest.skipUnless(HAVE_NUMPY, "voice tests need numpy for the engine decode")
class TestVoice(DaemonCase):
    """L2: PTT capture -> silence gate -> WAV -> engine -> transcript injection."""

    extra_env = {
        "CORNEMAN_RECORDER": FAKE_RECORDER + " tone",
        "PYTHONPATH": str(ROOT / "daemon" / "tests" / "fake_stt"),
        "CORNEMAN_LAST_WAV": "/tmp/cornerman-test-last.wav",
    }

    def test_yes_answers_a_permission_prompt(self):
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "blocked")
        self.assertTrue(self.post("/ptt/start", {})["recording"])
        time.sleep(0.3)
        out = self.post("/ptt/stop", {})
        self.assertEqual(out["text"], "yes.")   # the stub engine's transcript
        self.assertEqual(out["sent"], "y")      # mapped for kind=permission
        self.assertGreater(out["seconds"], 0)
        self.assertGreater(out["level_dbfs"], -30)          # a real take, not noise
        self.assertEqual(out["wav"], "/tmp/cornerman-test-last.wav")
        self.assertGreater(os.path.getsize(out["wav"]), 1000)
        self.wait_for(lambda s: any("you said 'y'" in (r.get("msg") or "")
                                   for r in s["records"]), timeout=5)
        self.wait_for(lambda s: self.state(s) == "done")

    def test_ptt_start_needs_a_session(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/ptt/start", {})
        self.assertEqual(ctx.exception.code, 409)

    def test_stop_without_start_sends_nothing(self):
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "working")
        out = self.post("/ptt/stop", {})
        self.assertEqual(out["sent"], None)
        self.assertEqual(out["reason"], "no audio")
        self.assertEqual(self.state(self.get("/status")), "working")

    def test_stt_endpoint_accepts_wav(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(struct.pack("<4800h", *([1000] * 4800)))
        out = self.post_raw("/stt", buf.getvalue(), "audio/wav")
        self.assertEqual(out, {"text": "yes."})

    def test_voice_endpoint_reports_the_live_take(self):
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "working")
        idle = self.get("/voice")
        self.assertEqual((idle["mode"], idle["session"], idle["recording"]),
                         ("idle", None, False))
        self.assertEqual(idle["pending"], [])
        self.post("/ptt/start", {})
        live = self.get("/voice")
        self.assertEqual((live["mode"], live["session"], live["recording"]),
                         ("recording", "main", True))
        self.post("/ptt/stop", {})
        self.assertEqual(self.get("/voice")["recording"], False)

    def test_focus_is_sticky_and_can_be_cleared(self):
        self.assertEqual(self.post("/focus", {"session": "oc"})["focused"], "oc")
        self.assertEqual(self.get("/voice")["focused"], "oc")
        self.assertIsNone(self.post("/focus", {"session": ""})["focused"])
        self.assertIsNone(self.get("/voice")["focused"])


class TestVoiceGate(DaemonCase):
    """No agent may speak while the mic is live (docs/state.md invariant 2)."""

    extra_env = {
        "CORNEMAN_RECORDER": FAKE_RECORDER + " hang",
        "PYTHONPATH": str(ROOT / "daemon" / "tests" / "fake_stt"),
        "CORNEMAN_TTS": "1",
        "CORNEMAN_TTS_CMD": (
            f"{sys.executable} -c \"import sys; open('/tmp/cornerman-tts-gate.txt','a')"
            f".write(sys.argv[1] + chr(10))\" {{text}}"
        ),
    }

    def test_announcement_during_a_take_is_dropped(self):
        path = "/tmp/cornerman-tts-gate.txt"
        try:
            os.unlink(path)
        except OSError:
            pass
        self.post("/spawn", {"cmd": ["bash"], "session": "main"})
        self.post("/ptt/start", {})
        self.assertTrue(self.get("/voice")["recording"])
        # A different agent reports while the take is live; it must not speak.
        self.post("/spawn", {"cmd": [sys.executable, "-u",
                                     str(FIXTURES / "fake_agent.py")],
                             "session": "agent"})
        deadline = time.time() + 8
        while time.time() < deadline:
            if self.state(self.get("/status?session=agent")) == "blocked":
                break
            time.sleep(0.05)
        time.sleep(0.5)
        self.assertFalse(os.path.exists(path),
                         "TTS spoke while the microphone was recording")
        self.post("/ptt/stop", {})
        self.assertEqual(self.get("/voice")["mode"], "idle")

    def test_focused_agent_does_not_speak(self):
        path = "/tmp/cornerman-tts-gate.txt"
        try:
            os.unlink(path)
        except OSError:
            pass
        self.post("/focus", {"session": "main"})
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "blocked")
        time.sleep(0.5)
        self.assertFalse(os.path.exists(path),
                         "TTS spoke for the agent already on screen")


class TestVoiceSilence(DaemonCase):
    extra_env = {
        "CORNEMAN_RECORDER": FAKE_RECORDER + " silence",
        "PYTHONPATH": str(ROOT / "daemon" / "tests" / "fake_stt"),
    }

    def test_silence_is_not_sent_to_the_engine(self):
        self.spawn("fake_agent.py")
        self.post("/ptt/start", {})
        time.sleep(0.2)
        out = self.post("/ptt/stop", {})
        self.assertEqual((out["text"], out["sent"], out["reason"]), ("", None, "silence"))
        self.assertEqual(out["level_dbfs"], -120.0)  # why it was rejected
        self.wait_for(lambda s: self.state(s) == "working")  # let the fixture settle


class TestVoiceHang(DaemonCase):
    """A recorder that never emits must not keep the mic (PLAN M4 acceptance)."""

    extra_env = {
        "CORNEMAN_RECORDER": FAKE_RECORDER + " hang",
        "PYTHONPATH": str(ROOT / "daemon" / "tests" / "fake_stt"),
    }

    def test_stop_releases_the_mic(self):
        self.spawn("fake_agent.py")
        self.post("/ptt/start", {})
        started = time.time()
        out = self.post("/ptt/stop", {}, auth=True)
        self.assertLess(time.time() - started, 5)
        self.assertEqual(out["reason"], "no audio")
        self.assertTrue(self.post("/ptt/start", {})["recording"], "mic stayed hot")
        self.post("/ptt/stop", {})


@unittest.skipIf(
    importlib.util.find_spec("faster_whisper") is not None,
    "faster_whisper is installed in host Python",
)
class TestVoiceMissingStt(DaemonCase):
    """Starting PTT without STT installed fails fast with a clear error code."""

    extra_env = {"CORNEMAN_RECORDER": FAKE_RECORDER + " tone"}

    def test_ptt_start_fails_when_stt_is_missing(self):
        self.spawn("fake_agent.py")
        self.wait_for(lambda s: self.state(s) == "working")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/ptt/start", {})
        self.assertEqual(ctx.exception.code, 503)
        body = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertEqual(body.get("code"), "stt_missing")
        self.assertIn("Settings", body.get("error", ""))
        self.assertFalse(self.get("/voice")["recording"])


class TestScrollMouseModes(DaemonCase):
    """The daemon remembers mouse mode for renderers that join late.

    A preview renderer attaches to a long-running app and only receives the
    recent ring buffer, so it never sees the startup `?1000h`; the daemon
    sees the whole stream and tells every scroll which way to deliver it.
    """

    def spawn_script(self, script):
        self.post("/spawn", {"session": "modes",
                             "cmd": [sys.executable, "-u", "-c", script],
                             "cols": 80, "rows": 20})

    def test_mouse_mode_survives_a_split_sequence(self):
        # Split `?1000h` across two writes, then reset it later.
        self.spawn_script(
            "import os,time,tty\n"
            "tty.setraw(0)\n"
            "os.write(1, b'\\x1b[?1049h\\x1b[?10')\n"
            "time.sleep(0.2)\n"
            "os.write(1, b'00h\\x1b[?1006h')\n"
            "time.sleep(1.0)\n"
            "os.write(1, b'\\x1b[?1000l')\n"
            "time.sleep(5)\n")
        deadline = time.time() + 5
        while time.time() < deadline:
            if self.post("/scroll", {"session": "modes", "delta": 1}).get("mouse"):
                break
            time.sleep(0.05)
        self.assertTrue(self.post("/scroll", {"session": "modes", "delta": 1})["mouse"])
        time.sleep(1.2)
        self.assertFalse(self.post("/scroll", {"session": "modes", "delta": 1})["mouse"])

    def test_plain_shell_is_not_mouse_mode(self):
        self.spawn_script("import time\ntime.sleep(5)\n")
        time.sleep(0.3)
        self.assertFalse(self.post("/scroll", {"session": "modes", "delta": 1})["mouse"])


class TestTerminalColorQueries(DaemonCase):
    """The pty answers terminal color queries like a dark terminal would.

    A TUI paints its own background when nobody answers OSC 10/11 or DECRQM
    2031; a stale light palette then gives a white console in the dark panel.
    The daemon is the pty's other end, so it answers for any program -- local
    or remote over `ssh -t`.
    """

    def ask(self, script, theme=None):
        body = {"session": "theme",
                "cmd": [sys.executable, "-u", "-c", script],
                "cols": 80, "rows": 20}
        if theme:
            body["theme"] = theme
        self.post("/spawn", body)
        deadline = time.time() + 5
        tail = ""
        while time.time() < deadline:
            tail = self.get("/tail?session=theme").get("tail", "")
            if "REPLY:" in tail:
                break
            time.sleep(0.05)
        self.assertIn("REPLY:", tail)
        return tail.split("REPLY:", 1)[1].splitlines()[0]

    @staticmethod
    def script(body):
        return (
            "import os,select,time,tty\n"
            "tty.setraw(0)\n"
            "def ask(seq):\n"
            "    os.write(1, seq)\n"
            "    time.sleep(0.3)\n"
            "    r,_,_=select.select([0],[],[],1.0)\n"
            "    return os.read(0,1024) if r else b''\n"
            + body +
            "os.write(1, b'REPLY:'+data.hex().encode()+b'\\n')\n"
        )

    def test_osc11_reports_the_dark_background(self):
        reply = self.ask(self.script("data = ask(b'\\x1b]11;?\\x07')\n"))
        # ESC ] 11 ; rgb:1212/1616/1c1c BEL
        self.assertIn("1b5d31313b7267623a313231322f313631362f31633163", reply)

    def test_osc4_reports_the_palette_entry(self):
        reply = self.ask(self.script("data = ask(b'\\x1b]4;1;?\\x07')\n"))
        # ESC ] 4 ; 1 ; rgb:e0e0/6c6c/7575 BEL
        self.assertIn("1b5d343b313b7267623a653065302f366336632f37353735", reply)

    def test_decrqm_2031_reports_dark(self):
        reply = self.ask(self.script("data = ask(b'\\x1b[?2031$p')\n"))
        # ESC [ ? 2031 ; 1 $ y
        self.assertIn("1b5b3f323033313b312479", reply)

    def test_osc7501_probe_reports_the_protocol(self):
        """Claude Code gates all status reporting on this probe.

        It sends OSC 7501;? and treats silence as "unsupported", so no
        idle/working/blocked records ever arrive even though it implements
        the rest of the protocol.
        """
        reply = self.ask(self.script("data = ask(b'\\x1b]7501;?\\x07')\n"))
        self.assertIn("1b5d373530313b3f3a7374617465733d69646c65", reply)

    def test_da1_reports_primary_device_attributes(self):
        reply = self.ask(self.script("data = ask(b'\\x1b[c')\n"))
        # ESC [ ? 1 ; 2 c (VT100 with advanced video)
        self.assertIn("1b5b3f313b3263", reply)

    def test_every_da1_gets_an_answer(self):
        """pi spends one DA1 before its color query; the later one must survive.

        pi's terminal layer counts outstanding DA1s for keyboard-protocol
        negotiation. If the first is never answered, the second is consumed
        there and the TUI's color query waits for its timeout.
        """
        reply = self.ask(self.script(
            "a = ask(b'\\x1b[c')\n"
            "b = ask(b'\\x1b]11;?\\x07\\x1b[c')\n"
            "data = a + b\n"))
        self.assertEqual(reply.count("1b5b3f313b3263"), 2, reply)

    def test_color_query_with_da1_sentinel(self):
        """pi's exact shape: colors followed by DA1, which must answer last.

        pi's terminal layer also spends one DA1 on keyboard-protocol
        negotiation, so the daemon must answer every DA1; without this the
        color query still times out even though every color arrived.
        """
        reply = self.ask(self.script(
            "a = ask(b'\\x1b]10;?\\x07\\x1b]11;?\\x07"
            "\\x1b]4;0;?\\x07\\x1b]4;1;?\\x07\\x1b[c')\n"
            "data = a\n"))
        self.assertIn("1b5d31303b7267623a64386438", reply)  # OSC 10 fg
        self.assertIn("1b5d31313b7267623a31323132", reply)  # OSC 11 bg
        self.assertIn("1b5d343b303b7267623a31653165", reply)  # OSC 4 index 0
        # The DA1 sentinel is the last reply in the batch.
        self.assertTrue(reply.endswith("1b5b3f313b3263"), reply)

    def test_light_scheme_is_reported_to_new_sessions(self):
        reply = self.ask(self.script(
            "a = ask(b'\\x1b]11;?\\x07')\n"
            "b = ask(b'\\x1b[?2031$p')\n"
            "data = a + b\n"), theme="light")
        # white background
        self.assertIn("1b5d31313b7267623a666666662f666666662f6666666607", reply)
        # DECRQM 2031 reset = light
        self.assertIn("1b5b3f323033313b322479", reply)

    def test_light_scheme_reports_the_light_palette(self):
        reply = self.ask(self.script("data = ask(b'\\x1b]4;1;?\\x07')\n"),
                         theme="light")
        # ESC ] 4 ; 1 ; rgb:c2c2/2727/2d2d BEL
        self.assertIn("1b5d343b313b7267623a633263322f323732372f32643264", reply)

    def test_light_palette_keeps_ansi_hues(self):
        """pi's system theme derives token hues from these slots.

        The old VGA light palette had a purple-blue (H 264) in slot 4 and a
        pink-magenta (H 329) in slot 5, so pi's blue border came out purple
        and its violet border pink. Blue must stay blue and magenta violet.
        """
        reply = self.ask(self.script(
            "a = ask(b'\\x1b]4;2;?\\x07')\n"
            "b = ask(b'\\x1b]4;4;?\\x07')\n"
            "c = ask(b'\\x1b]4;5;?\\x07')\n"
            "data = a + b + c\n"), theme="light")
        self.assertIn("1b5d343b323b7267623a303030302f383438342f34613461", reply)
        self.assertIn("1b5d343b343b7267623a303030302f373837382f62366236", reply)
        self.assertIn("1b5d343b353b7267623a373737372f346234622f63626362", reply)

    def test_light_scheme_sets_colorfgbg(self):
        reply = self.ask(self.script(
            "data = os.environ.get('COLORFGBG', 'unset').encode()\n"),
            theme="light")
        # fg;bg = 0;15 for a light terminal (dark uses 15;0).
        self.assertIn(b"0;15".hex(), reply)

    def test_status_carries_the_scheme_for_renderers(self):
        """The preview needs the same scheme the pty reports to the app."""
        self.ask(self.script("data = b'ok\\n'\n"), theme="light")
        status = self.get("/status?session=theme")
        self.assertEqual(status.get("theme"), "light")
        rows = self.get("/sessions").get("sessions", [])
        self.assertTrue(any(r.get("session") == "theme" and r.get("theme") == "light"
                            for r in rows), rows)

    def test_query_survives_an_ssh_style_relay(self):
        """The answer crosses a relay, the way it does through `ssh -t`.

        The daemon session runs a bridge that owns a second (``remote``) pty;
        queries from the app reach the local pty as output and the daemon's
        reply is forwarded back to the app. This is the byte path SSH uses.
        """
        app = (
            "import os,select,time,tty\n"
            "tty.setraw(0)\n"
            "os.write(1, b'\\x1b]11;?\\x07')\n"
            "time.sleep(0.2)\n"
            "r,_,_=select.select([0],[],[],2.0)\n"
            "data=os.read(0,1024) if r else b''\n"
            "os.write(1, b'REPLY:'+data.hex().encode()+b'\\n')\n"
            "time.sleep(3)\n"
        )
        bridge = (
            "import os,pty,select,subprocess,sys,time,tty\n"
            "tty.setraw(0)\n"
            "m,s=pty.openpty()\n"
            "p=subprocess.Popen([sys.executable,'-u','-c',"
            + repr(app) +
            "],stdin=s,stdout=s,stderr=s,start_new_session=True)\n"
            "os.close(s)\n"
            "while True:\n"
            "    r,_,_=select.select([m,0],[],[],0.2)\n"
            "    if m in r:\n"
            "        d=os.read(m,65536)\n"
            "        if not d: break\n"
            "        os.write(1,d)\n"
            "    if 0 in r:\n"
            "        d=os.read(0,65536)\n"
            "        if not d: break\n"
            "        os.write(m,d)\n"
        )
        self.post("/spawn", {"session": "relay",
                             "cmd": [sys.executable, "-u", "-c", bridge],
                             "cols": 80, "rows": 20})
        deadline = time.time() + 6
        tail = ""
        while time.time() < deadline:
            tail = self.get("/tail?session=relay").get("tail", "")
            if "REPLY:" in tail:
                break
            time.sleep(0.05)
        self.assertIn("REPLY:", tail)
        reply = tail.split("REPLY:", 1)[1].splitlines()[0]
        self.assertIn("1b5d31313b7267623a313231322f313631362f31633163", reply)

    def test_query_split_across_reads_is_still_answered(self):
        reply = self.ask(self.script(
            "os.write(1, b'\\x1b]1')\n"
            "time.sleep(0.2)\n"
            "data = ask(b'1;?\\x07')\n"))
        self.assertIn("1b5d31313b7267623a313231322f313631362f31633163", reply)


class TestDaemonLogRotation(unittest.TestCase):
    """DaemonEnv.log rotates CORNERMAN_LOG_FILE in-process so logs stay bounded."""

    def test_log_rotates_in_process_and_caps_size(self):
        from unittest import mock
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from daemon.core.env import DaemonEnv

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "daemon.log"
            backup_path = Path(tmp) / "daemon.log.1"
            with mock.patch.dict(
                os.environ,
                {
                    "CORNERMAN_LOG_FILE": str(log_path),
                    "CORNERMAN_LOG_MAX_BYTES": "4096",
                },
                clear=False,
            ):
                for i in range(140):
                    DaemonEnv.log(f"entry-{i:03d} " + ("x" * 90))
            self.assertTrue(log_path.exists())
            self.assertTrue(backup_path.exists())
            self.assertLess(log_path.stat().st_size, 8192)
            self.assertLess(backup_path.stat().st_size, 8192)
            self.assertIn("entry-139", log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
