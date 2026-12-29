"""Read model menu metadata without creating a Codex thread or internal cache."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from .codex_app_server_client import (
    CodexAppServerClosedError,
    CodexAppServerProtocolError,
    CodexAppServerRpcError,
    CodexAppServerTimeoutError,
    SyncCodexAppServerClient,
)
from .codex_auth import file_auth
from .codex_models import advertised_service_tiers


class ModelCatalogReadError(RuntimeError):
    pass


def _menu_models(records: list[Any]) -> list[dict[str, Any]]:
    models: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict):
            raise ModelCatalogReadError("Invalid model record")
        model = record.get("model")
        efforts = record.get("supportedReasoningEfforts")
        hidden = record.get("hidden", False)
        default = record.get("defaultReasoningEffort")
        if (not isinstance(model, str) or not model.strip() or not isinstance(efforts, list)
                or not isinstance(hidden, bool) or (default is not None and not isinstance(default, str))):
            raise ModelCatalogReadError("Invalid model metadata")
        levels = []
        for level in efforts:
            effort = level.get("reasoningEffort") if isinstance(level, dict) else None
            if not isinstance(effort, str) or not effort.strip():
                raise ModelCatalogReadError("Invalid reasoning effort")
            entry = {"effort": effort.strip().lower()}
            if entry not in levels:
                levels.append(entry)
        normalized = {"slug": model.strip(), "visibility": "hide" if hidden else "list",
            "default_reasoning_level": default.strip().lower() if default else None,
            "supported_reasoning_levels": levels}
        normalized["service_tiers"] = list(advertised_service_tiers(record))
        normalized["is_default"] = record.get("isDefault") is True
        previous = models.get(model.strip())
        if previous is not None and previous != normalized:
            raise ModelCatalogReadError("Conflicting model records")
        models[model.strip()] = normalized
    return list(models.values())


def read_model_catalog(
    executable: str, private_home: Path, environment: dict[str, str], timeout: float,
) -> list[dict[str, Any]]:
    credential = file_auth(private_home)
    command = [executable, "app-server", "--listen", "stdio://"]
    if credential:
        command.extend(["-c", 'cli_auth_credentials_store="ephemeral"'])
    deadline = time.monotonic() + timeout
    # popen_factory is resolved here so a patched subprocess.Popen applies.
    client = SyncCodexAppServerClient(
        command, cwd=str(private_home), env=environment,
        popen_factory=subprocess.Popen, start_new_session=(os.name == "posix"),
        unsupported_request_message="Read-only model catalog client",
        terminate_timeout=3,
    )
    client.start()

    def call(invoke: Callable[[float], Any]) -> dict[str, Any]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ModelCatalogReadError("Catalog request timed out")
        try:
            result = invoke(remaining)
        except CodexAppServerTimeoutError as error:
            raise ModelCatalogReadError("Catalog request timed out") from error
        except CodexAppServerClosedError as error:
            raise ModelCatalogReadError("Catalog connection closed") from error
        except CodexAppServerRpcError as error:
            raise ModelCatalogReadError("Catalog request failed") from error
        except CodexAppServerProtocolError as error:
            if error.kind == "invalid_result":
                raise ModelCatalogReadError("Catalog request failed") from error
            raise ModelCatalogReadError("Invalid catalog response") from error
        if not isinstance(result, dict):
            raise ModelCatalogReadError("Catalog request failed")
        return result

    def request(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return call(lambda remaining: client.request(method, params, timeout=remaining))

    try:
        initialized = call(lambda remaining: client.initialize(
            client_info={"name": "parallel_codex_model_catalog", "version": "1"},
            capabilities={"experimentalApi": True}, timeout=remaining))
        if not isinstance(initialized.get("userAgent"), str):
            raise ModelCatalogReadError("Unrecognized catalog initialization")
        if credential:
            login = {"type": "chatgptAuthTokens", "accessToken": credential.access_token,
                     "chatgptAccountId": credential.account}
            if credential.plan:
                login["chatgptPlanType"] = credential.plan
            request("account/login/start", login)
        records: list[Any] = []
        cursors: set[str] = set()
        cursor = None
        for _ in range(128):
            params: dict[str, Any] = {"limit": 100, "includeHidden": True}
            if cursor is not None:
                params["cursor"] = cursor
            result = request("model/list", params)
            page = result.get("data")
            if not isinstance(page, list) or len(records) + len(page) > 4096:
                raise ModelCatalogReadError("Invalid catalog page")
            records.extend(page)
            cursor = result.get("nextCursor")
            if cursor is None:
                return _menu_models(records)
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise ModelCatalogReadError("Invalid catalog cursor")
            cursors.add(cursor)
        raise ModelCatalogReadError("Incomplete model catalog")
    finally:
        # Close stdin, terminate, kill after 3 s, reap, and stop the readers.
        client.close()
