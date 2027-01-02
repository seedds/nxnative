// The launcher's storage (LauncherSettings.swift LauncherModel), run by test_launcher_storage.py on macOS: only choices that differ from the game's default are
// stored, Reset to tested defaults followed by Play forgets the choices, an env file's values are kept. Arguments: the iOS and the Mac launcher.json of Breath of the Wild (settings.py, GFXAPI=nvn), and a temporary folder;
// or --cloud-saves, the Mac launcher.json and the folder (launcher_layout_check.swift checkCloudSavesDuringPlay)
import CryptoKit
import Foundation
import zlib

private final class StubManifestProtocol: URLProtocol {
    static var handler: ((URLRequest) -> (Int, [String: String], Data))?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let (status, headers, body) = Self.handler?(request) ?? (500, [:], Data())
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: headers)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

private func gzipTest(_ text: String) -> Data {
    let src = Data(text.utf8)
    var zs = z_stream()
    precondition(deflateInit2_(&zs, Z_DEFAULT_COMPRESSION, Z_DEFLATED, 15 + 16, 8, Z_DEFAULT_STRATEGY, ZLIB_VERSION, Int32(MemoryLayout<z_stream>.size)) == Z_OK)
    defer { deflateEnd(&zs) }
    var out = Data()
    var chunk = [UInt8](repeating: 0, count: 4096)
    src.withUnsafeBytes { raw in
        zs.next_in = raw.bindMemory(to: Bytef.self).baseAddress.map { UnsafeMutablePointer(mutating: $0) }
        zs.avail_in = uInt(raw.count)
        while true {
            let rc: Int32 = chunk.withUnsafeMutableBytes { dst in
                zs.next_out = dst.bindMemory(to: Bytef.self).baseAddress
                zs.avail_out = uInt(dst.count)
                return deflate(&zs, Z_FINISH)
            }
            let have = chunk.count - Int(zs.avail_out)
            if have > 0 { out.append(contentsOf: chunk[0..<have]) }
            if rc == Z_STREAM_END { break }
            precondition(rc == Z_OK)
        }
    }
    return out
}
@main struct Check {
    static func main() {
        if CommandLine.arguments[1] == "--cloud-saves" {   // a run of its own: this one makes real cloud save checks
            let mac = try! JSONDecoder().decode(SettingsFile.self, from: Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[2])))
            let failed = checkCloudSavesDuringPlay(mac.settings, scratch: URL(fileURLWithPath: CommandLine.arguments[3], isDirectory: true))
            print("launcher cloud saves: \(failed) failed")
            exit(failed == 0 ? 0 : 1)
        }
        var failed = 0
        func expect(_ c: Bool, _ what: String) { print((c ? "PASS " : "FAIL ") + what); if !c { failed += 1 } }
        let file = try! JSONDecoder().decode(SettingsFile.self, from: Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[1])))
        // The caller's temporary folder holds all this check writes, the defaults too: under a plain suite name they would stay in ~/Library/Preferences
        let scratch = URL(fileURLWithPath: CommandLine.arguments[3], isDirectory: true)
        let d = UserDefaults(suiteName: scratch.appendingPathComponent("launcher-test").path)!
        d.set("1", forKey: "launcher.DM_PRESENT_SNAP")   // stored by the old launcher, equal to the default
        d.set("30", forKey: "launcher.DM_FPS_TARGET")    // a changed game setting
        d.set("0", forKey: "launcher.DM_PSO_MTL4")       // a changed performance setting
        d.set("1", forKey: "launcher.DM_FPS_HOLD")       // a value the toggle does not take (on / off): the default
        setenv("DM_ENV_FILE_KEYS", "DM_METAL_HUD", 1); setenv("DM_METAL_HUD", "1", 1)   // set by Documents/env.txt
        let m = LauncherModel(file.settings, defaults: d)
        let scale = file.settings.first { $0.env == "DM_RENDER_SCALE" }!
        expect(["nan", "inf", "-inf", "0.49", "1.01", "invalid", "0x1p-1", "0X1", " 0.75"].allSatisfy { !scale.accepts($0) } && scale.accepts("0.5") && scale.accepts("1.00"), "saved ranges reject nonfinite, out-of-range, hex and padded values, as launcher.c does")
        d.set("nan", forKey: "launcher.DM_RENDER_SCALE")
        expect(LauncherModel(file.settings, defaults: d).values["DM_RENDER_SCALE"] == scale.def, "an invalid saved range loads the default")
        expect(m.values["DM_FPS_TARGET"] == "30" && m.values["DM_PSO_MTL4"] == "0" && m.values["DM_FPS_HOLD"] == "on" && m.values["DM_METAL_HUD"] == "1", "stored choices and the env file are read")
        expect(m.changed, "Reset is offered with changed settings")
        m.values["DM_RENDER_SCALE"] = "1.00"   // the slider's format of the default
        m.apply()
        expect(d.string(forKey: "launcher.DM_PRESENT_SNAP") == nil, "a value equal to the default is not stored (and an old one is dropped)")
        expect(d.string(forKey: "launcher.DM_RENDER_SCALE") == nil && d.string(forKey: "launcher.DM_OPMODE") == nil && d.string(forKey: "launcher.DM_FPS_HOLD") == nil, "defaults are not stored")
        expect(d.string(forKey: "launcher.DM_FPS_TARGET") == "30" && d.string(forKey: "launcher.DM_PSO_MTL4") == "0", "changed choices are stored")
        expect(d.string(forKey: "launcher.DM_METAL_HUD") == nil && String(cString: getenv("DM_METAL_HUD")) == "1", "the env file's value is kept and not stored")
        expect(String(cString: getenv("DM_PSO_MTL4")) == "0" && String(cString: getenv("DM_PRESENT_SNAP")) == "1" && String(cString: getenv("DM_FPS_HOLD")) == "on", "the environment gets every value")
        m.reset()
        expect(m.values["DM_PSO_MTL4"] == "1" && m.values["DM_FPS_TARGET"] == file.settings.first { $0.env == "DM_FPS_TARGET" }!.def, "Reset shows the defaults")
        expect(d.string(forKey: "launcher.DM_PSO_MTL4") == "0" && d.string(forKey: "launcher.DM_FPS_TARGET") == "30", "Reset alone forgets nothing: Quit after it keeps the choices")
        expect(m.values["DM_METAL_HUD"] == "1" && !m.changed, "Reset leaves the env file's value; nothing left to reset")
        m.apply()
        expect(d.string(forKey: "launcher.DM_PSO_MTL4") == nil && d.string(forKey: "launcher.DM_FPS_TARGET") == nil, "Play after Reset forgets the choices")
        d.set(30, forKey: "launcher.DM_FPS_TARGET"); d.set(false, forKey: "launcher.DM_RUMBLE")   // a number and a boolean, as defaults write -int / -bool stores them
        let typed = LauncherModel(file.settings, defaults: d)
        expect(typed.values["DM_FPS_TARGET"] == file.settings.first { $0.env == "DM_FPS_TARGET" }!.def && typed.values["DM_RUMBLE"] == "1", "a saved value that is not a string is ignored, as launcher.c ignores it")
        d.removeObject(forKey: "launcher.DM_FPS_TARGET"); d.removeObject(forKey: "launcher.DM_RUMBLE")
        // Sub-settings: a row with "needs" is drawn only while the setting it names has that value
        m.values["DM_RUMBLE"] = "1"
        expect(m.rows(in: "Controls").contains { $0.env == "DM_RUMBLE_GAIN" }, "a sub-setting is drawn while its setting is on")
        m.values["DM_RUMBLE"] = "0"
        expect(!m.rows(in: "Controls").contains { $0.env == "DM_RUMBLE_GAIN" }, "a sub-setting is hidden while its setting is off")
        expect(m.rows(in: "Controls").contains { $0.env == "DM_RUMBLE" }, "the setting it depends on stays drawn")
        m.values["DM_RUMBLE"] = "1"
        let viewportPicks = ["DM_VIEWPORT_CUSTOM": "1", "DM_VIEWPORT_SCALE": "0.60", "DM_VIEWPORT_X": "-1.00", "DM_VIEWPORT_Y": "0.50"]
        for (key, value) in viewportPicks {
            m.choose(file.settings.first { $0.env == key }!, value)
        }
        let reopened = LauncherModel(file.settings, defaults: d)
        for (key, value) in viewportPicks {
            expect(reopened.values[key] == value, "Custom viewport choices survive reopening")
        }
        expect(reopened.values["DM_RENDER_SCALE"] == scale.def, "Custom viewport keeps render scale independent")
        let customToggle = file.settings.first { $0.env == "DM_VIEWPORT_CUSTOM" }!
        reopened.choose(customToggle, "0")
        expect(!reopened.rows(in: "Game").contains { $0.env.hasPrefix("DM_VIEWPORT_") && $0.env != "DM_VIEWPORT_CUSTOM" }, "turning off Custom viewport hides its three ranges")
        reopened.choose(customToggle, "1")
        expect(reopened.rows(in: "Game").filter { $0.env.hasPrefix("DM_VIEWPORT_") && $0.env != "DM_VIEWPORT_CUSTOM" }.count == 3, "turning on Custom viewport restores its three ranges")
        for key in viewportPicks.keys {
            d.removeObject(forKey: "launcher." + key)
            unsetenv(key)
        }
        // DM_MENU_BUTTON choices persist normally, DM_LAUNCHER=0 applies them uniformly, and Reset to Tested Defaults clears DmMenuPosition only on Play
        d.set("{0.25, 0.75}", forKey: "DmMenuPosition")
        let movedModel = LauncherModel(file.settings, defaults: d)
        expect(movedModel.changed, "a moved menu button enables Reset to Tested Defaults")
        movedModel.values["DM_MENU_BUTTON"] = "off"
        movedModel.apply()
        expect(String(cString: getenv("DM_MENU_BUTTON")) == "off" && d.string(forKey: "launcher.DM_MENU_BUTTON") == "off" && d.string(forKey: "DmMenuPosition") == "{0.25, 0.75}", "changing Menu button does not clear its saved position")
        let resetModel = LauncherModel(file.settings, defaults: d)
        resetModel.reset()
        expect(!resetModel.changed && d.string(forKey: "DmMenuPosition") == "{0.25, 0.75}", "Reset alone keeps DmMenuPosition until Play")
        resetModel.apply()
        expect(d.object(forKey: "DmMenuPosition") == nil && d.object(forKey: "launcher.DM_MENU_BUTTON") == nil, "Play after Reset clears DmMenuPosition and Menu button choice")
        d.set("{0.25, 0.75}", forKey: "DmMenuPosition")
        setenv("DM_SAVED_CHOICES", "0", 1)
        let savedIgnored = LauncherModel(file.settings, defaults: d)
        expect(!savedIgnored.changed, "DM_SAVED_CHOICES=0 ignores DmMenuPosition")
        savedIgnored.reset(); savedIgnored.apply()
        expect(d.string(forKey: "DmMenuPosition") == "{0.25, 0.75}", "DM_SAVED_CHOICES=0 Reset then Play keeps DmMenuPosition")
        unsetenv("DM_SAVED_CHOICES"); d.removeObject(forKey: "DmMenuPosition")
        // Touch-control customization keys follow the same Reset-to-tested-defaults and DM_SAVED_CHOICES=0 contract.
        d.set(true, forKey: "DmPadSwapFace")
        d.set([0, 1, 1, 1], forKey: "DmPadShow")
        d.set(120, forKey: "DmPadScale")
        d.set(50, forKey: "DmPadOpacity")
        let padCustomModel = LauncherModel(file.settings, defaults: d)
        expect(padCustomModel.changed, "saved touch-control customizations enable Reset to Tested Defaults")
        padCustomModel.reset()
        expect(!padCustomModel.changed && d.object(forKey: "DmPadScale") as? Int == 120, "Reset alone keeps touch-control customizations until Play")
        padCustomModel.apply()
        for key in ["DmPadSwapFace", "DmPadShow", "DmPadScale", "DmPadOpacity"] {
            expect(d.object(forKey: key) == nil, "Play after Reset clears \(key)")
        }
        d.set(80, forKey: "DmPadScale")
        setenv("DM_SAVED_CHOICES", "0", 1)
        let padIgnored = LauncherModel(file.settings, defaults: d)
        expect(!padIgnored.changed, "DM_SAVED_CHOICES=0 ignores saved touch-control customizations")
        padIgnored.reset(); padIgnored.apply()
        expect(d.object(forKey: "DmPadScale") as? Int == 80, "DM_SAVED_CHOICES=0 Reset then Play keeps DmPadScale")
        unsetenv("DM_SAVED_CHOICES"); d.removeObject(forKey: "DmPadScale")
        // DM_LAUNCHER=0 skips the screen, applying saved choices and launcher.json defaults without writing UserDefaults; DM_SAVED_CHOICES=0 ignores saved choices and leaves them stored
        let fps = file.settings.first { $0.env == "DM_FPS_TARGET" }!
        let snap = file.settings.first { $0.env == "DM_PRESENT_SNAP" }!
        let mtl4 = file.settings.first { $0.env == "DM_PSO_MTL4" }!
        setenv("DM_LAUNCHER", "0", 1); unsetenv("DM_MENU_BUTTON")
        d.set("off", forKey: "launcher.DM_MENU_BUTTON")
        d.set("30", forKey: "launcher.DM_FPS_TARGET"); d.removeObject(forKey: "launcher.DM_PSO_MTL4")
        unsetenv("DM_FPS_TARGET"); unsetenv("DM_PRESENT_SNAP"); unsetenv("DM_PSO_MTL4")
        LauncherModel(file.settings, defaults: d).apply(persist: false)
        expect(String(cString: getenv("DM_FPS_TARGET")) == "30" && d.string(forKey: "launcher.DM_FPS_TARGET") == "30", "without the screen, a saved choice goes into the environment and stays saved")
        expect(String(cString: getenv("DM_MENU_BUTTON")) == "off" && d.string(forKey: "launcher.DM_MENU_BUTTON") == "off", "without the screen, a saved DM_MENU_BUTTON choice applies uniformly")
        d.set("fade", forKey: "launcher.DM_MENU_BUTTON"); unsetenv("DM_MENU_BUTTON")
        LauncherModel(file.settings, defaults: d).apply(persist: false)
        expect(String(cString: getenv("DM_MENU_BUTTON")) == "fade", "without the screen, DM_MENU_BUTTON=fade applies")
        unsetenv("DM_LAUNCHER"); unsetenv("DM_MENU_BUTTON"); d.removeObject(forKey: "launcher.DM_MENU_BUTTON")
        expect(String(cString: getenv("DM_PRESENT_SNAP")) == snap.def && String(cString: getenv("DM_PSO_MTL4")) == mtl4.def && d.string(forKey: "launcher.DM_PSO_MTL4") == nil, "without the screen, launcher.json defaults go into the environment without writing UserDefaults")
        expect(String(cString: getenv("DM_METAL_HUD")) == "1", "without the screen, fixed env-file values are kept ahead of defaults")
        let rot = try! JSONDecoder().decode(Setting.self, from: Data(#"{"env":"DM_ROTATION","kind":"choice","label":"Rotation","note":"","default":"auto","options":[["auto","Automatic"],["landscape","Landscape"]]}"#.utf8))
        unsetenv("DM_ROTATION")
        LauncherModel([rot], defaults: d).apply(persist: false)
        expect(String(cString: getenv("DM_ROTATION")) == "auto" && d.string(forKey: "launcher.DM_ROTATION") == nil, "without the screen, an auto default (DM_ROTATION) is exported so front_ios.m resolves it")
        setenv("DM_ENV_LAUNCH_KEYS", "DM_ROTATION", 1); setenv("DM_ROTATION", "landscape", 1)
        LauncherModel([rot], defaults: d).apply(persist: false)
        expect(String(cString: getenv("DM_ROTATION")) == "landscape", "without the screen, a launch override wins over the launcher.json default")
        unsetenv("DM_ROTATION"); setenv("DM_ENV_LAUNCH_KEYS", "", 1)
        setenv("DM_SAVED_CHOICES", "0", 1); unsetenv("DM_FPS_TARGET"); unsetenv("DM_PSO_MTL4")
        let plain = LauncherModel(file.settings, defaults: d)
        expect(plain.values["DM_FPS_TARGET"] == fps.def, "DM_SAVED_CHOICES=0 starts from the defaults")
        plain.apply(persist: false)
        expect(String(cString: getenv("DM_FPS_TARGET")) == fps.def && String(cString: getenv("DM_PSO_MTL4")) == mtl4.def && d.string(forKey: "launcher.DM_FPS_TARGET") == "30", "DM_SAVED_CHOICES=0 without the screen applies launcher.json defaults and leaves saved choices stored")
        plain.apply()
        expect(String(cString: getenv("DM_FPS_TARGET")) == fps.def && d.string(forKey: "launcher.DM_FPS_TARGET") == "30", "DM_SAVED_CHOICES=0: Play uses the screen's values and leaves the saved choices")
        plain.reset()
        expect(d.string(forKey: "launcher.DM_FPS_TARGET") == "30", "DM_SAVED_CHOICES=0: Reset leaves the saved choices too")
        unsetenv("DM_SAVED_CHOICES")
        // The Mac window's list (second argument): Basic first, then Advanced in the list's sections; Display mode; the render scale in pixels; values set at launch are fixed
        let mac = try! JSONDecoder().decode(SettingsFile.self, from: Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[2])))
        setenv("DM_ENV_FILE_KEYS", "", 1); unsetenv("DM_FULLSCREEN"); unsetenv("DM_OPMODE")
        let mm = LauncherModel(mac.settings, defaults: d)
        expect(mm.sections(basic: true) == ["Game", "Controls"] && mm.sections(basic: false) == ["Game", "Controls", "Performance"], "Basic and Advanced keep the list's sections")
        expect(mm.rows(in: "Game", basic: true).map(\.env) == ["DM_FPS_TARGET", "DM_RENDER_SCALE", "DM_OPMODE", "DM_LANG", "DM_FULLSCREEN"], "Basic rows in the list's order")
        expect(!file.settings.contains { $0.env == "DM_FULLSCREEN" } && mm.values["DM_FULLSCREEN"] == "0", "Display mode is the Mac's, Window by default")
        mm.values["DM_FULLSCREEN"] = "1"; mm.apply()
        expect(String(cString: getenv("DM_FULLSCREEN")) == "1" && d.string(forKey: "launcher.DM_FULLSCREEN") == "1", "Fullscreen goes into the environment and is saved")
        mm.values["DM_FULLSCREEN"] = "0"; mm.apply()
        expect(String(cString: getenv("DM_FULLSCREEN")) == "0" && d.string(forKey: "launcher.DM_FULLSCREEN") == nil, "Window is the default: set to 0, not saved")
        let macScale = mac.settings.first { $0.env == "DM_RENDER_SCALE" }!
        mm.values["DM_OPMODE"] = "1"
        expect(mm.rangeLabel(macScale, 1) == "1600 × 900 (100 %)" && mm.rangeLabel(macScale, 0.5) == "800 × 450 (50 %)", "docked size in pixels at 1.0 and 0.5")
        mm.values["DM_OPMODE"] = "0"
        expect(mm.rangeLabel(macScale, 0.75) == "960 × 540 (75 %)", "handheld size in pixels")
        let plainScale = try! JSONDecoder().decode(Setting.self, from: Data(#"{"env":"DM_X","kind":"range","label":"X","note":"","default":"1.0","min":0.5,"max":1.0,"step":0.05,"level":"expert"}"#.utf8))
        expect(mm.rangeLabel(plainScale, 0.5) == "50 %" && !plainScale.basic, "no base size: the percentage; an unknown level decodes as Advanced")
        d.set("1", forKey: "launcher.DM_OPMODE"); setenv("DM_ENV_LAUNCH_KEYS", "DM_OPMODE", 1); setenv("DM_OPMODE", "0", 1)   // a front end's launch override over a saved choice
        let launched = LauncherModel(mac.settings, defaults: d)
        expect(launched.values["DM_OPMODE"] == "0" && launched.fixed.contains("DM_OPMODE") && launched.fromLaunch.contains("DM_OPMODE"), "a variable set at launch is shown fixed, over the saved choice")
        launched.apply()
        expect(String(cString: getenv("DM_OPMODE")) == "0" && d.string(forKey: "launcher.DM_OPMODE") == "1", "Play keeps the launch value and leaves the saved choice")
        launched.reset(); launched.apply()
        expect(launched.values["DM_OPMODE"] == "0" && d.string(forKey: "launcher.DM_OPMODE") == "1", "Reset then Play keeps the saved choice of a setting fixed at launch")
        unsetenv("DM_OPMODE"); setenv("DM_ENV_LAUNCH_KEYS", "", 1); d.removeObject(forKey: "launcher.DM_OPMODE")
        // Locked range overrides through both launch environment and env-file key lists: nonfinite, overflowing, out-of-range and valid values
        expect(mm.rangeLabel(macScale, .nan) == "nan" && mm.rangeLabel(macScale, .infinity) == "inf" && mm.rangeLabel(macScale, 1e100) == String(1e100),
               "rangeLabel handles nonfinite and overflowing doubles without trapping")
        d.set("0.80", forKey: "launcher.DM_RENDER_SCALE")
        for (sourceKey, isLaunch) in [("DM_ENV_LAUNCH_KEYS", true), ("DM_ENV_FILE_KEYS", false)] {
            setenv("DM_ENV_LAUNCH_KEYS", "", 1); setenv("DM_ENV_FILE_KEYS", "", 1)
            setenv(sourceKey, "DM_RENDER_SCALE", 1)
            for raw in ["nan", "inf", "-inf", "1e100", "0.25", "2.0", "invalid", "0.75"] {
                setenv("DM_RENDER_SCALE", raw, 1)
                let lm = LauncherModel(mac.settings, defaults: d)
                lm.values["DM_OPMODE"] = "1"
                let disp = lm.rangeDisplay(macScale)
                if raw == "0.75" {
                    expect(disp == .slider(value: 0.75, bounds: 0.5...1.0, step: 0.05, label: "1200 × 675 (75 %)"),
                           "valid locked range \(raw) (\(sourceKey)) renders slider with expected bounds and pixel label")
                } else {
                    expect(disp == .raw(raw), "unsafe/out-of-range locked range \(raw) (\(sourceKey)) renders raw text without slider")
                }
                expect(lm.fixed.contains("DM_RENDER_SCALE") && lm.fromLaunch.contains("DM_RENDER_SCALE") == isLaunch && lm.values["DM_RENDER_SCALE"] == raw,
                       "locked range \(raw) (\(sourceKey)) preserves locked state and original value")
                lm.reset(); lm.apply()
                expect(String(cString: getenv("DM_RENDER_SCALE")) == raw && d.string(forKey: "launcher.DM_RENDER_SCALE") == "0.80",
                       "locked range \(raw) (\(sourceKey)) preserves launch env and saved choice across reset/apply")
                if isLaunch && ["nan", "inf", "1e100", "2.0", "0.75"].contains(raw) {
                    failed += checkLockedRangeLayout(lm, defaults: d, label: raw)
                }
            }
        }
        unsetenv("DM_RENDER_SCALE"); setenv("DM_ENV_LAUNCH_KEYS", "", 1); setenv("DM_ENV_FILE_KEYS", "", 1); d.removeObject(forKey: "launcher.DM_RENDER_SCALE")
        // The cloud-save dialog's answers name the cloud's save (save_sync.c read_choice), whichever side the player keeps
        let lh = String(repeating: "a", count: 32), ch = String(repeating: "b", count: 32)
        let both = SaveSyncReport(line: "sync=1 cloud=1 local=\(lh) saved=1 files=1 size=1 chash=\(ch) csaved=2 cfiles=1 csize=1 cdevice=iPhone17,1 sametitle=1 conflict=1 pull=0")!
        expect(SaveSyncReport.step(both) == .choose && both.localChoice == "local:" + ch && both.cloudChoice == "cloud:" + ch, "both changed: local:<cloud's hash> and cloud:<cloud's hash>")
        let none = SaveSyncReport(line: "sync=1 cloud=0 local=\(lh) saved=1 files=1 size=1 chash=- csaved=0 cfiles=0 csize=0 cdevice=- sametitle=1 conflict=0 pull=0")!
        expect(SaveSyncReport.step(none) == .play("ask") && none.localChoice == "local:none", "no cloud save and never synced: ask, local:none")
        let missing = SaveSyncReport(line: "sync=1 cloud=0 local=\(lh) saved=1 files=1 size=1 chash=- csaved=0 cfiles=0 csize=0 cdevice=- sametitle=1 conflict=1 pull=0")!
        expect(SaveSyncReport.step(missing) == .missing && missing.localChoice == "local:none", "no cloud save though previously synced: missing, local:none")
        // A value hidden for this game (settings.tsv ?: Game's HDR for a game without nn::vi::QueryDisplayHdrStatus) is not listed: a saved one loads the default, and choose (the
        // path of the in-game menu's live settings, which do not include HDR) refuses it
        let hdr = try! JSONDecoder().decode(Setting.self, from: Data(#"{"env":"DM_HDR","kind":"choice","label":"HDR","note":"","default":"0","options":[["0","Off"],["1","BT.2446"]]}"#.utf8))
        unsetenv("DM_HDR"); d.set("2", forKey: "launcher.DM_HDR")
        let hm = LauncherModel([hdr], defaults: d)
        expect(hm.values["DM_HDR"] == "0", "a saved value the game does not list loads the default")
        hm.choose(hdr, "2")
        expect(hm.values["DM_HDR"] == "0" && getenv("DM_HDR") == nil, "choose refuses a value the game does not list")
        hm.apply()
        expect(d.object(forKey: "launcher.DM_HDR") == nil && String(cString: getenv("DM_HDR")) == "0", "Play forgets a saved value the game does not list and runs the default")
        d.removeObject(forKey: "launcher.DM_HDR"); unsetenv("DM_HDR")
        // Mac microphone device picker: held in LauncherModel so DM_SAVED_CHOICES=0 and Quit keep launcher.DM_MIC_DEVICE intact while Play exports the chosen UID
        let micToggle = try! JSONDecoder().decode(Setting.self, from: Data(#"{"env":"DM_MIC","kind":"toggle","label":"Microphone","note":"","default":"0","on":"1","off":"0"}"#.utf8))
        unsetenv("DM_MIC"); unsetenv("DM_MIC_DEVICE"); unsetenv("DM_SAVED_CHOICES")
        setenv("DM_ENV_LAUNCH_KEYS", "", 1); setenv("DM_ENV_FILE_KEYS", "", 1)
        d.set("saved-mic-uid", forKey: "launcher.DM_MIC_DEVICE")
        setenv("DM_SAVED_CHOICES", "0", 1)
        let micIgnored = LauncherModel([micToggle], defaults: d)
        expect(micIgnored.micDevice == "default" && !micIgnored.micDeviceFixed && !micIgnored.changed, "DM_SAVED_CHOICES=0 starts microphone input at System Default without mutating saved preference")
        micIgnored.values["DM_MIC"] = "1"
        micIgnored.micDevice = "temp-usb-uid"
        expect(d.string(forKey: "launcher.DM_MIC_DEVICE") == "saved-mic-uid", "picking a microphone under DM_SAVED_CHOICES=0 keeps saved launcher.DM_MIC_DEVICE intact")
        micIgnored.apply(persist: true)
        expect(String(cString: getenv("DM_MIC_DEVICE")) == "temp-usb-uid" && d.string(forKey: "launcher.DM_MIC_DEVICE") == "saved-mic-uid", "DM_SAVED_CHOICES=0 Play exports temporary DM_MIC_DEVICE and leaves saved preference intact")
        unsetenv("DM_SAVED_CHOICES"); unsetenv("DM_MIC_DEVICE"); unsetenv("DM_MIC")
        let micNormal = LauncherModel([micToggle], defaults: d)
        expect(micNormal.micDevice == "saved-mic-uid" && micNormal.changed, "normal launch loads saved launcher.DM_MIC_DEVICE")
        micNormal.micDevice = "quit-unsaved-uid"
        expect(d.string(forKey: "launcher.DM_MIC_DEVICE") == "saved-mic-uid", "changing microphone without Play leaves launcher.DM_MIC_DEVICE unchanged")
        micNormal.values["DM_MIC"] = "1"
        micNormal.micDevice = "chosen-usb-uid"
        micNormal.apply(persist: true)
        expect(String(cString: getenv("DM_MIC_DEVICE")) == "chosen-usb-uid" && d.string(forKey: "launcher.DM_MIC_DEVICE") == "chosen-usb-uid", "normal Play persists and exports chosen DM_MIC_DEVICE")
        micNormal.reset()
        expect(micNormal.micDevice == "default" && d.string(forKey: "launcher.DM_MIC_DEVICE") == "chosen-usb-uid", "Reset resets microphone to default without writing until Play")
        micNormal.apply(persist: true)
        expect(d.object(forKey: "launcher.DM_MIC_DEVICE") == nil, "Play after Reset removes launcher.DM_MIC_DEVICE")
        d.set("saved-mic-uid", forKey: "launcher.DM_MIC_DEVICE")
        setenv("DM_ENV_LAUNCH_KEYS", "DM_MIC_DEVICE", 1); setenv("DM_MIC_DEVICE", "fixed-env-uid", 1)
        let micFixed = LauncherModel([micToggle], defaults: d)
        expect(micFixed.micDeviceFixed && micFixed.micDevice == "fixed-env-uid", "explicit DM_MIC_DEVICE is locked")
        micFixed.values["DM_MIC"] = "1"; micFixed.reset(); micFixed.apply(persist: true)
        expect(String(cString: getenv("DM_MIC_DEVICE")) == "fixed-env-uid" && d.string(forKey: "launcher.DM_MIC_DEVICE") == "saved-mic-uid", "Play never overrides explicit DM_MIC_DEVICE or mutates saved preference")
        unsetenv("DM_MIC"); unsetenv("DM_MIC_DEVICE"); setenv("DM_ENV_LAUNCH_KEYS", "", 1); d.removeObject(forKey: "launcher.DM_MIC_DEVICE")
        // Mac audio output device picker: held in LauncherModel so DM_SAVED_CHOICES=0 and Quit keep launcher.DM_AUDIO_DEVICE intact while Play exports the chosen UID
        unsetenv("DM_AUDIO_DEVICE"); unsetenv("DM_SAVED_CHOICES")
        setenv("DM_ENV_LAUNCH_KEYS", "", 1); setenv("DM_ENV_FILE_KEYS", "", 1)
        d.set("saved-out-uid", forKey: "launcher.DM_AUDIO_DEVICE")
        setenv("DM_SAVED_CHOICES", "0", 1)
        let audioIgnored = LauncherModel([], defaults: d)
        expect(audioIgnored.audioDevice == "default" && !audioIgnored.audioDeviceFixed && !audioIgnored.changed, "DM_SAVED_CHOICES=0 starts audio output at System Default without mutating saved preference")
        audioIgnored.audioDevice = "temp-tv-uid"
        expect(d.string(forKey: "launcher.DM_AUDIO_DEVICE") == "saved-out-uid", "picking an audio output under DM_SAVED_CHOICES=0 keeps saved launcher.DM_AUDIO_DEVICE intact")
        audioIgnored.apply(persist: true)
        expect(String(cString: getenv("DM_AUDIO_DEVICE")) == "temp-tv-uid" && d.string(forKey: "launcher.DM_AUDIO_DEVICE") == "saved-out-uid", "DM_SAVED_CHOICES=0 Play exports temporary DM_AUDIO_DEVICE and leaves saved preference intact")
        unsetenv("DM_SAVED_CHOICES"); unsetenv("DM_AUDIO_DEVICE")
        let audioNormal = LauncherModel([], defaults: d)
        expect(audioNormal.audioDevice == "saved-out-uid" && audioNormal.audioDeviceChanged && audioNormal.changed, "normal launch loads saved launcher.DM_AUDIO_DEVICE")
        audioNormal.audioDevice = "quit-unsaved-uid"
        expect(d.string(forKey: "launcher.DM_AUDIO_DEVICE") == "saved-out-uid", "changing audio output without Play leaves launcher.DM_AUDIO_DEVICE unchanged")
        audioNormal.audioDevice = "chosen-tv-uid"
        audioNormal.apply(persist: true)
        expect(String(cString: getenv("DM_AUDIO_DEVICE")) == "chosen-tv-uid" && d.string(forKey: "launcher.DM_AUDIO_DEVICE") == "chosen-tv-uid", "normal Play persists and exports chosen DM_AUDIO_DEVICE")
        audioNormal.reset()
        expect(audioNormal.audioDevice == "default" && d.string(forKey: "launcher.DM_AUDIO_DEVICE") == "chosen-tv-uid", "Reset resets audio output to default without writing until Play")
        audioNormal.apply(persist: true)
        expect(d.object(forKey: "launcher.DM_AUDIO_DEVICE") == nil, "Play after Reset removes launcher.DM_AUDIO_DEVICE")
        d.set("saved-out-uid", forKey: "launcher.DM_AUDIO_DEVICE")
        setenv("DM_ENV_LAUNCH_KEYS", "DM_AUDIO_DEVICE", 1); setenv("DM_AUDIO_DEVICE", "fixed-env-out", 1)
        let audioFixed = LauncherModel([], defaults: d)
        expect(audioFixed.audioDeviceFixed && audioFixed.audioDevice == "fixed-env-out" && !audioFixed.audioDeviceChanged, "explicit DM_AUDIO_DEVICE is locked")
        audioFixed.reset(); audioFixed.apply(persist: true)
        expect(String(cString: getenv("DM_AUDIO_DEVICE")) == "fixed-env-out" && d.string(forKey: "launcher.DM_AUDIO_DEVICE") == "saved-out-uid", "Play never overrides explicit DM_AUDIO_DEVICE or mutates saved preference")
        unsetenv("DM_AUDIO_DEVICE"); setenv("DM_ENV_LAUNCH_KEYS", "", 1); d.removeObject(forKey: "launcher.DM_AUDIO_DEVICE")
        // Sync-off effective-folder resolution bypasses save_sync_report in the launchers
        expect(!SaveSyncReport.syncEnabled(nil) && !SaveSyncReport.syncEnabled("") && !SaveSyncReport.syncEnabled("0"), "nil, empty and 0 disable sync")
        expect(SaveSyncReport.syncEnabled("/tmp/cloud") && SaveSyncReport.syncEnabled("icloud"), "a folder path or icloud enables sync")
        unsetenv("DM_SAVE_SYNC"); unsetenv("DM_SAVE")
        d.removeObject(forKey: "cloudSaves.folder")
        expect(!SaveSyncReport.syncEnabled(SaveCheck.effectiveFolder(defaults: d)) && SaveCheck.withoutWindow(defaults: d), "sync off by default: effective folder is off and withoutWindow bypasses report")
        d.set("/tmp/cloud", forKey: "cloudSaves.folder")
        expect(SaveCheck.effectiveFolder(defaults: d) == "/tmp/cloud" && SaveSyncReport.syncEnabled(SaveCheck.effectiveFolder(defaults: d)), "saved cloudSaves.folder enables sync when DM_SAVE_SYNC is unset")
        setenv("DM_SAVE_SYNC", "0", 1)
        expect(SaveCheck.effectiveFolder(defaults: d) == "0" && !SaveSyncReport.syncEnabled(SaveCheck.effectiveFolder(defaults: d)) && SaveCheck.withoutWindow(defaults: d), "DM_SAVE_SYNC=0 overrides saved folder and bypasses report")
        setenv("DM_SAVE_SYNC", "", 1)
        expect(SaveCheck.effectiveFolder(defaults: d) == "" && !SaveSyncReport.syncEnabled(SaveCheck.effectiveFolder(defaults: d)) && SaveCheck.withoutWindow(defaults: d), "empty DM_SAVE_SYNC overrides saved folder and bypasses report")
        setenv("DM_SAVE_SYNC", "/tmp/env-cloud", 1)
        expect(SaveCheck.effectiveFolder(defaults: d) == "/tmp/env-cloud" && SaveSyncReport.syncEnabled(SaveCheck.effectiveFolder(defaults: d)), "DM_SAVE_SYNC path overrides saved folder")
        unsetenv("DM_SAVE_SYNC"); d.removeObject(forKey: "cloudSaves.folder")
        // PrewarmManifestUpdate: gzip inflation, strict row validation, ETag conditional fetch, and atomic preservation on errors
        let sample = "# Pok\u{00e9}mon \u{2014} header\nS\t0123456789abcdef_b\t0\nS\t0123456789abcdef_bgv\t0\nG\t0123456789abcdef\tfedcba9876543210\nC\t0123456789abcdef_b\nR\t" + String(repeating: "0a", count: 512) + "\nM\t-\t" + String(repeating: "1b", count: 512) + "\n"
        let gz = gzipTest(sample)
        let multi = gzipTest("# part 1\nC\t0123456789abcdef_b\n") + gzipTest("R\t00ff\n")
        expect(PrewarmManifestUpdate.validate(gz) == 3, "validate counts R, C, M rows and accepts UTF-8 comments, legacy S/_bgv and G rows")
        expect(PrewarmManifestUpdate.validate(multi) == 2, "validate handles multi-member gzip")
        expect(PrewarmManifestUpdate.validate(Data(sample.utf8)) == nil, "validate rejects uncompressed text")
        expect(PrewarmManifestUpdate.validate(gz.dropLast(4)) == nil, "validate rejects truncated gzip")
        expect(PrewarmManifestUpdate.validate(gz + Data("junk".utf8)) == nil, "validate rejects trailing garbage after gzip")
        expect(PrewarmManifestUpdate.validate(gz, maxInflated: 32) == nil, "validate enforces decompressed size cap")
        expect(PrewarmManifestUpdate.validate(gzipTest("<html>not a manifest</html>\n")) == nil, "validate rejects HTML error pages")
        expect(PrewarmManifestUpdate.validate(gzipTest("R\t00f\n")) == nil, "validate rejects odd-length hex rows")

        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [StubManifestProtocol.self]
        let stubSession = URLSession(configuration: cfg)
        let tmpDir = scratch.appendingPathComponent("prewarm-manifest")
        let dest = tmpDir.appendingPathComponent("pso_manifest.tsv.gz")
        let manifestURL = URL(string: "https://raw.githubusercontent.com/seedds/nxnative/main/dm/games/010015100B514000/pso_manifest.tsv.gz")!
        func runUpdate() -> PrewarmManifestUpdate.Result {
            var got: PrewarmManifestUpdate.Result?
            PrewarmManifestUpdate.update(url: manifestURL, destination: dest, defaults: d, session: stubSession) { got = $0 }
            let deadline = Date().addingTimeInterval(5)
            while got == nil && Date() < deadline { RunLoop.main.run(until: Date().addingTimeInterval(0.01)) }
            return got ?? .failed("timeout")
        }
        var seenETag: String?
        StubManifestProtocol.handler = { req in
            seenETag = req.value(forHTTPHeaderField: "If-None-Match")
            return (200, ["ETag": "\"v1\""], gz)
        }
        expect(runUpdate() == .updated(pipelines: 3) && seenETag == nil && (try? Data(contentsOf: dest)) == gz, "update saves validated gzip manifest and ETag on HTTP 200")
        StubManifestProtocol.handler = { req in
            seenETag = req.value(forHTTPHeaderField: "If-None-Match")
            return (304, [:], Data())
        }
        expect(runUpdate() == .upToDate(pipelines: 3) && seenETag == "\"v1\"", "update sends If-None-Match and reports upToDate on HTTP 304")
        StubManifestProtocol.handler = { _ in (200, ["ETag": "\"bad\""], gzipTest("not valid\n")) }
        if case .failed = runUpdate() {
            expect((try? Data(contentsOf: dest)) == gz, "invalid payload fails without overwriting existing downloaded manifest")
        } else {
            expect(false, "invalid payload must fail")
        }
        StubManifestProtocol.handler = { _ in (404, [:], Data()) }
        expect(runUpdate() == .notFound && (try? Data(contentsOf: dest)) == gz, "HTTP 404 reports notFound without deleting existing manifest")
        try? FileManager.default.removeItem(at: dest)
        StubManifestProtocol.handler = { req in
            seenETag = req.value(forHTTPHeaderField: "If-None-Match")
            return (200, ["ETag": "\"v2\""], multi)
        }
        expect(runUpdate() == .updated(pipelines: 2) && seenETag == nil, "missing local file drops stale If-None-Match and re-downloads")
        d.removeObject(forKey: "prewarm.manifest.etag"); d.removeObject(forKey: "prewarm.manifest.rows")
        // PrewarmUpload: download latest GitHub manifest before upload, compare (including legacy zero-extended R keys), and upload only added rows
        let upDir = scratch.appendingPathComponent("prewarm-upload")
        try! FileManager.default.createDirectory(at: upDir, withIntermediateDirectories: true)
        let upMap = upDir.appendingPathComponent("shader_map.tsv")
        try! Data("# shader map\npackage\tindex\tstage\tkey\ns.bin\t0\tvertex\t0000000000000001\ns.bin\t1\tpixel\t0000000000000002\ns.bin\t2\tcompute\t0000000000000003\ns.bin\t3\tcompute\t0000000000000004\n".utf8).write(to: upMap)
        var rBytes = [UInt8](repeating: 0, count: 512)
        for (i, b) in "0000000000000001_b".utf8.enumerated() { rBytes[i] = b }
        for (i, b) in "0000000000000002_b".utf8.enumerated() { rBytes[24 + i] = b }
        rBytes[49] = 1
        let rHex1024 = rBytes.map { String(format: "%02x", $0) }.joined()
        let rRow1024 = "R\t" + rHex1024 + "\n"
        let rRow864 = "R\t" + String(rHex1024.prefix(864)) + "\n"
        let cOld = "C\t0000000000000003_b\n"
        let cNew = "C\t0000000000000004_b\n"
        let upFile = upDir.appendingPathComponent("pso_user.tsv")
        try! Data((rRow1024 + cOld + cNew).utf8).write(to: upFile)
        let upDest = URL(string: "https://script.google.com/macros/s/inboxA/exec?title=010015100B514000&version=1.0")!
        var upFetches = 0
        var upPayloads: [Data] = []
        var upRemote = gzipTest("# GitHub\n" + rRow864 + cOld)
        var upStatus = 200
        let upManifestTransport: PrewarmUpload.ManifestTransport = { req, done in
            upFetches += 1
            done(upRemote, HTTPURLResponse(url: req.url!, statusCode: upStatus, httpVersion: nil, headerFields: nil), nil)
        }
        let upUploadTransport: PrewarmUpload.UploadTransport = { req, data, done in
            upPayloads.append(data)
            let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
            done(Data("{\"sha256\":\"\(digest)\"}".utf8), HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: nil), nil)
        }
        d.removeObject(forKey: "prewarm.uploadedDigest")
        upStatus = 500
        PrewarmUpload.send(file: upFile, to: upDest, shaderMap: upMap, manifestURL: manifestURL, defaults: d, isEnabled: { true }, manifestTransport: upManifestTransport, transport: upUploadTransport)
        expect(upFetches == 1 && upPayloads.isEmpty && PrewarmUpload.loadReceipt(from: d) == nil, "PrewarmUpload aborts without upload or receipt on GitHub HTTP 500")
        upStatus = 200
        PrewarmUpload.send(file: upFile, to: upDest, shaderMap: upMap, manifestURL: manifestURL, defaults: d, isEnabled: { true }, manifestTransport: upManifestTransport, transport: upUploadTransport)
        expect(upFetches == 2 && upPayloads == [Data((PrewarmUpload.filteredHeader + "\n" + cNew).utf8)], "PrewarmUpload compares against GitHub manifest (including 864->1024 zero-extended R rows) and uploads only added rows")
        upRemote = gzipTest("# GitHub\n" + rRow864 + cOld + cNew)
        try! Data((rRow1024 + cOld + cNew + "S\t0000000000000001_b\t0\n").utf8).write(to: upFile)
        PrewarmUpload.send(file: upFile, to: upDest, shaderMap: upMap, manifestURL: manifestURL, defaults: d, isEnabled: { true }, manifestTransport: upManifestTransport, transport: upUploadTransport)
        expect(upFetches == 3 && upPayloads.count == 1 && PrewarmUpload.loadReceipt(from: d)?.payloadSHA == "", "PrewarmUpload skips upload and records empty receipt when GitHub already covers all rows")
        PrewarmUpload.send(file: upFile, to: upDest, shaderMap: upMap, manifestURL: manifestURL, defaults: d, isEnabled: { true }, manifestTransport: upManifestTransport, transport: upUploadTransport)
        expect(upFetches == 3 && upPayloads.count == 1, "PrewarmUpload skips repeated GitHub download when pso_user.tsv is unchanged")
        d.removeObject(forKey: "prewarm.uploadedDigest")
        upStatus = 404
        try! Data(cNew.utf8).write(to: upFile)
        PrewarmUpload.send(file: upFile, to: upDest, shaderMap: upMap, manifestURL: manifestURL, defaults: d, isEnabled: { true }, manifestTransport: upManifestTransport, transport: upUploadTransport)
        expect(upFetches == 4 && upPayloads.count == 2 && upPayloads.last == Data((PrewarmUpload.filteredHeader + "\n" + cNew).utf8), "PrewarmUpload uploads all filtered rows when GitHub has no manifest yet (HTTP 404)")
        d.removeObject(forKey: "prewarm.uploadedDigest")
        // Local account picker (AccountUsers): durable <DM_SAVE>.users, UTF-8 nicknames, DM_USER precedence, and per-user saveDir
        let uTmp = scratch.appendingPathComponent("launcher-users")
        try! FileManager.default.createDirectory(at: uTmp.appendingPathComponent("save"), withIntermediateDirectories: true)
        let uSave = uTmp.appendingPathComponent("save").path
        setenv("DM_SAVE", uSave, 1); unsetenv("DM_USER"); unsetenv("DM_NICK")
        d.removeObject(forKey: AccountUsers.prefKey)
        let initial = AccountUsers.list()
        expect(!initial.corrupt && initial.users.count == 1 && initial.users[0].name == "Player" && AccountUsers.effectiveSlot(defaults: d) == 0,
               "AccountUsers starts with User 1 (Player) and slot 0")
        expect(!AccountUsers.isValidNickname("") && !AccountUsers.isValidNickname("bad\nname") && AccountUsers.isValidNickname("Jos\u{00e9}"),
               "AccountUsers shares C UTF-8 nickname validation")
        let s2 = AccountUsers.addUser(name: "Jos\u{00e9}")
        let s3 = AccountUsers.addUser(name: "Jos\u{00e9}")
        expect(s2 == 1 && s3 == 2, "AccountUsers registers sequential slots 2 and 3")
        let listed = AccountUsers.list()
        expect(listed.users.count == 3 && listed.users[1].name == "Jos\u{00e9}" && AccountUsers.displayLabel(listed.users[1], among: listed.users) == "Jos\u{00e9} (User 2)",
               "AccountUsers disambiguates duplicate nicknames with user numbers")
        expect(AccountUsers.rename(slot: 2, name: "Bob") && AccountUsers.nickname(slot: 2) == "Bob", "AccountUsers renames user in place")
        expect(AccountUsers.displayLabel(AccountUsers.list().users[1], among: AccountUsers.list().users) == "Jos\u{00e9}",
               "AccountUsers drops disambiguator once nicknames are unique")
        AccountUsers.select(1, defaults: d)
        expect(d.string(forKey: AccountUsers.prefKey) == "2" && AccountUsers.effectiveSlot(defaults: d) == 1 && AccountUsers.saveDir(slot: 1) == uSave + "_user2",
               "AccountUsers persists account.user=2 and resolves save_user2")
        setenv("DM_USER", "3", 1)
        expect(AccountUsers.fixedEnvValue() == "3" && AccountUsers.effectiveSlot(defaults: d) == 2, "DM_USER env overrides saved account.user")
        setenv("DM_USER", "8", 1)
        expect(AccountUsers.effectiveSlot(defaults: d) == 0, "unregistered DM_USER falls back to User 1")
        unsetenv("DM_USER")
        expect(AccountUsers.applyToEnv(defaults: d) == 1 && String(cString: getenv("DM_USER")) == "2", "applyToEnv sets DM_USER from saved account.user")
        setenv("DM_USER", "", 1)
        expect(AccountUsers.fixedEnvValue() == nil && AccountUsers.effectiveSlot(defaults: d) == 1, "empty DM_USER honors saved account.user")
        expect(AccountUsers.applyToEnv(defaults: d) == 1 && String(cString: getenv("DM_USER")) == "2", "applyToEnv overwrites empty DM_USER from saved account.user")
        unsetenv("DM_USER")
        AccountUsers.select(0, defaults: d)
        expect(d.object(forKey: AccountUsers.prefKey) == nil && AccountUsers.effectiveSlot(defaults: d) == 0 && AccountUsers.saveDir(slot: 0) == uSave,
               "selecting User 1 clears account.user preference")
        unsetenv("DM_SAVE")
        failed += checkLauncherLayout(LauncherModel(mac.settings, defaults: d), defaults: d)
        print("launcher storage: \(failed) failed")
        exit(failed == 0 ? 0 : 1)
    }
}
