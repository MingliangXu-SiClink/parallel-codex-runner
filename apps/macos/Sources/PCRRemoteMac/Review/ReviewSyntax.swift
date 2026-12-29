import AppKit

struct ReviewSyntaxRequest: Equatable, Sendable {
    let text: String
    let path: String
    let isDiff: Bool
    let fontSize: CGFloat
    let dark: Bool

    static func font(ofSize size: CGFloat) -> NSFont {
        NSFont(name: "Menlo-Regular", size: size) ?? .monospacedSystemFont(ofSize: size, weight: .regular)
    }

    var language: String {
        let name = (path as NSString).lastPathComponent.lowercased()
        if name == "dockerfile" { return "dockerfile" }
        if name == "makefile" { return "makefile" }
        return ["swift": "swift", "py": "python", "kt": "kotlin", "kts": "kotlin",
                "js": "javascript", "jsx": "javascript", "mjs": "javascript",
                "ts": "typescript", "tsx": "typescript", "json": "json",
                "html": "xml", "xml": "xml", "svg": "xml", "plist": "xml",
                "css": "css", "scss": "scss", "sh": "bash", "zsh": "bash",
                "bash": "bash", "yaml": "yaml", "yml": "yaml", "toml": "ini",
                "ini": "ini", "md": "markdown", "markdown": "markdown",
                "c": "c", "h": "c", "cpp": "cpp", "hpp": "cpp", "m": "objectivec",
                "mm": "objectivec", "rs": "rust", "go": "go", "java": "java",
                "rb": "ruby", "sql": "sql", "r": "r", "tex": "latex"][(path as NSString).pathExtension.lowercased()]
            ?? "plaintext"
    }
}

// Immutable Foundation text is transferred from the serial syntax worker to AppKit.
struct ReviewStyledText: @unchecked Sendable {
    let value: NSAttributedString
}

actor ReviewSyntaxRenderer {
    static let shared = ReviewSyntaxRenderer()

    func render(_ request: ReviewSyntaxRequest) -> ReviewStyledText {
        let palette = ReviewSyntaxPalette(dark: request.dark)
        let base: [NSAttributedString.Key: Any] = [
            .font: ReviewSyntaxRequest.font(ofSize: request.fontSize),
            .foregroundColor: palette.foreground
        ]
        func highlight(_ source: String) -> NSAttributedString {
            guard request.language != "plaintext" else {
                return NSAttributedString(string: source, attributes: base)
            }
            return ReviewSyntaxHighlighter.highlight(
                source,
                language: request.language,
                font: ReviewSyntaxRequest.font(ofSize: request.fontSize),
                palette: palette
            )
        }
        guard request.isDiff else { return ReviewStyledText(value: highlight(request.text)) }

        let lines = ReviewDiffSyntax.lines(request.text)
        let before = lines.filter { $0.kind == " " || $0.kind == "-" }.map(\.source).joined()
        let after = lines.filter { $0.kind == " " || $0.kind == "+" }.map(\.source).joined()
        let oldStyle = highlight(before), newStyle = highlight(after)
        let result = NSMutableAttributedString(string: request.text, attributes: base)
        var oldOffset = 0, newOffset = 0
        for line in lines {
            let length = (line.source as NSString).length
            let offset = line.kind == "-" ? oldOffset : newOffset
            let styled = line.kind == "-" ? oldStyle : newStyle
            if line.kind != nil, offset + length <= styled.length {
                styled.enumerateAttributes(in: NSRange(location: offset, length: length)) { attributes, range, _ in
                    result.addAttributes(attributes, range: NSRange(
                        location: line.range.location + 1 + range.location - offset, length: range.length))
                }
                if line.kind != "+" { oldOffset += length }
                if line.kind != "-" { newOffset += length }
                if line.kind == "+" || line.kind == "-" {
                    let color: NSColor = line.kind == "+" ? .systemGreen : .systemRed
                    result.addAttribute(.backgroundColor, value: color.withAlphaComponent(request.dark ? 0.14 : 0.09),
                                        range: line.range)
                    result.addAttribute(.foregroundColor, value: color,
                                        range: NSRange(location: line.range.location, length: 1))
                }
            } else {
                result.addAttribute(.foregroundColor, value: request.dark
                    ? NSColor(white: 0.58, alpha: 1) : NSColor(white: 0.42, alpha: 1), range: line.range)
            }
        }
        return ReviewStyledText(value: result.copy() as! NSAttributedString)
    }
}

struct ReviewSyntaxPalette: Sendable {
    let foreground: NSColor
    let keyword: NSColor
    let declaration: NSColor
    let typeName: NSColor
    let string: NSColor
    let comment: NSColor
    let number: NSColor
    let property: NSColor
    let tag: NSColor

    init(dark: Bool) {
        if dark {
            foreground = NSColor(srgbRed: 0.902, green: 0.929, blue: 0.953, alpha: 1) // #E6EDF3
            keyword = NSColor(srgbRed: 1.000, green: 0.482, blue: 0.447, alpha: 1)    // #FF7B72
            declaration = NSColor(srgbRed: 0.824, green: 0.659, blue: 1.000, alpha: 1) // #D2A8FF
            typeName = NSColor(srgbRed: 1.000, green: 0.651, blue: 0.341, alpha: 1)   // #FFA657
            string = NSColor(srgbRed: 0.647, green: 0.839, blue: 1.000, alpha: 1)     // #A5D6FF
            comment = NSColor(srgbRed: 0.545, green: 0.580, blue: 0.620, alpha: 1)    // #8B949E
            number = NSColor(srgbRed: 0.475, green: 0.753, blue: 1.000, alpha: 1)     // #79C0FF
            property = NSColor(srgbRed: 0.475, green: 0.753, blue: 1.000, alpha: 1)   // #79C0FF
            tag = NSColor(srgbRed: 0.494, green: 0.906, blue: 0.529, alpha: 1)         // #7EE787
        } else {
            foreground = NSColor(srgbRed: 0.141, green: 0.161, blue: 0.184, alpha: 1) // #24292F
            keyword = NSColor(srgbRed: 0.812, green: 0.133, blue: 0.180, alpha: 1)    // #CF222E
            declaration = NSColor(srgbRed: 0.510, green: 0.314, blue: 0.875, alpha: 1) // #8250DF
            typeName = NSColor(srgbRed: 0.584, green: 0.220, blue: 0.000, alpha: 1)   // #953800
            string = NSColor(srgbRed: 0.039, green: 0.188, blue: 0.412, alpha: 1)     // #0A3069
            comment = NSColor(srgbRed: 0.431, green: 0.467, blue: 0.506, alpha: 1)    // #6E7781
            number = NSColor(srgbRed: 0.020, green: 0.314, blue: 0.682, alpha: 1)     // #0550AE
            property = NSColor(srgbRed: 0.020, green: 0.314, blue: 0.682, alpha: 1)   // #0550AE
            tag = NSColor(srgbRed: 0.067, green: 0.388, blue: 0.161, alpha: 1)         // #116329
        }
    }
}

/// Fast single-pass UTF-16 lexical highlighter for all 25 review languages.
enum ReviewSyntaxHighlighter {
    private enum CommentStyle { case cStyle, hash, sqlDash, latexPercent, xml, none }

    private struct Spec {
        let keywords: Set<String>
        let declKeywords: Set<String>
        let literals: Set<String>
        let comments: CommentStyle
        let caseInsensitive: Bool
        let supportsSingleQuotedStrings: Bool
        let supportsBackticks: Bool
        let supportsTripleQuotes: Bool
        let supportsPreprocessor: Bool
    }

    static func highlight(
        _ source: String,
        language: String,
        font: NSFont,
        palette: ReviewSyntaxPalette
    ) -> NSAttributedString {
        let result = NSMutableAttributedString(string: source, attributes: [
            .font: font,
            .foregroundColor: palette.foreground
        ])
        let ns = source as NSString
        let length = ns.length
        guard length > 0 else { return result.copy() as! NSAttributedString }

        // Dispatch specialized non-C-like grammars first.
        switch language {
        case "xml":
            highlightXML(ns, in: result, palette: palette)
            return result.copy() as! NSAttributedString
        case "json":
            highlightJSON(ns, in: result, palette: palette)
            return result.copy() as! NSAttributedString
        case "yaml", "ini":
            highlightKeyValue(ns, isYAML: language == "yaml", in: result, palette: palette)
            return result.copy() as! NSAttributedString
        case "markdown":
            highlightMarkdown(ns, in: result, palette: palette)
            return result.copy() as! NSAttributedString
        case "latex":
            highlightLaTeX(ns, in: result, palette: palette)
            return result.copy() as! NSAttributedString
        case "css", "scss":
            highlightCSS(ns, in: result, palette: palette)
            return result.copy() as! NSAttributedString
        case "makefile":
            highlightMakefile(ns, in: result, palette: palette)
            return result.copy() as! NSAttributedString
        default:
            break
        }

        let spec = Self.spec(for: language)
        var i = 0
        var expectDeclarationName = false

        while i < length {
            let ch = ns.character(at: i)

            // Whitespace resets line-level state but keeps declaration expectation across spaces.
            if ch == 0x20 || ch == 0x09 || ch == 0x0D {
                i += 1
                continue
            }
            if ch == 0x0A {
                expectDeclarationName = false
                i += 1
                continue
            }

            // Comments
            if spec.comments == .cStyle && ch == 0x2F && i + 1 < length {
                let next = ns.character(at: i + 1)
                if next == 0x2F {
                    let end = scanToEndOfLine(ns, from: i + 2)
                    result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                    i = end
                    expectDeclarationName = false
                    continue
                }
                if next == 0x2A {
                    let end = scanBlockComment(ns, from: i + 2)
                    result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                    i = end
                    continue
                }
            } else if spec.comments == .hash && ch == 0x23 {
                let end = scanToEndOfLine(ns, from: i + 1)
                result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                i = end
                expectDeclarationName = false
                continue
            } else if spec.comments == .sqlDash {
                if ch == 0x2D /* - */ && i + 1 < length && ns.character(at: i + 1) == 0x2D {
                    let end = scanToEndOfLine(ns, from: i + 2)
                    result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                    i = end
                    continue
                }
                if ch == 0x2F && i + 1 < length && ns.character(at: i + 1) == 0x2A {
                    let end = scanBlockComment(ns, from: i + 2)
                    result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                    i = end
                    continue
                }
            }

            // Preprocessor / attributes / decorators (#include, @MainActor, #[derive])
            if (spec.supportsPreprocessor && ch == 0x23 /* # */)
                || (ch == 0x40 /* @ */ && ["swift", "python", "kotlin", "java", "typescript", "javascript", "objectivec"].contains(language)) {
                var end = i + 1
                while end < length && isIdentifierPart(ns.character(at: end)) { end += 1 }
                if end > i + 1 {
                    result.addAttribute(.foregroundColor, value: palette.keyword, range: NSRange(location: i, length: end - i))
                    i = end
                    continue
                }
            }

            // Strings (triple-quoted, double-quoted, single-quoted, backtick)
            if ch == 0x22 /* " */
                || (spec.supportsSingleQuotedStrings && ch == 0x27 /* ' */)
                || (spec.supportsBackticks && ch == 0x60 /* ` */) {
                let end: Int
                if spec.supportsTripleQuotes && ch != 0x60 && i + 2 < length
                    && ns.character(at: i + 1) == ch && ns.character(at: i + 2) == ch {
                    end = scanTripleQuotedString(ns, quote: ch, from: i + 3)
                } else {
                    end = scanQuotedString(ns, quote: ch, multiline: ch == 0x60, from: i + 1)
                }
                result.addAttribute(.foregroundColor, value: palette.string, range: NSRange(location: i, length: end - i))
                i = end
                expectDeclarationName = false
                continue
            }

            // Numbers
            if isDigit(ch) && (i == 0 || !isIdentifierPart(ns.character(at: i - 1))) {
                let end = scanNumber(ns, from: i)
                result.addAttribute(.foregroundColor, value: palette.number, range: NSRange(location: i, length: end - i))
                i = end
                expectDeclarationName = false
                continue
            }

            // Bash / Ruby / Objective-C variables ($VAR)
            if ch == 0x24 /* $ */ && ["bash", "ruby"].contains(language) {
                var end = i + 1
                if end < length && ns.character(at: end) == 0x7B /* { */ {
                    end += 1
                    while end < length && ns.character(at: end) != 0x7D && ns.character(at: end) != 0x0A { end += 1 }
                    if end < length && ns.character(at: end) == 0x7D { end += 1 }
                } else {
                    while end < length && isIdentifierPart(ns.character(at: end)) { end += 1 }
                }
                if end > i + 1 {
                    result.addAttribute(.foregroundColor, value: palette.property, range: NSRange(location: i, length: end - i))
                    i = end
                    continue
                }
            }

            // Identifiers, keywords, types, declarations
            if isIdentifierStart(ch) {
                var end = i + 1
                while end < length && isIdentifierPart(ns.character(at: end)) { end += 1 }
                let range = NSRange(location: i, length: end - i)
                let word = ns.substring(with: range)
                let lookup = spec.caseInsensitive ? word.lowercased() : word
                if spec.keywords.contains(lookup) {
                    result.addAttribute(.foregroundColor, value: palette.keyword, range: range)
                    expectDeclarationName = spec.declKeywords.contains(lookup)
                } else if spec.literals.contains(lookup) {
                    result.addAttribute(.foregroundColor, value: palette.number, range: range)
                    expectDeclarationName = false
                } else if expectDeclarationName {
                    result.addAttribute(.foregroundColor, value: palette.declaration, range: range)
                    expectDeclarationName = false
                } else if isUpperASCII(ch) && word.count > 1 && word.contains(where: { $0.isLowercase })
                    && ["swift", "kotlin", "java", "typescript", "javascript", "rust", "go", "cpp", "objectivec", "python", "ruby"].contains(language) {
                    result.addAttribute(.foregroundColor, value: palette.typeName, range: range)
                }
                i = end
                continue
            }

            expectDeclarationName = false
            i += 1
        }

        return result.copy() as! NSAttributedString
    }

    // MARK: - Specialized highlighters

    private static func highlightJSON(_ ns: NSString, in result: NSMutableAttributedString, palette: ReviewSyntaxPalette) {
        let length = ns.length
        var i = 0
        while i < length {
            let ch = ns.character(at: i)
            if ch == 0x22 /* " */ {
                let end = scanQuotedString(ns, quote: 0x22, multiline: false, from: i + 1)
                var probe = end
                while probe < length && (ns.character(at: probe) == 0x20 || ns.character(at: probe) == 0x09) { probe += 1 }
                let isKey = probe < length && ns.character(at: probe) == 0x3A /* : */
                result.addAttribute(.foregroundColor, value: isKey ? palette.property : palette.string,
                                    range: NSRange(location: i, length: end - i))
                i = end
            } else if isDigit(ch) || (ch == 0x2D && i + 1 < length && isDigit(ns.character(at: i + 1))) {
                let end = scanNumber(ns, from: ch == 0x2D ? i + 1 : i)
                result.addAttribute(.foregroundColor, value: palette.number, range: NSRange(location: i, length: end - i))
                i = end
            } else if isIdentifierStart(ch) {
                var end = i + 1
                while end < length && isIdentifierPart(ns.character(at: end)) { end += 1 }
                let word = ns.substring(with: NSRange(location: i, length: end - i))
                if word == "true" || word == "false" || word == "null" {
                    result.addAttribute(.foregroundColor, value: palette.keyword, range: NSRange(location: i, length: end - i))
                }
                i = end
            } else {
                i += 1
            }
        }
    }

    private static func highlightXML(_ ns: NSString, in result: NSMutableAttributedString, palette: ReviewSyntaxPalette) {
        let length = ns.length
        var i = 0
        while i < length {
            if ns.character(at: i) == 0x3C /* < */ {
                if i + 3 < length && ns.substring(with: NSRange(location: i, length: 4)) == "<!--" {
                    let found = ns.range(of: "-->", options: [], range: NSRange(location: i + 4, length: length - (i + 4)))
                    let end = found.location == NSNotFound ? length : NSMaxRange(found)
                    result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                    i = end
                    continue
                }
                var p = i + 1
                if p < length && (ns.character(at: p) == 0x2F || ns.character(at: p) == 0x3F || ns.character(at: p) == 0x21) { p += 1 }
                let tagStart = p
                while p < length {
                    let c = ns.character(at: p)
                    if isIdentifierPart(c) || c == 0x2D || c == 0x3A { p += 1 } else { break }
                }
                if p > tagStart {
                    result.addAttribute(.foregroundColor, value: palette.tag, range: NSRange(location: tagStart, length: p - tagStart))
                }
                while p < length && ns.character(at: p) != 0x3E /* > */ {
                    let c = ns.character(at: p)
                    if c == 0x22 || c == 0x27 {
                        let end = scanQuotedString(ns, quote: c, multiline: false, from: p + 1)
                        result.addAttribute(.foregroundColor, value: palette.string, range: NSRange(location: p, length: end - p))
                        p = end
                    } else if isIdentifierStart(c) {
                        var end = p + 1
                        while end < length && (isIdentifierPart(ns.character(at: end)) || ns.character(at: end) == 0x2D || ns.character(at: end) == 0x3A) { end += 1 }
                        result.addAttribute(.foregroundColor, value: palette.property, range: NSRange(location: p, length: end - p))
                        p = end
                    } else {
                        p += 1
                    }
                }
                i = min(length, p + 1)
            } else {
                i += 1
            }
        }
    }

    private static func highlightKeyValue(_ ns: NSString, isYAML: Bool, in result: NSMutableAttributedString, palette: ReviewSyntaxPalette) {
        let length = ns.length
        var offset = 0
        while offset < length {
            let lineRange = ns.lineRange(for: NSRange(location: offset, length: 0))
            var p = lineRange.location
            let lineEnd = NSMaxRange(lineRange)
            while p < lineEnd && (ns.character(at: p) == 0x20 || ns.character(at: p) == 0x09) { p += 1 }
            if p < lineEnd {
                let first = ns.character(at: p)
                if first == 0x23 || (!isYAML && first == 0x3B) {
                    result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: p, length: lineEnd - p))
                } else if !isYAML && first == 0x5B /* [section] */ {
                    result.addAttribute(.foregroundColor, value: palette.declaration, range: NSRange(location: p, length: lineEnd - p))
                } else {
                    if isYAML && first == 0x2D && p + 1 < lineEnd && ns.character(at: p + 1) == 0x20 { p += 2 }
                    let sep: unichar = isYAML ? 0x3A /* : */ : 0x3D /* = */
                    var q = p
                    while q < lineEnd && ns.character(at: q) != sep && ns.character(at: q) != 0x0A { q += 1 }
                    if q < lineEnd && ns.character(at: q) == sep && q > p {
                        result.addAttribute(.foregroundColor, value: palette.property, range: NSRange(location: p, length: q - p))
                        highlightKeyValueRHS(ns, from: q + 1, to: lineEnd, in: result, palette: palette)
                    } else {
                        highlightKeyValueRHS(ns, from: p, to: lineEnd, in: result, palette: palette)
                    }
                }
            }
            offset = lineEnd
        }
    }

    private static func highlightKeyValueRHS(_ ns: NSString, from start: Int, to end: Int,
                                             in result: NSMutableAttributedString, palette: ReviewSyntaxPalette) {
        var i = start
        while i < end {
            let c = ns.character(at: i)
            if c == 0x23 /* # */ {
                result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                return
            }
            if c == 0x22 || c == 0x27 {
                let sEnd = min(end, scanQuotedString(ns, quote: c, multiline: false, from: i + 1))
                result.addAttribute(.foregroundColor, value: palette.string, range: NSRange(location: i, length: sEnd - i))
                i = sEnd
            } else if isDigit(c) && (i == start || !isIdentifierPart(ns.character(at: i - 1))) {
                let nEnd = min(end, scanNumber(ns, from: i))
                result.addAttribute(.foregroundColor, value: palette.number, range: NSRange(location: i, length: nEnd - i))
                i = nEnd
            } else if isIdentifierStart(c) {
                var wEnd = i + 1
                while wEnd < end && isIdentifierPart(ns.character(at: wEnd)) { wEnd += 1 }
                let w = ns.substring(with: NSRange(location: i, length: wEnd - i)).lowercased()
                if ["true", "false", "null", "yes", "no"].contains(w) {
                    result.addAttribute(.foregroundColor, value: palette.keyword, range: NSRange(location: i, length: wEnd - i))
                }
                i = wEnd
            } else {
                i += 1
            }
        }
    }

    private static func highlightMarkdown(_ ns: NSString, in result: NSMutableAttributedString, palette: ReviewSyntaxPalette) {
        let length = ns.length
        var offset = 0
        var inFence = false
        while offset < length {
            let lineRange = ns.lineRange(for: NSRange(location: offset, length: 0))
            let line = ns.substring(with: lineRange)
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("```") || trimmed.hasPrefix("~~~") {
                inFence.toggle()
                result.addAttribute(.foregroundColor, value: palette.comment, range: lineRange)
            } else if inFence {
                result.addAttribute(.foregroundColor, value: palette.string, range: lineRange)
            } else if trimmed.hasPrefix("#") {
                result.addAttribute(.foregroundColor, value: palette.declaration, range: lineRange)
            } else if trimmed.hasPrefix(">") {
                result.addAttribute(.foregroundColor, value: palette.comment, range: lineRange)
            } else if trimmed.hasPrefix("- ") || trimmed.hasPrefix("* ") || trimmed.hasPrefix("+ ") {
                let marker = ns.range(of: String(trimmed.prefix(1)), options: [], range: lineRange)
                if marker.location != NSNotFound {
                    result.addAttribute(.foregroundColor, value: palette.keyword, range: marker)
                }
            }
            offset = NSMaxRange(lineRange)
        }
    }

    private static func highlightLaTeX(_ ns: NSString, in result: NSMutableAttributedString, palette: ReviewSyntaxPalette) {
        let length = ns.length
        var i = 0
        while i < length {
            let c = ns.character(at: i)
            if c == 0x25 /* % */ && (i == 0 || ns.character(at: i - 1) != 0x5C) {
                let end = scanToEndOfLine(ns, from: i + 1)
                result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                i = end
            } else if c == 0x5C /* \command */ {
                var end = i + 1
                while end < length && isASCIIAlpha(ns.character(at: end)) { end += 1 }
                if end == i + 1 && end < length { end += 1 }
                result.addAttribute(.foregroundColor, value: palette.keyword, range: NSRange(location: i, length: end - i))
                i = end
            } else if c == 0x24 /* $ */ {
                result.addAttribute(.foregroundColor, value: palette.string, range: NSRange(location: i, length: 1))
                i += 1
            } else {
                i += 1
            }
        }
    }

    private static func highlightCSS(_ ns: NSString, in result: NSMutableAttributedString, palette: ReviewSyntaxPalette) {
        let length = ns.length
        var i = 0
        while i < length {
            let c = ns.character(at: i)
            if c == 0x2F && i + 1 < length && ns.character(at: i + 1) == 0x2A {
                let end = scanBlockComment(ns, from: i + 2)
                result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                i = end
            } else if c == 0x2F && i + 1 < length && ns.character(at: i + 1) == 0x2F {
                let end = scanToEndOfLine(ns, from: i + 2)
                result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: i, length: end - i))
                i = end
            } else if c == 0x22 || c == 0x27 {
                let end = scanQuotedString(ns, quote: c, multiline: false, from: i + 1)
                result.addAttribute(.foregroundColor, value: palette.string, range: NSRange(location: i, length: end - i))
                i = end
            } else if c == 0x40 /* @media */ {
                var end = i + 1
                while end < length && (isIdentifierPart(ns.character(at: end)) || ns.character(at: end) == 0x2D) { end += 1 }
                result.addAttribute(.foregroundColor, value: palette.keyword, range: NSRange(location: i, length: end - i))
                i = end
            } else if c == 0x23 /* #hex or #id */ {
                var end = i + 1
                while end < length && (isIdentifierPart(ns.character(at: end)) || ns.character(at: end) == 0x2D) { end += 1 }
                result.addAttribute(.foregroundColor, value: palette.number, range: NSRange(location: i, length: end - i))
                i = end
            } else if isDigit(c) && (i == 0 || !isIdentifierPart(ns.character(at: i - 1))) {
                var end = scanNumber(ns, from: i)
                while end < length && (isASCIIAlpha(ns.character(at: end)) || ns.character(at: end) == 0x25) { end += 1 }
                result.addAttribute(.foregroundColor, value: palette.number, range: NSRange(location: i, length: end - i))
                i = end
            } else if isIdentifierStart(c) || c == 0x2D {
                var end = i + 1
                while end < length && (isIdentifierPart(ns.character(at: end)) || ns.character(at: end) == 0x2D) { end += 1 }
                var probe = end
                while probe < length && ns.character(at: probe) == 0x20 { probe += 1 }
                if probe < length && ns.character(at: probe) == 0x3A /* : */ {
                    result.addAttribute(.foregroundColor, value: palette.property, range: NSRange(location: i, length: end - i))
                }
                i = end
            } else {
                i += 1
            }
        }
    }

    private static func highlightMakefile(_ ns: NSString, in result: NSMutableAttributedString, palette: ReviewSyntaxPalette) {
        let length = ns.length
        var offset = 0
        while offset < length {
            let lineRange = ns.lineRange(for: NSRange(location: offset, length: 0))
            let lineEnd = NSMaxRange(lineRange)
            var p = lineRange.location
            while p < lineEnd && (ns.character(at: p) == 0x20 || ns.character(at: p) == 0x09) { p += 1 }
            if p < lineEnd && ns.character(at: p) == 0x23 {
                result.addAttribute(.foregroundColor, value: palette.comment, range: NSRange(location: p, length: lineEnd - p))
            } else if lineRange.location < lineEnd && ns.character(at: lineRange.location) != 0x09 {
                var q = lineRange.location
                while q < lineEnd && ns.character(at: q) != 0x3A && ns.character(at: q) != 0x3D && ns.character(at: q) != 0x0A { q += 1 }
                if q < lineEnd && (ns.character(at: q) == 0x3A || ns.character(at: q) == 0x3D) && q > lineRange.location {
                    let color = ns.character(at: q) == 0x3A ? palette.declaration : palette.property
                    result.addAttribute(.foregroundColor, value: color, range: NSRange(location: lineRange.location, length: q - lineRange.location))
                }
            }
            offset = lineEnd
        }
    }

    // MARK: - Character & token scanners

    private static func scanToEndOfLine(_ ns: NSString, from start: Int) -> Int {
        var i = start
        let length = ns.length
        while i < length && ns.character(at: i) != 0x0A { i += 1 }
        return i
    }

    private static func scanBlockComment(_ ns: NSString, from start: Int) -> Int {
        var i = start
        let length = ns.length
        while i + 1 < length {
            if ns.character(at: i) == 0x2A && ns.character(at: i + 1) == 0x2F { return i + 2 }
            i += 1
        }
        return length
    }

    private static func scanQuotedString(_ ns: NSString, quote: unichar, multiline: Bool, from start: Int) -> Int {
        var i = start
        let length = ns.length
        while i < length {
            let c = ns.character(at: i)
            if c == 0x5C /* \ */ { i = min(length, i + 2); continue }
            if c == quote { return i + 1 }
            if !multiline && c == 0x0A { return i }
            i += 1
        }
        return length
    }

    private static func scanTripleQuotedString(_ ns: NSString, quote: unichar, from start: Int) -> Int {
        var i = start
        let length = ns.length
        while i < length {
            let c = ns.character(at: i)
            if c == 0x5C { i = min(length, i + 2); continue }
            if c == quote && i + 2 < length && ns.character(at: i + 1) == quote && ns.character(at: i + 2) == quote {
                return i + 3
            }
            i += 1
        }
        return length
    }

    private static func scanNumber(_ ns: NSString, from start: Int) -> Int {
        var i = start
        let length = ns.length
        if i + 1 < length && ns.character(at: i) == 0x30 {
            let next = ns.character(at: i + 1)
            if next == 0x78 || next == 0x58 || next == 0x62 || next == 0x42 || next == 0x6F || next == 0x4F {
                i += 2
                while i < length && (isHexDigit(ns.character(at: i)) || ns.character(at: i) == 0x5F) { i += 1 }
                return i
            }
        }
        var seenDot = false
        while i < length {
            let c = ns.character(at: i)
            if isDigit(c) || c == 0x5F {
                i += 1
            } else if c == 0x2E && !seenDot && i + 1 < length && isDigit(ns.character(at: i + 1)) {
                seenDot = true
                i += 1
            } else if (c == 0x65 || c == 0x45) && i + 1 < length {
                i += 1
                if i < length && (ns.character(at: i) == 0x2B || ns.character(at: i) == 0x2D) { i += 1 }
            } else {
                break
            }
        }
        return i
    }

    private static func isDigit(_ c: unichar) -> Bool { c >= 0x30 && c <= 0x39 }
    private static func isHexDigit(_ c: unichar) -> Bool {
        isDigit(c) || (c >= 0x41 && c <= 0x46) || (c >= 0x61 && c <= 0x66)
    }
    private static func isUpperASCII(_ c: unichar) -> Bool { c >= 0x41 && c <= 0x5A }
    private static func isASCIIAlpha(_ c: unichar) -> Bool { (c >= 0x41 && c <= 0x5A) || (c >= 0x61 && c <= 0x7A) }
    private static func isIdentifierStart(_ c: unichar) -> Bool { isASCIIAlpha(c) || c == 0x5F }
    private static func isIdentifierPart(_ c: unichar) -> Bool { isIdentifierStart(c) || isDigit(c) }

    // MARK: - Language specifications

    private static func spec(for language: String) -> Spec {
        switch language {
        case "swift":
            return Spec(
                keywords: ["actor", "as", "associatedtype", "async", "await", "break", "case", "catch", "class",
                           "continue", "default", "defer", "deinit", "do", "else", "enum", "extension", "fallthrough",
                           "fileprivate", "final", "for", "func", "guard", "if", "import", "in", "indirect", "init",
                           "inout", "internal", "is", "let", "mutating", "nonisolated", "open", "operator", "override",
                           "private", "protocol", "public", "repeat", "rethrows", "return", "self", "Self", "some",
                           "static", "struct", "subscript", "super", "switch", "throw", "throws", "try", "typealias",
                           "var", "weak", "where", "while", "any", "isolated", "consuming", "borrowing"],
                declKeywords: ["func", "struct", "class", "enum", "protocol", "actor", "typealias"],
                literals: ["true", "false", "nil"],
                comments: .cStyle, caseInsensitive: false, supportsSingleQuotedStrings: false,
                supportsBackticks: false, supportsTripleQuotes: true, supportsPreprocessor: true)
        case "python":
            return Spec(
                keywords: ["and", "as", "assert", "async", "await", "break", "case", "class", "continue", "def", "del",
                           "elif", "else", "except", "finally", "for", "from", "global", "if", "import", "in", "is",
                           "lambda", "match", "nonlocal", "not", "or", "pass", "raise", "return", "try", "while",
                           "with", "yield"],
                declKeywords: ["def", "class"],
                literals: ["True", "False", "None"],
                comments: .hash, caseInsensitive: false, supportsSingleQuotedStrings: true,
                supportsBackticks: false, supportsTripleQuotes: true, supportsPreprocessor: false)
        case "kotlin":
            return Spec(
                keywords: ["abstract", "actual", "annotation", "as", "break", "by", "catch", "class", "companion",
                           "const", "constructor", "continue", "data", "do", "else", "enum", "expect", "final",
                           "finally", "for", "fun", "if", "import", "in", "init", "inline", "interface", "internal",
                           "is", "lateinit", "object", "open", "operator", "out", "override", "package", "private",
                           "protected", "public", "reified", "return", "sealed", "super", "suspend", "this", "throw",
                           "try", "typealias", "val", "var", "vararg", "when", "where", "while"],
                declKeywords: ["fun", "class", "interface", "object", "typealias"],
                literals: ["true", "false", "null"],
                comments: .cStyle, caseInsensitive: false, supportsSingleQuotedStrings: true,
                supportsBackticks: false, supportsTripleQuotes: true, supportsPreprocessor: false)
        case "javascript", "typescript":
            return Spec(
                keywords: ["as", "async", "await", "break", "case", "catch", "class", "const", "continue", "debugger",
                           "declare", "default", "delete", "do", "else", "enum", "export", "extends", "finally", "for",
                           "from", "function", "get", "if", "implements", "import", "in", "infer", "instanceof",
                           "interface", "is", "keyof", "let", "module", "namespace", "new", "of", "override",
                           "private", "protected", "public", "readonly", "return", "satisfies", "set", "static",
                           "super", "switch", "this", "throw", "try", "type", "typeof", "var", "void", "while",
                           "with", "yield"],
                declKeywords: ["function", "class", "interface", "type", "enum"],
                literals: ["true", "false", "null", "undefined", "NaN", "Infinity"],
                comments: .cStyle, caseInsensitive: false, supportsSingleQuotedStrings: true,
                supportsBackticks: true, supportsTripleQuotes: false, supportsPreprocessor: false)
        case "rust":
            return Spec(
                keywords: ["as", "async", "await", "break", "const", "continue", "crate", "dyn", "else", "enum",
                           "extern", "fn", "for", "if", "impl", "in", "let", "loop", "match", "mod", "move", "mut",
                           "pub", "ref", "return", "self", "Self", "static", "struct", "super", "trait", "type",
                           "unsafe", "use", "where", "while"],
                declKeywords: ["fn", "struct", "enum", "trait", "type", "mod"],
                literals: ["true", "false"],
                comments: .cStyle, caseInsensitive: false, supportsSingleQuotedStrings: false,
                supportsBackticks: false, supportsTripleQuotes: false, supportsPreprocessor: true)
        case "go":
            return Spec(
                keywords: ["break", "case", "chan", "const", "continue", "default", "defer", "else", "fallthrough",
                           "for", "func", "go", "goto", "if", "import", "interface", "map", "package", "range",
                           "return", "select", "struct", "switch", "type", "var"],
                declKeywords: ["func", "type"],
                literals: ["true", "false", "nil", "iota"],
                comments: .cStyle, caseInsensitive: false, supportsSingleQuotedStrings: true,
                supportsBackticks: true, supportsTripleQuotes: false, supportsPreprocessor: false)
        case "java":
            return Spec(
                keywords: ["abstract", "assert", "boolean", "break", "byte", "case", "catch", "char", "class",
                           "continue", "default", "do", "double", "else", "enum", "extends", "final", "finally",
                           "float", "for", "if", "implements", "import", "instanceof", "int", "interface", "long",
                           "native", "new", "package", "private", "protected", "public", "record", "return", "sealed",
                           "short", "static", "super", "switch", "synchronized", "this", "throw", "throws", "try",
                           "var", "void", "volatile", "while", "yield"],
                declKeywords: ["class", "interface", "enum", "record"],
                literals: ["true", "false", "null"],
                comments: .cStyle, caseInsensitive: false, supportsSingleQuotedStrings: true,
                supportsBackticks: false, supportsTripleQuotes: true, supportsPreprocessor: false)
        case "c", "cpp", "objectivec":
            return Spec(
                keywords: ["auto", "bool", "break", "case", "catch", "char", "class", "const", "constexpr", "continue",
                           "default", "delete", "do", "double", "else", "enum", "explicit", "extern", "float", "for",
                           "friend", "goto", "if", "inline", "int", "long", "mutable", "namespace", "new", "noexcept",
                           "operator", "override", "private", "protected", "public", "register", "return", "short",
                           "signed", "sizeof", "static", "struct", "switch", "template", "this", "throw", "try",
                           "typedef", "typename", "union", "unsigned", "using", "virtual", "void", "volatile", "while",
                           "id", "instancetype", "BOOL", "nonatomic", "strong", "weak", "copy", "readonly"],
                declKeywords: ["class", "struct", "enum", "namespace"],
                literals: ["true", "false", "nullptr", "NULL", "nil", "YES", "NO"],
                comments: .cStyle, caseInsensitive: false, supportsSingleQuotedStrings: true,
                supportsBackticks: false, supportsTripleQuotes: false, supportsPreprocessor: true)
        case "bash":
            return Spec(
                keywords: ["case", "do", "done", "elif", "else", "esac", "export", "fi", "for", "function", "if", "in",
                           "local", "readonly", "return", "select", "set", "shift", "source", "then", "trap", "typeset",
                           "unset", "until", "while"],
                declKeywords: ["function"],
                literals: ["true", "false"],
                comments: .hash, caseInsensitive: false, supportsSingleQuotedStrings: true,
                supportsBackticks: true, supportsTripleQuotes: false, supportsPreprocessor: false)
        case "ruby":
            return Spec(
                keywords: ["alias", "and", "begin", "break", "case", "class", "def", "defined?", "do", "else", "elsif",
                           "end", "ensure", "for", "if", "in", "module", "next", "not", "or", "redo", "rescue", "retry",
                           "return", "self", "super", "then", "undef", "unless", "until", "when", "while", "yield"],
                declKeywords: ["def", "class", "module"],
                literals: ["true", "false", "nil"],
                comments: .hash, caseInsensitive: false, supportsSingleQuotedStrings: true,
                supportsBackticks: true, supportsTripleQuotes: false, supportsPreprocessor: false)
        case "sql":
            return Spec(
                keywords: ["add", "all", "alter", "and", "as", "asc", "begin", "between", "by", "case", "check",
                           "coalesce", "column", "commit", "constraint", "create", "default", "delete", "desc",
                           "distinct", "drop", "else", "end", "exists", "foreign", "from", "group", "having", "if",
                           "in", "index", "inner", "insert", "into", "is", "join", "key", "left", "like", "limit",
                           "not", "offset", "on", "or", "order", "outer", "pragma", "primary", "references", "replace",
                           "returning", "right", "rollback", "select", "set", "table", "then", "trigger", "union",
                           "unique", "update", "using", "values", "view", "when", "where", "with"],
                declKeywords: ["table", "index", "view", "trigger"],
                literals: ["true", "false", "null"],
                comments: .sqlDash, caseInsensitive: true, supportsSingleQuotedStrings: true,
                supportsBackticks: true, supportsTripleQuotes: false, supportsPreprocessor: false)
        case "r":
            return Spec(
                keywords: ["break", "else", "for", "function", "if", "in", "next", "repeat", "return", "while"],
                declKeywords: [],
                literals: ["TRUE", "FALSE", "NULL", "NA", "NaN", "Inf"],
                comments: .hash, caseInsensitive: false, supportsSingleQuotedStrings: true,
                supportsBackticks: true, supportsTripleQuotes: false, supportsPreprocessor: false)
        case "dockerfile":
            return Spec(
                keywords: ["add", "arg", "cmd", "copy", "entrypoint", "env", "expose", "from", "healthcheck", "label",
                           "maintainer", "onbuild", "run", "shell", "stopsignal", "user", "volume", "workdir", "as"],
                declKeywords: [],
                literals: [],
                comments: .hash, caseInsensitive: true, supportsSingleQuotedStrings: true,
                supportsBackticks: false, supportsTripleQuotes: false, supportsPreprocessor: false)
        default:
            return Spec(keywords: [], declKeywords: [], literals: [], comments: .none, caseInsensitive: false,
                        supportsSingleQuotedStrings: true, supportsBackticks: false, supportsTripleQuotes: false,
                        supportsPreprocessor: false)
        }
    }
}

enum ReviewDiffSyntax {
    struct Line {
        let range: NSRange
        let source: String
        let kind: Character?
    }

    static func lines(_ patch: String) -> [Line] {
        let text = patch as NSString
        let header = try! NSRegularExpression(pattern: #"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@"#)
        var result: [Line] = [], offset = 0, old = 0, new = 0
        while offset < text.length {
            let range = text.lineRange(for: NSRange(location: offset, length: 0))
            let line = text.substring(with: range)
            var kind: Character?
            if let match = header.firstMatch(in: line, range: NSRange(location: 0, length: (line as NSString).length)) {
                func count(_ index: Int) -> Int {
                    let capture = match.range(at: index)
                    return capture.location == NSNotFound ? 1 : Int((line as NSString).substring(with: capture)) ?? 0
                }
                old = count(1); new = count(2)
            } else if old > 0 || new > 0 {
                switch line.first {
                case " " where old > 0 && new > 0: kind = " "; old -= 1; new -= 1
                case "-" where old > 0: kind = "-"; old -= 1
                case "+" where new > 0: kind = "+"; new -= 1
                default: break
                }
            }
            result.append(Line(range: range, source: kind == nil ? "" : String(line.dropFirst()), kind: kind))
            offset = NSMaxRange(range)
        }
        return result
    }
}
