import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

/// Replaces the `AppIcon.icns` of an already-built nxnative macOS `.app` bundle, updates `CFBundleIconFile`,
/// re-signs the top-level bundle (preserving nested signed `PlugIns/*.bundle` data bundles), and refreshes
/// macOS Finder / LaunchServices icon metadata.
public enum AppIconUpdater {
    public enum Error: LocalizedError, Sendable {
        case notNxNativeApp(URL)
        case unreadableImage(URL)
        case conversionFailed(String)
        case codesignFailed(String)

        public var errorDescription: String? {
            switch self {
            case .notNxNativeApp(let url):
                return "Refused to change the icon of \(url.lastPathComponent) because it is not a valid nxnative app bundle."
            case .unreadableImage(let url):
                return "Could not read image \"\(url.lastPathComponent)\". Choose a valid PNG, JPEG, WebP, HEIC, TIFF, or ICNS file."
            case .conversionFailed(let detail):
                return "Could not build AppIcon.icns: \(detail)"
            case .codesignFailed(let detail):
                return "Could not re-sign the app bundle after updating its icon: \(detail)"
            }
        }
    }

    public struct Result: Sendable, Equatable {
        public let appURL: URL
        public let iconURL: URL
        public let persistedPNGURL: URL?
        public let signingIdentity: String

        public init(appURL: URL, iconURL: URL, persistedPNGURL: URL?, signingIdentity: String) {
            self.appURL = appURL
            self.iconURL = iconURL
            self.persistedPNGURL = persistedPNGURL
            self.signingIdentity = signingIdentity
        }
    }

    /// Standard macOS `.iconset` point sizes matching `dm/mac/pack_app.py`.
    private static let iconPointSizes = [16, 32, 128, 256, 512]
    private static let iconutilPath = "/usr/bin/iconutil"
    private static let codesignPath = "/usr/bin/codesign"
    private static let xattrPath = "/usr/bin/xattr"
    private static let lsregisterPath = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"

    /// Replaces the icon of the nxnative `.app` bundle at `appURL` using `imageURL`.
    ///
    /// - Parameters:
    ///   - appURL: Path to an existing nxnative `.app` bundle (`DMTitleID` present in `Info.plist`).
    ///   - imageURL: Source image file (any format readable by ImageIO: PNG, JPEG, WebP, HEIC, TIFF, ICNS, etc.).
    ///   - persistedPNGURL: Optional destination where a 1024x1024 square PNG copy is written after the app update succeeds
    ///     (for future `Rebuild` runs to keep the custom icon).
    ///   - signIdentity: Explicit `codesign` identity, or `nil` to preserve the app's existing signing identity (defaulting to ad-hoc `-`).
    ///   - codesignExecutable: Override path to `codesign` (for tests).
    ///   - refreshLaunchServices: Whether to touch the bundle and notify LaunchServices after signing.
    @discardableResult
    public static func replaceIcon(
        of appURL: URL,
        with imageURL: URL,
        persistPNGTo persistedPNGURL: URL? = nil,
        signIdentity: String? = nil,
        codesignExecutable: String = "/usr/bin/codesign",
        refreshLaunchServices: Bool = true
    ) throws -> Result {
        let fm = FileManager.default
        let standardizedApp = appURL.standardizedFileURL
        let standardizedImage = imageURL.standardizedFileURL

        guard GameBundle.inspect(appURL: standardizedApp) != nil else {
            throw Error.notNxNativeApp(standardizedApp)
        }

        var isDir: ObjCBool = false
        guard fm.fileExists(atPath: standardizedImage.path, isDirectory: &isDir), !isDir.boolValue else {
            throw Error.unreadableImage(standardizedImage)
        }

        let workDir = fm.temporaryDirectory.appendingPathComponent("nxnative-icon-\(UUID().uuidString)", isDirectory: true)
        try fm.createDirectory(at: workDir, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: workDir) }

        // 1. Decode, orient, center-crop, and build AppIcon.icns before touching the .app bundle.
        let built = try buildIconFiles(from: standardizedImage, in: workDir)

        // 2. Determine signing identity before modifying the bundle's signature.
        let detectedIdentity = signIdentity ?? detectSigningIdentity(of: standardizedApp, codesignExecutable: codesignExecutable)

        // 3. Back up Info.plist and any existing AppIcon.icns so signing failures roll back cleanly.
        let contentsURL = standardizedApp.appendingPathComponent("Contents", isDirectory: true)
        let infoPlistURL = contentsURL.appendingPathComponent("Info.plist")
        let resourcesURL = contentsURL.appendingPathComponent("Resources", isDirectory: true)
        let targetIconURL = resourcesURL.appendingPathComponent("AppIcon.icns")

        let originalPlistData = try Data(contentsOf: infoPlistURL)
        var plistFormat: PropertyListSerialization.PropertyListFormat = .xml
        guard var plist = try PropertyListSerialization.propertyList(
            from: originalPlistData,
            options: [],
            format: &plistFormat
        ) as? [String: Any] else {
            throw Error.notNxNativeApp(standardizedApp)
        }

        let existingIconBackupURL = workDir.appendingPathComponent("backup-AppIcon.icns")
        let hadExistingIcon = fm.fileExists(atPath: targetIconURL.path)
        if hadExistingIcon {
            try fm.copyItem(at: targetIconURL, to: existingIconBackupURL)
        }

        let needsPlistUpdate = (plist["CFBundleIconFile"] as? String) != "AppIcon" || plist["CFBundleIconName"] != nil
        let updatedPlistData: Data?
        if needsPlistUpdate {
            plist["CFBundleIconFile"] = "AppIcon"
            plist.removeValue(forKey: "CFBundleIconName")
            updatedPlistData = try PropertyListSerialization.data(fromPropertyList: plist, format: plistFormat, options: 0)
        } else {
            updatedPlistData = nil
        }

        func rollback() {
            if needsPlistUpdate {
                try? originalPlistData.write(to: infoPlistURL, options: .atomic)
            }
            if hadExistingIcon {
                try? fm.removeItem(at: targetIconURL)
                try? fm.copyItem(at: existingIconBackupURL, to: targetIconURL)
            } else {
                try? fm.removeItem(at: targetIconURL)
            }
        }

        let usedIdentity: String
        do {
            try fm.createDirectory(at: resourcesURL, withIntermediateDirectories: true)
            let icnsData = try Data(contentsOf: built.icnsURL)
            try icnsData.write(to: targetIconURL, options: .atomic)
            if let updatedPlistData {
                try updatedPlistData.write(to: infoPlistURL, options: .atomic)
            }

            // A Finder custom icon ("Icon\r") in the bundle root overrides AppIcon.icns in Finder
            // and causes codesign to reject the bundle as unsigned detritus.
            let finderIconURL = standardizedApp.appendingPathComponent("Icon\r")
            if fm.fileExists(atPath: finderIconURL.path) {
                try? fm.removeItem(at: finderIconURL)
            }

            usedIdentity = try resignTopLevelBundle(
                at: standardizedApp,
                preferredIdentity: detectedIdentity,
                allowAdHocFallback: signIdentity == nil,
                codesignExecutable: codesignExecutable
            )
        } catch {
            rollback()
            throw error
        }

        // The bundle is now updated and validly signed; refresh caches and persist the rebuild copy
        // without rolling back the signed .app if either optional step fails.
        if refreshLaunchServices {
            try? fm.setAttributes([.modificationDate: Date()], ofItemAtPath: standardizedApp.path)
            notifyLaunchServices(appURL: standardizedApp)
        }

        var writtenPNG: URL?
        if let persistedPNGURL {
            let dest = persistedPNGURL.standardizedFileURL
            if (try? fm.createDirectory(at: dest.deletingLastPathComponent(), withIntermediateDirectories: true)) != nil,
               let pngData = try? Data(contentsOf: built.squarePNGURL),
               (try? pngData.write(to: dest, options: .atomic)) != nil {
                writtenPNG = dest
            }
        }

        return Result(
            appURL: standardizedApp,
            iconURL: targetIconURL,
            persistedPNGURL: writtenPNG,
            signingIdentity: usedIdentity
        )
    }

    /// Generates an `.icns` file and a 1024x1024 square PNG from `imageURL` inside `workDir`.
    static func buildIconFiles(from imageURL: URL, in workDir: URL) throws -> (icnsURL: URL, squarePNGURL: URL) {
        let squareImage = try loadAndCropSquareCGImage(from: imageURL)
        let iconsetURL = workDir.appendingPathComponent("AppIcon.iconset", isDirectory: true)
        try FileManager.default.createDirectory(at: iconsetURL, withIntermediateDirectories: true)

        var largestPNGURL: URL?
        for pointSize in iconPointSizes {
            for (scale, suffix) in [(1, ""), (2, "@2x")] {
                let pixels = pointSize * scale
                let fileURL = iconsetURL.appendingPathComponent("icon_\(pointSize)x\(pointSize)\(suffix).png")
                try writeResizedPNG(squareImage, pixels: pixels, to: fileURL)
                if pixels == 1024 {
                    largestPNGURL = fileURL
                }
            }
        }

        let icnsURL = workDir.appendingPathComponent("AppIcon.icns")
        let run = runProcess(iconutilPath, arguments: ["-c", "icns", iconsetURL.path, "-o", icnsURL.path])
        let size = (try? icnsURL.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        guard run.exitCode == 0, size > 0 else {
            let detail = run.combinedOutput.isEmpty ? "iconutil exited with status \(run.exitCode)" : run.combinedOutput
            throw Error.conversionFailed(detail)
        }

        guard let squarePNGURL = largestPNGURL else {
            throw Error.conversionFailed("missing 1024x1024 icon PNG")
        }
        return (icnsURL: icnsURL, squarePNGURL: squarePNGURL)
    }

    static func loadAndCropSquareCGImage(from imageURL: URL) throws -> CGImage {
        guard let source = CGImageSourceCreateWithURL(imageURL as CFURL, nil) else {
            throw Error.unreadableImage(imageURL)
        }
        let count = CGImageSourceGetCount(source)
        guard count > 0 else {
            throw Error.unreadableImage(imageURL)
        }

        // Pick the highest-resolution representation (important for multi-size .icns / .tiff files).
        var bestIndex = 0
        var bestArea = -1
        var bestMaxDim = 0
        for index in 0..<count {
            let props = CGImageSourceCopyPropertiesAtIndex(source, index, nil) as? [CFString: Any]
            let w = (props?[kCGImagePropertyPixelWidth] as? NSNumber)?.intValue ?? 0
            let h = (props?[kCGImagePropertyPixelHeight] as? NSNumber)?.intValue ?? 0
            let area = w * h
            if area > bestArea {
                bestArea = area
                bestIndex = index
                bestMaxDim = max(w, h)
            }
        }

        let decoded: CGImage?
        if bestMaxDim > 0 {
            let options: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: bestMaxDim
            ]
            decoded = CGImageSourceCreateThumbnailAtIndex(source, bestIndex, options as CFDictionary)
                ?? CGImageSourceCreateImageAtIndex(source, bestIndex, nil)
        } else {
            decoded = CGImageSourceCreateImageAtIndex(source, bestIndex, nil)
        }

        guard let image = decoded, image.width > 0, image.height > 0 else {
            throw Error.unreadableImage(imageURL)
        }

        if image.width == image.height {
            return image
        }
        let side = min(image.width, image.height)
        let cropRect = CGRect(
            x: (image.width - side) / 2,
            y: (image.height - side) / 2,
            width: side,
            height: side
        )
        guard let cropped = image.cropping(to: cropRect) else {
            throw Error.conversionFailed("failed to center-crop \(image.width)x\(image.height) image")
        }
        return cropped
    }

    private static func writeResizedPNG(_ image: CGImage, pixels: Int, to url: URL) throws {
        let colorSpace = CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: nil,
            width: pixels,
            height: pixels,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            throw Error.conversionFailed("could not allocate \(pixels)x\(pixels) graphics context")
        }
        ctx.interpolationQuality = .high
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: pixels, height: pixels))
        guard let rendered = ctx.makeImage() else {
            throw Error.conversionFailed("could not render \(pixels)x\(pixels) icon image")
        }
        guard let dest = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil) else {
            throw Error.conversionFailed("could not create PNG destination \(url.lastPathComponent)")
        }
        CGImageDestinationAddImage(dest, rendered, nil)
        guard CGImageDestinationFinalize(dest) else {
            throw Error.conversionFailed("could not write \(url.lastPathComponent)")
        }
    }

    /// Parses the existing bundle's signing identity from `codesign -dvv` (`Authority=` for certificate-signed
    /// bundles, or `-` for ad-hoc / unsigned bundles).
    static func detectSigningIdentity(of appURL: URL, codesignExecutable: String = codesignPath) -> String {
        let run = runProcess(codesignExecutable, arguments: ["-dvv", appURL.path])
        return parseSigningIdentity(from: run.combinedOutput)
    }

    static func parseSigningIdentity(from codesignOutput: String) -> String {
        var sawAdHoc = false
        for rawLine in codesignOutput.split(whereSeparator: \.isNewline) {
            let line = rawLine.trimmingCharacters(in: .whitespaces)
            if line == "Signature=adhoc" {
                sawAdHoc = true
            } else if line.hasPrefix("Authority=") {
                let authority = String(line.dropFirst("Authority=".count)).trimmingCharacters(in: .whitespaces)
                if !authority.isEmpty {
                    return authority
                }
            }
        }
        if sawAdHoc {
            return "-"
        }
        return "-"
    }

    private static func resignTopLevelBundle(
        at appURL: URL,
        preferredIdentity: String,
        allowAdHocFallback: Bool,
        codesignExecutable: String
    ) throws -> String {
        stripAppleDoubleDetritus(in: appURL)

        var identity = preferredIdentity
        var result = runCodesign(codesignExecutable, identity: identity, appURL: appURL)
        if result.exitCode != 0 && isDetritusError(result.combinedOutput) {
            _ = runProcess(xattrPath, arguments: ["-cr", appURL.path])
            stripAppleDoubleDetritus(in: appURL)
            result = runCodesign(codesignExecutable, identity: identity, appURL: appURL)
        }
        if result.exitCode != 0 && allowAdHocFallback && identity != "-" && isMissingIdentityError(result.combinedOutput) {
            identity = "-"
            result = runCodesign(codesignExecutable, identity: identity, appURL: appURL)
        }

        // Remove any "._*" files codesign created on exFAT volumes (matches dm/mac/pack_app.py).
        stripAppleDoubleDetritus(in: appURL)

        guard result.exitCode == 0 else {
            let detail = result.combinedOutput.isEmpty ? "codesign exited with status \(result.exitCode)" : result.combinedOutput
            throw Error.codesignFailed(detail)
        }
        return identity
    }

    private static func runCodesign(_ executable: String, identity: String, appURL: URL) -> ProcessOutput {
        runProcess(executable, arguments: ["--force", "--sign", identity, appURL.path])
    }

    private static func isDetritusError(_ output: String) -> Bool {
        let lower = output.lowercased()
        return lower.contains("detritus")
            || lower.contains("._")
            || lower.contains("not signed at all")
            || lower.contains("resource fork")
            || lower.contains("finder information")
    }

    private static func isMissingIdentityError(_ output: String) -> Bool {
        let lower = output.lowercased()
        return lower.contains("no identity found") || lower.contains("ambiguous")
    }

    private static func stripAppleDoubleDetritus(in root: URL) {
        let fm = FileManager.default
        let plugInsURL = root.appendingPathComponent("Contents/PlugIns", isDirectory: true).standardizedFileURL
        guard let enumerator = fm.enumerator(
            at: root,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: []
        ) else { return }
        for case let itemURL as URL in enumerator {
            if itemURL.lastPathComponent.hasPrefix("._") {
                try? fm.removeItem(at: itemURL)
                continue
            }
            // Nested data bundles in Contents/PlugIns/*.bundle are signed independently and untouched;
            // skipping them avoids traversing multi-GB / tens-of-thousands-of-files RomFS trees.
            if itemURL.standardizedFileURL.deletingLastPathComponent() == plugInsURL,
               itemURL.pathExtension.lowercased() == "bundle" {
                enumerator.skipDescendants()
            }
        }
    }

    private static func notifyLaunchServices(appURL: URL) {
        guard FileManager.default.isExecutableFile(atPath: lsregisterPath) else { return }
        _ = runProcess(lsregisterPath, arguments: ["-f", appURL.path])
    }

    private struct ProcessOutput {
        let exitCode: Int32
        let combinedOutput: String
    }

    private static func runProcess(_ executable: String, arguments: [String]) -> ProcessOutput {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe

        do {
            try process.run()
        } catch {
            return ProcessOutput(exitCode: -1, combinedOutput: error.localizedDescription)
        }

        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        let text = (String(data: data, encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return ProcessOutput(exitCode: process.terminationStatus, combinedOutput: text)
    }
}
