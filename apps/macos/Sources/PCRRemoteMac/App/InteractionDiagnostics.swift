import AppKit
import CryptoKit
import Foundation

/// Opt-in local measurement of the ordinary navigation path. It never starts
/// reads, changes selection, flushes layout, or records conversation text.
struct ConversationRenderDiagnostics: Codable, Equatable, Sendable {
    let workspaceID: String
    let runID: String
    let agent: Int
    let historyCount: Int
    let historyComplete: Bool
    let historySHA256: String
    let bodyCursor: Int
    let conversationCursor: Int?
    let workCursor: Int
    let eventCount: Int
    let bodyComplete: Bool
    let answerComplete: Bool
    let answerSHA256: String
    let conversationSHA256: String?

    var complete: Bool { historyComplete && bodyComplete && answerComplete }
}

@MainActor
enum InteractionDiagnostics {
    private struct Pending {
        let id: UUID
        let kind: String
        let workspaceID: String
        let agent: Int?
        let started: TimeInterval
        let inputTimestamp: TimeInterval?
        var lastSnapshot: ConversationRenderDiagnostics?
    }

    private struct Record: Encodable, Sendable {
        let id: UUID
        let kind: String
        let stage: String
        let at: Date
        let wallTime: TimeInterval
        let actionElapsed: TimeInterval
        let inputElapsed: TimeInterval?
        let snapshot: ConversationRenderDiagnostics?
        let itemCount: Int?
    }

    private static let path = UserDefaults.standard.string(forKey: "PCRInteractionDiagnosticsPath")
    static var enabled: Bool { path?.isEmpty == false }
    static var isMeasuring: Bool { pending != nil }
    private static var pending: Pending?
    private static let writer = DispatchQueue(label: "pcr.interaction-diagnostics", qos: .utility)

    static func begin(_ kind: String, workspaceID: String, agent: Int? = nil) {
        guard enabled else { return }
        if let pending { emit(pending, stage: "superseded") }
        let now = ProcessInfo.processInfo.systemUptime
        let input = NSApp.currentEvent.flatMap { event -> TimeInterval? in
            guard [.leftMouseDown, .leftMouseUp, .keyDown, .keyUp].contains(event.type),
                  event.timestamp <= now, now - event.timestamp < 3 else { return nil }
            return event.timestamp
        }
        let next = Pending(id: UUID(), kind: kind, workspaceID: workspaceID, agent: agent,
            started: now, inputTimestamp: input)
        pending = next
        emit(next, stage: "action")
    }

    /// Called at the end of the ordinary display pass, when the visible native
    /// collection has committed the corresponding snapshot and has no pending
    /// layout/drawing. This is frame submission, not a WindowServer presentation
    /// timestamp; screenshots independently verify the visible content.
    /// Freshness still needs comparison with authoritative service data; this
    /// record explicitly includes completeness and cursors, not a cached pass.
    static func frameSubmitted(_ snapshot: ConversationRenderDiagnostics, itemCount: Int) {
        guard var current = pending, current.workspaceID == snapshot.workspaceID,
              current.agent == nil || current.agent == snapshot.agent else { return }
        guard current.lastSnapshot != snapshot else { return }
        current.lastSnapshot = snapshot
        emit(current, stage: snapshot.complete ? "complete_frame_submission" : "partial_frame_submission",
            snapshot: snapshot, itemCount: itemCount)
        pending = snapshot.complete ? nil : current
    }

    private static func emit(_ current: Pending, stage: String,
                             snapshot: ConversationRenderDiagnostics? = nil, itemCount: Int? = nil) {
        guard let path else { return }
        let now = ProcessInfo.processInfo.systemUptime
        let record = Record(id: current.id, kind: current.kind, stage: stage, at: Date(),
            wallTime: Date().timeIntervalSince1970,
            actionElapsed: now - current.started, inputElapsed: current.inputTimestamp.map { now - $0 },
            snapshot: snapshot, itemCount: itemCount)
        writer.async {
            let url = URL(fileURLWithPath: path)
            let encoder = JSONEncoder()
            encoder.dateEncodingStrategy = .iso8601
            guard var data = try? encoder.encode(record) else { return }
            data.append(0x0A)
            if !FileManager.default.fileExists(atPath: path) {
                guard FileManager.default.createFile(atPath: path, contents: nil,
                    attributes: [.posixPermissions: 0o600]) else { return }
            }
            guard let file = try? FileHandle(forWritingTo: url) else { return }
            defer { try? file.close() }
            do { try file.seekToEnd(); try file.write(contentsOf: data) } catch { return }
        }
    }
}

@MainActor
extension AppModel {
    var conversationRenderDiagnostics: ConversationRenderDiagnostics? {
        guard InteractionDiagnostics.enabled, let workspaceID = selectedWorkspaceID,
              let run = activeRun, let agent = selectedAgent,
              let transcript = transcripts[agent], transcript.sourceRunID == run.runId,
              transcript.sourceAgent == agent else { return nil }
        let key = WorkspaceRunViewKey(machineID: currentMachineContextID,
            workspaceID: workspaceID, runID: run.runId)
        let workComplete = !transcript.hasMore && transcript.cursor >= run.eventCount
        let conversationComplete = transcript.conversation.map {
            !$0.hasMore && $0.cursor >= run.eventCount
        } ?? false
        // The formatter merges the complete work stream with the independent
        // conversation range. Either complete source supplies the whole body;
        // an older conversation cursor must not reject a fully loaded stream.
        let cursor = max(transcript.conversation?.cursor ?? 0, transcript.cursor)
        func digest(_ text: String) -> String {
            SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
        }
        let importKey = selectedImportedHistoryKey
        let archiveReady = importKey == nil || importedHistory(for: importKey) != nil
        return ConversationRenderDiagnostics(workspaceID: workspaceID, runID: run.runId, agent: agent,
            historyCount: resumeHistory.count,
            historyComplete: runViewStateStore.snapshot(for: key)?.historyLoaded == true && archiveReady,
            historySHA256: digest(resumeHistory.map { [$0.id, $0.category, $0.text].joined(separator: "\u{1f}") }.joined(separator: "\u{1e}")),
            bodyCursor: cursor, conversationCursor: transcript.conversation?.cursor,
            workCursor: transcript.cursor, eventCount: run.eventCount,
            bodyComplete: workComplete || conversationComplete,
            answerComplete: !selectedAgentAnswerNeedsRefresh(run: run, selectedAgent: agent, transcripts: transcripts),
            answerSHA256: digest(transcript.finalMessage),
            conversationSHA256: transcript.conversation.map { conversation in
                digest(conversation.items.map { [String($0.eventID), $0.block.kind.rawValue, $0.block.text]
                    .joined(separator: "\u{1f}") }.joined(separator: "\u{1e}"))
            })
    }
}
