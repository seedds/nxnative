# Pokémon Violet (`01008F6008C5E000`)

Base game 1.0.0 (v0), SDK 13.3.5, Game Freak's Trinity engine on NVN.
Pokémon Scarlet's twin ([0100A3D008C5C000](../0100A3D008C5C000/README.md)):
the same `sdk` (`3644a676…`) and `subsdk0` (`d0f13015…`, Nintendo's movie
module) builds, byte for byte; only `main` is a build of its own
(`959ed651…`, Scarlet's is `ca44e7dd…`). Everything in Scarlet's note about
the engine, memory, shaders, pipeline preparation and its open items holds
here; this note gives only what differs or was checked again. The profile is
Scarlet's with Violet's title, name, IPA name, build row and shader tables.
Playable on the Mac: language, look and name selection, the academy settings,
the opening, the Paldea flyover, getting up in the bedroom, walking, camera
control, the main menu and autosave, and reloading that save. iPhone testing
is pending; no IPA has been built yet.
The registered build is 1.0.0. Select it with
`scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> -p v0` (add
`--platform mac` for a Mac build). The supplied 4.0.0 update (`v786432`)
uses a derived profile with shaders split from its own files. The
frame-rate rule matches both releases.

## What it needs

The same keys as Scarlet's profile, for the same reasons
([Scarlet, Memory](../0100A3D008C5C000/README.md#memory)): the alias region
for the host's StandardAllocator cap (`mem_map_limit` is now enabled by default in the host for the startup
probe of all allocatable memory), `depth_mode zero` for the game's
near = 0 depth mode, and `pad_layout full`. The 62 MB node-area cut and the
alignment of large regions come with the `sdk` build (`dm/tools/sdk_patches.py`
and the SDK-wide rule). No host code is keyed to either game's `main`.

## Files and shaders

- The base NSP extracts cleanly: 24 RomFS files, 6,369.2 MB, with the same
  layout as Scarlet's (`arc/data.trpfs` is the `romfs_marker`). The supplied
  DLC is a licence-only NSP, as for Scarlet.
- The supplied 4.0.0 update also extracts cleanly. Its merged image has
  30 RomFS files, 9,465.4 MB. The shader splitter found 35,937 shaders and
  28,299 vertex/pixel variation pairs. All 35,937 compiled for macOS on
  chain `e6de4023e1e4`.
- **Resolved lookup failure; base hash cause open:** [PR #2701](https://github.com/seedds/nxnative/pull/2701)
  reports a Rev 4 base whose ExeFS hash check fails when read alone, although
  its 4.0.0 update supplies readable code. The reporter verified that the
  [conditional build ID lookup](../../../docs/reference/packing.md#an-unreadable-unused-base-stops-discovery-after-a-readable-update)
  gets past the survey on a Mac15,6 (M3 Pro), macOS 26.7.3, in a fork based
  on an earlier main. The package failure was not independently reproduced;
  neither damage nor a sparse base has been established. This is survey
  validation, not gameplay validation of Rev 4 or 4.0.0.
- Shaders: 30,142 (14,999 vertex, 15,057 pixel, 86 compute; 40 in `main`),
  the same as Scarlet's. The split's tables (`shader_map.tsv`,
  `shader_facts.tsv`, `shader_pairs.tsv`, `pso_pairs.tsv`) have the same data
  rows as Scarlet's, byte for byte; only the map's header note differs. The
  prewarm list is Scarlet's (it names shaders by content key).
- Chain `b3ca4b7c621f`: all 30,142 translate and compile for the Mac, with no
  undecoded bindings. Each shader's cache key covers the profile, so Violet's
  build translates every shader again; with `DMSH_PREFILL` naming Scarlet's
  Mac library root, 19,949 Metal libraries were filled from Scarlet's build.
  The offline pipeline prebuild built 24,481 bases from 24,487 pairs
  (6 left to the draws, 0 failed) in 28 minutes.

## Frame rate

The profile selects 60 fps through Trinity's `refreshRate` default. The
rewriter matches the configuration reader by its function and callees. Its
fallback value feeds both the initial NVN present interval and the engine's
clock slots. A configuration value read successfully by the game takes
precedence. The two reader implementations match Violet 1.0.0 and 4.0.0.
Scarlet 4.0.0 has the same reader as Violet 4.0.0.

A watch on Violet 4.0.0's setting traced its startup write to
`main+0x1473acc`. The stock fallback at `main+0x1473db8` selects two
refreshes and 33,333,334 ns. Selecting the native one-refresh mode gives
16,666,667 ns in the frame loop from the second update. The stock game
looks for `data:/config/trinity_config/data.trowc` at startup. A supplied
FlexBuffers file only took effect in a diagnostic build that addressed the
reader's extra trailing byte when it locates the FlexBuffers footer. The
profile changes the fallback directly.

The 1.0.0 base reached 600 presents with p50/p95 16.67/16.68 ms in a
headless timing run with an empty shader library.

On an M6 Mac mini (macOS 27.2.1), the 4.0.0 language selection screen at
1920×1080 measured 33.33/33.35 ms p50/p95 stock and 16.67/16.70 ms with
the new default. Both runs used the same Metal libraries. A visible run
through the academy opening to getting up in the bedroom held a 16.67 ms
median. A bedroom sample after getting up measured
16.67/16.74 ms p50/p95. There were occasional long frames while preparing
new pipelines during the opening.

The 1.0.0 and 4.0.0 main Lua scripts are byte-for-byte identical to the
corresponding Scarlet scripts, including the two 30 Hz indoor movement
accumulators. The packer applies the same
[movement fix as Scarlet](../0100A3D008C5C000/README.md#frame-rate)
when it selects the native 60 fps default. The movement comparison was run
on Scarlet 4.0.0. Violet gameplay with the correction remains to be tested.

The 4.0.0 Lua bytecode also initializes a script frame-time value to 1/30
second. Ride jump timing at 60 fps still needs a gameplay comparison in
nxnative. A separate 60 fps implementation reported a shorter jump before
adjusting the script's frame-time value. [PokeV-Recomp #48](https://github.com/didslima/PokeV-Recomp/pull/48)

## Performance

- On the Mac, with the build's pipeline archive and stock 1.0.0 timing: 30 fps
  (frame time p50 33.33 ms, p95 under 34 ms) through character selection, the
  opening and the bedroom; resident memory up to 4.7 GB, GPU allocations about
  1.6 GB. The only red line is the conservative-raster dilation diagnostic,
  as on Scarlet.
- **Open, not reproduced:** one frame of the first gameplay run took 42.5 s
  (frame 12,047, 454 s in), with 71 ms of submit and present and 11 ms of GPU
  time in it: the process waited rather than worked. It followed a covered
  window and a drawable resize to 2560x1440 in the same run, and overlapped
  another session's game host. Three later reload runs (frames 1,500 to 8,700)
  show nothing like it: worst frame 271 ms, worst p95 34.6 ms.

## Mac routes

- The work folder's `run/boot.sh <name> [seconds] [VAR=value ...]` runs the
  build headless with its own host copy (`build/vihost`), the build's pipeline
  archive (`DM_PSO_ARCHIVE`, the `_build/run/pso_archive` the NSP script
  prebuilt; without it a run from another folder prebuilds 24,487 pairs again
  before the first frame) and `DM_PRESENT_LINK=0`. Without the latter, a
  window covered mid-run presents about once a second and the game ran at
  about 12 fps.
- A fresh save reaches the bedroom with Scarlet's route: `DM_KBD=Taylor` and
  `DM_KEYS="f300:A,f600:LUp+LLeft~0.3,f660:A,f1000:A,f1300:A*90/90,f10300:LDown~2"`.
  It picks a different look than on Scarlet. The flyover plays around present
  frame 6,000, the get-up prompt around 9,900, and the player stands in the
  bedroom from about 10,600.
- `run/save_ref` is the autosave from that route; it loads at the desk. Then
  `DM_KEYS="f300:A*5/150"` gets up; the left stick walks, the right stick
  turns the camera, X opens the main menu.
- **Observed, not a fault:** holding the right stick toward the wall by the
  bed turns the camera into the wall: about 90 frames (3 s) are black (the void
  behind the room set) with the wall's lit edge at the right, while the
  "Now saving" overlay keeps drawing, and the camera comes back when the
  player moves. This looks like the game's own camera collision; it has not
  been compared with a Switch.

## Open

- iPhone gameplay, device memory and touch controls are untested; no IPA has
  been built. Build its iOS shaders with Scarlet's iOS libraries as prefill
  (`DMSH_PREFILL=<Scarlet Mac root>=<Scarlet iOS root>`) when they are on
  disk.
- Outdoor exploration and battles have not been validated, as on Scarlet.
- [The freeze in Trinity's rendezvous](../../../docs/reference/threads.md#trinitys-rendezvous-loses-its-release-on-apple-cores)
  was reported here too, by its return addresses only. The rewriter finds one
  matching completer in each supplied build. A longer playtest of the fix is
  still open.
- [Conservative rasterization](../../../docs/reference/rendering.md#conservative-rasterization)
  was unimplemented at the time of testing (now implemented on the host; retest open, as on Scarlet).

## Found on this game

The other findings are Scarlet's ([Found on this game](../0100A3D008C5C000/README.md#found-on-this-game)).

- [An unreadable unused base stops discovery after a readable update](../../../docs/reference/packing.md#an-unreadable-unused-base-stops-discovery-after-a-readable-update): the optional build ID probe is no longer fatal after a successful update read (resolved; [package evidence](#files-and-shaders)).
- [Bluetooth LE at boot](../../../docs/reference/services.md#bluetooth-le-at-boot): 3.0.1 (`v720896`, a derived profile) calls `nn::bluetooth::InitializeBle` a second after boot and aborted without the `bt` service; the host answers the BLE calls offline (resolved).
- [A recording that runs short before it writes into the game's memory](../../../docs/reference/nvn-objects.md#a-recording-that-runs-short-before-it-writes-into-the-games-memory): from 0d103787 the host stopped at the 1 GB cap of lent command memory at frame 1,939 ([PR #2713](https://github.com/seedds/nxnative/pull/2713), which found the cause; resolved).
- [Local wireless (`nn::ldn`) over `DM_NETWORK=lan`](../../../docs/reference/services.md#local-wireless-nnldn-over-dm_networklan): playing with Scarlet (issue #3807; details in [Scarlet's note](../0100A3D008C5C000/README.md#found-on-this-game)).
