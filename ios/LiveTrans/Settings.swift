import Foundation
import LiveTransCore
import Observation
import Security

enum Provider: String, CaseIterable, Identifiable {
    case claude, openai, onDevice
    var id: String { rawValue }
    var name: String {
        switch self {
        case .claude: return "Claude"
        case .openai: return tr("OpenAI 兼容接口", "OpenAI-compatible")
        case .onDevice: return tr("本机翻译（离线）", "On-Device (Offline)")
        }
    }

    /// On-device translation needs iOS 26 or macOS 26, which can start it outside a view.
    static var available: [Provider] {
        if #available(iOS 26, macOS 26, *) { return allCases }
        return [.claude, .openai]
    }
}

/// Choices are saved as they are made. API keys go to the Keychain, never to these defaults.
@Observable
final class Settings {
    private let defaults = UserDefaults.standard

    var provider: Provider { didSet { defaults.set(provider.rawValue, forKey: "provider") } }
    var claudeModel: String { didSet { defaults.set(claudeModel, forKey: "claudeModel") } }
    var openAIModel: String { didSet { defaults.set(openAIModel, forKey: "openAIModel") } }
    var openAIBaseURL: String { didSet { defaults.set(openAIBaseURL, forKey: "openAIBaseURL") } }
    var claudeThinking: String { didSet { defaults.set(claudeThinking, forKey: "claudeThinking") } }
    var openAIThinking: String { didSet { defaults.set(openAIThinking, forKey: "openAIThinking") } }
    var sourceLanguage: String { didSet { defaults.set(sourceLanguage, forKey: "sourceLanguage") } }
    var targetLanguage: String { didSet { defaults.set(targetLanguage, forKey: "targetLanguage") } }
    var translate: Bool { didSet { defaults.set(translate, forKey: "translate") } }
    var translateWhileSpeaking: Bool { didSet { defaults.set(translateWhileSpeaking, forKey: "translateWhileSpeaking") } }
    var showSource: Bool { didSet { defaults.set(showSource, forKey: "showSource") } }
    var microphone: MicrophoneProcessing { didSet { defaults.set(microphone.rawValue, forKey: "microphone") } }
    var useChinaMirror: Bool { didSet { defaults.set(useChinaMirror, forKey: "useChinaMirror") } }
    var speechEngine: SpeechModel.Engine { didSet { defaults.set(speechEngine.rawValue, forKey: "speechEngine") } }
    var speechSize: SpeechModel.Size { didSet { defaults.set(speechSize.rawValue, forKey: "speechSize") } }
    /// The models downloaded in full. "modelReady" is where the iPhone kept this before there was a choice.
    private var readyModels: Set<String> {
        didSet {
            defaults.set(Array(readyModels).sorted(), forKey: "readyModels")
            defaults.set(readyModels.contains(SpeechModel.phone.key), forKey: "modelReady")
        }
    }
    var claudeKey: String { didSet { KeyStore.save(claudeKey, account: "claude") } }
    var openAIKey: String { didSet { KeyStore.save(openAIKey, account: "openai") } }

    init() {
        let defaults = UserDefaults.standard
        func text(_ key: String, _ fallback: String) -> String { defaults.string(forKey: key) ?? fallback }
        func flag(_ key: String, _ fallback: Bool) -> Bool { defaults.object(forKey: key) as? Bool ?? fallback }
        provider = Provider(rawValue: text("provider", "")).flatMap { Provider.available.contains($0) ? $0 : nil } ?? .claude
        claudeModel = text("claudeModel", "")
        openAIModel = text("openAIModel", "")
        openAIBaseURL = text("openAIBaseURL", "")
        claudeThinking = text("claudeThinking", thinkingOffChoice)
        openAIThinking = text("openAIThinking", thinkingOffChoice)
        sourceLanguage = text("sourceLanguage", "")
        targetLanguage = text("targetLanguage", Settings.defaultTarget)
        translate = flag("translate", true)
        translateWhileSpeaking = flag("translateWhileSpeaking", true)
        showSource = flag("showSource", true)
        microphone = MicrophoneProcessing(rawValue: text("microphone", "")) ?? .standard
        useChinaMirror = flag("useChinaMirror", Locale.current.region?.identifier == "CN")
        #if os(macOS)
        speechEngine = SpeechModel.Engine(rawValue: text("speechEngine", "")) ?? .gpu
        speechSize = SpeechModel.Size(rawValue: text("speechSize", "")) ?? .large
        #else
        speechEngine = .neuralEngine
        speechSize = SpeechModel.Size(rawValue: text("speechSize", "")) ?? .small
        #endif
        readyModels = Set(defaults.stringArray(forKey: "readyModels") ?? [])
            .union(flag("modelReady", false) ? [SpeechModel.phone.key] : [])
        claudeKey = KeyStore.load(account: "claude")
        openAIKey = KeyStore.load(account: "openai")
    }

    /// The model to listen with: the size chosen if the engine offers it, otherwise the first it does.
    var speechModel: SpeechModel {
        let sizes = SpeechModel.sizes(for: speechEngine)
        return SpeechModel(engine: speechEngine, size: sizes.contains(speechSize) ? speechSize : sizes[0])
    }

    /// Whether the chosen model is all downloaded, so starting needs no confirmation. The Neural
    /// Engine's models are also looked for on disk: an iPhone updated from a version that bundled
    /// part of the model is recorded as ready but has to download the new one first.
    var modelReady: Bool {
        get {
            let model = speechModel
            return readyModels.contains(model.key) && (model.engine != .neuralEngine || model.foundOnDevice)
        }
        set {
            if newValue { readyModels.insert(speechModel.key) } else { readyModels.remove(speechModel.key) }
        }
    }

    /// Starting has to ask first: the chosen model is missing and large.
    var needsDownloadConfirmation: Bool { !modelReady && speechModel.downloadIsLarge }

    static let defaultTarget = Locale.preferredLanguages.first?.hasPrefix("zh") == true ? "Simplified Chinese" : "English"

    /// Names the recognizer's language hint understands; empty means it works it out.
    static let sourceLanguages: [(name: String, value: String)] = [
        (tr("自动", "Automatic"), ""), ("English", "English"), ("中文", "Chinese"), ("日本語", "Japanese"),
        ("한국어", "Korean"), ("Français", "French"), ("Deutsch", "German"), ("Español", "Spanish"),
    ]
    static let targetLanguages: [(name: String, value: String)] = [
        ("简体中文", "Simplified Chinese"), ("繁體中文", "Traditional Chinese"), ("English", "English"),
        ("日本語", "Japanese"), ("한국어", "Korean"), ("Français", "French"), ("Deutsch", "German"), ("Español", "Spanish"),
    ]

    func translationService() throws -> TranslationService {
        switch provider {
        case .claude:
            return ClaudeService(key: claudeKey, model: claudeModel, thinking: claudeThinking)
        case .openai:
            return try OpenAICompatibleService(key: openAIKey, model: openAIModel, baseURL: openAIBaseURL, thinking: openAIThinking)
        case .onDevice:
            guard #available(iOS 26, macOS 26, *) else { throw TranslationError.notConfigured }
            return OnDeviceTranslation(source: sourceLanguage, target: targetLanguage)
        }
    }

    var currentThinking: String {
        get { provider == .claude ? claudeThinking : openAIThinking }
        set { if provider == .claude { claudeThinking = newValue } else { openAIThinking = newValue } }
    }

    var currentModel: String {
        get { provider == .claude ? claudeModel : openAIModel }
        set { if provider == .claude { claudeModel = newValue } else { openAIModel = newValue } }
    }
}

enum KeyStore {
    private static let service = "io.github.xpchu.livetrans.api-keys"

    /// For trying out a development build without the Keychain: every access to it from a new
    /// build asks for the Mac password. Set LIVETRANS_NO_KEYCHAIN=1 or pass -noKeychain; keys are
    /// then empty and not saved. Release builds always use the Keychain.
    static let disabled: Bool = {
        #if DEBUG
        ProcessInfo.processInfo.environment["LIVETRANS_NO_KEYCHAIN"] == "1"
            || ProcessInfo.processInfo.arguments.contains("-noKeychain")
        #else
        false
        #endif
    }()

    private static func query(_ account: String, dataProtection: Bool = true) -> [String: Any] {
        var query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                    kSecAttrService as String: service,
                                    kSecAttrAccount as String: account]
        #if os(macOS)
        // The iPhone's kind of keychain, which belongs to the app rather than asking the person
        // whenever a new build reads it. The older file keychain is only for builds signed
        // without the entitlement this needs.
        if dataProtection { query[kSecUseDataProtectionKeychain as String] = true }
        #endif
        return query
    }

    /// Whether the app's signature lets it use the data protection keychain: it needs a keychain
    /// access group, which only a build signed with a provisioning profile has. Releases built on
    /// CI are signed ad hoc and use the file keychain. Asking the keychain itself does not tell:
    /// a search for a missing item says "not found" even without the entitlement, and only saving
    /// then fails, with errSecMissingEntitlement.
    private static let canUseDataProtection: Bool = {
        #if os(macOS)
        guard let task = SecTaskCreateFromSelf(nil),
              let groups = SecTaskCopyValueForEntitlement(task, "keychain-access-groups" as CFString, nil) as? [String]
        else { return false }
        return !groups.isEmpty
        #else
        true
        #endif
    }()

    static func load(account: String) -> String {
        guard !disabled else { return "" }
        var query = query(account, dataProtection: canUseDataProtection)
        query[kSecReturnData as String] = true
        var result: AnyObject?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess, let data = result as? Data else {
            return ""
        }
        return String(decoding: data, as: UTF8.self)
    }

    /// Empty text removes the key. Not synced, and not readable until the phone is first unlocked.
    static func save(_ key: String, account: String) {
        guard !disabled else { return }
        var status = store(key, account: account, dataProtection: canUseDataProtection)
        #if os(macOS)
        if status == errSecMissingEntitlement {  // in case the entitlement check was wrong
            status = store(key, account: account, dataProtection: false)
        }
        #endif
        if status != errSecSuccess {
            NSLog("LiveTrans could not save the %@ API key in the Keychain: %d", account, status)
        }
    }

    private static func store(_ key: String, account: String, dataProtection: Bool) -> OSStatus {
        let query = query(account, dataProtection: dataProtection)
        SecItemDelete(query as CFDictionary)
        guard !key.isEmpty else { return errSecSuccess }
        var item = query
        item[kSecValueData as String] = Data(key.utf8)
        item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        return SecItemAdd(item as CFDictionary, nil)
    }
}

func describe(_ error: TranslationError) -> String {
    switch error {
    case .notConfigured: return tr("还没有填写 API Key 或模型，请在设置里填写。", "Enter an API key and model in Settings.")
    case .badKey: return tr("API Key 无效，请在设置里检查。", "The API key was not accepted. Check it in Settings.")
    case .modelNotFound(let model): return tr("找不到模型：\(model)", "Model not found: \(model)")
    case .refused: return tr("翻译被模型拒绝", "The model declined to translate this.")
    case .service(let message): return tr("翻译失败：\(message)", "Translation failed: \(message)")
    case .rejected(let message): return tr("请求无效：\(message)", "Request rejected: \(message)")
    case .missingLanguages(let pair):
        return tr("本机翻译还没有 \(pair) 的语言包，请在“设置 > 翻译服务”里下载。",
                  "On-device translation has no \(pair) languages yet. Download them in Settings > Translation Service.")
    }
}
