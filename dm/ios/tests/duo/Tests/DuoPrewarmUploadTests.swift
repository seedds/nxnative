import CryptoKit
import XCTest
@testable import DuoHarness

final class DuoPrewarmUploadTests: XCTestCase {
    func testSnapshotOnlyIncludesCompletePipelineRows() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: file) }
        let shader = "S\t0123456789abcdef_b\t0\n"
        let render = "R\t" + String(repeating: "0", count: 1024) + "\n"
        try Data((shader + render + "R\t12").utf8).write(to: file)
        XCTAssertEqual(PrewarmUpload.snapshot(file), Data((shader + render).utf8))

        try Data((shader + "Unexpected content\n").utf8).write(to: file)
        XCTAssertNil(PrewarmUpload.snapshot(file))
    }

    private func renderHex(vs: String, vsStage: UInt8 = 0, fs: String = "", fsStage: UInt8 = 1) -> String {
        var bytes = [UInt8](repeating: 0, count: 512)
        for (i, b) in vs.utf8.enumerated() where i < 24 { bytes[i] = b }
        for (i, b) in fs.utf8.enumerated() where i < 24 { bytes[24 + i] = b }
        bytes[48] = vsStage
        bytes[49] = fs.isEmpty ? 0 : fsStage
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    func testSnapshotFiltersAgainstShaderMap() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let map = dir.appendingPathComponent("shader_map.tsv")
        let mapText = """
        # shader map
        package\tindex\tstage\tkey
        s.bin\t0\tvertex\t0000000000000001
        s.bin\t1\tpixel\t0000000000000002
        s.bin\t2\tcompute\t0000000000000003
        s.bin\t3\tgeometry\t0000000000000004
        s.bin\t4\ttask\t0000000000000005
        s.bin\t5\tmesh\t0000000000000006
        """
        try Data(mapText.utf8).write(to: map)

        let goodR = "R\t" + renderHex(vs: "0000000000000001_b", fs: "0000000000000002_b") + "\n"
        let goodBgv = "R\t" + renderHex(vs: "0000000000000004_bgv", fs: "0000000000000002_b") + "\n"
        let goodC = "C\t0000000000000003_b\n"
        let goodG = "G\t0000000000000001\t0000000000000004\n"
        let goodM = "M\t0000000000000005_b\t" + renderHex(vs: "0000000000000006_b", vsStage: 4, fs: "0000000000000002_b") + "\n"
        let legacyS = "S\t0000000000000001_b\t0\n"
        let foreignC = "C\tffffffffffffffff_b\n"
        let wrongStageC = "C\t0000000000000001_b\n"
        let foreignR = "R\t" + renderHex(vs: "ffffffffffffffff_b", fs: "0000000000000002_b") + "\n"

        let file = dir.appendingPathComponent("pso_user.tsv")
        let mixed = legacyS + goodR + foreignC + goodBgv + wrongStageC + goodC + goodG + foreignR + goodM
        try Data(mixed.utf8).write(to: file)
        XCTAssertEqual(
            PrewarmUpload.snapshot(file, shaderMap: map),
            Data((PrewarmUpload.filteredHeader + "\n" + goodR + goodBgv + goodC + goodG + goodM).utf8)
        )

        try Data((foreignC + foreignR + legacyS).utf8).write(to: file)
        XCTAssertNil(PrewarmUpload.snapshot(file, shaderMap: map))
    }

    private func sha256Hex(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    private func makeFixture() throws -> (dir: URL, file: URL, map: URL, goodC: String, legacyS: String) {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let map = dir.appendingPathComponent("shader_map.tsv")
        let mapText = """
        # shader map
        package\tindex\tstage\tkey
        s.bin\t0\tcompute\t0000000000000003
        """
        try Data(mapText.utf8).write(to: map)
        let goodC = "C\t0000000000000003_b\n"
        let legacyS = "S\t0000000000000003_b\t0\n"
        let file = dir.appendingPathComponent("pso_user.tsv")
        try Data(goodC.utf8).write(to: file)
        return (dir, file, map, goodC, legacyS)
    }

    func testReceiptSkipsRepeatedFilteringAndScopesByDestination() throws {
        let fix = try makeFixture()
        defer { try? FileManager.default.removeItem(at: fix.dir) }
        let suite = "nxnative.test.prewarm.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }

        var filterCalls = 0
        var uploadedURLs: [URL] = []
        let filter: (Data, Data) -> Data? = { raw, map in
            filterCalls += 1
            return PrewarmUpload.snapshot(captureData: raw, shaderMapData: map)
        }
        let okTransport: PrewarmUpload.UploadTransport = { request, data, done in
            uploadedURLs.append(request.url!)
            let resp = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)
            let body = Data("{\"sha256\":\"\(self.sha256Hex(data))\"}".utf8)
            done(body, resp, nil)
        }

        let v1 = URL(string: "https://script.google.com/macros/s/inboxA/exec?title=0100000000000001&version=1.0")!
        let v2 = URL(string: "https://script.google.com/macros/s/inboxA/exec?title=0100000000000001&version=1.1")!
        let otherTitle = URL(string: "https://script.google.com/macros/s/inboxA/exec?title=0100000000000002&version=1.1")!
        let otherEndpoint = URL(string: "https://script.google.com/macros/s/inboxB/exec?title=0100000000000002&version=1.1")!

        // Initial upload filters once, uploads once, and stores a scoped receipt.
        PrewarmUpload.send(file: fix.file, to: v1, shaderMap: fix.map, defaults: defaults, isEnabled: { true }, filter: filter, transport: okTransport)
        XCTAssertEqual(filterCalls, 1)
        XCTAssertEqual(uploadedURLs, [v1])
        XCTAssertEqual(PrewarmUpload.loadReceipt(from: defaults)?.destination, v1.absoluteString)

        // Unchanged inputs + same destination skip both filtering and upload.
        PrewarmUpload.send(file: fix.file, to: v1, shaderMap: fix.map, defaults: defaults, isEnabled: { true }, filter: filter, transport: okTransport)
        XCTAssertEqual(filterCalls, 1)
        XCTAssertEqual(uploadedURLs, [v1])

        // Version, title, and endpoint changes must each miss the receipt and upload.
        for dest in [v2, otherTitle, otherEndpoint] {
            let beforeFilter = filterCalls
            let beforeUpload = uploadedURLs.count
            PrewarmUpload.send(file: fix.file, to: dest, shaderMap: fix.map, defaults: defaults, isEnabled: { true }, filter: filter, transport: okTransport)
            XCTAssertEqual(filterCalls, beforeFilter + 1)
            XCTAssertEqual(uploadedURLs.count, beforeUpload + 1)
            XCTAssertEqual(uploadedURLs.last, dest)
        }
    }

    func testLegacyBareDigestMissesAndDuplicatePayloadSkipsReupload() throws {
        let fix = try makeFixture()
        defer { try? FileManager.default.removeItem(at: fix.dir) }
        let suite = "nxnative.test.prewarm.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }

        let dest = URL(string: "https://script.google.com/macros/s/inboxA/exec?title=0100000000000001&version=1.0")!
        let expectedPayload = try XCTUnwrap(PrewarmUpload.snapshot(fix.file, shaderMap: fix.map))
        // Seed legacy bare hex string receipt: must miss and upload once.
        defaults.set(sha256Hex(expectedPayload), forKey: "prewarm.uploadedDigest")

        var filterCalls = 0
        var uploadCalls = 0
        let filter: (Data, Data) -> Data? = { raw, map in
            filterCalls += 1
            return PrewarmUpload.snapshot(captureData: raw, shaderMapData: map)
        }
        let okTransport: PrewarmUpload.UploadTransport = { request, data, done in
            uploadCalls += 1
            let resp = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)
            let body = Data("{\"sha256\":\"\(self.sha256Hex(data))\"}".utf8)
            done(body, resp, nil)
        }

        PrewarmUpload.send(file: fix.file, to: dest, shaderMap: fix.map, defaults: defaults, isEnabled: { true }, filter: filter, transport: okTransport)
        XCTAssertEqual(filterCalls, 1)
        XCTAssertEqual(uploadCalls, 1)

        // Append a legacy S row that filters out to the exact same payloadSHA: filters once, skips re-upload,
        // and updates stored captureSHA so the subsequent call skips filtering too.
        try Data((fix.goodC + fix.legacyS).utf8).write(to: fix.file)
        PrewarmUpload.send(file: fix.file, to: dest, shaderMap: fix.map, defaults: defaults, isEnabled: { true }, filter: filter, transport: okTransport)
        XCTAssertEqual(filterCalls, 2)
        XCTAssertEqual(uploadCalls, 1)

        PrewarmUpload.send(file: fix.file, to: dest, shaderMap: fix.map, defaults: defaults, isEnabled: { true }, filter: filter, transport: okTransport)
        XCTAssertEqual(filterCalls, 2)
        XCTAssertEqual(uploadCalls, 1)
    }

    func testFailedUploadAndEmptySnapshotDoNotAcknowledge() throws {
        let fix = try makeFixture()
        defer { try? FileManager.default.removeItem(at: fix.dir) }
        let suite = "nxnative.test.prewarm.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }

        let dest = URL(string: "https://script.google.com/macros/s/inboxA/exec?title=0100000000000001&version=1.0")!
        var uploadCalls = 0
        let badTransport: PrewarmUpload.UploadTransport = { request, _, done in
            uploadCalls += 1
            let resp = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)
            done(Data("{\"sha256\":\"wrong\"}".utf8), resp, nil)
        }
        PrewarmUpload.send(file: fix.file, to: dest, shaderMap: fix.map, defaults: defaults, isEnabled: { true }, transport: badTransport)
        XCTAssertEqual(uploadCalls, 1)
        XCTAssertNil(PrewarmUpload.loadReceipt(from: defaults))

        // Capture with only dropped rows must never upload or write a receipt.
        try Data(fix.legacyS.utf8).write(to: fix.file)
        PrewarmUpload.send(file: fix.file, to: dest, shaderMap: fix.map, defaults: defaults, isEnabled: { true }, transport: badTransport)
        XCTAssertEqual(uploadCalls, 1)
        XCTAssertNil(PrewarmUpload.loadReceipt(from: defaults))
    }

    func testSnapshotEnforcesMaxBytesAfterPrependingHeader() throws {
        let fix = try makeFixture()
        defer { try? FileManager.default.removeItem(at: fix.dir) }
        let rawCapture = try Data(contentsOf: fix.file)
        let rawMap = try Data(contentsOf: fix.map)
        let full = try XCTUnwrap(PrewarmUpload.snapshot(captureData: rawCapture, shaderMapData: rawMap))
        XCTAssertGreaterThan(full.count, rawCapture.count)
        XCTAssertNil(PrewarmUpload.snapshot(captureData: rawCapture, shaderMapData: rawMap, maxBytes: full.count - 1))
        XCTAssertEqual(PrewarmUpload.snapshot(captureData: rawCapture, shaderMapData: rawMap, maxBytes: full.count), full)
    }
}
