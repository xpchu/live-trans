import Foundation

public let sampleRate = 16000
public let blockSize = 512  // the only chunk size Silero VAD accepts at 16 kHz

/// Shorter than on the desktop: the Core ML decoder can stop at the first full stop of a clip
/// (a known issue in speech-swift), so a window should rarely hold more than one sentence.
public let maxWindowSeconds = 12
public let prerollBlocks = 10  // about 0.3 s, since the VAD reports speech slightly late
let cutLookbackSeconds = 2  // how far back from the end of a full window to look for a pause
let cutFrameSeconds = 0.02
let cutQuietRatio: Float = 0.5  // a frame is quiet at this fraction of the window's median level
let cutMinPauseSeconds = 0.12  // shorter dips are usually a consonant inside a word

private func isLatinWordCharacter(_ character: Character) -> Bool {
    character.isASCII && (character.isLetter || character.isNumber)
}

/// The longest common start of two transcripts, not ending partway through a word.
public func agreedPrefix(_ a: String, _ b: String) -> String {
    let left = Array(a), right = Array(b)
    var end = 0
    while end < left.count, end < right.count, left[end] == right[end] { end += 1 }
    func inWord(_ text: [Character], _ index: Int) -> Bool {
        index < text.count && isLatinWordCharacter(text[index])
    }
    if end > 0, isLatinWordCharacter(left[end - 1]), inWord(left, end) || inWord(right, end) {
        while end > 0, isLatinWordCharacter(left[end - 1]) { end -= 1 }
    }
    return String(left[..<end])
}

/// The part of `text` not yet covered by `emitted`. The recognizer may rewrite earlier words, so
/// `emitted` is not always a prefix of `text`. Then cut at the same length, moved forward to a
/// word boundary so that a Latin word is not split in two.
public func newTextAfter(_ emitted: String, _ text: String) -> String {
    if text.hasPrefix(emitted) { return String(text.dropFirst(emitted.count)) }
    if emitted.first != text.first { return "" }
    let characters = Array(text)
    var cut = emitted.count
    while cut < characters.count, isLatinWordCharacter(characters[cut]) { cut += 1 }
    return cut < characters.count ? String(characters[cut...]) : ""
}

private func frameLevels(_ samples: ArraySlice<Float>, frame: Int, hop: Int) -> [Float] {
    guard samples.count >= frame else { return [] }
    return stride(from: samples.startIndex, through: samples.endIndex - frame, by: hop).map { start in
        var total: Float = 0
        for sample in samples[start..<(start + frame)] { total += sample * sample }
        return (total / Float(frame)).squareRoot()
    }
}

/// Where to end a full window: the middle of the quietest pause near its end, or its end if there
/// is none. Ties go to the latest pause, which carries over less audio.
public func quietCut(_ audio: [Float]) -> Int {
    let frame = Int(cutFrameSeconds * Double(sampleRate))
    let hop = frame / 2
    let searchStart = max(0, audio.count - cutLookbackSeconds * sampleRate)
    guard audio.count - searchStart >= frame else { return audio.count }
    let everything = frameLevels(audio[...], frame: frame, hop: hop).sorted()
    let median = everything[everything.count / 2]
    guard median > 1e-8 else { return audio.count }
    let levels = frameLevels(audio[searchStart...], frame: frame, hop: hop)
    let minFrames = Int((cutMinPauseSeconds * Double(sampleRate) / Double(hop)).rounded(.up))
    var best: (level: Float, first: Int, end: Int)?
    var start: Int?
    for index in 0...levels.count {
        if index < levels.count, levels[index] <= median * cutQuietRatio {
            start = start ?? index
        } else if let first = start {
            if index - first >= minFrames {
                let level = levels[first..<index].reduce(0, +) / Float(index - first)
                if best == nil || level <= best!.level { best = (level, first, index) }
            }
            start = nil
        }
    }
    guard let best else { return audio.count }
    return searchStart + (best.first * hop + (best.end - 1) * hop + frame) / 2
}

/// Makes a recognizer that only transcribes whole clips look like a streaming one: the current
/// utterance is sent again as it grows, and text counts as stable once two results agree on it.
public final class UtteranceWindow {
    public typealias Transcribe = ([Float]) throws -> String

    private let transcribe: Transcribe
    private let chunkSamples: Int
    private let clock: () -> TimeInterval
    private var window: [Float] = []
    private var nextDecodeAt: Int
    private var committed = ""  // text of earlier windows of a very long utterance
    private var windowText = ""
    private var stableWindowText = ""

    public init(chunkSeconds: Double, clock: @escaping () -> TimeInterval = { ProcessInfo.processInfo.systemUptime },
                transcribe: @escaping Transcribe) {
        self.transcribe = transcribe
        self.chunkSamples = Int(chunkSeconds * Double(sampleRate))
        self.clock = clock
        self.nextDecodeAt = chunkSamples
    }

    private func joined(_ later: String) -> String {
        guard !committed.isEmpty, let first = later.first else { return committed + later }
        return first.isASCII ? "\(committed) \(later)" : committed + later
    }

    public var text: String { joined(windowText) }
    public var stableText: String { joined(stableWindowText) }
    public var samplesInWindow: Int { window.count }
    public var committedText: String { committed }
    public var decodeThreshold: Int {
        get { nextDecodeAt }
        set { nextDecodeAt = newValue }
    }

    /// With `decoding` off, the audio only waits for `finish`, unless the window is full.
    public func feed(_ block: [Float], decoding: Bool = true) throws {
        window += block
        if window.count >= maxWindowSeconds * sampleRate {
            try closeWindow()
        } else if decoding, window.count >= nextDecodeAt {
            try decode()
        }
    }

    /// Commit the window up to a pause, and start the next one with what follows it.
    private func closeWindow() throws {
        let audio = window
        let cut = quietCut(audio)
        window = Array(audio[..<cut])
        try decode()
        committed = text
        window = Array(audio[cut...])
        windowText = ""
        stableWindowText = ""
        nextDecodeAt = window.count + chunkSamples
    }

    private func decode() throws {
        let started = clock()
        let newText = try transcribe(window)
        let agreed = agreedPrefix(windowText, newText)
        if agreed.count > stableWindowText.count { stableWindowText = agreed }
        windowText = newText
        // On a slow phone, decode less often rather than fall further and further behind.
        let elapsed = Int((clock() - started) * Double(sampleRate))
        nextDecodeAt = window.count + max(chunkSamples, 2 * elapsed)
    }

    public func finish() throws -> String {
        if !window.isEmpty { try decode() }
        return text
    }
}

/// Says when speech starts and ends, given the speech probability of each block.
public struct VoiceDetector {
    public enum Event { case start, end }

    static let threshold: Float = 0.5
    static let endThreshold: Float = threshold - 0.15  // lower, so speech doesn't flicker on and off

    private let minSilenceSamples: Int
    private var speaking = false
    private var samples = 0
    private var silenceStarted: Int?

    public init(minSilenceMilliseconds: Int = 500) {
        minSilenceSamples = sampleRate * minSilenceMilliseconds / 1000
    }

    public mutating func reset() {
        speaking = false
        samples = 0
        silenceStarted = nil
    }

    public mutating func update(probability: Float, blockLength: Int = blockSize) -> Event? {
        samples += blockLength
        if probability >= Self.threshold {
            silenceStarted = nil
            if !speaking {
                speaking = true
                return .start
            }
        } else if probability < Self.endThreshold, speaking {
            let started = silenceStarted ?? samples
            silenceStarted = started
            if samples - started >= minSilenceSamples {
                speaking = false
                silenceStarted = nil
                return .end
            }
        }
        return nil
    }
}

/// Groups the text committed by the recognizer into units worth translating.
public struct Segmenter {
    // Sentence end: CJK punctuation anywhere, Latin punctuation only before whitespace or the end
    // of the text, so "3.5" and "example.com" stay in one piece.
    private static let sentenceEnd = try! NSRegularExpression(
        pattern: "[。！？…]+[\"'”’）)]*\\s*|[.!?]+[\"'”’)]*(?:\\s+|$)"
    )

    public private(set) var pending = ""
    private let maxBytes: Int

    /// Measured in UTF-8 bytes so the limit is about 50 CJK or 150 Latin characters, which is a
    /// similar amount of speech.
    public init(maxBytes: Int = 150) { self.maxBytes = maxBytes }

    private static func hasWords(_ text: String) -> Bool {
        text.contains { $0.isLetter || $0.isNumber }
    }

    private static func trimmed(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Append committed text; return the segments that are now complete.
    public mutating func add(_ text: String) -> [String] {
        guard !text.isEmpty else { return [] }
        pending += text
        let whole = pending as NSString
        var segments: [String] = []
        var start = 0
        for match in Self.sentenceEnd.matches(in: pending, range: NSRange(location: 0, length: whole.length)) {
            let end = match.range.location + match.range.length
            segments.append(Self.trimmed(whole.substring(with: NSRange(location: start, length: end - start))))
            start = end
        }
        pending = whole.substring(from: start)
        if pending.utf8.count > maxBytes {
            segments.append(Self.trimmed(pending))
            pending = ""
        }
        return segments.filter(Self.hasWords)
    }

    /// Return whatever is pending as a final segment, if anything.
    public mutating func flush() -> [String] {
        let text = Self.trimmed(pending)
        pending = ""
        return Self.hasWords(text) ? [text] : []
    }
}

/// Voice detection, the current utterance and its sentences, fed one block at a time.
public final class SpeechPipeline {
    public struct Update: Sendable {
        public var finished: [String] = []  // complete sentences, ready to translate
        public var live = ""  // the sentence in progress; it may still change
        public init() {}
    }

    private let chunkSeconds: Double
    private let probability: ([Float]) throws -> Float
    private let transcribe: UtteranceWindow.Transcribe
    private let clock: () -> TimeInterval
    private var detector = VoiceDetector()
    private var segmenter = Segmenter()
    private var preroll: [[Float]] = []
    private var utterance: UtteranceWindow?
    private var emitted = ""

    public init(chunkSeconds: Double = 1.0,
                clock: @escaping () -> TimeInterval = { ProcessInfo.processInfo.systemUptime },
                probability: @escaping ([Float]) throws -> Float,
                transcribe: @escaping UtteranceWindow.Transcribe) {
        self.chunkSeconds = chunkSeconds
        self.clock = clock
        self.probability = probability
        self.transcribe = transcribe
    }

    /// Turn off `decoding` to catch up on audio without showing every step along the way.
    public func push(_ block: [Float], decoding: Bool = true) throws -> Update {
        let event = detector.update(probability: try probability(block), blockLength: block.count)
        var audio = block
        if utterance == nil {
            preroll.append(block)
            if preroll.count > prerollBlocks { preroll.removeFirst() }
            guard event == .start else { return Update() }
            utterance = UtteranceWindow(chunkSeconds: chunkSeconds, clock: clock, transcribe: transcribe)
            emitted = ""
            audio = preroll.flatMap { $0 }
            preroll = []
        }
        let current = utterance!
        try current.feed(audio, decoding: decoding)
        var update = Update()
        if event == .end {
            update.finished = segmenter.add(newTextAfter(emitted, try current.finish()))
            update.finished += segmenter.flush()
            utterance = nil
            return update
        }
        let stable = newTextAfter(emitted, current.stableText)
        emitted += stable
        update.finished = segmenter.add(stable)
        let interim = newTextAfter(emitted, current.text)
        update.live = (segmenter.pending + interim).trimmingCharacters(in: .whitespacesAndNewlines)
        return update
    }

    /// Stop listening: return what was still being said.
    public func close() throws -> [String] {
        var finished: [String] = []
        if let current = utterance {
            finished = segmenter.add(newTextAfter(emitted, try current.finish()))
        }
        finished += segmenter.flush()
        utterance = nil
        detector.reset()
        preroll = []
        return finished
    }
}
