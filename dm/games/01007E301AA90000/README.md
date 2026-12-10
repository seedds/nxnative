# Professor Layton and the New World of Steam (`01007E301AA90000`)

The [game profile](game.tsv) registers Switch update 1.0.1 (`v65536`) over the base cartridge image (`v0`). The game runs on Unreal Engine 5 (5.5/5.6 `FMallocBinned3` vtable layout, getter slot 26) with CRIWARE, Nintendo SDK 21.4.2, `NintendoSDK_movie` (`subsdk0`), 5 registered NRO modules, and NVN 55.15. It boots and plays on the Mac development host through language and button setup, the 1080p opening movie, title screen, `nn::swkbd` save naming, file creation, and the Chapter 1 opening 3D scene in Steam Bison.

## Shaders

Two IoStore shader libraries (`ShaderArchive-IoStore-117bff66545ede45.ushaderbytecode` with 9,019 shaders and `ShaderArchive-IoStore-a1b6036ed3d34cc5.ushaderbytecode` with 3,279 shaders) hold 12,298 untagged Switch shader records, yielding 12,173 unique stages (7,540 pixel, 1,792 vertex, 2,839 compute, 2 geometry). All 12,173 shaders translated and compiled for the Mac with zero failures. The game selects upper-left window origin and near-zero depth, so the profile sets `depth_mode zero`.

## Address space and memory

The NPDM declares 20 MiB of system resources. The shared SDK rule cuts the address-region node area to 62 MiB (`sdk+0x14fbf0`, `sdk+0x14fc5c`), and the shared Unreal rules cap the 62 GiB engine reservation (`main+0x21c4c8`, 0.79 GiB mapped in the 15-second boot check; 4.06 GiB on the iPhone 4.375 GiB alias layout) and replace `FMallocBinned3` (`main+0x21c4e8`, vtable `main+0x813a9d0`, slot 26) with the host malloc zone.

Process footprint during the windowed Mac run stayed steady at 2,583–2,591 MiB on setup screens, 3,057–3,069 MiB on the title menu and file select, and 3,849–4,004 MiB in the Chapter 1 Steam Bison 3D scene.

## Mac verification and frame rate

Tested on 2026-12-10 on an Apple M6 Mac (16 GB RAM, macOS 27.2.1, Xcode 27.2) in a visible window with audio and the Metal HUD enabled (`DM_WINDOW=1 DM_AUDIO=1 MTL_HUD_ENABLED=1 DM_SHOW_FPS=1`) at stock timing (present interval 1, game-paced at 30 fps). Across 29,100+ presented frames the game logged zero runtime `[RED]` lines, zero skipped draws, and zero crashes. Both 1080p intro movies decoded cleanly via `subsdk0` (4.94 ms average per packet). Audio stream #1 had 0 underruns across 186,000 callbacks; stream #2 had 2 brief underruns (5.0 ms zero-padded) during the initial Chapter 1 load transition and 0 during menus and cutscenes.

| Scene | FPS (300-frame samples) | Frame time p50 / p95 | GPU p50 | Footprint |
|---|---:|---:|---:|---:|
| Language & button setup | 29.9–30.0 | 33.4 / 34.5 ms | 1.4–2.1 ms | 2,587 MiB |
| Title screen & file select (`Ver. 1.0.1`) | 29.9 | 33.4 / 34.6 ms | 1.7–4.0 ms | 3,061 MiB |
| Opening movie & Chapter 1 title card | 29.9–30.0 | 33.4 / 34.3 ms | 4.5–5.3 ms | 3,201–3,445 MiB |
| Chapter 1 opening 3D scene (Steam Bison) | 29.9–30.0 (28.6 during load spike) | 33.4 / 34.9 ms | 1.8–6.2 ms | 3,849–3,973 MiB |

## Found on this game

- **Resolved: crash in `sdk` `DT_INIT` via devirtualized `FMallocBinned3` TLS callbacks.** `nninitStartup` passed two `nn::os::SetMemoryAllocatorForThreadLocal` callbacks (`main+0x21c520`, `main+0x21c550`) that tail-called `FMallocBinned3::MallocExternal` (`main+0x8fb60`) and `FreeExternal` (`main+0x905d0`) directly on the static allocator object instead of dispatching through its vtable, bypassing the host allocator installed at `OBS_UE_MALLOC`. [Devirtualized FMallocBinned3 thread-local allocator callbacks](../../../docs/reference/memory.md#devirtualized-fmallocbinned3-thread-local-allocator-callbacks)
- **Resolved: 4 FP64 compute shaders rejected by `uepak.raw_record`.** Four compute shaders in `ShaderArchive-IoStore-a1b6036ed3d34cc5.ushaderbytecode` append NV assembly text past `+0x878`, giving control sections larger than `0x880` (`0x8188` to `0xe4ba8`, matching `+0x20`). [Untagged Unreal shader records with extended Maxwell control sections](../../../docs/reference/shaders.md#untagged-unreal-shader-records-with-extended-maxwell-control-sections)

## Driving it on the Mac

Build the Mac development host with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the printed `dmhost` command with `DM_WINDOW=1 DM_AUDIO=1`. On a fresh save: press `Down`, `Down`, `A` on **Select Language**, `A` twice to confirm, hold `A` (~2 s) on **Button Settings**, `A` to confirm and dismiss **Auto-Saving**, `A` on the title screen, `A` on **New Game**, enter a save name via the text prompt (or `DM_KBD=Layton`), `Down`, `A`, then `A` to create and confirm slot 1.

## Open

- Puzzles, later chapters, and save reload remain untested. Final Mac app and iOS IPA builds were skipped, and iOS device behavior remains unverified.
