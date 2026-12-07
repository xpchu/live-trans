import AudioCommon
import CoreML
import Foundation
import Qwen3ASR

/// Qwen3-ASR converted for the Neural Engine by `ios/tools/convert_all.py` and published on Hugging Face,
/// one folder per size: encoder.mlmodelc, decoder_part1…N.mlmodelc, embeddings.bin, config.json and the
/// tokenizer. The iPhone and the Mac use the same files, downloaded into the app's own folder; a Mac
/// also uses the copy the earlier, Python LiveTrans converted, so that it is not downloaded again.
enum NeuralEngineModels {
    static func folderName(for size: SpeechModel.Size) -> String {
        size == .small ? "qwen3-asr-0.6b" : "qwen3-asr-1.7b"
    }

    static func repository(for size: SpeechModel.Size) -> String {
        size == .small ? "xpchu/Qwen3-ASR-0.6B-CoreML-ANE" : "xpchu/Qwen3-ASR-1.7B-CoreML-ANE"
    }

    /// What the download weighs, for the question asked before it starts.
    static func downloadSize(for size: SpeechModel.Size) -> String {
        size == .small ? "1.1 GB" : "2.7 GB"
    }

    /// Where they are looked for, in order. The first is where downloads go.
    static var searchedFolders: [URL] {
        #if DEBUG
        // A Debug build's test can download into a folder of its own (-modelsFolder <path>), so
        // that it neither uses nor changes the models the app has.
        if let index = CommandLine.arguments.firstIndex(of: "-modelsFolder"), index + 1 < CommandLine.arguments.count {
            return [URL(fileURLWithPath: CommandLine.arguments[index + 1])]
        }
        #endif
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        #if os(macOS)
        // Named outright rather than by Bundle.main, so that a test run finds the same folder.
        return ["io.github.xpchu.livetrans.mac", "live-trans"].map {
            support.appendingPathComponent($0).appendingPathComponent("ane-models")
        }
        #else
        // Application Support, not Caches: iOS empties caches when storage runs low, and a model
        // that disappears would have to be downloaded again in the middle of a talk.
        return [support.appendingPathComponent("ane-models")]
        #endif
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

    /// Downloads the size into the app's folder, unless a complete copy is already somewhere it looks.
    ///
    /// The files go into a hidden folder beside it first and are moved into place only once all of
    /// them are there, so a download that stops never leaves a model that looks complete. That
    /// folder stays behind when it stops, and the next attempt carries on from it: the library skips
    /// files already whole, resumes large ones from their last chunk and checks each against the
    /// digest Hugging Face publishes. `HF_ENDPOINT` (hf-mirror.com) applies, as to every download.
    @discardableResult
    static func download(_ size: SpeechModel.Size, progress: @escaping @Sendable (Double?, String) -> Void) async throws -> URL {
        if let found = directory(for: size) { return found }
        let fm = FileManager.default
        let root = searchedFolders[0]
        let target = root.appendingPathComponent(folderName(for: size))
        let partial = root.appendingPathComponent(".\(folderName(for: size)).download")
        try fm.createDirectory(at: partial, withIntermediateDirectories: true)
        let message = tr("正在下载语音模型…", "Downloading the speech model…")
        progress(0, message)
        // Not README.md or .gitattributes; the licence and notice go with the weights.
        try await HuggingFaceDownloader.downloadFiles(
            modelId: repository(for: size), to: partial,
            files: ["encoder.mlmodelc/**", "decoder_part*.mlmodelc/**", "embeddings.bin", "config.json",
                    "vocab.json", "merges.txt", "tokenizer_config.json", "LICENSE", "NOTICE"]
        ) { progress($0, message) }
        // A pattern that matches nothing is not an error to the library, so check the result here.
        guard isComplete(partial) else { throw Missing.incompleteDownload(repository(for: size)) }
        // Whatever is in the way is incomplete, or `directory(for:)` would have returned it.
        if fm.fileExists(atPath: target.path) { try fm.removeItem(at: target) }
        try fm.moveItem(at: partial, to: target)
        try? fm.removeItem(at: target.appendingPathComponent(".incomplete"))  // the library's leftovers, if any
        // Downloaded again at will, so it has no place in an iCloud or Time Machine backup.
        var noBackup = URLResourceValues()
        noBackup.isExcludedFromBackup = true
        var excluded = target
        try? excluded.setResourceValues(noBackup)
        #if os(iOS)
        removeEarlierPhoneModel()
        #endif
        return target
    }

    #if os(iOS)
    /// Earlier versions downloaded speech-swift's Core ML encoder and embedding into the app's
    /// caches and bundled a decoder with the app. Nothing reads them now that the converted set is
    /// downloaded whole.
    private static var earlierPhoneModelFolders: [URL] {
        let model = CoreMLASREncoder.defaultModelId
        let cache = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appendingPathComponent("qwen3-speech")
        // speech-swift's two layouts: the flat one it used first, and the Hub's.
        return [cache.appendingPathComponent(HuggingFaceDownloader.sanitizedCacheKey(for: model)),
                cache.appendingPathComponent("models").appendingPathComponent(model)]
    }

    /// Whether this phone still has what an earlier version downloaded, so that the download can
    /// be explained as a one-time replacement.
    static var earlierPhoneModelExists: Bool {
        earlierPhoneModelFolders.contains { FileManager.default.fileExists(atPath: $0.path) }
    }

    private static func removeEarlierPhoneModel() {
        for folder in earlierPhoneModelFolders { try? FileManager.default.removeItem(at: folder) }
    }
    #endif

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
        case incompleteDownload(String)

        var errorDescription: String? {
            switch self {
            case .size(let size):
                let folders = NeuralEngineModels.searchedFolders.map { $0.appendingPathComponent(folderName(for: size)).path }
                return tr("找不到神经网络引擎用的模型，查找过：\(folders.joined(separator: "、"))",
                          "The Neural Engine model was not found. Looked in: \(folders.joined(separator: ", "))")
            case .incompleteDownload(let repository):
                return tr("从 \(repository) 下载的模型不完整，请再试一次。",
                          "The model downloaded from \(repository) is incomplete. Please try again.")
            }
        }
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

/// Qwen3-ASR on the Neural Engine, in either size, from the models `NeuralEngineModels` finds or
/// downloads. What the earlier version's `ane_helper.swift` does, in the app. Nothing touches the GPU.
final class NeuralEngineTranscriber: Transcriber {
    private let features = WhisperFeatureExtractor()
    private let encoder: NeuralEncoder
    private let decoder: NeuralDecoder
    private let tokenizer: Qwen3Tokenizer

    private init(encoder: NeuralEncoder, decoder: NeuralDecoder, tokenizer: Qwen3Tokenizer) {
        self.encoder = encoder
        self.decoder = decoder
        self.tokenizer = tokenizer
    }

    /// `offline` only loads what is here; otherwise a missing model is downloaded first.
    static func load(_ size: SpeechModel.Size, offline: Bool,
                     progress: @escaping @Sendable (Double?, String) -> Void) async throws -> NeuralEngineTranscriber {
        let found = NeuralEngineModels.directory(for: size)
        guard let directory = offline ? found : try await NeuralEngineModels.download(size, progress: progress) else {
            throw NeuralEngineModels.Missing.size(size)
        }
        // The first load compiles the models for the Neural Engine, which can take minutes.
        progress(nil, offline ? tr("正在加载模型…", "Loading the model…") : tr("正在准备神经网络引擎…", "Preparing the Neural Engine…"))
        let config = try NeuralEngineModels.Config.read(from: directory)
        let encoder = try NeuralEncoder(directory: directory, config: config)
        // Mapped, not read: 0.3 to 0.6 GB of which a sentence touches a few rows.
        let table = try Data(contentsOf: directory.appendingPathComponent("embeddings.bin"), options: .alwaysMapped)
        let decoder = try NeuralDecoder(parts: (1...config.parts).map { directory.appendingPathComponent("decoder_part\($0).mlmodelc") },
                                        embeddings: table, shape: config.shape)
        let tokenizer = Qwen3Tokenizer()
        try tokenizer.load(from: directory.appendingPathComponent("vocab.json"))
        return NeuralEngineTranscriber(encoder: encoder, decoder: decoder, tokenizer: tokenizer)
    }

    func transcribe(_ audio: [Float], language: String?) throws -> String {
        let rows = try encoder.encode(features.processRaw(audio, sampleRate: 16000))
        return try decoder.transcribe(audio: rows, language: language, tokenizer: tokenizer)
    }
}
