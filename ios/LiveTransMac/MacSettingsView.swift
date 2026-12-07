import SwiftUI

/// The Mac's settings window, with the iPhone's sections where the choices are the same.
struct MacSettingsView: View {
    let model: AppModel

    var body: some View {
        TabView {
            Tab(tr("通用", "General"), systemImage: "gearshape") {
                Form {
                    LanguageSection(settings: model.settings)
                    SubtitleOptionsSection(settings: model.settings)
                }
                .formStyle(.grouped)
            }
            Tab(tr("声音", "Sound"), systemImage: "waveform") {
                AudioSettings(model: model)
            }
            Tab(tr("识别", "Recognition"), systemImage: "cpu") {
                RecognitionSettings(model: model)
            }
            Tab(tr("翻译", "Translation"), systemImage: "translate") {
                Form { TranslationSection(settings: model.settings) }
                    .formStyle(.grouped)
            }
            Tab(tr("悬浮字幕", "Floating Subtitles"), systemImage: "rectangle.on.rectangle") {
                FloatingSettings(model: model)
            }
        }
        .frame(width: 540, height: 500)
    }
}

/// Which model recognizes speech, and on which chip.
private struct RecognitionSettings: View {
    let model: AppModel

    var body: some View {
        @Bindable var settings = model.settings
        let neuralSizes = SpeechModel.sizes(for: .neuralEngine)
        Form {
            Section {
                Picker(tr("运行在", "Runs On"), selection: $settings.speechEngine) {
                    ForEach(SpeechModel.Engine.allCases) { engine in
                        Text(engine.name).tag(engine)
                            .selectionDisabled(SpeechModel.sizes(for: engine).isEmpty)
                    }
                }
                Picker(tr("模型", "Model"), selection: $settings.speechSize) {
                    ForEach(SpeechModel.Size.allCases) { size in
                        Text(size.name).tag(size)
                            .selectionDisabled(!SpeechModel.sizes(for: settings.speechEngine).contains(size))
                    }
                }
                LabeledContent(tr("将使用", "In Use")) {
                    Text("\(settings.speechModel.size.name) · \(settings.speechModel.engine.name)")
                }
                LabeledContent(tr("状态", "Status")) {
                    Text(status(settings))
                }
            } header: {
                Text(tr("语音模型", "Speech Model"))
            } footer: {
                VStack(alignment: .leading, spacing: 6) {
                    Text(tr("GPU 最快。神经网络引擎耗电约为 GPU 的三分之一，速度约一半。下次点“开始听”时生效。",
                            "The GPU is fastest. The Neural Engine uses about a third of the energy at about half the speed. Applies the next time listening starts."))
                    if neuralSizes.count < SpeechModel.Size.allCases.count {
                        Text(neuralEngineMissing(neuralSizes))
                    }
                }
            }
            Section {
                Toggle(tr("使用 hf-mirror.com 下载模型", "Download the model through hf-mirror.com"), isOn: $settings.useChinaMirror)
            } footer: {
                Text(tr("识别在这台 Mac 上进行，音频不会上传。字幕文字会发送给你选择的翻译服务。",
                        "Recognition runs on this Mac and audio is not uploaded. Subtitle text is sent to the translation service you choose."))
            }
        }
        .formStyle(.grouped)
        // A model already downloaded is loaded now, so that starting is quick.
        .onChange(of: settings.speechModel) { model.preload() }
    }

    private func status(_ settings: Settings) -> String {
        if settings.speechModel.foundOnMac {
            return settings.speechModel.engine == .neuralEngine
                ? tr("已在这台 Mac 上", "On this Mac")
                : tr("使用旧版 LiveTrans 下载的模型", "Using the model the earlier LiveTrans downloaded")
        }
        return settings.modelReady ? tr("已下载", "Downloaded") : tr("未下载，开始听时下载", "Not downloaded; downloads when listening starts")
    }

    /// The Neural Engine's models cannot be downloaded yet, so say which are missing and where they go.
    private func neuralEngineMissing(_ found: [SpeechModel.Size]) -> String {
        let missing = SpeechModel.Size.allCases.filter { !found.contains($0) }
        let names = missing.map { NeuralEngineModels.folderName(for: $0) }.joined(separator: ", ")
        let folder = NeuralEngineModels.searchedFolders[0].path
        return found.isEmpty
            ? tr("没有找到神经网络引擎用的模型，目前只能用 GPU。这些模型由旧版 LiveTrans 转换生成，暂时无法在这里下载；放到 \(folder) 里（\(names)）即可使用。",
                 "No Neural Engine models were found, so only the GPU can be used. They are converted by the earlier LiveTrans and cannot be downloaded here yet; put them in \(folder) (\(names)) to use them.")
            : tr("没有找到神经网络引擎用的 \(names)，暂时无法在这里下载。",
                 "The Neural Engine's \(names) was not found and cannot be downloaded here yet.")
    }
}

/// The microphone, the computer's sound, or both, and from which apps.
private struct AudioSettings: View {
    let model: AppModel
    @State private var apps: [AudioApp] = []

    var body: some View {
        @Bindable var settings = model.macSettings
        Form {
            Section {
                Picker(tr("听", "Listen To"), selection: $settings.audioSource) {
                    ForEach(AudioSource.allCases) { Text($0.name).tag($0) }
                }
                .pickerStyle(.segmented)
            } footer: {
                Text(tr("下次点“开始听”时生效。第一次听电脑声音时，macOS 会请求“录制系统音频”的权限。",
                        "Applies the next time listening starts. The first time it hears the computer's sound, macOS asks for permission to record system audio."))
            }
            if settings.audioSource != .microphone {
                Section {
                    Picker(tr("听哪些 app", "From"), selection: $settings.appChoice) {
                        ForEach(AppChoice.allCases) { Text($0.name).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    if settings.appChoice == .chosen {
                        ForEach(listedApps) { app in
                            Toggle(isOn: chosen(app)) {
                                HStack(spacing: 6) {
                                    Text(app.name)
                                    if app.playing {
                                        Image(systemName: "speaker.wave.2.fill")
                                            .foregroundStyle(.secondary)
                                            .accessibilityLabel(tr("正在出声", "Playing sound"))
                                    }
                                }
                            }
                        }
                        HStack {
                            Text(tr("App 列表", "App List"))
                            Spacer()
                            Button(tr("刷新", "Refresh")) { refresh() }
                        }
                    }
                } header: {
                    Text(tr("电脑声音", "Computer Sound"))
                } footer: {
                    if settings.appChoice == .chosen {
                        Text(tr("这里列出正在使用声音的 app。还没打开的 app，等它出声后点“刷新”再勾选。FaceTime 通话的声音算在 FaceTime 里。",
                                "Listed are the apps using sound. For an app not open yet, click Refresh once it plays sound, then tick it. FaceTime call audio counts as FaceTime."))
                    }
                }
            }
        }
        .formStyle(.grouped)
        .onAppear { refresh() }
        .onChange(of: settings.appChoice) { model.applyAppChoice() }
    }

    /// Chosen apps stay listed while closed, so that they can still be unticked.
    private var listedApps: [AudioApp] {
        var byBundle = Dictionary(apps.map { ($0.bundle, $0) }, uniquingKeysWith: { first, _ in first })
        for (bundle, name) in model.macSettings.chosenApps where byBundle[bundle] == nil {
            byBundle[bundle] = AudioApp(bundle: bundle, name: name, playing: false)
        }
        return byBundle.values.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }

    private func chosen(_ app: AudioApp) -> Binding<Bool> {
        Binding(
            get: { model.macSettings.chosenApps[app.bundle] != nil },
            set: { on in
                model.macSettings.chosenApps[app.bundle] = on ? app.name : nil
                model.applyAppChoice()
            }
        )
    }

    private func refresh() {
        apps = SystemAudioCapture.audioApps()
    }
}

/// How the floating subtitles look. The same choices are in the window's right-click menu.
private struct FloatingSettings: View {
    let model: AppModel

    var body: some View {
        @Bindable var settings = model.macSettings
        @Bindable var shared = model.settings
        Form {
            Section {
                Picker(tr("背景透明度", "Background Opacity"), selection: $settings.floatingOpacity) {
                    ForEach(MacSettings.opacities, id: \.value) { Text($0.name).tag($0.value) }
                }
                Picker(tr("字号", "Font Size"), selection: $settings.floatingFontSize) {
                    ForEach(MacSettings.fontSizes, id: \.value) { Text($0.name).tag($0.value) }
                }
                Picker(tr("文字颜色", "Text Color"), selection: $settings.floatingColor) {
                    ForEach(SubtitleColor.allCases) { Text($0.name).tag($0) }
                }
                Toggle(tr("显示原文", "Show Original Text"), isOn: $shared.showSource)
            } footer: {
                Text(tr("悬浮字幕在所有窗口上方，全屏视频上也能看到。拖动上边缘移动，拖动边角调整大小。在主窗口工具栏或“字幕”菜单里打开（⇧⌘F）。",
                        "Floating subtitles stay above all windows, full-screen videos included. Drag the top edge to move them and an edge or corner to resize. Open them from the main window's toolbar or the Subtitles menu (⇧⌘F)."))
            }
        }
        .formStyle(.grouped)
    }
}
