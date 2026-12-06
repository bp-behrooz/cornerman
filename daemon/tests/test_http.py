"""HTTP plumbing unit tests: the pre-read request shim must honor read(n)."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from daemon.http.handler import Handler  # noqa: E402
from daemon.http.request_reader import RequestReader as _RequestReader  # noqa: E402
from daemon.http.websocket import WebSocket  # noqa: E402


class Stream:
    def __init__(self, data):
        self.data = data

    def recv(self, n):
        out, self.data = self.data[:n], self.data[n:]
        return out


class RequestReader(unittest.TestCase):
    def test_read_returns_what_the_caller_asked_for(self):
        # /stt bodies are bigger than the 64 KB prefetch; a short read truncates audio.
        body = bytes(range(256)) * 1000  # 256 KB
        prefetched, socket_left = body[:65535], body[65535:]
        reader = _RequestReader(Stream(socket_left), prefetched)
        got = reader.read(len(body))
        self.assertEqual(len(got), len(body))
        self.assertEqual(got, body)

    def test_read_from_socket_only(self):
        body = b"x" * 10000
        reader = _RequestReader(Stream(body), b"")
        self.assertEqual(reader.read(4000), body[:4000])
        self.assertEqual(reader.read(6000), body[4000:])

    def test_read_all_and_eof(self):
        reader = _RequestReader(Stream(b"tail"), b"head")
        self.assertEqual(reader.read(), b"headtail")
        self.assertEqual(reader.read(10), b"")

    def test_readline_still_works_across_the_boundary(self):
        reader = _RequestReader(Stream(b" second\r\n"), b"first\r\n")
        self.assertEqual(reader.readline(), b"first\r\n")
        self.assertEqual(reader.readline(), b" second\r\n")

    def test_readline_honors_limit(self):
        reader = _RequestReader(Stream(b"rest\r\n"), b"0123456789\r\n")
        self.assertEqual(reader.readline(0), b"")
        self.assertEqual(reader.readline(4), b"0123")
        self.assertEqual(reader.readline(100), b"456789\r\n")
        self.assertEqual(reader.readline(2), b"re")
        self.assertEqual(reader.readline(), b"st\r\n")


class WebSocketTests(unittest.TestCase):
    @staticmethod
    def _masked_frame(opcode, payload, fin=True):
        b0 = (0x80 if fin else 0x00) | opcode
        mask = b"\x01\x02\x03\x04"
        n = len(payload)
        if n < 126:
            hdr = bytes([b0, 0x80 | n])
        elif n < 65536:
            hdr = bytes([b0, 0x80 | 126]) + struct.pack(">H", n)
        else:
            hdr = bytes([b0, 0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return hdr + mask + masked

    def test_many_pings_do_not_recurse_and_pong_is_skipped(self):
        class FakeSock:
            def __init__(self, data):
                self.data = data
                self.sent = bytearray()

            def recv(self, n):
                out, self.data = self.data[:n], self.data[n:]
                return out

            def sendall(self, data):
                self.sent.extend(data)

        pings = self._masked_frame(0x9, b"hi") * 1200
        pong = self._masked_frame(0xA, b"")
        text = self._masked_frame(0x1, b"hello")
        sock = FakeSock(pings + pong + text)
        ws = WebSocket(sock)
        self.assertEqual(ws.recv(), ("text", b"hello"))
        self.assertGreaterEqual(len(sock.sent), 1200 * 4)

    def test_oversized_and_fragmented_frames_close_cleanly(self):
        oversized = bytes([0x82, 0x80 | 127]) + struct.pack(">Q", WebSocket.MAX_FRAME + 1)
        self.assertIsNone(WebSocket(Stream(oversized)).recv())
        frag = self._masked_frame(0x1, b"part", fin=False)
        self.assertIsNone(WebSocket(Stream(frag)).recv())


class SshTrustValidationTests(unittest.TestCase):
    def test_rejects_outside_ssh_dir_authorized_keys_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ssh_dir = home / ".ssh"
            ssh_dir.mkdir()
            outside = home / "known_hosts"
            outside.write_text("")
            link = ssh_dir / "known_hosts_link"
            os.symlink(outside, link)
            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                with self.assertRaises(ValueError):
                    Handler._validate_known_hosts_file(str(outside))
                with self.assertRaises(ValueError):
                    Handler._validate_known_hosts_file("~/.ssh/authorized_keys")
                with self.assertRaises(ValueError):
                    Handler._validate_known_hosts_file(str(link))
                good = Handler._validate_known_hosts_file("~/.ssh/known_hosts_custom")
                self.assertEqual(good, os.path.realpath(ssh_dir / "known_hosts_custom"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
