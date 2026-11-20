// sheet: a contact sheet of stills from a video (3 x 2 tiles, time stamped).
//   swift sheet.swift video.mp4 out.png t1 t2 ... t6   (seconds)
import AVFoundation
import AppKit
let a = CommandLine.arguments
let gen = AVAssetImageGenerator(asset: AVURLAsset(url: URL(fileURLWithPath: a[1])))
gen.requestedTimeToleranceBefore = .zero
gen.requestedTimeToleranceAfter = .zero
let tw = 1000, th = 600, cols = 3
let times = Array(a[3...])
let rows = (times.count + cols - 1) / cols
let img = NSImage(size: NSSize(width: tw * cols, height: th * rows))
img.lockFocus()
NSColor.black.setFill(); NSRect(x: 0, y: 0, width: tw * cols, height: th * rows).fill()
for (i, t) in times.enumerated() {
    guard let cg = try? gen.copyCGImage(at: CMTime(seconds: Double(t)!, preferredTimescale: 600), actualTime: nil) else { continue }
    let x = (i % cols) * tw, y = (rows - 1 - i / cols) * th
    NSImage(cgImage: cg, size: .zero).draw(in: NSRect(x: x, y: y, width: tw, height: th))
    let s = Int(Double(t)!)
    (String(format: "%d:%02d", s / 60, s % 60) as NSString).draw(at: NSPoint(x: x + 8, y: y + th - 30),
        withAttributes: [.font: NSFont.boldSystemFont(ofSize: 22), .foregroundColor: NSColor.red, .backgroundColor: NSColor.white])
}
img.unlockFocus()
let rep = NSBitmapImageRep(data: img.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: a[2]))
