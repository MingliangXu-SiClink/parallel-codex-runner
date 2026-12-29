import SwiftUI

/// Keep the question in reach without pushing either reader off a small screen.
struct ComparisonQuestion: View {
    let prompt: String
    let language: AppLanguage
    @State private var expanded = false
    @Environment(\.appTextSize) private var textSize
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Group {
            if expanded {
                HStack(alignment: .top, spacing: 8) {
                    ViewThatFits(in: .vertical) {
                        question(prompt)
                        ScrollView { question(prompt) }
                            .accessibilityIdentifier("compare.question.scroll")
                    }
                    toggle
                }
                .frame(maxHeight: 146, alignment: .top)
            } else {
                // Bound the work of sizing a pasted document until the user opens it.
                let sample = String(prompt.prefix(768))
                ViewThatFits(in: .vertical) {
                    if sample.utf8.count == prompt.utf8.count {
                        question(sample)
                    }
                    HStack(spacing: 8) {
                        Text(verbatim: sample).lineLimit(3).textSelection(.enabled)
                        toggle
                    }
                }
                .frame(maxHeight: ceil(21 * textSize.scale) * 3)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .appScaledSystemFont(size: 15)
        .padding(.horizontal, 16).padding(.vertical, 11)
        .background(.primary.opacity(0.055), in: RoundedRectangle(cornerRadius: 17))
        .frame(maxWidth: 710)
    }

    private func question(_ text: String) -> some View {
        Text(verbatim: text)
            .fixedSize(horizontal: false, vertical: true)
            .textSelection(.enabled)
    }

    private var toggle: some View {
        let title = expanded ? language.text("收起问题", "Collapse question")
            : language.text("展开完整问题", "Show full question")
        return Button {
            withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.16)) { expanded.toggle() }
        } label: {
            Image(systemName: expanded ? "chevron.up" : "chevron.down")
                .appScaledSystemFont(size: 12, weight: .medium)
        }
        .buttonStyle(ParallelCodexIconButtonStyle())
        .accessibilityIdentifier("compare.question.toggle")
        .accessibilityLabel(title)
        .help(title)
    }
}
