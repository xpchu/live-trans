import LiveTransCore
import SwiftUI
#if os(iOS)
import UIKit
#else
import AppKit
#endif

// The parts of the main screen the iPhone and the Mac have in common.

func copyToClipboard(_ text: String) {
    #if os(iOS)
    UIPasteboard.general.string = text
    #else
    NSPasteboard.general.clearContents()
    NSPasteboard.general.setString(text, forType: .string)
    #endif
}

struct SelectableSubtitle: Identifiable {
    let id = UUID()
    let source: String
    let translation: String

    var text: String { translation.isEmpty ? source : "\(source)\n\n\(translation)" }
}

/// A fixed copy of one subtitle. Listening carries on behind it.
struct SelectionSheet: View {
    let subtitle: SelectableSubtitle
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            SelectableText(text: subtitle.text)
                .padding(.horizontal)
                .navigationTitle(tr("选择文字", "Select Text"))
                #if os(iOS)
                .navigationBarTitleDisplayMode(.inline)
                #endif
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button(tr("全部复制", "Copy All")) {
                            copyToClipboard(subtitle.text)
                            dismiss()
                        }
                    }
                    ToolbarItem(placement: .confirmationAction) { Button(tr("完成", "Done")) { dismiss() } }
                }
        }
        .presentationDetents([.medium, .large])
        #if os(macOS)
        .frame(minWidth: 420, minHeight: 280)
        #endif
    }
}

#if os(iOS)
/// UIKit's text view, because it lets a person select any part of the text.
struct SelectableText: UIViewRepresentable {
    let text: String

    func makeUIView(context: Context) -> UITextView {
        let view = UITextView()
        view.isEditable = false
        view.isSelectable = true
        view.backgroundColor = .clear
        view.font = .preferredFont(forTextStyle: .title3)
        view.adjustsFontForContentSizeCategory = true
        view.textColor = .label
        return view
    }

    func updateUIView(_ view: UITextView, context: Context) {
        if view.text != text { view.text = text }
    }
}
#else
struct SelectableText: View {
    let text: String
    var body: some View {
        ScrollView {
            Text(text)
                .font(.title3)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical)
        }
    }
}
#endif

/// The subtitles of the session on screen, with the sentence still being spoken at the end.
struct SubtitleList: View {
    let model: AppModel
    @Binding var selecting: SelectableSubtitle?

    /// The system keeps the newest subtitle in view. Scrolling there by hand on every change made
    /// the list jump as it was about to fill the screen, when it first had anywhere to scroll.
    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 18) {
                ForEach(model.subtitles) { subtitle in
                    row(source: subtitle.source, translation: subtitle.translation, waiting: subtitle.translating && subtitle.translation.isEmpty)
                }
                if !model.liveSource.isEmpty {
                    row(source: model.liveSource, translation: model.liveTranslation, waiting: false)
                        .opacity(0.8)
                }
            }
            .padding()
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .defaultScrollAnchor(.top, for: .alignment)  // a short list starts at the top
        .defaultScrollAnchor(.bottom, for: .initialOffset)  // an old session opens at its end
        .defaultScrollAnchor(.bottom, for: .sizeChanges)
        .id(model.currentID)
        .overlay { if model.subtitles.isEmpty && model.liveSource.isEmpty { placeholder } }
    }

    private func row(source: String, translation: String, waiting: Bool) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            if model.settings.showSource || translation.isEmpty {
                Text(source)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            }
            if !translation.isEmpty {
                Text(translation)
                    .font(.title3.weight(.medium))
                    #if os(iOS)
                    .foregroundStyle(.white)
                    #else
                    .foregroundStyle(.primary)  // the Mac window follows the system's light or dark look
                    #endif
            } else if waiting {
                ProgressView().controlSize(.small)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        #if os(iOS)
        .onLongPressGesture(minimumDuration: 0.4) {
            // Selecting in place fights with text that keeps changing, so it happens on a copy.
            selecting = SelectableSubtitle(source: source, translation: translation)
        }
        #else
        .contextMenu {
            Button(tr("拷贝", "Copy")) {
                copyToClipboard(SelectableSubtitle(source: source, translation: translation).text)
            }
            Button(tr("选择文字…", "Select Text…")) {
                selecting = SelectableSubtitle(source: source, translation: translation)
            }
        }
        #endif
    }

    private var placeholder: some View {
        #if os(iOS)
        let text = tr("点下方按钮开始，把手机放在说话的人附近。", "Tap the button below and keep the phone near whoever is speaking.")
        #else
        let text = tr("点下方的“开始听”。在设置里可以选择听麦克风还是电脑声音。",
                      "Click Start Listening below. Settings choose whether to hear the microphone or the computer's sound.")
        #endif
        return Text(text)
            .font(.callout)
            .foregroundStyle(.secondary)
            .multilineTextAlignment(.center)
            .padding(32)
    }
}

struct NoticeBar: View {
    let model: AppModel
    let notice: String

    var body: some View {
        HStack(alignment: .top) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.yellow)
            Text(notice).font(.footnote)
                #if os(macOS)
                .textSelection(.enabled)
                #endif
            Spacer()
            Button { model.notice = nil } label: {
                Label(tr("关闭提示", "Dismiss"), systemImage: "xmark").labelStyle(.iconOnly)
            }
            #if os(macOS)
            .buttonStyle(.borderless)
            #endif
        }
        .padding(12)
        .background(.ultraThinMaterial)
    }
}

/// Progress while getting ready, the translation switch and the Start button.
struct ListeningControls: View {
    let model: AppModel
    /// Called instead of starting when the model has yet to be downloaded.
    let confirmDownload: () -> Void

    var body: some View {
        VStack(spacing: 10) {
            if case .loading(let progress, let message) = model.status {
                if let progress {
                    ProgressView(value: progress) { Text(message).font(.footnote) }
                } else {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text(message).font(.footnote)
                    }
                }
            }
            if model.modelLoading && model.status == .listening {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text(tr("已开始听，模型加载好后显示字幕…", "Listening. Subtitles appear once the model has loaded…"))
                        .font(.footnote)
                }
            }
            HStack(spacing: 10) {
                TranslateSwitch(model: model)
                Button {
                    if model.status == .idle && model.settings.needsDownloadConfirmation {
                        confirmDownload()
                    } else {
                        Task { await model.toggleListening() }
                    }
                } label: {
                    Label(buttonTitle, systemImage: model.status == .listening ? "stop.fill" : "mic.fill")
                        .font(.headline)
                        .frame(maxWidth: .infinity, minHeight: Self.buttonHeight)
                }
                .buttonStyle(.borderedProminent)
                .tint(model.status == .listening ? .red : .accentColor)
                .disabled(model.isLoading)
            }
        }
        .padding()
    }

    #if os(iOS)
    static let buttonHeight: CGFloat = 44
    static let strikeLength: CGFloat = 30
    #else
    static let buttonHeight: CGFloat = 28
    static let strikeLength: CGFloat = 20
    #endif

    private var buttonTitle: String {
        switch model.status {
        case .idle: return tr("开始听", "Start Listening")
        case .loading: return tr("准备中…", "Getting Ready…")
        case .listening: return tr("停止", "Stop")
        }
    }
}

/// Transcribing only, or translating as well. It also works in the middle of listening.
struct TranslateSwitch: View {
    let model: AppModel

    var body: some View {
        let on = model.settings.translate
        Button {
            Task { await model.setTranslate(!on) }
        } label: {
            Image(systemName: "translate")
                .font(.headline)
                .frame(minWidth: ListeningControls.buttonHeight, minHeight: ListeningControls.buttonHeight)
                .overlay {
                    // A line through the symbol when translation is off.
                    if !on {
                        Rectangle().frame(width: ListeningControls.strikeLength, height: 2).rotationEffect(.degrees(-45))
                    }
                }
        }
        .buttonStyle(.bordered)
        .tint(on ? .accentColor : .secondary)
        .accessibilityLabel(tr("翻译", "Translation"))
        .accessibilityValue(on ? tr("开", "On") : tr("关，只显示原文", "Off, original text only"))
        #if os(macOS)
        .help(on ? tr("翻译已开，点一下只显示原文", "Translation is on. Click to show the original text only.")
                 : tr("翻译已关，点一下开始翻译", "Translation is off. Click to translate."))
        #endif
    }
}

extension View {
    /// Asks before the first, large download of the speech model.
    func downloadConfirmation(_ isPresented: Binding<Bool>, model: AppModel) -> some View {
        alert(tr("下载语音模型？", "Download the Speech Model?"), isPresented: isPresented) {
            Button(tr("取消", "Cancel"), role: .cancel) {}
            Button(tr("下载", "Download")) { Task { await model.start() } }
        } message: {
            Text(model.settings.speechModel.downloadMessage)
        }
    }
}
