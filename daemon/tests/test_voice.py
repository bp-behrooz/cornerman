"""Voice unit tests: silence gate, WAV, transcript policy, recorder lifecycle.

    python3 -m unittest discover -s daemon/tests
"""
import importlib.util
import io
import math
import os
import struct
import sys
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures"
sys.path.insert(0, str(ROOT))

from daemon.core.env import DaemonEnv  # noqa: E402
from daemon.core.session import Session  # noqa: E402
from daemon.osc7501 import RecordStore  # noqa: E402
from daemon.voice import (  # noqa: E402
    SAMPLE_RATE,
    AlreadyRecording,
    AudioSources,
    AudioWav,
    NoRecorder,
    Recorder,
    Speaker,
    SpeechText,
    TtsConfig,
    VoiceController,
)
from daemon.voice import audio_sources as audio_sources_mod  # noqa: E402
from daemon.voice import recorder as recorder_mod  # noqa: E402
from daemon.voice import speaker as speaker_mod  # noqa: E402

HAVE_NUMPY = importlib.util.find_spec("numpy") is not None


def tone(ms, freq=440, amp=0.3):
    n = SAMPLE_RATE * ms // 1000
    return struct.pack(f"<{n}h", *(int(32767 * amp * math.sin(
        2 * math.pi * freq * i / SAMPLE_RATE)) for i in range(n)))


def silence(ms):
    return b"\x00\x00" * (SAMPLE_RATE * ms // 1000)


class SilenceGate(unittest.TestCase):
    def test_trims_leading_and_trailing_silence(self):
        pcm = silence(1000) + tone(400) + silence(1000)
        self.assertEqual(len(AudioWav.trim_silence(pcm)), 400 * SAMPLE_RATE // 1000 * 2)

    def test_all_silence_is_dropped(self):
        self.assertEqual(AudioWav.trim_silence(silence(2000)), b"")

    def test_short_speech_is_dropped(self):
        self.assertEqual(AudioWav.trim_silence(tone(100)), b"")  # < 250 ms

    def test_stream_shorter_than_one_chunk_is_dropped(self):
        self.assertEqual(AudioWav.trim_silence(b"\x00"), b"")


class Wav(unittest.TestCase):
    def test_header_is_16k_mono_s16(self):
        pcm = tone(200)
        w = wave.open(io.BytesIO(AudioWav.wav_bytes(pcm)), "rb")
        self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()),
                         (1, 2, 16000))
        self.assertEqual(w.getnframes(), len(pcm) // 2)


@unittest.skipUnless(HAVE_NUMPY, "needs numpy (shipped with faster-whisper)")
class WavToSamples(unittest.TestCase):
    """The engine gets samples, never a path: that is what avoids PyAV decoding."""

    def test_16k_mono_passthrough(self):
        pcm = tone(200)
        samples = AudioWav.wav_to_samples(AudioWav.wav_bytes(pcm))
        self.assertEqual(len(samples), len(pcm) // 2)
        self.assertAlmostEqual(float(abs(samples).max()), 0.3, places=2)

    def test_resamples_to_16k(self):
        rate, n = 22050, 22050  # 1 s at 22.05 kHz
        pcm = struct.pack(f"<{n}h", *([1000] * n))
        samples = AudioWav.wav_to_samples(AudioWav.wav_bytes(pcm, rate=rate))
        self.assertEqual(len(samples), 16000)
        self.assertAlmostEqual(float(samples.mean()), 1000 / 32768, places=4)

    def test_downmixes_stereo(self):
        n = 8000  # 0.5 s of (1000, 3000) frames
        pcm = struct.pack(f"<{n * 2}h", *([1000, 3000] * n))
        samples = AudioWav.wav_to_samples(AudioWav.wav_bytes(pcm, channels=2))
        self.assertEqual(len(samples), n)
        self.assertAlmostEqual(float(samples.mean()), 2000 / 32768, places=4)

    def test_rejects_8_bit(self):
        with self.assertRaises(ValueError):
            AudioWav.wav_to_samples(AudioWav.wav_bytes(b"\x80" * 100, width=1))

    def test_truncated_final_frame_is_dropped(self):
        blob = AudioWav.wav_bytes(struct.pack("<2h", 100, 200))
        self.assertEqual(len(AudioWav.wav_to_samples(blob[:-1])), 1)

    def test_non_wav_is_rejected_clearly(self):
        with self.assertRaises(ValueError) as ctx:
            AudioWav.wav_to_samples(b"not a wav")
        self.assertIn("not a PCM WAV", str(ctx.exception))

    def test_empty_wav_yields_no_samples(self):
        self.assertEqual(len(AudioWav.wav_to_samples(AudioWav.wav_bytes(b""))), 0)


class Tts(unittest.TestCase):
    def test_speakable_truncates_and_flattens(self):
        text = SpeechText.speakable("word " * 100)
        self.assertLessEqual(len(text), 201)
        self.assertTrue(text.endswith("…"))
        self.assertEqual(SpeechText.speakable("  short   one "), "short one")

    def test_speakable_strips_terminal_and_markdown_noise(self):
        raw = ("\x1b[31mApply changes\x1b[0m https://example.com/x "
               "`kubectl apply` [docs](https://example.com)\x1b]0;title\x07")
        self.assertEqual(SpeechText.speakable(raw),
                         "Apply changes link kubectl apply docs")

    def test_speakable_skips_punctuation_only(self):
        self.assertEqual(SpeechText.speakable("\x1b[2J### ---"), "")

    def test_tts_engine_reports_piper_for_the_helper(self):
        self.assertEqual(
            TtsConfig.tts_engine({"CORNEMAN_TTS_CMD": "python /x/scripts/tts.py {text}"}),
            "piper")

    def test_tts_argv_override_uses_the_placeholder(self):
        self.assertEqual(TtsConfig.tts_argv("hi", {"CORNEMAN_TTS_CMD": "say -v {text}"}),
                         ["say", "-v", "hi"])

    def test_tts_argv_override_appends_without_a_placeholder(self):
        self.assertEqual(TtsConfig.tts_argv("hi", {"CORNEMAN_TTS_CMD": "say"}), ["say", "hi"])

    def test_tts_argv_detects_an_engine(self):
        from unittest import mock
        only = lambda name: "/usr/bin/espeak-ng" if name == "espeak-ng" else None
        with mock.patch("shutil.which", side_effect=only):
            self.assertEqual(TtsConfig.tts_argv("hi", {}),
                             ["espeak-ng", "-v", "en-us", "-s", "165",
                              "-a", "160", "hi"])
            self.assertEqual(TtsConfig.tts_argv("hi", {}, volume=25),
                             ["espeak-ng", "-v", "en-us", "-s", "165",
                              "-a", "50", "hi"])
        only_spd = lambda name: "/usr/bin/spd-say" if name == "spd-say" else None
        with mock.patch("shutil.which", side_effect=only_spd):
            self.assertEqual(TtsConfig.tts_argv("hi", {}, volume=40),
                             ["spd-say", "-w", "-l", "en", "-i", "40", "hi"])

    def test_tts_is_opt_in(self):
        self.assertTrue(TtsConfig.tts_enabled({"CORNEMAN_TTS": "1"}))
        self.assertFalse(TtsConfig.tts_enabled({}))

    def test_speaker_passes_volume_without_ducking_the_sink(self):
        from unittest import mock
        speaker = Speaker()
        class Proc:
            returncode = 0
            def wait(self, timeout=None): return 0
        with mock.patch.object(TtsConfig, "tts_argv", return_value=["true"]), \
                mock.patch.object(speaker_mod.subprocess, "Popen", return_value=Proc()) as popen:
            self.assertTrue(speaker.speak("hi", 37))
        self.assertEqual(popen.call_args.kwargs["env"]["CORNEMAN_TTS_VOLUME"], "37")


class FakeSpeaker:
    def __init__(self):
        self.spoken = []
        self.cancelled = 0

    def speak(self, text, volume=None):
        self.spoken.append(text)
        return True

    def cancel(self):
        self.cancelled += 1


class FakeRecorder:
    def __init__(self):
        self.recording = False
        self.exit_code = None
        self.error = ""
        self.source = None
        self.stops = 0

    def start(self, source=None):
        self.source = source
        self.recording = True

    def stop(self):
        self.recording = False
        self.stops += 1
        return b""


class VoiceState(unittest.TestCase):
    """The voice controller is the only authority for mic/speaker effects."""

    def setUp(self):
        self._env = os.environ.get("CORNEMAN_TTS")
        os.environ["CORNEMAN_TTS"] = "1"
        self.speaker = FakeSpeaker()
        self.recorder = FakeRecorder()
        self.voice = VoiceController(self.recorder, self.speaker)
        self.voice.speech.MIN_INTERVAL = 0
        self.voice.start()

    def tearDown(self):
        self.voice.speech.stop()
        if self._env is None:
            os.environ.pop("CORNEMAN_TTS", None)
        else:
            os.environ["CORNEMAN_TTS"] = self._env

    def wait(self, n=1):
        deadline = time.time() + 2
        while time.time() < deadline and len(self.speaker.spoken) < n:
            time.sleep(0.02)

    def blocked(self, seq=1, msg="Apply changes?", **kw):
        return dict({"state": "blocked", "msg": msg, "seq": seq}, **kw)

    def test_take_cancels_speech_and_drops_announcements(self):
        self.assertTrue(self.voice.announce("a", self.blocked()))
        self.voice.start_recording("a")
        self.assertGreaterEqual(self.speaker.cancelled, 1)
        self.assertEqual(self.voice.speech.snapshot()["pending"], [])
        self.assertFalse(self.voice.announce("b", self.blocked(seq=2)))
        self.assertEqual(self.voice.snapshot()["mode"], "recording")
        self.wait()
        self.assertEqual(self.speaker.spoken, [])

    def test_transcription_also_suppresses_new_announcements(self):
        self.voice.start_recording("a")
        self.voice.stop_recording("a")
        self.assertEqual(self.voice.snapshot()["mode"], "transcribing")
        self.assertFalse(self.voice.announce("b", self.blocked()))
        self.voice.finish()
        self.assertEqual(self.voice.snapshot()["mode"], "idle")
        self.assertTrue(self.voice.announce("b", self.blocked(seq=2)))
        self.wait()
        self.assertEqual(self.speaker.spoken, ["Apply changes?"])

    def test_focus_skips_that_agent_and_drops_its_queue(self):
        self.voice.focus("a")
        self.assertFalse(self.voice.announce("a", self.blocked()))
        self.assertTrue(self.voice.announce("b", self.blocked(seq=2)))
        self.wait()
        self.assertEqual(self.speaker.spoken, ["Apply changes?"])
        self.voice.speech.submit("a", self.blocked(seq=3), "later")
        self.voice.focus("a")
        self.assertEqual(self.voice.speech.snapshot()["pending"], [])
        self.assertEqual(self.voice.snapshot()["focused"], "a")

    def test_seq_is_scoped_per_agent(self):
        self.assertTrue(self.voice.announce("a", self.blocked(seq=3)))
        self.wait(1)
        self.assertTrue(self.voice.announce("b", self.blocked(seq=3)))
        self.wait(2)
        self.assertEqual(self.speaker.spoken, ["Apply changes?", "Apply changes?"])

    def test_new_record_replaces_that_agents_pending_item(self):
        self.voice.speech.stop()  # inspect the queue without the worker
        self.voice.speech.submit("a", self.blocked(seq=1), "first")
        self.assertTrue(self.voice.announce("a", self.blocked(seq=2, msg="second?")))
        pending = self.voice.speech.snapshot()["pending"]
        self.assertEqual([p["seq"] for p in pending], [2])

    def test_errors_are_spoken_before_blocked(self):
        self.voice.speech.stop()
        self.voice.speech.submit("a", self.blocked(seq=1), "blocked")
        self.voice.speech.submit("b", {"state": "error", "msg": "boom", "seq": 2},
                                 "error")
        pending = self.voice.speech.snapshot()["pending"]
        self.assertEqual([p["state"] for p in pending], ["error", "blocked"])

    def test_queue_is_bounded(self):
        self.voice.speech.stop()
        for i in range(6):
            self.voice.speech.submit(f"s{i}", self.blocked(seq=i), f"m{i}")
        self.assertEqual(len(self.voice.speech.snapshot()["pending"]),
                         self.voice.speech.MAX_PENDING)

    def test_snapshot_does_not_invent_a_take(self):
        state = self.voice.snapshot()
        self.assertEqual((state["mode"], state["session"], state["recording"]),
                         ("idle", None, False))
        self.assertIn("tts", state)

    def test_generic_one_word_status_is_not_spoken(self):
        for word in ("response", "responds", "pending"):
            self.assertFalse(self.voice.announce("a",
                {"state": "blocked", "msg": word, "seq": 5}))
        self.assertEqual(self.speaker.spoken, [])

    def test_title_supplies_context_when_message_is_generic(self):
        self.assertTrue(self.voice.announce("a",
            {"state": "blocked", "title": "Permission required",
             "msg": "response", "seq": 6}))
        self.wait()
        self.assertEqual(self.speaker.spoken, ["Permission required. response"])

    def test_short_error_still_speaks(self):
        self.assertTrue(self.voice.announce("a",
            {"state": "error", "msg": "Failed", "seq": 7}))
        self.wait()
        self.assertEqual(self.speaker.spoken, ["Failed"])

    def test_ignores_working_and_done(self):
        for state in ("working", "done", "idle"):
            self.assertFalse(self.voice.announce(
                "a", {"state": state, "seq": 4}))
        self.assertEqual(self.speaker.spoken, [])

    def test_disabled_by_default(self):
        os.environ.pop("CORNEMAN_TTS", None)
        self.assertFalse(self.voice.announce("a", self.blocked(seq=9)))

    def test_manual_test_uses_the_same_serial_queue(self):
        with mock.patch.object(TtsConfig, "tts_argv", return_value=["true"]):
            out = self.voice.test_voice("hello")
        self.assertTrue(out["ok"])
        self.wait()
        self.assertEqual(self.speaker.spoken, ["hello"])

    def test_agent_moving_on_invalidates_pending_speech(self):
        self.voice.speech.stop()
        self.voice.speech.submit("a", self.blocked(seq=1), "stale question")
        self.voice.observe("a", {"state": "working", "seq": 2})
        self.assertEqual(self.voice.speech.snapshot()["pending"], [])

    def test_ack_drops_only_the_acknowledged_record(self):
        self.voice.speech.stop()
        self.voice.speech.submit(
            "a", {"state": "blocked", "id": "x", "seq": 1}, "a?")
        self.voice.speech.submit(
            "b", {"state": "blocked", "id": "y", "seq": 2}, "b?")
        self.assertEqual(self.voice.speech.drop_record("a", "x"), 1)
        self.assertEqual(
            [p["session"] for p in self.voice.speech.snapshot()["pending"]],
            ["b"])

    def test_watchdog_reports_idle_without_a_stop(self):
        self.voice.start_recording("a")
        self.recorder.recording = False  # watchdog/EOF released the mic
        state = self.voice.snapshot()
        self.assertEqual((state["mode"], state["recording"]), ("idle", False))

    def test_identical_repeat_with_a_new_seq_speaks_once(self):
        self.assertTrue(self.voice.announce("a", self.blocked(seq=1)))
        self.wait()
        self.assertFalse(self.voice.announce("a", self.blocked(seq=2)))
        time.sleep(0.1)
        self.assertEqual(self.speaker.spoken, ["Apply changes?"])

    def test_ack_allows_the_same_question_to_speak_again(self):
        self.assertTrue(self.voice.announce("a", self.blocked(seq=1)))
        self.wait()
        self.voice.forget("a")
        self.assertTrue(self.voice.announce("a", self.blocked(seq=2)))
        self.wait(2)
        self.assertEqual(self.speaker.spoken,
                         ["Apply changes?", "Apply changes?"])


class FinishedEvent(unittest.TestCase):
    """Pi finishes with idle; the daemon must keep that as a completion."""

    def session(self):
        s = Session.__new__(Session)
        s.name = "pi"
        s.store = RecordStore()
        s._finished_seq = 0
        s.finished = None
        return s

    def test_working_to_idle_records_done(self):
        s = self.session()
        s.store.seq = 10
        s._note_finished({"state": "working", "msg": "Reading"},
                         {"state": "idle", "msg": "All done"})
        self.assertEqual((s.finished["state"], s.finished["msg"],
                          s.finished["finished_seq"]), ("done", "All done", 1))
        self.assertEqual(s.finished["seq"], 10)

    def test_blocked_to_idle_also_records_done(self):
        s = self.session()
        s._note_finished({"state": "blocked", "msg": "Approve?"},
                         {"state": "idle"})
        self.assertEqual(s.finished["msg"], "Approve?")

    def test_idle_to_idle_does_not_create_another_completion(self):
        s = self.session()
        s._note_finished({"state": "working"}, {"state": "idle", "msg": "One"})
        s._note_finished({"state": "idle", "msg": "One"},
                         {"state": "idle", "msg": "Two"})
        self.assertEqual(s.finished["finished_seq"], 1)
        self.assertEqual(s.finished["msg"], "One")

    def test_done_is_not_duplicated(self):
        s = self.session()
        s._note_finished({"state": "working"}, {"state": "done", "msg": "Done"})
        self.assertIsNone(s.finished)

    def test_new_work_clears_the_previous_completion(self):
        s = self.session()
        s._note_finished({"state": "working"}, {"state": "idle", "msg": "One"})
        s._note_finished({"state": "idle"}, {"state": "working", "msg": "Two"})
        self.assertIsNone(s.finished)


class Sources(unittest.TestCase):
    def test_parse_pactl_sources(self):
        text = ("1\talsa_input.usb-mic\tPipeWire\ts16le 1ch 48000Hz\tIDLE\n"
                "2\talsa_output.hdmi.monitor\tPipeWire\ts16le 2ch 48000Hz\tIDLE\n"
                "garbage line\n")
        got = AudioSources.parse_pactl_sources(text)
        self.assertEqual([s["name"] for s in got], ["alsa_input.usb-mic",
                                                    "alsa_output.hdmi.monitor"])
        self.assertFalse(got[0]["monitor"])
        self.assertTrue(got[1]["monitor"])


class Level(unittest.TestCase):
    """ptt/stop reports this so "silence" means something actionable."""

    def test_digital_silence_is_the_floor(self):
        self.assertEqual(AudioWav.level_dbfs(silence(200)), -120.0)

    def test_a_tone_lands_where_expected(self):
        # 0.3 amplitude sine: RMS 0.212 -> about -13.5 dBFS
        self.assertAlmostEqual(AudioWav.level_dbfs(tone(200)), -13.5, delta=0.5)

    def test_empty_take_has_no_level(self):
        self.assertIsNone(AudioWav.level_dbfs(b""))


class Transcript(unittest.TestCase):
    permission = {"state": "blocked", "kind": "permission", "msg": "Apply 3 changes?"}

    def test_yes_and_no_for_permission(self):
        for said, want in (("Yes.", "y"), ("y", "y"), ("go ahead", "y"),
                           ("No", "n"), ("nope", "n"), ("Cancel", "n")):
            self.assertEqual(SpeechText.transcript_input(said, self.permission), want, said)

    def test_question_stays_verbatim(self):
        question = {"state": "blocked", "kind": "question", "msg": "Which branch?"}
        self.assertEqual(SpeechText.transcript_input("yes", question), "yes")
        self.assertEqual(SpeechText.transcript_input("use main", question), "use main")

    def test_per_app_overrides(self):
        app = {"state": "blocked", "kind": "permission", "app": "claude"}
        over = {"claude": {"yes": "approve", "no": "deny"}}
        self.assertEqual(SpeechText.transcript_input("yes", app, over), "approve")
        self.assertEqual(SpeechText.transcript_input("no", app, over), "deny")
        self.assertEqual(SpeechText.transcript_input("yes", {**app, "app": "other"}, over), "y")

    def test_yesno_env_is_parsed_leniently(self):
        self.assertEqual(SpeechText.yesno_overrides({}), {})
        self.assertEqual(SpeechText.yesno_overrides({"CORNEMAN_YESNO": "not json"}), {})
        self.assertEqual(
            SpeechText.yesno_overrides({"CORNEMAN_YESNO": '{"a": {"yes": "ok", "x": 1}}'}),
            {"a": {"yes": "ok"}},
        )

    def test_working_and_empty_stay_verbatim(self):
        self.assertEqual(SpeechText.transcript_input("yes", {"state": "working"}), "yes")
        self.assertEqual(SpeechText.transcript_input("  hello   world ", None), "hello world")
        self.assertEqual(SpeechText.transcript_input("", None), "")


class RecorderArgv(unittest.TestCase):
    """CORNEMAN_SOURCE must pin the capture device, not rely on the default."""

    def setUp(self):
        self._which = audio_sources_mod.shutil.which
        self._env = dict(os.environ)

    def tearDown(self):
        audio_sources_mod.shutil.which = self._which
        os.environ.clear()
        os.environ.update(self._env)

    def only(self, *names):
        audio_sources_mod.shutil.which = lambda name: f"/usr/bin/{name}" if name in names else None

    def test_pins_pw_record(self):
        self.only("pw-record", "parec")
        os.environ["CORNEMAN_SOURCE"] = "alsa_input.usb-mic"
        self.assertEqual(AudioSources.recorder_argv(), [
            "pw-record", "--raw", "--format=s16", "--rate=16000", "--channels=1",
            "--target=alsa_input.usb-mic", "-"])

    def test_pins_parec_when_pw_record_is_missing(self):
        self.only("parec")
        os.environ["CORNEMAN_SOURCE"] = "alsa_input.usb-mic"
        self.assertIn("--device=alsa_input.usb-mic", AudioSources.recorder_argv())

    def test_pw_record_is_always_raw(self):
        # without --raw, pw-cat writes a big-endian AU container to stdout
        self.only("pw-record")
        os.environ.pop("CORNEMAN_SOURCE", None)
        self.assertIn("--raw", AudioSources.recorder_argv())
        os.environ["CORNEMAN_SOURCE"] = "mic"
        self.assertIn("--raw", AudioSources.recorder_argv())

    def test_without_source_the_probe_order_stands(self):
        self.only("parec", "ffmpeg")
        os.environ.pop("CORNEMAN_SOURCE", None)
        self.assertEqual(AudioSources.recorder_argv()[0], "parec")

    def test_recorder_override_wins(self):
        os.environ["CORNEMAN_RECORDER"] = "my-recorder --fast"
        os.environ["CORNEMAN_SOURCE"] = "ignored"
        self.assertEqual(AudioSources.recorder_argv(), ["my-recorder", "--fast"])


class SourceRecovery(unittest.TestCase):
    """Sleep/hotplug must fall back instead of pinning a dead source."""

    def test_existing_pin_is_kept(self):
        info = {"sources": [{"name": "mic", "monitor": False}],
                "default": "mic"}
        with mock.patch.object(AudioSources, "list_sources", return_value=info):
            self.assertEqual(AudioSources.resolve_source("mic", retry=0), ("mic", ""))

    def test_missing_pin_falls_back_to_the_default(self):
        info = {"sources": [{"name": "built-in", "monitor": False}],
                "default": "built-in"}
        with mock.patch.object(AudioSources, "list_sources", return_value=info):
            source, note = AudioSources.resolve_source("usb-gone", retry=0)
        self.assertEqual(source, "built-in")
        self.assertIn("usb-gone", note)

    def test_missing_pin_without_any_source_means_engine_default(self):
        info = {"sources": [], "default": ""}
        with mock.patch.object(AudioSources, "list_sources", return_value=info):
            source, note = AudioSources.resolve_source("usb-gone", retry=0)
        self.assertIsNone(source)
        self.assertIn("engine default", note)

    def test_pactl_missing_keeps_the_configured_pin(self):
        info = {"sources": [], "default": "", "error": "pactl not found"}
        with mock.patch.object(AudioSources, "list_sources", return_value=info):
            self.assertEqual(AudioSources.resolve_source("usb-mic", retry=0), ("usb-mic", ""))

    def test_no_pin_needs_no_probe(self):
        with mock.patch.object(AudioSources, "list_sources") as listed:
            self.assertEqual(AudioSources.resolve_source("", retry=0), (None, ""))
        listed.assert_not_called()

    def test_monitors_are_not_chosen_as_inputs(self):
        info = {"sources": [{"name": "speaker.monitor", "monitor": True},
                            {"name": "headset", "monitor": False}],
                "default": ""}
        with mock.patch.object(AudioSources, "list_sources", return_value=info):
            self.assertEqual(AudioSources.resolve_source("usb-gone", retry=0)[0], "headset")


class RecorderLifecycle(unittest.TestCase):
    def setUp(self):
        self._argv = AudioSources.recorder_argv

    def tearDown(self):
        AudioSources.recorder_argv = self._argv

    def fake(self, mode):
        AudioSources.recorder_argv = lambda source=None: [sys.executable, "-u",
                                                str(FIXTURES / "fake_recorder.py"), mode]

    def test_start_uses_the_requested_source(self):
        seen = {}

        def fake_argv(source=None):
            seen["source"] = source
            return [sys.executable, "-u", str(FIXTURES / "fake_recorder.py"), "tone"]

        AudioSources.recorder_argv = fake_argv
        rec = Recorder()
        rec.start("alsa_input.usb-mic")
        rec.stop()
        self.assertEqual(seen["source"], "alsa_input.usb-mic")

    def test_start_stop_collects_audio(self):
        self.fake("tone")
        rec = Recorder()
        rec.start()
        deadline = time.time() + 3
        while time.time() < deadline and not rec.chunks:
            time.sleep(0.02)
        pcm = rec.stop()
        self.assertGreaterEqual(len(pcm), 8000)
        self.assertGreater(len(AudioWav.trim_silence(pcm)), 0)

    def test_double_start_is_refused(self):
        self.fake("hang")
        rec = Recorder()
        rec.start()
        try:
            with self.assertRaises(AlreadyRecording):
                rec.start()
        finally:
            rec.stop()

    def test_recorder_stderr_is_kept_for_diagnostics(self):
        AudioSources.recorder_argv = lambda source=None: [sys.executable, "-c",
                                    "import sys; sys.stderr.write('boom: no device'); sys.exit(1)"]
        rec = Recorder()
        rec.start()
        deadline = time.time() + 2
        while time.time() < deadline and rec.proc is not None:
            time.sleep(0.02)
        self.assertEqual(rec.stop(), b"")
        self.assertIn("boom: no device", rec.error)

    def test_no_recorder_is_reported(self):
        AudioSources.recorder_argv = staticmethod(lambda source=None: None)
        with self.assertRaises(NoRecorder):
            Recorder().start()

    def test_watchdog_releases_a_hung_mic(self):
        self.fake("hang")
        old, recorder_mod.MAX_PTT_SECONDS = recorder_mod.MAX_PTT_SECONDS, 0.3
        rec = Recorder()
        try:
            rec.start()
            self.assertTrue(rec.recording)
            deadline = time.time() + 3
            while time.time() < deadline and rec.recording:
                time.sleep(0.02)
            self.assertFalse(rec.recording, "watchdog did not stop the recorder")
        finally:
            recorder_mod.MAX_PTT_SECONDS = old
            rec.stop()


class EnvSpelling(unittest.TestCase):
    def test_cornerman_env_wins_over_legacy_corneman(self):
        self.assertEqual(DaemonEnv.cm_env({"CORNEMAN_TTS_LANG": "en-gb"}, "TTS_LANG"), "en-gb")
        self.assertEqual(
            DaemonEnv.cm_env({"CORNEMAN_TTS_LANG": "en-gb", "CORNERMAN_TTS_LANG": "de"}, "TTS_LANG"),
            "de",
        )
        self.assertTrue(TtsConfig.tts_env_enabled({"CORNERMAN_TTS": "1", "CORNEMAN_TTS": "0"}))
        self.assertEqual(
            TtsConfig.tts_argv("hi", {"CORNERMAN_TTS_CMD": "piper {text}", "CORNEMAN_TTS_CMD": "say {text}"}),
            ["piper", "hi"],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
