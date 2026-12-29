"""Agent acceptance, rejection, termination, run stop/wait, and discard."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from ..finalization import FinalizationStageError, finalize_candidate_workspace
from ..models import AgentResult
from ..recommendation import MODEL_REVIEW, RecommendationRecord, save_review
from ..workspace import WorkspaceSyncPreflightError, capture_sync_receipt
from .artifacts import ArtifactError, write_json_atomic, write_text_atomic
from .constants import (
    DEFAULT_EVENT_PAGE_BYTES,
)
from .errors import PluginRunError, PluginRunNotAppliedError, PluginRunPendingError
from .lifecycle import RunOperationBusyError, RunOperationLock, read_json
from .state import ManagedRun, utc_now as _utc_now


def _rt() -> Any:
    return sys.modules["parallel_codex_runner_core.plugin_runtime"]


class PluginResultsMixin:
    def reject_agent(
        self,
        run_id: str,
        agent: int,
        rejected: bool = True,
    ) -> Dict[str, Any]:
        with self._run_operation_guard(run_id, "recommendation update"):
            return self._reject_agent(run_id, agent, rejected)

    def _reject_agent(
        self,
        run_id: str,
        agent: int,
        rejected: bool,
    ) -> Dict[str, Any]:
        agent = int(agent)
        with self._lock:
            run = self._require_run_locked(run_id)
            if agent not in run.agent_statuses and agent not in run.results:
                raise PluginRunError(
                    f"AGENT-{agent:03d} does not belong to {run_id}"
                )
            if (agent in run.rejected_agents) == rejected:
                return self._run_summary_locked(run)
            run.updated_at = _utc_now()
            self._append_event_locked(
                run,
                {
                    "type": "agent_rejected" if rejected else "agent_restored",
                    "idx": agent,
                },
            )
            self._save_state_locked(changed_run_ids={run_id})
            summary = self._run_summary_locked(run)
            version = run.review_version
            record = RecommendationRecord.from_mapping(run.recommendation) if run.recommendation else None
        if run.status == "completed" and _rt()._run_recommend_by(run) == MODEL_REVIEW and run.run_root:
            try:
                def current() -> bool:
                    latest = self._runs.get(run_id)
                    return bool(latest and latest.status == "completed" and latest.review_version == version
                                and latest.recommendation == summary.get("recommendation"))

                with self._summary_lock(run_id):
                    save_review(self._validated_run_root(run), record, current)
            except PluginRunError:
                pass  # Archived results may no longer have an export directory.
        return summary

    def kill_agent(self, run_id: str, agent: int) -> Dict[str, Any]:
        with self._run_operation_guard(run_id, f"stop AGENT-{int(agent):03d}"):
            return self._kill_agent(run_id, agent)

    def _kill_agent(self, run_id: str, agent: int) -> Dict[str, Any]:
        agent = int(agent)
        with self._lock:
            run = self._require_run_locked(run_id)
            context = self._contexts.get(run_id)
            if not self._worker_active_locked(run):
                raise PluginRunError(f"PCR run {run_id} is not active")
            current = run.agent_statuses.get(agent)
            if current in {"success", "failed", "error", "killed", "cancelled"}:
                raise PluginRunError(f"AGENT-{agent:03d} has already finished")
            if current == "queued":
                raise PluginRunError(
                    f"AGENT-{agent:03d} is queued; queued Agents start normally"
                )
            if current == "stopping":
                raise PluginRunError(f"AGENT-{agent:03d} is already stopping")
            if current not in {"running", "starting", "resuming", "submitting", "waiting_for_output", "waiting_for_models"}:
                raise PluginRunError(f"AGENT-{agent:03d} is not running")
            if context is not None:
                cancel_event = context.agent_cancel_events.get(agent)
                if cancel_event is None:
                    raise PluginRunError(
                        f"AGENT-{agent:03d} is not part of the active batch"
                    )
                cancel_event.set()
            else:
                _rt().FileSignal(
                    self.control_dir / run_id / f"kill-agent-{agent:03d}"
                ).set()
            run.agent_statuses[agent] = "stopping"
            run.updated_at = _utc_now()
            self._append_event_locked(
                run,
                {"type": "agent_stop_requested", "idx": agent},
            )
            self._save_state_locked()
            return self._agent_summary_locked(run, agent)

    def stop_run(
        self,
        run_id: str,
        wait_seconds: float = 30.0,
    ) -> Dict[str, Any]:
        with self._lock:
            run = self._require_run_locked(run_id)
            if self._result_operation_pending_locked(run):
                raise PluginRunPendingError(
                    "The previous result is being saved. Its worker cannot be stopped as an Agent."
                )
            context = self._contexts.get(run_id)
            thread = context.thread if context is not None else None
            if not self._worker_active_locked(run):
                return self._run_summary_locked(run)
            if context is not None:
                context.cancel_event.set()
            else:
                _rt().FileSignal(self.control_dir / run_id / "stop").set()
            run.status = "stopping"
            run.updated_at = _utc_now()
            self._append_event_locked(run, {"type": "run_stop_requested"})
            self._save_state_locked()
        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        if thread is not None:
            thread.join(timeout=max(0.0, float(wait_seconds)))
        else:
            while time.monotonic() < deadline:
                with self._lock:
                    current = self._require_run_locked(run_id)
                    if not self._worker_active_locked(current):
                        break
                time.sleep(0.1)
        with self._lock:
            run = self._require_run_locked(run_id)
            if self._worker_active_locked(run):
                run.status = "stopping"
            return self._run_summary_locked(run)

    def wait_for_run(
        self,
        run_id: str,
        timeout_seconds: float = 30.0,
        cursor: int = 0,
        event_limit: int = 50,
        event_max_bytes: int = DEFAULT_EVENT_PAGE_BYTES,
    ) -> Dict[str, Any]:
        timeout_seconds = min(max(0.0, float(timeout_seconds)), 60.0)
        with self._lock:
            run = self._require_run_locked(run_id)
            context = self._contexts.get(run_id)
            thread = context.thread if context is not None else None
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_seconds)
        elif self._detached_workers:
            deadline = time.monotonic() + timeout_seconds
            while time.monotonic() < deadline:
                with self._lock:
                    run = self._require_run_locked(run_id)
                    if not self._worker_active_locked(run):
                        break
                time.sleep(0.1)
        result = self.get_run(
            run_id,
            include_events=True,
            cursor=cursor,
            event_limit=event_limit,
            event_max_bytes=event_max_bytes,
        )
        result["still_running"] = bool(result.get("worker_active"))
        return result

    def _record_finalization(
        self,
        run: ManagedRun,
        result: AgentResult,
    ) -> None:
        if not run.run_root:
            return
        run_root = self._validated_run_root(run)
        summary_path = run_root / "summary.json"
        if summary_path.is_symlink():
            payload = {}
        else:
            try:
                payload = json.loads(summary_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if (payload.get("recommendation") or {}).get("status") == "reviewing":
            payload["recommendation"] = None
        payload["selected_agent"] = f"agent_{result.idx:03d}"
        payload["plugin_finalized_agent"] = f"agent_{result.idx:03d}"
        payload["synced_back_to_workspace"] = (
            run.workspace if run.synced_back else None
        )
        payload["workspaces_deleted"] = run.workspaces_deleted
        payload["codex_homes_deleted"] = run.codex_homes_deleted
        payload["codex_session_promotion"] = run.session_promotion
        write_json_atomic(summary_path, payload)
        write_text_atomic(
            run_root / "SELECTED_AGENT.txt",
            f"agent_{result.idx:03d}\n",
        )
        write_text_atomic(
            run_root / "FINAL_RESULT_WORKSPACE.txt",
            (run.workspace if run.synced_back else "") + "\n",
        )
        if run.session_promotion is not None:
            write_json_atomic(
                run_root / "codex_session_promotion.json",
                run.session_promotion,
            )

    def _workspaces_root_for_run(self, run: ManagedRun) -> Path:
        try:
            return self._artifacts.workspaces_root(run)
        except ArtifactError as exc:
            raise PluginRunError(str(exc)) from exc

    def accept_agent(
        self,
        run_id: str,
        agent: int,
        wait_seconds: float = 45.0,
        *,
        keep_workspaces: Optional[bool] = None,
        sync_back: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if keep_workspaces is not None and not isinstance(keep_workspaces, bool):
            raise PluginRunError("keep_workspaces must be true, false, or null")
        if sync_back is not None and not isinstance(sync_back, bool):
            raise PluginRunError("sync_back must be true, false, or null")
        operation = f"finalization of AGENT-{int(agent):03d}"
        try:
            with RunOperationLock(self.locks_dir, run_id, operation):
                with self._lock:
                    run = self._require_run_locked(run_id)
                    self._claim_run_operation_locked(run_id, operation)
                    if keep_workspaces is not None:
                        run.config["keep_workspaces"] = keep_workspaces
                    if sync_back is not None:
                        run.config["sync_back"] = sync_back
                    if keep_workspaces is not None or sync_back is not None:
                        run.updated_at = _utc_now()
                        self._save_state_locked()
                    cleanup_only = (
                        run.status == "cleanup_failed"
                        and run.finalized_agent == int(agent)
                        and not self._worker_active_locked(run)
                    )
                    recover_completed_result = (
                        self._completed_result_recovery_available_locked(run)
                    )
                try:
                    if (
                        self._uses_persistent_worker(run)
                        and not cleanup_only
                        and not recover_completed_result
                    ):
                        return self._accept_agent_via_worker(
                            run_id,
                            agent,
                            wait_seconds,
                        )
                    return self._accept_agent(
                        run_id,
                        agent,
                        wait_seconds,
                        stop_active=not cleanup_only,
                    )
                finally:
                    with self._lock:
                        self._release_run_operation_locked(run_id, operation)
        except RunOperationBusyError as exc:
            raise PluginRunPendingError(str(exc)) from exc
        except RuntimeError as exc:
            raise PluginRunError(str(exc)) from exc

    def _accept_agent_via_worker(
        self,
        run_id: str,
        agent: int,
        wait_seconds: float,
    ) -> Dict[str, Any]:
        agent = int(agent)
        with self._lock:
            run = self._require_run_locked(run_id)
            if run.status == "sync_ambiguous":
                raise PluginRunError(
                    "Sync-back completion is ambiguous. Inspect the workspace and call "
                    "pcr_recover_finalization before accepting again."
                )
            if run.finalized_agent is not None:
                if run.finalized_agent != agent:
                    raise PluginRunError(
                        f"PCR run {run_id} already finalized "
                        f"AGENT-{run.finalized_agent:03d}"
                    )
                if run.status == "finalized":
                    return self._run_summary_locked(run)
            if self._result_operation_pending_locked(run):
                saving_agent = run.finalizing_agent or run.finalized_agent
                if saving_agent is not None and saving_agent != agent:
                    raise PluginRunNotAppliedError("A different Agent is being saved for this conversation",
                                                   error_code="continuation_source_changed")
                summary = self._run_summary_locked(run)
                summary["operation_pending"] = True
                return summary
            value = run.results.get(agent)
            if not isinstance(value, dict) or value.get("status") != "success":
                raise PluginRunError(
                    f"AGENT-{agent:03d} has not finished successfully"
                )
            self._require_agent_workspace_for_action(
                run,
                agent,
                str(value.get("workspace_dir") or "") or None,
            )
            operation_active = self._worker_executing_agents_locked(run)
        if operation_active:
            self.stop_run(run_id, wait_seconds=wait_seconds)
        with self._lock:
            run = self._require_run_locked(run_id)
            if run.finalized_agent is not None:
                if run.finalized_agent != agent:
                    raise PluginRunError(
                        f"PCR run {run_id} already finalized "
                        f"AGENT-{run.finalized_agent:03d}"
                    )
                if run.status == "finalized":
                    return self._run_summary_locked(run)
            if self._worker_active_locked(run):
                raise PluginRunPendingError(
                    "The previous operation is still finishing. The continuation can be retried after it finishes."
                )
            self._require_persistent_worker_locked(run)
            previous_selection = run.finalizing_agent
            previous_status = run.status
            previous_error = run.error
            # Reserve the chosen result before any diff preservation or sync.
            # A concurrent continuation must join this save, not stop its worker.
            run.finalizing_agent = agent
            run.status = "finalizing"
            run.error = ""
            try:
                operation_id = self._queue_persistent_operation_locked(
                    run, "finalize", {"agent": agent}
                )
            except Exception:
                run.finalizing_agent = previous_selection
                run.status = previous_status
                run.error = previous_error
                self._save_state_locked()
                raise
        response = self._wait_for_persistent_operation(
            run_id,
            operation_id,
            max(0.0, float(wait_seconds)),
        )
        with self._lock:
            run = self._require_run_locked(run_id)
            summary = self._run_summary_locked(run)
        if response is None:
            summary["operation_pending"] = True
        return summary

    def _persist_completed_diffs_locked(self, run: ManagedRun) -> None:
        try:
            self._artifacts.persist_successful_diffs(run)
        except ArtifactError as exc:
            raise PluginRunError(
                f"Cannot preserve completed Agent diffs before cleanup: {exc}"
            ) from exc

    def _accept_agent(
        self,
        run_id: str,
        agent: int,
        wait_seconds: float,
        *,
        stop_active: bool = True,
    ) -> Dict[str, Any]:
        agent = int(agent)
        with self._lock:
            run = self._require_run_locked(run_id)
            if run.status == "sync_ambiguous":
                raise PluginRunError(
                    "Sync-back completion is ambiguous. Inspect the workspace and call "
                    "pcr_recover_finalization before accepting again."
                )
            if run.finalized_agent is not None:
                if run.finalized_agent != agent:
                    raise PluginRunError(
                        f"PCR run {run_id} already finalized "
                        f"AGENT-{run.finalized_agent:03d}"
                    )
                if run.status == "finalized":
                    return self._run_summary_locked(run)
            if stop_active and self._result_operation_pending_locked(run):
                raise PluginRunPendingError(
                    "The previous result is being saved. The continuation can be retried after it finishes."
                )
            value = run.results.get(agent)
            if not isinstance(value, dict) or value.get("status") != "success":
                raise PluginRunError(
                    f"AGENT-{agent:03d} has not finished successfully"
                )
            worker_active = self._worker_executing_agents_locked(run)
        if worker_active and stop_active:
            self.stop_run(run_id, wait_seconds=wait_seconds)
            with self._lock:
                run = self._require_run_locked(run_id)
                if self._worker_active_locked(run):
                    raise PluginRunPendingError(
                        "The previous operation is still finishing. The continuation can be retried after it finishes."
                    )

        with self._lock:
            run = self._require_run_locked(run_id)
            value = run.results.get(agent)
            if not isinstance(value, dict) or value.get("status") != "success":
                raise PluginRunError(
                    f"AGENT-{agent:03d} is no longer available for finalization"
                )
            result = AgentResult(**value)
            sync_back = bool(run.config.get("sync_back", True))
            keep_workspaces = bool(run.config.get("keep_workspaces", False))
            workspace = self._workspace_for_run(run)
            workspaces_root = self._workspaces_root_for_run(run)
            journal = read_json(self._finalization_journal_path(run))
            already_synced = (
                str(journal.get("phase") or "")
                in {"sync_complete", "cleanup_started", "complete"}
                or (
                    run.status == "cleanup_failed"
                    and run.finalized_agent == agent
                    and run.synced_back
                )
            )
            promotion_data = run.session_promotion
            if not already_synced:
                candidate = self._require_agent_workspace_for_action(
                    run,
                    agent,
                    result.workspace_dir,
                )
            else:
                candidate = None
            if not already_synced:
                run.finalizing_agent = agent
                run.completion_reason = "finalization"
                run.status = "finalizing"
                run.error = ""
                run.updated_at = _utc_now()
                self._save_state_locked()
            artifact_snapshot = ManagedRun.from_dict(run.to_dict())

        # Preservation is expensive filesystem work. RunOperationLock still
        # protects adoption; readers and unrelated commands need not wait.
        finalization_timings: Dict[str, float] = {}

        def record_phase(name: str, seconds: Optional[float]) -> None:
            if seconds is not None:
                finalization_timings[name] = seconds
            self._record_progress(run_id, {"type": "run_phase", "phase": name,
                                          "phase_timings": dict(finalization_timings)})

        record_phase("result_preservation", None)
        preservation_started = time.monotonic()
        try:
            self._persist_completed_diffs_locked(artifact_snapshot)
        except PluginRunError as exc:
            with self._lock:
                current = self._require_run_locked(run_id)
                if not already_synced:
                    current.finalized_agent = None
                    current.status = "completed"
                else:
                    current.status = "cleanup_failed"
                current.error = str(exc)
                self._save_state_locked()
            raise
        finally:
            record_phase("result_preservation", time.monotonic() - preservation_started)

        if not already_synced:
            with self._lock:
                run = self._require_run_locked(run_id)
            self._write_finalization_journal(
                run,
                phase="sync_started" if sync_back else "sync_complete",
                agent=agent,
                synced_back=False,
                sync_proof_id=None,
            )
            with self._lock:
                run.finalized_agent = agent
                run.status = "finalizing"
                run.error = ""
                run.updated_at = _utc_now()
                self._save_state_locked()

        def after_sync() -> None:
            self._write_finalization_journal(
                run,
                phase="sync_complete",
                agent=agent,
                synced_back=True,
            )

        def sync_with_receipt(src: Path, dst: Path) -> None:
            proof_id = uuid.uuid4().hex
            try:
                receipt = capture_sync_receipt(src, dst)
                write_json_atomic(self._finalization_journal_path(run).with_name("sync-proof.json"),
                                  {"id": proof_id, "run_id": run_id, "agent": agent, "receipt": receipt})
                self._write_finalization_journal(run, phase="sync_started", agent=agent,
                                                 sync_proof_id=proof_id)
            except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
                raise WorkspaceSyncPreflightError(f"Could not record save verification: {exc}") from exc
            _rt().sync_best_workspace_back(src, dst)

        def after_promotion(value: dict[str, Any] | None) -> None:
            nonlocal promotion_data
            promotion_data = value
            with self._lock:
                current = self._require_run_locked(run_id)
                current.finalized_agent = agent
                current.synced_back = sync_back
                current.session_promotion = promotion_data
                current.status = "finalizing"
                current.error = ""
                current.updated_at = _utc_now()
                self._append_event_locked(
                    current,
                    {
                        "type": "agent_selected_for_finalization",
                        "idx": agent,
                        "synced_back": sync_back,
                        "session_promotion": promotion_data,
                    },
                )
                self._save_state_locked()

        def before_cleanup() -> None:
            self._write_finalization_journal(
                run,
                phase="cleanup_started",
                agent=agent,
                synced_back=sync_back,
            )

        try:
            outcome = finalize_candidate_workspace(
                result,
                candidate_workspace=candidate,
                workspace=workspace,
                workspaces_root=workspaces_root,
                promote_session=_rt().promote_best_codex_session_to_workspace,
                sync_back=sync_back,
                keep_workspaces=keep_workspaces,
                already_synced=already_synced,
                existing_promotion=promotion_data,
                sync_workspace=sync_with_receipt,
                cleanup_workspaces=_rt().cleanup_workspace_copies,
                cleanup_codex_homes=lambda: self._artifacts.remove_codex_homes(run),
                after_sync=after_sync,
                after_promotion=after_promotion,
                before_cleanup=before_cleanup,
                phase_callback=record_phase,
            )
        except FinalizationStageError as failure:
            exc = failure.cause
            if failure.stage == "sync_preflight":
                with self._lock:
                    run = self._require_run_locked(run_id)
                    run.error = (
                        f"Sync-back preflight check failed for AGENT-{agent:03d}: {exc}. "
                        "The workspace was not modified."
                    )
                    run.updated_at = _utc_now()
                    self._append_event_locked(
                        run,
                        {
                            "type": "finalize_failed",
                            "idx": agent,
                            "message": str(exc),
                            "stage": "sync_preflight",
                        },
                    )
                    self._save_state_locked()
                raise PluginRunError(
                    f"AGENT-{agent:03d} sync-back preflight failed (workspace untouched): {exc}",
                    error_code="workspace_sync_preflight_failed",
                ) from exc
            if failure.stage == "sync":
                with self._lock:
                    run = self._require_run_locked(run_id)
                    run.status = "sync_ambiguous"
                    run.error = (
                        f"Sync-back raised an error after it started: {exc}. Inspect "
                        "the workspace and recover the finalization explicitly."
                    )
                    run.updated_at = _utc_now()
                    self._append_event_locked(
                        run,
                        {
                            "type": "finalize_failed",
                            "idx": agent,
                            "message": str(exc),
                        },
                    )
                    self._save_state_locked()
                raise PluginRunError(
                    f"Cannot confirm whether AGENT-{agent:03d} sync-back completed: {exc}"
                ) from exc
            raise PluginRunError(
                f"AGENT-{agent:03d} finalization failed during {failure.stage}: {exc}"
            ) from exc

        promotion_data = outcome.session_promotion
        deleted = outcome.workspaces_deleted
        codex_homes_deleted = outcome.codex_homes_deleted

        with self._lock:
            run = self._require_run_locked(run_id)
            run.finalized_agent = agent
            run.synced_back = sync_back
            run.workspaces_deleted = deleted
            run.codex_homes_deleted = codex_homes_deleted
            run.cleanup_error = outcome.cleanup_error
            run.session_promotion = promotion_data
            run.status = "finalized"
            run.error = ""
            run.updated_at = _utc_now()
            self._append_event_locked(
                run,
                {
                    "type": "agent_finalized",
                    "idx": agent,
                    "synced_back": sync_back,
                    "workspaces_deleted": deleted,
                    "codex_homes_deleted": codex_homes_deleted,
                    "cleanup_error": outcome.cleanup_error,
                    "session_promotion": promotion_data,
                },
            )
            try:
                with self._summary_lock(run_id):
                    self._record_finalization(run, result)
            except Exception as exc:
                run.error = f"Finalized, but could not update run summary files: {exc}"
                self._append_event_locked(
                    run,
                    {
                        "type": "finalization_metadata_failed",
                        "idx": agent,
                        "message": str(exc),
                    },
                )
            self._write_finalization_journal(
                run,
                phase="complete",
                agent=agent,
                synced_back=sync_back,
                workspaces_deleted=deleted,
                codex_homes_deleted=codex_homes_deleted,
                cleanup_error=outcome.cleanup_error,
            )
            self._save_state_locked()
            self._start_cleanup_worker_locked()
            return self._run_summary_locked(run)

    def discard_run(
        self,
        run_id: str,
        keep_workspaces: bool = False,
        wait_seconds: float = 30.0,
    ) -> Dict[str, Any]:
        operation = "discard"
        try:
            with RunOperationLock(self.locks_dir, run_id, operation):
                with self._lock:
                    run = self._require_run_locked(run_id)
                    self._claim_run_operation_locked(run_id, operation)
                try:
                    if self._uses_persistent_worker(run) and self._worker_available_locked(run):
                        return self._discard_run_via_worker(
                            run_id,
                            keep_workspaces,
                            wait_seconds,
                        )
                    return self._discard_run(run_id, keep_workspaces, wait_seconds)
                finally:
                    with self._lock:
                        self._release_run_operation_locked(run_id, operation)
        except RuntimeError as exc:
            raise PluginRunError(str(exc)) from exc

    def _discard_run_via_worker(
        self,
        run_id: str,
        keep_workspaces: bool,
        wait_seconds: float,
    ) -> Dict[str, Any]:
        with self._lock:
            run = self._require_run_locked(run_id)
            if run.status == "finalized" or run.finalized_agent is not None:
                raise PluginRunError(
                    f"PCR run {run_id} already selected an Agent; use accept again "
                    "to retry cleanup"
                )
            if run.status == "discarded" and (
                keep_workspaces or run.workspaces_deleted
            ):
                return self._run_summary_locked(run)
            operation_active = self._worker_active_locked(run)
        if operation_active:
            self.stop_run(run_id, wait_seconds=wait_seconds)
        with self._lock:
            run = self._require_run_locked(run_id)
            if run.status == "discarded" and (
                keep_workspaces or run.workspaces_deleted
            ):
                return self._run_summary_locked(run)
            if run.status == "finalized" or run.finalized_agent is not None:
                raise PluginRunError(
                    f"PCR run {run_id} already selected an Agent; use accept again "
                    "to retry cleanup"
                )
            if self._worker_active_locked(run):
                raise PluginRunError(
                    "Run is still stopping; discard it again after all Agents stop"
                )
            operation_id = self._queue_persistent_operation_locked(
                run,
                "discard",
                {"keep_workspaces": bool(keep_workspaces)},
            )
        response = self._wait_for_persistent_operation(
            run_id,
            operation_id,
            max(0.0, float(wait_seconds)),
        )
        with self._lock:
            run = self._require_run_locked(run_id)
            summary = self._run_summary_locked(run)
        if response is None:
            summary["operation_pending"] = True
        return summary

    def _discard_run(
        self,
        run_id: str,
        keep_workspaces: bool,
        wait_seconds: float,
        *,
        stop_active: bool = True,
    ) -> Dict[str, Any]:
        with self._lock:
            existing = self._require_run_locked(run_id)
            if existing.status == "finalized" or existing.finalized_agent is not None:
                raise PluginRunError(
                    f"PCR run {run_id} already selected an Agent; use accept again "
                    "to retry cleanup"
                )
            if existing.status == "discarded" and (
                keep_workspaces or existing.workspaces_deleted
            ):
                return self._run_summary_locked(existing)
        if stop_active:
            self.stop_run(run_id, wait_seconds=wait_seconds)
        with self._lock:
            run = self._require_run_locked(run_id)
            if stop_active and self._worker_active_locked(run):
                raise PluginRunError(
                    "Run is still stopping; discard it again after all Agents stop"
                )
            workspace = self._workspace_for_run(run)
            workspaces_root = (
                self._workspaces_root_for_run(run)
                if run.run_root
                else None
            )
            diff_snapshot = ManagedRun.from_dict(run.to_dict()) if run.run_root else None
        if diff_snapshot is not None:
            self._persist_completed_diffs_locked(diff_snapshot)
        deleted = bool(
            not keep_workspaces
            and (workspaces_root is None or not workspaces_root.exists())
        )
        if not keep_workspaces and workspaces_root is not None:
            if workspaces_root.exists():
                try:
                    _rt().cleanup_workspace_copies(workspace, workspaces_root)
                    deleted = not workspaces_root.exists()
                except Exception as exc:
                    raise PluginRunError(
                        f"Cannot clean candidate workspaces: {exc}"
                    ) from exc
        codex_homes_deleted = False
        if not keep_workspaces and run.run_root:
            try:
                codex_homes_deleted = self._artifacts.remove_codex_homes(run)
            except ArtifactError as exc:
                raise PluginRunError(str(exc)) from exc
        with self._lock:
            run = self._require_run_locked(run_id)
            run.status = "discarded"
            run.error = ""
            run.worker_error = ""
            run.workspaces_deleted = deleted
            run.codex_homes_deleted = codex_homes_deleted
            run.updated_at = _utc_now()
            self._append_event_locked(
                run,
                {
                    "type": "run_discarded",
                    "workspaces_deleted": deleted,
                    "codex_homes_deleted": codex_homes_deleted,
                    "workspaces_retained": bool(keep_workspaces),
                },
            )
            self._save_state_locked()
            return self._run_summary_locked(run)

