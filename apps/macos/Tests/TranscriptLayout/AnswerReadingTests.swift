import AppKit
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

extension ResultInspectorTests {
    @Test func comparisonQuestionOnlyExpandsWhenClippedAndKeepsSpaceForBothAnswers() async throws {
        let window = makeWindow()
        defer { window.close() }
        for lines in [1, 4, 100] {
            let prompt = (1...lines).map { "问题第 \($0) 行" }.joined(separator: "\n")
            let host = NSHostingView(rootView: ComparisonQuestion(prompt: prompt, language: .chinese)
                .environment(\.accessibilityEnabled, true)
                .transaction { $0.animation = nil; $0.disablesAnimations = true }
                .environment(\.appTextSize, .extraLarge))
            window.contentView = host
            try await settle(host)
            let button = "compare.question.toggle"
            let collapsedHeight = host.fittingSize.height
            let controls = nativeControls(in: host)
            #expect(controls[button] != nil || lines == 1)
            if lines == 1 {
                #expect(controls[button] == nil && collapsedHeight < 60)
                continue
            }
            try press(button, in: host)
            try await settle(host)
            #expect(nativeControls(in: host).values.contains(prompt))
            #expect(host.fittingSize.height > collapsedHeight)
            #expect(host.fittingSize.height <= 170)
            try press(button, in: host)
            try await settle(host)
            #expect(host.fittingSize.height == collapsedHeight)
        }
    }

    @Test func comparisonColumnsAreDistinctAndPreviewsAreScopedToTheCurrentAnswer() async throws {
        func makeExcerpts(_ answers: [Int: String]) async throws -> [Int: String] {
            let samples = AnswerSamples(scope: "test", text: answers)
            let previews = try await AnswerPreviews.prepare(samples)
            return previews.matching(samples)
        }
        var pair = AnswerPair(agents: [2, 4, 6], selected: 4, recommended: 6)
        #expect(pair.left == 4 && pair.right == 6)
        pair.pick(4, leftSide: false)
        #expect(pair.left == 6 && pair.right == 4)
        pair.pick(4, leftSide: true)
        #expect(pair.left == 4 && pair.right == 6)
        pair.pick(2, leftSide: false)
        #expect(pair.left == 4 && pair.right == 2)
        #expect(AnswerPair(agents: [2, 4, 6], selected: 6, recommended: 6).right == 2)
        let agents = [agent(seconds: 1, number: 4), agent(seconds: 1, number: 3, role: "synthesis"),
                      agent(seconds: 1, number: 1)]
        var order = WorkspaceSidebarOrder()
        order.move("3", relativeTo: "4", after: false, available: ["1", "4", "3"], machine: "current")
        #expect(AnswerDirectory(agents, order: order, key: "current", language: .english).entries.map(\.id) == [1,3,4])
        #expect(AnswerDirectory(agents, order: order, key: "other", language: .english).entries.map(\.id) == [1,4,3])
        let excerpts = try await makeExcerpts([
            2: "这个问题可以分成两部分。\n先测量，再制定具体目标。",
            4: "这个问题可以分成两部分。\n从一小组用户开始验证。"
        ])
        #expect(excerpts[2] == "先测量，再制定具体目标")
        #expect(excerpts[4] == "从一小组用户开始验证")
        let headlines = try await makeExcerpts([
            1: "We can try two approaches. Read report.md before the meeting.",
            2: "We can try two approaches. Budget 1.5 hours for a trial."
        ])
        #expect(headlines[1] == "Read report.md before the meeting.")
        #expect(headlines[2] == "Budget 1.5 hours for a trial.")
        let formatted = try await makeExcerpts([
            1: "已实现 PCR 默认由**大模型独立评审成果**，覆盖多种任务。",
            2: "提交 [最终报告](https://example.com/report) 和 `model_id` 的汇总表。",
            3: "**第一句。第二句也在加粗范围内。**"
        ])
        #expect(formatted[1] == "已实现 PCR 默认由大模型独立评审成果，覆盖多种任务")
        #expect(formatted[2] == "提交 最终报告 和 model_id 的汇总表")
        #expect(formatted[3] == "第二句也在加粗范围内")
        var item = AgentTranscript(sourceRunID: "r", sourceAgent: 1, finalMessage: "Current",
                                   finalMessageHasMore: true, finalMessageReadStatus: "success")
        let first = agent(seconds: 2)
        #expect(BranchAnswer.text(item, runID: "r", agent: first) == nil)
        item.finalMessageHasMore = false
        #expect(BranchAnswer.text(item, runID: "old", agent: first) == nil)
        #expect(BranchAnswer.text(item, runID: "r", agent: agent(seconds: 1, number: 2)) == nil)
        #expect(BranchAnswer.text(item, runID: "r", agent: first) == "Current")
    }

    @Test(arguments: [AppLanguage.chinese, .english])
    func readingAndComparingAnswersPreservesTheDraftAndContinuation(language: AppLanguage) async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("unused.sock"),
            tokenURL: directory.appendingPathComponent("unused.token")), windowID: UUID(),
            desktopStateStore: DesktopStateStore(directory: directory))
        let window = makeWindow()
        defer {
            window.close()
            model.promptDraftSaveTask?.cancel()
            model.stopWindowObservation()
            model.settingsPersistenceTasks.values.forEach { $0.cancel() }
            try? FileManager.default.removeItem(at: directory)
        }
        let example = AnswerReadingExample(language: language)
        var run = try fixtureRun(prompt: example.question)
        let answers = example.answers
        let firstLine = language.text("把阅读放在早餐后", "Keep a book")
        let secondLine = language.text("从每晚十分钟开始", "Read for ten")
        let recommendedLine = language.text("先让开始变得容易", "Make the first two pages easy")
        run.agents = (1...answers.count).map { i in
            agent(seconds: 2, number: i, recommended: i == 7, role: i > 5 ? "synthesis" : nil)
        }
        let reason = example.reason
        run.recommendation = RecommendationRecord(status: "ready", agent: 7, count: answers.count, reason: reason, partial: false)
        model.appLanguage = language
        model.workspaces = [RemoteWorkspace(workspaceId: "reader", path: run.workspace, name: example.name,
            lastRunId: run.runId, lastResumeSessionId: "", runStatus: nil, runWorkerActive: nil,
            runAgentsTotal: nil, runAgentsFinished: nil, runAgentsFailed: nil, selected: true,
            available: true, readable: true, writable: true, settings: nil)]
        model.selectedWorkspaceID = "reader"
        model.activeRun = run
        model.workspaceConversations = workspaceConversationSummaries(from: [run])
        model.selectedConversationID = run.conversationKey
        model.selectedAgent = 7
        model.daemonOnline = true
        model.settings.agents = 5
        model.settings.synthesisAgents = 3
        model.settings.syncBack = true
        for (offset, answer) in answers.enumerated() {
            model.transcripts[offset + 1] = AgentTranscript(sourceRunID: run.runId, sourceAgent: offset + 1,
                finalMessage: answer, finalMessageHasMore: false, finalMessageReadStatus: "success")
        }
        model.preparePromptHistoryContext()
        let draft = example.draft
        model.prompt = draft
        let plan = model.promptSubmissionPlan
        #expect(model.canUseAnswer(7))
        let host = NSHostingView(rootView: ContentView().environment(\.scenePhase, .inactive)
            .environment(\.accessibilityEnabled, true)
            .environmentObject(model).environmentObject(model.convState).environment(\.appLanguage, language))
        window.appearance = NSAppearance(named: .aqua)
        window.setContentSize(NSSize(width: 1160, height: 800))
        window.contentView = host
        try await settle(host)
        let web = try #require(descendants(host, of: WKWebView.self).first { $0.url == OrcaConversationView.entryURL })
        try await waitForOrcaDOM(web, """
            document.querySelectorAll('.pcr-branches [role=tab]').length === 8 &&
            document.querySelectorAll('[data-use-answer="7"]').length === 1 &&
            document.querySelector('[contenteditable=true]')?.textContent === '\(draft)'
            """)
        let evidence = ProcessInfo.processInfo.environment["PCR_UI_EVIDENCE"].map { URL(fileURLWithPath: $0) }
        func capture(_ name: String, view: NSView) async throws {
            guard let evidence else { return }
            try await settle(view)
            let bitmap: NSBitmapImageRep
            if let web = view as? WKWebView {
                let image = try await web.takeSnapshot(configuration: nil)
                let data = try #require(image.tiffRepresentation)
                bitmap = try #require(NSBitmapImageRep(data: data))
            } else {
                // Capture the reading area. The independent account footer
                // has its own fixture and no account in this local test.
                var bounds = view.bounds
                let footer = ConversationWindowChrome.statusBarHeight
                bounds.size.height -= footer
                if !view.isFlipped { bounds.origin.y += footer }
                bitmap = try #require(view.bitmapImageRepForCachingDisplay(in: bounds))
                view.cacheDisplay(in: bounds, to: bitmap)
            }
            let filename = (language == .english ? "en-" : "") + name + ".png"
            try #require(bitmap.representation(using: .png, properties: [:])).write(to: evidence.appendingPathComponent(filename))
        }
        // The active background should be in the right place even on first
        // layout, before a frame of motion is available to a hidden window.
        try await waitForOrcaDOM(web, """
            (() => {
                const tab = document.querySelector('[role=tab][aria-selected=true]')
                const fill = tab?.querySelector('.pcr-active-tab')
                if (!fill || tab.dataset.tabId !== '7') return false
                const a = tab.getBoundingClientRect(), b = fill.getBoundingClientRect()
                return b.width > 48 && Math.abs(a.x - b.x) < 1 && Math.abs(a.width-b.width) < 1 &&
                    getComputedStyle(fill).backgroundColor !== 'rgba(0, 0, 0, 0)'
            })()
            """)
        try await capture("reading", view: host)
        _ = try await web.evaluateJavaScript("""
            document.querySelector('[data-tab-id="2"]').dispatchEvent(
                new PointerEvent('pointermove', {bubbles:true,pointerType:'mouse'}))
            """)
        try await waitForOrcaDOM(web, """
            document.querySelector('.pcr-agent-peek .pcr-peek-text')?.textContent.includes('\(secondLine)')
            """)
        #expect(model.selectedAgent == 7 && model.promptSubmissionPlan == plan && model.prompt == draft)
        try await waitForOrcaDOM(web, """
            (() => {
                const box = document.querySelector('.pcr-agent-peek')
                if (!box || Number(getComputedStyle(box).opacity) < 0.98) return false
                const rect = box.getBoundingClientRect()
                return rect.width > 100 && rect.y > 0 && rect.bottom < innerHeight &&
                    rect.x >= 0 && rect.right <= innerWidth
            })()
            """)
        try await capture("preview", view: host)
        _ = try await web.evaluateJavaScript("""
            document.querySelector('[data-tab-id="2"]').dispatchEvent(
                new PointerEvent('pointerout', {bubbles:true,pointerType:'mouse'}))
            """)
        try await waitForOrcaDOM(web, "!document.querySelector('.pcr-agent-peek')")
        try await clickOrcaControl(".pcr-answer-actions button[aria-expanded=false]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "document.body.innerText.includes('\(reason)')")
        try await clickOrcaControl(".pcr-answer-actions button[aria-label='\(language.text("回答列表", "Answer list"))']", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "document.querySelector('.pcr-compact select')?.value === '7' && !document.querySelector('.pcr-branches')")
        #expect(model.resultsInspectorVisible)
        try await capture("answers", view: host)
        window.appearance = NSAppearance(named: .darkAqua)
        try await waitForOrcaDOM(web, "document.documentElement.classList.contains('dark')")
        try await checkExecutionContrast(in: web)
        try await capture("answers-dark", view: host)
        if evidence != nil {
            window.setContentSize(NSSize(width: 920, height: 650))
            try await waitForOrcaDOM(web, "innerWidth < 700")
            try await capture("answers-narrow", view: host)
            window.setContentSize(NSSize(width: 1160, height: 800))
            try await waitForOrcaDOM(web, "innerWidth > 760")
        }
        window.appearance = NSAppearance(named: .aqua)
        try await waitForOrcaDOM(web, "!document.documentElement.classList.contains('dark')")
        try await checkExecutionContrast(in: web)
        try press("answers.filter", in: host)
        try await settle(host)
        let field = try #require(descendants(host, of: NSTextField.self).first {
            $0.isEditable && $0.placeholderString == language.text("筛选名称或摘要", "Filter names or excerpts")
        })
        field.stringValue = language.text("通勤", "commute")
        NotificationCenter.default.post(name: NSControl.textDidChangeNotification, object: field)
        try await settle(host)
        let resultCount = try #require(nativeControls(in: host)["answers.filter.count"])
        let count = (resultCount.accessibilityValue() as String?) ?? (resultCount.accessibilityLabel() as String?)
        #expect(count == "1")
        try await capture("filtered", view: host)
        try press("answers.filter.close", in: host)
        try await settle(host)
        #expect(model.selectedAgent == 7 && model.prompt == draft)
        let wideWidth = web.frame.width
        #expect(wideWidth > 760 && wideWidth < 940)
        let comparisonStart = DispatchTime.now().uptimeNanoseconds
        try press("conversation.compare", in: host)
        let request = try #require(model.comparisonRequest)
        #expect(model.workbenchPresented)
        try await settle(host)
        #expect(web.isHiddenOrHasHiddenAncestor && !window.isVisible)
        let columns = try await waitForComparison([7: recommendedLine, 1: firstLine], in: host)
        let elapsed = Double(DispatchTime.now().uptimeNanoseconds - comparisonStart) / 1e6
        print("PERF comparison-both-visible-ms \(language.rawValue) \(elapsed)")
        let recommended = try #require(columns[7])
        #expect(try await recommended.evaluateJavaScript("document.querySelectorAll('ol li').length") as? Int == 3)
        try await capture("compare", view: host)
        try press("compare.reason.7", in: host)
        try await settle(host)
        #expect(nativeControls(in: host).values.contains(reason))
        try await capture("compare-reason", view: host)
        try press("compare.reason.7", in: host)
        try await settle(host)
        let left = try #require(nativeControls(in: host)["compare.read.7"])
        let before = left.accessibilityFrame() as CGRect
        try press("compare.swap", in: host)
        try await Task.sleep(for: .milliseconds(240))
        try await settle(host)
        let right = try #require(nativeControls(in: host)["compare.read.7"])
        let after = right.accessibilityFrame() as CGRect
        #expect(after.minX - before.minX > host.bounds.width * 0.4)
        let swapped = try await waitForComparison([7: recommendedLine, 1: firstLine], in: host)
        #expect(swapped[7] === columns[7] && swapped[1] === columns[1])
        try await capture("swapped", view: host)
        #expect(model.selectedAgent == 7 && model.prompt == draft && model.promptSubmissionPlan == plan)
        try press("compare.close", in: host)
        try await settle(host)
        #expect(model.resultsInspectorVisible && model.comparisonRequest == nil)
        model.resultsInspectorVisible = false
        try await waitForOrcaDOM(web, "document.querySelector('.pcr-branches [aria-selected=true]')?.dataset.tabId === '7'")
        #expect(!web.isHiddenOrHasHiddenAncestor)
        #expect(model.selectedAgent == 7 && model.promptSubmissionPlan == plan && model.prompt == draft)
        try await clickOrcaControl("button[aria-label='\(language.text("引用到续问", "Quote in follow-up"))']", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, """
            document.querySelector('[contenteditable=true]')?.textContent.includes('\(draft)') &&
            document.querySelector('[contenteditable=true]')?.textContent.includes('\(recommendedLine)')
            """)
        #expect(model.selectedAgent == 7 && model.activeRun?.finalizedAgent == nil)
        let other = ReviewContext(target: request.context.target, workspaceID: request.context.workspaceID,
                                  runID: run.runId, agent: 1, conversationID: request.context.conversationID)
        let missing = ReviewContext(target: other.target, workspaceID: other.workspaceID, runID: run.runId,
                                    agent: 99, conversationID: other.conversationID)
        model.presentAgentComparison(with: request.context)
        model.presentAgentComparison(with: missing)
        #expect(model.comparisonRequest == nil)
        model.presentAgentComparison(with: other)
        #expect(model.comparisonRequest?.otherAgent == 1 && model.comparisonRequest?.context.agent == 7)
        _ = try await waitForComparison([7: recommendedLine, 1: firstLine], in: host)
        try press("compare.quote.1", in: host)
        #expect(model.comparisonRequest == nil && model.selectedAgent == 7 && model.promptSubmissionPlan == plan)
        #expect(model.prompt.contains(draft) && model.prompt.contains("> " + answers[0]))
        #expect(model.prompt.contains(recommendedLine))
        try await waitForOrcaDOM(web, "document.querySelector('[contenteditable=true]')?.textContent.includes('\(firstLine)')")
        window.setContentSize(NSSize(width: 920, height: 650))
        window.appearance = NSAppearance(named: .darkAqua)
        model.resultsInspectorVisible = true
        try await settle(host)
        let second = ReviewContext(target: other.target, workspaceID: other.workspaceID, runID: other.runID,
                                   agent: 2, conversationID: other.conversationID)
        await model.readAnswer(second)
        try await waitForOrcaDOM(web, "document.querySelector('.pcr-compact select')?.value === '2' && document.body.innerText.includes('\(secondLine)')")
        #expect(model.selectedAgent == 2 && model.activeRun?.finalizedAgent == nil)
        #expect(web.bounds.width > 560 && web.bounds.width < 700)
        #expect(!web.isHiddenOrHasHiddenAncestor && web.visibleRect.height > 250)
        try await waitForOrcaDOM(web, """
            Array.from(document.querySelectorAll('[data-native-chat-window] p')).some(p => {
                const box = p.getBoundingClientRect()
                return p.innerText.includes('\(secondLine)') && box.bottom > 0 && box.top < innerHeight &&
                    p.contains(document.elementFromPoint(box.left + 8, box.top + 6))
            })
            """)
        // After hiding the split view for comparison, AppKit's offscreen
        // cacheDisplay can omit WebKit's separate layers. Capture those
        // layers through WebKit, and test real hit targets independently.
        try await capture("narrow-webkit", view: web)
        model.resultsInspectorVisible = false
        try await settle(host)
        try await waitForOrcaDOM(web, "!!document.querySelector('[data-tab-id=\"2\"][aria-selected=true]')")
        for number in [1, 2] {
            try await clickOrcaControl("[data-tab-id='\(number)']", in: web, expectsFirstMouse: false)
            let marker = String(answers[number - 1].prefix(10))
            try await waitForOrcaDOM(web, """
                document.querySelector('[role=tab][aria-selected=true]')?.dataset.tabId === '\(number)' &&
                Array.from(document.querySelectorAll('[data-native-chat-window] p')).some(p =>
                    p.innerText.includes('\(marker)') && p.getBoundingClientRect().height > 0)
                """)
            #expect(model.selectedAgent == number && model.activeRun?.finalizedAgent == nil)
        }
        try await capture("tabs-narrow-webkit", view: web)
        model.resultsInspectorVisible = true
        try await waitForOrcaDOM(web, "document.querySelector('.pcr-compact select')?.value === '2'")
        model.presentAgentComparison()
        let next = try #require(model.comparisonRequest)
        try await settle(host)
        try await capture("comparison-loading", view: host)
        _ = try await waitForComparison([2: secondLine, 7: recommendedLine], in: host)
        try await capture("comparison-narrow", view: host)
        await model.readAnswer(request.context, comparisonID: request.id)
        #expect(model.comparisonRequest?.id == next.id && model.selectedAgent == 2)
        await model.readAnswer(request.context, comparisonID: next.id)
        try await waitForOrcaDOM(web, "document.querySelector('.pcr-compact select')?.value === '7'")
        #expect(model.comparisonRequest == nil && model.selectedAgent == 7)
        #expect(model.prompt.contains(draft) && model.prompt.contains("> " + answers[0]))

        try await exerciseCachedSwitching(in: web, window: window, host: host, model: model, answers: answers)
        #expect(model.prompt.contains(draft))
    }

    @Test func comparedAnswersPreserveReadingPositionsAndRenderTheSameDocumentsAsChat() async throws {
        let model = AppModel(windowID: UUID())
        let window = makeWindow()
        defer { window.close(); model.stopWindowObservation() }
        model.selectedWorkspaceID = "two-stories"
        model.selectedConversationID = "compare-two"
        model.selectedAgent = 1
        var run = try fixtureRun(prompt: "Compare these accounts")
        run.agents = [agent(seconds: 2, number: 1), agent(seconds: 3, number: 2, recommended: false)]
        model.activeRun = run
        let intro = #"""
        The first estimate is $\frac{1}{2}$.

        ~~~swift
        let passages = 42
        ~~~
        """#
        for number in 1...2 {
            let paragraphs = (1...60).map { "\n\nPassage \($0) from answer \(number). Read alongside the other source." }.joined()
            let source = "Source \(number). \(intro)\(paragraphs)\n\n<oai-mem-citation>internal-only</oai-mem-citation>"
            model.transcripts[number] = AgentTranscript(sourceRunID: run.runId, sourceAgent: number,
                finalMessage: source, finalMessageHasMore: false, finalMessageReadStatus: "success")
        }
        let context = ReviewContext(target: model.client.currentTarget(), workspaceID: "two-stories",
            runID: run.runId, agent: 1, conversationID: "compare-two")
        let request = AgentComparisonRequest(context: context, agents: [1, 2], otherAgent: 2)
        model.comparisonRequest = request
        let host = NSHostingView(rootView: AgentComparisonView(request: request)
            .environment(\.scenePhase, .inactive).environment(\.accessibilityEnabled, true)
            .transaction { $0.animation = nil; $0.disablesAnimations = true }
            .environmentObject(model).environmentObject(model.convState))
        window.appearance = NSAppearance(named: .darkAqua)
        window.setContentSize(NSSize(width: 1140, height: 680))
        window.contentView = host
        let markers = [1: "Source 1", 2: "Source 2"]
        let readers = try await waitForComparison(markers, in: host)
        let selector = "document.querySelector('[data-pcr-answer-reader]')"
        for (agent, web) in readers {
            try await waitForOrcaDOM(web, """
                document.querySelector('.katex-html')?.getBoundingClientRect().height > 0 &&
                document.querySelector('[data-native-chat-code-content]')?.textContent.includes('let passages = 42') &&
                \(selector).textContent.includes('Passage 60 from answer \(agent)') &&
                !\(selector).textContent.includes('internal-only') && \(selector).scrollTop === 0
                """)
            #expect(try await web.evaluateJavaScript("document.documentElement.classList.contains('dark')") as? Bool == true)
            #expect((web.underPageBackgroundColor.usingColorSpace(.sRGB)?.redComponent ?? 1) < 0.2)
            _ = try await web.evaluateJavaScript("\(selector).scrollTop = \(agent * 320)")
        }
        try press("compare.swap", in: host)
        try await settle(host)
        let visible = descendants(host, of: WKWebView.self).filter { !$0.isHiddenOrHasHiddenAncestor }
        #expect(visible.count == 2)
        for (agent, web) in readers {
            #expect(visible.contains(web))
            #expect(try await web.evaluateJavaScript("\(selector).scrollTop") as? Int == agent * 320)
        }
        let first = try #require(readers[1])
        let second = try #require(readers[2])
        #expect(first.convert(first.bounds, to: host).minX > second.convert(second.bounds, to: host).minX)
        #expect(model.selectedAgent == 1 && model.comparisonRequest?.id == request.id)
    }

    private func waitForComparison(_ markers: [Int: String], in host: NSView) async throws -> [Int: WKWebView] {
        let deadline = ContinuousClock.now + .seconds(5)
        while ContinuousClock.now < deadline {
            host.layoutSubtreeIfNeeded()
            var readers = [Int: WKWebView]()
            for web in descendants(host, of: WKWebView.self)
                where !web.isHiddenOrHasHiddenAncestor && web.url == OrcaConversationView.entryURL {
                let result = try? await web.evaluateJavaScript("""
                    (() => {
                      const article = document.querySelector('[data-pcr-answer-reader]')
                      const p = article?.querySelector('p')
                      if (!p || document.querySelector('[contenteditable=true]')) return null
                      const box = p.getBoundingClientRect()
                      if (box.height <= 0 || !p.contains(document.elementFromPoint(box.x+6, box.y+6))) return null
                      return [article.dataset.pcrMessageId, article.innerText]
                    })()
                    """)
                guard let row = result as? [String], row.count == 2,
                      let first = markers.first(where: { row[0] == "answer-\($0.key)" }),
                      row[1].contains(first.value) else { continue }
                readers[first.key] = web
            }
            if readers.count == markers.count { return readers }
            try await Task.sleep(for: .milliseconds(15))
        }
        throw NSError(domain: "Both answer columns must show the requested text", code: 1)
    }

    // Read the first frame, before a transition can hide an illegible theme.
    private func checkExecutionContrast(in web: WKWebView) async throws {
        let value = try await web.evaluateJavaScript("""
            (() => {
                const button = document.querySelector('.pcr-execution-trigger')
                const pixel = document.createElement('canvas').getContext('2d')
                const paint = color => {
                    pixel.fillStyle = color
                    pixel.fillRect(0, 0, 1, 1)
                }
                const luminance = () => {
                    const [r, g, b] = Array.from(pixel.getImageData(0, 0, 1, 1).data, byte => {
                        const x = byte / 255
                        return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4
                    })
                    return 0.2126*r + 0.7152*g + 0.0722*b
                }
                paint(document.documentElement.classList.contains('dark') ? 'black' : 'white')
                const surfaces = []
                for (let el = button; el; el = el.parentElement) surfaces.push(getComputedStyle(el).backgroundColor)
                surfaces.reverse().forEach(paint)
                const background = luminance()
                paint(getComputedStyle(button).color)
                const foreground = luminance()
                return (Math.max(foreground, background) + 0.05) / (Math.min(foreground, background) + 0.05)
            })()
            """)
        let ratio = try #require(value as? Double)
        #expect(ratio >= 4.5)
        if ProcessInfo.processInfo.environment["PCR_MEASURE_NAVIGATION"] == "1" {
            print("PERF execution-trigger-first-frame-contrast \(ratio)")
        }
    }

    private func exerciseCachedSwitching(in web: WKWebView, window: NSWindow, host: NSView, model: AppModel,
                                         answers: [String]) async throws {
        // Exercise the real mouse and web bridge in a non-key window. A new
        // highlight alone is insufficient – the requested answer must be visible.
        model.resultsInspectorVisible = false
        window.setContentSize(NSSize(width: 1320, height: 760))
        try await waitForOrcaDOM(web, "document.querySelectorAll('.pcr-branches [role=tab]').length === 8")
        try await settle(host)
        let benchmark = ProcessInfo.processInfo.environment["PCR_MEASURE_NAVIGATION"] == "1"
        let sequence = benchmark ? [2, 4, 5, 3, 6, 8, 6, 3, 5, 4, 2, 8] : [2, 6]
        var samples = [Double]()
        for target in sequence {
            let marker = String(answers[target - 1].prefix(10))
            let start = DispatchTime.now().uptimeNanoseconds
            try await clickOrcaControl("[data-tab-id='\(target)']", in: web, expectsFirstMouse: false)
            try await waitForOrcaDOM(web, """
                document.querySelector('[role=tab][aria-selected=true]')?.dataset.tabId === '\(target)' &&
                Array.from(document.querySelectorAll('p')).some(p =>
                    !p.closest('[contenteditable]') && p.innerText.includes('\(marker)') && p.getClientRects().length > 0)
                """)
            samples.append(Double(DispatchTime.now().uptimeNanoseconds - start) / 1e6)
            #expect(model.selectedAgent == target && model.activeRun?.finalizedAgent == nil)
        }
        #expect(!window.isVisible && !window.isKeyWindow)
        if benchmark {
            print("PERF cached-answer-click-ms \(samples)")
        }
    }

    // SwiftUI's in-process accessibility nodes expose the public selectors
    // without necessarily declaring NSAccessibilityProtocol conformance.
    private struct Controls {
        var byID: [String: AnyObject] = [:]
        var values = Set<String>()
        subscript(_ id: String) -> AnyObject? { byID[id] }
    }

    private func nativeControls(in host: NSView) -> Controls {
        var seen = Set<ObjectIdentifier>()
        var controls = Controls()
        func visit(_ object: NSObject) {
            guard seen.insert(ObjectIdentifier(object)).inserted, !(object is WKWebView) else { return }
            let item: AnyObject = object
            if object.responds(to: NSSelectorFromString("accessibilityIdentifier")),
               let id = item.accessibilityIdentifier() as String?,
               id.hasPrefix("answers.") || id.hasPrefix("compare.") || id == "conversation.compare" {
                controls.byID[id] = item
            }
            // Selectable SwiftUI text is bridged by AppKit. Its value remains
            // accessible even when the SwiftUI identifier is not forwarded.
            if object.responds(to: NSSelectorFromString("accessibilityValue")) {
                let value: Any? = item.accessibilityValue()
                if let string = value as? String { controls.values.insert(string) }
            }
            if object.responds(to: NSSelectorFromString("accessibilityChildren")),
               let children = item.accessibilityChildren() as [Any]? {
                for case let child as NSObject in children { visit(child) }
            }
            if let view = object as? NSView {
                for child in view.subviews { visit(child) }
            }
        }
        visit(host)
        return controls
    }
    private func press(_ id: String, in host: NSView, sourceLocation: SourceLocation = #_sourceLocation) throws {
        let button = try #require(nativeControls(in: host)[id], "Missing control \(id)", sourceLocation: sourceLocation)
        try #require(button.accessibilityPerformPress() as Bool, "Cannot press \(id)", sourceLocation: sourceLocation)
    }
}
