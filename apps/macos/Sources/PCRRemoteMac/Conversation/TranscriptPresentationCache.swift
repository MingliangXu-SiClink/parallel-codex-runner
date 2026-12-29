import Foundation

struct TranscriptPresentationKey: Hashable {
    let machineID: String
    let workspaceID: String
    let conversationID: String
    let runID: String
    let agent: Int

    func sharesHistory(with other: Self) -> Bool {
        machineID == other.machineID && workspaceID == other.workspaceID && runID == other.runID
            && (!runID.isEmpty || conversationID == other.conversationID)
    }
}

/// One accepted history can be shared by every candidate of the current turn.
final class PreparedConversationHistory: Sendable {
    private let native: [ResumeHistoryEntry]
    private let imported: ImportedConversationHistory?
    let entries: [ResumeHistoryEntry]
    let blocks: [TranscriptBlock]

    private init(native: [ResumeHistoryEntry], imported: ImportedConversationHistory?,
                 entries: [ResumeHistoryEntry], blocks: [TranscriptBlock]) {
        self.native = native
        self.imported = imported
        self.entries = entries
        self.blocks = blocks
    }

    static func prepare(_ native: [ResumeHistoryEntry], imported: ImportedConversationHistory? = nil,
                        reusing previous: PreparedConversationHistory? = nil) -> PreparedConversationHistory {
        if let previous, previous.imported === imported, previous.native == native { return previous }
        let entries = imported?.removingInjectedPrefix(from: native) ?? native
        if let previous, entries.starts(with: previous.entries) {
            let suffix = entries.dropFirst(previous.entries.count)
            return .init(native: native, imported: imported, entries: entries,
                blocks: previous.blocks + TranscriptFormatter.historyBlocks(suffix))
        }
        return .init(native: native, imported: imported, entries: entries, blocks: TranscriptFormatter.historyBlocks(entries[...]))
    }
}

struct TranscriptPresentationSnapshot {
    let input: TranscriptProjectionInput
    let blocks: [TranscriptBlock]
    let generation: UInt64
    var history: PreparedConversationHistory? = nil

    var cost: Int {
        let textBytes = input.history.reduce(0) { $0 + $1.text.utf8.count }
            + input.transcript.blocks.reduce(0) { $0 + $1.text.utf8.count }
            + (input.transcript.conversation?.items.reduce(0) { $0 + $1.block.text.utf8.count } ?? 0)
            + (input.transcript.recentWork?.items.reduce(0) { $0 + $1.block.text.utf8.count } ?? 0)
            + input.transcript.finalMessage.utf8.count
            + blocks.reduce(0) { $0 + $1.text.utf8.count + ($1.image?.data.count ?? 0) }
        // Count both source and rendered text conservatively even when
        // their copy-on-write storage is currently shared.
        return max(1024, textBytes * 2 + (blocks.count + (history?.blocks.count ?? 0)) * 1024)
    }
}

struct TranscriptPresentationCache {
    private var entries: [TranscriptPresentationKey: TranscriptPresentationSnapshot] = [:]
    private var order: [TranscriptPresentationKey] = []
    private var costs: [TranscriptPresentationKey: Int] = [:]
    private var readyRuns: Set<WorkspaceRunViewKey> = []
    private(set) var totalCost = 0
    let capacity: Int
    let maximumCost: Int

    init(capacity: Int = .max, maximumCost: Int = 32 * 1024 * 1024) {
        self.capacity = capacity
        self.maximumCost = maximumCost
    }

    mutating func value(for key: TranscriptPresentationKey,
                        matching input: TranscriptProjectionInput? = nil) -> TranscriptPresentationSnapshot? {
        let key = cacheKey(key)
        guard let entry = entries[key] else { return nil }
        if let input, entry.input != input { return nil }
        order.removeAll { $0 == key }
        order.append(key)
        return entry
    }

    mutating func putPrepared(_ prepared: PreparedConversationProjection, generation: UInt64,
                              for key: TranscriptPresentationKey) {
        put(TranscriptPresentationSnapshot(input: prepared.input, blocks: prepared.blocks,
            generation: generation, history: prepared.history), for: key)
    }

    mutating func put(_ snapshot: TranscriptPresentationSnapshot, for key: TranscriptPresentationKey) {
        let key = cacheKey(key)
        if let existing = entries[key], existing.generation >= snapshot.generation { return }
        totalCost -= costs.removeValue(forKey: key) ?? 0
        entries.removeValue(forKey: key)
        order.removeAll { $0 == key }
        let cost = snapshot.cost
        guard capacity > 0, cost <= maximumCost || isReady(key) else { return }
        entries[key] = snapshot
        costs[key] = cost
        totalCost += cost
        order.append(key)
        evictHistoryIfNeeded()
    }

    mutating func retainReadyRuns(_ runs: Set<WorkspaceRunViewKey>) {
        readyRuns = runs
        evictHistoryIfNeeded()
    }

    private func cacheKey(_ key: TranscriptPresentationKey) -> TranscriptPresentationKey {
        // A physical run/Agent already identifies its body. Conversation aliases
        // may change during index reconciliation without changing that body.
        TranscriptPresentationKey(machineID: key.machineID, workspaceID: key.workspaceID,
            conversationID: key.runID.isEmpty ? key.conversationID : "", runID: key.runID, agent: key.agent)
    }

    private func isReady(_ key: TranscriptPresentationKey) -> Bool {
        readyRuns.contains(WorkspaceRunViewKey(machineID: key.machineID,
            workspaceID: key.workspaceID, runID: key.runID))
    }

    private mutating func evictHistoryIfNeeded() {
        // Keep one current projection per active branch; only historical views
        // compete for the disposable LRU budget. Finished readers release this pin.
        while order.count > capacity || totalCost > maximumCost {
            guard let index = order.firstIndex(where: { !isReady($0) }) else { break }
            let oldest = order.remove(at: index)
            entries.removeValue(forKey: oldest)
            totalCost -= costs.removeValue(forKey: oldest) ?? 0
        }
    }
}

extension TranscriptFormatter {
    static func preparedConversationBlocks(_ input: TranscriptProjectionInput,
                                           history: PreparedConversationHistory? = nil) -> [TranscriptBlock] {
        let history = history ?? PreparedConversationHistory.prepare(input.history, imported: input.importedHistory)
        var blocks: [TranscriptBlock]
        if let pending = input.pendingSubmission {
            // Derive the carried branch only on a cache miss, never while
            // constructing the cache key during SwiftUI body evaluation.
            let carried = input.runID == nil ? history.entries : branchConversationHistory(
                history: history.entries, prompt: input.prompt, transcript: input.transcript)
            blocks = pendingTurnBlocks(history: carried, prompt: pending.prompt,
                status: pending.conversationLabel)
        } else if input.runID != nil || !input.history.isEmpty {
            blocks = Self.blocks(historyBlocks: history.blocks, prompt: input.prompt, transcript: input.transcript)
        } else {
            blocks = []
        }
        var seenErrors = Set(blocks.filter { $0.kind == .error }.map {
            $0.text.trimmingCharacters(in: .whitespacesAndNewlines)
        })
        if input.pendingSubmission == nil, input.runID != nil,
           input.runStatus?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() != "discarded" {
            for (id, raw) in [("run-error", input.runError), ("worker-error", input.workerError)] {
                let message = raw?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                if !message.isEmpty, seenErrors.insert(message).inserted {
                    blocks.append(TranscriptBlock(id: id, kind: .error, text: message))
                }
            }
        }
        if input.pendingSubmission == nil {
            blocks = AgentQuestionTranscript.project(blocks, questions: input.questions)
        }
        var seen = Set<String>()
        let projected = blocks.enumerated().map { index, block in
            guard !seen.insert(block.id).inserted else { return block }
            return block.replacingID("\(block.id)-visible-\(index)")
        }
        let current = coalescedForPresentation(removingInternalAssistantMetadata(from: projected))
        guard let imported = input.importedHistory else { return current }
        return imported.blocks + current
    }
}
