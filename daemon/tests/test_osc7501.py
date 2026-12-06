"""L1 tests for the OSC 7501 core. Runs on a bare image: python3 -m unittest discover -s daemon/tests"""

import base64
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from daemon.osc7501 import Parser, RecordStore  # noqa: E402

parse_body = Parser.parse_body

PREFIX = b"\x1b]7501;"
ST = b"\x1b\\"


def b64(s: str) -> bytes:
    return base64.b64encode(s.encode()).decode().encode()


def report(*pairs: str, terminator: bytes = ST) -> bytes:
    return PREFIX + ":".join(pairs).encode() + terminator


class TestParser(unittest.TestCase):
    def test_every_split_point(self):
        seq = report("state=blocked", "kind=permission", "app=terraform",
                     "msg=" + b64("Apply 3 to add, 1 to change, 0 to destroy?").decode())
        stream = b"hello" + seq + b"world"
        for cut in range(1, len(stream)):
            p = Parser()
            out = b""
            reps = []
            for chunk in (stream[:cut], stream[cut:]):
                o, r = p.feed(chunk)
                out += o
                reps += r
            rec = parse_body(reps[0]) if reps else None
            self.assertEqual(out, b"helloworld", f"cut={cut}")
            self.assertIsNotNone(rec, f"cut={cut}")
            self.assertEqual(rec["state"], "blocked", f"cut={cut}")
            self.assertEqual(rec["kind"], "permission", f"cut={cut}")
            self.assertTrue(rec["msg"].startswith("Apply 3"), f"cut={cut}")

    def test_byte_at_a_time(self):
        stream = report("state=done", "msg=" + b64("Ok").decode(), terminator=b"\x07") + b"x"
        p = Parser()
        out = b""
        reps = []
        for b in stream:
            o, r = p.feed(bytes([b]))
            out += o
            reps += r
        self.assertEqual(out, b"x")
        self.assertEqual(parse_body(reps[0])["msg"], "Ok")

    def test_both_terminators_and_two_reports(self):
        s = report("state=working", "progress=40", terminator=b"\x07") + report("state=done")
        p = Parser()
        out, reps = p.feed(s)
        self.assertEqual(out, b"")
        self.assertEqual([parse_body(r)["state"] for r in reps], ["working", "done"])

    def test_report_mid_line_is_removed_only(self):
        s = b"\x1b[31mred\x1b[0m" + report("state=working") + b"after"
        p = Parser()
        out, reps = p.feed(s)
        self.assertEqual(out, b"\x1b[31mred\x1b[0mafter")
        self.assertEqual(len(reps), 1)

    def test_size_boundary(self):
        # 4096 total including "ESC ] 7501 ;" -> accept; one more byte -> discard whole
        head = b"state=working:msg="
        fitting = PREFIX + head + b"A" * (4096 - len(PREFIX) - len(head) - len(ST)) + ST
        self.assertEqual(len(fitting), 4096)
        out, reps = Parser().feed(fitting)
        self.assertEqual(len(reps), 1)
        over = PREFIX + head + b"A" * (4097 - len(PREFIX) - len(head)) + ST + b"tail"
        out, reps = Parser().feed(over)
        self.assertEqual(reps, [])
        self.assertEqual(out, b"tail")

    def test_unterminated_does_not_leak_or_hang(self):
        p = Parser()
        out, reps = p.feed(b"before" + PREFIX + b"state=working")
        self.assertEqual(out, b"before")
        self.assertEqual(reps, [])
        out, reps = p.feed(b":progress=5" + ST + b"after")
        self.assertEqual(out, b"after")
        self.assertEqual(len(reps), 1)


class TestParseBody(unittest.TestCase):
    def test_unknown_key_kept_out_of_validation(self):
        rec = parse_body(b"state=working:zzz=1:app=brew")
        self.assertEqual(rec["app"], "brew")
        self.assertNotIn("zzz", rec)

    def test_bad_base64_discards_whole_report(self):
        self.assertIsNone(parse_body(b"state=done:msg=!!!!"))
        self.assertIsNone(parse_body(b"state=done:title=***"))

    def test_control_char_in_msg_discards(self):
        bad = base64.b64encode(b"two\nlines").decode()
        self.assertIsNone(parse_body(f"state=done:msg={bad}".encode()))

    def test_unknown_state_discards(self):
        self.assertIsNone(parse_body(b"state=bogus"))
        self.assertIsNone(parse_body(b"app=brew"))

    def test_unknown_kind_kept_out(self):
        self.assertNotIn("kind", parse_body(b"state=blocked:kind=whatever"))

    def test_progress_validation(self):
        self.assertEqual(parse_body(b"state=working:progress=40")["progress"], 40)
        self.assertNotIn("progress", parse_body(b"state=working:progress=101"))
        self.assertNotIn("progress", parse_body(b"state=working:progress=40.5"))

    def test_id_grammar(self):
        self.assertEqual(parse_body(b"state=working:id=build/test")["id"], "build/test")
        deep = "/".join(["a"] * 8)
        self.assertIn("id", parse_body(f"state=working:id={deep}".encode()))
        too_deep = "/".join(["a"] * 9)
        self.assertNotIn("id", parse_body(f"state=working:id={too_deep}".encode()))
        self.assertNotIn("id", parse_body(b"state=working:id=" + b"a" * 33))

    def test_last_repeated_key_wins(self):
        self.assertEqual(parse_body(b"state=working:app=a:app=b")["app"], "b")

    def test_empty_msg_is_allowed(self):
        self.assertEqual(parse_body(b"state=done:msg=")["msg"], "")


class TestRecordStore(unittest.TestCase):
    def setUp(self):
        self.s = RecordStore()

    def test_root_replacement_is_wholesale(self):
        self.s.apply(b"state=working:app=brew:msg=" + b64("Installing"))
        self.s.apply(b"state=done")
        root = self.s.records[""]
        self.assertEqual(root["state"], "done")
        self.assertNotIn("app", root)  # missing key is gone

    def test_clear_subtree(self):
        self.s.apply(b"state=working:id=build:app=x")
        self.s.apply(b"state=working:id=build/test")
        self.s.apply(b"state=blocked:id=build/test/unit")
        self.s.apply(b"state=idle:id=other")
        self.s.apply(b"state=clear:id=build")
        self.assertEqual(list(self.s.records), ["other"])

    def test_clear_root(self):
        self.s.apply(b"state=working")
        self.s.apply(b"state=blocked:id=a")
        self.s.apply(b"state=clear")
        self.assertEqual(self.s.records, {})

    def test_app_inheritance(self):
        self.s.apply(b"state=working:id=build:app=deploy")
        self.s.apply(b"state=blocked:id=build/us-east")
        self.assertEqual(self.s.records["build/us-east"]["app"], "deploy")

    def test_app_inherited_from_root_record(self):
        self.s.apply(b"state=working:app=deploy")
        self.s.apply(b"state=blocked:id=eu-west")
        self.assertEqual(self.s.records["eu-west"]["app"], "deploy")

    def test_lifetime_drops_working_but_keeps_done(self):
        self.s.apply(b"state=working:id=w")
        self.s.apply(b"state=done:id=d")
        self.s.apply(b"state=blocked:id=b")
        self.assertTrue(self.s.drop_transient())
        self.assertEqual(sorted(self.s.records), ["d"])

    def test_lru_eviction(self):
        s = RecordStore(max_records=3)
        for i in range(5):
            s.apply(f"state=working:id=r{i}".encode())
        self.assertEqual(len(s.records), 3)
        self.assertNotIn("r0", s.records)

    def test_worst_priority(self):
        self.s.apply(b"state=working:id=w")
        self.s.apply(b"state=done:id=d")
        self.s.apply(b"state=blocked:kind=question:id=b")
        self.assertEqual(self.s.worst()["state"], "blocked")
        self.s.apply(b"state=error:id=e")
        self.assertEqual(self.s.worst()["state"], "error")
        self.s.apply(b"state=clear:id=e")
        self.assertEqual(self.s.worst()["state"], "blocked")
        self.s.apply(b"state=clear:id=b")
        self.assertEqual(self.s.worst()["state"], "done")

    def test_no_change_signal_does_not_bump_seq(self):
        self.assertTrue(self.s.apply(b"state=working:app=x"))
        seq_after_first = self.s.seq
        self.assertFalse(self.s.apply(b"state=working:app=x"))  # identical
        self.assertEqual(self.s.seq, seq_after_first)
        self.assertFalse(self.s.apply(b"state=clear:id=nonexistent"))
        self.assertEqual(self.s.seq, seq_after_first)
        self.assertTrue(self.s.apply(b"state=blocked:app=x"))
        self.assertGreater(self.s.seq, seq_after_first)

    def test_drop_transient_includes_idle(self):
        self.s.apply(b"state=idle:id=i")
        self.s.apply(b"state=done:id=d")
        self.assertTrue(self.s.drop_transient())
        self.assertEqual(sorted(self.s.records), ["d"])

    def test_oversize_parser_recovers_on_next_prefix(self):
        p = Parser()
        junk = b"x" * 5000
        clean, reports = p.feed(b"\x1b]7501;" + junk + b"\x1b]7501;state=done\x07")
        self.assertEqual(clean, b"")
        self.assertEqual(reports, [b"state=done"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
