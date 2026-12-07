import SwiftUI

@main
struct LiveTransMacApp: App {
    @State private var model: AppModel
    @State private var floating: FloatingPanel

    init() {
        #if DEBUG
        TranscriptionTest.runIfAsked()  // before AppModel, which reads the Keychain
        #endif
        let model = AppModel()
        _model = State(initialValue: model)
        _floating = State(initialValue: FloatingPanel(model: model))
    }

    var body: some Scene {
        // One window, like the Claude app: the sessions on the left, the one chosen on the right.
        Window("LiveTrans", id: "main") {
            MacContentView(model: model, floating: floating)
        }
        .defaultSize(width: 900, height: 620)
        .commands { LiveTransCommands(model: model, floating: floating) }

        // SwiftUI's, not the app's own `Settings`.
        SwiftUI.Settings {
            MacSettingsView(model: model)
        }
    }
}

struct LiveTransCommands: Commands {
    let model: AppModel
    let floating: FloatingPanel

    var body: some Commands {
        CommandGroup(replacing: .newItem) {
            Button(tr("新会话", "New Session")) { Task { await model.newSession() } }
                .keyboardShortcut("n")
                .disabled(model.subtitles.isEmpty)
        }
        CommandMenu(tr("字幕", "Subtitles")) {
            // The first download is confirmed in the window, so this only starts a model already here.
            Button(model.status == .listening ? tr("停止", "Stop") : tr("开始听", "Start Listening")) {
                Task { await model.toggleListening() }
            }
            .keyboardShortcut("l")
            .disabled(model.isLoading || (model.status == .idle && model.settings.needsDownloadConfirmation))
            Toggle(tr("翻译字幕", "Translate Subtitles"), isOn: Binding(
                get: { model.settings.translate },
                set: { on in Task { await model.setTranslate(on) } }
            ))
            .keyboardShortcut("t", modifiers: [.command, .shift])
            Divider()
            Toggle(tr("悬浮字幕", "Floating Subtitles"), isOn: Binding(
                get: { floating.isShown },
                set: { $0 ? floating.show() : floating.hide() }
            ))
            .keyboardShortcut("f", modifiers: [.command, .shift])
            Button(tr("悬浮字幕回到默认位置", "Reset Floating Subtitles Position")) { floating.resetFrame() }
            Divider()
            Button(tr("复制全部字幕", "Copy All Subtitles")) { copyToClipboard(model.current.allText) }
                .keyboardShortcut("c", modifiers: [.command, .shift])
                .disabled(model.subtitles.isEmpty)
        }
    }
}
