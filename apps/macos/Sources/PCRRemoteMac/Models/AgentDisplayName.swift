import Foundation

func answerLabel(position: Int, synthesis: Bool, language: AppLanguage) -> String {
    synthesis ? language.text("综合 \(position)", "Synthesis \(position)") : "Agent \(position)"
}

func conversationAgentDisplayName(
    agentID: Int,
    agents: [RunAgentSummary],
    language: AppLanguage
) -> String {
    guard let agent = agents.first(where: { $0.agent == agentID }) else {
        return "Agent \(agentID)"
    }
    // A single label needs only a rank. Collections use AnswerDirectory instead.
    let position = agents.reduce(into: 1) { rank, other in
        if other.agent < agentID && other.isSynthesis == agent.isSynthesis { rank += 1 }
    }
    return answerLabel(position: position, synthesis: agent.isSynthesis, language: language)
}

extension RunSummary {
    func displayName(forAgent agentID: Int, language: AppLanguage) -> String {
        conversationAgentDisplayName(
            agentID: agentID,
            agents: agents,
            language: language
        )
    }
}
