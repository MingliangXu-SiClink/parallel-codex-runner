import Foundation
import Testing
@testable import PCRRemoteMac

@Suite
struct AnswerNavigationTests {
    private func agents(_ count: Int) -> [RunAgentSummary] {
        (0..<count).map { index in
            let number = (index * 37) % count + 1
            return RunAgentSummary(
                agent: number, name: "AGENT-\(number)", role: number % 4 == 0 ? "synthesis" : nil,
                status: "success", seconds: 1, reasoningTokens: nil, reasoningTokenCounts: [:],
                codexThreadId: nil, error: nil, rejected: false, stale: false, recommended: false,
                finalized: false, workspaceAvailable: true, canAccept: true, canContinue: true, canRetry: false
            )
        }
    }

    @Test func numberingSurvivesReorderingAndDuplicateUpdates() throws {
        let input = agents(8)
        var order = WorkspaceSidebarOrder()
        order.move("8", relativeTo: "1", after: false, available: (1...8).map(String.init), machine: "here")
        for language in AppLanguage.allCases {
            let directory = AnswerDirectory(input + input, order: order, key: "here", language: language)
            #expect(directory.entries.count == input.count)
            #expect(directory.entries.first?.name == language.text("综合 2", "Synthesis 2"))
            for entry in directory.entries {
                #expect(entry.name == conversationAgentDisplayName(agentID: entry.id, agents: input, language: language))
            }
            let other = AnswerDirectory(input, order: order, key: "there", language: language)
            #expect(directory.entries.map(\.mark) != other.entries.map(\.mark))
            #expect(directory.entries.sorted { $0.id < $1.id }.map(\.mark)
                == other.entries.sorted { $0.id < $1.id }.map(\.mark))
        }
    }

    @Test func synthesizedAnswersDifferInShapeAndRepeatedCandidatesChangeColor() {
        let marks = AnswerDirectory(agents(9), order: .init(), key: "here", language: .english).entries.map(\.mark)
        #expect(marks[0] != marks[6])
        let layers = (1...3).map { AnswerIdentity.mark(position: $0, synthesis: true).strokes }
        #expect(layers[0] != layers[1] && layers[1] != layers[2] && layers[2] != layers[0])
        for mark in marks {
            #expect(mark.strokes.allSatisfy { $0.h <= 20 && $0.w <= 20 })
        }
    }

    @Test func filteringDoesNotRenumberOrResortResults() {
        let directory = AnswerDirectory(agents(8), order: WorkspaceSidebarOrder(), key: "here", language: .chinese)
        func ids(_ query: String) -> [Int] {
            directory.matching(query, excerpts: [8: "This works", 5: "Works as well", 4: "通勤时读书"],
                               recommended: 5, used: 4, language: .chinese).map(\.id)
        }
        #expect(ids("  ") == [1, 2, 3, 5, 6, 7, 4, 8])
        #expect(ids("agent 4") == [5])
        #expect(ids("Agent4") == [5])
        #expect(ids("综合 2") == [8])
        #expect(ids("综合2") == [8])
        #expect(ids("thisworks").isEmpty)
        #expect(ids("通勤") == [4])
        #expect(ids(" WORKS ") == [5, 8])
        #expect(ids("推荐") == [5] && ids("已采用") == [4])
        #expect(ids("unavailable").isEmpty)
    }

    @Test func changedExcerptsKeepTheirNeighborsUntilTheNextProjection() async throws {
        let first = AnswerSamples(scope: "workspace", text: [1: "先从容易的地方开始。放一本书在床头柜上", 2: "每天分享一小段感受"])
        let old = try await AnswerPreviews.prepare(first)
        let original = try #require(first.text[1])
        let update = AnswerSamples(scope: first.scope, text: [1: original, 2: "先从容易的地方开始。把阅读放在早餐之后"])
        let oldVisible = old.matching(update)
        #expect(oldVisible[1] == "先从容易的地方开始" && oldVisible[2] == nil)
        let new = try await AnswerPreviews.prepare(update, reusing: old)
        #expect(new.matching(update)[1] == "放一本书在床头柜上")
        #expect(new.matching(update)[2] == "把阅读放在早餐之后")
        #expect(new.matching(AnswerSamples(scope: "another", text: update.text)).isEmpty)
        #expect(new.matching(AnswerSamples(scope: first.scope, text: [:])).isEmpty)
        let long = AnswerSamples(scope: first.scope, text: [3: String(repeating: "长", count: 20_000)])
        #expect(long.text[3]?.count == 768)
        let cancelled = Task {
            withUnsafeCurrentTask { $0?.cancel() }
            return try await AnswerPreviews.prepare(long, reusing: new)
        }
        await #expect(throws: CancellationError.self) { _ = try await cancelled.value }
    }

    @Test func comparisonMenuPreparation() {
        let order = WorkspaceSidebarOrder()
        for count in [8, 128, 512] {
            let input = agents(count)
            var timings = [UInt64]()
            for _ in 0..<5 {
                let start = DispatchTime.now().uptimeNanoseconds
                let entries = AnswerDirectory(input, order: order, key: "fixture", language: .chinese).entries
                let menus = [entries.map(\.name), entries.map(\.name)]
                timings.append(DispatchTime.now().uptimeNanoseconds - start)
                #expect(menus.first?.count == count)
                #expect(menus.first == menus.last)
                #expect(menus.first?.last == "综合 \(count / 4)")
            }
            if ProcessInfo.processInfo.environment["PCR_MEASURE_NAVIGATION"] == "1" {
                print("PERF menu-preparation n=\(count) median-ms=\(Double(timings.sorted()[2]) / 1e6)")
            }
        }
    }
}
