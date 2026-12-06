"""Speech-to-text engine wrapper behind POST /stt."""

import importlib.util
import threading

from daemon.core.env import DaemonEnv

from .audio_wav import AudioWav


class SttEngine:
    """Local faster-whisper STT engine and readiness probe."""

    lock = threading.RLock()
    _model = None

    @classmethod
    def stt_engine_faster_whisper(cls, audio_wav: bytes) -> str:
        """English local model (CTranslate2). Model comes from CORNERMAN_STT_MODEL."""
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise RuntimeError(
                "STT engine not installed — install voice support in Settings → Audio"
            ) from e

        samples = AudioWav.wav_to_samples(audio_wav)
        if not len(samples):
            return ""
        with cls.lock:
            if cls._model is None:
                cls._model = WhisperModel(
                    DaemonEnv.cm_env(None, "STT_MODEL", "base.en"),
                    device="cpu",
                    compute_type="int8",
                )
            segments, _ = cls._model.transcribe(samples, language="en", beam_size=1)
            return " ".join(s.text.strip() for s in segments).strip()

    @staticmethod
    def stt_status():
        """Cheap readiness probe; the model itself loads on the first take."""
        try:
            available = importlib.util.find_spec("faster_whisper") is not None
        except (ImportError, ValueError):
            available = False
        return {
            "engine": "faster-whisper",
            "model": DaemonEnv.cm_env(None, "STT_MODEL", "base.en"),
            "available": available,
        }

    @classmethod
    def is_available(cls):
        """Return True if the active STT engine is ready to transcribe."""
        if cls.engine != cls.stt_engine_faster_whisper:
            return True
        return cls.stt_status()["available"]


SttEngine.engine = SttEngine.stt_engine_faster_whisper
