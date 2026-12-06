"""Daemon environment, logging, and token verification helpers."""

import hashlib
import hmac
import os
import time


class DaemonEnv:
    """Environment, logging, and auth helpers for the Cornerman daemon."""

    @staticmethod
    def cm_env(env, suffix, default=""):
        """Read CORNERMAN_<suffix>, falling back to legacy CORNEMAN_<suffix>."""
        env = env if env is not None else os.environ
        for prefix in ("CORNERMAN_", "CORNEMAN_"):
            val = env.get(prefix + suffix)
            if val is not None and val != "":
                return val
        return default

    @staticmethod
    def log(message):
        """One line on the daemon's stdout (the plugin appends it to daemon.log)."""
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)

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
