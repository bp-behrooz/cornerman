#!/usr/bin/env python3
"""Root working + two children, one blocked. Exercises the record tree and 'worst wins'."""
import base64, sys, time

def st(state, **kw):
    pairs = [f"state={state}"] + [f"{k}={v}" for k, v in kw.items()]
    sys.stdout.write("\x1b]7501;" + ":".join(pairs) + "\x1b\\"); sys.stdout.flush()

def msg(t): return base64.b64encode(t.encode()).decode()

st("working", app="deploy", msg=msg("Deploying v2.4.1"))
time.sleep(0.5)
st("working", id="us-east", title=msg("US East"), progress=40, msg=msg("Pushing image"))
st("blocked", id="eu-west", title=msg("EU West"), kind="permission",
   msg=msg("Approve deploy to production?"))
print("waiting for approval...", flush=True)
sys.stdin.readline()
st("working", id="eu-west", title=msg("EU West"), progress=10, msg=msg("Rolling out"))
for p in (30, 60, 100):
    st("working", id="us-east", title=msg("US East"), progress=p, msg=msg("Pushing image"))
    time.sleep(0.5)
st("done", id="us-east", title=msg("US East"), msg=msg("Image live"))
st("done", id="eu-west", title=msg("EU West"), msg=msg("Rolled out"))
st("done", app="deploy", msg=msg("Deploy complete: 2 regions"))
