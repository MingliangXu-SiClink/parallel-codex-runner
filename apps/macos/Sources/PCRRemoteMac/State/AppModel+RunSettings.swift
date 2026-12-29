import Foundation

@MainActor
extension AppModel {
    // Resolve only new messages; replayed outboxes must keep their original payload and receipt identity.
    func settingsWithConcreteModelsForNewPrompt(_ value: RunSettings) -> RunSettings? {
        var snapshot = value
        for stage in ExecutionStage.allCases {
            let context = CodexModelOptionsContext(machineID: currentMachineContextID, model: snapshot[keyPath: stage.model])
            let selection = resolvedCodexModel(current: context.model, options: modelOptionsCache.options(for: context))
            guard !selection.isEmpty || (stage == .synthesis && snapshot.synthesisAgents == 0) else {
                errorMessage = appLanguage.text("请先选择\(stage.title(.chinese))使用的具体模型。",
                    "Select a model for \(stage.title(.english).lowercased()) first.")
                return nil
            }
            guard !selection.isEmpty else { continue }
            snapshot[keyPath: stage.model] = selection
            let options = modelOptionsCache.options(for: context)
            snapshot[keyPath: stage.effort] = resolvedEffort(snapshot[keyPath: stage.effort], for: selection,
                                                            catalog: codexModelCatalog, options: options)
            guard speedIsAvailable(snapshot[keyPath: stage.fast], model: selection) else { return nil }
        }
        for index in snapshot.agentSpecs.indices {
            var spec = snapshot.agentSpecs[index]
            if spec.model.isEmpty { spec.model = snapshot.model }
            let options = modelOptionsCache.options(for: .init(machineID: currentMachineContextID, model: spec.model))
            spec.effort = resolvedEffort(spec.effort, for: spec.model, catalog: codexModelCatalog, options: options)
            guard speedIsAvailable(spec.fast, model: spec.model) else { return nil }
            snapshot.agentSpecs[index] = spec
        }
        return snapshot
    }

    private func speedIsAvailable(_ speed: RunFastMode, model: String) -> Bool {
        guard RunFastMode.choices(for: model, catalog: codexModelCatalog).contains(speed) else {
            errorMessage = appLanguage.text("模型 \(model) 不支持当前速度，请重新选择。",
                                            "Select a supported speed for \(model).")
            return false
        }
        return true
    }

    func updatePrimaryModel(_ model: String) async {
        guard !model.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        let workspaceContext = ExecutionEditContext(self)
        let changed = settings.model != model
        var next = settings
        next.model = model
        if changed {
            next.effort = resolvedEffort(next.effort, for: model, catalog: codexModelCatalog, options: nil)
            if !RunFastMode.choices(for: model, catalog: codexModelCatalog).contains(next.fast) {
                next.fast = .off
            }
        }
        settings = next
        let context = primaryModelOptionsContext
        rememberCurrentSettings()
        await loadPrimaryModelOptions()
        guard primaryModelOptionsContext == context, ExecutionEditContext(self) == workspaceContext else { return }
        if changed, let options = primaryModelOptions {
            settings.effort = resolvedEffort(settings.effort, for: model, catalog: options.models, options: options)
            rememberCurrentSettings()
        }
    }

    func loadStorageSummary() async {
        storageSummaryRequestID += 1
        let requestID = storageSummaryRequestID
        storageSummaryLoading = true
        storageSummaryError = nil
        var target = client.currentTarget()
        do {
            if !daemonOnline {
                await refresh(reportErrors: false)
            }
            guard daemonOnline else {
                throw PcrdClientError.connection("Server unavailable")
            }
            target = client.currentTarget()
            try await requireSystemCapability("storage.summary")
            let response: StorageSummary = try await client.call(
                target: target,
                "storage.summary",
                body: ["limit": 100]
            )
            guard isCurrentMachine(target.machineID),
                  requestID == storageSummaryRequestID else { return }
            storageSummary = response
            storageSummaryError = nil
        } catch {
            guard isCurrentMachine(target.machineID),
                  requestID == storageSummaryRequestID else { return }
            storageSummaryError = appLanguage.userMessage(for: error)
        }
        if isCurrentMachine(target.machineID), requestID == storageSummaryRequestID {
            storageSummaryLoading = false
        }
    }

    func cleanupStorage(for entry: RunStorageEntry) async {
        let target = client.currentTarget()
        let machineID = MachineContextKey.normalizeMachineID(target.machineID)
        guard storageCleaningRunIDsByMachine[machineID] == nil else { return }
        storageCleaningRunIDsByMachine[machineID] = entry.runId
        storageSummaryError = nil
        defer { storageCleaningRunIDsByMachine.removeValue(forKey: machineID) }
        do {
            let _: RunSummary = try await client.call(
                target: target,
                "storage.cleanup",
                body: StorageCleanupBody(
                    runId: entry.runId,
                    discardUnselected: entry.cleanupAction == "discard",
                    waitSeconds: 30
                ),
                timeoutSeconds: 15 * 60
            )
            if isCurrentMachine(target.machineID) {
                await loadStorageSummary()
            }
        } catch {
            if isCurrentMachine(target.machineID) {
                storageSummaryError = appLanguage.userMessage(for: error)
            }
        }
    }

    func updateSynthesisModel(_ model: String) async {
        guard !model.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        let workspaceContext = ExecutionEditContext(self)
        let changed = settings.synthesisModel != model
        var next = settings
        next.synthesisModel = model
        if changed {
            next.synthesisEffort = resolvedEffort(next.synthesisEffort, for: model, catalog: codexModelCatalog, options: nil)
            if !RunFastMode.choices(for: model, catalog: codexModelCatalog).contains(next.synthesisFast) {
                next.synthesisFast = .off
            }
        }
        settings = next
        let context = synthesisModelOptionsContext
        rememberCurrentSettings()
        await loadSynthesisModelOptions()
        guard synthesisModelOptionsContext == context, ExecutionEditContext(self) == workspaceContext else { return }
        if changed, let options = synthesisModelOptions {
            settings.synthesisEffort = resolvedEffort(settings.synthesisEffort, for: model, catalog: options.models, options: options)
            rememberCurrentSettings()
        }
        scheduleSynthesisSettingsUpdate()
    }

    func updateResumeSession(_ sessionID: String) async {
        let selection = usableResumeSessionID(sessionID) ?? "NO"
        guard settings.resumeSessionID != selection else { return }
        let mustResolveVisibleRun = activeRun?.isWorking == true
            || activeRun?.isReviewable == true
        let machineID = currentMachineContextID
        let workspaceID = selectedWorkspaceID
        let generation = workspaceContextGeneration
        guard await prepareVisibleResultForContextTransition(
            destination: .resumeSession,
            dispatchQueuedFollowUp: false
        ) else { return }
        guard isCurrentMachine(machineID), selectedWorkspaceID == workspaceID,
              workspaceContextGeneration == generation else { return }
        if mustResolveVisibleRun {
            guard activeRun?.finalizedAgent != nil else {
                errorMessage = appLanguage.text(
                    "请开启同步回原工作区，或先放弃当前轮次。",
                    "Turn on Sync Back or discard the current turn before changing conversations."
                )
                return
            }
        }
        let previousContext = currentPromptHistoryContext()
        settings.resumeSessionID = selection
        if previousContext != currentPromptHistoryContext() {
            clearFollowUpQueue()
        }
        rememberCurrentSettings()
        preparePromptHistoryContext()
        await loadResumeHistory(selection, reportErrors: true)
        await loadPromptHistory()
    }

    func dismissRunSettings() {
        // Register local edits before dismissing permits a health refresh to
        // merge the workspace's last acknowledged settings into the form.
        rememberCurrentSettings()
        settingsPresented = false
        Task {
            await updateActiveSynthesisSettingsIfNeeded()
            await loadResumeSessions(reportErrors: true)
        }
    }

    func scheduleSynthesisSettingsUpdate() {
        rememberCurrentSettings()
        guard let context = currentRunOperationContext(),
              activeRun?.isWorking == true,
              activeRun?.mayUpdateSynthesis == true else { return }
        let desiredSettings = settings
        let key = context.key
        let token = UUID()
        synthesisSettingsTasks[key]?.cancel()
        synthesisSettingsTaskTokens[key] = token
        synthesisSettingsTasks[key] = Task { [weak self] in
            defer {
                if let self, self.synthesisSettingsTaskTokens[key] == token {
                    self.synthesisSettingsTasks.removeValue(forKey: key)
                    self.synthesisSettingsTaskTokens.removeValue(forKey: key)
                }
            }
            do {
                try await Task.sleep(for: .milliseconds(150))
            } catch {
                return
            }
            guard let self, !Task.isCancelled else { return }
            await self.updateActiveSynthesisSettings(
                context: context,
                desiredSettings: desiredSettings
            )
        }
    }

    private func updateActiveSynthesisSettingsIfNeeded() async {
        guard let context = currentRunOperationContext(),
              activeRun?.isWorking == true,
              activeRun?.mayUpdateSynthesis == true else { return }
        await updateActiveSynthesisSettings(context: context, desiredSettings: settings)
    }

    private func updateActiveSynthesisSettings(
        context: RunOperationContext,
        desiredSettings: RunSettings
    ) async {
        let runKey = WorkspaceRunViewKey(
            machineID: context.machineID,
            workspaceID: context.workspaceID,
            runID: context.runID
        )
        let desiredAgents = max(0, desiredSettings.synthesisAgents)
        let desiredModel = desiredSettings.synthesisModel.isEmpty
            ? nil : desiredSettings.synthesisModel
        let desiredEffort = desiredSettings.synthesisEffort.isEmpty
            ? nil : desiredSettings.synthesisEffort
        let desiredFast = desiredSettings.synthesisFast.requestValue
        var retryDelay = 0.2
        for attempt in 1...5 {
            guard !Task.isCancelled else { return }
            let run = isCurrentRunOperation(context)
                ? activeRun
                : runSummariesByContext[runKey]
            guard let run, run.isWorking, run.mayUpdateSynthesis else { return }
            guard run.config.synthesisAgents != desiredAgents
                || run.config.synthesisModel != desiredModel
                || run.config.synthesisEffort != desiredEffort
                || RunFastMode(run.config.synthesisFast, mode: run.config.synthesisFastMode) != desiredSettings.synthesisFast else { return }
            do {
                let updated: RunSummary = try await client.call(
                    target: context.target,
                    "runs.update_synthesis",
                    body: UpdateSynthesisBody(
                        runId: context.runID,
                        synthesisAgents: desiredAgents,
                        synthesisModel: desiredModel,
                        synthesisEffort: desiredEffort,
                        synthesisFast: desiredFast,
                        synthesisFastMode: desiredSettings.synthesisFast.rawValue
                    )
                )
                guard !Task.isCancelled else { return }
                runSummariesByContext[runKey] = updated
                if isCurrentRunOperation(context) { activeRun = updated }
                return
            } catch is CancellationError {
                return
            } catch {
                if attempt == 1, isCurrentRunOperation(context) {
                    let detail = appLanguage.userMessage(for: error)
                    errorMessage = appLanguage.text(
                        "综合设置尚未生效，将自动重试。\(detail)",
                        "Synthesis settings are not applied yet and will retry automatically. \(detail)"
                    )
                } else if attempt == 5 {
                    if isCurrentRunOperation(context) {
                        let detail = appLanguage.userMessage(for: error)
                        errorMessage = appLanguage.text(
                            "无法应用综合设置，请调整后重试。\(detail)",
                            "Synthesis settings could not be applied. Adjust them and try again. \(detail)"
                        )
                    }
                    return
                }
                do {
                    try await Task.sleep(for: .seconds(retryDelay))
                } catch {
                    return
                }
                retryDelay = min(3.2, retryDelay * 2)
            }
        }
    }

    func rememberCurrentSettings() {
        guard let workspaceID = selectedWorkspaceID else { return }
        let workspaceKey = machineWorkspaceContextKey(workspaceID: workspaceID)
        let previous = settingsByWorkspace[workspaceKey]
        settings.agents = max(1, settings.agents)
        settings.synthesisAgents = max(0, settings.synthesisAgents)
        settings.followUpDelay = max(0, settings.followUpDelay)
        settings.maxParallel = max(1, settings.maxParallel)
        settings.subagentsLimit = max(1, settings.subagentsLimit)
        settings.codexExecutable = settings.codexExecutable
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if settings.codexExecutable.isEmpty { settings.codexExecutable = "codex" }
        settings.runsDirectory = settings.runsDirectory
            .trimmingCharacters(in: .whitespacesAndNewlines)
        // Offline startup can make controls editable before the first server
        // response. Only send the fields the user actually changed there.
        let baseline = previous ?? resolvedWorkspaceSettings(
            cached: nil, remote: selectedWorkspace?.settings, preserving: []
        )
        let changedFields = settings.changedFields(from: baseline)
        settingsByWorkspace[workspaceKey] = settings
        self.desktopStateStore.saveSettings(settingsByWorkspace)
        if !changedFields.isEmpty, selectedWorkspace != nil {
            scheduleRemoteSettingsSave(
                workspaceID: workspaceID,
                settings: settings,
                fields: changedFields
            )
        }
        if changedFields.contains(.followUpDelay),
           followUpQueueOwnershipIsKnown(), !daemonOwnsFollowUpQueue(),
           !followUpQueue.isEmpty {
            for index in followUpQueue.indices where followUpQueue[index].dispatch == nil {
                var queuedSettings = followUpQueue[index].settings ?? settings
                queuedSettings.followUpDelay = settings.followUpDelay
                followUpQueue[index].settings = queuedSettings
            }
            persistFollowUpQueue()
            if let run = activeRun, !run.isWorking {
                Task { await self.reconcileFollowUpQueue(for: run, resetCountdown: true) }
            }
        }
    }
}
