"""Filesystem, environment, and executable path helpers for the plugin."""

import os
import pwd
import shutil
import sys
from pathlib import Path


class PluginPaths:
    """Resolve plugin, daemon, settings, and PipeWire runtime paths."""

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
    def debug_enabled(cls):
        """Show the QAM Diagnostics/Test-agent controls. Off for normal users.

        Reads the machine env file as well as the process environment, so
        `CORNERMAN_DEBUG=1` in ~/.config/cornerman/env is enough on a Deck.
        """
        value = cls.cm_env(cls.spawn_env(), "DEBUG", "")
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    @classmethod
    def user_home(cls, env=None):
        """Session user's home, preferring DECKY_USER_HOME over HOME."""
        env = env if env is not None else os.environ
        home = env.get("DECKY_USER_HOME")
        if home:
            return home
        return os.path.expanduser("~")

    @classmethod
    def settings_path(cls):
        decky_mod = sys.modules.get("decky")
        base = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR") or (
            getattr(decky_mod, "DECKY_PLUGIN_SETTINGS_DIR", None)
            if decky_mod is not None
            else None
        )
        return os.path.join(
            base or os.path.join(cls.user_home(), ".config", "cornerman"),
            "config.json",
        )

    @classmethod
    def env_file_path(cls):
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
            cls.user_home(), ".config"
        )
        return os.path.join(base, "cornerman", "env")

    @staticmethod
    def read_env_file(path):
        """KEY=VALUE lines, # comments; the daemon's mic/model live here."""
        values = {}
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    value = value.strip()
                    # A fully quoted value loses its quotes; a quoted argv
                    # ("python" "tts.py" {text}) must keep them for shlex.
                    if (
                        len(value) >= 2
                        and value[0] == value[-1]
                        and value[0] in "\"'"
                        and value[0] not in value[1:-1]
                    ):
                        value = value[1:-1]
                    values[key.strip()] = value
        except OSError:
            pass
        return values

    @staticmethod
    def plugin_dir():
        return os.environ.get("DECKY_PLUGIN_DIR") or str(
            Path(__file__).resolve().parent.parent
        )

    @classmethod
    def daemon_script(cls, env=None):
        return cls.cm_env(env, "DAEMON") or os.path.join(
            cls.plugin_dir(), "daemon", "cornerman.py"
        )

    @classmethod
    def python_executable(cls, env=None):
        """A real CPython for the daemon and the programs it spawns.

        Decky's backend is a PyInstaller binary, so `sys.executable` is
        ~/homebrew/services/PluginLoader, not Python. Using it spawns a second
        loader that dies at startup (its port is taken), which looks like an agent
        that exits instantly. The env file's CORNERMAN_PYTHON (or legacy
        CORNEMAN_PYTHON, written by setup-voice.sh / install.sh) wins; otherwise
        fall back to a system Python.
        """
        env = env if env is not None else os.environ
        for candidate in (
            cls.cm_env(env, "PYTHON") or None,
            os.path.join(
                cls.user_home(env), ".local", "venvs", "cornerman", "bin", "python"
            ),
            shutil.which("python3", path=env.get("PATH") or os.defpath),
            "/usr/bin/python3",
        ):
            if candidate and os.access(candidate, os.X_OK):
                return candidate
        # Running from source (tests, Desktop Mode): the interpreter running us.
        return sys.executable

    @staticmethod
    def _has_pipewire_socket(path):
        return bool(path) and os.path.exists(os.path.join(path, "pipewire-0"))

    @classmethod
    def runtime_dir(cls, env):
        """The runtime dir that actually has PipeWire's socket in it.

        Decky's service env may carry none, or one from a different session; taking
        either on faith is what produces `pw_context_connect(): Host is down`.
        """
        if cls._has_pipewire_socket(env.get("XDG_RUNTIME_DIR")):
            return env["XDG_RUNTIME_DIR"]

        # The backend may not run as the session user (Decky's service can be root),
        # so os.getuid() is not enough: take the uid of the user Decky says we serve.
        uids = []
        home = env.get("DECKY_USER_HOME") or env.get("HOME")
        if home:
            try:
                uids.append(os.stat(home).st_uid)
            except OSError:
                pass
        user = env.get("USER") or env.get("LOGNAME")
        if user:
            try:
                uids.append(pwd.getpwnam(user).pw_uid)
            except KeyError:
                pass
        uids.append(os.getuid())
        for uid in dict.fromkeys(uids):
            candidate = f"/run/user/{uid}"
            if cls._has_pipewire_socket(candidate):
                return candidate
        return None

    @classmethod
    def spawn_env(cls, base=None, envfile=None):
        base = dict(os.environ if base is None else base)
        file_env = cls.read_env_file(envfile or cls.env_file_path())
        # The daemon and everything it spawns (shells, agents) must not inherit
        # Decky's Python prefix: a PYTHONHOME from a bundled interpreter makes a
        # plain `python3 <agent>` die at startup, so the session "exists" but is dead.
        for key in ("PYTHONHOME", "PYTHONPATH"):
            if key not in file_env:
                base.pop(key, None)
        env = {**base, **file_env}
        runtime = cls.runtime_dir(env)
        if runtime:
            env["XDG_RUNTIME_DIR"] = runtime
        return env
