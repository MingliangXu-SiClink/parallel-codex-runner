import Foundation

/// Store small descriptors for mounted Markdown images. The decoded source bytes have a separate
/// cost limit, so an evicted image can still be reopened from its original, scoped reference.
@MainActor final class OrcaConversationImages {
    private struct Reference: Hashable { let blockID: String; let source: String }
    private final class Cached: NSObject {
        let image: OriginalImage
        init(_ image: OriginalImage) { self.image = image }
    }
    private var tokens: [Reference: String] = [:]
    private var references: [String: Reference] = [:]
    private let cached = NSCache<NSString, Cached>()
    private var pending: [String: Task<OriginalImage, Error>] = [:]

    init() { cached.totalCostLimit = 48 * 1024 * 1024 }

    func register(source: String, blockID: String, context: String) -> URL? {
        let limit = source.hasPrefix("data:image/") ? NativeImageTranscript.maximumEncodedBytes : 32_768
        guard !source.isEmpty, source.utf8.count <= limit else { return nil }
        let reference = Reference(blockID: blockID, source: source)
        let token = tokens[reference] ?? UUID().uuidString
        tokens[reference] = token
        references[token] = reference
        var url = URLComponents()
        url.scheme = "pcr-orca"
        url.host = "conversation"
        url.path = "/markdown-image"
        url.queryItems = [.init(name: "context", value: context), .init(name: "id", value: blockID),
                          .init(name: "token", value: token)]
        return url.url
    }

    func image(token: String, block: TranscriptBlock,
               load: @escaping (String, TranscriptBlock) async throws -> OriginalImage) async throws -> OriginalImage {
        guard let reference = references[token], reference.blockID == block.id else { throw URLError(.fileDoesNotExist) }
        if let hit = cached.object(forKey: token as NSString) { return hit.image }
        if let task = pending[token] { return try await task.value }
        let task = Task { try await load(reference.source, block) }
        pending[token] = task
        defer { pending.removeValue(forKey: token) }
        let image = try await task.value
        guard references[token] == reference else { throw CancellationError() }
        cached.setObject(Cached(image), forKey: token as NSString, cost: image.data.count)
        return image
    }

    func clear() {
        for task in pending.values { task.cancel() }
        pending.removeAll()
        cached.removeAllObjects()
        references.removeAll()
        tokens.removeAll()
    }

    /// Codex Markdown points into a per-run generated_images folder that can disappear.
    /// A stored attachment with the same generation ID is the authoritative original.
    nonisolated static func generatedImageID(in reference: String) -> String? {
        let components = URLComponents(string: reference)
        guard (components?.scheme == nil || components?.scheme == "file"),
              components?.host == nil || components?.host == "" || components?.host == "localhost" else { return nil }
        let path = components?.path ?? reference
        let parts = path.split(separator: "/")
        guard let folder = parts.lastIndex(of: "generated_images"), folder + 2 == parts.count - 1,
              let last = parts.last, last.lowercased().hasSuffix(".png") else { return nil }
        let id = String(last.dropLast(4))
        return !id.isEmpty ? id : nil
    }

    nonisolated static func attachmentURL(blockID: String, context: String) -> URL {
        var url = URLComponents(url: OrcaConversationView.entryURL, resolvingAgainstBaseURL: false)!
        url.path = "/image"
        url.queryItems = [.init(name: "id", value: blockID), .init(name: "context", value: context)]
        return url.url!
    }

    static func gallery(_ id: String, in blocks: [TranscriptBlock], language: AppLanguage) -> (assets: [ImageAsset], index: Int)? {
        guard let selected = blocks.firstIndex(where: { $0.id == id }), blocks[selected].image != nil else { return nil }
        let item = blocks[selected]
        func belongs(_ candidate: TranscriptBlock) -> Bool {
            candidate.image != nil && candidate.turnID == item.turnID && candidate.linkOrigin == item.linkOrigin
                && candidate.isHistorical == item.isHistorical
        }
        var first = selected
        var last = selected
        while first > 0, belongs(blocks[first - 1]) { first -= 1 }
        while last + 1 < blocks.count, belongs(blocks[last + 1]) { last += 1 }
        let name = language.text("生成的图片", "Generated Image")
        let images = blocks[first...last].enumerated().compactMap { offset, block in
            block.image.map { ImageAsset(data: $0.data, suggestedName: first == last ? name : "\(name) \(offset + 1)") }
        }
        return (images, selected - first)
    }
}
