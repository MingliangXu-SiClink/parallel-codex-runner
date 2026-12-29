from __future__ import annotations

import json
import os
import threading
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterator

from .filesystem import FileSystemBrowser
from .protocol import utc_now
from ..state_db import DEFAULT_STATE_DB_NAME, PCRStateDB

try:
    import fcntl
except ImportError:  # pragma: no cover - supported Unix endpoints have fcntl
    fcntl = None


REGISTRY_VERSION = 1


class WorkspaceRegistryError(RuntimeError):
    """Workspace registry state or revision is invalid."""


@dataclass
class RegisteredWorkspace:
    workspace_id: str
    path: str
    name: str
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    last_opened_at: str = field(default_factory=utc_now)
    last_run_id: str = ""
    last_resume_session_id: str = ""

    @classmethod
    def from_mapping(cls, value: object) -> "RegisteredWorkspace | None":
        if not isinstance(value, dict):
            return None
        workspace_id = str(value.get("workspace_id") or "").strip()
        path = str(value.get("path") or "").strip()
        if not workspace_id or not path:
            return None
        return cls(
            workspace_id=workspace_id,
            path=path,
            name=str(value.get("name") or Path(path).name or path),
            created_at=str(value.get("created_at") or utc_now()),
            updated_at=str(value.get("updated_at") or utc_now()),
            last_opened_at=str(value.get("last_opened_at") or utc_now()),
            last_run_id=str(value.get("last_run_id") or ""),
            last_resume_session_id=str(
                value.get("last_resume_session_id") or ""
            ),
        )


class WorkspaceRegistry:
    """Persistent bookmarks for multiple remotely managed workspaces.

    Registration is not an access grant. A paired device may browse any path the
    daemon's machine user can read, then register useful directories for quick access.
    """

    def __init__(
        self,
        path: Path,
        browser: FileSystemBrowser | None = None,
        *,
        state_db: PCRStateDB | None = None,
    ) -> None:
        self.path = path.expanduser().resolve()
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        self.browser = browser or FileSystemBrowser()
        self._thread_lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.path.parent.chmod(0o700)
        except OSError:
            pass
        self._owns_db = state_db is None
        if state_db is not None:
            self._db = state_db
        else:
            db_path = (
                self.path.parent / DEFAULT_STATE_DB_NAME
                if self.path.name == "workspaces.json"
                else self.path.with_suffix(".sqlite3")
            )
            self._db = PCRStateDB(db_path)
        self._migrate_legacy_if_needed()

    def close(self) -> None:
        if self._owns_db:
            self._db.close()

    def _migrate_legacy_if_needed(self) -> None:
        migration_key = f"legacy_migrated_workspaces:{self.path}"
        if self._db.get_meta(migration_key) == "1":
            return
        with self._db.transaction() as conn:
            if self._db.get_meta_unlocked(conn, migration_key) == "1":
                return
            existing_count = int(
                conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0]
            )
            if existing_count == 0 and self.path.exists():
                revision, selected, records = self._read_legacy_json()
                for record in records.values():
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO workspaces (
                            workspace_id, path, name, created_at, updated_at,
                            last_opened_at, last_run_id, last_resume_session_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record.workspace_id,
                            record.path,
                            record.name,
                            record.created_at,
                            record.updated_at,
                            record.last_opened_at,
                            record.last_run_id,
                            record.last_resume_session_id,
                        ),
                    )
                self._db.set_meta_unlocked(
                    conn, "workspace_registry_revision", str(revision)
                )
                self._db.set_meta_unlocked(
                    conn, "selected_workspace_id", selected
                )
            else:
                if not self._db.get_meta_unlocked(conn, "workspace_registry_revision"):
                    self._db.set_meta_unlocked(conn, "workspace_registry_revision", "0")
                if not self._db.get_meta_unlocked(conn, "selected_workspace_id"):
                    self._db.set_meta_unlocked(conn, "selected_workspace_id", "")
            self._db.set_meta_unlocked(conn, migration_key, "1")

    def _read_legacy_json(self) -> tuple[int, str, dict[str, RegisteredWorkspace]]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return 0, "", {}
        except (OSError, ValueError) as exc:
            raise WorkspaceRegistryError(
                f"Cannot read workspace registry: {self.path}"
            ) from exc
        if not isinstance(payload, dict):
            raise WorkspaceRegistryError("Workspace registry root is invalid")
        try:
            version = int(payload.get("version") or 0)
            revision = max(0, int(payload.get("revision") or 0))
        except (TypeError, ValueError, OverflowError) as exc:
            raise WorkspaceRegistryError("Workspace registry state is invalid") from exc
        if version != REGISTRY_VERSION:
            raise WorkspaceRegistryError(
                f"Workspace registry version {version} is not supported"
            )
        records: dict[str, RegisteredWorkspace] = {}
        for value in payload.get("workspaces", []):
            record = RegisteredWorkspace.from_mapping(value)
            if record is not None:
                records[record.workspace_id] = record
        return (
            revision,
            str(payload.get("selected_workspace_id") or ""),
            records,
        )

    @staticmethod
    def _row_to_record(row: tuple[Any, ...]) -> RegisteredWorkspace:
        return RegisteredWorkspace(
            workspace_id=str(row[0]),
            path=str(row[1]),
            name=str(row[2]),
            created_at=str(row[3]),
            updated_at=str(row[4]),
            last_opened_at=str(row[5]),
            last_run_id=str(row[6] or ""),
            last_resume_session_id=str(row[7] or ""),
        )

    def _read_db(self, conn: Any) -> tuple[int, str, dict[str, RegisteredWorkspace]]:
        try:
            revision = max(
                0,
                int(self._db.get_meta_unlocked(conn, "workspace_registry_revision", "0") or 0),
            )
        except (TypeError, ValueError):
            revision = 0
        selected = self._db.get_meta_unlocked(conn, "selected_workspace_id", "")
        rows = conn.execute(
            """
            SELECT workspace_id, path, name, created_at, updated_at,
                   last_opened_at, last_run_id, last_resume_session_id
            FROM workspaces
            ORDER BY created_at ASC
            """
        ).fetchall()
        records = {str(row[0]): self._row_to_record(row) for row in rows}
        return revision, selected, records

    @staticmethod
    def _upsert_record(conn: Any, record: RegisteredWorkspace) -> None:
        conn.execute(
            """
            INSERT INTO workspaces (
                workspace_id, path, name, created_at, updated_at,
                last_opened_at, last_run_id, last_resume_session_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(workspace_id) DO UPDATE SET
                path = excluded.path,
                name = excluded.name,
                created_at = excluded.created_at,
                updated_at = excluded.updated_at,
                last_opened_at = excluded.last_opened_at,
                last_run_id = excluded.last_run_id,
                last_resume_session_id = excluded.last_resume_session_id
            """,
            (
                record.workspace_id,
                record.path,
                record.name,
                record.created_at,
                record.updated_at,
                record.last_opened_at,
                record.last_run_id,
                record.last_resume_session_id,
            ),
        )

    @staticmethod
    def _check_revision(actual: int, expected: int | None) -> None:
        if expected is not None and expected != actual:
            raise WorkspaceRegistryError(
                f"Workspace registry changed: expected revision {expected}, "
                f"current revision is {actual}"
            )

    @staticmethod
    def _record_mapping(
        record: RegisteredWorkspace,
        selected_workspace_id: str,
    ) -> dict[str, Any]:
        path = Path(record.path)
        value = asdict(record)
        value.update(
            {
                "selected": record.workspace_id == selected_workspace_id,
                "available": path.is_dir(),
                "readable": os.access(path, os.R_OK | os.X_OK),
                "writable": os.access(path, os.W_OK),
            }
        )
        return value

    def list(self) -> dict[str, Any]:
        with self._db.read_connection() as conn:
            revision, selected, records = self._read_db(conn)
        ordered = sorted(
            records.values(),
            key=lambda item: (
                item.created_at,
                item.name.casefold(),
                item.workspace_id,
            ),
        )
        return {
            "revision": revision,
            "selected_workspace_id": selected or None,
            "workspaces": [
                self._record_mapping(record, selected) for record in ordered
            ],
        }

    def register(
        self,
        raw_path: str,
        *,
        name: str = "",
        select: bool = True,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        path = self.browser.resolve_directory(raw_path)
        now = utc_now()
        with self._db.transaction() as conn:
            revision, selected, records = self._read_db(conn)
            self._check_revision(revision, expected_revision)
            record = next(
                (item for item in records.values() if item.path == str(path)),
                None,
            )
            if record is None:
                record = RegisteredWorkspace(
                    workspace_id=f"ws-{uuid.uuid4().hex[:16]}",
                    path=str(path),
                    name=name.strip() or path.name or str(path),
                )
            else:
                record.name = name.strip() or record.name
                record.updated_at = now
                record.last_opened_at = now
            if select:
                selected = record.workspace_id
            revision += 1
            self._upsert_record(conn, record)
            self._db.set_meta_unlocked(conn, "workspace_registry_revision", str(revision))
            self._db.set_meta_unlocked(conn, "selected_workspace_id", selected)
            self._db.emit_event_unlocked(
                conn,
                kind="workspace.updated",
                workspace_id=record.workspace_id,
                payload={
                    "registry_revision": revision,
                    "selected_workspace_id": selected or None,
                    "action": "register",
                },
            )
            return {
                "revision": revision,
                "workspace": self._record_mapping(record, selected),
            }

    def require(self, workspace_id: str) -> RegisteredWorkspace:
        with self._db.read_connection() as conn:
            row = conn.execute(
                """
                SELECT workspace_id, path, name, created_at, updated_at,
                       last_opened_at, last_run_id, last_resume_session_id
                FROM workspaces
                WHERE workspace_id = ?
                """,
                (workspace_id,),
            ).fetchone()
        if row is None:
            raise WorkspaceRegistryError(f"Unknown workspace: {workspace_id}")
        return self._row_to_record(row)

    def select(
        self,
        workspace_id: str,
        *,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        with self._db.transaction() as conn:
            revision, _selected, records = self._read_db(conn)
            self._check_revision(revision, expected_revision)
            try:
                record = records[workspace_id]
            except KeyError as exc:
                raise WorkspaceRegistryError(
                    f"Unknown workspace: {workspace_id}"
                ) from exc
            self.browser.resolve_directory(record.path)
            record.last_opened_at = utc_now()
            record.updated_at = record.last_opened_at
            revision += 1
            self._upsert_record(conn, record)
            self._db.set_meta_unlocked(conn, "workspace_registry_revision", str(revision))
            self._db.set_meta_unlocked(conn, "selected_workspace_id", workspace_id)
            self._db.emit_event_unlocked(
                conn,
                kind="workspace.updated",
                workspace_id=workspace_id,
                payload={
                    "registry_revision": revision,
                    "selected_workspace_id": workspace_id,
                    "action": "select",
                },
            )
            return {
                "revision": revision,
                "workspace": self._record_mapping(record, workspace_id),
            }

    def remove(
        self,
        workspace_id: str,
        *,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        with self._db.transaction() as conn:
            revision, selected, records = self._read_db(conn)
            self._check_revision(revision, expected_revision)
            if workspace_id not in records:
                raise WorkspaceRegistryError(f"Unknown workspace: {workspace_id}")
            conn.execute(
                "DELETE FROM workspaces WHERE workspace_id = ?",
                (workspace_id,),
            )
            if selected == workspace_id:
                selected = ""
            revision += 1
            self._db.set_meta_unlocked(conn, "workspace_registry_revision", str(revision))
            self._db.set_meta_unlocked(conn, "selected_workspace_id", selected)
            self._db.emit_event_unlocked(
                conn,
                kind="workspace.updated",
                workspace_id=workspace_id,
                payload={
                    "registry_revision": revision,
                    "selected_workspace_id": selected or None,
                    "action": "remove",
                },
            )
            return {
                "revision": revision,
                "removed_workspace_id": workspace_id,
                "selected_workspace_id": selected or None,
            }

    def update_context(
        self,
        workspace_id: str,
        *,
        run_id: str | None = None,
        resume_session_id: str | None = None,
        expected_run_id: str | None = None,
    ) -> int | None:
        with self._db.transaction() as conn:
            revision, selected, records = self._read_db(conn)
            record = records.get(workspace_id)
            if record is None:
                return None
            if (
                expected_run_id is not None
                and record.last_run_id != expected_run_id
            ):
                return None
            changed = False
            if run_id is not None:
                changed = changed or record.last_run_id != run_id
                record.last_run_id = run_id
            if resume_session_id is not None:
                changed = (
                    changed
                    or record.last_resume_session_id != resume_session_id
                )
                record.last_resume_session_id = resume_session_id
            if not changed:
                return revision
            record.updated_at = utc_now()
            record.last_opened_at = record.updated_at
            revision += 1
            self._upsert_record(conn, record)
            self._db.set_meta_unlocked(conn, "workspace_registry_revision", str(revision))
            self._db.emit_event_unlocked(
                conn,
                kind="workspace.updated",
                workspace_id=workspace_id,
                run_id=record.last_run_id,
                payload={
                    "registry_revision": revision,
                    "last_run_id": record.last_run_id,
                    "action": "context",
                },
            )
            return revision
