import AudioCommon
import CoreML
import Foundation
import Qwen3ASR
import SpeechVAD

/// Qwen3-ASR 0.6B and Silero VAD on the Neural Engine through Core ML. The mel features, encoder,
/// embedding and tokenizer come from speech-swift's download; the text decoder is our own conversion
/// (`NeuralDecoder`), bundled with the app, which generates each token about 3 times faster.
final class Recognizer: @unchecked Sendable {
    private let features = WhisperFeatureExtractor()
    private let encoder: CoreMLASREncoder
    private let decoder: NeuralDecoder
    private let tokenizer: Qwen3Tokenizer
    private let vad: SileroVADModel

    private init(encoder: CoreMLASREncoder, decoder: NeuralDecoder, tokenizer: Qwen3Tokenizer, vad: SileroVADModel) {
        self.encoder = encoder
        self.decoder = decoder
        self.tokenizer = tokenizer
        self.vad = vad
    }

    /// Only what is already on the phone; it never starts a download nobody asked for.
    static func loadLocal() async throws -> Recognizer {
        try await loadDownloaded(offline: true) { _, _ in }
    }

    /// Downloads whatever is missing.
    static func download(useChinaMirror: Bool, progress: @escaping @Sendable (Double?, String) -> Void) async throws -> Recognizer {
        // The library reads this name, the same one Python's huggingface_hub uses.
        if useChinaMirror {
            setenv("HF_ENDPOINT", "https://hf-mirror.com", 1)
        } else {
            unsetenv("HF_ENDPOINT")
        }
        return try await loadDownloaded(offline: false, progress: progress)
    }

    private static func loadDownloaded(offline: Bool, progress: @escaping @Sendable (Double?, String) -> Void) async throws -> Recognizer {
        let vad = try await SileroVADModel.fromPretrained(engine: .coreml, offlineMode: offline)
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
        return Recognizer(encoder: encoder, decoder: decoder, tokenizer: tokenizer, vad: vad)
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

    func speechProbability(_ block: [Float]) throws -> Float {
        try vad.processChunkThrowing(block)
    }

    func resetVoiceDetection() {
        vad.resetState()
    }

    /// The same prompt as the library's `transcribeWithoutMLX`, with our decoder. Nothing touches the GPU.
    func transcribe(_ audio: [Float], language: String?) throws -> String {
        // Core ML hands back autoreleased IOSurface buffers; on a Swift concurrency thread nothing drains
        // them, and they grew by tens of MB per sentence until the system killed the app.
        try autoreleasepool { try transcribeInPool(audio, language: language) }
    }

    private func transcribeInPool(_ audio: [Float], language: String?) throws -> String {
        let mel = features.processRaw(audio, sampleRate: 16000)
        let encoded = try encoder.encode(melData: mel.data, melBins: mel.melBins, timeFrames: mel.timeFrames)
        // <|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|> … <|audio_end|><|im_end|>\n<|im_start|>assistant\n
        let prefix: [Int32] = [151644, 8948, 198, 151645, 198, 151644, 872, 198, 151669]
        var suffix: [Int32] = [151670, 151645, 198, 151644, 77091, 198]
        if let language { suffix += tokenizer.encode("language \(language)").map { Int32($0) } }
        suffix.append(151704)  // <asr_text>

        decoder.reset()
        var rows = try prefix.map { try decoder.embed($0) }
        rows += (0..<encoded.outputLength).map { NeuralDecoder.row(encoded.embeddings, $0) }
        rows += try suffix.map { try decoder.embed($0) }
        var logits = try decoder.prompt(rows)
        var next = NeuralDecoder.argmax(logits)
        if next == NeuralDecoder.imEnd { next = NeuralDecoder.argmax(logits, skipping: NeuralDecoder.imEnd) }
        var generated = [next]
        while next != NeuralDecoder.imEnd, generated.count < 448, rows.count + generated.count < NeuralDecoder.maxSeq {
            try Task.checkCancellation()
            logits = try decoder.step(next)
            next = NeuralDecoder.argmax(logits)
            generated.append(next)
        }
        let text = tokenizer.decode(tokens: generated.filter { $0 != NeuralDecoder.imEnd }.map { Int($0) })
        guard let range = text.range(of: "<asr_text>") else { return text }
        return String(text[range.upperBound...]).trimmingCharacters(in: .whitespaces)
    }
}
