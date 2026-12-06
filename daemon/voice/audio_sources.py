"""PulseAudio/PipeWire source discovery and recorder command resolution."""

import shlex
import shutil
import subprocess
import time

from daemon.core.env import DaemonEnv

RECORDERS = (
    ("pw-record", ["pw-record", "--raw", "--format=s16", "--rate=16000",
                   "--channels=1", "-"]),
    ("parec", ["parec", "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=20"]),
    ("gst-launch-1.0", ["gst-launch-1.0", "-q", "pipewiresrc", "!", "audioconvert", "!",
                        "audio/x-raw,format=S16LE,rate=16000,channels=1", "!", "fdsink", "fd=1"]),
    ("ffmpeg", ["ffmpeg", "-loglevel", "error", "-f", "pulse", "-i", "default",
                "-ar", "16000", "-ac", "1", "-f", "s16le", "-"]),
)


class AudioSources:
    """Microphone source listing, pretty naming, and recorder argv construction."""

    @staticmethod
    def pretty_source_name(name):
        """Fallback label when PipeWire has no Description: turn a node name into words."""
        label = name
        prefixes = ("alsa_input.", "alsa_output.", "alsa_card.",
                    "bluez_input.", "bluez_output.", "usb-")
        changed = True
        while changed:
            changed = False
            for prefix in prefixes:
                if label.startswith(prefix):
                    label = label[len(prefix):]
                    changed = True
                    break
        for suffix in (".mono-fallback", ".stereo-fallback", ".multichannel-input",
                       ".analog-stereo", ".iec958-stereo", ".hdmi-stereo", ".monitor"):
            if label.endswith(suffix):
                label = label[:-len(suffix)]
        label = label.replace("_", " ").replace(".", " ")
        return " ".join(label.split()) or name

    @classmethod
    def parse_pactl_sources(cls, text, descriptions=None):
        """`pactl list short sources` -> [{id, name, label, monitor}]."""
        descriptions = descriptions or {}
        sources = []
        for line in text.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1].strip():
                name = parts[1].strip()
                sources.append({
                    "id": parts[0].strip(),
                    "name": name,
                    "label": descriptions.get(name) or cls.pretty_source_name(name),
                    "monitor": name.endswith(".monitor"),
                })
        return sources

    @staticmethod
    def parse_pactl_descriptions(text):
        """`pactl list sources` -> {source name: Description}."""
        descriptions = {}
        name = None
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("Name:"):
                name = line.partition(":")[2].strip()
            elif line.startswith("Description:") and name:
                descriptions[name] = line.partition(":")[2].strip()
        return descriptions

    @classmethod
    def list_sources(cls, timeout=3):
        """Sources for the mic picker; empty (with a reason) when pactl is absent."""
        pactl = shutil.which("pactl")
        if not pactl:
            return {"sources": [], "default": "", "default_label": "", "sink": "",
                    "error": "pactl not found"}
        try:
            listed = subprocess.run([pactl, "list", "short", "sources"],
                                    capture_output=True, text=True, timeout=timeout)
            detail = subprocess.run([pactl, "list", "sources"],
                                    capture_output=True, text=True, timeout=timeout)
            default = subprocess.run([pactl, "get-default-source"],
                                     capture_output=True, text=True, timeout=timeout)
            sink = subprocess.run([pactl, "get-default-sink"],
                                  capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as e:
            return {"sources": [], "default": "", "default_label": "", "sink": "",
                    "error": str(e)}
        if listed.returncode != 0:
            err = listed.stderr.strip() or f"pactl exited {listed.returncode}"
            return {"sources": [], "default": "", "default_label": "", "sink": "",
                    "error": err}
        default_name = default.stdout.strip()
        sources = cls.parse_pactl_sources(
            listed.stdout, cls.parse_pactl_descriptions(detail.stdout))
        labels = {s["name"]: s["label"] for s in sources}
        return {"sources": sources, "default": default_name,
                "default_label": labels.get(
                    default_name, cls.pretty_source_name(default_name) if default_name else ""),
                "sink": sink.stdout.strip()}

    @staticmethod
    def _recorder_argv(source=None, use_env=True):
        override = DaemonEnv.cm_env(None, "RECORDER")
        if override:
            try:
                return shlex.split(override) or None
            except ValueError as e:
                DaemonEnv.log(f"ptt: invalid CORNERMAN_RECORDER: {e}")
                return None
        if source is None and use_env:
            source = DaemonEnv.cm_env(None, "SOURCE", "")
        source = (source or "").strip()
        if source:
            if shutil.which("pw-record"):
                return ["pw-record", "--raw", "--format=s16", "--rate=16000", "--channels=1",
                        f"--target={source}", "-"]
            if shutil.which("parec"):
                return ["parec", "--format=s16le", "--rate=16000", "--channels=1",
                        "--latency-msec=20", f"--device={source}"]
            if shutil.which("gst-launch-1.0"):
                return ["gst-launch-1.0", "-q", "pipewiresrc",
                        f"target-object={source}", "!", "audioconvert", "!",
                        "audio/x-raw,format=S16LE,rate=16000,channels=1", "!", "fdsink", "fd=1"]
            if shutil.which("ffmpeg"):
                return ["ffmpeg", "-loglevel", "error", "-f", "pulse", "-i", source,
                        "-ar", "16000", "-ac", "1", "-f", "s16le", "-"]
        for name, argv in RECORDERS:
            if shutil.which(name):
                return argv
        return None

    @classmethod
    def recorder_argv(cls, source=None):
        """Recorder command, honoring CORNERMAN_RECORDER and CORNERMAN_SOURCE."""
        return cls._recorder_argv(source)

    @classmethod
    def resolve_source(cls, requested=None, timeout=1.0, retry=0.2):
        """Return a source that exists right now, so sleep/hotplug does not stick."""
        wanted = (requested or DaemonEnv.cm_env(None, "SOURCE", "")).strip()
        if not wanted:
            return None, ""
        if DaemonEnv.cm_env(None, "RECORDER", "").strip():
            return wanted, ""

        def lookup():
            try:
                return cls.list_sources(timeout=timeout)
            except Exception as e:
                return {"sources": [], "default": "", "error": str(e)}

        info = lookup()
        if info.get("error"):
            return wanted, ""
        names = {s["name"] for s in info.get("sources") or []}
        if wanted in names:
            return wanted, ""
        if retry:
            time.sleep(retry)
            info = lookup()
            if info.get("error"):
                return wanted, ""
            names = {s["name"] for s in info.get("sources") or []}
            if wanted in names:
                return wanted, ""
        default = (info.get("default") or "").strip()
        if default and default in names:
            return default, f"source {wanted} missing; using default {default}"
        for s in info.get("sources") or []:
            if not s.get("monitor"):
                return s["name"], f"source {wanted} missing; using {s['name']}"
        return None, f"source {wanted} missing; using engine default"
