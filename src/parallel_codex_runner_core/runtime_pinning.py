"""Keep a running PCR process on the modules it loaded at startup."""

from __future__ import annotations

import importlib
import sys
import threading
from types import ModuleType
from typing import Callable


_PROTECTED_PREFIXES = (
    "parallel_codex_runner",
    "parallel_codex_runner_core",
)
_PLUGIN_WORKER_MODULES = (
    "parallel_codex_runner_core.codex_auth",
    "parallel_codex_runner_core.agent_questions",
    "parallel_codex_runner_core.async_answers",
    "parallel_codex_runner_core.codex_app_server_client",
    "parallel_codex_runner_core.codex_app_server",
    "parallel_codex_runner_core.app",
    "parallel_codex_runner_core.codex_cli",
    "parallel_codex_runner_core.codex_models",
    "parallel_codex_runner_core.continuation_source",
    "parallel_codex_runner_core.diffing",
    "parallel_codex_runner_core.engine",
    "parallel_codex_runner_core.engine.config",
    "parallel_codex_runner_core.engine.events",
    "parallel_codex_runner_core.engine.run_engine",
    "parallel_codex_runner_core.models",
    "parallel_codex_runner_core.paths",
    "parallel_codex_runner_core.plugin.artifacts",
    "parallel_codex_runner_core.plugin.constants",
    "parallel_codex_runner_core.plugin.events",
    "parallel_codex_runner_core.plugin.lifecycle",
    "parallel_codex_runner_core.plugin.queries",
    "parallel_codex_runner_core.plugin.questions",
    "parallel_codex_runner_core.plugin.recovery",
    "parallel_codex_runner_core.plugin.results",
    "parallel_codex_runner_core.plugin.state",
    "parallel_codex_runner_core.plugin.storage",
    "parallel_codex_runner_core.plugin_runtime",
    "parallel_codex_runner_core.state_db",
    "parallel_codex_runner_core.synthesis",
    "parallel_codex_runner_core.workspace",
)
# Leaf modules the remote daemon resolves on its request path. Both are
# imported by remote.controller / remote.follow_up_queue at startup; pinning
# them keeps setting translation and legacy action dispatch on startup code.
_REMOTE_DAEMON_MODULES = (
    "parallel_codex_runner_core.settings_codec",
    "parallel_codex_runner_core.remote.errors",
    "parallel_codex_runner_core.remote.handlers",
    "parallel_codex_runner_core.remote.handlers.connections",
    "parallel_codex_runner_core.remote.handlers.conversations",
    "parallel_codex_runner_core.remote.handlers.followups",
    "parallel_codex_runner_core.remote.handlers.runs",
    "parallel_codex_runner_core.remote.handlers.workspaces",
    "parallel_codex_runner_core.remote.legacy_actions",
)
_lock = threading.Lock()
_reload_guard_installed = False
_original_reload: Callable[[ModuleType], ModuleType] = importlib.reload


def _is_protected_module(name: str) -> bool:
    return any(name == prefix or name.startswith(f"{prefix}.") for prefix in _PROTECTED_PREFIXES)


def install_reload_guard() -> None:
    """Reject explicit reloads of code owned by an active PCR process."""
    global _reload_guard_installed

    with _lock:
        if _reload_guard_installed:
            return

        def guarded_reload(module: ModuleType) -> ModuleType:
            name = str(getattr(module, "__name__", ""))
            if _is_protected_module(name):
                raise RuntimeError(
                    f"Cannot reload {name} inside a running PCR process; restart PCR "
                    "to use source changes."
                )
            return _original_reload(module)

        importlib.reload = guarded_reload
        _reload_guard_installed = True


def _preload(module_names: tuple[str, ...]) -> tuple[str, ...]:
    for name in module_names:
        importlib.import_module(name)
    install_reload_guard()
    return tuple(
        sorted(name for name in sys.modules if _is_protected_module(name))
    )


def preload_plugin_worker_runtime() -> tuple[str, ...]:
    """Eagerly import modules a persistent plugin worker may need later."""
    return _preload(_PLUGIN_WORKER_MODULES)


def preload_remote_daemon_runtime() -> tuple[str, ...]:
    """Eagerly import the remote daemon's settings codec and legacy actions."""
    return _preload(_REMOTE_DAEMON_MODULES)
