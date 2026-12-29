"""Run operation errors shared by the controller, workers and artifact readers."""

from __future__ import annotations


class PluginRunError(RuntimeError):
    """Raised when a run operation cannot be completed safely."""

    def __init__(
        self,
        message: str = "",
        *,
        error_code: str | None = None,
        user_message: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.user_message = user_message


class PluginRunPendingError(PluginRunError):
    """Raised when a safe retry can continue an operation already in progress."""


class PluginRunNotAppliedError(PluginRunError):
    """A preflight rejection that provably did not apply the submitted turn."""
