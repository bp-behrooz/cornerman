#!/usr/bin/env python3
import base64, sys, time
def st(state, **kw):
    parts = [f"state={state}"] + [f"{k}={v}" for k, v in kw.items()]
    sys.stdout.write("\x1b]7501;" + ":".join(parts) + "\x1b\\"); sys.stdout.flush()
st("working", app="demo", msg=base64.b64encode(b"Reading config").decode())
time.sleep(0.4)
print("reading config..."); sys.stdout.flush()
st("blocked", app="demo", kind="permission", msg=base64.b64encode(b"Apply 3 changes?").decode())
answer = sys.stdin.readline().strip()
st("working", app="demo", msg=base64.b64encode(f"Applying (you said {answer!r})".encode()).decode())
time.sleep(0.3)
st("done", app="demo", msg=base64.b64encode(b"Applied 3 changes").decode())
