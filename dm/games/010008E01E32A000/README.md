# S.T.A.L.K.E.R.: Call of Prypiat (`010008E01E32A000`)

**Opening verified on Mac and iPad Pro M4.** Update 1.0.3 (v196608 on v0), SDK 18.3.2, X-Ray, NVN. The title spelling follows the NACP.

## What it needs

- Load `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. No per-game instruction patches.
- The NPDM requests 10 MiB of system resource. StandardAllocator reserves 62 GiB of virtual space at alias +64 MiB (return to `main+0x16fdcc`). The first 15 seconds in nnMain mapped 2.03 GiB. The compact layout gives this allocator 4.06 GiB. This is a host estimate, not a device measurement.
- `depth_mode zero` follows the game's near plane setting. The existing splitter finds 222 vertex and 192 pixel shaders in the resources archives. The seed from 1.0.0 covers the six keys used in the initial check boot.

## Found on this game

On an M1 with 8 GiB, a clean save reached Zaton with the default 30 fps limit. The HUD, landscape and gun were visible. Forward movement, looking right and firing worked (30 rounds to 27). AudioRenderer delivered stereo PCM at 48 kHz. No runtime red lines on this route.

## How to drive it on the Mac

Build with `--platform mac -p v196608 -l ru`. Use `DM_CTL` for the following steps. Confirm the language, wait for the start screen, press A, dismiss the introduction and scroll the agreement with the left stick. After the user accepts, select New Game and Novice. Wait for the continue prompt, press A, then Plus during the story movie. At the first objective use `LUp~2.2`, `R0.7/0~0.65` and `ZR~0.24` separately.

## Frame rate and optional mods

The profile keeps the original 30 fps behaviour. The external [FPSLocker settings for this exact main](https://github.com/masagrator/FPSLocker-Warehouse/blob/v4/SaltySD/plugins/FPSLocker/patches/010008E01E32A000/AD4CBC4878008E1E.yaml) were tested separately as a build-matched Atmosphère data cheat at 60 fps. Changing only the frame limit in `user_nx64.ltx` still produced 30 fps on a fresh save. The game stores settings in `config_data.ccop`, so a pre-existing configuration can override RomFS defaults.

On December 19, 2026, the signed 1.0.3 build ran on an 8 GiB iPad Pro M4 with that cheat, selected [Stepik graphics settings](https://ap-pro.ru/forums/topic/10146-perenos-modifikaciy-na-nintendo-switch/) applied to the original 1.0.3 configuration, and Russian Voiceover V3. No replacement executable. The Russian track uses the Ukrainian slot. The first Zaton autosave, walking, camera rotation, firing (30 rounds to 28) and pause worked with the touch gamepad. From frame 12600 to 16200 the host reported 59.8–60.0 fps per 300 frames, one dropped interval and 2826–2830 MiB footprint. Real audio output ran at 48 kHz. The initial audio window included 100 ms of zero padding, with none in the following 26 windows. No runtime red lines through this route.

## Open

Chain `4107b75d96c9` with Metal 32023.921 built 412 of 414 Mac shaders. Pixel keys `a4d41608566a6319` and `f2c03f58f335aa18` failed translation with `KeyNotFoundException` for `Input.Position.0.0`. Neither was requested during the opening route. Later areas, effects using those two shaders and long sessions remain unverified.
