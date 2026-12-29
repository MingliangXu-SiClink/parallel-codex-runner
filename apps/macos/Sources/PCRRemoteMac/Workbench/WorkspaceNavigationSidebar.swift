import SwiftUI

private func workspaceActivityPreview(_ text: String?) -> String {
    guard let text else { return "" }
    let markers = CharacterSet(charactersIn: "#*\t >")
    for line in text.prefix(640).split(whereSeparator: \.isNewline) {
        let value = String(line).trimmingCharacters(in: markers)
        guard !value.isEmpty, !value.hasPrefix("```"), !value.hasPrefix("!["), !value.hasPrefix("data:image/") else { continue }
        return String(value.prefix(110))
    }
    return ""
}

struct OrcaSidebarState: Encodable, Equatable {
    struct Row: Encodable, Equatable {
        let id, title: String
        var detail: String = ""
        var updated: String?
        var model: String?
        var signal: String?
        var status: String?
        var pinned = false
        var busy = false
    }
    let machine: String
    let selectedProject, selectedChat: String?
    let projects, chats, computers: [Row]
    let canAdd, canImport, canCreate, switchingMachine, canUndo: Bool
    let projectsNotice, chatsNotice, connectionError: String?
    let searchRequest: Int
    let query: String
}

struct WorkspaceNavigationSidebar: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var conversations: ConversationRunState
    @Environment(\.colorScheme) private var colorScheme
    @Binding var workspacePendingRemoval: RemoteWorkspace?
    let searchRequestSequence: Int
    @State private var searchText = ""
    @State private var chatGPTImportScope: ChatGPTImportTarget?
    @AppStorage(WorkspaceSidebarOrder.defaultsKey) private var workspaceOrderData = Data()
    @AppStorage("parallel-codex.macos.pinned-conversations-v1") private var pinnedConversationPayload = ""

    var body: some View {
        OrcaSurface { resources, failed in
            WorkbenchWebView(resources: resources, state: snapshot, onAction: handle, onFailure: failed, readProject: readProject)
        }
        .background(ParallelCodexVisualStyle.sidebar)
        .sheet(item: $chatGPTImportScope) { scope in
            let archive = model.codexImportArchive(for: scope)
            CodexConversationPicker(
                language: model.appLanguage,
                workspaceName: scope.workspaceName,
                load: { try await archive.codexCatalog(query: $0, cursor: $1) },
                preview: { try await archive.codexPreview(sessionID: $0, cursor: $1) },
                onImport: { try await model.importCodexConversations($0, into: scope) }
            )
        }
        .onAppear { rememberNewWorkspaces() }
        .onChange(of: model.workspaces.map(\.workspaceId)) { _ in rememberNewWorkspaces() }
        .onChange(of: model.currentMachineContextID) { _ in searchText = ""; rememberNewWorkspaces() }
        .onChange(of: model.selectedWorkspaceID) { _ in searchText = "" }
        .task(id: [model.currentMachineContextID, model.selectedWorkspaceID ?? "", searchText]) {
            await model.searchSavedConversationText(searchText)
        }
    }

    private var snapshot: WorkbenchSnapshot {
        let l = model.appLanguage
        let machine = model.currentMachineContextID
        var state = WorkbenchSnapshot(route: "sidebar", token: machine + "/" + (model.selectedWorkspaceID ?? ""),
            page: "", locale: l.rawValue, dark: colorScheme == .dark)
        state.textScale = model.appTextSize.transcriptScale
        let names = Dictionary(grouping: model.workspaces, by: \.name)
        let projects = orderedWorkspaces.map { workspace in
            var title = workspace.name
            if (names[title]?.count ?? 0) > 1 {
                let parent = URL(fileURLWithPath: workspace.path).deletingLastPathComponent().lastPathComponent
                if !parent.isEmpty { title += " — " + parent }
            }
            return OrcaSidebarState.Row(id: workspace.workspaceId, title: title, detail: workspace.path,
                status: statusText(workspace), busy: ExecutionActivityState.isProcessing(workspace: workspace,
                    hasPendingSubmission: model.promptSubmissionStatus(for: workspace.workspaceId) != nil,
                    connectionConfirmed: model.daemonOnline && model.connectionErrorMessage == nil &&
                        model.selectedMachine?.online != false && !model.machineSelectionInProgress))
        }
        let query = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
        let chats = conversations.workspaceConversations.compactMap { chat -> OrcaSidebarState.Row? in
            let excerpt = query.isEmpty ? nil : model.searchExcerpt(chat, query: query)
            guard query.isEmpty || excerpt != nil || model.workspaceConversationMatchesSearch(chat, query: query) else { return nil }
            return row(chat, workspaceID: model.selectedWorkspaceID ?? "", excerpt: excerpt)
        }
        let emptyProjects: String? = !projects.isEmpty ? nil : model.connectionLoading ? l.text("正在加载工作区", "Loading workspaces")
            : model.selectedMachine?.online == false ? l.text("设备未连接", "Computer offline")
            : model.workspaceDirectoryLoaded ? l.text("暂无工作区", "No workspaces") : l.text("工作区暂时无法加载", "Workspaces unavailable")
        let chatNotice = (!query.isEmpty ? model.conversationSearchError : nil) ?? (chats.isEmpty ?
            (conversations.conversationIndexLoading || model.conversationSearchLoading ? l.text("正在加载对话", "Loading conversations")
             : query.isEmpty ? l.text("还没有对话", "No conversations yet") : l.text("没有匹配的对话", "No matching conversations")) : nil)
        state.sidebar = .init(machine: machine, selectedProject: model.selectedWorkspaceID,
            selectedChat: conversations.selectedConversationID, projects: projects, chats: chats,
            computers: model.machines.map { .init(id: $0.deviceId, title: $0.name, detail: $0.online == false ? l.text("离线", "Offline") : "") },
            canAdd: model.selectedMachine != nil && model.selectedMachine?.online != false,
            canImport: model.supportsCodexConversationImport && model.daemonOnline,
            canCreate: model.selectedWorkspaceID != nil && model.newConversationBlockReason == nil,
            switchingMachine: model.machineSelectionInProgress,
            canUndo: model.lastDeletedConversation.map { model.isCurrentMachine($0.machineID) && $0.workspaceID == model.selectedWorkspaceID } ?? false,
            projectsNotice: emptyProjects, chatsNotice: chatNotice, connectionError: model.connectionErrorMessage ?? model.statusRefreshErrorMessage,
            searchRequest: searchRequestSequence, query: query)
        return state
    }

    private func row(_ chat: WorkspaceConversationSummary, workspaceID: String, excerpt: String? = nil) -> OrcaSidebarState.Row {
        let l = model.appLanguage
        let status = chat.latestRun.map { ConversationRunPresentation.make(run: $0).navigationLabel(language: l) }
        let run = chat.latestRun
        let agent = run.flatMap { run in
            run.agents.first { $0.agent == run.finalizedAgent } ?? run.agents.first { $0.isRunning } ?? run.agents.first
        }
        let preview = workspaceActivityPreview(chat.opensResumeHistory ? chat.resumeSession?.preview : run?.prompt)
        let detail = excerpt ?? (preview.isEmpty ? (status ?? "") : preview)
        let connected = model.daemonOnline && model.connectionErrorMessage == nil && !model.machineSelectionInProgress
        let signal = agent.map { OrcaWorkspaceTabs.dotState($0, live: connected && run?.isWorking == true) }
        return .init(id: chat.id, title: localizedConversationTitle(chat.title, language: l),
            detail: detail, updated: chat.updatedAt, model: run?.config.model ?? chat.resumeSession?.model,
            signal: signal, status: status,
            pinned: pinnedConversationKeys.contains(pinKey(chat, workspaceID: workspaceID)), busy: !chat.opensResumeHistory && chat.latestRun?.isWorking == true && model.daemonOnline)
    }

    private func readProject(_ id: String) async throws -> [OrcaSidebarState.Row] {
        let target = model.client.currentTarget()
        guard let workspace = model.workspaces.first(where: { $0.workspaceId == id }) else { throw CancellationError() }
        let chats = try await model.sidebarConversations(workspace, target: target)
        guard target == model.client.currentTarget(), model.workspaces.contains(where: { $0.workspaceId == id }) else { throw CancellationError() }
        return chats.map { row($0, workspaceID: id) }
    }

    private func handle(_ payload: [String: Any]) async throws {
        guard let action = payload["action"] as? String,
              payload["token"] as? String == model.currentMachineContextID + "/" + (model.selectedWorkspaceID ?? "") else { return }
        switch action {
        case "settings": model.showAppSettings()
        case "jump": model.showJumpPalette()
        case "add": await model.openBrowser()
        case "pair": model.machinePairingPresented = true
        case "machine":
            if let id = payload["id"] as? String, model.machines.contains(where: { $0.deviceId == id }) { await model.selectMachine(id) }
        case "search": searchText = payload["query"] as? String ?? ""
        case "undo":
            if let record = model.lastDeletedConversation, model.isCurrentMachine(record.machineID),
               record.workspaceID == model.selectedWorkspaceID { try model.restoreDeletedConversation(record) }
        case "dismissUndo": model.lastDeletedConversation = nil
        default:
            guard let id = payload["project"] as? String, let workspace = model.workspaces.first(where: { $0.workspaceId == id }) else { return }
            if action == "remove" { workspacePendingRemoval = workspace; return }
            if action == "move", let target = payload["target"] as? String {
                moveWorkspace(id, relativeTo: target, after: payload["after"] as? Bool == true)
                return
            }
            let chatID = payload["id"] as? String
            if action == "prefetch" {
                if id == model.selectedWorkspaceID, let chat = conversations.workspaceConversations.first(where: { $0.id == chatID }) {
                    model.prefetchConversationOnHover(chat)
                }
                return
            }
            let machine = model.currentMachineContextID
            if id != model.selectedWorkspaceID {
                guard workspace.available || model.workspaceDirectoryIsCached || !workspace.lastRunId.isEmpty else {
                    workspacePendingRemoval = workspace; return
                }
                await model.selectWorkspace(id)
            }
            guard machine == model.currentMachineContextID, id == model.selectedWorkspaceID else { return }
            switch action {
            case "project": break
            case "new": await model.beginNewConversation()
            case "import":
                if model.supportsCodexConversationImport && model.daemonOnline { chatGPTImportScope = model.chatGPTImportTarget }
            default:
                guard let chat = conversations.workspaceConversations.first(where: { $0.id == chatID }) else { return }
                switch action {
                case "chat":
                    if searchText.isEmpty { await model.selectConversation(chat.id) }
                    else { await model.openConversationSearchResult(chat, query: searchText) }
                case "renameInline":
                    guard let title = payload["title"] as? String else { return }
                    try await model.renameConversation(.init(machineID: machine, workspaceID: id, conversation: chat), title: title)
                case "pin": togglePinned(chat)
                case "delete": model.requestConversationDelete(chat)
                default: break
                }
            }
        }
    }

    private var orderedWorkspaces: [RemoteWorkspace] {
        let byID = Dictionary(uniqueKeysWithValues: model.workspaces.map { ($0.workspaceId, $0) })
        return WorkspaceSidebarOrder(data: workspaceOrderData)
            .orderedIDs(model.workspaces.map(\.workspaceId), machine: model.currentMachineContextID)
            .compactMap { byID[$0] }
    }

    private func moveWorkspace(_ source: String, relativeTo target: String, after: Bool) {
        var order = WorkspaceSidebarOrder(data: workspaceOrderData)
        order.move(source, relativeTo: target, after: after,
                   available: model.workspaces.map(\.workspaceId), machine: model.currentMachineContextID)
        workspaceOrderData = order.data
    }

    private func rememberNewWorkspaces() {
        var order = WorkspaceSidebarOrder(data: workspaceOrderData)
        let previous = order
        order.includeNewWorkspaces(model.workspaces.map(\.workspaceId), machine: model.currentMachineContextID)
        if order != previous { workspaceOrderData = order.data }
    }

    private func statusText(_ workspace: RemoteWorkspace) -> String? {
        if model.workspaceDirectoryIsCached {
            return model.appLanguage.text("已保存的工作区 · 状态未核实", "Saved workspace · status not verified")
        }
        guard workspace.available else {
            return model.appLanguage.text(
                "文件夹已移动或不可访问",
                "Folder moved or unavailable"
            )
        }
        if let promptStatus = model.promptSubmissionStatus(for: workspace.workspaceId) {
            switch promptStatus {
            case .pending: return model.appLanguage.text("正在发送", "Sending")
            case .retrying: return model.appLanguage.text("正在发送", "Sending")
            case .checkingReceipt: return model.appLanguage.text("正在确认发送", "Checking delivery")
            case .receiptUnresolved: return model.appLanguage.text("消息已保留", "Message retained")
            case .waitingForPreviousTurn: return model.appLanguage.text("等待上一轮收尾", "Waiting for previous turn")
            case .opening: return model.appLanguage.text("正在打开", "Opening")
            case .openingFailed: return model.appLanguage.text("已发送", "Sent")
            case .awaitingConfirmation:
                return model.appLanguage.text("等待容量确认", "Storage confirmation needed")
            case .failed: return model.appLanguage.text("发送失败", "Not sent")
            }
        }
        return workspace.runStatusLabel(language: model.appLanguage)
    }

    private var pinnedConversationKeys: Set<String> {
        Set(pinnedConversationPayload.split(separator: "\n").map(String.init))
    }

    private func pinKey(_ conversation: WorkspaceConversationSummary, workspaceID: String? = nil) -> String {
        let machineID = model.selectedMachineID ?? "local"
        let workspaceID = workspaceID ?? model.selectedWorkspaceID ?? "unknown"
        return "\(machineID)\u{1f}\(workspaceID)\u{1f}\(conversation.id)"
    }

    private func togglePinned(_ conversation: WorkspaceConversationSummary) {
        var keys = pinnedConversationKeys
        let key = pinKey(conversation)
        if keys.remove(key) == nil { keys.insert(key) }
        pinnedConversationPayload = keys.sorted().joined(separator: "\n")
    }
}
