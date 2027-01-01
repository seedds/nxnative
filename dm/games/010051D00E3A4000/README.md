# Rune Factory 4 Special (`010051D00E3A4000`)

Update 1.0.1 (v65536), SDK 6.5.0. **32-bit ARM (AArch32)** title (`main.npdm` 64-bit flag clear, 100% ARM32 code, 0 Thumb functions) translated ahead-of-time to native AArch64 (`dm/tools/arm32_xlate.c` + `dm/host/arm32_entry.S` + `dm/host/hle_arm32.c`). Hakama / Marvelous engine rendering with **NVN** (1280x720 swapchain, lower-left origin, GL depth mode `near=-w`; an EGL context is created at startup but unused for frame rendering). Audio runs through NintendoWare `nn::atk` (`Rune4_sounddata_e.bfsar`) over the host `audren:u` service (`dm/host/hle_audren_sv.c`, REV6). Modules `main` (`RF4NX.nss`), `subsdk2` (`multimedia`) and `sdk` (`nnSdk-6_5_0-Release`); `subsdk0` (`glslc`) and `subsdk1` (NVIDIA OpenGL) are not loaded.

On the Mac (Apple M4 Pro, headless Mac host `dmhost` with Metal shaders and shared fonts): boots through XSEED and HAKAMA logos to the animated 3D title screen, accepts gamepad input (`Story Mode` -> `New`) into `Spring Day 1` and the opening 3D airship scene, with active audio (`audren:u` rendering non-silent frames), transactional save commit, zero crashes, zero unmapped shaders, and zero ARM32 fallback instructions. Measured **60.0 fps** locked (frame time p50 16.67 ms, p95 16.71 ms, max 16.81 ms; GPU p50 0.48 ms; CPU 6–8% of one core, 0.14–0.18 W; 668 MB resident).

Remaining validation: extended gameplay beyond the opening airship scene, `.mp4` movie playback, and final Mac `.app` / iOS `.ipa` packaging (skipped for this milestone).

## What it needs

| Setting | Where | Why |
|---|---|---|
| `arch 32` | [`game.tsv`](game.tsv) | 32-bit ARM (AArch32) binaries translated AOT via `dm/tools/arm32_xlate.c` into `.bin`, `.tr.bin`, `.tr.idx` and `.fixups.tsv` |
| `modules main subsdk2 sdk` | [`game.tsv`](game.tsv) | load order as on Horizon (`subsdk2` = multimedia); `subsdk0` (`glslc`) and `subsdk1` (NVIDIA OpenGL) are not loaded |
| `sys_resource 0x0` | `game.tsv` | 32-bit address space with no virtual address memory (`SetHeapSize` 0.88 GB inside the 3.125 GB guest32 heap) |
| 27 NVN shaders | `shader_split.py` / `dmsh_build.py` | 3 `.bfsha` archives (`billboard.bfsha`, `notexture.bfsha`, `rf4cmv.bfsha`), `.bfres` embedded `BNSH`, and built-in `main` shaders (`27/27` translated and compiled cleanly to Metal) |

## Found on this game

- **32-bit ARM (AArch32) AOT static binary translation:** `dm/tools/arm32_xlate.c` translates 32-bit ARM NSO modules offline into relocatable AArch64 code (`.tr.bin`) and a flat word-to-code offset table (`.tr.idx`), with `dm/host/arm32_entry.S` and `dm/host/hle_arm32.c` providing the 4 GiB 32-bit guest window (`x28`), ELF32 loader/relocator (`dm/host/loader.c`), 32-bit Horizon SVC adapter (TLR `+0x1FC`, ARM32 register layouts for `CreateThread`, `WaitSynchronization`, `WaitProcessWideKeyAtomic`, `GetInfo`, `SendSyncRequest`), and auto-generated AAPCS-VFP 32↔64 HLE/NVN/GL bridge (`dm/tools/gen_arm32_bridges.py`).
- **`audren:u` REV5+ `RenderInfo` response section:** SDK 6.5.0 sends AudioRenderer REV6 updates whose response includes a 16-byte `RenderInfo` block after behaviour (`out + 0x28 = 0x10`, checked by `nn::audio::RequestUpdateAudioRenderer` before aborting on size mismatch). Added REV5+ `RenderInfo` and 32-bit guest pointer translation in `dm/host/hle_audren_sv.c`.
- **64-bit opaque `nn::fs` handle interning on 32-bit:** `hle_fs.c` tags `RomFS.img` file handles in bit 62 (`IMG_HANDLE << 4`) and returns 64-bit host `dirh_t *` pointers for directories; `hle_arm32.c` interns 64-bit out-handles (`Q`) into 16-byte-aligned 32-bit tokens (`0x40000000 | (slot << 4)`) and restores/frees them on by-value handle arguments (`H`/`X`).
- **`nvnProgramSetShadersExt` 32-bit struct stride:** on 32-bit ARM `NVNshaderDataExt` is 16 bytes (`{ uint64_t data; uint32_t control; uint32_t ext; }`) rather than 24 bytes; `hle_arm32.c` converts each stage to the 64-bit layout.
