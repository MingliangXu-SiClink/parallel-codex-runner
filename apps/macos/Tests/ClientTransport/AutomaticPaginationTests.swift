import Darwin
import Foundation
import AppKit
import SwiftUI
import Testing
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct AutomaticPaginationTests {
    @Test func webPreviewContinuesAtItsUTF8ByteOffsetAndRepeatedReadsStayBounded() async throws {
        let fixture = try Fixture()
        let preview = await fixture.model.readOrcaWorkOperation(fixture.block, maxBytes: 4096)
        #expect(preview?.hasMore == true)
        #expect(preview?.nextCursor == 4096)
        #expect(preview?.text == String(repeating: "a", count: 4096))
        let full = await fixture.model.readOrcaWorkOperation(fixture.block, maxBytes: 2 * 1024 * 1024)
        #expect(full?.text == (await fixture.replies.output(event: 1)))
        #expect(full?.hasMore == false)
        let repeatPreview = await fixture.model.readOrcaWorkOperation(fixture.block, maxBytes: 4096)
        let repeatFull = await fixture.model.readOrcaWorkOperation(fixture.block, maxBytes: 2 * 1024 * 1024)
        #expect(repeatPreview == preview)
        #expect(repeatFull == full)
        let cursors = await fixture.replies.requests.map(\.cursor)
        print("Orca preview, full output and reopen: byte cursors \(cursors)")
        #expect(cursors == [0, 4096, 30_000, 36_000])
        await fixture.close()
    }

    @Test func aPreviewEndingInsideACharacterCanReopenWithoutRereadingTheTail() async throws {
        let fixture = try Fixture()
        let preview = await fixture.read(limit: 34_097)
        #expect(preview?.nextCursor == 34_095)
        #expect(preview?.text.hasSuffix("中") == true)
        let original = await fixture.replies.requests.count
        let same = await fixture.read(limit: 34_097)
        #expect(preview == same)
        #expect(await fixture.replies.requests.count == original)
        let larger = await fixture.read(limit: 34_098)
        #expect(larger?.text.hasSuffix("中中") == true)
        #expect(larger?.nextCursor == 34_098)
        #expect(await fixture.replies.requests.count == original + 1)
        await fixture.close()
    }

    @Test func invalidOutputLengthDoesNotTriggerAnOperationRead() async throws {
        let fixture = try Fixture()
        let page = await fixture.read(fixture.revision(1, bytes: -1))
        #expect(page == nil)
        #expect(await fixture.replies.requests.isEmpty)
        await fixture.close()
    }

    @Test func cachedPreviewNeverCutsAUTF8ScalarOrReachesAnotherHistorySource() async throws {
        let fixture = try Fixture()
        let full = await fixture.read()
        let preview = await fixture.read(limit: 30_005)
        #expect(preview?.text == String(repeating: "a", count: 30_000) + "中")
        #expect(preview?.nextCursor == 30_003)
        #expect(preview?.totalBytes == full?.totalBytes)
        #expect(preview?.hasMore == true)
        #expect(await fixture.replies.requests.count == 3)
        var historical = fixture.block
        historical.linkOrigin = .init(runID: "earlier-run", agent: 4)
        _ = await fixture.read(historical, limit: 4096)
        let request = try #require(await fixture.replies.requests.last)
        #expect(request.agent == 4)
        #expect(request.runID == "earlier-run")
        #expect(request.cursor == 0)
        fixture.model.selectedAgent = 2
        _ = await fixture.read(limit: 4096)
        fixture.model.selectedWorkspaceID = "another-workspace"
        _ = await fixture.read(limit: 4096)
        #expect(await fixture.replies.requests.count == 6)
        await fixture.close()
    }

    @Test func aFailedTailRetriesOnlyOnceAndManualRetryContinuesAtTheSameOffset() async throws {
        let fixture = try Fixture(failCursor: 30_000)
        await fixture.replies.failTwice()
        let failed = await fixture.read()
        #expect(failed == nil)
        #expect(await fixture.replies.requests.map(\.cursor) == [0, 30_000, 30_000])
        let result = await fixture.read()
        #expect(result?.text == (await fixture.replies.output(event: 1)))
        #expect(await fixture.replies.requests.map(\.cursor) == [0, 30_000, 30_000, 30_000, 36_000])
        await fixture.close()
    }

    @Test func commandCannotLoopOnAnUnchangedCursor() async throws {
        let fixture = try Fixture(stalled: true)
        #expect(await fixture.read() == nil)
        #expect(await fixture.replies.requests.count == 1)
        await fixture.close()
    }

    @Test func cancellingAnOpenRequestNeverCommitsItsReply() async throws {
        let fixture = try Fixture(pauseCursor: 0)
        let first = Task { await fixture.read() }
        try await waitUntil { await fixture.replies.requests.count == 1 }
        first.cancel()
        let reopened = Task { await fixture.read() }
        try await waitUntil { await fixture.replies.requests.count == 2 }
        await fixture.replies.release()
        #expect(await first.value == nil)
        #expect(await reopened.value?.text == (await fixture.replies.output(event: 1)))
        #expect(await fixture.replies.requests.map(\.cursor) == [0, 0, 30_000, 36_000])
        await fixture.close()
    }

    @Test func switchingAwayWhileAPageIsInFlightStopsPagination() async throws {
        let fixture = try Fixture(pauseCursor: 30_000)
        let first = Task { await fixture.read() }
        try await waitUntil { await fixture.replies.requests.count == 2 }
        fixture.model.selectedAgent = 2
        await fixture.replies.release()
        #expect(await first.value == nil)
        #expect(await fixture.replies.requests.map(\.cursor) == [0, 30_000])
        fixture.model.selectedAgent = 1
        _ = await fixture.read(limit: 4096)
        #expect(await fixture.replies.requests.last?.cursor == 0)
        await fixture.close()
    }

    @Test func aNewOperationEventSupersedesItsDelayedOldOutput() async throws {
        let fixture = try Fixture(pauseCursor: 0, pauseEvent: 1)
        let old = Task { await fixture.read() }
        try await waitUntil { await fixture.replies.requests.count == 1 }
        let newer = fixture.revision(2)
        let output = await fixture.replies.output(event: 2)
        #expect(await fixture.read(newer)?.text == output)
        await fixture.replies.release()
        _ = await old.value
        let count = await fixture.replies.requests.count
        #expect(await fixture.read(newer)?.text == output)
        #expect(await fixture.replies.requests.count == count)
        await fixture.close()
    }

    @Test func streamedRevisionsResumeOnlyAnAppendOnlyIndexedPrefix() async throws {
        let fixture = try Fixture(streaming: true)
        let original = await fixture.read()
        #expect(original?.text == (await fixture.replies.output(event: 1)))
        for event in 2...6 {
            let output = await fixture.replies.output(event: event)
            let updated = fixture.revision(event, bytes: output.utf8.count)
            let latest = await fixture.read(updated)
            #expect(latest?.text == output)
            #expect(latest?.hasMore == false)
        }
        #expect(await fixture.replies.requests.filter { $0.cursor == 0 }.count == 1)
        // A shorter or unindexed event is not evidence of a shared prefix.
        let shorter = fixture.revision(7, bytes: 3)
        #expect(await fixture.read(shorter) == nil)
        #expect(await fixture.replies.requests.last?.cursor == 0)
        let unindexed = fixture.revision(8)
        let latest = await fixture.read(unindexed)
        #expect(latest?.text == (await fixture.replies.output(event: 8)))
        #expect(await fixture.replies.requests.first { $0.event == 8 }?.cursor == 0)
        await fixture.close()
    }

    @Test func streamedTailRetriesAfterFailureWithoutAnotherEvent() async throws {
        let fixture = try Fixture(failCursor: 36_000, streaming: true)
        let output = await fixture.read()
        #expect(output?.text == (await fixture.replies.output(event: 1)))
        #expect(await fixture.replies.requests.map(\.cursor) == [0, 30_000, 36_000, 36_000])
        await fixture.close()
    }

    @Test func aKnownOutputPrefixStillFinishesAfterTheRunEnds() async throws {
        let fixture = try Fixture(pauseCursor: 30_000, streaming: true)
        let result = Task { await fixture.read() }
        try await waitUntil { await fixture.replies.requests.count == 2 }
        let run = try #require(fixture.model.activeRun)
        var finished = try #require(try JSONSerialization.jsonObject(with: JSONEncoder().encode(run)) as? [String: Any])
        finished["status"] = "success"
        finished["workerActive"] = false
        fixture.model.activeRun = try JSONDecoder().decode(RunSummary.self,
            from: JSONSerialization.data(withJSONObject: finished))
        await fixture.replies.release()
        #expect(await result.value?.text == (await fixture.replies.output(event: 1)))
        #expect(fixture.model.activeRun?.isWorking == false)
        await fixture.close()
    }

    @Test func anUnavailableIndexCannotReplaceReadableOutputOrTriggerBackgroundRetries() async throws {
        let fixture = try Fixture(streaming: true)
        let before = await fixture.read()
        await fixture.replies.removeIndex(event: 2)
        let result = await fixture.read(fixture.revision(2))
        #expect(result == nil)
        #expect(fixture.model.activeRun?.isWorking == true)
        #expect(await fixture.read() == before)
        #expect(await fixture.replies.requests.filter { $0.event == 2 }.count == 1)
        await fixture.close()
    }

    @Test func outputCacheEvictsOldOperationsAndReleasesDataWithTheWindow() async throws {
        let fixture = try Fixture(smallOutput: true)
        for index in 1...25 {
            let block = fixture.revision(index, identity: "command-\(index)")
            #expect(await fixture.read(block)?.nextCursor == 24)
        }
        let count = await fixture.replies.requests.count
        _ = await fixture.read(fixture.revision(25, identity: "command-25"))
        #expect(await fixture.replies.requests.count == count)
        _ = await fixture.read(fixture.revision(1, identity: "command-1"))
        #expect(await fixture.replies.requests.count == count + 3)
        fixture.model.stopWindowObservation()
        _ = await fixture.read(fixture.revision(25, identity: "command-25"))
        #expect(await fixture.replies.requests.count == count + 6)
        await fixture.close()
    }

    @Test func directoryPrefetchIsNearTheEndAndDoesNotBlockNavigation() async throws {
        let fixture = try Fixture(pauseCursor: 500)
        fixture.model.browserPresented = true
        try await fixture.model.loadDirectory("/folder")
        await fixture.model.prefetchDirectory(near: "/folder/10")
        #expect(await fixture.replies.requests.count == 1)
        let first = Task { await fixture.model.prefetchDirectory(near: "/folder/499") }
        try await waitUntil { await fixture.replies.requests.count == 2 }
        await fixture.model.prefetchDirectory(near: "/folder/499")
        #expect(await fixture.replies.requests.count == 2)
        #expect(!fixture.model.browserLoading)
        #expect(fixture.model.browserLoadingNextPage)
        #expect(fixture.model.browserPage?.entries.count == 500)
        await fixture.replies.release()
        await first.value
        await fixture.model.prefetchDirectory(near: "/folder/999")
        #expect(fixture.model.browserPage?.entries.count == 1205)
        #expect(fixture.model.browserPage?.hasMore == false)
        #expect(await fixture.replies.requests.map(\.cursor) == [0, 500, 1000])
        await fixture.close()
    }

    @Test func delayedDirectoryPageCannotReplaceANewlyOpenedFolder() async throws {
        let fixture = try Fixture(pauseCursor: 500)
        fixture.model.browserPresented = true
        try await fixture.model.loadDirectory("/folder")
        let pagination = Task { await fixture.model.prefetchDirectory(near: "/folder/499") }
        try await waitUntil { await fixture.replies.requests.count == 2 }
        await fixture.model.navigateDirectory("/other")
        #expect(fixture.model.browserPage?.path == "/other")
        #expect(!fixture.model.browserLoadingNextPage)
        await fixture.replies.release()
        await pagination.value
        #expect(fixture.model.browserPage?.path == "/other")
        #expect(fixture.model.browserPage?.entries.count == 500)
        #expect(fixture.model.browserPaginationError == nil)
        await fixture.close()
    }

    @Test func directoryFailureIsLocalAndOnlyExplicitRetryRestartsIt() async throws {
        let fixture = try Fixture(failCursor: 500)
        fixture.model.browserPresented = true
        try await fixture.model.loadDirectory("/folder")
        await fixture.model.prefetchDirectory(near: "/folder/499")
        #expect(fixture.model.browserPage?.entries.count == 500)
        #expect(fixture.model.browserPaginationError != nil)
        #expect(fixture.model.browserError == nil)
        #expect(!fixture.model.browserLoading)
        await fixture.model.prefetchDirectory(near: "/folder/499")
        #expect(await fixture.replies.requests.count == 2)
        await fixture.model.retryDirectoryPagination()
        #expect(fixture.model.browserPaginationError == nil)
        #expect(fixture.model.browserPage?.entries.count == 1000)
        #expect(await fixture.replies.requests.map(\.cursor) == [0, 500, 500])
        await fixture.close()
    }

    @Test func returningToTheSameDirectoryRejectsThePreviousVisitAndItsCleanup() async throws {
        let fixture = try Fixture(pauseCursor: 500)
        fixture.model.browserPresented = true
        try await fixture.model.loadDirectory("/folder")
        let old = Task { await fixture.model.prefetchDirectory(near: "/folder/499") }
        try await waitUntil { await fixture.replies.requests.count == 2 }
        await fixture.model.navigateDirectory("/other")
        await fixture.model.navigateDirectory("/folder")
        let current = Task { await fixture.model.prefetchDirectory(near: "/folder/499") }
        try await waitUntil { await fixture.replies.requests.count == 5 }
        await fixture.replies.releaseFirst()
        await old.value
        #expect(fixture.model.browserLoadingNextPage)
        #expect(fixture.model.browserPage?.entries.count == 500)
        await fixture.replies.release()
        await current.value
        #expect(!fixture.model.browserLoadingNextPage)
        #expect(fixture.model.browserPage?.entries.count == 1000)
        #expect(fixture.model.browserPaginationError == nil)
        await fixture.close()
    }

    @Test func directoryCannotLoopOnAnUnchangedCursor() async throws {
        let fixture = try Fixture(stalled: true)
        fixture.model.browserPresented = true
        try await fixture.model.loadDirectory("/folder")
        await fixture.model.prefetchDirectory(near: "/folder/499")
        #expect(fixture.model.browserPaginationError != nil)
        #expect(fixture.model.browserPage?.entries.count == 500)
        await fixture.model.prefetchDirectory(near: "/folder/499")
        #expect(await fixture.replies.requests.count == 2)
        await fixture.close()
    }

    private func waitUntil(_ condition: () async -> Bool) async throws {
        for _ in 0..<300 {
            if await condition() { return }
            try await Task.sleep(for: .milliseconds(10))
        }
        throw NSError(domain: "AutomaticPaginationTests", code: 1)
    }

    private actor Replies {
        struct Request: Sendable {
            let cursor: Int
            let event: Int
            let runID: String
            let agent: Int
        }
        private var repeatFailure = false
        func failTwice() { repeatFailure = true }

        var requests: [Request] = []
        var failCursor: Int?
        var pauseCursor: Int?
        let pauseEvent: Int?
        let stalled: Bool
        let streaming: Bool
        let smallOutput: Bool
        var removedEvent: Int?
        var waiting: [CheckedContinuation<Void, Never>] = []

        init(failCursor: Int?, pauseCursor: Int?, pauseEvent: Int?, stalled: Bool, streaming: Bool, smallOutput: Bool) {
            self.failCursor = failCursor
            self.pauseCursor = pauseCursor
            self.pauseEvent = pauseEvent
            self.stalled = stalled
            self.streaming = streaming
            self.smallOutput = smallOutput
        }

        func chunks(event: Int) -> [String] {
            if smallOutput { return ["epoch 1\n", "epoch 2\n", "epoch 3\n"] }
            let base = [String(repeating: !streaming && event == 2 ? "b" : "a", count: 30_000), String(repeating: "中", count: 2000), "END-OF-OUTPUT"]
            return streaming && event > 1 ? base + (2...event).map { "\nrevision \($0)" } : base
        }

        func output(event: Int) -> String { chunks(event: event).joined() }

        func removeIndex(event: Int) { removedEvent = event }

        func release() {
            pauseCursor = nil
            for continuation in waiting { continuation.resume() }
            waiting.removeAll()
        }

        func releaseFirst() { if !waiting.isEmpty { waiting.removeFirst().resume() } }

        func reply(_ data: Data) async throws -> Data {
            let request = try #require(try JSONSerialization.jsonObject(with: data) as? [String: Any])
            let body = try #require(request["body"] as? [String: Any])
            let cursor = body["cursor"] as? Int ?? 0
            let event = body["event_id"] as? Int ?? 0
            requests.append(Request(cursor: cursor, event: event,
                runID: body["run_id"] as? String ?? "", agent: body["agent"] as? Int ?? 0))
            if cursor == pauseCursor, pauseEvent == nil || event == pauseEvent {
                await withCheckedContinuation { waiting.append($0) }
            }
            var response: [String: Any]
            if event == removedEvent {
                response = ["ok": true, "body": ["text": "", "next_cursor": 0, "has_more": false,
                    "total_bytes": 0, "availability": "removed"]]
            } else if cursor == failCursor {
                if repeatFailure { repeatFailure = false } else { failCursor = nil }
                response = ["ok": false, "error": ["code": "pcr_error", "message": "Fixture read failure"]]
            } else if request["action"] as? String == "runs.operation" {
                let parts = chunks(event: event)
                var offset = 0
                let offsets = parts.map { part in defer { offset += part.utf8.count }; return offset }
                let index = try #require(offsets.lastIndex { $0 <= cursor })
                let start = cursor - offsets[index]
                let bytes = Array(parts[index].utf8)
                var end = min(bytes.count, start + (body["max_bytes"] as? Int ?? 65_536))
                while end < bytes.count && bytes[end] & 0xc0 == 0x80 { end -= 1 }
                let text = stalled ? "" : String(decoding: bytes[start..<end], as: UTF8.self)
                response = ["ok": true, "body": ["text": text, "next_cursor": cursor + text.utf8.count,
                    "has_more": stalled || cursor + text.utf8.count < offset, "total_bytes": offset,
                    "availability": "available"]]
            } else {
                let path = body["path"] as? String ?? "/folder"
                let next = min(cursor + 500, 1205)
                let entries = (cursor..<next).map { index in ["name": "Folder \(index)", "path": "\(path)/\(index)",
                    "kind": "directory", "is_symlink": false, "readable": true, "writable": true, "hidden": false] as [String: Any] }
                response = ["ok": true, "body": ["name": path, "path": path, "parent": "/", "readable": true,
                    "writable": true, "is_git_repository": false, "cursor": cursor,
                    "next_cursor": stalled && cursor > 0 ? cursor : next, "has_more": next < 1205,
                    "total": 1205, "entries": entries]]
            }
            return try JSONSerialization.data(withJSONObject: response) + Data([10])
        }
    }

    @MainActor private final class Fixture {
        let directory: URL
        let listener: Int32
        let replies: Replies
        let server: Task<Void, Never>
        let model: AppModel
        let windowID = UUID()
        let runID = UUID().uuidString
        let block: TranscriptBlock

        func read(_ item: TranscriptBlock? = nil, limit: Int = 2 * 1024 * 1024) async -> WorkOperationDetailPage? {
            await model.readOrcaWorkOperation(item ?? block, maxBytes: limit)
        }

        func revision(_ event: Int, bytes: Int? = nil, identity: String = "operation") -> TranscriptBlock {
            TranscriptBlock(id: block.id, kind: .command, text: "command",
                operation: WorkOperationRecord(id: identity, eventId: event, kind: .command,
                    status: .running, outputBytes: bytes, detailsAvailable: true))
        }

        init(failCursor: Int? = nil, pauseCursor: Int? = nil, pauseEvent: Int? = nil, stalled: Bool = false,
             streaming: Bool = false, smallOutput: Bool = false) throws {
            block = TranscriptBlock(id: UUID().uuidString, kind: .command, text: "command",
                operation: WorkOperationRecord(id: "operation", eventId: 1, kind: .command,
                    status: streaming ? .running : .completed,
                    outputBytes: smallOutput ? 24 : streaming ? 36_000 + "END-OF-OUTPUT".utf8.count : nil,
                    detailsAvailable: true))
            directory = FileManager.default.temporaryDirectory.appendingPathComponent("pcr-auto-\(UUID().uuidString.prefix(8))")
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            let socket = directory.appendingPathComponent("s"), token = directory.appendingPathComponent("t")
            try Data("qa-token".utf8).write(to: token)
            listener = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
            let descriptor = listener
            var address = sockaddr_un()
            address.sun_family = sa_family_t(AF_UNIX)
            let bytes = Array(socket.path.utf8CString)
            withUnsafeMutableBytes(of: &address.sun_path) { target in
                bytes.withUnsafeBytes { target.copyBytes(from: $0) }
            }
            let bound = withUnsafePointer(to: &address) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    Darwin.bind(descriptor, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
                }
            }
            try #require(bound == 0 && Darwin.listen(descriptor, 8) == 0)
            let replies = Replies(failCursor: failCursor, pauseCursor: pauseCursor, pauseEvent: pauseEvent,
                stalled: stalled, streaming: streaming, smallOutput: smallOutput)
            self.replies = replies
            server = Task.detached {
                await withTaskGroup(of: Void.self) { group in
                    while !Task.isCancelled {
                        var pending = pollfd(fd: descriptor, events: Int16(POLLIN), revents: 0)
                        guard Darwin.poll(&pending, 1, 50) >= 0 else { break }
                        guard pending.revents & Int16(POLLIN) != 0 else { continue }
                        let connection = Darwin.accept(descriptor, nil, nil)
                        guard connection >= 0 else { break }
                        group.addTask {
                            defer { Darwin.close(connection) }
                            var timeout = timeval(tv_sec: 2, tv_usec: 0), noSignal: Int32 = 1
                            _ = withUnsafePointer(to: &timeout) {
                                Darwin.setsockopt(connection, SOL_SOCKET, SO_RCVTIMEO, $0, socklen_t(MemoryLayout<timeval>.size))
                            }
                            _ = withUnsafePointer(to: &noSignal) {
                                Darwin.setsockopt(connection, SOL_SOCKET, SO_NOSIGPIPE, $0, socklen_t(MemoryLayout<Int32>.size))
                            }
                            var buffer = [UInt8](repeating: 0, count: 8192)
                            let count = Darwin.read(connection, &buffer, buffer.count)
                            guard count > 0, let reply = try? await replies.reply(Data(buffer.prefix(count))) else { return }
                            reply.withUnsafeBytes { bytes in
                                var sent = 0
                                while sent < bytes.count {
                                    let count = Darwin.write(connection, bytes.baseAddress! + sent, bytes.count - sent)
                                    guard count > 0 else { break }
                                    sent += count
                                }
                            }
                        }
                    }
                    group.cancelAll()
                }
            }
            model = AppModel(client: PcrdClient(socketURL: socket, tokenURL: token), windowID: windowID,
                             desktopStateStore: DesktopStateStore(directory: directory.appendingPathComponent("state")))
            model.selectedWorkspaceID = UUID().uuidString
            model.selectedAgent = 1
            model.activeRun = try JSONDecoder().decode(RunSummary.self, from: JSONSerialization.data(withJSONObject: [
                "runId": runID, "status": "running", "workspace": directory.path, "prompt": "Question",
                "createdAt": "2026-09-30T00:00:00Z", "updatedAt": "2026-09-30T00:00:00Z", "config": [:],
                "syncedBack": false, "workspacesDeleted": false, "codexHomesDeleted": false,
                "workerActive": true, "workerAvailable": true, "eventCount": 1, "agents": [],
            ]))
            model.transcripts[1] = AgentTranscript(sourceRunID: runID, sourceAgent: 1, blocks: [block])
        }

        func close() async {
            model.stopWindowObservation()
            _ = model.desktopStateStore.flushPendingWrites()
            await replies.release()
            server.cancel()
            await server.value
            Darwin.close(listener)
            try? FileManager.default.removeItem(at: directory)
            if let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first {
                try? FileManager.default.removeItem(at: support.appendingPathComponent(
                    "Parallel Codex/window-\(windowID.uuidString).v3.json"))
            }
        }
    }
}
