#!/usr/bin/env python3
"""Echo each stdin byte as hex so the /key test can see escape sequences."""
import sys
import time
import tty

# Read raw bytes so arrow sequences arrive without waiting for a newline.
tty.setraw(sys.stdin.fileno())
sys.stdout.write("ready")
sys.stdout.flush()

while True:
    chunk = sys.stdin.buffer.read(1)
    if not chunk:
        break
    sys.stdout.write("<%02x>" % chunk[0])
    sys.stdout.flush()

# Keep the session alive briefly so /tail is not cleared by exit.
time.sleep(5)