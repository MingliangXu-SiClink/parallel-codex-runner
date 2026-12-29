# macOS Conversation Architecture

The macOS app is a native client for a parallel Codex conversation. It is not a
log viewer, a TUI clone, or a dashboard with chat added underneath.

This document is the source of truth for the message screen. Runtime code and
views must derive from the model below rather than independently guessing what
the current run means.

## Product Model

```text
Computer
  Workspace
    Conversation
      Turn 1
        User prompt
        Candidate branches
        Chosen branch
      Turn 2
        User prompt
        Candidate branches
```

The four levels are deliberately different:

- A **Workspace** is a project directory. It can contain more than one
  conversation over time.
- A **Conversation** is one resumable lineage. It contains ordered turns.
- A **Turn** is one user prompt and every candidate created for that prompt.
- An **Agent branch** is one candidate answer and candidate workspace for the
  current turn. It is not a separate conversation until the user chooses it.

Only the chosen branch joins the conversation trunk. Reasoning, commands,
searches, temporary workspaces, run IDs, cursors, and worker processes remain
attempt details.

## Non-Negotiable Invariants

1. Switching Agent changes only the current turn's candidate branch.
2. Earlier chosen turns never change when the current Agent changes.
3. Selecting an Agent never edits the original Workspace.
4. `Use Result` applies the currently visible successful Agent, not the
   recommended Agent.
5. Sending a follow-up from review applies the currently visible successful
   Agent, promotes its Codex session, preserves the visible conversation, and
   starts the next turn as one recoverable transaction.
6. Sending while the visible Agent is unfinished queues the prompt and does not
   disturb the active turn. If the visible Agent has already succeeded and the
   queue is empty, sending explicitly stops the remaining Agents, applies that
   visible branch, and continues from it immediately.
7. Recommendation chooses what to show first. It never silently accepts a
   branch.
8. Server state is authoritative. Older responses cannot overwrite newer or
   terminal state.
9. A loading or failed request cannot replace visible cached conversation with
   a blank screen.
10. Runtime work is chronological within one branch and never becomes permanent
    history in the next turn. Natural Agent messages are conversation content,
    not runtime work, and remain on the chosen branch.
11. A Workspace with a running, reviewable, or recoverable current turn cannot
    open a blank `New Conversation` surface. The current turn remains visible
    until it is used, discarded, or recovered.
12. Mutation errors belong to the Workspace and turn that issued them. Switching
    context cannot surface a stale operation error in another conversation.

## Window Structure

The main window opens on the conversation. Its optional leading column
shows workspaces and chats. Opening the answer list replaces this column with a
trailing one. Closing the list restores the previous navigation state.

### Navigation sidebar

Search opens the workspace and conversation picker. Each workspace expands
in place to show its chats. A chat row shows the title, status and timestamp.
The computer picker and Settings share the bottom row.

Computer and Workspace switching is transactional from the user's perspective:
the currently visible conversation remains in place while the destination is
validated and its cache is hydrated. The model commits the target, hierarchy,
and cached conversation together. A failed destination leaves the previous
conversation untouched and reports the connection problem in Settings.

### Conversation header

One row shows the title, an optional open file or diff, Compare and the
answer-list button. Double-clicking the title opens Rename.

### Current-turn context

The current prompt appears once. For multiple answers a single numbered
switcher stays below the conversation title, outside the scrolling transcript.
The selected background marks the reading position. A star identifies the
recommendation and a green check marks an adopted answer. Hover previews
use completed local text or the current activity and never change selection.
The switcher, answer list, comparison menus and keyboard shortcuts share the
same drag order. Switching keeps the accepted history and draft. With the
answer list open, a compact picker by the prompt replaces the full switcher.

Copy, Quote and the recommendation reason share the final answer's action row.
Use this answer is available there only for a settled, eligible branch. Stopping
other Agents requires the explicit confirmation in Result details.

### Conversation surface

Conversation owns the largest width and height. It renders a stable trunk plus
one replaceable branch for the current turn.

Opening a conversation always shows its continuous timeline and its latest
turn. Earlier turns remain in the transcript as ordinary user/answer pairs;
they are not alternate full-screen modes selected from a global Turn menu.
Candidate navigation changes only the latest turn's visible branch.

| Content | Presentation | Lifetime |
| --- | --- | --- |
| User prompt | Trailing tinted message | Permanent turn history |
| Chosen Codex answer | Leading Markdown answer | Permanent turn history |
| Live Codex update | Natural Markdown prose in the body | Permanent after its branch is chosen |
| Reasoning | Muted italic work row | Current attempt |
| Command | Compact monospace row and terminal state | Current attempt |
| Search/file/plan | Compact semantic work row | Current attempt |
| Final candidate answer | Leading Markdown answer, visually strongest, without a repeated Agent heading | Current branch |
| Warning/error | Local inline notice next to affected content | While actionable |

Connection health is not conversation content. Routine connection details live
in Settings; only an actionable outage adds a small warning beside Settings.
An Agent failure stays with that Agent and a send failure stays with the
composer. A successful background refresh must never erase an unrelated
actionable message.

Conversation and run-operation notices appear above the transcript, not inside
the composer. They therefore remain visible without resizing the editor or
making an unrelated operation look like a failed outgoing message.

If only the selected turn's live stream is temporarily unavailable, a compact
reconnecting notice belongs above the transcript. It must not replace the
composer's send or mutation error, and disappears as soon as polling recovers.

Group adjacent work in chronological order. Honor the work expansion setting
while an Agent runs and after it finishes. A reader can override a group until
the default changes. Changing it updates existing windows without resetting
the composer, changing the selected Agent or reviving a stale manual choice.

Opening a tool row requests its preview. Expanding the output continues at
the last complete UTF-8 character. Closing the row cancels the request, even
if the closing animation is paused. A verified prefix can be reused for the
same event or a later append to the same indexed stream. The window keeps at
most 24 prefixes totalling 12 MiB.

### Results inspector

The answer list, tabs and comparison columns share an Agent's number and
role mark. Assign numbers in server ID order within each role before applying
drag order. Filtering and reordering leave the Agent's identity unchanged.

Each row shows a name, status, recommendation or adoption and a local excerpt.
Search the displayed names, statuses, badges and excerpts without downloading
answers. Return opens a sole match. Escape restores the full list. Selecting a
row uses the same Agent switch as the transcript tabs. Result details opens
the selected Agent's files, work, metrics and run controls. Back restores the list.

### Side-by-side comparison

Compare keeps the transcript mounted in the current window. The current Agent
starts on the left. A row's Compare action puts that answer on the right. The
toolbar action uses a different recommended answer or the first alternative.
The columns share one question. Long questions expand in place with a bounded
scroll area. Swap sides or pick the opposite Agent to exchange columns while
retaining each reading position. Respect Reduce Motion throughout. Browsing
and swapping leave the draft, follow-up source and queue unchanged.

Both columns use the transcript's Markdown, code, math and image rendering.
Each opens at the beginning of its own answer. Local links resolve against
the run and Agent that produced that column.

Read alone switches the main conversation. Quote adds the chosen text to the
draft and returns to the original conversation. Use this answer targets the
explicitly chosen column. Its machine, workspace, conversation and run must
still match. The main selection follows the confirmed result. Escape returns
without adopting either answer.

`Use Result` adapts to its consequence:

- During active work: `Stop Others & Use Result`, followed by explicit
  confirmation.
- After all Agents finish: `Use Result`.
- After finalization: a non-interactive `Used Result` state.

The app never labels the first case simply `Apply`, because that hides the fact
that other Agents will be stopped.

### Composer

The composer is fixed to the bottom of the conversation column.

The candidate and synthesis counts open a small editor above the button.
The two counts flank a diagram of the flow of answers. Dragging a number
previews the new count locally and commits once on release. Click to enter a
number or use the step buttons. Zero synthesis leaves only the candidate lines.
Each stage has a matching row of menus for model, effort and speed.
Multi-model candidates have one counter per group. Use **More run settings** for
the complete configuration. Escape closes the innermost menu first, then returns
focus to the draft. Opening or closing the editor must never submit a prompt.

During an active turn, candidate edits apply to the next turn. Synthesis follows
the current run's update permission and displays the actual configuration once
locked. Changing conversations or opening a workspace dialog closes the editor.

- Empty conversation: start a parallel turn.
- Active turn: queue the prompt.
- Active turn with a visible successful result: clearly disclose that Send will
  stop the remaining Agents and continue from that result. This context uses a
  warning tint rather than the same neutral hint used for ordinary queueing.
- Review: continue from the visible candidate and show which candidate the next
  message will continue from;
  keep the editor placeholder conversational rather than encoding Agent state
  inside the placeholder.
- Failed submission: preserve the draft and show the recovery action locally.
- Existing queue: show one compact, clickable queue summary above the editor.

Sending from a successful candidate while other Agents are still working is a
destructive branch decision. The send control uses a warning tint and asks for
confirmation before stopping the unfinished Agents.

The screen does not continuously explain finalize, session promotion, or sync
back. The send button tooltip and a confirmation only when recovery is
ambiguous are sufficient.

## Turn State Machine

One pure presentation reducer maps the server snapshot to exactly one state:

```text
idle
  -> submitting
  -> preparing
  -> primaryRunning
  -> synthesisRunning
  -> review
  -> applying
  -> applied
```

Terminal alternatives are:

```text
stopped
failed
syncNeedsConfirmation
cleanupNeedsRetry
discarded
```

The same state drives toolbar status, candidate actions, composer behavior,
polling lifetime, and notifications. Views must not contain their own competing
interpretations of raw status strings.

## Action Semantics

### Start

Create a new turn. A selected resume session supplies earlier trunk history but
does not become a visible technical object.

As soon as Send is pressed, the optimistic user message becomes the next Turn
and the header follows that submission through Sending, Retrying, Opening, or
Needs Confirmation. The previous Turn must not remain labelled Ready to Review
while the next message is already in the durable outbox. Candidate navigation
is frozen until that submission either opens its Run or is edited/cancelled.

### Switch Agent

Replace only the current turn's branch projection. Keep the continuous
conversation's current semantic anchor; do not restore a different full-page
offset that moves the accepted history. If a queued follow-up countdown is
active, restart it from the configured duration.

### Use Result

Apply the visible successful Agent to the original Workspace, promote its Codex
session, and clean temporary data according to the saved settings. The client binds
the request to the chosen Agent and waits for its receipt.

### Continue

Sending from review performs an idempotent handoff:

1. Freeze the visible trunk and selected candidate as the outgoing turn.
2. Persist the prompt submission before sending it.
3. Apply the visible candidate.
4. Promote that candidate's Codex session.
5. Append the new user prompt optimistically.
6. Activate the new run without blanking the conversation.

Any failure restores a recoverable outbox state with the prompt and previous
conversation intact.

The latest turn of an older finalized conversation may also continue. It
resumes that turn's promoted Codex session against the Workspace as it exists
now. Earlier turns inside that conversation remain read-only. If the Workspace's
current run is still working, reviewable, or awaiting finalization recovery,
the older conversation waits until that run is applied or discarded.

### Queue

Sending during work appends a prompt bound to `(machine, workspace,
conversation, source run)` when the visible branch is not successful or a queue
already exists. Once all Agents finish, begin the configured countdown. While
model review is pending, the queue has a provisional eligible branch. A verdict
can update this automatic choice without changing the deadline. Manual choices
take priority. At expiry, continue from the queue's selected branch.

When no queue exists and the visible branch is already successful, Send is an
explicit immediate decision instead: stop the remaining work, apply that branch,
and start the next turn. This mirrors the TUI and prevents a user who has already
chosen a usable result from being forced through the recommendation countdown.

### Leave Conversation

Workspace changes, Resume changes, and app exit inspect only the branch visible
at that moment. If it is a successful result from the latest turn and Sync Back
is enabled, apply that exact Agent before leaving. Never substitute the
recommended Agent. Resume changes are blocked while an unfinished or unresolved
turn cannot be safely applied; Workspace changes may leave unfinished work
running in the background. Pending submissions and in-flight mutations block a
context change rather than moving their result into the wrong conversation.

### More, Retry, and Synthesis

These operations mutate the current turn's candidate set. They cannot create a
new conversation or disappear behind a stale candidate snapshot. A candidate
added before Synthesis closes must be included in the Synthesis input or be
explicitly marked as outside that completed synthesis pass.

A Retry keeps the previous failed attempt visible until the daemon accepts the
new attempt. A transient request failure must not erase the evidence the user
needs to understand or retry the failure.

## State Ownership

The client state key is:

```text
(machine, workspace, conversation, turn, agent)
```

- Workspace state owns the selected conversation, settings, draft, and latest
  task summary.
- Conversation state owns ordered turn summaries and accepted branch lineage.
- Turn state owns run phase, candidates, queue, and finalization transaction.
- Agent state owns transcript pages, final answer, and diff.
- Conversation view state owns one semantic scroll anchor for the accepted
  trunk and current-turn branch boundary.
- Composer state owns one immutable persisted submission after Send.

The current implementation's `resume history + current prompt + one transcript`
projection is a compatibility source, not the long-term domain model. The
backend must expose conversation lineage explicitly so a client can restore
turns without guessing from a Codex rollout file.

## Loading And Polling

Run summaries and selected-Agent detail are independent streams:

- Summary polling updates phase and every Agent status.
- Detail polling updates only the visible Agent transcript.
- Once a Run owns the visible surface, polling merges forward from memory and
  never replays an older disk snapshot over the live transcript.
- Identical snapshots are not published to the disk cache again; idle polling
  must not create continuous writes or presentation work.
- Switching Agent cancels or supersedes only the obsolete detail request.
- Summary polling continues until every Agent is terminal and any pending model review settles.
- Detail polling stops after the selected transcript and final message reach
  their authoritative cursors.
- Background Workspaces continue lightweight summary monitoring.

The default reviewer compares all eligible replies and file changes against the
original request. The workbench shows progress, then a short reason for the
choice or an explanation of why the reviewer could not decide. The bar flags
partial comparisons and offers retry when a call fails. A single eligible
result is labeled as such. Changing branches during review preserves that
choice. Opening a recommendation only changes the view.

The macOS component tests render the [light](Documentation/review-light.png)
and [dark](Documentation/review-dark.png) examples using fixture data.

## Scrolling And Rendering

- Use the virtualized Orca transcript in WKWebView.
- Persist one anchor item and intra-item offset per conversation run, not one
  unrelated page position per Agent.
- Switching branch preserves any historical anchor. If the old branch-only
  anchor does not exist in the new branch, preserve its offset relative to the
  current-turn candidate switcher.
- Follow new content only while the reader is genuinely near the bottom.
- `Jump to Latest` depends on measured distance from real content bottom.
- The collection document height must equal layout content height; stale item
  estimates must never create a blank scroll tail.
- Markdown parsing and height measurement are cached by content revision,
  presentation role, and exact text width.
- Resizing reflows text while preserving the visible semantic anchor.
- Text remains selectable and copyable across user, answer, code, and work rows.

## Visual Language

- Native sidebar, toolbar, inspector, materials, controls, and SF Symbols.
- One uninterrupted conversation background; no nested decorative cards.
- User messages use alignment and a restrained tint.
- Codex answers use strong typography and whitespace, not a large card.
- Work uses secondary typography and compact semantic rows.
- Recommendation uses a star and selection state, never animation or a thick
  side rail.
- Errors appear beside the failed operation, not as unrelated global noise.
- A completed Agent whose candidate workspace no longer exists is labelled
  `Unavailable`; the turn is never presented as ready to use.
- Labels use plain language. Protocol IDs and filesystem internals live only in
  diagnostics.

## Acceptance Scenarios

Every packaged build must be exercised with real pcrd data in these states:

- New Workspace and new conversation.
- Resume with several long turns.
- Primary Agents queued, running, partially complete, failed, and killed.
- Synthesis pending, running, and partially failed.
- Review with dozens of candidates and a manually selected non-recommended
  branch.
- More and live Retry before Synthesis closes.
- Queue editing, countdown, manual branch switch, and automatic dispatch.
- Use Result, continuation, ambiguous sync recovery, and cleanup retry.
- Workspace and Computer switching during foreground and background work.
- App quit and relaunch during submission, running, review, and finalization.
- Narrow, default, and wide windows.
- Long Chinese and English Markdown, code, links, tables, formulas, and
  selectable multiline text.
- Scroll at top, middle, near bottom, and exact bottom while live content grows.

Passing unit tests is necessary but not sufficient. The signed app in
`/Applications` must be used against the live daemon, and the visible state must
match the authoritative run and transcript responses.
