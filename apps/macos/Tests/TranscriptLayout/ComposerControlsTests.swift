import AppKit
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct ComposerControlsTests {
    @Test(arguments: [true, false])
    func executionOpensAboveTheComposerAndEditsInPlace(dark: Bool) async throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        try fixture.configure(running: false, draft: true)
        let model = fixture.model
        model.appLanguage = .chinese
        model.settings.agents = 5
        let options = CodexModelOptions(configuredModel: nil, configuredEffort: nil,
            configuredServiceTier: nil, effectiveModel: "gpt-6.1-sol", effectiveEffort: "max", effectiveFast: nil,
            models: [CodexOption(label: "gpt-6.1-sol", value: "gpt-6.1-sol", selected: true,
                                 serviceTiers: ["priority", "ultrafast"], supportedEfforts: ["high", "max"]),
                     CodexOption(label: "gpt-6-astra", value: "gpt-6-astra", selected: false,
                                 serviceTiers: ["priority"], supportedEfforts: ["high", "max"])],
            efforts: [CodexOption(label: "high", value: "high", selected: false),
                      CodexOption(label: "max", value: "max", selected: true)])
        for context in [model.primaryModelOptionsContext, model.synthesisModelOptionsContext] {
            _ = try await model.modelOptionsCache.refresh(context: context) { options }
        }
        let composer = OrcaComposer(model: model, runState: model.convState)
        let workspace = try #require(model.selectedWorkspace)
        let scheme: ColorScheme = dark ? .dark : .light
        let host = NSHostingView(rootView: AgentTranscriptView(questionAnswers: model.questionAnswers,
            workspace: workspace, jumpToLatestRequest: .constant(0), findCommandRequest: .idle, orcaComposer: composer)
            .environmentObject(model).environmentObject(model.convState).environment(\.appLanguage, .chinese)
            .environment(\.colorScheme, scheme))
        let window = makeWindow(host: host, size: CGSize(width: dark ? 610 : 378, height: 540), scheme: scheme)
        defer { window.close() }
        let web = try #require(descendants(host).compactMap { $0 as? WKWebView }.first)
        let trigger = ".pcr-execution-trigger"
        try await waitForOrcaDOM(web, "document.querySelector('\(trigger)')?.textContent === '候选 × 5 · 综合 × 3'")
        let initial = model.settings
        try await clickOrcaControl(trigger, in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, """
            (() => {
                const popup = document.querySelector('.pcr-execution')
                const box = popup?.getBoundingClientRect(), button = document.querySelector('\(trigger)').getBoundingClientRect()
                return popup?.querySelectorAll('section').length === 2 && box.height > 160 && box.top >= 0 &&
                    popup.querySelectorAll('[data-flow-node=candidate]').length === 5 &&
                    popup.querySelectorAll('[data-flow-node=synthesis]').length === 3 &&
                    box.left >= 0 && box.right <= innerWidth && box.bottom < button.top &&
                    popup.scrollWidth <= popup.clientWidth && getComputedStyle(popup).opacity === '1'
            })()
            """)
        try await capture("panel", in: web, dark: dark)
        #expect(model.settings == initial && !model.settingsPresented)
        let count = "[data-stage=candidates] .pcr-counter input"
        try await clickOrcaControl(count, in: web, expectsFirstMouse: false, dragBy: 48) {
            try await waitForOrcaDOM(web, """
                document.querySelector('[data-scrubbing] input')?.value === '9' &&
                document.querySelectorAll('[data-flow-node=candidate]').length === 7 &&
                !!document.querySelector('[data-flow-node=overflow]')
                """)
            #expect(model.settings == initial)
        }
        try await waitForOrcaDOM(web, "document.querySelector('\(trigger)').textContent === '候选 × 9 · 综合 × 3'")
        #expect(model.settings.agents == 9)
        try await clickOrcaControl(count, in: web, expectsFirstMouse: false, dragBy: -48)
        try await waitForOrcaDOM(web, "document.querySelector('\(trigger)').textContent === '候选 × 5 · 综合 × 3'")
        #expect(model.settings == initial)
        try await clickOrcaControl("[data-stage=candidates] .pcr-counter button:first-child", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "document.querySelector('\(trigger)').textContent === '候选 × 4 · 综合 × 3'")
        #expect(model.settings.agents == 4 && model.settings.synthesisAgents == 3)
        try await clickOrcaControl("[data-stage=synthesis] input", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, """
            document.activeElement.matches('[data-stage=synthesis] input') &&
            document.activeElement.selectionStart === 0 && document.activeElement.selectionEnd === 1
            """)
        _ = try await web.evaluateJavaScript("""
            (() => {
                const plus = document.querySelector('[data-stage=candidates] .pcr-counter button:last-child')
                plus.click(); plus.click(); plus.click()
                const field = document.querySelector('[data-stage=synthesis] input')
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(field, '0')
                field.dispatchEvent(new Event('input',{bubbles:true}))
                field.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))
            })()
            """)
        try await waitForOrcaDOM(web, """
            document.querySelector('\(trigger)').textContent === '候选 × 7 · 综合 × 0' &&
            !!document.querySelector('[data-solo] .pcr-off-note') &&
            document.querySelectorAll('[data-flow-node=candidate]').length === 7 &&
            !document.querySelector('[data-flow-node=synthesis]')
            """)
        #expect(model.settings.agents == 7 && model.settings.synthesisAgents == 0)
        try await clickOrcaControl("[data-stage=candidates] [data-option=fast]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!!document.querySelector('[role=menuitemradio][data-value=ultrafast]')")
        try await capture("speed", in: web, dark: dark)
        try await clickOrcaControl("[role=menuitemradio][data-value=ultrafast]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, """
            !document.querySelector('[role=menu]') &&
            document.querySelector('[data-stage=candidates] [data-option=fast]')?.textContent === 'Ultrafast'
            """)
        #expect(model.settings.fast == .ultrafast && model.settings.synthesisFast == .off)
        try await capture("ultrafast", in: web, dark: dark)
        try await clickOrcaControl("[data-stage=synthesis] [data-option=effort]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!!document.querySelector('[role=menuitemradio][data-value=high]')")
        try await clickOrcaControl("[role=menuitemradio][data-value=high]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "document.querySelector('[data-stage=synthesis] [data-option=effort]')?.textContent === '高'")
        #expect(model.settings.effort == "max" && model.settings.synthesisEffort == "high")
        try await clickOrcaControl("[data-stage=synthesis] [data-option=fast]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, """
            !!document.querySelector('[role=menuitemradio][data-value=on]') &&
            !document.querySelector('[role=menuitemradio][data-value=ultrafast]')
            """)
        _ = try await web.evaluateJavaScript("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
        try await waitForOrcaDOM(web, "!document.querySelector('[role=menu]') && !!document.querySelector('.pcr-execution')")
        // WebKit can deliver a click without the corresponding pointerdown.
        _ = try await web.evaluateJavaScript("document.querySelector('[data-stage=candidates] [data-option=model]').click()")
        try await waitForOrcaDOM(web, "!!document.querySelector('.pcr-execution-menu[role=menu]')")
        _ = try await web.evaluateJavaScript("document.querySelector('[data-stage=candidates] [data-option=model]').click()")
        try await waitForOrcaDOM(web, "!document.querySelector('[role=menu]') && !!document.querySelector('.pcr-execution')")
        try await clickOrcaControl("[data-stage=candidates] [data-option=model]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!!document.querySelector('[role=menuitemradio][data-value=\"gpt-6-astra\"]')")
        try await clickOrcaControl("[role=menuitemradio][data-value=\"gpt-6-astra\"]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "document.querySelector('[data-stage=candidates] [data-option=model]')?.textContent === 'GPT-6 Astra'")
        #expect(model.settings.model == "gpt-6-astra" && model.settings.fast == .off)
        #expect(model.prompt == fixture.draft && !model.settingsPresented)
        #expect(model.pendingPromptSubmission == nil && model.followUpQueue.isEmpty)
        _ = try await web.evaluateJavaScript("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
        try await waitForOrcaDOM(web, "!document.querySelector('.pcr-execution') && document.activeElement.isContentEditable")
        try await clickOrcaControl(trigger, in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!!document.querySelector('.pcr-execution footer button')")
        try await clickOrcaControl(trigger, in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!document.querySelector('.pcr-execution')")
        model.settings.agentSpecs = [AgentSpecEntry(model: "gpt-6.1-sol", count: 2), AgentSpecEntry(model: "gpt-6-astra", count: 3)]
        try await waitForOrcaDOM(web, "document.querySelector('\(trigger)')?.textContent === '候选 × 5 · 综合 × 0'")
        try await clickOrcaControl(trigger, in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "document.querySelectorAll('.pcr-execution-group').length === 2")
        try await clickOrcaControl(".pcr-execution-group .pcr-counter button:last-child", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "document.querySelector('\(trigger)')?.textContent === '候选 × 6 · 综合 × 0'")
        #expect(model.settings.agentSpecs.map(\.count) == [3, 3] && model.settings.agents == 6)
        try await capture("groups", in: web, dark: dark)
        try await clickOrcaControl(".native-chat-empty-state-icon", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!document.querySelector('.pcr-execution')")
        try await clickOrcaControl(trigger, in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!!document.querySelector('.pcr-execution footer button')")
        if !dark {
            model.appTextSize = .extraLarge
            model.appLanguage = .english
            try await waitForOrcaDOM(web, """
                (() => {
                    const panel = document.querySelector('.pcr-execution')
                    if (!panel?.textContent.includes('Candidate answers')) return false
                    const box = panel.getBoundingClientRect()
                    return box.top >= 0 && box.left >= 0 && box.right <= innerWidth &&
                        panel.scrollWidth <= panel.clientWidth + 1 &&
                        parseFloat(getComputedStyle(panel.querySelector('strong')).fontSize) >= 19
                })()
                """)
            try await capture("large", in: web, dark: dark)
            _ = try await web.evaluateJavaScript("document.querySelector('.pcr-execution footer button')?.scrollIntoView({block:'nearest'})")
        }
        try await clickOrcaControl(".pcr-execution footer button", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!document.querySelector('.pcr-execution')")
        #expect(model.settingsPresented && model.prompt == fixture.draft)
        #expect(!window.isVisible && !window.isKeyWindow)
    }

    @Test func executionOnlyChangesTheDisplayedWorkspaceAndUnlockedStage() async throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        try fixture.configure(running: true, draft: true)
        let model = fixture.model
        model.daemonOnline = false
        model.appLanguage = .chinese
        let composer = OrcaComposer(model: model, runState: model.convState)
        let context = ExecutionEditContext(model)
        let initial = model.settings
        #expect(composer.state.execution == nil)
        #expect(composer.executionPanel.working && composer.executionPanel.stages.last?.locked == false)
        #expect(!(await composer.editExecution("count", stage: .candidates, value: "0", group: nil, context: context)))
        #expect(!(await composer.editExecution("step", stage: .candidates, value: "99", group: nil, context: context)))
        #expect(!(await composer.editExecution("model", stage: .candidates, value: "unknown", group: nil, context: context)))
        #expect(!(await composer.editExecution("count", stage: .synthesis, value: "-1", group: nil, context: context)))
        let workspace = try #require(model.selectedWorkspace)
        let host = NSHostingView(rootView: AgentTranscriptView(questionAnswers: model.questionAnswers,
            workspace: workspace, jumpToLatestRequest: .constant(0), findCommandRequest: .idle, orcaComposer: composer)
            .environmentObject(model).environmentObject(model.convState).environment(\.appLanguage, .chinese))
        let window = makeWindow(host: host, size: CGSize(width: 560, height: 590), scheme: .dark)
        defer { window.close() }
        let web = try #require(descendants(host).compactMap { $0 as? WKWebView }.first)
        try await waitForOrcaDOM(web, "!!document.querySelector('.pcr-execution-trigger:enabled')")
        try await clickOrcaControl(".pcr-execution-trigger", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!!document.querySelector('[data-stage=synthesis] [data-option=fast]:enabled')")
        try await clickOrcaControl("[data-stage=synthesis] [data-option=fast]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!!document.querySelector('[role=menuitemradio]')")
        model.activeRun = try JSONDecoder().decode(RunSummary.self, from: Data("""
            {"runId":"run","conversationId":"conversation","status":"running","workspace":"/qa",
             "prompt":"Fixture","createdAt":"2026-10-20","updatedAt":"2026-10-20",
             "config":{"synthesisAgents":2,"synthesisModel":"gpt-6-astra","synthesisEffort":"high"},
             "syncedBack":false,"workspacesDeleted":false,"codexHomesDeleted":false,"workerActive":true,
             "workerAvailable":true,"eventCount":0,"canUpdateSynthesis":false,
             "agents":[{"agent":1,"name":"Agent 1","status":"running","reasoningTokenCounts":{},
                        "rejected":false,"recommended":false,"finalized":false}]}
            """.utf8))
        try await waitForOrcaDOM(web, """
            !document.querySelector('[role=menu]') &&
            document.querySelector('[data-stage=synthesis] .pcr-stage-total')?.textContent === '× 2' &&
            !document.querySelector('[data-stage=synthesis] :enabled') &&
            document.querySelector('[data-stage=candidates] .pcr-stage-note')?.textContent === '下一轮' &&
            document.querySelector('[data-stage=synthesis] .pcr-stage-note')?.textContent === '本轮已锁定' &&
            !!document.querySelector('[data-stage=candidates] .pcr-counter input:enabled')
            """)
        try await capture("locked", in: web, dark: true)
        let locked = try #require(composer.executionPanel.stages.last)
        #expect(locked.locked && locked.count == 2)
        #expect(!(await composer.editExecution("step", stage: .synthesis, value: "1", group: nil, context: context)))
        #expect(model.settings == initial)
        #expect(await composer.editExecution("step", stage: .candidates, value: "-1", group: nil, context: context))
        let updated = model.settings
        model.workspaceContextGeneration += 1
        #expect(!(await composer.editExecution("step", stage: .candidates, value: "1", group: nil, context: context)))
        model.selectedWorkspaceID = "different"
        try await waitForOrcaDOM(web, "!document.querySelector('.pcr-execution')")
        #expect(!(await composer.editExecution("count", stage: .candidates, value: "2", group: nil, context: context)))
        #expect(model.settings == updated && updated.agents == initial.agents - 1)
        #expect(model.pendingPromptSubmission == nil && model.synthesisSettingsTasks.isEmpty)
    }

    @Test func previewShowsTheActualContinuationSourceInTheWorkspaceFooter() async throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        try fixture.configure(running: true, draft: true)
        let model = fixture.model
        model.appLanguage = .chinese
        let run = try JSONDecoder().decode(RunSummary.self, from: Data("""
            {"runId":"run","conversationId":"conversation","status":"finalized","workspace":"/qa",
             "prompt":"Fixture","createdAt":"2026-10-20","updatedAt":"2026-10-20","config":{},
             "syncedBack":true,"workspacesDeleted":true,"codexHomesDeleted":true,"finalizedAgent":8,
             "workerActive":false,"workerAvailable":false,"eventCount":0,"agents":[
              {"agent":1,"name":"Candidate","status":"success","reasoningTokenCounts":{},
               "rejected":false,"recommended":false,"finalized":false},
              {"agent":8,"name":"Synthesis","role":"synthesis","status":"success","reasoningTokenCounts":{},
               "rejected":false,"recommended":false,"finalized":true,"canContinue":true}]}
            """.utf8))
        model.activeRun = run
        model.workspaceConversations = workspaceConversationSummaries(from: [run])
        let workspace = try #require(model.selectedWorkspace)
        let composer = OrcaComposer(model: model, runState: model.convState)
        let host = NSHostingView(rootView: AgentTranscriptView(questionAnswers: model.questionAnswers,
            workspace: workspace, jumpToLatestRequest: .constant(0), findCommandRequest: .idle, orcaComposer: composer)
            .environmentObject(model).environmentObject(model.convState).environment(\.appLanguage, .chinese))
        let window = makeWindow(host: host, size: CGSize(width: 420, height: 500), scheme: .dark)
        defer { window.close() }
        host.layoutSubtreeIfNeeded()
        let web = try #require(descendants(host).compactMap { $0 as? WKWebView }.first)
        try await waitForOrcaDOM(web, """
            (() => {
              const source = document.querySelector('[data-continuation-source]')
              const workspace = source?.parentElement.querySelector('button')?.getBoundingClientRect()
              const label = source?.getBoundingClientRect()
              return source?.textContent === '从 综合 1 续问' && !document.querySelector('[data-notice-kind]')
                && workspace && label.width > 0 && label.right <= innerWidth
                && label.right <= workspace.left && label.top < workspace.bottom && label.bottom > workspace.top
                && document.querySelector('[contenteditable=true]')?.textContent === '\(fixture.draft)'
            })()
            """)
        let plan = model.promptSubmissionPlan
        #expect(plan == .continueFrom(runID: "run", agent: 8, agentName: "综合 1", stopsRemainingAgents: false))
        model.selectedAgent = 8
        try await waitForOrcaDOM(web, """
            document.querySelector('[contenteditable=true]')?.textContent === '\(fixture.draft)'
              && document.querySelector('[data-continuation-source]')?.textContent === '从 综合 1 续问'
              && !document.querySelector('[data-notice-kind]')
            """)
        #expect(model.promptSubmissionPlan == plan)
        model.selectedAgent = 1
        model.daemonOnline = false
        #expect(model.promptSubmissionPlan == .enqueue)
        #expect(composer.state.continuationLabel == nil)
        model.daemonOnline = true
        model.followUpQueue = [QueuedFollowUp(prompt: "Existing queued message")]
        #expect(model.promptSubmissionPlan == .enqueue)
        #expect(composer.state.continuationLabel == nil)
        model.followUpQueue = []
        var unavailable = run
        unavailable.agents.removeAll { $0.agent == run.finalizedAgent }
        model.activeRun = unavailable
        #expect(model.promptSubmissionPlan == .blocked("The applied result cannot be continued"))
        try await waitForOrcaDOM(web, """
            !document.querySelector('[data-continuation-source]')
              && document.querySelector('[data-notice-kind]')?.textContent.includes('已采用的结果无法继续')
            """)
    }

    private func capture(_ name: String, in web: WKWebView, dark: Bool) async throws {
        guard let destination = ProcessInfo.processInfo.environment["PCR_UI_EVIDENCE"] else { return }
        try await Task.sleep(for: .milliseconds(220))
        let image = try await web.takeSnapshot(configuration: nil)
        let data = try #require(image.tiffRepresentation)
        let bitmap = try #require(NSBitmapImageRep(data: data))
        let path = URL(fileURLWithPath: destination).appendingPathComponent(name + (dark ? "-dark.png" : "-light.png"))
        try #require(bitmap.representation(using: .png, properties: [:])).write(to: path)
    }

    private func descendants(_ view: NSView) -> [NSView] { [view] + view.subviews.flatMap(descendants) }

    private func makeWindow<Content: View>(host: NSHostingView<Content>, size: CGSize, scheme: ColorScheme) -> NSWindow {
        let window = NSWindow(contentRect: CGRect(origin: .zero, size: size), styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.appearance = NSAppearance(named: scheme == .dark ? .darkAqua : .aqua)
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        return window
    }

    @MainActor private final class Fixture {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("composer-controls-\(UUID().uuidString)")
        let model: AppModel
        let draft = "请继续检查这个方案。"

        init() throws {
            model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("absent.sock"),
                tokenURL: directory.appendingPathComponent("absent.token")), windowID: UUID(),
                desktopStateStore: DesktopStateStore(directory: directory))
            model.settings.agents = 8
            model.settings.synthesisAgents = 3
            model.settings.model = "gpt-6.1-sol"
            model.settings.synthesisModel = "gpt-6-astra"
            model.settings.effort = "max"
            model.settings.synthesisEffort = "max"
            model.settings.fast = .off
            model.settings.synthesisFast = .off
        }

        func configure(running: Bool, draft: Bool) throws {
            model.workspaces = [try JSONDecoder().decode(RemoteWorkspace.self, from: Data("""
            {"workspaceId":"qa","path":"/qa","name":"QA","lastRunId":"\(running ? "run" : "")",
             "lastResumeSessionId":"","selected":true,"available":true,"readable":true,"writable":true}
            """.utf8))]
            model.selectedWorkspaceID = "qa"
            if running {
                let run = try JSONDecoder().decode(RunSummary.self, from: Data("""
                {"runId":"run","conversationId":"conversation","status":"running","workspace":"/qa",
                 "prompt":"Fixture","createdAt":"2026-10-20T00:00:00Z","updatedAt":"2026-10-20T00:00:00Z",
                 "config":{},"syncedBack":false,"workspacesDeleted":false,"codexHomesDeleted":false,
                 "workerActive":true,"workerAvailable":true,"eventCount":0,"canUpdateSynthesis":true,
                 "agents":[{"agent":1,"name":"Agent 1","status":"running","reasoningTokenCounts":{},
                             "rejected":false,"recommended":false,"finalized":false}]}
                """.utf8))
                model.activeRun = run
                model.workspaceConversations = workspaceConversationSummaries(from: [run])
                model.selectedConversationID = "conversation"
                model.selectedAgent = 1
            } else {
                model.activeRun = nil
                model.workspaceConversations = []
                model.selectedConversationID = AppModel.newConversationSelectionID
                model.selectedAgent = nil
            }
            model.daemonOnline = true
            model.preparePromptHistoryContext()
            model.prompt = draft ? self.draft : ""
        }

        func close() {
            model.promptDraftSaveTask?.cancel()
            model.stopWindowObservation()
            model.settingsPersistenceTasks.values.forEach { $0.cancel() }
            model.synthesisSettingsTasks.values.forEach { $0.cancel() }
            try? FileManager.default.removeItem(at: directory)
        }
    }
}
