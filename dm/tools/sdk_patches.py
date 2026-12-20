# SDK-wide function patches (dm/tools/nso_match.py) for every game's sdk of a build with no CUTS
# (patch_nso.py "Registered patches"), so a new game or a new version of one gets them without a cut for its build. The Switch's alias region is
# 64 GB, where neither matters; the host's is about 4.4 GB:
# - the AddressRegionManager constructor's node area: 0x3fe00000 (about 1 GB) at the start of the alias region → 0x3e00000 (62 MB, about 1.35 million 0x30-byte nodes; a few hundred
#   regions are live in measurements). Both instructions change together: the limit, and the length registered as an occupied region.
# - VammManager::AllocateAddressRegion's alignment of the large size classes: the placement aligns a region by its size (64 KB under 2 MB, 2 MB under 4 MB, 4 MB under 32 MB, 32 MB
#   under 1 GB, else 1 GB) and starts the next region at that alignment past a 4 KB guard; the three classes from 4 MB up take 2 MB, as SDK 19.3.14 and SDK 20 do themselves (they align
#   to 64 KB or 2 MB only: Cult of the Lamb's, Tears of the Kingdom's, FINAL FANTASY RESONANCE's builds). With 1 GB a region of 1 GB or more lost up to 1 GB of the alias region before it
#   (Absolum, Paper Mario, Smash, Pokémon Scarlet); with 4 MB and 32 MB, allocators that reserve a little more than a class (Unity's N MB + 252 KB) lose most of the next class to the
#   gap: Sea of Stars (SDK 16.2.0) had 2.59 GB of live regions with 0.86 GB of gaps between them in the prologue, its alias high-water mark at +4.26 GB of 4.375 GB with a 1.5 GB pool (with the hardware pool Unity got no
#   region and wrote at NULL + 0x3fffe0, main+0x48b770); Subnautica: Below Zero (SDK 13.3.5) 336 live regions holding 3.45 GB with 0.87 GB of gaps, ending at +4.37 GB. Nothing in the SDK
#   or the games measured reads a region's alignment. The three constants sit at +0x64 (32 MB, w11), +0x6c (1 GB, w10) and +0x70 (4 MB, w8) in every implementation below.
# One rule per reviewed implementation: a function size and cut offsets, with the fingerprints of every registered build that has them (the same body, other callees). Each was
# taken from that build's CUTS above and resolves to exactly the registered cuts there; on the 36 sdk builds on the game drives each rule matched once or not at all (2026-10-28).
# Older SDKs (Fire Emblem: Three Houses, Bayonetta, Donkey Kong Country: Tropical Freeze, Xenoblade Chronicles 2, Yoshi's Crafted World) have other implementations, not reviewed.
# Builds whose registered rows these rules reproduce exactly (21, checked on the game drive, 2026-10-29, 2026-10-30, 2026-11-09), or reproduce with the 2 MB alignment more and a game run with
# it (8, 2026-10-30 and 2026-11-09), so their rows were removed: what was found on each
# - 3053b229…: Sea of Stars 2.0.59001 (v786432) sdk (SDK 16.2.0, the build of Super Mario Bros. Wonder 1.0.0 / 1.0.1): the node area cut and the 2 MB alignment, measured on Sea of Stars
#   (above). nninitStartup (main+0x8b66a0) calls StandardAllocator::Initialize(nullptr, pool − used) with virtual address memory, which aborted at sdk+0x126440 (Initialize+0xc0). The
#   constructor is at sdk+0x134718, the placement at sdk+0x1348b0. Unity 2021.3's virtual allocator (main+0x48deb0 → main+0x12e12c0) reserves N MB + 252 KB and aligns its blocks to 256 KB
#   itself, so with the SDK's classes each of its 94 regions of 16.25 MB took a 20 MB slot and each 4.25 MB one an 8 MB slot
# - 3644a676…: AI: THE SOMNIUM FILES - nirvanA Initiative 1.0.2 (v131072) sdk (SDK 13.3.5, Unity 2020.3.30f1; also Pokémon Scarlet 1.0.0 and Subnautica: Below Zero 1.23.55063, Unity
#   2019.4.36f1): the node area cut and the 2 MB alignment, measured on Below Zero (above, with DM_REGIONS at the crash site of the opening: 92 regions of 2.25 MB, 60 of 4.25 MB, 33 of
#   16.25 MB, 2 of 32.5 MB). nninitStartup (main+0x493300) calls StandardAllocator::Initialize(nullptr, pool − used) with virtual address memory. Scarlet's 12 GB allocator region gets
#   4.06 GB from the host's StandardAllocator cap and fits only with the node area cut and a large-class alignment under 1 GB (0x1803 otherwise). The constructor is at sdk+0x37c130, the
#   placement at sdk+0x37c2d0; Mario + Rabbids Sparks of Hope's SDK 13.3.5 build (43211771…, below) has the same code
# - b39add63…: Pokémon Legends: Arceus 1.1.1 (SDK 11.4.0, Kirby and the Forgotten Land's sdk build): nninitStartup (main+0x2779d8c) initializes StandardAllocator over 32 GB with virtual
#   address memory; the host's cap gives it 4.06 GB, which fits the 4.375 GB alias region only after a 62 MB node area and with 32 MB alignment (the region placement at sdk+0x34e1d8 aligns
#   regions of 1 GB and more to 1 GB; without it, Break at sdk+0x39fb54). The SDK-wide rules' cuts (node area implementation 3, alignment implementation 2), registered because both profiles
#   were brought up on this build; Kirby has no virtual address memory and never reaches them
# - fcf93a41…: DRAGON QUEST XI S 1.0.4 (v262144) sdk (SDK 7.3.2, the same build as Super Mario Odyssey 1.4.1's, which has no virtual address memory and never allocates an address region):
#   the node area cut, and regions of 1 GB and more aligned to 32 MB, as Absolum's. Unreal Engine 4.18's nninitStartup takes one region for the whole engine, which a NumberLineAllocator
#   (main+0x177c4d0) hands out (16 GB by default; the host gives it what the alias region has room for, dm/tools/ue_region.py); the 1 GB alignment would have put it 1 GB into the alias region.
#   The constructor is at sdk+0x32c450 (the limit at +0x28 and the occupied length both from orr w9,wzr,#0x3fe00000); VammManager::AllocateAddressRegion's placement at sdk+0x32c600 aligns a
#   region by its size as SDK 18 does: 64 KB under 2 MB, 2 MB under 4 MB, 4 MB under 32 MB, 32 MB under 1 GB, else 1 GB (+0x32c66c)
# - 30a1e87b…: SDK 10.4.8 sdk 30a1e87b52f5 (Pikmin 4 1.1.1, Unreal Engine 4.26.2): the same cuts as the SDK 10.4.1 build above, whose AddressRegionManager this is at the same offsets (the
#   constructor sdk+0x340e90, the node area limit +0x340ea0 and its occupied length +0x340f3c, AllocateAddressRegion's 1 GB alignment +0x34109c). Unreal's nninitStartup reserves its engine
#   region in the alias region (what the alias region has room for: dm/tools/ue_region.py), so the region starts 62 MB in and a 4 GB region needs no 1 GB alignment slack
# - 86188952…: SDK 15.3.2 sdk 8618895246b4 (Paper Mario: The Thousand-Year Door 1.0.1, Celeste 1.4.1.1; Celeste has no virtual address memory and never makes an address region): Absolum's
#   cuts on this build. The AddressRegionManager constructor is at sdk+0x12e0e0 (node area limit at +0x12e0f0, registered as occupied at +0x12e184) and VammManager::AllocateAddressRegion at
#   sdk+0x12e1d0 aligns regions of 1 GB and more to 1 GB (+0x12e2e0). Measured with a 64 GB alias region: Paper Mario's malloc region was placed at the next 1 GB boundary after the 1 GB node
#   area, 0.69 GB further
# - 574284b4…: SDK 20.5.22 sdk (The Legend of Zelda: Tears of the Kingdom 1.4.3 and Breath of the Wild 1.9.0, the same build): the same node area cut. Tears of the Kingdom's resource heaps
#   live in address regions after the node area. At the first descent from the Great Sky Island the alias region's high-water mark was +2.25 GB of its 2.375 GB with 1.00 GB mapped, and the
#   game then took a memory shortage: its frame check (main+0x1fd32ec) logs MSF / R / Rf and plays the memory-shortage Blood Moon, which puts Link back at the start (GitHub issue #70; 7 of 8
#   Mac runs from the issue's save). With an 8 GB alias region the mark went on to +2.50 GB, with this cut it stays at +1.75 GB, and neither showed the shortage. The constructor is at
#   sdk+0x145cfc (limit = alias start + 0x3fe00000 at +0x28, a unit heap of 0x30-byte nodes, the area then registered as occupied at +0x145d78); VammManager::AllocateAddressRegion
#   (sdk+0x145df0) aligns regions to 64 KB or 2 MB only, so no alignment cut is needed
# - e8cdceb1…: Xenoblade Chronicles 3 2.2.1, SDK 12.3.9: the same AddressRegionManager constructor and size-class alignment as Engage's SDK 12.3.7. Its cut 4 GB malloc reservation must fit
#   the 4.375 GB alias region on iOS.
# - 86a2afd8…: Paper Mario: The Origami King 1.0.1 (v65536) sdk (SDK 8.3.1): the SDK-wide rules' cuts (node area and alignment implementation 1, the constructor at sdk+0xc96e0), registered
#   because the profile was brought up on this build. nninitStartup initializes a StandardAllocator over 62 GB with virtual address memory (the region returns to main+0x5c05ac); the host's
#   cap gives it 4.06 GB, which fits the 4.375 GB alias region only after the 62 MB node area and with 32 MB alignment. Blasphemous 1.0.8 ships this build too; it has no virtual address
#   memory (no system resource) and never reaches them
# - 5fd4f531…: SDK 8.2.1 sdk 5fd4f531c119 (Super Smash Bros. Ultimate 13.0.5; Catherine: Full Body 1.0.1a, which has no virtual address memory and never makes an address region): the node
#   area cut, and regions of 1 GB and more aligned to 32 MB, as DRAGON QUEST XI S's SDK 7.3.2 build, whose AddressRegionManager this is at other offsets. Smash's engine reserves one region
#   for all its memory (cut to 4 GB in its patches.py); with the 1 GB node area and 1 GB alignment it started 1.95 GB into the alias region (measured with a 64 GB one). The constructor is at
#   sdk+0x336b40 (the limit at +0x336b50 and the occupied length at +0x336bf0, both orr w9,wzr,#0x3fe00000); VammManager::AllocateAddressRegion aligns a region by its size (+0x336d5c)
# - f118ae1c…: Absolum's sdk (SDK 18.3.2, the same build in 1.1.1 v393216 and 1.1.2 v458752; the AddressRegionManager at the offsets of Galaxy's SDK 18.3.5 build): the same node area cut,
#   and regions of 1 GB and more aligned to 32 MB instead of 1 GB. VammManager::AllocateAddressRegion (sdk+0x13bfd0) aligns a region by its size: 64 KB under 2 MB, 2 MB under 4 MB, 4 MB
#   under 32 MB, 32 MB under 1 GB, else 1 GB (+0x13c03c), and places it first-fit after the regions already there. Absolum's two large regions (main's malloc, and the .NET GC's region range
#   from the game_env) are both over 1 GB, with a 4 KB region between them, so the alignment lost up to 1 GB before each one (measured with a 64 GB alias region: 0.6 GB before malloc's at
#   that run's alias base, 1 GB before the GC's), which the 64 GB alias region of a Switch never misses and an iPhone's 4.375 GB cannot spare. 32 MB alignment is what the SDK gives regions
#   from 32 MB up; nothing in the SDK or the game reads the region's alignment
# - 0023a1b0…: FINAL FANTASY RESONANCE 1.0.1 (v65536) sdk (SDK 20.5.17, the build STEINS;GATE RE:BOOT runs, which has no virtual address memory): the AddressRegionManager node area cut, as on the other
#   Unreal games' SDKs. The constructor is at sdk+0x145cac: +0x145cbc sets the node area limit, +0x145d28 registers it as an occupied region
# - 145dde94…: DRAGON QUEST VII Reimagined 1.2.0 (v131072) sdk (SDK 19.3.1): the same AddressRegionManager constructor as Octopath Traveler 0's SDK 19.3.13 build below, at the same offsets
# - 43211771…: Mario + Rabbids Sparks of Hope 1.6.2225577 (SDK 13.3.5): the same constructor and placement code as nirvanA Initiative above. Snowdrop reserves a small metadata region before its three-
#   pool range (reduced from 12 GB to 3 GB in the game's patches.py). Both the 62 MB node area and 32 MB alignment are needed: with the original 1 GB alignment the 3 GB request returns
#   0x1803, even after the node-area cut. Its own pools align to 64 KB / 512 KB and do not require 1 GB alignment of the enclosing address region.
# - 7bba185a…: Octopath Traveler 0 1.0.5 (v327680) sdk (SDK 19.3.13): the AddressRegionManager node area 0x3fe00000 → 0x3e00000 (62 MB), as Engage's SDK 12 (above). The same constructor (sdk+0x1423ec):
#   +0x1423fc sets the node area limit, +0x142468 registers it as an occupied region. Unreal's region (what the alias region has room for: dm/tools/ue_region.py) then starts 62 MB into the
#   alias region, and the guest block stays small enough for an iPhone next to the Unreal heap (hle_uemalloc.c), which lives outside it
# - 871fb219…: Cult of the Lamb 1.5.28 (v1966080) sdk (SDK 19.3.14, Unity 2022.3.62f3): the same node area cut, the SDK-wide rule's implementation 5 (the constructor at sdk+0x1423ec), registered while
#   the rules skipped builds a profile was brought up on (not on the game drive to check against them). nninitStartup calls StandardAllocator::Initialize(nullptr, pool − used) with virtual
#   address memory (the region returns to main+0xb7e45c). Region placement aligns only to 64 KB or 2 MB (sdk+0x142544), as SDK 20, so it needs no alignment cut
# - 8bfebccd…: SDK 20.5.19 sdk 8bfebccd6f5c (BALL x PIT 1.293, Unity 6000.0.62f1): the same node area cut, for the same reason as Hollow Knight: Silksong's (Unity 6 takes all its memory through
#   AllocateAddressRegion). The AddressRegionManager constructor is the SDK 20.5.22 build's above at the same offsets (sdk+0x145cfc, the limit at +0x145d0c, the occupied length at +0x145d78)
# - d9add76f…: SDK 10.4.1 sdk d9add76fc264 (Advance Wars 1+2: Re-Boot Camp 1.0.0, Unity 2020.2.1f3; The Great Ace Attorney Chronicles 1.0.0, which has no virtual address memory and never makes an
#   address region): the node area cut, and regions of 1 GB and more aligned to 32 MB, as DRAGON QUEST XI S's SDK 7.3.2 build, whose AddressRegionManager this is at other offsets.
#   nninitStartup (main+0x365310) calls StandardAllocator::Initialize(nullptr, pool − used) with virtual address memory, which aborted at its CentralHeap::Init (sdk+0x2ee060), and that
#   region is more than 1 GB. The constructor is at sdk+0x340e90 (the limit at +0x340ea0 from orr w8,wzr,#0x3fe00000, the occupied length at +0x340f3c from orr w9,wzr,#0x3fe00000);
#   VammManager::AllocateAddressRegion (sdk+0x341030) aligns a region by its size: 64 KB under 2 MB, 2 MB under 4 MB, 4 MB under 32 MB, 32 MB under 1 GB, else 1 GB (+0x34109c)
# - df7a3960…: Pokémon Legends: Z-A 2.0.2 (v393216) sdk (SDK 19.3.11): the same node area cut. The constructor is at sdk+0x1423ec (limit = alias start + 0x3fe00000 at +0x28, a unit heap of 0x30-byte
#   nodes, the area then registered as occupied at +0x142468). With main's allocator region below, the guest block fits the 5 GB proven on a phone
# - fed212d6…: EA SPORTS FC 27 1.8d.310c (v393216) sdk (SDK 22.2.0, also Well Dweller's, which has no virtual address memory): the same node area cut, the SDK-wide rule's implementation 6 (the
#   constructor at sdk+0x14def0), registered because the profile was brought up on this build. Frostbite's VirtualAlloc reserves 264 regions, 2.8 GB, in its first minute (main+0x17f9884,
#   AllocateAddressRegion), which the 1 GB node area pushed past the alias region. Region placement aligns only to 64 KB or 2 MB (sdk+0x14e060), as SDK 20
# - 2aef2cff…: Batman: Arkham Knight 1.0.5 (v327680) sdk (SDK 14.3.0, Unreal Engine 3; also Persona 4 Golden 1.0.2, which has no virtual address memory and never reaches them): the node
#   area cut, registered while the rules skipped builds a profile was brought up on, and now the 2 MB alignment (run on Batman, 2026-10-30). The constructor is at sdk+0x12d8a0, the
#   placement's constants at sdk+0x12daa4 / +0x12daac / +0x12dab0. With the engine's allocator on the host the route makes no region of 256 MB or more, so the run shows only that nothing
#   else moved
# - 60751516…: Super Mario Galaxy 1.3.1 / Super Mario Galaxy 2 1.4.0 sdk (SDK 18.3.5, the same build in both; also Monster Train 2 and Donkey Kong Country Returns HD): the node area cut
#   and now the 2 MB alignment (run on Monster Train 2, 2026-10-30: its 0.94 GB region stays at alias +0.06 GB). Galaxy 2's movie player initializes its StandardAllocator with virtual
#   address memory (main+0x62c280: Initialize(nullptr, 384 MB)), which aborted at its CentralHeap::Init: a 256 MB alias region holds no region after a 1 GB node area. The constructor is
#   at sdk+0x13be3c (the limit at +0x13be4c, the area registered as occupied at +0x13bee0), the placement's constants at sdk+0x13c034 / +0x13c03c / +0x13c040
# - 5bcf525f…: OCTOPATH TRAVELER II 1.1.1 (v131072) sdk (SDK 12.3.2, Unreal Engine 4.27): the node area cut, as DRAGON QUEST VII Reimagined's, and now the 2 MB alignment (run on the
#   game, 2026-10-30: its 2 GB region moves from alias +0.75 GB to +0.06 GB). The constructor is at sdk+0x346180 (the limit at +0x346190, the occupied length at +0x34622c), the
#   placement's constants at sdk+0x346384 / +0x34638c / +0x346390. Unreal's engine region (dm/tools/ue_region.py) starts 62 MB into the alias region
# - 56ec2474…: Fire Emblem Engage 2.0.0 (v327680) sdk (SDK 12.3.7, Unity 2020.3.18f1): the node area cut, and now the 2 MB alignment (run on the game with the iPhone's alias
#   region, DM_ALIAS_SIZE=0x118000000, 2026-11-09: 300 s of the title and attract demo at 60 fps; StandardAllocator's 2.44 GB region moves from alias +0.38 GB to +0.06 GB and the gaps
#   between live regions from 0.89 to 0.69 GB). The constructor (sdk+0x346420) carves the node area out of the start of the alias region; with the 1 GB node area and the 1 GB-aligned
#   block, Unity's low-level virtual allocator (main+0x9aa0f4 → AllocateAddressRegion) got no region about 357 s into the prologue battle and wrote at NULL + 0x1fffe0 (main+0x9a4664)
# - 2d369d99…: Pokémon Brilliant Diamond 1.3.0 (v393216) sdk (SDK 11.4.3, Unity 2019.4): the node area cut, and now the 2 MB alignment (run on the game with the iPhone's alias region,
#   2026-11-09). nninitStartup (main+0x2c1d5c) gives pool − used to StandardAllocator with virtual address memory, whose first CentralHeap::Init aborted at sdk+0x2f98e4: the 1 GB node
#   area left no room for the 1 GB-aligned 3.14 GB reservation. The constructor is at sdk+0x34e0b8, the placement's constants at sdk+0x34e2bc / +0x34e2c4 / +0x34e2c8
# - 311deab1…: Ace Attorney Investigations Collection 1.0.0.2 (v131072) sdk (SDK 17.5.3, Unity 2022.3): the node area cut, and now the 2 MB alignment (run on the game with the
#   iPhone's alias region, DM_ALIAS_SIZE=0x118000000, 2026-11-09: 240 s from a fresh save to its language dialog, the gaps between live regions 0.33 → 0.19 GB). Without the node area
#   cut nninitStartup's StandardAllocator::Initialize(nullptr, pool − used) (main+0x874b6c, virtual address memory) aborted at its first CentralHeap::Init. The constructor is at
#   sdk+0x139458, the placement's constants at sdk+0x139654 / +0x13965c / +0x139660
# - 12f16103…: Brain Memory Training Academy 1.0.0 (v0) sdk (SDK 16.2.4, the same build as Unicorn Overlord 1.05's, which has no virtual address memory): the node area cut, and now
#   the 2 MB alignment (run on the game, as above, 2026-11-09: 240 s to its title menu, gaps 0.35 → 0.22 GB). nninitStartup (main+0x73ad60) calls StandardAllocator::Initialize(nullptr,
#   pool − used) with virtual address memory, which aborted at its CentralHeap::Init without the node area cut. The constructor is at sdk+0x134768, the placement's constants at
#   sdk+0x134964 / +0x13496c / +0x134970
# - 9c73fb73…: Patrick's Parabox 1.0.1 (v65536) sdk (SDK 13.3.7, Unity 2020.3.30f1): the node area cut, and now the 2 MB alignment (run on the game, as above, 2026-11-09: 240 s to its
#   language select, gaps 0.19 → 0.11 GB). nninitStartup (main+0x1cd010) calls StandardAllocator::Initialize(nullptr, pool − used) with virtual address memory, which aborted at its
#   CentralHeap::Init (sdk+0x324dec) without the node area cut. The constructor is at sdk+0x37c3a0, the placement's constants at sdk+0x37c5a4 / +0x37c5ac / +0x37c5b0
# - e01950c5…: Hollow Knight: Silksong 1.0.30000 (v655360) sdk (SDK 20.5.8, Unity 6000.0.50f1): the node area cut, exactly (rewritten byte-identical with the rules, 2026-11-09; SDK 20's
#   placement aligns to 2 MB itself, so the alignment rule finds nothing). Unity 6 takes all its memory itself through nn::os::AllocateAddressRegion and AllocateMemoryPages, and without
#   the cut its regions start after the node area: the alias region's high-water mark was +1.00 GB at nninitStartup and +3.00 GB in the first room of play, with 1.51 GB mapped. The
#   constructor is at sdk+0x145bec (the movs at +0x145bfc and +0x145c68)
import struct

from nso_match import MatchError

node_area, alignment = 'AddressRegionManager node area 1 GB → 62 MB', 'AllocateAddressRegion: regions of 4 MB and more aligned to 2 MB, as SDK 20'

_node_mov, _node_orr, _node_new = 0x52a7fc00, 0x320b23e0, 0x52a07c00     # 0x3fe00000 → 0x3e00000
_c32m = (0x52a04000, 0x320703e0)   # 0x2000000
_c1g = (0x52a80000, 0x320203e0)    # 0x40000000
_c4m = (0x52a00800, 0x320a03e0)    # 0x400000
_align_new = 0x52a00400            # 0x200000
_old_node_new = 0x52a08000         # 0x4000000 (64 MB)
_old_align_new = 0x52a04000        # 0x2000000 (32 MB)


def _le_hex(word):
    return struct.pack('<I', word).hex()


def _mov_asm(word, value):
    rd = word & 31
    return f'orr w{rd},wzr,#{value:#x}' if (word >> 24) == 0x32 else f'mov w{rd},#{value:#x}'


def _locate_node_area(module):
    """Locate the 0x3fe00000 node area across SDK 5–22 (Switch 1 & Switch 2)."""
    words = memoryview(module.image)[:module.text_end & ~3].cast('I')
    matches = _node_constructors(module, old=False)
    if not matches:
        # SDK 6.5.0 (THE LAST REMNANT Remastered 1.0.0, UE 4.18): the constructor's constants sit at +0x18 and +0xb4
        # (the SDK 7.3.2 build's are at +0x10 and +0xb0), in a 284-byte body the sequence above does not describe —
        # match this reviewed build by fingerprint instead. Unreal's engine region takes what the alias region has
        # room for, counting on the 62 MB (alias_room): with the 1 GB node area and the 1 GB alignment nninitStartup's
        # AllocateAddressRegion failed on a 16 GiB alias region (the capped 15.69 GB did not fit past the node area
        # and its alignment) and the game exited at its own abort (Break at sdk+0x2d25c0, StandardAllocator::Initialize);
        # the heap check's iPhone-layout run (4.375 GB alias) stopped before nnMain (exit 42) the same way until this cut.
        sdk65_fp = 'd3ee550134cb854edc53468d0d9e08f390436682919edb08785c34ed9f517d68'
        for s, e in module.functions.items():
            if not (160 <= e - s <= 512) or e > module.text_end:
                continue
            try:
                fp = module.fingerprint(s)
            except MatchError:
                continue   # a callee without a verified boundary: not this build's constructor
            if fp != sdk65_fp:
                continue
            si = s // 4
            w0, w1 = words[si + 6], words[si + 45]   # +0x18 and +0xb4: the node area limit and its occupied length
            if (w0 & 0xffffffe0) not in (_node_mov, _node_orr) or (w1 & 0xffffffe0) not in (_node_mov, _node_orr):
                continue
            matches.append((s, si + 6, si + 45))
            break
    if len(matches) != 1:
        raise MatchError(f'{node_area}: expected 1 match, got {len(matches)}')
    s, i0, i1 = matches[0]
    w0, w1 = words[i0], words[i1]
    rd0, rd1 = w0 & 31, w1 & 31
    return s, [
        (4 * i0 - s, _le_hex(w0), _le_hex(_node_new | rd0),
         f'AddressRegionManager constructor: node area limit {_mov_asm(w0, 0x3fe00000)} → mov w{rd0},#0x3e00000'),
        (4 * i1 - s, _le_hex(w1), _le_hex(_node_new | rd1),
         f'AddressRegionManager constructor: length of the node area registered as an occupied region {_mov_asm(w1, 0x3fe00000)} → mov w{rd1},#0x3e00000'),
    ]


def _find_allocate_alignment(module):
    """Find VammManager::AllocateAddressRegion's large-region size classes (4 MB, 32 MB, 1 GB) structurally."""
    words = memoryview(module.image)[:module.text_end & ~3].cast('I')
    matches = []
    for s, e in module.functions.items():
        if not (200 <= e - s <= 600) or e > module.text_end:
            continue
        si, ei = s // 4, e // 4
        c32m = [i for i in range(si, ei) if (words[i] & 0xffffffe0) in _c32m]
        c1g = [i for i in range(si, ei) if (words[i] & 0xffffffe0) in _c1g]
        c4m = [i for i in range(si, ei) if (words[i] & 0xffffffe0) in _c4m]
        if len(c32m) != 1 or len(c1g) != 1 or len(c4m) != 1:
            continue
        i32m, i1g, i4m = c32m[0], c1g[0], c4m[0]
        r32m, r1g, r4m = words[i32m] & 31, words[i1g] & 31, words[i4m] & 31
        if len({r32m, r1g, r4m, 31}) != 4:
            continue
        # Must shift the same size register by 30 (1 GB) and 25 (32 MB).
        hi_regs = {(words[i] >> 5) & 31 for i in range(si, ei) if (words[i] & 0xfffffc00) == 0xd35efc00}
        mid_shift_regs = {(words[i] >> 5) & 31 for i in range(si, ei) if (words[i] & 0xfffffc00) == 0xd359fc00}
        if not (hi_regs & mid_shift_regs):
            continue
        # Followed by a two-step csel chain combining 1 GB / 32 MB / 4 MB alignments, then orr #0xfff and neg.
        last_const = max(i32m, i1g, i4m)
        csels = [(i, words[i]) for i in range(last_const + 1, min(ei, last_const + 16))
                 if (words[i] & 0xffe00c00) == 0x9a800000 and ((words[i] >> 12) & 15) in (0, 1)]
        mid_regs = {cw & 31 for _, cw in csels if {((cw >> 5) & 31), ((cw >> 16) & 31)} == {r32m, r1g}}
        out_regs = {(ci, cw & 31) for ci, cw in csels
                    if {((cw >> 5) & 31), ((cw >> 16) & 31)} & {r4m} and {((cw >> 5) & 31), ((cw >> 16) & 31)} & mid_regs}
        if not out_regs:
            continue
        last_csel_i, align_reg = max(out_regs)
        has_orr_fff = any(
            (words[i] & 0xfffffc00) == 0xb2402c00 and ((words[i] >> 5) & 31) == align_reg
            for i in range(last_csel_i + 1, min(ei, last_csel_i + 24))
        )
        has_neg = any(
            (words[i] & 0xffe0ffe0) == 0xcb0003e0 and ((words[i] >> 16) & 31) == align_reg
            for i in range(last_csel_i + 1, min(ei, last_csel_i + 24))
        )
        if not (has_orr_fff and has_neg):
            continue
        matches.append((s, i32m, i1g, i4m))
    if len(matches) != 1:
        raise MatchError(f'{alignment}: expected 1 match, got {len(matches)}')
    return matches[0]


def _locate_allocate_alignment(module):
    """Locate VammManager::AllocateAddressRegion's large-region size classes structurally (fails closed on SDK 20+)."""
    words = memoryview(module.image)[:module.text_end & ~3].cast('I')
    start, i32m, i1g, i4m = _find_allocate_alignment(module)
    si = start // 4
    w32m, w1g, w4m = words[i32m], words[i1g], words[i4m]
    r32m, r1g, r4m = w32m & 31, w1g & 31, w4m & 31
    cuts = [
        (4 * (i32m - si), _le_hex(w32m), _le_hex(_align_new | r32m),
         f'AllocateAddressRegion: alignment of regions from 32 MB to 1 GB {_mov_asm(w32m, 0x2000000)} → mov w{r32m},#0x200000 (2 MB, as SDK 20)'),
        (4 * (i1g - si), _le_hex(w1g), _le_hex(_align_new | r1g),
         f'AllocateAddressRegion: alignment of regions of 1 GB and more {_mov_asm(w1g, 0x40000000)} → mov w{r1g},#0x200000 (2 MB, as SDK 20)'),
        (4 * (i4m - si), _le_hex(w4m), _le_hex(_align_new | r4m),
         f'AllocateAddressRegion: alignment of regions from 4 MB to 32 MB {_mov_asm(w4m, 0x400000)} → mov w{r4m},#0x200000 (2 MB, as SDK 20)'),
    ]
    # Older allocators use the same size-class selection. Their paired rule
    # already changes the 1 GB class to 32 MB along with the node reservation.
    sites = {start + off for off, *_ in cuts}
    for rule in MATCH_CUTS['sdk']:
        if rule['name'] != old_vamm:
            continue
        try:
            paired = module.match_patch(rule)
        except MatchError:
            continue
        if any(off in sites for off, *_ in paired):
            raise MatchError('alignment covered by the older VammManager pair')
    return start, cuts


# AllocateAddressRegion's search for a hole, as SDK 7–11 compiles it (read on New Pokémon Snap's SDK 10.8.2 at sdk+0x346f90, and verified on SDK 8.2.1 / SMT V / AC Rebel Collection,
# offsets from the start of the loop at +0x88). The regions are a tree (node +0x0 left, +0x8 right, +0x10 parent, +0x20 start, +0x28 size) between two fixed ones: the node area at the
# bottom and an empty region at the alias region's end. The search walks the regions from the highest down and takes the highest hole that fits, with a 4 KB guard before and after each
# region, rounded up to its alignment: a region of exactly 2 MB takes a 4 MB slot, and what is freed below the newest regions stays as scattered holes. A Switch has 64 GB of alias region
# for that; in a 5 GiB one New Pokémon Snap's 600 regions of 2 MB left no hole for a 192 MB request after its first course (memset of NULL at main+0x99c87c), with 2.6 GB free. Mirrored
# (left and right children swapped, the hole taken after a region rather than before it), the search takes the lowest hole that fits: the live regions stay together and the end of the
# alias region in one piece. Without the guard, regions touch; the manager's other functions find a region by its start and check start <= address, end <= start + size, so touching
# regions stay apart (read on SDK 8.2.1 and 10.8.2: AllocateMemoryPages, FreeMemoryPages, FreeAddressRegion). What is lost on small-alias runs is a fault on the 4 KB after a region;
# marked alias_only so 64 GB Mac hosts restore Nintendo's original bytes via loader.c undo_alias_cuts. The mirrored search ends at the empty top region, whose successor search climbs to
# the root (parent 0) and fails as the original does at the node area.
_place_loop = bytes.fromhex(
    'eb0300aae80309aa690140f92b210091a9ffffb5492d40b2ea030acbebcf74b2'
    '0d0140f94d0200b4ec030daaad0540f9cdffffb58d3942a9081140f9cd010d8b'
    '080540d16e010dcb2d010d8bce01088bad010a8adf0114ebae01148bc22148fa'
    'e8030caae8fdff54130000140c0940f98c0100b48d0540f9bf0108ebc0fdff54'
    'ed0308aa8e0140f9bf010eeb41fdff548e0940f9ed030caaec030eaa4effffb5')
# Branch target of `b +0x4c` at loop +0x68 (loop +0xb4): `mov x1, x21; stp x13, x20, [x21, #0x20]` followed by `bl rb_insert`, verifying no loop scratch register (x8–x12, x14) is live on exit.
_place_exit = bytes.fromhex('e10315aaad5202a9')
_place_cuts = [
    (0x0c, '2b210091', 'eb0309aa', 'AllocateAddressRegion: start at the lowest region, add x11,x9,#8 → mov x11,x9'),
    (0x14, '492d40b2', '490500d1', 'AllocateAddressRegion: no 4 KB guard before a region, orr x9,x10,#0xfff → sub x9,x10,#1'),
    (0x1c, 'ebcf74b2', '0b0080d2', 'AllocateAddressRegion: no guard in the size of a hole, mov x11,#-0x1000 → mov x11,#0'),
    (0x20, '0d0140f9', '0d0540f9', 'AllocateAddressRegion: the next region, not the one before, ldr x13,[x8] → ldr x13,[x8,#8]'),
    (0x2c, 'ad0540f9', 'ad0140f9', 'AllocateAddressRegion: its leftmost child, ldr x13,[x13,#8] → ldr x13,[x13]'),
    (0x34, '8d3942a9', '0d3942a9', 'AllocateAddressRegion: the hole starts after this region, ldp x13,x14,[x12,#0x20] → ldp x13,x14,[x8,#0x20]'),
    (0x38, '081140f9', '881140f9', 'AllocateAddressRegion: and ends at the next one, ldr x8,[x8,#0x20] → ldr x8,[x12,#0x20]'),
    (0x40, '080540d1', '1f2003d5', 'AllocateAddressRegion: no 4 KB guard after a region, sub x8,x8,#0x1000 → nop'),
    (0x74, '8d0540f9', '8d0140f9', 'AllocateAddressRegion: climb from a left child, ldr x13,[x12,#8] → ldr x13,[x12]'),
    (0x84, '8e0140f9', '8e0540f9', 'AllocateAddressRegion: climb past right children, ldr x14,[x12] → ldr x14,[x12,#8]')]
placement = 'AllocateAddressRegion: the lowest hole that fits, with no guard between regions'


def _locate_placement(module):
    """Locate the reviewed SDK 7–11 AllocateAddressRegion hole-search loop byte for byte and verify its +0xb4 exit contract: exactly one match in the module."""
    img, hits = module.image, []
    for s, e in module.functions.items():
        if not (200 <= e - s <= 600) or e > module.text_end:
            continue
        at = img.find(_place_loop, s, e)
        if (at >= 0 and at + 0xc0 <= e
                and img[at + 0xb4:at + 0xbc] == _place_exit
                and (struct.unpack_from('<I', img, at + 0xbc)[0] & 0xfc000000) == 0x94000000):
            hits.append((s, at - s))
    if len(hits) != 1:
        raise MatchError(f'{placement}: expected 1 match, got {len(hits)}')
    s, base = hits[0]
    return s, [(base + off, old, new, why) for off, old, new, why in _place_cuts]


def place():
    """AllocateAddressRegion takes the lowest hole that fits and leaves no guard on small alias regions (SDK 7–11 builds whose loop has these bytes; restored at 64 GB on Mac)."""
    return {'name': placement, 'locate': _locate_placement, 'alias_only': True}


def node():
    """Structural AddressRegionManager node-area rule."""
    return {'name': node_area, 'locate': _locate_node_area}


def align():
    """Structural AllocateAddressRegion 2 MB alignment rule."""
    return {'name': alignment, 'locate': _locate_allocate_alignment}


old_vamm = 'Older VammManager: 64 MB node area and 32 MB large-region alignment'


def _direct_callees(words, s, e):
    """External direct b/bl targets of function [s, e)."""
    out = set()
    for i in range(s // 4, e // 4):
        w = words[i]
        if (w & 0x7c000000) == 0x14000000:
            imm = w & 0x3ffffff
            delta = (imm - (1 << 26) if imm & (1 << 25) else imm) * 4
            tgt = i * 4 + delta
            if not (s <= tgt < e):
                out.add(tgt)
    return out


def _node_constructors(module, *, old):
    """SDK 5 uses the newer 0x3fe00000 size with the older constructor's saved arguments.
    Count both register layouts together so an ambiguous match still fails closed."""
    constants = _c1g if old else (_node_mov, _node_orr)
    words = memoryview(module.image)[:module.text_end & ~3].cast('I')
    matches = []
    for s, e in module.functions.items():
        if not (160 <= e - s <= 512) or e > module.text_end:
            continue
        si, ei = s // 4, e // 4
        hits = [i for i in range(si, ei) if (words[i] & 0xffffffe0) in constants]
        if len(hits) != 2:
            continue
        i0, i1 = hits
        rd0, rd1 = words[i0] & 31, words[i1] & 31
        if rd0 == 31 or rd1 == 31:
            continue
        bls = [i for i in range(i0 + 1, i1) if (words[i] & 0xfc000000) == 0x94000000]
        if not bls:
            continue
        first_bl = bls[0]
        if not old:
            # Limit calculation adds arg1 (x1) + 0x3fe00000, initializes [x0] = (x1, x2), and stores the limit at [x0, #0x28].
            has_add_base = any(
                (words[i] & 0xff20fc00) == 0x8b000000 and {((words[i] >> 5) & 31), ((words[i] >> 16) & 31)} == {1, rd0}
                for i in range(i0 + 1, first_bl)
            )
            has_stp_1_2 = any(words[i] == 0xa9000801 for i in range(si, first_bl))
            has_limit_store = any(
                ((words[i] & 0xffffffe0) == 0xf9001400) or ((words[i] & 0xffff83e0) == 0xa9028000)
                for i in range(i0 + 1, first_bl)
            )
            # Occupied region stores [node, #0x20] / #0x28 with rd1 after allocating the first node.
            has_occ_store = any(
                ((words[i] & 0xfffffc00) == (0xa9020000 | (rd1 << 10))) or ((words[i] & 0xfffffc1f) == (0xf9001400 | rd1))
                for i in range(bls[-1] + 1, ei)
            )
            if has_add_base and has_stp_1_2 and has_limit_store and has_occ_store:
                matches.append((s, i0, i1))
                continue
        if len(bls) < 2:
            continue
        # Track aliases of `this` (x0) and `base` (x1) before AllocateMemoryPages.
        this_regs, base_regs = {0}, {1}
        for i in range(si, first_bl):
            w = words[i]
            if (w & 0xffe0ffe0) == 0xaa0003e0:  # mov xD, xS
                dst, src = w & 31, (w >> 16) & 31
                if src in this_regs:
                    this_regs.add(dst)
                if src in base_regs:
                    base_regs.add(dst)
        has_stp_base_size = any(
            (words[i] & 0xfffffc00) == 0xa9000800
            and (words[i] & 31) in base_regs and ((words[i] >> 5) & 31) in this_regs
            for i in range(si, first_bl)
        )
        limit_regs = set()
        for i in range(i0 + 1, first_bl):
            w = words[i]
            if (w & 0xff20fc00) == 0x8b000000:
                rn, rm = (w >> 5) & 31, (w >> 16) & 31
                if (rn == rd0 and rm in base_regs) or (rm == rd0 and rn in base_regs):
                    limit_regs.add(w & 31)
        # Node area limit stored to [this, #0x28] directly, or via pre-indexed [xP, #0x18]! then [xP, #0x10].
        pre_18_regs = {
            (words[i] >> 5) & 31
            for i in range(si, first_bl)
            if (words[i] & 0xfffffc00) == 0xf8018c00
            and (words[i] & 31) in base_regs and ((words[i] >> 5) & 31) in this_regs
        }
        has_limit_store = any(
            ((words[i] & 0xfffffc00) == 0xf9001400 and (words[i] & 31) in limit_regs and ((words[i] >> 5) & 31) in this_regs)
            or ((words[i] & 0xffff8000) == 0xa9028000 and (words[i] & 31) in limit_regs and ((words[i] >> 5) & 31) in this_regs)
            or ((words[i] & 0xfffffc00) == 0xf9000800 and (words[i] & 31) in limit_regs and ((words[i] >> 5) & 31) in pre_18_regs)
            for i in range(i0 + 1, first_bl)
        )
        # UnitHeap::Initialize sets 0x1000-byte page and 0x30-byte node size between AllocateMemoryPages and node insertion.
        has_page_before = any(words[i] in (0x52820001, 0x321403e1) for i in range(si, first_bl))
        has_unit_heap = (
            any(words[i] in (0x52820001, 0x321403e1) for i in range(first_bl + 1, i1))
            and any(words[i] in (0x52800602, 0x321c07e2) for i in range(first_bl + 1, i1))
        )
        # Occupied region stores [node, #0x20/+0x28] with rd1, followed by the empty top sentinel storing xzr at #0x28.
        has_occ_store = any(
            ((words[i] & 0xfffffc00) == (0xa9020000 | (rd1 << 10))) or ((words[i] & 0xfffffc1f) == (0xf9001400 | rd1))
            for i in range(i1 + 1, ei)
        )
        has_sentinel = any(
            ((words[i] & 0xfffffc00) == 0xa9027c00) or ((words[i] & 0xfffffc1f) == 0xf900141f)
            for i in range(i1 + 1, ei)
        )
        if not (has_stp_base_size and limit_regs and has_limit_store and has_page_before and has_unit_heap and has_occ_store and has_sentinel):
            continue
        matches.append((s, i0, i1))
    return matches


def _find_old_vamm_node(module):
    matches = _node_constructors(module, old=True)
    if len(matches) != 1:
        raise MatchError(f'{old_vamm}: expected 1 node constructor, got {len(matches)}')
    return matches[0]


def _locate_old_vamm(module):
    """Locate older SDK 3–4 VammManager constructor (0x40000000 node area) paired with AllocateAddressRegion structurally."""
    words = memoryview(module.image)[:module.text_end & ~3].cast('I')
    node_s, i0, i1 = _find_old_vamm_node(module)
    align_s, _, i1g, _ = _find_allocate_alignment(module)
    if node_s == align_s:
        raise MatchError(f'{old_vamm}: node constructor and allocator resolved to the same function')
    # Both methods belong to the same VammManager tree (sharing node allocator / RB-tree insertion helpers).
    if not (_direct_callees(words, node_s, module.functions[node_s]) & _direct_callees(words, align_s, module.functions[align_s])):
        raise MatchError(f'{old_vamm}: constructor and allocator share no common helper callee')
    node_si, align_si = node_s // 4, align_s // 4
    w0, w1, w1g = words[i0], words[i1], words[i1g]
    rd0, rd1, r1g = w0 & 31, w1 & 31, w1g & 31
    return [
        (node_s, [
            (4 * (i0 - node_si), _le_hex(w0), _le_hex(_old_node_new | rd0), 'VammManager node area limit: 1 GB to 64 MB'),
            (4 * (i1 - node_si), _le_hex(w1), _le_hex(_old_node_new | rd1), 'VammManager occupied node area: 1 GB to 64 MB'),
        ]),
        (align_s, [
            (4 * (i1g - align_si), _le_hex(w1g), _le_hex(_old_align_new | r1g), 'AllocateAddressRegion: align regions of 1 GB and more to 32 MB'),
        ]),
    ]


def vamm():
    """Structural Older VammManager rule: 64 MB node area and 32 MB large-region alignment."""
    return {'name': old_vamm, 'locate': _locate_old_vamm}


MATCH_CUTS = {'sdk': [
    # SDK 3–4 (South Park SDK 3.5.1, Kingdom Battle SDK 4.4.0, and equivalent 0x40000000 VammManager builds): constructor (1 GB → 64 MB node area) paired structurally with AllocateAddressRegion (1 GB → 32 MB alignment)
    vamm(),
    # SDK 5–22 (Switch 1 & Switch 2, incl. PACBTI/return-address-signing builds): AddressRegionManager constructor locating both 0x3fe00000 constants structurally
    node(),
    # SDK 5–18 (pre-SDK-20): VammManager::AllocateAddressRegion large size classes (4 MB, 32 MB, 1 GB) located structurally from lsr thresholds and csel chain; skips SDK 20+ (64 KB / 2 MB only)
    align(),
    # SDK 7–11 (New Pokémon Snap SDK 10.8.2 and builds with the same loop): AllocateAddressRegion's hole search takes the lowest hole that fits with no 4 KB guard between regions; loop and +0xb4 exit verified byte for byte, marked alias_only so 64 GB Mac restores the original instructions
    place(),
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'node area 1 GB → 62 MB and regions of 4 MB and more aligned to 2 MB, as SDK 20: the SDK-wide rules', 'now': 'sdk', 'goal': 'sdk', 'purpose': 'address space',
     'checked': '20 registered builds rewritten byte-identical with the rules alone, 2026-10-29 and 2026-10-30; structural locators verified byte-identical across all 23 unique sdk build IDs on drive (node area 23/23, 2 MB alignment 3/3 pre-SDK-20), 2026-12-14',
     'why': 'structural locators cover modern Switch 1 and Switch 2 SDK implementations and fail closed on SDK 20+ alignment; every sdk build without CUTS gets them'},
    {'what': placement, 'now': 'sdk', 'goal': 'sdk', 'purpose': 'address space',
     'why': 'the SDK places address regions for a 64 GB alias region; a 5 GiB one fragments into holes too small for a large request unless regions are packed from the bottom without guards (alias_only restores the original bytes at 64 GB on Mac)',
     'checked': "New Pokémon Snap 2.0.1's sdk (SDK 10.8.2): loop and +0xb4 exit reviewed in disassembly, 5 GiB play past the first course without the crash; also verified matching 3/21 64-bit sdk builds on drive (5fd4f531, 3ae34e68, ad3fdfbd) and failing closed on SDK 4 and SDK 16–22, 2026-12-15"},
    {'what': old_vamm, 'now': 'sdk', 'goal': 'sdk', 'purpose': 'address space',
     'why': 'older SDK 3–4 VammManager implementations reserve a full 1 GB node area and need 64 MB node area + 32 MB large-region alignment to fit the iPhone alias region after Snowdrop metadata',
     'checked': 'structural locator verified byte-identical on South Park 1.05 (SDK 3.5.1) and Kingdom Battle 1.9 (SDK 4.4.0), also matching SDK 3.5.0 / 3.5.1 / 4.5.0 builds (5/5) and failing closed with 0 overlaps across 32 other SDK 1.3–22 builds on drive, 2026-12-17'},
]
