"""Headless progress-event and per-run logging primitives.

No ``rich``/``tqdm``/``loguru`` imports: the run logger uses a private stdlib
``logging.Logger`` that is never registered globally, never propagates to the
root logger and therefore never writes to stderr.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

__all__ = ["ProgressCallback", "RunEventSink", "RunLogger"]

ProgressCallback = Optional[Callable[[Dict[str, Any]], Any]]

_TRACKED_EVENT_TYPES = frozenset({"run_prepared", "run_finished", "run_failed"})


class RunEventSink:
    """Callable wrapper around an optional progress callback.

    * ``sink(event)`` / ``sink.emit(event)`` forwards to the wrapped callback
      and, unless ``swallow_errors`` is set, propagates callback exceptions
      exactly like a bare callback would (cancellation via callback keeps
      working).
    * ``sink.emit_safe(event)`` never raises (``Exception`` subclasses only).
    * Lifecycle events (``run_prepared``/``run_finished``/``run_failed``) are
      remembered so a headless caller can build a structured result.
    """

    def __init__(
        self,
        callback: ProgressCallback = None,
        *,
        swallow_errors: bool = False,
        on_error: Optional[Callable[[BaseException, Dict[str, Any]], Any]] = None,
    ) -> None:
        self._callback = callback
        self._swallow_errors = swallow_errors
        self._on_error = on_error
        self._lock = threading.Lock()
        self._events: Dict[str, Dict[str, Any]] = {}
        self.errors: List[BaseException] = []

    @property
    def callback(self) -> ProgressCallback:
        return self._callback

    def __call__(self, event: Dict[str, Any]) -> Any:
        return self.emit(event)

    def _observe(self, event: Any) -> None:
        if isinstance(event, dict):
            event_type = event.get("type")
            if event_type in _TRACKED_EVENT_TYPES:
                with self._lock:
                    self._events[str(event_type)] = dict(event)

    def _handle_error(self, exc: Exception, event: Dict[str, Any]) -> None:
        with self._lock:
            self.errors.append(exc)
        if self._on_error is not None:
            try:
                self._on_error(exc, event)
            except Exception:  # noqa: BLE001 - error reporting must not raise
                pass

    def emit(self, event: Dict[str, Any]) -> Any:
        self._observe(event)
        if self._callback is None:
            return None
        if not self._swallow_errors:
            return self._callback(event)
        try:
            return self._callback(event)
        except Exception as exc:  # noqa: BLE001
            self._handle_error(exc, event)
            return None

    def emit_safe(self, event: Dict[str, Any]) -> Any:
        self._observe(event)
        if self._callback is None:
            return None
        try:
            return self._callback(event)
        except Exception as exc:  # noqa: BLE001
            self._handle_error(exc, event)
            return None

    def last_event(self, event_type: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            event = self._events.get(event_type)
            return dict(event) if event is not None else None


_LEVELS: Dict[str, int] = {
    "trace": logging.DEBUG,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "success": logging.INFO,
    "warning": logging.WARNING,
    "warn": logging.WARNING,
    "error": logging.ERROR,
    "exception": logging.ERROR,
    "critical": logging.CRITICAL,
}
_MAX_BUFFERED_RECORDS = 1000
_FORMAT = "%(asctime)s.%(msecs)03d | %(levelname)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def _format_message(message: Any, args: Tuple[Any, ...], kwargs: Dict[str, Any]) -> str:
    """Format loguru-style ``"{}"`` messages without loguru."""
    text = str(message)
    if not args and not kwargs:
        return text
    try:
        return text.format(*args, **kwargs)
    except Exception:  # noqa: BLE001 - logging must never raise
        rendered = " ".join(repr(value) for value in args)
        if kwargs:
            rendered = f"{rendered} {kwargs!r}".strip()
        return f"{text} {rendered}".strip()


class RunLogger:
    """Per-run file logger writing to ``run_root / "runner.log"``.

    Usage::

        with RunLogger(run_root / "runner.log") as run_log:
            run_log.info("agents = {}", 3)

    The path may also be supplied later via :meth:`open` (records logged
    before that are buffered and flushed on open). Concurrent runs each own
    an independent logger; nothing global is added, removed or reconfigured.
    """

    _counter = 0
    _counter_lock = threading.Lock()

    def __init__(
        self,
        path: Optional[Union[str, Path]] = None,
        *,
        level: int = logging.DEBUG,
    ) -> None:
        with RunLogger._counter_lock:
            RunLogger._counter += 1
            serial = RunLogger._counter
        self._path: Optional[Path] = Path(path) if path is not None else None
        self._level = level
        # Deliberately not ``logging.getLogger``: an unregistered logger is
        # garbage-collected with this object and is invisible to global
        # logging configuration.
        self._logger = logging.Logger(f"parallel_codex_runner_core.run.{serial}", level)
        self._logger.propagate = False
        self._handler: Optional[logging.Handler] = None
        self._buffer: List[Tuple[int, str, bool]] = []
        self._lock = threading.RLock()
        self._closed = False

    # -- lifecycle -----------------------------------------------------
    @property
    def path(self) -> Optional[Path]:
        return self._path

    @property
    def is_open(self) -> bool:
        return self._handler is not None

    def open(self, path: Optional[Union[str, Path]] = None) -> "RunLogger":
        with self._lock:
            if path is not None:
                new_path = Path(path)
                if self._handler is not None and new_path != self._path:
                    self._detach()
                self._path = new_path
            if self._handler is not None:
                return self
            if self._path is None:
                raise ValueError("RunLogger.open() requires a log file path")
            self._path.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(self._path, mode="a", encoding="utf-8")
            handler.setLevel(self._level)
            handler.setFormatter(logging.Formatter(_FORMAT, _DATE_FORMAT))
            self._logger.addHandler(handler)
            self._handler = handler
            self._closed = False
            buffered, self._buffer = self._buffer, []
            for levelno, text, exc_info in buffered:
                self._logger.log(levelno, "%s", text, exc_info=exc_info)
            return self

    def _detach(self) -> None:
        handler, self._handler = self._handler, None
        if handler is None:
            return
        self._logger.removeHandler(handler)
        try:
            handler.flush()
        finally:
            handler.close()

    def close(self) -> None:
        with self._lock:
            self._detach()
            self._buffer = []
            self._closed = True

    def __enter__(self) -> "RunLogger":
        if self._path is not None:
            self.open()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # -- logging -------------------------------------------------------
    def log(self, level: Union[str, int], message: Any, *args: Any, **kwargs: Any) -> None:
        if isinstance(level, int):
            levelno = level
            exc_info = False
        else:
            name = str(level).lower()
            levelno = _LEVELS.get(name, logging.INFO)
            exc_info = name == "exception"
        text = _format_message(message, args, kwargs)
        with self._lock:
            if self._handler is None:
                if not self._closed and len(self._buffer) < _MAX_BUFFERED_RECORDS:
                    self._buffer.append((levelno, text, exc_info))
                return
            self._logger.log(levelno, "%s", text, exc_info=exc_info)

    def debug(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self.log("debug", message, *args, **kwargs)

    def info(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self.log("info", message, *args, **kwargs)

    def success(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self.log("success", message, *args, **kwargs)

    def warning(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self.log("warning", message, *args, **kwargs)

    def error(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self.log("error", message, *args, **kwargs)

    def exception(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self.log("exception", message, *args, **kwargs)

    def critical(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self.log("critical", message, *args, **kwargs)
