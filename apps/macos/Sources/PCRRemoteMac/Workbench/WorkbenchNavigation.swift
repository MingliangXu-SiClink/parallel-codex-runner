import AppKit
import SwiftUI

enum WorkbenchSection: String, CaseIterable {
    case general, appearance, notifications, accounts, computers, defaults, trash, storage, updates, feedback

    var usesNativeControls: Bool {
        switch self {
        case .general, .appearance, .notifications: return false
        default: return true
        }
    }
}

struct WorkbenchPanel {
    let id = UUID()
    enum Destination { case settings(WorkbenchSection), jump }
    var destination: Destination
    var settingsRow: String?
}

struct ChatAppearance: Codable, Equatable {
    var fontFamily: String?
    var fontSize: Int?
    var codeFontSize: Int?
    var contrast: Int?
    var width: String?
    var linkClick: String?
}

@MainActor
final class ChatAppearancePreferences: ObservableObject {
    static let shared = ChatAppearancePreferences()
    static let fontNames = NSFontManager.shared.availableFontFamilies.sorted { $0.localizedStandardCompare($1) == .orderedAscending }
    @Published private(set) var value: ChatAppearance
    private let defaults: UserDefaults
    private static let key = "ParallelCodex.ChatAppearance"
    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        value = defaults.data(forKey: Self.key).flatMap { try? JSONDecoder().decode(ChatAppearance.self, from: $0) } ?? ChatAppearance()
    }

    func set(_ key: String, to input: Any) {
        var updated = value
        switch (key, input) {
        case ("fontFamily", let font as String) where font == "system" || Self.fontNames.contains(font):
            updated.fontFamily = font == "system" ? nil : font
        case ("width", let width as String) where ["comfortable", "wide", "full"].contains(width):
            updated.width = width == "comfortable" ? nil : width
        case ("linkClick", let behavior as String) where ["actions", "open", "none"].contains(behavior):
            updated.linkClick = behavior == "actions" ? nil : behavior
        case ("fontSize", let size as Int) where (12...20).contains(size): updated.fontSize = size
        case ("codeFontSize", let size as Int) where (10...18).contains(size): updated.codeFontSize = size
        case ("contrast", let contrast as Int) where (50...150).contains(contrast): updated.contrast = contrast
        case ("reset", let reset as Bool) where reset: updated = ChatAppearance()
        default: return
        }
        guard updated != value, let data = try? JSONEncoder().encode(updated) else { return }
        defaults.set(data, forKey: Self.key)
        value = updated
    }
}

extension AppModel {
    var workbenchDialogPresented: Bool {
        if case .jump? = workbenchPanel?.destination { return true }
        return settingsPresented || addAgentsPresented || queuePresented ||
            conversationRenameRequest != nil || conversationDeleteRequest != nil
    }

    var workbenchPresented: Bool {
        workbenchPanel != nil || workbenchDialogPresented || comparisonRequest != nil
    }

    var workbenchSettingsPresented: Bool {
        if case .settings? = workbenchPanel?.destination { return !workbenchDialogPresented }
        return false
    }

    func showAppSettings(_ page: WorkbenchSection = .general, row: String? = nil) {
        guard conversationRenameRequest == nil, conversationDeleteRequest == nil, !settingsPresented, !addAgentsPresented, !queuePresented else { return }
        if workbenchPanel != nil { workbenchPanel?.destination = .settings(page) }
        else { workbenchPanel = WorkbenchPanel(destination: .settings(page)) }
        workbenchPanel?.settingsRow = row
    }

    func showJumpPalette() {
        guard conversationRenameRequest == nil, conversationDeleteRequest == nil, !settingsPresented, !addAgentsPresented, !queuePresented else { return }
        workbenchPanel = WorkbenchPanel(destination: .jump)
    }
}

struct WorkbenchCommands: Commands {
    @FocusedObject private var focused: AppModel?
    let main: AppModel
    let delegate: ParallelCodexAppDelegate
    let reopenMain: () -> Void

    var body: some Commands {
        CommandGroup(replacing: .appSettings) {
            Button(main.appLanguage.text("设置…", "Settings…")) {
                if let target = focused ?? delegate.visibleWorkbenchModel { target.showAppSettings() }
                else { reopenMain(); main.showAppSettings() }
            }.keyboardShortcut(",", modifiers: .command)
        }

    }
}
