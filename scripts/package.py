#!/usr/bin/env python3
"""Build a Decky-installable zip.

    python3 scripts/package.py [--allow-missing-native] [out.zip]

Layout:

    cornerman/plugin.json
    cornerman/main.py, package.json
    cornerman/backend/*.py                      # plugin backend modules
    cornerman/dist/index.js
    cornerman/bin/cornerman-overlay-{x86_64,aarch64}
    cornerman/daemon/...                        # daemon package + subpackages
    cornerman/theme.json                        # daemon terminal palette
"""
import argparse
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugin"

ENTRIES = [
    (PLUGIN / "plugin.json", "plugin.json"),
    (PLUGIN / "package.json", "package.json"),
    (PLUGIN / "main.py", "main.py"),
    (PLUGIN / "dist/index.js", "dist/index.js"),
    (PLUGIN / "bin" / "cornerman-overlay-x86_64",
     "bin/cornerman-overlay-x86_64"),
    (PLUGIN / "bin" / "cornerman-overlay-aarch64",
     "bin/cornerman-overlay-aarch64"),
    (ROOT / "theme.json", "theme.json"),
    (ROOT / "fixtures" / "fake_agent.py", "fixtures/fake_agent.py"),
    (ROOT / "scripts" / "tts.py", "scripts/tts.py"),
    (ROOT / "scripts" / "setup-voice.sh", "scripts/setup-voice.sh"),
    (ROOT / "uninstall.sh", "uninstall.sh"),
    (ROOT / "README.md", "README.md"),
    (ROOT / "LICENSE", "LICENSE"),
]


def _package_tree(root_dir, arc_prefix, exclude_parts=()):
    if not root_dir.is_dir():
        raise SystemExit(f"missing package directory: {root_dir}")
    files = []
    for path in sorted(root_dir.rglob("*.py")):
        rel = path.relative_to(root_dir)
        if "__pycache__" in rel.parts or any(p in rel.parts for p in exclude_parts):
            continue
        files.append((path, f"{arc_prefix}/{rel.as_posix()}"))
    if not files:
        raise SystemExit(f"no .py files found in: {root_dir}")
    return files


def build(out=None, name="cornerman", allow_missing_native=False):
    if not (PLUGIN / "dist" / "index.js").exists():
        subprocess.run(["node", "build.mjs"], cwd=PLUGIN, check=True)
    selected = []
    missing = []
    entries = list(ENTRIES)
    entries.extend(_package_tree(ROOT / "daemon", "daemon", exclude_parts=("tests",)))
    entries.extend(_package_tree(PLUGIN / "backend", "backend"))
    for src, arc in entries:
        if src.exists():
            selected.append((src, arc))
        elif allow_missing_native and arc.startswith("bin/cornerman-overlay-"):
            continue
        else:
            missing.append(str(src))
    if missing:
        raise SystemExit(f"missing: {', '.join(missing)}")
    out = Path(out or ROOT / f"{name}.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for src, arc in selected:
            z.write(src, f"{name}/{arc}")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build a Decky-installable zip.")
    parser.add_argument(
        "--allow-missing-native",
        action="store_true",
        help="skip missing native binaries (used in source-only tests/CI)",
    )
    parser.add_argument("out", nargs="?", default=None)
    args = parser.parse_args()
    print(build(args.out, allow_missing_native=args.allow_missing_native))
