"""Exercise navigation, recovery and message delivery without a live account.

The Swift client speaks its normal protocol over a private Unix socket. The
delivery case runs real PCR workers against a local, deterministic Codex fixture.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from unittest.mock import Mock, patch
from uuid import uuid4


REPO = Path(__file__).resolve().parents[1]
MAC = REPO / "apps" / "macos"


def write_history(home: Path, workspace: Path, name: str, turns: int) -> dict:
    session = str(uuid4())
    rollout = home / "sessions" / f"rollout-{session}.jsonl"
    rollout.parent.mkdir(parents=True, exist_ok=True)
    records = [{"type": "session_meta", "payload": {"id": session, "cwd": str(workspace)}}]
    ids, messages = [], []
    for turn in range(turns):
        records.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": f"{name}-{turn}"}})
        for role in ("user", "agent"):
            text = f"{name} {role} history {turn:03d}."
            ids.append(f"history:{session}:{len(records)}")
            messages.append(text)
            records.append({"type": "event_msg", "payload": {"type": f"{role}_message", "message": text}})
    rollout.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute("CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, cwd TEXT, rollout_path TEXT, title TEXT)")
        db.execute("INSERT INTO threads VALUES (?, ?, ?, ?)", (session, str(workspace), str(rollout), name))
    return {"session": session, "lines": len(records), "ids": ids, "messages": messages}


def prepare(root: Path, *, long_history: bool) -> list[dict]:
    # Reuse the ordinary execution fixture. Start a new manager afterwards
    # so the client cannot borrow any warm read cache from fixture creation.
    from test_plugin_runtime import PluginRunManagerTests
    from parallel_codex_runner_core.plugin_runtime import PluginRunManager
    from parallel_codex_runner_core.remote.controller import RemoteController

    fixture = PluginRunManagerTests()
    state = root / "state"
    controller = RemoteController(state_dir=state, manager=PluginRunManager(
        state / "plugin", run_maintenance=False, retain_history=True))
    manager = controller.manager
    destinations = []
    try:
        turns_per_workspace = (128, 512, 2048) if long_history else (2, 4, 3)
        for name, turns in zip(("Orchard", "Harbour", "Summit"), turns_per_workspace, strict=True):
            work = root / name
            work.mkdir()
            completed = fixture.start_completed_run(work, manager, num_agents=4)
            directory = work / "workspace"
            history = write_history(root / "codex", directory, name, turns)
            key = controller.registry.register(str(directory), name=name, select=False)["workspace"]["workspace_id"]
            run_id = completed["run_id"]
            controller.registry.update_context(key, run_id=run_id)
            with manager._lock:
                run = manager._runs[run_id]
                run.prompt = f"Today's {name} itinerary"
                run.config.update(resume_session_id=history["session"], resume_rollout_line_count=history["lines"])
                answers = []
                for number, result in sorted(run.results.items()):
                    marker = f"{name} itinerary number {number}."
                    Path(result["final_message"]).write_text(f"**{name}**\n\n{marker}\n", encoding="utf-8")
                    answers.append(marker)
                manager._save_state_locked(changed_run_ids={run_id})
            destinations.append(dict(workspaceID=key, runID=run_id, historyIDs=history["ids"],
                                     messages=history["messages"], answers=answers))
    finally:
        controller.close()
        manager.close()
    return destinations


def isolate(root: Path) -> None:
    for key in tuple(os.environ):
        if key.startswith(("PCR_", "PCRD_", "OPENAI_", "CODEX_", "XDG_")):
            del os.environ[key]
    home = root / "home"
    home.mkdir()
    os.environ.update(HOME=str(home), CFFIXED_USER_HOME=str(home), CODEX_HOME=str(root / "codex"),
                      PCR_NAVIGATION_FIXTURE=str(root))


@contextmanager
def swift_fixture(name: str, **environment: str):
    """Bound the lifetime of the test client and its SwiftPM helpers."""
    command = ["swift", "test", "--skip-build", "--disable-automatic-resolution",
               "--disable-xctest", "--enable-swift-testing", "--no-parallel", "--filter", name]
    with subprocess.Popen(command, cwd=MAC, env={**os.environ, **environment},
                          start_new_session=True) as test:
        try:
            yield test
        finally:
            if test.poll() is None:
                # This session contains only the client started above. Never
                # look up or signal a running app or daemon by its name.
                with suppress(ProcessLookupError):
                    os.killpg(test.pid, signal.SIGTERM)
                try:
                    test.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(test.pid, signal.SIGKILL)


def measure(root: Path, *, long_history: bool = False) -> None:
    from parallel_codex_runner_core.remote.controller import RemoteController
    from parallel_codex_runner_core.remote.ipc import PcrdServer

    destinations = prepare(root, long_history=long_history)
    (root / "expected.json").write_text(json.dumps(destinations), encoding="utf-8")
    controller = RemoteController(state_dir=root / "state")
    # The sidebar polls usage on its own. Do not even launch a local Codex
    # process for that request, regardless of which tools are on PATH.
    controller.codex_usage.read = Mock(return_value={"status": "unavailable", "limits": []})
    server = PcrdServer(root / "s", controller, token_path=root / "t")
    server.start_thread()
    try:
        with swift_fixture("isolatedWorkspaceAndAgentClicks",
                           PCR_VERIFY_SCROLL="1" if long_history else "0") as test:
            # Allow time to scroll thousands of rows. The client enforces
            # the same one-second deadline on each click in both suites.
            if test.wait(timeout=180 if long_history else 60):
                raise RuntimeError("Client navigation test failed")
        results = json.loads((root / "measurements.json").read_text(encoding="utf-8"))
        counts = {
            "workspace": 2 * len(destinations),
            "agent": 2 * sum(len(item["answers"]) for item in destinations),
        }
        for kind, count in counts.items():
            times = [round(row["ms"], 1) for row in results if row["kind"] == kind]
            if len(times) != count:
                raise RuntimeError(f"Expected {count} {kind} measurements, received {len(times)}")
            print(f"Local {kind} clicks, milliseconds: {times}")
    finally:
        server.close()


def measure_delivery(root: Path) -> None:
    from parallel_codex_runner_core.remote.controller import RemoteController
    from parallel_codex_runner_core.remote.daemon import start_local_delivery
    from parallel_codex_runner_core.remote.ipc import PcrdServer

    workspace = root / "workspace"
    workspace.mkdir()
    (root / "scope").write_text("isolated-offline-app-server", encoding="utf-8")
    (root / "codex").mkdir()
    # A dummy value satisfies PCR's local account-selection check. It has no
    # account identity, no refresh token and cannot authorize a network call.
    (root / "codex" / "auth.json").write_text(json.dumps({
        "auth_mode": "chatgpt", "tokens": {"access_token": "offline-fixture"},
    }), encoding="utf-8")
    binary = root / "home" / ".local" / "bin" / "codex"
    binary.parent.mkdir(parents=True)
    tool = shlex.join([sys.executable, "-I", str(REPO / "tests/fixtures/codex_delivery.py"), str(root)])
    binary.write_text(f'#!/bin/sh\nexec {tool} "$@"\n', encoding="utf-8")
    binary.chmod(0o700)
    os.environ["PATH"] = str(binary.parent) + os.pathsep + os.environ["PATH"]
    os.environ["PCR_CODEX_AUTH_SOURCE"] = str(root / "codex")
    controller = RemoteController(state_dir=root / "state")
    controller.registry.register(str(workspace), name="Delivery test", select=True)
    server = PcrdServer(root / "s", controller, token_path=root / "t")
    server.start_thread()
    try:
        start_local_delivery(server)
        with swift_fixture("isolatedProviderSubmissionReachesNativeConversation",
                           PCR_ISOLATED_PROVIDER_PROBE=str(root), PCR_ISOLATED_PROVIDER_QUEUE_PROBE="1") as test:
            if test.wait(timeout=60):
                raise RuntimeError("Client submission test failed")
        results = json.loads((root / "measurements.json").read_text(encoding="utf-8"))
        if [row["kind"] for row in results] != ["new", "followup", "queued"] or any(
                row["source"] != "offline fixture" or not row["under10s"] for row in results):
            raise RuntimeError("Incomplete delivery results")
        sent = [json.loads(line) for line in (root / "submissions.jsonl").read_text().splitlines()]
        expected = ["PCR_READY_NEW", "PCR_READY_FOLLOWUP", "PCR_READY_QUEUED"]
        if [s["reply"] for s in sent] != expected:
            raise RuntimeError("Messages were duplicated, lost or reordered")
        for index, row in enumerate(sent):
            if row["resumed"] != (index > 0) or row["history"] != expected[:index]:
                raise RuntimeError(f"Unexpected conversation at turn {index + 1}: {row}")
        if sent[-1]["started"] < results[-1]["originalDeadlineEpochMs"]:
            raise RuntimeError("Queued follow-up started before the original countdown expired")
        print("Offline submission to visible text, milliseconds:",
              {row["kind"]: round(row["seconds"] * 1000, 1) for row in results})
    finally:
        # These workers normally outlive pcrd. Only reap children of this
        # fixture's private manager, never search for a process by name.
        manager = controller.manager
        with manager._lock:
            children = tuple(manager._worker_processes.values())
        server.close()
        for child in children:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def check_reconnect(root: Path) -> None:
    """Restart only this fixture's daemon and drop its second subscription."""
    from parallel_codex_runner_core.remote.controller import RemoteController
    from parallel_codex_runner_core.remote.ipc import PcrdServer

    def start(state: str) -> PcrdServer:
        controller = RemoteController(state_dir=root / state)
        controller.codex_usage.read = Mock(return_value={"status": "unavailable", "limits": []})
        daemon = PcrdServer(root / "r", controller, token_path=root / "rt")
        daemon.start_thread()
        return daemon

    def register(daemon: PcrdServer, name: str) -> None:
        directory = root / "reconnect-projects" / name
        directory.mkdir(parents=True)
        daemon.controller.registry.register(str(directory), name=name, select=False)

    def wait_signal(test: subprocess.Popen, name: str) -> None:
        deadline = time.monotonic() + 20
        while not (root / name).is_file():
            if test.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"Client did not reach the {name} stage of the reconnect test")
            time.sleep(0.01)

    server = start("original")
    try:
        for name in ("Before", "Earlier", "Oldest"):
            register(server, name)
        with swift_fixture("isolatedDaemonRestartRestoresLiveWorkspaceUpdates",
                           PCR_RECONNECT_FIXTURE=str(root)) as test:
            wait_signal(test, "restart")
            server.close()
            server = None
            (root / "rt").unlink(missing_ok=True)
            server = start("restored")
            wait_signal(test, "live")
            register(server, "Restored")
            wait_signal(test, "break")
            server.controller.state_db.broker.close_all()
            register(server, "While offline")
            if test.wait(timeout=30):
                raise RuntimeError("Client did not resume its subscription")
    finally:
        if server is not None:
            server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-build", action="store_true", help="Reuse the freshly built macOS test bundles")
    focus = parser.add_mutually_exclusive_group()
    focus.add_argument("--reconnect-only", action="store_true", help="Only exercise isolated daemon restarts")
    focus.add_argument("--delivery-only", action="store_true", help="Only exercise offline message delivery")
    focus.add_argument("--clicks-only", action="store_true", help="Only exercise workspace and Agent clicks")
    focus.add_argument("--long-history", action="store_true",
                       help="Time clicks in longer conversations, then scroll through every message")
    args = parser.parse_args()
    if not args.skip_build:
        subprocess.run(["./scripts/build-conversation.sh"], cwd=MAC, check=True)
        subprocess.run(["swift", "build", "--build-tests"], cwd=MAC, check=True)
    sys.path[:0] = [str(REPO / "src"), str(REPO / "tests")]
    checks = [measure, check_reconnect, measure_delivery]
    if args.long_history:
        checks = [lambda root: measure(root, long_history=True)]
    elif args.clicks_only:
        checks = [measure]
    elif args.reconnect_only:
        checks = [check_reconnect]
    elif args.delivery_only:
        checks = [measure_delivery]
    for check in checks:
        # Unix sockets need short paths. Each check gets a fresh home and
        # state database so one failure cannot leak a workspace into another.
        with tempfile.TemporaryDirectory(prefix="pcr-nav-", dir="/tmp") as temp, patch.dict(os.environ):
            root = Path(temp).resolve()
            isolate(root)
            check(root)
