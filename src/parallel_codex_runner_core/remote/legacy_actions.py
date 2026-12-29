"""Deprecated remote action handlers kept for wire compatibility.

The legacy direct-pairing ``devices.*`` actions predate relay pairing, and the
local ``feedback.*`` actions predate the hosted feedback service. Both remain
fully supported for existing clients, but they live here so the core
``RemoteController`` command surface stays focused. Handlers receive the
controller explicitly and use only its public collaborators (``devices``,
``feedback``) plus its argument helpers (``_text``/``_integer``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Mapping

if TYPE_CHECKING:  # pragma: no cover - import only for type checkers
    from .controller import RemoteController
    from .protocol import RemoteRequest


LegacyHandler = Callable[["RemoteController", "RemoteRequest"], dict[str, Any]]

LEGACY_DEVICE_ACTIONS: frozenset[str] = frozenset(
    {
        "devices.list",
        "devices.pairing_create",
        "devices.pairing_complete",
        "devices.revoke",
    }
)
LEGACY_LOCAL_FEEDBACK_ACTIONS: frozenset[str] = frozenset(
    {
        "feedback.submit",
        "feedback.list",
        "feedback.get",
        "feedback.add_note",
        "feedback.add_attachment",
        "feedback.attachment",
        "feedback.remove_attachment",
        "feedback.withdraw",
        "feedback.admin_update",
    }
)
LEGACY_READ_ONLY_ACTIONS: frozenset[str] = frozenset(
    {"devices.list", "feedback.list", "feedback.get", "feedback.attachment"}
)
LEGACY_MUTATING_ACTIONS: frozenset[str] = (
    LEGACY_DEVICE_ACTIONS | LEGACY_LOCAL_FEEDBACK_ACTIONS
) - LEGACY_READ_ONLY_ACTIONS
LOCAL_CLIENT_IDS: frozenset[str] = frozenset({"local", "local-cli"})


def _controller_error(code: str, message: str) -> Exception:
    # Imported lazily: controller.py imports this module at load time.
    from .controller import RemoteControllerError

    return RemoteControllerError(code, message)


def feedback_client_scope(request: "RemoteRequest") -> str | None:
    """Local clients see every report; remote clients only their own."""

    return None if request.client_id in LOCAL_CLIENT_IDS else request.client_id


# -- devices.* ---------------------------------------------------------------


def devices_list(controller: "RemoteController", _request: "RemoteRequest") -> dict[str, Any]:
    return controller.devices.list()


def devices_pairing_create(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    return controller.devices.create_pairing(
        controller._integer(request.body, "ttl_seconds", default=300, minimum=30)
    )


def devices_pairing_complete(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    body = request.body
    return controller.devices.complete_pairing(
        controller._text(body, "pairing_id"),
        controller._text(body, "secret"),
        user_id=controller._text(body, "user_id"),
        device_name=controller._text(body, "device_name"),
        public_key=controller._text(body, "public_key"),
        kind=str(body.get("kind") or "android"),
    )


def devices_revoke(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    return controller.devices.revoke(controller._text(request.body, "device_id"))


# -- feedback.* (local store) ------------------------------------------------


def feedback_submit(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    diagnostics = request.body.get("diagnostics", {})
    if not isinstance(diagnostics, Mapping):
        raise _controller_error("invalid_argument", "diagnostics must be an object")
    return {
        "feedback": controller.feedback.submit(
            client_id=request.client_id,
            client_feedback_id=controller._text(request.body, "client_feedback_id"),
            kind=controller._text(request.body, "kind"),
            description=controller._text(request.body, "description"),
            diagnostics=diagnostics,
        )
    }


def feedback_list(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    body = request.body
    return controller.feedback.list(
        client_id=feedback_client_scope(request),
        cursor=controller._integer(body, "cursor", default=0, minimum=0),
        limit=controller._integer(body, "limit", default=20, minimum=1),
        status=str(body.get("status") or ""),
        app_version=str(body.get("app_version") or ""),
        device_id=str(body.get("device_id") or ""),
        workspace_id=str(body.get("workspace_id") or ""),
    )


def feedback_get(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    return {
        "feedback": controller.feedback.get(
            controller._text(request.body, "feedback_id"),
            client_id=feedback_client_scope(request),
        )
    }


def feedback_add_note(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    return {
        "feedback": controller.feedback.add_note(
            controller._text(request.body, "feedback_id"),
            controller._text(request.body, "text"),
            client_id=feedback_client_scope(request),
        )
    }


def feedback_add_attachment(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    return {
        "feedback": controller.feedback.add_attachment(
            controller._text(request.body, "feedback_id"),
            client_id=feedback_client_scope(request),
            content_type=controller._text(request.body, "content_type"),
            encoded=controller._text(request.body, "data"),
        )
    }


def feedback_attachment(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    return {
        "attachment": controller.feedback.attachment(
            controller._text(request.body, "feedback_id"),
            controller._text(request.body, "attachment_id"),
            client_id=feedback_client_scope(request),
        )
    }


def feedback_remove_attachment(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    return {
        "feedback": controller.feedback.remove_attachment(
            controller._text(request.body, "feedback_id"),
            controller._text(request.body, "attachment_id"),
            client_id=feedback_client_scope(request),
        )
    }


def feedback_withdraw(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    return {
        "feedback": controller.feedback.withdraw(
            controller._text(request.body, "feedback_id"),
            client_id=feedback_client_scope(request),
        )
    }


def feedback_admin_update(controller: "RemoteController", request: "RemoteRequest") -> dict[str, Any]:
    if request.client_id not in LOCAL_CLIENT_IDS:
        raise _controller_error(
            "not_allowed",
            "feedback administration is available only on this machine",
        )
    return {
        "feedback": controller.feedback.admin_update(
            controller._text(request.body, "feedback_id"),
            status=controller._text(request.body, "status"),
            developer_reply=controller._text(request.body, "developer_reply", required=False),
            fixed_version=controller._text(request.body, "fixed_version", required=False),
        )
    }


LEGACY_ACTION_HANDLERS: Mapping[str, LegacyHandler] = {
    "devices.list": devices_list,
    "devices.pairing_create": devices_pairing_create,
    "devices.pairing_complete": devices_pairing_complete,
    "devices.revoke": devices_revoke,
    "feedback.submit": feedback_submit,
    "feedback.list": feedback_list,
    "feedback.get": feedback_get,
    "feedback.add_note": feedback_add_note,
    "feedback.add_attachment": feedback_add_attachment,
    "feedback.attachment": feedback_attachment,
    "feedback.remove_attachment": feedback_remove_attachment,
    "feedback.withdraw": feedback_withdraw,
    "feedback.admin_update": feedback_admin_update,
}

if LEGACY_ACTION_HANDLERS.keys() != LEGACY_DEVICE_ACTIONS | LEGACY_LOCAL_FEEDBACK_ACTIONS:
    raise RuntimeError("Legacy remote action handlers are incomplete")


def register_legacy_action_handlers(
    controller: "RemoteController",
) -> dict[str, Callable[["RemoteRequest"], dict[str, Any]]]:
    """Return ``action -> handler(request)`` bound to ``controller``."""

    def bind(handler: LegacyHandler) -> Callable[["RemoteRequest"], dict[str, Any]]:
        def bound(request: "RemoteRequest") -> dict[str, Any]:
            return handler(controller, request)

        bound.__name__ = handler.__name__
        bound.__qualname__ = handler.__qualname__
        bound.__doc__ = handler.__doc__
        return bound

    return {action: bind(handler) for action, handler in LEGACY_ACTION_HANDLERS.items()}


__all__ = [
    "LEGACY_ACTION_HANDLERS",
    "LEGACY_DEVICE_ACTIONS",
    "LEGACY_LOCAL_FEEDBACK_ACTIONS",
    "LEGACY_MUTATING_ACTIONS",
    "LEGACY_READ_ONLY_ACTIONS",
    "LOCAL_CLIENT_IDS",
    "feedback_client_scope",
    "register_legacy_action_handlers",
]
