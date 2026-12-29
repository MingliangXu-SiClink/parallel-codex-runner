import SwiftUI

struct AnswerSidebar: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var state: ConversationRunState
    @Environment(\.answerExcerpts) private var excerpts
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @AppStorage(OrcaWorkspaceTabs.orderDefaultsKey) private var orderData = Data()
    @State private var details = false
    @State private var filtering = false
    @State private var query = ""
    @FocusState private var searchFocused: Bool
    let run: RunSummary

    private var language: AppLanguage { model.appLanguage }

    var body: some View {
        if details {
            ConversationResultsInspector(run: run, close: { details = false }, returnsToAnswers: true)
        } else {
            let navigation = model.currentConversationAgentSwitchState
            let directory = AnswerDirectory(run.agents, order: WorkspaceSidebarOrder(data: orderData),
                                            key: OrcaWorkspaceTabs.orderKey(model, run: run.runId), language: language)
            let entries = directory.matching(query, excerpts: excerpts, recommended: navigation?.recommendedAgent,
                                             used: navigation?.finalizedAgent, language: language)
            VStack(spacing: 0) {
                header(entries)
                if entries.isEmpty && filtering {
                    emptyResults
                } else {
                    list(entries, navigation: navigation)
                }
                Divider()
                footer
            }
            .appScaledSystemFont(size: 13)
            .background(ParallelCodexVisualStyle.canvas)
        }
    }

    private func header(_ entries: [AnswerDirectory.Entry]) -> some View {
        HStack(spacing: 3) {
            if filtering {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField(language.text("筛选名称或摘要", "Filter names or excerpts"), text: $query)
                    .textFieldStyle(.plain)
                    .focused($searchFocused)
                    .onAppear { searchFocused = true }
                    .onExitCommand { endFiltering() }
                    .onSubmit {
                        guard entries.count == 1, let entry = entries.first else { return }
                        let context = context(for: entry.id)
                        endFiltering()
                        Task { await model.readAnswer(context) }
                    }
                    .accessibilityIdentifier("answers.filter.field")
                if !query.isEmpty {
                    Text("\(entries.count)").monospacedDigit().foregroundStyle(.secondary)
                        .accessibilityIdentifier("answers.filter.count")
                }
                Button { endFiltering() } label: { Image(systemName: "xmark.circle.fill") }
                    .help(language.text("结束筛选", "Stop filtering"))
                    .accessibilityIdentifier("answers.filter.close")
            } else {
                let count = run.agents.count
                Text(language.text("\(count) 份回答", count == 1 ? "1 answer" : "\(count) answers"))
                    .appScaledSystemFont(size: 14, weight: .semibold).lineLimit(1)
                Spacer(minLength: 0)
                Button { filtering = true } label: { Image(systemName: "magnifyingglass") }
                    .help(language.text("筛选回答", "Filter answers"))
                    .accessibilityIdentifier("answers.filter")
                if run.mayAddAgents && model.isViewingLatestWorkspaceRun {
                    Button { model.additionalAgentCount = 1; model.addAgentsPresented = true } label: {
                        Image(systemName: "plus")
                    }.disabled(state.isRunOperationInProgress)
                    .help(language.text("追加 Agent", "Add Agents"))
                }
                Button { model.resultsInspectorVisible = false } label: { Image(systemName: "xmark") }
                    .help(language.text("收起回答列表", "Close answers"))
                    .accessibilityIdentifier("answers.close")
            }
        }
        .buttonStyle(ParallelCodexIconButtonStyle())
        .padding(.leading, 16).padding(.trailing, 9)
        .frame(height: ConversationWindowChrome.headerHeight)
        .background(ConversationWindowDragRegion())
        .overlay(alignment: .bottom) { Divider() }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: filtering)
    }

    private func endFiltering() {
        searchFocused = false
        query = ""
        filtering = false
    }

    private var emptyResults: some View {
        VStack(spacing: 9) {
            Text(language.text("没有匹配的回答", "No matching answers"))
                .foregroundStyle(.secondary)
            Button(language.text("清除筛选", "Clear filter")) {
                query = ""
                searchFocused = true
            }.buttonStyle(.link)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func list(_ entries: [AnswerDirectory.Entry], navigation: ConversationAgentSwitchState?) -> some View {
        let selected = navigation?.highlightedAgent
        // A custom drag order can interleave the two roles. Avoid repeated
        // headings in that case; each row still carries its own role label.
        let grouped = !zip(entries, entries.dropFirst()).contains { $0.agent.isSynthesis && !$1.agent.isSynthesis }
        return ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 3) {
                    ForEach(Array(entries.enumerated()), id: \.element.id) { index, entry in
                        if grouped && (index == 0 || entry.agent.isSynthesis != entries[index - 1].agent.isSynthesis) {
                            let label = entry.agent.isSynthesis ? language.text("综合回答", "Synthesized answers")
                                : language.text("独立回答", "Individual answers")
                            Text(label).appScaledSystemFont(size: 12, weight: .medium)
                                .foregroundStyle(.secondary)
                                .padding(.leading, 10).padding(.top, 12).padding(.bottom, 2)
                                .accessibilityAddTraits(.isHeader)
                        }
                        row(entry, navigation: navigation).id(entry.id)
                    }
                }
                .padding(.horizontal, 10).padding(.top, grouped ? 0 : 10).padding(.bottom, 12)
            }
            .onAppear { if let selected { proxy.scrollTo(selected) } }
            .onChange(of: selected) { if let id = $0 { proxy.scrollTo(id) } }
            .onChange(of: query) { term in
                if term.isEmpty, let selected { proxy.scrollTo(selected) }
                else if let first = entries.first { proxy.scrollTo(first.id, anchor: .top) }
            }
        }
    }

    private func context(for id: Int) -> ReviewContext {
        ReviewContext(target: model.client.currentTarget(), workspaceID: model.selectedWorkspaceID ?? "",
                      runID: run.runId, agent: id, conversationID: model.selectedConversationID)
    }

    private func row(_ entry: AnswerDirectory.Entry, navigation: ConversationAgentSwitchState?) -> some View {
        let agent = entry.agent
        let context = context(for: entry.id)
        let canCompare = navigation?.selectedAgent != nil && navigation?.selectedAgent != entry.id
            && navigation?.pendingAgent == nil
        return AnswerListRow(
            entry: entry, language: language, excerpt: excerpts[entry.id] ?? "",
            status: conversationAgentDisplayStatus(run: run, agent: agent, language: language),
            glyph: conversationAgentGlyphStatus(run: run, agent: agent),
            selected: navigation?.highlightedAgent == entry.id,
            used: conversationAgentWasUsed(run: run, agent: agent),
            recommended: navigation?.recommendedAgent == entry.id,
            read: { Task { await model.readAnswer(context) } },
            compare: canCompare ? { model.presentAgentComparison(with: context) } : nil
        ).disabled(navigation?.selectionEnabled != true)
    }

    private var footer: some View {
        Button { details = true } label: {
            HStack {
                Image(systemName: "info.circle")
                Text(language.text("结果详情", "Result details"))
                Spacer()
                Text(model.selectedAgentDisplayName ?? "").foregroundStyle(.secondary)
                Image(systemName: "chevron.right").foregroundStyle(.secondary)
            }.padding(.horizontal, 16).frame(height: 44).contentShape(Rectangle())
        }
        .buttonStyle(.plain).disabled(model.selectedAgentSummary == nil)
        .accessibilityIdentifier("answers.details")
    }
}
