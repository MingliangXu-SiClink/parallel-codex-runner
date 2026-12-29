import AppKit
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

@MainActor
struct OrcaToolRunTests {
    private typealias Reader = @MainActor (TranscriptBlock, Int) async -> WorkOperationDetailPage?

    private func view(_ blocks: [TranscriptBlock], language: AppLanguage = .chinese, working: Bool = false,
                      revision: UInt64 = 1, expanded: Bool = true,
                      read: @escaping Reader = { _, _ in nil }) throws -> OrcaConversationView {
        let resources = try #require(OrcaConversationResources.directory)
        return .init(resources: resources, context: "tool-run-fixture", language: language, textSize: .standard,
            dark: true, chatAppearance: .init(), blocks: [.init(id: "prompt", kind: .user, text: "Review tools")] + blocks, revision: revision,
            work: .init(working: working, loading: false, expandWork: expanded),
            openURL: { _, _ in }, loadOperation: read, onFailure: { Issue.record("Renderer failed") })
    }

    private func mount(_ view: OrcaConversationView) throws -> (NSWindow, NSHostingView<OrcaConversationView>, WKWebView) {
        let host = NSHostingView(rootView: view)
        let window = NSWindow(contentRect: .init(x: 0, y: 0, width: 960, height: 740),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        func find(_ node: NSView) -> WKWebView? {
            if let web = node as? WKWebView { return web }
            return node.subviews.lazy.compactMap(find).first
        }
        return (window, host, try #require(find(host)))
    }

    private func block(_ id: String, _ operation: WorkOperationRecord, text: String = "...") -> TranscriptBlock {
        .init(id: id, kind: operation.kind == .webSearch ? .activity : .command, text: text, operation: operation)
    }

    @Test func workDisclosureFollowsSettingsAndPreservesAManualChoiceWhileStreaming() async throws {
        var blocks = (1...3).map { n in block("cmd-\(n)", .init(id: "cmd-\(n)", eventId: n,
            kind: .command, status: .completed, command: "echo \(n)", exitCode: 0)) }
        let (window, host, web) = try mount(view(blocks, working: true, expanded: false))
        defer { window.close() }
        let header = "document.querySelector('[data-native-chat-tool-run-state]')"
        func expectExpanded(_ expanded: Bool, at location: SourceLocation = #_sourceLocation) async throws {
            try await waitForOrcaDOM(web, "\(header)?.getAttribute('aria-expanded') === '\(expanded)'", sourceLocation: location)
        }
        try await expectExpanded(false)
        host.rootView = try view(blocks, working: true, revision: 2, expanded: true)
        try await expectExpanded(true)
        _ = try await web.evaluateJavaScript("\(header).click()")
        try await expectExpanded(false)
        blocks.append(block("more", .init(id: "more", eventId: 4, kind: .command, status: .completed, command: "echo 4")))
        host.rootView = try view(blocks, working: true, revision: 3, expanded: true)
        try await waitForOrcaDOM(web, "\(header)?.textContent.includes('4') === true")
        try await expectExpanded(false)
        host.rootView = try view(blocks, language: .english, working: true, revision: 4, expanded: false)
        try await waitForOrcaDOM(web, "document.documentElement.lang === 'en'")
        try await expectExpanded(false)
        host.rootView = try view(blocks, language: .english, working: true, revision: 5, expanded: true)
        try await expectExpanded(true)
    }

    @Test func mixedToolGroupUsesOrcaCountsInBothLanguagesAndPhases() async throws {
        var blocks = (1...7).map { n in block("cmd-\(n)", .init(id: "cmd-\(n)", eventId: n,
            kind: .command, status: .completed, command: "echo \(n)", durationMs: 18, exitCode: 0)) }
        blocks.append(block("grep", .init(id: "grep", kind: .fileSearch, status: .completed,
            command: "rg needle scripts", targets: [.init(path: "scripts")], query: "needle")))
        blocks += (1...5).map { n in block("web-\(n)", .init(id: "web-\(n)", kind: .webSearch,
            status: .completed, query: "paper \(n)")) }
        let last = "pending"
        blocks.append(block(last, .init(id: last, kind: .webSearch, status: .running, query: "", detailsAvailable: true)))
        let (window, host, web) = try mount(view(blocks, working: true))
        defer { window.close() }
        let header = "document.querySelector('[data-native-chat-tool-run-state]')"
        func headerContains(_ state: String, _ locale: String, _ terms: [String]) async throws {
            if state == "settled" {
                try await waitForOrcaDOM(web, "document.documentElement.lang === '\(locale)' && document.body.textContent.includes('Done')")
                _ = try await web.evaluateJavaScript("""
                    if (!\(header)) Array.from(document.querySelectorAll('button[aria-expanded=false]'))
                      .find(b => /Worked for|用时|工作了/.test(b.textContent))?.click()
                    """)
            }
            try await waitForOrcaDOM(web, "\(header)?.dataset.nativeChatToolRunState === '\(state)' && document.documentElement.lang === '\(locale)'")
            let label = try #require(try await web.evaluateJavaScript("\(header)?.textContent ?? document.body.innerText.slice(0,550)") as? String)
            for term in terms { #expect(label.localizedCaseInsensitiveContains(term)) }
            #expect(try await web.evaluateJavaScript("\(header).textContent.includes('{')") as? Bool == false)
        }
        try await headerContains("live", "zh-CN", ["正在运行 7 条命令", "正在进行 1 次搜索", "正在进行 6 次网页搜索"])
        host.rootView = try view(blocks, language: .english, working: true, revision: 2)
        try await headerContains("live", "en", ["Running 7 commands", "Searching 1 time", "Searching the web 6 times"])
        #expect(try await web.evaluateJavaScript("\(header).textContent.includes('1 times')") as? Bool == false)
        blocks[blocks.count - 1] = block(last, .init(id: last, kind: .webSearch, status: .completed))
        blocks.append(.init(id: "answer", kind: .output, text: "Done"))
        host.rootView = try view(blocks, language: .english, revision: 3)
        try await headerContains("settled", "en", ["Ran 7 commands", "Searched 1 time", "Searched the web 6 times"])
        host.rootView = try view(blocks, revision: 4)
        try await headerContains("settled", "zh-CN", ["已运行 7 条命令", "已搜索 1 次", "已搜索网页 6 次"])
        _ = try await web.evaluateJavaScript("if (\(header).getAttribute('aria-expanded') === 'false') \(header).click()")
        let search = "Array.from(document.querySelectorAll('button')).find(b => b.querySelector('[title=needle]'))"
        try await waitForOrcaDOM(web, "\(search)?.textContent.includes('needle') === true")
        #expect(try await web.evaluateJavaScript("\(search).textContent.includes('scripts')") as? Bool == false)
        try await waitForOrcaDOM(web, "document.body.textContent.includes('18')")
        _ = try await web.evaluateJavaScript("\(header).click()")
        try await waitForOrcaDOM(web, "\(header).getAttribute('aria-expanded') === 'false'")
    }

    @Test func closingAnOpenRowCancelsItsOutstandingReadAndCanReopen() async throws {
        let blocks = (1...3).map { n in block("cmd-\(n)", .init(id: "cmd-\(n)", eventId: n,
            kind: .command, status: .completed, command: "echo \(n)", outputBytes: 7, detailsAvailable: true)) }
        var calls = 0
        var cancelled = false
        let (window, _, web) = try mount(view(blocks, language: .english, working: true) { _, _ in
            calls += 1
            if calls == 1 {
                do { try await Task.sleep(for: .seconds(4)) } catch { cancelled = Task.isCancelled }
            }
            return .init(text: cancelled ? "renewed" : "expired", nextCursor: 7,
                         totalBytes: 7, availability: "available")
        })
        defer { window.close() }
        let row = "document.querySelector('[title=\"echo 1\"]')?.closest('button')"
        try await waitForOrcaDOM(web, "\(row) !== undefined")
        _ = try await web.evaluateJavaScript("\(row).click()")
        try await waitForOrcaDOM(web, "document.body.textContent.includes('Reading output')")
        _ = try await web.evaluateJavaScript("\(row).click()")
        let limit = ContinuousClock.now + .seconds(1)
        while !cancelled && ContinuousClock.now < limit { try await Task.sleep(for: .milliseconds(10)) }
        try #require(cancelled)
        _ = try await web.evaluateJavaScript("\(row).click()")
        try await waitForOrcaDOM(web, "document.querySelector('pre')?.textContent === 'renewed'")
        #expect(calls == 2)
    }

    @Test func openingAMemberReadsOnlyItsPreviewAndShowsWebSources() async throws {
        let blocks = [
            block("shell", .init(id: "shell", eventId: 10, kind: .command, status: .completed,
                command: "print-fixture", outputBytes: 9000, exitCode: 0, detailsAvailable: true)),
            block("empty", .init(id: "empty", eventId: 11, kind: .command, status: .completed,
                command: "empty-fixture", outputBytes: 0, detailsAvailable: true)),
            block("web", .init(id: "web", eventId: 12, kind: .webSearch, status: .completed,
                query: "find-fixture", detailsAvailable: true))]
        var requests: [String] = []
        let (window, _, web) = try mount(view(blocks, language: .english) { block, limit in
            requests.append("\(block.id)/\(limit)")
            if block.id == "web" {
                if requests.filter({ $0.hasPrefix("web/") }).count == 1 { return nil }
                let text = #"{"results":[{"title":"First paper","url":"https://example.org/first"},{"title":"Duplicate","url":"https://example.org/first"},{"title":"Invalid","url":"javascript:noop"}]}"#
                return .init(text: text, nextCursor: text.utf8.count, totalBytes: text.utf8.count, availability: "available")
            }
            let full = limit > 4096
            return .init(text: full ? "complete-fixture" : "preview-fixture", hasMore: !full, totalBytes: 9000, availability: "available")
        })
        defer { window.close() }
        let header = "document.querySelector('[data-native-chat-tool-run-state]')"
        try await waitForOrcaDOM(web, "\(header) !== null")
        _ = try await web.evaluateJavaScript("if (\(header).getAttribute('aria-expanded') === 'false') \(header).click()")
        func row(_ title: String) -> String { "document.querySelector('[title=\"\(title)\"]')?.closest('button')" }
        try await waitForOrcaDOM(web, "\(row("empty-fixture")) !== undefined")
        #expect(try await web.evaluateJavaScript("\(row("empty-fixture")).hasAttribute('aria-expanded')") as? Bool == false)
        #expect(requests.isEmpty)
        _ = try await web.evaluateJavaScript("\(row("print-fixture")).click()")
        try await waitForOrcaDOM(web, "document.querySelector('pre')?.textContent === 'preview-fixture'")
        #expect(requests == ["shell/4096"])
        _ = try await web.evaluateJavaScript("Array.from(document.querySelectorAll('button')).find(b => b.textContent === 'Show full output').click()")
        try await waitForOrcaDOM(web, "document.querySelector('pre')?.textContent === 'complete-fixture'")
        _ = try await web.evaluateJavaScript("\(row("find-fixture")).click()")
        try await waitForOrcaDOM(web, "Array.from(document.querySelectorAll('button')).some(b => b.textContent === 'Retry')")
        _ = try await web.evaluateJavaScript("Array.from(document.querySelectorAll('button')).find(b => b.textContent === 'Retry').click()")
        try await waitForOrcaDOM(web, "document.querySelector('a[href=\"https://example.org/first\"]')?.textContent.includes('First paper') === true")
        #expect(try await web.evaluateJavaScript("document.querySelectorAll('a[href=\"https://example.org/first\"],a[href^=\"javascript:\"]').length") as? Int == 1)
        #expect(requests == ["shell/4096", "shell/2097152", "web/65536", "web/65536"])
    }
}
