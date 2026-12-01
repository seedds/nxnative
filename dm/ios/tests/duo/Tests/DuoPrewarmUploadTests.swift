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
}
