import AppKit
import SwiftUI

struct CodexImportCatalogEntry: Decodable, Equatable, Identifiable, Sendable {
    let sessionId: String
    let title: String
    let cwd: String
    let updatedAt: String?

    var id: String { sessionId }
}

struct CodexImportCatalogPage: Decodable, Sendable {
    let sessions: [CodexImportCatalogEntry]
    let nextCursor: String?
    let hasMore: Bool
}

struct CodexImportPreviewMessage: Decodable, Equatable, Identifiable, Sendable {
    let index: Int
    let role: String
    let text: String

    var id: Int { index }
}

struct CodexImportPreviewPage: Decodable, Sendable {
    let messages: [CodexImportPreviewMessage]
    let nextCursor: Int?
    let hasMore: Bool
}

struct CodexImportResult: Equatable, Sendable {
    let imported: Int
    let duplicates: Int
}

struct CodexConversationPicker: View {
    let language: AppLanguage
    let workspaceName: String
    let load: @MainActor (String, String?) async throws -> CodexImportCatalogPage
    let preview: @MainActor (String, Int) async throws -> CodexImportPreviewPage
    let onImport: @MainActor ([String]) async throws -> CodexImportResult

    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @State private var sessions: [CodexImportCatalogEntry] = []
    @State private var selected: [String] = []
    @State private var catalogRequest = UUID()
    @State private var catalogSearch = ""
    @State private var catalogCursor: String?
    @State private var catalogLoading = true
    @State private var catalogError: String?
    @State private var activeSession: CodexImportCatalogEntry?
    @State private var previewRequest = UUID()
    @State private var previewSourceID: String?
    @State private var previewMessages: [DisplayMessage] = []
    @State private var previewCursor: Int?
    @State private var previewLoading = false
    @State private var previewError: String?
    @State private var importing = false
    @State private var importError: String?
    @State private var importResult: CodexImportResult?

    private var search: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text(language.text("导入 Codex 对话", "Import Codex conversations"))
                    .font(.title2.bold())
                    .accessibilityAddTraits(.isHeader)
                Text(language.text("本机 Codex → \(workspaceName)", "Local Codex → \(workspaceName)"))
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            if let importResult {
                resultView(importResult)
                    .frame(maxHeight: .infinity, alignment: .topLeading)
            } else {
                browser
                if let importError {
                    Text(importError)
                        .foregroundStyle(.red)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Divider()
            footer
        }
        .padding(20)
        .frame(minWidth: 680, idealWidth: 780, minHeight: 440, idealHeight: 560)
        .interactiveDismissDisabled(importing)
        .accessibilityIdentifier("codex.import.picker")
        .task(id: search) { await fetchCatalog(replacing: true) }
        .task(id: activeSession?.id) { await fetchPreview(replacing: true) }
    }

    private var browser: some View {
        VStack(alignment: .leading, spacing: 9) {
            TextField(language.text("搜索 Codex 对话", "Search Codex conversations"), text: $query)
                .textFieldStyle(.roundedBorder)
                .accessibilityIdentifier("codex.import.search")
            HSplitView {
                catalog
                    .frame(minWidth: 255, idealWidth: 295)
                transcript
                    .frame(minWidth: 340, maxWidth: .infinity)
            }
            .background(.background, in: RoundedRectangle(cornerRadius: 7))
            .overlay {
                RoundedRectangle(cornerRadius: 7)
                    .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                    .allowsHitTesting(false)
            }
        }
        .disabled(importing)
    }

    private var catalog: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 3) {
                ForEach(catalogSearch == search ? sessions : []) { session in
                    catalogRow(session)
                }
                if catalogLoading || catalogSearch != search {
                    ProgressView().controlSize(.small).padding(8)
                } else if let catalogError {
                    retry(catalogError) { await fetchCatalog(replacing: sessions.isEmpty) }
                } else if catalogCursor != nil {
                    Button(language.text("加载更多对话", "Load more conversations")) {
                        Task { await fetchCatalog(replacing: false) }
                    }
                    .padding(8)
                } else if sessions.isEmpty {
                    Text(search.isEmpty ? language.text("本机没有可导入的 Codex 对话", "No local Codex conversations to import")
                                         : language.text("没有找到匹配的对话", "No matching conversations"))
                        .foregroundStyle(.secondary)
                        .padding(8)
                }
            }
            .padding(6)
        }
        .accessibilityIdentifier("codex.import.catalog")
    }

    private func catalogRow(_ session: CodexImportCatalogEntry) -> some View {
        HStack(alignment: .top, spacing: 7) {
            Toggle(isOn: Binding(
                get: { selected.contains(session.id) },
                set: { values in
                    if values, !selected.contains(session.id) {
                        selected.append(session.id)
                        activeSession = session
                    } else if !values {
                        selected.removeAll { $0 == session.id }
                    }
                }
            )) {
                Text(session.title)
            }
            .toggleStyle(.checkbox)
            .labelsHidden()
            .accessibilityLabel(language.text("选择 \(session.title)", "Select \(session.title)"))
            Button {
                activeSession = session
            } label: {
                VStack(alignment: .leading, spacing: 3) {
                    Text(session.title).lineLimit(2)
                    if !session.cwd.isEmpty {
                        Text(abbreviatingHome(in: session.cwd))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.head)
                            .help(session.cwd)
                    }
                    if let timestamp = session.updatedAt, let date = parseInternetDate(timestamp) {
                        Text(date, format: .dateTime.year().month().day())
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityAddTraits(activeSession?.id == session.id ? .isSelected : [])
        }
        .padding(.horizontal, 6)
        .padding(.vertical, 5)
        .background(
            Color.accentColor.opacity(activeSession?.id == session.id ? 0.15 : 0),
            in: RoundedRectangle(cornerRadius: 4)
        )
    }

    private var transcript: some View {
        Group {
            if let session = activeSession {
                let matches = previewSourceID == session.id
                VStack(alignment: .leading, spacing: 8) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(session.title)
                            .font(.headline)
                            .lineLimit(2)
                        if !session.cwd.isEmpty {
                            Label(abbreviatingHome(in: session.cwd), systemImage: "folder")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                                .truncationMode(.head)
                                .help(session.cwd)
                        }
                    }
                    .padding([.top, .horizontal], 10)
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 12) {
                            ForEach(matches ? previewMessages : []) { message in
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(message.role == "user" ? language.text("你", "You") : "Codex")
                                        .font(.caption.weight(.semibold))
                                        .foregroundStyle(.secondary)
                                    Text(verbatim: message.truncated ? "\(message.text)…" : message.text)
                                        .textSelection(.enabled)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                            if previewLoading || !matches {
                                ProgressView().controlSize(.small)
                            } else if let previewError {
                                retry(previewError) { await fetchPreview(replacing: previewMessages.isEmpty) }
                            } else if previewCursor != nil {
                                Button(language.text("加载更多消息", "Load more messages")) {
                                    Task { await fetchPreview(replacing: false) }
                                }
                            } else if previewMessages.isEmpty {
                                Text(language.text("这条对话没有可预览的文字消息", "This conversation has no text messages to preview"))
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .padding([.bottom, .horizontal], 10)
                    }
                    .id(session.id)
                }
            } else {
                Text(language.text("选择一条对话查看历史", "Choose a conversation to preview its history"))
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .accessibilityIdentifier("codex.import.preview")
    }

    private func retry(_ error: String, action: @escaping @MainActor () async -> Void) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(error)
                .foregroundStyle(.red)
                .fixedSize(horizontal: false, vertical: true)
            Button(language.text("重试", "Retry")) { Task { await action() } }
        }
        .padding(8)
    }

    private func resultView(_ result: CodexImportResult) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(
                language.text("已导入 \(result.imported) 条 Codex 对话", "Imported \(result.imported) Codex conversations"),
                systemImage: "checkmark.circle"
            )
            .font(.headline)
            if result.duplicates > 0 {
                Text(language.text("\(result.duplicates) 条已在此工作区", "\(result.duplicates) already in this workspace"))
                    .foregroundStyle(.secondary)
            }
        }
        .accessibilityIdentifier("codex.import.result")
    }

    private var footer: some View {
        HStack {
            if importing {
                ProgressView().controlSize(.small)
                Text(language.text("正在保存对话…", "Saving conversations…"))
                    .foregroundStyle(.secondary)
            } else if importResult == nil {
                Text(language.text("已选 \(selected.count) 条", "\(selected.count) selected"))
                    .foregroundStyle(.secondary)
                if !selected.isEmpty {
                    Button(language.text("清除选择", "Clear selection")) { selected.removeAll() }
                }
            }
            Spacer()
            if importResult != nil {
                Button(language.text("完成", "Done")) { dismiss() }
                    .keyboardShortcut(.defaultAction)
            } else {
                Button(language.text("取消", "Cancel"), role: .cancel) { dismiss() }
                    .keyboardShortcut(.cancelAction)
                    .disabled(importing)
                Button(language.text("导入所选对话", "Import selected")) { importSelected() }
                    .keyboardShortcut(.defaultAction)
                    .disabled(importing || selected.isEmpty)
                    .accessibilityIdentifier("codex.import.confirm")
            }
        }
    }

    private func fetchCatalog(replacing: Bool) async {
        let currentSearch = search
        if !replacing && (catalogLoading || catalogCursor == nil) { return }
        let cursor = replacing ? nil : catalogCursor
        let token = UUID()
        catalogRequest = token
        catalogLoading = true
        catalogError = nil
        if replacing {
            catalogSearch = currentSearch
            sessions = []
            catalogCursor = nil
            activeSession = nil
        }
        defer { if catalogRequest == token { catalogLoading = false } }
        do {
            if replacing, !currentSearch.isEmpty { try await Task.sleep(for: .milliseconds(140)) }
            let page = try await load(currentSearch, cursor)
            try Task.checkCancellation()
            guard catalogRequest == token, search == currentSearch else { return }
            if page.hasMore {
                guard let next = page.nextCursor, !next.isEmpty, next != cursor else {
                    throw PcrdClientError.invalidResponse
                }
            }
            var existing = Set(sessions.map(\.id))
            sessions.append(contentsOf: page.sessions.filter { existing.insert($0.id).inserted })
            catalogCursor = page.hasMore ? page.nextCursor : nil
            if activeSession == nil { activeSession = sessions.first }
        } catch is CancellationError {
        } catch {
            if catalogRequest == token, search == currentSearch { catalogError = language.userMessage(for: error) }
        }
    }

    private func fetchPreview(replacing: Bool) async {
        if !replacing && (previewLoading || previewCursor == nil) { return }
        let cursor = replacing ? 0 : (previewCursor ?? 0)
        let token = UUID()
        previewRequest = token
        previewError = nil
        if replacing {
            previewSourceID = activeSession?.id
            previewMessages = []
            previewCursor = nil
        }
        guard let session = activeSession else {
            previewLoading = false
            return
        }
        previewLoading = true
        defer { if previewRequest == token { previewLoading = false } }
        do {
            let response = try await preview(session.id, cursor)
            try Task.checkCancellation()
            guard previewRequest == token, activeSession?.id == session.id else { return }
            if response.hasMore {
                guard let next = response.nextCursor, next > cursor else { throw PcrdClientError.invalidResponse }
            }
            var updated = previewMessages
            for piece in response.messages {
                if let tail = updated.indices.last, updated[tail].id == piece.index {
                    guard updated[tail].role == piece.role else { throw PcrdClientError.invalidResponse }
                    updated[tail].append(piece.text)
                } else {
                    guard updated.last.map({ $0.id < piece.index }) ?? true else { throw PcrdClientError.invalidResponse }
                    var message = DisplayMessage(id: piece.index, role: piece.role)
                    message.append(piece.text)
                    updated.append(message)
                }
            }
            previewMessages = updated
            previewCursor = response.hasMore ? response.nextCursor : nil
        } catch is CancellationError {
        } catch {
            if previewRequest == token, activeSession?.id == session.id { previewError = language.userMessage(for: error) }
        }
    }

    private func importSelected() {
        let sessionIDs = selected
        guard !importing, !sessionIDs.isEmpty else { return }
        importing = true
        importError = nil
        Task { @MainActor in
            defer { importing = false }
            do {
                importResult = try await onImport(sessionIDs)
            } catch {
                importError = language.userMessage(for: error)
            }
        }
    }

    private func abbreviatingHome(in path: String) -> String {
        (path as NSString).abbreviatingWithTildeInPath
    }

    private struct DisplayMessage: Identifiable {
        let id: Int
        let role: String
        private(set) var text = ""
        private(set) var truncated = false

        mutating func append(_ fragment: String) {
            guard !truncated else { return }
            let prefix = fragment.prefix(max(0, 6_000 - text.count))
            text.append(contentsOf: prefix)
            truncated = prefix.endIndex != fragment.endIndex
        }
    }
}
