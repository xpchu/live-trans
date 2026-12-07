import Foundation

/// One row of the floating subtitles: what was said, and its translation.
public struct SubtitleRow: Equatable, Sendable {
    public var source: String
    public var translation: String

    public init(source: String, translation: String) {
        self.source = source
        self.translation = translation
    }
}

/// Short sentences share a line up to this many columns, where a CJK character takes two.
public let shortLineColumns = 40

/// Whether a character takes two columns, as Chinese, Japanese and Korean ones do.
private func isWide(_ scalar: Unicode.Scalar) -> Bool {
    switch scalar.value {
    case 0x1100...0x115F, 0x2E80...0x303E, 0x3041...0x33FF, 0x3400...0x4DBF, 0x4E00...0x9FFF,
         0xA000...0xA4CF, 0xAC00...0xD7A3, 0xF900...0xFAFF, 0xFE30...0xFE4F, 0xFF00...0xFF60,
         0xFFE0...0xFFE6, 0x20000...0x3FFFD:
        return true
    default:
        return false
    }
}

func columns(_ text: String) -> Int {
    text.unicodeScalars.reduce(0) { $0 + (isWide($1) ? 2 : 1) }
}

private func fits(_ first: String, _ second: String, _ limit: Int) -> Bool {
    columns(first) + 1 + columns(second) <= limit
}

/// Chinese and Japanese run on without a space; other languages need one.
private func joined(_ first: String, _ second: String) -> String {
    guard let last = first.unicodeScalars.last else { return second }
    return first + (isWide(last) ? "" : " ") + second
}

private func mergedLines(_ text: String, _ limit: Int) -> String {
    var lines: [String] = []
    for line in text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init) {
        if let previous = lines.last, fits(previous, line, limit) {
            lines[lines.count - 1] = joined(previous, line)
        } else {
            lines.append(line)
        }
    }
    return lines.joined(separator: "\n")
}

/// Puts short neighbouring sentences on one line, as long as what is on screen still fits. While
/// translating, a sentence waits for its translation before it joins another, so that the lines
/// do not jump around when it arrives.
public func mergeShortRows(_ rows: [SubtitleRow], limit: Int, translating: Bool, showSource: Bool) -> [SubtitleRow] {
    var merged: [SubtitleRow] = []
    for row in rows {
        let translation = mergedLines(row.translation, limit)
        if let last = merged.last {
            let sourcesFit = !showSource || fits(last.source, row.source, limit)
            let translationsFit: Bool
            if translating, !last.translation.isEmpty, !translation.isEmpty {
                let lastLine = last.translation.split(separator: "\n").last.map(String.init) ?? ""
                let firstLine = translation.split(separator: "\n").first.map(String.init) ?? ""
                translationsFit = fits(lastLine, firstLine, limit)
            } else {
                translationsFit = !translating
            }
            if sourcesFit && translationsFit {
                let text = "\(last.translation)\n\(translation)".trimmingCharacters(in: .whitespacesAndNewlines)
                merged[merged.count - 1] = SubtitleRow(source: joined(last.source, row.source), translation: mergedLines(text, limit))
                continue
            }
        }
        merged.append(SubtitleRow(source: row.source, translation: translation))
    }
    return merged
}
