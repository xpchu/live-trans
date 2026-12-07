import AudioCommon
import CoreML
import Foundation
import Qwen3ASR
import SpeechVAD

/// Which Qwen3-ASR to listen with, and on which chip. The iPhone only has the Neural Engine.
struct SpeechModel: Hashable, Sendable {
    enum Engine: String, CaseIterable, Identifiable, Sendable {
        case gpu  // speech-swift's MLX model: fastest on a Mac
        case neuralEngine  // Core ML: slower, but uses about a third of the energy

        var id: String { rawValue }
        var name: String {
            switch self {
            case .gpu: return tr("GPU（MLX）", "GPU (MLX)")
            case .neuralEngine: return tr("神经网络引擎", "Neural Engine")
            }
        }
    }

    enum Size: String, CaseIterable, Identifiable, Sendable {
        case small  // 0.6B
        case large  // 1.7B

        var id: String { rawValue }
        var name: String {
            switch self {
            case .small: return tr("0.6B（更快）", "0.6B (faster)")
            case .large:
                #if os(iOS)
                // A phone feels the difference in speed and storage more than a Mac does.
                return tr("1.7B（更准，但更慢、更大）", "1.7B (more accurate, slower, larger)")
                #else
                return tr("1.7B（更准）", "1.7B (more accurate)")
                #endif
            }
        }
    }

    var engine: Engine
    var size: Size

    static let phone = SpeechModel(engine: .neuralEngine, size: .small)

    /// The sizes that can be chosen. Every size can be downloaded; an iPhone offers the 1.7B only
    /// with 8 GB of memory, which its 2.7 GB of models and the app's own working memory need.
    static func sizes(for engine: Engine) -> [Size] {
        #if os(iOS)
        // An 8 GB iPhone reports a little under 8 GiB; the 6 GB ones about 5.6 GiB.
        return ProcessInfo.processInfo.physicalMemory >= 7 << 30 ? Size.allCases : [.small]
        #else
        return Size.allCases
        #endif
    }

    /// Names the model in the record of downloaded ones.
    var key: String { "\(engine.rawValue)-\(size.rawValue)" }

    /// speech-swift's MLX bundles: its own defaults for each size.
    var mlxModelID: String {
        size == .small ? "aufklarer/Qwen3-ASR-0.6B-MLX-4bit" : "aufklarer/Qwen3-ASR-1.7B-MLX-8bit"
    }

    /// Whether starting needs a large download, worth asking about first. With the recognition
    /// model already here only the 2 MB voice detector may be missing, and that just downloads.
    var downloadIsLarge: Bool { !foundOnDevice }

    /// About how much the recognition model weighs.
    var downloadSize: String {
        switch engine {
        case .neuralEngine: return NeuralEngineModels.downloadSize(for: size)
        case .gpu: return size == .small ? "0.7 GB" : "2.5 GB"
        }
    }

    var downloadMessage: String {
        #if os(iOS)
        if NeuralEngineModels.earlierPhoneModelExists {
            // Updated from a version that bundled half of the model: the other half, already on the
            // phone, does not fit the new one, so the whole model is downloaded once and the old removed.
            return tr("这一版换用了新的语音模型，需要重新下载一次，约 \(downloadSize)，建议连接 Wi-Fi。下载完成后旧模型会被删除。识别在手机上进行，音频不会上传。",
                      "This version uses a new speech model, which is downloaded once (about \(downloadSize)), so Wi-Fi is recommended. The old model is removed afterwards. Recognition runs on this phone and audio is not uploaded.")
        }
        return tr("首次使用需要下载约 \(downloadSize)，建议连接 Wi-Fi。识别在手机上进行，音频不会上传。",
                  "The first use downloads about \(downloadSize), so Wi-Fi is recommended. Recognition runs on this phone and audio is not uploaded.")
        #else
        if foundOnDevice {
            // Only Silero VAD, about 2 MB, which the earlier version did not use.
            return tr("识别模型已在这台 Mac 上，只需再下载很小的语音检测模型。识别在这台 Mac 上进行，音频不会上传。",
                      "The recognition model is already on this Mac; only a small voice detection model is downloaded. Recognition runs on this Mac and audio is not uploaded.")
        }
        return tr("这个模型需要先下载约 \(downloadSize)。识别在这台 Mac 上进行，音频不会上传。",
                  "This model downloads about \(downloadSize) first. Recognition runs on this Mac and audio is not uploaded.")
        #endif
    }

    /// Whether the recognition model is already here, so that only Silero VAD may need downloading:
    /// the Neural Engine models when found, on a Mac the GPU's when the earlier version's MLX
    /// download can be reused.
    var foundOnDevice: Bool {
        switch engine {
        case .neuralEngine: return NeuralEngineModels.directory(for: size) != nil
        case .gpu:
            #if os(macOS)
            return ReusedMLXModel.directory(for: size) != nil
            #else
            return false
            #endif
        }
    }
}

/// Turns a clip of 16 kHz speech into text.
protocol Transcriber: AnyObject {
    func transcribe(_ audio: [Float], language: String?) throws -> String
}

/// Silero VAD on the Neural Engine, and Qwen3-ASR on the chip the settings choose.
final class Recognizer: @unchecked Sendable {
    let model: SpeechModel
    private let transcriber: Transcriber
    private let vad: SileroVADModel

    private init(model: SpeechModel, transcriber: Transcriber, vad: SileroVADModel) {
        self.model = model
        self.transcriber = transcriber
        self.vad = vad
    }

    /// Only what is already on this device; it never starts a download nobody asked for.
    static func loadLocal(_ model: SpeechModel) async throws -> Recognizer {
        try await load(model, offline: true) { _, _ in }
    }

    /// Downloads whatever is missing.
    static func download(_ model: SpeechModel, useChinaMirror: Bool,
                         progress: @escaping @Sendable (Double?, String) -> Void) async throws -> Recognizer {
        // The library reads this name, the same one Python's huggingface_hub uses.
        if useChinaMirror {
            setenv("HF_ENDPOINT", "https://hf-mirror.com", 1)
        } else {
            unsetenv("HF_ENDPOINT")
        }
        return try await load(model, offline: false, progress: progress)
    }

    private static func load(_ model: SpeechModel, offline: Bool,
                             progress: @escaping @Sendable (Double?, String) -> Void) async throws -> Recognizer {
        let vad = try await SileroVADModel.fromPretrained(engine: .coreml, offlineMode: offline)
        let transcriber: Transcriber
        switch model.engine {
        case .neuralEngine:
            transcriber = try await NeuralEngineTranscriber.load(model.size, offline: offline, progress: progress)
        case .gpu:
            #if os(macOS)
            transcriber = try await GPUTranscriber.load(model, offline: offline, progress: progress)
            #else
            throw CocoaError(.featureUnsupported)
            #endif
        }
        return Recognizer(model: model, transcriber: transcriber, vad: vad)
    }

    func speechProbability(_ block: [Float]) throws -> Float {
        try vad.processChunkThrowing(block)
    }

    func resetVoiceDetection() {
        vad.resetState()
    }

    func transcribe(_ audio: [Float], language: String?) throws -> String {
        // Core ML and Metal hand back autoreleased buffers; on a Swift concurrency thread nothing
        // drains them, and they grew by tens of MB per sentence until the system killed the app.
        try autoreleasepool { try transcriber.transcribe(audio, language: language) }
    }
}

#if os(macOS)
/// speech-swift's own MLX Qwen3-ASR on the Mac's GPU, in either size.
final class GPUTranscriber: Transcriber {
    private let model: Qwen3ASRModel

    private init(model: Qwen3ASRModel) {
        self.model = model
    }

    static func load(_ choice: SpeechModel, offline: Bool,
                     progress: @escaping @Sendable (Double?, String) -> Void) async throws -> GPUTranscriber {
        let downloading = tr("正在下载语音模型…", "Downloading the speech model…")
        let loading = tr("正在加载模型…", "Loading the model…")
        // The earlier version's download, read where it is and never updated: nothing is fetched.
        if let reused = ReusedMLXModel.directory(for: choice.size) {
            progress(nil, loading)
            return GPUTranscriber(model: try await Qwen3ASRModel.fromPretrained(
                modelId: ReusedMLXModel.id(for: choice.size), cacheDir: reused, offlineMode: true))
        }
        // The library gives the download the first 80% of its progress.
        let model = try await Qwen3ASRModel.fromPretrained(modelId: choice.mlxModelID, offlineMode: offline) { fraction, _ in
            progress(offline ? nil : fraction, fraction < 0.8 && !offline ? downloading : loading)
        }
        return GPUTranscriber(model: model)
    }

    func transcribe(_ audio: [Float], language: String?) throws -> String {
        try model.transcribeThrowing(audio: audio, sampleRate: 16000, options: Qwen3DecodingOptions(language: language))
            .trimmingCharacters(in: .whitespaces)
    }
}
#endif
