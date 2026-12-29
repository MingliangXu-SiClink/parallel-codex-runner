import AppKit
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct ResultInspectorTests {
    @Test func overflowingAgentTabsScrollBothWaysWithoutCoveringTheirLowerEdge() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("unused.sock"),
            tokenURL: directory.appendingPathComponent("unused.token")), windowID: UUID(),
            desktopStateStore: DesktopStateStore(directory: directory))
        defer {
            model.stopWindowObservation()
            try? FileManager.default.removeItem(at: directory)
        }
        var run = try fixtureRun()
        run.agents = (1...8).map { agent(seconds: 1, number: $0) }
        model.workspaces = [RemoteWorkspace(workspaceId: "scroll-test", path: directory.path, name: "Tabs",
            lastRunId: run.runId, lastResumeSessionId: "", runStatus: nil, runWorkerActive: nil,
            runAgentsTotal: nil, runAgentsFinished: nil, runAgentsFailed: nil, selected: true,
            available: true, readable: true, writable: true, settings: nil)]
        model.selectedWorkspaceID = "scroll-test"
        model.activeRun = run
        model.selectedAgent = 1
        model.transcripts[2] = AgentTranscript(sourceRunID: run.runId, sourceAgent: 2,
            finalMessage: "Second answer", finalMessageHasMore: false, finalMessageReadStatus: "success")
        for id in [1, 3, 4, 8] {
            let body = id == 8 ? String(repeating: "Read this longer answer.\n\n", count: 64) : "Short answer \(id)"
            model.transcripts[id] = AgentTranscript(sourceRunID: run.runId, sourceAgent: id,
                finalMessage: body, finalMessageHasMore: false, finalMessageReadStatus: "success")
        }
        let host = NSHostingView(rootView: WorkspaceWorkbench()
            .environmentObject(model).environmentObject(model.convState))
        let window = makeWindow()
        defer { window.close() }
        window.setContentSize(NSSize(width: 420, height: 600))
        window.contentView = host
        try await settle(host)
        let web = try #require(descendants(host, of: WKWebView.self).first { $0.url == OrcaConversationView.entryURL })
        try await waitForOrcaDOM(web, """
            (() => { const strip = document.querySelector('[role=tablist]')
                return strip && strip.scrollWidth - strip.clientWidth > 160 })()
            """)
        for delta in [160, -160] {
            let result = try #require(try await web.callAsyncJavaScript("""
                const strip = document.querySelector('[role=tablist]')
                const before = strip.scrollLeft
                strip.dispatchEvent(new WheelEvent('wheel', { deltaY: delta, bubbles: true, cancelable: true }))
                const rect = strip.getBoundingClientRect()
                const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.bottom - 2)
                return {
                    moved: (strip.scrollLeft - before) * delta > 0,
                    tabAtEdge: Boolean(hit?.closest('[role=tab]')),
                    nativeThumbHidden: getComputedStyle(strip).scrollbarWidth === 'none'
                        || getComputedStyle(strip, '::-webkit-scrollbar').height === '0px',
                    hasIndicator: Boolean(document.querySelector('[data-testid="tab-strip-scroll-indicator"]'))
                }
                """, arguments: ["delta": delta], in: nil, contentWorld: .page) as? [String: Bool])
            #expect(result["moved"] == true)
            #expect(result["tabAtEdge"] == true)
            #expect(result["nativeThumbHidden"] == true)
            #expect(result["hasIndicator"] == false)
            #expect(model.selectedAgent == 1)
        }
        try await clickOrcaControl("[data-tab-id='2']", in: web)
        try await waitForOrcaDOM(web, "document.querySelector('[data-tab-id=\"2\"]')?.getAttribute('aria-selected') === 'true'")
        #expect(model.selectedAgent == 2)

        // All three events originate in the same painted web frame. The last
        // choice must win even when Swift has already published the first one.
        _ = try await web.evaluateJavaScript("""
            (() => {
                window.originalStrip = document.querySelector('.pcr-branches')
                for (const id of [3,4,2]) document.querySelector('[data-tab-id="'+id+'"]').click()
                document.querySelector('[data-tab-id="2"]').focus()
                document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key:'End', bubbles:true}))
            })()
            """)
        try await waitForOrcaDOM(web, """
            document.querySelector('.pcr-branches')===window.originalStrip &&
            document.activeElement.dataset.tabId === '8' &&
            document.querySelector('[data-tab-id="8"][aria-selected=true]') != null &&
            document.body.innerText.includes('Read this longer answer') &&
            !document.body.innerText.includes('Second answer')
            """)
        #expect(model.selectedAgent == 8)
        let pinned = try await web.evaluateJavaScript("""
            (() => {
                const strip = window.originalStrip, scroller = document.querySelector('[data-native-chat-scroll]')
                const current = strip.querySelector('[aria-selected=true]').getBoundingClientRect()
                const {top,right,left} = strip.getBoundingClientRect()
                const before = scroller.scrollTop
                scroller.scrollTop = before > 10 ? 0 : scroller.scrollHeight
                return Math.abs(before - scroller.scrollTop) > 10 && strip.getBoundingClientRect().top === top
                    && current.right <= right+1 && current.left >= left-1
            })()
            """) as? Bool
        #expect(pinned == true)
        _ = try await web.evaluateJavaScript("""
            document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight', bubbles:true}))
            """)
        try await waitForOrcaDOM(web, """
            document.activeElement.dataset.tabId === '1' &&
            document.querySelector('.pcr-branches [aria-selected=true]')?.dataset.tabId === '1' &&
            document.body.innerText.includes('Short answer 1')
            """)
        #expect(model.selectedAgent == 1)
        #expect(model.activeRun?.finalizedAgent == nil)
    }

    @Test func pinnedAgentTabsShowOnlyNumberedLabelsWhenTheAnswerChanges() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let id = UUID()
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("unused.sock"),
            tokenURL: directory.appendingPathComponent("unused.token")), windowID: id,
            desktopStateStore: DesktopStateStore(windowID: id, directory: directory))
        defer {
            model.stopWindowObservation()
            try? FileManager.default.removeItem(at: directory)
        }
        var run = try fixtureRun()
        run.agents = [agent(seconds: 1), agent(seconds: 1, number: 2, name: "Custom agent title"),
                      agent(seconds: 1, number: 3, role: "synthesis")]
        model.workspaces = [RemoteWorkspace(workspaceId: "tabs", path: directory.path, name: "Tabs",
            lastRunId: run.runId, lastResumeSessionId: "", runStatus: nil, runWorkerActive: nil,
            runAgentsTotal: nil, runAgentsFinished: nil, runAgentsFailed: nil, selected: true,
            available: true, readable: true, writable: true, settings: nil)]
        model.selectedWorkspaceID = "tabs"
        model.activeRun = run
        model.selectedAgent = 1
        let window = makeWindow()
        defer { window.close() }
        let host = NSHostingView(rootView: WorkspaceWorkbench().environmentObject(model).environmentObject(model.convState))
        window.setContentSize(NSSize(width: 980, height: 640))
        window.contentView = host
        try await settle(host)
        let web = try #require(descendants(host, of: WKWebView.self).first { $0.url == OrcaConversationView.entryURL })
        let labels = ["Agent 1", "Agent 2", model.appLanguage.text("综合 1", "Synthesis 1")]
        let check = """
            document.querySelectorAll('[role=tablist]').length === 1 &&
            \(try String(decoding: JSONEncoder().encode(labels), as: UTF8.self)).every((label, i) => {
                const tab = document.querySelector('[role=tab][data-tab-id="' + (i + 1) + '"]')
                return tab?.innerText.trim() === label && tab.getAttribute('aria-label') === label
                    && tab.getAttribute('aria-description')?.length > 0 && !tab.title
                    && !tab.closest('[data-native-chat-scroll]')
            })
            """
        try await waitForOrcaDOM(web, check)
        model.transcripts[1] = AgentTranscript(sourceRunID: run.runId, sourceAgent: 1,
            finalMessage: "我是算法专家，这是一段很长的回答。")
        model.selectedAgent = 2
        try await waitForOrcaDOM(web, "document.querySelector('[role=tab][data-tab-id=\"2\"]')?.getAttribute('aria-selected') === 'true'")
        try await waitForOrcaDOM(web, check)
    }

    @Test(arguments: [false, true])
    func stoppedConversationInspectorAndComposerAgreeWithoutOpeningAWindow(_ hasSavedConversation: Bool) async throws {
        _ = NSApplication.shared
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("stopped-inspector-\(UUID())")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("unused.sock"),
            tokenURL: directory.appendingPathComponent("unused.token")), windowID: UUID(),
            desktopStateStore: DesktopStateStore(directory: directory))
        defer {
            model.stopWindowObservation()
            try? FileManager.default.removeItem(at: directory)
        }
        let session = hasSavedConversation ? "\"saved-conversation-session\"" : "null"
        let run = try JSONDecoder().decode(RunSummary.self, from: Data("""
            {"runId":"stopped-inspector","status":"discarded","conversationId":"saved-conversation",
             "workspace":"/tmp/stopped-inspector","prompt":"The cancelled request",
             "config":{"resumeSessionId":\(session),"syncBack":true},
             "createdAt":"2026-10-09","updatedAt":"2026-10-09","syncedBack":false,
             "workspacesDeleted":true,"codexHomesDeleted":true,"artifactsAvailable":false,
             "workerActive":false,"workerAvailable":false,"eventCount":0,
             "agents":[{"agent":1,"name":"Agent 1","status":"cancelled","rejected":false,
                        "recommended":false,"finalized":false,"reasoningTokenCounts":{},
                        "canContinue":false,"workspaceAvailable":false}]}
            """.utf8))
        model.workspaces = [try JSONDecoder().decode(RemoteWorkspace.self, from: Data("""
            {"workspaceId":"stopped-inspector","name":"Stopped conversation","path":"/tmp/stopped-inspector",
             "lastRunId":"stopped-inspector","lastResumeSessionId":"unrelated-session",
             "selected":true,"available":true,"readable":true,"writable":true}
            """.utf8))]
        model.selectedWorkspaceID = "stopped-inspector"
        model.selectedConversationID = "saved-conversation"
        model.workspaceConversations = [.init(id: "saved-conversation", title: "Conversation", runs: [run], resumeSession: nil)]
        model.activeRun = run
        model.selectedAgent = 1
        model.appLanguage = .chinese
        model.daemonOnline = true
        model.settings.resumeSessionID = "unrelated-session"
        model.prompt = "A new question, not the cancelled request"
        let plan = model.promptSubmissionPlan
        #expect(plan == .start(resuming: hasSavedConversation))
        let canSend = model.canSubmitPrompt
        #expect(canSend)
        let label = ResultAgentContext.text(run: run, viewedAgent: 1, submissionPlan: plan, language: .chinese)
        #expect(label == (hasSavedConversation ? "本轮已停止；下一条消息从已保存的对话继续" : "本轮已停止；下一条消息将开始新对话"))
        #expect(!run.agents[0].mayContinue)
        for scheme in [ColorScheme.light, .dark] {
            for size in [AppTextSize.standard, .extraLarge] {
                let host = NSHostingView(rootView: ConversationResultsInspector(run: run)
                    .environmentObject(model).environmentObject(model.convState).environment(\.appLanguage, .chinese)
                    .environment(\.appTextSize, size).environment(\.colorScheme, scheme))
                let window = makeWindow()
                defer { window.close() }
                window.setContentSize(NSSize(width: 440, height: 600))
                window.contentView = host
                try await settle(host)
                #expect(!window.isVisible)
                #expect(descendants(host, of: NSProgressIndicator.self).isEmpty)
                let image = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
                host.cacheDisplay(in: host.bounds, to: image)
                let colors = Set(stride(from: 0, to: image.pixelsHigh, by: 16).flatMap { y in
                    stride(from: 0, to: image.pixelsWide, by: 16).compactMap { x -> String? in
                        image.colorAt(x: x, y: y)?.usingColorSpace(.sRGB)?.description
                    }
                })
                #expect(colors.count > 4, "The real inspector must render nonblank content offscreen.")
                if let path = ProcessInfo.processInfo.environment["PCR_STOPPED_CONTINUATION_EVIDENCE"] {
                    let output = URL(fileURLWithPath: path, isDirectory: true)
                    try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
                    let filename = "stopped-\(hasSavedConversation ? "saved" : "new")-\(scheme)-\(size).png"
                    try #require(image.representation(using: .png, properties: [:])).write(to: output.appendingPathComponent(filename))
                }
                #expect(!window.isVisible)
            }
        }
    }

    @Test
    func executionSymbolsDistinguishWorkPreparationWaitingAndCompletion() throws {
        let states = [
            "running": "circle.fill", "RUNNING": "circle.fill",
            "starting": "gearshape", "copying": "gearshape",
            "waiting_for_models": "clock", "queued": "clock",
            "stopping": "stop.circle", "success": "circle.fill",
            "failed": "xmark.circle.fill", "error": "xmark.circle.fill",
            "unavailable": "exclamationmark.circle.fill", "unknown": "circle",
        ]
        for (status, symbol) in states {
            #expect(ResultStatusGlyph.symbol(for: status) == symbol)
            #expect(NSImage(systemSymbolName: symbol, accessibilityDescription: nil) != nil)
        }
        for status in ["killed", "cancelled", "canceled", "interrupted", "stopped"] {
            #expect(ResultStatusGlyph.symbol(for: status) == "stop.circle.fill")
        }
        #expect(ResultStatusGlyph.color(for: "running") == .blue)
        #expect(ResultStatusGlyph.color(for: "success") == .green)
        #expect(ResultStatusGlyph.color(for: "stopping") == .orange)
        #expect(ResultStatusGlyph.color(for: "failed") == .red)
        var value = agent(seconds: nil)
        value.status = "waiting_for_models"
        #expect(value.compactStatusLabel(language: .chinese) == "等待模型")
        #expect(value.compactStatusLabel(language: .english) == "Waiting for model")
        value.status = "queued"
        #expect(value.compactStatusLabel(language: .chinese) == "排队中")
        #expect(value.compactStatusLabel(language: .english) == "Queued")
        value.status = "stopping"
        #expect(value.compactStatusLabel(language: .chinese) == "正在停止")
    }

    @Test
    func executionGlyphsHaveStableSizeAndNeverCreateLoadingIndicators() async throws {
        _ = NSApplication.shared
        let window = makeWindow()
        defer { window.close() }
        for scheme in [ColorScheme.light, .dark] {
            for size in AppTextSize.allCases {
                for status in ["running", "starting", "copying", "waiting_for_models", "queued",
                               "stopping", "success", "failed", "unavailable", "interrupted"] {
                    let host = NSHostingView(rootView: ResultStatusGlyph(status: status)
                        .environment(\.appTextSize, size).environment(\.colorScheme, scheme))
                    window.contentView = host
                    try await settle(host)
                    #expect(descendants(host, of: NSProgressIndicator.self).isEmpty)
                    #expect(abs(host.fittingSize.width - 12 * size.scale) < 1)
                    #expect(abs(host.fittingSize.height - 12 * size.scale) < 1)
                }
            }
        }
    }

    @Test
    func sidebarDotsRetainTheirColorAndSizeWhenActivityStops() async throws {
        _ = NSApplication.shared
        func content(pulsing: Bool) -> some View {
            HStack {
                ParallelCodexStatusDot(color: .orange, size: 5, isPulsing: pulsing)
                ParallelCodexStatusDot(color: .green, size: 5)
            }
        }
        let host = NSHostingView(rootView: content(pulsing: true))
        let window = makeWindow()
        defer { window.close() }
        window.contentView = host
        try await settle(host)
        #expect(!window.isVisible)
        let dots = descendants(host, of: NativeExecutionActivityView.self)
        #expect(dots.count == 2)
        for dot in dots {
            dot.updateVisibility(true)
            #expect(dot.indicatorLayer.frame.size == CGSize(width: 5, height: 5))
        }
        #expect(dots.first?.indicatorLayer.animation(forKey: NativeExecutionActivityView.animationKey) != nil)
        #expect(dots.last?.indicatorLayer.animationKeys()?.isEmpty != false)
        let colors = dots.map { $0.indicatorLayer.backgroundColor }
        #expect(colors[0] != colors[1], "Working workspace dots keep their existing accent color.")
        host.rootView = content(pulsing: false)
        try await settle(host)
        let reduced = descendants(host, of: NativeExecutionActivityView.self)
        for dot in reduced {
            dot.updateVisibility(true)
            #expect(dot.indicatorLayer.animationKeys()?.isEmpty != false)
            #expect(dot.indicatorLayer.opacity == 1)
            #expect(dot.indicatorLayer.frame.size == CGSize(width: 5, height: 5))
        }
        #expect(reduced.map { $0.indicatorLayer.backgroundColor } == colors)
    }

    @Test
    func metricsUseTheEntireReasoningHistoryAndKeepUnknownDistinctFromZero() {
        let metrics = ResultDetailMetrics(agent: agent(seconds: 181, tokens: 27, counts: ["1545": 1, "516": 2, "27": 1]))
        #expect(metrics.duration == "3m 1s")
        #expect(metrics.reasoningTokens == 2604)
        let unknown = ResultDetailMetrics(agent: agent(seconds: nil, tokens: nil))
        #expect(unknown.duration == nil)
        #expect(unknown.reasoningTokens == nil)
        let zero = ResultDetailMetrics(agent: agent(seconds: 0, tokens: 0))
        #expect(zero.duration == "0s")
        #expect(zero.reasoningTokens == 0)
        #expect(ResultDetailMetrics(agent: agent(seconds: -.infinity)).duration == nil)
        #expect(ResultDetailMetrics(agent: agent(seconds: -1e100)).duration == "0s")
    }

    @Test
    func elapsedUsesTheActualAgentStartAndKeepsIncreasingAcrossReopening() throws {
        var running = agent(seconds: nil)
        running.status = "running"
        running.startedAt = "2026-09-18T10:00:00Z"
        let now = try #require(parseInternetDate("2026-09-18T10:03:01Z"))
        let timing = ResultElapsedTime(agent: running)
        #expect(timing.isLive)
        #expect(ResultDetailMetrics(agent: running, now: now).duration == "3m 1s")
        #expect(ResultDetailMetrics(agent: running, now: now.addingTimeInterval(1)).duration == "3m 2s")
        #expect(ResultDetailMetrics(agent: running, now: now.addingTimeInterval(60)).duration == "4m 1s")
        #expect(ResultDetailMetrics(agent: running, now: now.addingTimeInterval(3600)).duration == "1h 3m 1s")
        running.startedAt = "2026-09-18T10:03:00Z"
        #expect(ResultDetailMetrics(agent: running, now: now).duration == "1s", "Retry starts a new attempt")
    }

    @Test
    func queuedFinishedInterruptedAndMissingStartDoNotRunAFalseClock() throws {
        let now = try #require(parseInternetDate("2026-09-18T10:10:00Z"))
        var value = agent(seconds: nil)
        value.startedAt = "2026-09-18T10:00:00Z"
        for status in ["queued", "copying", "starting", "resuming", "submitting"] {
            value.status = status
            #expect(ResultElapsedTime(agent: value).isWaiting)
            #expect(!ResultElapsedTime(agent: value).isLive)
            #expect(ResultDetailMetrics(agent: value, now: now).duration == nil)
        }
        for status in ["success", "failed", "interrupted", "cancelled"] {
            value.status = status
            #expect(!ResultElapsedTime(agent: value).isLive)
            #expect(ResultDetailMetrics(agent: value, now: now).duration == nil)
        }
        value.finishedAt = "2026-09-18T10:03:01Z"
        #expect(ResultDetailMetrics(agent: value, now: now).duration == "3m 1s")
        #expect(ResultDetailMetrics(agent: value, now: now.addingTimeInterval(500)).duration == "3m 1s")
        var completed = agent(seconds: 182)
        completed.startedAt = value.startedAt
        completed.finishedAt = value.finishedAt
        #expect(ResultDetailMetrics(agent: completed, now: now).duration == "3m 2s")
        value.status = "running"
        value.finishedAt = nil
        value.startedAt = nil
        #expect(!ResultElapsedTime(agent: value).isLive)
        #expect(ResultDetailMetrics(agent: value, now: now).duration == nil)
        value.startedAt = "invalid date"
        #expect(!ResultElapsedTime(agent: value).isLive)
        value.startedAt = "2026-09-18T10:11:00Z"
        #expect(ResultDetailMetrics(agent: value, now: now).duration == "0s")
    }

    @Test
    func acceptedTurnAndMeasuredExecutionExcludePreparation() throws {
        var value = agent(seconds: 900)
        value.status = "waiting_for_output"
        value.startedAt = "2026-09-18T10:00:00Z"
        let now = try #require(parseInternetDate("2026-09-18T10:00:12Z"))
        #expect(value.isRunning)
        #expect(ResultElapsedTime(agent: value).isLive)
        #expect(ResultDetailMetrics(agent: value, now: now).duration == "12s")
        value.status = "success"
        value.finishedAt = "2026-09-18T10:02:00Z"
        value.phaseTimings = ["resuming": 800, "waiting_for_output": 10, "working": 90, "cleanup": 5]
        #expect(ResultDetailMetrics(agent: value, now: now).duration == "1m 40s")
    }

    @Test
    func optionalTimingFieldsDecodeFromNewAndOldDaemonSummaries() throws {
        let encoded = try JSONEncoder().encode(agent(seconds: nil))
        var payload = try #require(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        payload["startedAt"] = "2026-09-18T10:00:00.125+00:00"
        payload["finishedAt"] = "2026-09-18T10:00:10.125+00:00"
        let decoded = try JSONDecoder().decode(RunAgentSummary.self,
            from: JSONSerialization.data(withJSONObject: payload))
        #expect(decoded.startedAt == payload["startedAt"] as? String)
        #expect(ResultElapsedTime(agent: decoded).seconds(at: .now) == 10)
        let legacy = try JSONDecoder().decode(RunAgentSummary.self, from: encoded)
        #expect(legacy.startedAt == nil && legacy.finishedAt == nil)
    }

    @Test
    func compactInspectorStaysBoundedInsteadOfReplacingTheEntireConversation() {
        for available in [CGSize(width: 700, height: 800), CGSize(width: 320, height: 380)] {
            for textSize in AppTextSize.allCases {
                let size = ResultInspectorLayout.overlaySize(available: available, textScale: textSize.scale)
                #expect(size.width <= available.width - 32)
                #expect(size.height <= available.height - 32)
                #expect(size.width > 0 && size.height > 0)
            }
        }
        #expect(ResultInspectorLayout.overlaySize(available: CGSize(width: 900, height: 800), textScale: 1).width == 440)
    }

    @Test
    func detailsRenderAcrossAppearanceLanguageAndFontSizeWithoutInvokingActions() async throws {
        _ = NSApplication.shared
        let run = try JSONDecoder().decode(RunSummary.self, from: Data("""
        {"runId":"result-qa","status":"completed","workspace":"/tmp/qa","prompt":"QA",
         "createdAt":"2026-09-08","updatedAt":"2026-09-08","config":{},
         "syncedBack":false,"workspacesDeleted":false,"codexHomesDeleted":false,
         "artifactsAvailable":true,"workerActive":false,"workerAvailable":false,
         "eventCount":0,"agents":[]}
        """.utf8))
        let summary = AgentDiffSummary(changes: [
            AgentFileChange(status: "M", path: "Sources/ConversationResultsInspector.swift")
        ])
        var actions = 0
        for scheme in [ColorScheme.light, .dark] {
            for language in [AppLanguage.english, .chinese] {
                for textSize in AppTextSize.allCases {
                    let content = ConversationResultDetails(
                        liveMetrics: ActiveRunMetrics(),
                        run: run,
                        agent: agent(seconds: 181, tokens: 27, counts: ["1545": 1, "516": 2, "27": 1]),
                        page: .constant(.overview),
                        answer: "[Result report](report.md) [运行记录](run.json) [Archive](output.zip) [Figures](figures/)",
                        openReference: { _ in actions += 1 }, diffSummary: summary, diffLoading: false,
                        showDiff: { actions += 1 }
                    )
                    .background(ParallelCodexVisualStyle.inspector)
                    .environment(\.appLanguage, language)
                    .environment(\.appTextSize, textSize)
                    .environment(\.colorScheme, scheme)
                    let image = try await renderNative(content)
                    #expect(image.pixelsWide >= 320)
                    #expect(image.pixelsHigh >= 520)
                    if let directory = ProcessInfo.processInfo.environment["PCR_QA_ARTIFACT_DIR"],
                       language == .chinese, textSize == .standard || textSize == .extraLarge {
                        let data = try #require(image.representation(using: .png, properties: [:]))
                        try data.write(to: URL(fileURLWithPath: directory)
                            .appendingPathComponent("review-links-\(scheme)-\(textSize).png"))
                    }
                }
            }
        }
        #expect(actions == 0, "Inspecting a result must not invoke a file or branch action.")
    }

    @Test
    func liveElapsedRendersInBothThemesWithoutGrowingTheInspector() async throws {
        let run = try JSONDecoder().decode(RunSummary.self, from: Data("""
        {"runId":"timing-qa","status":"running","workspace":"/tmp/qa","prompt":"QA",
         "createdAt":"2026-09-18","updatedAt":"2026-09-18","config":{},
         "syncedBack":false,"workspacesDeleted":false,"codexHomesDeleted":false,
         "artifactsAvailable":true,"workerActive":true,"workerAvailable":true,
         "eventCount":0,"agents":[]}
        """.utf8))
        var running = agent(seconds: nil, tokens: 1545)
        running.status = "running"
        running.startedAt = ISO8601DateFormatter().string(from: Date.now.addingTimeInterval(-3621))
        for scheme in [ColorScheme.dark, .light] {
            let content = ConversationResultDetails(liveMetrics: ActiveRunMetrics(), run: run, agent: running,
                page: .constant(.overview), diffSummary: nil, diffLoading: false, showDiff: {})
                .background(scheme == .dark ? Color(white: 0.075) : Color.white)
                .environment(\.appLanguage, .chinese)
                .environment(\.colorScheme, scheme)
            let image = try await renderNative(content)
            if let directory = ProcessInfo.processInfo.environment["PCR_QA_ARTIFACT_DIR"] {
                let data = try #require(image.representation(using: .png, properties: [:]))
                try data.write(to: URL(fileURLWithPath: directory)
                    .appendingPathComponent("result-timing-\(scheme).png"))
            }
        }
    }

    @Test
    func scrollFadesOnlyEdgesWithContentOutsideTheViewport() {
        func edges(y: CGFloat, height: CGFloat = 500, viewport: CGFloat = 100) -> InspectorScrollEdges {
            InspectorScrollEdges(content: CGRect(x: 0, y: y, width: 320, height: height),
                                 viewportHeight: viewport)
        }
        #expect(!edges(y: 0).top && edges(y: 0).bottom)
        #expect(edges(y: -100).top && edges(y: -100).bottom)
        #expect(edges(y: -400).top && !edges(y: -400).bottom)
        #expect(!edges(y: 0, height: 80).top && !edges(y: 0, height: 80).bottom)
        #expect(!edges(y: 0, viewport: 600).bottom, "Resizing until all content fits removes the fade.")
        #expect(!edges(y: 0, viewport: 0).bottom)
        #expect(!edges(y: -0.2).top, "Subpixel layout changes must not flicker the fade.")
        #expect(!edges(y: 0, height: 100.2).bottom)
    }

    @Test
    func nativeScrollAndResizeUpdateTheFadeEdges() async throws {
        _ = NSApplication.shared
        let content = InspectorScrollView {
            VStack(spacing: 0) {
                ForEach(0..<30) { index in Text("Row \(index)").frame(height: 30) }
            }
        }
        let host = NSHostingView(rootView: content)
        let window = makeWindow()
        defer { window.close() }
        window.contentView = host
        try await settle(host)
        let scroll = try #require(descendants(host, of: NSScrollView.self).first)
        let observation = try #require(descendants(host, of: InspectorScrollObservationView.self).first)
        #expect(!observation.edges.top && observation.edges.bottom)
        scroll.contentView.scroll(to: NSPoint(x: 0, y: 100))
        scroll.reflectScrolledClipView(scroll.contentView)
        try await settle(host)
        #expect(observation.edges.top && observation.edges.bottom)
        scroll.contentView.scroll(to: NSPoint(x: 0, y: 380))
        scroll.reflectScrolledClipView(scroll.contentView)
        try await settle(host)
        #expect(observation.edges.top && !observation.edges.bottom)
        window.setContentSize(NSSize(width: 320, height: 1000))
        try await settle(host)
        #expect(!observation.edges.top && !observation.edges.bottom)
    }

    @Test func fileBrowserUsesTheFullHeightAndExecutionStartsWithTheRequestTableCollapsed() async throws {
        let run = try fixtureRun()
        let counts = Dictionary(uniqueKeysWithValues: (1...500).map { (String($0 * 100), 1) })
        let summary = AgentDiffSummary(changes: (1...100).map { AgentFileChange(status: "M", path: "Sources/file\($0).swift") })
        let source = agent(seconds: 30, counts: counts)
        let metrics = ActiveRunMetrics()
        func panel(_ page: ResultInspectorPage) -> some View {
            ConversationResultDetails(liveMetrics: metrics, run: run, agent: source, page: .constant(page),
                diffSummary: summary, diffLoading: false, showDiff: { Issue.record("Browsing opened a diff") })
        }
        let host = NSHostingView(rootView: panel(.overview))
        let window = makeWindow()
        window.contentView = host
        defer { window.close() }
        for page: ResultInspectorPage in [.overview, .usage, .overview] {
            host.rootView = panel(page)
            try await settle(host)
            #expect(descendants(host, of: NSSplitView.self).isEmpty)
            let scrolls = descendants(host, of: NSScrollView.self)
            #expect(scrolls.count == 1)
            let scroll = try #require(scrolls.first)
            #expect(scroll.frame.height >= 330)
            #expect(host.frame.height == 520)
            let document = try #require(scroll.documentView)
            if page == .overview {
                #expect(document.frame.height > scroll.contentSize.height, "Directly browsing a directory must expose its file rows.")
            } else {
                #expect(document.frame.height < 700, "The request distribution fits before the user opens the detailed table.")
            }
        }
    }

    @Test func directoryBrowserCountsAllDescendantsWithoutChangingArchiveOrder() throws {
        let files = [AgentFileChange(status: "D", path: "logs/old.log"),
                     .init(status: "A", path: "build/a.js"), .init(status: "M", path: "src/z.swift"),
                     .init(status: "A", path: "Notes.md"), .init(status: "R", path: "logs/new.log")]
        let index = ResultFileIndex(files)
        #expect(index.initialDirectory == "")
        #expect(index.directories[""]?.files == [files[3]])
        #expect(index.directories[""]?.folders == ["build", "logs", "src"])
        #expect(index.directories[""]?.fileCount == files.count)
        #expect(index.directories["logs"]?.fileCount == 2)
        #expect(index.paths == files.map(\.path))
        #expect(index.statusCounts == [.added: 2, .modified: 1, .deleted: 1, .renamed: 1])
        func notice(_ summary: AgentDiffSummary?, loading: Bool = false) -> String? {
            ResultFilesNotice(summary: summary, available: true, loading: loading, running: false, language: .english)?.text
        }
        #expect(notice(nil, loading: true) == "Loading file changes")
        #expect(notice(.init(unavailable: true)) == "Could not load file changes")
        let discarded = ResultFilesNotice(summary: .init(unavailable: true), available: false, loading: false,
            running: false, discardedWithoutArchive: true, language: .english)
        #expect(discarded?.text == "No review files were retained for this turn")
        #expect(discarded?.hasReviewSource == false)
        #expect(notice(.init()) == "This Agent did not change any files")
        let partial = AgentDiffSummary(changes: files, totalFiles: 100, truncated: true)
        #expect(notice(partial) == nil)
        #expect(partial.index.statusCounts.values.reduce(0, +) == 5 && partial.totalFiles == 100)
    }

    @Test func sharedFoldersUseShortNavigationPathsAndKeepIdenticalNamesDistinct() {
        let files = [AgentFileChange(status: "M", path: "项目/运行/甲/result.json"),
                     .init(status: "A", path: "项目/运行/乙/result.json"),
                     .init(status: "D", path: "项目/运行/乙/old.log")]
        let index = ResultFileIndex(files)
        #expect(index.initialDirectory == "项目/运行")
        #expect(index.directories["项目"]?.fileCount == 3)
        #expect(index.directories["项目/运行/乙"]?.fileCount == 2)
        #expect(index.directories["项目/运行/甲"]?.files == [files[0]])
        #expect(ResultDirectory.parent(of: "项目/运行/甲") == "项目/运行")
        #expect(ResultDirectory.parent(of: "项目") == "")
        #expect(index.ordinals[files[1].path] == 1)
        #expect(ResultFileIndex([]).directories[""]?.fileCount == 0)
    }

    @Test func answerCardsUseActualMarkdownLinksInOrderAndIgnoreCodeAndExternalLinks() throws {
        let markdown = """
        开头有 [正式 **说明**](<docs/正式 说明.md>) 和 [数据][report]。
        [重复](<docs/正式 说明.md>) [文档](https://example.org) [节](#intro)

        ~~~md
        [示例](example.zip)
        ~~~

        [report]: ./result.json
        """
        let answer = ResultAnswerContent(markdown: markdown)
        #expect(answer.references.map(\.title) == ["正式 说明", "数据"])
        #expect(try #require(answer.references.first).url.lastPathComponent == "正式 说明.md")
        #expect(try #require(answer.references.last).url.lastPathComponent == "result.json")
        #expect(answer.excerpt.contains("开头有"))
        #expect(ResultAnswerContent(markdown: "只有回答").references.isEmpty)
    }

    @Test func usageDistributionCountsIndividualRequestsAndHandlesBandBoundaries() {
        let steps = [0, 511, 512, 1023, 1024, 2047, 2048, 9000].enumerated().map {
            ReasoningTokenStep(interval: $0.element, count: $0.offset + 1)
        }
        let counts = ReasoningUsageBand.counts(steps)
        #expect(counts == [.under512: 3, .under1024: 7, .under2048: 11, .atLeast2048: 15])
        #expect(counts.values.reduce(0, +) == steps.reduce(0) { $0 + $1.count })
        #expect(ReasoningUsageBand.counts([]).isEmpty)
    }

    @Test func retiredResponseLinksKeepTheirExactPathAndFollowAvailableReferences() {
        let root = "/runs/a/workspaces/agent_001"
        let md = "[Removed](\(root)/result.zip) [Source](/project/result.zip) [Other](\(root)0/result.zip) [Relative](result.zip)"
        let result = ResultAnswerContent(markdown: md, retiredDirectory: root)
        #expect(result.references.map(\.title) == ["Source", "Other", "Relative", "Removed"])
        #expect(result.references.map(\.isRetired) == [false, false, false, true])
        #expect(result.references.last?.url.path == root + "/result.zip")
        #expect(ResultAnswerContent(markdown: md).references.allSatisfy { !$0.isRetired })
    }

    @Test func fileFilteringFindsUnrenderedRowsAndPreservesPathsAndCategories() throws {
        var files = (0..<30_220).map { AgentFileChange(status: "M", path: "Sources/nested/File\($0).swift") }
        files += [.init(status: "A", path: "Docs/Record.md"), .init(status: "M", path: "build/latest/RECORD.md"),
                  .init(status: "D", path: "logs/history/record.md")]
        let index = ResultFileIndex(files)
        let matches = try index.matches("record.MD")
        #expect(try index.matches("RECORD", status: .modified) == [.generated: [files[30_221]]])
        #expect(try index.matches("", status: .deleted) == [.runtime: [files[30_222]]])
        #expect(try index.matches("history", status: .added).isEmpty)
        #expect(matches[.project] == [files[30_220]])
        #expect(matches[.generated] == [files[30_221]])
        #expect(matches[.runtime] == [files[30_222]])
        #expect(try index.matches("history/record")[.runtime]?.first?.path == "logs/history/record.md")
        #expect(files.last?.displayPath.name == "record.md")
        #expect(files.last?.displayPath.directory == "logs/history")
    }

    @Test func backgroundCompletionSelectsAndStarsTheSameAgentInTheWorkbench() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let id = UUID()
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("unused.sock"),
            tokenURL: directory.appendingPathComponent("unused.token")), windowID: id,
            desktopStateStore: DesktopStateStore(windowID: id, directory: directory))
        defer { model.stopWindowObservation(); try? FileManager.default.removeItem(at: directory) }
        var completed = try fixtureRun()
        completed.agents = [agent(seconds: 3, tokens: 10_000, recommended: false),
                            agent(seconds: 90, tokens: 200, number: 2, role: "synthesis"),
                            agent(seconds: 4, tokens: 500, number: 3, recommended: false, role: "synthesis")]
        completed.continuationAgent = 3
        var running = try fixtureRun(status: "running")
        running.agents = completed.agents
        running.agents[2].status = "running"
        running.continuationAgent = 2
        let key = WorkspaceRunViewKey(machineID: model.currentMachineContextID, workspaceID: "completion", runID: running.runId)
        model.workspaces = [RemoteWorkspace(workspaceId: key.workspaceID, path: running.workspace, name: "Completion",
            lastRunId: running.runId, lastResumeSessionId: "", runStatus: nil, runWorkerActive: nil,
            runAgentsTotal: nil, runAgentsFinished: nil, runAgentsFailed: nil, selected: true,
            available: true, readable: true, writable: true, settings: nil)]
        model.selectedWorkspaceID = key.workspaceID
        model.activeRun = running
        model.selectedAgent = 1
        model.rememberSelectedAgent(1, selectedWhileWorking: true)
        for agent in completed.agents {
            model.transcripts[agent.agent] = AgentTranscript(sourceRunID: running.runId, sourceAgent: agent.agent,
                finalMessage: "Fixture reply from branch \(agent.agent)", finalMessageHasMore: false, finalMessageReadStatus: "success")
        }
        let window = makeWindow()
        defer { window.close() }
        let host = NSHostingView(rootView: WorkspaceWorkbench().environmentObject(model).environmentObject(model.convState))
        window.setContentSize(NSSize(width: 1100, height: 640))
        window.contentView = host
        try await settle(host)
        let body = try #require(descendants(host, of: WKWebView.self).first { $0.url == OrcaConversationView.entryURL })
        let tabs = body
        try await waitForOrcaDOM(tabs, "document.querySelector('[data-tab-id=\"1\"][aria-selected=true]') && !document.querySelector('[role=tab] .lucide-star')")
        try await waitForOrcaDOM(body, "document.body.innerText.includes('Fixture reply from branch 1')")
        let other = WorkspaceRunViewKey(machineID: key.machineID, workspaceID: "other", runID: key.runID)
        try model.recordRunObservation(completed, for: other)
        #expect(model.selectedAgent == 1)
        let start = ContinuousClock.now
        try model.recordRunObservation(completed, for: key)
        let star = """
            document.querySelectorAll('[role=tab] .lucide-star').length === 1
            && !!document.querySelector('[data-tab-id="3"][aria-description] .lucide-star')
            && !!document.querySelector('[data-tab-id="2"][data-status=done] .pcr-agent-seal')
            """
        try await waitForOrcaDOM(tabs, star + " && !!document.querySelector('[data-tab-id=\"3\"][aria-selected=true]')")
        try await waitForOrcaDOM(body, "document.body.innerText.includes('Fixture reply from branch 3') && !document.body.innerText.includes('Fixture reply from branch 1')")
        let elapsed = start.duration(to: .now)
        print("Completion to selected tab and visible answer: \(elapsed)")
        #expect(elapsed < .seconds(1))
        #expect(model.selectedAgent == 3)
        #expect(model.selectedAgentsByContext[model.machineRunContextKey(workspaceID: key.workspaceID, runID: key.runID)] == nil)
        try model.recordRunObservation(running, for: key)
        #expect(model.activeRun?.preferredResultAgent == 3)
        try await clickOrcaControl("[data-tab-id='2']", in: tabs)
        try await waitForOrcaDOM(body, "document.body.innerText.includes('Fixture reply from branch 2')")
        try model.recordRunObservation(completed, for: key)
        try await waitForOrcaDOM(tabs, star + " && !!document.querySelector('[data-tab-id=\"2\"][aria-selected=true]')")
        #expect(model.selectedAgent == 2)
    }

    @Test func modelReviewBarRendersTheReasonAndActionWhenBrowsingAnotherResult() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("unused.sock"),
            tokenURL: directory.appendingPathComponent("unused.token")), windowID: UUID(),
            desktopStateStore: DesktopStateStore(directory: directory))
        defer { model.stopWindowObservation(); try? FileManager.default.removeItem(at: directory) }
        var run = try fixtureRun()
        run.agents = [agent(seconds: 2, tokens: 10), agent(seconds: 80, tokens: 400, number: 2, recommended: false)]
        model.appLanguage = .chinese
        model.selectedAgent = 2
        model.workspaces = [RemoteWorkspace(workspaceId: "review", path: run.workspace, name: "Review",
            lastRunId: run.runId, lastResumeSessionId: "", runStatus: nil, runWorkerActive: nil,
            runAgentsTotal: nil, runAgentsFinished: nil, runAgentsFailed: nil, selected: true,
            available: true, readable: true, writable: true, settings: nil)]
        model.selectedWorkspaceID = "review"
        let reason = "按两组实际人数计算出总购买率为 11%，也解释了为什么不能直接平均两组的购买率。"
        for scheme in [ColorScheme.light, .dark] {
            let review = RecommendationRecord(status: "ready", agent: 1, count: 2, reason: reason, partial: true)
            run.recommendation = review
            model.activeRun = run
            let host = NSHostingView(rootView: ResultRecommendationBar(run: run, review: review)
                .environmentObject(model).environmentObject(model.convState)
                .environment(\.appLanguage, .chinese).environment(\.colorScheme, scheme)
                .frame(width: 460))
            let size = host.fittingSize
            #expect(size.height > 40 && size.height < 160)
            let window = makeWindow()
            defer { window.close() }
            window.setContentSize(size)
            window.contentView = host
            try await settle(host)
            #expect(!window.isVisible && model.selectedAgent == 2)
            #expect(descendants(host, of: NSProgressIndicator.self).isEmpty)
            let image = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: image)
            if let path = ProcessInfo.processInfo.environment["PCR_REVIEW_EVIDENCE"] {
                let file = URL(fileURLWithPath: path).appendingPathComponent("review-\(scheme).png")
                try #require(image.representation(using: .png, properties: [:])).write(to: file)
            }
        }
    }

    @Test func modelReviewUsesThePublishedWinnerAndPreservesManualChoices() throws {
        var waiting = try fixtureRun()
        waiting.agents = [agent(seconds: 1, tokens: 2, recommended: false),
                          agent(seconds: 40, tokens: 500, number: 2, role: "synthesis")]
        waiting.continuationAgent = 2
        waiting.recommendation = RecommendationRecord(status: "reviewing", count: 2)
        #expect(waiting.isComparingResults && waiting.isReviewable && waiting.preferredResultAgent == nil)
        var ready = waiting
        ready.recommendation = RecommendationRecord(status: "ready", agent: 1, count: 2,
                                                    reason: "Includes the missing control group.")
        #expect(ready.preferredResultAgent == 1)
        #expect(ready.readerState != waiting.readerState)
        #expect(selectedAgentAfterRunUpdate(previousRun: waiting, currentSelection: 2, updatedRun: ready) == 1)
        #expect(selectedAgentAfterRunUpdate(previousRun: waiting, currentSelection: 2, updatedRun: ready, explicitSelection: 2) == 2)
        var undecided = waiting
        undecided.recommendation = RecommendationRecord(status: "undecided", count: 2, reason: "Both use the wrong denominator.")
        #expect(!undecided.isComparingResults && undecided.preferredResultAgent == nil)
        #expect(selectedAgentAfterRunUpdate(previousRun: waiting, currentSelection: 2, updatedRun: undecided) == 2)
        ready.agents[0] = agent(seconds: 1, tokens: 2, rejected: true)
        #expect(ready.preferredResultAgent == nil)
        ready.recommendation = RecommendationRecord(status: "failed", count: 2, error: "timeout")
        #expect(ready.preferredResultAgent == nil)
    }

    @Test func ranksCompletedResultsWithIncompleteOrOlderSummaries() throws {
        var run = try fixtureRun()
        run.agents = [agent(seconds: 40, tokens: nil, number: 2, recommended: true),
                      agent(seconds: 5, tokens: 0, number: 1, recommended: false),
                      agent(seconds: 80, tokens: 900, number: 3, role: "synthesis", rejected: true),
                      agent(seconds: 90, tokens: 950, number: 4, role: "synthesis", stale: true),
                      agent(seconds: 100, tokens: 990, number: 5, canContinue: false)]
        run.continuationAgent = 4
        #expect(run.preferredResultAgent == 1)
        run.agents[1].reasoningTokens = nil
        #expect(run.preferredResultAgent == 2)
        run.agents[1].seconds = 40
        #expect(run.preferredResultAgent == 1)
        run.agents[0].reasoningTokens = 7
        run.agents[1].reasoningTokens = 7
        run.agents[0].seconds = 41
        #expect(run.preferredResultAgent == 2)
        let early = run
        run.agents[1].reasoningTokens = 9
        #expect(selectedAgentAfterRunUpdate(previousRun: early, currentSelection: 2, updatedRun: run) == 1)
        #expect(selectedAgentAfterRunUpdate(previousRun: early, currentSelection: 2, updatedRun: run, explicitSelection: 2) == 2)

        var adopted = try fixtureRun(status: "finalized", finalizedAgent: 2)
        adopted.agents = Array(run.agents.prefix(2))
        adopted.continuationAgent = 2
        #expect(adopted.preferredResultAgent == 1)
        #expect(selectedAgentForRestoredRun(explicitSelection: nil, cachedSelection: 1, run: adopted) == 2)
        run.completionReason = "cancelled"
        #expect(run.preferredResultAgent == nil)
        run.completionReason = "execution"
        run.agents.removeFirst(2)
        #expect(run.preferredResultAgent == nil)
    }

    func fixtureRun(status: String = "completed", finalizedAgent: Int? = nil, prompt: String = "QA") throws -> RunSummary {
        try JSONDecoder().decode(RunSummary.self, from: Data("""
        {"runId":"inspector-scroll-qa","status":"\(status)","workspace":"/tmp/qa","prompt":"\(prompt)",
         "createdAt":"2026-09-19","updatedAt":"2026-09-19","config":{},"finalizedAgent":\(finalizedAgent.map(String.init) ?? "null"),
         "syncedBack":false,"workspacesDeleted":false,"codexHomesDeleted":false,
         "artifactsAvailable":true,"workerActive":false,"workerAvailable":false,
         "eventCount":0,"agents":[]}
        """.utf8))
    }

    func makeWindow() -> NSWindow {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 320, height: 520),
                              styleMask: [.titled, .resizable], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        return window
    }

    func settle(_ host: NSView) async throws {
        host.layoutSubtreeIfNeeded()
        try await Task.sleep(for: .milliseconds(100))
        host.layoutSubtreeIfNeeded()
    }

    private func renderNative<Content: View>(_ content: Content) async throws -> NSBitmapImageRep {
        let window = makeWindow()
        defer { window.close() }
        let host = NSHostingView(rootView: content)
        window.contentView = host
        try await settle(host)
        #expect(host.frame.size == CGSize(width: 320, height: 520))
        let image = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: image)
        return image
    }

    func descendants<T: NSView>(_ view: NSView, of type: T.Type) -> [T] {
        (view as? T).map { [$0] } ?? view.subviews.flatMap { descendants($0, of: type) }
    }

    func agent(seconds: Double?, tokens: Int? = nil, counts: [String: Int] = [:], number: Int = 1,
                       recommended: Bool = true, name: String = "AGENT-001", role: String? = nil,
                       rejected: Bool = false, stale: Bool = false, canContinue: Bool = true) -> RunAgentSummary {
        RunAgentSummary(
            agent: number, name: name, role: role, status: "success", seconds: seconds,
            reasoningTokens: tokens, reasoningTokenCounts: counts, codexThreadId: nil,
            error: nil, rejected: rejected, stale: stale, recommended: recommended, finalized: false,
            workspaceAvailable: true, canAccept: true, canContinue: canContinue, canRetry: false
        )
    }
}
