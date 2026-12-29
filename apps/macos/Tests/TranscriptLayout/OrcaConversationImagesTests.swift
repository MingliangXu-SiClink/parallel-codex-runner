import AppKit
import Testing
@testable import PCRRemoteMac

@MainActor struct OrcaConversationImagesTests {
    @Test func retiredGeneratedFilePathsMatchOnlyRecordsFromTheSourceImageDirectory() {
        let relative = "codex_home/generated_images/thread/exec-01.png"
        #expect(OrcaConversationImages.generatedImageID(in: relative) == "exec-01")
        #expect(OrcaConversationImages.generatedImageID(in: "file:///old/" + relative) == "exec-01")
        for ref in ["https://example.test/" + relative, "file://elsewhere/" + relative, "assets/exec-01.png", "generated_images/thread/file.txt"] {
            #expect(OrcaConversationImages.generatedImageID(in: ref) == nil)
        }
    }

    @Test func galleryStopsAtTextAndAtTheNextTurn() throws {
        func block(_ id: String, _ turn: String) -> TranscriptBlock {
            TranscriptBlock(id: id, kind: .output, text: "", image: .init(sourceID: id, data: Data([1])), turnID: turn)
        }
        let blocks = [block("a", "first"), block("b", "first"), block("c", "second"),
                      TranscriptBlock(id: "reply", kind: .output, text: "Reply"), block("d", "second")]
        let selected = try #require(OrcaConversationImages.gallery("b", in: blocks, language: .english))
        #expect(selected.index == 1 && selected.assets.count == 2)
        for id in ["c", "d"] {
            #expect(OrcaConversationImages.gallery(id, in: blocks, language: .english)?.assets.count == 1)
        }
        #expect(OrcaConversationImages.gallery("reply", in: blocks, language: .english) == nil)
    }

    @Test func inlineImageHandlesBelongToTheirOriginalRowAndContext() async throws {
        let store = OrcaConversationImages()
        let url = try #require(store.register(source: "./a.png", blockID: "a", context: "first"))
        let token = try #require(URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "token" }?.value)
        #expect(store.register(source: "./a.png", blockID: "a", context: "first") == url)
        let block = TranscriptBlock(id: "a", kind: .output, text: "![a](./a.png)")
        var loads = 0
        func load(_ src: String, _ block: TranscriptBlock) async throws -> OriginalImage {
            loads += 1
            #expect(src == "./a.png" && block.id == "a")
            return OriginalImage(data: Data([8]), type: .png, filename: "a.png")
        }
        for _ in 0..<2 { _ = try await store.image(token: token, block: block, load: load) }
        do {
            _ = try await store.image(token: token, block: block.replacingID("b"), load: load)
            Issue.record("A different message accepted the image handle")
        } catch {}
        store.clear()
        do {
            _ = try await store.image(token: token, block: block, load: load)
            Issue.record("A closed conversation accepted an image handle")
        } catch {}
        #expect(loads == 1)
    }
}
