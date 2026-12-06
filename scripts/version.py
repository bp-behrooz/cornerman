#!/usr/bin/env python3
"""Read, check, or set the one release version.

`plugin/package.json` is authoritative because Decky reads it for store and
update metadata. The daemon's `VERSION`, the plugin backend's
`DAEMON_VERSION`, `plugin/plugin.json`, and the package-lock root version must
match it; `--check` is the gate used by `scripts/check.sh`, `scripts/release.sh`,
and CI.

    python3 scripts/version.py             # print the version
    python3 scripts/version.py --check     # exit 1 on any mismatch
    python3 scripts/version.py --set 0.1.0
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "plugin" / "package.json"
PLUGIN_JSON = ROOT / "plugin" / "plugin.json"
PACKAGE_LOCK = ROOT / "plugin" / "package-lock.json"
PY_CONSTANTS = [
    (ROOT / "daemon" / "cornerman.py", "VERSION"),
    (ROOT / "plugin" / "main.py", "DAEMON_VERSION"),
]
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def version():
    return read_json(PACKAGE)["version"]


def py_version(path, name):
    match = re.search(rf'(?m)^{name} = "([^"]+)"',
                      path.read_text(encoding="utf-8"))
    if not match:
        raise SystemExit(f'{path}: missing {name} = "..."')
    return match.group(1)


def set_py_version(path, name, value):
    text = path.read_text(encoding="utf-8")
    new, count = re.subn(rf'(?m)^{name} = "[^"]+"',
                         f'{name} = "{value}"', text)
    if count != 1:
        raise SystemExit(f"{path}: expected exactly one {name} assignment")
    path.write_text(new, encoding="utf-8")


def lock_version():
    data = read_json(PACKAGE_LOCK)
    root = (data.get("packages") or {}).get("") or {}
    return root.get("version") or data.get("version")


def set_lock_version(value):
    data = read_json(PACKAGE_LOCK)
    data["version"] = value
    data.setdefault("packages", {}).setdefault("", {})["version"] = value
    write_json(PACKAGE_LOCK, data)


def copies():
    """(label, version) for every place the release version is written."""
    found = [
        ("plugin/package.json", version()),
        ("plugin/package-lock.json", lock_version()),
        ("plugin/plugin.json", read_json(PLUGIN_JSON).get("version")),
    ]
    for path, name in PY_CONSTANTS:
        found.append((str(path.relative_to(ROOT)), py_version(path, name)))
    return found


def check():
    expected = version()
    bad = [(label, value) for label, value in copies()
           if value != expected]
    if bad:
        print(f"version: plugin/package.json is {expected}", file=sys.stderr)
        for label, value in bad:
            print(f"version: {label} is {value or 'missing'}", file=sys.stderr)
        print("run: python3 scripts/version.py --set "
              f"{expected}", file=sys.stderr)
        return 1
    print(f"version: {expected} in {len(copies())} files")
    return 0


def set_version(value):
    if not SEMVER.fullmatch(value):
        raise SystemExit(f"not a release version: {value!r} (want X.Y.Z)")
    data = read_json(PACKAGE)
    data["version"] = value
    write_json(PACKAGE, data)

    meta = read_json(PLUGIN_JSON)
    meta["version"] = value
    write_json(PLUGIN_JSON, meta)

    set_lock_version(value)

    for path, name in PY_CONSTANTS:
        set_py_version(path, name, value)
    print(f"version: set {value} in {len(copies())} files")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true",
                       help="exit 1 unless every copy matches")
    group.add_argument("--set", metavar="X.Y.Z",
                       help="write the version to every copy")
    args = parser.parse_args()
    if args.set:
        set_version(args.set)
        return 0
    if args.check:
        return check()
    print(version())
    return 0


if __name__ == "__main__":
    sys.exit(main())