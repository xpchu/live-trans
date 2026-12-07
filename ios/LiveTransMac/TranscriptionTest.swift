#if DEBUG
import AudioCommon
import Foundation

/// A Debug build's check of recognition against the models on this Mac, without the window, the
/// microphone or the Keychain:
///   LiveTrans.app/Contents/MacOS/LiveTrans -transcribeTest a.wav [b.wav …]
/// Each engine and size whose model is already here transcribes every file; nothing is downloaded.
///
/// To check the Neural Engine download as well, without touching the app's own models:
///   LiveTrans -modelsFolder /tmp/x -downloadNeuralEngine small [-mirror] -transcribeTest a.wav
/// downloads that size into /tmp/x (the only folder `NeuralEngineModels` then uses) and tests it alone.
enum TranscriptionTest {
    static func runIfAsked() {
        let arguments = CommandLine.arguments
        guard let index = arguments.firstIndex(of: "-transcribeTest") else { return }
        let files = arguments[(index + 1)...].filter { !$0.hasPrefix("-") }.map { URL(fileURLWithPath: $0) }
        let download = arguments.firstIndex(of: "-downloadNeuralEngine").flatMap { i in
            i + 1 < arguments.count ? SpeechModel.Size(rawValue: arguments[i + 1]) : nil
        }
        let done = DispatchSemaphore(value: 0)
        Task.detached {
            if let download {
                await fetch(download, mirror: arguments.contains("-mirror"))
                await run(files, only: [SpeechModel(engine: .neuralEngine, size: download)])
            } else {
                await run(files)
            }
            done.signal()
        }
        done.wait()
        exit(0)
    }

    /// The app's own download, timed, with its progress every 10%.
    private static func fetch(_ size: SpeechModel.Size, mirror: Bool) async {
        if mirror { setenv("HF_ENDPOINT", "https://hf-mirror.com", 1) } else { unsetenv("HF_ENDPOINT") }
        print("== download \(NeuralEngineModels.repository(for: size)) into \(NeuralEngineModels.searchedFolders[0].path)")
        let start = Date()
        let reported = Counter()
        do {
            let folder = try await NeuralEngineModels.download(size) { fraction, _ in
                guard let fraction, reported.advance(to: Int(fraction * 10)) else { return }
                print(String(format: "   %3.0f%% after %.0f s", fraction * 100, Date().timeIntervalSince(start)))
            }
            print(String(format: "   done in %.1f s: %@", Date().timeIntervalSince(start), folder.path))
        } catch {
            print("   download failed: \(error.localizedDescription)")
        }
    }

    private final class Counter: @unchecked Sendable {
        private let lock = NSLock()
        private var last = -1
        func advance(to value: Int) -> Bool {
            lock.withLock {
                guard value > last else { return false }
                last = value
                return true
            }
        }
    }

    private static func run(_ files: [URL], only: [SpeechModel]? = nil) async {
        let clips = files.compactMap { url -> (String, [Float])? in
            guard let audio = try? AudioFileLoader.load(url: url, targetSampleRate: 16000) else {
                print("cannot read \(url.path)")
                return nil
            }
            return (url.lastPathComponent, audio)
        }
        for engine in SpeechModel.Engine.allCases {
            for size in SpeechModel.Size.allCases {
                let model = SpeechModel(engine: engine, size: size)
                if let only, !only.contains(model) { continue }
                print("== \(engine.rawValue) \(size.rawValue)")
                let start = Date()
                let transcriber: Transcriber
                do {
                    transcriber = engine == .gpu
                        ? try await GPUTranscriber.load(model, offline: true) { _, _ in }
                        : try await NeuralEngineTranscriber.load(size, offline: true) { _, _ in }
                } catch {
                    print("   not loaded: \(error.localizedDescription)")
                    continue
                }
                print(String(format: "   loaded in %.1f s", Date().timeIntervalSince(start)))
                for (name, audio) in clips {
                    // The first run of each also warms the chip up; the second is the steady speed.
                    for attempt in 1...2 {
                        let began = Date()
                        let text: String
                        do {
                            text = try autoreleasepool { try transcriber.transcribe(audio, language: nil) }
                        } catch {
                            text = "error: \(error)"
                        }
                        let seconds = Date().timeIntervalSince(began), length = Double(audio.count) / 16000
                        print(String(format: "   %@ #%d: %.2f s for %.1f s of audio (%.1f× real time): ", name, attempt, seconds, length, length / seconds) + text)
                    }
                }
            }
        }
    }
}
#endif
