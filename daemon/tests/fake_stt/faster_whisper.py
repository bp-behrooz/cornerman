"""Stub `faster_whisper` for daemon tests: always hears "yes.".

Put daemon/tests/fake_stt first on PYTHONPATH and /stt works without the real
package, a model download, or PyAV.
"""


class _Segment:
    def __init__(self, text):
        self.text = text


class WhisperModel:
    def __init__(self, name, device=None, compute_type=None):
        self.name = name
        self.device = device
        self.compute_type = compute_type
        self.audio = None

    def transcribe(self, audio, language=None, beam_size=1):
        # Regression guard: passing a path makes the real faster-whisper decode
        # through PyAV (`av.open(metadata_errors=...)`), which broke on older av.
        if not hasattr(audio, "dtype"):
            raise AssertionError(f"expected samples (ndarray), got {type(audio).__name__}")
        self.audio = audio
        return [_Segment("yes.")], None
