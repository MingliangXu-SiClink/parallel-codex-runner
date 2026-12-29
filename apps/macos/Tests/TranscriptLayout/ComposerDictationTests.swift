import AppKit
import AVFoundation
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

// WebKit pauses toast timers and animation frames in an occluded window. Model a visible page
// while keeping these isolated composer tests off the user's desktop.
@MainActor private final class DictationTestWindow: NSWindow {
    override var occlusionState: NSWindow.OcclusionState { .visible }
    override var isVisible: Bool { true }
}

@Suite(.serialized)
@MainActor
struct ComposerDictationTests {
    @Test func microphoneInsertsAtTheSelectionWithoutSubmitting() async throws {
        try await exerciseComposer(language: .english, recording: nil)
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["PCR_DICTATION_TEST_AUDIO_DIR"] != nil),
          arguments: [AppLanguage.chinese, .english])
    func recordedSpeechReachesTheDraft(language: AppLanguage) async throws {
        let directory = try #require(ProcessInfo.processInfo.environment["PCR_DICTATION_TEST_AUDIO_DIR"])
        let name = language == .chinese ? "speech-zh.wav" : "speech-en.wav"
        try await exerciseComposer(language: language, recording: URL(fileURLWithPath: directory).appendingPathComponent(name))
    }

    private func exerciseComposer(language: AppLanguage, recording: URL?) async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let id = UUID()
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("unused.sock"),
            tokenURL: directory.appendingPathComponent("unused.token")), windowID: id,
            desktopStateStore: DesktopStateStore(windowID: id, directory: directory))
        defer { model.stopWindowObservation(); try? FileManager.default.removeItem(at: directory) }
        model.appLanguage = language
        model.promptDraftContext = "dictation-fixture"
        model.prompt = "Before REPLACE after"
        model.promptSelectionsByContext[model.promptDraftContext] = PromptEditorSelection(location: 7, length: 7)
        var attempts = 0, captures = 0, stops = 0
        var scratch: URL?
        let dictation = ComposerDictation(requestAccess: {
            attempts += 1
            return recording != nil || attempts > 1
        }, capture: { url, _ in
            captures += 1
            scratch = url.deletingLastPathComponent()
            if let recording { try FileManager.default.copyItem(at: recording, to: url) }
            return { stops += 1 }
        }, transcribe: { url, language, preparing in
            if recording != nil { return try await ComposerSpeechRecognition.text(url, language: language, preparingLanguage: preparing) }
            return "dictated words"
        })
        let (window, web) = try mountComposer(model, dictation: dictation)
        defer { window.close(); dictation.cancel() }
        let start = "button[aria-label='\(language.text("开始听写", "Start dictation"))']:not(:disabled)"
        let stop = "button[aria-label='\(language.text("停止听写", "Stop dictation"))']:not(:disabled)"
        try await waitForOrcaDOM(web, "!!document.querySelector(\"\(start)\")")
        if recording == nil {
            try await clickOrcaControl(start, in: web, expectsFirstMouse: false)
            try await waitForOrcaDOM(web, "document.querySelector('[data-sonner-toast][data-type=error]')?.innerText.includes('Privacy & Security')")
            #expect(model.prompt == "Before REPLACE after" && captures == 0)
        }
        try await clickOrcaControl(start, in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "document.body.innerText.includes('\(language.text("正在听写", "Listening"))')")
        #expect(captures == 1 && stops == 0 && model.prompt == "Before REPLACE after")
        let clock = ContinuousClock.now
        try await clickOrcaControl(stop, in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!!document.querySelector(\"\(start)\")")
        let result = model.prompt
        #expect(stops == 1)
        #expect(result.hasPrefix("Before ") && result.hasSuffix(" after") && !result.contains("REPLACE"))
        if recording == nil { #expect(result == "Before dictated words after") }
        else {
            #expect(result.lowercased().contains(language == .chinese ? "检查工作区" : "review the project"))
            #expect(!result.contains(" ，"))
            print("Dictation fixture \(language.rawValue), stop to draft \(clock.duration(to: .now)): \(result)")
        }
        #expect(model.pendingPromptSubmission == nil && model.followUpQueue.isEmpty && model.activeRun == nil)
        #expect(dictation.target == nil)
        let temporary = try #require(scratch)
        #expect(!FileManager.default.fileExists(atPath: temporary.path))
        if recording == nil {
            try await clickOrcaControl(start, in: web, expectsFirstMouse: false)
            try await waitForOrcaDOM(web, "document.body.innerText.includes('Listening')")
            window.close()
            #expect(stops == 2 && dictation.target == nil)
        }
    }

    private func mountComposer(_ model: AppModel, dictation: ComposerDictation) throws -> (NSWindow, WKWebView) {
        let installed = ProcessInfo.processInfo.environment["PCR_DICTATION_TEST_APP"].map {
            URL(fileURLWithPath: $0).appendingPathComponent("Contents/Resources/OrcaConversation")
        }
        let resources = try #require(installed ?? OrcaConversationResources.directory)
        let view = OrcaConversationView(resources: resources, context: "voice-test", language: model.appLanguage,
            textSize: .standard, dark: false, chatAppearance: .init(), blocks: [], revision: 1,
            work: .init(working: false, loading: false, expandWork: false),
            composer: OrcaComposer(model: model, runState: model.convState), makeDictation: { dictation },
            openURL: { _, _ in }, loadOperation: { _, _ in nil }, onFailure: { Issue.record("Dictation renderer failed") })
        let host = NSHostingView(rootView: view)
        let window = DictationTestWindow(contentRect: NSRect(x: 0, y: 0, width: 960, height: 550), styleMask: .borderless,
                                         backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        func webIn(_ node: NSView) -> WKWebView? {
            if let web = node as? WKWebView { return web }
            return node.subviews.lazy.compactMap(webIn).first
        }
        return (window, try #require(webIn(host)))
    }

    @Test func silenceIsDismissedOutsideTheComposerAndNeverEditsTheDraft() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let id = UUID()
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("unused.sock"),
            tokenURL: directory.appendingPathComponent("unused.token")), windowID: id,
            desktopStateStore: DesktopStateStore(windowID: id, directory: directory))
        defer { model.stopWindowObservation(); try? FileManager.default.removeItem(at: directory) }
        model.appLanguage = .chinese
        model.promptDraftContext = "quiet-take"
        model.prompt = "正在编辑的草稿"
        var recordings = 0
        let dictation = ComposerDictation(requestAccess: { true }, capture: { url, _ in
            recordings += 1
            let format = try #require(AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000,
                                                     channels: 1, interleaved: false))
            let file = try AVAudioFile(forWriting: url, settings: format.settings, commonFormat: .pcmFormatInt16, interleaved: false)
            if recordings != 4 {
                let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 24_000))
                buffer.frameLength = buffer.frameCapacity
                let samples = try #require(buffer.int16ChannelData)
                samples[0].initialize(repeating: 0, count: Int(buffer.frameLength))
                try file.write(from: buffer)
            }
            return {}
        }, transcribe: { url, language, preparing in
            if recordings == 2 { throw NSError(domain: "kAFAssistantErrorDomain", code: 1110) }
            return try await ComposerSpeechRecognition.text(url, language: language, preparingLanguage: preparing)
        })
        let (window, web) = try mountComposer(model, dictation: dictation)
        defer { window.close(); dictation.cancel() }
        let start = "button[aria-label='开始听写']:not(:disabled)"
        let stop = "button[aria-label='停止听写']:not(:disabled)"
        let toast = "[data-sonner-toast]:not([data-removed=true])"
        func quietTake() async throws {
            try await waitForOrcaDOM(web, "!!document.querySelector(\"\(start)\")")
            try await clickOrcaControl(start, in: web, expectsFirstMouse: false)
            try await waitForOrcaDOM(web, "document.body.innerText.includes('正在听写')")
            try await clickOrcaControl(stop, in: web, expectsFirstMouse: false)
            try await waitForOrcaDOM(web, """
                document.querySelector('\(toast) [data-title]')?.textContent === '未检测到语音'
                && !document.querySelector('\(toast)[data-type=error]')
                && !Array.from(document.querySelectorAll('[data-notice-kind]')).some(n => n.textContent.includes('语音'))
                && !!document.querySelector("\(start)")
                """)
        }
        try await quietTake()
        try #require(try await web.evaluateJavaScript("document.visibilityState") as? String == "visible")
        try await waitForOrcaDOM(web, """
            document.querySelector('[data-sonner-toast]').getBoundingClientRect().bottom
                <= document.querySelector('[data-composer-field]').getBoundingClientRect().top
            """)
        let displayed = ContinuousClock.now
        try await waitForOrcaDOM(web, "!document.querySelector('[data-sonner-toast]')")
        try #require(try await web.evaluateJavaScript("!document.querySelector('[data-sonner-toast]')") as? Bool == true)
        let elapsed = displayed.duration(to: .now)
        print("Silence notice cleared after \(elapsed); draft = \(model.prompt)")
        #expect(elapsed > .seconds(3) && elapsed < .seconds(6))
        try await quietTake()
        try await clickOrcaControl("\(toast) [data-close-button]", in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!document.querySelector('[data-sonner-toast]')")
        try await quietTake()
        try await clickOrcaControl(start, in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!document.querySelector('[data-sonner-toast]') && document.body.innerText.includes('正在听写')")
        // Stopping before any audio frames arrived has nothing to report.
        try await clickOrcaControl(stop, in: web, expectsFirstMouse: false)
        try await waitForOrcaDOM(web, "!!document.querySelector(\"\(start)\") && !document.querySelector('[data-sonner-toast]')")
        #expect(model.prompt == "正在编辑的草稿")
        #expect(model.pendingPromptSubmission == nil && model.followUpQueue.isEmpty)
        try await quietTake()
        let host = try #require(window.contentView as? NSHostingView<OrcaConversationView>)
        model.promptDraftContext = "another-conversation"
        model.prompt = "另一段草稿"
        var next = host.rootView
        next.revealLatest += 1
        let switched = ContinuousClock.now
        host.rootView = next
        try await waitForOrcaDOM(web, """
            document.querySelector('[data-composer-field] [contenteditable=true]')?.textContent === '另一段草稿'
            && !document.querySelector('[data-sonner-toast]')
            """)
        #expect(switched.duration(to: .now) < .seconds(1))
    }

    @Test func permissionDenialAndSwitchingDuringPermissionCannotLeaveTheMicrophoneRunning() async throws {
        let first = ComposerDictation.Target(context: "a", scope: "draft-a", session: "first")
        let second = ComposerDictation.Target(context: "b", scope: "draft-b", session: "second")
        var permission: CheckedContinuation<Bool, Never>?
        var captured = false
        let pending = ComposerDictation(requestAccess: { await withCheckedContinuation { permission = $0 } },
            capture: { _, _ in captured = true; return {} })
        let attempt = pending.start(first, captureEnded: {})
        while permission == nil { await Task.yield() }
        pending.cancel()
        permission?.resume(returning: true)
        await #expect(throws: CancellationError.self) { try await attempt.value }
        #expect(!captured && pending.target == nil)
        let denied = ComposerDictation(requestAccess: { false }, capture: { _, _ in captured = true; return {} })
        await #expect(throws: ComposerDictation.Failure.microphonePermission) { try await denied.start(second, captureEnded: {}).value }
        #expect(!captured && denied.target == nil)
    }

    @Test func anotherWindowCannotTakeTheMicrophoneAndLateRecognitionCannotReachTheNextDraft() async throws {
        let first = ComposerDictation.Target(context: "first", scope: "draft-a", session: "first")
        let next = ComposerDictation.Target(context: "second", scope: "draft-b", session: "second")
        var finalText: CheckedContinuation<String, Never>?
        var stops = 0
        let source = ComposerDictation(requestAccess: { true }, capture: { _, _ in { stops += 1 } },
            transcribe: { _, _, _ in await withCheckedContinuation { finalText = $0 } })
        let other = ComposerDictation(requestAccess: { true }, capture: { _, _ in {} })
        defer { source.cancel(); other.cancel() }
        try await source.start(first, captureEnded: {}).value
        await #expect(throws: ComposerDictation.Failure.microphoneBusy) { try await other.start(next, captureEnded: {}).value }
        let late = Task { try await source.finish(first, language: .english, preparingLanguage: {}) }
        while finalText == nil { await Task.yield() }
        source.cancel()
        try await source.start(next, captureEnded: {}).value
        finalText?.resume(returning: "Old draft only")
        await #expect(throws: CancellationError.self) { try await late.value }
        #expect(source.target == next && stops == 1)
    }
}
