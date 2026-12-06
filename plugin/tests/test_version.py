"""P1: one release version, guarded before anything is built."""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION = ROOT / "scripts" / "version.py"


class VersionSourceTest(unittest.TestCase):
    def test_package_json_is_a_release_version(self):
        data = json.loads((ROOT / "plugin" / "package.json").read_text())
        self.assertRegex(data["version"], r"^\d+\.\d+\.\d+$")

    def test_every_copy_matches(self):
        result = subprocess.run(
            [sys.executable, str(VERSION), "--check"],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("version:", result.stdout)

    def test_version_constants_are_single_assignments(self):
        for path, name in (
                (ROOT / "daemon" / "cornerman.py", "VERSION"),
                (ROOT / "plugin" / "main.py", "DAEMON_VERSION")):
            text = path.read_text()
            matches = re.findall(rf'(?m)^{name} = "([^"]+)"', text)
            self.assertEqual(len(matches), 1, f"{path.name}:{name}")


if __name__ == "__main__":
    unittest.main()