import AppKit
import Combine
import Foundation
import SwiftUI

@MainActor
final class AppModel: ObservableObject {
    @Published var workbenchPanel: WorkbenchPanel?
    @Published var appLanguage = AppLanguage.load()
    @Published var appColorMode = AppAppearanceStore.loadColorMode()
    @Published var appAccentColor = AppAppearanceStore.loadAccentColor()
    @Published var appTextSize = AppAppearanceStore.loadTextSize()
    @Published var workExpandedByDefault = AppAppearanceStore.loadWorkExpandedByDefault()
    private static let interfacePreferencesDidChange = Notification.Name("ParallelCodex.InterfacePreferencesDidChange")
    private var interfacePreferenceObservation: AnyCancellable?
    private static let workExpansionPreferenceDidChange = Notification.Name("ParallelCodex.WorkExpansionPreferenceDidChange")
    private var workExpansionPreferenceObservation: AnyCancellable?
    private var conversationTrashObservation: AnyCancellable?
    let conversationTrash: ConversationTrashStore
    @Published var completionNotificationsEnabled = AppAppearanceStore
        .loadCompletionNotificationsEnabled()
    let updateStore = MacOSUpdateStore()
    var macOSUpdateAvailable: MacOSUpdateInfo? {
        get { updateStore.available }
        set { updateStore.available = newValue }
    }
    var macOSUpdateChecked: Bool {
        get { updateStore.checked }
        set { updateStore.checked = newValue }
    }
    var macOSUpdateChecking: Bool {
        get { updateStore.checking }
        set { updateStore.checking = newValue }
    }
    var macOSUpdateDownloading: Bool {
        get { updateStore.downloading }
        set { updateStore.downloading = newValue }
    }
    var macOSUpdateError: String? {
        get { updateStore.error }
        set { updateStore.error = newValue }
    }
    var macOSPreparedUpdate: MacOSPreparedUpdate? {
        get { updateStore.prepared }
        set { updateStore.prepared = newValue }
    }
    var macOSUpdateReminderDismissed: Bool {
        get { updateStore.reminderDismissed }
        set { updateStore.reminderDismissed = newValue }
    }
    var macOSUpdateRestarting: Bool {
        get { updateStore.restarting }
        set { updateStore.restarting = newValue }
    }
    var automaticMacOSUpdateCheckStarted: Bool {
        get { updateStore.automaticCheckStarted }
        set { updateStore.automaticCheckStarted = newValue }
    }
    weak var applicationDelegate: ParallelCodexAppDelegate?
    @Published var daemonOnline = false
    @Published var eventStreamConnected = false
    var eventStreamTask: Task<Void, Never>?
    var eventStreamCursor = EventStreamCursor()
    var eventStreamRefreshTasks: [String: Task<Void, Never>] = [:]
    var eventStreamPendingRefreshes: [String: @MainActor (AppModel) async -> Void] = [:]
    @Published var statusText = "Connecting"
    @Published var connectionLoading = true
    @Published var connectionErrorMessage: String?
    @Published var statusRefreshErrorMessage: String?
    var healthReadTasks: [String: Task<HealthResponse, Error>] = [:]
    var pendingRegistryResets: [String: UUID] = [:]
    @Published var liveConversationWarning: String?
    var liveConversationNeedsAction = false
    @Published var workspaces: [RemoteWorkspace] = []
    @Published var devices: [RemoteDevice] = []
    @Published var machines: [RelayMachine] = []
    @Published var selectedMachineID: String?
    @Published var machineSelectionInProgress = false
    @Published var machineSelectionTargetID: String?
    @Published var machinePairingPresented = false
    let pairingStore = PairingStore()
    var machinePairingCode: String {
        get { pairingStore.machinePairingCode }
        set { pairingStore.machinePairingCode = newValue }
    }
    var machinePairingInProgress: Bool {
        get { pairingStore.machinePairingInProgress }
        set { pairingStore.machinePairingInProgress = newValue }
    }
    var machinePairingError: String? {
        get { pairingStore.machinePairingError }
        set { pairingStore.machinePairingError = newValue }
    }
    @Published var selectedWorkspaceID: String?
    @Published var workspaceContextLoadingID: String?
    @Published var remoteTurnTransition: RemoteTurnTransition?
    var remoteTurnTransitionInProgress: Bool {
        remoteTurnTransition?.matches(
            machineID: currentMachineContextID,
            workspaceID: selectedWorkspaceID,
            conversationID: selectedConversationID
        ) == true
    }
    @Published var workspaceRevision = 0
    @Published var workspaceDirectoryIsCached = false
    @Published var workspaceDirectoryLoaded = false
    var workspaceDirectoriesByMachine: [String: [CachedWorkspaceDirectoryEntry]] = [:]
    let browserStore = WorkspaceBrowserStore()
    @Published var browserPresented = false
    var browserPage: DirectoryPage? {
        get { browserStore.page }
        set { browserStore.page = newValue }
    }
    var browserRoots: FileSystemRoots? {
        get { browserStore.roots }
        set { browserStore.roots = newValue }
    }
    var browserLoading: Bool {
        get { browserStore.loading }
        set { browserStore.loading = newValue }
    }
    var browserLoadingNextPage: Bool {
        get { browserStore.loadingNextPage }
        set { browserStore.loadingNextPage = newValue }
    }
    var browserPaginationError: String? {
        get { browserStore.paginationError }
        set { browserStore.paginationError = newValue }
    }
    var browserAdding: Bool {
        get { browserStore.adding }
        set { browserStore.adding = newValue }
    }
    var browserError: String? {
        get { browserStore.error }
        set { browserStore.error = newValue }
    }
    var showHiddenFiles: Bool {
        get { browserStore.showHiddenFiles }
        set { browserStore.showHiddenFiles = newValue }
    }
    @Published var errorNotice: AppErrorNotice?
    var errorMessage: String? {
        get { errorNotice?.message(language: appLanguage) }
        set { errorNotice = newValue.map { .message($0) } }
    }
    @Published var relay = RelayStatus(
        configured: false,
        paired: false,
        baseUrl: nil,
        macDeviceId: nil,
        deviceName: nil,
        pairingId: nil,
        pairingUri: nil,
        pairingExpiresAt: nil,
        userId: nil,
        trustedAndroidDevices: 0,
        trustedControllers: nil
    )
    @Published var pairingPresented = false
    var pairingIsLoading: Bool {
        get { pairingStore.pairingIsLoading }
        set { pairingStore.pairingIsLoading = newValue }
    }
    var pairingError: String? {
        get { pairingStore.pairingError }
        set { pairingStore.pairingError = newValue }
    }
    @Published var relayLink: RelayLinkInfo?

    let promptDraft = PromptDraftState()
    var prompt: String {
        get { promptDraft.text }
        set { promptDraft.setText(newValue) }
    }
    @Published var settings = RunSettings()
    @Published var settingsPresented = false
    @Published var defaultSettings = RunSettings()
    @Published var defaultSettingsLoading = false
    @Published var defaultSettingsSaving = false
    @Published var defaultSettingsError: String?
    @Published var defaultSettingsOptionsError: String?
    @Published var defaultPrimaryModelOptions: CodexModelOptions?
    @Published var defaultSynthesisModelOptions: CodexModelOptions?
    @Published var storageSummary: StorageSummary?
    @Published var storageSummaryLoading = false
    @Published var storageSummaryError: String?
    @Published var storageCleaningRunIDsByMachine: [String: String] = [:]
    private var activeRunValue: RunSummary?
    let activeRunMetrics = ActiveRunMetrics()
    /// High-frequency run-time state (streaming ticks, workspace polls,
    /// follow-up countdowns).  Moved out of AppModel's own @Published
    /// surface so that settings/connection views are not re-rendered on
    /// every tick.  AppModel forwards these via computed properties below.
    let convState = ConversationRunState()
    var activeRun: RunSummary? {
        get { activeRunValue }
        set {
            guard activeRunValue != newValue else { return }
            if activeRunValue?.readerState != newValue?.readerState {
                objectWillChange.send()
            }
            activeRunValue = newValue
            activeRunMetrics.update(newValue)
        }
    }
    // MARK: - ConversationRunState forwarding (no @Published on AppModel;
    // changes publish via convState.objectWillChange only).
    var workspaceConversations: [WorkspaceConversationSummary] {
        get { convState.workspaceConversations }
        set { convState.workspaceConversations = newValue }
    }
    var selectedConversationID: String? {
        get { convState.selectedConversationID }
        set { convState.selectedConversationID = newValue }
    }
    @Published var conversationSearchMatchesByRun: [String: ConversationTextMatch] = [:]
    @Published var conversationSearchLoading = false
    @Published var conversationSearchError: String?
    @Published var conversationSearchNavigation: ConversationSearchNavigation?
    @Published var chatGPTSearchExcerpts: [String: String] = [:]
    @Published var importedHistoryLoad: ImportedHistoryLoad?
    let importedHistoryCache: NSCache<NSString, ImportedConversationHistory> = {
        let cache = NSCache<NSString, ImportedConversationHistory>()
        cache.totalCostLimit = 32 * 1024 * 1024
        cache.countLimit = 12
        return cache
    }()
    var chatGPTSearchMessageIndices: [String: Int] = [:]
    var chatGPTImportsByWorkspace: [String: [String: ChatGPTImportSummary]] = [:]
    var conversationSearchGeneration = UUID()
    @Published var conversationNavigationTarget: ConversationNavigationTarget?
    @Published var historicalConversationTurn: WorkspaceRunViewKey?
    var openingConversationID: String? { conversationNavigationTarget?.conversationID }
    @Published var conversationRenameRequest: ConversationRenameRequest?
    @Published var conversationDeleteRequest: ConversationDeleteRequest?
    @Published var lastDeletedConversation: DeletedConversation?
    var conversationTitlesTask: Task<Void, Never>?
    @Published var promptFocusRequestSequence = 0
    var conversationIndexLoading: Bool {
        get { convState.conversationIndexLoading }
        set { convState.conversationIndexLoading = newValue }
    }
    var selectedAgent: Int? {
        get { convState.selectedAgent }
        set { convState.selectedAgent = newValue }
    }
    var pendingAgentSelection: Int? {
        get { convState.pendingAgentSelection }
        set { convState.pendingAgentSelection = newValue }
    }
    var transcripts: [Int: AgentTranscript] {
        get { convState.transcripts }
        set { convState.transcripts = newValue }
    }
    var loadingAgentKeys: Set<String> {
        get { convState.loadingAgentKeys }
        set { convState.loadingAgentKeys = newValue }
    }
    var resumeSessions: [ResumeSession] {
        get { convState.resumeSessions }
        set { convState.resumeSessions = newValue }
    }
    var resumeHistory: [ResumeHistoryEntry] {
        get { convState.resumeHistory }
        set { convState.resumeHistory = newValue }
    }
    let modelOptionsCache: CodexModelOptionsCache
    @Published var modelOptionsRevision = 0
    @Published var loadingPrimaryModelOptionsContexts: Set<CodexModelOptionsContext> = []
    var primaryModelOptionsLoading: Bool {
        loadingPrimaryModelOptionsContexts.contains(primaryModelOptionsContext) && codexModelCatalog == nil
    }
    var primaryModelOptionsContext: CodexModelOptionsContext {
        CodexModelOptionsContext(machineID: currentMachineContextID, model: settings.model)
    }
    var synthesisModelOptionsContext: CodexModelOptionsContext {
        CodexModelOptionsContext(machineID: currentMachineContextID, model: settings.synthesisModel)
    }
    var primaryModelOptions: CodexModelOptions? {
        modelOptionsCache.options(for: primaryModelOptionsContext)
    }
    var synthesisModelOptions: CodexModelOptions? {
        modelOptionsCache.options(for: synthesisModelOptionsContext)
    }
    var codexModelCatalog: [CodexOption]? {
        modelOptionsCache.models(for: currentMachineContextID)
    }
    @Published var modelOptionsError: String?
    var isRunOperationInProgress: Bool {
        get { convState.isRunOperationInProgress }
        set { convState.isRunOperationInProgress = newValue }
    }
    var runOperationsByContext: [String: RunOperationKind] {
        get { convState.runOperationsByContext }
        set { convState.runOperationsByContext = newValue }
    }
    var pendingPromptSubmission: PersistedPromptSubmission? {
        get { convState.pendingPromptSubmission }
        set { convState.pendingPromptSubmission = newValue }
    }
    var storageConfirmationMessage: String? {
        get { convState.storageConfirmationMessage }
        set { convState.storageConfirmationMessage = newValue }
    }
    let reviewStore = ReviewPanelStore()
    var diffPresented: Bool {
        get { reviewStore.diffPresented }
        set { reviewStore.diffPresented = newValue }
    }
    @Published var resultsInspectorVisible = false {
        didSet {
            guard oldValue != resultsInspectorVisible, !AppLaunchMode.isUISmokeTest else { return }
            UserDefaults.standard.set(resultsInspectorVisible, forKey: resultsInspectorVisibilityKey)
        }
    }
    var diffContext: ReviewContext? {
        get { reviewStore.diffContext }
        set { reviewStore.diffContext = newValue }
    }
    var diffSelectedFile: String? {
        get { reviewStore.diffSelectedFile }
        set { reviewStore.diffSelectedFile = newValue }
    }
    @Published var comparisonRequest: AgentComparisonRequest?
    var diffLoading: Bool {
        get { reviewStore.diffLoading }
        set { reviewStore.diffLoading = newValue }
    }
    var diffText: String {
        get { reviewStore.diffText }
        set { reviewStore.diffText = newValue }
    }
    var diffTitle: String {
        get { reviewStore.diffTitle }
        set { reviewStore.diffTitle = newValue }
    }
    var agentDiffSummaries: [String: AgentDiffSummary] {
        get { reviewStore.agentDiffSummaries }
        set { reviewStore.agentDiffSummaries = newValue }
    }
    var agentReviewCache: AgentReviewCache { reviewStore.agentReviewCache }
    var agentDiffSummaryLoadingKeys: Set<String> {
        get { reviewStore.agentDiffSummaryLoadingKeys }
        set { reviewStore.agentDiffSummaryLoadingKeys = newValue }
    }
    var agentDiffSummaryTerminalKeys: Set<String> {
        get { reviewStore.agentDiffSummaryTerminalKeys }
        set { reviewStore.agentDiffSummaryTerminalKeys = newValue }
    }
    var workspaceFileLoading: Bool {
        get { reviewStore.workspaceFileLoading }
        set { reviewStore.workspaceFileLoading = newValue }
    }
    var workspaceFileProgress: Double? {
        get { reviewStore.workspaceFileProgress }
        set { reviewStore.workspaceFileProgress = newValue }
    }
    var workspaceFilePresented: Bool {
        get { reviewStore.workspaceFilePresented }
        set { reviewStore.workspaceFilePresented = newValue }
    }
    var reviewColumnPresented: Bool { reviewStore.reviewColumnPresented }
    var fileComparisonCache: FileComparisonCache { reviewStore.fileComparisonCache }
    var workspaceFileIssue: WorkspaceFileIssue? {
        get { reviewStore.workspaceFileIssue }
        set { reviewStore.workspaceFileIssue = newValue }
    }
    var workspaceFileRequestID: UUID {
        get { reviewStore.workspaceFileRequestID }
        set { reviewStore.workspaceFileRequestID = newValue }
    }
    var runOperationIssues: [String: RunOperationIssue] {
        get { convState.runOperationIssues }
        set { convState.runOperationIssues = newValue }
    }
    var workspaceDocument: WorkspaceFileDocument? {
        get { reviewStore.workspaceDocument }
        set { reviewStore.workspaceDocument = newValue }
    }
    var workspaceDocumentHistory: [WorkspaceFileDocument] {
        get { reviewStore.workspaceDocumentHistory }
        set { reviewStore.workspaceDocumentHistory = newValue }
    }
    @Published var addAgentsPresented = false
    @Published var additionalAgentCount = 1
    @Published var queuePresented = false
    var followUpQueue: [QueuedFollowUp] {
        get { convState.followUpQueue }
        set { convState.followUpQueue = newValue }
    }
    @Published var queueIssue: String? {
        didSet { if queueIssue == nil { queueIssueRecovery = nil } }
    }
    var queueIssueRecovery: (workspaceKey: String, proof: FollowUpQueueReplacementProof, message: String)?
    @Published var queueEditRequest: QueuedFollowUp?
    var daemonFollowUpSnapshot: RemoteFollowUpQueue? {
        get { convState.daemonFollowUpSnapshot }
        set { convState.daemonFollowUpSnapshot = newValue }
    }
    var followUpSecondsRemaining: Int? {
        get { convState.followUpSecondsRemaining }
        set { convState.followUpSecondsRemaining = newValue }
    }
    var promptHistoryEntries: [String] {
        get { promptDraft.historyEntries }
        set { promptDraft.setHistoryEntries(newValue) }
    }
    var promptHistoryIndex: Int {
        get { promptDraft.historyIndex }
        set { promptDraft.setHistoryIndex(newValue) }
    }
    var expandedQuestionRequests: Set<String> {
        get { convState.expandedQuestionRequests }
        set { convState.expandedQuestionRequests = newValue }
    }
    let operationReader = WorkOperationReader()

    let client: PcrdClient
    let questionAnswers: AgentAnswerOutbox
    let resultsInspectorVisibilityKey: String
    let desktopStateStore: DesktopStateStore
    let feedback: FeedbackModel
    let domainRepositories: ClientDomainRepositories
    let transcriptScrollMemory: TranscriptScrollMemory
    var loadedWorkspaceID: String?
    var conversationIndexTask: Task<Void, Never>?
    var conversationIndexRequestID = 0
    var conversationNavigationRequestID = 0
    var workspaceEntryDefaultNavigationRequestID: Int?
    var runPollingTasks: [WorkspaceRunViewKey: Task<Void, Never>] = [:]
    var runPollingTokens: [WorkspaceRunViewKey: UUID] = [:]
    var runSummariesByContext: [WorkspaceRunViewKey: RunSummary] {
        get { domainRepositories.turns.runSummariesByContext }
        set { domainRepositories.turns.runSummariesByContext = newValue }
    }
    var conversationPreloadTask: Task<Void, Never>?
    var conversationPreloadToken: UUID?
    var conversationReadTasks: [WorkspaceRunViewKey: Task<Void, Never>] = [:]
    var conversationReadTokens: [WorkspaceRunViewKey: UUID] = [:]
    var conversationReadDelays: [WorkspaceRunViewKey: InterruptibleDelay] = [:]
    var conversationAgentReadTokens: [String: UUID] = [:]
    var conversationReadDemands: [String: ClientReadDemand] = [:]
    var focusedConversationReadKey: String?
    var focusedConversationHistoryKey: String?
    var conversationFocusRevision = 0
    var conversationFocusChangedAt = ContinuousClock.now
    var conversationHistoryTasks: [WorkspaceRunViewKey: Task<String?, Never>] = [:]
    var conversationHistoryTokens: [WorkspaceRunViewKey: UUID] = [:]
    var workspaceContextTask: Task<Void, Never>?
    var preloadedConversationKeys: Set<WorkspaceRunViewKey> = []
    var warmedWorkingConversationKeys: Set<WorkspaceRunViewKey> = []
    var conversationPreloadRetryAfter: [WorkspaceRunViewKey: Date] = [:]
    var followUpTask: Task<Void, Never>?
    var daemonFollowUpMonitorToken: UUID?
    var followUpCoordinatorTask: Task<Void, Never>?
    var backgroundFollowUpKeys: Set<String> = []
    var daemonFollowUpQueueConfirmedMachines: Set<String> = []
    var daemonFollowUpSnapshotsByWorkspace: [String: RemoteFollowUpQueue] = [:]
    var daemonFollowUpRevisionsByWorkspace: [String: Int] = [:]
    var followUpAdmissionChecksByWorkspace: [String: Int] = [:]
    var followUpAdmissionCapabilityChecksByMachine: [String: Date] = [:]
    var followUpEnqueueTask: Task<Bool, Never>?
    var followUpEnqueueCount = 0
    var synthesisSettingsTasks: [String: Task<Void, Never>] = [:]
    var synthesisSettingsTaskTokens: [String: UUID] = [:]
    var defaultSettingsNeedsSave = false
    var defaultSettingsBaseline: RunSettings?
    var dirtyDefaultSettingFields: Set<WorkspaceSettingField> = []
    var promptDraftSaveTask: Task<Void, Never>?
    var workspaceFileTask: Task<Void, Never>?
    var defaultSettingsLoaded = false
    var storageSummaryRequestID = 0
    var defaultPrimaryOptionsRequestID = 0
    var defaultSynthesisOptionsRequestID = 0
    var resumeHistoryRequestID = 0
    var defaultModelOptionErrors: [String: String] = [:]
    var modelOptionErrors: [String: String] = [:]
    var defaultSettingsStates: [String: DefaultSettingsContextState] {
        get { domainRepositories.machines.defaultSettingsStates }
        set { domainRepositories.machines.defaultSettingsStates = newValue }
    }
    var defaultSettingsSaveTasks: [String: Task<Void, Never>] = [:]
    var defaultSettingsSaveRequestIDs: [String: Int] = [:]
    var defaultSettingsAutoRetryAfter: [String: Date] = [:]
    var settingsPersistenceTasks: [String: Task<Void, Never>] = [:]
    var settingsSaveRequestIDs: [String: Int] = [:]
    var dirtySettingsFieldsByWorkspace: [String: Set<WorkspaceSettingField>] {
        get { domainRepositories.workspaces.dirtySettingsFields }
        set { domainRepositories.workspaces.dirtySettingsFields = newValue }
    }
    var reportedSettingsFailures: Set<String> = []
    var loadingAgents: Set<String> = []
    var agentDetailLoadTokens: [String: UUID] = [:]
    var agentAnswerLoadTokens: [String: UUID] = [:]
    var agentAnswerReadRetries: [String: AgentAnswerReadRetry] = [:]
    var agentSelectionRequestID = 0
    var continuationSelections: [String: AgentContinuationSelection] {
        get { convState.continuationSelections }
        set { convState.continuationSelections = newValue }
    }
    var continuationSelectionTasks: [String: Task<Void, Never>] = [:]
    var continuationSelectionTaskIDs: [String: UUID] = [:]
    var promptPreparationContexts: Set<String> = []
    var settingsByWorkspace: [String: RunSettings] {
        get { domainRepositories.workspaces.settingsByWorkspace }
        set { domainRepositories.workspaces.settingsByWorkspace = newValue }
    }
    var pendingStorageOperation: PendingStorageOperation?
    var followUpRunID: String?
    var followUpDeadline: Date?
    var promptHistoryDraft = ""
    var promptHistoryContext = ""
    var promptDraftContext = ""
    var promptSelectionsByContext: [String: PromptEditorSelection] = [:]
    var promptDraftsByContext: [String: String] {
        get { domainRepositories.conversations.promptDraftsByContext }
        set { domainRepositories.conversations.promptDraftsByContext = newValue }
    }
    var persistedFollowUpQueues: [String: PersistedFollowUpQueue] {
        get { domainRepositories.conversations.persistedFollowUpQueues }
        set { domainRepositories.conversations.persistedFollowUpQueues = newValue }
    }
    var promptOutboxByWorkspace: [String: PersistedPromptSubmission] {
        get { domainRepositories.conversations.promptOutboxByWorkspace }
        set { domainRepositories.conversations.promptOutboxByWorkspace = newValue }
    }
    var acceptedPromptResultsByWorkspace: [String: PersistedAcceptedPromptResult] {
        get { domainRepositories.conversations.acceptedPromptResultsByWorkspace }
        set { domainRepositories.conversations.acceptedPromptResultsByWorkspace = newValue }
    }
    var deferredPromptsByWorkspace: [String: [PersistedDeferredPrompt]] {
        get { domainRepositories.conversations.deferredPromptsByWorkspace }
        set {
            // Only notify subscribers when the value actually changes.
            // The previous code fired objectWillChange unconditionally, causing
            // all 21 @EnvironmentObject subscribers to re-render on every write.
            guard domainRepositories.conversations.deferredPromptsByWorkspace != newValue else { return }
            objectWillChange.send()
            domainRepositories.conversations.deferredPromptsByWorkspace = newValue
        }
    }
    var deferredPromptTasks: [String: Task<Void, Never>] = [:]
    var acceptedPromptSettlementTasks: [String: Task<Void, Never>] = [:]
    var deferredPromptSaves: Set<String> = []
    let promptReceiptRecovery = PromptReceiptRecovery()
    var promptSubmissionTasks: [String: PromptDeliveryTask] = [:]
    var storageReceiptLookups: Set<String> = []
    var acceptedPromptAdoptionsInFlight: Set<String> = []
    var selectedAgentsByContext: [String: Int] {
        get { domainRepositories.candidates.selectedAgentsByContext }
        set { domainRepositories.candidates.selectedAgentsByContext = newValue }
    }
    var selectedAgentContextsWhileWorking: Set<String> {
        get { domainRepositories.candidates.selectedAgentContextsWhileWorking }
        set { domainRepositories.candidates.selectedAgentContextsWhileWorking = newValue }
    }
    var selectedWorkspaceByMachine: [String: String] {
        get { domainRepositories.machines.selectedWorkspaceByMachine }
        set { domainRepositories.machines.selectedWorkspaceByMachine = newValue }
    }
    var selectedConversationByWorkspace: [String: String] {
        get { domainRepositories.workspaces.selectedConversationByWorkspace }
        set { domainRepositories.workspaces.selectedConversationByWorkspace = newValue }
    }
    var runViewStateStore: WorkspaceRunViewStateStore {
        domainRepositories.turns.runViewStateStore
    }
    var transcriptProjectionInput: TranscriptProjectionInput?
    var transcriptProjectionBlocks: [TranscriptBlock] = []
    var transcriptProjectionGeneration: UInt64 = 0
    var transcriptPreparedHistory: PreparedConversationHistory?
    var presentationProjectionSequence: UInt64 = 0
    var transcriptPresentationKey: TranscriptPresentationKey?
    var transcriptPresentationCache = TranscriptPresentationCache()
    var notifiedRunIDs: Set<String> = []
    var observedWorkingRuns: [String: String] = [:]
    var runMonitoringInitializedMachines: Set<String> = []
    var daemonMonitoredRemoteRuns: Set<String> = []
    var nextBackgroundRunNotificationRefresh = Date.distantPast
    var reportedRunLoadFailures: Set<String> = []
    var unavailableRunContexts: Set<WorkspaceRunViewKey> = []
    var workspaceContextGeneration = 0
    var workspaceSelectionRequestID = 0
    var refreshRequestID = 0
    var appliedRefreshRequestID = 0
    var systemCapabilities: SystemCapabilities?
    var systemCapabilitiesByMachine: [String: SystemCapabilities] = [:]
    var relayBootstrapTask: Task<Void, Error>?
    var relayBootstrapToken: UUID?
    var machineDirectoryRefreshTask: Task<Void, Never>?
    var machineDirectoryRefreshToken: UUID?
    var localDaemonMachineID: String?
    var nextMachineDirectoryRefresh = Date.distantPast
    var relayReconnect = RelayReconnectBackoff()
    var directoryRequestID: Int {
        get { browserStore.requestID }
        set { browserStore.requestID = newValue }
    }
    var directoryPaginationRequestID: UUID? {
        get { browserStore.paginationRequestID }
        set { browserStore.paginationRequestID = newValue }
    }
    var activeRunOperationKeys: Set<String> = []
    var activeWorkspaceOperationIDs: Set<String> = []
    var pendingStorageOperationsByWorkspace: [String: PendingStorageOperation] = [:]
    var storageConfirmationMessagesByWorkspace: [String: String] = [:]
    let maxDiffDisplayBytes = 2_000_000

    func setAppLanguage(_ language: AppLanguage) {
        guard appLanguage != language else { return }
        AppLanguage.save(language)
        appLanguage = language
        NotificationCenter.default.post(name: Self.interfacePreferencesDidChange, object: self)
    }

    func setAppColorMode(_ mode: AppColorMode) {
        guard appColorMode != mode else { return }
        AppAppearanceStore.save(mode)
        appColorMode = mode
        NotificationCenter.default.post(name: Self.interfacePreferencesDidChange, object: self)
    }

    func setAppAccentColor(_ color: AppAccentColor) {
        guard appAccentColor != color else { return }
        AppAppearanceStore.save(color)
        appAccentColor = color
        NotificationCenter.default.post(name: Self.interfacePreferencesDidChange, object: self)
    }

    func setAppTextSize(_ size: AppTextSize) {
        guard appTextSize != size else { return }
        AppAppearanceStore.save(size)
        var transaction = Transaction(animation: nil)
        transaction.disablesAnimations = true
        withTransaction(transaction) {
            appTextSize = size
        }
        NotificationCenter.default.post(name: Self.interfacePreferencesDidChange, object: self)
    }

    func setWorkExpandedByDefault(_ expanded: Bool) {
        guard workExpandedByDefault != expanded else { return }
        AppAppearanceStore.saveWorkExpandedByDefault(expanded)
        applyWorkExpandedByDefault(expanded)
        NotificationCenter.default.post(name: Self.workExpansionPreferenceDidChange, object: nil)
    }

    private func applyWorkExpandedByDefault(_ expanded: Bool) {
        guard workExpandedByDefault != expanded else { return }
        var transaction = Transaction(animation: nil)
        transaction.disablesAnimations = true
        withTransaction(transaction) {
            workExpandedByDefault = expanded
        }
    }

    func setCompletionNotificationsEnabled(_ enabled: Bool) {
        guard completionNotificationsEnabled != enabled else { return }
        AppAppearanceStore.saveCompletionNotificationsEnabled(enabled)
        completionNotificationsEnabled = enabled
        NotificationCenter.default.post(name: Self.interfacePreferencesDidChange, object: self)
        if enabled { DesktopNotifier.prepare() }
    }

    var storageCleaningRunID: String? {
        storageCleaningRunIDsByMachine[currentMachineContextID]
    }

    struct RunOperationContext {
        let machineID: String
        let target: PcrdRequestTarget
        let workspaceID: String
        let runID: String
        let settings: RunSettings

        var key: String {
            MachineContextKey.run(
                machineID: machineID,
                workspaceID: workspaceID,
                runID: runID
            )
        }
    }

    struct WorkspaceOperationContext {
        let machineID: String
        let target: PcrdRequestTarget
        let workspaceID: String

        var key: String {
            MachineContextKey.workspace(
                machineID: machineID,
                workspaceID: workspaceID
            )
        }
    }

    func isCurrentWorkspaceOperation(_ context: WorkspaceOperationContext) -> Bool {
        isCurrentMachine(context.machineID)
            && selectedWorkspaceID == context.workspaceID
    }

    struct BackgroundFollowUpContext {
        let key: String
        let machineID: String
        let target: PcrdRequestTarget
        let workspaceID: String
        let runID: String
    }

    enum PendingStorageOperation {
        case start(workspaceID: String, prompt: String, settings: RunSettings)
        case continuation(
            workspaceID: String,
            runID: String,
            agent: Int,
            prompt: String,
            settings: RunSettings
        )
        case more(workspaceID: String, runID: String, count: Int)

        var workspaceID: String {
            switch self {
            case .start(let workspaceID, _, _),
                 .continuation(let workspaceID, _, _, _, _),
                 .more(let workspaceID, _, _):
                return workspaceID
            }
        }
    }

    init(client: PcrdClient = .standard, windowID: UUID? = nil,
         conversationTrash: ConversationTrashStore = .shared,
         desktopStateStore: DesktopStateStore? = nil,
         runViewStateStore: WorkspaceRunViewStateStore? = nil,
         questionAnswers: AgentAnswerOutbox? = nil) {
        self.client = client
        modelOptionsCache = CodexModelOptionsCache(defaults:
            client.socketURL == PcrdClient.standard.socketURL && !AppLaunchMode.isUISmokeTest ? .standard : nil)
        self.questionAnswers = questionAnswers ?? .shared
        self.conversationTrash = conversationTrash
        resultsInspectorVisibilityKey = "parallel-codex.results-inspector-visible."
            + (windowID?.uuidString ?? "main")
        self.desktopStateStore = desktopStateStore
            ?? windowID.map { DesktopStateStore(windowID: $0) } ?? .shared
        domainRepositories = ClientDomainRepositories(windowID: windowID, runViewStateStore: runViewStateStore)
        transcriptScrollMemory = TranscriptScrollMemory(storageKey: windowID.map {
            "pcr.transcript-scroll-memory.v1.\($0.uuidString)"
        } ?? "pcr.transcript-scroll-memory.v1")
        feedback = FeedbackModel(client: client, desktopStateStore: self.desktopStateStore)
        resultsInspectorVisible = !AppLaunchMode.isUISmokeTest
            && UserDefaults.standard.bool(forKey: resultsInspectorVisibilityKey)
        // This file is deliberately small (navigation, drafts, and pending
        // actions). Load it before the first frame so a restored conversation
        // never renders an empty composer and then replaces it with a draft.
        // Network and transcript hydration remain asynchronous.
        applyDesktopStateSnapshot(
            AppLaunchMode.isUISmokeTest ? .empty : self.desktopStateStore.loadSnapshot()
        )
        interfacePreferenceObservation = NotificationCenter.default.publisher(for: Self.interfacePreferencesDidChange)
            .sink { [weak self] update in
                guard let self, let source = update.object as? AppModel, source !== self else { return }
                var transaction = Transaction(animation: nil)
                transaction.disablesAnimations = true
                withTransaction(transaction) {
                    if appLanguage != source.appLanguage { appLanguage = source.appLanguage }
                    if appColorMode != source.appColorMode { appColorMode = source.appColorMode }
                    if appAccentColor != source.appAccentColor { appAccentColor = source.appAccentColor }
                    if appTextSize != source.appTextSize { appTextSize = source.appTextSize }
                    if completionNotificationsEnabled != source.completionNotificationsEnabled {
                        completionNotificationsEnabled = source.completionNotificationsEnabled
                    }
                }
            }
        workExpansionPreferenceObservation = NotificationCenter.default
            .publisher(for: Self.workExpansionPreferenceDidChange)
            .sink { [weak self] _ in
                self?.applyWorkExpandedByDefault(AppAppearanceStore.loadWorkExpandedByDefault())
            }
        conversationTrashObservation = conversationTrash.changes.sink { [weak self] change in
            self?.applyConversationTrashChange(change)
        }
    }

    func stopWindowObservation() {
        continuationSelectionTasks.values.forEach { $0.cancel() }
        continuationSelectionTasks.removeAll()
        continuationSelectionTaskIDs.removeAll()
        operationReader.clear()
        for task in runPollingTasks.values { task.cancel() }
        runPollingTasks.removeAll()
        cancelConversationPreload()
        workspaceContextTask?.cancel()
        conversationIndexTask?.cancel()
        conversationTitlesTask?.cancel()
        workspaceFileTask?.cancel()
        followUpTask?.cancel()
        followUpCoordinatorTask?.cancel()
        stopEventStream()
    }

    func refreshVisibleContext() async {
        guard !isRunOperationInProgress else { return }
        await refresh(reportErrors: false)
        guard daemonOnline, !isRunOperationInProgress else { return }
        let visibleSummaryChanged = activeRun.map { run in
            selectedWorkspace.map {
                $0.lastRunId == run.runId
                    && (($0.runStatus != nil && $0.runStatus != run.status)
                        || ($0.runWorkerActive != nil
                            && $0.runWorkerActive != run.workerActive))
            } ?? false
        } ?? false
        if let runID = activeRun?.runId,
           activeRun?.hasUnresolvedFinalization == true || visibleSummaryChanged {
            do {
                try await loadRun(runID, loadDetailPages: 4)
                resumeEventPollingIfNeeded()
            } catch {
                // Periodic refreshes are best-effort; explicit actions still report errors.
            }
        }
        let now = Date()
        let refreshBackgroundRuns = now >= nextBackgroundRunNotificationRefresh
        if refreshBackgroundRuns {
            nextBackgroundRunNotificationRefresh = now.addingTimeInterval(15)
        }
        await refreshRunNotifications(includeBackgroundRuns: refreshBackgroundRuns)
    }

    func selectWorkspace(_ workspaceID: String?) async {
        guard let workspaceID,
              workspaceID != selectedWorkspaceID,
              let targetWorkspace = workspaces.first(where: {
                  $0.workspaceId == workspaceID
              }) else { return }
        InteractionDiagnostics.begin("workspace", workspaceID: workspaceID)
        workspaceSelectionRequestID += 1
        let selectionRequestID = workspaceSelectionRequestID
        let machineID = currentMachineContextID
        cacheVisibleRunViewState()
        // A restored directory can expose a transcript before we know its
        // settings. Never send another workspace's controls on the way out.
        if let previous = selectedWorkspaceID,
           settingsByWorkspace[machineWorkspaceContextKey(workspaceID: previous)] != nil {
            rememberCurrentSettings()
        }
        let cachedRecords = runViewStateStore.cachedRecords(
            machineID: machineID,
            workspaceID: workspaceID
        )
        guard selectionRequestID == workspaceSelectionRequestID,
              currentMachineContextID == machineID,
              workspaces.contains(where: { $0.workspaceId == workspaceID }) else {
            if selectionRequestID == workspaceSelectionRequestID,
               workspaceContextLoadingID == workspaceID {
                workspaceContextLoadingID = nil
            }
            return
        }
        suspendPromptHistoryContext()
        errorMessage = nil
        selectedWorkspaceID = workspaceID
        loadedWorkspaceID = nil
        resetRunView()
        workspaceEntryDefaultNavigationRequestID = conversationNavigationRequestID
        let destinationWorkspaceKey = machineWorkspaceContextKey(
            workspaceID: workspaceID,
            machineID: machineID
        )
        installWorkspaceSettings(targetWorkspace.settings, key: destinationWorkspaceKey)
        preparePromptHistoryContext()
        workspaceContextLoadingID = workspaceID
        rememberWorkspaceSelection()
        installCachedWorkspaceConversation(
            cachedRecords,
            workspace: targetWorkspace,
            machineID: machineID
        )
        restoreVisiblePromptSubmission()
        refreshVisibleRunOperationState()
        focusVisibleConversationRead()
        if activeRun != nil || !resumeHistory.isEmpty { workspaceContextLoadingID = nil }
        let generation = workspaceContextGeneration
        workspaceContextTask?.cancel()
        workspaceContextTask = Task { [weak self] in
            guard let self, selectionRequestID == self.workspaceSelectionRequestID,
                  self.isCurrentMachine(machineID), self.selectedWorkspaceID == workspaceID else { return }
            // Recover this destination's body before slow global revalidation.
            await self.restoreCachedWorkspaceConversation(workspace: targetWorkspace,
                machineID: machineID, generation: generation)
            guard self.isCurrentWorkspaceContext(workspaceID, generation: generation) else { return }
            self.focusVisibleConversationRead()
            // Destination reads must not queue behind the global health,
            // workspace directory, or native-session index refresh.
            let destination = self.reconciledWorkspaceHead(targetWorkspace, machineID: machineID)
            if !destination.lastRunId.isEmpty {
                self.scheduleConversationRead(workspace: destination,
                    key: WorkspaceRunViewKey(machineID: machineID, workspaceID: workspaceID,
                        runID: destination.lastRunId), target: self.client.currentTarget())
            }
            await self.refresh()
        }
    }

    func removeWorkspace(
        _ workspaceID: String,
        discardReviewableResults: Bool = false
    ) async {
        let machineID = currentMachineContextID
        let workspaceKey = machineWorkspaceContextKey(
            workspaceID: workspaceID,
            machineID: machineID
        )
        guard !activeWorkspaceOperationIDs.contains(workspaceKey) else {
            errorMessage = appLanguage.text(
                "请等待当前操作完成后再移除工作区。",
                "Wait for the current operation to finish before removing a workspace."
            )
            return
        }
        guard let workspace = workspaces.first(where: { $0.workspaceId == workspaceID }) else {
            return
        }
        guard !workspace.removalLooksActive else {
            errorMessage = appLanguage.text(
                "请先停止此工作区正在运行的任务。",
                "Stop this workspace's running task before removing it."
            )
            return
        }
        guard !persistedFollowUpQueues.values.contains(where: {
            MachineContextKey.normalizeMachineID($0.machineID) == machineID
                && $0.workspaceID == workspaceID
                && !$0.items.isEmpty
        }) else {
            errorMessage = appLanguage.text(
                "请先处理或删除此工作区的排队提问。",
                "Apply or remove the queued follow-ups before removing this workspace."
            )
            return
        }
        guard acceptedPromptResultsByWorkspace[workspaceKey] == nil else {
            errorMessage = appLanguage.text(
                "请先打开刚刚启动的任务。",
                "Open the task that just started before removing this workspace."
            )
            return
        }
        await performWorkspaceOperation(workspaceID) { context in
            guard try await self.pendingPromptAllowsWorkspaceRemoval(workspaceKey, context: context) else { return }
            var run: RunSummary?
            if !workspace.lastRunId.isEmpty {
                do {
                    run = try await self.client.call(
                        target: context.target,
                        "turns.get",
                        body: GetRunBody(
                            runId: workspace.lastRunId,
                            includeEvents: false,
                            cursor: 0,
                            eventLimit: 1
                        )
                    )
                } catch let error as PcrdClientError where error.isMissingRun(workspace.lastRunId) {
                    // Removing a bookmark does not require historical artifacts to
                    // survive retention. workspaces.remove still checks live safety.
                    run = nil
                }
            }
            if let run {
                guard !run.isWorking else {
                    self.reportWorkspaceOperationFailure(
                        self.appLanguage.text(
                            "请先停止此工作区正在运行的任务。",
                            "Stop this workspace's running task before removing it."
                        ), context: context
                    )
                    return
                }
                guard !run.hasUnresolvedFinalization else {
                    self.reportWorkspaceOperationFailure(
                        self.appLanguage.text(
                            "请先确认工作区同步状态并完成清理。",
                            "Confirm the workspace sync status and finish cleanup before removing this workspace."
                        ), context: context
                    )
                    return
                }
                if run.isReviewable {
                    guard discardReviewableResults else {
                        self.reportWorkspaceOperationFailure(
                            self.appLanguage.text(
                                "请确认可以丢弃尚未采用的 Agent 结果。",
                                "Confirm that unaccepted Agent results may be discarded before removing this workspace."
                            ), context: context
                        )
                        return
                    }
                    let _: RunSummary = try await self.client.call(
                        target: context.target,
                        "runs.discard",
                        body: RunDiscardBody(
                            runId: run.runId,
                            keepWorkspaces: false,
                            waitSeconds: 20
                        ),
                        timeoutSeconds: 60
                    )
                }
            }
            // Receipt and run checks suspend. A new delivery must still take
            // precedence over removing the workspace.
            guard self.acceptedPromptResultsByWorkspace[workspaceKey] == nil,
                  self.promptOutboxByWorkspace[workspaceKey].map(Self.isRejectedPrompt) ?? true else {
                self.reportPendingWorkspacePrompt(context)
                return
            }
            let mutation: WorkspaceRemoval = try await self.client.call(
                target: context.target,
                "workspaces.remove",
                body: SelectWorkspaceBody(workspaceId: context.workspaceID)
            )
            guard mutation.removedWorkspaceId == workspaceID else {
                throw PcrdClientError.invalidResponse
            }
            if self.isCurrentMachine(context.machineID) {
                // Commit the acknowledged mutation before any best-effort refresh;
                // an older in-flight health response must not resurrect the row.
                self.refreshRequestID += 1
                self.workspaceRevision = mutation.revision
            }
            self.settingsByWorkspace.removeValue(forKey: workspaceKey)
            self.dirtySettingsFieldsByWorkspace.removeValue(forKey: workspaceKey)
            self.desktopStateStore.saveSettings(self.settingsByWorkspace)
            self.desktopStateStore.saveDirtySettingFields(self.dirtySettingsFieldsByWorkspace)
            if self.isCurrentMachine(context.machineID),
               self.selectedWorkspaceID == workspaceID {
                self.suspendPromptHistoryContext()
            }
            self.promptSubmissionTasks.removeValue(forKey: workspaceKey)?.task.cancel()
            self.forgetDesktopState(for: workspaceID, machineID: context.machineID)
            let retainedDirectory = (self.workspaceDirectoriesByMachine[context.machineID] ?? [])
                .filter { $0.workspaceID != workspaceID }
            self.workspaceDirectoriesByMachine[context.machineID] = retainedDirectory
            self.desktopStateStore.saveWorkspaceDirectory(retainedDirectory, machineID: context.machineID)
            self.forgetCachedRunViews(
                machineID: context.machineID,
                workspaceID: workspaceID
            )
            self.domainRepositories.removeWorkspace(workspaceID)
            self.pendingStorageOperationsByWorkspace.removeValue(forKey: workspaceKey)
            self.storageConfirmationMessagesByWorkspace.removeValue(forKey: workspaceKey)
            if self.isCurrentMachine(context.machineID),
               self.selectedWorkspaceID == workspaceID {
                self.loadedWorkspaceID = nil
                self.resetRunView()
            }
            if self.isCurrentMachine(context.machineID) {
                self.workspaces.removeAll { $0.workspaceId == workspaceID }
                self.selectedConversationByWorkspace.removeValue(forKey: workspaceKey)
                if self.selectedWorkspaceID == workspaceID {
                    self.selectedWorkspaceID = mutation.selectedWorkspaceId.flatMap { candidate in
                        self.workspaces.contains { $0.workspaceId == candidate } ? candidate : nil
                    } ?? self.workspaces.first?.workspaceId
                    self.selectedWorkspaceByMachine[context.machineID] = self.selectedWorkspaceID
                }
                self.desktopStateStore.saveConversationNavigation(
                    selectedWorkspaceByMachine: self.selectedWorkspaceByMachine,
                    selectedConversationByWorkspace: self.selectedConversationByWorkspace
                )
                await self.refresh()
            }
        }
    }

    private static func isRejectedPrompt(_ submission: PersistedPromptSubmission) -> Bool {
        submission.allowsManualRecovery && submission.receiptUncertain == false
    }

    private func pendingPromptAllowsWorkspaceRemoval(_ key: String, context: WorkspaceOperationContext) async throws -> Bool {
        guard let pending = promptOutboxByWorkspace[key] else { return true }
        if Self.isRejectedPrompt(pending) { return true }
        if pending.receiptUncertain == true {
            let receipt = try await promptCommandReceipt(pending, target: context.target)
            if receipt.status == "rejected", let current = promptOutboxByWorkspace[key],
               current.commandID == pending.commandID {
                recordRejectedPromptReceipt(receipt, submission: current)
                return true
            }
        }
        reportPendingWorkspacePrompt(context)
        return false
    }

    private func reportPendingWorkspacePrompt(_ context: WorkspaceOperationContext) {
        reportWorkspaceOperationFailure(appLanguage.text(
            "请先完成、编辑或取消待发送的提问。",
            "Finish, edit, or cancel the pending prompt before removing this workspace."
        ), context: context)
    }
}
