import Foundation

enum AgentFileStatus: String, CaseIterable, Identifiable, Sendable {
    case added = "A", modified = "M", deleted = "D", renamed = "R", copied = "C", typeChanged = "T", unmerged = "U"
    var id: Self { self }

    func title(_ language: AppLanguage) -> String {
        switch self {
        case .added: return language.text("新增", "Added")
        case .modified: return language.text("修改", "Modified")
        case .deleted: return language.text("删除", "Deleted")
        case .renamed: return language.text("重命名", "Renamed")
        case .copied: return language.text("复制", "Copied")
        case .typeChanged: return language.text("类型变更", "Type changed")
        case .unmerged: return language.text("冲突", "Unmerged")
        }
    }
}

struct AgentFileChange: Identifiable, Equatable, Hashable, Sendable {
    let status: String
    let path: String

    var id: String { "\(status)\u{1f}\(path)" }

    var category: AgentFileCategory { AgentFileCategory.classify(path) }

    var displayPath: (name: Substring, directory: Substring) {
        guard let slash = path.lastIndex(where: { $0 == "/" || $0 == "\\" }) else {
            return (path[...], "")
        }
        return (path[path.index(after: slash)...], path[..<slash])
    }
}

struct ResultDirectory: Sendable {
    var folders: [String] = []
    var files: [AgentFileChange] = []
    var fileCount = 0

    static func parent(of folder: String) -> String {
        folder.lastIndex(of: "/").map { String(folder[..<$0]) } ?? ""
    }
}

/// Both the folder browser and random access into the archived patch use this immutable index.
final class ResultFileIndex: Sendable {
    let id = UUID()
    let groups: [AgentFileCategory: [AgentFileChange]]
    let statusCounts: [AgentFileStatus: Int]
    let directories: [String: ResultDirectory]
    let initialDirectory: String
    let paths: [String]
    let ordinals: [String: Int]
    let statusHeaderBytes: Int

    init(_ changes: [AgentFileChange]) {
        groups = Dictionary(grouping: changes, by: \.category)
        var tree: [String: ResultDirectory] = ["": ResultDirectory()]
        for file in changes {
            let folder = file.displayPath.directory.replacingOccurrences(of: "\\", with: "/")
                .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            tree[folder, default: ResultDirectory()].files.append(file)
        }
        // Count and connect directories once per distinct path, including intermediate folders.
        for (folder, node) in Array(tree) {
            guard !node.files.isEmpty else { continue }
            var path = folder
            while true {
                tree[path, default: ResultDirectory()].fileCount += node.files.count
                if path.isEmpty { break }
                path = ResultDirectory.parent(of: path)
            }
        }
        for path in Array(tree.keys) where !path.isEmpty {
            tree[ResultDirectory.parent(of: path)]?.folders.append(path)
        }
        for path in Array(tree.keys) {
            tree[path]?.folders.sort { $0.localizedStandardCompare($1) == .orderedAscending }
        }
        directories = tree
        var root = ""
        while let node = tree[root], node.files.isEmpty, node.folders.count == 1 { root = node.folders[0] }
        initialDirectory = root
        statusCounts = changes.reduce(into: [:]) { counts, file in
            if let status = AgentFileStatus(rawValue: file.status) { counts[status, default: 0] += 1 }
        }
        paths = changes.map(\.path)
        ordinals = Dictionary(paths.enumerated().map { ($0.element, $0.offset) }, uniquingKeysWith: min)
        statusHeaderBytes = changes.reduce(0) { $0 + $1.status.utf8.count + 2 + $1.path.utf8.count + 1 }
    }

    func matches(_ query: String, status: AgentFileStatus? = nil) throws -> [AgentFileCategory: [AgentFileChange]] {
        var matches: [AgentFileCategory: [AgentFileChange]] = [:]
        for (category, files) in groups {
            for (offset, file) in files.enumerated() {
                if offset.isMultiple(of: 128) { try Task.checkCancellation() }
                if let status, file.status != status.rawValue { continue }
                if query.isEmpty || file.path.localizedStandardContains(query) { matches[category, default: []].append(file) }
            }
        }
        return matches
    }
}

enum AgentFileCategory: String, CaseIterable, Identifiable {
    case project, generated, runtime
    var id: Self { self }

    static func classify(_ path: String) -> Self {
        let components = path.replacingOccurrences(of: "\\", with: "/")
            .lowercased().split(separator: "/").map(String.init)
        let directories = Set(components.dropLast())
        let name = components.last ?? ""
        if !directories.isDisjoint(with: ["node_modules", ".venv", "venv", "dist", "build", ".build", ".next", ".nuxt", "__pycache__", ".gradle", "deriveddata"])
            || name.hasSuffix(".pyc") || name.hasSuffix(".map") {
            return .generated
        }
        if !directories.isDisjoint(with: [".local", "logs", ".cache", ".pytest_cache"])
            || [".log", ".sqlite", ".sqlite3", ".db", "-wal", "-shm", ".pid"].contains(where: name.hasSuffix) {
            return .runtime
        }
        return .project
    }

    func title(_ language: AppLanguage) -> String {
        switch self {
        case .project: return language.text("源码与文档", "Source & documents")
        case .generated: return language.text("构建与依赖", "Build & dependencies")
        case .runtime: return language.text("运行数据与日志", "Runtime data & logs")
        }
    }
}

struct AgentDiffSummary: Equatable, Sendable {
    let changes: [AgentFileChange]
    let index: ResultFileIndex
    let totalFiles: Int
    let truncated: Bool
    let unavailable: Bool

    init(
        changes: [AgentFileChange] = [],
        totalFiles: Int? = nil,
        truncated: Bool = false,
        unavailable: Bool = false
    ) {
        self.changes = changes
        self.index = ResultFileIndex(changes)
        self.totalFiles = max(changes.count, totalFiles ?? changes.count)
        self.truncated = truncated
        self.unavailable = unavailable
    }

    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.index === rhs.index || (lhs.totalFiles == rhs.totalFiles && lhs.truncated == rhs.truncated
            && lhs.unavailable == rhs.unavailable && lhs.changes == rhs.changes)
    }

    static func headerChanges(in text: String) -> [AgentFileChange] {
        let end = text.range(of: "\n\n")?.lowerBound ?? text.endIndex
        return text[..<end].split(separator: "\n").compactMap(parseFileChange)
    }

    static func parse(_ text: String) -> AgentDiffSummary {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty
            || trimmed == "No workspace changes."
            || trimmed == "No file changes." {
            return AgentDiffSummary()
        }

        let headerEnd = text.range(of: "\n\n")?.lowerBound
        let changes = text[..<(headerEnd ?? text.endIndex)].split(separator: "\n").compactMap(parseFileChange)
        let totalFiles = parseTotalFileCount(text) ?? changes.count
        return AgentDiffSummary(
            changes: changes,
            totalFiles: totalFiles,
            truncated: headerEnd == nil || totalFiles > changes.count
        )
    }

    private static func parseFileChange(_ line: Substring) -> AgentFileChange? {
        guard line.count >= 4 else { return nil }
        let status = String(line.prefix(1))
        guard AgentFileStatus(rawValue: status) != nil,
              line.dropFirst().hasPrefix("  ") else { return nil }
        let path = line.dropFirst(3).trimmingCharacters(in: .whitespaces)
        guard !path.isEmpty else { return nil }
        return AgentFileChange(status: status, path: path)
    }

    private static func parseTotalFileCount(_ text: String) -> Int? {
        for line in text.split(separator: "\n") {
            let words = line.split(whereSeparator: \.isWhitespace)
            guard words.count >= 3,
                  let count = Int(words[0]),
                  words[1] == "file" || words[1] == "files",
                  words[2].hasPrefix("changed") else { continue }
            return count
        }
        return nil
    }
}
