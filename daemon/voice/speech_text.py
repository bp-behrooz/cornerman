"""Speech text sanitization and transcript-to-input helpers."""

import json
import re

from daemon.core.env import DaemonEnv

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
OSC_ESCAPE_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
URL_RE = re.compile(r"\b(?:https?|ftp)://\S+", re.I)
CODE_FENCE_RE = re.compile(r"```.*?```", re.S)
INLINE_CODE_RE = re.compile(r"`([^`]*)`")
MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
MD_MARKERS_RE = re.compile(r"[*_#>|~]+")
SPEAKABLE_RE = re.compile(r"[^\W_]")
SPEECH_WORD_RE = re.compile(r"[^\W_](?:[^\W_]|')*")
YES_RE = re.compile(r"^(?:yes|yeah|yep|y|okay|ok|go ahead|do it|approve|confirm|sure)\b", re.I)
NO_RE = re.compile(r"^(?:no|nope|n|cancel|stop|abort|deny|reject)\b", re.I)


class SpeechText:
    """Sanitizes agent status messages for TTS and maps STT transcripts to input."""

    @staticmethod
    def sanitize_for_speech(msg):
        """Turn terminal/agent output into something a voice can say."""
        text = msg or ""
        text = OSC_ESCAPE_RE.sub(" ", text)
        text = ANSI_ESCAPE_RE.sub(" ", text)
        text = CODE_FENCE_RE.sub(" ", text)
        text = INLINE_CODE_RE.sub(r"\1", text)
        text = MD_LINK_RE.sub(r"\1", text)
        text = URL_RE.sub(" link ", text)
        text = MD_MARKERS_RE.sub(" ", text)
        text = "".join(ch if ch >= " " or ch in "\n\t" else " " for ch in text)
        return " ".join(text.split())

    @classmethod
    def speakable(cls, msg, limit=200):
        """One line, short enough not to lecture the player."""
        text = cls.sanitize_for_speech(msg)
        if not SPEAKABLE_RE.search(text):
            return ""
        if len(text) <= limit:
            return text
        cut = text[:limit].rsplit(" ", 1)[0] or text[:limit]
        return cut + "…"

    @staticmethod
    def speech_text(record):
        """Prefer the record's title+message over a bare generic status word."""
        title = (record.get("title") or "").strip()
        msg = (record.get("msg") or "").strip()
        if title and msg and title.casefold() not in msg.casefold():
            return f"{title}. {msg}"
        return msg or title

    @staticmethod
    def worth_speaking(text):
        """Do not read 'response' aloud; the toast/card already says it."""
        if "?" in text:
            return bool(SPEECH_WORD_RE.search(text))
        return len(SPEECH_WORD_RE.findall(text)) >= 3

    @staticmethod
    def yesno_overrides(env=None):
        """CORNERMAN_YESNO='{"claude": {"yes": "approve", "no": "deny"}}'."""
        raw = DaemonEnv.cm_env(env, "YESNO")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            return {}
        result = {}
        if isinstance(data, dict):
            for app, words in data.items():
                if isinstance(words, dict):
                    result[str(app)] = {k: str(v) for k, v in words.items() if isinstance(v, str)}
        return result

    @staticmethod
    def transcript_input(text, worst, overrides=None):
        """What to type for a transcript (PLAN §4.5)."""
        text = " ".join((text or "").split())
        if not text:
            return ""
        if worst and worst.get("state") == "blocked" and worst.get("kind") == "permission":
            words = (overrides or {}).get(worst.get("app") or "", {})
            if YES_RE.match(text):
                return words.get("yes", "y")
            if NO_RE.match(text):
                return words.get("no", "n")
        return text
