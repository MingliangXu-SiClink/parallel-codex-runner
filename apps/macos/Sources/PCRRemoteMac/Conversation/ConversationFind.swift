import Foundation
import SwiftUI

struct ConversationFindMatch: Equatable, Sendable {
    let itemID: String
    let occurrence: Int
}

struct ConversationFindActions {
    let isEnabled: Bool
    let open: () -> Void
    let next: () -> Void
    let previous: () -> Void
}

struct ConversationSidebarSearchActions {
    let isEnabled: Bool
    let open: () -> Void
}

enum ConversationFindCommand: Equatable, Sendable {
    case open
    case next
    case previous
}

struct ConversationFindCommandRequest: Equatable, Sendable {
    let sequence: Int
    let command: ConversationFindCommand

    static let idle = ConversationFindCommandRequest(
        sequence: 0,
        command: .open
    )

    func advanced(to command: ConversationFindCommand) -> ConversationFindCommandRequest {
        ConversationFindCommandRequest(
            sequence: sequence + 1,
            command: command
        )
    }
}

private struct ConversationFindActionsKey: FocusedValueKey {
    typealias Value = ConversationFindActions
}

private struct ConversationSidebarSearchActionsKey: FocusedValueKey {
    typealias Value = ConversationSidebarSearchActions
}

extension FocusedValues {
    var conversationFindActions: ConversationFindActions? {
        get { self[ConversationFindActionsKey.self] }
        set { self[ConversationFindActionsKey.self] = newValue }
    }

    var conversationSidebarSearchActions: ConversationSidebarSearchActions? {
        get { self[ConversationSidebarSearchActionsKey.self] }
        set { self[ConversationSidebarSearchActionsKey.self] = newValue }
    }
}

struct ConversationFindCommands: Commands {
    @FocusedValue(\.conversationFindActions) private var actions
    @FocusedValue(\.conversationSidebarSearchActions) private var sidebarSearchActions
    let language: AppLanguage

    var body: some Commands {
        CommandGroup(after: .textEditing) {
            Divider()
            Button(language.text("搜索对话", "Search Conversations")) {
                sidebarSearchActions?.open()
            }
            .keyboardShortcut("k", modifiers: .command)
            .disabled(sidebarSearchActions?.isEnabled != true)

            Button(language.text("在当前对话中查找", "Find in Conversation")) {
                actions?.open()
            }
            .keyboardShortcut("f", modifiers: .command)
            .disabled(actions?.isEnabled != true)

            Button(language.text("查找下一个", "Find Next")) {
                actions?.next()
            }
            .keyboardShortcut("g", modifiers: .command)
            .disabled(actions?.isEnabled != true)

            Button(language.text("查找上一个", "Find Previous")) {
                actions?.previous()
            }
            .keyboardShortcut("g", modifiers: [.command, .shift])
            .disabled(actions?.isEnabled != true)
        }
    }
}

enum ConversationFindIndex {
    static func matches(
        in items: [ConversationTimelineItem],
        query: String
    ) -> [ConversationFindMatch] {
        let query = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return [] }

        return items.flatMap { item -> [ConversationFindMatch] in
            switch item {
            case .message(let block):
                return findMatches(for: block, query: query)
            case .workProcess(let process):
                return process.blocks.flatMap { findMatches(for: $0, query: query) }
            case .agentSwitch:
                return []
            }
        }
    }

    fileprivate static func findMatches(for block: TranscriptBlock, query: String) -> [ConversationFindMatch] {
        let source = block.text as NSString
        var cursor = 0
        var matches: [ConversationFindMatch] = []
        while cursor < source.length {
            let range = source.range(of: query, options: [.caseInsensitive, .diacriticInsensitive],
                range: NSRange(location: cursor, length: source.length - cursor))
            guard range.location != NSNotFound else { break }
            matches.append(ConversationFindMatch(itemID: "message:\(block.id)", occurrence: matches.count))
            cursor = NSMaxRange(range)
        }
        return matches
    }

    static func selection(_ current: ConversationFindMatch?, in matches: [ConversationFindMatch]) -> Int? {
        guard !matches.isEmpty else { return nil }
        return current.flatMap { matches.firstIndex(of: $0) } ?? 0
    }

    static func normalizedSelection(_ selection: Int, count: Int) -> Int {
        guard count > 0 else { return 0 }
        return ((selection % count) + count) % count
    }

    static func advancedSelection(
        _ selection: Int,
        count: Int,
        delta: Int
    ) -> Int {
        normalizedSelection(selection + delta, count: count)
    }
}

/// Search the same row graph the viewport receives, even when the target row
/// has never been mounted. A new page or live answer invalidates only changed
/// text, and repeat SwiftUI evaluations share the completed matches.
@MainActor
final class ConversationFindProjection {
    private struct Row {
        let text: String
        let matches: [ConversationFindMatch]
    }

    private var query = ""
    private var revision: UInt64?
    private var rows: [String: Row] = [:]
    private var result: [ConversationFindMatch] = []
    private(set) var scannedRowCount = 0

    func matches(in items: [ConversationTimelineItem], revision: UInt64, query text: String) -> [ConversationFindMatch] {
        let query = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if query != self.query {
            self.query = query
            self.revision = nil
            rows.removeAll()
            result.removeAll()
        }
        guard !query.isEmpty, self.revision != revision else { return result }
        var updated: [String: Row] = [:]
        result.removeAll(keepingCapacity: true)
        func append(_ block: TranscriptBlock) {
            let row: Row
            if let previous = rows[block.id], previous.text == block.text {
                row = previous
            } else {
                scannedRowCount += 1
                row = Row(text: block.text, matches: ConversationFindIndex.findMatches(for: block, query: query))
            }
            updated[block.id] = row
            result.append(contentsOf: row.matches)
        }
        for item in items {
            switch item {
            case .message(let block): append(block)
            case .workProcess(let process): process.blocks.forEach(append)
            case .agentSwitch: break
            }
        }
        rows = updated
        self.revision = revision
        return result
    }
}
