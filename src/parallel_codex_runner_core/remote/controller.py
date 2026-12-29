from __future__ import annotations

from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
import json
import platform
import logging
import threading
import time
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Mapping

from platformdirs import user_state_path

from ..codex_models import fast_mode_name, normalize_fast, read_fast
from ..app import get_codex_home
from ..codex_app_server import MAX_AUTOMATIC_IMPORTED_HISTORY_BYTES, MAX_AUTOMATIC_IMPORTED_HISTORY_MESSAGES
from ..codex_usage import CodexUsageReader
from ..conversation_service import (
    DEFAULT_CONVERSATION_LIST_PAGE_BYTES,
    MAX_CONVERSATION_LIST_PAGE_BYTES,
    MAX_CONVERSATION_LIST_PAGE_SIZE,
    ConversationApplicationService,
)
from ..continuation_source import DEFAULT_RECOMMEND_BY, RECOMMENDATION_MODES
from ..conversation_protocol import CONVERSATION_SCHEMA_VERSION
from ..plugin_runtime import (
    DEFAULT_EVENT_PAGE_BYTES,
    DEFAULT_FINAL_MESSAGE_PAGE_BYTES,
    DEFAULT_HISTORY_PAGE_BYTES,
    DEFAULT_RUN_LIST_PAGE_BYTES,
    PluginRunError,
    PluginRunPendingError,
    PluginRunNotAppliedError,
    PluginRunManager,
)
from ..models import (
    DEFAULT_FOLLOW_UP_DELAY_SECONDS,
    DEFAULT_NUM_AGENTS,
    DEFAULT_SUBAGENTS_LIMIT,
    DEFAULT_SYNTHESIS_AGENTS,
)
from ..limits import MAX_AGENT_COUNT
from ..prompt_history import PromptHistoryStore
from ..scoped_history import HistorySchemaCompatibilityError
from ..state_db import DEFAULT_STATE_DB_NAME, PCRStateDB
from ..workspace_config import WorkspaceConfigStore, WorkspaceSettings
from .filesystem import FileSystemBrowser, RemoteFileSystemError
from .journal import CommandJournal
from .devices import DeviceRegistry, DeviceRegistryError
from .errors import RemoteControllerError
from .handlers import (
    ConnectionHandlersMixin,
    ConversationHandlersMixin,
    FollowUpHandlersMixin,
    RunHandlersMixin,
    WorkspaceHandlersMixin,
)
from .controller_relay import (
    ControllerRelayError,
    ControllerRelayHttpError,
    ControllerRelayProxy,
)
from .feedback import FeedbackError, FeedbackStore
from .legacy_actions import (
    LEGACY_DEVICE_ACTIONS,
    LEGACY_LOCAL_FEEDBACK_ACTIONS,
    feedback_client_scope,
    register_legacy_action_handlers,
)
from .imported_chatgpt import ImportedChatGPTError, ImportedChatGPTStore
from .imported_codex import CodexImportCatalog
from .follow_up_queue import (
    FollowUpQueueCoordinator,
    FollowUpQueueError,
    FollowUpQueueStore,
    canonical_follow_up_settings,
)
from .protocol import (
    MAX_RESPONSE_BYTES,
    MINIMUM_CLIENT_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    RemoteRequest,
)
from .relay_config import RelayConfigurationError, RelayConfigurationStore
from .relay_http import RelayHttpClient, RelayHttpError
from .relay_bridge import RelayBridge, RelayLinkStatus
from .relay_state import RelayStateError
from .notifications import RelayRunCompletionMonitor
from .transcript import TRANSCRIPT_SCHEMA_VERSION, transcript_page
from .workspace_registry import WorkspaceRegistry, WorkspaceRegistryError
from .workspace_files import (
    MAX_WORKSPACE_FILE_CHUNK_BYTES,
    WorkspaceFileContext,
    WorkspaceFileError,
    is_source_workspace_reference,
    read_workspace_file,
    resolve_workspace_item,
)


@lru_cache(maxsize=1)
def _daemon_version() -> str:
    try:
        return version("parallel-codex-runner")
    except PackageNotFoundError:
        return "development"


def default_remote_state_dir() -> Path:
    return (
        user_state_path("parallel-codex-runner", appauthor=False) / "remote"
    ).expanduser().resolve()


class RemoteController(
    WorkspaceHandlersMixin,
    ConversationHandlersMixin,
    RunHandlersMixin,
    FollowUpHandlersMixin,
    ConnectionHandlersMixin,
):
    """Stable command surface shared by local UI and remote transports."""

    # Legacy action name -> canonical action name. Aliases dispatch to the
    # canonical handler and remain accepted on the wire indefinitely.
    ACTION_ALIASES: dict[str, str] = {
        "runs.start": "turns.start",
        "runs.continue": "turns.continue",
        "runs.accept_agent": "turns.finalize",
        "runs.get": "turns.get",
        "runs.verify_finalization": "runs.recover_finalization",
    }
    DEPRECATED_ACTIONS: frozenset[str] = frozenset(
        LEGACY_DEVICE_ACTIONS | LEGACY_LOCAL_FEEDBACK_ACTIONS | set(ACTION_ALIASES)
    )
    # Canonical prompt-submitting actions (journal receipts and recovery).
    PROMPT_COMMAND_ACTIONS: frozenset[str] = frozenset({"turns.start", "turns.continue"})

    @classmethod
    def canonical_action(cls, action: str) -> str:
        """Resolve a legacy alias (``runs.start``) to its canonical action."""
        return cls.ACTION_ALIASES.get(action, action)

    READ_ONLY_ACTIONS = frozenset(
        {
            "system.ping",
            "system.health",
            "system.capabilities",
            "events.since",
            "events.subscribe",
            "events.unsubscribe",
            "commands.get",
            "filesystem.roots",
            "filesystem.list",
            "filesystem.inspect",
            "workspaces.list",
            "workspaces.settings.get",
            "workspace.file.read",
            "workspace.item.resolve",
            "settings.defaults.get",
            "devices.list",
            "runs.estimate",
            "runs.list",
            "runs.get",
            "runs.history",
            "runs.events",
            "runs.agent",
            "runs.question",
            "runs.operation",
            "runs.diff",
            "runs.file.preview",
            "conversations.list",
            "conversations.search",
            "conversations.get",
            "chatgpt.import.list",
            "chatgpt.import.get",
            "chatgpt.import.messages",
            "chatgpt.import.search",
            "codex.import.catalog",
            "codex.import.preview",
            "turns.get",
            "storage.summary",
            "codex.resume_sessions",
            "codex.resume_history",
            "codex.model_options",
            "codex.account_usage",
            "codex.accounts.list",
            "codex.accounts.login_poll",
            "prompt_history.list",
            "feedback.list",
            "feedback.get",
            "feedback.attachment",
            "relay.status",
            "controller.status",
            "controller.identity",
            "controller.machines",
            "controller.call",
            "controller.http",
            "controller.completion_watches",
            "followups.get",
            "followups.list",
        }
    )
    MUTATING_ACTIONS = frozenset(
        {
            "filesystem.mkdir",
            "workspaces.add",
            "workspaces.remove",
            "workspaces.select",
            "workspaces.settings.update",
            "settings.defaults.update",
            "devices.pairing_create",
            "devices.pairing_complete",
            "devices.revoke",
            "runs.start",
            "runs.stop",
            "runs.kill_agent",
            "runs.answer_question",
            "runs.retry_agent",
            "runs.resume_external_shutdown",
            "runs.recover_configuration_failures",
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
            "turns.start",
            "turns.continue",
            "turns.finalize",
            "conversations.rename",
            "chatgpt.import.begin",
            "chatgpt.import.append",
            "chatgpt.import.finish",
            "codex.import.select",
            "codex.accounts.switch",
            "codex.accounts.delete",
            "codex.accounts.login_start",
            "codex.accounts.login_cancel",
            "codex.accounts.sync",
            "prompt_history.append",
            "feedback.submit",
            "feedback.add_note",
            "feedback.add_attachment",
            "feedback.remove_attachment",
            "feedback.withdraw",
            "feedback.admin_update",
            "relay.enroll",
            "relay.pairing_create",
            "relay.poll",
            "relay.clear",
            "controller.pair",
            "controller.select",
            "controller.download_macos_update",
            "controller.completion_watch",
            "controller.completion_unwatch",
            "followups.replace",
            "followups.enqueue",
            "followups.reconcile_enqueue",
            "followups.select_agent",
            "followups.clear",
        }
    )

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        manager: PluginRunManager | None = None,
        browser: FileSystemBrowser | None = None,
        registry: WorkspaceRegistry | None = None,
        devices: DeviceRegistry | None = None,
        relay_configuration: RelayConfigurationStore | None = None,
        controller_relay: ControllerRelayProxy | None = None,
        prompt_history: PromptHistoryStore | None = None,
        workspace_config: WorkspaceConfigStore | None = None,
        feedback: FeedbackStore | None = None,
        relay: RelayHttpClient | None = None,
        relay_link_status: RelayLinkStatus | None = None,
    ) -> None:
        self.state_dir = (state_dir or default_remote_state_dir()).expanduser().resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.state_dir.chmod(0o700)
        except OSError:
            pass
        self.state_db = PCRStateDB(self.state_dir / DEFAULT_STATE_DB_NAME)
        self.browser = browser or FileSystemBrowser()
        self.registry = registry or WorkspaceRegistry(
            self.state_dir / "workspaces.json",
            self.browser,
            state_db=self.state_db,
        )
        self.devices = devices or DeviceRegistry(self.state_dir / "devices.json")
        self.manager = manager or PluginRunManager(
            self.state_dir / "plugin",
            detached_workers=True,
            # The desktop and phone are full PCR clients. Their safety limit is
            # actual free disk space plus the explicit large-run confirmation,
            # not the smaller quota intended for unattended plugin calls.
            enforce_storage_quota=False,
            # App conversations are durable, not expiring plugin scratch jobs.
            retain_history=True,
            state_db=self.state_db,
        )
        self._owns_manager = manager is None
        self.codex_usage = CodexUsageReader(self.state_dir / "codex-usage-cache")
        self.imported_chatgpt = ImportedChatGPTStore(self.state_dir / "imported-chatgpt.sqlite3")
        self.codex_import = CodexImportCatalog()
        self.conversations = ConversationApplicationService(
            self.manager,
            self.state_dir / "conversation-state",
            state_db=self.state_db,
        )
        # The daemon shares one client/status with RelayBridge so a single
        # in-process cache backs relay.json and relay-link.json.
        self.relay = relay if relay is not None else RelayHttpClient(self.state_dir)
        self.relay_link_status = (
            relay_link_status
            if relay_link_status is not None
            else RelayLinkStatus(self.state_dir)
        )
        self.controller_relay = controller_relay or ControllerRelayProxy(
            self.state_dir,
            on_push_events=self._handle_remote_push_events,
        )
        if controller_relay is not None and getattr(controller_relay, "on_push_events", None) is None:
            try:
                controller_relay.on_push_events = self._handle_remote_push_events
            except Exception:
                pass
        self.remote_completion_monitor = RelayRunCompletionMonitor(
            self.controller_relay,
            self.state_dir / "relay-run-completion-notifications.json",
        )
        self.relay_configuration = relay_configuration or RelayConfigurationStore(
            self.state_dir / "server.json"
        )
        self.prompt_history = prompt_history or PromptHistoryStore()
        self.feedback = feedback or FeedbackStore(self.state_dir / "feedback")
        self.workspace_config = workspace_config or (
            WorkspaceConfigStore()
            if state_dir is None
            else WorkspaceConfigStore(
                self.state_dir.parent / "workspace_config.json"
            )
        )
        self.follow_up_queues = FollowUpQueueStore(
            self.state_dir / "follow-up-queues.json",
            state_db=self.state_db,
        )
        self.follow_up_coordinator: FollowUpQueueCoordinator | None = None
        self.command_receipt_reader: Callable[[RemoteRequest], dict[str, Any]] | None = None
        self.prompt_delivery_status: Callable[[], dict[str, Any]] | None = None
        self._prompt_lock = threading.Lock()
        self._prompt_admissions: weakref.WeakValueDictionary[str, Any] = weakref.WeakValueDictionary()
        self.command_receipt_store_id: str | None = None
        # _conversations_list synchronizes every run page into the conversation
        # store on the first cursor-less call. That full scan re-reads and
        # re-synchronizes all run history even when runs.json has not changed
        # since the last call, serializing clients behind redundant work.
        # Cache the (mtime_ns, size) stamp of runs.json per workspace so a
        # rapid re-list skips the full resync. The stamp is keyed by workspace
        # path so switching workspaces still forces a fresh sync.
        self._conversation_runs_stamps: dict[tuple[str, str], tuple[int, int] | None] = {}
        self._actions: dict[str, Callable[[RemoteRequest], dict[str, Any]]] = {
            "system.ping": lambda _request: {"status": "ok"},
            "system.health": self._health,
            "system.capabilities": self._capabilities,
            "events.since": self._events_since,
            "events.subscribe": self._events_subscribe,
            "events.unsubscribe": self._events_unsubscribe,
            "commands.get": self._command_receipt,
            "filesystem.roots": self._filesystem_roots,
            "filesystem.list": self._filesystem_list,
            "filesystem.inspect": self._filesystem_inspect,
            "filesystem.mkdir": self._filesystem_mkdir,
            "workspaces.list": self._workspaces_list,
            "workspaces.add": self._workspaces_add,
            "workspaces.select": self._workspaces_select,
            "workspaces.remove": self._workspaces_remove,
            "workspaces.settings.get": self._workspaces_settings_get,
            "workspaces.settings.update": self._workspaces_settings_update,
            "workspace.file.read": self._workspace_file_read,
            "workspace.item.resolve": self._workspace_item_resolve,
            "settings.defaults.get": self._default_settings_get,
            "settings.defaults.update": self._default_settings_update,
            **register_legacy_action_handlers(self),
            "runs.estimate": self._runs_estimate,
            "runs.list": self._runs_list,
            "runs.history": self._runs_history,
            "runs.events": self._runs_events,
            "runs.agent": self._runs_agent,
            "runs.question": self._runs_question,
            "runs.answer_question": self._runs_answer_question,
            "runs.operation": self._runs_operation,
            "runs.diff": self._runs_diff,
            "runs.file.preview": self._runs_file_preview,
            "conversations.list": self._conversations_list,
            "conversations.search": self._conversations_search,
            "conversations.get": self._conversations_get,
            "conversations.rename": self._conversations_rename,
            "chatgpt.import.begin": self._chatgpt_import_begin,
            "chatgpt.import.append": self._chatgpt_import_append,
            "chatgpt.import.finish": self._chatgpt_import_finish,
            "chatgpt.import.list": self._chatgpt_import_list,
            "chatgpt.import.get": self._chatgpt_import_get,
            "chatgpt.import.messages": self._chatgpt_import_messages,
            "chatgpt.import.search": self._chatgpt_import_search,
            "codex.import.catalog": self._codex_import_catalog,
            "codex.import.preview": self._codex_import_preview,
            "codex.import.select": self._codex_import_select,
            "turns.get": self._turns_get,
            "storage.summary": self._storage_summary,
            "runs.stop": self._runs_stop,
            "runs.kill_agent": self._runs_kill_agent,
            "runs.retry_agent": self._runs_retry_agent,
            "runs.resume_external_shutdown": self._runs_resume_external_shutdown,
            "runs.recover_configuration_failures": self._runs_recover_configuration_failures,
            "runs.reject_agent": self._runs_reject_agent,
            "runs.review": lambda request: self.manager.review_run(self._text(request.body, "run_id")),
            "runs.add_agents": self._runs_add_agents,
            "runs.update_synthesis": self._runs_update_synthesis,
            "runs.recover_finalization": self._runs_recover_finalization,
            "runs.discard": self._runs_discard,
            "storage.cleanup": self._storage_cleanup,
            "turns.start": self._runs_start,
            "turns.continue": self._runs_continue,
            "turns.finalize": self._runs_accept_agent,
            "codex.resume_sessions": self._resume_sessions,
            "codex.resume_history": self._resume_history,
            "codex.model_options": self._model_options,
            "codex.account_usage": self._account_usage,
            "codex.accounts.list": self._accounts_list,
            "codex.accounts.switch": self._accounts_switch,
            "codex.accounts.delete": self._accounts_delete,
            "codex.accounts.login_start": self._accounts_login_start,
            "codex.accounts.login_poll": self._accounts_login_poll,
            "codex.accounts.login_cancel": self._accounts_login_cancel,
            "codex.accounts.sync": self._accounts_sync,
            "prompt_history.list": self._prompt_history_list,
            "prompt_history.append": self._prompt_history_append,
            "relay.status": self._relay_status,
            "relay.enroll": self._relay_enroll,
            "relay.pairing_create": self._relay_pairing_create,
            "relay.poll": self._relay_poll,
            "relay.clear": self._relay_clear,
            "controller.status": self._controller_status,
            "controller.identity": self._controller_identity,
            "controller.machines": self._controller_machines,
            "controller.pair": self._controller_pair,
            "controller.select": self._controller_select,
            "controller.call": self._controller_call,
            "controller.http": self._controller_http,
            "controller.download_macos_update": self._controller_download_macos_update,
            "controller.completion_watches": self._controller_completion_watches,
            "controller.completion_watch": self._controller_completion_watch,
            "controller.completion_unwatch": self._controller_completion_unwatch,
            "followups.get": self._followups_get,
            "followups.list": self._followups_list,
            "followups.replace": self._followups_replace,
            "followups.enqueue": self._followups_enqueue,
            "followups.reconcile_enqueue": self._followups_reconcile_enqueue,
            "followups.select_agent": self._followups_select_agent,
            "followups.clear": self._followups_clear,
        }
        for alias, target in self.ACTION_ALIASES.items():
            self._actions[alias] = self._actions[target]
        classified_actions = self.READ_ONLY_ACTIONS | self.MUTATING_ACTIONS
        if classified_actions != self._actions.keys():
            missing = sorted(self._actions.keys() - classified_actions)
            unknown = sorted(classified_actions - self._actions.keys())
            raise RuntimeError(
                "Remote action policy is incomplete"
                f" (missing={missing}, unknown={unknown})"
            )

    @property
    def actions(self) -> tuple[str, ...]:
        return tuple(sorted(self._actions))

    def close(self) -> None:
        if self.follow_up_coordinator is not None:
            self.follow_up_coordinator.stop()
            self.follow_up_coordinator = None
        self.remote_completion_monitor.stop()
        self.controller_relay.close()
        if self._owns_manager:
            self.manager.close()
        self.conversations.close()
        self.follow_up_queues.close()
        self.registry.close()
        self.state_db.close()

    def start_follow_up_coordinator(
        self,
        execute: Callable[[str, Mapping[str, Any], str], dict[str, Any]],
    ) -> None:
        if self.follow_up_coordinator is not None:
            return
        self.follow_up_coordinator = FollowUpQueueCoordinator(
            self.follow_up_queues,
            self,
            execute,
        )
        self.follow_up_coordinator.start()

    def dispatch(self, request: RemoteRequest, *, require_unstarted_continuation: bool = False) -> dict[str, Any]:
        handler = self._actions.get(request.action)
        if handler is None:
            raise RemoteControllerError(
                "unknown_action",
                f"Unknown remote action: {request.action}",
                details={"actions": list(self.actions)},
            )
        try:
            with self._prompt_admission(request):
                if require_unstarted_continuation:
                    if self.canonical_action(request.action) != "turns.continue":
                        raise RemoteControllerError("invalid_argument", "Only a continuation can recover history preparation")
                    return self._runs_continue(request, require_unstarted_continuation=True)
                return handler(request)
        except RemoteControllerError as exc:
            if (request.action in CommandJournal.PROMPT_ACTIONS
                    and exc.code == "workspace_busy" and exc.retryable):
                # Existing clients already keep pcr_operation_pending commands
                # immutable. Do not let them edit a daemon-owned pending prompt.
                raise RemoteControllerError("pcr_operation_pending", exc.message,
                    details=exc.details, retryable=True) from exc
            raise
        except RemoteFileSystemError as exc:
            raise RemoteControllerError("filesystem_error", str(exc)) from exc
        except WorkspaceRegistryError as exc:
            raise RemoteControllerError("workspace_error", str(exc)) from exc
        except WorkspaceFileError as exc:
            raise RemoteControllerError("workspace_file_error", str(exc)) from exc
        except DeviceRegistryError as exc:
            raise RemoteControllerError("device_error", str(exc)) from exc
        except FeedbackError as exc:
            raise RemoteControllerError("feedback_error", str(exc)) from exc
        except ImportedChatGPTError as exc:
            raise RemoteControllerError(exc.code, str(exc)) from exc
        except FollowUpQueueError as exc:
            raise RemoteControllerError(
                exc.code,
                exc.message,
                retryable=exc.retryable,
            ) from exc
        except ControllerRelayHttpError as exc:
            suffix = str(exc.status_code) if exc.status_code is not None else "error"
            raise RemoteControllerError(f"relay_http_{suffix}", str(exc)) from exc
        except ControllerRelayError as exc:
            raise RemoteControllerError("controller_relay_error", str(exc)) from exc
        except RelayHttpError as exc:
            if exc.refresh_token_rejected:
                raise RemoteControllerError(
                    "relay_credentials_rejected",
                    "The server no longer accepts this device's credentials. "
                    "Re-pair with the server to continue.",
                ) from exc
            raise RemoteControllerError(
                "relay_unreachable",
                "Could not reach the relay server. Check your network connection.",
            ) from exc
        except RelayStateError as exc:
            raise RemoteControllerError(
                "relay_state_error",
                "The relay state is corrupted or unreadable.",
            ) from exc
        except RelayConfigurationError as exc:
            raise RemoteControllerError(
                "server_not_configured",
                "This installation is not connected to its server. "
                "Run 'pcrd configure-server' on the Mac to set up the connection.",
                details={"reason": str(exc)},
            ) from exc
        except PluginRunPendingError as exc:
            raise RemoteControllerError(
                "pcr_operation_pending",
                str(exc),
                retryable=True,
            ) from exc
        except HistorySchemaCompatibilityError as exc:
            # Preserve the original command for the delivery coordinator. A
            # native schema change is not invalid user input or proof of rejection.
            raise RemoteControllerError(
                "pcr_operation_pending", str(exc),
                details={"reason": "history_schema_compatibility"},
                retryable=request.action in CommandJournal.PROMPT_ACTIONS,
            ) from exc
        except PluginRunNotAppliedError as exc:
            raise RemoteControllerError(
                exc.error_code or "turn_not_applied",
                exc.user_message or str(exc),
                details={"delivery_outcome": "not_applied"},
            ) from exc
        except PluginRunError as exc:
            raise RemoteControllerError(
                exc.error_code or "pcr_error",
                exc.user_message or str(exc),
            ) from exc
        except (TypeError, ValueError, OverflowError) as exc:
            raise RemoteControllerError("invalid_argument", str(exc)) from exc

    @staticmethod
    def _text(body: Mapping[str, Any], name: str, *, required: bool = True) -> str:
        value = str(body.get(name) or "").strip()
        if required and not value:
            raise RemoteControllerError(
                "invalid_argument", f"{name} must not be empty"
            )
        return value

    @staticmethod
    def _integer(
        body: Mapping[str, Any],
        name: str,
        *,
        default: int | None = None,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> int:
        raw = body.get(name, default)
        if raw is None or isinstance(raw, bool):
            raise RemoteControllerError(
                "invalid_argument", f"{name} must be an integer"
            )
        try:
            value = int(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RemoteControllerError(
                "invalid_argument", f"{name} must be an integer"
            ) from exc
        if minimum is not None and value < minimum:
            raise RemoteControllerError(
                "invalid_argument", f"{name} must be at least {minimum}"
            )
        if maximum is not None and value > maximum:
            raise RemoteControllerError(
                "invalid_argument", f"{name} must not exceed {maximum}"
            )
        return value

    @staticmethod
    def _boolean(
        body: Mapping[str, Any],
        name: str,
        *,
        default: bool = False,
    ) -> bool:
        raw = body.get(name, default)
        if not isinstance(raw, bool):
            raise RemoteControllerError(
                "invalid_argument", f"{name} must be true or false"
            )
        return raw

    @staticmethod
    def _optional_boolean(body: Mapping[str, Any], name: str) -> bool | None:
        raw = body.get(name)
        if raw is None:
            return None
        if not isinstance(raw, bool):
            raise RemoteControllerError(
                "invalid_argument", f"{name} must be true, false, or null"
            )
        return raw

    def _conversation_machine(self) -> tuple[str, str]:
        status = self.relay.status()
        return (
            str(status.get("mac_device_id") or "local"),
            str(status.get("device_name") or platform.node() or "Computer"),
        )

    def _conversation_context(self, workspace_id: str = "") -> dict[str, str]:
        machine_id, machine_name = self._conversation_machine()
        return {
            "machine_id": machine_id,
            "machine_name": machine_name,
            "workspace_id": workspace_id,
        }

    def _ensure_workspace_context_can_change(self, workspace_id: str) -> None:
        """Prevent a remote client from hiding an unfinished run."""
        record = self.registry.require(workspace_id)
        run_id = str(record.last_run_id or "").strip()
        if not run_id:
            return
        get_run = getattr(self.manager, "get_run", None)
        if not callable(get_run):
            return
        try:
            run = get_run(run_id)
        except PluginRunError:
            return
        status = str(run.get("status") or "").strip().lower()
        if status in {"sync_ambiguous", "cleanup_failed"}:
            raise RemoteControllerError(
                "workspace_busy",
                "Resolve the interrupted finalization before changing workspaces.",
                details={"run_id": run_id, "status": status, "delivery_outcome": "not_applied"},
            )
        worker_active = bool(run.get("worker_active"))
        if not worker_active and status not in {
            "preparing",
            "running",
            "stopping",
            "finalizing",
        }:
            finalized = run.get("finalized_agent")
            agents = run.get("agents")
            has_acceptance_candidate = isinstance(agents, list) and any(
                isinstance(agent, dict) and bool(agent.get("can_accept"))
                for agent in agents
            )
            if finalized is not None or not has_acceptance_candidate:
                return
        raise RemoteControllerError(
            "workspace_busy",
            "Finish or discard the current run before changing workspaces.",
            details={"run_id": run_id, "status": status, "delivery_outcome": "not_applied"},
            retryable=worker_active or status in {"preparing", "running", "stopping", "finalizing"},
        )

    def _ensure_run_start_context(
        self,
        path: str,
        workspace_id: str | None,
    ) -> None:
        """Retain older results; only filesystem activity blocks a new topic."""
        payload = self.registry.list()
        records = payload.get("workspaces", [])
        target_id = workspace_id
        if target_id is None:
            target_id = next(
                (
                    str(record.get("workspace_id"))
                    for record in records
                    if isinstance(record, dict)
                    and str(record.get("path") or "") == path
                ),
                None,
            )
        runs: dict[str, Mapping[str, Any]] = {}
        if target_id:
            last_id = self.registry.require(str(target_id)).last_run_id
            get_run = getattr(self.manager, "get_run", None)
            if last_id and callable(get_run):
                try:
                    runs[last_id] = get_run(last_id)
                except PluginRunError:
                    pass
        cursor = ""
        seen_cursors: set[str] = set()
        while True:
            page = self.manager.list_runs(limit=100, workspace=path, cursor=cursor)
            for run in page.get("runs", []):
                if isinstance(run, Mapping) and str(run.get("workspace") or "") == path:
                    runs[str(run.get("run_id") or "")] = run
            cursor = str(page.get("next_cursor") or "")
            if not page.get("has_more") or not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
        for run_id, run in runs.items():
            status = str(run.get("status") or "").lower()
            if bool(run.get("worker_active")) or status in {
                "preparing", "running", "stopping", "finalizing", "sync_ambiguous", "cleanup_failed",
            }:
                raise RemoteControllerError(
                    "workspace_busy",
                    "This workspace is still running or syncing another turn. Your new conversation can be sent when it finishes.",
                    details={"run_id": run_id, "status": status, "delivery_outcome": "not_applied"},
                    retryable=status not in {"sync_ambiguous", "cleanup_failed"},
                )

    def _ensure_continuation_context(self, run_id: str) -> None:
        """An older conversation may resume only after the current run is settled."""
        records = self.registry.list().get("workspaces", [])
        if any(
            isinstance(value, Mapping)
            and str(value.get("last_run_id") or "").strip() == run_id
            for value in records
        ):
            return
        get_run = getattr(self.manager, "get_run", None)
        if not callable(get_run):
            return
        source = get_run(run_id)
        workspace = str(source.get("workspace") or "").strip()
        if not workspace:
            return
        record = next(
            (
                value
                for value in records
                if isinstance(value, Mapping)
                and str(value.get("path") or "") == workspace
            ),
            None,
        )
        if not isinstance(record, Mapping):
            return
        current_run_id = str(record.get("last_run_id") or "").strip()
        if not current_run_id or current_run_id == run_id:
            return
        # Continuing an older candidate can first sync its retained files back;
        # unlike starting a fresh topic, that still needs the current result settled.
        self._ensure_workspace_context_can_change(str(record["workspace_id"]))
        self._ensure_run_start_context(
            workspace,
            str(record.get("workspace_id") or "").strip() or None,
        )

    def _register_workspace(self, path: str, workspace_id: str | None) -> tuple[str, int]:
        if workspace_id:
            self.registry.require(workspace_id)
            return workspace_id, int(self.registry.list()["revision"])
        registered = self.registry.register(path)
        self.workspace_config.initialize_from_defaults(path)
        workspace = dict(registered["workspace"])
        return str(workspace["workspace_id"]), int(registered["revision"])

    def _update_workspace_run_context(
        self,
        path: str,
        *,
        run_id: str,
        resume_session_id: str | None = None,
        only_if_current_run: bool = False,
        initialize_if_unbound: bool = False,
    ) -> tuple[str, int]:
        resolved = str(self.browser.resolve_directory(path))
        registry = self.registry.list()
        record = next(
            (
                item
                for item in registry.get("workspaces", [])
                if str(item.get("path") or "") == resolved
            ),
            None,
        )
        if record is None:
            if only_if_current_run and not initialize_if_unbound:
                return "", int(registry["revision"])
            registered = self.registry.register(resolved, select=False)
            record = dict(registered["workspace"])
        workspace_id = str(record["workspace_id"])
        if (
            only_if_current_run
            and str(record.get("last_run_id") or "") == run_id
            and resume_session_id is not None
            and str(record.get("last_resume_session_id") or "") == resume_session_id
        ):
            # A poll may repair a delayed promotion, but must not repeatedly
            # replace a new conversation or an explicit session selected later.
            return workspace_id, int(registry["revision"])
        expected_run_id = run_id if only_if_current_run else None
        if only_if_current_run and initialize_if_unbound and not record.get("last_run_id"):
            expected_run_id = ""
        if (
            expected_run_id is not None
            and str(record.get("last_run_id") or "") != expected_run_id
        ):
            # update_context would refuse a run that is no longer current;
            # skip opening its write transaction.
            return "", int(registry["revision"])
        revision = self.registry.update_context(
            workspace_id,
            run_id=run_id,
            resume_session_id=resume_session_id,
            expected_run_id=expected_run_id,
        )
        if revision is None:
            if only_if_current_run:
                return "", int(self.registry.list()["revision"])
            raise WorkspaceRegistryError(
                f"Could not update the workspace for PCR run {run_id}"
            )
        if resume_session_id is not None:
            # The promoted session is the next conversation default on every
            # client, not only registry metadata. Persist it beside the other
            # workspace settings so CLI, Android, and macOS cannot drift after
            # a run finishes while one client is offline.
            self.workspace_config.update(
                resolved,
                {"RESUME": resume_session_id or "NO"},
            )
        return workspace_id, revision

    @contextmanager
    def _prompt_admission(self, request: RemoteRequest):
        if request.action not in CommandJournal.PROMPT_ACTIONS:
            yield
            return
        body = request.body
        path = str(body.get("workspace") or "").strip()
        workspace_id = str(body.get("workspace_id") or "").strip()
        run_id = str(body.get("run_id") or "").strip()
        if run_id:
            get_run = getattr(self.manager, "get_run", None)
            if callable(get_run):
                path = str(get_run(run_id).get("workspace") or "").strip()
            else:
                path = str(getattr(self.manager, "workspace", "") or "").strip()
        elif workspace_id:
            path = self.registry.require(workspace_id).path
        key = str(Path(path).expanduser().resolve()) if path else run_id or workspace_id or "default"
        with self._prompt_lock:
            admission = self._prompt_admissions.setdefault(key, threading.Lock())
        if not admission.acquire(blocking=False):
            raise RemoteControllerError("pcr_operation_pending", "This workspace is completing a message handoff",
                                        retryable=True)
        try:
            yield
        finally:
            admission.release()

    def _health(self, _request: RemoteRequest) -> dict[str, Any]:
        started = time.monotonic()
        pcr = self.manager.health()
        manager_finished = time.monotonic()
        delivery = self.prompt_delivery_status() if self.prompt_delivery_status else {}
        with self._prompt_lock:
            admission_count = sum(admission.locked() for admission in list(self._prompt_admissions.values()))
        if delivery.get("pending_count") or delivery.get("active_count") or admission_count:
            pcr = {**pcr, "active_operation": pcr.get("active_operation") or "prompt_delivery"}
        registry = self._workspace_registry_payload()
        registry_finished = time.monotonic()
        result = {
            "status": "ok",
            "pcr": pcr,
            "prompt_delivery": delivery,
            "prompt_admission_count": admission_count,
            "workspace_registry": registry,
            "devices": self.devices.list(),
            "relay": self.relay.status(),
            "link": self.relay_link_status.load(),
        }
        finished = time.monotonic()
        if finished - started >= 1:
            logging.getLogger(__name__).warning(
                "Slow health read: manager=%.3fs registry=%.3fs other=%.3fs",
                manager_finished - started, registry_finished - manager_finished,
                finished - registry_finished,
            )
        return result

    def _command_receipt(self, request: RemoteRequest) -> dict[str, Any]:
        original = RemoteRequest.from_mapping({
            "protocol_version": PROTOCOL_VERSION,
            "client_id": request.client_id,
            "command_id": self._text(request.body, "command_id"),
            "action": self._text(request.body, "action"),
            "body": request.body.get("body"),
            "expected_revision": request.body.get("expected_revision"),
        })
        if self.canonical_action(original.action) not in self.PROMPT_COMMAND_ACTIONS:
            raise RemoteControllerError("invalid_argument", "Only prompt command receipts can be queried")
        if self.command_receipt_reader is None:
            raise RemoteControllerError("unsupported_action", "Command receipt reader is unavailable")
        return {**self.command_receipt_reader(original), "command_id": original.command_id,
                "receipt_store_id": self.command_receipt_store_id}

    def recover_prompt_command(self, request: RemoteRequest) -> dict[str, Any] | None:
        if self.canonical_action(request.action) not in self.PROMPT_COMMAND_ACTIONS:
            return None
        finder = getattr(self.manager, "prompt_command_result", None)
        return finder(CommandJournal.identity(request)) if callable(finder) else None

    def can_retry_prompt_command(self, request: RemoteRequest) -> bool:
        if self.canonical_action(request.action) != "turns.continue":
            return False
        run_id, agent = request.body.get("run_id"), request.body.get("agent")
        if not isinstance(run_id, str) or not isinstance(agent, int) or isinstance(agent, bool):
            return False
        checker = getattr(self.manager, "can_retry_unstarted_continuation", None)
        return bool(callable(checker) and checker(run_id, agent))

    def _capabilities(self, _request: RemoteRequest) -> dict[str, Any]:
        catalog_context = getattr(self.manager, "model_catalog_context", None)
        return {
            **({"model_catalog_context": catalog_context()} if callable(catalog_context) else {}),
            "daemon_name": "pcrd",
            "daemon_version": _daemon_version(),
            "protocol_version": PROTOCOL_VERSION,
            "minimum_client_protocol_version": MINIMUM_CLIENT_PROTOCOL_VERSION,
            "supported_protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
            "transcript_schema_version": TRANSCRIPT_SCHEMA_VERSION,
            "conversation_schema_version": CONVERSATION_SCHEMA_VERSION,
            "maximum_response_bytes": MAX_RESPONSE_BYTES,
            "maximum_agent_count": MAX_AGENT_COUNT,
            "transport": "local",
            "platform": platform.system().lower(),
            "platform_release": platform.release(),
            "actions": list(self.actions),
            "mutating_actions": sorted(self.MUTATING_ACTIONS),
            "action_aliases": dict(self.ACTION_ALIASES),
            "deprecated_actions": sorted(self.DEPRECATED_ACTIONS),
            "filesystem_scope": "user",
            "requires_workspace_allowlist": False,
            "supports_multiple_workspaces": True,
            "supports_event_cursor": True,
            "supports_run_list_cursor": True,
            "supports_byte_bounded_pages": True,
            "supports_final_message_paging": True,
            "supports_daemon_completion_notifications": (
                platform.system().lower() == "darwin"
            ),
            "supports_daemon_remote_completion_notifications": (
                platform.system().lower() == "darwin"
            ),
            "supports_transcript_items": True,
            "supports_run_transcript_pages": True,
            "supports_run_conversation_pages": True,
            "supports_work_operations": True,
            "supports_agent_questions": True,
            "supports_async_agent_questions": True,
            "supports_workspace_settings": True,
            "supports_workspace_file_transfer": True,
            "supports_visual_file_comparison": True,
            "supports_prompt_receipts": True,
            "supports_durable_prompt_handoff": bool(
                self.prompt_delivery_status and self.prompt_delivery_status().get("running")
            ),
            "command_receipt_store_id": self.command_receipt_store_id,
            "supports_workspace_item_resolution": True,
            "supports_default_settings": True,
            "supports_diff_paging": True,
            "supports_device_pairing": True,
            "supports_end_to_end_encryption": True,
            "supports_storage_management": True,
            "supports_feedback": True,
            "supports_daemon_follow_up_queue": True,
            "supports_follow_up_enqueue_reconciliation": True,
            "supports_event_stream": True,
            "supports_monotonic_revision": True,
            "current_revision": self.state_db.current_revision(),
        }

    @staticmethod
    def _string_list(body: Mapping[str, Any], key: str) -> list[str] | None:
        raw = body.get(key)
        if raw is None:
            return None
        if not isinstance(raw, list):
            raise RemoteControllerError("invalid_argument", f"{key} must be a list of strings")
        values = [str(item).strip() for item in raw if str(item).strip()]
        return values or None

    def _events_since(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        since_revision = self._integer(body, "since_revision", default=0, minimum=0)
        limit = self._integer(body, "limit", default=200, minimum=1, maximum=1_000)
        workspace_ids = self._string_list(body, "workspace_ids")
        run_ids = self._string_list(body, "run_ids")
        kinds = self._string_list(body, "kinds")
        self.state_db.poll_external_events()
        page = self.state_db.events_since_page(
            since_revision,
            limit=limit,
            workspace_ids=workspace_ids,
            run_ids=run_ids,
            kinds=kinds,
        )
        return {
            "revision": page.latest_revision,
            "since_revision": since_revision,
            "resync_required": page.resync_required,
            "events": [event.to_mapping() for event in page.events],
            "has_more": page.has_more,
            "next_revision": page.next_revision,
        }

    def _events_subscribe(self, _request: RemoteRequest) -> dict[str, Any]:
        # Handled natively by streaming transports (PcrdServer / RelayBridge).
        return {
            "subscribed": False,
            "revision": self.state_db.current_revision(),
            "streaming_required": True,
        }

    def _events_unsubscribe(self, _request: RemoteRequest) -> dict[str, Any]:
        return {"unsubscribed": True, "revision": self.state_db.current_revision()}

    def _handle_remote_push_events(
        self,
        machine_id: str,
        events: list[dict[str, Any]],
    ) -> None:
        """Forward E2EE push events from a paired remote machine to local subscribers."""
        if not events:
            return
        with self.state_db.transaction() as conn:
            for item in events:
                if not isinstance(item, Mapping):
                    continue
                self.state_db.emit_event_unlocked(
                    conn,
                    kind=str(item.get("kind") or "remote.updated"),
                    machine_id=str(machine_id or "remote"),
                    workspace_id=str(item.get("workspace_id") or ""),
                    conversation_id=str(item.get("conversation_id") or ""),
                    run_id=str(item.get("run_id") or ""),
                    agent=(
                        int(item["agent"])
                        if isinstance(item.get("agent"), int)
                        and not isinstance(item.get("agent"), bool)
                        else None
                    ),
                    payload={
                        **(
                            dict(item.get("payload"))
                            if isinstance(item.get("payload"), Mapping)
                            else {}
                        ),
                        "remote_revision": item.get("revision"),
                    },
                )

    # ------------------------------------------------------------------
    # Native PCR account management
    # ------------------------------------------------------------------

    # Legacy devices.* and local feedback.* handlers live in legacy_actions.py
    # and are registered through register_legacy_action_handlers(self).
