#!/usr/bin/env bash
# Build the portable native overlay and place it where the plugin expects it.
#
#   scripts/build-native.sh              # both x86_64 and aarch64 (default)
#   scripts/build-native.sh --host-only  # only this machine's architecture
#
# Rust builds the renderer; Zig (via cargo-zigbuild) is only the cross-linker
# and libc sysroot that pins the glibc symbol floor (2.31) and targets aarch64.
# See docs/dev/native.md#why-rust-and-zig in the repo root. Both arches are built by
# default: a release zip contains both binaries, and silently leaving one stale
# would ship a mismatched overlay. If the cross toolchain is missing this exits
# with an error instead of quietly building half a release; pass --host-only
# when you explicitly want just the host binary.
set -euo pipefail

SCRIPT_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
REPO="$(cd "$(dirname "$SCRIPT_PATH")/.." && pwd)"
cd "$REPO/native"
export PATH="$HOME/.cargo/bin:$PATH"

HOST_ONLY=0
for arg in "$@"; do
    case "$arg" in
        --host-only) HOST_ONLY=1 ;;
        -h|--help)
            sed -n '2,13p;14q' "$SCRIPT_PATH" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "unknown argument: $arg" >&2
            exit 2
            ;;
    esac
done

host_arch() {
    case "$(uname -m)" in
        x86_64|amd64) echo x86_64 ;;
        aarch64|arm64) echo aarch64 ;;
        *) uname -m ;;
    esac
}

mkdir -p "$REPO/plugin/bin"

ARCHES=()
if [[ "$HOST_ONLY" -eq 1 ]]; then
    echo "building for this host only (--host-only)" >&2
    cargo build --release
    arch="$(host_arch)"
    install -m 755 target/release/cornerman-overlay \
        "$REPO/plugin/bin/cornerman-overlay-$arch"
    ARCHES=("$arch")
elif command -v cargo-zigbuild >/dev/null 2>&1 && command -v zig >/dev/null 2>&1; then
    if command -v rustup >/dev/null 2>&1; then
        installed="$(rustup target list --installed)"
        for rust_target in x86_64-unknown-linux-gnu aarch64-unknown-linux-gnu; do
            grep -qx "$rust_target" <<<"$installed" || rustup target add "$rust_target"
        done
    fi
    for target in x86_64-unknown-linux-gnu.2.31 aarch64-unknown-linux-gnu.2.31; do
        cargo zigbuild --release --target "$target"
    done
    install -m 755 target/x86_64-unknown-linux-gnu/release/cornerman-overlay \
        "$REPO/plugin/bin/cornerman-overlay-x86_64"
    install -m 755 target/aarch64-unknown-linux-gnu/release/cornerman-overlay \
        "$REPO/plugin/bin/cornerman-overlay-aarch64"
    ARCHES=(x86_64 aarch64)
else
    echo "error: zig and/or cargo-zigbuild not found." >&2
    echo "Install them (zig + cargo install cargo-zigbuild) to build both" >&2
    echo "architectures, or pass --host-only to build just this machine." >&2
    exit 1
fi

for arch in "${ARCHES[@]}"; do
    [[ -s "$REPO/plugin/bin/cornerman-overlay-$arch" ]] || {
        echo "error: cornerman-overlay-$arch was not produced" >&2
        exit 1
    }
    printf '%-8s %s\n' "$arch" \
        "$(stat -c '%s bytes, %y' "$REPO/plugin/bin/cornerman-overlay-$arch")"
done
echo "wrote $REPO/plugin/bin/cornerman-overlay-{${ARCHES[*]// /,}}"