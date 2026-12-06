"""SSH known_hosts probing and pinning helpers for Rex SSH endpoints."""

import fcntl
import os
import shlex
import subprocess

from .endpoint import Endpoint

_SSH_ARG_OPTS = set("BbcDEeFIiJLlmOopQRSWw")
_SAFE_SSH_O_KEYS = {
    "addressfamily",
    "bindaddress",
    "certificatefile",
    "connecttimeout",
    "globalknownhostsfile",
    "hostkeyalias",
    "hostname",
    "identitiesonly",
    "identityfile",
    "ipqos",
    "port",
    "proxyjump",
    "serveralivecountmax",
    "serveraliveinterval",
    "stricthostkeychecking",
    "user",
    "userknownhostsfile",
}
_SSH_KEY_RANK = {
    "ssh-ed25519": 0,
    "ecdsa-sha2-nistp256": 1,
    "ecdsa-sha2-nistp384": 2,
    "ecdsa-sha2-nistp521": 3,
    "ssh-rsa": 4,
}


class SshKnownHosts:
    """SSH target extraction, host key probing, and known_hosts pinning."""

    @classmethod
    def extract_ssh_options(cls, command):
        """Extract `(target, port, safe_ssh_opts)` from an `ssh ...` command, or None."""
        if isinstance(command, str):
            try:
                argv = shlex.split(command)
            except ValueError:
                return None
        elif isinstance(command, (list, tuple)):
            argv = [str(x) for x in command]
        else:
            return None
        if not argv:
            return None
        exe = os.path.basename(argv[0])
        if exe != "ssh":
            return None

        explicit_port = None
        ssh_opts = []
        dest = None
        i = 1
        while i < len(argv):
            tok = argv[i]
            if tok == "--":
                if i + 1 < len(argv):
                    dest = argv[i + 1]
                break
            if tok.startswith("-") and len(tok) > 1:
                k = 1
                while k < len(tok):
                    ch = tok[k]
                    if ch in _SSH_ARG_OPTS:
                        if k + 1 < len(tok):
                            optarg = tok[k + 1:]
                        elif i + 1 < len(argv):
                            i += 1
                            optarg = argv[i]
                        else:
                            optarg = ""
                        if ch == "p" and optarg:
                            try:
                                explicit_port = int(optarg)
                            except ValueError:
                                pass
                        elif ch in ("F", "J") and optarg:
                            if not any(ord(c) < 0x20 or ord(c) == 0x7F for c in optarg):
                                if ch == "F" or not optarg.startswith("-"):
                                    ssh_opts.extend([f"-{ch}", optarg])
                        elif ch == "o" and optarg:
                            key = optarg.split("=", 1)[0].strip().lower()
                            if key in _SAFE_SSH_O_KEYS and not any(
                                ord(c) < 0x20 or ord(c) == 0x7F for c in optarg
                            ):
                                ssh_opts.extend(["-o", optarg])
                        break
                    k += 1
                i += 1
                continue
            dest = tok
            break

        if not dest:
            return None
        if dest.startswith("ssh://"):
            try:
                ep = Endpoint.parse_endpoint(dest)
            except ValueError:
                return None
            return (ep["target"], explicit_port or ep.get("port"), ssh_opts)
        try:
            Endpoint.validate_ssh_token(dest, "target")
        except ValueError:
            return None
        return (dest, explicit_port, ssh_opts)

    @classmethod
    def extract_ssh_target(cls, command):
        """Extract `(target, port)` from an `ssh ...` command string/argv, or None."""
        parsed = cls.extract_ssh_options(command)
        if parsed is None:
            return None
        return (parsed[0], parsed[1])

    @staticmethod
    def _expand_paths(raw):
        out = []
        if not raw or raw.lower() == "none":
            return out
        try:
            items = shlex.split(raw)
        except ValueError:
            items = raw.split()
        for item in items:
            if item and item.lower() != "none":
                expanded = os.path.expanduser(item)
                if expanded in ("/dev/null", os.devnull):
                    continue
                out.append(expanded)
        return out

    @classmethod
    def resolve_ssh_host(cls, target, port=None, timeout=5.0, ssh_opts=None):
        """Resolve effective SSH host, port, and known_hosts paths via `ssh -G`."""
        target_str = Endpoint.validate_ssh_token(target, "target")
        cmd = ["ssh", "-G"]
        if ssh_opts:
            cmd.extend(str(x) for x in ssh_opts)
        if port:
            cmd.extend(["-p", str(int(port))])
        cmd.extend(["--", target_str])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"ssh -G failed for {target_str}: {err or res.returncode}")

        cfg = {}
        for line in res.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2:
                cfg.setdefault(parts[0].lower(), parts[1].strip())

        fallback_host = target_str.rsplit("@", 1)[-1]
        hostname = Endpoint.validate_ssh_token(cfg.get("hostname") or fallback_host, "hostname")
        try:
            eff_port = int(cfg.get("port") or port or 22)
        except ValueError:
            eff_port = int(port or 22)
        alias = cfg.get("hostkeyalias") or ""
        check_host = alias if alias and alias.lower() != "none" else hostname
        Endpoint.validate_ssh_token(check_host, "host")
        host_token = check_host if eff_port == 22 else f"[{check_host}]:{eff_port}"

        user_kh = cls._expand_paths(cfg.get("userknownhostsfile", "~/.ssh/known_hosts"))
        global_kh = cls._expand_paths(cfg.get("globalknownhostsfile", ""))
        primary_kh = user_kh[0] if user_kh else os.path.expanduser("~/.ssh/known_hosts")
        return {
            "target": target_str,
            "hostname": hostname,
            "port": eff_port,
            "host_token": host_token,
            "strict": (cfg.get("stricthostkeychecking") or "ask").lower(),
            "proxyjump": cfg.get("proxyjump") or "none",
            "proxycommand": cfg.get("proxycommand") or "none",
            "primary_known_hosts": primary_kh,
            "all_known_hosts": user_kh + global_kh,
        }

    @staticmethod
    def is_ssh_host_known(host_token, known_hosts_files):
        """Return True if `host_token` already has an entry in any known_hosts file."""
        token = Endpoint.validate_ssh_token(host_token, "host")
        for path in known_hosts_files:
            if not path or path in ("/dev/null", os.devnull) or not os.path.isfile(path):
                continue
            res = subprocess.run(
                ["ssh-keygen", "-F", token, "-f", path],
                capture_output=True, text=True, timeout=3.0,
            )
            if res.returncode == 0 and res.stdout.strip():
                return True
        return False

    @classmethod
    def _parse_and_fingerprint(cls, line, timeout=3.0):
        text = str(line or "").strip()
        if not text or any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
            raise ValueError("invalid SSH known_hosts key line")
        parts = text.split()
        if len(parts) < 3:
            raise ValueError("invalid SSH known_hosts key line")
        host_token, key_type, key_b64 = parts[0], parts[1], parts[2]
        Endpoint.validate_ssh_token(host_token, "host")
        if host_token.startswith("@") or any(ch in host_token for ch in "*?!,|"):
            raise ValueError(f"invalid SSH known_hosts host pattern: {host_token!r}")
        if key_type not in _SSH_KEY_RANK:
            raise ValueError(f"unsupported SSH key type: {key_type!r}")
        normalized = f"{host_token} {key_type} {key_b64}"
        res = subprocess.run(
            ["ssh-keygen", "-lf", "-", "-E", "sha256"],
            input=normalized + "\n",
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            raise ValueError(f"invalid SSH public key: {err or res.returncode}")
        fp = ""
        for tok in res.stdout.split():
            if tok.startswith("SHA256:"):
                fp = tok
                break
        if not fp:
            raise ValueError("could not extract SHA256 fingerprint from ssh-keygen")
        return (host_token, key_type, key_b64, fp)

    @classmethod
    def fingerprint_key_line(cls, line, timeout=3.0):
        """Validate a single known_hosts line and return `(host_token, key_type, sha256)`."""
        host_token, key_type, _, fp = cls._parse_and_fingerprint(line, timeout=timeout)
        return (host_token, key_type, fp)

    @classmethod
    def probe_unknown_ssh_host(cls, target, port=None, timeout=6.0, ssh_opts=None):
        """Check if `target` is unknown in known_hosts; if so, scan its key & fingerprint."""
        info = cls.resolve_ssh_host(target, port=port, timeout=timeout, ssh_opts=ssh_opts)
        host_token = info["host_token"]
        if info["strict"] in ("no", "off") or cls.is_ssh_host_known(host_token, info["all_known_hosts"]):
            return {"known": True, "host": host_token}
        if info["proxyjump"].lower() != "none" or info["proxycommand"].lower() != "none":
            raise RuntimeError(
                f"cannot scan host key for {host_token} through ProxyJump/ProxyCommand; "
                "connect once in a terminal"
            )
        hostname = Endpoint.validate_ssh_token(info["hostname"], "hostname")
        scan_secs = max(1, int(round(min(timeout, 10.0))))
        cmd = [
            "ssh-keyscan",
            "-T", str(scan_secs),
            "-p", str(info["port"]),
            "-t", "ed25519,ecdsa,rsa",
            hostname,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 2.0)
        candidates = []
        for raw in (res.stdout or "").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 3:
                continue
            ktype, kb64 = parts[1], parts[2]
            candidates.append((_SSH_KEY_RANK.get(ktype, 99), ktype, kb64))
        if not candidates:
            err = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(
                f"could not scan SSH host key for {host_token}: {err or 'unreachable'}"
            )
        candidates.sort(key=lambda item: item[0])
        _, ktype, kb64 = candidates[0]
        normalized_line = f"{host_token} {ktype} {kb64}"
        _, verified_type, fingerprint = cls.fingerprint_key_line(normalized_line)
        return {
            "known": False,
            "host": host_token,
            "hostname": info["hostname"],
            "port": info["port"],
            "key_type": verified_type,
            "fingerprint": fingerprint,
            "known_hosts_line": normalized_line,
            "known_hosts_file": info["primary_known_hosts"],
        }

    @classmethod
    def trust_ssh_host_key(cls, known_hosts_line, expected_fingerprint="", known_hosts_file=None):
        """Pin and append a verified known_hosts entry without overwriting existing hosts."""
        exp_fp = str(expected_fingerprint or "").strip()
        if not exp_fp:
            raise ValueError("expected_fingerprint required")
        host_token, key_type, key_b64, fp = cls._parse_and_fingerprint(known_hosts_line)
        if fp != exp_fp:
            raise ValueError("SSH host fingerprint mismatch")

        ssh_dir = os.path.realpath(os.path.expanduser("~/.ssh"))
        raw_target = os.path.expanduser(known_hosts_file or "~/.ssh/known_hosts")
        if os.path.islink(raw_target):
            raise ValueError("known_hosts_file must not be a symlink")
        target_file = os.path.realpath(raw_target)
        if os.path.commonpath([ssh_dir, target_file]) != ssh_dir or target_file == ssh_dir:
            raise ValueError("known_hosts_file must be inside ~/.ssh/")
        if not os.path.basename(target_file).startswith("known_hosts"):
            raise ValueError("known_hosts_file must be a known_hosts file")
        if os.path.exists(target_file) and not os.path.isfile(target_file):
            raise ValueError("known_hosts_file must be a regular file")

        parent = os.path.dirname(target_file)
        if parent:
            os.makedirs(parent, mode=0o700, exist_ok=True)
        fd = os.open(target_file, os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "r+b") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                if cls.is_ssh_host_known(host_token, [target_file]):
                    raise ValueError(
                        f"host {host_token} already exists in known_hosts; refusing to overwrite"
                    )
                f.seek(0, os.SEEK_END)
                needs_nl = False
                if f.tell() > 0:
                    f.seek(-1, os.SEEK_END)
                    needs_nl = f.read(1) != b"\n"
                line_out = ("\n" if needs_nl else "") + f"{host_token} {key_type} {key_b64}\n"
                f.seek(0, os.SEEK_END)
                f.write(line_out.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return {
            "ok": True,
            "host": host_token,
            "key_type": key_type,
            "fingerprint": fp,
            "file": target_file,
        }
