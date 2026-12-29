import Foundation

@MainActor
struct OrcaQuestion {
    struct State: Encodable, Equatable {
        let id: String
        let blocking: Bool
        let questions: [AgentInputQuestion]
        let values: [String: String]
    }

    let snapshot: AgentQuestionPresentation
    let outbox: AgentAnswerOutbox
    let target: PcrdRequestTarget
    let workspaceID: String

    static func isSupported(_ question: AgentQuestionPresentation) -> Bool {
        !question.request.questions.isEmpty
    }

    private var current: AgentQuestionPresentation {
        outbox.presentation(for: snapshot, target: target, workspaceID: workspaceID)
    }

    var state: State? {
        let question = current
        guard Self.isSupported(question), question.editable else { return nil }
        return State(id: question.id, blocking: question.request.isBlocking,
            questions: question.request.questions, values: question.values.filter { id, _ in
                question.request.questions.first(where: { $0.id == id })?.isSecret != true
            })
    }

    func update(_ values: [String: String], id: String, submitting: Bool) async throws {
        let question = current
        guard Self.isSupported(question), question.id == id, question.editable else {
            throw PcrdClientError.remote("question_conflict", "The original question is no longer available.")
        }
        let fields = question.request.questions
        if submitting {
            guard fields.allSatisfy({ field in
                guard let value = values[field.id],
                      !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                      value.count <= 8192 else { return false }
                let options = field.options ?? []
                return field.isOther == true || options.isEmpty || options.contains(where: { $0.label == value })
            }) else { throw PcrdClientError.invalidResponse }
        }
        for field in fields {
            guard submitting || field.isSecret != true, let value = values[field.id], value != (question.values[field.id] ?? "") else { continue }
            outbox.setDraft(request: question.request, target: target, workspaceID: workspaceID,
                runID: question.runID, agent: question.agent, questionID: field.id, value: value)
        }
        if submitting {
            try await outbox.commit(request: question.request, target: target, workspaceID: workspaceID,
                runID: question.runID, agent: question.agent)
        }
    }
}
