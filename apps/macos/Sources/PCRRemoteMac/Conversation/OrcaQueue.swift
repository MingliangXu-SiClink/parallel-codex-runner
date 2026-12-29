import Foundation

@MainActor
struct OrcaQueue {
    struct State: Encodable, Equatable {
        struct Item: Encodable, Equatable {
            let id: UUID
            let text: String
            let sending: Bool
            let paused: Bool
        }

        let scope: String
        let status: String
        let items: [Item]
    }

    let model: AppModel
    let scope: String

    init(model: AppModel) {
        self.model = model
        scope = model.followUpQueueContext
    }

    var state: State? {
        let items = model.composerQueuedMessages
        guard !items.isEmpty else { return nil }
        let sendingID = model.followUpIsDispatching ? model.followUpQueue.first?.id : nil
        let status = model.visibleDeferredPrompts.isEmpty
            ? model.followUpStatusText : model.appLanguage.text("排队消息", "Queued messages")
        return State(scope: scope, status: status, items: items.map {
            State.Item(id: $0.id, text: $0.prompt, sending: $0.id == sendingID || $0.dispatch != nil,
                       paused: $0.isPaused)
        })
    }

    func perform(_ action: String, values: [String: Any]) async -> Bool {
        guard scope == model.followUpQueueContext, values["scope"] as? String == scope,
              let state else { return false }
        if action == "manage" {
            model.presentFollowUpQueue()
            return true
        }
        guard let id = (values["id"] as? String).flatMap(UUID.init(uuidString:)),
              state.items.contains(where: { $0.id == id && !$0.sending }) else { return false }
        let change: QueuedFollowUpChange
        switch action {
        case "remove":
            change = .remove
        case "edit":
            guard let original = values["original"] as? String, let text = values["text"] as? String,
                  text.utf8.count <= 16 * 1024 * 1024 else { return false }
            change = .edit(original: original, replacement: text)
        case "move":
            guard let anchor = (values["anchor"] as? String).flatMap(UUID.init(uuidString:)),
                  let after = values["after"] as? Bool else { return false }
            change = .place(relativeTo: anchor, after: after)
        default:
            return false
        }
        return await model.changeQueuedFollowUp(id, change: change, expectedContext: scope)
    }
}
