"""Rex endpoint parsing and shared helper utilities."""

import hashlib
import ipaddress
import re
import socket
import time
from urllib.parse import urlparse

RING = 65536
ENTER_DELAY = 0.02
REX_API_REVISION = 31
REX_DEFAULT_PORT = 7297
REX_PREVIEW_COLS = 120
REX_PREVIEW_ROWS = 30
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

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

_LOCAL_HOST_RE = re.compile(r"^(?:localhost|.+\.local)$", re.I)


class Endpoint:
    """Endpoint parser, ID/slug helpers, and small Rex stream utilities."""

    @staticmethod
    def default_log(message):
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)

    @staticmethod
    def short_id(value, length=12):
        """Compact URL-safe suffix from a Rex UUID/block ID."""
        cleaned = re.sub(r"[^a-zA-Z0-9]", "", str(value or "").split(":")[-1])
        return (cleaned[-length:] if len(cleaned) > length else cleaned).lower() or "block"

    @staticmethod
    def slugify(value, maxlen=16):
        slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
        return slug[:maxlen].strip("-") or "rex"

    @staticmethod
    def host_id_for(label="", endpoint=""):
        """Stable short host identifier (<= 12 hex chars) derived from endpoint or label."""
        seed = (endpoint or label or "rex").strip().encode("utf-8")
        return hashlib.sha256(seed).hexdigest()[:10]

    @staticmethod
    def is_local_host(host):
        if not host:
            return False
        h = host.strip("[]")
        if _LOCAL_HOST_RE.match(h):
            return True
        try:
            ipaddress.ip_address(h)
            return True
        except ValueError:
            return False

    @staticmethod
    def free_port():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    @staticmethod
    def validate_ssh_token(value, kind="host"):
        """Reject empty, leading-dash, whitespace, or control-char SSH targets/users/hosts."""
        s = str(value or "")
        if not s or s.startswith("-") or any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in s):
            raise ValueError(f"invalid ssh {kind}: {s!r}")
        return s

    @staticmethod
    def partial_suffix(buf, marker):
        limit = min(len(marker) - 1, len(buf))
        for k in range(limit, 0, -1):
            if buf.endswith(marker[:k]):
                return k
        return 0

    @classmethod
    def parse_endpoint(cls, raw):
        """Parse a Rex endpoint string into a structured dict.

        Supports:
        - ssh://[user@]host[:port][/socket]
        - unix:///path/to/socket or /path/to/socket
        - http://host[:port][/path] / ws://...
        - https://host[:port][/path] / wss://...
        - Bare IP / localhost / *.local -> http://<host>:7297
        - Bare hostname (e.g. box.tailnet.ts.net) -> https://<host>:443
        """
        text = str(raw or "").strip()
        if not text:
            raise ValueError("endpoint required")
        if any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in text):
            raise ValueError(f"invalid endpoint: {text!r}")

        if text.startswith("/"):
            return {"scheme": "unix", "path": text, "raw": text}

        if "://" not in text:
            host_part = text.split("/", 1)[0]
            if host_part.startswith("["):
                end = host_part.find("]")
                if end < 0:
                    raise ValueError(f"invalid IPv6 host: {text!r}")
                host = host_part[:end + 1]
                rest = host_part[end + 1:]
                port = int(rest[1:]) if rest.startswith(":") and rest[1:] else None
            elif host_part.count(":") > 1:
                try:
                    ipaddress.ip_address(host_part)
                except ValueError as e:
                    raise ValueError(f"invalid IPv6 host: {text!r}") from e
                host, port = host_part, None
            elif ":" in host_part:
                host, port_s = host_part.rsplit(":", 1)
                port = int(port_s)
            else:
                host, port = host_part, None
            if cls.is_local_host(host):
                return {
                    "scheme": "http", "tls": False, "host": host.strip("[]"),
                    "port": port or REX_DEFAULT_PORT, "base_path": "", "raw": text,
                }
            return {
                "scheme": "https", "tls": True, "host": host.strip("[]"),
                "port": port or 443, "base_path": "", "raw": text,
            }

        parsed = urlparse(text)
        scheme = parsed.scheme.lower()
        if scheme == "unix":
            path = parsed.path or ""
            if parsed.netloc:
                path = f"/{parsed.netloc}{path}"
            if not path:
                raise ValueError(f"unix endpoint needs a socket path: {text!r}")
            return {"scheme": "unix", "path": path, "raw": text}

        if scheme == "ssh":
            host = parsed.hostname
            if not host:
                raise ValueError(f"ssh endpoint needs a host: {text!r}")
            cls.validate_ssh_token(host, "host")
            if parsed.username is not None:
                cls.validate_ssh_token(parsed.username, "user")
            target = f"{parsed.username}@{host}" if parsed.username else host
            cls.validate_ssh_token(target, "target")
            sock_path = parsed.path if parsed.path and parsed.path != "/" else None
            return {
                "scheme": "ssh", "target": target, "host": host,
                "user": parsed.username, "port": parsed.port,
                "socket": sock_path, "raw": text,
            }

        if scheme in ("http", "ws", "https", "wss"):
            tls = scheme in ("https", "wss")
            host = parsed.hostname
            if not host:
                raise ValueError(f"endpoint needs a host: {text!r}")
            port = parsed.port or (443 if tls else 80)
            base_path = parsed.path.rstrip("/")
            if base_path.endswith("/api"):
                base_path = base_path[:-4]
            return {
                "scheme": "https" if tls else "http",
                "tls": tls, "host": host, "port": port,
                "base_path": base_path, "raw": text,
            }

        raise ValueError(f"unsupported endpoint scheme: {scheme!r}")
