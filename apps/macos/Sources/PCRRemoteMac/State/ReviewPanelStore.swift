import Combine
import Foundation

/// Diff panel, Agent diff-summary, and workspace file preview state extracted
/// from AppModel so file loading progress and diff fetches only re-render
/// review surfaces instead of the whole window.
@MainActor
final class ReviewPanelStore: ObservableObject {
    @Published var diffPresented = false
    @Published var diffContext: ReviewContext?
    @Published var diffSelectedFile: String?
    @Published var diffLoading = false
    @Published var diffText = ""
    @Published var diffTitle = "Changes"
    @Published var agentDiffSummaries: [String: AgentDiffSummary] = [:]
    @Published var agentDiffSummaryLoadingKeys: Set<String> = []
    @Published var workspaceFileLoading = false
    @Published var workspaceFileProgress: Double?
    // Panel visibility follows opening/closing, not the request's transient state.
    @Published var workspaceFilePresented = false
    @Published var workspaceFileIssue: WorkspaceFileIssue? {
        didSet {
            if workspaceFileIssue != nil && !workspaceFilePresented { workspaceFilePresented = true }
        }
    }
    @Published var workspaceDocument: WorkspaceFileDocument? {
        didSet {
            if workspaceDocument != nil && !workspaceFilePresented { workspaceFilePresented = true }
        }
    }
    @Published var workspaceDocumentHistory: [WorkspaceFileDocument] = []

    var reviewColumnPresented: Bool { diffPresented || workspaceFilePresented }
    var agentDiffSummaryTerminalKeys: Set<String> = []
    var workspaceFileRequestID = UUID()
    let agentReviewCache = AgentReviewCache()
    let fileComparisonCache = FileComparisonCache()
}
