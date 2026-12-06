#!/usr/bin/env bash
# Provision Cornerman's local Python voice runtime (faster-whisper + Piper TTS).
#
#   scripts/setup-voice.sh              # install STT (faster-whisper) + TTS (piper-tts + voice)
#   scripts/setup-voice.sh --tts-only   # install Piper TTS + voice only
set -euo pipefail

SCRIPT_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
TTS_ONLY=0
for arg in "$@"; do
    case "$arg" in
        --tts-only) TTS_ONLY=1 ;;
        -h|--help)
            sed -n '2,5p;6q' "$SCRIPT_PATH" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "unknown argument: $arg" >&2
            exit 2
            ;;
    esac
done

export HOME="${DECKY_USER_HOME:-$HOME}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_DIR="${CORNERMAN_PLUGIN_DIR:-${DECKY_PLUGIN_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}}"
VENV="${CORNERMAN_VENV:-${CORNEMAN_VENV:-$HOME/.local/venvs/cornerman}}"
VOICES="${CORNERMAN_VOICES:-${CORNEMAN_VOICES:-$HOME/.local/share/cornerman/voices}}"
ENVFILE="${XDG_CONFIG_HOME:-$HOME/.config}/cornerman/env"

step() {
    printf 'STEP: %s\n' "$1"
}

TMP_FILES=()
cleanup() {
    local f
    for f in "${TMP_FILES[@]:-}"; do
        rm -f "$f" 2>/dev/null || true
    done
}
trap cleanup EXIT

step "creating python venv"
if [[ ! -x "$VENV/bin/python" ]]; then
    mkdir -p "$(dirname "$VENV")"
    python3 -m venv "$VENV"
fi
PY="$VENV/bin/python"
[[ -x "$PY" ]] || {
    echo "missing venv python at $PY" >&2
    exit 1
}

if ! "$PY" -m pip --version >/dev/null 2>&1; then
    if ! "$PY" -m ensurepip --upgrade >/dev/null 2>&1; then
        if command -v curl >/dev/null 2>&1; then
            tmp_get_pip="$(mktemp /tmp/cornerman-get-pip-XXXXXX.py)"
            TMP_FILES+=("$tmp_get_pip")
            curl -fsSL https://bootstrap.pypa.io/get-pip.py -o "$tmp_get_pip"
            "$PY" "$tmp_get_pip"
        fi
    fi
fi

step "installing voice packages"
if [[ "$TTS_ONLY" -eq 1 ]]; then
    PKGS=("piper-tts")
else
    PKGS=("faster-whisper" "piper-tts")
fi
if "$PY" -m pip --version >/dev/null 2>&1; then
    "$PY" -m pip install --upgrade "${PKGS[@]}"
elif command -v uv >/dev/null 2>&1; then
    uv pip install --python "$PY" --upgrade "${PKGS[@]}"
else
    echo "neither pip nor uv is available for $PY" >&2
    exit 1
fi

step "downloading piper voice"
mkdir -p "$VOICES"
VOICE_BASE="https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium"
for name in "en_US-lessac-medium.onnx" "en_US-lessac-medium.onnx.json"; do
    dest="$VOICES/$name"
    if [[ ! -s "$dest" ]]; then
        tmp_voice="${dest}.tmp.$$"
        TMP_FILES+=("$tmp_voice")
        curl -fL --retry 2 -o "$tmp_voice" "$VOICE_BASE/$name"
        mv -f "$tmp_voice" "$dest"
    fi
done

step "writing cornerman env"
mkdir -p "$(dirname "$ENVFILE")"
tmp_env="$(mktemp "${ENVFILE}.tmp.XXXXXX")"
TMP_FILES+=("$tmp_env")
if [[ -f "$ENVFILE" ]]; then
    grep -vE '^(CORNERMAN_PYTHON|CORNEMAN_PYTHON|CORNERMAN_TTS_CMD|CORNEMAN_TTS_CMD)=' "$ENVFILE" > "$tmp_env" || true
fi
printf 'CORNERMAN_PYTHON=%s\n' "$PY" >> "$tmp_env"
if [[ -f "$PLUGIN_DIR/scripts/tts.py" ]]; then
    TTS_CMD="$("$PY" -c 'import shlex, sys; print(shlex.quote(sys.argv[1]) + " " + shlex.quote(sys.argv[2]))' "$PY" "$PLUGIN_DIR/scripts/tts.py")"
    printf 'CORNERMAN_TTS_CMD=%s {text}\n' "$TTS_CMD" >> "$tmp_env"
fi
mv -f "$tmp_env" "$ENVFILE"

step "done"
