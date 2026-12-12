import Foundation

/// How a built app compares with the checkout the GUI builds from, by the stamps the packer writes into it
/// (`DMCommit`: `git rev-parse --short=12 HEAD`, `+dirty` with uncommitted changes; `DMChain`: the shader chain).
public enum AppFreshness: Equatable, Sendable {
    /// Built from the checkout's commit, with its shader chain.
    case current
    /// Built with another shader chain: the checkout's tools now translate the game's shaders differently, and only a
    /// rebuild gives the app the new translation.
    case shadersStale(app: String, checkout: String)
    /// Built from an ancestor of the checkout's commit: the host and tools have moved on by `commits` commits.
    case behind(commits: Int)
    /// Built from another commit than a bundled (non-git) app payload, with the same shader chain.
    case differentCommit(app: String, current: String)
    /// Built from a commit that is not in the checkout's history (another branch, a rebased one, or another clone).
    case notInHistory(commit: String)
    /// Nothing to compare: the app has no stamps, or the checkout could not be read.
    case unknown

    /// Worth a rebuild for certain: the shaders differ.
    public var needsRebuild: Bool {
        if case .shadersStale = self { return true }
        return false
    }

    /// Outdated compared to the checkout (stale shaders or behind the current commit).
    public var isOutdated: Bool {
        switch self {
        case .shadersStale, .behind, .differentCommit: return true
        case .current, .notInHistory, .unknown: return false
        }
    }

    public var summary: String {
        switch self {
        case .current:
            return "Up to date with the checkout"
        case .shadersStale(let app, let checkout):
            return "Shaders out of date (built with chain \(app), the checkout has \(checkout)): rebuild"
        case .behind(let n):
            return "Built \(n) commit\(n == 1 ? "" : "s") behind the checkout"
        case .differentCommit(let app, let current):
            return "Built from \(app) (bundled version is \(current)): rebuild to update"
        case .notInHistory(let commit):
            return "Built from \(commit), which is not in the checkout's current branch: switch to that branch before rebuilding"
        case .unknown:
            return "No build stamps to compare"
        }
    }
}

/// The checkout's side of the comparison: its shader chain and HEAD, read once per refresh.
public struct CheckoutState: Equatable, Sendable {
    public let chain: String?
    public let head: String?
    public let hasGitHistory: Bool

    public init(chain: String?, head: String?, hasGitHistory: Bool = true) {
        self.chain = chain
        self.head = head
        self.hasGitHistory = hasGitHistory
    }

    /// Runs git in a checkout: (exit status, standard output), or nil when git cannot be started.
    public typealias Git = @Sendable (_ args: [String]) -> (status: Int32, output: String)?

    public static func read(repoRoot: URL, git: Git) -> CheckoutState {
        let header = repoRoot.appendingPathComponent("dm/gfx/nvn/dmsh_chain.h")
        let text = (try? String(contentsOf: header, encoding: .utf8)) ?? ""
        let chain = text.range(of: #"DMSH_CHAIN\s+"([0-9a-f]+)""#, options: .regularExpression).map { match -> String in
            let quoted = text[match].split(separator: "\"")
            return quoted.count > 1 ? String(quoted[1]) : ""
        }.flatMap { $0.isEmpty ? nil : $0 }
        let gitHead = git(["rev-parse", "--short=12", "HEAD"]).flatMap { result -> String? in
            guard result.status == 0 else { return nil }
            let value = result.output.trimmingCharacters(in: .whitespacesAndNewlines)
            return value.isEmpty ? nil : value
        }
        if let gitHead {
            return CheckoutState(chain: chain, head: gitHead, hasGitHistory: true)
        }
        if let stamped = RepoLocator.bundledCommit(at: repoRoot) {
            return CheckoutState(chain: chain, head: stamped, hasGitHistory: false)
        }
        return CheckoutState(chain: chain, head: nil)
    }

    /// `/usr/bin/git -C <repo>`, with no terminal and git's own messages discarded.
    public static func systemGit(repoRoot: URL) -> Git {
        let repo = repoRoot.path
        return { args in
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/git")
            proc.arguments = ["-C", repo] + args
            let out = Pipe()
            proc.standardOutput = out
            proc.standardError = FileHandle.nullDevice
            proc.standardInput = FileHandle.nullDevice
            do { try proc.run() } catch { return nil }
            let data = out.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            return (proc.terminationStatus, String(decoding: data, as: UTF8.self))
        }
    }

    /// How an app stamped with `appChain` and `appCommit` compares with this checkout. The commit is compared without its
    /// `+dirty` mark (uncommitted changes cannot be compared). An app from a commit outside the checkout's history (another
    /// branch) is reported as such whatever its chain: its shaders may be newer than the checkout's, and a rebuild from here
    /// would take it back. Otherwise a different chain means stale shaders, then the commit says how far behind it is.
    public func freshness(appChain: String?, appCommit: String?, git: Git) -> AppFreshness {
        if !hasGitHistory {
            if let appChain, let chain, appChain != chain {
                return .shadersStale(app: appChain, checkout: chain)
            }
            if let head, let raw = appCommit?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty {
                let cleanHead = stripDirty(head)
                let cleanApp = stripDirty(raw)
                if cleanHead.hasPrefix(cleanApp) || cleanApp.hasPrefix(cleanHead) { return .current }
                return .differentCommit(app: cleanApp, current: cleanHead)
            }
            return (appChain != nil && chain != nil) ? .current : .unknown
        }
        let relation = commitRelation(appCommit, git: git)
        if let relation, case .notInHistory = relation { return relation }
        if let appChain, let chain, appChain != chain {
            return .shadersStale(app: appChain, checkout: chain)
        }
        guard let relation else { return (appChain != nil && chain != nil) ? .current : .unknown }   // the same chain, no commit to compare
        return relation
    }

    private func stripDirty(_ commit: String) -> String {
        commit.hasSuffix("+dirty") ? String(commit.dropLast("+dirty".count)) : commit
    }

    /// The app's commit against HEAD: .current, .behind, .notInHistory, .unknown when git fails, or nil when there is no
    /// commit to compare (the app has no stamp, or the checkout no HEAD).
    private func commitRelation(_ appCommit: String?, git: Git) -> AppFreshness? {
        guard let head, let raw = appCommit?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        let cleanHead = stripDirty(head)
        let commit = stripDirty(raw)
        if cleanHead.hasPrefix(commit) || commit.hasPrefix(cleanHead) { return .current }
        guard let ancestor = git(["merge-base", "--is-ancestor", commit, "HEAD"]) else { return .unknown }
        guard ancestor.status == 0 else { return .notInHistory(commit: commit) }
        guard let count = git(["rev-list", "--count", "\(commit)..HEAD"]), count.status == 0,
              let n = Int(count.output.trimmingCharacters(in: .whitespacesAndNewlines)) else { return .unknown }
        return n == 0 ? .current : .behind(commits: n)
    }
}
