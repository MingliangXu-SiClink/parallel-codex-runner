import Foundation
import Network
import SwiftUI
import Testing
@testable import PCRRemoteMac

struct MarkdownImageActionsTests {
    @Test func preservesLinkedImagesAndRestrictsLoadsToExistingNetworkSchemes() {
        #expect(MarkdownDocumentBlock.isLinkedImageMarkdown("[![plot](figure.png)](results.md)"))
        #expect(!MarkdownDocumentBlock.isLinkedImageMarkdown("![plot](figure.png)"))
        let parsed = MarkdownDocumentBlock.parse("# Heading\n\n> Quoted note\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n\n```swift\nlet x = 1\n````\n\n![plot](https://x/a.png \"title\") and [results](report.md)")
        #expect(parsed.count == 5)
        if case .paragraph(let text) = parsed.last {
            #expect(text.contains("[results](report.md)"))
        } else {
            Issue.record("Expected line with trailing link after image to parse as a paragraph")
        }
        let deepQuote = String(repeating: "> ", count: 64) + "leaf"
        #expect(!MarkdownDocumentBlock.parse(deepQuote).isEmpty)
        for text in ["file:///tmp/figure.png", "figure.png", "data:image/gif;base64,AAAA"] {
            #expect(!MarkdownImageResource.supports(URL(string: text)!))
        }
        #expect(MarkdownImageResource.supports(URL(string: "https://example.com/figure.png")!))
    }

    @Test func keepsDownloadedGIFBytesForImageActions() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [GIFResponse.self]
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        let image = try await MarkdownImageResource.load(URL(string: "https://image.test/figure.gif")!, using: session)
        #expect(image.image.width == 1 && image.image.height == 1)
        let original = try image.asset.resolve()
        #expect(original.data == GIFResponse.bytes)
        #expect(original.filename == "figure.gif")
    }

    @Test @MainActor func bothLinkedAndUnlinkedBlocksRenderActionableThumbnails() async throws {
        _ = NSApplication.shared
        let loopback = NWParameters.tcp
        loopback.requiredInterfaceType = .loopback
        let server = try NWListener(using: loopback)
        server.newConnectionHandler = { connection in
            connection.start(queue: .global())
            connection.receive(minimumIncompleteLength: 1, maximumLength: 8192) { _, _, _, _ in
                let header = "HTTP/1.1 200 OK\r\nContent-Type: image/gif\r\nContent-Length: \(GIFResponse.bytes.count)\r\nConnection: close\r\n\r\n"
                connection.send(content: Data(header.utf8) + GIFResponse.bytes, completion: .contentProcessed { _ in connection.cancel() })
            }
        }
        server.start(queue: .global())
        defer { server.cancel() }
        for _ in 0..<100 where server.port?.rawValue ?? 0 == 0 { try await Task.sleep(for: .milliseconds(20)) }
        let port = try #require(server.port)
        let url = "http://127.0.0.1:\(port)/figure.gif"
        let destination = "https://results.example/figure"
        let markdown = MarkdownDocumentView(content: "![Unlinked sample](\(url))\n\n[![Linked sample](\(url))](\(destination))")
        let root = markdown.frame(width: 500, height: 300)
        let host = NSHostingView(rootView: root)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 500, height: 300),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        window.setFrameOrigin(NSPoint(x: -20_000, y: -20_000))
        defer { window.contentView = nil; window.close() }
        func imageAnchors(in view: NSView) -> [NSView] {
            let children = view.subviews.flatMap { imageAnchors(in: $0) }
            return view.identifier?.rawValue == "image.action-anchor" ? [view] + children : children
        }
        var images: [NSView] = []
        for _ in 0..<100 {
            window.displayIfNeeded()
            host.layoutSubtreeIfNeeded()
            images = imageAnchors(in: host)
            if images.count == 2 { break }
            try await Task.sleep(for: .milliseconds(20))
        }
        #expect(images.count == 2)
        #expect(images.allSatisfy { $0.window === window && !$0.bounds.isEmpty })
    }
}

private final class GIFResponse: URLProtocol {
    static let bytes = Data(base64Encoded: "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")!
    override class func canInit(with request: URLRequest) -> Bool { request.url?.host == "image.test" }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "image/gif"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Self.bytes)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
