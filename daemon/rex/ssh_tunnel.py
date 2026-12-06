"""SSH socket tunnel (mirrors `rex -S ssh://...`)."""

import json
import shlex
import socket
import subprocess
import threading
import time

from .endpoint import Endpoint


class SshTunnel:
    """Forwards a remote Rex Unix socket to 127.0.0.1:<local_port> via system ssh."""

    def __init__(self, ep, log=Endpoint.default_log):
        Endpoint.validate_ssh_token(ep.get("target"), "target")
        self.ep = ep
        self.log = log
        self.proc = None
        self.local_port = None
        self.remote_socket = ep.get("socket")
        self._lock = threading.Lock()
        self._closed = False

    def _ssh_base(self):
        cmd = [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=10",
        ]
        if self.ep.get("port"):
            cmd.extend(["-p", str(self.ep["port"])])
        return cmd

    @staticmethod
    def _parse_status_socket(stdout, target):
        try:
            info = json.loads(stdout)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"invalid rex server status JSON on {target}: {e}") from e
        sock = None
        endpoint = str(info.get("endpoint") or "")
        if endpoint.startswith("unix://"):
            sock = endpoint[len("unix://"):]
        if not sock:
            for listener in info.get("listeners") or []:
                if listener.get("transport") == "unix" and listener.get("addresses"):
                    sock = listener["addresses"][0]
                    break
        if not sock:
            raise RuntimeError(
                f"could not determine Rex Unix socket on {target} "
                f"(keys={sorted(info.keys())})"
            )
        return sock

    def _run_ssh(self, remote_args, timeout):
        target = Endpoint.validate_ssh_token(self.ep.get("target"), "target")
        cmd = self._ssh_base() + ["--", target] + list(remote_args)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)

    @staticmethod
    def _drain_pipe(pipe):
        if pipe is None:
            return
        try:
            for _ in pipe:
                pass
        except (OSError, ValueError):
            pass

    @staticmethod
    def _terminate_proc(proc):
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        if proc.stdout:
            try:
                proc.stdout.close()
            except OSError:
                pass

    def discover_socket(self, timeout=15.0):
        """Start/probe the remote user's Rex server over SSH and return its Unix socket path."""
        if self.remote_socket:
            return self.remote_socket
        target = self.ep["target"]

        # 1. Shell-agnostic direct invocation (works on bash, zsh, fish, nu, etc.).
        res = self._run_ssh(["rex", "server", "status", "--json"], timeout)
        if res.returncode == 0:
            sock = self._parse_status_socket(res.stdout, target)
            self.remote_socket = sock
            return sock

        first_err = (res.stderr or res.stdout or "").strip()
        if res.returncode == 255:
            raise RuntimeError(f"ssh failed (255): {first_err or 'connection error'}")

        # 2. If rex is on PATH but no server is running yet, start it and retry.
        lower_err = first_err.lower()
        looks_missing = res.returncode == 127 or any(
            m in lower_err for m in ("not found", "unknown command", "no such file")
        )
        if not looks_missing:
            self._run_ssh(["rex", "server", "start"], timeout)
            res2 = self._run_ssh(["rex", "server", "status", "--json"], timeout)
            if res2.returncode == 0:
                sock = self._parse_status_socket(res2.stdout, target)
                self.remote_socket = sock
                return sock
            err2 = (res2.stderr or res2.stdout or "").strip()
            if err2:
                first_err = err2

        # 3. Fallback via /bin/sh -c '...' for non-interactive PATH or missing XDG_RUNTIME_DIR.
        # Keep sh_probe free of single quotes and backslashes so shlex.quote works even under fish.
        sh_probe = (
            'PATH="$HOME/.local/bin:/usr/local/bin:/opt/homebrew/bin:'
            '/run/current-system/sw/bin:$HOME/.nix-profile/bin:$PATH"; '
            'export PATH; '
            'if [ -z "$XDG_RUNTIME_DIR" ] && [ -d "/run/user/$(id -u)" ]; then '
            'export XDG_RUNTIME_DIR="/run/user/$(id -u)"; fi; '
            'command -v rex >/dev/null 2>&1 || { echo "REX_MISSING" >&2; exit 127; }; '
            'rex server status --json || { rex server start >/dev/null 2>&1 && rex server status --json; }'
        )
        res3 = self._run_ssh(["/bin/sh -c " + shlex.quote(sh_probe)], timeout)
        if res3.returncode == 0:
            sock = self._parse_status_socket(res3.stdout, target)
            self.remote_socket = sock
            return sock

        err3 = (res3.stderr or res3.stdout or "").strip()
        if "REX_MISSING" in err3:
            raise RuntimeError(
                f"rex not found on {target} (tried default PATH, ~/.local/bin, "
                f"/usr/local/bin, /opt/homebrew/bin): {first_err or err3}"
            )
        raise RuntimeError(
            f"rex probe failed on {target} ({res3.returncode}): "
            f"{err3 or first_err or 'unknown error'}"
        )

    def open(self, timeout=15.0):
        with self._lock:
            if self._closed:
                raise RuntimeError("ssh tunnel closed")
        remote_sock = self.discover_socket(timeout=timeout)
        port = Endpoint.free_port()
        target = Endpoint.validate_ssh_token(self.ep.get("target"), "target")
        cmd = self._ssh_base() + [
            "-N",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-L", f"127.0.0.1:{port}:{remote_sock}",
            "--",
            target,
        ]
        with self._lock:
            if self._closed:
                raise RuntimeError("ssh tunnel closed")
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        with self._lock:
            if self._closed:
                self._terminate_proc(proc)
                raise RuntimeError("ssh tunnel closed")
            self.proc = proc
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self._closed:
                    raise RuntimeError("ssh tunnel closed")
            if proc.poll() is not None:
                out = ""
                if proc.stdout:
                    try:
                        out = proc.stdout.read().strip()
                    except (OSError, ValueError):
                        pass
                self.close()
                raise RuntimeError(
                    f"ssh tunnel exited ({proc.returncode}): {out or 'failed'}"
                )
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    with self._lock:
                        if self._closed:
                            raise RuntimeError("ssh tunnel closed")
                        self.local_port = port
                    threading.Thread(
                        target=self._drain_pipe, args=(proc.stdout,), daemon=True
                    ).start()
                    return {
                        "scheme": "http", "tls": False,
                        "host": "127.0.0.1", "port": port, "base_path": "",
                    }
            except OSError:
                time.sleep(0.08)
        self.close()
        raise RuntimeError(f"ssh tunnel to {target} timed out")

    def close(self):
        with self._lock:
            self._closed = True
            proc = self.proc
            self.proc = None
            self.local_port = None
        self._terminate_proc(proc)
