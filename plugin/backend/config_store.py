"""Persistent config normalization, migration, and atomic JSON storage."""

import hashlib
import json
import os
import re
import tempfile

DEFAULTS = {"host": "127.0.0.1", "port": 8734, "token": ""}
MAX_AGENTS = 20
MAX_REX_HOSTS = 10
DEFAULT_OVERLAY = {"render_w": 1280, "render_h": 720}
RENDER_PRESETS = (
    (800, 600),
    (1200, 900),
    (1600, 1200),
    (1280, 720),
    (1920, 1080),
)
DEFAULT_TTS_VOLUME = 80


class ConfigStore:
    """Normalize, load, and atomically save Cornerman plugin settings."""

    @staticmethod
    def session_slug(name, used):
        """Stable, readable session name for an agent; unique among agents."""
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32] or "agent"
        candidate = base
        n = 2
        while candidate in used:
            suffix = f"-{n}"
            candidate = base[: 32 - len(suffix)] + suffix
            n += 1
        return candidate

    @classmethod
    def normalize_agents(cls, value):
        """[{name, command, cwd, session}], unique by name, capped for the QAM."""
        agents = []
        used_sessions = set()
        if not isinstance(value, list):
            return agents
        for item in value:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()[:64]
            if not name or any(a["name"] == name for a in agents):
                continue
            command = str(item.get("command") or "").strip()
            # Older builds saved the diagnostic fixture as a real "Test agent".
            # Drop that synthetic entry on load; it is a transient session now.
            if name == "Test agent" and "fake_agent.py" in command:
                continue
            session = str(item.get("session") or "").strip()[:64]
            if not session or session in used_sessions:
                session = cls.session_slug(name, used_sessions)
            used_sessions.add(session)
            agents.append(
                {
                    "name": name,
                    "command": command or "bash",
                    "cwd": str(item.get("cwd") or "").strip(),
                    "session": session,
                }
            )
            if len(agents) >= MAX_AGENTS:
                break
        return agents

    @staticmethod
    def normalize_rex_hosts(value):
        """[{id, label, endpoint}], unique by id and label, capped at MAX_REX_HOSTS."""
        hosts = []
        seen_ids = set()
        seen_labels = set()
        if not isinstance(value, list):
            return hosts
        for item in value:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or "").strip()[:64]
            endpoint = str(item.get("endpoint") or "").strip()[:256]
            if not label or not endpoint or label.lower() in seen_labels:
                continue
            hid = str(item.get("id") or "").strip()[:32]
            if not hid:
                hid = hashlib.sha256(endpoint.encode("utf-8")).hexdigest()[:10]
            if hid in seen_ids:
                continue
            seen_ids.add(hid)
            seen_labels.add(label.lower())
            hosts.append({"id": hid, "label": label, "endpoint": endpoint})
            if len(hosts) >= MAX_REX_HOSTS:
                break
        return hosts

    @staticmethod
    def normalize_overlay(value):
        """Panel size and internal render resolution; aspect is derived."""
        value = value if isinstance(value, dict) else {}
        try:
            render_w = int(value.get("render_w", DEFAULT_OVERLAY["render_w"]))
            render_h = int(value.get("render_h", DEFAULT_OVERLAY["render_h"]))
        except (TypeError, ValueError):
            render_w, render_h = (
                DEFAULT_OVERLAY["render_w"],
                DEFAULT_OVERLAY["render_h"],
            )
        if (render_w, render_h) not in RENDER_PRESETS:
            render_w, render_h = (
                DEFAULT_OVERLAY["render_w"],
                DEFAULT_OVERLAY["render_h"],
            )
        return {"render_w": render_w, "render_h": render_h}

    @staticmethod
    def normalize_qam_widths(value):
        """Manual QAM-width calibration, keyed by CSS viewport+dpr."""
        widths = {}
        if not isinstance(value, dict):
            return widths
        for key, width in list(value.items())[:20]:
            key = str(key or "").strip()[:40]
            try:
                width = int(width)
            except (TypeError, ValueError):
                continue
            if key and 80 <= width <= 600:
                widths[key] = width
        return widths

    @classmethod
    def normalize_config(
        cls,
        host=None,
        port=None,
        token=None,
        source=None,
        agents=None,
        overlay=None,
        tts=None,
        tts_volume=None,
        native=None,
        native_opacity=None,
        qam_widths=None,
        theme=None,
        rex_hosts=None,
        debug=None,
    ):
        host = str(host or "").strip() or DEFAULTS["host"]
        try:
            port = int(port or DEFAULTS["port"])
        except (TypeError, ValueError):
            raise ValueError("port must be a number")
        if not 1 <= port <= 65535:
            raise ValueError("port must be 1-65535")
        token = str(token or "").strip()
        source = str(source or "").strip()
        agents = cls.normalize_agents(agents)
        rex_hosts = cls.normalize_rex_hosts(rex_hosts)
        overlay = cls.normalize_overlay(overlay)
        tts = None if tts is None else bool(tts)
        try:
            tts_volume = max(0, min(100, int(tts_volume)))
        except (TypeError, ValueError):
            tts_volume = DEFAULT_TTS_VOLUME
        native = True if native is None else bool(native)
        try:
            native_opacity = max(0.0, min(1.0, float(native_opacity)))
        except (TypeError, ValueError):
            native_opacity = 0.82
        theme = "light" if str(theme or "").strip().lower() == "light" else "dark"
        debug = bool(debug)
        return {
            "host": host,
            "port": port,
            "token": token,
            "source": source,
            "agents": agents,
            "rex_hosts": rex_hosts,
            "overlay": overlay,
            "tts": tts,
            "tts_volume": tts_volume,
            "native": native,
            "native_opacity": native_opacity,
            "qam_widths": cls.normalize_qam_widths(qam_widths),
            "theme": theme,
            "debug": debug,
            "url": f"http://{host}:{port}",
        }

    @classmethod
    def load_config(cls, path):
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
        except (FileNotFoundError, ValueError, UnicodeDecodeError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        # Older configs called the list "projects"; the active project/session
        # fields are intentionally dropped.
        agents = raw.get("agents")
        if agents is None:
            agents = raw.get("projects")
        port = raw.get("port")
        try:
            port_val = int(port or DEFAULTS["port"])
            if not 1 <= port_val <= 65535:
                port = DEFAULTS["port"]
        except (TypeError, ValueError):
            port = DEFAULTS["port"]
        return cls.normalize_config(
            raw.get("host"),
            port,
            raw.get("token"),
            raw.get("source"),
            agents,
            raw.get("overlay"),
            raw.get("tts"),
            raw.get("tts_volume"),
            raw.get("native"),
            raw.get("native_opacity"),
            raw.get("qam_widths"),
            raw.get("theme"),
            raw.get("rex_hosts"),
            raw.get("debug"),
        )

    @classmethod
    def save_config(cls, path, **changes):
        """Persist a partial config; unspecified fields keep their saved value."""
        cfg = cls.load_config(path)
        allowed = {
            "host",
            "port",
            "token",
            "source",
            "agents",
            "rex_hosts",
            "overlay",
            "tts",
            "tts_volume",
            "native",
            "native_opacity",
            "qam_widths",
            "theme",
            "debug",
        }
        merged = {k: changes.get(k, cfg[k]) for k in allowed}
        cfg = cls.normalize_config(**merged)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=parent or ".", prefix=".config-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({k: cfg[k] for k in allowed}, f, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return cfg
