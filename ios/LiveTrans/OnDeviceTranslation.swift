import Foundation
import LiveTransCore
import NaturalLanguage
import Translation

/// The phone's own translation, the one the Translate app uses: offline, free, and with the
/// languages managed by the system. It translates each sentence alone, without earlier subtitles.
enum OnDeviceLanguages {
    /// The language behind each name in the settings.
    static func language(named name: String) -> Locale.Language? {
        switch name {
        case "English": return Locale.Language(identifier: "en")
        case "Chinese", "Simplified Chinese": return Locale.Language(identifier: "zh-Hans")
        case "Traditional Chinese": return Locale.Language(identifier: "zh-Hant")
        case "Japanese": return Locale.Language(identifier: "ja")
        case "Korean": return Locale.Language(identifier: "ko")
        case "French": return Locale.Language(identifier: "fr")
        case "German": return Locale.Language(identifier: "de")
        case "Spanish": return Locale.Language(identifier: "es")
        default: return nil
        }
    }

    private static let detectable: [NLLanguage: String] = [
        .english: "en", .simplifiedChinese: "zh-Hans", .traditionalChinese: "zh-Hans", .japanese: "ja",
        .korean: "ko", .french: "fr", .german: "de", .spanish: "es",
    ]

    /// The language of a piece of speech, when the settings leave it to the recognizer.
    static func detect(_ text: String) -> Locale.Language? {
        let recognizer = NLLanguageRecognizer()
        recognizer.languageConstraints = Array(detectable.keys)
        recognizer.processString(text)
        return recognizer.dominantLanguage.flatMap { detectable[$0] }.map(Locale.Language.init(identifier:))
    }

    /// The pair to download in the settings. With the speech language left automatic, English,
    /// or Chinese when translating into English.
    static func pairToDownload(source: String, target: String) -> (Locale.Language, Locale.Language)? {
        guard let target = language(named: target) else { return nil }
        let fallback = target.languageCode == .english ? "Chinese" : "English"
        guard let source = language(named: source.isEmpty ? fallback : source) else { return nil }
        return (source, target)
    }

    static func describe(_ source: Locale.Language, _ target: Locale.Language) -> String {
        let locale = Locale.current
        func name(_ language: Locale.Language) -> String {
            locale.localizedString(forIdentifier: language.minimalIdentifier) ?? language.minimalIdentifier
        }
        return "\(name(source)) → \(name(target))"
    }

    static func sameLanguage(_ a: Locale.Language, _ b: Locale.Language) -> Bool {
        a.languageCode == b.languageCode && (a.languageCode != .chinese || a.script == b.script)
    }
}

@available(iOS 26, *)
final class OnDeviceTranslation: TranslationService, @unchecked Sendable {
    private let source: Locale.Language?
    private let target: Locale.Language?
    private let sessions = Sessions()

    init(source: String, target: String) {
        self.source = source.isEmpty ? nil : OnDeviceLanguages.language(named: source)
        self.target = OnDeviceLanguages.language(named: target)
    }

    func translate(system: String, text: String, history: [HistoryItem], final: Bool) async throws -> String {
        guard let target else { throw LiveTransCore.TranslationError.rejected(text) }
        guard let source = source ?? OnDeviceLanguages.detect(text) else { return text }
        if OnDeviceLanguages.sameLanguage(source, target) { return text }
        do {
            return try await sessions.translate(text, from: source, to: target)
        } catch Translation.TranslationError.notInstalled {
            throw LiveTransCore.TranslationError.missingLanguages(OnDeviceLanguages.describe(source, target))
        } catch Translation.TranslationError.unsupportedLanguagePairing {
            throw LiveTransCore.TranslationError.rejected(
                tr("不支持 \(OnDeviceLanguages.describe(source, target))", "\(OnDeviceLanguages.describe(source, target)) is not supported"))
        } catch Translation.TranslationError.nothingToTranslate {
            return ""
        } catch Translation.TranslationError.unableToIdentifyLanguage {
            return text
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            throw LiveTransCore.TranslationError.service(error.localizedDescription)
        }
    }

    func listModels() async throws -> [ModelInfo] { [] }

    /// One session per pair of languages, made once and kept.
    private actor Sessions {
        private var made: [String: TranslationSession] = [:]

        func translate(_ text: String, from source: Locale.Language, to target: Locale.Language) async throws -> String {
            let key = "\(source.minimalIdentifier)>\(target.minimalIdentifier)"
            let session = made[key] ?? TranslationSession(installedSource: source, target: target)
            made[key] = session
            return try await session.translate(text).targetText
        }
    }
}
