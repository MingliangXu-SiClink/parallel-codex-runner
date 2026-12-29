import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from parallel_codex_runner_core.diffing import workspace_changes


@unittest.skipIf(shutil.which("git") is None, "git is required")
class LargeDiffTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.before, self.after = root / "before", root / "after"
        self.before.mkdir()
        self.after.mkdir()

    def test_large_repeated_text_diff_keeps_all_context_without_blocking_reads(self) -> None:
        before, after = self.before, self.after
        original = "".join(f"record-{index % 100}\n" for index in range(80_000))
        updated = "changed first\n" + original[original.index("\n") + 1:]
        (before / "records.txt").write_text(original)
        (after / "records.txt").write_text(updated)
        started = time.monotonic()
        change, = workspace_changes(before, after, include_full_context=True)
        elapsed = time.monotonic() - started
        # Generous bound so a loaded CI runner does not flake.
        self.assertLess(elapsed, 5.0, f"Repeated-row diff took {elapsed:.3f}s")
        for patch in (change.patch, change.full_patch):
            (before / "records.txt").write_text(original)
            result = subprocess.run(["git", "apply", "--unsafe-paths", "-"], cwd=before,
                                    input=patch.encode(), capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            self.assertEqual((before / "records.txt").read_text(), updated)
        self.assertLess(len(change.patch), 1000)
        self.assertEqual(change.full_patch.count("\n record-"), 79_999)

    def test_large_diff_preserves_crlf_and_missing_final_newline(self) -> None:
        before, after = self.before, self.after
        original = b"row\r\n" * 12_000 + b"before"
        updated = b"row\r\n" * 12_000 + b"after"
        (before / "records.txt").write_bytes(original)
        (after / "records.txt").write_bytes(updated)
        change, = workspace_changes(before, after, include_full_context=True)
        for patch in (change.patch, change.full_patch):
            (before / "records.txt").write_bytes(original)
            result = subprocess.run(["git", "apply", "-"], cwd=before,
                                    input=patch.encode(), capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            self.assertEqual((before / "records.txt").read_bytes(), updated)
            self.assertIn("-before\n\\ No newline at end of file", patch)
            self.assertIn("+after\n\\ No newline at end of file", patch)


if __name__ == "__main__":
    unittest.main()
