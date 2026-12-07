import Foundation
import Observation
import SwiftUI

/// What the Mac listens to.
enum AudioSource: String, CaseIterable, Identifiable {
    case microphone, computer, both

    var id: String { rawValue }
    var name: String {
        switch self {
        case .microphone: return tr("麦克风", "Microphone")
        case .computer: return tr("电脑声音", "Computer Sound")
        case .both: return tr("两者都听", "Both")
        }
    }
}

/// Every app's sound, or only that of the apps chosen.
enum AppChoice: String, CaseIterable, Identifiable {
    case all, chosen

    var id: String { rawValue }
    var name: String {
        switch self {
        case .all: return tr("所有 app", "All Apps")
        case .chosen: return tr("选定的 app", "Chosen Apps")
        }
    }
}

enum SubtitleColor: String, CaseIterable, Identifiable {
    case white, yellow, cyan, green

    var id: String { rawValue }
    var name: String {
        switch self {
        case .white: return tr("白色", "White")
        case .yellow: return tr("黄色", "Yellow")
        case .cyan: return tr("青色", "Cyan")
        case .green: return tr("绿色", "Green")
        }
    }
    var color: Color {
        switch self {
        case .white: return Color(red: 1, green: 1, blue: 1)
        case .yellow: return Color(red: 1, green: 0.86, blue: 0.3)
        case .cyan: return Color(red: 0.45, green: 0.9, blue: 1)
        case .green: return Color(red: 0.55, green: 0.95, blue: 0.55)
        }
    }
}

/// The choices only the Mac has: what to listen to, and how the floating subtitles look.
@Observable
final class MacSettings {
    private let defaults = UserDefaults.standard

    var audioSource: AudioSource { didSet { defaults.set(audioSource.rawValue, forKey: "audioSource") } }
    var appChoice: AppChoice { didSet { defaults.set(appChoice.rawValue, forKey: "appChoice") } }
    /// Bundle identifier to name, so that a chosen app stays listed while it is closed.
    var chosenApps: [String: String] { didSet { defaults.set(chosenApps, forKey: "chosenApps") } }
    var floatingShown: Bool { didSet { defaults.set(floatingShown, forKey: "floatingShown") } }
    var floatingOpacity: Double { didSet { defaults.set(floatingOpacity, forKey: "floatingOpacity") } }
    var floatingFontSize: Double { didSet { defaults.set(floatingFontSize, forKey: "floatingFontSize") } }
    var floatingColor: SubtitleColor { didSet { defaults.set(floatingColor.rawValue, forKey: "floatingColor") } }

    init() {
        let defaults = UserDefaults.standard
        audioSource = AudioSource(rawValue: defaults.string(forKey: "audioSource") ?? "") ?? .microphone
        appChoice = AppChoice(rawValue: defaults.string(forKey: "appChoice") ?? "") ?? .all
        chosenApps = defaults.dictionary(forKey: "chosenApps") as? [String: String] ?? [:]
        floatingShown = defaults.object(forKey: "floatingShown") as? Bool ?? false
        floatingOpacity = defaults.object(forKey: "floatingOpacity") as? Double ?? 0.65
        floatingFontSize = defaults.object(forKey: "floatingFontSize") as? Double ?? 28
        floatingColor = SubtitleColor(rawValue: defaults.string(forKey: "floatingColor") ?? "") ?? .white
    }

    /// The apps whose sound to hear, or nil for all of them.
    var tappedApps: Set<String>? {
        appChoice == .all ? nil : Set(chosenApps.keys)
    }

    static let opacities: [(name: String, value: Double)] = [
        ("10%", 0.1), ("30%", 0.3), ("50%", 0.5), ("65%", 0.65), ("80%", 0.8), (tr("不透明", "Opaque"), 1),
    ]
    static let fontSizes: [(name: String, value: Double)] = [
        (tr("小", "Small"), 20), (tr("较小", "Smaller"), 24), (tr("中", "Medium"), 28),
        (tr("大", "Large"), 34), (tr("特大", "Extra Large"), 42),
    ]
}
