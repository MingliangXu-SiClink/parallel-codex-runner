import Foundation

struct WorkspaceSidebarOrder: Codable, Equatable {
    static let defaultsKey = "parallel-codex.macos.workspace-order-v1"
    private var machines: [String: [String]] = [:]

    init(data: Data = Data()) {
        self = (try? JSONDecoder().decode(Self.self, from: data)) ?? Self(machines: [:])
    }

    private init(machines: [String: [String]]) { self.machines = machines }

    var data: Data { (try? JSONEncoder().encode(self)) ?? Data() }

    func hasCustomOrder(for machine: String) -> Bool {
        machines[machine]?.isEmpty == false
    }

    func orderedIDs(_ available: [String], machine: String) -> [String] {
        let present = Set(available)
        var seen = Set<String>()
        return ((machines[machine] ?? []) + available).filter {
            present.contains($0) && seen.insert($0).inserted
        }
    }

    mutating func move(_ source: String, relativeTo target: String, after: Bool,
                       available: [String], machine: String) {
        guard source != target, available.contains(source), available.contains(target) else { return }
        if machines[machine] == nil { machines[machine] = available }
        includeNewWorkspaces(available, machine: machine)
        var ids = machines[machine] ?? []
        guard let from = ids.firstIndex(of: source),
              let to = ids.firstIndex(of: target) else { return }
        ids.insert(ids.remove(at: from), at: to - (from < to ? 1 : 0) + (after ? 1 : 0))
        machines[machine] = ids
    }

    mutating func includeNewWorkspaces(_ available: [String], machine: String) {
        guard var ids = machines[machine] else { return }
        let known = Set(ids)
        ids += available.filter { !known.contains($0) }
        machines[machine] = ids
    }
}
