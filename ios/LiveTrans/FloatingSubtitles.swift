#if os(iOS)
import AVFoundation
import AVKit
import SwiftUI
import UIKit

/// Subtitles in a Picture in Picture window, which stays above other apps the way music apps
/// show lyrics. iOS only floats video, so each change of text is drawn into a video frame.
@MainActor
final class FloatingSubtitles: NSObject {
    struct Line: Equatable {
        var source: String
        var translation: String
    }

    /// What the window shows: the latest subtitles, oldest first, or a message when there are none.
    struct Content: Equatable {
        var lines: [Line] = []
        var message = ""
        var showSource = true
    }

    static let pixelSize = CGSize(width: 1200, height: 450)

    let view = UIView()
    private let layer = AVSampleBufferDisplayLayer()
    private var controller: AVPictureInPictureController?
    private var shown: Content?
    private var formatDescription: CMVideoFormatDescription?
    private var possibleObservation: NSKeyValueObservation?

    /// Called when the window closes while the app is out of sight, so listening can stop.
    var closedInBackground: (() -> Void)?
    private(set) var isActive = false
    private var startWhenPossible = false

    static var isSupported: Bool { AVPictureInPictureController.isPictureInPictureSupported() }

    override init() {
        super.init()
        layer.videoGravity = .resizeAspect
        layer.backgroundColor = UIColor.black.cgColor
        view.layer.addSublayer(layer)
        view.isUserInteractionEnabled = false
        guard Self.isSupported else { return }
        let source = AVPictureInPictureController.ContentSource(sampleBufferDisplayLayer: layer, playbackDelegate: self)
        let controller = AVPictureInPictureController(contentSource: source)
        controller.delegate = self
        controller.requiresLinearPlayback = true  // there is nothing to skip through
        controller.canStartPictureInPictureAutomaticallyFromInline = true
        // Starting has to wait until iOS is ready, which is a moment after the first frame.
        possibleObservation = controller.observe(\.isPictureInPicturePossible, options: [.new]) { [weak self] controller, _ in
            Task { @MainActor in
                guard let self, self.startWhenPossible, controller.isPictureInPicturePossible else { return }
                self.startWhenPossible = false
                controller.startPictureInPicture()
            }
        }
        self.controller = controller
    }

    func layoutLayer() {
        layer.frame = view.bounds
    }

    func start() {
        guard let controller else { return }
        if controller.isPictureInPicturePossible {
            controller.startPictureInPicture()
        } else {
            startWhenPossible = true
        }
    }

    func stop() {
        startWhenPossible = false
        controller?.stopPictureInPicture()
    }

    func show(_ content: Content) {
        guard content != shown || layer.sampleBufferRenderer.status == .failed else { return }
        shown = content
        guard let buffer = Self.draw(content) else { return }
        enqueue(buffer)
    }

    private func enqueue(_ pixels: CVPixelBuffer) {
        if formatDescription == nil {
            CMVideoFormatDescriptionCreateForImageBuffer(
                allocator: nil, imageBuffer: pixels, formatDescriptionOut: &formatDescription)
        }
        guard let formatDescription else { return }
        var timing = CMSampleTimingInfo(
            duration: .invalid, presentationTimeStamp: CMClockGetTime(CMClockGetHostTimeClock()), decodeTimeStamp: .invalid)
        var sample: CMSampleBuffer?
        CMSampleBufferCreateReadyWithImageBuffer(
            allocator: nil, imageBuffer: pixels, formatDescription: formatDescription,
            sampleTiming: &timing, sampleBufferOut: &sample)
        guard let sample else { return }
        if let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: true),
           CFArrayGetCount(attachments) > 0 {
            let first = unsafeBitCast(CFArrayGetValueAtIndex(attachments, 0), to: CFMutableDictionary.self)
            CFDictionarySetValue(
                first, Unmanaged.passUnretained(kCMSampleAttachmentKey_DisplayImmediately).toOpaque(),
                Unmanaged.passUnretained(kCFBooleanTrue).toOpaque())
        }
        let renderer = layer.sampleBufferRenderer
        if renderer.status == .failed { renderer.flush() }
        renderer.enqueue(sample)
    }

    /// The newest lines at the bottom, as many as fit, like subtitles on a film.
    static func draw(_ content: Content) -> CVPixelBuffer? {
        let size = pixelSize
        var pixels: CVPixelBuffer?
        let attributes: [CFString: Any] = [
            kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary,
            kCVPixelBufferCGImageCompatibilityKey: true,
            kCVPixelBufferCGBitmapContextCompatibilityKey: true,
        ]
        CVPixelBufferCreate(nil, Int(size.width), Int(size.height), kCVPixelFormatType_32BGRA,
                            attributes as CFDictionary, &pixels)
        guard let pixels else { return nil }
        CVPixelBufferLockBaseAddress(pixels, [])
        defer { CVPixelBufferUnlockBaseAddress(pixels, []) }
        guard let context = CGContext(
            data: CVPixelBufferGetBaseAddress(pixels), width: Int(size.width), height: Int(size.height),
            bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(pixels),
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)
        else { return nil }
        context.setFillColor(UIColor.black.cgColor)
        context.fill(CGRect(origin: .zero, size: size))
        // UIKit draws text top-down.
        context.translateBy(x: 0, y: size.height)
        context.scaleBy(x: 1, y: -1)
        UIGraphicsPushContext(context)
        defer { UIGraphicsPopContext() }

        let margin: CGFloat = 36
        let width = size.width - margin * 2
        let paragraph = NSMutableParagraphStyle()
        paragraph.lineBreakMode = .byWordWrapping
        let big: [NSAttributedString.Key: Any] = [
            .font: UIFont.systemFont(ofSize: 62, weight: .semibold), .foregroundColor: UIColor.white,
            .paragraphStyle: paragraph,
        ]
        let small: [NSAttributedString.Key: Any] = [
            .font: UIFont.systemFont(ofSize: 40), .foregroundColor: UIColor(white: 0.7, alpha: 1),
            .paragraphStyle: paragraph,
        ]
        var pieces: [NSAttributedString] = []
        if content.lines.isEmpty {
            pieces = [NSAttributedString(string: content.message, attributes: small)]
        }
        for line in content.lines {
            if content.showSource || line.translation.isEmpty, !line.source.isEmpty {
                pieces.append(NSAttributedString(string: line.source, attributes: line.translation.isEmpty ? big : small))
            }
            if !line.translation.isEmpty {
                pieces.append(NSAttributedString(string: line.translation, attributes: big))
            }
        }
        var bottom = size.height - margin * 0.75
        for piece in pieces.reversed() {
            let height = ceil(piece.boundingRect(
                with: CGSize(width: width, height: .greatestFiniteMagnitude),
                options: [.usesLineFragmentOrigin, .usesFontLeading], context: nil).height)
            // A piece taller than what is left shows its end, which is the newest part.
            piece.draw(with: CGRect(x: margin, y: bottom - height, width: width, height: height),
                       options: [.usesLineFragmentOrigin, .usesFontLeading], context: nil)
            bottom -= height + 12
            if bottom <= 0 { break }
        }
        return pixels
    }
}

extension FloatingSubtitles: AVPictureInPictureControllerDelegate {
    nonisolated func pictureInPictureControllerWillStartPictureInPicture(_ controller: AVPictureInPictureController) {
        Task { @MainActor in self.isActive = true }
    }

    nonisolated func pictureInPictureControllerDidStopPictureInPicture(_ controller: AVPictureInPictureController) {
        Task { @MainActor in
            self.isActive = false
            if UIApplication.shared.applicationState == .background { self.closedInBackground?() }
        }
    }

    nonisolated func pictureInPictureController(
        _ controller: AVPictureInPictureController, failedToStartPictureInPictureWithError error: Error
    ) {
        Task { @MainActor in self.isActive = false }
    }

    nonisolated func pictureInPictureController(
        _ controller: AVPictureInPictureController,
        restoreUserInterfaceForPictureInPictureStopWithCompletionHandler completion: @escaping (Bool) -> Void
    ) {
        completion(true)
    }
}

/// A live source has no timeline: the window shows no progress and nothing to skip.
extension FloatingSubtitles: AVPictureInPictureSampleBufferPlaybackDelegate {
    nonisolated func pictureInPictureController(_ controller: AVPictureInPictureController, setPlaying playing: Bool) {}

    nonisolated func pictureInPictureControllerTimeRangeForPlayback(_ controller: AVPictureInPictureController) -> CMTimeRange {
        CMTimeRange(start: .negativeInfinity, duration: .positiveInfinity)
    }

    nonisolated func pictureInPictureControllerIsPlaybackPaused(_ controller: AVPictureInPictureController) -> Bool {
        false
    }

    nonisolated func pictureInPictureController(
        _ controller: AVPictureInPictureController, didTransitionToRenderSize newRenderSize: CMVideoDimensions
    ) {}

    nonisolated func pictureInPictureController(
        _ controller: AVPictureInPictureController, skipByInterval skipInterval: CMTime,
        completion completionHandler: @escaping () -> Void
    ) {
        completionHandler()
    }
}

/// Where the window's video comes from. It has to be on screen for iOS to float it, so it sits,
/// tiny, in a corner of the app.
struct FloatingSubtitlesSource: UIViewRepresentable {
    let floating: FloatingSubtitles

    func makeUIView(context: Context) -> UIView {
        let host = HostView()
        host.floating = floating
        host.addSubview(floating.view)
        return host
    }

    func updateUIView(_ view: UIView, context: Context) {}

    final class HostView: UIView {
        var floating: FloatingSubtitles?

        override func layoutSubviews() {
            super.layoutSubviews()
            floating?.view.frame = bounds
            floating?.layoutLayer()
        }
    }
}
#endif
