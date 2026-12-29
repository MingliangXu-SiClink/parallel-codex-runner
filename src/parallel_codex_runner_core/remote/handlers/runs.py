"""Run execution, inspection, storage, model options, and prompt history handlers."""

from __future__ import annotations

from typing import Any

from ...codex_models import normalize_fast, read_fast
from ...continuation_source import DEFAULT_RECOMMEND_BY
from ...limits import MAX_AGENT_COUNT
from ...models import (
    DEFAULT_FOLLOW_UP_DELAY_SECONDS,
    DEFAULT_SUBAGENTS_LIMIT,
    DEFAULT_SYNTHESIS_AGENTS,
)
from ...plugin.answer_pages import DEFAULT_FINAL_MESSAGE_PAGE_BYTES
from ...plugin.history_pages import DEFAULT_HISTORY_PAGE_BYTES
from ...plugin.constants import (
    DEFAULT_EVENT_PAGE_BYTES,
    DEFAULT_RUN_LIST_PAGE_BYTES,
)
from ..errors import RemoteControllerError
from ..journal import CommandJournal
from ..protocol import RemoteRequest
from ..transcript import TRANSCRIPT_SCHEMA_VERSION, transcript_page
from ..workspace_files import MAX_WORKSPACE_FILE_CHUNK_BYTES


class RunHandlersMixin:
    def _runs_estimate(self, request: RemoteRequest) -> dict[str, Any]:
        workspace, _workspace_id = self._workspace(request.body)
        return self.manager.estimate(
            workspace=workspace,
            num_agents=self._integer(
                request.body,
                "num_agents",
                default=4,
                minimum=1,
                maximum=MAX_AGENT_COUNT,
            ),
            runs_dir=str(request.body.get("runs_dir") or "") or None,
            resume_session_id=(
                str(request.body.get("resume_session_id") or "") or None
            ),
            synthesis_agents=self._integer(
                request.body,
                "synthesis_agents",
                default=DEFAULT_SYNTHESIS_AGENTS,
                minimum=0,
                maximum=MAX_AGENT_COUNT,
            ),
        )

    def _runs_start(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        workspace, existing_id = self._workspace(body)
        imported_context = self._imported_start_arguments(body, existing_id)
        self._ensure_run_start_context(workspace, existing_id)
        workspace_id, revision = self._register_workspace(workspace, existing_id)
        max_parallel = body.get("max_parallel")
        if max_parallel is not None:
            max_parallel = self._integer(body, "max_parallel", minimum=1)
        result = self.conversations.start_turn(
            **self._conversation_context(workspace_id),
            **imported_context,
            submission_command=CommandJournal.identity(request),
            **({"supports_agent_questions": True} if "agent_questions" in request.client_capabilities else {}),
            prompt=self._text(body, "prompt"),
            workspace=workspace,
            num_agents=self._integer(
                body,
                "num_agents",
                default=4,
                minimum=1,
                maximum=MAX_AGENT_COUNT,
            ),
            max_parallel=max_parallel,
            serial=self._boolean(body, "serial", default=False),
            recommend_by=str(body.get("recommend_by") or DEFAULT_RECOMMEND_BY),
            model=str(body.get("model") or "") or None,
            effort=str(body.get("effort") or "") or None,
            resume_session_id=(str(body.get("resume_session_id") or "") or None),
            runs_dir=str(body.get("runs_dir") or "") or None,
            codex_bin=str(body.get("codex_bin") or "codex"),
            sync_back=self._boolean(body, "sync_back", default=True),
            keep_workspaces=self._boolean(body, "keep_workspaces", default=False),
            confirm_large_run=self._boolean(
                body, "confirm_large_run", default=False
            ),
            fast=read_fast(body),
            synthesis_agents=self._integer(
                body,
                "synthesis_agents",
                default=DEFAULT_SYNTHESIS_AGENTS,
                minimum=0,
                maximum=MAX_AGENT_COUNT,
            ),
            follow_up_delay=self._integer(
                body,
                "follow_up_delay",
                default=DEFAULT_FOLLOW_UP_DELAY_SECONDS,
                minimum=0,
            ),
            synthesis_model=str(body.get("synthesis_model") or "") or None,
            synthesis_effort=str(body.get("synthesis_effort") or "") or None,
            synthesis_fast=read_fast(body, "synthesis_"),
            subagents=self._boolean(body, "subagents", default=False),
            subagents_limit=self._integer(
                body,
                "subagents_limit",
                default=DEFAULT_SUBAGENTS_LIMIT,
                minimum=1,
            ),
            agent_specs=body.get("agent_specs"),
        )
        run_id = str(result.get("run_id") or "")
        if run_id:
            context_revision = self.registry.update_context(
                workspace_id,
                run_id=run_id,
                resume_session_id=str(body.get("resume_session_id") or ""),
            )
            if context_revision is not None:
                revision = context_revision
        return {
            **result,
            "workspace_id": workspace_id,
            "workspace_revision": revision,
        }

    def _runs_list(self, request: RemoteRequest) -> dict[str, Any]:
        options: dict[str, Any] = {
            "limit": self._integer(request.body, "limit", default=20, minimum=1),
            "cursor": self._text(request.body, "cursor", required=False),
            "max_bytes": self._integer(
                request.body,
                "max_bytes",
                default=DEFAULT_RUN_LIST_PAGE_BYTES,
                minimum=4 * 1024,
            ),
        }
        workspace = str(request.body.get("workspace") or "").strip()
        if workspace:
            options["workspace"] = workspace
        return self.manager.list_runs(**options)

    def _runs_events(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        raw_agent = body.get("agent")
        run_id = self._text(body, "run_id")
        conversation_only = self._boolean(body, "conversation_items_only", default=False)
        page = self.manager.get_events(
            run_id,
            cursor=self._integer(body, "cursor", default=0, minimum=0),
            limit=self._integer(body, "limit", default=100, minimum=1),
            max_bytes=self._integer(
                body,
                "max_bytes",
                default=DEFAULT_EVENT_PAGE_BYTES,
                minimum=4 * 1024,
            ),
            agent=(
                self._integer(body, "agent", minimum=1)
                if raw_agent is not None
                else None
            ),
            **({"transcript_kinds": {"output", "warning", "error"}} if conversation_only else {}),
        )
        if not self._boolean(body, "transcript_items_only", default=False):
            return page
        # One run cursor serves every Agent. Background readers must not scan
        # the same interleaved log once per Agent and once per presentation mode.
        branches: dict[int, list[dict[str, Any]]] = {}
        for event in page.get("events", []):
            agent = event.get("idx")
            if type(agent) is int and agent > 0:
                branches.setdefault(agent, []).append(event)
        agents = []
        for agent, events in branches.items():
            projected = transcript_page({**page, "events": events})
            outputs = [item for item in projected["items"] if item.get("kind") == "output"]
            if outputs:
                texts = self.manager.rewrite_agent_visible_texts(
                    run_id, agent, [str(item.get("text") or "") for item in outputs])
                for item, text in zip(outputs, texts, strict=True):
                    item["text"] = text
            if projected["items"]:
                agents.append({"agent": agent, "items": projected["items"]})
        return {**{key: value for key, value in page.items() if key != "events"},
                "schema_version": TRANSCRIPT_SCHEMA_VERSION, "agents": agents}

    def _runs_history(self, request: RemoteRequest) -> dict[str, Any]:
        return self.manager.run_history(
            self._text(request.body, "run_id"),
            cursor=self._integer(request.body, "cursor", default=0, minimum=0),
            limit=self._integer(request.body, "limit", default=50, minimum=1),
            max_bytes=self._integer(
                request.body,
                "max_bytes",
                default=DEFAULT_HISTORY_PAGE_BYTES,
                minimum=4 * 1024,
            ),
            conversation_items_only=self._boolean(
                request.body,
                "conversation_items_only",
                default=False,
            ),
        )

    def _runs_agent(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        run_id = self._text(body, "run_id")
        agent = self._integer(body, "agent", minimum=1)
        transcript_items_only = self._boolean(
            body,
            "transcript_items_only",
            default=False,
        )
        conversation_items_only = self._boolean(
            body,
            "conversation_items_only",
            default=False,
        )
        result = self.manager.get_agent(
            run_id,
            agent,
            include_diff=self._boolean(body, "include_diff", default=False),
            include_events=self._boolean(body, "include_events", default=True),
            include_final_message=not transcript_items_only,
            include_final_message_page=transcript_items_only,
            cursor=self._integer(body, "cursor", default=0, minimum=0),
            event_limit=self._integer(body, "event_limit", default=100, minimum=1),
            event_max_bytes=self._integer(
                body,
                "event_max_bytes",
                default=DEFAULT_EVENT_PAGE_BYTES,
                minimum=4 * 1024,
            ),
            final_message_cursor=self._integer(
                body,
                "final_message_cursor",
                default=0,
                minimum=0,
            ),
            final_message_max_bytes=self._integer(
                body,
                "final_message_max_bytes",
                default=DEFAULT_FINAL_MESSAGE_PAGE_BYTES,
                minimum=4 * 1024,
            ),
            transcript_kinds=(
                {"output", "warning", "error"}
                if conversation_items_only
                else None
            ),
        )
        page = transcript_page(result.get("event_page"))
        if page is not None:
            outputs = [item for item in page.get("items", [])
                       if isinstance(item, dict) and item.get("kind") == "output"]
            if outputs:
                # Resolve the accepted workspace once per page, not once per
                # streamed fragment under the manager's global state lock.
                texts = self.manager.rewrite_agent_visible_texts(
                    run_id, agent, [str(item.get("text") or "") for item in outputs])
                for item, text in zip(outputs, texts, strict=True):
                    item["text"] = text
            result["transcript_page"] = page
            if transcript_items_only:
                result.pop("event_page", None)
        return result

    def _runs_operation(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.manager.get_operation_details(
            self._text(body, "run_id"),
            self._integer(body, "agent", minimum=1),
            self._integer(body, "event_id", minimum=0),
            cursor=self._integer(body, "cursor", default=0, minimum=0),
            max_bytes=self._integer(body, "max_bytes", default=32 * 1024, minimum=4096),
        )

    def _runs_diff(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.manager.get_diff(
            self._text(body, "run_id"),
            self._integer(body, "agent", minimum=1),
            cursor=self._integer(body, "cursor", default=0, minimum=0),
            limit=self._integer(body, "limit", default=20_000, minimum=1),
            full_context=self._boolean(body, "full_context", default=False),
            snapshot_id=str(body.get("snapshot_id") or ""),
        )

    def _runs_file_preview(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.manager.get_file_preview(
            self._text(body, "run_id"), self._integer(body, "agent", minimum=1),
            self._text(body, "path"), side=self._text(body, "side", required=False),
            file_id=self._text(body, "file_id", required=False),
            offset=self._integer(body, "offset", default=0, minimum=0),
            max_bytes=self._integer(body, "max_bytes", default=MAX_WORKSPACE_FILE_CHUNK_BYTES,
                                    minimum=1, maximum=MAX_WORKSPACE_FILE_CHUNK_BYTES),
        )

    def _storage_summary(self, request: RemoteRequest) -> dict[str, Any]:
        return self.manager.storage_summary(
            limit=self._integer(request.body, "limit", default=50, minimum=1)
        )

    def _runs_stop(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        run_id = self._text(body, "run_id")
        self.manager.get_run(run_id, include_events=False)
        self.follow_up_queues.pause_for_run(run_id)
        return self.manager.stop_run(
            run_id,
            wait_seconds=float(body.get("wait_seconds", 30.0)),
        )

    def _runs_question(self, request: RemoteRequest) -> dict[str, Any]:
        from ...agent_questions import QuestionError

        body = request.body
        try:
            return self.manager.get_question(self._text(body, "run_id"),
                self._integer(body, "agent", minimum=1), self._text(body, "request_id"))
        except QuestionError as exc:
            raise RemoteControllerError("question_conflict", str(exc)) from exc

    def _runs_answer_question(self, request: RemoteRequest) -> dict[str, Any]:
        from ...agent_questions import QuestionError

        body = request.body
        try:
            return self.manager.answer_question(
                self._text(body, "run_id"), self._integer(body, "agent", minimum=1),
                self._text(body, "request_id"), self._text(body, "connection_id"),
                self._text(body, "answer_id"), body.get("answers"),
            )
        except QuestionError as exc:
            raise RemoteControllerError("question_conflict", str(exc)) from exc

    def _runs_kill_agent(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.manager.kill_agent(
            self._text(body, "run_id"),
            self._integer(body, "agent", minimum=1),
        )

    def _runs_retry_agent(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        options = {}
        if "refresh_startup_runtime" in body:
            options["refresh_startup_runtime"] = self._boolean(body, "refresh_startup_runtime", default=False)
        return self.manager.retry_agent(
            self._text(body, "run_id"),
            self._integer(body, "agent", minimum=1),
            **options,
        )

    def _runs_resume_external_shutdown(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        raw_agents = body.get("agents")
        if not isinstance(raw_agents, list) or not raw_agents:
            raise RemoteControllerError("invalid_argument", "agents must be a non-empty list")
        agents = [self._integer({"agent": value}, "agent", minimum=1) for value in raw_agents]
        return self.manager.resume_external_shutdown_agents(
            self._text(body, "run_id"), agents,
        )

    def _runs_recover_configuration_failures(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        raw_agents = body.get("agents")
        if not isinstance(raw_agents, list) or not raw_agents:
            raise RemoteControllerError("invalid_argument", "agents must be a non-empty list")
        agents = [self._integer({"agent": value}, "agent", minimum=1) for value in raw_agents]
        return self.manager.recover_configuration_failures(self._text(body, "run_id"), agents)

    def _runs_reject_agent(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.manager.reject_agent(
            self._text(body, "run_id"),
            self._integer(body, "agent", minimum=1),
            rejected=self._boolean(body, "rejected", default=True),
        )

    def _runs_add_agents(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.manager.add_agents(
            self._text(body, "run_id"),
            self._integer(
                body,
                "count",
                minimum=1,
                maximum=MAX_AGENT_COUNT,
            ),
            confirm_large_run=self._boolean(
                body, "confirm_large_run", default=False
            ),
        )

    def _runs_update_synthesis(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.manager.update_synthesis_settings(
            self._text(body, "run_id"),
            self._integer(
                body,
                "synthesis_agents",
                minimum=0,
                maximum=MAX_AGENT_COUNT,
            ),
            model=str(body.get("synthesis_model") or "") or None,
            effort=str(body.get("synthesis_effort") or "") or None,
            fast=read_fast(body, "synthesis_"),
        )

    def _runs_accept_agent(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        candidate = str(body.get("candidate_id") or "").strip()
        run_id_value = self._text(body, "run_id", required=not candidate)
        agent_value = (
            self._integer(body, "agent", minimum=1)
            if "agent" in body
            else None
        )
        if not candidate and agent_value is None:
            raise RemoteControllerError(
                "invalid_argument",
                "agent is required when candidate_id is not provided",
            )
        result = self.conversations.finalize_candidate(
            run_id=run_id_value,
            agent=agent_value,
            candidate_id=candidate,
            **self._conversation_context(
                str(body.get("workspace_id") or "").strip()
            ),
            wait_seconds=float(body.get("wait_seconds", 45.0)),
            keep_workspaces=(
                self._boolean(body, "keep_workspaces")
                if "keep_workspaces" in body
                else None
            ),
            sync_back=(
                self._boolean(body, "sync_back")
                if "sync_back" in body
                else None
            ),
        )
        workspace = str(result.get("workspace") or "").strip()
        run_id = str(result.get("run_id") or "").strip()
        promotion = result.get("session_promotion")
        session_id = (
            str(promotion.get("session_id") or "").strip() or None
            if isinstance(promotion, dict)
            else None
        )
        if workspace and run_id:
            # Finalization can finish after a continuation has already started.
            # Complete the old result without moving the workspace back to it.
            workspace_id, revision = self._update_workspace_run_context(
                workspace,
                run_id=run_id,
                resume_session_id=session_id,
                only_if_current_run=True,
                initialize_if_unbound=True,
            )
            if workspace_id:
                result["workspace_id"] = workspace_id
                result["workspace_revision"] = revision
        if session_id and workspace:
            prompt = str(result.get("prompt") or "").strip()
            if prompt:
                self.prompt_history.append(
                    workspace,
                    session_id,
                    prompt,
                    deduplicate_last=True,
                )
        return result

    def _runs_discard(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.manager.discard_run(
            self._text(body, "run_id"),
            keep_workspaces=self._boolean(
                body, "keep_workspaces", default=False
            ),
            wait_seconds=float(body.get("wait_seconds", 30.0)),
        )

    def _storage_cleanup(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        run_id = self._text(body, "run_id")
        run = self.manager.get_run(run_id)
        finalized = run.get("finalized_agent") is not None or str(
            run.get("status") or ""
        ) in {"finalized", "discarded", "expired"}
        if finalized:
            return self.manager.cleanup_run_storage(run_id)
        if not self._boolean(body, "discard_unselected", default=False):
            raise RemoteControllerError(
                "confirmation_required",
                "Cleaning this run will discard every unselected Agent result",
            )
        return self.manager.discard_run(
            run_id,
            keep_workspaces=False,
            wait_seconds=float(body.get("wait_seconds", 30.0)),
        )

    def _runs_recover_finalization(
        self,
        request: RemoteRequest,
    ) -> dict[str, Any]:
        body = request.body
        if request.action == "runs.verify_finalization":
            return self.manager.recover_finalization(self._text(body, "run_id"), None)
        if "sync_was_applied" not in body:
            raise RemoteControllerError(
                "invalid_argument",
                "sync_was_applied is required when recovering finalization",
            )
        return self.manager.recover_finalization(
            self._text(body, "run_id"),
            self._boolean(body, "sync_was_applied", default=False),
        )

    def _runs_continue(self, request: RemoteRequest, *, require_unstarted_continuation: bool = False) -> dict[str, Any]:
        body = request.body
        run_id = self._text(body, "run_id")
        self._ensure_continuation_context(run_id)
        raw_agents = body.get("num_agents")
        raw_parallel = body.get("max_parallel")
        overrides: dict[str, Any] = {}
        if request.client_id != "pcrd-follow-up":
            overrides["supports_agent_questions"] = "agent_questions" in request.client_capabilities
        if "automatic_max_parallel" in body and self._boolean(
            body,
            "automatic_max_parallel",
            default=False,
        ):
            overrides["max_parallel"] = None
        elif raw_parallel is not None:
            overrides["max_parallel"] = self._integer(
                body,
                "max_parallel",
                minimum=1,
            )
        if "serial" in body:
            overrides["serial"] = self._boolean(body, "serial", default=False)
        if "recommend_by" in body:
            overrides["recommend_by"] = str(
                body.get("recommend_by") or DEFAULT_RECOMMEND_BY
            )
        for key in (
            "model",
            "effort",
            "synthesis_model",
            "synthesis_effort",
            "runs_dir",
        ):
            if key in body:
                overrides[key] = str(body.get(key) or "").strip() or None
        if "agent_specs" in body:
            overrides["agent_specs"] = body["agent_specs"]
        if "codex_bin" in body:
            overrides["codex_bin"] = str(body.get("codex_bin") or "codex").strip()
        for request_key, config_key in (
            ("fast_mode", "fast"),
            ("synthesis_fast_mode", "synthesis_fast"),
        ):
            if request_key in body:
                try:
                    overrides[config_key] = normalize_fast(body[request_key])
                except ValueError as exc:
                    raise RemoteControllerError("invalid_argument", str(exc)) from exc
        if "synthesis_agents" in body:
            overrides["synthesis_agents"] = self._integer(
                body,
                "synthesis_agents",
                minimum=0,
                maximum=MAX_AGENT_COUNT,
            )
        if "follow_up_delay" in body:
            overrides["follow_up_delay"] = self._integer(
                body,
                "follow_up_delay",
                minimum=0,
            )
        if "sync_back" in body:
            overrides["sync_back"] = self._boolean(
                body,
                "sync_back",
                default=True,
            )
        if "keep_workspaces" in body:
            overrides["keep_workspaces"] = self._boolean(
                body,
                "keep_workspaces",
                default=False,
            )
        if "subagents" in body:
            overrides["subagents"] = self._boolean(
                body,
                "subagents",
                default=False,
            )
        if "subagents_limit" in body:
            overrides["subagents_limit"] = self._integer(
                body,
                "subagents_limit",
                minimum=1,
            )
        result = self.conversations.continue_turn(
            run_id=run_id,
            agent=self._integer(body, "agent", minimum=1),
            submission_command=CommandJournal.identity(request),
            prompt=self._text(body, "prompt"),
            **self._conversation_context(
                str(body.get("workspace_id") or "").strip()
            ),
            num_agents=(
                self._integer(
                    body,
                    "num_agents",
                    minimum=1,
                    maximum=MAX_AGENT_COUNT,
                )
                if raw_agents is not None
                else None
            ),
            max_parallel=(
                self._integer(body, "max_parallel", minimum=1)
                if raw_parallel is not None
                else None
            ),
            config_overrides=overrides,
            confirm_large_run=self._boolean(
                body, "confirm_large_run", default=False
            ),
            **({"require_unstarted_continuation": True} if require_unstarted_continuation else {}),
        )
        run_id = str(result.get("run_id") or "").strip()
        run = result.get("run")
        workspace = (
            str(run.get("workspace") or "").strip()
            if isinstance(run, dict)
            else ""
        )
        continued_from = result.get("continued_from")
        session_id = (
            str(continued_from.get("session_id") or "").strip() or None
            if isinstance(continued_from, dict)
            else None
        )
        if run_id and workspace:
            workspace_id, revision = self._update_workspace_run_context(
                workspace,
                run_id=run_id,
                resume_session_id=session_id,
            )
            result["workspace_id"] = workspace_id
            result["workspace_revision"] = revision
        if session_id and workspace and isinstance(continued_from, dict):
            source_prompt = str(continued_from.get("prompt") or "").strip()
            if source_prompt:
                self.prompt_history.append(
                    workspace,
                    session_id,
                    source_prompt,
                    deduplicate_last=True,
                )
        return result

    def _resume_sessions(self, request: RemoteRequest) -> dict[str, Any]:
        workspace, _workspace_id = self._workspace(request.body, history=True)
        return self.manager.resume_sessions(
            workspace,
            include_non_interactive=self._boolean(
                request.body,
                "include_non_interactive",
                default=False,
            ),
            limit=self._integer(request.body, "limit", default=20, minimum=1),
        )

    def _resume_history(self, request: RemoteRequest) -> dict[str, Any]:
        workspace, _workspace_id = self._workspace(request.body, history=True)
        return self.manager.resume_history(
            workspace,
            self._text(request.body, "session_id"),
            cursor=self._integer(request.body, "cursor", default=0, minimum=0),
            limit=self._integer(request.body, "limit", default=50, minimum=1),
            max_bytes=self._integer(
                request.body,
                "max_bytes",
                default=DEFAULT_HISTORY_PAGE_BYTES,
                minimum=4 * 1024,
            ),
            conversation_items_only=self._boolean(
                request.body,
                "conversation_items_only",
                default=False,
            ),
        )

    def _model_options(self, request: RemoteRequest) -> dict[str, Any]:
        return self.manager.model_options(
            model=str(request.body.get("model") or "") or None,
            effort=str(request.body.get("effort") or "") or None,
        )

    def _prompt_history_list(self, request: RemoteRequest) -> dict[str, Any]:
        workspace, _workspace_id = self._workspace(request.body, history=True)
        session_id = str(request.body.get("session_id") or "").strip() or None
        return {
            "workspace": workspace,
            "session_id": session_id,
            "entries": self.prompt_history.entries(workspace, session_id),
        }

    def _prompt_history_append(self, request: RemoteRequest) -> dict[str, Any]:
        workspace, _workspace_id = self._workspace(request.body)
        session_id = str(request.body.get("session_id") or "").strip() or None
        prompt = self._text(request.body, "prompt")
        if not self.prompt_history.append(workspace, session_id, prompt):
            raise RemoteControllerError(
                "history_error",
                "The prompt could not be added to history",
            )
        return {
            "workspace": workspace,
            "session_id": session_id,
            "entries": self.prompt_history.entries(workspace, session_id),
        }

