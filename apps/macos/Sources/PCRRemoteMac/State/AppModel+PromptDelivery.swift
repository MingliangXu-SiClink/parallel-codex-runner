import Foundation

struct PromptDeliveryTask {
    let commandID: String
    let task: Task<Void, Never>
}

@MainActor
extension AppModel {
    func submitPrompt() async {
        let originalDraft = prompt
        let value = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty, let workspace = selectedWorkspace else { return }
        let plan = promptSubmissionPlan
        guard canSubmitPrompt else {
            if !plan.isAvailable { errorMessage = plan.contextText(language: appLanguage) }
            return
        }
        let preparationKey = "\(currentMachineContextID):\(workspace.workspaceId):\(selectedConversationID ?? ""):\(originalDraft)"
        guard promptPreparationContexts.insert(preparationKey).inserted else { return }
        defer { promptPreparationContexts.remove(preparationKey) }

        if shouldDeferPrompt {
            await saveDeferredPrompt(value, originalDraft: originalDraft)
            return
        }

        if plan == .enqueue {
            let target = client.currentTarget()
            let sessionID = settings.resumeSessionID
            if await enqueueFollowUp(value) {
                await recordPromptHistory(value, workspaceID: workspace.workspaceId,
                                          sessionID: sessionID, target: target)
            }
            return
        }
        let sourceRunID: String?
        let sourceAgent: Int?
        switch plan {
        case .continueFrom(let runID, let agent, _, _):
            sourceRunID = runID
            sourceAgent = agent
        case .start:
            sourceRunID = nil
            sourceAgent = nil
        case .loading, .enqueue, .blocked:
            return
        }
        guard let snapshot = settingsWithConcreteModelsForNewPrompt(plan.settingsForSubmission(settings, run: activeRun)) else { return }
        let target = client.currentTarget()
        let resumesConversation = sourceAgent != nil
            || usableResumeSessionID(snapshot.resumeSessionID) != nil
        let optimisticHistory = resumesConversation
            ? (activeRun == nil ? resumeHistory : conversationHistory(for: sourceAgent))
            : []
        let submission = PersistedPromptSubmission(
            id: UUID().uuidString.lowercased(),
            machineID: target.machineID,
            workspaceID: workspace.workspaceId,
            prompt: value,
            settings: snapshot,
            sourceRunID: sourceRunID,
            sourceAgent: sourceAgent,
            resumeSessionID: snapshot.resumeSessionID,
            confirmLargeRun: false,
            attempt: 0,
            status: .pending,
            error: "",
            receiptUncertain: false,
            conversationID: selectedConversationID,
            workspacePath: workspace.path,
            chatGPTContext: isStartingImportedChatGPTConversation ? selectedChatGPTContext : nil
        )
        guard promptOutboxByWorkspace[submission.contextKey] == nil else { return }
        promptOutboxByWorkspace[submission.contextKey] = submission
        guard await desktopStateStore.recordPromptSubmission(submission) else {
            promptOutboxByWorkspace.removeValue(forKey: submission.contextKey)
            if isPromptSubmissionVisible(submission) {
                errorMessage = appLanguage.text(
                    "暂时无法保存消息，内容仍在输入框中。请检查本机可用空间。",
                    "The message could not be saved. Your draft is unchanged. Check this Mac's available storage."
                )
            }
            return
        }
        if isPromptSubmissionVisible(submission) {
            pendingPromptSubmission = submission
            if prompt == originalDraft { updatePrompt("") }
        }
        submitPendingPrompt(submission, optimisticHistory: optimisticHistory)
    }

    @discardableResult
    func submitPendingPrompt(
        _ submission: PersistedPromptSubmission,
        optimisticHistory: [ResumeHistoryEntry]? = nil
    ) -> Task<Void, Never>? {
        let submissionKey = submission.contextKey
        let commandID = submission.commandID
        if let active = promptSubmissionTasks[submissionKey] {
            if active.commandID == commandID { return active.task }
            active.task.cancel()
        }
        guard let target = requestTarget(for: submission.machineID) else { return nil }
        let recovery = promptReceiptRecovery
        let task = Task { [weak self] in
            defer {
                if self?.promptSubmissionTasks[submissionKey]?.commandID == commandID {
                    self?.promptSubmissionTasks[submissionKey] = nil
                }
            }
            var attempts = DeliveryAttempts()
            while !Task.isCancelled {
                let revision = recovery.revision(for: target.machineID)
                // An unresolved receipt can outlive its window. Keep the model
                // alive for a request, never for the whole retry loop.
                guard let next = await self?.deliverPrompt(
                    submission, target: target, history: optimisticHistory, attempts: &attempts
                ) else { return }
                switch next {
                case .reconcile(let delay):
                    await recovery.wait(delay, on: target.machineID, since: revision)
                case .retry(let delay):
                    try? await Task.sleep(for: delay)
                }
            }
        }
        promptSubmissionTasks[submissionKey] = PromptDeliveryTask(commandID: commandID, task: task)
        return task
    }

    private struct DeliveryAttempts {
        var transientFailures = 0
        var unsupportedLookups = 0
    }

    private enum NextAttempt {
        case reconcile(Duration)
        case retry(Duration)
    }

    private func deliverPrompt(
        _ submission: PersistedPromptSubmission,
        target: PcrdRequestTarget,
        history: [ResumeHistoryEntry]?,
        attempts: inout DeliveryAttempts
    ) async -> NextAttempt? {
        let key = submission.contextKey
        guard let current = promptOutboxByWorkspace[key], current.commandID == submission.commandID else { return nil }
        do {
            var recovered: RunStartResponse?
            if current.requiresReceiptLookup {
                let receipt: PromptCommandReceipt?
                do {
                    receipt = try await promptCommandReceipt(current, target: target)
                } catch PcrdClientError.remote(let code, _) where ["unknown_action", "unsupported_action"].contains(code) {
                    receipt = nil
                }
                guard !Task.isCancelled, promptOutboxByWorkspace[key]?.commandID == submission.commandID else { return nil }
                let decision = try PromptReceiptDecision.resolve(
                    receipt, for: current, unsupportedCount: attempts.unsupportedLookups
                )
                attempts.unsupportedLookups = receipt == nil ? attempts.unsupportedLookups + 1 : 0
                switch decision {
                case .useResult(let result):
                    recovered = result
                case .sendOriginal:
                    break
                case .reject(let receipt):
                    recordRejectedPromptReceipt(receipt, submission: current)
                    return nil
                case .wait(let held, let delay):
                    savePromptSubmission(held)
                    return .reconcile(delay)
                }
            } else {
                guard try await prepareFirstAttempt(current, target: target) else { return nil }
            }
            let response: RunStartResponse
            if let recovered {
                response = recovered
            } else {
                response = try await sendOriginalPrompt(submission, target: target)
            }
            guard !Task.isCancelled, promptOutboxByWorkspace[key]?.commandID == submission.commandID else { return nil }
            try await handlePromptResponse(response, for: submission, target: target, optimisticHistory: history)
            return nil
        } catch {
            guard !Task.isCancelled, promptOutboxByWorkspace[key]?.commandID == submission.commandID else { return nil }
            return recordDeliveryFailure(error, for: current, attempts: &attempts)
        }
    }

    private func prepareFirstAttempt(
        _ current: PersistedPromptSubmission, target: PcrdRequestTarget
    ) async throws -> Bool {
        let submissionKey = current.contextKey
        let commandID = current.commandID
        // Persist the receipt store before this command can run.
        // Reuse capabilities cached on connect/select/refresh so a
        // submission does not wait on a serial system.capabilities
        // roundtrip; refresh only when the cache is missing or came
        // from a pre-receipt daemon (nil commandReceiptStoreId).
        var capabilities = try await verifiedSystemCapabilities(
            forceRefresh: false, target: target
        )
        if capabilities.commandReceiptStoreId == nil {
            capabilities = try await verifiedSystemCapabilities(
                forceRefresh: true, target: target
            )
        }
        guard !Task.isCancelled,
              promptOutboxByWorkspace[submissionKey]?.commandID == commandID else { return false }
        var attempting = current
        attempting.receiptUncertain = true
        attempting.firstAttemptAt = current.firstAttemptAt ?? Date()
        attempting.receiptStoreID = capabilities.commandReceiptStoreId
        guard await desktopStateStore.recordPromptSubmission(attempting),
              !Task.isCancelled,
              promptOutboxByWorkspace[submissionKey]?.commandID == commandID else { return false }
        promptOutboxByWorkspace[submissionKey] = attempting
        return true
    }

    private func sendOriginalPrompt(
        _ submission: PersistedPromptSubmission, target: PcrdRequestTarget
    ) async throws -> RunStartResponse {
        if let runID = submission.sourceRunID,
           let agent = submission.sourceAgent {
            return try await requestContinuation(
                runID: runID,
                agent: agent,
                prompt: submission.prompt,
                settings: submission.settings,
                confirmLargeRun: submission.confirmLargeRun,
                commandID: submission.commandID,
                target: target
            )
        }
        return try await requestStartRun(
            workspaceID: submission.workspaceID,
            prompt: submission.prompt,
            settings: submission.settings,
            confirmLargeRun: submission.confirmLargeRun,
            commandID: submission.commandID,
            target: target,
            chatGPTContext: submission.chatGPTContext
        )
    }

    private func handlePromptResponse(
        _ response: RunStartResponse,
        for submission: PersistedPromptSubmission,
        target: PcrdRequestTarget,
        optimisticHistory: [ResumeHistoryEntry]?
    ) async throws {
        let submissionKey = submission.contextKey
        if response.status == "confirmation_required" {
            var waiting = promptOutboxByWorkspace[submissionKey] ?? submission
            waiting.status = .awaitingConfirmation
            waiting.receiptUncertain = false
            waiting.storageEstimate = response.storage
            waiting.error = response.message
                ?? "This run needs more disk space than usual."
            savePromptSubmission(waiting)
            return
        }
        guard let acceptedRunID = response.runId ?? response.run?.runId else {
            throw PcrdClientError.invalidResponse
        }
        var acceptedSubmission = promptOutboxByWorkspace[submissionKey] ?? submission
        acceptedSubmission.status = .opening
        acceptedSubmission.error = ""
        acceptedSubmission.errorCode = nil
        acceptedSubmission.retryRequiresNewCommandID = nil
        acceptedSubmission.receiptUncertain = false
        let acceptedResult = PersistedAcceptedPromptResult(
            submission: acceptedSubmission,
            runID: acceptedRunID,
            continuedSessionID: response.continuedFrom?.sessionId ?? "",
            workspaceRevision: response.workspaceRevision
        )
        guard desktopStateStore.recordAcceptedPromptResult(
            contextKey: submissionKey,
            expected: submission,
            result: acceptedResult
        ) else {
            throw DesktopStatePersistenceError.promptHandoff
        }
        promptOutboxByWorkspace.removeValue(forKey: submissionKey)
        acceptedPromptResultsByWorkspace[submissionKey] = acceptedResult
        if isPromptSubmissionVisible(submission) {
            var opening = submission
            opening.status = .opening
            opening.error = ""
            pendingPromptSubmission = opening
            storageConfirmationMessage = nil
        }
        _ = await adoptAcceptedPromptResult(
            acceptedResult,
            response: response,
            carriedHistory: optimisticHistory
        )
        ensureAcceptedPromptSettlement()
        await recordPromptHistory(
            submission.prompt,
            workspaceID: submission.workspaceID,
            sessionID: response.continuedFrom?.sessionId
                ?? submission.resumeSessionID,
            target: target
        )
        if isCurrentMachine(submission.machineID) {
            await refresh(reportErrors: false)
        }
    }

    private func recordDeliveryFailure(
        _ error: Error, for current: PersistedPromptSubmission, attempts: inout DeliveryAttempts
    ) -> NextAttempt? {
        guard var failed = promptOutboxByWorkspace[current.contextKey] else { return nil }
        let previouslyUncertain = current.requiresReceiptLookup
        let code = PromptSubmissionRetryPolicy.errorCode(error)
        failed.errorCode = code
        failed.error = error.localizedDescription
        if PromptSubmissionRetryPolicy.shouldRetry(error) {
            attempts.transientFailures += 1
            if previouslyUncertain { failed.receiptUncertain = true }
            if [.checkingReceipt, .receiptUnresolved].contains(current.status) {
                failed.status = current.status
            } else if current.needsReceiptReconciliation {
                failed.status = .checkingReceipt
            } else {
                failed.status = ["pcr_operation_pending", "workspace_busy"].contains(code ?? "")
                    ? .waitingForPreviousTurn : .retrying
            }
            failed.retryRequiresNewCommandID = false
            savePromptSubmission(failed)
            return .retry(.seconds(PromptSubmissionRetryPolicy.delay(after: attempts.transientFailures)))
        }
        failed.retryRequiresNewCommandID = !previouslyUncertain
            && !PromptSubmissionRetryPolicy.outcomeIsUncertain(error)
        failed.receiptUncertain = failed.retryRequiresNewCommandID == false
        failed.status = failed.receiptUncertain == true
            ? (current.status == .checkingReceipt || current.status == .receiptUnresolved
                ? .receiptUnresolved : .checkingReceipt) : .failed
        savePromptSubmission(failed)
        if failed.receiptUncertain == true && !failed.needsConnectionRecovery {
            // First-attempt discovery happens before the send. It cannot be
            // evidence that lookup support changed after a lost response.
            if !previouslyUncertain { return .retry(.seconds(2)) }
            return .reconcile(failed.status == .receiptUnresolved ? .seconds(60) : .seconds(2))
        }
        return nil
    }

    func resumePendingPromptSubmissions() {
        ensureDeferredPromptProcessing()
        ensureAcceptedPromptSettlement()
        restoreVisiblePromptSubmission()
        for submission in promptOutboxByWorkspace.values where
            submission.status == .awaitingConfirmation && submission.storageEstimate == nil {
            restoreStorageConfirmationReceipt(submission)
        }
        for submission in promptOutboxByWorkspace.values where
            submission.resumesAutomatically || submission.needsReceiptReconciliation {
            submitPendingPrompt(submission)
        }
        for result in acceptedPromptResultsByWorkspace.values {
            Task { [weak self] in
                _ = await self?.adoptAcceptedPromptResult(result)
            }
        }
    }

    private func restoreStorageConfirmationReceipt(_ submission: PersistedPromptSubmission) {
        let lookup = submission.contextKey + ":" + submission.commandID
        guard let target = requestTarget(for: submission.machineID),
              storageReceiptLookups.insert(lookup).inserted else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                let receipt = try await self.promptCommandReceipt(submission, target: target)
                guard receipt.status == "completed",
                      let response = receipt.result, response.status == "confirmation_required",
                      let storage = response.storage,
                      var current = self.promptOutboxByWorkspace[submission.contextKey],
                      current.commandID == submission.commandID,
                      current.status == .awaitingConfirmation else { return }
                current.storageEstimate = storage
                current.receiptUncertain = false
                guard self.desktopStateStore.updateStorageConfirmation(submission, with: current) else { return }
                self.savePromptSubmission(current, alreadyPersisted: true)
            } catch {
                self.storageReceiptLookups.remove(lookup)
            }
        }
    }

    func recordRejectedPromptReceipt(_ receipt: PromptCommandReceipt, submission: PersistedPromptSubmission) {
        var rejected = submission
        rejected.status = .failed
        rejected.receiptUncertain = false
        rejected.retryRequiresNewCommandID = true
        rejected.errorCode = receipt.error?.code
        rejected.error = receipt.error?.message ?? ""
        savePromptSubmission(rejected)
    }

    private func savePromptSubmission(_ submission: PersistedPromptSubmission, alreadyPersisted: Bool = false) {
        guard let previous = promptOutboxByWorkspace[submission.contextKey], previous != submission else { return }
        promptOutboxByWorkspace[submission.contextKey] = submission
        if !alreadyPersisted { self.desktopStateStore.updatePromptSubmission(submission, expected: previous) }
        guard isPromptSubmissionVisible(submission) else { return }
        // Diagnostics belong to the durable delivery record, not to the
        // visible conversation. Repeated transport failures cannot reflow it.
        if pendingPromptSubmission?.status != submission.status
            || pendingPromptSubmission?.commandID != submission.commandID
            || pendingPromptSubmission?.needsConnectionRecovery != submission.needsConnectionRecovery
            || ![.retrying, .checkingReceipt, .receiptUnresolved, .waitingForPreviousTurn].contains(submission.status) {
            pendingPromptSubmission = submission
        }
        storageConfirmationMessage = submission.status == .awaitingConfirmation
            ? submission.error
            : nil
    }

    func retryPendingPrompt() async {
        guard let visibleSubmission = pendingPromptSubmission,
              visibleSubmission.allowsManualRecovery
        else { return }
        let submissionKey = visibleSubmission.contextKey
        if let activeTask = promptSubmissionTasks[submissionKey]?.task {
            activeTask.cancel()
            await activeTask.value
        }
        guard var submission = promptOutboxByWorkspace[submissionKey],
              submission.id == visibleSubmission.id,
              submission.allowsManualRecovery else { return }
        submission.prepareForManualRetry()
        savePromptSubmission(submission)
        submitPendingPrompt(submission)
    }

    func editPendingPrompt() {
        guard let submission = pendingPromptSubmission,
              submission.allowsManualRecovery,
              prompt.isEmpty || prompt == submission.prompt else { return }
        let draftContext = currentPromptDraftContext()
        promptDraftSaveTask?.cancel()
        promptDraftSaveTask = nil
        guard desktopStateStore.returnPromptSubmissionToDraft(
            submission, draftContext: draftContext
        ) else {
            errorMessage = appLanguage.text(
                "暂时无法保存草稿，原消息已保留。请检查本机可用空间。",
                "The draft could not be saved. The original message is retained. Check this Mac's available storage."
            )
            return
        }
        promptSubmissionTasks.removeValue(forKey: submission.contextKey)?.task.cancel()
        promptOutboxByWorkspace.removeValue(forKey: submission.contextKey)
        pendingPromptSubmission = nil
        updatePrompt(submission.prompt)
    }

    func confirmStorageUsage(expectedCommandID: String? = nil) async {
        if let expectedCommandID {
            guard pendingPromptSubmission?.commandID == expectedCommandID,
                  pendingPromptSubmission?.status == .awaitingConfirmation else { return }
        }
        if var submission = pendingPromptSubmission,
           submission.status == .awaitingConfirmation,
           promptOutboxByWorkspace[submission.contextKey]?.commandID == submission.commandID {
            let original = submission
            submission.confirmLargeRun = true
            submission.status = .pending
            submission.receiptUncertain = false
            submission.firstAttemptAt = nil
            submission.error = ""
            submission.storageEstimate = nil
            guard desktopStateStore.updateStorageConfirmation(original, with: submission) else {
                promptOutboxByWorkspace = desktopStateStore.loadSnapshot().promptOutboxByWorkspace
                restoreVisiblePromptSubmission()
                return
            }
            savePromptSubmission(submission, alreadyPersisted: true)
            deferredPromptsByWorkspace = desktopStateStore.loadSnapshot().deferredPromptsByWorkspace
            submitPendingPrompt(submission)
            return
        }
        guard let operation = pendingStorageOperation,
              !activeWorkspaceOperationIDs.contains(
                  machineWorkspaceContextKey(workspaceID: operation.workspaceID)
              ) else { return }
        await performWorkspaceOperation(operation.workspaceID) { context in
            let workspaceID = context.workspaceID
            switch operation {
            case .start(_, let prompt, let settings):
                let started = try await self.startRun(
                    workspaceID: workspaceID,
                    prompt: prompt,
                    confirmLargeRun: true,
                    settingsSnapshot: settings,
                    target: context.target
                )
                if started {
                    await self.recordPromptHistory(
                        prompt,
                        workspaceID: workspaceID,
                        sessionID: settings.resumeSessionID
                    )
                }
            case .continuation(_, let runID, let agent, let prompt, let settings):
                let started = try await self.continueRun(
                    workspaceID: workspaceID,
                    runID: runID,
                    agent: agent,
                    prompt: prompt,
                    confirmLargeRun: true,
                    settingsSnapshot: settings,
                    target: context.target
                )
                if started {
                    await self.recordPromptHistory(
                        prompt,
                        workspaceID: workspaceID,
                        sessionID: settings.resumeSessionID
                    )
                }
            case .more(_, let runID, let count):
                _ = try await self.addAgents(
                    workspaceID: workspaceID,
                    runID: runID,
                    count: count,
                    confirmLargeRun: true,
                    target: context.target
                )
            }
        }
    }

    func cancelStorageUsage(expectedCommandID: String? = nil) {
        if let expectedCommandID {
            guard pendingPromptSubmission?.commandID == expectedCommandID,
                  pendingPromptSubmission?.status == .awaitingConfirmation else { return }
        }
        if let submission = pendingPromptSubmission,
           submission.status == .awaitingConfirmation {
            guard submission.canReturnToDraft,
                  prompt.isEmpty || prompt == submission.prompt,
                  desktopStateStore.returnPromptSubmissionToDraft(
                    submission, draftContext: currentPromptDraftContext()
                  ) else {
                errorMessage = appLanguage.text(
                    "输入框已有另一条草稿，或暂时无法保存。待确认的原消息仍保留。",
                    "Another draft is present, or the draft could not be saved. The original message remains pending."
                )
                return
            }
            promptOutboxByWorkspace.removeValue(forKey: submission.contextKey)
            deferredPromptsByWorkspace = desktopStateStore.loadSnapshot().deferredPromptsByWorkspace
            pendingPromptSubmission = nil
            storageConfirmationMessage = nil
            updatePrompt(submission.prompt)
            return
        }
        if let workspaceID = selectedWorkspaceID {
            clearPendingStorageOperation(workspaceID: workspaceID)
        }
    }

}
