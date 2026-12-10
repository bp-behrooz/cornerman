# Installing Cornerman

Cornerman targets **Steam Game Mode** (SteamOS, Bazzite, CachyOS) and **Steam Big Picture Mode** on Desktop Linux via **Decky Loader** (**Linux only, `x86_64` and `aarch64`/ARM64**).

## 1. Quick install (one-liner)

```sh
curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/install.sh | sh
```

## 2. Install from Decky ZIP

1. Download `cornerman-<version>.zip` from [GitHub Releases](https://github.com/bp-behrooz/cornerman/releases).
2. In Decky Loader, open **Settings → Developer → Install Plugin from ZIP** and select the downloaded archive (or extract it so `plugin.json` is at `~/homebrew/plugins/cornerman/plugin.json`).
3. Restart Decky. The plugin starts the daemon and native overlay automatically.

## 3. Steam Big Picture Mode on Desktop Linux

Cornerman works in Steam Big Picture Mode on Desktop Linux as long as **Decky Loader** is installed and Steam is running in Big Picture / Gamepad UI on X11 (or XWayland).

1. Install [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) on your Linux desktop.
2. Install Cornerman using the one-liner or Decky ZIP above.
3. Launch Steam in Big Picture Mode (`steam -gamepadui`) and open the Quick Access Menu (QAM) to access Cornerman.

## 4. Install from a git checkout

On a machine with Node 18+, Python 3, and Rust:

```sh
scripts/build-native.sh --host-only   # or scripts/build-native.sh for x86_64 + aarch64
scripts/install.sh                    # builds plugin frontend and copies into ~/homebrew/plugins/cornerman
```

To update an existing checkout install:

```sh
scripts/update.sh
```

## 5. Voice support (optional STT + TTS)

Speech-to-text (`faster-whisper`) and text-to-speech (`piper-tts`) are optional and install into `~/.local/venvs/cornerman`:

- **From QAM:** open **QAM → Audio → Install voice support** (requires network access).
- **From a terminal:**

  ```sh
  bash ~/homebrew/plugins/cornerman/scripts/setup-voice.sh
  ```

TTS stays disabled until you turn on **QAM → Audio → Speak blocked/error**.

## What gets written where

| Path | Purpose | Removed by |
|---|---|---|
| `~/homebrew/plugins/cornerman/` | Plugin, daemon, native binaries | Deleting the plugin |
| `~/homebrew/settings/cornerman/config.json` | Host/port/token, agents, audio, appearance | Uninstall |
| `~/homebrew/settings/cornerman/daemon.log`, `native.log`, `native-state.json` | Runtime logs and renderer state | Uninstall |
| `~/homebrew/settings/cornerman/bin/cornerman-overlay` | Runtime copy of the native renderer | Uninstall |
| `~/.local/venvs/cornerman/` | Optional voice venv (`faster-whisper`, `piper-tts`) | Uninstall |
| `~/.local/share/cornerman/voices/` | Provisioned Piper voice model | Uninstall |
| `~/.config/cornerman/env` | Machine overrides (`CORNERMAN_SOURCE`, `CORNERMAN_PYTHON`, TTS command) | Uninstall |

Copying `cornerman-overlay` to `~/homebrew/settings/cornerman/bin/` keeps the running binary outside the plugin/git directory so updates never hit `ETXTBSY`.

## Uninstall

```sh
curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/uninstall.sh | sh
```

Or offline from an existing install:

```sh
sh ~/homebrew/plugins/cornerman/uninstall.sh
```

Options:
- `--keep-data`: remove only `~/homebrew/plugins/cornerman/`; keep settings, config, voices, and the voice venv.
- `--restart`: run `systemctl restart plugin_loader` after uninstalling.
