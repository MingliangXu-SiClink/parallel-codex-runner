"""Native PCR Codex account store — list, switch, add, delete, and log in accounts.

PCR keeps its own account registry under
``~/Library/Application Support/parallel-codex-runner/accounts/`` so it never
touches the system ``~/.codex`` or depends on the external "Codex Account
Switcher" application.  The active credential is written into the PCR-dedicated
codex home (``~/Library/Application Support/parallel-codex-runner/codex-home``).
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time as datetime_time, timezone
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib

from .codex_app_server_client import CodexAppServerError, CodexAppServerRpcError, SyncCodexAppServerClient
from .codex_cli import codex_process_environment, resolve_codex_executable

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

def pcr_accounts_base(home: Path | None = None) -> Path:
    """Root of PCR's own account store (not the system codex home)."""
    app_support = (home or Path.home()) / "Library" / "Application Support"
    return app_support / "parallel-codex-runner" / "accounts"


def default_pcr_codex_home(home: Path | None = None) -> Path:
    """Where PCR keeps the selected account unless PCR_CODEX_AUTH_SOURCE names another home.

    pcrd's service units export this path, and pcrd assumes it when started
    without them, so the account switcher and the Agents agree on one store.
    """
    return pcr_accounts_base(home).parent / "codex-home"


def pcr_codex_home(home: Path | None = None) -> Path:
    """The PCR-dedicated codex home where the active auth.json lives.

    Never the system ``~/.codex``: switching a PCR account must not rewrite the
    user's own Codex credential or provider, even when the service manager did
    not export ``PCR_CODEX_AUTH_SOURCE`` (an older Linux unit, a manual ``pcrd``).
    """
    from .codex_auth import SOURCE_ENV
    configured = os.environ.get(SOURCE_ENV)
    if configured:
        return Path(configured).expanduser().absolute()
    return default_pcr_codex_home(home)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class AccountProfile:
    id: str
    display_name: str
    email: str | None
    account_id: str | None  # ChatGPT account UUID
    created_at: str  # ISO-8601

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "displayName": self.display_name,
            "email": self.email,
            "accountID": self.account_id,
            "isApiKey": False,  # Older clients expect this field.
            "createdAt": self.created_at,
        }


@dataclass
class AccountRegistry:
    accounts: list[AccountProfile] = field(default_factory=list)
    active_account_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "accounts": [a.to_dict() for a in self.accounts],
            "activeAccountID": self.active_account_id,
        }


class AccountStoreError(RuntimeError):
    """Raised for account-store operations (not found, cannot remove active, …)."""


def _toml_document(config: dict[str, Any]) -> str:
    # PCR edits its own generated settings and private Agent copies only.
    # Quoted keys and inline tables preserve inherited non-account settings.
    def value(item: Any) -> str:
        if isinstance(item, str):
            return json.dumps(item, ensure_ascii=False)
        if isinstance(item, bool):
            return "true" if item else "false"
        if isinstance(item, (int, float)):
            return str(item).lower()
        if isinstance(item, (datetime, date, datetime_time)):
            return item.isoformat()
        if isinstance(item, list):
            return "[" + ", ".join(value(x) for x in item) + "]"
        if isinstance(item, dict):
            return "{ " + ", ".join(f"{value(k)} = {value(v)}" for k, v in item.items()) + " }"
        raise AccountStoreError("Unsupported value in PCR's Codex configuration")
    text = "".join(f"{value(k)} = {value(v)}\n" for k, v in config.items())
    if tomllib.loads(text) != config:
        raise AccountStoreError("PCR's Codex configuration could not be preserved safely")
    return text


def private_codex_config(path: Path) -> bytes:
    """Keep the user's settings, excluding tool servers from new private homes."""
    data = path.read_bytes()
    is_toml = path.suffix == ".toml"
    config = tomllib.loads(data.decode("utf-8")) if is_toml else json.loads(data)
    if not isinstance(config, dict):
        return data
    sections = [config]
    profiles = config.get("profiles")
    if isinstance(profiles, dict):
        sections.extend(p for p in profiles.values() if isinstance(p, dict))
    changed = False
    for section in sections:
        for key in ("mcp_servers", "mcpServers"):
            if key in section:
                del section[key]
                changed = True
    if not changed:
        return data
    text = _toml_document(config) if is_toml else json.dumps(config, ensure_ascii=False)
    return text.encode("utf-8")


def chatgpt_account_config(text: str) -> str:
    """Use ChatGPT file credentials without inheriting another service route."""
    config = tomllib.loads(text)
    route_keys = ("model_provider", "model_providers", "openai_base_url", "chatgpt_base_url",
                  "forced_login_method", "forced_chatgpt_workspace_id", "cli_auth_credentials_store")
    for key in route_keys:
        config.pop(key, None)
    for profile in config.get("profiles", {}).values():
        if isinstance(profile, dict):
            for key in route_keys:
                profile.pop(key, None)
    config["cli_auth_credentials_store"] = "file"
    return _toml_document(config)


# ---------------------------------------------------------------------------
# Low-level file helpers
# ---------------------------------------------------------------------------

def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".pcr-acct-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_bytes_or_none(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _restrict(path: Path, *, directory: bool) -> None:
    mode = 0o700 if directory else 0o600
    try:
        # Skip a redundant chmod: listing accounts must not touch metadata.
        if path.stat().st_mode & 0o777 != mode:
            path.chmod(mode)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Credential identity decoding (mirrors SwitcherCore/CredentialIdentity.swift)
# ---------------------------------------------------------------------------

def _decode_jwt_claims(token: str) -> dict[str, Any]:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return {}
        payload = parts[1]
        payload += "=" * (-len(payload) % 4)
        decoded = base64.urlsafe_b64decode(payload)
        result = json.loads(decoded)
        return result if isinstance(result, dict) else {}
    except Exception:
        return {}


def require_chatgpt_credential(data: bytes) -> dict[str, Any]:
    """Reject unsupported legacy credentials before storing or launching them."""
    try:
        value = json.loads(data)
        tokens = value.get("tokens") if isinstance(value, dict) else None
        if (not isinstance(tokens, dict) or not tokens.get("access_token")
                or value.get("OPENAI_API_KEY")
                or value.get("auth_mode") not in (None, "chatgpt")):
            raise ValueError("Unsupported credential")
        return value
    except (ValueError, TypeError) as exc:
        raise AccountStoreError("Sign in with ChatGPT in PCR Settings > App > Codex Accounts") from exc


def decode_credential_identity(data: bytes) -> tuple[str | None, str | None]:
    """Return the ChatGPT account UUID and email without exposing credentials."""
    value = require_chatgpt_credential(data)
    tokens = value["tokens"]
    claims = _decode_jwt_claims(tokens.get("id_token") or "")
    auth = claims.get("https://api.openai.com/auth") or {}
    return tokens.get("account_id") or auth.get("chatgpt_account_id"), claims.get("email")


def effective_model_provider(config: dict[str, Any]) -> str | None:
    """The provider Codex uses for a parsed config (a selected profile wins)."""
    profile, profiles = config.get("profile"), config.get("profiles")
    if isinstance(profile, str) and isinstance(profiles, dict):
        selected = profiles.get(profile)
        if isinstance(selected, dict) and selected.get("model_provider") is not None:
            return str(selected["model_provider"])
    value = config.get("model_provider")
    return None if value is None else str(value)


def _update_chatgpt_config(codex_home: Path) -> None:
    config_path = codex_home / "config.toml"
    if config_path.is_symlink():
        raise AccountStoreError("PCR's Codex config.toml must not be a symlink")
    try:
        content = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        updated = chatgpt_account_config(content)
    except (OSError, ValueError) as exc:
        raise AccountStoreError(f"Cannot update PCR's Codex config.toml: {exc}") from exc
    if updated != content:
        _atomic_write(config_path, updated.encode("utf-8"))
        _restrict(config_path, directory=False)


# ---------------------------------------------------------------------------
# PCR Account Store
# ---------------------------------------------------------------------------

class PCRAccountStore:
    """Thread-safe account store backed by PCR's own application support directory."""

    def __init__(self, base: Path | None = None):
        self._base = base or pcr_accounts_base()
        self._lock = threading.Lock()

    @property
    def _registry_path(self) -> Path:
        return self._base / "accounts.json"

    @property
    def _profiles_dir(self) -> Path:
        return self._base / "profiles"

    def _profile_dir(self, profile_id: str) -> Path:
        return self._profiles_dir / profile_id

    def _ensure_dirs(self) -> None:
        self._base.mkdir(parents=True, exist_ok=True)
        _restrict(self._base, directory=True)
        self._profiles_dir.mkdir(parents=True, exist_ok=True)
        _restrict(self._profiles_dir, directory=True)

    def load_registry(self) -> AccountRegistry:
        self._ensure_dirs()
        if not self._registry_path.exists():
            return AccountRegistry()
        try:
            data = json.loads(self._registry_path.read_bytes())
        except (OSError, ValueError):
            return AccountRegistry()
        accounts: list[AccountProfile] = []
        for raw in data.get("accounts") or []:
            try:
                # Retired API logins must never reappear or become selectable.
                if raw.get("isApiKey") or str(raw.get("accountID") or "").startswith("apikey-"):
                    continue
                accounts.append(AccountProfile(
                    id=raw["id"],
                    display_name=raw.get("displayName") or raw.get("email") or raw.get("id", ""),
                    email=raw.get("email"),
                    account_id=raw.get("accountID"),
                    created_at=raw.get("createdAt", ""),
                ))
            except (KeyError, TypeError):
                continue
        return AccountRegistry(
            accounts=accounts,
            active_account_id=next((a.id for a in accounts if a.id == data.get("activeAccountID")), None),
        )

    def _save_registry(self, registry: AccountRegistry) -> None:
        self._ensure_dirs()
        _atomic_write(self._registry_path, json.dumps(registry.to_dict(), indent=2).encode())
        _restrict(self._registry_path, directory=False)

    def list_accounts(self) -> tuple[list[AccountProfile], str | None]:
        """Return ``(accounts, active_profile_id)``."""
        with self._lock:
            reg = self.load_registry()
            return reg.accounts, reg.active_account_id

    def save_profile_credential(self, profile_id: str, auth_json: bytes) -> None:
        """Write ``auth.json`` for a profile (before registering it)."""
        require_chatgpt_credential(auth_json)
        with self._lock:
            self._ensure_dirs()
            profile_dir = self._profile_dir(profile_id)
            profile_dir.mkdir(parents=True, exist_ok=True)
            _restrict(profile_dir, directory=True)
            _atomic_write(profile_dir / "auth.json", auth_json)
            _restrict(profile_dir / "auth.json", directory=False)

    def register_profile(self, profile: AccountProfile) -> AccountProfile:
        """Add or update a profile in the registry.

        If a profile with the same ``account_id`` already exists, its stored
        credential is refreshed and the existing entry is updated.  Returns the
        canonical profile (existing one when merged).
        """
        with self._lock:
            reg = self.load_registry()
            if profile.account_id:
                existing = next(
                    (a for a in reg.accounts if a.account_id == profile.account_id), None
                )
                if existing:
                    # Refresh the stored credential and update display metadata.
                    idx = reg.accounts.index(existing)
                    reg.accounts[idx] = AccountProfile(
                        id=existing.id,
                        display_name=profile.display_name or existing.display_name,
                        email=profile.email or existing.email,
                        account_id=profile.account_id or existing.account_id,
                        created_at=existing.created_at,
                    )
                    self._save_registry(reg)
                    return reg.accounts[idx]
            reg.accounts.append(profile)
            self._save_registry(reg)
            return profile

    def activate_profile(self, profile_id: str, codex_home: Path) -> AccountProfile:
        """Copy the profile's ``auth.json`` into *codex_home* and mark it active.

        Keeps ChatGPT credentials isolated from inherited service configuration.
        """
        with self._lock:
            reg = self.load_registry()
            profile = next((a for a in reg.accounts if a.id == profile_id), None)
            if profile is None:
                raise AccountStoreError(f"Account {profile_id} not found")
            auth_src = self._profile_dir(profile_id) / "auth.json"
            if not auth_src.exists():
                raise AccountStoreError("Credential not found for this account")
            auth_bytes = auth_src.read_bytes()
            require_chatgpt_credential(auth_bytes)
            codex_home.mkdir(parents=True, exist_ok=True)
            _update_chatgpt_config(codex_home)
            _atomic_write(codex_home / "auth.json", auth_bytes)
            _restrict(codex_home / "auth.json", directory=False)
            reg.active_account_id = profile_id
            self._save_registry(reg)
            return profile

    def delete_profile(self, profile_id: str) -> None:
        """Remove a profile from the registry and delete its credential files."""
        with self._lock:
            reg = self.load_registry()
            if reg.active_account_id == profile_id:
                raise AccountStoreError("Cannot delete the active account")
            original_count = len(reg.accounts)
            reg.accounts = [a for a in reg.accounts if a.id != profile_id]
            if len(reg.accounts) == original_count:
                raise AccountStoreError(f"Account {profile_id} not found")
            self._save_registry(reg)
            profile_dir = self._profile_dir(profile_id)
            if profile_dir.exists():
                shutil.rmtree(profile_dir, ignore_errors=True)

    def sync_active_credential(self, codex_home: Path) -> AccountProfile | None:
        """Read the current ``auth.json`` from *codex_home* and register/refresh
        it as a stored profile, marking it active.  Returns the profile or
        ``None`` when no readable credential is present."""
        auth_path = codex_home / "auth.json"
        if not auth_path.exists():
            return None
        try:
            auth_bytes = auth_path.read_bytes()
        except OSError:
            return None
        try:
            account_id, email = decode_credential_identity(auth_bytes)
        except AccountStoreError:
            return None
        if not account_id and not email:
            return None
        with self._lock:
            _update_chatgpt_config(codex_home)
            reg = self.load_registry()
            existing = None
            if account_id:
                existing = next(
                    (a for a in reg.accounts if a.account_id == account_id), None
                )
            if existing is None and email:
                existing = next(
                    (a for a in reg.accounts if a.email and a.email == email), None
                )
            if existing:
                profile_dir = self._profile_dir(existing.id)
                if (
                    reg.active_account_id == existing.id
                    and _read_bytes_or_none(profile_dir / "auth.json") == auth_bytes
                ):
                    # Already recorded and active: a repeated sync writes nothing.
                    return existing
                # Refresh stored credential and mark active.
                profile_dir.mkdir(parents=True, exist_ok=True)
                _restrict(profile_dir, directory=True)
                _atomic_write(profile_dir / "auth.json", auth_bytes)
                _restrict(profile_dir / "auth.json", directory=False)
                reg.active_account_id = existing.id
                self._save_registry(reg)
                return existing
            # New profile.
            display = email or account_id or "Unknown"
            profile = AccountProfile(
                id=str(uuid.uuid4()).upper(),
                display_name=display,
                email=email,
                account_id=account_id,
                created_at=datetime.now(timezone.utc).isoformat(),
            )
            profile_dir = self._profile_dir(profile.id)
            profile_dir.mkdir(parents=True, exist_ok=True)
            _restrict(profile_dir, directory=True)
            _atomic_write(profile_dir / "auth.json", auth_bytes)
            _restrict(profile_dir / "auth.json", directory=False)
            reg.accounts.append(profile)
            reg.active_account_id = profile.id
            self._save_registry(reg)
            return profile


# ---------------------------------------------------------------------------
# OAuth login via ``codex app-server --stdio``
# ---------------------------------------------------------------------------

class _LoginSession:
    """Manages a single pending OAuth login attempt."""

    def __init__(self, login_id: str):
        self.login_id = login_id
        self.status: str = "pending"  # pending | success | error | timeout
        self.auth_url: str | None = None
        self.error: str | None = None
        self.profile: AccountProfile | None = None
        self._ready = threading.Event()  # auth_url available
        self._done = threading.Event()  # terminal state reached


_login_sessions: dict[str, _LoginSession] = {}
_login_sessions_lock = threading.Lock()

_LOGIN_TIMEOUT_SECONDS = 600  # 10 minutes for browser OAuth
_LOGIN_RPC_TIMEOUT_SECONDS = 30  # initialize / login start / account read


def _run_oauth_login(
    session: _LoginSession,
    codex_bin: str,
    codex_home: Path,
    store: PCRAccountStore,
) -> None:
    """Background thread driving the codex CLI login flow via JSON-RPC stdio."""
    import subprocess

    client: SyncCodexAppServerClient | None = None
    try:
        _update_chatgpt_config(codex_home)
        executable = resolve_codex_executable(codex_bin)
        env = codex_process_environment(executable, home=Path.home())
        env["CODEX_HOME"] = str(codex_home)

        # The shared client drains stderr (a full stderr pipe used to stall the
        # login) and buffers notifications that arrive before they are awaited.
        client = SyncCodexAppServerClient(
            [executable, "app-server", "--stdio"],
            env=env,
            popen_factory=subprocess.Popen,
            terminate_timeout=3.0,
        )
        client.start()

        # --- initialize ----------------------------------------------------
        try:
            client.initialize(
                client_info={
                    "name": "parallel_codex_runner",
                    "title": "Parallel Codex Runner",
                    "version": "1.0",
                },
                timeout=_LOGIN_RPC_TIMEOUT_SECONDS,
            )
        except (CodexAppServerError, TimeoutError) as exc:
            raise RuntimeError("Failed to initialize codex app-server") from exc

        # --- account/login/start -------------------------------------------
        try:
            start_result = client.request("account/login/start", {
                "type": "chatgpt",
                "useHostedLoginSuccessPage": True,
                "appBrand": "codex",
            }, timeout=_LOGIN_RPC_TIMEOUT_SECONDS)
        except CodexAppServerRpcError as exc:
            raise RuntimeError(exc.message or "Login start failed") from exc
        except (CodexAppServerError, TimeoutError) as exc:
            raise RuntimeError("No response from account/login/start") from exc
        if not isinstance(start_result, dict) or not start_result:
            raise RuntimeError("No response from account/login/start")
        auth_url = start_result.get("authUrl")
        if not auth_url:
            raise RuntimeError("No authUrl in login response")
        session.auth_url = auth_url
        session._ready.set()  # macOS app can open the browser now.

        # --- wait for completion -------------------------------------------
        # A completion that arrived before the login/start response is still
        # buffered. Wake every second so login_cancel stops the child promptly.
        completion: dict[str, Any] | None = None
        deadline = time.monotonic() + _LOGIN_TIMEOUT_SECONDS
        while not session._done.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                message = client.wait_notification(
                    lambda item: item.get("method") == "account/login/completed",
                    timeout=min(1.0, remaining),
                )
            except TimeoutError:
                continue
            except CodexAppServerError:
                break
            completion = message.get("params") or {}
            break
        if session._done.is_set():
            return  # cancelled; login_cancel already recorded the outcome
        if completion is None:
            session.error = "Login timed out waiting for browser sign-in"
            session.status = "timeout"
            session._done.set()
            return
        if not completion.get("success"):
            session.error = completion.get("error", "The sign-in did not complete")
            session.status = "error"
            session._done.set()
            return

        # --- read identity (optional) then persist -------------------------
        try:
            client.request("account/read", {"refreshToken": False}, timeout=_LOGIN_RPC_TIMEOUT_SECONDS)
        except (CodexAppServerError, TimeoutError):
            pass
        # codex app-server wrote auth.json into codex_home during login.
        profile = store.sync_active_credential(codex_home)
        if profile is None:
            session.error = "Login succeeded but the credential could not be read"
            session.status = "error"
            session._done.set()
            return
        session.profile = profile
        session.status = "success"
        session._done.set()
    except Exception as exc:  # noqa: BLE001 — background thread must not crash
        session.error = str(exc) or "Login failed"
        session.status = "error"
        session._ready.set()
        session._done.set()
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def login_start(codex_bin: str, codex_home: Path, store: PCRAccountStore) -> dict[str, Any]:
    """Start an OAuth login and return ``{login_id, auth_url}`` once the
    browser URL is ready.  Returns ``{error}`` on early failure."""
    login_id = str(uuid.uuid4())
    session = _LoginSession(login_id)
    with _login_sessions_lock:
        _login_sessions[login_id] = session
    thread = threading.Thread(
        target=_run_oauth_login,
        args=(session, codex_bin, codex_home, store),
        daemon=True,
        name=f"pcr-oauth-{login_id[:8]}",
    )
    thread.start()
    session._ready.wait(timeout=30)
    if session.auth_url is None:
        error = session.error or "Login startup timed out"
        with _login_sessions_lock:
            _login_sessions.pop(login_id, None)
        return {"error": error}
    return {"login_id": login_id, "auth_url": session.auth_url}


def login_poll(login_id: str) -> dict[str, Any]:
    """Poll the status of a pending login.  Terminal statuses clear the session."""
    with _login_sessions_lock:
        session = _login_sessions.get(login_id)
    if session is None:
        return {"status": "not_found"}
    result: dict[str, Any] = {"status": session.status}
    if session.profile:
        result["account"] = {**session.profile.to_dict(), "isActive": True}
    if session.error:
        result["error"] = session.error
    if session.status != "pending":
        with _login_sessions_lock:
            _login_sessions.pop(login_id, None)
    return result


def login_cancel(login_id: str) -> bool:
    """Best-effort cancel: mark the session so pollers stop waiting."""
    with _login_sessions_lock:
        session = _login_sessions.get(login_id)
        if session is None:
            return False
        if session.status == "pending":
            session.status = "timeout"
            session.error = "Login cancelled"
            session._ready.set()
            session._done.set()
        _login_sessions.pop(login_id, None)
    return True
