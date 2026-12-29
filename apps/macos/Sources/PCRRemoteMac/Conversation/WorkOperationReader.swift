import Foundation

/// The renderer owns disclosure state. A window only reads the output a user
/// opens and keeps a small, in-memory prefix so full output can resume a preview.
@MainActor
final class WorkOperationReader {
    private struct Request: Encodable, Sendable {
        let runId: String
        let agent: Int
        let eventId: Int
        let cursor: Int
        let maxBytes: Int
    }

    struct Source: Equatable {
        let target: PcrdRequestTarget
        let workspaceID: String
        let runID: String
        let agent: Int
        let operationID: String
    }

    private struct Entry {
        let source: Source
        let eventID: Int
        let indexed: Bool
        let page: WorkOperationDetailPage
        // A UTF-8 boundary can leave up to three requested bytes unused.
        // Continue from nextCursor only when the new limit could fit more text.
        let coveredThrough: Int

        func canResume(_ operation: WorkOperationRecord) -> Bool {
            if eventID == operation.eventId {
                return operation.outputBytes == nil || operation.outputBytes == page.totalBytes
            }
            // Only OperationOutputStore's append-only stream publishes byte
            // counts. A legacy log snapshot may replace text at equal length.
            guard indexed, eventID < operation.eventId, let total = operation.outputBytes else { return false }
            return total >= page.totalBytes
        }
    }

    private var recent: [Entry] = []
    private var generation = 0
    private let maxEntries = 24
    private let byteBudget = 12 * 1024 * 1024

    func clear() {
        recent.removeAll()
        generation &+= 1
    }

    private func remember(_ entry: Entry) {
        if let index = recent.firstIndex(where: { $0.source == entry.source }) {
            let old = recent[index]
            guard old.eventID < entry.eventID ||
                (old.eventID == entry.eventID && old.page.nextCursor <= entry.page.nextCursor) else { return }
            recent.remove(at: index)
        }
        recent.append(entry)
        var bytes = recent.reduce(0) { $0 + $1.page.nextCursor }
        while recent.count > maxEntries || bytes > byteBudget {
            bytes -= recent.removeFirst().page.nextCursor
        }
    }

    func read(_ operation: WorkOperationRecord, from source: Source, limit: Int,
              client: PcrdClient, isCurrent: () -> Bool) async -> WorkOperationDetailPage? {
        let epoch = generation
        func current() -> Bool {
            !Task.isCancelled && generation == epoch && isCurrent() && client.currentTarget() == source.target
        }
        guard current(), operation.detailsAvailable, (operation.outputBytes ?? 0) >= 0,
              (4096...2 * 1024 * 1024).contains(limit) else { return nil }
        let prefix = recent.first { $0.source == source && $0.canResume(operation) }
        var text = prefix?.page.text ?? ""
        var cursor = prefix?.page.nextCursor ?? 0
        var coveredThrough = prefix?.coveredThrough ?? 0
        var total = operation.outputBytes ?? prefix?.page.totalBytes
        var canRetry = true

        // Keep verified pages after a failed tail read. An explicit retry resumes
        // at the first missing byte, without publishing partial output as complete.
        defer {
            if current(), let total, cursor > 0 || total == 0 {
                let page = WorkOperationDetailPage(text: text, nextCursor: cursor,
                    hasMore: cursor < total, totalBytes: total, availability: "available")
                remember(Entry(source: source, eventID: operation.eventId,
                    indexed: operation.outputBytes != nil, page: page, coveredThrough: coveredThrough))
            }
        }
        while coveredThrough < limit && cursor != total {
            let count = min(64 * 1024, max(4096, limit - cursor))
            let request = Request(runId: source.runID, agent: source.agent,
                                  eventId: operation.eventId, cursor: cursor, maxBytes: count)
            let page: WorkOperationDetailPage
            do {
                page = try await client.call(target: source.target, "runs.operation", body: request)
            } catch {
                guard current(), canRetry, Self.retryable(error) else { return nil }
                canRetry = false
                try? await Task.sleep(for: .milliseconds(120))
                guard current() else { return nil }
                continue
            }
            guard current(), page.availability == "available",
                  page.nextCursor == cursor + page.text.utf8.count, page.nextCursor <= cursor + count,
                  page.nextCursor <= page.totalBytes, page.hasMore == (page.nextCursor < page.totalBytes),
                  !page.hasMore || page.nextCursor > cursor,
                  total == nil || total == page.totalBytes else { return nil }
            let requestedEnd = cursor + count
            text += page.text
            cursor = page.nextCursor
            total = page.totalBytes
            coveredThrough = page.hasMore && requestedEnd - cursor < 4 ? requestedEnd : cursor
        }
        guard let total else { return nil }
        return Self.bounded(text, total: total, limit: limit)
    }

    private static func bounded(_ text: String, total: Int, limit: Int) -> WorkOperationDetailPage {
        let bytes = text.utf8
        var length = min(bytes.count, limit)
        if length < bytes.count {
            var end = bytes.index(bytes.startIndex, offsetBy: length)
            while bytes[end] & 0xc0 == 0x80 {
                bytes.formIndex(before: &end)
                length -= 1
            }
            return .init(text: String(decoding: bytes[..<end], as: UTF8.self), nextCursor: length,
                         hasMore: true, totalBytes: total, availability: "available")
        }
        return .init(text: text, nextCursor: length, hasMore: length < total,
                     totalBytes: total, availability: "available")
    }

    private static func retryable(_ error: Error) -> Bool {
        if let error = error as? PcrdClientError {
            switch error {
            case .connection, .invalidResponse: return true
            case .remote(let code, _):
                return ["pcr_error", "server_busy", "request_timeout", "relay_unreachable"].contains(code)
            default: return false
            }
        }
        return error is URLError
    }
}

extension AppModel {
    func readOrcaWorkOperation(_ block: TranscriptBlock, maxBytes: Int) async -> WorkOperationDetailPage? {
        guard let context = selectedAgentWorkContextKey, let workspaceID = selectedWorkspaceID,
              let runID = block.linkOrigin?.runID ?? activeRun?.runId,
              let agent = block.linkOrigin?.agent ?? selectedAgent,
              let operation = block.operation else { return nil }
        let source = WorkOperationReader.Source(target: client.currentTarget(), workspaceID: workspaceID,
            runID: runID, agent: agent, operationID: operation.id.isEmpty ? block.id : operation.id)
        return await operationReader.read(operation, from: source, limit: maxBytes, client: client) {
            self.selectedAgentWorkContextKey == context
        }
    }
}
