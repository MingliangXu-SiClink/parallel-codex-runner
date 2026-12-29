import Darwin
import AppKit
import Foundation
import SwiftUI
import WebKit
import Testing
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct IsolatedDeliveryTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["PCR_ISOLATED_PROVIDER_PROBE"] != nil))
    func isolatedProviderSubmissionReachesNativeConversation() async throws {
        let root = URL(fileURLWithPath: try #require(ProcessInfo.processInfo.environment["PCR_ISOLATED_PROVIDER_PROBE"]))
            .resolvingSymlinksInPath()
        let scope = try String(contentsOf: root.appendingPathComponent("scope"), encoding: .utf8)
        let offline = scope == "isolated-offline-app-server"
        try #require(offline || scope == "isolated-synthetic-provider-no-production")
        let source = offline ? "offline fixture" : "isolated provider"
        let client = PcrdClient(socketURL: root.appendingPathComponent("s"), tokenURL: root.appendingPathComponent("t"))
        let listing: WorkspaceList = try await client.call("workspaces.list", body: EmptyBody())
        let workspace = try #require(listing.workspaces.first)
        let workspaceURL = URL(fileURLWithPath: workspace.path).resolvingSymlinksInPath()
        let expectedURL = root.appendingPathComponent("workspace").resolvingSymlinksInPath()
        try #require(listing.workspaces.count == 1 && workspaceURL.path == expectedURL.path,
            "The Orca probe may only send to its own isolated workspace: \(workspaceURL.path) / \(expectedURL.path)")
        let directory = root.appendingPathComponent("client")
        let store = DesktopStateStore(windowID: UUID(), directory: directory)
        let model = AppModel(client: client, windowID: UUID(), desktopStateStore: store,
            runViewStateStore: WorkspaceRunViewStateStore(diskCache: WorkspaceRunDiskCache(directory: directory.appendingPathComponent("cache"))))
        defer {
            let diagnostic: [String: Any] = [
                "machine": model.currentMachineContextID,
                "workspace": model.selectedWorkspaceID ?? "",
                "visible": model.activeRun.flatMap { try? JSONEncoder().encode($0) }
                    .flatMap { try? JSONSerialization.jsonObject(with: $0) } ?? NSNull(),
                "summaries": model.runSummariesByContext.values.compactMap {
                    (try? JSONEncoder().encode($0)).flatMap { try? JSONSerialization.jsonObject(with: $0) }
                },
                "polling": model.runPollingTasks.keys.map { $0.runID },
                "error": model.errorMessage ?? "",
                "warning": model.liveConversationWarning ?? ""
            ]
            try? JSONSerialization.data(withJSONObject: diagnostic, options: [.prettyPrinted, .sortedKeys])
                .write(to: root.appendingPathComponent("client-state.json"))
            model.stopWindowObservation()
            model.cancelDeferredPromptProcessing()
            _ = store.flushPendingWrites()
            _ = model.runViewStateStore.flushPendingWrites(timeout: 3)
        }
        // Match normal startup: bind the daemon's actual local machine identity
        // before submission, so its first health refresh is not a navigation.
        await model.refresh(reportErrors: false)
        await model.selectWorkspace(workspace.workspaceId)
        try #require(model.daemonOnline && model.selectedWorkspaceID == workspace.workspaceId)
        if offline {
            let executable = root.appendingPathComponent("home/.local/bin/codex")
            try #require(FileManager.default.isExecutableFile(atPath: executable.path))
            model.settings.codexExecutable = executable.path
        }
        model.settings.agents = 1
        model.settings.synthesisAgents = 0
        let verifyQueue = ProcessInfo.processInfo.environment["PCR_ISOLATED_PROVIDER_QUEUE_PROBE"] == "1"
        model.settings.followUpDelay = verifyQueue ? 2 : 0
        model.settings.model = "gpt-6.1-sol"
        model.settings.effort = "max"
        model.settings.syncBack = true
        model.settings.keepWorkspaces = true
        model.settings.runsDirectory = root.appendingPathComponent("runs").path
        model.rememberCurrentSettings()
        try await waitUntil { model.dirtySettingsFieldsByWorkspace.isEmpty }
        model.systemCapabilitiesByMachine[model.currentMachineContextID] = try await client.call("system.capabilities", body: EmptyBody())
        _ = model.preparePromptHistoryContext()
        let surface = OrcaTranscriptSurface(model: model)
        defer { surface.close() }
        var queuedItemID: String?
        var queuedSourceRunID: String?
        var queueDeadline: Task<(Int, ContinuousClock.Instant), Error>?
        defer { queueDeadline?.cancel() }
        var measurements: [[String: Any]] = []

        func checkForFailure(after previous: String?) throws {
            guard let run = model.activeRun, run.runId != previous else { return }
            let agent = run.agents.first { $0.agent == 1 }
            let failure = agent?.error ?? run.error ?? run.workerError ?? run.status
            try #require(agent?.isTerminal != true || agent?.isSuccessful == true, "Agent failed: \(failure)")
            try #require(!["error", "failed"].contains(run.normalizedStatus), "Run failed: \(failure)")
        }

        func visibleAnswer(_ text: String, after previous: String?) async throws -> RunSummary {
            try await waitUntil(timeout: .seconds(90)) {
                try checkForFailure(after: previous)
                guard let run = model.activeRun, run.runId != previous,
                      model.transcripts[1]?.sourceRunID == run.runId else { return false }
                return await surface.showsReply(text)
            }
            let run = try #require(model.activeRun)
            if let previous {
                #expect(run.continuedFromRunId == previous)
                #expect(run.continuedFromAgent == 1)
            }
            return run
        }

        for kind in ["new", "followup"] {
            try #require(model.settings.agents == 1 && model.settings.synthesisAgents == 0)
            let previous = model.activeRun?.runId
            let answer = "PCR_READY_\(kind.uppercased())"
            model.updatePrompt("Isolated transport test. Do not use tools, inspect files, or contact other services. Reply with only this text:\n\(answer)")
            try #require(model.promptSubmissionPlan.isAvailable,
                "The probe must enter the real permitted submission path: \(model.promptSubmissionPlan)")
            let began = ContinuousClock.now
            await model.submitPrompt()
            if verifyQueue && kind == "followup" {
                try await waitUntil {
                    try checkForFailure(after: previous)
                    return model.activeRun?.runId != previous && model.activeRun?.isWorking == true
                        && model.pendingPromptSubmission == nil
                }
                queuedSourceRunID = try #require(model.activeRun?.runId)
                try #require(model.settings.followUpDelay == 2)
                model.updatePrompt("Isolated queue test. Do not use tools or inspect files. Reply with only PCR_READY_QUEUED")
                try #require(model.promptSubmissionPlan == .enqueue)
                await model.submitPrompt()
                let itemID = try #require(model.composerQueuedMessages.first?.id.uuidString.lowercased())
                try #require(model.composerQueuedMessages.first?.settings?.followUpDelay == 2)
                queuedItemID = itemID
                queueDeadline = Task {
                    let expires = ContinuousClock.now + .seconds(90)
                    var acknowledged = false
                    while ContinuousClock.now < expires {
                        try checkForFailure(after: previous)
                        let response: RemoteFollowUpQueueResponse = try await client.call("followups.get",
                            body: FollowUpQueueGetBody(workspaceId: workspace.workspaceId))
                        // Hold this fixture's second answer until pcrd has durably
                        // queued the third prompt. No artificial delay or early send.
                        if offline && !acknowledged && response.queue?.items.contains(where: { $0.id == itemID }) == true {
                            try Data().write(to: root.appendingPathComponent("queued"), options: .atomic)
                            acknowledged = true
                        }
                        if let queue = response.queue, let deadline = queue.deadlineEpochMs {
                            #expect(queue.items.map(\.id).contains(itemID))
                            #expect(queue.state == "countdown")
                            let wallNow = Date().timeIntervalSince1970
                            let eligibility = ContinuousClock.now + .seconds(Double(deadline) / 1_000 - wallNow)
                            return (deadline, eligibility)
                        }
                        try await Task.sleep(for: .milliseconds(100))
                    }
                    throw CancellationError()
                }
            }
            let run = try await visibleAnswer(answer, after: previous)
            let elapsed = began.duration(to: .now)
            let seconds = Double(elapsed.components.seconds) + Double(elapsed.components.attoseconds) / 1e18
            measurements.append(["source": source, "kind": kind, "seconds": seconds, "run": run.runId,
                "under10s": elapsed < .seconds(10)])
            try JSONSerialization.data(withJSONObject: measurements, options: [.prettyPrinted, .sortedKeys])
                .write(to: root.appendingPathComponent("measurements.json"))
            print("\(source) submit to visible Orca output, \(kind): \(seconds) s")
            #expect(elapsed < .seconds(10))
            #expect(!surface.window.isVisible && !surface.window.isKeyWindow)
            try await waitUntil(timeout: .seconds(90)) { model.activeRun?.isWorking == false }
        }
        if let queueDeadline, let queuedItemID, let queuedSourceRunID {
            // Use the server's original deadline, not the later observation or
            // dispatch time. The predecessor finishes naturally through PCR.
            let (deadline, eligibility) = try await queueDeadline.value
            let run = try await visibleAnswer("PCR_READY_QUEUED", after: queuedSourceRunID)
            let elapsed = eligibility.duration(to: .now)
            let seconds = Double(elapsed.components.seconds) + Double(elapsed.components.attoseconds) / 1e18
            let response: RemoteFollowUpQueueResponse = try await client.call("followups.get",
                body: FollowUpQueueGetBody(workspaceId: workspace.workspaceId))
            #expect(response.queue?.lastCompletedItemId == queuedItemID)
            measurements.append(["source": source, "kind": "queued", "seconds": seconds, "run": run.runId,
                "sourceRun": queuedSourceRunID, "itemID": queuedItemID,
                "originalDeadlineEpochMs": deadline, "under10s": elapsed < .seconds(10)])
            try JSONSerialization.data(withJSONObject: measurements, options: [.prettyPrinted, .sortedKeys])
                .write(to: root.appendingPathComponent("measurements.json"))
            print("\(source) original queue deadline to visible Orca output: \(seconds) s")
            #expect(elapsed >= .zero && elapsed < .seconds(10))
            try await waitUntil(timeout: .seconds(90)) { model.activeRun?.isWorking == false }
        }
        try await surface.framePNG().write(to: root.appendingPathComponent("orca-render.png"))
    }

    private func waitUntil(timeout: Duration = .seconds(6), sourceLocation: SourceLocation = #_sourceLocation,
                           _ predicate: @MainActor () async throws -> Bool) async throws {
        let deadline = ContinuousClock.now + timeout
        while !(try await predicate()) {
            try #require(ContinuousClock.now < deadline, "Timed out waiting for the client", sourceLocation: sourceLocation)
            try await Task.sleep(for: .milliseconds(10))
        }
    }
}
