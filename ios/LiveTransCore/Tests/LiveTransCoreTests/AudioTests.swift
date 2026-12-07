import Testing
@testable import LiveTransCore

@Test func splitterHandsOverWholeBlocksOnly() {
    var splitter = BlockSplitter()
    #expect(splitter.add([Float](repeating: 1, count: blockSize - 1)).isEmpty)
    let blocks = splitter.add([Float](repeating: 2, count: blockSize + 2))
    #expect(blocks.count == 2)
    #expect(blocks.allSatisfy { $0.count == blockSize })
    #expect(blocks[0].last == 2 && blocks[0].first == 1)
    #expect(splitter.add([Float](repeating: 3, count: blockSize - 1)).count == 1)  // 1 left over, plus these
}

@Test func mixerAddsBothSources() {
    var mixer = BlockMixer()
    #expect(mixer.add([Float](repeating: 0.25, count: blockSize), from: 0).isEmpty)
    let blocks = mixer.add([Float](repeating: 0.5, count: blockSize), from: 1)
    #expect(blocks == [[Float](repeating: 0.75, count: blockSize)])
}

@Test func mixerKeepsLoudSoundInRange() {
    var mixer = BlockMixer()
    _ = mixer.add([Float](repeating: 0.8, count: blockSize), from: 0)
    #expect(mixer.add([Float](repeating: 0.8, count: blockSize), from: 1).first?.first == 1)
}

@Test func mixerDoesNotWaitForASilentSource() {
    var mixer = BlockMixer(maxWaitSeconds: 0.1)  // 1600 samples
    var blocks: [[Float]] = []
    for _ in 0..<4 { blocks += mixer.add([Float](repeating: 0.1, count: blockSize), from: 1) }
    #expect(blocks.count == 1)  // 2048 queued, more than the wait allows
    #expect(blocks[0].allSatisfy { $0 == 0.1 })
    // Once it arrives, the other source is mixed in again.
    blocks = mixer.add([Float](repeating: 0.2, count: blockSize * 3), from: 0)
    #expect(blocks.count == 3)
    #expect(abs(blocks[0][0] - 0.3) < 1e-6)
}
