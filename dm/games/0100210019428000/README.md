# Prince of Persia: The Lost Crown (`0100210019428000`)

The [profile](game.tsv) registers Switch update 1.4.2 (`v851968`) over the base NSP. It uses Unity 2021.3.29f1 IL2CPP, Wwise, Nintendo SDK 16.2.4 and NVN. `subsdk0` is `NintendoSDK_movie`, and the RomFS carries one registered NRO plugin (`Plugins/ubiservices.nro`, 15.6 MiB) that the packer collects and rewrites alongside the ExeFS modules.

## Memory and shaders

The NPDM declares 16 MiB of system resources. During the initial heap check without a cap, `nn::mem::StandardAllocator` plus the game's other reservations reached alias +4.25 GB of the 4.375 GiB (`0x118000000`) fallback alias region. Capping `StandardAllocator`'s virtual reservation at 1 GiB (`stdalloc_cap 0x40000000`, where the game mapped 0.39 GB during startup) leaves headroom for Unity's other pools while keeping the stock 3.21 GiB (`0xCD500000`) application pool ([StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)). In gameplay on the 4.375 GiB compact alias region, live reservations peaked at alias +3.02 GB (1.75 GB mapped) on save reload and +3.25 GB (1.75 GB mapped) on a fresh start through the intro movies.

The shader split extracted 15,623 stages (7,775 vertex, 7,779 pixel, 68 compute, 1 geometry): 15,612 from `Data/` and 11 GLSLC outputs from `main` (`shader_groups /Data/=data /.nrr/=nrr /Plugins/=plugins` is kept from the provisional guess so the cache key matches). All 15,623 compiled for the Mac with chain `7752ec7001b4` with zero failures and nothing lost without failing. The game sets near-zero depth (`depth_mode zero`). The development pipeline prebuild built 7,760 of 7,772 shader pairs, left 12 for first use, and prewarmed 811 render pipelines from the existing community inbox [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) (909 lines from 1.4.2 and 1.0.2; 51 lines reference keys from another build) with zero failures.

Six DLC packages (`0100210019429001`–`006`, including the 897 MB *Mask of Darkness* pack at index 4) extracted into `aoc/`.

## Mac verification

Verified on an Apple M4 Pro MacBook Pro (macOS 27.2.1, Xcode 27.2 build 27B52) in the headless Mac development host (`DM_WINDOW=0`) driven via `DM_CTL`:

- **Fresh start (175 s, 10,500+ frames):** booted through the 1920 × 1080 VP9 intro movie (`libvpx`) and title screen (`1.4.2+TU15.421692.3009016`), confirmed Language Selection, loaded into the Battleground opening gameplay, walked right, jumped, attacked and defeated the first Kushan Soldier, and reached the ZL parry tutorial. Memory stayed flat in gameplay at 2,978–3,067 MiB resident and 966 MB GPU allocated. `DM_AUDIO_DUMP` recorded audio in 174 of 175 seconds. One expected non-fatal `[RED]` line appeared once during the dual 30 fps transition videos (`nvdrv: cannot open /dev/nvhost-ctrl`, handled by the host's software `nn::movie` decoder).
- **Save reload in compact alias region (89 s, 5,177 frames, `DM_ALIAS_SIZE=0x118000000`):** booted cleanly through the title screen, Mount Qaf main menu (Ubisoft Connect offline), and Save Slot 1 (`Battleground`, 0.33%) back into live gameplay with zero `[RED]` lines, flat memory at 2,721–2,725 MiB resident (837 MB GPU allocated), alias peak +3.02 GB / 4.38 GB, and a clean `SIGTERM` exit.

From a fresh save: press A at the title screen, press `LDown` twice and A on **Next** at Language Selection to enter the Battleground opening. With an existing save: press A at the title screen, A on **Start Game**, and A on Save Slot 1.

Final Mac app packaging (`--platform mac-app`) and iOS IPA builds were skipped. Later areas, DLC content (*Mask of Darkness*), windowed/speaker playback, standalone base version (`v0`), and iOS runtime validation are open.

## Frame rate

The game runs natively at 60 fps (`present interval 1` at 60 Hz; switches briefly to `present interval 2` during 30 fps movies). No frame-rate patch is needed. Measured on Apple M4 Pro (`DM_NVN_TSV`, 1920 × 1080 game image, headless development host):

| Scene | Sample | Mean FPS | Steady window FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---:|---:|---:|---:|---:|
| Title & menus (compact alias) | 1,500 frames | 59.72 | 60.0 | 16.67 / 16.71 ms | 0.68 / 2.10 ms |
| Battleground gameplay (fresh start) | 5,039 frames | 59.77 | 60.0 | 16.67 / 16.73 ms | 4.78 / 5.88 ms |
| Battleground gameplay (compact alias reload) | 601 frames | 59.50 | 60.0 | 16.67 / 16.72 ms | 5.27 / 6.33 ms |
