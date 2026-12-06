"""Agent CRUD, start/stop, calibration preview, and transient test agent."""

import os
import re
import shlex

from backend.config_store import ConfigStore, MAX_AGENTS
from backend.paths import PluginPaths

CALIBRATION_SESSION = "cornerman_calibration_preview"
TEST_SESSION = "cornerman_test_agent"


class AgentManager:
    """Manage saved Cornerman agents and transient diagnostic sessions."""

    def __init__(
        self,
        get_config,
        set_config,
        session_alive_fn,
        check_ssh_payload_fn,
    ):
        self._get_config = get_config
        self._set_config = set_config
        self._session_alive_fn = session_alive_fn
        self._check_ssh_payload_fn = check_ssh_payload_fn

    def find_agent(self, name):
        return next(
            (a for a in self._get_config()["agents"] if a["name"] == name), None
        )

    async def save_agent(self, name, command, cwd="", session=""):
        """Create or update an agent; a name is required."""
        name = str(name or "").strip()[:64]
        if not name:
            return {"ok": False, "error": "agent name required"}
        command = str(command or "").strip() or "bash"
        cwd = str(cwd or "").strip()
        spath = PluginPaths.settings_path()
        cfg = ConfigStore.load_config(spath)
        existing = next((a for a in cfg["agents"] if a["name"] == name), None)
        agents = [a for a in cfg["agents"] if a["name"] != name]
        if existing is None and len(agents) >= MAX_AGENTS:
            return {"ok": False, "error": f"at most {MAX_AGENTS} agents"}
        used = {a["session"] for a in agents}
        if session:
            session = str(session).strip()[:64]
            if session in (CALIBRATION_SESSION, TEST_SESSION):
                return {"ok": False, "error": f"session {session} is reserved"}
            if session in used:
                return {"ok": False, "error": f"session {session} already used"}
        elif existing:
            session = existing["session"]
        else:
            session = ConfigStore.session_slug(name, used)
        agents.append(
            {"name": name, "command": command, "cwd": cwd, "session": session}
        )
        agents.sort(key=lambda a: a["name"].lower())
        updated = ConfigStore.save_config(spath, agents=agents)
        self._set_config(updated)
        return {**updated, "ok": True, "agent": name}

    async def update_agent(self, old_name, name, command, cwd=""):
        """Edit an agent in place, keeping its session (rename included)."""
        old_name = str(old_name or "").strip()
        name = str(name or "").strip()[:64]
        if not name:
            return {"ok": False, "error": "agent name required"}
        spath = PluginPaths.settings_path()
        cfg = ConfigStore.load_config(spath)
        existing = next((a for a in cfg["agents"] if a["name"] == old_name), None)
        if existing is None:
            return {"ok": False, "error": "no such agent"}
        if name != old_name and any(a["name"] == name for a in cfg["agents"]):
            return {"ok": False, "error": "agent name already exists"}
        agents = [a for a in cfg["agents"] if a["name"] != old_name]
        agents.append(
            {
                "name": name,
                "command": str(command or "").strip() or "bash",
                "cwd": str(cwd or "").strip(),
                "session": existing["session"],
            }
        )
        agents.sort(key=lambda a: a["name"].lower())
        updated = ConfigStore.save_config(spath, agents=agents)
        self._set_config(updated)
        return {**updated, "ok": True, "agent": name}

    async def delete_agent(self, name):
        name = str(name or "").strip()
        spath = PluginPaths.settings_path()
        cfg = ConfigStore.load_config(spath)
        agents = [a for a in cfg["agents"] if a["name"] != name]
        if len(agents) == len(cfg["agents"]):
            return {"ok": False, "error": "no such agent"}
        updated = ConfigStore.save_config(spath, agents=agents)
        self._set_config(updated)
        return {**updated, "ok": True}

    async def duplicate_agent(self, name):
        name = str(name or "").strip()
        cfg = ConfigStore.load_config(PluginPaths.settings_path())
        source = next((a for a in cfg["agents"] if a["name"] == name), None)
        if source is None:
            return {"ok": False, "error": "no such agent"}
        suffix = " copy"
        candidate = name[: 64 - len(suffix)] + suffix
        n = 2
        names = {a["name"] for a in cfg["agents"]}
        while candidate in names:
            num_suffix = f" copy {n}"
            candidate = name[: 64 - len(num_suffix)] + num_suffix
            n += 1
        return await self.save_agent(candidate, source["command"], source["cwd"])

    async def start_agent(self, name, run_fn, spawn_session_fn):
        """Start the agent's pty if needed; there is no active agent."""
        name = str(name or "").strip()
        agent = self.find_agent(name)
        if agent is None:
            return {"ok": False, "error": "no such agent"}
        if await run_fn(self._session_alive_fn, agent["session"]):
            return {
                "ok": True,
                "already": True,
                "session": agent["session"],
                "name": name,
            }
        if re.match(r"^(?:/\S+/)?ssh(?:\s|$)", agent["command"].strip()):
            check = await run_fn(
                self._check_ssh_payload_fn,
                {"command": agent["command"]},
            )
            if (
                check
                and check.get("ok")
                and check.get("ssh")
                and check.get("known") is False
            ):
                return {
                    "ok": False,
                    "error": f"unknown SSH host {check['host']}",
                    "unknown_host": check,
                }
        result = await spawn_session_fn(
            agent["command"], agent["cwd"], agent["session"]
        )
        result.update(name=name, session=agent["session"])
        return result

    async def stop_agent(self, name, stop_session_fn):
        name = str(name or "").strip()
        agent = self.find_agent(name)
        if agent is None:
            return {"ok": False, "error": "no such agent"}
        return await stop_session_fn(agent["session"])

    async def ensure_calibration_session(self, run_fn, spawn_session_fn):
        """A temporary pty so QAM calibration always has a live preview."""
        if await run_fn(self._session_alive_fn, CALIBRATION_SESSION):
            return {"ok": True, "session": CALIBRATION_SESSION, "already": True}
        lines = [
            "Cornerman calibration preview",
            "Adjust QAM width until this panel",
            "meets the sidebar.",
        ]
        script = "printf '%s\\n' " + " ".join(shlex.quote(x) for x in lines)
        script += "; sleep 600"
        result = await spawn_session_fn(
            "sh -c " + shlex.quote(script), "", CALIBRATION_SESSION
        )
        if result.get("ok") is False:
            return result
        result.setdefault("session", CALIBRATION_SESSION)
        return result

    async def stop_calibration_session(self, run_fn, stop_session_fn):
        """Stop the throwaway calibration pty (safe if it is not running)."""
        if not await run_fn(self._session_alive_fn, CALIBRATION_SESSION):
            return {"ok": True, "stopped": False}
        result = await stop_session_fn(CALIBRATION_SESSION)
        result.setdefault("stopped", True)
        return result

    async def spawn_test_agent(self, run_fn, spawn_session_fn):
        """One-press smoke test: a transient diagnostic pty, never an agent."""
        pdir = PluginPaths.plugin_dir()
        base = os.path.join(pdir, "fixtures")
        script = os.path.join(base, "fake_agent.py")
        if not os.path.exists(script):
            # Running from the repo (tests/Desktop Mode) rather than an
            # installed plugin: fixtures sit next to plugin/.
            base = os.path.join(os.path.dirname(pdir), "fixtures")
            script = os.path.join(base, "fake_agent.py")
        if not os.path.exists(script):
            return {"ok": False, "error": f"test agent not installed ({script})"}
        if await run_fn(self._session_alive_fn, TEST_SESSION):
            return {
                "ok": True,
                "already": True,
                "session": TEST_SESSION,
                "name": "Test agent",
            }
        python = PluginPaths.python_executable(PluginPaths.spawn_env())
        command = f"{shlex.quote(python)} -u {shlex.quote(script)}"
        result = await spawn_session_fn(command, base, TEST_SESSION)
        result.update(name="Test agent", session=TEST_SESSION)
        return result

    async def stop_test_agent(self, run_fn, stop_session_fn):
        """Stop the transient diagnostic pty (safe when it is not running)."""
        if not await run_fn(self._session_alive_fn, TEST_SESSION):
            return {"ok": True, "stopped": False, "session": TEST_SESSION}
        result = await stop_session_fn(TEST_SESSION)
        result.update(stopped=True, session=TEST_SESSION)
        return result
