// Captures the computer's sound through a Core Audio process tap (macOS 14.2+) for
// livetrans/system_audio_mac.py. Unlike screen capture, a tap does not make macOS
// silence notifications, and it hears background processes such as FaceTime's.
// Build: packaging/build_helpers.sh.
//
// livetrans-audio-tap list <pid to leave out>
//     Prints the apps using audio as a JSON array of {"bundle", "name", "playing"}.
// livetrans-audio-tap capture <sample rate> <pid to leave out>
//     Reads {"apps": null} (every app) or {"apps": [bundle ids]} as its first line, writes
//     "ready\n", then mono float32 samples. Further such lines change the apps; it stops
//     when stdin closes. Errors go to stderr, with a nonzero exit.
import AVFoundation
import AppKit
import CoreAudio
import Foundation

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

func check(_ status: OSStatus, _ what: String) {
    if status != noErr { fail("\(what) failed (\(status))") }
}

func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(
        mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
}

let system = AudioObjectID(kAudioObjectSystemObject)

func processObjects() -> [AudioObjectID] {
    var where_ = address(kAudioHardwarePropertyProcessObjectList)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(system, &where_, 0, nil, &size) == noErr else { return [] }
    var objects = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(system, &where_, 0, nil, &size, &objects) == noErr else { return [] }
    return objects
}

func pid(of object: AudioObjectID) -> pid_t? {
    var where_ = address(kAudioProcessPropertyPID)
    var pid: pid_t = 0
    var size = UInt32(MemoryLayout<pid_t>.size)
    return AudioObjectGetPropertyData(object, &where_, 0, nil, &size, &pid) == noErr ? pid : nil
}

func isPlaying(_ object: AudioObjectID) -> Bool {
    var where_ = address(kAudioProcessPropertyIsRunningOutput)
    var running: UInt32 = 0
    var size = UInt32(MemoryLayout<UInt32>.size)
    return AudioObjectGetPropertyData(object, &where_, 0, nil, &size, &running) == noErr && running != 0
}

func bundleID(of object: AudioObjectID) -> String? {
    var where_ = address(kAudioProcessPropertyBundleID)
    var value: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    guard AudioObjectGetPropertyData(object, &where_, 0, nil, &size, &value) == noErr,
        let id = value?.takeRetainedValue() as String?, !id.isEmpty
    else { return nil }
    return id
}

// Apps play sound through helpers: Chrome's renderers, WebKit's GPU process for Safari.
// macOS records which app each helper works for, though only through this private call.
typealias ResponsibleFor = @convention(c) (pid_t) -> pid_t
let responsibleFor: ResponsibleFor? = dlsym(
    UnsafeMutableRawPointer(bitPattern: -2), "responsibility_get_pid_responsible_for_pid"
).map { unsafeBitCast($0, to: ResponsibleFor.self) }

/// The app a process plays sound for, if it is one the user would recognize.
func owningApp(_ pid: pid_t) -> NSRunningApplication? {
    let owner = responsibleFor?(pid) ?? pid
    for candidate in [owner, pid] {
        if let app = NSRunningApplication(processIdentifier: candidate), app.activationPolicy == .regular,
            app.bundleIdentifier != nil
        {
            return app
        }
    }
    return nil
}

// Call audio is played by a daemon, not by the app showing the call.
let daemonsFor = ["com.apple.FaceTime": ["com.apple.avconferenced"]]

/// Process objects to tap: those of the chosen apps, or all but `leftOut` when nil.
func processesToTap(apps: Set<String>?, leftOut: [pid_t]) -> [AudioObjectID] {
    processObjects().filter { object in
        guard let pid = pid(of: object) else { return false }
        guard let apps else { return leftOut.contains(pid) }
        if let id = bundleID(of: object), apps.contains(where: { daemonsFor[$0]?.contains(id) ?? false }) {
            return true
        }
        let id = owningApp(pid)?.bundleIdentifier ?? bundleID(of: object)
        return id.map(apps.contains) ?? false
    }
}

func listApps(leftOut: pid_t) {
    var apps: [String: [String: Any]] = [:]
    for object in processObjects() {
        guard let pid = pid(of: object), let app = owningApp(pid), app.processIdentifier != leftOut,
            let id = app.bundleIdentifier
        else { continue }
        let playing = isPlaying(object) || (apps[id]?["playing"] as? Bool ?? false)
        apps[id] = ["bundle": id, "name": app.localizedName ?? id, "playing": playing]
    }
    let sorted = apps.values.sorted {
        ($0["name"] as! String).localizedStandardCompare($1["name"] as! String) == .orderedAscending
    }
    let data = try! JSONSerialization.data(withJSONObject: sorted)
    FileHandle.standardOutput.write(data + "\n".data(using: .utf8)!)
}

/// The apps in a {"apps": ...} line: nil for every app.
func parseApps(_ line: String) -> Set<String>? {
    guard let data = line.data(using: .utf8),
        let message = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    else { fail("Unreadable request: \(line)") }
    return (message["apps"] as? [String]).map(Set.init)
}

func capture(sampleRate: Double, leftOut: pid_t) {
    let leftOut = [leftOut, getpid()]
    guard let first = readLine() else { exit(0) }
    var apps = parseApps(first)

    let tapDescription = CATapDescription()
    tapDescription.uuid = UUID()
    tapDescription.isPrivate = true
    tapDescription.isMixdown = true
    tapDescription.isMono = false
    tapDescription.muteBehavior = .unmuted
    // Start with every app: a tap of apps that are all silent would never start.
    tapDescription.isExclusive = true
    tapDescription.processes = processesToTap(apps: nil, leftOut: leftOut)
    var tap = AudioObjectID(kAudioObjectUnknown)
    check(AudioHardwareCreateProcessTap(tapDescription, &tap), "Creating the audio tap")

    let queue = DispatchQueue(label: "livetrans.audio-tap")

    /// Follow apps that start, stop or change what they are, and changes of choice.
    func update() {
        let processes = processesToTap(apps: apps, leftOut: leftOut)
        let exclusive = apps == nil
        if processes == tapDescription.processes && exclusive == tapDescription.isExclusive { return }
        tapDescription.processes = processes
        tapDescription.isExclusive = exclusive
        var where_ = address(kAudioTapPropertyDescription)
        var description = tapDescription
        let status = withUnsafeMutablePointer(to: &description) {
            AudioObjectSetPropertyData(tap, &where_, 0, nil, UInt32(MemoryLayout<CATapDescription>.size), $0)
        }
        if status != noErr {
            FileHandle.standardError.write("Changing the tap failed (\(status))\n".data(using: .utf8)!)
        }
    }
    var listAddress = address(kAudioHardwarePropertyProcessObjectList)
    AudioObjectAddPropertyListenerBlock(system, &listAddress, queue) { _, _ in update() }

    var formatAddress = address(kAudioTapPropertyFormat)
    var tapFormat = AudioStreamBasicDescription()
    var formatSize = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
    check(AudioObjectGetPropertyData(tap, &formatAddress, 0, nil, &formatSize, &tapFormat), "Reading the tap format")
    guard let inputFormat = AVAudioFormat(streamDescription: &tapFormat),
        let outputFormat = AVAudioFormat(
            commonFormat: .pcmFormatFloat32, sampleRate: sampleRate, channels: 1, interleaved: false),
        let converter = AVAudioConverter(from: inputFormat, to: outputFormat)
    else { fail("Unsupported tap format") }
    converter.downmix = true

    // A tap is read through a private aggregate device that contains only the tap.
    let aggregateDescription: [String: Any] = [
        kAudioAggregateDeviceNameKey: "LiveTrans",
        kAudioAggregateDeviceUIDKey: UUID().uuidString,
        kAudioAggregateDeviceIsPrivateKey: true,
        kAudioAggregateDeviceTapAutoStartKey: true,
        kAudioAggregateDeviceTapListKey: [
            [kAudioSubTapUIDKey: tapDescription.uuid.uuidString, kAudioSubTapDriftCompensationKey: true]
        ],
    ]
    var device = AudioObjectID(kAudioObjectUnknown)
    check(
        AudioHardwareCreateAggregateDevice(aggregateDescription as CFDictionary, &device),
        "Creating the aggregate device")

    let output = FileHandle.standardOutput
    var procID: AudioDeviceIOProcID?
    check(
        AudioDeviceCreateIOProcIDWithBlock(&procID, device, queue) { _, inputData, _, _, _ in
            guard
                let input = AVAudioPCMBuffer(pcmFormat: inputFormat, bufferListNoCopy: inputData, deallocator: nil),
                input.frameLength > 0
            else { return }
            let capacity = AVAudioFrameCount(Double(input.frameLength) * sampleRate / inputFormat.sampleRate) + 32
            guard let converted = AVAudioPCMBuffer(pcmFormat: outputFormat, frameCapacity: capacity) else { return }
            var given = false
            converter.convert(to: converted, error: nil) { _, status in
                if given {
                    status.pointee = .noDataNow
                    return nil
                }
                given = true
                status.pointee = .haveData
                return input
            }
            if converted.frameLength > 0, let samples = converted.floatChannelData?[0] {
                output.write(Data(bytes: samples, count: Int(converted.frameLength) * MemoryLayout<Float>.size))
            }
        }, "Reading the aggregate device")
    check(AudioDeviceStart(device, procID), "Starting the capture")
    queue.sync(execute: update)
    output.write("ready\n".data(using: .utf8)!)

    // LiveTrans closes stdin to stop, and stdin also closes if it quits.
    while let line = readLine() {
        let chosen = parseApps(line)
        queue.sync {
            apps = chosen
            update()
        }
    }
    AudioDeviceStop(device, procID)
    AudioDeviceDestroyIOProcID(device, procID!)
    AudioHardwareDestroyAggregateDevice(device)
    AudioHardwareDestroyProcessTap(tap)
}

let arguments = CommandLine.arguments
if arguments.count == 3, arguments[1] == "list", let leftOut = Int32(arguments[2]) {
    listApps(leftOut: leftOut)
} else if arguments.count == 4, arguments[1] == "capture", let rate = Double(arguments[2]),
    let leftOut = Int32(arguments[3])
{
    capture(sampleRate: rate, leftOut: leftOut)
} else {
    fail("usage: livetrans-audio-tap list <pid> | capture <sample rate> <pid>")
}
