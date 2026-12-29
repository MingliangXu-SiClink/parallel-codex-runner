import SwiftUI

enum BranchAnswer {
    static func text(_ transcript: AgentTranscript?, runID: String, agent: RunAgentSummary) -> String? {
        guard let transcript, transcript.sourceRunID == runID, transcript.sourceAgent == agent.agent,
              agent.isTerminal else { return nil }
        if !transcript.finalMessageHasMore, !transcript.finalMessage.isEmpty,
           transcript.finalMessageReadStatus == agent.normalizedStatus {
            return transcript.finalMessage
        }
        for block in [transcript.conversation?.items.last?.block, transcript.blocks.last] {
            if let block, block.isFinalAnswer, !block.isHistorical, !block.text.isEmpty {
                return block.text
            }
        }
        return nil
    }

    static func sample(_ text: String) -> String { String(text.prefix(768)) }

    fileprivate static func passages(_ sample: String) -> [String] {
        // Parse before splitting, so punctuation inside emphasis stays readable.
        let plain = (try? AttributedString(markdown: sample, options: .init(
            interpretedSyntax: .inlineOnlyPreservingWhitespace
        ))).map { String($0.characters) } ?? sample
        return plain.components(separatedBy: CharacterSet(charactersIn: "\n。！？!?；"))
            .flatMap(sentences)
            .map { $0.trimmingCharacters(in: CharacterSet(charactersIn: " #>*-•\t\r")) }
            .filter { !$0.isEmpty }
    }

    private static func sentences(_ line: String) -> [String] {
        // Keep decimal numbers, filenames and abbreviations together. Chinese
        // and single-sentence lines can skip the locale-aware segmenter.
        guard line.contains(". ") else { return [line] }
        var parts: [String] = []
        line.enumerateSubstrings(in: line.startIndex..., options: .bySentences) { value, _, _, _ in
            if let value { parts.append(value) }
        }
        return parts.isEmpty ? [line] : parts
    }

    // Prefer a distinguishing passage over a repeated introduction.
    fileprivate static func excerpts(from clauses: [Int: [String]]) -> [Int: String] {
        var counts: [String: Int] = [:]
        for lines in clauses.values {
            for line in Set(lines.map({ String($0.prefix(22)) })) { counts[line, default: 0] += 1 }
        }
        return clauses.mapValues { lines in
            let choice = lines.first { $0.count >= 8 && counts[String($0.prefix(22))] == 1 }
                ?? lines.first { $0.count >= 8 } ?? lines.first ?? ""
            return String(choice.prefix(128))
        }
    }
}

// Both readers share one bounded projection. Hovering never asks the server
// for an Agent, changes the continuation, or loads a partial transcript.
struct AnswerSamples: Equatable, Sendable {
    let scope: String
    var text: [Int: String] = [:]

    init(scope: String, text: [Int: String]) {
        self.scope = scope
        self.text = text.mapValues(BranchAnswer.sample)
    }

    @MainActor init(model: AppModel, state: ConversationRunState) {
        guard let run = model.activeRun else { scope = ""; return }
        scope = OrcaWorkspaceTabs.orderKey(model, run: run.runId)
        for agent in run.agents {
            if let answer = BranchAnswer.text(state.transcripts[agent.agent], runID: run.runId, agent: agent) {
                text[agent.agent] = BranchAnswer.sample(answer)
            }
        }
    }
}

/// Retain only one run's bounded passages. A late or partial answer must not
/// clear its neighbors or reuse an excerpt from a different conversation.
struct AnswerPreviews: Sendable {
    private let input: AnswerSamples
    private let passages: [Int: [String]]
    private let excerpts: [Int: String]

    private init(input: AnswerSamples, passages: [Int: [String]]) {
        self.input = input
        self.passages = passages
        excerpts = BranchAnswer.excerpts(from: passages)
    }

    func matching(_ samples: AnswerSamples) -> [Int: String] {
        guard input.scope == samples.scope else { return [:] }
        if samples == input { return excerpts }
        return excerpts.filter { input.text[$0.key] == samples.text[$0.key] }
    }

    /// This nonisolated async call inherits the view task's cancellation.
    static func prepare(_ samples: AnswerSamples, reusing previous: Self? = nil) async throws -> Self {
        try Task.checkCancellation()
        let cached = previous?.input.scope == samples.scope ? previous : nil
        var passages: [Int: [String]] = [:]
        for (id, sample) in samples.text {
            try Task.checkCancellation()
            if let cached, cached.input.text[id] == sample, let existing = cached.passages[id] {
                passages[id] = existing
            } else {
                passages[id] = BranchAnswer.passages(sample)
            }
        }
        return Self(input: samples, passages: passages)
    }
}

private struct AnswerExcerptsKey: EnvironmentKey {
    static let defaultValue: [Int: String] = [:]
}

extension EnvironmentValues {
    var answerExcerpts: [Int: String] {
        get { self[AnswerExcerptsKey.self] }
        set { self[AnswerExcerptsKey.self] = newValue }
    }
}
