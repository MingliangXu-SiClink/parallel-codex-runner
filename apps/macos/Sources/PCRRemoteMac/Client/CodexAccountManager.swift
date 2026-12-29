import Foundation
import SwiftUI

/// Manages the list of stored PCR Codex accounts and drives add/switch/delete/login
/// operations through the pcrd backend.
@MainActor
final class CodexAccountManager: ObservableObject {

    @Published private(set) var accountsMachineID: String?
    private var listGeneration = 0
    @Published private(set) var accounts: [PCRAccount] = []
    @Published private(set) var loading = false
    @Published private(set) var loadError: String?
    @Published private(set) var switching = false
    @Published private(set) var deleting = false

    struct LoginSession: Equatable {
        let id: String
        let target: PcrdRequestTarget
        let url: URL
    }

    enum LoginState: Equatable {
        case idle
        case starting(UUID)
        case waiting(LoginSession, browserOpened: Bool)
    }

    @Published private(set) var loginState = LoginState.idle
    @Published private(set) var loginError: String?
    private var pollTask: Task<Void, Never>?

    private let model: AppModel

    init(model: AppModel) { self.model = model }

    // MARK: - List / refresh

    func refresh() async {
        let client = model.client
        let target = client.currentTarget()
        if accountsMachineID != target.machineID {
            accountsMachineID = target.machineID
            accounts = []
        }
        listGeneration += 1
        let request = listGeneration
        guard model.daemonOnline else {
            loading = false
            loadError = model.appLanguage.text("未连接到 pcrd", "Not connected to pcrd")
            return
        }
        loading = true
        loadError = nil
        defer { if listGeneration == request { loading = false } }
        do {
            let response: AccountsListResponse = try await client.call(
                target: target, "codex.accounts.list", body: EmptyBody()
            )
            guard request == listGeneration, target.machineID == model.currentMachineContextID else { return }
            accounts = response.accounts.filter { !$0.isApiKey }
        } catch {
            guard request == listGeneration, target.machineID == model.currentMachineContextID else { return }
            loadError = error.localizedDescription
        }
    }

    // MARK: - Switch

    @discardableResult
    func switchAccount(id: String) async -> Bool {
        guard !switching else { return false }
        let target = model.client.currentTarget()
        switching = true
        defer { switching = false }
        do {
            let response: AccountActionResponse = try await model.client.call(
                target: target, "codex.accounts.switch", body: AccountIDBody(id: id)
            )
            guard target.machineID == model.currentMachineContextID else { return false }
            if let updated = response.account {
                listGeneration += 1
                loading = false
                accounts = accounts.map { account in
                    var copy = account
                    copy.isActive = account.id == updated.id
                    return copy
                }
                await model.refresh(reportErrors: false)
            } else {
                await refresh()
            }
            return accounts.contains { $0.id == id && $0.isActive }
        } catch {
            guard target.machineID == model.currentMachineContextID else { return false }
            await refresh()
            loadError = error.localizedDescription
            return false
        }
    }

    // MARK: - Delete

    func deleteAccount(id: String) async {
        guard !deleting else { return }
        deleting = true
        defer { deleting = false }
        do {
            let client = model.client
            let _: AccountActionResponse = try await client.call(
                target: client.currentTarget(),
                "codex.accounts.delete",
                body: AccountIDBody(id: id)
            )
            accounts.removeAll { $0.id == id }
        } catch {
            loadError = error.localizedDescription
            await refresh()
        }
    }

    // MARK: - OAuth login

    func startLogin() async {
        guard loginState == .idle else { return }
        let attempt = UUID()
        let target = model.client.currentTarget()
        loginState = .starting(attempt)
        loginError = nil
        do {
            let start: LoginStartResponse = try await model.client.call(
                target: target,
                "codex.accounts.login_start",
                body: EmptyBody(),
                timeoutSeconds: 45
            )
            guard loginState == .starting(attempt) else {
                await cancelRemoteLogin(id: start.loginId, target: target)
                return
            }
            guard let url = start.browserURL else {
                loginState = .idle
                loginError = model.appLanguage.text("登录服务返回了无效的网页地址。", "The sign-in service returned an invalid web address.")
                await cancelRemoteLogin(id: start.loginId, target: target)
                return
            }
            let session = LoginSession(id: start.loginId, target: target, url: url)
            openLoginPage(session)
            startPolling(session)
        } catch {
            guard loginState == .starting(attempt) else { return }
            loginState = .idle
            loginError = error.localizedDescription
        }
    }

    func openLoginPage(_ session: LoginSession) {
        loginState = .waiting(session, browserOpened: NSWorkspace.shared.open(session.url))
    }

    func dismissLoginError() { loginError = nil }

    func cancelLogin() {
        pollTask?.cancel()
        pollTask = nil
        if case .waiting(let session, _) = loginState {
            Task { await cancelRemoteLogin(id: session.id, target: session.target) }
        }
        loginState = .idle
    }

    private func cancelRemoteLogin(id: String, target: PcrdRequestTarget) async {
        let _: AccountActionResponse? = try? await model.client.call(
            target: target, "codex.accounts.login_cancel", body: LoginSessionBody(loginId: id)
        )
    }

    private func startPolling(_ session: LoginSession) {
        pollTask?.cancel()
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 2_000_000_000)  // 2 s
                guard !Task.isCancelled, let self else { return }
                await self.pollOnce(session)
                guard case .waiting(let current, _) = self.loginState, current == session else { return }
            }
        }
    }

    private func pollOnce(_ session: LoginSession) async {
        do {
            let client = model.client
            let response: LoginPollResponse = try await client.call(
                target: session.target,
                "codex.accounts.login_poll",
                body: LoginSessionBody(loginId: session.id)
            )
            guard case .waiting(let active, _) = loginState, active == session else { return }
            switch response.status {
            case "success":
                pollTask = nil
                loginState = .idle
                if client.currentTarget() == session.target, let acct = response.account {
                    if let idx = accounts.firstIndex(where: { $0.id == acct.id }) {
                        accounts[idx] = acct
                    } else {
                        accounts.append(acct)
                    }
                    accounts = accounts.map { a in
                        var copy = a
                        copy.isActive = a.id == acct.id
                        return copy
                    }
                } else {
                    await refresh()
                }
                await model.refresh(reportErrors: false)
            case "error", "timeout", "not_found":
                pollTask = nil
                loginState = .idle
                loginError = response.error ?? model.appLanguage.text("本次登录已结束，请重新登录。", "This sign-in session ended. Please sign in again.")
                await refresh()
            default:
                break  // pending — keep polling
            }
        } catch {
            // Network blips during polling are non-fatal; keep going.
        }
    }
}
