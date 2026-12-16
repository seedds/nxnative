# MOUSE: P.I. For Hire (`040094B02455C000`)

Version 1.0 (v458752) from the supplied Switch 2 NUP. The NUP holds no base game: its update is taken as the whole game, and play found no missing files. Fumi Games' Unity IL2CPP engine uses Wwise (294 bank files; an FMOD marker with none of its own) and NVN on SDK 21.4.7 (Ounce), device API 231.39. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The game maps its own memory. The NPDM declares 16 MiB of system resource and `main` never sets a heap; the profile provides a 5 GB block with a 4.375 GB alias region and keeps the 9 GiB Switch 2 application pool. On the Mac the host gives the guest its 128 GiB alias region, so the profile's region is not a ceiling there; play mapped the alias up to +7.75 GiB, so an iOS build would need the alias raised (Open).
- The game selects NVN depth mode near zero at boot. The offline pipeline bases use the same mode.
- Its shaders are Unity Shader objects in UnityFS bundles and `data.unity3d`, read through unityfs.py; `main` carries 11 GLSLC compiler outputs of Unity's own.

## Mac validation

The operator played the packed Mac app from boot to the first stage boss area: 61,200 frames at 60.0 fps, zero `[RED]`, zero missing shaders, saves committing. The pipeline archive (1.5 GB) opened in 0.8 s and the prewarm list (503 rows) ran before the first frame. Driven from the launcher window's **Play**. The build compiled all 51,421 shaders (39,403 reused from the inbox prewarm seed manifest, 12,024 compiled) and bundled the 1.5 GB archive plus prewarm.

The NUP carries no icon; the app's icon is the operator's `icon-mouse.png` (a squircle crop of the art, 1024x1024), kept beside the work folder at `/Volumes/ExtremeSSD/mouse-pi-for-hire/icon-mouse.png` and given with `--icon` (a rebuild without it keeps the icon the app already had).

## Open

- The alias region play reached (+7.75 GiB) exceeds the profile's 4.375 GiB; the Mac host's 128 GiB region hides it, an iOS build would need the alias raised and retested.
- Gameplay beyond the first stage boss area and iOS device behaviour remain unverified.