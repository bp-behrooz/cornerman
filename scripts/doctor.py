#!/usr/bin/env python3
"""Probe a SteamOS / Bazzite / CachyOS machine for Cornerman's dependencies.

    python3 scripts/doctor.py          # human-readable
    python3 scripts/doctor.py --json   # paste into docs/hardware-log.md

Read-only: it starts no daemon and changes no settings.
"""
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
COMMANDS = ["python3", "node", "pactl", "wpctl", "pw-record", "parec",
            "gst-launch-1.0", "ffmpeg", "spd-say", "espeak", "espeak-ng", "piper"]


def os_release():
    data = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep:
                data[key] = value.strip().strip('"')
    except OSError:
        pass
    return {"name": data.get("PRETTY_NAME") or data.get("NAME"),
            "id": data.get("ID"), "version": data.get("VERSION_ID")}


def runtime():
    xdg = os.environ.get("XDG_RUNTIME_DIR") or ""
    return {
        "XDG_RUNTIME_DIR": xdg,
        "pipewire_socket": bool(xdg and os.path.exists(os.path.join(xdg, "pipewire-0"))),
        "pulse_socket": bool(xdg and os.path.exists(os.path.join(xdg, "pulse", "native"))),
        "session_type": os.environ.get("XDG_SESSION_TYPE"),
        "desktop": os.environ.get("DESKTOP_SESSION") or os.environ.get("XDG_CURRENT_DESKTOP"),
        "wayland_display": os.environ.get("WAYLAND_DISPLAY"),
        "display": os.environ.get("DISPLAY"),
    }


def daemon_health():
    url = os.environ.get("CORNERMAN_URL") or os.environ.get("CORNEMAN_URL") or "http://127.0.0.1:8734"
    token = os.environ.get("CORNERMAN_TOKEN") or os.environ.get("CORNEMAN_TOKEN")
    try:
        req = Request(f"{url.rstrip('/')}/health")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        with urlopen(req, timeout=0.7) as r:
            return {"url": url, "health": json.load(r)}
    except Exception as e:
        return {"url": url, "error": str(getattr(e, "reason", e))}


def env_keys():
    home = Path(os.environ.get("HOME") or "~").expanduser()
    path = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "cornerman" / "env"
    keys, exists = [], path.exists()
    if exists:
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    keys.append(line.partition("=")[0].strip())
        except OSError:
            pass
    return {"path": str(path), "exists": exists, "keys": sorted(set(keys))}


def report():
    home = Path(os.environ.get("HOME") or "~").expanduser()
    plugin = home / "homebrew" / "plugins" / "cornerman"
    return {
        "python": {"version": platform.python_version(), "executable": sys.executable},
        "os": os_release(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "runtime": runtime(),
        "commands": {name: shutil.which(name) for name in COMMANDS},
        "daemon": daemon_health(),
        "faster_whisper": importlib.util.find_spec("faster_whisper") is not None,
        "decky_loader": (home / "homebrew" / "services" / "PluginLoader").exists(),
        "plugin_dir": {"path": str(plugin), "exists": plugin.exists()},
        "env_file": env_keys(),
        "repo": {"path": str(ROOT), "daemon": (ROOT / "daemon" / "cornerman.py").exists()},
    }


def main(argv):
    data = report()
    if "--json" in argv[1:]:
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0
    print(f"os:      {data['os']['name']} ({data['os']['id']} {data['os']['version']})")
    print(f"kernel:  {data['kernel']} {data['arch']}")
    print(f"python:  {data['python']['version']}  {data['python']['executable']}")
    rt = data["runtime"]
    print(f"session: {rt['session_type']} {rt['desktop'] or ''}".rstrip())
    print(f"runtime: {rt['XDG_RUNTIME_DIR'] or '(unset)'} "
          f"pipewire={rt['pipewire_socket']} pulse={rt['pulse_socket']}")
    print("tools:   " + ", ".join(
        f"{n}={'yes' if p else 'no'}" for n, p in data["commands"].items()))
    daemon = data["daemon"]
    print("daemon:  " + (f"{daemon['url']} {daemon['health']}" if "health" in daemon
                        else f"{daemon['url']} unreachable ({daemon['error']})"))
    print(f"stt:     faster_whisper={'yes' if data['faster_whisper'] else 'no'}")
    print(f"decky:   loader={data['decky_loader']} plugin={data['plugin_dir']['exists']}")
    env = data["env_file"]
    print(f"env:     {env['path']} exists={env['exists']} keys={','.join(env['keys']) or '-'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
