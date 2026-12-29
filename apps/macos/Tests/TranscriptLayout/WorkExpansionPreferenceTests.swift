import Foundation
import Testing
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct WorkExpansionPreferenceTests {
    @Test
    func changingDefaultKeepsTheSameTranscriptAndDoesNotRewriteRetiredWindowState() throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        let context = try #require(model.selectedAgentWorkContextKey)
        let oldKeys = [context + "|operation"]
        UserDefaults.standard.set(oldKeys, forKey: "ParallelCodex.WorkOperations")
        model.workExpandedByDefault = false
        let body = model.selectedTranscriptBlocks
        let revision = model.transcriptProjectionGeneration
        #expect(!model.showsSelectedAgentWork)
        #expect(body.contains { $0.kind == .thought })
        for value in [true, false] {
            model.setWorkExpandedByDefault(value)
            #expect(model.showsSelectedAgentWork == value)
            #expect(model.selectedTranscriptBlocks == body)
            #expect(model.transcriptProjectionGeneration == revision)
            #expect(AppAppearanceStore.loadWorkExpandedByDefault() == value)
            #expect(UserDefaults.standard.stringArray(forKey: "ParallelCodex.WorkOperations") == oldKeys)
        }
    }

    @Test
    func runningAgentDoesNotForceWorkOpenAgainstPreference() throws {
        let fixture = try Fixture(running: true)
        defer { fixture.close() }
        let model = fixture.model
        model.workExpandedByDefault = false
        #expect(model.selectedAgentSummary?.isTerminal == false)
        #expect(!model.showsSelectedAgentWork)
        model.setWorkExpandedByDefault(true)
        #expect(model.showsSelectedAgentWork)
        model.setWorkExpandedByDefault(false)
        model.transcripts[1]?.blocks.insert(TranscriptBlock(id: "new", kind: .thought, text: "New work"), at: 1)
        #expect(!model.showsSelectedAgentWork)
    }

    @Test
    func oldWindowSnapshotsCannotOverrideTheCurrentDefaultOnReopening() throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        let key = try #require(fixture.model.selectedAgentWorkContextKey) + "|default"
        UserDefaults.standard.set([key: true], forKey: "ParallelCodex.WorkSections")
        AppAppearanceStore.saveWorkExpandedByDefault(false)
        let reopened = try Fixture()
        defer { reopened.close() }
        #expect(!reopened.model.showsSelectedAgentWork)
    }

    @Test
    func preferenceAlsoAppliesWhenReturningToAnotherAgent() throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        model.workExpandedByDefault = false
        for enabled in [true, false] {
            model.selectedAgent = 1
            model.setWorkExpandedByDefault(enabled)
            model.selectedAgent = 2
            #expect(model.showsSelectedAgentWork == enabled)
            model.selectedAgent = nil
            #expect(!model.showsSelectedAgentWork)
        }
    }

    @Test
    func settingUpdatesExistingWindowsAndPersistsForReopenedWindows() throws {
        let main = try Fixture()
        defer { main.close() }
        main.model.workExpandedByDefault = true
        main.model.setWorkExpandedByDefault(false)
        let secondary = try Fixture()
        defer { secondary.close() }
        let collapsed = secondary.model.selectedTranscriptBlocks

        main.model.setWorkExpandedByDefault(true)
        #expect(secondary.model.workExpandedByDefault)
        #expect(secondary.model.showsSelectedAgentWork)
        let reopened = AppModel(windowID: UUID())
        defer { reopened.stopWindowObservation() }
        #expect(reopened.workExpandedByDefault)

        main.model.setWorkExpandedByDefault(false)
        #expect(!secondary.model.workExpandedByDefault)
        #expect(secondary.model.selectedTranscriptBlocks == collapsed)
        #expect(!reopened.workExpandedByDefault)
    }

    @MainActor
    private final class Fixture {
        let model: AppModel
        let saved: [String: Any]
        let keys = ["ParallelCodex.WorkExpandedByDefault", "ParallelCodex.WorkSections", "ParallelCodex.WorkOperations"]

        init(running: Bool = false) throws {
            saved = Dictionary(uniqueKeysWithValues: keys.compactMap { key in
                UserDefaults.standard.object(forKey: key).map { (key, $0) }
            })
            model = AppModel(windowID: UUID())
            model.selectedWorkspaceID = "work-expansion-test"
            model.activeRun = try JSONDecoder().decode(RunSummary.self, from: JSONSerialization.data(withJSONObject: [
                "runId": "run", "status": running ? "running" : "completed", "workspace": "/qa", "prompt": "Question",
                "createdAt": "2026-09-18T00:00:00Z", "updatedAt": "2026-09-18T00:00:00Z", "config": [:],
                "syncedBack": false, "workspacesDeleted": false, "codexHomesDeleted": false,
                "workerActive": running, "workerAvailable": false, "eventCount": 1,
                "agents": (1...2).map { ["agent": $0, "name": "Agent \($0)", "status": running ? "running" : "success",
                    "reasoningTokenCounts": [:], "rejected": false, "recommended": false, "finalized": false] },
            ]))
            model.selectedAgent = 1
            for agent in 1...2 {
                model.transcripts[agent] = AgentTranscript(sourceRunID: "run", sourceAgent: agent,
                    blocks: [
                        TranscriptBlock(id: "thought", kind: .thought, text: "Planning work"),
                        TranscriptBlock(id: "answer", kind: .output, text: "Answer"),
                    ],
                    hasMore: false, finalMessageHasMore: false)
            }
        }

        func close() {
            model.stopWindowObservation()
            for key in keys { UserDefaults.standard.set(saved[key], forKey: key) }
        }
    }
}
