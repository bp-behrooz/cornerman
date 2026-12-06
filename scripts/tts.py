#!/usr/bin/env python3
"""Speak one line for the daemon's TTS.

    CORNERMAN_TTS_CMD="<venv python> <plugin>/scripts/tts.py {text}"

Engine order: piper with a downloaded voice, then espeak-ng/espeak, then
spd-say. The synthesized WAV is played with CORNERMAN_TTS_PLAYER, else the first
of pw-play/paplay/aplay.

    scripts/tts.py --out /tmp/x.wav "hello"   # synthesize only (tests/debug)
"""
import array
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path


def cm_env(env, suffix, default=""):
    """Read CORNERMAN_<suffix>, falling back to legacy CORNEMAN_<suffix>."""
    env = env if env is not None else os.environ
    for prefix in ("CORNERMAN_", "CORNEMAN_"):
        val = env.get(prefix + suffix)
        if val is not None and val != "":
            return val
    return default

ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
URL_RE = re.compile(r"\b(?:https?|ftp)://\S+", re.I)
CODE_RE = re.compile(r"```.*?```", re.S)
INLINE_RE = re.compile(r"`([^`]*)`")
LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
MARK_RE = re.compile(r"[*_#>|~]+")


def clean(text):
    """Strip terminal/markdown noise so the voice says words, not syntax."""
    text = OSC_RE.sub(" ", text or "")
    text = ANSI_RE.sub(" ", text)
    text = CODE_RE.sub(" ", text)
    text = INLINE_RE.sub(r"\1", text)
    text = LINK_RE.sub(r"\1", text)
    text = URL_RE.sub(" link ", text)
    text = MARK_RE.sub(" ", text)
    text = "".join(ch if ch >= " " or ch in "\n\t" else " " for ch in text)
    return " ".join(text.split())


def volume(env=None):
    try:
        return max(0, min(100, int(cm_env(env, "TTS_VOLUME", "80"))))
    except (TypeError, ValueError):
        return 80


def language(env=None):
    return cm_env(env, "TTS_LANG", "en-us").strip() or "en-us"


def apply_gain(path, percent):
    """Scale a 16-bit PCM WAV in place; no external audioop dependency."""
    percent = max(0, min(100, int(percent)))
    if percent >= 100:
        return
    try:
        with wave.open(str(path), "rb") as src:
            params = src.getparams()
            frames = src.readframes(src.getnframes())
        if params.sampwidth != 2:
            return
        samples = array.array("h")
        samples.frombytes(frames)
        for i, value in enumerate(samples):
            samples[i] = max(-32768, min(32767, int(value * percent / 100)))
        fd, tmp = tempfile.mkstemp(
            dir=Path(path).parent, prefix="cornerman-gain-", suffix=".wav"
        )
        os.close(fd)
        try:
            with wave.open(tmp, "wb") as dst:
                dst.setparams(params)
                dst.writeframes(samples.tobytes())
            os.replace(tmp, path)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    except (OSError, wave.Error, ValueError):
        pass


def voice_path(env=None):
    env = env if env is not None else os.environ
    share = env.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    base = Path(cm_env(env, "VOICES") or Path(share) / "cornerman" / "voices")
    explicit = cm_env(env, "TTS_VOICE", "").strip()
    names = ([explicit] if explicit else []) + [
        "en_US-lessac-medium", "en_US-amy-medium", "en_US-ryan-medium",
    ]
    for name in names:
        if not name:
            continue
        # Accept either a bare voice name or a full .onnx path.
        path = Path(name)
        if path.suffix == ".onnx" and path.exists():
            return path
        model = base / f"{name}.onnx"
        if model.exists():
            return model
    return None


def piper_bin():
    """Find the piper console script even if PATH is minimal.

    The installer may target a venv (`sys.executable`'s bin), a user install
    (`~/.local/bin`), or the interpreter's configured scripts dir. The plugin
    spawns the daemon with a scrubbed PATH, so `shutil.which` alone is not
    reliable.
    """
    override = cm_env(None, "PIPER", "").strip()
    if override:
        return override if Path(override).exists() else shutil.which(override)
    candidates = [Path(sys.executable).with_name("piper")]
    try:
        import sysconfig
        scripts = sysconfig.get_path("scripts")
        if scripts:
            candidates.append(Path(scripts) / "piper")
    except (ImportError, KeyError):
        pass
    candidates.append(Path(sys.prefix) / "bin" / "piper")
    candidates.append(Path.home() / ".local" / "bin" / "piper")
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return shutil.which("piper")


def player():
    override = cm_env(None, "TTS_PLAYER")
    if override:
        return shlex.split(override)
    for name in ("pw-play", "paplay", "aplay"):
        found = shutil.which(name)
        if found:
            return [found]
    return None


def piper_command(model, out):
    """Command that synthesizes `text` to `out`, or None if Piper is absent."""
    piper = piper_bin()
    if piper:
        return [piper, "--model", str(model), "--output_file", str(out)]
    # Some package layouts only expose `python -m piper`.
    try:
        import importlib.util
        if importlib.util.find_spec("piper") is not None:
            return [sys.executable, "-m", "piper", "--model", str(model),
                    "--output_file", str(out)]
    except (ImportError, ValueError):
        pass
    return None


def synthesize(text, out, percent=80):
    """Write `text` to `out` as a WAV.

    Returns True when WAV was written, False when spoken directly (spd-say),
    or None when cleaned text is empty.
    """
    text = clean(text)
    if not text:
        return None
    model = voice_path()
    command = piper_command(model, out) if model else None
    if command:
        try:
            subprocess.run(command, input=text, text=True, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            apply_gain(out, percent)
            return True
        except (subprocess.CalledProcessError, OSError):
            pass
    lang = language()
    for name in ("espeak-ng", "espeak"):
        exe = shutil.which(name)
        if exe:
            try:
                subprocess.run([exe, "-w", str(out), "-v", lang, "-s", "165", "--", text],
                               check=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
                apply_gain(out, percent)
                return True
            except (subprocess.CalledProcessError, OSError):
                pass
    spd = shutil.which("spd-say")
    if spd:
        subprocess.run([spd, "-w", "-l", lang.split("-")[0],
                        "-i", str(percent), "--", text], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return False
    raise SystemExit("no TTS engine: pip install piper-tts, or install espeak-ng")


def main(argv):
    out = None
    if argv[:1] == ["--out"] and len(argv) >= 2:
        out = Path(argv[1])
        argv = argv[2:]
    text = " ".join(argv).strip()
    if not text:
        return 0
    temp = None
    if out is None:
        fd, path = tempfile.mkstemp(prefix="cornerman-tts-", suffix=".wav")
        os.close(fd)
        temp = Path(path)
        out = temp
    try:
        result = synthesize(text, out, volume())
        if result is None:
            return 0
        if result is False:
            if temp is None:
                print("no WAV-capable TTS engine (only spd-say available)", file=sys.stderr)
                return 1
            return 0
        if temp is not None:
            play = player()
            if play:
                try:
                    res = subprocess.run(play + [str(out)], check=False,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError as exc:
                    print(f"audio player failed: {exc}", file=sys.stderr)
                    return 1
                if res.returncode != 0:
                    return res.returncode
            else:
                print("no audio player (pw-play/paplay/aplay)", file=sys.stderr)
                return 1
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
