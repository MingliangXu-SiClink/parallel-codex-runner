import Foundation

/// Machine-scoped state. Request tasks and retry timers remain AppModel concerns.
final class MachineStateRepository {
    var records: [String: MachineRecord] = [:]
    var selectedWorkspaceByMachine: [String: String] = [:]
    var defaultSettingsStates: [String: DefaultSettingsContextState] = [:]
}

/// Workspace-scoped settings and the selected conversation for each workspace.
final class WorkspaceStateRepository {
    var records: [String: WorkspaceRecord] = [:]
    var settingsByWorkspace: [String: RunSettings] = [:]
    var dirtySettingsFields: [String: Set<WorkspaceSettingField>] = [:]
    var selectedConversationByWorkspace: [String: String] = [:]
}

/// Conversation-scoped drafts, queues, and durable prompt-delivery state.
final class ConversationStateRepository {
    var records: [String: ConversationRecord] = [:]
    var titlesByContext: [String: ConversationRecord] = [:]
    var promptDraftsByContext: [String: String] = [:]
    var persistedFollowUpQueues: [String: PersistedFollowUpQueue] = [:]
    var promptOutboxByWorkspace: [String: PersistedPromptSubmission] = [:]
    var acceptedPromptResultsByWorkspace: [String: PersistedAcceptedPromptResult] = [:]
    var deferredPromptsByWorkspace: [String: [PersistedDeferredPrompt]] = [:]
}

/// Turn-scoped protocol records and complete cached conversation projections.
final class TurnStateRepository {
    var records: [String: TurnRecord] = [:]
    var runSummariesByContext: [WorkspaceRunViewKey: RunSummary] = [:]
    let runViewStateStore: WorkspaceRunViewStateStore

    init(
        runViewStateStore: WorkspaceRunViewStateStore = WorkspaceRunViewStateStore(
            diskCache: WorkspaceRunDiskCache.standard()
        )
    ) {
        self.runViewStateStore = runViewStateStore
    }
}

/// Agent-candidate protocol records and user branch selections.
final class AgentCandidateStateRepository {
    var records: [String: AgentCandidateRecord] = [:]
    var selectedAgentsByContext: [String: Int] = [:]
    var selectedAgentContextsWhileWorking: Set<String> = []
}

/// The single macOS ownership graph for generated PCR conversation-domain state.
final class ClientDomainRepositories {
    let machines = MachineStateRepository()
    let workspaces = WorkspaceStateRepository()
    let conversations = ConversationStateRepository()
    let turns: TurnStateRepository
    let candidates = AgentCandidateStateRepository()

    init(windowID: UUID? = nil, runViewStateStore: WorkspaceRunViewStateStore? = nil) {
        turns = TurnStateRepository(runViewStateStore: runViewStateStore ?? WorkspaceRunViewStateStore(
            diskCache: WorkspaceRunDiskCache.standard(windowID: windowID)
        ))
    }

    func ingest(_ snapshot: ConversationSnapshot) {
        if !snapshot.machine.machineId.isEmpty {
            machines.records[snapshot.machine.machineId] = snapshot.machine
        }
        if !snapshot.workspace.workspaceId.isEmpty {
            workspaces.records[snapshot.workspace.workspaceId] = snapshot.workspace
        }
        if !snapshot.conversation.conversationId.isEmpty {
            conversations.records[snapshot.conversation.conversationId] = snapshot.conversation
        }
        if !snapshot.turn.turnId.isEmpty {
            turns.records[snapshot.turn.turnId] = snapshot.turn
        }
        for candidate in snapshot.candidates where !candidate.candidateId.isEmpty {
            candidates.records[candidate.candidateId] = candidate
        }
    }

    // MARK: - Typed reads

    func workspaceRecord(forID workspaceID: String) -> WorkspaceRecord? {
        guard !workspaceID.isEmpty else { return nil }
        return workspaces.records[workspaceID]
    }

    func conversationRecord(forID conversationID: String) -> ConversationRecord? {
        guard !conversationID.isEmpty else { return nil }
        return conversations.records[conversationID]
    }

    /// The newest ingested Turn for a pcrd Run; a Run maps to one Turn.
    func turnRecord(forRunID runID: String) -> TurnRecord? {
        guard !runID.isEmpty else { return nil }
        return turns.records.values
            .filter { $0.runId == runID }
            .max { lhs, rhs in
                (lhs.turnIndex, lhs.updatedAt, lhs.turnId) < (rhs.turnIndex, rhs.updatedAt, rhs.turnId)
            }
    }

    /// The candidate an Agent index produced within a Run's Turn.
    func candidateRecord(runID: String, agent: Int) -> AgentCandidateRecord? {
        guard let turn = turnRecord(forRunID: runID) else { return nil }
        let matches = candidates.records.values.filter { $0.turnId == turn.turnId && $0.agentIndex == agent }
        if matches.count <= 1 { return matches.first }
        // Prefer the candidate the Turn still lists, then a stable identifier order.
        let listed = Set(turn.candidateIds)
        return matches.min { lhs, rhs in
            let lhsListed = listed.contains(lhs.candidateId)
            let rhsListed = listed.contains(rhs.candidateId)
            if lhsListed != rhsListed { return lhsListed }
            return lhs.candidateId < rhs.candidateId
        }
    }

    // MARK: - Conversation titles

    /// The custom-title record stored under a `ConversationTitles.key` context.
    func conversationTitle(for key: String) -> ConversationRecord? {
        conversations.titlesByContext[key]
    }

    /// Stores a custom-title record under its machine-scoped context key.
    /// Protocol `conversations.records` stay owned by `ingest(_:)`, because they
    /// are keyed by conversation ID alone and must not mix machines.
    func setConversationTitle(_ record: ConversationRecord, for key: String) {
        conversations.titlesByContext[key] = record
    }

    /// Title records whose context keys start with `prefix`, such as one workspace.
    func conversationTitles(withKeyPrefix prefix: String) -> [ConversationRecord] {
        conversations.titlesByContext.compactMap { $0.key.hasPrefix(prefix) ? $0.value : nil }
    }

    // MARK: - Removal

    func removeMachine(_ machineID: String) {
        let workspaceIDs = Set(
            workspaces.records.values
                .filter { $0.machineId == machineID }
                .map(\.workspaceId)
        )
        for workspaceID in workspaceIDs {
            removeWorkspace(workspaceID)
        }
        machines.records.removeValue(forKey: machineID)
    }

    func removeWorkspace(_ workspaceID: String) {
        let conversationIDs = Set(
            conversations.records.values
                .filter { $0.workspaceId == workspaceID }
                .map(\.conversationId)
        )
        let turnIDs = Set(
            turns.records.values
                .filter { conversationIDs.contains($0.conversationId) }
                .map(\.turnId)
        )
        candidates.records = candidates.records.filter { !turnIDs.contains($0.value.turnId) }
        turns.records = turns.records.filter { !turnIDs.contains($0.key) }
        conversations.records = conversations.records.filter {
            !conversationIDs.contains($0.key)
        }
        workspaces.records.removeValue(forKey: workspaceID)
    }
}
