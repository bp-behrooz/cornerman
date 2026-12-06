# Cornerman Decky plugin

Decky frontend and Python backend for Cornerman. The QAM is the agent list
(focus previews a running pty, A starts/talks, X stops, Y manages); Audio and
Appearance are auto-saving subpages. The backend is the daemon's init: it starts
`daemon/cornerman.py` detached, owns the native runtime copy, publishes the
previewed session to `/focus`, and mirrors `GET /voice` so a remount does not
lose a take.

`CORNERMAN_DEBUG=1` in the plugin environment adds **Advanced → Diagnostics**
(build marker, input/stick counters, QAM reserve/class data, screen and bounds
math, event list, Copy diagnostics, Force hide) and **Test agent**. A normal
install shows only Agents, Audio, Appearance, the native renderer toggle, and
Connection.

```sh
cd plugin
npm install
node build.mjs                    # -> dist/index.js (React/@decky/ui stay external)
python3 -m unittest discover -s tests
node tests/test_overlay.mjs       # L4 harness: real React, mocked @decky/ui
```

`build.mjs` embeds the short git SHA; `/ui` sends it and `native.log` records it
as `build=…`. Build after the last commit before packaging.

See [../README.md](../README.md) for install, update, and the release flow, and
[../docs/protocol.md](../docs/protocol.md) for the backend/daemon contract.