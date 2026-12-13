"""Cornerman backend: Decky plugin entrypoint delegating to plugin/backend/."""

import asyncio
import os
import shlex
import sys
import time
from pathlib import Path

_PLUGIN_ROOT = str(Path(__file__).resolve().parent)
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

import decky  # noqa: E402

from backend.agent_manager import AgentManager  # noqa: E402
from backend.config_store import ConfigStore, DEFAULT_TTS_VOLUME  # noqa: E402
from backend.daemon_manager import DaemonManager  # noqa: E402
from backend.http_client import DaemonHttpClient, TIMEOUT  # noqa: E402
from backend.native_manager import NativeOverlayManager  # noqa: E402
from backend.paths import PluginPaths  # noqa: E402
from backend.rex_bridge import RexBridge  # noqa: E402
from backend.voice_setup import VoiceSetupManager  # noqa: E402

# Must match daemon/cornerman.py VERSION; a mismatch means the running daemon is
# old code, so it is shut down and replaced (a plugin update does not stop it).
DAEMON_VERSION = "0.1.1"


class Plugin:
    """Decky Loader plugin entrypoint."""

    def __init__(self):
        self._config = ConfigStore.load_config(PluginPaths.settings_path())
        self._http = DaemonHttpClient()
        self._daemon = DaemonManager(
            self._get_config, DAEMON_VERSION, http=self._http
        )
        self._native = NativeOverlayManager(self._get_config)
        self._voice_setup = VoiceSetupManager(
            lambda: self._daemon.restart_local_daemon()
        )
        self._rex = RexBridge(
            self._get_config,
            self._set_config,
            self._set_rex_applied,
            http=self._http,
        )
        self._agents = AgentManager(
            self._get_config,
            self._set_config,
            lambda name: self._daemon.session_alive(name),
            lambda payload: self._rex.check_ssh_payload(payload),
        )
        self._preview_session = None
        self._force_hidden_until = 0.0
        self._poll_task = None
        self._ui_ready = False

    def _get_config(self):
        return self._config

    def _set_config(self, cfg):
        self._config = cfg

    def _set_rex_applied(self, sig):
        self._daemon._rex_applied = sig

    async def _main(self):
        decky.logger.info(
            f"cornerman backend starting; daemon={self._config['url']}"
        )
        try:
            await self._run(self._native.ensure_native)
        except Exception as e:
            decky.logger.warning(f"native overlay start failed: {e}")
        self._poll_task = asyncio.create_task(
            self._daemon.poll(self._native, self._run)
        )

    async def _unload(self):
        decky.logger.info("cornerman backend stopping; daemon left running")
        task, self._poll_task = self._poll_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        try:
            await self._voice_setup.stop()
        except Exception as e:
            decky.logger.warning(f"voice setup stop failed: {e}")
        try:
            await self._run(self._native.stop_native)
        except Exception as e:
            decky.logger.warning(f"native overlay stop failed: {e}")

    async def _run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    # --- Rex hosts & SSH ----------------------------------------------
    async def get_rex_hosts(self):
        return await self._rex.get_rex_hosts(self._run)

    async def check_ssh_host(self, endpoint="", command=""):
        return await self._rex.check_ssh_host(self._run, endpoint, command)

    async def trust_ssh_host(
        self, known_hosts_line, fingerprint="", known_hosts_file=""
    ):
        return await self._rex.trust_ssh_host(
            self._run, known_hosts_line, fingerprint, known_hosts_file
        )

    async def save_rex_host(self, label, endpoint, host_id=""):
        return await self._rex.save_rex_host(
            self._run, label, endpoint, host_id
        )

    async def delete_rex_host(self, host_id):
        return await self._rex.delete_rex_host(self._run, host_id)

    async def test_rex_host(self, endpoint):
        return await self._rex.test_rex_host(self._run, endpoint)

    async def spawn_rex_session(self, host_id, command="", cwd="", label=""):
        return await self._rex.spawn_rex_session(
            self._run, host_id, command, cwd, label
        )

    # --- daemon & TTS proxies -----------------------------------------
    async def get_sessions(self):
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/sessions",
                self._config["token"],
            )
        except Exception as e:
            return {"sessions": [], "error": self._http.error_message(e)}

    async def get_tts(self):
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/tts",
                self._config["token"],
            )
        except Exception as e:
            return {
                "enabled": False,
                "available": False,
                "engine": None,
                "error": self._http.error_message(e),
            }

    async def set_tts(self, enabled):
        enabled = bool(enabled)
        try:
            out = await self._run(
                self._http.http_json,
                f"{self._config['url']}/tts",
                self._config["token"],
                {"enabled": enabled},
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(), tts=enabled
        )
        self._daemon._tts_applied = (enabled, self._config["tts_volume"])
        return {**out, "ok": True, "saved": enabled}

    async def set_tts_volume(self, volume):
        try:
            volume = max(0, min(100, int(volume)))
        except (TypeError, ValueError):
            volume = DEFAULT_TTS_VOLUME
        try:
            out = await self._run(
                self._http.http_json,
                f"{self._config['url']}/tts",
                self._config["token"],
                {"volume": volume},
            )
        except Exception as e:
            out = {"error": self._http.error_message(e)}
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(), tts_volume=volume
        )
        if "error" not in out:
            self._daemon._tts_applied = (self._config["tts"], volume)
        else:
            self._daemon._tts_applied = None
        return {
            **out,
            **self._config,
            "ok": "error" not in out,
            "saved": volume,
        }

    async def test_tts(self, text=""):
        try:
            await self._run(
                self._http.http_json,
                f"{self._config['url']}/tts",
                self._config["token"],
                {"volume": self._config["tts_volume"]},
                2,
            )
        except Exception:
            pass
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/tts/test",
                self._config["token"],
                {"text": str(text or "")},
                10,
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    # --- voice setup --------------------------------------------------
    async def get_voice_setup(self):
        return await self._voice_setup.get_voice_setup()

    async def install_voice(self):
        return await self._voice_setup.install_voice(self._run)

    # --- diagnostics & config -----------------------------------------
    @staticmethod
    def _write_client_log(message):
        path = os.path.join(
            os.path.dirname(PluginPaths.settings_path()), "client.log"
        )
        try:
            if os.path.exists(path) and os.path.getsize(path) > 512_000:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {str(message)[:600]}\n")
        except Exception as e:
            decky.logger.warning(f"client_log failed: {e}")

    def _debug_enabled(self):
        return bool(self._config.get("debug")) or PluginPaths.debug_enabled()

    async def client_log(self, message):
        """Append a frontend diagnostic line next to daemon.log/native.log."""
        if not self._debug_enabled():
            return {"ok": True, "skipped": True}
        try:
            await self._run(self._write_client_log, message)
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}
        return {"ok": True}

    async def input_status(self):
        """Whether the daemon can read the physical controller (evdev)."""
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/input/status",
                self._config["token"],
                None,
                1,
            )
        except Exception as e:
            return {
                "ok": False,
                "active": False,
                "source": "none",
                "error": self._http.error_message(e),
            }

    async def get_diagnostics(self):
        diag = {
            "url": self._config["url"],
            "spawn_error": self._daemon._spawn_error,
            "debug": self._debug_enabled(),
        }
        env = PluginPaths.spawn_env()
        sock = env.get("SSH_AUTH_SOCK")
        diag["env"] = {
            "HOME": env.get("HOME"),
            "USER": env.get("USER"),
            "SSH_AUTH_SOCK": sock,
            "ssh_agent": bool(sock and os.path.exists(sock)),
        }
        try:
            diag["health"] = await self._run(
                self._http.http_json,
                f"{self._config['url']}/health",
                self._config["token"],
            )
        except Exception as e:
            diag["health_error"] = self._http.error_message(e)
        return diag

    async def get_config(self):
        return self._config

    async def set_config(self, host, port, token, source=""):
        prev_host = self._config["host"]
        prev_port = self._config["port"]
        prev_token = self._config["token"]
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(),
            host=host,
            port=port,
            token=token,
            source=source,
        )
        await self._run(
            self._daemon.reconfigure,
            prev_host,
            prev_port,
            self._config["host"],
            self._config["port"],
            prev_token,
        )
        await self._run(self._daemon.ensure_daemon)
        await self._run(self._native.stop_native)
        self._native.reset_spawn_backoff()
        if self._config["native"]:
            await self._run(self._native.ensure_native)
        return self._config

    async def set_source(self, source):
        """Persist just the mic; the host/port/token in the panel may be unsaved."""
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(), source=source
        )
        return self._config

    async def set_overlay(self, render_w=1280, render_h=720):
        """Persist the internal render resolution."""
        overlay = ConfigStore.normalize_overlay(
            {"render_w": render_w, "render_h": render_h}
        )
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(), overlay=overlay
        )
        return self._config

    async def set_preview_session(self, session=""):
        """Shared preview state, readable by the global overlay component."""
        if time.time() < self._force_hidden_until:
            return {"ok": True, "session": None, "forced": True}
        self._preview_session = str(session or "").strip() or None
        await self._publish_focus()
        return {"ok": True, "session": self._preview_session}

    async def _publish_focus(self):
        try:
            await self._run(
                self._http.http_json,
                f"{self._config['url']}/focus",
                self._config["token"],
                {"session": self._preview_session or ""},
                1,
            )
        except Exception:
            pass

    async def get_voice(self):
        """The daemon's real mic/speaker state, so the QAM can mirror a take."""
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/voice",
                self._config["token"],
                None,
                1,
            )
        except Exception as e:
            return {
                "mode": "idle",
                "session": None,
                "recording": False,
                "focused": None,
                "speaking": None,
                "pending": [],
                "error": self._http.error_message(e),
            }

    async def get_preview_session(self):
        forced = time.time() < self._force_hidden_until
        return {
            "session": None if forced else self._preview_session,
            "forced": forced,
        }

    async def force_hide_overlay(self):
        """Experiment/diagnostic: post hidden and suppress previews for 10s."""
        self._force_hidden_until = time.time() + 10
        self._preview_session = None
        await self._publish_focus()
        return await self.set_ui(
            {
                "mode": "hidden",
                "preview": None,
                "bounds": None,
                "alerts": [],
                "qam": True,
            }
        )

    async def set_ui(self, state):
        """Publish the QAM's overlay policy to the native renderer (/ui)."""
        if not self._ui_ready:
            self._ui_ready = True
            if self._config["native"]:
                await self._run(self._native.restart_if_boot_stale)
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/ui",
                self._config["token"],
                dict(state or {}),
                1,
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def get_native_status(self):
        return self._native.get_native_status()

    async def set_native(self, enabled):
        enabled = bool(enabled)
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(), native=enabled
        )
        if enabled:
            await self._run(self._native.reset_spawn_backoff)
            await self._run(self._native.ensure_native)
        else:
            await self._run(self._native.stop_native)
        return {
            "ok": True,
            "config": self._config,
            "native": await self.get_native_status(),
        }

    async def set_debug(self, enabled):
        enabled = bool(enabled)
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(), debug=enabled
        )
        if self._config["native"]:
            await self._run(self._native.restart_native_sync, "debug")
        effective = self._debug_enabled()
        return {
            "ok": True,
            "config": self._config,
            "debug": effective,
            "env_forced": PluginPaths.debug_enabled() and not enabled,
            "native": await self.get_native_status(),
        }

    async def set_qam_width(self, screen_key, width):
        """Persist/remove a manual QAM width for one CSS viewport+dpr."""
        key = str(screen_key or "").strip()[:40]
        if not key:
            return {"ok": False, "error": "screen key required"}
        widths = dict(self._config.get("qam_widths") or {})
        try:
            width = int(width)
        except (TypeError, ValueError):
            width = 0
        if width <= 0:
            widths.pop(key, None)
        else:
            widths[key] = max(80, min(600, width))
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(), qam_widths=widths
        )
        return {
            **self._config,
            "ok": True,
            "key": key,
            "width": widths.get(key),
        }

    async def set_native_opacity(self, opacity):
        try:
            opacity = max(0.0, min(1.0, float(opacity)))
        except (TypeError, ValueError):
            opacity = 0.82
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(), native_opacity=opacity
        )
        return self._config

    async def set_terminal_theme(self, theme):
        """Dark (default) or light: the scheme reported to new agents."""
        theme = "light" if str(theme or "").strip().lower() == "light" else "dark"
        self._config = ConfigStore.save_config(
            PluginPaths.settings_path(), theme=theme
        )
        return self._config

    async def restart_native(self):
        await self._run(self._native.restart_native_sync, "manual")
        return await self.get_native_status()

    # --- agents -------------------------------------------------------
    async def save_agent(self, name, command, cwd="", session=""):
        return await self._agents.save_agent(name, command, cwd, session)

    async def update_agent(self, old_name, name, command, cwd=""):
        return await self._agents.update_agent(old_name, name, command, cwd)

    async def delete_agent(self, name):
        return await self._agents.delete_agent(name)

    async def duplicate_agent(self, name):
        return await self._agents.duplicate_agent(name)

    async def start_agent(self, name):
        return await self._agents.start_agent(
            name, self._run, self.spawn_session
        )

    async def stop_agent(self, name):
        return await self._agents.stop_agent(name, self.stop_session)

    async def ensure_calibration_session(self):
        return await self._agents.ensure_calibration_session(
            self._run, self.spawn_session
        )

    async def stop_calibration_session(self):
        return await self._agents.stop_calibration_session(
            self._run, self.stop_session
        )

    async def spawn_test_agent(self):
        return await self._agents.spawn_test_agent(
            self._run, self.spawn_session
        )

    async def stop_test_agent(self):
        return await self._agents.stop_test_agent(
            self._run, self.stop_session
        )

    # --- session & input proxies --------------------------------------
    async def get_sources(self):
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/sources",
                self._config["token"],
            )
        except Exception as e:
            return {"sources": [], "default": "", "error": self._http.error_message(e)}

    async def test_connection(self):
        try:
            health = await self._run(
                self._http.http_json,
                f"{self._config['url']}/health",
                self._config["token"],
            )
            return {
                "ok": True,
                "version": health.get("version"),
                "sessions": health.get("sessions") or [],
            }
        except Exception as e:
            return {
                "ok": False,
                "error": self._http.error_message(e),
                "daemon": self._daemon._spawn_error,
            }

    def _ptt(self, path, payload, timeout=TIMEOUT):
        return self._http.http_json(
            f"{self._config['url']}{path}",
            self._config["token"],
            payload,
            timeout,
        )

    async def _ptt_async(self, path, timeout, payload=None):
        try:
            return await self._run(self._ptt, path, payload or {}, timeout)
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def ptt_start(self, source="", session=None):
        return await self._ptt_async(
            "/ptt/start",
            TIMEOUT,
            {"source": source, "session": session or "main"},
        )

    async def ptt_stop(self, session=None):
        return await self._ptt_async(
            "/ptt/stop", 30, {"session": session or "main"}
        )

    async def stop_session(self, session):
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/kill",
                self._config["token"],
                {"session": session or "main"},
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def ack_record(self, session, record_id):
        """Dismiss one finished record (and its children)."""
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/ack",
                self._config["token"],
                {"id": str(record_id), "session": session or "main"},
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def ack_finished(self, session):
        """Dismiss every done/error record, leaving live work alone."""
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/ack",
                self._config["token"],
                {"finished": True, "session": session or "main"},
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def scroll_preview(self, session, delta):
        """Forward a preview scroll to the daemon (positive = up/history)."""
        try:
            delta = int(delta)
        except (TypeError, ValueError):
            return {"ok": False, "error": "delta must be an integer"}
        if delta == 0:
            return {"ok": True, "delta": 0}
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/scroll",
                self._config["token"],
                {"session": session or "main", "delta": delta},
                1,
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def send_key(self, session, key, repeat=1):
        """Type a named key (up/down/enter/…) into the previewed agent."""
        try:
            repeat = int(repeat)
        except (TypeError, ValueError):
            return {"ok": False, "error": "repeat must be an integer"}
        if not 1 <= repeat <= 50:
            return {"ok": False, "error": "repeat must be 1..50"}
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/key",
                self._config["token"],
                {"session": session or "main", "key": key, "repeat": repeat},
                1,
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def spawn_session(self, command, cwd="", session="main"):
        """Start an agent/pty."""
        try:
            argv = shlex.split(command or "")
        except ValueError as e:
            return {"ok": False, "error": f"bad command: {e}"}
        if not argv:
            return {"ok": False, "error": "command required"}
        session = session or "main"
        decky.logger.info(
            f"session spawn: {argv} cwd={cwd or '~'} session={session}"
        )
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/spawn",
                self._config["token"],
                {
                    "cmd": argv,
                    "session": session,
                    "theme": self._config["theme"],
                    "cwd": os.path.expanduser((cwd or "").strip()) or None,
                },
                10,
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def send_input(self, session, text, enter=True):
        try:
            return await self._run(
                self._http.http_json,
                f"{self._config['url']}/input",
                self._config["token"],
                {
                    "text": str(text),
                    "enter": bool(enter),
                    "session": session or "main",
                },
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}
