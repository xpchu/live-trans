import AudioCommon
import Foundation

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
