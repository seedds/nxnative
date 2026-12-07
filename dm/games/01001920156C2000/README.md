# The Legend of Heroes: Trails from Zero (`01001920156C2000`)

NIS America release, update 1.5.8 (`v458752`). The game uses Yamaneko with Direct3D 11 translated through its bundled DXVK 1.9.1 to Vulkan. The SDK is 22.2.8. The host loads `main`, the movie module `subsdk2`, and `sdk`. The NPDM declares 16 MiB of system resources and the game requests a 3.14 GiB heap.

## Mac route

After the logos, press A, select New Game above Load, choose Normal, and watch the opening in the stone chamber. The development host captures 25 SPIR-V modules through this route, including a tessellation-control shader and two tessellation-evaluation shaders. The capture list covers these scenes.

## Frame rate

On an Apple M6 Mac with macOS 27.2.1 and Xcode 27.2, the development build presented 59.2 FPS at the title and 57.9 FPS in the opening chamber at 1920×1080. Each measurement spans 300 displayed frames. The development run reached the opening dialogue with the railway, room and floor visible and no `[RED]` lines. The earlier 60 FPS diagnostic drew incomplete scenes.

## Found on this game

- **Resolved.** The title background and the opening chamber floor require indexed patch draws. The captured control shader uses three output points and fractional-odd triangle subdivision. [Vulkan tessellation](../../../docs/reference/rendering.md#vulkan-tessellation-patch-draws)
- **Workaround.** The bundled DXVK checks every required capability for D3D feature levels 11.0 and 11.1 before device creation. The Switch driver offers features that the Metal backend cannot promise generally. The 1.5.8 rewriter relaxes nine individual predicates and preserves the rest. The tested route uses triangle tessellation and exercises the shared Vulkan implementation. Other routes could use one of the features covered by those predicates.
- **Resolved.** DXVK requires `VK_KHR_image_format_list`. The Vulkan host exposes the extension and checks the supported view formats when the guest supplies a list.

## Open

- The base build, later gameplay and shader coverage beyond the opening, and iPhone and iPad remain unverified.
