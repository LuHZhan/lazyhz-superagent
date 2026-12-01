"""Safe authentication errors; no provider payloads or credentials in messages."""

from ..errors import BackendError


class AuthError(BackendError):
    def __init__(self, message: str, *, code: str = "auth_required"):
        super().__init__(message)
        self.code = code
