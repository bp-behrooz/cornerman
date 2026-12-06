# AGENTS.md

Guide for AI coding agents working in this repository.

## Repo map

| Path | Purpose |
|---|---|
| `daemon/` | Python stdlib pty host, HTTP/WS server, OSC 7501 parser, Rex client, voice/TTS/controller |
| `plugin/backend/` | Decky Python backend modules (daemon lifecycle, settings, native overlay supervision) |
| `plugin/main.py` | Decky plugin entrypoint |
| `plugin/src/` | Decky React/TypeScript QAM UI |
| `native/src/` | Rust transparent X11/wgpu overlay (`winit` + `wgpu` + `glyphon` + `alacritty_terminal`) |
| `scripts/` | `check.sh`, `release.sh`, `version.py`, `install.sh`, `update.sh`, `package.py`, `build-native.sh`, `screenshot.sh`, `doctor.py`, `setup-voice.sh`, `tts.py`, `stt_smoke.py` |
| `fixtures/` | Fake agents and recorder used by tests |
| `theme.json` | Single source of truth for terminal dark/light palette + 16 ANSI colors |
| `docs/users/` | End-user guides (`install.md`, `remote.md`) |
| `docs/dev/` | Developer specs (`architecture.md`, `protocol.md`, `state.md`, `native.md`) |

## Python style rules

- **One class per file.** Keep each Python class in its own focused module.
- **Exceptions in `errors.py`.** Group small custom exception classes together in `errors.py`.
- **No loose top-level functions.** Organize behavior on classes/methods (or dedicated small helper classes/modules) rather than scattering standalone top-level functions.
- **No new external runtime dependencies** in `daemon/` or `plugin/backend/` unless explicitly required; keep them stdlib-based.

## Version sync rule

`plugin/package.json` is the single authoritative release version. `scripts/version.py --check` enforces that all copies match (`plugin/package.json`, `plugin/package-lock.json`, `plugin/plugin.json`, `daemon` `VERSION`, and `plugin` `DAEMON_VERSION`).

```sh
python3 scripts/version.py --check
python3 scripts/version.py --set X.Y.Z   # bump all copies together
```

## Build & test commands

```sh
scripts/check.sh --quick                 # version check + daemon/plugin unittests + cargo test
scripts/check.sh                         # full suite (adds Playwright + native X11 e2e)
scripts/build-native.sh --host-only      # build native overlay for current arch
scripts/release.sh --check               # pre-push gate (clean tree + version + quick tests)
```

Individual suites:

```sh
python3 -m unittest discover -s daemon/tests
python3 -m unittest discover -s plugin/tests
( cd native && cargo test )
node plugin/tests/test_overlay.mjs
python3 native/tests/e2e.py
```

## CI notes

- `.github/workflows/check.yml`: runs `scripts/check.sh --quick` (`quick` job) and Playwright tests (`playwright` job) on every push and PR. Native `e2e.py` is not run in CI (requires Xvfb/display + fonts) — run `scripts/check.sh` locally before tagging a release.
- `.github/workflows/release.yml`: cross-builds `x86_64` and `aarch64` native binaries with Zig + `cargo-zigbuild` (glibc 2.31 floor), runs `scripts/release.sh --skip-checks --prebuilt-native`, and publishes `dist/cornerman-<version>.zip` + `.sha256` on `v*` tags.
