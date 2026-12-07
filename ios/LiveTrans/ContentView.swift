import LiveTransCore
import SwiftUI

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
                SubtitleList(model: model, selecting: $selecting)
                if let notice = model.notice { NoticeBar(model: model, notice: notice) }
                ListeningControls(model: model) { confirmingDownload = true }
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
            // Another model may have been chosen: load it now, if it is here, so that starting is quick.
            .sheet(isPresented: $showingSettings, onDismiss: { model.preload() }) { SettingsView(settings: model.settings) }
            .sheet(item: $selecting) { SelectionSheet(subtitle: $0) }
            .downloadConfirmation($confirmingDownload, model: model)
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
            Button { copyToClipboard(model.current.allText) } label: { Label(tr("复制全部字幕", "Copy All Subtitles"), systemImage: "doc.on.doc") }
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

    private var isLoading: Bool { model.isLoading }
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
