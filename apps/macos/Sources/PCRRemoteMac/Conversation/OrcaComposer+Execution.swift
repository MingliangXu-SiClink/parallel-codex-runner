import Foundation

extension OrcaComposer {
    // Only publish the menus while the editor is open. In particular, a long
    // model catalog should not travel with every streaming transcript update.
    struct ExecutionPanel: Encodable, Equatable {
        struct Field: Encodable, Equatable {
            let id, label, value, title: String
            let choices: [Choice]
        }
        struct Group: Encodable, Equatable {
            let id, title: String
            let count: Int
        }
        struct Stage: Encodable, Equatable {
            let id: String
            let count: Int
            let locked: Bool
            let fields: [Field]
            let groups: [Group]
        }
        let maximum: Int
        let working: Bool
        let stages: [Stage]
        let error: String?
    }

    var canConfigure: Bool {
        acceptsText && !runState.isRunOperationInProgress && !model.workbenchPresented
    }

    var executionPanel: ExecutionPanel {
        let language = model.appLanguage
        let stages = ExecutionStage.allCases.map { stage -> ExecutionPanel.Stage in
            let settings = stage.displayedSettings(in: model)
            let groups = stage == .candidates ? ComposerExecutionConfigurationSummary.candidateGroups(in: model).map {
                ExecutionPanel.Group(id: $0.spec.id.uuidString, title: $0.title, count: $0.spec.count)
            } : []
            let fields = groups.isEmpty ? ExecutionField.allCases.map { field -> ExecutionPanel.Field in
                let label, value, title: String
                switch field {
                case .model:
                    label = language.text("模型", "Model")
                    value = stage.modelSelection(in: model)
                    title = stage.modelTitle(in: model)
                case .effort:
                    label = language.text("推理强度", "Reasoning effort")
                    let effective = stage.options(in: model)?.effectiveEffort
                    let selected = settings[keyPath: stage.effort]
                    value = selected.isEmpty ? concreteEffort(effective) : selected
                    title = executionEffortTitle(selection: selected, effective: effective, language: language)
                case .fast:
                    label = language.text("速度", "Speed")
                    value = settings[keyPath: stage.fast].rawValue
                    title = settings[keyPath: stage.fast].title(language: language)
                }
                return ExecutionPanel.Field(id: field.rawValue, label: label, value: value, title: title,
                    choices: stage.choices(for: field, in: model).map { Choice(value: $0.value, label: $0.label) })
            } : []
            let count = stage == .candidates ? settings.effectiveAgentCount : settings.synthesisAgents
            return .init(id: stage.rawValue, count: count,
                         locked: stage.isLocked(in: model), fields: fields, groups: groups)
        }
        return ExecutionPanel(maximum: model.effectiveMaximumAgentCount, working: model.activeRun?.isWorking == true,
                              stages: stages, error: model.modelOptionsError)
    }

    func editExecution(_ action: String, stage: ExecutionStage, value: String, group: String?,
                       context: ExecutionEditContext) async -> Bool {
        guard canConfigure, ExecutionEditContext(model) == context, !stage.isLocked(in: model) else { return false }
        let specs = model.settings.agentSpecs
        let edit: ExecutionConfigurationEdit
        if action == "count" || action == "step" {
            // Apply relative steps to the current native value, even when two
            // clicks arrive before WebKit has painted the first change.
            func count(from current: Int) -> Int? {
                if action == "count" {
                    return ExecutionCountEditor.validated(value, range: (stage == .candidates ? 1 : 0)...model.effectiveMaximumAgentCount)
                }
                guard value == "1" || value == "-1" else { return nil }
                let (next, overflow) = current.addingReportingOverflow(value == "1" ? 1 : -1)
                return overflow ? nil : next
            }
            if stage == .candidates, !specs.isEmpty {
                guard let index = specs.firstIndex(where: { $0.id.uuidString == group }),
                      let number = count(from: specs[index].count), number >= 1,
                      number <= model.effectiveMaximumAgentCount - (model.settings.effectiveAgentCount - specs[index].count) else { return false }
                var updated = specs
                updated[index].count = number
                edit = .specs(updated)
            } else {
                guard group == nil, let number = count(from: model.settings[keyPath: stage.count]) else { return false }
                edit = .count(number)
            }
        } else {
            guard group == nil, stage != .candidates || specs.isEmpty,
                  let field = ExecutionField(rawValue: action),
                  stage.choices(for: field, in: model).contains(where: { $0.value == value }) else { return false }
            switch field {
            case .model: edit = .model(value)
            case .effort: edit = .effort(value)
            case .fast:
                guard let mode = RunFastMode(rawValue: value) else { return false }
                edit = .fast(mode)
            }
        }
        return await model.editExecutionConfiguration(edit, stage: stage, context: context)
    }
}
