"""PCM/WAV encoding, decoding, silence trimming, and dBFS measurement."""

import io
import math
import struct
import wave

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2


class AudioWav:
    """WAV and raw PCM audio helpers."""

    @staticmethod
    def wav_to_samples(audio_wav, rate=SAMPLE_RATE):
        """WAV bytes -> mono float32 in [-1, 1] at `rate`."""
        import numpy as np

        try:
            with wave.open(io.BytesIO(audio_wav), "rb") as w:
                src_rate = w.getframerate()
                channels, width = w.getnchannels(), w.getsampwidth()
                raw = w.readframes(w.getnframes())
        except (wave.Error, EOFError, struct.error) as e:
            raise ValueError(f"not a PCM WAV: {e}") from e
        if channels <= 0 or src_rate <= 0:
            raise ValueError("invalid WAV channels or sample rate")
        if width != SAMPLE_WIDTH:
            raise ValueError(f"expected 16-bit PCM, got {width * 8}-bit")
        frame = width * channels
        raw = raw[:len(raw) - len(raw) % frame]
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
        if src_rate != rate and len(samples):
            n = int(round(len(samples) * rate / src_rate))
            samples = np.interp(np.linspace(0, len(samples) - 1, n),
                                np.arange(len(samples)), samples).astype(np.float32)
        return samples

    @staticmethod
    def wav_bytes(pcm, rate=SAMPLE_RATE, channels=1, width=SAMPLE_WIDTH):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(pcm)
        return buf.getvalue()

    @staticmethod
    def trim_silence(pcm, rate=SAMPLE_RATE, width=SAMPLE_WIDTH, chunk_ms=100,
                     threshold_dbfs=-45.0, min_speech_ms=250):
        """Drop leading/trailing quiet 100 ms chunks; b'' when there is no speech."""
        step = rate * chunk_ms // 1000 * width
        if step <= 0 or len(pcm) < step:
            return b""
        chunks = [pcm[i:i + step] for i in range(0, len(pcm) - step + 1, step)]
        threshold = 32768.0 * 10 ** (threshold_dbfs / 20.0)

        def loud(chunk):
            n = len(chunk) // width
            if not n:
                return False
            values = struct.unpack(f"<{n}h", chunk[:n * width])
            return (sum(v * v for v in values) / n) ** 0.5 >= threshold

        loud_chunks = [i for i, c in enumerate(chunks) if loud(c)]
        if not loud_chunks:
            return b""
        speech = b"".join(chunks[loud_chunks[0]:loud_chunks[-1] + 1])
        if len(speech) < min_speech_ms * rate // 1000 * width:
            return b""
        return speech

    @staticmethod
    def level_dbfs(pcm, width=SAMPLE_WIDTH):
        """RMS level of a take, for diagnosing 'silence'. Clamped; JSON-safe."""
        n = len(pcm) // width
        if not n:
            return None
        values = struct.unpack(f"<{n}h", pcm[:n * width])
        rms = (sum(v * v for v in values) / n) ** 0.5
        return round(20 * math.log10(rms / 32768.0), 1) if rms > 0 else -120.0
