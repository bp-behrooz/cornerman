"""Daemon environment, logging, and token verification helpers."""

import hashlib
import hmac
import os
import threading
import time


class DaemonEnv:
    """Environment, logging, and auth helpers for the Cornerman daemon."""

    DEFAULT_LOG_MAX_BYTES = 1_000_000
    MIN_LOG_MAX_BYTES = 4096
    _log_lock = threading.Lock()

    @staticmethod
    def cm_env(env, suffix, default=""):
        """Read CORNERMAN_<suffix>, falling back to legacy CORNEMAN_<suffix>."""
        env = env if env is not None else os.environ
        for prefix in ("CORNERMAN_", "CORNEMAN_"):
            val = env.get(prefix + suffix)
            if val is not None and val != "":
                return val
        return default

    @classmethod
    def log_max_bytes(cls):
        raw = cls.cm_env(None, "LOG_MAX_BYTES", "")
        try:
            value = int(raw) if raw else cls.DEFAULT_LOG_MAX_BYTES
        except ValueError:
            value = cls.DEFAULT_LOG_MAX_BYTES
        return max(cls.MIN_LOG_MAX_BYTES, value)

    @classmethod
    def log(cls, message):
        """Write one timestamped log line, rotating CORNERMAN_LOG_FILE if set."""
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n"
        log_path = cls.cm_env(None, "LOG_FILE")
        if log_path:
            with cls._log_lock:
                try:
                    if os.path.exists(log_path) and os.path.getsize(log_path) >= cls.log_max_bytes():
                        os.replace(log_path, log_path + ".1")
                    with open(log_path, "a", encoding="utf-8") as f:
                        f.write(line)
                    return
                except OSError:
                    pass
        print(line, end="", flush=True)

    @staticmethod
    def log_tail(data, limit=4096):
        text = data[-limit:].decode("utf-8", "replace")
        out = []
        for ch in text:
            code = ord(ch)
            if ch in "\n\t" or 0x20 <= code <= 0x7E or code >= 0xA0:
                out.append(ch)
            else:
                out.append(f"\\x{code:02x}")
        return "".join(out)

    @staticmethod
    def check_token(provided, token):
        if not token:
            return True
        return provided is not None and hmac.compare_digest(
            hashlib.sha256(provided.encode()).digest(),
            hashlib.sha256(token.encode()).digest(),
        )
