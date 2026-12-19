# GRIME (`0100F300169B6000`)

The profile registers Switch update 1.3.9 (`v458752`) over the base package. The title screen labels it 1.3.9c. It uses Unity 2021.3.30f1 IL2CPP, Nintendo SDK 16.2.6 and NVN, with FMOD and NintendoSDK_movie. The standard host loads `main`, `subsdk0` and `sdk`. [Game profile](game.tsv)

## What it needs

- The NPDM declares 16 MiB of system resource. The uncapped heap check found no conventional heap. StandardAllocator reserved 3.14 GiB at startup, and mappings reached +4.25 GiB in the 4.375 GiB alias region before Unity crashed at `main+0x3fbed4` writing decompressed asset data to a null destination. The existing `stdalloc_cap` limits that reservation to 1 GiB, preserving the 3.21 GiB application pool and leaving room for Unity's own regions. With the cap, a shaderless boot using the same alias size ran for seven seconds and exited cleanly. The address-region check reached +3.12 GiB in the first 15 seconds of `nnMain`. [StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)
- The SDK matches the shared node-area and size-class alignment rules. Unity copies the `ALLOC_BUCKET` name into a structure, so the rewriter's probe for a name passed directly to the initializer leaves the bucket reservation alone.
- The standard Unity splitter found 100,500 shader stages from `Data/` and `main`. The game selects near-zero NVN depth, so the profile uses the same mode for offline pipeline bases.

## Frame rate

The profile defaults to 60 fps and the **Frame rate** setting also offers 30 fps. GRIME starts at two vblanks per frame. The rewriter finds the current quality level's `vSyncCount` through Unity's registered getter on each build. At 60 fps the host sets the count to one and paces presentation to match. [Unity frame pacing](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

On the M6 Mac mini, the same fresh-save route reached the movement prompt at both settings. In the 20-second window through the first room, Unity averaged 30.8 fps at the 30 fps setting and 60.8 fps at the default. Median frame time in the last 300 frames fell from 33.00 ms to 16.66 ms. Unity's render and physics clocks tracked wall time within 0.4% in the opening and first room at both settings. Both runs exited cleanly with zero missing shader diagnostics.

## Mac validation

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac --seen-shaders` and use the printed run command. At the title select **Start**, then **Create a New Save** in the first slot. On the Mac keyboard, J is A. [Shader list for the tested opening](shader_seen.tsv)

The development build used an Apple M6 Mac mini, macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and shader chain `da51882ee408`. Runs used the 4.375 GiB alias region with the Metal HUD and audio enabled. The title and save selection rendered, a new save committed, and the opening cinematic reached the first room and its left-stick prompt. The last live region ended at +4.08 GiB. In the last 300-frame window, median frame time was 32.05 ms and p95 was 38.47 ms with the partial library.

The final development shader pass compiled all 356 selected stages, including two cover stages and the 16 stages that the first-room run reported missing. There were zero unresolved binding slots or offline pipeline compile failures for the selected shaders. The partial library omits the full-build stamp and uniform extent tables, which the host reports at startup.

## Open

- Movement and combat, save reload, the base package on its own, the complete Mac shader library and iOS runtime validation remain open. The final Mac app and iOS IPA builds were skipped.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
