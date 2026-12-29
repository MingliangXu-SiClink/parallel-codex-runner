import Foundation
import Testing
@testable import PCRRemoteMac

@MainActor
struct PromptReceiptRecoveryTests {
    private func submission(age: TimeInterval = 60) -> PersistedPromptSubmission {
        PersistedPromptSubmission(
            id: "recovery", machineID: "local", workspaceID: "workspace",
            prompt: "An original question", settings: RunSettings(), sourceRunID: nil, sourceAgent: nil,
            resumeSessionID: "", confirmLargeRun: false, attempt: 1, status: .retrying, error: "",
            receiptUncertain: true, firstAttemptAt: Date(timeIntervalSince1970: 10_000_000 - age),
            receiptStoreID: "original"
        )
    }

    @Test func absentReceiptsRequireAnUnbrokenReplayWindowAndTheSameNonemptyStore() throws {
        let now = Date(timeIntervalSince1970: 10_000_000)
        let window: TimeInterval = 29 * 24 * 60 * 60
        for age in [-1, 0, window - 1, window, window + 1] {
            for store in ["", "other", "original"] {
                var message = submission(age: age)
                if store.isEmpty { message.receiptStoreID = "" }
                let absent = PromptCommandReceipt(commandId: message.commandID, status: "not_found",
                    result: nil, error: nil, receiptStoreId: store, recoveryOwnedByDaemon: nil)
                let decision = try PromptReceiptDecision.resolve(absent, for: message, unsupportedCount: 0, now: now)
                let canSend = store == "original" && age >= 0 && age < window
                switch decision {
                case .sendOriginal: #expect(canSend)
                case .wait(let held, let delay):
                    #expect(!canSend)
                    #expect(held.status == .receiptUnresolved)
                    #expect(held.commandID == message.commandID)
                    #expect(delay == .seconds(60))
                default: Issue.record("An absent receipt cannot resolve a submission")
                }
            }
        }
    }

    @Test func unsupportedReceiptProbesBackOffWithoutMakingACommandReplayable() throws {
        var message = submission()
        message.status = .checkingReceipt
        for (index, seconds) in [2, 5, 15, 60, 60, 60].enumerated() {
            let decision = try PromptReceiptDecision.resolve(
                nil, for: message, unsupportedCount: index, now: Date(timeIntervalSince1970: 10_000_000)
            )
            guard case .wait(let held, let delay) = decision else {
                Issue.record("A legacy daemon supplied no replay proof")
                return
            }
            #expect(delay == .seconds(seconds))
            #expect(held.requiresReceiptLookup)
            #expect(held.commandID == message.commandID)
            #expect(!held.allowsManualRecovery)
            message = held
        }
    }

    @Test func onlyNewReceiptSupportOnTheSameMachineInterruptsAnInFlightLookup() async throws {
        let recovery = PromptReceiptRecovery()
        let capable = try JSONDecoder().decode(SystemCapabilities.self, from: Data("""
            {"actions":["commands.get"],"commandReceiptStoreId":"store"}
            """.utf8))
        let anotherStore = try JSONDecoder().decode(SystemCapabilities.self, from: Data("""
            {"actions":["commands.get"],"commandReceiptStoreId":"new-store"}
            """.utf8))
        let old = recovery.revision(for: "A")
        recovery.didVerify(capable, replacing: nil, on: "B")
        #expect(recovery.revision(for: "A") == old)
        recovery.didVerify(capable, replacing: nil, on: "A")
        let current = recovery.revision(for: "A")
        #expect(current != old)
        // If discovery finished before the lookup, do not miss the signal.
        let start = ContinuousClock.now
        await recovery.wait(.seconds(2), on: "A", since: old)
        #expect(start.duration(to: .now) < .seconds(1))
        recovery.didVerify(capable, replacing: capable, on: "A")
        #expect(recovery.revision(for: "A") == current)
        recovery.didVerify(anotherStore, replacing: capable, on: "A")
        #expect(recovery.revision(for: "A") != current)
    }
}
