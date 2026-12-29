import AppKit
import SwiftUI
import Testing
@testable import PCRRemoteMac

@Suite(.serialized)
@MainActor
struct ExecutionConfigurationTests {
    @Test func legacyEffortLabelsResolveToExplicitLevels() {
        #expect(executionEffortTitle(selection: "", effective: "auto (max)", language: .chinese) == "最高")
        #expect(executionEffortTitle(selection: "", effective: "auto (max)", language: .english) == "Maximum")
        #expect(executionEffortTitle(selection: "", effective: "auto", language: .english) == "Select effort")
        #expect(executionEffortTitle(selection: "", effective: nil, language: .chinese) == "选择强度")
        #expect(executionEffortTitle(selection: "high", effective: "auto (max)", language: .chinese) == "高")
    }

    @Test func onlyValidCountEditsCanApplyAndRangesAreExact() {
        for text in ["", "-1", "1.5", "4x", "9223372036854775808", "０８"] {
            #expect(ExecutionCountEditor.validated(text, range: 1...4096) == nil)
        }
        #expect(ExecutionCountEditor.validated("0", range: 1...4096) == nil)
        #expect(ExecutionCountEditor.validated("0", range: 0...4096) == 0)
        #expect(ExecutionCountEditor.validated(" 12 ", range: 1...4096) == 12)
        #expect(ExecutionCountEditor.validated("4096", range: 1...4096) == 4096)
        #expect(ExecutionCountEditor.validated("4097", range: 1...4096) == nil)
    }

    @Test func directEditsKeepTheTwoStagesIndependentAndPersistWithoutSendingMessages() async throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        model.prompt = "Keep this draft"
        let context = ExecutionEditContext(model)
        #expect(await model.editExecutionConfiguration(.count(12), stage: .candidates, context: context))
        #expect(await model.editExecutionConfiguration(.count(0), stage: .synthesis, context: context))
        #expect(await model.editExecutionConfiguration(.fast(.off), stage: .candidates, context: context))
        #expect(await model.editExecutionConfiguration(.fast(.on), stage: .synthesis, context: context))
        #expect(model.settings.agents == 12 && model.settings.synthesisAgents == 0)
        #expect(model.settings.fast == .off && model.settings.synthesisFast == .on)
        #expect(model.prompt == "Keep this draft")
        #expect(model.pendingPromptSubmission == nil && model.followUpQueue.isEmpty)
        let saved = fixture.store.loadSnapshot().settingsByWorkspace.values.first
        #expect(saved?.agents == 12 && saved?.synthesisFast == .on)
        #expect(!model.settingsPresented)
    }

    @Test func staleEditorsCannotAffectAnotherWorkspaceRunOrNavigationGeneration() async throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        let context = ExecutionEditContext(model)
        model.selectedWorkspaceID = "other"
        #expect(!(await model.editExecutionConfiguration(.count(33), stage: .candidates, context: context)))
        model.selectedWorkspaceID = "qa"
        model.selectedWorkspaceID = "another-workspace"
        #expect(!(await model.editExecutionConfiguration(.fast(.on), stage: .synthesis, context: context)))
        model.workspaceContextGeneration = context.generation
        model.activeRun = try run(locked: false)
        #expect(!(await model.editExecutionConfiguration(.count(33), stage: .synthesis, context: context)))
        #expect(model.settings.agents == 8 && model.settings.synthesisAgents == 3)
    }

    @Test func synthesisLockShowsTheActualRunAndDoesNotLockCandidateConfiguration() async throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        model.activeRun = try run(locked: true)
        let context = ExecutionEditContext(model)
        #expect(ExecutionStage.synthesis.isLocked(in: model))
        #expect(!ExecutionStage.candidates.isLocked(in: model))
        let displayed = ExecutionStage.synthesis.displayedSettings(in: model)
        #expect(displayed.synthesisAgents == 2 && displayed.synthesisModel == "gpt-6-astra")
        #expect(displayed.synthesisEffort == "high" && displayed.synthesisFast == .off)
        let original = model.settings
        for edit in [ExecutionConfigurationEdit.count(0), .model("gpt-6.1-sol"), .effort("max"), .fast(.on)] {
            #expect(!(await model.editExecutionConfiguration(edit, stage: .synthesis, context: context)))
        }
        #expect(model.settings == original)
        #expect(await model.editExecutionConfiguration(.count(16), stage: .candidates, context: context))
        #expect(model.settings.agents == 16 && model.settings.synthesisAgents == 3)
    }

    @Test func summaryDescribesBothStagesAndUsesTheActualLockedSynthesis() throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        let original = model.settings
        for language in [AppLanguage.chinese, .english] {
            model.appLanguage = language
            let description = ComposerExecutionConfigurationSummary.description(in: model)
            #expect(description.contains("\(ExecutionStage.candidates.title(language)) × 8"))
            #expect(description.contains("\(ExecutionStage.synthesis.title(language)) × 3"))
            #expect(description.contains("GPT-6.1 Sol") && description.contains("GPT-6 Astra"))
            #expect(description.contains(original.fast.title(language: language)))
        }
        model.activeRun = try run(locked: true)
        let description = ComposerExecutionConfigurationSummary.description(in: model)
        #expect(description.contains("Synthesis × 2"))
        #expect(description.contains("High") && description.contains("Standard"))
        #expect(model.settings == original && model.pendingPromptSubmission == nil)
    }

    @Test func bothStageMenusUseConcreteModelsWithoutEditingLegacySettingsWhileBrowsing() async throws {
        _ = NSApplication.shared
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        model.settings.model = ""
        model.settings.synthesisModel = ""
        let original = model.settings
        let options = CodexModelOptions(configuredModel: "gpt-6-astra", configuredEffort: nil,
            configuredServiceTier: nil, effectiveModel: "gpt-6-astra", effectiveEffort: nil, effectiveFast: nil,
            models: [CodexOption(label: "default (gpt-6-astra)", value: "", selected: true),
                     CodexOption(label: "gpt-6-astra", value: "gpt-6-astra", selected: false),
                     CodexOption(label: "gpt-6.1-sol", value: "gpt-6.1-sol", selected: false)], efforts: [])
        _ = try await model.modelOptionsCache.refresh(context: model.primaryModelOptionsContext) { options }
        for stage in ExecutionStage.allCases {
            #expect(stage.modelTitle(in: model) == "GPT-6 Astra")
            #expect(stage.modelSelection(in: model) == "gpt-6-astra")
            #expect(stage.modelChoices(in: model).map(\.value) == ["gpt-6-astra", "gpt-6.1-sol"])
        }
        #expect(model.settings == original && model.pendingPromptSubmission == nil)
    }

    @Test func summaryDescriptionKeepsBothCompleteModelNamesEvenWhenIdenticalOrSynthesisDisabled() throws {
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        let longNames = ["GPT Candidate Complete Model Name With Extended Reasoning Support",
                         "GPT Synthesis Complete Model Name With Independent Reasoning Support"]
        model.settings.model = longNames[0]
        model.settings.synthesisModel = longNames[1]
        let description = ComposerExecutionConfigurationSummary.description(in: model)
        #expect(longNames.allSatisfy { description.contains($0) })
        model.settings.synthesisAgents = 0
        model.settings.synthesisModel = model.settings.model
        let summary = ComposerExecutionConfigurationSummary.description(in: model)
        #expect(summary.components(separatedBy: model.settings.model).count == 3,
                "Both model names remain present when identical or synthesis is disabled.")
        #expect(model.pendingPromptSubmission == nil && model.followUpQueue.isEmpty)
    }

    @Test func compactPipelineKeepsBothStagesAdjacentAndStillStacksAtNarrowWidths() async throws {
        _ = NSApplication.shared
        for size in AppTextSize.allCases {
            for wide in [true, false] {
                var frames: [Int: CGRect] = [:]
                let host = NSHostingView(rootView: ExecutionPipelineLayout(scale: size.scale) {
                    ForEach(0..<2, id: \.self) { index in
                        Color.clear.frame(height: 64 * size.scale)
                            .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("pipeline")) }
                                action: { frames[index] = $0 }
                    }
                }
                .coordinateSpace(name: "pipeline")
                .frame(width: (wide ? 344 : 318) * size.scale))
                let window = makeWindow(size: host.fittingSize, scheme: .dark)
                window.contentView = host
                host.layoutSubtreeIfNeeded()
                await Task.yield()
                let first = try #require(frames[0]), last = try #require(frames[1])
                if wide {
                    #expect(abs(first.minY - last.minY) < 1)
                    #expect(abs(first.width - 164 * size.scale) < 1)
                    #expect(abs(last.minX - first.maxX - 16 * size.scale) < 1)
                } else {
                    #expect(abs(last.minY - first.maxY - 20 * size.scale) < 1)
                    #expect(abs(first.minX) < 1)
                    #expect(abs(first.width - host.bounds.width) < 1)
                }
                #expect(last.maxX <= host.bounds.width + 1)
                #expect(!window.isVisible && !window.isKeyWindow)
                window.close()
            }
        }
    }

    @Test func nativeSurfaceFitsBothLanguagesAppearancesAndAllZoomsWithoutMutatingSettings() async throws {
        _ = NSApplication.shared
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        let original = model.settings
        for language in [AppLanguage.chinese, .english] {
            model.appLanguage = language
            for size in AppTextSize.allCases {
                for width: CGFloat in [350, 960] {
                    for scheme in [ColorScheme.dark, .light] {
                        let content = ComposerExecutionConfiguration().environmentObject(model).environmentObject(model.convState)
                            .environment(\.appTextSize, size).environment(\.appLanguage, language)
                            .environment(\.colorScheme, scheme).tint(.orange)
                            .padding(16).background(ParallelCodexVisualStyle.composerSurface)
                            .frame(width: width)
                        let host = NSHostingView(rootView: content)
                        let fitting = host.fittingSize
                        #expect(fitting.width <= width + 1)
                        #expect(fitting.height > 60 && fitting.height < 320)
                        let window = makeWindow(size: fitting, scheme: scheme)
                        window.contentView = host
                        host.layoutSubtreeIfNeeded()
                        try await Task.sleep(for: .milliseconds(40))
                        host.layoutSubtreeIfNeeded()
                        window.setContentSize(host.fittingSize)
                        host.layoutSubtreeIfNeeded()
                        if language == .chinese, size == .standard, width == 350 {
                            #expect(host.fittingSize.height < 180, "Narrow stages should use two baselines when their values fit.")
                        }
                        let image = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
                        host.cacheDisplay(in: host.bounds, to: image)
                        #expect(image.pixelsWide > 0 && image.pixelsHigh > 0)
                        if language == .chinese, size == .standard, width == 350, scheme == .dark {
                            #expect(inkBandsInFirstStage(image) == 2, "A compact native stage must actually paint two rows, not compress three rows into a shorter frame.")
                        }
                        let colors = Set(stride(from: 0, to: image.pixelsHigh, by: 4).flatMap { y in
                            stride(from: 0, to: image.pixelsWide, by: 4).compactMap { x in image.colorAt(x: x, y: y)?.description }
                        })
                        #expect(colors.count > 10)
                        try save(image, name: "execution-\(language)-\(size)-\(Int(width))-\(scheme).png")
                        #expect(!window.isVisible && !window.isKeyWindow)
                        window.close()
                    }
                }
            }
        }
        #expect(model.settings == original && model.pendingPromptSubmission == nil)
    }

    @Test func optionMenusKeepOnlyTheirLabelInThePanelRegardlessOfOptionCount() throws {
        _ = NSApplication.shared
        for size in [AppTextSize.standard, .extraLarge] {
            let models = ["GPT-6.1 Sol", "GPT-6 Astra", "GPT-6 Sol", "GPT-6 Luna"].map {
                CodexOption(label: $0, value: $0, selected: false)
            }
            var previousSize: CGSize?
            for choices in [models, models + (0..<100).map { CodexOption(label: "Extra model \($0)", value: "extra-\($0)", selected: false) }] {
                let host = NSHostingView(rootView: ExecutionOptionMenu(title: "Models", choices: choices, selection: "GPT-6.1 Sol",
                    select: { _ in Issue.record("Rendering is read only") }) {
                        Text("GPT-6.1 Sol").appScaledSystemFont(size: 15, weight: .semibold)
                            .frame(minHeight: 24 * size.scale)
                    }.frame(width: 164 * size.scale).environment(\.appTextSize, size)
                    .environment(\.appLanguage, .chinese).environment(\.colorScheme, .dark).tint(.orange))
                let window = makeWindow(size: host.fittingSize, scheme: .dark)
                window.contentView = host
                host.layoutSubtreeIfNeeded()
                let image = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
                host.cacheDisplay(in: host.bounds, to: image)
                #expect(host.fittingSize.height < 40 * size.scale)
                if let previousSize { #expect(host.fittingSize == previousSize) }
                previousSize = host.fittingSize
                #expect(!descendants(host).contains { ($0 as? NSTextField)?.isEditable == true })
                try save(image, name: "option-menu-\(choices.count)-\(size).png")
                #expect(!window.isVisible && !window.isKeyWindow)
                window.close()
            }
        }
    }

    @Test func runningScopesRemainSeparateAndLockedSynthesisIsStillReadable() async throws {
        _ = NSApplication.shared
        let fixture = try Fixture()
        defer { fixture.close() }
        for locked in [false, true] {
            fixture.model.activeRun = try run(locked: locked)
            for width: CGFloat in [460, 900] {
                let host = NSHostingView(rootView: ComposerExecutionConfiguration().environmentObject(fixture.model).environmentObject(fixture.model.convState)
                    .environment(\.appTextSize, .standard).environment(\.appLanguage, .chinese)
                    .environment(\.colorScheme, .dark).padding(16).background(ParallelCodexVisualStyle.composerSurface).frame(width: width))
                let window = makeWindow(size: host.fittingSize, scheme: .dark)
                window.contentView = host
                host.layoutSubtreeIfNeeded()
                try await Task.sleep(for: .milliseconds(40))
                host.layoutSubtreeIfNeeded()
                let image = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
                host.cacheDisplay(in: host.bounds, to: image)
                try save(image, name: "running-\(locked ? "locked" : "editable")-\(Int(width)).png")
                #expect(!window.isVisible && !window.isKeyWindow)
                window.close()
            }
        }
    }

    @Test func countEditorAppliesValidTypingImmediatelyWithoutConfirmationOrReflowDuplicates() async throws {
        _ = NSApplication.shared
        var commits: [Int] = []
        let host = NSHostingView(rootView: ExecutionCountEditor(title: "Candidates", value: 8, range: 1...4096,
            commit: { commits.append($0) }).frame(width: 300))
        let window = makeWindow(size: host.fittingSize, scheme: .dark)
        defer { window.close() }
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        let field = try #require(descendants(host).compactMap { $0 as? NSTextField }.first { $0.isEditable })
        for text in ["", "x", "4097", "1", "8", "12"] {
            field.stringValue = text
            field.delegate?.controlTextDidChange?(Notification(name: NSControl.textDidChangeNotification, object: field))
            await Task.yield()
            host.layoutSubtreeIfNeeded()
        }
        #expect(commits == [1, 8, 12], "Returning to the initial count must still apply when the model callback is delayed.")
        window.setContentSize(CGSize(width: 340, height: 260))
        host.layoutSubtreeIfNeeded()
        #expect(descendants(host).contains { $0 === field })
        #expect(field.stringValue == "12" && commits == [1, 8, 12])
        if let action = field.action { field.sendAction(action, to: field.target) }
        await Task.yield()
        #expect(commits == [1, 8, 12], "Enter must not require or duplicate a confirmation.")
        #expect(!window.isVisible && !window.isKeyWindow)
    }

    @Test func enteringMultiModelFromTheCountMenuPreservesTheSelectedExecutionSettings() async throws {
        _ = NSApplication.shared
        let fixture = try Fixture()
        defer { fixture.close() }
        let model = fixture.model
        model.settings.model = "gpt-6.2-sol"
        model.settings.effort = "low"
        model.settings.fast = .ultrafast
        let entry = CodexOption(label: "GPT-6.2 Sol", value: model.settings.model, selected: true,
            serviceTiers: ["default", "priority", "ultrafast"], defaultEffort: "high", supportedEfforts: ["low", "high"])
        let options = CodexModelOptions(configuredModel: nil, configuredEffort: nil, configuredServiceTier: nil,
            effectiveModel: entry.value, effectiveEffort: "high", effectiveFast: nil, models: [entry], efforts: [])
        _ = try await model.modelOptionsCache.refresh(context: model.primaryModelOptionsContext) { options }
        let host = NSHostingView(rootView: ComposerExecutionConfiguration().environmentObject(model).environmentObject(model.convState))
        let window = makeWindow(size: host.fittingSize, scheme: .dark)
        defer { window.close() }
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        let button = try #require(countButtons(in: host).first { $0.menu?.item(withTag: -2) != nil })
        let item = try #require(button.menu?.item(withTag: -2))
        try selectCountMenu(button, title: item.title)
        await Task.yield()
        let first = try #require(model.settings.agentSpecs.first)
        #expect(first.model == entry.value && first.count == 8)
        #expect(first.effort == "low" && first.fast == .ultrafast)
        #expect(fixture.store.loadSnapshot().settingsByWorkspace.values.first?.agentSpecs == [first])
    }

    @Test func customCountFitsFourDigitsAtEveryTextSizeAndDoesNotResizeWhileTyping() async throws {
        _ = NSApplication.shared
        for size in AppTextSize.allCases {
            for scheme in [ColorScheme.light, .dark] {
                var commits: [Int] = []
                let host = NSHostingView(rootView: ExecutionCountEditor(title: "候选", value: 4096, range: 1...4096,
                    commit: { commits.append($0) })
                    .padding(10 * size.scale).background(ParallelCodexVisualStyle.subtleSurface)
                    .environment(\.appTextSize, size).environment(\.appLanguage, .chinese).environment(\.colorScheme, scheme))
                let window = makeWindow(size: host.fittingSize, scheme: scheme)
                window.contentView = host
                host.layoutSubtreeIfNeeded()
                let field = try #require(descendants(host).compactMap { $0 as? NSTextField }.first { $0.isEditable })
                #expect(!descendants(host).contains { $0 is NSStepper })
                #expect(field.stringValue == "4096" && !field.isBezeled)
                let textWidth = (field.stringValue as NSString).size(withAttributes: [.font: field.font!]).width
                #expect(field.bounds.width >= textWidth, "The complete count must fit without ellipsis or a smaller font.")
                let original = host.fittingSize
                field.stringValue = "4095"
                field.delegate?.controlTextDidChange?(Notification(name: NSControl.textDidChangeNotification, object: field))
                await Task.yield()
                host.layoutSubtreeIfNeeded()
                #expect(commits == [4095], "\(commits); native field: \(field.stringValue)")
                #expect(field.stringValue == "4095")
                #expect(host.fittingSize == original)
                let image = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
                host.cacheDisplay(in: host.bounds, to: image)
                try save(image, name: "count-inline-\(size)-\(scheme).png")
                #expect(!window.isVisible && !window.isKeyWindow)
                window.close()
            }
        }
    }

    @Test func nativeOptionMenuKeepsCompleteTitlesAndDispatchesOnlyTheChosenValue() throws {
        _ = NSApplication.shared
        var selections: [String] = []
        let names = ["GPT Candidate Complete Model Name With Extended Reasoning Support", "GPT-6 Astra"]
        let choices = names.map { CodexOption(label: $0, value: $0, selected: false) }
        let host = NSHostingView(rootView: ExecutionOptionMenu(title: "Model", choices: choices,
            selection: names[0], select: { selections.append($0) }) {
                Text(names[0]).fixedSize(horizontal: false, vertical: true)
                    .appScaledSystemFont(size: 15).frame(width: 164)
            })
        let window = makeWindow(size: host.fittingSize, scheme: .dark)
        defer { window.close() }
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        let button = try #require(descendants(host).compactMap { $0 as? NSPopUpButton }.first)
        #expect(button.isAccessibilityElement() && button.accessibilityLabel() == "Model")
        #expect(button.itemArray.map(\.title) == names)
        #expect(button.alignmentRect(forFrame: button.frame).width <= 164,
                "Long menu items must not enlarge the control beyond the label's native alignment rectangle.")
        #expect(button.title == names[0] && selections.isEmpty)
        #expect(host.fittingSize.height > 40, "The visible model label wraps instead of native Menu truncation.")
        try selectOption(button, value: names[1])
        #expect(selections == [names[1]])
        #expect(!window.isVisible && !window.isKeyWindow)
    }

    @Test func nativeMenuKeepsDistinctWireValuesEvenWhenCatalogLabelsMatch() throws {
        _ = NSApplication.shared
        var selections: [String] = []
        let host = NSHostingView(rootView: ExecutionOptionMenu(title: "Model", choices: [
            CodexOption(label: "Same model label", value: "model-a", selected: false),
            CodexOption(label: "Same model label", value: "model-b", selected: false),
        ], selection: "model-a", select: { selections.append($0) }) { Text("Same model label") })
        let window = makeWindow(size: host.fittingSize, scheme: .dark)
        defer { window.close() }
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        let button = try #require(descendants(host).compactMap { $0 as? NSPopUpButton }.first)
        #expect(button.itemArray.map(\.title) == ["Same model label", "Same model label"])
        try selectOption(button, value: "model-b")
        #expect(selections == ["model-b"])
    }

    @Test func unavailableCatalogIsAnExplicitMenuStatusAndRetryNeverChangesTheModel() throws {
        _ = NSApplication.shared
        var retries = 0
        let choices = [CodexOption(label: "GPT-6 Astra", value: "gpt-6-astra", selected: true)]
        let host = NSHostingView(rootView: ExecutionOptionMenu(title: "Model", error: "Directory unavailable",
            retry: { retries += 1 }, choices: choices, selection: "gpt-6-astra",
            select: { _ in Issue.record("Retry must not select a model") }) { Text("GPT-6 Astra") }
            .environment(\.appLanguage, .english))
        let window = makeWindow(size: host.fittingSize, scheme: .dark)
        defer { window.close() }
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        let button = try #require(descendants(host).compactMap { $0 as? NSPopUpButton }.first)
        #expect(button.itemArray.compactMap { $0.representedObject as? String } == ["gpt-6-astra"])
        #expect(button.itemArray.first { $0.title == "Model list unavailable" }?.isEnabled == false)
        let retryIndex = try #require(button.itemArray.firstIndex { $0.title == "Reload models" })
        button.selectItem(at: retryIndex)
        let action = try #require(button.action)
        #expect(button.sendAction(action, to: button.target))
        #expect(retries == 1 && button.selectedItem?.representedObject as? String == "gpt-6-astra")
        #expect(!window.isVisible && !window.isKeyWindow)
    }

    private func descendants(_ view: NSView) -> [NSView] { [view] + view.subviews.flatMap(descendants) }

    private func countButtons(in view: NSView) -> [NSPopUpButton] {
        descendants(view).compactMap { $0 as? NSPopUpButton }.filter {
            $0.accessibilityLabel()?.hasSuffix("数量") == true || $0.accessibilityLabel()?.hasSuffix("Count") == true
        }
    }

    private func selectOption(_ button: NSPopUpButton, value: String) throws {
        let index = try #require(button.itemArray.firstIndex { $0.representedObject as? String == value })
        button.selectItem(at: index)
        let action = try #require(button.action)
        #expect(button.sendAction(action, to: button.target))
    }

    private func selectCountMenu(_ button: NSPopUpButton, title: String) throws {
        let menu = try #require(button.menu)
        menu.delegate?.menuNeedsUpdate?(menu)
        menu.update()
        let index = try #require(menu.items.firstIndex { $0.title == title })
        button.selectItem(at: index)
        let action = try #require(button.action)
        #expect(button.sendAction(action, to: button.target))
    }

    private func inkBandsInFirstStage(_ image: NSBitmapImageRep) -> Int {
        let background = image.colorAt(x: 0, y: 0)!.usingColorSpace(.sRGB)!
        var bands = 0, previous = -10
        for y in 0..<(image.pixelsHigh / 2) {
            let pixels = stride(from: image.pixelsWide / 8, to: image.pixelsWide, by: 2).filter { x in
                guard let color = image.colorAt(x: x, y: y)?.usingColorSpace(.sRGB) else { return false }
                return max(abs(color.redComponent - background.redComponent),
                    abs(color.greenComponent - background.greenComponent), abs(color.blueComponent - background.blueComponent)) > 0.22
            }
            if pixels.count >= 3 {
                if y - previous > 3 { bands += 1 }
                previous = y
            }
        }
        return bands
    }

    private func save(_ image: NSBitmapImageRep, name: String) throws {
        guard let path = ProcessInfo.processInfo.environment["PCR_EXECUTION_SURFACE_EVIDENCE"] else { return }
        let directory = URL(fileURLWithPath: path)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try #require(image.representation(using: .png, properties: [:])).write(to: directory.appendingPathComponent(name))
    }

    private func makeWindow(size: CGSize, scheme: ColorScheme) -> NSWindow {
        let window = NSWindow(contentRect: CGRect(origin: .zero, size: size), styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.appearance = NSAppearance(named: scheme == .dark ? .darkAqua : .aqua)
        return window
    }

    private func run(locked: Bool) throws -> RunSummary {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(RunSummary.self, from: JSONSerialization.data(withJSONObject: [
            "run_id": "qa-run", "status": "running", "workspace": "/tmp/qa", "prompt": "Fixture",
            "created_at": "2026-10-17T00:00:00Z", "updated_at": "2026-10-17T00:00:00Z",
            "config": ["synthesis_agents": 2, "synthesis_model": "gpt-6-astra", "synthesis_effort": "high", "synthesis_fast": false],
            "synced_back": false, "workspaces_deleted": false, "codex_homes_deleted": false,
            "worker_active": true, "worker_available": true, "event_count": 0,
            "can_update_synthesis": !locked, "agents": [],
        ]))
    }

    @MainActor private final class Fixture {
        let directory: URL
        let store: DesktopStateStore
        let model: AppModel
        init() throws {
            directory = FileManager.default.temporaryDirectory.appendingPathComponent("execution-config-\(UUID().uuidString)")
            store = DesktopStateStore(directory: directory)
            model = AppModel(client: PcrdClient(socketURL: directory.appendingPathComponent("absent.sock"),
                tokenURL: directory.appendingPathComponent("absent.token")), windowID: UUID(), desktopStateStore: store)
            model.selectedWorkspaceID = "qa"
            model.settings.agents = 8
            model.settings.synthesisAgents = 3
            model.settings.model = "gpt-6.1-sol"
            model.settings.effort = "max"
            model.settings.fast = .on
            model.settings.synthesisModel = "gpt-6-astra"
            model.settings.synthesisEffort = "ultra"
            model.settings.synthesisFast = .off
        }
        func close() {
            model.stopWindowObservation()
            model.synthesisSettingsTasks.values.forEach { $0.cancel() }
            model.settingsPersistenceTasks.values.forEach { $0.cancel() }
            try? FileManager.default.removeItem(at: directory)
        }
    }
}
