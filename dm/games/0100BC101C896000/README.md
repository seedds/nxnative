# Tomb Raider IV-VI Remastered (`0100BC101C896000`)

The Switch update **1.0.4** (`v262144`) uses Nintendo SDK **20.5.15** and a custom engine. `main` opens a desktop OpenGL 2.0 context through EGL. The host provides EGL and GL on Metal, so NVIDIA's driver in `subsdk0` stays unloaded. The builder rewrites `main`, `sdk` and six registered NROs: three game modules (`tomb4.nro`, `tomb5.nro`, `tomb6.nro`) and three service modules (`PlayFabServices.Switch.nro`, `PlayFabCore.Switch.nro`, `libHttpClient.Switch.nro`).

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | The host supplies the graphics imports, and `nn::ro` loads the registered NROs on demand. |
| `mem_reserve 0xf0000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | The SDK requests a 2.92 GiB heap in the 3 GiB heap region. The NPDM declares no system resource. |
| [`gl_capture.tsv`](gl_capture.tsv) | All 315 GLSL sources compiled at startup also appear in `main`. The table gives the builder each observed stage and the key it must see before ending capture. The development build produces 409 Metal entries because the offline compiler tries both stages for embedded sources. |

## Mac testing

The Mac development build boots from a fresh save to Aspyr's EULA. After accepting it, the title menu loads Tomb Raider V (Chronicles) by default; Left switches to Tomb Raider IV (The Last Revelation) and Right switches to Tomb Raider VI (The Angel of Darkness), unloading the previous game NRO and loading the selected one. Opening gameplay rendered cleanly across all three titles: Tomb Raider IV (Angkor Wat, both Classic and Remastered modes), Tomb Raider V (Chronicles, both modes), and Tomb Raider VI (Parisian Back Streets, both modes), with stereo audio (zero underruns) and stable memory (~980–1,087 MB RSS in TR IV; ~1,132–1,396 MB RSS in TR VI). Later levels and iOS remain unverified.

Use the arrow keys for the D-pad, WASD for the left stick, J for A and K for B. Return sends `+` to toggle Classic and Remastered graphics in play.

## Frame rate

Measured in the Mac development host on an Apple M6 Mac mini (`Mac18,5`) running macOS 27.3, with a 1920×1080 game surface and a 1280×720 window drawable (OpenGL swap counts over steady opening gameplay windows, swap interval 1):

- **Tomb Raider IV (Angkor Wat):** **60.0 fps** in Remastered (300 frames / 5.00 s) and **59.5 fps** in Classic (600 frames / 10.08 s, including two screenshot saves).
- **Tomb Raider V (Chronicles):** **60.0 fps** in Remastered (600 frames / 10.00 s) and **59.9 fps** in Classic (600 frames / 10.02 s).
- **Tomb Raider VI: The Angel of Darkness (Parisian Back Streets):** **60.0 fps** in Remastered (1,200 frames / 20.00 s) and **60.0 fps** in Classic (600 frames / 10.00 s).

## Found on this game

- **Resolved:** [multi-level `glTexImage3D` textures](../../../docs/reference/rendering.md#multi-level-glteximage3d-textures) fixed `[RED] glTexImage3D of level 1 not implemented` when loading Tomb Raider VI (`tomb6.nro`).
- **Loader diagnostic:** `eglGetProcAddress` requests `glGetInternalformativ`. The loader census in `main` found only the loader store (`0x14bc0`) targeting its GOT slot (`0x129458`) and no reads outside the loader; all three titles run with GL stubs off.
