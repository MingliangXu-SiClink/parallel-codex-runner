"""One JSON-RPC stdio client for Codex ``app-server``.

Every short-lived PCR conversation with ``codex app-server`` (usage limits,
model catalog, effective developer instructions, model-cache prewarm, OAuth
login) goes through this module, so all of them share the same guarantees:

* stdout is demultiplexed by one background reader with unlimited line framing
  (a single JSON message may be far larger than any stream limit);
* stderr is drained continuously into a bounded tail, so a chatty child can
  never block on a full pipe;
* server-initiated requests are always answered (``-32601`` unless a handler
  claims them), so Codex never waits on PCR;
* the child is closed, terminated, and if necessary killed and reaped.

``CodexAppServerClient`` is the asyncio implementation.
``SyncCodexAppServerClient`` is the blocking implementation built on one
``subprocess.Popen`` plus reader threads; callers pass their module's
``subprocess.Popen`` as ``popen_factory`` so existing test seams keep working.

This module must only import the standard library: it is imported by
``codex_cli`` and the package ``__init__``.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import subprocess
import threading
import time
from collections import deque
from typing import Any, Callable, Mapping, Optional, Sequence


JSONRPC_VERSION = "2.0"
METHOD_NOT_FOUND = -32601
INTERNAL_ERROR = -32603
DEFAULT_UNSUPPORTED_MESSAGE = "Method not supported"
# Bounds one buffered chunk only; MessageReader joins chunks of any line length.
STREAM_CHUNK_LIMIT = 1024 * 1024
STDERR_TAIL_BYTES = 64 * 1024
NOTIFICATION_BUFFER = 4096

_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class CodexAppServerError(RuntimeError):
    """Base class for every app-server transport or protocol failure."""


class CodexAppServerRpcError(CodexAppServerError):
    """The app-server answered a request with a JSON-RPC ``error``."""

    def __init__(
        self,
        message: str = "",
        *,
        code: Any = None,
        data: Any = None,
        method: Optional[str] = None,
        error: Any = None,
    ) -> None:
        label = f"{method} failed" if method else "Codex app-server request failed"
        suffix = f" (code {code})" if code is not None else ""
        super().__init__(f"{label}: {message}{suffix}")
        self.code = code
        self.message = message
        self.data = data
        self.method = method
        # The raw ``error`` member exactly as Codex sent it.
        self.error = error

    @classmethod
    def from_payload(cls, error: Any, *, method: Optional[str] = None) -> "CodexAppServerRpcError":
        if isinstance(error, Mapping):
            code, message, data = error.get("code"), error.get("message"), error.get("data")
        else:
            code, message, data = None, error, None
        return cls("" if message is None else str(message), code=code, data=data, method=method, error=error)


class CodexAppServerClosedError(CodexAppServerError):
    """The connection ended: ``reason`` is ``"output"`` (EOF/read failure),
    ``"input"`` (write failure), or ``"closed"`` (client closed)."""

    def __init__(self, message: str = "Codex app-server connection closed", *, reason: str = "output") -> None:
        super().__init__(message)
        self.reason = reason


class CodexAppServerProtocolError(CodexAppServerError):
    """The app-server broke the protocol: ``kind`` is ``"malformed"`` (not JSON),
    ``"invalid_message"`` (JSON but not an object), or ``"invalid_result"``."""

    def __init__(self, message: str, *, kind: str = "malformed") -> None:
        super().__init__(message)
        self.kind = kind


class CodexAppServerTimeoutError(TimeoutError, CodexAppServerError):
    """A request or wait exceeded its timeout.

    Both a builtin ``TimeoutError`` and a ``CodexAppServerError`` (OSError-family
    base first, as in ``io.UnsupportedOperation``, so OSError's constructor runs).
    """


# ---------------------------------------------------------------------------
# Framing helpers (shared by every caller)
# ---------------------------------------------------------------------------

def encode_message(message: Mapping[str, Any]) -> bytes:
    """One newline-delimited JSON-RPC frame."""
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def decode_message(line: bytes | str) -> dict[str, Any]:
    try:
        message = json.loads(line)
    except ValueError as error:
        raise CodexAppServerProtocolError("Codex app-server returned malformed JSON", kind="malformed") from error
    if not isinstance(message, dict):
        raise CodexAppServerProtocolError(
            "Codex app-server returned an invalid JSON message", kind="invalid_message")
    return message


def request_frame(request_id: Any, method: str, params: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    return {"id": request_id, "method": method, "params": dict(params) if params is not None else {}}


def notification_frame(method: str, params: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    message: dict[str, Any] = {"method": method}
    if params is not None:
        message["params"] = dict(params)
    return message


def response_frame(request_id: Any, *, result: Any = None, error: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    if error is not None:
        return {"id": request_id, "error": dict(error)}
    return {"id": request_id, "result": result}


def unsupported_request_reply(request_id: Any, message: str = DEFAULT_UNSUPPORTED_MESSAGE) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "error": {"code": METHOD_NOT_FOUND, "message": message}}


def _internal_error_reply(request_id: Any) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id,
            "error": {"code": INTERNAL_ERROR, "message": "Internal client error"}}


def _is_error_response(message: Mapping[str, Any]) -> bool:
    return "error" in message and (message["error"] is not None or "result" not in message)


def _initialize_params(client_info: Mapping[str, Any], capabilities: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    params: dict[str, Any] = {"clientInfo": dict(client_info)}
    if capabilities is not None:
        params["capabilities"] = dict(capabilities)
    return params


def _require_initialize_result(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise CodexAppServerProtocolError(
            "Codex app-server initialize returned an invalid result", kind="invalid_result")
    return result


class _StderrTail:
    """Thread-safe bounded tail of a child's stderr."""

    def __init__(self, limit: int) -> None:
        self._limit = max(0, int(limit))
        self._data = bytearray()
        self._lock = threading.Lock()

    def append(self, chunk: bytes | str) -> None:
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8", errors="replace")
        with self._lock:
            self._data += chunk
            excess = len(self._data) - self._limit
            if excess > 0:
                del self._data[:excess]

    def text(self) -> str:
        with self._lock:
            return self._data.decode("utf-8", errors="replace")


def _as_text(chunk: bytes | str) -> str:
    return chunk if isinstance(chunk, str) else chunk.decode("utf-8", errors="replace")


def _signal(action: Callable[[], Any]) -> None:
    try:
        action()
    except (OSError, ValueError):  # ProcessLookupError: already exited
        pass


# ---------------------------------------------------------------------------
# Line framing
# ---------------------------------------------------------------------------

class MessageReader:
    """Newline-delimited app-server messages of any size.

    asyncio's readline() discards a line longer than the stream limit and raises
    ValueError, which killed the adapter mid-turn. The limit now only bounds each
    buffered chunk. A partial line outlives a cancelled read, so the next read
    continues it instead of desynchronizing the stream.
    """

    def __init__(self, stream: asyncio.StreamReader) -> None:
        self.stream = stream
        self.partial = bytearray()

    async def readline(self) -> bytes:
        while True:
            try:
                chunk = await self.stream.readuntil()
            except asyncio.LimitOverrunError as exc:
                # These bytes are already buffered, so readexactly returns without
                # suspending: no cancellation can fall between the read and the append.
                self.partial += await self.stream.readexactly(exc.consumed)
                continue
            except asyncio.IncompleteReadError as exc:
                chunk = exc.partial
            if not self.partial:
                return chunk
            self.partial += chunk
            line, self.partial = self.partial, bytearray()
            return bytes(line)


# ---------------------------------------------------------------------------
# asyncio client
# ---------------------------------------------------------------------------

async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _consume_future_exception(future: "asyncio.Future[Any]") -> None:
    # A failure delivered to a request whose caller was cancelled concurrently
    # must not be logged as "exception was never retrieved".
    if not future.cancelled():
        future.exception()


class CodexAppServerClient:
    """Async JSON-RPC client for one ``codex app-server`` child process.

    Handlers receive the full JSON message dict and may be sync or async.
    ``server_request_handler`` returns a truthy value when it has answered the
    request itself (via :meth:`respond`); otherwise ``-32601`` is sent.
    ``startup_timeout`` is the default deadline for :meth:`initialize`;
    ``default_timeout`` for every other request (``None`` waits for EOF).
    """

    def __init__(
        self,
        command: Sequence[str],
        *,
        cwd: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        startup_timeout: Optional[float] = None,
        default_timeout: Optional[float] = None,
        notification_handler: Optional[Callable[[dict[str, Any]], Any]] = None,
        server_request_handler: Optional[Callable[[dict[str, Any]], Any]] = None,
        stderr_handler: Optional[Callable[[str], Any]] = None,
        create_subprocess: Optional[Callable[..., Any]] = None,
        unsupported_request_message: str = DEFAULT_UNSUPPORTED_MESSAGE,
        capture_stderr: bool = True,
        start_new_session: bool = False,
        stream_limit: int = STREAM_CHUNK_LIMIT,
        terminate_timeout: float = 1.0,
        stderr_tail_bytes: int = STDERR_TAIL_BYTES,
        notification_buffer: int = NOTIFICATION_BUFFER,
    ) -> None:
        self.command = list(command)
        self.cwd = cwd
        self.env = dict(env) if env is not None else None
        self.startup_timeout = startup_timeout
        self.default_timeout = default_timeout
        self.capture_stderr = capture_stderr
        self.start_new_session = start_new_session
        self.stream_limit = stream_limit
        self.terminate_timeout = terminate_timeout
        self.process: Any = None
        self._notification_handler = notification_handler
        self._server_request_handler = server_request_handler
        self._stderr_handler = stderr_handler
        self._create_subprocess = create_subprocess
        self._unsupported_message = unsupported_request_message
        self._pending: dict[Any, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = 0
        self._failure: Optional[CodexAppServerError] = None
        self._notifications: deque[dict[str, Any]] = deque(maxlen=notification_buffer)
        self._notification_event: Optional[asyncio.Event] = None
        self._reader_task: Optional[asyncio.Task[None]] = None
        self._stderr_task: Optional[asyncio.Task[None]] = None
        self._stderr = _StderrTail(stderr_tail_bytes)
        self._closed = False

    # -- lifecycle --------------------------------------------------------

    async def __aenter__(self) -> "CodexAppServerClient":
        return await self.start()

    async def __aexit__(self, *_exc: Any) -> None:
        await self.close()

    @property
    def pid(self) -> Optional[int]:
        return getattr(self.process, "pid", None)

    @property
    def returncode(self) -> Optional[int]:
        return getattr(self.process, "returncode", None)

    async def start(self) -> "CodexAppServerClient":
        if self.process is not None:
            return self
        if self._closed:
            raise CodexAppServerClosedError("Codex app-server client is closed", reason="closed")
        # Looked up at call time so a patched asyncio.create_subprocess_exec applies.
        factory = self._create_subprocess or asyncio.create_subprocess_exec
        options: dict[str, Any] = {
            "cwd": self.cwd,
            "env": self.env,
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE if self.capture_stderr else asyncio.subprocess.DEVNULL,
            "limit": self.stream_limit,
        }
        if self.start_new_session:
            options["start_new_session"] = True
        self.process = await factory(*self.command, **options)
        self._notification_event = asyncio.Event()
        self._reader_task = asyncio.create_task(self._read_stdout(), name="codex-app-server-stdout")
        if self.capture_stderr and getattr(self.process, "stderr", None) is not None:
            self._stderr_task = asyncio.create_task(self._drain_stderr(), name="codex-app-server-stderr")
        return self

    async def close(self) -> None:
        """Close stdin, reap the child (terminate, then kill), stop readers."""
        if self._closed:
            return
        self._closed = True
        process = self.process
        try:
            if process is not None:
                await self._stop_process(process)
        finally:
            tasks = [task for task in (self._reader_task, self._stderr_task) if task is not None]
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._fail(CodexAppServerClosedError("Codex app-server client closed", reason="closed"))

    async def _stop_process(self, process: Any) -> None:
        stdin = getattr(process, "stdin", None)
        if stdin is not None:
            try:
                stdin.close()
            except (OSError, RuntimeError):
                pass
        try:
            try:
                await asyncio.wait_for(process.wait(), self.terminate_timeout)
            except asyncio.TimeoutError:
                _signal(process.terminate)
                try:
                    await asyncio.wait_for(process.wait(), self.terminate_timeout)
                except asyncio.TimeoutError:
                    _signal(process.kill)
                    await process.wait()
        except asyncio.CancelledError:
            # Never leak the child because the caller was cancelled mid-close.
            _signal(process.kill)
            raise

    # -- background tasks -------------------------------------------------

    def _fail(self, error: CodexAppServerError) -> None:
        if self._failure is None:
            self._failure = error
        failure = self._failure
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(copy.copy(failure))
        self._wake_notification_waiters()

    def _wake_notification_waiters(self) -> None:
        event = self._notification_event
        if event is not None:
            self._notification_event = asyncio.Event()
            event.set()

    async def _read_stdout(self) -> None:
        reader = MessageReader(self.process.stdout)
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                if self._failure is not None or not line.strip():
                    continue  # keep draining so the child never blocks on stdout
                try:
                    message = decode_message(line)
                except CodexAppServerProtocolError as error:
                    self._fail(error)
                    continue
                await self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - surfaced to every waiter
            self._fail(CodexAppServerClosedError(f"Codex app-server output failed: {error}"))
        finally:
            self._fail(CodexAppServerClosedError("Codex app-server closed its output"))

    async def _drain_stderr(self) -> None:
        stream = self.process.stderr
        try:
            while True:
                chunk = await stream.read(65536)
                if not chunk:
                    break
                self._stderr.append(chunk)
                if self._stderr_handler is not None:
                    try:
                        await _maybe_await(self._stderr_handler(_as_text(chunk)))
                    except Exception:  # noqa: BLE001
                        _logger.exception("Codex app-server stderr handler failed")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a broken stderr pipe is not a protocol failure
            pass

    async def _dispatch(self, message: dict[str, Any]) -> None:
        if "method" in message:
            if "id" in message:
                await self._handle_server_request(message)
            else:
                self._notifications.append(message)
                self._wake_notification_waiters()
                if self._notification_handler is not None:
                    try:
                        await _maybe_await(self._notification_handler(message))
                    except Exception:  # noqa: BLE001
                        _logger.exception("Codex app-server notification handler failed")
            return
        if "id" not in message:
            return
        try:
            future = self._pending.get(message["id"])
        except TypeError:
            return
        if future is not None and not future.done():
            future.set_result(message)

    async def _handle_server_request(self, message: dict[str, Any]) -> None:
        reply: Optional[dict[str, Any]] = None
        if self._server_request_handler is not None:
            try:
                if not await _maybe_await(self._server_request_handler(message)):
                    reply = unsupported_request_reply(message["id"], self._unsupported_message)
            except Exception:  # noqa: BLE001
                _logger.exception("Codex app-server request handler failed")
                reply = _internal_error_reply(message["id"])
        else:
            reply = unsupported_request_reply(message["id"], self._unsupported_message)
        if reply is not None:
            # One write() per frame is atomic on the transport; not draining here
            # keeps the reader from ever blocking behind stdin flow control.
            try:
                self.process.stdin.write(encode_message(reply))
            except (OSError, RuntimeError, AttributeError):
                pass

    # -- protocol ---------------------------------------------------------

    def _require_open(self) -> Any:
        if self.process is None:
            raise CodexAppServerError("Codex app-server client was not started")
        if self._failure is not None:
            raise copy.copy(self._failure)
        return self.process

    async def _send(self, message: Mapping[str, Any]) -> None:
        process = self._require_open()
        data = encode_message(message)
        try:
            process.stdin.write(data)
            await process.stdin.drain()
        except (OSError, RuntimeError) as error:
            raise CodexAppServerClosedError("Codex app-server closed its input", reason="input") from error

    async def initialize(
        self,
        *,
        client_info: Mapping[str, Any],
        capabilities: Optional[Mapping[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Send ``initialize`` then the ``initialized`` notification."""
        result = await self.request(
            "initialize", _initialize_params(client_info, capabilities),
            timeout=timeout if timeout is not None else self.startup_timeout,
        )
        result = _require_initialize_result(result)
        await self.notify("initialized", {})
        return result

    async def request(
        self, method: str, params: Optional[Mapping[str, Any]] = None, *, timeout: Optional[float] = None,
    ) -> Any:
        """Send a request and return its ``result``.

        Raises CodexAppServerRpcError for a JSON-RPC error, CodexAppServerTimeoutError
        on timeout, CodexAppServerClosedError on EOF, CodexAppServerProtocolError on
        malformed output.
        """
        self._require_open()
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        future.add_done_callback(_consume_future_exception)
        self._pending[request_id] = future
        try:
            await self._send(request_frame(request_id, method, params))
            effective = timeout if timeout is not None else self.default_timeout
            if effective is None:
                message = await future
            else:
                try:
                    message = await asyncio.wait_for(future, max(0.0, effective))
                except asyncio.TimeoutError as error:
                    raise CodexAppServerTimeoutError(f"Codex app-server {method} timed out") from error
        finally:
            self._pending.pop(request_id, None)
        if _is_error_response(message):
            raise CodexAppServerRpcError.from_payload(message["error"], method=method)
        return message.get("result")

    async def notify(self, method: str, params: Optional[Mapping[str, Any]] = None) -> None:
        await self._send(notification_frame(method, params))

    async def respond(self, request_id: Any, *, result: Any = None, error: Optional[Mapping[str, Any]] = None) -> None:
        await self._send(response_frame(request_id, result=result, error=error))

    async def wait_notification(
        self, predicate: Callable[[dict[str, Any]], bool], *, timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Return (and consume) the first buffered or future matching notification."""
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            event = self._notification_event
            for index, message in enumerate(self._notifications):
                if predicate(message):
                    del self._notifications[index]
                    return message
            if self._failure is not None:
                raise copy.copy(self._failure)
            if event is None:
                raise CodexAppServerError("Codex app-server client was not started")
            remaining = None if deadline is None else deadline - loop.time()
            if remaining is not None and remaining <= 0:
                raise CodexAppServerTimeoutError("Timed out waiting for a Codex app-server notification")
            try:
                await asyncio.wait_for(event.wait(), remaining)
            except asyncio.TimeoutError:
                continue

    def drain_stderr(self) -> str:
        """The bounded stderr tail collected so far."""
        return self._stderr.text()


# ---------------------------------------------------------------------------
# Blocking client
# ---------------------------------------------------------------------------

class SyncCodexAppServerClient:
    """Blocking JSON-RPC client for one ``codex app-server`` child process.

    Uses a single ``popen_factory(...)`` call (default ``subprocess.Popen``), a
    stdout reader thread that demultiplexes responses and notifications, and a
    stderr drain thread. Handlers run on the reader thread and receive the full
    message dict; ``server_request_handler`` returns truthy once it has called
    :meth:`respond` itself, otherwise ``-32601`` is sent.
    """

    def __init__(
        self,
        command: Sequence[str],
        *,
        cwd: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        startup_timeout: Optional[float] = None,
        default_timeout: Optional[float] = None,
        notification_handler: Optional[Callable[[dict[str, Any]], Any]] = None,
        server_request_handler: Optional[Callable[[dict[str, Any]], Any]] = None,
        stderr_handler: Optional[Callable[[str], Any]] = None,
        popen_factory: Optional[Callable[..., Any]] = None,
        unsupported_request_message: str = DEFAULT_UNSUPPORTED_MESSAGE,
        capture_stderr: bool = True,
        start_new_session: bool = False,
        terminate_timeout: float = 3.0,
        join_timeout: float = 1.0,
        stderr_tail_bytes: int = STDERR_TAIL_BYTES,
        notification_buffer: int = NOTIFICATION_BUFFER,
    ) -> None:
        self.command = list(command)
        self.cwd = cwd
        self.env = dict(env) if env is not None else None
        self.startup_timeout = startup_timeout
        self.default_timeout = default_timeout
        self.capture_stderr = capture_stderr
        self.start_new_session = start_new_session
        self.terminate_timeout = terminate_timeout
        self.join_timeout = join_timeout
        self.process: Any = None
        self._notification_handler = notification_handler
        self._server_request_handler = server_request_handler
        self._stderr_handler = stderr_handler
        self._popen_factory = popen_factory
        self._unsupported_message = unsupported_request_message
        self._cond = threading.Condition()
        self._write_lock = threading.Lock()
        self._waiting: set[Any] = set()
        self._responses: dict[Any, dict[str, Any]] = {}
        self._notifications: deque[dict[str, Any]] = deque(maxlen=notification_buffer)
        self._failure: Optional[CodexAppServerError] = None
        self._next_id = 0
        self._stdout_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._stderr = _StderrTail(stderr_tail_bytes)
        self._closed = False

    # -- lifecycle --------------------------------------------------------

    def __enter__(self) -> "SyncCodexAppServerClient":
        return self.start()

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    @property
    def pid(self) -> Optional[int]:
        return getattr(self.process, "pid", None)

    def poll(self) -> Optional[int]:
        return None if self.process is None else self.process.poll()

    def start(self) -> "SyncCodexAppServerClient":
        if self.process is not None:
            return self
        if self._closed:
            raise CodexAppServerClosedError("Codex app-server client is closed", reason="closed")
        factory = self._popen_factory or subprocess.Popen
        self.process = factory(
            list(self.command),
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if self.capture_stderr else subprocess.DEVNULL,
            start_new_session=self.start_new_session,
        )
        self._stdout_thread = threading.Thread(
            target=self._read_stdout, name="codex-app-server-stdout", daemon=True)
        self._stdout_thread.start()
        if self.capture_stderr and getattr(self.process, "stderr", None) is not None:
            self._stderr_thread = threading.Thread(
                target=self._drain_stderr, name="codex-app-server-stderr", daemon=True)
            self._stderr_thread.start()
        return self

    def close(self) -> None:
        """Close stdin, terminate (then kill) and reap the child, stop readers."""
        if self._closed:
            return
        self._closed = True
        process = self.process
        if process is None:
            return
        try:
            stdin = getattr(process, "stdin", None)
            if stdin is not None:
                try:
                    stdin.close()
                except (OSError, ValueError):
                    pass
            if process.poll() is None:
                _signal(process.terminate)
                try:
                    process.wait(timeout=self.terminate_timeout)
                except subprocess.TimeoutExpired:
                    _signal(process.kill)
                    try:
                        process.wait(timeout=self.terminate_timeout)
                    except subprocess.TimeoutExpired:
                        pass
            else:
                process.wait()
        finally:
            threads = ((getattr(process, "stdout", None), self._stdout_thread),
                       (getattr(process, "stderr", None), self._stderr_thread))
            for _stream, thread in threads:
                if thread is not None:
                    thread.join(timeout=self.join_timeout)
            for stream, thread in threads:
                # Closing a buffered pipe blocks while another thread is inside
                # readline(); a descendant still holding the pipe keeps that
                # daemon thread alive, so leave its stream to the thread.
                if stream is not None and (thread is None or not thread.is_alive()):
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass
            self._fail(CodexAppServerClosedError("Codex app-server client closed", reason="closed"))

    # -- background threads -----------------------------------------------

    def _fail(self, error: CodexAppServerError) -> None:
        with self._cond:
            if self._failure is None:
                self._failure = error
            self._cond.notify_all()

    def _read_stdout(self) -> None:
        stream = self.process.stdout
        try:
            while True:
                # readline() without a size reads one whole line of any length.
                line = stream.readline()
                if not line:
                    break
                if self._failure is not None or not line.strip():
                    continue  # keep draining so the child never blocks on stdout
                try:
                    message = decode_message(line)
                except CodexAppServerProtocolError as error:
                    self._fail(error)
                    continue
                self._dispatch(message)
        except Exception as error:  # noqa: BLE001 - surfaced to every waiter
            self._fail(CodexAppServerClosedError(f"Codex app-server output failed: {error}"))
        finally:
            self._fail(CodexAppServerClosedError("Codex app-server closed its output"))

    def _drain_stderr(self) -> None:
        stream = self.process.stderr
        try:
            while True:
                chunk = stream.readline()
                if not chunk:
                    break
                self._stderr.append(chunk)
                if self._stderr_handler is not None:
                    try:
                        self._stderr_handler(_as_text(chunk))
                    except Exception:  # noqa: BLE001
                        _logger.exception("Codex app-server stderr handler failed")
        except Exception:  # noqa: BLE001 - a broken stderr pipe is not a protocol failure
            pass

    def _dispatch(self, message: dict[str, Any]) -> None:
        if "method" in message:
            if "id" in message:
                self._handle_server_request(message)
                return
            with self._cond:
                self._notifications.append(message)
                self._cond.notify_all()
            if self._notification_handler is not None:
                try:
                    self._notification_handler(message)
                except Exception:  # noqa: BLE001
                    _logger.exception("Codex app-server notification handler failed")
            return
        if "id" not in message:
            return
        with self._cond:
            try:
                wanted = message["id"] in self._waiting
            except TypeError:
                return
            if wanted:
                self._responses[message["id"]] = message
                self._cond.notify_all()

    def _handle_server_request(self, message: dict[str, Any]) -> None:
        reply: Optional[dict[str, Any]] = None
        if self._server_request_handler is not None:
            try:
                if not self._server_request_handler(message):
                    reply = unsupported_request_reply(message["id"], self._unsupported_message)
            except Exception:  # noqa: BLE001
                _logger.exception("Codex app-server request handler failed")
                reply = _internal_error_reply(message["id"])
        else:
            reply = unsupported_request_reply(message["id"], self._unsupported_message)
        if reply is not None:
            try:
                self._write(reply)
            except CodexAppServerError:
                pass

    # -- protocol ---------------------------------------------------------

    def _raise_failure(self) -> None:
        if self._failure is not None:
            raise copy.copy(self._failure)

    def _write(self, message: Mapping[str, Any]) -> None:
        if self.process is None:
            raise CodexAppServerError("Codex app-server client was not started")
        data = encode_message(message)
        stdin = self.process.stdin
        with self._write_lock:
            try:
                try:
                    stdin.write(data)
                except TypeError:  # a text-mode pipe
                    stdin.write(data.decode("utf-8"))
                stdin.flush()
            except (OSError, ValueError) as error:
                raise CodexAppServerClosedError("Codex app-server closed its input", reason="input") from error

    def _send(self, message: Mapping[str, Any]) -> None:
        with self._cond:
            self._raise_failure()
        self._write(message)

    def initialize(
        self,
        *,
        client_info: Mapping[str, Any],
        capabilities: Optional[Mapping[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Send ``initialize`` then the ``initialized`` notification."""
        result = self.request(
            "initialize", _initialize_params(client_info, capabilities),
            timeout=timeout if timeout is not None else self.startup_timeout,
        )
        result = _require_initialize_result(result)
        self.notify("initialized", {})
        return result

    def request_nowait(self, method: str, params: Optional[Mapping[str, Any]] = None) -> int:
        """Send a request whose response is discarded; returns its id."""
        with self._cond:
            self._next_id += 1
            request_id = self._next_id
        self._send(request_frame(request_id, method, params))
        return request_id

    def request(
        self, method: str, params: Optional[Mapping[str, Any]] = None, *, timeout: Optional[float] = None,
    ) -> Any:
        """Send a request and block for its ``result`` (see CodexAppServerClient.request)."""
        effective = timeout if timeout is not None else self.default_timeout
        with self._cond:
            self._raise_failure()
            self._next_id += 1
            request_id = self._next_id
            self._waiting.add(request_id)
        try:
            self._write(request_frame(request_id, method, params))
            deadline = None if effective is None else time.monotonic() + max(0.0, effective)
            with self._cond:
                while request_id not in self._responses:
                    self._raise_failure()
                    remaining = None if deadline is None else deadline - time.monotonic()
                    if remaining is not None and remaining <= 0:
                        raise CodexAppServerTimeoutError(f"Codex app-server {method} timed out")
                    self._cond.wait(remaining)
                message = self._responses.pop(request_id)
        finally:
            with self._cond:
                self._waiting.discard(request_id)
                self._responses.pop(request_id, None)
        if _is_error_response(message):
            raise CodexAppServerRpcError.from_payload(message["error"], method=method)
        return message.get("result")

    def notify(self, method: str, params: Optional[Mapping[str, Any]] = None) -> None:
        self._send(notification_frame(method, params))

    def respond(self, request_id: Any, *, result: Any = None, error: Optional[Mapping[str, Any]] = None) -> None:
        self._write(response_frame(request_id, result=result, error=error))

    def wait_notification(
        self, predicate: Callable[[dict[str, Any]], bool], *, timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Return (and consume) the first buffered or future matching notification.

        Notifications that arrived before the call (e.g. during a request) count.
        Raises CodexAppServerTimeoutError on timeout and CodexAppServerClosedError
        once the stream ended without a match.
        """
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._cond:
            while True:
                for index, message in enumerate(self._notifications):
                    if predicate(message):
                        del self._notifications[index]
                        return message
                self._raise_failure()
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise CodexAppServerTimeoutError("Timed out waiting for a Codex app-server notification")
                self._cond.wait(remaining)

    def drain_stderr(self, *, settle: float = 0.0) -> str:
        """The bounded stderr tail; ``settle`` waits briefly for the drain to finish."""
        thread = self._stderr_thread
        if settle > 0 and thread is not None:
            thread.join(timeout=settle)
        return self._stderr.text()


__all__ = [
    "CodexAppServerClient",
    "CodexAppServerClosedError",
    "CodexAppServerError",
    "CodexAppServerProtocolError",
    "CodexAppServerRpcError",
    "CodexAppServerTimeoutError",
    "MessageReader",
    "SyncCodexAppServerClient",
    "decode_message",
    "encode_message",
    "notification_frame",
    "request_frame",
    "response_frame",
    "unsupported_request_reply",
]
