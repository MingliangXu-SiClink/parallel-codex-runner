from __future__ import annotations

import argparse
import base64
import binascii
import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from copy import deepcopy
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

from platformdirs import user_state_dir

from .app import (
    LARGE_RUN_STORAGE_WARNING_BYTES,
    available_storage_bytes,
    copy_codex_support_entries,
    estimate_run_storage,
    estimate_staged_run_storage,
    format_storage_bytes,
    get_codex_home,
    list_resume_sessions,
    normalize_recommend_by,
    promote_best_codex_session_to_workspace,
    retained_resume_preparation,
    retained_execution_preparation,
    configuration_failed_before_input,
    agent_execution_workspace,
    run_additional_agents,
    run_once,
    run_synthesis_refresh,
    scrub_agent_codex_homes,
    select_best_result,
    subagent_resume_error,
    validate_args,
)
from .codex_models import CodexModelRegistry, FastSetting, fast_fields, normalize_fast, read_fast
from .native_history import find_rollout_path_for_session, history_rollout_path, load_codex_session_history
from .resume_history import open_rollout
from .codex_model_cache import CodexModelCacheManager
from .codex_cli import format_fast_mode
from .agent_questions import QuestionError, QuestionStore
from .recommendation import MODEL_REVIEW, RecommendationRecord, initial_review, review_results, save_review
from .continuation_source import DEFAULT_RECOMMEND_BY, select_continuation_source
from .conversation_state import _turn_phase
from .finalization import FinalizationStageError, finalize_candidate_workspace
from .state_db import PCRStateDB
from .limits import MAX_AGENT_COUNT, validate_agent_count
from .models import (
    AGENT_ROLE_CANDIDATE,
    AGENT_ROLE_SYNTHESIS,
    AgentResult,
    AgentSpec,
    CodexHistoryEntry,
    DEFAULT_FOLLOW_UP_DELAY_SECONDS,
    DEFAULT_NUM_AGENTS,
    DEFAULT_SUBAGENTS_LIMIT,
    agent_spec_by_index,
    expand_agent_specs,
    normalize_agent_role,
    normalize_agent_specs,
)
from .paths import choose_run_base, is_relative_to
from .synthesis import (
    failed_synthesis_preparation_fingerprint,
    normalize_synthesis_effort,
    normalize_synthesis_fast,
    normalize_synthesis_model,
)
from .workspace import (
    WorkspaceSyncPreflightError,
    capture_sync_receipt,
    cleanup_workspace_copies,
    estimate_path_storage_bytes,
    execution_workspace_mode,
    source_workspace_lease,
    sync_best_workspace_back,
    verify_sync_receipt,
)
from .plugin.answer_pages import (
    DEFAULT_FINAL_MESSAGE_PAGE_BYTES,
    FINAL_MESSAGE_READ_ATTEMPTS,
    MAX_FINAL_MESSAGE_PAGE_BYTES,
    FinalMessagePages,
    read_utf8_text_page as _read_utf8_text_page,
)
from .plugin.errors import PluginRunError, PluginRunNotAppliedError, PluginRunPendingError
from .plugin.queries import PluginQueriesMixin
from .plugin.questions import PluginQuestionsMixin
from .plugin.recovery import PluginRecoveryMixin
from .plugin.results import PluginResultsMixin
from .plugin.storage import PluginStorageMixin
from .plugin.artifacts import (
    ArtifactError,
    ArtifactStore,
    write_json_atomic,
    write_text_atomic,
)
from .plugin.cache import LruCache, file_fingerprint
from .plugin.live_diff import LiveDiffSnapshots, live_diff_page
from .plugin.events import EventLog
from .plugin.history_pages import DEFAULT_HISTORY_PAGE_BYTES, HistorySource
from .plugin.operation_pages import OperationOutputPages
from .plugin.progress import RunProgressProjection, result_fingerprint
from .plugin.lifecycle import (
    DEFAULT_ARTIFACT_RETENTION_SECONDS,
    DEFAULT_EVENT_LOG_MAX_BYTES,
    DEFAULT_EVENT_LOG_RETENTION_SECONDS,
    DEFAULT_RUN_TTL_SECONDS,
    DEFAULT_STORAGE_QUOTA_BYTES,
    EVENT_LOG_PRUNE_MIN_AGE_SECONDS,
    FileSignal,
    RunOperationBusyError,
    RunOperationLock,
    WORKER_PROTOCOL_VERSION,
    configured_non_negative_int,
    configured_positive_int,
    candidate_requests_accepting,
    deadline_timestamp,
    enqueue_candidate_requests,
    enqueue_worker_operation,
    initialize_candidate_requests,
    new_worker_operation_id,
    locked_synthesis_config,
    pid_is_alive,
    read_json,
    spawn_worker,
    utc_deadline,
    worker_candidate_requests_path,
    worker_response_path,
    worker_synthesis_config_path,
    worker_status_path,
)
from .plugin.state import (
    MAX_READABLE_STATE_VERSION,
    STATE_VERSION,
    JsonStateStore,
    ManagedRun,
    int_key_dict as _int_key_dict,
    positive_ints as _positive_ints,
    safe_int as _safe_int,
    utc_now as _utc_now,
)
from .run_statuses import TERMINAL_AGENT_STATUSES
from .visible_paths import (
    WorkspacePathMapping,
    WorkspaceReferenceState,
    rewrite_workspace_references,
    session_mapping_path,
)


from .plugin.constants import (
    ACTIVE_RUN_STATES,
    DEFAULT_EVENT_PAGE_BYTES,
    DEFAULT_RUN_LIST_PAGE_BYTES,
    FINAL_RUN_STATES,
    MAX_DIFF_PAGE_CHARS,
    MAX_EVENT_PAGE,
    MAX_EVENT_PAGE_BYTES,
    MAX_RUN_LIST_PAGE_BYTES,
    MAX_STORAGE_SUMMARY_RUNS,
    REPLAY_ONLY_PROGRESS_EVENTS,
    RESUME_CACHE_SIZE,
    RESUME_COMPLETE_CACHE_SECONDS,
    RESUME_INCOMPLETE_CACHE_SECONDS,
    RUN_ID_PATTERN,
    UNMANAGED_STORAGE_CACHE_SECONDS,
)
CANDIDATE_CLEANUP_RETRY_SECONDS = 60.0


def _run_recommend_by(run: ManagedRun) -> str:
    """Return the run's configured recommendation strategy."""

    raw = getattr(run, "recommend_by", None) or run.config.get("recommend_by")
    text = str(raw or "").strip()
    if not text:
        return DEFAULT_RECOMMEND_BY
    try:
        value = normalize_recommend_by(text)
    except Exception:
        return DEFAULT_RECOMMEND_BY
    return value if isinstance(value, str) and value else DEFAULT_RECOMMEND_BY


def _validated_agent_count(value: int, name: str, *, allow_zero: bool = False) -> int:
    try:
        return validate_agent_count(value, name, allow_zero=allow_zero)
    except ValueError as exc:
        raise PluginRunError(str(exc)) from exc


def _validate_run_agent_total(candidate_agents: int, synthesis_agents: int) -> None:
    total = candidate_agents + synthesis_agents
    if total > MAX_AGENT_COUNT:
        raise PluginRunError(
            f"candidate and synthesis Agents total {total}, which exceeds the "
            f"engineering guard of {MAX_AGENT_COUNT}"
        )


def _set_agent_status(run: ManagedRun, idx: int, status: object) -> None:
    incoming = str(status or "unknown").strip().lower() or "unknown"
    current = str(run.agent_statuses.get(idx) or "").strip().lower()
    if current in TERMINAL_AGENT_STATUSES and incoming not in TERMINAL_AGENT_STATUSES:
        return
    run.agent_statuses[idx] = incoming


def _seal_agent_statuses(run: ManagedRun, *, cancelled: bool) -> None:
    fallback = "cancelled" if cancelled else "failed"
    for idx in set(run.agent_statuses) | set(run.results):
        result_status = str((run.results.get(idx) or {}).get("status") or "")
        current = str(run.agent_statuses.get(idx) or "")
        resolved = result_status or current
        if resolved.strip().lower() not in TERMINAL_AGENT_STATUSES:
            resolved = fallback
        resolved = resolved.strip().lower()
        run.agent_statuses[idx] = resolved
        result_status = str((run.results.get(idx) or {}).get("status") or "")
        if idx in run.results and result_status.strip().lower() not in TERMINAL_AGENT_STATUSES:
            run.results[idx] = dict(run.results[idx], status=resolved)


def _run_cursor(created_at: str, run_id: str) -> str:
    raw = json.dumps(
        {"created_at": created_at, "run_id": run_id},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _parse_run_cursor(value: str) -> tuple[str, str]:
    try:
        padded = value + "=" * (-len(value) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        created_at = str(payload["created_at"]).strip()
        run_id = str(payload["run_id"]).strip()
        if not created_at or not run_id or len(run_id) > 256:
            raise ValueError
        return created_at, run_id
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, binascii.Error) as exc:
        raise PluginRunError("Run list cursor is invalid") from exc


def _resume_rollout_line_count(session_id: Optional[str]) -> Optional[int]:
    if not session_id:
        return 0
    path = find_rollout_path_for_session(get_codex_home(), session_id, include_compressed=True)
    if path is None or not path.is_file():
        return None
    try:
        with open_rollout(path) as stream:
            return sum(1 for _line in stream)
    except OSError:
        return None


def _storage_filesystem_id(path: Path) -> int:
    """Return the filesystem device that would contain ``path``."""
    candidate = path.expanduser().resolve()
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    if candidate.is_file():
        candidate = candidate.parent
    return int(candidate.stat().st_dev)


def _storage_free_space_summary(paths: set[Path]) -> tuple[int, int]:
    """Return conservative free space and distinct volume count for run bases."""
    free_by_filesystem: dict[int, int] = {}
    for path in sorted(paths, key=str):
        try:
            filesystem_id = _storage_filesystem_id(path)
            free_bytes = available_storage_bytes(path)
        except OSError:
            continue
        previous = free_by_filesystem.get(filesystem_id)
        free_by_filesystem[filesystem_id] = (
            free_bytes if previous is None else min(previous, free_bytes)
        )
    return min(free_by_filesystem.values(), default=0), len(free_by_filesystem)


def default_plugin_state_dir() -> Path:
    configured = os.environ.get("PCR_PLUGIN_DATA", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return (
        Path(user_state_dir("parallel-codex-runner", "parallel-codex-runner"))
        / "plugin"
    ).resolve()


@dataclass
class _RunContext:
    cancel_event: threading.Event
    agent_cancel_events: Dict[int, threading.Event]
    thread: Optional[threading.Thread] = None


@dataclass(frozen=True)
class _StorageMeasurement:
    updated_at: str
    root_signature: tuple[tuple[int, int, int, int], ...]
    actual_bytes: int
    workspace_bytes: int
    codex_home_bytes: int


class PluginRunManager(
    PluginStorageMixin,
    PluginQueriesMixin,
    PluginQuestionsMixin,
    PluginRecoveryMixin,
    PluginResultsMixin,
):
    """Thread-safe headless controller for PCR runs and remote clients."""

    def __init__(
        self,
        state_dir: Optional[Path] = None,
        *,
        detached_workers: bool | None = None,
        enforce_storage_quota: bool = True,
        retain_history: bool = False,
        run_maintenance: bool = True,
        reconcile_run_id: str | None = None,
        state_db: PCRStateDB | None = None,
    ) -> None:
        self.state_dir = (state_dir or default_plugin_state_dir()).expanduser().resolve()
        self.events_dir = self.state_dir / "events"
        self.state_path = self.state_dir / "runs.json"
        self.locks_dir = self.state_dir / "locks"
        self.control_dir = self.state_dir / "control"
        self._state_store = JsonStateStore(self.state_dir, state_db=state_db)
        self._events = EventLog(self.events_dir)
        self._progress_cache: LruCache[str, RunProgressProjection] = LruCache(256)
        self._progress_reading: set[str] = set()
        self._artifacts = ArtifactStore()
        self._answer_pages = FinalMessagePages()
        self._operation_pages = OperationOutputPages()
        self._live_diffs = LiveDiffSnapshots()
        self._model_catalog: CodexModelCacheManager | None = None
        self._detached_workers = (
            state_dir is None
            if detached_workers is None
            else bool(detached_workers)
        )
        self._lock = threading.RLock()
        self._runs: Dict[str, ManagedRun] = {}
        self._contexts: Dict[str, _RunContext] = {}
        self._event_read_locks: dict[str, threading.Lock] = {}
        self._event_dirty_runs: set[str] = set()
        self._worker_processes: Dict[str, Any] = {}
        self._resume_cache: LruCache[tuple[Path, Path, str, int | None], HistorySource] = LruCache(RESUME_CACHE_SIZE)
        self._resume_session_cache: LruCache[tuple[Any, ...], tuple[Any, float, list[Any]]] = (
            LruCache(RESUME_CACHE_SIZE)
        )
        self._resume_condition = threading.Condition(threading.RLock())
        self._resume_inflight: set[tuple[Any, ...]] = set()
        self._storage_condition = threading.Condition(threading.RLock())
        self._storage_measurements: dict[str, _StorageMeasurement] = {}
        self._storage_inflight: set[
            tuple[str, str, tuple[tuple[int, int, int, int], ...]]
        ] = set()
        self._unmanaged_storage_measurements: dict[
            str, tuple[tuple[int, int, int, int], float, int]
        ] = {}
        self._startup_warnings: list[str] = []
        self._run_operations: Dict[str, str] = {}
        self._async_answer_dispatching: set[str] = set()
        self._async_answer_retry_after: dict[str, float] = {}
        self._state_file_stamp: tuple[int, int, int, int] | None = None
        self._closed = False
        self._reviews: dict[str, threading.Thread] = {}
        self._review_owner = False
        self._review_slots = threading.BoundedSemaphore(2)
        self._cleanup_stop = threading.Event()
        self._cleanup_thread: threading.Thread | None = None
        self.run_ttl_seconds = configured_positive_int(
            "PCR_PLUGIN_RUN_TTL_SECONDS", DEFAULT_RUN_TTL_SECONDS
        )
        self.artifact_retention_seconds = configured_positive_int(
            "PCR_PLUGIN_RETENTION_SECONDS", DEFAULT_ARTIFACT_RETENTION_SECONDS
        )
        self.storage_quota_bytes = configured_positive_int(
            "PCR_PLUGIN_STORAGE_QUOTA_BYTES", DEFAULT_STORAGE_QUOTA_BYTES
        )
        self.event_log_retention_seconds = configured_non_negative_int(
            "PCR_PLUGIN_EVENT_LOG_RETENTION_SECONDS",
            DEFAULT_EVENT_LOG_RETENTION_SECONDS,
        )
        self.event_log_max_bytes = configured_non_negative_int(
            "PCR_PLUGIN_EVENT_LOG_MAX_BYTES",
            DEFAULT_EVENT_LOG_MAX_BYTES,
        )
        self._last_event_log_prune_at: float = 0.0
        self._event_prune_lock = threading.Lock()
        self.enforce_storage_quota = bool(enforce_storage_quota)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        # This store is shared with detached workers. Persist the policy outside
        # runs.json so every process, including a newly started worker, sees it.
        self._retain_history_path = self.state_dir / "retain-history"
        if retain_history:
            self._retain_history_path.touch(mode=0o600, exist_ok=True)
        self.events_dir.mkdir(parents=True, exist_ok=True)
        self.locks_dir.mkdir(parents=True, exist_ok=True)
        self.control_dir.mkdir(parents=True, exist_ok=True)
        self._harden_path(self.state_dir, 0o700)
        self._harden_path(self.events_dir, 0o700)
        self._load_state(reconcile_run_id=reconcile_run_id)
        self._review_owner = reconcile_run_id is None
        if run_maintenance:
            self._run_maintenance_locked()

    @staticmethod
    def _harden_path(path: Path, mode: int) -> None:
        try:
            path.chmod(mode)
        except OSError:
            pass

    def _preserve_invalid_state(self, reason: str) -> None:
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = self.state_path.with_name(
            f"runs.corrupt-{stamp}-{uuid.uuid4().hex[:6]}.json"
        )
        try:
            os.replace(self.state_path, backup)
            self._startup_warnings.append(f"{reason}; preserved at {backup}")
        except OSError as exc:
            self._startup_warnings.append(
                f"{reason}; the invalid state could not be preserved: {exc}"
            )

    def _load_state(self, *, reconcile_run_id: str | None = None) -> None:
        try:
            payload, stamp = self._state_store.load_snapshot()
        except FileNotFoundError:
            return
        except OSError as exc:
            self._startup_warnings.append(
                f"Could not read plugin state {self.state_path}: {exc}"
            )
            return
        except ValueError:
            self._preserve_invalid_state("Plugin state is not valid JSON")
            return
        if payload is None:
            return
        if not isinstance(payload, dict):
            self._preserve_invalid_state(
                "Plugin state root is not a JSON object"
            )
            return
        version = _safe_int(payload.get("version"), STATE_VERSION)
        if version > MAX_READABLE_STATE_VERSION:
            raise PluginRunError(
                f"Plugin state version {version} is newer than supported version "
                f"{MAX_READABLE_STATE_VERSION}"
            )
        values = payload.get("runs", [])
        if not isinstance(values, list):
            self._preserve_invalid_state(
                "Plugin state does not contain a run list"
            )
            return
        self._state_file_stamp = stamp
        # Version 4 only introduced additive fields. Rewrite it as the stable
        # version-3 envelope so already-running version-3 workers do not reject
        # the shared state after pcrd itself has been upgraded.
        changed = version != STATE_VERSION
        for value in values:
            if not isinstance(value, dict):
                continue
            run = ManagedRun.from_dict(value)
            if not RUN_ID_PATTERN.fullmatch(run.run_id):
                continue
            self._runs[run.run_id] = run
            if reconcile_run_id is not None and run.run_id != reconcile_run_id:
                continue
            if run.status in ACTIVE_RUN_STATES | {"finalizing"} or run.worker_pid:
                if self._refresh_events_locked(run, save=False):
                    changed = True
            if self._detect_worker_failure_locked(run):
                changed = True
            previous_status = run.status
            self._recover_finalization_locked(run)
            if run.status == "finalizing" and run.finalized_agent is not None:
                run.status = "cleanup_failed"
                run.error = (
                    "Legacy state records sync-back as complete; retry cleanup "
                    "without syncing again."
                )
                run.updated_at = _utc_now()
            if run.status != previous_status:
                changed = True
        if changed:
            self._save_state_locked()

    def _save_state_locked(
        self,
        *,
        deleted_run_ids: set[str] | None = None,
        changed_run_ids: set[str] | None = None,
    ) -> None:
        deleted = deleted_run_ids or set()
        started = time.monotonic()
        with self._state_store.locked():
            acquired = time.monotonic()
            current_stamp = self._state_store.current_stamp()
            disk_values: Sequence[Any] | None = None
            peer_deleted: set[str] = set()
            # Recheck after acquiring the writer lock: a peer may publish while
            # we wait. Our exact loaded/published generation needs no re-parse.
            if current_stamp is None or current_stamp != self._state_file_stamp:
                try:
                    if self._state_store.uses_sqlite and self._state_file_stamp is not None:
                        # Inside the SQLite write lock: deserialize only rows a
                        # peer changed/deleted since our generation, not all runs.
                        disk_values, peer_deleted, _delta_stamp, _is_full = (
                            self._state_store.load_delta(self._state_file_stamp)
                        )
                    else:
                        payload = self._state_store.load_payload()
                        if isinstance(payload, dict) and isinstance(payload.get("runs"), list):
                            disk_values = payload["runs"]
                except (OSError, ValueError):
                    pass
            # Honor a peer's deletion (unless we are deleting or operating on
            # it ourselves) so a full rewrite cannot resurrect that run.
            self._drop_peer_deleted_runs_locked(peer_deleted, keep=deleted)
            for value in disk_values or ():
                if not isinstance(value, dict):
                    continue
                disk_run = ManagedRun.from_dict(value)
                if disk_run.run_id in deleted:
                    continue
                local = self._runs.get(disk_run.run_id)
                if local is None or disk_run.updated_at > local.updated_at:
                    self._runs[disk_run.run_id] = disk_run
            for run_id in deleted:
                self._runs.pop(run_id, None)
            if self.retains_history:
                # Empty expiry is also understood by older workers. Do not
                # rewrite activity timestamps when migrating existing history.
                for run in self._runs.values():
                    run.expires_at = ""
            if self._state_store.uses_sqlite:
                published_stamp = self._state_store.write_runs(
                    self._runs,
                    deleted_run_ids=deleted,
                    changed_run_ids=changed_run_ids,
                )
            else:
                published_stamp = self._state_store.write_runs(self._runs)
            # Capture our own publication before releasing the writer lock.
            # A peer's later replacement must trigger a new read, not be stamped
            # as if it were the in-memory state that we just wrote.
            self._state_file_stamp = (
                published_stamp
                if published_stamp is not None
                else self._state_store.current_stamp()
            )
            self._event_dirty_runs.clear()
        finished = time.monotonic()
        if finished - started >= 1:
            logging.getLogger(__name__).warning(
                "Slow state publication: writer_wait=%.3fs merge_encode_sync=%.3fs runs=%d",
                acquired - started, finished - acquired, len(self._runs),
            )
        if not self._state_store.uses_sqlite:
            self._harden_path(self.state_path, 0o600)

    def _create_context(
        self,
        run_id: str,
        agent_indices: Sequence[int],
    ) -> _RunContext:
        context = self._contexts.get(run_id)
        if context is not None:
            context.cancel_event = threading.Event()
            context.agent_cancel_events = {
                idx: threading.Event() for idx in agent_indices
            }
            return context
        context = _RunContext(
            cancel_event=threading.Event(),
            agent_cancel_events={idx: threading.Event() for idx in agent_indices},
        )
        self._contexts[run_id] = context
        return context

    def _drop_context_locked(
        self,
        run_id: str,
        *,
        remove_event_file: bool = False,
    ) -> None:
        context = self._contexts.pop(run_id, None)
        if context is None:
            return
        if remove_event_file:
            self._events.delete(run_id)

    def _append_event_locked(
        self,
        run: ManagedRun,
        payload: Dict[str, Any],
    ) -> None:
        self._events.append(run.run_id, payload)
        self._refresh_events_locked(run, save=False)

    def _sync_state_from_disk_locked(self, *, force: bool = False) -> None:
        current_stamp = self._state_store.current_stamp()
        if not force and current_stamp is not None and current_stamp == self._state_file_stamp:
            return
        if not force and self._state_store.uses_sqlite and self._state_file_stamp is not None:
            # Incremental path: deserialize only rows a peer changed or deleted
            # since our generation, never every retained run under self._lock.
            try:
                changed, deleted, stamp, is_full = self._state_store.load_delta(
                    self._state_file_stamp
                )
            except (OSError, ValueError):
                return
            if is_full:
                self._reconcile_disk_runs_locked(changed, stamp)
            else:
                self._apply_disk_run_delta_locked(changed, deleted, stamp)
            return
        try:
            payload, stamp = self._state_store.load_snapshot()
        except (OSError, ValueError):
            return
        if not isinstance(payload, dict) or not isinstance(payload.get("runs"), list):
            return
        self._reconcile_disk_runs_locked(payload["runs"], stamp)

    def _reconcile_disk_runs_locked(
        self,
        values: Sequence[Any],
        stamp: tuple[int, int, int, int] | None,
    ) -> None:
        """Full reconciliation against a complete snapshot of stored runs."""
        self._state_file_stamp = stamp
        disk_run_ids: set[str] = set()
        for value in values:
            if not isinstance(value, dict):
                continue
            disk_run = ManagedRun.from_dict(value)
            if not RUN_ID_PATTERN.fullmatch(disk_run.run_id):
                continue
            disk_run_ids.add(disk_run.run_id)
            local = self._runs.get(disk_run.run_id)
            if local is None or disk_run.updated_at > local.updated_at:
                self._runs[disk_run.run_id] = disk_run
        for run_id, run in list(self._runs.items()):
            if run_id in disk_run_ids or run_id in self._run_operations:
                continue
            if not self._worker_active_locked(run):
                self._runs.pop(run_id, None)

    def _apply_disk_run_delta_locked(
        self,
        changed: Sequence[Any],
        deleted: set[str],
        stamp: tuple[int, int, int, int] | None,
    ) -> None:
        """Apply only the runs a peer changed or deleted since our stamp."""
        self._state_file_stamp = stamp
        for value in changed:
            if not isinstance(value, dict):
                continue
            disk_run = ManagedRun.from_dict(value)
            if not RUN_ID_PATTERN.fullmatch(disk_run.run_id):
                continue
            local = self._runs.get(disk_run.run_id)
            if local is None or disk_run.updated_at > local.updated_at:
                self._runs[disk_run.run_id] = disk_run
        self._drop_peer_deleted_runs_locked(deleted)

    def _drop_peer_deleted_runs_locked(
        self,
        deleted: set[str],
        *,
        keep: set[str] | None = None,
    ) -> None:
        for run_id in deleted:
            if run_id in self._run_operations or (keep is not None and run_id in keep):
                continue
            run = self._runs.get(run_id)
            if run is not None and not self._worker_active_locked(run):
                self._runs.pop(run_id, None)

    def _require_run_locked(self, run_id: str, *, refresh_events: bool = True) -> ManagedRun:
        self._sync_state_from_disk_locked()
        run = self._runs.get(run_id)
        if run is None:
            raise PluginRunError(f"Unknown PCR run: {run_id}")
        # Event replay is already durable in the log. A reader must not rewrite
        # the entire shared checkpoint just to observe the owner's progress.
        changed = run_id in self._event_dirty_runs and (
            refresh_events or run.status not in ACTIVE_RUN_STATES
        )
        if refresh_events:
            changed = self._refresh_events_locked(run, save=False) or changed
        else:
            changed = self._revalidate_unchanged_synthesis_locked(run) or changed
        if self._uses_persistent_worker(run):
            changed = self._detect_worker_failure_locked(run) or changed
        if changed:
            self._save_state_locked()
        self._schedule_review_locked(run)
        return run

    def _reconcile_read_events(self, run_id: str, *, max_pages: int | None = None) -> bool:
        """Read a fixed tail outside the manager lock; commit contiguous pages only."""
        with self._lock:
            read_lock = self._event_read_locks.setdefault(run_id, threading.Lock())
        # A duplicate observer may wait for this run, never for another workspace.
        with read_lock:
            end_cursor = None
            pages = 0
            while True:
                with self._lock:
                    self._sync_state_from_disk_locked()
                    run = self._runs.get(run_id)
                    if run is None:
                        return False
                    cursor = run.event_count
                    if end_cursor is not None and cursor >= end_cursor:
                        return True
                page = self._events.read(run_id, cursor=cursor, limit=1000,
                                         end_cursor=end_cursor)
                if end_cursor is None:
                    end_cursor = page["total"]
                with self._lock:
                    self._sync_state_from_disk_locked()
                    current = self._runs.get(run_id)
                    # A command or peer worker already incorporated this page.
                    # Never publish an old owner/result snapshot over its state.
                    if current is not run or current.event_count != cursor:
                        continue
                    for payload in page["events"]:
                        self._apply_progress_locked(current, payload)
                        if str(payload.get("type") or "") not in REPLAY_ONLY_PROGRESS_EVENTS:
                            self._event_dirty_runs.add(run_id)
                    current.event_count = page["next_cursor"]
                    complete = current.event_count >= end_cursor
                pages += 1
                if complete:
                    return True
                if page["next_cursor"] <= cursor or (max_pages is not None and pages >= max_pages):
                    return False

    def _refresh_read_progress(self, run_id: str) -> None:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None or run_id in self._progress_reading:
                return
            needed = any(status not in TERMINAL_AGENT_STATUSES
                         or (run.results.get(idx) or {}).get("seconds") is None
                         for idx, status in run.agent_statuses.items())
            projection = self._progress_cache.get(run_id)
            if projection is None:
                if not needed:
                    return
                projection = RunProgressProjection()
                self._progress_cache.put(run_id, projection)
            cursor, count = projection.cursor, run.event_count
            if cursor >= count:
                return
            updated = deepcopy(projection)
            self._progress_reading.add(run_id)
        try:
            # Activity/timing is shared by all Agents. Concurrent readers must
            # not replay the same cold page or wait on it to show conversation.
            updated.refresh(self._events, run_id, count, max_pages=1)
            with self._lock:
                if (run_id in self._runs and self._progress_cache.get(run_id) is projection
                    and projection.cursor == cursor):
                    self._progress_cache.put(run_id, updated)
        finally:
            with self._lock:
                self._progress_reading.discard(run_id)

    def _active_context_thread_locked(
        self,
    ) -> Optional[tuple[str, threading.Thread]]:
        for run_id, context in self._contexts.items():
            thread = context.thread
            if thread is not None and thread.is_alive():
                return run_id, thread
        return None

    @staticmethod
    def _uses_persistent_worker(run: ManagedRun) -> bool:
        return run.worker_protocol == WORKER_PROTOCOL_VERSION

    def _worker_alive_locked(self, run: ManagedRun) -> bool:
        context = self._contexts.get(run.run_id)
        if context is not None and context.thread is not None:
            return context.thread.is_alive()
        process = self._worker_processes.get(run.run_id)
        if process is not None:
            if process.poll() is not None:
                self._worker_processes.pop(run.run_id, None)
                return False
            return True
        return pid_is_alive(run.worker_pid)

    def _worker_active_locked(self, run: ManagedRun) -> bool:
        context = self._contexts.get(run.run_id)
        if context is not None and context.thread is not None:
            return context.thread.is_alive()
        if self._uses_persistent_worker(run):
            return self._worker_alive_locked(run) and bool(
                run.worker_operation
                or run.worker_state in {"starting", "busy"}
            )
        return self._worker_alive_locked(run)

    def _worker_executing_agents_locked(self, run: ManagedRun) -> bool:
        if not self._worker_active_locked(run):
            return False
        return not self._uses_persistent_worker(run) or run.worker_operation in {
            "initial", "more", "retry"
        }

    def _result_operation_pending_locked(self, run: ManagedRun) -> bool:
        return run.status == "finalizing" or (
            run.worker_operation in {"finalize", "recover_finalization", "discard"}
            and self._worker_active_locked(run)
        )

    def _worker_available_locked(self, run: ManagedRun) -> bool:
        return (
            self._uses_persistent_worker(run)
            and run.worker_state not in {"crashed", "stopped"}
            and self._worker_alive_locked(run)
        )

    def _idle_expiry_recovery_available_locked(self, run: ManagedRun) -> bool:
        """Whether an old worker was retired only while waiting for a decision."""
        if (
            not self._uses_persistent_worker(run)
            or run.status != "completed"
            or run.worker_state != "stopped"
            or self._worker_alive_locked(run)
        ):
            return False
        status = read_json(self.state_dir / "workers" / f"{run.run_id}.json")
        return (
            str(status.get("stop_reason") or "") == "expired"
            and not bool(status.get("active"))
            and not bool(status.get("expired"))
            and int(status.get("exit_code") or 0) == 0
        )

    def _completed_result_recovery_available_locked(self, run: ManagedRun) -> bool:
        """Finalize saved results without recreating the old execution worker."""
        if (
            not self._uses_persistent_worker(run)
            or run.status != "completed"
            or run.finalized_agent is not None
            or self._worker_alive_locked(run)
            or run.worker_operation
            or run.worker_operation_id
            or not run.results
            or any(status not in TERMINAL_AGENT_STATUSES for status in run.agent_statuses.values())
            or any(result.get("status") not in TERMINAL_AGENT_STATUSES for result in run.results.values())
            or not any(result.get("status") == "success" for result in run.results.values())
        ):
            return False
        # A terminal event alone is insufficient: the worker must have durably
        # finished the operation, with no queued mutation or unresolved sync.
        status = read_json(self.state_dir / "workers" / f"{run.run_id}.json")
        checkpoint_complete = (
            status.get("protocol") == WORKER_PROTOCOL_VERSION
            and status.get("run_id") == run.run_id
            and status.get("active") is False
            and not status.get("operation")
            and not status.get("operation_id")
            and bool(status.get("finished_at"))
            # A delivered async answer is an execution operation like retry:
            # its owner durably recorded the Agent's new result before idling.
            and status.get("last_operation") in {"initial", "more", "retry", "async_answer"}
            and status.get("exit_code") == 0
            and not status.get("expired")
            and not status.get("error")
        )
        if not checkpoint_complete and not self._idle_expiry_recovery_available_locked(run):
            return False
        try:
            if any((self.state_dir / "workers" / "requests").glob(f"{run.run_id}-*.json")):
                return False
            candidates = read_json(worker_candidate_requests_path(self.state_dir, run.run_id))
            if candidates.get("requests"):
                return False
            journal_path = self._finalization_journal_path(run)
            if journal_path.exists() and read_json(journal_path).get("phase") != "sync_not_applied":
                return False
            # Saving would close the run and silently drop an answer the user
            # already sent but no owner delivered.
            if self._has_undelivered_async_answer_locked(run):
                return False
        except (OSError, ValueError, sqlite3.Error, QuestionError, PluginRunError):
            return False
        return True

    @staticmethod
    def _has_undelivered_async_answer_locked(run: ManagedRun) -> bool:
        meta = Path(run.run_root or "/nonexistent") / "meta"
        for idx in run.agent_statuses:
            store = QuestionStore(meta / f"agent_{idx:03d}", async_only=True)
            if store.path.exists() and store.queued_async():
                return True
        return False

    def _detect_worker_failure_locked(self, run: ManagedRun) -> bool:
        if (run.worker_state == "stopped" and run.worker_pid is None
            and not run.worker_operation and run.status in FINAL_RUN_STATES):
            # An already reconciled, finalized owner cannot emit another tail.
            # Do not reopen every historical log on each live status request.
            return False
        if not self._uses_persistent_worker(run):
            if run.status not in ACTIVE_RUN_STATES or self._worker_alive_locked(run):
                return False
            run.status = "interrupted"
            run.error = (
                "The PCR worker ended before this legacy run completed. Inspect "
                "retained artifacts or discard the run."
            )
            for idx, status in list(run.agent_statuses.items()):
                if status in {"copying", "queued", "starting", "resuming", "submitting", "waiting_for_output", "waiting_for_models", "running", "stopping"}:
                    run.agent_statuses[idx] = "interrupted"
            run.updated_at = _utc_now()
            return True
        if self._worker_alive_locked(run):
            return False
        # Completion can be committed after our first event read but before the
        # process exits. After observing exit, its event log is stable: consume
        # that terminal tail before classifying or scrubbing an unfinished run.
        changed = self._refresh_events_locked(run, save=False)
        if run.status in FINAL_RUN_STATES or self._completed_result_recovery_available_locked(run):
            worker_changed = bool(
                run.worker_state != "stopped"
                or run.worker_pid is not None
                or run.worker_operation
                or run.worker_operation_id
                or run.worker_error
            )
            if worker_changed:
                if run.worker_error and run.error == run.worker_error:
                    run.error = ""
                run.worker_pid = None
                run.worker_state = "stopped"
                run.worker_operation = ""
                run.worker_operation_id = ""
                run.worker_error = ""
                run.updated_at = _utc_now()
            return worker_changed or changed
        if run.worker_state in {"crashed", "stopped"}:
            return changed
        message = (
            "This run's persistent PCR worker ended unexpectedly. Its code version "
            "was pinned when the run started, so PCR will not replace it with a "
            "worker loaded from different source. The run cannot continue."
        )
        run.worker_pid = None
        run.worker_state = "crashed"
        run.worker_operation = ""
        run.worker_operation_id = ""
        run.worker_error = message
        if run.status in ACTIVE_RUN_STATES | {"finalizing"}:
            run.status = "interrupted"
            run.error = message
            for idx, status in list(run.agent_statuses.items()):
                if status in {"copying", "queued", "starting", "resuming", "submitting", "waiting_for_output", "waiting_for_models", "running", "stopping"}:
                    run.agent_statuses[idx] = "interrupted"
            if run.run_root:
                try:
                    root = self._validated_run_root(run)
                    scrub_agent_codex_homes(root / "meta")
                except Exception as exc:
                    run.error += (
                        " Temporary Codex support files could not be scrubbed "
                        f"automatically: {exc}"
                    )
        run.updated_at = _utc_now()
        return True

    def _require_persistent_worker_locked(self, run: ManagedRun) -> None:
        if self._worker_available_locked(run):
            return
        self._detect_worker_failure_locked(run)
        detail = run.worker_error or (
            "This run does not have the persistent worker that loaded its original "
            "PCR code."
        )
        raise PluginRunError(f"{detail} Inspect or discard the retained run instead.")

    def _claim_run_operation_locked(self, run_id: str, operation: str) -> None:
        active = self._run_operations.get(run_id)
        if active is not None:
            raise PluginRunError(
                f"PCR run {run_id} is already performing {active}"
            )
        self._run_operations[run_id] = operation

    def _release_run_operation_locked(self, run_id: str, operation: str) -> None:
        if self._run_operations.get(run_id) == operation:
            self._run_operations.pop(run_id, None)
        self._finish_shutdown_locked()

    def _require_no_run_operation_locked(self, run_id: str) -> None:
        operation = self._run_operations.get(run_id)
        if operation is not None:
            raise PluginRunError(
                f"PCR run {run_id} is already performing {operation}"
            )

    def _require_no_active_operation_locked(self) -> None:
        if not self._run_operations:
            return
        run_id, operation = next(iter(self._run_operations.items()))
        raise PluginRunError(
            f"PCR run {run_id} is still performing {operation}"
        )

    @contextmanager
    def _run_operation_guard(
        self,
        run_id: str,
        operation: str,
    ) -> Any:
        try:
            with RunOperationLock(self.locks_dir, run_id, operation):
                with self._lock:
                    self._require_run_locked(run_id)
                    self._claim_run_operation_locked(run_id, operation)
                try:
                    yield
                finally:
                    with self._lock:
                        self._release_run_operation_locked(run_id, operation)
        except RuntimeError as exc:
            raise PluginRunError(str(exc)) from exc

    def _finish_background_thread_locked(self, run_id: str) -> None:
        context = self._contexts.get(run_id)
        if context is not None:
            context.thread = None
        run = self._runs.get(run_id)
        if run is not None and not self._uses_persistent_worker(run):
            run.worker_operation = ""
            run.worker_operation_id = ""
        if run:
            self._schedule_review_locked(run)
        self._finish_shutdown_locked()

    def _finish_shutdown_locked(self) -> None:
        if not self._closed or self._run_operations:
            return
        self._sync_state_from_disk_locked()
        self._save_state_locked()

    def _recommendation_candidates_locked(self, run: ManagedRun) -> list[AgentResult]:
        candidates: list[AgentResult] = []
        rejected = set(run.rejected_agents) | set(run.stale_synthesis_agents)
        for idx, value in run.results.items():
            if idx in rejected or value.get("status") != "success" or value.get("idx") != idx:
                continue
            try:
                candidates.append(AgentResult(**value))
            except (TypeError, ValueError):
                continue
        return candidates

    def _recompute_recommendation_locked(self, run: ManagedRun, revision: int = 0) -> None:
        mode = _run_recommend_by(run)
        run.recommendation = None
        run.recommended_agent = None
        if mode != MODEL_REVIEW:
            best = select_best_result(self._recommendation_candidates_locked(run), mode, warn_missing_tokens=False)
            run.recommended_agent = best.idx if best is not None else None
            return

        # A batch can reuse the same Agent numbers. Invalidate the old publication
        # at the start of work, then compare only the final, eligible set.
        if run.status != "completed" or run.finalized_agent is not None:
            return
        # All readers of the event log must identify the same comparison,
        # even after a restart or missed intermediate worker checkpoint.
        run.review_version = revision or run.review_version + 1
        review = initial_review(self._recommendation_candidates_locked(run))
        if review and review.status == "reviewing" and (not run.run_root or run.workspaces_deleted):
            review = RecommendationRecord(status="failed", count=review.count, error="evidence")
        if review:
            run.recommendation = review.to_mapping()
            run.recommended_agent = review.agent

    def _schedule_review_locked(self, run: ManagedRun) -> None:
        if (self._closed or not self._review_owner or run.status != "completed"
                or run.finalized_agent or run.workspaces_deleted or not run.run_root
                or (run.recommendation or {}).get("status") != "reviewing"
                or run.run_id in self._reviews or run.finalizing_agent or self._worker_active_locked(run)):
            return
        worker = threading.Thread(target=self._review_run, args=(run.run_id, run.review_version),
                                  name="pcr-result-review", daemon=True)
        self._reviews[run.run_id] = worker
        worker.start()

    def _summary_lock(self, run_id: str) -> RunOperationLock:
        # Serialize only the derived file writes with finalization. Do not take
        # the run operation lock, or hold a file lock during a model call.
        return RunOperationLock(self.locks_dir / "summaries", run_id, "result metadata", wait=True)

    def _review_run(self, run_id: str, version: int) -> None:
        def current() -> bool:
            run = self._runs.get(run_id)
            return bool(not self._closed and run and run.status == "completed"
                        and not run.finalized_agent and not run.finalizing_agent
                        and not run.workspaces_deleted and run.review_version == version
                        and (run.recommendation or {}).get("status") == "reviewing")

        # This lease is separate from the run operation lock. The user can
        # always reject, adopt, continue or discard while Codex is comparing.
        try:
            with self._review_slots, RunOperationLock(self.locks_dir / "reviews", run_id, "result review"):
                with self._lock:
                    if not current():
                        return
                    run = self._require_run_locked(run_id)
                    if not current():
                        return
                    candidates = self._recommendation_candidates_locked(run)
                    prompt, workspace, config = run.prompt, Path(run.workspace), dict(run.config)
                    previous = []
                    parent = run.continued_from_run_id
                    seen = {run_id}
                    while parent and parent not in seen and len(previous) < 12:
                        seen.add(parent)
                        earlier = self._runs.get(parent)
                        if not earlier or earlier.workspace != run.workspace:
                            break
                        previous.append(earlier.prompt)
                        parent = earlier.continued_from_run_id
                # No manager, event, SQLite or workspace lock during I/O or inference.
                root = None
                try:
                    root = self._validated_run_root(run)
                    with self._summary_lock(run_id):
                        save_review(root, initial_review(candidates), current)
                    session = config.get("resume_session_id")
                    boundary = config.get("resume_rollout_line_count")
                    review = review_results(
                        prompt, workspace, root, candidates,
                        model=config.get("model"), codex_bin=config.get("codex_bin") or "codex",
                        cancelled=lambda: not current(), previous_requests=list(reversed(previous)),
                        session_id=session if boundary is not None else None, history_lines=boundary,
                        imported_context=(self.control_dir / run_id / "imported-chatgpt.json"
                                          if config.get("imported_chatgpt_title") is not None else None),
                        history_partial=bool(config.get("imported_history_truncated") or
                                             (session and boundary is None) or (not session and parent)),
                    )
                except (PluginRunError, OSError):
                    review = RecommendationRecord(status="failed", count=len(candidates), error="evidence")
                with self._lock:
                    if not current() or review is None:
                        return
                    run = self._require_run_locked(run_id)
                    if not current():
                        return
                    self._append_event_locked(run, {"type": "recommendation_finished",
                        "version": version, "recommendation": review.to_mapping()})
                    self._save_state_locked(changed_run_ids={run_id})
                if root:
                    # Validate the authoritative checkpoint before exporting a verdict.
                    def published() -> bool:
                        latest = self._runs.get(run_id)
                        return bool(latest and latest.status == "completed" and latest.review_version == version
                                    and latest.recommendation == review.to_mapping())

                    with self._summary_lock(run_id):
                        save_review(root, review, published)
        except RunOperationBusyError:
            # A peer daemon owns this version and will publish the event.
            pass
        except (OSError, PluginRunError):
            # A lease or artifact failure must not leave the clients polling forever.
            with self._lock:
                if current():
                    self._sync_state_from_disk_locked()
                    if current():
                        run = self._runs[run_id]
                        count = len(self._recommendation_candidates_locked(run))
                        failed = RecommendationRecord(status="failed", count=count, error="unavailable")
                        self._append_event_locked(run, {"type": "recommendation_finished",
                            "version": version, "recommendation": failed.to_mapping()})
                        self._save_state_locked(changed_run_ids={run_id})
        finally:
            with self._lock:
                self._reviews.pop(run_id, None)
                run = self._runs.get(run_id)
                if run and run.review_version != version:
                    self._schedule_review_locked(run)

    def review_run(self, run_id: str) -> Dict[str, Any]:
        """Explicitly compare the current results again, without running any Agent."""
        with self._run_operation_guard(run_id, "result review request"), self._lock:
            run = self._require_run_locked(run_id)
            if (run.status != "completed" or run.finalized_agent or run.workspaces_deleted
                    or self._worker_active_locked(run) or len(self._recommendation_candidates_locked(run)) < 2
                    or _run_recommend_by(run) != MODEL_REVIEW):
                raise PluginRunError("This run is unavailable for model review")
            if (run.recommendation or {}).get("status") != "reviewing":
                self._append_event_locked(run, {"type": "recommendation_requested"})
                self._save_state_locked(changed_run_ids={run_id})
            self._schedule_review_locked(run)
            return self._run_summary_locked(run)

    def _apply_progress_locked(
        self,
        run: ManagedRun,
        payload: Dict[str, Any],
    ) -> None:
        kind = str(payload.get("type") or "")
        idx = _safe_int(payload.get("idx"))
        revision = _safe_int(payload.get("event_id")) + 1 if "event_id" in payload else 0
        if kind == "run_prepared":
            rows = payload.get("rows")
            if isinstance(rows, list):
                values: Dict[str, str] = {}
                for row in rows:
                    if not isinstance(row, (list, tuple)) or len(row) != 2:
                        continue
                    key, value = row
                    if isinstance(key, str):
                        values[key] = str(value)
                run.run_root = values.get("RUNS_ROOT", run.run_root)
                if run.run_root:
                    self._write_run_marker_locked(run)
            run.status = "running"
        elif kind == "plugin_worker_started":
            worker_pid = _safe_int(payload.get("pid"))
            if worker_pid > 0:
                run.worker_pid = worker_pid
            protocol = _safe_int(payload.get("protocol"))
            if protocol > 0:
                run.worker_protocol = protocol
                run.worker_state = "busy" if run.worker_operation else "idle"
                run.worker_error = ""
            if run.status == "preparing":
                run.status = "running"
        elif kind == "plugin_operation_started":
            worker_pid = _safe_int(payload.get("pid"))
            if worker_pid > 0:
                run.worker_pid = worker_pid
            run.worker_state = "busy"
            run.worker_operation = str(payload.get("operation") or "")
            run.completion_reason = (
                "finalization" if run.worker_operation in {"finalize", "recover_finalization"}
                else "discard" if run.worker_operation == "discard" else ""
            )
            run.worker_operation_id = str(payload.get("operation_id") or "")
            run.worker_error = ""
        elif kind == "agent_status" and idx > 0:
            if payload.get("role") is not None:
                run.agent_roles[idx] = normalize_agent_role(payload.get("role"))
            _set_agent_status(
                run,
                idx,
                payload.get("status") or run.agent_statuses.get(idx, "queued"),
            )
        elif kind == "agent_process_started" and idx > 0:
            _set_agent_status(run, idx, "starting")
        elif kind == "agent_started" and idx > 0:
            if payload.get("role") is not None:
                run.agent_roles[idx] = normalize_agent_role(payload.get("role"))
            _set_agent_status(run, idx, "running")
        elif kind == "async_answer_started" and idx > 0:
            run.status = "running"
            run.completion_reason = ""
            run.results.pop(idx, None)
            run.agent_statuses[idx] = "queued"
            self._recompute_recommendation_locked(run, revision)
        elif kind == "agent_tokens" and idx > 0:
            value = payload.get("reasoning_tokens")
            if isinstance(value, int):
                run.agent_tokens[idx] = value
        elif kind == "agent_finished" and idx > 0:
            result = payload.get("result")
            if isinstance(result, dict):
                run.results[idx] = dict(result)
                run.agent_roles[idx] = normalize_agent_role(
                    result.get("role", payload.get("role"))
                )
                _set_agent_status(run, idx, result.get("status") or "success")
                token_value = result.get("reasoning_tokens")
                run.agent_tokens[idx] = (
                    int(token_value) if isinstance(token_value, int) else None
                )
                self._recompute_recommendation_locked(run, revision)
        elif kind == "synthesis_started":
            raw_indices = payload.get("indices")
            if isinstance(raw_indices, list):
                for value in raw_indices:
                    synthesis_idx = _safe_int(value)
                    if synthesis_idx > 0:
                        run.agent_roles[synthesis_idx] = AGENT_ROLE_SYNTHESIS
                        # A synthesis refresh reuses Agent ids, not the previous
                        # attempt's terminal result. Keep late-progress guards
                        # within an attempt, but reset at this explicit start.
                        run.agent_statuses[synthesis_idx] = "queued"
                        run.results.pop(synthesis_idx, None)
                        run.agent_tokens[synthesis_idx] = None
                self._recompute_recommendation_locked(run, revision)
        elif kind == "synthesis_finished":
            if not payload.get("error") and not payload.get("skipped"):
                raw_indices = payload.get("indices")
                refreshed = {
                    _safe_int(value)
                    for value in raw_indices
                } if isinstance(raw_indices, list) else set()
                run.stale_synthesis_agents = sorted(
                    set(run.stale_synthesis_agents)
                    - {value for value in refreshed if value > 0}
                )
                self._recompute_recommendation_locked(run, revision)
        elif kind == "synthesis_revalidated":
            run.stale_synthesis_agents = sorted(
                set(run.stale_synthesis_agents) - set(_positive_ints(payload.get("indices")))
            )
            self._recompute_recommendation_locked(run, revision)
        elif kind == "run_finished":
            cancelled = bool(payload.get("cancelled"))
            run.completion_reason = "cancelled" if cancelled else "execution"
            _seal_agent_statuses(run, cancelled=cancelled)
            run.status = "cancelled" if cancelled else "completed"
            root = payload.get("run_root")
            if isinstance(root, str) and root:
                if run.run_root and Path(root).resolve() != Path(run.run_root).resolve():
                    raise PluginRunError("PCR reported a different run root at completion")
                if not run.run_root:
                    run.run_root = root
                    self._write_run_marker_locked(run)
            self._recompute_recommendation_locked(run, revision)
        elif kind == "run_failed":
            run.completion_reason = "execution"
            run.status = "failed"
            run.error = str(payload.get("message") or "PCR run failed")
        elif kind == "batch_finished":
            cancelled = bool(payload.get("cancelled"))
            run.completion_reason = "cancelled" if cancelled else "execution"
            _seal_agent_statuses(run, cancelled=cancelled)
            run.status = "cancelled" if cancelled else "completed"
            self._recompute_recommendation_locked(run, revision)
        elif kind == "batch_failed":
            run.completion_reason = "execution"
            run.status = "failed"
            run.error = str(
                payload.get("message") or "Additional PCR candidates failed"
            )
        elif kind in {"agent_rejected", "agent_restored"} and idx > 0:
            rejected = set(run.rejected_agents)
            if kind == "agent_rejected":
                rejected.add(idx)
            else:
                rejected.discard(idx)
            if rejected != set(run.rejected_agents):
                run.rejected_agents = sorted(rejected)
                if idx not in run.stale_synthesis_agents and (run.results.get(idx) or {}).get("status") == "success":
                    self._recompute_recommendation_locked(run, revision)
        elif kind == "recommendation_requested":
            self._recompute_recommendation_locked(run, revision)
        elif kind == "recommendation_finished":
            if (run.status == "completed" and not run.finalized_agent
                    and run.review_version == payload.get("version")
                    and (run.recommendation or {}).get("status") == "reviewing"):
                record = RecommendationRecord.from_mapping(payload.get("recommendation"))
                eligible = {r.idx for r in self._recommendation_candidates_locked(run)}
                if (record.count == len(eligible)
                        and ((record.status == "ready" and record.agent in eligible and record.reason)
                             or (record.status == "undecided" and record.agent is None and record.reason)
                             or (record.status == "failed" and record.agent is None))):
                    run.recommendation = record.to_mapping()
                    run.recommended_agent = record.agent
        elif kind == "agent_selected_for_finalization" and idx > 0:
            run.completion_reason = "finalization"
            run.finalized_agent = idx
            run.synced_back = bool(payload.get("synced_back"))
            promotion = payload.get("session_promotion")
            run.session_promotion = (
                dict(promotion) if isinstance(promotion, dict) else None
            )
            run.status = "finalizing"
            run.error = ""
        elif kind == "agent_finalized" and idx > 0:
            run.completion_reason = "finalization"
            run.finalized_agent = idx
            run.finalizing_agent = None
            run.synced_back = bool(payload.get("synced_back"))
            run.workspaces_deleted = bool(payload.get("workspaces_deleted"))
            run.codex_homes_deleted = bool(payload.get("codex_homes_deleted"))
            run.cleanup_error = str(payload.get("cleanup_error") or "")
            promotion = payload.get("session_promotion")
            run.session_promotion = (
                dict(promotion) if isinstance(promotion, dict) else None
            )
            run.status = "finalized"
            run.error = ""
        elif kind == "workspace_cleanup_failed" and idx > 0:
            run.finalized_agent = idx
            # Older workers report this only after sync and session promotion.
            run.status = "finalized"
            run.cleanup_error = str(payload.get("message") or "Candidate cleanup failed")
            run.error = ""
        elif kind == "workspace_cleanup_updated":
            run.workspaces_deleted = bool(payload.get("workspaces_deleted"))
            run.codex_homes_deleted = bool(payload.get("codex_homes_deleted"))
            run.cleanup_error = str(payload.get("cleanup_error") or "")
        elif kind == "finalize_failed" and idx > 0:
            message = str(payload.get("message") or "Sync-back failed")
            if payload.get("stage") == "sync_preflight":
                # WorkspaceSyncPreflightError: the sync was refused before the
                # workspace changed, so the save stays retryable, exactly as a
                # failed finalize operation is (see plugin_operation_failed).
                if run.status == "finalizing" and run.finalized_agent is None:
                    run.status = "completed"
                run.error = (
                    f"Sync-back preflight check failed for AGENT-{idx:03d}: {message}. "
                    "The workspace was not modified."
                )
            else:
                run.finalized_agent = idx
                run.status = "sync_ambiguous"
                run.error = message
        elif kind == "finalization_metadata_failed":
            run.error = str(
                payload.get("message") or "Could not update finalization metadata"
            )
        elif kind == "finalization_recovered" and idx > 0:
            run.completion_reason = "finalization"
            if bool(payload.get("sync_was_applied")):
                run.finalized_agent = idx
                run.synced_back = True
                run.status = "cleanup_failed"
                run.error = (
                    "Sync-back was confirmed. Call pcr_accept_agent for the same "
                    "Agent to finish cleanup without syncing again."
                )
            else:
                run.finalized_agent = None
                run.synced_back = False
                run.status = "completed"
                run.error = ""
        elif kind == "run_discarded":
            run.completion_reason = "discard"
            run.status = "discarded"
            run.workspaces_deleted = bool(payload.get("workspaces_deleted"))
            run.codex_homes_deleted = bool(payload.get("codex_homes_deleted"))
        elif kind in {"plugin_operation_finished", "plugin_worker_finished"}:
            persistent = kind == "plugin_operation_finished"
            if persistent:
                run.worker_state = "idle"
                run.worker_operation = ""
                run.worker_operation_id = ""
                run.worker_deadline = ""
            else:
                run.worker_pid = None
                run.worker_operation = ""
            if payload.get("expired"):
                run.status = "expired"
                run.error = "PCR worker exceeded its configured runtime limit"
                if "workspaces_deleted" in payload:
                    run.workspaces_deleted = bool(payload.get("workspaces_deleted"))
                if "codex_homes_deleted" in payload:
                    run.codex_homes_deleted = bool(payload.get("codex_homes_deleted"))
                cleanup_error = str(payload.get("cleanup_error") or "").strip()
                if cleanup_error:
                    run.error += f"; artifact cleanup failed: {cleanup_error}"
        elif kind == "plugin_operation_failed":
            run.worker_error = str(
                payload.get("message") or "Persistent PCR worker operation failed"
            )
            operation = str(payload.get("operation") or run.worker_operation)
            if (
                operation == "finalize"
                and run.status == "finalizing"
                and run.finalized_agent is None
            ):
                run.status = "completed"
                run.error = run.worker_error
            elif operation == "discard":
                run.error = run.worker_error
            elif operation in {"initial", "more", "retry"}:
                run.status = "failed"
                run.error = run.worker_error
        elif kind == "plugin_worker_stopped":
            run.worker_pid = None
            run.worker_state = "stopped"
            run.worker_operation = ""
            run.worker_operation_id = ""
        if run.status != "completed" and (run.recommendation or {}).get("status") == "reviewing":
            run.recommendation = None
        # Display-only replay must not outvote a peer's newer business state
        # when the shared checkpoint is merged. Activity keeps its event time.
        if kind not in REPLAY_ONLY_PROGRESS_EVENTS:
            run.updated_at = str(payload.get("timestamp") or _utc_now())

    def _refresh_events_locked(
        self,
        run: ManagedRun,
        *,
        save: bool,
    ) -> bool:
        changed = False
        durable_changed = False
        end_cursor = None
        while True:
            page = self._events.read(
                run.run_id,
                cursor=run.event_count,
                limit=1000,
                end_cursor=end_cursor,
            )
            if end_cursor is None:
                end_cursor = page["total"]
            for payload in page["events"]:
                self._apply_progress_locked(run, payload)
                if str(payload.get("type") or "") not in REPLAY_ONLY_PROGRESS_EVENTS:
                    durable_changed = True
            if page["next_cursor"] != run.event_count:
                changed = True
                run.event_count = page["next_cursor"]
            if not page["has_more"]:
                break
        if self._revalidate_unchanged_synthesis_locked(run):
            changed = durable_changed = True
        if changed and save:
            self._save_state_locked()
        self._schedule_review_locked(run)
        return changed and durable_changed

    def _revalidate_unchanged_synthesis_locked(self, run: ManagedRun) -> bool:
        if (not run.stale_synthesis_agents or run.finalized_agent is not None
            or run.status not in {"completed", "cancelled", "failed"}
            or self._worker_active_locked(run)):
            return False
        progress = self._progress_cache.get(run.run_id)
        if progress is None:
            progress = RunProgressProjection()
            self._progress_cache.put(run.run_id, progress)
        progress.refresh(self._events, run.run_id, run.event_count, max_pages=1)
        sources = {idx: result_fingerprint(value) for idx, value in run.results.items()
            if value.get("status") == "success"
            and normalize_agent_role(value.get("role", run.agent_roles.get(idx))) == AGENT_ROLE_CANDIDATE}
        if not sources or progress.cursor != run.event_count or sources != progress.candidate_results:
            return False
        restored = [idx for idx in run.stale_synthesis_agents
            if (value := run.results.get(idx)) and value.get("status") == "success"
            and normalize_agent_role(value.get("role", run.agent_roles.get(idx))) == AGENT_ROLE_SYNTHESIS
            and progress.synthesis_sources.get(idx) == sources
            and progress.synthesis_generations.get(idx) == progress.candidate_generation
            and progress.synthesis_results.get(idx) == result_fingerprint(value)]
        if not restored:
            return False
        # A stopped expansion did not change the inputs or replace these results.
        # Preserve the original sessions; only retract the premature invalidation.
        run.stale_synthesis_agents = sorted(set(run.stale_synthesis_agents) - set(restored))
        self._append_event_locked(run, {"type": "synthesis_revalidated", "indices": restored,
            "source_agents": sorted(sources), "reason": "retained_inputs_and_results_unchanged"})
        return True

    def _record_progress(
        self,
        run_id: str,
        payload: Dict[str, Any],
    ) -> None:
        # Timings/activity are rebuilt from this run's event log. Publishing a
        # phase must not rewrite every archived run on the execution path.
        save = str(payload.get("type") or "") not in REPLAY_ONLY_PROGRESS_EVENTS
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                return
            self._events.append(run_id, payload)
            self._refresh_events_locked(run, save=save)

    @staticmethod
    def _new_run_id() -> str:
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return f"pcr-{stamp}-{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _resolve_workspace(workspace: str, *, for_history: bool = False) -> Path:
        path = Path(workspace or os.getcwd()).expanduser().resolve()
        # Retained records are keyed by their original cwd. Reading them
        # does not need the project directory or permission to run there.
        if not path.is_dir() and not (for_history and not path.exists()):
            raise PluginRunError(f"Workspace is not a directory: {path}")
        return path

    @staticmethod
    def _run_base(workspace: Path, runs_dir: Optional[str]) -> Path:
        try:
            return choose_run_base(workspace, runs_dir)
        except SystemExit as exc:
            raise PluginRunError(str(exc)) from exc

    def _workspace_for_run(self, run: ManagedRun) -> Path:
        try:
            return self._artifacts.workspace(run)
        except ArtifactError as exc:
            raise PluginRunError(str(exc)) from exc

    def _validated_run_root(
        self,
        run: ManagedRun,
        *,
        require_marker: bool = True,
    ) -> Path:
        try:
            return self._artifacts.run_root(run, require_marker=require_marker)
        except ArtifactError as exc:
            raise PluginRunError(str(exc)) from exc

    def _write_run_marker_locked(self, run: ManagedRun) -> None:
        try:
            self._artifacts.write_marker(run)
        except ArtifactError as exc:
            raise PluginRunError(str(exc)) from exc

    def _agent_workspace_for_run(
        self,
        run: ManagedRun,
        agent: int,
        recorded_path: Optional[str] = None,
    ) -> Path:
        try:
            return self._artifacts.agent_workspace(run, agent, recorded_path)
        except ArtifactError as exc:
            raise PluginRunError(str(exc)) from exc

    def _require_agent_workspace_for_action(
        self,
        run: ManagedRun,
        agent: int,
        recorded_path: Optional[str] = None,
    ) -> Path:
        try:
            candidate = self._agent_workspace_for_run(run, agent, recorded_path)
        except PluginRunError as exc:
            raise PluginRunError(
                f"AGENT-{agent:03d} can still be reviewed, but its working copy "
                "is no longer available. Start a new run for the next prompt."
            ) from exc
        if not candidate.is_dir():
            raise PluginRunError(
                f"AGENT-{agent:03d} can still be reviewed, but its working copy "
                "has already been cleaned up. Start a new run for the next prompt."
            )
        return candidate

    def _agent_meta_file(
        self,
        run: ManagedRun,
        agent: int,
        name: str,
    ) -> Path:
        try:
            return self._artifacts.agent_meta_file(run, agent, name)
        except ArtifactError as exc:
            raise PluginRunError(str(exc)) from exc

    def estimate(
        self,
        workspace: str,
        num_agents: int = DEFAULT_NUM_AGENTS,
        runs_dir: Optional[str] = None,
        resume_session_id: Optional[str] = None,
        synthesis_agents: int = 0,
        *,
        resume_codex_home: Optional[Path] = None,
    ) -> Dict[str, Any]:
        source = self._resolve_workspace(workspace)
        _validated_agent_count(num_agents, "num_agents")
        _validated_agent_count(
            synthesis_agents,
            "synthesis_agents",
            allow_zero=True,
        )
        _validate_run_agent_total(num_agents, synthesis_agents)
        if synthesis_agents:
            estimate = estimate_staged_run_storage(
                source,
                num_agents,
                synthesis_agents,
                resume_session_id=resume_session_id,
                codex_home=get_codex_home(),
                resume_codex_home=resume_codex_home,
            )
        else:
            estimate = estimate_run_storage(
                source,
                num_agents,
                resume_session_id=resume_session_id,
                codex_home=get_codex_home(),
                resume_codex_home=resume_codex_home,
            )
        run_base = self._run_base(source, runs_dir)
        free_bytes = available_storage_bytes(run_base)
        return {
            "workspace": str(source),
            "run_base": str(run_base),
            "num_agents": num_agents,
            "synthesis_agents": synthesis_agents,
            "workspace_bytes_per_agent": estimate.workspace_bytes_per_agent,
            "workspace_copies_bytes": estimate.workspace_copies_bytes,
            "metadata_bytes_per_agent": estimate.metadata_bytes_per_agent,
            "metadata_bytes": estimate.metadata_bytes,
            "total_bytes": estimate.total_bytes,
            "total": format_storage_bytes(estimate.total_bytes),
            "free_bytes": free_bytes,
            "free": format_storage_bytes(free_bytes),
            "fits": estimate.total_bytes <= free_bytes,
            "confirmation_required": (
                estimate.total_bytes > LARGE_RUN_STORAGE_WARNING_BYTES
            ),
            "warning_threshold_bytes": LARGE_RUN_STORAGE_WARNING_BYTES,
            "warning_threshold": format_storage_bytes(
                LARGE_RUN_STORAGE_WARNING_BYTES
            ),
        }

    def _build_run_config(
        self,
        run: ManagedRun,
        context: _RunContext,
        num_agents: Optional[int] = None,
    ) -> Any:
        from .engine import RunConfig

        config = run.config
        return RunConfig.from_run_config(
            config,
            workspace=run.workspace,
            prompt=run.prompt,
            num_agents=num_agents or int(config["num_agents"]),
            default_follow_up_delay=DEFAULT_FOLLOW_UP_DELAY_SECONDS,
            default_subagents_limit=DEFAULT_SUBAGENTS_LIMIT,
            imported_chatgpt_context=(
                self.control_dir / run.run_id / "imported-chatgpt.json"
                if config.get("imported_chatgpt_title") is not None else None
            ),
            # The plugin owns review, finalization, and cleanup
            # (no_sync_back/keep_workspaces default to True).
            cancel_event=context.cancel_event,
            agent_cancel_events=context.agent_cancel_events,
            fast_reader=read_fast,
        )

    def _build_args(
        self,
        run: ManagedRun,
        context: _RunContext,
        num_agents: Optional[int] = None,
    ) -> argparse.Namespace:
        # Fresh namespace per call; kept as argparse.Namespace for existing callers.
        return argparse.Namespace(
            **vars(self._build_run_config(run, context, num_agents).to_namespace())
        )

    def start_run(
        self,
        prompt: str,
        workspace: str = "",
        num_agents: int = DEFAULT_NUM_AGENTS,
        max_parallel: Optional[int] = None,
        serial: bool = False,
        recommend_by: str = DEFAULT_RECOMMEND_BY,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        resume_session_id: Optional[str] = None,
        runs_dir: Optional[str] = None,
        codex_bin: str = "codex",
        sync_back: bool = True,
        keep_workspaces: bool = False,
        confirm_large_run: bool = False,
        fast: FastSetting | None = None,
        synthesis_agents: int = 0,
        follow_up_delay: int = DEFAULT_FOLLOW_UP_DELAY_SECONDS,
        synthesis_model: Optional[str] = None,
        synthesis_effort: Optional[str] = None,
        synthesis_fast: FastSetting | None = None,
        subagents: bool = False,
        subagents_limit: int = DEFAULT_SUBAGENTS_LIMIT,
        conversation_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        continued_from_run_id: Optional[str] = None,
        continued_from_agent: Optional[int] = None,
        turn_index: int = 0,
        submission_command: Optional[Dict[str, str]] = None,
        supports_agent_questions: bool = False,
        agent_specs: Optional[list] = None,
        imported_chatgpt_title: Optional[str] = None,
        imported_chatgpt_messages: Optional[list[dict[str, Any]]] = None,
        imported_history_source_messages: Optional[int] = None,
    ) -> Dict[str, Any]:
        prompt = prompt.strip()
        if not prompt:
            raise PluginRunError("Prompt must not be empty")
        source = self._resolve_workspace(workspace)
        if imported_chatgpt_messages is not None:
            from .codex_app_server import uses_app_server_transport

            if not (
                imported_chatgpt_title is not None
                and conversation_id
                and conversation_id.startswith("chatgpt:")
                and not resume_session_id
                and not continued_from_run_id
                and uses_app_server_transport(codex_bin)
            ):
                raise PluginRunError("Starting with imported history requires a new Codex app-server conversation.")

        # Parse multi-model agent specs if provided; overrides num_agents/model/effort/fast
        parsed_specs = normalize_agent_specs(agent_specs)
        if parsed_specs:
            num_agents = sum(s.count for s in parsed_specs)
        _validated_agent_count(num_agents, "num_agents")
        if max_parallel is not None and max_parallel <= 0:
            raise PluginRunError("max_parallel must be greater than zero")
        _validated_agent_count(
            synthesis_agents,
            "synthesis_agents",
            allow_zero=True,
        )
        _validate_run_agent_total(num_agents, synthesis_agents)
        if isinstance(follow_up_delay, bool) or follow_up_delay < 0:
            raise PluginRunError("follow_up_delay must not be negative")
        if subagents_limit <= 0:
            raise PluginRunError("subagents_limit must be greater than zero")
        try:
            fast, synthesis_fast = normalize_fast(fast), normalize_fast(synthesis_fast)
        except ValueError as exc:
            raise PluginRunError(str(exc)) from exc
        if not isinstance(supports_agent_questions, bool):
            raise PluginRunError("supports_agent_questions must be true or false")
        try:
            recommend_by = normalize_recommend_by(recommend_by)
        except (ValueError, argparse.ArgumentTypeError) as exc:
            raise PluginRunError(str(exc)) from exc

        with self._lock:
            if self._closed:
                raise PluginRunError("PCR plugin runtime is shutting down")
            self._sync_state_from_disk_locked()

        storage = self.estimate(
            str(source),
            num_agents,
            runs_dir,
            resume_session_id,
            synthesis_agents,
        )
        if not storage["fits"]:
            raise PluginRunError(
                "Insufficient disk space: "
                f"need {storage['total']}, available {storage['free']}"
            )
        if storage["confirmation_required"] and not confirm_large_run:
            return {
                "status": "confirmation_required",
                "message": (
                    f"This run is estimated to use {storage['total']}. "
                    "Ask the user to confirm, then call start again with "
                    "confirm_large_run=true."
                ),
                "storage": storage,
            }
        with self._lock:
            reserved = self._reserved_storage_locked()
            projected = reserved + int(storage["total_bytes"])
            if self.enforce_storage_quota and projected > self.storage_quota_bytes:
                raise PluginRunError(
                    "PCR plugin storage quota exceeded: "
                    f"{format_storage_bytes(projected)} projected, "
                    f"{format_storage_bytes(self.storage_quota_bytes)} allowed. "
                    "Accept, discard, or clean older runs before starting another."
                )

        model, effort, synthesis_model, synthesis_effort, parsed_specs = self._resolve_execution_choices(
            model, effort, fast, synthesis_model, synthesis_effort, synthesis_fast, synthesis_agents, parsed_specs,
        )

        config: Dict[str, Any] = {
            "num_agents": int(num_agents),
            "workspace_mode": execution_workspace_mode(
                num_agents, synthesis_agents, sync_back, keep_workspaces
            ),
            "max_parallel": int(max_parallel) if max_parallel is not None else None,
            "serial": bool(serial),
            "recommend_by": recommend_by,
            "model": model or None,
            "effort": effort or None,
            **fast_fields(fast),
            "synthesis_agents": int(synthesis_agents),
            "synthesis_model": synthesis_model or None,
            "synthesis_effort": synthesis_effort or None,
            **fast_fields(synthesis_fast, "synthesis_"),
            "follow_up_delay": int(follow_up_delay),
            "subagents": bool(subagents),
            "subagents_limit": int(subagents_limit),
            "resume_session_id": resume_session_id or None,
            "resume_rollout_line_count": _resume_rollout_line_count(
                resume_session_id
            ),
            "runs_dir": (
                str(Path(runs_dir).expanduser().resolve()) if runs_dir else None
            ),
            "codex_bin": codex_bin,
            "sync_back": bool(sync_back),
            "keep_workspaces": bool(keep_workspaces),
            "run_base": str(storage["run_base"]),
        }
        if parsed_specs:
            expanded = expand_agent_specs(parsed_specs)
            config["agent_specs"] = [
                {"idx": idx, **s.to_dict()}
                for idx, s in enumerate(expanded, start=1)
            ]
        if submission_command is not None:
            config["submission_command"] = dict(submission_command)
        if imported_chatgpt_messages is not None:
            config["imported_chatgpt_title"] = imported_chatgpt_title
            if imported_history_source_messages is not None:
                config.update(
                    imported_history_truncated=True,
                    imported_history_included_messages=len(imported_chatgpt_messages),
                    imported_history_source_messages=imported_history_source_messages,
                )
        if supports_agent_questions:
            config["supports_agent_questions"] = True
        run_id = self._new_run_id()
        run = ManagedRun(
            run_id=run_id,
            prompt=prompt,
            workspace=str(source),
            config=config,
            turn_id=str(turn_id or f"turn-{uuid.uuid4().hex}"),
            conversation_id=str(conversation_id or resume_session_id or run_id),
            continued_from_run_id=str(continued_from_run_id or ""),
            continued_from_agent=(
                int(continued_from_agent)
                if continued_from_agent is not None
                else None
            ),
            turn_index=max(0, int(turn_index)),
            agent_statuses={idx: "queued" for idx in range(1, num_agents + 1)},
            agent_roles={
                idx: AGENT_ROLE_CANDIDATE for idx in range(1, num_agents + 1)
            },
            agent_tokens={idx: None for idx in range(1, num_agents + 1)},
            artifact_token=uuid.uuid4().hex,
            worker_protocol=(
                WORKER_PROTOCOL_VERSION if self._detached_workers else 0
            ),
            worker_state="starting" if self._detached_workers else "",
            worker_operation="initial",
            worker_operation_id=(
                new_worker_operation_id(run_id) if self._detached_workers else ""
            ),
            worker_started_at=_utc_now(),
            worker_deadline=self._next_worker_deadline(),
            estimated_bytes=int(storage["total_bytes"]),
            expires_at="" if self.retains_history else utc_deadline(self.artifact_retention_seconds),
        )
        context = _RunContext(
            cancel_event=threading.Event(),
            agent_cancel_events={
                idx: threading.Event() for idx in range(1, num_agents + 1)
            },
        )
        args = self._build_args(run, context)
        try:
            validate_args(args)
        except SystemExit as exc:
            raise PluginRunError(str(exc)) from exc
        imported_path = self.control_dir / run_id / "imported-chatgpt.json"
        with self._lock:
            if self._closed:
                raise PluginRunError("PCR plugin runtime is shutting down")
            if imported_chatgpt_messages is not None:
                self._sync_state_from_disk_locked()
                if any(
                    old.workspace == str(source) and old.conversation_id == run.conversation_id
                    for old in self._runs.values()
                ):
                    raise PluginRunError("This imported conversation has already started. Open it to continue.")
            if (
                conversation_id is None
                and continued_from_run_id is None
                and resume_session_id
            ):
                lineage = self._resume_lineage_locked(
                    str(source),
                    resume_session_id,
                )
                if lineage:
                    previous, lineage_size = lineage
                    run.conversation_id = (
                        previous.conversation_id
                        or str(
                            previous.config.get("resume_session_id") or ""
                        ).strip()
                        or resume_session_id
                    )
                    run.continued_from_run_id = previous.run_id
                    run.continued_from_agent = previous.finalized_agent
                    run.turn_index = max(
                        max(0, int(previous.turn_index)) + 1,
                        lineage_size,
                    )
            self._runs[run_id] = run
            try:
                if imported_chatgpt_messages is not None:
                    write_json_atomic(imported_path, {"messages": imported_chatgpt_messages})
                self._append_event_locked(
                    run,
                    {
                        "type": "plugin_run_created",
                        "storage": storage,
                    },
                )
                self._save_state_locked(changed_run_ids={run_id})
            except Exception:
                self._runs.pop(run_id, None)
                self._events.delete(run_id)
                if imported_chatgpt_messages is not None:
                    imported_path.unlink(missing_ok=True)
                raise
            run_payload = run.to_dict()
            worker_operation_id = run.worker_operation_id
            if not self._detached_workers:
                self._contexts[run_id] = context

                def target() -> None:
                    try:
                        run_once(
                            args,
                            prompt,
                            progress_callback=lambda payload: self._record_progress(
                                run_id, payload
                            ),
                            print_output=False,
                        )
                    except BaseException as exc:
                        self._record_progress(
                            run_id,
                            {"type": "run_failed", "message": str(exc)},
                        )
                    finally:
                        with self._lock:
                            self._finish_background_thread_locked(run_id)

                thread = threading.Thread(
                    target=target,
                    name=f"pcr-plugin-{run_id}",
                    daemon=True,
                )
                context.thread = thread
                thread.start()
        if self._detached_workers:
            # Spawn detached worker process outside global self._lock.
            try:
                initialize_candidate_requests(
                    worker_candidate_requests_path(self.state_dir, run_id)
                )
                process, operation_id = spawn_worker(
                    self.state_dir,
                    run_id,
                    "initial",
                    {"run": run_payload, "indices": []},
                    operation_id=worker_operation_id,
                )
            except Exception as exc:
                with self._lock:
                    current = self._runs.get(run_id, run)
                    current.status = "failed"
                    current.worker_state = "crashed"
                    current.worker_operation = ""
                    current.worker_operation_id = ""
                    current.worker_error = f"Could not start persistent PCR worker: {exc}"
                    current.error = current.worker_error
                    current.updated_at = _utc_now()
                    self._save_state_locked(changed_run_ids={run_id})
                raise PluginRunError(f"Could not start persistent PCR worker: {exc}") from exc
            with self._lock:
                current = self._runs.get(run_id, run)
                current.worker_pid = process.pid
                current.worker_state = "busy"
                current.worker_operation_id = operation_id
                self._worker_processes[run_id] = process
                self._save_state_locked(changed_run_ids={run_id})
        return {
            "status": "started",
            "run_id": run_id,
            "storage": storage,
            "run": self.get_run(run_id),
        }

    def _queue_persistent_operation_locked(
        self,
        run: ManagedRun,
        operation: str,
        request: Dict[str, Any],
    ) -> str:
        self._require_persistent_worker_locked(run)
        if self._worker_active_locked(run):
            raise PluginRunError(
                f"PCR run {run.run_id} is still performing "
                f"{run.worker_operation or 'another operation'}"
            )
        previous = (
            run.worker_state,
            run.worker_operation,
            run.worker_operation_id,
            run.worker_started_at,
            run.worker_deadline,
            run.worker_error,
        )
        run.worker_state = "busy"
        run.worker_operation = operation
        run.worker_operation_id = new_worker_operation_id(run.run_id)
        run.worker_started_at = _utc_now()
        run.worker_deadline = self._next_worker_deadline()
        run.worker_error = ""
        run.updated_at = _utc_now()
        self._save_state_locked()
        try:
            operation_id, _request_path = enqueue_worker_operation(
                self.state_dir,
                run.run_id,
                operation,
                {
                    "run": run.to_dict(),
                    "expect_response": True,
                    **request,
                },
                operation_id=run.worker_operation_id,
            )
        except Exception as exc:
            (
                run.worker_state,
                run.worker_operation,
                run.worker_operation_id,
                run.worker_started_at,
                run.worker_deadline,
                run.worker_error,
            ) = previous
            run.updated_at = _utc_now()
            self._save_state_locked()
            raise PluginRunError(
                f"Could not queue {operation} for persistent PCR worker: {exc}"
            ) from exc
        return operation_id

    def _wait_for_persistent_operation(
        self,
        run_id: str,
        operation_id: str,
        timeout_seconds: float,
    ) -> Dict[str, Any] | None:
        response_path = worker_response_path(self.state_dir, operation_id)
        deadline = time.monotonic() + max(0.0, float(timeout_seconds))
        while True:
            response = read_json(response_path)
            if response:
                try:
                    response_path.unlink()
                except OSError:
                    pass
                if bool(response.get("ok")) and str(
                    response.get("operation") or ""
                ) in {"finalize", "discard"}:
                    while time.monotonic() < deadline:
                        with self._lock:
                            terminal_run = self._require_run_locked(run_id)
                            if terminal_run.worker_state in {"stopped", "crashed"}:
                                break
                        time.sleep(0.05)
                with self._lock:
                    # Reconciliation persists any new lifecycle transition.
                    # Reading an already committed receipt is not another write.
                    self._require_run_locked(run_id)
                if not bool(response.get("ok")):
                    raise PluginRunError(
                        str(response.get("error") or "Persistent PCR worker operation failed")
                    )
                return response
            with self._lock:
                run = self._require_run_locked(run_id)
                if run.worker_state == "crashed":
                    self._require_persistent_worker_locked(run)
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.1)

    def _start_additional_batch(
        self,
        run: ManagedRun,
        indices: Sequence[int],
        retry_indices: set[int],
        *,
        agent_role: str = AGENT_ROLE_CANDIDATE,
        retained_startup_fingerprint: str | None = None,
        retained_execution_fingerprints: dict[int, str] | None = None,
        external_shutdown_recovery: bool = False,
        synthesis_preparation_fingerprints: dict[int, str] | None = None,
        refresh_completed_synthesis: bool = True,
    ) -> Dict[str, Any]:
        agent_role = normalize_agent_role(agent_role)
        operation = "retry" if retry_indices else "more"
        run_root = self._validated_run_root(run)
        worker_active = self._worker_active_locked(run)
        fresh_owner = bool(retained_execution_fingerprints or synthesis_preparation_fingerprints) and self._detached_workers and run.worker_pid is None
        if synthesis_preparation_fingerprints and (
            not self._detached_workers or worker_active or run.worker_pid is not None
            or run.worker_state != "stopped" or set(synthesis_preparation_fingerprints) != set(indices)
            or retry_indices != set(indices) or agent_role != AGENT_ROLE_SYNTHESIS
            or retained_execution_fingerprints or retained_startup_fingerprint
            or (self.control_dir / run.run_id / "stop").exists()
            or any((self.control_dir / run.run_id / f"kill-agent-{idx:03d}").exists() for idx in indices)
        ):
            raise PluginRunError("Synthesis preparation dispatch requires a retired owner and exact unsubmitted slots")
        if retained_execution_fingerprints and (
            (fresh_owner and run.worker_state != "stopped")
            or set(retained_execution_fingerprints) != set(indices)
            or retry_indices != set(indices)
            or (self.control_dir / run.run_id / "stop").exists()
            or any((self.control_dir / run.run_id / f"kill-agent-{idx:03d}").exists() for idx in indices)
        ):
            raise PluginRunError("Retained execution dispatch requires an available owner and exact Agent bindings")
        if external_shutdown_recovery and not retained_execution_fingerprints:
            raise PluginRunError("External shutdown recovery requires retained execution bindings")
        live_candidate_stage = bool(
            worker_active
            and self._detached_workers
            and run.worker_operation == "initial"
            and candidate_requests_accepting(
                worker_candidate_requests_path(self.state_dir, run.run_id)
            )
        )
        if worker_active and not live_candidate_stage:
            raise PluginRunError(
                f"PCR run {run.run_id} is still active; wait or stop it first"
            )
        if live_candidate_stage and agent_role != AGENT_ROLE_CANDIDATE:
            raise PluginRunError("Synthesis retry must wait for the active candidate batch to finish")
        if live_candidate_stage and retained_execution_fingerprints and not read_json(
            worker_candidate_requests_path(self.state_dir, run.run_id)
        ).get("retained_retry"):
            raise PluginRunError("This active worker does not support in-place retry; wait for the batch to finish. No Agent was restarted.")
        if self._detached_workers and not (retained_startup_fingerprint or fresh_owner):
            self._require_persistent_worker_locked(run)
        refresh_synthesis = bool(
            not live_candidate_stage
            and agent_role == AGENT_ROLE_CANDIDATE
            and int(run.config.get("synthesis_agents") or 0) > 0
            and (not retry_indices or refresh_completed_synthesis)
        )
        context: _RunContext | None = None
        args: argparse.Namespace | None = None
        if not live_candidate_stage:
            context = _RunContext(
                cancel_event=threading.Event(),
                agent_cancel_events={idx: threading.Event() for idx in indices},
            )
            args = self._build_args(run, context, num_agents=len(indices))
            try:
                validate_args(args)
            except SystemExit as exc:
                raise PluginRunError(str(exc)) from exc
        previous_status = run.status
        previous_error = run.error
        previous_recommendation = run.recommended_agent, run.recommendation, run.review_version
        previous_rejected = list(run.rejected_agents)
        previous_stale_synthesis = list(run.stale_synthesis_agents)
        previous_worker = (
            run.worker_state,
            run.worker_operation,
            run.worker_operation_id,
            run.worker_started_at,
            run.worker_deadline,
            run.worker_error,
        )
        previous_agents = {
            idx: (
                run.agent_statuses.get(idx),
                run.agent_roles.get(idx),
                run.agent_tokens.get(idx),
                dict(run.results[idx]) if idx in run.results else None,
            )
            for idx in indices
        }
        run.status = "running"
        run.error = ""
        if refresh_synthesis:
            run.stale_synthesis_agents = sorted(
                idx
                for idx, value in run.results.items()
                if normalize_agent_role(
                    value.get("role", run.agent_roles.get(idx))
                ) == AGENT_ROLE_SYNTHESIS
            )
        for idx in indices:
            run.agent_statuses[idx] = "queued"
            run.agent_roles[idx] = agent_role
            run.agent_tokens[idx] = None
            if idx in retry_indices:
                run.results.pop(idx, None)
                if idx in run.rejected_agents:
                    run.rejected_agents.remove(idx)
            if not fresh_owner:
                FileSignal(
                    self.control_dir / run.run_id / f"kill-agent-{idx:03d}"
                ).clear()
        if not live_candidate_stage:
            if not fresh_owner:
                FileSignal(self.control_dir / run.run_id / "stop").clear()
            run.worker_operation = operation
            if self._detached_workers:
                run.worker_state = "busy"
                run.worker_operation_id = new_worker_operation_id(run.run_id)
            run.worker_started_at = _utc_now()
            run.worker_deadline = self._next_worker_deadline()
        self._recompute_recommendation_locked(run)
        run.updated_at = _utc_now()
        self._append_event_locked(
            run,
            {
                "type": "batch_created",
                "indices": list(indices),
                "retry_indices": sorted(retry_indices),
                "role": agent_role,
                "live": live_candidate_stage,
                "refresh_synthesis": refresh_synthesis,
            },
        )
        # A retained execution has no owner until spawn succeeds. Publishing a
        # busy record with a missing PID makes older schedulers declare a crash.
        if not fresh_owner:
            self._save_state_locked()

        def restore_after_queue_failure(message: str) -> None:
            run.status = previous_status
            run.error = previous_error
            run.rejected_agents = previous_rejected
            run.stale_synthesis_agents = previous_stale_synthesis
            (
                run.worker_state,
                run.worker_operation,
                run.worker_operation_id,
                run.worker_started_at,
                run.worker_deadline,
                run.worker_error,
            ) = previous_worker
            for idx, (status, role, tokens, result) in previous_agents.items():
                if status is None:
                    run.agent_statuses.pop(idx, None)
                    run.agent_roles.pop(idx, None)
                    run.agent_tokens.pop(idx, None)
                else:
                    run.agent_statuses[idx] = status
                    if role is None:
                        run.agent_roles.pop(idx, None)
                    else:
                        run.agent_roles[idx] = role
                    run.agent_tokens[idx] = tokens
                if result is None:
                    run.results.pop(idx, None)
                else:
                    run.results[idx] = result
            run.recommended_agent, run.recommendation, run.review_version = previous_recommendation
            run.updated_at = _utc_now()
            self._append_event_locked(
                run,
                {
                    "type": "batch_queue_failed",
                    "indices": list(indices),
                    "message": message,
                },
            )
            self._save_state_locked()

        if live_candidate_stage:
            accepted = enqueue_candidate_requests(
                worker_candidate_requests_path(self.state_dir, run.run_id),
                indices,
                sorted(retry_indices),
            )
            if not accepted:
                message = "The first-stage candidate window has already closed"
                restore_after_queue_failure(message)
                raise PluginRunError(message)
            for idx in retry_indices:
                try:
                    self._artifacts.diff_path(run, idx).unlink()
                except (ArtifactError, FileNotFoundError):
                    pass
            return self._run_summary_locked(run)

        if self._detached_workers:
            try:
                request = {
                    "run": run.to_dict(),
                    "indices": list(indices),
                    "retry_indices": sorted(retry_indices),
                    "agent_role": agent_role,
                    "refresh_synthesis": refresh_synthesis,
                }
                if retained_execution_fingerprints:
                    request["retained_execution_fingerprints"] = {
                        str(idx): value for idx, value in retained_execution_fingerprints.items()
                    }
                if retained_startup_fingerprint:
                    if run.worker_operation != operation or run.worker_state != "busy":
                        raise PluginRunError("The retained startup operation changed before dispatch")
                    request["retained_startup_fingerprint"] = retained_startup_fingerprint
                    process, _operation_id = spawn_worker(
                        self.state_dir, run.run_id, operation, request,
                        operation_id=run.worker_operation_id,
                    )
                    self._worker_processes[run.run_id] = process
                    run.worker_pid = process.pid
                elif fresh_owner:
                    key = "retained_execution_fingerprints" if retained_execution_fingerprints else "synthesis_preparation_fingerprints"
                    request[key] = {str(idx): value for idx, value in (
                        retained_execution_fingerprints or synthesis_preparation_fingerprints).items()}
                    if external_shutdown_recovery:
                        request["external_shutdown_recovery"] = True
                    process, _operation_id = spawn_worker(
                        self.state_dir, run.run_id, operation, request,
                        operation_id=run.worker_operation_id,
                        wait_for_publication=True,
                    )
                    self._worker_processes[run.run_id] = process
                    run.worker_pid = process.pid
                else:
                    enqueue_worker_operation(
                        self.state_dir,
                        run.run_id,
                        operation,
                        request,
                        operation_id=run.worker_operation_id,
                    )
            except Exception as exc:
                restore_after_queue_failure(str(exc))
                raise PluginRunError(
                    f"Could not queue persistent worker operation: {exc}"
                ) from exc
            if retained_startup_fingerprint or fresh_owner:
                # Event readers can hold the pre-publication record at the
                # batch event's timestamp. Make the PID commit strictly newer
                # so their delayed saves merge, rather than erase, this owner.
                run.updated_at = _utc_now()
                self._save_state_locked()
            for idx in retry_indices:
                try:
                    self._artifacts.diff_path(run, idx).unlink()
                except (ArtifactError, FileNotFoundError):
                    pass
            return self._run_summary_locked(run)

        assert context is not None and args is not None
        self._contexts[run.run_id] = context

        def target() -> None:
            try:
                progress = lambda payload: self._record_progress(  # noqa: E731
                    run.run_id, payload
                )
                if agent_role == AGENT_ROLE_SYNTHESIS and not retained_execution_fingerprints:
                    recorded_results = []
                    for value in run.results.values():
                        try:
                            recorded_results.append(AgentResult(**value))
                        except (TypeError, ValueError):
                            continue
                    run_synthesis_refresh(
                        args=args,
                        prompt=run.prompt,
                        run_root=run_root,
                        workspace=self._workspace_for_run(run),
                        recorded_results=recorded_results,
                        resume_session_id=run.config.get("resume_session_id"),
                        progress_callback=progress,
                        cancel_event=context.cancel_event,
                        agent_cancel_events=context.agent_cancel_events,
                        synthesis_indices=indices,
                        retry_synthesis_indices=retry_indices,
                        recommendation_excluded_indices=set(run.rejected_agents),
                    )
                else:
                    run_additional_agents(
                        args=args,
                        prompt=run.prompt,
                        agent_indices=indices,
                        run_root=run_root,
                        workspace=self._workspace_for_run(run),
                        resume_session_id=run.config.get("resume_session_id"),
                        retry_indices=retry_indices,
                        agent_role=agent_role,
                        retained_execution_fingerprints=retained_execution_fingerprints,
                        progress_callback=progress,
                        cancel_event=context.cancel_event,
                        agent_cancel_events=context.agent_cancel_events,
                        recommendation_excluded_indices=(
                            set(run.rejected_agents)
                            | set(run.stale_synthesis_agents)
                        ),
                        agent_specs={
                            int(spec["idx"]): spec
                            for spec in (run.config.get("agent_specs") or [])
                            if isinstance(spec, dict) and "idx" in spec
                        } or None,
                    )
                    if refresh_synthesis and not context.cancel_event.is_set():
                        recorded_results = []
                        for value in run.results.values():
                            try:
                                recorded_results.append(AgentResult(**value))
                            except (TypeError, ValueError):
                                continue
                        run_synthesis_refresh(
                            args=args,
                            prompt=run.prompt,
                            run_root=run_root,
                            workspace=self._workspace_for_run(run),
                            recorded_results=recorded_results,
                            resume_session_id=run.config.get("resume_session_id"),
                            progress_callback=progress,
                            cancel_event=context.cancel_event,
                            agent_cancel_events=context.agent_cancel_events,
                            recommendation_excluded_indices=set(run.rejected_agents),
                        )
                self._record_progress(
                    run.run_id,
                    {
                        "type": "batch_finished",
                        "cancelled": context.cancel_event.is_set(),
                    },
                )
            except BaseException as exc:
                self._record_progress(
                    run.run_id,
                    {"type": "batch_failed", "message": str(exc)},
                )
            finally:
                with self._lock:
                    self._finish_background_thread_locked(run.run_id)

        thread = threading.Thread(
            target=target,
            name=f"pcr-plugin-batch-{run.run_id}",
            daemon=True,
        )
        context.thread = thread
        thread.start()
        return self._run_summary_locked(run)

    def add_agents(
        self,
        run_id: str,
        count: int,
        confirm_large_run: bool = False,
    ) -> Dict[str, Any]:
        with self._run_operation_guard(run_id, "add Agents"):
            return self._add_agents(run_id, count, confirm_large_run)

    def update_synthesis_settings(
        self,
        run_id: str,
        agents: int,
        model: object = None,
        effort: object = None,
        fast: object = None,
    ) -> Dict[str, Any]:
        agents = int(agents)
        _validated_agent_count(agents, "synthesis_agents", allow_zero=True)
        try:
            normalized_model = normalize_synthesis_model(model)
            normalized_effort = normalize_synthesis_effort(effort)
            normalized_fast = normalize_synthesis_fast(fast)
        except argparse.ArgumentTypeError as exc:
            raise PluginRunError(str(exc)) from exc

        if agents and (not normalized_model or not normalized_effort or normalized_fast == "ultrafast"):
            registry, _, _ = self._execution_model_registry()
            try:
                normalized_model, normalized_effort = registry.concrete_selection(normalized_model, normalized_effort, normalized_fast)
            except ValueError as exc:
                raise PluginRunError(str(exc)) from exc
        with self._lock:
            run = self._require_run_locked(run_id)
            candidate_count = sum(
                normalize_agent_role(run.agent_roles.get(idx))
                != AGENT_ROLE_SYNTHESIS
                for idx in set(run.agent_statuses) | set(run.results)
            )
            _validate_run_agent_total(candidate_count, agents)
            if run.config.get("workspace_mode") == "source":
                raise PluginRunError("Synthesis is unavailable for a source-folder turn. Configure it before the next turn.")
            if not self._detached_workers or not self._worker_active_locked(run):
                raise PluginRunError(
                    "Synthesis settings can only change while the initial Agents are running"
                )
            if run.worker_operation != "initial":
                raise PluginRunError(
                    "Synthesis settings can no longer change for this run"
                )
            path = worker_synthesis_config_path(self.state_dir, run_id)
            with locked_synthesis_config(path):
                current = read_json(path)
                if bool(current.get("locked")):
                    raise PluginRunError(
                        "Synthesis has already started; its settings are now locked"
                    )
                write_json_atomic(
                    path,
                    {
                        "agents": agents,
                        "model": normalized_model,
                        "effort": normalized_effort,
                        "fast": normalized_fast,
                        "locked": False,
                    },
                )
            run.config.update(
                {
                    "synthesis_agents": agents,
                    "synthesis_model": normalized_model,
                    "synthesis_effort": normalized_effort,
                    **fast_fields(normalized_fast, "synthesis_"),
                }
            )
            run.updated_at = _utc_now()
            self._append_event_locked(
                run,
                {
                    "type": "synthesis_settings_updated",
                    "agents": agents,
                    "model": normalized_model,
                    "effort": normalized_effort,
                    "fast": normalized_fast,
                },
            )
            self._save_state_locked()
            return self._run_summary_locked(run)

    def _add_agents(
        self,
        run_id: str,
        count: int,
        confirm_large_run: bool,
    ) -> Dict[str, Any]:
        count = int(count)
        _validated_agent_count(count, "count")
        with self._lock:
            run = self._require_run_locked(run_id)
            if run.config.get("workspace_mode") == "source":
                raise PluginRunError("This turn runs in the source folder. Start a new turn to use multiple Agents.")
            current_count = len(set(run.agent_statuses) | set(run.results))
            if current_count + count > MAX_AGENT_COUNT:
                raise PluginRunError(
                    f"adding {count} Agents would raise this run to "
                    f"{current_count + count}, above the engineering guard of "
                    f"{MAX_AGENT_COUNT}"
                )
            if run.status in FINAL_RUN_STATES or run.finalized_agent is not None:
                raise PluginRunError(f"PCR run {run_id} is already {run.status}")
            storage = self.estimate(
                run.workspace,
                count,
                run.config.get("runs_dir"),
                run.config.get("resume_session_id"),
            )
            if not storage["fits"]:
                raise PluginRunError(
                    "Insufficient disk space for additional Agents: "
                    f"need {storage['total']}, available {storage['free']}"
                )
            if storage["confirmation_required"] and not confirm_large_run:
                return {
                    "status": "confirmation_required",
                    "message": (
                        f"The additional Agents are estimated to use {storage['total']}. "
                        "Ask the user to confirm, then call pcr_add_agents again with "
                        "confirm_large_run=true."
                    ),
                    "storage": storage,
                    "run": self._run_summary_locked(run),
                }
            projected = self._reserved_storage_locked() + int(storage["total_bytes"])
            if self.enforce_storage_quota and projected > self.storage_quota_bytes:
                raise PluginRunError(
                    "PCR plugin storage quota exceeded by additional Agents: "
                    f"{format_storage_bytes(projected)} projected, "
                    f"{format_storage_bytes(self.storage_quota_bytes)} allowed"
                )
            highest = max(
                set(run.agent_statuses) | set(run.results) | {0}
            )
            indices = list(range(highest + 1, highest + count + 1))
            previous_count = run.config.get("num_agents")
            previous_estimate = run.estimated_bytes
            run.config["num_agents"] = int(previous_count or 0) + count
            run.estimated_bytes += int(storage["total_bytes"])
            try:
                response = self._start_additional_batch(run, indices, set())
                response["additional_storage"] = storage
                return response
            except BaseException:
                run.config["num_agents"] = previous_count
                run.estimated_bytes = previous_estimate
                run.updated_at = _utc_now()
                self._save_state_locked()
                raise

    def continue_from_agent(
        self,
        run_id: str,
        agent: int,
        prompt: str,
        num_agents: int | None = None,
        max_parallel: int | None = None,
        config_overrides: Optional[Dict[str, Any]] = None,
        confirm_large_run: bool = False,
        submission_command: Optional[Dict[str, str]] = None,
        require_unstarted_continuation: bool = False,
    ) -> Dict[str, Any]:
        # Adoption uses the ordinary run lock in its worker. Keep this distinct
        # lock across proof and child creation so all continuation entry points
        # serialize without preventing that worker from finishing its save.
        key = hashlib.sha256(run_id.encode("utf-8")).hexdigest()
        try:
            with RunOperationLock(self.locks_dir, f"continuation-{key}", "continue"):
                if require_unstarted_continuation and not self.can_retry_unstarted_continuation(run_id, agent):
                    raise PluginRunError("The original continuation can no longer be proven unstarted")
                return self._continue_from_agent(
                    run_id, agent, prompt, num_agents=num_agents, max_parallel=max_parallel,
                    config_overrides=config_overrides, confirm_large_run=confirm_large_run,
                    submission_command=submission_command,
                )
        except RunOperationBusyError as exc:
            raise PluginRunPendingError(str(exc)) from exc

    def _continue_from_agent(
        self,
        run_id: str,
        agent: int,
        prompt: str,
        num_agents: int | None = None,
        max_parallel: int | None = None,
        config_overrides: Optional[Dict[str, Any]] = None,
        confirm_large_run: bool = False,
        submission_command: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        prompt = prompt.strip()
        if not prompt:
            raise PluginRunError("Prompt must not be empty")
        with self._lock:
            run = self._require_run_locked(run_id)
            if not bool(run.config.get("sync_back", True)):
                raise PluginRunError(
                    "Cannot continue from an Agent when sync-back is disabled"
                )
            result = run.results.get(int(agent))
            if not isinstance(result, dict) or result.get("status") != "success":
                raise PluginRunError(
                    f"AGENT-{int(agent):03d} has not finished successfully"
                )
            if (run.finalizing_agent is not None and run.status not in {"finalizing", "finalized"}
                    and not self._worker_active_locked(run)):
                raise PluginRunNotAppliedError(
                    run.error or "The previous result could not finish saving safely",
                    error_code="finalization_blocked",
                )
            if self._result_operation_pending_locked(run):
                saving_agent = run.finalizing_agent or run.finalized_agent
                if saving_agent is not None and saving_agent != int(agent):
                    raise PluginRunNotAppliedError(
                        "A different Agent is being saved for this conversation",
                        error_code="continuation_source_changed",
                    )
                raise PluginRunPendingError(
                    "Agent finalization is still running. The continuation can be retried after it finishes."
                )
            already_finalized = run.finalized_agent is not None
            resume_codex_home = None
            if already_finalized:
                if run.finalized_agent != int(agent):
                    raise PluginRunNotAppliedError(
                        f"PCR run {run_id} already finalized "
                        f"AGENT-{run.finalized_agent:03d}",
                        error_code="continuation_source_changed",
                    )
                if run.status == "finalizing" or (
                    run.worker_operation == "finalize" and self._worker_active_locked(run)
                ):
                    raise PluginRunPendingError(
                        "Agent finalization is still running. The continuation "
                        "can be retried after it finishes."
                    )
                if run.status != "finalized":
                    raise PluginRunNotAppliedError(
                        "Resolve the previous finalization before continuing",
                        error_code="finalization_blocked",
                        user_message="The previous result has not finished saving safely. Your message is retained.",
                    )
                promotion = (
                    run.session_promotion
                    if isinstance(run.session_promotion, dict)
                    else {}
                )
                session_id = str(promotion.get("session_id") or "").strip() or None
                if not run.synced_back or not session_id:
                    raise PluginRunNotAppliedError(
                        f"AGENT-{int(agent):03d} does not have a promoted Codex "
                        "session to continue", error_code="finalization_blocked",
                    )
                workspace = str(self._workspace_for_run(run))
            else:
                self._require_agent_workspace_for_action(
                    run,
                    int(agent),
                    str(result.get("workspace_dir") or "") or None,
                )
                if (
                    self._uses_persistent_worker(run)
                    and not self._completed_result_recovery_available_locked(run)
                ):
                    self._require_persistent_worker_locked(run)
                session_id = str(result.get("codex_thread_id") or "").strip() or None
                if session_id:
                    # This session is still private to the candidate until
                    # adoption; searching the user's Codex home cannot find it.
                    resume_codex_home = self._agent_meta_file(run, int(agent), "codex_home")
                workspace = run.workspace
            config = dict(run.config)
            overrides = dict(config_overrides or {})
            allowed_overrides = {
                "supports_agent_questions",
                "agent_specs",
                "max_parallel",
                "serial",
                "recommend_by",
                "model",
                "effort",
                "fast",
                "synthesis_agents",
                "synthesis_model",
                "synthesis_effort",
                "synthesis_fast",
                "follow_up_delay",
                "runs_dir",
                "codex_bin",
                "sync_back",
                "keep_workspaces",
                "subagents",
                "subagents_limit",
            }
            unknown = sorted(set(overrides).difference(allowed_overrides))
            if unknown:
                raise PluginRunError(
                    "Unsupported continuation settings: " + ", ".join(unknown)
                )
            for prefix in ("", "synthesis_"):
                if prefix + "fast" in overrides:
                    overrides.update(fast_fields(overrides[prefix + "fast"], prefix))
            config.update(overrides)
            target_agents = int(
                num_agents or config.get("num_agents") or DEFAULT_NUM_AGENTS
            )
            target_serial = bool(config.get("serial"))
            target_max_parallel = (
                1
                if target_serial
                else (
                    config.get("max_parallel")
                    if "max_parallel" in config
                    else max_parallel
                )
            )
            if max_parallel is not None and "max_parallel" not in overrides:
                target_max_parallel = max_parallel
            conversation_id = (
                run.conversation_id
                or str(run.config.get("resume_session_id") or "").strip()
                or session_id
                or run.run_id
            )
            turn_index = max(0, int(run.turn_index)) + 1
            source_prompt = run.prompt
        specs = normalize_agent_specs(config.get("agent_specs"))
        if specs:
            target_agents = sum(spec.count for spec in specs)
        (config["model"], config["effort"], config["synthesis_model"],
         config["synthesis_effort"], specs) = self._resolve_execution_choices(
            config.get("model"), config.get("effort"), read_fast(config),
            config.get("synthesis_model"), config.get("synthesis_effort"), read_fast(config, "synthesis_"),
            int(config.get("synthesis_agents") or 0), specs,
        )
        validation_config = dict(config)
        validation_config.update(
            {
                "num_agents": target_agents,
                "max_parallel": target_max_parallel,
                "serial": target_serial,
                "resume_session_id": session_id,
            }
        )
        validation_run = ManagedRun(
            run_id=f"{run_id}-continuation-validation",
            prompt=prompt,
            workspace=workspace,
            config=validation_config,
        )
        validation_context = _RunContext(
            cancel_event=threading.Event(),
            agent_cancel_events={},
        )
        try:
            validate_args(self._build_args(validation_run, validation_context))
        except SystemExit as exc:
            raise PluginRunError(str(exc)) from exc
        storage = self.estimate(
            workspace,
            target_agents,
            config.get("runs_dir"),
            session_id,
            int(config.get("synthesis_agents") or 0),
            resume_codex_home=resume_codex_home,
        )
        if storage["confirmation_required"] and not confirm_large_run:
            return {
                "status": "confirmation_required",
                "message": (
                    f"The continuation is estimated to use {storage['total']}. "
                    + (
                        "Confirm before starting it."
                        if already_finalized
                        else "Confirm before finalizing the current Agent and starting it."
                    )
                ),
                "storage": storage,
            }
        if already_finalized:
            with self._lock:
                current_run = self._require_run_locked(run_id)
                if (
                    current_run.status != "finalized"
                    or current_run.finalized_agent != int(agent)
                ):
                    raise PluginRunNotAppliedError(
                        "The finalized Agent changed before the continuation started",
                        error_code="continuation_source_changed",
                    )
                promotion = (
                    current_run.session_promotion
                    if isinstance(current_run.session_promotion, dict)
                    else {}
                )
                promoted_session = str(
                    promotion.get("session_id") or ""
                ).strip()
                if not current_run.synced_back or not promoted_session:
                    raise PluginRunNotAppliedError(
                        f"AGENT-{int(agent):03d} does not have a promoted Codex "
                        "session to continue", error_code="finalization_blocked",
                    )
        else:
            with self._lock:
                current_run = self._require_run_locked(run_id)
                current_run.config["keep_workspaces"] = bool(
                    config.get("keep_workspaces", False)
                )
                current_run.config["sync_back"] = bool(
                    config.get("sync_back", True)
                )
                current_run.updated_at = _utc_now()
                self._save_state_locked()
            finalized = self.accept_agent(run_id, int(agent))
            if finalized.get("status") != "finalized":
                raise PluginRunPendingError(
                    "Agent finalization is still running in its persistent worker. "
                    "The continuation can be retried after it finishes."
                )
            promotion = finalized.get("session_promotion") or {}
            promoted_session = str(promotion.get("session_id") or "").strip()
            if not promoted_session:
                promoted_session = session_id or ""
        started = self.start_run(
            prompt=prompt,
            workspace=workspace,
            num_agents=target_agents,
            agent_specs=[spec.to_dict() for spec in specs],
            max_parallel=target_max_parallel,
            serial=target_serial,
            recommend_by=str(config.get("recommend_by") or DEFAULT_RECOMMEND_BY),
            model=config.get("model"),
            effort=config.get("effort"),
            resume_session_id=promoted_session,
            runs_dir=config.get("runs_dir"),
            codex_bin=str(config.get("codex_bin") or "codex"),
            sync_back=bool(config.get("sync_back", True)),
            keep_workspaces=bool(config.get("keep_workspaces", False)),
            confirm_large_run=True,
            fast=read_fast(config),
            synthesis_agents=int(config.get("synthesis_agents") or 0),
            follow_up_delay=int(
                config.get("follow_up_delay")
                if config.get("follow_up_delay") is not None
                else DEFAULT_FOLLOW_UP_DELAY_SECONDS
            ),
            synthesis_model=config.get("synthesis_model"),
            synthesis_effort=config.get("synthesis_effort"),
            synthesis_fast=read_fast(config, "synthesis_"),
            subagents=bool(config.get("subagents", False)),
            subagents_limit=int(
                config.get("subagents_limit") or DEFAULT_SUBAGENTS_LIMIT
            ),
            conversation_id=conversation_id,
            continued_from_run_id=run_id,
            continued_from_agent=int(agent),
            turn_index=turn_index,
            submission_command=submission_command,
            **({"supports_agent_questions": True} if config.get("supports_agent_questions") is True else {}),
        )
        started["continued_from"] = {
            "run_id": run_id,
            "agent": int(agent),
            "session_id": promoted_session,
            "prompt": source_prompt,
        }
        return started

    def prompt_command_result(self, identity: Dict[str, str]) -> Dict[str, Any] | None:
        # Only committed business state proves acceptance. Do not refresh
        # events, wait for preparation, or treat an unsaved in-memory Run as proof.
        with self._state_store.locked():
            payload = self._state_store.load_payload()
        if payload is None:
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("runs"), list):
            raise PluginRunError("Prompt acceptance history is invalid")
        matches = [ManagedRun.from_dict(value) for value in payload["runs"]
                   if isinstance(value, dict) and isinstance(value.get("config"), dict)
                   and value["config"].get("submission_command") == identity]
        if not matches:
            return None
        if len(matches) != 1 or not RUN_ID_PATTERN.fullmatch(matches[0].run_id):
            raise PluginRunError("Prompt acceptance identity is ambiguous")
        run = matches[0]
        result: Dict[str, Any] = {"status": "started", "run_id": run.run_id}
        if run.continued_from_run_id:
            result["continued_from"] = {
                "run_id": run.continued_from_run_id,
                "agent": run.continued_from_agent,
                "session_id": run.config.get("resume_session_id"),
            }
        return result

    def can_retry_unstarted_continuation(self, run_id: str, agent: int) -> bool:
        with self._state_store.locked():
            payload = self._state_store.load_payload()
        if not isinstance(payload, dict) or not isinstance(payload.get("runs"), list):
            return False
        runs = [value for value in payload["runs"] if isinstance(value, dict)]
        sources = [value for value in runs if value.get("run_id") == run_id]
        if len(sources) != 1 or any(value.get("continued_from_run_id") == run_id for value in runs):
            return False
        source = sources[0]
        promotion = source.get("session_promotion") or {}
        return (source.get("status") == "finalized" and source.get("finalized_agent") == agent
                and source.get("synced_back") is True and isinstance(promotion, dict)
                and bool(str(promotion.get("session_id") or "").strip()))

    def health(self) -> Dict[str, Any]:
        with self._lock:
            self._sync_state_from_disk_locked()
            active_runs = [
                run.run_id
                for run in self._runs.values()
                if self._worker_active_locked(run)
            ]
            persistent_workers = [
                run.run_id
                for run in self._runs.values()
                if self._worker_available_locked(run)
            ]
            operation = next(iter(self._run_operations.items()), None)
            return {
                "ok": not self._closed,
                "state_dir": str(self.state_dir),
                "recorded_runs": len(self._runs),
                "active_run": active_runs[0] if active_runs else None,
                "active_runs": active_runs,
                "persistent_workers": persistent_workers,
                "active_operation": (
                    {"run_id": operation[0], "operation": operation[1]}
                    if operation is not None
                    else None
                ),
                "startup_warnings": list(self._startup_warnings),
                "detached_workers": self._detached_workers,
                "run_ttl_seconds": self.run_ttl_seconds,
                "retention_seconds": self.artifact_retention_seconds,
                "history_retained": self.retains_history,
                "storage_quota_bytes": self.storage_quota_bytes,
                "storage_quota_enforced": self.enforce_storage_quota,
                "reserved_storage_bytes": self._reserved_storage_locked(),
            }

    def close(self, wait_seconds: float = 10.0) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._cleanup_stop.set()
            reviews = list(self._reviews.values())
            contexts = list(self._contexts.items())
            detached_processes = list(self._worker_processes.values())
            self._worker_processes.clear()
            # Persistent run workers survive controller restarts.
            # Explicit discard, finalization, TTL, and retention own their lifecycle.
            for _run_id, context in contexts:
                if context.thread is not None and context.thread.is_alive():
                    context.cancel_event.set()
        deadline = dt.datetime.now().timestamp() + max(0.0, wait_seconds)
        for review in reviews:
            review.join(timeout=max(0.0, deadline - dt.datetime.now().timestamp()))
        cleanup_thread = self._cleanup_thread
        if cleanup_thread is not None:
            cleanup_thread.join(timeout=max(0.0, deadline - dt.datetime.now().timestamp()))
        for _run_id, context in contexts:
            thread = context.thread
            if thread is not None and thread.is_alive():
                remaining = max(0.0, deadline - dt.datetime.now().timestamp())
                thread.join(timeout=remaining)
        for process in detached_processes:
            if process.poll() is None:
                threading.Thread(
                    target=process.wait,
                    name=f"pcr-plugin-reaper-{process.pid}",
                    daemon=True,
                ).start()
            else:
                process.wait()
        with self._lock:
            self._finish_shutdown_locked()
        self._state_store.close()

    def __enter__(self) -> "PluginRunManager":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()



# -----------------------------------------------------------------------------
# Headless execution routing (Phase 2B)
# -----------------------------------------------------------------------------
# In-process validation and run execution go through the headless RunEngine.
# Every ``app`` entry point this module imported by name is rebound to an
# engine-backed drop-in with the same call shape and return type. Validation
# failures still raise ``SystemExit``, so existing error translation is
# unchanged. Names that are not the ``app`` functions (local helpers) are
# never touched.
def _install_run_engine_routing() -> Any:
    from . import app as _app_module
    from .engine import RunEngine

    engine = RunEngine()
    entry_points = {
        "validate_args": engine.legacy_validate_args,
        "run_once": engine.legacy_run_once,
        "run_additional_agents": engine.legacy_run_additional_agents,
        "run_synthesis_refresh": engine.legacy_run_synthesis_refresh,
    }
    module_globals = globals()
    for name, entry_point in entry_points.items():
        current = module_globals.get(name)
        if current is not None and current is getattr(_app_module, name, None):
            module_globals[name] = entry_point
    return engine


_RUN_ENGINE = _install_run_engine_routing()
