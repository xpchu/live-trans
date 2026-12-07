import LiveTransCore
import SwiftUI
#if os(macOS)
import AppKit
#endif
import Translation

struct SettingsView: View {
    @Bindable var settings: Settings
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                LanguageSection(settings: settings)
                Section {
                    Picker(tr("麦克风处理", "Microphone Processing"), selection: $settings.microphone) {
                        ForEach(MicrophoneProcessing.allCases) { Text($0.name).tag($0) }
                    }
                } header: {
                    Text(tr("麦克风", "Microphone"))
                } footer: {
                    Text(tr("下次点“开始听”时生效。语音增强最适合靠近手机说话，可能压低远处的人声和扬声器播放的声音。",
                            "Applies the next time listening starts. Voice enhancement suits speaking close to the phone, and may turn down distant voices and sound from speakers."))
                }
                SubtitleOptionsSection(settings: settings)
                TranslationSection(settings: settings)
                Section {
                    // Only an iPhone with 8 GB of memory has a choice (`SpeechModel.sizes`).
                    if SpeechModel.sizes(for: .neuralEngine).count > 1 {
                        Picker(tr("模型", "Model"), selection: $settings.speechSize) {
                            ForEach(SpeechModel.sizes(for: .neuralEngine)) { Text($0.name).tag($0) }
                        }
                    }
                    Toggle(tr("使用 hf-mirror.com 下载模型", "Download the model through hf-mirror.com"), isOn: $settings.useChinaMirror)
                } header: {
                    Text(tr("语音模型", "Speech Model"))
                } footer: {
                    VStack(alignment: .leading, spacing: 6) {
                        if SpeechModel.sizes(for: .neuralEngine).count > 1 {
                            Text(tr("0.6B 下载约 1.1 GB。1.7B 识别更准，但每句话慢一些、更耗电，下载约 2.7 GB。每个模型在第一次使用时下载，下次点“开始听”时生效。",
                                    "0.6B downloads about 1.1 GB. 1.7B is more accurate but slower and uses more energy per sentence, and downloads about 2.7 GB. Each model downloads the first time it is used. Applies the next time listening starts."))
                        }
                        Text(tr("识别在手机上进行，音频不会上传。字幕文字会发送给你选择的翻译服务。",
                                "Recognition runs on this phone and audio is not uploaded. Subtitle text is sent to the translation service you choose."))
                    }
                }
            }
            .navigationTitle(tr("设置", "Settings"))
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button(tr("完成", "Done")) { dismiss() } }
            }
        }
    }
}

struct LanguageSection: View {
    @Bindable var settings: Settings

    var body: some View {
        Section(tr("语言", "Languages")) {
            Picker(tr("说话的语言", "Speech"), selection: $settings.sourceLanguage) {
                ForEach(Settings.sourceLanguages, id: \.value) { Text($0.name).tag($0.value) }
            }
            Picker(tr("翻译成", "Translate into"), selection: $settings.targetLanguage) {
                ForEach(Settings.targetLanguages, id: \.value) { Text($0.name).tag($0.value) }
            }
        }
    }
}

struct SubtitleOptionsSection: View {
    @Bindable var settings: Settings

    var body: some View {
        Section(tr("字幕", "Subtitles")) {
            Toggle(tr("翻译字幕", "Translate Subtitles"), isOn: $settings.translate)
            Toggle(tr("边说边翻译", "Translate While Speaking"), isOn: $settings.translateWhileSpeaking)
            Toggle(tr("显示原文", "Show Original Text"), isOn: $settings.showSource)
        }
    }
}

/// The translation service, its key and model, and the on-device languages.
struct TranslationSection: View {
    @Bindable var settings: Settings
    @State private var models: [ModelInfo] = []
    @State private var message: String?
    @State private var working = false
    @State private var languagesStatus: LanguageAvailability.Status?
    @State private var downloading: TranslationSession.Configuration?

    var body: some View { translationSection }

    private var translationSection: some View {
        Section {
            Picker(tr("服务", "Service"), selection: $settings.provider) {
                ForEach(Provider.available) { Text($0.name).tag($0) }
            }
            .onChange(of: settings.provider) {
                models = []
                message = nil
            }
            if settings.provider == .onDevice {
                onDeviceRows
            } else {
                serviceRows
            }
        } header: {
            Text(tr("翻译服务", "Translation Service"))
        } footer: {
            if settings.provider == .onDevice {
                #if os(iOS)
                Text(tr("用 iPhone 自带的翻译，不联网，不收费。逐句翻译，不参考前文，质量不如大模型。“说话的语言”设为自动时，这里下载英文的语言包（翻译成英文时下载中文的）。",
                        "Uses the iPhone's own translation: offline and free. It translates each sentence alone without earlier context, so it is less fluent than a large model. With the speech language set to Automatic, English is downloaded here (Chinese when translating into English)."))
                #else
                Text(tr("用 Mac 自带的翻译，不联网，不收费。逐句翻译，不参考前文，质量不如大模型。“说话的语言”设为自动时，这里下载英文的语言包（翻译成英文时下载中文的）。",
                        "Uses the Mac's own translation: offline and free. It translates each sentence alone without earlier context, so it is less fluent than a large model. With the speech language set to Automatic, English is downloaded here (Chinese when translating into English)."))
                #endif
            } else {
                Text(tr("字幕要快，建议关闭思考，或选最低档。点“获取模型”后，这里只显示所选模型支持的档位。",
                        "Subtitles need speed, so turn thinking off or choose the lowest level. After Get Models, only the levels the selected model supports are shown."))
            }
        }
        .translationTask(downloading) { session in
            // Shows the system's own sheet to download the languages, if they are missing.
            do {
                try await session.prepareTranslation()
            } catch {
                message = error.localizedDescription
            }
            downloading = nil
            await checkLanguages()
        }
        .task(id: "\(settings.provider.rawValue) \(settings.sourceLanguage) \(settings.targetLanguage)") {
            await checkLanguages()
        }
        #if os(macOS)
        // Back from System Settings, where the languages were downloaded.
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await checkLanguages() }
        }
        #endif
    }

    @ViewBuilder private var onDeviceRows: some View {
        if let pair = OnDeviceLanguages.pairToDownload(source: settings.sourceLanguage, target: settings.targetLanguage) {
            LabeledContent(OnDeviceLanguages.describe(pair.0, pair.1)) {
                switch languagesStatus {
                case .installed: Text(tr("已下载", "Downloaded"))
                case .supported: Text(tr("未下载", "Not downloaded"))
                case nil: ProgressView()
                default: Text(tr("不支持", "Not supported"))
                }
            }
            HStack {
                #if os(macOS)
                // The system's download sheet does not appear from the Settings window, which left
                // the request waiting for good. The Mac keeps its languages in System Settings.
                Button(tr("下载语言包…", "Download Languages…")) {
                    NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.Localization-Settings.extension")!)
                }
                .buttonStyle(.borderless)
                .disabled(languagesStatus != .supported)
                #else
                Button(tr("下载语言包", "Download Languages")) {
                    downloading = .init(source: pair.0, target: pair.1)
                }
                .buttonStyle(.borderless)
                .disabled(languagesStatus != .supported || downloading != nil)
                #endif
                Spacer()
                Button(tr("测试", "Test")) { Task { await test() } }
                    .buttonStyle(.borderless)
                    .disabled(working || languagesStatus != .installed)
            }
        }
        #if os(macOS)
        if languagesStatus == .supported, let pair = OnDeviceLanguages.pairToDownload(source: settings.sourceLanguage, target: settings.targetLanguage) {
            Text(tr("在打开的“语言与地区”里，点底部的“翻译语言…”，下载\(OnDeviceLanguages.languageName(pair.0))和\(OnDeviceLanguages.languageName(pair.1))。下载完回到这里，状态会自动更新。",
                    "In Language & Region, click Translation Languages… at the bottom and download \(OnDeviceLanguages.languageName(pair.0)) and \(OnDeviceLanguages.languageName(pair.1)). The status here updates when you come back."))
                .font(.footnote).foregroundStyle(.secondary)
        }
        #endif
        if let message { Text(message).font(.footnote).foregroundStyle(.secondary) }
    }

    private func checkLanguages() async {
        guard settings.provider == .onDevice,
              let pair = OnDeviceLanguages.pairToDownload(source: settings.sourceLanguage, target: settings.targetLanguage)
        else { return }
        languagesStatus = nil
        languagesStatus = await LanguageAvailability().status(from: pair.0, to: pair.1)
    }

    @ViewBuilder private var serviceRows: some View {
            if settings.provider == .claude {
                SecureField("API Key", text: $settings.claudeKey)
            } else {
                SecureField("API Key", text: $settings.openAIKey)
                TextField(tr("接口地址，如 https://example.com/v1", "URL, such as https://example.com/v1"), text: $settings.openAIBaseURL)
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    .keyboardType(.URL)
                    #endif
                    .autocorrectionDisabled()
            }
            if models.isEmpty {
                TextField(tr("模型", "Model"), text: $settings.currentModel)
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    #endif
                    .autocorrectionDisabled()
            } else {
                Picker(tr("模型", "Model"), selection: $settings.currentModel) {
                    ForEach(models) { Text($0.name).tag($0.id) }
                }
            }
            Picker(tr("思考强度", "Thinking Effort"), selection: shownThinking) {
                ForEach(thinkingChoices, id: \.self) { Text(thinkingName($0)).tag($0) }
            }
            HStack {
                Button(tr("获取模型", "Get Models")) { Task { await fetchModels() } }
                    .buttonStyle(.borderless)
                Spacer()
                Button(tr("测试", "Test")) { Task { await test() } }
                    .buttonStyle(.borderless)
            }
            .disabled(working)
            if let message { Text(message).font(.footnote).foregroundStyle(.secondary) }
    }

    /// What the selected model says it can do, once the list of models has been fetched.
    private var thinkingChoices: [String] {
        if let model = selectedClaudeModel {
            return (model.thinkingOff != nil || model.efforts.isEmpty ? [thinkingOffChoice] : []) + model.efforts
        }
        return (settings.provider == .openai ? [serviceDefaultChoice] : []) + [thinkingOffChoice] + effortLevels
    }

    private var selectedClaudeModel: ModelInfo? {
        settings.provider == .claude ? models.first { $0.id == settings.currentModel } : nil
    }

    /// Shows what the selected model will really use. The saved choice stays as it is, so a model
    /// that can turn thinking off gets "off" again after switching back to it.
    private var shownThinking: Binding<String> {
        Binding(
            get: {
                guard let model = selectedClaudeModel else { return settings.currentThinking }
                return ClaudeService.effectiveThinking(model, settings.currentThinking)
            },
            set: { settings.currentThinking = $0 }
        )
    }

    private func thinkingName(_ choice: String) -> String {
        switch choice {
        case thinkingOffChoice: return tr("关闭", "Off")
        case serviceDefaultChoice: return tr("服务默认", "Service Default")
        default:
            let names = ["low": tr("低", "Low"), "medium": tr("中", "Medium"), "high": tr("高", "High"),
                         "xhigh": tr("很高", "Extra High"), "max": tr("最高", "Max")]
            let name = names[choice] ?? choice
            // Where thinking can't be turned off, say that this is as low as it goes.
            if let model = selectedClaudeModel, model.thinkingOff == nil, choice == model.efforts.first {
                return tr("\(name)（最低，无法关闭）", "\(name) (lowest, can't be turned off)")
            }
            return name
        }
    }

    private func fetchModels() async {
        working = true
        defer { working = false }
        do {
            let found = try await settings.translationService().listModels()
            models = found
            if !found.contains(where: { $0.id == settings.currentModel }), let choice = defaultModel(found) {
                settings.currentModel = choice
            }
            message = tr("找到 \(found.count) 个模型", "Found \(found.count) models")
        } catch {
            message = text(for: error)
        }
    }

    private func test() async {
        working = true
        defer { working = false }
        let started = Date()
        do {
            let reply = try await settings.translationService().translate(
                system: systemPrompt(target: settings.targetLanguage), text: "Good morning.", history: [], final: true)
            let seconds = String(format: "%.1f", Date().timeIntervalSince(started))
            message = tr("可以使用，用时 \(seconds) 秒：\(reply)", "Working, took \(seconds) s: \(reply)")
        } catch {
            message = text(for: error)
        }
    }

    private func text(for error: Error) -> String {
        (error as? LiveTransCore.TranslationError).map(describe) ?? error.localizedDescription
    }
}
