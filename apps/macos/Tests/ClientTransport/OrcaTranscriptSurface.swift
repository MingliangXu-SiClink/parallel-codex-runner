import AppKit
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

/// Response timing ends at the rendered answer in the shipping workbench.
/// A label, draft, inactive branch or the prompt echoing the marker cannot pass.
@MainActor
final class OrcaTranscriptSurface {
    let model: AppModel
    let window: NSWindow

    init(model: AppModel) {
        self.model = model
        _ = NSApplication.shared
        window = NSWindow(contentRect: .init(x: 0, y: 0, width: 1050, height: 820),
                          styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        let host = NSHostingView(rootView: WorkspaceWorkbench()
            .environmentObject(model)
            .environmentObject(model.convState)
            .environment(\.scenePhase, .inactive))
        window.contentView = host
        host.layoutSubtreeIfNeeded()
    }

    func close() {
        window.contentView = nil
        window.close()
    }

    private func reader(in view: NSView?) -> WKWebView? {
        if let web = view as? WKWebView, web.url == OrcaConversationView.entryURL { return web }
        for child in view?.subviews ?? [] {
            if let web = reader(in: child) { return web }
        }
        return nil
    }

    private(set) var texts: [String] = []

    /// Sample only rows intersecting the real transcript viewport. Virtualized
    /// overscan and the composer must not count towards first paint.
    func update() async {
        window.contentView?.layoutSubtreeIfNeeded()
        texts = []
        guard let web = reader(in: window.contentView) else { return }
        let rows = try? await web.evaluateJavaScript("""
            (() => {
                const timeline = document.querySelector('[data-native-chat-window]')
                if (!timeline) return []
                const viewport = timeline.getBoundingClientRect()
                const visible = Array.from(timeline.querySelectorAll('[data-index]')).filter(row => {
                    if (row.parentElement.closest('[data-index]')) return false
                    const box = row.getBoundingClientRect()
                    return box.width > 0 && box.height > 0 &&
                        box.bottom > Math.max(viewport.top, 0) && box.top < Math.min(viewport.bottom, innerHeight)
                })
                return visible.map(row => row.innerText)
            })()
            """) as? [String]
        texts = (rows ?? []).flatMap { $0.split(whereSeparator: \.isNewline) }.map {
            $0.trimmingCharacters(in: .whitespacesAndNewlines)
        }
    }

    func showsReply(_ answer: String) async -> Bool {
        guard let run = model.activeRun, let agent = model.selectedAgent,
              model.transcripts[agent]?.sourceRunID == run.runId,
              let match = model.selectedTranscriptBlocks.last(where: {
                  $0.kind == .output && $0.text.contains(answer)
              }) else { return false }
        window.contentView?.layoutSubtreeIfNeeded()
        guard let web = reader(in: window.contentView) else { return false }
        let result = try? await web.callAsyncJavaScript("""
            const timeline = document.querySelector('[data-native-chat-window]')
            if (!timeline) return false
            const viewport = timeline.getBoundingClientRect()
            const prose = timeline.querySelectorAll('[data-native-chat-quote-source] p')
            return Array.from(prose).some(p => {
                const row = p.closest('[data-native-chat-message-id]')
                if (row && row.dataset.nativeChatMessageId !== id) return false
                const box = p.getBoundingClientRect()
                return p.innerText.trim().replace(/[.!。]+$/, '') === answer.replace(/[.!。]+$/, '') &&
                    box.width > 0 && box.height > 0 && box.bottom > Math.max(viewport.top, 0) &&
                    box.top < Math.min(viewport.bottom, innerHeight)
            })
            """, arguments: ["id": match.id, "answer": answer], in: nil, contentWorld: .page)
        return result as? Bool == true && model.activeRun?.runId == run.runId && model.selectedAgent == agent
    }

    func framePNG() async throws -> Data {
        let reader = try #require(reader(in: window.contentView))
        let image = try await reader.takeSnapshot(configuration: nil)
        let data = try #require(image.tiffRepresentation)
        return try #require(NSBitmapImageRep(data: data)?.representation(using: .png, properties: [:]))
    }
}
