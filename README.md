# Parallel Codex Runner

English · [简体中文](README.zh-CN.md) · [Quick start](#quick-start) · [macOS](apps/macos/README.md) · [Android](apps/android/README.md) · [Contributing](CONTRIBUTING.md)

**Ask once. Compare independent answers side by side. Continue from the one you choose.**

PCR gives several Codex Agents the same request. Ask for a reading plan, compare interpretations of a report, explore different drafts, or try several fixes in separate working directories. Each branch keeps its own conversation and files.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/macos/Documentation/answers-en-dark.png">
  <img src="apps/macos/Documentation/answers-en-light.png" alt="Eight responses to a reading habit question on macOS. The selected answer, recommendation, and unsent follow-up are visible beside the answer list.">
</picture>

*Sample conversation on macOS. Filter answers by name or excerpt, then open Compare to read two at once. You can swap columns without losing your follow-up draft.*

<details>
<summary>Compare a candidate with a synthesis</summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/macos/Documentation/compare-en-dark.png">
  <img src="apps/macos/Documentation/compare-en-light.png" alt="Two reading plans under the same question. Each column has its own Agent selector, copy and quote actions.">
</picture>

Scroll each answer independently. Swap sides to keep the passage you were reading in view. Quote an answer to continue in your original conversation.

</details>

## Choose a starting point

| Goal | Start here |
| --- | --- |
| Read several answers and quote one in a follow-up | [macOS app](apps/macos/README.md) |
| Run a task from a script | Use the [one-shot CLI](#one-shot-cli) with `--no-sync-back` for a first run. |
| Continue a task from your phone | [Android app](apps/android/README.md) and [remote setup](remote/README.md) |

By default, four Agents work independently. Two synthesis Agents then build on the successful results. Set `--synthesis-agents 0` to skip synthesis. A separate [model review](#recommendations) explains its pick or leaves the decision open. Extra answers, synthesis and review increase model usage.

> [!IMPORTANT]
> With `pcr` you choose the result in the terminal. A prompt on the command line enables automatic sync-back of the recommended result by default. The first-run example below uses an empty folder and `--no-sync-back`.

## Quick Start

### Requirements

- Python 3.10 or newer
- An installed and authenticated [Codex CLI](https://github.com/openai/codex), available as `codex`
- Git, which PCR uses to create isolated local repositories
- macOS or Linux is recommended for process control

### Install and ask a first question

From the repository root, create a local environment and check both commands.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
pcr --help
codex --version
```

Try two independent answers in a temporary directory. This example calls the model and uses credits. `--no-sync-back` controls PCR's file copy step. Agents can still use tools with their configured permissions.

```bash
pcr "Plan a week of reading in ten minutes a day. Include a way to recover after a missed day." \
  --workspace "$(mktemp -d)" -n 2 --synthesis-agents 0 --no-sync-back
```

The package also installs `pcrd`, the local service for the native clients. For a graphical interface see the [macOS setup](apps/macos/README.md) or [Android build](apps/android/README.md). For an editable installation with tests, see [Contributing](CONTRIBUTING.md).

### Start the TUI

Open the terminal interface in a folder you want to work with.

```bash
cd /path/to/project
pcr
```

Type a normal prompt and press `Enter`:

```text
Fix the failing tests, explain the root cause, and add regression coverage.
```

PCR will:

1. estimate how much temporary storage the run needs;
2. create one isolated workspace per Agent;
3. run the same prompt in every workspace;
4. stream each Agent's conversation and command activity;
5. run the configured synthesis Agents to review and combine the candidates;
6. recommend a successful result while leaving the final choice to you.

To change the next run before submitting:

```text
/numofagents 8
/maxparallel 4
/synthesis 3
```

The settings at the top of the TUI are editable too.

PCR remembers these TUI settings separately for each workspace, including the
Agent counts, execution mode, nested-Agent limits, recommendation strategy,
model, effort, Fast mode, queued follow-up delay, sync-back, workspace retention,
and selected resume session. They are stored in the user's PCR state directory
rather than inside the project. Explicit command-line options take precedence
over the remembered workspace values.

## Remote Clients (Experimental)

The native clients are first-class top-level applications:

- [`apps/macos/`](apps/macos/) contains the SwiftUI **Parallel Codex** Mac app.
- [`apps/android/`](apps/android/) contains the Kotlin/Compose **Parallel Codex** Android app.

The Python Mac daemon remains in `src/parallel_codex_runner_core/remote/`; shared
protocol, relay, and deployment code lives in `remote/`. A paired phone can switch between multiple Macs,
browse any directory available to the Mac account, maintain multiple workspaces,
start PCR runs, and choose an Agent. Paths, prompts, and responses are encrypted
between Android and Mac; project files are never uploaded to the relay. An active
paired phone can also install signed Android releases through the relay's private,
authenticated, one-use-ticket update channel; there is no public APK directory.

This is development-stage code, not a hosted service. Before exposing it to the
internet, complete the release requirements in the [remote security
notes](remote/SECURITY.md). Setup and component documentation starts in the
[PCR Remote guide](remote/README.md).

## Using the TUI

### Follow the work

The Detail pane appears when there is something useful to show. It keeps the user's prompts, Codex messages, reasoning, and command start/finish events in chronological order. Full command output is left out of the live pane to keep the interface responsive; it is still recorded in the run artifacts.

When the input is empty:

- press `Left` or `Right` to switch Agents;
- use the mouse wheel to scroll;
- drag to select text and press `Ctrl-C` to copy it.

Completed Agent titles show duration and reasoning-token information. PCR marks the currently recommended Agent with `★` and a colored animated border.

### Choose a branch

A useful review loop is:

1. switch between completed Agents;
2. run `/diff` on promising candidates;
3. use `/reject` on results that should not be recommended;
4. leave the TUI on the successful Agent you want;
5. enter a follow-up prompt or run `/accept`.

`RECOMMEND_BY` only controls the suggestion. It does not override the successful Agent you are viewing. In the terminal UI, continuing the conversation, accepting, exiting, or changing workspace/resume context uses the displayed successful Agent according to that action's finalization policy. The macOS viewer is independent: closing, quitting, updating or browsing never confirms adoption or stops other Agents; reopening retains the candidates and their original states. See [the macOS client contract](apps/macos/README.md#closing-the-client).

This also works before every Agent has finished. If one result is already good enough, continue from that Agent; PCR stops the remaining work, syncs the chosen branch, and starts the next round from its workspace and Codex session.

### Add a synthesis stage

PCR starts two synthesis Agents by default. Set `SYNTHESIS_AGENTS` in the top panel, or change it before submitting the next prompt:

```text
/synthesis 3
/synthesis off
/synthesismodel gpt-5.6-sol
/synthesiseffort ultra
/synthesisfast off
```

After all first-stage candidates finish, PCR starts three independent synthesis Agents in clean copies of the original workspace. Each one receives references to every successful candidate workspace and final response, with explicit instructions to leave those sources unchanged. When the run resumes an existing Codex conversation, synthesis Agents inherit the same pre-turn session used by first-stage candidates and `/more`. PCR keeps the original request as the Codex user message and appends the review workflow to the effective developer instructions, preserving the guidance already configured for that workspace. For code tasks, each synthesis Agent compares the implementations, integrates compatible strengths in its own workspace, and validates the result. For answer-only tasks, it reconciles the candidate responses into one complete answer.

While first-stage candidates are still running, `SYNTHESIS_AGENTS`, `SYNTHESIS_MODEL`, `SYNTHESIS_EFFORT`, and `SYNTHESIS_FAST` remain editable and their latest values apply to the current run. PCR locks them atomically when synthesis starts, so a late edit cannot appear successful while the background runner uses an older value. The model, effort, and Fast controls use the same choices as `MODEL`, `EFFORT`, and `FAST`. The synthesis model defaults to the Codex configuration, while effort and Fast default to `auto`; these settings do not implicitly copy the candidate-stage overrides.

Model review compares eligible results from both stages together. Only the legacy token and duration options give synthesis results priority. This affects only the recommendation: you can still switch to, continue from, or finalize any successful Agent from either stage. `/more <n>` shares the same pre-turn conversation baseline but remains functionally different: it adds ordinary candidates instead of reviewing existing results. Candidates added with `/more`, and candidate retries requested while the first stage is still open, join that stage before synthesis. If one arrives after synthesis has already started, PCR stops the now-stale synthesis Agents, runs the added candidate work first, then refreshes synthesis from the complete successful candidate set.

If the installed Codex CLI cannot resolve or inject developer instructions safely, PCR marks the synthesis stage as failed and keeps the successful first-stage candidates available instead of silently changing prompt roles.

### Control nested Codex Agents

PCR's candidate Agents and Codex's own subagents are two separate levels of parallelism. Nested Codex Agents are disabled by default so four PCR candidates cannot silently expand into many more active model threads.

Advanced users can enable them from the top panel or with:

```text
/subagents on
/subagentslimit 8
```

`SUBAGENTS_LIMIT` applies independently to every PCR Agent and counts nested subagents, not that Agent's root thread. Nested subagents inside one candidate share its workspace. Larger values may improve delegation on broad tasks, but they can multiply token, CPU, memory, and rate-limit usage quickly.

### Review and control candidates

| Command | What it does |
| --- | --- |
| `/diff` | Show or hide the displayed Agent's complete file patch. |
| `/accept` | Finalize the displayed successful Agent immediately. |
| `/reject` | Remove the displayed Agent from the recommendation pool. |
| `/kill [agent]` | Stop a running Agent. Queued Agents still start normally. |
| `/retry [agent]` | Rerun a failed or killed Agent in a fresh workspace. |
| `/more <n>` | Add more candidates for the current question. |
| `/queue [n]` | Open the follow-up queue editor, optionally at item `n`. |
| `/followupdelay <seconds>` | Set the review delay before a queued follow-up starts. |
| `/synthesis <n\|off>` | Set the pending synthesis stage's Agent count. |

### Manage queued follow-ups

When a follow-up is waiting, run `/queue` to open its editor. Choose an item
from the list, edit its full prompt, use the arrow buttons to change execution
order, or mark it for removal. `APPLY` commits all changes; `CANCEL` or `Esc`
discards them. Opening the editor pauses automatic continuation, and closing it
starts a fresh review period when the queue is ready to run.

`FOLLOW_UP_DELAY` controls that review period in seconds and defaults to `60`.
You can edit it in the top panel at any time, including while Agents are running
or while a countdown is active. The command `/followupdelay 15` and startup
option `--follow-up-delay 15` set the same value; `0` starts the queued question
without a review delay. Switching Agents during the review restarts the full
configured countdown from the newly displayed Agent.

### Continue an earlier Codex conversation

Open the resume picker:

```text
/resume
```

Then choose an entry, load the latest session, or clear the selection:

```text
/resume 1
/resume latest
/resume clear
```

PCR loads the earlier conversation into Detail, gives every candidate an isolated copy of that session, and promotes only the session belonging to the branch you later choose.

### Reuse previous prompts

At the first or last logical line of the input, press `Up` or `Down` to browse prompt history for the current workspace and session. Editing a recalled prompt makes the edited text the newest draft, which matches normal shell-style history behavior.

### Exit

Run `/exit`, or press `Ctrl-C` while the input is empty. PCR stops active Agents and follows the same finalization and workspace-cleanup path used by a completed run.

`Ctrl-C` has context-sensitive behavior:

1. copy selected text when a selection exists;
2. otherwise clear a non-empty input;
3. otherwise stop, clean up, and exit.

## One-shot CLI

Provide a prompt on the command line when you do not need interactive review:

```bash
pcr "fix the flaky test and add regression coverage"
```

One-shot mode runs four candidates and two synthesis Agents by default. With a recommendation, PCR syncs that result to the original workspace and cleans up the temporary copies. If the review cannot pick a result, PCR retains the copies and leaves the original workspace unchanged.

Common examples:

```bash
# Ten candidates, with at most three running at once
pcr "implement the migration" -n 10 --max-parallel 3

# Run candidates one at a time
pcr "refactor the parser" -n 4 --serial

# Run six candidates, then two isolated synthesis Agents
pcr "implement the migration" -n 6 --synthesis-agents 2

# Allow up to eight nested Codex subagents inside each PCR Agent
pcr "audit the whole service" --subagents --subagents-limit 8

# Inspect results without changing the original workspace
pcr "investigate this bug" --no-sync-back --keep-workspaces

# Work on another directory or read a long prompt from a file
pcr "update the documentation" --workspace /path/to/project
pcr --prompt-file /tmp/prompt.txt -n 8
```

> [!NOTE]
> The large-run confirmation described below is available in the TUI. One-shot mode starts directly, so use `--runs-dir` on a filesystem with enough free space for large projects.

## Workspaces and Sync-back

PCR creates run data outside the target workspace. Projects on the system
filesystem use `~/.codex_parallel_runs`; projects on another filesystem use
`.codex_parallel_runs` at that filesystem's mount root. `--runs-dir` overrides
this default.

```text
.codex_parallel_runs/<timestamp>/
    workspaces/
        agent_001/
        agent_002/
        ...
    meta/
        agent_001/
        agent_002/
        ...
```

Each Agent receives its own working directory and temporary `CODEX_HOME`.

### Remote environments

The workspace restriction applies to local project files, not to a remote task
authorized by the user. Every candidate and synthesis Agent can use existing
SSH access, remote commands, and file transfer within the task's authorized
hosts and project scope. No additional PCR mode or remote-access toggle is
required; remote access controls and project-specific rules still apply.

The user's remote project structure takes precedence over execution identity.
New schemes use user-requested or project-standard folders; existing schemes
continue in their specified directories. Only actual concurrent write conflicts
require a named copy or worktree and coordination through existing locks or
schedulers. Never move an existing execution directory while a session or job
depends on it merely to normalize its name.

Authorized organization, moves, deletion and deployment operate on the real
targets after checking scope and active references. Only the user-designated
executor, otherwise candidate Agent 1, performs a shared mutation; other
candidates and synthesis Agents inspect or propose it. A lock is not permission
to repeat completed work. Check completion evidence first and do not mutate if
ownership or completion is uncertain. This is Agent guidance, not an OS sandbox
or an enforced deduplication gateway for arbitrary SSH commands.

Remote jobs and files are not part of local sync-back or candidate cleanup.
Selecting or discarding a candidate does not automatically adopt, stop, or roll
back its remote work. Agents record remote host, workspace, job identifiers,
and result paths in their local workspace and final response for inspection.

### When the workspace is a Git repository

PCR creates a detached local clone for each Agent and mirrors the source workspace's current files and index into it. The clone has its own Git config, refs, branches, tags, stash, index, object directory, and reflogs, and PCR removes the source repository as a Git remote. On the same filesystem, Git hard-links immutable committed objects to avoid duplicating their storage; if that is unavailable, PCR falls back to a full local clone. This preserves committed files, staged and unstaged changes, deletions, and untracked files without exposing the original repository's Git administration data to ordinary Agent Git commands.

When an Agent is finalized, PCR performs consistency checks, imports the objects required by that Agent's selected `HEAD` and index, then applies its files, index, and `HEAD` to the original repository. If the Agent created commits, the original checked-out branch may advance to the selected commit. Agent-only branches, tags, stashes, reflogs, and local config are not copied back. PCR refuses the sync when the original branch changed incompatibly during the run.

### When the workspace is not a Git repository

PCR creates full directory copies while preserving symlinks. Sync-back is delete-aware: if the selected Agent removed a file, PCR removes it from the original workspace too.

### Cleanup and retention

Candidate and synthesis workspaces are removed after finalization or exit unless `--keep-workspaces` is enabled. Metadata, logs, and resumable session state remain in the run directory.

Use `--no-sync-back` when you want to inspect a run without changing the original workspace.

## Recommendations

PCR defaults to `--recommend-by model`. A fresh read-only Codex session compares the original request, the final answers and the text changes in the candidate workspaces. For follow-ups it also receives available prior conversation context. It receives shuffled labels, without Agent numbers, synthesis priority, running time or token totals. The prompt asks for one choice and one or two short sentences in the user's language. It weighs evidence for research, fit for the audience for writing, the actual changes for code, and the accuracy and usefulness of everyday answers.

- The comparison uses the configured provider and may incur extra usage. Large replies and diffs are excerpted. Small DOCX, PPTX and XLSX files can supply text and cell values. Images, other binary content and common credential files are omitted. PCR marks partial comparisons. The reviewer cannot run tests or verify an unseen file.
- With a single eligible result, PCR identifies it without calling the model. With none, there is no recommendation. If no answer qualifies or the evidence is inconclusive, the reviewer can explain why it could not choose (`undecided`). Both this and a failed review (`failed`) allow manual selection or retry. In one-shot mode both retain the candidate workspaces and exit with code 2 without syncing.
- You can read and choose results during review. On macOS and Android, expand the reason, view the suggested Agent or request another review. In the TUI use `/review show` to read the existing decision and `/review` to request a fresh one. Changing eligibility invalidates the old recommendation. A fresh review uses model credits without running the candidates again.
- The configured queue countdown still starts after the Agents finish. An automatic continuation uses the verdict if available by dispatch, otherwise the first eligible result. A manual source remains authoritative. PCR never resends a dispatched message for a late verdict.
- The saved `recommendation` in `summary.json` records the status, eligible count, choice, reason and whether material was omitted. Explicit `reasoning_tokens` and `duration` remain available. Upgrading v1 settings changes the old saved token default to `model` for future runs, leaving queued messages unchanged.

The reviewer shares a 96,000-character evidence budget equally. It skips files larger than 512 KiB and marks excerpts. If the time budget (45 seconds) expires or fewer than 256 characters are available per result, choose manually or retry. These limits apply only to the comparison.

To check a provider, run `PYTHONPATH=src python scripts/recommendation-smoke.py --live`. It makes five potentially billable comparisons with synthetic tasks only. Each pair gives more tokens and time to the weaker answer. The programming pair has identical final messages and different file changes.

The TUI also summarizes positive reasoning-token increments. When there are many interval sizes, it keeps the four largest contributors and groups the rest under `other`.

## Storage and Safety

### Large-run storage check

Before a TUI run creates any workspace, PCR estimates the combined size of:

- all candidate workspace copies;
- copied Codex state and resume data;
- per-Agent metadata and runtime reserve.

If the estimate is over 5 GiB, PCR asks whether to continue. If you continue, it checks the target filesystem's free space first. Declining leaves the workspace untouched and does not add the prompt to history.

### Safety notes

> [!CAUTION]
> Workspace isolation prevents Agents from editing the same working tree. It is not a container, virtual machine, or operating-system sandbox.

- PCR requests Codex's full-access/approval-bypass mode when the installed CLI supports it.
- Agents still share the host, network, Codex account, and quota. Git clones may hard-link immutable committed objects on the same filesystem, while writable objects and all Git administration data remain per Agent.
- Support credentials and configuration are copied into temporary Agent homes for execution, then scrubbed; resumable state remains in metadata.
- Nested Codex Agents are disabled by default. When enabled, subagents within one candidate share that candidate's workspace and can multiply resource usage.
- Sync-back includes deletions and may include the selected Agent's commits and index state.
- `.git`, `.codex_parallel_runs`, and `.codex_parallel_meta` are excluded from ordinary file copying.

Run PCR only on prompts and repositories you trust. Before pushing or releasing a result, inspect `git status`, `git diff`, and the selected commit.

## Reference

<details>
<summary><strong>CLI options</strong></summary>

| Option | Description |
| --- | --- |
| `-n, --num-agents` | Number of candidates; default `4`. |
| `--synthesis-agents` | Isolated review-and-synthesis Agents started after candidates finish; default `2`; use `0` to disable. |
| `--follow-up-delay` | TUI review delay before a queued question starts from the selected Agent; default `60` seconds; `0` starts immediately. |
| `--max-parallel` | Maximum number of concurrent Codex processes. |
| `--subagents`, `--no-subagents` | Enable or disable nested Codex Agents; disabled by default. |
| `--subagents-limit` | Maximum nested subagents per PCR Agent when enabled; default `8`. |
| `--serial` | Run one candidate at a time. |
| `--recommend-by` | Use `model` (default), `reasoning_tokens` or `duration`. |
| `--prompt-file` | Read a UTF-8 prompt file. |
| `--workspace` | Target workspace; default is the current directory. |
| `--runs-dir` | Run-data directory; it must be outside the workspace. |
| `--codex-bin` | Codex executable; default is `codex`. |
| `--model` | Codex model name. |
| `--effort` | Reasoning effort supported by the selected model. |
| `--fast`, `--no-fast` | Force Fast or Standard mode; omitted inherits Codex configuration and is shown as `AUTO (FAST)`, `AUTO (STANDARD)`, or the configured tier. Fast mode is model-dependent and consumes credits faster. |
| `--synthesis-model` | Model used only by synthesis Agents; omitted or `default` uses the Codex configuration. |
| `--synthesis-effort` | Effort used only by synthesis Agents; omitted or `auto` uses that model's default. |
| `--synthesis-fast`, `--no-synthesis-fast` | Force Fast or Standard mode for synthesis Agents; omitted uses the configured service tier. |
| `--resume` | Choose a resumable Codex session interactively. |
| `--resume-session-id` | Resume a specific session ID. |
| `--resume-include-non-interactive` | Include `codex exec` sessions in the picker. |
| `--no-sync-back` | Do not modify the original workspace. |
| `--keep-workspaces` | Keep candidate workspaces after the run. |

</details>

<details>
<summary><strong>All TUI commands</strong></summary>

| Command | Description |
| --- | --- |
| `/help` | Show all TUI commands. |
| `/status`, `/config` | Show the current run configuration. |
| `/accept` | Finalize the displayed successful Agent. |
| `/reject` | Exclude the displayed Agent from recommendations. |
| `/retry [agent]` | Rerun a failed or killed Agent. |
| `/more <n>` | Add candidates for the current question. |
| `/queue [n]` | Edit, remove, or reorder queued follow-ups; optionally select item `n`. |
| `/followupdelay <seconds>` | Set the queued follow-up review delay; `0` starts immediately. |
| `/synthesis <n\|off>` | Set the pending synthesis stage's Agent count. |
| `/diff` | Toggle the displayed Agent's complete patch. |
| `/kill [agent]` | Stop a running Agent. |
| `/numofagents <n>` | Set the Agent count for the next run. |
| `/maxparallel <n\|auto>` | Set or clear the concurrency limit. |
| `/subagents <on\|off>` | Enable or disable nested Codex Agents for the next run. |
| `/subagentslimit <n>` | Set the nested Agent limit for each PCR Agent. |
| `/serial` | Run Agents one at a time. |
| `/parallel` | Run Agents concurrently. |
| `/recommendby <model\|duration\|reasoning_tokens>` | Set the recommendation method. |
| `/review show` | Read the full reason and switch to the suggested Agent if available. |
| `/review` | Compare current results again using the model. |
| `/model <name\|clear>` | Set or clear the model. |
| `/effort <auto\|level>` | Select a supported reasoning effort. |
| `/fast <on\|off\|auto>` | Select Fast, Standard, or inherited Codex speed; `auto` shows the inherited tier in parentheses. |
| `/synthesismodel <name\|default>` | Set the model before the pending synthesis stage starts. |
| `/synthesiseffort <auto\|level>` | Set reasoning effort before the pending synthesis stage starts. |
| `/synthesisfast <auto\|on\|off>` | Set Fast mode before the pending synthesis stage starts. |
| `/workspace <path>` | Change the target workspace. |
| `/runsdir <path\|clear>` | Set or reset the run-data directory. |
| `/codexbin <path>` | Set the Codex executable. |
| `/syncback <on\|off>` | Enable or disable sync-back. |
| `/keepworkspaces <on\|off>` | Enable or disable workspace retention. |
| `/promptfile <path>` | Read and run a UTF-8 prompt file. |
| `/resumeinclude <on\|off>` | Include or exclude non-interactive sessions. |
| `/resume` | Show resumable sessions. |
| `/resume <n\|session>` | Load a listed or explicit session. |
| `/resume latest` | Load the latest resumable session. |
| `/resume clear` | Start without a resumed session. |
| `/clear` | Clear Detail when no run result would be lost. |
| `/exit` | Stop active Agents, clean up, and quit. |

</details>

<details>
<summary><strong>Keyboard and mouse</strong></summary>

| Input | Action |
| --- | --- |
| `Enter` | Submit the prompt or slash command. |
| `Shift-Enter` or `Ctrl-J` | Insert a newline. |
| `Left` / `Right` with empty input | Switch Agents. |
| `Up` / `Down` at the first/last logical line | Browse prompt history. |
| Mouse wheel | Scroll Detail. |
| Mouse drag | Select text. |
| `Ctrl-C` | Copy, clear input, or exit according to context. |

</details>

## Run Artifacts

Run records stay under `.codex_parallel_runs/<timestamp>/` by default.

| Path | Contents |
| --- | --- |
| `prompt.txt` | Original user prompt sent to candidate and synthesis Agents. |
| `synthesis_context.md` | Original request and paths to successful candidate workspaces and responses. |
| `synthesis_instructions.txt` | Internal developer instructions used by second-stage synthesis Agents. |
| `summary.json` | Settings, results, recommendation, sync, and cleanup state. |
| `BEST_AGENT.txt` | Recommended Agent for the recorded run. |
| `BEST_CODEX_SESSION.txt` | Recommended Codex session ID, when available. |
| `FINAL_RESULT_WORKSPACE.txt` | Original workspace path after sync-back. |
| `reasoning_tokens.tsv` | Per-Agent token totals and increment distribution. |
| `meta/agent_*/stdout.log` | Captured Codex stdout. |
| `meta/agent_*/stderr.log` | Captured Codex stderr. |
| `meta/agent_*/final_message.md` | Agent's final response. |
| `meta/agent_*/codex_home/` | Private resumable Codex state. |
| `retry_history/agent_*/` | Metadata retained from superseded retries. |

## Development

Create and activate a virtual environment in the source root, then run the commands below. The pytest entry point runs both pytest and unittest cases. It isolates the home directory and account variables before collection. Append a file path to `python -m pytest` for a focused run.

```bash
python -m pip install -e '.[dev]'
python scripts/generate_conversation_protocol.py --check
python -m pytest
```

The [architecture guide](ARCHITECTURE.md) traces one message from submission to a visible answer. The [development guide](CONTRIBUTING.md) covers client builds, offline delivery tests and distribution checks. Reinstall after changing a wheel installation. Existing workers retain the implementation they loaded for their run.

<details>
<summary><strong>Project layout</strong></summary>

| Path | Responsibility |
| --- | --- |
| `src/` | Installable Python runtime and CLI source. |
| `src/parallel_codex_runner.py` | Package entry point and compatibility imports. |
| `src/parallel_codex_runner_core/app.py` | CLI orchestration, Agent execution, summaries, and session promotion. |
| `src/parallel_codex_runner_core/runtime_pinning.py` | Worker and daemon module preloading and reload protection. |
| `src/parallel_codex_runner_core/synthesis.py` | Second-stage context generation. |
| `src/parallel_codex_runner_core/recommendation.py` | Independent result comparison and reason. |
| `src/parallel_codex_runner_core/workspace.py` | Workspace estimation, isolated Git clones, copying, cleanup, and sync-back. |
| `src/parallel_codex_runner_core/codex_cli.py` | Codex capability detection and command construction. |
| `src/parallel_codex_runner_core/codex_models.py` | Model cache and compatible effort selection. |
| `src/parallel_codex_runner_core/prompt_history.py` | Persistent prompt history. |
| `src/parallel_codex_runner_core/workspace_config.py` | Per-workspace configuration persistence. |
| `src/parallel_codex_runner_core/diffing.py` | Delete-aware workspace diff generation. |
| `src/parallel_codex_runner_core/models.py` | Shared run and session data models. |
| `src/parallel_codex_runner_core/plugin_runtime.py` | Run controller shared by the native clients. |
| `src/parallel_codex_runner_core/native_history.py` | Select the right native session, preserve message IDs and combine duplicate events. |
| `src/parallel_codex_runner_core/plugin/` | Durable state, indexed events, persistent worker IPC, storage/query/recovery/result mixins, and artifact validation. |
| `src/parallel_codex_runner_core/remote/` | Local `pcrd` daemon, IPC/event stream, relay bridge, and domain command handlers (`remote/handlers/`). |
| `apps/macos/` | Native SwiftUI/WebKit Mac control center (zero external SwiftPM dependencies). |
| `apps/android/` | Native Kotlin/Compose Android client. |
| `remote/` | Shared wire protocol, relay service, deployment templates, and remote-system documentation. |
| `tests/` | Regression tests. |

</details>

## Contributing

Read the [contribution guide](CONTRIBUTING.md) for setup and review expectations. Please report vulnerabilities privately using the [security policy](SECURITY.md).

## License

PCR is available under the [MIT License](LICENSE).

The macOS app includes [Orca](apps/macos/OrcaConversation/LICENSE-Orca) and [Geist](apps/macos/OrcaConversation/OFL-Geist.txt). The app bundle includes notices for its packaged web renderer dependencies.
