"""Rex adapter exception classes."""


class RexApiError(Exception):
    def __init__(self, code, message, status=500):
        self.code = code
        self.status = status
        super().__init__(f"{code}: {message} (status={status})")
