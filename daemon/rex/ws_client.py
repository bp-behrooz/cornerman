"""Minimal RFC 6455 WebSocket client (stdlib only; TCP, TLS, Unix socket)."""

import base64
import hashlib
import os
import select
import socket
import ssl
import struct
import threading
import time

from .endpoint import WS_GUID

MAX_FRAME_SIZE = 16 * 1024 * 1024


class WsClient:
    """Thread-safe blocking WebSocket client for ws://, wss://, and unix://."""

    def __init__(self, sock):
        self.sock = sock
        self._buf = b""
        self._wlock = threading.Lock()
        self._rlock = threading.Lock()
        self.closed = False

    @classmethod
    def connect(cls, ep, path, subprotocol=None, timeout=10.0):
        scheme = ep["scheme"]
        raw = None
        sock = None
        try:
            if scheme == "unix":
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(timeout)
                sock.connect(ep["path"])
                host_hdr = "localhost"
                full_path = path
            elif scheme in ("http", "https"):
                raw = socket.create_connection((ep["host"], ep["port"]), timeout=timeout)
                if ep.get("tls"):
                    ctx = ssl.create_default_context()
                    sock = ctx.wrap_socket(raw, server_hostname=ep["host"])
                    raw = None
                else:
                    sock = raw
                    raw = None
                default_port = 443 if ep.get("tls") else 80
                host_hdr = ep["host"] if ep["port"] == default_port else f"{ep['host']}:{ep['port']}"
                full_path = f"{ep.get('base_path', '')}{path}"
            else:
                raise ValueError(f"WsClient cannot connect directly to {scheme!r}")

            key = base64.b64encode(os.urandom(16)).decode("ascii")
            lines = [
                f"GET {full_path} HTTP/1.1",
                f"Host: {host_hdr}",
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {key}",
                "Sec-WebSocket-Version: 13",
            ]
            if subprotocol:
                lines.append(f"Sec-WebSocket-Protocol: {subprotocol}")
            lines.extend(["", ""])
            sock.sendall("\r\n".join(lines).encode("ascii"))

            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("WebSocket handshake EOF")
                buf += chunk
                if len(buf) > 32768:
                    raise ConnectionError("WebSocket handshake headers too large")

            head, rest = buf.split(b"\r\n\r\n", 1)
            head_lines = head.decode("latin1").split("\r\n")
            status_line = head_lines[0] if head_lines else ""
            parts = status_line.split(" ", 2)
            if len(parts) < 2 or parts[1] != "101":
                raise ConnectionError(f"WebSocket upgrade rejected: {status_line}")

            expected_accept = base64.b64encode(
                hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            hdrs = {}
            for line in head_lines[1:]:
                if ":" in line:
                    k, _, v = line.partition(":")
                    hdrs[k.strip().lower()] = v.strip()
            if hdrs.get("sec-websocket-accept") != expected_accept:
                raise ConnectionError("WebSocket Sec-WebSocket-Accept mismatch")

            sock.settimeout(None)
            client = cls(sock)
            client._buf = rest
            return client
        except Exception:
            for s in (sock, raw):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
            raise

    def _frame(self, opcode, payload):
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack(">H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack(">Q", n))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return bytes(header) + masked

    def send_text(self, text):
        self._send(0x1, text.encode("utf-8"))

    def send_binary(self, data):
        self._send(0x2, data)

    def send_ping(self, data=b""):
        self._send(0x9, data)

    def _send(self, opcode, data):
        frame = self._frame(opcode, data)
        with self._wlock:
            if self.closed:
                raise ConnectionError("WebSocket closed")
            self.sock.sendall(frame)

    def close(self, code=1000, reason=""):
        with self._wlock:
            if self.closed:
                return
            self.closed = True
            try:
                body = struct.pack(">H", code) + reason.encode("utf-8")[:123]
                self.sock.sendall(self._frame(0x8, body))
            except OSError:
                pass
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass

    def _read_exact(self, n, timeout=None):
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        while len(self._buf) < n:
            if deadline is not None:
                pending = getattr(self.sock, "pending", None)
                if not (callable(pending) and pending() > 0):
                    rem = max(0.0, deadline - time.monotonic())
                    r, _, _ = select.select([self.sock], [], [], rem)
                    if not r:
                        raise TimeoutError("ws read timeout")
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("WebSocket EOF")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def recv(self, timeout=None):
        """Read one complete message -> ('text', str) | ('binary', bytes) | None."""
        with self._rlock:
            frag_opcode = None
            chunks = []
            total_size = 0
            while True:
                if self.closed:
                    return None
                try:
                    # Only apply timeout while waiting for the first byte of a frame.
                    first = self._read_exact(2, timeout=timeout if not chunks else None)
                except TimeoutError:
                    raise
                except (ConnectionError, OSError):
                    return None

                b0, b1 = first[0], first[1]
                fin = bool(b0 & 0x80)
                opcode = b0 & 0x0F
                masked = bool(b1 & 0x80)
                length = b1 & 0x7F
                if opcode not in (0x0, 0x1, 0x2, 0x8, 0x9, 0xA):
                    self.close(1002, "bad opcode")
                    return None
                try:
                    if length == 126:
                        length = struct.unpack(">H", self._read_exact(2))[0]
                    elif length == 127:
                        length = struct.unpack(">Q", self._read_exact(8))[0]
                    if opcode >= 0x8:
                        if not fin or length > 125:
                            self.close(1002, "invalid control frame")
                            return None
                    else:
                        if length > MAX_FRAME_SIZE or total_size + length > MAX_FRAME_SIZE:
                            self.close(1009, "frame too large")
                            return None
                    mask = self._read_exact(4) if masked else b""
                    payload = self._read_exact(length) if length else b""
                except (ConnectionError, OSError):
                    return None

                if masked and payload:
                    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

                if opcode == 0x8:  # close
                    self.close()
                    return None
                if opcode == 0x9:  # ping
                    try:
                        self._send(0xA, payload)
                    except OSError:
                        return None
                    continue
                if opcode == 0xA:  # pong
                    continue

                if opcode == 0x0:
                    if frag_opcode is None:
                        self.close(1002, "unexpected continuation")
                        return None
                    chunks.append(payload)
                    total_size += len(payload)
                else:
                    if frag_opcode is not None:
                        self.close(1002, "unexpected data frame")
                        return None
                    if not fin:
                        frag_opcode = opcode
                        chunks = [payload]
                        total_size = len(payload)
                        continue
                    if opcode == 0x1:
                        return ("text", payload.decode("utf-8", "replace"))
                    return ("binary", payload)

                if fin:
                    joined = b"".join(chunks)
                    if frag_opcode == 0x1:
                        return ("text", joined.decode("utf-8", "replace"))
                    return ("binary", joined)
