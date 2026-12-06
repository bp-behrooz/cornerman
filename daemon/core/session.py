"""Local pty Session: one pty + OSC 7501 parser + record store."""

import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import threading
import time

from daemon.osc7501 import Parser, RecordStore

from .env import DaemonEnv
from .theme import ThemePalette

RING = 65536
ENTER_DELAY = 0.02
KEYS = {
    "up": "\x1b[A",
    "down": "\x1b[B",
    "right": "\x1b[C",
    "left": "\x1b[D",
    "enter": "\r",
    "escape": "\x1b",
    "tab": "\t",
    "space": " ",
    "backspace": "\x7f",
}


class Session:
    """One pty + parser + record store. The daemon is the child's parent."""

    def __init__(self, name, cmd, cwd=None, env=None, cols=120, rows=30,
                 theme=None, voice=None):
        self.name = name
        self.cmd = cmd
        # The scheme this session reports to its app. Captured at spawn, so a
        # theme change applies to new/restarted agents, not a running one.
        self.theme = "light" if str(theme or "").strip().lower() == "light" else "dark"
        self.voice = voice
        self.store = RecordStore()
        self.output = b""
        self.child = None
        self.master = None
        self.exit = None
        self.cols = cols
        self.rows = rows
        self.lock = threading.Lock()
        self._write_lock = threading.Lock()
        self.subs = []          # WS clients subscribed to this session's output
        self._subs_lock = threading.Lock()
        self.finished = None    # last working/blocked -> idle completion
        self._finished_seq = 0
        # Last output bytes, so a terminal query split across two reads is
        # still answered (OSC 10/11 / DECRQM 2031 can arrive in pieces).
        self._query_tail = b""
        # DEC private modes the app has set (mouse tracking, alternate screen).
        # A renderer joining late only gets the recent ring buffer, so it never
        # sees the startup `?1049h/?1000h` sequences; the daemon tracks them
        # and tells the renderer how a scroll should be delivered.
        self._mode_tail = b""
        self.modes = set()

        env = dict(env or os.environ)
        # Generic terminal hint for tools that read COLORFGBG instead of
        # querying OSC 11 (`fg;bg`). Match the scheme this session reports;
        # a caller-supplied value wins.
        env.setdefault("COLORFGBG",
                       "0;15" if self.theme == "light" else "15;0")
        master, slave = pty.openpty()
        self._configure_tty(slave)
        try:
            child = subprocess.Popen(
                cmd, stdin=slave, stdout=slave, stderr=slave, env=env,
                start_new_session=True, close_fds=True, cwd=cwd,
            )
        except OSError as e:
            os.close(master)
            os.close(slave)
            DaemonEnv.log(f"session {name}: spawn failed cwd={cwd or '~'} cmd={cmd!r}: {e}")
            raise
        DaemonEnv.log(f"session {name}: spawn pid={child.pid} cwd={cwd or '~'} cmd={cmd!r}")
        os.close(slave)
        self.child = child
        self.master = master
        self._resize(cols, rows)
        self._thread = threading.Thread(target=self._reader, args=(master, Parser()), daemon=True)
        self._thread.start()

    # --- internal ---
    @staticmethod
    def _configure_tty(slave):
        """Disable echo only; keep line discipline otherwise."""
        import termios
        try:
            attrs = termios.tcgetattr(slave)
            attrs[3] &= ~termios.ECHO   # lflag: turn off echo
            termios.tcsetattr(slave, termios.TCSANOW, attrs)
        except (OSError, termios.error):
            pass

    def _publish(self, clean):
        with self.lock:
            self.output = (self.output + clean)[-RING:]
        with self._subs_lock:
            subs = list(self.subs)
        for s in subs:
            s.send_binary(clean)

    def _reader(self, master, parser):
        # Exit is detected via EOF on the master, never via poll(): the child's
        # final output (e.g. a `done` report) arrives before EOF, so a poll() in
        # the timeout branch would race and drop it.
        while True:
            try:
                ready, _, _ = select.select([master], [], [], 0.5)
                if not ready:
                    continue
                data = os.read(master, 65536)
                if not data:  # EOF: child exited, all output already consumed
                    self._on_exit(self.child.poll())
                    return
                self._process(parser, data)
            except OSError:
                # Linux gives EIO on the master after the child exits; without
                # this the session keeps exit=null and the panel says "no session".
                self._on_exit(self.child.poll())
                return

    def _answer_terminal_queries(self, data):
        """Answer the terminal queries a TUI asks its terminal."""
        if not data or self.master is None:
            return
        fg, bg, cursor, ansi, dark = ThemePalette.terminal_scheme(self.theme)
        buf = self._query_tail + data
        replies = []

        def color_reply(code, rgb):
            return f"\x1b]{code};{ThemePalette.term_rgb(rgb)}\x07".encode()

        def palette_reply(match):
            body = match.group(1)
            pairs = body.split(b";")
            for i in range(0, len(pairs) - 1, 2):
                try:
                    index = int(pairs[i])
                except ValueError:
                    continue
                if pairs[i + 1] != b"?" or not 0 <= index <= 255:
                    continue
                replies.append(
                    f"\x1b]4;{index};{ThemePalette.term_rgb(ThemePalette.term_palette(index, ansi))}\x07".encode())

        # OSC 4;index;?[;index;?…] (BEL- or ST-terminated).
        buf = re.sub(rb"\x1b\]4;((?:[0-9]+;\?;?)+)(?:\x07|\x1b\\)",
                     palette_reply, buf)

        def status_query_reply(match):
            replies.append(
                b"\x1b]7501;?:states=idle,working,done,blocked,error"
                b":kinds=permission,question,auth" + match.group(1))
            return b""

        buf = re.sub(rb"\x1b\]7501;\?(\x07|\x1b\\)",
                     status_query_reply, buf)
        for code, rgb in ((10, fg), (11, bg), (12, cursor)):
            for end in (b"\x07", b"\x1b\\"):
                seq = b"\x1b]" + str(code).encode() + b";?" + end
                count = buf.count(seq)
                replies.extend(color_reply(code, rgb) for _ in range(count))
                buf = buf.replace(seq, b"")
        # DECRQM 2031: 1 = set (dark), 2 = reset (light).
        count = buf.count(b"\x1b[?2031$p")
        replies.extend((b"\x1b[?2031;1$y" if dark else b"\x1b[?2031;2$y")
                       for _ in range(count))
        buf = buf.replace(b"\x1b[?2031$p", b"")
        count = buf.count(b"\x1b[c") + buf.count(b"\x1b[0c")
        replies.extend(b"\x1b[?1;2c" for _ in range(count))
        buf = buf.replace(b"\x1b[0c", b"").replace(b"\x1b[c", b"")
        at = buf.rfind(b"\x1b")
        self._query_tail = buf[at:] if at >= 0 and len(buf) - at < 256 else b""
        if not replies:
            return
        try:
            os.write(self.master, b"".join(replies))
        except OSError:
            pass

    def _track_modes(self, data):
        """Remember DEC private modes that change how scrolling works."""
        if not data:
            return
        buf = self._mode_tail + data
        for numbers, set_mode in re.findall(rb"\x1b\[\?([0-9;]+)([hl])", buf):
            mode = int(set_mode == b"h")
            for number in numbers.split(b";"):
                try:
                    code = int(number)
                except ValueError:
                    continue
                if code in (47, 1000, 1002, 1003, 1006, 1047, 1049, 2004):
                    if mode:
                        self.modes.add(code)
                    else:
                        self.modes.discard(code)
        self._mode_tail = buf[-32:]

    def mouse_enabled(self):
        return any(code in self.modes for code in (1000, 1002, 1003))

    def _process(self, parser, data):
        clean, reports = parser.feed(data)
        self._answer_terminal_queries(data)
        self._track_modes(data)
        with self.lock:
            changed = False
            for body in reports:
                before = self.store.worst()
                applied = self.store.apply(body)
                if applied:
                    changed = True
                    self._note_finished(before, self.store.worst())
        self._publish(clean)
        # Repeated identical reports must not re-notify or re-speak.
        if reports and changed:
            self._broadcast_status()
            with self.lock:
                worst = self.store.worst()
            if self.voice is not None:
                self.voice.observe(self.name, worst)

    def _note_finished(self, before, after):
        """Pi and similar agents finish with idle, not done; keep that event."""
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
        DaemonEnv.log(f"session {self.name}: finished (idle) — {self.finished['msg']!r}")

    def _on_exit(self, code):
        if code is None and self.child is not None:
            try:
                code = self.child.wait(timeout=1)
            except Exception:
                code = self.child.returncode
        with self.lock:
            self.store.drop_transient()
            master, self.master = self.master, None
            if master is not None:
                try:
                    os.close(master)
                except OSError:
                    pass
            self.exit = code
        self._broadcast_status()
        self._broadcast_exit(code)
        if self.voice is not None:
            self.voice.forget(self.name)
            self.voice.speech.drop_session(self.name)
        tail = DaemonEnv.log_tail(self.output)
        DaemonEnv.log(f"session {self.name}: exit code={code} pid="
                      f"{self.child.pid if self.child else '?'}\n{tail or '(no pty output)'}")

    def is_alive(self):
        return bool(self.child and self.child.poll() is None)

    def writable(self):
        return self.master is not None and self.is_alive()

    def send_key(self, key, repeat=1):
        self.write(KEYS[key] * repeat, enter=False)

    def worst(self):
        with self.lock:
            return self.store.worst()

    def status(self):
        with self.lock:
            return {
                "seq": self.store.seq,
                "session": self.name,
                "alive": self.is_alive(),
                "exit": self.exit,
                "records": self.store.snapshot(),
                "finished": self.finished,
                "cols": self.cols,
                "rows": self.rows,
                "theme": self.theme,
            }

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
        """Relay a preview scroll to every client rendering this session."""
        payload = json.dumps({"type": "scroll", "delta": delta,
                              "mouse": self.mouse_enabled()})
        with self._subs_lock:
            subs = list(self.subs)
        for s in subs:
            s.send_text(payload)

    # --- public ---
    def bracketed_paste(self):
        return 2004 in self.modes

    def write(self, text, enter=True, paste=None):
        data = text.encode()
        with self._write_lock:
            with self.lock:
                master = self.master
                if master is None:
                    raise BrokenPipeError("session gone")
                if paste is None:
                    paste = enter and 2004 in self.modes
            if paste and data:
                data = b"\x1b[200~" + data + b"\x1b[201~"
            if not enter:
                os.write(master, data)
                return
            if data:
                os.write(master, data)
            time.sleep(ENTER_DELAY)
            with self.lock:
                master = self.master
            if master is None:
                return
            os.write(master, b"\r")

    def resize(self, cols, rows):
        with self.lock:
            self.cols, self.rows = cols, rows
            self._resize(cols, rows)

    def _resize(self, cols, rows):
        import fcntl
        import termios
        master = self.master
        if master is None:
            return
        try:
            fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass
        child = self.child
        if child is not None and child.poll() is None:
            try:
                os.killpg(os.getpgid(child.pid), signal.SIGWINCH)
            except (OSError, ProcessLookupError):
                pass

    def refresh(self):
        """Make a full-screen TUI repaint after a client attaches."""
        with self.lock:
            child = self.child
            cols, rows = self.cols, self.rows
            if child is None or child.poll() is not None or self.master is None:
                return
            if rows > 2:
                self._resize(cols, rows - 1)
            elif cols > 2:
                self._resize(cols - 1, rows)
            else:
                self._resize(cols, rows)
                return

        def restore():
            with self.lock:
                self._resize(self.cols, self.rows)

        timer = threading.Timer(0.08, restore)
        timer.daemon = True
        timer.start()

    def kill(self):
        """Hang up the child's whole session and drop its records."""
        child = self.child
        if child is None or child.poll() is not None:
            return False
        DaemonEnv.log(f"session {self.name}: kill pid={child.pid}")
        try:
            os.killpg(os.getpgid(child.pid), signal.SIGHUP)
        except OSError:
            try:
                child.terminate()
            except OSError:
                pass
        with self.lock:
            self.store.clear()
        self._broadcast_status()
        return True

    def ack(self, rid=None, finished=False):
        """Dismiss records without touching the process."""
        with self.lock:
            if finished:
                changed = self.store.clear_finished()
                if self.finished is not None:
                    self.finished = None
                    changed = True
            elif rid is not None:
                rid = "" if rid == "(root)" else str(rid)
                changed = self.store.apply_record(rid, "clear")
            else:
                changed = False
        if changed:
            self._broadcast_status()
        return changed

    def tail(self):
        with self.lock:
            return self.output.decode("utf-8", "replace")

    def add_sub(self, ws, replay=False):
        with self.lock:
            history = self.output if replay else b""
            with self._subs_lock:
                self.subs.append(ws)
        if history:
            ws.send_binary(history)
        ws.send_text(json.dumps({"type": "status", **self.status()}))
        self.refresh()

    def remove_sub(self, ws):
        with self._subs_lock:
            if ws in self.subs:
                self.subs.remove(ws)

    def stop(self, sig=signal.SIGHUP):
        with self.lock:
            if self.child and self.child.poll() is None:
                DaemonEnv.log(f"session {self.name}: stop signal={sig} pid={self.child.pid}")
                try:
                    os.killpg(os.getpgid(self.child.pid), sig)
                except (OSError, ProcessLookupError):
                    pass
