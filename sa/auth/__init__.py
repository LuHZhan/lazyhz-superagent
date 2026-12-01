"""SA-owned Sign in with ChatGPT authorization, independent of desktop Codex."""

from .client import AccessGrant, SiwcAuth
from .errors import AuthError

__all__ = ["AccessGrant", "SiwcAuth", "AuthError"]
