#!/usr/bin/env python3
"""Stand-in for pw-record: writes s16le 16 kHz mono to stdout, like the real thing.

Used by the daemon tests through CORNEMAN_RECORDER:
    python3 -u fixtures/fake_recorder.py tone|silence|hang
"""
import math
import struct
import sys
import time

RATE, WIDTH = 16000, 2
mode = sys.argv[1] if len(sys.argv) > 1 else "tone"


def silence(ms):
    return b"\x00\x00" * (RATE * ms // 1000)


def tone(ms, freq=440, amp=0.3):
    n = RATE * ms // 1000
    return struct.pack(f"<{n}h", *(int(32767 * amp * math.sin(2 * math.pi * freq * i / RATE))
                                   for i in range(n)))


try:
    if mode == "tone":
        # 300 ms quiet, 400 ms speech, 300 ms quiet, then stay open until stopped
        sys.stdout.buffer.write(silence(300) + tone(400) + silence(300))
        sys.stdout.buffer.flush()
        time.sleep(600)
    elif mode == "silence":
        sys.stdout.buffer.write(silence(1000))
        sys.stdout.buffer.flush()
        time.sleep(600)
    elif mode == "hang":
        time.sleep(600)  # a recorder that opens the mic but never emits
    else:
        sys.exit(f"unknown mode {mode}")
except (BrokenPipeError, KeyboardInterrupt):
    pass
