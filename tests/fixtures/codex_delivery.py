"""Minimal offline Codex app-server for the macOS delivery integration test."""
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4


def emit(message):
    print(json.dumps(message), flush=True)


def main(root):
    if Path.home() != root / "home" or (root / "scope").read_text() != "isolated-offline-app-server":
        raise RuntimeError("This fixture may only run inside the temporary test home")
    if "--version" in sys.argv:
        print("codex-cli 0.159.2")
        return
    if "--help" in sys.argv:
        mode = " resume [OPTIONS] SESSION" if "resume" in sys.argv else " [OPTIONS]"
        print(f"Usage: codex exec{mode}\n -c, --config KEY=VALUE\n --json\n --output-last-message FILE")
        return
    if "app-server" not in sys.argv:
        raise ValueError("Unexpected Codex command")
    thread = None
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        params = request.get("params") or {}
        if method == "initialize":
            result = {"userAgent": "codex_cli_rs/0.159.2 (fixture)"}
        elif method == "initialized":
            continue
        elif method == "config/read":
            result = {"config": {"developer_instructions": None}}
        elif method == "account/read":
            result = {"account": None, "requiresOpenaiAuth": False}
        elif method == "model/list":
            result = {"data": [], "nextCursor": None}
        elif method in ("thread/start", "thread/resume"):
            thread = params.get("threadId") or str(uuid4())
            resumed = method == "thread/resume"
            result = {"thread": {"id": thread, "cwd": str(Path.cwd())}}
        elif method == "turn/start":
            if not thread or params["threadId"] != thread:
                raise ValueError("No matching thread")
            turn = str(uuid4())
            result = {"turn": {"id": turn}}
        else:
            emit({"id": request["id"], "error": {"code": -32601, "message": "Unsupported " + method}})
            continue
        emit({"id": request["id"], "result": result})
        if method != "turn/start":
            continue
        prompt = params["input"][0]["text"]
        answer, = re.findall(r"PCR_READY_(?:NEW|FOLLOWUP|QUEUED)\b", prompt)
        started = time.time_ns() // 1_000_000
        sessions = Path(os.environ["CODEX_HOME"]) / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        name = time.strftime("rollout-%Y-%m-%dT%H-%M-%S-") + thread + ".jsonl"
        rollout = next(sessions.rglob(f"*{thread}.jsonl"), sessions / name)
        history = []
        if rollout.exists():
            for line in rollout.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)["payload"]
                if item.get("type") == "agent_message":
                    history.append(item["message"])
        record = {"reply": answer, "resumed": resumed, "history": history, "started": started}
        with (root / "submissions.jsonl").open("a", encoding="utf-8") as f:
            print(json.dumps(record), file=f)
        if answer == "PCR_READY_FOLLOWUP":
            expires = time.monotonic() + 8
            while not (root / "queued").is_file():
                if time.monotonic() >= expires:
                    raise TimeoutError("The client never observed the queued follow-up at pcrd")
                time.sleep(0.02)
        with rollout.open("a", encoding="utf-8") as log:
            if log.tell() == 0:
                stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                meta = {"id": thread, "cwd": str(Path.cwd()), "timestamp": stamp}
                print(json.dumps({"type": "session_meta", "payload": meta}), file=log)
            for payload in ({"type": "task_started", "turn_id": turn},
                            {"type": "user_message", "message": prompt},
                            {"type": "agent_message", "message": answer},
                            {"type": "task_complete", "turn_id": turn}):
                print(json.dumps({"type": "event_msg", "payload": payload}), file=log)
        emit({"method": "item/completed", "params": {
            "threadId": thread, "turnId": turn,
            "item": {"id": str(uuid4()), "type": "agentMessage", "phase": "final_answer", "text": answer},
        }})
        emit({"method": "turn/completed", "params": {
            "threadId": thread, "turn": {"id": turn, "status": "completed"},
        }})


if __name__ == "__main__":
    main(Path(sys.argv[1]))
