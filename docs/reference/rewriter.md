# Rewriter

The NSO rewriter (`dm/tools/patch_nso.py`) and its per-build tables (`dm/tools/sdk_patches.py`, a profile's `patches.py`). Each entry: symptom, cause, fix, the games it was found on. The [symptom index](../agents/symptoms.md) lists every symptom.

## ARM32 translation

### ARM32 shift accumulation and interleaved triples

- **Symptom:** `arm32: unimplemented ARM32 instruction 0xf2f1e17c` in a mixing loop, then `0xe6750f90` or `0xf442058d` during startup.
- **Cause:** The translator lacked VSRA, UHADD8 and three-register interleaved stores. It also treated shifts with bit 7 set and bits 21–19 clear as modified immediates.
- **Fix:** Emit SSRA or USRA with the old destination as the accumulator, including the 64-bit lane form. Use UHADD for independent byte averages. Lower VLD3 and VST3 through consecutive scratch vectors so a two-register stride in the guest still interleaves correctly and writeback advances by 24 bytes.
- **Found on:** [No More Heroes 2](../../dm/games/010071400F204000/README.md#found-on-this-game).

### ARM and Thumb interworking

- **Symptom:** `arm32: unimplemented ARM32 instruction 0xfada7df9` (BLX immediate) after starting a new game.
- **Cause:** The rewriter decoded every word as ARM, and the host rejected odd branch targets. A module can contain both ARM and Thumb functions, with bit zero selecting Thumb on indirect calls and returns.
- **Fix:** `arm32_thumb.py` uses Capstone to follow BLX calls into Thumb functions that save LR, then follows branches and bounded table jumps. Clang assembles equivalent ARM operations for the existing AArch64 emitter. Branches retain their original PCs. A sorted list of Thumb targets follows the dense ARM table in `.tr.idx`. The host looks up odd targets there. This covers the observed compiler patterns, not arbitrary Thumb entry points or jump tables.
- **Found on:** [Ni no Kuni Wrath of the White Witch](../../dm/games/0100E5600D446000/README.md#found-on-this-game).

### ARM32 vector bit tests

- **Symptom:** `arm32: unimplemented ARM32 instruction 0xf26228b6` at startup or `0xf3602fa1` after the opening movie.
- **Cause:** The NEON comparison decoder handled VCEQ but missed VTST in the same opcode group. The floating-point min/max decoder lacked the pairwise forms.
- **Fix:** Map VTST to AArch64 CMTST for 8-, 16- and 32-bit lanes. Each lane tests whether the operands share any set bit. Map VPMIN/VPMAX.F32 to FMINP/FMAXP on two-lane vectors. Use INS for byte and halfword writes, FRINT for vector rounding and FMINNM/FMAXNM for numeric min/max.
- **Found on:** [Ni no Kuni Wrath of the White Witch](../../dm/games/0100E5600D446000/README.md#found-on-this-game).

### Vector audio operations

- **Symptom:** `arm32: unimplemented ARM32 instruction` at a vector multiply-add, a fixed-point conversion or a NEON lane load.
- **Cause:** the ARM32 translator lacked the fused NEON operation and instructions used for audio sample conversion and interpolation.
- **Fix:** `arm32_xlate.c` emits native fused arithmetic, scaled conversion, saturating narrowing, two- and four-register halfword lane loads and widening subtraction. The lane load preserves the other lanes even if both destination halves share a host vector.
- **Found on:** [Luigi's Mansion 2 HD](../../dm/games/010048701995E000/README.md#found-on-this-game).

## Disassembler dependencies

### Capstone API version

- **Symptom:** `NameError: name 'CS_ARCH_ARM64' is not defined` at the start of `patch_nso.py`; now `[RED] Capstone 6.… is unsupported` from the NSP script or `patch_nso.py`.
- **Cause:** Capstone 6 renames the architecture to `CS_ARCH_AARCH64` and the operand constants (`ARM64_OP_*`); the rewriter uses the Capstone 5 API. PyPI's Capstone 6 releases are pre-releases (6.0.0a…), so a plain `pip install capstone` gets 5.x; a `--pre` install or another package's requirement brings in 6.
- **Fix:** install `capstone>=5,<6` (README and CI). `patch_nso.py` checks the major version (`cs_version()`) before it disassembles anything, and the NSP script checks it before building or surveying, so the extraction is not wasted; both print the install command for the Python that runs them. Capstone 6 is not supported.
- **Found on:** [Celeste](../../dm/games/01002B30028F6000/README.md#found-on-this-game).

## Patch discovery

### Repository patches missing under bracketed paths

- **Symptom:** a build made from a checkout or folder under a name such as `Game [0400486024DEC000][v131072]` silently loses the repository's per-game cuts, observation gates and frame-step stubs, although its build ID is registered; no error, as the SDK and engine patch files, named directly, still load. Under the same kind of folder, `nso_match.py --registered` finds no cuts, a provisional profile is guessed with no host hooks, and the shader split finds no NRO captured from a boot (`DM_NRO_DIR`, in the NSP folder): no CRA file table, no shaders from NROs.
- **Cause:** these tools passed a folder path to `glob.glob` unescaped, and glob reads `[...]` in it as a character class, so the search matched nothing. The `DM_GAMES_DIR` search already escaped its folders.
- **Fix:** every folder given to `glob.glob` is escaped (`glob.escape`) before its pattern is joined: `patch_nso.py`'s `PATCH_FILES`, `nso_match.registered_cuts`, `nso_syms.host_hooks` and `shader_split.boot_nros`. The wildcards still select the same files under a plain path. `pathlib`'s `Path.glob`, which the other tools use, never reads the folder as a pattern. `boot_nros` also returns nothing without `DM_NRO_DIR`; the CRA lookup searched the working folder then.
- **Check:** `test_patches.ExternalRegistry.test_repository_patches_under_bracketed_directory` loads a frame-step registration through the registry under a bracketed parent; `test_bracketed_paths.py` checks the other three. The first three fail without the fix.
- **Found on:** [The Legend of Zelda: Ocarina of Time](../../dm/games/0400486024DEC000/README.md#found-on-this-game), a build in a bracketed folder ([PR #1826](https://github.com/seedds/nxnative/pull/1826)).

## Patches across updates

### Overlapping SDK allocator rules

- **Symptom:** the SDK rewrite stops with `nso_match.MatchError: function patches overlap` after matching both the older VammManager pair and the structural alignment rule.
- **Cause:** the older allocator also selects its alignment with the shifts and conditional selects used in later SDKs. Both rules change the 1 GB constant. The [older pair](memory.md#the-sdks-address-region-node-area) sets it to 32 MB and changes the node reservation, while the structural rule sets all three large classes to 2 MB.
- **Fix:** the structural alignment rule yields only when a complete older constructor and allocator pair matches and covers one of its sites. An allocator alone still qualifies for structural matching. The general overlap check stays in force.
- **Check:** `test_patches.py` exercises both cases. Comparing the rules on 23 distinct SDK builds restored the three older cuts on SDK 4.5.0 and gave identical cuts on the other 22.
- **Found on:** [The Walking Dead: The Final Season](../../dm/games/010060F00AA70000/README.md#found-on-this-game) 1.0.3, SDK 4.5.0, at `sdk+0x93fe0`.

### Function-matched cuts for unregistered builds

- **Symptom:** an updated game loses a needed cut because its NSO build ID changed, although the relevant code still matches a verified version; the rewriter reports `[RED] function patch ... skipped` when that match cannot be established, and the NSP script ends with `[RED] main: no function patch carries the registered builds' fixes to this build` or `[RED] main: function patches not applied` (Super Smash Bros. Ultimate 13.0.1: a static-initialiser abort in `nninitStartup`, GitHub issue #375).
- **Cause:** fixed-address `CUTS` correctly apply only to their registered builds. Copying an old address, or matching a short instruction sequence, does not identify the updated function.
- **Fix:** a profile can opt individual cuts into `MATCH_CUTS` in its `patches.py`. The shared matcher, `dm/tools/nso_match.py`, selects a unique complete unwind function by length and SHA-256 fingerprint. It retains constants, registers and internal branch destinations; normalizes relocation addresses; and checks the normalized bodies of direct callees or their imported symbol names. Original bytes are checked again before a cut is applied. Missing boundaries, unknown callees, changed code and ambiguous matches produce a red diagnostic and no cut. Every locator fails closed this way, and a new one must too: exactly one match with its assumptions checked, or no change (`dm_ue_cvar` in the host as well: a console variable whose name is registered twice is not written). That is what makes a looser binding safe on builds nobody has seen ([Binding](../agents/game-patches.md#binding)). Overlapping rules stop the rewrite. Every accepted cut is recorded in `<module>.cuts.tsv` with `[function match]` in its reason. Rules with the same `name` are one patch's reviewed implementations, for a function a build changed (another size, or the cut at another offset in it). Exactly one of them must match: the log names the implementation that did, and a red line appears only when none matches or more than one does. Before this, each implementation logged a red line on every build it did not match.
  - **A patch of several functions** (`{'name', 'functions': [{'size', 'fingerprints', 'cuts'}, ...]}`) applies whole or not at all: every function must match exactly once, at distinct places, or none of its cuts applies, and the red line names each function that did not match. Use it when the cuts depend on each other, as a constant used in several functions does (a region size, the place it derives, the bound checks of its end): applying some of them leaves code that disagrees about the layout, which fails later and less clearly than the original abort. Before this, rules were independent, so a constant split over several functions could not be enrolled safely.
  - **A short callee with an ambiguous fingerprint** can be located through `called_by = {'size', 'fingerprints', 'call'}`. The matcher finds the unique caller by its complete fingerprint, follows the direct `bl` at its function-relative `call` offset, then checks the callee's size, fingerprint and original cut bytes. Catherine uses this to find its 60 Hz flag getter through the callback that advances the game clock.
  - **Relocated data** can be checked with a rule's `check(module, start)` function. It runs after the unique code match and raises `MatchError` if the data it reads disagrees with the patch's assumptions. [Pokémon: Let's Go, Pikachu!](../../dm/games/010003F003A34000/README.md#frame-rate) checks both entries of the frame-period table the constructor uses.
  - **Import-anchored cuts** (`{'name', 'calls', 'find'[, 'alias_only']}`) locate the sole complete unwind function calling a named imported symbol (`nso_match.Image.callers`), pass an `nso_match.Function` to `find(fn)` to verify the build's instructions and dataflow fail-closed, and validate the returned function-relative cuts with the same bounds, non-overlap, original-byte and PC-relative checks as static cuts. [Trails in the Sky 1st Chapter](../../dm/games/01002C9022770000/README.md#allocator-reservation) and its [Asian release](../../dm/games/01001E9023920000/README.md#allocator-reservation) use this to anchor SORA's reservation multiplier cut on `nn::os::AllocateAddressRegion` across updates and SDK versions without per-build fingerprints.
  - **What an unregistered build kept:** for a module whose build is not registered, the rewriter writes `<module>.match.tsv`: the cuts of the registered builds of that module (the repository profile's `build` rows) and each patch's result. The NSP script reports it with the build: a red line when registered cuts have no function patch at all, or when a patch did not apply; the build itself goes on, since a derived profile is best-effort.
- **SDK-wide patches:** `dm/tools/sdk_patches.py`'s `MATCH_CUTS` (`{'sdk': [rule, ...]}`) apply to every game's `sdk` of a build with no `CUTS`, whatever the profile; a build that must keep Nintendo's code registers an empty `CUTS` list. Before, they skipped a build the selected profile's `build` rows name, which kept a registered row for every such build even where the rules gave the same cuts (18 builds' rows were removed when that changed). A patch that finds no reviewed implementation is logged as a plain line and listed by the NSP script without red, since a module may not need it ([The SDK's address-region node area](memory.md#the-sdks-address-region-node-area)). The NSP script's rewrite step keys its reuse on the profile's `build` rows as well. A callee that is one of the SDK's system call wrappers (`svc #n; ret`, assembly with no unwind entry) is identified by its call number.
- **Engine-wide patches:** `dm/tools/engine_patches.py`'s `MATCH_CUTS` and `MATCH_STUBS` (`{'main': [rule, ...]}`) are loaded and applied the same way, to every game's module of that name (`MATCH_CUTS` when the build has no `CUTS`; `MATCH_STUBS` independently of per-game `STUBS`), with a plain line where nothing matches: fixes of middleware code a game ships (Unity's [stream buffer handshake](threads.md#unitys-stream-buffer-handshake-loses-a-wake-up-on-apple-cores), REDengine 3's [48 GiB virtual address reservation](memory.md#redengine-3s-48-gib-virtual-address-reservation) and [histogram clear barrier](rendering.md#compute-histogram-clear-races-its-atomic-fill)). A game's own `patches.py` keeps what only that game needs; engine discovery by name (`ue_malloc.py`, `unity_bucket.py`, ...) needs no fingerprint at all.
- **Scope:** the profile selected by `DM_GAME`, keyed by module name. A derived profile still uses that repository profile's rules, even when the repository has no matching rules or patch file; an external-only provisional profile can supply its own. External files cannot replace or enroll a repository profile's matching rules. Other games' rules never participate. A build with registered `CUTS` uses those instead, including an explicitly empty list. SDK patches, observation gates, `FRAME_STEP` stubs and fixed host addresses retain their existing build-ID gates; frame-step stubs can be placed by their function instead ([Frame-step stubs placed by their function](#frame-step-stubs-placed-by-their-function)). The rewrite cache includes the selected profile's patch file even for unknown builds, the selected game ID and the matching tool. Repeated search roots or symlinks to the same patch file are loaded and counted once; distinct files claiming the same build still stop the rewrite.
- **Limits:** this is an opt-in code-identity check, not automatic compatibility for every game update. Direct callee bodies are checked one level deep; their callees, indirect-call targets and external data layouts are not proven unchanged. Enroll only a cut whose assumptions remain valid under those changes. Prefer fixing the general host behavior when possible. A replacement must contain no PC-relative instruction, except a direct branch whose target stays inside the matched function: the fingerprint keeps internal branches exact, so such a branch means the same on every matching build. A branch out of the function needs a different mechanism. Failure leaves the game potentially without its workaround, and stays visible in the rewrite log.
- **Found on:** [Super Mario Bros. Wonder](../../dm/games/010015100B514000/README.md#memory), whose former resource-heap allowance was missing on 1.0.1. The shared matcher remains, but Wonder's allowance and matching rule were later removed after the general command-record fix described in its game note. Same-name implementations: [Taiko Risshiden V DX](../../dm/games/0100346017304000/README.md#frame-rate), whose frame-limiter cut has one implementation for 1.1.1 and one for the base game, where the function is shorter. A patch of several functions: [Super Smash Bros. Ultimate](../../dm/games/01006A800016E000/README.md#memory), whose 11 engine-region cuts lie in four functions. SDK-wide: the AddressRegionManager node area and the 2 MB alignment of large regions (SDK 20's), from the SDK builds of 20 games ([The SDK's address-region node area](memory.md#the-sdks-address-region-node-area)). Branches inside a replacement, and functions and callees holding the word `0xe7ffdefe` (a trap left after a call that does not return, which Capstone cannot decode; read as `brk`, still in the digest; 1,238 of them in this game's `main`): [Pokémon Legends: Arceus](../../dm/games/01001F5010DFA000/README.md#crash-in-the-capture-demo).

To enroll a cut for any game's own module:

1. Start from a verified fixed cut and its original NSO. Run `python3 dm/tools/nso_match.py <module.nso> <offset> <old hex> <new hex> <reason>` with the tools' Python environment. It emits a rule containing `name`, `size`, `fingerprints` and function-relative `cuts`, and rejects an ambiguous reference. For cuts that must apply together, `python3 dm/tools/nso_match.py <module.nso> --registered <name>` makes one patch of every cut registered for that NSO's build ID, grouped by function. Keep game files and scratch outputs in the game's NSP work folder.
2. Check the function and callees in another known build using `nso_fnmap.py` and disassembly. Check that the cut still has the same effect. `Image.match_patch(rule)` must resolve the reviewed locations. If a reviewed implementation differs, generate its fingerprint separately; combine fingerprints only when function size and relative cuts agree, and otherwise add the implementation as another rule under the same name. Retain exact `CUTS` for known builds.
3. Add the rule under `MATCH_CUTS = {'main': [rule]}` (or the appropriate non-SDK module) in that game's `patches.py`. Record the evidence and remaining runtime validation in the game's note. Do not transplant a workaround into unrelated games.
4. Verify an unregistered build-ID copy through the rewriter, comparing its output with the known fixed cut, and run `test_nso_match.py`, `test_patches.py` and `test_nro_pack.py`. The matching tests use synthetic modules from two profiles to check relocation, rejection and isolation without game files.

### Frame-step stubs placed by their function

- **Symptom:** a game that steps its time by a fixed amount per frame needs the host's frame step ([the frame step](frame-rate.md#a-fixed-frame-step-plays-in-slow-motion-on-a-slow-mac)), but its stubs could only be keyed by the main's build ID: every update needed a new port, and the binding page listed each such patch as `build` bound, blocked for want of a function-matched form.
- **Cause:** `FRAME_STEP` stubs branch out of the game's function into the patch area and back, and read the state page by `adrp`: addresses `MATCH_CUTS` replacements may not hold, since a cut's bytes must mean the same on every build that matches.
- **Fix:** `MATCH_FRAME_STEP = {'main': [{name, size, fingerprints, stub}]}` in a game's `patches.py`. `nso_match.locate_stub` finds the one complete unwind function of that size and fingerprint, before any cut changes the image, by the same rules as a function-matched cut (relocations normalized, direct callees checked, rules of one name as reviewed implementations, exactly one must match). `patch_nso.py` then gives the main its state page and runs `stub(ctx)` with `ctx.base` the function's start, so the stub writes its sites at offsets inside the function and assembles its body in the patch area with the addresses of this build; each site's original bytes are still asserted (`ctx.site`), and the cuts it lists say `[function match]`. No match, or two, gives `[RED] frame step … skipped` and no state page, so the host keeps the game's own present interval ([A present cap applies only with a frame step or an engine limit the host writes](frame-rate.md#a-present-cap-applies-only-with-a-frame-step-or-an-engine-limit-the-host-writes)). When an all-or-nothing stub installs zero sites (for example because a required companion function in `others` missed), `patch_nso.py` also clears `FS_STATE_OFF` so `fixups.tsv` emits no `FPS_STATE_OFF` (preventing the host from applying `fps_target` without stubs). A build with `FRAME_STEP` keeps those stubs. Only the profile `DM_GAME` selects takes part, as for `MATCH_CUTS`.
- **Several functions:** a rule's `others = {label: {size, fingerprints}}` names more functions its stub patches or reads, each found the same way (`ctx.others[label]`, `None` with a red line when not exactly one matches); a stub that needs all of them leaves everything out when one is missing, as a part alone runs the game at the wrong speed. A global the stub needs comes from the code of a matched function: `ctx.address(offset)` is the data address the `adrp` there and the `add`, load or store after it make, read from the original text (the fingerprints mask the page). Hyrule Warriors: Age of Calamity's (four functions, the KTGL device global from its frame task's own load, the frame-rate block from its writer's store) places its five sites on v458752, which had no frame step.
- **Anchored on an import:** a fingerprint covers the whole function, so an update that changes anything in it, even one member offset or register allocation, needs a new one. Where the site sits in the one function that calls a particular imported symbol, a rule can name that symbol instead: `{name, calls, find, stub, reviewed[, others]}`. `nso_match.Image.callers` finds the complete unwind functions that `bl` its PLT entry; exactly one must. `find(fn)` (an `nso_match.Function`: its words, the calls' offsets, the text, `uses(registers)`, `branch_targets()`) then checks everything the stub relies on in that build's code and returns what the stub needs (`ctx.found`) — or `(found, {label: start})` when `others` names companion unwind functions located together, all or nothing — or raises `MatchError`: a red line and no stub, as for a fingerprint that does not match. `reviewed` lists what `find` returned on the builds checked by hand, which the binding page and `test_patches.py` run the stub with. Such a rule holds over updates that change the function elsewhere or reallocate registers, and still finds exactly one place with its assumptions checked, or none. Hades II's render size (the one caller of `nn::vi::CreateLayer`; one 1280x720 constant after the call, once in the text, no branch onto its second instruction, none of the stub's registers used in the function) rewrites v0 and 1.0.141667 byte-identical to the two fingerprinted rules it replaced, and locates in 0.16 s. Tears of the Kingdom's frame step and render scale (anchored on the one caller of `nn::oe::TryPopNotificationMessage`, locating all six functions and reading the D-pad menu fade's base/destination registers from the code) rewrites 1.4.3 byte-identical to its former fingerprinted rule, covers 1.4.2's `x25`/`s9` fade registers without a build entry, and fails closed on 1.0.0.
- **Checking relocated data.** A rule with a function fingerprint may also provide `find(fn)`, `reviewed` and named `others`. The finder can follow calls, vtable entries and global loads to check the parts that relocation normalization removes from the fingerprint. It must resolve every required companion before the rewriter installs any site. Breath of the Wild uses this to keep its native interval floor, clock, menu repeat and Havok deactivation sites together. [Game and cartridge checks](../../dm/games/01007EF00011E000/README.md#frame-step-on-190)
- **Limits.** Breath of the Wild's graphics stubs still use fixed render and vtable addresses. ASTRAL CHAIN's 112 sites in 15 functions remain build-bound on its last update from 2019. Paper Mario: The Thousand-Year Door's cut and stub could move to a game binding. The comparisons with other games using the same engines (2026-11-09) found no shared frame-step implementation.
- **Found on:** [The Legend of Zelda: Ocarina of Time](../../dm/games/0400486024DEC000/README.md#frame-rate) and [Mario Kart World](../../dm/games/0400C3F00006E000/README.md#frame-rate), the first frame steps with a `game` binding; [The Legend of Zelda: Tears of the Kingdom](../../dm/games/0100F2C0115B6000/README.md#frame-rate) and [Hyrule Warriors: Age of Calamity](../../dm/games/01002B00111A2000/README.md#frame-rate), the first with several functions (2026-11-09).
- **Check:** `test_nso_match.py` (`test_frame_step_rule_locates_its_function_or_nothing`: a moved function, two matches, none, malformed rules); `test_patches.py` (each rule's sites lie inside its function; the registry scopes the rules as `MATCH_CUTS`). Both mains rewritten (2026-11-08): the stub at the reviewed site, its branches back into the function, the state page the fixups name.

### Function-matched ordinary stubs

- **Sharing an installed frame step.** A game stub receives the installed timing page in `ctx.state`, or zero if the frame step did not install. Breath of the Wild's build-specific graphics stubs use that page for their settings and advertise render scale on the verified build. They return immediately when the page is absent.
- **Symptom:** a local timing correction needs extra instructions, but declaring a frame-step state page would also change the host's pacing for a game with a native engine frame-rate setting.
- **Fix:** `MATCH_STUBS = {module: [rule, ...]}` in a profile's `patches.py` uses the same complete-function (with optional `called_by` for a short ambiguous callee) or import-anchored matching as `MATCH_FRAME_STEP`, with `ctx.base`, `others` and `found`, and the ordinary `STUBS` emit/site/put/address operations. It allocates no frame-step state page. `ctx.address(adrp, low=None)` derives a data address from the original instructions, accepting an explicit low-instruction offset for interleaved ADRP/load pairs and checking their register relationship. Missing or ambiguous matches install no stub. A rule's optional `fps_required=True` keeps native engine frame targets disabled unless the stub sets `ctx.fps_ready=True` after installing its complete correction: fixups record `NATIVE_FPS_BLOCKED`, and `hle_fpslock.c` leaves the game's own limits. This also applies when a required companion function cannot be found.
- **Found on:** [Xenoblade Chronicles X: Definitive Edition](../../dm/games/0100453019AA8000/README.md#frame-rate): its camera's per-update angular gain must use elapsed time before its native interval can safely select 60 fps; `called_by` on [FINAL FANTASY TACTICS - The Ivalice Chronicles](../../dm/games/010038B015560000/README.md#threads) ([#3046](https://github.com/seedds/nxnative/issues/3046)): its 8-byte job-pool signal wrapper is byte-identical to an adjacent wrapper and its `b SignalEvent` encoding shifts across updates.
- **Check:** patch registry/site checks, interleaved address decoding, the native frame-limit block test, and the game's matched base/update rewrites.

### A frame step state page where the patch area starts

- **Symptom:** the rewrite of a main that gets frame step stubs (`FRAME_STEP` or a `MATCH_FRAME_STEP` match) stops with `AssertionError: frame step state page`; the same main rewrites without the stubs.
- **Cause:** the state page is the page after the key page, and an appended patch area starts on the first 64 KB boundary after the key page. When the key page ends on such a boundary, that boundary is the state page itself (Hades II's v0 main: key page at `0x590c000`, so the state page and the patch area both at `0x5910000`), and the assertion that the state page lies below the patch area fails. One main in four lays out this way; none with a frame step had before.
- **Fix:** `patch_nso.py` moves the patch area 64 KB later for a main that gets the state page and would start its patch area on it, decided after the frame step's function is found and before anything is written to the patch area. Every other module keeps its layout, byte for byte. Render-scale stubs (state +0x10) now also give their largest scale: `ctx.render_scale = n`, written as `RENDER_SCALE n` in the fixups table, holds `DM_RENDER_SCALE` to 0.5–n in the loader and sets the launcher slider's top (`settings.py`); the stubs that only lower the size give 1.
- **Found on:** [Hades II](../../dm/games/0100A00019DE0000/README.md#rendering): its render size stub, the first state page of a main without a frame step, on v0 (issue [#772](https://github.com/seedds/nxnative/issues/772); padsiwono reported the assertion on update 1.0.131248).
- **Check:** v0 and 1.0.141667 mains rewritten (2026-11-10): v0's patch area at `0x5920000`, its state page at `0x5910000`; 1.0.141667's layout unchanged (patch area `0x5b10000`, state page `0x5b08000`); both ran through the opening into Erebus with the render size stub at 1.5 (v0) and 0.5 to 3.0 (1.0.141667).

### Cheats carried across game updates

- **Symptom:** after a game update, the Cheats menu lists only `Cheats for build … (another version of the game)`, and nothing runs. Or a cheat file converted to the new build by hand writes into the wrong place: a table instead of a variable, or code that moved.
- **Cause:** Atmosphère cheats name fixed offsets into the main NSO, valid for the one build the file is named after. An update moves code and data by different amounts in different parts of the image; a single shift is a guess.
- **Fix:** `scripts/cheat_anchor.py` anchors each address to the game's code and compiles the cheats for any build ([Cheats that survive game updates](../development.md#cheats-that-survive-game-updates)):
  - data through the adrp pairs (and relocated `.data` slots) that reference the nearest address at or below it;
  - code sites through `nso_match.py`'s function fingerprints, then the tool's own fallbacks (the body digest, then a unique masked window), with a code site's original words always checked;
  - ASM code caves through the padding before the read-only data.

  The result is plain Atmosphère text, so it runs on any engine.
- **Found on:**
  - FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition: the 1.0.1 cheatslips file, anchored on the cartridge's `main`, compiles to exactly the hand-verified +0x43680 on 1.0.3 (12 of 12 cheats, 4 of 4 references each). The 1.0.3 file (5 ASM cheats with a code cave, 7 stat cheats, Mog's fatigue) compiles back to identical writes on 1.0.3 and to all 18 entries on the cartridge's build (code sites: 4 exact, 3 by body digest, 2 by window).
  - [13 Sentinels: Aegis Rim](../../dm/games/01003FC01670C000/README.md#cheats): a 1.10 Ryujinx list compiles back to identical writes and to 1.00, where every site lies 0x330 lower and the hook site was found by its body digest.

### Code patches of mods rewritten with the module

- **Symptom:** community ExeFS code mods (`<build ID>.ips`, IPS32, or IPSwitch `*.pchtxt`) are ignored during packing, or applying them after rewriting leaves `x18` uses (which Apple's kernel may clobber, e.g. truncated glyph rows in Ocarina of Time's Fast Travel menu), system calls, timers, misaligned stack frames, and unordered exclusives unrewritten and fails on iOS's signed code pages.
- **Cause:** Atmosphère and emulators patch the raw NSO before loading; nxnative rewrites NSOs offline (`patch_nso.py`) and maps executable pages read-execute (signed on iOS). Mod code must enter before relayout and rewriting so Apple-platform instruction rewrites and `.data` page shifts apply to it.
- **Fix:** `dm/tools/exefs_patch.py` parses IPS, IPS32, and `.pchtxt` files from `DM_EXEFS_PATCHES` (`--exefs-patches` in `scripts/build_ipa_from_nsp.py`, colon-separated priority order, walking subdirectories deterministically so standard Atmosphère `exefs_patches/<ModName>/<build ID>.ips` trees work directly alongside flat folders). `patch_nso.py` applies matching files to the raw NSO image before `mod_layout.relayout_module()` and before the rewrite scan, failing closed on missing folders, folders holding module binaries (`main`, `main.npdm`, `sdk`, `rtld`, `subsdk<N>`), malformed files, out-of-image writes, conflicting writes between patches, or overlaps with rewriter cuts, observation gates, and stubs. `code_words` classifies patched `.text` words reachable from hook sites and function prologues as code and passes the remaining inline data ranges to both `mod_layout` and `DATA_BLOCKS`. When patches are baked in, `<module>.exefs.tsv` records their FNV-1a 64 hashes and short names (relative path inside the patch root for nested files) and is packed into both Mac apps and IPAs, and the host lists each one at start (a `mods:` line, `hle_mods.c`); unmodded builds write no `.exefs.tsv`. `build_ipa_from_nsp.py` keys the rewrite on `exefs_patch.py`, `DM_EXEFS_PATCHES`, the patch files, and recursive folder listings, and emits a `[RED]` warning when `--exefs-patches` matches zero modules across the build.
- **Check:** `dm/tools/tests/test_exefs_patch.py` tests IPS/IPS32/pchtxt parsing, fail-closed validation, `code_words`, end-to-end `patch_nso.py` rewriting (mod `x18` rewritten, inline data preserved, `.data` writes and `adrp` shifted by `mod_layout`), and `build_ipa_from_nsp.py` option/fingerprint wiring.
- **Found on:** [The Legend of Zelda: Ocarina of Time](../../dm/games/0400486024DEC000/README.md#found-on-this-game) (PR #3158, issue #2294).

## Thread registers

### System register accesses through x18

- **Symptom:** a crash (`sig=11`) in the patch area a few seconds into a run, at an `x18` site's load, with an address a little above a small stale value (`addr=0x33220`, the thread's `K18` slot at `0x33200`), shortly after the game read `tpidr_el0` into `x18`.
- **Cause:** the guest's `x18` lives in the thread slot `K18`, since the Apple kernel may change the register at any instruction, and every `x18` site loads and stores the slot. The system register sites did not: `mrs x18, tpidr_el0` / `tpidrro_el0` put the value in the register only, `msr tpidr_el0, x18` stored the register into `KTLS`, and the gate for `mrs x18, cntpct_el0` / `cntvct_el0` wrote the saved `x18`, which `dm_gate` does not restore. The next `x18` site read whatever `K18` held before. `mrs x18, ctr_el0` stopped the rewrite with an assertion.
- **Fix:** with `x18` as the register, the rewriter copies between thread slots (`site_slot_copy`: `KTLS` or `KTLR` into `K18`, `K18` into `KTLS`, the cache type constant into `K18`), carrying the value in `x15` with `x16` / `x17` for the slot addresses, all saved in the red zone; the value never passes through `x18`. The host's counter gate writes `K18` for a destination of `x18`. The other registers keep their blocks, so every other rewrite is byte-identical: none of 203 modules on hand has one of these instructions.
- **Check:** `test_x18_sysreg.py` checks that no block names `x18`, and runs each block on a thread slot area with unicorn (optional); it fails without the fix.
- **Found on:** [The Hinokami Chronicles 2](../../dm/games/0100AD80208A8000/README.md), update 1.70 with SDK 22.0.0 ([issue #2123](https://github.com/seedds/nxnative/issues/2123)). This build had one `mrs x18, tpidr_el0` at `main+0x23f5ec0`. The reporter played into a battle with their version of the fix. The shared fix still awaits a test on 1.70.

## Jump tables

### Jump tables proved over control flow

- **Symptom:** `jump table <addr>: <reason>` assertion in `patch_nso.py`, the reason being what could not be proved (`the index is not bounded`, `the table base is not a constant`, `a target is not an instruction of the function`, `not a table`, …), or `jump table <addr>: an entry from another function is not proved`.
- **Cause:** offset tables used to be recognized by their shape, one recognizer for each form a game brought (the entries below), each with its own walk back to the bound and the base and its own checks of how control may enter. A shape cannot show a base set on another path, a bound made in another block, or a dispatch through another register whose targets land in this one, and each new form was one more recognizer: Manual Samuel's `and` before its `tbnz` would have been the tenth.
- **Fix:** `dm/tools/jump_solver.py` proves every dispatch of a function (or analysis piece) at once, by forward dataflow over its control flow: `br xD` where `xD` is a constant (the table base or an `adr`) plus an entry loaded by `ldrsw` / `ldrb` / `ldrh` from `[xB, xI …]`, shifted. A register holds constants (addresses from `adrp` / `adr`, numbers from `mov`), a root with a chain of operations (32-bit truncation, `and` with a mask, complement, add), or a tracked stack pointer (`sp + offset`); a root carries its range, the set of its low 12 bits, and narrowed ranges on masked projections of it (including its low 32 bits or a 16-bit mask). A shift right (`lsr`, `ubfx`) makes a new root bounded by the shift, so a 32-bit compare then bounds all of it (ASTRAL CHAIN `main+0x6db104`: `lsr x17,x11,#32; cmp w17,#5`). A guard (`cmp` / `b.cond`, `tst`, `cbz`, `tbz` / `tbnz`) narrows the root, so every register derived from it narrows with it: the bound reaches the index through copies, masks and complements, before or after the test, in the same block or another. Fixed stack slots strictly inside the function's allocated frame (`str` / `stur` / `stp` and matching reloads) keep their values across calls as long as no stack pointer escapes to memory, an unhandled instruction or an unproved call and no overlapping store writes the slot; direct `bl` callees receiving stack pointers are summarized over their CFG (and known no-pointer scalar C99 PLT imports) to prove non-capture and exact written byte ranges, killing only overlapping slots while tracking surviving pointer registers lazily (`('sp?',)`). At a join, registers holding the same chain of one root on each side share one phi root and keep their chains, so a copy stays tied to its source around a loop (Mario + Rabbids Kingdom Battle `subsdk0+0x7340b8`). A loop's joins widen a root after six visits part by part: only the parts that still grow (the range, the low 12 bits, each masked range) become unknown, so a guard on the low 32 bits outlives a growing full range (ASTRAL CHAIN `main+0x6db1a4`). A table's entry is a number too: an index loaded from a byte table is bounded by its own guard (OCTOPATH TRAVELER's movie middleware, `ldrb w10,[x9,x10]; cmp w10,#0xa`). A table's targets become edges and the analysis runs again until no table changes; dispatches through any register count (Manual Samuel's three through `x17`), and a byte or halfword table it cannot bound lands on all its pads. The function's start, the targets of calls inside the range, direct branches from the rest of the module (one scan of the text) and targets of tables in other functions start with every register unknown, and so, in text without unwind entries, does code after a terminator (including a non-returning `bl`) and its alignment padding that nothing reaches (a function an indirect call enters: DRAGON QUEST XI S `main`, 70 MB without unwind entries). A direct `bl` to a callee that provably never returns ends its block ([A call that never returns, read as falling into the next function](#a-call-that-never-returns-read-as-falling-into-the-next-function)). C++ exception landing pads (`nso_code.landing_pads`, from the LSDA of each FDE whose CIE names a personality routine) start with what the calls they catch left, the callee-saved registers kept. A CIE with an LSDA and no personality (`zLR`) points at a runtime's own data: Absolum `main` (.NET NativeAOT) has 85,000 of them, whose bytes read as C++ call-site tables gave counts in the millions and ran the rewrite out of memory. Calls clobber x0–x18 and x30; returns, calls and branches with pointer authentication (`retab`, `blraa`, `braa`, in the Switch 2 SDK) are returns, calls and branches. There are two readings. The first knows the numbers the code writes and gives the control flow. The second reads the `br x18` tables again with those numbers unknown, so that each table's size is what its guards allow however control reaches it (Manual Samuel `main+0x2e8174`: 7 entries by `cmp w18,#6`, where the numbers on the paths the first reading sees reach 2); only a table no guard bounds keeps the first reading's. A number inside page zero is never a table base: Horizon never maps page zero, so no path of a working game carries one to a load. Every target must be an instruction of the function. Halfword tables' landing pads come from the same tables (`half_pads`); byte and halfword tables through `x18` keep their pads wherever their `add` is (`jump_bytes_far` before the solver).
- **Found on:** every form below. It replaced their recognizers and helpers (`jump_offsets`, `jump_adr_offsets`, `jump_masked_pred`, `guarded_run`, `jump_guarded_tail`, `jump_guarded_cfg`, `copied_base`, `table_base`, `forward_table_base`, `check_before_copy`, `guarded_count`, `null_base`, `half_count`) when Manual Samuel needed another form ([#2562](https://github.com/seedds/nxnative/issues/2562), [PR #2695](https://github.com/seedds/nxnative/pull/2695)).
- **Check:** `dm/tools/tests/test_jump_solver.py`: each form with its game's instructions, the refusals, and the driver on synthetic modules. On the newest build of every supported game (457 modules of 150 games, rewritten by the old recognizers and by the solver), 453 rewrite byte-identically and four differ only where the solver proves a halfword table the recognizers left at 65,536 pads: Animal Crossing: New Horizons 3.0.3 `main` (six tables, now 608–929 pads), Pikmin 4 1.1.1 `main` (two, 451 and 562), Tears of the Kingdom 1.4.3 `main+0x680528` (667) and PRAGMATA `main` (three, 417–2,504). Manual Samuel `main` matches the rewrite of PR #2695's own patch. Rewrite time over the corpus: 12,430 s of CPU before, 10,591 s after.
- **Limits:** a `br` it cannot read (an indirect tail call) is taken to leave the function, and code no path, table or landing pad reaches is dead to it, as both are to the rewriter's own sites. A 32-bit compare bounds a 64-bit index only where the upper half is known to be zero.

### A conditional compare guarding a jump table

- **Symptom:** `jump table 46077c: the index reaches 0xffffffff` stops the rewrite.
- **Cause:** the solver discarded the flags from `ccmp w13,#13,#2,ne`. If the comparison is skipped, the literal flags set C and clear Z, so `b.hi` always skips the table. Only a comparison with an unsigned result at or below 13 can reach the load.
- **Fix:** track both the immediate comparison and the fallback flags. For `b.hi` and `b.ls`, refine the index only on the edge the fallback cannot take. The other edge keeps the full incoming range.
- **Found on:** [WORLD OF FINAL FANTASY MAXIMA](../../dm/games/010072000BD32000/README.md) 1.0.1.

### A guard on a wrapping 32-bit jump-table index

- **Symptom:** `jump table 2c0a220: the index reaches 0xffffffffffffffff` stops the rewrite.
- **Cause:** the guard on `sub w10,w14,#1` cannot always be inverted across the wrap. Its fallback creates a root for the narrowed result. Giving that root a 64-bit range let later loop joins and widening lose the proof that the 32-bit write zeroed the upper half of `x10`.
- **Fix:** carry the expression's width to the new root. The existing dataflow follows the copied table base, and the 32-bit compare can bound the full index. A compare on the low half of an index with unknown upper bits still cannot prove the table.
- **Found on:** Timespinner 1.0.0 ([PR #1864](https://github.com/seedds/nxnative/pull/1864)). A full Mac rewrite resolves six dispatches in one function to four targets each.

### A guard on a copy masked wider than 12 bits

- **Symptom:** `jump table 252b78: a target is not an instruction of the function` stops the rewrite.
- **Cause:** the bounds check is on one masked copy of a value, and the index masks the value again: `and w18,w8,#0xffff; cmp w18,#0x10; b.hi; and x18,x8,#0xffff; ldrsw x18,[x14,x18,lsl #2]`. A root constraint previously tracked only its full range, its low 12 bits (`bs`, covering masks `<= 0xfff`) and its low 32 bits (`lo32, hi32`, covering `and #0xffffffff`). A 16-bit mask fell between them, so `_refine` left the root unnarrowed and narrowed only registers holding the checked value; the second mask read the unnarrowed root (`0..0xffff`, 65,536 entries, hitting `MAXN`), and the words past the 17-entry table were not instructions of the analysis piece.
- **Fix:** generalize the root constraint's low-32-bit range to sorted `(mask, lo, hi)` ranges on masked projections of the root (`_mk`, `_mrange`, `_mask_prefix`). Leading `w`/`and` operations collapse to one mask on the root, so a guard narrows `(root & mask)` directly and every later or earlier read of that mask (or a narrower submask, including through phi joins, widening, post-mask offsets, or after the checked register is clobbered) inherits the bound.
- **Check:** `dm/tools/tests/test_jump_solver.py` `test_masked_copy_wider_than_the_low_bits`, `test_masked_range_soundness`, and `test_widening_keeps_the_parts_that_held`.
- **Found on:** DRAGON BALL FighterZ 1.50 (v1703936, SDK 4.5.0, Unreal Engine; [PR #3406](https://github.com/seedds/nxnative/pull/3406)) `main+0x252b78`, in the 34 MB of its `main` without unwind entries: 17 targets, matching the table the recognizers before the [jump solver](#jump-tables-proved-over-control-flow) (PR #2562) proved.

### A jump-table index from the high nibble of a byte

- **Symptom:** `jump table 30e4c0: the index reaches 0xfffffff` stops the rewrite.
- **Cause:** An ordinary `ldrb w2, [x12, #1]` became an unconstrained 32-bit value in the solver. `lsr w18, w2, #4` therefore appeared to produce a 28-bit index. The subsequent `cmp w18, #0xf; b.eq` excludes only 15 and depends on the load having zero-extended the byte.
- **Fix:** Carry the unsigned bounds of ordinary `ldrb` and `ldrh` without writeback. The shift and branch then prove the index is 0–14, and the existing solver checks all 15 target addresses.
- **Found on:** [STAR OCEAN First Departure R](../../dm/games/0100EBF00E702000/README.md#found-on-this-game) 1.0.0, `main+0x30e4c0`.

### A 32-bit jump-table index spilled to the stack

- **Symptom:** `jump table 726afc: the index reaches 0xffffffffffffffff` stops the rewrite.
- **Cause:** a 32-bit write (`subs w4, w8, #1`, zero upper half) is spilled as a 64-bit value (`str x4, [sp, #0x80]`) across calls and reloaded as `ldr x4, [sp, #0x80]` before `cmp w4, #5; b.hi; ldrsw x0, [x17, x4, lsl #2]`. With no stack-slot model, the reload produced an unconstrained 64-bit root whose unknown upper half a 32-bit compare cannot bound.
- **Fix:** track provably local fixed stack slots inside the function's allocated frame (`sub sp, sp, #imm` / pre-decrement) and stack-derived register offsets (`('sp', offset)`, covering `x29` frame pointers uniformly). Reloads preserve the stored value (and its 32-bit width) across calls when no stack pointer escapes to memory, a syscall, an unhandled instruction or an unproved call, no overlapping or indexed stack write invalidates the slot, and the reload is no wider than the store. When a direct `bl` receives stack pointers, `CalleeAnalyzer` summarizes the callee directly from the image (no FDEs required, up to a small instruction/step/depth cap, recognizing standard no-pointer scalar C99 PLT imports such as `sqrtf`) to prove non-capture, balanced returns, no writes outside the callee's own frame, and exact constant-offset written byte ranges `(arg, lo, hi)` (read-only is the empty write set). Only overlapping caller slots are invalidated; surviving pointer registers are tracked lazily (`('sp?',)`) across returns and joins, clearing on overwrite and escaping immediately on read, store, or an unproved call. Targets are never trusted merely because they lie in the function when the upper half remains unproved.
- **Check:** `dm/tools/tests/test_jump_solver.py` `test_spilled_32_bit_index_reloaded_as_64_bit`, `test_stack_slot_soundness_refusals`, `test_bounded_callee_preserves_spilled_index`, and `test_bounded_callee_soundness_refusals`.
- **Found on:** [Sonic Racing: CrossWorlds](../../dm/games/01006E001823C000/README.md#found-on-this-game) 1.41, `main+0x726afc` (6 entries). The loop holding the spill (`[sp, #0x80]`) calls read-only `0x38c5fb0` with `x29 - 0x40` and `x29 - 0x10`, and the slow path calls `sqrtf` at `0x547d260`. The reporter confirmed the fix inside `0x726244`. The next entry covers the remaining entry-state escape. [Issue #3383](https://github.com/seedds/nxnative/issues/3383)

### A call that never returns, read as falling into the next function

- **Symptom:** `jump table <addr>: the index reaches 0xffffffffffffffff` in a function that starts right after another function's last instruction, a `bl` to a function that never returns, though its index is spilled and reloaded inside its own frame ([A 32-bit jump-table index spilled to the stack](#a-32-bit-jump-table-index-spilled-to-the-stack)).
- **Cause:** the solver gave every `bl` a successor at the next instruction. When a function ends with a call that never returns (an assertion or fatal-error reporter: `stp x29, x30, [sp, #-0x10]!; ...; bl <report>; b .; udf`), the next instruction is the next function's entry, so the first function's state flowed into it and joined with the entry's clean state. A state whose stack pointer had escaped in the first function made the second one's entry escaped as well, so no stack slot of its frame was tracked and the 64-bit reload of the spilled index was unbounded.
- **Fix:** `CalleeAnalyzer.noreturn` (shared across a module's `solve_fn` calls in `patch_nso.py` and cached for both returning and non-returning callees) walks every path of a direct `bl`'s callee (bounded by `CALLEE_INSNS` per callee, `CALLEE_STEPS` in all and `CALLEE_DEPTH` nested calls). A fast pass walks the callee's own CFG without descending into unproved `bl`s, proving self-loop/trap reporters immediately (even when an inner logger exceeds `CALLEE_INSNS`) and rejecting `bl`-free returning callees at once; only when every returning path crosses an unproved `bl` does a second pass test deferred `bl`s locally (an inner budget cap treats that inner `bl` as returning rather than aborting the outer proof). The callee never returns when no path reaches a `ret`, a `br` or control the walk cannot follow, and every path ends in a closed loop (`b .` or a cycle with no exit), a trap (`brk` / `udf` / `hlt`, not at the callee's first instruction: zero fill or padding is no function), a direct `bl` to another such callee, or the PLT stub of a C / C++ ABI import that never returns (`abort`, `exit`, `__cxa_throw`, `std::terminate` and the like). Such a `bl` ends its block: its C++ exception landing pads still get the post-call state, and the rewriter still rewrites the call itself. In text without unwind entries (`unwound=False`), `Function.starts` treats a non-returning `bl` as a terminator before alignment padding so indirect-only functions after it still start cleanly, without seeding unpadded dead intra-function blocks after unannotated fatal calls.
- **Check:** `dm/tools/tests/test_jump_solver.py` `test_a_call_that_never_returns_ends_the_block`, `test_dead_code_after_unannotated_noreturn_does_not_poison_table`, `test_noreturn_call_still_feeds_exception_landing_pad`, `test_callees_that_end_the_block`, and `test_callees_that_may_return_keep_the_fall_through`.
- **Found on:** [Sonic Racing: CrossWorlds](../../dm/games/01006E001823C000/README.md#found-on-this-game) 1.41, `main+0x726afc`. The function at `0x726244` follows `0x726240: bl 0x103840` (a fatal reporter that calls `0xc20` and loops on `b 0x103864`) and is entered by `bl` from `0x724dd8` and `0x8c6598`. [Issue #3383](https://github.com/seedds/nxnative/issues/3383) [PR #3496](https://github.com/seedds/nxnative/pull/3496)

### Offset jump tables through x18 read at rewrite time

- **Symptom:** `jump table <addr>` assertion in `patch_nso.py`, in a Unity / IL2CPP `main`.
- **Cause:** the compiler used `x18` for jump-table shapes other than the ones the rewriter knew. One of them is an offset table: `ldrsw x18, [xB, x18, lsl #2]; add x18, x18, xB; br x18`. (The same `main` also uses `x18` for an indirect call and an `alloca`: see [Indirect calls through x18](#indirect-calls-through-x18) and [Stack pointer writes through x18](#stack-pointer-writes-through-x18).)
- **Fix:** the rewriter reads the offset table's targets at rewrite time (`site_br_tab` in `patch_nso.py`).
- **Found on:** [Fire Emblem Engage](../../dm/games/0100A6301214E000/README.md) `main`: 7 jump tables (beside 1 call and 1 `sp` write).
- **Check:** [Super Mario Bros. Wonder](../../dm/games/010015100B514000/README.md)'s output stays byte-identical.

### Offset jump tables with the bounds check on another register

- **Symptom:** `jump table <addr>` assertion in `patch_nso.py`, in a `subsdk`.
- **Cause:** the offset-table form `ldrsw x18, [xB, xI, lsl #2]; add x18, x18, xB; br x18` with the bounds check on another register: the index in `w0` (`sub w0, w18, #0xd1; cmp w0, #0x31`), a copy (`cmp w21, #7; …; mov w18, w21`) or a masked copy (`and w16, w18, #0x3f; cmp w16, #0xe; …; and x18, x18, #0x3f`). The entry may also be loaded into another register, with only the `add` writing `x18` (Cuphead, Unity 2017.4: `cmp w17, #7; ldrsw x17, [x15, x17, lsl #2]; add x18, x17, x15`).
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): the copy shares the checked value's root, and the masked copy is the same `and` of the same root.
- **Found on:** [The Legend of Zelda: Link's Awakening](../../dm/games/01006BB00C6F0000/README.md) (GLSLC and movie modules); [Cuphead](../../dm/games/0100A5C00D162000/README.md) (the entry loaded into another register).
- **Check:** [Fire Emblem Engage](../../dm/games/0100A6301214E000/README.md)'s output stayed byte-identical.

### Index copied before the bounds check

- **Symptom:** `jump table <addr>` assertion where the index is a copy made before the check (`mov w0,w18`, then 41 instructions holding two other jump tables on `x0`, then `cmp w18,#4; b.hi; ldrsw x18,[x11,x0,lsl #2]; add x18,x18,x11; br x18`).
- **Cause:** every other form follows copies made after the bounds check.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): the `mov` makes `w0` the same value as `w18`, so the compare of `w18` narrows the index, however far apart the two are.
- **Found on:** [DRAGON QUEST XI S: Echoes of an Elusive Age – Definitive Edition](../../dm/games/01006C300E9F0000/README.md) `main+0x2dd8cd0`; [Mario + Rabbids Kingdom Battle](../../dm/games/010067300059A000/README.md) `subsdk0+0x7340b8`, whose copy is 71 instructions before the load, across two switches preserving both registers (beyond the former 64-instruction limit).
- **Note:** before fixing one site, a census of all of them saves a run per site: a copy of `patch_nso.py` whose assert prints and continues found this one alone among the 25,508 `x18` sites. That `main` has no unwind entries for its first 70 MB, so the rewriter disassembles them as one function and takes 6 minutes (see [Long functions analysed in pieces](#long-functions-analysed-in-pieces)).

### 64-bit bounds check of the index

- **Symptom:** `jump table <addr>` assertion in `patch_nso.py` on an offset table whose index is checked with a 64-bit compare (`cmp x22, #0x10; …; b.hi; adrp x18 + add x18; mov x0, x18; ldrsw x18, [x0, x22, lsl #2]; add x18, x18, x0; br x18`).
- **Cause:** `jump_offsets` took only a 32-bit `cmp wI, #N` as the bounds check. A 64-bit compare bounds the index as well (the load uses the whole `xI`); here the table base also reaches the load through a copy, so only the far-base pass reads it.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow), which takes a compare of either width on what it compares: a 64-bit one bounds the whole index.
- **Found on:** [OCTOPATH TRAVELER](../../dm/games/010057D006492000/README.md) `main+0x1676f58` (1.0.5), the only such site in that `main`.

### Index zero-extended after a 32-bit bounds check

- **Symptom:** `jump table <addr>` assertion in `patch_nso.py` where the index is made with a 64-bit `and` by `0xffffffff` after the check (`cmp w8, #4; b.hi; and x18, x8, #0xffffffff; ldrsw x18, [x16, x18, lsl #2]; add x18, x18, x16; br x18`).
- **Cause:** `jump_offsets` took the `and` as a mask and looked for the same mask on the checked register, which has none, so no form matched.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): the `and` with `0xffffffff` reads the low 32 bits the 32-bit compare narrowed, N + 1 entries.
- **Found on:** Mario Tennis Aces (0100BDE00862A000) `main+0x35837c` (1.0.0), a five-entry table whose targets all lie in the function ([PR #778](https://github.com/seedds/nxnative/pull/778)). The contributor reported that `main`, `subsdk0` and `sdk` rewrite with zero-extension recognition; gameplay validation remains open.

### Guarded dispatch tails

- **Symptom:** `jump table <addr>` assertion in `patch_nso.py` on an offset table whose bound comes from a bit test, a complemented or zero-extended mask, a mask whose highest value branches away (`and w18, w17, #7; cmp w18, #7; b.eq`), or a `cmp` more than 16 instructions before the `br`.
- **Cause:** each form needs its own reading of the guard, and each used to have its own recognizer with its own copy of the proof around it.
- **Fix:** now the [jump solver](#jump-tables-proved-over-control-flow), which needs no parser of the run. Before it: one parser of the run, `guarded_run`, and one recognizer, `jump_guarded_tail`, tried after every other form. The guard and the index are on one straight run to the `br` (at most 32 instructions): `guard; …; [and xI, xS, #M; …;] ldrsw xE, [xB, xI, lsl #2]; …; add x18, xE, xB; …; br x18`. The guard gives the entries: `cmp wI, #N; b.hi` on the index itself (N + 1, [far compare](#bounds-check-further-back-than-16-instructions)); `and wI, wS, #M; cmp wI, #M; b.eq` (M, the run starting at the `and`, [masked bases on other paths](#masked-dispatches-sharing-bases-across-control-flow-paths)); `cmp wS, #N; b.hi` with `M = 0xffffffff` (N + 1, [zero-extended](#index-zero-extended-after-a-32-bit-bounds-check)); `tst wS, #M; b.eq; mvn wS, wS` (M, [complemented](#zero-guarded-complemented-jump-table-index)); `tbnz wS, #B` with `M = 2^(B+1) - 1` (2^B, [bit test](#bit-test-bounded-masked-jump-table-index)), before the mask or after it ([bit test after the mask](#bit-test-after-the-mask)). The mask may be the 32-bit `and wI, wS, #M`, which zero-extends into `xI`. One proof covers them: no gap in the run, the guard's branch leaves it, no other control flow or trap in it, the source unchanged up to the mask, the index up to the load, the entry and base up to the add, `x18` up to the `br`. The table base is found by `copied_base` (`adrp` + `add`, then only register copies, in address order). Every target must be a decoded instruction of the function outside the run. No direct branch of the function or jump table resolved so far may land past the guard; after every function, tables resolved later and direct branches from anywhere in the module are checked against each run (`branch past a guard`, `jump table past a guard`). Where `copied_base` finds no base, `jump_guarded_cfg` proves it over the control flow ([below](#masked-dispatches-sharing-bases-across-control-flow-paths)).
- **Found on:** the forms' entries; first on Mario Tennis Aces and Return of the Obra Dinn as two recognizers, merged when ULTRA STREET FIGHTER II brought two more forms ([#960](https://github.com/seedds/nxnative/issues/960), [PR #2108](https://github.com/seedds/nxnative/pull/2108)).
- **Check:** `dm/tools/tests/test_jump_solver.py` has each form.

### Bit-test bounded masked jump-table index

- **Symptom:** `jump table 590ee8` assertion in `patch_nso.py` on ULTRA STREET FIGHTER II: The Final Challengers 1.1.1 (SDK 1.3.1).
- **Cause:** `tbnz w17, #3, next; and x18, x17, #0xf; ldrsw x18, [x13, x18, lsl #2]; add x18, x18, x13; br x18` bounds the index without a compare: on the fall-through bit 3 is clear and the mask removes every higher bit, so 8 entries, not the 16 the mask allows. The base `x13` is built by `adrp` + `add` before two loops around the dispatch, whose back edges land before the guard.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): the `tbnz` narrows the low bits of `w17`, and the mask is of the same root: 8 entries.
- **Found on:** [ULTRA STREET FIGHTER II: The Final Challengers](../../dm/games/01007330027EE000/README.md) 1.1.1, `main` build `8726f5e816b001b2af588df35996c4c0`, `main+0x590ee8` (reported with a first matcher by PikaMan80 in [#960](https://github.com/seedds/nxnative/issues/960), then landed in `7b5d631` after [PR #2108](https://github.com/seedds/nxnative/pull/2108)).

### Bit test after the mask

- **Symptom:** `jump table <addr>` assertion in `patch_nso.py` on an offset table whose index is masked before a bit test of the mask's source, with no compare (`and w13, w17, #7; tbnz w17, #2, exit; ldrsw x13, [x14, x13, lsl #2]; add x18, x13, x14; …; br x18`).
- **Cause:** the [bit-test form](#bit-test-bounded-masked-jump-table-index) of guarded dispatch tails looked for the `tbnz` only before the mask, and for the mask only as a 64-bit `and xI`. On the fall-through bit 2 of `w17` is clear, so the index is 0 to 3. Manual Samuel's function holds four such dispatches (three through `x17`), each with a 4-entry table 16 bytes after the one before, so the mask's 8 entries would read the next table, or code outside the function.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): the test narrows `w17`'s root after the mask was taken from it, and the mask follows. The base `x14` is a constant on every path into the load (the `b.lt` onto the `and` and the dispatch's own table re-entering there come after its `adrp` + `add`), and the three `x17` dispatches beside it are proved with it, so their targets are edges too.
- **Found on:** Manual Samuel (`0100748009A28000`) 1.0.0, `main` build `ef0161e4ed3c2947b3fe8c3d200107ce`, `main+0x6d9d44`, 4 entries (reported with a working matcher by TheLowbar in [#2562](https://github.com/seedds/nxnative/issues/2562); [PR #2695](https://github.com/seedds/nxnative/pull/2695)). `main`, `sdk` and `subsdk0` rewrite; `main` comes out byte-identical to a rewrite with the reporter's matcher, with which the game plays at 60 fps on an iPhone 15 Pro Max. There is no profile for this title yet.

### Bounds check further back than 16 instructions

- **Symptom:** `jump table 63607c` assertion in `patch_nso.py` on ULTRA STREET FIGHTER II: The Final Challengers 1.1.1.
- **Cause:** an ordinary `cmp w18, #0x11; b.hi; adrp x0 + add x0; mov w9, #1; ldrsw x18, [x0, x18, lsl #2]`, then nine constants moved into registers around the `add x18, x18, x0` before the `br x18`: the `cmp` is 24 instructions before the `br`, and `jump_offsets` searches 16.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow), which has no window.
- **Found on:** ULTRA STREET FIGHTER II: The Final Challengers 1.1.1 `main+0x63607c`, 18 entries. [#960](https://github.com/seedds/nxnative/issues/960) names `main+0x7d3000` for a long-context dispatch; in 1.1.1 that address is a function's epilogue, and this is the only other table the rewriter stopped at.

### Index masked in the block that branches to the dispatch

- **Symptom:** `jump table <addr>` assertion in a Unity / IL2CPP `main` whose dispatch checks a fresh mask of another register than the one it indexes with.
- **Cause:** the dispatch block masks the source again for its bounds check, while the index register was masked from the same source in the block that branches to it: `and x6,x17,#0x7ff; ubfx w18,w17,#0xb,#2; cbz w18,L`, then `L: and w18,w17,#0x7ff; cmp w18,#3; b.hi; ldrsw x18,[x27,x6,lsl #2]; add x18,x18,x27; br x18`, with the base `x27` from an `adrp` + `add` about 1,500 instructions back. A sibling builds its base inside the block and moves registers before the `br` (`adrp x24` + `add`, a `mov`, the load and the add, then 10 register moves). No copy links the two registers, so `jump_offsets` and `check_before_copy` find no check.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): both masks are of the same root (`w17`), so the compare of `w18` narrows `x6` too; a narrower mask in the predecessor is bounded as well, a wider one is not.
- **Guards (resolved):** direct calls and resolved jump tables must not enter between a predecessor's mask and its branch, since that bypasses the index assignment; direct calls into the dispatch are refused too. Undecodable words break either straight-line run, and table targets must be decoded instruction addresses, not just aligned addresses inside the function. The base uses `copied_base`, which follows `adrp` + `add` and register copies while rejecting 32-bit writes that destroy a 64-bit base.
- **Found on:** FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition 1.0.0 (Unity 2018.4.2f1, SDK 8.2.1) `main+0x2d103cc` and `+0x2d10590`, in one function; the same form in its update 1.0.3.

### Zero-guarded complemented jump-table index

- **Symptom:** `jump table 6eea88` or `jump table 6eeac0` assertion in `patch_nso.py` on Return of the Obra Dinn 1.0.1.
- **Cause:** Unity's IL2CPP output uses `tst w15,#7; b.eq exit; mvn w15,w15; and x15,x15,#7; ldrsw x15,[xB,x15,lsl #2]; add x18,x15,xB; br x18`. The zero test excludes one masked value before complementing it: the reachable indices are 0–6, so the table holds seven entries. Treating the `tst` immediate as a `cmp` bound reads an eighth word from the next table, introducing a target the guest cannot reach through this dispatch.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): `tst`/`b.eq` removes the low-bit patterns 000, the complement and the mask then give 0–6, computed exactly from the low 12 bits.
- **Found on:** [Return of the Obra Dinn](../../dm/games/010032E00E6E2000/README.md) 1.0.1 (`main` build `9e93a6566aaa27418dd2435d8d5dffe5`), two dispatches in the function at `main+0x6ee8c0`.
- **Check:** the extracted update's two sites resolve to seven targets each; gameplay validation is recorded in the game note.

### Offset table base set far back in the function

- **Symptom:** `jump table <addr>` assertion on an offset table whose base was set far back (`cmp w18,#5; b.hi; ldrsw x18,[x24,x18,lsl #2]; add x18,x18,x24; br x18`).
- **Cause:** the function's first block loads six table bases with `adrp` + `add` into registers that its loop keeps (`x24` 441 instructions before this load), and a later block one more (`x3`, 549 before the load at `+0x6db70c`); `jump_offsets` follows the base's writer chain 256 instructions back. The function-wide search that `jump_adr_offsets` uses for a hoisted base (the one `adrp` + `add` pair that fits) found two for `x3`, the other a local table of a `br x17` further on.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): the bases are constants carried around the loop on every path, however far back they were set.
- **Found on:** ASTRAL CHAIN 1.0.1 (SDK 6) `main+0x6db4a0`: three of that `main`'s five `br x18` sites need it.
- **Check:** modules that rewrote before come out the same (Tears of the Kingdom, Age of Calamity, Cuphead, DARK SOULS: REMASTERED, Luigi's Mansion 3 and Metroid Dread `main`s: byte-identical).

### Far table base passed through other registers

- **Symptom:** `jump table <addr>` assertion on an offset table whose base was set far back and moved through other registers (`ldrb w18,[x14]; sub w18,w18,#1; cmp w18,#6; b.hi; ldrsw x18,[x7,x18,lsl #2]; add x18,x18,x7; br x18`).
- **Cause:** `x7` is built by `adrp` + `add` 688 instructions before, then parked in `x30` around a loop (`mov x30,x7` … `mov x7,x30`), so the far chain meets a `mov` and stops; the function-wide search finds a second `adrp x7` + `add` pair (another table further on) whose seven targets also lie in the function.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): a copy carries the constant.
- **Found on:** [Super Smash Bros. Ultimate](../../dm/games/01006A800016E000/README.md) 13.0.5 (SDK 8.2.1) `main+0x2b74458`: that `main`'s only unhandled site.
- **Check:** [Mario Kart 8 Deluxe](../../dm/games/0100152000022000/README.md)'s three modules and Smash's `sdk` and movie module come out byte-identical.

### Offset table base initialized after the dispatch

- **Symptom:** `jump table ae95f8` assertion in `patch_nso.py` while rewriting Blasphemous 1.0.8.
- **Cause:** the function enters an initialization block later in address order, then branches backward to `cmp w18,#9; b.hi; ldrsw x18,[x17,x18,lsl #2]; add x18,x18,x17; br x18`. The `adrp x17` / `add x17,x17,#lo` pair is after the dispatch, so the backward writer searches find no base.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): the base reaches the load over the backward branch.
- **Found on:** [Blasphemous](../../dm/games/0100698009C6E000/README.md), `main+0xae95f8`, ten table-relative targets.
- **Check:** the extracted function resolves to the ten targets read directly from its table.

### Masked dispatches sharing bases across control-flow paths

- **Symptom:** `jump table <addr>` assertion in `patch_nso.py` where a guarded dispatch's table base is set later in address order and other loops reuse that register for their own tables.
- **Cause:** `copied_base` walks the base's writers back in address order, which says nothing about which writer reaches the load on another path: there is none before Tied Together's first loop, whose base is set in a block after it that branches back, and a nearby writer can belong to another loop's table.
- **Fix:** now the [jump solver](#jump-tables-proved-over-control-flow), which carries every register over the control flow. Before it, where every other form failed, `jump_guarded_cfg` proved the bases over the control flow. Every `br` in the function (or analysis piece) must be a [guarded run](#guarded-dispatch-tails); each run's base is a straight-line `adrp` + `add` candidate whose table decodes to instructions of the function, the one `copied_base` names or else the only one (or the one whose targets a recognizer already resolved). Constant propagation of the base registers, from unknown values at the function's start, at the targets of tables resolved elsewhere and at direct branches from elsewhere, must bring each candidate to its load on every reachable path. Edges into a run past its first instruction, calls, traps, writes of `x30` and undecoded words refuse the proof. During the scan it sees the tables resolved so far; afterwards the driver proves each such function again with every table and with the direct branches from the rest of the module, taken from the same scan that checks guarded runs and windows (`jump table <addr>: an entry from elsewhere is not proved`). An entry before a complete base initialization is fine; one between the `adrp` and the load, or at a run's compare, is not.
- **Found on:** Tied Together (`0100B6D00C2DE000`) 1.0.2, from a provisional profile ([PR #1937](https://github.com/seedds/nxnative/pull/1937)): `and w18, w17, #7; cmp w18, #7; b.eq`, 7 entries. The game has no profile here.
- **Check:** `dm/tools/tests/test_jump_solver.py` (the `b.eq` form, bases set later, entries from elsewhere).

### A table base register that another loop holds a small constant in

- **Symptom:** `AssertionError: jump table 59dc90` in `patch_nso.py` on Cuphead 1.3.7 `main`, a build its profile names, since e5620b1a.
- **Cause:** the function interleaves four dispatch loops that share registers. `x12` is the base of one (`adrp x12` + `add x12,x12,#0xa54` at `+0x59dba4`) and the constant 1 of another (`mov w12,#1` at `+0x59dbdc`, in a block that leaves by `b` to its own dispatch); only the value of `w8` keeps the paths apart. `jump_offsets` walks the base's writers back in address order. Since e5620b1a it sees a write of `wN` as a write of the base (correctly), so the walk met the `mov` first and gave up, and no later form takes the site.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): a number inside page zero is never a table base. Before it: general (`patch_nso.py` `null_base`): before the walk had found the base's `add`, a write of a constant that puts the table inside page zero (`mov` of an immediate or of `wzr` / `xzr`, the constant plus 4 bytes an entry at most 0x1000) was passed. Horizon never maps page zero, so the load would fault through that value on the console too: no path of a working game carries it to the load. Any other writer still ends the chain, and a constant between the `adrp` and the `add` is the base's own input.
- **Found on:** [Cuphead](../../dm/games/0100A5C00D162000/README.md) 1.3.7 `main+0x59dc90` (GitHub issue #1532). Its ten targets are instructions of the function, and three of them are the same as those of the two sibling tables in `x15` and `x17` that the rewriter already took.
- **Check:** `dm/tools/tests/test_jump_solver.py` `test_page_zero_numbers_are_no_base`.

### Offset tables relative to an adr

- **Symptom:** `jump table <addr>` assertion, entries relative to an `adr`.
- **Cause:** `cmp wI, #N; b.hi; …; adr x18, #L; ldrsw xE, [xT, xI, lsl #2]; add x18, x18, xE; br x18`: target = L + entry, not table + entry.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow): the constant added to the entry is the `adr`, the table base another constant.
- **Found on:** [The Legend of Zelda: Tears of the Kingdom](../../dm/games/0100F2C0115B6000/README.md) `main+0x393bb0` and others.

### ADR-relative jump tables with 64-bit bounds

- **Symptom:** `AssertionError: jump table 30ee50c` while rewriting an ADR-relative dispatch with `cmp x9,#4`.
- **Cause:** `jump_adr_offsets` recognized only 32-bit bounds comparisons, although a comparison of the full 64-bit index also bounds the table. Its backward copy tracking could also retain a destination whose old value had been overwritten.
- **Fix:** the [jump solver](#jump-tables-proved-over-control-flow), which takes either width and sees every write.
- **Found on:** [DRAGON QUEST I & II HD-2D Remake](../../dm/games/0100D7C01F254000/README.md), `main+0x30ee50c` (five targets).
- **Check:** `dm/tools/tests/test_jump_solver.py` `test_64_bit_compare_and_32_bit_values`.
- **Resolved:** the recognizer assumed the comparison had an effective unsigned bounds guard without checking the branch or the flags; it checks both now ([A compare that guards nothing taken as a jump table's bound](#a-compare-that-guards-nothing-taken-as-a-jump-tables-bound)). This game's actual dispatch has `b.hi` with unchanged flags. The [jump solver](#jump-tables-proved-over-control-flow) proves every path into it.

### Vector registers read as writes of the jump-table index

- **Symptom:** `AssertionError: jump table 3ce6c` while rewriting `main`, on an ADR-relative dispatch that the existing form describes: `ldrb w0, [x18, #5]; cmp w0, #5; b.hi; ldr s0, [sp, #8]; ldr s1, [x18, #0xc]; adr x18, #L; ldrsw x1, [x17, x0, lsl #2]; add x18, x18, x1; br x18`.
- **Cause:** the backward walk from the load to the bounds check refuses the site when an instruction writes the index. It named each written register `'w' + name[1:]`, so `ldr s0` became a write of `w0`, the index, and `jump_adr_offsets` gave up. `half_count`, `check_before_copy` and the masked form of `jump_offsets` had the same test. It also failed the other way: capstone's `reg_name` calls x30 `lr` and x29 `fp`, so a real write of an index in either went unseen. The complemented-index recognizer (now part of `jump_guarded_tail`) missed those writes too.
- **Fix:** now the [jump solver](#jump-tables-proved-over-control-flow), which reads only general-purpose registers, `lr` and `fp` as x30 and x29. Before it, all of them asked `written_w`.
- **Found on:** Tomodachi Life: Living the Dream (`010051F0207B2000`) 1.0.0, `main+0x3ce6c` (six targets, table at `main+0x2a5967c`), by the pull request's author: with the fix the game rewrites, packs as a Mac app from a provisional profile and boots to its first screen. The other forms were found by reading the code and shown on synthetic sites.
- **Check:** `dm/tools/tests/test_jump_solver.py` `test_writes_between_the_check_and_the_load`.

### Overwritten jump-table indices and bases taken as unchanged

- **Symptom:** no failure seen on a game. The rewriter could read a jump table with the wrong size or base, so a case's target or landing pad would be missing or wrong. In the other direction, a halfword table whose base is in x30 got all 65,536 landing pads (`J` rows with 65536 in `main.sites.tsv`), which only makes the patch area larger.
- **Cause:** `jump_offsets` and `half_count` followed `mov w9,w0` as a copy into the index but kept `w9` as the index too, so `cmp w9,#4` before the copy counted as its check. The table-base writer chains and `jump_adr_offsets`' search for the `adr` compared written names with `xN`, so a write of `wN`, which replaces the register as well, went unseen, as did `lr` and `fp`. A compare of `xN` counted as a write there.
- **Fix:** now the [jump solver](#jump-tables-proved-over-control-flow), where a copy shares its value and a write replaces it. Before it, a copy replaced the index, as `jump_adr_offsets` already did. Those searches ask `writes_reg`, which sees either width and the `lr` / `fp` names and leaves compares out. `jump_offsets` also refuses a site whose index is written after its check, such as `add w18,w18,#1`, or a caller-saved index across a call. A write that keeps the value, such as `sxtw x0,w0`, is refused too: no game on the drive has one, and a refusal stops the rewrite with a `jump table` assertion instead of reading the table wrongly.
- **Found on:** reading the code while fixing [Vector registers read as writes of the jump-table index](#vector-registers-read-as-writes-of-the-jump-table-index). Of the 51 `main`s that rewrote in a comparison of old and new, only [Absolum](../../dm/games/0100A83022A22000/README.md)'s changed: its four tables at `main+0x1ed2dc`, `+0x1ed4fc`, `+0x1ed71c` and `+0x1ed8cc`, based in x30, went from 65,536 pads to 445, 373, 301 and 257, each its table's largest entry + 1, and the patch area from 3.7 MB to 570 KB.
- **Check:** `dm/tools/tests/test_jump_solver.py` (writes between the check and the load, base clobbers).

### A compare that guards nothing taken as a jump table's bound

- **Symptom:** no failure seen on a game. `jump_offsets` and `jump_adr_offsets` could read a table with the wrong size and report nothing: on a synthetic site with a second compare between the real check and the load (`cmp w18,#4; b.hi exit; cmp w18,#1; ldrsw x18,[x4,x18,lsl #2]`) they returned 2 targets where the check allows 5, so three cases had no landing pad.
- **Cause:** the walk back from the table load took the nearest `cmp` of the index as the bounds check without looking at what acts on it. A compare bounds the index only through the branch that follows it.
- **Fix:** now the [jump solver](#jump-tables-proved-over-control-flow), where only a branch on the compare's flags narrows anything, on each of its two edges. Before it, `guarded_count` (`patch_nso.py`) took a compare only when, between it and the load, the first branch on an unsigned condition comes with the compare's flags still in place (no instruction that sets them and no call in between; a store, or a `cbz`, changes nothing): `b.hi` out of the dispatch gives N + 1 entries and `b.hs` / `b.cs` gives N, which had been read as N + 1; `b.ls` or `b.lo` / `b.cc` into the dispatch counts the same way when the instruction before its target is a `b`, `br` or `ret`, so the failed check does not fall into it. A compare with no such branch only sets the flags, and the walk goes on to the check before it. With none the site is refused, goes on to the other recognizers and ends in the `jump table` assertion, as before for a site with no compare. `half_count` keeps its own form (`b.hi`, `b.hs` or `b.cs` right after the compare).
- **Found on:** reading the code (GitHub issue #977). Of the 27 modules of 6 games rewritten before and after ([Super Smash Bros. Ultimate](../../dm/games/01006A800016E000/README.md) 13.0.5, [Super Mario Bros. Wonder](../../dm/games/010015100B514000/README.md), [Pokémon Legends: Z-A](../../dm/games/0100F43008C44000/README.md), [Pokémon Pokopia](../../dm/games/0400A3A01EE4C000/README.md), [Mario Kart World](../../dm/games/0400C3F00006E000/README.md), [The Legend of Zelda: Ocarina of Time](../../dm/games/0400486024DEC000/README.md)), 165 sites reach these recognizers with a compare, all in Smash's `main`, `rtld` and `subsdk0`: every one is `cmp; b.hi` on the way to the load, one with a store between the two (`main+0x39be740`), so none is refused or resized.
- **Check:** `dm/tools/tests/test_jump_solver.py` `test_the_branch_that_acts_on_the_compare_decides` and `test_b_ls_into_the_dispatch`.
- **Open:** no module with `b.hs`, or with a branch into the dispatch, was on the drive, so those two forms are tested synthetically only.

### Byte tables indexed by x30 (capstone register names)

- **Symptom:** `jump table <addr>` assertion on a byte table indexed by x30 (`adr x18, #L; ldrb w30, [x14, x12]; add x18, x18, x30, lsl #2; br x18`).
- **Cause:** capstone names x30 `lr` (and x29 `fp`), so the index register looked like no register and the `ldrb` never matched.
- **Fix:** the byte / halfword table check maps those names back to 30 / 29.
- **Found on:** [Hyrule Warriors: Age of Calamity](../../dm/games/01002B00111A2000/README.md) `main+0x138216c`.

### Byte tables whose add is far from the br

- **Symptom:** `jump table <addr>` assertion on a byte table whose `add` is far from the `br` (`adr x18,#L; ldrb w0,[x17,x15]; add x18,x18,x0,lsl #2`, then 17 register moves before `br x18`).
- **Cause:** the byte / halfword search looked 16 instructions back.
- **Fix:** `jump_bytes_far` looks 32 back, requires that nothing writes x18 between the `add` and the `br`, and runs only when every other form has failed, so sites that rewrote before come out the same.
- **Found on:** [Octopath Traveler 0](../../dm/games/01005270232F2000/README.md) `main+0x37f9bc8`: one of the 12 `br x18` sites in this `main`.
- **Note:** a census of all the `br x18` sites first (each shape within 16 / 32 / 48 instructions) saves a 12-minute rewrite per site.

### Indirect calls through x18

- **Symptom:** `jump table <addr>` assertion in `patch_nso.py`, in a Unity / IL2CPP `main`, at a `blr x18`.
- **Cause:** the compiler made an indirect call through `x18` (`blr x18`).
- **Fix:** the rewriter calls through `x16` with the original return address, so C++ unwinding still finds its frames (`site_blr`).
- **Found on:** [Fire Emblem Engage](../../dm/games/0100A6301214E000/README.md) `main`: 1 call (beside 7 jump tables and 1 `sp` write).
- **Check:** [Super Mario Bros. Wonder](../../dm/games/010015100B514000/README.md)'s output stays byte-identical.

### Indirect tail calls through x18 in IL2CPP thunks

- **Symptom:** `jump table <addr>` assertion on a `br x18` with no table in front of it.
- **Cause:** not a jump table but an indirect tail call: an IL2CPP thunk loads the method pointer with `ldr x18, [x0, #0x18]`, moves its stack arguments with every other scratch register (`ldr x16, [sp]`, `ldp x17, x15, [sp, #8]`, …) and ends with `br x18`.
- **Fix:** when neither table form is found, the last write of `x18` is a plain load and the `br` ends the function, it becomes `x16 = guest x18; br x16` (`tail_call` / `site_br_call`; at a call `x16` / `x17` are free, as for `blr x18`). It is tried only where the rewriter used to stop.
- **Found on:** [Ace Attorney Investigations Collection](../../dm/games/010005501E68C000/README.md) (Unity 2022.3 IL2CPP): `main+0x1d271bc` and `+0x204ebec`.
- **Check:** every module the rewriter accepted before comes out byte-identical.

### Compare and swap of a register pair that is x18, x19

- **Symptom:** `RuntimeError: subst fail <addr> caspal x18, x19, x4, x5, [x16]` in `patch_nso.py` (`subst`, from `site_plain`).
- **Cause:** `casp`, `caspa`, `caspl` and `caspal` take the compare pair (Rs) and the new-value pair (Rt) as an even register and the next one. `subst` renames `x18` alone, and `xS, x19` is no pair, so no encoding disassembles as the original with `x18` replaced.
- **Fix:** `site_casp`, chosen by `casp_pair18` (the encoding, either pair at `x18`) before `site_plain`, moves the pair to a free even pair `P, P + 1`: `P` is loaded from the slot K18 and `P + 1` copied from `x19`, and the instruction runs with the pair renamed. The instruction writes the compare pair with the memory's old value, so for a compare pair `P` then goes back to the slot and `P + 1` to `x19`; a new-value pair is only read. The memory access is still the one instruction, so it stays atomic. `P`, `P + 1` and the slot address's register are saved below `sp` and restored. A base register `x18` is a single field, which `subst` renames as before.
- **Found on:** [Sonic Frontiers Definitive Edition](../../dm/games/0400921025B32000/README.md) `main+0x19ce5c4`, in a 128-bit compare and swap loop: the only one of the 18,315 `x18` sites in `main` that `subst` cannot rename.
- **Check:** `test_x18_casp.py` checks that no block names `x18` and keeps one `casp`, and runs the blocks with unicorn (optional): a swap that succeeds and one that fails with the compare pair at `x18`, a new-value pair at `x18`, and a 32-bit pair, whose writes clear the upper halves. A module without such an instruction takes no new path: the rewriter stopped on every one before.

### Unframed pointer tail calls followed by compiler padding

- **Symptom:** `AssertionError: jump table d29e68` while rewriting Moving Out 2 1.3.315, `jump table 478a7b4` on Hello Kitty Island Adventure 2.17.2 (`4a521d4` in 3.0.0), or `jump table 9e84f54: not a table` on Dungeons 4 v1.11.
- **Cause:** Moving Out 2 loads its method pointer with `ldp x18,x17,[x17,#0x138]`, moves caller stack arguments and ends with `br x18`, followed by one `udf #0` padding word before the next unwind entry. The terminal-tail rule accepted only `ldr` and required the branch to be the last decoded instruction. Hello Kitty Island Adventure has the same unframed thunk shape with `ldr x18,[x0,#0x18]` and two trailing `nop` words; the padded-tail rule initially accepted only `udf #0`. Dungeons 4 (`main+0x9e84f10..0x9e84f60`) has the same unframed `ldr x18,[x0,#0x18]` + `nop` padding shape, copying a 1-byte stack argument with `ldrb`/`strb`, which `tail_call_padded`'s straight-line allowlist omitted (allowing `ldrh`, `ldr`, `ldp`, `str`, `stp` only).
- **Fix:** accept a plain paired pointer load as well as a single load when every decoded instruction after the tail is `nop` or `udf #0`, with contiguous decoding, straight-line argument moves and memory transfers (`mov`, `add`, and plain word/pair/narrow/unscaled loads and stores: `ldr`, `ldrb`, `ldrh`, `ldur`, `ldurb`, `ldurh`, `ldp`, `str`, `strb`, `strh`, `stur`, `sturb`, `sturh`, `stp`), and no writes to SP, FP or LR, including their 32-bit aliases and writeback. The last write to either `x18` or `w18` must be the pointer load (`ldr` or `ldp`). Branches (including those entering the padding), calls, nonzero traps, decoding gaps and framed thunks do not match this fallback. NOPs and traps differ when executed; this proof leaves the suffix unreachable from the straight-line body after its unconditional tail branch. The terminal-tail rule and other nonterminal-tail checks are unchanged. The binding is the general rewriter's instruction shape, with no engine, game or build gate.
- **Found on:** Moving Out 2 1.3.315, `main` build `c552b6464e7348a7bb261a708b353137`, at `+0xd29e68`. Hello Kitty Island Adventure (`010027901C89C000`) 2.17.2 and 3.0.0, reported with disassembly and rewrite results in [issue #2923](https://github.com/seedds/nxnative/issues/2923) (rewrite-stage findings, not local gameplay validation or game profiles). [Dungeons 4 - Nintendo Switch™ Edition](../../dm/games/0100F7901971C000/README.md#found-on-this-game) v1.11 (`main` build `6aa84a4f111952a0acc80e813f0941a9`, `+0x9e84f54`).
- **Check:** `dm/tools/tests/test_tail_call.py` covers synthetic single and paired loads, narrow (`ldrb`/`strb`, `ldrh`/`strh`) and unscaled (`ldur`/`stur`, `ldurb`/`sturb`, `ldurh`/`sturh`) stack moves, zero, NOP and mixed padding, argument stores and rejection of branches into the padding, frame changes, pointer clobbers (including narrow/unscaled loads into `x18`/`w18`) and missing instructions. A NOP followed by live code or a nonzero trap is rejected; the whole suffix must be padding.

### Loaded method-pointer tail call before an error block

- **Symptom:** `jump table 53e9c` while rewriting Warm Snow 2.1.4's Unity IL2CPP `main`, or `jump table 108bb70` on Ori and the Blind Forest: Definitive Edition.
- **Cause:** a framed IL2CPP method loads a method pointer into `x18` (`ldr`, or `ldp` with the next field), moves its arguments, restores its frame and executes `br x18`, with code after the `br`: error blocks in a small thunk, the function's other paths in a larger one. The terminal-tail recognizer requires the jump to end the function.
- **Fix:** keep the terminal rule, which proves no frame, unchanged. For a `br x18` with code after it, `tail_call` proves that the frame is gone, because a jump inside a function needs that function's frame. A wrong accept turns a jump table into a call without any error, so what is not proven stays at `jump table <addr>`. It holds for both frames:
  - **Pointer:** the last write of `x18` is `ldr x18, [xN, #imm]` or `ldp x18, xM, [xN, #imm]`.
  - **The path to the `br`:** no call or jump after that load or the frame restore, whichever is first, no branch or store after the restore, and no branch from anywhere lands past the restore. A guard may land before it: real code skips a reload of the pointer that way.
  - **Frame registers:** nothing else on the way writes `sp`, `x29` or `x30`, except that `x29` may be set once to the saved pair's address, and no branch re-enters the frame's setup.
  - **Stack stores:** a fixed offset from `sp` or the set `x29`, whose bytes stay clear of the saved pair; a register offset or writeback is rejected, and so is any exclusive or atomic access, whatever its base, which the rule does not model.
  - **After the `br`:** no branch comes back to the `br` or ahead of it, and no direct call lands in the function.
  - **A 16-byte thunk** (`stp x29, x30, [sp, #-0x10]!; mov x29, sp`, restored by the instruction before the `br`) proves more, as Warm Snow's does: no calls, no stores through other bases, every guard goes to the code after the `br`, at least one does, and that code is error blocks that hold a call out of the function, end in a call, a trap or a branch among themselves, and hold no `ret`, `br` or `blr`.
  - **A function** (`sub sp, sp, #N` first, `add sp, sp, #N` right before the `br`, `x29, x30` saved to and restored from one slot inside the N bytes) is ordinary compiled code: its body may branch, loop and call, as IL2CPP's lazy init does, its stores through other bases cannot be proven apart from its callees' and are allowed, and any of its other paths may follow the `br`. A jump through another register in its body has unknown targets and is rejected.
- **Found on:** Warm Snow 2.1.4, `main` build `306fc054203275803dcbceba7fb7c392`, at `+0x53e9c`. Ori and the Blind Forest: Definitive Edition, `main` build `228b944fcb08ae56180369be66727558`, at `+0x108bb70`, `+0x108ca70`, `+0x13ff8f0`, `+0x14008a0`.
- **Check:** `dm/tools/tests/test_tail_call.py` covers both forms and rejects each broken proof with synthetic AArch64 instructions; no game assets are required by the tests. The function form was measured on real framed tail calls through other registers in Unity mains, whose shapes it must accept.

## Exclusive windows

### Store-first compare-exchange loops

- **Symptom:** `AssertionError: branch into window 36560c` while rewriting Super Mario Party 1.0.0 `main`.
- **Cause:** the compiler placed `stlxr; cbnz status, load` before `ldaxr; cmp; b.eq store; b clrex`. The linear window scan paired that load with a later unrelated store in address order, causing a branch between them to look like an interior window entry; without a later store, rewriting an `x18` instruction between the load and backward store separately would also disturb the exclusive reservation.
- **Fix:** `split_window` in `patch_nso.py` also recognizes a straight-line exclusive load followed by `b.eq` to a preceding matching `st(l)xr*`/`st(l)xp` + `cbnz status, load` pair whose unequal fall-through clears the reservation via `clrex` or `b clrex`. When the store has no fall-through (preceded by `b`, `ret`, `br`, `udf`, `brk`, or `hlt`), both parts flow through the split-window path (`site_retry_window` under one `x18` stand-in prologue, same-/cross-function and jump-table interior entry checks, and `sites.tsv`/`changed.tsv`/`in_windows` coverage). When the store already belongs to an earlier forward window, `find_windows` skips the linear scan so `retry_block` handles it. `split_window`'s unconditional-branch tail scan also stops at `clrex`. Unrecognized indirect entries are not proven absent.
- **Found on:** [Super Mario Party](../../dm/games/010036B0034E4000/README.md#found-on-this-game), base game 1.0.0.
- **Check:** `dm/tools/tests/test_exclusive_windows.py` covers store-first copies, `sites.tsv`/`changed.tsv` spans, later unrelated stores (including after `clrex`), forward-window retry blocks with a later unrelated store, non-`x18` loops around an `x18` gap, and rejection of mismatched address/width, missing `clrex`, fall-through into the store, and same-/cross-function entries into the tail.

### Split exclusive windows across an unconditional branch

- **Symptom:** `AssertionError: branch into window 4e8f54` while rewriting Plants vs. Zombies: Battle for Neighborville `main` (v1.0.2 / v1.0.4).
- **Cause:** the compiler laid out a 128-bit compare-and-exchange (`ldxp x18, x17, [x12]; cmp; b.ne; cmp; b.ne; b <tail>`) with an unrelated loop-exit block (ending in `ret` and targeted by branches in the function) placed physically between `b <tail>` and `<tail>: add; stxp; cbnz`. `find_windows` scanned linearly from `ldxp` to `stxp` (`< 16` instructions), swallowing the unrelated block into the window.
- **Fix:** `split_window` in `patch_nso.py` follows an unconditional `b` before the store to a non-adjacent tail with no fall-through (preceded by `b`, `ret`, `br`, `udf`, `brk`, or `hlt`) that reaches the store-exclusive within 16 instructions total. Both parts are emitted under one `x18` stand-in prologue through `site_retry_window` (relocating `b` inside the copy with no fall-through stub after it), while leaving the intervening block untouched. Direct branches (within the function, across functions, or from jump tables) into the head's interior or any instruction of the tail are rejected, and `changed.tsv`, `sites.tsv`, and gate/cut conflict checks cover only the two copied parts.
- **Found on:** [Plants vs. Zombies: Battle for Neighborville](../../dm/games/0100C56010FD8000/README.md) (`0100C56010FD8000`, v1.0.2 issue #3532 and v1.0.4 `5ad255d6…`), 2 sites (`main+0x4e9064` and `main+0x4e91dc`).
- **Check:** `dm/tools/tests/test_exclusive_windows.py` covers forward and backward split windows, branches into the intervening block, rejection of same- and cross-function entries and fall-through into the tail, and non-`x18` split windows around an `x18` gap.

### Branches within an exclusive window

- **Symptom:** `AssertionError: retry block overlaps a window 34b790` while rewriting Trails in the Sky 2nd Chapter 1.0.4 `main`.
- **Cause:** a conditional branch to the store inside its own exclusive window was mistaken for an out-of-line retry. The same window also contains an unconditional branch, which the window copier did not relocate.
- **Fix:** branches within the same window stay in its copy. Unconditional branches are relocated to the copy or an exit stub; for windows containing one, a control-flow check rejects exits with a live reservation. Direct entries into newly accepted windows from another function are rejected. A retry copy cannot branch into the uncopied middle of a window. Indirect entries outside the existing jump-table checks are not proven absent.
- **Found on:** Trails in the Sky 2nd Chapter 1.0.4 (01007A2027548000). Its `main` rewrites with the fix; gameplay remains unverified.

### Exit stub order in exclusive windows

- **Symptom:** job system hangs; a queue claims thousands of tasks but every slot is empty.
- **Cause:** in an `ldxr … cmp … b.ne out … stxr … cbnz` window, the rewritten stub emitted its exits in the wrong order, so successful stores took the failure path.
- **Fix:** emit the fall-through exit first (`patch_nso.py` `site_window`).
- **Found on:** [Super Mario Bros. Wonder](../../dm/games/010015100B514000/README.md): 82 such windows. D2R had no such windows.

### Out-of-line retry blocks of atomic updates

- **Symptom:** `branch into window <addr>` assertion.
- **Cause:** the compiler moved an atomic update's retry path out of line: the failed `stxr` branches to a block `ldxr; cmp; b.eq <the stxr>` that re-enters the window at its store. That block cannot jump into the window's patch copy (the `x18` stand-in would be loaded between its exclusive load and the store).
- **Fix:** the retry block gets a copy of its own: the retry block and the window's tail from the store on, under one prologue (`retry_block` / `site_retry_window`).
- **Found on:** [The Legend of Zelda: Tears of the Kingdom](../../dm/games/0100F2C0115B6000/README.md) 1.4.3 `main`, 8 sites.

### A window never spans a second exclusive load

- **Symptom:** branches to an `ldxr … stxr` loop's head landed mid-window.
- **Cause:** before this rule, a retry block's `ldxr` opened a window that ran on into the next, unrelated `ldxr … stxr` loop (`main+0x5a4674`).
- **Fix:** a window never spans a second exclusive load.
- **Found on:** [The Legend of Zelda: Tears of the Kingdom](../../dm/games/0100F2C0115B6000/README.md) 1.4.3 `main` (with [Out-of-line retry blocks of atomic updates](#out-of-line-retry-blocks-of-atomic-updates)).

### adrp inside an exclusive window

- **Symptom:** `AssertionError: 0x…` in `site_window` on an `adrp` inside an exclusive window (`ldaxr x9,[x9]; cmp x9,x25; b.ne out; adrp x10 + add x10` (the same address again, for the store); `mov x18,x26; stlxr w9,x8,[x10]`, then loads and `cbnz w9` back).
- **Cause:** a window that uses x18 is copied into the patch area, and an `adrp` there would build another page.
- **Fix:** it is re-encoded for the copy's address with the same target page (x18 as its stand-in), in both window copiers (`window_adrp`).
- **Found on:** [Pikmin 4](../../dm/games/0100B7C00933A000/README.md) 1.1.1 (Unreal Engine 4.26.2) `main+0x43da14c`.
- **Check:** only windows that stopped the rewrite change, so every other module rewrites byte for byte as before.

## Patch area reach

### Halfword jump table landing pads sized to the largest entry

- **Symptom:** `B()` assertion at a spin wait: a branch into the patch area beyond the ±128 MB a `b` reaches.
- **Cause:** each halfword jump table (`ldrh wE, [xT, xI, lsl #1]; …; adr x18, #L; add x18, x18, xE, lsl #2; br x18`) got a landing pad for every one of the 65,536 values an entry can hold (768 KB a table), whatever the switch's size: that `main` has 51 of them, 40 MB, and the spin-wait stubs placed after them were out of reach.
- **Fix:** each table is padded only up to its largest entry, read from the table the [jump solver](#jump-tables-proved-over-control-flow) proves (`half_pads` in `patch_nso.py`); a table it cannot prove keeps all 65,536. With the first reader (`half_count`, a walk back to the bounds check and the base), 7 of the 51 kept 65,536, and the patch area went from 42 MB to 7.9 MB.
- **Found on:** [Animal Crossing: New Horizons](../../dm/games/01006F8002326000/README.md) 3.0.3 `main`, 63 MB of text.
- **Check:** in the other titles' modules only such tables changed: one in the `sdk` of several SDK 11–20 builds (936 to 1,320 pads), 1 to 6 in some `main`s (Tears of the Kingdom, Breath of the Wild, Silksong, Monster Hunter Rise, Absolum, STEINS;GATE RE:BOOT) and one in some movie and middleware `subsdk`s.

### Patch area before the module base for a large bss

- **Symptom:** `B()` range assertion in `patch_nso.py` (`site_plain`), only for one module.
- **Cause:** its bss is 1.8 GB, the engine's static heap, so a patch area appended after the image starts 1.9 GB from the code and no `B` (±128 MB) reaches it.
- **Fix:** when an appended patch area would start beyond 112 MB, the rewriter puts it 32 MB *before* the module base (negative `PATCH_OFF`). `patched.bin` then holds only text + ro + data (`FILE_IMAGE_LEN`) followed by the patch bytes, and the loader maps the bss and the key page as zero pages (`IMAGE_SIZE`). The Mac loader, the iOS embedding (`gen_embed.py`: no bss in the executable) and `QueryMemory` handle both layouts.
- **Found on:** [Metroid Dread](../../dm/games/010093801237C000/README.md) `main`.
- **Check:** Mario's and Engage's output is byte-identical to before.

### Frame-step state with a front patch area

- **Symptom:** `frame step state page` assertion when a `FRAME_STEP` profile is added to a module with a large BSS.
- **Cause:** frame-state allocation required a patch area after the image, although the stubs can address the state page through ADRP with either layout.
- **Fix:** for a front patch area, reserve a zero-filled 16 KB state page immediately after the key page by extending `IMAGE_SIZE`. The existing Mac and iOS loaders map it with the BSS; no padding is added to the game binary. Ordinary modules retain their existing layout.
- **Found on:** [ASTRAL CHAIN](../../dm/games/01007300020FA000/README.md#frame-rate).

### Patch area right before the base for a long text

- **Symptom:** `B()` range assertion, then `patch area of … bytes does not fit in the … before the base`.
- **Cause:** with the patch area 32 MB before the base, sites near the end of the text are more than 128 MB away.
- **Fix:** when the text ends within 32 MB of the reach (`BIG_TEXT`), the patch area goes right before the base: the stubs follow the sites in address order, so each site's stub is about as far from it as the text is long. The first pass tries the gap that keeps every site in reach (2.6 MB here); when the patch area is larger (3.6 MB, 34,322 sites), the rewriter runs itself again with exactly that size (`DM_PATCH_FRONT`, set only by the rerun) and `B()` checks every branch.
- **Found on:** [Monster Hunter Rise](../../dm/games/0100B04011742000/README.md) `main`: 125.3 MB of text.

### Two patch areas for a text longer than a branch reaches

- **Symptom:** `main: patch area of 0x6b9d38 bytes does not fit in -0x39c0000 before the base; rewriting again with 0x6c0000`, then a `B()` range assertion in `site_window`: the gap before the base came out negative.
- **Cause:** a text longer than the ±128 MB a `b` reaches has no place for one patch area from which every site is in reach: before the base the last sites are too far, after the image the first ones.
- **Fix:** such a module (`TWO` in `patch_nso.py`: the text alone ends past the reach) gets two patch areas. The front one, 16 MB before the base, takes the sites below `SPLIT` (128 MB less the front area and 1 MB of margin for a stub's exits past its site); the back one, right after bss, the key page and the frame step page (`BACK_OFF`, 64 KB aligned), takes the others. A site's stubs and their branches back stay in its own area (`use_area`); when the front sites need more room, the rewriter runs again with exactly that size, and `B()` checks every branch. The file is the image, the front area padded to 16 KB, then the back area; `fixups.tsv` adds `BACK_OFF` and `BACK_LEN`, and `IMAGE_SIZE` covers the back area. The Mac loader copies it to `BACK_OFF` and seals it read-only and executable, the iOS embedding gives it a fourth section (`gen_embed.py`: `__TEXT,__dm<name>x2`) that the loader remaps there, and `svcQueryMemory` reports it as CodeData+RX like a patch area after the image (data and bss end at it). A module that does not need it is rewritten byte for byte as before.
- **Found on:** [EA SPORTS FC 27](../../dm/games/0100C49025D3E000/README.md) `main` (1.8d.310c): 185.6 MB of text, 177,058 sites; 3.9 MB of stubs in front and 3.2 MB at `BACK_OFF` `0xdec0000`.

### Split point within the back area's reach

- **Symptom:** a `B()` range assertion in `site_plain` on the branch back to the site, in a module that takes two patch areas.
- **Cause:** `SPLIT` only kept the front area in reach. The back area sits after ro, data and bss, so when those are large it is more than 128 MB from the sites just above a split set by a 16 MB front area: here `SPLIT` was `0x6f00000` and the back area at `0xfa40000` reaches down to `0x7a40000`.
- **Fix:** `SPLIT` is also no lower than `BACK_MIN`, `BACK_OFF` less the reach plus the same 1 MB of margin. When that lifts it, the front area's first pass takes the gap up to `BACK_MIN` instead of 16 MB, so the front area still reaches every site below the split; the rerun with exactly the size its sites need works as before, and `B()` checks every branch. A module whose back area already reaches the 16 MB split (EA SPORTS FC 27) is rewritten byte for byte as before; one where no split reaches takes [hops](#hops-for-sites-neither-patch-area-reaches).
- **Found on:** Hello Kitty Party Land `main` (1.0.2): 151.8 MB of text and 98 MB of ro, data and bss after it; `SPLIT` `0x7b40000`, 1.7 MB of stubs in a 3.75 MB front area (no rerun) and 123 KB at `BACK_OFF` `0xfa40000`.

### Hops for sites neither patch area reaches

- **Symptom:** `AssertionError: no split reaches: the back patch area reaches no site below 0x9480000, too close to the front area's reach` in `patch_nso.py`, before any site is rewritten.
- **Cause:** 185 MB of text and 90 MB of ro, data and bss after it. The front area before the base reaches sites up to about 127 MB, the back area after bss (`BACK_OFF` `0x11380000`) sites from 148.5 MB (`BACK_MIN`), and the 21 MB of text between them (1,190 x18 sites and 669 `mrs tpidr_el0`) has no executable memory within ±128 MB that is not the module itself: no place for a patch area reaches them.
- **Fix:** a branch between the code and a patch area that a `b` does not reach goes through a hop (`reach_via`, `BX`): a `b` written into a word of the text that no path runs, within reach of both ends, as a linker's range extension thunk does. Those words are the alignment padding before functions: nop or zero words right before an unwind entry's start, after a `b`, `br`, `ret` or `brk`, and fewer bytes of them than the start's alignment. One hop serves every branch to its target that it reaches. With `GAP` (`BACK_MIN` past the front area's reach), the sites between the two areas' reach take [hops through either area](#distributing-branch-hops-between-patch-areas). Every branch into a stub (`put_branch`) and every branch from a stub back to the code goes through `BX`, which is a plain `b` whenever that reaches.
- **Found on:** [Resident Evil 4](../../dm/games/0400569027BF4000/README.md) `main` (v131072): 5,647 hops in 600,000 padding words, 0.76 MB of stubs in front and 1.25 MB at `BACK_OFF`; no direct branch, conditional branch or `adr` of the original text lands on a hop.

### Distributing branch hops between patch areas

- **Symptom:** `no padding word for a hop` on a branch back to a site in a large module.
- **Cause:** every site between the front and back reach went to the back area. There were 20,564 sites in that gap in Minecraft, and the back area could reach only 21,639 padding words; entry and return typically need one each.
- **Fix:** `patch_nso.py` divides those sites between the front and back areas in proportion to their reachable padding. Individual branches still go through the checked branch encoder and fail if no suitable padding exists. Offsets and executable sections keep their existing layout.
- **Found on:** [Minecraft for Nintendo Switch](../../dm/games/0100D71004694000/README.md) 1.26.62, with 261.8 MiB of text and 39,859 emitted hops in the completed rewrite.

### A back patch area no site takes

- **Symptom:** `FATAL …/main.fixups.tsv: back patch area, but BACK_OFF / BACK_LEN missing or wrong` when the host loads a freshly rewritten module, before `nnMain`.
- **Cause:** a module with two patch areas can have every site in the front one. With large data and bss after the text, few or no padding words are in the back area's reach, so the split above gives it nothing. `patch_nso.py` still extended `IMAGE_SIZE` to `BACK_OFF` and wrote `BACK_OFF` with `BACK_LEN` 0, which `loader.c` refuses.
- **Fix:** `patch_nso.py` appends the back patch area, extends `IMAGE_SIZE`, and writes `BACK_OFF` / `BACK_LEN` only when the back area holds code (`BACK_LEN > 0`). When it is empty, the module keeps the ordinary front-only `patched.bin` and `fixups.tsv` layout, which the loader and `gen_embed.py` already handle.
- **Found on:** Two Point Museum for Nintendo Switch 2 (12.0.242469, 186 MB of text) and Monster Hunter Wilds (1.0.3, 239 MB of text): `back 0` in both rewrites.

## Cuts and observation gates

### Observation gates on any relocatable instruction

- **Symptom:** `observation gate neither at a function entry nor after a bl`; `observation gate neither at a function entry, after a bl nor before a call` on an epilogue.
- **Cause:** the rewriter assumed the host may change x9–x17 in a gate. So a gate was placed only where they carry nothing: a function entry, after a `bl`, or (from 2026-10-22, `scratch_dead`) where the straight-line code ahead writes them before reading them. The assumption never held. Since the first host, the gate frame (`dm/host/entry.S`, `_dm_gate`) has saved x0–x28, the vector registers and the flags and restored them, and the gate block borrows only x29 and x30, which it restores from the stack.
- **Fix:** since 2026-10-31 there is no placement rule: any instruction `site_obs` can relocate takes a gate. A register changes only when the callback writes it (`OBS_STDALLOC_INIT`'s x2, `OBS_UE_REGION`'s size register and x1).
- **Found on:**
  - [DRAGON QUEST VII Reimagined](../../dm/games/0100A9D01C446000/README.md): the gate on `mov x0, x19` at `main+0x32758e4`, after a cut `bl` and an `adrp`.
  - [Pikmin 4](../../dm/games/0100B7C00933A000/README.md): the gate on `ldp x29, x30, [sp, #0x10]` right after the cut allocator constructor call, `main+0x353f78c`.
  - Both gates were removed on 2026-10-30: the engine-wide allocator rule puts its gate on the cut call itself ([Unreal's FMallocBinned3 replaced by the host allocator](memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)).
  - The engine region's gate sits on a store that reads x10 (`str x1, [x10, #0x280]`, Octopath Traveler 0 `main+0x12e20`), which the old rule refused: [Unreal's engine address region and its options](memory.md#unreals-engine-address-region-and-its-options).
- **Note:** the gate table takes the original instruction as a word value (`aa1303e0`), the cut table as bytes (`e00313aa`).

## Functions, unwind entries and data in text

### Unwind header with no search table

- **Symptom:** `KeyError: 15` while `patch_nso.py` decodes the FDE count in `.eh_frame_hdr`.
- **Cause:** The header encodes the count and search table as omitted (`0xff`). Its PC-relative pointer still locates `.eh_frame`. The rewriter treated the omitted count as an encoded integer.
- **Fix:** `nso_code.py` follows that pointer and walks the raw CIE and FDE records when the search table is absent. The rewriter uses the shared reader for function boundaries, code ranges and exception landing pads. The raw scan skips discarded records that resolve to the encoded field itself, an unused module entry or an empty range.
- **Found on:** [Night in the Woods](../../dm/games/0100921006A04000/README.md) 1.0.2 `main`.

### Code before the first unwind entry is one function

- **Symptom:** `jump table <addr>` assertion on an ordinary byte table near the start of the text (`adr x18; ldrb w0,[x17,x16]; add x18,x18,x0,lsl #2; br x18`).
- **Cause:** the module has no unwind entry before `main+0x6a75d4`, and `func_of` made every site before the first FDE a function of one instruction, so no form saw the `adr` in front of the `br`.
- **Fix:** the text before the first FDE is now one function, from the end of the data block before it (or the text's start), as a gap between two FDEs already was (`func_of`).
- **Found on:** [FINAL FANTASY RESONANCE](../../dm/games/0100606026F12000/README.md) 1.0.1 `main` (Unreal Engine 5.6.1): `main+0x219234`.
- **Check:** of the 120 modules of 33 games on hand, only DRAGON QUEST VII Reimagined's `main` has other `x18` sites there (110 before `+0xb310`, none in a window or a `br x18`), and its rewrite is byte-identical.

### Long functions analysed in pieces

- **Symptom:** the rewrite never finishes, the Mac swaps, the rewriter's footprint reaches 100 GB.
- **Cause:** a stretch without FDEs is one function to `func_of`, and its detailed disassembly costs about 880 bytes an instruction once built (2.6 KB while capstone builds it): 21.6 million instructions. In FINAL FANTASY RESONANCE's `main`, 82 MB at `main+0x6c4f88`–`+0x59220c0` and the 6.65 MB before the first FDE have no unwind entries. Octopath Traveler 0 (71 MB), DRAGON QUEST XI S (68 MB) and DRAGON QUEST VII Reimagined (two of 23 MB) have such stretches too; they got through on a quieter Mac with the compressor and swap.
- **Fix:** a function longer than 256 KB is now analysed in pieces (`pieces` in `patch_nso.py`), cut only right after a `ret` / `br` / `b` where no conditional branch and no `b` within 64 KB crosses, so a window, a jump table's bounds check and table base, and a retry block stay in one piece. After all pieces, every farther `b` / `bl` and every jump table target is checked against the windows and retry blocks of all pieces. Counting `b` up to 1 MB left only 21,385 cut points in the 82 MB (tail calls between neighbours) and pieces of up to 6.5 MB; with 64 KB there are 185,228, and no piece is over 256 KB (the two stretches: 28 and 344 pieces). The rewrite then takes 13 minutes at about 2.7 GB resident on a loaded Mac.
- **Found on:** [FINAL FANTASY RESONANCE](../../dm/games/0100606026F12000/README.md) 1.0.1 `main`; also [Octopath Traveler 0](../../dm/games/01005270232F2000/README.md), [DRAGON QUEST XI S: Echoes of an Elusive Age – Definitive Edition](../../dm/games/01006C300E9F0000/README.md), [DRAGON QUEST VII Reimagined](../../dm/games/0100A9D01C446000/README.md).
- **Check:** DRAGON QUEST VII Reimagined's `main` came out byte-identical to its rewrite by the previous `patch_nso.py`. FINAL FANTASY RESONANCE's came out the same as with `b` counted up to 1 MB (3 and 136 pieces), and DRAGON QUEST XI S's (292 pieces) and Octopath Traveler 0's the same as with 1 MB pieces and `b` within 256 KB (75 pieces for DQ XI S), so the analysis does not depend on where the cuts fall.

### Disassembly goes on after undecodable words

- **Symptom:** `KeyError` at `site_br` for a `br x18` that is an ordinary byte jump table.
- **Cause:** capstone stops at the first word it cannot decode, and the function held a trap word (`0xe7ffdefe`, `main+0x6b34540`) before the jump table, so the table was never analysed.
- **Fix:** function disassembly now goes on after undecodable words (`disasm_fn`).
- **Found on:** [Monster Hunter Rise](../../dm/games/0100B04011742000/README.md) `main+0x6b346d0`.

### Data blocks at the start of the text

- **Symptom:** `RuntimeError: 788 ldr x18, #0xd1eb0` in `patch_nso.py`, or any rewrite site in data.
- **Cause:** the text segment starts with 1.7 MB of data (`main+0x0`–`+0x1b5000`, high-entropy, no FDE covers it, and no `adrp` or relocation points into it): 62% of its words do not decode, and 6,858 of the rest read as instructions that use `x18`, plus three "`svc`" words with numbers such as `#0x91e7`. The linear sweep rewrote them all.
- **Fix:** `dm/tools/nso_code.py` finds such data blocks: a stretch of at least 4 KB between the `.eh_frame` FDE ranges in which more than a quarter of the words do not decode. The sweep skips them (`DATA_BLOCKS`, logged as `data blocks left alone`), and so does `insn_census.py`, whose counts then match the rewriter's again (11,744 `x18` sites in Absolum's `main`). Code without unwind information is still swept: it decodes (Absolum's zlib at `main+0x75261c`, libunwind's register restore at `main+0x28dbd4`).
- **Found on:** [Absolum](../../dm/games/0100A83022A22000/README.md) `main` (.NET NativeAOT).
- **Check:** no module of the 19 other games on hand has a data block, and their rewrites are byte-identical.

### NRO metadata inside the text segment

- **Symptom:** `RuntimeError: 44 ldr x18, #0xfffffffffff40370` while rewriting an NRO.
- **Cause:** an NRO's text segment includes its metadata header. The arbitrary build ID at `+0x40` can decode as instructions; `magic_0898_2015.nro` contains a literal load into `x18` at `+0x44`. The ordinary 4 KB data-gap heuristic cannot exclude this 120-byte header.
- **Fix:** `nso_code.data_blocks` explicitly excludes `+8..+0x80` when the image has the `NRO0` header. The initial entry branch and MOD0 pointer remain intact, and scanning resumes at the first possible function. NSO scanning is unchanged.
- **Found on:** [FINAL FANTASY X/X-2 HD Remaster](../../dm/games/0100BC300CB48000/README.md), 1,432 registered NROs.
- **Check:** `test_nro_header.py` runs the real rewriter on synthetic NROs whose build IDs decode as an `x18` load or `br x18`, checks the header byte-for-byte, and checks that an actual `x18` instruction immediately after it is rewritten. Code before the first unwind entry is covered too: per-function analysis must not reenter the header even when the linear scans exclude it.

## Stack and system registers

### An x18 scratch spill overwrites a live stack temporary

- **Symptom:** crackle in Super Mario Sunshine's 3D file-select menu and gameplay, with both stereo and six-channel output. The crackle is already in the PCM Hagi submits to AudioOut.
- **Cause:** Hagi's pitch resampler restores `sp` while the tail of its 80-entry phase table is still live below it. The plain x18 stub for `csel x11,x11,x18,gt` saves two registers at `[sp-16, sp)` and overwrites entries 72–79 before Hagi reads them.
- **Fix:** a conditional select with one x18 source can branch on the original flags. The x18 arm loads `K18` using the destination and one temporary without spilling to the guest stack. The rewriter uses this form only when every path in the unwind function overwrites the temporary before reading it or returns normally. It keeps the existing lowering when it cannot prove that a temporary is dead.
- **Check:** on Sunshine 1.1.4, 24 of 30 synthetic resampler cases differed from the original with the old rewrite. All 30 match the original PCM and final state with the new rewrite, and all returns restore `sp`. `test_x18_select.py` checks both source positions and widths with an unmapped guest stack, and checks that live registers are rejected.
- **Found on:** [Super Mario Sunshine](../../dm/games/010049900F546002/README.md) ([issue #2623](https://github.com/seedds/nxnative/issues/2623#issuecomment-6949393946)).

### Stack pointer writes through x18

- **Symptom:** `jump table <addr>` assertion in `patch_nso.py`, in a Unity / IL2CPP `main`, at an `alloca` (`mov sp, x18`).
- **Cause:** the compiler wrote `sp` from `x18` for an `alloca` (`mov sp, x18`).
- **Fix:** the rewriter restores its scratch registers relative to the old `sp` (`site_sp`).
- **Found on:** [Fire Emblem Engage](../../dm/games/0100A6301214E000/README.md) `main`: 1 `sp` write (beside 7 jump tables and 1 call).
- **Check:** [Super Mario Bros. Wonder](../../dm/games/010015100B514000/README.md)'s output stays byte-identical.

### Stack arguments reserved with sub sp, sp, xN

- **Symptom:** `CRASH sig=10 addr=0` on an `stp` relative to `sp`, with `sp` not a multiple of 16 (`main+0x2bbba4`, `sub sp, sp, #0xc0` then `stp d15, d14, [sp, #0x60]` with sp ending in `…9dc`).
- **Cause:** Horizon leaves stack alignment checking off for user code; Apple's kernel faults on an sp-based access while sp is misaligned. The game's script engine calls native functions through six hand-written bridges (`main+0x17c140` and five more beside it): each reserves the callee's stack arguments with `sub sp, sp, x19`, x19 being their sizes added up (4 for one int, `[x0 + 0x238]`), and gives them back with `add sp, sp, x19` after the call, so the callee ran with sp 4 bytes off.
- **Fix:** the rewriter now sends every `sub sp, sp, xN` (extended-register form, no shift) through a stub that rounds xN up to 16 first (`site_sp_align`); the `add` then gives back the same amount. Compiled code keeps such sizes 16-aligned, so there it changes nothing. `insn_census.py` counts the sites as `sub sp, sp, xN`.
- **Found on:** [Paper Mario: The Thousand-Year Door](../../dm/games/0100ECD018EBE000/README.md) `main` (its AngelScript call bridges).
- **Check:** of the 22 games' modules on hand only this `main` has the form (6 sites), so every other rewrite is byte-identical.

### Stack frames of an odd size: sub sp, sp, #imm

- **Symptom:** `CRASH sig=10 addr=0 pc=main+0x4e8a18` on `str x1, [sp]` right after `sub sp, sp, #0x98`, with `sp` ending in `…8`; the game runs until its UI changes screen for the second time (Civilization VII's first-run options: Continue, then Continue or Back).
- **Cause:** the same alignment rule as [Stack arguments reserved with sub sp, sp, xN](#stack-arguments-reserved-with-sub-sp-sp-xn), with an immediate. Civilization VII's `main` has four hand-written blocks (`main+0x4e8a14`, `+0x556914`, `+0x57e914`, `+0x57ec18`) that save x1–x17 in a 0x98-byte frame around `svc #0x29` (GetInfo with info type 0x55) and give it back with `add sp, sp, #0x98`; the frame leaves `sp` 8 bytes off. These eight are the only `sp` adjustments in its code that are not a multiple of 16.
- **Fix:** `odd_sp_frames` in `patch_nso.py` rounds both immediates of such a pair up to 16 (0x98 → 0xa0), in place; a frame of 0xff1–0xfff rounds to 0x1000, which only the shifted immediate holds (`#1, lsl #12`; `sp_adjust`). It takes a pair only when the `add` with the same immediate follows within 64 instructions and every instruction between leaves `sp` alone, is a call or an `svc`, or loads / stores with `sp` as its only base, no writeback, inside the frame; a branch, another `sp` write, a copy of `sp` or an access past the frame leaves it as it was. `test_sp_frame.py` covers Civilization VII's block, aligned frames, calls inside a frame, an access past it, its last slot, writeback, a branch, a `ret`, a copy of `sp`, and a `sub` with no `add`, and the 0x1000 encoding.
- **Found on:** [Sid Meier's Civilization VII](../../dm/games/0100C3601518C000/README.md) (1.5.0.1), with four frames in `main`. Its `sdk` and NRO have none. These sites compare the returned `x1` with `0x55`. [Invalid GetInfo types preserve the value register](memory.md#invalid-getinfo-types-preserve-the-value-register). With the alignment rule the game got past the crash to its first-run Auto Save screen, and a 14-minute Mac session (49,800 frames) ended without a crash. The rule takes no frame in the `main`, `sdk` and `subsdk0` of The Legend of Zelda: Tears of the Kingdom (v393216) or METAL GEAR SOLID 4 (0100D0B01C4F4000, v1), so their rewrites are unchanged.

### System register reads that macOS traps

- **Symptom:** SIGILL / trap on a system register read.
- **Cause:** a newer SDK reads a register macOS traps (`CTR_EL0` in SDK 16's `FlushDataCache`).
- **Fix:** rewrite to a constant (`patch_nso.py`, the `ctr` site kind).

## Relocations and module layout

### Gate tables grow with the loaded modules

- **Symptom:** `FATAL gate overflow` while loading rewritten modules, before the game starts.
- **Cause:** the host used one fixed 32,768-slot hash table for every NSO and preloaded NRO, and stopped once their combined gate count exceeded 8,192. A module can fit by itself while the collection does not. The limit is in the host's dispatch index, not the rewriter's patch area.
- **Fix:** `hle.c` grows and rehashes the index during `load_modules`, keeping its load factor at most one quarter. All NRO gates are registered during preload too; runtime NRO load/unload only relocates the already mapped modules. Guest dispatch reads the completed table without locks or allocations. Duplicate-address and unknown-gate checks remain in place.
- **Found on:** [Assassin's Creed III Remastered startup report, issue #3118](https://github.com/seedds/nxnative/issues/3118). The capacity failure is reproduced with synthetic gates. [The 1.0.0 build](../../dm/games/01007F600B134000/README.md) registers 12,565 gates across its NSOs and NROs and reaches the launcher on Mac.

### Packed relative relocations (DT_RELR)

- **Symptom:** every pointer in `.data` / the GOT is a module offset, crashes everywhere.
- **Cause:** SDK 20 modules pack their relative relocations as `DT_RELR` (tag 36, size tag 35): `main` has 223,994 of them and its `DT_RELA` only symbol relocations. Each 8-byte entry is either an even offset (relocate it, move to the next slot) or an odd bitmap whose bits 1–63 stand for the following 63 slots; the addend is the slot's own value.
- **Fix:** `relr_apply` in `loader.c`; `DM_LOADHASH` and `nvn_slots_got.py` read it too. The loader's log line counts them as `relr=`.
- **Found on:** [The Legend of Zelda: Breath of the Wild](../../dm/games/01007EF00011E000/README.md) 1.9.0 (SDK 20).

### Regression rewrites register copied profiles twice

- **Symptom:** `regress.py check` stops before gameplay with `CUTS of build ... in both ...`, naming a revision profile and its copied harness profile.
- **Cause:** shader builds use a writable profile copy for generated tables. Passing that copy to the rewriter exposes its `patches.py` alongside the revision's original, registering every cut twice.
- **Fix:** registered games rewrite with the revision's original profile; provisional games retain their external profile path. Shader builds continue using their writable copies. The harness regression covers both selections.
- **Found on:** [NieR:Automata geometry review](../../dm/games/010056B015FE8000/README.md#geometry-optimization-review), when comparing rewrites after reconciling PRs #336 and #416.

## Rewriter performance

### Parallel scans preserve rewrite output

- **Symptom:** packing spends most of the rewrite step on the x18 scan and the spin-wait search, using one core per module. Cancelling a parallel rewrite can leave its workers running; `DM_REWRITE_J=0` or a negative value can silently omit spin gates, and the NSP script can ignore an explicit worker limit.
- **Cause:** both searches analyse an unchanged image, but ran sequentially. A default SIGTERM exits without unwinding the pool's context manager. The spin search's job count assumed a positive worker count, and the NSP script always replaced the caller's setting with its automatic budget.
- **Fix:** `patch_nso.py` scans code ranges in 1 MB pieces and distributes spin candidates across forked workers. Each pool inherits the image and analysis state at that pass; workers return addresses, and the parent rebuilds accepted spin regions in address order before emitting patches. SIGTERM exits through Python's cleanup so the pool terminates and joins its children. `DM_REWRITE_J` must be a positive integer (`1` runs serially), checked before loading modules; the NSP script honours an explicit value and otherwise chooses its budget from the core and module counts. These changes apply to every NSO and NRO; patch selection and runtime semantics stay the same.
- **Found on:** [Breath of the Wild](../../dm/games/01007EF00011E000/README.md#found-on-this-game).
- **Check:** synthetic tests cover SIGTERM during active pool jobs, invalid counts and explicit worker limits through the packing script. The original speed measurements and module comparisons are in [PR #761](https://github.com/seedds/nxnative/pull/761); their timings are contributor measurements, not local regression results. Local game validation is recorded in Breath of the Wild's note; other games and NROs have no new local runtime validation here.

### Spin-wait search memory bounded

- **Symptom:** the rewrite step's memory keeps growing in `find_spin_regions` and the rewrite does not finish. EA SPORTS FC 27 1.8e's `main` (185 MB of text) passed 24 GB with `DM_REWRITE_J=1` (reported in [PR #3234](https://github.com/seedds/nxnative/pull/3234)).
- **Cause:** `spin_ins` kept every decoded instruction (0.5–2.6 KB each with capstone details) in `spin_dec` for the whole search, per forked worker, even though `find_spin_regions` strides heads by `8 * WORKERS` so cross-head reuse is effectively zero. In addition, `spin_region` called `spin_lock(T)` (decoding 6 instructions) before `DATA_BLOCKS` and `spin_quick(T, hi)` filtered out non-candidates (44% of 931,397 heads on FC 27 1.8d `main`), and `spin_lock(a)` decoded 6 instructions before checking `a`'s mnemonic.
- **Fix:** `spin_region` now checks `DATA_BLOCKS` and `spin_quick(T, hi)` before decoding anything, `spin_lock(a)` decodes lookahead instructions only when `a`'s mnemonic can start a lock or test sequence, and `spin_region` clears `spin_dec` in a `finally` block after every head. The cache therefore holds at most the ~135 instructions in `[T - 4, hi + 20]` for the head being analysed; returned regions keep the instruction objects they need and `spin_emit` decodes nothing. This holds for every NSO and NRO.
- **Found on:** [EA SPORTS FC 27](../../dm/games/0100C49025D3E000/README.md#found-on-this-game) 1.8e.50bc.
- **Check:** `test_spin_waits.py` (cache cleared on found and rejected heads, zero decodes on `spin_quick`-rejected heads, no extra lookahead on non-lock instructions) and `test_rewrite_parallel.py`. On a 1/64 worker slice of FC 27 1.8d `main` (14,554 heads), total decodes dropped 39% (146,104 → 88,639) and time dropped 30% (2.59 → 1.80 s) with identical spin regions. A full parallel rewrite of FC 27 1.8d `main` (185.6 MB text, 318 spin waits) finished at 2.20 GiB max RSS (down from >24 GB), and all 7 rewritten `sdk` outputs were byte-identical against `origin/main`.

### A pool's shutdown hangs on a worker that has just started

- **Symptom:** a rewrite never ends, using no CPU: `patch_nso.py` waits in `wait4` and one forked worker of the same command in `sem_wait`, in `multiprocessing/queues.py` `get`, having run no job. It is rare and needs small jobs (about 1 in 6,000 pools of tiny jobs under load). Separately, a SIGTERM could be ignored until the rewrite ended, or leave workers behind.
- **Cause:** workers inherited the Python SIGTERM handler that lets the parent exit through the pool's context manager. `Pool.terminate` takes the job queue's lock for good, sends each worker one SIGTERM and joins it with no timeout, so it needs that signal to end the worker. A handler only sets a flag, and Python clears flags in a new child, so a worker just forked lost the signal, then waited for that lock forever. Resetting SIGTERM in the pool's initializer alone does not help: the signal can land before the initializer runs. In the parent, the handler's `sys.exit` could also be raised during the pool's teardown, where it stopped a terminate halfway or was discarded in a destructor.
- **Fix:** `in_parallel` blocks SIGTERM across the fork, which keeps it pending in the kernel, and each worker restores the default action before unblocking it. In the parent SIGTERM acts only while waiting for results. A finished pool leaves by `close` and `join`, so no SIGTERM is sent.
- **Open:** cancelling a rewrite still ends in `Pool.terminate`, and a worker it kills while sending a result never releases the result queue's lock, so the parent can hang (Python's own limit; 2 in about 25,000 cancellations of a process doing nothing but pools, far rarer in a real rewrite, which spends its time in analysis). A rewrite that finishes never reaches it.
- **Found on:** the Python tool tests (`discover -s dm/tools/tests`), which hung for 2 hours in a test's small NRO; no game was seen to hang.
- **Check:** `test_rewrite_parallel.py` checks that SIGTERM is blocked from the fork on and that a worker has the default action unblocked before any job, and sends SIGTERM during pool start and during teardown. The race itself is too rare and too slow to repeat in a test.

## Mod code plugins

### A mod's exefs plugin is left out, and its game files wait for it

- **Symptom:** a mod with an Atmosphère `exefs/` (a `subsdk<N>` code plugin, usually built on [exlaunch](https://github.com/shadowninja108/exlaunch)) beside its `romfs/` boots to a black screen with `DM_ROMFS_OVERLAY` on its RomFS: the last file read (`DM_FSLOG`) is the mod's script (Pokémon Compass: `script/lua/bin/release/main_dynamic.blua`), then the main thread waits on a condition variable for good. The plugin registers the functions those scripts call.
- **Cause:** the overlay only takes RomFS files; nothing loaded the plugin. Rewritten as it was, its start-up then stops on what exlaunch asks of Horizon: `patch_nso.py` found no `.eh_frame_hdr` (devkitA64 links none); its module walk (`FindModules`) asserts the first module is `rtld`, which the host does not load; it takes its process handle from `GetInfo` 65001 (Mesosphere) and writes hooks through `MapProcessMemory` views of module code; and it seeds `std::mt19937_64` from `svcGetSystemTick`, which answered 0 in `x0`, so `virtmemFindAslr` drew the same address forever.
- **Fix:** `scripts/prepare_mod.py <mod>` rewrites a mod's `subsdk<N>` NSOs once into `<mod>/exefs/nxnative/`; on the Mac, with the mod's RomFS in `DM_ROMFS_OVERLAY`, the host loads them in numeric order before `sdk` (`hle_exl.c`), and `loader.c` reserves one contiguous virtual span for non-JIT startup modules so they sit in strict ascending load order with a 3-page slot below `main` for the stand-in `rtld`. `patch_nso.py` and `mod_layout.py` walk `.eh_frame` directly when `MOD0`'s `.eh_frame_hdr` range is empty. When a mod plugin is loaded (or a manually loaded `subsdk` carries exlaunch's signature in `.rodata`), the stand-in `rtld` is populated below `main`; `GetInfo` 65001 answers the current-process handle; `MapProcessMemory` maps a writable copy in the free ASLR region and `UnmapProcessMemory` / per-module `DT_INIT` sync write only changed words back into the module's guest image through a shared `mach_vm_remap` writable alias (`code_write.h`), refusing any word in `<module>.changed.tsv` (verified against `build_id`) or past `key_page_off`. `svcGetSystemTick` returns the tick in `x0` as Horizon does. A mod's `exefs/main` is refused, and iOS skips mod code plugins cleanly (signed code pages cannot be written).
- **Found on:** [Pokémon Violet](../../dm/games/01008F6008C5E000/README.md) 3.0.1 (`v720896`, a derived profile) with Pokémon Compass 2.1.1.1 (PR #3178, M3, macOS 27.2: 12 hooks in `main`, none refused, reaches the new-game character screen). Not checked: playing past the character screen with Compass, other exlaunch plugins, plugins that replace `main`.

### SDK-wide rules when nnSdk is packaged in subsdk

- **Symptom:** a title with no `sdk` NSO in ExeFS (its `nnSdk` ships in `subsdk0`) misses SDK-wide patches such as the AddressRegionManager 1 GB → 62 MB node-area cut, and provisional profiling misses `spec: Ounce` and picks Switch 1's `app_pool 0xCD500000` instead of Switch 2's `0x240000000`.
- **Cause:** `patch_nso.py` keyed `SDK_MATCH_CUTS` and `SDK_MATCH_STUBS` only by `NAME == 'sdk'`, and `profile_guess.py` only checked `spec: Ounce` in `p.name == 'sdk'`.
- **Fix:** `patch_nso.py` maps `SDK_KEY` to `'sdk'` when `NAME` is `subsdk<N>` and the image contains `NintendoSDK_nnSdk-` or `NintendoSdk_nnSdk-`, and `profile_guess.py` checks `spec: Ounce` in `subsdk<N>` as well as `sdk`.
- **Check:** `dm/tools/tests/test_nso_match.py` (`test_sdk_wide_rules_apply_to_nnsdk_in_subsdk`) and `dm/tools/tests/test_profile_guess.py` (`test_ounce_in_subsdk`).
- **Found on:** [Hogwarts Legacy (Switch 2)](../../dm/games/04009570209F8000/README.md) (`v0`, SDK 20.5.7 in `subsdk0`, node-area cut matched at `subsdk0+0x14de78` / `+0x14df04`).

### Motor / id Tech offline NVIDIA hardware BVH toggle

- **Symptom:** An id Tech 7+ / Motor Switch 2 title loads pre-baked Switch 2 NVIDIA hardware BVHs directly from disk into acceleration-structure memory instead of calling `nvnCommandBufferBuildAccelerationStructure`, leaving Metal with no built `MTLAccelerationStructure` for those meshes.
- **Cause:** Switch 2 Motor titles ship offline-built NVIDIA Ampere hardware BVHs gated on the cvar `r_accelerationStructureEnableOfflineKiwi` (default `1`). Metal cannot consume opaque NVIDIA BVH bytes directly; the engine already has a full runtime `BuildAccelerationStructure` path when the cvar is `0`.
- **Fix:** general (`engine`, `structural`) in `dm/tools/engine_patches.py` (`_locate_idtech_offline_blas`): locate the `r_accelerationStructureEnableOfflineKiwi` cvar descriptor from its string xref, find every direct `.text` loader of its value field (`+0x28`), and patch those loads to `mov wReg, #0` so the engine always uses its runtime BLAS build path (a necessary workaround for Switch 2 pre-baked NVIDIA hardware BVHs outside our control).
- **Found on:** [Indiana Jones and the Great Circle](../../dm/games/0400C11023B5A000/README.md#found-on-this-game) (`v0` / `1.0.3`, structural match at `main+0x2d8b074` and `main+0x2d8ccb8`).

## Checking a rewriter change

Rewrite every extracted module of every title with the old and the new `patch_nso.py` and compare all outputs; only `build_src.sha256` (the rewriter's own hash) may differ for titles the change is not meant for.
