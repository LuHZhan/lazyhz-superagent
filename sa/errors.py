"""Errors shared by routing and execution backends."""


class BackendError(RuntimeError):
    """A request was not delivered, or the backend returned a definite failure."""
