#!/usr/bin/env bash
# Run every test the repo documents, in dependency order.
#
#   scripts/check.sh           # everything (needs Playwright + Xvfb + fonts)
#   scripts/check.sh --quick   # daemon/plugin/native unit tests only
#
# The full run is the gate before a release. The quick run is what
# `scripts/release.sh --check` and a pre-push hook can afford.
set -euo pipefail

SCRIPT_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
REPO="$(cd "$(dirname "$SCRIPT_PATH")/.." && pwd)"
cd "$REPO"
export PATH="$HOME/.cargo/bin:$PATH"

QUICK=0
for arg in "$@"; do
    case "$arg" in
        --quick) QUICK=1 ;;
        -h|--help)
            sed -n '2,8p;9q' "$SCRIPT_PATH" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "unknown argument: $arg" >&2
            exit 2
            ;;
    esac
done

CARGO="${CARGO:-$(command -v cargo || true)}"
if [[ -n "$CARGO" && "$CARGO" != /* ]]; then
    if resolved="$(command -v "$CARGO" 2>/dev/null)"; then
        CARGO="$resolved"
    elif [[ -e "$CARGO" ]]; then
        CARGO="$(cd "$(dirname "$CARGO")" && pwd)/$(basename "$CARGO")"
    fi
fi
[[ -n "$CARGO" && -x "$CARGO" ]] || CARGO="$HOME/.cargo/bin/cargo"
[[ -x "$CARGO" ]] || {
    echo "error: cargo not found (set CARGO or install Rust)" >&2
    exit 1
}

step() {
    echo
    echo "== $*"
}

step "version consistency"
python3 scripts/version.py --check

step "daemon unittest"
python3 -m unittest discover -s daemon/tests

step "plugin unittest"
python3 -m unittest discover -s plugin/tests

step "native cargo test"
( cd native && "$CARGO" test )

if [[ "$QUICK" -eq 1 ]]; then
    echo
    echo "check: quick suite ok"
    exit 0
fi

step "plugin overlay/QAM (Playwright)"
node plugin/tests/test_overlay.mjs

step "native end-to-end"
python3 native/tests/e2e.py

echo
echo "check: full suite ok"