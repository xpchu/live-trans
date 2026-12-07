import LiveTransCore
import SwiftUI

/// The sessions in a sidebar, and the subtitles of the one chosen beside them.
struct MacContentView: View {
    let model: AppModel
    let floating: FloatingPanel
    @State private var confirmingDownload = false
    @State private var selecting: SelectableSubtitle?

    var body: some View {
        NavigationSplitView {
            SessionSidebar(model: model)
                .navigationSplitViewColumnWidth(min: 200, ideal: 240, max: 360)
        } detail: {
            VStack(spacing: 0) {
                SubtitleList(model: model, selecting: $selecting)
                if let notice = model.notice { NoticeBar(model: model, notice: notice) }
                Divider()
                ListeningControls(model: model) { confirmingDownload = true }
            }
            .navigationTitle(model.current.title ?? tr("新会话", "New Session"))
            .navigationSubtitle(statusText)
            .toolbar {
                ToolbarItemGroup(placement: .primaryAction) {
                    Button { floating.toggle() } label: {
                        Label(tr("悬浮字幕", "Floating Subtitles"),
                              systemImage: floating.isShown ? "rectangle.on.rectangle.slash" : "rectangle.on.rectangle")
                    }
                    .help(floating.isShown ? tr("隐藏悬浮字幕", "Hide Floating Subtitles")
                                           : tr("在所有窗口上方显示字幕", "Show subtitles above all windows"))
                    Button { copyToClipboard(model.current.allText) } label: {
                        Label(tr("复制全部字幕", "Copy All Subtitles"), systemImage: "doc.on.doc")
                    }
                    .help(tr("复制全部字幕", "Copy All Subtitles"))
                    .disabled(model.subtitles.isEmpty)
                    // Also in the app menu (⌘,), but people look for it in the window first.
                    SettingsLink {
                        Label(tr("设置", "Settings"), systemImage: "gearshape")
                    }
                    .help(tr("设置", "Settings"))
                }
            }
        }
        .frame(minWidth: 640, minHeight: 400)
        .sheet(item: $selecting) { SelectionSheet(subtitle: $0) }
        .downloadConfirmation($confirmingDownload, model: model)
        .task {
            model.preload()
            floating.restore()
        }
    }

    private var statusText: String {
        switch model.status {
        case .idle: return ""
        case .loading: return tr("准备中…", "Getting ready…")
        case .listening:
            let source = model.macSettings.audioSource.name
            return model.settings.translate ? tr("正在听\(source)并翻译", "Listening to \(source), translating")
                                            : tr("正在听\(source)", "Listening to \(source)")
        }
    }
}

/// The list of conversations, newest first.
struct SessionSidebar: View {
    let model: AppModel
    @State private var renaming: Session?
    @State private var newTitle = ""

    var body: some View {
        List(selection: selection) {
            ForEach(model.sessions) { session in
                row(session)
                    .tag(session.id)
                    .contextMenu {
                        Button(tr("重命名…", "Rename…")) { startRenaming(session) }
                            .disabled(session.subtitles.isEmpty)
                        Button(tr("复制全部字幕", "Copy All Subtitles")) { copyToClipboard(session.allText) }
                            .disabled(session.subtitles.isEmpty)
                        Divider()
                        Button(tr("删除", "Delete"), role: .destructive) { Task { await model.delete(session.id) } }
                    }
            }
        }
        .toolbar {
            ToolbarItem {
                Button { Task { await model.newSession() } } label: {
                    Label(tr("新会话", "New Session"), systemImage: "square.and.pencil")
                }
                .help(tr("新会话", "New Session"))
                .disabled(model.subtitles.isEmpty)
            }
        }
        .alert(tr("重命名会话", "Rename Session"), isPresented: renameShown) {
            TextField(tr("名称", "Name"), text: $newTitle)
            Button(tr("取消", "Cancel"), role: .cancel) {}
            Button(tr("保存", "Save")) {
                if let renaming { model.rename(renaming.id, to: newTitle) }
            }
        }
    }

    /// Choosing another session stops listening, so that reading an old one doesn't add to it.
    private var selection: Binding<UUID?> {
        Binding(get: { model.currentID }, set: { id in
            guard let id else { return }
            Task { await model.open(id) }
        })
    }

    private var renameShown: Binding<Bool> {
        Binding(get: { renaming != nil }, set: { if !$0 { renaming = nil } })
    }

    private func startRenaming(_ session: Session) {
        newTitle = session.title ?? ""
        renaming = session
    }

    private func row(_ session: Session) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(session.title ?? tr("新会话", "New Session"))
                .lineLimit(1)
            Text(session.updatedAt, format: .dateTime.month().day().hour().minute())
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .padding(.vertical, 2)
    }
}
