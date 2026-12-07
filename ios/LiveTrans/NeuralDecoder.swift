import AudioCommon
import CoreML
import Foundation

/// A Qwen3-ASR text decoder converted for the Neural Engine (see `ios/tools/convert_decoder.py` and
/// `convert_all.py`). Each part has two functions sharing one KV cache: `decode` takes 1 position,
/// `prefill` 128; the last part ends with the LM head. The caller supplies the RoPE tables, the
/// attention mask and a one-hot mask of the cache slots to write, which keeps every operation, the
/// cache update included, on the Neural Engine.
final class NeuralDecoder {
    static let imEnd: Int32 = 151645

    /// The sizes the conversion was made with. The defaults are the 0.6B bundled with the iPhone app.
    struct Shape {
        var hidden = 1024, headDim = 128, maxSeq = 512, prefillSlots = 128
        var ropeTheta: Float = 1_000_000
    }

    /// Where a token's input row comes from: the iPhone uses speech-swift's embedding model,
    /// `convert_all.py` writes the float16 table itself, which is read without running anything.
    enum Embeddings {
        case model(MLModel)
        case table(Data)
    }

    let shape: Shape
    var maxSeq: Int { shape.maxSeq }
    private let embeddings: Embeddings
    private let parts: [(decode: MLModel, prefill: MLModel)]
    private var states: [MLState] = []
    private var position = 0
    private let invFreq: [Float]
    private let one: Inputs, many: Inputs

    /// Input arrays for one function, allocated once and refilled for every call.
    private struct Inputs {
        let slots: Int
        let embeds, cos, sin, mask, write: MLMultiArray
        init(slots: Int, shape: Shape) throws {
            func half(_ dims: [Int]) throws -> MLMultiArray { try MLMultiArray(shape: dims.map { $0 as NSNumber }, dataType: .float16) }
            self.slots = slots
            embeds = try half([1, slots, shape.hidden])
            cos = try half([1, 1, slots, shape.headDim]); sin = try half([1, 1, slots, shape.headDim])
            mask = try half([1, 1, slots, shape.maxSeq]); write = try half([1, 1, shape.maxSeq, slots])
        }
    }

    static func loadModel(_ url: URL, function: String? = nil) throws -> MLModel {
        let config = MLModelConfiguration()
        config.computeUnits = .cpuAndNeuralEngine
        config.functionName = function
        return try MLModel(contentsOf: url, configuration: config)
    }

    /// `parts` are the decoder_part*.mlmodelc folders, in order.
    init(parts partURLs: [URL], embeddings: Embeddings, shape: Shape = Shape()) throws {
        self.shape = shape
        self.embeddings = embeddings
        parts = try partURLs.map { (try Self.loadModel($0, function: "decode"), try Self.loadModel($0, function: "prefill")) }
        invFreq = (0..<shape.headDim / 2).map { 1 / pow(shape.ropeTheta, Float(2 * $0) / Float(shape.headDim)) }
        one = try Inputs(slots: 1, shape: shape)
        many = try Inputs(slots: shape.prefillSlots, shape: shape)
        states = parts.map { $0.decode.makeState() }
    }

    /// The 0.6B decoder bundled with the iPhone app: `decoderDirectory` holds decoder_part1/2.mlmodelc,
    /// `embeddingDirectory` speech-swift's embedding.mlmodelc.
    convenience init(decoderDirectory: URL, embeddingDirectory: URL) throws {
        let embedding = try Self.loadModel(embeddingDirectory.appendingPathComponent("embedding.mlmodelc"))
        try self.init(parts: ["decoder_part1", "decoder_part2"].map { decoderDirectory.appendingPathComponent("\($0).mlmodelc") },
                      embeddings: .model(embedding))
    }

    /// Starts a new sequence in the same cache: slots past `position` are masked out and overwritten
    /// before they are read, so clearing them, or allocating a fresh state, is unnecessary.
    func reset() {
        position = 0
    }

    func embed(_ token: Int32) throws -> [Float16] {
        switch embeddings {
        case .model(let model):
            let id = try MLMultiArray(shape: [1, 1], dataType: .int32)
            id[0] = NSNumber(value: token)
            let out = try model.prediction(from: MLDictionaryFeatureProvider(dictionary: ["token_id": MLFeatureValue(multiArray: id)]))
            return row(out.featureValue(for: "embedding")!.multiArrayValue!, 0)
        case .table(let table):
            let hidden = shape.hidden
            return table.withUnsafeBytes { raw in
                Array(raw.bindMemory(to: Float16.self)[Int(token) * hidden ..< (Int(token) + 1) * hidden])
            }
        }
    }

    /// Row `index` of a [1, N, hidden] array as float16, whatever its type and strides.
    func row(_ array: MLMultiArray, _ index: Int) -> [Float16] {
        let stride = array.strides[array.strides.count - 2].intValue, hidden = shape.hidden
        if array.dataType == .float16 {
            let p = array.dataPointer.assumingMemoryBound(to: Float16.self)
            return (0..<hidden).map { p[index * stride + $0] }
        }
        let p = array.dataPointer.assumingMemoryBound(to: Float.self)
        return (0..<hidden).map { Float16(p[index * stride + $0]) }
    }

    /// Feeds the whole prompt and returns the logits after its last row.
    func prompt(_ rows: [[Float16]]) throws -> MLMultiArray {
        guard rows.count < shape.maxSeq else { throw DecoderError.tooLong }
        var done = 0
        while done < rows.count - 1 {
            let end = min(done + shape.prefillSlots, rows.count - 1)
            _ = try run(rows[done..<end], many)
            done = end
        }
        return try run(rows[(rows.count - 1)...], one)
    }

    /// Feeds one generated token and returns the next logits.
    func step(_ token: Int32) throws -> MLMultiArray {
        guard position < shape.maxSeq else { throw DecoderError.tooLong }
        return try run([try embed(token)][...], one)
    }

    /// The text for the audio rows an encoder made, with the prompt of speech-swift's
    /// `transcribeWithoutMLX`. Greedy, and nothing touches the GPU.
    func transcribe(audio: [[Float16]], language: String?, tokenizer: Qwen3Tokenizer) throws -> String {
        // <|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|> … <|audio_end|><|im_end|>\n<|im_start|>assistant\n
        let prefix: [Int32] = [151644, 8948, 198, 151645, 198, 151644, 872, 198, 151669]
        var suffix: [Int32] = [151670, 151645, 198, 151644, 77091, 198]
        if let language { suffix += tokenizer.encode("language \(language)").map { Int32($0) } }
        suffix.append(151704)  // <asr_text>

        reset()
        let rows = try prefix.map(embed) + audio + suffix.map(embed)
        var logits = try prompt(rows)
        var next = Self.argmax(logits)
        // As the reference does: never an empty answer.
        if next == Self.imEnd { next = Self.argmax(logits, skipping: Self.imEnd) }
        var generated = [next]
        while next != Self.imEnd, generated.count < 448, rows.count + generated.count < shape.maxSeq {
            try Task.checkCancellation()
            logits = try step(next)
            next = Self.argmax(logits)
            generated.append(next)
        }
        let text = tokenizer.decode(tokens: generated.filter { $0 != Self.imEnd }.map { Int($0) })
        // With no language given, the model first names it: "language English<asr_text>…"
        guard let range = text.range(of: "<asr_text>") else { return text }
        return String(text[range.upperBound...]).trimmingCharacters(in: .whitespaces)
    }

    private func run(_ rows: ArraySlice<[Float16]>, _ input: Inputs) throws -> MLMultiArray {
        let n = rows.count, slots = input.slots, hidden = shape.hidden, headDim = shape.headDim, maxSeq = shape.maxSeq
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
        var features: [String: MLFeatureValue] = [
            "input_embeds": .init(multiArray: input.embeds), "rope_cos": .init(multiArray: input.cos), "rope_sin": .init(multiArray: input.sin),
            "attention_mask": .init(multiArray: input.mask), "write_mask": .init(multiArray: input.write),
        ]
        // Each part hands its hidden state to the next; the last one returns the logits.
        for (i, part) in parts.enumerated() {
            let output = try (slots == 1 ? part.decode : part.prefill)
                .prediction(from: MLDictionaryFeatureProvider(dictionary: features), using: states[i])
            if i == parts.count - 1 { return output.featureValue(for: "logits")!.multiArrayValue! }
            features["input_embeds"] = output.featureValue(for: "hidden_state")!
        }
        fatalError("a decoder without parts")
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
