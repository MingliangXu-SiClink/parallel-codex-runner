import AppKit
import ImageIO
import SwiftUI
import UniformTypeIdentifiers

struct ImageAsset: Sendable {
    private enum Source: Sendable { case data(Data), file(URL) }
    private let source: Source
    private let suggestedName: String

    init(data: Data, suggestedName: String) {
        source = .data(data)
        self.suggestedName = suggestedName
    }

    init(url: URL, suggestedName: String? = nil) {
        source = .file(url)
        self.suggestedName = suggestedName ?? url.lastPathComponent
    }

    func resolve() throws -> OriginalImage {
        let data: Data
        switch source {
        case .data(let bytes): data = bytes
        case .file(let url):
            guard url.isFileURL else { throw CocoaError(.fileReadUnsupportedScheme) }
            data = try Data(contentsOf: url)
        }

        let name = (suggestedName as NSString).lastPathComponent
            .components(separatedBy: CharacterSet.controlCharacters.union(CharacterSet(charactersIn: ":")))
            .joined(separator: "-")
        let ext = (name as NSString).pathExtension
        let namedType = UTType(filenameExtension: ext)
        let source = CGImageSourceCreateWithData(data as CFData, [kCGImageSourceShouldCache: false] as CFDictionary)
        let detected = source.flatMap(CGImageSourceGetType).flatMap { UTType($0 as String) }
        guard let type = detected ?? namedType, type.conforms(to: .image), !data.isEmpty else {
            throw CocoaError(.fileReadCorruptFile)
        }
        let stem = name.isEmpty || name == "." || name == ".." ? "Image" : name
        let filename = namedType == type ? stem :
            (stem as NSString).deletingPathExtension + "." + (type.preferredFilenameExtension ?? "img")
        return OriginalImage(data: data, type: type, filename: filename)
    }
}

struct OriginalImage: Sendable {
    let data: Data
    let type: UTType
    let filename: String

    func save(to url: URL) throws { try data.write(to: url, options: .atomic) }

    @MainActor func copy(to pasteboard: NSPasteboard) throws {
        let item = NSPasteboardItem()
        guard let image = NSImage(data: data) else { throw CocoaError(.fileReadCorruptFile) }
        let originalType = NSPasteboard.PasteboardType(type.identifier)
        item.setData(data, forType: originalType)
        if originalType != .tiff {
            item.setDataProvider(ImageTIFFProvider(image: image), forTypes: [.tiff])
        }
        pasteboard.clearContents()
        guard pasteboard.writeObjects([item]) else { throw CocoaError(.fileWriteUnknown) }
    }
}

// Most apps read the original format. Decode TIFF only for consumers that request it.
private final class ImageTIFFProvider: NSObject, NSPasteboardItemDataProvider {
    let image: NSImage
    init(image: NSImage) { self.image = image }

    func pasteboard(_ pasteboard: NSPasteboard?, item: NSPasteboardItem, provideDataForType type: NSPasteboard.PasteboardType) {
        if let data = image.tiffRepresentation { item.setData(data, forType: type) }
    }
}

@MainActor
enum ImageActions {
    private static let requests = NSMapTable<NSWindow, NSUUID>.weakToStrongObjects()
    private static let previews = NSMapTable<NSWindow, ImagePreviewOverlay>.weakToWeakObjects()

    static func open(_ asset: ImageAsset, language: AppLanguage, from window: NSWindow?) {
        open([asset], at: 0, language: language, from: window)
    }

    static func open(_ assets: [ImageAsset], at index: Int, language: AppLanguage, from window: NSWindow?,
                     whileCurrent: @escaping () -> Bool = { true }) {
        guard assets.indices.contains(index), let window, let content = window.contentView,
              let container = content.superview else { return }
        let asset = assets[index]
        let request = NSUUID()
        let wasVisible = window.isVisible
        requests.setObject(request, forKey: window)
        Task { [weak window, weak content, weak container] in
            do {
                let original = try await Task.detached(priority: .userInitiated) { try asset.resolve() }.value
                guard whileCurrent(), let window, requests.object(forKey: window) == request, let content, let container,
                      window.contentView === content, content.superview === container, !wasVisible || window.isVisible else { return }
                guard let image = NSImage(data: original.data), image.isValid else { throw CocoaError(.fileReadCorruptFile) }
                let overlay = previews.object(forKey: window) ?? ImagePreviewOverlay()
                previews.setObject(overlay, forKey: window)
                overlay.present(original, language: language, in: window, above: content,
                    index: index, count: assets.count) { [weak window] next in
                        open(assets, at: next, language: language, from: window, whileCurrent: whileCurrent)
                    }
            } catch {
                guard whileCurrent(), let window, requests.object(forKey: window) == request, !wasVisible || window.isVisible else { return }
                show(error, language: language, from: window)
            }
        }
    }

    static func close(in window: NSWindow) {
        requests.removeObject(forKey: window)
        previews.object(forKey: window)?.dismiss()
        previews.removeObject(forKey: window)
    }

    static func copy(_ asset: ImageAsset, language: AppLanguage, from window: NSWindow?) {
        withOriginal(asset, language: language, from: window) { try $0.copy(to: .general) }
    }

    static func save(_ asset: ImageAsset, language: AppLanguage, from window: NSWindow?) {
        withOriginal(asset, language: language, from: window) { save($0, language: language, from: window) }
    }

    static func menu(for asset: ImageAsset, language: AppLanguage, from window: NSWindow?) -> NSMenu {
        let menu = NSMenu()
        menu.addItem(ImageMenuItem(language.text("放大查看", "Enlarge Image")) { [weak window] in
            open(asset, language: language, from: window)
        })
        menu.addItem(.separator())
        menu.addItem(ImageMenuItem(language.text("复制图像", "Copy Image")) { [weak window] in
            copy(asset, language: language, from: window)
        })
        menu.addItem(ImageMenuItem(language.text("另存为图片…", "Save Image As…")) { [weak window] in
            save(asset, language: language, from: window)
        })
        return menu
    }

    private static func withOriginal(_ asset: ImageAsset, language: AppLanguage, from window: NSWindow?,
                                     perform: @escaping @MainActor (OriginalImage) throws -> Void) {
        Task {
            do {
                let original = try await Task.detached(priority: .userInitiated) { try asset.resolve() }.value
                try perform(original)
            } catch { show(error, language: language, from: window) }
        }
    }

    fileprivate static func save(_ image: OriginalImage, language: AppLanguage, from window: NSWindow?) {
        guard window?.attachedSheet == nil else { return }
        let panel = NSSavePanel()
        panel.title = language.text("另存为图片", "Save Image As")
        panel.nameFieldStringValue = image.filename
        panel.allowedContentTypes = [image.type]
        panel.canCreateDirectories = true
        let completion: (NSApplication.ModalResponse) -> Void = { response in
            guard response == .OK, let url = panel.url else { return }
            Task {
                do { try await Task.detached(priority: .userInitiated) { try image.save(to: url) }.value }
                catch { show(error, language: language, from: window) }
            }
        }
        if let window { panel.beginSheetModal(for: window, completionHandler: completion) }
        else { panel.begin(completionHandler: completion) }
    }

    fileprivate static func show(_ error: Error, language: AppLanguage, from window: NSWindow?) {
        let alert = NSAlert()
        alert.messageText = language.text("无法完成图像操作", "Image action could not be completed")
        alert.informativeText = language.userMessage(for: error)
        if let window { alert.beginSheetModal(for: window) }
        else { alert.runModal() }
    }
}

private final class ImageMenuItem: NSMenuItem {
    private let handler: () -> Void
    init(_ title: String, handler: @escaping () -> Void) {
        self.handler = handler
        super.init(title: title, action: #selector(runAction), keyEquivalent: "")
        target = self
    }
    required init(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    @objc private func runAction() { handler() }
}

struct ImageActionThumbnail<Content: View>: View {
    @Environment(\.appLanguage) private var language
    @State private var anchor = ImageWindowAnchor()
    let asset: ImageAsset
    let label: String
    var opensOnClick = true
    @ViewBuilder var content: () -> Content

    var body: some View {
        Group {
            if opensOnClick {
                Button(action: open) { content() }
                    .buttonStyle(.plain)
                    .accessibilityLabel(label)
                    .help(language.text("单击放大图像", "Click to enlarge image"))
            } else {
                content()
            }
        }
        .background(ImageAnchorView(anchor: anchor).allowsHitTesting(false).accessibilityHidden(true))
        .contextMenu {
            Button(language.text("放大查看", "Enlarge Image"), action: open)
            Divider()
            Button(language.text("复制图像", "Copy Image")) {
                ImageActions.copy(asset, language: language, from: anchor.window)
            }
            Button(language.text("另存为图片…", "Save Image As…")) {
                ImageActions.save(asset, language: language, from: anchor.window)
            }
        }
    }

    private func open() { ImageActions.open(asset, language: language, from: anchor.window) }
}

@MainActor private final class ImageWindowAnchor { weak var window: NSWindow? }

private struct ImageAnchorView: NSViewRepresentable {
    let anchor: ImageWindowAnchor
    final class View: NSView {
        var anchor: ImageWindowAnchor?
        override func viewDidMoveToWindow() { super.viewDidMoveToWindow(); anchor?.window = window }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
    }
    func makeNSView(context: Context) -> View {
        let view = View()
        view.identifier = .init("image.action-anchor")
        view.anchor = anchor
        return view
    }
    func updateNSView(_ view: View, context: Context) { view.anchor = anchor; anchor.window = view.window }
}

private final class ImagePreviewOverlay: NSView {
    private weak var previousResponder: NSResponder?
    private weak var underlyingContent: NSView?
    private var previouslyHidden = false
    private var monitor: Any?
    private var copyImage: (() -> Void)?
    private var saveImage: (() -> Void)?
    private var media: OrcaImageViewer?
    override var acceptsFirstResponder: Bool { true }

    func present(_ original: OriginalImage, language: AppLanguage, in owner: NSWindow, above content: NSView,
                 index: Int, count: Int, navigate: @escaping (Int) -> Void) {
        guard let container = content.superview, let guide = owner.contentLayoutGuide as? NSLayoutGuide else { return }
        if superview == nil {
            identifier = .init("image.preview")
            previousResponder = owner.firstResponder
            underlyingContent = content
            previouslyHidden = content.isAccessibilityHidden()
            // SwiftUI owns the root view's hit testing. Place this surface directly above it.
            translatesAutoresizingMaskIntoConstraints = false
            container.addSubview(self, positioned: .above, relativeTo: content)
            NSLayoutConstraint.activate([
                leadingAnchor.constraint(equalTo: guide.leadingAnchor), trailingAnchor.constraint(equalTo: guide.trailingAnchor),
                topAnchor.constraint(equalTo: guide.topAnchor), bottomAnchor.constraint(equalTo: guide.bottomAnchor)
            ])
            content.setAccessibilityHidden(true)
            NotificationCenter.default.addObserver(self, selector: #selector(hostWillClose), name: NSWindow.willCloseNotification, object: owner)
            monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
                let consumed = MainActor.assumeIsolated { self?.handle(event) ?? false }
                return consumed ? nil : event
            }
        }
        copyImage = { [weak owner] in
            do { try original.copy(to: .general) }
            catch { ImageActions.show(error, language: language, from: owner) }
        }
        saveImage = { [weak owner] in ImageActions.save(original, language: language, from: owner) }
        if let resources = OrcaConversationResources.directory {
            let renderer = media ?? OrcaImageViewer(resources: resources)
            if media == nil {
                media = renderer
                let web = renderer.makeView(frame: bounds)
                web.autoresizingMask = [.width, .height]
                addSubview(web)
            }
            renderer.perform = { [weak self, weak owner] action in
                guard let self, let owner else { return }
                switch action {
                case "close": ImageActions.close(in: owner)
                case "previous": navigate(index - 1)
                case "next": navigate(index + 1)
                case "save": self.saveImage?()
                case "menu":
                    let asset = ImageAsset(data: original.data, suggestedName: original.filename)
                    let menu = ImageActions.menu(for: asset, language: language, from: owner)
                    menu.popUp(positioning: nil, at: self.convert(owner.mouseLocationOutsideOfEventStream, from: nil), in: self)
                default: break
                }
            }
            renderer.failed = { [weak self, weak owner] in
                guard self != nil, let owner else { return }
                ImageActions.close(in: owner)
                ImageActions.show(URLError(.cannotDecodeContentData), language: language, from: owner)
            }
            let dark = owner.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            renderer.show(original, language: language, dark: dark, index: index, count: count)
            container.layoutSubtreeIfNeeded()
            if let web = renderer.webView { owner.makeFirstResponder(web) }
            NSAccessibility.post(element: self, notification: .layoutChanged)
        } else {
            ImageActions.close(in: owner)
            ImageActions.show(CocoaError(.fileNoSuchFile), language: language, from: owner)
        }
    }

    private func handle(_ event: NSEvent) -> Bool {
        guard let window, event.window === window, window.attachedSheet == nil else { return false }
        if event.keyCode == 53 { ImageActions.close(in: window); return true }
        let modifiers = event.modifierFlags.intersection([.command, .option, .control, .shift])
        if let media, modifiers == .command || modifiers == [.command, .shift] {
            switch event.charactersIgnoringModifiers {
            case "=", "+": media.zoom("in"); return true
            case "-": media.zoom("out"); return true
            case "0": media.zoom("reset"); return true
            default: break
            }
        }
        if event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command {
            switch event.charactersIgnoringModifiers?.lowercased() {
            case "c": copyImage?(); return true
            case "s": saveImage?(); return true
            case "w": ImageActions.close(in: window); return true
            default: break
            }
        }
        return false
    }

    @objc private func hostWillClose() { if let window { ImageActions.close(in: window) } }

    func dismiss() {
        if let monitor { NSEvent.removeMonitor(monitor); self.monitor = nil }
        NotificationCenter.default.removeObserver(self)
        let owner = window
        let focus = owner?.firstResponder as? NSView
        let restoreFocus = focus === self || focus?.isDescendant(of: self) == true
        media?.detach()
        media = nil
        underlyingContent?.setAccessibilityHidden(previouslyHidden)
        removeFromSuperview()
        if restoreFocus, let owner, let previous = previousResponder as? NSView, previous.window === owner {
            owner.makeFirstResponder(previous)
        }
        if let owner { NSAccessibility.post(element: owner, notification: .layoutChanged) }
    }
}
