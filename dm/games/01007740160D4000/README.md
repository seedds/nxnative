# DUSK (`01007740160D4000`)

The [profile](game.tsv) registers Switch update 1.02 (`v131072`) over the base game. It runs Unity 2020.2.0f1 IL2CPP with FMOD, Nintendo SDK 10.4.1 and NVN 53.313. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. No DUSK-specific code patches are needed.

## Found on this game

- **Resolved** — The shader split stopped at `Data/Resources/unity default resources`. The [Unity reader](../../../docs/reference/shaders.md#unity-shader-layouts-written-out-for-players-without-bundles) now recognizes the stripped 2020.2 Shader layout. All 106 Shader and four ComputeShader objects read to their exact ends. The compute layout already matched the 2020.3 reader.
- The split found 18,742 stages under `Data/` and 11 in `main`. DUSK sets the NVN near depth to zero, so the pipeline prebuild uses the same vertex entry as live draws.
- The NPDM declares 16 MiB of system resource. Unity reserved 3.14 GiB for StandardAllocator and the live regions reached alias +4.31 GiB during the 15-second startup check.

## First level load

**Resolved** — The startup check missed the allocations after the opening movie. With the 4.375 GiB alias limit, the largest remaining gap was under 10 MiB. Unity got a null base for a 16 MiB block. The store at `main+0x6a71c8` clears the block trailer at base + size − 32 and faulted at `0xffffe0`.

Keeping the same SDK address-region patches with a 64 GiB alias region let the first room load. The last reservation ended at `0x11803f000`, just past the smaller layout's `0x118000000` limit. The [allocator reservation](../../../docs/reference/memory.md#sizing-the-pool-and-alias-region-for-virtual-address-memory) now uses `stdalloc_cap 0xb8000000` (2.875 GiB). That leaves space for the 62 MiB SDK node area, 1.17 GiB of later regions including alignment gaps, and 256 MiB of headroom. The application pool stays at hardware size.

## On the Mac

Run [the NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`, then run the command it prints. Set `DM_METAL_HUD=1` to show the Metal HUD. Press **J** (Switch **A**) to start, confirm the first episode and choose **Accessible**. Confirm the prompt to continue into the opening movie.

The development build compiled all 18,753 stages with no unresolved bindings. Of 9,343 pipeline pairs, 9,331 bases prebuilt, 12 were left for live draws and none failed. With `DM_ALIAS_SIZE=0x118000000` and the profile cap, the last live region in the first room ended at +4.114 GiB. The run exited cleanly with no runtime `[RED]` lines or reported audio underruns.

## Frame rate

On Apple M6 with macOS 27.2.1, the windowed development host ran at **60.0 fps** standing still in the first room with enemies active, audio and the Metal HUD enabled, at 1920 × 1080. Frames 4,901–5,500 covered 10.000 seconds of on-screen presentation time (`DM_NVN_TSV`, `@presented_ms`), excluding the movie, level load and screenshot. The 64 GiB comparison run also averaged 60.0 fps over 600 frames. The game sets its own frame rate.

The standalone base game, later levels, save reloads and iOS remain untested. Final Mac and iOS packaging was skipped.
