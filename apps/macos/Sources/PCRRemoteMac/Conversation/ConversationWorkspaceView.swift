import SwiftUI

struct WorkspaceWorkbench: View {
    var headerLeadingInset: CGFloat = 24
    @EnvironmentObject private var model: AppModel

    var body: some View {
        WorkspaceWorkbenchContent(headerLeadingInset: headerLeadingInset, review: model.reviewStore)
    }
}

private struct WorkspaceWorkbenchContent: View {
    var headerLeadingInset: CGFloat = 24
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var convState: ConversationRunState
    @ObservedObject var review: ReviewPanelStore
    @State private var previews: AnswerPreviews?
    @State private var heldReviewTab: String?
    @State private var jumpToLatestRequest = 0
    @State private var conversationFindCommandRequest = ConversationFindCommandRequest.idle
    var body: some View {
        GeometryReader { geometry in
            if let workspace = model.selectedWorkspace {
                conversationBody(workspace: workspace, availableWidth: geometry.size.width)
            } else {
                VStack(spacing: 0) {
                    tabBar
                    if model.connectionLoading {
                        VStack(spacing: 12) {
                            ProgressView().controlSize(.large)
                            Text(model.appLanguage.text("正在连接设备", "Connecting to your computer"))
                                .appScaledTextStyle(.headline)
                            Text(model.appLanguage.text("正在加载工作区和对话", "Loading workspaces and conversations"))
                                .appScaledTextStyle(.body)
                                .foregroundStyle(.secondary)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else {
                        EmptyState(title: model.appLanguage.text("选择一个工作区", "Select a Workspace"),
                                   systemImage: "folder")
                    }
                }
            }
        }
        .background(ParallelCodexVisualStyle.canvas)
        .onChange(of: model.selectedWorkspaceID) { _ in
            heldReviewTab = nil
        }
        .onChange(of: review.workspaceFileLoading) { if $0 { heldReviewTab = nil } }
        .onChange(of: review.diffLoading) { if $0 { heldReviewTab = nil } }
        .onReceive(review.$diffPresented) { if $0 { heldReviewTab = nil } }
    }

    private var tabBar: some View {
        ConversationHeader(leadingInset: headerLeadingInset, review: reviewTab,
            showReview: { heldReviewTab = nil },
            showConversation: { heldReviewTab = reviewTab?.id },
            closeReview: {
                if review.workspaceDocument != nil { model.dismissWorkspaceDocument() }
                else { review.diffPresented = false }
                heldReviewTab = nil
            }) {
            if let state = model.currentConversationAgentSwitchState, state.agents.count > 1 {
                Button { model.presentAgentComparison() } label: {
                    Label(model.appLanguage.text("对比", "Compare"), systemImage: "rectangle.split.2x1")
                        .appScaledSystemFont(size: 13, weight: .medium)
                        .padding(.horizontal, 9).frame(height: 30).contentShape(Rectangle())
                }
                .buttonStyle(InlineActionButtonStyle())
                .foregroundStyle(ParallelCodexVisualStyle.primaryText)
                .help(model.appLanguage.text("并排对比两份回答", "Compare two answers side by side"))
                .accessibilityIdentifier("conversation.compare")
            }
            if model.selectedWorkspace != nil {
                ConversationInspectorButton(isVisible: $model.resultsInspectorVisible)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private var reviewTab: OrcaReviewTab? {
        if let doc = review.workspaceDocument, review.workspaceFilePresented {
            let id = doc.id.uuidString
            return .init(id: id, title: doc.name, detail: doc.relativePath, isDiff: false, visible: heldReviewTab != id)
        }
        if review.diffPresented {
            let context = review.diffContext
            let id = ["diff", context?.workspaceID ?? "", context?.runID ?? "", String(context?.agent ?? 0)].joined(separator: "/")
            let name = model.appLanguage.text("文件差异", "File changes")
            return .init(id: id, title: name, detail: name, isDiff: true, visible: heldReviewTab != id)
        }
        return nil
    }

    @ViewBuilder
    private func conversationBody(
        workspace: RemoteWorkspace,
        availableWidth: CGFloat
    ) -> some View {
        let scale = model.appTextSize.scale
        let showsReview = review.reviewColumnPresented && (reviewTab?.visible ?? true)
        let showsList = model.resultsInspectorVisible
        let layout = WorkbenchColumnsLayout(
            availableWidth: availableWidth, scale: scale,
            showsResults: showsList, showsReview: showsReview
        )

        let samples = AnswerSamples(model: model, state: convState)
        let excerpts = previews?.matching(samples) ?? [:]
        GeometryReader { viewport in
            // Keep all three surfaces mounted. On small windows the columns
            // scroll horizontally instead of covering or replacing each other.
            WorkbenchHorizontalScroll(
                size: CGSize(width: layout.contentWidth, height: viewport.size.height),
                showsReview: showsReview
            ) {
                WorkbenchSplitColumns(
                    layout: layout,
                    showsResults: showsList,
                    showsReview: showsReview,
                    conversation: { columnEnvironment(
                        VStack(spacing: 0) {
                            tabBar
                            conversationColumn(workspace: workspace).environment(\.answerExcerpts, excerpts)
                        }
                    ) },
                    results: { columnEnvironment(
                        Group {
                            if showsList, let run = model.activeRun {
                                AnswerSidebar(run: run)
                                    .environment(\.answerExcerpts, excerpts)
                                    .id(OrcaWorkspaceTabs.orderKey(model, run: run.runId))
                            } else if showsList {
                                ConversationResultsInspector(run: nil, close: { model.resultsInspectorVisible = false })
                            }
                        }
                    ) },
                    review: { columnEnvironment(reviewContent) }
                )
            }
            .clipped()
        }
        .clipped()
        .task(id: samples, priority: .utility) {
            guard !samples.text.isEmpty else { previews = nil; return }
            guard let updated = try? await AnswerPreviews.prepare(samples, reusing: previews),
                  !Task.isCancelled else { return }
            previews = updated
        }
        .focusedSceneValue(
            \.conversationFindActions,
            ConversationFindActions(
                isEnabled: model.canFindInConversation,
                open: { requestConversationFind(.open) },
                next: { requestConversationFind(.next) },
                previous: { requestConversationFind(.previous) }
            )
        )
        .focusedSceneValue(
            \.conversationRunActions,
            ConversationRunActions(
                canSwitchAgent: (model.activeRun?.agents.count ?? 0) > 1
                    && !model.settingsPresented && !model.addAgentsPresented && !model.workbenchPresented,
                canStop: model.activeRun?.isWorking == true
                    && !convState.isRunOperationInProgress
                    && !model.settingsPresented && !model.addAgentsPresented && !model.workbenchPresented,
                canJumpToLatest: model.selectedWorkspace != nil && !model.workbenchPresented,
                canStartNewConversation: model.selectedWorkspace != nil
                    && !model.settingsPresented && !model.addAgentsPresented && !model.workbenchPresented,
                selectPreviousAgent: { Task { await model.selectAdjacentAgent(-1) } },
                selectNextAgent: { Task { await model.selectAdjacentAgent(1) } },
                stop: { Task { await model.stopCurrentRun() } },
                jumpToLatest: { jumpToLatestRequest += 1 },
                startNewConversation: { Task { await model.beginNewConversation() } }
            )
        )
    }

    private func columnEnvironment<Content: View>(_ content: Content) -> some View {
        content
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .clipped()
            .environmentObject(model)
            .environmentObject(convState)
            .environment(\.locale, model.appLanguage.locale)
            .environment(\.appLanguage, model.appLanguage)
            .environment(\.appTextSize, model.appTextSize)
            .environment(\.appAccentColor, model.appAccentColor)
            .environment(\.dynamicTypeSize, model.appTextSize.dynamicTypeSize)
            .preferredColorScheme(model.appColorMode.colorScheme)
            .tint(model.appAccentColor.color)
    }

    @ViewBuilder private var reviewContent: some View {
        VStack(spacing: 0) {
        if let issue = review.workspaceFileIssue {
            WorkspaceFileIssueView(review: review, issue: issue)
            Divider()
        }
        if let document = review.workspaceDocument {
            WorkspaceDocumentView(review: review, document: document).id(document.id)
        } else if review.diffPresented {
            AgentDiffView(review: review)
        } else {
            Spacer(minLength: 0)
        }
        }
        .overlay(alignment: .top) {
            if review.workspaceFileLoading {
                ProgressView(value: review.workspaceFileProgress)
                    .progressViewStyle(.linear)
                    .accessibilityLabel(model.appLanguage.text("正在打开文件", "Opening file"))
            }
        }
    }

    private func conversationColumn(workspace: RemoteWorkspace) -> some View {
        let key = model.selectedImportedHistoryKey
        return VStack(spacing: 0) {
            if let key, let load = model.importedHistoryLoad, load.key == key, let error = load.error {
                HStack {
                    Text(model.appLanguage.text("无法读取历史消息。", "Could not load message history.") + " " + error)
                    Button(model.appLanguage.text("重试", "Retry")) { Task { await model.loadImportedHistory(key) } }
                }
                .appScaledTextStyle(.caption)
                .padding(6)
            }
            AgentTranscriptView(
                questionAnswers: model.questionAnswers, workspace: workspace,
                jumpToLatestRequest: $jumpToLatestRequest, findCommandRequest: conversationFindCommandRequest,
                orcaComposer: OrcaComposer(model: model, runState: convState)
            )
        }
        .task(id: key) {
            if let key { await model.loadImportedHistory(key) }
        }
        .overlay(alignment: .top) {
            ConversationTransientNotices(
                warning: model.liveConversationWarning,
                error: model.errorMessage
            )
            .padding(.top, 8)
            .zIndex(4)
        }
    }

    private func requestConversationFind(_ command: ConversationFindCommand) {
        guard model.canFindInConversation else { return }
        conversationFindCommandRequest = conversationFindCommandRequest.advanced(
            to: command
        )
    }

}

// Own the horizontal viewport so each pane keeps its header and reading surface together.
struct WorkbenchHorizontalScroll<Content: View>: NSViewRepresentable {
    let size: CGSize
    var showsReview = false
    @ViewBuilder let content: Content

    func makeNSView(context: Context) -> WorkbenchColumnScrollView {
        let scroll = WorkbenchColumnScrollView()
        scroll.borderType = .noBorder
        scroll.drawsBackground = false
        scroll.hasHorizontalScroller = true
        scroll.hasVerticalScroller = false
        scroll.autohidesScrollers = true
        scroll.scrollerStyle = .overlay
        scroll.automaticallyAdjustsContentInsets = false
        let host = NSHostingView(rootView: content)
        host.sizingOptions = []
        if #available(macOS 13.3, *) { host.safeAreaRegions = [] }
        host.frame = NSRect(origin: .zero, size: size)
        scroll.documentView = host
        scroll.updateReviewVisibility(showsReview)
        return scroll
    }

    func updateNSView(_ scroll: WorkbenchColumnScrollView, context: Context) {
        guard let host = scroll.documentView as? NSHostingView<Content> else { return }
        host.rootView = content
        host.setFrameSize(size)
        scroll.updateReviewVisibility(showsReview)
    }
}

final class WorkbenchColumnScrollView: NSScrollView {
    private var showsReview = false
    private var revealPending = false
    private let scrollMotion = NativeScrollMotion()

    override func scrollWheel(with event: NSEvent) {
        scrollMotion.cancel()
        super.scrollWheel(with: event)
    }

    func updateReviewVisibility(_ visible: Bool) {
        if visible && !showsReview { revealPending = true }
        if !visible { revealPending = false }
        showsReview = visible
        needsLayout = true
    }

    override func layout() {
        super.layout()
        guard contentSize.width > 0, let documentView else { return }
        let maximumX = max(0, documentView.frame.width - contentSize.width)
        let targetX = revealPending ? maximumX : min(maximumX, max(0, contentView.bounds.minX))
        let reveal = revealPending
        revealPending = false
        // A newly opened file must be visible even when three columns do not fit.
        // Closing a pane also releases its previous horizontal scroll offset.
        guard abs(contentView.bounds.minX - targetX) > 0.5 else { return }
        scrollMotion.move(to: NSPoint(x: targetX, y: 0), in: self, animated: reveal)
    }
}

struct WorkbenchColumnsLayout {
    let conversationMinimum: CGFloat
    let resultsMinimum: CGFloat
    let reviewMinimum: CGFloat
    let contentWidth: CGFloat

    init(availableWidth: CGFloat, scale: CGFloat, showsResults: Bool, showsReview: Bool) {
        conversationMinimum = 360 * scale
        resultsMinimum = 260 * scale
        reviewMinimum = 320 * scale
        let minimum = conversationMinimum
            + (showsResults ? resultsMinimum + 1 : 0)
            + (showsReview ? reviewMinimum + 1 : 0)
        contentWidth = max(availableWidth, minimum)
    }
}

private struct ConversationTransientNotices: View {
    let warning: String?
    let error: String?

    private var hasContent: Bool {
        warning?.isEmpty == false || error?.isEmpty == false
    }

    var body: some View {
        if hasContent {
            VStack(spacing: ParallelCodexVisualStyle.Spacing.small) {
                if let warning, !warning.isEmpty {
                    LiveConversationWarning(message: warning)
                }
                if let error, !error.isEmpty {
                    ConversationOperationNotice(message: error)
                }
            }
            .frame(maxWidth: ParallelCodexVisualStyle.Layout.conversationColumnWidth)
            .padding(.horizontal, ParallelCodexVisualStyle.Spacing.xlarge)
            .frame(maxWidth: .infinity, alignment: .center)
        }
    }
}

private struct ConversationOperationNotice: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var convState: ConversationRunState
    let message: String

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(Color.orange)
                .padding(.top, 1)
            Text(message)
                .appScaledTextStyle(.callout)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
            Button {
                model.errorMessage = nil
            } label: {
                Image(systemName: "xmark")
                    .appScaledTextStyle(.caption, weight: .semibold)
            }
            .buttonStyle(.borderless)
            .help(model.appLanguage.text("关闭", "Dismiss"))
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .background(
            ParallelCodexVisualStyle.subtleSurface,
            in: RoundedRectangle(
                cornerRadius: ParallelCodexVisualStyle.Radius.panel,
                style: .continuous
            )
        )
        .overlay {
            RoundedRectangle(
                cornerRadius: ParallelCodexVisualStyle.Radius.panel,
                style: .continuous
            )
            .stroke(ParallelCodexVisualStyle.separator, lineWidth: 1)
        }
        .shadow(color: .black.opacity(0.09), radius: 10, y: 4)
    }
}

private struct LiveConversationWarning: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var convState: ConversationRunState
    let message: String

    var body: some View {
        HStack(spacing: 9) {
            Label(message, systemImage: "wifi.exclamationmark")
                .appScaledTextStyle(.caption)
                .foregroundStyle(.secondary)
            Spacer(minLength: 8)
            if model.liveConversationNeedsAction {
                Button { model.showAppSettings(.computers) } label: {
                    Label(model.appLanguage.text("连接设置", "Connection Settings"), systemImage: "gearshape")
                }.buttonStyle(.borderless)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(
            ParallelCodexVisualStyle.subtleSurface,
            in: RoundedRectangle(
                cornerRadius: ParallelCodexVisualStyle.Radius.panel,
                style: .continuous
            )
        )
        .overlay {
            RoundedRectangle(
                cornerRadius: ParallelCodexVisualStyle.Radius.panel,
                style: .continuous
            )
            .stroke(ParallelCodexVisualStyle.separator, lineWidth: 1)
        }
        .shadow(color: .black.opacity(0.08), radius: 10, y: 4)
        .help(message)
    }
}

private struct ConversationInspectorButton: View {
    @EnvironmentObject private var model: AppModel
    @Binding var isVisible: Bool

    var body: some View {
        Button { isVisible.toggle() } label: {
            Image(systemName: "sidebar.right")
                .foregroundStyle(isVisible ? Color.primary : .secondary)
                .appScaledSystemFont(size: 14)
                .frame(width: 30 * model.appTextSize.scale, height: 30 * model.appTextSize.scale)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(model.activeRun == nil)
        .help(model.appLanguage.text("显示或隐藏回答列表", "Toggle answer list"))
        .accessibilityLabel(model.appLanguage.text("回答列表", "Answers"))
        .accessibilityValue(isVisible
            ? model.appLanguage.text("已显示", "Visible")
            : model.appLanguage.text("已隐藏", "Hidden"))
        .accessibilityIdentifier("conversation.results")
    }
}

struct AgentTranscriptView: View {
    @Environment(\.answerExcerpts) private var excerpts
    @AppStorage(OrcaWorkspaceTabs.orderDefaultsKey) private var orderData = Data()
    @ObservedObject private var chatPreferences = ChatAppearancePreferences.shared
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var convState: ConversationRunState
    @Environment(\.colorScheme) private var colorScheme
    @ObservedObject var questionAnswers: AgentAnswerOutbox
    let workspace: RemoteWorkspace
    @Binding var jumpToLatestRequest: Int
    let findCommandRequest: ConversationFindCommandRequest
    let orcaComposer: OrcaComposer

    private var visibleConversationContextID: String {
        transcriptConversationContextID(
            selectedConversationID: convState.selectedConversationID,
            activeRunID: model.activeRun?.runId,
            workspaceLastRunID: workspace.lastRunId
        )
    }

    private var restoredAgentContext: Int? {
        let run = model.activeRun ?? model.selectedConversation.flatMap { conversation in
            conversation.runs.first { $0.runId == conversation.latestRunID }
        }
        if let run {
            let selectionKey = model.machineRunContextKey(
                workspaceID: workspace.workspaceId,
                runID: run.runId
            )
            let rememberedAgent = run.isWorking
                || !model.selectedAgentContextsWhileWorking.contains(selectionKey)
                ? model.selectedAgentsByContext[selectionKey]
                : nil
            if let restored = selectedAgentForRestoredRun(
                explicitSelection: rememberedAgent,
                cachedSelection: nil,
                run: run
            ) {
                return restored
            }
        }
        let conversationContext = "\(model.currentMachineContextID)\u{1f}\(workspace.workspaceId)\u{1f}\(visibleConversationContextID)"
        return model.transcriptScrollMemory.mostRecentlyUsedAgent(
            for: conversationContext,
            runID: visibleRunContextID
        )
    }

    private var visibleRunContextID: String {
        model.activeRun?.runId ?? model.selectedConversation?.latestRunID ?? "history"
    }

    private var searchNavigation: ConversationSearchNavigation? {
        guard let hit = model.conversationSearchNavigation, model.isCurrentMachine(hit.machineID),
              hit.workspaceID == workspace.workspaceId, hit.conversationID == convState.selectedConversationID else { return nil }
        return hit
    }

    private var scrollContext: String {
        let agent = transcriptAgentContextID(
            selectedAgent: convState.selectedAgent,
            restoredAgent: restoredAgentContext
        )
        return transcriptScrollContextID(
            machineID: model.currentMachineContextID,
            workspaceID: workspace.workspaceId,
            conversationID: visibleConversationContextID,
            runID: visibleRunContextID,
            agentID: agent
        )
    }

    var body: some View {
        let linkTarget = model.client.currentTarget()
        let linkConversation = convState.selectedConversationID
        let openLink: (URL, TranscriptBlock?) -> Void = { url, block in
            model.openTranscriptLink(url, reviewContext: ReviewContext(
                target: linkTarget, workspaceID: workspace.workspaceId,
                runID: block?.linkOrigin?.runID, agent: block?.linkOrigin?.agent,
                conversationID: linkConversation))
        }
        OrcaSurface { resources, failed in
            VStack(spacing: 0) {
                let blocks = model.selectedTranscriptBlocks
                let importKey = model.selectedImportedHistoryKey
                let history = model.importedHistory(for: importKey)
                let load = model.importedHistoryLoad
                let waitingForHistory = importKey.map { history == nil && (load?.key != $0 || load?.error == nil) } ?? false
                let navigation = searchNavigation
                let agent = model.activeRun?.agents.first { $0.agent == convState.selectedAgent }
                let tabs = OrcaWorkspaceTabs(model: model, order: WorkspaceSidebarOrder(data: orderData), excerpts: excerpts)
                let working = model.activeRun?.isWorking == true && agent?.isTerminal != true
                let startedAt = agent?.startedAt.flatMap(parseInternetDate)?.timeIntervalSince1970
                let activity = AgentActivityPresentation.detail(agent, language: model.appLanguage,
                    live: model.daemonOnline)
                let questions = blocks.compactMap(\.question).filter(\.editable).map {
                    OrcaQuestion(snapshot: $0, outbox: questionAnswers, target: linkTarget,
                        workspaceID: workspace.workspaceId)
                }
                OrcaConversationView(resources: resources, context: scrollContext, language: model.appLanguage,
                    textSize: model.appTextSize, dark: colorScheme == .dark, chatAppearance: chatPreferences.value, blocks: blocks,
                    revision: model.transcriptProjectionGeneration,
                    work: OrcaConversationWork(working: working, loading: model.isSelectedTimelineLoading || waitingForHistory,
                        expandWork: model.showsSelectedAgentWork, startedAt: startedAt.map { $0 * 1000 },
                        workedSeconds: agent?.seconds,
                        activity: activity.isEmpty ? nil : activity),
                    findCommand: findCommandRequest, revealLatest: jumpToLatestRequest,
                    diagnostics: model.conversationRenderDiagnostics, branches: tabs,
                    branchAction: { action, id, target, after in
                        guard let tabs, tabs.enabled else { return }
                        let context = ReviewContext(target: linkTarget, workspaceID: workspace.workspaceId,
                            runID: tabs.run, agent: id, conversationID: linkConversation)
                        guard model.isCurrentAnswerContext(context), model.comparisonRequest == nil,
                              let state = model.currentConversationAgentSwitchState, state.selectionEnabled,
                              state.agents.contains(where: { $0.agent == id }) else { return }
                        switch action {
                        case "select" where state.highlightedAgent != id: await model.selectAgent(id)
                        case "move":
                            guard let target else { return }
                            var order = WorkspaceSidebarOrder(data: orderData)
                            order.move(String(id), relativeTo: String(target), after: after,
                                available: tabs.items.map { String($0.agent) },
                                machine: OrcaWorkspaceTabs.orderKey(model, run: tabs.run))
                            if order.data != orderData { orderData = order.data }
                        case "use" where tabs.canUse && model.selectedAgent == id && tabs.displayed == id:
                            await model.useAnswer(context)
                        case "review" where tabs.canReevaluate && model.selectedAgent == id:
                            await model.reviewResultsAgain()
                        case "list": model.resultsInspectorVisible = true
                        default: break
                        }
                    }, composer: orcaComposer,
                    queue: OrcaQueue(model: model),
                    questions: questions, reveal: navigation?.reveal(in: history), search: navigation?.searchTarget(in: history),
                    openLinkSettings: { model.showAppSettings(.appearance, row: "linkClick") }, openURL: openLink, loadInlineImage: { reference, block in
                        try await model.readConversationImage(reference, block: block, target: linkTarget,
                            workspaceID: workspace.workspaceId, conversationID: linkConversation)
                    },
                    loadOperation: { await model.readOrcaWorkOperation($0, maxBytes: $1) }, onFailure: failed)
            }
        }
    }
}
