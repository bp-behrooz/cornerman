"""Daemon lifecycle, health/resume polling, and state re-application."""

import asyncio
import os
import subprocess
import threading
import time
from urllib.parse import quote

import decky

from backend.http_client import DaemonHttpClient
from backend.paths import PluginPaths

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
SLEEP_GAP_SECONDS = 3.0
RESUME_SETTLE_SECONDS = 1.0
DAEMON_START_TIMEOUT = 15.0


class DaemonManager:
    """Supervise the local Cornerman daemon and sync QAM state to it."""

    def __init__(self, get_config, daemon_version, http=None):
        self._get_config = get_config
        self._daemon_version = daemon_version
        self._http = http or DaemonHttpClient()
        self._lock = threading.RLock()
        self._last_clocks = self.sample_clocks()
        self._daemon_proc = None
        self._last_spawn = 0.0
        self._last_restart = 0.0
        self._last_check = 0.0
        self._last_native_check = 0.0
        self._spawn_error = None
        self._tts_applied = None
        self._rex_applied = None

    @staticmethod
    def sample_clocks():
        """(BOOTTIME, MONOTONIC), or None where BOOTTIME is unavailable."""
        try:
            return (
                time.clock_gettime(time.CLOCK_BOOTTIME),
                time.clock_gettime(time.CLOCK_MONOTONIC),
            )
        except (AttributeError, OSError, ValueError):
            return None

    def resume_gap(self):
        """Seconds spent suspended since the previous sample, else 0."""
        now = self.sample_clocks()
        previous, self._last_clocks = self._last_clocks, now
        if previous is None or now is None:
            return 0.0
        # Normal execution advances both clocks equally. Sleep advances
        # BOOTTIME only, so the difference is the suspend duration.
        gap = (now[0] - previous[0]) - (now[1] - previous[1])
        return gap if gap >= SLEEP_GAP_SECONDS else 0.0

    def health(self):
        cfg = self._get_config()
        try:
            return self._http.http_json(f"{cfg['url']}/health", timeout=0.5)
        except Exception:
            return None

    def healthy(self):
        return self.health() is not None

    def session_alive(self, name):
        cfg = self._get_config()
        try:
            data = self._http.http_json(
                f"{cfg['url']}/status?session={quote(name, safe='')}",
                cfg["token"],
            )
            return bool(data.get("alive"))
        except Exception:
            return False

    def _wait_for_health_drop(self, url, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self._http.http_json(f"{url}/health", timeout=0.3)
            except Exception:
                return True
            time.sleep(0.1)
        try:
            self._http.http_json(f"{url}/health", timeout=0.3)
            return False
        except Exception:
            return True

    def _wait_for_health(self, url, timeout=8.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self._http.http_json(f"{url}/health", timeout=0.5)
                return True
            except Exception:
                time.sleep(0.1)
        try:
            self._http.http_json(f"{url}/health", timeout=0.5)
            return True
        except Exception:
            return False

    def _terminate_daemon_proc(self):
        proc, self._daemon_proc = self._daemon_proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        except OSError as e:
            decky.logger.warning(f"daemon process stop: {e}")

    def restart_stale(self, version):
        with self._lock:
            now = time.monotonic()
            if now - self._last_restart < 10:
                return False
            self._last_restart = now
            self._tts_applied = None
            self._rex_applied = None
            cfg = self._get_config()
            decky.logger.info(
                f"daemon {version} != {self._daemon_version}; restarting it"
            )
            try:
                self._http.http_json(f"{cfg['url']}/shutdown", cfg["token"], {}, 2)
            except Exception as e:
                decky.logger.warning(
                    f"could not stop the old daemon ({e}); "
                    "run scripts/install.sh or pkill -f daemon/cornerman.py"
                )
            dropped = self._wait_for_health_drop(cfg["url"], timeout=2.0)
            if not dropped and self._daemon_proc is not None:
                self._terminate_daemon_proc()
                dropped = self._wait_for_health_drop(cfg["url"], timeout=1.0)
            elif dropped and self._daemon_proc is not None:
                if self._daemon_proc.poll() is not None:
                    self._daemon_proc = None
            return dropped

    def ensure_daemon(self):
        """Start the local daemon if we are supposed to own it and it is down."""
        with self._lock:
            cfg = self._get_config()
            if cfg["host"] not in LOOPBACK:
                return
            health = self.health()
            if health is not None:
                if health.get("version") == self._daemon_version:
                    return
                if not self.restart_stale(health.get("version")):
                    return
            proc = self._daemon_proc
            if proc is not None and proc.poll() is None:
                if time.monotonic() - self._last_spawn < DAEMON_START_TIMEOUT:
                    return  # our child is starting up
                self._spawn_error = "daemon startup timed out"
                decky.logger.warning(self._spawn_error)
                self._terminate_daemon_proc()
            if time.monotonic() - self._last_spawn < 5:
                return  # do not hammer a crashing daemon
            env = PluginPaths.spawn_env()
            script = PluginPaths.daemon_script(env)
            if not os.path.exists(script):
                self._spawn_error = f"daemon not found at {script}"
                decky.logger.warning(self._spawn_error)
                return
            self._last_spawn = time.monotonic()
            log = os.path.join(
                os.path.dirname(PluginPaths.settings_path()), "daemon.log"
            )
            try:
                os.makedirs(
                    os.path.dirname(log), exist_ok=True
                )  # spawn must not depend on Save
                try:
                    if os.path.getsize(log) > 1_000_000:
                        os.replace(log, log + ".1")
                except OSError:
                    pass
                env["CORNERMAN_LOG_FILE"] = log
                with open(log, "ab") as out:
                    self._daemon_proc = subprocess.Popen(
                        [PluginPaths.python_executable(env), script, str(cfg["port"])],
                        env=env,
                        cwd=os.path.expanduser("~"),
                        stdout=out,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,  # survive Decky/plugin restarts
                    )
                self._spawn_error = None
                self._tts_applied = None
                self._rex_applied = None
                decky.logger.info(
                    f"started daemon pid={self._daemon_proc.pid} ({log})"
                )
            except OSError as e:
                self._spawn_error = str(e)
                decky.logger.error(f"could not start daemon: {e}")

    def reconfigure(self, prev_host, prev_port, new_host, new_port, prev_token=""):
        """Invalidate applied state and stop local daemon if host/port changed."""
        with self._lock:
            self._tts_applied = None
            self._rex_applied = None
            if (prev_host, prev_port) == (new_host, new_port):
                return
            if prev_host in LOOPBACK:
                prev_url = f"http://{prev_host}:{prev_port}"
                try:
                    self._http.http_json(f"{prev_url}/shutdown", prev_token, {}, 2)
                except Exception:
                    pass
                self._wait_for_health_drop(prev_url, timeout=2.0)
                self._terminate_daemon_proc()
            self._last_spawn = 0.0

    def restart_local_daemon(self):
        with self._lock:
            cfg = self._get_config()
            if cfg["host"] not in LOOPBACK:
                return
            try:
                self._http.http_json(
                    f"{cfg['url']}/shutdown",
                    cfg["token"],
                    {},
                    2,
                )
            except Exception:
                pass
            self._wait_for_health_drop(cfg["url"], timeout=2.0)
            self._terminate_daemon_proc()
            self._last_spawn = 0.0
            self._tts_applied = None
            self._rex_applied = None
            self.ensure_daemon()
            if self._wait_for_health(cfg["url"], timeout=8.0):
                self.apply_tts()
                self.apply_rex_hosts()

    def apply_tts(self):
        """Re-apply the QAM's TTS choice/volume after a daemon (re)start."""
        cfg = self._get_config()
        desired = (cfg["tts"], cfg["tts_volume"])
        if self._tts_applied == desired:
            return
        payload = {"volume": cfg["tts_volume"]}
        if cfg["tts"] is not None:
            payload["enabled"] = cfg["tts"]
        try:
            self._http.http_json(f"{cfg['url']}/tts", cfg["token"], payload, 2)
            self._tts_applied = desired
        except Exception:
            pass

    def apply_rex_hosts(self):
        """Re-register saved Rex hosts after a daemon (re)start."""
        cfg = self._get_config()
        hosts = cfg.get("rex_hosts") or []
        sig = tuple((h["id"], h["label"], h["endpoint"]) for h in hosts)
        if self._rex_applied == sig:
            return
        try:
            for h in hosts:
                self._http.http_json(
                    f"{cfg['url']}/rex/hosts",
                    cfg["token"],
                    {"id": h["id"], "label": h["label"], "endpoint": h["endpoint"]},
                    2,
                )
            self._rex_applied = sig
        except Exception:
            pass

    async def poll(self, native_manager, run_fn):
        while True:
            try:
                cfg = self._get_config()
                gap = self.resume_gap()
                if gap and cfg["native"]:
                    decky.logger.info(
                        f"suspend/resume detected ({gap:.1f}s asleep); "
                        "restarting the native overlay after settle"
                    )
                    await asyncio.sleep(RESUME_SETTLE_SECONDS)
                    await run_fn(native_manager.restart_native_sync, "resume")
                if time.monotonic() - self._last_native_check >= 2:
                    self._last_native_check = time.monotonic()
                    await run_fn(native_manager.ensure_native)
            except Exception as e:
                decky.logger.warning(f"native overlay poll failed: {e}")
            if time.monotonic() - self._last_check >= 5:
                self._last_check = time.monotonic()
                try:
                    await run_fn(self.ensure_daemon)
                    await run_fn(self.apply_tts)
                    await run_fn(self.apply_rex_hosts)
                except Exception as e:
                    decky.logger.warning(f"daemon poll failed: {e}")
                    self._tts_applied = None
                    self._rex_applied = None
                    try:
                        await run_fn(self.ensure_daemon)
                    except Exception as start_err:
                        decky.logger.warning(
                            f"daemon recovery failed: {start_err}"
                        )
            await asyncio.sleep(0.25)
