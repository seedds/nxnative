# LIMBO (`01009C8009026000`)

Update 1.0.3 (`v196608`), Nintendo SDK 14.3.1. Playdead's engine uses OpenGL ES through EGL and Wwise through `nn::audio` AudioOut. The host loads `main` and `sdk` and implements the graphics entry points of `subsdk0` (`NintendoSDK_OpenGL`). The NPDM declares zero bytes of system resource and the SDK sets a 3.14 GiB heap in the profile's 3.25 GiB heap region.

The game assembles 27 GLSL stages at startup: 12 vertex and 15 fragment. The [capture manifest](gl_capture.tsv) lists their keys. The packer captures the sources from the supplied game files at boot and builds the Metal library with `gl_shaders.py`.

## Mac opening

Press **A** at the title to enter the forest from a fresh save (`DM_KEYS="6:A"` on the development host). On an Apple M6 Mac mini running macOS 27.2.1, the windowed run with audio and the Metal HUD averaged **60.2 fps** over 21.9 seconds in the opening scene, measured from the host's present timestamps. The game surface was 1920×1080 and the window drawable was 2560×1440. AudioOut reported no underruns. The log showed no missing shaders, dropped draws, or crashes.

## Found on this game

- [Underscored OpenGL imports](../../../docs/reference/rendering.md#underscored-opengl-imports).
- [Legacy fragment output and literal swizzles in GLSL ES 3](../../../docs/reference/rendering.md#legacy-fragment-output-and-literal-swizzles-in-glsl-es-3).
- [GL_RG16 render targets](../../../docs/reference/rendering.md#gl_rg16-render-targets).

## Open

Later chapters, the base (`v0`) package, and iOS are unverified.
