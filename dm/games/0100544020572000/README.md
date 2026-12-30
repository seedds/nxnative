# Atelier Yumia: The Alchemist of Memories & the Envisioned Land (`0100544020572000`)

The [game profile](game.tsv) registers Switch update 1.2.1 (`v327680`) over the base game. Gust's engine on Koei Tecmo's KTGL uses NVN and Nintendo SDK 18.3.2. The host loads `main`, `subsdk1` (NintendoSDK_movie) and `sdk`. The development build extracts DLC indices 301 and 600.

## What it needs

- The NPDM declares 16 MiB of system resource. At `main+0x24affa8` (`1.0.0`: `main+0x242ced8`), `nninitStartup` hardcodes a 60 GiB (`0xf00000000`) `nn::os::AllocateAddressRegion` call and stores 60 GiB as the bump-slot allocator's capacity without checking failure. In the 15-second startup check on Mac the region started at alias +0.06 GiB, with 2.33 GiB mapped and pages opened as far as +7.45 GiB from the reservation base (the eight VA pools reserve at most 4× the 3.21 GiB application pool). The [profile patch](patches.py) structurally lowers both 60 GiB immediates to 15 GiB (`0x3c0000000`, `alias_only=True`) so the game fits inside the profile's 16 GiB iOS alias region (`mem_alias 0x400000000`, `mem_reserve 0x428000000`), which works with `com.apple.developer.kernel.increased-memory-limit` (supported by free Personal Teams on tested iOS 27.2.1 devices, up to 64 GiB VA) without `extended-virtual-addressing`; the Mac loader's `undo_alias_cuts` restores the untouched 60 GiB instructions under its 64 GiB alias region. The startup heap request was 38 MiB. The shared SDK rules supply the address-region node-area and alignment changes. [Alias regions](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb)
- The game sets near-zero NVN depth. Pipeline prebuild uses the matching `main0_z` vertex entry points.
- The existing shader readers find 27,510 programs. The game's PDRK/IDRK `.fdata` archives provide 27,286, with another 154 in `main`, 66 in `.kps` files and four in `.g1s` files. The split contains 3,306 vertex, 22,844 pixel, 1,358 compute and two geometry programs. [Koei Tecmo archives](../../../docs/reference/shaders.md#g2s-containers-in-ktgl-rdb-archives)

## Running on the Mac

Use `--platform mac` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py) and run its printed command with `DM_METAL_HUD=1`. On the keyboard, **J** is **A**, **Return** is **+**, and **WASD** maps to the left stick.

The **Frame rate** setting defaults to 60 fps. Choose 30 fps to restore the game's original timing. From the terminal, use `DM_FPS_TARGET=30` for the original mode.

## Mac validation

December 8, 2026, Mac mini (Apple M6, 16 GiB), macOS 27.2.1 (26B131), Xcode 27.2 (27B52), shader chain `d593a9e54a01`. The development build compiled all 27,510 shaders. A windowed run with the Metal HUD took about 3 minutes 51 seconds from a fresh save through the first-run settings and rendered opening to the first battle tutorial. The settings save committed, audio logged zero underruns, and the host shut down cleanly.

### Frame rate

The Switch build sets a two-tick interval at 60 Hz and writes it again after the first-run settings. Forcing the host's present interval to one tick left the game submitting at 30 fps. The [profile patch](patches.py) maps two ticks to one at the native reader shared by NVN presentation and the engine's update rate. Other interval values and the disable flag retain their original meaning. The [runtime selector](../../../docs/reference/frame-rate.md#runtime-selectable-60-fps-function-matched-cuts-fps_60) runs the original reader at 30 fps. The rule locates the 24-byte interval reader structurally beside the 12-byte refresh-rate reader, deriving the registers and field offsets (`+0x288` in 1.0.0, `+0x28c` in 1.2.1) from the decoded instructions. Both 1.0.0 and 1.2.1 rewrote byte-identical to the earlier fingerprinted rule without fixed offsets. Gameplay validation below used 1.2.1.

With the game's original two-tick present interval on a 60 Hz display, 1920 × 1080 game output and a 1280 × 720 drawable, the opening cutscene submitted **29.8 fps** (106–116 s, 34.38 ms p95 frame time). Standing still at the first battle tutorial submitted **29.9 fps** (202–212 s, 34.66 ms p95). Rates count frame submissions over each 10-second window. The drawable did not supply usable presentation timestamps during these samples.

Two fresh-save runs on the same machine and display used the same rewritten executable, inputs and 10-second sample windows. The opening (105–115 s) went from **29.9 to 59.4 fps** (p95 from 34.73 to 18.21 ms). The stationary battle tutorial (182–192 s) went from **29.9 to 59.5 fps** (p95 from 34.66 to 17.98 ms). The engine reported 30 updates per second with two ticks and 60 with one tick. Both runs showed the same cutscene shot at about 104 s and the same battle prompt at about 193 s. Draw counts settled into the battle tutorial at about 153 s in both runs.

The run reported one 111 ms Metal residency commit while the host added the 1,200 MiB whole-pool buffer for indirect indices. It also reported a buffer texture in slot 14 of pixel shader `97c11170c0051890`. The translated shader branches to a normalized 2D sample there, and the host binds its zero texture for that mismatch. The run showed no visible defect attributable to the binding. The original hardware's result for that sample is unverified.

Both frame-rate modes logged the slot 14 texture-type mismatch for `97c11170c0051890` and `ac7434bb8cfea34f`.

## Open

- On-device iOS gameplay validation with the 16 GiB alias layout (`mem_alias 0x400000000`) and 15 GiB `alias_only` reservation cut remains open (requires `com.apple.developer.kernel.increased-memory-limit`; unentitled ~6 GiB iOS builds fail fast at `mem_init_once` instead of crashing at `0x11800290`). Final Mac and iOS packages were skipped.
- Later gameplay, the standalone base version and DLC content remain untested.
