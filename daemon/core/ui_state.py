"""Renderer-agnostic UI state mailbox for the native overlay."""

import threading
import time

UI_MODES = ("hidden", "preview", "alert", "mixed")


class UiState:
    """Renderer-agnostic mailbox for the native overlay.

    The QAM decides *what* should be on screen (mode, rect, zoom); the daemon
    only stores it so a separate renderer process can poll /ui. Keeping the
    policy in the plugin means web and native overlays behave the same, and the
    renderer needs no socket back into Decky.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._state = {
            "seq": 0, "mode": "hidden", "session": "main",
            "preview": None, "bounds": None, "alerts": [],
            "render_w": 0, "render_h": 0, "screen_w": 0, "screen_h": 0,
            "qam_w": 0, "qam_candidates": 0, "qam_source": "", "build": "",
            "scale": 1.0, "opacity": 0.82,
            "qam": False, "dpr": 1.0, "updated": time.time(),
        }

    def snapshot(self):
        with self._lock:
            return dict(self._state)

    @staticmethod
    def _parse_bounds(b):
        out = {}
        for key in ("x", "y", "width", "height"):
            try:
                val = int(b.get(key, 0))
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"bounds.{key} must be an integer")
            out[key] = max(0, val)
        return out

    def update(self, patch):
        if not isinstance(patch, dict):
            raise ValueError("ui state must be an object")
        clean = {}
        if "mode" in patch:
            if patch["mode"] not in UI_MODES:
                raise ValueError("mode must be " + ", ".join(UI_MODES))
            clean["mode"] = patch["mode"]
        if "session" in patch:
            clean["session"] = str(patch["session"] or "").strip()[:64] or "main"
        if "preview" in patch:
            p = patch["preview"]
            clean["preview"] = (str(p).strip()[:64] or None) if p else None
        if "bounds" in patch:
            b = patch["bounds"]
            if b is None:
                clean["bounds"] = None
            elif isinstance(b, dict):
                clean["bounds"] = self._parse_bounds(b)
            else:
                raise ValueError("bounds must be an object or null")
        if "alerts" in patch:
            alerts = []
            if patch["alerts"] is not None and not isinstance(patch["alerts"], list):
                raise ValueError("alerts must be a list")
            for item in (patch["alerts"] or [])[:3]:
                if not isinstance(item, dict):
                    continue
                state = item.get("state")
                if state not in ("blocked", "error"):
                    continue
                bounds = None
                if isinstance(item.get("bounds"), dict):
                    bounds = self._parse_bounds(item["bounds"])
                alerts.append({
                    "session": str(item.get("session") or "").strip()[:64] or "main",
                    "label": str(item.get("label") or "").strip()[:80],
                    "state": state,
                    "message": str(item.get("message") or "").strip()[:240],
                    "bounds": bounds,
                })
            clean["alerts"] = alerts
        for key in ("render_w", "render_h", "screen_w", "screen_h"):
            if key in patch:
                try:
                    n = int(patch[key])
                except (TypeError, ValueError, OverflowError):
                    raise ValueError(f"{key} must be an integer")
                clean[key] = max(0, min(16384, n))
        for key in ("qam_w", "qam_candidates"):
            if key in patch:
                try:
                    n = int(patch[key])
                except (TypeError, ValueError, OverflowError):
                    raise ValueError(f"{key} must be an integer")
                clean[key] = max(0, min(8192, n))
        if "qam_source" in patch:
            clean["qam_source"] = str(patch["qam_source"] or "").strip()[:32]
        if "build" in patch:
            clean["build"] = str(patch["build"] or "").strip()[:40]
        if "scale" in patch:
            try:
                scale = float(patch["scale"])
            except (TypeError, ValueError):
                raise ValueError("scale must be a number")
            clean["scale"] = max(0.5, min(3.0, scale))
        if "opacity" in patch:
            try:
                opacity = float(patch["opacity"])
            except (TypeError, ValueError):
                raise ValueError("opacity must be a number")
            clean["opacity"] = max(0.3, min(1.0, opacity))
        if "qam" in patch:
            clean["qam"] = bool(patch["qam"])
        if "dpr" in patch:
            try:
                dpr = float(patch["dpr"])
            except (TypeError, ValueError):
                dpr = 1.0
            clean["dpr"] = max(0.5, min(4.0, dpr))
        with self._lock:
            self._state.update(clean)
            self._state["seq"] += 1
            self._state["updated"] = time.time()
            return dict(self._state)
