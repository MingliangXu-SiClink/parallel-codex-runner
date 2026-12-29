from __future__ import annotations

import datetime as dt
import json
import logging
import os
import shutil
import threading
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Dict, Iterator

from ..state_db import PCRStateDB, discover_state_db_path, record_state_db_pointer

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback is process-local
    fcntl = None


# Version 3 already stores dictionaries and ignores additive run fields. Keep
# the envelope version stable so a persistent worker that started before an
# application update can continue operating on the same state file. Version 4
# was briefly emitted for the additive conversation fields and remains readable
# so an upgraded daemon can downgrade that file before an older worker uses it.
STATE_VERSION = 3
MAX_READABLE_STATE_VERSION = 4

LOGGER = logging.getLogger(__name__)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def int_key_dict(value: Any) -> Dict[int, Any]:
    if not isinstance(value, dict):
        return {}
    result: Dict[int, Any] = {}
    for raw_key, item in value.items():
        try:
            key = int(raw_key)
        except (TypeError, ValueError):
            continue
        result[key] = item
    return result


def positive_ints(value: Any) -> list[int]:
    if not isinstance(value, (list, tuple, set)):
        return []
    result: list[int] = []
    for item in value:
        number = safe_int(item)
        if number > 0 and number not in result:
            result.append(number)
    return result


@dataclass
class ManagedRun:
    run_id: str
    prompt: str
    workspace: str
    config: Dict[str, Any]
    turn_id: str = ""
    conversation_id: str = ""
    continued_from_run_id: str = ""
    continued_from_agent: int | None = None
    turn_index: int = 0
    status: str = "preparing"
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    run_root: str = ""
    error: str = ""
    event_count: int = 0
    completion_reason: str = ""
    agent_statuses: Dict[int, str] = field(default_factory=dict)
    agent_roles: Dict[int, str] = field(default_factory=dict)
    agent_tokens: Dict[int, int | None] = field(default_factory=dict)
    results: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    rejected_agents: list[int] = field(default_factory=list)
    stale_synthesis_agents: list[int] = field(default_factory=list)
    recommended_agent: int | None = None
    recommendation: Dict[str, Any] | None = None
    review_version: int = 0
    finalized_agent: int | None = None
    finalizing_agent: int | None = None
    synced_back: bool = False
    workspaces_deleted: bool = False
    codex_homes_deleted: bool = False
    cleanup_error: str = ""
    session_promotion: Dict[str, Any] | None = None
    artifact_token: str = ""
    worker_pid: int | None = None
    worker_protocol: int = 0
    worker_state: str = ""
    worker_operation: str = ""
    worker_operation_id: str = ""
    worker_started_at: str = ""
    worker_deadline: str = ""
    worker_error: str = ""
    estimated_bytes: int = 0
    expires_at: str = ""

    @property
    def cleanup_pending(self) -> bool:
        return (
            self.status == "finalized"
            and self.finalized_agent is not None
            and not bool(self.config.get("keep_workspaces", False))
            and not (self.workspaces_deleted and self.codex_homes_deleted)
        )

    @classmethod
    def from_dict(cls, value: Dict[str, Any]) -> "ManagedRun":
        raw_config = value.get("config")
        return cls(
            run_id=str(value.get("run_id") or ""),
            prompt=str(value.get("prompt") or ""),
            workspace=str(value.get("workspace") or ""),
            config=dict(raw_config) if isinstance(raw_config, dict) else {},
            turn_id=str(value.get("turn_id") or f"turn-{value.get('run_id') or ''}"),
            conversation_id=str(value.get("conversation_id") or ""),
            continued_from_run_id=str(value.get("continued_from_run_id") or ""),
            continued_from_agent=(
                safe_int(value.get("continued_from_agent"))
                if safe_int(value.get("continued_from_agent")) > 0
                else None
            ),
            turn_index=max(0, safe_int(value.get("turn_index"))),
            status=str(value.get("status") or "failed"),
            created_at=str(value.get("created_at") or utc_now()),
            updated_at=str(value.get("updated_at") or utc_now()),
            run_root=str(value.get("run_root") or ""),
            error=str(value.get("error") or ""),
            event_count=max(0, safe_int(value.get("event_count"))),
            completion_reason=str(value.get("completion_reason") or ""),
            agent_statuses={
                key: str(item)
                for key, item in int_key_dict(value.get("agent_statuses")).items()
            },
            agent_roles={
                key: str(item)
                for key, item in int_key_dict(value.get("agent_roles")).items()
            },
            agent_tokens={
                key: int(item)
                if isinstance(item, int) and not isinstance(item, bool)
                else None
                for key, item in int_key_dict(value.get("agent_tokens")).items()
            },
            results={
                key: dict(item)
                for key, item in int_key_dict(value.get("results")).items()
                if isinstance(item, dict)
            },
            rejected_agents=positive_ints(value.get("rejected_agents") or []),
            stale_synthesis_agents=positive_ints(
                value.get("stale_synthesis_agents") or []
            ),
            recommendation=(dict(value["recommendation"]) if isinstance(value.get("recommendation"), dict) else None),
            review_version=max(0, safe_int(value.get("review_version"))),
            recommended_agent=(
                safe_int(value.get("recommended_agent"))
                if isinstance(value.get("recommended_agent"), int)
                and not isinstance(value.get("recommended_agent"), bool)
                else None
            ),
            finalized_agent=(
                safe_int(value.get("finalized_agent"))
                if isinstance(value.get("finalized_agent"), int)
                and not isinstance(value.get("finalized_agent"), bool)
                else None
            ),
            finalizing_agent=(
                safe_int(value.get("finalizing_agent"))
                if safe_int(value.get("finalizing_agent")) > 0 else None
            ),
            synced_back=bool(value.get("synced_back")),
            workspaces_deleted=bool(value.get("workspaces_deleted")),
            codex_homes_deleted=bool(value.get("codex_homes_deleted")),
            cleanup_error=str(value.get("cleanup_error") or ""),
            session_promotion=(
                dict(value["session_promotion"])
                if isinstance(value.get("session_promotion"), dict)
                else None
            ),
            artifact_token=str(value.get("artifact_token") or ""),
            worker_pid=(
                safe_int(value.get("worker_pid"))
                if safe_int(value.get("worker_pid")) > 0
                else None
            ),
            worker_protocol=max(0, safe_int(value.get("worker_protocol"))),
            worker_state=str(value.get("worker_state") or ""),
            worker_operation=str(value.get("worker_operation") or ""),
            worker_operation_id=str(value.get("worker_operation_id") or ""),
            worker_started_at=str(value.get("worker_started_at") or ""),
            worker_deadline=str(value.get("worker_deadline") or ""),
            worker_error=str(value.get("worker_error") or ""),
            estimated_bytes=max(0, safe_int(value.get("estimated_bytes"))),
            expires_at=str(value.get("expires_at") or ""),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class JsonStateStore:
    """Atomic plugin state storage with SQLite WAL support and legacy JSON fallback."""

    def __init__(
        self,
        state_dir: Path,
        *,
        state_db: PCRStateDB | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.path = state_dir / "runs.json"
        self.lock_path = state_dir / "state.lock"
        self._thread_lock = threading.RLock()
        self._lock_depth = 0
        self._owns_db = False
        self._db: PCRStateDB | None = state_db
        if self._db is not None:
            record_state_db_pointer(self.state_dir, self._db.path)
        else:
            discovered = discover_state_db_path(self.state_dir)
            if discovered is not None:
                self._db = PCRStateDB(discovered)
                self._owns_db = True
        self._legacy_json_stamp: tuple[int, int, int, int] | None = None
        if self._db is not None:
            self._migrate_legacy_runs_if_needed()

    @property
    def state_db(self) -> PCRStateDB | None:
        return self._db

    @property
    def uses_sqlite(self) -> bool:
        return self._db is not None

    def close(self) -> None:
        if self._owns_db and self._db is not None:
            self._db.close()

    @property
    def _legacy_stamp_key(self) -> str:
        # Stamp of the last runs.json content imported (or deliberately
        # skipped as corrupt). Persisted so a restart still detects runs.json
        # writes an older build made between deploys.
        return f"legacy_runs_stamp:{self.path}"

    @staticmethod
    def _encode_stamp(stamp: tuple[int, int, int, int]) -> str:
        return ",".join(str(part) for part in stamp)

    @staticmethod
    def _decode_stamp(raw: str) -> tuple[int, int, int, int] | None:
        parts = str(raw or "").split(",")
        if len(parts) != 4:
            return None
        try:
            dev, ino, mtime_ns, size = (int(part) for part in parts)
        except ValueError:
            return None
        return dev, ino, mtime_ns, size

    def _load_seen_legacy_stamp(self) -> tuple[int, int, int, int] | None:
        assert self._db is not None
        return self._decode_stamp(self._db.get_meta(self._legacy_stamp_key))

    def _preserve_corrupt_legacy_runs(self, reason: object) -> None:
        backup = self.path.with_name(
            f"{self.path.name}.corrupt-"
            f"{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}"
        )
        try:
            shutil.copy2(self.path, backup)
        except OSError as exc:
            LOGGER.warning(
                "Legacy %s is unreadable (%s); backup to %s failed: %s",
                self.path,
                reason,
                backup,
                exc,
            )
            return
        LOGGER.warning(
            "Legacy %s is unreadable (%s); preserved a copy at %s and skipped "
            "importing it",
            self.path,
            reason,
            backup,
        )

    def _read_legacy_runs(
        self,
    ) -> tuple[dict[str, dict[str, Any]] | None, tuple[int, int, int, int] | None]:
        """Return (runs_by_id, stamp) for the runs.json bytes actually read.

        stamp is None when the file cannot be opened (transient; retry later).
        runs_by_id is None when the content is corrupt; it has then already
        been logged and preserved as runs.json.corrupt-<timestamp>.
        """
        error: object = "unexpected structure"
        try:
            with self.path.open("r", encoding="utf-8") as source:
                stamp = self.stamp(os.fstat(source.fileno()))
                try:
                    payload = json.load(source)
                except ValueError as exc:
                    payload = None
                    error = exc
        except OSError:
            return None, None
        if not isinstance(payload, dict) or not isinstance(payload.get("runs"), list):
            self._preserve_corrupt_legacy_runs(error)
            return None, stamp
        runs: dict[str, dict[str, Any]] = {}
        for raw in payload["runs"]:
            if isinstance(raw, dict) and raw.get("run_id"):
                runs[str(raw["run_id"])] = raw
        return runs, stamp

    def _migrate_legacy_runs_if_needed(self) -> None:
        assert self._db is not None
        migration_key = f"legacy_migrated_runs:{self.path}"
        if self._db.get_meta(migration_key) == "1":
            # Compare later reads against the stamp recorded in SQLite, not a
            # fresh stat that would hide writes made while this build was down.
            self._legacy_json_stamp = self._load_seen_legacy_stamp()
            return
        seen_stamp: tuple[int, int, int, int] | None = None
        with self._db.transaction() as conn:
            if self._db.get_meta_unlocked(conn, migration_key) == "1":
                seen_stamp = self._decode_stamp(
                    self._db.get_meta_unlocked(conn, self._legacy_stamp_key)
                )
            else:
                existing_count = int(
                    conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
                )
                if existing_count == 0 and self.path.exists():
                    to_import, stamp = self._read_legacy_runs()
                    if to_import:
                        self._db.upsert_run_payloads(
                            to_import,
                            emit_events=False,
                        )
                    if stamp is not None:
                        self._db.set_meta_unlocked(
                            conn, self._legacy_stamp_key, self._encode_stamp(stamp)
                        )
                        seen_stamp = stamp
                self._db.set_meta_unlocked(conn, migration_key, "1")
        # Only after the import and stamp committed together.
        self._legacy_json_stamp = seen_stamp

    def _import_external_legacy_runs_if_changed(self) -> None:
        """Import updates written to runs.json by a pre-upgrade detached worker."""
        if self._db is None:
            return
        try:
            current_stamp = self.stamp(self.path.stat())
        except OSError:
            return
        if current_stamp == self._legacy_json_stamp:
            return
        persisted = self._load_seen_legacy_stamp()
        if persisted == current_stamp:
            # Another store/process already imported (or skipped) these bytes.
            self._legacy_json_stamp = persisted
            return
        runs, stamp = self._read_legacy_runs()
        if stamp is None:
            return
        with self._db.transaction() as conn:
            incoming: dict[str, dict[str, Any]] = {}
            for run_id, raw in (runs or {}).items():
                existing = self._db.get_run_payload(run_id)
                if existing is None or str(raw.get("updated_at") or "") > str(
                    existing.get("updated_at") or ""
                ):
                    incoming[run_id] = raw
            if incoming:
                self._db.upsert_run_payloads(incoming, emit_events=True)
            self._db.set_meta_unlocked(
                conn, self._legacy_stamp_key, self._encode_stamp(stamp)
            )
        # Record the seen stamp only after the SQLite write committed, so a
        # failed import is retried on the next read.
        self._legacy_json_stamp = stamp

    @contextmanager
    def locked(self) -> Iterator[None]:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with self._thread_lock:
            if self._db is not None:
                with self._db.transaction():
                    yield
                return
            if self._lock_depth > 0:
                self._lock_depth += 1
                try:
                    yield
                finally:
                    self._lock_depth -= 1
                return
            handle = self.lock_path.open("a+b")
            try:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                self._lock_depth = 1
                yield
            finally:
                self._lock_depth = 0
                if fcntl is not None:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                handle.close()

    def current_stamp(self) -> tuple[int, int, int, int] | None:
        if self._db is not None:
            self._import_external_legacy_runs_if_changed()
            rev = self._db.runs_revision()
            return (0, 0, rev, rev)
        try:
            return self.stamp(self.path.stat())
        except OSError:
            return None

    def load_payload(self) -> Any:
        return self.load_snapshot()[0]

    def load_snapshot(self) -> tuple[Any, tuple[int, int, int, int] | None]:
        if self._db is not None:
            self._import_external_legacy_runs_if_changed()
            runs, rev = self._db.load_all_run_payloads()
            return {"version": STATE_VERSION, "runs": runs}, (0, 0, rev, rev)
        # Writers replace an immutable file. Read its descriptor, not the writer
        # lock, and bind the stamp to these bytes rather than a later pathname.
        try:
            with self.path.open("r", encoding="utf-8") as source:
                stat = os.fstat(source.fileno())
                value = json.load(source)
        except FileNotFoundError:
            return None, None
        return value, self.stamp(stat)

    def load_delta(
        self,
        since_stamp: tuple[int, int, int, int] | None,
    ) -> tuple[list[dict[str, Any]], set[str], tuple[int, int, int, int] | None, bool]:
        """Return (changed_runs, deleted_run_ids, new_stamp, is_full_snapshot).

        SQLite mode reads only runs changed or deleted after ``since_stamp``.
        When it reports is_full_snapshot, changed_runs is every stored run from
        one snapshot and the caller must reconcile exactly as for
        load_snapshot(). JSON mode always returns a full snapshot; a missing or
        malformed file raises (OSError/ValueError) like an unreadable snapshot,
        so callers keep their in-memory view.
        """
        if self._db is not None:
            self._import_external_legacy_runs_if_changed()
            # Only a SQLite stamp (0, 0, rev, rev) carries a runs cursor; any
            # other stamp (e.g. a JSON file stamp) forces a full snapshot.
            since_rev = (
                safe_int(since_stamp[2])
                if since_stamp is not None and since_stamp[0] == 0 and since_stamp[1] == 0
                else 0
            )
            changed, deleted, rev, is_full = self._db.load_run_deltas(since_rev)
            return changed, deleted, (0, 0, rev, rev), is_full
        payload, stamp = self.load_snapshot()
        if payload is None:
            raise FileNotFoundError(str(self.path))
        if not isinstance(payload, dict) or not isinstance(payload.get("runs"), list):
            raise ValueError(f"Plugin state {self.path} does not contain a run list")
        runs = [value for value in payload["runs"] if isinstance(value, dict)]
        return runs, set(), stamp, True

    @staticmethod
    def stamp(stat: os.stat_result) -> tuple[int, int, int, int]:
        return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size

    def write_runs(
        self,
        runs: Dict[str, ManagedRun],
        *,
        deleted_run_ids: set[str] | None = None,
        changed_run_ids: set[str] | None = None,
    ) -> tuple[int, int, int, int] | None:
        names = tuple(item.name for item in fields(ManagedRun))
        if self._db is not None:
            targets = (
                {
                    rid: {name: getattr(runs[rid], name) for name in names}
                    for rid in changed_run_ids
                    if rid in runs
                }
                if changed_run_ids is not None
                else {
                    rid: {name: getattr(run, name) for name in names}
                    for rid, run in runs.items()
                }
            )
            rev = self._db.upsert_run_payloads(
                targets,
                deleted_run_ids=deleted_run_ids,
                changed_run_ids=changed_run_ids,
                emit_events=True,
            )
            return (0, 0, rev, rev)
        payload = {
            "version": STATE_VERSION,
            "runs": [
                # The caller owns the manager lock through serialization. An
                # asdict deep copy of every archived result adds no isolation.
                {name: getattr(run, name) for name in names}
                for run in sorted(runs.values(), key=lambda item: item.created_at)
            ],
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        temporary = self.path.with_name(
            f".{self.path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        )
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(encoded + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        return self.stamp(self.path.stat())
