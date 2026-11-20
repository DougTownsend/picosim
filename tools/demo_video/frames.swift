// frames: save stills from a video, to check it without watching it.
//   swift frames.swift video.mp4 OUTDIR t1 t2 ...   (seconds)
import AVFoundation
import AppKit
let a = CommandLine.arguments
let gen = AVAssetImageGenerator(asset: AVURLAsset(url: URL(fileURLWithPath: a[1])))
gen.requestedTimeToleranceBefore = .zero
gen.requestedTimeToleranceAfter = .zero
for t in a[3...] {
    let time = CMTime(seconds: Double(t)!, preferredTimescale: 600)
    guard let cg = try? gen.copyCGImage(at: time, actualTime: nil) else { print("no frame at \(t)"); continue }
    let rep = NSBitmapImageRep(cgImage: cg)
    let png = rep.representation(using: .png, properties: [:])!
    try! png.write(to: URL(fileURLWithPath: "\(a[2])/f_\(t).png"))
}
