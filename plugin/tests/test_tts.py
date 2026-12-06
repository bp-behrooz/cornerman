"""The TTS wrapper: engine order and --out, with a fake engine (no audio needed)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "tts.py"


class TtsScript(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "espeak-ng"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import sys, wave\n"
            "args = sys.argv[1:]\n"
            "out = args[args.index('-w') + 1]\n"
            "w = wave.open(out, 'wb'); w.setnchannels(1); w.setsampwidth(2)\n"
            "w.setframerate(16000); w.writeframes(b'\\x01\\x00' * 800); w.close()\n"
        )
        fake.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            # no piper voice in this dir, so espeak-ng is the engine
            "CORNEMAN_VOICES": str(self.tmp / "no-voices"),
        }
        self.bin_dir = bin_dir

    def test_out_writes_a_wav_through_the_detected_engine(self):
        out = self.tmp / "out.wav"
        subprocess.run([sys.executable, str(SCRIPT), "--out", str(out), "hello"],
                       env=self.env, check=True)
        self.assertGreater(out.stat().st_size, 44)

    def test_empty_text_is_a_no_op(self):
        subprocess.run([sys.executable, str(SCRIPT), "--out", str(self.tmp / "x.wav")],
                       env=self.env, check=True)
        self.assertFalse((self.tmp / "x.wav").exists())

    def test_leading_dash_text_uses_double_dash_separator(self):
        args_file = self.tmp / "args.txt"
        fake = self.bin_dir / "espeak-ng"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib, sys, wave\n"
            f"pathlib.Path({str(args_file)!r}).write_text('\\n'.join(sys.argv[1:]))\n"
            "args = sys.argv[1:]\n"
            "out = args[args.index('-w') + 1]\n"
            "w = wave.open(out, 'wb'); w.setnchannels(1); w.setsampwidth(2)\n"
            "w.setframerate(16000); w.writeframes(b'\\x01\\x00' * 800); w.close()\n"
        )
        fake.chmod(0o755)
        out = self.tmp / "dash.wav"
        subprocess.run([sys.executable, str(SCRIPT), "--out", str(out), "-hello"],
                       env=self.env, check=True)
        argv = args_file.read_text().splitlines()
        self.assertIn("--", argv)
        self.assertEqual(argv[argv.index("--") + 1], "-hello")

    def test_piper_failure_falls_back_to_espeak(self):
        voices = self.tmp / "voices"
        voices.mkdir()
        (voices / "en_US-lessac-medium.onnx").write_bytes(b"fake")
        bad_piper = self.bin_dir / "piper"
        bad_piper.write_text("#!/bin/sh\nexit 1\n")
        bad_piper.chmod(0o755)
        out = self.tmp / "fallback.wav"
        env = {
            **self.env,
            "CORNERMAN_VOICES": str(voices),
            "CORNERMAN_PIPER": str(bad_piper),
        }
        subprocess.run([sys.executable, str(SCRIPT), "--out", str(out), "hello"],
                       env=env, check=True)
        self.assertGreater(out.stat().st_size, 44)

    def test_out_fails_when_only_spd_say_exists(self):
        spd_dir = self.tmp / "spd-only"
        spd_dir.mkdir()
        spd = spd_dir / "spd-say"
        spd.write_text("#!/bin/sh\nexit 0\n")
        spd.chmod(0o755)
        env = {
            **self.env,
            "PATH": str(spd_dir),
        }
        res = subprocess.run(
            [sys.executable, str(SCRIPT), "--out", str(self.tmp / "spd.wav"), "hello"],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(res.returncode, 0)

    def test_player_failure_propagates_exit_code(self):
        bad_player = self.bin_dir / "pw-play"
        bad_player.write_text("#!/bin/sh\nexit 7\n")
        bad_player.chmod(0o755)
        env = {**self.env, "CORNERMAN_TTS_PLAYER": str(bad_player)}
        res = subprocess.run(
            [sys.executable, str(SCRIPT), "hello"],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
