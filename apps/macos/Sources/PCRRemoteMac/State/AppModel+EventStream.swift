import Foundation

/// With a resume cursor the daemon sends its latest revision *before* the
/// backlog. Only advance as frames arrive, or another break could skip them.
struct EventStreamCursor {
    enum Handshake {
        case current, resync, resubscribe
    }

    private(set) var revision: Int?

    mutating func subscribe(_ body: PcrEventStreamHandshakeBody) -> Handshake {
        if body.resyncRequired == true {
            revision = body.revision
            return .resync
        }
        if let previous = revision, previous > body.revision {
            // An older daemon can retain the high cursor on its side of the
            // socket even after we notice a rollback. Reopen at the new base.
            revision = body.revision
            return .resubscribe
        }
        if revision == nil { revision = body.revision }
        return .current
    }

    mutating func received(_ value: Int) {
        revision = max(revision ?? value, value)
    }

    mutating func resync(to value: Int) {
        revision = value
    }
}

@MainActor
extension AppModel {
    func ensureEventStreamConnected() {
        guard !AppLaunchMode.isUISmokeTest else { return }
        guard daemonOnline else { return }
        let localCapabilities = systemCapabilitiesByMachine[MachineContextKey.localMachineID]
            ?? (client.currentTarget().isLocal ? systemCapabilities : nil)
        guard localCapabilities?.supportsEventStream == true
            || localCapabilities?.supports("events.subscribe") == true else {
            return
        }
        if eventStreamTask?.isCancelled == false { return }
        eventStreamTask = Task { [weak self] in
            var backoffSeconds = 1.0
            // Counts subscriptions lost since the last confirmed one; a later
            // confirmation may be a restarted or upgraded daemon.
            var reconnectAttempt = 0
            while !Task.isCancelled {
                guard let self else { return }
                let since = self.eventStreamCursor.revision
                let stream = self.client.streamLocalEvents(
                    sinceRevision: since,
                    heartbeatSeconds: 15.0
                )
                do {
                    for try await frame in stream {
                        guard !Task.isCancelled else { return }
                        backoffSeconds = 1.0
                        if frame.kind == "response", frame.ok == true, let body = frame.body, body.subscribed {
                            let handshake = self.eventStreamCursor.subscribe(body)
                            let target = self.client.currentTarget()
                            if let since, body.revision < since, target.isLocal {
                                self.markRegistryRestored(on: target.machineID)
                            }
                            if reconnectAttempt > 0 || handshake != .current {
                                self.refreshCapabilitiesAfterEventStreamReconnect()
                            }
                            reconnectAttempt = 0
                            if handshake != .current { self.scheduleEventStreamResync() }
                            if handshake == .resubscribe { break }
                            if !self.eventStreamConnected { self.eventStreamConnected = true }
                            continue
                        }
                        self.handleEventStreamFrame(frame)
                    }
                } catch is CancellationError {
                    break
                } catch {
                    // Fall back seamlessly to background polling while reconnecting.
                }
                // stopEventStream already released this subscription. Its
                // successor may have connected while the old reader unwound.
                guard !Task.isCancelled else { return }
                reconnectAttempt += 1
                if self.eventStreamConnected {
                    self.eventStreamConnected = false
                }
                guard !Task.isCancelled, self.daemonOnline else { break }
                try? await Task.sleep(for: .seconds(backoffSeconds))
                backoffSeconds = min(8.0, backoffSeconds * 2.0)
            }
            if !Task.isCancelled, let self {
                self.eventStreamConnected = false
                self.eventStreamTask = nil
            }
        }
    }

    func stopEventStream() {
        eventStreamTask?.cancel()
        eventStreamTask = nil
        for task in eventStreamRefreshTasks.values {
            task.cancel()
        }
        eventStreamRefreshTasks.removeAll()
        eventStreamPendingRefreshes.removeAll()
        if eventStreamConnected {
            eventStreamConnected = false
        }
    }

    private func scheduleEventStreamResync() {
        scheduleEventStreamRefresh(key: "resync", delayMilliseconds: 100) { model in
            await model.refresh(reportErrors: false)
        }
    }

    private func handleEventStreamFrame(_ frame: PcrEventStreamFrame) {
        switch frame.kind {
        case "event":
            guard let event = frame.event else { return }
            eventStreamCursor.received(event.revision)
            routeStateEvent(event)
        case "resync_required":
            if let rev = frame.revision { eventStreamCursor.resync(to: rev) }
            refreshCapabilitiesAfterEventStreamReconnect()
            scheduleEventStreamResync()
        case "heartbeat":
            // Liveness never proves delivery of the events behind a heartbeat.
            if !eventStreamConnected {
                eventStreamConnected = true
            }
        default:
            break
        }
    }

    private func routeStateEvent(_ event: PcrStateEvent) {
        let target = client.currentTarget()
        let eventMachineID = MachineContextKey.normalizeMachineID(event.machineId)
        let currentMachineID = MachineContextKey.normalizeMachineID(currentMachineContextID)
        let matchesCurrentMachine = (eventMachineID == MachineContextKey.localMachineID && target.isLocal)
            || eventMachineID == currentMachineID
        guard matchesCurrentMachine else { return }

        switch event.kind {
        case "run.created", "run.updated", "run.agent_event", "run.finalized", "run.discarded", "run.deleted":
            guard let runID = event.runId, !runID.isEmpty else { return }
            let workspaceID = event.workspaceId ?? selectedWorkspaceID
            if runID == activeRun?.runId {
                scheduleEventStreamRefresh(key: "run:\(runID)", delayMilliseconds: 120) { model in
                    try? await model.loadRun(
                        runID,
                        loadDetailPages: 4,
                        expectedWorkspaceID: workspaceID,
                        target: target
                    )
                }
            } else if let workspaceID, !workspaceID.isEmpty {
                let key = WorkspaceRunViewKey(
                    machineID: target.machineID,
                    workspaceID: workspaceID,
                    runID: runID
                )
                scheduleEventStreamRefresh(key: "bg:\(runID)", delayMilliseconds: 200) { model in
                    try? await model.loadBackgroundRun(key, target: target)
                }
            }
        case "followup.updated":
            guard let workspaceID = event.workspaceId,
                  workspaceID == selectedWorkspaceID else { return }
            let machineID = currentMachineContextID
            let runID = event.runId ?? followUpRunID
            scheduleEventStreamRefresh(key: "followup:\(workspaceID)", delayMilliseconds: 100) { model in
                _ = await model.refreshDaemonFollowUpQueue(
                    workspaceID: workspaceID,
                    runID: runID,
                    machineID: machineID,
                    migrateLocalQueue: false
                )
            }
        case "workspace.updated":
            scheduleEventStreamRefresh(key: "workspaces", delayMilliseconds: 150) { model in
                await model.refresh(reportErrors: false)
            }
        case "conversation.updated":
            guard let workspaceID = event.workspaceId,
                  workspaceID == selectedWorkspaceID,
                  let workspace = workspaces.first(where: { $0.workspaceId == workspaceID }) else { return }
            let generation = workspaceContextGeneration
            scheduleEventStreamRefresh(key: "conversations:\(workspaceID)", delayMilliseconds: 250) { model in
                await model.loadWorkspaceConversationIndex(
                    workspace: workspace,
                    target: target,
                    generation: generation
                )
            }
        default:
            break
        }
    }

    /// Re-reads the local daemon's capabilities in the background after the event
    /// stream recovers, so a restarted or upgraded pcrd refreshes
    /// `commandReceiptStoreId` and its action set without delaying any request.
    private func refreshCapabilitiesAfterEventStreamReconnect() {
        let current = client.currentTarget()
        let localTarget = current.isLocal ? current : localDaemonMachineID.flatMap { requestTarget(for: $0) }
        guard let target = localTarget, target.isLocal else { return }
        scheduleEventStreamRefresh(key: "capabilities", delayMilliseconds: 0) { model in
            _ = try? await model.verifiedSystemCapabilities(forceRefresh: true, target: target)
            if model.pendingRegistryResets[target.machineID] != nil, model.isCurrentMachine(target.machineID) {
                model.scheduleEventStreamResync()
            }
        }
    }

    /// Coalesces refreshes per key. A newer event replaces the pending action
    /// but never cancels a running refresh or restarts the wait, so a steady
    /// event stream cannot starve the refresh.
    private func scheduleEventStreamRefresh(
        key: String,
        delayMilliseconds: Int,
        action: @escaping @MainActor (AppModel) async -> Void
    ) {
        eventStreamPendingRefreshes[key] = action
        guard eventStreamRefreshTasks[key] == nil else { return }
        eventStreamRefreshTasks[key] = Task { [weak self] in
            while !Task.isCancelled {
                if delayMilliseconds > 0 {
                    try? await Task.sleep(for: .milliseconds(delayMilliseconds))
                }
                // Only stopEventStream cancels, and it already dropped this
                // handle; a successor loop may own the key, so leave it alone.
                guard !Task.isCancelled, let self else { return }
                guard let next = self.eventStreamPendingRefreshes.removeValue(forKey: key) else {
                    // No suspension since the check: a later event starts a new loop.
                    self.eventStreamRefreshTasks.removeValue(forKey: key)
                    return
                }
                await next(self)
            }
        }
    }
}
