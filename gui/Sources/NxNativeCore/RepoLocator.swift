import Foundation

public enum RepairAction: Sendable, Equatable {
    case downloadMetalToolchain
    case brewInstall(brewPath: String, formulas: [String])
    case pipInstall(pythonPath: String, packages: [String], breakSystemPackages: Bool)
    case openURL(URL, label: String)

    public var buttonTitle: String {
        switch self {
        case .downloadMetalToolchain:
            return "Download Metal"
        case .brewInstall(_, let formulas):
            return "Install \(formulas.joined(separator: ", "))"
        case .pipInstall:
            return "Install Packages"
        case .openURL(_, let label):
            return label
        }
    }

    public var isAutomated: Bool {
        switch self {
        case .downloadMetalToolchain, .brewInstall, .pipInstall:
            return true
        case .openURL:
            return false
        }
    }

    public var commandSummary: String {
        switch self {
        case .downloadMetalToolchain:
            return "xcodebuild -downloadComponent MetalToolchain"
        case .brewInstall(_, let formulas):
            return "brew install \(formulas.joined(separator: " "))"
        case .pipInstall(let py, let packages, let breakSys):
            let extra = breakSys ? " --break-system-packages" : ""
            return "\(py) -m pip install\(extra) \(packages.joined(separator: " "))"
        case .openURL(let url, _):
            return url.absoluteString
        }
    }
}

public struct ToolCheckItem: Identifiable, Sendable, Equatable {
    public enum Status: Sendable, Equatable {
        case ok(String)
        case warning(String)
        case missing(String)
    }

    public let id: String
    public let name: String
    public let status: Status
    public let repairAction: RepairAction?

    public init(id: String, name: String, status: Status, repairAction: RepairAction? = nil) {
        self.id = id
        self.name = name
        self.status = status
        self.repairAction = repairAction
    }

    public var isOK: Bool {
        if case .ok = status { return true }
        return false
    }

    public var detail: String {
        switch status {
        case .ok(let s), .warning(let s), .missing(let s): return s
        }
    }
}

public enum RepoLocator {
    /// Returns true if `url` looks like an `nxnative` repository root.
    public static func isValidRepoRoot(_ url: URL) -> Bool {
        let fm = FileManager.default
        return fm.isReadableFile(atPath: url.appendingPathComponent("scripts/build_ipa_from_nsp.py").path)
            && fm.isReadableFile(atPath: url.appendingPathComponent("dm/games/settings.tsv").path)
    }

    /// Searches upward from the current executable and working directory to find the `nxnative` repo root.
    public static func autoDetectRepoRoot(savedPath: String? = nil) -> URL? {
        if let savedPath, !savedPath.isEmpty {
            let url = URL(fileURLWithPath: savedPath)
            if isValidRepoRoot(url) { return url.standardizedFileURL }
        }

        var seeds: [URL] = [
            URL(fileURLWithPath: FileManager.default.currentDirectoryPath),
            Bundle.main.bundleURL,
            URL(fileURLWithPath: CommandLine.arguments.first ?? "").deletingLastPathComponent()
        ]
        if let src = ProcessInfo.processInfo.environment["NXNATIVE_REPO"] {
            seeds.insert(URL(fileURLWithPath: src), at: 0)
        }

        for seed in seeds {
            var cursor = seed.standardizedFileURL
            for _ in 0..<8 {
                if isValidRepoRoot(cursor) {
                    return cursor
                }
                let parent = cursor.deletingLastPathComponent()
                if parent.path == cursor.path { break }
                cursor = parent
            }
        }
        return nil
    }

    /// The virtual environment a Python path belongs to: the folder above its `bin/` that holds `pyvenv.cfg`, or nil
    /// for a base interpreter. Python decides the same way from the path it was started by, so a venv's `bin/python3`
    /// loads the venv's packages only when run by that path, not by the base interpreter its symlink leads to.
    public static func venvRoot(forPython path: String) -> URL? {
        guard !path.isEmpty else { return nil }
        let root = lexical(URL(fileURLWithPath: path))
            .deletingLastPathComponent()
            .deletingLastPathComponent()
        return FileManager.default.fileExists(atPath: root.appendingPathComponent("pyvenv.cfg").path) ? root : nil
    }

    /// The interpreter path to run for what the user picked in Settings: a venv folder becomes its `bin/python3`,
    /// and a file stays as picked, with `..` removed but symlinks kept (see `venvRoot(forPython:)`).
    public static func pythonPath(forSelection url: URL) -> String {
        let picked = lexical(url)
        var isDir: ObjCBool = false
        if FileManager.default.fileExists(atPath: picked.path, isDirectory: &isDir), isDir.boolValue,
           let python = venvPython(in: picked) {
            return python
        }
        return picked.path
    }

    /// `url` with `.` and `..` removed as text. Not `standardizedFileURL`: for a path with `..` it resolves every
    /// symlink, the last one too, which turns a venv's `bin/python3` back into its base interpreter.
    static func lexical(_ url: URL) -> URL {
        var parts: [String] = []
        for part in url.path.split(separator: "/", omittingEmptySubsequences: true) {
            switch part {
            case ".": continue
            case "..": if !parts.isEmpty { parts.removeLast() }
            default: parts.append(String(part))
            }
        }
        return URL(fileURLWithPath: "/" + parts.joined(separator: "/"))
    }

    /// `bin/python3` (or `bin/python`) of a folder that is a virtual environment.
    static func venvPython(in root: URL) -> String? {
        let fm = FileManager.default
        guard fm.fileExists(atPath: root.appendingPathComponent("pyvenv.cfg").path) else { return nil }
        for name in ["python3", "python"] {
            let path = root.appendingPathComponent("bin/\(name)").path
            if fm.isExecutableFile(atPath: path) { return path }
        }
        return nil
    }

    /// Virtual environments the build tools may use, most specific first: `$VIRTUAL_ENV`, then `.venv` or `venv`
    /// in the checkout, `<checkout name>-venv` or `venv` beside it, and `venv` at the root of the checkout's volume.
    public static func venvCandidates(repoRoot: URL?, environment: [String: String]) -> [URL] {
        var dirs: [URL] = []
        if let active = environment["VIRTUAL_ENV"], !active.isEmpty {
            dirs.append(URL(fileURLWithPath: active, isDirectory: true))
        }
        if let repo = repoRoot.map(lexical) {
            let parent = repo.deletingLastPathComponent()
            dirs.append(repo.appendingPathComponent(".venv", isDirectory: true))
            dirs.append(repo.appendingPathComponent("venv", isDirectory: true))
            dirs.append(parent.appendingPathComponent("\(repo.lastPathComponent)-venv", isDirectory: true))
            dirs.append(parent.appendingPathComponent("venv", isDirectory: true))
            if let volume = (try? repo.resourceValues(forKeys: [.volumeURLKey]))?.volume {
                dirs.append(volume.appendingPathComponent("venv", isDirectory: true))
            }
        }
        var seen = Set<String>()
        return dirs.map(lexical).filter { seen.insert($0.path).inserted }
    }

    /// Finds the Python 3 to run the build tools with. A saved choice wins, except a base interpreter that one of the
    /// venvs found here is built on: the Settings file panel resolves the venv's `bin/python3` symlink to it, and it
    /// lacks the venv's packages, so that venv's own path is returned instead. With nothing saved, the first venv
    /// found, then Homebrew, `/usr/local`, python.org and `/usr/bin/python3`.
    public static func autoDetectPython(
        savedPath: String? = nil,
        repoRoot: URL? = nil,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> String {
        let fm = FileManager.default
        let venvPythons = venvCandidates(repoRoot: repoRoot, environment: environment).compactMap(venvPython(in:))
        if let savedPath, !savedPath.isEmpty, fm.isExecutableFile(atPath: savedPath) {
            if venvRoot(forPython: savedPath) == nil {
                let target = URL(fileURLWithPath: savedPath).resolvingSymlinksInPath().path
                if let venv = venvPythons.first(where: {
                    URL(fileURLWithPath: $0).resolvingSymlinksInPath().path == target
                }) {
                    return venv
                }
            }
            return savedPath
        }
        if let venv = venvPythons.first {
            return venv
        }
        let candidates = [
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
            "/usr/bin/python3"
        ]
        for path in candidates where fm.isExecutableFile(atPath: path) {
            return path
        }
        return "/usr/bin/python3"
    }

    /// Scans common macOS locations (Switch emulators, `~/.switch`, `~/keys`, `~/Games`, and top-level external volumes)
    /// for a readable, non-empty `prod.keys` file. Never reads or logs key contents.
    public static func autoDetectProdKeys(
        savedPath: String? = nil,
        homeDirectory: URL = FileManager.default.homeDirectoryForCurrentUser,
        volumesDirectory: URL? = URL(fileURLWithPath: "/Volumes", isDirectory: true)
    ) -> String? {
        let fm = FileManager.default

        func validKeyFile(_ path: String) -> Bool {
            guard !path.isEmpty, fm.isReadableFile(atPath: path),
                  let attrs = try? fm.attributesOfItem(atPath: path),
                  let size = attrs[.size] as? NSNumber,
                  size.int64Value > 0 else { return false }
            return true
        }

        if let savedPath, validKeyFile(savedPath) {
            return URL(fileURLWithPath: savedPath).standardizedFileURL.path
        }

        for envKey in ["PROD_KEYS", "DM_KEYS"] {
            if let envPath = ProcessInfo.processInfo.environment[envKey], validKeyFile(envPath) {
                return URL(fileURLWithPath: envPath).standardizedFileURL.path
            }
        }

        let relativeCandidates = [
            "Library/Application Support/nxnative/prod.keys",
            "Library/Application Support/nxnative/system/prod.keys",
            "Library/Application Support/Ryujinx/system/prod.keys",
            ".config/Ryujinx/system/prod.keys",
            "Library/Application Support/yuzu/keys/prod.keys",
            "Library/Application Support/suyu/keys/prod.keys",
            "Library/Application Support/sudachi/keys/prod.keys",
            "Library/Application Support/eden/keys/prod.keys",
            "Library/Application Support/citron/keys/prod.keys",
            ".switch/prod.keys",
            "keys/prod.keys",
            "Keys/prod.keys",
            "prod.keys",
            "Games/prod.keys",
            "Games/keys/prod.keys",
            "Switch/prod.keys",
            "Switch/keys/prod.keys",
            "Documents/prod.keys",
            "Downloads/prod.keys",
            "Desktop/prod.keys"
        ]

        for rel in relativeCandidates {
            let candidate = homeDirectory.appendingPathComponent(rel).path
            if validKeyFile(candidate) {
                return URL(fileURLWithPath: candidate).standardizedFileURL.path
            }
        }

        if let volumesDirectory,
           let mounts = try? fm.contentsOfDirectory(
               at: volumesDirectory,
               includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey],
               options: [.skipsHiddenFiles]
           ) {
            for mount in mounts {
                let vals = try? mount.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
                if vals?.isSymbolicLink == true || vals?.isDirectory != true { continue }
                for sub in ["prod.keys", "keys/prod.keys", "Keys/prod.keys", "switch/prod.keys", "Switch/prod.keys", "nsp/prod.keys"] {
                    let candidate = mount.appendingPathComponent(sub).path
                    if validKeyFile(candidate) {
                        return URL(fileURLWithPath: candidate).standardizedFileURL.path
                    }
                }
            }
        }

        return nil
    }

    public static func findExecutable(_ name: String) -> String? {
        let fm = FileManager.default
        let dirs = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/usr/bin", "/bin"]
        for dir in dirs {
            let full = "\(dir)/\(name)"
            if fm.isExecutableFile(atPath: full) { return full }
        }
        return nil
    }

    /// Runs a comprehensive check of all requirements from `README.md`, attaching automated repair actions where possible.
    public static func runHealthCheck(repoRoot: URL?, pythonExecutable: String) -> [ToolCheckItem] {
        var items: [ToolCheckItem] = []

        // 1. Repository
        if let repoRoot, isValidRepoRoot(repoRoot) {
            items.append(ToolCheckItem(id: "repo", name: "nxnative repository", status: .ok(repoRoot.path)))
        } else {
            items.append(ToolCheckItem(id: "repo", name: "nxnative repository", status: .missing("Choose your nxnative checkout folder in Settings")))
        }

        // 2. Xcode
        if let xcode = runCapture("/usr/bin/xcodebuild", args: ["-version"]) {
            let firstLine = xcode.split(whereSeparator: \.isNewline).first.map(String.init) ?? xcode
            items.append(ToolCheckItem(id: "xcode", name: "Xcode", status: .ok(firstLine)))
        } else {
            items.append(ToolCheckItem(
                id: "xcode",
                name: "Xcode",
                status: .missing("Xcode not found (xcodebuild failed)"),
                repairAction: .openURL(URL(string: "https://developer.apple.com/download/all/")!, label: "Get Xcode")
            ))
        }

        // 3. Metal toolchain
        if let metalPath = runCapture("/usr/bin/xcrun", args: ["-find", "metal"])?.trimmingCharacters(in: .whitespacesAndNewlines),
           !metalPath.isEmpty {
            let metalVer = runCapture("/usr/bin/xcrun", args: ["metal", "--version"])?
                .split(whereSeparator: \.isNewline)
                .first
                .map(String.init) ?? metalPath
            items.append(ToolCheckItem(id: "metal", name: "Metal toolchain", status: .ok(metalVer)))
        } else {
            items.append(ToolCheckItem(
                id: "metal",
                name: "Metal toolchain",
                status: .missing("Metal compiler component not installed"),
                repairAction: .downloadMetalToolchain
            ))
        }

        // 4. Homebrew
        let brewPath = findExecutable("brew")
        if let brewPath {
            items.append(ToolCheckItem(id: "brew", name: "Homebrew", status: .ok(brewPath)))
        } else {
            items.append(ToolCheckItem(
                id: "brew",
                name: "Homebrew",
                status: .missing("Homebrew not installed"),
                repairAction: .openURL(URL(string: "https://brew.sh")!, label: "Get Homebrew")
            ))
        }

        // 5. Homebrew CLI tools: xcodegen, zstd, glslang
        let cliTools: [(id: String, bin: String, formula: String)] = [
            ("xcodegen", "xcodegen", "xcodegen"),
            ("zstd", "zstd", "zstd"),
            ("glslang", "glslangValidator", "glslang")
        ]
        var missingFormulas: [String] = []
        var foundTools: [String] = []
        for tool in cliTools {
            if findExecutable(tool.bin) != nil {
                foundTools.append(tool.formula)
            } else {
                missingFormulas.append(tool.formula)
            }
        }
        if missingFormulas.isEmpty {
            items.append(ToolCheckItem(
                id: "cli-tools",
                name: "CLI tools (xcodegen, zstd, glslang)",
                status: .ok("All installed")
            ))
        } else {
            let action: RepairAction? = brewPath.map { .brewInstall(brewPath: $0, formulas: missingFormulas) }
            items.append(ToolCheckItem(
                id: "cli-tools",
                name: "CLI tools (xcodegen, zstd, glslang)",
                status: .missing("Missing: \(missingFormulas.joined(separator: ", "))"),
                repairAction: action
            ))
        }

        // 6. Python 3.12+ arm64 & pip packages
        let probeScript = """
        import importlib.metadata, importlib.util, json, os, platform, sys, sysconfig
        ver = list(sys.version_info[:3])
        arch = platform.machine()
        in_venv = (sys.prefix != sys.base_prefix)
        stdlib = sysconfig.get_path("stdlib") or ""
        ext_managed = (not in_venv) and os.path.exists(os.path.join(stdlib, "EXTERNALLY-MANAGED"))
        missing = []
        for mod, spec in [("lz4", "lz4"), ("fontTools", "fonttools"), ("nsz", "nsz"), ("zbic", "zbic")]:
            if importlib.util.find_spec(mod) is None:
                missing.append(spec)
        if importlib.util.find_spec("capstone") is None:
            missing.append("capstone>=5,<6")
        else:
            try:
                cv = importlib.metadata.version("capstone")
                major = int(cv.split(".")[0])
                if major != 5:
                    missing.append("capstone>=5,<6")
            except Exception:
                pass
        if sys.version_info < (3, 14) and importlib.util.find_spec("backports.zstd") is None:
            missing.append("backports.zstd")
        print(json.dumps({
            "version": ver,
            "arch": arch,
            "ext_managed": ext_managed,
            "in_venv": in_venv,
            "missing": missing
        }))
        """

        if let raw = runCapture(pythonExecutable, args: ["-c", probeScript]),
           let data = raw.data(using: .utf8),
           let info = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let ver = info["version"] as? [Int], ver.count >= 2,
           let arch = info["arch"] as? String {
            let verText = ver.map(String.init).joined(separator: ".")
            let isVersionOK = ver[0] > 3 || (ver[0] == 3 && ver[1] >= 12)
            let isArm64 = arch == "arm64"

            if isVersionOK && isArm64 {
                let kind = (info["in_venv"] as? Bool ?? false) ? "venv" : "system"
                items.append(ToolCheckItem(
                    id: "python",
                    name: "Python",
                    status: .ok("Python \(verText) (\(arch), \(kind)) — \(pythonExecutable)")
                ))
            } else {
                let reason = !isArm64 ? "Needs arm64 Python (found \(arch))" : "Needs Python 3.12+ (found \(verText))"
                let action: RepairAction? = brewPath.map { .brewInstall(brewPath: $0, formulas: ["python"]) }
                items.append(ToolCheckItem(
                    id: "python",
                    name: "Python",
                    status: .warning(reason),
                    repairAction: action
                ))
            }

            let missingPkgs = info["missing"] as? [String] ?? []
            let extManaged = info["ext_managed"] as? Bool ?? false
            if missingPkgs.isEmpty {
                items.append(ToolCheckItem(
                    id: "pypkgs",
                    name: "Python packages",
                    status: .ok("lz4, capstone 5.x, fonttools, nsz, zbic installed")
                ))
            } else {
                items.append(ToolCheckItem(
                    id: "pypkgs",
                    name: "Python packages",
                    status: .missing("Missing: \(missingPkgs.joined(separator: ", "))"),
                    repairAction: .pipInstall(
                        pythonPath: pythonExecutable,
                        packages: missingPkgs,
                        breakSystemPackages: extManaged
                    )
                ))
            }
        } else {
            let action: RepairAction? = brewPath.map { .brewInstall(brewPath: $0, formulas: ["python"]) }
            items.append(ToolCheckItem(
                id: "python",
                name: "Python",
                status: .missing("Could not execute \(pythonExecutable)"),
                repairAction: action
            ))
        }

        return items
    }

    private static func runCapture(_ executable: String, args: [String]) -> String? {
        guard FileManager.default.isExecutableFile(atPath: executable) else { return nil }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executable)
        proc.arguments = args
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = Pipe()
        proc.standardInput = FileHandle.nullDevice
        do {
            try proc.run()
            proc.waitUntilExit()
            guard proc.terminationStatus == 0 else { return nil }
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            return String(decoding: data, as: UTF8.self)
        } catch {
            return nil
        }
    }
}

/// Runs one or more `RepairAction` commands sequentially with live output streaming and cancellation.
public final class EnvironmentRepairRunner: @unchecked Sendable {
    private let lock = NSLock()
    private var currentProcess: Process?
    private var cancelled = false

    public init() {}

    public func run(
        actions: [RepairAction],
        onLine: @escaping @Sendable (String) -> Void,
        onComplete: @escaping @Sendable (_ succeeded: Bool, _ summary: String) -> Void
    ) {
        let runnable = actions.filter(\.isAutomated)
        guard !runnable.isEmpty else {
            onComplete(true, "Nothing to repair automatically.")
            return
        }

        lock.withLock { cancelled = false }

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            for action in runnable {
                if self.lock.withLock({ self.cancelled }) {
                    onComplete(false, "Repair cancelled.")
                    return
                }
                onLine("$ \(action.commandSummary)")
                let (ok, code) = self.execute(action, onLine: onLine)
                if !ok {
                    let wasCancelled = self.lock.withLock { self.cancelled }
                    if wasCancelled {
                        onComplete(false, "Repair cancelled.")
                    } else {
                        onComplete(false, "Command failed (exit \(code)): \(action.commandSummary)")
                    }
                    return
                }
            }
            onComplete(true, "Environment repair finished.")
        }
    }

    public func cancel() {
        let proc: Process? = lock.withLock {
            cancelled = true
            return currentProcess
        }
        proc?.terminate()
    }

    private func execute(_ action: RepairAction, onLine: @escaping @Sendable (String) -> Void) -> (Bool, Int32) {
        let executable: String
        let args: [String]
        switch action {
        case .downloadMetalToolchain:
            executable = "/usr/bin/xcodebuild"
            args = ["-downloadComponent", "MetalToolchain"]
        case .brewInstall(let brewPath, let formulas):
            executable = brewPath
            args = ["install"] + formulas
        case .pipInstall(let pythonPath, let packages, let breakSys):
            executable = pythonPath
            var pipArgs = ["-m", "pip", "install"]
            if breakSys { pipArgs.append("--break-system-packages") }
            pipArgs.append(contentsOf: packages)
            args = pipArgs
        case .openURL:
            return (true, 0)
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executable)
        proc.arguments = args

        var env = ProcessInfo.processInfo.environment
        let brewPaths = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin"]
        let currentPath = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        let missingBrew = brewPaths.filter { !currentPath.split(separator: ":").contains(Substring($0)) }
        if !missingBrew.isEmpty {
            env["PATH"] = (missingBrew + [currentPath]).joined(separator: ":")
        }
        env["PYTHONUNBUFFERED"] = "1"
        proc.environment = env

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        proc.standardInput = FileHandle.nullDevice

        final class RepairLineBuffer: @unchecked Sendable {
            private let lock = NSLock()
            private var buffer = Data()

            func append(_ data: Data, onLine: (String) -> Void) {
                let lines: [String] = lock.withLock {
                    buffer.append(data)
                    var out: [String] = []
                    while let idx = buffer.firstIndex(of: 0x0A) {
                        let slice = buffer[..<idx]
                        buffer.removeSubrange(...idx)
                        let text = String(decoding: slice, as: UTF8.self).trimmingCharacters(in: CharacterSet(charactersIn: "\r"))
                        if !text.isEmpty { out.append(text) }
                    }
                    return out
                }
                for line in lines { onLine(line) }
            }

            func flush(onLine: (String) -> Void) {
                let tail: String = lock.withLock {
                    guard !buffer.isEmpty else { return "" }
                    let text = String(decoding: buffer, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
                    buffer.removeAll()
                    return text
                }
                if !tail.isEmpty { onLine(tail) }
            }
        }

        let lineBuffer = RepairLineBuffer()
        pipe.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            lineBuffer.append(data, onLine: onLine)
        }

        lock.withLock { currentProcess = proc }
        do {
            try proc.run()
            proc.waitUntilExit()
        } catch {
            lock.withLock { currentProcess = nil }
            onLine("Error launching \(executable): \(error.localizedDescription)")
            return (false, 1)
        }

        pipe.fileHandleForReading.readabilityHandler = nil
        let tail = pipe.fileHandleForReading.readDataToEndOfFile()
        if !tail.isEmpty { lineBuffer.append(tail, onLine: onLine) }
        lineBuffer.flush(onLine: onLine)

        lock.withLock { currentProcess = nil }
        return (proc.terminationStatus == 0, proc.terminationStatus)
    }
}
