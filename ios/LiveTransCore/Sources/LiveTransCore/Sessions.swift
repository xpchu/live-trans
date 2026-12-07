import Foundation

public struct Subtitle: Identifiable, Equatable, Codable, Sendable {
    public let id: UUID
    public var source: String
    public var translation: String
    public var translating: Bool

    public init(id: UUID = UUID(), source: String, translation: String = "", translating: Bool = false) {
        self.id = id
        self.source = source
        self.translation = translation
        self.translating = translating
    }
}

/// One conversation: its subtitles, which are also the context for translating what comes next.
public struct Session: Identifiable, Equatable, Codable, Sendable {
    public let id: UUID
    public let createdAt: Date
    public var updatedAt: Date
    public var customTitle: String?
    public var subtitles: [Subtitle]

    public init(id: UUID = UUID(), createdAt: Date = Date()) {
        self.id = id
        self.createdAt = createdAt
        self.updatedAt = createdAt
        self.subtitles = []
    }

    static let titleLength = 24

    /// The name given to it, or else how it begins. Nil until there is anything to show.
    public var title: String? {
        if let customTitle, !customTitle.isEmpty { return customTitle }
        guard let first = subtitles.first else { return nil }
        let text = first.translation.isEmpty ? first.source : first.translation
        let line = text.split(whereSeparator: \.isNewline).first.map(String.init) ?? ""
        return line.count > Self.titleLength ? String(line.prefix(Self.titleLength)) + "…" : line
    }

    public var allText: String {
        subtitles.map { $0.translation.isEmpty ? $0.source : "\($0.source)\n\($0.translation)" }
            .joined(separator: "\n\n")
    }

    /// Earlier subtitles as translation context. Merged sentences share one translation, kept on
    /// the last of them, so sources add up until a row has a translation.
    public var contextHistory: [HistoryItem] {
        var items: [HistoryItem] = []
        var sources: [String] = []
        for subtitle in subtitles {
            sources.append(subtitle.source)
            guard !subtitle.translation.isEmpty, !subtitle.translating, subtitle.translation != untranslatedMark else {
                if subtitle.translation == untranslatedMark { sources = [] }
                continue
            }
            items.append(HistoryItem(source: sources.joined(separator: " "), translation: subtitle.translation))
            sources = []
        }
        return Array(items.suffix(maxHistorySegments - 1))
    }
}

/// Shown when translating failed, in whichever language. Never context for later translations.
public var untranslatedMark = "[not translated]"

/// One file per session, so saving a long list of sessions never rewrites all of them.
public struct SessionStore: Sendable {
    private let directory: URL

    public init(directory: URL) {
        self.directory = directory
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    private func file(_ id: UUID) -> URL { directory.appendingPathComponent("\(id.uuidString).json") }

    /// Newest first. A file that can't be read is left alone rather than deleted. Translations
    /// that were on their way when the app last ended are never coming.
    public func load() -> [Session] {
        let files = (try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)) ?? []
        let sessions = files.filter { $0.pathExtension == "json" }.compactMap { url -> Session? in
            guard let data = try? Data(contentsOf: url), var session = try? JSONDecoder().decode(Session.self, from: data) else {
                return nil
            }
            for index in session.subtitles.indices { session.subtitles[index].translating = false }
            return session
        }
        return sessions.sorted { $0.updatedAt > $1.updatedAt }
    }

    public func save(_ session: Session) throws {
        try JSONEncoder().encode(session).write(to: file(session.id), options: .atomic)
    }

    public func delete(_ id: UUID) {
        try? FileManager.default.removeItem(at: file(id))
    }
}

/// Core ML compiles models into this cache again for every new build of the app and never removes
/// the old copies, which would otherwise take more space with each update.
public enum CompiledModelCache {
    static let folderName = "com.apple.e5rt.e5bundlecache"
    static let buildKey = "compiledModelCacheBuild"

    /// Call before loading any model. Returns whether old copies were removed.
    @discardableResult
    public static func clearIfBuildChanged(cachesDirectory: URL, bundleIdentifier: String, build: String,
                                           defaults: UserDefaults = .standard) -> Bool {
        guard defaults.string(forKey: buildKey) != build else { return false }
        defaults.set(build, forKey: buildKey)
        let folder = cachesDirectory.appendingPathComponent(bundleIdentifier).appendingPathComponent(folderName)
        return (try? FileManager.default.removeItem(at: folder)) != nil
    }
}
