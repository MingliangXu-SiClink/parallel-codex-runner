import SwiftUI

struct ResultExecutionMetrics: View {
    @Environment(\.appLanguage) private var language
    let agent: RunAgentSummary
    let total: Int64?

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .top, spacing: 16) {
                elapsed.fixedSize().frame(maxWidth: .infinity, alignment: .leading)
                tokenCount.fixedSize().frame(maxWidth: .infinity, alignment: .leading)
            }
            VStack(alignment: .leading, spacing: 10) { elapsed; tokenCount }
        }
    }

    private var tokenCount: some View {
        metric(language.text("推理 tokens", "Reasoning tokens"), total?.formatted())
    }

    private var elapsed: some View {
        let timing = ResultElapsedTime(agent: agent)
        let title = agent.phaseTimings == nil ? language.text("耗时", "Elapsed") : language.text("执行耗时", "Execution elapsed")
        return Group {
            if timing.isLive {
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    metric(title, ResultDetailMetrics.duration(seconds: timing.seconds(at: context.date)))
                }
            } else {
                metric(title, timing.isWaiting ? language.text("等待开始", "Not started")
                        : ResultDetailMetrics.duration(seconds: timing.seconds(at: .now)))
            }
        }
    }

    private func metric(_ label: String, _ value: String?) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label).appScaledSystemFont(size: 12).foregroundStyle(ParallelCodexVisualStyle.secondaryText)
            Text(value ?? "—").appScaledSystemFont(size: 21, weight: .medium).monospacedDigit()
                .textSelection(.enabled)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label).accessibilityValue(value ?? language.text("暂无", "Unavailable"))
    }
}

/// Each interval is the number of reasoning tokens in one request. Counts are requests, not tokens.
enum ReasoningUsageBand: Int, CaseIterable, Identifiable {
    case under512, under1024, under2048, atLeast2048
    var id: Self { self }

    init(tokens: Int) {
        switch tokens {
        case ..<512: self = .under512
        case ..<1024: self = .under1024
        case ..<2048: self = .under2048
        default: self = .atLeast2048
        }
    }

    var label: String {
        switch self {
        case .under512: return "< 512"
        case .under1024: return "512–1,023"
        case .under2048: return "1,024–2,047"
        case .atLeast2048: return "≥ 2,048"
        }
    }

    static func counts(_ steps: [ReasoningTokenStep]) -> [Self: Int] {
        steps.reduce(into: [:]) { $0[Self(tokens: $1.interval), default: 0] += $1.count }
    }
}

struct ResultUsageView: View {
    @Environment(\.appLanguage) private var language
    @Environment(\.appAccentColor) private var accent
    @Environment(\.appTextSize) private var textSize
    @State private var band: ReasoningUsageBand?
    @State private var timingsExpanded = false
    @State private var recordsExpanded = false
    let agent: RunAgentSummary
    let steps: [ReasoningTokenStep]
    let total: Int64?
    let runTimings: [String: Double]
    var configuration: RunConfiguration? = nil

    var body: some View {
        InspectorScrollView {
            VStack(alignment: .leading, spacing: 18) {
                let elapsed = ResultElapsedTime(agent: agent)
                if elapsed.isLive || elapsed.isWaiting || elapsed.seconds(at: .now) != nil || total != nil {
                    ResultExecutionMetrics(agent: agent, total: total)
                }
                if let config = configuration, config.importedHistoryTruncated == true,
                   let included = config.importedHistoryIncludedMessages, let count = config.importedHistorySourceMessages {
                    Text(language.text("本轮使用了 \(count) 条历史消息中最近的 \(included) 条。",
                                       "This turn used the latest \(included) of \(count) history messages."))
                        .appScaledSystemFont(size: 13).foregroundStyle(ParallelCodexVisualStyle.secondaryText)
                }
                let started = agent.startedAt.flatMap(parseInternetDate)
                let finished = agent.finishedAt.flatMap(parseInternetDate)
                if started != nil || finished != nil {
                    VStack(alignment: .leading, spacing: 9) {
                        if let started { event(language.text("开始执行", "Started"), date: started, symbol: "play.circle") }
                        if let finished { event(language.text("结束执行", "Finished"), date: finished, symbol: "stop.circle") }
                    }
                }
                let phases = agent.phaseTimings ?? [:]
                if !phases.isEmpty || !runTimings.isEmpty {
                    ResultPhaseTimings(isExpanded: $timingsExpanded, runTimings: runTimings, agentTimings: phases)
                        .buttonStyle(.plain)
                }
                if steps.isEmpty {
                    Text(agent.isRunning ? language.text("等待模型回报用量", "Waiting for model usage")
                                         : language.text("暂无请求明细", "No requests recorded"))
                        .appScaledSystemFont(size: 13).foregroundStyle(ParallelCodexVisualStyle.secondaryText)
                } else {
                    Divider()
                    distribution
                    records
                }
            }
            .padding(16)
        }
        .accessibilityIdentifier("result.usage-scroll")
    }

    private func event(_ label: String, date: Date, symbol: String) -> some View {
        HStack(spacing: 7) {
            Image(systemName: symbol).foregroundStyle(ParallelCodexVisualStyle.secondaryText).accessibilityHidden(true)
            Text(label).appScaledSystemFont(size: 12, weight: .medium)
            Spacer(minLength: 6)
            Text(date.formatted(date: .abbreviated, time: .standard)).appScaledSystemFont(size: 11)
                .monospacedDigit().foregroundStyle(ParallelCodexVisualStyle.secondaryText)
        }
        .accessibilityElement(children: .combine)
    }

    private var distribution: some View {
        let counts = ReasoningUsageBand.counts(steps)
        let largest = max(1, counts.values.max() ?? 0)
        let requests = counts.values.reduce(0, +).formatted()
        return VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline) {
                Text(language.text("单次推理 tokens", "Tokens per request"))
                    .appScaledSystemFont(size: 15, weight: .semibold).accessibilityAddTraits(.isHeader)
                Spacer(minLength: 4)
                Text(language.text("\(requests) 次请求", "\(requests) requests"))
                    .appScaledSystemFont(size: 12).monospacedDigit().foregroundStyle(ParallelCodexVisualStyle.secondaryText)
            }
            .padding(.bottom, 5)
            ForEach(ReasoningUsageBand.allCases) { item in
                let count = counts[item, default: 0]
                Button {
                    band = band == item ? nil : item
                    if band != nil { recordsExpanded = true }
                } label: {
                    HStack(spacing: 8) {
                        Text(item.label).frame(width: 82 * textSize.scale, alignment: .leading)
                        GeometryReader { area in
                            Capsule().fill(ParallelCodexVisualStyle.sidebarHover)
                                .overlay(alignment: .leading) {
                                    Capsule().fill(accent.color.opacity(band == nil || band == item ? 0.85 : 0.35))
                                        .frame(width: area.size.width * CGFloat(count) / CGFloat(largest))
                                }
                        }
                        .frame(height: 6).accessibilityHidden(true)
                        Text(count.formatted()).frame(minWidth: 30 * textSize.scale, alignment: .trailing)
                    }
                    .padding(.vertical, 5).padding(.horizontal, 4).contentShape(Rectangle())
                    .background(band == item ? ParallelCodexVisualStyle.sidebarSelection : .clear, in: RoundedRectangle(cornerRadius: 6))
                }
                .buttonStyle(InlineActionButtonStyle()).disabled(count == 0)
                .appScaledSystemFont(size: 12).monospacedDigit()
                .help(language.text("筛选此区间的请求", "Filter requests in this range"))
                .accessibilityLabel("\(item.label) tokens")
                .accessibilityValue(language.text("\(count) 次请求", "\(count) requests"))
                .accessibilityAddTraits(band == item ? [.isSelected] : [])
                .accessibilityIdentifier("result.usage-band.\(item.rawValue)")
            }
        }
    }

    private var records: some View {
        let visible = band.map { selected in steps.filter { ReasoningUsageBand(tokens: $0.interval) == selected } } ?? steps
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Button {
                    recordsExpanded.toggle()
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: recordsExpanded ? "chevron.down" : "chevron.right").appScaledSystemFont(size: 10, weight: .semibold)
                        Text(language.text("请求明细", "Request breakdown")).appScaledSystemFont(size: 14, weight: .semibold)
                    }
                    .padding(.vertical, 4).contentShape(Rectangle())
                }
                .buttonStyle(.plain).accessibilityLabel(language.text("请求明细", "Request breakdown"))
                .accessibilityValue(recordsExpanded ? language.text("已展开", "Expanded") : language.text("已收起", "Collapsed"))
                Spacer(minLength: 2)
                if band != nil {
                    Button(language.text("清除筛选", "Clear filter")) { band = nil }
                        .buttonStyle(.borderless).appScaledSystemFont(size: 12)
                }
            }
            if recordsExpanded {
                row(language.text("单次 tokens", "Tokens / request"), language.text("请求数", "Requests"),
                    language.text("累计 tokens", "Total tokens"))
                    .foregroundStyle(ParallelCodexVisualStyle.secondaryText).appScaledSystemFont(size: 11, weight: .medium)
                Divider()
                LazyVStack(spacing: 0) {
                    ForEach(visible) { step in
                        row(step.interval.formatted(), step.count.formatted(), step.contribution.formatted())
                            .padding(.vertical, 5).accessibilityElement(children: .combine)
                    }
                }
                .appScaledSystemFont(size: 12).monospacedDigit().textSelection(.enabled)
            }
        }
    }

    private func row(_ interval: String, _ requests: String, _ total: String) -> some View {
        HStack(spacing: 4) {
            Text(interval).frame(maxWidth: .infinity, alignment: .leading)
            Text(requests).frame(maxWidth: .infinity, alignment: .trailing)
            Text(total).frame(maxWidth: .infinity, alignment: .trailing)
        }
    }
}
