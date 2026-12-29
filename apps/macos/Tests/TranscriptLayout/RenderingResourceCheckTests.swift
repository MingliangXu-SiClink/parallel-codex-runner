import Foundation
import Testing
@testable import PCRRemoteMac

struct RenderingResourceCheckTests {
    @Test func aliasesCanReferToTheSameBundleButCannotEscapeIt() throws {
        let files = FileManager.default
        let root = files.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let resources = root.appendingPathComponent("Resources")
        try files.createDirectory(at: resources, withIntermediateDirectories: true)
        defer { try? files.removeItem(at: root) }
        let alias = root.appendingPathComponent("alias")
        try files.createSymbolicLink(at: alias, withDestinationURL: resources)
        let shell = resources.appendingPathComponent("preview.html")
        try Data("preview".utf8).write(to: shell)
        #expect(RenderingResourceCheck.contains(shell, in: alias))
        #expect(RenderingResourceCheck.contains(alias.appendingPathComponent("preview.html"), in: resources))

        let sibling = root.appendingPathComponent("Resources.backup")
        try Data("old".utf8).write(to: sibling)
        let link = resources.appendingPathComponent("outside")
        try files.createSymbolicLink(at: link, withDestinationURL: sibling)
        #expect(!RenderingResourceCheck.contains(sibling, in: resources))
        #expect(!RenderingResourceCheck.contains(link, in: alias))
        #expect(!RenderingResourceCheck.contains(resources, in: resources))
    }
}
