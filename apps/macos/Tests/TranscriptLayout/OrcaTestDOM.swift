import WebKit
import Testing

@MainActor
func waitForOrcaDOM(_ web: WKWebView, _ expression: String, sourceLocation: SourceLocation = #_sourceLocation) async throws {
    let end = ContinuousClock.now + .seconds(8)
    while ContinuousClock.now < end {
        if (try? await web.evaluateJavaScript(expression)) as? Bool == true { return }
        try await Task.sleep(for: .milliseconds(25))
    }
    Issue.record("Orca did not render the expected element: \(expression)", sourceLocation: sourceLocation)
}

@MainActor
func clickOrcaControl(_ selector: String, in web: WKWebView, expectsFirstMouse: Bool = true,
                      dragBy offset: CGFloat = 0, beforeMouseUp: (() async throws -> Void)? = nil) async throws {
    let window = try #require(web.window)
    let host = try #require(window.contentView)
    let center = try #require(try await web.callAsyncJavaScript("""
        const control = document.querySelector(selector)
        const rect = control.getBoundingClientRect()
        const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2
        if (document.elementFromPoint(x, y)?.closest(selector) !== control) return []
        return [x, y]
        """, arguments: ["selector": selector], in: nil, contentWorld: .page) as? [CGFloat])
    try #require(center.count == 2)
    let local = NSPoint(x: center[0], y: web.isFlipped ? center[1] : web.bounds.height - center[1])
    let point = web.convert(local, to: host.superview)
    let hit = try #require(host.hitTest(point))
    #expect(hit === web || hit.isDescendant(of: web),
            "The native view receiving the click was \(type(of: hit)).")
    func event(_ type: NSEvent.EventType) throws -> NSEvent {
        let position = NSPoint(x: local.x + (type == .leftMouseDown ? 0 : offset), y: local.y)
        return try #require(NSEvent.mouseEvent(with: type, location: web.convert(position, to: nil),
            modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
            windowNumber: window.windowNumber, context: nil, eventNumber: 1, clickCount: 1,
            pressure: type == .leftMouseUp ? 0 : 1))
    }
    let down = try event(.leftMouseDown)
    if expectsFirstMouse { #expect(hit.acceptsFirstMouse(for: down)) }
    hit.mouseDown(with: down)
    if offset != 0 {
        hit.mouseDragged(with: try event(.leftMouseDragged))
        try await beforeMouseUp?()
    }
    hit.mouseUp(with: try event(.leftMouseUp))
}

@MainActor
func selectComposerText(in web: WKWebView, window: NSWindow, length: Int) async throws -> String {
    let selector = "[data-composer-field] [contenteditable=true]"
    try await waitForOrcaDOM(web, "document.querySelector('\(selector)')?.textContent.length >= 9")
    #expect(window.makeFirstResponder(web))
    let selected = try await web.evaluateJavaScript("""
        (() => {
        const input = document.querySelector('\(selector)')
        input.focus()
        const editor = input.editor
        // Match the editor's setSelectionRange, which updates the document
        // selection as well as the DOM in a background test window.
        editor.commands.setTextSelection({from: 6, to: 6 + \(length)})
        const {from, to} = editor.state.selection
        return editor.state.doc.textBetween(from, to)
        })()
        """) as? String
    let text = try #require(selected)
    #expect(text.count == length)
    return text
}

@MainActor
func expectComposerSelection(_ expected: String, web: WKWebView, window: NSWindow) async throws {
    let focus = window.firstResponder as? NSView
    #expect(focus === web || focus?.isDescendant(of: web) == true)
    let selected = try await web.evaluateJavaScript("""
        (() => {
          const editor = document.querySelector('[data-composer-field] [contenteditable=true]').editor
          const {from,to} = editor.state.selection
          return editor.state.doc.textBetween(from,to)
        })()
        """) as? String
    #expect(selected == expected)
}
