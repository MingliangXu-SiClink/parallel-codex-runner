import SwiftUI

/// Keep hover state and the highlight inside the row. The list can reflow
/// while answers arrive without moving a selection layer between siblings.
struct AnswerListRow: View {
    let entry: AnswerDirectory.Entry
    let language: AppLanguage
    let excerpt: String
    let status: String
    let glyph: String
    let selected: Bool
    let used: Bool
    let recommended: Bool
    let read: () -> Void
    let compare: (() -> Void)?

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorSchemeContrast) private var contrast
    @Environment(\.colorScheme) private var scheme
    @State private var hovered = false

    private var detail: String { excerpt.isEmpty ? status : excerpt }
    private var compareTitle: String { language.text("与当前回答对比", "Compare with current answer") }
    private var value: String {
        [selected ? language.text("正在阅读", "Reading") : nil,
         recommended && !used ? language.text("推荐", "Recommended") : nil,
         status, excerpt.isEmpty ? nil : excerpt].compactMap { $0 }.joined(separator: " · ")
    }

    var body: some View {
        Button(action: read) {
            HStack(alignment: .top, spacing: 9) {
                Group {
                    if entry.agent.isSuccessful || used {
                        AnswerSeal(mark: entry.mark)
                    } else {
                        ResultStatusGlyph(status: glyph)
                    }
                }
                .frame(width: 16, height: 17)
                .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Text(entry.name).fontWeight(selected ? .semibold : .medium).layoutPriority(1)
                        Spacer(minLength: 0)
                        if hovered && compare != nil {
                            Color.clear.frame(width: 24, height: 1)
                        } else if used || recommended {
                            AnswerBadge(used: used, language: language)
                        }
                    }.lineLimit(1).frame(minHeight: 17)
                    Text(verbatim: detail)
                        .appScaledSystemFont(size: 12)
                        .foregroundStyle(Color.primary.opacity(selected ? 0.86 : 0.69))
                        .lineLimit(2).lineSpacing(2).multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(.horizontal, 11).padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(detail)
        .accessibilityLabel(Text(entry.name))
        .accessibilityValue(Text(value))
        .accessibilityAddTraits(selected ? .isSelected : [])
        .accessibilityIdentifier("answers.agent.\(entry.id)")
        .accessibilityActions {
            if let compare { Button(compareTitle, action: compare) }
        }
        .contextMenu {
            if let compare {
                Button(action: compare) { Label(compareTitle, systemImage: "rectangle.split.2x1") }
            }
        }
        .overlay(alignment: .topTrailing) {
            if let compare, hovered {
                Button(action: compare) { Image(systemName: "rectangle.split.2x1") }
                    .buttonStyle(ParallelCodexIconButtonStyle(size: 26))
                    .help(compareTitle)
                    .accessibilityLabel(compareTitle)
                    .accessibilityIdentifier("answers.compare.\(entry.id)")
                    .padding(5)
            }
        }
        .background { highlight }
        .onHover { hovered = $0 }
    }

    private var highlight: some View {
        let shape = RoundedRectangle(cornerRadius: 10, style: .continuous)
        let tint = entry.mark.ink
        let border = contrast == .increased ? Color.primary : tint.opacity(0.3)
        let hover = Color.primary.opacity(hovered ? 0.05 : 0)
        return shape.fill(selected ? tint.opacity(scheme == .dark ? 0.22 : 0.10) : hover)
            .overlay { shape.strokeBorder(selected ? border : Color.clear, lineWidth: 1) }
            .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: selected)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.08), value: hovered)
            .allowsHitTesting(false)
    }
}
