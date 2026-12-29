"""Read projections, run/agent summaries, diffs, resume history, and model options."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from ..app import copy_codex_support_entries, select_best_result
from ..codex_cli import format_fast_mode
from ..codex_model_cache import CodexModelCacheManager
from ..codex_models import CodexModelRegistry, FastSetting
from ..continuation_source import select_continuation_source
from ..conversation_state import _turn_phase
from ..models import AGENT_ROLE_CANDIDATE, AgentSpec, CodexHistoryEntry, normalize_agent_role
from ..native_history import history_rollout_path
from ..recommendation import MODEL_REVIEW
from ..run_statuses import TERMINAL_AGENT_STATUSES
from ..synthesis import normalize_synthesis_effort, normalize_synthesis_model
from ..visible_paths import (
    WorkspacePathMapping,
    WorkspaceReferenceState,
    rewrite_workspace_references,
    session_mapping_path,
)
from .answer_pages import DEFAULT_FINAL_MESSAGE_PAGE_BYTES
from .artifacts import ArtifactError
from .cache import file_fingerprint
from .constants import (
    ACTIVE_RUN_STATES,
    FINAL_RUN_STATES,
    MAX_EVENT_PAGE,
    MAX_EVENT_PAGE_BYTES,
    DEFAULT_EVENT_PAGE_BYTES,
    DEFAULT_RUN_LIST_PAGE_BYTES,
    MAX_RUN_LIST_PAGE_BYTES,
    MAX_DIFF_PAGE_CHARS,
    RESUME_COMPLETE_CACHE_SECONDS,
    RESUME_INCOMPLETE_CACHE_SECONDS,
)
from .errors import PluginRunError
from .history_pages import DEFAULT_HISTORY_PAGE_BYTES, HistorySource
from .lifecycle import (
    candidate_requests_accepting,
    locked_synthesis_config,
    pid_is_alive,
    read_json,
    worker_candidate_requests_path,
    worker_synthesis_config_path,
)
from .live_diff import live_diff_page
from .progress import RunProgressProjection
from .state import ManagedRun


def _rt() -> Any:
    return sys.modules["parallel_codex_runner_core.plugin_runtime"]


class PluginQueriesMixin:
    def _resume_lineage_locked(
        self,
        workspace: str,
        session_id: str,
    ) -> Optional[tuple[ManagedRun, int]]:
        normalized_session = str(session_id or "").strip()
        if not normalized_session:
            return None

        matches: list[ManagedRun] = []
        for candidate in self._runs.values():
            if candidate.workspace != workspace:
                continue
            if candidate.finalized_agent is None or not candidate.synced_back:
                continue
            promotion = (
                candidate.session_promotion
                if isinstance(candidate.session_promotion, dict)
                else {}
            )
            promoted_session = str(promotion.get("session_id") or "").strip()
            configured_session = str(
                candidate.config.get("resume_session_id") or ""
            ).strip()
            if normalized_session not in {promoted_session, configured_session}:
                continue
            matches.append(candidate)

        if not matches:
            return None
        matches.sort(key=lambda item: (item.created_at, item.run_id))
        return matches[-1], len(matches)

    def _progress_projection_locked(
        self, run: ManagedRun, *, needed: bool, refresh: bool,
    ) -> RunProgressProjection | None:
        projection = self._progress_cache.get(run.run_id)
        if projection is None and needed:
            projection = RunProgressProjection()
            self._progress_cache.put(run.run_id, projection)
        if projection is None:
            return None
        if refresh:
            projection.refresh(self._events, run.run_id, run.event_count, max_pages=1)
        # Keep the replay cursor, but do not present historical activity as live.
        return projection if projection.cursor >= run.event_count else None

    def _agent_summary_locked(
        self,
        run: ManagedRun,
        idx: int,
        *, refresh_progress: bool = True, include_questions: bool = True,
    ) -> Dict[str, Any]:
        result = run.results.get(idx) or {}
        token_value = result.get("reasoning_tokens", run.agent_tokens.get(idx))
        role = normalize_agent_role(
            result.get("role", run.agent_roles.get(idx))
        )
        status = str(
            result.get("status")
            or run.agent_statuses.get(idx)
            or "unknown"
        )
        workspace_available = self._agent_workspace_available_locked(run, idx)
        retry_workspace_available = workspace_available and bool(run.run_root) and (
            Path(run.run_root) / "meta" / f"agent_{idx:03d}" / "execution_recovery.json"
        ).is_file()
        worker_available = (
            not self._uses_persistent_worker(run)
            or self._worker_available_locked(run)
        )
        idle_expiry_recovery = self._idle_expiry_recovery_available_locked(run)
        candidate_mutations_available = (
            not self._worker_active_locked(run)
            or self._live_candidate_stage_accepting_locked(run)
        )
        retry_available = candidate_mutations_available and (
            not self._worker_active_locked(run)
            or (normalize_agent_role(result.get("role", run.agent_roles.get(idx))) == AGENT_ROLE_CANDIDATE
                and bool(read_json(worker_candidate_requests_path(self.state_dir, run.run_id)).get("retained_retry")))
        )
        run_open = run.finalized_agent is None and run.status not in FINAL_RUN_STATES
        can_accept = (
            status == "success"
            and run_open
            and idx not in run.stale_synthesis_agents
            and workspace_available
            and (worker_available or self._completed_result_recovery_available_locked(run))
        )
        promoted_session = ""
        if isinstance(run.session_promotion, dict):
            promoted_session = str(
                run.session_promotion.get("session_id") or ""
            ).strip()
        can_continue_finalized = (
            status == "success"
            and run.status == "finalized"
            and idx == run.finalized_agent
            and bool(run.synced_back)
            and bool(promoted_session)
            and Path(run.workspace).expanduser().is_dir()
        )
        # Completed results already carry the authoritative measured duration.
        # Only running or incomplete summaries need the event-derived clock.
        timing = self._progress_projection_locked(
            run,
            needed=status not in TERMINAL_AGENT_STATUSES or result.get("seconds") is None,
            refresh=refresh_progress,
        )
        started_at = timing.started.get(idx) if timing is not None else None
        finished_at = timing.finished.get(idx) if timing is not None else None
        if status in {"queued", "copying", "starting", "resuming", "submitting"}:
            started_at = finished_at = None
        activity = timing.activities[idx].snapshot() if timing is not None and idx in timing.activities else None
        if activity is not None and status in TERMINAL_AGENT_STATUSES:
            activity.update(state="finished", wait_until=None, active_operation_count=0)
        questions = self._questions_if_present(run, idx) if include_questions else None
        return {
            "agent": idx,
            "pending_question_count": questions.pending_count() if questions is not None and not self._question_stopped_locked(run, idx) else 0,
            "blocking_question_count": questions.blocking_count() if questions is not None and not self._question_stopped_locked(run, idx) else 0,
            "name": f"AGENT-{idx:03d}",
            "role": role,
            "status": status,
            "seconds": result.get("seconds"),
            "phase": timing.phases.get(idx) if timing is not None else None,
            "activity": activity,
            "phase_timings": result.get("phase_timings") or (timing.phase_timings.get(idx, {}) if timing is not None else {}),
            "started_at": started_at,
            "finished_at": finished_at,
            "reasoning_tokens": token_value,
            "reasoning_token_counts": result.get("reasoning_token_counts")
            or (timing.token_counts.get(idx, {}) if timing is not None else {}),
            "codex_thread_id": result.get("codex_thread_id"),
            "error": result.get("error"),
            "rejected": idx in set(run.rejected_agents),
            "stale": idx in set(run.stale_synthesis_agents),
            "recommended": idx == run.recommended_agent,
            "finalized": idx == run.finalized_agent,
            "workspace_available": workspace_available,
            "can_accept": can_accept,
            "can_continue": (
                can_accept or can_continue_finalized
            ) and bool(run.config.get("sync_back", True)),
            "workspace_dir": str(result.get("workspace_dir") or "").strip() or None,
            "idle_expiry_recovery": idle_expiry_recovery,
            "can_retry": (
                status
                in {"failed", "error", "interrupted"}
                and run_open
                and retry_workspace_available
                and worker_available
                and retry_available
            ),
        }

    @staticmethod
    def _run_root_available_locked(run: ManagedRun) -> bool:
        if not run.run_root:
            return False
        root = Path(run.run_root).expanduser()
        return not root.is_symlink() and root.is_dir()

    def _workspaces_root_available_locked(self, run: ManagedRun) -> bool:
        if run.workspaces_deleted or not self._run_root_available_locked(run):
            return False
        root = Path(run.run_root).expanduser() / "workspaces"
        return not root.is_symlink() and root.is_dir()

    def _agent_workspace_available_locked(self, run: ManagedRun, idx: int) -> bool:
        if not self._workspaces_root_available_locked(run):
            return False
        result = run.results.get(idx) or {}
        recorded = str(result.get("workspace_dir") or "").strip()
        candidate = (
            Path(recorded).expanduser()
            if recorded
            else Path(run.run_root).expanduser() / "workspaces" / f"agent_{idx:03d}"
        )
        return not candidate.is_symlink() and candidate.is_dir()

    def _accepted_workspace_mapping_locked(
        self,
        run: ManagedRun,
        *,
        agent: int | None = None,
    ) -> WorkspacePathMapping | None:
        finalized = run.finalized_agent
        if (
            not run.synced_back
            or finalized is None
            or (agent is not None and finalized != agent)
        ):
            return None
        result = run.results.get(finalized) or {}
        recorded = str(result.get("workspace_dir") or "").strip()
        if recorded:
            source = Path(recorded).expanduser()
        elif run.run_root:
            source = (
                Path(run.run_root).expanduser()
                / "workspaces"
                / f"agent_{finalized:03d}"
            )
        else:
            return None
        target = Path(run.workspace).expanduser()
        mapping = WorkspacePathMapping.create(source, target)
        return mapping if mapping.target_root.is_dir() else None

    def _workspace_path_mappings_locked(
        self,
        workspace: Path,
    ) -> tuple[WorkspacePathMapping, ...]:
        target = WorkspacePathMapping.create(workspace, workspace).target_root
        mappings: list[WorkspacePathMapping] = []
        seen_sources: set[Path] = set()
        for run in sorted(
            self._runs.values(),
            key=lambda item: item.updated_at,
            reverse=True,
        ):
            if WorkspacePathMapping.create(run.workspace, run.workspace).target_root != target:
                continue
            mapping = self._accepted_workspace_mapping_locked(run)
            if mapping is None or mapping.source_root in seen_sources:
                continue
            seen_sources.add(mapping.source_root)
            mappings.append(mapping)
        return tuple(mappings)

    def rewrite_agent_visible_text(
        self,
        run_id: str,
        agent: int,
        text: str,
    ) -> str:
        return self.rewrite_agent_visible_texts(run_id, agent, [text])[0]

    def rewrite_agent_visible_texts(
        self,
        run_id: str,
        agent: int,
        texts: Sequence[str],
    ) -> list[str]:
        with self._lock:
            run = self._require_run_locked(run_id, refresh_events=False)
            mapping = self._accepted_workspace_mapping_locked(run, agent=int(agent))
        mappings = (mapping,) if mapping is not None else ()
        return [rewrite_workspace_references(text, mappings) for text in texts]

    def _live_candidate_stage_accepting_locked(self, run: ManagedRun) -> bool:
        return bool(
            self._detached_workers
            and self._worker_active_locked(run)
            and run.worker_operation == "initial"
            and candidate_requests_accepting(
                worker_candidate_requests_path(self.state_dir, run.run_id)
            )
        )

    def _synthesis_settings_mutable_locked(self, run: ManagedRun) -> bool:
        if run.config.get("workspace_mode") == "source":
            return False
        if not (
            self._detached_workers
            and self._worker_active_locked(run)
            and run.worker_operation == "initial"
            and self._worker_available_locked(run)
        ):
            return False
        path = worker_synthesis_config_path(self.state_dir, run.run_id)
        with locked_synthesis_config(path):
            return path.is_file() and not bool(read_json(path).get("locked"))

    def _run_summary_locked(self, run: ManagedRun, *, refresh_progress: bool = True,
                            include_questions: bool = True) -> Dict[str, Any]:
        indices = sorted(
            set(run.agent_statuses)
            | set(run.results)
            | set(run.agent_tokens)
        )
        artifacts_available = self._run_root_available_locked(run)
        workspaces_available = self._workspaces_root_available_locked(run)
        worker_available = self._worker_available_locked(run)
        idle_expiry_recovery = self._idle_expiry_recovery_available_locked(run)
        worker_active = self._worker_active_locked(run)
        candidate_mutations_available = (
            not worker_active or self._live_candidate_stage_accepting_locked(run)
        )
        can_add_agents = (
            run.finalized_agent is None
            and run.config.get("workspace_mode") != "source"
            and run.status not in (FINAL_RUN_STATES | {"finalizing", "expired"})
            and workspaces_available
            and candidate_mutations_available
            and (
                not self._uses_persistent_worker(run)
                or worker_available
            )
        )
        can_update_synthesis = self._synthesis_settings_mutable_locked(run)
        promotion = run.session_promotion if isinstance(run.session_promotion, dict) else {}
        conversation_id = (
            run.conversation_id
            or str(run.config.get("resume_session_id") or "").strip()
            or str(promotion.get("session_id") or "").strip()
            or run.run_id
        )
        timing = self._progress_projection_locked(
            run,
            needed=any(
                str((run.results.get(idx) or {}).get("status") or run.agent_statuses.get(idx))
                not in TERMINAL_AGENT_STATUSES
                or (run.results.get(idx) or {}).get("seconds") is None
                for idx in indices
            ),
            refresh=refresh_progress,
        )
        agents = [self._agent_summary_locked(run, idx, refresh_progress=False,
                                             include_questions=include_questions) for idx in indices]
        # An automatic follow-up uses the published verdict. While it is pending
        # or unavailable, the ordinary eligible-source rule still permits a
        # timely follow-up. It does not mark that source as recommended.
        # Keep the existing continuation policy for opt-in legacy strategies.
        by = MODEL_REVIEW if _rt()._run_recommend_by(run) == MODEL_REVIEW else "reasoning_tokens"
        continuation_source = select_continuation_source(
            finalized_agent=run.finalized_agent,
            selected_agent=None,
            manual_selected_agent=None,
            recommended_agent=run.recommended_agent,
            agents=agents,
            recommend_by=by,
            select_best_fn=(None if by == MODEL_REVIEW else
                            lambda ids, strategy: self._best_continuation_locked(run, ids, strategy)),
        )
        continuation_agent = (continuation_source["agent"] if by == MODEL_REVIEW
                              or continuation_source["reason"] == "recommended" else None)
        try:
            phase_value = _turn_phase({"status": run.status}, agents)
            turn_phase = str(getattr(phase_value, "value", phase_value) or "") or None
        except Exception:  # pragma: no cover - projection must never break summaries
            turn_phase = None
        return {
            "run_id": run.run_id,
            "status": run.status,
            "workspace": run.workspace,
            "prompt": run.prompt,
            "turn_id": run.turn_id or f"turn-{run.run_id}",
            "conversation_id": conversation_id,
            "continued_from_run_id": run.continued_from_run_id or None,
            "continued_from_agent": run.continued_from_agent,
            "turn_index": max(0, int(run.turn_index)),
            "created_at": run.created_at,
            "updated_at": run.updated_at,
            "run_root": run.run_root or None,
            "config": dict(run.config),
            "recommended_agent": run.recommended_agent,
            "recommendation": dict(run.recommendation) if run.recommendation else None,
            "continuation_agent": continuation_agent,
            "continuation_source": continuation_source,
            "turn_phase": turn_phase,
            "finalized_agent": run.finalized_agent,
            "finalizing_agent": run.finalizing_agent,
            "synced_back": run.synced_back,
            "workspaces_deleted": run.workspaces_deleted,
            "codex_homes_deleted": run.codex_homes_deleted,
            "cleanup_pending": run.cleanup_pending,
            "cleanup_error": run.cleanup_error or None,
            "artifacts_available": artifacts_available,
            "candidate_workspaces_available": workspaces_available,
            "can_add_agents": can_add_agents,
            "can_update_synthesis": can_update_synthesis,
            "worker_active": worker_active,
            "worker_available": worker_available,
            "idle_expiry_recovery": idle_expiry_recovery,
            "worker_pid": run.worker_pid,
            "worker_state": run.worker_state or None,
            "worker_operation": run.worker_operation or None,
            "worker_deadline": run.worker_deadline or None,
            "worker_error": run.worker_error or None,
            "session_promotion": run.session_promotion,
            "error": run.error or None,
            "event_count": run.event_count,
            "completion_reason": run.completion_reason or None,
            "agents": agents,
            "phase": timing.run_phase if timing is not None else "",
            "phase_timings": dict(timing.run_phase_timings) if timing is not None else {},
        }

    def _best_continuation_locked(
        self, run: ManagedRun, ids: Sequence[int], recommend_by: str
    ) -> int | None:
        """Return the best automatic continuation by the run's own strategy."""

        pool = set(ids)
        best = select_best_result(
            [candidate for candidate in self._recommendation_candidates_locked(run)
             if candidate.idx in pool],
            recommend_by,
            warn_missing_tokens=False,
        )
        return best.idx if best is not None else None

    def _run_overview_locked(self, run: ManagedRun) -> Dict[str, Any]:
        """Return only the lifecycle counts needed by a Workspace list."""
        indices = sorted(
            set(run.agent_statuses)
            | set(run.results)
            | set(run.agent_tokens)
        )
        statuses = [
            str(
                (run.results.get(idx) or {}).get("status")
                or run.agent_statuses.get(idx)
                or "unknown"
            ).strip().lower()
            for idx in indices
        ]
        return {
            "run_id": run.run_id,
            "status": run.status,
            "worker_active": self._worker_active_locked(run),
            "agents_total": len(statuses),
            "agents_finished": sum(
                status in TERMINAL_AGENT_STATUSES for status in statuses
            ),
            "agents_failed": sum(
                status in TERMINAL_AGENT_STATUSES and status != "success"
                for status in statuses
            ),
        }

    def get_run(
        self,
        run_id: str,
        include_events: bool = False,
        cursor: int = 0,
        event_limit: int = 50,
        event_max_bytes: int = DEFAULT_EVENT_PAGE_BYTES,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        self._reconcile_read_events(run_id)
        reconciled = time.monotonic()
        self._refresh_read_progress(run_id)
        projected = time.monotonic()
        with self._lock:
            run = self._require_run_locked(run_id, refresh_events=False)
            result = self._run_summary_locked(run, refresh_progress=False, include_questions=False)
        summarized = time.monotonic()
        self._populate_question_metadata(run_id, result["agents"])
        finished = time.monotonic()
        if finished - started >= 1:
            logging.getLogger(__name__).warning(
                "Slow run read: reconcile=%.3fs activity=%.3fs summary=%.3fs questions=%.3fs run=%s",
                reconciled - started, projected - reconciled, summarized - projected,
                finished - summarized, run_id,
            )
        if include_events:
            result["event_page"] = self.get_events(
                run_id,
                cursor=cursor,
                limit=event_limit,
                max_bytes=event_max_bytes,
            )
        return result

    def list_runs(
        self,
        limit: int = 20,
        cursor: str = "",
        max_bytes: int = DEFAULT_RUN_LIST_PAGE_BYTES,
        workspace: str = "",
    ) -> Dict[str, Any]:
        limit = min(max(1, int(limit)), 100)
        max_bytes = min(max(4 * 1024, int(max_bytes)), MAX_RUN_LIST_PAGE_BYTES)
        boundary = _rt()._parse_run_cursor(cursor) if cursor else None
        with self._lock:
            self._sync_state_from_disk_locked()
            values = sorted(
                self._runs.values(),
                key=lambda run: (run.created_at, run.run_id),
                reverse=True,
            )
            if workspace:
                workspace_path = str(Path(workspace).expanduser().resolve())
                values = [run for run in values if run.workspace == workspace_path]
            total = len(values)
            if boundary is not None:
                values = [
                    run
                    for run in values
                    if (run.created_at, run.run_id) < boundary
                ]
            # Listing a page is not a request to replay every other workspace.
            remaining = len(values)
            page_ids = [run.run_id for run in values[:limit]]
        for run_id in page_ids:
            self._reconcile_read_events(run_id)
            self._refresh_read_progress(run_id)
        self._run_maintenance(page_ids, refresh_events=False)
        with self._lock:
            # Expiry can remove a page; retain the next untouched records so a
            # caller never receives has_more with an empty continuation cursor.
            values = [self._runs[run.run_id] for run in values if run.run_id in self._runs]
            removed = remaining - len(values)
            total -= removed
            remaining -= removed
            candidates = [self._run_summary_locked(run, refresh_progress=False, include_questions=False)
                          for run in values[:limit]]
        summaries: list[Dict[str, Any]] = []
        serialized_bytes = 2
        oversized_run = False
        for summary in candidates:
            self._populate_question_metadata(summary["run_id"], summary["agents"])
            encoded_size = len(json.dumps(summary, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            separator = 1 if summaries else 0
            if summaries and serialized_bytes + separator + encoded_size > max_bytes:
                break
            if not summaries and serialized_bytes + encoded_size > max_bytes:
                oversized_run = True
            summaries.append(summary)
            serialized_bytes += separator + encoded_size
        has_more = len(summaries) < remaining
        next_cursor = ""
        if has_more and summaries:
            last = summaries[-1]
            next_cursor = _rt()._run_cursor(str(last.get("created_at") or ""), str(last.get("run_id") or ""))
        return {
            "runs": summaries,
            "total": total,
            "cursor": cursor,
            "next_cursor": next_cursor,
            "has_more": has_more,
            "serialized_bytes": serialized_bytes,
            "byte_limit": max_bytes,
            "oversized_run": oversized_run,
        }

    def get_run_overviews(self, run_ids: Sequence[str]) -> Dict[str, Any]:
        started = time.monotonic()
        normalized = tuple(dict.fromkeys(str(run_id).strip() for run_id in run_ids))
        normalized = tuple(run_id for run_id in normalized if run_id)
        with self._lock:
            self._sync_state_from_disk_locked()
        synced = time.monotonic()
        for run_id in normalized:
            run_started, cpu_started = time.monotonic(), time.thread_time()
            self._reconcile_read_events(run_id)
            elapsed = time.monotonic() - run_started
            if elapsed >= 1:
                logging.getLogger(__name__).warning(
                    "Slow overview event reconciliation: wall=%.3fs thread_cpu=%.3fs run=%s",
                    elapsed, time.thread_time() - cpu_started, run_id,
                )
        reconciled = time.monotonic()
        self._run_maintenance(normalized, refresh_events=False)
        with self._lock:
            result = {
                "runs": [
                    self._run_overview_locked(self._runs[run_id])
                    for run_id in normalized
                    if run_id in self._runs
                ],
                "requested": len(normalized),
            }
        finished = time.monotonic()
        if finished - started >= 1:
            logging.getLogger(__name__).warning(
                "Slow overview read: sync=%.3fs events=%.3fs maintenance=%.3fs runs=%d",
                synced - started, reconciled - synced, finished - reconciled, len(normalized),
            )
        return result

    def completion_snapshot(self) -> list[Dict[str, Any]]:
        """Return the lightweight lifecycle state used by background notifiers."""

        with self._lock:
            self._sync_state_from_disk_locked()
            run_ids = list(self._runs)
        # Use the existing lifecycle monitor, yielding the manager between runs.
        # Command admission still reconciles its own target before mutation.
        pending_reconciliation: set[str] = set()
        for run_id in run_ids:
            with self._lock:
                run = self._runs.get(run_id)
                needs_events = run is not None and (
                    run.status in ACTIVE_RUN_STATES | {"finalizing"} or run.worker_pid)
            if needs_events and not self._reconcile_read_events(run_id, max_pages=1):
                pending_reconciliation.add(run_id)
                continue
            self._run_maintenance([run_id], refresh_events=False)
        with self._lock:
            records: list[Dict[str, Any]] = []
            for run in self._runs.values():
                statuses = [
                    str(status or "").strip().lower()
                    for status in run.agent_statuses.values()
                ]
                working = run.run_id in pending_reconciliation or (
                    self._worker_active_locked(run)
                    and run.worker_operation not in {"finalize", "discard"}
                ) or run.status in {
                    "preparing",
                    "running",
                    "stopping",
                }
                records.append(
                    {
                        "run_id": run.run_id,
                        "workspace_name": Path(run.workspace).name or run.workspace,
                        "status": run.status,
                        "completion_reason": run.completion_reason or None,
                        "finalized_agent": run.finalized_agent,
                        "finalizing_agent": run.finalizing_agent,
                        "worker_operation": run.worker_operation,
                        "updated_at": run.updated_at,
                        "working": working,
                        "all_agents_terminal": run.run_id not in pending_reconciliation and bool(statuses)
                        and all(
                            status in TERMINAL_AGENT_STATUSES
                            for status in statuses
                        ),
                    }
                )
            return records

    def get_events(
        self,
        run_id: str,
        cursor: int = 0,
        limit: int = 100,
        agent: Optional[int] = None,
        max_bytes: int = DEFAULT_EVENT_PAGE_BYTES,
        transcript_kinds: set[str] | None = None,
    ) -> Dict[str, Any]:
        cursor = max(0, int(cursor))
        limit = min(max(1, int(limit)), MAX_EVENT_PAGE)
        max_bytes = min(max(4 * 1024, int(max_bytes)), MAX_EVENT_PAGE_BYTES)
        with self._lock:
            self._sync_state_from_disk_locked()
            if run_id not in self._runs:
                raise PluginRunError(f"Unknown PCR run: {run_id}")
        try:
            return self._events.read(
                run_id,
                cursor=cursor,
                limit=limit,
                agent=agent,
                max_bytes=max_bytes,
                transcript_kinds=transcript_kinds,
            )
        except OSError as exc:
            raise PluginRunError(f"Cannot read PCR events: {exc}") from exc

    def get_operation_details(
        self, run_id: str, agent: int, event_id: int,
        *, cursor: int = 0, max_bytes: int = 32 * 1024,
    ) -> Dict[str, Any]:
        page = self.get_events(run_id, cursor=event_id, limit=1)
        events = page.get("events", [])
        if not events or events[0].get("event_id") != event_id or events[0].get("idx") != agent:
            raise PluginRunError("The operation does not belong to this Agent.")

        def resolve(name: str) -> Path:
            with self._lock:
                run = self._require_run_locked(run_id, refresh_events=False)
                if agent not in run.agent_statuses and agent not in run.results:
                    raise PluginRunError("The operation Agent is unavailable.")
                return self._agent_meta_file(run, agent, name)

        return self._operation_pages.read(events[0], resolve, cursor=cursor, max_bytes=max_bytes)

    def search_conversation_text(self, *, query: str, workspace: str, cursor: str = "") -> dict[str, Any]:
        from ..conversation_search import matching_excerpt, search_file

        query = query.strip()
        if not query or len(query) > 200:
            raise ValueError("Search text must contain 1 to 200 characters")
        page = self.list_runs(limit=10, cursor=cursor, workspace=workspace)
        matches = []
        for summary in page.get("runs", []):
            run_id = str(summary["run_id"])
            excerpt = matching_excerpt(str(summary.get("prompt") or ""), query)
            matched_agent = None
            if excerpt is None:
                with self._lock:
                    run = self._require_run_locked(run_id)
                    paths = []
                    for agent in sorted(set(run.results) | set(run.agent_statuses)):
                        try:
                            paths.append((agent, self._agent_meta_file(run, agent, "final_message.md")))
                        except PluginRunError:
                            continue
                for agent, path in paths:
                    excerpt = search_file(path, query)
                    if excerpt is not None:
                        matched_agent = agent
                        break
            if excerpt is not None:
                matches.append({"run_id": run_id, "agent": matched_agent, "excerpt": excerpt})
        return {"matches": matches, "next_cursor": page.get("next_cursor", ""),
                "has_more": bool(page.get("has_more")), "query": query}

    def get_agent(
        self,
        run_id: str,
        agent: int,
        include_diff: bool = False,
        include_events: bool = True,
        include_final_message: bool = True,
        include_final_message_page: bool = False,
        cursor: int = 0,
        event_limit: int = 100,
        event_max_bytes: int = DEFAULT_EVENT_PAGE_BYTES,
        final_message_cursor: int = 0,
        final_message_max_bytes: int = DEFAULT_FINAL_MESSAGE_PAGE_BYTES,
        transcript_kinds: set[str] | None = None,
    ) -> Dict[str, Any]:
        agent = int(agent)
        started = time.monotonic()
        self._reconcile_read_events(run_id)
        reconciled = time.monotonic()
        self._refresh_read_progress(run_id)
        projected = time.monotonic()
        with self._lock:
            run = self._require_run_locked(run_id, refresh_events=False)
            if agent not in run.agent_statuses and agent not in run.results:
                raise PluginRunError(
                    f"AGENT-{agent:03d} does not belong to {run_id}"
                )
            result_data = dict(run.results.get(agent) or {})
            response = self._agent_summary_locked(run, agent, refresh_progress=False, include_questions=False)
            response["run_id"] = run_id
            response["stdout_tail"] = result_data.get("stdout_tail") or ""
            response["stderr_tail"] = result_data.get("stderr_tail") or ""
            response["workspace_dir"] = None
            response["stdout_log"] = None
            response["stderr_log"] = None
            final_message_path = None
            artifact_errors: list[str] = []
            visible_mapping = self._accepted_workspace_mapping_locked(
                run,
                agent=agent,
            )

            if response["workspace_available"]:
                try:
                    candidate = self._agent_workspace_for_run(
                        run,
                        agent,
                        result_data.get("workspace_dir"),
                    )
                    response["workspace_dir"] = str(candidate)
                except PluginRunError:
                    response["workspace_available"] = False
                    response["can_accept"] = False
                    response["can_continue"] = False
                    artifact_errors.append(
                        "The saved Agent workspace could not be verified."
                    )

            if self._run_root_available_locked(run):
                try:
                    stdout_log = self._agent_meta_file(run, agent, "stdout.log")
                    stderr_log = self._agent_meta_file(run, agent, "stderr.log")
                    final_message_path = self._agent_meta_file(
                        run, agent, "final_message.md"
                    )
                    response["stdout_log"] = (
                        str(stdout_log) if stdout_log.is_file() else None
                    )
                    response["stderr_log"] = (
                        str(stderr_log) if stderr_log.is_file() else None
                    )
                except PluginRunError:
                    artifact_errors.append(
                        "The saved Agent output could not be verified."
                    )
        summarized = time.monotonic()
        self._populate_question_metadata(run_id, [response], include_requests=True)
        questioned = time.monotonic()
        if include_final_message:
            final_message = ""
            if final_message_path is not None and final_message_path.is_file():
                try:
                    final_message = final_message_path.read_text(
                        encoding="utf-8"
                    ).strip()
                except OSError:
                    final_message = ""
            final_message = rewrite_workspace_references(
                final_message,
                (visible_mapping,) if visible_mapping is not None else (),
            )
            response["final_message"] = final_message
        else:
            response["final_message"] = ""
        if include_final_message_page:
            response["final_message_page"] = self._answer_pages.read(
                final_message_path,
                cursor=final_message_cursor,
                max_bytes=final_message_max_bytes,
                mapping=visible_mapping,
            )
        response["artifact_error"] = " ".join(dict.fromkeys(artifact_errors)) or None
        artifacts_read = time.monotonic()
        if include_events:
            response["event_page"] = self.get_events(
                run_id,
                cursor=cursor,
                limit=event_limit,
                agent=agent,
                max_bytes=event_max_bytes,
                transcript_kinds=transcript_kinds,
            )
        events_read = time.monotonic()
        if include_diff:
            if response["artifact_error"]:
                response["diff"] = None
                response["diff_error"] = response["artifact_error"]
            else:
                try:
                    page = self.get_diff(
                        run_id,
                        agent,
                        cursor=0,
                        limit=MAX_DIFF_PAGE_CHARS,
                    )
                    response["diff"] = page["text"]
                    response["diff_next_cursor"] = page["next_cursor"]
                    response["diff_has_more"] = page["has_more"]
                    response["diff_error"] = None
                except (OSError, PluginRunError) as exc:
                    response["diff"] = None
                    response["diff_error"] = str(exc)
        finished = time.monotonic()
        if finished - started >= 1:
            logging.getLogger(__name__).warning(
                "Slow Agent read: reconcile=%.3fs activity=%.3fs summary=%.3fs questions=%.3fs "
                "artifacts=%.3fs events=%.3fs diff=%.3fs run=%s agent=%d cursor=%d",
                reconciled - started, projected - reconciled, summarized - projected,
                questioned - summarized, artifacts_read - questioned, events_read - artifacts_read,
                finished - events_read, run_id, agent, cursor,
            )
        return response

    def get_diff(
        self,
        run_id: str,
        agent: int,
        cursor: int = 0,
        limit: int = 20_000,
        full_context: bool = False,
        snapshot_id: str = "",
    ) -> Dict[str, Any]:
        agent = int(agent)
        cursor = max(0, int(cursor))
        limit = min(max(1, int(limit)), MAX_DIFF_PAGE_CHARS)
        self._reconcile_read_events(run_id)
        with self._lock:
            run = self._require_run_locked(run_id, refresh_events=False)
            if agent not in run.agent_statuses and agent not in run.results:
                raise PluginRunError(
                    f"AGENT-{agent:03d} does not belong to {run_id}"
                )
            result_data = dict(run.results.get(agent) or {})
            live = not result_data or run.agent_statuses.get(agent) in {"pending", "running", "starting"}
            captured = deepcopy(run)
        if live or snapshot_id:
            try:
                identifier, data = self._live_diffs.read(
                    (run_id, agent, full_context), snapshot_id,
                    lambda: self._artifacts.live_diff(captured, agent, full_context=full_context),
                )
            except (ArtifactError, OSError) as exc:
                raise PluginRunError(str(exc)) from exc
            text, next_cursor = live_diff_page(data, cursor, limit)
            return {"run_id": run_id, "agent": agent, "cursor": min(cursor, len(data)),
                    "next_cursor": next_cursor, "has_more": next_cursor < len(data),
                    "total_chars": len(data), "cursor_unit": "utf8_bytes", "full_context": full_context,
                    "snapshot_id": identifier, "live": True, "text": text}
        try:
            path = self._artifacts.persist_diff(
                captured,
                agent,
                result_data.get("workspace_dir"),
                full_context=full_context,
            )
        except ArtifactError as exc:
            raise PluginRunError(str(exc)) from exc
        total = path.stat().st_size
        cursor = min(cursor, total)
        with path.open("rb") as handle:
            handle.seek(cursor)
            raw = handle.read(limit)
            while raw:
                try:
                    text = raw.decode("utf-8")
                    break
                except UnicodeDecodeError as exc:
                    if exc.reason != "unexpected end of data" or len(raw) >= limit + 4:
                        text = raw.decode("utf-8", errors="replace")
                        break
                    extra = handle.read(1)
                    if not extra:
                        text = raw.decode("utf-8", errors="replace")
                        break
                    raw += extra
            else:
                text = ""
            next_cursor = handle.tell()
        return {
            "run_id": run_id,
            "agent": agent,
            "cursor": cursor,
            "next_cursor": next_cursor,
            "has_more": next_cursor < total,
            "total_chars": total,
            "cursor_unit": "utf8_bytes",
            "full_context": path.name.endswith(".full.patch"),
            "persisted_path": str(path),
            "text": text,
        }

    def get_file_preview(self, run_id: str, agent: int, path: str, **page: Any) -> Dict[str, Any]:
        self._reconcile_read_events(run_id)
        with self._lock:
            run = self._require_run_locked(run_id, refresh_events=False)
            if agent not in run.agent_statuses and agent not in run.results:
                raise PluginRunError(f"AGENT-{agent:03d} does not belong to {run_id}")
            result = dict(run.results.get(agent) or {})
            live = not result or run.agent_statuses.get(agent) in {
                "pending", "copying", "queued", "starting", "resuming", "submitting",
                "waiting_for_output", "waiting_for_models", "running", "stopping",
            }
            captured = deepcopy(run)
        try:
            return self._artifacts.file_preview(captured, agent, path, live=live,
                                               recorded_path=result.get("workspace_dir"), **page)
        except (ArtifactError, OSError, ValueError) as exc:
            raise PluginRunError(str(exc)) from exc

    def _resume_sessions_cached(
        self,
        source: Path,
        include_non_interactive: bool,
    ) -> list[Any]:
        codex_home = _rt().get_codex_home()
        sessions_root = codex_home / "sessions"
        try:
            sessions_stamp = sessions_root.stat().st_mtime_ns
        except OSError:
            sessions_stamp = 0
        cache_key = (
            "sessions",
            str(source),
            bool(include_non_interactive),
        )
        stamp = file_fingerprint(codex_home / "state_5.sqlite"), sessions_stamp
        key = (*cache_key, stamp)
        with self._resume_condition:
            while True:
                cached = self._resume_session_cache.get(cache_key)
                if cached is not None and cached[0] == stamp and cached[1] > time.monotonic():
                    return list(cached[2])
                if key not in self._resume_inflight:
                    self._resume_inflight.add(key)
                    break
                self._resume_condition.wait()

        try:
            discovered = _rt().list_resume_sessions(
                source,
                include_non_interactive=include_non_interactive,
            )
            sessions = list(discovered)
            ttl = (
                RESUME_COMPLETE_CACHE_SECONDS
                if bool(getattr(discovered, "complete", True))
                else RESUME_INCOMPLETE_CACHE_SECONDS
            )
            with self._resume_condition:
                # Registry generations replace their own entry. Frequent native
                # registry writes must not evict expensive conversation bodies.
                self._resume_session_cache.put(
                    cache_key,
                    (stamp, time.monotonic() + ttl, sessions),
                )
            return list(sessions)
        finally:
            with self._resume_condition:
                self._resume_inflight.discard(key)
                self._resume_condition.notify_all()

    def resume_sessions(
        self,
        workspace: str = "",
        include_non_interactive: bool = False,
        limit: int = 20,
    ) -> Dict[str, Any]:
        source = self._resolve_workspace(workspace, for_history=True)
        limit = min(max(1, int(limit)), 100)
        sessions = self._resume_sessions_cached(source, include_non_interactive)
        return {
            "workspace": str(source),
            "sessions": [
                asdict(session) for session in sessions[:limit]
            ],
            "total": len(sessions),
        }

    def resume_history(
        self,
        workspace: str,
        session_id: str,
        cursor: int = 0,
        limit: int = 50,
        max_bytes: int = DEFAULT_HISTORY_PAGE_BYTES,
        conversation_items_only: bool = False,
    ) -> Dict[str, Any]:
        source = self._resolve_workspace(workspace, for_history=True)
        with self._lock:
            self._sync_state_from_disk_locked()
            path_mappings = self._workspace_path_mappings_locked(source)
        return self._resume_history_page(
            source,
            session_id,
            cursor=cursor,
            limit=limit,
            max_bytes=max_bytes,
            path_mappings=path_mappings,
            conversation_items_only=conversation_items_only,
        )

    def run_history(
        self,
        run_id: str,
        cursor: int = 0,
        limit: int = 50,
        max_bytes: int = DEFAULT_HISTORY_PAGE_BYTES,
        conversation_items_only: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            run = self._require_run_locked(run_id, refresh_events=False)
            workspace = run.workspace
            session_id = str(run.config.get("resume_session_id") or "").strip()
            raw_line_count = run.config.get("resume_rollout_line_count")
            line_count = (
                max(0, int(raw_line_count))
                if isinstance(raw_line_count, int) and not isinstance(raw_line_count, bool)
                else None
            )
            prompt = run.prompt
        source = self._resolve_workspace(workspace, for_history=True)
        with self._lock:
            path_mappings = self._workspace_path_mappings_locked(source)
        if not session_id:
            return {
                "run_id": run_id,
                "workspace": str(source),
                "session": None,
                "cursor": 0,
                "next_cursor": 0,
                "has_more": False,
                "total_entries": 0,
                "entries": [],
                "history_boundary": "new_conversation",
            }
        result = self._resume_history_page(
            source,
            session_id,
            cursor=cursor,
            limit=limit,
            max_bytes=max_bytes,
            max_lines=line_count,
            legacy_current_prompt=(prompt if line_count is None else ""),
            path_mappings=path_mappings,
            conversation_items_only=conversation_items_only,
        )
        result["run_id"] = run_id
        result["history_boundary"] = (
            "rollout_line" if line_count is not None else "legacy_prompt"
        )
        return result

    def _resume_history_page(
        self,
        source: Path,
        session_id: str,
        *,
        cursor: int,
        limit: int,
        max_bytes: int = DEFAULT_HISTORY_PAGE_BYTES,
        max_lines: Optional[int] = None,
        legacy_current_prompt: str = "",
        path_mappings: Sequence[WorkspacePathMapping] = (),
        conversation_items_only: bool = False,
    ) -> Dict[str, Any]:
        session_id = session_id.strip()
        if not session_id:
            raise PluginRunError("session_id must not be empty")
        sessions = self._resume_sessions_cached(source, True)
        session = next(
            (item for item in sessions if item.session_id == session_id),
            None,
        )
        if session is None:
            raise PluginRunError(
                f"Codex session {session_id} is not resumable from {source}"
            )
        codex_home = _rt().get_codex_home()
        cache_key = codex_home, source, session_id, max_lines
        with self._resume_condition:
            history = self._resume_cache.get(cache_key)
            if history is None:
                history = HistorySource()
                self._resume_cache.put(cache_key, history)

        def load(references: WorkspaceReferenceState) -> Sequence[CodexHistoryEntry]:
            resume_error = _rt().subagent_resume_error(codex_home, session_id)
            if resume_error:
                raise PluginRunError(resume_error)
            return _rt().load_codex_session_history(
                codex_home, session_id, str(rollout) if rollout else session.rollout_path or None,
                max_lines=max_lines, reference_state=references,
            )

        try:
            rollout = history_rollout_path(codex_home, session_id, session.rollout_path)
            snapshot = history.snapshot(rollout, session_mapping_path(codex_home, session_id), load)
        except PluginRunError:
            raise
        except Exception as exc:
            raise PluginRunError(f"Cannot load Codex history for {session_id}: {exc}") from exc
        page = snapshot.page(
            cursor=cursor, limit=limit, max_bytes=max_bytes, legacy_prompt=legacy_current_prompt,
            conversation_only=conversation_items_only, mappings=path_mappings,
        )
        return {"workspace": str(source), "session": asdict(session), **page}

    def account_execution_status(self) -> Dict[str, Any]:
        """Bounded, read-only bindings for active Agents, not a billing estimate."""
        from ..codex_auth import file_auth, selected_home

        selected = file_auth(selected_home())
        result = {"current": 0, "waiting": 0, "legacy": 0, "unverified": 0}
        with self._lock:
            targets = []
            for run in self._runs.values():
                if not run.run_root or run.codex_homes_deleted:
                    continue
                indices = [idx for idx, status in run.agent_statuses.items() if status in {"running", "starting"}]
                if indices:
                    targets.append((self._validated_run_root(run), indices))
        for root, indices in targets:
            for idx in indices:
                path = root / "meta" / f"agent_{idx:03d}" / "execution_recovery.json"
                try:
                    if path.is_symlink():
                        raise ValueError("Untrusted execution receipt")
                    with path.open("rb") as stream:
                        raw = stream.read(32 * 1024 + 1)
                    if len(raw) > 32 * 1024:
                        raise ValueError("Oversized execution receipt")
                    state = json.loads(raw)
                    if state.get("stage") in {"completed", "stopped"}:
                        continue
                    auth = state.get("auth") or {}
                    pid = state.get("native_pid")
                    if type(pid) is not int or pid <= 0 or not pid_is_alive(pid):
                        key = "unverified"
                    elif not auth:
                        key = "legacy"
                    elif auth.get("native_pid") != pid or not selected:
                        key = "unverified"
                    elif auth.get("identity") == selected.identity and auth.get("status") == "current":
                        key = "current"
                    elif auth.get("status") in {"waiting_for_tools", "waiting_for_answers", "waiting_for_terminals", "interrupting", "switching"}:
                        key = "waiting"
                    else:
                        key = "unverified"
                except (OSError, ValueError, TypeError, AttributeError):
                    key = "unverified"
                result[key] += 1
        return {**result, "observed_at": time.time()}

    def model_catalog_context(self) -> str:
        # Capability reads must not wait on run operations or native discovery.
        home = Path(os.environ["PCR_CODEX_AUTH_SOURCE"]) if os.environ.get("PCR_CODEX_AUTH_SOURCE") else _rt().get_codex_home()
        current = self._model_catalog
        if current is not None and current.real_codex_home == home:
            return current.context_key()
        return CodexModelCacheManager("codex", home, copy_codex_support_entries).context_key()

    def _resolve_execution_choices(
        self, model: str | None, effort: str | None, fast: FastSetting,
        synthesis_model: str | None, synthesis_effort: str | None, synthesis_fast: FastSetting,
        synthesis_agents: int, specs: list[AgentSpec],
    ) -> tuple[str, str, str | None, str | None, list[AgentSpec]]:
        model = normalize_synthesis_model(model)
        effort = normalize_synthesis_effort(effort)
        synthesis_model = normalize_synthesis_model(synthesis_model)
        synthesis_effort = normalize_synthesis_effort(synthesis_effort)
        if specs:
            model = model or specs[0].model
            effort = effort or (specs[0].effort if model == specs[0].model else None)
        needs_catalog = (
            not model or not effort or fast == "ultrafast"
            or synthesis_agents and (not synthesis_model or not synthesis_effort or synthesis_fast == "ultrafast")
            or any(not spec.model or not spec.effort or spec.fast == "ultrafast" for spec in specs)
        )
        if needs_catalog:
            registry, _, _ = self._execution_model_registry()
            try:
                model, effort = registry.concrete_selection(model, effort, fast)
                if synthesis_agents:
                    synthesis_model, synthesis_effort = registry.concrete_selection(synthesis_model, synthesis_effort, synthesis_fast)
                concrete_specs = []
                for spec in specs:
                    speed = fast if spec.fast is None else spec.fast
                    chosen = spec.model or model
                    level = spec.effort or (effort if chosen == model else None)
                    chosen, level = registry.concrete_selection(chosen, level, speed)
                    concrete_specs.append(AgentSpec(model=chosen, effort=level, fast=speed, count=spec.count))
                specs = concrete_specs
            except ValueError as exc:
                raise PluginRunError(str(exc)) from exc
        return model, effort, synthesis_model, synthesis_effort, specs

    def _execution_model_registry(self) -> tuple[CodexModelRegistry, str, bool]:
        home = Path(os.environ["PCR_CODEX_AUTH_SOURCE"]) if os.environ.get("PCR_CODEX_AUTH_SOURCE") else _rt().get_codex_home()
        with self._lock:
            if self._model_catalog is None or self._model_catalog.real_codex_home != home:
                self._model_catalog = CodexModelCacheManager(
                    "codex", home, copy_codex_support_entries,
                    prewarm_timeout_seconds=10,
                )
            catalog = self._model_catalog
        # Other Codex installations also write the shared home. Read the
        # execution CLI's own snapshot so their menus cannot replace ours.
        context = catalog.context_key()
        snapshot = catalog.catalog_path()
        refreshing = catalog.catalog_refreshing
        if snapshot is None:
            raise PluginRunError("Codex model options are temporarily unavailable. Please try again later.")
        registry = CodexModelRegistry.load(home, model_cache_path=snapshot)
        if context != catalog.context_key():
            raise PluginRunError("Codex model context changed during discovery. Please try again.")
        if not registry.models:
            raise PluginRunError("Codex model options are temporarily unavailable. Please try again later.")
        return registry, context, refreshing

    def model_options(
        self,
        model: Optional[str] = None,
        effort: Optional[str] = None,
    ) -> Dict[str, Any]:
        registry, context, refreshing = self._execution_model_registry()
        selected_model = registry.effective_model(model)
        selected_effort = registry.resolve_effort(model, effort)
        return {
            "catalog_context": context,
            "catalog_refreshing": refreshing,
            "catalog_revision": registry.catalog_revision,
            "configured_model": registry.configured_model,
            "configured_effort": registry.configured_effort,
            "configured_service_tier": registry.configured_service_tier,
            "effective_model": registry.effective_model(model),
            "effective_effort": registry.effort_display(model, effort),
            "effective_fast": format_fast_mode(
                None,
                registry.configured_service_tier,
            ),
            "models": [
                {
                    "label": label,
                    "value": value,
                    "selected": value == selected_model,
                    "service_tiers": list(registry.models[value].service_tiers),
                    "default_effort": registry.resolve_effort(value, None),
                    "supported_efforts": list(registry.supported_efforts(value)),
                }
                for label, value in registry.model_options(None) if value in registry.models
            ],
            "efforts": [
                {
                    "label": label,
                    "value": value,
                    "selected": value == selected_effort,
                }
                for label, value in registry.effort_options(model, effort)
            ],
        }

