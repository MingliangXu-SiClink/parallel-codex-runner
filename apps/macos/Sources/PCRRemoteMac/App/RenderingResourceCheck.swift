import AppKit
import WebKit

enum RenderingResourceCheck {
    /// Foundation can report the main bundle under /private/tmp while a
    /// nested SwiftPM bundle reports the same directory under /tmp.
    static func contains(_ item: URL, in directory: URL) -> Bool {
        let root = directory.resolvingSymlinksInPath().pathComponents
        let path = item.resolvingSymlinksInPath().pathComponents
        return path.count > root.count && path.starts(with: root)
    }

    /// Smoke-test the same bridge, modules and KaTeX fonts as a real answer.
    /// The hidden web view uses an ephemeral store and has no client or workspace.
    @MainActor
    private static func conversationFailure() async -> String? {
        guard let resources = OrcaConversationResources.directory else {
            return "Conversation resources are unavailable."
        }
        var failed = false
        let sample = #"""
        Integral $\int_0^1 x^2 dx = \frac{1}{3}$ and $\pi_0$.

        ~~~swift
        let resourceProbe = 42
        ~~~
        """#
        let reader = OrcaConversationView(
            resources: resources, context: "resource-check", language: .english,
            textSize: .standard, dark: false, chatAppearance: .init(),
            blocks: [.init(id: "resource-check", kind: .output, text: sample)], revision: 1,
            work: .init(working: false, loading: false, expandWork: false),
            openURL: { _, _ in }, loadOperation: { _, _ in nil }, onFailure: { failed = true }
        )
        let coordinator = reader.makeCoordinator()
        let web = reader.makeWebView(coordinator: coordinator)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 720, height: 520),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = web
        defer {
            OrcaConversationView.dismantleNSView(web, coordinator: coordinator)
            window.close()
        }
        let probe = """
            (() => {
                const math = [...document.querySelectorAll('.katex-html')]
                const code = document.querySelector('[data-native-chat-code-content]')
                if (document.querySelector('.katex-error')) return 'invalid math'
                if (!code?.textContent.includes('resourceProbe = 42')) return 'missing code block'
                if (math.length !== 2 || math.some(node => node.getBoundingClientRect().height < 1))
                    return 'missing math'
                const fonts = Array.from(document.fonts).filter(font => font.family.includes('KaTeX'))
                if (!fonts.some(font => font.status === 'loaded') || fonts.some(font => font.status === 'error'))
                    return 'missing math fonts'
                return 'ready'
            })()
            """
        let deadline = ContinuousClock.now + .seconds(7)
        var status = "waiting for WebKit"
        while !Task.isCancelled && !failed && ContinuousClock.now < deadline {
            if let state = try? await web.evaluateJavaScript(probe) as? String {
                status = state
                if state == "ready" { return nil }
            }
            try? await Task.sleep(for: .milliseconds(35))
        }
        return "Conversation rendering failed (\(failed ? "load error" : status))."
    }

    @MainActor
    static func failures() async -> [String] {
        _ = NSApplication.shared
        var result: [String] = []
        for (language, expected) in [(AppLanguage.chinese, "\u{6267}\u{884c}\u{65b9}\u{5f0f}"), (.english, "Execution")] {
            if language.localized("Execution") != expected {
                result.append("Packaged execution configuration localization did not load: \(language.rawValue)")
            }
        }
        if Bundle.main.bundleURL.pathExtension == "app" {
            guard let resources = Bundle.main.resourceURL else { return ["Missing app resources."] }
            for entry in ["index.html", "app.js", "app.css", "theme.css", "math.css",
                          "workbench.html", "workbench.js", "workbench.css", "media.html", "media.js",
                          "LICENSE-Orca", "ThirdPartyNotices.txt", "fonts/OFL-Geist.txt",
                          "fonts/SymbolsNerdFontMono-OFL.txt"] {
                guard let url = OrcaConversationResources.directory?.appendingPathComponent(entry),
                      contains(url, in: resources), FileManager.default.fileExists(atPath: url.path) else {
                    result.append("Missing packaged Orca resource: \(entry)")
                    continue
                }
            }
            for name in ["Parallel-Codex-Runner"] {
                let url = resources.appendingPathComponent("Licenses/\(name).txt")
                if !contains(url, in: resources) || (try? Data(contentsOf: url).isEmpty) != false {
                    result.append("Missing or empty packaged notice for \(name).")
                }
            }
        }
        if let failure = await conversationFailure() { result.append(failure) }
        if let shell = FilePreviewSession.shellURL {
            if Bundle.main.bundleURL.pathExtension == "app",
               let resources = Bundle.main.resourceURL,
               !contains(shell, in: resources) {
                result.append("Document preview did not use packaged resources.")
            }
            for name in ["preview.js", "preview.css", "docx-preview.min.js", "jszip.min.js"] {
                if !FileManager.default.fileExists(atPath: shell.deletingLastPathComponent().appendingPathComponent(name).path) {
                    result.append("Missing packaged preview resource: \(name)")
                }
            }
        } else { result.append("Missing packaged document preview.") }
        let source = "let value = 42\n// Packaged syntax resources\nprint(\"ready\")\n"
        for dark in [true, false] {
            let styled = await ReviewSyntaxRenderer.shared.render(ReviewSyntaxRequest(
                text: source, path: "check.swift", isDiff: false, fontSize: 14, dark: dark)).value
            var colors = Set<String>()
            styled.enumerateAttribute(.foregroundColor, in: NSRange(location: 0, length: styled.length)) { value, _, _ in
                if let color = (value as? NSColor)?.usingColorSpace(.deviceRGB) {
                    colors.insert("\(color.redComponent),\(color.greenComponent),\(color.blueComponent)")
                }
            }
            if styled.string != source || colors.count < 2 {
                result.append("Syntax highlighting did not render (dark: \(dark)).")
            }
        }
        return result
    }
}
