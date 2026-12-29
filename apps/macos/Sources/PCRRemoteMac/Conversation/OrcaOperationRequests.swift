import Foundation

/// One read per open tool row. Closing a row stops only its read-only paging
/// task. Agent execution and output collection live independently in pcrd.
@MainActor
final class OrcaOperationRequests {
    private struct Pending {
        let eventID: Int
        let origin: TranscriptLinkOrigin?
        let token: UUID
        let task: Task<Void, Never>
    }

    private var pending: [String: Pending] = [:]

    func cancelAll() {
        for request in pending.values { request.task.cancel() }
        pending.removeAll()
    }

    func close(id: String, eventID: Int) {
        guard pending[id]?.eventID == eventID else { return }
        pending.removeValue(forKey: id)?.task.cancel()
    }

    func retainVisible(_ blocks: [String: TranscriptBlock]) {
        for (id, request) in pending {
            let block = blocks[id]
            if block?.operation?.eventId != request.eventID || block?.linkOrigin != request.origin ||
                block?.operation?.detailsAvailable != true {
                close(id: id, eventID: request.eventID)
            }
        }
    }

    func open(_ block: TranscriptBlock, full: Bool, eventID: Int?,
              load: @escaping @MainActor (TranscriptBlock, Int) async -> WorkOperationDetailPage?,
              reply: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
        guard let operation = block.operation, operation.detailsAvailable,
              eventID == nil || eventID == operation.eventId else {
            reply(NSNull(), nil)
            return
        }
        let id = block.id
        let token = UUID()
        let limit = full ? 2 * 1024 * 1024 : (operation.kind == .webSearch ? 64 * 1024 : 4096)
        pending[id]?.task.cancel()
        let task = Task { [weak self] in
            defer {
                if self?.pending[id]?.token == token { self?.pending.removeValue(forKey: id) }
            }
            guard !Task.isCancelled, let output = await load(block, limit),
                  !Task.isCancelled, self?.pending[id]?.token == token else {
                reply(NSNull(), nil)
                return
            }
            reply(["head": output.text, "byteLength": output.totalBytes, "truncated": output.hasMore], nil)
        }
        pending[id] = Pending(eventID: operation.eventId, origin: block.linkOrigin, token: token, task: task)
    }
}
