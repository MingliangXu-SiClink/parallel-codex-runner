import Foundation

/// A missing response does not imply that the daemon failed to start a turn.
/// Only the original command and payload may participate in reconciliation.
enum PromptReceiptDecision {
    case useResult(RunStartResponse)
    case sendOriginal
    case reject(PromptCommandReceipt)
    case wait(PersistedPromptSubmission, Duration)

    /// A nil receipt means this daemon does not implement commands.get.
    /// Network, authentication and decoding failures must remain errors.
    static func resolve(
        _ receipt: PromptCommandReceipt?,
        for submission: PersistedPromptSubmission,
        unsupportedCount: Int,
        now: Date = Date()
    ) throws -> Self {
        let replayWindowOpen = submission.firstAttemptAt.map {
            let age = now.timeIntervalSince($0)
            return age >= 0 && age < 29 * 24 * 60 * 60
        } ?? false
        let mayRetrySameCommand = replayWindowOpen && (
            [.pending, .retrying, .waitingForPreviousTurn].contains(submission.status)
                || submission.needsConnectionRecovery
        )
        var held = submission
        held.status = .receiptUnresolved
        held.receiptUncertain = true
        held.retryRequiresNewCommandID = false
        if !replayWindowOpen {
            held.errorCode = submission.firstAttemptAt == nil ? "receipt_date_unknown" : "receipt_expired"
        }

        guard let receipt else {
            if mayRetrySameCommand { return .sendOriginal }
            if replayWindowOpen { held.errorCode = "receipt_lookup_unsupported" }
            // A pre-events daemon cannot signal that it was upgraded. Probe only
            // the receipt, with a bounded burst followed by the old idle rate.
            let delays = [2, 5, 15, 60]
            return .wait(held, .seconds(delays[min(max(0, unsupportedCount), delays.count - 1)]))
        }
        switch receipt.status {
        case "completed":
            guard let result = receipt.result else { throw PcrdClientError.invalidResponse }
            return .useResult(result)
        case "rejected":
            return .reject(receipt)
        case "processing" where receipt.recoveryOwnedByDaemon == true,
             "retryable" where receipt.recoveryOwnedByDaemon == true:
            held.status = .waitingForPreviousTurn
            held.errorCode = "pcr_operation_pending"
            held.error = ""
            return .wait(held, .seconds(2))
        case "retryable":
            // An exact, authenticated preflight receipt is independent of age.
            return .sendOriginal
        case "not_found" where mayRetrySameCommand:
            if let store = submission.receiptStoreID, !store.isEmpty, store == receipt.receiptStoreId {
                return .sendOriginal
            }
        default:
            break
        }
        return .wait(held, .seconds(60))
    }
}

/// The receipt request and its backoff are separate. A capability transition
/// may interrupt a timer, never the request or the owning delivery task.
@MainActor
final class PromptReceiptRecovery {
    private var revisions: [String: UInt64] = [:]
    private var timers: [UUID: (machineID: String, delay: InterruptibleDelay)] = [:]

    func revision(for machineID: String) -> UInt64 {
        revisions[machineID, default: 0]
    }

    func didVerify(_ current: SystemCapabilities, replacing previous: SystemCapabilities?, on machineID: String) {
        guard current.supports("commands.get"),
              previous?.supports("commands.get") != true
                || current.commandReceiptStoreId != previous?.commandReceiptStoreId else { return }
        revisions[machineID, default: 0] &+= 1
        for timer in timers.values where timer.machineID == machineID {
            timer.delay.wake()
        }
    }

    func wait(_ delay: Duration, on machineID: String, since observedRevision: UInt64) async {
        // The upgrade may have happened while commands.get was still in flight.
        guard !Task.isCancelled, observedRevision == revision(for: machineID) else { return }
        let id = UUID()
        let timer = InterruptibleDelay(delay)
        timers[id] = (machineID, timer)
        defer { timers.removeValue(forKey: id) }
        await timer.wait()
    }
}
