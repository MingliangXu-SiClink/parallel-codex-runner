import SwiftUI

struct ResultAnswerReference: Identifiable, Equatable, Sendable {
    let title: String
    let url: URL
    let isRetired: Bool
    var id: String { url.relativeString }
}

struct ResultAnswerSource: Equatable, Sendable {
    let markdown: String
    let retiredDirectory: String?

    init(_ markdown: String, run: RunSummary, agent: RunAgentSummary) {
        self.markdown = markdown
        if run.workspacesDeleted, agent.workspaceAvailable == false, let root = run.runRoot, !root.isEmpty {
            let slot = String(format: "agent_%03d", agent.agent)
            retiredDirectory = ((root as NSString).appendingPathComponent("workspaces/" + slot) as NSString).standardizingPath
        } else {
            retiredDirectory = nil
        }
    }
}

struct ResultAnswerContent: Equatable, Sendable {
    let excerpt: String
    let references: [ResultAnswerReference]

    init(markdown: String, retiredDirectory: String? = nil) {
        // Use the Markdown parser so examples in code blocks, escaped syntax and reference definitions
        // follow the same CommonMark rules as links in the response.
        guard let text = try? AttributedString(markdown: markdown, options: .init(interpretedSyntax: .full)) else {
            excerpt = String(markdown.prefix(220))
            references = []
            return
        }
        excerpt = String(text.characters.prefix(220)).trimmingCharacters(in: .whitespacesAndNewlines)
        var seen = Set<URL>()
        var links: [ResultAnswerReference] = []
        var retiredLinks: [ResultAnswerReference] = []
        for (target, range) in text.runs[\.link] {
            guard let target, workspaceLinkKind(workspaceLinkReference(target)) == .workspaceFile,
                  seen.insert(target).inserted else { continue }
            let title = String(text[range].characters).trimmingCharacters(in: .whitespacesAndNewlines)
            let path = (target.path as NSString).standardizingPath
            let retired = retiredDirectory.map { path == $0 || path.hasPrefix($0 + "/") } ?? false
            let link = ResultAnswerReference(title: title.isEmpty ? target.lastPathComponent : title,
                                             url: target, isRetired: retired)
            if retired { retiredLinks.append(link) } else { links.append(link) }
        }
        references = links + retiredLinks
    }
}

enum ResultFileKind {
    case archive, folder, code, data, image, document, file

    init(path: String, isDirectory: Bool = false) {
        if isDirectory { self = .folder; return }
        switch (path as NSString).pathExtension.lowercased() {
        case "zip", "tar", "gz", "bz2", "7z", "tgz": self = .archive
        case "swift", "py", "js", "jsx", "ts", "tsx", "rs", "go", "sh", "cpp", "c", "h": self = .code
        case "json", "yaml", "yml", "toml", "csv", "tsv", "xlsx", "parquet": self = .data
        case "png", "jpeg", "jpg", "heic", "gif", "svg", "webp", "tif", "tiff": self = .image
        case "md", "txt", "pdf", "doc", "docx", "rtf": self = .document
        default: self = .file
        }
    }

    var symbol: String {
        switch self {
        case .archive: return "archivebox"
        case .folder: return "folder"
        case .code: return "chevron.left.forwardslash.chevron.right"
        case .data: return "tablecells"
        case .image: return "photo"
        case .document: return "doc.text"
        case .file: return "doc"
        }
    }

    var color: Color {
        switch self {
        case .archive: return .orange
        case .folder: return .blue
        case .code: return .indigo
        case .data: return .purple
        case .image: return .pink
        case .document: return .teal
        case .file: return .secondary
        }
    }
}

struct ResultAnswerSection: View {
    @Environment(\.appLanguage) private var language
    @Environment(\.appTextSize) private var textSize
    let markdown: String
    let content: ResultAnswerContent
    var workspace = ""
    var index: ResultFileIndex?
    let open: (URL) -> Void
    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            if content.references.isEmpty {
                HStack {
                    heading(language.text("最终回复", "Final response"))
                    Spacer()
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(markdown, forType: .string)
                    } label: { Image(systemName: "doc.on.doc") }
                    .buttonStyle(ParallelCodexIconButtonStyle())
                    .accessibilityLabel(language.text("复制回答", "Copy response"))
                    .help(language.text("复制回答", "Copy response"))
                }
                Text(verbatim: content.excerpt).appScaledSystemFont(size: 13)
                    .lineSpacing(2).lineLimit(3).truncationMode(.tail).textSelection(.enabled)
            } else {
                let files = content.references
                HStack {
                    heading(language.text("回答中的文件", "Files in the response"))
                    Spacer()
                    if files.count > 4 {
                        Button(expanded ? language.text("收起", "Show less")
                               : language.text("显示全部 \(files.count)", "Show all \(files.count)")) { expanded.toggle() }
                            .buttonStyle(.borderless).appScaledSystemFont(size: 12)
                    }
                }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 124 * textSize.scale), spacing: 7, alignment: .topLeading)],
                          alignment: .leading, spacing: 7) {
                    ForEach(expanded ? files[...] : files.prefix(4)) { item in tile(item) }
                }
            }
        }
        .padding(.horizontal, 14).padding(.top, 14).padding(.bottom, 12)
        .onChange(of: markdown) { _ in expanded = false }
    }

    private func heading(_ title: String) -> some View {
        Text(title).appScaledSystemFont(size: 14, weight: .semibold).accessibilityAddTraits(.isHeader)
    }

    private func tile(_ item: ResultAnswerReference) -> some View {
        let path = item.url.path
        let prefix = workspace.hasSuffix("/") ? workspace : workspace + "/"
        let relative = !workspace.isEmpty && path.hasPrefix(prefix) ? String(path.dropFirst(prefix.count)) : path
        let folder = item.url.hasDirectoryPath || index?.directories[relative] != nil
        let kind = ResultFileKind(path: path, isDirectory: folder)
        let name = item.url.lastPathComponent
        let ext = item.url.pathExtension.uppercased()
        let subtitle = name != item.title && !name.isEmpty ? name : folder ? language.text("文件夹", "Folder") :
            ext.isEmpty ? language.text("文件", "File") : language.text("\(ext) 文件", "\(ext) file")
        let copyPath = language.text("复制原路径", "Copy original path")
        let retiredText = language.text("工作副本已清理", "Working copy removed")
        return Button {
            if item.isRetired {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(workspaceLinkReference(item.url), forType: .string)
            } else {
                open(item.url)
            }
        } label: {
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Image(systemName: kind.symbol).foregroundStyle(item.isRetired ? .secondary : kind.color)
                        .appScaledSystemFont(size: 17, weight: .medium)
                    Spacer()
                    if item.isRetired { Text(copyPath).appScaledSystemFont(size: 10).foregroundStyle(.secondary) }
                    Image(systemName: item.isRetired ? "doc.on.doc" : "arrow.up.right").appScaledSystemFont(size: 9)
                        .foregroundStyle(ParallelCodexVisualStyle.secondaryText)
                }
                .accessibilityHidden(true).padding(.bottom, 1)
                ViewThatFits(in: .horizontal) {
                    Text(verbatim: item.title).appScaledSystemFont(size: 13, weight: .semibold).fixedSize()
                    Text(verbatim: item.title).appScaledSystemFont(size: 12, weight: .medium)
                        .allowsTightening(true).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                }
                Text(verbatim: item.isRetired ? retiredText : subtitle).appScaledSystemFont(size: 11)
                    .foregroundStyle(ParallelCodexVisualStyle.secondaryText)
                    .lineLimit(1).truncationMode(.middle)
            }
            .padding(10).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .contentShape(RoundedRectangle(cornerRadius: 7))
        }
        .buttonStyle(ResultReferenceButtonStyle())
        .help(item.isRetired ? retiredText + " · " + copyPath : workspaceLinkReference(item.url)).accessibilityLabel(item.title)
        .accessibilityValue(item.isRetired ? retiredText + " · " + copyPath : "")
        .accessibilityHint(item.isRetired ? copyPath : language.text("打开回答中的文件", "Open this response link"))
        .accessibilityIdentifier("result.reference.\(item.id)")
    }
}

private struct ResultReferenceButtonStyle: ButtonStyle {
    @Environment(\.appAccentColor) private var accent
    @State private var hovered = false

    func makeBody(configuration: Configuration) -> some View {
        let shape = RoundedRectangle(cornerRadius: 7)
        configuration.label
            .background(configuration.isPressed ? ParallelCodexVisualStyle.sidebarSelection :
                        hovered ? ParallelCodexVisualStyle.subtleSurface : ParallelCodexVisualStyle.canvas, in: shape)
            .overlay { shape.strokeBorder(hovered ? accent.color.opacity(0.7) : ParallelCodexVisualStyle.separator) }
            .onHover { hovered = $0 }
    }
}
