"""One source of truth for the terminal palette.

theme.json is parsed by the daemon (OSC replies) and the native renderer
(include_str!). This test fails when one consumer still carries a private copy.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import daemon.core.theme as cm  # noqa: E402


def colors(spec):
    return [spec["fg"], spec["bg"], spec["cursor"], *spec["ansi"]]


class ThemeSourceTest(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads((ROOT / "theme.json").read_text(encoding="utf-8"))

    def test_file_exposes_both_complete_schemes(self):
        self.assertEqual(set(self.spec) - {"comment"}, {"dark", "light"})
        for name in ("dark", "light"):
            self.assertEqual(len(self.spec[name]["ansi"]), 16, name)
            for value in colors(self.spec[name]):
                self.assertRegex(value, r"^#[0-9a-fA-F]{6}$")

    def test_daemon_uses_theme_json(self):
        def rgb(value):
            return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))

        for name, scheme in (("dark", cm.DARK_SCHEME),
                             ("light", cm.LIGHT_SCHEME)):
            fg, bg, cursor, ansi = scheme
            spec = self.spec[name]
            self.assertEqual(fg, rgb(spec["fg"]), name)
            self.assertEqual(bg, rgb(spec["bg"]), name)
            self.assertEqual(cursor, rgb(spec["cursor"]), name)
            self.assertEqual(ansi, tuple(rgb(c) for c in spec["ansi"]), name)

    def test_native_reads_theme_json(self):
        source = (ROOT / "native" / "src" / "term.rs").read_text(
            encoding="utf-8")
        self.assertIn('include_str!("../../theme.json")', source)
        for value in colors(self.spec["dark"]) + colors(self.spec["light"]):
            packed = ", ".join(
                f"0x{value[i:i + 2]}" for i in (1, 3, 5))
            self.assertNotIn(packed, source.lower(),
                             f"{value} is hardcoded in native/src/term.rs")


if __name__ == "__main__":
    unittest.main()