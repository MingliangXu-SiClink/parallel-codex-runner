import Foundation

struct OrcaWorkspaceTabs: Encodable, Equatable {
    struct Item: Encodable, Equatable {
        let agent: Int
        let label, status, state: String
        let mark: AnswerIdentity
        let excerpt: String?
        let activity: String?
        let recommendation: String?
        let synthesis: Bool
    }

    let run: String
    let selected: Int?
    let displayed: Int?
    let adopted: Int?
    let canUse: Bool
    let reason: String?
    let partial: Bool
    let canReevaluate: Bool
    let compact: Bool
    var promptID: String?
    var answerID: String?
    let enabled: Bool
    let items: [Item]

    static let orderDefaultsKey = "pcr.workspace-agent-tab-order"

    @MainActor static func savedAgentOrder(_ model: AppModel, state: ConversationAgentSwitchState) -> [Int] {
        let order = WorkspaceSidebarOrder(data: UserDefaults.standard.data(forKey: orderDefaultsKey) ?? Data())
        return AnswerDirectory(state.agents, order: order, key: orderKey(model, run: state.runID),
                               language: model.appLanguage).entries.map(\.id)
    }

    @MainActor static func orderKey(_ model: AppModel, run: String) -> String {
        [model.currentMachineContextID, model.selectedWorkspaceID ?? "", run].joined(separator: "\u{1f}")
    }

    @MainActor init?(model: AppModel, order: WorkspaceSidebarOrder, excerpts: [Int: String] = [:]) {
        guard let state = model.currentConversationAgentSwitchState, !state.agents.isEmpty,
              let current = model.activeRun else { return nil }
        run = state.runID
        selected = state.highlightedAgent
        displayed = model.selectedAgent
        adopted = current.normalizedStatus == "finalized" ? current.finalizedAgent : nil
        canUse = model.canUseAnswer(model.selectedAgent)
        let review = current.resultReview
        reason = state.recommendedAgent == model.selectedAgent ? review?.reason : nil
        partial = review?.partial == true
        canReevaluate = current.isReviewable == true && !model.isRunOperationInProgress
            && !model.isViewingEarlierConversationTurn && model.isViewingLatestWorkspaceRun
            && current.isComparingResults != true && (review?.count ?? 0) > 1
        compact = model.resultsInspectorVisible
        enabled = state.selectionEnabled
        let language = model.appLanguage
        let directory = AnswerDirectory(state.agents, order: order, key: Self.orderKey(model, run: state.runID),
                                        language: language)
        items = directory.entries.map { entry in
            let agent = entry.agent
            let status = conversationAgentDisplayStatus(run: current, agent: agent, language: language)
            let activity = agent.isTerminal ? "" :
                AgentActivityPresentation.detail(agent, language: language, live: state.executionConfirmed)
            let recommendation = state.recommendedAgent == agent.agent ? language.text("本轮推荐", "Recommended result") : nil
            return Item(agent: agent.agent, label: entry.name,
                        status: status, state: Self.dotState(agent, live: state.executionConfirmed),
                        mark: entry.mark,
                        excerpt: excerpts[agent.agent], activity: activity.isEmpty ? nil : String(activity.prefix(128)),
                        recommendation: recommendation, synthesis: agent.isSynthesis)
        }
    }

    static func dotState(_ agent: RunAgentSummary, live: Bool) -> String {
        if agent.isTerminal {
            if agent.isSuccessful { return "done" }
            return ["stopped", "canceled", "cancelled", "interrupted"].contains(agent.normalizedStatus) ? "interrupted" : "failed"
        }
        guard live else { return "unverifiable" }
        if (agent.pendingQuestionCount ?? 0) > 0 { return "blocked" }
        if agent.isObservedWaiting { return "monitoring" }
        return agent.isRunning ? "working" : "idle"
    }
}


struct OrcaReviewTab: Encodable, Equatable {
    let id, title, detail: String
    let isDiff, visible: Bool
}
