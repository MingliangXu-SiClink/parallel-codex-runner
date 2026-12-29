import Foundation

/// Number each role in server ID order, then apply the user's display order.
/// Dragging an answer changes its location without changing what "Agent 2" means.
struct AnswerDirectory {
    struct Entry: Identifiable {
        let agent: RunAgentSummary
        let name: String
        let mark: AnswerIdentity
        var id: Int { agent.agent }
    }

    let entries: [Entry]

    /// Filter only what is already here. A keystroke must never start an answer download.
    func matching(_ query: String, excerpts: [Int: String], recommended: Int?, used: Int?,
                  language: AppLanguage) -> [Entry] {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !term.isEmpty else { return entries }
        // Names are short, fixed-format labels. Allow typing "Agent2" or "综合2"
        // while leaving whitespace in free-form answer excerpts meaningful.
        let labelTerm = term.filter { !$0.isWhitespace }
        return entries.filter { entry in
            if entry.name.filter({ !$0.isWhitespace }).localizedStandardContains(labelTerm)
                || excerpts[entry.id]?.localizedStandardContains(term) == true {
                return true
            }
            if entry.id == used && language.text("已采用", "Used").localizedStandardContains(term) { return true }
            if entry.id == recommended && language.text("推荐", "Recommended").localizedStandardContains(term) {
                return true
            }
            return entry.agent.compactStatusLabel(language: language).localizedStandardContains(term)
        }
    }

    init(_ agents: [RunAgentSummary], order: WorkspaceSidebarOrder, key: String, language: AppLanguage) {
        var individual: [Entry] = []
        var synthesis: [Entry] = []
        var seen = Set<Int>()
        for agent in agents.sorted(by: { $0.agent < $1.agent }) where seen.insert(agent.agent).inserted {
            let position = (agent.isSynthesis ? synthesis.count : individual.count) + 1
            let name = answerLabel(position: position, synthesis: agent.isSynthesis, language: language)
            let entry = Entry(agent: agent, name: name, mark: .mark(position: position, synthesis: agent.isSynthesis))
            if agent.isSynthesis { synthesis.append(entry) } else { individual.append(entry) }
        }
        let canonical = individual + synthesis
        guard order.hasCustomOrder(for: key) else {
            entries = canonical
            return
        }
        let byID = Dictionary(uniqueKeysWithValues: canonical.map { (String($0.id), $0) })
        let ordered = order.orderedIDs(canonical.map { String($0.id) }, machine: key)
        entries = ordered.compactMap { byID[$0] }
    }
}
