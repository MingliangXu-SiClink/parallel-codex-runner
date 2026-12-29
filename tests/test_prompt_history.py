import tempfile
import unittest
from pathlib import Path

from parallel_codex_runner_core.prompt_history import (
    PromptHistoryNavigator,
    PromptHistoryStore,
)


class PromptHistoryStoreTests(unittest.TestCase):
    def test_store_persists_history_by_workspace_and_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "state" / "prompt_history.json"
            workspace_a = root / "workspace-a"
            workspace_b = root / "workspace-b"
            workspace_a.mkdir()
            workspace_b.mkdir()
            store = PromptHistoryStore(path)

            self.assertTrue(store.append(workspace_a, "session-a", "first\nrequest"))
            self.assertTrue(store.append(workspace_a, "session-a", "第二个需求"))
            self.assertTrue(store.append(workspace_a, "session-a", "第二个需求"))
            self.assertTrue(store.append(workspace_a, "session-b", "other session"))
            self.assertTrue(store.append(workspace_b, "session-a", "other workspace"))

            reloaded = PromptHistoryStore(path)
            self.assertEqual(
                reloaded.entries(workspace_a, "session-a"),
                ["first\nrequest", "第二个需求", "第二个需求"],
            )
            self.assertEqual(reloaded.entries(workspace_a, "session-b"), ["other session"])
            self.assertEqual(reloaded.entries(workspace_b, "session-a"), ["other workspace"])
            self.assertEqual(reloaded.entries(workspace_a, ""), [])

    def test_store_recovers_from_malformed_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "prompt_history.json"
            path.write_text("not json", encoding="utf-8")
            store = PromptHistoryStore(path)

            self.assertEqual(store.entries(root, "session"), [])
            self.assertTrue(store.append(root, "session", "recovered"))
            self.assertEqual(store.entries(root, "session"), ["recovered"])


class PromptHistoryNavigatorTests(unittest.TestCase):
    def test_navigation_preserves_and_restores_newest_draft(self) -> None:
        navigator = PromptHistoryNavigator(["first", "second"], "draft")

        self.assertEqual(navigator.navigate(-1, "draft"), "second")
        self.assertEqual(navigator.navigate(-1, "second"), "first")
        self.assertEqual(navigator.navigate(1, "first"), "second")
        self.assertEqual(navigator.navigate(1, "second"), "draft")

    def test_editing_recalled_history_promotes_it_to_the_draft_slot(self) -> None:
        navigator = PromptHistoryNavigator(["first", "second"])

        self.assertEqual(navigator.navigate(-1, ""), "second")
        navigator.note_edit("second, modified")
        self.assertEqual(navigator.navigate(-1, "second, modified"), "second")
        self.assertEqual(navigator.navigate(1, "second"), "second, modified")


if __name__ == "__main__":
    unittest.main()
