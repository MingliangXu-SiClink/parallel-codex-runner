import Foundation

enum WorkOperationPresentation {
    static let rowSpacing: CGFloat = 5

    static func displayPath(_ path: String) -> String {
        path.hasPrefix("/") ? path.split(separator: "/").suffix(3).joined(separator: "/") : path
    }
    static func summary(_ operation: WorkOperationRecord, language: AppLanguage) -> String {
        let running = operation.status == .running
        if operation.command == "sleep", operation.kind == .unknown {
            switch operation.status {
            case .running:
                if let until = AgentActivityPresentation.clock(operation.waitUntil) {
                    return language.text("定时等待 · 计划至 \(until)", "Waiting · planned until \(until)")
                }
                return language.text("定时等待 · 截止时间未知", "Waiting · deadline unknown")
            case .completed: return language.text("等待已结束", "Wait ended")
            case .cancelled: return language.text("等待已取消", "Wait cancelled")
            case .failed: return language.text("等待失败", "Wait failed")
            case .unknown: return language.text("等待结果未知", "Wait outcome unknown")
            }
        }
        let target = operation.targets.count == 1
            ? displayPath(operation.targets[0].path) : language.text("\(operation.targets.count) 个文件", "\(operation.targets.count) files")
        let object: String
        let verb: String
        switch operation.kind {
        case .fileRead:
            verb = running ? language.text("正在读取", "Reading") : language.text("已读取", "Read")
            object = target
        case .fileSearch:
            verb = running ? language.text("正在搜索", "Searching") : language.text("已搜索", "Searched")
            object = "\(target) · \(operation.query ?? "")"
        case .directoryList:
            verb = running ? language.text("正在查看", "Listing") : language.text("已查看", "Listed")
            object = target
        case .fileChange:
            let change = operation.targets.count == 1 ? operation.targets[0].change : .update
            switch change {
            case .create: verb = running ? language.text("正在创建", "Creating") : language.text("已创建", "Created")
            case .delete: verb = running ? language.text("正在删除", "Deleting") : language.text("已删除", "Deleted")
            case .rename: verb = running ? language.text("正在重命名", "Renaming") : language.text("已重命名", "Renamed")
            default: verb = running ? language.text("正在修改", "Editing") : language.text("已修改", "Edited")
            }
            object = target
        case .webSearch:
            verb = running ? language.text("正在搜索网页", "Searching the web") : language.text("已搜索网页", "Searched the web")
            object = operation.query ?? ""
        default:
            verb = running ? language.text("正在运行", "Running") : language.text("已运行", "Ran")
            object = TranscriptFormatter.stripShellWrapper(operation.command ?? "")
        }
        let prefix: String
        switch operation.status {
        case .failed:
            switch operation.kind {
            case .fileRead: prefix = language.text("读取失败", "Read failed")
            case .fileSearch, .webSearch: prefix = language.text("搜索失败", "Search failed")
            case .directoryList: prefix = language.text("查看目录失败", "Listing failed")
            case .fileChange: prefix = language.text("文件修改失败", "File change failed")
            default: prefix = language.text("运行失败", "Command failed")
            }
        case .cancelled: prefix = language.text("已取消", "Cancelled")
        case .unknown: prefix = language.text("状态待确认", "Status unknown")
        default: prefix = verb
        }
        var text = prefix + " " + object.replacingOccurrences(of: "\n", with: " ")
        if let ms = operation.durationMs, ms >= 10_000, !running, operation.kind == .command {
            let duration = String(format: "%.1f", Double(ms) / 1_000)
            text += language.text(" · \(duration) 秒", " · \(duration) s")
        }
        if operation.kind == .fileChange, !operation.targets.isEmpty,
           operation.targets.allSatisfy({ $0.added != nil && $0.deleted != nil }) {
            text += " · +\(operation.targets.reduce(0) { $0 + ($1.added ?? 0) }) -\(operation.targets.reduce(0) { $0 + ($1.deleted ?? 0) })"
        }
        return text
    }

    static func rows(_ block: TranscriptBlock, disclosure: TranscriptOperationDisclosure?,
                     language appLanguage: AppLanguage) -> [TranscriptBlock] {
        let expanded = disclosure != nil
        guard let operation = block.operation else {
            guard block.kind == .command else { return [block] }
            let running = block.status == "running" || block.status == "in_progress"
            let failed = block.status == "failed" || block.status == "error"
            var row = block
            let prefix = failed ? appLanguage.text("运行失败", "Command failed")
                : running ? appLanguage.text("正在运行", "Running") : appLanguage.text("已运行", "Ran")
            row.text = prefix + " " + block.text.replacingOccurrences(of: "\n", with: " ")
            row.activityType = expanded ? "legacy_command_expanded" : "legacy_command"
            if !failed { row.status = nil }
            return expanded ? [row, TranscriptBlock(id: block.id + ":details", kind: .activity,
                text: block.text, activityType: "operation_details")] : [row]
        }
        var row = block
        row.text = WorkOperationPresentation.summary(operation, language: appLanguage)
        row.activityType = expanded ? "work_operation_expanded" : "work_operation"
        row.status = nil
        guard expanded, operation.detailsAvailable else { return [row] }
        var detail = operation.command ?? ""
        if !operation.targets.isEmpty {
            let label = operation.kind == .fileRead || operation.kind == .fileChange
                ? appLanguage.text("当前文件：", "Current file: ") : ""
            detail += "\n" + operation.targets.map { label + $0.path }.joined(separator: "\n")
        }
        if let output = disclosure?.output, !output.isEmpty { detail += "\n\n" + output }
        if let error = disclosure?.error { detail += "\n\n" + error }
        // Revalidation must not insert/remove a loading paragraph in an
        // already readable operation, shifting the user's reading position.
        if disclosure?.loading == true, disclosure?.output == nil {
            detail += appLanguage.text("\n\n正在读取输出…", "\n\nLoading output…")
        }
        if let ms = operation.durationMs {
            detail += appLanguage.text("\n耗时：", "\nDuration: ")
                + String(format: "%.2f s", Double(ms) / 1_000)
        }
        if let exit = operation.exitCode { detail += appLanguage.text("\n退出码：\(exit)", "\nExit code: \(exit)") }
        var result = [row, TranscriptBlock(id: block.id + ":details", kind: .activity,
            text: detail.trimmingCharacters(in: .whitespacesAndNewlines), activityType: "operation_details")]
        if disclosure?.error != nil {
            result.append(TranscriptBlock(id: block.id + ":retry", kind: .activity,
                text: appLanguage.text("重新加载", "Retry"), activityType: "operation_retry"))
        }
        return result
    }

    static func icon(_ kind: WorkOperationKind) -> String {
        switch kind {
        case .fileRead: "book"
        case .fileSearch, .webSearch: "magnifyingglass"
        case .directoryList: "folder"
        case .fileChange: "pencil"
        default: "terminal"
        }
    }

    static func icon(_ operation: WorkOperationRecord) -> String {
        operation.kind == .unknown && operation.command == "sleep" ? "clock" : icon(operation.kind)
    }
}
