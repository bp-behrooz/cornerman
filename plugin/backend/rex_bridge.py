"""Rex host CRUD, SSH host verification/trust, and remote session spawning."""

import asyncio
import hashlib
import re

from backend.config_store import ConfigStore, MAX_REX_HOSTS
from backend.http_client import DaemonHttpClient
from backend.paths import PluginPaths


class RexBridge:
    """Manage remote Rex servers and SSH host trust checks."""

    def __init__(self, get_config, set_config, set_rex_applied, http=None):
        self._get_config = get_config
        self._set_config = set_config
        self._set_rex_applied = set_rex_applied
        self._http = http or DaemonHttpClient()
        self._lock = None

    def _mutation_lock(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def get_rex_hosts(self, run_fn):
        cfg = self._get_config()
        saved = list(cfg.get("rex_hosts") or [])
        live_map = {}
        try:
            res = await run_fn(
                self._http.http_json,
                f"{cfg['url']}/rex/hosts",
                cfg["token"],
                None,
                2,
            )
            for item in (res or {}).get("hosts") or []:
                live_map[item.get("id")] = item
        except Exception:
            pass
        hosts = []
        for h in saved:
            live = live_map.get(h["id"]) or {}
            hosts.append(
                {
                    **h,
                    "connected": bool(live.get("connected", False)),
                    "server_version": live.get("server_version"),
                    "error": live.get("error"),
                    "blocks": live.get("blocks", 0),
                }
            )
        return {"hosts": hosts}

    def check_ssh_payload(self, payload):
        cfg = self._get_config()
        try:
            return self._http.http_json(
                f"{cfg['url']}/ssh/check",
                cfg["token"],
                payload,
                8,
            )
        except Exception:
            return None

    async def check_ssh_host(self, run_fn, endpoint="", command=""):
        cfg = self._get_config()
        payload = {}
        if endpoint:
            payload["endpoint"] = str(endpoint)
        if command:
            payload["command"] = str(command)
        try:
            return await run_fn(
                self._http.http_json,
                f"{cfg['url']}/ssh/check",
                cfg["token"],
                payload,
                8,
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def trust_ssh_host(
        self, run_fn, known_hosts_line, fingerprint="", known_hosts_file=""
    ):
        cfg = self._get_config()
        payload = {
            "known_hosts_line": str(known_hosts_line or ""),
            "fingerprint": str(fingerprint or ""),
            "known_hosts_file": str(known_hosts_file or ""),
        }
        try:
            return await run_fn(
                self._http.http_json,
                f"{cfg['url']}/ssh/trust",
                cfg["token"],
                payload,
                5,
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def save_rex_host(self, run_fn, label, endpoint, host_id=""):
        label = str(label or "").strip()[:64]
        endpoint = str(endpoint or "").strip()[:256]
        if not label:
            return {"ok": False, "error": "label required"}
        if not endpoint:
            return {"ok": False, "error": "endpoint required"}
        if not re.match(r"^(?:https?|unix)://", endpoint, re.I):
            check = await run_fn(
                self.check_ssh_payload,
                {"endpoint": endpoint},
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
        async with self._mutation_lock():
            spath = PluginPaths.settings_path()
            cfg = ConfigStore.load_config(spath)
            existing = cfg.get("rex_hosts") or []
            hid = str(host_id or "").strip()[:32] or hashlib.sha256(
                endpoint.encode("utf-8")
            ).hexdigest()[:10]
            if any(
                h["label"].lower() == label.lower() and h["id"] != hid
                for h in existing
            ):
                return {"ok": False, "error": f"label '{label}' already exists"}
            hosts = [h for h in existing if h["id"] != hid]
            if len(hosts) >= MAX_REX_HOSTS:
                return {"ok": False, "error": f"at most {MAX_REX_HOSTS} Rex servers"}
            entry = {"id": hid, "label": label, "endpoint": endpoint}
            hosts.append(entry)
            hosts.sort(key=lambda h: h["label"].lower())
            live_cfg = self._get_config()
            try:
                res = await run_fn(
                    self._http.http_json,
                    f"{live_cfg['url']}/rex/hosts",
                    live_cfg["token"],
                    entry,
                    5,
                )
            except Exception as e:
                return {"ok": False, "error": self._http.error_message(e)}
            updated = ConfigStore.save_config(spath, rex_hosts=hosts)
            self._set_config(updated)
            self._set_rex_applied(
                tuple(
                    (h["id"], h["label"], h["endpoint"])
                    for h in updated["rex_hosts"]
                )
            )
            return {**updated, "ok": True, "host": res.get("host", entry)}

    async def delete_rex_host(self, run_fn, host_id):
        hid = str(host_id or "").strip()
        async with self._mutation_lock():
            spath = PluginPaths.settings_path()
            cfg = ConfigStore.load_config(spath)
            hosts = [h for h in (cfg.get("rex_hosts") or []) if h["id"] != hid]
            if len(hosts) == len(cfg.get("rex_hosts") or []):
                return {"ok": False, "error": "no such Rex server"}
            updated = ConfigStore.save_config(spath, rex_hosts=hosts)
            self._set_config(updated)
            self._set_rex_applied(
                tuple(
                    (h["id"], h["label"], h["endpoint"])
                    for h in updated["rex_hosts"]
                )
            )
            try:
                await run_fn(
                    self._http.http_json,
                    f"{updated['url']}/rex/hosts/remove",
                    updated["token"],
                    {"id": hid},
                    3,
                )
            except Exception as e:
                self._set_rex_applied(None)
                return {
                    **updated,
                    "ok": True,
                    "warning": self._http.error_message(e),
                }
            return {**updated, "ok": True}

    async def test_rex_host(self, run_fn, endpoint):
        endpoint = str(endpoint or "").strip()
        if not endpoint:
            return {"ok": False, "error": "endpoint required"}
        cfg = self._get_config()
        try:
            return await run_fn(
                self._http.http_json,
                f"{cfg['url']}/rex/hosts/test",
                cfg["token"],
                {"endpoint": endpoint},
                15,
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}

    async def spawn_rex_session(
        self, run_fn, host_id, command="", cwd="", label=""
    ):
        cfg = self._get_config()
        payload = {"host_id": str(host_id or "").strip()}
        if command:
            payload["cmd"] = str(command)
        if cwd:
            payload["cwd"] = str(cwd)
        if label:
            payload["label"] = str(label)
        try:
            return await run_fn(
                self._http.http_json,
                f"{cfg['url']}/rex/spawn",
                cfg["token"],
                payload,
                12,
            )
        except Exception as e:
            return {"ok": False, "error": self._http.error_message(e)}
