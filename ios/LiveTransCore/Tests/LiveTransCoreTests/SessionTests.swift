import Foundation
import Testing
@testable import LiveTransCore

private func session(_ rows: [(String, String)]) -> Session {
    var session = Session()
    session.subtitles = rows.map { Subtitle(source: $0.0, translation: $0.1) }
    return session
}

@Test func theTitleComesFromTheFirstSubtitle() {
    #expect(Session().title == nil)
    #expect(session([("Hello", "你好")]).title == "你好")
    #expect(session([("Hello", "")]).title == "Hello")
    #expect(session([("x", "第一行\n第二行")]).title == "第一行")
    #expect(session([("x", String(repeating: "长", count: 30))]).title == String(repeating: "长", count: 24) + "…")
    var named = session([("Hello", "你好")])
    named.customTitle = "周会"
    #expect(named.title == "周会")
    named.customTitle = ""
    #expect(named.title == "你好")
}

@Test func contextAddsUpMergedSentencesAndSkipsUnfinishedOnes() {
    var s = session([("one", ""), ("two", "一二"), ("three", "三"), ("bad", untranslatedMark), ("four", "四"), ("five", "")])
    s.subtitles.append(Subtitle(source: "waiting", translation: "临时", translating: true))
    #expect(s.contextHistory == [
        HistoryItem(source: "one two", translation: "一二"),
        HistoryItem(source: "three", translation: "三"),
        HistoryItem(source: "four", translation: "四"),
    ])
}

@Test func contextIsLimited() {
    let s = session((0..<80).map { ("s\($0)", "t\($0)") })
    #expect(s.contextHistory.count == maxHistorySegments - 1)
    #expect(s.contextHistory.last == HistoryItem(source: "s79", translation: "t79"))
}

@Test func sessionsAreSavedLoadedNewestFirstAndDeleted() throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: directory) }
    let store = SessionStore(directory: directory)
    var old = session([("a", "A")])
    old.updatedAt = Date(timeIntervalSince1970: 100)
    var new = session([("b", "B")])
    new.subtitles[0].translating = true
    new.updatedAt = Date(timeIntervalSince1970: 200)
    try store.save(old)
    try store.save(new)
    try Data("not json".utf8).write(to: directory.appendingPathComponent("broken.json"))
    let loaded = store.load()
    #expect(loaded.map(\.id) == [new.id, old.id])
    #expect(loaded[0].subtitles[0].translating == false)
    store.delete(new.id)
    #expect(store.load().map(\.id) == [old.id])
    #expect(FileManager.default.fileExists(atPath: directory.appendingPathComponent("broken.json").path))
}

@Test func compiledModelsAreClearedOnlyWhenTheBuildChanges() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let defaults = try #require(UserDefaults(suiteName: UUID().uuidString))
    let folder = root.appendingPathComponent("app.id/com.apple.e5rt.e5bundlecache")
    let other = root.appendingPathComponent("qwen3-speech/model.bin")
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    try FileManager.default.createDirectory(at: other.deletingLastPathComponent(), withIntermediateDirectories: true)
    try Data("x".utf8).write(to: other)
    func clear(_ build: String) -> Bool {
        CompiledModelCache.clearIfBuildChanged(cachesDirectory: root, bundleIdentifier: "app.id", build: build, defaults: defaults)
    }
    #expect(clear("1"))
    #expect(!FileManager.default.fileExists(atPath: folder.path))
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    #expect(!clear("1"))  // same build keeps its compiled models
    #expect(FileManager.default.fileExists(atPath: folder.path))
    #expect(clear("2"))
    #expect(!FileManager.default.fileExists(atPath: folder.path))
    #expect(FileManager.default.fileExists(atPath: other.path))  // the model itself stays
}
