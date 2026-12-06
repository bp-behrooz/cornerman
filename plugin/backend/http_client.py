"""Minimal stdlib HTTP+JSON client for the Cornerman daemon."""

import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

TIMEOUT = 2


class DaemonHttpClient:
    """Send JSON requests to the daemon and format HTTP/transport errors."""

    @staticmethod
    def http_json(url, token=None, payload=None, timeout=TIMEOUT):
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(url, data=data, method="POST" if data is not None else "GET")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        with urlopen(req, timeout=timeout) as r:
            return json.load(r)

    @staticmethod
    def error_message(e):
        if isinstance(e, HTTPError):
            try:
                body = json.load(e)
                if isinstance(body, dict) and body.get("error"):
                    return f"{e.code}: {body['error']}"
            except Exception:
                pass
            return f"HTTP {e.code}"
        return str(getattr(e, "reason", e))
