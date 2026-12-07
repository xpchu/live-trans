import AudioCommon
import CoreML
import Foundation
import Qwen3ASR

/// The Neural Engine models `ios/tools/convert_all.py` writes, one folder per size: encoder.mlmodelc,
/// decoder_part1…N.mlmodelc, embeddings.bin, config.json and the tokenizer. Nothing publishes them
/// yet, so they are only found, never downloaded: in this app's folder, or where the earlier,
/// Python LiveTrans keeps them.
enum NeuralEngineModels {
    static func folderName(for size: SpeechModel.Size) -> String {
        size == .small ? "qwen3-asr-0.6b" : "qwen3-asr-1.7b"
    }

    /// Where they are looked for, in order.
    static var searchedFolders: [URL] {
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        // Named outright rather than by Bundle.main, so that a test run finds the same folder.
        return ["io.github.xpchu.livetrans.mac", "live-trans"].map {
            support.appendingPathComponent($0).appendingPathComponent("ane-models")
        }
    }

    /// The first complete copy, or nil. Cheap enough for the settings to ask on every redraw.
    static func directory(for size: SpeechModel.Size) -> URL? {
        searchedFolders.map { $0.appendingPathComponent(folderName(for: size)) }.first(where: isComplete)
    }

    private static func isComplete(_ directory: URL) -> Bool {
        guard let config = try? Config.read(from: directory) else { return false }
        let files = ["encoder.mlmodelc", "embeddings.bin", "vocab.json", "merges.txt", "tokenizer_config.json"]
            + (1...config.parts).map { "decoder_part\($0).mlmodelc" }
        return files.allSatisfy { FileManager.default.fileExists(atPath: directory.appendingPathComponent($0).path) }
    }

    /// The sizes the runtime needs, from config.json.
    struct Config: Decodable {
        let hidden_size: Int, head_dim: Int, rope_theta: Double, max_seq: Int, prefill: Int, parts: Int
        let window_frames: Int, chunk_frames: Int, window_tokens: Int, tokens_per_chunk: Int

        static func read(from directory: URL) throws -> Config {
            try JSONDecoder().decode(Config.self, from: Data(contentsOf: directory.appendingPathComponent("config.json")))
        }

        var shape: NeuralDecoder.Shape {
            NeuralDecoder.Shape(hidden: hidden_size, headDim: head_dim, maxSeq: max_seq, prefillSlots: prefill,
                                ropeTheta: Float(rope_theta))
        }
    }

    enum Missing: LocalizedError {
        case size(SpeechModel.Size)

        var errorDescription: String? {
            guard case .size(let size) = self else { return nil }
            let folders = NeuralEngineModels.searchedFolders.map { $0.appendingPathComponent(folderName(for: size)).path }
            return tr("找不到神经网络引擎用的模型，查找过：\(folders.joined(separator: "、"))",
                      "The Neural Engine model was not found. Looked in: \(folders.joined(separator: ", "))")
        }
    }
}

/// The earlier, Python LiveTrans's MLX models (mlx-community's 5-bit conversions), in the Hugging Face
/// cache. speech-swift loads them as they are: the same tensor names and layout as its own bundles,
/// with the number of bits taken from the model ID.
enum ReusedMLXModel {
    static func id(for size: SpeechModel.Size) -> String {
        size == .small ? "mlx-community/Qwen3-ASR-0.6B-5bit" : "mlx-community/Qwen3-ASR-1.7B-5bit"
    }

    /// The snapshot the cache's `main` names, or nil when it is incomplete or absent.
    static func directory(for size: SpeechModel.Size) -> URL? {
        let repo = hubCache.appendingPathComponent("models--" + id(for: size).replacingOccurrences(of: "/", with: "--"))
        guard let revision = try? String(contentsOf: repo.appendingPathComponent("refs/main"), encoding: .utf8) else { return nil }
        let snapshot = repo.appendingPathComponent("snapshots").appendingPathComponent(revision.trimmingCharacters(in: .whitespacesAndNewlines))
        let needed = ["config.json", "vocab.json", "merges.txt", "tokenizer_config.json"]
        guard needed.allSatisfy({ FileManager.default.fileExists(atPath: snapshot.appendingPathComponent($0).path) }),
              HuggingFaceDownloader.weightsExist(in: snapshot) else { return nil }
        return snapshot
    }

    /// Where huggingface_hub keeps its downloads, following its own environment variables.
    private static var hubCache: URL {
        let environment = ProcessInfo.processInfo.environment
        if let cache = environment["HF_HUB_CACHE"], !cache.isEmpty { return URL(fileURLWithPath: cache) }
        if let home = environment["HF_HOME"], !home.isEmpty { return URL(fileURLWithPath: home).appendingPathComponent("hub") }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".cache/huggingface/hub")
    }
}

/// The audio encoder `convert_all.py` writes: one 8 s attention window at a time, as Qwen3-ASR attends.
/// Each window is padded to its full length and the padding masked out.
final class NeuralEncoder {
    private let model: MLModel
    private let config: NeuralEngineModels.Config
    private let mel: MLMultiArray, mask: MLMultiArray

    init(directory: URL, config: NeuralEngineModels.Config) throws {
        model = try NeuralDecoder.loadModel(directory.appendingPathComponent("encoder.mlmodelc"))
        self.config = config
        mel = try MLMultiArray(shape: [1, 1, 128, config.window_frames as NSNumber], dataType: .float16)
        mask = try MLMultiArray(shape: [1, 1, 1, config.window_tokens as NSNumber], dataType: .float16)
    }

    /// `features` is [128][frames]; returns one row per audio token.
    func encode(_ features: MelFeatures) throws -> [[Float16]] {
        let frames = features.timeFrames, window = config.window_frames, hidden = config.hidden_size
        var rows: [[Float16]] = []
        var start = 0
        while start < frames {
            let n = min(window, frames - start)
            let p = mel.dataPointer.assumingMemoryBound(to: Float16.self)
            for bin in 0..<128 {
                for t in 0..<window { p[bin * window + t] = t < n ? Float16(features.data[bin * frames + start + t]) : 0 }
            }
            // Each 100-frame chunk becomes 13 tokens; a partial one, one token per 8 frames, rounded up.
            let valid = (n / config.chunk_frames) * config.tokens_per_chunk + (n % config.chunk_frames + 7) / 8
            let m = mask.dataPointer.assumingMemoryBound(to: Float16.self)
            for i in 0..<config.window_tokens { m[i] = i < valid ? 0 : -10000 }
            let out = try model.prediction(from: MLDictionaryFeatureProvider(dictionary: ["mel": mel, "token_mask": mask]))
                .featureValue(for: "audio_embeddings")!.multiArrayValue!
            let o = out.dataPointer.assumingMemoryBound(to: Float16.self), stride = out.strides[1].intValue
            for i in 0..<valid { rows.append(Array(UnsafeBufferPointer(start: o + i * stride, count: hidden))) }
            start += n
        }
        return rows
    }
}

/// Qwen3-ASR on the Mac's Neural Engine, in either size, from the models `NeuralEngineModels` finds.
/// What the earlier version's `ane_helper.swift` does, in the app.
final class MacNeuralEngineTranscriber: Transcriber {
    private let features = WhisperFeatureExtractor()
    private let encoder: NeuralEncoder
    private let decoder: NeuralDecoder
    private let tokenizer: Qwen3Tokenizer

    private init(encoder: NeuralEncoder, decoder: NeuralDecoder, tokenizer: Qwen3Tokenizer) {
        self.encoder = encoder
        self.decoder = decoder
        self.tokenizer = tokenizer
    }

    static func load(_ size: SpeechModel.Size,
                     progress: @escaping @Sendable (Double?, String) -> Void) async throws -> MacNeuralEngineTranscriber {
        guard let directory = NeuralEngineModels.directory(for: size) else { throw NeuralEngineModels.Missing.size(size) }
        // The first load compiles the models for the Neural Engine, which can take minutes.
        progress(nil, tr("正在准备神经网络引擎…", "Preparing the Neural Engine…"))
        let config = try NeuralEngineModels.Config.read(from: directory)
        let encoder = try NeuralEncoder(directory: directory, config: config)
        // Mapped, not read: 0.3 to 0.6 GB of which a sentence touches a few rows.
        let table = try Data(contentsOf: directory.appendingPathComponent("embeddings.bin"), options: .alwaysMapped)
        let decoder = try NeuralDecoder(parts: (1...config.parts).map { directory.appendingPathComponent("decoder_part\($0).mlmodelc") },
                                        embeddings: .table(table), shape: config.shape)
        let tokenizer = Qwen3Tokenizer()
        try tokenizer.load(from: directory.appendingPathComponent("vocab.json"))
        return MacNeuralEngineTranscriber(encoder: encoder, decoder: decoder, tokenizer: tokenizer)
    }

    func transcribe(_ audio: [Float], language: String?) throws -> String {
        let rows = try encoder.encode(features.processRaw(audio, sampleRate: 16000))
        return try decoder.transcribe(audio: rows, language: language, tokenizer: tokenizer)
    }
}
