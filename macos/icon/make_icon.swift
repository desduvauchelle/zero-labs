// Draws the app icon (original artwork): dark rounded square, large "0" ring, small waveform inside.
// Usage: swift make_icon.swift <out.iconset dir>
import AppKit

func render(_ px: Int) -> Data {
    let s = CGFloat(px)
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let ctx = NSGraphicsContext.current!.cgContext
    // macOS icon grid: 824/1024 body centred.
    let body = CGRect(x: s * 100 / 1024, y: s * 100 / 1024, width: s * 824 / 1024, height: s * 824 / 1024)
    let path = CGPath(roundedRect: body, cornerWidth: body.width * 0.225, cornerHeight: body.width * 0.225, transform: nil)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.012), blur: s * 0.03, color: NSColor.black.withAlphaComponent(0.35).cgColor)
    ctx.addPath(path); ctx.setFillColor(NSColor(white: 0.1, alpha: 1).cgColor); ctx.fillPath()
    ctx.restoreGState()
    ctx.saveGState(); ctx.addPath(path); ctx.clip()
    let space = CGColorSpaceCreateDeviceRGB()
    let bg = CGGradient(colorsSpace: space, colors: [NSColor(red: 0.13, green: 0.14, blue: 0.20, alpha: 1).cgColor,
                                                     NSColor(red: 0.04, green: 0.04, blue: 0.07, alpha: 1).cgColor] as CFArray, locations: [0, 1])!
    ctx.drawLinearGradient(bg, start: CGPoint(x: body.midX, y: body.maxY), end: CGPoint(x: body.midX, y: body.minY), options: [])
    // The "0" ring: a tall ellipse stroke with a teal-to-violet gradient.
    let ringRect = CGRect(x: body.midX - body.width * 0.27, y: body.midY - body.height * 0.36, width: body.width * 0.54, height: body.height * 0.72)
    let lw = body.width * 0.095
    ctx.saveGState()
    ctx.addEllipse(in: ringRect.insetBy(dx: lw / 2, dy: lw / 2))
    ctx.setLineWidth(lw)
    ctx.replacePathWithStrokedPath()
    ctx.clip()
    let ring = CGGradient(colorsSpace: space, colors: [NSColor(red: 0.30, green: 0.85, blue: 0.80, alpha: 1).cgColor,
                                                       NSColor(red: 0.55, green: 0.45, blue: 0.98, alpha: 1).cgColor] as CFArray, locations: [0, 1])!
    ctx.drawLinearGradient(ring, start: CGPoint(x: ringRect.minX, y: ringRect.maxY), end: CGPoint(x: ringRect.maxX, y: ringRect.minY), options: [])
    ctx.restoreGState()
    // Waveform inside the ring.
    let heights: [CGFloat] = [0.10, 0.22, 0.38, 0.22, 0.30, 0.12, 0.06]
    let barW = body.width * 0.026, gap = body.width * 0.0225
    let total = CGFloat(heights.count) * barW + CGFloat(heights.count - 1) * gap
    var x = body.midX - total / 2
    ctx.setFillColor(NSColor(white: 0.96, alpha: 1).cgColor)
    for h in heights {
        let bh = body.height * h * 0.62
        let r = CGRect(x: x, y: body.midY - bh / 2, width: barW, height: bh)
        ctx.addPath(CGPath(roundedRect: r, cornerWidth: barW / 2, cornerHeight: barW / 2, transform: nil)); ctx.fillPath()
        x += barW + gap
    }
    ctx.restoreGState()
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

let out = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
for (name, px) in [("16", 16), ("16@2x", 32), ("32", 32), ("32@2x", 64), ("128", 128), ("128@2x", 256),
                   ("256", 256), ("256@2x", 512), ("512", 512), ("512@2x", 1024)] {
    try render(px).write(to: out.appendingPathComponent("icon_\(name.replacingOccurrences(of: "@2x", with: "x2")).png"))
}
