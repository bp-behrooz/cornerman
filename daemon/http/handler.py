"""HTTP and WebSocket request handler for the Cornerman daemon."""

import json
import os
import select
import threading
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from daemon.core.env import DaemonEnv
from daemon.core.errors import ConflictError
from daemon.core.session import KEYS
from daemon.rex import Endpoint, SshKnownHosts
from daemon.voice import (
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    AlreadyRecording,
    AudioSources,
    AudioWav,
    NoRecorder,
    RecorderFailed,
    SpeechText,
    SttEngine,
    TtsConfig,
)

from .request_reader import RequestReader
from .websocket import WebSocket


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    MAX_BODY = 16 * 1024 * 1024
    MAX_HEADER = 65536

    def __init__(self, *a, sessions=None, token=None, ui=None,
                 voice=None, stick=None, version="", **kw):
        self.sessions = sessions
        self.token = token
        self.ui = ui
        self.voice = voice
        self.stick = stick
        self.version = version
        super().__init__(*a, **kw)

    def log_message(self, *args):
        pass

    @staticmethod
    def session_writable(session):
        fn = getattr(session, "writable", None)
        return bool(fn()) if callable(fn) else getattr(session, "master", None) is not None

    @staticmethod
    def session_send_key(session, key, repeat=1):
        fn = getattr(session, "send_key", None)
        if callable(fn):
            fn(key, repeat)
        else:
            session.write(KEYS[key] * repeat, enter=False)

    @staticmethod
    def session_from_req(sessions, parsed, body):
        qs = parse_qs(parsed.query)
        name = (qs.get("session") or [None])[0]
        if name is None and isinstance(body, dict):
            name = body.get("session", "main")
        if name is None:
            name = "main"
        return name

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _content_length(self):
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return 0
        n = int(raw_len)
        if not 0 <= n <= self.MAX_BODY:
            raise ValueError("invalid Content-Length")
        return n

    def _body(self):
        try:
            n = self._content_length()
        except ValueError:
            return None
        raw = self.rfile.read(n) if n else b"{}"
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return None
        return obj if isinstance(obj, dict) else None

    def _auth(self):
        if not self.token:
            return True
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return DaemonEnv.check_token(auth[7:], self.token)
        return False

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/health":
            return self._json({"ok": True, "version": self.version,
                               "sessions": self.sessions.names(),
                               "stt": SttEngine.stt_status(),
                               "alive": self.sessions.any_alive()})
        if path == "/rex/hosts":
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            rex = self.sessions.rex
            return self._json({"hosts": rex.list_hosts() if rex else []})
        if path == "/status":
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            name = self.session_from_req(self.sessions, parsed, None)
            s = self.sessions.get(name)
            if s is None:
                return self._json({"seq": 0, "session": name, "alive": False,
                                   "exit": None, "records": []})
            return self._json(s.status())
        if path == "/sessions":
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            return self._json({"sessions": self.sessions.summary()})
        if path == "/tts":
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            return self._json(TtsConfig.tts_status())
        if path == "/voice":
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            return self._json(self.voice.snapshot())
        if path == "/ui":
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            return self._json(self.ui.snapshot())
        if path == "/input/status":
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            if self.stick is None:
                return self._json({"ok": True, "active": False,
                                   "source": "none", "devices": []})
            return self._json(self.stick.status())
        if path == "/sources":
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            return self._json(AudioSources.list_sources())
        if path == "/tail":
            if not self._auth():
                return self._json({"error": "unauthorized"}, 401)
            name = self.session_from_req(self.sessions, parsed, None)
            s = self.sessions.get(name)
            if s is None:
                return self._json({"tail": ""})
            return self._json({"tail": s.tail()})
        return self._json({"error": "not found"}, 404)

    @staticmethod
    def _validate_known_hosts_file(raw_path):
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("known_hosts_file must be a non-empty string")
        expanded = os.path.expanduser(raw_path.strip())
        if os.path.islink(expanded):
            raise ValueError("known_hosts_file must not be a symlink")
        ssh_dir = os.path.realpath(os.path.expanduser("~/.ssh"))
        real = os.path.realpath(expanded)
        try:
            in_ssh = os.path.commonpath([ssh_dir, real]) == ssh_dir
        except ValueError:
            in_ssh = False
        if not in_ssh or real == ssh_dir or "known_hosts" not in os.path.basename(real):
            raise ValueError("known_hosts_file must be a known_hosts file under ~/.ssh")
        return real

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if not self._auth():
            return self._json({"error": "unauthorized"}, 401)

        # /stt takes raw audio/wav body, not JSON
        if path == "/stt":
            try:
                n = self._content_length()
            except ValueError:
                return self._json({"error": "invalid Content-Length"}, 400)
            audio = self.rfile.read(n) if n else b""
            try:
                text = SttEngine.engine(audio)
            except Exception as e:
                return self._json({"error": f"stt failed: {e}"}, 500)
            return self._json({"text": text})

        body = self._body()
        if body is None:
            return self._json({"error": "bad json"}, 400)

        if path == "/tts":
            enabled = body.get("enabled")
            volume = body.get("volume")
            if enabled is None and volume is None:
                return self._json({"error": "enabled or volume required"}, 400)
            if enabled is not None and not isinstance(enabled, bool):
                return self._json({"error": "enabled must be true or false"}, 400)
            if volume is not None:
                try:
                    volume = int(volume)
                except (TypeError, ValueError):
                    return self._json({"error": "volume must be 0-100"}, 400)
                if not 0 <= volume <= 100:
                    return self._json({"error": "volume must be 0-100"}, 400)
            TtsConfig.tts_set_runtime(enabled, volume)
            DaemonEnv.log(f"tts: enabled={TtsConfig.tts_enabled()} volume={TtsConfig.current_volume()}")
            return self._json(TtsConfig.tts_status())
        if path == "/tts/test":
            return self._json(self.voice.test_voice(str(body.get("text") or "")))
        if path == "/focus":
            focused = self.voice.focus(body.get("session"))
            if self.sessions.rex is not None and not focused:
                if self.ui.snapshot().get("mode") not in ("preview", "mixed"):
                    self.sessions.rex.set_active_preview(None)
            return self._json({"ok": True, "focused": focused})
        if path == "/ui":
            try:
                state = self.ui.update(body)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if self.sessions.rex is not None:
                active = (state.get("preview")
                          if state.get("mode") in ("preview", "mixed") else None)
                self.sessions.rex.set_active_preview(active)
            return self._json(state)

        if path == "/rex/hosts":
            rex = self.sessions.rex
            if rex is None:
                return self._json({"error": "rex disabled"}, 503)
            try:
                host = rex.put_host(
                    body.get("label"), body.get("endpoint"), body.get("id", "")
                )
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True, "host": host})

        if path == "/rex/hosts/remove":
            rex = self.sessions.rex
            if rex is None:
                return self._json({"error": "rex disabled"}, 503)
            hid = str(body.get("id") or "").strip()
            if not hid:
                return self._json({"error": "id required"}, 400)
            return self._json({"ok": True, "removed": rex.remove_host(hid)})

        if path == "/rex/hosts/test":
            rex = self.sessions.rex
            if rex is None:
                return self._json({"error": "rex disabled"}, 503)
            endpoint = str(body.get("endpoint") or "").strip()
            try:
                return self._json(rex.test_host(endpoint))
            except Exception as e:
                err = str(e)
                lower = err.lower()
                if (
                    "host key verification failed" in lower
                    and "identification has changed" not in lower
                    and "offending" not in lower
                ):
                    try:
                        ep = Endpoint.parse_endpoint(endpoint)
                        if ep["scheme"] == "ssh":
                            probe = SshKnownHosts.probe_unknown_ssh_host(ep["target"], ep.get("port"))
                            if not probe.get("known", True):
                                return self._json({
                                    "ok": False,
                                    "error": err,
                                    "unknown_host": probe,
                                })
                    except Exception:
                        pass
                return self._json({"ok": False, "error": err})

        if path == "/ssh/check":
            endpoint = str(body.get("endpoint") or "").strip()
            command = body.get("command")
            try:
                if endpoint:
                    ep = Endpoint.parse_endpoint(endpoint)
                    if ep["scheme"] != "ssh":
                        return self._json({"ok": True, "ssh": False, "known": True})
                    target, port = ep["target"], ep.get("port")
                elif command:
                    parsed_cmd = SshKnownHosts.extract_ssh_target(command)
                    if parsed_cmd is None:
                        return self._json({"ok": True, "ssh": False, "known": True})
                    target, port = parsed_cmd
                else:
                    return self._json({"error": "endpoint or command required"}, 400)
                probe = SshKnownHosts.probe_unknown_ssh_host(target, port=port)
                return self._json({"ok": True, "ssh": True, **probe})
            except Exception as e:
                return self._json({"ok": False, "error": str(e)}, 400)

        if path == "/ssh/trust":
            known_hosts_line = body.get("known_hosts_line")
            fingerprint = body.get("fingerprint")
            if not isinstance(known_hosts_line, str) or not known_hosts_line.strip():
                return self._json({"ok": False, "error": "known_hosts_line required"}, 400)
            if not isinstance(fingerprint, str) or not fingerprint.strip():
                return self._json({"ok": False, "error": "fingerprint required"}, 400)
            kh_file = body.get("known_hosts_file")
            try:
                validated_file = (
                    self._validate_known_hosts_file(kh_file)
                    if kh_file is not None and kh_file != ""
                    else None
                )
                res = SshKnownHosts.trust_ssh_host_key(
                    known_hosts_line,
                    expected_fingerprint=fingerprint.strip(),
                    known_hosts_file=validated_file,
                )
                return self._json(res)
            except (ValueError, OSError, RuntimeError) as e:
                return self._json({"ok": False, "error": str(e)}, 400)

        if path == "/rex/spawn":
            rex = self.sessions.rex
            if rex is None:
                return self._json({"error": "rex disabled"}, 503)
            try:
                res = rex.spawn_session(
                    body.get("host_id"),
                    cmd=body.get("cmd"),
                    cwd=body.get("cwd"),
                    label=body.get("label"),
                )
            except KeyError as e:
                return self._json({"error": str(e)}, 404)
            except Exception as e:
                return self._json({"error": str(e)}, 400)
            return self._json(res)

        if path == "/spawn":
            name = body.get("session", "main")
            cmd = body.get("cmd")
            if not isinstance(cmd, list) or not cmd:
                return self._json({"error": "cmd required"}, 400)
            try:
                cols = int(body.get("cols", 120))
                rows = int(body.get("rows", 30))
            except (TypeError, ValueError, OverflowError):
                return self._json({"error": "cols/rows must be integers"}, 400)
            try:
                s = self.sessions.spawn(
                    name, cmd,
                    cwd=body.get("cwd"),
                    env=body.get("env"),
                    theme=body.get("theme"),
                    cols=cols,
                    rows=rows,
                )
            except ConflictError:
                DaemonEnv.log(f"session {name}: spawn rejected, already running")
                return self._json({"error": "session already running"}, 409)
            except OSError as e:
                DaemonEnv.log(f"session {name}: spawn failed cmd={cmd!r}: {e}")
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True, "pid": s.child.pid, "session": name})

        name = self.session_from_req(self.sessions, parsed, body)
        s = self.sessions.get(name)

        if path == "/ptt/start":
            return self._ptt_start(s, str(body.get("source") or ""))
        if path == "/ptt/stop":
            return self._ptt_stop(s)
        if path == "/shutdown":
            self._json({"ok": True})
            DaemonEnv.log("shutdown requested; stopping sessions")
            self.sessions.stop_all()
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        if path == "/scroll":
            if s is None:
                return self._json({"error": "no session"}, 409)
            try:
                delta = int(body.get("delta"))
            except (TypeError, ValueError):
                return self._json({"error": "delta required"}, 400)
            if not -200 <= delta <= 200:
                return self._json({"error": "delta must be -200..200"}, 400)
            if delta:
                DaemonEnv.log(f"scroll session={s.name} delta={delta} mouse={s.mouse_enabled()}")
                s.broadcast_scroll(delta)
            return self._json({"ok": True, "delta": delta,
                               "mouse": s.mouse_enabled()})

        if path == "/key":
            if s is None or not self.session_writable(s):
                return self._json({"error": "no session"}, 409)
            key = body.get("key")
            if key not in KEYS:
                return self._json({"error": "unknown key"}, 400)
            try:
                repeat = int(body.get("repeat", 1))
            except (TypeError, ValueError):
                return self._json({"error": "repeat must be an integer"}, 400)
            if not 1 <= repeat <= 50:
                return self._json({"error": "repeat must be 1..50"}, 400)
            try:
                self.session_send_key(s, key, repeat)
            except (BrokenPipeError, OSError, ConnectionError, TimeoutError) as e:
                return self._json({"error": str(e)}, 410)
            DaemonEnv.log(f"key session={s.name} key={key} repeat={repeat}")
            return self._json({"ok": True, "key": key, "repeat": repeat})

        if path == "/ack":
            if s is None:
                return self._json({"error": "no session"}, 409)
            if body.get("finished"):
                changed = s.ack(finished=True)
                if changed:
                    self.voice.forget(name)
                    self.voice.speech.drop_session(name)
            elif isinstance(body.get("id"), str):
                changed = s.ack(rid=body["id"])
                if changed:
                    self.voice.forget(name)
                    self.voice.speech.drop_record(name, body["id"])
            else:
                return self._json({"error": "id or finished required"}, 400)
            return self._json({"ok": True, "changed": changed})

        if path == "/kill":
            if s is None:
                return self._json({"error": "no session"}, 409)
            s.kill()
            self.voice.forget(name)
            self.voice.speech.drop_session(name)
            return self._json({"ok": True})

        if path == "/ptt/toggle":
            source = str(body.get("source") or "")
            if not self.voice.is_recording() and s is not None and not SttEngine.is_available():
                return self._json(
                    {
                        "error": "STT engine not installed — install voice support in Settings → Audio",
                        "code": "stt_missing",
                    },
                    503,
                )
            try:
                action, rec_name, pcm = self.voice.toggle_recording(
                    s.name if s else None, source or None
                )
            except NoRecorder as e:
                return self._json({"error": str(e)}, 503)
            except AlreadyRecording as e:
                return self._json({"error": str(e)}, 409)
            except RecorderFailed as e:
                return self._json({"error": f"recorder failed: {e.error}",
                                   "recorder_error": e.error}, 503)
            except OSError as e:
                return self._json({"error": str(e)}, 500)
            if action == "no_session":
                return self._json({"error": "no session"}, 409)
            if action == "stop":
                return self._finish_ptt_stop(s, rec_name, pcm)
            return self._json({"ok": True, "recording": True, "session": s.name})

        if path == "/input":
            if s is None or not self.session_writable(s):
                return self._json({"error": "no session"}, 409)
            text = str(body.get("text", ""))
            try:
                s.write(text, bool(body.get("enter", True)))
            except (BrokenPipeError, OSError, ConnectionError, TimeoutError) as e:
                return self._json({"error": str(e)}, 410)
            return self._json({"ok": True})

        if path == "/resize":
            if s is None or not self.session_writable(s):
                return self._json({"error": "no session"}, 409)
            try:
                cols = int(body.get("cols", 0))
                rows = int(body.get("rows", 0))
            except (TypeError, ValueError, OverflowError):
                return self._json({"error": "cols/rows must be integers"}, 400)
            if cols <= 0 or rows <= 0:
                return self._json({"error": "cols/rows required"}, 400)
            s.resize(cols, rows)
            return self._json({"ok": True, "cols": cols, "rows": rows})

        return self._json({"error": "not found"}, 404)

    # --- PTT -----------------------------------------------------------
    def _ptt_start(self, sess, source=""):
        if sess is None:
            return self._json({"error": "no session"}, 409)
        if not SttEngine.is_available():
            return self._json(
                {
                    "error": "STT engine not installed — install voice support in Settings → Audio",
                    "code": "stt_missing",
                },
                503,
            )
        try:
            self.voice.start_recording(sess.name, source or None)
        except NoRecorder as e:
            return self._json({"error": str(e)}, 503)
        except AlreadyRecording as e:
            return self._json({"error": str(e)}, 409)
        except RecorderFailed as e:
            return self._json({"error": f"recorder failed: {e.error}",
                               "recorder_error": e.error}, 503)
        except OSError as e:
            return self._json({"error": str(e)}, 500)
        return self._json({"ok": True, "recording": True, "session": sess.name})

    def _ptt_stop(self, sess):
        rec_name, pcm = self.voice.stop_recording(sess.name if sess else None)
        return self._finish_ptt_stop(sess, rec_name, pcm)

    def _finish_ptt_stop(self, sess, rec_name, pcm):
        try:
            target = self.sessions.get(rec_name) if rec_name else sess
            if target is None:
                return self._json({"error": "no session"}, 409)
            if not pcm:
                return self._json({"ok": True, "text": "", "sent": None,
                                   "reason": "no audio",
                                   "recorder_error": self.voice.recorder.error or None})
            speech = AudioWav.trim_silence(pcm)
            level = AudioWav.level_dbfs(pcm)
            keep = DaemonEnv.cm_env(None, "LAST_WAV") or None
            if keep:
                try:
                    fd = os.open(keep, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(AudioWav.wav_bytes(speech or pcm))
                except OSError:
                    keep = None
            if not speech:
                return self._json({"ok": True, "text": "", "sent": None,
                                   "reason": "silence",
                                   "level_dbfs": level, "wav": keep})
            with SttEngine.lock:
                try:
                    text = SttEngine.engine(AudioWav.wav_bytes(speech))
                except Exception as e:
                    return self._json({"error": f"stt failed: {e}"}, 500)
            text = " ".join(text.split())
            if not text:
                return self._json({"ok": True, "text": "", "sent": None,
                                   "reason": "silence"})
            written = SpeechText.transcript_input(
                text, target.worst(), SpeechText.yesno_overrides()
            )
            try:
                target.write(written, enter=True)
            except (BrokenPipeError, OSError) as e:
                return self._json({"error": str(e), "text": text}, 410)
            return self._json({"ok": True, "text": text, "sent": written,
                               "level_dbfs": level,
                               "seconds": round(len(speech) / (SAMPLE_RATE * SAMPLE_WIDTH), 2),
                               "wav": keep})
        finally:
            self.voice.finish()

    def handle(self):
        chunks = []
        total = 0
        request = b""
        while b"\r\n\r\n" not in request and total < self.MAX_HEADER:
            try:
                chunk = self.connection.recv(self.MAX_HEADER - total)
            except OSError:
                return
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            request = b"".join(chunks)
        if not request:
            return
        if self._looks_like_ws(request):
            self._serve_ws(request)
            return
        self.rfile = RequestReader(self.connection, request)
        self.raw_requestline = request.split(b"\r\n", 1)[0] + b"\r\n"
        super().handle()

    def _looks_like_ws(self, request):
        head = request.split(b"\r\n\r\n", 1)[0]
        try:
            lines = head.decode("latin1").split("\r\n")
        except Exception:
            return False
        if not lines:
            return False
        parts = lines[0].split()
        if len(parts) < 2 or parts[1].split("?")[0] != "/term":
            return False
        hdrs = {}
        for line in lines[1:]:
            if ":" in line:
                k, _, v = line.partition(":")
                hdrs[k.strip().lower()] = v.strip()
        return hdrs.get("upgrade", "").lower() == "websocket"

    def _serve_ws(self, request):
        head = request.split(b"\r\n\r\n", 1)[0]
        lines = head.decode("latin1").split("\r\n")
        parts = lines[0].split()
        query = parts[1].partition("?")[2] if len(parts) > 1 else ""
        hdrs = {}
        for line in lines[1:]:
            if ":" in line:
                k, _, v = line.partition(":")
                hdrs[k.strip().lower()] = v.strip()
        qs = parse_qs(query)
        session_name = (qs.get("session") or ["main"])[0]
        replay = (qs.get("replay") or ["0"])[0] in ("1", "true", "yes")
        if not DaemonEnv.check_token((qs.get("token") or [None])[0], self.token):
            self.connection.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n")
            return
        sess = self.sessions.get(session_name)
        if sess is None:
            self.connection.sendall(b"HTTP/1.1 409 Conflict\r\nContent-Length: 0\r\n\r\n")
            return
        if not WebSocket.handshake(self.connection, hdrs):
            return
        ws = WebSocket(self.connection)
        sess.add_sub(ws, replay=replay)
        try:
            while True:
                r, _, _ = select.select([self.connection], [], [], 0.2)
                if not r:
                    continue
                msg = ws.recv()
                if msg is None:
                    break
                kind, payload = msg
                if kind != "text":
                    continue
                try:
                    obj = json.loads(payload)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if not isinstance(obj, dict):
                    continue
                t = obj.get("type")
                if t == "input":
                    if self.session_writable(sess):
                        sess.write(str(obj.get("text", "")), bool(obj.get("enter", True)))
                elif t == "resize":
                    try:
                        cols = int(obj.get("cols", sess.cols))
                        rows = int(obj.get("rows", sess.rows))
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if cols > 0 and rows > 0:
                        sess.resize(cols, rows)
        except (OSError, ConnectionError, ValueError):
            pass
        finally:
            sess.remove_sub(ws)
            try:
                self.connection.close()
            except OSError:
                pass
