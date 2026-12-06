"""Sessions registry managing local pty sessions and optional Rex remote sessions."""

import signal
import threading

from .errors import ConflictError
from .session import Session


class Sessions:
    """Thread-safe registry of local and remote Cornerman sessions."""

    def __init__(self, rex=None, voice=None):
        self._map = {}
        self._lock = threading.Lock()
        self.rex = rex
        self.voice = voice

    def get(self, name):
        with self._lock:
            s = self._map.get(name)
        if s is not None:
            return s
        return self.rex.get_session(name) if self.rex is not None else None

    def spawn(self, name, cmd, **kw):
        if "voice" not in kw and self.voice is not None:
            kw["voice"] = self.voice
        with self._lock:
            if name in self._map and self._map[name].is_alive():
                raise ConflictError(name)
            s = Session(name, cmd, **kw)
            self._map[name] = s
            return s

    def names(self):
        with self._lock:
            names = list(self._map)
        if self.rex is not None:
            for name in self.rex.all_sessions():
                if name not in names:
                    names.append(name)
        return names

    def any_alive(self):
        with self._lock:
            local = list(self._map.values())
        if any(s.is_alive() for s in local):
            return True
        if self.rex is not None:
            return any(s.is_alive() for s in self.rex.all_sessions().values())
        return False

    def summary(self):
        """One row per known session for the QAM picker (lock order: map, session)."""
        def row_for(name, s):
            st = s.status()
            row = {
                "session": name,
                "alive": st["alive"],
                "exit": st["exit"],
                "records": len(st["records"]),
                "worst": s.worst(),
                "finished": st.get("finished"),
                "theme": st.get("theme", "dark"),
            }
            extra = getattr(s, "summary_extra", None)
            if callable(extra):
                row.update(extra())
            return row

        with self._lock:
            local_items = list(self._map.items())
        local_rows = sorted(
            (row_for(name, s) for name, s in local_items),
            key=lambda row: row["session"],
        )
        # Preserve official Rex session / window / tab order rather than sorting
        # alphabetically by the opaque Cornerman session key.
        rex_rows = (
            [row_for(name, s) for name, s in self.rex.all_sessions().items()]
            if self.rex is not None else []
        )
        return local_rows + rex_rows

    def kill(self, name):
        s = self.get(name)
        return bool(s and s.kill())

    def stop_all(self, sig=signal.SIGHUP):
        """Hang up every live pty child (daemon shutdown/version replacement)."""
        with self._lock:
            items = list(self._map.values())
        for s in items:
            s.stop(sig)
        if self.rex is not None:
            self.rex.stop_all()
