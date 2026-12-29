import Foundation

/// Ends a wait early without cancelling the task that owns the operation.
/// Create before registering the waiter so a wake-up cannot race its first await.
struct InterruptibleDelay: Sendable {
    private let timer: Task<Void, Never>

    init(_ duration: Duration) {
        timer = Task { try? await Task.sleep(for: duration) }
    }

    func wake() { timer.cancel() }

    func wait() async {
        await withTaskCancellationHandler {
            await timer.value
        } onCancel: {
            wake()
        }
    }
}
