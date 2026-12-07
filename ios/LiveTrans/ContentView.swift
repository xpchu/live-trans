import LiveTransCore
import SwiftUI
#if os(iOS)
import UIKit
#endif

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
                            #if os(iOS)
                            UIPasteboard.general.string = subtitle.text
                            #endif
                            dismiss()
                        }
                    }
                    ToolbarItem(placement: .confirmationAction) { Button(tr("完成", "Done")) { dismiss() } }
                }
        }
        .presentationDetents([.medium, .large])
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
    var body: some View { ScrollView { Text(text).textSelection(.enabled) } }
}
#endif

struct ContentView: View {
    @Bindable var model: AppModel
    @Environment(\.scenePhase) private var scenePhase
    @State private var showingSettings = false
    @State private var showingSessions = false
    @State private var confirmingDownload = false
    @State private var selecting: SelectableSubtitle?
    @State private var drawerDrag: CGFloat = 0
    @State private var dragIsSideways: Bool?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// The session list sits to the left, and the screen slides over to reveal it.
    var body: some View {
        GeometryReader { geometry in
            let width = min(geometry.size.width * 0.82, 340)
            let shown = min(max((showingSessions ? width : 0) + drawerDrag, 0), width)
            ZStack(alignment: .leading) {
                SessionListView(model: model) { setDrawer(open: false) }
                    .frame(width: width)
                    .offset(x: shown - width)
                    .accessibilityHidden(!showingSessions)
                mainScreen
                    .frame(width: geometry.size.width)
                    .overlay(alignment: .leading) { edgeHandle(width: width) }
                    .overlay { dimming(amount: shown / width, width: width) }
                    .shadow(color: .black.opacity(shown > 0 ? 0.4 : 0), radius: 12)
                    .offset(x: shown)
            }
        }
        .background(Color(white: 0.1).ignoresSafeArea())
        .task { model.preload() }
    }

    private func setDrawer(open: Bool) {
        withAnimation(reduceMotion ? nil : .snappy(duration: 0.28)) {
            showingSessions = open
            drawerDrag = 0
        }
    }

    /// A short swipe is enough: it goes where the finger was heading, not to the nearer side.
    private func endDrag(_ value: DragGesture.Value) {
        let moved = value.translation.width, flung = value.predictedEndTranslation.width
        if showingSessions {
            setDrawer(open: !(moved < -30 || flung < -80))
        } else {
            setDrawer(open: moved > 30 || flung > 80)
        }
    }

    /// Decides once per drag whether it is sideways. Used on the screen beside the list and on the
    /// left edge. The list itself keeps its swipes for the actions on each session.
    private func drag(width: CGFloat) -> some Gesture {
        // Measured on the screen, because the view holding this gesture moves with the finger.
        DragGesture(minimumDistance: 10, coordinateSpace: .global)
            .onChanged { value in
                let sideways = dragIsSideways ?? (abs(value.translation.width) > abs(value.translation.height))
                dragIsSideways = sideways
                if sideways { drawerDrag = value.translation.width }
            }
            .onEnded { value in
                if dragIsSideways == true { endDrag(value) }
                dragIsSideways = nil
            }
    }

    /// Dragging from the left edge opens the list. It starts below the toolbar and its buttons.
    @ViewBuilder
    private func edgeHandle(width: CGFloat) -> some View {
        if !showingSessions {
            Color.clear
                .frame(width: 16)
                .contentShape(Rectangle())
                .padding(.top, 100)
                .gesture(drag(width: width))
                .accessibilityHidden(true)
        }
    }

    /// While the list is open, the screen beside it only closes the list.
    @ViewBuilder
    private func dimming(amount: CGFloat, width: CGFloat) -> some View {
        if amount > 0 {
            Color.black.opacity(0.45 * amount)
                .ignoresSafeArea()
                .contentShape(Rectangle())
                .onTapGesture { setDrawer(open: false) }
                .gesture(drag(width: width))
                .accessibilityLabel(tr("关闭会话列表", "Close Session List"))
                .accessibilityAddTraits(.isButton)
                .accessibilityAction { setDrawer(open: false) }
        }
    }

    private var mainScreen: some View {
        NavigationStack {
            VStack(spacing: 0) {
                subtitleList
                if let notice = model.notice { noticeBar(notice) }
                controls
            }
            .background(Color.black)
            #if os(iOS)
            // The floating window's video has to come from a view on screen. This one is too small to see.
            .background(alignment: .bottomTrailing) {
                FloatingSubtitlesSource(floating: model.floating)
                    .frame(width: 2, height: 2)
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
            }
            #endif
            .navigationTitle(model.current.title ?? tr("新会话", "New Session"))
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button { setDrawer(open: true) } label: {
                        Label(tr("会话", "Sessions"), systemImage: "list.bullet")
                    }
                }
                ToolbarItemGroup(placement: .primaryAction) {
                    Button { Task { await model.newSession() } } label: {
                        Label(tr("新会话", "New Session"), systemImage: "square.and.pencil")
                    }
                    .disabled(model.subtitles.isEmpty)
                    #if os(iOS)
                    if FloatingSubtitles.isSupported {
                        Button {
                            if model.status == .idle && !model.settings.modelReady {
                                confirmingDownload = true
                            } else {
                                Task { await model.showFloating() }
                            }
                        } label: {
                            Label(tr("悬浮字幕", "Floating Subtitles"), systemImage: "pip.enter")
                        }
                        .disabled(isLoading)
                    }
                    #endif
                    moreMenu
                }
            }
            .sheet(isPresented: $showingSettings) { SettingsView(settings: model.settings) }
            .sheet(item: $selecting) { SelectionSheet(subtitle: $0) }
            .alert(tr("下载语音模型？", "Download the Speech Model?"), isPresented: $confirmingDownload) {
                Button(tr("取消", "Cancel"), role: .cancel) {}
                Button(tr("下载", "Download")) { Task { await model.start() } }
            } message: {
                Text(tr("首次使用需要下载约 1 GB，建议连接 Wi-Fi。识别在手机上进行，音频不会上传。",
                        "The first use downloads about 1 GB, so Wi-Fi is recommended. Recognition runs on this phone and audio is not uploaded."))
            }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background {
                #if os(iOS)
                Task { await model.enteredBackground() }
                #else
                model.saveNow()
                Task { await model.stop() }
                #endif
            }
        }
    }

    private var moreMenu: some View {
        Menu {
            Button { copyAll() } label: { Label(tr("复制全部字幕", "Copy All Subtitles"), systemImage: "doc.on.doc") }
                .disabled(model.subtitles.isEmpty)
            if model.canChooseMicrophoneMode {
                Button { model.showMicrophoneModes() } label: {
                    Label(tr("选择麦克风模式", "Choose Microphone Mode"), systemImage: "mic.badge.plus")
                }
            }
            Button { showingSettings = true } label: { Label(tr("设置", "Settings"), systemImage: "gearshape") }
        } label: {
            Label(tr("更多", "More"), systemImage: "ellipsis.circle")
        }
    }

    /// The system keeps the newest subtitle in view. Scrolling there by hand on every change made
    /// the list jump as it was about to fill the screen, when it first had anywhere to scroll.
    private var subtitleList: some View {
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
                    .foregroundStyle(.white)
            } else if waiting {
                ProgressView().controlSize(.small)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        .onLongPressGesture(minimumDuration: 0.4) {
            // Selecting in place fights with text that keeps changing, so it happens on a copy.
            selecting = SelectableSubtitle(source: source, translation: translation)
        }
    }

    private var placeholder: some View {
        Text(tr("点下方按钮开始，把手机放在说话的人附近。", "Tap the button below and keep the phone near whoever is speaking."))
            .font(.callout)
            .foregroundStyle(.secondary)
            .multilineTextAlignment(.center)
            .padding(32)
    }

    private func noticeBar(_ notice: String) -> some View {
        HStack(alignment: .top) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.yellow)
            Text(notice).font(.footnote)
            Spacer()
            Button { model.notice = nil } label: {
                Label(tr("关闭提示", "Dismiss"), systemImage: "xmark").labelStyle(.iconOnly)
            }
        }
        .padding(12)
        .background(.ultraThinMaterial)
    }

    @ViewBuilder
    private var controls: some View {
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
            Button {
                if model.status == .idle && !model.settings.modelReady {
                    confirmingDownload = true
                } else {
                    Task { await model.toggleListening() }
                }
            } label: {
                Label(buttonTitle, systemImage: model.status == .listening ? "stop.fill" : "mic.fill")
                    .font(.headline)
                    .frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(.borderedProminent)
            .tint(model.status == .listening ? .red : .accentColor)
            .disabled(isLoading)
        }
        .padding()
    }

    private var isLoading: Bool {
        if case .loading = model.status { return true }
        return false
    }

    private var buttonTitle: String {
        switch model.status {
        case .idle: return tr("开始听", "Start Listening")
        case .loading: return tr("准备中…", "Getting Ready…")
        case .listening: return tr("停止", "Stop")
        }
    }

    private func copyAll() {
        #if os(iOS)
        UIPasteboard.general.string = model.current.allText
        #endif
    }
}

/// The list of conversations, in a drawer like the one in the Claude app.
struct SessionListView: View {
    let model: AppModel
    let close: () -> Void
    @State private var renaming: Session?
    @State private var newTitle = ""

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text(tr("会话", "Sessions")).font(.title2.weight(.semibold))
                Spacer()
                Button {
                    Task {
                        await model.newSession()
                        close()
                    }
                } label: {
                    Label(tr("新会话", "New Session"), systemImage: "square.and.pencil")
                        .labelStyle(.iconOnly)
                        .font(.title3)
                }
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            List {
                ForEach(model.sessions) { session in
                    Button {
                        close()
                        Task { await model.open(session.id) }
                    } label: {
                        row(session)
                    }
                    .buttonStyle(.plain)
                    .listRowBackground(session.id == model.currentID ? Color.white.opacity(0.1) : Color.clear)
                    .listRowSeparator(.hidden)
                    .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                        Button(role: .destructive) { Task { await model.delete(session.id) } } label: {
                            Label(tr("删除", "Delete"), systemImage: "trash")
                        }
                        if !session.subtitles.isEmpty {
                            Button { startRenaming(session) } label: {
                                Label(tr("重命名", "Rename"), systemImage: "pencil")
                            }
                        }
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
        }
        .alert(tr("重命名会话", "Rename Session"), isPresented: renameShown) {
            TextField(tr("名称", "Name"), text: $newTitle)
            Button(tr("取消", "Cancel"), role: .cancel) {}
            Button(tr("保存", "Save")) {
                if let renaming { model.rename(renaming.id, to: newTitle) }
            }
        }
    }

    private var renameShown: Binding<Bool> {
        Binding(get: { renaming != nil }, set: { if !$0 { renaming = nil } })
    }

    private func startRenaming(_ session: Session) {
        newTitle = session.title ?? ""
        renaming = session
    }

    private func row(_ session: Session) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(session.title ?? tr("新会话", "New Session"))
                .lineLimit(1)
            Text(session.updatedAt, format: .dateTime.month().day().hour().minute())
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
    }
}
