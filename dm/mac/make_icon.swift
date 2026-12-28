import AppKit
import CoreGraphics
import Foundation

// Renders a crisp macOS squircle app icon for NxNative.app.
// Usage: swift make_icon.swift <out.icns | out.png>
let outPath = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "AppIcon.icns"

func renderIconPNG(pixels size: Int) -> Data {
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: size,
        pixelsHigh: size,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .calibratedRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else {
        fputs("Failed to create bitmap\n", stderr)
        exit(1)
    }

    NSGraphicsContext.saveGraphicsState()
    guard let nsCtx = NSGraphicsContext(bitmapImageRep: rep) else {
        fputs("Failed to create graphics context\n", stderr)
        exit(1)
    }
    NSGraphicsContext.current = nsCtx
    let ctx = nsCtx.cgContext
    let scale = CGFloat(size) / 1024.0
    ctx.scaleBy(x: scale, y: scale)

    let cs = CGColorSpaceCreateDeviceRGB()
    func color(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 1.0) -> CGColor {
        CGColor(colorSpace: cs, components: [r, g, b, a])!
    }

    // Apple HIG macOS icon body: 824x824 centered inside 1024x1024 canvas
    let canvas: CGFloat = 1024
    let pad: CGFloat = 100
    let bodyRect = CGRect(x: pad, y: pad, width: canvas - pad * 2, height: canvas - pad * 2)
    let cornerRadius: CGFloat = 186
    let bodyPath = CGPath(roundedRect: bodyRect, cornerWidth: cornerRadius, cornerHeight: cornerRadius, transform: nil)

    // Outer drop shadow
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -18), blur: 36, color: color(0, 0, 0, 0.38))
    ctx.addPath(bodyPath)
    ctx.setFillColor(color(0.09, 0.10, 0.14, 1.0))
    ctx.fillPath()
    ctx.restoreGState()

    // Clip to squircle body
    ctx.saveGState()
    ctx.addPath(bodyPath)
    ctx.clip()

    // Background slate/obsidian vertical gradient
    if let bgGrad = CGGradient(
        colorsSpace: cs,
        colors: [
            color(0.18, 0.20, 0.27, 1.0),
            color(0.10, 0.11, 0.16, 1.0),
            color(0.06, 0.07, 0.10, 1.0)
        ] as CFArray,
        locations: [0.0, 0.55, 1.0]
    ) {
        ctx.drawLinearGradient(
            bgGrad,
            start: CGPoint(x: 512, y: bodyRect.maxY),
            end: CGPoint(x: 512, y: bodyRect.minY),
            options: []
        )
    }

    // Soft top ambient glow (startRadius 0 so no center hole)
    if let glow = CGGradient(
        colorsSpace: cs,
        colors: [color(0.45, 0.65, 1.0, 0.18), color(0.45, 0.65, 1.0, 0.0)] as CFArray,
        locations: [0.0, 1.0]
    ) {
        ctx.drawRadialGradient(
            glow,
            startCenter: CGPoint(x: 512, y: bodyRect.maxY - 60),
            startRadius: 0,
            endCenter: CGPoint(x: 512, y: bodyRect.maxY - 60),
            endRadius: 520,
            options: []
        )
    }

    // Handheld console silhouette
    let consoleW: CGFloat = 620
    let consoleH: CGFloat = 330
    let consoleX = (canvas - consoleW) / 2
    let consoleY = (canvas - consoleH) / 2 + 28
    let joyW: CGFloat = 114
    let screenGap: CGFloat = 14
    let consoleRadius: CGFloat = 78

    func halfPillPath(rect: CGRect, radius: CGFloat, leftRounded: Bool) -> CGPath {
        let p = CGMutablePath()
        let minX = rect.minX, maxX = rect.maxX, minY = rect.minY, maxY = rect.maxY
        let r = min(radius, rect.width, rect.height / 2)
        let innerR: CGFloat = 14
        if leftRounded {
            p.move(to: CGPoint(x: maxX - innerR, y: maxY))
            p.addArc(tangent1End: CGPoint(x: maxX, y: maxY), tangent2End: CGPoint(x: maxX, y: maxY - innerR), radius: innerR)
            p.addLine(to: CGPoint(x: maxX, y: minY + innerR))
            p.addArc(tangent1End: CGPoint(x: maxX, y: minY), tangent2End: CGPoint(x: maxX - innerR, y: minY), radius: innerR)
            p.addLine(to: CGPoint(x: minX + r, y: minY))
            p.addArc(tangent1End: CGPoint(x: minX, y: minY), tangent2End: CGPoint(x: minX, y: minY + r), radius: r)
            p.addLine(to: CGPoint(x: minX, y: maxY - r))
            p.addArc(tangent1End: CGPoint(x: minX, y: maxY), tangent2End: CGPoint(x: minX + r, y: maxY), radius: r)
            p.closeSubpath()
        } else {
            p.move(to: CGPoint(x: minX + innerR, y: maxY))
            p.addLine(to: CGPoint(x: maxX - r, y: maxY))
            p.addArc(tangent1End: CGPoint(x: maxX, y: maxY), tangent2End: CGPoint(x: maxX, y: maxY - r), radius: r)
            p.addLine(to: CGPoint(x: maxX, y: minY + r))
            p.addArc(tangent1End: CGPoint(x: maxX, y: minY), tangent2End: CGPoint(x: maxX - r, y: minY), radius: r)
            p.addLine(to: CGPoint(x: minX + innerR, y: minY))
            p.addArc(tangent1End: CGPoint(x: minX, y: minY), tangent2End: CGPoint(x: minX, y: minY + innerR), radius: innerR)
            p.addLine(to: CGPoint(x: minX, y: maxY - innerR))
            p.addArc(tangent1End: CGPoint(x: minX, y: maxY), tangent2End: CGPoint(x: minX + innerR, y: maxY), radius: innerR)
            p.closeSubpath()
        }
        return p
    }

    let leftRect = CGRect(x: consoleX, y: consoleY, width: joyW, height: consoleH)
    let rightRect = CGRect(x: consoleX + consoleW - joyW, y: consoleY, width: joyW, height: consoleH)
    let centerRect = CGRect(
        x: leftRect.maxX + screenGap,
        y: consoleY + 6,
        width: rightRect.minX - leftRect.maxX - screenGap * 2,
        height: consoleH - 12
    )

    // Left Joy-Con (electric cyan)
    let leftPath = halfPillPath(rect: leftRect, radius: consoleRadius, leftRounded: true)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 20, color: color(0, 0, 0, 0.45))
    ctx.addPath(leftPath)
    ctx.setFillColor(color(0.05, 0.72, 0.94, 1.0))
    ctx.fillPath()
    ctx.restoreGState()

    ctx.saveGState()
    ctx.addPath(leftPath)
    ctx.clip()
    if let g = CGGradient(colorsSpace: cs, colors: [color(0.16, 0.82, 1.0, 1.0), color(0.02, 0.56, 0.84, 1.0)] as CFArray, locations: [0, 1]) {
        ctx.drawLinearGradient(g, start: CGPoint(x: leftRect.midX, y: leftRect.maxY), end: CGPoint(x: leftRect.midX, y: leftRect.minY), options: [])
    }
    ctx.restoreGState()

    ctx.setFillColor(color(0.06, 0.08, 0.12, 0.85))
    ctx.fillEllipse(in: CGRect(x: leftRect.midX - 24, y: leftRect.maxY - 122, width: 48, height: 48))

    // Right Joy-Con (coral red)
    let rightPath = halfPillPath(rect: rightRect, radius: consoleRadius, leftRounded: false)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 20, color: color(0, 0, 0, 0.45))
    ctx.addPath(rightPath)
    ctx.setFillColor(color(0.98, 0.28, 0.25, 1.0))
    ctx.fillPath()
    ctx.restoreGState()

    ctx.saveGState()
    ctx.addPath(rightPath)
    ctx.clip()
    if let g = CGGradient(colorsSpace: cs, colors: [color(1.0, 0.39, 0.33, 1.0), color(0.86, 0.16, 0.20, 1.0)] as CFArray, locations: [0, 1]) {
        ctx.drawLinearGradient(g, start: CGPoint(x: rightRect.midX, y: rightRect.maxY), end: CGPoint(x: rightRect.midX, y: rightRect.minY), options: [])
    }
    ctx.restoreGState()

    ctx.setFillColor(color(0.06, 0.08, 0.12, 0.85))
    ctx.fillEllipse(in: CGRect(x: rightRect.midX - 24, y: rightRect.minY + 74, width: 48, height: 48))

    // Center display
    let screenPath = CGPath(roundedRect: centerRect, cornerWidth: 26, cornerHeight: 26, transform: nil)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 20, color: color(0, 0, 0, 0.50))
    ctx.addPath(screenPath)
    ctx.setFillColor(color(0.14, 0.16, 0.22, 1.0))
    ctx.fillPath()
    ctx.restoreGState()

    ctx.saveGState()
    ctx.addPath(screenPath)
    ctx.clip()
    if let sg = CGGradient(colorsSpace: cs, colors: [color(0.22, 0.25, 0.34, 1.0), color(0.10, 0.12, 0.18, 1.0)] as CFArray, locations: [0, 1]) {
        ctx.drawLinearGradient(sg, start: CGPoint(x: centerRect.midX, y: centerRect.maxY), end: CGPoint(x: centerRect.midX, y: centerRect.minY), options: [])
    }
    ctx.restoreGState()

    ctx.addPath(screenPath)
    ctx.setStrokeColor(color(1, 1, 1, 0.18))
    ctx.setLineWidth(4)
    ctx.strokePath()

    // Centered Play triangle
    let triW: CGFloat = 104
    let triH: CGFloat = 122
    let cx = centerRect.midX + 8
    let cy = centerRect.midY
    let playPath = CGMutablePath()
    playPath.move(to: CGPoint(x: cx - triW * 0.48, y: cy + triH * 0.5))
    playPath.addLine(to: CGPoint(x: cx + triW * 0.52, y: cy))
    playPath.addLine(to: CGPoint(x: cx - triW * 0.48, y: cy - triH * 0.5))
    playPath.closeSubpath()

    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -4), blur: 14, color: color(0.2, 0.85, 1.0, 0.35))
    ctx.addPath(playPath)
    ctx.setFillColor(color(0.96, 0.98, 1.0, 0.96))
    ctx.fillPath()
    ctx.restoreGState()

    // "nxnative" wordmark below console
    let label = "nxnative"
    let attrs: [NSAttributedString.Key: Any] = [
        .font: NSFont.systemFont(ofSize: 96, weight: .bold),
        .foregroundColor: NSColor(calibratedWhite: 0.94, alpha: 0.88)
    ]
    let title = NSMutableAttributedString(string: label, attributes: attrs)
    title.addAttribute(.kern, value: 2.0, range: NSRange(location: 0, length: label.utf16.count - 1))
    let titleSize = title.size()
    title.draw(at: NSPoint(x: (canvas - titleSize.width) / 2, y: bodyRect.minY + 80))

    // Inner specular rim highlight
    ctx.addPath(bodyPath)
    ctx.setStrokeColor(color(1, 1, 1, 0.14))
    ctx.setLineWidth(5)
    ctx.strokePath()

    ctx.restoreGState()
    NSGraphicsContext.restoreGraphicsState()

    guard let png = rep.representation(using: .png, properties: [:]) else {
        fputs("Failed to encode PNG\n", stderr)
        exit(1)
    }
    return png
}

func appendUInt32BE(_ data: inout Data, _ value: UInt32) {
    var be = value.bigEndian
    withUnsafeBytes(of: &be) { data.append(contentsOf: $0) }
}

if outPath.lowercased().hasSuffix(".png") {
    try renderIconPNG(pixels: 1024).write(to: URL(fileURLWithPath: outPath))
} else {
    // Standard Apple ICNS container with PNG-encoded chunks for all standard + Retina sizes.
    let specs: [(String, Int)] = [
        ("icp4", 16),
        ("icp5", 32),
        ("icp6", 64),
        ("ic07", 128),
        ("ic08", 256),
        ("ic09", 512),
        ("ic10", 1024),
        ("ic11", 32),
        ("ic12", 64),
        ("ic13", 256),
        ("ic14", 512)
    ]

    var pngCache: [Int: Data] = [:]
    var body = Data()
    for (tag, px) in specs {
        let png = pngCache[px] ?? {
            let d = renderIconPNG(pixels: px)
            pngCache[px] = d
            return d
        }()
        body.append(contentsOf: tag.utf8)
        appendUInt32BE(&body, UInt32(8 + png.count))
        body.append(png)
    }

    var icns = Data("icns".utf8)
    appendUInt32BE(&icns, UInt32(8 + body.count))
    icns.append(body)
    try icns.write(to: URL(fileURLWithPath: outPath))
}
