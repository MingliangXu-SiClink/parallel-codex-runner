import SwiftUI

struct ResultFilesNotice {
    let text: String
    let symbol: String
    var loading = false
    var hasReviewSource = true

    init?(summary: AgentDiffSummary?, available: Bool, loading: Bool, running: Bool,
          discardedWithoutArchive: Bool = false, language: AppLanguage) {
        if discardedWithoutArchive && (summary == nil || summary?.unavailable == true) {
            (text, symbol) = (language.text("本轮没有保留可审阅的文件", "No review files were retained for this turn"), "tray")
            hasReviewSource = false
        } else if !available {
            (text, symbol) = (language.text("文件修改不可用", "File changes are unavailable"), "doc.badge.ellipsis")
        } else if let summary {
            if summary.unavailable {
                (text, symbol) = (language.text("无法读取文件修改", "Could not load file changes"), "exclamationmark.triangle")
            } else if summary.totalFiles == 0 {
                text = running ? language.text("此 Agent 暂无文件修改", "This Agent has no changes yet")
                    : language.text("此 Agent 没有修改文件", "This Agent did not change any files")
                symbol = "doc"
            } else if summary.changes.isEmpty {
                (text, symbol) = (language.text("打开完整差异以查看文件", "Open the full diff to see the files"), "doc.text.magnifyingglass")
            } else { return nil }
        } else {
            self.loading = loading
            text = loading ? language.text("正在读取文件修改", "Loading file changes")
                : language.text("等待文件信息", "Waiting for file information")
            symbol = "doc"
        }
    }

    @MainActor var label: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            if loading { ProgressView().controlSize(.mini) } else { Image(systemName: symbol).accessibilityHidden(true) }
            Text(text).fixedSize(horizontal: false, vertical: true)
        }
        .appScaledSystemFont(size: 12).foregroundStyle(ParallelCodexVisualStyle.secondaryText)
    }
}

extension AgentFileStatus {
    func tint(in scheme: ColorScheme) -> Color {
        switch self {
        case .added, .copied: return scheme == .dark ? Color(red: 0.41, green: 0.78, blue: 0.59) : Color(red: 0.12, green: 0.44, blue: 0.28)
        case .modified, .typeChanged: return scheme == .dark ? Color(red: 0.92, green: 0.70, blue: 0.39) : Color(red: 0.55, green: 0.33, blue: 0.08)
        case .deleted, .unmerged: return scheme == .dark ? Color(red: 0.97, green: 0.55, blue: 0.52) : Color(red: 0.69, green: 0.22, blue: 0.20)
        case .renamed: return scheme == .dark ? Color(red: 0.56, green: 0.71, blue: 0.96) : Color(red: 0.22, green: 0.38, blue: 0.68)
        }
    }
}

struct ResultFilesView<Introduction: View>: View {
    @Environment(\.appLanguage) private var language
    @Environment(\.appAccentColor) private var accent
    @Environment(\.colorScheme) private var scheme
    @FocusState private var searchFocused: Bool
    @State private var limit = 80
    @State private var filtered: (key: SearchKey, groups: [AgentFileCategory: [AgentFileChange]])?

    let summary: AgentDiffSummary?
    let notice: ResultFilesNotice?
    @Binding var search: String
    @Binding var status: AgentFileStatus?
    @Binding var folder: String?
    let showDiff: () -> Void
    let showFile: (String) -> Void
    @ViewBuilder let introduction: () -> Introduction

    private struct SearchKey: Equatable {
        let index: UUID?
        let query: String
        let status: AgentFileStatus?
        var active: Bool { !query.isEmpty || status != nil }
    }

    var body: some View {
        let key = SearchKey(index: summary?.index.id, query: search.trimmingCharacters(in: .whitespacesAndNewlines), status: status)
        ScrollViewReader { reader in
            InspectorScrollView {
                LazyVStack(alignment: .leading, spacing: 0, pinnedViews: [.sectionHeaders]) {
                    introduction()
                    Section {
                        if let notice {
                            notice.label.padding(.horizontal, 14).padding(.vertical, 10).accessibilityIdentifier("result.file-notice")
                        } else if let summary {
                            if key.active {
                                if let filtered, filtered.key == key { matches(filtered.groups) }
                                else { progress(language.text("正在筛选文件", "Filtering files")) }
                            } else {
                                let path = folder.flatMap { summary.index.directories[$0] == nil ? nil : $0 } ?? summary.index.initialDirectory
                                if let node = summary.index.directories[path] { directory(path, node: node, index: summary.index) }
                            }
                        }
                    } header: {
                        controls.background(ParallelCodexVisualStyle.inspector)
                    }
                }
                .padding(.bottom, 6)
            }
            .onChange(of: folder) { _ in
                limit = 80
                reader.scrollTo("result.file-location", anchor: .top)
            }
        }
        .accessibilityIdentifier("result.files-scroll")
        .task(id: key) {
            limit = 80
            guard key.active, let index = summary?.index else { filtered = nil; return }
            let lookup = Task.detached(priority: .userInitiated) { [query = key.query, status = key.status] in
                try index.matches(query, status: status)
            }
            let groups = await withTaskCancellationHandler { try? await lookup.value } onCancel: { lookup.cancel() }
            guard !Task.isCancelled, let groups else { return }
            filtered = (key, groups)
        }
    }

    private var controls: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Text(language.text("文件改动", "Changed files")).appScaledSystemFont(size: 14, weight: .semibold)
                    .accessibilityAddTraits(.isHeader)
                if let summary, !summary.unavailable {
                    Text(summary.totalFiles.formatted()).appScaledSystemFont(size: 11, weight: .medium).monospacedDigit()
                        .foregroundStyle(ParallelCodexVisualStyle.secondaryText)
                }
                Spacer(minLength: 4)
                if let summary, notice?.hasReviewSource != false, summary.totalFiles > 0 || summary.unavailable {
                    Button(action: showDiff) {
                        Image(systemName: "rectangle.on.rectangle").appScaledSystemFont(size: 13)
                    }
                    .buttonStyle(ParallelCodexIconButtonStyle())
                    .help(language.text("查看完整差异", "Open full diff"))
                    .accessibilityLabel(language.text("查看完整差异", "Open full diff")).accessibilityIdentifier("result.open-diff")
                }
            }
            if let summary, !summary.changes.isEmpty {
                let prompt = summary.truncated ? language.text("筛选已载入的路径", "Filter loaded paths")
                                               : language.text("筛选文件名或路径", "Filter by name or path")
                HStack(spacing: 7) {
                    Image(systemName: "magnifyingglass").foregroundStyle(.secondary).accessibilityHidden(true)
                    TextField(prompt, text: $search).textFieldStyle(.plain).focused($searchFocused)
                        .accessibilityLabel(prompt).accessibilityIdentifier("result.file-search")
                        .onExitCommand { if search.isEmpty { searchFocused = false } else { search = "" } }
                    if !search.isEmpty {
                        Button { search = ""; searchFocused = true } label: { Image(systemName: "xmark.circle.fill") }
                            .buttonStyle(.plain).accessibilityLabel(language.text("清除搜索", "Clear search"))
                    }
                }
                .appScaledSystemFont(size: 13).padding(.vertical, 6).padding(.horizontal, 8)
                .background(ParallelCodexVisualStyle.sidebarHover, in: RoundedRectangle(cornerRadius: 6))
                .overlay { RoundedRectangle(cornerRadius: 6).strokeBorder(searchFocused ? accent.color : ParallelCodexVisualStyle.separator) }
                let statuses = ([AgentFileStatus.modified] + AgentFileStatus.allCases.filter { $0 != .modified })
                    .filter { summary.index.statusCounts[$0] != nil }
                if !statuses.isEmpty { filterBar(statuses, counts: summary.index.statusCounts) }
                if summary.truncated {
                    Text(language.text("已载入 \(summary.changes.count.formatted()) / \(summary.totalFiles.formatted()) 个文件",
                                       "\(summary.changes.count.formatted()) of \(summary.totalFiles.formatted()) files loaded"))
                        .appScaledSystemFont(size: 11).foregroundStyle(.secondary)
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 9)
        .overlay(alignment: .bottom) { Divider() }
    }

    private func filterBar(_ statuses: [AgentFileStatus], counts: [AgentFileStatus: Int]) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 4) {
                filterButton(nil, count: nil)
                ForEach(statuses) { filterButton($0, count: counts[$0]) }
            }
            .fixedSize()
            Menu {
                Button(language.text("全部状态", "All statuses")) { status = nil }
                ForEach(statuses) { item in
                    Button("\(item.title(language)) \(counts[item, default: 0].formatted())") { status = item }
                }
            } label: {
                Label(status?.title(language) ?? language.text("全部状态", "All statuses"), systemImage: "line.3.horizontal.decrease")
            }
            .menuStyle(.borderlessButton).fixedSize().accessibilityLabel(language.text("修改状态", "Change status"))
        }
    }

    private func filterButton(_ item: AgentFileStatus?, count: Int?) -> some View {
        let selected = item == status
        let title = item?.title(language) ?? language.text("全部", "All")
        return Button { status = item } label: {
            HStack(spacing: 4) {
                if let item { Circle().fill(item.tint(in: scheme)).frame(width: 5, height: 5) }
                Text(title)
                if let count { Text(count.formatted()).monospacedDigit() }
            }
            .appScaledSystemFont(size: 11, weight: selected ? .semibold : .regular)
            .padding(.horizontal, 7).padding(.vertical, 4)
            .background(selected ? ParallelCodexVisualStyle.sidebarSelection : .clear, in: RoundedRectangle(cornerRadius: 5))
            .contentShape(Rectangle())
        }
        .buttonStyle(InlineActionButtonStyle())
        .accessibilityLabel(count.map { "\(title) \($0.formatted())" } ?? title)
        .accessibilityAddTraits(selected ? .isSelected : []).accessibilityIdentifier("result.status.\(item?.rawValue ?? "all")")
    }

    private func directory(_ path: String, node: ResultDirectory, index: ResultFileIndex) -> some View {
        let folders = node.folders.prefix(limit)
        let files = node.files.prefix(max(0, limit - folders.count))
        return LazyVStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 5) {
                if !path.isEmpty {
                    Button { folder = ResultDirectory.parent(of: path) } label: { Image(systemName: "chevron.backward") }
                        .buttonStyle(ParallelCodexIconButtonStyle())
                        .accessibilityLabel(language.text("返回上级目录", "Go to parent folder"))
                        .help(language.text("返回上级目录", "Go to parent folder"))
                } else { Image(systemName: "folder").accessibilityHidden(true) }
                Text(verbatim: path.isEmpty ? language.text("根目录", "Root folder") : path.replacingOccurrences(of: "/", with: " › "))
                    .lineLimit(1).truncationMode(.middle).help(path)
                Spacer(minLength: 0)
            }
            .appScaledSystemFont(size: 11, weight: .medium).foregroundStyle(ParallelCodexVisualStyle.secondaryText)
            .padding(.horizontal, 14).frame(minHeight: 30).id("result.file-location")
            ForEach(folders, id: \.self) { child in
                let name = (child as NSString).lastPathComponent
                Button { folder = child } label: {
                    HStack(spacing: 9) {
                        Image(systemName: "folder").foregroundStyle(Color.blue).frame(width: 17)
                        Text(verbatim: name).lineLimit(1).truncationMode(.middle)
                        Spacer(minLength: 2)
                        Text((index.directories[child]?.fileCount ?? 0).formatted())
                            .appScaledSystemFont(size: 11).monospacedDigit().foregroundStyle(ParallelCodexVisualStyle.secondaryText)
                        Image(systemName: "chevron.forward").appScaledSystemFont(size: 9).foregroundStyle(.secondary)
                    }
                    .appScaledSystemFont(size: 13, weight: .medium).padding(.horizontal, 8).padding(.vertical, 7)
                    .contentShape(Rectangle())
                }
                .buttonStyle(InlineActionButtonStyle()).padding(.horizontal, 6)
                .accessibilityLabel(language.text("打开目录 \(name)", "Open folder \(name)"))
                .accessibilityIdentifier("result.folder.\(child)")
            }
            ForEach(files) { file in fileRow(file, withPath: false) }
            moreButton(remaining: node.folders.count + node.files.count - limit)
        }
    }

    private func matches(_ groups: [AgentFileCategory: [AgentFileChange]]) -> some View {
        let count = groups.values.reduce(0) { $0 + $1.count }
        return LazyVStack(alignment: .leading, spacing: 0) {
            if count == 0 {
                progress(language.text("没有匹配的文件", "No matching files"))
            } else {
                Text(language.text("匹配 \(count.formatted()) 项", "\(count.formatted()) matches"))
                    .appScaledSystemFont(size: 11, weight: .medium).foregroundStyle(ParallelCodexVisualStyle.secondaryText)
                    .padding(.horizontal, 14).padding(.vertical, 9)
                ForEach(AgentFileCategory.allCases) { kind in
                    if let files = groups[kind] {
                        if groups.count > 1 {
                            Text(kind.title(language)).appScaledSystemFont(size: 11, weight: .medium)
                                .foregroundStyle(.secondary).padding(.horizontal, 14).padding(.vertical, 4)
                        }
                        ForEach(files.prefix(limit)) { file in fileRow(file, withPath: true) }
                    }
                }
                moreButton(remaining: (groups.values.map(\.count).max() ?? 0) - limit)
            }
        }
    }

    private func fileRow(_ file: AgentFileChange, withPath: Bool) -> some View {
        let parts = file.displayPath
        let state = AgentFileStatus(rawValue: file.status)
        return Button { showFile(file.path) } label: {
            HStack(spacing: 9) {
                Image(systemName: ResultFileKind(path: file.path).symbol)
                    .foregroundStyle(ParallelCodexVisualStyle.secondaryText).frame(width: 17)
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: String(parts.name)).appScaledSystemFont(size: 13)
                    if withPath, !parts.directory.isEmpty {
                        Text(verbatim: String(parts.directory)).appScaledSystemFont(size: 11).foregroundStyle(.secondary)
                    }
                }
                .lineLimit(1).truncationMode(.middle).frame(maxWidth: .infinity, alignment: .leading)
                Text(file.status).appScaledSystemFont(size: 11, weight: .semibold, design: .monospaced)
                    .foregroundStyle(state?.tint(in: scheme) ?? .secondary).frame(minWidth: 16)
            }
            .padding(.horizontal, 8).padding(.vertical, 6).contentShape(Rectangle())
        }
        .buttonStyle(InlineActionButtonStyle()).padding(.horizontal, 6)
        .help(file.path).accessibilityLabel(file.path + " · " + (state?.title(language) ?? file.status))
        .accessibilityIdentifier("result.file.\(file.path)")
    }

    @ViewBuilder private func moreButton(remaining: Int) -> some View {
        if remaining > 0 {
            Button(language.text("显示更多", "Show more")) { limit += 80 }
                .buttonStyle(.borderless).appScaledSystemFont(size: 12).padding(.horizontal, 14).padding(.vertical, 8)
        }
    }

    private func progress(_ title: String) -> some View {
        Text(title).appScaledSystemFont(size: 12).foregroundStyle(ParallelCodexVisualStyle.secondaryText)
            .padding(.horizontal, 14).padding(.vertical, 10)
    }
}
