"""Core daemon exception classes."""


class ConflictError(Exception):
    def __init__(self, name):
        self.name = name
        super().__init__(f"session {name!r} already running")
