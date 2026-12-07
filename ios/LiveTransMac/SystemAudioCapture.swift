@preconcurrency import AVFoundation
import AppKit
import CoreAudio
import LiveTransCore

/// An app that is using audio, for choosing whose sound to hear.
struct AudioApp: Identifiable, Hashable {
    let bundle: String
    let name: String
    let playing: Bool

    var id: String { bundle }
}

/// The computer's sound through a Core Audio process tap (macOS 14.2+). Unlike screen capture,
/// a tap does not make macOS silence notifications, and it hears background processes such as
/// FaceTime's. Hands over blocks of 16 kHz mono samples, like `AudioCapture`.
final class SystemAudioCapture: AudioInput, @unchecked Sendable {
    enum Failure: LocalizedError {
        case coreAudio(String, OSStatus)
        case unsupportedFormat

        var errorDescription: String? {
            switch self {
            case .coreAudio(let what, let status): return tr("\(what)失败（\(status)）", "\(what) failed (\(status))")
            case .unsupportedFormat: return tr("无法读取电脑声音的格式", "The computer's sound is in a format that can't be read")
            }
        }
    }

    private let queue = DispatchQueue(label: "io.github.xpchu.livetrans.audio-tap")
    private var apps: Set<String>?  // changed only on `queue`
    private var tapDescription: CATapDescription?
    private var tap = AudioObjectID(kAudioObjectUnknown)
    private var device = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?
    private var listener: AudioObjectPropertyListenerBlock?
    private var splitter = BlockSplitter()
    private var continuation: AsyncStream<[Float]>.Continuation?

    /// `apps` holds bundle identifiers, or is nil for every app but this one.
    func start(apps: Set<String>?) throws -> AsyncStream<[Float]> {
        self.apps = apps
        let leftOut = [getpid()]
        let description = CATapDescription()
        description.uuid = UUID()
        description.isPrivate = true
        description.isMixdown = true
        description.isMono = false
        description.muteBehavior = .unmuted
        // Start with every app: a tap of apps that are all silent would never start.
        description.isExclusive = true
        description.processes = Self.processesToTap(apps: nil, leftOut: leftOut)
        tapDescription = description
        try check(AudioHardwareCreateProcessTap(description, &tap), tr("创建音频监听", "Creating the audio tap"))

        do {
            var formatAddress = Self.address(kAudioTapPropertyFormat)
            var tapFormat = AudioStreamBasicDescription()
            var formatSize = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
            try check(AudioObjectGetPropertyData(tap, &formatAddress, 0, nil, &formatSize, &tapFormat),
                      tr("读取声音格式", "Reading the sound format"))
            guard let inputFormat = AVAudioFormat(streamDescription: &tapFormat),
                  let outputFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: Double(sampleRate),
                                                   channels: 1, interleaved: false),
                  let converter = AVAudioConverter(from: inputFormat, to: outputFormat)
            else { throw Failure.unsupportedFormat }
            converter.downmix = true

            // A tap is read through a private aggregate device that contains only the tap.
            let aggregate: [String: Any] = [
                kAudioAggregateDeviceNameKey: "LiveTrans",
                kAudioAggregateDeviceUIDKey: UUID().uuidString,
                kAudioAggregateDeviceIsPrivateKey: true,
                kAudioAggregateDeviceTapAutoStartKey: true,
                kAudioAggregateDeviceTapListKey: [
                    [kAudioSubTapUIDKey: description.uuid.uuidString, kAudioSubTapDriftCompensationKey: true]
                ],
            ]
            try check(AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &device),
                      tr("创建聚合设备", "Creating the aggregate device"))

            let (stream, continuation) = AsyncStream.makeStream(of: [Float].self, bufferingPolicy: .unbounded)
            self.continuation = continuation
            try check(AudioDeviceCreateIOProcIDWithBlock(&procID, device, queue) { [weak self] _, inputData, _, _, _ in
                self?.convert(inputData, from: inputFormat, to: outputFormat, with: converter)
            }, tr("读取聚合设备", "Reading the aggregate device"))

            // Follow apps that start, stop or change what they are.
            let listener: AudioObjectPropertyListenerBlock = { [weak self] _, _ in self?.update() }
            var listAddress = Self.address(kAudioHardwarePropertyProcessObjectList)
            AudioObjectAddPropertyListenerBlock(AudioObjectID(kAudioObjectSystemObject), &listAddress, queue, listener)
            self.listener = listener

            try check(AudioDeviceStart(device, procID), tr("开始录制电脑声音", "Starting to record the computer's sound"))
            queue.sync { update() }
            return stream
        } catch {
            stop()
            throw error
        }
    }

    /// Changes whose sound is heard, while listening.
    func setApps(_ apps: Set<String>?) {
        queue.async {
            self.apps = apps
            self.update()
        }
    }

    func stop() {
        if let listener {
            var listAddress = Self.address(kAudioHardwarePropertyProcessObjectList)
            AudioObjectRemovePropertyListenerBlock(AudioObjectID(kAudioObjectSystemObject), &listAddress, queue, listener)
            self.listener = nil
        }
        if device != kAudioObjectUnknown {
            if let procID {
                AudioDeviceStop(device, procID)
                AudioDeviceDestroyIOProcID(device, procID)
            }
            AudioHardwareDestroyAggregateDevice(device)
        }
        if tap != kAudioObjectUnknown { AudioHardwareDestroyProcessTap(tap) }
        procID = nil
        device = AudioObjectID(kAudioObjectUnknown)
        tap = AudioObjectID(kAudioObjectUnknown)
        // Anything the device was still delivering has finished once it is stopped.
        queue.sync {
            continuation?.finish()
            continuation = nil
        }
    }

    // MARK: - On the queue

    /// Points the tap at the processes of the chosen apps, if they changed.
    private func update() {
        guard let tapDescription, tap != kAudioObjectUnknown else { return }
        let processes = Self.processesToTap(apps: apps, leftOut: [getpid()])
        let exclusive = apps == nil
        if processes == tapDescription.processes && exclusive == tapDescription.isExclusive { return }
        tapDescription.processes = processes
        tapDescription.isExclusive = exclusive
        var address = Self.address(kAudioTapPropertyDescription)
        var description = tapDescription
        _ = withUnsafeMutablePointer(to: &description) {
            AudioObjectSetPropertyData(tap, &address, 0, nil, UInt32(MemoryLayout<CATapDescription>.size), $0)
        }
    }

    private func convert(_ inputData: UnsafePointer<AudioBufferList>, from inputFormat: AVAudioFormat,
                         to outputFormat: AVAudioFormat, with converter: AVAudioConverter) {
        guard let input = AVAudioPCMBuffer(pcmFormat: inputFormat, bufferListNoCopy: inputData, deallocator: nil),
              input.frameLength > 0 else { return }
        let capacity = AVAudioFrameCount(Double(input.frameLength) * outputFormat.sampleRate / inputFormat.sampleRate) + 32
        guard let output = AVAudioPCMBuffer(pcmFormat: outputFormat, frameCapacity: capacity) else { return }
        var given = false
        converter.convert(to: output, error: nil) { _, status in
            if given {
                status.pointee = .noDataNow
                return nil
            }
            given = true
            status.pointee = .haveData
            return input
        }
        guard output.frameLength > 0, let samples = output.floatChannelData?[0] else { return }
        for block in splitter.add(UnsafeBufferPointer(start: samples, count: Int(output.frameLength))) {
            continuation?.yield(block)
        }
    }

    private func check(_ status: OSStatus, _ what: String) throws {
        if status != noErr { throw Failure.coreAudio(what, status) }
    }

    // MARK: - Processes and apps

    private static func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                                   mElement: kAudioObjectPropertyElementMain)
    }

    private static func processObjects() -> [AudioObjectID] {
        let system = AudioObjectID(kAudioObjectSystemObject)
        var address = address(kAudioHardwarePropertyProcessObjectList)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(system, &address, 0, nil, &size) == noErr else { return [] }
        var objects = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(system, &address, 0, nil, &size, &objects) == noErr else { return [] }
        return objects
    }

    private static func pid(of object: AudioObjectID) -> pid_t? {
        var address = address(kAudioProcessPropertyPID)
        var pid: pid_t = 0
        var size = UInt32(MemoryLayout<pid_t>.size)
        return AudioObjectGetPropertyData(object, &address, 0, nil, &size, &pid) == noErr ? pid : nil
    }

    private static func isPlaying(_ object: AudioObjectID) -> Bool {
        var address = address(kAudioProcessPropertyIsRunningOutput)
        var running: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        return AudioObjectGetPropertyData(object, &address, 0, nil, &size, &running) == noErr && running != 0
    }

    private static func bundleID(of object: AudioObjectID) -> String? {
        var address = address(kAudioProcessPropertyBundleID)
        var value: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(object, &address, 0, nil, &size, &value) == noErr,
              let id = value?.takeRetainedValue() as String?, !id.isEmpty else { return nil }
        return id
    }

    // Apps play sound through helpers: Chrome's renderers, WebKit's GPU process for Safari.
    // macOS records which app each helper works for, though only through this private call.
    // Without it, a helper only counts if it is an app itself.
    private typealias ResponsibleFor = @convention(c) (pid_t) -> pid_t
    private static let responsibleFor: ResponsibleFor? = dlsym(
        UnsafeMutableRawPointer(bitPattern: -2), "responsibility_get_pid_responsible_for_pid"
    ).map { unsafeBitCast($0, to: ResponsibleFor.self) }

    /// The app a process plays sound for, if it is one the user would recognize.
    private static func owningApp(_ pid: pid_t) -> NSRunningApplication? {
        let owner = responsibleFor?(pid) ?? pid
        for candidate in [owner, pid] {
            if let app = NSRunningApplication(processIdentifier: candidate), app.activationPolicy == .regular,
               app.bundleIdentifier != nil {
                return app
            }
        }
        return nil
    }

    // Call audio is played by a daemon, not by the app showing the call.
    private static let daemonsFor = ["com.apple.FaceTime": ["com.apple.avconferenced"]]

    /// Process objects to tap: those of the chosen apps, or all but `leftOut` when nil.
    private static func processesToTap(apps: Set<String>?, leftOut: [pid_t]) -> [AudioObjectID] {
        processObjects().filter { object in
            guard let pid = pid(of: object) else { return false }
            guard let apps else { return leftOut.contains(pid) }
            if let id = bundleID(of: object), apps.contains(where: { daemonsFor[$0]?.contains(id) ?? false }) {
                return true
            }
            let id = owningApp(pid)?.bundleIdentifier ?? bundleID(of: object)
            return id.map(apps.contains) ?? false
        }
    }

    /// The apps using audio now, by name, without this one.
    static func audioApps() -> [AudioApp] {
        var apps: [String: AudioApp] = [:]
        for object in processObjects() {
            guard let pid = pid(of: object), let app = owningApp(pid), app.processIdentifier != getpid(),
                  let id = app.bundleIdentifier else { continue }
            let playing = isPlaying(object) || (apps[id]?.playing ?? false)
            apps[id] = AudioApp(bundle: id, name: app.localizedName ?? id, playing: playing)
        }
        return apps.values.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }
}

/// Starts listening to what the settings choose.
enum MacAudio {
    static func start(_ source: AudioSource, apps: Set<String>?) throws -> (AudioInput, AsyncStream<[Float]>) {
        switch source {
        case .microphone:
            let microphone = AudioCapture()
            return (microphone, try microphone.start(processing: .standard))
        case .computer:
            let computer = SystemAudioCapture()
            return (computer, try computer.start(apps: apps))
        case .both:
            let mixed = MixedAudioInput()
            return (mixed, try mixed.start(apps: apps))
        }
    }
}

/// The microphone and the computer's sound together, for a call where both sides should be heard.
final class MixedAudioInput: AudioInput, @unchecked Sendable {
    private let microphone = AudioCapture()
    private let computer = SystemAudioCapture()
    private var feeding: [Task<Void, Never>] = []

    func start(apps: Set<String>?) throws -> AsyncStream<[Float]> {
        let fromComputer = try computer.start(apps: apps)
        let fromMicrophone: AsyncStream<[Float]>
        do {
            fromMicrophone = try microphone.start(processing: .standard)
        } catch {
            computer.stop()
            throw error
        }
        let (stream, continuation) = AsyncStream.makeStream(of: [Float].self, bufferingPolicy: .unbounded)
        let mixer = Mixer(continuation)
        feeding = [(fromMicrophone, 0), (fromComputer, 1)].map { blocks, source in
            Task.detached {
                for await block in blocks { mixer.add(block, from: source) }
                mixer.finish()
            }
        }
        return stream
    }

    func setApps(_ apps: Set<String>?) {
        computer.setApps(apps)
    }

    func stop() {
        microphone.stop()
        computer.stop()
    }

    /// The two sources arrive on their own threads.
    private final class Mixer: @unchecked Sendable {
        private let lock = NSLock()
        private var mixer = BlockMixer()
        private let continuation: AsyncStream<[Float]>.Continuation

        init(_ continuation: AsyncStream<[Float]>.Continuation) {
            self.continuation = continuation
        }

        func add(_ block: [Float], from source: Int) {
            lock.withLock {
                for mixed in mixer.add(block, from: source) { continuation.yield(mixed) }
            }
        }

        /// Either source ending ends both, which only happens on Stop.
        func finish() {
            continuation.finish()
        }
    }
}
