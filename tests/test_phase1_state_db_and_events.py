from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from parallel_codex_runner_core.conversation_service import ConversationApplicationService
from parallel_codex_runner_core.conversation_state import ConversationStateStore
from parallel_codex_runner_core.plugin.events import EventLog
from parallel_codex_runner_core.plugin.lifecycle import spawn_worker
from parallel_codex_runner_core.plugin.state import JsonStateStore, ManagedRun
from parallel_codex_runner_core.plugin_runtime import PluginRunManager
from parallel_codex_runner_core.remote.follow_up_queue import FollowUpQueueStore
from parallel_codex_runner_core.remote.journal import CommandJournal
from parallel_codex_runner_core.remote.protocol import RemoteRequest
from parallel_codex_runner_core.remote.workspace_registry import WorkspaceRegistry
from parallel_codex_runner_core.state_db import (
    DEFAULT_STATE_DB_NAME,
    PCRStateDB,
    STATE_DB_DIR_ENV,
    STATE_DB_ENV,
    discover_state_db_path,
    record_state_db_pointer,
)


class StateDirectoryIsolationTests(unittest.TestCase):
    def test_inherited_database_cannot_capture_an_unrelated_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            foreign = root / "parent.db"
            local = root / "nested"
            for owner in ("", str(root / "parent")):
                with self.subTest(owner=owner), mock.patch.dict(
                    os.environ, {STATE_DB_ENV: str(foreign), STATE_DB_DIR_ENV: owner}
                ):
                    store = JsonStateStore(local)
                    self.addCleanup(store.close)
                    self.assertFalse(store.uses_sqlite)
                    self.assertFalse(foreign.exists())
                    self.assertIsNone(discover_state_db_path(local))

    def test_worker_binding_survives_a_pointer_change_but_does_not_spread(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
            "parallel_codex_runner_core.plugin.lifecycle.subprocess.Popen"
        ) as popen:
            root = Path(tmp).resolve()
            owner, other = root / "one", root / "two"
            database = root / "owner.db"
            record_state_db_pointer(owner, database)
            run_id = "pcr-20260713T120000Z-1234abcd"
            spawn_worker(owner, run_id, "initial", {"run": {}})
            env = popen.call_args.kwargs["env"]
            self.assertEqual(env[STATE_DB_DIR_ENV], str(owner))
            self.assertEqual(env[STATE_DB_ENV], str(database))
            with mock.patch.dict(os.environ, env, clear=True):
                record_state_db_pointer(owner, root / "new.db")
                self.assertEqual(discover_state_db_path(owner), database)
                spawn_worker(other, run_id, "initial", {"run": {}})
                clean = popen.call_args.kwargs["env"]
                self.assertNotIn(STATE_DB_ENV, clean)
                self.assertNotIn(STATE_DB_DIR_ENV, clean)
                record_state_db_pointer(other, root / "other.db")
                self.assertEqual(discover_state_db_path(other), root / "other.db")


class Phase1StateDBTests(unittest.TestCase):
    def test_wal_mode_transactions_rollback_and_monotonic_revisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / DEFAULT_STATE_DB_NAME
            db = PCRStateDB(db_path)
            try:
                with db.read_connection() as conn:
                    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")
                self.assertEqual(db.current_revision(), 0)

                sub = db.broker.subscribe()
                # Rolled-back transaction must NOT publish events or advance revision.
                with self.assertRaises(RuntimeError):
                    with db.transaction() as conn:
                        db.emit_event_unlocked(conn, kind="run.created", run_id="r-rollback")
                        raise RuntimeError("abort")
                self.assertEqual(db.current_revision(), 0)
                events, resync, closed = sub.drain(timeout=0.0)
                self.assertEqual(events, [])
                self.assertFalse(resync)
                self.assertFalse(closed)

                # Committed transaction emits monotonic revision and notifies subscriber.
                ev1 = db.emit_event(kind="workspace.updated", workspace_id="ws-1", payload={"a": 1})
                ev2 = db.emit_event(kind="run.created", workspace_id="ws-1", run_id="pcr-1", payload={"b": 2})
                self.assertEqual(ev1.revision, 1)
                self.assertEqual(ev2.revision, 2)
                self.assertEqual(db.current_revision(), 2)
                received, resync, _ = sub.drain(timeout=0.2)
                self.assertFalse(resync)
                self.assertEqual([e.revision for e in received], [1, 2])

                # Filtered since query works accurately.
                filtered, latest, resync_req = db.events_since(0, kinds=["run.created"])
                self.assertEqual(latest, 2)
                self.assertFalse(resync_req)
                self.assertEqual([e.run_id for e in filtered], ["pcr-1"])
                sub.close()
            finally:
                db.close()

    def test_concurrent_wal_readers_and_writers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = PCRStateDB(Path(tmp) / DEFAULT_STATE_DB_NAME)
            errors: list[Exception] = []
            stop = threading.Event()

            def writer(worker_id: int) -> None:
                try:
                    for i in range(25):
                        db.emit_event(
                            kind="run.updated",
                            run_id=f"run-{worker_id}-{i}",
                            payload={"seq": i},
                        )
                except Exception as exc:
                    errors.append(exc)

            def reader() -> None:
                try:
                    while not stop.is_set():
                        rev = db.current_revision()
                        db.events_since(max(0, rev - 10), limit=20)
                except Exception as exc:
                    errors.append(exc)

            try:
                readers = [threading.Thread(target=reader) for _ in range(3)]
                writers = [threading.Thread(target=writer, args=(idx,)) for idx in range(4)]
                for t in readers + writers:
                    t.start()
                for t in writers:
                    t.join(timeout=15)
                stop.set()
                for t in readers:
                    t.join(timeout=5)
                self.assertEqual(errors, [])
                self.assertEqual(db.current_revision(), 100)
            finally:
                db.close()

    def test_legacy_json_migration_preserves_all_five_stores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            state_dir = root / "state"
            plugin_dir = state_dir / "plugin"
            conv_dir = state_dir / "conversation-state"
            cmd_dir = state_dir / "commands"
            for d in (state_dir, plugin_dir, conv_dir, cmd_dir):
                d.mkdir(parents=True, exist_ok=True)

            ws_id = "ws-legacy1234567890"
            (state_dir / "workspaces.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "revision": 7,
                        "selected_workspace_id": ws_id,
                        "workspaces": [
                            {
                                "workspace_id": ws_id,
                                "path": str(project.resolve()),
                                "name": "project",
                                "created_at": "2026-10-01T00:00:00+00:00",
                                "updated_at": "2026-10-01T00:00:00+00:00",
                                "last_opened_at": "2026-10-01T00:00:00+00:00",
                                "last_run_id": "pcr-20261001T000000Z-aabbccdd",
                                "last_resume_session_id": "sess-legacy",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            legacy_run = ManagedRun(
                run_id="pcr-20261001T000000Z-aabbccdd",
                prompt="legacy prompt",
                workspace=str(project.resolve()),
                config={"num_agents": 2},
                status="completed",
            )
            (plugin_dir / "runs.json").write_text(
                json.dumps({"version": 3, "runs": [legacy_run.to_dict()]}),
                encoding="utf-8",
            )
            (state_dir / "follow-up-queues.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "revision": 4,
                        "queues": {
                            ws_id: {
                                "workspace_id": ws_id,
                                "run_id": legacy_run.run_id,
                                "conversation_id": "turn-" + legacy_run.run_id,
                                "items": [
                                    {
                                        "id": "item-legacy-1",
                                        "prompt": "follow up later",
                                        "settings": {"sync_back": True},
                                        "attempt": 0,
                                    }
                                ],
                                "selected_agent": None,
                                "selection_source": None,
                                "state": "waiting",
                                "deadline": None,
                                "last_error": "",
                                "created_at": "2026-10-01T00:00:00+00:00",
                                "updated_at": "2026-10-01T00:00:00+00:00",
                                "generation": 2,
                                "last_completed_item_id": None,
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            req = RemoteRequest(
                action="runs.start",
                client_id="mac-app",
                command_id="cmd-legacy-1",
                body={"workspace_id": ws_id, "prompt": "legacy prompt"},
            )
            cmd_key = CommandJournal._key(req)
            (cmd_dir / ".store.json").write_text(json.dumps({"id": "store-legacy-id"}), encoding="utf-8")
            (cmd_dir / f"{cmd_key}.json").write_text(
                json.dumps(
                    {
                        "client_id": req.client_id,
                        "command_id": req.command_id,
                        "action": req.action,
                        "fingerprint": CommandJournal._fingerprint(req),
                        "started_at": "2026-10-01T00:00:00+00:00",
                        "finished_at": "2026-10-01T00:00:01+00:00",
                        "status": "completed",
                        "result": {"run_id": legacy_run.run_id},
                    }
                ),
                encoding="utf-8",
            )

            db = PCRStateDB(state_dir / DEFAULT_STATE_DB_NAME)
            try:
                registry = WorkspaceRegistry(state_dir / "workspaces.json", state_db=db)
                manager = PluginRunManager(plugin_dir, detached_workers=False, state_db=db)
                conv_service = ConversationApplicationService(manager, conv_dir, state_db=db)
                queue_store = FollowUpQueueStore(state_dir / "follow-up-queues.json", state_db=db)
                journal = CommandJournal(cmd_dir, state_db=db)

                # All 5 stores migrated seamlessly.
                ws_list = registry.list()
                self.assertEqual(ws_list["revision"], 7)
                self.assertEqual(ws_list["selected_workspace_id"], ws_id)
                self.assertEqual(ws_list["workspaces"][0]["workspace_id"], ws_id)

                # Detached worker discovery pointer points to unified DB.
                self.assertEqual(discover_state_db_path(plugin_dir), db.path)

                run_summary = manager.get_run(legacy_run.run_id)
                self.assertEqual(run_summary["prompt"], "legacy prompt")

                # Unified workspace_id: get_turn without workspace_id resolves canonical ws_id!
                turn_res = conv_service.get_turn(run_id=legacy_run.run_id)
                self.assertEqual(
                    turn_res["conversation_snapshot"]["workspace"]["workspace_id"],
                    ws_id,
                )

                q_res = queue_store.get(ws_id)
                self.assertEqual(q_res["revision"], 4)
                self.assertEqual(q_res["queue"]["items"][0]["id"], "item-legacy-1")

                self.assertEqual(journal.store_id, "store-legacy-id")
                receipt = journal.lookup(req)
                self.assertEqual(receipt["status"], "completed")
                self.assertEqual(receipt["result"]["run_id"], legacy_run.run_id)

                # Legacy JSON files remain untouched on disk for safe rollback.
                self.assertTrue((state_dir / "workspaces.json").exists())
                self.assertTrue((plugin_dir / "runs.json").exists())
                self.assertTrue((state_dir / "follow-up-queues.json").exists())
                manager.close()
            finally:
                db.close()

    def test_read_path_does_not_write_on_volatile_telemetry_ticks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "proj"
            project.mkdir()
            db = PCRStateDB(root / DEFAULT_STATE_DB_NAME)
            try:
                registry = WorkspaceRegistry(root / "workspaces.json", state_db=db)
                ws_id = registry.register(str(project))["workspace"]["workspace_id"]
                store = ConversationStateStore(root / "conv", state_db=db)

                base_run = {
                    "run_id": "pcr-20261002T000000Z-11223344",
                    "workspace": str(project.resolve()),
                    "prompt": "analyze performance",
                    "status": "running",
                    "created_at": "2026-10-02T00:00:00+00:00",
                    "updated_at": "2026-10-02T00:00:01+00:00",
                    "config": {"num_agents": 1},
                    "agents": [
                        {
                            "agent": 1,
                            "name": "AGENT-001",
                            "role": "candidate",
                            "status": "running",
                            "seconds": 1.2,
                            "activity": {
                                "state": "running",
                                "label": "Thinking",
                                "observed_at": "2026-10-02T00:00:01+00:00",
                            },
                        }
                    ],
                }
                snap1 = store.upsert_run(base_run, skip_volatile_write=True)
                self.assertEqual(snap1.workspace.workspace_id, ws_id)
                rev_after_first = int(db.get_meta("conv_revision", "0"))
                event_rev_after_first = db.current_revision()

                # Volatile telemetry tick: seconds, updated_at, activity.observed_at change.
                ticked_run = {
                    **base_run,
                    "updated_at": "2026-10-02T00:00:05+00:00",
                    "agents": [
                        {
                            **base_run["agents"][0],
                            "seconds": 5.8,
                            "activity": {
                                "state": "running",
                                "label": "Thinking",
                                "observed_at": "2026-10-02T00:00:05+00:00",
                            },
                        }
                    ],
                }
                snap2 = store.upsert_run(ticked_run, skip_volatile_write=True)
                self.assertEqual(snap2.candidates[0].seconds, 5.8)
                # ZERO SQLite write occurred on volatile read tick!
                self.assertEqual(int(db.get_meta("conv_revision", "0")), rev_after_first)
                self.assertEqual(db.current_revision(), event_rev_after_first)

                # Durable state transition (running -> success) DOES persist!
                completed_run = {
                    **ticked_run,
                    "status": "completed",
                    "agents": [
                        {
                            **ticked_run["agents"][0],
                            "status": "success",
                            "can_accept": True,
                        }
                    ],
                }
                store.upsert_run(completed_run, skip_volatile_write=True)
                self.assertGreater(int(db.get_meta("conv_revision", "0")), rev_after_first)
            finally:
                db.close()

    def test_reentrant_flock_wrappers_do_not_self_deadlock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_store = JsonStateStore(root / "plugin")
            with state_store.locked():
                with state_store.locked():
                    pass

            events = EventLog(root / "events")
            with events._locked("pcr-20261002T000000Z-11223344") as first:
                self.assertTrue(first)
                with events._locked("pcr-20261002T000000Z-11223344") as second:
                    self.assertTrue(second)

    def test_cleanup_run_storage_does_not_hold_global_manager_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            db = PCRStateDB(root / DEFAULT_STATE_DB_NAME)
            manager = PluginRunManager(
                root / "plugin",
                detached_workers=False,
                state_db=db,
            )
            try:
                run_id = "pcr-20261003T000000Z-deadbeef"
                run_root = root / "runs" / "20261003_000000_001"
                (run_root / "workspaces" / "agent_001").mkdir(parents=True)
                (run_root / "meta" / "agent_001").mkdir(parents=True)
                run = ManagedRun(
                    run_id=run_id,
                    prompt="cleanup test",
                    workspace=str(project.resolve()),
                    config={
                        "num_agents": 1,
                        "keep_workspaces": True,
                        "run_base": str(root / "runs"),
                    },
                    status="finalized",
                    finalized_agent=1,
                    run_root=str(run_root),
                    artifact_token="tok-1",
                )
                manager._artifacts.write_marker(run)
                with manager._lock:
                    manager._runs[run_id] = run
                    manager._save_state_locked(changed_run_ids={run_id})

                entered_cleanup = threading.Event()
                release_cleanup = threading.Event()
                real_cleanup = manager._cleanup_run_artifacts_locked

                def slow_cleanup(snapshot: ManagedRun, *, preserve_diffs: bool) -> None:
                    entered_cleanup.set()
                    release_cleanup.wait(timeout=5.0)
                    real_cleanup(snapshot, preserve_diffs=preserve_diffs)

                with mock.patch.object(
                    manager,
                    "_cleanup_run_artifacts_locked",
                    side_effect=slow_cleanup,
                ):
                    worker = threading.Thread(target=manager.cleanup_run_storage, args=(run_id,))
                    worker.start()
                    self.assertTrue(entered_cleanup.wait(timeout=2.0))
                    # Concurrent read MUST NOT block behind cleanup's disk I/O!
                    started = time.monotonic()
                    health = manager.health()
                    elapsed = time.monotonic() - started
                    self.assertTrue(health["ok"])
                    # A blocked read would wait out slow_cleanup's 5s hold.
                    self.assertLess(elapsed, 1.5)
                    release_cleanup.set()
                    worker.join(timeout=5.0)
                    self.assertFalse(worker.is_alive())
            finally:
                manager.close()
                db.close()


class Phase1EventStreamIpcTests(unittest.TestCase):
    def test_reconnected_stream_with_old_higher_revision_receives_the_next_event(self) -> None:
        from parallel_codex_runner_core.remote.controller import RemoteController
        from parallel_codex_runner_core.remote.ipc import PcrdClient, PcrdServer

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            controller = RemoteController(state_dir=root / "state")
            server = PcrdServer(root / "pcrd.sock", controller)
            thread = server.start_thread()
            client = PcrdClient(root / "pcrd.sock", timeout=3)
            frames = client.subscribe_events(since_revision=100_000, heartbeat_seconds=0.3)
            try:
                handshake = next(frames)["body"]
                revision = handshake["revision"]
                # The client retained a higher cursor from an earlier state
                # store. No old cursor should suppress changes in this store.
                event = controller.state_db.emit_event(kind="workspace.updated", workspace_id="after-restore")
                deadline = time.monotonic() + 1.5
                received = None
                while time.monotonic() < deadline:
                    frame = next(frames)
                    if frame["kind"] == "event":
                        received = frame["event"]
                        break
                self.assertEqual(received, event.to_mapping())
                self.assertTrue(handshake["resync_required"])
                self.assertGreater(event.revision, revision)
                page = controller.state_db.events_since_page(100_000)
                self.assertTrue(page.resync_required)
                self.assertEqual(page.next_revision, event.revision)
                self.assertEqual(page.events, [])
                self.assertFalse(controller.state_db.events_since_page(event.revision).resync_required)
            finally:
                frames.close()
                server.close()
                thread.join(timeout=2)

    def test_local_unix_socket_event_stream_and_events_since(self) -> None:
        from parallel_codex_runner_core.remote.controller import RemoteController
        from parallel_codex_runner_core.remote.ipc import PcrdClient, PcrdServer

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "proj"
            project.mkdir()
            controller = RemoteController(state_dir=root / "state")
            server = PcrdServer(root / "pcrd.sock", controller)
            thread = server.start_thread()
            stop_stream = threading.Event()
            received_frames: list[dict] = []
            handshake_ready = threading.Event()
            try:
                client = PcrdClient(root / "pcrd.sock", timeout=15.0)
                caps = client.request("system.capabilities", {})
                self.assertTrue(caps["supports_event_stream"])
                self.assertTrue(caps["supports_monotonic_revision"])

                def consume() -> None:
                    try:
                        for frame in client.subscribe_events(
                            since_revision=0,
                            heartbeat_seconds=0.3,
                            stop_event=stop_stream,
                        ):
                            received_frames.append(frame)
                            if frame.get("kind") == "response":
                                handshake_ready.set()
                            if sum(1 for f in received_frames if f.get("kind") == "event") >= 3:
                                stop_stream.set()
                                break
                    except Exception:
                        pass

                stream_thread = threading.Thread(target=consume, daemon=True)
                stream_thread.start()
                self.assertTrue(handshake_ready.wait(timeout=3.0))

                ws = client.request("workspaces.add", {"path": str(project)})
                ws_id = ws["workspace"]["workspace_id"]
                run_id = "pcr-20261004T000000Z-11112222"
                with controller.manager._lock:
                    controller.manager._runs[run_id] = ManagedRun(
                        run_id=run_id,
                        prompt="source prompt",
                        workspace=str(project.resolve()),
                        config={"num_agents": 1},
                        status="running",
                    )
                    controller.manager._save_state_locked(changed_run_ids={run_id})
                client.request(
                    "followups.enqueue",
                    {
                        "workspace_id": ws_id,
                        "run_id": run_id,
                        "item": {"id": "item-1", "prompt": "queued hello", "settings": {}},
                    },
                )
                stream_thread.join(timeout=5.0)
                stop_stream.set()

                event_frames = [f for f in received_frames if f.get("kind") == "event"]
                self.assertGreaterEqual(len(event_frames), 3)
                kinds = [f["event"]["kind"] for f in event_frames]
                self.assertIn("workspace.updated", kinds)
                self.assertIn("run.created", kinds)
                self.assertIn("followup.updated", kinds)
                revs = [f["revision"] for f in event_frames]
                self.assertEqual(revs, sorted(revs))

                # Stateless events.since catch-up RPC returns exact same monotonic sequence.
                since_resp = client.request("events.since", {"since_revision": 0})
                self.assertFalse(since_resp["resync_required"])
                self.assertGreaterEqual(len(since_resp["events"]), 2)
            finally:
                stop_stream.set()
                server.close()
                thread.join(timeout=3.0)

    def test_remote_push_subscription_and_controller_relay_forwarding(self) -> None:
        from parallel_codex_runner_core.remote.controller import RemoteController
        from parallel_codex_runner_core.remote.controller_relay import ControllerRelayProxy
        from parallel_codex_runner_core.remote.crypto import DeviceKeyPair
        from parallel_codex_runner_core.remote.ipc import PcrdServer
        from parallel_codex_runner_core.remote.relay_bridge import RelayBridge
        from parallel_codex_runner_core.remote.relay_state import RelayState

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            controller = RemoteController(state_dir=root / "state")
            server = PcrdServer(root / "pcrd.sock", controller)
            try:
                bridge = RelayBridge(root / "state", server)
                self.assertIn("events.subscribe", RelayBridge.REMOTE_ACTIONS)
                self.assertIn("events.unsubscribe", RelayBridge.REMOTE_ACTIONS)
                self.assertIn("events.since", RelayBridge.REMOTE_ACTIONS)

                # Register remote subscription and verify replay + unsubscribe.
                ev = controller.state_db.emit_event(
                    kind="run.updated",
                    workspace_id="ws-remote",
                    run_id="pcr-remote-1",
                    payload={"status": "running"},
                )
                sub_req = RemoteRequest(
                    action="events.subscribe",
                    body={"since_revision": 0, "ttl_seconds": 120},
                    client_id="phone-1",
                ).to_mapping()
                sub_resp = bridge._register_remote_subscription("phone-1", "pk-phone", sub_req)
                self.assertTrue(sub_resp["ok"])
                self.assertTrue(sub_resp["body"]["subscribed"])
                self.assertEqual(sub_resp["body"]["events"][-1]["revision"], ev.revision)

                unsub_req = RemoteRequest(
                    action="events.unsubscribe",
                    body={},
                    client_id="phone-1",
                ).to_mapping()
                unsub_resp = bridge._unregister_remote_subscription("phone-1", unsub_req)
                self.assertTrue(unsub_resp["ok"])
                self.assertTrue(unsub_resp["body"]["unsubscribed"])

                # Verify ControllerRelayProxy._decode_delivery forwards event_batch to local broker!
                sub = controller.state_db.broker.subscribe()
                remote_keys = DeviceKeyPair.load_or_create(root / "remote-machine.key")
                proxy: ControllerRelayProxy = controller.controller_relay
                state = RelayState(
                    base_url="https://relay.example.com",
                    mac_device_id="local-mac",
                    device_name="Local Mac",
                    access_token="tok",
                    refresh_token="ref",
                    access_expires_at="2099-01-01T00:00:00+00:00",
                    user_id="user-1",
                    trusted_device_keys={"remote-mac": remote_keys.public_key},
                )
                ciphertext = remote_keys.encrypt(
                    proxy.keys.public_key,
                    {
                        "type": "event_batch",
                        "revision": 99,
                        "events": [
                            {
                                "revision": 99,
                                "kind": "run.updated",
                                "workspace_id": "ws-far",
                                "run_id": "pcr-far-1",
                                "payload": {"status": "completed"},
                            }
                        ],
                    },
                    message_id="ev-batch-1",
                    sender_device_id="remote-mac",
                    target_device_id="local-mac",
                    sequence=1,
                )
                decoded = proxy._decode_delivery(
                    {
                        "message_id": "ev-batch-1",
                        "sender_device_id": "remote-mac",
                        "target_device_id": "local-mac",
                        "sequence": 1,
                        "ciphertext": ciphertext,
                    },
                    state=state,
                    machine_id="remote-mac",
                    machine_public_key=remote_keys.public_key,
                    request_id="req-other",
                )
                self.assertIsNone(decoded)
                forwarded, _resync, _closed = sub.drain(timeout=0.5)
                self.assertTrue(
                    any(
                        e.machine_id == "remote-mac"
                        and e.run_id == "pcr-far-1"
                        and e.payload.get("remote_revision") == 99
                        for e in forwarded
                    )
                )
                sub.close()
            finally:
                server.server_close()
                controller.close()


class PreDeployStateDBFixTests(unittest.TestCase):
    def test_schema_version_mismatch_refuses_to_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / DEFAULT_STATE_DB_NAME
            PCRStateDB(db_path).close()
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(RuntimeError):
                PCRStateDB(db_path)

    def test_synchronous_full_on_every_connection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = PCRStateDB(Path(tmp) / DEFAULT_STATE_DB_NAME)
            try:
                with db.read_connection() as conn:
                    self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
                with db.transaction() as conn:
                    self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
            finally:
                db.close()

    def test_read_connection_discards_connection_on_non_sqlite_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = PCRStateDB(Path(tmp) / DEFAULT_STATE_DB_NAME)
            try:
                captured: list[sqlite3.Connection] = []
                with self.assertRaises(ValueError):
                    with db.read_connection() as conn:
                        captured.append(conn)
                        conn.execute("BEGIN")
                        conn.execute("SELECT COUNT(*) FROM state_events").fetchone()
                        raise ValueError("boom")
                bad = captured[0]
                self.assertNotIn(bad, db._all_connections)
                self.assertNotIn(bad, list(db._pool.queue))
                with self.assertRaises(sqlite3.ProgrammingError):
                    bad.execute("SELECT 1")
                # A later write is not blocked by a leaked read snapshot.
                db.emit_event(kind="run.updated", run_id="r-after")
                self.assertEqual(db.current_revision(), 1)
            finally:
                db.close()

    def test_local_commit_publishes_unpolled_external_commit_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / DEFAULT_STATE_DB_NAME
            daemon_db = PCRStateDB(db_path)
            worker_db = PCRStateDB(db_path)  # separate broker, like a detached worker
            try:
                sub = daemon_db.broker.subscribe()
                worker_db.emit_event(kind="run.agent_event", run_id="r-worker")
                daemon_db.emit_event(kind="run.updated", run_id="r-local")
                events, resync, closed = sub.drain(timeout=0.5)
                self.assertFalse(resync)
                self.assertFalse(closed)
                self.assertEqual([e.revision for e in events], [1, 2])
                self.assertEqual([e.run_id for e in events], ["r-worker", "r-local"])
                self.assertEqual(daemon_db.broker.published_revision, 2)
                sub.close()
            finally:
                worker_db.close()
                daemon_db.close()

    def test_events_since_page_reports_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = PCRStateDB(Path(tmp) / DEFAULT_STATE_DB_NAME)
            try:
                for index, kind in enumerate(["a", "b", "a", "b", "a"]):
                    db.emit_event(kind=kind, run_id=f"r-{index}")
                page = db.events_since_page(0, limit=2)
                self.assertEqual([e.revision for e in page.events], [1, 2])
                self.assertEqual(page.latest_revision, 5)
                self.assertFalse(page.resync_required)
                self.assertTrue(page.has_more)
                self.assertEqual(page.next_revision, 2)

                page = db.events_since_page(page.next_revision, limit=2)
                self.assertEqual([e.revision for e in page.events], [3, 4])
                self.assertTrue(page.has_more)
                self.assertEqual(page.next_revision, 4)

                page = db.events_since_page(page.next_revision, limit=2)
                self.assertEqual([e.revision for e in page.events], [5])
                self.assertFalse(page.has_more)
                self.assertEqual(page.next_revision, 5)

                filtered = db.events_since_page(0, limit=1, kinds=["b"])
                self.assertEqual([e.revision for e in filtered.events], [2])
                self.assertTrue(filtered.has_more)
                self.assertEqual(filtered.next_revision, 2)

                # The 3-tuple wrapper stays compatible.
                events, latest, resync = db.events_since(0, limit=2)
                self.assertEqual(([e.revision for e in events], latest, resync), ([1, 2], 5, False))
            finally:
                db.close()

    def test_upsert_run_payloads_preserves_untouched_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = PCRStateDB(Path(tmp) / DEFAULT_STATE_DB_NAME)
            try:
                run_a = ManagedRun(run_id="pcr-a", prompt="a", workspace=tmp, config={}).to_dict()
                run_b = ManagedRun(run_id="pcr-b", prompt="b", workspace=tmp, config={}).to_dict()
                db.upsert_run_payloads({"pcr-a": run_a, "pcr-b": run_b})
                updated_a = dict(run_a, status="running", updated_at="2099-01-01T00:00:00+00:00")
                db.upsert_run_payloads({"pcr-a": updated_a}, changed_run_ids={"pcr-a"})
                self.assertEqual(db.get_run_payload("pcr-a")["status"], "running")
                self.assertEqual(db.get_run_payload("pcr-b"), json.loads(json.dumps(run_b)))
                with db.read_connection() as conn:
                    versions = dict(conn.execute("SELECT run_id, version FROM runs").fetchall())
                self.assertEqual(versions, {"pcr-a": 2, "pcr-b": 1})
            finally:
                db.close()

    def test_json_state_store_imports_newer_runs_json_and_preserves_corrupt_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin_dir = root / "plugin"
            plugin_dir.mkdir()
            runs_json = plugin_dir / "runs.json"
            run_a = ManagedRun(
                run_id="pcr-a", prompt="a", workspace=tmp, config={}, status="completed",
                updated_at="2026-01-01T00:00:00+00:00",
            ).to_dict()
            runs_json.write_text(json.dumps({"version": 3, "runs": [run_a]}), encoding="utf-8")
            db = PCRStateDB(root / DEFAULT_STATE_DB_NAME)
            try:
                JsonStateStore(plugin_dir, state_db=db).close()

                # An older JSON-only build writes runs.json while this build is down.
                run_a2 = dict(run_a, status="discarded", updated_at="2026-02-01T00:00:00+00:00")
                run_b = ManagedRun(
                    run_id="pcr-b", prompt="b", workspace=tmp, config={}, status="completed",
                    updated_at="2026-02-01T00:00:00+00:00",
                ).to_dict()
                runs_json.write_text(
                    json.dumps({"version": 3, "runs": [run_a2, run_b]}), encoding="utf-8"
                )
                store = JsonStateStore(plugin_dir, state_db=db)
                payload, _stamp = store.load_snapshot()
                by_id = {run["run_id"]: run for run in payload["runs"]}
                self.assertEqual(set(by_id), {"pcr-a", "pcr-b"})
                self.assertEqual(by_id["pcr-a"]["status"], "discarded")

                # Corrupt runs.json: warn, keep a copy, no crash, no re-parse loop.
                runs_json.write_text("{not json", encoding="utf-8")
                with self.assertLogs("parallel_codex_runner_core.plugin.state", "WARNING"):
                    payload, _stamp = store.load_snapshot()
                self.assertEqual({run["run_id"] for run in payload["runs"]}, {"pcr-a", "pcr-b"})
                backups = list(plugin_dir.glob("runs.json.corrupt-*"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(backups[0].read_text(encoding="utf-8"), "{not json")
                self.assertTrue(runs_json.exists())
                with mock.patch.object(
                    store, "_read_legacy_runs", wraps=store._read_legacy_runs
                ) as reader:
                    for _ in range(3):
                        store.load_snapshot()
                        store.current_stamp()
                    self.assertEqual(reader.call_count, 0)
                store.close()

                # The seen stamp is persisted: a restart does not re-backup.
                restarted = JsonStateStore(plugin_dir, state_db=db)
                restarted.load_snapshot()
                restarted.close()
                self.assertEqual(len(list(plugin_dir.glob("runs.json.corrupt-*"))), 1)
            finally:
                db.close()

    def test_json_state_store_initial_migration_survives_corrupt_runs_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin_dir = root / "plugin"
            plugin_dir.mkdir()
            (plugin_dir / "runs.json").write_text("", encoding="utf-8")
            db = PCRStateDB(root / DEFAULT_STATE_DB_NAME)
            try:
                with self.assertLogs("parallel_codex_runner_core.plugin.state", "WARNING"):
                    store = JsonStateStore(plugin_dir, state_db=db)
                payload, _stamp = store.load_snapshot()
                self.assertEqual(payload["runs"], [])
                self.assertEqual(len(list(plugin_dir.glob("runs.json.corrupt-*"))), 1)
                store.close()
            finally:
                db.close()


_V1_SCHEMA_SQL = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    workspace TEXT NOT NULL,
    workspace_id TEXT NOT NULL DEFAULT '',
    conversation_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    worker_pid INTEGER,
    finalized_agent INTEGER,
    payload_json TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX idx_runs_created ON runs (created_at DESC, run_id DESC);
CREATE TABLE state_events (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    machine_id TEXT NOT NULL DEFAULT 'local',
    workspace_id TEXT NOT NULL DEFAULT '',
    conversation_id TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    agent INTEGER,
    payload_json TEXT NOT NULL
);
"""


def _run_payload(run_id: str, workspace: str, **changes: object) -> dict:
    created = str(changes.pop("created_at", "2026-11-01T00:00:00+00:00"))
    run = ManagedRun(
        run_id=run_id, prompt=run_id, workspace=workspace, config={},
        status="completed", created_at=created, updated_at=created,
    )
    for key, value in changes.items():
        setattr(run, key, value)
    return json.loads(json.dumps(run.to_dict()))


def _v1_style_upsert(conn: sqlite3.Connection, payload: dict) -> None:
    """The run write of a schema-1 build: it never names row_revision."""
    conn.execute(
        """
        INSERT INTO runs (run_id, workspace, status, created_at, updated_at, payload_json)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(run_id) DO UPDATE SET
            status = excluded.status,
            updated_at = excluded.updated_at,
            payload_json = excluded.payload_json,
            version = runs.version + 1
        """,
        (
            payload["run_id"], payload["workspace"], payload["status"],
            payload["created_at"], payload["updated_at"], json.dumps(payload),
        ),
    )


class RunRowRevisionDeltaTests(unittest.TestCase):
    def _write_v1_db(self, path: Path, schema_version: str, workspace: str) -> None:
        conn = sqlite3.connect(str(path))
        try:
            conn.executescript(_V1_SCHEMA_SQL)
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [
                    ("schema_version", schema_version),
                    ("revision", "2"),
                    ("runs_revision", "3"),
                    ("custom_key", "kept"),
                ],
            )
            for run_id in ("pcr-v1-a", "pcr-v1-b"):
                _v1_style_upsert(conn, _run_payload(run_id, workspace))
            for kind in ("run.created", "run.updated"):
                conn.execute(
                    "INSERT INTO state_events (created_at, kind, run_id, payload_json) "
                    "VALUES (?, ?, ?, ?)",
                    ("2026-11-01T00:00:00+00:00", kind, "pcr-v1-a", "{}"),
                )
            conn.commit()
        finally:
            conn.close()

    def test_v1_database_upgrades_in_place_and_unknown_version_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / DEFAULT_STATE_DB_NAME
            self._write_v1_db(db_path, "1", tmp)
            db = PCRStateDB(db_path)
            try:
                with db.read_connection() as conn:
                    columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
                    stamped = dict(conn.execute("SELECT run_id, row_revision FROM runs").fetchall())
                    tables = {row[0] for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )}
                self.assertIn("row_revision", columns)
                self.assertIn("run_deletions", tables)
                # Pre-upgrade rows count as already observed at runs_revision 3.
                self.assertEqual(stamped, {"pcr-v1-a": 3, "pcr-v1-b": 3})
                self.assertEqual(db.get_meta("schema_version"), "2")
                self.assertEqual(db.get_meta("custom_key"), "kept")
                self.assertEqual(db.runs_revision(), 3)
                self.assertEqual(db.current_revision(), 2)
                events, latest, resync = db.events_since(0)
                self.assertEqual(([e.kind for e in events], latest, resync),
                                 (["run.created", "run.updated"], 2, False))
                runs, rev = db.load_all_run_payloads()
                self.assertEqual(({r["run_id"] for r in runs}, rev), ({"pcr-v1-a", "pcr-v1-b"}, 3))
                self.assertEqual(db.load_run_deltas(3), ([], set(), 3, False))

                # A schema-1 detached worker that outlived the upgrade keeps
                # writing without row_revision; triggers stamp its changes.
                legacy = sqlite3.connect(str(db_path), isolation_level=None)
                try:
                    legacy.execute("BEGIN IMMEDIATE")
                    _v1_style_upsert(legacy, _run_payload(
                        "pcr-v1-a", tmp, status="discarded", updated_at="2026-11-02T00:00:00+00:00"))
                    _v1_style_upsert(legacy, _run_payload("pcr-v1-c", tmp))
                    legacy.execute("DELETE FROM runs WHERE run_id = 'pcr-v1-b'")
                    legacy.execute("UPDATE meta SET value = '4' WHERE key = 'runs_revision'")
                    legacy.execute("COMMIT")
                finally:
                    legacy.close()
                changed, deleted, rev, full = db.load_run_deltas(3)
                self.assertEqual((deleted, rev, full), ({"pcr-v1-b"}, 4, False))
                self.assertEqual({r["run_id"]: r["status"] for r in changed},
                                 {"pcr-v1-a": "discarded", "pcr-v1-c": "completed"})
            finally:
                db.close()
            # Re-opening an upgraded database is a no-op.
            PCRStateDB(db_path).close()

            foreign = Path(tmp) / "foreign.sqlite3"
            self._write_v1_db(foreign, "999", tmp)
            with self.assertRaises(RuntimeError):
                PCRStateDB(foreign)
            conn = sqlite3.connect(str(foreign))
            try:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
            finally:
                conn.close()
            self.assertNotIn("row_revision", columns)

    def test_load_run_deltas_returns_only_changed_and_deleted_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = PCRStateDB(Path(tmp) / DEFAULT_STATE_DB_NAME)
            try:
                runs = {rid: _run_payload(rid, tmp) for rid in ("pcr-a", "pcr-b", "pcr-c")}
                self.assertEqual(db.upsert_run_payloads(runs), 1)
                updated_b = dict(runs["pcr-b"], status="discarded",
                                 updated_at="2026-11-02T00:00:00+00:00")
                self.assertEqual(db.upsert_run_payloads({"pcr-b": updated_b},
                                                        changed_run_ids={"pcr-b"}), 2)
                self.assertEqual(db.upsert_run_payloads({}, deleted_run_ids={"pcr-c"}), 3)
                # An unchanged rewrite neither advances the revision nor restamps rows.
                self.assertEqual(db.upsert_run_payloads({"pcr-a": runs["pcr-a"]}), 3)

                self.assertEqual(db.load_run_deltas(1), ([updated_b], {"pcr-c"}, 3, False))
                self.assertEqual(db.load_run_deltas(2), ([], {"pcr-c"}, 3, False))

                statements: list[str] = []
                for conn in list(db._all_connections):
                    conn.set_trace_callback(statements.append)
                try:
                    self.assertEqual(db.load_run_deltas(3), ([], set(), 3, False))
                finally:
                    for conn in list(db._all_connections):
                        conn.set_trace_callback(None)
                self.assertTrue(any("FROM meta" in s for s in statements), statements)
                self.assertFalse(any("FROM runs" in s or "FROM run_deletions" in s
                                     for s in statements), statements)

                # Unusable cursors (unset / ahead after a restore) reload everything.
                for since in (0, 99):
                    changed, deleted, rev, full = db.load_run_deltas(since)
                    self.assertEqual(({r["run_id"] for r in changed}, deleted, rev, full),
                                     ({"pcr-a", "pcr-b"}, set(), 3, True))
            finally:
                db.close()

    def test_recreating_a_deleted_run_clears_its_tombstone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = PCRStateDB(Path(tmp) / DEFAULT_STATE_DB_NAME)
            try:
                run_x = _run_payload("pcr-x", tmp)
                db.upsert_run_payloads({"pcr-x": run_x})
                db.upsert_run_payloads({}, deleted_run_ids={"pcr-x"})
                self.assertEqual(db.load_run_deltas(1), ([], {"pcr-x"}, 2, False))
                recreated = dict(run_x, prompt="again", updated_at="2026-11-03T00:00:00+00:00")
                self.assertEqual(db.upsert_run_payloads({"pcr-x": recreated}), 3)
                with db.read_connection() as conn:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM run_deletions").fetchone()[0], 0)
                self.assertEqual(db.load_run_deltas(1), ([recreated], set(), 3, False))
                self.assertEqual(db.load_run_deltas(2), ([recreated], set(), 3, False))
            finally:
                db.close()

    def test_tombstone_pruning_watermark_forces_full_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
            "parallel_codex_runner_core.state_db.MAX_RUN_DELETION_TOMBSTONES", 2
        ):
            db = PCRStateDB(Path(tmp) / DEFAULT_STATE_DB_NAME)
            try:
                ids = [f"pcr-p{i}" for i in range(5)]
                db.upsert_run_payloads({rid: _run_payload(rid, tmp) for rid in ids})  # rev 1
                for rid in ids[:4]:
                    db.upsert_run_payloads({}, deleted_run_ids={rid})  # revs 2..5
                with db.read_connection() as conn:
                    kept = dict(conn.execute("SELECT run_id, row_revision FROM run_deletions").fetchall())
                self.assertEqual(kept, {"pcr-p2": 4, "pcr-p3": 5})
                self.assertEqual(db.get_meta("run_deletions_pruned_through"), "3")
                for since in (1, 2):
                    changed, deleted, rev, full = db.load_run_deltas(since)
                    self.assertEqual(([r["run_id"] for r in changed], deleted, rev, full),
                                     (["pcr-p4"], set(), 5, True))
                self.assertEqual(db.load_run_deltas(3), ([], {"pcr-p2", "pcr-p3"}, 5, False))
            finally:
                db.close()

    def test_peer_managers_sync_incrementally_without_full_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            db = PCRStateDB(root / DEFAULT_STATE_DB_NAME)
            managers: list[PluginRunManager] = []
            try:
                run0, run1, run2, run3 = (
                    f"pcr-20261105T00000{i}Z-0000000{i}" for i in range(4)
                )

                def new_run(run_id: str, prompt: str) -> ManagedRun:
                    return ManagedRun(
                        run_id=run_id, prompt=prompt, workspace=str(project.resolve()),
                        config={"num_agents": 1}, status="completed",
                        turn_id=f"turn-{run_id}",
                        created_at="2026-11-05T00:00:00+00:00",
                        updated_at="2026-11-05T00:00:00+00:00",
                    )

                # Seed one untouched historical run before both managers start so
                # both hold a non-zero initial cursor (runs_revision=1) and we can
                # prove untouched rows are never re-read on peer syncs.
                db.upsert_run_payloads({run0: new_run(run0, "retained").to_dict()})
                for _ in range(2):
                    managers.append(PluginRunManager(
                        root / "plugin", detached_workers=False,
                        run_maintenance=False, state_db=db,
                    ))
                daemon, worker = managers

                deltas: list[tuple[int, tuple]] = []
                real_deltas = db.load_run_deltas

                def recording_deltas(since: int):
                    result = real_deltas(since)
                    deltas.append((since, result))
                    return result

                with mock.patch.object(
                    db, "load_all_run_payloads", wraps=db.load_all_run_payloads
                ) as full_loads, mock.patch.object(
                    db, "load_run_deltas", side_effect=recording_deltas
                ):
                    with worker._lock:
                        worker._runs[run1] = new_run(run1, "first")
                        worker._save_state_locked(changed_run_ids={run1})
                    with daemon._lock:
                        daemon._sync_state_from_disk_locked()
                        self.assertEqual(daemon._runs[run1].prompt, "first")

                    with worker._lock:
                        worker._runs[run1].prompt = "edited"
                        worker._runs[run1].updated_at = "2026-11-05T00:00:09+00:00"
                        worker._save_state_locked(changed_run_ids={run1})
                    with daemon._lock:
                        daemon._sync_state_from_disk_locked()
                        self.assertEqual(daemon._runs[run1].prompt, "edited")

                    # A stale writer merges the peer's newer row inside its own
                    # write transaction from the delta alone.
                    with worker._lock:
                        worker._runs[run2] = new_run(run2, "second")
                        worker._save_state_locked(changed_run_ids={run2})
                    with daemon._lock:
                        daemon._runs[run3] = new_run(run3, "third")
                        daemon._save_state_locked(changed_run_ids={run3})
                        self.assertEqual(daemon._runs[run2].prompt, "second")
                    with worker._lock:
                        worker._sync_state_from_disk_locked()
                        self.assertEqual(worker._runs[run3].prompt, "third")

                    with worker._lock:
                        worker._save_state_locked(deleted_run_ids={run1})
                    with daemon._lock:
                        daemon._sync_state_from_disk_locked()
                        self.assertEqual(set(daemon._runs), {run0, run2, run3})
                        self.assertEqual(daemon._state_file_stamp[2], db.runs_revision())

                full_loads.assert_not_called()
                self.assertGreaterEqual(len(deltas), 5)
                self.assertTrue(all(not result[3] for _since, result in deltas), deltas)
                self.assertTrue(
                    all(
                        run0 not in {item["run_id"] for item in result[0]}
                        for _since, result in deltas
                    ),
                    deltas,
                )
                self.assertIn(({run1}), [result[1] for _since, result in deltas])
            finally:
                for manager in managers:
                    manager.close()
                db.close()


class DiskLeakPreventionTests(unittest.TestCase):
    def test_wal_checkpoint_and_journal_size_limit(self) -> None:
        from parallel_codex_runner_core.state_db import SQLITE_JOURNAL_SIZE_LIMIT_BYTES

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / DEFAULT_STATE_DB_NAME
            db = PCRStateDB(db_path)
            try:
                with db.read_connection() as conn:
                    limit = int(conn.execute("PRAGMA journal_size_limit").fetchone()[0])
                self.assertEqual(limit, SQLITE_JOURNAL_SIZE_LIMIT_BYTES)
                for idx in range(25):
                    db.emit_event(
                        kind="run.updated",
                        run_id=f"pcr-wal-{idx}",
                        payload={"blob": "x" * 2048},
                    )
                wal_path = Path(f"{db_path}-wal")
                self.assertGreater(wal_path.stat().st_size, 0)
                self.assertTrue(db.maybe_checkpoint_wal(threshold_bytes=1))
                self.assertEqual(wal_path.stat().st_size, 0)
                self.assertEqual(db.current_revision(), 25)
            finally:
                db.close()

    def test_controller_relay_prunes_old_update_zips_and_stale_tmp(self) -> None:
        from parallel_codex_runner_core.remote.controller_relay import ControllerRelayProxy

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            downloads = root / "downloads"
            downloads.mkdir()
            kept_zip = downloads / "rel-new.zip"
            old_zip = downloads / "rel-old.zip"
            stale_tmp = downloads / ".rel-aborted.abc.tmp"
            fresh_tmp = downloads / ".rel-inflight.def.tmp"
            other_file = downloads / "notes.txt"
            for path in (kept_zip, old_zip, stale_tmp, fresh_tmp, other_file):
                path.write_bytes(b"payload")
            old_mtime = time.time() - 3600
            os.utime(stale_tmp, (old_mtime, old_mtime))

            ControllerRelayProxy._prune_old_downloads(downloads, keep=kept_zip)
            self.assertTrue(kept_zip.exists())
            self.assertFalse(old_zip.exists())
            self.assertFalse(stale_tmp.exists())
            self.assertTrue(fresh_tmp.exists())
            self.assertTrue(other_file.exists())

    def test_prune_retained_event_logs_age_cap_orphans_and_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            db = PCRStateDB(root / DEFAULT_STATE_DB_NAME)
            manager = PluginRunManager(
                root / "plugin",
                detached_workers=False,
                run_maintenance=False,
                retain_history=True,
                state_db=db,
            )
            try:
                now = time.time()
                manager.event_log_retention_seconds = 14 * 86400
                manager.event_log_max_bytes = 3_800

                def iso_ago(seconds: float) -> str:
                    return dt.datetime.fromtimestamp(
                        now - seconds, tz=dt.timezone.utc
                    ).isoformat()

                def seed_run(run_id: str, status: str, age_seconds: float, payload_size: int) -> None:
                    ts = iso_ago(age_seconds)
                    run = ManagedRun(
                        run_id=run_id,
                        prompt=f"prompt-{run_id}",
                        workspace=str(project.resolve()),
                        config={"num_agents": 1},
                        status=status,
                        created_at=ts,
                        updated_at=ts,
                    )
                    with manager._lock:
                        manager._runs[run_id] = run
                        manager._save_state_locked(changed_run_ids={run_id})
                    manager._events.append(run_id, {"type": "agent_line", "idx": 1, "text": "A" * payload_size})
                    mtime = now - age_seconds
                    for path in (
                        manager._events.event_path(run_id),
                        manager._events.index_path(run_id),
                        manager._events.lock_path(run_id),
                    ):
                        if path.exists():
                            os.utime(path, (mtime, mtime))

                old_final = "pcr-20261019T142145Z-00000001"
                cap_old = "pcr-20261212T000000Z-00000002"
                cap_keep = "pcr-20261214T000000Z-00000003"
                recent_final = "pcr-20261216T230000Z-00000004"
                old_completed = "pcr-20261019T142145Z-00000005"
                old_cancelled = "pcr-20261019T142145Z-00000006"
                orphan_old = "pcr-20261019T142145Z-00000007"
                orphan_fresh = "pcr-20261216T235900Z-00000008"

                seed_run(old_final, "finalized", age_seconds=20 * 86400, payload_size=512)
                seed_run(cap_old, "finalized", age_seconds=5 * 86400, payload_size=1_800)
                seed_run(cap_keep, "finalized", age_seconds=3 * 86400, payload_size=512)
                seed_run(recent_final, "finalized", age_seconds=3600, payload_size=2_500)
                seed_run(old_completed, "completed", age_seconds=20 * 86400, payload_size=512)
                seed_run(old_cancelled, "cancelled", age_seconds=20 * 86400, payload_size=512)

                orphan_old_file = manager.events_dir / f"{orphan_old}.jsonl"
                orphan_old_file.write_text('{"event_id":0}\n', encoding="utf-8")
                os.utime(orphan_old_file, (now - 3600, now - 3600))
                orphan_fresh_file = manager.events_dir / f"{orphan_fresh}.jsonl"
                orphan_fresh_file.write_text('{"event_id":0}\n', encoding="utf-8")

                freed = manager.prune_retained_event_logs(force=True, now=now)
                self.assertGreater(freed, 0)

                # Pruned by age (>14d), by size cap (5d > 24h), and stale orphan:
                self.assertFalse(manager._events.event_path(old_final).exists())
                self.assertFalse(manager._events.event_path(cap_old).exists())
                self.assertFalse(orphan_old_file.exists())

                # Preserved: fits cap (3d), within 24h grace (1h), non-finalized, and fresh orphan:
                self.assertTrue(manager._events.event_path(cap_keep).exists())
                self.assertTrue(manager._events.event_path(recent_final).exists())
                self.assertTrue(manager._events.event_path(old_completed).exists())
                self.assertTrue(manager._events.event_path(old_cancelled).exists())
                self.assertTrue(orphan_fresh_file.exists())

                # SQLite run record remains intact, and reading a pruned run returns
                # empty cleanly without recreating empty files on disk.
                self.assertIsNotNone(db.get_run_payload(old_final))
                page = manager.get_events(old_final)
                self.assertEqual(page["events"], [])
                self.assertEqual(page["total"], 0)
                self.assertFalse(manager._events.event_path(old_final).exists())
                self.assertFalse(manager._events.index_path(old_final).exists())
            finally:
                manager.close()
                db.close()


if __name__ == "__main__":
    unittest.main()
