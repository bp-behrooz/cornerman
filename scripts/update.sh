#!/usr/bin/env bash
# Pull and install without ETXTBSY on the native renderer.
#
#   scripts/update.sh                 # pull the current branch, then install
#   scripts/update.sh origin main     # explicit git pull args
#
# A tracked executable cannot be replaced while it is running. Stop Decky's
# loader (which owns the renderer) before git touches plugin/bin, then let
# install.sh copy and restart everything.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

AS=""
LOADER_STOPPED=0
restart_loader_on_exit() {
    if [[ "$LOADER_STOPPED" -eq 1 ]]; then
        echo "restoring Decky's plugin loader after failure" >&2
        if [[ -n "$AS" ]]; then
            sudo systemctl start plugin_loader 2>/dev/null || true
        else
            systemctl start plugin_loader 2>/dev/null || true
        fi
    fi
}
trap restart_loader_on_exit EXIT

if ! systemctl is-active --quiet plugin_loader 2>/dev/null; then
    AS=""
elif systemctl stop plugin_loader 2>/dev/null; then
    LOADER_STOPPED=1
    echo "stopped Decky's plugin loader for the update"
else
    AS="sudo"
    echo "stopping Decky's plugin loader (sudo)"
    sudo systemctl stop plugin_loader
    LOADER_STOPPED=1
fi

# The loader is the normal owner, but a manually-started renderer must also go.
pkill -x cornerman-overl 2>/dev/null || true
pkill -f '[/]bin/cornerman-overlay' 2>/dev/null || true
for _ in $(seq 1 10); do
    pgrep -x cornerman-overl >/dev/null 2>&1 ||
        pgrep -f '[/]bin/cornerman-overlay' >/dev/null 2>&1 || break
    sleep 0.1
done
if [[ -n "$AS" ]] && {
    pgrep -x cornerman-overl >/dev/null 2>&1 ||
    pgrep -f '[/]bin/cornerman-overlay' >/dev/null 2>&1
}; then
    $AS pkill -x cornerman-overl 2>/dev/null || true
    $AS pkill -f '[/]bin/cornerman-overlay' 2>/dev/null || true
    for _ in $(seq 1 10); do
        pgrep -x cornerman-overl >/dev/null 2>&1 ||
            pgrep -f '[/]bin/cornerman-overlay' >/dev/null 2>&1 || break
        sleep 0.1
    done
fi

git pull "$@"
exec "$REPO/scripts/install.sh"
