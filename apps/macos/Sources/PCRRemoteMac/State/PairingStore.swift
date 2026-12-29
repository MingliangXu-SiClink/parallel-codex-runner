import Combine
import Foundation

/// Mobile QR pairing and computer-to-computer pairing sheet state extracted
/// from AppModel so pairing input/progress only re-renders pairing sheets.
@MainActor
final class PairingStore: ObservableObject {
    @Published var pairingIsLoading = false
    @Published var pairingError: String?
    @Published var machinePairingCode = ""
    @Published var machinePairingInProgress = false
    @Published var machinePairingError: String?
}
