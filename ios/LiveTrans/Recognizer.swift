import AudioCommon
import CoreML
import Foundation
import Qwen3ASR
import SpeechVAD

/// Which Qwen3-ASR to listen with, and on which chip. The iPhone only has `phone`.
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
            case .large: return tr("1.7B（更准）", "1.7B (more accurate)")
            }
        }
    }

    var engine: Engine
    var size: Size

    static let phone = SpeechModel(engine: .neuralEngine, size: .small)

    /// The sizes that can be chosen. The iPhone bundles a conversion of the 0.6B decoder only; a Mac
    /// has the Neural Engine models the earlier, Python LiveTrans converted, if any (`ConvertedModels`).
    static func sizes(for engine: Engine) -> [Size] {
        guard engine == .neuralEngine else { return Size.allCases }
        #if os(macOS)
        return Size.allCases.filter { NeuralEngineModels.directory(for: $0) != nil }
        #else
        return [.small]
        #endif
    }

    /// Names the model in the record of downloaded ones.
    var key: String { "\(engine.rawValue)-\(size.rawValue)" }

    /// speech-swift's MLX bundles: its own defaults for each size.
    var mlxModelID: String {
        size == .small ? "aufklarer/Qwen3-ASR-0.6B-MLX-4bit" : "aufklarer/Qwen3-ASR-1.7B-MLX-8bit"
    }

    /// Whether starting needs a large download, worth asking about first. With the recognition
    /// model already on the Mac only the 2 MB voice detector is missing, and that just downloads.
    var downloadIsLarge: Bool {
        #if os(macOS)
        !foundOnMac
        #else
        true
        #endif
    }

    var downloadMessage: String {
        #if os(iOS)
        tr("首次使用需要下载约 1 GB，建议连接 Wi-Fi。识别在手机上进行，音频不会上传。",
           "The first use downloads about 1 GB, so Wi-Fi is recommended. Recognition runs on this phone and audio is not uploaded.")
        #else
        if foundOnMac {
            // Only Silero VAD, about 2 MB, which the earlier version did not use.
            return tr("识别模型已在这台 Mac 上（旧版 LiveTrans 下载的），只需再下载很小的语音检测模型。识别在这台 Mac 上进行，音频不会上传。",
                      "The recognition model is already on this Mac, from the earlier LiveTrans; only a small voice detection model is downloaded. Recognition runs on this Mac and audio is not uploaded.")
        }
        let amount = size == .small ? "0.7 GB" : "2.5 GB"
        return tr("这个模型需要先下载约 \(amount)。识别在这台 Mac 上进行，音频不会上传。",
                  "This model downloads about \(amount) first. Recognition runs on this Mac and audio is not uploaded.")
        #endif
    }

    #if os(macOS)
    /// Whether the recognition model is already on this Mac, so that only Silero VAD may need
    /// downloading: the Neural Engine models when found, the GPU's when the earlier version's MLX
    /// download can be reused.
    var foundOnMac: Bool {
        engine == .neuralEngine ? NeuralEngineModels.directory(for: size) != nil : ReusedMLXModel.directory(for: size) != nil
    }
    #endif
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
            #if os(macOS)
            transcriber = try await MacNeuralEngineTranscriber.load(model.size, progress: progress)
            #else
            transcriber = try await NeuralEngineTranscriber.load(offline: offline, progress: progress)
            #endif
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

#if os(iOS)
/// Qwen3-ASR 0.6B on the Neural Engine through Core ML. The mel features, encoder, embedding and
/// tokenizer come from speech-swift's download; the text decoder is our own conversion
/// (`NeuralDecoder`), bundled with the app, which generates each token about 3 times faster.
final class NeuralEngineTranscriber: Transcriber {
    private let features = WhisperFeatureExtractor()
    private let encoder: CoreMLASREncoder
    private let decoder: NeuralDecoder
    private let tokenizer: Qwen3Tokenizer

    private init(encoder: CoreMLASREncoder, decoder: NeuralDecoder, tokenizer: Qwen3Tokenizer) {
        self.encoder = encoder
        self.decoder = decoder
        self.tokenizer = tokenizer
    }

    static func load(offline: Bool, progress: @escaping @Sendable (Double?, String) -> Void) async throws -> NeuralEngineTranscriber {
        let directory = offline
            ? try HuggingFaceDownloader.getCacheDirectory(for: CoreMLASREncoder.defaultModelId)
            : try await downloadModel(progress: progress)
        // The first load compiles the models for the Neural Engine, which can take minutes.
        progress(nil, offline ? tr("正在加载模型…", "Loading the model…") : tr("正在准备神经网络引擎…", "Preparing the Neural Engine…"))
        let encoder = try CoreMLASREncoder.load(from: directory, computeUnits: .cpuAndNeuralEngine)
        guard let bundled = Bundle.main.url(forResource: "NeuralDecoder", withExtension: nil) else {
            throw CocoaError(.fileNoSuchFile)
        }
        let decoder = try NeuralDecoder(decoderDirectory: bundled, embeddingDirectory: directory)
        let tokenizer = Qwen3Tokenizer()
        try tokenizer.load(from: directory.appendingPathComponent("vocab.json"))
        return NeuralEngineTranscriber(encoder: encoder, decoder: decoder, tokenizer: tokenizer)
    }

    /// Fetches only what is used. Left to itself, the library also downloads 708 MB of MLX weights
    /// from the repository that holds the tokenizer, so the files go in one folder and it loads
    /// them from there without going online.
    private static func downloadModel(progress: @escaping @Sendable (Double?, String) -> Void) async throws -> URL {
        let message = tr("正在下载语音模型…", "Downloading the speech model…")
        let model = CoreMLASREncoder.defaultModelId
        let directory = try HuggingFaceDownloader.getCacheDirectory(for: model)
        try await HuggingFaceDownloader.downloadFiles(
            modelId: model, to: directory,
            files: ["encoder.mlmodelc/**", "embedding.mlmodelc/**", "config.json"]
        ) { progress($0 * 0.95, message) }
        try await HuggingFaceDownloader.downloadFiles(
            modelId: "aufklarer/Qwen3-ASR-0.6B-MLX-4bit", to: directory,
            files: ["vocab.json", "merges.txt", "tokenizer_config.json"]
        ) { progress(0.95 + $0 * 0.05, message) }
        return directory
    }

    func transcribe(_ audio: [Float], language: String?) throws -> String {
        let mel = features.processRaw(audio, sampleRate: 16000)
        let encoded = try encoder.encode(melData: mel.data, melBins: mel.melBins, timeFrames: mel.timeFrames)
        let rows = (0..<encoded.outputLength).map { decoder.row(encoded.embeddings, $0) }
        return try decoder.transcribe(audio: rows, language: language, tokenizer: tokenizer)
    }
}
#endif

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
