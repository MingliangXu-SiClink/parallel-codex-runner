"""Conversation listing, search, turn lookup, and ChatGPT/Codex import handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ...codex_app_server import (
    MAX_AUTOMATIC_IMPORTED_HISTORY_BYTES,
    MAX_AUTOMATIC_IMPORTED_HISTORY_MESSAGES,
)
from ...conversation_service import (
    DEFAULT_CONVERSATION_LIST_PAGE_BYTES,
    MAX_CONVERSATION_LIST_PAGE_BYTES,
    MAX_CONVERSATION_LIST_PAGE_SIZE,
)
from ...plugin.errors import PluginRunError
from ...plugin.constants import DEFAULT_EVENT_PAGE_BYTES, DEFAULT_RUN_LIST_PAGE_BYTES
from ..errors import RemoteControllerError
from ..protocol import RemoteRequest


class ConversationHandlersMixin:
    def _imported_start_arguments(
        self, body: Mapping[str, Any], workspace_id: str | None,
    ) -> dict[str, Any]:
        if not {"imported_conversation_id", "imported_message_indices", "imported_message_ranges"}.intersection(body):
            return {}
        conversation_id = body.get("imported_conversation_id")
        indices = body.get("imported_message_indices", [])
        raw_ranges = body.get("imported_message_ranges", [])
        error = "Select up to 400 distinct messages or excerpts from the imported conversation."
        if (
            not workspace_id
            or not isinstance(conversation_id, str)
            or not conversation_id.startswith("chatgpt:")
            or not isinstance(indices, list)
            or not isinstance(raw_ranges, list)
            or len(indices) + len(raw_ranges) > 400
            or any(type(index) is not int or not 0 <= index < 100_000 for index in indices)
            or len(set(indices)) != len(indices)
            or body.get("resume_session_id")
        ):
            raise RemoteControllerError("invalid_argument", error)
        full = set(indices)
        ranges: dict[int, tuple[int, int]] = {}
        for item in raw_ranges:
            if not isinstance(item, dict):
                raise RemoteControllerError("invalid_argument", error)
            index, start, end = (item.get(key) for key in ("index", "start", "end"))
            if (
                type(index) is not int or type(start) is not int or type(end) is not int
                or not 0 <= index < 100_000 or not 0 <= start < end <= 64 * 1024 * 1024
                or index in full or index in ranges
            ):
                raise RemoteControllerError("invalid_argument", error)
            ranges[index] = (start, end)
        imported = self.imported_chatgpt.get(workspace_id, conversation_id)
        if indices or ranges:
            messages = self.imported_chatgpt.selected_messages(
                workspace_id, conversation_id, indices, max_bytes=96 * 1024, ranges=ranges,
            )
            truncated = False
        else:
            messages, truncated = self.imported_chatgpt.automatic_messages(
                workspace_id, conversation_id,
                max_bytes=MAX_AUTOMATIC_IMPORTED_HISTORY_BYTES,
                max_messages=MAX_AUTOMATIC_IMPORTED_HISTORY_MESSAGES,
            )
        return {
            "conversation_id": imported["conversation_id"],
            "imported_chatgpt_title": imported["title"],
            "imported_chatgpt_messages": messages,
            **({"imported_history_source_messages": imported["message_count"]} if truncated else {}),
        }

    def _chatgpt_import_workspace(self, request: RemoteRequest) -> str:
        workspace_id = self._text(request.body, "workspace_id")
        self.registry.require(workspace_id)
        return workspace_id

    def _chatgpt_import_begin(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        source_id = body.get("source_id")
        if isinstance(source_id, str) and source_id.strip().startswith("codex:"):
            raise RemoteControllerError("invalid_argument", "Choose a local Codex conversation from its catalog")
        return self.imported_chatgpt.begin(
            self._chatgpt_import_workspace(request),
            source_id, body.get("snapshot_id"), body.get("title"),
            body.get("message_count"), body.get("piece_count"),
        )

    def _chatgpt_import_append(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.imported_chatgpt.append(
            self._chatgpt_import_workspace(request), self._text(body, "conversation_id"),
            body.get("snapshot_id"), body.get("offset"), body.get("pieces"),
        )

    def _chatgpt_import_finish(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return {"import": self.imported_chatgpt.finish(
            self._chatgpt_import_workspace(request), self._text(body, "conversation_id"), body.get("snapshot_id"),
        )}

    def _chatgpt_import_list(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.imported_chatgpt.list(
            self._chatgpt_import_workspace(request), body.get("cursor", ""), body.get("limit", 40),
        )

    def _chatgpt_import_get(self, request: RemoteRequest) -> dict[str, Any]:
        return {"import": self.imported_chatgpt.get(
            self._chatgpt_import_workspace(request), self._text(request.body, "conversation_id"),
        )}

    def _chatgpt_import_messages(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.imported_chatgpt.messages(
            self._chatgpt_import_workspace(request), self._text(body, "conversation_id"),
            body.get("cursor", 0), body.get("limit", 24),
        )

    def _chatgpt_import_search(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.imported_chatgpt.search(
            self._chatgpt_import_workspace(request), body.get("query"), body.get("cursor", ""), body.get("limit", 40),
        )

    def _codex_import_catalog(self, request: RemoteRequest) -> dict[str, Any]:
        self._chatgpt_import_workspace(request)
        body = request.body
        return self.codex_import.catalog(
            body.get("query", ""), body.get("cursor", ""), body.get("limit", 40),
            body.get("include_archived", False),
        )

    def _codex_import_preview(self, request: RemoteRequest) -> dict[str, Any]:
        self._chatgpt_import_workspace(request)
        body = request.body
        return self.codex_import.preview(
            body.get("session_id"), body.get("cursor", 0), body.get("limit", 24),
        )

    def _codex_import_select(self, request: RemoteRequest) -> dict[str, Any]:
        return self.codex_import.select(
            self._chatgpt_import_workspace(request), request.body.get("session_id"), self.imported_chatgpt,
        )

    def _conversations_list(self, request: RemoteRequest) -> dict[str, Any]:
        workspace_id = str(request.body.get("workspace_id") or "").strip()
        conversation_cursor = self._text(request.body, "cursor", required=False)
        workspace = ""
        if workspace_id:
            workspace, _ = self._workspace({"workspace_id": workspace_id}, history=True)
        context = self._conversation_context(workspace_id)
        if not conversation_cursor:
            # The cursor-less (first-page) call historically re-scanned every
            # run page to synchronize the conversation store. With hundreds of
            # historical runs that is many list_runs round-trips on every call.
            # Skip the full resync when runs.json has not changed since the last
            # sync for this workspace: the conversation store is already current.
            state_path = getattr(self.manager, "state_path", None)
            state_store = getattr(self.manager, "_state_store", None)
            stamp_key = (workspace, workspace_id)
            current_stamp: tuple[int, int] | None = None
            if state_store is not None and getattr(state_store, "uses_sqlite", False):
                rev = self.state_db.runs_revision()
                current_stamp = (rev, rev)
            elif state_path is not None:
                try:
                    st = state_path.stat()
                    current_stamp = (st.st_mtime_ns, st.st_size)
                except OSError:
                    current_stamp = None
            if (
                current_stamp is not None
                and current_stamp == self._conversation_runs_stamps.get(stamp_key)
            ):
                pass  # conversation store already synchronized for this state revision
            else:
                run_cursor = ""
                seen_cursors: set[str] = set()
                while True:
                    page = self.manager.list_runs(
                        limit=100,
                        cursor=run_cursor,
                        max_bytes=DEFAULT_RUN_LIST_PAGE_BYTES,
                        workspace=workspace,
                    )
                    page_runs = [
                        run
                        for run in page.get("runs", [])
                        if isinstance(run, Mapping)
                    ]
                    # Listing is a read: persist only durable changes so an
                    # unchanged page never writes SQLite or floods events.
                    self.conversations.synchronize_runs(
                        page_runs,
                        skip_volatile_write=True,
                        **context,
                    )
                    if not page.get("has_more"):
                        break
                    next_cursor = str(page.get("next_cursor") or "").strip()
                    if not next_cursor or next_cursor == run_cursor or next_cursor in seen_cursors:
                        raise PluginRunError(
                            "Run history pagination stopped making progress",
                            error_code="pcr_state_error",
                            user_message="Conversation history could not be loaded completely. Try again.",
                        )
                    seen_cursors.add(next_cursor)
                    run_cursor = next_cursor
                self._conversation_runs_stamps[stamp_key] = current_stamp
        return self.conversations.list_conversations(
            machine_id=context["machine_id"],
            workspace_id=workspace_id,
            limit=self._integer(
                request.body,
                "limit",
                default=MAX_CONVERSATION_LIST_PAGE_SIZE,
                minimum=1,
                maximum=MAX_CONVERSATION_LIST_PAGE_SIZE,
            ),
            cursor=conversation_cursor,
            max_bytes=self._integer(
                request.body,
                "max_bytes",
                default=DEFAULT_CONVERSATION_LIST_PAGE_BYTES,
                minimum=4 * 1024,
                maximum=MAX_CONVERSATION_LIST_PAGE_BYTES,
            ),
        )

    def _conversations_search(self, request: RemoteRequest) -> dict[str, Any]:
        workspace, _ = self._workspace(request.body)
        return self.manager.search_conversation_text(
            query=self._text(request.body, "query"), workspace=workspace,
            cursor=self._text(request.body, "cursor", required=False),
        )

    def _conversations_get(self, request: RemoteRequest) -> dict[str, Any]:
        return self.conversations.get_conversation(
            self._text(request.body, "conversation_id")
        )

    def _conversations_rename(self, request: RemoteRequest) -> dict[str, Any]:
        workspace, workspace_id = self._workspace(request.body)
        title = self._text(request.body, "title")
        conversation_id = self._text(request.body, "conversation_id")
        record = self.conversations.state.conversation(conversation_id)
        resume_session_id = ""
        if record is None:
            run_id = self._text(request.body, "run_id", required=False)
            if run_id:
                run = self.manager.get_run(run_id)
                if str(Path(str(run.get("workspace") or "")).resolve()) != workspace:
                    raise ValueError("Conversation belongs to another workspace")
                result = self.conversations.synchronize_run(
                    run, **self._conversation_context(workspace_id))
                conversation_id = result["conversation_snapshot"]["conversation"]["conversation_id"]
            else:
                resume_session_id = self._text(request.body, "resume_session_id")
                if conversation_id != f"resume:{resume_session_id}":
                    raise ValueError("Conversation does not match the resume session")
                # Resolve through the existing workspace-checked session reader.
                self.manager.resume_history(workspace, resume_session_id, limit=1)
        record = self.conversations.state.rename_conversation(
            conversation_id, title, workspace_id=workspace_id,
            resume_session_id=resume_session_id, workspace_path=workspace,
            **{key: value for key, value in self._conversation_context(workspace_id).items()
               if key != "workspace_id"},
        )
        return {"conversation": record.to_mapping()}

    def _turns_get(self, request: RemoteRequest) -> dict[str, Any]:
        # ``runs.get`` is a legacy alias: it requires run_id and ignores turn_id.
        body = request.body
        legacy_run_lookup = request.action == "runs.get"
        selector: dict[str, Any] = (
            {"run_id": self._text(body, "run_id")}
            if legacy_run_lookup
            else {
                "run_id": self._text(body, "run_id", required=False),
                "turn_id": self._text(body, "turn_id", required=False),
            }
        )
        result = self.conversations.get_turn(
            **selector,
            **self._conversation_context(
                str(body.get("workspace_id") or "").strip()
            ),
            include_events=self._boolean(body, "include_events", default=False),
            cursor=self._integer(body, "cursor", default=0, minimum=0),
            event_limit=self._integer(body, "event_limit", default=50, minimum=1),
            event_max_bytes=self._integer(
                body,
                "event_max_bytes",
                default=DEFAULT_EVENT_PAGE_BYTES,
                minimum=4 * 1024,
            ),
        )
        return self._refresh_workspace_context_from_turn(result)

    def _refresh_workspace_context_from_turn(
        self,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        workspace = str(result.get("workspace") or "").strip()
        run_id = str(result.get("run_id") or "").strip()
        workspace_id = ""
        record = None
        registry_revision = 0
        if workspace:
            resolved_workspace = str(Path(workspace).expanduser().resolve())
            registry = self.registry.list()
            registry_revision = int(registry["revision"])
            record = next(
                (
                    item
                    for item in registry.get("workspaces", [])
                    if str(item.get("path") or "") == resolved_workspace
                ),
                None,
            )
            if isinstance(record, Mapping):
                workspace_id = str(record.get("workspace_id") or "").strip()
        snapshot = result.get("conversation_snapshot")
        snapshot_workspace = (
            snapshot.get("workspace") if isinstance(snapshot, Mapping) else None
        )
        snapshot_workspace_id = (
            str(snapshot_workspace.get("workspace_id") or "").strip()
            if isinstance(snapshot_workspace, Mapping)
            else ""
        )
        if (
            workspace_id
            and snapshot_workspace_id != workspace_id
            and isinstance(result.get("agents"), list)
        ):
            result = self.conversations.synchronize_run(
                result,
                skip_volatile_write=True,
                **self._conversation_context(workspace_id),
            )
        if workspace_id:
            result["workspace_id"] = workspace_id

        promotion = result.get("session_promotion")
        session_id = (
            str(promotion.get("session_id") or "").strip()
            if isinstance(promotion, dict)
            else ""
        )
        # Reading a retained turn can outlive its directory. Only repair a
        # promoted session in a workspace that is still present.
        if session_id and run_id and record is not None and record.get("available"):
            if str(record.get("last_run_id") or "") != run_id:
                # Only the workspace's current run may repair its context, so
                # reading an older turn must not open a registry write.
                return result
            if str(record.get("last_resume_session_id") or "") == session_id:
                # Steady-state poll: the promoted session is already recorded.
                result["workspace_id"] = workspace_id
                result["workspace_revision"] = registry_revision
                return result
            workspace_id, revision = self._update_workspace_run_context(
                workspace,
                run_id=run_id,
                resume_session_id=session_id,
                only_if_current_run=True,
            )
            if workspace_id:
                result["workspace_id"] = workspace_id
                result["workspace_revision"] = revision
        return result

