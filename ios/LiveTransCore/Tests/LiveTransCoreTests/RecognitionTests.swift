import Foundation
import Testing
@testable import LiveTransCore

private func silence(_ seconds: Double) -> [Float] { [Float](repeating: 0, count: Int(seconds * Double(sampleRate))) }

/// Loud noise with quieter stretches, given as (start, length, level) in seconds.
private func speech(_ seconds: Double, pauses: [(Double, Double, Float)] = []) -> [Float] {
    var generator = SystemRandomNumberGenerator()
    var audio = (0..<Int(seconds * Double(sampleRate))).map { _ in Float.random(in: -0.4...0.4, using: &generator) }
    for (start, length, level) in pauses {
        for index in Int(start * Double(sampleRate))..<Int((start + length) * Double(sampleRate)) { audio[index] *= level }
    }
    return audio
}

private final class FakeRecognizer {
    var answers: [String]
    var calls: [Int] = []
    init(_ answers: String...) { self.answers = answers }
    func transcribe(_ samples: [Float]) -> String {
        calls.append(samples.count)
        return answers.removeFirst()
    }
}

private func window(_ recognizer: FakeRecognizer, chunk: Double = 1.0) -> UtteranceWindow {
    UtteranceWindow(chunkSeconds: chunk, clock: { 0 }, transcribe: recognizer.transcribe)
}

private func near(_ a: Int, _ seconds: Double) -> Bool { abs(Double(a) - seconds * Double(sampleRate)) < 0.02 * Double(sampleRate) }

@Test func agreedPrefixDoesNotEndInsideAWord() {
    #expect(agreedPrefix("the cat sat", "the car sat") == "the ")
    #expect(agreedPrefix("the cat", "the cat sat") == "the cat")
    #expect(agreedPrefix("今天天气", "今天天汽") == "今天天")
    #expect(agreedPrefix("", "anything") == "")
}

@Test func newTextIsWhatFollowsTheEmittedText() {
    #expect(newTextAfter("Good ", "Good morning") == "morning")
    #expect(newTextAfter("Good", "Bad") == "")
    #expect(newTextAfter("the cat", "the car park") == " park")
    #expect(newTextAfter("a much longer text", "a much") == "")
}

@Test func textIsStableOnlyOnceTwoResultsAgree() throws {
    let u = window(FakeRecognizer("Good morning", "Good morning every", "Good morning everyone."))
    try u.feed(silence(1))
    #expect(u.text == "Good morning" && u.stableText == "")
    try u.feed(silence(1))
    #expect(u.stableText == "Good morning")
    try u.feed(silence(1))
    #expect(u.stableText == "Good morning ")
    #expect(u.text == "Good morning everyone.")
}

@Test func stableTextNeverShrinks() throws {
    let u = window(FakeRecognizer("one two", "one two three", "one"))
    for _ in 0..<3 { try u.feed(silence(1)) }
    #expect(u.stableText == "one two")
    #expect(u.text == "one")
}

@Test func noDecodeBeforeAChunkOfNewAudio() throws {
    let recognizer = FakeRecognizer("a")
    let u = window(recognizer)
    try u.feed(silence(0.5))
    #expect(recognizer.calls.isEmpty)
    try u.feed(silence(0.5))
    #expect(recognizer.calls.count == 1)
}

@Test func finishDecodesTheTail() throws {
    let recognizer = FakeRecognizer("Hello", "Hello world.")
    let u = window(recognizer)
    try u.feed(silence(1))
    try u.feed(silence(0.3))
    #expect(try u.finish() == "Hello world.")
    #expect(recognizer.calls.last == Int(1.3 * Double(sampleRate)))
}

@Test func catchingUpDecodesOnlyAtTheEnd() throws {
    let recognizer = FakeRecognizer("Everything so far.")
    let u = window(recognizer)
    for _ in 0..<5 { try u.feed(silence(1), decoding: false) }
    #expect(recognizer.calls.isEmpty)
    #expect(try u.finish() == "Everything so far.")
    #expect(recognizer.calls == [5 * sampleRate])
}

@Test func slowRecognizerDecodesLessOften() throws {
    var times = [0.0, 3.0].makeIterator()
    let u = UtteranceWindow(chunkSeconds: 1, clock: { times.next()! }, transcribe: { _ in "a" })
    try u.feed(silence(1))
    #expect(u.decodeThreshold == sampleRate + 2 * 3 * sampleRate)
}

@Test func cutIsInTheMiddleOfAPauseNearTheEnd() {
    #expect(near(quietCut(speech(12, pauses: [(11, 0.2, 0)])), 11.1))
}

@Test func cutPrefersTheQuietestPause() {
    #expect(near(quietCut(speech(12, pauses: [(10.5, 0.2, 0.3), (11.3, 0.2, 0)])), 11.4))
}

@Test func noCutWithoutALongEnoughPauseNearTheEnd() {
    let plain = speech(12)
    #expect(quietCut(plain) == plain.count)
    let consonant = speech(12, pauses: [(11, 0.05, 0)])
    #expect(quietCut(consonant) == consonant.count)
    let tooEarly = speech(12, pauses: [(5, 1, 0)])
    #expect(quietCut(tooEarly) == tooEarly.count)
    #expect(quietCut(silence(12)) == 12 * sampleRate)
}

@Test func windowEndsAtThePauseAndTheRestCarriesOver() throws {
    let recognizer = FakeRecognizer("Good morning everyone", "today we", "today we begin.")
    let u = window(recognizer)
    u.decodeThreshold = maxWindowSeconds * sampleRate + 1
    let audio = speech(Double(maxWindowSeconds), pauses: [(11, 0.2, 0)])
    try u.feed(audio)
    let cut = recognizer.calls[0]
    #expect(near(cut, 11.1))
    #expect(u.committedText == "Good morning everyone")
    #expect(u.samplesInWindow == audio.count - cut)
    #expect(u.decodeThreshold == u.samplesInWindow + sampleRate)
    try u.feed(silence(1))
    #expect(recognizer.calls[1] == audio.count - cut + sampleRate)
    #expect(u.text == "Good morning everyone today we")
    #expect(try u.finish() == "Good morning everyone today we begin.")
}

@Test func wordsAfterTheCutAreNotEmittedTwice() throws {
    let emitted = "Good morning everyone today"
    let u = window(FakeRecognizer("Good morning everyone", "today we", "today we begin"))
    u.decodeThreshold = maxWindowSeconds * sampleRate + 1
    try u.feed(speech(Double(maxWindowSeconds), pauses: [(11, 0.2, 0)]))
    #expect(newTextAfter(emitted, u.stableText) == "")
    try u.feed(silence(1))
    try u.feed(silence(1))
    #expect(u.stableText == "Good morning everyone today we")
    #expect(newTextAfter(emitted, u.stableText) == " we")
}

@Test func voiceDetectorNeedsLongSilenceToEnd() {
    var detector = VoiceDetector(minSilenceMilliseconds: 64)
    #expect(detector.update(probability: 0.1, blockLength: 512) == nil)
    #expect(detector.update(probability: 0.9, blockLength: 512) == .start)
    #expect(detector.update(probability: 0.1, blockLength: 512) == nil)
    #expect(detector.update(probability: 0.9, blockLength: 512) == nil)  // speech came back
    #expect(detector.update(probability: 0.4, blockLength: 512) == nil)  // not quiet enough
    #expect(detector.update(probability: 0.1, blockLength: 512) == nil)
    #expect(detector.update(probability: 0.1, blockLength: 512) == nil)
    #expect(detector.update(probability: 0.1, blockLength: 512) == .end)
}

@Test func segmenterSplitsAtSentenceEnds() {
    var s = Segmenter()
    #expect(s.add("Version 3.5 is out. And") == ["Version 3.5 is out."])
    #expect(s.pending == "And")
    #expect(s.add("今天很好。明天") == ["And今天很好。"])
    #expect(s.flush() == ["明天"])
    #expect(s.flush() == [])
}

@Test func segmenterIgnoresPunctuationOnlyAndLimitsLength() {
    var s = Segmenter(maxBytes: 10)
    #expect(s.add("...  ") == [])
    var t = Segmenter(maxBytes: 10)
    #expect(t.add("a long sentence without an end") == ["a long sentence without an end"])
    #expect(t.pending == "")
}

@Test func pipelineFindsSpeechAndFinishesSentences() throws {
    let recognizer = FakeRecognizer("Hello there.", "Hello there. How", "Hello there. How are you?", "Hello there. How are you?")
    var probabilities: [Float] = []
    probabilities += [Float](repeating: 0.1, count: 12)
    probabilities += [Float](repeating: 0.9, count: 95)
    probabilities += [Float](repeating: 0.1, count: 20)
    var next = probabilities.makeIterator()
    let pipeline = SpeechPipeline(clock: { 0 }, probability: { _ in next.next() ?? 0.1 }, transcribe: recognizer.transcribe)
    let block = [Float](repeating: 0, count: blockSize)
    var finished: [String] = []
    var sawLive = false
    for _ in probabilities.indices {
        let update = try pipeline.push(block)
        finished += update.finished
        sawLive = sawLive || !update.live.isEmpty
    }
    #expect(sawLive)
    #expect(finished == ["Hello there.", "How are you?"])
    #expect(recognizer.calls[0] > sampleRate - blockSize)  // includes audio from before the VAD fired
    #expect(try pipeline.close() == [])
}
