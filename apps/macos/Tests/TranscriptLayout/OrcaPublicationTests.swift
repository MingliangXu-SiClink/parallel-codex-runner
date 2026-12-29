import AppKit
import Testing
import WebKit
@testable import PCRRemoteMac

@MainActor
struct OrcaPublicationTests {
    @Test func patchTracksIdentityOperationRevisionsAppendsAndTrims() throws {
        typealias Row = OrcaConversationPublication.Message
        typealias Patch = OrcaConversationPublication.MessagePatch
        let rows = (0..<8).map { index in
            Row(id: "row-\(index)", role: "assistant", blocks: [.init(type: "text", text: "Same text")])
        }
        let appended = try #require(Patch(previous: Array(rows.dropLast()), next: rows))
        #expect(appended.trimCount == 8)
        #expect(appended.upserts.map(\.index) == [7])
        let trimmed = try #require(Patch(previous: rows, next: Array(rows.prefix(5))))
        #expect(trimmed.trimCount == 5)
        #expect(trimmed.upserts.isEmpty)
        var previous = rows
        previous[6] = Row(id: "tool", role: "assistant",
                          blocks: [.init(type: "tool", callId: "read", pcrEventId: 42)])
        var next = previous
        next[1] = Row(id: "replacement", role: rows[1].role, blocks: rows[1].blocks)
        next[6] = Row(id: "tool", role: "assistant",
                      blocks: [.init(type: "tool", callId: "read", pcrEventId: 43)])
        let patch = try #require(Patch(previous: previous, next: next))
        #expect(patch.upserts.map(\.index) == [1, 6])
        #expect(patch.upserts.map(\.message) == [next[1], next[6]])
        #expect(Patch(previous: rows, next: Array(rows.prefix(4))) == nil)
        #expect(Patch(previous: Array(rows.prefix(4)), next: rows) == nil)
        #expect(Patch(previous: [], next: rows) == nil)
    }

    @Test func comparisonUsesItsOwnPaletteBeforeTheRendererStarts() async throws {
        let resources = try #require(OrcaConversationResources.directory)
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        // Load the real styles without starting React. This isolates the first
        // paint from the later appearance update accompanying the answer.
        for name in ["app.css", "theme.css"] {
            try FileManager.default.copyItem(at: resources.appendingPathComponent(name),
                                             to: directory.appendingPathComponent(name))
        }
        try """
        <!doctype html><link rel="stylesheet" href="./theme.css"><link rel="stylesheet" href="./app.css">
        <body><div id="root"></div></body>
        """.write(to: directory.appendingPathComponent("index.html"), atomically: true, encoding: .utf8)
        let reader = OrcaConversationView(resources: directory, context: "comparison", language: .english,
            textSize: .standard, dark: true, chatAppearance: .init(), blocks: [], revision: 1,
            work: .init(working: false, loading: false, expandWork: false), answerOnly: true,
            openURL: { _, _ in }, loadOperation: { _, _ in nil }, onFailure: { Issue.record("Reader failed") })
        let coordinator = reader.makeCoordinator()
        let web = reader.makeWebView(coordinator: coordinator)
        defer { OrcaConversationView.dismantleNSView(web, coordinator: coordinator) }
        try await waitForOrcaDOM(web, "document.readyState === 'complete' && !!document.getElementById('root')")
        let background = try await web.evaluateJavaScript("""
            [document.documentElement, document.body, document.getElementById('root')]
                .map(node => getComputedStyle(node).backgroundColor)
            """) as? [String]
        #expect(background == Array(repeating: "rgb(33, 33, 33)", count: 3))
    }

    @Test func streamingALongHistoryOnlySendsChangedRowsAndRecoversARejectedPatch() async throws {
        let resources = try #require(OrcaConversationResources.directory)
        let passage = String(repeating: "The author compares two possible readings. 读者可以回到原文。\n", count: 14)
        let count = 1024
        var blocks = (0..<count).map { index in
            TranscriptBlock(id: "imported-\(index)", kind: index.isMultiple(of: 2) ? .user : .output,
                text: "\(index) \(passage)", activityType: "imported_message", isHistorical: true)
        }
        blocks.append(.init(id: "prompt", kind: .user, text: "Which interpretation fits?"))
        blocks.append(.init(id: "tail", kind: .output, text: "Reading 0"))
        func reader(_ tick: Int, context: String = "original") -> OrcaConversationView {
            blocks[count + 1].text = "Reading \(tick)"
            return OrcaConversationView(resources: resources, context: context, language: .english,
                textSize: .standard, dark: false, chatAppearance: .init(), blocks: blocks, revision: UInt64(tick),
                work: .init(working: false, loading: false, expandWork: false),
                openURL: { _, _ in }, loadOperation: { _, _ in nil }, onFailure: { Issue.record("Renderer failed") })
        }
        let initial = reader(0)
        let coordinator = initial.makeCoordinator()
        let web = initial.makeWebView(coordinator: coordinator)
        let window = NSWindow(contentRect: .init(x: 0, y: 0, width: 880, height: 640),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = web
        defer {
            OrcaConversationView.dismantleNSView(web, coordinator: coordinator)
            window.close()
        }
        let tail = "document.querySelector('[data-pcr-message-id=tail]')?.innerText"
        try await waitForOrcaDOM(web, "\(tail)?.includes('Reading 0') === true")
        _ = try await web.evaluateJavaScript("""
            const sendFull = window.pcrPresent, sendPatch = window.pcrPatchMessages
            window.fullRows = []
            window.changedRows = []
            window.pcrPresent = payload => {
              if (payload.messages) window.fullRows.push(payload.messages.length)
              return sendFull(payload)
            }
            window.pcrPatchMessages = payload => {
              window.changedRows.push(payload.messagesPatch.upserts.map(item => item.index))
              if (window.dropNextPatch) { window.dropNextPatch = false; return false }
              return sendPatch(payload)
            }
            true
            """)
        // A complete navigation may finish either side of the first ready callback.
        coordinator.update(reader(1))
        try await waitForOrcaDOM(web, "\(tail)?.includes('Reading 1') === true")
        _ = try await web.evaluateJavaScript("window.changedRows = []; window.fullRows = []; true")
        var samples: [Double] = []
        for tick in 2...12 {
            let update = reader(tick)
            let start = DispatchTime.now().uptimeNanoseconds
            coordinator.update(update)
            samples.append(Double(DispatchTime.now().uptimeNanoseconds - start) / 1e6)
            try await waitForOrcaDOM(web, "\(tail)?.includes('Reading \(tick)') === true")
        }
        let changed = try await web.evaluateJavaScript("window.changedRows") as? [[Int]]
        #expect(changed == Array(repeating: [count + 1], count: samples.count))
        #expect(try await web.evaluateJavaScript("window.fullRows.length") as? Int == 0)
        print("Orca bridge, \(count) imported messages: main-thread update median=\(samples.sorted()[5]) ms, samples=\(samples)")
        _ = try await web.evaluateJavaScript("window.dropNextPatch = true")
        coordinator.update(reader(13))
        try await waitForOrcaDOM(web, "\(tail)?.includes('Reading 13') === true")
        #expect(try await web.evaluateJavaScript("window.fullRows") as? [Int] == [count + 2])
        coordinator.update(reader(14, context: "another-agent"))
        try await waitForOrcaDOM(web, "\(tail)?.includes('Reading 14') === true")
        #expect(try await web.evaluateJavaScript("window.fullRows") as? [Int] == [count + 2, count + 2])
    }

    @Test func switchingBackBetweenContextsRestoresCachedProjection() async throws {
        let resources = try #require(OrcaConversationResources.directory)
        let blocksA: [TranscriptBlock] = [
            .init(id: "promptA", kind: .user, text: "Question A"),
            .init(id: "answerA", kind: .output, text: "Answer Alpha")
        ]
        let blocksB: [TranscriptBlock] = [
            .init(id: "promptB", kind: .user, text: "Question B"),
            .init(id: "answerB", kind: .output, text: "Answer Beta")
        ]
        func makeView(context: String, blocks: [TranscriptBlock], revision: UInt64) -> OrcaConversationView {
            OrcaConversationView(resources: resources, context: context, language: .english,
                textSize: .standard, dark: false, chatAppearance: .init(), blocks: blocks, revision: revision,
                work: .init(working: false, loading: false, expandWork: false),
                openURL: { _, _ in }, loadOperation: { _, _ in nil }, onFailure: { Issue.record("Renderer failed") })
        }
        let initial = makeView(context: "agent-a", blocks: blocksA, revision: 1)
        let coordinator = initial.makeCoordinator()
        let web = initial.makeWebView(coordinator: coordinator)
        let window = NSWindow(contentRect: .init(x: 0, y: 0, width: 880, height: 640),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = web
        defer {
            OrcaConversationView.dismantleNSView(web, coordinator: coordinator)
            window.close()
        }
        try await waitForOrcaDOM(web, "document.querySelector('[data-pcr-message-id=answerA]')?.innerText?.includes('Answer Alpha') === true")
        coordinator.update(makeView(context: "agent-b", blocks: blocksB, revision: 1))
        try await waitForOrcaDOM(web, "document.querySelector('[data-pcr-message-id=answerB]')?.innerText?.includes('Answer Beta') === true")
        coordinator.update(makeView(context: "agent-a", blocks: blocksA, revision: 1))
        try await waitForOrcaDOM(web, "document.querySelector('[data-pcr-message-id=answerA]')?.innerText?.includes('Answer Alpha') === true")
        let stillHasB = try await web.evaluateJavaScript("!!document.querySelector('[data-pcr-message-id=answerB]')") as? Bool
        #expect(stillHasB == false)
    }
}
