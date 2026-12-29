import SwiftUI

struct ConversationHeader<Actions: View>: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.colorScheme) private var colorScheme
    var leadingInset: CGFloat = 24
    var review: OrcaReviewTab?
    var showReview: () -> Void = {}
    var showConversation: () -> Void = {}
    var closeReview: () -> Void = {}
    @ViewBuilder let actions: () -> Actions

    var body: some View {
        HStack(spacing: 0) {
            OrcaSurface { resources, failed in
                WorkbenchWebView(resources: resources, state: tabSnapshot, onAction: performTabAction, onFailure: failed)
            }
            .frame(minWidth: 0, maxWidth: .infinity, maxHeight: .infinity)
            actions().fixedSize().layoutPriority(1)
        }
        .padding(.leading, leadingInset)
        .padding(.trailing, 6)
        .frame(height: ConversationWindowChrome.headerHeight)
        .background(ParallelCodexVisualStyle.canvas)
        .background(ConversationWindowDragRegion())
        .overlay(alignment: .bottom) {
            Rectangle().fill(ParallelCodexVisualStyle.separator).frame(height: 0.5)
        }
    }

    private var tabToken: String {
        [model.currentMachineContextID, model.selectedWorkspaceID ?? "", model.selectedConversation?.id ?? "", model.activeRun?.runId ?? "", review?.id ?? ""].joined(separator: "\u{1f}")
    }

    private var tabSnapshot: WorkbenchSnapshot {
        var state = WorkbenchSnapshot(route: "tabs", token: tabToken, page: "", locale: model.appLanguage.rawValue, dark: colorScheme == .dark)
        state.title = title
        state.textScale = model.appTextSize.scale
        state.review = review
        return state
    }

    private func performTabAction(_ payload: [String: Any]) async throws {
        guard payload["token"] as? String == tabToken else { return }
        switch payload["action"] as? String {
        case "showReview", "closeReview", "showConversation":
            guard let review, payload["review"] as? String == review.id else { return }
            if payload["action"] as? String == "closeReview" { closeReview() }
            else if payload["action"] as? String == "showReview" { showReview() }
            else { showConversation() }
        case "rename":
            guard model.selectedConversation != nil, !model.isStartingImportedChatGPTConversation else { return }
            model.requestConversationRename()
        default: break
        }
    }

    private var title: String {
        let value = model.conversationSurfaceState?.title ?? AppIdentity.productName
        return value == "Untitled conversation"
            ? model.appLanguage.text("未命名对话", "Untitled Conversation") : value
    }
}
