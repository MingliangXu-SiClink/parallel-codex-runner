import argparse
import json
import tempfile
import unittest
from pathlib import Path

from parallel_codex_runner_core.workspace_config import (
    WorkspaceConfigStore,
    WorkspaceSettings,
)


class WorkspaceConfigTests(unittest.TestCase):
    def _args(self) -> argparse.Namespace:
        return argparse.Namespace(
            num_agents=4,
            synthesis_agents=2,
            serial=False,
            max_parallel=None,
            subagents=False,
            subagents_limit=8,
            recommend_by="reasoning_tokens",
            model=None,
            effort=None,
            fast=None,
            synthesis_model=None,
            synthesis_effort=None,
            synthesis_fast=None,
            follow_up_delay=60,
            no_sync_back=False,
            keep_workspaces=False,
            resume_session_id=None,
            resume_include_non_interactive=False,
            runs_dir=None,
            codex_bin="codex",
        )

    def test_upgrades_the_saved_default_but_not_queued_or_new_explicit_choices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorkspaceConfigStore(root / "settings.json")
            legacy = {"RECOMMEND_BY": "reasoning_tokens", "FOLLOW_UP_QUEUE": [{"prompt": "keep"}]}
            store.path.write_text(json.dumps({"version": 1, "defaults": legacy,
                "workspaces": {store.context_key(root): legacy, store.context_key(root / "other"): {"RECOMMEND_BY": "duration"}}}))
            self.assertEqual(store.load_defaults().recommend_by, "model")
            self.assertEqual(store.load(root).recommend_by, "model")
            self.assertEqual(store.load(root / "other").recommend_by, "duration")
            self.assertEqual(store.load(root).follow_up_queue, legacy["FOLLOW_UP_QUEUE"])
            store.update(root, {"RECOMMEND_BY": "reasoning_tokens"})
            self.assertEqual(store.load(root).recommend_by, "reasoning_tokens")

    def test_settings_are_saved_per_workspace_and_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorkspaceConfigStore(root / "settings.json")
            workspace_a = root / "project-a"
            workspace_b = root / "project-b"
            workspace_a.mkdir()
            workspace_b.mkdir()

            args = self._args()
            args.num_agents = 7
            args.synthesis_agents = 3
            args.serial = True
            args.subagents = True
            args.subagents_limit = 12
            args.recommend_by = "duration"
            args.model = "gpt-test"
            args.effort = "high"
            args.fast = True
            args.synthesis_model = "review-model"
            args.synthesis_effort = "low"
            args.synthesis_fast = False
            args.follow_up_delay = 25
            args.no_sync_back = True
            args.keep_workspaces = True
            args.resume_include_non_interactive = True
            args.runs_dir = "/Volumes/External/.codex_parallel_runs"
            args.codex_bin = "/opt/homebrew/bin/codex"
            settings = WorkspaceSettings.from_runtime(7, 3, args, "session-a")

            self.assertTrue(store.save(workspace_a, settings))
            loaded = store.load(workspace_a)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.to_mapping(), settings.to_mapping())
            self.assertIsNone(store.load(workspace_b))

            restored = self._args()
            loaded.apply_to_args(restored)
            self.assertEqual(restored.num_agents, 7)
            self.assertEqual(restored.synthesis_agents, 3)
            self.assertTrue(restored.serial)
            self.assertEqual(restored.max_parallel, 1)
            self.assertTrue(restored.subagents)
            self.assertEqual(restored.subagents_limit, 12)
            self.assertEqual(restored.recommend_by, "duration")
            self.assertEqual(restored.model, "gpt-test")
            self.assertEqual(restored.effort, "high")
            self.assertTrue(restored.fast)
            self.assertEqual(restored.synthesis_model, "review-model")
            self.assertEqual(restored.synthesis_effort, "low")
            self.assertFalse(restored.synthesis_fast)
            self.assertEqual(restored.follow_up_delay, 25)
            self.assertTrue(restored.no_sync_back)
            self.assertTrue(restored.keep_workspaces)
            self.assertEqual(restored.resume_session_id, "session-a")
            self.assertTrue(restored.resume_include_non_interactive)
            self.assertEqual(
                restored.runs_dir,
                "/Volumes/External/.codex_parallel_runs",
            )
            self.assertEqual(restored.codex_bin, "/opt/homebrew/bin/codex")

    def test_saved_auto_and_default_values_clear_previous_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorkspaceConfigStore(root / "settings.json")
            workspace = root / "project"
            workspace.mkdir()
            args = self._args()
            store.save(workspace, WorkspaceSettings.from_runtime(4, 2, args, ""))

            restored = self._args()
            restored.model = "old-model"
            restored.effort = "high"
            restored.fast = True
            restored.synthesis_model = "old-model"
            restored.synthesis_effort = "max"
            restored.synthesis_fast = True
            restored.resume_session_id = "old-session"
            loaded = store.load(workspace)
            self.assertIsNotNone(loaded)
            loaded.apply_to_args(restored)
            self.assertIsNone(restored.model)
            self.assertIsNone(restored.effort)
            self.assertIs(restored.fast, False)
            self.assertIsNone(restored.synthesis_model)
            self.assertIsNone(restored.synthesis_effort)
            self.assertIs(restored.synthesis_fast, False)
            self.assertIsNone(restored.resume_session_id)

    def test_synthesis_default_and_auto_values_round_trip(self) -> None:
        settings = WorkspaceSettings.from_mapping(
            {
                "SYNTHESIS_MODEL": "default",
                "SYNTHESIS_EFFORT": "auto",
                "SYNTHESIS_FAST": "AUTO",
            }
        )
        self.assertIsNotNone(settings)
        args = self._args()

        settings.apply_to_args(args)

        self.assertIsNone(args.synthesis_model)
        self.assertIsNone(args.synthesis_effort)
        self.assertIs(args.synthesis_fast, False)
        self.assertEqual(settings.to_mapping()["SYNTHESIS_MODEL"], "")
        self.assertEqual(settings.to_mapping()["SYNTHESIS_EFFORT"], "")
        self.assertEqual(settings.to_mapping()["SYNTHESIS_FAST"], False)

    def test_explicit_cli_settings_win_over_saved_values(self) -> None:
        saved = WorkspaceSettings.from_mapping(
            {
                "AGENTS": 8,
                "EXECUTION": "serial",
                "MAX_PARALLEL": 1,
                "MODEL": "saved-model",
                "FAST": True,
                "SYNTHESIS_MODEL": "saved-review-model",
                "SYNTHESIS_EFFORT": "high",
                "SYNTHESIS_FAST": False,
                "FOLLOW_UP_DELAY": 45,
                "RESUME": "saved-session",
                "RESUME_INCLUDE_NON_INTERACTIVE": True,
                "RUNS_DIR": "/saved/runs",
                "CODEX_BIN": "/saved/codex",
            }
        )
        self.assertIsNotNone(saved)
        args = self._args()
        args.num_agents = 5
        args.model = "cli-model"
        args.fast = False
        args.synthesis_model = "cli-review-model"
        args.synthesis_effort = "low"
        args.synthesis_fast = True
        args.follow_up_delay = 12
        args.resume_session_id = "cli-session"
        args.resume_include_non_interactive = False
        args.runs_dir = "/cli/runs"
        args.codex_bin = "/cli/codex"
        saved.apply_to_args(
            args,
            {
                "agents",
                "model",
                "fast",
                "synthesis_model",
                "synthesis_effort",
                "synthesis_fast",
                "follow_up_delay",
                "resume",
                "resume_include_non_interactive",
                "runs_dir",
                "codex_bin",
            },
        )
        self.assertEqual(args.num_agents, 5)
        self.assertEqual(args.model, "cli-model")
        self.assertFalse(args.fast)
        self.assertEqual(args.synthesis_model, "cli-review-model")
        self.assertEqual(args.synthesis_effort, "low")
        self.assertTrue(args.synthesis_fast)
        self.assertEqual(args.follow_up_delay, 12)
        self.assertEqual(args.resume_session_id, "cli-session")
        self.assertFalse(args.resume_include_non_interactive)
        self.assertEqual(args.runs_dir, "/cli/runs")
        self.assertEqual(args.codex_bin, "/cli/codex")
        self.assertTrue(args.serial)

    def test_legacy_display_values_are_read(self) -> None:
        settings = WorkspaceSettings.from_mapping(
            {
                "AGENTS": 4,
                "EXECUTION": "parallel",
                "MAX_PARALLEL": "auto",
                "SUBAGENTS": "NO",
                "MODEL": "default",
                "EFFORT": "auto",
                "FAST": "AUTO",
                "SYNTHESIS_MODEL": "INHERIT",
                "SYNTHESIS_EFFORT": "INHERIT",
                "SYNTHESIS_FAST": "INHERIT",
                "SYNC_BACK": "YES",
                "KEEP_WORKSPACES": "NO",
                "RESUME": "NO",
            }
        )
        self.assertIsNotNone(settings)
        self.assertFalse(settings.subagents)
        self.assertIsNone(settings.model)
        self.assertIsNone(settings.effort)
        self.assertIs(settings.fast, False)
        self.assertIsNone(settings.synthesis_model)
        self.assertIsNone(settings.synthesis_effort)
        self.assertIs(settings.synthesis_fast, False)
        self.assertEqual(settings.to_mapping()["SYNTHESIS_MODEL"], "")
        self.assertEqual(settings.to_mapping()["SYNTHESIS_EFFORT"], "")
        self.assertEqual(settings.to_mapping()["SYNTHESIS_FAST"], False)
        self.assertTrue(settings.sync_back)
        self.assertFalse(settings.keep_workspaces)
        self.assertIsNone(settings.resume_session_id)

    def test_zero_follow_up_delay_round_trips(self) -> None:
        settings = WorkspaceSettings.from_mapping({"FOLLOW_UP_DELAY": 0})
        self.assertIsNotNone(settings)
        args = self._args()

        settings.apply_to_args(args)

        self.assertEqual(args.follow_up_delay, 0)
        self.assertEqual(settings.to_mapping()["FOLLOW_UP_DELAY"], 0)

    def test_partial_updates_preserve_other_workspace_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "project"
            workspace.mkdir()
            store = WorkspaceConfigStore(root / "settings.json")
            original = WorkspaceSettings.from_mapping(
                {
                    "AGENTS": 4,
                    "SYNTHESIS_AGENTS": 2,
                    "MODEL": "gpt-test",
                    "EFFORT": "high",
                }
            )
            self.assertIsNotNone(original)
            self.assertTrue(store.save(workspace, original))

            updated = store.update(workspace, {"AGENTS": 7})

            self.assertIsNotNone(updated)
            self.assertEqual(updated.agents, 7)
            self.assertEqual(updated.synthesis_agents, 2)
            self.assertEqual(updated.model, "gpt-test")
            self.assertEqual(updated.effort, "high")

    def test_new_workspace_defaults_are_copied_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            store = WorkspaceConfigStore(root / "settings.json")

            defaults = store.update_defaults(
                {
                    "AGENTS": 6,
                    "SYNTHESIS_AGENTS": 3,
                    "MODEL": "gpt-default",
                    "KEEP_WORKSPACES": True,
                    "RESUME": "session-must-not-leak",
                }
            )
            self.assertIsNotNone(defaults)

            initialized = store.initialize_from_defaults(first)
            self.assertIsNotNone(initialized)
            self.assertEqual(initialized.agents, 6)
            self.assertEqual(initialized.synthesis_agents, 3)
            self.assertEqual(initialized.model, "gpt-default")
            self.assertTrue(initialized.keep_workspaces)
            self.assertIsNone(initialized.resume_session_id)

            store.update(first, {"AGENTS": 9})
            store.update_defaults({"AGENTS": 2})
            self.assertEqual(store.initialize_from_defaults(first).agents, 9)
            self.assertEqual(store.initialize_from_defaults(second).agents, 2)


if __name__ == "__main__":
    unittest.main()
