# Contributing to Parallel Codex Runner

Start with a task someone can reproduce. Include the client, the initial workspace state, the action and the result you expected. A new test with synthetic data is especially useful for timing, persistence and rendering bugs.

中文使用说明见 [README.zh-CN.md](README.zh-CN.md)。下列命令都从源码根目录开始。测试使用临时数据，无需登录真实账户。请勿在公开报告里粘贴私人对话、令牌、设备配对码或本机路径。

## Run the core tests

Use Python 3.10 or newer. Python 3.13 also works for the optional relay tests. Start in the source root with Git on PATH.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python scripts/generate_conversation_protocol.py --check
python -m pytest
python scripts/remote-smoke.py
```

The pytest bootstrap isolates account variables, the test home and child processes before collecting both pytest and unittest cases. Directly invoking a test module bypasses that bootstrap. The smoke test starts a local daemon on a temporary Unix socket and verifies workspace registration and recovery after restart.

For a focused run, use `python -m pytest tests/test_answer_pages.py tests/test_history_pages.py tests/test_conversation_search.py`. With uv installed, `uv sync --locked --extra dev` installs the locked environment.

Use `python scripts/benchmark-read-paths.py --samples 9` to compare the local readers on the same machine and Python version. The script checks the returned content on every pass, including all 4,096 message IDs and their order. It measures Python allocations separately from elapsed time. These measurements cover pagination, search and log previews. Use the client checks below to measure the time from a click to visible text.

## Find the right place to change

Follow [one request from the composer to a visible answer](ARCHITECTURE.md) to see where state changes hands.

| If you are changing… | Start with… | Check… |
| --- | --- | --- |
| Agent execution or synthesis | [app.py](src/parallel_codex_runner_core/app.py), [synthesis.py](src/parallel_codex_runner_core/synthesis.py) | [CLI and worker tests](tests/test_parallel_codex_runner.py) |
| Review or recommendations | [recommendation.py](src/parallel_codex_runner_core/recommendation.py) | Include a task where the best result is writing, research or planning. |
| Answer paging, history or search | [plugin](src/parallel_codex_runner_core/plugin/), [conversation_search.py](src/parallel_codex_runner_core/conversation_search.py) | Retain original message IDs and UTF-8 byte boundaries across pagination. |
| Persistence and recovery | [state_db.py](src/parallel_codex_runner_core/state_db.py), [plugin_runtime.py](src/parallel_codex_runner_core/plugin_runtime.py) | A test worker must never open an unrelated state database. |
| Local and remote requests | [controller.py](src/parallel_codex_runner_core/remote/controller.py), [protocol schemas](remote/protocol/) | Regenerate shared models with `python scripts/generate_conversation_protocol.py` and review the diff. |
| macOS conversation UI | [Design and state ownership](apps/macos/CONVERSATION_DESIGN.md), [WebKit adapter](apps/macos/OrcaConversation/), [Swift host](apps/macos/Sources/PCRRemoteMac/) | Try both languages, narrow windows, large type, dark appearance and reduced motion. |
| Android or relay | [Android](apps/android/README.md), [remote architecture](remote/ARCHITECTURE.md) | Check compatibility with existing clients, offline state and reconnection. |

Import the module that owns a behavior. The flat Python exports exist for existing callers. Keep new workers independent of the terminal UI. Keep changes to vendored code separate and record the reason and upstream revision.

## Exercise the macOS client

Use Xcode with Swift 6, Node 22 with npm, Git and ripgrep. The first build fetches the pinned Orca source and package dependencies. The default suite avoids raising windows or taking keyboard focus.

```sh
apps/macos/scripts/test-client.sh
python scripts/test-macos-navigation.py --skip-build
```

Use `python scripts/test-macos-navigation.py` by itself to build first. It starts a private service, loads three synthetic workspaces and clicks through the actual AppKit and WebKit views. Each measurement starts at the click and includes history order, message IDs and a visible paragraph from the correct answer. The checks cover first visits and revisits.

Three checks run by default, each with a private home, socket and database. Append one of these flags to focus on a single path.

| Flag | What the check verifies |
| --- | --- |
| `--clicks-only` | Workspace and Agent clicks show the right conversation, including its history. |
| `--long-history` | Check 256, 1,024 and 4,096 messages. Time every click, then scroll through each conversation and verify every row in order. |
| `--reconnect-only` | The client resumes its subscription after a daemon restart and shows changes made while offline. |
| `--delivery-only` | A question, follow-up and queued message each reach a [local Codex fixture](tests/fixtures/codex_delivery.py) once. Each turn receives the previous answers in order. The final timer starts at the original queue deadline. |

The long-history check is optional. WebKit only renders the rows near the viewport. Each timed click must load the full sequence of IDs and texts, render the last turn and show the selected answer. The separate scroll check visits each row once per workspace and has no effect on click timings.

The delivery check uses PCR workers and renders their answers in WebKit. The fixture supplies fixed text without contacting a provider. None of the checks uses an installed PCR service or account.

For a latency change, report the fixture size, cold and warm timings, and which client was exercised. A switch should show the current answer and original history within one second. For a real provider test, measure the first real response within ten seconds. Exclude local receipts and queued acknowledgements. Start the queued clock only after all Agents finish and the configured countdown expires. Use an authorized test account for live requests and identify any unverified path.

## Other targets

The relay needs Python 3.12 or newer. The two PostgreSQL locking cases use disposable socket-only clusters. Put `initdb` and `pg_ctl` on PATH and set `PCR_RELAY_TEST_POSTGRES=1` to include them. Without that variable they are skipped.

```sh
python -m pip install -e remote/server
PYTHONPATH=remote/server python -m unittest discover -s remote/server/tests -p 'test_*.py'
(cd apps/android && ./gradlew :app:testDebugUnitTest :app:compileDebugAndroidTestKotlin :app:lintDebug)
```

The Android build needs a configured SDK and JDK. Compiling instrumentation tests checks their source. Running `:app:connectedDebugAndroidTest` additionally needs a disposable emulator or approved test device.

## Before sharing

- Include the smallest reproduction and the commands you ran. Mention skips, fixtures and limitations.
- For UI changes, attach a screenshot with invented content. The reading tests can save examples to a private directory supplied in `PCR_UI_EVIDENCE`.
- Run `git diff --check` and inspect untracked files. Keep credentials, local databases, machine-specific settings and generated bundles out of changes.
- Check distributions with `python -m pip wheel --no-deps . --wheel-dir dist`. Install the wheel in a separate environment and run `scripts/remote-smoke.py` there.
- See [Security](SECURITY.md) before sharing a source snapshot or reporting a sensitive bug.
