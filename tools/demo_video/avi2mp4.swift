// avi2mp4: Godot's Movie Maker MJPEG .avi + narration clips -> one .mp4
// (H.264 video, AAC audio), with only what macOS ships (AVFoundation).
//
//   swift avi2mp4.swift FRAMES_DIR|movie.avi timeline.json out.mp4
// FRAMES_DIR: numbered .jpg frames (fps from timeline.json "fps", default 15)
//
// timeline.json: {"clips": [{"file": "/abs/clip.aiff", "start": 12.4}, ...]}
// (start in seconds from the first frame).  Each clip is placed at its time.

import AVFoundation
import CoreImage
import Foundation

func fail(_ s: String) -> Never { FileHandle.standardError.write((s + "\n").data(using: .utf8)!); exit(1) }

let args = CommandLine.arguments
guard args.count == 4 else { fail("usage: avi2mp4 movie.avi timeline.json out.mp4") }
let aviURL = URL(fileURLWithPath: args[1]), tlURL = URL(fileURLWithPath: args[2]), outURL = URL(fileURLWithPath: args[3])

// ── the frames: a folder of numbered JPEGs (the tour's), or an MJPEG .avi ──
var isDir: ObjCBool = false
FileManager.default.fileExists(atPath: aviURL.path, isDirectory: &isDir)
var jpegs: [URL] = []
var usPerFrame = 66_666, width = 0, height = 0
var frames: [Range<Int>] = []
var avi = Data()
if isDir.boolValue {
    jpegs = (try! FileManager.default.contentsOfDirectory(at: aviURL, includingPropertiesForKeys: nil))
        .filter { $0.pathExtension == "jpg" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
    guard let first = jpegs.first, let img = CIImage(contentsOf: first) else { fail("no frames in \(aviURL.path)") }
    width = Int(img.extent.width); height = Int(img.extent.height)
    if let t = try? JSONSerialization.jsonObject(with: Data(contentsOf: tlURL)) as? [String: Any], let f = t["fps"] as? Int {
        usPerFrame = 1_000_000 / f
    }
} else {
    guard let d = try? Data(contentsOf: aviURL, options: .alwaysMapped) else { fail("cannot read \(aviURL.path)") }
    avi = d
}
func u32(_ o: Int) -> Int { avi.withUnsafeBytes { Int($0.loadUnaligned(fromByteOffset: o, as: UInt32.self)) } }
func tag(_ o: Int) -> String { String(bytes: avi[o..<o + 4], encoding: .ascii) ?? "" }
func walk(_ start: Int, _ end: Int) {
    var o = start
    while o + 8 <= end {
        let t = tag(o), n = u32(o + 4)
        if t == "RIFF" || t == "LIST" { walk(o + 12, min(o + 8 + n, end)) }
        else if t == "avih" { usPerFrame = u32(o + 8); width = u32(o + 8 + 32); height = u32(o + 8 + 36) }
        else if t == "00dc" || t == "00db" { frames.append(o + 8..<o + 8 + n) }
        o += 8 + n + (n & 1)
    }
}
if !isDir.boolValue { walk(0, avi.count) }
let count = isDir.boolValue ? jpegs.count : frames.count
guard count > 0, width > 0 else { fail("no frames found") }
let fps = Int32((1_000_000.0 / Double(usPerFrame)).rounded())
print("frames \(count) at \(fps) fps, \(width)x\(height)")

// ── video only: JPEG frames -> H.264 ──
let tmpVideo = outURL.deletingPathExtension().appendingPathExtension("video.mov")
try? FileManager.default.removeItem(at: tmpVideo)
let writer = try! AVAssetWriter(outputURL: tmpVideo, fileType: .mov)
let vin = AVAssetWriterInput(mediaType: .video, outputSettings: [
    AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height,
    AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: 9_000_000, AVVideoMaxKeyFrameIntervalKey: Int(fps) * 4]])
vin.expectsMediaDataInRealTime = false
let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: vin, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
    kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height])
writer.add(vin)
writer.startWriting()
writer.startSession(atSourceTime: .zero)
let ctx = CIContext()
for i in 0..<count {
    autoreleasepool {
        while !vin.isReadyForMoreMediaData { Thread.sleep(forTimeInterval: 0.002) }
        let image = isDir.boolValue ? CIImage(contentsOf: jpegs[i]) : CIImage(data: avi.subdata(in: frames[i]))
        guard let img = image, let pool = adaptor.pixelBufferPool else { return }
        var pb: CVPixelBuffer?
        CVPixelBufferPoolCreatePixelBuffer(nil, pool, &pb)
        guard let buf = pb else { return }
        ctx.render(img, to: buf)
        adaptor.append(buf, withPresentationTime: CMTime(value: CMTimeValue(i), timescale: fps))
    }
    if i % 1000 == 0 { print("  video \(i)/\(count)") }
}
vin.markAsFinished()
let done = DispatchSemaphore(value: 0)
writer.finishWriting { done.signal() }
done.wait()
guard writer.status == .completed else { fail("video write failed: \(String(describing: writer.error))") }

// ── add the narration and export ──
struct Clip: Decodable { let file: String; let start: Double }
struct Timeline: Decodable { let clips: [Clip] }
guard let tl = try? JSONDecoder().decode(Timeline.self, from: Data(contentsOf: tlURL)) else { fail("bad timeline") }
let comp = AVMutableComposition()
let vAsset = AVURLAsset(url: tmpVideo)
let vTrack = comp.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid)!
let sem = DispatchSemaphore(value: 0)
let srcV = vAsset.tracks(withMediaType: .video).first
let vDur = vAsset.duration
try! vTrack.insertTimeRange(CMTimeRange(start: .zero, duration: vDur), of: srcV!, at: .zero)
let aTrack = comp.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)!
for c in tl.clips {
    let a = AVURLAsset(url: URL(fileURLWithPath: c.file))
    let t = a.tracks(withMediaType: .audio).first
    let d = a.duration
    guard let src = t else { print("  skip \(c.file)"); continue }
    let at = CMTime(seconds: c.start, preferredTimescale: 600)
    if at >= vDur { continue }
    let len = CMTimeMinimum(d, vDur - at)
    try? aTrack.insertTimeRange(CMTimeRange(start: .zero, duration: len), of: src, at: at)
}
try? FileManager.default.removeItem(at: outURL)
guard let ex = AVAssetExportSession(asset: comp, presetName: AVAssetExportPresetHighestQuality) else { fail("no export session") }
ex.outputURL = outURL
ex.outputFileType = .mp4
ex.exportAsynchronously { sem.signal() }
sem.wait()
guard ex.status == .completed else { fail("export failed: \(String(describing: ex.error))") }
try? FileManager.default.removeItem(at: tmpVideo)
print("wrote \(outURL.path)")
