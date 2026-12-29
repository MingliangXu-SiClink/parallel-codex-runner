import Foundation
import Testing
@testable import PCRRemoteMac

struct AccountConfigurationTests {
    @Test func loginStartDecodesTheDaemonEnvelopeWithTheTransportKeyStrategy() throws {
        let reply = Data(#"{"ok":true,"body":{"login_id":"session-1","auth_url":"https://auth.openai.com/oauth/authorize?state=example"}}"#.utf8)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let envelope = try decoder.decode(ResponseEnvelope<LoginStartResponse>.self, from: reply)
        let start = try #require(envelope.body)
        #expect(start.loginId == "session-1")
        #expect(start.browserURL?.absoluteString == "https://auth.openai.com/oauth/authorize?state=example")
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        let body = try encoder.encode(LoginSessionBody(loginId: start.loginId))
        #expect(try JSONDecoder().decode([String: String].self, from: body) == ["login_id": "session-1"])
    }

    @Test(arguments: ["", "relative/path", "file:///tmp/page", "https:/missing-host"])
    func loginOnlyOpensAnAbsoluteHTTPSPage(address: String) {
        #expect(LoginStartResponse(loginId: "session-1", authUrl: address).browserURL == nil)
    }

    @Test func chatgptAccountsDecodeWithoutServiceConfiguration() throws {
        let json = """
        {"accounts":[{"id":"one","displayName":"ChatGPT","isApiKey":false,
          "isActive":false}],"activeID":null}
        """
        let response = try JSONDecoder().decode(AccountsListResponse.self, from: Data(json.utf8))
        #expect(response.activeID == nil)
        #expect(response.accounts.count == 1)
        #expect(!response.accounts[0].isApiKey)
        #expect(!response.accounts[0].isActive)
    }

    @Test func switchingAccountsPublishesChangedActiveState() throws {
        let data = Data(#"{"id":"one","displayName":"ChatGPT","isApiKey":false,"isActive":false}"#.utf8)
        let account = try JSONDecoder().decode(PCRAccount.self, from: data)
        var active = account
        active.isActive = true
        #expect(account != active)
    }
}
