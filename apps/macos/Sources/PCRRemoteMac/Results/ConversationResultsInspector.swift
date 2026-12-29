import SwiftUI

enum ResultInspectorLayout {
    static func overlaySize(available: CGSize, textScale: CGFloat) -> CGSize {
        CGSize(
            width: min(max(1, available.width - 32), 440 * textScale),
            height: min(max(1, available.height - 32), 600 * textScale)
        )
    }
}

struct ConversationResultsInspector: View {
    @EnvironmentObject private var model: AppModel
    let run: RunSummary?
    var close: (() -> Void)? = nil
    var returnsToAnswers = false

    var body: some View {
        ConversationResultsInspectorContent(
            review: model.reviewStore,
            run: run,
            close: close,
            returnsToAnswers: returnsToAnswers
        )
    }
}

private struct ConversationResultsInspectorContent: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var convState: ConversationRunState
    @ObservedObject var review: ReviewPanelStore
    @State private var page = ResultInspectorPage.overview
    let run: RunSummary?
    var close: (() -> Void)? = nil
    var returnsToAnswers = false

    var body: some View {
        let _ = (review.agentDiffSummaries.count, review.agentDiffSummaryLoadingKeys.count)
        VStack(spacing: 0) {
            inspectorHeader
            if let run, let agent = model.selectedAgentSummary {
                agentContext(agent, run: run)
                if let review = run.resultReview, run.agents.count > 1, !run.isWorking {
                    ResultRecommendationBar(run: run, review: review)
                }
                ConversationResultDetails(
                    liveMetrics: model.activeRunMetrics,
                    run: run,
                    agent: agent,
                    page: $page,
                    answer: BranchAnswer.text(convState.transcripts[agent.agent], runID: run.runId, agent: agent) ?? "",
                    openReference: { openReference($0, run: run, agent: agent) },
                    diffSummary: model.selectedAgentDiffSummary,
                    diffLoading: model.isSelectedAgentDiffSummaryLoading,
                    showDiff: { Task { await model.showSelectedAgentDiff() } },
                    showFileDiff: { path in Task { await model.showSelectedAgentDiff(file: path) } }
                )
                .id("\(run.runId):\(agent.agent)")
                .task(id: "\(run.runId):\(agent.agent)") { await model.observeSelectedAgentDiffSummary() }
                .accessibilityElement(children: .contain)
                .accessibilityLabel(model.appLanguage.text("结果信息", "Result information"))
            } else {
                VStack(spacing: 12) {
                    if convState.pendingPromptSubmission != nil || model.isSelectedWorkspaceContextLoading {
                        ProgressView()
                        Text(model.appLanguage.text("正在准备本轮结果", "Preparing this turn"))
                    } else {
                        Image(systemName: "text.bubble")
                        Text(model.appLanguage.text("暂无结果", "No result yet"))
                    }
                }
                .foregroundStyle(.secondary)
                .padding(20)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .onChange(of: run?.runId) { _ in page = .overview }
        .appScaledTextStyle(.body)
        .background(ParallelCodexVisualStyle.inspector)
    }

    private func openReference(_ url: URL, run: RunSummary, agent: RunAgentSummary) {
        guard let workspace = model.selectedWorkspaceID else { return }
        model.openTranscriptLink(url, reviewContext: ReviewContext(target: model.client.currentTarget(),
            workspaceID: workspace, runID: run.runId, agent: agent.agent, conversationID: model.selectedConversationID))
    }

    private var inspectorHeader: some View {
        HStack(spacing: 6) {
            Text(model.appLanguage.text("结果详情", "Result details"))
                .appScaledSystemFont(size: ParallelCodexVisualStyle.Typography.section, weight: .medium)
            Spacer(minLength: 4)
            if run != nil && !model.isViewingLatestConversationTurn {
                Image(systemName: "lock")
                    .foregroundStyle(.secondary)
                    .help(model.appLanguage.text("较早轮次仅供查看", "Earlier turns are read-only"))
            }
            if run?.mayAddAgents == true && model.isViewingLatestWorkspaceRun {
                Button {
                    model.additionalAgentCount = 1
                    model.addAgentsPresented = true
                } label: {
                    Image(systemName: "plus")
                }
                .buttonStyle(ParallelCodexIconButtonStyle())
                .disabled(convState.isRunOperationInProgress)
                .help(model.appLanguage.text("追加 Agent", "Add Agents"))
            }
            if let close {
                Button(action: close) {
                    Image(systemName: returnsToAnswers ? "chevron.backward" : "sidebar.right")
                }
                .buttonStyle(ParallelCodexIconButtonStyle())
                .keyboardShortcut(.cancelAction)
                .foregroundStyle(.secondary)
                .help(returnsToAnswers ? model.appLanguage.text("返回回答列表", "Back to answers")
                      : model.appLanguage.text("关闭结果详情", "Close result details"))
                .accessibilityLabel(returnsToAnswers ? model.appLanguage.text("返回回答列表", "Back to answers")
                      : model.appLanguage.text("关闭结果详情", "Close result details"))
                .accessibilityIdentifier(returnsToAnswers ? "answers.back" : "conversation.results")
            }
        }
        .padding(.horizontal, 10)
        .frame(height: ConversationWindowChrome.headerHeight)
        .background(ConversationWindowDragRegion())
        .overlay(alignment: .bottom) {
            Rectangle().fill(ParallelCodexVisualStyle.separator).frame(height: 1)
        }
    }

    private func agentContext(_ agent: RunAgentSummary, run: RunSummary) -> some View {
        let language = model.appLanguage
        let status = conversationAgentDisplayStatus(run: run, agent: agent, language: language)
        let glyph = conversationAgentGlyphStatus(run: run, agent: agent)
        let identity = HStack(spacing: 8) {
            Text(verbatim: run.displayName(forAgent: agent.agent, language: language))
                .appScaledSystemFont(size: 19, weight: .semibold).accessibilityAddTraits(.isHeader)
            HStack(spacing: 4) {
                ResultStatusGlyph(status: glyph).accessibilityHidden(true)
                Text(status).appScaledSystemFont(size: 11, weight: .medium)
            }
            .foregroundStyle(ParallelCodexVisualStyle.secondaryText)
            .accessibilityElement(children: .combine).accessibilityLabel(status)
            .accessibilityIdentifier("result.execution-status")
            if run.preferredResultAgent == agent.agent {
                Image(systemName: "star.fill").appScaledSystemFont(size: 10)
                    .foregroundStyle(.orange)
                    .help(language.text("本轮推荐", "Recommended result")).accessibilityLabel(language.text("本轮推荐", "Recommended result"))
            }
        }
        let actions = ConversationResultActions(run: run).disabled(convState.pendingAgentSelection != nil)
        return VStack(alignment: .leading, spacing: 5) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 6) { identity.fixedSize(); Spacer(minLength: 0); actions.fixedSize() }
                VStack(alignment: .leading, spacing: 4) { identity; actions }
            }
            let continuation = model.continuationSelectionContextText ?? ResultAgentContext.text(run: run, viewedAgent: agent.agent,
                                         isLatestTurn: model.isViewingLatestConversationTurn,
                                         selectionPending: model.continuationSelectionNeedsConfirmation,
                                         continuationAgent: model.remoteFollowUpSelection(runID: run.runId),
                                         submissionPlan: model.promptSubmissionPlan,
                                         language: language)
            if !continuation.isEmpty {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Image(systemName: "arrow.triangle.branch").accessibilityHidden(true)
                    Text(continuation).fixedSize(horizontal: false, vertical: true)
                }
                .appScaledSystemFont(size: 12)
                .foregroundStyle(ParallelCodexVisualStyle.secondaryText)
            }
        }
        .padding(.horizontal, 14).padding(.top, 11).padding(.bottom, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("result.agent-context")
    }
}

enum ResultAgentContext {
    static func text(run: RunSummary, viewedAgent: Int, isLatestTurn: Bool = true,
                     selectionPending: Bool = false,
                     continuationAgent: Int? = nil,
                     submissionPlan: PromptSubmissionPlan? = nil,
                     language: AppLanguage) -> String {
        if !isLatestTurn {
            return language.text("正在查看较早轮次", "Viewing an earlier turn")
        }
        if let adopted = run.finalizedAgent {
            let name = run.displayName(forAgent: adopted, language: language)
            return language.text("续问使用 \(name) · 已保存", "Continue from \(name) · Saved")
        }
        if run.isWorking {
            return language.text("正在查看此 Agent 的工作", "Viewing this Agent's work")
        }
        if run.isStoppedWithoutResult {
            let plan = submissionPlan ?? .start(resuming: run.savedConversationSessionID != nil)
            switch plan {
            case .start(resuming: true):
                return language.text("本轮已停止；下一条消息从已保存的对话继续",
                                     "This turn stopped; the next message continues the saved conversation")
            case .start(resuming: false):
                return language.text("本轮已停止；下一条消息将开始新对话",
                                     "This turn stopped; the next message starts a new conversation")
            case .enqueue:
                return language.text("本轮已停止；后续消息保留在队列中，等待处理",
                                     "This turn stopped; queued messages are retained for review")
            case .loading, .blocked, .continueFrom:
                return plan.visibleContextText(language: language) ?? ""
            }
        }
        if selectionPending {
            return language.text("正在确认续问来源", "Confirming the continuation source")
        }
        let source = continuationAgent ?? viewedAgent
        guard run.agents.contains(where: { $0.agent == source && $0.mayContinue }) else {
            if !run.agents.contains(where: \.mayContinue) {
                return language.text("本轮没有可续问的 Agent 结果", "This turn has no Agent result to continue")
            }
            return language.text("此结果无法续问，请选择其他 Agent", "Choose another Agent to continue")
        }
        let name = run.displayName(forAgent: source, language: language)
        return language.text("续问使用 \(name)", "Continue from \(name)")
    }
}

struct ResultStatusGlyph: View {
    @Environment(\.appTextSize) private var textSize
    let status: String
    var animatesExecution = false

    var body: some View {
        Group {
            if status.lowercased() == "running" {
                ExecutionActivityIndicator(isWorking: animatesExecution)
            } else if status.lowercased() == "success" {
                Circle()
                    .fill(Color.green)
                    .frame(width: 8 * textSize.scale, height: 8 * textSize.scale)
            } else {
                Image(systemName: Self.symbol(for: status))
                    .appScaledSystemFont(size: 11, weight: .medium)
                    .foregroundStyle(Self.color(for: status))
            }
        }
        .frame(width: 12 * textSize.scale, height: 12 * textSize.scale)
    }

    // Execution state is not a content-loading operation.
    static func symbol(for status: String) -> String {
        switch status.lowercased() {
        case "running": return "circle.fill"
        case "starting", "copying", "resuming", "submitting": return "gearshape"
        case "queued", "waiting_for_models", "waiting_for_output": return "clock"
        case "stopping": return "stop.circle"
        case "success": return "circle.fill"
        case "failed", "error": return "xmark.circle.fill"
        case "unavailable": return "exclamationmark.circle.fill"
        case "killed", "cancelled", "canceled", "interrupted", "stopped":
            return "stop.circle.fill"
        default: return "circle"
        }
    }

    static func color(for status: String) -> Color {
        switch status.lowercased() {
        case "running": return .blue
        case "success": return .green
        case "failed", "error": return .red
        case "unavailable": return .orange
        case "stopping", "killed", "cancelled", "canceled", "interrupted", "stopped":
            return .orange
        default: return .secondary
        }
    }
}
