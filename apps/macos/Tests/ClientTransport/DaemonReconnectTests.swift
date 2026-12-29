import Foundation
import Testing
@testable import PCRRemoteMac

/// scripts/test-macos-navigation.py owns these two daemons, the private home
/// and the socket. A file signal tells the script when it is safe to interrupt.
@MainActor
struct DaemonReconnectTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["PCR_RECONNECT_FIXTURE"] != nil))
    func isolatedDaemonRestartRestoresLiveWorkspaceUpdates() async throws {
        let root = URL(fileURLWithPath: try #require(ProcessInfo.processInfo.environment["PCR_RECONNECT_FIXTURE"]))
        let support = try #require(FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first)
        let actualHome = support.deletingLastPathComponent().deletingLastPathComponent().resolvingSymlinksInPath()
        try #require(root.appendingPathComponent("home").resolvingSymlinksInPath().path == actualHome.path)
        let client = PcrdClient(socketURL: root.appendingPathComponent("r"), tokenURL: root.appendingPathComponent("rt"))
        let windowID = UUID()
        let model = AppModel(client: client, windowID: windowID,
            desktopStateStore: DesktopStateStore(windowID: windowID, directory: root.appendingPathComponent("rs")),
            runViewStateStore: WorkspaceRunViewStateStore(diskCache:
                WorkspaceRunDiskCache(directory: root.appendingPathComponent("rc"))))
        defer {
            model.stopWindowObservation()
            _ = model.desktopStateStore.flushPendingWrites()
            _ = model.runViewStateStore.flushPendingWrites(timeout: 3)
        }
        model.selectedMachineID = "local"
        model.machines = [RelayMachine(deviceId: "local", kind: "machine", name: "Fixture",
            publicKey: "fixture-key", status: "online", online: true, lastSeenAt: nil)]
        model.nextMachineDirectoryRefresh = .distantFuture
        await model.refresh(reportErrors: false)
        try await waitUntil { model.eventStreamConnected && model.workspaces.count == 3 }
        let originalStore = try #require(model.systemCapabilities?.commandReceiptStoreId)
        let originalRevision = model.workspaceRevision
        try #require(originalRevision >= 3)
        let restart = ContinuousClock.now
        try Data().write(to: root.appendingPathComponent("restart"))
        try await waitUntil {
            model.eventStreamConnected && model.systemCapabilities?.commandReceiptStoreId != nil
                && model.systemCapabilities?.commandReceiptStoreId != originalStore
        }
        try await waitUntil { model.workspaces.isEmpty && model.workspaceRevision < originalRevision }
        print("Isolated restart to fresh registry \(restart.duration(to: .now))")

        // A live change must reach the app via the subscription. There is no
        // foreground view, refresh loop, manual reload or cache to rescue it.
        let live = ContinuousClock.now
        try Data().write(to: root.appendingPathComponent("live"))
        try await waitUntil { model.workspaces.map(\.name) == ["Restored"] }
        print("Isolated live workspace change \(live.duration(to: .now))")

        let backlog = ContinuousClock.now
        try Data().write(to: root.appendingPathComponent("break"))
        try await waitUntil {
            model.eventStreamConnected && Set(model.workspaces.map(\.name)) == ["Restored", "While offline"]
        }
        print("Isolated second reconnect with missed event \(backlog.duration(to: .now))")
        #expect(model.daemonOnline)
        #expect(model.connectionErrorMessage == nil)
        #expect(model.statusRefreshErrorMessage == nil)
    }

    private func waitUntil(
        sourceLocation: SourceLocation = #_sourceLocation,
        _ predicate: @MainActor () -> Bool
    ) async throws {
        let deadline = ContinuousClock.now + .seconds(8)
        while !predicate(), ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(10)) }
        try #require(predicate(), sourceLocation: sourceLocation)
    }
}
