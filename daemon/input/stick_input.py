"""Physical controller right-stick / stick-click reader (evdev + hidraw)."""

import fcntl
import glob
import ipaddress
import os
import select
import struct
import threading
import time

from daemon.core.env import DaemonEnv
from daemon.core.session import KEYS

from .ioctl import (
    ABS_RX,
    ABS_RY,
    BTN_SOUTH,
    BTN_THUMBL,
    BTN_THUMBR,
    EV_ABS,
    EV_KEY,
    EVIOCGRAB,
    INPUT_EVENT,
    LinuxInputIoctl,
)


class StickInput(threading.Thread):
    """Right stick / stick clicks from the physical controller."""

    DEADZONE = 0.18
    LINES_PER_SECOND = 55.0
    TICK = 0.035
    MIN_POST = 0.055
    ARROW_ZONE = 0.55
    ARROW_FIRST = 0.26
    ARROW_REPEAT = 0.12
    STICK_TIMEOUT = 0.6
    DECK_VID = 0x28DE
    DECK_PIDS = (0x1204, 0x1205, 0x1206)
    IBEX_PIDS = (0x1302, 0x1303, 0x1304, 0x1305)
    IBEX_REPORTS = {0x42: 54, 0x45: 46}

    def __init__(self, sessions, voice):
        super().__init__(name="cornerman-input", daemon=True)
        self.sessions = sessions
        self.voice = voice
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._fds = {}           # fd -> (path, name, kind, (min, max) | None)
        self._devices = []
        self._primary = None
        self._source = "none"
        self._error = ""
        self._ry = 0.0
        self._ry_at = 0.0
        self._l3 = False
        self._acc = 0.0
        self._last_post = 0.0
        self._arrow = None
        self._next_arrow = 0.0
        self._events = 0
        self._scrolls = 0
        self._keys = 0
        self._last_scroll_log = 0.0
        self._seen = set()
        self._status_at = 0.0

    @staticmethod
    def is_loopback(host):
        if host in ("localhost",):
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    @staticmethod
    def _session_writable(session):
        fn = getattr(session, "writable", None)
        return bool(fn()) if callable(fn) else getattr(session, "master", None) is not None

    @staticmethod
    def _session_send_key(session, key, repeat=1):
        fn = getattr(session, "send_key", None)
        if callable(fn):
            fn(key, repeat)
        else:
            session.write(KEYS[key] * repeat, enter=False)

    def stop(self):
        self._stop.set()

    def _fail(self, e):
        msg = f"{type(e).__name__}: {e}"
        if msg != self._error:
            self._error = msg
            DaemonEnv.log(f"input: {msg}")

    def status(self):
        with self._lock:
            self._status_at = time.monotonic()
            return {
                "ok": True,
                "active": self._events > 0,
                "source": self._source if self._fds else "none",
                "device": self._primary or "",
                "devices": list(self._devices),
                "events": self._events,
                "y": round(self._ry, 3),
                "scrolls": self._scrolls,
                "keys": self._keys,
                "error": self._error,
            }

    def _drop_fd(self, fd):
        self._fds.pop(fd, None)
        try:
            os.close(fd)
        except OSError:
            pass

    def run(self):
        try:
            try:
                self._open()
            except Exception as e:  # never take the daemon down over input
                self._error = str(e)
                DaemonEnv.log(f"input: disabled: {e}")
                return
            if not self._fds:
                return
            last = time.monotonic()
            while not self._stop.is_set() and self._fds:
                try:
                    ready, _, _ = select.select(list(self._fds), [], [], self.TICK)
                except (OSError, ValueError) as e:
                    self._fail(e)
                    break
                now = time.monotonic()
                dt = min(now - last, 0.25)
                last = now
                for fd in ready:
                    entry = self._fds.get(fd)
                    if entry is None:
                        continue
                    try:
                        data = os.read(fd, 4096)
                    except BlockingIOError:
                        continue
                    except OSError:
                        self._drop_fd(fd)
                        continue
                    if not data:
                        self._drop_fd(fd)
                        continue
                    try:
                        if entry[2] == "deck":
                            self._hid_report(fd, data)
                        else:
                            for off in range(0, len(data) - INPUT_EVENT.size + 1,
                                             INPUT_EVENT.size):
                                _, _, typ, code, value = INPUT_EVENT.unpack_from(
                                    data, off)
                                self._event(fd, typ, code, value)
                    except Exception as e:
                        self._fail(e)
                try:
                    self._tick(dt)
                except Exception as e:
                    self._fail(e)
        finally:
            for fd in list(self._fds):
                try:
                    os.close(fd)
                except OSError:
                    pass
            self._fds.clear()

    def _open(self):
        paths = sorted(glob.glob("/dev/input/event*"),
                       key=lambda p: int(p.rsplit("event", 1)[1] or 0))
        for path in paths:
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as e:
                self._devices.append({"path": path, "error": str(e)})
                DaemonEnv.log(f"input: {path} open failed: {e}")
                continue
            try:
                name = LinuxInputIoctl.eviocgname(fd)
                absbits = LinuxInputIoctl.eviocgbits(fd, EV_ABS, 64)
                keybits = LinuxInputIoctl.eviocgbits(fd, EV_KEY, 512)
            except OSError:
                os.close(fd)
                continue
            has_ry = bool(absbits & (1 << ABS_RY))
            has_rx = bool(absbits & (1 << ABS_RX))
            pad = bool(keybits & ((1 << BTN_SOUTH) | (1 << BTN_THUMBR)))
            info = {
                "path": path, "name": name, "ry": has_ry, "rx": has_rx,
                "r3": bool(keybits & (1 << BTN_THUMBR)),
                "l3": bool(keybits & (1 << BTN_THUMBL)),
                "pad": pad,
            }
            DaemonEnv.log(f"input: {path} {name!r} pad={int(pad)} rx={int(has_rx)}"
                          + f" ry={int(has_ry)} l3={int(info['l3'])}"
                          + f" r3={int(info['r3'])}")
            if not (has_ry and pad):
                os.close(fd)
                info["skip"] = True
                self._devices.append(info)
                continue
            try:
                fcntl.ioctl(fd, EVIOCGRAB, 1)
                fcntl.ioctl(fd, EVIOCGRAB, 0)
                info["grab"] = "free"
            except OSError:
                info["grab"] = "other"
            try:
                bounds = LinuxInputIoctl.eviocgabs(fd, ABS_RY)
            except OSError:
                bounds = (-32768, 32767)
            self._fds[fd] = (path, name, "evdev", bounds)
            self._devices.append(info)
        self._open_hidraw()
        if not self._fds:
            DaemonEnv.log("input: no controller source; daemon scrolling disabled")
        else:
            DaemonEnv.log(f"input: watching {len(self._fds)} source(s)"
                          + f" as uid={os.geteuid()}")

    def _open_hidraw(self):
        for path in sorted(glob.glob("/dev/hidraw*")):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as e:
                DaemonEnv.log(f"input: {path} open failed: {e}")
                continue
            try:
                name = LinuxInputIoctl.hidraw_name(fd)
                _, vendor, product = LinuxInputIoctl.hidraw_info(fd)
            except OSError:
                os.close(fd)
                continue
            deck = ("steam deck" in name.lower()
                    or (vendor == self.DECK_VID
                        and product in self.DECK_PIDS))
            ibex = (vendor == self.DECK_VID
                    and product in self.IBEX_PIDS)
            DaemonEnv.log(f"input: {path} {name!r} vid={vendor:04x}"
                          + f" pid={product:04x} hid={int(deck or ibex)}")
            if not (deck or ibex):
                os.close(fd)
                continue
            self._fds[fd] = (path, name, "deck", None)
            self._devices.append({"path": path, "name": name, "kind": "deck",
                                  "vid": f"{vendor:04x}",
                                  "pid": f"{product:04x}"})

    def _hid_report(self, fd, rep):
        """Decode one hidraw report: Deck 0x09 frame or Ibex 0x42/0x45."""
        if not rep:
            return
        path, name = self._fds[fd][0], self._fds[fd][1]
        rid = rep[0]
        if rid in self.IBEX_REPORTS:
            need = self.IBEX_REPORTS[rid]
            if len(rep) < need:
                return
            raw = -struct.unpack_from("<h", rep, 16)[0]
            l3 = bool(rep[3] & (1 << 7))
            source = "ibex-hid"
        elif (rid == 0x01 and len(rep) >= 56 and rep[1] == 0x00
                and rep[2] == 0x09):
            raw = -struct.unpack_from("<h", rep, 54)[0]
            l3 = bool(rep[10] & (1 << 6))
            source = "deck-hid"
        else:
            return
        if path not in self._seen:
            self._seen.add(path)
            DaemonEnv.log(f"input: {path} first report {bytes(rep[:16]).hex()}")
        self._ry = max(-1.0, min(1.0, raw / 32768.0))
        self._ry_at = time.monotonic()
        self._l3 = l3
        with self._lock:
            self._events += 1
            self._source = source
            if self._primary != path:
                self._primary = path
                DaemonEnv.log(f"input: using {path} ({name!r}) {source}")

    def _event(self, fd, typ, code, value):
        if typ == EV_ABS and code == ABS_RY:
            lo, hi = self._fds[fd][3]
            if hi <= lo:
                return
            path, name = self._fds[fd][0], self._fds[fd][1]
            self._ry = max(-1.0, min(1.0, (value - lo) * 2.0 / (hi - lo) - 1.0))
            self._ry_at = time.monotonic()
            with self._lock:
                self._events += 1
                self._source = "evdev"
                if self._primary != path:
                    self._primary = path
                    DaemonEnv.log(f"input: using {path} ({name!r})")
            return
        if typ != EV_KEY:
            return
        with self._lock:
            self._events += 1
            if self._primary is None:
                self._primary = self._fds[fd][0]
        if code == BTN_THUMBL:
            self._l3 = value != 0

    def _active_session(self):
        if time.monotonic() - self._status_at > 6.0:
            return None
        name = self.voice.focused()
        if not name:
            return None
        session = self.sessions.get(name)
        if session is None or not self._session_writable(session):
            return None
        return session

    def _send_key(self, session, key):
        try:
            self._session_send_key(session, key, 1)
        except (BrokenPipeError, OSError, ConnectionError, TimeoutError) as e:
            DaemonEnv.log(f"input: {key} failed for {session.name}: {e}")
            return
        with self._lock:
            self._keys += 1
        DaemonEnv.log(f"key src=stick session={session.name} key={key}")

    def _tick(self, dt):
        now = time.monotonic()
        y = self._ry if now - self._ry_at < self.STICK_TIMEOUT else 0.0
        session = self._active_session()
        if session is None:
            self._acc = 0.0
            self._arrow = None
            return
        if self._l3:
            self._acc = 0.0
            if abs(y) < self.ARROW_ZONE:
                self._arrow = None
                return
            direction = "up" if y < 0 else "down"
            if direction != self._arrow:
                self._arrow = direction
                self._next_arrow = now + self.ARROW_FIRST
                self._send_key(session, direction)
                return
            if now < self._next_arrow:
                return
            self._next_arrow = now + self.ARROW_REPEAT
            self._send_key(session, direction)
            return
        self._arrow = None
        if abs(y) < self.DEADZONE:
            self._acc = 0.0
            return
        self._acc += -y * self.LINES_PER_SECOND * (abs(y) ** 0.35) * dt
        lines = int(self._acc)
        if not lines or now - self._last_post < self.MIN_POST:
            return
        self._acc -= lines
        self._last_post = now
        session.broadcast_scroll(lines)
        with self._lock:
            self._scrolls += 1
        if now - self._last_scroll_log > 0.8:
            self._last_scroll_log = now
            DaemonEnv.log(f"scroll src=stick session={session.name} delta={lines}")
