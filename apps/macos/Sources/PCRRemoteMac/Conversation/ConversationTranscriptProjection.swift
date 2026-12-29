import Foundation

struct TranscriptOperationDisclosure: Equatable {
    let output: String?
    let error: String?
    let loading: Bool
}

struct TranscriptWorkPresentation: Equatable {
    let runID: String
    let agent: Int
    let language: AppLanguage
    let rendersOperations: Bool
    let expandedByDefault: Bool
    var sections: [String: Bool] = [:]
    var operations: [String: TranscriptOperationDisclosure] = [:]

    func summaryID(for first: TranscriptBlock) -> String {
        "work-summary-\(runID)-\(agent)-\(first.id)"
    }

    func isExpanded(_ summaryID: String) -> Bool {
        sections[summaryID] ?? expandedByDefault
    }

    func rows(_ blocks: some Sequence<TranscriptBlock>) -> [TranscriptBlock] {
        guard rendersOperations else { return Array(blocks) }
        return blocks.flatMap {
            WorkOperationPresentation.rows($0, disclosure: operations[$0.id], language: language)
        }
    }
}

/// Source blocks retain their transport identity. Work and dialogue are projected in
/// units so changes to a live branch do not regenerate earlier turn or tool rows.
struct ConversationTranscriptProjection {
    private enum Kind { case dialogue, work }

    private struct Unit {
        let range: Range<Int>
        let kind: Kind
        let rows: [ConversationTimelineItem]
    }

    private let source: [TranscriptBlock]
    private let work: TranscriptWorkPresentation
    private let units: [String: Unit]
    private let agentSwitchIndex: Int
    let rows: [ConversationTimelineItem]
    let rowsChanged: Bool
    let projectedUnitCount: Int

    init(blocks: [TranscriptBlock], work: TranscriptWorkPresentation, previous: Self? = nil) {
        source = blocks
        self.work = work
        var rows: [ConversationTimelineItem] = []
        var units: [String: Unit] = [:]
        var projected = 0
        let workChanged = previous?.work != work
        var start: Int?
        var kind: Kind = .dialogue
        var isHistorical = false
        var historyTurnID: String?

        func appendUnit(endingBefore end: Int) {
            guard let start else { return }
            let range = start..<end
            let members = blocks[range]
            let first = blocks[start]
            let unitRows: [ConversationTimelineItem]
            if let previous, let old = previous.units[first.id], old.kind == kind,
               members.elementsEqual(previous.source[old.range]),
               !workChanged || Self.matches(work, previous.work, members: members, kind: kind) {
                unitRows = old.rows
            } else {
                switch kind {
                case .dialogue:
                    let visible = members.lazy.filter { !TranscriptFormatter.isAgentWorkBlock($0) }
                    unitRows = TranscriptFormatter.coalescedVisibleConversation(work.rows(visible)).map(ConversationTimelineItem.message)
                case .work:
                    let id = work.summaryID(for: first)
                    let expanded = work.isExpanded(id)
                    let visible = members.filter { !$0.isHistorical }
                    let heading = TranscriptFormatter.workSummary(visible, id: id, expanded: expanded, language: work.language)
                    var group = [ConversationTimelineItem.message(heading)]
                    if expanded {
                        group.append(.workProcess(.init(id: "work-process:\(id)", blocks: work.rows(visible))))
                    }
                    unitRows = group
                }
                projected += 1
            }
            units[first.id] = Unit(range: range, kind: kind, rows: unitRows)
            rows.append(contentsOf: unitRows)
        }

        for (index, block) in blocks.enumerated() {
            let isWork = TranscriptFormatter.isAgentWorkBlock(block)
            if isWork, block.isHistorical { continue }
            let next: Kind = isWork ? .work : .dialogue
            let explicitTurn = block.isHistorical ? block.turnID : nil
            let startsKnownTurn = explicitTurn != nil && explicitTurn != historyTurnID
            // Prefer the server's historical turn identity. Older histories
            // use their user prompts as boundaries.
            if start == nil || next != kind || block.kind == .user
                || block.isHistorical != isHistorical || startsKnownTurn {
                appendUnit(endingBefore: index)
                start = index
                kind = next
                isHistorical = block.isHistorical
                historyTurnID = explicitTurn
            }
        }
        appendUnit(endingBefore: blocks.endIndex)
        self.units = units
        if let previous, previous.rows == rows {
            self.rows = previous.rows
            rowsChanged = false
        } else {
            self.rows = rows
            rowsChanged = true
        }
        self.projectedUnitCount = projected
        agentSwitchIndex = ConversationTimelineProjection.agentSwitchIndex(in: rows)
    }

    func timeline(switchState: ConversationAgentSwitchState?) -> [ConversationTimelineItem] {
        guard let switchState, switchState.agents.count > 1 else { return rows }
        var result = rows
        result.insert(.agentSwitch(switchState), at: agentSwitchIndex)
        return result
    }

    var blocks: [TranscriptBlock] {
        rows.flatMap { item -> [TranscriptBlock] in
            switch item {
            case .message(let block): return [block]
            case .workProcess(let process): return process.blocks
            case .agentSwitch: return []
            }
        }
    }

    var cost: Int {
        rows.reduce(0) { total, row in
            switch row {
            case .message(let block): total + Self.cost(of: block)
            case .workProcess(let process): total + process.blocks.reduce(0) { $0 + Self.cost(of: $1) }
            case .agentSwitch: total
            }
        }
    }

    private static func cost(of block: TranscriptBlock) -> Int {
        1024 + block.text.utf8.count + (block.image?.data.count ?? 0)
    }

    private static func matches(_ current: TranscriptWorkPresentation, _ previous: TranscriptWorkPresentation,
                                members: ArraySlice<TranscriptBlock>, kind: Kind) -> Bool {
        if kind == .work, let first = members.first {
            let id = current.summaryID(for: first)
            let expanded = current.isExpanded(id)
            guard id == previous.summaryID(for: first), current.language == previous.language,
                  expanded == previous.isExpanded(id) else { return false }
            if !expanded { return true }
        }
        // An updated operation page affects only its open group. Work status,
        // history reconciliation and assistant replies use the source blocks.
        return members.allSatisfy { block in
            guard !block.isHistorical || kind == .dialogue else { return true }
            guard block.operation != nil || block.kind == .command else { return true }
            return current.rendersOperations == previous.rendersOperations
                && current.language == previous.language
                && current.operations[block.id] == previous.operations[block.id]
        }
    }
}
