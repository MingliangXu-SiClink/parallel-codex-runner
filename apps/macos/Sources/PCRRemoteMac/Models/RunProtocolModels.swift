import Foundation

struct TranscriptLinkOrigin: Codable, Hashable, Sendable {
    let runID: String
    let agent: Int
}

/// pcrd's authoritative continuation-source decision for a Run summary.
/// Older daemons omit it; clients then fall back to `continuationAgent`.
struct ContinuationSourceSummary: Codable, Hashable, Sendable {
    var agent: Int? = nil
    /// "finalized", "manual", "selected", "recommended", "eligible", or "none".
    var reason: String? = nil
    var eligibleAgents: [Int]? = nil
    var recommendBy: String? = nil
}

struct CodexOption: Codable, Identifiable, Hashable, Sendable {
    let label: String
    let value: String
    let selected: Bool

    var serviceTiers: [String]? = nil
    var defaultEffort: String? = nil
    var supportedEfforts: [String]? = nil

    var id: String { value }
}

struct AgentSpecServerEntry: Encodable, Sendable {
    let model: String?
    let effort: String?
    let fast: Bool?
    let fastMode: String?
    let count: Int

    init(_ spec: AgentSpecEntry) {
        model = spec.model.isEmpty ? nil : spec.model
        effort = spec.effort.isEmpty ? nil : spec.effort
        fastMode = spec.fast.rawValue
        fast = spec.fast.requestValue
        count = max(1, spec.count)
    }
}

func codexModelDisplayName(_ value: String) -> String {
    guard value.hasPrefix("gpt-"), value.count > 4 else { return value }
    let parts = value.dropFirst(4).split(separator: "-")
    guard let version = parts.first else { return value }
    let suffix = parts.dropFirst().map { $0.prefix(1).uppercased() + $0.dropFirst() }
    return (["GPT-\(version)"] + suffix).joined(separator: " ")
}

func concreteModel(_ value: String?) -> String {
    let text = (value ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    return ["auto", "automatic", "default", "inherit", "clear"].contains(text.lowercased()) ? "" : text
}

func resolvedCodexModel(current: String, options: CodexModelOptions?) -> String {
    [current, options?.effectiveModel ?? "", options?.configuredModel ?? ""]
        .map { concreteModel($0) }.first { !$0.isEmpty } ?? ""
}

func codexModelChoices(
    dynamic: [CodexOption]?, current: String, effective: String
) -> [CodexOption] {
    let selection = concreteModel(current).isEmpty ? concreteModel(effective) : concreteModel(current)
    var result: [CodexOption] = []
    for option in dynamic ?? [] where !concreteModel(option.value).isEmpty {
        guard !result.contains(where: { $0.value == option.value }) else { continue }
        result.append(CodexOption(label: codexModelDisplayName(option.label), value: option.value,
                                  selected: option.value == selection, serviceTiers: option.serviceTiers,
                                  defaultEffort: option.defaultEffort, supportedEfforts: option.supportedEfforts))
    }
    if !selection.isEmpty, !result.contains(where: { $0.value == selection }) {
        result.append(CodexOption(label: codexModelDisplayName(selection), value: selection, selected: true))
    }
    return result
}

func localizedCodexEffortLabel(_ value: String, language: AppLanguage) -> String {
    switch value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
    case "none": language.text("无", "None")
    case "minimal": language.text("最低", "Minimal")
    case "low": language.text("低", "Low")
    case "medium": language.text("中", "Medium")
    case "high": language.text("高", "High")
    case "xhigh": language.text("极高", "Extra high")
    case "max": language.text("最高", "Maximum")
    case "ultra": language.text("超强", "Ultra")
    default: value
    }
}

func codexEffortChoices(
    dynamic: [CodexOption]?,
    current: String,
    effective: String?,
    language: AppLanguage
) -> [CodexOption] {
    let selection = current.isEmpty ? concreteEffort(effective) : current
    var options = (dynamic ?? []).filter { !$0.value.isEmpty }
    if !selection.isEmpty, !options.contains(where: { $0.value == selection }) {
        options.append(CodexOption(label: selection, value: selection, selected: true))
    }
    return options.map {
        CodexOption(label: localizedCodexEffortLabel($0.label, language: language),
                    value: $0.value, selected: $0.value == selection)
    }
}

// Older daemons supplied the recommended level as "auto (high)".
func concreteEffort(_ value: String?) -> String {
    let text = (value ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    if text.hasPrefix("auto ("), text.hasSuffix(")") { return String(text.dropFirst(6).dropLast()) }
    return ["auto", "automatic", "default"].contains(text) ? "" : text
}

func resolvedEffort(_ current: String, for model: String, catalog: [CodexOption]?, options: CodexModelOptions?) -> String {
    let entry = catalog?.first { $0.value == model }
    let matching = options?.effectiveModel == model ? options : nil
    let supported = entry?.supportedEfforts ?? matching?.efforts.map(\.value).filter { !$0.isEmpty } ?? []
    let selected = concreteEffort(current)
    if !selected.isEmpty && (supported.isEmpty || supported.contains(selected)) { return selected }
    let recommended = concreteEffort(entry?.defaultEffort ?? matching?.effectiveEffort)
    if !recommended.isEmpty && (supported.isEmpty || supported.contains(recommended)) { return recommended }
    return supported.first ?? "medium"
}

struct CodexModelOptions: Codable, Sendable {
    let configuredModel: String?
    let configuredEffort: String?
    let configuredServiceTier: String?
    let effectiveModel: String?
    let effectiveEffort: String?
    let effectiveFast: String?
    var models: [CodexOption]
    let efforts: [CodexOption]
    var catalogContext: String? = nil
    var catalogRefreshing: Bool? = nil
    var catalogRevision: Int? = nil
}

struct ResumeSessionList: Decodable, Sendable {
    let workspace: String
    let sessions: [ResumeSession]
    let total: Int
}

struct ResumeSession: Decodable, Identifiable, Hashable, Sendable {
    let sessionId: String
    let title: String
    let cwd: String
    let updatedAt: Int?
    let createdAt: Int?
    let source: String
    let model: String
    let rolloutPath: String
    let preview: String
    let tokensUsed: Int?

    var id: String { sessionId }
    var displayTitle: String {
        let value = title.trimmingCharacters(in: .whitespacesAndNewlines)
        if !value.isEmpty { return value }
        let previewValue = preview.trimmingCharacters(in: .whitespacesAndNewlines)
        return previewValue.isEmpty ? "Previous conversation" : previewValue
    }
}

struct ResumeHistoryPage: Decodable, Sendable {
    let workspace: String
    let session: ResumeSession?
    let cursor: Int
    let nextCursor: Int
    let hasMore: Bool
    let totalEntries: Int
    let entries: [ResumeHistoryEntry]
}

struct ResumeHistoryEntry: Codable, Hashable, Sendable {
    let category: String
    let text: String
    var id: String = ""
    var turnId: String = ""
    var linkOrigin: TranscriptLinkOrigin? = nil
    var question: AgentQuestionPresentation? = nil
    var questions: [AgentQuestionPresentation]? = nil
    var inputOrigin: String? = nil
}

struct GetRunBody: Encodable, Sendable {
    let runId: String
    let includeEvents: Bool
    let cursor: Int
    let eventLimit: Int
    let eventMaxBytes: Int = 512 * 1024
    var workspaceId: String? = nil
}

struct ListRunsBody: Encodable, Sendable {
    let limit: Int
    let cursor: String?
    let maxBytes: Int
    let workspace: String?

    init(
        limit: Int,
        cursor: String? = nil,
        maxBytes: Int = 512 * 1024,
        workspace: String? = nil
    ) {
        self.limit = limit
        self.cursor = cursor
        self.maxBytes = maxBytes
        self.workspace = workspace
    }
}

struct GetAgentBody: Encodable, Sendable {
    let runId: String
    let agent: Int
    let includeDiff: Bool
    let includeEvents: Bool
    let cursor: Int
    let eventLimit: Int
    let eventMaxBytes: Int = 512 * 1024
    let transcriptItemsOnly: Bool
    let conversationItemsOnly: Bool
    let finalMessageCursor: Int
    let finalMessageMaxBytes: Int = 192 * 1024
}

struct RunTranscriptBody: Encodable, Sendable {
    let runId: String
    let cursor: Int
    var agent: Int? = nil
    var conversationItemsOnly: Bool = false
    var limit: Int = 256
    let maxBytes: Int = 512 * 1024
    let transcriptItemsOnly: Bool = true
}

struct RunStartBody: Encodable, Sendable {
    let workspaceId: String
    let prompt: String
    let numAgents: Int
    let maxParallel: Int?
    let serial: Bool
    let recommendBy: String
    let model: String?
    let effort: String?
    let resumeSessionId: String?
    let syncBack: Bool
    let keepWorkspaces: Bool
    let confirmLargeRun: Bool
    let fast: Bool?
    let synthesisAgents: Int
    let followUpDelay: Int
    let synthesisModel: String?
    let synthesisEffort: String?
    let synthesisFast: Bool?
    let subagents: Bool
    let subagentsLimit: Int
    let runsDir: String?
    let codexBin: String
    let agentSpecs: [AgentSpecServerEntry]?
    var fastMode: String? = nil
    var synthesisFastMode: String? = nil
    var importedConversationId: String? = nil
    var importedMessageIndices: [Int]? = nil
    var importedMessageRanges: [ChatGPTMessageRange]? = nil
}

struct PromptCommandReceiptBody<Body: Encodable & Sendable>: Encodable, Sendable {
    let commandId: String
    let action: String
    let body: Body
}

struct PromptCommandReceipt: Decodable, Sendable {
    let commandId: String
    let status: String
    let result: RunStartResponse?
    let error: PromptCommandReceiptError?
    let receiptStoreId: String?
    let recoveryOwnedByDaemon: Bool?
}

struct PromptCommandReceiptError: Decodable, Sendable {
    let code: String?
    let message: String?
}

struct RunContinueBody: Encodable, Sendable {
    let runId: String
    let agent: Int
    let prompt: String
    let numAgents: Int
    let maxParallel: Int?
    let automaticMaxParallel: Bool
    let serial: Bool
    let recommendBy: String
    let model: String
    let effort: String
    let fastMode: String
    let synthesisAgents: Int
    let followUpDelay: Int
    let synthesisModel: String
    let synthesisEffort: String
    let synthesisFastMode: String
    let syncBack: Bool
    let keepWorkspaces: Bool
    let subagents: Bool
    let subagentsLimit: Int
    let runsDir: String
    let codexBin: String
    let confirmLargeRun: Bool
    var agentSpecs: [AgentSpecServerEntry]? = nil
}

struct RunStopBody: Encodable, Sendable {
    let runId: String
    let waitSeconds: Double
}

struct RunDiscardBody: Encodable, Sendable {
    let runId: String
    let keepWorkspaces: Bool
    let waitSeconds: Double
}

struct RecoverFinalizationBody: Encodable, Sendable {
    let runId: String
    let syncWasApplied: Bool
}

struct AgentActionBody: Encodable, Sendable {
    let runId: String
    let agent: Int
}

struct AcceptAgentBody: Encodable, Sendable {
    let runId: String
    let agent: Int
    let waitSeconds: Double
    let keepWorkspaces: Bool
    let syncBack: Bool
}

struct RejectAgentBody: Encodable, Sendable {
    let runId: String
    let agent: Int
    let rejected: Bool
}

struct AddAgentsBody: Encodable, Sendable {
    let runId: String
    let count: Int
    let confirmLargeRun: Bool
}

struct UpdateSynthesisBody: Encodable, Sendable {
    let runId: String
    let synthesisAgents: Int
    let synthesisModel: String?
    let synthesisEffort: String?
    let synthesisFast: Bool?
    var synthesisFastMode: String? = nil
}

struct DiffBody: Encodable, Sendable {
    let runId: String
    let agent: Int
    let cursor: Int
    let limit: Int
    var fullContext = false
    var snapshotId: String? = nil
}

struct ModelOptionsBody: Encodable, Sendable {
    let model: String?
    let effort: String?
}

struct ResumeSessionsBody: Encodable, Sendable {
    let workspaceId: String
    let includeNonInteractive: Bool
    let limit: Int
}

struct ResumeHistoryBody: Encodable, Sendable {
    let workspaceId: String
    let sessionId: String
    let cursor: Int
    let limit: Int
    let maxBytes: Int
    let conversationItemsOnly: Bool
}

struct RunHistoryBody: Encodable, Sendable {
    let runId: String
    let cursor: Int
    let limit: Int
    let maxBytes: Int
    let conversationItemsOnly: Bool
}

struct PromptHistoryListBody: Encodable, Sendable {
    let workspaceId: String
    let sessionId: String?
}

struct PromptHistoryAppendBody: Encodable, Sendable {
    let workspaceId: String
    let sessionId: String?
    let prompt: String
}

struct PromptHistoryResponse: Decodable, Sendable {
    let entries: [String]
}
