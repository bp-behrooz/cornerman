#!/usr/bin/env bash
# Build and install the Decky plugin. The plugin owns the daemon lifecycle
# (plugin/main.py starts daemon/cornerman.py if /health is down), so there is no
# service unit to install: restart Decky and it comes up.
#
#   scripts/install.sh
#   DECKY_PLUGINS=/path/to/plugins scripts/install.sh
#   CORNERMAN_PYTHON=/usr/bin/python3 scripts/install.sh   # no venv
#   CORNERMAN_SKIP_TTS=1 scripts/install.sh                # leave audio alone
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLUGIN_DIR="${DECKY_PLUGINS:-$HOME/homebrew/plugins}/cornerman"
SETTINGS_DIR="${DECKY_PLUGIN_SETTINGS_DIR:-$HOME/homebrew/settings/cornerman}"
NATIVE_DIR="$SETTINGS_DIR/bin"
ENVFILE="${XDG_CONFIG_HOME:-$HOME/.config}/cornerman/env"
PY="${CORNERMAN_PYTHON:-${CORNEMAN_PYTHON:-$HOME/.local/venvs/cornerman/bin/python}}"
SKIP_TTS="${CORNERMAN_SKIP_TTS:-${CORNEMAN_SKIP_TTS:-0}}"
KEEP_NATIVE="${CORNERMAN_KEEP_NATIVE:-${CORNEMAN_KEEP_NATIVE:-0}}"
KEEP_DAEMON="${CORNERMAN_KEEP_DAEMON:-${CORNEMAN_KEEP_DAEMON:-0}}"
if [[ -n "${CORNERMAN_PYTHON:-${CORNEMAN_PYTHON:-}}" && ! -x "$PY" ]]; then
    echo "CORNERMAN_PYTHON is not executable: $PY"
    exit 1
fi
[[ -x "$PY" ]] || PY="$(command -v python3)"

# --- build the frontend bundle (node is only needed to build) ---------------
if command -v node >/dev/null 2>&1; then
    ( cd "$REPO/plugin" && { [[ -d node_modules ]] || npm install; } && node build.mjs )
fi
[[ -f "$REPO/plugin/dist/index.js" ]] || {
    echo "missing plugin/dist/index.js — run: cd plugin && npm install && node build.mjs"
    exit 1
}

# --- layout: <plugin>/main.py, <plugin>/backend/, <plugin>/daemon/ ----------
mkdir -p "$(dirname "$ENVFILE")"
# Decky's loader runs as root and can leave the plugin dir (or a subdir) owned by
# root; writing then needs sudo, so escalate only when needed and hand it back.
nearest_existing() {
    local p="$1"
    while [[ -n "$p" && "$p" != "/" && ! -e "$p" ]]; do
        p="$(dirname "$p")"
    done
    printf '%s' "$p"
}
needs_sudo() {
    local path anc
    for path in "$PLUGIN_DIR" "$PLUGIN_DIR/daemon" "$PLUGIN_DIR/backend" \
                "$PLUGIN_DIR/dist" "$PLUGIN_DIR/bin" \
                "$SETTINGS_DIR" "$NATIVE_DIR"; do
        anc="$(nearest_existing "$path")"
        [[ -n "$anc" && -e "$anc" && ! -O "$anc" ]] && return 0
    done
    return 1
}
if needs_sudo; then
    echo "plugin dir is not owned by $(id -un); using sudo"
    AS="sudo"
else
    AS=""
fi
$AS mkdir -p "$PLUGIN_DIR/daemon" "$PLUGIN_DIR/backend" "$PLUGIN_DIR/fixtures" \
    "$PLUGIN_DIR/scripts" "$PLUGIN_DIR/bin"
# A running executable cannot be overwritten (ETXTBSY). Stop the renderer
# before replacing it; the plugin starts the new binary on the next reload.
if [[ "$KEEP_NATIVE" != "1" ]] && {
        pgrep -f '[/]bin/cornerman-overlay' >/dev/null 2>&1 ||
        pgrep -x cornerman-overl >/dev/null 2>&1; }; then
    echo "stopping the native renderer so its binary can be replaced"
    $AS pkill -x cornerman-overl 2>/dev/null || true
    $AS pkill -f '[/]bin/cornerman-overlay' 2>/dev/null || true
    for _ in $(seq 1 20); do
        pgrep -f '[/]bin/cornerman-overlay' >/dev/null 2>&1 ||
            pgrep -x cornerman-overl >/dev/null 2>&1 || break
        sleep 0.1
    done
fi
$AS rm -rf "$PLUGIN_DIR/dist"
$AS cp -r "$REPO/plugin/plugin.json" "$REPO/plugin/package.json" \
       "$REPO/plugin/main.py" "$REPO/plugin/dist" "$PLUGIN_DIR/"
$AS mkdir -p "$PLUGIN_DIR/bin"
$AS cp -f "$REPO/plugin/bin/"cornerman-overlay* "$PLUGIN_DIR/bin/" 2>/dev/null || true

ARCH="$(uname -m)"
case "$ARCH" in
    amd64) ARCH=x86_64 ;;
    arm64) ARCH=aarch64 ;;
esac
SHIPPED="$REPO/plugin/bin/cornerman-overlay-$ARCH"
[[ -f "$SHIPPED" ]] || SHIPPED="$REPO/plugin/bin/cornerman-overlay"
if [[ -f "$SHIPPED" ]]; then
    # The shipped copy in plugin/bin is safe for git to update. The running
    # process uses the settings-dir copy below; install+mv is still atomic.
    $AS mkdir -p "$NATIVE_DIR"
    $AS install -m 755 "$SHIPPED" "$NATIVE_DIR/cornerman-overlay.new"
    $AS mv -f "$NATIVE_DIR/cornerman-overlay.new" \
        "$NATIVE_DIR/cornerman-overlay"
else
    echo "warning: no native overlay binary for $ARCH"
fi
$AS rm -rf "$PLUGIN_DIR/daemon" "$PLUGIN_DIR/backend" "$PLUGIN_DIR/web"
$AS mkdir -p "$PLUGIN_DIR/daemon" "$PLUGIN_DIR/backend"
( cd "$REPO/daemon" && find . -path './tests' -prune -o -name '__pycache__' -prune -o -name '*.py' -type f -print0 ) | \
    while IFS= read -r -d '' f; do
        $AS mkdir -p "$PLUGIN_DIR/daemon/$(dirname "$f")"
        $AS cp "$REPO/daemon/$f" "$PLUGIN_DIR/daemon/$f"
    done
( cd "$REPO/plugin/backend" && find . -name '__pycache__' -prune -o -name '*.py' -type f -print0 ) | \
    while IFS= read -r -d '' f; do
        $AS mkdir -p "$PLUGIN_DIR/backend/$(dirname "$f")"
        $AS cp "$REPO/plugin/backend/$f" "$PLUGIN_DIR/backend/$f"
    done
$AS cp "$REPO/theme.json" "$PLUGIN_DIR/theme.json"
$AS cp "$REPO/fixtures/fake_agent.py" "$PLUGIN_DIR/fixtures/"
$AS cp "$REPO/scripts/tts.py" "$REPO/scripts/setup-voice.sh" "$PLUGIN_DIR/scripts/"
$AS chmod 755 "$PLUGIN_DIR/scripts/setup-voice.sh"
$AS cp "$REPO/uninstall.sh" "$PLUGIN_DIR/uninstall.sh"
$AS chmod 755 "$PLUGIN_DIR/uninstall.sh"
if [[ -n "$AS" ]]; then
    chown_targets=("$PLUGIN_DIR")
    [[ -e "$NATIVE_DIR" ]] && chown_targets+=("$NATIVE_DIR")
    sudo chown -R "$(id -un):$(id -gn)" "${chown_targets[@]}"
fi

# The daemon keeps running across updates (sessions survive plugin reloads), so
# it would otherwise keep serving the old code and 404 the new endpoints.
if [[ "$KEEP_DAEMON" != "1" ]] && pgrep -f '[d]aemon/cornerman\.py' >/dev/null 2>&1; then
    echo "restarting the daemon (its sessions end; CORNERMAN_KEEP_DAEMON=1 skips)"
    pkill -f '[d]aemon/cornerman\.py' 2>/dev/null || $AS pkill -f '[d]aemon/cornerman\.py' 2>/dev/null || true
    for _ in $(seq 1 20); do
        pgrep -f '[d]aemon/cornerman\.py' >/dev/null 2>&1 || break
        sleep 0.1
    done
    if pgrep -f '[d]aemon/cornerman\.py' >/dev/null 2>&1; then
        pkill -KILL -f '[d]aemon/cornerman\.py' 2>/dev/null || $AS pkill -KILL -f '[d]aemon/cornerman\.py' 2>/dev/null || true
    fi
fi

# --- machine-specific daemon env (mic pin, model, venv python) -------------
if [[ ! -f "$ENVFILE" ]]; then
    cat > "$ENVFILE" <<'EOF'
# Read by the Cornerman plugin and passed to the daemon.
# CORNERMAN_SOURCE=alsa_input.usb-Your_Mic_2020-02-20-0000-0000-0000-00.mono-fallback
# CORNERMAN_PYTHON=/home/you/.local/venvs/cornerman/bin/python
# CORNERMAN_STT_MODEL=base.en
# CORNERMAN_LAST_WAV=/tmp/cornerman-last.wav
# CORNERMAN_TTS=1                    # optional default for a headless daemon;
#                                    # normally just use QAM -> Audio -> Speak blocked/error
# CORNERMAN_TTS_LANG=en-us           # engine language (piper/espeak/spd-say)
# CORNERMAN_TTS_VOICE=en_US-lessac-medium  # piper voice file name
# CORNERMAN_YESNO={"my-app": {"yes": "approve", "no": "deny"}}
EOF
    echo "wrote $ENVFILE"
fi
if ! grep -qE '^(CORNERMAN_PYTHON|CORNEMAN_PYTHON)=' "$ENVFILE" 2>/dev/null; then
    echo "CORNERMAN_PYTHON=$PY" >> "$ENVFILE"
fi

# --- TTS engine: available without touching the immutable OS ---------------
# Optional feature: provision the engine now; turn it on in QAM -> Audio.
tts_ready=0
if [[ "$SKIP_TTS" != "1" ]]; then
    echo "tts: provisioning piper-tts and voice"
    if CORNERMAN_PLUGIN_DIR="$PLUGIN_DIR" bash "$REPO/scripts/setup-voice.sh" --tts-only; then
        tts_ready=1
        echo "tts: piper ready; enable in QAM -> Audio -> Speak blocked/error"
    else
        echo "tts: piper setup failed; see scripts/setup-voice.sh"
    fi
fi
if [[ "$SKIP_TTS" != "1" && "$tts_ready" != "1" ]]; then
    if command -v espeak-ng >/dev/null 2>&1 || command -v espeak >/dev/null 2>&1; then
        echo "tts: falling back to the system espeak"
    elif command -v spd-say >/dev/null 2>&1; then
        echo "tts: falling back to the system spd-say"
    else
        echo "tts: no engine; run scripts/setup-voice.sh or install espeak-ng, then rerun"
    fi
fi

echo "plugin:  $PLUGIN_DIR"
echo "daemon:  started by the plugin on load"
echo "  log:   ${DECKY_PLUGIN_SETTINGS_DIR:-$HOME/homebrew/settings/cornerman}/daemon.log (created when the plugin starts it)"
echo "  manual daemon: its stdout goes wherever you redirected it"
sudo systemctl restart plugin_loader 2>/dev/null || echo "restart Decky manually (plugin_loader not found)"
