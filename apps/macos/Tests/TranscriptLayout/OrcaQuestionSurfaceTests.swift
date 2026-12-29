import AppKit
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

@MainActor
struct OrcaQuestionSurfaceTests {
    @Test func simultaneousRequestsAndProtectedAnswersShareTheMountedTranscript() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let outbox = AgentAnswerOutbox(file: AgentAnswerFile(url: folder.appendingPathComponent("answers")))
        func question(_ id: String, protected: Bool) -> OrcaQuestion {
            let request = AgentInputRequest(id: id, connectionId: "fixture", threadId: "thread", turnId: "turn",
                itemId: id, isBlocking: true, questions: [
                    AgentInputQuestion(id: id, header: id, question: "Question " + id, options: nil,
                                       isOther: true, isSecret: protected)
                ], state: "open", delivery: "none", answerId: nil, answers: nil, createdAt: 1, updatedAt: 1, kind: nil)
            return OrcaQuestion(snapshot: .init(runID: "run", agent: 1, request: request, command: nil),
                                outbox: outbox, target: .local, workspaceID: "fixture")
        }
        let secret = question("Protected", protected: true)
        try await secret.update(["Protected": "unsent-test-value"], id: secret.snapshot.id, submitting: false)
        #expect(secret.state?.values.isEmpty == true)
        let url = try #require(OrcaConversationResources.directory)
        let host = NSHostingView(rootView: OrcaConversationView(resources: url, context: "fixture-q", language: .english,
            textSize: .standard, dark: false, chatAppearance: .init(),
            blocks: [.init(id: "unchanged", kind: .user, text: "Same conversation")], revision: 1,
            work: .init(working: false, loading: false, expandWork: false), questions: [question("General", protected: false), secret],
            openURL: { _, _ in }, loadOperation: { _, _ in nil }, onFailure: { Issue.record("Renderer failed") }))
        let window = NSWindow(contentRect: .init(x: 0, y: 0, width: 600, height: 600),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        defer { window.close() }
        host.layoutSubtreeIfNeeded()
        func webIn(_ view: NSView) -> WKWebView? {
            if let web = view as? WKWebView { return web }
            return view.subviews.lazy.compactMap(webIn).first
        }
        let web = try #require(webIn(host))
        try await waitForOrcaDOM(web, "document.querySelectorAll('button[aria-pressed]').length >= 2")
        _ = try await web.evaluateJavaScript("Array.from(document.querySelectorAll('button[aria-pressed]')).find(b => b.textContent === 'Protected').click()")
        try await waitForOrcaDOM(web, "document.querySelector('input[type=password]')?.value === ''")
        #expect(try await web.evaluateJavaScript("document.body.textContent.includes('unsent-test-value')") as? Bool == false)
        #expect(try await web.evaluateJavaScript("document.body.textContent.includes('Same conversation')") as? Bool == true)
        _ = try await web.evaluateJavaScript("Array.from(document.querySelectorAll('button[aria-pressed]')).find(b => b.textContent === 'General').click()")
        try await waitForOrcaDOM(web, "document.querySelector('input[type=password]') === null")
        #expect(webIn(host) === web)
    }
}
