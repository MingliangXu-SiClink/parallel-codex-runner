import SwiftUI

/// Full review controls in the details pane. The transcript has a compact disclosure.
struct ResultRecommendationBar: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var convState: ConversationRunState
    @State private var expanded = true
    let run: RunSummary
    let review: RecommendationRecord

    private var language: AppLanguage { model.appLanguage }
    private var choice: Int? { run.preferredResultAgent }
    private var title: String {
        if run.isComparingResults {
            return language.text("模型正在比较 \(review.count) 份成果", "Comparing \(review.count) results")
        }
        if let choice {
            let name = run.displayName(forAgent: choice, language: language)
            return review.status == "single"
                ? language.text("仅 \(name) 可选，未做比较", "Only \(name) is eligible · no comparison")
                : language.text("模型推荐 \(name)", "Model recommends \(name)")
        }
        return language.text("暂无模型推荐", "No model recommendation")
    }

    private var detail: String? {
        if run.isComparingResults {
            return language.text("可以先看结果或手动选择", "You can read or select a result now")
        }
        if choice != nil || review.status == "undecided" { return review.reason }
        switch review.error {
        case "timeout": return language.text("评审超时，可重试或手动选择。", "Review timed out. Retry or select a result.")
        case "too_large":
            return language.text("参评材料过多，请缩小推荐范围。", "Too much material. Narrow the selection and try again.")
        case "evidence":
            return language.text("无法读取足够的成果，请手动比较。", "Too little readable material. Compare the results manually.")
        case "invalid":
            return language.text("模型没有给出有效选择。", "The model returned an invalid choice.")
        default: return language.text("评审暂时不可用，可重试或手动选择。", "Review unavailable. Retry or select a result.")
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 8) {
                if run.isComparingResults {
                    ProgressView().controlSize(.small).accessibilityHidden(true)
                } else {
                    Image(systemName: choice == nil ? "info.circle" : "star.fill")
                        .foregroundStyle(choice == nil ? Color.secondary : Color.orange)
                        .accessibilityHidden(true)
                }
                Text(verbatim: title).appScaledSystemFont(size: 13, weight: .semibold)
                Spacer(minLength: 0)
            }
            HStack(spacing: 8) {
                if review.partial {
                    Text(language.text("部分内容已省略", "Excerpts"))
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
                if let choice, model.selectedAgent != choice {
                    Button(language.text("切换到推荐", "View result")) {
                        Task { if model.activeRun?.runId == run.runId { await model.selectAgent(choice) } }
                    }
                    .buttonStyle(.link)
                    .disabled(convState.pendingAgentSelection != nil)
                    .accessibilityIdentifier("recommendation.select")
                }
                if !run.isComparingResults, run.isReviewable, model.isViewingLatestWorkspaceRun, review.count > 1 {
                    Button {
                        Task { if model.activeRun?.runId == run.runId { await model.reviewResultsAgain() } }
                    } label: {
                        if review.status == "failed" { Text(language.text("重试", "Retry")) }
                        else { Image(systemName: "arrow.clockwise") }
                    }
                    .buttonStyle(.borderless)
                    .disabled(convState.isRunOperationInProgress)
                    .accessibilityLabel(language.text("重新评审", "Review again"))
                    .help(language.text("重新比较现有成果，会消耗模型额度", "Compare existing results again using model credits"))
                    .accessibilityIdentifier("recommendation.retry")
                }
                if detail != nil && !run.isComparingResults {
                    Button { expanded.toggle() } label: {
                        Image(systemName: expanded ? "chevron.up" : "chevron.down")
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(expanded ? language.text("收起理由", "Hide reason") : language.text("展开理由", "Show reason"))
                }
            }
            if expanded, let detail, !detail.isEmpty {
                ViewThatFits(in: .vertical) {
                    reason(detail)
                    ScrollView { reason(detail) }
                }
                .frame(maxHeight: 94, alignment: .topLeading)
            }
        }
        .appScaledSystemFont(size: 12)
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(ParallelCodexVisualStyle.inspector)
        .overlay(alignment: .bottom) { Divider() }
        .onChange(of: review) { _ in expanded = true }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("conversation.recommendation")
    }

    private func reason(_ text: String) -> some View {
        Text(verbatim: text)
            .fixedSize(horizontal: false, vertical: true)
            .textSelection(.enabled)
            .foregroundStyle(ParallelCodexVisualStyle.secondaryText)
            .accessibilityIdentifier("recommendation.reason")
    }
}
