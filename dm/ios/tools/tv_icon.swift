// Apple TV app icon from one image of any shape: a layered image stack (the parallax on the home screen) and the Top Shelf banners, written into an asset catalog.
// Usage: tv_icon.swift <image> <Assets.xcassets> [--bg <image | #RRGGBB>] [--shelf <image>]   write AppIcon.brandassets (build_ipa.sh with DM_TVOS=1)
//        tv_icon.swift <image> --preview <out.png> [--bg ...]                                  write what the home screen shows, for a front end
// --bg: the icon's back layer (an image, filling it, or a colour); the art then sits whole on it as the front layer. --shelf: the Top Shelf banners' image, filling them
// (default: the icon's back with the art, as below).
// Wide art fills the icon edge to edge. Art closer to a square (a game's cover, its 256x256 icon) sits whole on a blurred, darkened copy of itself. tvOS needs opaque back layers and at least two layers.
import AppKit
import CoreImage

let wideEnough = 1.4   // width / height from which art fills the icon (the icon is 5:3, about 1.67)

func fail(_ message: String) -> Never { FileHandle.standardError.write(Data("tv_icon: \(message)\n".utf8)); exit(1) }

func loadImage(_ path: String) -> CGImage {
    guard let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, [kCGImageSourceShouldAllowFloat: false] as CFDictionary) else { fail("cannot read the image \(path)") }
    return image
}

func bitmap(_ w: Int, _ h: Int) -> CGContext {
    guard let c = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { fail("cannot make a \(w)x\(h) bitmap") }
    c.interpolationQuality = .high
    return c
}

func fillRect(_ art: CGImage, _ w: Int, _ h: Int) -> CGRect {   // covers the canvas, cropped
    let s = max(Double(w) / Double(art.width), Double(h) / Double(art.height))
    let dw = Double(art.width) * s, dh = Double(art.height) * s
    return CGRect(x: (Double(w) - dw) / 2, y: (Double(h) - dh) / 2, width: dw, height: dh)
}

func fitRect(_ art: CGImage, _ w: Int, _ h: Int, inset: Double) -> CGRect {   // whole, centered
    let s = min(Double(w) * inset / Double(art.width), Double(h) * inset / Double(art.height))
    let dw = Double(art.width) * s, dh = Double(art.height) * s
    return CGRect(x: (Double(w) - dw) / 2, y: (Double(h) - dh) / 2, width: dw, height: dh)
}

func blurred(_ art: CGImage, _ w: Int, _ h: Int) -> CGImage {
    let c = bitmap(w, h)
    c.draw(art, in: fillRect(art, w, h))
    let input = CIImage(cgImage: c.makeImage()!).clampedToExtent()
    let blur = CIFilter(name: "CIGaussianBlur", parameters: [kCIInputImageKey: input, kCIInputRadiusKey: Double(h) * 0.06])!
    let extent = CGRect(x: 0, y: 0, width: w, height: h)
    return CIContext().createCGImage(blur.outputImage!.cropped(to: extent), from: extent)!
}

func wide(_ art: CGImage) -> Bool { background == nil && Double(art.width) / Double(art.height) >= wideEnough }

enum Background { case color(CGColor), image(CGImage) }
var background: Background? = nil
var shelfArt: CGImage? = nil

func parseColor(_ text: String) -> CGColor? {
    var hex = text.hasPrefix("#") ? String(text.dropFirst()) : text
    if hex.count == 3 { hex = hex.map { "\($0)\($0)" }.joined() }
    guard hex.count == 6, let v = UInt32(hex, radix: 16) else { return nil }
    return CGColor(srgbRed: Double((v >> 16) & 0xff) / 255, green: Double((v >> 8) & 0xff) / 255, blue: Double(v & 0xff) / 255, alpha: 1)
}

func backLayer(_ art: CGImage, _ w: Int, _ h: Int) -> CGImage {   // opaque: tvOS refuses an icon whose back layer has transparency
    let c = bitmap(w, h)
    c.setFillColor(CGColor(srgbRed: 0.05, green: 0.05, blue: 0.07, alpha: 1))
    c.fill(CGRect(x: 0, y: 0, width: w, height: h))
    if let bg = background {
        switch bg {
        case .color(let color): c.setFillColor(color); c.fill(CGRect(x: 0, y: 0, width: w, height: h))
        case .image(let image): c.draw(image, in: fillRect(image, w, h))
        }
    } else if wide(art) { c.draw(art, in: fillRect(art, w, h)) } else {
        c.draw(blurred(art, w, h), in: CGRect(x: 0, y: 0, width: w, height: h))
        c.setFillColor(CGColor(srgbRed: 0, green: 0, blue: 0, alpha: 0.35))
        c.fill(CGRect(x: 0, y: 0, width: w, height: h))
    }
    return c.makeImage()!
}

func frontLayer(_ art: CGImage, _ w: Int, _ h: Int) -> CGImage {   // transparent around the art
    let c = bitmap(w, h)
    if wide(art) {   // The middle of the art lifted off the back, so the parallax has something to move; its edges fade into the same picture below
        let colors = [CGColor(gray: 1, alpha: 1), CGColor(gray: 1, alpha: 1), CGColor(gray: 1, alpha: 0)] as CFArray
        let fade = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.genericGrayGamma2_2), colors: colors, locations: [0, 0.55, 1])!
        c.saveGState()
        let mask = bitmap(w, h)
        mask.drawRadialGradient(fade, startCenter: CGPoint(x: w / 2, y: h / 2), startRadius: 0, endCenter: CGPoint(x: w / 2, y: h / 2), endRadius: Double(max(w, h)) * 0.55, options: [])
        c.clip(to: CGRect(x: 0, y: 0, width: w, height: h), mask: mask.makeImage()!)
        c.draw(art, in: fillRect(art, w, h))
        c.restoreGState()
    } else {
        let r = fitRect(art, w, h, inset: 0.86)
        c.saveGState()
        c.setShadow(offset: CGSize(width: 0, height: -Double(h) * 0.012), blur: Double(h) * 0.05, color: CGColor(gray: 0, alpha: 0.6))
        c.draw(art, in: r)
        c.restoreGState()
    }
    return c.makeImage()!
}

func shelf(_ art: CGImage, _ w: Int, _ h: Int) -> CGImage {   // Top Shelf: flat and opaque, the art whole unless it is wide
    let c = bitmap(w, h)
    if let own = shelfArt { c.draw(own, in: fillRect(own, w, h)); return c.makeImage()! }
    c.draw(backLayer(art, w, h), in: CGRect(x: 0, y: 0, width: w, height: h))
    if !wide(art) { c.draw(art, in: fitRect(art, w, h, inset: 0.86)) }
    return c.makeImage()!
}

func writePNG(_ image: CGImage, _ url: URL) {
    guard let d = CGImageDestinationCreateWithURL(url as CFURL, "public.png" as CFString, 1, nil) else { fail("cannot write \(url.path)") }
    CGImageDestinationAddImage(d, image, nil)
    if !CGImageDestinationFinalize(d) { fail("cannot write \(url.path)") }
}

func writeJSON(_ value: Any, _ url: URL) {
    try! FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
    try! JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted, .sortedKeys]).write(to: url)
}

let info: [String: Any] = ["author": "xcode", "version": 1]

func imageStack(_ art: CGImage, _ name: String, _ w: Int, _ h: Int, _ scales: [Int], in brand: URL) -> String {
    let stack = brand.appendingPathComponent(name + ".imagestack")
    let layers = ["Front", "Back"]
    writeJSON(["info": info, "layers": layers.map { ["filename": $0 + ".imagestacklayer"] }], stack.appendingPathComponent("Contents.json"))
    for layer in layers {
        let dir = stack.appendingPathComponent(layer + ".imagestacklayer")
        writeJSON(["info": info], dir.appendingPathComponent("Contents.json"))
        let set = dir.appendingPathComponent("Content.imageset")
        var images: [[String: Any]] = []
        for s in scales {
            let file = "icon@\(s)x.png"
            writeJSON(["info": info], set.appendingPathComponent("Contents.json"))
            writePNG(layer == "Back" ? backLayer(art, w * s, h * s) : frontLayer(art, w * s, h * s), set.appendingPathComponent(file))
            images.append(["idiom": "tv", "filename": file, "scale": "\(s)x"])
        }
        writeJSON(["info": info, "images": images], set.appendingPathComponent("Contents.json"))
    }
    return name + ".imagestack"
}

func shelfSet(_ art: CGImage, _ name: String, _ w: Int, _ h: Int, in brand: URL) -> String {
    let set = brand.appendingPathComponent(name + ".imageset")
    var images: [[String: Any]] = []
    for s in [1, 2] {
        let file = "shelf@\(s)x.png"
        writeJSON(["info": info], set.appendingPathComponent("Contents.json"))
        writePNG(shelf(art, w * s, h * s), set.appendingPathComponent(file))
        images.append(["idiom": "tv", "filename": file, "scale": "\(s)x"])
    }
    writeJSON(["info": info, "images": images], set.appendingPathComponent("Contents.json"))
    return name + ".imageset"
}

let args = CommandLine.arguments
guard args.count >= 3 else { fail("usage: tv_icon.swift <image> <Assets.xcassets> [--bg <image | #RRGGBB>] [--shelf <image>] | <image> --preview <out.png>") }
let art = loadImage(args[1])
var k = args[2] == "--preview" ? 4 : 3
while k < args.count {
    guard k + 1 < args.count else { fail("\(args[k]) needs a value") }
    switch args[k] {
    case "--bg": background = parseColor(args[k + 1]).map { .color($0) } ?? .image(loadImage(args[k + 1]))
    case "--shelf": shelfArt = loadImage(args[k + 1])
    default: fail("unknown option \(args[k])")
    }
    k += 2
}

if args[2] == "--preview" {
    guard args.count >= 4 else { fail("--preview needs an output path") }
    let c = bitmap(800, 480), all = CGRect(x: 0, y: 0, width: 800, height: 480)
    c.draw(backLayer(art, 800, 480), in: all)
    c.draw(frontLayer(art, 800, 480), in: all)
    writePNG(c.makeImage()!, URL(fileURLWithPath: args[3]))
    exit(0)
}

let catalog = URL(fileURLWithPath: args[2]), brand = catalog.appendingPathComponent("AppIcon.brandassets")
try? FileManager.default.removeItem(at: brand)
writeJSON(["info": info], catalog.appendingPathComponent("Contents.json"))
writeJSON(["info": info, "assets": [
    ["idiom": "tv", "size": "400x240", "role": "primary-app-icon", "filename": imageStack(art, "App Icon", 400, 240, [1, 2], in: brand)],
    ["idiom": "tv", "size": "1280x768", "role": "primary-app-icon", "filename": imageStack(art, "App Icon - App Store", 1280, 768, [1], in: brand)],
    ["idiom": "tv", "size": "1920x720", "role": "top-shelf-image", "filename": shelfSet(art, "Top Shelf Image", 1920, 720, in: brand)],
    ["idiom": "tv", "size": "2320x720", "role": "top-shelf-image-wide", "filename": shelfSet(art, "Top Shelf Image Wide", 2320, 720, in: brand)],
]], brand.appendingPathComponent("Contents.json"))
