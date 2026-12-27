# Pikmin 3 Deluxe (`0100F4C009322000`)

Update 1.2.0 (`v327680`), SDK 8.2.0. **32-bit ARM (AArch32)** title (`main.npdm` 64-bit flag clear, 100% ARM32 code, 0 Thumb functions) translated ahead-of-time to native AArch64 (`dm/tools/arm32_xlate.c` + `dm/host/arm32_entry.S` + `dm/host/hle_arm32.c`). Nintendo EPD / Eighting engine (`nx_carrot.nss`, `sead` + NintendoWare `G3d` / `Ui2d` / `Vfx` / `Font` / `Atk`) rendering with **NVN** (API 53.313, 1280x720 swapchain, upper-left origin, present interval 2 = 30 fps native). Audio runs through NintendoWare `nn::atk` over the host `audren:u` service (`dm/host/hle_audren_sv.c`, REV7) and `nn::audio::AudioOut` for movie audio (`dm/host/hle_audio.c`). Intro and cutscene movies decode H.264 video (1280x720, 30 fps) via VideoToolbox and AAC audio via AudioToolbox through `movie::Decoder` (`dm/host/hle_movie.c`, `subsdk0` = `NintendoSDK_movie-8_2_0-Release`). Modules: `main`, `subsdk0`, `sdk`.

On the Mac (Apple M4 Pro, headless Mac host `dmhost` with Metal shaders and shared fonts): boots cleanly to the animated 3D title screen, accepts `L+R` and menu input through `Story Mode` -> `1 Player` -> `NEW` -> `Normal`, plays the full 1280x720 H.264 + AAC opening movie to completion (3,481 video frames at 30.0 pictures/s, 2,720 audio frames) and tears down both decoders cleanly, then enters Day 1 live 3D gameplay with Captain Charlie in the Distant Tundra (verified stick movement, depth of field, snow/foliage/HUD rendering, active `audren:u` audio, transactional save commit, zero crashes, zero unmapped shaders, and zero ARM32 fallback instructions). Measured **30.0 fps** locked in Day 1 3D gameplay (frame time p50 33.33 ms, p95 33.90 ms, max 34.97 ms over 300 frames; GPU p50 10.00 ms, p95 11.57 ms; NVN submit+present p50 6.08 ms; 3.20 GB resident, 819 MB GPU allocated; title screen also locked at 30.0 fps, GPU p50 16.66–17.81 ms; opening movie locked at 30.0 fps, GPU p50 1.78–2.04 ms).

Remaining validation: extended Story Mode / Mission Mode / Bingo Battle gameplay, an intermittent black/silent title-fade boot race observed once across seven boots, and final Mac `.app` / iOS `.ipa` packaging (skipped for this milestone).

## What it needs

| Setting | Where | Why |
|---|---|---|
| `arch 32` | [`game.tsv`](game.tsv) | 32-bit ARM (AArch32) binaries translated AOT via `dm/tools/arm32_xlate.c` into `.bin`, `.tr.bin`, `.tr.idx` and `.fixups.tsv` |
| `modules main subsdk0 sdk` | [`game.tsv`](game.tsv) | load order as on Horizon (`subsdk0` = `NintendoSDK_movie-8_2_0-Release`) |
| `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | 32-bit address space (`nninitStartup` requests all available `app_pool`, fitting inside the 3.218 GiB `ARM32_HEAP_SIZE = 0xCE000000` heap) |
| 11,163 NVN shaders | `shader_split.py` / `dmsh_build.py` | 11,123 RomFS shaders (`.szs` SARC archives, `.bfsha`, `.bfres`, `#SEADPRIM#var0`) + 40 `main` shaders (`11,163 / 11,163` translated and compiled cleanly to Metal) |

## Found on this game

- **Opening movie sound at twice the speed, stuttering (`dm/host/hle_movie.c`):** the opening movie's audio is HE-AAC (AAC-LC 24 kHz + SBR to 48 kHz), its configuration passed as `esds`; the host read only `csd-0` and decoded plain AAC-LC at 24 kHz, half the samples the game's 48 kHz movie output expects. → [AAC's configuration comes as `esds`; HE-AAC is decoded with SBR](../../../docs/reference/movies.md#aacs-configuration-comes-as-esds-he-aac-is-decoded-with-sbr)
- **SARC trailing empty members past unpadded EOF (`dm/gfx/tools/shader_split.py`):** 135 `.szs` archives contain trailing 0-byte `exist.bin` members whose aligned data offset lies past the unpadded payload length (`s == e` within 256 bytes of EOF); allowing empty trailing members recovered 521 shaders with zero `[RED]` errors.
- **ARM32 translator fixes (`dm/tools/arm32_xlate.c`):**
  - `read_reg` PC-relative scratch register (`REG_X26` instead of `REG_X16`) so `emit_load_guest_pc` at `.text` offsets `>= 16 MiB` (`main` PLT at `+0x10fcff0`) does not clobber the shifter operand in `REG_X16`.
  - ARMv8 A32 `CRC32{C}{B,H,W}` lowering (`main+0x10eb1c0`).
  - 64-bit-element NEON D-register (`Q=0`) `VADD`/`VSUB`/`VQADD`/`VQSUB`/`VSHL`/`VSHR` lowered via AArch64 `2D` into scratch `v18` (AArch64 has no `1D` vector form and raises `SIGILL` on `Q=0` with `size==3` / `immh>=8`).
  - `VDUP.32/16/8` swapped `B` (bit 22) and `Q` (bit 21) decoding fixed (corrupted `sdk` `__floatscanl`), and dead bogus `a64_bfm` removed from `VMRS Rt, FPSCR`.
  - Plain `LDREX`/`STREX` emitted as acquire/release `LDAXR`/`STLXR` so Apple Silicon's wider OOO load speculation cannot read stale critical-section state past `sead::mc::JobQueue` spinlock acquires that omit a trailing `DMB` (resolved a frame-42 `JobQueue::waitAll` deadlock).
- **ARM32 host, audio, and movie support:**
  - Expanded `ARM32_HEAP_SIZE` to `0xCE000000` (`dm/host/arm32.h`) and `ARM32_AUX_SIZE` to `0x05000000` (80 MiB); since then 96 MiB, `0x0A000000..0x10000000`, shared with the system fonts ([why](../../../docs/reference/memory.md#system-fonts-and-movie-input-in-the-same-memory-of-a-32-bit-game)).
  - Added 32-bit `svc 0x34` (`WaitForAddress`), `svc 0x35` (`SignalToAddress`), `svc 0x45` (`CreateEvent`), `custom_nvnMemoryPoolMapVirtual` (32-bit `physicalPool` pointer inside 40-byte `NVNmappingRequest`), and re-entrant `arm32_call` / `arm32_call6` (`dm/host/hle_arm32.c`).
  - Auto-generated ARM32 bridges for empty `g_nops[]` NVN functions including `nvnCommandBufferSetShaderScratchMemory` (`dm/tools/gen_arm32_bridges.py`).
  - Added `audren:u` REV7 `MixInParameterDirtyOnlyUpdate` (`0x20`-byte `{0xcafebabe, dirty_count}` prefix + dirty mixes indexed by `mix_id`) in `dm/host/hle_audren_sv.c`.
  - Added 32-bit `AudioOutBuffer.ptr` guest-address translation in `dm/host/hle_audio.c`.
  - Added full 32-bit ARM support to `movie::Decoder` (`dm/host/hle_movie.c`, `SetDataAndCapacityEPvj`, 8-byte `Decoder` layout, guest32 input buffer pool, re-entrant `arm32_call` SDK helpers, 4-byte `DecoderEvents`) and registered host-spawned ARM32 helper threads in `hle_thread.c` (`dm_thread_register_host`) / `hle_guestthread.c`.
- **NVN consecutive submit coalescing (`dm/gfx/nvn/nvn_queue.inc`):** Pikmin 3 Deluxe's GX2-to-NVN wrapper submits ~1,850 single-draw `nvnQueueSubmitCommands` per frame; coalescing consecutive already-queued `NQ_COMMANDS` nodes on the same queue and frame into one Metal submission cut title-screen render passes from 1,852 to ~700–770/frame (GPU p50 49.5 ms -> 16.7–17.8 ms, ~17 fps -> locked 30.0 fps; Day 1 3D gameplay locked at 30.0 fps, GPU p50 10.0 ms).
