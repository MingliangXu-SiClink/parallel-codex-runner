import Foundation

@MainActor
extension AppModel {
    func agentDiffSummaryKey(
        machineID: String,
        workspaceID: String,
        runID: String,
        agent: Int
    ) -> String {
        agentLoadingKey(
            machineID: machineID,
            workspaceID: workspaceID,
            runID: runID,
            agent: agent
        ) + "\u{1f}diff-summary"
    }

    func observeSelectedAgentDiffSummary() async {
        while !Task.isCancelled {
            await prefetchSelectedAgentDiffSummary(refresh: selectedAgentSummary?.isTerminal == false)
            do { try await Task.sleep(for: .seconds(8)) } catch { return }
        }
    }

    func prefetchSelectedAgentDiffSummary(refresh: Bool = false) async {
        guard let workspaceID = selectedWorkspaceID,
              let run = activeRun,
              let agent = selectedAgentSummary else { return }
        let target = client.currentTarget()
        let key = agentDiffSummaryKey(
            machineID: target.machineID,
            workspaceID: workspaceID,
            runID: run.runId,
            agent: agent.agent
        )
        guard !agentDiffSummaryLoadingKeys.contains(key),
              refresh || !agentDiffSummaryTerminalKeys.contains(key) else { return }

        agentDiffSummaryLoadingKeys.insert(key)
        defer { agentDiffSummaryLoadingKeys.remove(key) }
        do {
            var header = ""
            var cursor = 0
            var snapshotID: String?
            while true {
                let page: RunDiffPage = try await client.call(
                    target: target,
                    "runs.diff",
                    body: DiffBody(
                        runId: run.runId,
                        agent: agent.agent,
                        cursor: cursor,
                        limit: 50_000,
                        snapshotId: snapshotID
                    )
                )
                try Task.checkCancellation()
                snapshotID = page.snapshotId
                let headerComplete = (header.last == "\n" && page.text.first == "\n") || page.text.contains("\n\n")
                header += page.text
                if headerComplete || !page.hasMore { break }
                guard page.nextCursor > cursor else { throw PcrdClientError.invalidResponse }
                cursor = page.nextCursor
            }
            let previous = agentDiffSummaries[key]
            let update = await Task.detached(priority: .utility) { [header] () -> AgentDiffSummary? in
                let summary = AgentDiffSummary.parse(header)
                return previous == summary ? nil : summary
            }.value
            try Task.checkCancellation()
            if let update { agentDiffSummaries[key] = update }
            if agent.isTerminal { agentDiffSummaryTerminalKeys.insert(key) }
        } catch is CancellationError {
            return
        } catch {
            if agentDiffSummaries[key] == nil { agentDiffSummaries[key] = AgentDiffSummary(unavailable: true) }
        }
    }
}
