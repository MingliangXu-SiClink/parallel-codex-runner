"""In-place retry, interrupted-batch recovery, and finalization recovery."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Dict, Sequence

from ..app import (
    agent_execution_workspace,
    configuration_failed_before_input,
    retained_execution_preparation,
    retained_resume_preparation,
)
from ..models import AGENT_ROLE_CANDIDATE, AGENT_ROLE_SYNTHESIS, normalize_agent_role
from ..synthesis import failed_synthesis_preparation_fingerprint
from ..workspace import source_workspace_lease, verify_sync_receipt
from .artifacts import write_json_atomic
from .constants import (
    FINAL_RUN_STATES,
)
from .errors import PluginRunError
from .lifecycle import (
    WORKER_PROTOCOL_VERSION,
    RunOperationLock,
    pid_is_alive,
    read_json,
    worker_candidate_requests_path,
)
from .progress import RunProgressProjection, result_fingerprint
from .state import ManagedRun, safe_int as _safe_int, utc_now as _utc_now


def _rt() -> Any:
    return sys.modules["parallel_codex_runner_core.plugin_runtime"]


class PluginRecoveryMixin:
    def _finalization_journal_path(self, run: ManagedRun) -> Path:
        return self._validated_run_root(run) / "plugin" / "finalization.json"

    def _write_finalization_journal(
        self,
        run: ManagedRun,
        *,
        phase: str,
        agent: int,
        **values: Any,
    ) -> None:
        path = self._finalization_journal_path(run)
        payload = read_json(path)
        payload.update(
            {
                "version": 1,
                "run_id": run.run_id,
                "agent": int(agent),
                "phase": phase,
                "updated_at": _utc_now(),
                **values,
            }
        )
        write_json_atomic(path, payload)

    def _recover_finalization_locked(self, run: ManagedRun) -> None:
        if not run.run_root:
            return
        try:
            path = self._finalization_journal_path(run)
        except PluginRunError:
            return
        journal = read_json(path)
        if not journal:
            return
        phase = str(journal.get("phase") or "")
        agent = _safe_int(journal.get("agent"))
        if agent <= 0:
            return
        if phase == "sync_started":
            run.finalized_agent = agent
            run.status = "sync_ambiguous"
            run.error = (
                "Sync-back started but its completion was not recorded. Inspect the "
                "workspace, then call pcr_recover_finalization with sync_was_applied."
            )
        elif phase == "sync_complete":
            run.finalized_agent = agent
            run.synced_back = bool(journal.get("synced_back", True))
            run.status = "cleanup_failed"
            run.error = "Sync-back is recorded; retry candidate cleanup without syncing again."
        elif phase == "cleanup_started":
            run.finalized_agent = agent
            run.synced_back = bool(journal.get("synced_back", True))
            run.cleanup_error = run.cleanup_error or run.error
            run.status = "finalized"
            run.error = ""
        elif phase == "complete":
            run.finalized_agent = agent
            run.synced_back = bool(journal.get("synced_back"))
            run.workspaces_deleted = bool(journal.get("workspaces_deleted"))
            run.codex_homes_deleted = bool(journal.get("codex_homes_deleted"))
            run.cleanup_error = str(journal.get("cleanup_error") or "")
            run.status = "finalized"
            run.error = ""

    def retry_agent(
        self, run_id: str, agent: int, *, refresh_startup_runtime: bool = False,
    ) -> Dict[str, Any]:
        with self._run_operation_guard(run_id, f"retry AGENT-{int(agent):03d}"):
            return self._retry_agent(run_id, agent, refresh_startup_runtime=refresh_startup_runtime)

    def resume_agents_in_place(self, run_id: str, agents: Sequence[int]) -> Dict[str, Any]:
        """Explicit maintenance handoff of idle, receipt-proven failed candidates."""
        indices = list(agents)
        if not indices or any(type(idx) is not int or idx <= 0 for idx in indices) or len(set(indices)) != len(indices):
            raise PluginRunError("Recovery requires distinct positive candidate indices")
        with self._run_operation_guard(run_id, "resume retained candidate executions"):
            with self._lock:
                run = self._require_run_locked(run_id)
                if (
                    not self._detached_workers or run.status != "completed" or run.finalized_agent is not None
                    or run.worker_operation or self._worker_active_locked(run)
                    or run.workspaces_deleted or run.codex_homes_deleted
                    or any(other.workspace == run.workspace and other.created_at > run.created_at
                           for other in self._runs.values())
                    or (self.control_dir / run_id / "stop").exists()
                ):
                    raise PluginRunError("Retained execution recovery requires the original latest run to be idle and not stopped")
                self._require_persistent_worker_locked(run)
                run_root = self._validated_run_root(run)
                fingerprints = {}
                for idx in indices:
                    result = run.results.get(idx) or {}
                    if (result.get("status") not in {"failed", "error", "interrupted"}
                        or normalize_agent_role(result.get("role", run.agent_roles.get(idx))) != AGENT_ROLE_CANDIDATE
                        or idx in run.rejected_agents
                        or (self.control_dir / run_id / f"kill-agent-{idx:03d}").exists()):
                        raise PluginRunError(f"AGENT-{idx:03d} is not a recoverable unfinished candidate")
                    workspace = agent_execution_workspace(self._workspace_for_run(run), run_root / "workspaces", idx,
                        str(run.config.get("workspace_mode") or "isolated"))
                    try:
                        command, home, fingerprint = retained_execution_preparation(run_root, idx, workspace, run.prompt)
                    except (OSError, ValueError, TypeError) as exc:
                        raise PluginRunError(f"AGENT-{idx:03d} cannot resume its retained execution: {exc}") from exc
                    if (result.get("command") != command or result.get("codex_home") != str(home)
                        or result.get("workspace_dir") != str(workspace)):
                        raise PluginRunError(f"AGENT-{idx:03d} result and retained execution identity differ")
                    fingerprints[idx] = fingerprint
                context = _rt()._RunContext(threading.Event(), {idx: threading.Event() for idx in indices})
                _rt().validate_args(self._build_args(run, context, num_agents=len(indices)))
                checkpoint_path = self.state_dir / "workers" / f"{run_id}.json"
                checkpoint = read_json(checkpoint_path)
                if (
                    checkpoint.get("run_id") != run_id or checkpoint.get("pid") != run.worker_pid
                    or checkpoint.get("protocol") != WORKER_PROTOCOL_VERSION
                    or checkpoint.get("alive") is not True or checkpoint.get("active") is not False
                    or checkpoint.get("operation") or checkpoint.get("operation_id")
                    or checkpoint.get("last_operation") not in {"initial", "retry", "more"}
                    or not checkpoint.get("finished_at") or checkpoint.get("error") or checkpoint.get("expired")
                    or any((self.state_dir / "workers" / "requests").glob(f"{run_id}-*.json"))
                    or read_json(worker_candidate_requests_path(self.state_dir, run_id)).get("requests")
                    or self._finalization_journal_path(run).exists()
                ):
                    raise PluginRunError("The original batch worker has not durably reached an idle recovery boundary")
                old_pid = run.worker_pid
                self._append_event_locked(run, {"type": "execution_runtime_refresh_requested", "pid": old_pid,
                    "indices": indices, "fingerprints": fingerprints})
            shutdown = _rt().FileSignal(self.control_dir / run_id / "shutdown")
            self._wait_for_worker_retirement(
                checkpoint_path,
                shutdown,
                old_pid,
                error_message="The idle worker did not retire; no replacement or Agent was started",
                require_shutdown_reason=False,
            )
            with self._lock:
                run = self._require_run_locked(run_id)
                self._refresh_events_locked(run, save=False)
                run.worker_pid, run.worker_state, run.worker_error = None, "stopped", ""
                self._worker_processes.pop(run_id, None)
                run.updated_at = _utc_now()
                self._save_state_locked(changed_run_ids={run_id})
                response = self._start_additional_batch(run, indices, set(indices),
                    retained_execution_fingerprints=fingerprints)
                response["recovery_operation_id"] = run.worker_operation_id
                return response

    def recover_synthesis_preparation(self, run_id: str, agents: Sequence[int], *, owner_retired=None) -> Dict[str, Any]:
        """Replace only an idle owner whose synthesis slots never reached Codex."""
        indices = list(agents)
        if not indices or any(type(idx) is not int or idx <= 0 for idx in indices) or len(set(indices)) != len(indices):
            raise PluginRunError("Recovery requires distinct positive synthesis indices")
        with self._run_operation_guard(run_id, "recover unsubmitted synthesis preparation"):
            with self._lock:
                run = self._require_run_locked(run_id)

                def bindings(current):
                    if (not self._detached_workers or current.status != "completed" or current.finalized_agent is not None
                        or current.finalizing_agent is not None or current.worker_operation or self._worker_active_locked(current)
                        or current.workspaces_deleted or current.codex_homes_deleted
                        or any(other.workspace == current.workspace and other.created_at > current.created_at for other in self._runs.values())
                        or (self.control_dir / run_id / "stop").exists() or self._finalization_journal_path(current).exists()):
                        raise PluginRunError("Synthesis preparation recovery requires the original idle, latest, unstopped run")
                    progress = RunProgressProjection()
                    progress.refresh(self._events, run_id, current.event_count)
                    sources = {idx: result_fingerprint(value) for idx, value in current.results.items()
                        if value.get("role") == AGENT_ROLE_CANDIDATE and value.get("status") == "success"}
                    if not sources or progress.cursor != current.event_count or sources != progress.candidate_results:
                        raise PluginRunError("The original synthesis inputs cannot be proven")
                    root = self._validated_run_root(current)
                    fingerprints = {}
                    for idx in indices:
                        value = current.results.get(idx) or {}
                        if (value.get("role") != AGENT_ROLE_SYNTHESIS or value.get("status") != "error"
                            or value.get("command") != [] or value.get("codex_thread_id")
                            or idx in current.rejected_agents or idx in current.stale_synthesis_agents
                            or (self.control_dir / run_id / f"kill-agent-{idx:03d}").exists()
                            or progress.synthesis_sources.get(idx) != sources
                            or progress.synthesis_generations.get(idx) != progress.candidate_generation
                            or progress.synthesis_results.get(idx) != result_fingerprint(value)):
                            raise PluginRunError(f"AGENT-{idx:03d} is not an unchanged, unsubmitted synthesis failure")
                        fingerprints[idx] = failed_synthesis_preparation_fingerprint(root, idx, current.prompt)
                    return fingerprints

                fingerprints = bindings(run)
                self._require_persistent_worker_locked(run)
                context = _rt()._RunContext(threading.Event(), {idx: threading.Event() for idx in indices})
                _rt().validate_args(self._build_args(run, context, num_agents=len(indices)))
                checkpoint_path = self.state_dir / "workers" / f"{run_id}.json"
                checkpoint = read_json(checkpoint_path)
                if (checkpoint.get("run_id") != run_id or checkpoint.get("pid") != run.worker_pid
                    or checkpoint.get("protocol") != WORKER_PROTOCOL_VERSION
                    or checkpoint.get("alive") is not True or checkpoint.get("active") is not False
                    or checkpoint.get("operation") or checkpoint.get("operation_id") or not checkpoint.get("finished_at")
                    or checkpoint.get("error") or checkpoint.get("expired")
                    or any((self.state_dir / "workers" / "requests").glob(f"{run_id}-*.json"))
                    or read_json(worker_candidate_requests_path(self.state_dir, run_id)).get("requests")):
                    raise PluginRunError("The original synthesis worker is not durably idle")
                if bindings(run) != fingerprints:
                    raise PluginRunError("Synthesis changed during recovery validation")
                identity = result_fingerprint({key: run.to_dict()[key] for key in (
                    "prompt", "config", "results", "conversation_id", "run_root", "artifact_token")})
                old_pid = run.worker_pid
                self._append_event_locked(run, {"type": "synthesis_preparation_runtime_refresh_requested",
                    "pid": old_pid, "indices": indices, "fingerprints": fingerprints})
            shutdown = _rt().FileSignal(self.control_dir / run_id / "shutdown")
            self._wait_for_worker_retirement(
                checkpoint_path,
                shutdown,
                old_pid,
                error_message="The idle synthesis owner did not retire; no replacement was started",
                require_shutdown_reason=False,
            )
            with self._lock:
                run = self._require_run_locked(run_id)
                self._refresh_events_locked(run, save=False)
                run.worker_pid, run.worker_state, run.worker_error = None, "stopped", ""
                self._worker_processes.pop(run_id, None)
                run.updated_at = _utc_now()
                self._save_state_locked(changed_run_ids={run_id})
            # A daemon predating this handoff can still cache the old Popen.
            # Let it observe the retired owner before publishing the new PID.
            if owner_retired is not None:
                owner_retired()
            with self._lock:
                run = self._require_run_locked(run_id)
                if (bindings(run) != fingerprints or identity != result_fingerprint({key: run.to_dict()[key] for key in (
                    "prompt", "config", "results", "conversation_id", "run_root", "artifact_token")})):
                    raise PluginRunError("The original synthesis changed while its owner retired")
                response = self._start_additional_batch(run, indices, set(indices), agent_role=AGENT_ROLE_SYNTHESIS,
                    synthesis_preparation_fingerprints=fingerprints)
                response["recovery_operation_id"] = run.worker_operation_id
                return response

    def resume_interrupted_batch(
        self, run_id: str, agents: Sequence[int], *, old_pid: int, old_operation_id: str,
    ) -> Dict[str, Any]:
        """Replace a verified dead supervisor without rebuilding accepted tasks."""
        indices = list(agents)
        if (type(old_pid) is not int or old_pid <= 0 or not isinstance(old_operation_id, str)
            or not re.fullmatch(re.escape(run_id) + r"-[A-Za-z0-9._-]+", old_operation_id)
            or not indices or any(type(idx) is not int or idx <= 0 for idx in indices)
            or len(set(indices)) != len(indices)):
            raise PluginRunError("Interrupted recovery requires exact owner and candidate identities")
        with self._run_operation_guard(run_id, "recover interrupted batch in place"):
            with self._lock:
                run = self._require_run_locked(run_id)
                checkpoint = read_json(self.state_dir / "workers" / f"{run_id}.json")
                control = self.control_dir / run_id
                if (
                    not self._detached_workers or run.status != "interrupted" or run.worker_state != "crashed"
                    or run.worker_pid is not None or run.worker_operation or run.finalized_agent is not None
                    or run.workspaces_deleted or run.codex_homes_deleted or pid_is_alive(old_pid)
                    or checkpoint.get("pid") != old_pid or checkpoint.get("run_id") != run_id
                    or checkpoint.get("protocol") != WORKER_PROTOCOL_VERSION
                    or checkpoint.get("operation_id") != old_operation_id
                    or checkpoint.get("operation") not in {"initial", "retry", "more"}
                    or checkpoint.get("active") is not True or checkpoint.get("expired")
                    or checkpoint.get("error") or (control / "stop").exists()
                    or any(other.workspace == run.workspace and other.created_at > run.created_at
                           for other in self._runs.values())
                    or read_json(worker_candidate_requests_path(self.state_dir, run_id)).get("requests")
                    or self._finalization_journal_path(run).exists()
                ):
                    raise PluginRunError("Interrupted recovery requires the original dead owner and no newer operation or stop")
                unfinished = {idx for idx, status in run.agent_statuses.items()
                    if normalize_agent_role(run.agent_roles.get(idx)) == AGENT_ROLE_CANDIDATE and status != "success"}
                if unfinished != set(indices):
                    raise PluginRunError("Interrupted recovery must cover exactly the unfinished original candidates")
                run_root = self._validated_run_root(run)
                fingerprints = {}
                for idx in indices:
                    result = run.results.get(idx)
                    if (idx in run.rejected_agents or (control / f"kill-agent-{idx:03d}").exists()
                        or (result is not None and result.get("status") not in {"failed", "error", "interrupted"})):
                        raise PluginRunError(f"AGENT-{idx:03d} is stopped, rejected or already finished")
                    workspace = agent_execution_workspace(self._workspace_for_run(run), run_root / "workspaces", idx,
                        str(run.config.get("workspace_mode") or "isolated"))
                    command, home, fingerprint = retained_execution_preparation(run_root, idx, workspace, run.prompt)
                    if result is not None and (result.get("command") != command
                        or result.get("codex_home") != str(home) or result.get("workspace_dir") != str(workspace)):
                        raise PluginRunError(f"AGENT-{idx:03d} result and original receipt differ")
                    fingerprints[idx] = fingerprint
                requests = list((self.state_dir / "workers" / "requests").glob(f"{run_id}-*.json"))
                if (len(requests) != 1 or requests[0].is_symlink()
                    or requests[0].stem != old_operation_id):
                    raise PluginRunError("The retired supervisor must have exactly its original in-flight request")
                request = read_json(requests[0])
                original = request.get("run") or {}
                if (request.get("protocol") != WORKER_PROTOCOL_VERSION
                    or request.get("operation_id") != old_operation_id
                    or request.get("operation") != checkpoint.get("operation")
                    or original.get("run_root") not in ({"", run.run_root}
                        if request.get("operation") == "initial" else {run.run_root})
                    or any(original.get(key) != run.to_dict().get(key)
                           for key in ("run_id", "workspace", "conversation_id", "prompt", "config", "artifact_token"))):
                    raise PluginRunError("The retired operation no longer belongs to this original task")
                _rt().validate_args(self._build_args(run, _rt()._RunContext(threading.Event(),
                    {idx: threading.Event() for idx in indices}), num_agents=len(indices)))
                if (control / "stop").exists():
                    raise PluginRunError("The user stopped this run during recovery preflight")
                archive = self.state_dir / "workers" / "retired" / old_operation_id
                archive.mkdir(parents=True, exist_ok=False)
                os.replace(requests[0], archive / requests[0].name)
                self._append_event_locked(run, {"type": "interrupted_execution_runtime_refresh",
                    "pid": old_pid, "operation_id": old_operation_id, "indices": indices,
                    "fingerprints": fingerprints, "retained_request": str(archive)})
                run.worker_state, run.worker_error = "stopped", ""
                self._worker_processes.pop(run_id, None)
                response = self._start_additional_batch(run, indices, set(indices),
                    retained_execution_fingerprints=fingerprints)
                response["recovery_operation_id"] = run.worker_operation_id
                return response

    def recover_configuration_failures(self, run_id: str, agents: Sequence[int]) -> Dict[str, Any]:
        """Start the original prepared synthesis input that never reached Codex."""
        indices = list(agents)
        if not indices or any(type(idx) is not int or idx <= 0 for idx in indices) or len(set(indices)) != len(indices):
            raise PluginRunError("Recovery requires distinct positive synthesis indices")
        with self._run_operation_guard(run_id, "recover pre-input configuration failures"):
            with self._lock:
                run = self._require_run_locked(run_id)
                self._refresh_events_locked(run, save=False)
                control = self.control_dir / run_id
                if (not self._detached_workers or run.status != "completed" or run.worker_state != "stopped"
                    or run.worker_pid is not None or run.worker_operation or run.finalized_agent is not None
                    or run.finalizing_agent is not None or run.workspaces_deleted or run.codex_homes_deleted
                    or (control / "stop").exists() or self._finalization_journal_path(run).exists()
                    or any(other.workspace == run.workspace and other.created_at > run.created_at for other in self._runs.values())):
                    raise PluginRunError("Configuration recovery requires the latest completed run with a retired owner")
                checkpoint = read_json(self.state_dir / "workers" / f"{run_id}.json")
                pid = checkpoint.get("pid")
                if (checkpoint.get("run_id") != run_id or checkpoint.get("protocol") != WORKER_PROTOCOL_VERSION
                    or checkpoint.get("alive") is not False or checkpoint.get("active") is not False
                    or checkpoint.get("stop_reason") != "shutdown" or checkpoint.get("operation")
                    or checkpoint.get("operation_id") or type(pid) is not int or pid <= 0 or pid_is_alive(pid)
                    or any((self.state_dir / "workers" / "requests").glob(f"{run_id}-*.json"))):
                    raise PluginRunError("The original owner has not durably exited")
                root = self._validated_run_root(run)
                fingerprints = {}
                for idx in indices:
                    result = run.results.get(idx) or {}
                    meta = root / "meta" / f"agent_{idx:03d}"
                    if (result.get("role") != AGENT_ROLE_SYNTHESIS or result.get("status") != "failed"
                        or idx in run.rejected_agents or idx in run.stale_synthesis_agents
                        or (control / f"kill-agent-{idx:03d}").exists()
                        or not configuration_failed_before_input(meta, read_json(meta / "execution_recovery.json"))):
                        raise PluginRunError(f"AGENT-{idx:03d} is not a pre-input configuration failure")
                    workspace = agent_execution_workspace(self._workspace_for_run(run), root / "workspaces", idx,
                        str(run.config.get("workspace_mode") or "isolated"))
                    command, home, fingerprint = retained_execution_preparation(root, idx, workspace, run.prompt,
                        expected_role=AGENT_ROLE_SYNTHESIS)
                    if result.get("command") != command or result.get("codex_home") != str(home) or result.get("workspace_dir") != str(workspace):
                        raise PluginRunError("Original configuration failure identity changed")
                    fingerprints[idx] = fingerprint
                self._append_event_locked(run, {"type": "configuration_recovery_requested", "indices": indices})
                response = self._start_additional_batch(run, indices, set(indices), agent_role=AGENT_ROLE_SYNTHESIS,
                    retained_execution_fingerprints=fingerprints)
                response["recovery_operation_id"] = run.worker_operation_id
                return response

    def resume_external_shutdown_agents(
        self, run_id: str, agents: Sequence[int],
    ) -> Dict[str, Any]:
        """Resume accepted Agents stopped by a verified external shutdown."""
        indices = list(agents)
        if (not indices or any(type(idx) is not int or idx <= 0 for idx in indices)
            or len(set(indices)) != len(indices)):
            raise PluginRunError("External shutdown recovery requires distinct positive Agent indices")
        with self._run_operation_guard(run_id, "resume externally shutdown Agents"):
            with self._lock:
                run = self._require_run_locked(run_id)
                self._refresh_events_locked(run, save=False)
                control = self.control_dir / run_id
                if (
                    not self._detached_workers or run.status != "cancelled"
                    or run.completion_reason != "cancelled" or run.worker_state != "stopped"
                    or run.worker_pid is not None or run.worker_operation
                    or run.finalized_agent is not None or run.finalizing_agent is not None
                    or run.workspaces_deleted or run.codex_homes_deleted
                    or self._finalization_journal_path(run).exists()
                    or any(other.workspace == run.workspace and other.created_at > run.created_at
                           for other in self._runs.values())
                ):
                    raise PluginRunError("External shutdown recovery requires the original latest idle run")
                run_snapshot = ManagedRun.from_dict(run.to_dict())
                run_root = self._validated_run_root(run)
                workspace_path = self._workspace_for_run(run)
                event_path = self._events.event_path(run_id)
            # Scan JSONL event log and verify retained receipts OUTSIDE self._lock.
            checkpoint = read_json(self.state_dir / "workers" / f"{run_id}.json")
            old_pid = checkpoint.get("pid")
            if (checkpoint.get("run_id") != run_id or checkpoint.get("protocol") != WORKER_PROTOCOL_VERSION
                or checkpoint.get("alive") is not False or checkpoint.get("active") is not False
                or checkpoint.get("stop_reason") != "shutdown" or checkpoint.get("exit_code") != 130
                or type(old_pid) is not int or old_pid <= 0 or pid_is_alive(old_pid)
                or checkpoint.get("operation") or checkpoint.get("operation_id")
                or any((self.state_dir / "workers" / "requests").glob(f"{run_id}-*.json"))):
                raise PluginRunError("External shutdown owner has not durably exited")
            # SIGTERM writes both signals from the retiring worker. A user
            # stop is written by the controller and also has a durable event.
            for name in ("stop", "shutdown"):
                path = control / name
                if not path.is_file() or path.read_text(encoding="utf-8").strip() != str(old_pid):
                    raise PluginRunError("Stop signals do not belong to the retired shutdown owner")
            saw_cancelled_finish = False
            saw_shutdown = False
            saw_user_stop = False
            try:
                with event_path.open(encoding="utf-8") as stream:
                    for line in stream:
                        try:
                            event = json.loads(line)
                        except (TypeError, ValueError):
                            continue
                        kind = event.get("type")
                        if kind in {"run_stop_requested", "agent_stop_requested"}:
                            saw_user_stop = True
                        if kind in {"run_finished", "batch_finished"} and event.get("cancelled") is True:
                            saw_cancelled_finish = True
                        if (kind == "plugin_worker_stopped" and event.get("reason") == "shutdown"
                            and event.get("pid") == old_pid):
                            saw_shutdown = True
            except OSError as exc:
                raise PluginRunError(f"Cannot verify external shutdown evidence: {exc}") from exc
            if not saw_cancelled_finish or not saw_shutdown or saw_user_stop:
                raise PluginRunError("The run does not contain exclusive external shutdown evidence")

            roles = set()
            fingerprints: Dict[int, str] = {}
            for idx in indices:
                result = run_snapshot.results.get(idx) or {}
                role = normalize_agent_role(result.get("role", run_snapshot.agent_roles.get(idx)))
                status = str(result.get("status") or run_snapshot.agent_statuses.get(idx) or "")
                if role not in {AGENT_ROLE_CANDIDATE, AGENT_ROLE_SYNTHESIS} or status != "cancelled":
                    raise PluginRunError(f"AGENT-{idx:03d} is not an externally cancelled retained Agent")
                if idx in run_snapshot.rejected_agents or (control / f"kill-agent-{idx:03d}").exists():
                    raise PluginRunError(f"AGENT-{idx:03d} has an explicit stop or rejection and cannot be revived")
                meta = run_root / "meta" / f"agent_{idx:03d}"
                stop = meta / "execution_stop"
                if not stop.is_file() or stop.read_text(encoding="utf-8").strip() != "cancelled":
                    raise PluginRunError(f"AGENT-{idx:03d} is missing the external cancellation receipt")
                roles.add(role)
                workspace = agent_execution_workspace(
                    workspace_path, run_root / "workspaces", idx,
                    str(run_snapshot.config.get("workspace_mode") or "isolated"),
                )
                try:
                    command, home, fingerprint = retained_execution_preparation(
                        run_root, idx, workspace, run_snapshot.prompt,
                        expected_role=role, allow_external_shutdown=True,
                    )
                except (OSError, ValueError, TypeError) as exc:
                    raise PluginRunError(
                        f"AGENT-{idx:03d} cannot resume its retained execution: {exc}"
                    ) from exc
                if (result.get("command") != command
                    or result.get("workspace_dir") != str(workspace)
                    or result.get("codex_home") != str(home)):
                    raise PluginRunError(f"AGENT-{idx:03d} identity does not match its retained receipt")
                fingerprints[idx] = fingerprint

            if len(roles) != 1:
                raise PluginRunError("External shutdown recovery must target one Agent role at a time")
            if (control / "stop").read_text(encoding="utf-8").strip() != str(old_pid) or any(
                (control / f"kill-agent-{idx:03d}").exists() for idx in indices
            ):
                raise PluginRunError("The user stopped an Agent during recovery preflight")
            role = next(iter(roles))
            with self._lock:
                run = self._require_run_locked(run_id)
                # This run-level signal is the retired supervisor's shutdown
                # latch. User stop was ruled out from the durable event log above.
                _rt().FileSignal(control / "stop").clear()
                self._append_event_locked(run, {
                    "type": "external_shutdown_recovery_requested",
                    "indices": indices,
                    "role": role,
                })
                response = self._start_additional_batch(
                    run, indices, set(indices), agent_role=role,
                    retained_execution_fingerprints=fingerprints,
                    external_shutdown_recovery=True,
                )
                response["recovery_operation_id"] = run.worker_operation_id
                return response

    def _retry_agent(
        self, run_id: str, agent: int, *, refresh_startup_runtime: bool = False,
    ) -> Dict[str, Any]:
        agent = int(agent)
        fingerprint = None
        retained_executions = None
        with self._lock:
            run = self._require_run_locked(run_id)
            if run.status in FINAL_RUN_STATES or run.finalized_agent is not None:
                raise PluginRunError(f"PCR run {run_id} is already {run.status}")
            result = run.results.get(agent)
            status = str(
                (result or {}).get("status")
                or run.agent_statuses.get(agent)
                or ""
            )
            if status not in {
                "failed",
                "error",
                "killed",
                "cancelled",
                "interrupted",
            }:
                raise PluginRunError(
                    f"AGENT-{agent:03d} cannot be retried from status {status or 'unknown'}"
                )
            role = normalize_agent_role(
                (result or {}).get("role", run.agent_roles.get(agent))
            )
            root = self._validated_run_root(run)
            workspace_base = self._workspace_for_run(run)
            workspace_mode = str(run.config.get("workspace_mode") or "isolated")
            prompt = run.prompt
        if refresh_startup_runtime:
            fingerprint = self._retire_failed_startup_worker(run_id, agent)
        else:
            receipt_path = root / "meta" / f"agent_{agent:03d}" / "execution_recovery.json"
            receipt = read_json(receipt_path)
            pid = receipt.get("native_pid")
            if type(pid) is int and pid > 0 and pid_is_alive(pid):
                raise PluginRunError(f"AGENT-{agent:03d} still has a native execution owner; retry would duplicate its input")
            workspace = agent_execution_workspace(
                workspace_base, root / "workspaces", agent, workspace_mode
            )
            try:
                _, _, retained = retained_execution_preparation(
                    root, agent, workspace, prompt, expected_role=role
                )
            except (OSError, ValueError, TypeError) as exc:
                raise PluginRunError(f"AGENT-{agent:03d} cannot resume its original session and workspace; no new task was started: {exc}") from exc
            retained_executions = {agent: retained}
        with self._lock:
            run = self._require_run_locked(run_id)
            return self._start_additional_batch(
                run,
                [agent],
                {agent},
                agent_role=role,
                retained_startup_fingerprint=fingerprint,
                retained_execution_fingerprints=retained_executions,
                refresh_completed_synthesis=False,
            )

    def _retire_failed_startup_worker(self, run_id: str, agent: int) -> str:
        with self._lock:
            run = self._require_run_locked(run_id)
            if (
                not self._detached_workers or run.status != "completed"
                or run.worker_operation or self._worker_active_locked(run)
                or set(run.results) != {agent} or set(run.agent_statuses) != {agent}
                or run.config.get("workspace_mode") != "source"
                or not run.config.get("resume_session_id")
                or int(run.config.get("synthesis_agents") or 0)
            ):
                raise PluginRunError("Only a completed, pre-submission source resume can refresh its startup runtime")
            self._require_persistent_worker_locked(run)
            checkpoint_path = self.state_dir / "workers" / f"{run.run_id}.json"
            checkpoint = read_json(checkpoint_path)
            if (
                checkpoint.get("run_id") != run.run_id or checkpoint.get("pid") != run.worker_pid
                or checkpoint.get("protocol") != WORKER_PROTOCOL_VERSION
                or checkpoint.get("alive") is not True or checkpoint.get("active") is not False
                or checkpoint.get("operation") or checkpoint.get("operation_id")
                or checkpoint.get("last_operation") != "initial" or not checkpoint.get("finished_at")
                or checkpoint.get("error") or checkpoint.get("expired")
                or any((self.state_dir / "workers" / "requests").glob(f"{run.run_id}-*.json"))
                or read_json(worker_candidate_requests_path(self.state_dir, run.run_id)).get("requests")
                or self._finalization_journal_path(run).exists()
            ):
                raise PluginRunError("The original worker has not durably reached an idle startup failure")
            try:
                _command, _home, fingerprint = retained_resume_preparation(
                    self._validated_run_root(run), agent, self._workspace_for_run(run),
                    str(run.config["resume_session_id"]), run.prompt,
                )
                _rt().validate_args(self._build_args(run, _rt()._RunContext(threading.Event(), {agent: threading.Event()}), num_agents=1))
            except (OSError, ValueError, SystemExit) as exc:
                raise PluginRunError(f"Original startup could not be safely recovered: {exc}") from exc
            old_pid = run.worker_pid
            self._append_event_locked(run, {"type": "startup_runtime_refresh_requested", "idx": agent, "pid": old_pid})
        shutdown = _rt().FileSignal(self.control_dir / run_id / "shutdown")
        self._wait_for_worker_retirement(
            checkpoint_path,
            shutdown,
            old_pid,
            error_message="The idle worker did not retire; no replacement or Agent was started",
            require_shutdown_reason=True,
        )
        with self._lock:
            run = self._require_run_locked(run_id)
            # Its terminal event is durable before the idle checkpoint.
            # Consume it now, before marking the replacement operation busy.
            self._refresh_events_locked(run, save=False)
            run.worker_pid = None
            run.worker_state = "stopped"
            run.worker_error = ""
            self._worker_processes.pop(run.run_id, None)
            run.updated_at = _utc_now()
            self._save_state_locked(changed_run_ids={run.run_id})
            return fingerprint

    def recover_finalization(
        self,
        run_id: str,
        sync_was_applied: bool | None,
    ) -> Dict[str, Any]:
        operation = "finalization recovery"
        try:
            with RunOperationLock(self.locks_dir, run_id, operation), ExitStack() as recovery_leases:
                with self._lock:
                    run = self._require_run_locked(run_id)
                    if run.status != "sync_ambiguous" or run.finalized_agent is None:
                        raise PluginRunError(
                            f"PCR run {run_id} does not have an ambiguous sync-back"
                        )
                    use_worker = (
                        self._uses_persistent_worker(run)
                        and self._worker_available_locked(run)
                    )
                    self._claim_run_operation_locked(run_id, operation)
                try:
                    if sync_was_applied is None:
                        recovery_leases.enter_context(source_workspace_lease(self._workspace_for_run(run)))
                        journal_path = self._finalization_journal_path(run)
                        journal = read_json(journal_path)
                        proof = read_json(journal_path.with_name("sync-proof.json"))
                        if (not journal.get("sync_proof_id")
                                or proof.get("id") != journal.get("sync_proof_id")
                                or proof.get("agent") != run.finalized_agent
                                or proof.get("run_id") != run_id):
                            raise PluginRunError("This interrupted save has no verification record. "
                                                 "Your files were not changed; inspect the result before manual recovery.")
                        try:
                            verify_sync_receipt(proof.get("receipt", {}), self._workspace_for_run(run))
                        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                            raise PluginRunError(str(exc)) from exc
                        sync_was_applied = True
                    if use_worker:
                        with self._lock:
                            operation_id = self._queue_persistent_operation_locked(
                                run,
                                "recover_finalization",
                                {"sync_was_applied": bool(sync_was_applied)},
                            )
                        response = self._wait_for_persistent_operation(
                            run_id,
                            operation_id,
                            45.0,
                        )
                        with self._lock:
                            run = self._require_run_locked(run_id)
                            summary = self._run_summary_locked(run)
                        if response is None:
                            summary["operation_pending"] = True
                        return summary
                    return self._recover_finalization(run_id, sync_was_applied)
                finally:
                    with self._lock:
                        self._release_run_operation_locked(run_id, operation)
        except RuntimeError as exc:
            raise PluginRunError(str(exc)) from exc

    def _recover_finalization(
        self,
        run_id: str,
        sync_was_applied: bool,
    ) -> Dict[str, Any]:
        with self._lock:
            run = self._require_run_locked(run_id)
            if run.status != "sync_ambiguous" or run.finalized_agent is None:
                raise PluginRunError(
                    f"PCR run {run_id} does not have an ambiguous sync-back"
                )
            agent = run.finalized_agent
            if sync_was_applied:
                self._write_finalization_journal(
                    run,
                    phase="sync_complete",
                    agent=agent,
                    synced_back=True,
                    recovered=True,
                )
                run.synced_back = True
                run.status = "cleanup_failed"
                run.error = (
                    "Sync-back was confirmed. Call pcr_accept_agent for the "
                    "same Agent to finish cleanup without syncing again."
                )
            else:
                self._write_finalization_journal(
                    run,
                    phase="sync_not_applied",
                    agent=agent,
                    synced_back=False,
                    recovered=True,
                )
                run.finalized_agent = None
                run.synced_back = False
                run.status = "completed"
                run.error = ""
            run.updated_at = _utc_now()
            self._append_event_locked(
                run,
                {
                    "type": "finalization_recovered",
                    "idx": agent,
                    "sync_was_applied": bool(sync_was_applied),
                },
            )
            self._save_state_locked()
            return self._run_summary_locked(run)

