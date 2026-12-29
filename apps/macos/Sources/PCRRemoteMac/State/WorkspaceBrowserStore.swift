import Combine
import Foundation

/// Remote directory browser state extracted from AppModel so directory
/// navigation and pagination only re-render DirectoryBrowser.
@MainActor
final class WorkspaceBrowserStore: ObservableObject {
    @Published var page: DirectoryPage?
    @Published var roots: FileSystemRoots?
    @Published var loading = false
    @Published var loadingNextPage = false
    @Published var paginationError: String?
    @Published var adding = false
    @Published var error: String?
    @Published var showHiddenFiles = false
    var requestID = 0
    var paginationRequestID: UUID?
}
