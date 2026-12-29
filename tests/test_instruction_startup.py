import argparse
import asyncio
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from parallel_codex_runner_core import app, codex_app_server


class InstructionPreparationTests(unittest.TestCase):
    def test_native_preparation_preserves_native_config_without_a_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            args = argparse.Namespace(codex_bin="codex", model=None, fast=None,
                workspace_mode="isolated", subagents=False, subagents_limit=8)
            resolver = app._AgentDeveloperInstructionResolver()

            def prepare_home(_source, home, *_args, **_kwargs):
                home.mkdir(parents=True)

            with patch.dict(os.environ, {"PCR_CODEX_TRANSPORT": "app-server"}), \
                 patch.object(app, "prepare_agent_codex_home", side_effect=prepare_home), \
                 patch.object(app, "read_effective_codex_developer_instructions",
                    side_effect=AssertionError("Do not start a throwaway app-server")) as probe:
                for idx, role in ((1, "candidate"), (6, "synthesis")):
                    command, home = app._prepare_additional_agent(
                        args=args, idx=idx, run_root=root, workspace=workspace,
                        workspaces_root=root / "workspaces", meta_root=root / "meta",
                        help_text="Usage: codex exec [OPTIONS]\n -c, --config <KEY=VALUE>\n --json\n",
                        real_codex_home=root / "real-home", effective_effort=None,
                        resume_session_id=None, retry=False, progress_callback=None,
                        agent_role=role, developer_instructions="Stage guidance.",
                        instruction_resolver=resolver, initial=True,
                    )
                    self.assertFalse(any(value.startswith("developer_instructions=") for value in command))
                    additional = json.loads((home.parent / "developer_instructions.json").read_text())
                    self.assertIn("Stage guidance.", additional)
                    self.assertIn("PCR workspace isolation requirement:", additional)
                    self.assertIn(f"agent_{idx:03d}", additional)
                probe.assert_not_called()


class RequiredInstructionMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def assert_no_submission(self, metadata, *, role="candidate", read_error=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, meta = root / "workspace", root / "meta"
            home = meta / "codex_home"
            workspace.mkdir()
            home.mkdir(parents=True)
            instruction_path = meta / "developer_instructions.json"
            if metadata is not None:
                instruction_path.write_text(metadata, encoding="utf-8")
            original_read = Path.read_text

            def read(path, *args, **kwargs):
                if path == instruction_path and read_error is not None:
                    raise read_error
                return original_read(path, *args, **kwargs)

            with patch.dict(os.environ, {"PCR_CODEX_TRANSPORT": "app-server"}), \
                 patch.object(app, "resolve_codex_executable", return_value="codex"), \
                 patch.object(Path, "read_text", read), \
                 patch.object(app.asyncio, "create_subprocess_exec", AsyncMock(
                     side_effect=AssertionError("Missing preparation must not start a process"))) as spawn, \
                 patch.object(codex_app_server, "adapted_command", side_effect=AssertionError(
                     "Missing preparation must not adapt an execution command")) as adapt:
                result = await app.run_one_agent(
                    6 if role == "synthesis" else 1, workspace, meta, home,
                    "Do not submit this input.", ["codex", "exec", "-"], agent_role=role)
            self.assertEqual(result.status, "error")
            self.assertIn("No input was submitted", result.error)
            self.assertIsNone(result.returncode)
            self.assertIsNone(result.codex_thread_id)
            spawn.assert_not_awaited()
            adapt.assert_not_called()

    async def test_missing_metadata_fails_before_any_candidate_or_synthesis_process(self):
        for role in ("candidate", "synthesis"):
            with self.subTest(role=role):
                await self.assert_no_submission(None, role=role)

    async def test_malformed_or_empty_metadata_cannot_silently_drop_pcr_guidance(self):
        for metadata in ("{broken", "null", "[]", '""', '"  "'):
            with self.subTest(metadata=metadata):
                await self.assert_no_submission(metadata)

    async def test_unreadable_metadata_fails_before_submission(self):
        await self.assert_no_submission('"PCR guidance."', read_error=PermissionError("QA read failure"))

    async def test_only_an_agent_on_a_custom_provider_gets_its_custom_provider_settings(self):
        for provider, window, compact in (("fox", "500000", "1"), (None, None, None)):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace, meta, real = root / "workspace", root / "meta", root / "real"
                home = meta / "codex_home"
                for path in (workspace, home, real):
                    path.mkdir(parents=True)
                (meta / "developer_instructions.json").write_text('"PCR guidance."', encoding="utf-8")
                config = 'model = "gpt-6-astra"\n'
                if provider:
                    config += f'model_provider = "{provider}"\n\n[model_providers.{provider}]\nname = "{provider}"\n'
                (home / "config.toml").write_text(config, encoding="utf-8")
                (real / "models_cache.json").write_text(json.dumps(
                    {"models": [{"slug": "gpt-6.1-sol", "context_window": 500000}]}), encoding="utf-8")
                launched = {}

                async def spawn(*args, captured=launched, **kwargs):
                    captured.update(kwargs["env"])
                    raise RuntimeError("environment captured")

                command = ["codex", "exec", "--model", "gpt-6.1-sol", "-o", str(meta / "final_message.md"), "-"]
                # Values the worker itself inherited never reach an Agent on OpenAI.
                with patch.dict(os.environ, {"PCR_CODEX_TRANSPORT": "app-server", "CODEX_HOME": str(real),
                                             codex_app_server.CONTEXT_WINDOW_ENV: "1000",
                                             codex_app_server.COMPACT_PROMPT_ENV: "1",
                                             codex_app_server.LOCAL_COMPACTION_ENV: "1"}), \
                     patch.object(app, "resolve_codex_executable", return_value="codex"), \
                     patch.object(app.asyncio, "create_subprocess_exec", AsyncMock(side_effect=spawn)):
                    await app.run_one_agent(1, workspace, meta, home, "input", command)
                self.assertTrue(launched, "the Agent process was not launched")
                self.assertEqual(launched.get(codex_app_server.CONTEXT_WINDOW_ENV), window)
                self.assertEqual(launched.get(codex_app_server.COMPACT_PROMPT_ENV), compact)
                self.assertEqual(launched.get(codex_app_server.LOCAL_COMPACTION_ENV), compact)


class _ShiftedTime:
    """``time`` module stand-in whose monotonic clock runs ``skew`` seconds ahead."""

    def __init__(self, skew: float) -> None:
        self._skew = skew

    def monotonic(self) -> float:
        return time.monotonic() + self._skew

    def __getattr__(self, name: str) -> object:
        return getattr(time, name)


@contextlib.contextmanager
def clocks_advanced_by(seconds: float):
    """Let ``seconds`` elapse instantly for the running loop and codex_app_server.

    Timers already armed on the loop (asyncio.timeout, wait_for, call_later)
    become due at once and codex_app_server's ``time.monotonic()`` deadlines
    see the same jump, so a deadline test needs no real sleeping.
    """
    loop = asyncio.get_running_loop()
    real_time = loop.time
    # The debug-mode test loop times each callback with loop.time(); raise its
    # slow-callback threshold so the jump itself is not reported as a stall.
    with patch.object(loop, "time", lambda: real_time() + seconds), \
            patch.object(loop, "slow_callback_duration", loop.slow_callback_duration + seconds), \
            patch.object(codex_app_server, "time", _ShiftedTime(seconds)):
        yield


class LiveInstructionTests(unittest.IsolatedAsyncioTestCase):
    def process(self):
        process = MagicMock()
        process.pid = 12345
        process.stdin.drain = AsyncMock()
        process.wait = AsyncMock(return_value=0)
        process.returncode = None
        return process

    def requests(self, process):
        return [json.loads(call.args[0]) for call in process.stdin.write.call_args_list]

    async def test_guidance_is_application_context_on_start_and_cold_resume(self):
        for resume in (False, True):
            with self.subTest(resume=resume), tempfile.TemporaryDirectory() as tmp:
                process = self.process()
                process.stdout.readuntil = AsyncMock(side_effect=[
                    b'{"id":1,"result":{"userAgent":"Codex Desktop/0.159.2 (test)"}}\n',
                    b'{"id":2,"result":{"thread":{"id":"session"}}}\n',
                    b'{"id":3,"result":{"turn":{"id":"turn"}}}\n',
                    b'{"method":"item/completed","params":{"threadId":"session","turnId":"turn","item":{"type":"agentMessage","id":"answer","text":"done","phase":"final_answer"}}}\n',
                    b'{"method":"turn/completed","params":{"threadId":"session","turn":{"id":"turn","status":"completed"}}}\n',
                ])
                output = Path(tmp) / "final.md"
                command = ["codex", "exec", *(["resume", "session"] if resume else []),
                    "-c", 'model_reasoning_effort="high"', "-m", "test-model",
                    "--sandbox", "workspace-write", "--ask-for-approval", "on-request",
                    "-o", str(output), "-"]
                with patch.object(codex_app_server.asyncio, "create_subprocess_exec",
                        AsyncMock(return_value=process)) as spawn, \
                     patch.object(codex_app_server.asyncio, "timeout", create=True,
                        side_effect=AssertionError("No preparation deadline")), \
                     patch.dict(os.environ, {"PCR_CODEX_RESUME_LOCK": ""}), \
                     contextlib.redirect_stdout(io.StringIO()) as events:
                    self.assertEqual(await codex_app_server.run(command, "original input",
                        additional_developer_instructions="PCR stage and isolation guidance."), 0)
                spawn.assert_awaited_once()
                requests = self.requests(process)
                self.assertEqual([value["method"] for value in requests], [
                    "initialize", "initialized",
                    "thread/resume" if resume else "thread/start", "turn/start"])
                settings = requests[2]["params"]
                self.assertNotIn("developerInstructions", settings)
                self.assertEqual(settings["model"], "test-model")
                self.assertEqual(settings["sandbox"], "workspace-write")
                self.assertEqual(settings["approvalPolicy"], "on-request")
                self.assertEqual(requests[-1]["params"]["input"][0]["text"], "original input")
                self.assertEqual(requests[-1]["params"]["additionalContext"], {
                    "parallel_codex_runner": {"kind": "application",
                        "value": "PCR stage and isolation guidance."}})
                self.assertIn('"phase": "resuming"' if resume else '"phase": "creating_thread"', events.getvalue())
                self.assertEqual(output.read_text(), "done")
                self.assertNotIn("model_context_window", settings.get("config") or {})
                self.assertNotIn("compact_prompt", settings.get("config") or {})

    async def test_custom_provider_settings_reach_new_and_resumed_threads(self):
        for resume in (False, True):
            with self.subTest(resume=resume), tempfile.TemporaryDirectory() as tmp:
                process = self.process()
                process.stdout.readuntil = AsyncMock(side_effect=[
                    b'{"id":1,"result":{"userAgent":"Codex Desktop/0.165.0 (test)"}}\n',
                    b'{"id":2,"result":{"thread":{"id":"session"}}}\n',
                    b'{"id":3,"result":{"turn":{"id":"turn"}}}\n',
                    b'{"method":"item/completed","params":{"threadId":"session","turnId":"turn","item":{"type":"agentMessage","id":"answer","text":"done","phase":"final_answer"}}}\n',
                    b'{"method":"turn/completed","params":{"threadId":"session","turn":{"id":"turn","status":"completed"}}}\n',
                ])
                command = ["codex", "exec", *(["resume", "session"] if resume else []), "-m", "gpt-6.1-sol",
                           "-o", str(Path(tmp) / "final.md"), "-"]
                with patch.object(codex_app_server.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)), \
                     patch.dict(os.environ, {"PCR_CODEX_RESUME_LOCK": "",
                                             codex_app_server.CONTEXT_WINDOW_ENV: "500000",
                                             codex_app_server.COMPACT_PROMPT_ENV: "1"}), \
                     contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(await codex_app_server.run(command, "original input",
                        additional_developer_instructions="PCR guidance."), 0)
                thread = self.requests(process)[2]
                self.assertEqual(thread["method"], "thread/resume" if resume else "thread/start")
                self.assertEqual(thread["params"]["config"]["model_context_window"], 500000)
                self.assertEqual(thread["params"]["config"]["compact_prompt"], codex_app_server.COMPACT_PROMPT)

    async def run_turn_with(self, lines: list[bytes], *, local_compaction: bool = True, tool_seconds: float = 0.0):
        """Run one adapter turn on these native messages after the start handshake.

        By default a started tool counts as long-running at once, since these
        messages arrive without delay.
        """
        process = self.process()
        process.stdout.readuntil = AsyncMock(side_effect=[
            b'{"id":1,"result":{"userAgent":"Codex Desktop/0.165.0 (test)"}}\n',
            b'{"id":2,"result":{"thread":{"id":"session"}}}\n',
            b'{"id":3,"result":{"turn":{"id":"turn"}}}\n',
            *lines,
            b'{"method":"item/completed","params":{"threadId":"session","turnId":"turn","item":{"type":"agentMessage","id":"answer","text":"done","phase":"final_answer"}}}\n',
            b'{"method":"turn/completed","params":{"threadId":"session","turn":{"id":"turn","status":"completed"}}}\n',
        ])
        environment = {"PCR_CODEX_RESUME_LOCK": ""}
        if local_compaction:
            environment[codex_app_server.LOCAL_COMPACTION_ENV] = "1"
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(codex_app_server.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)), \
             patch.object(codex_app_server, "GUIDANCE_TOOL_SECONDS", tool_seconds), \
             patch.dict(os.environ, environment), contextlib.redirect_stdout(io.StringIO()) as events:
            code = await codex_app_server.run(["codex", "exec", "-o", str(Path(tmp) / "final.md"), "-"],
                                              "original input", additional_developer_instructions="PCR guidance.")
        injections = [r for r in self.requests(process) if r.get("method") == "thread/inject_items"]
        return code, injections, events.getvalue()

    COMPACTED = b'{"method":"item/completed","params":{"threadId":"session","turnId":"turn","item":{"type":"contextCompaction","id":"c1"}}}\n'
    TOOL_STARTED = b'{"method":"item/started","params":{"threadId":"session","turnId":"turn","item":{"type":"commandExecution","id":"x1","command":"ls","status":"inProgress"}}}\n'
    TOOL_COMPLETED = b'{"method":"item/completed","params":{"threadId":"session","turnId":"turn","item":{"type":"commandExecution","id":"x1","command":"ls","status":"completed","exitCode":0}}}\n'

    async def test_guidance_a_local_compaction_dropped_returns_with_the_next_tool_call(self):
        # Regression: on the fox relay a local compaction removed PCR's turn guidance
        # for the rest of a turn that ran about ten hours.
        code, injections, _ = await self.run_turn_with([self.COMPACTED, self.TOOL_STARTED])
        self.assertEqual(code, 0)
        self.assertEqual(len(injections), 1)
        params = injections[0]["params"]
        self.assertEqual(params["threadId"], "session")
        [item] = params["items"]
        self.assertEqual((item["type"], item["role"]), ("message", "developer"))
        text = item["content"][0]["text"]
        self.assertTrue(text.startswith("<parallel_codex_runner>" + codex_app_server.GUIDANCE_AFTER_COMPACTION))
        self.assertTrue(text.endswith("PCR guidance.</parallel_codex_runner>"))

    async def test_guidance_is_not_injected_without_a_local_compaction_or_a_following_tool_call(self):
        cases = {"no compaction": ([self.TOOL_STARTED], True),
                 "compaction then the final answer": ([self.COMPACTED], True),
                 "server-side compaction": ([self.COMPACTED, self.TOOL_STARTED], False),
                 "another turn's compaction": ([self.COMPACTED.replace(b'"turn"', b'"old"'), self.TOOL_STARTED], True)}
        for name, (lines, local) in cases.items():
            with self.subTest(name):
                code, injections, _ = await self.run_turn_with(lines, local_compaction=local)
                self.assertEqual((code, injections), (0, []))

    async def test_a_command_still_running_from_before_the_compaction_does_not_carry_the_guidance(self):
        # A background command keeps its item open while the model moves on, so it
        # says nothing about whether another model request will follow.
        background = self.TOOL_STARTED.replace(b'"x1"', b'"bg"')
        code, injections, _ = await self.run_turn_with([background, self.COMPACTED])
        self.assertEqual((code, injections), (0, []))

    async def test_a_tool_that_finishes_at_once_never_carries_the_guidance(self):
        # Codex would hold guidance that arrives after such a tool until the final
        # answer and then add a round whose answer replaces the Agent's.
        code, injections, _ = await self.run_turn_with(
            [self.COMPACTED, self.TOOL_STARTED, self.TOOL_COMPLETED],
            tool_seconds=codex_app_server.GUIDANCE_TOOL_SECONDS)
        self.assertEqual((code, injections), (0, []))

    async def test_a_codex_that_refuses_the_injection_keeps_its_turn(self):
        code, injections, events = await self.run_turn_with([
            self.COMPACTED, self.TOOL_STARTED,
            b'{"id":4,"error":{"code":-32601,"message":"Method not found"}}\n',
            self.COMPACTED, self.TOOL_STARTED.replace(b'"x1"', b'"x2"')])
        self.assertEqual(code, 0)
        self.assertEqual(len(injections), 1)
        self.assertIn('"status": "not_restored"', events)

    async def test_pending_initialization_or_resume_is_cancellable_without_submission(self):
        for pending_initialize in (True, False):
            with self.subTest(pending_initialize=pending_initialize):
                process = self.process()
                preparing = asyncio.Event()
                count = 0

                async def read():
                    nonlocal count
                    count += 1
                    if count == 1 and not pending_initialize:
                        return b'{"id":1,"result":{"userAgent":"codex_cli_rs/0.159.2"}}\n'
                    preparing.set()
                    await asyncio.Event().wait()

                process.stdout.readuntil = read
                with patch.object(codex_app_server.asyncio, "create_subprocess_exec",
                        AsyncMock(return_value=process)) as spawn, \
                     patch.dict(os.environ, {"PCR_CODEX_RESUME_LOCK": ""}), \
                     contextlib.redirect_stdout(io.StringIO()):
                    task = asyncio.create_task(codex_app_server.run(
                        ["codex", "exec", "resume", "session", "-o", "/tmp/unused-final.md", "-"], "original input",
                        additional_developer_instructions="PCR guidance."))
                    try:
                        await asyncio.wait_for(preparing.wait(), 1)
                        await asyncio.sleep(0.02)
                        self.assertFalse(task.done())
                    finally:
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                self.assertEqual([r["method"] for r in self.requests(process)],
                    ["initialize"] if pending_initialize else ["initialize", "initialized", "thread/resume"])
                spawn.assert_awaited_once()
                process.stdin.close.assert_called_once()

    async def test_startup_can_finish_after_the_old_fifteen_second_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            process = self.process()
            preparing, release = asyncio.Event(), asyncio.Event()
            messages = iter([
                {"id": 1, "result": {"userAgent": "codex_cli_rs/0.159.2"}},
                {"id": "approval", "method": "item/commandExecution/requestApproval", "params": {}},
                {"id": 2, "result": {"thread": {"id": "session"}}},
                {"id": 3, "result": {"turn": {"id": "turn"}}},
                {"method": "item/completed", "params": {"threadId": "session", "turnId": "turn",
                    "item": {"id": "answer", "type": "agentMessage", "text": "done", "phase": "final_answer"}}},
                {"method": "turn/completed", "params": {"threadId": "session",
                    "turn": {"id": "turn", "status": "completed"}}},
            ])

            async def read():
                message = next(messages)
                if message.get("id") == 2:
                    preparing.set()
                    await release.wait()
                return json.dumps(message).encode() + b"\n"

            process.stdout.readuntil = read
            output = Path(tmp) / "final.md"
            with patch.object(codex_app_server.asyncio, "create_subprocess_exec",
                    AsyncMock(return_value=process)) as spawn, contextlib.redirect_stdout(io.StringIO()):
                task = asyncio.create_task(codex_app_server.run(
                    ["codex", "exec", "-o", str(output), "-"], "original input",
                    additional_developer_instructions="PCR guidance."))
                try:
                    await asyncio.wait_for(preparing.wait(), 1)
                    # Pass the old 15-second startup deadline without sleeping
                    # through it; the clocks stay advanced (never rewound) until
                    # the run finishes.
                    with clocks_advanced_by(15.1):
                        # Real time for due timers to fire and the startup poll to cycle.
                        await asyncio.sleep(0.5)
                        self.assertFalse(task.done())
                        self.assertNotIn("turn/start", [value.get("method") for value in self.requests(process)])
                        release.set()
                        self.assertEqual(await asyncio.wait_for(task, 1), 0)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            spawn.assert_awaited_once()
            requests = self.requests(process)
            self.assertEqual([value.get("method") for value in requests if "method" in value],
                ["initialize", "initialized", "thread/start", "turn/start"])
            rejected = next(value for value in requests if value.get("id") == "approval")
            self.assertEqual(rejected["error"]["code"], -32601)
            self.assertEqual(output.read_text(), "done")

    async def test_thread_start_or_resume_config_errors_never_fall_back(self):
        for resume in (False, True):
            with self.subTest(resume=resume):
                process = self.process()
                process.stdout.readuntil = AsyncMock(side_effect=[
                    b'{"id":1,"result":{"userAgent":"codex_cli_rs/0.159.2"}}\n',
                    b'{"id":2,"error":{"message":"invalid project config"}}\n',
                ])
                with patch.object(codex_app_server.asyncio, "create_subprocess_exec",
                        AsyncMock(return_value=process)) as spawn, \
                     patch.dict(os.environ, {"PCR_CODEX_RESUME_LOCK": ""}), \
                     contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, "invalid project config"):
                    await codex_app_server.run(["codex", "exec", *(["resume", "session"] if resume else []),
                        "-o", "/tmp/unused-final.md", "-"],
                        "original input", additional_developer_instructions="PCR guidance.")
                spawn.assert_awaited_once()
                self.assertNotIn("turn/start", [r["method"] for r in self.requests(process)])

    async def test_unrecognized_initialize_cannot_bypass_instruction_preservation(self):
        process = self.process()
        process.stdout.readuntil = AsyncMock(return_value=b'{"id":1,"error":{"message":"unsupported"}}\n')
        with patch.object(codex_app_server.asyncio, "create_subprocess_exec",
                AsyncMock(return_value=process)) as spawn, \
             contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
            await codex_app_server.run(["codex", "exec", "-o", "/tmp/unused-final.md", "-"],
                "original input", additional_developer_instructions="PCR guidance.")
        spawn.assert_awaited_once()

    async def test_unknown_or_old_server_cannot_silently_ignore_turn_guidance(self):
        for identity in ("codex", "codex_cli_rs/0.159.1", "Codex Desktop/0.158.0 (test)",
                         "codex/0.159.2-rc.1", "codex/0.169.0-alpha.", "codex/0.169.0garbage"):
            with self.subTest(identity=identity):
                process = self.process()
                process.stdout.readuntil = AsyncMock(return_value=json.dumps({
                    "id": 1, "result": {"userAgent": identity}}).encode() + b"\n")
                with patch.object(codex_app_server.asyncio, "create_subprocess_exec",
                        AsyncMock(return_value=process)) as spawn, \
                     contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, "No input was submitted"):
                    await codex_app_server.run(["codex", "exec", "-o", "/tmp/unused-final.md", "-"],
                        "original input", additional_developer_instructions="PCR guidance.")
                spawn.assert_awaited_once()
                self.assertEqual([r["method"] for r in self.requests(process)], ["initialize"])

    def test_supported_release_versions(self):
        for identity in ("codex_cli_rs/0.159.2", "Codex Desktop/0.159.2 (macOS)",
                         "codex_cli_rs/0.160.0 (linux)", "codex_cli_rs/1.0.0",
                         "parallel_codex_runner/0.169.0-alpha.11.1 (Mac OS; arm64)",
                         "codex/0.160.0-rc.2+nightly.3", "codex/0.159.2+build.8"):
            codex_app_server.require_application_context_support(identity)


if __name__ == "__main__":
    unittest.main()
