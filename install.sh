#!/bin/sh
# Install or update Cornerman from GitHub Releases.
#
#   curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/install.sh | sh
#   curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/install.sh | sh -s -- --voice --restart
#
# Options:
#   --version vX.Y.Z   Install a specific release tag (default: latest)
#   --voice            Run scripts/setup-voice.sh after installing
#   --restart          Restart Decky (systemctl restart plugin_loader) after installing
#   -h, --help         Show this help message
set -eu

REPO="bp-behrooz/cornerman"
VERSION=""
WITH_VOICE=0
DO_RESTART=0

usage() {
    cat <<'EOF'
Install or update Cornerman from GitHub Releases.

  curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/install.sh | sh
  curl -fsSL https://raw.githubusercontent.com/bp-behrooz/cornerman/main/install.sh | sh -s -- --voice --restart

Options:
  --version vX.Y.Z   Install a specific release tag (default: latest)
  --voice            Run scripts/setup-voice.sh after installing
  --restart          Restart Decky (systemctl restart plugin_loader) after installing
  -h, --help         Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --version)
            if [ "$#" -lt 2 ] || [ -z "$2" ]; then
                echo "error: --version requires a tag (e.g. v0.1.0)" >&2
                exit 2
            fi
            VERSION="$2"
            shift 2
            ;;
        --voice)
            WITH_VOICE=1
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

OS="$(uname -s 2>/dev/null || echo unknown)"
ARCH="$(uname -m 2>/dev/null || echo unknown)"
if [ "$OS" != "Linux" ]; then
    echo "error: Cornerman is Linux-only (detected OS: $OS)" >&2
    exit 1
fi
case "$ARCH" in
    x86_64|amd64|aarch64|arm64) ;;
    *)
        echo "error: Cornerman supports Linux x86_64 and aarch64/ARM64 only (detected arch: $ARCH)" >&2
        exit 1
        ;;
esac

for cmd in curl sha256sum; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "error: required command not found: $cmd" >&2
        exit 1
    fi
done

if [ -n "$VERSION" ]; then
    case "$VERSION" in
        v*) TAG="$VERSION" ;;
        *) TAG="v$VERSION" ;;
    esac
    API_URL="https://api.github.com/repos/$REPO/releases/tags/$TAG"
else
    API_URL="https://api.github.com/repos/$REPO/releases/latest"
fi

TMPDIR="$(mktemp -d)"
cleanup() {
    rm -rf "$TMPDIR"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "Fetching release metadata from $API_URL..."
RELEASE_JSON="$TMPDIR/release.json"
curl -fsSL \
    -H "Accept: application/vnd.github+json" \
    "$API_URL" \
    -o "$RELEASE_JSON"

URLS="$(sed -n 's/.*"browser_download_url":[[:space:]]*"\([^"]*\)".*/\1/p' "$RELEASE_JSON")"
ZIP_URL="$(printf '%s\n' "$URLS" | grep -E '/cornerman-[^/]+\.zip$' | head -n 1 || true)"
SHA_URL="$(printf '%s\n' "$URLS" | grep -E '/cornerman-[^/]+\.zip\.sha256$' | head -n 1 || true)"

if [ -z "$ZIP_URL" ] || [ -z "$SHA_URL" ]; then
    echo "error: could not find cornerman-<version>.zip and .sha256 in release assets" >&2
    exit 1
fi

ZIP_NAME="${ZIP_URL##*/}"
SHA_NAME="${SHA_URL##*/}"

echo "Downloading $ZIP_NAME..."
curl -fsSL "$ZIP_URL" -o "$TMPDIR/$ZIP_NAME"
curl -fsSL "$SHA_URL" -o "$TMPDIR/$SHA_NAME"

echo "Verifying checksum..."
(cd "$TMPDIR" && sha256sum -c "$SHA_NAME")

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

PLUGINS_DIR="${DECKY_PLUGINS:-$HOME/homebrew/plugins}"
TARGET_DIR="$PLUGINS_DIR/cornerman"

NEED_SUDO=0
CURRENT_UID="$(id -u)"
if [ -e "$TARGET_DIR" ]; then
    if [ "$(stat -c '%u' "$TARGET_DIR" 2>/dev/null || printf '%s' "$CURRENT_UID")" != "$CURRENT_UID" ]; then
        NEED_SUDO=1
    fi
elif [ -e "$PLUGINS_DIR" ]; then
    if [ "$(stat -c '%u' "$PLUGINS_DIR" 2>/dev/null || printf '%s' "$CURRENT_UID")" != "$CURRENT_UID" ]; then
        NEED_SUDO=1
    fi
fi

run_priv() {
    if [ "$NEED_SUDO" -eq 1 ]; then
        sudo "$@"
    else
        "$@"
    fi
}

STAGE_DIR="$TMPDIR/stage"
mkdir -p "$STAGE_DIR"
echo "Extracting to $TARGET_DIR..."
if command -v unzip >/dev/null 2>&1; then
    unzip -o -q "$TMPDIR/$ZIP_NAME" -d "$STAGE_DIR"
elif command -v python3 >/dev/null 2>&1; then
    python3 -m zipfile -e "$TMPDIR/$ZIP_NAME" "$STAGE_DIR"
else
    echo "error: unzip or python3 is required to extract $ZIP_NAME" >&2
    exit 1
fi
if [ ! -d "$STAGE_DIR/cornerman" ]; then
    echo "error: unexpected archive layout (missing cornerman/ directory)" >&2
    exit 1
fi

run_priv mkdir -p "$PLUGINS_DIR"
if [ -e "$TARGET_DIR" ] || [ -L "$TARGET_DIR" ]; then
    run_priv rm -rf "$TARGET_DIR"
fi
run_priv mv "$STAGE_DIR/cornerman" "$TARGET_DIR"

if [ -d "$TARGET_DIR/bin" ]; then
    run_priv chmod 755 "$TARGET_DIR/bin/"* 2>/dev/null || true
fi
if [ -f "$TARGET_DIR/scripts/setup-voice.sh" ]; then
    run_priv chmod 755 "$TARGET_DIR/scripts/setup-voice.sh"
fi
if [ -f "$TARGET_DIR/uninstall.sh" ]; then
    run_priv chmod 755 "$TARGET_DIR/uninstall.sh"
fi

if [ "$WITH_VOICE" -eq 1 ]; then
    if [ -f "$TARGET_DIR/scripts/setup-voice.sh" ]; then
        echo "Setting up local voice runtime..."
        bash "$TARGET_DIR/scripts/setup-voice.sh" || \
            echo "warning: voice setup failed; continuing installation" >&2
    else
        echo "warning: $TARGET_DIR/scripts/setup-voice.sh not found; skipping voice setup" >&2
    fi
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
    echo "Installed Cornerman to $TARGET_DIR"
    echo "Restart Decky Loader to load the updated plugin:"
    echo "  sudo systemctl restart plugin_loader"
fi
