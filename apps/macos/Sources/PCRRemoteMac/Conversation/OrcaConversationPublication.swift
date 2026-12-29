import Foundation

/// The wire format for a complete reader state or a change to its visible rows.
struct OrcaConversationPublication: Encodable {
    struct Part: Encodable, Equatable {
        struct Input: Encodable, Equatable {
            var command: String?
            var path: String?
            var directory: String?
            var query: String?
            var changes: [WorkOperationTarget]?
        }

        let type: String
        var text: String?
        var tone: String?
        var url: URL?
        var alt: String?
        var name: String?
        var input: Input?
        var callId: String?
        var state: String?
        var endedAs: String?
        var exitCode: Int?
        var durationMs: Int?
        var output: String?
        var isError: Bool?
        var fullOutputItemId: String?
        var pcrEventId: Int?
        var pcrWebSearch: Bool?
    }

    struct Message: Encodable, Equatable {
        let id: String
        let role: String
        let source = "transcript"
        let blocks: [Part]

        enum CodingKeys: String, CodingKey { case id, role, source, blocks, timestamp }

        func encode(to encoder: Encoder) throws {
            var values = encoder.container(keyedBy: CodingKeys.self)
            try values.encode(id, forKey: .id)
            try values.encode(role, forKey: .role)
            try values.encode(source, forKey: .source)
            try values.encode(blocks, forKey: .blocks)
            try values.encodeNil(forKey: .timestamp)
        }
    }

    let context: String
    let generation: String
    let attachmentRevision: UInt64
    let language: String
    let dark: Bool
    let chatAppearance: ChatAppearance
    let textScale: CGFloat
    let working: Bool
    let loading: Bool
    let expandWork: Bool
    let workingStartedAt: Double?
    let workedSeconds: Double?
    let activity: String?
    var branches: OrcaWorkspaceTabs? = nil
    let composer: OrcaComposer.State?
    let queue: OrcaQueue.State?
    let questions: [OrcaQuestion.State]
    let reveal: OrcaMessageTarget?
    let search: OrcaSearchTarget?
    var messages: [Message]?
    var messagesPatch: MessagePatch? = nil
    var answerOnly: Bool? = nil

    /// Compare typed rows before encoding. Most streaming ticks only replace
    /// the final answer. Large rearrangements are cheaper as a fresh snapshot.
    struct MessagePatch: Encodable {
        struct Upsert: Encodable {
            let index: Int
            let message: Message
        }

        let trimCount: Int
        let upserts: [Upsert]

        init?(previous: [Message], next: [Message]) {
            guard !previous.isEmpty, next.count > 4 else { return nil }
            var changes: [Upsert] = []
            for index in next.indices where index >= previous.count || previous[index] != next[index] {
                changes.append(Upsert(index: index, message: next[index]))
                if changes.count * 2 >= next.count { return nil }
            }
            trimCount = next.count
            upserts = changes
        }
    }

    static func project(_ source: [TranscriptBlock], context: String,
                        language: AppLanguage, openQuestionIDs: Set<String> = [])
        -> (messages: [Message], blocks: [String: TranscriptBlock], generated: [String: String]) {
        var messages: [Message] = []
        var generated: [String: String] = [:]
        var blocks: [String: TranscriptBlock] = [:]
        for block in TranscriptFormatter.coalescedVisibleConversation(source) {
            let id = block.id
            if let id = block.question?.id, openQuestionIDs.contains(id) { continue }
            let text = block.question.map {
                $0.searchableText + "\n\n" + $0.receiptLabel(language: language)
            } ?? block.text
            let message: Message
            if let image = block.image {
                generated[image.sourceID] = id
                message = Message(id: id, role: "assistant", blocks: [
                    Part(type: "image-ref", url: OrcaConversationImages.attachmentURL(blockID: id, context: context),
                         alt: language.text("对话图片", "Conversation image"))
                ])
            } else if let operation = block.operation {
                message = toolMessage(id: id, operation: operation, text: text)
            } else if block.kind == .command {
                let running = ["running", "in_progress"].contains(block.status ?? "")
                let failed = ["error", "failed"].contains(block.status ?? "")
                message = Message(id: id, role: "assistant", blocks: [
                    Part(type: "tool-call", name: "shell", input: .init(command: text),
                         callId: id, state: running ? "running" : failed ? "failed" : "completed")
                ])
            } else {
                let role: String
                switch block.kind {
                case .user: role = "user"
                case .output: role = "assistant"
                case .thought: role = "reasoning"
                default: role = "system"
                }
                let tone = block.kind == .error ? "error" : block.kind == .warning ? "warning" : nil
                message = Message(id: id, role: role, blocks: [Part(type: "text", text: text, tone: tone)])
            }
            blocks[id] = block
            messages.append(message)
        }
        return (messages, blocks, generated)
    }

    private static func toolMessage(id: String, operation: WorkOperationRecord, text: String) -> Message {
        func present(_ value: String?) -> String? {
            guard let value, !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
            return value
        }
        let command = present(operation.command)
        let path = operation.targets.count == 1 ? present(operation.targets[0].path) : nil
        let name: String
        var input: Part.Input?
        switch operation.kind {
        case .command:
            name = "shell"
            input = (command ?? present(text)).map { .init(command: $0) }
        case .fileRead:
            name = "read"
            input = .init(command: command, path: path)
        case .fileSearch:
            name = "search"
            input = .init(command: command, directory: path, query: present(operation.query))
        case .directoryList:
            name = "list"
            input = .init(command: command, directory: path)
        case .fileChange:
            name = "apply_patch"
            input = operation.targets.isEmpty ? nil : .init(changes: operation.targets)
        case .webSearch:
            name = "web_search"
            let target = present(operation.query) ?? (["...", "…"].contains(text) ? nil : present(text))
            input = target.map { .init(query: $0) }
        case .unknown:
            name = command ?? "tool"
        }
        let state = operation.status == .running ? "running" : operation.status == .failed ? "failed" : "completed"
        var parts = [Part(type: "tool-call", name: name,
                         input: input, callId: id, state: state,
                         endedAs: operation.status == .cancelled ? "interrupted" :
                            operation.status == .unknown ? "unverifiable" : nil,
                         exitCode: operation.exitCode, durationMs: operation.durationMs)]
        if operation.detailsAvailable && operation.outputBytes != 0 &&
            (operation.status != .running || (operation.outputBytes ?? 0) > 0) {
            parts.append(Part(type: "tool-result", callId: id, output: "",
                              isError: operation.status == .failed, fullOutputItemId: id,
                              pcrEventId: operation.eventId, pcrWebSearch: operation.kind == .webSearch ? true : nil))
        }
        return Message(id: id, role: "assistant", blocks: parts)
    }
}
