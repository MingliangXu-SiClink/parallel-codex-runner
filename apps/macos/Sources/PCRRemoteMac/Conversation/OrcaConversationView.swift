import AppKit
import SwiftUI
import WebKit

enum OrcaConversationResources {
    static var directory: URL? {
        var locations = [Bundle.main.resourceURL?.appendingPathComponent("OrcaConversation", isDirectory: true)]
        #if DEBUG
        var cursor = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        while cursor.path != "/" {
            let candidate = cursor.appendingPathComponent("OrcaConversation/output", isDirectory: true)
            if FileManager.default.fileExists(atPath: candidate.appendingPathComponent("index.html").path) {
                locations.append(candidate)
                break
            }
            cursor = cursor.deletingLastPathComponent()
        }
        #endif
        return locations.compactMap { $0 }.first { root in
            FileManager.default.fileExists(atPath: root.appendingPathComponent("index.html").path)
        }
    }
    static func serveAsset(_ url: URL, from resources: URL, task: WKURLSchemeTask) {
        let file = resources.appendingPathComponent(String(url.path.dropFirst())).standardizedFileURL
        let types = ["html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8",
                     "css": "text/css; charset=utf-8", "woff": "font/woff", "woff2": "font/woff2", "ttf": "font/ttf"]
        guard file.path.hasPrefix(resources.standardizedFileURL.path + "/"),
              let type = types[file.pathExtension],
              let data = try? Data(contentsOf: file, options: .mappedIfSafe),
              let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1",
                  headerFields: ["Content-Type": type, "Access-Control-Allow-Origin": "*"]) else {
            task.didFailWithError(URLError(.fileDoesNotExist))
            return
        }
        task.didReceive(response)
        task.didReceive(data)
        task.didFinish()
    }

}

/// Reloads the same packaged surface after a WebKit failure, without touching session state.
struct OrcaSurface<Content: View>: View {
    @Environment(\.appLanguage) private var language
    @State private var failed = false
    @State private var attempt = 0
    var close: (() -> Void)? = nil
    @ViewBuilder let content: (URL, @escaping @MainActor () -> Void) -> Content

    var body: some View {
        if let resources = OrcaConversationResources.directory, !failed {
            content(resources, { failed = true }).id(attempt)
        } else {
            VStack(spacing: 10) {
                Text(language.text("界面加载失败", "The interface could not load"))
                Button(language.text("重新加载", "Reload")) { attempt += 1; failed = false }
                if let close { Button(language.text("关闭", "Close"), action: close) }
            }.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

struct OrcaConversationWork: Equatable {
    let working: Bool
    let loading: Bool
    let expandWork: Bool
    var startedAt: Double?
    var workedSeconds: Double?
    var activity: String?
}

private final class TranscriptWebView: WKWebView {
    var tabStrip: CGRect = .zero

    // Keep click-through scoped to the read-only tabs. In particular a click
    // that merely activates this window must not send or adopt an answer.
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        if let event, !tabStrip.isEmpty {
            var point = convert(event.locationInWindow, from: nil)
            if !isFlipped { point.y = bounds.height - point.y }
            if tabStrip.contains(point) { return true }
        }
        return super.acceptsFirstMouse(for: event)
    }
}

struct OrcaConversationView: NSViewRepresentable {
    nonisolated static let entryURL = URL(string: "pcr-orca://conversation/index.html")!

    let resources: URL
    let context: String
    let language: AppLanguage
    let textSize: AppTextSize
    let dark: Bool
    let chatAppearance: ChatAppearance
    let blocks: [TranscriptBlock]
    let revision: UInt64
    let work: OrcaConversationWork
    var answerOnly = false
    var findCommand = ConversationFindCommandRequest.idle
    var revealLatest = 0
    var diagnostics: ConversationRenderDiagnostics?
    var branches: OrcaWorkspaceTabs?
    var branchAction: ((String, Int, Int?, Bool) async -> Void)?
    var composer: OrcaComposer?
    var makeDictation: @MainActor () -> ComposerDictation = { ComposerDictation() }
    var queue: OrcaQueue?
    var questions: [OrcaQuestion] = []
    var reveal: OrcaMessageTarget?
    var search: OrcaSearchTarget?
    var openLinkSettings: () -> Void = {}
    let openURL: (URL, TranscriptBlock?) -> Void
    var loadInlineImage: (String, TranscriptBlock) async throws -> OriginalImage = { _, _ in throw URLError(.unsupportedURL) }
    let loadOperation: @MainActor (TranscriptBlock, Int) async -> WorkOperationDetailPage?
    let onFailure: @MainActor () -> Void

    func makeCoordinator() -> Coordinator { Coordinator(resources: resources, dictation: makeDictation()) }

    func makeNSView(context: Context) -> WKWebView {
        makeWebView(coordinator: context.coordinator)
    }

    func makeWebView(coordinator: Coordinator) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        // Give the document its initial palette before any stylesheets paint.
        // Later appearance changes are delivered through the normal publication.
        if dark || answerOnly {
            configuration.userContentController.addUserScript(WKUserScript(
                source: """
                    document.documentElement.classList.toggle('dark', \(dark));
                    document.documentElement.classList.toggle('pcr-comparison', \(answerOnly));
                    """,
                injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        configuration.setURLSchemeHandler(coordinator, forURLScheme: Coordinator.scheme)
        configuration.userContentController.addScriptMessageHandler(coordinator, contentWorld: .page,
            name: Coordinator.channel)
        let view = TranscriptWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = coordinator
        coordinator.view = view
        coordinator.update(self)
        coordinator.load(in: view)
        return view
    }

    func updateNSView(_ view: WKWebView, context: Context) { context.coordinator.update(self) }

    static func dismantleNSView(_ view: WKWebView, coordinator: Coordinator) {
        coordinator.detach()
        view.configuration.userContentController.removeScriptMessageHandler(forName: Coordinator.channel, contentWorld: .page)
        view.stopLoading()
        view.navigationDelegate = nil
    }

    @MainActor
    final class Coordinator: NSObject, WKURLSchemeHandler, WKScriptMessageHandlerWithReply, WKNavigationDelegate {
        static let scheme = "pcr-orca"
        static let channel = "pcrConversation"

        private struct ProjectionIdentity: Equatable {
            let context: String
            let revision: UInt64
            let language: AppLanguage
            let openQuestionIDs: Set<String>
            // A comparison has one independent answer and no transcript revision.
            let comparedAnswer: TranscriptBlock?
        }

        private struct RenderIdentity: Equatable {
            let projection: ProjectionIdentity
            let textSize: AppTextSize
            let dark: Bool
            let chatAppearance: ChatAppearance
            let work: OrcaConversationWork
            let diagnostics: ConversationRenderDiagnostics?
            let branches: OrcaWorkspaceTabs?
            let composer: OrcaComposer.State?
            let queue: OrcaQueue.State?
            let questions: [OrcaQuestion.State]
            let reveal: OrcaMessageTarget?
            let search: OrcaSearchTarget?
        }

        private struct CachedProjection {
            let messages: [OrcaConversationPublication.Message]
            let blocks: [String: TranscriptBlock]
            let generated: [String: String]
            let promptID: String?
            let answerID: String?
        }

        let resources: URL
        weak var view: WKWebView?
        private var parent: OrcaConversationView?
        private var executionEditor: (context: ExecutionEditContext, scope: String)?
        private var sent: RenderIdentity?
        private var blocks: [String: TranscriptBlock] = [:]
        private var promptID: String?
        private var answerID: String?
        private var generation: UInt64 = 0
        private var findSequence = 0
        private var revealSequence = 0
        private var ready = false
        private var waitingForRenderer: Task<Void, Never>?
        private let inlineImages = OrcaConversationImages()
        private let operationRequests = OrcaOperationRequests()
        private let dictation: ComposerDictation
        private let encoder = JSONEncoder()
        private var imageReads: [ObjectIdentifier: Task<Void, Never>] = [:]
        private var attachmentRevision: UInt64 = 0
        private var generatedBlocks: [String: String] = [:]
        private var imageMIME: [String: String] = [:]
        /// Whether the loaded bundle exposes `window.pcrPatchMessages`; older
        /// prebuilt bundles only understand full `window.pcrPresent` snapshots.
        private var supportsIncrementalPatch = false
        /// Rows the page currently holds, in order, for computing streaming deltas.
        private var lastSentMessages: [OrcaConversationPublication.Message] = []
        private var lastSentContextKey: String?
        /// Bounded per-context LRU cache of projected rows so rapid back-and-forth
        /// Agent switches skip redundant formatting and block projection.
        private var projectionCache: [(identity: ProjectionIdentity, result: CachedProjection)] = []
        private let projectionCacheLimit = 8

        init(resources: URL, dictation: ComposerDictation = ComposerDictation()) {
            self.resources = resources.standardizedFileURL
            self.dictation = dictation
            super.init()
            NotificationCenter.default.addObserver(self, selector: #selector(dictationWindowWillClose(_:)),
                name: NSWindow.willCloseNotification, object: nil)
            NotificationCenter.default.addObserver(self, selector: #selector(dictationWindowWillClose(_:)),
                name: NSApplication.willTerminateNotification, object: nil)
        }

        @objc private func dictationWindowWillClose(_ note: Notification) {
            guard let target = dictation.target,
                  note.name == NSApplication.willTerminateNotification || (note.object as? NSWindow) === view?.window else { return }
            dictationEvent("cancelled", target: target)
            dictation.cancel()
        }

        func load(in view: WKWebView) {
            executionEditor = nil
            supportsIncrementalPatch = false
            operationRequests.cancelAll()
            resetSentMessages()
            waitingForRenderer = Task { [weak self] in
                do { try await Task.sleep(for: .seconds(5)) } catch { return }
                guard let self, !self.ready else { return }
                self.parent?.onFailure()
            }
            view.load(URLRequest(url: OrcaConversationView.entryURL))
        }

        private func resetImages() {
            inlineImages.clear()
            generatedBlocks.removeAll()
            imageMIME.removeAll()
        }

        func detach() {
            dictation.cancel()
            operationRequests.cancelAll()
            for task in imageReads.values { task.cancel() }
            imageReads.removeAll()
            resetImages()
            projectionCache.removeAll()
            waitingForRenderer?.cancel()
            waitingForRenderer = nil
            parent = nil
            view = nil
        }

        func update(_ view: OrcaConversationView) {
            if parent?.dark != view.dark || parent?.answerOnly != view.answerOnly {
                let white: CGFloat = view.dark ? (view.answerOnly ? 33 : 21) / 255.0 : 1
                self.view?.underPageBackgroundColor = NSColor(srgbRed: white, green: white, blue: white, alpha: 1)
            }
            if parent?.context != view.context || parent?.branches?.compact != view.branches?.compact {
                (self.view as? TranscriptWebView)?.tabStrip = .zero
            }
            if let target = dictation.target, target.context != view.context || target.scope != view.composer?.scope
                || view.composer?.acceptsDictation != true { dictation.cancel() }
            if parent?.context != view.context {
                executionEditor = nil
                resetImages()
                operationRequests.cancelAll()
                resetSentMessages()
            }
            parent = view
            publish()
        }

        private func resetSentMessages() {
            lastSentMessages.removeAll()
            lastSentContextKey = nil
        }

        /// Detects once per page load whether the bundle accepts row deltas.
        private func probeIncrementalPatch(in webView: WKWebView) {
            webView.callAsyncJavaScript("return typeof window.pcrPatchMessages === \"function\"", arguments: [:],
                in: nil, in: .page) { [weak self] result in
                    guard let self, self.view === webView else { return }
                    if case .success(let value) = result {
                        self.supportsIncrementalPatch = (value as? Bool) == true
                    } else {
                        self.supportsIncrementalPatch = false
                    }
            }
        }

        private func resendFullSnapshot() {
            sent = nil
            resetSentMessages()
            publish()
        }

        private func publish() {
            guard ready, let parent, let view else { return }
            let questions = parent.questions.compactMap(\.state)
            if let editor = executionEditor,
               parent.composer?.canConfigure != true || parent.composer?.scope != editor.scope
                || parent.composer.map({ ExecutionEditContext($0.model) }) != editor.context
                || questions.contains(where: \.blocking) {
                executionEditor = nil
            }
            let ids = Set(questions.map(\.id))
            let projection = ProjectionIdentity(context: parent.context, revision: parent.revision,
                language: parent.language, openQuestionIDs: ids,
                comparedAnswer: parent.answerOnly ? parent.blocks.first : nil)
            let identity = RenderIdentity(projection: projection, textSize: parent.textSize,
                dark: parent.dark, chatAppearance: parent.chatAppearance, work: parent.work, diagnostics: parent.diagnostics,
                branches: parent.branches, composer: parent.composer?.makeState(showExecution: executionEditor != nil),
                queue: parent.queue?.state, questions: questions, reveal: parent.reveal, search: parent.search)
            if sent != identity {
                var nextMessages: [OrcaConversationPublication.Message]?
                if sent?.projection != projection {
                    let cached: CachedProjection
                    if let hitIndex = projectionCache.firstIndex(where: { $0.identity == projection }) {
                        let entry = projectionCache.remove(at: hitIndex)
                        projectionCache.append(entry)
                        cached = entry.result
                    } else {
                        let projected = OrcaConversationPublication.project(parent.blocks, context: parent.context,
                            language: parent.language, openQuestionIDs: ids)
                        let computedPromptID = projected.messages.last { row in
                            row.role == "user" && projected.blocks[row.id]?.isHistorical == false
                        }?.id
                        let computedAnswerID = projected.messages.last { row in
                            guard let block = projected.blocks[row.id] else { return false }
                            return !block.isHistorical && block.isFinalAnswer && block.kind == .output
                        }?.id
                        cached = CachedProjection(
                            messages: projected.messages,
                            blocks: projected.blocks,
                            generated: projected.generated,
                            promptID: computedPromptID,
                            answerID: computedAnswerID
                        )
                        // Keep at most one revision per context so streaming ticks
                        // on one Agent cannot evict other recently visited Agents.
                        projectionCache.removeAll { $0.identity.context == projection.context }
                        projectionCache.append((identity: projection, result: cached))
                        if projectionCache.count > projectionCacheLimit {
                            projectionCache.removeFirst(projectionCache.count - projectionCacheLimit)
                        }
                    }
                    blocks = cached.blocks
                    operationRequests.retainVisible(blocks)
                    promptID = cached.promptID
                    answerID = cached.answerID
                    if generatedBlocks != cached.generated {
                        generatedBlocks = cached.generated
                        attachmentRevision &+= 1
                    }
                    nextMessages = cached.messages
                }
                generation &+= 1
                var publication = OrcaConversationPublication(context: parent.context, generation: String(generation),
                    attachmentRevision: attachmentRevision, language: parent.language == .chinese ? "zh-CN" : "en", dark: parent.dark,
                    chatAppearance: parent.chatAppearance, textScale: parent.textSize.transcriptScale, working: parent.work.working,
                    loading: parent.work.loading, expandWork: parent.work.expandWork,
                    workingStartedAt: parent.work.startedAt, workedSeconds: parent.work.workedSeconds,
                    activity: parent.work.activity, branches: identity.branches,
                    composer: identity.composer, queue: identity.queue, questions: questions, reveal: parent.reveal, search: parent.search, messages: nil)
                publication.branches?.promptID = promptID
                publication.branches?.answerID = answerID
                publication.answerOnly = parent.answerOnly ? true : nil
                if let nextMessages {
                    if supportsIncrementalPatch, lastSentContextKey == parent.context {
                        publication.messagesPatch = .init(previous: lastSentMessages, next: nextMessages)
                    }
                    if publication.messagesPatch == nil { publication.messages = nextMessages }
                }
                // Pass a single UTF-8 JSON string and parse in JSC, avoiding main-thread
                // JSONSerialization NSDictionary/NSArray construction and WebKit Obj-C bridging.
                guard let data = try? encoder.encode(publication),
                      let raw = String(data: data, encoding: .utf8) else {
                    parent.onFailure()
                    return
                }
                if let nextMessages {
                    lastSentMessages = nextMessages
                    lastSentContextKey = parent.context
                }
                let script = publication.messagesPatch == nil
                    ? "window.pcrPresent(JSON.parse(raw))" : "return window.pcrPatchMessages(JSON.parse(raw))"
                sent = identity
                view.callAsyncJavaScript(script, arguments: ["raw": raw],
                    in: nil, in: .page) { [weak self] result in
                        switch result {
                        case .failure: self?.parent?.onFailure()
                        case .success(let applied):
                            // The page could not apply the delta to its rows.
                            if (applied as? Bool) == false { self?.resendFullSnapshot() }
                        }
                }
            }
            if parent.findCommand.sequence != findSequence {
                findSequence = parent.findCommand.sequence
                switch parent.findCommand.command {
                case .open: command("find")
                case .next: command("findNext")
                case .previous: command("findPrevious")
                }
            }
            if parent.revealLatest != revealSequence {
                revealSequence = parent.revealLatest
                command("latest")
            }
        }

        private func command(_ command: String) {
            view?.callAsyncJavaScript("window.pcrInvoke(command)", arguments: ["command": command],
                in: nil, in: .page, completionHandler: nil)
        }

        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage,
                                   replyHandler: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
            guard message.name == Self.channel, message.frameInfo.isMainFrame,
                  message.frameInfo.request.url == OrcaConversationView.entryURL,
                  let values = message.body as? [String: Any], let kind = values["kind"] as? String,
                  let parent else {
                replyHandler(nil, "The conversation is no longer open.")
                return
            }
            switch kind {
            case "ready":
                dictation.cancel()
                operationRequests.cancelAll()
                waitingForRenderer?.cancel()
                waitingForRenderer = nil
                ready = true
                sent = nil
                resetSentMessages()
                if let view { probeIncrementalPatch(in: view) }
                publish()
                replyHandler(NSNull(), nil)
                return
            case "error":
                dictation.cancel()
                parent.onFailure()
                replyHandler(NSNull(), nil)
                return
            case "branchBounds":
                if values["context"] as? String == parent.context,
                   let view = view as? TranscriptWebView {
                    if let rect = values["rect"] as? [CGFloat], rect.count == 4,
                       parent.branches?.compact == false, rect[3] > 0, rect[3] <= 100 {
                        view.tabStrip = CGRect(x: rect[0], y: rect[1], width: rect[2], height: rect[3])
                    } else {
                        view.tabStrip = .zero
                    }
                }
                replyHandler(NSNull(), nil)
                return
            case "branch":
                // A second tab click can arrive before the first selection
                // has painted. Only selection may span two Agents in one turn.
                guard let origin = values["context"] as? String,
                      let branches = parent.branches, let action = values["action"] as? String,
                      origin == parent.context || (action == "select"
                        && transcriptContextChangesOnlyAgent(from: origin, to: parent.context)),
                      values["run"] as? String == branches.run,
                      let agent = values["agent"] as? Int,
                      branches.items.contains(where: { $0.agent == agent }),
                      let perform = parent.branchAction else {
                    replyHandler(nil, "The answer is no longer visible.")
                    return
                }
                let target = values["target"] as? Int
                let after = values["after"] as? Bool ?? false
                Task { await perform(action, agent, target, after) }
                replyHandler(NSNull(), nil)
                return
            case "copy":
                if let text = values["text"] as? String, text.utf8.count <= 16 * 1024 * 1024 {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(text, forType: .string)
                }
                replyHandler(NSNull(), nil)
                return
            case "copyPNG":
                do { try copyClipboardPNG(values["data"]); replyHandler(NSNull(), nil) }
                catch { replyHandler(nil, error.localizedDescription) }
                return
            case "clipboard":
                replyHandler(NSPasteboard.general.string(forType: .string) ?? "", nil)
                return
            default: break
            }
            guard values["context"] as? String == parent.context else {
                replyHandler(nil, "The selected conversation changed.")
                return
            }
            let block = (values["id"] as? String).flatMap { blocks[$0] }
            switch kind {
            case "dictation":
                guard let composer = parent.composer, composer.acceptsDictation,
                      let scope = values["scope"] as? String, composer.scope == scope,
                      let session = values["session"] as? String, session.utf8.count == 32,
                      let action = values["action"] as? String else {
                    replyHandler(nil, parent.language.text("听写输入框已关闭。", "The dictation field has closed."))
                    return
                }
                let target = ComposerDictation.Target(context: parent.context, scope: scope, session: session)
                if action == "cancel" {
                    if dictation.target == target { dictation.cancel() }
                    replyHandler(NSNull(), nil)
                    return
                }
                let starting = action == "start" ? dictation.start(target) { [weak self] in
                    self?.dictationEvent("ended", target: target)
                } : nil
                Task { [self] in
                    guard self.parent?.context == target.context, composer.scope == target.scope,
                          self.parent?.composer?.acceptsDictation == true else {
                        if self.dictation.target == target { self.dictation.cancel() }
                        replyHandler(NSNull(), nil)
                        return
                    }
                    do {
                        if let starting {
                            try await starting.value
                            replyHandler(true, nil)
                        } else if action == "finish" {
                            let text = try await dictation.finish(target, language: parent.language) { [weak self] in
                                self?.dictationEvent("preparingLanguage", target: target)
                            }
                            replyHandler(text.map { $0 as Any } ?? NSNull(), nil)
                        } else { replyHandler(nil, "Unknown dictation action.") }
                    } catch is CancellationError { replyHandler(NSNull(), nil) }
                    catch {
                        let message = (error as? ComposerDictation.Failure)?.message(parent.language)
                            ?? parent.language.userMessage(for: error)
                        replyHandler(nil, message)
                    }
                }
                return
            case "questionDraft", "questionAnswer":
                guard let id = values["id"] as? String, let question = parent.questions.first(where: { $0.snapshot.id == id }),
                      let answers = values["answers"] as? [String: String] else {
                    replyHandler(nil, "The original question is no longer available.")
                    return
                }
                Task {
                    do {
                        try await question.update(answers, id: id, submitting: kind == "questionAnswer")
                        replyHandler(true, nil)
                    } catch {
                        replyHandler(nil, parent.language.userMessage(for: error))
                    }
                }
                return
            case "queueAction":
                guard let queue = parent.queue, let action = values["action"] as? String else {
                    replyHandler(false, nil)
                    return
                }
                Task { replyHandler(await queue.perform(action, values: values), nil) }
                return
            case "composerExecution":
                guard let composer = parent.composer, composer.canConfigure,
                      !parent.questions.contains(where: { $0.state?.blocking == true }),
                      let scope = values["scope"] as? String, scope == composer.scope,
                      values["generation"] as? Int == composer.model.workspaceContextGeneration,
                      let action = values["action"] as? String else { replyHandler(false, nil); return }
                let editContext = ExecutionEditContext(composer.model)
                if action == "open" {
                    executionEditor = (editContext, scope)
                    publish()
                    replyHandler(true, nil)
                    if composer.model.daemonOnline, composer.model.modelOptionsError == nil,
                       composer.model.primaryModelOptions == nil || composer.model.synthesisModelOptions == nil {
                        Task { await composer.model.reloadModelOptions() }
                    }
                    return
                }
                guard executionEditor?.context == editContext, executionEditor?.scope == scope else {
                    replyHandler(false, nil)
                    return
                }
                if action == "close" || action == "more" {
                    executionEditor = nil
                    publish()
                    if action == "more" { composer.model.settingsPresented = true }
                    replyHandler(true, nil)
                } else if action == "retry" {
                    Task { await composer.model.reloadModelOptions() }
                    replyHandler(true, nil)
                } else if let stage = (values["stage"] as? String).flatMap(ExecutionStage.init(rawValue:)),
                          let value = values["value"] as? String {
                    let group = values["group"] as? String
                    Task {
                        let applied = await composer.editExecution(action, stage: stage, value: value, group: group, context: editContext)
                        replyHandler(applied, nil)
                    }
                } else { replyHandler(false, nil) }
                return
            case "composerOption":
                guard let composer = parent.composer, let scope = values["scope"] as? String,
                      let option = values["option"] as? String, let value = values["value"] as? String else {
                    replyHandler(NSNull(), nil)
                    return
                }
                Task {
                    guard let options = await composer.setOption(option, value: value, scope: scope),
                          let data = try? JSONEncoder().encode(options),
                          let result = try? JSONSerialization.jsonObject(with: data) else {
                        replyHandler(NSNull(), nil)
                        return
                    }
                    replyHandler(result, nil)
                }
                return
            case "draft", "composerAction":
                guard let composer = parent.composer, let scope = values["scope"] as? String,
                      composer.scope == scope else {
                    replyHandler(nil, "The draft belongs to a different conversation.")
                    return
                }
                let text = values["text"] as? String
                guard text.map({ $0.utf8.count <= 16 * 1024 * 1024 }) ?? true else {
                    replyHandler(nil, "The draft is too large.")
                    return
                }
                if kind == "draft", let text {
                    let selection = (values["location"] as? Int).flatMap { location in
                        (values["length"] as? Int).map { PromptEditorSelection(location: location, length: $0) }
                    }
                    composer.updateDraft(text, scope: scope, selection: selection)
                } else if let action = values["action"] as? String {
                    Task {
                        let draft = await composer.perform(action, text: text, scope: scope, window: self.view?.window)
                        replyHandler(draft.map { $0 as Any } ?? NSNull(), nil)
                    }
                    return
                }
            case "frame":
                if values["generation"] as? String == String(generation),
                   !parent.work.loading, let snapshot = parent.diagnostics {
                    InteractionDiagnostics.frameSubmitted(snapshot, itemCount: blocks.count)
                }
            case "link":
                if let href = values["href"] as? String, let url = URL(string: href),
                   workspaceLinkKind(href) == .external {
                    parent.openURL(url, block)
                } else if let path = values["filePath"] as? String, !path.isEmpty {
                    var location = URLComponents()
                    if path.hasPrefix("/") {
                        location.scheme = "file"
                        location.host = ""
                        location.path = path
                    } else if ["./", "../", "~/"].contains(where: { path.hasPrefix($0) }) {
                        location.path = path
                    } else {
                        location.path = "./" + path
                    }
                    if let line = values["line"] as? Int, line > 0 { location.fragment = "L\(line)" }
                    if let url = location.url { parent.openURL(url, block) }
                }
            case "linkSettings": parent.openLinkSettings()
            case "registerImage":
                guard let block, let src = values["src"] as? String else {
                    replyHandler(nil, "Invalid image reference")
                    return
                }
                if let id = OrcaConversationImages.generatedImageID(in: src), let sourceBlock = generatedBlocks[id] {
                    replyHandler(OrcaConversationImages.attachmentURL(blockID: sourceBlock, context: parent.context).absoluteString, nil)
                    return
                }
                guard let url = inlineImages.register(source: src, blockID: block.id, context: parent.context) else {
                    replyHandler(nil, "Invalid image reference")
                    return
                }
                replyHandler(url.absoluteString, nil)
                return
            case "image", "saveImage":
                guard let block else { replyHandler(nil, "Image no longer available"); return }
                let context = parent.context
                let current: () -> Bool = { [weak self] in self?.parent?.context == context }
                if let token = values["token"] as? String {
                    Task {
                        do {
                            let original = try await self.inlineImages.image(token: token, block: block, load: parent.loadInlineImage)
                            guard self.parent?.context == parent.context, self.blocks[block.id] != nil else {
                                throw CancellationError()
                            }
                            let asset = ImageAsset(data: original.data, suggestedName: original.filename)
                            if kind == "image" { ImageActions.open([asset], at: 0, language: parent.language, from: self.view?.window, whileCurrent: current) }
                            else { ImageActions.save(asset, language: parent.language, from: self.view?.window) }
                            replyHandler(NSNull(), nil)
                        } catch { replyHandler(nil, error.localizedDescription) }
                    }
                    return
                }
                if let gallery = OrcaConversationImages.gallery(block.id, in: parent.blocks, language: parent.language) {
                    if kind == "image" {
                        ImageActions.open(gallery.assets, at: gallery.index, language: parent.language, from: view?.window, whileCurrent: current)
                    } else { ImageActions.save(gallery.assets[gallery.index], language: parent.language, from: view?.window) }
                }
            case "toolClosed":
                if let id = values["id"] as? String, let event = values["eventId"] as? Int {
                    operationRequests.close(id: id, eventID: event)
                }
            case "toolOutput", "toolPreview":
                guard let block else { replyHandler(NSNull(), nil); return }
                operationRequests.open(block, full: kind == "toolOutput", eventID: values["eventId"] as? Int,
                    load: parent.loadOperation, reply: replyHandler)
                return
            default: break
            }
            replyHandler(NSNull(), nil)
        }

        func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
            guard let url = task.request.url, url.host == "conversation", url.scheme == Self.scheme else {
                task.didFailWithError(URLError(.unsupportedURL))
                return
            }
            let data: Data?
            let mime: String
            if url.path == "/markdown-image" {
                let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
                guard let parent, query.first(where: { $0.name == "context" })?.value == parent.context,
                      let id = query.first(where: { $0.name == "id" })?.value, let block = blocks[id],
                      let token = query.first(where: { $0.name == "token" })?.value else {
                    task.didFailWithError(URLError(.fileDoesNotExist)); return
                }
                let key = ObjectIdentifier(task)
                imageReads[key] = Task { [weak self] in
                    guard let self else { return }
                    defer { self.imageReads.removeValue(forKey: key) }
                    do {
                        let image = try await self.inlineImages.image(token: token, block: block, load: parent.loadInlineImage)
                        guard !Task.isCancelled else { return }
                        guard self.parent?.context == parent.context, self.blocks[id] != nil,
                              let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1",
                                headerFields: ["Content-Type": image.type.preferredMIMEType ?? "application/octet-stream",
                                    "Access-Control-Allow-Origin": "*"]) else { throw URLError(.fileDoesNotExist) }
                        task.didReceive(response)
                        task.didReceive(image.data)
                        task.didFinish()
                    } catch { if !Task.isCancelled { task.didFailWithError(error) } }
                }
                return
            }
            if url.path == "/image" {
                let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
                let id = query.first(where: { $0.name == "id" })?.value
                let context = query.first(where: { $0.name == "context" })?.value
                guard context == parent?.context, let id, let image = blocks[id]?.image else {
                    task.didFailWithError(URLError(.fileDoesNotExist))
                    return
                }
                data = image.data
                if let cached = imageMIME[id] {
                    mime = cached
                } else {
                    mime = (try? ImageAsset(data: image.data, suggestedName: "Image")
                        .resolve().type.preferredMIMEType) ?? "application/octet-stream"
                    imageMIME[id] = mime
                }
            } else {
                OrcaConversationResources.serveAsset(url, from: resources, task: task)
                return
            }
            guard let data,
                  let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1",
                    headerFields: ["Content-Type": mime, "Access-Control-Allow-Origin": "*"])
            else {
                task.didFailWithError(URLError(.fileDoesNotExist))
                return
            }
            task.didReceive(response)
            task.didReceive(data)
            task.didFinish()
        }

        func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {
            imageReads.removeValue(forKey: ObjectIdentifier(task))?.cancel()
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
            navigationAction.request.url == OrcaConversationView.entryURL ? .allow : .cancel
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            parent?.onFailure()
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            // A finished load is a fresh page: it holds no rows until the next
            // full snapshot, and its bundle decides whether deltas are accepted.
            resetSentMessages()
            probeIncrementalPatch(in: webView)
        }

        private func dictationEvent(_ event: String, target: ComposerDictation.Target) {
            guard dictation.target == target else { return }
            view?.callAsyncJavaScript("window.dispatchEvent(new CustomEvent('pcr-dictation', {detail: {event, session}}))",
                arguments: ["event": event, "session": target.session], in: nil, in: .page, completionHandler: nil)
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            supportsIncrementalPatch = false
            resetSentMessages()
            dictation.cancel()
            parent?.onFailure()
        }


    }
}
