"""L4: the plugin backend — config, agents, daemon client, native lifecycle.

    python3 -m unittest discover -s plugin/tests

`decky` is stubbed because the real one only exists inside Decky Loader.
"""

import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / "plugin"
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))
if "decky" not in sys.modules:
    _decky_stub = types.ModuleType("decky")
    _decky_stub.logger = types.SimpleNamespace(
        info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None
    )
    sys.modules["decky"] = _decky_stub

from backend import native_manager  # noqa: E402
from backend.agent_manager import TEST_SESSION  # noqa: E402
from backend.config_store import ConfigStore  # noqa: E402
from backend.http_client import DaemonHttpClient  # noqa: E402
from backend.paths import PluginPaths  # noqa: E402


class FakeProc:
    pid = 4242

    def poll(self):
        return None


class FakeResponse:
    def __init__(self, obj):
        self.body = json.dumps(obj).encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def load_plugin_module(settings_dir):
    decky = types.ModuleType("decky")
    decky.logger = types.SimpleNamespace(
        info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None
    )
    decky.DECKY_PLUGIN_SETTINGS_DIR = str(settings_dir)
    sys.modules["decky"] = decky
    spec = importlib.util.spec_from_file_location(
        "cornerman_plugin_main", ROOT / "plugin" / "main.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PluginBackendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mod = load_plugin_module(self.tmp.name)
        self.path = os.path.join(self.tmp.name, "config.json")

    def tearDown(self):
        self.tmp.cleanup()

    # --- config -------------------------------------------------------
    def test_defaults(self):
        cfg = ConfigStore.normalize_config()
        self.assertEqual(cfg["url"], "http://127.0.0.1:8734")
        self.assertEqual(cfg["agents"], [])
        self.assertEqual(cfg["overlay"]["render_w"], 1280)
        self.assertEqual(cfg["overlay"]["render_h"], 720)
        self.assertEqual(cfg["tts_volume"], 80)
        self.assertTrue(cfg["native"])
        self.assertEqual(cfg["native_opacity"], 0.82)
        self.assertEqual(cfg["theme"], "dark")

    def test_debug_controls_are_off_unless_enabled(self):
        with mock.patch.dict(os.environ, {"CORNERMAN_DEBUG": ""}):
            self.assertFalse(PluginPaths.debug_enabled())
        for value in ("1", "true", "YES", "on"):
            with mock.patch.dict(os.environ, {"CORNERMAN_DEBUG": value}):
                self.assertTrue(PluginPaths.debug_enabled())

    def test_terminal_theme_is_dark_by_default_and_saved(self):
        self.assertEqual(
            ConfigStore.normalize_config(theme="LIGHT")["theme"], "light"
        )
        self.assertEqual(
            ConfigStore.normalize_config(theme="nonsense")["theme"], "dark"
        )
        saved = ConfigStore.save_config(self.path, theme="light")
        self.assertEqual(saved["theme"], "light")
        self.assertEqual(ConfigStore.load_config(self.path)["theme"], "light")

    def test_spawn_sends_the_terminal_theme(self):
        plugin = self.mod.Plugin()
        plugin._config = ConfigStore.save_config(self.path, theme="light")
        seen = {}

        def fake_http_json(url, token=None, payload=None, timeout=None):
            seen.update(payload or {})
            return {"ok": True}

        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            out = asyncio.run(plugin.spawn_session("bash", "/tmp", "main"))
        self.assertTrue(out["ok"])
        self.assertEqual(seen.get("theme"), "light")

    def test_rejects_bad_port(self):
        with self.assertRaises(ValueError):
            ConfigStore.normalize_config(port="not-a-port")
        with self.assertRaises(ValueError):
            ConfigStore.normalize_config(port=70000)

    def test_save_load_roundtrip(self):
        saved = ConfigStore.save_config(
            self.path,
            host=" 10.0.0.5 ",
            port=9000,
            token=" s3cret ",
            tts_volume=45,
        )
        self.assertEqual(saved["host"], "10.0.0.5")
        self.assertEqual(saved["port"], 9000)
        self.assertEqual(saved["token"], "s3cret")
        self.assertEqual(saved["tts_volume"], 45)
        self.assertEqual(ConfigStore.load_config(self.path), saved)
        on_disk = json.loads(Path(self.path).read_text())
        self.assertEqual(
            sorted(on_disk),
            [
                "agents",
                "debug",
                "host",
                "native",
                "native_opacity",
                "overlay",
                "port",
                "qam_widths",
                "rex_hosts",
                "source",
                "theme",
                "token",
                "tts",
                "tts_volume",
            ],
        )

    def test_corrupt_settings_fall_back_to_defaults(self):
        Path(self.path).write_text("{not json")
        self.assertEqual(
            ConfigStore.load_config(self.path), ConfigStore.normalize_config()
        )
        Path(self.path).write_text(json.dumps({"port": "nope"}))
        self.assertEqual(
            ConfigStore.load_config(self.path), ConfigStore.normalize_config()
        )

    def test_old_projects_migrate_to_agents(self):
        Path(self.path).write_text(
            json.dumps(
                {
                    "projects": [
                        {
                            "name": "Pi",
                            "command": "ssh host pi",
                            "cwd": "~/proj",
                            "session": "pi",
                        }
                    ],
                    "project": "Pi",
                    "session": "pi",
                    "command": "ssh host pi",
                }
            )
        )
        cfg = ConfigStore.load_config(self.path)
        self.assertEqual(cfg["agents"][0]["name"], "Pi")
        self.assertEqual(cfg["agents"][0]["session"], "pi")
        self.assertNotIn("projects", cfg)
        self.assertNotIn("session", cfg)

    def test_set_source_keeps_the_connection_settings(self):
        ConfigStore.save_config(
            self.path, host="10.0.0.9", port=9100, token="tok"
        )
        plugin = self.mod.Plugin()
        out = asyncio.run(plugin.set_source("mic"))
        self.assertEqual(out["source"], "mic")
        self.assertEqual(ConfigStore.load_config(self.path)["host"], "10.0.0.9")

    def test_overlay_layout_is_normalized_and_persisted(self):
        overlay = ConfigStore.normalize_overlay(
            {
                "width_pct": 500,
                "anchor": "diagonal",
                "margin": -5,
                "render_w": 999,
                "render_h": 999,
            }
        )
        self.assertEqual(overlay, {"render_w": 1280, "render_h": 720})
        plugin = self.mod.Plugin()
        out = asyncio.run(plugin.set_overlay(1200, 900))
        self.assertEqual(out["overlay"], {"render_w": 1200, "render_h": 900})
        asyncio.run(plugin.set_source("mic"))
        self.assertEqual(
            ConfigStore.load_config(self.path)["overlay"], out["overlay"]
        )

    def test_qam_width_calibration_is_per_screen_and_can_reset(self):
        plugin = self.mod.Plugin()
        out = asyncio.run(plugin.set_qam_width("1500x844@1.28", 345))
        self.assertTrue(out["ok"])
        self.assertEqual(out["qam_widths"]["1500x844@1.28"], 345)
        asyncio.run(plugin.set_qam_width("750x422@2.56", 900))
        self.assertEqual(
            ConfigStore.load_config(self.path)["qam_widths"],
            {"1500x844@1.28": 345, "750x422@2.56": 600},
        )
        asyncio.run(plugin.set_qam_width("1500x844@1.28", 0))
        self.assertEqual(
            ConfigStore.load_config(self.path)["qam_widths"],
            {"750x422@2.56": 600},
        )

    def test_tts_volume_and_native_opacity_persist(self):
        plugin = self.mod.Plugin()
        self.assertEqual(
            asyncio.run(plugin.set_tts_volume(55))["tts_volume"], 55
        )
        self.assertEqual(
            asyncio.run(plugin.set_native_opacity(0.5))["native_opacity"], 0.5
        )
        asyncio.run(plugin.set_source("mic"))
        cfg = ConfigStore.load_config(self.path)
        self.assertEqual(cfg["tts_volume"], 55)
        self.assertEqual(cfg["native_opacity"], 0.5)
        self.assertEqual(
            asyncio.run(plugin.set_tts_volume(900))["tts_volume"], 100
        )
        self.assertEqual(
            asyncio.run(plugin.set_native_opacity(9))["native_opacity"], 1.0
        )
        self.assertEqual(
            asyncio.run(plugin.set_native_opacity(-1))["native_opacity"], 0.0
        )

    # --- agents -------------------------------------------------------
    def test_agent_crud_and_sessions(self):
        plugin = self.mod.Plugin()
        out = asyncio.run(plugin.save_agent("Pi", "ssh host pi", "~/proj"))
        self.assertTrue(out["ok"])
        agent = out["agents"][0]
        self.assertEqual(agent["session"], "pi")
        renamed = asyncio.run(
            plugin.update_agent("Pi", "Pi two", "bash", "/tmp")
        )
        self.assertEqual(renamed["agents"][0]["name"], "Pi two")
        self.assertEqual(renamed["agents"][0]["session"], "pi")
        dup = asyncio.run(plugin.duplicate_agent("Pi two"))
        self.assertEqual(len(dup["agents"]), 2)
        self.assertNotEqual(
            dup["agents"][0]["session"], dup["agents"][1]["session"]
        )
        deleted = asyncio.run(plugin.delete_agent("Pi two"))
        self.assertEqual(len(deleted["agents"]), 1)
        self.assertFalse(asyncio.run(plugin.delete_agent("nope"))["ok"])

    def test_agent_names_and_sessions_are_unique(self):
        plugin = self.mod.Plugin()
        asyncio.run(plugin.save_agent("Pi", "bash"))
        self.assertFalse(asyncio.run(plugin.save_agent("  ", "bash"))["ok"])
        self.assertFalse(
            asyncio.run(plugin.save_agent("B", "bash", session="pi"))["ok"]
        )
        self.assertFalse(
            asyncio.run(plugin.update_agent("nope", "X", "bash"))["ok"]
        )

    def test_agent_start_and_stop(self):
        plugin = self.mod.Plugin()
        asyncio.run(plugin.save_agent("Pi", "bash", "/tmp"))
        agent = plugin._config["agents"][0]
        with mock.patch.object(
            plugin._daemon, "session_alive", return_value=False
        ), mock.patch.object(
            plugin,
            "spawn_session",
            new=mock.AsyncMock(return_value={"ok": True, "pid": 7}),
        ) as spawn:
            out = asyncio.run(plugin.start_agent("Pi"))
        self.assertTrue(out["ok"])
        self.assertEqual(out["session"], agent["session"])
        spawn.assert_awaited_once_with("bash", "/tmp", agent["session"])
        with mock.patch.object(
            plugin,
            "stop_session",
            new=mock.AsyncMock(return_value={"ok": True}),
        ) as stop:
            asyncio.run(plugin.stop_agent("Pi"))
        stop.assert_awaited_once_with(agent["session"])

    def test_calibration_session_is_transient_and_not_an_agent(self):
        plugin = self.mod.Plugin()
        with mock.patch.object(
            plugin._daemon, "session_alive", return_value=False
        ), mock.patch.object(
            plugin,
            "spawn_session",
            new=mock.AsyncMock(return_value={"ok": True}),
        ) as spawn:
            out = asyncio.run(plugin.ensure_calibration_session())
        self.assertEqual(out["session"], "cornerman_calibration_preview")
        command, cwd, session = spawn.await_args.args
        self.assertEqual(cwd, "")
        self.assertEqual(session, "cornerman_calibration_preview")
        self.assertIn("Cornerman calibration preview", command)
        self.assertEqual(plugin._config["agents"], [])
        with mock.patch.object(
            plugin._daemon, "session_alive", return_value=True
        ), mock.patch.object(
            plugin, "spawn_session", new=mock.AsyncMock()
        ) as spawn:
            out = asyncio.run(plugin.ensure_calibration_session())
        self.assertTrue(out["already"])
        spawn.assert_not_awaited()
        with mock.patch.object(
            plugin._daemon, "session_alive", return_value=True
        ), mock.patch.object(
            plugin,
            "stop_session",
            new=mock.AsyncMock(return_value={"ok": True}),
        ) as stop:
            out = asyncio.run(plugin.stop_calibration_session())
        self.assertTrue(out["stopped"])
        stop.assert_awaited_once_with("cornerman_calibration_preview")
        with mock.patch.object(
            plugin._daemon, "session_alive", return_value=False
        ), mock.patch.object(
            plugin,
            "spawn_session",
            new=mock.AsyncMock(return_value={"ok": False, "error": "no daemon"}),
        ):
            out = asyncio.run(plugin.ensure_calibration_session())
        self.assertFalse(out["ok"])
        self.assertNotIn("session", out)

    def test_test_agent_is_transient_and_not_saved(self):
        plugin = self.mod.Plugin()
        with mock.patch.object(
            plugin._daemon, "session_alive", return_value=False
        ), mock.patch.object(
            plugin,
            "spawn_session",
            new=mock.AsyncMock(return_value={"ok": True}),
        ) as spawn:
            out = asyncio.run(plugin.spawn_test_agent())
        self.assertTrue(out["ok"])
        self.assertEqual(out["session"], TEST_SESSION)
        self.assertEqual(
            plugin._config["agents"],
            [],
            "the diagnostic must not leak into agents",
        )
        self.assertEqual(spawn.await_args.args[2], TEST_SESSION)

    def test_legacy_saved_test_agent_is_dropped(self):
        agents = ConfigStore.normalize_agents(
            [
                {
                    "name": "Test agent",
                    "command": "/usr/bin/python3 fixtures/fake_agent.py",
                    "cwd": "",
                    "session": "test",
                },
                {
                    "name": "Real",
                    "command": "bash",
                    "cwd": "",
                    "session": "real",
                },
            ]
        )
        self.assertEqual([a["name"] for a in agents], ["Real"])

    # --- daemon/native/TTS proxies ------------------------------------
    def test_get_sessions_proxies(self):
        seen = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            seen.append(url)
            return {"sessions": [{"session": "main", "alive": True}]}

        plugin = self.mod.Plugin()
        plugin._config = ConfigStore.normalize_config(host="h", port=9000)
        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            out = asyncio.run(plugin.get_sessions())
        self.assertEqual(out["sessions"][0]["session"], "main")
        self.assertEqual(seen, ["http://h:9000/sessions"])

    def test_tts_proxies_and_persists_the_choice(self):
        seen = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            seen.append((url, payload))
            if url.endswith("/tts/test"):
                return {
                    "ok": True,
                    "engine": "espeak",
                    "text": payload["text"],
                }
            return {
                "enabled": True,
                "available": True,
                "engine": "espeak",
                "env_enabled": False,
                "volume": (payload or {}).get("volume", 80),
            }

        ConfigStore.save_config(self.path, host="h", port=9000)
        plugin = self.mod.Plugin()
        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            self.assertTrue(asyncio.run(plugin.set_tts(True))["ok"])
            self.assertTrue(ConfigStore.load_config(self.path)["tts"])
            self.assertTrue(asyncio.run(plugin.test_tts("hello"))["ok"])
            self.assertEqual(
                seen[-1], ("http://h:9000/tts/test", {"text": "hello"})
            )
            self.assertIn(
                ("http://h:9000/tts", {"volume": 80}),
                seen,
                "Test voice applies the chosen volume first",
            )
            self.assertEqual(
                asyncio.run(plugin.set_tts_volume(42))["tts_volume"], 42
            )
            self.assertEqual(ConfigStore.load_config(self.path)["tts_volume"], 42)

    def test_ack_and_input_target_an_explicit_session(self):
        seen = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            seen.append((url, payload))
            return {"ok": True, "changed": True}

        plugin = self.mod.Plugin()
        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            asyncio.run(plugin.ack_record("oc", "child"))
            asyncio.run(plugin.ack_finished("oc"))
            asyncio.run(plugin.send_input("oc", "yes", True))
        self.assertEqual(
            seen[0],
            ("http://127.0.0.1:8734/ack", {"id": "child", "session": "oc"}),
        )
        self.assertEqual(
            seen[1],
            ("http://127.0.0.1:8734/ack", {"finished": True, "session": "oc"}),
        )
        self.assertEqual(
            seen[2],
            (
                "http://127.0.0.1:8734/input",
                {"text": "yes", "enter": True, "session": "oc"},
            ),
        )

    def test_scroll_preview_forwards_a_delta_and_skips_zero(self):
        seen = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            seen.append((url, payload))
            return {"ok": True, **payload}

        plugin = self.mod.Plugin()
        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            self.assertEqual(
                asyncio.run(plugin.scroll_preview("oc", 4))["delta"], 4
            )
            self.assertEqual(
                seen,
                [("http://127.0.0.1:8734/scroll", {"session": "oc", "delta": 4})],
            )
            self.assertEqual(
                asyncio.run(plugin.scroll_preview("oc", 0))["ok"], True
            )
            self.assertEqual(len(seen), 1, "zero delta is a no-op")
            self.assertEqual(
                asyncio.run(plugin.scroll_preview("oc", "x"))["ok"], False
            )

    def test_send_key_forwards_named_keys_and_repeats(self):
        seen = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            seen.append((url, payload))
            return {"ok": True, **payload}

        plugin = self.mod.Plugin()
        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            self.assertEqual(
                asyncio.run(plugin.send_key("oc", "up"))["key"], "up"
            )
            self.assertEqual(
                seen,
                [
                    (
                        "http://127.0.0.1:8734/key",
                        {"session": "oc", "key": "up", "repeat": 1},
                    )
                ],
            )
            asyncio.run(plugin.send_key("oc", "enter", 2))
            self.assertEqual(seen[-1][1]["repeat"], 2)
            self.assertEqual(
                asyncio.run(plugin.send_key("oc", "up", 0))["ok"], False
            )
            self.assertEqual(
                asyncio.run(plugin.send_key("oc", "up", "x"))["ok"], False
            )

    def test_input_status_proxies_the_daemon_reader(self):
        seen = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            seen.append(url)
            return {
                "ok": True,
                "active": True,
                "source": "evdev",
                "device": "/dev/input/event3",
                "events": 9,
            }

        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            status = asyncio.run(self.mod.Plugin().input_status())
        self.assertTrue(status["active"])
        self.assertEqual(seen, ["http://127.0.0.1:8734/input/status"])

    def test_preview_session_is_shared_and_force_hide_suppresses_it(self):
        plugin = self.mod.Plugin()
        self.assertIsNone(
            asyncio.run(plugin.get_preview_session())["session"]
        )
        self.assertEqual(
            asyncio.run(plugin.set_preview_session("oc"))["session"], "oc"
        )
        self.assertEqual(
            asyncio.run(plugin.get_preview_session())["session"], "oc"
        )
        with mock.patch.object(
            plugin, "set_ui", new=mock.AsyncMock(return_value={"ok": True})
        ):
            asyncio.run(plugin.force_hide_overlay())
        state = asyncio.run(plugin.get_preview_session())
        self.assertIsNone(state["session"])
        self.assertTrue(state["forced"])
        self.assertIsNone(
            asyncio.run(plugin.set_preview_session("pi"))["session"]
        )

    def test_preview_change_publishes_focus_to_the_daemon(self):
        seen = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            seen.append((url, payload))
            return {"ok": True}

        plugin = self.mod.Plugin()
        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            asyncio.run(plugin.set_preview_session("oc"))
            asyncio.run(plugin.set_preview_session(""))
        self.assertEqual(
            seen,
            [
                ("http://127.0.0.1:8734/focus", {"session": "oc"}),
                ("http://127.0.0.1:8734/focus", {"session": ""}),
            ],
        )

    def test_get_voice_proxies_the_daemon_state(self):
        state = {
            "mode": "recording",
            "session": "oc",
            "recording": True,
            "focused": None,
            "speaking": None,
            "pending": [],
        }
        plugin = self.mod.Plugin()
        with mock.patch.object(
            DaemonHttpClient, "http_json", return_value=state
        ):
            self.assertEqual(asyncio.run(plugin.get_voice()), state)

    def test_force_hide_overlay_posts_hidden_directly(self):
        seen = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            seen.append((url, payload))
            return {"ok": True}

        plugin = self.mod.Plugin()
        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            out = asyncio.run(plugin.force_hide_overlay())
        self.assertTrue(out["ok"])
        self.assertIn(("http://127.0.0.1:8734/focus", {"session": ""}), seen)
        self.assertEqual(
            seen[-1],
            (
                "http://127.0.0.1:8734/ui",
                {
                    "mode": "hidden",
                    "preview": None,
                    "bounds": None,
                    "alerts": [],
                    "qam": True,
                },
            ),
        )

    def test_native_status_exposes_the_renderer_state_file(self):
        plugin = self.mod.Plugin()
        Path(plugin._native._native_state_file).write_text(
            json.dumps(
                {
                    "mode": "hidden",
                    "visible": False,
                    "qam": True,
                    "window": {"width": 320, "height": 200},
                }
            )
        )
        status = asyncio.run(plugin.get_native_status())
        self.assertEqual(status["state"]["mode"], "hidden")
        self.assertFalse(status["state"]["visible"])
        self.assertTrue(status["state"]["qam"])
        self.assertEqual(
            status["state_file"], plugin._native._native_state_file
        )

    def test_native_runtime_lives_in_settings_not_git(self):
        plugin = self.mod.Plugin()
        self.assertEqual(
            plugin._native.native_binary(),
            os.path.join(self.tmp.name, "bin", "cornerman-overlay"),
        )

    def test_native_runtime_install_is_atomic_and_skips_override(self):
        shipped_dir = Path(self.tmp.name) / "shipped" / "bin"
        shipped_dir.mkdir(parents=True)
        (shipped_dir / "cornerman-overlay").write_bytes(b"binary")
        plugin = self.mod.Plugin()
        with mock.patch.object(
            PluginPaths, "plugin_dir", return_value=str(shipped_dir.parent)
        ):
            plugin._native.install_native_runtime()
        runtime = Path(self.tmp.name) / "bin" / "cornerman-overlay"
        self.assertEqual(runtime.read_bytes(), b"binary")
        self.assertTrue(os.access(runtime, os.X_OK))

    def test_native_runtime_prefers_the_arch_binary(self):
        shipped_dir = Path(self.tmp.name) / "shipped" / "bin"
        shipped_dir.mkdir(parents=True)
        (shipped_dir / "cornerman-overlay").write_bytes(b"legacy")
        (shipped_dir / "cornerman-overlay-x86_64").write_bytes(b"x86")
        (shipped_dir / "cornerman-overlay-aarch64").write_bytes(b"arm")
        plugin = self.mod.Plugin()
        with mock.patch.object(
            PluginPaths, "plugin_dir", return_value=str(shipped_dir.parent)
        ), mock.patch.object(
            native_manager.platform, "machine", return_value="aarch64"
        ):
            plugin._native.install_native_runtime()
        runtime = Path(self.tmp.name) / "bin" / "cornerman-overlay"
        self.assertEqual(runtime.read_bytes(), b"arm")

    def test_native_spawn_gets_daemon_args_and_display(self):
        plugin = self.mod.Plugin()
        plugin._config = ConfigStore.save_config(
            self.path, host="127.0.0.1", port=9000, token="tok", native=True
        )
        Path(plugin._native._native_state_file).write_text("stale heartbeat")
        with mock.patch.object(
            plugin._native, "native_binary", return_value="/bin/true"
        ), mock.patch.object(native_manager.subprocess, "Popen") as popen:
            popen.return_value = FakeProc()
            plugin._native.ensure_native()
        args = popen.call_args.args[0]
        self.assertNotIn("--verbose", args)
        self.assertIn("--hide-grace-ms", args)
        self.assertEqual(args[args.index("--hide-grace-ms") + 1], "250")
        self.assertEqual(args[args.index("--url") + 1], "http://127.0.0.1:9000")
        self.assertNotIn("--token", args)
        self.assertEqual(
            popen.call_args.kwargs["env"].get("CORNERMAN_TOKEN"), "tok"
        )
        self.assertEqual(
            args[args.index("--state-file") + 1],
            plugin._native._native_state_file,
        )
        self.assertEqual(args[args.index("--opacity") + 1], "0.82")
        self.assertTrue(popen.call_args.kwargs["env"].get("DISPLAY"))
        state = plugin._native.native_state()
        self.assertTrue(state["running"])
        self.assertEqual(state["pid"], 4242)
        self.assertTrue(state["starting"])
        self.assertFalse(
            os.path.exists(plugin._native._native_state_file),
            "a stale heartbeat must not outlive the old renderer",
        )

    def test_resume_gap_detects_suspend_time(self):
        plugin = self.mod.Plugin()
        plugin._daemon._last_clocks = (100.0, 100.0)
        with mock.patch.object(
            plugin._daemon, "sample_clocks", return_value=(120.0, 101.0)
        ):
            self.assertAlmostEqual(plugin._daemon.resume_gap(), 19.0)
        # A normal tick advances both clocks equally.
        with mock.patch.object(
            plugin._daemon, "sample_clocks", return_value=(121.0, 101.5)
        ):
            self.assertEqual(plugin._daemon.resume_gap(), 0.0)

    def test_resume_restart_reuses_the_spawn_path(self):
        plugin = self.mod.Plugin()
        plugin._config = ConfigStore.normalize_config(native=True)
        with mock.patch.object(
            plugin._native, "stop_native"
        ) as stop, mock.patch.object(
            plugin._native, "ensure_native"
        ) as ensure:
            plugin._native.restart_native_sync("resume")
        stop.assert_called_once_with()
        ensure.assert_called_once_with()
        self.assertEqual(plugin._native._last_native_spawn, 0.0)
        self.assertEqual(plugin._native._native_restart_delay, 5.0)

    def test_stale_renderer_heartbeat_triggers_restart(self):
        plugin = self.mod.Plugin()
        plugin._config = ConfigStore.normalize_config(native=True)
        plugin._native._native_proc = FakeProc()
        plugin._native._native_last_start = time.time() - 60
        Path(plugin._native._native_state_file).write_text("{}")
        old = time.time() - 60
        os.utime(plugin._native._native_state_file, (old, old))
        with mock.patch.object(
            plugin._native, "restart_native_sync"
        ) as restart:
            plugin._native.ensure_native()
        restart.assert_called_once_with("heartbeat")

    def test_fresh_renderer_heartbeat_is_not_restarted(self):
        plugin = self.mod.Plugin()
        plugin._config = ConfigStore.normalize_config(native=True)
        plugin._native._native_proc = FakeProc()
        plugin._native._native_last_start = time.time() - 60
        Path(plugin._native._native_state_file).write_text("{}")
        with mock.patch.object(
            plugin._native, "restart_native_sync"
        ) as restart:
            plugin._native.ensure_native()
        restart.assert_not_called()

    def test_native_missing_binary_is_reported_not_spawned(self):
        plugin = self.mod.Plugin()
        plugin._config = ConfigStore.save_config(
            self.path, host="h", port=9000, native=True
        )
        with mock.patch.object(
            plugin._native, "native_binary", return_value="/nope/overlay"
        ):
            plugin._native.ensure_native()
        state = plugin._native.native_state()
        self.assertFalse(state["running"])
        self.assertIn("binary not found", state["error"])
        out = asyncio.run(plugin.set_native(False))
        self.assertFalse(out["config"]["native"])
        self.assertFalse(out["native"]["running"])

    # --- Rex hosts ----------------------------------------------------
    def test_rex_hosts_save_delete_and_apply(self):
        plugin = self.mod.Plugin()
        calls = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            calls.append((url, payload))
            if url.endswith("/rex/hosts/test"):
                return {"ok": True, "version": "1.0.1", "sessions": 2}
            if url.endswith("/rex/hosts") and payload is None:
                return {
                    "hosts": [
                        {
                            "id": payload_id,
                            "connected": True,
                            "server_version": "1.0.1",
                            "blocks": 3,
                        }
                    ]
                }
            return {"ok": True, "host": payload}

        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            tested = asyncio.run(plugin.test_rex_host("ssh://alice@build"))
            self.assertTrue(tested["ok"])
            self.assertEqual(tested["version"], "1.0.1")

            saved = asyncio.run(
                plugin.save_rex_host("Workhorse", "ssh://alice@build")
            )
            self.assertTrue(saved["ok"])
            self.assertEqual(len(saved["rex_hosts"]), 1)
            payload_id = saved["rex_hosts"][0]["id"]

            loaded = ConfigStore.load_config(self.path)
            self.assertEqual(loaded["rex_hosts"][0]["label"], "Workhorse")
            self.assertEqual(
                loaded["rex_hosts"][0]["endpoint"], "ssh://alice@build"
            )

            listed = asyncio.run(plugin.get_rex_hosts())
            self.assertEqual(len(listed["hosts"]), 1)
            self.assertTrue(listed["hosts"][0]["connected"])
            self.assertEqual(listed["hosts"][0]["blocks"], 3)

            # Daemon restart clears _rex_applied; apply_rex_hosts re-registers.
            plugin._daemon._rex_applied = None
            before = len(calls)
            plugin._daemon.apply_rex_hosts()
            self.assertEqual(len(calls), before + 1)
            self.assertTrue(calls[-1][0].endswith("/rex/hosts"))

            removed = asyncio.run(plugin.delete_rex_host(payload_id))
            self.assertTrue(removed["ok"])
            self.assertEqual(removed["rex_hosts"], [])

    def test_ssh_unknown_host_gating_and_trust(self):
        plugin = self.mod.Plugin()
        asyncio.run(
            plugin.save_agent("Remote pi", "ssh -t workhorse pi", "~/proj")
        )
        unknown = {
            "known": False,
            "host": "workhorse",
            "hostname": "workhorse",
            "port": 22,
            "key_type": "ssh-ed25519",
            "fingerprint": "SHA256:abc123",
            "known_hosts_line": "workhorse ssh-ed25519 AAAA",
            "known_hosts_file": "/tmp/kh",
        }
        calls = []

        def fake_http_json(url, token=None, payload=None, timeout=None):
            calls.append((url, payload))
            if url.endswith("/ssh/check"):
                return {"ok": True, "ssh": True, **unknown}
            if url.endswith("/ssh/trust"):
                return {
                    "ok": True,
                    "host": "workhorse",
                    "fingerprint": "SHA256:abc123",
                }
            return {"ok": True}

        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=fake_http_json
        ):
            rex_res = asyncio.run(
                plugin.save_rex_host("Workhorse", "ssh://workhorse")
            )
            self.assertFalse(rex_res["ok"])
            self.assertEqual(
                rex_res["unknown_host"]["fingerprint"], "SHA256:abc123"
            )

            agent_res = asyncio.run(plugin.start_agent("Remote pi"))
            self.assertFalse(agent_res["ok"])
            self.assertEqual(agent_res["unknown_host"]["host"], "workhorse")

            trusted = asyncio.run(
                plugin.trust_ssh_host(
                    unknown["known_hosts_line"],
                    unknown["fingerprint"],
                    unknown["known_hosts_file"],
                )
            )
            self.assertTrue(trusted["ok"])
            self.assertTrue(any(u.endswith("/ssh/trust") for u, _ in calls))

    def test_cm_env_prefers_cornerman_with_corneman_fallback(self):
        self.assertEqual(
            PluginPaths.cm_env({"CORNEMAN_PYTHON": "/old/py"}, "PYTHON"),
            "/old/py",
        )
        self.assertEqual(
            PluginPaths.cm_env(
                {"CORNEMAN_PYTHON": "/old/py", "CORNERMAN_PYTHON": "/new/py"},
                "PYTHON",
            ),
            "/new/py",
        )
        plugin = self.mod.Plugin()
        with mock.patch.dict(
            os.environ,
            {
                "CORNERMAN_NATIVE_BIN": "/opt/new-ov",
                "CORNEMAN_NATIVE_BIN": "/opt/old-ov",
            },
        ):
            self.assertEqual(plugin._native.native_binary(), "/opt/new-ov")

    def test_client_log_is_gated_by_debug_flag(self):
        plugin = self.mod.Plugin()
        log_path = os.path.join(self.tmp.name, "client.log")
        with mock.patch.dict(os.environ, {"CORNERMAN_DEBUG": ""}):
            res = asyncio.run(plugin.client_log("should not be written"))
            self.assertTrue(res["skipped"])
            self.assertFalse(os.path.exists(log_path))
        with mock.patch.dict(os.environ, {"CORNERMAN_DEBUG": "1"}):
            res = asyncio.run(plugin.client_log("debug enabled line"))
            self.assertTrue(res["ok"])
            self.assertFalse(res.get("skipped", False))
            self.assertIn(
                "debug enabled line", Path(log_path).read_text(encoding="utf-8")
            )

    def test_install_voice_success_and_error(self):
        plugin = self.mod.Plugin()
        plugin._daemon.restart_local_daemon = mock.MagicMock()

        ok_script = Path(self.tmp.name) / "ok-voice.sh"
        ok_script.write_text(
            "#!/usr/bin/env bash\necho 'STEP: creating python venv'\necho 'STEP: done'\n",
            encoding="utf-8",
        )

        async def run_and_wait(script_path):
            with mock.patch.dict(
                os.environ, {"CORNERMAN_VOICE_SETUP_SCRIPT": str(script_path)}
            ):
                start = await plugin.install_voice()
                self.assertTrue(start["ok"])
                deadline = time.time() + 4
                st = await plugin.get_voice_setup()
                while st["running"] and time.time() < deadline:
                    await asyncio.sleep(0.05)
                    st = await plugin.get_voice_setup()
                return st

        done = asyncio.run(run_and_wait(ok_script))
        self.assertFalse(done["running"])
        self.assertEqual(done["state"], "done")
        plugin._daemon.restart_local_daemon.assert_called_once()

        bad_script = Path(self.tmp.name) / "bad-voice.sh"
        bad_script.write_text(
            "#!/usr/bin/env bash\necho 'STEP: downloading'\necho 'boom: download failed'\nexit 1\n",
            encoding="utf-8",
        )
        err = asyncio.run(run_and_wait(bad_script))
        self.assertEqual(err["state"], "error")
        self.assertIn("boom: download failed", err["error"])

    def test_save_config_writes_0600_mode(self):
        ConfigStore.save_config(self.path, token="secret-tok")
        mode = os.stat(self.path).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_load_config_defaults_invalid_port_without_wiping_other_fields(self):
        Path(self.path).write_text(
            json.dumps({"port": "nope", "token": "keep-me", "host": "10.0.0.2"})
        )
        cfg = ConfigStore.load_config(self.path)
        self.assertEqual(cfg["port"], 8734)
        self.assertEqual(cfg["token"], "keep-me")
        self.assertEqual(cfg["host"], "10.0.0.2")

    def test_paths_prefer_decky_user_home(self):
        with mock.patch.dict(
            os.environ,
            {"DECKY_USER_HOME": "/home/deckuser", "HOME": "/root"},
            clear=False,
        ):
            os.environ.pop("XDG_CONFIG_HOME", None)
            self.assertEqual(
                PluginPaths.env_file_path(),
                "/home/deckuser/.config/cornerman/env",
            )

    def test_duplicate_agent_respects_64_char_limit_and_reserved_sessions(self):
        plugin = self.mod.Plugin()
        long_name = "a" * 64
        asyncio.run(plugin.save_agent(long_name, "bash"))
        dup1 = asyncio.run(plugin.duplicate_agent(long_name))
        self.assertTrue(dup1["ok"])
        self.assertLessEqual(len(dup1["agent"]), 64)
        dup2 = asyncio.run(plugin.duplicate_agent(long_name))
        self.assertTrue(dup2["ok"])
        self.assertLessEqual(len(dup2["agent"]), 64)
        self.assertNotEqual(dup1["agent"], dup2["agent"])
        res = asyncio.run(
            plugin.save_agent("Bad", "bash", session="cornerman_test_agent")
        )
        self.assertFalse(res["ok"])

    def test_save_rex_host_rejects_duplicate_label_on_different_id(self):
        plugin = self.mod.Plugin()
        with mock.patch.object(
            DaemonHttpClient,
            "http_json",
            return_value={"ok": True, "host": {"id": "id1"}},
        ):
            r1 = asyncio.run(
                plugin.save_rex_host("Box", "https://one.example:8734", host_id="id1")
            )
            self.assertTrue(r1["ok"])
            r2 = asyncio.run(
                plugin.save_rex_host("box", "https://two.example:8734", host_id="id2")
            )
            self.assertFalse(r2["ok"])

    def test_set_tts_volume_clears_applied_on_error(self):
        plugin = self.mod.Plugin()
        plugin._daemon._tts_applied = (True, 50)
        with mock.patch.object(
            DaemonHttpClient, "http_json", side_effect=OSError("down")
        ):
            res = asyncio.run(plugin.set_tts_volume(75))
        self.assertFalse(res["ok"])
        self.assertIsNone(plugin._daemon._tts_applied)

    def test_unload_cancels_poll_task_before_stopping_native(self):
        plugin = self.mod.Plugin()

        async def scenario():
            with mock.patch.object(plugin._native, "ensure_native"), mock.patch.object(
                plugin._native, "stop_native"
            ) as stop_native:
                await plugin._main()
                self.assertIsNotNone(plugin._poll_task)
                self.assertFalse(plugin._poll_task.done())
                await plugin._unload()
                self.assertIsNone(plugin._poll_task)
                stop_native.assert_called_once()

        asyncio.run(scenario())

    def test_restart_local_daemon_waits_for_health_and_reapplies_state(self):
        plugin = self.mod.Plugin()
        plugin._daemon._tts_applied = (True, 80)
        plugin._daemon._rex_applied = ()
        health_calls = {"n": 0}

        def fake_http_json(url, token=None, payload=None, timeout=2):
            if url.endswith("/shutdown"):
                return {"ok": True}
            if url.endswith("/health"):
                health_calls["n"] += 1
                # Calls 1: drop check; Call 2: still starting; Call 3: healthy
                if health_calls["n"] <= 2:
                    raise OSError("connection refused")
                return {"ok": True, "version": self.mod.DAEMON_VERSION}
            return {"ok": True}

        with mock.patch.object(
            plugin._daemon._http, "http_json", side_effect=fake_http_json
        ), mock.patch.object(plugin._daemon, "ensure_daemon") as ensure, mock.patch.object(
            plugin._daemon, "apply_tts"
        ) as apply_tts, mock.patch.object(
            plugin._daemon, "apply_rex_hosts"
        ) as apply_rex:
            plugin._daemon.restart_local_daemon()
            ensure.assert_called_once()
            apply_tts.assert_called_once()
            apply_rex.assert_called_once()

    def test_native_spawn_verbose_only_in_debug(self):
        plugin = self.mod.Plugin()
        with mock.patch.dict(
            os.environ, {"CORNERMAN_DEBUG": "1"}, clear=False
        ), mock.patch.object(
            plugin._native, "native_binary", return_value="/bin/true"
        ), mock.patch.object(native_manager.subprocess, "Popen") as popen:
            popen.return_value = FakeProc()
            plugin._native.ensure_native()
        args = popen.call_args.args[0]
        self.assertIn("--verbose", args)

    def test_native_live_log_rotation_truncates_append_file(self):
        plugin = self.mod.Plugin()
        log_path = Path(plugin._native._native_log)
        backup_path = Path(plugin._native._native_log + ".1")
        with mock.patch.object(plugin._native, "LOG_MAX_BYTES", 4096):
            with open(log_path, "ab") as f:
                f.write(b"old-line\n" * 600)
                f.flush()
                plugin._native.rotate_log_if_needed(live=True)
                f.write(b"fresh-line\n")
                f.flush()
        self.assertTrue(backup_path.exists())
        self.assertEqual(backup_path.stat().st_size, 4096)
        self.assertEqual(log_path.read_bytes(), b"fresh-line\n")

    def test_daemon_spawn_sets_log_file_env(self):
        from backend import daemon_manager
        plugin = self.mod.Plugin()
        with mock.patch.object(plugin._daemon, "health", return_value=None), mock.patch.object(
            PluginPaths, "daemon_script", return_value="/bin/true"
        ), mock.patch.object(
            PluginPaths, "python_executable", return_value="/usr/bin/python3"
        ), mock.patch.object(
            daemon_manager.subprocess, "Popen"
        ) as popen:
            popen.return_value = FakeProc()
            plugin._daemon.ensure_daemon()
        env = popen.call_args.kwargs["env"]
        self.assertTrue(env.get("CORNERMAN_LOG_FILE", "").endswith("daemon.log"))

    def test_set_native_true_resets_spawn_backoff(self):
        plugin = self.mod.Plugin()
        plugin._native._last_native_spawn = time.time()
        plugin._native._native_restart_delay = 60.0
        with mock.patch.object(
            plugin._native, "native_binary", return_value="/bin/true"
        ), mock.patch.object(native_manager.subprocess, "Popen") as popen:
            popen.return_value = FakeProc()
            out = asyncio.run(plugin.set_native(True))
        self.assertTrue(out["ok"])
        popen.assert_called_once()

    def test_stop_native_waits_for_adopted_pid_and_escalates_to_sigkill(self):
        plugin = self.mod.Plugin()
        plugin._native._native_pid = 43210
        alive_checks = [True, True, True, True]
        kills = []
        clock = iter([0.0, 0.5, 2.5, 2.5, 2.6, 3.1])
        with mock.patch.object(
            plugin._native, "_is_overlay_pid", side_effect=lambda _pid: alive_checks.pop(0) if alive_checks else False
        ), mock.patch.object(
            native_manager.os, "kill", side_effect=lambda pid, sig: kills.append((pid, sig))
        ), mock.patch.object(
            native_manager.time, "monotonic", side_effect=lambda: next(clock, 10.0)
        ), mock.patch.object(
            native_manager.time, "sleep", return_value=None
        ):
            plugin._native.stop_native()
        self.assertEqual(
            kills,
            [(43210, native_manager.signal.SIGTERM), (43210, native_manager.signal.SIGKILL)],
        )

    def test_set_debug_persists_gates_diagnostics_and_restarts_native(self):
        plugin = self.mod.Plugin()
        log_path = os.path.join(self.tmp.name, "client.log")
        with mock.patch.dict(os.environ, {"CORNERMAN_DEBUG": ""}, clear=False), mock.patch.object(
            plugin._native, "restart_native_sync"
        ) as restart, mock.patch.object(
            plugin._native, "native_binary", return_value="/bin/true"
        ), mock.patch.object(native_manager.subprocess, "Popen") as popen:
            popen.return_value = FakeProc()
            res = asyncio.run(plugin.set_debug(True))
            self.assertTrue(res["ok"])
            self.assertTrue(res["debug"])
            self.assertTrue(res["config"]["debug"])
            self.assertFalse(res["env_forced"])
            restart.assert_called_once_with("debug")

            diag = asyncio.run(plugin.get_diagnostics())
            self.assertTrue(diag["debug"])

            log_res = asyncio.run(plugin.client_log("from config debug"))
            self.assertFalse(log_res.get("skipped", False))
            self.assertIn("from config debug", Path(log_path).read_text(encoding="utf-8"))

            plugin._native.ensure_native()
            self.assertIn("--verbose", popen.call_args.args[0])

            res_off = asyncio.run(plugin.set_debug(False))
            self.assertFalse(res_off["debug"])
            self.assertFalse(res_off["config"]["debug"])
            self.assertFalse(asyncio.run(plugin.get_diagnostics())["debug"])

    def test_set_ui_restarts_boot_stale_renderer_once(self):
        plugin = self.mod.Plugin()
        plugin._config = ConfigStore.normalize_config(native=True)
        plugin._native._native_proc = FakeProc()
        plugin._native._native_last_start = time.time() - 10.0
        Path(plugin._native._native_state_file).write_text(
            json.dumps({"frames": 0}), encoding="utf-8"
        )
        with mock.patch.object(
            plugin._native, "restart_native_sync"
        ) as restart, mock.patch.object(
            plugin._http, "http_json", return_value={"ok": True}
        ):
            asyncio.run(plugin.set_ui({"mode": "hidden"}))
            asyncio.run(plugin.set_ui({"mode": "hidden"}))
        restart.assert_called_once_with("ui-ready")

    def test_restart_if_boot_stale_skips_active_or_fresh_renderer(self):
        plugin = self.mod.Plugin()
        plugin._config = ConfigStore.normalize_config(native=True)
        plugin._native._native_proc = FakeProc()
        plugin._native._native_last_start = time.time() - 10.0
        Path(plugin._native._native_state_file).write_text(
            json.dumps({"frames": 3}), encoding="utf-8"
        )
        with mock.patch.object(plugin._native, "restart_native_sync") as restart:
            self.assertFalse(plugin._native.restart_if_boot_stale())
            restart.assert_not_called()

        plugin._native._native_last_start = time.time() - 1.0
        Path(plugin._native._native_state_file).write_text(
            json.dumps({"frames": 0}), encoding="utf-8"
        )
        with mock.patch.object(plugin._native, "restart_native_sync") as restart:
            self.assertFalse(plugin._native.restart_if_boot_stale())
            restart.assert_not_called()
