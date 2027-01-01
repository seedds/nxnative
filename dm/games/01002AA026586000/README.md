# Maid of Salvation (`01002AA026586000`)

The [profile](game.tsv) registers Switch update 1.1.3 (`v65536`) over the base game. It uses Unity 2022.3.62f2 IL2CPP, FMOD, Nintendo SDK 19.3.14 and NVN. The movie library is in `subsdk0`.

## Memory and graphics

The NPDM declares 16 MiB of system resources. The shared SDK rewriter matched the AddressRegionManager node area. In the first 15 seconds of `nnMain`, Unity reserved 3.14 GiB for StandardAllocator and the highest region reached +4.14 GiB within the 4.375 GiB alias region. Loading Ruins of the Western Wind reached +5.00 GiB on the Mac. The automatic SDK limit leaves the original request intact because it fits at startup.

The profile keeps the standard application pool and sets `stdalloc_cap` to 2 GiB. This works around the smaller virtual address space on unentitled iOS devices. The cap applies on Mac too. With `DM_ALIAS_SIZE=0x118000000 DM_STACK_SIZE=0x10000000` on Mac, the live regions reached +4.05 GiB at the movement tutorial. StandardAllocator had mapped about 123 MiB of its reservation there.

Unity sets near depth to zero at startup, so the profile uses the same depth mode for offline pipeline preparation.

The split found 55,198 shader stages, 55,187 in `Data/` and 11 in `main`. The [observed shader list](shader_seen.tsv) covers 131 keys for a partial Mac build. The [prewarm list](pso_manifest.tsv.gz) contains 68 distinct render pipelines recorded through the first movement prompt.

## Mac verification

Press A at the title, choose **New Game → Normal**, press B to skip the illustrated prologue and use A to advance Shizuka's dialogue in Ruins of the Western Wind. Stop at the left-stick movement prompt.

On an Apple M4 Pro running macOS 27.2.1, the windowed development host displayed 600 frames in seconds 70–80 of the run (60.0 fps standing still, 16.66 ms median game frame time, 17.52 ms at the 95th percentile). This used the smaller layout above, audio and the Metal HUD on, and the game's own frame rate. The only red diagnostics were the expected missing full-build stamp and constant-buffer table for a partial shader build. No requested shader failed to load and the host exited cleanly.

The base game alone, later areas, combat, the full shader library, final Mac and iOS packages and on-device behavior remain unverified.
