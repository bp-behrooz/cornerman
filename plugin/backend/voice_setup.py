"""Voice dependency setup script execution, log tailing, and status."""

import asyncio
import os
import subprocess

from backend.paths import PluginPaths


class VoiceSetupManager:
    """Run scripts/setup-voice.sh asynchronously and track its progress."""

    def __init__(self, restart_daemon_fn):
        self._restart_daemon_fn = restart_daemon_fn
        self._proc = None
        self._watch_task = None
        self._state = "idle"
        self._step = ""
        self._error = None
        self._log = os.path.join(
            os.path.dirname(PluginPaths.settings_path()), "voice-setup.log"
        )

    @staticmethod
    def setup_script():
        override = PluginPaths.cm_env(PluginPaths.spawn_env(), "VOICE_SETUP_SCRIPT")
        if override:
            return override
        return os.path.join(PluginPaths.plugin_dir(), "scripts", "setup-voice.sh")

    def log_tail(self, lines=8):
        try:
            with open(self._log, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 8192))
                tail = f.read().decode("utf-8", "replace").splitlines()
            return [line for line in tail if line.strip()][-lines:]
        except OSError:
            return []

    def update_step_from_log(self):
        for line in reversed(self.log_tail(20)):
            if line.startswith("STEP:"):
                step = line[5:].strip()
                if step:
                    self._step = step
                return

    def snapshot(self):
        running = self._state == "running"
        if running and self._proc is not None:
            self.update_step_from_log()
        return {
            "running": running,
            "state": self._state,
            "step": self._step,
            "error": self._error,
            "log_tail": "\n".join(self.log_tail(8)),
        }

    async def watch(self, proc, run_fn):
        try:
            while proc.poll() is None:
                self.update_step_from_log()
                await asyncio.sleep(0.1)
            rc = proc.returncode
            self._proc = None
            self.update_step_from_log()
            if rc == 0:
                self._step = "restarting daemon…"
                await run_fn(self._restart_daemon_fn)
                self._state = "done"
                self._step = "voice support ready"
                self._error = None
            else:
                tail = self.log_tail(6)
                self._state = "error"
                self._error = (
                    tail[-1] if tail else f"setup exited with code {rc}"
                )
        except asyncio.CancelledError:
            if self._proc is proc and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
            self._proc = None
            self._state = "idle"
            self._step = ""
            self._error = None
            raise
        except Exception as e:
            self._proc = None
            self._state = "error"
            self._error = str(e)
        finally:
            self._watch_task = None

    async def stop(self):
        task, self._watch_task = self._watch_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def get_voice_setup(self):
        return self.snapshot()

    async def install_voice(self, run_fn):
        if self._state == "running":
            return {"ok": True, **self.snapshot()}
        script = self.setup_script()
        if not os.path.exists(script):
            msg = f"voice setup script not found at {script}"
            self._state = "error"
            self._error = msg
            return {"ok": False, "error": msg, **self.snapshot()}
        env = PluginPaths.spawn_env()
        pdir = PluginPaths.plugin_dir()
        env.setdefault("CORNERMAN_PLUGIN_DIR", pdir)
        env.setdefault("DECKY_PLUGIN_DIR", pdir)
        try:
            os.makedirs(os.path.dirname(self._log), exist_ok=True)
            log_fh = open(self._log, "wb")
            try:
                proc = subprocess.Popen(
                    ["bash", script],
                    env=env,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                )
            finally:
                log_fh.close()
        except OSError as e:
            self._state = "error"
            self._error = str(e)
            return {"ok": False, "error": str(e), **self.snapshot()}
        self._proc = proc
        self._state = "running"
        self._step = "starting voice setup…"
        self._error = None
        self._watch_task = asyncio.create_task(self.watch(proc, run_fn))
        return {"ok": True, **self.snapshot()}
