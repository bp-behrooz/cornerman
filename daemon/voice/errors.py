"""Voice subsystem exception classes."""


class NoRecorder(RuntimeError):
    pass


class AlreadyRecording(RuntimeError):
    pass


class RecorderFailed(RuntimeError):
    """The capture process exited before it produced anything."""

    def __init__(self, message):
        super().__init__(message)
        self.error = message
