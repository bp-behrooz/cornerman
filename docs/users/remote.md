# Remote agents

Cornerman supports running agents on another machine in two ways:

1. **Classic SSH agent** — the local daemon spawns `ssh -t ...` in a local pty (recommended when using local mic/voice).
2. **Rex server** — the plugin connects to a remote Rex agent host (`ssh://...` or `https://...`) and displays per-session sections (`<server> · <session>`) in the QAM.

## Classic SSH agent (recommended with voice)

Keep the daemon (and therefore the microphone, silence gate, and STT) on the Deck and make the agent's **Command** an SSH command:

```sh
ssh -t agent-host 'cd ~/proj && claude'
```

Put that in **QAM → New agent → Classic** (or edit an existing agent with **Y**).

The local pty runs the SSH client; the remote program's output (including OSC 7501) streams back through the pty. Voice, STT, and TTS stay local, and no daemon port needs to be exposed.

### SSH setup and tips

- **Host-key verification:** Cornerman supports inline SSH host-key verification on first connect, or you can accept the key once from Desktop Mode (`ssh -t agent-host 'true'`).
- **Key-based auth:** Use key-based auth (`IdentityFile` in `~/.ssh/config` or `-i ~/.ssh/id_cornerman`) because the daemon has no interactive terminal for password prompts.
- **`-t` is required:** The remote agent is a TUI and needs a pseudo-terminal (`-tt` if it refuses to start).
- **Login shell PATH:** If your agent is installed in a path only a login shell sees (such as `~/.local/bin`), wrap it:
  ```sh
  ssh -t agent-host 'bash -lc "cd ~/proj && pi"'
  ```
- **First-run OAuth/login:** Complete any browser-based login once from Desktop Mode or a regular SSH session before launching inside a game.
- **Terminal queries:** The daemon answers color queries (OSC 10/11/12, OSC 4, DECRQM 2031), DA1, and the `OSC 7501;?` probe through the SSH pty. If the remote program runs inside `tmux`/`screen`, that multiplexer answers terminal queries instead, though OSC 7501 status reports still pass through.
- **Dedicated key for Decky:** Decky does not inherit a desktop session's `SSH_AUTH_SOCK`. Generate a passwordless key or point `~/.config/cornerman/env` at your agent socket:
  ```sh
  ssh-keygen -t ed25519 -f ~/.ssh/id_cornerman -N ''
  ssh-copy-id -i ~/.ssh/id_cornerman.pub user@agent-host
  ```
  Then add `IdentityFile ~/.ssh/id_cornerman` to `~/.ssh/config` (or pass `-i ~/.ssh/id_cornerman` in the command).

## Rex server

Open **QAM → New agent → Rex server** to connect to a remote Rex host (`ssh://...` or `https://...`). Cornerman discovers sessions on that host and renders them as `<server> · <session>` rows in the QAM.

## Troubleshooting

Check the daemon log when a remote session fails to start:

```sh
tail -f ~/homebrew/settings/cornerman/daemon.log
```

- **Exit `127`:** The remote shell could not find the command — use `bash -lc "..."` or an absolute path.
- **Exit `255`:** SSH itself failed before the remote command ran (auth, host key, DNS, or unreachable host). Focus the agent row for a preview or check `daemon.log`.
- **`Permission denied (publickey)`:** The daemon cannot see the key your interactive shell uses. Check `HOME` and `ssh-agent` in QAM Diagnostics, or specify `IdentityFile` in `~/.ssh/config`.
