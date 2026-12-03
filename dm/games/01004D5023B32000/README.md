# Atelier Ryza 2: Lost Legends & the Secret Fairy DX (`01004D5023B32000`)

Update 1.1.0 (v65536), SDK 18.3.2. Gust's engine on Koei Tecmo's KTGL uses NVN. The game loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The DLC NSP contains a licence only. The title and New Game opening run on the Mac at 60 fps.

## What it needs

- The 4 GiB layout, with a 3.14 GB guest heap. The NPDM declares no system resource. The same SDK build takes the existing function-matched address-region cuts. [Profile](game.tsv) · [Atelier Ryza DX](../0100199023B2E000/README.md#what-it-needs)
- The shader split found 1,390 shaders in the game's archives and `main` on 1.1.0. All 1,390 built for the Mac.

## Frame rate

- The main loop measures seconds from the elapsed system ticks and the tick frequency (`main+0xb3b688`–`0xb3b6c4` in 1.1.0). It passes a capped version of this elapsed step to the game's update at `main+0xb3b7d0`. The end of the loop separately sets KTGL's present interval (`main+0xb3b8d4`, stored at device `+0x2a8c` and passed on by `main+0x7c33b8`).
- The base game has the same timing and interval paths (`main+0xb3a588`). The profile uses the host's display mode to pace NVN presents at 60 fps by default, with 30 fps selectable through the same mechanism. The setting is bound to the game profile and uses no binary patch. [Display mode](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)
- On an Apple M6 Mac running macOS 27.2.1, the windowed New Game opening ran at 29.88 fps with the original two-refresh interval and 59.64 fps with the profile (40–65 s from launch). Frame time p50 was 33.34 → 16.67 ms and p95 was 34.47 → 17.67 ms. Probing the update argument gave median steps of 33.33 and 16.67 ms respectively. The first interval-2 section, from the title to the first opening transition, lasted 44.8 and 43.9 s respectively.
- The selectable 30 fps cap also held, with a 33.32 ms median frame time in the opening.

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`. The final line runs the game at the profile default. Set `DM_FPS_TARGET=30` to select 30 fps.
- From a fresh save, the title appears about 25 s after launch. `DM_KEYS=35:A*130/1` accepts the title, starts New Game and advances the opening.

## Open

- The update was played through the title and the opening scenes. Field movement, combat, later areas and iOS remain untested. The base build's timing was checked by disassembly.
- One 60 fps run logged a 3D texture bound to the 2D slot 1 of compute shader `269f64bd2d41279f` in `CLC.g1s` at about 127 s. Both rates used that compute shader. The original-rate run logged no mismatch on this route. Atelier Ryza DX has shown intermittent texture-type mismatches in the same shader library. [Atelier Ryza DX shader notes](../0100199023B2E000/README.md#files-and-shaders)
