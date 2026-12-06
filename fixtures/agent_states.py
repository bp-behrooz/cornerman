#!/usr/bin/env python3
"""Walks every state on a timer. Good for screenshots and manual checks.
Usage: agent_states.py [interval_seconds]
"""
import base64, sys, time

STEP = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0

def st(state, **kw):
    pairs = [f"state={state}"] + [f"{k}={v}" for k, v in kw.items()]
    sys.stdout.write("\x1b]7501;" + ":".join(pairs) + "\x1b\\")
    sys.stdout.flush()

def msg(text):
    return base64.b64encode(text.encode()).decode()

print("agent_states: cycling. Ctrl-C to stop.", flush=True)
while True:
    st("idle", app="demo"); print("[idle]", flush=True); time.sleep(STEP)
    for p in (0, 25, 50, 75):
        st("working", app="demo", progress=p, msg=msg(f"Working {p}%")); time.sleep(STEP / 4)
    st("blocked", app="demo", kind="question", msg=msg("Which branch should I use?"))
    print("[blocked question]", flush=True); time.sleep(STEP)
    st("working", app="demo", msg=msg("Continuing")); time.sleep(STEP)
    st("done", app="demo", msg=msg("Finished. 3 files changed."))
    print("[done]", flush=True); time.sleep(STEP)
    st("error", app="demo", msg=msg("Command failed with exit code 1"))
    print("[error]", flush=True); time.sleep(STEP)
    st("clear")
