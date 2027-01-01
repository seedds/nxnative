# No More Heroes 3 (`01007C600EB42000`)

Update 1.1.1 (`v262144`) over base `v65536`. The game uses Unreal Engine 4.26, Nintendo SDK 10.4.1, NVN 53.313, Wwise and NintendoSDK_movie (`subsdk0`). The Mac host reported both supplied DLC licences (6 and 8).

## Mac verification

The windowed development host on Apple M6, macOS 27.3 (26C62), Xcode 27.3 (27C47) reached the playable Deathman opening from a fresh save. The difficulty screen, movies, sprites, enemies and HUD rendered, the timer counted down and the player took damage while standing still. Stereo output started at 48 kHz. The run exited cleanly.

For a Mac development build use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`. Press J (A) to advance, choose Bitter, then move up to Yes and confirm with J. Press Return (Plus) when the skip prompt appears and again to skip the intro movie.

The check stopped in Deathman. The later 3D game, DLC use, full shader build and iPhone remain unverified.

## Frame rate

The game selects present interval 2 at startup and switches to 1 before the opening. The profile leaves that choice to the game. With the Metal HUD on, Deathman averaged **59.8 host fps** over 900 frames (8,701–9,600 in 15.05 seconds), with a median frame interval of 16.66 ms and a 95th percentile of 17.61 ms. These are NVN host intervals from `DM_NVN_TSV`. Metal supplied no usable on-screen presentation timestamps in this run.

## Memory

The game asks for a 62 GiB address region at `main+0x21f8440`. With `DM_ALIAS_SIZE=0x118000000` on the Mac, the shared Unreal hooks gave it 4.06 GiB inside the profile's 4.375 GiB alias region and replaced FMallocBinned3 (name getter slot 19). Resident memory reached 2,031 MiB during startup and measured 1,864 MiB at frame 10,500. [Unreal allocator and address space](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)

## Graphics

The version 11 pak contains two LZ4 shader archives, Global and JACKET. The split found 49,869 distinct shaders from 51,107 records. The partial test library used shaders requested at boot and matching keys from the existing 1.0.1 prewarm list. The first small selection omitted the difficulty labels. They rendered on replay with the expanded selection, with no missing shaders through Deathman. All 135 render and five compute pipelines recorded on replay were already in the seed list after accounting for zero padding.

The rewriter found `nvn.NumBufferedFrames=3` but could not verify the lock pattern for the [fourth buffer copy](../../../docs/reference/rendering.md#black-shapes-on-sprites-when-unreals-gpu-work-runs-late). It left the three copies intact. The opening captures showed no black silhouettes. Heavy GPU load remains untested.
