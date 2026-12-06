#!/usr/bin/env python3
"""200 reports/second for 10s, then done. Exercises debounce, rate limits and coalescing."""
import base64, sys, time

def st(i):
    sys.stdout.write(f"\x1b]7501;state=working:app=spam:progress={i % 101}:"
                     f"msg={base64.b64encode(f'tick {i}'.encode()).decode()}\x1b\\")

start = time.time(); i = 0
while time.time() - start < 10:
    st(i); i += 1
    if i % 20 == 0:
        print(f"tick {i}", flush=True)
    time.sleep(1 / 200)
sys.stdout.write("\x1b]7501;state=done:app=spam:msg=" +
                 base64.b64encode(b"10s of spam finished").decode() + "\x1b\\")
