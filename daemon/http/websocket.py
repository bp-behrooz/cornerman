"""Minimal RFC 6455 server-side WebSocket for `/term`."""

import base64
import hashlib
import struct
import threading


class WebSocket:
    GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    MAX_FRAME = 1024 * 1024

    def __init__(self, conn):
        self.conn = conn
        self._wlock = threading.Lock()
        self.closed = False

    @classmethod
    def handshake(cls, conn, headers):
        key = headers.get("Sec-WebSocket-Key") or headers.get("sec-websocket-key")
        if not key:
            return False
        accept = base64.b64encode(hashlib.sha1((key + cls.GUID).encode()).digest()).decode()
        conn.sendall((
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode())
        return True

    def _frame(self, opcode, payload):
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([n])
        elif n < 65536:
            header += bytes([126]) + struct.pack(">H", n)
        else:
            header += bytes([127]) + struct.pack(">Q", n)
        return header + payload

    def send_binary(self, data):
        self._send(0x2, data)

    def send_text(self, text):
        self._send(0x1, text.encode())

    def _send(self, opcode, data):
        with self._wlock:
            if self.closed:
                return
            try:
                self.conn.sendall(self._frame(opcode, data))
            except OSError:
                self.closed = True

    def _read_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.conn.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    def recv(self):
        """Return ('text'|'binary', bytes) or None on close."""
        while True:
            try:
                hdr = self._read_exact(2)
                b0, b1 = hdr[0], hdr[1]
                fin = bool(b0 & 0x80)
                opcode = b0 & 0x0F
                masked = b1 & 0x80
                length = b1 & 0x7F
                if length == 126:
                    length = struct.unpack(">H", self._read_exact(2))[0]
                elif length == 127:
                    length = struct.unpack(">Q", self._read_exact(8))[0]
                if not fin or opcode == 0x0:
                    raise ValueError("fragmented frames not supported")
                if opcode >= 0x8 and length > 125:
                    raise ValueError("control frame too large")
                if length > self.MAX_FRAME:
                    raise ValueError("frame too large")
                mask = self._read_exact(4) if masked else b""
                payload = self._read_exact(length) if length else b""
            except (ConnectionError, OSError, ValueError, struct.error):
                self.closed = True
                return None
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:  # close
                self.closed = True
                return None
            if opcode == 0x9:  # ping -> pong
                self._send(0xA, payload)
                continue
            if opcode == 0xA:  # pong -> ignore
                continue
            if opcode not in (0x1, 0x2):
                self.closed = True
                return None
            return ("text" if opcode == 0x1 else "binary", payload)
