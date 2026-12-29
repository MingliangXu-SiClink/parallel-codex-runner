import Foundation

// MARK: - Account profile (matches AccountProfile.to_dict() from pcrd)

struct PCRAccount: Identifiable, Codable, Sendable, Equatable {
    let id: String
    let displayName: String
    let email: String?
    let accountID: String?
    let isApiKey: Bool
    let createdAt: String?
    var isActive: Bool
}

// MARK: - codex.accounts.list

struct AccountsListResponse: Decodable, Sendable {
    let accounts: [PCRAccount]
    let activeID: String?
}

// MARK: - codex.accounts.switch / delete / sync

struct AccountIDBody: Encodable, Sendable {
    let id: String
}

struct AccountActionResponse: Decodable, Sendable {
    let success: Bool
    let account: PCRAccount?
}

struct AccountSyncResponse: Decodable, Sendable {
    let synced: Bool
    let account: PCRAccount?
}

// MARK: - codex.accounts.login_start / poll / cancel

struct LoginStartResponse: Decodable, Sendable {
    let loginId: String
    let authUrl: String

    var browserURL: URL? {
        guard let url = URL(string: authUrl), url.scheme?.lowercased() == "https",
              url.host?.isEmpty == false else { return nil }
        return url
    }
}

struct LoginSessionBody: Encodable, Sendable {
    let loginId: String
}

struct LoginPollResponse: Decodable, Sendable {
    let status: String   // pending | success | error | timeout | not_found
    let account: PCRAccount?
    let error: String?
}
