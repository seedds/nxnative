# Red Dead Redemption: Nintendo Switch 2 Edition (`040000B0196AA000`)

Update `v458752`, SDK 20.5.17 (Ounce), Rockstar's RAGE engine and NVN2. The supplied dump has a Switch 1 base (`010000B0196AA000`), the complete Switch 2 update and a licence-only add-on. The update has its own ExeFS and RomFS. No Control metadata was supplied, so the profile identifies the build by its update number.

On an Apple M6 Mac mini with 16 GB on macOS 27.2.1 (2026-12-03), the game saved the language choice, played the logo movie and displayed Rockstar's first-run Privacy Policy. Restarted with a copy of the test save, it reached the title. Starting a Normal story created `RDR2SAVE0.SAV`, rendered the opening in Blackwater and the train scene, and reached playable John Marston at Armadillo Station, with the minimap and movement tutorial visible at 2560×1440.

Over 3,600 frames standing at the station, frame time was 16.67 ms at the median and 16.70 ms at the 95th percentile. The longest frame was 57.85 ms.

## What it needs

| Setting | Reason |
|---|---|
| `modules main sdk` | The host supplies the imports from `subsdk0` and `subsdk1`. |
| 9 GiB application pool and 8 GiB heap region | The game requested a 7.76 GiB heap after accounting for its 1,209 MiB of BSS. |
| `sys_resource 0x0` | The executable's NPDM declares no system resource memory. |

## Shaders

The Mac build compiled all 4,062 distinct shaders. The split found 3,890 in `shaders.rpf`, 170 embedded in `main` and two in `d11extra/langselect.pkdounce`. The 29 control sections reported by the raw scan were all recovered by the RAGE reader. The prewarm list is [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz).

## Builds

`scripts/build_ipa_from_nsp.py` builds the Mac app with `--platform mac-app` and the unsigned IPA with `--platform ios`. Both bundles were built from `v458752` with the supplied add-on. The packaged Mac app played the opening movie with the Metal HUD enabled. Its first launch spent about 80 seconds before the launcher began. iPhone and iPad gameplay remain to verify.

## Found on this game

- Resolved. The dump packer rejected the Switch 2 program ID → [A whole Switch 2 update in a Switch 1 dump](../../../docs/reference/packing.md#a-whole-switch-2-update-in-a-switch-1-dump).
- Resolved. The shader split could not open the archives from the update executable and skipped its NVN2 effects and language-selection pack → [RAGE RPF6 archives and `rgxd` effects](../../../docs/reference/shaders.md#rage-rpf6-archives-and-rgxd-effects) and [Double Eleven `.pkdswitch` packs](../../../docs/reference/shaders.md#double-eleven-pkdswitch-packs).
- Resolved. Startup stalled in `SaveDataManager` before the first frame → [Application core masks on Switch 2](../../../docs/reference/threads.md#application-core-masks-on-switch-2).
- Open. Startup logs four unimplemented DLSS debug-overlay setters with the default argument `0xffffffff`. The opening and Armadillo Station rendered.
