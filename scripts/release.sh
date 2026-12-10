#!/usr/bin/env bash
# One command from a clean checkout to an installable Decky zip.
#
#   scripts/release.sh                 # check, build, package, verify
#   scripts/release.sh --check         # pre-push gate only (clean tree + quick tests)
#   scripts/release.sh --quick         # release, but skip Playwright/native e2e
#   scripts/release.sh --host-only     # build only this machine's native arch
#   scripts/release.sh --skip-checks   # package without re-running check.sh
#   scripts/release.sh --prebuilt-native # use existing plugin/bin binaries
#   scripts/release.sh --out /tmp/c.zip
#   scripts/release.sh --allow-dirty   # build a local test artifact anyway
#
# Artifacts go to dist/ (gitignored) and are named cornerman-<version>.zip.
set -euo pipefail

SCRIPT_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
REPO="$(cd "$(dirname "$SCRIPT_PATH")/.." && pwd)"
cd "$REPO"
# rustup installs here and non-login shells often do not have it on PATH.
export PATH="$HOME/.cargo/bin:$PATH"

CHECK_ONLY=0
QUICK=0
HOST_ONLY=0
SKIP_CHECKS=0
PREBUILT_NATIVE=0
ALLOW_DIRTY=0
OUT=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --check) CHECK_ONLY=1; shift ;;
        --quick) QUICK=1; shift ;;
        --host-only) HOST_ONLY=1; shift ;;
        --skip-checks) SKIP_CHECKS=1; shift ;;
        --prebuilt-native) PREBUILT_NATIVE=1; shift ;;
        --allow-dirty) ALLOW_DIRTY=1; shift ;;
        --out)
            [[ $# -ge 2 ]] || { echo "--out needs a path" >&2; exit 2; }
            OUT="$2"; shift 2 ;;
        -h|--help)
            sed -n '2,13p;14q' "$SCRIPT_PATH" | sed 's/^# \{0,1\}//'
            exit 0 ;;
        *)
            echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

VERSION="$(python3 scripts/version.py)"

if [[ "$ALLOW_DIRTY" -ne 1 && -n "$(git status --porcelain)" ]]; then
    echo "error: working tree is dirty; commit first or pass --allow-dirty" >&2
    git status --short >&2
    exit 1
fi

# Version mismatch must fail before anything is built.
python3 scripts/version.py --check

if [[ "$CHECK_ONLY" -eq 1 ]]; then
    scripts/check.sh --quick
    echo "release check: ok ($VERSION)"
    exit 0
fi

if [[ "$SKIP_CHECKS" -ne 1 ]]; then
    if [[ "$QUICK" -eq 1 ]]; then
        scripts/check.sh --quick
    else
        scripts/check.sh
    fi
fi

echo
echo "== plugin frontend (embeds the git SHA)"
( cd plugin && node build.mjs )

echo
echo "== native binaries"
if [[ "$PREBUILT_NATIVE" -eq 1 ]]; then
    for arch in x86_64 aarch64; do
        bin="plugin/bin/cornerman-overlay-$arch"
        [[ -s "$bin" ]] || {
            echo "error: missing prebuilt native binary: $bin" >&2
            exit 1
        }
    done
    echo "using prebuilt native binaries in plugin/bin"
elif [[ "$HOST_ONLY" -eq 1 ]]; then
    scripts/build-native.sh --host-only
else
    scripts/build-native.sh
fi

HOST_ARCH=""
if [[ "$HOST_ONLY" -eq 1 ]]; then
    case "$(uname -m)" in
        x86_64|amd64) HOST_ARCH="x86_64" ;;
        aarch64|arm64) HOST_ARCH="aarch64" ;;
        *) HOST_ARCH="$(uname -m)" ;;
    esac
fi

OUT="${OUT:-dist/cornerman-$VERSION.zip}"
mkdir -p "$(dirname "$OUT")"
echo
echo "== package"
if [[ "$HOST_ONLY" -eq 1 ]]; then
    python3 scripts/package.py --allow-missing-native "$OUT"
else
    python3 scripts/package.py "$OUT"
fi

SHA="$(git rev-parse --short HEAD)"
echo
echo "== verify $OUT"
python3 - "$OUT" "$VERSION" "$SHA" "$HOST_ONLY" "$HOST_ARCH" <<'PY'
import json
import sys
import zipfile

path, version, sha, host_only, host_arch = sys.argv[1:6]
arches = (host_arch,) if host_only == "1" else ("x86_64", "aarch64")
required = {
    "cornerman/plugin.json",
    "cornerman/package.json",
    "cornerman/main.py",
    "cornerman/dist/index.js",
    *(f"cornerman/bin/cornerman-overlay-{arch}" for arch in arches),
    "cornerman/daemon/cornerman.py",
    "cornerman/daemon/osc7501/parser.py",
    "cornerman/daemon/rex/rex_manager.py",
    "cornerman/daemon/http/handler.py",
    "cornerman/backend/config_store.py",
    "cornerman/backend/daemon_manager.py",
    "cornerman/theme.json",
    "cornerman/fixtures/fake_agent.py",
    "cornerman/scripts/tts.py",
    "cornerman/scripts/setup-voice.sh",
    "cornerman/uninstall.sh",
    "cornerman/README.md",
    "cornerman/LICENSE",
}

def fail(message):
    raise SystemExit(f"verify: {message}")

with zipfile.ZipFile(path) as z:
    names = set(z.namelist())
    missing = required - names
    if missing:
        fail("missing " + ", ".join(sorted(missing)))
    outside = [n for n in names if not n.startswith("cornerman/")]
    if outside:
        fail("entries outside cornerman/: " + ", ".join(outside))
    junk = [n for n in names if "__pycache__" in n or n.endswith(".pyc")]
    if junk:
        fail("build junk: " + ", ".join(junk))

    meta = json.loads(z.read("cornerman/plugin.json"))
    if meta.get("version") != version:
        fail(f"plugin.json version {meta.get('version')!r} != {version}")
    package = json.loads(z.read("cornerman/package.json"))
    if package.get("version") != version:
        fail(f"package.json version {package.get('version')!r} != {version}")
    expected_repo = "https://github.com/bp-behrooz/cornerman"
    if package.get("repository") != expected_repo:
        fail(f"package.json repository {package.get('repository')!r} != {expected_repo!r}")

    if f'VERSION = "{version}"' not in z.read(
            "cornerman/daemon/cornerman.py").decode():
        fail("daemon VERSION mismatch")
    if f'DAEMON_VERSION = "{version}"' not in z.read(
            "cornerman/main.py").decode():
        fail("plugin DAEMON_VERSION mismatch")

    dist = z.read("cornerman/dist/index.js").decode()
    if sha not in dist:
        fail(f"frontend does not embed git SHA {sha}")

    expected_machine = {"x86_64": 62, "aarch64": 183}
    for arch in arches:
        data = z.read(f"cornerman/bin/cornerman-overlay-{arch}")
        if data[:4] != b"\x7fELF":
            fail(f"native {arch} binary is not an ELF executable")
        if arch in expected_machine and len(data) >= 20:
            e_machine = int.from_bytes(data[18:20], "little")
            if e_machine != expected_machine[arch]:
                fail(f"native {arch} ELF e_machine={e_machine} != {expected_machine[arch]}")

    theme = json.loads(z.read("cornerman/theme.json"))
    if set(theme) - {"comment"} != {"dark", "light"}:
        fail("theme.json is incomplete")

print(f"verify: ok ({version}, {sha}, {len(names)} files)")
PY

echo
echo "release: $OUT ($VERSION, $SHA)"