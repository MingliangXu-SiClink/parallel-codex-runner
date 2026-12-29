import Foundation
import Testing
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct WorkbenchPreferencesTests {
    @Test func conversationAppearanceRoundTripsAndResetsAcrossWindows() throws {
        let suite = "PCR.Workbench.Tests." + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let preferences = ChatAppearancePreferences(defaults: defaults)
        preferences.set("width", to: "full")
        preferences.set("fontSize", to: 17)
        preferences.set("codeFontSize", to: 14)
        preferences.set("contrast", to: 125)
        preferences.set("fontSize", to: 29)
        preferences.set("width", to: "invalid")
        let saved = ChatAppearancePreferences(defaults: defaults)
        #expect(saved.value == ChatAppearance(fontSize: 17, codeFontSize: 14, contrast: 125, width: "full"))
        saved.set("reset", to: true)
        #expect(ChatAppearancePreferences(defaults: defaults).value == ChatAppearance())
    }

    @Test func settingsStayWithTheWindowAndRespectPresentedDialogs() {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        func window() -> AppModel {
            let id = UUID()
            return AppModel(client: PcrdClient(socketURL: folder.appendingPathComponent("unused.sock"),
                tokenURL: folder.appendingPathComponent("unused.token")), windowID: id,
                desktopStateStore: DesktopStateStore(windowID: id, directory: folder))
        }
        let first = window(), second = window()
        second.showAppSettings(.accounts)
        let pageID = second.workbenchPanel?.id
        second.showAppSettings(.appearance)
        #expect(second.workbenchPanel?.id == pageID)
        #expect(!first.workbenchPresented)
        #expect(second.workbenchPresented)
        #expect(!second.workbenchDialogPresented)
        first.queuePresented = true
        first.showJumpPalette()
        first.showAppSettings()
        #expect(first.workbenchPanel == nil)
        #expect(first.queuePresented)
        #expect(first.workbenchDialogPresented)
        second.showJumpPalette()
        #expect(second.workbenchDialogPresented)
        second.showAppSettings(.accounts)
        #expect(!second.workbenchDialogPresented)
    }
}
