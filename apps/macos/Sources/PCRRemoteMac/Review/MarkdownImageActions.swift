import AppKit
import ImageIO
import SwiftUI

struct MarkdownImageResource: Sendable {
    let image: CGImage
    let asset: ImageAsset
    let name: String

    private static let session: URLSession = {
        let config = URLSessionConfiguration.default
        config.requestCachePolicy = .returnCacheDataElseLoad
        config.urlCache = URLCache(memoryCapacity: 10 * 1024 * 1024, diskCapacity: 100 * 1024 * 1024)
        config.httpAdditionalHeaders = ["Accept": "image/*"]
        config.timeoutIntervalForRequest = 15
        return URLSession(configuration: config)
    }()

    static func supports(_ url: URL) -> Bool {
        switch url.scheme?.lowercased() {
        case "http", "https": true
        default: false
        }
    }

    static let byteLimit = 24 * 1024 * 1024

    static func loadAsset(_ url: URL, using session: URLSession = session) async throws -> ImageAsset {
        let (data, name) = try await read(url, using: session)
        return ImageAsset(data: data, suggestedName: name)
    }

    private static func read(_ url: URL, using session: URLSession) async throws -> (Data, String) {
        guard supports(url) else { throw URLError(.unsupportedURL) }
        let (data, response) = try await session.data(from: url)
        try Task.checkCancellation()
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        guard !data.isEmpty, data.count <= byteLimit else { throw URLError(.dataLengthExceedsMaximum) }
        return (data, response.suggestedFilename ?? url.lastPathComponent)
    }

    static func load(_ url: URL, using session: URLSession = session) async throws -> Self {
        let (data, name) = try await read(url, using: session)
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
            throw URLError(.cannotDecodeContentData)
        }
        return Self(image: image, asset: ImageAsset(data: data, suggestedName: name), name: name)
    }
}

// MARK: - Native Markdown Document Model & Parser

enum MarkdownDocumentBlock: Equatable, Sendable {
    struct ListItem: Equatable, Sendable {
        let depth: Int
        let marker: String
        let text: String
        let checked: Bool?
    }

    case heading(level: Int, text: String)
    case paragraph(String)
    case image(alt: String, source: URL, destination: URL?)
    case codeBlock(language: String, code: String)
    case quote([MarkdownDocumentBlock])
    case list([ListItem])
    case table(headers: [String], rows: [[String]])
    case divider

    static func isLinkedImageMarkdown(_ raw: String) -> Bool {
        parseStandaloneImage(raw.trimmingCharacters(in: .whitespacesAndNewlines))?.destination != nil
    }

    static func parseStandaloneImage(_ trimmed: String) -> (alt: String, source: URL, destination: URL?)? {
        // Linked image: [![alt](image-url)](destination-url)
        if trimmed.hasPrefix("[!["),
           let closeImage = trimmed.range(of: ")](") {
            let inner = String(trimmed[trimmed.index(after: trimmed.startIndex)..<trimmed.index(after: closeImage.lowerBound)])
            let tailStart = closeImage.upperBound
            if trimmed.hasSuffix(")"), tailStart < trimmed.index(before: trimmed.endIndex),
               let image = parseUnlinkedImage(inner),
               let destRaw = parseLinkTarget(String(trimmed[tailStart..<trimmed.index(before: trimmed.endIndex)])),
               let destURL = URL(string: destRaw) {
                return (image.alt, image.source, destURL)
            }
        }
        if let image = parseUnlinkedImage(trimmed) {
            return (image.alt, image.source, nil)
        }
        return nil
    }

    private static func parseUnlinkedImage(_ trimmed: String) -> (alt: String, source: URL)? {
        guard trimmed.hasPrefix("!["), trimmed.hasSuffix(")"),
              let mid = trimmed.range(of: "](") else { return nil }
        let alt = String(trimmed[trimmed.index(trimmed.startIndex, offsetBy: 2)..<mid.lowerBound])
        guard !alt.contains("]") else { return nil }
        let innerTarget = String(trimmed[mid.upperBound..<trimmed.index(before: trimmed.endIndex)])
        guard let rawTarget = parseLinkTarget(innerTarget),
              let url = URL(string: rawTarget) else { return nil }
        return (alt, url)
    }

    /// Parses `<url>` or `url` with an optional trailing quoted title (`"..."` or `'...'`).
    /// Returns nil if unquoted trailing content remains (so lines like `![a](u) and [b](c)` stay paragraphs).
    private static func parseLinkTarget(_ raw: String) -> String? {
        let value = raw.trimmingCharacters(in: .whitespaces)
        guard !value.isEmpty else { return nil }
        let urlPart: String
        let remainder: Substring
        if value.hasPrefix("<") {
            guard let close = value.firstIndex(of: ">") else { return nil }
            urlPart = String(value[value.index(after: value.startIndex)..<close])
            remainder = value[value.index(after: close)...].trimmingCharacters(in: .whitespaces)[...]
        } else if let space = value.firstIndex(where: { $0 == " " || $0 == "\t" }) {
            urlPart = String(value[..<space])
            remainder = value[space...].trimmingCharacters(in: .whitespaces)[...]
        } else {
            urlPart = value
            remainder = ""
        }
        guard !urlPart.isEmpty, !urlPart.contains(")"), !urlPart.contains("(") else { return nil }
        if remainder.isEmpty { return urlPart }
        if (remainder.hasPrefix("\"") && remainder.hasSuffix("\"") && remainder.count >= 2)
            || (remainder.hasPrefix("'") && remainder.hasSuffix("'") && remainder.count >= 2) {
            let inner = remainder.dropFirst().dropLast()
            let quote = remainder.first!
            if !inner.contains(quote) { return urlPart }
        }
        return nil
    }

    static func parse(_ source: String, quoteDepth: Int = 0) -> [MarkdownDocumentBlock] {
        let normalized = source.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
        let lines = normalized.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        var blocks: [MarkdownDocumentBlock] = []
        var i = 0

        while i < lines.count {
            let line = lines[i]
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.isEmpty {
                i += 1
                continue
            }

            // Fenced code block (``` or ~~~)
            if let fence = codeFence(trimmed) {
                let marker = fence.first!
                let language = String(trimmed.dropFirst(fence.count)).trimmingCharacters(in: .whitespaces)
                var codeLines: [String] = []
                i += 1
                while i < lines.count {
                    let closeTrimmed = lines[i].trimmingCharacters(in: .whitespaces)
                    let closeRun = closeTrimmed.prefix(while: { $0 == marker })
                    if closeRun.count >= fence.count,
                       closeTrimmed.dropFirst(closeRun.count).trimmingCharacters(in: .whitespaces).isEmpty {
                        i += 1
                        break
                    }
                    codeLines.append(lines[i])
                    i += 1
                }
                blocks.append(.codeBlock(language: language, code: codeLines.joined(separator: "\n")))
                continue
            }

            // ATX Heading (# .. ######)
            if let (level, text) = parseHeading(trimmed) {
                blocks.append(.heading(level: level, text: text))
                i += 1
                continue
            }

            // Thematic break (---, ***, ___)
            if isDivider(trimmed) {
                blocks.append(.divider)
                i += 1
                continue
            }

            // Standalone image or linked image
            if let img = parseStandaloneImage(trimmed) {
                blocks.append(.image(alt: img.alt, source: img.source, destination: img.destination))
                i += 1
                continue
            }

            // Blockquote (bounded recursion depth to prevent stack overflow on pathological input)
            if trimmed.hasPrefix(">") {
                var quoted: [String] = []
                while i < lines.count {
                    let t = lines[i].trimmingCharacters(in: .whitespaces)
                    guard t.hasPrefix(">") else { break }
                    var body = String(t.dropFirst())
                    if body.hasPrefix(" ") { body.removeFirst() }
                    quoted.append(body)
                    i += 1
                }
                let joined = quoted.joined(separator: "\n")
                let nested: [MarkdownDocumentBlock] = quoteDepth < 12
                    ? parse(joined, quoteDepth: quoteDepth + 1)
                    : [.paragraph(joined)]
                blocks.append(.quote(nested))
                continue
            }

            // GFM Pipe table
            if i + 1 < lines.count,
               line.contains("|"),
               isTableSeparator(lines[i + 1]) {
                let headers = splitTableRow(line)
                var rows: [[String]] = []
                i += 2
                while i < lines.count {
                    let rowLine = lines[i].trimmingCharacters(in: .whitespaces)
                    if rowLine.isEmpty || !rowLine.contains("|") { break }
                    rows.append(splitTableRow(lines[i]))
                    i += 1
                }
                blocks.append(.table(headers: headers, rows: rows))
                continue
            }

            // List (ordered or unordered)
            if parseListItem(line) != nil {
                var items: [ListItem] = []
                while i < lines.count {
                    if let item = parseListItem(lines[i]) {
                        items.append(item)
                        i += 1
                    } else {
                        break
                    }
                }
                blocks.append(.list(items))
                continue
            }

            // Paragraph (accumulate consecutive non-block lines)
            var paragraph: [String] = [line]
            i += 1
            while i < lines.count {
                let next = lines[i]
                let nextTrimmed = next.trimmingCharacters(in: .whitespaces)
                if nextTrimmed.isEmpty
                    || codeFence(nextTrimmed) != nil
                    || parseHeading(nextTrimmed) != nil
                    || isDivider(nextTrimmed)
                    || parseStandaloneImage(nextTrimmed) != nil
                    || nextTrimmed.hasPrefix(">")
                    || parseListItem(next) != nil
                    || (i + 1 < lines.count && next.contains("|") && isTableSeparator(lines[i + 1])) {
                    break
                }
                paragraph.append(next)
                i += 1
            }
            blocks.append(.paragraph(paragraph.joined(separator: "\n")))
        }

        return blocks
    }

    private static func codeFence(_ trimmed: String) -> String? {
        if trimmed.hasPrefix("```") { return String(trimmed.prefix(while: { $0 == "`" })) }
        if trimmed.hasPrefix("~~~") { return String(trimmed.prefix(while: { $0 == "~" })) }
        return nil
    }

    private static func parseHeading(_ trimmed: String) -> (Int, String)? {
        let hashes = trimmed.prefix(while: { $0 == "#" })
        guard (1...6).contains(hashes.count) else { return nil }
        let rest = trimmed.dropFirst(hashes.count)
        guard rest.isEmpty || rest.first == " " || rest.first == "\t" else { return nil }
        let title = rest.trimmingCharacters(in: .whitespaces)
            .replacingOccurrences(of: #"\s+#+$"#, with: "", options: .regularExpression)
        return (hashes.count, title)
    }

    private static func isDivider(_ trimmed: String) -> Bool {
        let compact = trimmed.filter { $0 != " " && $0 != "\t" }
        guard compact.count >= 3, let first = compact.first, ["-", "*", "_"].contains(first) else { return false }
        return compact.allSatisfy { $0 == first }
    }

    private static func isTableSeparator(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard trimmed.contains("-") else { return false }
        let cells = splitTableRow(trimmed)
        return !cells.isEmpty && cells.allSatisfy { cell in
            let c = cell.trimmingCharacters(in: .whitespaces)
            guard !c.isEmpty else { return false }
            return c.allSatisfy { $0 == "-" || $0 == ":" } && c.contains("-")
        }
    }

    private static func splitTableRow(_ line: String) -> [String] {
        var trimmed = line.trimmingCharacters(in: .whitespaces)
        if trimmed.hasPrefix("|") { trimmed.removeFirst() }
        if trimmed.hasSuffix("|") { trimmed.removeLast() }
        return trimmed.split(separator: "|", omittingEmptySubsequences: false)
            .map { $0.trimmingCharacters(in: .whitespaces) }
    }

    private static func parseListItem(_ line: String) -> ListItem? {
        let indent = line.prefix(while: { $0 == " " || $0 == "\t" })
        let spaces = indent.reduce(0) { $0 + ($1 == "\t" ? 4 : 1) }
        let depth = min(6, spaces / 2)
        let rest = String(line.dropFirst(indent.count))

        var marker: String?
        var body: String?
        if let first = rest.first, ["-", "*", "+"].contains(first),
           rest.count >= 2, rest[rest.index(after: rest.startIndex)] == " " {
            marker = "•"
            body = String(rest.dropFirst(2))
        } else if let dot = rest.firstIndex(of: "."), dot > rest.startIndex {
            let digits = rest[..<dot]
            let afterDot = rest.index(after: dot)
            if digits.allSatisfy(\.isNumber), afterDot < rest.endIndex, rest[afterDot] == " " {
                marker = "\(digits)."
                body = String(rest[rest.index(after: afterDot)...])
            }
        }
        guard let marker, var text = body else { return nil }
        var checked: Bool?
        if text.hasPrefix("[ ] ") {
            checked = false
            text = String(text.dropFirst(4))
        } else if text.hasPrefix("[x] ") || text.hasPrefix("[X] ") {
            checked = true
            text = String(text.dropFirst(4))
        }
        return ListItem(depth: depth, marker: marker, text: text, checked: checked)
    }
}

// MARK: - Native SwiftUI Markdown Renderer

struct MarkdownDocumentView: View {
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.openURL) private var openURL
    let content: String

    private var blocks: [MarkdownDocumentBlock] {
        MarkdownDocumentBlock.parse(content)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                renderBlock(block)
            }
        }
    }

    private func renderBlock(_ block: MarkdownDocumentBlock) -> AnyView {
        switch block {
        case .heading(let level, let text):
            let size: CGFloat = switch level {
            case 1: 26
            case 2: 22
            case 3: 19
            case 4: 17
            case 5: 15
            default: 14
            }
            return AnyView(
                VStack(alignment: .leading, spacing: 6) {
                    inlineMarkdownText(text)
                        .appScaledSystemFont(size: size, weight: .semibold)
                    if level <= 2 { Divider() }
                }
                .padding(.top, level == 1 ? 4 : 8)
            )

        case .paragraph(let text):
            return AnyView(
                inlineMarkdownText(text)
                    .appScaledSystemFont(size: 15)
                    .lineSpacing(4)
            )

        case .image(let alt, let source, let destination):
            return AnyView(renderImageBlock(alt: alt, source: source, destination: destination))

        case .codeBlock(let language, let code):
            return AnyView(MarkdownCodeBlockView(language: language, code: code, dark: colorScheme == .dark))

        case .quote(let nested):
            return AnyView(
                HStack(alignment: .top, spacing: 12) {
                    RoundedRectangle(cornerRadius: 1.5)
                        .fill(Color.secondary.opacity(0.45))
                        .frame(width: 3)
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(Array(nested.enumerated()), id: \.offset) { _, inner in
                            renderBlock(inner)
                        }
                    }
                    .foregroundStyle(.secondary)
                }
                .padding(.vertical, 2)
            )

        case .list(let items):
            return AnyView(
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            if let checked = item.checked {
                                Image(systemName: checked ? "checkmark.square.fill" : "square")
                                    .foregroundStyle(checked ? Color.accentColor : Color.secondary)
                            } else {
                                Text(item.marker)
                                    .foregroundStyle(.secondary)
                                    .frame(minWidth: 16, alignment: .trailing)
                            }
                            inlineMarkdownText(item.text)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .appScaledSystemFont(size: 15)
                        .padding(.leading, CGFloat(item.depth) * 18)
                    }
                }
            )

        case .table(let headers, let rows):
            let columnCount = max(headers.count, rows.map(\.count).max() ?? 0)
            return AnyView(
                ScrollView(.horizontal, showsIndicators: true) {
                    VStack(alignment: .leading, spacing: 0) {
                        tableRow(headers, columnCount: columnCount, isHeader: true)
                        ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                            Divider()
                            tableRow(row, columnCount: columnCount, isHeader: false)
                        }
                    }
                    .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.secondary.opacity(0.25), lineWidth: 1))
                    .clipShape(RoundedRectangle(cornerRadius: 6))
                }
            )

        case .divider:
            return AnyView(Divider().padding(.vertical, 4))
        }
    }

    @ViewBuilder
    private func renderImageBlock(alt: String, source: URL, destination: URL?) -> some View {
        let fallbackLabel = alt.isEmpty ? (source.lastPathComponent.isEmpty ? source.absoluteString : source.lastPathComponent) : alt
        if MarkdownImageResource.supports(source) {
            if let destination {
                Button {
                    openURL(destination)
                } label: {
                    MarkdownImageThumbnail(url: source, isLink: true, fallbackLabel: fallbackLabel).id(source)
                }
                .buttonStyle(.plain)
            } else {
                MarkdownImageThumbnail(url: source, isLink: false, fallbackLabel: nil).id(source)
            }
        } else if let destination {
            Button {
                openURL(destination)
            } label: {
                Text(fallbackLabel)
                    .appScaledSystemFont(size: 15)
                    .foregroundStyle(Color.accentColor)
                    .underline()
            }
            .buttonStyle(.plain)
        }
    }

    private func tableRow(_ cells: [String], columnCount: Int, isHeader: Bool) -> some View {
        HStack(alignment: .top, spacing: 0) {
            ForEach(0..<columnCount, id: \.self) { col in
                let value = col < cells.count ? cells[col] : ""
                inlineMarkdownText(value)
                    .appScaledSystemFont(size: 14, weight: isHeader ? .semibold : .regular)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .frame(minWidth: 110, maxWidth: 280, alignment: .leading)
                if col + 1 < columnCount { Divider() }
            }
        }
        .background(isHeader ? Color.secondary.opacity(0.08) : Color.clear)
    }

    private func inlineMarkdownText(_ raw: String) -> Text {
        let options = AttributedString.MarkdownParsingOptions(
            allowsExtendedAttributes: true,
            interpretedSyntax: .inlineOnlyPreservingWhitespace,
            failurePolicy: .returnPartiallyParsedIfPossible
        )
        if let attributed = try? AttributedString(markdown: raw, options: options) {
            return Text(attributed)
        }
        return Text(raw)
    }
}

private struct MarkdownCodeBlockView: View {
    @Environment(\.appTextSize) private var appTextSize
    let language: String
    let code: String
    let dark: Bool

    var body: some View {
        let syntaxLanguage = language.isEmpty ? "plaintext"
            : ReviewSyntaxRequest(text: "", path: "snippet.\(language)", isDiff: false, fontSize: 13, dark: dark).language
        let font = ReviewSyntaxRequest.font(ofSize: 13 * appTextSize.scale)
        let styled = ReviewSyntaxHighlighter.highlight(
            code,
            language: syntaxLanguage == "plaintext" ? language.lowercased() : syntaxLanguage,
            font: font,
            palette: ReviewSyntaxPalette(dark: dark)
        )
        VStack(alignment: .leading, spacing: 0) {
            if !language.isEmpty {
                Text(language)
                    .appScaledSystemFont(size: 11, weight: .medium, design: .monospaced)
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 12)
                    .padding(.top, 8)
            }
            ScrollView(.horizontal, showsIndicators: true) {
                Text(AttributedString(styled))
                    .textSelection(.enabled)
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .background(Color(nsColor: dark ? NSColor(white: 0.10, alpha: 1) : NSColor(white: 0.96, alpha: 1)))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.secondary.opacity(0.2), lineWidth: 1))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }
}

private struct MarkdownImageThumbnail: View {
    let url: URL
    let isLink: Bool
    let fallbackLabel: String?
    @State private var resource: MarkdownImageResource?
    @State private var loadFailed = false

    var body: some View {
        Group {
            if let resource {
                ImageActionThumbnail(asset: resource.asset, label: resource.name, opensOnClick: !isLink) {
                    Image(decorative: resource.image, scale: 1)
                        .resizable()
                        .scaledToFit()
                        .frame(maxWidth: CGFloat(resource.image.width), maxHeight: CGFloat(resource.image.height))
                }
            } else if loadFailed, let fallbackLabel {
                Text(fallbackLabel)
                    .appScaledSystemFont(size: 15)
                    .foregroundStyle(Color.accentColor)
                    .underline()
            } else {
                Color.clear.frame(width: 0, height: 0)
            }
        }
        .task(id: url) {
            loadFailed = false
            do {
                let loaded = try await MarkdownImageResource.load(url)
                if !Task.isCancelled { resource = loaded }
            } catch {
                if !Task.isCancelled { loadFailed = true }
            }
        }
    }
}
