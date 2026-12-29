"""Follow-up queue management and reconciliation handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ...limits import MAX_AGENT_COUNT
from ..errors import RemoteControllerError
from ..follow_up_queue import FollowUpQueueCoordinator, canonical_follow_up_settings
from ..protocol import RemoteRequest


class FollowUpHandlersMixin:
    def _follow_up_context(
        self,
        body: Mapping[str, Any],
    ) -> tuple[str, str, str]:
        workspace_id = self._text(body, "workspace_id")
        run_id = self._text(body, "run_id")
        workspace = self.registry.require(workspace_id)
        run = self.manager.get_run(run_id, include_events=False)
        run_workspace = str(run.get("workspace") or "").strip()
        if not run_workspace:
            raise RemoteControllerError(
                "invalid_argument",
                "The queued message's run has no workspace.",
            )
        if Path(run_workspace).expanduser().resolve() != Path(
            workspace.path
        ).expanduser().resolve():
            raise RemoteControllerError(
                "invalid_argument",
                "The queued message does not belong to this workspace.",
            )
        conversation_id = str(run.get("conversation_id") or run_id).strip()
        if run.get("worker_active") or run.get("status") in {"preparing", "running", "stopping"}:
            self.follow_up_queues.reset_selection(workspace_id, run_id)
        return workspace_id, run_id, conversation_id

    def _followups_select_agent(self, request: RemoteRequest) -> dict[str, Any]:
        workspace_id, run_id, conversation_id = self._follow_up_context(request.body)
        run = self.manager.get_run(run_id, include_events=False)
        agent = self._integer(request.body, "agent", minimum=1, maximum=MAX_AGENT_COUNT)
        if self.registry.require(workspace_id).last_run_id != run_id:
            raise RemoteControllerError("follow_up_context_conflict", "Open the latest turn before choosing where the queue continues.")
        if (run.get("worker_active")
                or run.get("status") in {"preparing", "running", "stopping", "finalizing", "sync_ambiguous", "cleanup_failed"}
                or not FollowUpQueueCoordinator._all_agents_terminal(run)):
            raise RemoteControllerError("follow_up_not_ready", "Wait for all Agents to finish before choosing where the queue continues.")
        if run.get("finalized_agent") not in {None, agent}:
            raise RemoteControllerError("follow_up_already_finalized", "The queue continues from the result already adopted.")
        if not any(candidate.get("agent") == agent for candidate in FollowUpQueueCoordinator._eligible_agents(run)):
            raise RemoteControllerError("follow_up_agent_unavailable", "This Agent cannot continue the queued conversation.")
        return self.follow_up_queues.select_agent(
            workspace_id=workspace_id, run_id=run_id,
            conversation_id=conversation_id, agent=agent,
        )

    def _followups_get(self, request: RemoteRequest) -> dict[str, Any]:
        workspace_id = self._text(request.body, "workspace_id")
        self.registry.require(workspace_id)
        return self.follow_up_queues.get(workspace_id)

    def _followups_list(self, _request: RemoteRequest) -> dict[str, Any]:
        return self.follow_up_queues.list()

    def _followups_replace(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        workspace_id, run_id, conversation_id = self._follow_up_context(body)
        raw_items = body.get("items")
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, Mapping):
                    continue
                if not canonical_follow_up_settings(item.get("settings"))["sync_back"]:
                    raise RemoteControllerError(
                        "follow_up_requires_sync_back",
                        "Queued messages require workspace sync-back.",
                    )
        selected_agent = (
            self._integer(
                body,
                "selected_agent",
                minimum=1,
                maximum=MAX_AGENT_COUNT,
            )
            if body.get("selected_agent") is not None
            else None
        )
        return self.follow_up_queues.replace(
            workspace_id=workspace_id,
            run_id=run_id,
            conversation_id=conversation_id,
            items=raw_items,
            selected_agent=selected_agent,
            reset_countdown=self._boolean(
                body,
                "reset_countdown",
                default=False,
            ),
            expected_generation=(self._integer(body, "expected_generation", minimum=0)
                                 if body.get("expected_generation") is not None else None),
        )

    def _followups_enqueue(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        workspace_id, run_id, conversation_id = self._follow_up_context(body)
        raw_item = body.get("item")
        if not isinstance(raw_item, Mapping):
            raise RemoteControllerError(
                "invalid_argument", "item must be a queued message object"
            )
        if not canonical_follow_up_settings(raw_item.get("settings"))["sync_back"]:
            raise RemoteControllerError(
                "follow_up_requires_sync_back",
                "Queued messages require workspace sync-back.",
            )
        selected_agent = (
            self._integer(
                body,
                "selected_agent",
                minimum=1,
                maximum=MAX_AGENT_COUNT,
            )
            if body.get("selected_agent") is not None
            else None
        )
        return self.follow_up_queues.enqueue(
            workspace_id=workspace_id,
            run_id=run_id,
            conversation_id=conversation_id,
            item=raw_item,
            selected_agent=selected_agent,
            ancestor_run_ids=self._follow_up_ancestors(workspace_id, run_id, conversation_id),
        )

    def _follow_up_ancestors(
        self, workspace_id: str, run_id: str, conversation_id: str,
    ) -> frozenset[str]:
        queue = self.follow_up_queues.get_internal(workspace_id)
        anchor = str((queue or {}).get("run_id") or "")
        if not anchor or anchor == run_id or (queue or {}).get("conversation_id") != conversation_id:
            return frozenset()
        workspace = Path(self.registry.require(workspace_id).path).expanduser().resolve()
        ancestors: set[str] = set()
        seen: set[str] = set()
        current = run_id
        for _ in range(256):
            if current in seen:
                return frozenset()
            seen.add(current)
            try:
                run = self.manager.get_run(current, include_events=False)
            except Exception:
                break
            if (run.get("run_id") != current or run.get("conversation_id") != conversation_id
                    or not run.get("workspace")
                    or Path(str(run["workspace"])).expanduser().resolve() != workspace):
                break
            if current != run_id:
                ancestors.add(current)
            if current == anchor:
                return frozenset(ancestors)
            current = str(run.get("continued_from_run_id") or "").strip()
            if not current:
                break
        return frozenset()

    def _followups_reconcile_enqueue(self, request: RemoteRequest) -> dict[str, Any]:
        enqueue = request.body.get("enqueue")
        if not isinstance(enqueue, Mapping):
            raise RemoteControllerError("invalid_argument", "enqueue must contain the original enqueue parameters")
        original = RemoteRequest(
            action="followups.enqueue", client_id=request.client_id,
            command_id=self._text(request.body, "enqueue_command_id"), body=dict(enqueue),
        )
        if self.command_receipt_reader is None:
            raise RemoteControllerError("follow_up_receipt_unavailable", "The original enqueue receipt is unavailable")
        receipt = self.command_receipt_reader(original)
        if receipt.get("status") != "completed" or not isinstance(receipt.get("result"), Mapping):
            # Receipt expiry/deletion is not permission to enqueue this item again.
            raise RemoteControllerError("follow_up_receipt_unavailable", "The original enqueue receipt is unavailable")
        return self.reconcile_follow_up_enqueue(original, receipt["result"])

    def reconcile_follow_up_enqueue(
        self, request: RemoteRequest, receipt: Mapping[str, Any],
    ) -> dict[str, Any]:
        # Called only after the journal authenticates a completed command replay
        # against its original fingerprint. No new submission is executed here.
        workspace_id = str(request.body.get("workspace_id") or "")
        original = receipt.get("queue")
        if not isinstance(original, Mapping) or not request.body.get("run_id"):
            return self.follow_up_queues.get(workspace_id)
        workspace_id, run_id, conversation_id = self._follow_up_context(request.body)
        if self.registry.require(workspace_id).last_run_id != run_id:
            return self.follow_up_queues.get(workspace_id)
        return self.follow_up_queues.reconcile_enqueue(
            workspace_id=workspace_id, run_id=run_id, conversation_id=conversation_id,
            item=request.body.get("item"), original_queue=original,
            ancestor_run_ids=self._follow_up_ancestors(workspace_id, run_id, conversation_id),
        )

    def _followups_clear(self, request: RemoteRequest) -> dict[str, Any]:
        run_id = self._text(request.body, "run_id", required=False)
        if run_id:
            workspace_id, run_id, conversation_id = self._follow_up_context(
                request.body
            )
        else:
            workspace_id = self._text(request.body, "workspace_id")
            self.registry.require(workspace_id)
            conversation_id = ""
        return self.follow_up_queues.clear(
            workspace_id,
            run_id=run_id,
            conversation_id=conversation_id,
        )

