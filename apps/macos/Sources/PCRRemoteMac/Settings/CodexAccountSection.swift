import SwiftUI

struct CodexAccountSection: View {
    @EnvironmentObject private var model: AppModel
    @StateObject private var manager: CodexAccountManager
    @State private var deleteTarget: PCRAccount?

    init(model: AppModel) {
        _manager = StateObject(wrappedValue: CodexAccountManager(model: model))
    }

    var body: some View {
        Section(model.appLanguage.text("Codex 账号", "Codex Account")) {
            if manager.loading {
                HStack {
                    ProgressView().controlSize(.small)
                    Text(model.appLanguage.text("加载账号…", "Loading accounts…"))
                        .foregroundStyle(.secondary)
                }
            } else if let err = manager.loadError {
                Label(err, systemImage: "exclamationmark.triangle.fill")
                    .foregroundStyle(.red)
                    .appScaledTextStyle(.caption)
                    .textSelection(.enabled)
            } else if manager.accounts.isEmpty {
                Text(model.appLanguage.text("暂无账号，请点击下方添加。", "No accounts yet. Add one below."))
                    .foregroundStyle(.secondary)
                    .appScaledTextStyle(.callout)
            } else {
                ForEach(manager.accounts) { account in
                    accountRow(account)
                }
            }

            switch manager.loginState {
            case .idle:
                Button {
                    Task { await manager.startLogin() }
                } label: {
                    Label(model.appLanguage.text("ChatGPT 登录", "Sign in with ChatGPT"),
                          systemImage: "person.badge.key.fill")
                }
                .controlSize(.small)
                .disabled(!model.daemonOnline || manager.switching || manager.deleting)
            case .starting:
                HStack {
                    ProgressView().controlSize(.small)
                    Text(model.appLanguage.text("正在获取登录链接…", "Getting sign-in link…"))
                    cancelButton
                }
            case .waiting(let session, let opened):
                VStack(alignment: .leading, spacing: 6) {
                    Text(opened
                         ? model.appLanguage.text("请在浏览器中完成 ChatGPT 授权。", "Complete ChatGPT sign-in in your browser.")
                         : model.appLanguage.text("系统未能打开浏览器。可重试，或复制链接到浏览器打开。", "Your browser could not open. Try again or copy the link into a browser."))
                        .appScaledTextStyle(.callout)
                        .foregroundStyle(.secondary)
                    HStack {
                        Button(model.appLanguage.text("打开登录页", "Open Sign-in Page")) {
                            manager.openLoginPage(session)
                        }
                        Button(model.appLanguage.text("复制登录链接", "Copy Sign-in Link")) {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(session.url.absoluteString, forType: .string)
                        }
                        cancelButton
                    }
                    .buttonStyle(.borderless)
                    .controlSize(.small)
                }
            }
        }
        .task { await manager.refresh() }
        .alert(
            model.appLanguage.text("登录失败", "Sign-in failed"),
            isPresented: Binding(
                get: { manager.loginError != nil },
                set: { if !$0 { manager.dismissLoginError() } }
            )
        ) {
            Button(model.appLanguage.text("好", "OK"), role: .cancel) { }
        } message: {
            Text(manager.loginError ?? "")
        }
        .confirmationDialog(
            deleteTarget.map { account in
                model.appLanguage.text(
                    "删除「\(account.displayName)」？此操作无法撤销。",
                    "Delete \"\(account.displayName)\"? This cannot be undone."
                )
            } ?? "",
            isPresented: Binding(get: { deleteTarget != nil }, set: { if !$0 { deleteTarget = nil } }),
            titleVisibility: .visible
        ) {
            if let target = deleteTarget {
                Button(model.appLanguage.text("删除账号", "Delete Account"), role: .destructive) {
                    Task {
                        await manager.deleteAccount(id: target.id)
                        deleteTarget = nil
                    }
                }
                Button(model.appLanguage.text("取消", "Cancel"), role: .cancel) {
                    deleteTarget = nil
                }
            }
        }
    }

    private var cancelButton: some View {
        Button(model.appLanguage.text("取消登录", "Cancel Sign-in"), role: .cancel) {
            manager.cancelLogin()
        }
        .controlSize(.small)
    }

    @ViewBuilder
    private func accountRow(_ account: PCRAccount) -> some View {
        HStack(spacing: 10) {
            // Active indicator
            Image(systemName: account.isActive ? "checkmark.circle.fill" : "circle")
                .foregroundStyle(account.isActive ? model.appAccentColor.color : Color.secondary.opacity(0.5))
                .frame(width: 18)

            VStack(alignment: .leading, spacing: 2) {
                Text(account.displayName)
                    .appScaledTextStyle(.body)
                    .lineLimit(1)
                if let email = account.email, email != account.displayName {
                    Text(email)
                        .appScaledTextStyle(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }

            Spacer()

            // Switch button
            if !account.isActive {
                Button(model.appLanguage.text("切换", "Switch")) {
                    Task { await manager.switchAccount(id: account.id) }
                }
                .controlSize(.small)
                .buttonStyle(.bordered)
                .disabled(manager.switching || manager.deleting)
            } else {
                Text(model.appLanguage.text("当前", "Active"))
                    .appScaledTextStyle(.caption)
                    .foregroundStyle(model.appAccentColor.color)
            }

            // Delete button (only for non-active accounts)
            if !account.isActive {
                Button(role: .destructive) {
                    deleteTarget = account
                } label: {
                    Image(systemName: "trash")
                        .foregroundStyle(.red.opacity(0.8))
                }
                .buttonStyle(.borderless)
                .controlSize(.small)
                .disabled(manager.deleting)
            }
        }
        .padding(.vertical, 2)
    }
}
