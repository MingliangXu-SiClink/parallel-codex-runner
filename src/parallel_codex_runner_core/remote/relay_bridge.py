from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Protocol

try:
    from websockets.asyncio.client import connect
except ImportError:  # pragma: no cover - optional when only local IPC is used
    def connect(*_args: Any, **_kwargs: Any) -> Any:
        raise ModuleNotFoundError("websockets is required for Relay connections")

from ..state_db import PCRStateDB, StateEvent
from .crypto import RemoteCryptoError
from .protocol import MAX_MESSAGE_BYTES, RemoteRequest, error_response, success_response
from .relay_http import RelayHttpClient, RelayHttpError
from .relay_state import RelayStateError, relay_websocket_url


LOGGER = logging.getLogger(__name__)


class RelayLinkStatus:
    """Tracks relay connection state and persists it to disk."""

    def __init__(self, state_dir: Path) -> None:
        self._path = state_dir / "relay-link.json"
        self._lock = threading.Lock()
        self._state = "unknown"
        self._since: str | None = None
        self._last_error: str | None = None
        self._last_error_at: str | None = None
        # True once this process has recorded a state. From then on the
        # in-memory snapshot is authoritative and load() never touches disk.
        self._updated_in_process = False

    def update(
        self,
        state: str,
        error: str | None = None,
    ) -> None:
        with self._lock:
            self._state = state
            self._since = datetime.now(timezone.utc).isoformat()
            if error:
                self._last_error = error
                self._last_error_at = self._since
            self._updated_in_process = True
            self._persist_locked()

    def _snapshot_locked(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "state": self._state,
            "since": self._since,
        }
        if self._last_error:
            data["last_error"] = self._last_error
            data["last_error_at"] = self._last_error_at
        return data

    def _persist_locked(self) -> None:
        temporary = self._path.with_name(
            f".{self._path.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            data = self._snapshot_locked()
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.chmod(temporary, 0o600)
            os.replace(temporary, self._path)
        except OSError as exc:
            LOGGER.warning("Failed to write relay link status: %s", exc)
            temporary.unlink(missing_ok=True)

    def load(self) -> dict[str, Any]:
        with self._lock:
            if self._updated_in_process:
                return self._snapshot_locked()
            if not self._path.exists():
                return {"state": "unknown"}
            try:
                return json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {"state": "unknown"}


class TrustedRequestExecutor(Protocol):
    def execute(self, payload: Mapping[str, Any]) -> dict[str, Any]: ...


@dataclass
class _RemoteEventSubscription:
    device_id: str
    peer_public_key: str
    expires_at: float
    last_sent_revision: int
    workspace_ids: frozenset[str] | None = None
    run_ids: frozenset[str] | None = None
    kinds: frozenset[str] | None = None
    # False while _register_remote_subscription reads the initial backlog;
    # the push loop skips (but never loses) events for a non-ready entry
    # because it reads from the durable log at last_sent_revision.
    ready: bool = True
    resync_pending: bool = False
    retry_after: float = 0.0


class RelayBridge:
    """Long-lived encrypted bridge between the relay and one pcrd process."""

    MAX_INFLIGHT_REQUESTS = 16
    MAX_DEFERRED_REQUESTS = 128
    DEVICE_KEY_REFRESH_INTERVAL_SECONDS = 60.0

    REMOTE_ACTIONS = frozenset(
        {
            "system.health",
            "system.capabilities",
            "events.since",
            "events.subscribe",
            "events.unsubscribe",
            "filesystem.roots",
            "filesystem.list",
            "filesystem.inspect",
            "filesystem.mkdir",
            "workspaces.list",
            "workspaces.add",
            "workspaces.select",
            "workspaces.remove",
            "workspaces.settings.get",
            "workspaces.settings.update",
            "workspace.file.read",
            "workspace.item.resolve",
            "settings.defaults.get",
            "settings.defaults.update",
            "runs.estimate",
            "runs.start",
            "runs.list",
            "runs.get",
            "conversations.list",
            "conversations.get",
            "conversations.rename",
            "chatgpt.import.begin",
            "chatgpt.import.append",
            "chatgpt.import.finish",
            "chatgpt.import.list",
            "chatgpt.import.get",
            "chatgpt.import.messages",
            "chatgpt.import.search",
            "turns.start",
            "turns.get",
            "turns.continue",
            "turns.finalize",
            "runs.history",
            "runs.events",
            "runs.agent",
            "runs.question",
            "runs.answer_question",
            "runs.operation",
            "runs.diff",
            "storage.summary",
            "runs.stop",
            "runs.kill_agent",
            "runs.retry_agent",
            "runs.reject_agent",
            "runs.review",
            "runs.add_agents",
            "runs.update_synthesis",
            "runs.accept_agent",
        "runs.recover_finalization",
        "runs.verify_finalization",
            "runs.discard",
            "storage.cleanup",
            "runs.continue",
            "codex.resume_sessions",
            "codex.resume_history",
            "codex.model_options",
            "codex.account_usage",
            "prompt_history.list",
            "prompt_history.append",
            "followups.get",
            "followups.list",
            "followups.replace",
            "followups.enqueue",
            "followups.select_agent",
            "followups.clear",
            "relay.status",
            "relay.pairing_create",
            "relay.poll",
            "feedback.submit",
            "feedback.list",
            "feedback.get",
            "feedback.add_note",
            "feedback.add_attachment",
            "feedback.attachment",
            "feedback.remove_attachment",
            "feedback.withdraw",
        }
    )

    def __init__(
        self,
        state_dir: Path,
        executor: TrustedRequestExecutor,
        *,
        state_db: PCRStateDB | None = None,
        http: RelayHttpClient | None = None,
        link_status: RelayLinkStatus | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.http = http if http is not None else RelayHttpClient(state_dir)
        self.executor = executor
        self._state_db: PCRStateDB | None = state_db or getattr(
            getattr(executor, "controller", None),
            "state_db",
            None,
        )
        self._stop = threading.Event()
        # Async mirror of _stop for the bridge's event loop so stop waits never
        # block the loop thread. Set from stop() via call_soon_threadsafe.
        self._async_loop: asyncio.AbstractEventLoop | None = None
        self._async_stop: asyncio.Event | None = None
        self._thread: threading.Thread | None = None
        self._device_keys: dict[str, str] = {}
        self._pairing_poll_lock = threading.Lock()
        self._remote_subscribers_lock = threading.Lock()
        self._remote_subscribers: dict[str, _RemoteEventSubscription] = {}
        # Thread-safe wake-up for the event push loop (set while it runs).
        self._push_wake: Any = None
        self.link_status = (
            link_status if link_status is not None else RelayLinkStatus(state_dir)
        )

    def start(self) -> threading.Thread:
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._thread_main,
            name="pcrd-relay",
            daemon=True,
        )
        self._thread.start()
        return self._thread

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake_async_stop()
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, timeout))

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._run())
        except Exception:
            LOGGER.exception("PCR relay bridge stopped unexpectedly")

    def _wake_async_stop(self) -> None:
        loop = self._async_loop
        event = self._async_stop
        if loop is None or event is None:
            return
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            # The loop already closed; _wait_stop also checks _stop directly.
            pass

    def _bind_async_stop(self) -> None:
        self._async_loop = asyncio.get_running_loop()
        self._async_stop = asyncio.Event()
        if self._stop.is_set():
            self._async_stop.set()

    async def _wait_stop(self, seconds: float) -> bool:
        """Wait up to ``seconds`` without blocking the event loop.

        Returns True when the bridge was asked to stop.
        """
        deadline = time.monotonic() + max(0.0, seconds)
        while not self._stop.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            event = self._async_stop
            if event is not None and self._async_loop is asyncio.get_running_loop():
                try:
                    await asyncio.wait_for(event.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    return self._stop.is_set()
            else:
                await asyncio.sleep(min(0.1, remaining))
        return True

    async def _update_link_status(
        self,
        state: str,
        error: str | None = None,
    ) -> None:
        # relay-link.json is written with a temp file + replace; keep that disk
        # I/O off the event loop thread.
        await asyncio.to_thread(self.link_status.update, state, error)

    async def _run(self) -> None:
        # asyncio.to_thread uses the loop's default executor. Its stock size
        # (min(32, cpu + 4)) can be fully occupied by MAX_INFLIGHT_REQUESTS
        # blocking RPCs, starving the receive loop's store.load and accepted
        # acknowledgement handling. Reserve headroom for the loop itself.
        executor = ThreadPoolExecutor(
            max_workers=self.MAX_INFLIGHT_REQUESTS + 8,
            thread_name_prefix="pcrd-relay-io",
        )
        asyncio.get_running_loop().set_default_executor(executor)
        try:
            await self._run_bridge()
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    async def _run_bridge(self) -> None:
        self._bind_async_stop()
        delay = 1.0
        force_refresh = False
        while not self._stop.is_set():
            try:
                configured = await asyncio.to_thread(self.http.store.load)
            except RelayStateError as exc:
                LOGGER.error("PCR relay state is invalid: %s", exc)
                if await self._wait_stop(5.0):
                    break
                continue
            if configured is None or not configured.paired:
                await self._update_link_status("not_configured")
                if await self._wait_stop(2.0):
                    break
                continue
            try:
                state = await asyncio.to_thread(
                    self.http.ensure_access_token,
                    force_refresh=force_refresh,
                )
                await self._refresh_device_keys()
                headers = {"Authorization": f"Bearer {state.access_token}"}
                async with connect(
                    relay_websocket_url(state.base_url),
                    additional_headers=headers,
                    # A user-level macOS SOCKS proxy may be configured even
                    # when its optional Python transport isn't installed.
                    # The relay is an explicitly configured endpoint, so keep
                    # this daemon connection direct and deterministic.
                    proxy=None,
                    max_size=MAX_MESSAGE_BYTES * 2,
                    open_timeout=15,
                    ping_interval=20,
                    ping_timeout=20,
                ) as websocket:
                    delay = 1.0
                    force_refresh = False
                    LOGGER.info("PCR relay bridge connected to %s", state.base_url)
                    await self._update_link_status("connected")
                    await self._connected_loop(websocket)
            except RelayHttpError as exc:
                if exc.refresh_token_rejected:
                    LOGGER.warning(
                        "PCR relay credentials are no longer accepted; waiting for re-pairing"
                    )
                    await self._update_link_status(
                        "credentials_rejected",
                        error="Credentials no longer accepted; re-pairing required",
                    )
                    await self._wait_for_relay_state_change_async(
                        configured.updated_at,
                        timeout=15 * 60,
                    )
                    delay = 1.0
                    force_refresh = False
                    continue
                LOGGER.warning("PCR relay bridge is unavailable: %s", exc)
                await self._update_link_status("connecting", error=str(exc))
                force_refresh = exc.status_code == 401
            except RelayStateError as exc:
                LOGGER.warning("PCR relay bridge is unavailable: %s", exc)
                await self._update_link_status("connecting", error=str(exc))
                force_refresh = False
            except Exception as exc:
                LOGGER.warning("PCR relay connection closed: %s", exc)
                await self._update_link_status("connecting", error=str(exc))
                force_refresh = True
            if await self._wait_stop(delay):
                break
            delay = min(delay * 2, 30.0)

    async def _wait_for_relay_state_change_async(
        self,
        previous_updated_at: str,
        *,
        timeout: float,
        poll_interval: float = 2.0,
    ) -> None:
        deadline = time.monotonic() + max(1.0, timeout)
        poll_interval = max(0.01, poll_interval)
        while not self._stop.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if await self._wait_stop(min(poll_interval, remaining)):
                return
            try:
                current = await asyncio.to_thread(self.http.store.load)
            except RelayStateError:
                return
            if current is None or current.updated_at != previous_updated_at:
                return

    async def _refresh_device_keys(self) -> None:
        state = await asyncio.to_thread(self.http.store.load)
        trusted = dict(state.trusted_device_keys) if state is not None else {}
        devices = await asyncio.to_thread(self.http.list_devices)
        self._device_keys = {}
        for item in devices:
            device_id = str(item.get("device_id") or "")
            public_key = str(item.get("public_key") or "")
            if (
                item.get("status") == "active"
                and trusted.get(device_id) == public_key
            ):
                self._device_keys[device_id] = public_key
        await asyncio.to_thread(
            self.http.store.remove_unavailable_trusted_devices,
            dict(self._device_keys),
            expected=trusted,
        )

    async def _periodically_refresh_device_keys(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(self.DEVICE_KEY_REFRESH_INTERVAL_SECONDS)
            if self._stop.is_set():
                return
            try:
                await self._refresh_device_keys()
            except (RelayHttpError, RelayStateError) as exc:
                # The WebSocket may remain healthy while the device-list HTTP
                # request is briefly unavailable. Keep serving the current
                # peers and retry on the next interval.
                LOGGER.warning("Cannot refresh paired Relay devices: %s", exc)

    async def _connected_loop(self, websocket: Any) -> None:
        # Finalize and cleanup can take tens of seconds. Keep receiving refresh
        # and stop requests while those operations run, but cap concurrency so
        # a client cannot create an unbounded number of executor threads.
        tasks: set[asyncio.Task[None]] = set()
        deferred_envelopes: deque[dict[str, Any]] = deque()
        send_lock = asyncio.Lock()
        pending_submissions: dict[str, asyncio.Future[None]] = {}
        device_refresh_task = asyncio.create_task(
            self._periodically_refresh_device_keys()
        )
        event_push_task = asyncio.create_task(
            self._push_remote_events_loop(
                websocket,
                send_lock=send_lock,
                pending_submissions=pending_submissions,
            )
        )

        def reap_finished() -> None:
            for task in tuple(tasks):
                if not task.done():
                    continue
                tasks.remove(task)
                try:
                    task.result()
                except asyncio.CancelledError:
                    pass
                except Exception:
                    LOGGER.exception("PCR relay request handler failed")

        def launch_available() -> None:
            while (
                deferred_envelopes
                and len(tasks) < self.MAX_INFLIGHT_REQUESTS
            ):
                tasks.add(
                    asyncio.create_task(
                        self._handle_envelope(
                            websocket,
                            deferred_envelopes.popleft(),
                            send_lock=send_lock,
                            pending_submissions=pending_submissions,
                        )
                    )
                )

        try:
            while not self._stop.is_set():
                reap_finished()
                launch_available()

                # store.load() is stat-cached, but a stat or refresh can still
                # touch disk/flock; never run it on the event loop thread.
                state = await asyncio.to_thread(self.http.store.load)
                if state is None or not state.paired:
                    await websocket.close(
                        code=1000,
                        reason="relay configuration removed",
                    )
                    return
                try:
                    raw = await asyncio.wait_for(websocket.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                if isinstance(raw, bytes):
                    try:
                        raw = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        continue
                try:
                    message = json.loads(raw)
                except (TypeError, json.JSONDecodeError):
                    continue
                if not isinstance(message, dict):
                    continue
                message_type = str(message.get("type") or "")
                if message_type in {"accepted", "rejected"}:
                    message_id = str(message.get("message_id") or "")
                    waiter = pending_submissions.pop(message_id, None)
                    if waiter is None or waiter.done():
                        continue
                    if message_type == "accepted":
                        waiter.set_result(None)
                    else:
                        waiter.set_exception(
                            RelayStateError(
                                str(message.get("message") or "Relay rejected response")
                            )
                        )
                    continue
                if message_type != "envelope":
                    continue
                if len(tasks) < self.MAX_INFLIGHT_REQUESTS:
                    tasks.add(
                        asyncio.create_task(
                            self._handle_envelope(
                                websocket,
                                message,
                                send_lock=send_lock,
                                pending_submissions=pending_submissions,
                            )
                        )
                    )
                    continue
                if len(deferred_envelopes) < self.MAX_DEFERRED_REQUESTS:
                    deferred_envelopes.append(dict(message))
                    continue
                LOGGER.warning(
                    "PCR relay request queue is full; reconnecting to preserve backpressure"
                )
                await websocket.close(code=1013, reason="PCR request queue is full")
                return
        finally:
            device_refresh_task.cancel()
            event_push_task.cancel()
            await asyncio.gather(
                device_refresh_task,
                event_push_task,
                return_exceptions=True,
            )
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            for waiter in pending_submissions.values():
                if not waiter.done():
                    waiter.cancel()
            pending_submissions.clear()

    async def _peer_key(self, device_id: str) -> str:
        value = self._device_keys.get(device_id, "")
        if value:
            return value
        await self._refresh_device_keys()
        value = self._device_keys.get(device_id, "")
        if value:
            return value

        # Android starts loading the machine immediately after approving the QR
        # code. That first request can reach the long-lived bridge just before
        # the desktop client has polled and persisted the approved pairing. Let
        # pcrd complete its own pending pairing instead of acknowledging and
        # permanently discarding the phone's bootstrap request.
        try:
            pairing_completed = await asyncio.to_thread(
                self._complete_pending_pairing
            )
        except (RelayHttpError, RelayStateError) as exc:
            LOGGER.warning("Cannot complete pending Relay pairing: %s", exc)
            pairing_completed = False
        if pairing_completed:
            await self._refresh_device_keys()
            value = self._device_keys.get(device_id, "")
        if not value:
            raise RemoteCryptoError("Sender device is not active or paired")
        return value

    def _complete_pending_pairing(self) -> bool:
        with self._pairing_poll_lock:
            state = self.http.store.load()
            if state is None or not state.pairing_id or not state.poll_token:
                return False
            result = self.http.poll_pairing(
                expected_pairing_id=state.pairing_id
            )
            return str(result.get("pairing_status") or "").casefold() == "approved"

    async def _handle_envelope(
        self,
        websocket: Any,
        message: Mapping[str, Any],
        *,
        send_lock: asyncio.Lock | None = None,
        pending_submissions: dict[str, asyncio.Future[None]] | None = None,
    ) -> None:
        message_id = str(message.get("message_id") or "")
        sender_id = str(message.get("sender_device_id") or "")
        target_id = str(message.get("target_device_id") or "")
        ciphertext = str(message.get("ciphertext") or "")
        try:
            sequence = int(message.get("sequence"))
        except (TypeError, ValueError, OverflowError):
            await self._acknowledge(websocket, message_id, send_lock=send_lock)
            return
        state = await asyncio.to_thread(self.http.store.load)
        if state is None or target_id != state.mac_device_id:
            await self._acknowledge(websocket, message_id, send_lock=send_lock)
            return
        try:
            peer_key = await self._peer_key(sender_id)
            plaintext = self.http.keys.decrypt(
                peer_key,
                ciphertext,
                message_id=message_id,
                sender_device_id=sender_id,
                target_device_id=target_id,
                sequence=sequence,
            )
        except RemoteCryptoError as exc:
            LOGGER.warning("Discarding invalid encrypted relay envelope: %s", exc)
            await self._acknowledge(websocket, message_id, send_lock=send_lock)
            return
        if plaintext.get("type") != "request" or not isinstance(
            plaintext.get("request"), Mapping
        ):
            await self._acknowledge(websocket, message_id, send_lock=send_lock)
            return
        request = dict(plaintext["request"])
        request["client_id"] = sender_id
        action = str(request.get("action") or "")
        if action not in self.REMOTE_ACTIONS:
            request_id = str(request.get("request_id") or "unknown")
            response = error_response(
                request_id,
                "remote_action_forbidden",
                "This action is available only to local machine clients",
                command_id=str(request.get("command_id") or request_id),
            )
        elif action == "events.subscribe" and self._state_db is not None:
            response = await asyncio.to_thread(
                self._register_remote_subscription,
                sender_id,
                peer_key,
                request,
            )
        elif action == "events.unsubscribe" and self._state_db is not None:
            response = self._unregister_remote_subscription(sender_id, request)
        else:
            response = await asyncio.to_thread(self.executor.execute, request)
            if action == "system.capabilities":
                response = self._remote_capabilities(response)
        await self._send_response(
            websocket,
            target_device_id=sender_id,
            peer_public_key=peer_key,
            response=response,
            send_lock=send_lock,
            pending_submissions=pending_submissions,
        )
        await self._acknowledge(websocket, message_id, send_lock=send_lock)

    def _register_remote_subscription(
        self,
        sender_id: str,
        peer_public_key: str,
        raw_request: Mapping[str, Any],
    ) -> dict[str, Any]:
        assert self._state_db is not None
        req = RemoteRequest.from_mapping(raw_request)
        body = req.body
        raw_since = body.get("since_revision")
        since_revision = (
            max(0, int(raw_since))
            if raw_since is not None and not isinstance(raw_since, bool)
            else None
        )
        try:
            ttl = min(900.0, max(30.0, float(body.get("ttl_seconds", 300.0))))
        except (TypeError, ValueError):
            ttl = 300.0

        def _frozenset_filter(key: str) -> frozenset[str] | None:
            raw = body.get(key)
            if not isinstance(raw, list):
                return None
            values = frozenset(str(x).strip() for x in raw if str(x).strip())
            return values or None

        ws_filter = _frozenset_filter("workspace_ids")
        run_filter = _frozenset_filter("run_ids")
        kind_filter = _frozenset_filter("kinds")
        self._state_db.poll_external_events()
        # Register BEFORE reading the backlog so no event committed in between
        # can fall into a gap. The entry stays non-ready until its cursor is
        # known; the push loop then catches up from the durable log.
        remote_sub = _RemoteEventSubscription(
            device_id=sender_id,
            peer_public_key=peer_public_key,
            expires_at=time.monotonic() + ttl,
            last_sent_revision=since_revision or 0,
            workspace_ids=ws_filter,
            run_ids=run_filter,
            kinds=kind_filter,
            ready=False,
        )
        with self._remote_subscribers_lock:
            self._remote_subscribers[sender_id] = remote_sub
        try:
            if since_revision is None:
                latest_revision = self._state_db.current_revision()
                events: list[StateEvent] = []
                resync_required = False
                cursor = latest_revision
            else:
                page = self._state_db.events_since_page(
                    since_revision,
                    limit=50,
                    workspace_ids=list(ws_filter) if ws_filter else None,
                    run_ids=list(run_filter) if run_filter else None,
                    kinds=list(kind_filter) if kind_filter else None,
                )
                events = page.events
                latest_revision = page.latest_revision
                # A truncated backlog cannot be delivered losslessly here.
                resync_required = page.resync_required or page.has_more
                cursor = latest_revision if resync_required else page.next_revision
        except BaseException:
            with self._remote_subscribers_lock:
                if self._remote_subscribers.get(sender_id) is remote_sub:
                    self._remote_subscribers.pop(sender_id, None)
            raise

        with self._remote_subscribers_lock:
            remote_sub.last_sent_revision = cursor
            remote_sub.ready = True
        wake = self._push_wake
        if wake is not None:
            wake()
        return success_response(
            req,
            {
                "subscribed": True,
                "revision": latest_revision,
                "resync_required": resync_required,
                "ttl_seconds": ttl,
                "events": [ev.to_mapping() for ev in events],
            },
            revision=latest_revision,
        )

    def _unregister_remote_subscription(
        self,
        sender_id: str,
        raw_request: Mapping[str, Any],
    ) -> dict[str, Any]:
        assert self._state_db is not None
        req = RemoteRequest.from_mapping(raw_request)
        with self._remote_subscribers_lock:
            self._remote_subscribers.pop(sender_id, None)
        rev = self._state_db.current_revision()
        return success_response(
            req,
            {"unsubscribed": True, "revision": rev},
            revision=rev,
        )

    async def _push_remote_events_loop(
        self,
        websocket: Any,
        *,
        send_lock: asyncio.Lock,
        pending_submissions: dict[str, asyncio.Future[None]],
    ) -> None:
        if self._state_db is None:
            return
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()

        def notify() -> None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

        subscription = self._state_db.broker.subscribe(on_notify=notify)
        self._push_wake = notify
        try:
            while not self._stop.is_set():
                # The broker subscription is only a wake-up / overflow signal;
                # events are read from the durable log at each subscriber's
                # acknowledged cursor so a failed send never drops them.
                wake.clear()
                pending, overflow, closed = subscription.drain(timeout=0.0)
                if closed:
                    return
                if not pending and not overflow:
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=2.0)
                        # Coalesce rapid bursts over a short 100ms window.
                        await asyncio.sleep(0.1)
                    except asyncio.TimeoutError:
                        pass
                    _more, more_overflow, closed = subscription.drain(timeout=0.0)
                    if closed:
                        return
                    overflow = overflow or more_overflow
                now = time.monotonic()
                with self._remote_subscribers_lock:
                    expired = [
                        dev_id
                        for dev_id, sub in self._remote_subscribers.items()
                        if sub.expires_at <= now
                    ]
                    for dev_id in expired:
                        self._remote_subscribers.pop(dev_id, None)
                    subscribers = list(self._remote_subscribers.values())
                    if overflow:
                        for remote_sub in subscribers:
                            remote_sub.resync_pending = True
                for remote_sub in subscribers:
                    if self._stop.is_set():
                        return
                    await self._push_to_remote_subscriber(
                        websocket,
                        remote_sub,
                        send_lock=send_lock,
                        pending_submissions=pending_submissions,
                    )
        finally:
            if self._push_wake is notify:
                self._push_wake = None
            subscription.close()

    async def _push_to_remote_subscriber(
        self,
        websocket: Any,
        remote_sub: _RemoteEventSubscription,
        *,
        send_lock: asyncio.Lock,
        pending_submissions: dict[str, asyncio.Future[None]],
    ) -> None:
        assert self._state_db is not None
        with self._remote_subscribers_lock:
            if not remote_sub.ready or time.monotonic() < remote_sub.retry_after:
                return
            since = remote_sub.last_sent_revision
            resync = remote_sub.resync_pending
        try:
            page = await asyncio.to_thread(
                self._state_db.events_since_page,
                since,
                limit=50,
                workspace_ids=list(remote_sub.workspace_ids) if remote_sub.workspace_ids else None,
                run_ids=list(remote_sub.run_ids) if remote_sub.run_ids else None,
                kinds=list(remote_sub.kinds) if remote_sub.kinds else None,
            )
        except Exception as exc:
            LOGGER.warning(
                "Cannot read state events for %s after revision %d; will retry: %s",
                remote_sub.device_id,
                since,
                exc,
            )
            with self._remote_subscribers_lock:
                remote_sub.retry_after = time.monotonic() + 2.0
            return
        resync = resync or page.resync_required or page.has_more
        if resync:
            events: list[StateEvent] = []
            target_revision = page.latest_revision
        else:
            events = page.events
            target_revision = page.next_revision
        if not resync and not events:
            # Only filtered-out rows (or nothing) after the cursor.
            if target_revision > since:
                with self._remote_subscribers_lock:
                    if remote_sub.last_sent_revision == since:
                        remote_sub.last_sent_revision = target_revision
            return
        try:
            accepted = await self._send_event_batch(
                websocket,
                target_device_id=remote_sub.device_id,
                peer_public_key=remote_sub.peer_public_key,
                events=events,
                send_lock=send_lock,
                pending_submissions=pending_submissions,
                revision=target_revision,
                resync_required=resync,
            )
        except Exception as exc:
            accepted = False
            LOGGER.warning(
                "Could not push %s to %s (revisions %d..%d); will retry: %s",
                "resync marker" if resync else f"{len(events)} event(s)",
                remote_sub.device_id,
                since,
                target_revision,
                str(exc) or type(exc).__name__,
            )
        else:
            if not accepted:
                LOGGER.warning(
                    "Could not push events to %s: relay state unavailable; will retry",
                    remote_sub.device_id,
                )
        with self._remote_subscribers_lock:
            if not accepted:
                remote_sub.retry_after = time.monotonic() + 2.0
                return
            # Advance only after the relay accepted the batch.
            remote_sub.retry_after = 0.0
            if remote_sub.last_sent_revision == since:
                remote_sub.last_sent_revision = max(since, target_revision)
                if resync:
                    remote_sub.resync_pending = False

    async def _send_event_batch(
        self,
        websocket: Any,
        *,
        target_device_id: str,
        peer_public_key: str,
        events: list[StateEvent],
        send_lock: asyncio.Lock,
        pending_submissions: dict[str, asyncio.Future[None]],
        revision: int | None = None,
        resync_required: bool = False,
    ) -> bool:
        """Send one event batch; True only once the relay accepted it."""
        state = await asyncio.to_thread(self.http.store.load)
        if state is None:
            return False
        sequence = await asyncio.to_thread(self.http.store.next_sequence)
        message_id = f"event-{uuid.uuid4().hex}"
        latest_revision = (
            int(revision) if revision is not None else events[-1].revision
        )
        ciphertext = self.http.keys.encrypt(
            peer_public_key,
            {
                "type": "event_batch",
                "revision": latest_revision,
                "resync_required": bool(resync_required),
                "events": [ev.to_mapping() for ev in events],
            },
            message_id=message_id,
            sender_device_id=state.mac_device_id,
            target_device_id=target_device_id,
            sequence=sequence,
        )
        payload = json.dumps(
            {
                "message_id": message_id,
                "target_device_id": target_device_id,
                "sequence": sequence,
                "ciphertext": ciphertext,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        acceptance = asyncio.get_running_loop().create_future()
        pending_submissions[message_id] = acceptance
        try:
            async with send_lock:
                await websocket.send(payload)
            await asyncio.wait_for(acceptance, timeout=5.0)
        finally:
            if pending_submissions.get(message_id) is acceptance:
                pending_submissions.pop(message_id, None)
        return True

    @classmethod
    def _remote_capabilities(
        cls,
        response: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized = dict(response)
        body = response.get("body")
        if not bool(response.get("ok")) or not isinstance(body, Mapping):
            return normalized
        remote_body = dict(body)
        remote_body["transport"] = "relay"
        advertised = body.get("actions")
        if isinstance(advertised, list):
            available = {
                action for action in advertised if isinstance(action, str)
            }
            # Reaching this method proves the capability action itself works,
            # even when an older daemon omitted it from its advertised list.
            available.add("system.capabilities")
            remote_body["actions"] = sorted(cls.REMOTE_ACTIONS & available)
        else:
            remote_body["actions"] = sorted(cls.REMOTE_ACTIONS)
        mutating = body.get("mutating_actions")
        if isinstance(mutating, list):
            exposed_actions = set(remote_body["actions"])
            remote_body["mutating_actions"] = sorted(
                action
                for action in mutating
                if isinstance(action, str) and action in exposed_actions
            )
        normalized["body"] = remote_body
        return normalized

    async def _send_response(
        self,
        websocket: Any,
        *,
        target_device_id: str,
        peer_public_key: str,
        response: Mapping[str, Any],
        send_lock: asyncio.Lock | None = None,
        pending_submissions: dict[str, asyncio.Future[None]] | None = None,
    ) -> None:
        state = await asyncio.to_thread(self.http.store.load)
        if state is None:
            raise RelayStateError("Relay state disappeared while sending a response")
        sequence = await asyncio.to_thread(self.http.store.next_sequence)
        message_id = f"message-{uuid.uuid4().hex}"
        ciphertext = self.http.keys.encrypt(
            peer_public_key,
            {"type": "response", "response": dict(response)},
            message_id=message_id,
            sender_device_id=state.mac_device_id,
            target_device_id=target_device_id,
            sequence=sequence,
        )
        payload = json.dumps(
            {
                "message_id": message_id,
                "target_device_id": target_device_id,
                "sequence": sequence,
                "ciphertext": ciphertext,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        acceptance: asyncio.Future[None] | None = None
        if pending_submissions is not None:
            acceptance = asyncio.get_running_loop().create_future()
            pending_submissions[message_id] = acceptance
        try:
            if send_lock is None:
                await websocket.send(payload)
            else:
                async with send_lock:
                    await websocket.send(payload)
            if acceptance is not None:
                await asyncio.wait_for(acceptance, timeout=15.0)
        finally:
            if (
                acceptance is not None
                and pending_submissions is not None
                and pending_submissions.get(message_id) is acceptance
            ):
                pending_submissions.pop(message_id, None)

    @staticmethod
    async def _acknowledge(
        websocket: Any,
        message_id: str,
        *,
        send_lock: asyncio.Lock | None = None,
    ) -> None:
        if not message_id:
            return
        payload = json.dumps(
            {"type": "ack", "message_id": message_id},
            separators=(",", ":"),
        )
        if send_lock is None:
            await websocket.send(payload)
        else:
            async with send_lock:
                await websocket.send(payload)
