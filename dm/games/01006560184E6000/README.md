# Mortal Kombat 1 (`01006560184E6000`)

Update `v1900544` (display version 1.29.0), SDK 15.3.2. The survey identifies Unreal Engine, Wwise and Havok, with NVN graphics and modules `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. This is a **profile-only bring-up**. The game has not launched in the development host, and no gameplay is verified.

## What the profile needs

| Setting | Evidence and status |
|---|---|
| `modules main subsdk0 sdk` | Surveyed module imports; `subsdk0` is NintendoSDK_movie. |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | Provisional 5 GiB guest layout from the generated profile. The Mac address-region check reached alias +62.06 GiB in the first 15 seconds of `nnMain`, within its 64 GiB Mac alias region; later gameplay allocation is unmeasured. |
| `sys_resource 0xc00000` | NPDM declares 12 MiB of system resource. |
| `depth_mode zero` | The check boot calls `nvnDeviceSetDepthMode` with near zero; offline pipeline bases need the matching mode. |
| `shader_groups ShaderArchive-Global-=global ShaderArchive-MK12-=game` | Decoded global and MK12 shader-code archives. |

The heap check reported only 0.01 GiB. It was a short startup measurement, not evidence that the full game fits or runs. The profile does not set a worker count; `J` controls scanner concurrency. On memory-constrained Macs, use a low `J` (for example `J=1`) when running the build script.

## Files and shader scan

- The update survey contains 502 RomFS files totaling 42.37 GB. It includes 213 `.bk2` movies, 57 `.mp4`, three `.mov`, one `.pak`, two `.ucas` and two `.utoc` files.
- The main game pak is about 4.93 GB and is archive-only for shader extraction. The adjacent `MK12-Switch.utoc` has 257,532 export bundles; its associated `.ucas` is about 25.83 GB. The split also decodes shared shader archives: the global archive is about 13.8 MB and the MK12 archive about 3.17 GB.
- Unreal's `OodleLZ_Decompress` decoded 131,586 records with zero failures, producing about 3,024.8 MB of shader data. This archive decode completed; the later shader split did not.
- The previous generic scan stalled around file 490 of 501 while reading the large `.ucas`; the worker was stopped before an IPA or completed shader split was produced. The indexed IoStore routing fix is intended to scan TOC-selected export bundles instead of treating the entire container as a loose file. This title has not yet completed a post-fix split, so that result remains to be confirmed.
- Bink 2 `.bk2` files are skipped by their `KB2n` header. The scanner rotates worker processes in batches of 48 and now reports each active file alongside its count progress, so long jobs expose the current work and release retained worker allocations.

## Build and validation

Build from the game's NSP folder with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`. The profile and general scan fixes are available for this build, but this repository change contains no generated game data, completed IPA or gameplay result.

## Found on this game

- [Unreal IoStore export bundles are missed beside an archive-only pak](../../../docs/reference/shaders.md#unreal-iostore-export-bundles-are-missed-beside-an-archive-only-pak)

## Open

- Complete a post-fix shader split and inspect its key coverage and resource use.
- Produce an IPA and test startup, title, matches, movies, audio, DLC and longer sessions on the Mac. iOS compatibility is also unverified.
