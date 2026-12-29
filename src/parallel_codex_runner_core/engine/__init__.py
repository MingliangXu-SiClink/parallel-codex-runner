"""Headless PCR execution engine (no argparse/Rich/loguru/TUI dependencies)."""

from __future__ import annotations

from .config import RunConfig, RunValidationError
from .events import RunEventSink, RunLogger
from .run_engine import RunEngine

__all__ = [
    "RunConfig",
    "RunEngine",
    "RunEventSink",
    "RunLogger",
    "RunValidationError",
]
