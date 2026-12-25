import CryptoKit
import Foundation

/// A published macOS GUI release from GitHub Releases (`gui-v1.0.<YYYYMMDDHHMM>`).
public struct AppReleaseInfo: Equatable, Sendable {
    public let tagName: String
    public let version: String
    public let buildNumber: UInt64
    public let assetName: String
    public let downloadURL: URL
    public let htmlURL: URL
    public let expectedSHA256: String?
    public let sizeBytes: Int64?
    public let publishedAt: String?
    public let notes: String

    public init(
        tagName: String,
        version: String,
        buildNumber: UInt64,
        assetName: String,
        downloadURL: URL,
        htmlURL: URL,
        expectedSHA256: String? = nil,
        sizeBytes: Int64? = nil,
        publishedAt: String? = nil,
        notes: String = ""
    ) {
        self.tagName = tagName
        self.version = version
        self.buildNumber = buildNumber
        self.assetName = assetName
        self.downloadURL = downloadURL
        self.htmlURL = htmlURL
        self.expectedSHA256 = expectedSHA256
        self.sizeBytes = sizeBytes
        self.publishedAt = publishedAt
        self.notes = notes
    }
}

/// Live UI state of the in-app updater.
public enum AppUpdateStatus: Equatable, Sendable {
    case idle
    case checking
    case upToDate(currentVersion: String)
    case available(AppReleaseInfo)
    case downloading(release: AppReleaseInfo, fraction: Double?, bytesReceived: Int64, totalBytes: Int64)
    case installing(release: AppReleaseInfo, stage: String)
    case readyToOpenDMG(release: AppReleaseInfo, dmgURL: URL, reason: String)
    case failed(String)

    public var isBusy: Bool {
        switch self {
        case .checking, .downloading, .installing:
            return true
        case .idle, .upToDate, .available, .readyToOpenDMG, .failed:
            return false
        }
    }

    public var availableRelease: AppReleaseInfo? {
        switch self {
        case .available(let release),
             .downloading(let release, _, _, _),
             .installing(let release, _),
             .readyToOpenDMG(let release, _, _):
            return release
        case .idle, .checking, .upToDate, .failed:
            return nil
        }
    }
}

public enum AppUpdateError: LocalizedError, Equatable, Sendable {
    case networkFailure(String)
    case invalidResponse(String)
    case checksumMismatch(expected: String, actual: String)
    case mountFailed(String)
    case invalidAppBundle(String)
    case stageFailed(String)

    public var errorDescription: String? {
        switch self {
        case .networkFailure(let detail): return "Update check failed: \(detail)"
        case .invalidResponse(let detail): return "Unexpected release data: \(detail)"
        case .checksumMismatch(let expected, let actual):
            return "Downloaded DMG failed SHA-256 verification (expected \(expected.prefix(12))…, got \(actual.prefix(12))…)."
        case .mountFailed(let detail): return "Could not mount update DMG: \(detail)"
        case .invalidAppBundle(let detail): return "Update DMG does not contain a valid NxNative.app: \(detail)"
        case .stageFailed(let detail): return "Could not prepare update: \(detail)"
        }
    }
}

/// Checks GitHub Releases for newer `gui-v*` builds of `NxNative.app`, downloads & verifies the `.dmg`,
/// and stages an atomic in-place replacement + relaunch (falling back to opening the `.dmg` when not
/// running from a writable `.app` bundle).
public enum AppUpdater {
    public static let defaultReleasesURL = URL(string: "https://api.github.com/repos/seedds/nxnative/releases?per_page=10")!
    public static let expectedBundleID = "org.nxnative.gui"
    public static let allowedDownloadHosts: Set<String> = [
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com"
    ]

    /// Returns true only for HTTPS URLs without embedded credentials on trusted GitHub release asset hosts.
    public static func isAllowedDownloadURL(_ url: URL) -> Bool {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.scheme?.lowercased() == "https",
              components.user == nil,
              components.password == nil,
              let host = components.host?.lowercased(),
              !host.isEmpty else {
            return false
        }
        return allowedDownloadHosts.contains(host)
    }

    /// Returns true only for HTTPS URLs without embedded credentials on `github.com`.
    public static func isAllowedReleasePageURL(_ url: URL) -> Bool {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.scheme?.lowercased() == "https",
              components.user == nil,
              components.password == nil,
              components.host?.lowercased() == "github.com" else {
            return false
        }
        return true
    }

    /// Returns true only for a single safe filename component with no path separators, traversal segments, or NUL bytes.
    public static func isSafeSinglePathComponent(_ name: String) -> Bool {
        guard !name.isEmpty,
              name != ".",
              name != "..",
              !name.contains("/"),
              !name.contains("\\"),
              !name.contains("\0") else {
            return false
        }
        return (name as NSString).lastPathComponent == name
    }

    /// Builds a sanitized redirect request if and only if the target URL is on an allowed HTTPS GitHub host.
    internal static func validatedRedirectRequest(for request: URLRequest) -> URLRequest? {
        guard let url = request.url, isAllowedDownloadURL(url) else {
            return nil
        }
        var next = URLRequest(url: url)
        next.timeoutInterval = 300
        next.setValue("NxNativeGUI", forHTTPHeaderField: "User-Agent")
        return next
    }

    /// Reads the running app's version and numeric build number from `Info.plist`.
    /// Returns `buildNumber == nil` for unbundled `swift run` dev binaries.
    public static func currentAppVersion(bundle: Bundle = .main) -> (shortVersion: String, buildNumber: UInt64?) {
        let info = bundle.infoDictionary ?? [:]
        let rawShort = (info["CFBundleShortVersionString"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let rawBuild = (info["CFBundleVersion"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let buildNumber = rawBuild.flatMap(parseBuildNumber) ?? rawShort.flatMap(parseBuildNumber)
        let shortVersion = (rawShort?.isEmpty == false ? rawShort! : nil)
            ?? buildNumber.map { "1.0.\($0)" }
            ?? "dev"
        return (shortVersion, buildNumber)
    }

    /// Parses the monotonic build number (`YYYYMMDDHHMM`) from a raw integer, short version (`1.0.N`), or tag (`gui-v1.0.N`).
    public static func parseBuildNumber(from raw: String) -> UInt64? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if let direct = UInt64(trimmed), !trimmed.isEmpty {
            return direct
        }
        let pattern = #"^(?:gui-v)?\d+\.\d+\.(\d+)$"#
        guard let regex = try? NSRegularExpression(pattern: pattern),
              let match = regex.firstMatch(in: trimmed, range: NSRange(trimmed.startIndex..., in: trimmed)),
              let range = Range(match.range(at: 1), in: trimmed) else {
            return nil
        }
        return UInt64(trimmed[range])
    }

    /// Extracts a 64-character lowercase SHA-256 hex digest from GitHub's asset `digest` field or release body.
    public static func extractSHA256(digest: String?, body: String?) -> String? {
        if let digest {
            let trimmed = digest.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            let hex = trimmed.hasPrefix("sha256:") ? String(trimmed.dropFirst("sha256:".count)) : trimmed
            if isHexSHA256(hex) { return hex }
        }
        if let body {
            let pattern = #"(?i)sha-?256[^\n0-9a-f]{0,20}([0-9a-f]{64})\b"#
            if let regex = try? NSRegularExpression(pattern: pattern),
               let match = regex.firstMatch(in: body, range: NSRange(body.startIndex..., in: body)),
               let range = Range(match.range(at: 1), in: body) {
                return String(body[range]).lowercased()
            }
        }
        return nil
    }

    private static func isHexSHA256(_ s: String) -> Bool {
        s.count == 64 && s.unicodeScalars.allSatisfy {
            ("0"..."9").contains($0) || ("a"..."f").contains($0)
        }
    }

    /// Selects the newest non-draft, non-prerelease `gui-v*` release with an HTTPS `.dmg` asset.
    public static func selectLatestRelease(
        from data: Data,
        currentBuildNumber: UInt64?
    ) throws -> (latest: AppReleaseInfo?, isNewer: Bool) {
        guard let items = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else {
            throw AppUpdateError.invalidResponse("GitHub API did not return a JSON array of releases.")
        }

        var best: AppReleaseInfo?
        let tagRegex = try NSRegularExpression(pattern: #"^gui-v(\d+\.\d+\.(\d+))$"#)

        for obj in items {
            if (obj["draft"] as? Bool) == true || (obj["prerelease"] as? Bool) == true { continue }
            guard let tag = obj["tag_name"] as? String else { continue }
            guard let match = tagRegex.firstMatch(in: tag, range: NSRange(tag.startIndex..., in: tag)),
                  let versionRange = Range(match.range(at: 1), in: tag),
                  let buildRange = Range(match.range(at: 2), in: tag),
                  let buildNumber = UInt64(tag[buildRange]) else { continue }

            let version = String(tag[versionRange])
            let body = (obj["body"] as? String) ?? ""
            let assets = (obj["assets"] as? [[String: Any]]) ?? []
            guard let dmgAsset = assets.first(where: { asset in
                guard let name = asset["name"] as? String,
                      isSafeSinglePathComponent(name),
                      name.lowercased().hasSuffix(".dmg"),
                      let urlStr = asset["browser_download_url"] as? String,
                      let url = URL(string: urlStr),
                      isAllowedDownloadURL(url) else { return false }
                return true
            }) else { continue }

            guard let assetName = dmgAsset["name"] as? String,
                  let dlStr = dmgAsset["browser_download_url"] as? String,
                  let downloadURL = URL(string: dlStr) else { continue }

            guard let sha = extractSHA256(digest: dmgAsset["digest"] as? String, body: body) else { continue }

            let fallbackHTMLURL = URL(string: "https://github.com/seedds/nxnative/releases/tag/\(tag)")!
            let parsedHTMLURL = (obj["html_url"] as? String).flatMap(URL.init(string:))
            let htmlURL = parsedHTMLURL.flatMap { isAllowedReleasePageURL($0) ? $0 : nil } ?? fallbackHTMLURL
            let sizeBytes = (dmgAsset["size"] as? NSNumber)?.int64Value
            let publishedAt = obj["published_at"] as? String

            let candidate = AppReleaseInfo(
                tagName: tag,
                version: version,
                buildNumber: buildNumber,
                assetName: assetName,
                downloadURL: downloadURL,
                htmlURL: htmlURL,
                expectedSHA256: sha,
                sizeBytes: sizeBytes,
                publishedAt: publishedAt,
                notes: body
            )

            if best == nil || candidate.buildNumber > best!.buildNumber {
                best = candidate
            }
        }

        guard let best else { return (nil, false) }
        let isNewer: Bool
        if let currentBuildNumber {
            isNewer = best.buildNumber > currentBuildNumber
        } else {
            isNewer = true
        }
        return (best, isNewer)
    }

    /// Builds the GitHub Releases API request without local URL cache reuse.
    public static func makeReleasesRequest(url: URL = defaultReleasesURL) -> URLRequest {
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 20)
        req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        req.setValue("NxNativeGUI", forHTTPHeaderField: "User-Agent")
        return req
    }

    /// Queries GitHub Releases for the latest macOS GUI release.
    public static func checkLatestRelease(
        currentBuildNumber: UInt64?,
        releasesURL: URL = defaultReleasesURL
    ) async throws -> (latest: AppReleaseInfo?, isNewer: Bool) {
        let req = makeReleasesRequest(url: releasesURL)

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await URLSession.shared.data(for: req)
        } catch {
            throw AppUpdateError.networkFailure(error.localizedDescription)
        }

        if let http = response as? HTTPURLResponse, http.statusCode != 200 {
            throw AppUpdateError.networkFailure("GitHub returned HTTP \(http.statusCode).")
        }
        return try selectLatestRelease(from: data, currentBuildNumber: currentBuildNumber)
    }

    /// Checks whether `appURL` is a real, writable `NxNative.app` bundle that can be swapped in place.
    public static func canReplaceInPlace(appURL: URL, bundleID: String = expectedBundleID) -> (ok: Bool, reason: String?) {
        let standardized = appURL.standardizedFileURL
        guard standardized.pathExtension.lowercased() == "app" else {
            return (false, "This copy is not running as a packaged NxNative.app bundle. Open the downloaded DMG and drag NxNative.app into Applications.")
        }
        if standardized.path.contains("/AppTranslocation/") {
            return (false, "NxNative.app is running from a macOS App Translocation path. Drag NxNative.app from the opened DMG into Applications.")
        }
        let infoURL = standardized.appendingPathComponent("Contents/Info.plist")
        guard let data = try? Data(contentsOf: infoURL),
              let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
              (plist["CFBundleIdentifier"] as? String) == bundleID else {
            return (false, "Could not verify the running NxNative.app bundle identity. Update manually from the opened DMG.")
        }
        let fm = FileManager.default
        let parentDir = standardized.deletingLastPathComponent()
        guard fm.isWritableFile(atPath: parentDir.path), fm.isWritableFile(atPath: standardized.path) else {
            return (false, "\(standardized.path) is in a read-only or admin-protected folder. Drag NxNative.app from the opened DMG to update.")
        }
        return (true, nil)
    }

    /// Downloads `release.downloadURL` to `destinationDirectory/<assetName>` with progress reporting and SHA-256 verification.
    public static func downloadAndVerifyDMG(
        release: AppReleaseInfo,
        destinationDirectory: URL,
        onProgress: @escaping @Sendable (Double?, Int64, Int64) -> Void
    ) async throws -> URL {
        guard isAllowedDownloadURL(release.downloadURL) else {
            throw AppUpdateError.invalidResponse("Download URL must use HTTPS on an allowed GitHub host.")
        }
        guard isSafeSinglePathComponent(release.assetName) else {
            throw AppUpdateError.invalidResponse("Invalid release asset filename.")
        }
        guard let expected = release.expectedSHA256?.lowercased(), isHexSHA256(expected) else {
            throw AppUpdateError.invalidResponse("Release is missing a valid SHA-256 checksum.")
        }
        let stdDir = destinationDirectory.standardizedFileURL
        try FileManager.default.createDirectory(at: stdDir, withIntermediateDirectories: true)
        let destURL = stdDir.appendingPathComponent(release.assetName).standardizedFileURL
        guard destURL.deletingLastPathComponent() == stdDir else {
            throw AppUpdateError.invalidResponse("Invalid release asset path.")
        }
        try? FileManager.default.removeItem(at: destURL)

        let downloader = DMGDownloader(destinationURL: destURL, expectedTotalBytes: release.sizeBytes ?? 0, onProgress: onProgress)
        let downloadedURL = try await downloader.download(from: release.downloadURL)

        let actualSHA = try sha256Hex(ofFileAt: downloadedURL)
        if actualSHA != expected {
            try? FileManager.default.removeItem(at: downloadedURL)
            throw AppUpdateError.checksumMismatch(expected: expected, actual: actualSHA)
        }
        return downloadedURL
    }

    /// Streaming SHA-256 digest of a file on disk (lowercase hex).
    public static func sha256Hex(ofFileAt url: URL) throws -> String {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var hasher = SHA256()
        while true {
            let chunk = try handle.read(upToCount: 1024 * 1024) ?? Data()
            if chunk.isEmpty { break }
            hasher.update(data: chunk)
        }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }

    /// Extracts the first mounted volume path from `hdiutil attach -plist` output.
    public static func parseMountPoint(fromHdiutilPlist data: Data) -> URL? {
        guard let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
              let entities = plist["system-entities"] as? [[String: Any]] else {
            return nil
        }
        for entity in entities {
            if let mp = entity["mount-point"] as? String, !mp.isEmpty {
                return URL(fileURLWithPath: mp, isDirectory: true)
            }
        }
        return nil
    }

    /// Validates that `appURL` is a genuine `NxNative.app` bundle with an executable binary and matching build number (when specified).
    public static func validateAppBundle(
        at appURL: URL,
        expectedBundleID: String = expectedBundleID,
        expectedBuildNumber: UInt64? = nil
    ) throws {
        let infoURL = appURL.appendingPathComponent("Contents/Info.plist")
        guard let data = try? Data(contentsOf: infoURL),
              let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any] else {
            throw AppUpdateError.invalidAppBundle("Missing or unreadable Contents/Info.plist.")
        }
        let foundID = plist["CFBundleIdentifier"] as? String ?? ""
        guard foundID == expectedBundleID else {
            throw AppUpdateError.invalidAppBundle("Unexpected bundle identifier '\(foundID)'.")
        }
        let execName = (plist["CFBundleExecutable"] as? String) ?? ""
        guard isSafeSinglePathComponent(execName) else {
            throw AppUpdateError.invalidAppBundle("Invalid executable '\(execName)'.")
        }
        let macOSDir = appURL.standardizedFileURL.appendingPathComponent("Contents/MacOS", isDirectory: true)
        let execURL = macOSDir.appendingPathComponent(execName).standardizedFileURL
        guard execURL.deletingLastPathComponent() == macOSDir,
              FileManager.default.isExecutableFile(atPath: execURL.path) else {
            throw AppUpdateError.invalidAppBundle("Missing executable '\(execName)'.")
        }
        if let expectedBuildNumber {
            let rawBuild = (plist["CFBundleVersion"] as? String) ?? ""
            guard let foundBuild = parseBuildNumber(from: rawBuild), foundBuild == expectedBuildNumber else {
                throw AppUpdateError.invalidAppBundle("Build number '\(rawBuild)' did not match expected \(expectedBuildNumber).")
            }
        }
    }

    /// Mounts `dmgURL`, verifies `NxNative.app`, copies it with `ditto` into a hidden staging path beside `targetAppURL`
    /// (same volume for atomic rename), and detaches the DMG.
    public static func stageAppFromDMG(
        dmgURL: URL,
        targetAppURL: URL,
        expectedBuildNumber: UInt64? = nil
    ) throws -> URL {
        let attach = try runProcess(
            executable: "/usr/bin/hdiutil",
            arguments: ["attach", "-nobrowse", "-readonly", "-plist", dmgURL.path]
        )
        guard attach.status == 0, let mountPoint = parseMountPoint(fromHdiutilPlist: attach.stdout) else {
            let detail = String(decoding: attach.stderr, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
            throw AppUpdateError.mountFailed(detail.isEmpty ? "hdiutil exited with code \(attach.status)." : detail)
        }
        defer {
            _ = try? runProcess(executable: "/usr/bin/hdiutil", arguments: ["detach", mountPoint.path, "-force"])
        }

        let fm = FileManager.default
        let preferred = mountPoint.appendingPathComponent("NxNative.app")
        let sourceApp: URL
        if fm.fileExists(atPath: preferred.path) {
            sourceApp = preferred
        } else if let children = try? fm.contentsOfDirectory(at: mountPoint, includingPropertiesForKeys: nil),
                  let firstApp = children.first(where: { $0.pathExtension.lowercased() == "app" }) {
            sourceApp = firstApp
        } else {
            throw AppUpdateError.invalidAppBundle("No .app bundle found inside the DMG.")
        }

        try validateAppBundle(at: sourceApp, expectedBuildNumber: expectedBuildNumber)

        let targetDir = targetAppURL.standardizedFileURL.deletingLastPathComponent()
        let stagedApp = targetDir.appendingPathComponent(".NxNative-update-\(UUID().uuidString).app")
        try? fm.removeItem(at: stagedApp)

        let copy = try runProcess(executable: "/usr/bin/ditto", arguments: [sourceApp.path, stagedApp.path])
        guard copy.status == 0 else {
            try? fm.removeItem(at: stagedApp)
            let detail = String(decoding: copy.stderr, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
            throw AppUpdateError.stageFailed(detail.isEmpty ? "ditto exited with code \(copy.status)." : detail)
        }

        do {
            try validateAppBundle(at: stagedApp, expectedBuildNumber: expectedBuildNumber)
        } catch {
            try? fm.removeItem(at: stagedApp)
            throw error
        }
        return stagedApp
    }

    /// Spawns a detached shell helper that waits for `currentPID` to exit, atomically swaps `stagedAppURL` over
    /// `targetAppURL` (with rollback on failure), cleans up the backup, and relaunches `targetAppURL`.
    public static func launchSwapAndRelaunchHelper(
        targetAppURL: URL,
        stagedAppURL: URL,
        currentPID: Int32 = ProcessInfo.processInfo.processIdentifier,
        relaunch: Bool = true
    ) throws {
        let target = targetAppURL.standardizedFileURL
        let staged = stagedAppURL.standardizedFileURL
        let backup = target.deletingLastPathComponent()
            .appendingPathComponent(".NxNative-backup-\(UUID().uuidString).app")

        // All paths are passed as positional argv ($1..$5), never interpolated into shell syntax.
        let script = """
        trap '' HUP
        pid="$1"; target="$2"; staged="$3"; backup="$4"; relaunch="$5"
        i=0
        while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 200 ]; do
            sleep 0.1
            i=$((i + 1))
        done
        if kill -0 "$pid" 2>/dev/null; then
            rm -rf "$staged"
            exit 1
        fi
        rm -rf "$backup"
        if ! mv "$target" "$backup"; then
            rm -rf "$staged"
            exit 1
        fi
        if ! mv "$staged" "$target"; then
            mv "$backup" "$target" 2>/dev/null || true
            exit 1
        fi
        rm -rf "$backup"
        touch "$target"
        if [ "$relaunch" = "1" ]; then
            /usr/bin/open -n "$target"
        fi
        """

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/sh")
        proc.arguments = ["-c", script, "--", "\(currentPID)", target.path, staged.path, backup.path, relaunch ? "1" : "0"]
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try proc.run()
    }

    private static func runProcess(executable: String, arguments: [String]) throws -> (status: Int32, stdout: Data, stderr: Data) {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executable)
        proc.arguments = arguments
        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        proc.standardInput = FileHandle.nullDevice
        try proc.run()
        let outData = outPipe.fileHandleForReading.readDataToEndOfFile()
        let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
        proc.waitUntilExit()
        return (proc.terminationStatus, outData, errData)
    }
}

private final class DMGDownloader: NSObject, URLSessionDownloadDelegate, @unchecked Sendable {
    private let destinationURL: URL
    private let expectedTotalBytes: Int64
    private let onProgress: @Sendable (Double?, Int64, Int64) -> Void
    private let lock = NSLock()
    private var continuation: CheckedContinuation<URL, Error>?
    private var session: URLSession?
    private var task: URLSessionDownloadTask?
    private var cancelled = false
    private var finished = false

    init(
        destinationURL: URL,
        expectedTotalBytes: Int64,
        onProgress: @escaping @Sendable (Double?, Int64, Int64) -> Void
    ) {
        self.destinationURL = destinationURL
        self.expectedTotalBytes = expectedTotalBytes
        self.onProgress = onProgress
    }

    func download(from url: URL) async throws -> URL {
        try Task.checkCancellation()
        var req = URLRequest(url: url)
        req.timeoutInterval = 300
        req.setValue("NxNativeGUI", forHTTPHeaderField: "User-Agent")

        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { cont in
                let config = URLSessionConfiguration.ephemeral
                let s = URLSession(configuration: config, delegate: self, delegateQueue: nil)
                let t = s.downloadTask(with: req)
                let alreadyCancelled: Bool = lock.withLock {
                    if cancelled { return true }
                    self.continuation = cont
                    self.session = s
                    self.task = t
                    return false
                }
                if alreadyCancelled {
                    s.invalidateAndCancel()
                    cont.resume(throwing: CancellationError())
                } else {
                    t.resume()
                }
            }
        } onCancel: {
            let t: URLSessionDownloadTask? = lock.withLock {
                cancelled = true
                return self.task
            }
            t?.cancel()
        }
    }

    private func finish(with result: Result<URL, Error>) {
        let (cont, s): (CheckedContinuation<URL, Error>?, URLSession?) = lock.withLock {
            guard !finished else { return (nil, nil) }
            finished = true
            let c = continuation
            let sess = session
            continuation = nil
            session = nil
            task = nil
            return (c, sess)
        }
        s?.finishTasksAndInvalidate()
        switch result {
        case .success(let url): cont?.resume(returning: url)
        case .failure(let error): cont?.resume(throwing: error)
        }
    }

    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        guard let next = AppUpdater.validatedRedirectRequest(for: request) else {
            finish(with: .failure(AppUpdateError.invalidResponse("Refused redirect to untrusted download URL.")))
            completionHandler(nil)
            task.cancel()
            return
        }
        completionHandler(next)
    }

    func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didWriteData bytesWritten: Int64,
        totalBytesWritten: Int64,
        totalBytesExpectedToWrite: Int64
    ) {
        let total = totalBytesExpectedToWrite > 0 ? totalBytesExpectedToWrite : expectedTotalBytes
        let frac: Double? = total > 0 ? min(max(Double(totalBytesWritten) / Double(total), 0), 1) : nil
        onProgress(frac, totalBytesWritten, total)
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        if let http = downloadTask.response as? HTTPURLResponse, http.statusCode != 200 {
            finish(with: .failure(AppUpdateError.networkFailure("Download returned HTTP \(http.statusCode).")))
            return
        }
        do {
            let fm = FileManager.default
            try? fm.removeItem(at: destinationURL)
            try fm.moveItem(at: location, to: destinationURL)
            finish(with: .success(destinationURL))
        } catch {
            finish(with: .failure(AppUpdateError.networkFailure(error.localizedDescription)))
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let error else { return }
        if (error as NSError).code == NSURLErrorCancelled {
            finish(with: .failure(CancellationError()))
        } else {
            finish(with: .failure(AppUpdateError.networkFailure(error.localizedDescription)))
        }
    }
}
