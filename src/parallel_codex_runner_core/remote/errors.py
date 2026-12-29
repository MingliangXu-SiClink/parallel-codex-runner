"""Error types for the remote controller command surface."""

from __future__ import annotations

from typing import Any, Mapping


class RemoteControllerError(RuntimeError):
    """A stable error returned to native remote clients."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})
        self.retryable = bool(retryable)
