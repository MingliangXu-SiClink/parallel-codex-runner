import AppKit
import CryptoKit
import Foundation
import SwiftUI

struct CodexUsageWindow: Codable, Equatable, Identifiable, Sendable {
    let id: String
    let usedPercent: Double?
    let windowMinutes: Int?
    let resetsAt: Double?

    var remainingPercent: Double? {
        guard let usedPercent, usedPercent.isFinite else { return nil }
        return max(0, min(100, 100 - usedPercent))
    }

    var remainingLabel: String? {
        guard let remaining = remainingPercent, let usedPercent else { return nil }
        // Integer-only provider data must not imply hundredth-percent accuracy.
        let precision = usedPercent == usedPercent.rounded() ? 0 : 2
        return remaining.formatted(.number.precision(.fractionLength(precision))) + "%"
    }

    func remainingSummary(at now: Date, language: AppLanguage) -> String? {
        guard let remaining = remainingLabel else { return nil }
        if resetsAt.map({ $0 <= now.timeIntervalSince1970 }) == true {
            return language.text("上次剩余 \(remaining)", "Last \(remaining) left")
        }
        return language.text("剩余 \(remaining)", "\(remaining) left")
    }

    func title(language: AppLanguage) -> String {
        switch windowMinutes {
        case 10_080: return language.text("每周额度", "Weekly limit")
        case 300: return language.text("5 小时额度", "5-hour limit")
        case let minutes? where minutes % 60 == 0:
            return language.text("\(minutes / 60) 小时额度", "\(minutes / 60)-hour limit")
        case let minutes?: return language.text("\(minutes) 分钟额度", "\(minutes)-minute limit")
        default: return language.text("使用额度", "Usage limit")
        }
    }
}

struct CodexUsageLimit: Codable, Equatable, Identifiable, Sendable {
    let id: String
    let name: String
    let windows: [CodexUsageWindow]
}

struct CodexExecutionAccounts: Decodable, Sendable {
    let current: Int
    let waiting: Int
    let legacy: Int
    let unverified: Int
    let observedAt: Double

    func summary(language: AppLanguage) -> String? {
        var lines: [String] = []
        if current > 0 { lines.append(language.text("\(current) 个 Agent 已连接当前账号", "\(current) Agents connected to this account")) }
        if waiting > 0 { lines.append(language.text("\(waiting) 个 Agent 等待安全切换", "\(waiting) Agents awaiting a safe switch")) }
        if legacy > 0 { lines.append(language.text("\(legacy) 个旧执行器的账号尚未核实", "\(legacy) legacy executors have unverified accounts")) }
        if unverified > 0 { lines.append(language.text("\(unverified) 个 Agent 的执行账号待核实", "\(unverified) Agent accounts need verification")) }
        return lines.isEmpty ? nil : lines.joined(separator: "\n")
    }
}

struct CodexUsageSnapshot: Decodable, Sendable {
    let status: String
    let planType: String?
    let fetchedAt: Double
    let limits: [CodexUsageLimit]
    let sourceId: String?
    let refreshStatus: String?
    let executionAccounts: CodexExecutionAccounts?

    init(status: String, planType: String?, fetchedAt: Double, limits: [CodexUsageLimit],
         sourceId: String? = nil, refreshStatus: String? = nil, executionAccounts: CodexExecutionAccounts? = nil) {
        self.status = status
        self.planType = planType
        self.fetchedAt = fetchedAt
        self.limits = limits
        self.sourceId = sourceId
        self.refreshStatus = refreshStatus
        self.executionAccounts = executionAccounts
    }

    var weeklyWindow: CodexUsageWindow? {
        limits.first { $0.id == "codex" }?.windows.first { $0.windowMinutes == 10_080 }
    }

    func sidebarSummary(at now: Date, language: AppLanguage) -> String {
        weeklyWindow?.remainingSummary(at: now, language: language)
            ?? language.text("使用情况", "Usage")
    }

    func isStale(at now: Date) -> Bool {
        now.timeIntervalSince1970 - fetchedAt > 120
            || weeklyWindow?.resetsAt.map { $0 <= now.timeIntervalSince1970 } == true
    }
}

struct CodexUsageSample: Codable, Equatable {
    let fetchedAt: Double
    let limits: [CodexUsageLimit]
}

struct CodexUsageJournal {
    let defaults: UserDefaults

    // Different paired computers may legitimately return the same account identifier.
    func record(machine: String, snapshot: CodexUsageSnapshot) -> [CodexUsageSample] {
        let sample = CodexUsageSample(fetchedAt: snapshot.fetchedAt, limits: snapshot.limits)
        guard let source = snapshot.sourceId, !source.isEmpty else { return [sample] }
        let digest = SHA256.hash(data: Data((machine + "\0" + source).utf8))
        let key = "ParallelCodex.UsageHistory." + Data(digest).base64EncodedString()
        var samples = defaults.data(forKey: key).flatMap { try? JSONDecoder().decode([CodexUsageSample].self, from: $0) } ?? []
        if let newest = samples.first, newest.fetchedAt >= sample.fetchedAt || newest.limits == sample.limits { return samples }
        samples.insert(sample, at: 0)
        samples = Array(samples.prefix(96))
        if let data = try? JSONEncoder().encode(samples) { defaults.set(data, forKey: key) }
        return samples
    }
}

@MainActor
final class CodexUsageStore: ObservableObject {
    @Published private(set) var context = ""
    @Published private(set) var snapshot: CodexUsageSnapshot?
    @Published private(set) var status = "loading"
    @Published private(set) var refreshing = false
    @Published private(set) var serverRefreshing = false
    @Published private(set) var executionAccounts: CodexExecutionAccounts?
    @Published private(set) var history: [CodexUsageSample] = []
    private let journal: CodexUsageJournal
    init(defaults: UserDefaults = .standard) { journal = CodexUsageJournal(defaults: defaults) }

    private var sourceId: String?
    private var generation = 0

    var refreshInProgress: Bool { refreshing || serverRefreshing }
    var refreshFailed: Bool { status == "unavailable" && !refreshInProgress }
    var refreshInterval: Duration {
        serverRefreshing ? .seconds(3) : status == "unavailable" ? .seconds(10) : .seconds(60)
    }

    var pollingState: String {
        serverRefreshing ? "pending" : status == "unavailable" ? "retry" : "settled"
    }

    func pollingID(for newContext: String) -> String {
        newContext + "|" + (context == newContext ? pollingState : "settled")
    }

    func reset(context newContext: String) {
        generation += 1
        context = newContext
        snapshot = nil
        status = "loading"
        refreshing = false
        serverRefreshing = false
        sourceId = nil
        executionAccounts = nil
        history = []
    }

    func refresh(context newContext: String, fetch: @Sendable () async throws -> CodexUsageSnapshot) async {
        if context != newContext { reset(context: newContext) }
        guard !refreshing else { return }
        generation += 1
        let request = generation
        refreshing = true
        defer { if request == generation { refreshing = false } }
        do {
            let value = try await fetch()
            guard request == generation, !Task.isCancelled else { return }
            let sourceChanged = value.sourceId.map { sourceId != $0 } ?? false
            if let nextSource = value.sourceId, sourceChanged {
                sourceId = nextSource
            }
            serverRefreshing = value.refreshStatus == "refreshing"
            status = value.refreshStatus == "failed" ? "unavailable" : value.status
            executionAccounts = value.executionAccounts
            if value.status == "available" {
                snapshot = value
                if value.refreshStatus != "failed" && !value.limits.isEmpty {
                    let samples = journal.record(machine: newContext, snapshot: value)
                    if history != samples { history = samples }
                } else if sourceChanged { history = [] }
            } else if sourceChanged || value.status != "unavailable" {
                snapshot = nil
                history = []
            }
        } catch {
            guard request == generation, !Task.isCancelled else { return }
            serverRefreshing = false
            executionAccounts = nil
            if case PcrdClientError.remote(let code, _) = error,
                ["unknown_action", "unsupported_action", "not_allowed", "remote_action_forbidden"].contains(code) {
                status = "server_update_required"
                snapshot = nil
                history = []
            } else if case PcrdClientError.remote("relay_credentials_rejected", _) = error {
                status = "pairing_required"
                snapshot = nil
                history = []
            } else {
                status = "unavailable"
            }
        }
    }
}

struct CodexUsageRequest: Encodable, Sendable {
    let refresh: Bool
}

struct OrcaCodexUsageState: Encodable, Equatable {
    struct Account: Encodable, Equatable {
        let id, label: String
        var detail: String?
        let active: Bool
    }
    let limits: [CodexUsageLimit]
    let plan: String?
    let fetchedAt: Double
    let status: String
    let notice, bindings: String?
    let refreshing, animateOverlays: Bool
    let mode, display: String
    let accounts: [Account]?
    let accountError: String?
    let switching: Bool
    let history: [CodexUsageSample]
}

struct StatusBarCodexUsage: View {
    @ObservedObject var model: AppModel
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.controlActiveState) private var controlActiveState
    @StateObject private var usage: CodexUsageStore
    @StateObject private var accounts: CodexAccountManager
    @AppStorage("ParallelCodex.StatusBarUsageMode") private var mode = "compact"
    @AppStorage("ParallelCodex.UsagePercentageDisplay") private var display = "used"
    @State private var presented = false
    @State private var width: CGFloat = 170

    init(model: AppModel, usage: CodexUsageStore? = nil) {
        self.model = model
        _usage = StateObject(wrappedValue: usage ?? CodexUsageStore())
        _accounts = StateObject(wrappedValue: CodexAccountManager(model: model))
    }

    private var context: String { model.currentMachineContextID }

    var body: some View {
        OrcaSurface { resources, failed in
            WorkbenchWebView(resources: resources, state: publication, onAction: handle, onFailure: {
                presented = false
                failed()
            })
        }
        .frame(width: presented ? nil : width, height: presented ? nil : ConversationWindowChrome.statusBarHeight)
        .frame(maxWidth: presented ? .infinity : nil, maxHeight: presented ? .infinity : nil, alignment: .bottomLeading)
        // A manual refresh must wake a previous 60-second sleep immediately.
        .task(id: usage.pollingID(for: context)) {
            await refresh()
            while !Task.isCancelled {
                do { try await Task.sleep(for: usage.refreshInterval) }
                catch { return }
                if NSApp.isActive || usage.serverRefreshing { await refresh() }
            }
        }
        .onChange(of: scenePhase) { phase in
            if phase == .active { Task { await refresh() } }
        }
        .onChange(of: model.daemonOnline) { online in
            if online { Task { await refresh() } }
        }
        .onChange(of: context) { _ in presented = false }
    }

    private var publication: WorkbenchSnapshot {
        let sameComputer = usage.context == context
        let snapshot = sameComputer ? usage.snapshot : nil
        let status = sameComputer ? usage.status : "loading"
        let now = Date()
        let notice: String?
        if status == "unavailable", snapshot != nil {
            notice = model.appLanguage.text("当前无法更新，显示上次获取的额度。", "Unable to refresh. Showing the last fetched limits.")
        } else if status != "available" { notice = statusMessage }
        else if let snapshot, snapshot.isStale(at: now) {
            let time = Date(timeIntervalSince1970: snapshot.fetchedAt).formatted(date: .abbreviated, time: .shortened)
            notice = model.appLanguage.text("上次更新 ", "Last updated ") + time
        } else { notice = nil }
        let binding = sameComputer ? usage.executionAccounts : nil
        let accountList = presented && accounts.accountsMachineID == context
        var state = WorkbenchSnapshot(route: "usage", token: context, page: "usage", locale: model.appLanguage.rawValue, dark: colorScheme == .dark)
        state.textScale = model.appTextSize.scale
        state.usage = OrcaCodexUsageState(limits: snapshot?.limits ?? [], plan: snapshot?.planType,
            fetchedAt: snapshot?.fetchedAt ?? 0, status: status, notice: notice,
            bindings: binding.flatMap { now.timeIntervalSince1970 - $0.observedAt < 120 ? $0.summary(language: model.appLanguage) : nil },
            refreshing: sameComputer && usage.refreshInProgress, animateOverlays: scenePhase == .active && controlActiveState == .key,
            mode: mode, display: display,
            accounts: accountList ? accounts.accounts.map { .init(id: $0.id, label: $0.displayName,
                detail: $0.email == $0.displayName ? nil : $0.email, active: $0.isActive) } : nil,
            accountError: accountList ? accounts.loadError : nil, switching: accounts.switching,
            history: sameComputer && presented ? usage.history : [])
        return state
    }

    private func handle(_ payload: [String: Any]) async {
        guard payload["token"] as? String == context, let action = payload["action"] as? String else { return }
        switch action {
        case "width":
            if let value = payload["value"] as? CGFloat, value.isFinite, value > 0 { width = value }
        case "expanded":
            let open = payload["value"] as? Bool == true
            if open != presented {
                presented = open
                if open {
                    async let reading: Void = refresh()
                    await accounts.refresh()
                    await reading
                }
            }
        case "mode":
            if let value = payload["value"] as? String, ["compact", "verbose"].contains(value) { mode = value }
        case "display":
            if let value = payload["value"] as? String, ["used", "remaining"].contains(value) { display = value }
        case "refresh": await refresh(force: true)
        case "accounts": model.showAppSettings(.accounts)
        case "switch":
            let machine = context
            guard presented, accounts.accountsMachineID == machine, let id = payload["id"] as? String,
                  accounts.accounts.contains(where: { $0.id == id && !$0.isActive }) else { return }
            if await accounts.switchAccount(id: id), context == machine {
                usage.reset(context: machine)
                await refresh(force: true)
            }
        default: break
        }
    }

    private func refresh(force: Bool = false) async {
        let client = model.client
        let target = client.currentTarget()
        let online = model.daemonOnline && model.selectedMachine?.online != false
        // Quota belongs to the computer's account, not the selected workspace.
        await usage.refresh(context: target.machineID) {
            guard online else { throw PcrdClientError.connection("offline") }
            return try await client.call(
                target: target, "codex.account_usage",
                body: CodexUsageRequest(refresh: force)
            )
        }
    }

    private var statusMessage: String {
        switch usage.context == context ? usage.status : "loading" {
        case "loading": return model.appLanguage.text("正在获取使用情况…", "Fetching usage…")
        case "not_logged_in": return model.appLanguage.text("此设备的 Codex 尚未登录。登录后请刷新。", "Codex is not signed in on this computer. Sign in, then refresh.")
        case "unsupported_account": return model.appLanguage.text("此设备使用的账号类型不提供 ChatGPT 周额度。", "This account type does not provide ChatGPT weekly limits.")
        case "codex_unavailable": return model.appLanguage.text("此设备未找到 Codex。安装后请刷新。", "Codex was not found on this computer. Install it, then refresh.")
        case "update_required": return model.appLanguage.text("请更新此设备的 Codex 后查看额度。", "Update Codex on this computer to view usage.")
        case "server_update_required": return model.appLanguage.text("请更新此设备的 Parallel Codex 服务后查看额度。", "Update Parallel Codex Server on this computer to view usage.")
        case "pairing_required": return model.appLanguage.text("此设备的配对已失效，请在设置中重新连接。", "This device's pairing is no longer valid. Reconnect in Settings.")
        default: return model.appLanguage.text("暂时无法获取额度，将自动重试。", "Usage is currently unavailable. It will retry automatically.")
        }
    }
}
