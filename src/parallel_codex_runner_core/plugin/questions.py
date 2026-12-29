"""Agent question inspection, reply routing, and idle async-answer dispatch."""

from __future__ import annotations

import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Sequence

from ..agent_questions import QuestionError, QuestionStore
from ..run_statuses import TERMINAL_AGENT_STATUSES
from .constants import (
    FINAL_RUN_STATES,
)
from .errors import PluginRunError
from .lifecycle import (
    FileSignal,
    new_worker_operation_id,
    pid_is_alive,
    read_json,
    worker_candidate_requests_path,
    worker_status_path,
)
from .state import ManagedRun, utc_now as _utc_now


def _rt() -> Any:
    return sys.modules["parallel_codex_runner_core.plugin_runtime"]


class PluginQuestionsMixin:
    def _question_store(self, run: ManagedRun, agent: int) -> QuestionStore:
        directory = self._agent_meta_file(run, agent, "agent_questions.sqlite3").parent
        if directory.is_symlink() or directory.parent.is_symlink():
            raise PluginRunError("Agent question directory was replaced by a symbolic link")
        return QuestionStore(directory)

    def _questions_if_present(self, run: ManagedRun, agent: int, *,
                              import_output: bool = True) -> QuestionStore | None:
        if not run.run_root:
            return None
        directory = Path(run.run_root) / "meta" / f"agent_{agent:03d}"
        if not directory.is_dir():
            return None
        existing = any((directory / name).exists() for name in ("agent_questions.sqlite3", "agent_async_questions.sqlite3"))
        if not existing and self._question_stopped_locked(run, agent):
            return None
        if not existing and run.config.get("supports_agent_questions") is not True:
            return None
        try:
            store = self._question_store(run, agent)
        except PluginRunError:
            if not existing:
                return None
            raise
        if not import_output:
            return store
        if run.config.get("supports_agent_questions") is True:
            store.import_async_output(store.directory / "stdout.log")
        return store if store.path.exists() or store.async_path.exists() else None

    def _populate_question_metadata(self, run_id: str, agents: Sequence[Dict[str, Any]], *,
                                    include_requests: bool = False) -> None:
        # Importing legacy questions and opening SQLite can wait on an owner.
        # Keep that per-Agent I/O out of the lock shared by every workspace.
        for summary in agents:
            agent = int(summary["agent"])
            with self._lock:
                run = self._runs.get(run_id)
                if run is None:
                    raise PluginRunError(f"Unknown PCR run: {run_id}")
                root = run.run_root
                store = self._questions_if_present(run, agent, import_output=False)
                import_output = run.config.get("supports_agent_questions") is True
            pending = blocking = 0
            requests = []
            if store is not None:
                if import_output:
                    store.import_async_output(store.directory / "stdout.log")
                pending, blocking = store.pending_count(), store.blocking_count()
                if include_requests:
                    requests = store.snapshot()
            with self._lock:
                current = self._runs.get(run_id)
                if current is None or current.run_root != root:
                    raise PluginRunError("The original Agent changed while reading questions")
                stopped = self._question_stopped_locked(current, agent)
                summary["pending_question_count"] = 0 if stopped else pending
                summary["blocking_question_count"] = 0 if stopped else blocking
                if include_requests:
                    summary["input_requests"] = [
                        self._question_snapshot_locked(current, agent, record) for record in requests
                    ]

    def _question_stopped_locked(self, run: ManagedRun, agent: int) -> bool:
        return (run.finalized_agent is not None or run.finalizing_agent is not None
            or run.status in FINAL_RUN_STATES | {"stopping", "finalizing"}
            or agent in run.rejected_agents or (self.control_dir / run.run_id / "stop").exists()
            or (self.control_dir / run.run_id / f"kill-agent-{agent:03d}").exists()
            or any(other.continued_from_run_id == run.run_id and other.continued_from_agent == agent
                   for other in self._runs.values()))

    def _question_snapshot_locked(self, run: ManagedRun, agent: int, record: dict[str, Any]) -> dict[str, Any]:
        if record["state"] == "open" and self._question_stopped_locked(run, agent):
            return {**record, "state": "invalidated"}
        return record

    def _async_answer_candidate_agents_locked(self, run: ManagedRun) -> list[int]:
        if (not self._detached_workers or run.run_id in self._async_answer_dispatching or self._closed
            or self._async_answer_retry_after.get(run.run_id, 0) > time.monotonic()
            or run.finalized_agent is not None or run.finalizing_agent is not None or run.worker_error
            or (self.control_dir / run.run_id / "stop").exists()):
            return []
        return [
            idx for idx in run.agent_statuses
            if not self._question_stopped_locked(run, idx)
        ]

    def _probe_and_spawn_async_answer(
        self,
        run_id: str,
        run_root: str,
        candidate_agents: Sequence[int],
    ) -> None:
        for idx in candidate_agents:
            directory = Path(run_root or "/nonexistent") / "meta" / f"agent_{idx:03d}"
            store = QuestionStore(directory)
            if not store.async_path.exists() or not store.queued_async():
                continue
            with self._lock:
                if self._closed or run_id in self._async_answer_dispatching:
                    return
                self._async_answer_dispatching.add(run_id)

            def dispatch(target_run_id: str = run_id, agent: int = idx) -> None:
                try:
                    self._dispatch_idle_async_answer(target_run_id, agent)
                except (PluginRunError, QuestionError, OSError, ValueError) as error:
                    self._async_answer_retry_after[target_run_id] = time.monotonic() + 60
                    logging.getLogger(__name__).warning("Async answer for %s is preserved but not delivered: %s", target_run_id, error)
                finally:
                    with self._lock:
                        self._async_answer_dispatching.discard(target_run_id)

            threading.Thread(target=dispatch, name="pcr-async-answer", daemon=True).start()
            return

    def _schedule_async_answers_locked(self, run: ManagedRun) -> None:
        with self._lock:
            candidates = self._async_answer_candidate_agents_locked(run)
            run_id = run.run_id
            run_root = run.run_root or "/nonexistent"
        if candidates:
            self._probe_and_spawn_async_answer(run_id, run_root, candidates)

    @staticmethod
    def _wait_for_worker_retirement(
        checkpoint_path: Path,
        shutdown: FileSignal,
        old_pid: int | None,
        *,
        timeout: float = 10.0,
        error_message: str,
        require_shutdown_reason: bool = True,
    ) -> dict[str, Any]:
        """Signal and wait for an idle worker to exit WITHOUT holding global _lock."""
        shutdown.set()
        deadline = time.monotonic() + max(0.1, timeout)
        while time.monotonic() < deadline:
            stopped = read_json(checkpoint_path)
            if (
                stopped.get("pid") == old_pid
                and stopped.get("alive") is False
                and stopped.get("active") is False
            ):
                if require_shutdown_reason and stopped.get("stop_reason") != "shutdown":
                    raise PluginRunError(
                        "The idle worker did not acknowledge the requested retirement"
                    )
                if stopped.get("stop_reason") == "shutdown":
                    return stopped
            time.sleep(0.05)
        shutdown.clear()
        raise PluginRunError(error_message)

    def _dispatch_idle_async_answer(self, run_id: str, agent: int) -> None:
        with self._run_operation_guard(run_id, "deliver original async answer"):
            with self._lock:
                run = self._require_run_locked(run_id)
                if (run.status != "completed" or self._worker_active_locked(run) or run.worker_operation
                    or self._question_stopped_locked(run, agent) or run.agent_statuses.get(agent) != "success"):
                    raise PluginRunError("The original Agent is not at an unstopped, unchanged idle answer boundary")
                store = self._question_store(run, agent)
                self._require_persistent_worker_locked(run)
                old_pid = run.worker_pid
                checkpoint_path = worker_status_path(self.state_dir, run_id)
                old_process = self._worker_processes.pop(run_id, None)
            # Perform SQLite/JSON checks and worker retirement poll OUTSIDE self._lock.
            pending = store.queued_async()
            if not pending:
                return
            record = pending[0]
            recovery = read_json(store.directory / "execution_recovery.json")
            if (recovery.get("stage") != "completed" or recovery.get("thread_id") != record["thread_id"]
                or type(recovery.get("native_pid")) is not int or pid_is_alive(recovery.get("native_pid"))):
                raise PluginRunError("The original native execution has not durably completed")
            checkpoint = read_json(checkpoint_path)
            if (checkpoint.get("pid") != old_pid or checkpoint.get("run_id") != run_id
                or checkpoint.get("active") is not False or checkpoint.get("alive") is not True
                or checkpoint.get("operation") or checkpoint.get("operation_id") or not checkpoint.get("finished_at")
                or checkpoint.get("error") or checkpoint.get("expired")
                or any((self.state_dir / "workers" / "requests").glob(f"{run_id}-*.json"))
                or read_json(worker_candidate_requests_path(self.state_dir, run_id)).get("requests")):
                raise PluginRunError("The existing owner is not durably idle")
            shutdown = FileSignal(self.control_dir / run_id / "shutdown")
            self._wait_for_worker_retirement(
                checkpoint_path,
                shutdown,
                old_pid,
                error_message="The idle owner did not retire; no reply execution was started",
                require_shutdown_reason=False,
            )
            if old_process is not None:
                old_process.wait(timeout=5)
            with self._lock:
                run = self._require_run_locked(run_id)
                self._refresh_events_locked(run, save=False)
                previous = run.results.get(agent)
                if not previous or store.get(record["id"])["delivery"] != "queued":
                    raise PluginRunError("The original result or answer changed before dispatch")
                run.worker_pid = None
                run.worker_state = "busy"
                run.worker_operation = "async_answer"
                run.worker_operation_id = new_worker_operation_id(run_id)
                run.worker_started_at = _utc_now()
                run.worker_deadline = self._next_worker_deadline()
                operation_id = run.worker_operation_id
                request = {"run": run.to_dict(), "indices": [agent], "request_id": record["id"],
                    "previous_result": dict(previous), "agent_role": run.agent_roles.get(agent, "candidate")}
            process, _ = _rt().spawn_worker(
                self.state_dir,
                run_id,
                "async_answer",
                request,
                operation_id=operation_id,
                wait_for_publication=True,
            )
            with self._lock:
                run = self._require_run_locked(run_id, refresh_events=False)
                self._worker_processes[run_id] = process
                run.worker_pid = process.pid
                self._append_event_locked(run, {"type": "async_answer_started", "idx": agent,
                    "request_id": record["id"], "previous_result": previous})
                run.updated_at = _utc_now()
                self._save_state_locked(changed_run_ids={run_id})

    def get_question(self, run_id: str, agent: int, request_id: str) -> Dict[str, Any]:
        self._reconcile_read_events(run_id)
        with self._lock:
            run = self._require_run_locked(run_id, refresh_events=False)
            if agent not in run.agent_statuses and agent not in run.results:
                raise PluginRunError(f"AGENT-{agent:03d} does not belong to {run_id}")
            root = run.run_root
            store = self._question_store(run, agent)
        record = store.get(request_id)
        with self._lock:
            run = self._runs.get(run_id)
            if run is None or run.run_root != root:
                raise PluginRunError("The original Agent changed while reading its answer receipt")
            return {"run_id": run_id, "agent": agent, "request": self._question_snapshot_locked(run, agent, record)}

    def answer_question(self, run_id: str, agent: int, request_id: str,
                        connection_id: str, answer_id: str, answers: dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            run = self._require_run_locked(run_id)
            if agent not in run.agent_statuses and agent not in run.results:
                raise PluginRunError(f"AGENT-{agent:03d} does not belong to {run_id}")
            store = self._questions_if_present(run, agent) or self._question_store(run, agent)
            asynchronous = store.get(request_id).get("kind") == "async"
            if (self._question_stopped_locked(run, agent) or run.agent_statuses.get(agent) in TERMINAL_AGENT_STATUSES and not (
                    asynchronous and run.status in {"running", "completed"} and run.agent_statuses.get(agent) == "success")
                or (self.control_dir / run_id / "stop").exists()
                or (self.control_dir / run_id / f"kill-agent-{agent:03d}").exists()):
                raise QuestionError("The Agent has stopped; no answer was sent")
            result = store.answer(request_id, connection_id, answer_id, answers)
            schedule_run = run if (asynchronous and run.status == "completed") else None
        if schedule_run is not None:
            self._schedule_async_answers_locked(schedule_run)
        return {"run_id": run_id, "agent": agent, "request": result}

