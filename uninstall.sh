#!/bin/sh
# Uninstall Cornerman (plugin, runtime data, voice venv, and overrides).
#
#   curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/uninstall.sh | sh
#   curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/uninstall.sh | sh -s -- --keep-data --restart
#
# Options:
#   --keep-data   Remove only the plugin folder; keep settings, config, voices, and voice venv
#   --restart     Restart Decky (systemctl restart plugin_loader) after uninstalling
#   -h, --help    Show this help message
set -eu

KEEP_DATA=0
DO_RESTART=0

usage() {
    cat <<'EOF'
Uninstall Cornerman (plugin, runtime data, voice venv, and overrides).

  curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/uninstall.sh | sh
  curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/uninstall.sh | sh -s -- --keep-data --restart

Options:
  --keep-data   Remove only the plugin folder; keep settings, config, voices, and voice venv
  --restart     Restart Decky (systemctl restart plugin_loader) after uninstalling
  -h, --help    Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --keep-data)
            KEEP_DATA=1
            shift
            ;;
        --restart)
            DO_RESTART=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown option: $1" >&2
            exit 2
            ;;
    esac
done

if command -v pkill >/dev/null 2>&1; then
    pkill -x cornerman-overl 2>/dev/null || true
    pkill -f '[/]bin/cornerman-overlay' 2>/dev/null || true
    pkill -f '[d]aemon/cornerman\.py' 2>/dev/null || true
    i=0
    while [ "$i" -lt 3 ] && {
        pgrep -x cornerman-overl >/dev/null 2>&1 ||
        pgrep -f '[/]bin/cornerman-overlay' >/dev/null 2>&1 ||
        pgrep -f '[d]aemon/cornerman\.py' >/dev/null 2>&1
    }; do
        sleep 1
        i=$((i + 1))
    done
fi

case "${HOME:-}" in
    /*) ;;
    *)
        echo "error: HOME must be a non-empty absolute path (got '${HOME:-}')" >&2
        exit 1
        ;;
esac

PLUGIN_DIR="${DECKY_PLUGINS:-$HOME/homebrew/plugins}/cornerman"
SETTINGS_DIR="${DECKY_PLUGIN_SETTINGS_DIR:-$HOME/homebrew/settings/cornerman}"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/cornerman"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/cornerman"
VENV_DIR="$HOME/.local/venvs/cornerman"

CURRENT_UID="$(id -u)"

needs_sudo() {
    target="$1"
    parent="$(dirname "$target")"
    if [ "$CURRENT_UID" -eq 0 ]; then
        return 1
    fi
    if [ -e "$target" ]; then
        owner="$(stat -c '%u' "$target" 2>/dev/null || printf '%s' "$CURRENT_UID")"
        if [ "$owner" != "$CURRENT_UID" ]; then
            return 0
        fi
    fi
    if [ -e "$parent" ]; then
        parent_owner="$(stat -c '%u' "$parent" 2>/dev/null || printf '%s' "$CURRENT_UID")"
        if [ "$parent_owner" != "$CURRENT_UID" ]; then
            return 0
        fi
    fi
    return 1
}

remove_dir() {
    dir="$1"
    case "$dir" in
        */cornerman) ;;
        *)
            echo "error: refusing to remove unexpected path: $dir" >&2
            exit 1
            ;;
    esac
    if [ ! -e "$dir" ] && [ ! -L "$dir" ]; then
        return 0
    fi
    if needs_sudo "$dir"; then
        sudo rm -rf "$dir"
    else
        rm -rf "$dir"
    fi
    echo "Removed $dir"
}

PLUGIN_FOUND=0
if [ -e "$PLUGIN_DIR" ] || [ -L "$PLUGIN_DIR" ]; then
    PLUGIN_FOUND=1
fi
remove_dir "$PLUGIN_DIR"

if [ "$KEEP_DATA" -ne 1 ]; then
    remove_dir "$SETTINGS_DIR"
    remove_dir "$CONFIG_DIR"
    remove_dir "$DATA_DIR"
    remove_dir "$VENV_DIR"
fi

if [ "$PLUGIN_FOUND" -eq 0 ]; then
    echo "warning: Cornerman plugin directory not found at $PLUGIN_DIR (if running under sudo, try without sudo or pass HOME=/home/<user>)" >&2
fi

if [ "$DO_RESTART" -eq 1 ]; then
    echo "Restarting Decky (plugin_loader)..."
    if command -v systemctl >/dev/null 2>&1; then
        if [ "$CURRENT_UID" -eq 0 ]; then
            systemctl restart plugin_loader
        else
            sudo systemctl restart plugin_loader
        fi
    else
        echo "warning: systemctl not found; please restart Decky Loader manually." >&2
    fi
else
    echo "Uninstalled Cornerman."
    echo "Restart Decky Loader to complete removal:"
    echo "  sudo systemctl restart plugin_loader"
fi
