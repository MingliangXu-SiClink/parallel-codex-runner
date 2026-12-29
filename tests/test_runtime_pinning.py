import importlib
import types
import unittest
from unittest import mock

from parallel_codex_runner_core import app
from parallel_codex_runner_core import runtime_pinning


class RuntimePinningTests(unittest.TestCase):
    def setUp(self) -> None:
        # install_reload_guard() patches the process-wide importlib.reload;
        # never let it leak into unrelated tests.
        self._saved_reload = importlib.reload
        self._saved_guard_installed = runtime_pinning._reload_guard_installed
        # Start unguarded so each test exercises a real installation.
        importlib.reload = runtime_pinning._original_reload
        runtime_pinning._reload_guard_installed = False

    def tearDown(self) -> None:
        importlib.reload = self._saved_reload
        runtime_pinning._reload_guard_installed = self._saved_guard_installed

    def test_worker_and_daemon_preloads_import_required_runtime_modules(self) -> None:
        loaded_worker = runtime_pinning.preload_plugin_worker_runtime()
        self.assertIn("parallel_codex_runner_core.app", loaded_worker)
        self.assertIn("parallel_codex_runner_core.plugin_runtime", loaded_worker)

        loaded_daemon = runtime_pinning.preload_remote_daemon_runtime()
        self.assertIn("parallel_codex_runner_core.settings_codec", loaded_daemon)
        self.assertIn("parallel_codex_runner_core.remote.legacy_actions", loaded_daemon)

    def test_reload_guard_rejects_pcr_modules(self) -> None:
        runtime_pinning.install_reload_guard()

        with self.assertRaisesRegex(RuntimeError, "restart PCR"):
            importlib.reload(app)

    def test_reload_guard_delegates_unrelated_modules(self) -> None:
        runtime_pinning.install_reload_guard()
        module = types.ModuleType("example_unrelated_module")

        with mock.patch.object(
            runtime_pinning,
            "_original_reload",
            return_value=module,
        ) as original_reload:
            self.assertIs(importlib.reload(module), module)

        original_reload.assert_called_once_with(module)


if __name__ == "__main__":
    unittest.main()
