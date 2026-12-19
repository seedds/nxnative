# Cars 3: Driven to Win (`01008D1001512000`)

Version 1.0.0 (v0). SDK 0 (`nnSdk-0_12_17`; the `sdk` module carries no version string the host can read, so `[RED] sdk: no SDK version string` is logged and SDK-dependent behaviour takes the newer SDKs' side), NVN. Modules `main`, `subsdk0` (nn::sf), `subsdk1` (NintendoSDK_NVN), `subsdk2` (NintendoSDK_libcurl) and `sdk`.

## Tested

- Mac app, Apple silicon MacBook Air, macOS 26, a GameSir G8 controller: the intro videos, the title menu, the intro level with its cinematic, and the first level to its end, with no crash. No long session, no second language, no iPhone.
- The 1,216 shaders compile for the Mac app (`DM_MSL_DIR`).

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000` | [`game.tsv`](game.tsv) | the survey's values, unchanged: the game booted with them |
| `app_pool 0xCD500000` | `game.tsv` | the survey's guess from the heap `main` sets (pool less 64 MB); not tuned |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares none |
| SDK 0 address space layout | `hle_oldlayout.c` | see [memory](../../../docs/reference/memory.md) |
| 36-bit HIPC buffer descriptors | `sf_desc_addr` in `hle_sf.c` | see [services](../../../docs/reference/services.md) |
| command memory callback not re-entered | `cmd_alloc` / `ctl_put` in `hle_nvn.c` | see [NVN objects](../../../docs/reference/nvn-objects.md) |
| `shaders.zip` as a `PK\xff\xff` zip and its length-prefixed members | `shader_split.py` | see [shaders](../../../docs/reference/shaders.md) |

No game-specific code cuts.

## Memory

- **Resolved: abort in `ThreadManager::CreateThread`.** `nnosInitialize` (`sdk+0x8c5fc`) builds `AddressSpaceAllocator(0x8000000, 0x1000000000, 0x4000)` (ASLR) and `(0x8000000, 0x80000000, 0x4000)` (stacks); the constructor is `sdk+0x8a318`.

## Services

- **Resolved: `audren:r` command 7 crashed.** The SDK writes 36-bit addresses into its descriptors.
- **Unresolved:** `[RED] audren:u: a voice sends to a splitter, which the host does not follow (0)`. Music and effects play; they were not compared with a console.

## Graphics

- **Resolved: freeze and stack overflow at "Press A", then `FATAL NVN command memory` after the first button press.** The game's command memory callback (`main+0x57838`) fences the full chunk through the buffer it is filling.
- **Unresolved:** `[RED] NVN address lookup of an unknown name: nvnDeviceWaitForError`; the game has not been seen to call it.
- Not compared: the shader key window. The control section is about 0x7d0 bytes; the host's window is 0x880. `DM_NVN_SHDUMP=dir` would show a mismatch.

## Files and shaders

- RomFS: 5,068 files, 4.2 GB. The shaders are in `shaders.zip` members (`.vp`, `.fp`, `.cp`), 1,216 in all (4 compute).
- `pso_manifest.tsv` is empty: recorded on the Mac with `DM_PSO_MANIFEST=off DM_PSO_RECORD` it would seed the prewarm.
