import AppKit
import SwiftUI
import UniformTypeIdentifiers

@MainActor
struct OrcaComposer {
    struct Choice: Encodable, Equatable {
        let value: String
        let label: String
    }

    struct Option: Encodable, Equatable {
        struct Kind: Encodable, Equatable {
            let type = "select"
            let currentValue: String
            let choices: [Choice]
        }

        let id: String
        let label: String
        let category: String
        let kind: Kind
        let valueSource = "applied"
        let transport = "agent-session"
        let settable: Bool
    }

    struct State: Encodable, Equatable {
        struct Workspace: Encodable, Equatable {
            let name, path: String
            let machine: String?
        }
        let scope: String
        let workspace: Workspace?
        let continuationLabel: String?
        let text: String
        let selection: PromptEditorSelection?
        let placeholder: String
        let settingsTitle: String
        let settingsDetail: String
        let executionGeneration: Int
        let canConfigure: Bool
        let execution: ExecutionPanel?
        let options: [Option]
        let notice: String?
        let actions: [Choice]
        let readOnly: Bool
        let canSubmit: Bool
        let stopsRun: Bool
        let stopDisabled: Bool
        let stopping: Bool
        let focusSequence: Int
    }

    let model: AppModel
    let runState: ConversationRunState

    var scope: String { model.promptDraftContext }

    private var readOnly: Bool { model.visibleDeletedConversation != nil || model.isViewingEarlierConversationTurn }
    var acceptsText: Bool { !readOnly && !scope.isEmpty }
    var acceptsDictation: Bool { acceptsText }

    private var controls: [Choice] {
        let l = model.appLanguage
        var choices: [Choice] = []
        func add(_ action: String, _ label: String) { choices.append(.init(value: action, label: label)) }
        if let record = model.visibleDeletedConversation {
            add("restore/" + record.id.uuidString, l.text("恢复对话", "Restore conversation"))
            return choices
        }
        let run = model.activeRun?.runId ?? ""
        if model.isViewingEarlierConversationTurn {
            add("latestTurn/" + run, l.text("打开最新一轮", "Open latest turn"))
            return choices
        }
        if let submission = runState.pendingPromptSubmission {
            let id = "/" + submission.commandID
            let canEdit = model.prompt.isEmpty || model.prompt == submission.prompt
            if submission.status == .awaitingConfirmation {
                if canEdit { add("cancelStorage" + id, l.text("返回编辑", "Return to draft")) }
                add("confirmStorage" + id, l.text("确认并继续", "Confirm and continue"))
            } else if submission.needsConnectionRecovery {
                add("computers" + id, l.text("连接设置", "Connection settings"))
            } else if submission.status == .openingFailed {
                add("latestWorkspace/" + run, l.text("查看最近任务", "View recent task"))
            }
            if submission.allowsManualRecovery {
                if canEdit { add("edit" + id, l.text("编辑", "Edit")) }
                add("retry" + id, l.text("重试", "Retry"))
            }
        }
        switch model.promptComposerRecoveryAction {
        case .openLatestWorkspaceTurn:
            if !choices.contains(where: { $0.value == "latestWorkspace/" + run }) {
                add("latestWorkspace/" + run, l.text("查看工作区当前任务", "View workspace task"))
            }
        case .openLatestConversationTurn: add("latestTurn/" + run, l.text("打开最新一轮", "Open latest turn"))
        case .discardCurrentTurn: add("discard/" + run, l.text("丢弃本轮…", "Discard turn…"))
        case .startNewConversation: add("new/" + run, l.text("新建对话", "New conversation"))
        case nil: break
        }
        if model.queueIssue != nil { add("clearQueue/" + model.followUpQueueContext, l.text("关闭队列提示", "Dismiss queue notice")) }
        if let context = model.currentRunOperationContext(), runState.runOperationIssues[context.key] != nil {
            add("clearRun/" + run, l.text("关闭任务提示", "Dismiss task notice"))
        }
        return choices
    }

    var state: State { makeState(showExecution: false) }

    func makeState(showExecution: Bool) -> State {
        let canSubmit = !readOnly && model.promptSubmissionContextAvailable
            && (runState.pendingPromptSubmission == nil || model.shouldDeferPrompt)
        let candidates = ExecutionStage.candidates
        let synthesis = ExecutionStage.synthesis
        let settingsTitle = "\(candidates.title(model.appLanguage)) × \(model.settings.effectiveAgentCount) · \(synthesis.title(model.appLanguage)) × \(synthesis.displayedSettings(in: model).synthesisAgents)"
        let notice: String?
        if let submission = runState.pendingPromptSubmission {
            notice = promptSubmissionDetail(submission, language: model.appLanguage)
        } else if model.promptComposerContextIsRelevant, !model.promptSubmissionContextAvailable {
            notice = model.promptComposerContextText
        } else {
            notice = nil
        }
        let workspace = model.selectedWorkspace.map {
            State.Workspace(name: $0.name, path: $0.path, machine: model.selectedMachine?.name)
        }
        let notices = [model.visibleDeletedConversation != nil ? model.appLanguage.text("此对话已删除", "This conversation was deleted") : nil,
            model.isViewingEarlierConversationTurn ? model.appLanguage.text("较早的对话轮次", "Earlier turn") : nil,
            notice, model.queueIssue, model.currentRunOperationContext().flatMap { runState.runOperationIssues[$0.key]?.message }]
            .compactMap { $0 }
        return State(scope: scope, workspace: workspace, continuationLabel: model.promptComposerContinuationLabel,
            text: model.prompt, selection: model.promptSelectionsByContext[scope],
            placeholder: model.promptComposerPlaceholder, settingsTitle: settingsTitle,
            settingsDetail: ComposerExecutionConfigurationSummary.description(in: model),
            executionGeneration: model.workspaceContextGeneration, canConfigure: canConfigure,
            execution: showExecution && canConfigure ? executionPanel : nil,
            options: executionOptions, notice: notices.isEmpty ? nil : notices.joined(separator: "\n"),
            actions: controls, readOnly: readOnly,
            canSubmit: canSubmit, stopsRun: stopsRun, stopDisabled: !canStop,
            stopping: model.activeRun?.normalizedStatus == "stopping",
            focusSequence: model.promptFocusRequestSequence)
    }

    private var executionOptions: [Option] {
        let stage = ExecutionStage.candidates
        let language = model.appLanguage
        let current = stage.displayedSettings(in: model)
        let modelID = stage.modelSelection(in: model)
        guard !modelID.isEmpty else { return [] }
        let settable = !runState.isRunOperationInProgress && current.agentSpecs.isEmpty
        let models = stage.modelChoices(in: model).map {
            Choice(value: $0.value, label: codexModelDisplayName($0.label))
        }
        var options = [Option(id: "model", label: language.text("模型", "Model"), category: "model",
            kind: .init(currentValue: modelID, choices: models), settable: settable)]
        if let supported = stage.options(in: model), !supported.efforts.isEmpty {
            let effort = current.effort.isEmpty ? concreteEffort(supported.effectiveEffort) : current.effort
            let choices = supported.efforts.filter { !$0.value.isEmpty }.map {
                Choice(value: $0.value, label: localizedCodexEffortLabel($0.value, language: language))
            }
            if !effort.isEmpty, !choices.isEmpty {
                options.append(Option(id: "effort", label: language.text("推理强度", "Effort"),
                    category: "thought_level", kind: .init(currentValue: effort, choices: choices), settable: settable))
            }
        }
        let speeds = RunFastMode.choices(for: modelID, catalog: model.codexModelCatalog)
        if speeds.count > 1 {
            options.append(Option(id: "serviceTier", label: language.text("速度", "Speed"),
                category: "model_config", kind: .init(currentValue: Self.tier(for: current.fast),
                    choices: speeds.map { Choice(value: Self.tier(for: $0), label: $0.title(language: language)) }),
                settable: settable))
        }
        return options
    }

    private static func tier(for speed: RunFastMode) -> String {
        switch speed {
        case .off: "default"
        case .on: "priority"
        case .ultrafast: "ultrafast"
        }
    }

    func setOption(_ id: String, value: String, scope expectedScope: String) async -> [Option]? {
        guard scope == expectedScope,
              executionOptions.first(where: { $0.id == id && $0.settable })?.kind.choices.contains(
                where: { $0.value == value }) == true else { return nil }
        let edit: ExecutionConfigurationEdit
        switch id {
        case "model": edit = .model(value)
        case "effort": edit = .effort(value)
        case "serviceTier":
            guard let speed = RunFastMode.allCases.first(where: { Self.tier(for: $0) == value }) else { return nil }
            edit = .fast(speed)
        default: return nil
        }
        let context = ExecutionEditContext(model)
        guard await model.editExecutionConfiguration(edit, stage: .candidates, context: context),
              scope == expectedScope, ExecutionEditContext(model) == context else { return nil }
        return executionOptions
    }

    private var stopsRun: Bool {
        model.isViewingLatestWorkspaceRun && model.isViewingLatestConversationTurn
            && !model.isComposingNewConversation && model.activeRun?.isWorking == true
    }

    private var canStop: Bool {
        model.daemonOnline && !runState.isRunOperationInProgress
            && runState.pendingAgentSelection == nil && !model.remoteTurnTransitionInProgress
    }

    func updateDraft(_ text: String, scope expectedScope: String, selection: PromptEditorSelection?) {
        guard scope == expectedScope else { return }
        let selection = selection.map { value in
            let range = value.range(in: text)
            return PromptEditorSelection(location: range.location, length: range.length)
        }
        let changedSelection = selection != nil && model.promptSelectionsByContext[scope] != selection
        if changedSelection { model.promptSelectionsByContext[scope] = selection }
        if model.prompt != text {
            model.updatePrompt(text)
        } else if changedSelection {
            model.rememberPromptDraft()
        }
    }

    func perform(_ action: String, text: String?, scope expectedScope: String, window: NSWindow?) async -> String? {
        guard scope == expectedScope else { return nil }
        if action.contains("/") {
            guard controls.contains(where: { $0.value == action }) else { return nil }
            let parts = action.split(separator: "/", maxSplits: 1, omittingEmptySubsequences: false)
            let id = String(parts[1])
            switch parts[0] {
            case "restore":
                if let record = model.visibleDeletedConversation {
                    do { try model.restoreDeletedConversation(record) }
                    catch { model.errorMessage = model.appLanguage.userMessage(for: error) }
                }
            case "cancelStorage": model.cancelStorageUsage(expectedCommandID: id)
            case "confirmStorage": await model.confirmStorageUsage(expectedCommandID: id)
            case "computers": model.showAppSettings(.computers)
            case "edit": model.editPendingPrompt()
            case "retry": await model.retryPendingPrompt()
            case "latestWorkspace": await model.openLatestWorkspaceConversation()
            case "latestTurn": await model.openLatestSelectedConversationTurn()
            case "new": await model.beginNewConversation()
            case "clearQueue": model.queueIssue = nil
            case "clearRun":
                if let context = model.currentRunOperationContext() { runState.runOperationIssues.removeValue(forKey: context.key) }
            case "discard":
                guard let window else { return nil }
                let alert = NSAlert()
                alert.messageText = model.appLanguage.text("丢弃本轮任务？", "Discard this turn?")
                alert.addButton(withTitle: model.appLanguage.text("取消", "Cancel"))
                alert.addButton(withTitle: model.appLanguage.text("丢弃本轮", "Discard turn"))
                guard await alert.beginSheetModal(for: window) == .alertSecondButtonReturn, scope == expectedScope,
                      controls.contains(where: { $0.value == action }) else { return nil }
                await model.discardCurrentRun()
            default: return nil
            }
            return nil
        }
        guard !readOnly, !scope.isEmpty else { return nil }
        switch action {
        case "send":
            guard let text else { return nil }
            updateDraft(text, scope: expectedScope, selection: nil)
            guard model.canSubmitPrompt else { return nil }
            if model.promptSubmissionStopsRemainingAgents {
                let context = ExecutionEditContext(model)
                guard let window else { return nil }
                let alert = NSAlert()
                alert.messageText = model.appLanguage.text("停止其他 Agent 并继续？", "Stop the remaining Agents and continue?")
                alert.informativeText = model.appLanguage.text(
                    "将采用当前结果，停止尚未完成的 Agent，并从该结果继续。",
                    "This uses the selected result, stops unfinished Agents, and continues from that result.")
                alert.addButton(withTitle: model.appLanguage.text("取消", "Cancel"))
                alert.addButton(withTitle: model.appLanguage.text("停止并继续", "Stop & Continue"))
                guard await alert.beginSheetModal(for: window) == .alertSecondButtonReturn,
                      scope == expectedScope, model.prompt == text,
                      ExecutionEditContext(model) == context, model.canSubmitPrompt else { return nil }
            }
            await model.submitPrompt()
        case "stop":
            guard stopsRun, canStop else { return nil }
            await model.stopCurrentRun()
        case "attachment":
            guard let window else { return nil }
            let panel = NSOpenPanel()
            panel.allowedContentTypes = [.plainText, .text]
            guard await panel.beginSheetModal(for: window) == .OK,
                  scope == expectedScope, let url = panel.url else { return nil }
            model.importPromptFile(url)
        case "previous": model.navigatePromptHistory(-1)
        case "next": model.navigatePromptHistory(1)
        default: break
        }
        return scope == expectedScope ? model.prompt : nil
    }
}

func promptSubmissionPresentation(
    _ rawStatus: String,
    language: AppLanguage,
    needsConnectionRecovery: Bool = false,
    errorCode: String? = nil
) -> (title: String, icon: String, color: Color)? {
    if needsConnectionRecovery {
        return (language.text("请重新连接设备", "Reconnect the device"), "link", .orange)
    }
    if errorCode == "prompt_destination_conflict" {
        return (language.text("任务身份校验失败", "Task identity check failed"), "exclamationmark.shield", .red)
    }
    switch rawStatus {
    case PromptSubmissionStatus.awaitingConfirmation.rawValue:
        return (language.text("等待容量确认，尚未开始下一轮", "Storage confirmation needed; next turn not started"),
                "externaldrive.badge.exclamationmark", .orange)
    case PromptSubmissionStatus.failed.rawValue:
        return (
            language.text("发送失败", "Could not submit"),
            "exclamationmark.circle.fill",
            .red
        )
    default:
        return nil
    }
}

func promptSubmissionDetail(
    _ submission: PersistedPromptSubmission,
    language: AppLanguage
) -> String? {
    if submission.status == .awaitingConfirmation {
        if let storage = submission.storageEstimate {
            let total = storage.total ?? storage.totalBytes.map { ByteCountFormatter.string(fromByteCount: Int64($0), countStyle: .binary) }
            let free = storage.free ?? storage.freeBytes.map { ByteCountFormatter.string(fromByteCount: Int64($0), countStyle: .binary) }
            if let total, let free {
                if storage.fits == false {
                    return language.text(
                        "预计需要 \(total)，当时可用 \(free)，空间不足。原消息尚未启动；腾出空间后可重新检查。",
                        "Estimated \(total); \(free) available at the check, which is insufficient. Your message has not started; free space before checking again.")
                }
                let threshold = storage.warningThreshold ?? storage.warningThresholdBytes.map {
                    ByteCountFormatter.string(fromByteCount: Int64($0), countStyle: .binary)
                }
                if storage.fits == true, let threshold {
                    return language.text(
                        "预计需要 \(total)，超过 \(threshold) 的容量确认阈值。当时可用 \(free)，空间足够。原消息尚未启动，确认后将重新检查容量并继续。",
                        "Estimated \(total), above the \(threshold) storage confirmation threshold. \(free) was available, which is sufficient. Your message has not started; confirmation rechecks storage before continuing.")
                }
                return language.text(
                    "预计需要 \(total)，当时可用 \(free)。原消息未启动下一轮，确认后将重新检查容量。",
                    "Estimated \(total); \(free) available at the check. No next turn was started. Confirmation rechecks storage."
                )
            }
        }
        return language.text(
            "下一轮需要较多本机空间，尚未启动。原消息和续问来源已保留，确认后才会继续。",
            "The next turn needs substantial local storage and has not started. The original message and source are retained until you confirm."
        )
    }
    if submission.status == .openingFailed {
        if submission.errorCode == "prompt_destination_conflict" {
            return language.text("原消息和任务记录已保留。目标身份不一致，后续消息未继续执行。",
                "The original message and task record are retained. Their identities do not match; later messages have not been dispatched.")
        }
        return language.text(
            submission.needsConnectionRecovery ? "消息已发送。重新连接设备后将自动打开。"
                : "消息已发送，任务记录已保留。可以在最近任务中查看。",
            submission.needsConnectionRecovery ? "Your message was sent. It will open after the device reconnects."
                : "Your message was sent and its task record is retained. You can view it in recent tasks."
        )
    }
    if submission.needsConnectionRecovery {
        return language.text(
            submission.allowsManualRecovery ? "请重新连接设备，消息内容仍保留。"
                : "接收状态尚未确认，内容已保留。重新连接设备后将自动确认。",
            submission.allowsManualRecovery ? "Reconnect the device. Your message is retained."
                : "Receipt is not yet confirmed. Your message is retained and will be checked after reconnection."
        )
    }
    if !submission.allowsManualRecovery {
        if submission.status == .receiptUnresolved {
            return language.text(
                "暂时无法确认接收，已暂停再次发送。应用会在后台核对原消息。",
                "Delivery cannot be confirmed yet. Sending is held while the app checks the original message in the background."
            )
        }
        if submission.presentationStatus == .failed && !submission.resumesAutomatically {
            return language.text("暂时无法确认消息是否送达。", "Message delivery could not be confirmed.")
        }
        return nil
    }
    switch submission.errorCode {
    case "finalization_blocked":
        return language.text("上一轮的结果尚未安全保存，消息内容仍保留。",
                             "The previous result has not been saved safely. Your message is retained.")
    case "workspace_unavailable", "workspace_not_found":
        return language.text("工作区目前不可用，消息内容仍保留。",
                             "The workspace is unavailable. Your message is retained.")
    case "unknown_action", "unsupported_action", "incompatible_protocol":
        return language.text("请更新应用和连接设备上的服务，消息内容仍保留。",
                             "Update the app and the connected device's service. Your message is retained.")
    default:
        return language.text("消息尚未发送，内容仍保留。可以编辑后再发送。",
                             "The message was not sent and is retained. You can edit it and send again.")
    }
}
