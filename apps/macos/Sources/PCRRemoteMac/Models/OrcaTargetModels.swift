import Foundation

// Value types sent to the Orca surface. They stay free of WebKit and AppKit so the
// ProtocolContract harness can compile ConversationSearch.swift.

struct OrcaSearchTarget: Encodable, Equatable { let query, request: String }

struct OrcaMessageTarget: Encodable, Equatable { let id, request: String }
