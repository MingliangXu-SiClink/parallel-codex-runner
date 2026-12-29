import AppKit
import SwiftUI

struct WorkbenchOverlay: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var conversations: ConversationRunState
    @Environment(\.colorScheme) private var colorScheme
    @ObservedObject private var appearance = ChatAppearancePreferences.shared
    @State private var nativeSlot: (token: String, page: String, rect: CGRect)?
    @FocusState private var nativeFocus: Bool
    @State private var saving: String?

    private var state: WorkbenchSnapshot? {
        let l = model.appLanguage
        func base(_ kind: String, _ token: String, _ page: String = "") -> WorkbenchSnapshot {
            WorkbenchSnapshot(route: kind, token: token, page: page, locale: l.rawValue, dark: colorScheme == .dark)
        }
        if let r = model.conversationRenameRequest {
            var state = base("rename", r.id.uuidString)
            state.title = r.conversation.title
            return state
        }
        if let r = model.conversationDeleteRequest {
            var state = base("delete", r.id.uuidString)
            state.title = localizedConversationTitle(r.conversation.title, language: l)
            let current = conversationMatchingNavigationID(r.conversation.id, in: conversations.workspaceConversations) ?? r.conversation
            state.blockReason = model.conversationDeleteBlockReason(current)
            return state
        }
        let scope = model.currentMachineContextID + "/" + (model.selectedWorkspaceID ?? "")
        if model.settingsPresented {
            var state = base("run", "run/" + scope)
            state.title = model.selectedWorkspace?.name ?? AppIdentity.productName
            return state
        }
        if model.queuePresented {
            var state = base("queue", "queue/" + scope + "/" + model.followUpQueueContext)
            state.title = model.selectedConversation.map { localizedConversationTitle($0.title, language: l) } ?? model.selectedWorkspace?.name ?? ""
            return state
        }
        if model.addAgentsPresented {
            var state = base("add", "add/" + scope + "/" + (model.activeRun?.runId ?? ""))
            state.count = model.additionalAgentCount
            state.maximum = model.effectiveMaximumAgentCount
            if model.activeRun?.mayAddAgents != true {
                state.blockReason = l.text("当前轮次无法追加 Agent。", "Candidates cannot be added to this run.")
            }
            return state
        }
        guard let panel = model.workbenchPanel else { return nil }
        let token = panel.id.uuidString + "/" + model.currentMachineContextID
        var state: WorkbenchSnapshot
        switch panel.destination {
        case .jump:
            state = base("jump", token + "/" + (model.selectedWorkspaceID ?? ""))
            state.conversations = conversations.workspaceConversations.map {
                .init(id: $0.id, title: localizedConversationTitle($0.title, language: l), detail: model.selectedWorkspace?.name ?? "", projectId: model.selectedWorkspaceID)
            }
        case .settings(let page):
            state = base("settings", token, page.rawValue)
            state.choices = [
                "language": preference(model.appLanguage, AppLanguage.allCases) { $0.title },
                "theme": preference(model.appColorMode, AppColorMode.allCases) { $0.title(language: l) },
                "accent": preference(model.appAccentColor, AppAccentColor.allCases) { $0.title(language: l) },
                "textSize": preference(model.appTextSize, AppTextSize.allCases) { $0.title(language: l) }
            ]
            state.completion = model.completionNotificationsEnabled
            state.expandWork = model.workExpandedByDefault
            state.settingsRow = panel.settingsRow
            state.chat = appearance.value
            state.textScale = model.appTextSize.transcriptScale
            if page == .appearance { state.fonts = ChatAppearancePreferences.fontNames }
        }
        state.projects = model.workspaces.map { .init(id: $0.workspaceId, title: $0.name, detail: $0.path) }
        return state
    }

    private func preference<T: RawRepresentable>(_ selected: T, _ options: [T],
                                                _ label: (T) -> String) -> WorkbenchSnapshot.Preference where T.RawValue == String {
        .init(value: selected.rawValue, options: options.map { .init(value: $0.rawValue, label: label($0)) })
    }

    var body: some View {
        if let state {
            GeometryReader { geometry in
                ZStack(alignment: .topLeading) {
                    if state.route == "settings" {
                        Color(nsColor: .windowBackgroundColor).ignoresSafeArea()
                    }
                    OrcaSurface(close: close) { resources, failed in
                        ZStack(alignment: .topLeading) {
                        WorkbenchWebView(resources: resources, state: state, onAction: handle, onFailure: { nativeSlot = nil; failed() })
                        if let slot = nativeSlot, slot.token == state.token, slot.page == (state.route == "settings" ? state.page : state.route) {
                            let bounds = CGRect(origin: .zero, size: geometry.size)
                            let rect = slot.rect.intersection(bounds)
                            if !rect.isNull && !rect.isEmpty {
                                nativeContent(state)
                                    .frame(maxWidth: 800, maxHeight: .infinity)
                                    .frame(width: rect.width, height: rect.height)
                                    .scrollContentBackground(.hidden)
                                    .clipShape(RoundedRectangle(cornerRadius: state.route == "settings" ? 0 : 9))
                                    .position(x: rect.midX, y: rect.midY)
                                    .focusable().focused($nativeFocus).focusSection()
                                    .onExitCommand { close() }
                            }
                        }
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder private func nativeContent(_ state: WorkbenchSnapshot) -> some View {
        if state.route == "run" { RunSettingsView(showsHeader: false) }
        else if state.route == "queue" { FollowUpQueueView(showsHeader: false) }
        else if let page = WorkbenchSection(rawValue: state.page) { nativePage(page) }
    }

    @ViewBuilder private func nativePage(_ page: WorkbenchSection) -> some View {
        switch page {
        case .accounts: Form { CodexAccountSection(model: model) }.formStyle(.grouped)
        case .computers: ComputerSettingsView()
        case .defaults: GeneralConversationSettingsView()
        case .storage: StorageManagementView()
        case .updates: Form { SoftwareUpdateSection(updates: model.updateStore) }.formStyle(.grouped)
        case .feedback: FeedbackSettingsView()
        case .trash: ConversationTrashView(store: model.conversationTrash, embedded: true)
        default: AppPreferencesView()
        }
    }

    private func close() {
        guard saving == nil else { return }
        if model.conversationRenameRequest != nil { model.conversationRenameRequest = nil }
        else if model.conversationDeleteRequest != nil { model.conversationDeleteRequest = nil }
        else if model.settingsPresented { NSApp.keyWindow?.makeFirstResponder(nil); model.dismissRunSettings() }
        else if model.queuePresented { Task { await model.cancelFollowUpQueueEditing() } }
        else if model.addAgentsPresented { model.addAgentsPresented = false }
        else { model.workbenchPanel = nil }
    }

    @MainActor private func handle(_ message: [String: Any]) async throws {
        guard let current = state, let token = message["token"] as? String, token == current.token,
              let action = message["action"] as? String else { return }
        let id = message["id"] as? String ?? ""
        switch (current.route, action) {
        case (_, "close"): close()
        case ("settings", "focusNative"), ("run", "focusNative"), ("queue", "focusNative"):
            if nativeSlot?.token == token { nativeFocus = true }
        case ("run", "slot"), ("queue", "slot"), ("settings", "slot"):
            guard let name = message["page"] as? String,
                  current.route == "settings" ? (name == current.page && WorkbenchSection(rawValue: name)?.usesNativeControls == true) : name == current.route,
                  let x = message["x"] as? Double, let y = message["y"] as? Double,
                  let w = message["width"] as? Double, let h = message["height"] as? Double,
                  [x,y,w,h].allSatisfy({ $0.isFinite && $0 >= 0 }) else { return }
            let rect = CGRect(x: x, y: y, width: w, height: h)
            if nativeSlot?.token != token || nativeSlot?.page != name || nativeSlot?.rect != rect { nativeSlot = (token, name, rect) }
        case ("settings", "section"):
            if let page = WorkbenchSection(rawValue: id) { model.showAppSettings(page) }
            else if id.hasPrefix("project/") { await openProject(String(id.dropFirst(8)), editSettings: true) }
        case ("settings", "preference"):
            guard let key = message["key"] as? String, let value = message["value"] else { return }
            applyPreference(key, value, page: current.page)
        case ("settings", "systemNotifications") where current.page == "notifications":
            if let url = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension") { NSWorkspace.shared.open(url) }
        case ("jump", "jump"):
            switch message["kind"] as? String {
            case "setting": if let page = WorkbenchSection(rawValue: id) { model.showAppSettings(page) }
            case "project": await openProject(id, editSettings: false)
            case "conversation":
                if let conversation = conversationMatchingNavigationID(id, in: conversations.workspaceConversations) {
                    close(); await model.selectConversation(conversation.id)
                }
            default: break
            }
        case ("add", "add"):
            guard model.addAgentsPresented, model.activeRun?.mayAddAgents == true,
                  let count = message["count"] as? Int, (1...max(1, model.effectiveMaximumAgentCount)).contains(count) else { return }
            model.additionalAgentCount = count
            await model.addMoreAgents()
        case ("rename", "confirm"):
            guard saving == nil, let request = model.conversationRenameRequest,
                  let title = message["name"] as? String else { return }
            saving = token
            defer { saving = nil }
            try await model.renameConversation(request, title: title)
            if model.conversationRenameRequest?.id == request.id { model.conversationRenameRequest = nil }
        case ("delete", "confirm"):
            guard let request = model.conversationDeleteRequest else { return }
            try model.deleteConversation(request)
            model.conversationDeleteRequest = nil
        default: break
        }
    }

    @MainActor private func openProject(_ id: String, editSettings: Bool) async {
        guard model.workspaces.contains(where: { $0.workspaceId == id }) else { return }
        let machine = model.currentMachineContextID
        let panel = model.workbenchPanel?.id
        if !editSettings { close() }
        await model.selectWorkspace(id)
        if editSettings, model.workbenchPanel?.id == panel, model.currentMachineContextID == machine, model.selectedWorkspaceID == id {
            close()
            model.settingsPresented = true
        }
    }

    private func applyPreference(_ key: String, _ value: Any, page: String) {
        let string = value as? String ?? ""
        switch (page, key) {
        case ("general", "language"): if let v = AppLanguage(rawValue: string) { model.setAppLanguage(v) }
        case ("general", "theme"): if let v = AppColorMode(rawValue: string) { model.setAppColorMode(v) }
        case ("general", "accent"): if let v = AppAccentColor(rawValue: string) { model.setAppAccentColor(v) }
        case ("general", "textSize"): if let v = AppTextSize(rawValue: string) { model.setAppTextSize(v) }
        case ("notifications", "completion"): if let v = value as? Bool { model.setCompletionNotificationsEnabled(v) }
        case ("appearance", "expandWork"): if let v = value as? Bool { model.setWorkExpandedByDefault(v) }
        case ("appearance", _): appearance.set(key, to: value)
        default: break
        }
    }
}
