# Atelier Ryza 3: Alchemist of the End & the Secret Key DX (`0100A4C023B34000`)

Update 1.1.0 (v65536; the title screen says "Ver. 1.01"), SDK 18.3.2. Gust's engine on Koei Tecmo's KTGL uses NVN. The game loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk` (the same `sdk` and `subsdk0` builds as [Atelier Ryza DX](../0100199023B2E000/README.md) and [Atelier Ryza 2 DX](../01004D5023B32000/README.md)). The DLC NSP (index 700, `0100A4C023B352BC`) contains a licence only and is reported owned by the host. The boot, title and New Game opening run on the Mac at 60 fps.

## What it needs

- The 4 GiB layout (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0`). `main.npdm` declares no system resource. The `sdk` module (`f118ae1c…`) takes the existing SDK-wide function-matched address-region cuts (`sdk+0x13be4c`, `+0x13bee0`, `+0x13c034`, `+0x13c03c`, `+0x13c040`); `main` needs no cuts. [Profile](game.tsv) · [Atelier Ryza DX](../0100199023B2E000/README.md#what-it-needs)
- `pad_layout full`: a 3D game whose `main` reads six-axis sensor handles and no touch screen, mouse or keyboard.
- The shader split found 1,716 shaders (897 pixel, 737 vertex, 80 compute, 2 geometry; 1,639 in RomFS and 77 in `main`) on 1.1.0, and all 1,716 built for the Mac with no manual shader facts.
- The prewarm list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz), 225 pipelines: 209 render and 16 compute, extending the 148-row inbox seed list) covers boot, title and the opening beach sequence and loads with 0 missing shader keys.

## Frame rate

- The main loop (`main+0xdf0174`, called from `nnMain` at `main+0xdf109c` in 1.1.0) measures elapsed seconds from `nn::os::GetSystemTick` (`main+0xdf01b4`) and `nn::os::GetSystemTickFrequency` (`main+0xdf01e4`), caps it, and passes the step to the game's updates (`main+0xdf0288`–`0xdf02c8`). At the end of the loop (`main+0xdf036c`–`0xdf03b0`), it separately sets KTGL's present interval (`main+0xa46110`, forwarded to `nvnWindowSetPresentInterval` at `main+0x1075e08`–`0x1075e48`: interval 1 on boot/logos, 2 in the title and opening).
- The profile uses the host's display mode (`present_interval display`, `fps_target 60`) to pace NVN presents at 60 fps by default, with 30 fps selectable through `DM_FPS_TARGET=30`. No binary patch is needed. [Display mode](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)
- On an Apple M4 Pro Mac running macOS 27.2.1 (headless `dmhost`, 1920x1080 window texture):
  - Baseline (`present_interval game`, 85 s boot + New Game opening): 29.40–29.64 fps over 20–65 s (frame p50 33.32–33.33 ms, p95 33.68–33.72 ms, GPU p50 6.78–7.46 ms, p95 12.53–13.24 ms).
  - Profile default (`present_interval display`, `fps_target 60`, 110 s boot + New Game opening): 58.10–59.08 fps over 20–65 s and 60.0 fps steady state in the opening (0 dropped frames over 300-frame windows; frame p50 16.67 ms, p95 17.04–17.07 ms, GPU p50 7.95–8.38 ms, p95 11.71–11.76 ms). Screenshots at 48 s and 65 s matched the 30 fps run's cutscene frames, confirming wall-clock game speed parity.
  - Selectable 30 fps cap (`DM_FPS_TARGET=30`): 29.15–29.6 fps over the title and start of the opening (frame p50 33.33 ms, p95 33.78 ms, GPU p50 7.09 ms) before macOS throttled the covered headless window to efficiency cores.
- Memory on the Mac stayed steady at 3.45–3.47 GB resident at boot and 3.76–3.95 GB (1.13–1.91 GB Metal allocated) over the title and opening sequence.

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`. The final line runs the game at 60 fps; set `DM_FPS_TARGET=30` for 30 fps.
- From a fresh save, the title appears at about 20 s. `DM_KEYS=26:A,30:A,34:A,38:A*40/2` accepts "Press any button", starts New Game and advances the opening beach sequence.

## Open

- Verified on Mac through boot, autosave notice, title screen and the New Game opening beach sequence; prologue battle, field movement, synthesis, audio listening, final `.app` / `.ipa` packaging and iOS remain untested.
- Only update 1.1.0 (v65536) is registered. Other versions use a derived profile.
