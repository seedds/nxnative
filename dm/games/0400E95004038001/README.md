# Xenoblade Chronicles 2 – Nintendo Switch 2 Edition

Program `0400E95004038001`, version 3.0.1 (`v0` in the merged NUP), SDK 21.4.4
for the Switch 2 (`Ounce`), NVN2 API 231.39, Monolith's engine and Wwise audio.
The loaded modules are `main`, `subsdk0` and `subsdk3` (NintendoSDK_movie),
and `sdk`. The other shipped modules are NintendoSDK_DLSS (`subsdk1`) and the
C library (`subsdk2`). The loaded modules and the shared host supply the imports.

## Current status

Mac opening tested from a fresh save on an Apple M6 Mac mini (16 GB, macOS
27.2.1, Xcode 27.2). The 3.0.1 title and menus rendered, all seven add-ons
mounted, stereo output initialized, and New Game on Normal reached the
King Crustip tutorial after playing and skipping the prologue. The 3840×2160
swapchain presented a 16.62 ms median frame while standing at the tutorial.
The full shader build produced all 22,561 Mac libraries on chain
`3f2b26d1773d` with no missing shaders reported on that route. The log recorded
one 142 ms residency commit during startup. The rest of the battle, later
areas, save/reload and add-on gameplay remain untested.

The Mac app built from the registered profile includes an `applegpu_g18g`
archive with 16,955 render-pipeline bases and 33 compute pipelines. The
packaged launcher reached the 3.0.1 title with a scratch save and found all
16 probed bases in that archive. On this Mac, the first launch took about
three minutes before the launcher log opened.

Build it from the NUP with `scripts/build_ipa_from_nsp.py <folder> --platform mac-app`.
On a fresh save, dismiss the Switch 2 Edition information screen, choose New
Game and Normal, then use Plus followed by A to skip the prologue.

## Address space

The NPDM declares 96 MB of system resource. The Mac's Switch 2 guest layout
provides a 128 GB alias region and a 9 GB application pool. Monolith's allocator
reserves two 60 GB virtual ranges through `main+0xb7bdc0`, reaching alias
+120.13 GB in the first 15 seconds of `nnMain`. The second range holds 6.10 GB
of mapped pages at the end of that check. The existing SDK-wide rewriter rule
matches the 21.4.4 address-region node area. The game needs no executable cuts
of its own on the Mac.

**iPhone and iPad (contributor bring-up, [issue #3506](https://github.com/seedds/nxnative/issues/3506)):**
With `DM_ALIAS_SIZE=0x118000000` on the Mac, the first 60 GB reservation fails
and `nninitStartup` reaches `memset` with a null destination (`main+0xb7a64c` →
`sdk+0x798ce8`). The engine-wide `OBS_MONOLITH_REGION` gate (`dm/tools/monolith_region.py`,
matching `main+0xbddb40` with 2 call sites; replacing the former game-specific
`patches.py` cut) keeps 60 GB × 2 on Mac's 128 GB alias and sizes each container
from `alias_room()` (~16.84 GiB each) inside `mem_alias 0x880000000` /
`mem_reserve 0x8a8000000` (34 / 34.625 GiB), keeping the 4 GB first arena intact
and fitting both the 8.75 GB startup probe and the second container's >6 GB live
working set. On
iOS/iPadOS 27.2.1 with nxnative's default `increased-memory-limit` entitlement
(which grants 64 GiB VA on both tested devices), an iPad Pro 13-inch (M4, 1 TB,
15.06 GiB RAM, footprint ~4 GiB) and an iPhone 16 Pro Max (7.44 GiB RAM,
file-backed guest memory, footprint ~1.75–2.0 GiB, 144 s of play) both booted
and drew the 3D scene with `DM_PSO_MTL4=1`. Without `DM_PSO_MTL4=1`, classic
`MTLDevice` pipelines failed on depth-writing fragment shaders
(`5b90889672dc4890_b`, `bd8c16beba3110a5_b`) in depthless passes; the general
`main0_u` depth-output gating fix resolves that path. **Open:** retest on iOS
with the default classic `MTLDevice` path (`DM_PSO_MTL4=0`) after rebuilding
shaders on the new chain, and lower-RAM iPad/iPhone models (such as 8 GB iPad Pro)
or older OS versions that may not grant 34 GiB VA under `increased-memory-limit`.

## Files and shaders

- The supplied NUP has one Switch 2 program, with its full RomFS. The base image
  holds 28,446 files (25.63 GB), including 214 WebM movies. `bf2.ard` is the
  RomFS marker and its companion `bf2.arh` indexes 67,476 archive members.
- The container lists seven add-ons, five with content and two license-only.
  The packer preserves all seven entries. The tested English locale is `en-GB`,
  the English locale in the supplied control data.
- The shared Monolith reader finds 22,561 shaders from the base, add-ons and
  six stages in `main` (6,195 vertex, 16,330 pixel, three geometry and 33
  compute). The split records 16,955 vertex/pixel variation pairs and three
  vertex/geometry pairs. The shader map covers all 248 keys requested by the
  startup probe.

## Found on this game

- [The Mac's console-sized alias region](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb)
  holds both Monolith reservations, and [Monolith's 60 GB allocator on iOS](../../../docs/reference/memory.md#monoliths-60-gb-allocator-on-ios)
  sizes both containers at run time on entitled iOS.
- [Monolith's shader containers](../../../docs/reference/shaders.md#monolith-arh1-xbc1-and-hcpsslct-shader-containers)
  include the NDSR pack inside `bf2.ard`.
- [The Switch 2's order inside a GOB](../../../docs/reference/nvn-objects.md#the-switch-2s-order-inside-a-gob)
  applies to its font atlas and grading textures.
- [Recorded program binds preserve identity through submission](../../../docs/reference/nvn-objects.md#recorded-program-binds-preserve-identity-through-submission)
  fixes the `SIGBUS` reported when starting Torna – The Golden Country on M1 Pro (PR #3487; reporter retest on Torna with the immutable-descriptor form is pending).
- [Monolith's unlocked `ml::Memory::Region` heaps raced by DevFileThread](../../../docs/reference/threads.md#monoliths-unlocked-mlmemoryregion-heaps-raced-by-devfilethread):
  3.0.1 stripped all region debug names (`""` / `"no name"`) and calls `Region::create_impl` directly from 15+ unlocked callers (including the 590 MiB NVN pool `0x39c1dc`), causing the Switch 1 `"CloudData"` locator to skip ([issue #4045](https://github.com/seedds/nxnative/issues/4045)); the Switch 2 implementation matches `Region::create_impl` (`main+0xbd8a6c`) and `Region::register` (`main+0xbd8470`) via `/monolib/shader/cloud/shd_cloud.wishp`.
- [Focus handling mode decides whether focus changes are notified](../../../docs/reference/services.md#focus-handling-mode-decides-whether-focus-changes-are-notified):
  3.0.1 never imports `nn::oe::SetFocusHandlingMode` and relies on Horizon's default mode `0` (`SuspendHomeSleep`, `notify=0`). Unsolicited message `15` on focus loss skipped `TextureStreamManager`'s double-buffer index flip (`main+0x1690` → `0x7d2230`) while the render thread kept waking `testure stream` to compact and free blocks, leaving dangling `ResShader` (`main+0x8e742c`, [issue #4045](https://github.com/seedds/nxnative/issues/4045)) and `ResVertex` (`main+0x895698`, [issue #4810](https://github.com/seedds/nxnative/issues/4810)) pointers into overwritten texture memory. **Open:** long-session gameplay retest on the reporter's Mac to confirm no separate non-focus crash remains.
- The host uses [MetalFX for DLSS](../../../docs/reference/rendering.md#nvn2s-dlss-on-metalfx),
  strips [depth outputs in depthless passes on classic `MTLDevice`](../../../docs/reference/rendering.md#depth-writing-fragment-shaders-in-passes-without-a-depth-attachment)
  (retest on iOS with `DM_PSO_MTL4=0` open),
  and implements the [SDK 21 output stream](../../../docs/reference/audio.md#sdk-21s-outputstream-on-a-virtual-output-device)
  and [Opus decoder manager](../../../docs/reference/audio.md#sdk-21s-hardware-opus-decoder-manager).
