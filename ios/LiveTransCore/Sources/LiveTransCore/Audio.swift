import Foundation

/// Cuts a stream of samples, arriving in whatever sizes the audio system chooses, into the
/// blocks of `blockSize` the recognizer expects.
public struct BlockSplitter {
    private var pending: [Float] = []

    public init() {}

    public mutating func add(_ samples: some Collection<Float>) -> [[Float]] {
        pending.append(contentsOf: samples)
        var blocks: [[Float]] = []
        var offset = 0
        while pending.count - offset >= blockSize {
            blocks.append(Array(pending[offset..<(offset + blockSize)]))
            offset += blockSize
        }
        pending.removeFirst(offset)
        return blocks
    }
}

/// Adds two streams of blocks together, such as the microphone and the computer's sound. They
/// run at the same rate but arrive at different moments, so each waits for the other, but not for
/// long: a source that has fallen silent, or never started, must not hold up the other one.
public struct BlockMixer {
    private var queues: [[Float]] = [[], []]
    private let maxWaitSamples: Int

    public init(maxWaitSeconds: Double = 0.5) {
        maxWaitSamples = Int(maxWaitSeconds * Double(sampleRate))
    }

    /// `source` is 0 or 1. Returns the mixed blocks now complete.
    public mutating func add(_ samples: [Float], from source: Int) -> [[Float]] {
        queues[source].append(contentsOf: samples)
        var blocks: [[Float]] = []
        while true {
            let ready = queues.map { $0.count >= blockSize }
            if ready[0] && ready[1] {
                blocks.append(mix(queues[0].prefix(blockSize), queues[1].prefix(blockSize)))
                queues[0].removeFirst(blockSize)
                queues[1].removeFirst(blockSize)
            } else if let late = (0..<2).first(where: { !ready[$0] && queues[1 - $0].count > maxWaitSamples }) {
                // The other source is too far behind: what it has so far goes in, the rest is silence.
                let early = 1 - late
                let partial = queues[late]
                blocks.append(mix(queues[early].prefix(blockSize), partial[...]))
                queues[early].removeFirst(blockSize)
                queues[late] = []
            } else {
                return blocks
            }
        }
    }

    private func mix(_ a: ArraySlice<Float>, _ b: ArraySlice<Float>) -> [Float] {
        (0..<blockSize).map { index in
            let left = index < a.count ? a[a.startIndex + index] : 0
            let right = index < b.count ? b[b.startIndex + index] : 0
            return min(max(left + right, -1), 1)
        }
    }
}
