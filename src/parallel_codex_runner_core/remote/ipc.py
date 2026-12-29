from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import socket
import socketserver
import threading
import time
from pathlib import Path
from typing import Any, Iterator, Mapping

from .controller import RemoteController, RemoteControllerError
from .journal import CommandJournal, CommandJournalError
from .protocol import (
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    ProtocolError,
    RemoteRequest,
    bounded_response,
    decode_message,
    encode_message,
    error_response,
    success_response,
    utc_now,
)


class IpcError(RuntimeError):
    pass


def ensure_local_token(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        token = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        token = secrets.token_urlsafe(48)
        try:
            descriptor = os.open(
                path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            token = path.read_text(encoding="ascii").strip()
        else:
            with os.fdopen(descriptor, "w", encoding="ascii") as handle:
                handle.write(token + "\n")
                handle.flush()
                os.fsync(handle.fileno())
    except OSError as exc:
        raise IpcError(f"Cannot read local PCR daemon token: {path}") from exc
    if len(token) < 32:
        raise IpcError(f"Local PCR daemon token is invalid: {path}")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return token


class _PcrdRequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        server = self.server
        if not isinstance(server, PcrdServer):
            return
        raw = self.rfile.readline(MAX_MESSAGE_BYTES + 2)
        if not raw:
            return
        request_id = "unknown"
        command_id = ""
        try:
            if len(raw) > MAX_MESSAGE_BYTES + 1 or not raw.endswith(b"\n"):
                raise ProtocolError(
                    "message_too_large",
                    f"Message exceeds the {MAX_MESSAGE_BYTES}-byte limit",
                )
            payload = decode_message(raw.rstrip(b"\n"))
            request_id = str(payload.get("request_id") or "unknown")
            command_id = str(payload.get("command_id") or request_id)
            supplied_token = str(payload.pop("auth_token", ""))
            if not hmac.compare_digest(supplied_token, server.auth_token):
                raise ProtocolError("unauthorized", "Invalid local daemon token")
            if str(payload.get("action") or "").strip() == "events.subscribe":
                self._handle_event_stream(server, payload)
                return
            response = server.execute(payload)
        except ProtocolError as exc:
            response = error_response(
                request_id,
                exc.code,
                exc.message,
                command_id=command_id,
                details=exc.details,
            )
        except Exception as exc:
            response = error_response(
                request_id,
                "internal_error",
                f"PCR daemon request failed: {exc}",
                command_id=command_id,
            )
        try:
            self.wfile.write(encode_message(response))
        except (OSError, ProtocolError):
            pass

    def _handle_event_stream(
        self,
        server: "PcrdServer",
        payload: Mapping[str, Any],
    ) -> None:
        request = RemoteRequest.from_mapping(payload)
        body = request.body
        raw_since = body.get("since_revision")
        if raw_since is not None:
            if isinstance(raw_since, bool):
                raise ProtocolError("invalid_request", "since_revision must be an integer")
            try:
                since_revision = max(0, int(raw_since))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ProtocolError("invalid_request", "since_revision must be an integer") from exc
        else:
            since_revision = None

        raw_heartbeat = body.get("heartbeat_seconds", 15.0)
        try:
            heartbeat_seconds = min(60.0, max(0.2, float(raw_heartbeat)))
        except (TypeError, ValueError, OverflowError):
            heartbeat_seconds = 15.0

        def _parse_filter(key: str) -> list[str] | None:
            raw_list = body.get(key)
            if raw_list is None:
                return None
            if not isinstance(raw_list, list):
                raise ProtocolError("invalid_request", f"{key} must be a list of strings")
            cleaned = [str(item).strip() for item in raw_list if str(item).strip()]
            return cleaned or None

        workspace_ids = _parse_filter("workspace_ids")
        run_ids = _parse_filter("run_ids")
        kinds = _parse_filter("kinds")

        db = server.controller.state_db
        # Subscribe BEFORE reading backlog so zero events can be missed across the boundary.
        subscription = db.broker.subscribe(
            workspace_ids=workspace_ids,
            run_ids=run_ids,
            kinds=kinds,
        )
        try:
            db.poll_external_events()
            if since_revision is None:
                latest_revision = db.current_revision()
                backlog = []
                resync_required = False
                last_sent_revision = latest_revision
            else:
                page = db.events_since_page(
                    since_revision,
                    limit=500,
                    workspace_ids=workspace_ids,
                    run_ids=run_ids,
                    kinds=kinds,
                )
                backlog = page.events
                latest_revision = page.latest_revision
                # A truncated backlog cannot be streamed losslessly: tell the
                # client to resync instead of silently skipping the remainder.
                resync_required = page.resync_required or page.has_more
                last_sent_revision = since_revision

            handshake = success_response(
                request,
                {
                    "subscribed": True,
                    "revision": latest_revision,
                    "resync_required": resync_required,
                },
                revision=latest_revision,
            )
            self.wfile.write(encode_message(handshake))
            self.wfile.flush()

            for event in backlog:
                if event.revision <= last_sent_revision:
                    continue
                frame = {
                    "protocol_version": PROTOCOL_VERSION,
                    "kind": "event",
                    "revision": event.revision,
                    "event": event.to_mapping(),
                }
                self.wfile.write(encode_message(frame))
                last_sent_revision = event.revision
            if backlog:
                self.wfile.flush()
            if resync_required:
                last_sent_revision = latest_revision

            while not server.shutting_down.is_set():
                events, overflow_resync, closed = subscription.drain(
                    timeout=heartbeat_seconds
                )
                if server.shutting_down.is_set() or closed:
                    break
                if overflow_resync:
                    current_rev = db.current_revision()
                    frame = {
                        "protocol_version": PROTOCOL_VERSION,
                        "kind": "resync_required",
                        "revision": current_rev,
                        "sent_at": utc_now(),
                    }
                    self.wfile.write(encode_message(frame))
                    self.wfile.flush()
                    last_sent_revision = current_rev
                    continue
                if events:
                    wrote = False
                    for event in events:
                        if event.revision <= last_sent_revision:
                            continue
                        frame = {
                            "protocol_version": PROTOCOL_VERSION,
                            "kind": "event",
                            "revision": event.revision,
                            "event": event.to_mapping(),
                        }
                        self.wfile.write(encode_message(frame))
                        last_sent_revision = event.revision
                        wrote = True
                    if wrote:
                        self.wfile.flush()
                else:
                    current_rev = db.current_revision()
                    frame = {
                        "protocol_version": PROTOCOL_VERSION,
                        "kind": "heartbeat",
                        "revision": current_rev,
                        "sent_at": utc_now(),
                    }
                    self.wfile.write(encode_message(frame))
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            subscription.close()


class _StateEventWatcher:
    """Bridges cross-process worker SQLite events and active JSONL appends into the broker."""

    MAINTENANCE_INTERVAL_SECONDS = 3600.0

    def __init__(
        self,
        controller: RemoteController,
        *,
        active_poll_seconds: float = 0.25,
        idle_poll_seconds: float = 1.0,
    ) -> None:
        self._controller = controller
        self._active_poll_seconds = max(0.05, float(active_poll_seconds))
        self._idle_poll_seconds = max(0.1, float(idle_poll_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._event_file_sizes: dict[str, int] = {}
        self._last_maintenance_at = time.monotonic()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="pcrd-event-watcher",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _poll_once(self) -> None:
        db = self._controller.state_db
        if db.broker.subscriber_count == 0:
            return
        db.poll_external_events()
        manager = self._controller.manager
        events_dir = getattr(manager, "events_dir", None)
        if events_dir is None:
            return
        try:
            with db.read_connection() as conn:
                rows = conn.execute(
                    """
                    SELECT run_id, workspace_id, conversation_id
                    FROM runs
                    WHERE status IN ('preparing', 'running', 'stopping', 'finalizing')
                    """
                ).fetchall()
        except Exception:
            return
        active_ids: set[str] = set()
        for run_id, workspace_id, conversation_id in rows:
            rid = str(run_id)
            active_ids.add(rid)
            event_file = events_dir / f"{rid}.jsonl"
            try:
                size = event_file.stat().st_size
            except OSError:
                continue
            previous = self._event_file_sizes.get(rid)
            self._event_file_sizes[rid] = size
            if previous is not None and size > previous:
                try:
                    db.emit_event(
                        kind="run.agent_event",
                        workspace_id=str(workspace_id or ""),
                        conversation_id=str(conversation_id or ""),
                        run_id=rid,
                        payload={"event_bytes": size},
                    )
                except Exception:
                    logging.getLogger(__name__).warning(
                        "pcrd event watcher cannot emit run.agent_event for %s",
                        rid,
                        exc_info=True,
                    )
                    continue
        for stale_id in list(self._event_file_sizes):
            if stale_id not in active_ids:
                self._event_file_sizes.pop(stale_id, None)

    def _maybe_run_periodic_maintenance(self) -> None:
        now = time.monotonic()
        if now - self._last_maintenance_at < self.MAINTENANCE_INTERVAL_SECONDS:
            return
        self._last_maintenance_at = now
        try:
            self._controller.state_db.maybe_checkpoint_wal()
        except Exception:
            logging.getLogger(__name__).warning(
                "Periodic SQLite WAL checkpoint failed", exc_info=True
            )
        manager = self._controller.manager
        prune = getattr(manager, "prune_retained_event_logs", None)
        if callable(prune):
            try:
                prune()
            except Exception:
                logging.getLogger(__name__).warning(
                    "Periodic retained event log pruning failed", exc_info=True
                )

    def _run(self) -> None:
        while not self._stop.is_set():
            self._maybe_run_periodic_maintenance()
            has_subscribers = self._controller.state_db.broker.subscriber_count > 0
            if has_subscribers:
                try:
                    self._poll_once()
                except Exception:
                    logging.getLogger(__name__).warning(
                        "pcrd event watcher poll failed", exc_info=True
                    )
                self._stop.wait(self._active_poll_seconds)
            else:
                self._stop.wait(self._idle_poll_seconds)


class _ThreadingUnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False
    # Darwin refuses Unix connects when the default five-slot backlog fills,
    # even with a healthy listener. Keep short navigation bursts in the kernel.
    request_queue_size = 128


class PcrdServer(_ThreadingUnixServer):
    """Long-lived local authority for TUI, macOS app, and relay clients."""

    def __init__(
        self,
        socket_path: Path,
        controller: RemoteController,
        *,
        token_path: Path | None = None,
    ) -> None:
        self.socket_path = socket_path.expanduser().resolve()
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.socket_path.parent.chmod(0o700)
        except OSError:
            pass
        if self.socket_path.exists():
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.settimeout(0.2)
                probe.connect(str(self.socket_path))
            except OSError:
                self.socket_path.unlink(missing_ok=True)
            else:
                raise IpcError(f"PCR daemon is already listening at {self.socket_path}")
            finally:
                probe.close()
        self.controller = controller
        self.shutting_down = threading.Event()
        self.token_path = token_path or self.socket_path.with_suffix(".token")
        self.auth_token = ensure_local_token(self.token_path)
        self.journal = CommandJournal(
            controller.state_dir / "commands",
            state_db=controller.state_db,
        )
        from .prompt_delivery import PromptDeliveryCoordinator

        self.prompt_delivery = PromptDeliveryCoordinator(
            self.journal, lambda request: self.execute(request.to_mapping())
        )
        self.event_watcher = _StateEventWatcher(controller)
        self.event_watcher.start()
        controller.command_receipt_reader = self.prompt_receipt
        controller.prompt_delivery_status = self.prompt_delivery.status
        controller.command_receipt_store_id = self.journal.store_id
        super().__init__(str(self.socket_path), _PcrdRequestHandler)
        try:
            self.socket_path.chmod(0o600)
        except OSError:
            pass

    def execute(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return bounded_response(self._execute_unbounded(payload))

    def prompt_receipt(self, request: RemoteRequest) -> dict[str, Any]:
        receipt = self.journal.lookup(
            request, self.controller.recover_prompt_command, self.controller.can_retry_prompt_command
        )
        if not self.prompt_delivery.status()["running"]:
            receipt.pop("recovery_owned_by_daemon", None)
            receipt.pop("delivery_state", None)
        elif receipt["status"] == "in_doubt" and self.prompt_delivery.owns_inflight(request):
            receipt = {"status": "processing", "recovery_owned_by_daemon": True,
                       "delivery_state": "waiting_previous_turn"}
        return receipt

    def _execute_unbounded(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Execute one already-authenticated request from any trusted transport."""
        request_id = str(payload.get("request_id") or "unknown")
        command_id = str(payload.get("command_id") or request_id)
        try:
            request = RemoteRequest.from_mapping(payload)
            if request.action in self.controller.MUTATING_ACTIONS:
                result, replayed = self.journal.execute(
                    request,
                    lambda: self.controller.dispatch(request),
                    self.controller.recover_prompt_command,
                    self.controller.can_retry_prompt_command,
                    retry_unstarted=lambda: self.controller.dispatch(request, require_unstarted_continuation=True),
                )
            else:
                result = self.controller.dispatch(request)
                replayed = False
            if replayed:
                if request.action == "followups.enqueue":
                    # The receipt remains valid after the item has been consumed.
                    # Never replay its old queue as if it were current state.
                    result = self.controller.reconcile_follow_up_enqueue(request, result)
                elif request.action == "followups.reconcile_enqueue":
                    enqueue = request.body.get("enqueue") or {}
                    result = self.controller.follow_up_queues.get(str(enqueue.get("workspace_id") or ""))
                result = {**result, "command_replayed": True}
            return success_response(
                request,
                result,
                revision=(
                    int(result["revision"])
                    if isinstance(result.get("revision"), int)
                    else None
                ),
            )
        except ProtocolError as exc:
            return error_response(
                request_id,
                exc.code,
                exc.message,
                command_id=command_id,
                details=exc.details,
            )
        except RemoteControllerError as exc:
            return error_response(
                request_id,
                exc.code,
                exc.message,
                command_id=command_id,
                details=exc.details,
            )
        except CommandJournalError as exc:
            return error_response(
                request_id,
                exc.code,
                exc.message,
                command_id=command_id,
            )
        except Exception as exc:
            return error_response(
                request_id,
                "internal_error",
                f"PCR daemon request failed: {exc}",
                command_id=command_id,
            )

    def server_close(self) -> None:
        self.shutting_down.set()
        try:
            self.event_watcher.stop()
            self.controller.state_db.broker.close_all()
            self.prompt_delivery.stop()
            super().server_close()
        finally:
            self.socket_path.unlink(missing_ok=True)

    def close(self) -> None:
        self.shutdown()
        self.server_close()
        self.controller.close()

    def start_thread(self) -> threading.Thread:
        thread = threading.Thread(
            target=self.serve_forever,
            name="pcrd-ipc",
            daemon=True,
        )
        thread.start()
        return thread


class PcrdClient:
    def __init__(
        self,
        socket_path: Path,
        *,
        token_path: Path | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.socket_path = socket_path.expanduser().resolve()
        self.token_path = token_path or self.socket_path.with_suffix(".token")
        self.timeout = max(0.1, float(timeout))

    def request(
        self,
        action: str,
        body: Mapping[str, Any] | None = None,
        *,
        client_id: str = "local-cli",
        command_id: str = "",
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        token = ensure_local_token(self.token_path)
        request = RemoteRequest(
            action=action,
            body=dict(body or {}),
            client_id=client_id,
            command_id=command_id,
            expected_revision=expected_revision,
        )
        payload = request.to_mapping()
        payload["auth_token"] = token
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(self.timeout)
            connection.connect(str(self.socket_path))
            connection.sendall(encode_message(payload))
            response = bytearray()
            while len(response) <= MAX_MESSAGE_BYTES + 1:
                chunk = connection.recv(min(65_536, MAX_MESSAGE_BYTES + 2 - len(response)))
                if not chunk:
                    break
                response.extend(chunk)
                if b"\n" in chunk:
                    break
        except OSError as exc:
            raise IpcError(f"Cannot contact PCR daemon at {self.socket_path}: {exc}") from exc
        finally:
            connection.close()
        raw = bytes(response).split(b"\n", 1)[0]
        value = decode_message(raw)
        if not bool(value.get("ok")):
            error = value.get("error")
            if isinstance(error, dict):
                raise IpcError(
                    f"{error.get('code') or 'request_failed'}: "
                    f"{error.get('message') or 'PCR daemon request failed'}"
                )
            raise IpcError("PCR daemon request failed")
        result = value.get("body")
        if not isinstance(result, dict):
            raise IpcError("PCR daemon returned an invalid response")
        return result

    def subscribe_events(
        self,
        *,
        since_revision: int | None = None,
        workspace_ids: list[str] | None = None,
        run_ids: list[str] | None = None,
        kinds: list[str] | None = None,
        heartbeat_seconds: float = 15.0,
        client_id: str = "local-stream",
        stop_event: threading.Event | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Open one persistent Unix socket stream for monotonic revision events."""
        token = ensure_local_token(self.token_path)
        body: dict[str, Any] = {"heartbeat_seconds": heartbeat_seconds}
        if since_revision is not None:
            body["since_revision"] = max(0, int(since_revision))
        if workspace_ids:
            body["workspace_ids"] = list(workspace_ids)
        if run_ids:
            body["run_ids"] = list(run_ids)
        if kinds:
            body["kinds"] = list(kinds)
        request = RemoteRequest(
            action="events.subscribe",
            body=body,
            client_id=client_id,
        )
        payload = request.to_mapping()
        payload["auth_token"] = token
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(self.timeout)
            connection.connect(str(self.socket_path))
            connection.sendall(encode_message(payload))
            stream = connection.makefile("rb")
            try:
                handshake_raw = stream.readline(MAX_MESSAGE_BYTES + 2)
                if not handshake_raw:
                    raise IpcError("PCR daemon closed event stream before handshake")
                handshake = decode_message(handshake_raw.rstrip(b"\n"))
                if not bool(handshake.get("ok")):
                    error = handshake.get("error") or {}
                    raise IpcError(
                        f"{error.get('code') or 'subscribe_failed'}: "
                        f"{error.get('message') or 'Cannot subscribe to PCR events'}"
                    )
                yield handshake
                read_timeout = max(0.25, min(self.timeout, heartbeat_seconds + 5.0))
                connection.settimeout(read_timeout)
                while stop_event is None or not stop_event.is_set():
                    try:
                        line = stream.readline(MAX_MESSAGE_BYTES + 2)
                    except socket.timeout:
                        if stop_event is not None and stop_event.is_set():
                            break
                        continue
                    if not line:
                        break
                    yield decode_message(line.rstrip(b"\n"))
            finally:
                stream.close()
        except OSError as exc:
            raise IpcError(f"PCR event stream disconnected: {exc}") from exc
        finally:
            connection.close()
