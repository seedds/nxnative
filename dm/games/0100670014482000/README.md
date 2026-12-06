# Assassin's Creed The Ezio Collection (`0100670014482000`)

Switch 1 update 1.3 (`v196608`) over the 1.0 base, Nintendo SDK 11.4.3, Ubisoft's Scimitar / Anvil engine on NVN. One application of four programs: program 0 is the collection hub and Assassin's Creed II, and the hub starts Brotherhood (program 1) and Revelations (program 2) with `oe::ExecuteProgram`. A second Revelations program (3), whose RomFS root is `ACR/penrose`, ships beside them.

On an Apple M5 Max MacBook Pro (Mac17,7, 36 GB) running macOS 27.0.1 (26A434), an app built from the provisional profile at `d025c31d157f` boots the collection hub, and the hub launched Brotherhood and Revelations to their main menus. The hub lists Assassin's Creed II (1474–1499), Brotherhood (1499–1507) and Revelations (1511–1514) as available; each range is quoted from its panel, AC II's 1474 included. The app is 58.9 GiB (`61,775,252` KiB; `du -h` says 59G) with 190 regular files, ad-hoc signed.

## What it needs

- Update 1.3 (`v196608`) is the only registered build: it is the build the shader tables and the run above were made on. The base game (`v0`, `main` `a929cac9a1c0084eaa13b6b869b34f45`, display 1.0) is not registered because no base-only boot was run; the NSP script derives a profile for it, and its RomFS holds `AC2/DataNX_Firenze.forge`, so the marker works there too.
- The NPDM declares no system resource (0 MB), so `IsVirtualAddressMemoryEnabled` is false and neither the heap check nor the address-region check ran. The memory partition is the guess's, not a measurement.
- Every program loads `main` and `sdk`. Each program's own RomFS holds only its own data: AC II's is complete (110 files, 6.71 GiB), Brotherhood's is one patch font (`ACB_PATCH/DataNX_FireFont.forge`), and Revelations' and program 3's hold a placeholder file each. The games' asset archives live in add-on content.
- `depth_mode zero` is measured, not guessed. Every run of programs 0, 1 and 2 logs `[nvn-mtl] depth mode: near=0, vertex shaders use the main0_z entry` and `[nvn] depth mode near=0 (as D3D / Metal)`. The pipeline archive bundled with the app, `applegpu_g17s.mtl4a`, is 161,648 bytes (157.9 KiB); the build log's 158.3 KB is the whole `pso/mac` folder (162,055 bytes, in 1,024-byte units), not the file alone. It was made for `near=-w`, and the log says what that costs: "made for chain cc1c1efb85f2; depth near=-w; … this run needs chain cc1c1efb85f2; depth near=0 … the device builds the bases it does not hold (the game's depth mode is not the one built for: the profile key depth_mode)". With the key the Mac prebuild is made for near=0.

## Shaders

The four libraries hold 79,102 / 58,700 / 58,714 / 58,718 shaders (programs 0 to 3). Every program's split is given `main`, its own RomFS and all five add-on images, because the two Anvil games keep all 105 `.forge` archives in add-on content while their own RomFS holds only a placeholder: a split of the program's RomFS alone would find 189 / 193 shaders instead of about 58,700 each. See [Decoder-backed archives stored only in DLC are skipped at the shader split](../../../docs/reference/packing.md#decoder-backed-archives-stored-only-in-dlc-are-skipped-at-the-shader-split).

Brotherhood's 29 v25 forges in `aoc/1` (`ACB/`) hold 26,123 distinct shaders and Revelations' forges in `aoc/2` (`ACR/`) hold 32,402, so those two images alone give every program 58,525 of its keys. AC II's 27 v31 forges in `AC2/` hold 20,417 distinct shaders (1,514 vertex, 18,903 pixel), which is why program 0 has the largest library. `main`'s unreferenced control and code pairs add 160, 175, 189 and 193 keys to programs 0 to 3. The archive reader and the two versions are described under [Scimitar / Anvil forge archives](../../../docs/reference/shaders.md#control-sections-and-code-areas-in-scimitar--anvil-forge-archives).

## Mac controls

`DM_CTL=<file>` drives the hub ([05, Scripted input](../../../docs/agents/05-debugging.md#scripted-input-and-thread-scheduling)): the host polls the file every 100 ms and acts on each line appended to it. `A` dismisses the title screen, `Right` selects Brotherhood and `A` starts it. The test reached Revelations with `Right`, `Down`, `Right` from the title screen, then `A`. `shot <path>` writes the next presented frame to a PNG. The recorded route is the test's `acr-ctl-commands.txt`.

## Open

- The base game is unregistered: `v0` (`a929cac9a1c0084eaa13b6b869b34f45`, display 1.0) has no `build` row because no v0 boot was run, so a base-only pack uses a derived profile.
- Add-on content indices 3 to 5 (AC II's audio pack, Lineage and Embers) are reported and mounted by the host but were never entered.
- iPhone boot, rendering and memory usage remain unverified.
- The game sets present interval 2 (`present tick 60 Hz, interval mode game … present interval set by the game 2`), and no frame-rate change was measured, so the profile sets neither `present_interval` nor `fps_target`. A display-pacing experiment would be a change of its own.
- Program 3 was never started: the tested hub route calls `ExecuteProgram(1)` and `ExecuteProgram(2)` only.
- AC II past the hub, and gameplay in any of the three games, remain untested: the hub run presented frames until it was stopped after 120 s, and the Brotherhood and Revelations runs stopped at their main menus.
