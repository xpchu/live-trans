import AppKit
import LiveTransCore
import SwiftUI

/// Subtitles in a translucent window above everything else, also over full-screen videos, for
/// watching with subtitles. It never takes the focus from the app being watched.
@MainActor
final class FloatingPanel {
    private let model: AppModel
    private var panel: NSPanel?

    static let defaultHeight: CGFloat = 230
    static let minimumSize = NSSize(width: 320, height: 90)

    init(model: AppModel) {
        self.model = model
    }

    var isShown: Bool { model.macSettings.floatingShown }

    func toggle() {
        if isShown { hide() } else { show() }
    }

    func show() {
        let panel = self.panel ?? makePanel()
        self.panel = panel
        panel.orderFrontRegardless()
        model.macSettings.floatingShown = true
    }

    func hide() {
        panel?.orderOut(nil)
        model.macSettings.floatingShown = false
    }

    /// Back where it was when the app last quit.
    func restore() {
        if isShown { show() }
    }

    /// Puts it back at the bottom of the screen, at its first size.
    func resetFrame() {
        panel?.setFrame(Self.defaultFrame(), display: true)
    }

    private func makePanel() -> NSPanel {
        // Titled for the system's own resizing at every edge; the title bar itself is invisible.
        let panel = NSPanel(contentRect: Self.defaultFrame(),
                            styleMask: [.nonactivatingPanel, .titled, .resizable, .fullSizeContentView],
                            backing: .buffered, defer: false)
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        for button in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] {
            panel.standardWindowButton(button)?.isHidden = true
        }
        panel.title = tr("悬浮字幕", "Floating Subtitles")
        panel.isFloatingPanel = true
        panel.level = .statusBar  // after isFloatingPanel, which sets its own level
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isMovableByWindowBackground = true
        panel.acceptsMouseMovedEvents = true  // for the resize arrows at the edges
        panel.isReleasedWhenClosed = false
        panel.minSize = Self.minimumSize
        let content = FloatingHostingView(rootView: FloatingSubtitlesView(model: model) { [weak self] in self?.hide() })
        content.makeMenu = { [weak self] in self?.contextMenu() ?? NSMenu() }
        content.sizingOptions = []  // the person sizes the window, not the text in it
        panel.contentView = content
        // Remembers where it was put. A saved place on a display no longer connected is ignored.
        if !panel.setFrameUsingName(Self.frameName) || !Self.isOnScreen(panel.frame) {
            panel.setFrame(Self.defaultFrame(), display: false)
        }
        panel.setFrameAutosaveName(Self.frameName)
        return panel
    }

    private static let frameName = "FloatingSubtitles"

    private static func defaultFrame() -> NSRect {
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1280, height: 800)
        let width = screen.width * 0.7
        return NSRect(x: screen.minX + (screen.width - width) / 2, y: screen.minY + 60, width: width, height: defaultHeight)
    }

    private static func isOnScreen(_ frame: NSRect) -> Bool {
        NSScreen.screens.contains { $0.visibleFrame.insetBy(dx: 40, dy: 0).intersects(frame) }
    }
}

/// What the floating window shows: the latest subtitles, the translation large and the original
/// text small above it, with short sentences sharing a line.
struct FloatingSubtitlesView: View {
    let model: AppModel
    let close: () -> Void
    @State private var hovering = false

    static let cornerRadius: CGFloat = 14
    static let sourceSizeRatio = 0.55
    static let rowLimit = 60  // older ones are in the main window

    var body: some View {
        let settings = model.macSettings
        GeometryReader { geometry in
            let rows = self.rows(width: geometry.size.width - 32)
            ScrollView {
                VStack(spacing: settings.floatingFontSize * 0.5) {
                    ForEach(rows.indices, id: \.self) { index in
                        row(rows[index], live: index == rows.count - 1 && !model.liveSource.isEmpty)
                    }
                }
                .frame(maxWidth: .infinity)
                .padding(.horizontal, 16)
            }
            .defaultScrollAnchor(.bottom, for: .initialOffset)
            .defaultScrollAnchor(.bottom, for: .sizeChanges)
            .overlay {
                if rows.isEmpty {
                    Text(message)
                        .font(.system(size: settings.floatingFontSize * Self.sourceSizeRatio))
                        .foregroundStyle(.white.opacity(0.7))
                        .multilineTextAlignment(.center)
                        .padding(.horizontal)
                }
            }
        }
        .padding(.top, 18)  // the strip above the text is where the window is dragged
        .padding(.bottom, 8)
        .background {
            RoundedRectangle(cornerRadius: Self.cornerRadius)
                .fill(.black.opacity(settings.floatingOpacity))
                .gesture(WindowDragGesture())
        }
        .overlay(alignment: .top) {
            Capsule()
                .fill(.white.opacity(0.35))
                .frame(width: 48, height: 4)
                .padding(.top, 7)
                .gesture(WindowDragGesture())
        }
        .overlay(alignment: .topTrailing) {
            if hovering { closeButton }
        }
        .onHover { hovering = $0 }
        .preferredColorScheme(.dark)
    }

    private var showingSource: Bool {
        // Without translation, the original text is all there is to show.
        model.settings.showSource || !model.settings.translate
    }

    private func rows(width: CGFloat) -> [SubtitleRow] {
        let fitsWindow = Int(width / (model.macSettings.floatingFontSize / 2))
        let finished = model.subtitles.suffix(Self.rowLimit).map { SubtitleRow(source: $0.source, translation: $0.translation) }
        var rows = mergeShortRows(Array(finished), limit: min(shortLineColumns, fitsWindow),
                                  translating: model.settings.translate, showSource: showingSource)
        if !model.liveSource.isEmpty {
            rows.append(SubtitleRow(source: model.liveSource, translation: model.liveTranslation))
        }
        return rows
    }

    private func row(_ row: SubtitleRow, live: Bool) -> some View {
        let size = model.macSettings.floatingFontSize
        return VStack(spacing: 2) {
            if showingSource || row.translation.isEmpty {
                Text(row.source)
                    .font(.system(size: (size * Self.sourceSizeRatio).rounded()))
                    .foregroundStyle(Color(white: 0.8))
            }
            if !row.translation.isEmpty {
                Text(row.translation)
                    .font(.system(size: size))
                    .foregroundStyle(model.macSettings.floatingColor.color)
            }
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: .infinity)
        .opacity(live ? 0.85 : 1)
        // Keeps the text readable when the background is nearly transparent.
        .shadow(color: .black.opacity(0.9), radius: 1.5, y: 1)
    }

    private var message: String {
        switch model.status {
        case .idle: return tr("已停止。在 LiveTrans 主窗口点“开始听”。", "Stopped. Click Start Listening in the LiveTrans window.")
        case .loading(_, let text): return text
        case .listening: return model.modelLoading ? tr("模型加载中…", "Loading the model…") : tr("正在听…", "Listening…")
        }
    }

    /// A round cross like the one on a notification, there only while the mouse is on the window.
    private var closeButton: some View {
        Button(action: close) {
            Image(systemName: "xmark")
                .font(.system(size: 7, weight: .bold))
                .foregroundStyle(.white)
                .frame(width: 16, height: 16)
                .background(Circle().fill(Color(white: 0.5).opacity(0.7)))
        }
        .buttonStyle(.plain)
        .padding(.top, 4)
        .padding(.trailing, 8)
        .help(tr("关闭悬浮字幕", "Close Floating Subtitles"))
        .accessibilityLabel(tr("关闭悬浮字幕", "Close Floating Subtitles"))
    }
}

/// The floating window's right-click menu: everything needed while watching, as in the earlier
/// LiveTrans, without going back to the main window.
extension FloatingPanel {
    /// The right-click menu. SwiftUI's own context menu never appears here: it waits for the
    /// window to become key, which this panel avoids so that the video keeps the focus.
    func contextMenu() -> NSMenu {
        let model = self.model, settings = model.macSettings, shared = model.settings
        let menu = NSMenu()
        menu.autoenablesItems = false

        if let status = statusLine {
            let item = NSMenuItem(title: status, action: nil, keyEquivalent: "")
            item.isEnabled = false
            menu.addItem(item)
            menu.addItem(.separator())
        }

        let listening = model.status == .listening
        let start = ClosureMenuItem(listening ? tr("停止", "Stop") : tr("开始听", "Start Listening")) {
            Task { await model.toggleListening() }
        }
        start.isEnabled = !model.isLoading && (listening || !shared.needsDownloadConfirmation)
        menu.addItem(start)

        menu.addItem(header(tr("听什么", "Listen To")))
        menu.addItem(submenu(tr("声音来源", "Sound"), AudioSource.allCases.map { source in
            ClosureMenuItem(source.name, checked: settings.audioSource == source) {
                settings.audioSource = source
                Self.restartIfListening(model)
            }
        }))
        menu.addItem(submenu(tr("识别模型", "Recognition Model"), SpeechModel.sizes(for: shared.speechEngine).map { size in
            ClosureMenuItem(size.name, checked: shared.speechModel.size == size) {
                shared.speechSize = size
                Self.restartIfListening(model)
            }
        }))
        menu.addItem(submenu(tr("运行在", "Runs On"), SpeechModel.Engine.allCases.map { engine in
            let item = ClosureMenuItem(engine.name, checked: shared.speechModel.engine == engine) {
                shared.speechEngine = engine
                Self.restartIfListening(model)
            }
            item.isEnabled = !SpeechModel.sizes(for: engine).isEmpty
            return item
        }))

        menu.addItem(header(tr("翻译", "Translation")))
        menu.addItem(ClosureMenuItem(tr("翻译字幕", "Translate Subtitles"), checked: shared.translate) {
            Task { await model.setTranslate(!shared.translate) }
        })
        let whileSpeaking = ClosureMenuItem(tr("边说边翻译", "Translate While Speaking"), checked: shared.translateWhileSpeaking) {
            shared.translateWhileSpeaking.toggle()
        }
        whileSpeaking.isEnabled = shared.translate
        menu.addItem(whileSpeaking)
        menu.addItem(submenu(tr("说话的语言", "Speech"), Settings.sourceLanguages.map { language in
            ClosureMenuItem(language.name, checked: shared.sourceLanguage == language.value) { shared.sourceLanguage = language.value }
        }))
        let target = submenu(tr("翻译成", "Translate Into"), Settings.targetLanguages.map { language in
            ClosureMenuItem(language.name, checked: shared.targetLanguage == language.value) { shared.targetLanguage = language.value }
        })
        target.isEnabled = shared.translate
        menu.addItem(target)

        menu.addItem(header(tr("字幕", "Subtitles")))
        menu.addItem(ClosureMenuItem(tr("显示原文", "Show Original Text"), checked: shared.showSource) {
            shared.showSource.toggle()
        })
        menu.addItem(submenu(tr("背景透明度", "Background Opacity"), MacSettings.opacities.map { option in
            ClosureMenuItem(option.name, checked: settings.floatingOpacity == option.value) { settings.floatingOpacity = option.value }
        }))
        menu.addItem(submenu(tr("字号", "Font Size"), MacSettings.fontSizes.map { option in
            ClosureMenuItem(option.name, checked: settings.floatingFontSize == option.value) { settings.floatingFontSize = option.value }
        }))
        menu.addItem(submenu(tr("文字颜色", "Text Color"), SubtitleColor.allCases.map { color in
            ClosureMenuItem(color.name, checked: settings.floatingColor == color) { settings.floatingColor = color }
        }))
        let newSession = ClosureMenuItem(tr("新会话（清空字幕）", "New Session (Clear Subtitles)")) {
            Task { await model.newSession() }
        }
        newSession.isEnabled = !model.subtitles.isEmpty
        menu.addItem(newSession)
        let copy = ClosureMenuItem(tr("复制全部字幕", "Copy All Subtitles")) { copyToClipboard(model.current.allText) }
        copy.isEnabled = !model.subtitles.isEmpty
        menu.addItem(copy)
        menu.addItem(ClosureMenuItem(tr("恢复默认位置和大小", "Reset Position and Size")) { [weak self] in self?.resetFrame() })

        menu.addItem(.separator())
        menu.addItem(ClosureMenuItem(tr("打开主窗口", "Open Main Window")) { Self.showMainWindow() })
        menu.addItem(ClosureMenuItem(tr("设置…", "Settings…")) {
            NSApp.activate()
            NSApp.sendAction(Selector(("showSettingsWindow:")), to: nil, from: nil)
        })
        menu.addItem(ClosureMenuItem(tr("关闭悬浮字幕", "Close Floating Subtitles")) { [weak self] in self?.hide() })
        menu.addItem(ClosureMenuItem(tr("退出 LiveTrans", "Quit LiveTrans")) { NSApp.terminate(nil) })
        return menu
    }

    /// What is going on, as the first line of the menu.
    private var statusLine: String? {
        if let notice = model.notice { return notice }
        switch model.status {
        case .idle: return tr("未在听", "Not listening")
        case .loading(_, let message): return message
        case .listening:
            let source = model.macSettings.audioSource.name
            return model.settings.translate ? tr("正在听\(source)并翻译", "Listening to \(source), translating")
                                            : tr("正在听\(source)", "Listening to \(source)")
        }
    }

    /// The sound and the model are set up when listening starts, so a change starts it again.
    private static func restartIfListening(_ model: AppModel) {
        guard model.status == .listening else { return }
        Task {
            await model.stop()
            await model.start()
        }
    }

    private static func showMainWindow() {
        NSApp.activate()
        if let window = NSApp.windows.first(where: { $0.identifier?.rawValue.hasPrefix("main") == true || $0.title == "LiveTrans" }) {
            window.makeKeyAndOrderFront(nil)
        }
    }

    private func header(_ title: String) -> NSMenuItem {
        NSMenuItem.sectionHeader(title: title)
    }

    private func submenu(_ title: String, _ items: [NSMenuItem]) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        let menu = NSMenu(title: title)
        items.forEach(menu.addItem)
        item.submenu = menu
        return item
    }
}

/// How close to the edge of the floating window the pointer resizes it.
private let floatingEdgeReach: CGFloat = 8

struct FloatingEdges: OptionSet {
    let rawValue: Int
    static let left = FloatingEdges(rawValue: 1), right = FloatingEdges(rawValue: 2)
    static let bottom = FloatingEdges(rawValue: 4), top = FloatingEdges(rawValue: 8)
}

/// Shows the menu on a right click (or Control-click), and resizes from the edges, both without
/// the window becoming key. macOS shows resize arrows only on the active app's windows, and this
/// one stays inactive so that the video keeps the focus, so the edges are tracked here.
final class FloatingHostingView<Content: View>: NSHostingView<Content> {
    var makeMenu: (() -> NSMenu)?
    private var tracking: NSTrackingArea?
    private var showingResizeCursor = false

    typealias Edges = FloatingEdges

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let tracking { removeTrackingArea(tracking) }
        let area = NSTrackingArea(rect: .zero, options: [.mouseMoved, .mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                  owner: self, userInfo: nil)
        addTrackingArea(area)
        tracking = area
    }

    override func mouseMoved(with event: NSEvent) {
        super.mouseMoved(with: event)
        let edges = edges(at: event)
        if edges.isEmpty {
            if showingResizeCursor { NSCursor.arrow.set() }
            showingResizeCursor = false
        } else {
            Self.cursor(for: edges).set()
            showingResizeCursor = true
        }
    }

    override func mouseExited(with event: NSEvent) {
        super.mouseExited(with: event)
        if showingResizeCursor { NSCursor.arrow.set() }
        showingResizeCursor = false
    }

    override func rightMouseDown(with event: NSEvent) {
        guard let menu = makeMenu?() else { return super.rightMouseDown(with: event) }
        NSMenu.popUpContextMenu(menu, with: event, for: self)
    }

    override func mouseDown(with event: NSEvent) {
        if event.modifierFlags.contains(.control) { return rightMouseDown(with: event) }
        let edges = edges(at: event)
        if edges.isEmpty { super.mouseDown(with: event) } else { resize(from: event, edges: edges) }
    }

    /// The window edges within reach of the pointer, in window coordinates (y grows upwards).
    private func edges(at event: NSEvent) -> Edges {
        guard let window else { return [] }
        let point = event.locationInWindow, size = window.frame.size, reach = floatingEdgeReach
        var edges: Edges = []
        if point.x < reach { edges.insert(.left) }
        if point.x > size.width - reach { edges.insert(.right) }
        if point.y < reach { edges.insert(.bottom) }
        if point.y > size.height - reach { edges.insert(.top) }
        return edges
    }

    /// Follows the drag until the button comes up, keeping the opposite edges where they were.
    private func resize(from event: NSEvent, edges: Edges) {
        guard let window else { return }
        let start = NSEvent.mouseLocation, startFrame = window.frame
        let minimum = window.minSize
        while let next = window.nextEvent(matching: [.leftMouseDragged, .leftMouseUp]), next.type == .leftMouseDragged {
            let now = NSEvent.mouseLocation
            let dx = now.x - start.x, dy = now.y - start.y
            var frame = startFrame
            if edges.contains(.right) { frame.size.width = max(minimum.width, startFrame.width + dx) }
            if edges.contains(.left) {
                frame.size.width = max(minimum.width, startFrame.width - dx)
                frame.origin.x = startFrame.maxX - frame.width
            }
            if edges.contains(.top) { frame.size.height = max(minimum.height, startFrame.height + dy) }
            if edges.contains(.bottom) {
                frame.size.height = max(minimum.height, startFrame.height - dy)
                frame.origin.y = startFrame.maxY - frame.height
            }
            window.setFrame(frame, display: true)
            Self.cursor(for: edges).set()
        }
    }

    private static func cursor(for edges: Edges) -> NSCursor {
        let position: NSCursor.FrameResizePosition
        switch (edges.contains(.left), edges.contains(.right), edges.contains(.top), edges.contains(.bottom)) {
        case (true, _, true, _): position = .topLeft
        case (_, true, true, _): position = .topRight
        case (true, _, _, true): position = .bottomLeft
        case (_, true, _, true): position = .bottomRight
        case (true, _, _, _): position = .left
        case (_, true, _, _): position = .right
        case (_, _, true, _): position = .top
        default: position = .bottom
        }
        return NSCursor.frameResize(position: position, directions: .all)
    }
}

/// A menu item that runs a closure, since NSMenuItem only knows target and action.
final class ClosureMenuItem: NSMenuItem {
    private let run: () -> Void

    init(_ title: String, checked: Bool = false, run: @escaping () -> Void) {
        self.run = run
        super.init(title: title, action: #selector(runClosure), keyEquivalent: "")
        target = self
        state = checked ? .on : .off
    }

    required init(coder: NSCoder) { fatalError("not used") }

    @objc private func runClosure() { run() }
}
