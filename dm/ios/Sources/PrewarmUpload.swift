import CryptoKit
import Foundation
import SwiftUI
import zlib

private final class PrewarmUploadDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        // Apps Script returns its receipt via a one-time GET. Keep the TSV at the original endpoint.
        guard task.originalRequest?.url?.host == "script.google.com", request.httpMethod == "GET",
              let url = request.url, url.scheme == "https", url.host == "script.googleusercontent.com" else {
            completionHandler(nil)
            return
        }
        completionHandler(URLRequest(url: url))
    }
}

enum PrewarmUpload {
    static let setting = "prewarm.upload"
    static let label = "Contribute prewarm lists automatically"
    static let detail = "Sends pso_user.tsv, the game title ID, and version to the nxnative inbox."
    static let filteredHeader = "# prewarm-filtered-v1"
    private static let receipt = "prewarm.uploadedDigest"
    private static let maxBytes = 32 * 1024 * 1024
    private static let queue = DispatchQueue(label: "nxnative.prewarm-upload", qos: .utility)
    private static let session = URLSession(configuration: .ephemeral, delegate: PrewarmUploadDelegate(), delegateQueue: nil)
    private static var task: URLSessionUploadTask?
    private static var inFlight = false
    private static let row = #/S\t[0-9a-f]{16}_b\t[0-7]|C\t[0-9a-f]{16}_b|G\t[0-9a-f]{16}\t[0-9a-f]{16}|(?:R\t|M\t(?:-|[0-9a-f]{16}_b)\t)(?:[0-9a-f]{864}|[0-9a-f]{880}|[0-9a-f]{1008}|[0-9a-f]{1024})/#

    private struct Receipt: Decodable {
        let sha256: String
    }

    struct StoredReceipt: Codable, Equatable {
        let destination: String
        let captureSHA: String
        let shaderMapSHA: String
        let filterVersion: String
        let payloadSHA: String
    }

    typealias UploadTransport = (URLRequest, Data, @escaping (Data?, URLResponse?, Error?) -> Void) -> Void

    private static var destination: URL? {
        guard let endpoint = Bundle.main.object(forInfoDictionaryKey: "DMPrewarmUploadURL") as? String,
              var url = URLComponents(string: endpoint), url.scheme == "https",
              url.host == "script.google.com", url.path.wholeMatch(of: #/\/macros\/s\/[A-Za-z0-9_-]+\/exec/#) != nil,
              url.user == nil, url.password == nil,
              let title = Bundle.main.object(forInfoDictionaryKey: "DMTitleID") as? String,
              title.wholeMatch(of: #/[0-9A-F]{16}/#) != nil,
              let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String,
              version.wholeMatch(of: #/[A-Za-z0-9][A-Za-z0-9 ._+()-]{0,63}/#) != nil else { return nil }
        url.queryItems = [URLQueryItem(name: "title", value: title), URLQueryItem(name: "version", value: version)]
        url.percentEncodedQuery = url.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        url.fragment = nil
        return url.url
    }

    static var bundledShaderMap: URL? {
        guard let res = Bundle.main.resourceURL else { return nil }
        let fm = FileManager.default
        if fm.fileExists(atPath: res.appendingPathComponent("dm/programs.txt").path) { return nil }
        let map = res.appendingPathComponent("dm/shader_map.tsv")
        return fm.fileExists(atPath: map.path) ? map : nil
    }

    static var available: Bool { destination != nil && bundledShaderMap != nil }
    static var enabled: Bool { UserDefaults.standard.object(forKey: setting) as? Bool ?? true }

    static func setEnabled(_ value: Bool) {
        UserDefaults.standard.set(value, forKey: setting)
        if value { schedule() }
        else { queue.async { task?.cancel() } }
    }

    static func schedule() {
        guard enabled, let destination, let shaderMap = bundledShaderMap,
              let save = getenv("DM_SAVE").map({ String(cString: $0) }) else { return }
        let file = URL(fileURLWithPath: save).deletingLastPathComponent().appendingPathComponent("pso_user.tsv")
        if let override = getenv("DM_PSO_USER"), !String(cString: override).isEmpty,
           URL(fileURLWithPath: String(cString: override)).standardizedFileURL != file.standardizedFileURL { return }
        queue.async { send(file: file, to: destination, shaderMap: shaderMap) }
    }

    private static func loadShaderMap(data: Data) -> [String: String]? {
        guard let text = String(data: data, encoding: .utf8) else { return nil }
        var shaders: [String: String] = [:]
        for line in text.split(separator: "\n", omittingEmptySubsequences: true) {
            if line.hasPrefix("#") || line.hasPrefix("package\t") { continue }
            let cols = line.split(separator: "\t", maxSplits: 4, omittingEmptySubsequences: false)
            if cols.count >= 4 {
                shaders[String(cols[3])] = String(cols[2])
            }
        }
        return shaders.isEmpty ? nil : shaders
    }

    private static func hexNibble(_ c: UInt8) -> UInt8? {
        switch c {
        case 0x30...0x39: return c - 0x30
        case 0x61...0x66: return c - 0x61 + 10
        default: return nil
        }
    }

    private static func decodeHeader(_ hex: Substring) -> (vs: String, fs: String, vsStage: UInt8, fsStage: UInt8)? {
        let utf8 = Array(hex.utf8)
        guard utf8.count >= 100 else { return nil }
        var bytes = [UInt8](repeating: 0, count: 50)
        for i in 0..<50 {
            guard let hi = hexNibble(utf8[i * 2]), let lo = hexNibble(utf8[i * 2 + 1]) else { return nil }
            bytes[i] = (hi << 4) | lo
        }
        func cString(_ range: Range<Int>) -> String? {
            let slice = bytes[range]
            let end = slice.firstIndex(of: 0) ?? range.upperBound
            for idx in end..<range.upperBound where bytes[idx] != 0 { return nil }
            return String(bytes: bytes[range.lowerBound..<end], encoding: .ascii)
        }
        guard let vs = cString(0..<24), let fs = cString(24..<48) else { return nil }
        return (vs, fs, bytes[48], bytes[49])
    }

    private static func baseKey(_ lib: String, suffix: String) -> String? {
        guard lib.count == 16 + suffix.count, lib.hasSuffix(suffix) else { return nil }
        return String(lib.prefix(16))
    }

    private static func rowMatchesShaderMap(_ line: Substring, shaders: [String: String]) -> Bool {
        let fields = line.split(separator: "\t", omittingEmptySubsequences: false)
        guard let kind = fields.first else { return false }
        switch kind {
        case "C":
            guard fields.count == 2, let key = baseKey(String(fields[1]), suffix: "_b") else { return false }
            return shaders[key] == "compute"
        case "G":
            guard fields.count == 3 else { return false }
            return shaders[String(fields[1])] == "vertex" && shaders[String(fields[2])] == "geometry"
        case "R":
            guard fields.count == 2, let hdr = decodeHeader(fields[1]) else { return false }
            if let key = baseKey(hdr.vs, suffix: "_bgv") {
                guard shaders[key] == "geometry", hdr.vsStage == 0 else { return false }
            } else if let key = baseKey(hdr.vs, suffix: "_b") {
                guard shaders[key] == "vertex", hdr.vsStage == 0 else { return false }
            } else {
                return false
            }
            if !hdr.fs.isEmpty {
                guard let key = baseKey(hdr.fs, suffix: "_b"), shaders[key] == "pixel", hdr.fsStage == 1 else { return false }
            }
            return true
        case "M":
            guard fields.count == 3, let hdr = decodeHeader(fields[2]) else { return false }
            if fields[1] != "-" {
                guard let key = baseKey(String(fields[1]), suffix: "_b"), shaders[key] == "task" else { return false }
            }
            guard let key = baseKey(hdr.vs, suffix: "_b"), shaders[key] == "mesh",
                  hdr.vsStage == 4 || hdr.vsStage == 7 else { return false }
            if !hdr.fs.isEmpty {
                guard let fkey = baseKey(hdr.fs, suffix: "_b"), shaders[fkey] == "pixel", hdr.fsStage == 1 else { return false }
            }
            return true
        default:
            return false   // Drop legacy S rows and unknown rows
        }
    }

    private static func sha256Hex(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    static func loadReceipt(from defaults: UserDefaults) -> StoredReceipt? {
        guard let raw = defaults.data(forKey: receipt) else { return nil }
        return try? JSONDecoder().decode(StoredReceipt.self, from: raw)
    }

    private static func saveReceipt(_ value: StoredReceipt, to defaults: UserDefaults) {
        if let encoded = try? JSONEncoder().encode(value) {
            defaults.set(encoded, forKey: receipt)
        }
    }

    private static func readCaptureFile(_ file: URL, maxBytes: Int = maxBytes) -> Data? {
        let keys: Set<URLResourceKey> = [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey]
        guard let values = try? file.resourceValues(forKeys: keys), values.isRegularFile == true,
              values.isSymbolicLink != true, let size = values.fileSize, (1...maxBytes).contains(size),
              let data = try? Data(contentsOf: file), (1...maxBytes).contains(data.count) else { return nil }
        return data
    }

    static func snapshot(captureData rawCapture: Data, shaderMapData: Data? = nil, maxBytes: Int = maxBytes) -> Data? {
        guard (1...maxBytes).contains(rawCapture.count), let end = rawCapture.lastIndex(of: 10) else { return nil }
        let trimmed = rawCapture.prefix(through: end)
        guard trimmed.count > 1, let text = String(data: trimmed, encoding: .ascii) else { return nil }
        let lines = text.dropLast().split(separator: "\n", omittingEmptySubsequences: false)
        guard lines.allSatisfy({ $0.utf8.count <= 1045 && $0.wholeMatch(of: row) != nil }) else { return nil }
        guard let shaderMapData else { return Data(trimmed) }
        guard let shaders = loadShaderMap(data: shaderMapData) else { return nil }
        let filtered = lines.filter { rowMatchesShaderMap($0, shaders: shaders) }
        guard !filtered.isEmpty else { return nil }
        let out = Data((filteredHeader + "\n" + filtered.joined(separator: "\n") + "\n").utf8)
        guard out.count <= maxBytes else { return nil }
        return out
    }

    static func snapshot(_ file: URL, shaderMap: URL? = nil) -> Data? {
        guard let rawCapture = readCaptureFile(file) else { return nil }
        let rawMap: Data?
        if let shaderMap {
            guard let loaded = try? Data(contentsOf: shaderMap) else { return nil }
            rawMap = loaded
        } else {
            rawMap = nil
        }
        return snapshot(captureData: rawCapture, shaderMapData: rawMap)
    }

    static func send(file: URL, to destination: URL, shaderMap: URL, defaults: UserDefaults = .standard,
                     isEnabled: () -> Bool = { enabled },
                     filter: (Data, Data) -> Data? = { snapshot(captureData: $0, shaderMapData: $1) },
                     transport: UploadTransport? = nil) {
        guard !inFlight, task == nil, isEnabled(),
              let rawCapture = readCaptureFile(file),
              let rawMap = try? Data(contentsOf: shaderMap) else { return }
        let destKey = destination.absoluteString
        let captureSHA = sha256Hex(rawCapture)
        let shaderMapSHA = sha256Hex(rawMap)
        let stored = loadReceipt(from: defaults)
        if let stored,
           stored.destination == destKey,
           stored.captureSHA == captureSHA,
           stored.shaderMapSHA == shaderMapSHA,
           stored.filterVersion == filteredHeader {
            return
        }
        guard let data = filter(rawCapture, rawMap), !data.isEmpty, data.count <= maxBytes else { return }
        let digest = sha256Hex(data)
        if let stored, stored.destination == destKey, stored.payloadSHA == digest {
            saveReceipt(StoredReceipt(destination: destKey, captureSHA: captureSHA, shaderMapSHA: shaderMapSHA,
                                      filterVersion: filteredHeader, payloadSHA: digest), to: defaults)
            return
        }
        guard isEnabled() else { return }
        var request = URLRequest(url: destination, timeoutInterval: 60)
        request.httpMethod = "POST"
        request.setValue("text/tab-separated-values", forHTTPHeaderField: "Content-Type")
        let complete: (Data?, URLResponse?, Error?) -> Void = { body, response, error in
            inFlight = false
            task = nil
            if error == nil, (response as? HTTPURLResponse)?.statusCode == 200,
               let body, (try? JSONDecoder().decode(Receipt.self, from: body))?.sha256 == digest {
                saveReceipt(StoredReceipt(destination: destKey, captureSHA: captureSHA, shaderMapSHA: shaderMapSHA,
                                          filterVersion: filteredHeader, payloadSHA: digest), to: defaults)
            }
        }
        inFlight = true
        if let transport {
            transport(request, data, complete)
        } else {
            let next = session.uploadTask(with: request, from: data) { body, response, error in
                queue.async { complete(body, response, error) }
            }
            task = next
            next.resume()
        }
    }
}

struct PrewarmUploadSetting: View {
    @AppStorage(PrewarmUpload.setting) private var enabled = true

    var body: some View {
        if PrewarmUpload.available {
            Toggle(isOn: Binding(get: { enabled }, set: { PrewarmUpload.setEnabled($0) })) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(PrewarmUpload.label)
                    Text(PrewarmUpload.detail).font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }
}

@_cdecl("dm_prewarm_upload_schedule")
public func dmPrewarmUploadSchedule() {
    PrewarmUpload.schedule()
}

/// The Mac launcher's `--update-prewarm` (launcher.c; docs/frontends.md): PrewarmManifestUpdate.update without the window, for a front end.
/// One JSON line on stdout, {"result": "updated" | "up_to_date" | "not_found" | "failed" | "unavailable", "pipelines": N, "message": "..."}; exit 0 when the
/// list is settled (updated, up to date, or none online), 1 when the update failed, 2 when the app has no prewarm list to update (PrewarmManifestUpdate.available).
/// The update calls back on the main queue, so the main run loop turns until it has.
@_cdecl("dm_prewarm_manifest_update_cli")
public func dmPrewarmManifestUpdateCLI() -> Int32 {
    func emit(_ fields: [String: Any]) -> Void {
        if let data = try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys]), let line = String(data: data, encoding: .utf8) {
            print(line)
        }
        fflush(stdout)
    }
    guard PrewarmManifestUpdate.available else { emit(["result": "unavailable"]); return 2 }
    var outcome: PrewarmManifestUpdate.Result?
    PrewarmManifestUpdate.update { outcome = $0 }
    while outcome == nil { _ = RunLoop.main.run(mode: .default, before: Date(timeIntervalSinceNow: 0.1)) }
    switch outcome! {
    case .updated(let n): emit(["result": "updated", "pipelines": n]); return 0
    case .upToDate(let n): emit(["result": "up_to_date", "pipelines": n]); return 0
    case .notFound: emit(["result": "not_found"]); return 0
    case .failed(let message): emit(["result": "failed", "message": message]); return 1
    }
}

private final class PrewarmManifestDelegate: NSObject, URLSessionTaskDelegate {
    let allowedHost: String
    init(allowedHost: String) { self.allowedHost = allowedHost }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        guard request.httpMethod == "GET", let url = request.url, url.scheme == "https", url.host == allowedHost else {
            completionHandler(nil)
            return
        }
        completionHandler(URLRequest(url: url))
    }
}

enum PrewarmManifestUpdate {
    enum Result: Equatable {
        case updated(pipelines: Int)
        case upToDate(pipelines: Int)
        case notFound
        case failed(String)
    }

    static let label = "Update prewarm list"
    static let defaultDetail = "Download the latest community prewarm list from GitHub."
    static let maxCompressedBytes = 32 * 1024 * 1024
    static let maxInflatedBytes = 256 * 1024 * 1024
    private static let etagKey = "prewarm.manifest.etag"
    private static let rowsKey = "prewarm.manifest.rows"
    private static let host = "raw.githubusercontent.com"
    private static let session = URLSession(configuration: .ephemeral, delegate: PrewarmManifestDelegate(allowedHost: host), delegateQueue: nil)

    static var titleID: String? {
        guard let title = Bundle.main.object(forInfoDictionaryKey: "DMTitleID") as? String,
              title.wholeMatch(of: #/[0-9A-F]{16}/#) != nil else { return nil }
        return title
    }

    static var sourceURL: URL? {
        guard let title = titleID else { return nil }
        return URL(string: "https://\(host)/seedds/nxnative/main/dm/games/\(title)/pso_manifest.tsv.gz")
    }

    static var destinationFile: URL? {
        guard let save = getenv("DM_SAVE").map({ String(cString: $0) }), !save.isEmpty else { return nil }
        return URL(fileURLWithPath: save).deletingLastPathComponent().appendingPathComponent("pso_manifest.tsv.gz")
    }

    static var available: Bool {
        guard sourceURL != nil, destinationFile != nil, let res = Bundle.main.resourceURL else { return false }
        let fm = FileManager.default
        if fm.fileExists(atPath: res.appendingPathComponent("dm/programs.txt").path) { return false }
        if fm.fileExists(atPath: res.appendingPathComponent("dm/c1_full.tsv").path) { return true }
        if let msl = try? fm.contentsOfDirectory(atPath: res.appendingPathComponent("msl").path),
           msl.contains(where: { $0.hasPrefix("b-") }) { return true }
        return false
    }

    static func installedSummary(file: URL? = destinationFile, defaults: UserDefaults = .standard) -> String? {
        guard let file, FileManager.default.fileExists(atPath: file.path) else { return nil }
        let count = defaults.integer(forKey: rowsKey)
        if count > 0 { return "Downloaded list active (\(count.formatted()) pipelines)." }
        return "Downloaded prewarm list active."
    }

    /// Inflate a single- or multi-member gzip stream with a strict upper bound on uncompressed bytes.
    static func gunzip(_ data: Data, maxBytes: Int = maxInflatedBytes) -> Data? {
        guard data.count >= 2, data[data.startIndex] == 0x1f, data[data.index(after: data.startIndex)] == 0x8b,
              data.count <= Int(UInt32.max) else { return nil }
        return data.withUnsafeBytes { raw -> Data? in
            guard let base = raw.bindMemory(to: Bytef.self).baseAddress else { return nil }
            var zs = z_stream()
            guard inflateInit2_(&zs, 15 + 32, ZLIB_VERSION, Int32(MemoryLayout<z_stream>.size)) == Z_OK else { return nil }
            defer { inflateEnd(&zs) }
            zs.next_in = UnsafeMutablePointer(mutating: base)
            zs.avail_in = uInt(raw.count)
            var out = Data()
            out.reserveCapacity(min(maxBytes, data.count < (1 << 22) ? data.count * 4 : (1 << 24)))
            var chunk = [UInt8](repeating: 0, count: 65536)
            while true {
                let rc: Int32 = chunk.withUnsafeMutableBytes { dst in
                    zs.next_out = dst.bindMemory(to: Bytef.self).baseAddress
                    zs.avail_out = uInt(dst.count)
                    return inflate(&zs, Z_NO_FLUSH)
                }
                let have = chunk.count - Int(zs.avail_out)
                if have > 0 {
                    if out.count + have > maxBytes { return nil }
                    out.append(contentsOf: chunk[0..<have])
                }
                if rc == Z_STREAM_END {
                    if zs.avail_in == 0 { return out }
                    guard zs.avail_in >= 2, zs.next_in[0] == 0x1f, zs.next_in[1] == 0x8b,
                          inflateReset(&zs) == Z_OK else { return nil }
                    continue
                }
                if rc != Z_OK { return nil }
            }
        }
    }

    private static func isHex(_ b: UInt8) -> Bool {
        (b >= 0x30 && b <= 0x39) || (b >= 0x61 && b <= 0x66)
    }

    private static func isHexRun(_ s: UnsafeBufferPointer<UInt8>, _ start: Int, _ end: Int) -> Bool {
        guard end > start, ((end - start) & 1) == 0, end - start <= 4096 else { return false }
        for i in start..<end where !isHex(s[i]) { return false }
        return true
    }

    private static func isKey16(_ s: UnsafeBufferPointer<UInt8>, _ start: Int) -> Bool {
        guard start + 16 <= s.count else { return false }
        for i in start..<(start + 16) where !isHex(s[i]) { return false }
        return true
    }

    private static func isLib(_ s: UnsafeBufferPointer<UInt8>, _ start: Int, _ end: Int, allowSuffix: Bool) -> Bool {
        let len = end - start
        guard len >= 18, isKey16(s, start), s[start + 16] == 0x5f, s[start + 17] == 0x62 else { return false }   // <16hex>_b
        if len == 18 { return true }
        guard allowSuffix, len <= 24 else { return false }   // legacy side-library names (_bgv, _bg3, _bp, _bx, ...)
        for i in (start + 18)..<end {
            let b = s[i]
            if !((b >= 0x30 && b <= 0x39) || (b >= 0x61 && b <= 0x7a)) { return false }
        }
        return true
    }

    /// Validate a downloaded gzipped manifest without allocating a full-file Swift String. Returns the count of R/C/M pipeline rows, or nil if invalid.
    static func validate(_ gzData: Data, maxCompressed: Int = maxCompressedBytes, maxInflated: Int = maxInflatedBytes) -> Int? {
        guard (1...maxCompressed).contains(gzData.count), let raw = gunzip(gzData, maxBytes: maxInflated) else { return nil }
        return raw.withUnsafeBytes { buf -> Int? in
            let s = buf.bindMemory(to: UInt8.self)
            var pipelines = 0
            var pos = 0
            while pos < s.count {
                var end = pos
                while end < s.count && s[end] != 0x0a { end += 1 }
                let len = end - pos
                if len > 0 {
                    let b0 = s[pos]
                    if b0 == 0x23 {   // comment line (#): verify valid UTF-8
                        guard String(bytes: s[pos..<end], encoding: .utf8) != nil else { return nil }
                    } else {
                        guard len >= 3, s[pos + 1] == 0x09 else { return nil }   // <kind><TAB>...
                        switch b0 {
                        case 0x52:   // R<TAB><hex>
                            guard isHexRun(s, pos + 2, end) else { return nil }
                            pipelines += 1
                        case 0x43:   // C<TAB><key>_b
                            guard isLib(s, pos + 2, end, allowSuffix: false) else { return nil }
                            pipelines += 1
                        case 0x4d:   // M<TAB>(-|<key>_b)<TAB><hex>
                            var tab = pos + 2
                            while tab < end && s[tab] != 0x09 { tab += 1 }
                            guard tab < end else { return nil }
                            let validTask = (tab == pos + 3 && s[pos + 2] == 0x2d) || isLib(s, pos + 2, tab, allowSuffix: false)
                            guard validTask, isHexRun(s, tab + 1, end) else { return nil }
                            pipelines += 1
                        case 0x53:   // legacy S<TAB><key>_b[suffix]<TAB>[0-7]
                            guard len >= 5, s[end - 2] == 0x09, s[end - 1] >= 0x30, s[end - 1] <= 0x37,
                                  isLib(s, pos + 2, end - 2, allowSuffix: true) else { return nil }
                        case 0x47:   // G<TAB><16hex><TAB><16hex>
                            guard len == 35, s[pos + 18] == 0x09, isKey16(s, pos + 2), isKey16(s, pos + 19) else { return nil }
                        default:
                            return nil
                        }
                    }
                }
                pos = end < s.count ? end + 1 : s.count
            }
            return pipelines
        }
    }

    static func update(url: URL? = sourceURL, destination: URL? = destinationFile, defaults: UserDefaults = .standard,
                       session: URLSession? = nil, completion: @escaping (Result) -> Void) {
        guard let url, let destination else {
            DispatchQueue.main.async { completion(.failed("Prewarm list location is unavailable.")) }
            return
        }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30)
        request.httpMethod = "GET"
        if FileManager.default.fileExists(atPath: destination.path), let etag = defaults.string(forKey: etagKey), !etag.isEmpty {
            request.setValue(etag, forHTTPHeaderField: "If-None-Match")
        }
        let activeSession = session ?? Self.session
        activeSession.dataTask(with: request) { data, response, error in
            let result: Result
            if let error {
                result = .failed(error.localizedDescription)
            } else if let http = response as? HTTPURLResponse {
                switch http.statusCode {
                case 304:
                    result = .upToDate(pipelines: defaults.integer(forKey: rowsKey))
                case 404:
                    result = .notFound
                case 200:
                    if let data, let count = validate(data) {
                        do {
                            try FileManager.default.createDirectory(at: destination.deletingLastPathComponent(), withIntermediateDirectories: true)
                            try data.write(to: destination, options: .atomic)
                            if let etag = http.value(forHTTPHeaderField: "ETag"), !etag.isEmpty {
                                defaults.set(etag, forKey: etagKey)
                            } else {
                                defaults.removeObject(forKey: etagKey)
                            }
                            defaults.set(count, forKey: rowsKey)
                            result = .updated(pipelines: count)
                        } catch {
                            result = .failed("Could not save prewarm list: \(error.localizedDescription)")
                        }
                    } else {
                        result = .failed("Downloaded file is not a valid prewarm list.")
                    }
                default:
                    result = .failed("Server returned HTTP \(http.statusCode).")
                }
            } else {
                result = .failed("Unexpected server response.")
            }
            DispatchQueue.main.async { completion(result) }
        }.resume()
    }
}

struct PrewarmManifestSetting: View {
    @State private var updating = false
    @State private var status = PrewarmManifestUpdate.installedSummary() ?? PrewarmManifestUpdate.defaultDetail

    var body: some View {
        if PrewarmManifestUpdate.available {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Button(PrewarmManifestUpdate.label) {
                        updating = true
                        status = "Checking GitHub…"
                        PrewarmManifestUpdate.update { result in
                            updating = false
                            switch result {
                            case .updated(let n):
                                status = "Updated (\(n.formatted()) pipelines). New pipelines prepare on next launch."
                            case .upToDate(let n):
                                status = n > 0 ? "Already up to date (\(n.formatted()) pipelines)." : "Already up to date."
                            case .notFound:
                                status = "No online prewarm list for this game yet."
                            case .failed(let message):
                                status = "Update failed: \(message)"
                            }
                        }
                    }
                    .disabled(updating)
                    if updating { ProgressView().controlSize(.small) }
                }
                Text(status).font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}
