# cornerman wire protocol (v0, frozen)

Both sides must match this. Changing it means bumping the version and updating
`daemon/tests/test_daemon.py` and `docs/dev/protocol.md` together.

Default: `http://127.0.0.1:8734`. Bind another address by passing it as the
daemon's second CLI arg (`python3 daemon/cornerman.py 8734 0.0.0.0`).

## Auth

Set `CORNERMAN_TOKEN` to require `Authorization: Bearer <token>` on `/status`,
`/sessions`, `/ui`, `/tts`, `/voice`, `/focus`, `/tail`, `/spawn`, `/kill`,
`/ack`, `/scroll`, `/key`, `/input`, `/resize`, `/sources`, `/ptt/*` and
`/stt`. A non-loopback bind without a token is refused at startup. The WebSocket
takes the token as `?token=…` instead of a header. `/health` stays open so a
client can tell "daemon down" from "wrong token".

## Sessions

Every endpoint that acts on a pty takes a session name; the default is `main`.
`/spawn` accepts it in the body, the read/write endpoints accept `?session=` or a
body field, and the WebSocket takes `?session=`. Sessions are independent ptys
with their own records. A name is reusable after its process exits.

```sh
curl -XPOST localhost:8734/spawn -d '{"session":"review","cmd":["bash"]}'
curl -s 'localhost:8734/status?session=review'
```

## GET /health

```json
{"ok": true, "version": "X.Y.Z", "alive": true,
 "sessions": ["main", "review"],
 "stt": {"engine": "faster-whisper", "model": "base.en", "available": true}}
```

`alive` is true when any session has a live process. `stt` is a cheap
readiness probe (the model loads on the first take); the QAM's Audio subpage
shows it.

## GET /sessions

```json
{"sessions": [
  {"session": "main", "alive": true, "exit": null, "records": 0,
   "worst": null, "finished": null, "theme": "dark"},
  {"session": "pi", "alive": true, "exit": null, "records": 1,
   "worst": {"id": "(root)", "state": "idle", "msg": "All done", "seq": 12},
   "theme": "light",
   "finished": {"id": "finished", "state": "done", "msg": "All done",
                "seq": 12, "finished_seq": 1, "at": 1760000000.0}}
]}
```

One row per known session (exited sessions remain listed until replaced or the
daemon restarts). `worst` uses the same priority as `/status`; the QAM uses this
to show which agent needs attention without switching to it.

`finished` is a derived completion event, not an agent record. When a session's
`working` or `blocked` record changes to `idle` (Pi and similar agents finish
that way), the daemon records `{state: "done", msg, title, seq, finished_seq,
at}` so the overlay can toast it once and show a green row. `finished_seq` is
monotonic per session; `seq` is the record-store sequence at the transition.
Initial `idle`, repeated `idle`, and a direct `done` do not create a completion.
New work clears the event, and `POST /ack {"finished": true}` dismisses it.

## GET /status

```json
{
  "seq": 42,
  "session": "main",
  "alive": true,
  "exit": null,
  "cols": 120,
  "rows": 30,
  "theme": "dark",
  "finished": null,
  "records": [
    {"id": "(root)", "state": "working", "app": "claude-code", "msg": "Refactoring auth", "progress": 40, "seq": 40},
    {"id": "tests", "state": "blocked", "kind": "question", "app": "claude-code", "msg": "Run the migration now?", "seq": 42}
  ]
}
```

- `records` is always the full current set, never a delta. `seq` is monotonic; a client that
  passed the same value it last saw may receive the same snapshot.
- `id` is `"(root)"` for the root record. Children use the spec path form (`build/test`).
- A record disappearing is meaningful: its lifetime expired (process exit, shell prompt,
  `clear`, or LRU eviction).
- `msg` / `title` arrive **decoded** from base64 and are guaranteed free of control characters.
- `progress` is `null` or an integer 0–100.
- `cols`/`rows` are the pty's current grid. The native overlay uses them to
  render at the session's real size; resizing its window scales that grid rather
  than changing the pty.
- `theme` is the scheme the daemon reports to the app (`dark`/`light`, captured
  at spawn). Renderers use it for SGR 39/49 defaults and the palette, so a light
  app's default-colored text stays readable on its own light panels. Older
  daemons omit it; treat that as `dark`.

## GET /tail

```json
{"tail": "...last 64 KB of rendered output, ANSI preserved, 7501 removed..."}
```

For tests and diagnostics only; the plugin never reads it.

## GET /ui · POST /ui

A small mailbox between the QAM and the native renderer. The plugin owns the
policy (hidden, a hovered preview, sticky alert cards, or both) and posts
explicit screen bounds; the renderer only draws them. The daemon does not act
on this state.

```json
{"seq": 7, "mode": "preview", "session": "oc", "preview": "oc",
 "bounds": {"x": 8, "y": 200, "width": 720, "height": 405},
 "render_w": 1280, "render_h": 720,
 "screen_w": 1500, "screen_h": 844,
 "qam_w": 342, "qam_candidates": 0, "qam_source": "window40",
 "build": "abc1234",
 "alerts": [{"session": "review", "label": "Review", "state": "error",
             "message": "tests failed",
             "bounds": {"x": 12, "y": 12, "width": 380, "height": 52}}],
 "scale": 1.0, "opacity": 0.82, "qam": true, "dpr": 1.0,
 "updated": 1760000000.0}
```

`mode` is one of `hidden`, `preview`, `alert`, `mixed`; `preview` is the
session drawn in the preview. `bounds` is CSS pixels for the preview; `dpr`
converts them to physical pixels for X11. `alerts` is up to three sticky text
cards (`session`, `label`, `state` blocked/error, `message`, optional CSS
`bounds`); the native renderer draws them without a terminal. `render_w`/`render_h` are the internal
render resolution (`0` = render at the preview size); the image is upscaled to
the preview and its aspect follows the render aspect. `screen_w`/`screen_h` are
the CSS viewport size; the renderer maps CSS bounds to the actual surface with
`surface_width / screen_w`, because a 4K TV can report dpr 2.56 while gamescope
still renders a 1080p surface. `qam_w`, `qam_candidates`, and `qam_source` are
diagnostics from the QAM width measurement and are echoed in `native.log`;
`build` is the short git SHA embedded at frontend build time. `opacity` is 0.0–1.0 (0 = text only).
`scale` is legacy. `POST` accepts any subset of these fields and bumps `seq`;
`GET` returns the current mailbox. The initial state has `seq: 0`; a renderer should treat that as
"no QAM policy yet" (the plugin posts a real state as soon as it mounts).

## POST /spawn

```json
{"session": "main", "cmd": ["claude"], "cwd": "/home/me/project",
 "env": {"FOO": "bar"}, "cols": 120, "rows": 30}
```

`session` defaults to `main`. → `{"ok": true, "pid": 1234, "session": "main"}` ·
`409` if that session is already running. Other sessions are unaffected.

The child runs in a pty with `start_new_session=True`. The daemon is its parent; there is no
attach-to-existing-process mode.

## POST /kill

Sends `SIGHUP` to the session's process group and drops its records.
→ `{"ok": true}` · `409` with no session. A fresh `/spawn` works afterwards.

## POST /ack

Dismiss records without touching the process. Either one record (OSC `clear`
semantics, so children go too) or every finished record:

```json
{"id": "eu-west"}
{"id": "(root)"}
{"finished": true}
```

→ `{"ok": true, "changed": true|false}` · `400` without `id`/`finished` · `409`
with no session. `finished` drops only `done`/`error`, leaving `working` and
`blocked` intact. The next `/status` and WS `status` frame reflect the removal;
the overlay hides when no records remain.

## POST /scroll

Relay a preview viewport scroll to every client rendering that session. The
daemon does not keep terminal scrollback; each client applies the delta to its
own model.

```json
{"session": "main", "delta": 5}
```

→ `{"ok": true, "delta": 5}` · `400` for a non-integer delta or one outside
`-200…200` · `409` with no live session. `delta` is in lines: **positive is up**
into history, `0` is the live bottom. The QAM sends it from the right stick while
a preview is focused; native clients receive it as a WS `scroll` frame.

## POST /key

Type a named key into a live session's pty. The QAM uses this for controller
answers (`R3` = Enter, `L3` + right stick = Up/Down) while a preview is open.

```json
{"session": "main", "key": "up", "repeat": 1}
```

→ `{"ok": true, "key": "up", "repeat": 1}` · `400` for an unknown `key` or a
`repeat` outside `1…50` · `409` with no live session. Supported keys:
`up` `down` `left` `right` (`ESC [ A/B/C/D`), `enter` (CR), `escape`, `tab`,
`space`, `backspace`. Unlike `/input`, `repeat` controls how many times the
sequence is written, so a held direction can step a list several rows.

## GET /input/status

Report whether the daemon's controller reader is receiving events. The QAM
polls this so it stops its own fallback path when the daemon owns the stick
(Steam exposes buttons, not analog axes, to plugin JS).

```json
{"ok": true, "active": true, "source": "ibex-hid",
 "device": "/dev/hidraw4", "events": 42, "y": -0.61,
 "scrolls": 3, "keys": 0, "error": "",
 "devices": [{"path": "/dev/hidraw4", "name": "Steam Controller Puck"}]}
```

`source` is `evdev`, `deck-hid` (Deck 0x09 frame), `ibex-hid` (Steam
Controller 2026 report 0x42/0x45) or `none`. `active` means events actually
arrived: a node can open and still be silent when Steam owns it.

## POST /input

```json
{"text": "yes", "enter": true}
```

Writes `text` to the pty master, then `\r` if `enter`. `\r` is the terminal
Enter key: canonical line readers get it mapped to NL by `ICRNL`, while
raw-mode TUIs (opencode, etc.) need CR or the text is never submitted.

If the app enabled bracketed paste (mode 2004), the text is wrapped in
`ESC [ 200 ~ … ESC [ 201 ~` and the Enter is a separate write ~20 ms later.
Without that split, paste-aware composers treat a CR in the same read as a
pasted newline: the message stays in the input box with an empty line after
it (Claude Code does this). Named keys sent with `enter:false` stay literal.
Used by voice and by the QAM text field. `409` with no session, `410` if the
pty is gone.

## POST /resize

```json
{"cols": 100, "rows": 30}
```

Sends `TIOCSWINSZ`; the child sees it on its next query or SIGWINCH.

## POST /stt

Body is a PCM WAV (`audio/wav`); `/ptt` produces 16 kHz mono s16, and other rates or
channel counts are converted. 16-bit PCM only. → `{"text": "…"}` · `500`
`{"error": "stt failed: …"}` when the engine raises.

The engine is pluggable (`STT_ENGINE`); the default is faster-whisper `base.en`
(`CORNERMAN_STT_MODEL`). The daemon decodes the WAV itself and hands the model
samples (numpy comes with faster-whisper) — passing a path would make
faster-whisper decode through PyAV, which breaks on older `av` builds.

## GET /sources

`{"sources": [{"id": "53", "name": "alsa_input.usb-mic",
"label": "USB Microphone", "monitor": false}, …],
"default": "alsa_input.usb-mic", "default_label": "USB Microphone",
"sink": "alsa_output.usb-headset"}` — parsed from `pactl` for the QAM mic picker.
`name` is the stable PipeWire node name used for capture and persistence;
`label` is the node `Description:` (what Steam/desktop pickers show), with a
pretty-printed fallback when there is no description. `monitor: true` marks an
output loopback, which is not a microphone. When `pactl` is missing the list is
empty and `error` says so.

## GET /tts · POST /tts · POST /tts/test

`GET /tts` reports the daemon's speech state:

```json
{"enabled": true, "env_enabled": false, "engine": "piper",
 "available": true, "volume": 80}
```

`POST /tts {"enabled": true|false, "volume": 0-100}` overrides the env for this
daemon run (either field may be omitted) and returns the same shape. The plugin
persists the choice and re-applies it after a daemon restart.
`POST /tts/test {"text": "…"}` speaks even while disabled and returns
`{"ok": true, "engine": "…", "text": "…", "volume": 80}` (or `{"ok": false,
"error": "no TTS engine …"}`). The test uses the current volume. The engine is
`CORNERMAN_TTS_CMD` when set, else the first of `spd-say`/`espeak-ng`/`espeak` on
the daemon host. Custom commands receive `CORNERMAN_TTS_VOLUME`; the bundled
`scripts/tts.py` applies it to synthesised WAVs. The TTS volume is the only
loudness control; the daemon does not change the system sink volume.

## GET /voice · POST /focus

`GET /voice` is the daemon's real mic/speaker state. The QAM mirrors it (rather
than guessing), so a remount cannot lose a live take:

```json
{"mode": "recording", "session": "main", "recording": true,
 "focused": "review", "speaking": null, "pending": [],
 "tts": {"enabled": true, "engine": "piper", "available": true, "volume": 80}}
```

`mode` is `idle`, `recording`, `transcribing`, or `speaking`. `session` is the
take target while recording/transcribing; `pending` lists queued utterances as
`{session, state, seq}`; `speaking` is `{session, text}` while one plays.

`POST /focus {"session": "review"}` (or `""` to clear) marks the agent being
previewed. The daemon drops that agent's pending speech and skips new
announcements for it while focused. The plugin publishes this whenever the
shared preview changes, including calibration.

Speech policy (see [state.md](state.md)): one serial queue, `error` before
`blocked`, deduped per `(session, id, seq)`, max 4 pending, and **no speech
while recording or transcribing**. `POST /ptt/start` cancels the current
utterance and clears the queue.

## POST /ptt/start | /ptt/stop | /ptt/toggle

Push-to-talk. Capture happens in the daemon (one mic per host).

- `start` takes an optional `{"source": "alsa_input.…"}` (the QAM mic picker;
  overrides `CORNERMAN_SOURCE`) → `{"ok": true, "recording": true, "session":
  "main"}` · `409` already recording or no session · `503` no recorder found.
  Starting a take cancels current speech and clears the speech queue. Probe
  order: `pw-record`, `parec`, `gst-launch-1.0`, `ffmpeg`;
  `CORNERMAN_RECORDER="<cmd>"` overrides it.
- `stop` → trims silence (100 ms chunks, −45 dBFS, ≥250 ms of speech), runs the
  STT engine, then types into the session:

  ```json
  {"ok": true, "text": "yes.", "sent": "y", "seconds": 0.4}
  ```

  `text` is the raw transcript; `sent` is what was actually typed. When the worst
  record is `blocked` with `kind=permission`, yes/no words map to `y`/`n`;
  anything else is typed verbatim.

  Rejections carry the evidence: `{"ok": true, "text": "", "sent": null,
  "reason": "silence", "level_dbfs": -120.0}` for a take that is too quiet
  (`-120` is digital silence), and `{"reason": "no audio", "recorder_error":
  "<recorder stderr>"}` when the capture process failed to open a device.
  `level_dbfs` is on every successful stop too; real speech is around −25…−10.

  With `CORNERMAN_LAST_WAV=/tmp/cornerman-last.wav`, the take the engine heard is
  written there (0600) and returned as `wav` — the fastest way to tell a quiet mic
  from a wrong source.
- `toggle` → stops when recording, otherwise starts.
- A PTT with no stop is released after 30 s; `stop` without a session still
  releases the mic, then answers `409`.

The STT engine is `faster-whisper` (`CORNERMAN_STT_MODEL`, default `base.en`,
install `python3 -m pip install --user faster-whisper`). It writes the WAV through
a temp file, so no `numpy` is needed by the daemon itself.

## WS /term

`ws://<host>:8734/term?session=main&token=…`

- server → client **binary**: raw pty bytes, OSC 7501 already stripped.
- server → client **text**: `{"type":"status", …}` on join and on every record change
  (same payload as `GET /status`), then `{"type":"exit","code":…}` when the child exits,
  and `{"type":"scroll","delta":N}` when the QAM scrolls a preview (positive = up).
- client → server **text**: `{"type":"input","text":"…","enter":true}` and
  `{"type":"resize","cols":120,"rows":30}`.

A bad token gets `401` and an unknown session `409`, both before the upgrade.
One pty drives all subscribers; a client that disconnects never kills the child.

`?replay=1` sends the last 64 KB of pty output as the first binary frame so a
fresh terminal can rebuild the screen. Because full-screen TUIs emit diffs after
their first paint, the daemon also nudges the pty size by one row and restores it
(80 ms) on every attach. That real size change makes the program repaint every
cell; without it a reattached client can show only the most recent diff on an
otherwise blank screen.

## Errors

All errors are `{"error": "<message>"}` with a 4xx/5xx status. No HTML, no redirects.
