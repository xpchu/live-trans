import Testing
@testable import LiveTransCore

private func rows(_ pairs: (String, String)...) -> [SubtitleRow] {
    pairs.map { SubtitleRow(source: $0.0, translation: $0.1) }
}

@Test func wideCharactersTakeTwoColumns() {
    #expect(columns("abc") == 3)
    #expect(columns("你好") == 4)
    #expect(columns("こんにちは") == 10)
}

@Test func shortTranslatedRowsShareALine() {
    let merged = mergeShortRows(rows(("Hi.", "你好。"), ("Thanks.", "谢谢。")), limit: 40, translating: true, showSource: true)
    #expect(merged == rows(("Hi. Thanks.", "你好。谢谢。")))
}

@Test func aRowWaitsForItsTranslationBeforeJoining() {
    let merged = mergeShortRows(rows(("Hi.", "你好。"), ("Thanks.", "")), limit: 40, translating: true, showSource: true)
    #expect(merged.count == 2)
}

@Test func longRowsStayApart() {
    let long = String(repeating: "word ", count: 8)
    let merged = mergeShortRows(rows((long, "甲"), (long, "乙")), limit: 40, translating: true, showSource: true)
    #expect(merged.count == 2)
    // Without the source on screen, only the translations need to fit.
    #expect(mergeShortRows(rows((long, "甲"), (long, "乙")), limit: 40, translating: true, showSource: false).count == 1)
}

@Test func withoutTranslationSourcesJoinWithSpaces() {
    let merged = mergeShortRows(rows(("One.", ""), ("Two.", "")), limit: 40, translating: false, showSource: true)
    #expect(merged == rows(("One. Two.", "")))
}
