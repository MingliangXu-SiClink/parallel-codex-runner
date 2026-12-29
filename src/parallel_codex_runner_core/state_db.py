from __future__ import annotations

import datetime as dt
import json
import logging
import os
import queue
import sqlite3
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Sequence


LOGGER = logging.getLogger(__name__)

DEFAULT_STATE_DB_NAME = "pcr_state.sqlite3"
STATE_DB_ENV = "PCR_STATE_DB_PATH"
STATE_DB_DIR_ENV = "PCR_STATE_DB_DIR"
STATE_DB_POINTER_FILE = ".state-db-path"
SCHEMA_VERSION = 2
# Schema versions this build can open. Version 1 is upgraded in place (additive
# row_revision column + run_deletions table) on first open.
COMPATIBLE_SCHEMA_VERSIONS = frozenset({"1", "2"})
MAX_RETAINED_EVENTS = 5_000
# Bound on run deletion tombstones. Readers whose cursor predates the pruned
# watermark (meta 'run_deletions_pruned_through') fall back to a full reload.
MAX_RUN_DELETION_TOMBSTONES = 5_000
EVENT_PRUNE_INTERVAL = 256
SQLITE_BUSY_TIMEOUT_MS = 10_000
SQLITE_JOURNAL_SIZE_LIMIT_BYTES = 32 * 1024 * 1024
WAL_CHECKPOINT_INTERVAL = 256
WAL_CHECKPOINT_THRESHOLD_BYTES = 16 * 1024 * 1024
# Bound-parameter chunk for targeted run lookups (SQLite's floor limit is 999).
RUN_LOOKUP_CHUNK_SIZE = 500
# 32 pages x 500 events comfortably exceeds MAX_RETAINED_EVENTS.
POLL_MAX_PAGES = 32


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _normalize_path(raw_path: str) -> str:
    text = str(raw_path or "").strip()
    if not text:
        return ""
    try:
        return str(Path(text).expanduser().resolve())
    except OSError:
        return text


def discover_state_db_path(state_dir: Path) -> Path | None:
    """Only reuse a worker's pinned DB for the state directory that owns it.

    Child processes inherit the launch environment. A nested PCR invocation
    in another directory must use its own pointer or its local JSON store.
    """
    directory = state_dir.expanduser().resolve()
    owner = os.environ.get(STATE_DB_DIR_ENV)
    env_value = str(os.environ.get(STATE_DB_ENV) or "").strip()
    if env_value and owner == str(directory):
        return Path(env_value).expanduser().resolve()
    pointer = directory / STATE_DB_POINTER_FILE
    try:
        raw = pointer.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = (pointer.parent / candidate).resolve()
    return candidate


def record_state_db_pointer(state_dir: Path, db_path: Path) -> None:
    """Persist the shared SQLite DB location so detached workers join it."""
    target_dir = state_dir.expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    pointer = target_dir / STATE_DB_POINTER_FILE
    resolved_db = str(db_path.expanduser().resolve())
    try:
        if pointer.exists() and pointer.read_text(encoding="utf-8").strip() == resolved_db:
            return
    except OSError:
        pass
    temporary = pointer.with_name(f".{pointer.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(resolved_db + "\n")
            handle.flush()
        os.replace(temporary, pointer)
        try:
            pointer.chmod(0o600)
        except OSError:
            pass
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


@dataclass(frozen=True)
class StateEvent:
    """One monotonic state-change notification persisted in SQLite WAL."""

    revision: int
    created_at: str
    kind: str
    machine_id: str = "local"
    workspace_id: str = ""
    conversation_id: str = ""
    run_id: str = ""
    agent: int | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    def to_mapping(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "revision": self.revision,
            "created_at": self.created_at,
            "kind": self.kind,
            "machine_id": self.machine_id,
            "payload": dict(self.payload),
        }
        if self.workspace_id:
            value["workspace_id"] = self.workspace_id
        if self.conversation_id:
            value["conversation_id"] = self.conversation_id
        if self.run_id:
            value["run_id"] = self.run_id
        if self.agent is not None:
            value["agent"] = self.agent
        return value

    @classmethod
    def from_row(cls, row: tuple[Any, ...]) -> "StateEvent":
        revision, created_at, kind, machine_id, workspace_id, conversation_id, run_id, agent, payload_json = row
        try:
            payload = json.loads(payload_json) if payload_json else {}
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return cls(
            revision=int(revision),
            created_at=str(created_at or ""),
            kind=str(kind or ""),
            machine_id=str(machine_id or "local"),
            workspace_id=str(workspace_id or ""),
            conversation_id=str(conversation_id or ""),
            run_id=str(run_id or ""),
            agent=int(agent) if agent is not None else None,
            payload=payload,
        )

    def matches(
        self,
        *,
        workspace_ids: frozenset[str] | None = None,
        run_ids: frozenset[str] | None = None,
        kinds: frozenset[str] | None = None,
    ) -> bool:
        if kinds and self.kind not in kinds:
            return False
        if workspace_ids and self.workspace_id and self.workspace_id not in workspace_ids:
            return False
        if run_ids and self.run_id and self.run_id not in run_ids:
            return False
        return True


class EventPage(NamedTuple):
    """One events_since_page() result.

    ``has_more`` is True when the page was truncated: more history may exist
    after ``next_revision`` (the last examined revision, which can be past the
    last returned event when filters skip rows). Callers must continue from
    ``next_revision`` or perform a full resync.
    """

    events: list[StateEvent]
    latest_revision: int
    resync_required: bool
    has_more: bool
    next_revision: int


class EventSubscription:
    """Thread-safe subscriber queue with bounded overflow -> resync semantics."""

    MAX_QUEUE_SIZE = 1_024

    def __init__(
        self,
        broker: "StateEventBroker",
        *,
        workspace_ids: Sequence[str] | None = None,
        run_ids: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
        on_notify: Callable[[], None] | None = None,
    ) -> None:
        self._broker = broker
        self.workspace_ids = frozenset(
            str(item).strip() for item in (workspace_ids or ()) if str(item).strip()
        ) or None
        self.run_ids = frozenset(
            str(item).strip() for item in (run_ids or ()) if str(item).strip()
        ) or None
        self.kinds = frozenset(
            str(item).strip() for item in (kinds or ()) if str(item).strip()
        ) or None
        self._on_notify = on_notify
        self._cond = threading.Condition()
        self._queue: deque[StateEvent] = deque()
        self._overflow = False
        self._closed = False

    def push(self, events: Sequence[StateEvent]) -> None:
        notify = False
        with self._cond:
            if self._closed:
                return
            for event in events:
                if not event.matches(
                    workspace_ids=self.workspace_ids,
                    run_ids=self.run_ids,
                    kinds=self.kinds,
                ):
                    continue
                if len(self._queue) >= self.MAX_QUEUE_SIZE:
                    self._queue.clear()
                    self._overflow = True
                elif not self._overflow:
                    self._queue.append(event)
                notify = True
            if notify:
                self._cond.notify_all()
        if notify and self._on_notify is not None:
            try:
                self._on_notify()
            except Exception:
                pass

    def drain(self, *, timeout: float = 0.0) -> tuple[list[StateEvent], bool, bool]:
        """Return (events, resync_required, closed)."""
        with self._cond:
            if not self._queue and not self._overflow and not self._closed and timeout > 0:
                self._cond.wait(timeout=timeout)
            if self._overflow:
                self._overflow = False
                self._queue.clear()
                return [], True, self._closed
            events = list(self._queue)
            self._queue.clear()
            return events, False, self._closed

    def mark_resync_required(self) -> None:
        """Drop queued events and make the next drain() report resync."""
        with self._cond:
            if self._closed:
                return
            self._queue.clear()
            self._overflow = True
            self._cond.notify_all()
        if self._on_notify is not None:
            try:
                self._on_notify()
            except Exception:
                pass

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        self._broker.unsubscribe(self)
        if self._on_notify is not None:
            try:
                self._on_notify()
            except Exception:
                pass


class StateEventBroker:
    """In-process fan-out broker backed by PCRStateDB monotonic revisions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[EventSubscription] = set()
        self._published_revision = 0

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    @property
    def published_revision(self) -> int:
        with self._lock:
            return self._published_revision

    def seed_revision(self, revision: int) -> None:
        with self._lock:
            if revision > self._published_revision:
                self._published_revision = revision

    def subscribe(
        self,
        *,
        workspace_ids: Sequence[str] | None = None,
        run_ids: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
        on_notify: Callable[[], None] | None = None,
    ) -> EventSubscription:
        sub = EventSubscription(
            self,
            workspace_ids=workspace_ids,
            run_ids=run_ids,
            kinds=kinds,
            on_notify=on_notify,
        )
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(self, subscription: EventSubscription) -> None:
        with self._lock:
            self._subscribers.discard(subscription)

    def publish(self, events: Sequence[StateEvent]) -> None:
        if not events:
            return
        ordered = sorted(events, key=lambda item: item.revision)
        with self._lock:
            fresh = [ev for ev in ordered if ev.revision > self._published_revision]
            if not fresh:
                return
            self._published_revision = fresh[-1].revision
            subscribers = tuple(self._subscribers)
        for sub in subscribers:
            sub.push(fresh)

    def force_resync(self, latest_revision: int) -> None:
        """Skip an unrecoverable gap: advance the cursor and resync subscribers.

        No-op when the cursor is already at or past ``latest_revision`` (the
        gap was handled by a concurrent poll), so subscribers resync once.
        """
        with self._lock:
            if latest_revision <= self._published_revision:
                return
            self._published_revision = latest_revision
            subscribers = tuple(self._subscribers)
        for sub in subscribers:
            sub.mark_resync_required()

    def close_all(self) -> None:
        with self._lock:
            subscribers = tuple(self._subscribers)
            self._subscribers.clear()
        for sub in subscribers:
            sub.close()


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
    workspace_id TEXT PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_opened_at TEXT NOT NULL,
    last_run_id TEXT NOT NULL DEFAULT '',
    last_resume_session_id TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    workspace TEXT NOT NULL,
    workspace_id TEXT NOT NULL DEFAULT '',
    conversation_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    worker_pid INTEGER,
    finalized_agent INTEGER,
    payload_json TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    row_revision INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_runs_created
    ON runs (created_at DESC, run_id DESC);
CREATE INDEX IF NOT EXISTS idx_runs_row_revision
    ON runs (row_revision);
CREATE INDEX IF NOT EXISTS idx_runs_workspace_created
    ON runs (workspace, created_at DESC, run_id DESC);
CREATE INDEX IF NOT EXISTS idx_runs_conversation
    ON runs (conversation_id);
CREATE INDEX IF NOT EXISTS idx_runs_status
    ON runs (status);

-- Deleted run_ids with the runs_revision that deleted them, so incremental
-- readers observe deletions without diffing every retained run.
CREATE TABLE IF NOT EXISTS run_deletions (
    run_id TEXT PRIMARY KEY,
    row_revision INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_run_deletions_row_revision
    ON run_deletions (row_revision);

-- Safety net for writers that do not maintain row_revision themselves (a
-- detached worker from a schema-1 build that outlived the upgrade). Each change
-- is stamped with the runs_revision that writer's commit publishes (current + 1),
-- which is exactly what upsert_run_payloads() assigns, so incremental readers
-- never miss it. Writes from this build set row_revision explicitly and skip
-- the insert/update triggers; the delete trigger re-records the same tombstone.
CREATE TRIGGER IF NOT EXISTS trg_runs_unstamped_insert
AFTER INSERT ON runs WHEN NEW.row_revision = 0
BEGIN
    UPDATE runs SET row_revision = COALESCE(
        (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'runs_revision'), 0
    ) + 1 WHERE run_id = NEW.run_id;
    DELETE FROM run_deletions WHERE run_id = NEW.run_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_runs_unstamped_update
AFTER UPDATE ON runs WHEN NEW.row_revision = OLD.row_revision
BEGIN
    UPDATE runs SET row_revision = COALESCE(
        (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'runs_revision'), 0
    ) + 1 WHERE run_id = NEW.run_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_runs_delete_tombstone
AFTER DELETE ON runs
BEGIN
    INSERT OR REPLACE INTO run_deletions (run_id, row_revision) VALUES (
        OLD.run_id,
        COALESCE(
            (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'runs_revision'), 0
        ) + 1
    );
END;

CREATE TABLE IF NOT EXISTS conv_machines (
    machine_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conv_workspaces (
    workspace_id TEXT PRIMARY KEY,
    machine_id TEXT NOT NULL,
    path TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conv_workspaces_path
    ON conv_workspaces (path);

CREATE TABLE IF NOT EXISTS conv_conversations (
    conversation_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    resume_session_id TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conv_conversations_ws_updated
    ON conv_conversations (workspace_id, updated_at DESC, conversation_id DESC);

CREATE TABLE IF NOT EXISTS conv_turns (
    turn_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conv_turns_run_id
    ON conv_turns (run_id);
CREATE INDEX IF NOT EXISTS idx_conv_turns_conversation_id
    ON conv_turns (conversation_id);

CREATE TABLE IF NOT EXISTS conv_candidates (
    candidate_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL,
    agent_index INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conv_candidates_turn_id
    ON conv_candidates (turn_id);

CREATE TABLE IF NOT EXISTS follow_up_queues (
    workspace_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS commands (
    command_key TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    command_id TEXT NOT NULL,
    action TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_commands_status
    ON commands (status);
CREATE INDEX IF NOT EXISTS idx_commands_updated_at
    ON commands (updated_at);

CREATE TABLE IF NOT EXISTS state_events (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    machine_id TEXT NOT NULL DEFAULT 'local',
    workspace_id TEXT NOT NULL DEFAULT '',
    conversation_id TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    agent INTEGER,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_state_events_kind
    ON state_events (kind);
"""


class PCRStateDB:
    """Unified SQLite (WAL) local state store and monotonic event log.

    Provides concurrent lock-free WAL reads across threads and processes,
    serialized ACID write transactions via BEGIN IMMEDIATE, unified
    workspace_id resolution, and a monotonic revision stream for real-time
    client push notifications.
    """

    MAX_POOLED_CONNECTIONS = 16

    def __init__(self, path: Path) -> None:
        self.path = path.expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.path.parent.chmod(0o700)
        except OSError:
            pass
        self._conn_lock = threading.Lock()
        self._pool: queue.LifoQueue[sqlite3.Connection] = queue.LifoQueue(
            maxsize=self.MAX_POOLED_CONNECTIONS
        )
        self._all_connections: set[sqlite3.Connection] = set()
        self._write_lock = threading.RLock()
        self._tx_local = threading.local()
        self._write_count = 0
        self._tx_count = 0
        self._closed = False
        self.broker = StateEventBroker()
        self._initialize()

    def _open_connection(self, *, enable_wal: bool = False) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.path),
            timeout=SQLITE_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        if enable_wal:
            conn.execute("PRAGMA journal_mode = WAL")
        # FULL fsyncs the WAL on every commit so at-most-once command receipts
        # survive power loss/OS crash (NORMAL may roll back recent commits).
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute(f"PRAGMA journal_size_limit = {SQLITE_JOURNAL_SIZE_LIMIT_BYTES}")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        with self._conn_lock:
            if self._closed:
                conn.close()
                raise RuntimeError(f"PCRStateDB is closed: {self.path}")
            self._all_connections.add(conn)
        return conn

    def _acquire_connection(self) -> sqlite3.Connection:
        if self._closed:
            raise RuntimeError(f"PCRStateDB is closed: {self.path}")
        try:
            return self._pool.get_nowait()
        except queue.Empty:
            return self._open_connection(enable_wal=False)

    def _release_connection(self, conn: sqlite3.Connection) -> None:
        if self._closed:
            self._discard_connection(conn)
            return
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            self._discard_connection(conn)

    def _discard_connection(self, conn: sqlite3.Connection) -> None:
        with self._conn_lock:
            self._all_connections.discard(conn)
        try:
            conn.close()
        except Exception:
            pass

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Borrow a pooled WAL connection (reusing active tx conn if nested)."""
        tx_conn = getattr(self._tx_local, "conn", None)
        if tx_conn is not None:
            yield tx_conn
            return
        conn = self._acquire_connection()
        try:
            yield conn
        except BaseException:
            # Any failure (not only sqlite3.Error) may leave an open read
            # snapshot; never leak or re-pool such a connection.
            self._discard_connection(conn)
            raise
        else:
            self._release_connection(conn)

    def _require_compatible_schema(self, conn: sqlite3.Connection) -> None:
        """Refuse to run against a state DB stamped with another schema version."""
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
        ).fetchone()
        if has_meta is None:
            return
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None:
            return
        found = str(row[0]).strip()
        if found not in COMPATIBLE_SCHEMA_VERSIONS:
            raise RuntimeError(
                f"Incompatible PCR state database {self.path}: it has "
                f"schema_version {found!r} but this build requires "
                f"{str(SCHEMA_VERSION)!r}. Refusing to open it; run the pcrd "
                "build that wrote it or restore a pre-deploy backup."
            )

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone() is not None

    @staticmethod
    def _meta_int_unlocked(conn: sqlite3.Connection, key: str) -> int:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        try:
            return max(0, int(row[0])) if row is not None else 0
        except (TypeError, ValueError):
            return 0

    def _upgrade_schema(self, conn: sqlite3.Connection) -> None:
        """Upgrade a schema-1 database in place, in one write transaction.

        Must run before _SCHEMA_SQL: its idx_runs_row_revision would fail on a
        v1 runs table. Existing rows are stamped with the current runs_revision,
        i.e. as already observed by any reader at that revision.
        """
        self._begin_immediate(conn)
        try:
            # Re-check under the write lock: another process may have stamped it.
            self._require_compatible_schema(conn)
            has_meta = self._table_exists(conn, "meta")
            if self._table_exists(conn, "runs"):
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(runs)")}
                if "row_revision" not in columns:
                    conn.execute(
                        "ALTER TABLE runs ADD COLUMN row_revision INTEGER NOT NULL DEFAULT 0"
                    )
                    runs_rev = self._meta_int_unlocked(conn, "runs_revision") if has_meta else 0
                    conn.execute(
                        "UPDATE runs SET row_revision = ? WHERE row_revision = 0",
                        (runs_rev,),
                    )
            if has_meta:
                row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'schema_version'"
                ).fetchone()
                if row is not None and str(row[0]).strip() != str(SCHEMA_VERSION):
                    self.set_meta_unlocked(conn, "schema_version", str(SCHEMA_VERSION))
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def _initialize(self) -> None:
        with self._write_lock:
            conn = self._open_connection(enable_wal=True)
            try:
                # Check before CREATE ... IF NOT EXISTS can touch a foreign schema.
                self._require_compatible_schema(conn)
                self._upgrade_schema(conn)
                conn.executescript(_SCHEMA_SQL)
            except BaseException:
                self._discard_connection(conn)
                raise
            self._release_connection(conn)
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)",
                ("schema_version", str(SCHEMA_VERSION)),
            )
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)",
                ("revision", "0"),
            )
            row = conn.execute(
                "SELECT COALESCE(MAX(revision), 0) FROM state_events"
            ).fetchone()
            max_event_rev = int(row[0]) if row and row[0] is not None else 0
            meta_rev = int(self.get_meta_unlocked(conn, "revision", "0") or 0)
            current = max(max_event_rev, meta_rev)
            if current != meta_rev:
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    ("revision", str(current)),
                )
        self.broker.seed_revision(self.current_revision())
        self.maybe_checkpoint_wal()
        self._harden_files()

    def _wal_size_bytes(self) -> int:
        try:
            return Path(f"{self.path}-wal").stat().st_size
        except OSError:
            return 0

    def checkpoint_wal(
        self,
        *,
        mode: str = "PASSIVE",
        truncate_timeout_ms: int = 50,
    ) -> tuple[int, int, int]:
        """Run a SQLite WAL checkpoint; returns (busy, log_frames, checkpointed_frames)."""
        normalized = str(mode or "PASSIVE").upper()
        if normalized not in {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}:
            raise ValueError(f"Unsupported WAL checkpoint mode: {mode!r}")
        if self._closed:
            return (0, 0, 0)
        with self.read_connection() as conn:
            short_timeout = normalized != "PASSIVE" and truncate_timeout_ms >= 0
            if short_timeout:
                conn.execute(f"PRAGMA busy_timeout = {int(truncate_timeout_ms)}")
            try:
                row = conn.execute(f"PRAGMA wal_checkpoint({normalized})").fetchone()
            finally:
                if short_timeout:
                    try:
                        conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
                    except sqlite3.Error:
                        pass
        if row is None or len(row) < 3:
            return (0, 0, 0)
        return (int(row[0]), int(row[1]), int(row[2]))

    def maybe_checkpoint_wal(self, *, threshold_bytes: int | None = None) -> bool:
        """Non-blocking WAL trim when the -wal file grows past the threshold."""
        if self._closed:
            return False
        limit = (
            WAL_CHECKPOINT_THRESHOLD_BYTES
            if threshold_bytes is None
            else max(0, int(threshold_bytes))
        )
        if self._wal_size_bytes() < limit:
            return False
        try:
            busy, log_frames, checkpointed = self.checkpoint_wal(mode="PASSIVE")
            if busy == 0 and (
                (log_frames > 0 and checkpointed >= log_frames)
                or self._wal_size_bytes() >= limit
            ):
                self.checkpoint_wal(mode="TRUNCATE", truncate_timeout_ms=50)
            return True
        except sqlite3.Error:
            return False

    def _harden_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            target = Path(f"{self.path}{suffix}")
            try:
                if target.exists():
                    target.chmod(0o600)
            except OSError:
                pass

    def close(self) -> None:
        self.broker.close_all()
        with self._conn_lock:
            self._closed = True
            connections = list(self._all_connections)
            self._all_connections.clear()
        while True:
            try:
                self._pool.get_nowait()
            except queue.Empty:
                break
        last_conn = connections[-1] if connections else None
        for conn in connections[:-1]:
            try:
                conn.close()
            except Exception:
                pass
        if last_conn is not None:
            try:
                if self._wal_size_bytes() > 0 and not last_conn.in_transaction:
                    last_conn.execute("PRAGMA busy_timeout = 50")
                    row = last_conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                    if row and len(row) >= 3 and int(row[0]) == 0:
                        last_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            try:
                last_conn.close()
            except Exception:
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute an ACID BEGIN IMMEDIATE transaction (re-entrant per thread)."""
        run_checkpoint = False
        with self._write_lock:
            depth = getattr(self._tx_local, "depth", 0)
            if depth > 0:
                self._tx_local.depth = depth + 1
                try:
                    yield self._tx_local.conn
                finally:
                    self._tx_local.depth = depth
                return
            conn = self._acquire_connection()
            self._tx_local.conn = conn
            self._tx_local.depth = 1
            self._tx_local.pending_events = []
            committed = False
            broken = False
            try:
                self._begin_immediate(conn)
                yield conn
                conn.execute("COMMIT")
                committed = True
            except BaseException:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                except sqlite3.Error:
                    broken = True
                raise
            finally:
                pending = list(getattr(self._tx_local, "pending_events", ()))
                self._tx_local.pending_events = []
                self._tx_local.depth = 0
                self._tx_local.conn = None
                if broken:
                    self._discard_connection(conn)
                else:
                    self._release_connection(conn)
            if committed:
                self._tx_count += 1
                if self._tx_count % WAL_CHECKPOINT_INTERVAL == 0:
                    run_checkpoint = True
                if pending:
                    self._publish_committed(pending)
        if run_checkpoint:
            self.maybe_checkpoint_wal()

    def _publish_committed(self, pending: Sequence[StateEvent]) -> None:
        """Publish from the durable log rather than this transaction alone.

        broker.publish(pending) would advance the broker cursor past events a
        detached worker committed earlier but nobody polled yet, so they would
        never be delivered. Polling publishes local and external rows in order.
        """
        try:
            self.poll_external_events()
        except Exception:
            # The commit already succeeded; never report it as a failure.
            LOGGER.warning(
                "Cannot read committed state events from %s; forcing subscriber resync",
                self.path,
                exc_info=True,
            )
            self.broker.force_resync(max(event.revision for event in pending))

    @staticmethod
    def _begin_immediate(conn: sqlite3.Connection) -> None:
        deadline = time.monotonic() + (SQLITE_BUSY_TIMEOUT_MS / 1000.0)
        while True:
            try:
                conn.execute("BEGIN IMMEDIATE")
                return
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if ("locked" in message or "busy" in message) and time.monotonic() < deadline:
                    time.sleep(0.01)
                    continue
                raise

    @staticmethod
    def get_meta_unlocked(
        conn: sqlite3.Connection,
        key: str,
        default: str = "",
    ) -> str:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = ?",
            (key,),
        ).fetchone()
        return str(row[0]) if row is not None else default

    @staticmethod
    def set_meta_unlocked(
        conn: sqlite3.Connection,
        key: str,
        value: str,
    ) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (key, str(value)),
        )

    def get_meta(self, key: str, default: str = "") -> str:
        with self.read_connection() as conn:
            return self.get_meta_unlocked(conn, key, default)

    def current_revision(self) -> int:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'revision'"
            ).fetchone()
        try:
            return max(0, int(row[0])) if row is not None else 0
        except (TypeError, ValueError):
            return 0

    def emit_event_unlocked(
        self,
        conn: sqlite3.Connection,
        *,
        kind: str,
        machine_id: str = "local",
        workspace_id: str = "",
        conversation_id: str = "",
        run_id: str = "",
        agent: int | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> StateEvent:
        """Append a monotonic revision event inside an active write transaction."""
        now = utc_now()
        body = dict(payload or {})
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        cursor = conn.execute(
            """
            INSERT INTO state_events (
                created_at, kind, machine_id, workspace_id,
                conversation_id, run_id, agent, payload_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now,
                kind,
                str(machine_id or "local"),
                str(workspace_id or ""),
                str(conversation_id or ""),
                str(run_id or ""),
                int(agent) if agent is not None else None,
                encoded,
            ),
        )
        revision = int(cursor.lastrowid or 0)
        self.set_meta_unlocked(conn, "revision", str(revision))
        self._write_count += 1
        if self._write_count % EVENT_PRUNE_INTERVAL == 0:
            cutoff = revision - MAX_RETAINED_EVENTS
            if cutoff > 0:
                conn.execute(
                    "DELETE FROM state_events WHERE revision <= ?",
                    (cutoff,),
                )
        event = StateEvent(
            revision=revision,
            created_at=now,
            kind=kind,
            machine_id=str(machine_id or "local"),
            workspace_id=str(workspace_id or ""),
            conversation_id=str(conversation_id or ""),
            run_id=str(run_id or ""),
            agent=int(agent) if agent is not None else None,
            payload=body,
        )
        pending = getattr(self._tx_local, "pending_events", None)
        if isinstance(pending, list):
            pending.append(event)
        return event

    def emit_event(
        self,
        *,
        kind: str,
        machine_id: str = "local",
        workspace_id: str = "",
        conversation_id: str = "",
        run_id: str = "",
        agent: int | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> StateEvent:
        with self.transaction() as conn:
            return self.emit_event_unlocked(
                conn,
                kind=kind,
                machine_id=machine_id,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                run_id=run_id,
                agent=agent,
                payload=payload,
            )

    def events_since(
        self,
        since_revision: int,
        *,
        limit: int = 200,
        workspace_ids: Sequence[str] | None = None,
        run_ids: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
    ) -> tuple[list[StateEvent], int, bool]:
        """Return (events, latest_revision, resync_required).

        Kept as a 3-tuple for existing callers. Use events_since_page() to
        detect a truncated page (has_more / next_revision).
        """
        page = self.events_since_page(
            since_revision,
            limit=limit,
            workspace_ids=workspace_ids,
            run_ids=run_ids,
            kinds=kinds,
        )
        return page.events, page.latest_revision, page.resync_required

    def events_since_page(
        self,
        since_revision: int,
        *,
        limit: int = 200,
        workspace_ids: Sequence[str] | None = None,
        run_ids: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
    ) -> EventPage:
        """Return one page of events after ``since_revision`` (see EventPage)."""
        since = max(0, int(since_revision))
        page_limit = min(max(1, int(limit)), 1_000)
        ws_filter = frozenset(str(x).strip() for x in (workspace_ids or ()) if str(x).strip()) or None
        run_filter = frozenset(str(x).strip() for x in (run_ids or ()) if str(x).strip()) or None
        kind_filter = frozenset(str(x).strip() for x in (kinds or ()) if str(x).strip()) or None
        fetch_limit = page_limit * 4 if (ws_filter or run_filter or kind_filter) else page_limit

        with self.read_connection() as conn:
            # Read bounds and rows from one WAL snapshot so latest_revision
            # and the rows agree and has_more is exact under concurrent commits.
            own_snapshot = not conn.in_transaction
            if own_snapshot:
                conn.execute("BEGIN")
            try:
                bounds = conn.execute(
                    "SELECT MIN(revision), MAX(revision) FROM state_events"
                ).fetchone()
                min_rev = int(bounds[0]) if bounds and bounds[0] is not None else 0
                max_rev = int(bounds[1]) if bounds and bounds[1] is not None else 0
                meta_rev_row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'revision'"
                ).fetchone()
                meta_rev = max(0, int(meta_rev_row[0])) if meta_rev_row is not None else 0
                latest_revision = max(max_rev, meta_rev)
                # A reconnect can carry a higher revision from before a restore.
                # Reset it in the handshake, or the stream will silently discard
                # every new event until this database reaches the old revision.
                if since > latest_revision or (since > 0 and min_rev > 0 and since < min_rev - 1):
                    return EventPage([], latest_revision, True, False, latest_revision)

                rows = conn.execute(
                    """
                    SELECT revision, created_at, kind, machine_id, workspace_id,
                           conversation_id, run_id, agent, payload_json
                    FROM state_events
                    WHERE revision > ?
                    ORDER BY revision ASC
                    LIMIT ?
                    """,
                    (since, fetch_limit),
                ).fetchall()
            finally:
                if own_snapshot and conn.in_transaction:
                    conn.execute("COMMIT")
        matched: list[StateEvent] = []
        last_examined = since
        for row in rows:
            event = StateEvent.from_row(row)
            last_examined = event.revision
            if event.matches(
                workspace_ids=ws_filter,
                run_ids=run_filter,
                kinds=kind_filter,
            ):
                matched.append(event)
                if len(matched) >= page_limit:
                    break
        has_more = last_examined < latest_revision and (
            len(matched) >= page_limit or len(rows) == fetch_limit
        )
        next_revision = last_examined if has_more else max(last_examined, latest_revision)
        return EventPage(matched, latest_revision, False, has_more, next_revision)

    def poll_external_events(self) -> list[StateEvent]:
        """Publish every committed-but-unpublished event in revision order.

        Covers this process's commits and other processes' (e.g. detached
        workers). When retention pruned events the broker never published,
        every subscriber is forced to resync instead of silently skipping them.
        """
        published: list[StateEvent] = []
        for _ in range(POLL_MAX_PAGES):
            page = self.events_since_page(self.broker.published_revision, limit=500)
            if page.resync_required:
                self.broker.force_resync(page.latest_revision)
                break
            if page.events:
                self.broker.publish(page.events)
                published.extend(page.events)
            if not page.has_more:
                break
        return published

    def resolve_workspace_id(self, workspace_path: str) -> str:
        """Look up the canonical registered workspace_id for a directory path."""
        normalized = _normalize_path(workspace_path)
        if not normalized:
            return ""
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT workspace_id FROM workspaces WHERE path = ?",
                (normalized,),
            ).fetchone()
        return str(row[0]) if row is not None else ""

    def resolve_workspace_id_unlocked(
        self,
        conn: sqlite3.Connection,
        workspace_path: str,
    ) -> str:
        normalized = _normalize_path(workspace_path)
        if not normalized:
            return ""
        row = conn.execute(
            "SELECT workspace_id FROM workspaces WHERE path = ?",
            (normalized,),
        ).fetchone()
        return str(row[0]) if row is not None else ""

    # --- Runs helpers (O(1) per-run WAL access) ---

    def get_run_payload(self, run_id: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT payload_json FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        try:
            value = json.loads(row[0])
            return value if isinstance(value, dict) else None
        except (TypeError, ValueError):
            return None

    def load_all_run_payloads(self) -> tuple[list[dict[str, Any]], int]:
        with self.read_connection() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM runs ORDER BY created_at ASC, run_id ASC"
            ).fetchall()
            rev_text = self.get_meta_unlocked(conn, "runs_revision", "0")
        runs: list[dict[str, Any]] = []
        for (raw,) in rows:
            try:
                value = json.loads(raw)
                if isinstance(value, dict):
                    runs.append(value)
            except (TypeError, ValueError):
                continue
        try:
            rev = max(0, int(rev_text or 0))
        except (TypeError, ValueError):
            rev = 0
        return runs, rev

    def runs_revision(self) -> int:
        try:
            return max(0, int(self.get_meta("runs_revision", "0") or 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _decode_run_rows(rows: Sequence[tuple[Any, ...]]) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for (raw,) in rows:
            try:
                value = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict):
                runs.append(value)
        return runs

    def load_run_deltas(
        self,
        since_revision: int,
    ) -> tuple[list[dict[str, Any]], set[str], int, bool]:
        """Return (changed_runs, deleted_run_ids, runs_revision, full_reload_required).

        Reads only rows whose row_revision is newer than ``since_revision``
        plus their deletion tombstones, all from one WAL snapshot. When the
        cursor is unusable (unset, ahead of this DB after a restore, or older
        than the pruned tombstone watermark) every run is returned from the
        same snapshot with full_reload_required=True.
        """
        try:
            since = int(since_revision)
        except (TypeError, ValueError):
            since = 0
        changed_rows: list[tuple[Any, ...]] = []
        deleted_ids: set[str] = set()
        full = False
        with self.read_connection() as conn:
            own_snapshot = not conn.in_transaction
            if own_snapshot:
                conn.execute("BEGIN")
            try:
                current = self._meta_int_unlocked(conn, "runs_revision")
                pruned_through = self._meta_int_unlocked(conn, "run_deletions_pruned_through")
                if since <= 0 or since > current or since < pruned_through:
                    full = True
                    changed_rows = conn.execute(
                        "SELECT payload_json FROM runs ORDER BY created_at ASC, run_id ASC"
                    ).fetchall()
                elif since < current:
                    changed_rows = conn.execute(
                        """
                        SELECT payload_json FROM runs
                        WHERE row_revision > ?
                        ORDER BY created_at DESC, run_id DESC
                        """,
                        (since,),
                    ).fetchall()
                    # A tombstone never hides a row that exists again.
                    deleted_ids = {
                        str(row[0])
                        for row in conn.execute(
                            """
                            SELECT d.run_id FROM run_deletions AS d
                            WHERE d.row_revision > ?
                              AND NOT EXISTS (
                                  SELECT 1 FROM runs AS r WHERE r.run_id = d.run_id
                              )
                            """,
                            (since,),
                        ).fetchall()
                    }
            finally:
                if own_snapshot and conn.in_transaction:
                    conn.execute("COMMIT")
        return self._decode_run_rows(changed_rows), deleted_ids, current, full

    def _prune_run_deletions_unlocked(self, conn: sqlite3.Connection) -> None:
        """Keep at most MAX_RUN_DELETION_TOMBSTONES; advance the pruned watermark."""
        count = int(conn.execute("SELECT COUNT(*) FROM run_deletions").fetchone()[0])
        excess = count - MAX_RUN_DELETION_TOMBSTONES
        if excess <= 0:
            return
        row = conn.execute(
            """
            SELECT MAX(row_revision) FROM (
                SELECT row_revision FROM run_deletions
                ORDER BY row_revision ASC
                LIMIT ?
            )
            """,
            (excess,),
        ).fetchone()
        if row is None or row[0] is None:
            return
        cutoff = int(row[0])
        conn.execute("DELETE FROM run_deletions WHERE row_revision <= ?", (cutoff,))
        previous = self._meta_int_unlocked(conn, "run_deletions_pruned_through")
        if cutoff > previous:
            self.set_meta_unlocked(conn, "run_deletions_pruned_through", str(cutoff))

    def upsert_run_payloads(
        self,
        runs: Mapping[str, dict[str, Any]],
        *,
        deleted_run_ids: set[str] | None = None,
        changed_run_ids: set[str] | None = None,
        emit_events: bool = True,
    ) -> int:
        """Atomically persist changed/deleted runs and emit state events."""
        deleted = set(deleted_run_ids or ())
        targets = (
            {rid: runs[rid] for rid in changed_run_ids if rid in runs}
            if changed_run_ids is not None
            else dict(runs)
        )
        with self.transaction() as conn:
            current_runs_rev = self._meta_int_unlocked(conn, "runs_revision")
            # Every row this call touches is stamped with the revision it
            # publishes; runs_revision only advances if something changed.
            next_runs_rev = current_runs_rev + 1
            target_ids = [rid for rid in targets if rid not in deleted]
            existing_rows: dict[str, tuple[str, int, str]] = {}
            for start in range(0, len(target_ids), 500):
                batch = target_ids[start : start + 500]
                placeholders = ",".join("?" * len(batch))
                for row in conn.execute(
                    f"SELECT run_id, updated_at, version, payload_json FROM runs WHERE run_id IN ({placeholders})",
                    batch,
                ).fetchall():
                    existing_rows[str(row[0])] = (str(row[1]), int(row[2]), str(row[3]))
            mutated = False
            for run_id, payload in targets.items():
                if run_id in deleted:
                    continue
                updated_at = str(payload.get("updated_at") or "")
                encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                existing = existing_rows.get(run_id)
                if existing is not None and existing[2] == encoded:
                    continue
                next_version = (existing[1] + 1) if existing else 1
                workspace_path = str(payload.get("workspace") or "")
                workspace_id = self.resolve_workspace_id_unlocked(conn, workspace_path)
                conn.execute(
                    """
                    INSERT INTO runs (
                        run_id, workspace, workspace_id, conversation_id, turn_id,
                        status, created_at, updated_at, worker_pid, finalized_agent,
                        payload_json, version, row_revision
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                        workspace = excluded.workspace,
                        workspace_id = excluded.workspace_id,
                        conversation_id = excluded.conversation_id,
                        turn_id = excluded.turn_id,
                        status = excluded.status,
                        created_at = excluded.created_at,
                        updated_at = excluded.updated_at,
                        worker_pid = excluded.worker_pid,
                        finalized_agent = excluded.finalized_agent,
                        payload_json = excluded.payload_json,
                        version = excluded.version,
                        row_revision = excluded.row_revision
                    """,
                    (
                        run_id,
                        workspace_path,
                        workspace_id,
                        str(payload.get("conversation_id") or ""),
                        str(payload.get("turn_id") or ""),
                        str(payload.get("status") or ""),
                        str(payload.get("created_at") or ""),
                        updated_at,
                        payload.get("worker_pid"),
                        payload.get("finalized_agent"),
                        encoded,
                        next_version,
                        next_runs_rev,
                    ),
                )
                if existing is None:
                    # Re-creating a deleted run_id supersedes its tombstone.
                    conn.execute("DELETE FROM run_deletions WHERE run_id = ?", (run_id,))
                mutated = True
                if emit_events:
                    status = str(payload.get("status") or "")
                    kind = (
                        "run.created"
                        if existing is None
                        else "run.finalized"
                        if status == "finalized"
                        else "run.discarded"
                        if status == "discarded"
                        else "run.updated"
                    )
                    self.emit_event_unlocked(
                        conn,
                        kind=kind,
                        workspace_id=workspace_id,
                        conversation_id=str(payload.get("conversation_id") or ""),
                        run_id=run_id,
                        payload={
                            "status": status,
                            "event_count": int(payload.get("event_count") or 0),
                            "finalized_agent": payload.get("finalized_agent"),
                            "recommended_agent": payload.get("recommended_agent"),
                        },
                    )
            tombstoned = False
            for run_id in deleted:
                cursor = conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
                if cursor.rowcount:
                    mutated = True
                    tombstoned = True
                    conn.execute(
                        "INSERT OR REPLACE INTO run_deletions (run_id, row_revision) VALUES (?, ?)",
                        (run_id, next_runs_rev),
                    )
                    if emit_events:
                        self.emit_event_unlocked(
                            conn,
                            kind="run.deleted",
                            run_id=run_id,
                            payload={"deleted": True},
                        )
            if not mutated:
                return current_runs_rev
            if tombstoned:
                self._prune_run_deletions_unlocked(conn)
            self.set_meta_unlocked(conn, "runs_revision", str(next_runs_rev))
            return next_runs_rev
