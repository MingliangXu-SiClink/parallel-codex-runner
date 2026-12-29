"""Filesystem, workspace registry, workspace file, and settings handlers."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Mapping

from ...codex_models import fast_mode_name, normalize_fast
from ...continuation_source import DEFAULT_RECOMMEND_BY, RECOMMENDATION_MODES
from ...limits import MAX_AGENT_COUNT
from ...models import (
    DEFAULT_FOLLOW_UP_DELAY_SECONDS,
    DEFAULT_NUM_AGENTS,
    DEFAULT_SUBAGENTS_LIMIT,
    DEFAULT_SYNTHESIS_AGENTS,
)
from ...workspace_config import WorkspaceSettings
from ..errors import RemoteControllerError
from ..protocol import RemoteRequest
from ..workspace_files import (
    MAX_WORKSPACE_FILE_CHUNK_BYTES,
    WorkspaceFileContext,
    is_source_workspace_reference,
    read_workspace_file,
    resolve_workspace_item,
)


class WorkspaceHandlersMixin:
    def _workspace(self, body: Mapping[str, Any], *, history: bool = False) -> tuple[str, str | None]:
        workspace_id = str(body.get("workspace_id") or "").strip()
        if workspace_id:
            record = self.registry.require(workspace_id)
            if history and not Path(record.path).exists():
                return record.path, workspace_id
            return str(self.browser.resolve_directory(record.path)), workspace_id
        raw_path = self._text(body, "workspace")
        return str(self.browser.resolve_directory(raw_path)), None

    def _filesystem_roots(self, _request: RemoteRequest) -> dict[str, Any]:
        return self.browser.roots()

    def _filesystem_list(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        return self.browser.list_directory(
            str(body.get("path") or ""),
            cursor=self._integer(body, "cursor", default=0, minimum=0),
            limit=self._integer(body, "limit", default=100, minimum=1),
            include_hidden=self._boolean(body, "include_hidden", default=False),
            directories_only=self._boolean(
                body, "directories_only", default=False
            ),
            sort=str(body.get("sort") or "name"),
        )

    def _filesystem_inspect(self, request: RemoteRequest) -> dict[str, Any]:
        return self.browser.inspect(self._text(request.body, "path"))

    def _filesystem_mkdir(self, request: RemoteRequest) -> dict[str, Any]:
        return self.browser.create_directory(
            self._text(request.body, "parent"),
            self._text(request.body, "name"),
        )

    def _workspaces_list(self, _request: RemoteRequest) -> dict[str, Any]:
        return self._workspace_registry_payload()

    def _workspace_file_context(self, request: RemoteRequest, *, literal_paths: bool) -> WorkspaceFileContext:
        body = request.body
        workspace_id = self._text(body, "workspace_id")
        record = self.registry.require(workspace_id)
        workspace = self.browser.resolve_directory(record.path)
        run_id = self._text(body, "run_id", required=False)
        raw_agent = body.get("agent")
        agent = (
            self._integer(body, "agent", minimum=1)
            if raw_agent is not None
            else None
        )
        if bool(run_id) != (agent is not None):
            raise RemoteControllerError(
                "invalid_argument",
                "run_id and agent must be provided together",
            )

        if literal_paths and is_source_workspace_reference(workspace, self._text(body, "reference")):
            return WorkspaceFileContext(workspace_root=workspace, literal_paths=True)

        candidate: Path | None = None
        expected_candidate: Path | None = None
        candidate_synced = False
        if run_id and agent is not None:
            run = self.manager.get_run(run_id, include_events=False)
            run_workspace = Path(str(run.get("workspace") or "")).expanduser()
            try:
                if run_workspace.resolve(strict=True) != workspace:
                    raise RemoteControllerError(
                        "workspace_mismatch",
                        "This run does not belong to the selected workspace",
                    )
            except OSError as exc:
                raise RemoteControllerError(
                    "workspace_mismatch",
                    "This run's workspace is no longer available",
                ) from exc

            detail = self.manager.get_agent(
                run_id,
                agent,
                include_diff=False,
                include_events=False,
            )
            candidate_value = str(detail.get("workspace_dir") or "").strip()
            if candidate_value:
                candidate = Path(candidate_value).expanduser()
            run_root = str(run.get("run_root") or "").strip()
            if (run.get("config") or {}).get("workspace_mode") == "source":
                expected_candidate = workspace
            elif run_root:
                expected_candidate = (
                    Path(run_root).expanduser()
                    / "workspaces"
                    / f"agent_{agent:03d}"
                )
            candidate_synced = (
                run.get("finalized_agent") == agent
                and bool(run.get("synced_back"))
            )

            if candidate is None:
                candidate = expected_candidate

        return WorkspaceFileContext(
            workspace_root=workspace,
            candidate_root=candidate,
            expected_candidate_root=expected_candidate,
            candidate_synced_to_workspace=candidate_synced,
            literal_paths=literal_paths,
        )

    def _workspace_item_resolve(self, request: RemoteRequest) -> dict[str, Any]:
        return resolve_workspace_item(
            self._workspace_file_context(request, literal_paths=True),
            self._text(request.body, "reference"),
            offset=self._integer(request.body, "offset", default=0, minimum=0),
        )

    def _workspace_file_read(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        result = read_workspace_file(
            self._workspace_file_context(request, literal_paths=self._boolean(body, "literal_paths", default=False)),
            self._text(body, "reference"),
            offset=self._integer(body, "offset", default=0, minimum=0),
            max_bytes=self._integer(
                body,
                "max_bytes",
                default=MAX_WORKSPACE_FILE_CHUNK_BYTES,
                minimum=1,
                maximum=MAX_WORKSPACE_FILE_CHUNK_BYTES,
            ),
            expected_file_id=self._text(
                body,
                "expected_file_id",
                required=False,
            ),
        )
        return {
            **result,
            "workspace_id": self._text(body, "workspace_id"),
            "run_id": self._text(body, "run_id", required=False),
            "agent": body.get("agent"),
        }

    def _workspaces_add(self, request: RemoteRequest) -> dict[str, Any]:
        result = self.registry.register(
            self._text(request.body, "path"),
            name=str(request.body.get("name") or ""),
            select=self._boolean(request.body, "select", default=True),
            expected_revision=request.expected_revision,
        )
        workspace = result.get("workspace")
        if isinstance(workspace, dict):
            settings = self.workspace_config.initialize_from_defaults(
                str(workspace.get("path") or "")
            )
            workspace["settings"] = self._workspace_settings_payload(settings)
        return result

    def _workspaces_select(self, request: RemoteRequest) -> dict[str, Any]:
        workspace_id = self._text(request.body, "workspace_id")
        return self.registry.select(
            workspace_id,
            expected_revision=request.expected_revision,
        )

    def _workspaces_remove(self, request: RemoteRequest) -> dict[str, Any]:
        workspace_id = self._text(request.body, "workspace_id")
        self._ensure_workspace_context_can_change(workspace_id)
        return self.registry.remove(
            workspace_id,
            expected_revision=request.expected_revision,
        )

    def _workspace_registry_payload(self) -> dict[str, Any]:
        started = time.monotonic()
        payload = self.registry.list()
        registry_finished = time.monotonic()
        records = payload.get("workspaces")
        if not isinstance(records, list):
            return payload
        run_ids = {
            str(record.get("last_run_id") or "").strip()
            for record in records
            if isinstance(record, dict)
            and str(record.get("last_run_id") or "").strip()
        }
        run_summaries: dict[str, dict[str, Any]] = {}
        if run_ids:
            listed = self.manager.get_run_overviews(sorted(run_ids))
            for value in listed.get("runs", []):
                if not isinstance(value, dict):
                    continue
                run_id = str(value.get("run_id") or "").strip()
                if run_id in run_ids:
                    run_summaries[run_id] = value
        runs_finished = time.monotonic()
        paths = tuple(
            str(record.get("path") or "")
            for record in records
            if isinstance(record, dict) and record.get("path")
        )
        settings_by_path = self.workspace_config.load_many(paths)
        settings_finished = time.monotonic()
        enriched: list[dict[str, Any]] = []
        for raw_record in records:
            if not isinstance(raw_record, dict):
                continue
            record = dict(raw_record)
            workspace_path = str(record.get("path") or "")
            run_id = str(record.get("last_run_id") or "").strip()
            run = run_summaries.get(run_id)
            if run_id and run is None:
                # An expired execution is not a resumable current Turn. Keep
                # the durable session and the registry's original lineage,
                # but never advertise a dangling execution to either client.
                record["last_run_id"] = ""
            if run is not None:
                record.update(
                    {
                        "run_status": str(run.get("status") or ""),
                        "run_worker_active": bool(run.get("worker_active")),
                        "run_agents_total": int(run.get("agents_total") or 0),
                        "run_agents_finished": int(run.get("agents_finished") or 0),
                        "run_agents_failed": int(run.get("agents_failed") or 0),
                    }
                )
            record["settings"] = self._workspace_settings_payload(
                settings_by_path.get(
                    self.workspace_config.context_key(workspace_path)
                )
            )
            enriched.append(record)
        finished = time.monotonic()
        if finished - started >= 1:
            logging.getLogger(__name__).warning(
                "Slow workspace read: registry=%.3fs runs=%.3fs settings=%.3fs projection=%.3fs",
                registry_finished - started, runs_finished - registry_finished,
                settings_finished - runs_finished, finished - settings_finished,
            )
        return {**payload, "workspaces": enriched}

    @staticmethod
    def _workspace_settings_payload(
        settings: WorkspaceSettings | None,
    ) -> dict[str, Any]:
        configured = settings is not None
        settings = settings or WorkspaceSettings()
        agents = settings.agents or DEFAULT_NUM_AGENTS
        max_parallel = settings.max_parallel
        return {
            "configured": configured,
            "agents": agents,
            "synthesis_agents": (
                settings.synthesis_agents
                if settings.synthesis_agents is not None
                else DEFAULT_SYNTHESIS_AGENTS
            ),
            "follow_up_delay": (
                settings.follow_up_delay
                if settings.follow_up_delay is not None
                else DEFAULT_FOLLOW_UP_DELAY_SECONDS
            ),
            "execution": settings.execution or "parallel",
            "automatic_max_parallel": max_parallel is None,
            "max_parallel": max_parallel or agents,
            "subagents": settings.subagents is True,
            "subagents_limit": settings.subagents_limit or DEFAULT_SUBAGENTS_LIMIT,
            "recommend_by": settings.recommend_by or DEFAULT_RECOMMEND_BY,
            "model": settings.model or "",
            "effort": settings.effort or "",
            "fast_mode": fast_mode_name(settings.fast),
            "synthesis_model": settings.synthesis_model or "",
            "synthesis_effort": settings.synthesis_effort or "",
            "synthesis_fast_mode": fast_mode_name(
                settings.synthesis_fast
            ),
            "sync_back": settings.sync_back is not False,
            "keep_workspaces": settings.keep_workspaces is True,
            "resume_session_id": (
                "NO"
                if "resume_session_id" in settings.present_fields
                and settings.resume_session_id is None
                else settings.resume_session_id or ""
            ),
            "resume_include_non_interactive": (
                settings.resume_include_non_interactive is True
            ),
            "runs_dir": settings.runs_dir or "",
            "codex_bin": settings.codex_bin or "codex",
        }

    def _workspaces_settings_get(self, request: RemoteRequest) -> dict[str, Any]:
        workspace, workspace_id = self._workspace(request.body)
        return {
            "workspace_id": workspace_id,
            "settings": self._workspace_settings_payload(
                self.workspace_config.load(workspace)
            ),
        }

    def _workspaces_settings_update(
        self,
        request: RemoteRequest,
    ) -> dict[str, Any]:
        workspace, workspace_id = self._workspace(request.body)
        updates = self._workspace_settings_updates(request.body)
        if not updates:
            raise RemoteControllerError(
                "invalid_argument", "At least one workspace setting is required"
            )
        settings = self.workspace_config.update(workspace, updates)
        if settings is None:
            raise RemoteControllerError(
                "workspace_error", "Could not save workspace settings"
            )
        if "FOLLOW_UP_DELAY" in updates:
            self.follow_up_queues.update_delay(workspace_id, settings.follow_up_delay)
        return {
            "workspace_id": workspace_id,
            "settings": self._workspace_settings_payload(settings),
        }

    def _default_settings_get(self, _request: RemoteRequest) -> dict[str, Any]:
        return {
            "settings": self._workspace_settings_payload(
                self.workspace_config.load_defaults()
            )
        }

    def _default_settings_update(
        self,
        request: RemoteRequest,
    ) -> dict[str, Any]:
        updates = self._workspace_settings_updates(request.body)
        allowed = {
            "AGENTS",
            "SYNTHESIS_AGENTS",
            "FOLLOW_UP_DELAY",
            "EXECUTION",
            "MAX_PARALLEL",
            "SUBAGENTS",
            "SUBAGENTS_LIMIT",
            "RECOMMEND_BY",
            "MODEL",
            "EFFORT",
            "FAST",
            "SYNTHESIS_MODEL",
            "SYNTHESIS_EFFORT",
            "SYNTHESIS_FAST",
            "SYNC_BACK",
            "KEEP_WORKSPACES",
        }
        updates = {key: value for key, value in updates.items() if key in allowed}
        if not updates:
            raise RemoteControllerError(
                "invalid_argument", "At least one default conversation setting is required"
            )
        settings = self.workspace_config.update_defaults(updates)
        if settings is None:
            raise RemoteControllerError(
                "workspace_error", "Could not save default conversation settings"
            )
        return {"settings": self._workspace_settings_payload(settings)}

    def _workspace_settings_updates(
        self,
        body: Mapping[str, Any],
    ) -> dict[str, object]:
        updates: dict[str, object] = {}
        integer_fields = {
            "agents": ("AGENTS", 1, MAX_AGENT_COUNT),
            "synthesis_agents": ("SYNTHESIS_AGENTS", 0, MAX_AGENT_COUNT),
            "follow_up_delay": ("FOLLOW_UP_DELAY", 0, None),
            "subagents_limit": ("SUBAGENTS_LIMIT", 1, None),
        }
        for request_name, (stored_name, minimum, maximum) in integer_fields.items():
            if request_name in body:
                updates[stored_name] = self._integer(
                    body,
                    request_name,
                    minimum=minimum,
                    maximum=maximum,
                )

        if "execution" in body:
            execution = str(body.get("execution") or "").strip().lower()
            if execution not in {"parallel", "serial"}:
                raise RemoteControllerError(
                    "invalid_argument", "execution must be parallel or serial"
                )
            updates["EXECUTION"] = execution

        if self._boolean(body, "automatic_max_parallel", default=False):
            updates["MAX_PARALLEL"] = "auto"
        elif "max_parallel" in body:
            updates["MAX_PARALLEL"] = self._integer(
                body,
                "max_parallel",
                minimum=1,
            )

        for request_name, stored_name in {
            "subagents": "SUBAGENTS",
            "sync_back": "SYNC_BACK",
            "keep_workspaces": "KEEP_WORKSPACES",
            "resume_include_non_interactive": "RESUME_INCLUDE_NON_INTERACTIVE",
        }.items():
            if request_name in body:
                updates[stored_name] = self._boolean(body, request_name)

        if "recommend_by" in body:
            recommend_by = str(body.get("recommend_by") or "").strip().lower()
            if recommend_by not in RECOMMENDATION_MODES:
                raise RemoteControllerError(
                    "invalid_argument",
                    "recommend_by must be model, duration or reasoning_tokens",
                )
            updates["RECOMMEND_BY"] = recommend_by

        for request_name, stored_name, default_value in (
            ("model", "MODEL", "default"),
            ("effort", "EFFORT", "auto"),
            ("synthesis_model", "SYNTHESIS_MODEL", "default"),
            ("synthesis_effort", "SYNTHESIS_EFFORT", "auto"),
            ("resume_session_id", "RESUME", "NO"),
            ("runs_dir", "RUNS_DIR", ""),
            ("codex_bin", "CODEX_BIN", "codex"),
        ):
            if request_name in body:
                updates[stored_name] = (
                    str(body.get(request_name) or "").strip() or default_value
                )

        for request_name, stored_name in (
            ("fast_mode", "FAST"),
            ("synthesis_fast_mode", "SYNTHESIS_FAST"),
        ):
            if request_name not in body:
                continue
            try:
                updates[stored_name] = normalize_fast(body[request_name])
            except ValueError as exc:
                raise RemoteControllerError("invalid_argument", str(exc)) from exc
        return updates

