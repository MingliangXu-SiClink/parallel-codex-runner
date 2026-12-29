import AppKit
import SwiftUI
import WebKit

struct WorkbenchSnapshot: Encodable, Equatable {
    struct Item: Encodable, Equatable {
        let id, title, detail: String
        var projectId: String?
    }
    struct Choice: Encodable, Equatable { let value, label: String }
    struct Preference: Encodable, Equatable { let value: String; let options: [Choice] }

    let route, token, page, locale: String
    let dark: Bool
    var usage: OrcaCodexUsageState?
    var sidebar: OrcaSidebarState?
    var review: OrcaReviewTab?
    var title = ""
    var blockReason: String?
    var settingsRow: String?
    var projects: [Item] = []
    var conversations: [Item] = []
    var choices: [String: Preference] = [:]
    var completion = false
    var expandWork = false
    var chat = ChatAppearance()
    var textScale: CGFloat = 1
    var fonts: [String] = []
    var count = 1
    var maximum = 1
}

private final class WorkspaceTabWebView: WKWebView {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

struct WorkbenchWebView: NSViewRepresentable {
    static let entry = URL(string: "pcr-orca://workbench/workbench.html")!
    let resources: URL
    let state: WorkbenchSnapshot
    let onAction: @MainActor ([String: Any]) async throws -> Void
    let onFailure: @MainActor () -> Void
    var readProject: (@MainActor (String) async throws -> [OrcaSidebarState.Row])? = nil

    func makeCoordinator() -> Coordinator { Coordinator(self) }
    func makeNSView(context: Context) -> WKWebView {
        let coordinator = context.coordinator
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.setURLSchemeHandler(coordinator, forURLScheme: "pcr-orca")
        configuration.userContentController.addScriptMessageHandler(coordinator, contentWorld: .page, name: "pcrWorkbench")
        let view = ["tabs", "usage"].contains(state.route) ? WorkspaceTabWebView(frame: .zero, configuration: configuration)
            : WKWebView(frame: .zero, configuration: configuration)
        view.setValue(false, forKey: "drawsBackground")
        view.underPageBackgroundColor = .clear
        view.navigationDelegate = coordinator
        coordinator.view = view
        view.load(URLRequest(url: Self.entry))
        return view
    }

    func updateNSView(_ view: WKWebView, context: Context) {
        context.coordinator.parent = self
        context.coordinator.publish()
    }

    static func dismantleNSView(_ view: WKWebView, coordinator: Coordinator) {
        if let window = view.window, window.firstResponder === view || window.firstResponder is NSView &&
            (window.firstResponder as? NSView)?.isDescendant(of: view) == true {
            window.makeFirstResponder(coordinator.previousResponder)
        }
        coordinator.view = nil
        view.configuration.userContentController.removeScriptMessageHandler(forName: "pcrWorkbench", contentWorld: .page)
        view.navigationDelegate = nil
        view.stopLoading()
    }

    @MainActor
    final class Coordinator: NSObject, WKURLSchemeHandler, WKNavigationDelegate, WKScriptMessageHandlerWithReply {
        var parent: WorkbenchWebView
        weak var view: WKWebView?
        weak var previousResponder: NSResponder?
        private var sent: WorkbenchSnapshot?
        /// Exact bytes of the last state the page rendered. Unrelated model changes
        /// often produce an unequal snapshot that encodes identically; those must
        /// not bridge the state again or re-render the React root.
        private var lastSentJSONData: Data?
        private var ready = false
        private let encoder: JSONEncoder = {
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.sortedKeys]
            return encoder
        }()
        init(_ parent: WorkbenchWebView) { self.parent = parent }

        func publish() {
            guard ready, let view, parent.state != sent else { return }
            let state = parent.state
            do {
                let data = try encoder.encode(state)
                sent = state
                guard data != lastSentJSONData else { return }
                guard let raw = String(data: data, encoding: .utf8) else {
                    parent.onFailure()
                    return
                }
                lastSentJSONData = data
                view.callAsyncJavaScript("window.pcrShowWorkbench(JSON.parse(raw))", arguments: ["raw": raw], in: nil, in: .page) { [weak self] result in
                    if case .failure = result, let self, self.view != nil {
                        self.lastSentJSONData = nil
                        self.parent.onFailure()
                    }
                }
            } catch { parent.onFailure() }
        }

        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage,
                                   replyHandler: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
            guard message.frameInfo.isMainFrame, message.frameInfo.request.url == WorkbenchWebView.entry,
                  let payload = message.body as? [String: Any], let action = payload["action"] as? String else {
                replyHandler(nil, "Invalid request"); return
            }
            if action == "ready" {
                ready = true
                // A (re)loaded page holds no state; always render it once.
                sent = nil
                lastSentJSONData = nil
                if !["sidebar", "tabs", "usage"].contains(parent.state.route), let view, let window = view.window, window.isKeyWindow {
                    previousResponder = window.firstResponder
                    window.makeFirstResponder(view)
                }
                publish()
                replyHandler(NSNull(), nil)
            } else if action == "failed" { replyHandler(NSNull(), nil); parent.onFailure() }
            else {
                guard payload["token"] as? String == parent.state.token else { replyHandler(nil, "View changed"); return }
                if action == "projectChildren", let project = payload["project"] as? String, let read = parent.readProject {
                    Task { @MainActor in
                        do {
                            let rows = try await read(project)
                            let value = try JSONSerialization.jsonObject(with: JSONEncoder().encode(rows))
                            replyHandler(value, nil)
                        } catch { replyHandler(nil, error.localizedDescription) }
                    }
                    return
                }
                Task { @MainActor in
                    do { try await parent.onAction(payload); replyHandler(NSNull(), nil) }
                    catch { replyHandler(nil, error.localizedDescription) }
                }
            }
        }

        func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
            guard let url = task.request.url, url.host == "workbench", url.scheme == "pcr-orca" else {
                task.didFailWithError(URLError(.unsupportedURL)); return
            }
            OrcaConversationResources.serveAsset(url, from: parent.resources, task: task)
        }
        func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {}
        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
            navigationAction.request.url == WorkbenchWebView.entry ? .allow : .cancel
        }
        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            if view != nil { parent.onFailure() }
        }
        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { if view != nil { parent.onFailure() } }
    }
}
