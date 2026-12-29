import AppKit
import Testing
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct WorkLogUXTests {
    @Test
    func summariesDescribeWorkWithoutChangingForEveryInternalEvent() {
        let read = operation(.fileRead)
        let command = operation(.command)
        let blocks = [read, command]
        func summary(_ blocks: [TranscriptBlock]) -> TranscriptBlock? {
            TranscriptFormatter.blocksWithWorkDisclosure(blocks, runID: "run", agent: 1,
                expanded: false, language: .chinese).first
        }
        #expect(summary(blocks)?.text == "读取 1 个文件 · 运行 1 条命令")
        #expect(summary(blocks) == summary(blocks + [TranscriptBlock(id: "thought", kind: .thought, text: "Checking")]))
        #expect(!WorkOperationPresentation.summary(read.operation!, language: .chinese).contains("秒"))
        #expect(WorkOperationPresentation.icon(.fileRead) == "book")
    }

    @Test
    func workSummaryCountsDistinctFilesAndLatestOperationStates() {
        func row(_ id: String, _ event: Int, _ kind: WorkOperationKind, _ status: WorkOperationStatus,
                 _ paths: [String] = []) -> TranscriptBlock {
            TranscriptBlock(id: "event-\(event)", kind: .command, text: id,
                operation: WorkOperationRecord(id: id, eventId: event, kind: kind, status: status,
                    targets: paths.map { WorkOperationTarget(path: $0) }))
        }
        let blocks = [
            row("read-1", 1, .fileRead, .completed, ["src/a.py", "src/b.py"]),
            row("read-2", 2, .fileRead, .completed, ["src/a.py"]),
            row("command-1", 8, .command, .completed),
            row("command-1", 3, .command, .running),
            row("command-2", 4, .command, .failed),
            row("command-3", 5, .command, .running),
            row("command-4", 6, .command, .cancelled),
            row("edit-1", 7, .fileChange, .completed)
        ]
        let summary = TranscriptFormatter.blocksWithWorkDisclosure(blocks, runID: "run", agent: 1,
            expanded: false, language: .chinese).first
        #expect(summary?.text == "1 项失败 · 1 项进行中 · 1 项已取消 · 读取 2 个文件 · 编辑文件 · 运行 1 条命令")
        let legacy = TranscriptBlock(id: "old-command", kind: .command, text: "old shell output")
        let withLegacy = TranscriptFormatter.blocksWithWorkDisclosure(blocks + [legacy], runID: "run", agent: 1,
            expanded: false, language: .chinese).first
        #expect(withLegacy?.text.hasSuffix("· 运行命令") == true)
    }

    @Test
    func cachedOperationRevalidationDoesNotChangeReadableRows() {
        let block = operation(.command)
        func rows(loading: Bool) -> [TranscriptBlock] {
            WorkOperationPresentation.rows(block,
                disclosure: .init(output: "Existing output", error: nil, loading: loading), language: .english)
        }
        let before = rows(loading: false)
        #expect(rows(loading: true) == before)
        #expect(before.contains { $0.text.contains("0.02 s") })
    }

    @Test
    func preparatoryAndSynthesisEventsHaveOneStableHeaderStatus() throws {
        let workspace = try JSONDecoder().decode(RemoteWorkspace.self, from: Data("""
        {"workspaceId":"work-log-ux","name":"QA","path":"/qa","lastRunId":"run","lastResumeSessionId":"",
         "selected":true,"available":true,"readable":true,"writable":true}
        """.utf8))
        for phase in [ConversationRunPhase.preparing, .primary(completed: 0, total: 3),
                      .primary(completed: 2, total: 3), .synthesis(completed: 0, total: 1), .finishing] {
            let state = ConversationSurfaceState.make(workspace: workspace, conversation: nil,
                composingNewConversation: false, run: try run(status: "running"), selectedAgent: nil,
                isLatestTurn: true, loading: false, presentationOverride:
                    ConversationRunPresentation(phase: phase, label: "Internal stage", systemImage: "clock",
                                                tone: .neutral, animated: true))
            #expect(state.toolbarStatusLabel(language: .chinese) == "正在回复")
        }
    }

    @Test
    func runningInTheSourceWorkspaceIsNotAnUnavailableWarning() throws {
        let run = try run(status: "running")
        let agent = try #require(run.agents.first)
        #expect(conversationAgentGlyphStatus(run: run, agent: agent) == "running")
    }

    @Test
    func legacyCommandsKeepTheirOriginalTextAvailableWithoutRequestingMissingOutput() throws {
        let original = TranscriptBlock(id: "old-command", kind: .command,
            text: "python test.py\n--verbose", status: "completed")
        let publication = OrcaConversationPublication.project([original], context: "legacy", language: .english)
        let call = try #require(publication.messages.first?.blocks.first)
        #expect(call.type == "tool-call")
        #expect(call.input?.command == original.text)
        #expect(call.fullOutputItemId == nil)
        #expect(publication.messages.first?.blocks.count == 1)
    }

    private func operation(_ kind: WorkOperationKind, command: String = "python test.py") -> TranscriptBlock {
        let value = WorkOperationRecord(id: kind.rawValue, eventId: 1, kind: kind, status: .completed,
            command: command, targets: [WorkOperationTarget(path: "src/test.py")], durationMs: 20,
            detailsAvailable: true)
        return TranscriptBlock(id: kind.rawValue, kind: .command, text: command, operation: value)
    }

    private func run(status: String) throws -> RunSummary {
        try JSONDecoder().decode(RunSummary.self, from: Data("""
        {"runId":"run","status":"\(status)","workspace":"/qa","prompt":"QA",
         "createdAt":"2026-09-22","updatedAt":"2026-09-22","config":{},"syncedBack":false,
         "workspacesDeleted":false,"codexHomesDeleted":false,"workerActive":true,
         "workerAvailable":true,"eventCount":1,"agents":[
          {"agent":1,"name":"AGENT-001","status":"running","recommended":false,"finalized":false,
           "rejected":false,"workspaceAvailable":false,"reasoningTokenCounts":{}}]}
        """.utf8))
    }
}
