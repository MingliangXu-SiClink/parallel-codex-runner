import AppKit
import SwiftUI

enum MainWindowFrameStore {
    static let defaultsKey = "ParallelCodex.MainWindowFrame.v1"
    static let fallbackSize = CGSize(width: 1_040, height: 680)

    static var savedFrame: CGRect? {
        guard let descriptor = UserDefaults.standard.string(forKey: defaultsKey) else {
            return nil
        }
        let values = descriptor.split(whereSeparator: \.isWhitespace).compactMap {
            Double($0)
        }
        guard values.count >= 4,
              values[2].isFinite,
              values[3].isFinite,
              values[2] >= 920,
              values[3] >= 640 else {
            return nil
        }
        return CGRect(
            x: values[0],
            y: values[1],
            width: values[2],
            height: values[3]
        )
    }

    static var initialSize: CGSize {
        savedFrame?.size ?? fallbackSize
    }
}

struct ContentView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var convState: ConversationRunState
    @Environment(\.scenePhase) private var scenePhase
    @State private var workspacePendingRemoval: RemoteWorkspace?
    @State private var sidebarVisible = true
    @State private var restoreProjectSidebar = false
    @State private var conversationSearchRequestSequence = 0
    @StateObject private var windowPresentation = ConversationWindowPresentation()

    var body: some View {
        VStack(spacing: 0) {
            navigation
                .disabled(model.comparisonRequest != nil)
                .allowsHitTesting(!model.workbenchPresented)
                .accessibilityHidden(model.workbenchPresented)
                .overlay {
                    if let request = model.comparisonRequest {
                        AgentComparisonView(request: request, recommended: model.activeRun?.preferredResultAgent)
                            .id(request.id)
                            .background(ParallelCodexVisualStyle.canvas)
                            .ignoresSafeArea(.container, edges: .top)
                    }
                }
                .overlay {
                    if model.workbenchSettingsPresented {
                        VStack(spacing: 0) {
                            ConversationWindowDragRegion()
                                .frame(height: ConversationWindowChrome.headerHeight)
                                .background(ParallelCodexVisualStyle.statusBar)
                                .overlay(alignment: .bottom) {
                                    Rectangle().fill(ParallelCodexVisualStyle.separator).frame(height: 1)
                                }
                            WorkbenchOverlay()
                        }
                        .ignoresSafeArea(.container, edges: .top)
                    }
                }
            WorkbenchStatusBar()
        }
        .overlay(alignment: .bottomLeading) { StatusBarCodexUsage(model: model) }
        .ignoresSafeArea(.container, edges: .top)
        .allowsHitTesting(!model.workbenchDialogPresented)
        .accessibilityHidden(model.workbenchDialogPresented)
        .overlay {
            if model.workbenchDialogPresented { WorkbenchOverlay() }
        }
        .foregroundStyle(ParallelCodexVisualStyle.primaryText)
        .navigationTitle(windowTitle)
        .focusedSceneValue(\.sidebarVisibility, model.comparisonRequest == nil ? $sidebarVisible : nil)
        .onAppear {
            if model.resultsInspectorVisible, sidebarVisible {
                restoreProjectSidebar = true
                sidebarVisible = false
            }
        }
        .onChange(of: sidebarVisible) { visible in
            if !visible { conversationSearchRequestSequence = 0 }
            if visible, model.resultsInspectorVisible { model.resultsInspectorVisible = false }
        }
        .focusedSceneValue(
            \.conversationSidebarSearchActions,
            ConversationSidebarSearchActions(
                isEnabled: model.selectedWorkspace != nil && !model.workbenchPresented,
                open: openConversationSearch
            )
        )
        .frame(minWidth: 920, minHeight: 640)
        .task(id: model.daemonOnline ? model.chatGPTImportTarget?.id : nil) {
            if model.daemonOnline, let scope = model.chatGPTImportTarget {
                await model.loadChatGPTImports(scope)
            }
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            MacOSUpdateReadyBanner(updates: model.updateStore).environmentObject(model)
        }
        .task(id: "\(model.daemonOnline)|\(model.selectedMachineID ?? "")") {
            guard model.daemonOnline, model.selectedMachineID != nil,
                  !model.automaticMacOSUpdateCheckStarted, !AppLaunchMode.isUISmokeTest else { return }
            model.automaticMacOSUpdateCheckStarted = true
            await model.checkForMacOSUpdate(silent: true)
        }
        .background(WindowLiveResizeConfiguration(
            presentation: windowPresentation,
            onWindowAttached: {
                model.transcriptScrollMemory.resumeAfterViewTeardown()
            },
            onWindowWillClose: persistVisibleWindowState
        ).allowsHitTesting(false).accessibilityHidden(true))
        .overlay(alignment: .bottomTrailing) {
            WorkspaceFileProgressOverlay(review: model.reviewStore)
                .environmentObject(model)
        }
        .sheet(isPresented: $model.browserPresented, onDismiss: model.closeBrowser) {
            DirectoryBrowser(browser: model.browserStore)
                .environmentObject(model)
                .frame(minWidth: 760, minHeight: 520)
        }
        .sheet(isPresented: $model.pairingPresented) {
            RelayPairingView(pairing: model.pairingStore)
                .environmentObject(model)
                .frame(minWidth: 500, minHeight: 540)
        }
        .sheet(isPresented: $model.machinePairingPresented) {
            MachinePairingView(pairing: model.pairingStore)
                .environmentObject(model)
                .frame(minWidth: 540, minHeight: 410)
        }
        .onChange(of: model.comparisonRequest.map { model.isCurrentAnswerContext($0.context) }) {
            if $0 == false { model.comparisonRequest = nil }
        }
        .onChange(of: model.resultsInspectorVisible) { showing in
            if showing { restoreProjectSidebar = sidebarVisible; sidebarVisible = false }
            else if restoreProjectSidebar { sidebarVisible = true }
            if !showing { restoreProjectSidebar = false }
        }
        .confirmationDialog(
            model.appLanguage.text(
                "移除 \(workspacePendingRemoval?.name ?? "工作区")？",
                "Remove \(workspacePendingRemoval?.name ?? "Workspace")?"
            ),
            isPresented: Binding(
                get: { workspacePendingRemoval != nil },
                set: { if !$0 { workspacePendingRemoval = nil } }
            ),
            titleVisibility: .visible
        ) {
            if workspacePendingRemoval?.removalLooksActive != true {
                Button(
                    workspacePendingRemoval?.removalMayDiscardResults == true
                        ? model.appLanguage.text("丢弃结果并移除", "Discard Results and Remove")
                        : model.appLanguage.text("移除工作区", "Remove Workspace"),
                    role: .destructive
                ) {
                    guard let workspace = workspacePendingRemoval else { return }
                    workspacePendingRemoval = nil
                    Task {
                        await model.removeWorkspace(
                            workspace.workspaceId,
                            discardReviewableResults: workspace.removalMayDiscardResults
                        )
                    }
                }
            }
            Button(model.appLanguage.text("取消", "Cancel"), role: .cancel) {
                workspacePendingRemoval = nil
            }
        } message: {
            if workspacePendingRemoval?.removalLooksActive == true {
                Text(model.appLanguage.text(
                    "请先停止这个工作区正在运行的任务。",
                    "Stop this workspace's running task before removing it."
                ))
            } else if workspacePendingRemoval?.removalMayDiscardResults == true {
                Text(model.appLanguage.text(
                    "未采用的 Agent 结果及其副本会被丢弃，原工作区及其中的文件不会被删除。",
                    "Unaccepted Agent results and their retained copies will be discarded. "
                        + "The original workspace folder and its files will not be deleted."
                ))
            } else {
                Text(model.appLanguage.text(
                    "工作区文件夹及其中的文件不会被删除。",
                    "The workspace folder and its files will not be deleted."
                ))
            }
        }
        .confirmationDialog(
            model.appLanguage.text("继续运行？", "Continue with this run?"),
            isPresented: Binding(
                get: { convState.storageConfirmationMessage != nil
                    && convState.pendingPromptSubmission?.status != .awaitingConfirmation },
                // SwiftUI sets this binding to false before invoking a dialog
                // button. Cancelling here erased the pending prompt before the
                // Continue action could confirm it.
                set: { _ in }
            ),
            titleVisibility: .visible
        ) {
            Button(model.appLanguage.text("继续", "Continue")) {
                Task { await model.confirmStorageUsage() }
            }
            Button(model.appLanguage.text("取消", "Cancel"), role: .cancel) {
                model.cancelStorageUsage()
            }
        } message: {
            Text(convState.storageConfirmationMessage ?? "")
        }
        .task(id: scenePhase) {
            guard !AppLaunchMode.isUISmokeTest, scenePhase == .active else { return }
            await model.refreshVisibleContext()
            refreshWindowAfterInitialHydration()
            while !Task.isCancelled {
                do {
                    try await Task.sleep(for: visibleContextRefreshDelay)
                } catch {
                    return
                }
                await model.refreshVisibleContext()
            }
        }
    }

    private var navigation: some View {
        NavigationSplitColumns(showsSidebar: sidebarVisible,
                               coveredByOverlay: model.workbenchSettingsPresented || model.comparisonRequest != nil) {
            navigationPane(
                VStack(spacing: 0) {
                    Color.clear
                        .frame(height: ConversationWindowChrome.headerHeight)
                        .background(ConversationWindowDragRegion())
                    WorkspaceNavigationSidebar(
                        workspacePendingRemoval: $workspacePendingRemoval,
                        searchRequestSequence: conversationSearchRequestSequence
                    )
                }
                .background(ParallelCodexVisualStyle.sidebar)
                .background(SidebarSplitPersistence(
                    name: SidebarLayout.columnsAutosaveName,
                    isVertical: true
                ))
                .ignoresSafeArea(.container, edges: .top)
            )
        } content: {
            navigationPane(
                WorkspaceWorkbench(headerLeadingInset: sidebarVisible ? 0
                    : ConversationSidebarControl.leadingInset(isFullScreen: windowPresentation.isFullScreen) + 88)
                    .frame(minWidth: 540, maxWidth: .infinity, maxHeight: .infinity)
                    .ignoresSafeArea(.container, edges: .top)
            )
        }
        // Render the header once in the content view. A transparent NSToolbar
        // creates a second fullscreen surface that can cover this row in white.
        .ignoresSafeArea(.container, edges: .top)
        .overlay(alignment: .topLeading) {
            // One fixed control, rather than two buttons trading places while
            // their containing panes are still moving.
            if !model.workbenchSettingsPresented {
                sidebarControl.fixedSize(horizontal: true, vertical: false)
                    .ignoresSafeArea(.container, edges: .top)
            }
        }
    }

    private func navigationPane<Pane: View>(_ pane: Pane) -> some View {
        pane
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .clipped()
            .environmentObject(model)
            .environmentObject(model.convState)
            .environment(\.locale, model.appLanguage.locale)
            .environment(\.appLanguage, model.appLanguage)
            .environment(\.appTextSize, model.appTextSize)
            .environment(\.appAccentColor, model.appAccentColor)
            .environment(\.dynamicTypeSize, model.appTextSize.dynamicTypeSize)
            .preferredColorScheme(model.appColorMode.colorScheme)
            .tint(model.appAccentColor.color)
    }

    private var sidebarControl: some View {
        ConversationSidebarControl(
            isFullScreen: windowPresentation.isFullScreen,
            title: sidebarToggleTitle,
            toggle: { sidebarVisible.toggle() }
        )
    }

    private var visibleContextRefreshDelay: Duration {
        let needsFrequentRefresh = model.connectionLoading
            || !model.daemonOnline
            || model.machineSelectionInProgress
            || model.workspaceContextLoadingID != nil
            || model.remoteTurnTransitionInProgress
            || convState.isRunOperationInProgress
            || convState.pendingPromptSubmission != nil
            || model.activeRun?.isWorking == true
            || !convState.followUpQueue.isEmpty
            || model.workspaces.contains(where: \.removalLooksActive)
        if model.eventStreamConnected && model.client.currentTarget().isLocal
            && model.daemonOnline && !model.connectionLoading {
            return .seconds(needsFrequentRefresh ? 30 : 60)
        }
        return .seconds(needsFrequentRefresh ? 5 : 15)
    }

    private var windowTitle: String {
        let title = model.conversationSurfaceState?.title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let title, !title.isEmpty else {
            return model.selectedWorkspace?.name ?? AppIdentity.productName
        }
        if title == "Untitled conversation" {
            return model.appLanguage.text("未命名对话", "Untitled Conversation")
        }
        return title
    }

    private var sidebarToggleTitle: String {
        model.appLanguage.text(
            sidebarVisible ? "隐藏边栏" : "显示边栏",
            sidebarVisible ? "Hide Sidebar" : "Show Sidebar"
        )
    }

    private func openConversationSearch() {
        sidebarVisible = true
        conversationSearchRequestSequence &+= 1
    }

    private func persistVisibleWindowState() {
        NativeMultilineEditorCommitRegistry.shared.commitPendingText()
        model.flushPromptDraftPersistence()
        model.cacheVisibleRunViewState()
        // AppKit reports provisional scroll bounds while dismantling a closed
        // window. Flush the last live position first, then ignore those
        // teardown callbacks until the main window is created again.
        model.transcriptScrollMemory.suspendForViewTeardown()
        model.runViewStateStore.flushPendingWrites()
        model.desktopStateStore.flushPendingWrites()
    }

    private func refreshWindowAfterInitialHydration() {
        // Give SwiftUI one render pass to install the hydrated detail before
        // asking AppKit to redraw the split view. Without this final redraw,
        // macOS can retain the narrow clip used by the launch placeholder
        // until the next polling refresh.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) {
            guard let window = NSApp.keyWindow ?? NSApp.mainWindow,
                  let contentView = window.contentView else { return }
            contentView.needsLayout = true
            contentView.layoutSubtreeIfNeeded()
            contentView.needsDisplay = true
            contentView.displayIfNeeded()
            window.display()
        }
    }
}

private struct WindowLiveResizeConfiguration: NSViewRepresentable {
    let presentation: ConversationWindowPresentation
    let onWindowAttached: () -> Void
    let onWindowWillClose: () -> Void

    func makeNSView(context: Context) -> WindowConfigurationView {
        WindowConfigurationView(
            presentation: presentation,
            onWindowAttached: onWindowAttached,
            onWindowWillClose: onWindowWillClose
        )
    }

    func updateNSView(_ view: WindowConfigurationView, context: Context) {
        view.onWindowAttached = onWindowAttached
        view.onWindowWillClose = onWindowWillClose
        view.configureWindow()
    }
}

private final class WindowConfigurationView: NSView {
    let presentation: ConversationWindowPresentation
    var onWindowAttached: () -> Void
    var onWindowWillClose: () -> Void
    private var configuredWindowIdentifier: ObjectIdentifier?
    private var windowObservers: [NSObjectProtocol] = []
    private var pendingFrameSave: DispatchWorkItem?
    private var didNotifyWindowClose = false

    init(
        presentation: ConversationWindowPresentation,
        onWindowAttached: @escaping () -> Void,
        onWindowWillClose: @escaping () -> Void
    ) {
        self.presentation = presentation
        self.onWindowAttached = onWindowAttached
        self.onWindowWillClose = onWindowWillClose
        super.init(frame: .zero)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        configureWindow()
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        configureWindow()
    }

    override func viewWillMove(toWindow newWindow: NSWindow?) {
        if newWindow == nil, window != nil {
            presentation.attach(to: nil)
            notifyWindowWillCloseIfNeeded()
            tearDownFramePersistence()
            configuredWindowIdentifier = nil
        }
        super.viewWillMove(toWindow: newWindow)
    }

    func configureWindow() {
        guard let window else { return }
        presentation.attach(to: window)
        configureFramePersistenceIfNeeded(for: window)
        if !window.preservesContentDuringLiveResize {
            window.preservesContentDuringLiveResize = true
        }
        ConversationWindowChrome.configure(window, appearance: effectiveAppearance)
    }

    private func configureFramePersistenceIfNeeded(for window: NSWindow) {
        guard !AppLaunchMode.isUISmokeTest else { return }
        let identifier = ObjectIdentifier(window)
        guard configuredWindowIdentifier != identifier else { return }
        configuredWindowIdentifier = identifier
        didNotifyWindowClose = false

        tearDownFramePersistence()
        // The scene is created at the persisted size. Do not mutate the window
        // frame after SwiftUI has attached its split view: even an origin-only
        // frame update can leave the sidebar rendered with a stale narrow clip.
        installFramePersistenceObservers(for: window)
        scheduleFrameSave(for: window)
        onWindowAttached()
    }

    private func installFramePersistenceObservers(for window: NSWindow) {
        let center = NotificationCenter.default
        for name in [
            NSWindow.didMoveNotification,
            NSWindow.didResizeNotification,
            NSWindow.didChangeScreenNotification,
        ] {
            windowObservers.append(
                center.addObserver(
                    forName: name,
                    object: window,
                    queue: .main
                ) { [weak self, weak window] _ in
                    MainActor.assumeIsolated {
                        guard let self, let window else { return }
                        self.scheduleFrameSave(for: window)
                    }
                }
            )
        }
        windowObservers.append(
            center.addObserver(
                forName: NSWindow.willCloseNotification,
                object: window,
                queue: .main
            ) { [weak self, weak window] _ in
                MainActor.assumeIsolated {
                    guard let self, let window else { return }
                    self.notifyWindowWillCloseIfNeeded()
                    self.saveFrame(for: window)
                }
            }
        )
        windowObservers.append(
            center.addObserver(
                forName: NSApplication.willTerminateNotification,
                object: nil,
                queue: .main
            ) { [weak self, weak window] _ in
                MainActor.assumeIsolated {
                    guard let self, let window else { return }
                    self.saveFrame(for: window)
                }
            }
        )
    }

    private func notifyWindowWillCloseIfNeeded() {
        guard !didNotifyWindowClose else { return }
        didNotifyWindowClose = true
        onWindowWillClose()
    }

    private func scheduleFrameSave(for window: NSWindow) {
        pendingFrameSave?.cancel()
        let work = DispatchWorkItem { [weak self, weak window] in
            guard let self, let window else { return }
            self.saveFrame(for: window)
        }
        pendingFrameSave = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25, execute: work)
    }

    private func saveFrame(for window: NSWindow) {
        pendingFrameSave?.cancel()
        pendingFrameSave = nil
        UserDefaults.standard.set(
            window.frameDescriptor,
            forKey: MainWindowFrameStore.defaultsKey
        )
    }

    private func tearDownFramePersistence() {
        pendingFrameSave?.cancel()
        pendingFrameSave = nil
        windowObservers.forEach(NotificationCenter.default.removeObserver)
        windowObservers.removeAll()
    }
}

private struct MachinePairingView: View {
    @EnvironmentObject private var model: AppModel
    @ObservedObject var pairing: PairingStore
    @Environment(\.appTextSize) private var appTextSize
    private let pairingCommand = "pcrd pair-device"

    var body: some View {
        VStack(alignment: .leading, spacing: 20 * appTextSize.scale) {
            HStack(spacing: 14 * appTextSize.scale) {
                Image(systemName: "desktopcomputer.and.arrow.down")
                    .appScaledSystemFont(size: 30, weight: .semibold)
                    .foregroundStyle(model.appAccentColor.color)
                VStack(alignment: .leading, spacing: 4) {
                    Text(model.appLanguage.text("连接设备", "Connect a Computer"))
                        .appScaledTextStyle(.title2, weight: .semibold)
                    Text(model.appLanguage.text(
                        "请先在另一台设备上生成连接码，再粘贴到这里。",
                        "Generate a connection code on the other computer, then paste it here."
                    ))
                        .appScaledTextStyle(.callout)
                        .foregroundStyle(.secondary)
                }
            }

            VStack(alignment: .leading, spacing: 9 * appTextSize.scale) {
                Text(model.appLanguage.text(
                    "在另一台设备上打开终端并运行：",
                    "On the other computer, open Terminal and run:"
                ))
                    .appScaledTextStyle(.callout)
                    .foregroundStyle(.secondary)
                HStack(spacing: 10) {
                    Text(pairingCommand)
                        .appScaledTextStyle(.body, design: .monospaced)
                        .textSelection(.enabled)
                    Spacer()
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(pairingCommand, forType: .string)
                    } label: {
                        Image(systemName: "doc.on.doc")
                    }
                    .buttonStyle(.borderless)
                    .help(model.appLanguage.text("复制命令", "Copy command"))
                }
                .padding(.horizontal, 12)
                .frame(minHeight: 38 * appTextSize.scale)
                .background(.quaternary.opacity(0.42), in: RoundedRectangle(cornerRadius: 7))
                Text(model.appLanguage.text(
                    "终端会显示一段连接码。将完整连接码粘贴到下方即可。",
                    "Terminal will show a connection code. Paste the complete code below."
                ))
                    .appScaledTextStyle(.caption)
                    .foregroundStyle(.secondary)
            }

            TextEditor(text: $pairing.machinePairingCode)
                .appScaledTextStyle(.body, design: .monospaced)
                .frame(minHeight: 92 * appTextSize.scale)
                .padding(8)
                .background(.quaternary.opacity(0.45), in: RoundedRectangle(cornerRadius: 8))
                .overlay {
                    RoundedRectangle(cornerRadius: 8)
                        .stroke(.separator.opacity(0.55), lineWidth: 1)
                }

            if let error = pairing.machinePairingError {
                Label(error, systemImage: "exclamationmark.triangle.fill")
                    .foregroundStyle(.red)
                    .appScaledTextStyle(.callout)
            }

            Spacer()
            HStack {
                Spacer()
                Button(model.appLanguage.text("取消", "Cancel")) {
                    model.machinePairingPresented = false
                    pairing.machinePairingError = nil
                }
                Button(model.appLanguage.text("连接", "Connect")) {
                    Task { await model.connectMachine() }
                }
                .buttonStyle(.borderedProminent)
                .disabled(
                    pairing.machinePairingCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        || pairing.machinePairingInProgress
                )
            }
        }
        .appScaledTextStyle(.body)
        .controlSize(appTextSize.controlSize)
        .padding(24 * appTextSize.scale)
    }
}
