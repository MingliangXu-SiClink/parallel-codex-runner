"""PCR supports ChatGPT sign-in only and never sends its token to an inherited service."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib

from parallel_codex_runner_core import app
from parallel_codex_runner_core.codex_accounts import (
    AccountStoreError,
    AccountProfile,
    PCRAccountStore,
    chatgpt_account_config,
    require_chatgpt_credential,
    default_pcr_codex_home,
    pcr_codex_home,
)
from parallel_codex_runner_core.codex_auth import SOURCE_ENV
from parallel_codex_runner_core.plugin_runtime import ManagedRun, PluginRunManager
from parallel_codex_runner_core.remote.controller import RemoteController, RemoteControllerError
from parallel_codex_runner_core.remote.protocol import RemoteRequest
from tests.fixtures.auth_fixture import fixture_auth

SYSTEM_CONFIG = (
    'model = "gpt-test"\n'
    '# model_provider = "fox"  # API key 账号用，OAuth 个人账号时注释掉\n'
    "\n"
    "[profiles.work]\n"
    'model_provider = "azure"\n'
    "\n"
    "[model_providers.fox]\n"
    'name = "fox"\n'
    'base_url = "https://relay.example.invalid/v1"\n'
    'wire_api = "responses"\n'
    "requires_openai_auth = true\n"
)
API_KEY_AUTH = json.dumps({"OPENAI_API_KEY": "sk-test-relay-key"}).encode()
CHATGPT_AUTH = json.dumps(fixture_auth("acct-test")).encode()


def provider_of(text: str):
    return tomllib.loads(text).get("model_provider")


class ChatGPTConfigTests(unittest.TestCase):
    def test_new_agent_omits_tool_servers_without_changing_system_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            system, agent = Path(tmp) / "system", Path(tmp) / "agent"
            (system / "profiles").mkdir(parents=True)
            source = {
                "config.toml": 'model = "m"\n[mcp_servers.a]\ncommand = "external"\n'
                               '[profiles.work]\nmodel = "other"\n[profiles.work.mcp_servers.b]\nurl = "local"\n',
                "profiles/extra.toml": 'model = "p"\n[mcp_servers.c]\ncommand = "external"\n',
                "settings.json": '{"theme": "dark", "mcpServers": {"a": {}}}',
                "config.json": '{"model": "j", "mcp_servers": {"a": {}}}',
                "mcp.json": '{"mcpServers": {"a": {}}}',
            }
            for name, text in source.items():
                (system / name).write_text(text, encoding="utf-8")
            agent.mkdir()
            app.copy_codex_support_entries(system, agent)
            self.assertFalse((agent / "mcp.json").exists())
            self.assertEqual(tomllib.loads((agent / "config.toml").read_text()),
                             {"model": "m", "profiles": {"work": {"model": "other"}}})
            self.assertEqual(tomllib.loads((agent / "profiles/extra.toml").read_text()), {"model": "p"})
            self.assertEqual(json.loads((agent / "settings.json").read_text()), {"theme": "dark"})
            self.assertEqual(json.loads((agent / "config.json").read_text()), {"model": "j"})
            for name, text in source.items():
                self.assertEqual((system / name).read_text(encoding="utf-8"), text)

    def test_clears_inherited_service_routes_but_preserves_other_settings(self) -> None:
        text = ('profile = "work"\nopenai_base_url = "https://old.invalid"\n'
                'forced_login_method = "api"\n' + SYSTEM_CONFIG)
        config = tomllib.loads(chatgpt_account_config(text))
        self.assertNotIn("model_providers", config)
        self.assertNotIn("model_provider", config["profiles"]["work"])
        self.assertNotIn("openai_base_url", config)
        self.assertNotIn("forced_login_method", config)
        self.assertEqual(config["model"], "gpt-test")
        self.assertEqual(config["profile"], "work")
        self.assertEqual(config["cli_auth_credentials_store"], "file")

    def test_invalid_config_is_not_silently_replaced(self) -> None:
        with self.assertRaises(ValueError):
            chatgpt_account_config("model = [\n")

    def test_only_chatgpt_credentials_are_accepted(self) -> None:
        self.assertEqual(require_chatgpt_credential(CHATGPT_AUTH), json.loads(CHATGPT_AUTH))
        mixed = {**json.loads(CHATGPT_AUTH), "OPENAI_API_KEY": "sk-test"}
        for auth in (API_KEY_AUTH, b"{}", b"[]", b"not json", json.dumps(mixed).encode()):
            with self.subTest(auth=auth), self.assertRaises(AccountStoreError):
                require_chatgpt_credential(auth)


class AgentAccountInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.selected, self.agent = root / "pcr-codex-home", root / "agent" / "codex_home"
        self.selected.mkdir()
        self.agent.mkdir(parents=True)
        (self.agent / "config.toml").write_text(SYSTEM_CONFIG, encoding="utf-8")
        (self.agent / "auth.json").write_bytes(CHATGPT_AUTH)
        environment = mock.patch.dict(os.environ, {SOURCE_ENV: str(self.selected)})
        environment.start()
        self.addCleanup(environment.stop)

    def test_chatgpt_account_never_reaches_an_inherited_service(self) -> None:
        (self.agent / "config.toml").write_text('profile = "work"\n' + SYSTEM_CONFIG)
        (self.selected / "auth.json").write_bytes(CHATGPT_AUTH)
        app._inject_pcr_selected_auth(self.agent)
        config = tomllib.loads((self.agent / "config.toml").read_text())
        self.assertNotIn("model_provider", config)
        self.assertNotIn("model_providers", config)
        self.assertNotIn("model_provider", config["profiles"]["work"])
        self.assertEqual(config["model"], "gpt-test")
        self.assertEqual((self.agent / "auth.json").read_bytes(), CHATGPT_AUTH)
        self.assertEqual((self.agent / "auth.json").stat().st_mode & 0o777, 0o600)

    def test_retired_api_login_cannot_launch_or_change_an_agent_home(self) -> None:
        (self.selected / "auth.json").write_bytes(API_KEY_AUTH)
        with self.assertRaisesRegex(AccountStoreError, "ChatGPT"):
            app._inject_pcr_selected_auth(self.agent)
        self.assertEqual((self.agent / "auth.json").read_bytes(), CHATGPT_AUTH)
        self.assertEqual((self.agent / "config.toml").read_text(), SYSTEM_CONFIG)

    def test_missing_pcr_login_does_not_fall_back_to_system_credentials(self) -> None:
        with self.assertRaisesRegex(AccountStoreError, "ChatGPT"):
            app._inject_pcr_selected_auth(self.agent)
        self.assertEqual((self.agent / "auth.json").read_bytes(), CHATGPT_AUTH)

    def test_standalone_cli_keeps_its_explicit_system_configuration(self) -> None:
        with mock.patch.dict(os.environ, {"HOME": self.tmp.name}, clear=True):
            app._inject_pcr_selected_auth(self.agent)
        self.assertEqual((self.agent / "auth.json").read_bytes(), CHATGPT_AUTH)
        self.assertEqual((self.agent / "config.toml").read_text(), SYSTEM_CONFIG)

    def test_an_account_selected_in_pcr_is_never_skipped_silently(self) -> None:
        store = default_pcr_codex_home(Path(self.tmp.name))
        store.mkdir(parents=True)
        (store / "auth.json").write_bytes(CHATGPT_AUTH)
        app._warn_unused_pcr_account.cache_clear()
        self.addCleanup(app._warn_unused_pcr_account.cache_clear)
        with mock.patch.dict(os.environ, {"HOME": self.tmp.name}, clear=True), \
             mock.patch.object(app, "logger") as log:
            app._inject_pcr_selected_auth(self.agent)
            app._inject_pcr_selected_auth(self.agent)
        log.warning.assert_called_once()
        self.assertIn(SOURCE_ENV, log.warning.call_args.args[0])


class CustomProviderWindowTests(unittest.TestCase):
    # Regression: on the fox relay Codex assumed 258,400 tokens for gpt-6.1-sol
    # instead of the catalog's 475,000 and compacted about twice as often.

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.real, self.agent = root / "real", root / "agent"
        self.real.mkdir()
        self.agent.mkdir()
        (self.real / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": "gpt-6.1-sol", "context_window": 500000},
            {"slug": "gpt-6-astra", "context_window": 272000},
            {"slug": "gpt-bad-window", "context_window": True},
            {"slug": "gpt-no-window"},
        ]}), encoding="utf-8")
        self.command = ["codex", "exec", "resume", "--model", "gpt-6.1-sol", "-o", "final.md", "thread", "-"]

    def window(self, config: str, command: list[str] | None = None) -> int | None:
        (self.agent / "config.toml").write_text(config, encoding="utf-8")
        return app.custom_provider_context_window(command or self.command, self.agent, self.real)

    def test_custom_provider_gets_the_catalog_window_of_the_agent_model(self) -> None:
        fox = 'model = "gpt-6-astra"\nmodel_provider = "fox"\n\n[model_providers.fox]\nname = "fox"\n'
        self.assertEqual(self.window(fox), 500000)  # the Agent's --model, not the config default
        self.assertEqual(self.window(fox, ["codex", "exec", "-o", "final.md", "-"]), 272000)
        for model in ("gpt-bad-window", "gpt-no-window", "unknown-model"):
            self.assertIsNone(self.window(fox, ["codex", "exec", "-m", model, "-o", "final.md", "-"]), model)

    def test_openai_and_a_user_set_window_are_left_to_codex(self) -> None:
        self.assertIsNone(self.window('model = "gpt-6.1-sol"\n'))
        self.assertIsNone(self.window('model_provider = "openai"\n'))
        self.assertIsNone(self.window('model_provider = "fox"\nmodel_context_window = 128000\n'))
        (self.agent / "config.toml").unlink()
        self.assertIsNone(app.custom_provider_context_window(self.command, self.agent, self.real))


class CustomProviderCompactPromptTests(unittest.TestCase):
    # Regression: on the fox relay Codex's concise local summaries dropped the
    # questions an Agent had asked, and it asked the user the same ones again.

    def uses(self, config: str | None) -> bool:
        with tempfile.TemporaryDirectory() as tmp:
            if config is not None:
                (Path(tmp) / "config.toml").write_text(config, encoding="utf-8")
            return app.uses_pcr_compact_prompt(Path(tmp))

    def test_an_agent_on_a_custom_provider_gets_pcr_compact_prompt(self) -> None:
        self.assertTrue(self.uses('model_provider = "fox"\n\n[model_providers.fox]\nname = "fox"\n'))
        self.assertTrue(self.uses('profile = "relay"\n\n[profiles.relay]\nmodel_provider = "fox"\n'))

    def test_openai_and_a_compact_prompt_the_user_set_are_left_to_codex(self) -> None:
        for config in (None, "not toml =", 'model = "gpt-6.1-sol"\n', 'model_provider = "openai"\n',
                       'model_provider = "fox"\nprofile = "direct"\n\n[profiles.direct]\nmodel_provider = "openai"\n',
                       'model_provider = "fox"\ncompact_prompt = "Mine."\n',
                       'model_provider = "fox"\nexperimental_compact_prompt_file = "/tmp/prompt.md"\n',
                       'profile = "relay"\n\n[profiles.relay]\nmodel_provider = "fox"\ncompact_prompt = "Mine."\n'):
            with self.subTest(config=config):
                self.assertFalse(self.uses(config))


class AccountStoreProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "codex-home"
        self.store = PCRAccountStore(self.root / "accounts")

    def add(self, profile_id: str, auth: bytes = CHATGPT_AUTH) -> None:
        self.store.save_profile_credential(profile_id, auth)
        self.store.register_profile(AccountProfile(
            id=profile_id, display_name=profile_id, email=None,
            account_id=profile_id, created_at="2026-11-08T00:00:00+00:00",
        ))

    def install_legacy_profile(self) -> None:
        self.add("CHATGPT")
        path = self.root / "accounts/accounts.json"
        registry = json.loads(path.read_bytes())
        registry["accounts"].append({"id": "LEGACY", "displayName": "Old login",
                                    "accountID": "apikey-old", "isApiKey": True})
        registry["activeAccountID"] = "LEGACY"
        path.write_text(json.dumps(registry))
        directory = self.root / "accounts/profiles/LEGACY"
        directory.mkdir()
        (directory / "auth.json").write_bytes(API_KEY_AUTH)

    def test_chatgpt_switch_clears_old_routing_and_keeps_private_agent_homes(self) -> None:
        self.install_legacy_profile()
        self.home.mkdir()
        (self.home / "config.toml").write_text(SYSTEM_CONFIG)
        private = self.root / "running-agent/auth.json"
        private.parent.mkdir()
        private.write_bytes(API_KEY_AUTH)
        self.store.activate_profile("CHATGPT", self.home)
        self.assertEqual((self.home / "auth.json").read_bytes(), CHATGPT_AUTH)
        self.assertNotIn("model_providers", tomllib.loads((self.home / "config.toml").read_text()))
        self.assertEqual(self.store.list_accounts()[1], "CHATGPT")
        self.assertEqual(private.read_bytes(), API_KEY_AUTH)

    def test_legacy_profiles_are_not_listed_selected_or_activated(self) -> None:
        self.install_legacy_profile()
        accounts, active = self.store.list_accounts()
        self.assertEqual([a.id for a in accounts], ["CHATGPT"])
        self.assertIsNone(active)
        with self.assertRaises(AccountStoreError):
            self.store.activate_profile("LEGACY", self.home)
        self.assertFalse(self.home.exists())

    def test_api_credential_cannot_be_saved_or_synced(self) -> None:
        with self.assertRaises(AccountStoreError):
            self.store.save_profile_credential("API", API_KEY_AUTH)
        self.home.mkdir()
        (self.home / "auth.json").write_bytes(API_KEY_AUTH)
        self.assertIsNone(self.store.sync_active_credential(self.home))
        self.assertEqual(self.store.list_accounts(), ([], None))

    def test_credential_is_checked_even_when_legacy_metadata_claims_chatgpt(self) -> None:
        self.add("MISLABELED")
        (self.root / "accounts/profiles/MISLABELED/auth.json").write_bytes(API_KEY_AUTH)
        with self.assertRaises(AccountStoreError):
            self.store.activate_profile("MISLABELED", self.home)
        self.assertFalse(self.home.exists())

    def test_chatgpt_login_sync_restores_the_builtin_provider(self) -> None:
        self.home.mkdir()
        (self.home / "config.toml").write_text(SYSTEM_CONFIG)
        (self.home / "auth.json").write_bytes(CHATGPT_AUTH)
        first = self.store.sync_active_credential(self.home)
        second = self.store.sync_active_credential(self.home)
        self.assertIsNotNone(first)
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(self.store.list_accounts()[0]), 1)
        self.assertIsNone(provider_of((self.home / "config.toml").read_text()))

    def test_pcr_codex_home_never_falls_back_to_the_system_home(self) -> None:
        dedicated = self.root / "Library" / "Application Support" / "parallel-codex-runner" / "codex-home"
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / ".codex")}, clear=True):
            self.assertEqual(pcr_codex_home(self.root), dedicated)
        with mock.patch.dict(os.environ, {SOURCE_ENV: str(self.home)}, clear=True):
            self.assertEqual(pcr_codex_home(self.root), self.home)

    def test_retired_rpc_actions_are_unavailable_and_cannot_write_accounts(self) -> None:
        controller = RemoteController(state_dir=self.root / "remote")
        self.addCleanup(controller.close)
        controller._account_store_instance = self.store
        capabilities = controller.dispatch(RemoteRequest(action="system.capabilities"))
        for action in ("codex.accounts.add_apikey", "codex.accounts.configure"):
            self.assertNotIn(action, capabilities["actions"])
            with self.assertRaises(RemoteControllerError):
                controller.dispatch(RemoteRequest(action=action, body={"api_key": "fixture-key"}))
        self.assertEqual(self.store.list_accounts(), ([], None))


class SyncPreflightReplayTests(unittest.TestCase):
    def run_after(self, *events):
        with tempfile.TemporaryDirectory() as tmp:
            manager = PluginRunManager(Path(tmp) / "state")
            try:
                run = ManagedRun(run_id="pcr-20261108T000000Z-1234abcd", prompt="test", workspace=tmp,
                                 config={}, status="finalizing", agent_statuses={1: "success"})
                run.finalizing_agent = 1
                for event in events:
                    manager._apply_progress_locked(run, event)
                return ManagedRun.from_dict(run.to_dict())
            finally:
                manager.close()

    def test_refused_sync_keeps_the_save_retryable(self) -> None:
        run = self.run_after(
            {"type": "finalize_failed", "idx": 1, "message": "No space left on device", "stage": "sync_preflight"},
            {"type": "plugin_operation_failed", "operation": "finalize", "message": "preflight failed"},
        )
        self.assertEqual(run.status, "completed")
        self.assertIsNone(run.finalized_agent)
        self.assertIn("The workspace was not modified", run.error)

    def test_failure_after_sync_started_is_still_ambiguous(self) -> None:
        run = self.run_after({"type": "finalize_failed", "idx": 1, "message": "interrupted"})
        self.assertEqual(run.status, "sync_ambiguous")
        self.assertEqual(run.finalized_agent, 1)


if __name__ == "__main__":
    unittest.main()
