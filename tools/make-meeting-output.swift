// Creates a macOS multi-output device "Meeting Copilot Output" = your speakers + BlackHole 2ch,
// so you hear the meeting AND the copilot gets a clean copy of it through BlackHole.
// Run: swift tools/make-meeting-output.swift            (uses the built-in speakers)
//      swift tools/make-meeting-output.swift "<speaker device name>"
import CoreAudio
import Foundation

func prop<T>(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> T? {
    var addr = AudioObjectPropertyAddress(mSelector: sel, mScope: scope, mElement: kAudioObjectPropertyElementMain)
    var size = UInt32(MemoryLayout<T>.size)
    let ptr = UnsafeMutablePointer<T>.allocate(capacity: 1)
    defer { ptr.deallocate() }
    guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, ptr) == noErr else { return nil }
    return ptr.pointee
}

func devices() -> [AudioObjectID] {
    var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDevices, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size)
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &ids)
    return ids
}

func name(_ id: AudioObjectID) -> String { (prop(id, kAudioObjectPropertyName) as CFString?).map { $0 as String } ?? "" }
func uid(_ id: AudioObjectID) -> String { (prop(id, kAudioDevicePropertyDeviceUID) as CFString?).map { $0 as String } ?? "" }
func hasOutput(_ id: AudioObjectID) -> Bool {
    var addr = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreams, mScope: kAudioObjectPropertyScopeOutput, mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    AudioObjectGetPropertyDataSize(id, &addr, 0, nil, &size)
    return size > 0
}

let wanted = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : nil
let outs = devices().filter(hasOutput)
let target = "Meeting Copilot Output"
if outs.contains(where: { name($0) == target }) {
    print("'\(target)' already exists. Nothing to do."); exit(0)
}
guard let bh = outs.first(where: { name($0).hasPrefix("BlackHole") }) else {
    print("BlackHole is not installed (brew install --cask blackhole-2ch)."); exit(1)
}
let spk = outs.first(where: { d in
    if let w = wanted { return name(d) == w }
    let n = name(d).lowercased()
    return (n.contains("speaker") || n.contains("built-in output")) && !n.hasPrefix("blackhole")
})
guard let speakers = spk else {
    print("Speakers not found. Output devices: " + outs.map(name).joined(separator: ", ")); exit(1)
}
let desc: [String: Any] = [
    kAudioAggregateDeviceNameKey: target,
    kAudioAggregateDeviceUIDKey: "meeting-copilot-output",
    kAudioAggregateDeviceIsStackedKey: 1,  // multi-output: the same sound to every device
    kAudioAggregateDeviceMainSubDeviceKey: uid(speakers),
    kAudioAggregateDeviceSubDeviceListKey: [
        [kAudioSubDeviceUIDKey: uid(speakers)],
        [kAudioSubDeviceUIDKey: uid(bh), kAudioSubDeviceDriftCompensationKey: 1],
    ],
]
var newID: AudioObjectID = 0
let err = AudioHardwareCreateAggregateDevice(desc as CFDictionary, &newID)
if err != noErr { print("Could not create the device (error \(err))."); exit(1) }
print("Created '\(target)' = \(name(speakers)) + \(name(bh)).")
