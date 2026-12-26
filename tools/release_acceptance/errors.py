"""Shared error type for fail-closed release acceptance checks."""

from __future__ import annotations


class ReleaseAcceptanceError(RuntimeError):
    """Raised when any release acceptance or rollback gate fails."""
