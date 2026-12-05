// The Mac launcher's Mods section (dm/mac/LauncherMods.swift), run by test_launcher_storage.py with the storage check: which folders are mods, mod.json, the overlay order,
// the saved choice launcher.DM_MODS, and what DM_MODS, DM_ROMFS_OVERLAY and DM_SAVED_CHOICES=0 change at launch. Returns the number of failed checks.
import Foundation

func checkLauncherMods(defaults d: UserDefaults) -> Int {
    var failed = 0
    func expect(_ c: Bool, _ what: String) { print((c ? "PASS " : "FAIL ") + "mods: " + what); if !c { failed += 1 } }
    let fm = FileManager.default
    let dir = NSTemporaryDirectory() + "nxnative-mods-" + UUID().uuidString
    defer { try? fm.removeItem(atPath: dir) }
    func mkdir(_ p: String) { try! fm.createDirectory(atPath: dir + "/" + p, withIntermediateDirectories: true) }
    func write(_ p: String, _ s: String) { try! s.write(toFile: dir + "/" + p, atomically: true, encoding: .utf8) }
    expect(Mods.scan(dir).isEmpty, "no mods folder lists no mods")
    mkdir("")
    expect(Mods.scan(dir).isEmpty, "an empty mods folder lists no mods")
    mkdir("b-plain/romfs")
    mkdir("a-merged/romfs"); write("a-merged/mod.json", #"{"name": "Quest + Mask", "description": "Both, merged.", "priority": 5, "includes": ["Quest", "Mask"]}"#)
    mkdir("c-code/romfs"); mkdir("c-code/exefs"); write("c-code/exefs/subsdk9", "code")
    mkdir("d-ready/exefs/nxnative"); write("d-ready/exefs/subsdk9", "code"); write("d-ready/mod.json", #"{"name": 7, "priority": "high"}"#)   // code only; fields of the wrong type
    mkdir("e-nested/inner/romfs")   // unzipped one folder too deep
    mkdir("_parts/romfs"); mkdir(".hidden/romfs"); write("notes.txt", "a file")
    mkdir("f:colon/romfs")
    let mods = Mods.scan(dir)
    expect(mods.map(\.folder) == ["a-merged", "b-plain", "c-code", "d-ready", "e-nested", "f:colon"], "folders are listed by priority, then name; '.', '_' and files are not mods")
    let merged = mods[0]
    expect(merged.name == "Quest + Mask" && merged.description == "Both, merged." && merged.includes == ["Quest", "Mask"] && merged.priority == 5, "mod.json gives the name, description, includes and priority")
    expect(mods[1].name == "b-plain" && mods[1].description == nil && mods[1].priority == 0, "without mod.json the folder's name shows")
    expect(mods[3].name == "d-ready" && mods[3].priority == 0 && mods[3].usable, "a field of the wrong type is left out, and a code-only mod can be ticked")
    expect(mods[2].code && !mods[2].codeReady && mods[3].code && mods[3].codeReady, "code is noticed, and whether it was prepared")
    expect(!mods[4].usable && !mods[5].usable && mods[0].usable && mods[1].usable, "a folder without romfs or with a colon cannot be ticked")
    expect(Mods.names("b:a::") == ["b", "a"] && Mods.names(nil).isEmpty, "a saved choice is folder names separated by ':'")
    expect(Mods.overlay(["b-plain", "a-merged", "e-nested", "gone"], in: mods) == "\(dir)/a-merged/romfs:\(dir)/b-plain/romfs", "the overlay takes the ticked usable mods in priority order")
    expect(Mods.overlay(["d-ready"], in: mods) == "\(dir)/d-ready/romfs", "a code-only mod passes its romfs path, for the host to find exefs beside it")

    for k in ["DM_MODS", "DM_ROMFS_OVERLAY", "DM_SAVED_CHOICES"] { unsetenv(k) }
    d.removeObject(forKey: Mods.prefKey)
    expect(Mods.apply(defaults: d, dir: dir) == nil && getenv("DM_ROMFS_OVERLAY") == nil, "no mods ticked leaves DM_ROMFS_OVERLAY unset")
    Mods.save(["b-plain", "a-merged"], in: mods, defaults: d)
    expect(d.string(forKey: Mods.prefKey) == "a-merged:b-plain", "the ticked mods are saved as launcher.DM_MODS in overlay order")
    expect(Mods.apply(defaults: d, dir: dir) == "\(dir)/a-merged/romfs:\(dir)/b-plain/romfs" && String(cString: getenv("DM_ROMFS_OVERLAY")) == "\(dir)/a-merged/romfs:\(dir)/b-plain/romfs", "Play puts them into DM_ROMFS_OVERLAY")
    unsetenv("DM_ROMFS_OVERLAY")
    d.set(3, forKey: Mods.prefKey)
    expect(Mods.apply(defaults: d, dir: dir) == nil, "a saved value that is not a string is ignored")
    Mods.save(["b-plain"], in: mods, defaults: d)
    setenv("DM_SAVED_CHOICES", "0", 1)
    expect(Mods.apply(defaults: d, dir: dir) == nil && getenv("DM_ROMFS_OVERLAY") == nil, "DM_SAVED_CHOICES=0 starts without mods")
    setenv("DM_MODS", "c-code", 1)
    expect(Mods.fixedBy() == "DM_MODS" && Mods.apply(defaults: d, dir: dir) == "\(dir)/c-code/romfs", "DM_MODS picks the mods instead of the saved choice")
    setenv("DM_ROMFS_OVERLAY", "/elsewhere", 1)
    expect(Mods.fixedBy() == "DM_ROMFS_OVERLAY" && Mods.apply(defaults: d, dir: dir) == nil && String(cString: getenv("DM_ROMFS_OVERLAY")) == "/elsewhere", "a DM_ROMFS_OVERLAY set before the launcher wins")
    Mods.save([], in: mods, defaults: d)
    expect(d.object(forKey: Mods.prefKey) == nil, "no mods ticked removes the saved choice")
    for k in ["DM_MODS", "DM_ROMFS_OVERLAY", "DM_SAVED_CHOICES"] { unsetenv(k) }
    return failed
}
