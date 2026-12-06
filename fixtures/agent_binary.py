#!/usr/bin/env python3
"""ANSI colors, box drawing, wide chars, and a 7501 in the middle of a line.
Used to prove the overlay renders correctly and the sequence is stripped exactly once.
"""
import base64, sys, time

def w(s):
    sys.stdout.write(s); sys.stdout.flush()

w("\x1b[2J\x1b[H")
w("\x1b[1;32m✓ build ok\x1b[0m  \x1b[33mwarning:\x1b[0m unused import\n")
w("┌──────────────┬────────┐\n│ file         │ lines  │\n├──────────────┼────────┤\n")
w("│ main.py      │ 日本語 │\n└──────────────┴────────┘\n")
w("before-middle ")
w("\x1b]7501;state=working:app=binary:msg=" + base64.b64encode(b"Mid-line report").decode() + "\x1b\\")
w("after-middle\n")
for i in range(3):
    w(f"\x1b[36mprogress {i*50}%\x1b[0m\r"); time.sleep(0.4)
w("\x1b]7501;state=done:app=binary:msg=" + base64.b64encode("Rendered 🎉 fine".encode()).decode() + "\x1b\\")
w("\ndone\n")
