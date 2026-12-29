import AppKit
import Testing
import WebKit
import UniformTypeIdentifiers
@testable import PCRRemoteMac

@Suite @MainActor
struct ImageActionsTests {
    private final class OverlayReference {
        weak var view: NSView?
        init(_ view: NSView?) { self.view = view }
    }

    @Test func openingAndSwitchingImagesUsesTheExistingWindowAndRestoresTheConversation() async throws {
        let app = NSApplication.shared
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 780, height: 510),
                              styleMask: [.titled, .resizable], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { ImageActions.close(in: window); window.close() }
        let content = try #require(window.contentView)
        let draft = NSTextView(frame: NSRect(x: 10, y: 10, width: 360, height: 80))
        draft.string = "A draft under the image"
        content.addSubview(draft)
        #expect(window.makeFirstResponder(draft))
        let selection = NSRange(location: 2, length: 5)
        draft.setSelectedRange(selection)
        let number = window.windowNumber
        let frame = window.frame
        let initialWindows = Set(app.windows.map(ObjectIdentifier.init))

        func descendants(_ root: NSView) -> [NSView] {
            [root] + root.subviews.flatMap(descendants)
        }
        func overlays() -> [NSView] {
            descendants(content.superview ?? content).filter { $0.identifier?.rawValue == "image.preview" ||
                $0.accessibilityIdentifier() == "image.preview" }
        }
        func openImage(width: Int, height: Int) async throws {
            let bitmap = try #require(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height,
                bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                bytesPerRow: 0, bitsPerPixel: 0))
            let png = try #require(bitmap.representation(using: .png, properties: [:]))
            let asset = ImageAsset(data: png, suggestedName: "image-\(width).png")
            ImageActions.open(asset, language: .english, from: window)
            let deadline = ContinuousClock.now + .seconds(5)
            while overlays().first == nil, ContinuousClock.now < deadline {
                content.superview?.layoutSubtreeIfNeeded()
                try await Task.sleep(for: .milliseconds(20))
            }
            let overlayView = try #require(overlays().first)
            let web = try #require(descendants(overlayView).compactMap { $0 as? WKWebView }.first)
            try await waitForOrcaDOM(web, "Array.from(document.images).some(img => img.naturalWidth === \(width) && img.naturalHeight === \(height))")
            let visibleOverlays = overlays()
            #expect(visibleOverlays.count == 1)
            let overlay = try #require(visibleOverlays.first)
            #expect(overlay.window === window)
            #expect(overlay.convert(overlay.bounds, to: nil) == window.contentLayoutRect)
            #expect(window.windowNumber == number)
            #expect(window.frame == frame)
            #expect(window.contentView === content)
            let newWindows = app.windows.filter { !initialWindows.contains(ObjectIdentifier($0)) }
            #expect(!newWindows.contains { $0.isVisible || $0.identifier?.rawValue == "image.preview" })
        }

        try await openImage(width: 31, height: 23)
        let firstOverlay = OverlayReference(overlays().first)
        try await openImage(width: 41, height: 29)
        let lastOverlay = OverlayReference(overlays().first)
        ImageActions.close(in: window)
        #expect(overlays().isEmpty)
        #expect(window.contentView === content)
        #expect(window.frame == frame)
        #expect(window.firstResponder === draft)
        #expect(draft.string == "A draft under the image")
        #expect(draft.selectedRange() == selection)
        for _ in 0..<200 {
            if firstOverlay.view == nil && lastOverlay.view == nil { break }
            try await Task.sleep(for: .milliseconds(10))
        }
        #expect(firstOverlay.view == nil)
        #expect(lastOverlay.view == nil)
    }

    @Test func generatedAndFileImagesKeepOriginalBytesAndNameAcrossCopyAndSave() throws {
        let bitmap = try #require(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 19, pixelsHigh: 7,
            bitsPerSample: 8, samplesPerPixel: 3, hasAlpha: false, isPlanar: false, colorSpaceName: .deviceRGB,
            bytesPerRow: 0, bitsPerPixel: 0))
        bitmap.setColor(.systemRed, atX: 7, y: 3)
        let bytes = try #require(bitmap.representation(using: .jpeg, properties: [:]))
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }

        let generated = try ImageAsset(data: bytes, suggestedName: "生成的图片").resolve()
        #expect((generated.filename as NSString).pathExtension == UTType.jpeg.preferredFilenameExtension)
        let cacheURL = folder.appendingPathComponent("version-test.jpg")
        try bytes.write(to: cacheURL)
        let cached = try ImageAsset(url: cacheURL, suggestedName: "图片/测试.jpeg").resolve()
        #expect(cached.filename == "测试.jpeg")
        try FileManager.default.removeItem(at: cacheURL)
        for original in [cached, generated] {
            let board = NSPasteboard.withUniqueName()
            defer { board.releaseGlobally() }
            try original.copy(to: board)
            #expect(board.data(forType: .init(UTType.jpeg.identifier)) == bytes)
            let tiff = try #require(board.data(forType: .tiff))
            let pixels = try #require(NSBitmapImageRep(data: tiff))
            #expect(pixels.pixelsWide == 19)
            #expect(pixels.pixelsHigh == 7)
            let destination = folder.appendingPathComponent(original.filename)
            try original.save(to: destination)
            #expect(try Data(contentsOf: destination) == bytes)
        }
    }

    @Test func anUnrecognisedPayloadCannotClearTheClipboard() throws {
        let board = NSPasteboard.withUniqueName()
        defer { board.releaseGlobally() }
        board.setString("retain", forType: .string)
        #expect(throws: (any Error).self) {
            let original = try ImageAsset(data: Data("broken".utf8), suggestedName: "image.png").resolve()
            try original.copy(to: board)
        }
        #expect(board.string(forType: .string) == "retain")
    }
}
