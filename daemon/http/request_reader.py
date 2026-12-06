"""RequestReader: replays pre-read bytes into BaseHTTPRequestHandler's rfile."""


class RequestReader:
    """Replays the pre-read bytes into BaseHTTPRequestHandler's rfile."""

    def __init__(self, conn, prefetched):
        self._conn = conn
        self._buf = prefetched

    def read(self, n=-1):
        # read(n) must return n bytes (or everything left at EOF): callers rely on
        # it for request bodies, and a single chunk silently truncates /stt audio.
        if n == 0:
            return b""
        if n < 0:
            chunks, self._buf = [self._buf], b""
            while True:
                chunk = self._conn.recv(65536)
                if not chunk:
                    return b"".join(chunks)
                chunks.append(chunk)
        out, self._buf = self._buf[:n], self._buf[n:]
        if len(out) >= n:
            return out
        chunks = [out] if out else []
        got = len(out)
        while got < n:
            chunk = self._conn.recv(n - got)
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
        return b"".join(chunks)

    def readline(self, limit=-1):
        if limit == 0:
            return b""
        while b"\n" not in self._buf:
            if limit > 0 and len(self._buf) >= limit:
                break
            chunk = self._conn.recv(4096)
            if not chunk:
                break
            self._buf += chunk
        idx = self._buf.find(b"\n")
        if idx < 0:
            if limit > 0:
                out, self._buf = self._buf[:limit], self._buf[limit:]
            else:
                out, self._buf = self._buf, b""
            return out
        end = idx + 1
        if limit > 0:
            end = min(end, limit)
        out, self._buf = self._buf[:end], self._buf[end:]
        return out

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    def close(self):
        pass
