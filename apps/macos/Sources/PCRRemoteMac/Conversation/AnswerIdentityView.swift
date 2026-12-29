import SwiftUI

extension AnswerIdentity {
    var ink: Color {
        Color(red: Double((color >> 16) & 255) / 255,
              green: Double((color >> 8) & 255) / 255, blue: Double(color & 255) / 255)
    }
}

struct AnswerSeal: View {
    let mark: AnswerIdentity

    var body: some View {
        Canvas { context, size in
            let ink = mark.ink
            context.scaleBy(x: size.width / 20, y: size.height / 20)
            for stroke in mark.strokes {
                var part = context
                part.translateBy(x: CGFloat(stroke.x), y: CGFloat(stroke.y))
                part.rotate(by: .degrees(Double(stroke.angle)))
                let w = CGFloat(stroke.w), h = CGFloat(stroke.h)
                let rect = CGRect(x: -w/2, y: -h/2, width: w, height: h)
                part.fill(Path(roundedRect: rect, cornerRadius: min(w,h)/2), with: .color(ink))
            }
        }
    }
}

struct AnswerBadge: View {
    let used: Bool
    let language: AppLanguage

    private var title: String {
        used ? language.text("已采用", "Used") : language.text("推荐", "Recommended")
    }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 4) {
                glyph
                Text(title).foregroundStyle(.secondary)
            }.fixedSize()
            glyph.accessibilityLabel(title)
        }
        .appScaledSystemFont(size: 11, weight: .medium)
        .help(title)
    }

    private var glyph: some View {
        Image(systemName: used ? "checkmark.circle.fill" : "star.fill")
            .foregroundStyle(used ? Color.green : Color.orange)
    }
}
