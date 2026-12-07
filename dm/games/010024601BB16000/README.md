# Tomb Raider I-III Remastered Starring Lara Croft (`010024601BB16000`)

The Switch update **1.1.4** (`v851968`) uses Nintendo SDK **20.5.17** and a custom engine. `main` opens a desktop OpenGL 2.0 context through EGL. The host provides EGL and GL on Metal, so NVIDIA's driver in `subsdk0` stays unloaded. The builder rewrites `main`, `sdk` and six registered NROs. Three NROs hold the individual games, and the others provide PlayFab and HTTP services.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | The host supplies the graphics imports, and `nn::ro` loads the registered NROs on demand. |
| `mem_reserve 0xf0000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | The SDK requests a 2.95 GiB heap in the 3 GiB heap region. The NPDM declares no system resource. |
| [`gl_capture.tsv`](gl_capture.tsv) | All 96 GLSL sources compiled at startup also appear in `main`. The table gives the builder each observed stage and the key it must see before ending capture. The development build produces 131 Metal entries because the offline compiler tries both stages for embedded sources. |

## Mac testing

The Mac development build boots from a fresh save to Aspyr's license screen. After the player accepts it, select **New Game** in Tomb Raider I to reach Caves. Both graphics modes rendered Lara and the cave during the opening smoke test. Later levels, Tomb Raider II and III gameplay, and iOS remain unverified.

Use the arrow keys for the D-pad, WASD for the left stick, J for A and K for B. Return sends `+` to toggle Classic and Remastered graphics in play.

## Frame rate

Tomb Raider I's opening cave averaged **59.9 fps in Remastered** and **29.9 fps in Classic** on an Apple M6 Mac mini running macOS 27.2.1, with a 1920×1080 game surface and a 2560×1440 drawable. Each sample counts OpenGL swaps over about 30 seconds in the foreground window. The game sets swap interval 2 in Classic mode.

## Found on this game

- **Resolved:** [compressed OpenGL texture arrays](../../../docs/reference/rendering.md#compressed-opengl-texture-arrays), [GL sampler objects](../../../docs/reference/rendering.md#gl-sampler-objects), and [inactive uniforms getting GL locations](../../../docs/reference/rendering.md#inactive-gl-uniforms-get-locations) caused startup failures on older hosts.
- **Resolved:** [GL framebuffer sRGB conversion](../../../docs/reference/rendering.md#gl-framebuffer-srgb-conversion) restored lighting in the Remastered opening cave.
- **Loader diagnostic:** `eglGetProcAddress` requests `glGetInternalformativ`. The loader census found no reads of its slot outside the loader, and the title boots with GL stubs off.
