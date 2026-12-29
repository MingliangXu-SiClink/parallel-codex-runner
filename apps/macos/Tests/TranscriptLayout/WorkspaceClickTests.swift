import AppKit
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

// scripts/test-macos-navigation.py owns the private home, seeded pcrd and socket.
// Exercise the same two WebKit surfaces that handle the user's physical click.
extension ResultInspectorTests {
    private struct Destination: Decodable {
        let workspaceID, runID: String
        let historyIDs, messages, answers: [String]
    }

    // The reader virtualizes off-screen rows. Walk the actual viewport after
    // the timed clicks, independently of model and most recent reply checks.
    private func inspectScroll(_ web: WKWebView, history: [String], answer: String) async throws {
        try await web.evaluateJavaScript("""
            (() => {
                const scroll = document.querySelector('[data-native-chat-scroll]')
                scroll.dispatchEvent(new WheelEvent('wheel', {deltaY: -400, bubbles: true}))
                scroll.scrollTop = 0
            })()
            """)
        let expected = history + [answer]
        var next = 0
        var lastProgress = ContinuousClock.now
        while next < expected.count {
            try await Task.sleep(for: .milliseconds(14))
            let result = try await web.callAsyncJavaScript("""
                const timeline = document.querySelector('[data-native-chat-window]')
                const scroll = timeline.closest('[data-native-chat-scroll]')
                const bounds = scroll.getBoundingClientRect()
                const visible = Array.from(timeline.querySelectorAll('[data-index]')).filter(row => {
                    const box = row.getBoundingClientRect()
                    return box.width > 0 && box.height > 0 &&
                        box.bottom > Math.max(0, bounds.top) && box.top < Math.min(innerHeight, bounds.bottom)
                })
                let text = visible.map(row => row.innerText).join(' ')
                let count = 0
                for (const value of expected) {
                    const index = text.indexOf(value)
                    if (index < 0) break
                    text = text.slice(index + value.length)
                    count++
                }
                if (count) scroll.scrollTop += scroll.clientHeight * 0.62
                else if (first) scroll.scrollTop = 0
                return count
                """, arguments: ["expected": Array(expected.dropFirst(next).prefix(32)), "first": next == 0],
                in: nil, contentWorld: .page)
            let count = try #require(result as? Int)
            if count > 0 {
                next += count
                lastProgress = .now
            } else {
                try #require(lastProgress.duration(to: .now) < .seconds(2), "Missing row \(next) · \(expected[next])")
            }
        }
        print("Scroll check \(history.count) plus answer: \(next)")
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["PCR_NAVIGATION_FIXTURE"] != nil))
    func isolatedWorkspaceAndAgentClicks() async throws {
        let root = URL(fileURLWithPath: try #require(ProcessInfo.processInfo.environment["PCR_NAVIGATION_FIXTURE"]))
        let support = try #require(FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first)
        let actualHome = support.deletingLastPathComponent().deletingLastPathComponent().resolvingSymlinksInPath()
        let expectedHome = root.appendingPathComponent("home").resolvingSymlinksInPath()
        try #require(actualHome.path == expectedHome.path)
        let verifyScroll = ProcessInfo.processInfo.environment["PCR_VERIFY_SCROLL"] == "1"
        let destinations = try JSONDecoder().decode([Destination].self,
            from: Data(contentsOf: root.appendingPathComponent("expected.json")))
        let client = PcrdClient(socketURL: root.appendingPathComponent("s"), tokenURL: root.appendingPathComponent("t"))
        let windowID = UUID()
        let model = AppModel(client: client, windowID: windowID,
            desktopStateStore: DesktopStateStore(windowID: windowID, directory: root.appendingPathComponent("states")),
            runViewStateStore: WorkspaceRunViewStateStore(diskCache:
                WorkspaceRunDiskCache(directory: root.appendingPathComponent("cache"))))
        let window = makeWindow()
        defer {
            window.close()
            model.stopWindowObservation()
            _ = model.desktopStateStore.flushPendingWrites()
            _ = model.runViewStateStore.flushPendingWrites(timeout: 3)
        }

        let listing: WorkspaceList = try await client.call("workspaces.list", body: EmptyBody())
        model.workspaces = listing.workspaces
        model.daemonOnline = true
        model.machines = [RelayMachine(deviceId: "local", kind: "machine", name: "Local fixture",
            publicKey: "fixture-key", status: "online", online: true, lastSeenAt: nil)]
        model.selectedMachineID = "local"
        model.nextMachineDirectoryRefresh = .distantFuture
        model.systemCapabilitiesByMachine[model.currentMachineContextID] =
            try await client.call("system.capabilities", body: EmptyBody())
        let host = NSHostingView(rootView: ContentView().environment(\.scenePhase, .inactive)
            .environmentObject(model).environmentObject(model.convState))
        window.setContentSize(NSSize(width: 1280, height: 860))
        window.contentView = host
        try await settle(host)
        let sidebar = try #require(descendants(host, of: WKWebView.self).first { $0.url == WorkbenchWebView.entry })
        try await waitForOrcaDOM(sidebar, "document.querySelectorAll('[data-project-title]').length === \(destinations.count)")
        var measurements: [[String: Any]] = []

        func reader() -> WKWebView? {
            descendants(host, of: WKWebView.self).first { $0.url == OrcaConversationView.entryURL }
        }

        func measure(_ destination: Destination, agent: Int? = nil) async throws {
            let kind = agent == nil ? "workspace" : "agent"
            let source = try #require(agent == nil ? sidebar : reader())
            let selector = agent.map { "[data-tab-id=\"\($0)\"]" }
                ?? "[data-project-title=\"\(destination.workspaceID)\"]"
            let historyInDOM = verifyScroll ? Array(destination.messages.suffix(2)) : destination.messages
            let start = ContinuousClock.now
            try await clickOrcaControl(selector, in: source, expectsFirstMouse: false)
            var rendered = false
            while start.duration(to: .now) < .seconds(5) {
                if model.selectedWorkspaceID == destination.workspaceID,
                   model.activeRun?.runId == destination.runID,
                   let selected = model.selectedAgent, agent == nil || selected == agent,
                   destination.answers.indices.contains(selected - 1),
                   model.resumeHistory.compactMap(\.id) == destination.historyIDs,
                   model.resumeHistory.map(\.text) == destination.messages,
                   let web = reader() {
                    let args: [String: Any] = ["selected": selected, "history": historyInDOM,
                        "answer": destination.answers[selected - 1]]
                    let result = try? await web.callAsyncJavaScript("""
                        const tab = document.querySelector('[role=tab][aria-selected=true]')
                        if (Number(tab?.dataset.tabId) !== selected) return false
                        const timeline = document.querySelector('[data-native-chat-window]')
                        if (!timeline) return false
                        let text = timeline.innerText
                        for (const value of history) {
                            const index = text.indexOf(value)
                            if (index < 0) return false
                            text = text.slice(index + value.length)
                        }
                        const viewport = timeline.closest('[data-native-chat-scroll]').getBoundingClientRect()
                        return text.includes(answer) && Array.from(timeline.querySelectorAll('p')).some(p => {
                            const box = p.getBoundingClientRect()
                            return p.innerText.includes(answer) && box.width > 0 && box.height > 0 &&
                                box.bottom > Math.max(viewport.top, 0) && box.top < Math.min(viewport.bottom, innerHeight)
                        })
                        """, arguments: args, in: nil, contentWorld: .page)
                    if result as? Bool == true { rendered = true; break }
                }
                try await Task.sleep(for: .milliseconds(8))
            }
            let elapsed = start.duration(to: .now)
            let ms = Double(elapsed.components.seconds) * 1_000 + Double(elapsed.components.attoseconds) / 1e15
            if !rendered {
                let text = try? await reader()?.evaluateJavaScript("document.body.innerText.slice(-650)") as? String
                print("Navigation mismatch: \(model.selectedWorkspaceID ?? "-"), \(model.activeRun?.runId ?? "-"), " +
                    "agent \(model.selectedAgent ?? 0), history \(model.resumeHistory.count), " +
                    "error \(model.errorMessage ?? "-"), text \(text ?? "-")")
            }
            try #require(rendered)
            #expect(elapsed < .seconds(1))
            #expect(!window.isVisible && !window.isKeyWindow)
            print("Local fixture \(kind) \(destination.workspaceID) / \(model.selectedAgent ?? 0) \(ms) ms")
            measurements.append(["kind": kind, "ms": ms, "history": model.resumeHistory.count])
        }

        for (position, destination) in (destinations + destinations).enumerated() {
            try await measure(destination)
            let first = try #require(model.selectedAgent)
            let count = destination.answers.count
            for offset in 1...count {
                let number = ((first - 1 + offset) % count) + 1
                try await measure(destination, agent: number)
            }
            if verifyScroll && position < destinations.count {
                let web = try #require(reader())
                try await inspectScroll(web, history: destination.messages, answer: destination.answers[first - 1])
            }
        }
        try JSONSerialization.data(withJSONObject: measurements, options: [.prettyPrinted, .sortedKeys])
            .write(to: root.appendingPathComponent("measurements.json"))
    }
}
