# Wolfenstein II: The New Colossus (`01009040091E0000`)

The [profile](game.tsv) registers Switch update 1.2 (`v131072`) over the supplied base game. It uses id Tech 6 with Havok, Wwise, Bink 2 and NVN on Nintendo SDK 4.4.0. The host loads `main` and `sdk`.

## Memory and graphics

The NPDM declares zero system resource. Startup sets a 3.14 GiB heap in the 3.25 GiB heap region. The game sets NVN depth to near = 0 before presenting and requests present interval 2. The shared rewriter handles both modules and applies the existing SDK 4 rules.

The 1.2 RomFS contains `gameresources.resources`, `patch_1.resources` and `patch_2.resources`. Across the three archives, 2,611 render programs yield 4,366 distinct NVN stages (1,663 vertex, 1,577 pixel, 583 compute and 543 geometry). The split recovered both shader keys from the first NVN present.

## Mac validation

The development build produced all 4,366 Metal shader libraries and all 1,577 graphics pipeline bases. On an Apple M6 with macOS 27.2.1 and Xcode 27.2, the game reached the title menu and the first playable submarine scene, wrote a campaign checkpoint and loaded a copy of it. From **New Game**, move the progression-slot selection once before confirming a slot with A. Confirm a difficulty, then use Y at the control prompt when loading the checkpoint. macOS app and iOS IPA packaging were skipped.

### Resolved: magenta surfaces in the opening campaign

Armor, sleeves, walls and floor grates in `c01p1` showed bright magenta patches. The corruption also appeared on checkpoint reload, with all shaders present. CPU and GPU texture deswizzling both reproduced it. Two affected ASTC 8×8 textures had 32 of 256 and 964 of 4,096 zero blocks at their first mip-0 upload. Metal still held those blocks later in the scene. The guest memory at the same addresses then decoded cleanly. The texture storage sizes and mip offsets matched the game's SDK for the descriptors checked. Refreshing sampled descriptors on CPU writes cleared the patches in the checkpoint comparison.

## Found on this game

- [id Tech render programs in IDCL archives](../../../docs/reference/shaders.md#id-tech-render-programs-in-idcl-archives).
- [Streamed textures kept stale in sampled descriptor pools](../../../docs/reference/rendering.md#streamed-textures-kept-stale-in-sampled-descriptor-pools).
