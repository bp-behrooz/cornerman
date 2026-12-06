#!/usr/bin/env python3
"""Real-engine smoke test for the daemon's STT path.

    python3 scripts/stt_smoke.py path/to/speech.wav

Uses the same decode+engine the daemon does (so it catches PyAV/resample issues),
without starting the daemon or needing the terminal page.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from daemon.voice import AudioWav, SAMPLE_RATE, SttEngine  # noqa: E402


def main(path):
    wav = Path(path).read_bytes()
    samples = AudioWav.wav_to_samples(wav)
    print(f"{len(wav)} bytes -> {len(samples)} samples ({len(samples) / SAMPLE_RATE:.2f}s)")
    started = time.time()
    print("text:", repr(SttEngine.stt_engine_faster_whisper(wav)))
    print(f"took {time.time() - started:.1f}s (first run also downloads the model)")


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        sys.exit(0)
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
