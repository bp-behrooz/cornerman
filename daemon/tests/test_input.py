"""Controller input unit tests: HID report parsing and the preview gate.

    python3 -m unittest discover -s daemon/tests
"""
import struct
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import daemon.input as cm  # noqa: E402


class FakeSession:
    name = "oc"

    def __init__(self):
        self.master = object()   # a live pty
        self.scrolls = []
        self.writes = []

    def broadcast_scroll(self, delta):
        self.scrolls.append(delta)

    def write(self, text, enter=True):
        self.writes.append((text, enter))


class FakeSessions:
    def __init__(self, session):
        self.session = session

    def get(self, name):
        return self.session if name == self.session.name else None


class FakeVoice:
    def __init__(self, focused="oc"):
        self._focused = focused

    def focused(self):
        return self._focused


class StickInputCase(unittest.TestCase):
    def setUp(self):
        self.session = FakeSession()
        self.voice = FakeVoice()
        self.input = cm.StickInput(FakeSessions(self.session), self.voice)
        self.input.status()   # the QAM polls this while it is open

    def deck_report(self, value, l3=False):
        rep = bytearray(64)
        rep[0], rep[1], rep[2] = 0x01, 0x00, 0x09
        if l3:
            rep[10] |= 1 << 6
        struct.pack_into("<h", rep, 54, value)
        self.input._fds[7] = ("/dev/hidraw0", "Steam Deck Controller",
                              "deck", None)
        self.input._hid_report(7, bytes(rep))

    def ibex_report(self, value, l3=False, rid=0x42, size=54):
        rep = bytearray(size)
        rep[0] = rid
        if l3:
            rep[3] |= 1 << 7
        struct.pack_into("<h", rep, 16, value)
        self.input._fds[9] = ("/dev/hidraw4", "Steam Controller Puck",
                              "deck", None)
        self.input._hid_report(9, bytes(rep))


class DeckReport(StickInputCase):
    def test_right_stick_is_inverted_into_evdev_convention(self):
        self.deck_report(20000)
        self.assertAlmostEqual(self.input._ry, -20000 / 32768.0)
        self.assertEqual(self.input.status()["source"], "deck-hid")
        self.assertTrue(self.input.status()["active"])

    def test_left_stick_click_is_the_arrow_modifier(self):
        self.deck_report(0, l3=True)
        self.assertTrue(self.input._l3)
        self.deck_report(0, l3=False)
        self.assertFalse(self.input._l3)

    def test_other_reports_are_ignored(self):
        rep = bytearray(64)
        rep[0], rep[1], rep[2] = 0x01, 0x00, 0x04   # battery, not input
        self.input._fds[7] = ("/dev/hidraw0", "Steam Deck Controller",
                              "deck", None)
        self.input._hid_report(7, bytes(rep))
        self.assertEqual(self.input.status()["events"], 0)


class IbexReport(StickInputCase):
    """Steam Controller (2026) frames from hid-steam.c (puck pid 0x1304)."""

    def test_right_stick_and_l3_parse(self):
        self.ibex_report(20000, l3=True)
        self.assertAlmostEqual(self.input._ry, -20000 / 32768.0)
        self.assertTrue(self.input._l3)
        self.assertEqual(self.input.status()["source"], "ibex-hid")
        self.assertTrue(self.input.status()["active"])

    def test_short_input2_frame_uses_the_same_offsets(self):
        self.ibex_report(-12000, rid=0x45, size=46)
        self.assertAlmostEqual(self.input._ry, 12000 / 32768.0)
        self.assertEqual(self.input.status()["source"], "ibex-hid")

    def test_truncated_report_is_ignored(self):
        self.ibex_report(20000, size=40)
        self.assertEqual(self.input.status()["events"], 0)
        self.assertEqual(self.input._ry, 0.0)


class EvdevReport(StickInputCase):
    def test_abs_ry_normalizes_to_evdev_range(self):
        self.input._fds[6] = ("/dev/input/event3", "pad", "evdev",
                              (-32768, 32767))
        self.input._event(6, cm.EV_ABS, cm.ABS_RY, -32768)
        self.assertAlmostEqual(self.input._ry, -1.0)
        self.input._event(6, cm.EV_KEY, cm.BTN_THUMBL, 1)
        self.assertTrue(self.input._l3)


class PreviewGate(StickInputCase):
    def test_stick_scrolls_only_the_focused_preview(self):
        self.input._ry = -1.0
        self.input._ry_at = time.monotonic()
        self.input._tick(0.2)
        self.assertTrue(self.session.scrolls)
        self.assertGreater(self.session.scrolls[0], 0,
                           "stick up scrolls into history")

    def test_no_preview_does_nothing(self):
        self.voice._focused = None
        self.input._ry = -1.0
        self.input._ry_at = time.monotonic()
        self.input._tick(0.2)
        self.assertEqual(self.session.scrolls, [])
        self.assertEqual(self.session.writes, [])

    def test_stopped_session_does_nothing(self):
        self.session.master = None
        self.input._ry = -1.0
        self.input._ry_at = time.monotonic()
        self.input._tick(0.2)
        self.assertEqual(self.session.scrolls, [])

    def test_a_closed_qam_stops_the_stick(self):
        # /input/status is the QAM heartbeat; no poll for 6 s means it closed.
        self.input._status_at = time.monotonic() - 10
        self.input._ry = -1.0
        self.input._ry_at = time.monotonic()
        self.input._tick(0.2)
        self.assertEqual(self.session.scrolls, [])
        self.assertEqual(self.session.writes, [])

    def test_l3_turns_the_stick_into_arrows(self):
        self.input._l3 = True
        self.input._ry = -1.0
        self.input._ry_at = time.monotonic()
        self.input._tick(0.05)
        self.assertEqual(self.session.writes, [("\x1b[A", False)])
        self.assertEqual(self.session.scrolls, [],
                         "the modifier suppresses scrolling")


if __name__ == "__main__":
    unittest.main()