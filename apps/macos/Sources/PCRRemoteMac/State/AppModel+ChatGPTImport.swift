import Foundation

struct ChatGPTImportTarget: Identifiable {
    var id: String { MachineContextKey.workspace(machineID: target.machineID, workspaceID: workspaceID) }

    let workspaceID: String
    let workspaceName: String
    let target: PcrdRequestTarget
}

@MainActor
extension AppModel {
    var supportsChatGPTImport: Bool {
        (systemCapabilitiesByMachine[currentMachineContextID] ?? systemCapabilities)?
            .supports("chatgpt.import.list") == true
    }

    var supportsCodexConversationImport: Bool {
        (systemCapabilitiesByMachine[currentMachineContextID] ?? systemCapabilities)?
            .supports("codex.import.select") == true
    }

    var chatGPTImportTarget: ChatGPTImportTarget? {
        guard let workspace = selectedWorkspace, supportsChatGPTImport else { return nil }
        return ChatGPTImportTarget(workspaceID: workspace.workspaceId, workspaceName: workspace.name,
            target: client.currentTarget())
    }

    var isStartingImportedChatGPTConversation: Bool {
        guard let selectedConversation else { return false }
        return selectedConversation.chatGPTImport != nil && selectedConversation.runs.isEmpty
    }

    var selectedImportedHistoryKey: ImportedHistoryKey? {
        guard let workspaceID = selectedWorkspaceID, let record = selectedConversation?.chatGPTImport else { return nil }
        return ImportedHistoryKey(machineID: currentMachineContextID, workspaceID: workspaceID, record: record)
    }

    func importedHistory(for key: ImportedHistoryKey?) -> ImportedConversationHistory? {
        guard let key else { return nil }
        if importedHistoryLoad?.key == key, let history = importedHistoryLoad?.history { return history }
        return importedHistoryCache.object(forKey: key.cacheKey)
    }

    var selectedChatGPTContext: ChatGPTContextSelection? {
        guard isStartingImportedChatGPTConversation, let record = selectedConversation?.chatGPTImport else { return nil }
        return ChatGPTContextSelection(conversationID: record.id, messageIndices: [])
    }

    func codexImportArchive(for scope: ChatGPTImportTarget) -> ChatGPTArchiveClient {
        ChatGPTArchiveClient(client: client, target: scope.target, workspaceID: scope.workspaceID)
    }

    func importCodexConversations(_ sessionIDs: [String], into scope: ChatGPTImportTarget) async throws -> CodexImportResult {
        let archive = codexImportArchive(for: scope)
        var imported = 0
        var duplicates = 0
        var records: [ChatGPTImportSummary] = []
        defer { rememberChatGPTImports(records, workspaceID: scope.workspaceID, target: scope.target) }
        for id in sessionIDs {
            try Task.checkCancellation()
            let (record, duplicate) = try await archive.selectCodexSession(id)
            records.append(record)
            if duplicate { duplicates += 1 } else { imported += 1 }
        }
        return CodexImportResult(imported: imported, duplicates: duplicates)
    }

    func loadChatGPTImports(_ scope: ChatGPTImportTarget) async {
        let archive = ChatGPTArchiveClient(client: client, target: scope.target, workspaceID: scope.workspaceID)
        do {
            var cursor: String?
            repeat {
                try Task.checkCancellation()
                let page = try await archive.list(cursor: cursor)
                try Task.checkCancellation()
                rememberChatGPTImports(page.imports, workspaceID: scope.workspaceID, target: scope.target)
                guard page.hasMore else { break }
                guard let next = page.nextCursor, !next.isEmpty, next != cursor else {
                    throw PcrdClientError.invalidResponse
                }
                cursor = next
            } while true
        } catch is CancellationError {
        } catch {
            guard selectedWorkspaceID == scope.workspaceID, client.currentTarget() == scope.target else { return }
            errorMessage = appLanguage.text("无法加载已导入的对话。", "Could not load imported conversations.")
        }
    }

    func mergeChatGPTImports(_ conversations: [WorkspaceConversationSummary], workspaceID: String,
                            machineID: String) -> [WorkspaceConversationSummary] {
        let key = machineWorkspaceContextKey(workspaceID: workspaceID, machineID: machineID)
        guard let imports = chatGPTImportsByWorkspace[key], !imports.isEmpty else { return conversations }
        return workspaceConversationsIncludingChatGPTImports(conversations, imports: Array(imports.values))
    }

    private func rememberChatGPTImports(_ imports: [ChatGPTImportSummary], workspaceID: String,
                                       target: PcrdRequestTarget) {
        guard !imports.isEmpty else { return }
        let key = machineWorkspaceContextKey(workspaceID: workspaceID, machineID: target.machineID)
        var changed = false
        for record in imports where chatGPTImportsByWorkspace[key]?[record.id] != record {
            chatGPTImportsByWorkspace[key, default: [:]][record.id] = record
            changed = true
        }
        guard changed else { return }
        guard selectedWorkspaceID == workspaceID, client.currentTarget() == target else { return }
        let next = applyingCachedHistoryTitles(to: workspaceConversations,
                                              workspaceID: workspaceID, machineID: target.machineID)
        if next != workspaceConversations { workspaceConversations = next }
        if activeRun != nil, isStartingImportedChatGPTConversation {
            // A saved import may have become known after bootstrap loaded the
            // workspace head. Reopen only the current destination.
            guard let id = selectedConversationID else { return }
            Task { await self.selectConversation(id) }
        }
    }

    func loadImportedHistory(_ key: ImportedHistoryKey) async {
        guard !Task.isCancelled, selectedImportedHistoryKey == key else { return }
        if let history = importedHistory(for: key) {
            if importedHistoryLoad?.key != key { importedHistoryLoad = ImportedHistoryLoad(key: key, history: history) }
            return
        }
        var load = ImportedHistoryLoad(key: key)
        importedHistoryLoad = load
        let archive = ChatGPTArchiveClient(client: client, target: client.currentTarget(), workspaceID: key.workspaceID)
        do {
            var reading = ChatGPTImportReading()
            repeat {
                let page = try await archive.messages(conversationID: key.record.id, cursor: reading.nextCursor)
                try Task.checkCancellation()
                guard importedHistoryLoad?.id == load.id, selectedImportedHistoryKey == key else { return }
                try reading.append(page)
            } while reading.hasMore
            guard reading.messages.count == key.record.messageCount, reading.nextCursor == key.record.pieceCount else {
                throw PcrdClientError.invalidResponse
            }
            let history = ImportedConversationHistory(conversationID: key.record.id, messages: reading.messages)
            importedHistoryCache.setObject(history, forKey: key.cacheKey, cost: history.cost)
            load.history = history
            importedHistoryLoad = load
        } catch is CancellationError {
        } catch {
            guard !Task.isCancelled, importedHistoryLoad?.id == load.id, selectedImportedHistoryKey == key else { return }
            load.error = appLanguage.userMessage(for: error)
            importedHistoryLoad = load
        }
    }

    func searchImportedChatGPTConversations(_ query: String, workspaceID: String,
                                            target: PcrdRequestTarget, token: UUID) async {
        guard supportsChatGPTImport else { return }
        let archive = ChatGPTArchiveClient(client: client, target: target, workspaceID: workspaceID)
        do {
            var cursor: String?
            repeat {
                let page = try await archive.search(query: query, cursor: cursor)
                try Task.checkCancellation()
                guard conversationSearchGeneration == token, client.currentTarget() == target,
                      selectedWorkspaceID == workspaceID else { return }
                rememberChatGPTImports(page.matches.map(\.import), workspaceID: workspaceID, target: target)
                for match in page.matches {
                    chatGPTSearchExcerpts[match.import.id] = match.excerpt
                    if let index = match.messageIndex { chatGPTSearchMessageIndices[match.import.id] = index }
                }
                guard page.hasMore else { break }
                guard let next = page.nextCursor, !next.isEmpty, next != cursor else {
                    throw PcrdClientError.invalidResponse
                }
                cursor = next
            } while true
        } catch is CancellationError {
        } catch {
            if conversationSearchGeneration == token, selectedWorkspaceID == workspaceID,
               client.currentTarget() == target, conversationSearchError == nil {
                conversationSearchError = appLanguage.userMessage(for: error)
            }
        }
    }
}

func workspaceConversationsIncludingChatGPTImports(
    _ conversations: [WorkspaceConversationSummary], imports: [ChatGPTImportSummary]
) -> [WorkspaceConversationSummary] {
    let importsByID = Dictionary(uniqueKeysWithValues: imports.map { ($0.id, $0) })
    let existing = Set(conversations.map(\.id))
    let linked = conversations.map { conversation in
        guard let imported = importsByID[conversation.id] else { return conversation }
        var updated = conversation
        updated.chatGPTImport = imported
        updated.title = imported.title
        return updated
    }
    let unlinked = imports.filter { !existing.contains($0.id) }.map { imported in
        WorkspaceConversationSummary(id: imported.id, title: imported.title, runs: [],
                                     resumeSession: nil, chatGPTImport: imported)
    }
    let combined = linked + unlinked
    let dates = Dictionary(uniqueKeysWithValues: combined.map {
        ($0.id, parseInternetDate($0.updatedAt) ?? .distantPast)
    })
    return combined.sorted {
        let left = dates[$0.id] ?? .distantPast
        let right = dates[$1.id] ?? .distantPast
        return left != right ? left > right : $0.id > $1.id
    }
}
