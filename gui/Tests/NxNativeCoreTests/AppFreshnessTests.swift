import Foundation
import XCTest
@testable import NxNativeCore

final class AppFreshnessTests: XCTestCase {
    /// A git that knows one history: `old` is 3 commits behind HEAD; anything else is on another branch.
    private let git: CheckoutState.Git = { args in
        switch args {
        case ["rev-parse", "--short=12", "HEAD"]: return (0, "aaaaaaaaaaaa\n")
        case ["merge-base", "--is-ancestor", "bbbbbbbbbbbb", "HEAD"]: return (0, "")
        case ["rev-list", "--count", "bbbbbbbbbbbb..HEAD"]: return (0, "3\n")
        case let a where a.first == "merge-base": return (1, "")
        default: return (128, "")
        }
    }

    private let checkout = CheckoutState(chain: "f0ec029c3651", head: "aaaaaaaaaaaa")

    func testTheShaderChainDecidesFirst() {
        let f = checkout.freshness(appChain: "2efd6f579f3e", appCommit: "aaaaaaaaaaaa", git: git)
        XCTAssertEqual(f, .shadersStale(app: "2efd6f579f3e", checkout: "f0ec029c3651"))
        XCTAssertTrue(f.needsRebuild)
        // from an older commit too
        XCTAssertEqual(checkout.freshness(appChain: "2efd6f579f3e", appCommit: "bbbbbbbbbbbb", git: git),
                       .shadersStale(app: "2efd6f579f3e", checkout: "f0ec029c3651"))
    }

    func testAnAppFromAnotherBranchIsNotCalledStale() {
        // built on a branch with a newer chain than the checkout's: rebuilding here would go back
        let f = checkout.freshness(appChain: "1234567890ab", appCommit: "cccccccccccc+dirty", git: git)
        XCTAssertEqual(f, .notInHistory(commit: "cccccccccccc"))
        XCTAssertFalse(f.needsRebuild)
    }

    func testCommitsAreComparedWithoutTheDirtyMark() {
        XCTAssertEqual(checkout.freshness(appChain: "f0ec029c3651", appCommit: "aaaaaaaaaaaa+dirty", git: git), .current)
        XCTAssertEqual(checkout.freshness(appChain: "f0ec029c3651", appCommit: "bbbbbbbbbbbb+dirty", git: git), .behind(commits: 3))
        XCTAssertEqual(checkout.freshness(appChain: "f0ec029c3651", appCommit: "cccccccccccc", git: git), .notInHistory(commit: "cccccccccccc"))
        XCTAssertFalse(AppFreshness.behind(commits: 3).needsRebuild)
    }

    func testMissingStampsOrCheckout() {
        XCTAssertEqual(checkout.freshness(appChain: nil, appCommit: nil, git: git), .unknown)
        XCTAssertEqual(checkout.freshness(appChain: "f0ec029c3651", appCommit: nil, git: git), .current)
        let noGit = CheckoutState(chain: "f0ec029c3651", head: nil)
        XCTAssertEqual(noGit.freshness(appChain: "f0ec029c3651", appCommit: "bbbbbbbbbbbb", git: { _ in nil }), .current)
        XCTAssertEqual(checkout.freshness(appChain: "f0ec029c3651", appCommit: "bbbbbbbbbbbb", git: { _ in nil }), .unknown)
    }

    func testReadingTheCheckout() throws {
        let repo = FileManager.default.temporaryDirectory.appendingPathComponent("nxgui-chain-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: repo) }
        let nvn = repo.appendingPathComponent("dm/gfx/nvn")
        try FileManager.default.createDirectory(at: nvn, withIntermediateDirectories: true)
        try "#pragma once\n#define DMSH_CHAIN \"f0ec029c3651\"\n".write(to: nvn.appendingPathComponent("dmsh_chain.h"), atomically: true, encoding: .utf8)
        XCTAssertEqual(CheckoutState.read(repoRoot: repo, git: git), CheckoutState(chain: "f0ec029c3651", head: "aaaaaaaaaaaa"))
        XCTAssertEqual(CheckoutState.read(repoRoot: repo.appendingPathComponent("missing"), git: { _ in nil }), CheckoutState(chain: nil, head: nil))
    }

    func testBundledRepoWithoutGitHistory() throws {
        let repo = FileManager.default.temporaryDirectory.appendingPathComponent("nxgui-bundled-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: repo) }
        let nvn = repo.appendingPathComponent("dm/gfx/nvn")
        try FileManager.default.createDirectory(at: nvn, withIntermediateDirectories: true)
        try "#pragma once\n#define DMSH_CHAIN \"f0ec029c3651\"\n".write(to: nvn.appendingPathComponent("dmsh_chain.h"), atomically: true, encoding: .utf8)
        try "aaaaaaaaaaaa\n".write(to: repo.appendingPathComponent(".nxnative-commit"), atomically: true, encoding: .utf8)

        let noGit: CheckoutState.Git = { _ in (128, "") }
        let state = CheckoutState.read(repoRoot: repo, git: noGit)
        XCTAssertEqual(state, CheckoutState(chain: "f0ec029c3651", head: "aaaaaaaaaaaa", hasGitHistory: false))
        XCTAssertEqual(state.freshness(appChain: "f0ec029c3651", appCommit: "aaaaaaaaaaaa+dirty", git: noGit), .current)
        XCTAssertEqual(state.freshness(appChain: "f0ec029c3651", appCommit: "bbbbbbbbbbbb", git: noGit),
                       .differentCommit(app: "bbbbbbbbbbbb", current: "aaaaaaaaaaaa"))
        XCTAssertEqual(state.freshness(appChain: "2efd6f579f3e", appCommit: "bbbbbbbbbbbb", git: noGit),
                       .shadersStale(app: "2efd6f579f3e", checkout: "f0ec029c3651"))
    }

    func testIsOutdatedMatchesRebuildableStates() {
        XCTAssertTrue(AppFreshness.shadersStale(app: "a", checkout: "b").isOutdated)
        XCTAssertTrue(AppFreshness.behind(commits: 1).isOutdated)
        XCTAssertTrue(AppFreshness.differentCommit(app: "a", current: "b").isOutdated)
        XCTAssertFalse(AppFreshness.current.isOutdated)
        XCTAssertFalse(AppFreshness.notInHistory(commit: "a").isOutdated)
        XCTAssertFalse(AppFreshness.unknown.isOutdated)
    }
}
