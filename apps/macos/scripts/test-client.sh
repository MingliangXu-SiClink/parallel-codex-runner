#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUTPUT="$ROOT/.build/pcr-macos-contract-tests"
contract_home=$(mktemp -d "${TMPDIR:-/tmp}/pcr-contract.XXXXXXXX")
trap 'rm -rf -- "$contract_home"' EXIT

run_contract() (
  unset PCR_STATE_DB_PATH PCR_STATE_DB_DIR PCR_CODEX_AUTH_SOURCE CODEX_HOME
  export HOME="$contract_home" CFFIXED_USER_HOME="$contract_home"
  "$@"
)

compile_swift() {
  if [ -n "${PCR_MAC_SDK:-}" ]; then
    swiftc -sdk "$PCR_MAC_SDK" "$@"
  else
    swiftc "$@"
  fi
}

# Static guards for security, architecture and product invariants. They match stable
# identifiers or banned patterns only; behavior belongs in the compiled tests below and in
# the SwiftPM suites run by test-transcript-layout.sh.

# Security and process lifetime.

if rg -n 'import (Security|LocalAuthentication)|\bSecItem[A-Za-z]*\b|\bkSec[A-Za-z]+\b' \
    "$ROOT/Sources/PCRRemoteMac"; then
  printf '%s\n' "The macOS client must not access the login Keychain at runtime." >&2
  exit 1
fi

if sed -n '/func applicationShouldTerminate(/,/private func flushPersistentState/p' \
    "$ROOT/Sources/PCRRemoteMac/App/PCRRemoteMacApp.swift" | \
    rg -q 'prepareVisibleResultForContextTransition|acceptSelectedAgent|selectedAgent|activeRun|syncBack|terminateLater|Task[[:space:]]*\{'; then
  printf '%s\n' "Client exit must persist the view without resolving, adopting or stopping a result." >&2
  exit 1
fi

# Queues and prompt state.

if rg -n 'RemovedQueuedMessage|removedQueuedMessage|undoQueuedMessageRemoval|Queued message removed|Undo removal|已移除排队消息|撤销移除' \
    "$ROOT/Sources/PCRRemoteMac" -g '*.swift'; then
  printf '%s\n' "Removing a queued message must not retain an undo record or offer to reinsert it." >&2
  exit 1
fi

if rg -n 'remoteTurnTransition\s*=' \
    "$ROOT/Sources/PCRRemoteMac/State/AppModel+FollowUps.swift"; then
  printf '%s\n' "Reading a workspace queue must not suspend conversation navigation or input." >&2
  exit 1
fi

if rg -n '@Published var prompt( =|History)' "$ROOT/Sources/PCRRemoteMac/State/AppModel.swift"; then
  printf '%s\n' "Typing must not publish AppModel; prompt text must stay out of its published state." >&2
  exit 1
fi

if rg -U -n 'set:\s*\{[^}]*cancelStorageUsage' \
    "$ROOT/Sources/PCRRemoteMac/App/ContentView.swift"; then
  printf '%s\n' "Dismissing the storage dialog must not cancel its pending prompt." >&2
  exit 1
fi

# Execution configuration.

if rg -n '\.popover\(|Apply count|应用数量' "$ROOT/Sources/PCRRemoteMac/Conversation/ComposerExecutionConfiguration.swift"; then
  printf '%s\n' "Execution editors must stay in the upward window-bounded surface and counts must apply directly." >&2
  exit 1
fi

if rg -n '\.truncationMode\(|\.lineLimit\(1\)|…' "$ROOT/Sources/PCRRemoteMac/Conversation/ComposerExecutionConfiguration.swift"; then
  printf '%s\n' "Execution configuration must show full labels by wrapping, never by truncating or adding omission marks." >&2
  exit 1
fi

if rg -n 'Text\(scope\)' "$ROOT/Sources/PCRRemoteMac/Conversation/ComposerExecutionConfiguration.swift"; then
  printf '%s\n' "Execution scope belongs in help/accessibility, not a permanent configuration label." >&2
  exit 1
fi

if rg -n 'ExecutionStageEditor|ExecutionOptionEditor|ExecutionEditorSelection' \
    "$ROOT/Sources/PCRRemoteMac/Conversation/ComposerExecutionConfiguration.swift"; then
  printf '%s\n' "Selecting an execution option must open a local menu, not expand the configuration panel." >&2
  exit 1
fi

# Display zoom.

if rg -n '\.font\(\.system\(size:' "$ROOT/Sources/PCRRemoteMac"; then
  printf '%s\n' \
    "Fixed system fonts must use appScaledSystemFont so display zoom applies consistently." >&2
  exit 1
fi

if rg -n '\.font\(' \
    "$ROOT/Sources/PCRRemoteMac/App/ContentView.swift" \
    "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationWorkspaceView.swift" \
    "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationHeader.swift" \
    "$ROOT/Sources/PCRRemoteMac/Workbench/WorkspaceNavigationSidebar.swift" \
    "$ROOT/Sources/PCRRemoteMac/Settings/ConnectionViews.swift" \
    "$ROOT/Sources/PCRRemoteMac/Settings/RunConfigurationViews.swift" \
    "$ROOT/Sources/PCRRemoteMac/Review/WorkspaceFiles.swift" \
    "$ROOT/Sources/PCRRemoteMac/Results/ConversationResultsInspector.swift" \
    "$ROOT/Sources/PCRRemoteMac/Results/ConversationResultDetails.swift" \
    "$ROOT/Sources/PCRRemoteMac/Results/ConversationResultActions.swift" \
    "$ROOT/Sources/PCRRemoteMac/Results/ResultFilesView.swift"; then
  printf '%s\n' \
    "Live views must use appScaledTextStyle or appScaledSystemFont so display zoom applies consistently." >&2
  exit 1
fi

if ! rg -F -n 'ClientWindowDisplayCommands()' \
    "$ROOT/Sources/PCRRemoteMac/App/PCRRemoteMacApp.swift" >/dev/null; then
  printf '%s\n' "The View menu must keep its display zoom commands." >&2
  exit 1
fi

if ! rg -Fq 'state.textScale = model.appTextSize.transcriptScale' "$ROOT/Sources/PCRRemoteMac/Workbench/WorkspaceNavigationSidebar.swift" \
    || ! rg -Fq 'state.textScale' "$ROOT/OrcaConversation/workbench.tsx"; then
  printf '%s\n' "Project rows and navigation controls must follow the app display scale." >&2
  exit 1
fi

# Orca workbench surfaces.

if ! rg -Fq '<SidebarContentViewport>' "$ROOT/OrcaConversation/sidebar.tsx" \
    || ! rg -Fq '<SidebarSectionHeader' "$ROOT/OrcaConversation/sidebar.tsx" \
    || ! rg -Fq 'SidebarSplitPersistence(' "$ROOT/Sources/PCRRemoteMac/App/ContentView.swift"; then
  printf '%s\n' "Project groups share a scrolling sidebar with a persistent window divider." >&2
  exit 1
fi

if ! rg -Fq '<ProjectHeaderActions>' "$ROOT/OrcaConversation/sidebar.tsx" \
    || ! rg -Fq 'sidebarStyles.link' "$ROOT/OrcaConversation/sidebar.tsx" \
    || ! rg -Fq 'await model.selectMachine(id)' "$ROOT/Sources/PCRRemoteMac/Workbench/WorkspaceNavigationSidebar.swift"; then
  printf '%s\n' "Project actions and the device picker must operate from the same sidebar." >&2
  exit 1
fi

if rg -n 'MachineWorkspaceGroup' "$ROOT/Sources/PCRRemoteMac/App/ContentView.swift"; then
  printf '%s\n' "Computers, workspaces, and conversations must not form a nested control tree." >&2
  exit 1
fi

if ! rg -Fq 'guard workspace.available || model.workspaceDirectoryIsCached || !workspace.lastRunId.isEmpty' "$ROOT/Sources/PCRRemoteMac/Workbench/WorkspaceNavigationSidebar.swift" \
    || ! rg -Fq 'workspacePendingRemoval = workspace' "$ROOT/Sources/PCRRemoteMac/Workbench/WorkspaceNavigationSidebar.swift" \
    || ! rg -Fq "act('remove')" "$ROOT/OrcaConversation/sidebar.tsx"; then
  printf '%s\n' "Unavailable project rows must still offer workspace removal with confirmation." >&2
  exit 1
fi

if ! rg -Fq '<WorkspaceTabBar' "$ROOT/OrcaConversation/workbench.tsx" \
    || ! rg -Fq '<NativeChatSurfaceFindBar' "$ROOT/OrcaConversation/app.tsx" \
    || ! rg -Fq 'ConversationTransientNotices(' "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationWorkspaceView.swift"; then
  printf '%s\n' "Keep the title and file preview in the header and search and notices in the conversation." >&2
  exit 1
fi

if ! rg -Fq '<AnswerProvider' "$ROOT/OrcaConversation/app.tsx" \
    || ! rg -Fq '<AnswerSlot id={message.id}' "$ROOT/OrcaConversation/build.mjs" \
    || ! rg -Fq '<BranchStrip key={ctx.tabs.run}' "$ROOT/OrcaConversation/answer-branches.tsx" \
    || ! rg -Fq 'role="tablist"' "$ROOT/OrcaConversation/answer-branches.tsx" \
    || ! rg -Fq 'AnswerSidebar(run: run)' "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationWorkspaceView.swift" \
    || ! rg -Fq 'AgentComparisonView(request: request' "$ROOT/Sources/PCRRemoteMac/App/ContentView.swift" \
    || rg -Fq 'sheet(item: $model.comparisonRequest' "$ROOT/Sources/PCRRemoteMac/App/ContentView.swift" \
    || ! rg -Fq 'DEFAULT_WORKSPACE_CARD_TEMPLATE' "$ROOT/OrcaConversation/project-card.tsx"; then
  printf '%s\n' "Keep the Orca workspace card, pinned answer tabs, answer list and in-window comparison." >&2
  exit 1
fi

if ! rg -Fq 'setAppearance(snapshot.dark, snapshot.textScale' "$ROOT/OrcaConversation/app.tsx" \
    || ! rg -Fq 'surface.find.open?.()' "$ROOT/OrcaConversation/app.tsx"; then
  printf '%s\n' "Find must use the same Orca appearance and scale as the transcript." >&2
  exit 1
fi

if ! rg -Fq 'state.textScale' "$ROOT/OrcaConversation/settings-page.tsx" \
    || ! rg -Fq 'OrcaSurface(close: close)' "$ROOT/Sources/PCRRemoteMac/Workbench/WorkbenchOverlay.swift"; then
  printf '%s\n' "Settings must follow the workbench appearance and reload in the same interface." >&2
  exit 1
fi

# Conversation renderer and result inspector.

if rg -q 'usesOrcaConversation|adjacentAgentButton|conversationMenu|PromptComposer\(' "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationWorkspaceView.swift" \
    || ! rg -Fq 'ConversationInspectorButton(isVisible:' "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationWorkspaceView.swift" \
    || ! rg -Fq 'case "select" where state.highlightedAgent != id: await model.selectAgent(id)' "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationWorkspaceView.swift"; then
  printf '%s\n' "The conversation must have one renderer, direct Agent tabs and a result inspector toggle." >&2
  exit 1
fi

if ! rg -Fq 'WorkbenchHorizontalScroll(' "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationWorkspaceView.swift" \
    || ! rg -Fq 'WorkbenchSplitColumns(' "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationWorkspaceView.swift" \
    || rg -n 'inspectorCoversConversation|\.inspector\(' \
      "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationWorkspaceView.swift" \
      "$ROOT/Sources/PCRRemoteMac/App/ContentView.swift" >/dev/null; then
  printf '%s\n' \
    "Results and file review must be adjacent scrollable columns, never cover conversation controls." >&2
  exit 1
fi

if rg -U -n 'struct ResultStatusGlyph[\s\S]*ProgressView' \
    "$ROOT/Sources/PCRRemoteMac/Results/ConversationResultsInspector.swift" >/dev/null; then
  printf '%s\n' "Agent execution states must use stable glyphs, not loading controls." >&2
  exit 1
fi

if rg -n 'Task\.sleep|LazyVStack|ScrollViewReader' \
    "$ROOT/Sources/PCRRemoteMac/Results/ConversationResultsInspector.swift"; then
  printf '%s\n' \
    "Result details must show the committed Agent directly, without a delayed candidate-list reveal." >&2
  exit 1
fi

if ! rg -Fq 'conversationAgentDisplayStatus(' "$ROOT/Sources/PCRRemoteMac/Results/ConversationResultsInspector.swift" \
    || rg -Fq 'conversationAgentDisplayStatus(' "$ROOT/Sources/PCRRemoteMac/Results/ConversationResultDetails.swift"; then
  printf '%s\n' "Result details must not repeat the Agent status already shown by the inspector." >&2
  exit 1
fi

# Windows and machines.

if ! rg -n 'ParallelCodex\.MainWindowFrame\.v1' \
    "$ROOT/Sources/PCRRemoteMac/App/ContentView.swift" >/dev/null \
    || ! rg -n 'initialWindowSize = MainWindowFrameStore\.initialSize' \
    "$ROOT/Sources/PCRRemoteMac/App/PCRRemoteMacApp.swift" >/dev/null \
    || ! rg -n 'window\.frameDescriptor' \
    "$ROOT/Sources/PCRRemoteMac/App/ContentView.swift" >/dev/null; then
  printf '%s\n' "The main window must persist its size under a stable key." >&2
  exit 1
fi

if ! rg -F -n 'Window(AppIdentity.productName, id: "main")' \
      "$ROOT/Sources/PCRRemoteMac/App/PCRRemoteMacApp.swift" >/dev/null \
    || ! rg -F -n 'ClientWindowContent(windowID: id, delegate: appDelegate)' \
      "$ROOT/Sources/PCRRemoteMac/App/PCRRemoteMacApp.swift" >/dev/null \
    || ! rg -F -n '_model = StateObject(wrappedValue: AppModel(windowID: windowID))' \
      "$ROOT/Sources/PCRRemoteMac/App/ClientWindows.swift" >/dev/null \
    || ! rg -F -n '.focusedSceneObject(model)' \
      "$ROOT/Sources/PCRRemoteMac/App/ClientWindows.swift" >/dev/null \
    || rg -U -n 'WindowGroup\([\s\S]{0,240}environmentObject\(model\)' \
      "$ROOT/Sources/PCRRemoteMac/App/PCRRemoteMacApp.swift" >/dev/null; then
  printf '%s\n' \
    "The shared desktop model must not be exposed through mirrored multi-window sessions." >&2
  exit 1
fi

if ! rg -Fq 'case localMachine(String)' "$ROOT/Sources/PCRRemoteMac/Client/PcrdClient.swift" \
    || ! rg -Fq 'localDaemonMachineID' "$ROOT/Sources/PCRRemoteMac/State/AppModel+MachineContext.swift" \
    || ! rg -Fq '.localMachine(' "$ROOT/Sources/PCRRemoteMac/State/AppModel+MachineContext.swift"; then
  printf '%s\n' \
    "The desktop app must use the local socket when the selected computer is this Mac." >&2
  exit 1
fi

mkdir -p "$(dirname -- "$OUTPUT")"
compile_swift \
  "$ROOT/Sources/PCRRemoteMac/App/AppLanguage.swift" \
  "$ROOT/Sources/PCRRemoteMac/App/AppAppearance.swift" \
  "$ROOT/Sources/PCRRemoteMac/App/ParallelCodexVisualStyle.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/ExecutionActivityIndicator.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/MachineContext.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/ConnectionModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/WorkspaceModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/RunSettingsModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/GeneratedConversationProtocol.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/AgentActivityReaderState.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/AgentQuestions.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/Models.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/AgentDisplayName.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/AgentDiffSummary.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/RunProtocolModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/ChatGPTArchiveClient.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/ImportedConversationModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/CodexConversationPicker.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/FollowUpProtocolModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/App/DesktopState.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/Transcript.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationFind.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/TranscriptScrollSupport.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationHistory.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationPresentation.swift" \
  "$ROOT/Sources/PCRRemoteMac/State/ConversationContextTransition.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/InternetDate.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/WorkspaceConversations.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/OrcaTargetModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/ConversationSearch.swift" \
  "$ROOT/Sources/PCRRemoteMac/State/ConversationSurfaceState.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/PcrdClient.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/ClientBlockingIO.swift" \
  "$ROOT/Sources/PCRRemoteMac/State/PromptSubmissionPlan.swift" \
  "$ROOT/Sources/PCRRemoteMac/State/WorkspaceRunState.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/DomainStateRepositories.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/NativeMultilineEditor.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/WorkspaceLink.swift" \
  "$ROOT/Tests/ProtocolContract/main.swift" \
  -o "$OUTPUT"
run_contract "$OUTPUT"

RELAY_OUTPUT="$ROOT/.build/pcr-macos-desktop-state-tests"
compile_swift \
  -parse-as-library \
  "$ROOT/Sources/PCRRemoteMac/Client/InternetDate.swift" \
  "$ROOT/Sources/PCRRemoteMac/App/AppLanguage.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/MachineContext.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/ConnectionModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/WorkspaceModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/RunSettingsModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/GeneratedConversationProtocol.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/AgentActivityReaderState.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/AgentQuestions.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/Models.swift" \
  "$ROOT/Sources/PCRRemoteMac/Models/RunProtocolModels.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/ChatGPTArchiveClient.swift" \
  "$ROOT/Sources/PCRRemoteMac/Conversation/CodexConversationPicker.swift" \
  "$ROOT/Sources/PCRRemoteMac/App/DesktopState.swift" \
  "$ROOT/Sources/PCRRemoteMac/State/PromptSubmissionPlan.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/PcrdClient.swift" \
  "$ROOT/Sources/PCRRemoteMac/Client/ClientBlockingIO.swift" \
  "$ROOT/Tests/RelayBootstrap/main.swift" \
  -o "$RELAY_OUTPUT"
run_contract "$RELAY_OUTPUT"

bash "$ROOT/scripts/test-transcript-layout.sh"
bash "$ROOT/scripts/test-app-icon.sh"
