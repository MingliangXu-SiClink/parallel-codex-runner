import SwiftUI

struct ResultElapsedTime {
    private let start: Date?
    private let finish: Date?
    private let measuredSeconds: Double?
    let isLive: Bool
    let isWaiting: Bool

    init(agent: RunAgentSummary) {
        start = agent.startedAt.flatMap(parseInternetDate)
        finish = agent.finishedAt.flatMap(parseInternetDate)
        let phases = agent.phaseTimings ?? [:]
        measuredSeconds = (phases["waiting_for_output"] != nil || phases["working"] != nil)
            ? (phases["waiting_for_output"] ?? 0) + (phases["working"] ?? 0)
            : agent.seconds
        isWaiting = ["queued", "copying", "starting", "resuming", "submitting"].contains(agent.normalizedStatus)
        isLive = !isWaiting && agent.isRunning && start != nil && finish == nil
    }

    func seconds(at now: Date) -> Double? {
        guard !isWaiting else { return nil }
        if let start {
            if let finish {
                return measuredSeconds ?? max(0, finish.timeIntervalSince(start))
            }
            if isLive { return max(0, now.timeIntervalSince(start)) }
        }
        return measuredSeconds
    }
}

struct ResultDetailMetrics {
    let duration: String?
    let reasoningTokens: Int64?

    init(agent: RunAgentSummary, now: Date = .now) {
        duration = Self.duration(seconds: ResultElapsedTime(agent: agent).seconds(at: now))
        reasoningTokens = Self.tokens(agent, steps: agent.reasoningSteps)
    }

    static func tokens(_ agent: RunAgentSummary, steps: [ReasoningTokenStep]) -> Int64? {
        steps.isEmpty
            ? agent.reasoningTokens.map(Int64.init)
            : steps.reduce(Int64(0)) { $0 + $1.contribution }
    }

    static func duration(seconds: Double?) -> String? {
        if let seconds, seconds.isFinite, seconds < Double(Int.max) {
            let total = Int(max(0, seconds).rounded())
            if total >= 3_600 {
                return "\(total / 3_600)h \((total % 3_600) / 60)m \(total % 60)s"
            } else if total >= 60 {
                return "\(total / 60)m \(total % 60)s"
            } else {
                return "\(total)s"
            }
        }
        return nil
    }
}

enum ResultInspectorPage: CaseIterable, Identifiable {
    case overview, usage
    var id: Self { self }

    func title(_ language: AppLanguage) -> String {
        switch self {
        case .overview: return language.text("交付与改动", "Deliverables")
        case .usage: return language.text("执行记录", "Execution")
        }
    }
}

struct ConversationResultDetails: View {
    @Environment(\.appLanguage) private var language
    @Environment(\.appAccentColor) private var accent
    @State private var fileSearch = ""
    @State private var fileStatus: AgentFileStatus?
    @State private var folder: String?
    @State private var parsedAnswer: (source: ResultAnswerSource, content: ResultAnswerContent)?
    @ObservedObject var liveMetrics: ActiveRunMetrics
    let run: RunSummary
    let agent: RunAgentSummary
    @Binding var page: ResultInspectorPage
    var answer = ""
    var openReference: (URL) -> Void = { _ in }
    let diffSummary: AgentDiffSummary?
    let diffLoading: Bool
    let showDiff: () -> Void
    var showFileDiff: ((String) -> Void)? = nil

    private var notice: ResultFilesNotice? {
        let available = agent.workspaceAvailable == true || agent.isTerminal || diffSummary?.unavailable == false
        return ResultFilesNotice(summary: diffSummary, available: available, loading: diffLoading,
            running: agent.isRunning, discardedWithoutArchive: run.isStoppedWithoutResult &&
                run.artifactsAvailable == false && agent.workspaceAvailable == false, language: language)
    }

    var body: some View {
        let answerSource = ResultAnswerSource(answer, run: run, agent: agent)
        return VStack(spacing: 0) {
            HStack(spacing: 18) {
                ForEach(ResultInspectorPage.allCases) { tab in
                    let selected = page == tab
                    Button { page = tab } label: {
                        Text(tab.title(language)).appScaledSystemFont(size: 13, weight: selected ? .semibold : .regular)
                            .padding(.vertical, 9).padding(.horizontal, 2)
                            .foregroundStyle(selected ? ParallelCodexVisualStyle.primaryText : ParallelCodexVisualStyle.secondaryText)
                            .overlay(alignment: .bottom) { if selected { Capsule().fill(accent.color).frame(height: 2) } }
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain).accessibilityAddTraits(selected ? .isSelected : [])
                    .accessibilityIdentifier(tab == .overview ? "result.deliverables-tab" : "result.execution-tab")
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 14)
            Divider()
            let source = liveMetrics.agent(runID: run.runId, index: agent.agent) ?? agent
            let steps = source.reasoningSteps
            let total = ResultDetailMetrics.tokens(source, steps: steps)
            if page == .usage {
                ResultUsageView(agent: source, steps: steps, total: total,
                    runTimings: liveMetrics.runID == run.runId ? liveMetrics.runPhaseTimings : (run.phaseTimings ?? [:]),
                    configuration: run.config)
            } else {
                ResultFilesView(summary: diffSummary, notice: notice, search: $fileSearch, status: $fileStatus,
                                folder: $folder, showDiff: showDiff, showFile: { path in
                    if let showFileDiff { showFileDiff(path) } else { showDiff() }
                }) {
                    if let error = agent.error, !error.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        Label(error, systemImage: "exclamationmark.circle")
                            .appScaledSystemFont(size: 13).foregroundStyle(.red).textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true).padding(14).accessibilityIdentifier("result.error")
                    }
                    if let parsedAnswer, parsedAnswer.source == answerSource, fileSearch.isEmpty, fileStatus == nil {
                        ResultAnswerSection(markdown: answer, content: parsedAnswer.content,
                                            workspace: run.workspace, index: diffSummary?.index, open: openReference)
                    }
                }
                let elapsed = ResultElapsedTime(agent: source)
                if total != nil || elapsed.isLive || elapsed.seconds(at: .now) != nil {
                    Divider()
                    Button { page = .usage } label: {
                        HStack(spacing: 12) {
                            if elapsed.isLive {
                                TimelineView(.periodic(from: .now, by: 1)) { time in elapsedLabel(elapsed, at: time.date) }
                            } else { elapsedLabel(elapsed, at: .now) }
                            if let total { Label("\(total.formatted()) tokens", systemImage: "number") }
                            Spacer(minLength: 2)
                            Image(systemName: "chevron.forward").appScaledSystemFont(size: 10)
                        }
                        .appScaledSystemFont(size: 11).monospacedDigit().foregroundStyle(ParallelCodexVisualStyle.secondaryText)
                        .padding(.horizontal, 14).padding(.vertical, 7).contentShape(Rectangle())
                    }
                    .buttonStyle(.plain).help(language.text("查看执行记录", "View execution record"))
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .task(id: answerSource) {
            guard !answer.isEmpty else { parsedAnswer = nil; return }
            guard parsedAnswer?.source != answerSource else { return }
            let parse = Task.detached(priority: .userInitiated) {
                ResultAnswerContent(markdown: answerSource.markdown, retiredDirectory: answerSource.retiredDirectory)
            }
            let result = await withTaskCancellationHandler { await parse.value } onCancel: { parse.cancel() }
            guard !Task.isCancelled else { return }
            parsedAnswer = (answerSource, result)
        }
    }

    @ViewBuilder private func elapsedLabel(_ elapsed: ResultElapsedTime, at date: Date) -> some View {
        if let duration = ResultDetailMetrics.duration(seconds: elapsed.seconds(at: date)) {
            Label(duration, systemImage: "clock")
        }
    }
}
