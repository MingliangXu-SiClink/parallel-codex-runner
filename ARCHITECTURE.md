# How a request moves through PCR

A workspace can contain several conversations. A conversation has a sequence of turns. One turn can produce several independent answers, followed by optional synthesis and a recommendation. A follow-up continues from a particular result. Choosing what to read and choosing which files to apply are separate actions.

## Entry points

```text
pcr (terminal or script)  ────────────────────────────▶  PCR core
                                                            ▲
macOS client  ── local Unix socket ──▶  local pcrd  ──▶  workers
                                            │
                                      relay connector
                                            │
Android client  ──────────────────────▶  relay  ◀─────▶  selected pcrd
                                                              │
                                                           workers
```

The one-shot CLI uses [the Python entry point](src/parallel_codex_runner_core/app.py). The macOS [client](apps/macos/Sources/PCRRemoteMac/Client/PcrdClient.swift) uses the local daemon even when requesting a remote machine. Each daemon owns the state of its own machine. The [remote architecture](remote/ARCHITECTURE.md) describes pairing and the relay.

## Follow one question

1. The composer captures the message and its destination. On macOS, [prompt delivery](apps/macos/Sources/PCRRemoteMac/State/AppModel+PromptDelivery.swift) tracks the outstanding submission separately from the editable draft.
2. [Local IPC](src/parallel_codex_runner_core/remote/ipc.py) passes mutations through the [command journal](src/parallel_codex_runner_core/remote/journal.py). The client ID and command ID identify a receipt. A new transport attempt must preserve that identity. The stored request fingerprint prevents a changed request from claiming an old receipt.
3. The [controller](src/parallel_codex_runner_core/remote/controller.py) dispatches through domain handlers in [remote/handlers](src/parallel_codex_runner_core/remote/handlers/) and resolves the destination. The [run manager](src/parallel_codex_runner_core/plugin_runtime.py) (with domain mixins in [plugin/](src/parallel_codex_runner_core/plugin/)) creates or continues a run. [Workers](src/parallel_codex_runner_core/plugin/worker.py) can keep computing while the desktop app is closed.
4. Candidate Agents get separate workspaces. [Synthesis](src/parallel_codex_runner_core/synthesis.py) can produce additional answers. [Review](src/parallel_codex_runner_core/recommendation.py) compares eligible results. The [finalization coordinator](src/parallel_codex_runner_core/finalization.py) handles applying a chosen result according to the caller's settings.
5. On macOS, the [read projection](apps/macos/Sources/PCRRemoteMac/Conversation/ConversationReadProjection.swift) combines history and current events. The [WebKit publisher](apps/macos/Sources/PCRRemoteMac/Conversation/OrcaConversationPublication.swift) sends a full snapshot on a conversation change and can send just changed rows on a compatible revision. See the [conversation design](apps/macos/CONVERSATION_DESIGN.md).

## Where to look when something goes wrong

| Symptom | First check | Important boundary |
| --- | --- | --- |
| A sent message looks stuck after reconnect | [Receipt recovery](apps/macos/Sources/PCRRemoteMac/State/PromptReceiptRecovery.swift) and [background delivery](src/parallel_codex_runner_core/remote/prompt_delivery.py) | A lost response alone cannot prove that a new submission is safe. |
| A follow-up ran too soon | [Follow-up queue](src/parallel_codex_runner_core/remote/follow_up_queue.py) | All Agents must finish and the existing countdown must expire before dispatch. |
| A switch shows another answer | [History pages](src/parallel_codex_runner_core/plugin/history_pages.py) and [answer pages](src/parallel_codex_runner_core/plugin/answer_pages.py) | Match the workspace, run, Agent and source revision. Check the original message IDs in order. |
| An imported conversation contains duplicates | [Native history](src/parallel_codex_runner_core/native_history.py) and [Codex importer](src/parallel_codex_runner_core/remote/imported_codex.py) | A native event and its response can describe the same message. Keep input provenance when combining them. |
| A large operation opens slowly | [Operation pages](src/parallel_codex_runner_core/plugin/operation_pages.py) and [work reader](apps/macos/Sources/PCRRemoteMac/Conversation/WorkOperationReader.swift) | Verify the log record before caching a page. Advance using its byte cursor, including at UTF-8 boundaries. |
| An isolated run appears to share data | [State database](src/parallel_codex_runner_core/state_db.py) and [worker lifecycle](src/parallel_codex_runner_core/plugin/lifecycle.py) | A worker binds its state database to its own state directory. |

For a reproducible test, start with the [contribution guide](CONTRIBUTING.md). Measure clicks through visible text and report simulated responses separately from live provider timings.
