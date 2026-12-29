import Foundation

// Pure imported-history models. They stay free of AppModel and UI frameworks so the
// ProtocolContract harness can compile Transcript.swift and ConversationSearch.swift.

struct ChatGPTImportReading: Sendable {
    struct Message: Identifiable, Sendable {
        var id: Int { index }
        let index: Int
        let role: String
        var text: String
    }

    var messages: [Message] = []
    var nextCursor = 0
    var hasMore = true
    mutating func append(_ page: ChatGPTArchiveClient.MessagePage) throws {
        guard let cursor = page.nextCursor, cursor == nextCursor + page.pieces.count,
              !page.hasMore || cursor > nextCursor else { throw PcrdClientError.invalidResponse }
        for piece in page.pieces {
            if messages.last?.index == piece.index {
                guard messages.last?.role == piece.role else { throw PcrdClientError.invalidResponse }
                messages[messages.count - 1].text.append(piece.text)
            } else {
                guard piece.index == (messages.last?.index ?? -1) + 1,
                      piece.role == "user" || piece.role == "assistant" else {
                    throw PcrdClientError.invalidResponse
                }
                messages.append(Message(index: piece.index, role: piece.role, text: piece.text))
            }
        }
        nextCursor = cursor
        hasMore = page.hasMore
    }
}

struct ImportedHistoryKey: Equatable, Sendable {
    let machineID: String
    let workspaceID: String
    let record: ChatGPTImportSummary

    var cacheKey: NSString {
        [machineID, workspaceID, record.id, record.sourceId, record.createdAt,
         String(record.messageCount), String(record.pieceCount)].joined(separator: "\u{1f}") as NSString
    }
}

struct ImportedHistoryLoad {
    let id = UUID()
    let key: ImportedHistoryKey
    var history: ImportedConversationHistory?
    var error: String?
}

/// The archive is immutable. Its message IDs stay the same across runs, Agents and searches.
final class ImportedConversationHistory: Sendable {
    let blocks: [TranscriptBlock]
    let cost: Int

    init(conversationID: String, messages: [ChatGPTImportReading.Message]) {
        blocks = messages.map {
            TranscriptBlock(id: Self.messageID(conversationID, index: $0.index),
                kind: $0.role == "user" ? .user : .output, text: $0.text,
                activityType: "imported_message", isHistorical: true, isFinalAnswer: $0.role == "assistant")
        }
        cost = messages.reduce(0) { $0 + $1.text.utf8.count + 256 }
    }

    static func messageID(_ conversationID: String, index: Int) -> String {
        "import:\(conversationID):\(index)"
    }

    func removingInjectedPrefix(from native: [ResumeHistoryEntry]) -> [ResumeHistoryEntry] {
        // Codex writes injected context before the first real turn. It may be the
        // whole archive, a suffix, or selected excerpts from older PCR versions.
        var sourceIndex = blocks.startIndex
        var matched = 0
        for entry in native {
            guard entry.turnId == "auto-compact-0", !entry.text.isEmpty,
                  entry.category == "user" || entry.category == "output" else { break }
            let kind: TranscriptKind = entry.category == "user" ? .user : .output
            guard let index = blocks[sourceIndex...].firstIndex(where: {
                $0.kind == kind && ($0.text == entry.text || $0.text.range(of: entry.text, options: .literal) != nil)
            }) else { break }
            sourceIndex = blocks.index(after: index)
            matched += 1
        }
        return matched == 0 ? native : Array(native.dropFirst(matched))
    }
}
