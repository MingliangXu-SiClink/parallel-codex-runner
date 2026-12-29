"""Relay pairing, remote controller proxy, Codex account, and feedback-scope handlers."""

from __future__ import annotations

from typing import Any, Mapping

from ..errors import RemoteControllerError
from ..legacy_actions import feedback_client_scope
from ..protocol import RemoteRequest
from ..relay_bridge import RelayBridge


class ConnectionHandlersMixin:
    def _relay_status(self, _request: RemoteRequest) -> dict[str, Any]:
        status = dict(self.relay.status())
        status["link"] = self.relay_link_status.load()
        return status

    def _relay_enroll(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        base_url = self._text(body, "base_url")
        enrollment_token = self._text(body, "enrollment_token")
        device_name = str(body.get("device_name") or "")
        result = self.relay.enroll(
            base_url=base_url,
            enrollment_token=enrollment_token,
            device_name=device_name,
        )
        self.relay_configuration.configure(
            base_url=base_url,
            enrollment_token=enrollment_token,
            device_name=device_name,
        )
        return result

    def _relay_pairing_create(self, request: RemoteRequest) -> dict[str, Any]:
        current = self.relay.status()
        configuration = self.relay_configuration.resolve(
            current_base_url=str(current.get("base_url") or "")
        )
        if configuration is None:
            raise RemoteControllerError(
                "server_not_configured",
                "This installation is not connected to its server. "
                "Run 'pcrd configure-server' on the Mac to set up the connection.",
            )
        result = self.relay.create_pairing(
            base_url=configuration.base_url,
            enrollment_token=configuration.enrollment_token,
            device_name=configuration.device_name,
            force=self._boolean(request.body, "force", default=False),
        )
        self.relay_configuration.save(configuration)
        return result

    def _relay_poll(self, _request: RemoteRequest) -> dict[str, Any]:
        return self.relay.poll_pairing()

    def _relay_clear(self, _request: RemoteRequest) -> dict[str, Any]:
        return {"cleared": self.relay.forget()}

    def _controller_status(self, _request: RemoteRequest) -> dict[str, Any]:
        return self.controller_relay.status()

    def _controller_identity(self, _request: RemoteRequest) -> dict[str, Any]:
        return self.controller_relay.identity()

    def _controller_machines(self, _request: RemoteRequest) -> dict[str, Any]:
        return self.controller_relay.machines()

    def _controller_pair(self, request: RemoteRequest) -> dict[str, Any]:
        return self.controller_relay.pair(
            self._text(request.body, "pairing_code"),
            device_name=self._text(request.body, "device_name"),
        )

    def _controller_select(self, request: RemoteRequest) -> dict[str, Any]:
        return self.controller_relay.select_machine(
            self._text(request.body, "machine_id", required=False)
        )

    def _controller_completion_watches(
        self,
        _request: RemoteRequest,
    ) -> dict[str, Any]:
        return self.remote_completion_monitor.status()

    def _controller_completion_watch(
        self,
        request: RemoteRequest,
    ) -> dict[str, Any]:
        return self.remote_completion_monitor.watch(
            machine_id=self._text(request.body, "machine_id"),
            machine_public_key=self._text(
                request.body,
                "machine_public_key",
            ),
            run_id=self._text(request.body, "run_id"),
            workspace_name=self._text(
                request.body,
                "workspace_name",
                required=False,
            ),
        )

    def _controller_completion_unwatch(
        self,
        request: RemoteRequest,
    ) -> dict[str, Any]:
        return self.remote_completion_monitor.unwatch(
            machine_id=self._text(request.body, "machine_id"),
            run_id=self._text(request.body, "run_id"),
        )

    def _controller_call(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        target_action = self._text(body, "target_action")
        if target_action not in RelayBridge.REMOTE_ACTIONS:
            raise RemoteControllerError(
                "not_allowed",
                "This action cannot be forwarded to another computer",
            )
        target_body = body.get("target_body", {})
        if not isinstance(target_body, Mapping):
            raise RemoteControllerError(
                "invalid_argument",
                "target_body must be an object",
            )
        raw_revision = body.get("target_expected_revision")
        expected_revision = (
            None
            if raw_revision is None
            else self._integer(
                body,
                "target_expected_revision",
                minimum=0,
            )
        )
        response = self.controller_relay.call(
            machine_id=self._text(body, "machine_id"),
            machine_public_key=self._text(body, "machine_public_key"),
            action=target_action,
            body=target_body,
            expected_revision=expected_revision,
            command_id=self._text(body, "target_command_id"),
            **({"client_capabilities": request.client_capabilities} if request.client_capabilities else {}),
            timeout_seconds=self._integer(
                body,
                "timeout_seconds",
                default=30,
                minimum=1,
                maximum=15 * 60,
            ),
        )
        if not bool(response.get("ok")):
            error = response.get("error")
            error = error if isinstance(error, Mapping) else {}
            raise RemoteControllerError(
                str(error.get("code") or "remote_error"),
                str(error.get("message") or "The connected computer rejected this request"),
                details=(
                    error.get("details")
                    if isinstance(error.get("details"), Mapping)
                    else None
                ),
            )
        result = response.get("body")
        if not isinstance(result, Mapping):
            raise RemoteControllerError(
                "controller_relay_error",
                "The connected computer returned an unreadable response",
            )
        return dict(result)

    def _controller_http(self, request: RemoteRequest) -> dict[str, Any]:
        body = request.body
        payload = body.get("payload")
        if payload is not None and not isinstance(payload, Mapping):
            raise RemoteControllerError(
                "invalid_argument",
                "payload must be an object",
            )
        return self.controller_relay.http_request(
            method=self._text(body, "method"),
            path=self._text(body, "path"),
            body=payload,
        )

    def _controller_download_macos_update(
        self,
        request: RemoteRequest,
    ) -> dict[str, Any]:
        return self.controller_relay.download_macos_update(
            ticket=self._text(request.body, "ticket"),
            release_id=self._text(request.body, "release_id"),
            expected_sha256=self._text(request.body, "expected_sha256"),
            expected_size=self._integer(
                request.body,
                "expected_size",
                minimum=1,
                maximum=512 * 1024 * 1024,
            ),
        )

    def _account_usage(self, request: RemoteRequest) -> dict[str, Any]:
        from ...codex_auth import selected_home

        settings = self.workspace_config.load_defaults()
        codex_bin = settings.codex_bin if settings and settings.codex_bin else "codex"
        if request.body.get("workspace_id"):
            workspace, _ = self._workspace(request.body)
            settings = self.workspace_config.load(workspace)
            if settings and settings.codex_bin:
                codex_bin = settings.codex_bin
        value = self.codex_usage.read(
            codex_bin, selected_home(),
            force=self._boolean(request.body, "refresh", default=False),
        )
        execution_status = getattr(self.manager, "account_execution_status", None)
        if callable(execution_status):
            value = {**value, "execution_accounts": execution_status()}
        return value

    @property
    def _pcr_account_store(self):
        """Lazily create a shared PCRAccountStore instance."""
        if not hasattr(self, "_account_store_instance"):
            from ...codex_accounts import PCRAccountStore
            self._account_store_instance = PCRAccountStore()
        return self._account_store_instance

    def _accounts_list(self, request: RemoteRequest) -> dict[str, Any]:
        """List all stored PCR accounts plus the currently active one."""
        from ...codex_accounts import pcr_codex_home
        store = self._pcr_account_store
        # Auto-import the current active credential if the registry is empty.
        accounts, active_id = store.list_accounts()
        if not accounts:
            codex_home = pcr_codex_home()
            synced = store.sync_active_credential(codex_home)
            if synced:
                accounts, active_id = store.list_accounts()
        result = []
        for profile in accounts:
            d = profile.to_dict()
            d["isActive"] = profile.id == active_id
            result.append(d)
        return {"accounts": result, "activeID": active_id}

    def _accounts_switch(self, request: RemoteRequest) -> dict[str, Any]:
        """Activate an account by profile ID."""
        from ...codex_accounts import pcr_codex_home
        profile_id = str(request.body.get("id") or "").strip()
        if not profile_id:
            raise ValueError("Missing account id")
        store = self._pcr_account_store
        codex_home = pcr_codex_home()
        profile = store.activate_profile(profile_id, codex_home)
        return {"success": True, "account": {**profile.to_dict(), "isActive": True}}

    def _accounts_delete(self, request: RemoteRequest) -> dict[str, Any]:
        """Remove a stored account by profile ID."""
        profile_id = str(request.body.get("id") or "").strip()
        if not profile_id:
            raise ValueError("Missing account id")
        self._pcr_account_store.delete_profile(profile_id)
        return {"success": True}

    def _accounts_login_start(self, request: RemoteRequest) -> dict[str, Any]:
        """Start an OAuth login.  Returns {login_id, auth_url} or {error}."""
        from ...codex_accounts import login_start, pcr_codex_home
        settings = self.workspace_config.load_defaults()
        codex_bin = (settings.codex_bin if settings and settings.codex_bin else None) or "codex"
        codex_home = pcr_codex_home()
        store = self._pcr_account_store
        result = login_start(codex_bin, codex_home, store)
        if "error" in result:
            raise RuntimeError(result["error"])
        return result

    def _accounts_login_poll(self, request: RemoteRequest) -> dict[str, Any]:
        """Poll a pending OAuth login.  Returns {status, account?, error?}."""
        from ...codex_accounts import login_poll
        login_id = str(request.body.get("login_id") or "").strip()
        if not login_id:
            raise ValueError("Missing login_id")
        return login_poll(login_id)

    def _accounts_login_cancel(self, request: RemoteRequest) -> dict[str, Any]:
        """Cancel a pending OAuth login."""
        from ...codex_accounts import login_cancel
        login_id = str(request.body.get("login_id") or "").strip()
        login_cancel(login_id)
        return {"success": True}

    def _accounts_sync(self, request: RemoteRequest) -> dict[str, Any]:
        """Sync the current active credential into the account store.
        Useful on first launch to import the existing account."""
        from ...codex_accounts import pcr_codex_home
        codex_home = pcr_codex_home()
        profile = self._pcr_account_store.sync_active_credential(codex_home)
        if profile is None:
            return {"synced": False}
        _, active_id = self._pcr_account_store.list_accounts()
        return {"synced": True, "account": {**profile.to_dict(), "isActive": profile.id == active_id}}

    @staticmethod
    def _feedback_client_scope(request: RemoteRequest) -> str | None:
        return feedback_client_scope(request)

