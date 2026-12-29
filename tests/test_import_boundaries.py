"""Check worker startup in a fresh interpreter, independent of pytest's import order."""
import os
from pathlib import Path
import subprocess
import sys
from textwrap import dedent


def isolated_import(code: str) -> None:
    source = Path(__file__).resolve().parents[1] / "src"
    subprocess.run(
        [sys.executable, "-c", dedent(code)],
        env={**os.environ, "PYTHONPATH": str(source)},
        check=True,
        timeout=15,
    )


def test_adapter_and_path_helpers_do_not_load_the_cli() -> None:
    isolated_import("""
        import sys
        from parallel_codex_runner_core import paths, codex_app_server, native_history
        assert paths.safe_tail
        assert codex_app_server.run
        assert native_history.read_visible_history
        for module in ("app", "recommendation", "tui_textual", "_legacy_exports"):
            assert "parallel_codex_runner_core." + module not in sys.modules, module
    """)


def test_old_imports_share_the_cli_and_domain_types() -> None:
    isolated_import("""
        from parallel_codex_runner_core import AgentSpec, safe_tail
        from parallel_codex_runner_core import *
        import parallel_codex_runner as cli
        import parallel_codex_runner_core as core
        from parallel_codex_runner_core import app, models, paths
        assert cli.main is main is core.main is app.main
        assert cli.AgentSpec is AgentSpec is models.AgentSpec
        assert cli.safe_tail is safe_tail is paths.safe_tail
        assert not hasattr(core, "missing_public_symbol")
    """)


def test_flat_exports_do_not_depend_on_which_reader_started_first():
    isolated_import("""
        import parallel_codex_runner_core as core
        from parallel_codex_runner_core import native_history
        before = core.__all__
        from parallel_codex_runner_core import plugin_runtime
        assert before == core.__all__
        assert "native_history" not in before and "plugin_runtime" not in before
        assert core.HistoryReadCache is native_history.HistoryReadCache
        assert core.load_codex_session_history is native_history.load_codex_session_history
        assert core.WorkspacePathMapping is native_history.WorkspacePathMapping
        assert core.retained_recovery_turns is native_history.retained_recovery_turns
    """)
