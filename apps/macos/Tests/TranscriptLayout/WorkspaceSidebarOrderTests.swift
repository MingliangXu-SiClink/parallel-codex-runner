import AppKit
import SwiftUI
import Testing
import WebKit
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct WorkspaceSidebarOrderTests {
    @Test func manualOrderSurvivesRefreshAndRestartWithoutChangingSourceOrder() throws {
        let available = ["a", "b", "c"]
        var order = WorkspaceSidebarOrder()
        #expect(order.orderedIDs(available, machine: "mac") == available)
        order.move("c", relativeTo: "a", after: false, available: available, machine: "mac")

        let suite = "WorkspaceSidebarOrderTests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(order.data, forKey: WorkspaceSidebarOrder.defaultsKey)
        let reopened = WorkspaceSidebarOrder(data: try #require(defaults.data(forKey: WorkspaceSidebarOrder.defaultsKey)))
        #expect(reopened.orderedIDs(["b", "a", "c"], machine: "mac") == ["c", "a", "b"])
        #expect(reopened.orderedIDs(["new", "b", "a", "c"], machine: "mac") == ["c", "a", "b", "new"])
        #expect(reopened.orderedIDs(["a", "b"], machine: "mac") == ["a", "b"])
        #expect(reopened.orderedIDs(available, machine: "mac") == ["c", "a", "b"])
        #expect(available == ["a", "b", "c"])
    }

    @Test func computersHaveIndependentOrderAndUseIDsRatherThanNames() {
        var order = WorkspaceSidebarOrder()
        order.move("c", relativeTo: "a", after: false, available: ["a", "b", "c"], machine: "one")
        order.move("a", relativeTo: "b", after: true, available: ["a", "b", "c"], machine: "two")
        #expect(order.orderedIDs(["a", "b", "c"], machine: "one") == ["c", "a", "b"])
        #expect(order.orderedIDs(["a", "b", "c"], machine: "two") == ["b", "a", "c"])
        #expect(order.orderedIDs(["b", "c", "a"], machine: "new") == ["b", "c", "a"])
    }

    @Test func newlySeenWorkspacesKeepTheirPlaceAndTemporaryAbsenceDoesNotDeletePreference() {
        var order = WorkspaceSidebarOrder()
        order.includeNewWorkspaces(["a", "b"], machine: "mac")
        #expect(order == WorkspaceSidebarOrder(), "Do not freeze the default before a manual move")
        order.move("b", relativeTo: "a", after: false, available: ["a", "b"], machine: "mac")
        order.includeNewWorkspaces(["new1", "a", "new2", "b"], machine: "mac")
        order.includeNewWorkspaces(["new2", "b", "new1", "a"], machine: "mac")
        #expect(order.orderedIDs(["new2", "b", "new1", "a"], machine: "mac") == ["b", "a", "new1", "new2"])
        order.move("new2", relativeTo: "new1", after: false, available: ["new1", "new2"], machine: "mac")
        #expect(order.orderedIDs(["a", "b", "new1", "new2"], machine: "mac") == ["b", "a", "new2", "new1"])
    }

    @Test(arguments: [
        ("a", "c", true, ["b", "c", "a"]),
        ("a", "c", false, ["b", "a", "c"]),
        ("c", "a", true, ["a", "c", "b"]),
        ("c", "a", false, ["c", "a", "b"]),
        ("a", "b", false, ["a", "b", "c"]),
        ("b", "b", true, ["a", "b", "c"]),
        ("removed", "b", true, ["a", "b", "c"]),
    ])
    func movingBeforeAndAfterUsesTheActualDropPosition(example: (String, String, Bool, [String])) {
        var order = WorkspaceSidebarOrder()
        order.move(example.0, relativeTo: example.1, after: example.2,
                   available: ["a", "b", "c"], machine: "mac")
        #expect(order.orderedIDs(["a", "b", "c"], machine: "mac") == example.3)
    }

    @Test func invalidSavedPreferenceDoesNotHideWorkspaces() {
        let order = WorkspaceSidebarOrder(data: Data("not json".utf8))
        #expect(order.orderedIDs(["a", "b"], machine: "mac") == ["a", "b"])
    }

    @Test(arguments: [280.0, 380.0], [false, true])
    func orcaSidebarRendersReorderedRowsWithoutChangingSelectionOrDraft(width: Double, dark: Bool) async throws {
        _ = NSApplication.shared
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "WorkspaceSidebarRender.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        let id = UUID()
        let model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("missing.sock"),
            tokenURL: directory.appendingPathComponent("missing-token")), windowID: id,
            desktopStateStore: DesktopStateStore(windowID: id, directory: directory))
        defer {
            model.stopWindowObservation()
            _ = model.desktopStateStore.flushPendingWrites()
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: directory)
        }
        let names = ["小鼠实验设计", "hermes-webui", "TunLSCI 重投", "临策算法竞赛",
                     "记忆状态跨个体跨天解码", "高保真脑电数据压缩", "基于人类硬膜外脑电的运动解码"]
        model.workspaces = try names.enumerated().map { index, name in
            try JSONDecoder().decode(RemoteWorkspace.self, from: JSONSerialization.data(withJSONObject: [
                "workspaceId": "w\(index)", "name": name, "path": "/fixture/\(index)",
                "lastRunId": "", "lastResumeSessionId": "", "selected": index == 4,
                "available": true, "readable": true, "writable": true
            ]))
        }
        model.selectedWorkspaceID = "w4"
        model.workspaceConversations = [.init(id: "fixture-chat", title: "Fixture chat", runs: [], resumeSession: nil)]
        model.prompt = "Unsent draft"
        var order = WorkspaceSidebarOrder()
        order.move("w4", relativeTo: "w0", after: false,
                   available: model.workspaces.map(\.workspaceId), machine: model.currentMachineContextID)
        defaults.set(order.data, forKey: WorkspaceSidebarOrder.defaultsKey)
        let root = WorkspaceNavigationSidebar(workspacePendingRemoval: .constant(nil), searchRequestSequence: 0)
            .environmentObject(model).environmentObject(model.convState).defaultAppStorage(defaults)
            .environment(\.appLanguage, .chinese).environment(\.colorScheme, dark ? .dark : .light)
            .transaction { $0.disablesAnimations = true }
            .frame(width: width, height: 650)
        let host = NSHostingView(rootView: root)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: 650),
            styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        window.contentView = host
        defer { window.close() }
        host.layoutSubtreeIfNeeded()
        func findWeb(_ view: NSView) -> WKWebView? {
            if let web = view as? WKWebView { return web }
            return view.subviews.lazy.compactMap(findWeb).first
        }
        let web = try #require(findWeb(host))
        try await waitForOrcaDOM(web, "document.querySelector('[data-project]') !== null")
        let ids = order.orderedIDs(model.workspaces.map(\.workspaceId), machine: model.currentMachineContextID)
        // Exercise Radix menus in an offscreen native window, including the
        // destructive entry and its confirmation route, without touching any user chat.
        let menus = [
            ("[data-project='w4'] button[aria-haspopup=menu]", "移除工作区"),
            ("[data-worktree-card-surface] button[aria-haspopup=menu]", "重命名")
        ]
        for (selector, label) in menus {
            _ = try await web.evaluateJavaScript("""
                (() => {const button = document.querySelector("\(selector)")
                button.focus()
                button.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true, cancelable:true}))
                })()
                """)
            try await waitForOrcaDOM(web, "Array.from(document.querySelectorAll('[role=menuitem]')).some(el => el.textContent.includes('\(label)'))")
            _ = try await web.evaluateJavaScript("document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}))")
            try await waitForOrcaDOM(web, "document.querySelector('[role=menu]') === null")
        }
        // Browsing a second folder can fail independently of the visible conversation.
        _ = try await web.evaluateJavaScript("document.querySelector('[data-project=w3] button[aria-expanded=false]').click()")
        try await waitForOrcaDOM(web, "document.body.innerText.includes('读取失败')")
        #expect(model.selectedWorkspaceID == "w4")
        #expect(model.prompt == "Unsent draft")
        _ = try await web.evaluateJavaScript("""
            const title = document.querySelector('[data-chat] [data-worktree-title-inline-rename]')
            title.dispatchEvent(new MouseEvent('dblclick',{bubbles:true}))
            """)
        try await waitForOrcaDOM(web, "document.querySelector('[data-chat] input') !== null")
        _ = try await web.evaluateJavaScript("document.querySelector('[data-chat] input').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
        try await waitForOrcaDOM(web, "document.querySelector('[data-chat] input') === null")
        #expect(model.prompt == "Unsent draft")
        let readOrder = "Array.from(document.querySelectorAll('[data-project]'), row => row.dataset.project)"
        #expect(try await web.evaluateJavaScript(readOrder) as? [String] == ids)
        _ = try await web.evaluateJavaScript("""
            (() => {
                const row = document.querySelector('[data-project="w6"]')
                const target = document.querySelector('[data-project="w0"]')
                const dataTransfer = new DataTransfer()
                row.dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer }))
                target.dispatchEvent(new DragEvent('dragover', { bubbles: true, dataTransfer, clientY: 0 }))
                row.dispatchEvent(new DragEvent('dragend', { bubbles: true, dataTransfer }))
            })()
            """)
        #expect(try await web.evaluateJavaScript(readOrder) as? [String] == ids)
        #expect(defaults.data(forKey: WorkspaceSidebarOrder.defaultsKey) == order.data)
        _ = try await web.evaluateJavaScript("""
            (() => {
                const row = document.querySelector('[data-project="w6"]')
                const target = document.querySelector('[data-project="w0"]')
                const dataTransfer = new DataTransfer()
                row.dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer }))
                target.dispatchEvent(new DragEvent('drop', { bubbles: true, dataTransfer, clientY: 0 }))
                row.dispatchEvent(new DragEvent('dragend', { bubbles: true, dataTransfer }))
            })()
            """)
        try await waitForOrcaDOM(web, "document.querySelectorAll('[data-project]')[1].dataset.project === 'w6'")
        var moved = order
        moved.move("w6", relativeTo: "w0", after: false, available: ids, machine: model.currentMachineContextID)
        #expect(try await web.evaluateJavaScript(readOrder) as? [String] == moved.orderedIDs(ids, machine: model.currentMachineContextID))
        #expect(model.selectedWorkspaceID == "w4")
        #expect(model.prompt == "Unsent draft")
        #expect(model.workspaces.map(\.workspaceId) == (0..<names.count).map { "w\($0)" })
        #expect(!window.isVisible)
    }
}
