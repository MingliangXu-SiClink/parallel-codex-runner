import SwiftUI

/// A comparison has two local readers. Picking a column must never change
/// the active Agent, queue source, or the draft of the conversation behind it.
struct AnswerPair: Equatable {
    var left: Int
    var right: Int

    init(agents: [Int], selected: Int?, recommended: Int?) {
        let first = selected.flatMap { agents.contains($0) ? $0 : nil } ?? agents.first ?? 0
        left = first
        right = recommended.flatMap { $0 != first && agents.contains($0) ? $0 : nil }
            ?? agents.first { $0 != first } ?? first
    }

    mutating func pick(_ id: Int, leftSide: Bool) {
        if id == (leftSide ? right : left) {
            exchange()
            return
        }
        if leftSide {
            left = id
        } else {
            right = id
        }
    }

    mutating func exchange() {
        (left, right) = (right, left)
    }
}

struct AgentComparisonView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var state: ConversationRunState
    @AppStorage(OrcaWorkspaceTabs.orderDefaultsKey) private var orderData = Data()
    @State private var pair: AnswerPair
    @State private var mode: AgentReviewMode = .answer
    @FocusState private var focused: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let request: AgentComparisonRequest

    init(request: AgentComparisonRequest, recommended: Int? = nil) {
        self.request = request
        _pair = State(initialValue: AnswerPair(agents: request.agents, selected: request.context.agent,
                                              recommended: request.otherAgent ?? recommended))
    }

    private var language: AppLanguage { model.appLanguage }

    var body: some View {
        if model.isCurrentAnswerContext(request.context), let run = model.activeRun {
            let entries = AnswerDirectory(run.agents, order: WorkspaceSidebarOrder(data: orderData),
                                          key: OrcaWorkspaceTabs.orderKey(model, run: run.runId),
                                          language: language).entries
            let recommended = run.preferredResultAgent
            VStack(spacing: 0) {
                HStack(spacing: 14) {
                    let title = model.conversationSurfaceState?.title ?? ""
                    Text(verbatim: title.isEmpty || title == run.prompt ? language.text("并排对比", "Compare answers") : title)
                        .appScaledSystemFont(size: 14, weight: .semibold).lineLimit(1)
                    Spacer()
                    Picker(language.text("对比内容", "Compare"), selection: $mode) {
                        Text(language.text("回答", "Answers")).tag(AgentReviewMode.answer)
                        Text(language.text("文件更改", "Changes")).tag(AgentReviewMode.changes)
                    }.pickerStyle(.segmented).labelsHidden().fixedSize()
                    Button { model.comparisonRequest = nil } label: {
                        Label(language.text("返回对话", "Back to chat"), systemImage: "arrow.left")
                            .padding(.horizontal, 8).frame(height: 30).contentShape(Rectangle())
                    }.buttonStyle(InlineActionButtonStyle()).keyboardShortcut(.cancelAction).focused($focused)
                        .accessibilityIdentifier("compare.close")
                }
                .padding(.leading, 92).padding(.trailing, 20)
                .frame(height: ConversationWindowChrome.headerHeight)
                .background(ConversationWindowDragRegion())
                Divider()
                if mode == .answer, !run.prompt.isEmpty {
                    ComparisonQuestion(prompt: run.prompt, language: language)
                        .id(run.runId)
                        .padding(.horizontal, 24).padding(.vertical, 16)
                }
                HStack(spacing: 0) {
                    // Preserve each reader's file selection and scroll position on exchange.
                    ForEach([pair.left, pair.right], id: \.self) { number in
                        column(run, number: number, entries: entries, recommended: recommended)
                    }
                }
                .overlay(alignment: .top) {
                    Rectangle().fill(Color(nsColor: .separatorColor)).frame(width: 1).allowsHitTesting(false)
                }
                .overlay(alignment: .top) { exchangeButton.padding(.top, 9) }
                .padding(.horizontal, 18).padding(.bottom, 12)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .onAppear { focused = true }
            .onChange(of: run.agents.map(\.agent)) { ids in
                if !ids.contains(pair.left) || !ids.contains(pair.right) { model.comparisonRequest = nil }
            }
        }
    }

    private var exchangeButton: some View {
        let label = language.text("交换左右回答", "Swap answers")
        return Button {
            withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.20)) {
                pair.exchange()
            }
        } label: {
            Image(systemName: "arrow.left.arrow.right")
                .appScaledSystemFont(size: 12, weight: .medium)
        }
        .buttonStyle(ParallelCodexIconButtonStyle())
        .background(ParallelCodexVisualStyle.canvas, in: Circle())
        .overlay { Circle().strokeBorder(Color(nsColor: .separatorColor)) }
        .help(label)
        .accessibilityLabel(label)
        .accessibilityIdentifier("compare.swap")
    }

    private func column(_ run: RunSummary, number: Int, entries: [AnswerDirectory.Entry],
                        recommended: Int?) -> some View {
        let leftSide = number == pair.left
        let origin = request.context
        let context = ReviewContext(target: origin.target, workspaceID: origin.workspaceID,
                                    runID: run.runId, agent: number, conversationID: origin.conversationID)
        let entry = entries.first { $0.id == number }
        let agent = entry?.agent
        let answer = agent.flatMap { BranchAnswer.text(state.transcripts[number], runID: run.runId, agent: $0) }
        return VStack(spacing: 0) {
            HStack(spacing: 8) {
                if let entry {
                    AnswerPicker(entry: entry, entries: entries, leftSide: leftSide, language: language) { id in
                        pair.pick(id, leftSide: leftSide)
                    }
                    let used = conversationAgentWasUsed(run: run, agent: entry.agent)
                    if used || recommended == number {
                        AnswerBadge(used: used, language: language)
                            .help(used ? language.text("已采用", "Used") : run.resultReview?.reason ?? "")
                    }
                }
                Spacer(minLength: 0)
                Button {
                    Task { await model.readAnswer(context, comparisonID: request.id) }
                } label: {
                    Label(language.text("单独阅读", "Read alone"), systemImage: "arrow.up.left.and.arrow.down.right")
                        .appScaledSystemFont(size: 12, weight: .medium).lineLimit(1)
                        .padding(.horizontal, 7).frame(height: 30).contentShape(Rectangle())
                }
                .buttonStyle(InlineActionButtonStyle()).foregroundStyle(ParallelCodexVisualStyle.secondaryText)
                .help(language.text("返回对话并阅读这份回答", "Read this answer in the conversation"))
                .accessibilityIdentifier("compare.read.\(number)")
            }
            .padding(.leading, leftSide ? 12 : 31)
            .padding(.trailing, leftSide ? 36 : 18)
            .frame(minHeight: 48)
            if mode == .answer, let agent, !agent.isTerminal {
                Text(conversationAgentDisplayStatus(run: run, agent: agent, language: language))
                    .foregroundStyle(.secondary).frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                AgentReviewPane(context: context, mode: mode, localAnswer: mode == .answer ? answer : nil,
                    useAnswer: model.canUseAnswer(number) ? {
                        guard model.comparisonRequest?.id == request.id else { return }
                        model.comparisonRequest = nil
                        Task { await model.useAnswer(context) }
                    } : nil)
                .id(AgentReviewKey(context: context, mode: mode))
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

private struct AnswerPicker: View {
    let entry: AnswerDirectory.Entry
    let entries: [AnswerDirectory.Entry]
    let leftSide: Bool
    let language: AppLanguage
    let choose: @MainActor @Sendable (Int) -> Void

    var body: some View {
        // macOS flattens a native Menu label into a title and system image.
        // Draw the branch mark beside the control so its identity survives.
        HStack(spacing: 6) {
            Group {
                if entry.agent.isSuccessful {
                    AnswerSeal(mark: entry.mark)
                } else {
                    ResultStatusGlyph(status: entry.agent.status)
                }
            }
            .frame(width: 16, height: 16).accessibilityHidden(true)
            Menu(entry.name) {
                Picker(language.text("选择回答", "Choose answer"),
                       selection: Binding(get: { entry.id }, set: { choose($0) })) {
                    ForEach(entries) { item in
                        Text(item.name).tag(item.id)
                    }
                }.pickerStyle(.inline).labelsHidden()
            }
            .appScaledSystemFont(size: 13, weight: .semibold)
            .menuStyle(.borderlessButton).fixedSize()
            .accessibilityLabel(leftSide ? language.text("左侧回答", "Left answer") : language.text("右侧回答", "Right answer"))
            .accessibilityValue(entry.name)
            .accessibilityIdentifier(leftSide ? "compare.left" : "compare.right")
        }
        .padding(.leading, 9).padding(.trailing, 6).frame(height: 30)
        .background(.primary.opacity(0.055), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
    }
}
