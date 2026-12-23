"""Errors shared by routing and execution backends."""


class BackendError(RuntimeError):
    """A request was not delivered, or the backend returned a definite failure."""


class FatalToolError(BackendError):
    """A host operation failed and the current Worker turn must stop."""
