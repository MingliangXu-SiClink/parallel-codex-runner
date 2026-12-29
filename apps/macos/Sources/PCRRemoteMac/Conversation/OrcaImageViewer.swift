import AppKit
import ImageIO
import WebKit

/// The window owns the overlay. Orca owns the canvas, gestures, gallery controls and dialog focus.
@MainActor final class OrcaImageViewer: NSObject, WKURLSchemeHandler, WKScriptMessageHandlerWithReply, WKNavigationDelegate {
    static let entry = URL(string: "pcr-orca://media/media.html")!
    let resources: URL
    private(set) weak var webView: WKWebView?
    private var original: OriginalImage?
    private var source: URL?
    private var payload: [String: Any] = [:]
    private var ready = false
    var perform: (String) -> Void = { _ in }
    var failed: () -> Void = {}

    init(resources: URL) { self.resources = resources }

    func makeView(frame: NSRect) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.setURLSchemeHandler(self, forURLScheme: "pcr-orca")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "pcrMedia")
        let view = WKWebView(frame: frame, configuration: config)
        view.setValue(false, forKey: "drawsBackground")
        view.navigationDelegate = self
        view.allowsMagnification = false
        webView = view
        view.load(URLRequest(url: Self.entry))
        return view
    }

    func show(_ image: OriginalImage, language: AppLanguage, dark: Bool, index: Int, count: Int) {
        original = image
        let url = Self.entry.deletingLastPathComponent().appendingPathComponent("original/" + UUID().uuidString)
        source = url
        payload = ["src": url.absoluteString, "title": image.filename, "language": language == .chinese ? "zh-CN" : "en",
                   "dark": dark, "index": index, "count": count]
        publish()
    }

    private func publish() {
        guard ready, !payload.isEmpty else { return }
        webView?.callAsyncJavaScript("window.pcrShowImage(media)", arguments: ["media": payload],
            in: nil, in: .page) { [weak self] result in
                if case .failure = result { self?.failed() }
            }
    }

    func zoom(_ direction: String) {
        webView?.callAsyncJavaScript("window.pcrImageZoom(direction)", arguments: ["direction": direction],
            in: nil, in: .page, completionHandler: nil)
    }

    func detach() {
        failed = {}
        perform = { _ in }
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "pcrMedia", contentWorld: .page)
        webView?.navigationDelegate = nil
        webView?.stopLoading()
        original = nil
        webView = nil
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
        guard webView != nil, message.frameInfo.isMainFrame, message.frameInfo.request.url == Self.entry,
              let body = message.body as? [String: Any], let kind = body["kind"] as? String else {
            replyHandler(nil, "Image viewer closed")
            return
        }
        if kind == "ready" { ready = true; publish() }
        else if kind == "error" { failed() }
        else if let source, body["src"] as? String == source.absoluteString {
            if kind == "copyPNG" {
                do { try copyClipboardPNG(body["data"]) }
                catch { replyHandler(nil, error.localizedDescription); return }
            } else { perform(kind) }
        } else { replyHandler(nil, "The image changed"); return }
        replyHandler(NSNull(), nil)
    }

    func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
        guard let url = task.request.url, url.host == Self.entry.host else {
            task.didFailWithError(URLError(.unsupportedURL)); return
        }
        if url.path.hasPrefix("/original/") {
            guard url == source, let original, let response = HTTPURLResponse(url: url, statusCode: 200,
                httpVersion: "HTTP/1.1", headerFields: ["Content-Type": original.type.preferredMIMEType ?? "application/octet-stream",
                    "Access-Control-Allow-Origin": "*"]) else {
                task.didFailWithError(URLError(.fileDoesNotExist)); return
            }
            task.didReceive(response)
            task.didReceive(original.data)
            task.didFinish()
        } else { OrcaConversationResources.serveAsset(url, from: resources, task: task) }
    }
    func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {}
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
        navigationAction.request.url == Self.entry ? .allow : .cancel
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { failed() }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { failed() }
}

@MainActor func copyClipboardPNG(_ value: Any?, to pasteboard: NSPasteboard = .general) throws {
    let prefix = "data:image/png;base64,"
    guard let string = value as? String, string.hasPrefix(prefix), string.utf8.count <= 128 * 1024 * 1024,
          let data = Data(base64Encoded: String(string.dropFirst(prefix.count))),
          let source = CGImageSourceCreateWithData(data as CFData, nil),
          CGImageSourceGetType(source) as String? == "public.png" else { throw CocoaError(.fileReadCorruptFile) }
    try OriginalImage(data: data, type: .png, filename: "Image.png").copy(to: pasteboard)
}
