"""The portability probe runs read-only and emits parseable JSON."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCTOR = ROOT / "scripts" / "doctor.py"


class Doctor(unittest.TestCase):
    def test_json_report(self):
        out = subprocess.run([sys.executable, str(DOCTOR), "--json"],
                             capture_output=True, text=True, timeout=10, check=True)
        data = json.loads(out.stdout)
        self.assertIn("python", data)
        self.assertIn("runtime", data)
        self.assertIn("commands", data)
        self.assertIn("daemon", data)
        self.assertIn("env_file", data)
        self.assertIn("pactl", data["commands"])

    def test_schemeless_cornerman_url_does_not_crash(self):
        import os
        env = {**os.environ, "CORNERMAN_URL": "127.0.0.1:8734"}
        out = subprocess.run([sys.executable, str(DOCTOR), "--json"],
                             env=env, capture_output=True, text=True,
                             timeout=10, check=True)
        data = json.loads(out.stdout)
        self.assertIn("error", data["daemon"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
