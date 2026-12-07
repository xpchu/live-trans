// Qwen3-ASR on the Neural Engine through Core ML, for asr_ane.py. Build: packaging/build_helpers.sh.
//
// usage: livetrans-ane <model dir>
// The directory holds what ios/tools/convert_all.py writes: encoder.mlmodelc, decoder_part1…N.mlmodelc
// (each with a 1-position "decode" and a PREFILL-position "prefill" function sharing one KV cache),
// embeddings.bin and config.json.
//
// Protocol, one request at a time: a JSON line {"frames": N, "prefix": [ids], "suffix": [ids]}, then N×128
// float32 log-mel values ([128][N], row-major). The reply is a JSON line {"tokens": [ids]} or {"error": "…"}.
// Once the models are loaded, it writes {"ready": true}.
import CoreML
import Foundation

struct Config: Decodable {
    let hidden_size: Int, head_dim: Int, rope_theta: Double, max_seq: Int, prefill: Int, parts: Int
    let window_frames: Int, chunk_frames: Int, window_tokens: Int, tokens_per_chunk: Int
}

func reply(_ object: [String: Any]) {
    var data = try! JSONSerialization.data(withJSONObject: object)
    data.append(0x0A)
    FileHandle.standardOutput.write(data)
}

guard CommandLine.arguments.count == 2 else {
    FileHandle.standardError.write("usage: livetrans-ane <model dir>\n".data(using: .utf8)!)
    exit(2)
}
let dir = URL(fileURLWithPath: CommandLine.arguments[1])
let cfg: Config
do {
    cfg = try JSONDecoder().decode(Config.self, from: Data(contentsOf: dir.appendingPathComponent("config.json")))
} catch {
    reply(["error": "cannot read \(dir.path)/config.json: \(error)"])
    exit(1)
}
let hidden = cfg.hidden_size, headDim = cfg.head_dim, maxSeq = cfg.max_seq
let imEnd: Int32 = 151645

func load(_ name: String, _ function: String? = nil) throws -> MLModel {
    let config = MLModelConfiguration()
    config.computeUnits = .cpuAndNeuralEngine
    config.functionName = function
    return try MLModel(contentsOf: dir.appendingPathComponent("\(name).mlmodelc"), configuration: config)
}
func half(_ shape: [Int]) throws -> MLMultiArray { try MLMultiArray(shape: shape.map { $0 as NSNumber }, dataType: .float16) }

final class Encoder {
    let model: MLModel
    let mel: MLMultiArray, mask: MLMultiArray
    init() throws {
        model = try load("encoder")
        mel = try half([1, 1, 128, cfg.window_frames])
        mask = try half([1, 1, 1, cfg.window_tokens])
    }
    /// `src` is [128][frames] float32; returns one row per audio token. Each window is attended to on its own.
    func encode(_ src: UnsafeBufferPointer<Float>, frames: Int) throws -> [[Float16]] {
        var rows: [[Float16]] = []
        var start = 0
        while start < frames {
            let n = min(cfg.window_frames, frames - start)
            let p = mel.dataPointer.assumingMemoryBound(to: Float16.self)
            for b in 0..<128 {
                for t in 0..<cfg.window_frames { p[b * cfg.window_frames + t] = t < n ? Float16(src[b * frames + start + t]) : 0 }
            }
            let valid = (n / cfg.chunk_frames) * cfg.tokens_per_chunk + (n % cfg.chunk_frames + 7) / 8
            let m = mask.dataPointer.assumingMemoryBound(to: Float16.self)
            for i in 0..<cfg.window_tokens { m[i] = i < valid ? 0 : -10000 }
            let out = try model.prediction(from: MLDictionaryFeatureProvider(dictionary: ["mel": mel, "token_mask": mask]))
                .featureValue(for: "audio_embeddings")!.multiArrayValue!
            let o = out.dataPointer.assumingMemoryBound(to: Float16.self), stride = out.strides[1].intValue
            for i in 0..<valid { rows.append(Array(UnsafeBufferPointer(start: o + i * stride, count: hidden))) }
            start += n
        }
        return rows
    }
}

final class Decoder {
    let parts: [(decode: MLModel, prefill: MLModel)]
    let states: [MLState]
    var pos = 0
    let invFreq: [Float] = (0..<headDim / 2).map { Float(1 / pow(cfg.rope_theta, Double(2 * $0) / Double(headDim))) }
    struct Inputs { let slots: Int; let embeds, cos, sin, mask, write: MLMultiArray }
    let one: Inputs, many: Inputs
    let table: Data

    init() throws {
        table = try Data(contentsOf: dir.appendingPathComponent("embeddings.bin"), options: .alwaysMapped)
        parts = try (1...cfg.parts).map { (try load("decoder_part\($0)", "decode"), try load("decoder_part\($0)", "prefill")) }
        func inputs(_ T: Int) throws -> Inputs {
            Inputs(slots: T, embeds: try half([1, T, hidden]), cos: try half([1, 1, T, headDim]), sin: try half([1, 1, T, headDim]),
                   mask: try half([1, 1, T, maxSeq]), write: try half([1, 1, maxSeq, T]))
        }
        one = try inputs(1)
        many = try inputs(cfg.prefill)
        // Created once: slots past `pos` are masked out and overwritten before they are read.
        states = parts.map { $0.decode.makeState() }
    }

    func embed(_ token: Int32) -> [Float16] {
        table.withUnsafeBytes { raw in Array(raw.bindMemory(to: Float16.self)[Int(token) * hidden ..< (Int(token) + 1) * hidden]) }
    }

    func run(_ rows: ArraySlice<[Float16]>, _ input: Inputs) throws -> MLMultiArray {
        let n = rows.count, T = input.slots
        let e = input.embeds.dataPointer.assumingMemoryBound(to: Float16.self)
        let c = input.cos.dataPointer.assumingMemoryBound(to: Float16.self), s = input.sin.dataPointer.assumingMemoryBound(to: Float16.self)
        let m = input.mask.dataPointer.assumingMemoryBound(to: Float16.self), w = input.write.dataPointer.assumingMemoryBound(to: Float16.self)
        w.update(repeating: 0, count: maxSeq * T)
        for t in 0..<T {
            // Padding slots repeat the last real row and position; they are never written to the cache.
            let k = min(t, n - 1), p = pos + k
            rows[rows.startIndex + k].withUnsafeBufferPointer { (e + t * hidden).update(from: $0.baseAddress!, count: hidden) }
            if t < n { w[p * T + t] = 1 }
            for i in 0..<headDim {
                let a = Float(p) * invFreq[i % (headDim / 2)]
                c[t * headDim + i] = Float16(cos(a)); s[t * headDim + i] = Float16(sin(a))
            }
            (m + t * maxSeq).update(repeating: 0, count: p + 1)
            (m + t * maxSeq + p + 1).update(repeating: -10000, count: maxSeq - p - 1)
        }
        pos += n
        var features: [String: MLFeatureValue] = [
            "input_embeds": .init(multiArray: input.embeds), "rope_cos": .init(multiArray: input.cos), "rope_sin": .init(multiArray: input.sin),
            "attention_mask": .init(multiArray: input.mask), "write_mask": .init(multiArray: input.write),
        ]
        var logits: MLMultiArray!
        for (i, part) in parts.enumerated() {
            let r = try (T == 1 ? part.decode : part.prefill).prediction(from: MLDictionaryFeatureProvider(dictionary: features), using: states[i])
            if i == parts.count - 1 { logits = r.featureValue(for: "logits")!.multiArrayValue! }
            else { features["input_embeds"] = r.featureValue(for: "hidden_state")! }
        }
        return logits
    }

    /// Greedy decoding after the whole prompt; returns the generated ids, <|im_end|> excluded.
    func generate(_ rows: [[Float16]]) throws -> [Int32] {
        pos = 0
        var done = 0
        while done < rows.count - 1 {
            let end = min(done + cfg.prefill, rows.count - 1)
            _ = try run(rows[done..<end], many)
            done = end
        }
        var logits = try run(rows[(rows.count - 1)...], one)
        var next = argmax(logits)
        if next == imEnd { next = argmax(logits, skipping: imEnd) }  // as the reference does: never an empty answer
        var out: [Int32] = []
        while next != imEnd {
            out.append(next)
            if pos >= maxSeq { break }
            logits = try run([embed(next)][...], one)
            next = argmax(logits)
        }
        return out
    }
}

func argmax(_ logits: MLMultiArray, skipping skip: Int32? = nil) -> Int32 {
    let n = logits.shape.last!.intValue, stride = logits.strides.last!.intValue
    let p = logits.dataPointer.assumingMemoryBound(to: Float16.self)
    var best: Int32 = 0, top = -Float.infinity
    for i in 0..<n where Int32(i) != skip {
        let v = Float(p[i * stride])
        if v > top { top = v; best = Int32(i) }
    }
    return best
}

/// Reads exactly `count` bytes, or nil at the end of the input.
func readBytes(_ count: Int) -> Data? {
    var data = Data()
    while data.count < count {
        let chunk = FileHandle.standardInput.readData(ofLength: count - data.count)
        if chunk.isEmpty { return nil }
        data.append(chunk)
    }
    return data
}

func readLine() -> Data? {
    var line = Data()
    while true {
        let byte = FileHandle.standardInput.readData(ofLength: 1)
        if byte.isEmpty { return line.isEmpty ? nil : line }
        if byte[0] == 0x0A { return line }
        line.append(byte)
    }
}

struct Request: Decodable { let frames: Int; let prefix: [Int32]; let suffix: [Int32] }

let encoder: Encoder, decoder: Decoder
do {
    encoder = try Encoder()
    decoder = try Decoder()
} catch {
    reply(["error": "cannot load the models in \(dir.path): \(error)"])
    exit(1)
}
reply(["ready": true])

while let line = readLine() {
    // Core ML hands back autoreleased IOSurface buffers; without a pool per request they pile up.
    autoreleasepool {
        do {
            let request = try JSONDecoder().decode(Request.self, from: line)
            guard let mel = readBytes(request.frames * 128 * MemoryLayout<Float>.size) else { exit(0) }
            let audio = try mel.withUnsafeBytes { try encoder.encode($0.bindMemory(to: Float.self), frames: request.frames) }
            let rows = request.prefix.map(decoder.embed) + audio + request.suffix.map(decoder.embed)
            guard rows.count < maxSeq else {
                reply(["error": "the audio is too long: \(rows.count) prompt positions, at most \(maxSeq - 1)"])
                return
            }
            reply(["tokens": try decoder.generate(rows).map { Int($0) }])
        } catch {
            reply(["error": "\(error)"])
        }
    }
}
