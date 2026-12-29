import SwiftUI

struct ConversationTrashView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @ObservedObject var store: ConversationTrashStore
    var embedded = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text(model.appLanguage.text("最近删除", "Recently Deleted"))
                    .appScaledSystemFont(size: 17, weight: .semibold)
                Spacer()
                Text(model.appLanguage.text("仅此 Mac", "On this Mac"))
                    .appScaledTextStyle(.caption).foregroundStyle(.secondary)
            }
            if store.loadError != nil {
                Text(model.appLanguage.text("无法读取本地对话状态。", "Local conversation state could not be read."))
                    .foregroundStyle(.red)
            } else if store.records.isEmpty {
                Text(model.appLanguage.text("没有已删除的对话", "No deleted conversations"))
                    .foregroundStyle(.secondary).frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(spacing: 0) {
                        ForEach(store.records.sorted { $0.deletedAt > $1.deletedAt }) { record in
                            HStack(spacing: 12) {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(localizedConversationTitle(record.title, language: model.appLanguage))
                                        .appScaledTextStyle(.body).lineLimit(2)
                                    Text([record.workspaceName, record.machineName].filter { !$0.isEmpty }.joined(separator: " · "))
                                        .appScaledTextStyle(.caption).foregroundStyle(.secondary).lineLimit(1)
                                    Text(record.deletedAt.formatted(date: .abbreviated, time: .shortened))
                                        .appScaledTextStyle(.caption).foregroundStyle(.tertiary)
                                }
                                Spacer(minLength: 8)
                                Button {
                                    do { try model.restoreDeletedConversation(record); error = nil }
                                    catch { self.error = model.appLanguage.userMessage(for: error) }
                                } label: {
                                    Label(model.appLanguage.text("恢复", "Restore"), systemImage: "arrow.uturn.backward")
                                }
                                .buttonStyle(.borderless)
                                .help(model.appLanguage.text("恢复对话", "Restore Conversation"))
                                .accessibilityIdentifier("conversation.trash.restore")
                            }
                            .padding(.vertical, 12)
                            .accessibilityElement(children: .contain)
                            Divider()
                        }
                    }
                }
                .frame(maxHeight: .infinity)
                .accessibilityIdentifier("conversation.trash.list")
            }
            if let error { Text(error).foregroundStyle(.red).appScaledTextStyle(.callout) }
            if !embedded {
                HStack {
                    Spacer()
                    Button(model.appLanguage.text("完成", "Done")) { dismiss() }
                        .keyboardShortcut(.cancelAction)
                }
            }
        }
        .padding(24).frame(minWidth: embedded ? nil : 600, idealWidth: 600, minHeight: embedded ? nil : 420)
    }
}
