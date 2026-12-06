"""Voice subsystem: STT, TTS, audio capture, and VoiceController."""

from .audio_sources import RECORDERS, AudioSources
from .audio_wav import SAMPLE_RATE, SAMPLE_WIDTH, AudioWav
from .errors import AlreadyRecording, NoRecorder, RecorderFailed
from .recorder import MAX_PTT_SECONDS, Recorder
from .speaker import Speaker
from .speech_queue import SpeechQueue
from .speech_text import SpeechText
from .stt import SttEngine
from .tts_config import TtsConfig
from .voice_controller import VoiceController

__all__ = [
    "AlreadyRecording",
    "AudioSources",
    "AudioWav",
    "MAX_PTT_SECONDS",
    "NoRecorder",
    "RECORDERS",
    "Recorder",
    "RecorderFailed",
    "SAMPLE_RATE",
    "SAMPLE_WIDTH",
    "Speaker",
    "SpeechQueue",
    "SpeechText",
    "SttEngine",
    "TtsConfig",
    "VoiceController",
]
