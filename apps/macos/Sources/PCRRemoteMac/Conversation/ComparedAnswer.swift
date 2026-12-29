import SwiftUI

/// A read-only document tied to one column. The main conversation keeps its
/// own Agent selection, draft, focus and scroll position behind the comparison.
struct ComparedAnswer: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.appTextSize) private var textSize
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @ObservedObject private var preferences = ChatAppearancePreferences.shared
    @State private var prepared: Prepared?
    @State private var reasonExpanded = false

    let context: ReviewContext
    let source: String
    let useAnswer: (() -> Void)?

    private struct Prepared {
        let source: String
        let text: String
    }

    private var language: AppLanguage { model.appLanguage }
    private var number: Int { context.agent ?? 0 }

    var body: some View {
        Group {
            if let prepared, prepared.source == source, let run = context.runID, let agent = context.agent {
                if prepared.text.isEmpty {
                    Text(language.text("尚无最终回答", "No final answer yet"))
                        .foregroundStyle(.secondary)
                } else {
                    VStack(spacing: 0) {
                        reader(prepared.text, runID: run, agent: agent)
                        actions(prepared.text)
                    }
                }
            } else {
                ProgressView().accessibilityLabel(language.text("正在读取回答", "Loading answer"))
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task(id: source) {
            guard prepared?.source != source else { return }
            // Use the conversation's citation and metadata rules for the
            // visible answer, clipboard and follow-up quote alike.
            let rendered = await Task.detached(priority: .userInitiated) { [source] in
                TranscriptFormatter.assistantPresentationText(source)
            }.value
            guard !Task.isCancelled else { return }
            prepared = Prepared(source: source, text: rendered)
        }
    }

    private func reader(_ text: String, runID: String, agent: Int) -> some View {
        let scope = transcriptScrollContextID(machineID: context.target.machineID, workspaceID: context.workspaceID,
            conversationID: context.conversationID ?? "", runID: runID, agentID: "review-\(agent)")
        let block = TranscriptBlock(id: "answer-\(agent)", kind: .output, text: text,
            isFinalAnswer: true, linkOrigin: .init(runID: runID, agent: agent))
        return OrcaSurface { resources, failed in
            OrcaConversationView(resources: resources, context: scope, language: language, textSize: textSize,
                dark: colorScheme == .dark, chatAppearance: preferences.value, blocks: [block], revision: 0,
                work: .init(working: false, loading: false, expandWork: false), answerOnly: true,
                openLinkSettings: { model.showAppSettings(.appearance, row: "linkClick") },
                openURL: { url, _ in
                    guard model.isCurrentAnswerContext(context) else { return }
                    model.openTranscriptLink(url, reviewContext: context)
                    model.comparisonRequest = nil
                }, loadInlineImage: { reference, block in
                    try await model.readConversationImage(reference, block: block, target: context.target,
                        workspaceID: context.workspaceID, conversationID: context.conversationID)
                }, loadOperation: { _, _ in nil }, onFailure: failed)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func actions(_ text: String) -> some View {
        let reason = model.activeRun?.preferredResultAgent == number ? model.activeRun?.resultReview?.reason : nil
        return VStack(alignment: .leading, spacing: 8) {
            Divider()
            if reasonExpanded, let reason, !reason.isEmpty {
                let note = Text(verbatim: reason).foregroundStyle(.secondary).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, 10)
                    .overlay(alignment: .leading) { Rectangle().fill(.orange).frame(width: 2) }
                ViewThatFits(in: .vertical) {
                    note
                    ScrollView { note.frame(maxWidth: .infinity, alignment: .leading) }
                }
                .frame(maxHeight: 120, alignment: .topLeading)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("compare.note.\(number)")
                .transition(.opacity)
            }
            HStack(spacing: 5) {
                icon("doc.on.doc", title: language.text("复制回答", "Copy answer"), actionID: "copy") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(text, forType: .string)
                }
                if OrcaComposer(model: model, runState: model.convState).acceptsText {
                    icon("quote.closing", title: language.text("引用到续问", "Quote in follow-up"), actionID: "quote") {
                        model.quoteComparedAnswer(text, context: context)
                    }
                }
                if let reason, !reason.isEmpty {
                    let label = language.text("推荐理由", "Why recommended")
                    Button {
                        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.15)) { reasonExpanded.toggle() }
                    } label: {
                        HStack(spacing: 5) {
                            Text(label).lineLimit(1)
                            Image(systemName: reasonExpanded ? "chevron.down" : "chevron.up").imageScale(.small)
                        }.padding(.horizontal, 7).frame(height: 30).contentShape(Rectangle())
                    }
                    .help(label)
                    .accessibilityValue(reasonExpanded ? language.text("已展开", "Expanded") : language.text("已收起", "Collapsed"))
                    .accessibilityIdentifier("compare.reason.\(number)")
                }
                Spacer(minLength: 4)
                if let useAnswer {
                    Button(action: useAnswer) {
                        Text(language.text("采用这份", "Use this answer")).fontWeight(.medium)
                            .lineLimit(1).padding(.horizontal, 10).frame(height: 30)
                            .foregroundStyle(.primary)
                            .background(.primary.opacity(0.065), in: RoundedRectangle(cornerRadius: 7))
                    }
                    .layoutPriority(1)
                    .accessibilityIdentifier("compare.use.\(number)")
                    .help(language.text("采用这份回答并同步到原工作区", "Use this answer and sync it back to the workspace"))
                }
            }
            .buttonStyle(InlineActionButtonStyle())
            .foregroundStyle(.secondary)
        }
        .appScaledSystemFont(size: 13)
        .padding(.horizontal, 18)
    }

    private func icon(_ name: String, title: String, actionID: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: name).frame(width: 30, height: 30).contentShape(Rectangle())
        }
        .help(title).accessibilityLabel(title)
        .accessibilityIdentifier("compare.\(actionID).\(number)")
    }
}
