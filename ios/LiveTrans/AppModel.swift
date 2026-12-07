import AVFoundation
import Foundation
import LiveTransCore
import Observation
#if os(iOS)
import UIKit
#else
import AppKit
#endif

/// Tells recognition that nobody is waiting for its intermediate results any more.
final class StopFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var stopped = false

    var isSet: Bool { lock.withLock { stopped } }
    func set() { lock.withLock { stopped = true } }
}

@MainActor
@Observable
final class AppModel {
    enum Status: Equatable {
        case idle
        case loading(progress: Double?, message: String)  // no progress when there is no telling
        case listening
    }

    let settings = Settings()
    private(set) var status = Status.idle
    private(set) var sessions: [Session]
    private(set) var currentID: UUID
    private var listeningID: UUID?  // the session new subtitles go to
    private var liveText = ""
    private var liveTranslationText = ""
    private(set) var modelLoading = false  // already listening, with the audio waiting for the model
    var notice: String?

    private static let rowLimit = 2000
    private let store: SessionStore
    private var unsaved = Set<UUID>()
    private var saving: Task<Void, Never>?
    private var recognizer: Recognizer?
    private var preloading: (model: SpeechModel, task: Task<Recognizer?, Never>)?
    private var capture: AudioInput?
    private var translator: Translator?
    private var processing: Task<Void, Never>?
    private var display: Task<Void, Never>?
    private var stopFlag = StopFlag()
    private var finishing: Task<Void, Never>?  // what was heard before Stop, on its way to the screen
    private var interruption: NSObjectProtocol?
    #if os(macOS)
    let macSettings = MacSettings()
    private var awake: NSObjectProtocol?  // keeps the Mac from sleeping while it listens
    #endif
    #if os(iOS)
    @ObservationIgnored let floating = FloatingSubtitles()
    #endif

    init() {
        untranslatedMark = tr("[未翻译]", "[not translated]")
        // The version number stays the same between test builds, so this goes by the program itself.
        if let executable = Bundle.main.executableURL,
           let built = (try? executable.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate {
            CompiledModelCache.clearIfBuildChanged(
                cachesDirectory: URL.cachesDirectory, bundleIdentifier: Bundle.main.bundleIdentifier ?? "",
                build: "\(Bundle.main.infoDictionary?["CFBundleShortVersionString"] ?? "")-\(built.timeIntervalSince1970)")
        }
        #if os(macOS)
        // Outside a sandbox this folder is shared by every app, so the app's own goes in between.
        let support = URL.applicationSupportDirectory.appendingPathComponent(Bundle.main.bundleIdentifier ?? "LiveTrans", isDirectory: true)
        #else
        let support = URL.applicationSupportDirectory
        #endif
        let folder = support.appendingPathComponent("sessions", isDirectory: true)
        let store = SessionStore(directory: folder)
        self.store = store
        // A session is only saved once it has subtitles, so there are no empty ones to tidy up.
        var sessions = store.load()
        if sessions.isEmpty { sessions = [Session()] }
        self.sessions = sessions
        self.currentID = sessions[0].id
        #if os(iOS)
        floating.closedInBackground = { [weak self] in Task { await self?.stop() } }
        followFloatingContent()
        #else
        NotificationCenter.default.addObserver(forName: NSApplication.willTerminateNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.saveNow() }
        }
        #endif
    }

    // MARK: - What the screen shows

    var current: Session { sessions.first { $0.id == currentID } ?? sessions[0] }
    var subtitles: [Subtitle] { current.subtitles }
    var liveSource: String { listeningID == currentID ? liveText : "" }
    var liveTranslation: String { listeningID == currentID ? liveTranslationText : "" }

    var isLoading: Bool {
        if case .loading = status { return true }
        return false
    }

    // MARK: - Floating subtitles

    #if os(iOS)
    /// The latest few subtitles, which is all the floating window has room for.
    var floatingContent: FloatingSubtitles.Content {
        var lines = subtitles.suffix(3).map { FloatingSubtitles.Line(source: $0.source, translation: $0.translation) }
        if !liveSource.isEmpty { lines.append(.init(source: liveSource, translation: liveTranslation)) }
        let message: String
        switch status {
        case .idle: message = tr("已停止。回到 LiveTrans 点“开始听”。", "Stopped. Return to LiveTrans and tap Start Listening.")
        case .loading(_, let text): message = text
        case .listening: message = modelLoading ? tr("模型加载中…", "Loading the model…") : tr("正在听…", "Listening…")
        }
        return .init(lines: lines, message: message, showSource: settings.showSource)
    }

    /// Redraws the window whenever what it shows changes, also while the app is in the background,
    /// where SwiftUI does not update anything.
    private func followFloatingContent() {
        let content = withObservationTracking { floatingContent } onChange: { [weak self] in
            Task { @MainActor in self?.followFloatingContent() }
        }
        floating.show(content)
    }

    /// Starts listening if need be, then floats the subtitles above other apps.
    func showFloating() async {
        if status == .idle { await start() }
        guard status != .idle else { return }
        floating.show(floatingContent)
        floating.start()
    }

    /// Listening carries on in the background only while the subtitles float, since nobody
    /// would see them otherwise. The window may still be on its way when this is called.
    func enteredBackground() async {
        saveNow()
        try? await Task.sleep(for: .seconds(1.5))
        if UIApplication.shared.applicationState == .background, !floating.isActive { await stop() }
    }
    #endif

    // MARK: - Sessions

    /// Carries on listening, since this is how to start afresh when the topic changes.
    func newSession() async {
        if current.subtitles.isEmpty { return }
        let wasListening = status == .listening
        await stop()
        let session = Session()
        sessions.insert(session, at: 0)
        currentID = session.id
        if wasListening { await start() }
    }

    /// Stops listening, so that opening an old session to read it doesn't add to it.
    func open(_ id: UUID) async {
        guard id != currentID else { return }
        await stop()
        dropIfEmpty(currentID)
        currentID = id
    }

    func delete(_ id: UUID) async {
        if id == listeningID { await stop() }
        sessions.removeAll { $0.id == id }
        unsaved.remove(id)
        store.delete(id)
        if sessions.isEmpty { sessions = [Session()] }
        if id == currentID { currentID = sessions[0].id }
    }

    func rename(_ id: UUID, to title: String) {
        guard let index = sessions.firstIndex(where: { $0.id == id }) else { return }
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        sessions[index].customTitle = trimmed.isEmpty ? nil : trimmed
        changed(id)
    }

    private func dropIfEmpty(_ id: UUID) {
        if sessions.first(where: { $0.id == id })?.subtitles.isEmpty == true {
            sessions.removeAll { $0.id == id }
        }
    }

    private func changed(_ id: UUID) {
        unsaved.insert(id)
        saving?.cancel()
        saving = Task { [weak self] in
            try? await Task.sleep(for: .seconds(1))
            guard !Task.isCancelled else { return }
            self?.saveNow()
        }
    }

    /// Also called when the app goes to the background, where it may never run again.
    func saveNow() {
        for id in unsaved {
            guard let session = sessions.first(where: { $0.id == id }) else { continue }
            do {
                try store.save(session)
            } catch {
                notice = tr("无法保存会话：\(error.localizedDescription)", "Could not save the session: \(error.localizedDescription)")
            }
        }
        unsaved = []
    }

    // MARK: - Listening

    func toggleListening() async {
        switch status {
        case .idle: await start()
        case .listening: await stop()
        case .loading: break
        }
    }

    func start() async {
        guard status == .idle else { return }
        notice = nil
        if usesMicrophone, !(await microphoneAllowed()) {
            #if os(iOS)
            notice = tr("没有麦克风权限，请在“设置 > 隐私与安全性 > 麦克风”里允许。",
                        "Allow the microphone in Settings > Privacy & Security > Microphone.")
            #else
            notice = tr("没有麦克风权限，请在“系统设置 > 隐私与安全性 > 麦克风”里允许 LiveTrans。",
                        "Allow LiveTrans in System Settings > Privacy & Security > Microphone.")
            #endif
            return
        }
        status = .loading(progress: nil, message: tr("正在加载模型…", "Loading the model…"))
        setScreenStaysOn(true)
        await finishing?.value
        finishing = nil
        do {
            // A model on the phone takes seconds to load, but there is no need to wait for it:
            // the microphone starts now and the audio queues up. A download has to come first.
            let speechModel = settings.speechModel
            if self.recognizer?.model != speechModel { self.recognizer = nil }
            var recognizer = self.recognizer
            if !settings.modelReady {
                recognizer = try await Recognizer.download(speechModel, useChinaMirror: settings.useChinaMirror) { [weak self] progress, message in
                    Task { @MainActor in
                        guard let self, case .loading = self.status else { return }
                        self.status = .loading(progress: progress, message: message)
                    }
                }
                self.recognizer = recognizer
                settings.modelReady = true
            }
            let translator = try await makeTranslator()
            self.translator = translator
            let (capture, blocks) = try startCapture()
            self.capture = capture
            watchForInterruptions()
            status = .listening
            listeningID = currentID
            let session = currentID
            if recognizer == nil {
                modelLoading = true
                recognizer = await localRecognizer(speechModel)
                modelLoading = false
                guard self.capture === capture else { return }  // stopped in the meantime
            }
            guard let recognizer else {
                await stop()
                // iOS can clear the cache that holds the model when storage runs low.
                settings.modelReady = false
                #if os(iOS)
                notice = tr("语音模型已不在手机上，再点一次“开始听”可以重新下载。",
                            "The speech model is no longer on this phone. Tap Start Listening again to download it.")
                #else
                notice = tr("找不到下载好的语音模型，再点一次“开始听”可以重新下载。",
                            "The speech model could not be found. Click Start Listening again to download it.")
                #endif
                return
            }
            run(blocks, session: session, recognizer: recognizer)
        } catch {
            notice = tr("无法开始：\(error.localizedDescription)", "Could not start: \(error.localizedDescription)")
            capture?.stop()
            capture = nil
            translator = nil
            status = .idle
            setScreenStaysOn(false)
        }
    }

    func stop() async {
        guard status == .listening else { return }
        stopFlag.set()
        capture?.stop()  // ends the stream of audio, which ends `processing`
        capture = nil
        if let interruption { NotificationCenter.default.removeObserver(interruption) }
        interruption = nil
        status = .idle
        setScreenStaysOn(false)
        // The button responds now. What was already heard appears when it is ready.
        let (processing, display, translator) = (self.processing, self.display, self.translator)
        self.processing = nil
        self.display = nil
        self.translator = nil
        finishing = Task {
            await processing?.value
            await display?.value
            listeningID = nil
            liveText = ""
            liveTranslationText = ""
            await translator?.finish()
            saveNow()
        }
    }

    /// Loading takes seconds, so it happens as the app opens rather than after tapping Start.
    /// Also called when the model is changed in the settings.
    func preload() {
        let model = settings.speechModel
        guard settings.modelReady, recognizer?.model != model, preloading?.model != model, status == .idle else { return }
        recognizer = nil  // another model, which would only take up memory
        preloading = (model, Task.detached { try? await Recognizer.loadLocal(model) })
    }

    /// The model already on this device, using a load in progress if there is one. Never downloads.
    private func localRecognizer(_ model: SpeechModel) async -> Recognizer? {
        if let recognizer, recognizer.model == model { return recognizer }
        let waiting = preloading?.model == model ? preloading!.task : Task.detached { try? await Recognizer.loadLocal(model) }
        preloading = (model, waiting)
        let loaded = await waiting.value
        if preloading?.model == model { preloading = nil }
        recognizer = loaded
        return loaded
    }

    /// Translation on or off, also in the middle of listening. Sentences already sent are still translated.
    func setTranslate(_ on: Bool) async {
        guard settings.translate != on else { return }
        settings.translate = on
        guard status == .listening else { return }
        if on {
            do {
                translator = try await makeTranslator()
            } catch {
                notice = tr("无法开始翻译：\(error.localizedDescription)", "Could not start translating: \(error.localizedDescription)")
            }
        } else if let translator {
            self.translator = nil
            liveTranslationText = ""
            Task { await translator.finish() }
        }
    }

    private func makeTranslator() async throws -> Translator? {
        guard settings.translate else { return nil }
        // Claude can suggest a model once there is a key. If not, the first subtitle reports it.
        if settings.provider == .claude, settings.claudeModel.isEmpty, !settings.claudeKey.isEmpty,
           let models = try? await settings.translationService().listModels(), let choice = defaultModel(models) {
            settings.claudeModel = choice
        }
        return Translator(service: try settings.translationService(), target: settings.targetLanguage,
                          history: current.contextHistory) { [weak self] event in
            await self?.handle(event)
        }
    }

    /// Recognition takes as long as it takes, so it stays away from the main thread. It hands over
    /// only what changed and never waits for the screen, which can be busy with a touch for a while.
    private func run(_ blocks: AsyncStream<[Float]>, session: UUID, recognizer: Recognizer) {
        let language = settings.sourceLanguage.isEmpty ? nil : settings.sourceLanguage
        let translateWhileSpeaking = settings.translateWhileSpeaking
        recognizer.resetVoiceDetection()
        let stopFlag = StopFlag()
        self.stopFlag = stopFlag
        let (updates, screen) = AsyncStream.makeStream(of: SpeechPipeline.Update.self, bufferingPolicy: .unbounded)
        display = Task { [weak self] in
            for await update in updates {
                await self?.show(update.finished, live: update.live, in: session, translateLive: translateWhileSpeaking)
            }
        }
        processing = Task.detached { [weak self] in
            let pipeline = SpeechPipeline(
                probability: { try recognizer.speechProbability($0) },
                transcribe: { try recognizer.transcribe($0, language: language) }
            )
            do {
                var shownLive = ""
                for await block in blocks {
                    // After Stop, the audio still queued is recognized in one go rather than step by step.
                    let update = try pipeline.push(block, decoding: !stopFlag.isSet)
                    if !update.finished.isEmpty || update.live != shownLive {
                        screen.yield(update)
                        shownLive = update.live
                    }
                }
                var last = SpeechPipeline.Update()
                last.finished = try pipeline.close()
                screen.yield(last)
                screen.finish()
            } catch {
                screen.finish()
                await self?.recognitionFailed(error)
            }
        }
    }

    /// Uses the translator of the moment, since translation can be switched on and off while listening.
    private func show(_ finished: [String], live: String, in session: UUID, translateLive: Bool) async {
        let translator = self.translator
        for text in finished {
            // Keep showing the latest partial translation until the final one arrives.
            let subtitle = Subtitle(source: text, translation: liveTranslationText, translating: translator != nil)
            liveTranslationText = ""
            if let index = sessions.firstIndex(where: { $0.id == session }) {
                sessions[index].subtitles.append(subtitle)
                if sessions[index].subtitles.count > Self.rowLimit { sessions[index].subtitles.removeFirst() }
                sessions[index].updatedAt = Date()
                changed(session)
            }
            await translator?.submit(id: subtitle.id, text: text)
        }
        if live != liveText { liveText = live }
        if live.isEmpty { liveTranslationText = "" }
        if translateLive { await translator?.updatePartial(live) }
    }

    private func handle(_ event: Translator.Event) {
        switch event {
        case .partial(let text):
            if !liveText.isEmpty { liveTranslationText = text }
        case .final(let ids, let translation):
            finish(ids, translation: translation)
        case .failed(let ids, let error):
            finish(ids, translation: untranslatedMark)
            notice = describe(error)
        case .problem(let error):
            notice = describe(error)
        }
    }

    /// Merged sentences share one translation, shown under the last of them. The session may no
    /// longer be the one on screen by the time a translation arrives.
    private func finish(_ ids: [UUID], translation: String) {
        guard let last = ids.last,
              let index = sessions.firstIndex(where: { $0.subtitles.contains { $0.id == last } }) else { return }
        for row in sessions[index].subtitles.indices where ids.contains(sessions[index].subtitles[row].id) {
            sessions[index].subtitles[row].translation = sessions[index].subtitles[row].id == last ? translation : ""
            sessions[index].subtitles[row].translating = false
        }
        changed(sessions[index].id)
    }

    /// Called from the task that `stop` waits for, so it must not wait for `stop` itself.
    private func recognitionFailed(_ error: Error) {
        notice = tr("识别出错：\(error.localizedDescription)", "Recognition failed: \(error.localizedDescription)")
        Task { await stop() }
    }

    /// Voice Isolation and the like are the person's choice, made in this system panel. It only
    /// has anything to offer while listening with voice enhancement.
    var canChooseMicrophoneMode: Bool { status == .listening && settings.microphone == .voice }

    func showMicrophoneModes() {
        #if os(iOS)
        AVCaptureDevice.showSystemUserInterface(.microphoneModes)
        #endif
    }

    /// The Mac can listen to the computer's sound alone.
    private var usesMicrophone: Bool {
        #if os(macOS)
        macSettings.audioSource != .computer
        #else
        true
        #endif
    }

    #if os(macOS)
    /// The apps whose sound is heard can change while listening.
    func applyAppChoice() {
        let apps = macSettings.tappedApps
        (capture as? SystemAudioCapture)?.setApps(apps)
        (capture as? MixedAudioInput)?.setApps(apps)
    }
    #endif

    private func startCapture() throws -> (AudioInput, AsyncStream<[Float]>) {
        #if os(macOS)
        return try MacAudio.start(macSettings.audioSource, apps: macSettings.tappedApps)
        #else
        let capture = AudioCapture()
        return (capture, try capture.start(processing: settings.microphone))
        #endif
    }

    private func microphoneAllowed() async -> Bool {
        #if os(iOS)
        await AVAudioApplication.requestRecordPermission()
        #else
        await AVCaptureDevice.requestAccess(for: .audio)
        #endif
    }

    /// A phone call or another app taking the microphone ends listening.
    private func watchForInterruptions() {
        #if os(iOS)
        interruption = NotificationCenter.default.addObserver(
            forName: AVAudioSession.interruptionNotification, object: nil, queue: .main
        ) { [weak self] note in
            guard let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                  AVAudioSession.InterruptionType(rawValue: raw) == .began else { return }
            Task { @MainActor in await self?.stop() }
        }
        #endif
    }

    private func setScreenStaysOn(_ on: Bool) {
        #if os(iOS)
        UIApplication.shared.isIdleTimerDisabled = on
        #else
        // The screen may sleep, but the Mac must keep listening and translating.
        if on, awake == nil {
            awake = ProcessInfo.processInfo.beginActivity(options: [.userInitiated, .idleSystemSleepDisabled],
                                                          reason: tr("正在听并生成字幕", "Listening and making subtitles"))
        } else if !on, let awake {
            ProcessInfo.processInfo.endActivity(awake)
            self.awake = nil
        }
        #endif
    }
}

