import argparse
import asyncio
import io
import json
import os
import queue
import signal
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import asdict
from unittest import mock
from pathlib import Path

import parallel_codex_runner_core.app as app_core
import parallel_codex_runner_core.codex_cli as codex_cli_core
import parallel_codex_runner_core.paths as paths_core
import parallel_codex_runner_core.workspace as workspace_core
from parallel_codex_runner_core.codex_models import CodexModelInfo, CodexModelRegistry
from parallel_codex_runner_core.diffing import build_workspace_diff_text
from parallel_codex_runner_core.visible_paths import record_session_workspace_mapping
from parallel_codex_runner import (
    AgentResult,
    AgentState,
    build_codex_command,
    cleanup_workspace_copy,
    cleanup_workspace_copies,
    copy_workspace,
    create_unique_run_root,
    extract_codex_thread_id_from_json,
    import_codex_session_to_workspace,
    load_codex_session_history,
    load_resume_sessions_from_state,
    parse_args,
    prepare_agent_codex_home,
    promote_codex_session_to_workspace,
    remove_agent_codex_homes,
    run_one_agent,
    scrub_codex_home_support_entries,
    stream_to_log,
    sync_back_with_python,
)


def make_agent_result_data(
    idx: int,
    workspace: Path,
    *,
    status: str = "success",
    seconds: float = 1.0,
    reasoning_tokens: int | None = 10,
    role: str = "candidate",
) -> dict[str, object]:
    return asdict(
        AgentResult(
            idx=idx,
            workspace_dir=str(workspace),
            meta_dir=str(workspace.parent / f"meta_{idx}"),
            codex_home=str(workspace.parent / f"codex_home_{idx}"),
            stdout_log="",
            stderr_log="",
            final_message="",
            command=[],
            returncode=0 if status == "success" else 1,
            status=status,
            seconds=seconds,
            role=role,
            codex_thread_id=f"session-{idx}" if status == "success" else None,
            reasoning_tokens=reasoning_tokens,
        )
    )


class _QueuedLineStream:
    """A child's stdout pipe: ``readline()`` blocks until a line is produced."""

    def __init__(self) -> None:
        self._lines: "queue.Queue[bytes]" = queue.Queue()

    def push(self, line: bytes) -> None:
        self._lines.put(line)

    def push_eof(self) -> None:
        self._lines.put(b"")

    def readline(self) -> bytes:
        return self._lines.get()

    def close(self) -> None:
        self.push_eof()


def make_config_read_process(
    developer_instructions: object = None,
    *,
    config_error: object = None,
    malformed: bool = False,
) -> mock.Mock:
    """A fake ``codex app-server --stdio`` child driven by incoming requests.

    ``SyncCodexAppServerClient`` numbers requests from 1 and demultiplexes
    stdout on a background reader thread, so each response is produced only
    when its request is written to stdin and always echoes that request's
    actual JSON-RPC ``id``. Closing stdin, terminating, or killing the child
    ends its output (EOF) so the reader thread exits.
    """
    stdout = _QueuedLineStream()

    def frame(message: dict[str, object]) -> bytes:
        return json.dumps(message).encode("utf-8") + b"\n"

    def answer(data: bytes | str) -> int:
        request = json.loads(data)
        if "id" not in request:
            return len(data)  # notifications such as ``initialized``
        request_id = request["id"]
        method = request.get("method")
        if method == "initialize":
            # Unrelated server notifications may precede a response.
            stdout.push(frame({"method": "server/notification", "params": {}}))
            stdout.push(
                frame({"id": request_id, "result": {"userAgent": "codex-test"}})
            )
        elif method == "config/read":
            if malformed:
                stdout.push(b"not-json\n")
            elif config_error is not None:
                stdout.push(frame({"id": request_id, "error": config_error}))
            else:
                stdout.push(
                    frame(
                        {
                            "id": request_id,
                            "result": {
                                "config": {
                                    "developer_instructions": developer_instructions,
                                }
                            },
                        }
                    )
                )
        else:
            stdout.push(
                frame(
                    {
                        "id": request_id,
                        "error": {
                            "code": -32601,
                            "message": f"unexpected method {method!r}",
                        },
                    }
                )
            )
        return len(data)

    process = mock.Mock()
    process.stdin = mock.Mock()
    process.stdin.write.side_effect = answer
    process.stdin.close.side_effect = stdout.push_eof
    process.stdout = stdout
    process.stderr = io.BytesIO(b"")
    process.terminate.side_effect = stdout.push_eof
    process.kill.side_effect = stdout.push_eof
    process.poll.return_value = None
    process.wait.return_value = 0
    return process


class WorkspaceDiffTests(unittest.TestCase):
    def test_workspace_diff_shows_added_modified_deleted_and_full_patch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = root / "baseline"
            candidate = root / "candidate"
            baseline.mkdir()
            candidate.mkdir()
            (baseline / "modified.txt").write_text("before\nsecond\n", encoding="utf-8")
            (candidate / "modified.txt").write_text("after\nsecond\nthird\n", encoding="utf-8")
            (baseline / "deleted.txt").write_text("removed\n", encoding="utf-8")
            (candidate / "added.txt").write_text("新增内容\n", encoding="utf-8")
            (baseline / "deleted-empty.txt").touch()
            (candidate / "added-empty.txt").touch()
            # Keep the expected mode deterministic under restrictive umasks.
            (baseline / "deleted.txt").chmod(0o644)
            (candidate / "added.txt").chmod(0o644)
            (baseline / "no-newline.txt").write_text("before", encoding="utf-8")
            (candidate / "no-newline.txt").write_text("after", encoding="utf-8")
            (baseline / ".git").mkdir()
            (candidate / ".git").write_text("gitdir: ignored", encoding="utf-8")

            diff = build_workspace_diff_text(baseline, candidate)

        self.assertIn("A  added.txt", diff)
        self.assertIn("A  added-empty.txt", diff)
        self.assertIn("D  deleted.txt", diff)
        self.assertIn("D  deleted-empty.txt", diff)
        self.assertIn("M  modified.txt", diff)
        self.assertIn("new file mode 100644", diff)
        self.assertIn("deleted file mode 100644", diff)
        self.assertIn("-before\n\\ No newline at end of file", diff)
        self.assertIn("+after\n\\ No newline at end of file", diff)
        self.assertIn("+新增内容", diff)
        self.assertIn("--- /dev/null\n+++ b/added.txt", diff)
        self.assertIn("--- a/deleted.txt\n+++ /dev/null", diff)
        self.assertIn("-removed", diff)
        self.assertIn("-before", diff)
        self.assertIn("+after", diff)
        self.assertIn("+third", diff)
        self.assertNotIn("gitdir", diff)



class SyncBackTests(unittest.TestCase):
    def test_python_sync_deletes_destination_file_missing_from_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            dst = root / "dst"
            src.mkdir()
            dst.mkdir()

            (dst / "deleted.txt").write_text("old", encoding="utf-8")

            sync_back_with_python(src, dst)

            self.assertFalse((dst / "deleted.txt").exists())

    def test_python_sync_preserves_git_and_replaces_file_with_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            dst = root / "dst"
            src.mkdir()
            dst.mkdir()

            (src / "replace_me").mkdir()
            (src / "replace_me" / "new.txt").write_text("new", encoding="utf-8")
            (dst / "replace_me").write_text("old file", encoding="utf-8")

            (src / ".git").mkdir()
            (src / ".git" / "config").write_text("candidate git", encoding="utf-8")
            (dst / ".git").mkdir()
            (dst / ".git" / "config").write_text("original git", encoding="utf-8")

            sync_back_with_python(src, dst)

            self.assertTrue((dst / "replace_me").is_dir())
            self.assertEqual((dst / "replace_me" / "new.txt").read_text(encoding="utf-8"), "new")
            self.assertEqual((dst / ".git" / "config").read_text(encoding="utf-8"), "original git")


class WorkspaceCopyTests(unittest.TestCase):
    @staticmethod
    def _git(workspace: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(workspace), *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def _init_git_workspace(self, workspace: Path, files: dict[str, str]) -> None:
        workspace.mkdir()
        self._git(workspace, "-c", "init.defaultBranch=main", "init")
        self._git(workspace, "config", "user.name", "Test User")
        self._git(workspace, "config", "user.email", "test@example.com")
        for name, content in files.items():
            (workspace / name).write_text(content, encoding="utf-8")
        self._git(workspace, "add", ".")
        self._git(workspace, "commit", "-m", "initial")

    def test_git_index_lock_waits_for_transient_contention(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_index = root / "source-index"
            destination_index = root / "index"
            lock_path = root / "index.lock"
            source_index.write_bytes(b"replacement index")
            lock_path.write_bytes(b"external Git operation")

            def release_lock() -> None:
                time.sleep(0.1)
                lock_path.unlink()

            release = threading.Thread(target=release_lock)
            release.start()
            started = time.monotonic()
            try:
                with workspace_core._locked_git_index(
                    source_index,
                    destination_index,
                    timeout=1.0,
                    poll_interval=0.01,
                ) as acquired:
                    self.assertEqual(acquired.read_bytes(), b"replacement index")
                    self.assertEqual(lock_path.read_bytes(), b"replacement index")
                    self.assertIsNotNone(
                        workspace_core._owned_index_lock_file(lock_path)
                    )
                    os.replace(acquired, destination_index)
            finally:
                release.join()

            self.assertGreaterEqual(time.monotonic() - started, 0.08)
            self.assertEqual(destination_index.read_bytes(), b"replacement index")
            self.assertFalse(lock_path.exists())

    def test_git_index_lock_times_out_without_deleting_external_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_index = root / "source-index"
            destination_index = root / "index"
            lock_path = root / "index.lock"
            source_index.write_bytes(b"replacement index")
            lock_path.write_bytes(b"external Git operation")

            with self.assertRaisesRegex(RuntimeError, "remained locked for 0.1s"):
                with workspace_core._locked_git_index(
                    source_index,
                    destination_index,
                    timeout=0.05,
                    poll_interval=0.01,
                ):
                    self.fail("external lock should not be acquired")

            self.assertEqual(lock_path.read_bytes(), b"external Git operation")

    def test_git_index_lock_recovers_stale_pcr_owned_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_index = root / "source-index"
            destination_index = root / "index"
            lock_path = root / "index.lock"
            owner_path = workspace_core._index_lock_owner_path(lock_path)
            source_index.write_bytes(b"replacement index")
            lock_path.write_bytes(b"abandoned PCR index")
            device, inode, ctime_ns = workspace_core._lock_identity(lock_path.stat())
            owner_path.write_text(
                json.dumps(
                    {
                        "pid": 99999999,
                        "device": device,
                        "inode": inode,
                        "ctime_ns": ctime_ns,
                    }
                ),
                encoding="utf-8",
            )

            with mock.patch.object(workspace_core, "_process_is_alive", return_value=False):
                with workspace_core._locked_git_index(
                    source_index,
                    destination_index,
                    timeout=0.1,
                    poll_interval=0.01,
                ) as acquired:
                    self.assertEqual(acquired.read_bytes(), b"replacement index")
                    os.replace(acquired, destination_index)

            self.assertEqual(destination_index.read_bytes(), b"replacement index")
            self.assertFalse(owner_path.exists())

    def test_git_index_lock_recovers_atomic_owner_without_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_index = root / "source-index"
            destination_index = root / "index"
            lock_path = root / "index.lock"
            source_index.write_bytes(b"replacement index")
            abandoned_owner = workspace_core._index_lock_owner_file(lock_path)
            abandoned_owner.write_bytes(b"abandoned PCR index")
            lock_path.symlink_to(abandoned_owner.name)

            with mock.patch.object(
                workspace_core,
                "_process_is_alive",
                return_value=False,
            ):
                with workspace_core._locked_git_index(
                    source_index,
                    destination_index,
                    timeout=0.1,
                    poll_interval=0.01,
                ) as acquired:
                    self.assertEqual(acquired.read_bytes(), b"replacement index")
                    os.replace(acquired, destination_index)

            self.assertEqual(destination_index.read_bytes(), b"replacement index")
            self.assertFalse(lock_path.exists())
            self.assertFalse(abandoned_owner.exists())

    def test_git_index_lock_recovers_hard_link_owner_without_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_index = root / "source-index"
            destination_index = root / "index"
            lock_path = root / "index.lock"
            source_index.write_bytes(b"replacement index")
            abandoned_owner = workspace_core._index_lock_owner_file(lock_path)
            abandoned_owner.write_bytes(b"abandoned PCR index")
            os.link(abandoned_owner, lock_path)

            with mock.patch.object(
                workspace_core,
                "_process_is_alive",
                return_value=False,
            ):
                with workspace_core._locked_git_index(
                    source_index,
                    destination_index,
                    timeout=0.1,
                    poll_interval=0.01,
                ) as acquired:
                    os.replace(acquired, destination_index)

            self.assertEqual(destination_index.read_bytes(), b"replacement index")
            self.assertFalse(lock_path.exists())
            self.assertFalse(abandoned_owner.exists())

    def test_git_index_lock_owner_write_failure_never_publishes_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_index = root / "source-index"
            destination_index = root / "index"
            lock_path = root / "index.lock"
            source_index.write_bytes(b"replacement index")

            with mock.patch.object(
                workspace_core.shutil,
                "copyfileobj",
                side_effect=OSError("owner write failed"),
            ):
                with self.assertRaisesRegex(OSError, "owner write failed"):
                    with workspace_core._locked_git_index(
                        source_index,
                        destination_index,
                        timeout=0.1,
                        poll_interval=0.01,
                    ):
                        self.fail("lock acquisition must fail")

            self.assertFalse(lock_path.exists())
            self.assertEqual(
                list(
                    root.glob(
                        workspace_core._index_lock_owner_file_prefix(lock_path)
                        + "*"
                    )
                ),
                [],
            )

    def test_git_index_lock_uses_recoverable_symlink_without_hard_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_index = root / "source-index"
            destination_index = root / "index"
            lock_path = root / "index.lock"
            source_index.write_bytes(b"replacement index")

            with mock.patch.object(
                workspace_core.os,
                "link",
                side_effect=OSError("hard links unavailable"),
            ):
                with workspace_core._locked_git_index(
                    source_index,
                    destination_index,
                    timeout=0.1,
                    poll_interval=0.01,
                ) as acquired:
                    self.assertTrue(lock_path.is_symlink())
                    self.assertNotEqual(acquired, lock_path)
                    os.replace(acquired, destination_index)

            self.assertEqual(destination_index.read_bytes(), b"replacement index")
            self.assertFalse(lock_path.exists())

    def test_git_index_lock_does_not_remove_lock_with_mismatched_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_index = root / "source-index"
            destination_index = root / "index"
            lock_path = root / "index.lock"
            owner_path = workspace_core._index_lock_owner_path(lock_path)
            source_index.write_bytes(b"replacement index")
            lock_path.write_bytes(b"external Git operation")
            device, inode, ctime_ns = workspace_core._lock_identity(lock_path.stat())
            owner_path.write_text(
                json.dumps(
                    {
                        "pid": 99999999,
                        "device": device,
                        "inode": inode + 1,
                        "ctime_ns": ctime_ns,
                    }
                ),
                encoding="utf-8",
            )

            with mock.patch.object(workspace_core, "_process_is_alive", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "remained locked"):
                    with workspace_core._locked_git_index(
                        source_index,
                        destination_index,
                        timeout=0.02,
                        poll_interval=0.005,
                    ):
                        self.fail("mismatched lock ownership must not be trusted")

            self.assertEqual(lock_path.read_bytes(), b"external Git operation")
            self.assertTrue(owner_path.exists())

    def test_atomic_index_lock_owner_takes_precedence_over_legacy_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock_path = root / "index.lock"
            atomic_owner = workspace_core._index_lock_owner_file(lock_path)
            legacy_owner = workspace_core._index_lock_owner_path(lock_path)
            atomic_owner.write_bytes(b"active PCR index")
            os.link(atomic_owner, lock_path)
            device, inode, ctime_ns = workspace_core._lock_identity(lock_path.stat())
            legacy_owner.write_text(
                json.dumps(
                    {
                        "pid": 99999999,
                        "device": device,
                        "inode": inode,
                        "ctime_ns": ctime_ns,
                    }
                ),
                encoding="utf-8",
            )

            with mock.patch.object(
                workspace_core,
                "_process_is_alive",
                side_effect=lambda pid: pid == os.getpid(),
            ):
                self.assertFalse(
                    workspace_core._remove_stale_pcr_index_lock(lock_path)
                )

            self.assertEqual(lock_path.read_bytes(), b"active PCR index")
            self.assertTrue(atomic_owner.exists())
            self.assertTrue(legacy_owner.exists())

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_workspace_copy_uses_isolated_clone_and_preserves_dirty_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(
                workspace,
                {"keep.txt": "clean", "delete.txt": "delete me"},
            )
            self._git(workspace, "update-index", "--split-index")

            (workspace / "keep.txt").write_text("staged", encoding="utf-8")
            self._git(workspace, "add", "keep.txt")
            (workspace / "keep.txt").write_text("dirty", encoding="utf-8")
            (workspace / "delete.txt").unlink()
            (workspace / "untracked.txt").write_text("untracked", encoding="utf-8")
            original_status = self._git(workspace, "status", "--porcelain=v1").stdout

            run_base = root / "runs"
            dst = run_base / "workspaces" / "agent_001"
            copy_workspace(workspace, dst, run_base)
            try:
                self.assertTrue((dst / ".git").is_dir())
                self.assertEqual((dst / "keep.txt").read_text(encoding="utf-8"), "dirty")
                self.assertFalse((dst / "delete.txt").exists())
                self.assertEqual((dst / "untracked.txt").read_text(encoding="utf-8"), "untracked")
                copied_status = self._git(dst, "status", "--porcelain=v1").stdout
                self.assertEqual(copied_status, original_status)
            finally:
                cleanup_workspace_copy(workspace, dst)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_workspace_copy_isolates_config_refs_tags_and_stash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(workspace, {"tracked.txt": "base"})
            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"

            copy_workspace(workspace, agent, run_base)
            try:
                original_head = self._git(workspace, "rev-parse", "HEAD").stdout.strip()
                self.assertNotEqual(
                    workspace_core._git_common_dir(agent),
                    workspace_core._git_common_dir(workspace),
                )
                self.assertEqual(self._git(agent, "remote").stdout, "")
                self.assertFalse(
                    (agent / ".git" / "objects" / "info" / "alternates").exists()
                )
                self.assertEqual(
                    self._git(agent, "config", "--local", "user.name").stdout.strip(),
                    "Test User",
                )
                marker = (
                    agent / ".git" / workspace_core.GIT_BASE_STATE_FILE
                ).read_text(encoding="utf-8")
                self.assertNotIn(str(workspace), marker)

                self._git(agent, "config", "pcr.agent-only", "yes")
                self._git(agent, "branch", "agent-only")
                self._git(agent, "tag", "agent-only")
                (agent / "agent-commit.txt").write_text("agent", encoding="utf-8")
                self._git(agent, "add", "agent-commit.txt")
                self._git(agent, "commit", "-m", "agent commit")
                (agent / "tracked.txt").write_text("stash me", encoding="utf-8")
                self._git(agent, "stash", "push", "-m", "agent-only")

                original_config = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(workspace),
                        "config",
                        "--get",
                        "pcr.agent-only",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    check=False,
                )
                self.assertEqual(original_config.returncode, 1)
                self.assertNotIn(
                    "agent-only",
                    self._git(workspace, "branch", "--list").stdout,
                )
                self.assertNotIn(
                    "agent-only",
                    self._git(workspace, "tag", "--list").stdout,
                )
                self.assertEqual(self._git(workspace, "stash", "list").stdout, "")
                self.assertEqual(
                    self._git(workspace, "rev-parse", "HEAD").stdout.strip(),
                    original_head,
                )
            finally:
                cleanup_workspace_copy(workspace, agent)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_isolated_git_copy_syncs_back_to_linked_source_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repository = root / "repository"
            workspace = root / "source-worktree"
            self._init_git_workspace(repository, {"tracked.txt": "base"})
            self._git(
                repository,
                "worktree",
                "add",
                "-b",
                "source-branch",
                str(workspace),
                "HEAD",
            )
            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"

            copy_workspace(workspace, agent, run_base)
            try:
                (agent / "tracked.txt").write_text("agent", encoding="utf-8")
                self._git(agent, "add", ".")
                self._git(agent, "commit", "-m", "agent commit")
                agent_head = self._git(agent, "rev-parse", "HEAD").stdout.strip()

                workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    self._git(workspace, "rev-parse", "HEAD").stdout.strip(),
                    agent_head,
                )
                self.assertEqual(
                    (workspace / "tracked.txt").read_text(encoding="utf-8"),
                    "agent",
                )
            finally:
                cleanup_workspace_copy(workspace, agent)
                self._git(
                    repository,
                    "worktree",
                    "remove",
                    "--force",
                    str(workspace),
                )

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_workspace_copy_isolates_and_syncs_initialized_submodules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested_origin = root / "nested-origin"
            submodule_origin = root / "submodule-origin"
            workspace = root / "workspace"
            self._init_git_workspace(nested_origin, {"nested.txt": "base"})
            self._init_git_workspace(submodule_origin, {"child.txt": "base"})
            self._git(
                submodule_origin,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "add",
                str(nested_origin),
                "nested/grandchild",
            )
            self._git(submodule_origin, "commit", "-am", "add nested submodule")
            self._init_git_workspace(workspace, {"parent.txt": "base"})
            self._git(
                workspace,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "add",
                str(submodule_origin),
                "deps/child",
            )
            self._git(workspace, "commit", "-am", "add submodule")
            self._git(
                workspace,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "update",
                "--init",
                "--recursive",
            )
            # Discovery must come from the Git index. A dirty or deleted
            # .gitmodules file must not turn an initialized gitlink into a
            # plain directory in the agent workspace.
            (workspace / ".gitmodules").unlink()
            source_submodule = workspace / "deps" / "child"
            source_nested = source_submodule / "nested" / "grandchild"
            self._git(source_submodule, "config", "user.name", "Test User")
            self._git(source_submodule, "config", "user.email", "test@example.com")

            (source_submodule / "child.txt").write_text("staged", encoding="utf-8")
            self._git(source_submodule, "add", "child.txt")
            (source_submodule / "child.txt").write_text("dirty", encoding="utf-8")
            (source_submodule / "untracked.txt").write_text(
                "untracked",
                encoding="utf-8",
            )
            source_status = self._git(
                source_submodule,
                "status",
                "--porcelain=v1",
            ).stdout

            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"
            agent_submodule = agent / "deps" / "child"
            agent_nested = agent_submodule / "nested" / "grandchild"
            copy_workspace(workspace, agent, run_base)
            try:
                self.assertFalse((agent / ".gitmodules").exists())
                self.assertTrue((agent_submodule / ".git").is_dir())
                self.assertTrue((agent_nested / ".git").is_dir())
                self.assertEqual(
                    Path(
                        self._git(
                            agent_submodule,
                            "rev-parse",
                            "--show-toplevel",
                        ).stdout.strip()
                    ).resolve(),
                    agent_submodule.resolve(),
                )
                self.assertEqual(
                    Path(
                        self._git(
                            agent_nested,
                            "rev-parse",
                            "--show-toplevel",
                        ).stdout.strip()
                    ).resolve(),
                    agent_nested.resolve(),
                )
                self.assertEqual(
                    self._git(
                        agent_submodule,
                        "status",
                        "--porcelain=v1",
                    ).stdout,
                    source_status,
                )

                self._git(agent_submodule, "add", "-A")
                self._git(agent_submodule, "commit", "-m", "agent submodule commit")
                (agent_submodule / "child.txt").write_text(
                    "dirty after commit",
                    encoding="utf-8",
                )
                self._git(agent, "add", "deps/child")
                self._git(agent, "commit", "-m", "update submodule")
                agent_submodule_head = self._git(
                    agent_submodule,
                    "rev-parse",
                    "HEAD",
                ).stdout.strip()
                agent_submodule_status = self._git(
                    agent_submodule,
                    "status",
                    "--porcelain=v1",
                ).stdout
                agent_status = self._git(
                    agent,
                    "status",
                    "--porcelain=v1",
                ).stdout

                workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    self._git(source_submodule, "rev-parse", "HEAD").stdout.strip(),
                    agent_submodule_head,
                )
                self.assertEqual(
                    self._git(
                        source_submodule,
                        "status",
                        "--porcelain=v1",
                    ).stdout,
                    agent_submodule_status,
                )
                self.assertEqual(
                    self._git(workspace, "status", "--porcelain=v1").stdout,
                    agent_status,
                )
            finally:
                cleanup_workspace_copy(workspace, agent)

            self.assertNotIn(
                str(agent.resolve()),
                self._git(workspace, "worktree", "list", "--porcelain").stdout,
            )
            self.assertNotIn(
                str(agent_submodule.resolve()),
                self._git(
                    source_submodule,
                    "worktree",
                    "list",
                    "--porcelain",
                ).stdout,
            )
            self.assertNotIn(
                str(agent_nested.resolve()),
                self._git(
                    source_nested,
                    "worktree",
                    "list",
                    "--porcelain",
                ).stdout,
            )

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_workspace_copy_holds_index_lock_while_syncing_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(workspace, {"tracked.txt": "base"})
            (workspace / "tracked.txt").write_text("dirty", encoding="utf-8")
            run_base = root / "runs"
            dst = run_base / "workspaces" / "agent_001"
            original_copy = workspace_core._copy_workspace_snapshot
            observed_lock = []

            def copy_with_lock_check(src: Path, destination: Path, **kwargs) -> None:
                destination_index = workspace_core._git_index_path(destination)
                self.assertIsNotNone(destination_index)
                assert destination_index is not None
                lock_path = destination_index.with_name(f"{destination_index.name}.lock")
                observed_lock.append(lock_path.is_file())
                self.assertIsNotNone(
                    workspace_core._owned_index_lock_file(lock_path)
                )
                original_copy(src, destination, **kwargs)

            with mock.patch.object(
                workspace_core,
                "_copy_workspace_snapshot",
                side_effect=copy_with_lock_check,
            ):
                copy_workspace(workspace, dst, run_base)
            try:
                self.assertEqual(observed_lock, [True])
                self.assertEqual((dst / "tracked.txt").read_text(encoding="utf-8"), "dirty")
            finally:
                cleanup_workspace_copy(workspace, dst)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_sync_moves_branch_and_preserves_index_and_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(
                workspace,
                {"tracked.txt": "base", "delete.txt": "base"},
            )

            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"
            copy_workspace(workspace, agent, run_base)
            try:
                (agent / "tracked.txt").write_text("committed", encoding="utf-8")
                (agent / "committed.txt").write_text("committed", encoding="utf-8")
                self._git(agent, "add", "-A")
                self._git(agent, "commit", "-m", "agent commit")
                self._git(agent, "update-index", "--split-index")

                (agent / "committed.txt").write_text("unstaged after commit", encoding="utf-8")
                (agent / "delete.txt").unlink()
                (agent / "staged.txt").write_text("staged after commit", encoding="utf-8")
                self._git(agent, "add", "staged.txt")
                agent_head = self._git(agent, "rev-parse", "HEAD").stdout.strip()
                agent_status = self._git(agent, "status", "--porcelain=v1").stdout

                workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    self._git(workspace, "rev-parse", "HEAD").stdout.strip(),
                    agent_head,
                )
                self.assertEqual(
                    self._git(workspace, "branch", "--show-current").stdout.strip(),
                    "main",
                )
                self.assertEqual(
                    self._git(workspace, "status", "--porcelain=v1").stdout,
                    agent_status,
                )
                self.assertEqual((workspace / "committed.txt").read_text(encoding="utf-8"), "unstaged after commit")
                self.assertFalse((workspace / "delete.txt").exists())

                workspace_core.sync_best_workspace_back(agent, workspace)
                self.assertEqual(
                    self._git(workspace, "status", "--porcelain=v1").stdout,
                    agent_status,
                )
            finally:
                cleanup_workspace_copy(workspace, agent)

            self.assertFalse(agent.exists())
            self.assertEqual(self._git(workspace, "rev-parse", "HEAD").stdout.strip(), agent_head)
            self._git(workspace, "cat-file", "-e", f"{agent_head}^{{commit}}")

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_sync_rejects_original_head_change_during_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(workspace, {"tracked.txt": "base"})

            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"
            copy_workspace(workspace, agent, run_base)
            try:
                (agent / "tracked.txt").write_text("agent", encoding="utf-8")
                self._git(agent, "add", ".")
                self._git(agent, "commit", "-m", "agent commit")

                (workspace / "original.txt").write_text("original", encoding="utf-8")
                self._git(workspace, "add", ".")
                self._git(workspace, "commit", "-m", "original commit")
                original_head = self._git(workspace, "rev-parse", "HEAD").stdout.strip()

                with self.assertRaisesRegex(RuntimeError, "original Git HEAD changed"):
                    workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    self._git(workspace, "rev-parse", "HEAD").stdout.strip(),
                    original_head,
                )
                self.assertEqual((workspace / "tracked.txt").read_text(encoding="utf-8"), "base")
                self.assertEqual((workspace / "original.txt").read_text(encoding="utf-8"), "original")
            finally:
                cleanup_workspace_copy(workspace, agent)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_sync_rejects_original_branch_change_during_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(workspace, {"tracked.txt": "base"})

            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"
            copy_workspace(workspace, agent, run_base)
            try:
                self._git(workspace, "switch", "-c", "other")

                with self.assertRaisesRegex(RuntimeError, "original Git branch changed"):
                    workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(self._git(workspace, "branch", "--show-current").stdout.strip(), "other")
            finally:
                cleanup_workspace_copy(workspace, agent)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_sync_recovers_commit_from_legacy_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            agent = root / "agent"
            self._init_git_workspace(workspace, {"tracked.txt": "base"})
            self._git(workspace, "worktree", "add", "--detach", str(agent), "HEAD")
            try:
                (agent / "tracked.txt").write_text("legacy agent", encoding="utf-8")
                self._git(agent, "add", ".")
                self._git(agent, "commit", "-m", "legacy agent commit")
                agent_head = self._git(agent, "rev-parse", "HEAD").stdout.strip()

                workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    self._git(workspace, "rev-parse", "HEAD").stdout.strip(),
                    agent_head,
                )
            finally:
                cleanup_workspace_copy(workspace, agent)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_sync_rejects_missing_base_state_after_original_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(workspace, {"tracked.txt": "base"})

            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"
            copy_workspace(workspace, agent, run_base)
            try:
                (agent / "tracked.txt").write_text("agent", encoding="utf-8")
                self._git(agent, "add", ".")
                self._git(agent, "commit", "-m", "agent commit")

                (workspace / "original.txt").write_text("original", encoding="utf-8")
                self._git(workspace, "add", ".")
                self._git(workspace, "commit", "-m", "original commit")
                original_head = self._git(workspace, "rev-parse", "HEAD").stdout.strip()

                marker = workspace_core._git_base_state_path(agent)
                self.assertIsNotNone(marker)
                assert marker is not None
                marker.unlink()

                with self.assertRaisesRegex(RuntimeError, "isolated Git metadata"):
                    workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    self._git(workspace, "rev-parse", "HEAD").stdout.strip(),
                    original_head,
                )
                self.assertEqual(
                    (workspace / "tracked.txt").read_text(encoding="utf-8"),
                    "base",
                )
                self.assertEqual(
                    (workspace / "original.txt").read_text(encoding="utf-8"),
                    "original",
                )
            finally:
                cleanup_workspace_copy(workspace, agent)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_sync_rejects_missing_base_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(workspace, {"tracked.txt": "base"})

            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"
            copy_workspace(workspace, agent, run_base)
            try:
                (agent / "tracked.txt").write_text("agent", encoding="utf-8")
                marker = workspace_core._git_base_state_path(agent)
                self.assertIsNotNone(marker)
                assert marker is not None
                marker.unlink()

                with self.assertRaisesRegex(RuntimeError, "isolated Git metadata"):
                    workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    (workspace / "tracked.txt").read_text(encoding="utf-8"),
                    "base",
                )
            finally:
                cleanup_workspace_copy(workspace, agent)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_sync_rejects_unrecognized_isolation_kind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(workspace, {"tracked.txt": "base"})

            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"
            copy_workspace(workspace, agent, run_base)
            try:
                (agent / "tracked.txt").write_text("agent", encoding="utf-8")
                marker = workspace_core._git_base_state_path(agent)
                self.assertIsNotNone(marker)
                assert marker is not None
                payload = json.loads(marker.read_text(encoding="utf-8"))
                payload["isolation"] = "unknown-isolation-kind"
                marker.write_text(json.dumps(payload), encoding="utf-8")

                with self.assertRaisesRegex(RuntimeError, "Git isolation"):
                    workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    (workspace / "tracked.txt").read_text(encoding="utf-8"),
                    "base",
                )
            finally:
                cleanup_workspace_copy(workspace, agent)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_sync_rejects_agent_workspace_without_git_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            self._init_git_workspace(workspace, {"tracked.txt": "base"})

            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"
            copy_workspace(workspace, agent, run_base)
            try:
                (agent / "tracked.txt").write_text("agent", encoding="utf-8")
                shutil.rmtree(agent / ".git")

                with self.assertRaisesRegex(RuntimeError, "no Git repository"):
                    workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    (workspace / "tracked.txt").read_text(encoding="utf-8"),
                    "base",
                )
            finally:
                cleanup_workspace_copy(workspace, agent)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_git_sync_uses_file_path_for_unborn_original_repository(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            self._git(workspace, "-c", "init.defaultBranch=main", "init")
            (workspace / "tracked.txt").write_text("base", encoding="utf-8")

            run_base = root / "runs"
            agent = run_base / "workspaces" / "agent_001"
            copy_workspace(workspace, agent, run_base)
            try:
                self.assertFalse((agent / ".git").exists())
                (agent / "tracked.txt").write_text("agent", encoding="utf-8")

                workspace_core.sync_best_workspace_back(agent, workspace)

                self.assertEqual(
                    (workspace / "tracked.txt").read_text(encoding="utf-8"),
                    "agent",
                )
                self.assertTrue((workspace / ".git").is_dir())
            finally:
                cleanup_workspace_copy(workspace, agent)

    @unittest.skipIf(shutil.which("git") is None, "git is not installed")
    def test_cleanup_workspace_copies_prunes_worktree_record_when_root_is_gone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            workspace = root / "workspace"
            workspaces_root = root / "runs" / "workspaces"
            dst = workspaces_root / "agent_001"
            workspace.mkdir()
            workspaces_root.mkdir(parents=True)
            subprocess.run(
                ["git", "-c", "init.defaultBranch=main", "init"],
                cwd=workspace,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=workspace, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=workspace, check=True)
            (workspace / "keep.txt").write_text("clean", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=workspace, check=True)
            subprocess.run(["git", "commit", "-m", "initial"], cwd=workspace, check=True, stdout=subprocess.PIPE)
            subprocess.run(
                ["git", "-C", str(workspace), "worktree", "add", "--detach", str(dst), "HEAD"],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            shutil.rmtree(workspaces_root)
            cleanup_workspace_copies(workspace, workspaces_root)

            result = subprocess.run(
                ["git", "-C", str(workspace), "worktree", "list", "--porcelain"],
                check=True,
                stdout=subprocess.PIPE,
                text=True,
            )
            self.assertNotIn(str(dst), result.stdout)

    def test_plain_workspace_copy_excludes_git_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            dst = root / "runs" / "workspaces" / "agent_001"
            workspace.mkdir()
            (workspace / ".git").mkdir()
            (workspace / ".git" / "config").write_text("private git data", encoding="utf-8")
            (workspace / "file.txt").write_text("content", encoding="utf-8")

            with mock.patch.object(workspace_core, "copy_workspace_with_isolated_git", return_value=False):
                copy_workspace(workspace, dst, root / "runs")

            self.assertEqual((dst / "file.txt").read_text(encoding="utf-8"), "content")
            self.assertFalse((dst / ".git").exists())

    def test_plain_workspace_copy_works_when_runs_dir_is_an_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_base = Path(tmp) / "runs"
            workspace = run_base / "workspace"
            destination = run_base / "run-001" / "workspaces" / "agent_001"
            workspace.mkdir(parents=True)
            (workspace / "file.txt").write_text("content", encoding="utf-8")

            with mock.patch.object(
                workspace_core,
                "copy_workspace_with_isolated_git",
                return_value=False,
            ):
                copy_workspace(workspace, destination, run_base)

            self.assertEqual(
                (destination / "file.txt").read_text(encoding="utf-8"),
                "content",
            )

    def test_cleanup_workspace_copy_raises_when_delete_leaves_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace_copy = root / "agent_001"
            workspace.mkdir()
            workspace_copy.mkdir()
            (workspace_copy / "file.txt").write_text("content", encoding="utf-8")

            with mock.patch.object(workspace_core.shutil, "rmtree", return_value=None):
                with self.assertRaises(OSError):
                    cleanup_workspace_copy(workspace, workspace_copy)


class RunStorageEstimateTests(unittest.TestCase):
    def test_workspace_estimate_matches_copy_exclusions_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "source.bin").write_bytes(b"x" * 8192)
            (workspace / ".codex_parallel_runs").mkdir()
            (workspace / ".codex_parallel_runs" / "old.bin").write_bytes(
                b"x" * (2 * 1024 * 1024)
            )
            external = root / "external.bin"
            external.write_bytes(b"x" * (2 * 1024 * 1024))
            (workspace / "linked.bin").symlink_to(external)

            with mock.patch.object(
                workspace_core,
                "git_workspace_toplevel",
                return_value=None,
            ):
                estimate = workspace_core.estimate_workspace_copy_bytes(workspace)

        self.assertGreaterEqual(estimate, 8192)
        self.assertLess(estimate, 1024 * 1024)

    def test_agent_metadata_estimate_includes_resume_rollout_and_reserve(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            codex_home = Path(tmp) / "codex-home"
            codex_home.mkdir()
            config = codex_home / "config.toml"
            state = codex_home / "state_5.sqlite"
            rollout = codex_home / "sessions" / "rollout-session-1.jsonl"
            config.write_bytes(b"c" * 1024)
            rollout.parent.mkdir()
            rollout.write_bytes(b"r" * 8192)
            with sqlite3.connect(state) as connection:
                connection.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT)")
                connection.execute("INSERT INTO threads VALUES (?,?)", ("session-1", str(rollout)))

            estimated = app_core.estimate_agent_metadata_bytes(
                codex_home,
                "session-1",
                runtime_reserve_bytes=123,
            )
            expected = 123 + app_core.scoped_database_bytes(state, "state", ("session-1",), (str(rollout),)) + sum(
                workspace_core.estimate_path_storage_bytes(path)
                for path in (config, rollout)
            )

        self.assertEqual(estimated, expected)

    def test_rollout_lookup_stops_after_another_sessions_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sessions = home / "sessions"
            sessions.mkdir()
            (sessions / "legacy.jsonl").touch()
            reader = mock.MagicMock()
            reader.__enter__.return_value = reader
            reader.readline.side_effect = [
                json.dumps({"type": "session_meta", "payload": {"id": "other"}}),
                AssertionError("Must not read another conversation's message bodies"),
            ]
            with mock.patch.object(Path, "open", return_value=reader):
                self.assertIsNone(app_core.find_rollout_path_for_session(home, "missing"))
            self.assertEqual(reader.readline.call_count, 1)

    def test_rollout_lookup_keeps_legacy_metadata_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sessions = home / "sessions"
            sessions.mkdir()
            rollout = sessions / "legacy.jsonl"
            rollout.write_text(
                "invalid line\n"
                + json.dumps({"type": "session_meta", "payload": {"id": "wanted"}})
                + "\n",
                encoding="utf-8",
            )
            self.assertEqual(app_core.find_rollout_path_for_session(home, "wanted"), rollout)

    def test_run_storage_estimate_multiplies_workspace_and_meta_per_agent(self) -> None:
        with mock.patch.object(
            app_core,
            "estimate_workspace_copy_bytes",
            return_value=100,
        ), mock.patch.object(
            app_core,
            "estimate_agent_metadata_bytes",
            return_value=50,
        ):
            estimate = app_core.estimate_run_storage(Path.cwd(), 3)

        self.assertEqual(estimate.workspace_bytes_per_agent, 100)
        self.assertEqual(estimate.workspace_copies_bytes, 300)
        self.assertEqual(estimate.metadata_bytes_per_agent, 50)
        self.assertEqual(estimate.metadata_bytes, 150)
        self.assertEqual(estimate.total_bytes, 450)

    def test_staged_storage_estimate_uses_resume_for_every_agent(self) -> None:
        with mock.patch.object(
            app_core,
            "estimate_workspace_copy_bytes",
            return_value=100,
        ), mock.patch.object(
            app_core,
            "estimate_agent_metadata_bytes",
            return_value=80,
        ) as estimate_metadata, mock.patch.object(
            app_core, "estimate_resume_source_bytes", return_value=100,
        ) as estimate_source:
            estimate = app_core.estimate_staged_run_storage(
                Path.cwd(),
                candidate_agents=3,
                synthesis_agents=2,
                resume_session_id="session-1",
            )

        self.assertEqual(estimate.num_agents, 5)
        self.assertEqual(estimate.workspace_copies_bytes, 500)
        self.assertEqual(estimate.metadata_bytes_per_agent, 180)
        self.assertEqual(estimate.shared_source_bytes, 100)
        self.assertEqual(estimate.metadata_bytes, 1000)
        self.assertEqual(estimate.total_bytes, 1500)
        estimate_metadata.assert_called_once()
        self.assertIsNone(estimate_metadata.call_args.args[1])
        estimate_source.assert_called_once()
        self.assertEqual(estimate_source.call_args.args[1], "session-1")


class RunRootTests(unittest.TestCase):
    def test_default_run_base_uses_home_on_the_system_filesystem(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            workspace = root / "projects" / "demo"
            home.mkdir()
            workspace.mkdir(parents=True)

            run_base = paths_core.choose_run_base(
                workspace,
                None,
                system_home=home,
            )

        self.assertEqual(
            run_base,
            home.resolve() / ".codex_parallel_runs",
        )

    def test_default_run_base_uses_external_filesystem_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            mount_root = root / "external-volume"
            workspace = mount_root / "projects" / "demo"
            home.mkdir()
            workspace.mkdir(parents=True)
            external_paths = {
                mount_root,
                workspace.parent,
                workspace,
            }

            def fake_device(path: Path) -> int:
                return 2 if path.resolve() in external_paths else 1

            with mock.patch.object(
                paths_core,
                "_path_device",
                side_effect=fake_device,
            ):
                run_base = paths_core.choose_run_base(
                    workspace,
                    None,
                    system_home=home,
                )

        self.assertEqual(
            run_base,
            mount_root / ".codex_parallel_runs",
        )

    def test_explicit_runs_dir_overrides_filesystem_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            explicit = root / "custom-runs"
            workspace.mkdir()

            with mock.patch.object(
                paths_core,
                "_path_device",
                side_effect=AssertionError("device lookup should not run"),
            ):
                run_base = paths_core.choose_run_base(
                    workspace,
                    str(explicit),
                )

        self.assertEqual(run_base, explicit.resolve())

    def test_explicit_runs_dir_may_be_workspace_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            explicit = Path(tmp) / "runs"
            workspace = explicit / "projects" / "demo"
            workspace.mkdir(parents=True)

            run_base = paths_core.choose_run_base(
                workspace,
                str(explicit),
            )

        self.assertEqual(run_base, explicit.resolve())

    def test_default_runs_dir_must_stay_outside_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()

            with self.assertRaisesRegex(
                SystemExit,
                "默认运行目录不能位于 workspace 内部",
            ):
                paths_core.choose_run_base(
                    workspace,
                    None,
                    system_home=workspace,
                )

    def test_create_unique_run_root_adds_suffix_on_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_base = Path(tmp)
            (run_base / "20260706_010203").mkdir()

            run_root = create_unique_run_root(run_base, timestamp="20260706_010203")

            self.assertEqual(run_root.name, "20260706_010203_001")
            self.assertTrue(run_root.is_dir())


class CommandBuildTests(unittest.TestCase):
    def test_codex_executable_finds_nested_desktop_bundle_without_shell_path(self) -> None:
        executable = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(codex_cli_core.shutil, "which", return_value=None), \
                unittest.mock.patch.object(Path, "is_file", autospec=True, side_effect=lambda path: path == executable), \
                unittest.mock.patch.object(codex_cli_core.os, "access", return_value=True):
            self.assertEqual(codex_cli_core.resolve_codex_executable(
                "codex", home=Path(tmp), search_path="/usr/bin:/bin"), str(executable))
            self.assertIn(str(executable.parent), codex_cli_core.codex_process_environment(
                str(executable), {"PATH": "/usr/bin:/bin"}, home=Path(tmp))["PATH"].split(os.pathsep))

    def test_codex_executable_falls_back_to_common_user_location(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            executable = home / ".local" / "bin" / "codex"
            executable.parent.mkdir(parents=True)
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o755)

            resolved = codex_cli_core.resolve_codex_executable(
                "codex",
                home=home,
                search_path="",
            )

            self.assertEqual(resolved, str(executable))

    def test_codex_executable_finds_version_manager_installation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            executable = home / ".nvm" / "versions" / "node" / "v22.0.0" / "bin" / "codex"
            executable.parent.mkdir(parents=True)
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o755)

            resolved = codex_cli_core.resolve_codex_executable(
                "codex",
                home=home,
                search_path="",
            )

            self.assertEqual(resolved, str(executable))

    def test_codex_environment_adds_executable_runtime_directory(self) -> None:
        environment = codex_cli_core.codex_process_environment(
            "/opt/homebrew/bin/codex",
            {"PATH": "/usr/bin:/bin"},
        )

        self.assertEqual(
            environment["PATH"].split(os.pathsep)[0],
            "/opt/homebrew/bin",
        )

    def test_model_uses_short_flag_when_only_short_flag_is_supported(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -m MODEL\n  --json\n",
            Path("final.md"),
            model="gpt-5",
        )

        self.assertTrue(caps["model"])
        self.assertIn("-m", cmd)
        self.assertNotIn("--model", cmd)

    def test_effort_uses_codex_config_override(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -c, --config <key=value>\n",
            Path("final.md"),
            effort="xhigh",
        )

        self.assertTrue(caps["effort"])
        self.assertIn("--config", cmd)
        self.assertIn('model_reasoning_effort="xhigh"', cmd)

    def test_fast_mode_uses_codex_service_tier_override(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -c, --config <key=value>\n",
            Path("final.md"),
            fast=True,
        )

        self.assertTrue(caps["fast"])
        self.assertIn("features.fast_mode=true", cmd)
        self.assertIn('service_tier="priority"', cmd)

    def test_no_fast_forces_the_standard_service_tier(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -c, --config <key=value>\n",
            Path("final.md"),
            fast=False,
        )

        self.assertTrue(caps["fast"])
        self.assertIn('service_tier="default"', cmd)
        self.assertNotIn("features.fast_mode=true", cmd)

    def test_unspecified_speed_explicitly_uses_standard_tier(self) -> None:
        cmd, _caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -c, --config <key=value>\n",
            Path("final.md"),
        )

        self.assertIn('service_tier="default"', cmd)
        self.assertNotIn("features.fast_mode=true", cmd)

    def test_speed_display_is_independent_of_inherited_service_tier(self) -> None:
        for inherited in (None, "fast", "priority", "flex", "ultrafast"):
            self.assertEqual(codex_cli_core.format_fast_mode(None, inherited), "STANDARD")
        self.assertEqual(codex_cli_core.format_fast_mode(True), "FAST")
        self.assertEqual(codex_cli_core.format_fast_mode("ultrafast"), "ULTRAFAST")

    def test_explicit_fast_mode_requires_codex_config_support(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "Fast 模式"):
            build_codex_command(
                "codex",
                "Usage: codex exec [OPTIONS]\n  --json\n",
                Path("final.md"),
                fast=True,
            )

    def test_isolated_agents_disable_codex_memories(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -c, --config <key=value>\n",
            Path("final.md"),
        )

        self.assertTrue(caps["memories_disabled"])
        self.assertIn("features.memories=false", cmd)

    def test_memory_disable_uses_disable_flag_without_config_support(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  --disable <FEATURE>\n",
            Path("final.md"),
        )

        self.assertTrue(caps["memories_disabled"])
        self.assertIn("--disable", cmd)
        self.assertIn("memories", cmd)

    def test_codex_config_uses_legal_multi_agent_wait_minimum(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -c, --config <key=value>\n",
            Path("final.md"),
        )

        self.assertTrue(caps["multi_agent_wait_timeout"])
        self.assertIn(
            "features.multi_agent_v2.min_wait_timeout_ms=10000",
            cmd,
        )

    def test_multi_agent_wait_override_requires_config_support(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  --json\n",
            Path("final.md"),
        )

        self.assertFalse(caps["multi_agent_wait_timeout"])
        self.assertFalse(any("min_wait_timeout_ms" in value for value in cmd))

    def test_resumed_sessions_hard_disable_stored_collaboration_mode(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -c, --config <key=value>\n",
            Path("final.md"),
            resume_session_id="019f3ae5-62ab-7203-a857-0a5f71a75fb9",
            subagents=False,
            subagents_limit=8,
        )

        self.assertTrue(caps["subagents"])
        self.assertIn("resume", cmd)
        self.assertIn("agents.enabled=false", cmd)
        self.assertIn("features.multi_agent=false", cmd)
        self.assertIn("features.multi_agent_v2.enabled=false", cmd)
        self.assertFalse(any("max_threads" in value for value in cmd))
        self.assertFalse(any("min_wait_timeout_ms" in value for value in cmd))

    def test_disabling_subagents_requires_codex_config_support(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "可靠禁用嵌套 Agent"):
            build_codex_command(
                "codex",
                "Usage: codex exec [OPTIONS]\n  --disable <FEATURE>\n",
                Path("final.md"),
                subagents=False,
            )

    def test_subagents_force_v2_over_a_resumed_disabled_mode(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -c, --config <key=value>\n",
            Path("final.md"),
            resume_session_id="019f3ae5-62ab-7203-a857-0a5f71a75fb9",
            subagents=True,
            subagents_limit=8,
        )

        self.assertTrue(caps["subagents_limit"])
        self.assertIn("agents.enabled=true", cmd)
        self.assertIn("features.multi_agent=true", cmd)
        self.assertIn("features.multi_agent_v2.enabled=true", cmd)
        self.assertIn("agents.max_threads=8", cmd)
        self.assertIn(
            "features.multi_agent_v2.max_concurrent_threads_per_session=9",
            cmd,
        )
        self.assertIn(
            "features.multi_agent_v2.min_wait_timeout_ms=10000",
            cmd,
        )

    def test_enabling_subagents_requires_codex_config_support(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "Agent 数量限制"):
            build_codex_command(
                "codex",
                "Usage: codex exec [OPTIONS]\n  --enable <FEATURE>\n",
                Path("final.md"),
                subagents=True,
                subagents_limit=8,
            )

    def test_developer_instructions_use_a_toml_config_override(self) -> None:
        instructions = "Review every candidate.\n保留原始用户消息。"
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  -c, --config <key=value>\n",
            Path("final.md"),
            developer_instructions=instructions,
        )

        override = next(
            value for value in cmd if value.startswith("developer_instructions=")
        )
        self.assertTrue(caps["config"])
        self.assertTrue(caps["developer_instructions"])
        self.assertEqual(json.loads(override.split("=", 1)[1]), instructions)

    def test_developer_instructions_require_config_support(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "developer instructions"):
            build_codex_command(
                "codex",
                "Usage: codex exec [OPTIONS]\n",
                Path("final.md"),
                developer_instructions="Review every candidate.",
            )

    def test_codex_config_read_resolves_effective_developer_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_home = root / "codex-home"
            workspace = root / "workspace"
            codex_home.mkdir()
            workspace.mkdir()
            process = make_config_read_process("Project guidance.\n")

            with mock.patch.object(
                codex_cli_core.subprocess,
                "Popen",
                return_value=process,
            ) as popen:
                existing = (
                    codex_cli_core.read_effective_codex_developer_instructions(
                        "codex-custom",
                        codex_home,
                        workspace,
                    )
                )
                merged = codex_cli_core.merge_codex_developer_instructions(
                    existing,
                    "Review every candidate.",
                )

        self.assertEqual(existing, "Project guidance.\n")
        self.assertEqual(
            merged,
            "Project guidance.\n\n\nReview every candidate.",
        )
        popen.assert_called_once()
        self.assertEqual(
            popen.call_args.args[0],
            ["codex-custom", "app-server", "--stdio"],
        )
        self.assertEqual(popen.call_args.kwargs["cwd"], str(workspace.resolve()))
        self.assertEqual(
            popen.call_args.kwargs["env"]["CODEX_HOME"],
            str(codex_home.resolve()),
        )
        requests = [
            json.loads(call.args[0])
            for call in process.stdin.write.call_args_list
        ]
        self.assertEqual(
            [request["method"] for request in requests],
            ["initialize", "initialized", "config/read"],
        )
        self.assertEqual(
            requests[-1]["params"],
            {"includeLayers": False, "cwd": str(workspace.resolve())},
        )
        process.stdin.close.assert_called_once()
        process.terminate.assert_called_once()

    def test_workspace_guard_preserves_each_workspaces_effective_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_home = root / "codex-home"
            first_workspace = root / "workspaces" / "agent_001"
            second_workspace = root / "workspaces" / "agent_002"
            codex_home.mkdir()
            first_workspace.mkdir(parents=True)
            second_workspace.mkdir(parents=True)
            resolver = app_core._AgentDeveloperInstructionResolver()

            with mock.patch.object(
                app_core,
                "read_effective_codex_developer_instructions",
                side_effect=["Project guidance.", "Other workspace guidance."],
            ) as read_instructions:
                first = resolver.for_workspace(
                    codex_bin="codex",
                    codex_home=codex_home,
                    agent_workspace=first_workspace,
                    run_root=root,
                    agent_idx=1,
                )
                second = resolver.for_workspace(
                    codex_bin="codex",
                    codex_home=codex_home,
                    agent_workspace=second_workspace,
                    run_root=root,
                    agent_idx=2,
                    additional_instructions="Review the candidate results.",
                )

        self.assertEqual(read_instructions.call_count, 2)
        self.assertTrue(first.startswith("Project guidance.\n\n"))
        self.assertTrue(second.startswith("Other workspace guidance.\n\n"))
        self.assertNotIn("Project guidance.", second)
        self.assertIn(str(first_workspace.resolve()), first)
        self.assertNotIn(str(second_workspace.resolve()), first)
        self.assertLess(
            second.index("Review the candidate results."),
            second.index("PCR custom tool lifecycle requirement:"),
        )
        self.assertLess(
            second.index("PCR custom tool lifecycle requirement:"),
            second.index("PCR workspace isolation requirement:"),
        )
        self.assertIn("bounded calls that return once", second)
        self.assertIn(str(second_workspace.resolve()), second)
        self.assertIn("Never modify any other local workspace", second)
        self.assertIn("but they are read-only.", second)
        self.assertIn("PCR remote environment access:", second)
        self.assertIn(json.dumps({"run": root.name, "agent": 1}), first)
        self.assertNotIn(json.dumps({"run": root.name, "agent": 2}), first)
        self.assertIn(json.dumps({"run": root.name, "agent": 2}), second)
        self.assertNotIn(".pcr/", first)

    def test_legacy_config_failure_never_drops_existing_guidance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_home = root / "codex-home"
            first_workspace = root / "workspaces" / "agent_001"
            codex_home.mkdir()
            first_workspace.mkdir(parents=True)
            resolver = app_core._AgentDeveloperInstructionResolver()

            with mock.patch.object(
                app_core,
                "read_effective_codex_developer_instructions",
                side_effect=RuntimeError("config/read unavailable"),
            ) as read_instructions:
                with self.assertRaisesRegex(RuntimeError, "config/read unavailable"):
                    resolver.for_workspace(
                        codex_bin="codex",
                        codex_home=codex_home,
                        agent_workspace=first_workspace,
                        run_root=root,
                        agent_idx=1,
                    )

        read_instructions.assert_called_once()

    def test_synthesis_does_not_discard_existing_instructions_on_read_failure(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_home = root / "codex-home"
            workspace = root / "workspaces" / "agent_001"
            codex_home.mkdir()
            workspace.mkdir(parents=True)
            resolver = app_core._AgentDeveloperInstructionResolver()

            with mock.patch.object(
                app_core,
                "read_effective_codex_developer_instructions",
                side_effect=RuntimeError("config/read unavailable"),
            ), self.assertRaisesRegex(RuntimeError, "config/read unavailable"):
                resolver.for_workspace(
                    codex_bin="codex",
                    codex_home=codex_home,
                    agent_workspace=workspace,
                    run_root=root,
                    agent_idx=1,
                    additional_instructions="Review every candidate.",
                )

    def test_agent_environment_removes_source_workspace_hints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_workspace = root / "workspaces" / "agent_001"
            codex_home = root / "meta" / "agent_001" / "codex_home"
            source_workspace = root / "source"
            with mock.patch.dict(
                os.environ,
                {
                    "PWD": str(source_workspace),
                    "OLDPWD": str(source_workspace),
                    "INIT_CWD": str(source_workspace),
                    "VSCODE_CWD": str(source_workspace),
                    "GIT_DIR": str(source_workspace / ".git"),
                    "GIT_WORK_TREE": str(source_workspace),
                    "GIT_INDEX_FILE": str(source_workspace / ".git" / "index"),
                    "GIT_COMMON_DIR": str(source_workspace / ".git"),
                    "GIT_OBJECT_DIRECTORY": str(
                        source_workspace / ".git" / "objects"
                    ),
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(
                        source_workspace / ".git" / "objects-alt"
                    ),
                    "GIT_PREFIX": "nested/",
                    "PCR_STATE_DB_PATH": str(source_workspace / "live.db"),
                    "PCR_STATE_DB_DIR": str(source_workspace / "state"),
                    "PRESERVED": "yes",
                },
                clear=True,
            ):
                env = app_core.agent_process_environment(
                    agent_workspace,
                    codex_home,
                )

        self.assertEqual(env["PWD"], str(agent_workspace.resolve()))
        self.assertEqual(env["CODEX_HOME"], str(codex_home.resolve()))
        self.assertEqual(env["PRESERVED"], "yes")
        self.assertNotIn("PCR_STATE_DB_PATH", env)
        for key in app_core.AGENT_ENV_PATH_KEYS_TO_CLEAR:
            self.assertNotIn(key, env)

    def test_codex_config_read_accepts_no_existing_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_home = root / "codex-home"
            workspace = root / "workspace"
            codex_home.mkdir()
            workspace.mkdir()
            process = make_config_read_process(None)

            with mock.patch.object(
                codex_cli_core.subprocess,
                "Popen",
                return_value=process,
            ):
                existing = (
                    codex_cli_core.read_effective_codex_developer_instructions(
                        "codex",
                        codex_home,
                        workspace,
                    )
                )
                merged = codex_cli_core.merge_codex_developer_instructions(
                    existing,
                    "Review every candidate.",
                )

        self.assertIsNone(existing)
        self.assertEqual(merged, "Review every candidate.")

    def test_codex_config_read_failure_is_explicit_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_home = root / "codex-home"
            workspace = root / "workspace"
            codex_home.mkdir()
            workspace.mkdir()
            process = make_config_read_process(
                config_error={"code": -32601, "message": "Method not found"}
            )

            with mock.patch.object(
                codex_cli_core.subprocess,
                "Popen",
                return_value=process,
            ), self.assertRaisesRegex(RuntimeError, "config/read"):
                codex_cli_core.read_effective_codex_developer_instructions(
                    "codex",
                    codex_home,
                    workspace,
                )
        process.stdin.close.assert_called_once()
        process.terminate.assert_called_once()

    def test_codex_config_read_rejects_malformed_json_and_invalid_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_home = root / "codex-home"
            workspace = root / "workspace"
            codex_home.mkdir()
            workspace.mkdir()
            for process, message in (
                (make_config_read_process(malformed=True), "malformed JSON"),
                (make_config_read_process(["not", "text"]), "non-string"),
            ):
                with self.subTest(message=message), mock.patch.object(
                    codex_cli_core.subprocess,
                    "Popen",
                    return_value=process,
                ), self.assertRaisesRegex(RuntimeError, message):
                    codex_cli_core.read_effective_codex_developer_instructions(
                        "codex",
                        codex_home,
                        workspace,
                    )

    def test_resume_command_uses_exec_resume_session_id_and_stdin_prompt(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec resume [OPTIONS] [SESSION_ID] [PROMPT]\n  --json\n  -m, --model <MODEL>\n  -o, --output-last-message <FILE>\n",
            Path("final.md"),
            model="gpt-5",
            resume_session_id="019f-test-session",
        )

        self.assertTrue(caps["resume"])
        self.assertEqual(cmd[:3], ["codex", "exec", "resume"])
        self.assertIn("--json", cmd)
        self.assertIn("--output-last-message", cmd)
        self.assertEqual(cmd[-2:], ["019f-test-session", "-"])

    def test_long_flag_detection_does_not_match_substrings(self) -> None:
        cmd, caps = build_codex_command(
            "codex",
            "Usage: codex exec [OPTIONS]\n  --json\n  --model-provider <PROVIDER>\n",
            Path("final.md"),
        )

        self.assertFalse(caps["model"])
        self.assertNotIn("--model", cmd)


class ArgParseTests(unittest.TestCase):
    def test_version_flag_reports_the_installed_distribution(self) -> None:
        output = io.StringIO()
        with (
            mock.patch.object(
                app_core,
                "distribution_version",
                return_value="9.8.7",
            ),
            mock.patch("sys.stdout", output),
            self.assertRaises(SystemExit) as raised,
        ):
            parse_args(["--version"])

        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(output.getvalue().strip(), "pcr 9.8.7")

    def test_default_agent_counts_are_four_candidates_and_two_synthesis(self) -> None:
        args = parse_args(["fix tests"])

        self.assertEqual(args.num_agents, 4)
        self.assertEqual(args.synthesis_agents, 2)

    def test_follow_up_delay_is_a_non_negative_tui_setting(self) -> None:
        defaults = parse_args(["fix tests"])
        configured = parse_args(
            ["fix tests", "--follow-up-delay", "15"]
        )
        immediate = parse_args(
            ["fix tests", "--follow-up-delay", "0"]
        )

        app_core.validate_args(defaults)
        app_core.validate_args(configured)
        app_core.validate_args(immediate)

        self.assertEqual(defaults.follow_up_delay, 60)
        self.assertEqual(configured.follow_up_delay, 15)
        self.assertEqual(immediate.follow_up_delay, 0)

    def test_negative_follow_up_delay_is_rejected(self) -> None:
        args = parse_args(["fix tests", "--follow-up-delay", "-1"])

        with self.assertRaisesRegex(SystemExit, "follow-up-delay"):
            app_core.validate_args(args)

    def test_subagents_are_opt_in_with_a_configurable_limit(self) -> None:
        defaults = parse_args(["fix tests"])
        enabled = parse_args(
            ["fix tests", "--subagents", "--subagents-limit", "12"]
        )

        app_core.validate_args(defaults)
        app_core.validate_args(enabled)

        self.assertFalse(defaults.subagents)
        self.assertEqual(defaults.subagents_limit, 8)
        self.assertTrue(enabled.subagents)
        self.assertEqual(enabled.subagents_limit, 12)

    def test_non_positive_subagents_limit_is_rejected(self) -> None:
        args = parse_args(["fix tests", "--subagents-limit", "0"])

        with self.assertRaisesRegex(SystemExit, "subagents-limit"):
            app_core.validate_args(args)

    def test_effort_option_is_available_to_cli_runs(self) -> None:
        args = parse_args(["fix tests", "--effort", "xhigh"])

        self.assertEqual(args.effort, "xhigh")

    def test_standard_is_the_default_cli_speed(self) -> None:
        automatic = parse_args(["fix tests"])
        fast = parse_args(["fix tests", "--fast"])
        standard = parse_args(["fix tests", "--no-fast"])

        self.assertFalse(automatic.fast)
        self.assertTrue(fast.fast)
        self.assertFalse(standard.fast)

    def test_synthesis_agents_are_configurable(self) -> None:
        args = parse_args(["fix tests", "--synthesis-agents", "3"])

        app_core.validate_args(args)

        self.assertEqual(args.synthesis_agents, 3)

    def test_synthesis_codex_settings_are_independent_cli_overrides(self) -> None:
        defaults = parse_args(["fix tests"])
        configured = parse_args(
            [
                "fix tests",
                "--synthesis-model",
                "review-model",
                "--synthesis-effort",
                "high",
                "--no-synthesis-fast",
            ]
        )
        automatic = parse_args(
            [
                "fix tests",
                "--synthesis-model",
                "default",
                "--synthesis-effort",
                "auto",
            ]
        )
        fast = parse_args(["fix tests", "--synthesis-fast"])
        standard = parse_args(["fix tests", "--no-synthesis-fast"])

        self.assertIsNone(defaults.synthesis_model)
        self.assertIsNone(defaults.synthesis_effort)
        self.assertFalse(defaults.synthesis_fast)
        self.assertEqual(configured.synthesis_model, "review-model")
        self.assertEqual(configured.synthesis_effort, "high")
        self.assertFalse(configured.synthesis_fast)
        self.assertIsNone(automatic.synthesis_model)
        self.assertIsNone(automatic.synthesis_effort)
        self.assertFalse(automatic.synthesis_fast)
        self.assertTrue(fast.synthesis_fast)
        self.assertFalse(standard.synthesis_fast)

    def test_negative_synthesis_agent_count_is_rejected(self) -> None:
        args = parse_args(["fix tests", "--synthesis-agents", "-1"])

        with self.assertRaisesRegex(SystemExit, "synthesis-agents"):
            app_core.validate_args(args)

    def test_recommend_by_replaces_best_by_without_an_alias(self) -> None:
        args = parse_args(["fix tests", "--recommend-by", "duration"])

        self.assertEqual(args.recommend_by, "duration")
        with mock.patch.object(sys, "stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                parse_args(["fix tests", "--best-by", "duration"])


class SynthesisTests(unittest.TestCase):
    def test_synthesis_execution_args_override_only_synthesis_agents(self) -> None:
        args = parse_args(
            [
                "prompt",
                "--model",
                "candidate-model",
                "--effort",
                "high",
                "--fast",
                "--synthesis-model",
                "review-model",
                "--synthesis-effort",
                "low",
                "--no-synthesis-fast",
            ]
        )

        candidate = app_core.agent_role_execution_args(args, "candidate")
        synthesis = app_core.agent_role_execution_args(args, "synthesis")

        self.assertIs(candidate, args)
        self.assertEqual(candidate.model, "candidate-model")
        self.assertEqual(candidate.effort, "high")
        self.assertTrue(candidate.fast)
        self.assertIsNot(synthesis, args)
        self.assertEqual(synthesis.model, "review-model")
        self.assertEqual(synthesis.effort, "low")
        self.assertFalse(synthesis.fast)

    def test_synthesis_execution_args_use_independent_defaults(self) -> None:
        args = parse_args(
            [
                "prompt",
                "--model",
                "candidate-model",
                "--effort",
                "high",
                "--no-fast",
            ]
        )

        synthesis = app_core.agent_role_execution_args(args, "synthesis")

        self.assertIsNone(synthesis.model)
        self.assertIsNone(synthesis.effort)
        self.assertFalse(synthesis.fast)

    def test_live_synthesis_configuration_locks_the_latest_settings(self) -> None:
        coordinator = app_core.LiveSynthesisConfigCoordinator(
            1,
            "initial-model",
            "medium",
            True,
        )

        self.assertTrue(
            coordinator.update(3, "review-model", "low", False)
        )
        configuration = coordinator.close_and_snapshot()

        self.assertEqual(configuration.agents, 3)
        self.assertEqual(configuration.model, "review-model")
        self.assertEqual(configuration.effort, "low")
        self.assertFalse(configuration.fast)
        self.assertFalse(coordinator.active)
        self.assertFalse(coordinator.update(4, "late-model", "high", True))
        self.assertEqual(coordinator.close_and_snapshot(), configuration)

    def test_synthesis_indices_skip_live_candidate_slots(self) -> None:
        results = [
            AgentResult(
                **make_agent_result_data(idx, Path(f"/tmp/candidate-{idx}"))
            )
            for idx in (1, 2, 5, 6)
        ]

        self.assertEqual(
            app_core._allocate_synthesis_agent_indices(results, 2, 4),
            [3, 4, 7, 8],
        )

    def test_recommendation_prefers_synthesis_then_falls_back_to_candidates(self) -> None:
        candidate = AgentResult(
            **make_agent_result_data(
                1,
                Path("/tmp/candidate"),
                reasoning_tokens=1000,
            )
        )
        synthesis = AgentResult(
            **make_agent_result_data(
                2,
                Path("/tmp/synthesis"),
                reasoning_tokens=10,
                role="synthesis",
            )
        )

        recommended = app_core.select_best_result(
            [candidate, synthesis],
            "reasoning_tokens",
        )
        fallback = app_core.select_best_result(
            [
                candidate,
                AgentResult(
                    **make_agent_result_data(
                        2,
                        Path("/tmp/failed-synthesis"),
                        status="failed",
                        role="synthesis",
                    )
                ),
            ],
            "reasoning_tokens",
        )

        self.assertEqual(recommended.idx, 2)
        self.assertEqual(fallback.idx, 1)

    def test_synthesis_context_references_every_successful_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp)
            sources = [
                AgentResult(
                    **make_agent_result_data(idx, run_root / f"agent-{idx}")
                )
                for idx in (2, 1)
            ]

            context_path, instructions = app_core.create_synthesis_context(
                run_root,
                "Fix the failing tests.",
                sources,
            )

            context = context_path.read_text(encoding="utf-8")
            self.assertLess(context.index("AGENT-001"), context.index("AGENT-002"))
            self.assertIn("Fix the failing tests.", context)
            self.assertIn(str(sources[0].workspace_dir), context)
            self.assertIn(str(context_path), instructions)
            self.assertIn("read-only references", instructions)
            self.assertEqual(
                (run_root / "synthesis_instructions.txt").read_text(
                    encoding="utf-8"
                ),
                instructions,
            )
            self.assertFalse((run_root / "synthesis_prompt.txt").exists())

    def test_synthesis_result_refresh_does_not_replace_recorded_user_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp)
            workspace = run_root / "workspace"
            workspace.mkdir()
            (run_root / "prompt.txt").write_text(
                "original user request",
                encoding="utf-8",
            )
            result = AgentResult(
                **make_agent_result_data(
                    2,
                    run_root / "agent-2",
                    role="synthesis",
                )
            )

            app_core.refresh_run_result_files(
                run_root,
                workspace,
                "unexpected replacement",
                [result],
                "reasoning_tokens",
            )

            self.assertEqual(
                (run_root / "prompt.txt").read_text(encoding="utf-8"),
                "original user request",
            )

    def test_synthesis_refresh_replaces_source_snapshot_and_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp)
            workspace = run_root / "workspace"
            workspace.mkdir()
            candidate_one = AgentResult(
                **make_agent_result_data(1, run_root / "candidate-1")
            )
            stale_synthesis = AgentResult(
                **make_agent_result_data(
                    2,
                    run_root / "synthesis-2",
                    role="synthesis",
                    reasoning_tokens=100,
                )
            )
            app_core.write_run_files(
                run_root=run_root,
                workspace=workspace,
                prompt="original request",
                results=[candidate_one, stale_synthesis],
                best=stale_synthesis,
                recommend_by="reasoning_tokens",
                synced=False,
                workspaces_deleted=False,
                synthesis_info={
                    "requested_agents": 1,
                    "source_agents": [1],
                    "status": "completed",
                },
            )
            candidate_three = AgentResult(
                **make_agent_result_data(3, run_root / "candidate-3")
            )
            refreshed_synthesis = AgentResult(
                **make_agent_result_data(
                    2,
                    run_root / "synthesis-2",
                    role="synthesis",
                    reasoning_tokens=200,
                )
            )

            app_core.refresh_run_result_files(
                run_root,
                workspace,
                "original request",
                [candidate_three],
                "reasoning_tokens",
                recommendation_excluded_indices={2},
            )
            app_core.refresh_run_result_files(
                run_root,
                workspace,
                "original request",
                [refreshed_synthesis],
                "reasoning_tokens",
                synthesis_source_agents=[1, 3],
            )

            summary = json.loads(
                (run_root / "summary.json").read_text(encoding="utf-8")
            )

        self.assertEqual(summary["synthesis"]["source_agents"], [1, 3])
        self.assertEqual(summary["synthesis"]["launched_agents"], [2])
        self.assertEqual(summary["synthesis"]["successful_agents"], [2])
        self.assertEqual(summary["best_agent"], "agent_002")
        self.assertEqual(
            {result["idx"] for result in summary["results"]},
            {1, 2, 3},
        )

    def test_targeted_synthesis_retry_keeps_other_synthesis_results_eligible(self) -> None:
        from tests.test_in_place_agent_recovery import InPlaceRecoveryTests

        with tempfile.TemporaryDirectory() as tmp:
            retained = InPlaceRecoveryTests().fixture(Path(tmp).resolve())
            root = Path(retained.run_root)
            workspace = Path(retained.workspace)
            for name in ("command.json", "status.json"):
                path = root / "meta/agent_002" / name
                value = json.loads(path.read_text())
                value["role"] = "synthesis"
                path.write_text(json.dumps(value))
            candidate = AgentResult(
                **make_agent_result_data(1, root / "candidate-1")
            )
            synthesis_two = AgentResult(
                **make_agent_result_data(
                    2,
                    root / "synthesis-2",
                    role="synthesis",
                )
            )
            synthesis_three = AgentResult(
                **make_agent_result_data(
                    3,
                    root / "synthesis-3",
                    role="synthesis",
                )
            )
            args = parse_args(["review", "--synthesis-agents", "2"])

            with mock.patch.object(
                app_core,
                "run_additional_agents",
                return_value=[synthesis_two],
            ) as run_additional:
                app_core.run_synthesis_refresh(
                    args=args,
                    prompt=retained.prompt,
                    run_root=root,
                    workspace=workspace,
                    recorded_results=[candidate, synthesis_two, synthesis_three],
                    synthesis_indices=[2],
                    retry_synthesis_indices={2},
                    recommendation_excluded_indices={9},
                )

            kwargs = run_additional.call_args.kwargs
            self.assertEqual(kwargs["recommendation_excluded_indices"], {9})
            self.assertEqual(kwargs["synthesis_requested_agents"], 2)
            self.assertEqual(set(kwargs["retained_execution_fingerprints"]), {2})


class ReasoningEffortTests(unittest.TestCase):
    def test_known_model_does_not_offer_an_incompatible_saved_effort(self) -> None:
        registry = CodexModelRegistry(
            models={
                "gpt-narrow": CodexModelInfo(
                    slug="gpt-narrow",
                    default_effort="medium",
                    supported_efforts=("low", "medium", "high"),
                )
            }
        )

        values = [
            value
            for _label, value in registry.effort_options("gpt-narrow", "ultra")
        ]

        self.assertNotIn("ultra", values)

    def test_unknown_model_keeps_a_custom_saved_effort_visible(self) -> None:
        registry = CodexModelRegistry(models={})

        values = [
            value
            for _label, value in registry.effort_options("custom-model", "custom")
        ]

        self.assertIn("custom", values)

    def test_auto_effort_falls_back_to_model_default_when_config_is_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.toml").write_text(
                'model = "gpt-wide"\nmodel_reasoning_effort = "max"\n',
                encoding="utf-8",
            )
            (root / "models_cache.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "gpt-narrow",
                                "default_reasoning_level": "medium",
                                "supported_reasoning_levels": [
                                    {"effort": "low"},
                                    {"effort": "medium"},
                                    {"effort": "high"},
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            resolved = app_core.resolve_codex_reasoning_effort(
                "gpt-narrow",
                None,
                root,
            )

            self.assertEqual(resolved, "medium")
            with self.assertRaisesRegex(SystemExit, "not supported"):
                app_core.resolve_codex_reasoning_effort("gpt-narrow", "max", root)


class RunOnceCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        transport = mock.patch.dict(os.environ, {"PCR_CODEX_TRANSPORT": "exec"})
        transport.start()
        self.addCleanup(transport.stop)
        model_cache = mock.patch.object(app_core.CodexModelCacheManager, "populate", return_value=False)
        model_cache.start()
        self.addCleanup(model_cache.stop)

    def test_run_once_cleans_partial_workspace_when_copy_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            runs = root / "runs"
            workspace.mkdir()
            (workspace / "file.txt").write_text("content", encoding="utf-8")
            args = parse_args(["prompt", "--workspace", str(workspace), "--runs-dir", str(runs), "-n", "1"])

            def fail_copy(_workspace: Path, dst: Path, run_base: Path) -> None:
                dst.mkdir(parents=True)
                (dst / "partial.txt").write_text("partial", encoding="utf-8")
                raise RuntimeError("copy failed")

            with mock.patch.object(app_core, "read_codex_exec_help", return_value="Usage: codex exec [OPTIONS] [PROMPT]\n  --json\n"):
                with mock.patch.object(app_core, "copy_workspace", side_effect=fail_copy):
                    returncode = app_core.run_once(args, "prompt", progress_callback=lambda _payload: None, print_output=False)

            self.assertEqual(returncode, 2)
            self.assertFalse(any(path.exists() for path in runs.glob("*/workspaces")))
            summary = json.loads(next(runs.glob("*/summary.json")).read_text(encoding="utf-8"))
            self.assertEqual(summary["results"][0]["status"], "error")
            self.assertIn("copy failed", summary["results"][0]["error"])

    def test_run_once_sync_failure_still_cleans_and_writes_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            runs = root / "runs"
            codex_home = root / "codex-home"
            workspace.mkdir()
            codex_home.mkdir()
            (workspace / "file.txt").write_text("content", encoding="utf-8")
            args = parse_args(
                [
                    "prompt",
                    "--recommend-by", "reasoning_tokens",
                    "--workspace",
                    str(workspace),
                    "--runs-dir",
                    str(runs),
                    "-n",
                    "1",
                ]
            )
            args.cancel_event = threading.Event()
            events: list[dict[str, object]] = []
            cleanup_copies = app_core.cleanup_workspace_copies
            cleanup_homes = app_core.remove_agent_codex_homes

            with mock.patch.object(
                app_core,
                "get_codex_home",
                return_value=codex_home,
            ), mock.patch.object(
                app_core,
                "resolve_resume_session",
                return_value=None,
            ), mock.patch.object(
                app_core,
                "read_codex_exec_help",
                return_value="Usage: codex exec\n  --json",
            ), mock.patch.object(
                app_core,
                "read_effective_codex_developer_instructions",
                return_value=None,
            ), mock.patch.object(
                app_core,
                "build_codex_command",
                return_value=([sys.executable, "-c", "pass"], {}),
            ), mock.patch.object(
                app_core,
                "sync_best_workspace_back",
                side_effect=RuntimeError("sync failed"),
            ), mock.patch.object(
                app_core,
                "cleanup_workspace_copies",
                wraps=cleanup_copies,
            ) as cleanup_workspaces_mock, mock.patch.object(
                app_core,
                "remove_agent_codex_homes",
                wraps=cleanup_homes,
            ) as cleanup_homes_mock:
                with self.assertRaisesRegex(RuntimeError, "sync failed"):
                    app_core.run_once(
                        args,
                        "prompt",
                        progress_callback=events.append,
                        print_output=False,
                    )

            run_root = next(runs.iterdir())
            summary = json.loads(
                (run_root / "summary.json").read_text(encoding="utf-8")
            )
            cleanup_workspaces_mock.assert_called_once()
            cleanup_homes_mock.assert_called_once()
            self.assertFalse((run_root / "workspaces").exists())
            self.assertEqual(summary["finalization_error"], "sync failed")
            self.assertEqual(
                summary["finalization_errors"],
                [{"stage": "workspace sync", "message": "sync failed"}],
            )
            self.assertEqual(summary["workspaces_deleted"], True)
            self.assertEqual(events[-1]["type"], "run_failed")
            self.assertIn("sync failed", str(events[-1]["message"]))

    def test_run_once_launches_synthesis_agents_after_candidates_finish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            runs = root / "runs"
            codex_home = root / "codex-home"
            workspace.mkdir()
            codex_home.mkdir()
            (workspace / "base.txt").write_text("baseline", encoding="utf-8")
            args = parse_args(
                [
                    "prompt",
                    "--recommend-by", "reasoning_tokens",
                    "--workspace",
                    str(workspace),
                    "--runs-dir",
                    str(runs),
                    "-n",
                    "2",
                    "--synthesis-agents",
                    "1",
                    "--model",
                    "candidate-model",
                    "--effort",
                    "high",
                    "--fast",
                    "--synthesis-model",
                    "initial-synthesis-model",
                    "--synthesis-effort",
                    "medium",
                    "--synthesis-fast",
                    "--resume-session-id",
                    "session-base",
                    "--no-sync-back",
                    "--keep-workspaces",
                ]
            )
            args.cancel_event = threading.Event()
            synthesis_config = app_core.LiveSynthesisConfigCoordinator.from_args(
                args
            )
            args.live_synthesis_config_coordinator = synthesis_config
            command = [
                sys.executable,
                "-c",
                (
                    "from pathlib import Path; import sys; "
                    "Path('received_prompt.txt').write_text(sys.stdin.read(), encoding='utf-8')"
                ),
            ]
            events: list[dict[str, object]] = []
            prepared_session_ids: list[str | None] = []
            build_calls: list[dict[str, object]] = []

            def copy_tree(source: Path, destination: Path, **_kwargs: object) -> None:
                shutil.copytree(source, destination)

            def prepare_home(
                _source: Path,
                destination: Path,
                _workspace: Path,
                session_id: str | None,
                **_kwargs: object,
            ) -> None:
                destination.mkdir(parents=True, exist_ok=True)
                prepared_session_ids.append(session_id)

            def build_command(
                *_args: object,
                **kwargs: object,
            ) -> tuple[list[str], dict[str, bool]]:
                build_calls.append(dict(kwargs))
                return command, {}

            resume_session = app_core.ResumeSession(
                session_id="session-base",
                title="previous conversation",
                cwd=str(workspace),
                updated_at=1,
            )

            def record_event(payload: dict[str, object]) -> None:
                events.append(payload)
                if (
                    payload.get("type") == "agent_finished"
                    and payload.get("role") == "candidate"
                    and synthesis_config.active
                ):
                    synthesis_config.update(
                        2,
                        "synthesis-model",
                        "low",
                        False,
                    )

            with mock.patch.object(
                app_core,
                "get_codex_home",
                return_value=codex_home,
            ), mock.patch.object(
                app_core,
                "resolve_resume_session",
                return_value=resume_session,
            ), mock.patch.object(
                app_core,
                "read_codex_exec_resume_help",
                return_value="Usage: codex exec resume\n  -c, --config <key=value>",
            ), mock.patch.object(
                app_core,
                "copy_workspace",
                side_effect=copy_tree,
            ), mock.patch.object(
                app_core,
                "prepare_agent_codex_home",
                side_effect=prepare_home,
            ), mock.patch.object(
                app_core,
                "read_effective_codex_developer_instructions",
                return_value="User guidance.",
            ) as read_instructions, mock.patch.object(
                app_core,
                "build_codex_command",
                side_effect=build_command,
            ):
                returncode = app_core.run_once(
                    args,
                    "Fix the project.",
                    progress_callback=record_event,
                    print_output=False,
                )

            run_root = next(runs.iterdir())
            summary = json.loads(
                (run_root / "summary.json").read_text(encoding="utf-8")
            )
            results = summary["results"]

            self.assertEqual(returncode, 0)
            self.assertEqual(
                [result["role"] for result in results],
                ["candidate", "candidate", "synthesis", "synthesis"],
            )
            self.assertIn(summary["best_agent"], {"agent_003", "agent_004"})
            self.assertEqual(summary["synthesis"]["source_agents"], [1, 2])
            self.assertEqual(summary["synthesis"]["status"], "completed")
            self.assertEqual(
                summary["synthesis"]["resume_session_id"],
                "session-base",
            )
            self.assertEqual(
                summary["synthesis"]["model"],
                "synthesis-model",
            )
            self.assertEqual(summary["synthesis"]["effort"], "low")
            self.assertFalse(summary["synthesis"]["fast"])
            self.assertEqual(prepared_session_ids, ["session-base"] * 4)
            self.assertTrue(
                all(call.get("resume_session_id") == "session-base" for call in build_calls)
            )
            self.assertTrue(
                all(
                    call.get("model") == "candidate-model"
                    and call.get("effort") == "high"
                    and call.get("fast") is True
                    for call in build_calls[:2]
                )
            )
            self.assertTrue(
                all(
                    call.get("model") == "synthesis-model"
                    and call.get("effort") == "low"
                    and call.get("fast") is False
                    for call in build_calls[2:]
                )
            )
            for idx in range(1, 5):
                agent_workspace = str((run_root / "workspaces" / f"agent_{idx:03d}").resolve())
                matching_commands = [
                    call for call in build_calls
                    if agent_workspace in str(call.get("developer_instructions") or "")
                ]
                self.assertEqual(len(matching_commands), 1)
                received_prompt = (
                    run_root
                    / "workspaces"
                    / f"agent_{idx:03d}"
                    / "received_prompt.txt"
                ).read_text(encoding="utf-8")
                self.assertEqual(received_prompt, "Fix the project.")
            instructions_path = run_root / "synthesis_instructions.txt"
            synthesis_instructions = instructions_path.read_text(encoding="utf-8")
            self.assertIn("second-stage synthesis Agent", synthesis_instructions)
            self.assertFalse((run_root / "synthesis_prompt.txt").exists())
            self.assertEqual(
                Path(summary["synthesis"]["instructions_path"]).resolve(),
                instructions_path.resolve(),
            )
            self.assertEqual(read_instructions.call_count, 4)
            self.assertEqual(len({call.args[1] for call in read_instructions.call_args_list}), 4)
            self.assertEqual(len({call.args[2] for call in read_instructions.call_args_list}), 4)
            self.assertTrue(
                all(
                    str(call.get("developer_instructions") or "").startswith(
                        "User guidance.\n\n"
                    )
                    and "PCR workspace isolation requirement:"
                    in str(call.get("developer_instructions") or "")
                    and "second-stage synthesis Agent"
                    not in str(call.get("developer_instructions") or "")
                    for call in build_calls[:2]
                )
            )
            self.assertTrue(
                all(
                    str(call.get("developer_instructions") or "").startswith(
                        "User guidance.\n\n"
                    )
                    and "second-stage synthesis Agent"
                    in str(call.get("developer_instructions") or "")
                    and str(call.get("developer_instructions") or "").index(
                        "second-stage synthesis Agent"
                    )
                    < str(call.get("developer_instructions") or "").index(
                        "PCR workspace isolation requirement:"
                    )
                    for call in build_calls[2:]
                )
            )
            synthesis_event = next(
                event for event in events if event.get("type") == "synthesis_started"
            )
            self.assertEqual(synthesis_event["prompt"], "Fix the project.")
            self.assertEqual(synthesis_event["user_prompt"], "Fix the project.")
            self.assertEqual(synthesis_event["model"], "synthesis-model")
            self.assertEqual(synthesis_event["effort"], "low")
            self.assertFalse(synthesis_event["fast"])
            self.assertEqual(
                synthesis_event["developer_instructions"],
                synthesis_instructions,
            )
            self.assertEqual(
                Path(str(synthesis_event["instructions_path"])).resolve(),
                instructions_path.resolve(),
            )

    def test_run_once_synthesis_without_resume_starts_new_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            runs = root / "runs"
            codex_home = root / "codex-home"
            workspace.mkdir()
            codex_home.mkdir()
            (workspace / "base.txt").write_text("baseline", encoding="utf-8")
            args = parse_args(
                [
                    "prompt",
                    "--recommend-by", "reasoning_tokens",
                    "--workspace",
                    str(workspace),
                    "--runs-dir",
                    str(runs),
                    "-n",
                    "1",
                    "--synthesis-agents",
                    "1",
                    "--no-sync-back",
                    "--keep-workspaces",
                ]
            )
            command = [
                sys.executable,
                "-c",
                (
                    "from pathlib import Path; import sys; "
                    "Path('received_prompt.txt').write_text(sys.stdin.read(), encoding='utf-8')"
                ),
            ]
            prepared_session_ids: list[str | None] = []
            build_calls: list[dict[str, object]] = []

            def copy_tree(source: Path, destination: Path, **_kwargs: object) -> None:
                shutil.copytree(source, destination)

            def prepare_home(
                _source: Path,
                destination: Path,
                _workspace: Path,
                session_id: str | None,
                **_kwargs: object,
            ) -> None:
                destination.mkdir(parents=True, exist_ok=True)
                prepared_session_ids.append(session_id)

            def build_command(
                *_args: object,
                **kwargs: object,
            ) -> tuple[list[str], dict[str, bool]]:
                build_calls.append(dict(kwargs))
                return command, {}

            with mock.patch.object(
                app_core,
                "get_codex_home",
                return_value=codex_home,
            ), mock.patch.object(
                app_core,
                "read_codex_exec_help",
                return_value="Usage: codex exec\n  -c, --config <key=value>",
            ), mock.patch.object(
                app_core,
                "copy_workspace",
                side_effect=copy_tree,
            ), mock.patch.object(
                app_core,
                "prepare_agent_codex_home",
                side_effect=prepare_home,
            ), mock.patch.object(
                app_core,
                "read_effective_codex_developer_instructions",
                return_value=None,
            ), mock.patch.object(
                app_core,
                "build_codex_command",
                side_effect=build_command,
            ):
                returncode = app_core.run_once(
                    args,
                    "Original request.",
                    progress_callback=lambda _event: None,
                    print_output=False,
                )

            run_root = next(runs.iterdir())
            summary = json.loads(
                (run_root / "summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual(returncode, 0)
            self.assertEqual(prepared_session_ids, [None, None])
            self.assertTrue(
                all(call.get("resume_session_id") is None for call in build_calls)
            )
            self.assertIsNone(summary["synthesis"]["resume_session_id"])
            for idx in (1, 2):
                received_prompt = (
                    run_root
                    / "workspaces"
                    / f"agent_{idx:03d}"
                    / "received_prompt.txt"
                ).read_text(encoding="utf-8")
                self.assertEqual(received_prompt, "Original request.")
            self.assertIn(
                "PCR workspace isolation requirement:",
                str(build_calls[0].get("developer_instructions") or ""),
            )
            self.assertNotIn(
                "second-stage synthesis Agent",
                str(build_calls[0].get("developer_instructions") or ""),
            )
            self.assertIn(
                "second-stage synthesis Agent",
                str(build_calls[1].get("developer_instructions") or ""),
            )
            self.assertLess(
                str(build_calls[1].get("developer_instructions") or "").index(
                    "second-stage synthesis Agent"
                ),
                str(build_calls[1].get("developer_instructions") or "").index(
                    "PCR workspace isolation requirement:"
                ),
            )

    def test_config_resolution_failure_falls_back_to_first_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            runs = root / "runs"
            codex_home = root / "codex-home"
            workspace.mkdir()
            codex_home.mkdir()
            (workspace / "base.txt").write_text("baseline", encoding="utf-8")
            args = parse_args(
                [
                    "prompt",
                    "--workspace",
                    str(workspace),
                    "--runs-dir",
                    str(runs),
                    "-n",
                    "1",
                    "--synthesis-agents",
                    "1",
                    "--no-sync-back",
                    "--keep-workspaces",
                ]
            )
            command = [sys.executable, "-c", "pass"]
            events: list[dict[str, object]] = []

            def copy_tree(source: Path, destination: Path, **_kwargs: object) -> None:
                shutil.copytree(source, destination)

            def prepare_home(
                _source: Path,
                destination: Path,
                _workspace: Path,
                _session_id: str | None,
                **_kwargs: object,
            ) -> None:
                destination.mkdir(parents=True, exist_ok=True)

            with mock.patch.object(
                app_core,
                "get_codex_home",
                return_value=codex_home,
            ), mock.patch.object(
                app_core,
                "read_codex_exec_help",
                return_value="Usage: codex exec\n  -c, --config <key=value>",
            ), mock.patch.object(
                app_core,
                "copy_workspace",
                side_effect=copy_tree,
            ), mock.patch.object(
                app_core,
                "prepare_agent_codex_home",
                side_effect=prepare_home,
            ), mock.patch.object(
                app_core,
                "read_effective_codex_developer_instructions",
                side_effect=[None, RuntimeError("config/read unavailable")],
            ), mock.patch.object(
                app_core,
                "build_codex_command",
                return_value=(command, {}),
            ) as build_command:
                returncode = app_core.run_once(
                    args,
                    "Original request.",
                    progress_callback=events.append,
                    print_output=False,
                )

            run_root = next(runs.iterdir())
            summary = json.loads(
                (run_root / "summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual(returncode, 0)
            self.assertEqual(summary["best_agent"], "agent_001")
            self.assertEqual(summary["synthesis"]["status"], "failed")
            self.assertIn("config/read unavailable", summary["synthesis"]["error"])
            build_command.assert_called_once()
            synthesis_finished = next(
                event for event in events if event.get("type") == "synthesis_finished"
            )
            self.assertIn("config/read unavailable", str(synthesis_finished["error"]))


class LiveCandidateCoordinatorTests(unittest.TestCase):
    def test_live_more_joins_candidate_stage_before_synthesis(self) -> None:
        async def scenario() -> tuple[list[AgentResult], list[tuple[int, bool]]]:
            coordinator = app_core.LiveCandidateCoordinator()
            first_started = asyncio.Event()
            prepared: list[tuple[int, bool]] = []

            async def fake_run_one_agent(**kwargs: object) -> AgentResult:
                idx = int(kwargs["idx"])
                if idx == 1:
                    first_started.set()
                    await asyncio.sleep(0.1)
                else:
                    await asyncio.sleep(0.01)
                return AgentResult(
                    idx=idx,
                    workspace_dir=f"/tmp/agent_{idx:03d}",
                    meta_dir=f"/tmp/meta_{idx:03d}",
                    codex_home=f"/tmp/home_{idx:03d}",
                    stdout_log="",
                    stderr_log="",
                    final_message="",
                    command=[],
                    returncode=0,
                    status="success",
                    seconds=0.01,
                )

            def prepare_agent(idx: int, retry: bool) -> tuple[list[str], Path]:
                prepared.append((idx, retry))
                return ["codex"], Path(f"/tmp/home_{idx:03d}")

            with mock.patch.object(
                app_core,
                "run_one_agent",
                side_effect=fake_run_one_agent,
            ):
                coordinator.activate()
                self.assertTrue(coordinator.request_additional([2]))
                runner = asyncio.create_task(
                    app_core.run_all_agents(
                        n=1,
                        workspaces_root=Path("/tmp/workspaces"),
                        meta_root=Path("/tmp/meta"),
                        prompt="prompt",
                        command_by_agent={1: ["codex"]},
                        codex_home_by_agent={1: Path("/tmp/home_001")},
                        max_parallel=2,
                        progress_callback=lambda _payload: None,
                        agent_cancel_events={
                            1: threading.Event(),
                            2: threading.Event(),
                            3: threading.Event(),
                        },
                        live_candidate_coordinator=coordinator,
                        live_agent_preparer=prepare_agent,
                    )
                )
                await first_started.wait()
                self.assertTrue(coordinator.request_additional([3]))
                results = await runner

            return results, prepared

        results, prepared = asyncio.run(scenario())

        self.assertEqual(prepared, [(2, False), (3, False)])
        self.assertEqual(
            {result.idx: result.status for result in results},
            {1: "success", 2: "success", 3: "success"},
        )

    def test_live_retry_uses_open_candidate_slot_and_replaces_failed_result(
        self,
    ) -> None:
        async def scenario() -> tuple[list[AgentResult], list[int], int, list[bool]]:
            coordinator = app_core.LiveCandidateCoordinator()
            first_failure = asyncio.Event()
            call_counts = {1: 0, 2: 0}
            prepared: list[int] = []
            retry_overlapped_agent_two: list[bool] = []
            active = 0
            max_active = 0
            agent_two_finished = False

            async def fake_run_one_agent(**kwargs: object) -> AgentResult:
                nonlocal active, max_active, agent_two_finished
                idx = int(kwargs["idx"])
                call_counts[idx] += 1
                active += 1
                max_active = max(max_active, active)
                try:
                    if idx == 1 and call_counts[idx] == 1:
                        await asyncio.sleep(0.01)
                        first_failure.set()
                        status = "failed"
                    elif idx == 1:
                        retry_overlapped_agent_two.append(not agent_two_finished)
                        await asyncio.sleep(0.01)
                        status = "success"
                    else:
                        await asyncio.sleep(0.15)
                        agent_two_finished = True
                        status = "success"
                finally:
                    active -= 1
                return AgentResult(
                    idx=idx,
                    workspace_dir=f"/tmp/agent_{idx:03d}",
                    meta_dir=f"/tmp/meta_{idx:03d}",
                    codex_home=f"/tmp/home_{idx:03d}",
                    stdout_log="",
                    stderr_log="",
                    final_message="",
                    command=[],
                    returncode=0 if status == "success" else 1,
                    status=status,
                    seconds=0.01,
                )

            def prepare_retry(idx: int, retry: bool) -> tuple[list[str], Path]:
                self.assertTrue(retry)
                prepared.append(idx)
                return ["codex"], Path(f"/tmp/home_{idx:03d}")

            with mock.patch.object(
                app_core,
                "run_one_agent",
                side_effect=fake_run_one_agent,
            ):
                runner = asyncio.create_task(
                    app_core.run_all_agents(
                        n=2,
                        workspaces_root=Path("/tmp/workspaces"),
                        meta_root=Path("/tmp/meta"),
                        prompt="prompt",
                        command_by_agent={1: ["codex"], 2: ["codex"]},
                        codex_home_by_agent={
                            1: Path("/tmp/home_001"),
                            2: Path("/tmp/home_002"),
                        },
                        max_parallel=2,
                        progress_callback=lambda _payload: None,
                        agent_cancel_events={
                            1: threading.Event(),
                            2: threading.Event(),
                        },
                        live_candidate_coordinator=coordinator,
                        live_agent_preparer=prepare_retry,
                    )
                )
                await first_failure.wait()
                await asyncio.sleep(0.02)
                self.assertTrue(coordinator.request_retry(1))
                results = await runner

            return results, prepared, max_active, retry_overlapped_agent_two

        results, prepared, max_active, overlap = asyncio.run(scenario())

        self.assertEqual(prepared, [1])
        self.assertEqual(max_active, 2)
        self.assertEqual(overlap, [True])
        self.assertEqual(
            {result.idx: result.status for result in results},
            {1: "success", 2: "success"},
        )

    def test_live_retry_preparation_failure_does_not_abort_candidate_stage(
        self,
    ) -> None:
        async def scenario(root: Path) -> tuple[list[AgentResult], list[dict[str, object]]]:
            coordinator = app_core.LiveCandidateCoordinator()
            first_failure = asyncio.Event()
            events: list[dict[str, object]] = []

            async def fake_run_one_agent(**kwargs: object) -> AgentResult:
                idx = int(kwargs["idx"])
                if idx == 1:
                    first_failure.set()
                    status = "failed"
                else:
                    await asyncio.sleep(0.1)
                    status = "success"
                return AgentResult(
                    idx=idx,
                    workspace_dir=str(root / "workspaces" / f"agent_{idx:03d}"),
                    meta_dir=str(root / "meta" / f"agent_{idx:03d}"),
                    codex_home=str(root / "meta" / f"agent_{idx:03d}" / "codex_home"),
                    stdout_log="",
                    stderr_log="",
                    final_message="",
                    command=[],
                    returncode=0 if status == "success" else 1,
                    status=status,
                    seconds=0.01,
                )

            def fail_retry(_idx: int, _retry: bool) -> tuple[list[str], Path]:
                raise RuntimeError("copy unavailable")

            with mock.patch.object(
                app_core,
                "run_one_agent",
                side_effect=fake_run_one_agent,
            ):
                runner = asyncio.create_task(
                    app_core.run_all_agents(
                        n=2,
                        workspaces_root=root / "workspaces",
                        meta_root=root / "meta",
                        prompt="prompt",
                        command_by_agent={1: ["codex"], 2: ["codex"]},
                        codex_home_by_agent={
                            1: root / "home_001",
                            2: root / "home_002",
                        },
                        max_parallel=2,
                        progress_callback=events.append,
                        agent_cancel_events={
                            1: threading.Event(),
                            2: threading.Event(),
                        },
                        live_candidate_coordinator=coordinator,
                        live_agent_preparer=fail_retry,
                    )
                )
                await first_failure.wait()
                await asyncio.sleep(0.02)
                self.assertTrue(coordinator.request_retry(1))
                return await runner, events

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results, events = asyncio.run(scenario(root))
            status = json.loads(
                (root / "meta" / "agent_001" / "status.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(
            {result.idx: result.status for result in results},
            {1: "error", 2: "success"},
        )
        self.assertIn("copy unavailable", str(status["error"]))
        self.assertTrue(
            any(
                event.get("type") == "agent_finished"
                and event.get("idx") == 1
                and isinstance(event.get("result"), dict)
                and event["result"].get("status") == "error"
                for event in events
            )
        )


class AdditionalAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        transport = mock.patch.dict(os.environ, {"PCR_CODEX_TRANSPORT": "exec"})
        transport.start()
        self.addCleanup(transport.stop)

        model_cache = mock.patch.object(app_core.CodexModelCacheManager, "populate", return_value=False)
        model_cache.start()
        self.addCleanup(model_cache.stop)

    def test_additional_agents_use_global_indices_and_refuse_retry_without_native_receipts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            run_root = root / "run"
            codex_home = root / "codex-home"
            workspace.mkdir()
            run_root.mkdir()
            codex_home.mkdir()
            (workspace / "base.txt").write_text("baseline", encoding="utf-8")
            args = parse_args(
                [
                    "prompt",
                    "--workspace",
                    str(workspace),
                    "--recommend-by",
                    "duration",
                    "--fast",
                ]
            )
            command = [
                sys.executable,
                "-c",
                "from pathlib import Path; import sys; Path('ran.txt').write_text(sys.stdin.read())",
            ]
            events: list[dict[str, object]] = []

            with mock.patch.object(app_core, "get_codex_home", return_value=codex_home):
                with mock.patch.object(app_core, "read_codex_exec_help", return_value="Usage: codex exec"):
                    with mock.patch.object(
                        app_core,
                        "read_effective_codex_developer_instructions",
                        return_value=None,
                    ), mock.patch.object(
                        app_core,
                        "build_codex_command",
                        return_value=(command, {}),
                    ) as build_command:
                        results = app_core.run_additional_agents(
                            args=args,
                            prompt="current question",
                            agent_indices=[3, 4],
                            run_root=run_root,
                            workspace=workspace,
                            progress_callback=events.append,
                            cancel_event=threading.Event(),
                            agent_cancel_events={3: threading.Event(), 4: threading.Event()},
                        )

                        (run_root / "workspaces" / "agent_003" / "stale.txt").write_text(
                            "must remain",
                            encoding="utf-8",
                        )

                        with self.assertRaises(FileNotFoundError):
                            app_core.run_additional_agents(
                                args=args,
                                prompt="current question",
                                agent_indices=[3],
                                run_root=run_root,
                                workspace=workspace,
                                retry_indices={3},
                                progress_callback=events.append,
                                cancel_event=threading.Event(),
                                agent_cancel_events={3: threading.Event()},
                            )

            self.assertEqual({result.idx for result in results}, {3, 4})
            self.assertTrue(all(result.status == "success" for result in results))
            self.assertEqual(
                (run_root / "workspaces" / "agent_003" / "ran.txt").read_text(encoding="utf-8"),
                "current question",
            )
            self.assertEqual((run_root / "workspaces/agent_003/stale.txt").read_text(), "must remain")
            self.assertFalse((run_root / "retry_history").exists())
            summary = json.loads((run_root / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["recommend_by"], "duration")
            self.assertNotIn("best_by", summary)
            self.assertEqual([result["idx"] for result in summary["results"]], [3, 4])
            started = [event["idx"] for event in events if event.get("type") == "agent_process_started"]
            self.assertEqual(len(started), 2)
            self.assertEqual(set(started[:2]), {3, 4})
            self.assertTrue(
                all(call.kwargs["fast"] is True for call in build_command.call_args_list)
            )

    def test_additional_agents_scrub_codex_support_after_execution_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            run_root = root / "run"
            codex_home = root / "codex-home"
            workspace.mkdir()
            run_root.mkdir()
            codex_home.mkdir()
            args = parse_args(["prompt", "--workspace", str(workspace)])

            def fail_async_run(coroutine: object) -> None:
                coroutine.close()
                raise RuntimeError("execution failed")

            with mock.patch.object(app_core, "get_codex_home", return_value=codex_home):
                with mock.patch.object(app_core, "read_codex_exec_help", return_value="Usage: codex exec"):
                    with mock.patch.object(
                        app_core,
                        "read_effective_codex_developer_instructions",
                        return_value=None,
                    ), mock.patch.object(
                        app_core,
                        "build_codex_command",
                        return_value=([sys.executable, "-c", "pass"], {}),
                    ):
                        with mock.patch.object(app_core.asyncio, "run", side_effect=fail_async_run):
                            with mock.patch.object(
                                app_core,
                                "scrub_codex_home_support_entries",
                            ) as scrub:
                                with self.assertRaisesRegex(RuntimeError, "execution failed"):
                                    app_core.run_additional_agents(
                                        args=args,
                                        prompt="current question",
                                        agent_indices=[3],
                                        run_root=run_root,
                                        workspace=workspace,
                                    )

            scrub.assert_called_with(
                run_root.resolve() / "meta" / "agent_003" / "codex_home"
            )


class ReasoningTokenTests(unittest.TestCase):
    @staticmethod
    def rollout_line(total: int) -> str:
        return json.dumps(
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "reasoning_output_tokens": total,
                        },
                        "last_token_usage": {
                            "reasoning_output_tokens": 999999,
                        },
                    },
                },
            }
        )

    def test_agent_state_counts_positive_reasoning_increments(self) -> None:
        state = AgentState(idx=1)
        state.seed_reasoning_total(500)

        for total in (1016, 2040, 2040, 2556, 3580):
            state.observe_reasoning_total(total)

        self.assertEqual(state.reasoning_tokens, 3580)
        self.assertEqual(state.reasoning_token_counts, {516: 2, 1024: 2})

    def test_rollout_monitor_uses_resume_baseline_and_waits_for_complete_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            codex_home = Path(tmp) / "codex_home"
            rollout = codex_home / "sessions" / "2026" / "07" / "12" / "rollout-session.jsonl"
            rollout.parent.mkdir(parents=True)
            rollout.write_text(self.rollout_line(500) + "\n", encoding="utf-8")
            state = AgentState(idx=3)
            events = []
            monitor = app_core.ReasoningRolloutMonitor(codex_home, state, events.append)

            with rollout.open("a", encoding="utf-8") as file:
                file.write(self.rollout_line(1016) + "\n")
                file.write(self.rollout_line(2040) + "\n")
                file.write(self.rollout_line(2556))

            self.assertTrue(monitor.poll())
            self.assertEqual(state.reasoning_token_counts, {516: 1, 1024: 1})
            self.assertEqual(len(events), 1)
            self.assertEqual(events[-1]["reasoning_token_counts"], {516: 1, 1024: 1})

            with rollout.open("a", encoding="utf-8") as file:
                file.write("\n" + self.rollout_line(3580) + "\n")

            self.assertTrue(monitor.poll())
            self.assertEqual(state.reasoning_tokens, 3580)
            self.assertEqual(state.reasoning_token_counts, {516: 2, 1024: 2})
            self.assertEqual(events[-1]["reasoning_token_counts"], {516: 2, 1024: 2})

    def test_agent_result_normalizes_serialized_reasoning_counts(self) -> None:
        result = AgentResult(
            idx=1,
            workspace_dir="",
            meta_dir="",
            codex_home="",
            stdout_log="",
            stderr_log="",
            final_message="",
            command=[],
            returncode=0,
            status="success",
            seconds=1.0,
            reasoning_token_counts={"516": 2, "1024": 4},
        )

        self.assertEqual(result.reasoning_token_counts, {516: 2, 1024: 4})

    def test_run_one_agent_persists_rollout_increment_counts(self) -> None:
        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / "workspace"
                meta = root / "meta"
                codex_home = root / "codex_home"
                workspace.mkdir()
                codex_home.mkdir()
                rollout_text = "\n".join(
                    self.rollout_line(total) for total in (516, 1540, 2056)
                ) + "\n"
                script = (
                    "import json, os\n"
                    "from pathlib import Path\n"
                    "rollout = Path(os.environ['CODEX_HOME']) / 'sessions' / '2026' / '07' / '12' / 'rollout-session-test.jsonl'\n"
                    "rollout.parent.mkdir(parents=True, exist_ok=True)\n"
                    f"rollout.write_text({rollout_text!r}, encoding='utf-8')\n"
                    "print(json.dumps({'type': 'thread.started', 'thread_id': 'session-test'}), flush=True)\n"
                )
                events = []

                result = await run_one_agent(
                    idx=1,
                    agent_workspace=workspace,
                    meta_dir=meta,
                    codex_home=codex_home,
                    prompt="test",
                    command=[sys.executable, "-c", script],
                    progress_callback=events.append,
                )

                self.assertEqual(result.status, "success")
                self.assertEqual(result.reasoning_tokens, 2056)
                self.assertEqual(result.reasoning_token_counts, {516: 2, 1024: 1})
                token_events = [event for event in events if event["type"] == "agent_tokens"]
                self.assertEqual(token_events[-1]["reasoning_token_counts"], {516: 2, 1024: 1})
                persisted = json.loads((meta / "status.json").read_text(encoding="utf-8"))
                self.assertEqual(persisted["reasoning_token_counts"], {"516": 2, "1024": 1})

        asyncio.run(run())


class StreamLogTests(unittest.TestCase):
    def test_stream_to_log_handles_long_json_line(self) -> None:
        async def run() -> None:
            reader = asyncio.StreamReader(limit=8)
            line = json.dumps({"type": "thread.started", "thread_id": "abc", "message": "x" * 100}).encode() + b"\n"
            reader.feed_data(line)
            reader.feed_eof()
            state = AgentState(idx=1)
            with tempfile.TemporaryDirectory() as tmp:
                log_path = Path(tmp) / "stdout.log"
                await stream_to_log(reader, log_path, state, "stdout")
                self.assertEqual(log_path.read_bytes(), line)
                self.assertEqual(state.codex_thread_id, "abc")

        asyncio.run(run())

    def test_stream_to_log_preserves_full_agent_message_in_progress(self) -> None:
        async def run() -> None:
            message = "正在检查项目。\n" + ("完整的 Codex 对话内容。" * 300)
            raw = {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": message},
            }
            raw_line = json.dumps(raw, ensure_ascii=False).encode() + b"\n"
            reader = asyncio.StreamReader(limit=8)
            reader.feed_data(raw_line)
            reader.feed_eof()
            events = []
            state = AgentState(idx=1)
            with tempfile.TemporaryDirectory() as tmp:
                log_path = Path(tmp) / "stdout.log"
                await stream_to_log(reader, log_path, state, "stdout", events.append)

            line_events = [event for event in events if event["type"] == "agent_line"]
            self.assertEqual(len(line_events), 1)
            self.assertEqual(line_events[0]["text"], raw_line.decode().strip())
            self.assertEqual(json.loads(line_events[0]["text"])["item"]["text"], message)

        asyncio.run(run())

    def test_stream_to_log_strips_command_output_from_progress(self) -> None:
        async def run() -> None:
            raw = {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "pytest -q",
                    "aggregated_output": "one\ntwo\nthree\nfour\nfive\n",
                    "exit_code": 0,
                    "status": "completed",
                },
            }
            raw_line = json.dumps(raw).encode() + b"\n"
            reader = asyncio.StreamReader(limit=8)
            reader.feed_data(raw_line)
            reader.feed_eof()
            events = []
            state = AgentState(idx=1)
            with tempfile.TemporaryDirectory() as tmp:
                log_path = Path(tmp) / "stdout.log"
                await stream_to_log(reader, log_path, state, "stdout", events.append)

                self.assertEqual(log_path.read_bytes(), raw_line)

            line_events = [event for event in events if event["type"] == "agent_line"]
            self.assertEqual(len(line_events), 1)
            progress_text = line_events[0]["text"]
            self.assertLess(len(progress_text), len(raw_line.decode()))
            self.assertNotIn("aggregated_output", progress_text)
            parsed = json.loads(progress_text)
            self.assertEqual(parsed["item"]["command"], "pytest -q")
            self.assertEqual(parsed["item"]["exit_code"], 0)

        asyncio.run(run())

    def test_stream_to_log_keeps_orphan_diagnostic_only_in_raw_log(self) -> None:
        async def run() -> None:
            raw_line = (
                b"2026-07-30T06:08:17Z ERROR codex_core::util: "
                b"Orphan custom tool call output for call id: call_example\n"
            )
            reader = asyncio.StreamReader(limit=8)
            reader.feed_data(raw_line)
            reader.feed_eof()
            events = []
            state = AgentState(idx=1)
            with tempfile.TemporaryDirectory() as tmp:
                log_path = Path(tmp) / "stderr.log"
                await stream_to_log(
                    reader,
                    log_path,
                    state,
                    "stderr",
                    events.append,
                )

                self.assertEqual(log_path.read_bytes(), raw_line)

            self.assertEqual(state.stderr_lines, 1)
            self.assertFalse(
                any(event["type"] == "agent_line" for event in events)
            )

        asyncio.run(run())

    def test_stream_to_log_reports_model_refresh_without_losing_diagnostic(self) -> None:
        async def run() -> None:
            raw_line = (
                b"2026-08-24T01:02:03Z ERROR codex_models_manager::manager: "
                b"failed to refresh available models: timeout waiting for child process to exit\n"
            )
            reader = asyncio.StreamReader(limit=8)
            reader.feed_data(raw_line)
            reader.feed_eof()
            events = []
            state = AgentState(idx=7)
            with tempfile.TemporaryDirectory() as tmp:
                log_path = Path(tmp) / "stderr.log"
                await stream_to_log(reader, log_path, state, "stderr", events.append)

                self.assertEqual(log_path.read_bytes(), raw_line)

            self.assertEqual(state.models_manager_timeouts, 1)
            self.assertTrue(
                any(
                    event.get("type") == "agent_status"
                    and event.get("status") == "waiting_for_models"
                    for event in events
                )
            )

        asyncio.run(run())


class AgentCancelTests(unittest.TestCase):
    def test_run_one_agent_waits_through_repeated_model_refresh_errors(self) -> None:
        async def run() -> None:
            marker = (
                "ERROR codex_models_manager::manager: failed to refresh available "
                "models: timeout waiting for child process to exit"
            )
            script = (
                "import sys,time; "
                f"sys.stderr.write({(marker + chr(10) + marker + chr(10))!r}); "
                "sys.stderr.flush(); time.sleep(1.1); print('ready')"
            )
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / "workspace"
                codex_home = root / "codex_home"
                workspace.mkdir()
                codex_home.mkdir()
                started = time.monotonic()
                result = await run_one_agent(
                    idx=1,
                    agent_workspace=workspace,
                    meta_dir=root / "meta",
                    codex_home=codex_home,
                    prompt="",
                    command=[sys.executable, "-c", script],
                )

            self.assertEqual(result.status, "success")
            self.assertIsNone(result.error)
            self.assertGreater(time.monotonic() - started, 1)
            self.assertLess(time.monotonic() - started, 4)

        asyncio.run(run())

    @unittest.skipIf(os.name != "posix", "process group signalling is POSIX only")
    def test_run_one_agent_can_cancel_while_model_refresh_is_still_pending(self) -> None:
        async def run() -> None:
            marker = (
                "ERROR codex_models_manager::manager: failed to refresh available "
                "models: timeout waiting for child process to exit"
            )
            script = (
                "import signal,sys,time; "
                "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); "
                f"sys.stderr.write({(marker + chr(10) + marker + chr(10))!r}); "
                "sys.stderr.flush(); time.sleep(30)"
            )
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / "workspace"
                codex_home = root / "codex_home"
                workspace.mkdir()
                codex_home.mkdir()
                cancel = threading.Event()
                loop = asyncio.get_running_loop()
                loop.call_later(0.3, cancel.set)
                result = await run_one_agent(
                    idx=1,
                    agent_workspace=workspace,
                    meta_dir=root / "meta",
                    codex_home=codex_home,
                    prompt="",
                    command=[sys.executable, "-c", script],
                    cancel_event=cancel,
                )

            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.status, "cancelled")
            self.assertIsNone(result.error)

        asyncio.run(run())

    def test_run_one_agent_scrubs_codex_support_entries_after_process_exit(self) -> None:
        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / "workspace"
                meta = root / "meta"
                codex_home = root / "codex_home"
                workspace.mkdir()
                codex_home.mkdir()
                (codex_home / "auth.json").write_text("secret", encoding="utf-8")
                (codex_home / "state_5.sqlite").write_text("state", encoding="utf-8")

                result = await run_one_agent(
                    idx=1,
                    agent_workspace=workspace,
                    meta_dir=meta,
                    codex_home=codex_home,
                    prompt="hello",
                    command=[sys.executable, "-c", "import sys; sys.stdin.read(); print('done')"],
                )

                self.assertEqual(result.status, "success")
                self.assertFalse((codex_home / "auth.json").exists())
                self.assertTrue((codex_home / "state_5.sqlite").exists())

        asyncio.run(run())

    def test_run_one_agent_repairs_resumable_tool_history_on_exit(self) -> None:
        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / "workspace"
                meta = root / "meta"
                codex_home = root / "codex_home"
                workspace.mkdir()
                codex_home.mkdir()
                session_id = "session-tool-history"
                rollout_text = "".join(
                    json.dumps(record) + "\n"
                    for record in [
                        {
                            "type": "response_item",
                            "payload": {
                                "type": "custom_tool_call",
                                "call_id": "call_old",
                            },
                        },
                        {
                            "type": "compacted",
                            "payload": {"replacement_history": []},
                        },
                        {
                            "type": "response_item",
                            "payload": {
                                "type": "custom_tool_call_output",
                                "call_id": "call_old",
                                "output": "late",
                            },
                        },
                    ]
                )
                script = (
                    "import json, os, sys\n"
                    "from pathlib import Path\n"
                    "sys.stdin.read()\n"
                    "rollout = Path(os.environ['CODEX_HOME']) / "
                    "'sessions' / 'rollout.jsonl'\n"
                    "rollout.parent.mkdir(parents=True)\n"
                    f"rollout.write_text({rollout_text!r}, encoding='utf-8')\n"
                    f"print(json.dumps({{'type': 'thread.started', 'thread_id': {session_id!r}}}), flush=True)\n"
                )

                result = await run_one_agent(
                    idx=1,
                    agent_workspace=workspace,
                    meta_dir=meta,
                    codex_home=codex_home,
                    prompt="hello",
                    command=[sys.executable, "-c", script],
                )
                repaired = (
                    codex_home
                    / "sessions"
                    / "rollout.jsonl"
                ).read_text(encoding="utf-8")

            self.assertEqual(result.status, "success")
            self.assertNotIn("late", repaired)

        asyncio.run(run())

    def test_run_one_agent_stops_process_on_cancel(self) -> None:
        async def run() -> None:
            cancel_event = threading.Event()
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / "workspace"
                meta = root / "meta"
                codex_home = root / "codex_home"
                workspace.mkdir()
                codex_home.mkdir()

                async def cancel_soon() -> None:
                    await asyncio.sleep(0.1)
                    cancel_event.set()

                canceller = asyncio.create_task(cancel_soon())
                result = await run_one_agent(
                    idx=1,
                    agent_workspace=workspace,
                    meta_dir=meta,
                    codex_home=codex_home,
                    prompt="",
                    command=[sys.executable, "-c", "import time; time.sleep(10)"],
                    cancel_event=cancel_event,
                )
                await canceller

            self.assertEqual(result.status, "cancelled")
            self.assertLess(result.seconds, 3)

        asyncio.run(run())

    def test_run_one_agent_can_be_killed_without_cancelling_run(self) -> None:
        async def run() -> None:
            cancel_event = threading.Event()
            agent_cancel_event = threading.Event()
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / "workspace"
                meta = root / "meta"
                codex_home = root / "codex_home"
                workspace.mkdir()
                codex_home.mkdir()

                async def kill_soon() -> None:
                    await asyncio.sleep(0.1)
                    agent_cancel_event.set()

                killer = asyncio.create_task(kill_soon())
                result = await run_one_agent(
                    idx=1,
                    agent_workspace=workspace,
                    meta_dir=meta,
                    codex_home=codex_home,
                    prompt="",
                    command=[sys.executable, "-c", "import time; time.sleep(10)"],
                    cancel_event=cancel_event,
                    agent_cancel_event=agent_cancel_event,
                )
                await killer

            self.assertEqual(result.status, "killed")
            self.assertFalse(cancel_event.is_set())
            self.assertLess(result.seconds, 3)

        asyncio.run(run())

    def test_run_all_agents_keeps_other_agents_running_after_kill(self) -> None:
        async def run() -> None:
            cancel_event = threading.Event()
            agent_cancel_events = {
                1: threading.Event(),
                2: threading.Event(),
            }
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspaces = root / "workspaces"
                meta = root / "meta"
                codex_homes = {
                    1: root / "codex_home_1",
                    2: root / "codex_home_2",
                }
                for idx in (1, 2):
                    (workspaces / f"agent_{idx:03d}").mkdir(parents=True)
                    codex_homes[idx].mkdir()

                async def kill_first_agent() -> None:
                    await asyncio.sleep(0.1)
                    agent_cancel_events[1].set()

                killer = asyncio.create_task(kill_first_agent())
                events: list[dict[str, object]] = []
                results = await app_core.run_all_agents(
                    n=2,
                    workspaces_root=workspaces,
                    meta_root=meta,
                    prompt="",
                    command_by_agent={
                        1: [sys.executable, "-c", "import time; time.sleep(10)"],
                        2: [sys.executable, "-c", "print('finished')"],
                    },
                    codex_home_by_agent=codex_homes,
                    max_parallel=2,
                    progress_callback=events.append,
                    cancel_event=cancel_event,
                    agent_cancel_events=agent_cancel_events,
                )
                await killer

            statuses = {result.idx: result.status for result in results}
            self.assertEqual(statuses, {1: "killed", 2: "success"})
            self.assertFalse(cancel_event.is_set())
            finished = {
                int(event["idx"]): event["result"]["status"]
                for event in events
                if event.get("type") == "agent_finished"
            }
            self.assertEqual(finished, {1: "killed", 2: "success"})

        asyncio.run(run())

    def test_run_all_agents_starts_queued_agent_after_running_agent_is_killed(self) -> None:
        async def run() -> None:
            agent_cancel_events = {
                1: threading.Event(),
                2: threading.Event(),
            }
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspaces = root / "workspaces"
                meta = root / "meta"
                codex_homes = {
                    1: root / "codex_home_1",
                    2: root / "codex_home_2",
                }
                for idx in (1, 2):
                    (workspaces / f"agent_{idx:03d}").mkdir(parents=True)
                    codex_homes[idx].mkdir()

                events: list[dict[str, object]] = []

                def record_event(event: dict[str, object]) -> None:
                    events.append(event)
                    if (
                        event.get("type") == "agent_status"
                        and event.get("status") == "queued"
                        and event.get("idx") == 2
                    ):
                        agent_cancel_events[2].set()
                    if event.get("type") == "agent_process_started" and event.get("idx") == 1:
                        agent_cancel_events[1].set()

                results = await app_core.run_all_agents(
                    n=2,
                    workspaces_root=workspaces,
                    meta_root=meta,
                    prompt="",
                    command_by_agent={
                        1: [sys.executable, "-c", "import time; time.sleep(10)"],
                        2: [sys.executable, "-c", "print('finished')"],
                    },
                    codex_home_by_agent=codex_homes,
                    max_parallel=1,
                    progress_callback=record_event,
                    agent_cancel_events=agent_cancel_events,
                )

            self.assertEqual(
                {result.idx: result.status for result in results},
                {1: "killed", 2: "success"},
            )
            self.assertEqual(
                [event.get("idx") for event in events if event.get("type") == "agent_process_started"],
                [1, 2],
            )

        asyncio.run(run())

    def test_run_all_agents_prepares_cache_only_after_concurrency_slot(self) -> None:
        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspaces = root / "workspaces"
                meta = root / "meta"
                codex_homes = {
                    1: root / "codex_home_1",
                    2: root / "codex_home_2",
                }
                for idx in (1, 2):
                    (workspaces / f"agent_{idx:03d}").mkdir(parents=True)
                    codex_homes[idx].mkdir()

                active_preparers = 0
                maximum_active_preparers = 0
                lock = threading.Lock()

                def prepare(_codex_home: Path) -> bool:
                    nonlocal active_preparers, maximum_active_preparers
                    with lock:
                        active_preparers += 1
                        maximum_active_preparers = max(
                            maximum_active_preparers,
                            active_preparers,
                        )
                    time.sleep(0.05)
                    with lock:
                        active_preparers -= 1
                    return True

                results = await app_core.run_all_agents(
                    n=2,
                    workspaces_root=workspaces,
                    meta_root=meta,
                    prompt="",
                    command_by_agent={
                        1: [sys.executable, "-c", "print('one')"],
                        2: [sys.executable, "-c", "print('two')"],
                    },
                    codex_home_by_agent=codex_homes,
                    max_parallel=1,
                    progress_callback=lambda _event: None,
                    agent_start_preparer=prepare,
                )

            self.assertEqual(maximum_active_preparers, 1)
            self.assertEqual(
                {result.idx: result.status for result in results},
                {1: "success", 2: "success"},
            )

        asyncio.run(run())

    def test_run_all_agents_honors_explicit_prestart_stage_cancellation(self) -> None:
        async def run() -> None:
            agent_cancel_event = threading.Event()
            app_core.cancel_agent_including_queued(agent_cancel_event)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / "workspaces" / "agent_001"
                codex_home = root / "codex_home"
                workspace.mkdir(parents=True)
                codex_home.mkdir()

                results = await app_core.run_all_agents(
                    n=1,
                    workspaces_root=root / "workspaces",
                    meta_root=root / "meta",
                    prompt="",
                    command_by_agent={
                        1: [sys.executable, "-c", "print('must not run')"],
                    },
                    codex_home_by_agent={1: codex_home},
                    max_parallel=1,
                    progress_callback=lambda _event: None,
                    agent_cancel_events={1: agent_cancel_event},
                )

            self.assertEqual(results[0].status, "killed")

        asyncio.run(run())

    @unittest.skipUnless(os.name == "posix", "process-group cancellation requires POSIX")
    def test_run_one_agent_stops_descendant_processes_on_cancel(self) -> None:
        async def run() -> None:
            cancel_event = threading.Event()
            child_pid = 0
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / "workspace"
                meta = root / "meta"
                codex_home = root / "codex_home"
                pid_file = root / "child.pid"
                workspace.mkdir()
                codex_home.mkdir()
                script = (
                    "import pathlib, subprocess, sys, time; "
                    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                    f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid)); "
                    "time.sleep(30)"
                )

                async def cancel_after_child_starts() -> None:
                    for _ in range(100):
                        if pid_file.exists():
                            cancel_event.set()
                            return
                        await asyncio.sleep(0.02)
                    self.fail("descendant process did not start")

                canceller = asyncio.create_task(cancel_after_child_starts())
                try:
                    result = await run_one_agent(
                        idx=1,
                        agent_workspace=workspace,
                        meta_dir=meta,
                        codex_home=codex_home,
                        prompt="",
                        command=[sys.executable, "-c", script],
                        cancel_event=cancel_event,
                    )
                    await canceller
                    child_pid = int(pid_file.read_text(encoding="utf-8"))
                    for _ in range(50):
                        try:
                            os.kill(child_pid, 0)
                        except ProcessLookupError:
                            break
                        await asyncio.sleep(0.02)
                    else:
                        self.fail("descendant process survived cancellation")
                finally:
                    if child_pid:
                        try:
                            os.kill(child_pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass

            self.assertEqual(result.status, "cancelled")
            self.assertLess(result.seconds, 3)

        asyncio.run(run())


class ResumeSessionTests(unittest.TestCase):
    def test_rollout_sanitizer_removes_outputs_orphaned_by_compaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rollout = Path(tmp) / "rollout-session.jsonl"
            records = [
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call",
                        "name": "exec",
                        "call_id": "call_stream",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call_output",
                        "call_id": "call_stream",
                        "output": "initial",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call_output",
                        "call_id": "call_stream",
                        "output": "notification before compaction",
                    },
                },
                {
                    "type": "compacted",
                    "payload": {
                        "replacement_history": [
                            {
                                "type": "message",
                                "role": "user",
                                "content": [],
                            },
                            {
                                "type": "custom_tool_call_output",
                                "call_id": "call_nested_orphan",
                                "output": "ignored",
                            },
                            {
                                "type": "custom_tool_call",
                                "name": "apply_patch",
                                "call_id": "call_kept",
                            },
                            {
                                "type": "custom_tool_call_output",
                                "call_id": "call_kept",
                                "output": "done",
                            },
                        ]
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call_output",
                        "call_id": "call_stream",
                        "name": "exec",
                        "output": "late notification",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call",
                        "name": "apply_patch",
                        "call_id": "call_new",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call_output",
                        "call_id": "call_new",
                        "output": "done",
                    },
                },
            ]
            rollout.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )

            removed = (
                app_core.sanitize_rollout_orphan_custom_tool_outputs(
                    rollout
                )
            )
            sanitized = [
                json.loads(line)
                for line in rollout.read_text(encoding="utf-8").splitlines()
            ]
            rerun_removed = (
                app_core.sanitize_rollout_orphan_custom_tool_outputs(
                    rollout
                )
            )

        self.assertEqual(removed, 2)
        self.assertEqual(rerun_removed, 0)
        output_ids = [
            record["payload"]["call_id"]
            for record in sanitized
            if record.get("type") == "response_item"
            and record.get("payload", {}).get("type")
            == "custom_tool_call_output"
        ]
        self.assertEqual(
            output_ids,
            ["call_stream", "call_stream", "call_new"],
        )
        replacement = next(
            record["payload"]["replacement_history"]
            for record in sanitized
            if record.get("type") == "compacted"
        )
        self.assertEqual(
            [
                item.get("call_id")
                for item in replacement
                if item.get("type") == "custom_tool_call_output"
            ],
            ["call_kept"],
        )

    def test_prepare_agent_codex_home_repairs_only_the_isolated_rollout(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_home = root / "real"
            agent_home = root / "agent"
            agent_workspace = root / "workspaces" / "agent_001"
            sessions = real_home / "sessions" / "2026" / "07" / "30"
            sessions.mkdir(parents=True)
            agent_workspace.mkdir(parents=True)
            session_id = "11111111-1111-4111-8111-111111111111"
            rollout = sessions / f"rollout-2026-07-30T00-00-00-{session_id}.jsonl"
            records = [
                {
                    "type": "session_meta",
                    "payload": {
                        "id": session_id,
                        "cwd": "/old/workspace",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call",
                        "call_id": "call_before_compaction",
                    },
                },
                {
                    "type": "compacted",
                    "payload": {"replacement_history": []},
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call_output",
                        "call_id": "call_before_compaction",
                        "output": "late orphan",
                    },
                },
            ]
            original_text = "".join(
                json.dumps(record) + "\n" for record in records
            )
            rollout.write_text(original_text, encoding="utf-8")

            conn = sqlite3.connect(real_home / "state_5.sqlite")
            try:
                conn.execute(
                    "CREATE TABLE threads "
                    "(id TEXT PRIMARY KEY, cwd TEXT NOT NULL, "
                    "rollout_path TEXT NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO threads VALUES (?, ?, ?)",
                    (session_id, "/old/workspace", str(rollout)),
                )
                conn.commit()
            finally:
                conn.close()

            prepare_agent_codex_home(
                real_home,
                agent_home,
                agent_workspace,
                session_id,
            )

            isolated_rollout = (
                agent_home
                / "sessions"
                / "2026"
                / "07"
                / "30"
                / rollout.name
            )
            isolated_text = isolated_rollout.read_text(encoding="utf-8")
            source_text = rollout.read_text(encoding="utf-8")

        self.assertEqual(source_text, original_text)
        self.assertNotIn("late orphan", isolated_text)
        self.assertIn(str(agent_workspace), isolated_text)

    def make_result(self, idx: int, workspace: Path, session_id: str) -> AgentResult:
        return AgentResult(
            idx=idx,
            workspace_dir=str(workspace),
            meta_dir="",
            codex_home=str(workspace.parent / f"codex_home_{idx}"),
            stdout_log="",
            stderr_log="",
            final_message="",
            command=[],
            returncode=0,
            status="success",
            seconds=1.0,
            codex_thread_id=session_id,
        )

    def test_extract_codex_thread_id_from_thread_started_event(self) -> None:
        self.assertEqual(
            extract_codex_thread_id_from_json({"type": "thread.started", "thread_id": "019f-test"}),
            "019f-test",
        )

    def test_load_codex_session_history_prefers_clean_events_without_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rollout = root / "sessions" / "rollout-session-1.jsonl"
            rollout.parent.mkdir()
            records = [
                {"type": "session_meta", "payload": {"id": "session-1", "cwd": "/workspace"}},
                {
                    "type": "event_msg",
                    "payload": {"type": "task_started", "turn_id": "turn-1"},
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "<environment_context>hidden</environment_context>"}],
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "previous question"}],
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {"type": "user_message", "message": "previous question"},
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "reasoning",
                        "summary": [{"type": "summary_text", "text": "checked the project\n\n<!-- -->"}],
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {"type": "agent_reasoning", "text": "checked the project\n\n<!-- -->"},
                },
                {
                    "type": "event_msg",
                    "payload": {"type": "agent_message", "message": "previous answer"},
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "previous answer"}],
                    },
                },
            ]
            rollout.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )

            history = load_codex_session_history(root, "session-1", rollout)

            self.assertEqual(
                [(entry.category, entry.text) for entry in history],
                [
                    ("user", "previous question"),
                    ("thought", "checked the project"),
                    ("output", "previous answer"),
                ],
            )
            self.assertEqual(
                [entry.id for entry in history],
                [
                    "history:session-1:3",
                    "history:session-1:5",
                    "history:session-1:7",
                ],
            )
            self.assertTrue(all(entry.turn_id == "turn-1" for entry in history))

    def test_load_codex_session_history_falls_back_to_response_items(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rollout = root / "rollout-session-1.jsonl"
            records = [
                {"type": "session_meta", "payload": {"session_id": "session-1"}},
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "fallback question"}],
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "fallback answer"}],
                    },
                },
            ]
            rollout.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )

            history = load_codex_session_history(root, "session-1", rollout)

            self.assertEqual(
                [(entry.category, entry.text) for entry in history],
                [("user", "fallback question"), ("output", "fallback answer")],
            )

    def test_load_codex_session_history_renders_file_citation_directives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rollout = root / "rollout-session-1.jsonl"
            records = [
                {"type": "session_meta", "payload": {"session_id": "session-1"}},
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "agent_message",
                        "message": (
                            'Created :codex-file-citation{path="/workspace/result file.md" '
                            'purpose="output"}.'
                        ),
                    },
                },
            ]
            rollout.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )

            history = load_codex_session_history(root, "session-1", rollout)

            self.assertEqual(
                history[0].text,
                "Created [result file.md](<file:///workspace/result%20file.md>).",
            )

    def test_load_codex_session_history_deduplicates_citation_enriched_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rollout = root / "rollout-session-1.jsonl"
            records = [
                {"type": "session_meta", "payload": {"session_id": "session-1"}},
                {
                    "type": "event_msg",
                    "payload": {"type": "task_started", "turn_id": "turn-1"},
                },
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "agent_message",
                        "message": "final answer\n\n",
                        "phase": "final_answer",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "output_text",
                                "text": (
                                    "final answer\n\n"
                                    "<oai-mem-citation>\n"
                                    "<citation_entries>\n"
                                    "MEMORY.md:1-2|note=[context]\n"
                                    "</citation_entries>\n"
                                    "<rollout_ids></rollout_ids>\n"
                                    "</oai-mem-citation>"
                                ),
                            }
                        ],
                        "internal_chat_message_metadata_passthrough": {
                            "turn_id": "turn-1"
                        },
                    },
                },
            ]
            rollout.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )

            history = load_codex_session_history(root, "session-1", rollout)

            self.assertEqual(
                [(entry.category, entry.text) for entry in history],
                [("output", "final answer")],
            )
            self.assertEqual(history[0].id, "history:session-1:2")

    def test_load_codex_session_history_maps_only_accepted_agent_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_home = root / "codex"
            rollout = codex_home / "rollout-session-1.jsonl"
            candidate = root / "runs" / "workspaces" / "agent_001"
            workspace = root / "Project Name"
            workspace.mkdir()
            (workspace / "README.md").write_text("accepted", encoding="utf-8")
            records = [
                {"type": "session_meta", "payload": {"session_id": "session-1"}},
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "user_message",
                        "message": f"Keep this literal: {candidate}/README.md",
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "agent_message",
                        "message": f"Open [{candidate.name}]({candidate}/README.md)",
                    },
                },
            ]
            codex_home.mkdir()
            rollout.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )
            record_session_workspace_mapping(
                codex_home,
                "session-1",
                candidate,
                workspace,
            )

            history = load_codex_session_history(
                codex_home,
                "session-1",
                rollout,
            )

            self.assertIn(str(candidate), history[0].text)
            self.assertIn(f"({workspace}/README.md)", history[1].text)
            self.assertNotIn(str(candidate), history[1].text)

    def test_load_codex_session_history_stops_at_the_run_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rollout = root / "rollout-session-1.jsonl"
            records = [
                {"type": "session_meta", "payload": {"session_id": "session-1"}},
                {
                    "type": "event_msg",
                    "payload": {"type": "user_message", "message": "earlier question"},
                },
                {
                    "type": "event_msg",
                    "payload": {"type": "agent_message", "message": "earlier answer"},
                },
                {
                    "type": "event_msg",
                    "payload": {"type": "user_message", "message": "current question"},
                },
                {
                    "type": "event_msg",
                    "payload": {"type": "agent_message", "message": "current answer"},
                },
            ]
            rollout.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )

            history = load_codex_session_history(
                root,
                "session-1",
                rollout,
                max_lines=3,
            )

            self.assertEqual(
                [(entry.category, entry.text) for entry in history],
                [("user", "earlier question"), ("output", "earlier answer")],
            )

    def test_codex_sqlite_access_is_serialized_across_threads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            conn = sqlite3.connect(root / "state_5.sqlite")
            try:
                conn.execute(
                    "CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT, source TEXT)"
                )
                conn.execute(
                    "INSERT INTO threads VALUES (?, ?, ?)",
                    ("session-1", str(workspace), "cli"),
                )
                conn.commit()
            finally:
                conn.close()

            original_connect = sqlite3.connect
            counter_lock = threading.Lock()
            active = 0
            max_active = 0
            start = threading.Barrier(3)

            def slow_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
                nonlocal active, max_active
                with counter_lock:
                    active += 1
                    max_active = max(max_active, active)
                try:
                    time.sleep(0.05)
                    return original_connect(*args, **kwargs)
                finally:
                    with counter_lock:
                        active -= 1

            def load_sessions() -> None:
                start.wait()
                app_core.load_resume_sessions_from_state(root, workspace, True)

            def inspect_session() -> None:
                start.wait()
                app_core.subagent_resume_error(root, "session-1")

            with mock.patch.object(app_core.sqlite3, "connect", side_effect=slow_connect):
                first = threading.Thread(target=load_sessions)
                second = threading.Thread(target=inspect_session)
                first.start()
                second.start()
                start.wait()
                first.join(2)
                second.join(2)

            self.assertFalse(first.is_alive())
            self.assertFalse(second.is_alive())
            self.assertEqual(max_active, 1)

    def test_state_loader_filters_workspace_archived_and_non_interactive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "state_5.sqlite"
            workspace = root / "workspace"
            workspace.mkdir()
            other = root / "other"
            other.mkdir()

            conn = sqlite3.connect(db)
            try:
                conn.execute(
                    """
                    CREATE TABLE threads (
                        id TEXT PRIMARY KEY,
                        cwd TEXT NOT NULL,
                        title TEXT NOT NULL,
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL,
                        recency_at INTEGER NOT NULL,
                        source TEXT NOT NULL,
                        model TEXT,
                        rollout_path TEXT,
                        tokens_used INTEGER NOT NULL,
                        archived INTEGER NOT NULL
                    )
                    """
                )
                rows = [
                    ("interactive", str(workspace), "Interactive title", 1, 20, 20, "cli", "gpt-5", "a.jsonl", 100, 0),
                    ("exec", str(workspace), "Exec title", 1, 30, 30, "exec", "gpt-5", "b.jsonl", 200, 0),
                    ("archived", str(workspace), "Archived title", 1, 40, 40, "cli", "gpt-5", "c.jsonl", 300, 1),
                    ("other", str(other), "Other title", 1, 50, 50, "cli", "gpt-5", "d.jsonl", 400, 0),
                ]
                conn.executemany("INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
                conn.commit()
            finally:
                conn.close()

            default_sessions = load_resume_sessions_from_state(root, workspace)
            all_sessions = load_resume_sessions_from_state(root, workspace, include_non_interactive=True)

            self.assertEqual([s.session_id for s in default_sessions], ["interactive"])
            self.assertEqual([s.session_id for s in all_sessions], ["exec", "interactive"])

    def test_empty_compatible_state_does_not_fall_back_to_rollout_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            conn = sqlite3.connect(root / "state_5.sqlite")
            try:
                conn.execute(
                    "CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT, source TEXT)"
                )
                conn.commit()
            finally:
                conn.close()

            with (
                mock.patch.object(app_core, "get_codex_home", return_value=root),
                mock.patch.object(
                    app_core,
                    "load_resume_sessions_from_jsonl",
                    side_effect=AssertionError("rollout scan must not run"),
                ),
            ):
                sessions = app_core.list_resume_sessions(workspace)

            self.assertEqual(sessions, [])
            self.assertEqual(sessions.source, "state")
            self.assertTrue(sessions.complete)

    def test_state_loader_matches_resolved_workspace_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            alias = root / "workspace-alias"
            workspace.mkdir()
            alias.symlink_to(workspace, target_is_directory=True)
            conn = sqlite3.connect(root / "state_5.sqlite")
            try:
                conn.execute(
                    "CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT, source TEXT)"
                )
                conn.execute(
                    "INSERT INTO threads VALUES (?, ?, ?)",
                    ("session-alias", str(alias), "cli"),
                )
                conn.commit()
            finally:
                conn.close()

            sessions = app_core.query_resume_sessions_from_state(root, workspace)

            self.assertTrue(sessions.available)
            self.assertEqual([item.session_id for item in sessions.sessions], ["session-alias"])

    def test_jsonl_loader_samples_sparse_large_rollout_and_reuses_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            sessions = root / "sessions" / "2026" / "08" / "24"
            workspace.mkdir()
            sessions.mkdir(parents=True)
            rollout = sessions / "rollout-large.jsonl"
            meta = {
                "type": "session_meta",
                "payload": {
                    "id": "session-large",
                    "cwd": str(workspace),
                    "source": "vscode",
                },
            }
            final = {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Latest answer"}],
                },
            }
            with rollout.open("wb") as handle:
                handle.write(json.dumps(meta).encode("utf-8") + b"\n")
                handle.seek(64 * 1024 * 1024)
                handle.write(b"\n" + json.dumps(final).encode("utf-8") + b"\n")

            with mock.patch.object(
                app_core,
                "_read_resume_index_entry",
                wraps=app_core._read_resume_index_entry,
            ) as read_entry:
                first = app_core.load_resume_sessions_from_jsonl(root, workspace)
                second = app_core.load_resume_sessions_from_jsonl(root, workspace)

            self.assertEqual([item.session_id for item in first], ["session-large"])
            self.assertEqual(first[0].preview, "Latest answer")
            self.assertEqual([item.session_id for item in second], ["session-large"])
            self.assertEqual(read_entry.call_count, 1)
            self.assertTrue((root / ".pcr" / app_core.RESUME_INDEX_FILENAME).is_file())

    def test_state_loader_excludes_and_rejects_codex_v2_subagents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            child_id = "019f-child"
            parent_id = "019f-parent"
            child_source = json.dumps(
                {
                    "subagent": {
                        "thread_spawn": {
                            "parent_thread_id": parent_id,
                            "depth": 1,
                        }
                    }
                }
            )

            conn = sqlite3.connect(root / "state_5.sqlite")
            try:
                conn.execute(
                    """
                    CREATE TABLE threads (
                        id TEXT PRIMARY KEY,
                        cwd TEXT NOT NULL,
                        title TEXT NOT NULL,
                        updated_at INTEGER NOT NULL,
                        source TEXT NOT NULL,
                        thread_source TEXT,
                        archived INTEGER NOT NULL
                    )
                    """
                )
                conn.executemany(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (parent_id, str(workspace), "Parent", 10, "vscode", "user", 0),
                        (child_id, str(workspace), "Child", 20, child_source, "subagent", 0),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

            self.assertEqual(
                [session.session_id for session in load_resume_sessions_from_state(root, workspace)],
                [parent_id],
            )
            self.assertEqual(
                [
                    session.session_id
                    for session in load_resume_sessions_from_state(
                        root,
                        workspace,
                        include_non_interactive=True,
                    )
                ],
                [parent_id],
            )

            error = app_core.subagent_resume_error(root, child_id)
            self.assertIsNotNone(error)
            self.assertIn(parent_id, error or "")

            args = mock.Mock(resume=False, resume_session_id=child_id)
            with mock.patch.object(app_core, "get_codex_home", return_value=root):
                with self.assertRaisesRegex(SystemExit, parent_id):
                    app_core.resolve_resume_session(args, workspace)

            target_workspace = root / "target"
            target_workspace.mkdir()
            promotion = promote_codex_session_to_workspace(root, child_id, target_workspace)
            self.assertIn(parent_id, promotion.error or "")
            conn = sqlite3.connect(root / "state_5.sqlite")
            try:
                child_cwd = conn.execute(
                    "SELECT cwd FROM threads WHERE id = ?",
                    (child_id,),
                ).fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(child_cwd, str(workspace))

    def test_jsonl_loader_excludes_codex_v2_subagents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            sessions = root / "sessions" / "2026" / "07" / "11"
            workspace.mkdir()
            sessions.mkdir(parents=True)
            parent_id = "019f-parent"
            child_id = "019f-child"

            parent_meta = {
                "type": "session_meta",
                "payload": {
                    "session_id": parent_id,
                    "id": parent_id,
                    "cwd": str(workspace),
                    "source": "vscode",
                    "thread_source": "user",
                },
            }
            child_meta = {
                "type": "session_meta",
                "payload": {
                    "session_id": parent_id,
                    "id": child_id,
                    "parent_thread_id": parent_id,
                    "cwd": str(workspace),
                    "source": {
                        "subagent": {
                            "thread_spawn": {
                                "parent_thread_id": parent_id,
                                "depth": 1,
                            }
                        }
                    },
                    "thread_source": "subagent",
                },
            }
            (sessions / f"rollout-{parent_id}.jsonl").write_text(
                json.dumps(parent_meta) + "\n",
                encoding="utf-8",
            )
            (sessions / f"rollout-{child_id}.jsonl").write_text(
                json.dumps(child_meta) + "\n",
                encoding="utf-8",
            )

            loaded = app_core.load_resume_sessions_from_jsonl(root, workspace)
            self.assertEqual([session.session_id for session in loaded], [parent_id])
            self.assertIn(parent_id, app_core.subagent_resume_error(root, child_id) or "")

    def test_prepare_agent_codex_home_copies_support_entries_without_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_home = root / "real"
            agent_home = root / "agent"
            agent_workspace = root / "workspaces" / "agent_001"
            (real_home / "profiles").mkdir(parents=True)
            agent_workspace.mkdir(parents=True)
            (real_home / "config.toml").write_text("approval_policy = 'never'\n", encoding="utf-8")
            (real_home / "profiles" / "default.toml").write_text("model = 'gpt-5'\n", encoding="utf-8")
            (real_home / "history.jsonl").write_text("{}\n", encoding="utf-8")
            (real_home / "sessions").mkdir()
            (real_home / "plugins").mkdir()
            (real_home / "plugins" / "cache.bin").write_text("large", encoding="utf-8")
            (real_home / "random").mkdir()
            (real_home / "random" / "note.txt").write_text("ignored", encoding="utf-8")

            prepare_agent_codex_home(real_home, agent_home, agent_workspace, None)

            self.assertFalse((agent_home / "config.toml").is_symlink())
            self.assertFalse((agent_home / "profiles").is_symlink())
            self.assertFalse((agent_home / "profiles" / "default.toml").is_symlink())
            self.assertEqual((agent_home / "config.toml").read_text(encoding="utf-8"), "approval_policy = 'never'\n")
            self.assertEqual((agent_home / "profiles" / "default.toml").read_text(encoding="utf-8"), "model = 'gpt-5'\n")
            self.assertFalse((agent_home / "history.jsonl").exists())
            self.assertFalse((agent_home / "sessions").exists())
            self.assertFalse((agent_home / "plugins").exists())
            self.assertFalse((agent_home / "random").exists())

            (agent_home / "config.toml").write_text("changed\n", encoding="utf-8")
            self.assertEqual((real_home / "config.toml").read_text(encoding="utf-8"), "approval_policy = 'never'\n")

    def test_scrub_codex_home_removes_support_files_but_keeps_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex_home"
            (home / "sessions").mkdir(parents=True)
            (home / "sessions" / "rollout.jsonl").write_text("{}\n", encoding="utf-8")
            (home / "state_5.sqlite").write_text("state", encoding="utf-8")
            (home / "auth.json").write_text("secret", encoding="utf-8")
            (home / "config.toml").write_text("secret", encoding="utf-8")
            (home / "profiles").mkdir()
            (home / "profiles" / "default.toml").write_text("secret", encoding="utf-8")

            removed = scrub_codex_home_support_entries(home)

            self.assertIn("auth.json", removed)
            self.assertIn("config.toml", removed)
            self.assertIn("profiles", removed)
            self.assertTrue((home / "sessions" / "rollout.jsonl").exists())
            self.assertTrue((home / "state_5.sqlite").exists())
            self.assertFalse((home / "auth.json").exists())

    def test_remove_agent_codex_homes_deletes_isolated_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = Path(tmp) / "meta"
            first = meta / "agent_001" / "codex_home"
            second = meta / "agent_002" / "codex_home"
            large_index = meta / "agent_1000" / "codex_home"
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            large_index.mkdir(parents=True)
            (first / "state_5.sqlite").write_text("large", encoding="utf-8")
            (second / "sessions").mkdir()

            self.assertTrue(remove_agent_codex_homes(meta))
            self.assertFalse(first.exists())
            self.assertFalse(second.exists())
            self.assertFalse(large_index.exists())
            self.assertTrue((meta / "agent_001").is_dir())

    def test_prepare_agent_codex_home_rebinds_cwd_when_rollout_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_home = root / "real"
            agent_home = root / "agent"
            agent_workspace = root / "workspaces" / "agent_001"
            real_home.mkdir()
            agent_workspace.mkdir(parents=True)

            session_id = "019f-missing-rollout"
            missing_rollout = real_home / "sessions" / "missing.jsonl"
            conn = sqlite3.connect(real_home / "state_5.sqlite")
            try:
                conn.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT NOT NULL, rollout_path TEXT NOT NULL)")
                conn.execute("INSERT INTO threads VALUES (?, ?, ?)", (session_id, "/old/workspace", str(missing_rollout)))
                conn.commit()
            finally:
                conn.close()

            prepare_agent_codex_home(real_home, agent_home, agent_workspace, session_id)

            conn = sqlite3.connect(agent_home / "state_5.sqlite")
            try:
                row = conn.execute("SELECT cwd, rollout_path FROM threads WHERE id = ?", (session_id,)).fetchone()
            finally:
                conn.close()

            self.assertEqual(row, (str(agent_workspace), str(missing_rollout)))

    def test_prepare_agent_codex_home_rebinds_all_rollout_execution_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_home = root / "real"
            agent_home = root / "agent"
            agent_workspace = root / "workspaces" / "agent_001"
            real_home.mkdir()
            agent_workspace.mkdir(parents=True)

            session_id = "22222222-2222-4222-8222-222222222222"
            old_workspace = "/tmp/removed-pcr-worktree"
            stale_tool_workspace = (
                "/tmp/custom-runs/20260707_000000/workspaces/agent_018"
            )
            stale_codex_home = (
                "/tmp/custom-runs/20260707_000000/meta/agent_018/codex_home"
            )
            rollout = real_home / "sessions" / "2026" / "07" / f"rollout-2026-07-30T00-00-00-{session_id}.jsonl"
            rollout.parent.mkdir(parents=True)
            records = [
                {
                    "type": "session_meta",
                    "payload": {
                        "id": session_id,
                        "session_id": session_id,
                        "cwd": old_workspace,
                    },
                },
                {
                    "type": "turn_context",
                    "payload": {
                        "cwd": old_workspace,
                        "workspace_roots": [old_workspace],
                        "skills_context": f"{stale_codex_home}/skills/example/SKILL.md",
                        "permission_profile": {
                            "file_system": {
                                "entries": [
                                    {"path": {"type": "path", "path": old_workspace}},
                                    {"path": {"type": "path", "path": old_workspace + "/.git"}},
                                ]
                            }
                        },
                        "file_system_sandbox_policy": {
                            "kind": "restricted",
                            "entries": [
                                {
                                    "path": {
                                        "type": "path",
                                        "path": old_workspace,
                                    },
                                    "access": "write",
                                },
                                {
                                    "path": {
                                        "type": "special",
                                        "value": {"kind": "slash_tmp"},
                                    },
                                    "access": "write",
                                },
                            ],
                        },
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {
                        "thread_settings": {
                            "cwd": old_workspace,
                            "codex_home": stale_codex_home,
                            "permission_profile": {
                                "file_system": {
                                    "entries": [
                                        {"path": {"type": "path", "path": old_workspace + "/.codex"}}
                                    ]
                                }
                            },
                            "file_system_sandbox_policy": {
                                "kind": "restricted",
                                "entries": [
                                    {
                                        "path": {
                                            "type": "path",
                                            "path": old_workspace + "/generated",
                                        },
                                        "access": "write",
                                    }
                                ],
                            },
                        }
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "patch_apply_end",
                        "stdout": f"M {stale_tool_workspace}/project/result.py",
                        "changes": {
                            f"{stale_tool_workspace}/project/result.py": {
                                "kind": "update_file",
                            }
                        },
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "user_message",
                        "message": f"Keep this historical reference: {stale_tool_workspace}",
                    },
                },
                {
                    "type": "world_state",
                    "payload": {
                        "state": {
                            "environments": {
                                "environments": {
                                    "local": {
                                        "cwd": old_workspace,
                                        "status": "available",
                                    }
                                },
                                "filesystem": (
                                    f"<path>{old_workspace}</path>"
                                    f"<skill>{stale_codex_home}/skills/example/SKILL.md</skill>"
                                ),
                            }
                        }
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "developer",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "PCR workspace isolation requirement:\n"
                                    f"- Treat {old_workspace} as the only writable workspace.\n"
                                    f"- Skill: {stale_codex_home}/skills/example/SKILL.md"
                                ),
                            }
                        ],
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call",
                        "name": "exec",
                        "call_id": "call-old-workspace",
                        "input": (
                            "const r = await tools.exec_command({"
                            f"cmd: \"cat {stale_codex_home}/skills/example/SKILL.md\", "
                            f"workdir: \"{stale_tool_workspace}/project\""
                            "}); text(r.output);"
                        ),
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call_output",
                        "call_id": "call-old-workspace",
                        "output": [
                            {
                                "type": "input_text",
                                "text": (
                                    f"saved_path={stale_tool_workspace}/project/result.json\n"
                                    f"skill_path={stale_codex_home}/skills/example/SKILL.md"
                                ),
                            }
                        ],
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "name": "example",
                        "arguments": json.dumps(
                            {
                                "cwd": stale_tool_workspace,
                                "path": stale_tool_workspace + "/input.txt",
                            }
                        ),
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    f"The old run was stored at {stale_tool_workspace} "
                                    f"with Codex home {stale_codex_home}."
                                ),
                            },
                            {
                                "type": "input_text",
                                "text": (
                                    "<environment_context>\n"
                                    f"<cwd>{stale_tool_workspace}</cwd>\n"
                                    f"<codex_home>{stale_codex_home}</codex_home>\n"
                                    "</environment_context>"
                                ),
                            },
                        ],
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "developer",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "<skills_instructions>\n"
                                    f"Workspace: {stale_tool_workspace}\n"
                                    f"Skill: {stale_codex_home}/skills/example/SKILL.md"
                                ),
                            }
                        ],
                    },
                },
                {
                    "type": "compacted",
                    "payload": {
                        "message": (
                            f"Continue in {stale_tool_workspace} with "
                            f"{stale_codex_home}/skills/example/SKILL.md"
                        ),
                        "replacement_history": [
                            {
                                "type": "message",
                                "role": "developer",
                                "content": [
                                    {
                                        "type": "input_text",
                                        "text": (
                                            f"Use {stale_tool_workspace} and "
                                            f"{stale_codex_home}/skills/example/SKILL.md"
                                        ),
                                    }
                                ],
                            },
                            {
                                "type": "message",
                                "role": "user",
                                "content": [
                                    {
                                        "type": "input_text",
                                        "text": (
                                            f"Keep this historical reference: {stale_tool_workspace} "
                                            f"and {stale_codex_home}."
                                        ),
                                    },
                                    {
                                        "type": "input_text",
                                        "text": (
                                            "<environment_context>\n"
                                            f"<cwd>{stale_tool_workspace}</cwd>\n"
                                            f"<codex_home>{stale_codex_home}</codex_home>\n"
                                            "</environment_context>"
                                        ),
                                    },
                                ],
                            },
                            {
                                "type": "custom_tool_call",
                                "name": "exec",
                                "call_id": "call-compacted-workspace",
                                "input": (
                                    f'{{"workdir":"{stale_tool_workspace}",'
                                    f'"skill":"{stale_codex_home}/skills/example/SKILL.md"}}'
                                ),
                            },
                        ],
                    },
                },
            ]
            rollout.write_text(
                "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
                encoding="utf-8",
            )

            conn = sqlite3.connect(real_home / "state_5.sqlite")
            try:
                conn.execute(
                    "CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT NOT NULL, rollout_path TEXT NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO threads VALUES (?, ?, ?)",
                    (session_id, old_workspace, str(rollout)),
                )
                conn.commit()
            finally:
                conn.close()

            prepare_agent_codex_home(real_home, agent_home, agent_workspace, session_id)

            isolated_rollout = agent_home / "sessions" / "2026" / "07" / rollout.name
            isolated_records = [json.loads(line) for line in isolated_rollout.read_text(encoding="utf-8").splitlines()]
            target = str(agent_workspace)
            self.assertEqual(isolated_records[0]["payload"]["cwd"], target)
            self.assertEqual(isolated_records[1]["payload"]["cwd"], target)
            self.assertEqual(isolated_records[1]["payload"]["workspace_roots"], [target])
            self.assertEqual(
                isolated_records[1]["payload"]["skills_context"],
                str(agent_home) + "/skills/example/SKILL.md",
            )
            self.assertEqual(
                isolated_records[1]["payload"]["permission_profile"]["file_system"]["entries"][1]["path"]["path"],
                target + "/.git",
            )
            self.assertEqual(
                isolated_records[1]["payload"]["file_system_sandbox_policy"]["entries"][0]["path"]["path"],
                target,
            )
            self.assertEqual(
                isolated_records[1]["payload"]["file_system_sandbox_policy"]["entries"][1]["path"]["type"],
                "special",
            )
            self.assertEqual(isolated_records[2]["payload"]["thread_settings"]["cwd"], target)
            self.assertEqual(
                isolated_records[2]["payload"]["thread_settings"]["codex_home"],
                str(agent_home),
            )
            self.assertEqual(
                isolated_records[2]["payload"]["thread_settings"]["permission_profile"]["file_system"]["entries"][0]["path"]["path"],
                target + "/.codex",
            )
            self.assertEqual(
                isolated_records[2]["payload"]["thread_settings"]["file_system_sandbox_policy"]["entries"][0]["path"]["path"],
                target + "/generated",
            )
            self.assertEqual(
                isolated_records[3]["payload"]["stdout"],
                f"M {target}/project/result.py",
            )
            self.assertEqual(
                list(isolated_records[3]["payload"]["changes"]),
                [f"{target}/project/result.py"],
            )
            self.assertIn(
                stale_tool_workspace,
                isolated_records[4]["payload"]["message"],
            )
            environment = isolated_records[5]["payload"]["state"]["environments"]
            self.assertEqual(environment["environments"]["local"]["cwd"], target)
            self.assertEqual(
                environment["filesystem"],
                (
                    f"<path>{target}</path>"
                    f"<skill>{agent_home}/skills/example/SKILL.md</skill>"
                ),
            )
            self.assertIn(target, isolated_records[6]["payload"]["content"][0]["text"])
            self.assertNotIn(old_workspace, isolated_records[6]["payload"]["content"][0]["text"])
            self.assertIn(
                str(agent_home) + "/skills/example/SKILL.md",
                isolated_records[6]["payload"]["content"][0]["text"],
            )
            self.assertIn(target + "/project", isolated_records[7]["payload"]["input"])
            self.assertNotIn(stale_tool_workspace, isolated_records[7]["payload"]["input"])
            self.assertIn(
                str(agent_home) + "/skills/example/SKILL.md",
                isolated_records[7]["payload"]["input"],
            )
            self.assertEqual(
                isolated_records[8]["payload"]["output"][0]["text"],
                (
                    f"saved_path={target}/project/result.json\n"
                    f"skill_path={agent_home}/skills/example/SKILL.md"
                ),
            )
            rebound_arguments = json.loads(isolated_records[9]["payload"]["arguments"])
            self.assertEqual(rebound_arguments["cwd"], target)
            self.assertEqual(rebound_arguments["path"], target + "/input.txt")
            self.assertIn(stale_tool_workspace, isolated_records[10]["payload"]["content"][0]["text"])
            self.assertIn(stale_codex_home, isolated_records[10]["payload"]["content"][0]["text"])
            generated_user_context = isolated_records[10]["payload"]["content"][1]["text"]
            self.assertIn(target, generated_user_context)
            self.assertIn(str(agent_home), generated_user_context)
            generated_context = isolated_records[11]["payload"]["content"][0]["text"]
            self.assertIn(target, generated_context)
            self.assertIn(str(agent_home) + "/skills/example/SKILL.md", generated_context)
            compacted_history = isolated_records[12]["payload"]["replacement_history"]
            self.assertIn(target, isolated_records[12]["payload"]["message"])
            self.assertIn(
                str(agent_home) + "/skills/example/SKILL.md",
                isolated_records[12]["payload"]["message"],
            )
            compacted_developer = compacted_history[0]["content"][0]["text"]
            self.assertIn(target, compacted_developer)
            self.assertIn(str(agent_home) + "/skills/example/SKILL.md", compacted_developer)
            compacted_user = compacted_history[1]["content"][0]["text"]
            self.assertIn(stale_tool_workspace, compacted_user)
            self.assertIn(stale_codex_home, compacted_user)
            compacted_user_context = compacted_history[1]["content"][1]["text"]
            self.assertIn(target, compacted_user_context)
            self.assertIn(str(agent_home), compacted_user_context)
            compacted_tool = compacted_history[2]["input"]
            self.assertIn(target, compacted_tool)
            self.assertIn(str(agent_home) + "/skills/example/SKILL.md", compacted_tool)
            self.assertIn(old_workspace, rollout.read_text(encoding="utf-8"))

    def test_promote_codex_session_rebinds_state_and_rollout_to_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "state_5.sqlite"
            sessions_dir = root / "sessions" / "2026" / "07" / "07"
            sessions_dir.mkdir(parents=True)
            workspace = root / "workspace"
            agent_workspace = root / "runs" / "agent_001"
            workspace.mkdir()
            agent_workspace.mkdir(parents=True)

            session_id = "019f-promote-test"
            rollout = sessions_dir / f"rollout-2026-07-07T00-00-00-{session_id}.jsonl"
            rollout.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "session_meta",
                                "payload": {
                                    "session_id": session_id,
                                    "id": session_id,
                                    "cwd": str(agent_workspace),
                                    "source": "exec",
                                    "originator": "codex_exec",
                                    "thread_source": "user",
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "turn_context",
                                "payload": {
                                    "cwd": str(agent_workspace),
                                    "workspace_roots": [str(agent_workspace)],
                                    "file_system_sandbox_policy": {
                                        "kind": "restricted",
                                        "entries": [
                                            {
                                                "path": {
                                                    "type": "path",
                                                    "path": str(
                                                        agent_workspace
                                                        / "generated"
                                                    ),
                                                },
                                                "access": "write",
                                            }
                                        ],
                                    },
                                },
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            conn = sqlite3.connect(db)
            try:
                conn.execute(
                    """
                    CREATE TABLE threads (
                        id TEXT PRIMARY KEY,
                        cwd TEXT NOT NULL,
                        rollout_path TEXT NOT NULL,
                        source TEXT NOT NULL,
                        thread_source TEXT,
                        updated_at INTEGER NOT NULL,
                        updated_at_ms INTEGER NOT NULL,
                        recency_at INTEGER NOT NULL,
                        recency_at_ms INTEGER NOT NULL,
                        archived INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (session_id, str(agent_workspace), str(rollout), "exec", "user", 20, 20000, 1, 1000, 0),
                )
                conn.commit()
            finally:
                conn.close()

            promotion = promote_codex_session_to_workspace(root, session_id, workspace)

            self.assertTrue(promotion.state_found)
            self.assertTrue(promotion.state_updated)
            self.assertTrue(promotion.rollout_updated)
            self.assertTrue(promotion.source_promoted)
            promoted_sessions = load_resume_sessions_from_state(root, workspace)
            self.assertEqual([s.session_id for s in promoted_sessions], [session_id])

            conn = sqlite3.connect(db)
            try:
                row = conn.execute("SELECT cwd, source, recency_at, recency_at_ms FROM threads WHERE id = ?", (session_id,)).fetchone()
            finally:
                conn.close()
            self.assertEqual(row, (str(workspace.resolve()), "cli", 20, 20000))

            rollout_records = [json.loads(line) for line in rollout.read_text(encoding="utf-8").splitlines()]
            meta = rollout_records[0]["payload"]
            self.assertEqual(meta["cwd"], str(workspace.resolve()))
            self.assertEqual(meta["source"], "cli")
            self.assertEqual(meta["originator"], "codex-tui")
            self.assertEqual(rollout_records[1]["payload"]["cwd"], str(workspace.resolve()))
            self.assertEqual(rollout_records[1]["payload"]["workspace_roots"], [str(workspace.resolve())])
            self.assertEqual(
                rollout_records[1]["payload"]["file_system_sandbox_policy"]["entries"][0]["path"]["path"],
                str(workspace.resolve() / "generated"),
            )

    def test_import_codex_session_from_isolated_home_to_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_home = root / "real_codex"
            isolated_home = root / "isolated_codex"
            workspace = root / "workspace"
            agent_workspace = root / "runs" / "workspaces" / "agent_001"
            real_home.mkdir()
            isolated_home.mkdir()
            workspace.mkdir()
            agent_workspace.mkdir(parents=True)

            session_id = "33333333-3333-4333-8333-333333333333"
            isolated_sessions = isolated_home / "sessions" / "2026" / "07" / "07"
            isolated_sessions.mkdir(parents=True)
            isolated_rollout = isolated_sessions / f"rollout-2026-07-07T00-00-00-{session_id}.jsonl"
            isolated_rollout.write_text(
                json.dumps(
                    {
                        "type": "session_meta",
                        "payload": {
                            "session_id": session_id,
                            "id": session_id,
                            "cwd": str(agent_workspace),
                            "source": "exec",
                            "originator": "codex_exec",
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            for db in (real_home / "state_5.sqlite", isolated_home / "state_5.sqlite"):
                conn = sqlite3.connect(db)
                try:
                    conn.execute(
                        """
                        CREATE TABLE threads (
                            id TEXT PRIMARY KEY,
                            cwd TEXT NOT NULL,
                            rollout_path TEXT NOT NULL,
                            source TEXT NOT NULL,
                            thread_source TEXT,
                            updated_at INTEGER NOT NULL,
                            updated_at_ms INTEGER NOT NULL,
                            recency_at INTEGER NOT NULL,
                            recency_at_ms INTEGER NOT NULL,
                            archived INTEGER NOT NULL,
                            title TEXT NOT NULL
                        )
                        """
                    )
                    conn.commit()
                finally:
                    conn.close()

            conn = sqlite3.connect(isolated_home / "state_5.sqlite")
            try:
                conn.execute(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        session_id,
                        str(agent_workspace),
                        str(isolated_rollout),
                        "exec",
                        None,
                        20,
                        20000,
                        1,
                        1000,
                        0,
                        "Isolated title",
                    ),
                )
                conn.commit()
            finally:
                conn.close()

            promotion = import_codex_session_to_workspace(real_home, isolated_home, session_id, workspace)

            self.assertTrue(promotion.state_found)
            self.assertTrue(promotion.state_updated)
            self.assertTrue(promotion.rollout_found)
            self.assertTrue(promotion.rollout_updated)
            self.assertTrue(promotion.source_promoted)

            imported_rollout = real_home / "sessions" / "2026" / "07" / "07" / isolated_rollout.name
            self.assertTrue(imported_rollout.exists())

            conn = sqlite3.connect(real_home / "state_5.sqlite")
            try:
                row = conn.execute(
                    "SELECT cwd, rollout_path, source, thread_source, recency_at, recency_at_ms, title FROM threads WHERE id = ?",
                    (session_id,),
                ).fetchone()
            finally:
                conn.close()

            self.assertEqual(row, (str(workspace.resolve()), str(imported_rollout.resolve()), "cli", "user", 20, 20000, "Isolated title"))
            meta = json.loads(imported_rollout.read_text(encoding="utf-8").splitlines()[0])["payload"]
            self.assertEqual(meta["cwd"], str(workspace.resolve()))
            self.assertEqual(meta["source"], "cli")
            self.assertEqual(meta["originator"], "codex-tui")


if __name__ == "__main__":
    unittest.main()
