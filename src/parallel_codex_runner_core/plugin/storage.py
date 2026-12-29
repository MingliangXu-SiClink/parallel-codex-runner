"""Storage accounting, retention maintenance, event-log pruning, and cleanup."""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Sequence

from ..app import format_storage_bytes
from ..paths import is_relative_to
from .artifacts import ArtifactError
from .constants import (
    ACTIVE_RUN_STATES,
    FINAL_RUN_STATES,
    MAX_STORAGE_SUMMARY_RUNS,
    UNMANAGED_STORAGE_CACHE_SECONDS,
    RUN_ID_PATTERN,
)
from .errors import PluginRunError
from .lifecycle import (
    EVENT_LOG_PRUNE_MIN_AGE_SECONDS,
    FileSignal,
    RunOperationLock,
    deadline_timestamp,
    utc_deadline,
)
from .state import ManagedRun, utc_now as _utc_now


def _rt() -> Any:
    return sys.modules["parallel_codex_runner_core.plugin_runtime"]


class PluginStorageMixin:
    def _reserved_storage_locked(self) -> int:
        return sum(
            run.estimated_bytes
            for run in self._runs.values()
            if not (run.workspaces_deleted and run.codex_homes_deleted)
        )

    def _cleanup_run_artifacts_locked(
        self,
        run: ManagedRun,
        *,
        preserve_diffs: bool,
    ) -> None:
        if not run.run_root:
            run.workspaces_deleted = True
            run.codex_homes_deleted = True
            return
        if preserve_diffs:
            try:
                self._artifacts.persist_successful_diffs(run)
            except ArtifactError as exc:
                raise PluginRunError(
                    f"Cannot preserve completed Agent diffs before cleanup: {exc}"
                ) from exc
        workspace = self._workspace_for_run(run)
        workspaces_root = self._workspaces_root_for_run(run)
        if workspaces_root.exists():
            _rt().cleanup_workspace_copies(workspace, workspaces_root)
        run.workspaces_deleted = not workspaces_root.exists()
        try:
            run.codex_homes_deleted = self._artifacts.remove_codex_homes(run)
        except ArtifactError as exc:
            raise PluginRunError(str(exc)) from exc

    def _validated_state_parent(self, parent: Path) -> Path:
        if parent.is_symlink():
            raise PluginRunError(f"Plugin state directory was replaced by a symlink: {parent}")
        resolved = parent.resolve()
        if resolved == self.state_dir or not is_relative_to(resolved, self.state_dir):
            raise PluginRunError(f"Refusing to clean an unverified state path: {parent}")
        return resolved

    def _remove_owned_state_path(
        self,
        path: Path,
        parent: Path,
        *,
        directory: bool = False,
    ) -> None:
        verified_parent = self._validated_state_parent(parent)
        if path.parent.resolve() != verified_parent:
            raise PluginRunError(f"Refusing to clean an unverified state path: {path}")
        if path.is_symlink():
            path.unlink()
            return
        if not path.exists():
            return
        if directory:
            if not path.is_dir():
                raise PluginRunError(f"Expected a plugin state directory: {path}")
            shutil.rmtree(path)
            return
        if not path.is_file():
            raise PluginRunError(f"Expected a plugin state file: {path}")
        path.unlink()

    def _purge_retained_artifacts_locked(self, run: ManagedRun) -> None:
        operation = "retained artifact cleanup"
        try:
            with RunOperationLock(self.locks_dir, run.run_id, operation):
                if not self._artifacts.remove_run_root(run):
                    raise PluginRunError(
                        f"Could not remove retained run artifacts for {run.run_id}"
                    )

                self._remove_owned_state_path(
                    self.control_dir / run.run_id,
                    self.control_dir,
                    directory=True,
                )
                workers_dir = self.state_dir / "workers"
                self._remove_owned_state_path(
                    workers_dir / f"{run.run_id}.json",
                    workers_dir,
                )
                requests_dir = workers_dir / "requests"
                self._validated_state_parent(requests_dir)
                if requests_dir.exists():
                    for request in requests_dir.glob(f"{run.run_id}-*.json"):
                        self._remove_owned_state_path(request, requests_dir)
                responses_dir = workers_dir / "responses"
                self._validated_state_parent(responses_dir)
                if responses_dir.exists():
                    for response in responses_dir.glob(f"{run.run_id}-*.json"):
                        self._remove_owned_state_path(response, responses_dir)
                self._events.delete(run.run_id)
        except RuntimeError as exc:
            raise PluginRunError(str(exc)) from exc

        self._remove_owned_state_path(
            self.locks_dir / f"{run.run_id}.lock",
            self.locks_dir,
        )
        self._contexts.pop(run.run_id, None)
        process = self._worker_processes.pop(run.run_id, None)
        if process is not None:
            process.poll()

    @property
    def retains_history(self) -> bool:
        return self._retain_history_path.exists()

    def _next_worker_deadline(self) -> str:
        return utc_deadline(self.run_ttl_seconds) if self.run_ttl_seconds > 0 else ""

    def _run_maintenance(
        self,
        run_ids: Sequence[str] | None = None,
        *,
        refresh_events: bool = True,
    ) -> None:
        """Run lifecycle maintenance without holding global _lock across disk deletion or SQLite probes."""
        now = time.time()
        retain_history = self.retains_history
        expirable: list[ManagedRun] = []
        purgeable: list[ManagedRun] = []
        async_runs: list[ManagedRun] = []
        with self._lock:
            dirty = (
                self._event_dirty_runs.intersection(run_ids)
                if run_ids is not None
                else self._event_dirty_runs
            )
            changed_ids: set[str] = {
                run_id
                for run_id in dirty
                if run_id in self._runs
                and (refresh_events or self._runs[run_id].status not in ACTIVE_RUN_STATES)
            }
            changed = bool(changed_ids)
            runs = (
                list(self._runs.values())
                if run_ids is None
                else [self._runs[run_id] for run_id in run_ids if run_id in self._runs]
            )
            for run in runs:
                if refresh_events and (
                    run.status in ACTIVE_RUN_STATES | {"finalizing"} or run.worker_pid
                ):
                    if self._refresh_events_locked(run, save=False):
                        changed = True
                        changed_ids.add(run.run_id)
                if self._detect_worker_failure_locked(run):
                    changed = True
                    changed_ids.add(run.run_id)
                active = self._worker_active_locked(run)
                if not active and run.status == "completed":
                    self._schedule_review_locked(run)
                    async_runs.append(run)
                worker_alive = self._worker_alive_locked(run)
                deadline = deadline_timestamp(run.worker_deadline)
                if active and deadline is not None and now >= deadline:
                    FileSignal(self.control_dir / run.run_id / "stop").set()
                if run.status in ACTIVE_RUN_STATES and not active:
                    run.status = "interrupted"
                    run.error = "The detached PCR worker is no longer running"
                    run.worker_pid = None
                    run.updated_at = _utc_now()
                    changed = True
                    changed_ids.add(run.run_id)
                if retain_history:
                    if run.expires_at:
                        run.expires_at = ""
                        changed = True
                        changed_ids.add(run.run_id)
                    continue
                expires = deadline_timestamp(run.expires_at)
                if (
                    expires is not None
                    and now >= expires
                    and not active
                    and not worker_alive
                    and not (run.workspaces_deleted and run.codex_homes_deleted)
                    and run.run_id not in self._run_operations
                ):
                    expirable.append(ManagedRun.from_dict(run.to_dict()))
                elif (
                    expires is not None
                    and now >= expires + self.artifact_retention_seconds
                    and not active
                    and not worker_alive
                    and run.workspaces_deleted
                    and run.codex_homes_deleted
                    and run.status in FINAL_RUN_STATES | {"expired", "interrupted", "failed"}
                    and run.run_id not in self._run_operations
                ):
                    purgeable.append(ManagedRun.from_dict(run.to_dict()))
            if changed:
                self._save_state_locked(changed_run_ids=changed_ids or None)

        # Perform slow filesystem deletion and SQLite question probing outside self._lock.
        for run in async_runs:
            self._schedule_async_answers_locked(run)

        expired_outcomes: list[tuple[str, ManagedRun | None, str]] = []
        for snapshot in expirable:
            try:
                self._cleanup_run_artifacts_locked(snapshot, preserve_diffs=True)
                expired_outcomes.append((snapshot.run_id, snapshot, ""))
                expires = deadline_timestamp(snapshot.expires_at)
                next_status = (
                    snapshot.status
                    if snapshot.status in FINAL_RUN_STATES
                    else "expired"
                )
                if (
                    expires is not None
                    and now >= expires + self.artifact_retention_seconds
                    and snapshot.workspaces_deleted
                    and snapshot.codex_homes_deleted
                    and next_status
                    in FINAL_RUN_STATES | {"expired", "interrupted", "failed"}
                ):
                    purgeable.append(snapshot)
            except Exception as exc:  # noqa: BLE001
                expired_outcomes.append((snapshot.run_id, None, f"Expired artifact cleanup failed: {exc}"))

        purged_outcomes: list[tuple[str, bool, str]] = []
        for snapshot in purgeable:
            try:
                self._purge_retained_artifacts_locked(snapshot)
                purged_outcomes.append((snapshot.run_id, True, ""))
            except Exception as exc:  # noqa: BLE001
                purged_outcomes.append((snapshot.run_id, False, f"Retained artifact cleanup failed: {exc}"))

        with self._lock:
            post_changed = False
            post_changed_ids: set[str] = set()
            removed: set[str] = set()
            for run_id, snapshot, error in expired_outcomes:
                run = self._runs.get(run_id)
                if run is None:
                    continue
                if snapshot is not None:
                    run.workspaces_deleted = snapshot.workspaces_deleted
                    run.codex_homes_deleted = snapshot.codex_homes_deleted
                    if run.status not in FINAL_RUN_STATES:
                        run.status = "expired"
                    run.error = "" if run.status == "finalized" else run.error
                    run.updated_at = _utc_now()
                else:
                    run.error = error
                post_changed = True
                post_changed_ids.add(run_id)
            for run_id, ok, error in purged_outcomes:
                run = self._runs.get(run_id)
                if run is None:
                    continue
                if ok:
                    self._runs.pop(run_id, None)
                    self._contexts.pop(run_id, None)
                    process = self._worker_processes.pop(run_id, None)
                    if process is not None:
                        process.poll()
                    removed.add(run_id)
                    post_changed_ids.discard(run_id)
                else:
                    run.error = error
                    run.updated_at = _utc_now()
                    post_changed_ids.add(run_id)
                post_changed = True
            if post_changed:
                self._save_state_locked(
                    deleted_run_ids=removed,
                    changed_run_ids=post_changed_ids,
                )
            self._start_cleanup_worker_locked()
        if run_ids is None:
            self.prune_retained_event_logs()

    def prune_retained_event_logs(
        self,
        *,
        force: bool = False,
        now: float | None = None,
        min_interval_seconds: float = 300.0,
        orphan_grace_seconds: float = 600.0,
    ) -> int:
        """Prune old/oversized event logs for finalized/discarded/expired runs.

        Never touches active, completed, cancelled, interrupted, or failed runs,
        and never removes SQLite run records, final_message.md, or Codex history.
        All directory scanning and unlinking executes outside self._lock.
        """
        if self._closed:
            return 0
        if not self._event_prune_lock.acquire(blocking=force):
            return 0
        try:
            monotonic_now = time.monotonic()
            if not force and self._last_event_log_prune_at > 0 and (
                monotonic_now - self._last_event_log_prune_at < max(0.0, min_interval_seconds)
            ):
                return 0
            self._last_event_log_prune_at = monotonic_now
            return self._prune_retained_event_logs_serialized(
                now=now,
                orphan_grace_seconds=orphan_grace_seconds,
            )
        finally:
            self._event_prune_lock.release()

    def _prune_retained_event_logs_serialized(
        self,
        *,
        now: float | None = None,
        orphan_grace_seconds: float = 600.0,
    ) -> int:

        retention = self.event_log_retention_seconds
        max_bytes = self.event_log_max_bytes
        if retention <= 0 and max_bytes <= 0:
            return 0

        wall_now = time.time() if now is None else float(now)
        prunable_statuses = FINAL_RUN_STATES | {"expired"}

        with self._lock:
            self._sync_state_from_disk_locked()
            run_meta: dict[str, tuple[str, float, bool]] = {}
            for rid, run in self._runs.items():
                busy = (
                    rid in self._run_operations
                    or self._worker_active_locked(run)
                    or self._worker_alive_locked(run)
                )
                updated_ts = deadline_timestamp(run.updated_at)
                if updated_ts is None:
                    updated_ts = deadline_timestamp(run.created_at) or wall_now
                run_meta[rid] = (run.status, updated_ts, busy)

        # Group files in events_dir outside self._lock.
        grouped: dict[str, list[tuple[Path, int, float]]] = {}
        try:
            entries = list(self.events_dir.iterdir())
        except OSError:
            return 0
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_symlink() or not entry.is_file():
                    continue
                st = entry.stat()
            except OSError:
                continue
            rid = entry.name.split(".", 1)[0]
            if not rid or not RUN_ID_PATTERN.fullmatch(rid):
                continue
            grouped.setdefault(rid, []).append((entry, st.st_size, st.st_mtime))

        if not grouped:
            return 0

        orphan_candidates: list[tuple[str, list[Path], int]] = []
        terminal_runs: list[tuple[float, str, int]] = []
        for rid, files in grouped.items():
            total_size = sum(size for _, size, _ in files)
            newest_mtime = max(mtime for _, _, mtime in files)
            meta = run_meta.get(rid)
            if meta is None:
                if wall_now - newest_mtime >= max(0.0, orphan_grace_seconds):
                    orphan_candidates.append((rid, [p for p, _, _ in files], total_size))
                continue
            status, updated_ts, busy = meta
            if busy or status not in prunable_statuses:
                continue
            # Require both metadata updated_at and filesystem mtime to be old so
            # freshly written files or synthetic test fixtures are never pruned.
            effective_ts = max(updated_ts, newest_mtime)
            terminal_runs.append((effective_ts, rid, total_size))

        to_delete_runs: dict[str, int] = {}
        retained_terminal: list[tuple[float, str, int]] = []
        for effective_ts, rid, total_size in terminal_runs:
            age = wall_now - effective_ts
            if retention > 0 and age >= retention:
                to_delete_runs[rid] = total_size
            else:
                retained_terminal.append((effective_ts, rid, total_size))

        if max_bytes > 0 and retained_terminal:
            retained_total = sum(size for _, _, size in retained_terminal)
            if retained_total > max_bytes:
                min_cap_age = (
                    min(EVENT_LOG_PRUNE_MIN_AGE_SECONDS, retention)
                    if retention > 0
                    else EVENT_LOG_PRUNE_MIN_AGE_SECONDS
                )
                for effective_ts, rid, total_size in sorted(retained_terminal, key=lambda item: item[0]):
                    if retained_total <= max_bytes:
                        break
                    if wall_now - effective_ts < min_cap_age:
                        continue
                    to_delete_runs[rid] = total_size
                    retained_total -= total_size

        freed_bytes = 0
        # Re-verify orphans under self._lock before removing.
        if orphan_candidates:
            with self._lock:
                self._sync_state_from_disk_locked()
                live_ids = set(self._runs) | set(self._run_operations)
            for rid, paths, total_size in orphan_candidates:
                if rid in live_ids:
                    continue
                for path in paths:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                freed_bytes += total_size

        for rid, total_size in to_delete_runs.items():
            with self._lock:
                run = self._runs.get(rid)
                if (
                    run is None
                    or run.status not in prunable_statuses
                    or rid in self._run_operations
                    or self._worker_active_locked(run)
                    or self._worker_alive_locked(run)
                ):
                    continue
            try:
                self._events.delete(rid)
                freed_bytes += total_size
            except OSError:
                continue

        if freed_bytes > 0:
            logging.getLogger(__name__).info(
                "Pruned retained event logs: freed %.1f MB across %d run(s)",
                freed_bytes / (1024 * 1024),
                len(to_delete_runs) + len(orphan_candidates),
            )
        return freed_bytes

    def _run_maintenance_locked(
        self,
        run_ids: Sequence[str] | None = None,
        *,
        refresh_events: bool = True,
    ) -> None:
        self._run_maintenance(run_ids, refresh_events=refresh_events)

    def _start_cleanup_worker_locked(self) -> None:
        if (
            self._closed
            or not self._detached_workers
            or self._cleanup_thread is not None
            or not any(run.cleanup_pending for run in self._runs.values())
        ):
            return
        self._cleanup_thread = threading.Thread(
            target=self._cleanup_worker_main,
            name="pcr-candidate-cleanup",
            daemon=True,
        )
        self._cleanup_thread.start()

    def _cleanup_worker_main(self) -> None:
        try:
            while not self._cleanup_stop.wait(_rt().CANDIDATE_CLEANUP_RETRY_SECONDS):
                if not self._retry_finalized_cleanups():
                    return
        finally:
            with self._lock:
                self._cleanup_thread = None
                self._start_cleanup_worker_locked()

    def _retry_finalized_cleanups(self) -> bool:
        with self._lock:
            if self._closed:
                return False
            self._sync_state_from_disk_locked()
            pending = [run.run_id for run in self._runs.values() if run.cleanup_pending]
        for run_id in pending:
            if self._cleanup_stop.is_set():
                break
            try:
                with RunOperationLock(self.locks_dir, run_id, "candidate cleanup"):
                    with self._lock:
                        run = self._require_run_locked(run_id)
                        if not run.cleanup_pending or self._worker_active_locked(run):
                            continue
                        snapshot = ManagedRun.from_dict(run.to_dict())
                    # Deleting large trees must not hold the state lock used by
                    # sends, polling and other workspaces. Never sync here.
                    error = ""
                    try:
                        self._cleanup_run_artifacts_locked(snapshot, preserve_diffs=False)
                    except Exception as exc:  # noqa: BLE001
                        error = str(exc)
                    with self._lock:
                        run = self._require_run_locked(run_id)
                        if not run.cleanup_pending:
                            continue
                        values = {
                            "workspaces_deleted": snapshot.workspaces_deleted,
                            "codex_homes_deleted": snapshot.codex_homes_deleted,
                            "cleanup_error": error,
                        }
                        if all(getattr(run, key) == value for key, value in values.items()):
                            continue
                        run.workspaces_deleted = snapshot.workspaces_deleted
                        run.codex_homes_deleted = snapshot.codex_homes_deleted
                        run.cleanup_error = error
                        run.updated_at = _utc_now()
                        self._append_event_locked(
                            run, {"type": "workspace_cleanup_updated", **values}
                        )
                        self._write_finalization_journal(
                            run,
                            phase="complete",
                            agent=run.finalized_agent,
                            synced_back=run.synced_back,
                            **values,
                        )
                        self._save_state_locked()
            except RuntimeError:
                # A foreground operation owns this run; retry on the next pass.
                continue
        with self._lock:
            return any(run.cleanup_pending for run in self._runs.values())

    def cleanup_expired_runs(self) -> Dict[str, Any]:
        with self._lock:
            before = set(self._runs)
        self._run_maintenance()
        with self._lock:
            after = set(self._runs)
            reserved = self._reserved_storage_locked()
            return {
                "cleaned_records": sorted(before - after),
                "recorded_runs": len(after),
                "reserved_bytes": reserved,
                "reserved": format_storage_bytes(reserved),
                "quota_bytes": self.storage_quota_bytes,
                "quota": format_storage_bytes(self.storage_quota_bytes),
            }

    @staticmethod
    def _measure_run_storage(root: Path) -> tuple[int, int, int]:
        """Measure one run once, while classifying its removable subtrees."""
        try:
            root_stat = root.lstat()
        except OSError:
            return 0, 0, 0

        def allocated(stat_result: os.stat_result) -> int:
            blocks = int(getattr(stat_result, "st_blocks", 0) or 0) * 512
            return max(int(stat_result.st_size), blocks)

        actual = allocated(root_stat)
        workspaces = 0
        codex_homes = 0
        pending: list[tuple[Path, tuple[str, ...]]] = [(root, ())]
        while pending:
            directory, relative = pending.pop()
            try:
                entries = os.scandir(directory)
            except OSError:
                continue
            with entries:
                for entry in entries:
                    try:
                        stat_result = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    parts = (*relative, entry.name)
                    size = allocated(stat_result)
                    actual += size
                    if parts and parts[0] == "workspaces":
                        workspaces += size
                    if (
                        len(parts) >= 3
                        and parts[0] == "meta"
                        and re.fullmatch(r"agent_[0-9]+", parts[1]) is not None
                        and parts[2] == "codex_home"
                    ):
                        codex_homes += size
                    if entry.is_dir(follow_symlinks=False):
                        pending.append((Path(entry.path), parts))
        return actual, workspaces, codex_homes

    @staticmethod
    def _storage_root_signature(
        root: Path,
    ) -> tuple[tuple[int, int, int, int], ...]:
        signature: list[tuple[int, int, int, int]] = []
        for path in (root, root / "workspaces", root / "meta"):
            try:
                value = path.stat(follow_symlinks=False)
            except OSError:
                signature.append((0, 0, 0, 0))
                continue
            signature.append(
                (value.st_dev, value.st_ino, value.st_mtime_ns, value.st_size)
            )
        return tuple(signature)

    def _measure_run_storage_cached(
        self,
        run: ManagedRun,
        root: Path,
    ) -> tuple[int, int, int]:
        if run.status in ACTIVE_RUN_STATES | {"finalizing"}:
            return self._measure_run_storage(root)

        signature = self._storage_root_signature(root)
        key = (run.run_id, run.updated_at, signature)
        with self._storage_condition:
            while key in self._storage_inflight:
                self._storage_condition.wait()
            cached = self._storage_measurements.get(run.run_id)
            if (
                cached is not None
                and cached.updated_at == run.updated_at
                and cached.root_signature == signature
            ):
                return (
                    cached.actual_bytes,
                    cached.workspace_bytes,
                    cached.codex_home_bytes,
                )
            self._storage_inflight.add(key)

        try:
            measured = self._measure_run_storage(root)
            cached = _rt()._StorageMeasurement(
                updated_at=run.updated_at,
                root_signature=signature,
                actual_bytes=measured[0],
                workspace_bytes=measured[1],
                codex_home_bytes=measured[2],
            )
            with self._storage_condition:
                self._storage_measurements[run.run_id] = cached
            return measured
        finally:
            with self._storage_condition:
                self._storage_inflight.discard(key)
                self._storage_condition.notify_all()

    def _measure_unmanaged_storage_cached(self, root: Path) -> int:
        signature = self._storage_root_signature(root)[0]
        key = str(root)
        now = time.monotonic()
        with self._storage_condition:
            cached = self._unmanaged_storage_measurements.get(key)
            if (
                cached is not None
                and cached[0] == signature
                and now - cached[1] < UNMANAGED_STORAGE_CACHE_SECONDS
            ):
                return cached[2]
        measured = _rt().estimate_path_storage_bytes(root)
        with self._storage_condition:
            self._unmanaged_storage_measurements[key] = (
                signature,
                time.monotonic(),
                measured,
            )
        return measured

    def storage_summary(self, limit: int = 50) -> Dict[str, Any]:
        """Measure PCR-owned run artifacts without trusting arbitrary run paths."""
        limit = max(1, min(int(limit), MAX_STORAGE_SUMMARY_RUNS))
        self._run_maintenance()
        with self._lock:
            snapshots = [
                ManagedRun.from_dict(run.to_dict()) for run in self._runs.values()
            ]

        entries: list[Dict[str, Any]] = []
        managed_roots: set[Path] = set()
        run_bases: set[Path] = set()
        managed_bytes = 0
        reclaimable_bytes = 0
        for run in snapshots:
            configured_base = str(run.config.get("run_base") or "").strip()
            if configured_base:
                run_bases.add(Path(configured_base).expanduser().resolve())
            try:
                root = self._artifacts.run_root(run)
            except ArtifactError:
                continue
            managed_roots.add(root)
            actual_bytes, workspace_bytes, codex_home_bytes = (
                self._measure_run_storage_cached(run, root)
            )
            candidate_bytes = workspace_bytes + codex_home_bytes
            cleanup_action: str | None = None
            if run.status in FINAL_RUN_STATES | {"expired"}:
                cleanup_action = "cleanup" if candidate_bytes > 0 else None
            elif (
                run.status not in ACTIVE_RUN_STATES | {"finalizing", "sync_ambiguous"}
                and run.finalized_agent is None
                and candidate_bytes > 0
            ):
                cleanup_action = "discard"
            entry_reclaimable = candidate_bytes if cleanup_action else 0
            managed_bytes += actual_bytes
            reclaimable_bytes += entry_reclaimable
            entries.append(
                {
                    "run_id": run.run_id,
                    "status": run.status,
                    "workspace": run.workspace,
                    "workspace_name": Path(run.workspace).name or run.workspace,
                    "created_at": run.created_at,
                    "updated_at": run.updated_at,
                    "actual_bytes": actual_bytes,
                    "actual": format_storage_bytes(actual_bytes),
                    "reclaimable_bytes": entry_reclaimable,
                    "reclaimable": format_storage_bytes(entry_reclaimable),
                    "cleanup_action": cleanup_action,
                    "finalized_agent": run.finalized_agent,
                    "keep_workspaces": bool(run.config.get("keep_workspaces", False)),
                }
            )

        unmanaged_bytes = 0
        unmanaged_count = 0
        unmanaged_roots: set[Path] = set()
        for base in run_bases:
            if base.is_symlink() or not base.is_dir():
                continue
            try:
                children = list(base.iterdir())
            except OSError:
                continue
            for child in children:
                if (
                    child in managed_roots
                    or child.is_symlink()
                    or not child.is_dir()
                    or re.fullmatch(r"[0-9]{8}_[0-9]{6}(?:_[0-9]{3})?", child.name)
                    is None
                ):
                    continue
                unmanaged_count += 1
                unmanaged_roots.add(child)
                unmanaged_bytes += self._measure_unmanaged_storage_cached(child)

        entries.sort(
            key=lambda item: (
                int(item["reclaimable_bytes"]),
                int(item["actual_bytes"]),
                str(item["updated_at"]),
            ),
            reverse=True,
        )
        with self._storage_condition:
            current_run_ids = {run.run_id for run in snapshots}
            self._storage_measurements = {
                run_id: value
                for run_id, value in self._storage_measurements.items()
                if run_id in current_run_ids
            }
            current_unmanaged_roots = {str(child) for child in unmanaged_roots}
            self._unmanaged_storage_measurements = {
                path: value
                for path, value in self._unmanaged_storage_measurements.items()
                if path in current_unmanaged_roots
            }
        visible = entries[:limit]
        free_bytes, volume_count = _rt()._storage_free_space_summary(run_bases)
        return {
            "managed_bytes": managed_bytes,
            "managed": format_storage_bytes(managed_bytes),
            "reclaimable_bytes": reclaimable_bytes,
            "reclaimable": format_storage_bytes(reclaimable_bytes),
            "unmanaged_bytes": unmanaged_bytes,
            "unmanaged": format_storage_bytes(unmanaged_bytes),
            "unmanaged_count": unmanaged_count,
            "free_bytes": free_bytes,
            "free": format_storage_bytes(free_bytes),
            "volume_count": volume_count,
            "runs": visible,
            "total_runs": len(entries),
            "limit": limit,
        }

    def cleanup_run_storage(self, run_id: str) -> Dict[str, Any]:
        """Remove retained candidates from a finalized or discarded run."""
        operation = "retained storage cleanup"
        try:
            with RunOperationLock(self.locks_dir, run_id, operation):
                with self._lock:
                    run = self._require_run_locked(run_id)
                    self._refresh_events_locked(run, save=False)
                    if self._worker_active_locked(run) or self._worker_alive_locked(run):
                        raise PluginRunError(
                            "The run worker is still active; stop or discard the run first"
                        )
                    if run.status not in FINAL_RUN_STATES | {"expired"}:
                        raise PluginRunError(
                            "Only finalized, discarded, or expired runs can release "
                            "retained storage without discarding their result"
                        )
                    self._claim_run_operation_locked(run_id, operation)
                    snapshot = ManagedRun.from_dict(run.to_dict())
                try:
                    # Perform diff preservation and directory deletion outside self._lock.
                    self._cleanup_run_artifacts_locked(snapshot, preserve_diffs=True)
                    with self._lock:
                        run = self._require_run_locked(run_id, refresh_events=False)
                        run.workspaces_deleted = snapshot.workspaces_deleted
                        run.codex_homes_deleted = snapshot.codex_homes_deleted
                        run.updated_at = _utc_now()
                        run.error = ""
                        self._append_event_locked(
                            run,
                            {
                                "type": "retained_storage_cleaned",
                                "workspaces_deleted": run.workspaces_deleted,
                                "codex_homes_deleted": run.codex_homes_deleted,
                            },
                        )
                        self._save_state_locked(changed_run_ids={run_id})
                        return self._run_summary_locked(run)
                finally:
                    with self._lock:
                        self._release_run_operation_locked(run_id, operation)
        except RuntimeError as exc:
            raise PluginRunError(str(exc)) from exc

