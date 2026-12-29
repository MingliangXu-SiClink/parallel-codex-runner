import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

@MainActor
struct ImportedTranscriptSurfaceTests {
    @Test func theFirstPCRReplyAppearsBelowTheArchiveInTheSameChatView() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let id = UUID()
        let model = AppModel(client: PcrdClient(socketURL: dir.appendingPathComponent("socket"),
            tokenURL: dir.appendingPathComponent("token")), windowID: id,
            desktopStateStore: DesktopStateStore(windowID: id, directory: dir))
        defer { model.stopWindowObservation(); try? FileManager.default.removeItem(at: dir) }
        let workspace = RemoteWorkspace(workspaceId: "test", path: dir.path, name: "Test", lastRunId: "",
            lastResumeSessionId: "", runStatus: nil, runWorkerActive: nil, runAgentsTotal: nil, runAgentsFinished: nil,
            runAgentsFailed: nil, selected: true, available: true, readable: true, writable: true, settings: nil)
        let record = ChatGPTImportSummary(conversationId: "chatgpt:saved", sourceId: "source", title: "Saved",
            messageCount: 3, pieceCount: 3, createdAt: "date")
        let archive = ImportedConversationHistory(conversationID: record.id, messages: [
            .init(index: 0, role: "user", text: "Original user question"),
            .init(index: 1, role: "assistant", text: "Original first reply"),
            .init(index: 2, role: "assistant", text: "Original second reply")
        ])
        model.workspaces = [workspace]
        model.selectedWorkspaceID = workspace.workspaceId
        model.workspaceConversations = workspaceConversationsIncludingChatGPTImports([], imports: [record])
        model.selectedConversationID = record.id
        let key = try #require(model.selectedImportedHistoryKey)
        model.importedHistoryCache.setObject(archive, forKey: key.cacheKey)

        let host = NSHostingView(rootView: WorkspaceWorkbench().environmentObject(model).environmentObject(model.convState))
        let window = NSWindow(contentRect: .init(x: 0, y: 0, width: 1100, height: 700),
            styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        defer { window.close() }
        func conversationWebView(_ view: NSView) -> WKWebView? {
            if let web = view as? WKWebView, web.url == OrcaConversationView.entryURL { return web }
            return view.subviews.lazy.compactMap(conversationWebView).first
        }
        host.layoutSubtreeIfNeeded()
        let timeout = ContinuousClock.now + .seconds(5)
        while conversationWebView(host) == nil && ContinuousClock.now < timeout { try await Task.sleep(for: .milliseconds(20)) }
        let web = try #require(conversationWebView(host))
        try await waitForOrcaDOM(web, "document.body.innerText.includes('Original second reply') && !!document.querySelector('[data-composer-field]')")
        let run = try JSONDecoder().decode(RunSummary.self, from: Data("""
            {"runId":"first","status":"completed","workspace":"test","prompt":"First PCR question",
             "createdAt":"2026-11-20","updatedAt":"2026-11-20","config":{},"syncedBack":false,
             "workspacesDeleted":false,"codexHomesDeleted":false,"workerActive":false,"workerAvailable":false,
             "eventCount":0,"agents":[]}
            """.utf8))
        model.workspaceConversations = [.init(id: record.id, title: record.title, runs: [run],
            resumeSession: nil, chatGPTImport: record)]
        model.selectedAgent = 1
        model.activeRun = run
        var transcript = AgentTranscript(sourceRunID: run.runId, sourceAgent: 1)
        transcript.finalMessage = "First PCR answer"
        model.transcripts[1] = transcript
        try await waitForOrcaDOM(web, "document.body.innerText.includes('First PCR answer')")
        let body = try #require(try await web.evaluateJavaScript("document.body.innerText") as? String)
        var remainder = body[...]
        for message in ["Original user question", "Original first reply", "Original second reply", "First PCR question", "First PCR answer"] {
            let range = try #require(remainder.range(of: message))
            remainder = remainder[range.upperBound...]
        }
        model.conversationSearchNavigation = .init(machineID: key.machineID, workspaceID: key.workspaceID,
            conversationID: record.id, query: "First PCR question")
        try await waitForOrcaDOM(web, "[...document.querySelectorAll('input')].some(i => i.value === 'First PCR question')")
        model.conversationSearchNavigation = .init(machineID: key.machineID, workspaceID: key.workspaceID,
            conversationID: record.id, query: "Original second reply", importedMessageIndex: 2)
        try await waitForOrcaDOM(web, "!document.querySelector('[data-native-chat-find-bar]') && ![...document.querySelectorAll('input')].some(i => i.value === 'First PCR question')")
        model.conversationSearchNavigation = .init(machineID: key.machineID, workspaceID: key.workspaceID,
            conversationID: record.id, query: "Original second reply")
        try await waitForOrcaDOM(web, "[...document.querySelectorAll('input')].some(i => i.value === 'Original second reply')")
        #expect(conversationWebView(host) === web)
        #expect(window.sheets.isEmpty)
    }
}
