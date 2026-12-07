@preconcurrency import AVFoundation
import LiveTransCore

/// How much the system changes the sound before the app gets it.
enum MicrophoneProcessing: String, CaseIterable, Identifiable {
    case standard  // automatic gain, which helps with quiet or distant speech
    case raw  // as close to the microphone as possible, and can be quiet
    case voice  // made for calls: noise reduction, and Voice Isolation can be chosen

    var id: String { rawValue }
    var name: String {
        switch self {
        case .standard: return tr("系统默认", "System Default")
        case .raw: return tr("原始声音", "Raw Sound")
        case .voice: return tr("语音增强", "Voice Enhancement")
        }
    }
}

/// Something listening, which hands over blocks of 16 kHz mono samples until it is stopped.
protocol AudioInput: AnyObject {
    func stop()
}

/// Microphone audio as blocks of 16 kHz mono samples, the size the recognizer expects.
final class AudioCapture: AudioInput, @unchecked Sendable {
    enum Failure: Error { case noMicrophone }

    private let engine = AVAudioEngine()
    private var converter: AVAudioConverter?
    private var pending: [Float] = []
    private var continuation: AsyncStream<[Float]>.Continuation?

    func start(processing: MicrophoneProcessing) throws -> AsyncStream<[Float]> {
        #if os(iOS)
        let session = AVAudioSession.sharedInstance()
        // Music and videos on the phone keep playing, out loud, for the microphone to hear.
        // Recording alone would silence them, and the floating window needs a playback category.
        let options: AVAudioSession.CategoryOptions = [.mixWithOthers, .defaultToSpeaker]
        switch processing {
        case .standard: try session.setCategory(.playAndRecord, mode: .default, options: options.union(.allowBluetoothA2DP))
        case .raw: try session.setCategory(.playAndRecord, mode: .measurement, options: options.union(.allowBluetoothA2DP))
        case .voice: try session.setCategory(.playAndRecord, mode: .voiceChat, options: options.union(.allowBluetoothHFP))
        }
        try session.setActive(true)
        #endif
        let input = engine.inputNode
        #if os(iOS)
        if processing == .voice {
            try input.setVoiceProcessingEnabled(true)
            // A video playing on the phone shouldn't get quieter because the app is listening.
            input.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: false, duckingLevel: .min)
        }
        #endif
        let inputFormat = input.outputFormat(forBus: 0)
        guard inputFormat.sampleRate > 0,
              let target = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: Double(sampleRate), channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: inputFormat, to: target) else {
            throw Failure.noMicrophone
        }
        if inputFormat.channelCount > 1 { converter.channelMap = [0] }
        self.converter = converter
        // Recognition can run behind the microphone for a moment, so nothing is dropped here.
        let (stream, continuation) = AsyncStream.makeStream(of: [Float].self, bufferingPolicy: .unbounded)
        self.continuation = continuation
        input.installTap(onBus: 0, bufferSize: 4096, format: inputFormat) { [weak self] buffer, _ in
            self?.convert(buffer, to: target)
        }
        engine.prepare()
        try engine.start()
        return stream
    }

    private func convert(_ buffer: AVAudioPCMBuffer, to target: AVAudioFormat) {
        let ratio = target.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 32
        guard let converter, let output = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: capacity) else { return }
        var supplied = false
        var error: NSError?
        converter.convert(to: output, error: &error) { _, status in
            if supplied {
                status.pointee = .noDataNow
                return nil
            }
            supplied = true
            status.pointee = .haveData
            return buffer
        }
        guard error == nil, let samples = output.floatChannelData?[0] else { return }
        pending.append(contentsOf: UnsafeBufferPointer(start: samples, count: Int(output.frameLength)))
        var offset = 0
        while pending.count - offset >= blockSize {
            continuation?.yield(Array(pending[offset..<(offset + blockSize)]))
            offset += blockSize
        }
        pending.removeFirst(offset)
    }

    func stop() {
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        continuation?.finish()
        continuation = nil
        pending = []
        #if os(iOS)
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        #endif
    }
}
