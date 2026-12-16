# Mewgenics (`04009B802881A000`)

Version 1.1.21220 from the supplied Switch 2 NUP (base, 5.2 GB). Team Meat's engine on SDK 21.4.4 (Ounce) with SDL: it draws with **Vulkan** — SDL's SDLGPU backend creates the Vulkan instance at run time and NVN is never touched. SDL statically links every backend it can, so `main` imports `nvnBootstrapLoader`, the EGL functions and `vkGetInstanceProcAddr`, and names Vulkan creation commands. The host loads `main` and `sdk`; `subsdk0` (NintendoSDK_Vulkan), `subsdk1` (NintendoSDK_OpenGL) and `subsdk2` (NintendoSDK_movie) stay unloaded, the host's layers answering what `main` imports.

## What it needs

- The game maps its own memory: the NPDM declares 64 MiB of system resource and `main` sets a heap; the profile's heap check sized the heap region from the 6.94 GB heap the game asks for, over a large alias region, and keeps the 9 GiB Switch 2 application pool.
- Its shaders ship as SPIR-V in the RomFS (`shaders/spirv`, 84 SPIR-V modules), translated by `vk_shaders.py` into the host's Vulkan layer.

## Mac validation

The operator played the first battle and the upgrade on the Mac: 57,900 frames at ~60 fps, zero `[RED]`, no abort, saves committing, and the MAILBOX swapchain the game asks for created (3 images, present mode 1). The two audio `[RED]` lines during the run were the operator switching audio output; the host handled it (silent sink stood in, AudioUnit retried, playback resumed), so not a defect.

## Found on this game

- [Packaged SPIR-V and Vulkan creation names outweigh an NVN loader import](../../../docs/reference/rendering.md#packaged-spir-v-and-vulkan-creation-names-outweigh-an-nvn-loader-import): SDL statically links the NVN backend and `main` imports `nvnBootstrapLoader`, so the provisional profile inferred NVN; the game draws with Vulkan (packaged SPIR-V plus Vulkan creation names), which the inference now weighs over the NVN import.
- [A present mode the game requests must be in the surface's reported modes](../../../docs/reference/rendering.md#a-present-mode-the-game-requests-must-be-in-the-surfaces-reported-modes): the game sets SDL's MAILBOX present mode through `SDL_SetGPUSwapchainParameters`, and the host reported only FIFO, so the call failed and the game aborted on "Failed to set swapchain"; the host now reports FIFO, MAILBOX and IMMEDIATE.
- [Sampled images sharing one descriptor fold to one slot](../../../docs/reference/rendering.md#sampled-images-sharing-one-descriptor-fold-to-one-slot): `crazyeyebackground.shader.frag` declares three sampled images over `set 2 binding 0`; the translator folded them onto the lowest id so spirv-cross emits one argument instead of colliding on `[[texture(0)]]`.

## Open

- Gameplay is verified through the first battle and the upgrade; the rest of the game, the frame rate over a long session and iOS behaviour are unverified.