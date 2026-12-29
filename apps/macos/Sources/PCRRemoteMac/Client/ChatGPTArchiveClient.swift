import Foundation

struct ChatGPTImportSummary: Decodable, Equatable, Identifiable, Sendable {
    let conversationId: String
    let sourceId: String
    let title: String
    let messageCount: Int
    let pieceCount: Int
    let createdAt: String
    var sourceKind: String? = nil

    var id: String { conversationId }

}

struct ChatGPTImportPiece: Codable, Equatable, Sendable {
    let index: Int
    let role: String
    var text: String
}

struct ChatGPTContextSelection: Codable, Equatable, Sendable {
    let conversationID: String
    let messageIndices: [Int]
    var messageRanges: [ChatGPTMessageRange] = []

    var wireMessageIndices: [Int]? {
        // The segment picker sent an empty array alongside range-only input.
        // Receipt lookup must encode the same fields as the original command.
        messageIndices.isEmpty && messageRanges.isEmpty ? nil : messageIndices
    }
}

struct ChatGPTMessageRange: Codable, Equatable, Sendable {
    let index: Int
    let start: Int
    let end: Int
}

struct ChatGPTArchiveClient: Sendable {
    let client: PcrdClient
    let target: PcrdRequestTarget
    let workspaceID: String

    struct Page: Decodable, Sendable {
        let imports: [ChatGPTImportSummary]
        let nextCursor: String?
        let hasMore: Bool
    }

    struct MessagePage: Decodable, Sendable {
        let pieces: [ChatGPTImportPiece]
        let nextCursor: Int?
        let hasMore: Bool
    }

    struct SearchMatch: Decodable, Sendable {
        let `import`: ChatGPTImportSummary
        let excerpt: String
        let messageIndex: Int?
    }

    struct SearchPage: Decodable, Sendable {
        let matches: [SearchMatch]
        let nextCursor: String?
        let hasMore: Bool
    }

    private struct ListBody: Encodable, Sendable {
        let workspaceId: String
        let cursor: String?
        var limit = 50
    }

    private struct SearchBody: Encodable, Sendable {
        let workspaceId: String
        let query: String
        let cursor: String?
        var limit = 50
    }

    private struct MessagesBody: Encodable, Sendable {
        let workspaceId: String
        let conversationId: String
        let cursor: Int
        var limit = 80
    }

    private struct CatalogBody: Encodable, Sendable {
        let workspaceId: String
        let query: String
        let cursor: String?
    }

    private struct CatalogResponse: Decodable, Sendable {
        struct Entry: Decodable, Sendable {
            let sessionId: String
            let title: String
            let workspace: String
            let updatedAt: String?
        }
        let sessions: [Entry]
        let nextCursor: String?
        let hasMore: Bool
    }

    private struct SessionBody: Encodable, Sendable {
        let workspaceId: String
        let sessionId: String
        var cursor: Int? = nil
    }

    private struct SelectionResponse: Decodable, Sendable {
        let `import`: ChatGPTImportSummary
        let duplicate: Bool
    }

    func list(cursor: String?) async throws -> Page {
        try await client.call(target: target, "chatgpt.import.list",
            body: ListBody(workspaceId: workspaceID, cursor: cursor))
    }

    func messages(conversationID: String, cursor: Int) async throws -> MessagePage {
        try await client.call(target: target, "chatgpt.import.messages",
            body: MessagesBody(workspaceId: workspaceID, conversationId: conversationID, cursor: cursor))
    }

    func search(query: String, cursor: String?) async throws -> SearchPage {
        try await client.call(target: target, "chatgpt.import.search",
            body: SearchBody(workspaceId: workspaceID, query: query, cursor: cursor))
    }

    func codexCatalog(query: String, cursor: String?) async throws -> CodexImportCatalogPage {
        let response: CatalogResponse = try await client.call(target: target, "codex.import.catalog",
            body: CatalogBody(workspaceId: workspaceID, query: query, cursor: cursor))
        return CodexImportCatalogPage(
            sessions: response.sessions.map {
                CodexImportCatalogEntry(sessionId: $0.sessionId, title: $0.title, cwd: $0.workspace,
                    updatedAt: $0.updatedAt)
            }, nextCursor: response.nextCursor, hasMore: response.hasMore)
    }

    func codexPreview(sessionID: String, cursor: Int) async throws -> CodexImportPreviewPage {
        let response: MessagePage = try await client.call(target: target, "codex.import.preview",
            body: SessionBody(workspaceId: workspaceID, sessionId: sessionID, cursor: cursor))
        return CodexImportPreviewPage(
            messages: response.pieces.map { CodexImportPreviewMessage(index: $0.index, role: $0.role, text: $0.text) },
            nextCursor: response.nextCursor, hasMore: response.hasMore)
    }

    func selectCodexSession(_ sessionID: String) async throws -> (ChatGPTImportSummary, duplicate: Bool) {
        let response: SelectionResponse = try await client.call(target: target, "codex.import.select",
            body: SessionBody(workspaceId: workspaceID, sessionId: sessionID))
        return (response.import, response.duplicate)
    }
}
