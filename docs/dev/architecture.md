# Architecture

Cornerman is split into four focused components that communicate over a local HTTP + WebSocket API ([protocol.md](protocol.md)):

| Component | Path | Responsibility |
|---|---|---|
| Daemon | `daemon/` | Python stdlib pty host, HTTP/WS server, OSC 7501 parser, Rex client, voice/TTS queue, controller input reader |
| Plugin backend | `plugin/backend/` | Decky Python backend (daemon lifecycle, persisted settings, native overlay process supervision) |
| Plugin frontend | `plugin/src/` | Decky React/TypeScript QAM UI, preview/alert policy, QAM width calibration |
| Native overlay | `native/src/` | Rust display-only transparent X11/wgpu overlay (`winit` + `wgpu` + `glyphon` + `alacritty_terminal`) |

`theme.json` at the repo root is the single hand-edited terminal palette (dark/light fg/bg/cursor + 16 ANSI colors) consumed by the daemon and native renderer.

## State ownership

Agents publish OSC 7501 state; Cornerman decides all side effects (cards, QAM rows, speech, mic). See [state.md](state.md) for the full statechart and invariants.

The QAM owns visibility and screen bounds, posting them to `/ui`; the native overlay polls `/ui` and renders only what it is told. See [native.md](native.md) for gamescope external-overlay details.

## Testing

```sh
scripts/check.sh --quick   # version sync + daemon unittest + plugin unittest + cargo test
scripts/check.sh           # full suite (adds Playwright + native X11 e2e)
```

Individual suites:

```sh
python3 -m unittest discover -s daemon/tests
python3 -m unittest discover -s plugin/tests
( cd native && cargo test )
node plugin/tests/test_overlay.mjs
python3 native/tests/e2e.py
python3 scripts/doctor.py
```

`native/tests/e2e.py` starts its own daemon/ptys and Xvfb when `DISPLAY` is unset; it requires `xdotool`, ImageMagick `import`, Pillow, Xvfb/openbox, and Noto CJK/emoji fonts.

## Releasing

```sh
scripts/release.sh --check       # pre-push gate (clean tree + version check + quick tests)
scripts/release.sh               # full check, build x86_64 + aarch64, package, verify
scripts/release.sh --quick       # skip Playwright and native e2e
scripts/release.sh --host-only   # build native binary for this machine only
```

`plugin/package.json` is the authoritative release version; `scripts/version.py --check` verifies all copies match. Release artifacts are written to `dist/cornerman-<version>.zip`.

## Game Mode screenshots

`gamescopectl screenshot` captures the game and Steam UI, but not `GAMESCOPE_EXTERNAL_OVERLAY` windows. To capture a real Game Mode screenshot with the native overlay visible:

```sh
scripts/screenshot.sh ~/cornerman.png
```

This captures the game with `gamescopectl`, captures the `cornerman` X11 window with ImageMagick `import`, and composites them.
