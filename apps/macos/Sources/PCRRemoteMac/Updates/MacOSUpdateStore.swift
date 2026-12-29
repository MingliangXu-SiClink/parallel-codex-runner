import Combine
import Foundation

/// Update-check, download, and staged-restart state extracted from AppModel so
/// background update checks never re-render conversation or sidebar views.
@MainActor
final class MacOSUpdateStore: ObservableObject {
    @Published var available: MacOSUpdateInfo? = MacOSPreparedUpdate.restore()?.update
    @Published var checked = false
    @Published var checking = false
    @Published var downloading = false
    @Published var error: String?
    @Published var prepared: MacOSPreparedUpdate? = MacOSPreparedUpdate.restore()
    @Published var reminderDismissed = false
    @Published var restarting = false
    var automaticCheckStarted = false
}
