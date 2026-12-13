"""Native X11/wgpu overlay runtime installation and supervision."""

import json
import os
import platform
import shutil
import signal
import subprocess
import threading
import time

import decky

from backend.paths import PluginPaths

NATIVE_HEARTBEAT_STALE = 15.0


class NativeOverlayManager:
    """Manage the native cornerman-overlay binary and process lifecycle."""

    LOG_MAX_BYTES = 1_000_000

    def __init__(self, get_config):
        self._get_config = get_config
        self._lock = threading.RLock()
        settings_dir = os.path.dirname(PluginPaths.settings_path())
        self._native_proc = None
        self._native_pid = None
        self._native_exit = None
        self._native_error = None
        self._native_started = 0.0
        self._native_last_start = 0.0
        self._native_restart_delay = 5.0
        self._last_native_spawn = 0.0
        self._native_log = os.path.join(settings_dir, "native.log")
        self._native_pid_file = os.path.join(settings_dir, "native.pid")
        self._native_state_file = os.path.join(settings_dir, "native-state.json")
        self._adopt_pid_file()

    @staticmethod
    def _is_overlay_pid(pid):
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        cmdline_path = f"/proc/{pid}/cmdline"
        if os.path.exists("/proc"):
            try:
                with open(cmdline_path, "rb") as f:
                    cmdline = f.read()
                return b"cornerman-overlay" in cmdline
            except OSError:
                return False
        return True

    def _adopt_pid_file(self):
        try:
            with open(self._native_pid_file, encoding="utf-8") as f:
                pid = int(f.read().strip())
        except (OSError, ValueError):
            return
        if pid > 0 and self._is_overlay_pid(pid):
            self._native_pid = pid
        else:
            try:
                os.unlink(self._native_pid_file)
            except OSError:
                pass

    def native_binary(self):
        """The *runtime* copy, outside the git tree.

        `plugin/bin/cornerman-overlay` is the shipped artifact; git may replace
        it safely. The plugin launches this copy so a `git pull` can never hit
        ETXTBSY on a running executable.
        """
        return PluginPaths.cm_env(PluginPaths.spawn_env(), "NATIVE_BIN") or os.path.join(
            os.path.dirname(PluginPaths.settings_path()), "bin", "cornerman-overlay"
        )

    @staticmethod
    def native_arch():
        machine = platform.machine().lower()
        return {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)

    def shipped_native_binary(self):
        """Arch-specific shipped artifact, with the legacy default fallback."""
        base = os.path.join(PluginPaths.plugin_dir(), "bin")
        arch = os.path.join(base, f"cornerman-overlay-{self.native_arch()}")
        if os.path.exists(arch):
            return arch
        return os.path.join(base, "cornerman-overlay")

    def install_native_runtime(self):
        """Copy a newer shipped binary into the runtime path (atomic)."""
        if PluginPaths.cm_env(PluginPaths.spawn_env(), "NATIVE_BIN"):
            return  # explicit override; never overwrite the user's target
        runtime = os.path.join(
            os.path.dirname(PluginPaths.settings_path()), "bin", "cornerman-overlay"
        )
        shipped = self.shipped_native_binary()
        if not os.path.exists(shipped):
            return
        try:
            if (
                os.path.exists(runtime)
                and os.path.getmtime(runtime) >= os.path.getmtime(shipped)
            ):
                return
            os.makedirs(os.path.dirname(runtime), exist_ok=True)
            tmp = runtime + ".new"
            shutil.copy2(shipped, tmp)
            os.chmod(tmp, 0o755)
            os.replace(tmp, runtime)
            decky.logger.info(f"installed native runtime {runtime}")
        except OSError as e:
            self._native_error = f"could not install native runtime: {e}"
            decky.logger.warning(self._native_error)

    def native_tail(self, lines=6):
        try:
            with open(self._native_log, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 8192))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])

    def native_state(self):
        with self._lock:
            cfg = self._get_config()
            proc = self._native_proc
            running = bool(proc is not None and proc.poll() is None)
            pid = proc.pid if proc is not None and running else None
            if not running and self._native_pid:
                if self._is_overlay_pid(self._native_pid):
                    running = True
                    pid = self._native_pid
                else:
                    self._native_pid = None
                    try:
                        os.unlink(self._native_pid_file)
                    except OSError:
                        pass
            return {
                "enabled": cfg["native"],
                "running": running,
                "pid": pid,
                "exit": self._native_exit,
                "starting": bool(
                    cfg["native"] and time.time() - self._native_started < 8 and running
                ),
                "error": self._native_error,
                "binary": self.native_binary(),
                "log": self._native_log,
                "state_file": self._native_state_file,
                "opacity": cfg["native_opacity"],
            }

    def reset_spawn_backoff(self):
        with self._lock:
            self._last_native_spawn = 0.0
            self._native_restart_delay = 5.0

    def stop_native(self):
        with self._lock:
            proc, self._native_proc = self._native_proc, None
            if proc is not None:
                try:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                    self._native_exit = proc.returncode
                except OSError as e:
                    decky.logger.warning(f"native overlay stop: {e}")
            pid, self._native_pid = self._native_pid, None
            if pid and self._is_overlay_pid(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and self._is_overlay_pid(pid):
                    time.sleep(0.05)
                if self._is_overlay_pid(pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
                    kill_deadline = time.monotonic() + 0.5
                    while time.monotonic() < kill_deadline and self._is_overlay_pid(pid):
                        time.sleep(0.05)
            try:
                os.unlink(self._native_pid_file)
            except OSError:
                pass

    def restart_native_sync(self, reason):
        """Stop and start the renderer, reusing the normal spawn path."""
        with self._lock:
            if not self._get_config()["native"]:
                return
            decky.logger.info(f"restarting native overlay ({reason})")
            self.stop_native()
            if reason == "heartbeat":
                self._native_restart_delay = min(
                    60.0, max(5.0, self._native_restart_delay * 2)
                )
                self._last_native_spawn = time.time()
            else:
                self.reset_spawn_backoff()
            self.ensure_native()

    def native_heartbeat_age(self):
        try:
            return max(0.0, time.time() - os.path.getmtime(self._native_state_file))
        except OSError:
            return None

    def native_heartbeat_stale(self):
        # Give a fresh process time to create the file before judging it.
        if time.time() - self._native_last_start < NATIVE_HEARTBEAT_STALE:
            return False
        age = self.native_heartbeat_age()
        return age is None or age > NATIVE_HEARTBEAT_STALE

    def restart_native_if_stale(self):
        with self._lock:
            if not self.native_heartbeat_stale():
                return False
            age = self.native_heartbeat_age()
            age_desc = f"{age:.0f}s" if age is not None else "missing"
            decky.logger.warning(
                f"native overlay heartbeat stale ({age_desc}); restarting"
            )
            self.restart_native_sync("heartbeat")
            return True

    def restart_if_boot_stale(self, min_age=5.0):
        """Restart a boot-spawned renderer that has never painted a frame yet."""
        with self._lock:
            if not self._get_config()["native"]:
                return False
            if not self.native_state()["running"]:
                return False
            if self._native_last_start <= 0 or time.time() - self._native_last_start < min_age:
                return False
            try:
                with open(self._native_state_file, encoding="utf-8") as f:
                    state = json.load(f)
            except (OSError, ValueError):
                return False
            if int(state.get("frames") or 0) > 0:
                return False
            decky.logger.info(
                "native overlay spawned at boot with 0 frames; restarting on ui-ready"
            )
            self.restart_native_sync("ui-ready")
            return True

    def rotate_log_if_needed(self, live=False):
        """Cap native.log at LOG_MAX_BYTES (+ one .1 backup), even while running."""
        try:
            size = os.path.getsize(self._native_log)
        except OSError:
            return
        if size <= self.LOG_MAX_BYTES:
            return
        try:
            if not live:
                os.replace(self._native_log, self._native_log + ".1")
                return
            tmp = self._native_log + ".1.tmp"
            with open(self._native_log, "rb") as src:
                if size > self.LOG_MAX_BYTES:
                    src.seek(size - self.LOG_MAX_BYTES)
                data = src.read()
            with open(tmp, "wb") as dst:
                dst.write(data)
            os.replace(tmp, self._native_log + ".1")
            os.truncate(self._native_log, 0)
        except OSError:
            pass

    def ensure_native(self):
        """Keep one native renderer alive while the setting is enabled."""
        with self._lock:
            cfg = self._get_config()
            if not cfg["native"]:
                self.stop_native()
                return
            proc = self._native_proc
            if proc is not None:
                code = proc.poll()
                if code is None:
                    if not self.restart_native_if_stale():
                        self.rotate_log_if_needed(live=True)
                    return
                self._native_proc = None
                self._native_exit = code
                if code != 0:
                    lifetime = time.time() - self._native_last_start
                    if lifetime < 15:
                        self._native_restart_delay = min(
                            60.0, max(5.0, self._native_restart_delay * 2)
                        )
                    else:
                        self._native_restart_delay = 5.0
                    self._native_error = f"exited ({code})"
                    decky.logger.warning(
                        f"native overlay exited code={code} "
                        f"after {lifetime:.1f}s; next try in "
                        f"{self._native_restart_delay:.0f}s: {self.native_tail(3)}"
                    )
            if self._native_pid:
                if self._is_overlay_pid(self._native_pid):
                    if not self.restart_native_if_stale():
                        self.rotate_log_if_needed(live=True)
                    return  # adopted renderer from a previous plugin instance
                self._native_pid = None
                try:
                    os.unlink(self._native_pid_file)
                except OSError:
                    pass
            if time.time() - self._last_native_spawn < self._native_restart_delay:
                return
            self.install_native_runtime()
            binary = self.native_binary()
            if not os.path.exists(binary):
                self._last_native_spawn = time.time()
                self._native_error = f"binary not found at {binary}"
                decky.logger.warning(self._native_error)
                return
            try:
                os.chmod(binary, 0o755)
            except OSError:
                pass
            self._last_native_spawn = time.time()
            self._native_last_start = self._last_native_spawn
            self._native_started = self._last_native_spawn
            try:
                # Do not let a previous renderer's heartbeat mask a hung new one.
                os.unlink(self._native_state_file)
            except OSError:
                pass
            env = PluginPaths.spawn_env()
            if not env.get("DISPLAY"):
                env["DISPLAY"] = ":0"
            if cfg["token"]:
                env["CORNERMAN_TOKEN"] = cfg["token"]
            else:
                env.pop("CORNERMAN_TOKEN", None)
            try:
                os.makedirs(os.path.dirname(self._native_log), exist_ok=True)
                self.rotate_log_if_needed(live=False)
                args = [
                    binary,
                    "--url",
                    cfg["url"],
                    "--opacity",
                    str(cfg["native_opacity"]),
                    "--state-file",
                    self._native_state_file,
                ]
                if cfg.get("debug") or PluginPaths.debug_enabled():
                    args.append("--verbose")
                if (
                    PluginPaths.cm_env(env, "KEEP_MAPPED", "").strip().lower()
                    in ("1", "true", "yes", "on")
                ):
                    args.append("--keep-mapped")
                else:
                    # Let gamescope composite the transparent frame before unmap.
                    args += ["--hide-grace-ms", "250"]
                with open(self._native_log, "ab") as out:
                    self._native_proc = subprocess.Popen(
                        args,
                        env=env,
                        cwd=PluginPaths.plugin_dir(),
                        stdout=out,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                self._native_error = None
                self._native_exit = None
                with open(self._native_pid_file, "w", encoding="utf-8") as f:
                    f.write(str(self._native_proc.pid))
                decky.logger.info(
                    f"started native overlay pid={self._native_proc.pid} "
                    f"({self._native_log})"
                )
            except OSError as e:
                self._native_error = str(e)
                decky.logger.error(f"could not start native overlay: {e}")

    def get_native_status(self):
        with self._lock:
            state = self.native_state()
            state["log_tail"] = self.native_tail()
            try:
                with open(self._native_state_file, encoding="utf-8") as f:
                    state["state"] = json.load(f)
            except (OSError, ValueError):
                state["state"] = None
            return state
