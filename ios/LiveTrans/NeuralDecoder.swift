import CoreML
import Foundation

/// The Qwen3-ASR 0.6B text decoder converted for the Neural Engine (see `ios/tools/convert_decoder.py`).
/// Each part has two functions sharing one KV cache: `decode` takes 1 position, `prefill` 128.
/// The caller supplies the RoPE tables, the attention mask and a one-hot mask of the cache slots to
/// write, which keeps every operation, the cache update included, on the Neural Engine.
final class NeuralDecoder {
    static let hidden = 1024, headDim = 128, maxSeq = 512, prefillSlots = 128
    static let imEnd: Int32 = 151645

    private let embedding: MLModel
    private let parts: [(decode: MLModel, prefill: MLModel)]
    private var states: [MLState] = []
    private var position = 0
    private let invFreq: [Float] = (0..<headDim / 2).map { 1 / pow(1_000_000, Float(2 * $0) / Float(headDim)) }
    private let one: Inputs, many: Inputs

    /// Input arrays for one function, allocated once and refilled for every call.
    private struct Inputs {
        let slots: Int
        let embeds, cos, sin, mask, write: MLMultiArray
        init(slots: Int) throws {
            func half(_ shape: [Int]) throws -> MLMultiArray { try MLMultiArray(shape: shape.map { $0 as NSNumber }, dataType: .float16) }
            self.slots = slots
            embeds = try half([1, slots, hidden]); cos = try half([1, 1, slots, headDim]); sin = try half([1, 1, slots, headDim])
            mask = try half([1, 1, slots, maxSeq]); write = try half([1, 1, maxSeq, slots])
        }
    }

    /// `decoderDirectory` holds decoder_part1/2.mlmodelc; `embeddingDirectory` holds embedding.mlmodelc.
    init(decoderDirectory: URL, embeddingDirectory: URL) throws {
        func load(_ url: URL, _ function: String? = nil) throws -> MLModel {
            let config = MLModelConfiguration()
            config.computeUnits = .cpuAndNeuralEngine
            config.functionName = function
            return try MLModel(contentsOf: url, configuration: config)
        }
        embedding = try load(embeddingDirectory.appendingPathComponent("embedding.mlmodelc"))
        parts = try ["decoder_part1", "decoder_part2"].map {
            let url = decoderDirectory.appendingPathComponent("\($0).mlmodelc")
            return (try load(url, "decode"), try load(url, "prefill"))
        }
        one = try Inputs(slots: 1)
        many = try Inputs(slots: Self.prefillSlots)
        states = parts.map { $0.decode.makeState() }
    }

    /// Starts a new sequence in the same cache: slots past `position` are masked out and overwritten
    /// before they are read, so clearing them, or allocating a fresh 56 MB state, is unnecessary.
    func reset() {
        position = 0
    }

    func embed(_ token: Int32) throws -> [Float16] {
        let id = try MLMultiArray(shape: [1, 1], dataType: .int32)
        id[0] = NSNumber(value: token)
        let out = try embedding.prediction(from: MLDictionaryFeatureProvider(dictionary: ["token_id": MLFeatureValue(multiArray: id)]))
        return Self.row(out.featureValue(for: "embedding")!.multiArrayValue!, 0)
    }

    /// Row `index` of a [1, N, hidden] array as float16, whatever its type and strides.
    static func row(_ array: MLMultiArray, _ index: Int) -> [Float16] {
        let stride = array.strides[array.strides.count - 2].intValue
        if array.dataType == .float16 {
            let p = array.dataPointer.assumingMemoryBound(to: Float16.self)
            return (0..<hidden).map { p[index * stride + $0] }
        }
        let p = array.dataPointer.assumingMemoryBound(to: Float.self)
        return (0..<hidden).map { Float16(p[index * stride + $0]) }
    }

    /// Feeds the whole prompt and returns the logits after its last row.
    func prompt(_ rows: [[Float16]]) throws -> MLMultiArray {
        guard rows.count < Self.maxSeq else { throw DecoderError.tooLong }
        var done = 0
        while done < rows.count - 1 {
            let end = min(done + Self.prefillSlots, rows.count - 1)
            _ = try run(rows[done..<end], many)
            done = end
        }
        return try run(rows[(rows.count - 1)...], one)
    }

    /// Feeds one generated token and returns the next logits.
    func step(_ token: Int32) throws -> MLMultiArray {
        guard position < Self.maxSeq else { throw DecoderError.tooLong }
        return try run([try embed(token)][...], one)
    }

    private func run(_ rows: ArraySlice<[Float16]>, _ input: Inputs) throws -> MLMultiArray {
        let n = rows.count, slots = input.slots, hidden = Self.hidden, headDim = Self.headDim, maxSeq = Self.maxSeq
        let e = input.embeds.dataPointer.assumingMemoryBound(to: Float16.self)
        let c = input.cos.dataPointer.assumingMemoryBound(to: Float16.self)
        let s = input.sin.dataPointer.assumingMemoryBound(to: Float16.self)
        let m = input.mask.dataPointer.assumingMemoryBound(to: Float16.self)
        let w = input.write.dataPointer.assumingMemoryBound(to: Float16.self)
        w.update(repeating: 0, count: maxSeq * slots)
        for t in 0..<slots {
            // Padding slots repeat the last real row and position; they are never written to the cache.
            let k = min(t, n - 1), p = position + k
            rows[rows.startIndex + k].withUnsafeBufferPointer { (e + t * hidden).update(from: $0.baseAddress!, count: hidden) }
            if t < n { w[p * slots + t] = 1 }
            for i in 0..<headDim {
                let angle = Float(p) * invFreq[i % (headDim / 2)]
                c[t * headDim + i] = Float16(Foundation.cos(angle))
                s[t * headDim + i] = Float16(Foundation.sin(angle))
            }
            let row = m + t * maxSeq
            row.update(repeating: 0, count: p + 1)
            (row + p + 1).update(repeating: -10000, count: maxSeq - p - 1)
        }
        position += n
        let models = parts.map { slots == 1 ? $0.decode : $0.prefill }
        var features: [String: MLFeatureValue] = [
            "input_embeds": .init(multiArray: input.embeds), "rope_cos": .init(multiArray: input.cos), "rope_sin": .init(multiArray: input.sin),
            "attention_mask": .init(multiArray: input.mask), "write_mask": .init(multiArray: input.write),
        ]
        let hiddenState = try models[0].prediction(from: MLDictionaryFeatureProvider(dictionary: features), using: states[0])
            .featureValue(for: "hidden_state")!.multiArrayValue!
        features["input_embeds"] = .init(multiArray: hiddenState)
        return try models[1].prediction(from: MLDictionaryFeatureProvider(dictionary: features), using: states[1])
            .featureValue(for: "logits")!.multiArrayValue!
    }

    static func argmax(_ logits: MLMultiArray, skipping skip: Int32? = nil) -> Int32 {
        let n = logits.shape.last!.intValue, stride = logits.strides.last!.intValue
        let p = logits.dataPointer.assumingMemoryBound(to: Float16.self)
        var best: Int32 = 0, top = -Float.infinity
        for i in 0..<n where Int32(i) != skip {
            let v = Float(p[i * stride])
            if v > top { top = v; best = Int32(i) }
        }
        return best
    }

    enum DecoderError: Error { case tooLong }
}
