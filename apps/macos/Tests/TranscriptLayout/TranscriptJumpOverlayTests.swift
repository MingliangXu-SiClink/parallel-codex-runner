import AppKit
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct TranscriptJumpOverlayTests {
    @Test(arguments: [420.0, 980.0], [AppTextSize.standard, .extraLarge])
    func orcaJumpKeepsTheTranscriptViewport(width: CGFloat, size: AppTextSize) async throws {
        for scheme in [ColorScheme.dark, .light] {
            try await verifyOverlay(width: width, size: size, scheme: scheme)
        }
    }

    private func verifyOverlay(width: CGFloat, size: AppTextSize, scheme: ColorScheme) async throws {
        let fixture = try Fixture(width: width, size: size, scheme: scheme)
        defer { fixture.close() }
        fixture.host.layoutSubtreeIfNeeded()
        for _ in 0..<80 {
            if fixture.descendants(fixture.host).contains(where: { $0 is WKWebView }) { break }
            try await Task.sleep(for: .milliseconds(20))
            fixture.host.layoutSubtreeIfNeeded()
        }
        let web = try #require(fixture.descendants(fixture.host).compactMap { $0 as? WKWebView }.first)
        try await waitForOrcaDOM(web, "document.querySelector('[data-pcr-message-id]') !== null")
        let viewport = web.convert(web.bounds, to: fixture.host)
        #expect(abs(viewport.height - fixture.host.bounds.height) < 1)
        let previous = try await chatWindowHeight(web)
        _ = try await web.evaluateJavaScript("window.pcrInvoke('latest')")
        try await waitForOrcaDOM(web, "document.body.textContent.includes('Transcript line 159')")
        let after = try await chatWindowHeight(web)
        #expect(after == previous)
        #expect(!fixture.window.isVisible && !fixture.window.isKeyWindow)
        #expect(fixture.model.selectedAgent == 1 && fixture.model.activeRun?.runId == "overlay-fixture")
    }

    /// A missing chat window must fail rather than compare two absent heights as equal.
    private func chatWindowHeight(_ web: WKWebView) async throws -> Double {
        let value = try await web.evaluateJavaScript("document.querySelector('[data-native-chat-window]')?.clientHeight")
        let height = try #require((value as? NSNumber)?.doubleValue)
        #expect(height > 0)
        return height
    }

    @MainActor private final class Fixture {
        let directory: URL
        let windowID = UUID()
        let model: AppModel
        let context: String
        let host: NSView
        let window: NSWindow
        let size: AppTextSize
        let width: CGFloat
        let scheme: ColorScheme

        init(width: CGFloat, size: AppTextSize, scheme: ColorScheme) throws {
            self.size = size; self.width = width; self.scheme = scheme
            directory = FileManager.default.temporaryDirectory.appendingPathComponent("pcr-overlay-\(UUID().uuidString)")
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            let client = PcrdClient(socketURL: directory.appendingPathComponent("unused.sock"),
                                    tokenURL: directory.appendingPathComponent("unused.token"))
            model = AppModel(client: client, windowID: windowID,
                desktopStateStore: DesktopStateStore(directory: directory.appendingPathComponent("desktop")),
                runViewStateStore: WorkspaceRunViewStateStore(diskCache: WorkspaceRunDiskCache(directory: directory.appendingPathComponent("cache"))),
                questionAnswers: AgentAnswerOutbox(file: AgentAnswerFile(url: directory.appendingPathComponent("answers.json"))))
            model.appTextSize = size
            model.appLanguage = .english
            let decoder = JSONDecoder(); decoder.keyDecodingStrategy = .convertFromSnakeCase
            let run = try decoder.decode(RunSummary.self, from: JSONSerialization.data(withJSONObject: [
                "run_id": "overlay-fixture", "status": "completed", "workspace": directory.path,
                "prompt": "Question for the overlay fixture", "created_at": "2026-10-20T00:00:00Z",
                "updated_at": "2026-10-20T00:00:00Z", "config": [:], "synced_back": false,
                "workspaces_deleted": false, "codex_homes_deleted": false,
                "worker_active": false, "worker_available": true, "event_count": 0, "agents": []]))
            let workspace = try JSONDecoder().decode(RemoteWorkspace.self, from: JSONSerialization.data(withJSONObject: [
                "workspaceId": "overlay-workspace", "name": "Overlay fixture", "path": directory.path,
                "lastRunId": run.runId, "lastResumeSessionId": "", "selected": true,
                "available": true, "readable": true, "writable": true]))
            model.workspaces = [workspace]
            model.selectedWorkspaceID = workspace.workspaceId
            model.selectedConversationID = "overlay-conversation"
            model.activeRun = run; model.selectedAgent = 1
            model.resumeHistory = [.init(category: "user", text: "Earlier fixture question"),
                                   .init(category: "output", text: "Earlier fixture reply")]
            model.transcripts[1] = AgentTranscript(sourceRunID: run.runId, sourceAgent: 1,
                finalMessage: (0..<160).map { "Transcript line \($0): the conversation continues behind the floating control." }.joined(separator: "\n\n"),
                finalMessageHasMore: false, finalMessageReadStatus: "success")
            context = transcriptScrollContextID(machineID: model.currentMachineContextID,
                workspaceID: workspace.workspaceId, conversationID: "overlay-conversation", runID: run.runId, agentID: "1")
            model.transcriptScrollMemory.save(.init(offsetY: 280, followsLatest: false), for: context)
            host = NSHostingView(rootView: AgentTranscriptView(questionAnswers: model.questionAnswers, workspace: workspace,
                jumpToLatestRequest: .constant(0), findCommandRequest: .idle,
                orcaComposer: OrcaComposer(model: model, runState: model.convState))
                .environmentObject(model).environmentObject(model.convState)
                .environment(\.appLanguage, .english).environment(\.appTextSize, size)
                .preferredColorScheme(scheme))
            host.frame = NSRect(x: 0, y: 0, width: width, height: 520)
            window = NSWindow(contentRect: host.frame, styleMask: .borderless, backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.contentView = host
        }

        func descendants(_ view: NSView) -> [NSView] { [view] + view.subviews.flatMap(descendants) }
        func close() {
            model.stopWindowObservation()
            model.transcriptScrollMemory.freezeForTermination()
            window.close()
            UserDefaults.standard.removeObject(forKey: "pcr.transcript-scroll-memory.v1.\(windowID.uuidString)")
            try? FileManager.default.removeItem(at: directory)
        }
    }
}
