import Foundation

/// A completed PCR patch has the same file order in its status header and its git sections.
/// Use that order to locate the section over the existing byte-range transport.
struct ArchivedReviewPatch: Equatable, Sendable {
    let identity: String
    let byteCount: Int

    private static let boundary = Data("\ndiff --git ".utf8)

    func file(_ path: String, index: ResultFileIndex, pageSize: Int,
              fetch: @MainActor (Int) async throws -> AgentReviewPage) async throws -> ReviewFile? {
        guard pageSize > 0, byteCount / pageSize > 4, index.paths.count == index.ordinals.count,
              let ordinal = index.ordinals[path], index.statusHeaderBytes < byteCount else { return nil }
        var low = index.statusHeaderBytes
        var high = byteCount
        var offset = ordinal == 0 ? low : max(low, high - pageSize)
        var emptyStride = max(1, pageSize / 2)

        for _ in 0..<32 where low < high {
            try Task.checkCancellation()
            var page = try await fetch(offset)
            // A probe can land inside a UTF-8 scalar. Only take byte positions from an
            // aligned response. Reading the actual section starts at its ASCII header.
            for _ in 0..<3 where page.text.utf8.count != page.nextCursor - offset && offset + 1 < high {
                offset += 1
                page = try await fetch(offset)
            }
            guard page.archive == self, page.nextCursor > offset, page.nextCursor <= byteCount,
                  page.hasMore == (page.nextCursor < byteCount),
                  page.text.utf8.count == page.nextCursor - offset else { return nil }
            let bytes = Data(page.text.utf8)
            var searchStart = bytes.startIndex
            var first: Int?
            var last: Int?
            var firstStart = offset
            var lastStart = offset
            while let marker = bytes.range(of: Self.boundary, in: searchStart..<bytes.endIndex),
                  let end = bytes[marker.upperBound...].firstIndex(of: 10) {
                let start = marker.lowerBound + 1
                let name = ReviewFile.gitPath(header: String(decoding: bytes[start..<end], as: UTF8.self))
                if let rank = index.ordinals[name] {
                    if rank == ordinal { return try await readSection(path, at: offset + start, fetch: fetch) }
                    if let last, rank <= last { return nil }
                    if first == nil {
                        first = rank
                        firstStart = offset + start
                    }
                    last = rank
                    lastStart = offset + start
                }
                searchStart = end
            }
            // Probes can land inside a multi-megabyte hunk that has no headers.
            if first == nil, offset > low {
                offset = max(low, offset - emptyStride)
                emptyStride += min(emptyStride, byteCount - emptyStride)
                continue
            }
            guard let first, let last else { return nil }
            if ordinal < first { high = offset }
            else if ordinal > last { low = lastStart + 1 }
            else { return nil }
            guard high > low else { return nil }
            emptyStride = max(1, pageSize / 2)
            offset = low + (high - low) / 2
            if last > first {
                let bytesPerFile = Double(lastStart - firstStart) / Double(last - first)
                let estimate = Double(firstStart) + Double(ordinal - first) * bytesPerFile - Double(pageSize / 3)
                if estimate >= Double(low), estimate < Double(high) { offset = Int(estimate) }
            }
        }
        return nil
    }

    private func readSection(_ path: String, at start: Int,
                             fetch: @MainActor (Int) async throws -> AgentReviewPage) async throws -> ReviewFile? {
        var cursor = start
        var bytes = Data()
        while true {
            try Task.checkCancellation()
            let page = try await fetch(cursor)
            guard page.archive == self, page.nextCursor > cursor, page.nextCursor <= byteCount,
                  page.hasMore == (page.nextCursor < byteCount),
                  page.text.utf8.count == page.nextCursor - cursor else { return nil }
            let searchStart = max(0, bytes.count - Self.boundary.count + 1)
            bytes.append(contentsOf: page.text.utf8)
            let next = bytes.range(of: Self.boundary, in: searchStart..<bytes.endIndex)
            if let end = next?.lowerBound ?? (page.hasMore ? nil : bytes.endIndex) {
                let text = String(decoding: bytes[..<end], as: UTF8.self)
                guard text.hasPrefix("diff --git "), let file = ReviewFile.parse(text).first,
                      file.path == path else { return nil }
                return file
            }
            cursor = page.nextCursor
        }
    }
}
