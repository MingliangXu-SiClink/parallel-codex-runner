import SwiftUI

enum AgentReviewMode: String, Hashable {
    case answer, changes
}

struct AgentComparisonRequest: Identifiable {
    let id = UUID()
    let context: ReviewContext
    let agents: [Int]
    let otherAgent: Int?
}

@MainActor
extension AppModel {
    func readAnswer(_ context: ReviewContext, comparisonID: UUID? = nil) async {
        guard comparisonRequest?.id == comparisonID, isCurrentAnswerContext(context),
              let id = context.agent, let state = currentConversationAgentSwitchState,
              state.selectionEnabled, state.agents.contains(where: { $0.agent == id }) else { return }
        if comparisonID != nil { comparisonRequest = nil }
        await selectAgent(id)
    }

    func quoteComparedAnswer(_ answer: String, context: ReviewContext) {
        let composer = OrcaComposer(model: self, runState: convState)
        guard let origin = comparisonRequest?.context, isCurrentAnswerContext(origin),
              isCurrentAnswerContext(context), let number = context.agent,
              activeRun?.agents.contains(where: { $0.agent == number }) == true,
              composer.acceptsText, !answer.isEmpty else { return }
        NativeMultilineEditorCommitRegistry.shared.commitPendingText()
        let quoted = answer.components(separatedBy: "\n").map { "> " + $0 }.joined(separator: "\n")
        let text = prompt + (prompt.isEmpty ? "" : "\n\n") + quoted + "\n\n"
        composer.updateDraft(text, scope: composer.scope, selection: PromptEditorSelection(location: text.utf16.count, length: 0))
        comparisonRequest = nil
        promptFocusRequestSequence &+= 1
    }

    func presentAgentComparison(with other: ReviewContext? = nil) {
        guard let run = activeRun, let workspaceID = selectedWorkspaceID,
              let state = currentConversationAgentSwitchState, state.runID == run.runId,
              state.selectionEnabled, comparisonRequest == nil else { return }
        let ids = OrcaWorkspaceTabs.savedAgentOrder(self, state: state)
        guard ids.count > 1 else { return }
        if let other {
            guard isCurrentAnswerContext(other), let target = other.agent, let selectedAgent,
                  state.pendingAgent == nil, target != selectedAgent,
                  ids.contains(target), ids.contains(selectedAgent) else { return }
        }
        comparisonRequest = AgentComparisonRequest(
            context: ReviewContext(target: client.currentTarget(), workspaceID: workspaceID,
                                   runID: run.runId, agent: selectedAgent,
                                   conversationID: selectedConversationID),
            agents: ids,
            otherAgent: other?.agent
        )
    }
}

struct AgentReviewPane: View {
    @EnvironmentObject private var model: AppModel
    let context: ReviewContext
    let mode: AgentReviewMode
    var initialFile: String? = nil
    var localAnswer: String? = nil
    var useAnswer: (() -> Void)? = nil

    var body: some View {
        AgentReviewPaneContent(
            review: model.reviewStore,
            context: context,
            mode: mode,
            initialFile: initialFile,
            localAnswer: localAnswer,
            useAnswer: useAnswer
        )
    }
}

private struct AgentReviewPaneContent: View {
    @EnvironmentObject private var model: AppModel
    @ObservedObject var review: ReviewPanelStore
    @Environment(\.appTextSize) private var textSize
    @StateObject private var loader = AgentReviewLoader()
    @State private var selectedFile: String?
    @State private var selectionContext: ReviewContext?
    @State private var retrySequence = 0
    @State private var consumedRetrySequence = 0
    @State private var showSource = false
    let context: ReviewContext
    let mode: AgentReviewMode
    var initialFile: String? = nil
    var localAnswer: String? = nil
    var useAnswer: (() -> Void)? = nil

    private struct LoadRequest: Hashable {
        let context: ReviewContext
        let mode: AgentReviewMode
        let file: String?
        let retry: Int
        let usingTranscript: Bool
    }

    private var key: AgentReviewKey { AgentReviewKey(context: context, mode: mode) }
    private var requestedFile: String? { selectionContext == context ? selectedFile : initialFile }
    private var fileIndex: ResultFileIndex? {
        guard mode == .changes, let run = context.runID, let agent = context.agent else { return nil }
        let key = model.agentDiffSummaryKey(machineID: context.target.machineID, workspaceID: context.workspaceID,
                                            runID: run, agent: agent)
        guard let summary = review.agentDiffSummaries[key], !summary.truncated, !summary.unavailable else { return nil }
        return summary.index
    }
    private var snapshot: AgentReviewSnapshot? { loader.loadedKey == key ? loader.snapshot : nil }
    private var currentFile: ReviewFile? {
        guard let snapshot else { return nil }
        if let path = requestedFile ?? snapshot.paths.first {
            return snapshot.completeFiles.first { $0.path == path }
        }
        return snapshot.completeFiles.first
    }

    private var shouldRefresh: Bool {
        model.activeRun?.runId == context.runID &&
            model.activeRun?.agents.first { $0.agent == context.agent }?.isTerminal == false
    }

    private var answer: String? {
        guard mode == .answer else { return nil }
        if let localAnswer { return localAnswer }
        guard !loader.loading, loader.error == nil, snapshot?.hasMore == false else { return nil }
        return snapshot?.text
    }

    private var copyText: String { currentFile?.text ?? "" }

    private var copyButton: some View {
        Button {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(copyText, forType: .string)
        } label: { Image(systemName: "doc.on.doc") }
            .help(model.appLanguage.text("复制文件差异", "Copy file changes"))
            .buttonStyle(.borderless)
            .disabled(copyText.isEmpty)
    }

    var body: some View {
        VStack(spacing: 0) {
            if mode == .changes, let snapshot, !snapshot.paths.isEmpty {
                ReviewFilePicker(paths: snapshot.paths, selection: requestedFile ?? snapshot.paths[0],
                    language: model.appLanguage) { path in
                    selectionContext = context
                    selectedFile = path
                }
                .id(context)
                .padding(12)
                Divider()
            }
            if let file = currentFile, mode == .changes {
                if VisualPreviewKind.resolve(path: file.path) != nil && !showSource {
                    FileComparisonView(context: context, path: file.path, live: shouldRefresh)
                        .id("visual:\(context):\(file.path)")
                } else {
                ReviewTextView(text: file.text, isDiff: true, fontSize: 13 * textSize.scale,
                    filePath: file.path,
                    initialPosition: model.agentReviewCache.position(for: key, file: file.path),
                    onSavePosition: { model.agentReviewCache.remember($0, for: key, file: file.path) },
                    onSelection: { selection in
                        model.addReviewReference(context: context,
                            file: file.path + " [Diff]", selection: selection)
                        model.comparisonRequest = nil
                    })
                    .id("\(context):\(file.path)")
                }
            } else if let answer, !answer.isEmpty {
                ComparedAnswer(context: context, source: answer, useAnswer: useAnswer)
            } else {
                VStack(spacing: 12) {
                    if loader.loading {
                        ProgressView().accessibilityLabel(mode == .answer
                            ? model.appLanguage.text("正在读取回答", "Loading answer")
                            : model.appLanguage.text("正在打开文件", "Opening file"))
                    }
                    else if loader.error == nil {
                        Image(systemName: mode == .changes ? "doc" : "text.bubble")
                        Text(mode == .changes ? model.appLanguage.text("没有文件更改", "No file changes")
                             : model.appLanguage.text("尚无最终回答", "No final answer yet"))
                    }
                }
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            if let error = loader.error, mode == .changes || localAnswer == nil {
                HStack {
                    Text(error).textSelection(.enabled).lineLimit(3)
                    Spacer()
                    Button(model.appLanguage.text("重试", "Retry")) { retrySequence &+= 1 }
                        .disabled(loader.loading)
                        .accessibilityIdentifier("review.diff-retry")
                }.padding(12)
            }
            if mode == .changes {
                HStack {
                    if let file = currentFile, VisualPreviewKind.resolve(path: file.path) != nil {
                        Picker(model.appLanguage.text("显示方式", "Display"), selection: $showSource) {
                            Image(systemName: "photo.on.rectangle").tag(false)
                            Image(systemName: "chevron.left.forwardslash.chevron.right").tag(true)
                        }.pickerStyle(.segmented).labelsHidden().frame(width: 78)
                            .help(model.appLanguage.text("预览或原始差异", "Preview or raw changes"))
                    }
                    copyButton
                    Spacer()
                }.padding(12)
            }
        }
        .task(id: LoadRequest(context: context, mode: mode, file: requestedFile, retry: retrySequence,
                              usingTranscript: localAnswer != nil)) {
            if mode == .answer && localAnswer != nil { return }
            let retry = retrySequence != consumedRetrySequence
            consumedRetrySequence = retrySequence
            await loader.load(client: model.client, context: context, mode: mode,
                language: model.appLanguage, cache: model.agentReviewCache, requestedFile: requestedFile,
                fileIndex: fileIndex, refresh: mode == .answer || (retry && snapshot?.isReady(mode: mode, file: requestedFile) == true))
            while !Task.isCancelled && shouldRefresh && loader.error == nil {
                do { try await Task.sleep(for: .seconds(8)) } catch { return }
                guard !Task.isCancelled else { return }
                await loader.load(client: model.client, context: context, mode: mode,
                    language: model.appLanguage, cache: model.agentReviewCache,
                    requestedFile: requestedFile, fileIndex: fileIndex, refresh: true)
            }
        }
    }
}

struct ReviewFilePicker: View {
    let paths: [String]
    let selection: String
    let language: AppLanguage
    let onSelect: (String) -> Void

    @State private var presented = false
    @State private var query = ""
    @FocusState private var searchFocused: Bool

    var body: some View {
        Button {
            query = ""
            presented.toggle()
        } label: {
            HStack {
                Text(verbatim: selection)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: "chevron.up.chevron.down")
            }
        }
        .help(selection)
        .accessibilityLabel(language.text("选择差异文件", "Choose changed file"))
        .accessibilityValue(selection)
        .accessibilityIdentifier("review.file-picker")
        .popover(isPresented: $presented, arrowEdge: .bottom) {
            fileList
        }
    }

    private var fileList: some View {
        let search = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let matches = matchingPaths(for: search)

        return VStack(alignment: .leading, spacing: 8) {
            TextField(language.text("搜索文件路径", "Search file paths"), text: $query)
                .textFieldStyle(.roundedBorder)
                .accessibilityIdentifier("review.file-search")
                .focused($searchFocused)
                .onSubmit {
                    if matches.count == 1, let path = matches.first { choose(path) }
                }
            if matches.isEmpty {
                Text(language.text("没有匹配的文件", "No matching files"))
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 2) {
                        ForEach(matches, id: \.self) { path in
                            Button { choose(path) } label: {
                                HStack(alignment: .firstTextBaseline, spacing: 8) {
                                    Text(verbatim: path)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                    if path == selection { Image(systemName: "checkmark") }
                                }
                                .padding(6)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityAddTraits(path == selection ? .isSelected : [])
                        }
                    }
                }
                .id(search)
                .accessibilityIdentifier("review.file-list")
            }
        }
        .padding(10)
        .frame(width: 440, height: 330)
        .onAppear { searchFocused = true }
    }

    func matchingPaths(for search: String) -> [String] {
        search.isEmpty ? paths : paths.filter { $0.localizedStandardContains(search) }
    }

    private func choose(_ path: String) {
        presented = false
        onSelect(path)
    }
}
