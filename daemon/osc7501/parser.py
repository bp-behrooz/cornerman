"""OSC 7501 incremental parser and body decoder."""

import base64
import re

MAX_SEQ = 4096
PREFIX = b"\x1b]7501;"

STATES = ("idle", "working", "done", "blocked", "error", "clear")
KINDS = ("permission", "question", "auth")
APP_RE = re.compile(r"[A-Za-z0-9_.+-]{1,32}")
ID_RE = re.compile(r"[A-Za-z0-9_.+-]{1,32}(/[A-Za-z0-9_.+-]{1,32}){0,7}")
KEY_RE = re.compile(r"[a-z]+")
PROGRESS_RE = re.compile(r"\d{1,3}")
KNOWN = {"state", "id", "kind", "progress", "app", "title", "msg"}


class Parser:
    """Incremental OSC 7501 extractor: feed(bytes) -> (clean_bytes, [body_bytes])."""

    def __init__(self):
        self.buf = b""
        self.collecting = False
        self.oversize = False

    @staticmethod
    def _terminator(buf):
        """Return (index, length) of the first BEL or ESC\\ terminator, or None."""
        for i, c in enumerate(buf):
            if c == 0x07:
                return (i, 1)
            if c == 0x1B and i + 1 < len(buf) and buf[i + 1] == 0x5C:
                return (i, 2)
            if c == 0x1B and i + 1 == len(buf):
                return None  # ESC may be the first half of ESC\
        return None

    @staticmethod
    def parse_body(body: bytes):
        """Decode one report body. Returns a dict with at least 'state', or None."""
        try:
            text = body.decode("ascii")
        except UnicodeDecodeError:
            return None
        rec = {}
        for pair in text.split(":"):
            if "=" not in pair:
                continue
            key, _, val = pair.partition("=")
            key, val = key.strip(), val.strip()
            if not key or not KEY_RE.fullmatch(key) or key not in KNOWN:
                continue
            if key in ("msg", "title"):
                limit = 2732 if key == "msg" else 256
                if len(val) > limit:
                    return None
                try:
                    dec = base64.b64decode(val + "=" * (-len(val) % 4), validate=True).decode("utf-8")
                except Exception:
                    return None
                if any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in dec):
                    return None
                if key == "msg" and len(dec) > 2048:
                    return None
                if key == "title" and len(dec) > 192:
                    return None
                val = dec
            if key == "state":
                if val not in STATES:
                    return None
            elif key == "kind":
                if val not in KINDS:
                    continue
            elif key == "progress":
                if not PROGRESS_RE.fullmatch(val) or not 0 <= int(val) <= 100:
                    continue
                val = int(val)
            elif key == "id":
                if not ID_RE.fullmatch(val):
                    continue
            elif key == "app":
                if not APP_RE.fullmatch(val):
                    continue
            rec[key] = val
        return rec if "state" in rec else None

    def feed(self, data: bytes):
        self.buf += data
        out = bytearray()
        reports = []
        while True:
            if not self.collecting:
                k = self.buf.find(PREFIX)
                if k >= 0:
                    out += self.buf[:k]
                    self.buf = self.buf[k + len(PREFIX):]
                    self.collecting = True
                    self.oversize = False
                    continue
                keep = 0
                for L in range(min(len(PREFIX) - 1, len(self.buf)), 0, -1):
                    if self.buf.endswith(PREFIX[:L]):
                        keep = L
                        break
                cut = len(self.buf) - keep
                out += self.buf[:cut]
                self.buf = self.buf[cut:]
                break
            t = self._terminator(self.buf)
            k = self.buf.find(PREFIX)
            if k >= 0 and (t is None or k < t[0]):
                self.buf = self.buf[k + len(PREFIX):]
                self.oversize = False
                continue
            if t is None:
                if self.oversize or len(self.buf) > MAX_SEQ:
                    self.oversize = True
                    # keep a tail so a terminator or new PREFIX arriving later is still found
                    self.buf = self.buf[-max(2, len(PREFIX) - 1):]
                break
            idx, tlen = t
            body = self.buf[:idx]
            self.buf = self.buf[idx + tlen:]
            if not self.oversize and len(PREFIX) + len(body) + tlen <= MAX_SEQ:
                reports.append(body)
            self.collecting = False
            self.oversize = False
        return bytes(out), reports
