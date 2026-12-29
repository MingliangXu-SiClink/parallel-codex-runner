import Foundation
import Testing
@testable import PCRRemoteMac

@Suite
struct ChatGPTImportIntegrationTests {
    @Test func readingPreservesOriginalMessagesAcrossPages() throws {
        var reading = ChatGPTImportReading()
        try reading.append(.init(pieces: [.init(index: 0, role: "user", text: "first part")],
                                 nextCursor: 1, hasMore: true))
        try reading.append(.init(pieces: [.init(index: 0, role: "user", text: " second part"),
                                          .init(index: 1, role: "assistant", text: "reply")],
                                 nextCursor: 3, hasMore: false))
        #expect(reading.messages.map(\.text) == ["first part second part", "reply"])
        #expect(reading.messages.map(\.role) == ["user", "assistant"])
    }

    @Test func sourceAndPCRTurnsUseOneTranscriptWithoutLosingRepeatedMessages() throws {
        let id = "chatgpt:joined"
        let source = ImportedConversationHistory(conversationID: id, messages: [
            .init(index: 0, role: "user", text: "Same question"),
            .init(index: 1, role: "assistant", text: "Same reply"),
            .init(index: 2, role: "assistant", text: "Same reply")
        ])
        let mirrored = source.blocks.enumerated().map { index, block in
            ResumeHistoryEntry(category: block.kind.rawValue, text: block.text, id: "native-\(index)", turnId: "auto-compact-0")
        }
        let local = [
            ResumeHistoryEntry(category: "user", text: "Same question", id: "real-user", turnId: "turn-1"),
            ResumeHistoryEntry(category: "output", text: "Same reply", id: "real-answer", turnId: "turn-1")
        ]
        let pending = PersistedPromptSubmission(id: "pending", workspaceID: "ws", prompt: "Follow-up",
            settings: RunSettings(), sourceRunID: nil, sourceAgent: nil, resumeSessionID: "NO",
            confirmLargeRun: false, attempt: 0, status: .pending, error: "")
        func messages(_ run: String? = nil, native: [ResumeHistoryEntry] = [],
                      pending: PersistedPromptSubmission? = nil) -> [OrcaConversationPublication.Message] {
            var transcript = AgentTranscript()
            if run != nil { transcript.finalMessage = "Local answer" }
            let input = TranscriptProjectionInput(runID: run, runStatus: nil,
                prompt: run == nil ? "" : "Same question", history: native, transcript: transcript,
                runError: nil, workerError: nil, pendingSubmission: pending, importedHistory: source)
            return OrcaConversationPublication.project(TranscriptFormatter.preparedConversationBlocks(input),
                context: "test", language: .english).messages
        }
        let archiveIDs = (0...2).map { "import:\(id):\($0)" }
        #expect(messages().map(\.id) == archiveIDs)
        #expect(messages().map(\.role) == ["user", "assistant", "assistant"])
        #expect(messages("first").compactMap { $0.blocks.first?.text } ==
            ["Same question", "Same reply", "Same reply", "Same question", "Local answer"])
        #expect(messages(pending: pending).map(\.id) == archiveIDs + ["current-prompt"])
        let continued = messages("resumed", native: mirrored + local)
        #expect(Array(continued.map(\.id).prefix(6)) == archiveIDs + ["real-user", "real-answer", "current-prompt"])
        #expect(continued.count == 7)
        #expect(messages("resumed", native: mirrored + local, pending: pending).compactMap { $0.blocks.first?.text } ==
            ["Same question", "Same reply", "Same reply", "Same question", "Same reply", "Same question", "Local answer", "Follow-up"])
    }

    @Test func clippedContextMatchesOnlyBeforeTheFirstRealTurn() {
        let source = ImportedConversationHistory(conversationID: "chatgpt:long", messages: [
            .init(index: 0, role: "user", text: "Original question"),
            .init(index: 1, role: "assistant", text: "A much longer original answer")
        ])
        let seed = ResumeHistoryEntry(category: "output", text: "longer original", id: "seed", turnId: "auto-compact-0")
        let real = ResumeHistoryEntry(category: "output", text: seed.text, id: "answer", turnId: "turn-2")
        let unrelated = ResumeHistoryEntry(category: "user", text: seed.text, id: "other", turnId: "auto-compact-0")
        #expect(source.removingInjectedPrefix(from: [seed, real, seed]) == [real, seed])
        #expect(source.removingInjectedPrefix(from: [unrelated, real]) == [unrelated, real])
        #expect(source.removingInjectedPrefix(from: [real]) == [real])
    }

    @MainActor @Test func searchAndReopenUseTheScopedMainTranscript() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let model = AppModel(client: PcrdClient(socketURL: dir.appendingPathComponent("socket"),
            tokenURL: dir.appendingPathComponent("token")), windowID: UUID(), desktopStateStore: DesktopStateStore(directory: dir))
        defer { model.stopWindowObservation() }
        let record = ChatGPTImportSummary(conversationId: "chatgpt:saved", sourceId: "source", title: "Saved",
            messageCount: 102, pieceCount: 102, createdAt: "date")
        let source = ImportedConversationHistory(conversationID: record.id, messages: (0..<102).map {
            .init(index: $0, role: $0.isMultiple(of: 2) ? "user" : "assistant", text: "Message \($0)")
        })
        model.selectedWorkspaceID = "first"
        model.selectedConversationID = record.id
        model.workspaceConversations = workspaceConversationsIncludingChatGPTImports([], imports: [record])
        let key = try #require(model.selectedImportedHistoryKey)
        let find = ConversationSearchNavigation(machineID: key.machineID, workspaceID: key.workspaceID,
            conversationID: record.id, query: "Message 101", importedMessageIndex: 101)
        #expect(find.reveal(in: model.importedHistory(for: key)) == nil)
        #expect(find.searchTarget(in: nil) == nil)
        model.importedHistoryCache.setObject(source, forKey: key.cacheKey)
        #expect(model.selectedTranscriptBlocks.map(\.id) == source.blocks.map(\.id))
        let publication = OrcaConversationPublication.project(model.selectedTranscriptBlocks,
            context: "import", language: .english)
        #expect(publication.messages.map(\.id) == source.blocks.map(\.id))
        #expect(publication.messages.count == 102)
        #expect(find.reveal(in: model.importedHistory(for: key))?.id == source.blocks.last?.id)
        #expect(find.searchTarget(in: source)?.query == "Message 101")
        model.selectedWorkspaceID = "another"
        #expect(model.selectedTranscriptBlocks.isEmpty)
        model.selectedWorkspaceID = "first"
        model.selectedAgent = 2
        #expect(model.selectedTranscriptBlocks.map(\.id) == source.blocks.map(\.id))
        #expect(model.resumeHistory.isEmpty)
    }

    @MainActor
    @Test func firstQuestionUsesTheImportedConversationWithoutAnyManualSelection() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("pcrd.sock"),
            tokenURL: directory.appendingPathComponent("pcrd.token")), windowID: UUID(),
            desktopStateStore: DesktopStateStore(directory: directory))
        defer { model.stopWindowObservation() }
        let selection = ChatGPTContextSelection(conversationID: "chatgpt:example", messageIndices: [])
        let original = PersistedPromptSubmission(id: "message-1", workspaceID: "ws", prompt: "New question",
            settings: RunSettings(), sourceRunID: nil, sourceAgent: nil, resumeSessionID: "NO",
            confirmLargeRun: false, attempt: 0, status: .pending, error: "", chatGPTContext: selection)
        let restored = try JSONDecoder().decode(PersistedPromptSubmission.self, from: JSONEncoder().encode(original))
        #expect(restored == original)
        let encode = JSONEncoder()
        encode.keyEncodingStrategy = .convertToSnakeCase
        let body = model.makeRunStartBody(workspaceID: restored.workspaceID, prompt: restored.prompt,
            settings: restored.settings, confirmLargeRun: restored.confirmLargeRun, chatGPTContext: restored.chatGPTContext)
        let fields = try #require(JSONSerialization.jsonObject(with: encode.encode(body)) as? [String: Any])
        #expect(fields["prompt"] as? String == "New question")
        #expect(fields["imported_conversation_id"] as? String == "chatgpt:example")
        #expect(fields["imported_message_indices"] == nil)
        #expect(fields["imported_message_ranges"] == nil)
    }

    @MainActor
    @Test func rangeOnlyLegacyReceiptRetainsItsExplicitEmptyMessageList() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("pcrd.sock"),
            tokenURL: directory.appendingPathComponent("pcrd.token")), windowID: UUID(),
            desktopStateStore: DesktopStateStore(directory: directory))
        defer { model.stopWindowObservation() }
        let saved = Data(#"{"conversationID":"chatgpt:source","messageIndices":[],"messageRanges":[{"index":1,"start":53,"end":134}]}"#.utf8)
        let original = try JSONDecoder().decode(ChatGPTContextSelection.self, from: saved)
        let body = model.makeRunStartBody(workspaceID: "ws", prompt: "Original question", settings: RunSettings(),
            confirmLargeRun: false, chatGPTContext: original)
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        let fields = try #require(JSONSerialization.jsonObject(with: encoder.encode(body)) as? [String: Any])
        #expect(fields["imported_message_indices"] as? [Int] == [])
        #expect(fields["imported_message_ranges"] as? [[String: Int]] == [["index": 1, "start": 53, "end": 134]])
    }

    @Test func importedConversationIsShownWithoutARunAndMergedUnderTheOriginalTitle() throws {
        let record = ChatGPTImportSummary(conversationId: "chatgpt:example", sourceId: "source",
            title: "Original title", messageCount: 2, pieceCount: 2, createdAt: "2026-11-21T17:00:00Z", sourceKind: "codex")
        let records = workspaceConversationsIncludingChatGPTImports([], imports: [record])
        let original = try #require(records.first)
        #expect(original.id == record.id && original.title == record.title && original.runs.isEmpty)
        var workbench = original
        workbench.title = "Title from the latest question"
        let merged = workspaceConversationsIncludingChatGPTImports([workbench], imports: [record])
        #expect(merged == records)
    }

    @MainActor @Test func browsingAProjectUsesItsFreshImportListEvenWhenEmpty() {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("missing.sock"),
            tokenURL: directory.appendingPathComponent("token")), windowID: UUID(),
            desktopStateStore: DesktopStateStore(directory: directory))
        defer { model.stopWindowObservation() }
        let old = ChatGPTImportSummary(conversationId: "chatgpt:example", sourceId: "source", title: "Old title",
            messageCount: 2, pieceCount: 2, createdAt: "", sourceKind: "codex")
        let new = ChatGPTImportSummary(conversationId: old.id, sourceId: "source", title: "Updated title",
            messageCount: 3, pieceCount: 3, createdAt: "", sourceKind: "codex")
        let key = model.machineWorkspaceContextKey(workspaceID: "folder", machineID: "machine")
        model.chatGPTImportsByWorkspace[key] = [old.id: old]
        let rows = model.applyingCachedHistoryTitles(to: [], workspaceID: "folder", machineID: "machine", fetchedImports: [new])
        #expect(rows.map(\.title) == [new.title])
        #expect(model.applyingCachedHistoryTitles(to: [], workspaceID: "folder", machineID: "machine", fetchedImports: []).isEmpty)
    }
}
