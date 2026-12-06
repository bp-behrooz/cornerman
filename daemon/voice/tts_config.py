"""TTS runtime configuration, engine probing, and command builder."""

import shlex
import shutil

from daemon.core.env import DaemonEnv


class TtsConfig:
    """TTS configuration and engine command resolution."""

    # None = follow the daemon env; a bool is the QAM/API override.
    runtime = None
    volume = None

    @staticmethod
    def tts_env_enabled(env=None):
        return DaemonEnv.cm_env(env, "TTS", "").strip().lower() in ("1", "true", "yes", "on")

    @classmethod
    def tts_enabled(cls, env=None):
        if cls.runtime is not None:
            return cls.runtime
        return cls.tts_env_enabled(env)

    @staticmethod
    def env_volume(env=None):
        try:
            return max(0, min(100, int(DaemonEnv.cm_env(env, "TTS_VOLUME", "80"))))
        except (TypeError, ValueError):
            return 80

    @classmethod
    def current_volume(cls):
        if cls.volume is None:
            cls.volume = cls.env_volume()
        return cls.volume

    @classmethod
    def tts_set_runtime(cls, enabled=None, volume=None):
        if enabled is not None:
            cls.runtime = bool(enabled)
        if volume is not None:
            try:
                cls.volume = max(0, min(100, int(volume)))
            except (TypeError, ValueError):
                pass

    @staticmethod
    def tts_engine(env=None):
        """Human-readable engine name for the QAM; None when nothing speaks."""
        override = DaemonEnv.cm_env(env, "TTS_CMD")
        if override:
            try:
                if not shlex.split(override):
                    return None
            except ValueError:
                return None
            return "piper" if "tts.py" in override else "custom"
        for name in ("espeak-ng", "espeak", "spd-say"):
            if shutil.which(name):
                return name
        return None

    @classmethod
    def tts_status(cls):
        engine = cls.tts_engine()
        return {
            "enabled": cls.tts_enabled(),
            "env_enabled": cls.tts_env_enabled(),
            "engine": engine,
            "available": bool(engine),
            "volume": cls.current_volume(),
        }

    @classmethod
    def tts_argv(cls, text, env=None, volume=None):
        """The command that says `text`; CORNERMAN_TTS_CMD overrides the probe."""
        volume = cls.current_volume() if volume is None else volume
        override = DaemonEnv.cm_env(env, "TTS_CMD")
        if override:
            try:
                argv = shlex.split(override)
            except ValueError:
                return None
            if not argv:
                return None
            if any("{text}" in a for a in argv):
                return [a.replace("{text}", text) for a in argv]
            return argv + [text]
        lang = DaemonEnv.cm_env(env, "TTS_LANG", "en-us").strip() or "en-us"
        for name in ("espeak-ng", "espeak"):
            if shutil.which(name):
                return [name, "-v", lang, "-s", "165",
                        "-a", str(max(0, min(200, volume * 2))), text]
        if shutil.which("spd-say"):
            return ["spd-say", "-w", "-l", lang.split("-")[0], "-i", str(volume), text]
        return None


TtsConfig.volume = TtsConfig.env_volume()
