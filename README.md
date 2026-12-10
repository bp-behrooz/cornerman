# cornerman

A transparent terminal overlay for **Steam Game Mode** (SteamOS / Bazzite / CachyOS) and **Steam Big Picture Mode** on Desktop Linux via Decky Loader (**Linux only, `x86_64` and `aarch64`/ARM64**). Cornerman shows an agent's terminal over your game, speaks up when the agent is blocked or errored, and takes push-to-talk voice replies without leaving the controller.

Agents publish [OSC 7501](https://www.superlogical.com/rex/docs/build/program-status) state from inside their pty; Cornerman decides what that means for the mic, speech, cards, and QAM. Any TUI works: `opencode`, `pi`, Claude Code, Codex, or any shell program.

![Cornerman overlay in Steam Deck Game Mode](docs/preview.png)

## Install

### One-line installer

```sh
curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/install.sh | sh
```

### Decky ZIP

1. Download `cornerman-<version>.zip` from [GitHub Releases](https://github.com/bp-behrooz/cornerman/releases).
2. In Decky Loader, open **Settings → Developer → Install Plugin from ZIP** (or unzip so `plugin.json` lands at `~/homebrew/plugins/cornerman/plugin.json`).
3. Restart Decky. The plugin manages the daemon and native overlay automatically.

See [docs/users/install.md](docs/users/install.md) for detailed install instructions, Steam Big Picture Mode on Desktop Linux, and paths.

## Agents (Classic & Rex server)

Open **QAM → New agent** to add either:

- **Classic** — a local or SSH shell command (`ssh -t host '...'`), with inline SSH host-key verification on first connect. See [docs/users/remote.md](docs/users/remote.md).
- **Rex server** — connect to a Rex agent host (`ssh://...` or `https://...`); QAM displays per-session sections (`<server> · <session>`).

## Voice support (optional STT + TTS)

Speech-to-text (`faster-whisper`) and text-to-speech (`piper-tts`) install into `~/.local/venvs/cornerman`:

- **From QAM:** open **QAM → Audio → Install voice support**.
- **From a terminal:**

  ```sh
  bash ~/homebrew/plugins/cornerman/scripts/setup-voice.sh
  ```

TTS stays off until you enable **QAM → Audio → Speak blocked/error**.

## Uninstall

```sh
curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/uninstall.sh | sh
```

Or offline from an existing install:

```sh
sh ~/homebrew/plugins/cornerman/uninstall.sh
```

Pass `--keep-data` to keep settings, config, voices, and the voice venv, and `--restart` to restart Decky afterward (`sudo systemctl restart plugin_loader`).

## Documentation

- **Users:** [Install guide](docs/users/install.md) · [Remote agents](docs/users/remote.md)
- **Developers:** [Architecture](docs/dev/architecture.md) · [Wire protocol](docs/dev/protocol.md) · [State model](docs/dev/state.md) · [Native overlay](docs/dev/native.md)
- **AI agents:** [AGENTS.md](AGENTS.md)

## License

MIT.
