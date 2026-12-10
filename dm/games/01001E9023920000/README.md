# Trails in the Sky 1st Chapter, Asian release (`01001E9023920000`)

Update 1.0.6.1 (`v393216`, Korean / Simplified and Traditional Chinese) uses Nihon Falcom's SORA engine, Nintendo SDK 19.3.13 and NVN, as in the [international release](../01002C9022770000/README.md) (`01002C9022770000`), whose note describes the shared engine and memory settings. `subsdk0` (`ca7f78a0…`) and `sdk` (`7bba185a…`) match international 1.0.6; `main` (`6656ba1b…`) and the localized RomFS layout (`movie_sc/`, `*_kr`/`*_sc`/`*_tc`, no English data) are this regional release's own, so it keeps its own profile rather than colliding with `01002C9022770000`'s `v393216` (1.0.7).

## Allocator reservation

In `main` `6656ba1b…`, the SORA allocator initializer moved to `main+0x57466c` (still `0x290` bytes, with `fmov d0, #10.0` at `+0x88` = `main+0x5746f4`), so 1.0.6's full-function fingerprint missed it ([PR #3620](https://github.com/seedds/nxnative/pull/3620), [PR #176](https://github.com/seedds/nxnative/pull/176)). Both 1st Chapter profiles now share the import-anchored SORA allocator cut (`sora_allocator_reservation` in [`dm/tools/engine_patches.py`](../../tools/engine_patches.py), imported by [patches.py](patches.py)), which locates the sole `nn::os::AllocateAddressRegion` caller and verifies the 64 KiB-aligned capacity multiplication, 2 MiB round-up and sole post-call tail-range subtraction before rewriting `fmov d*, #10.0` → `#2.75`. The Mac loader restores the original instruction under its 64 GiB alias region (`alias_only=True`).

## iPhone playtest

- **iPhone 18 Pro Max (A20 Pro, 8 GB, iOS 27.0.1), 2026-12-02 (`xcl1989`, [#877](https://github.com/seedds/nxnative/issues/877), [#3620](https://github.com/seedds/nxnative/pull/3620)):** 1.0.6.1 (`v393216`) built through NX2Apple v1.5.3's shared shell with the 2.75× allocator cut (Mac iPhone-layout region check passed at 3.10 GiB within the 3.375 GiB alias region), 16.0 GB `romfs.img`, `DM_LANG=zh-Hans`, `DM_FPS_TARGET=30`.
- Booted to the title, started a new game, wrote and reloaded saves (`save000`, `save015`), and ran all 6,600 shaders with no `[RED]` line. Frame 300: p50 16.67 ms, GPU 2.33 ms p50 / 4.71 ms p95, 1,081 MB resident, 2,424 MB GPU-allocated, thermal state 0, 7,110 MB headroom, 1.50 GB mapped of the 3.375 GiB alias region.
- Follow-up playtest (2026-12-02, [#877 comment](https://github.com/seedds/nxnative/issues/877#issuecomment-7338341052)): loaded converted Steam 1.0.6.1 saves and played through battles, transitions, menus, saves and areas past Rolent (the Esmelas Tower road and beyond) with no `[RED]` line, crash or visual glitch.

## Mac playtest

Contributor `leoli-dev` ([PR #176](https://github.com/seedds/nxnative/pull/176)) ran a 44-minute Mac session (157,214 frames) on `6656ba1b…` from the title through the prologue and Rolent guild dialogues at 60 fps (p50 16.65 ms, p95 17.4 ms, 2.97 GB resident, no `[RED]` line).

## Open

- `6656ba1b…` is not local here, so the new import-anchored `sora_allocator_reservation` rule was verified offline against international 1st Chapter 1.0.0 / 1.0.6 and 2nd Chapter 1.0.0 / 1.0.4, and still awaits a direct rewrite confirmation on Asian 1.0.6.1.
- iPad hardware, the base game (`v0`), and later Asian updates remain unchecked.
