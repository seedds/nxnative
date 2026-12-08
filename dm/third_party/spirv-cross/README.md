# SPIRV-Cross (core + MSL subset)

The core SPIR-V parser/IR and Metal Shading Language backend from SPIRV-Cross `vulkan-sdk-1.4.363.0` (upstream commit `f11ba9f0b21ba8fc15153d50a2a1ae31ab1cf8f7`), with `dm/gfx/tools/spirv_cross_bin/ordered-ne.patch` applied (the same pinned revision and patch as the offline `spirv-cross` CLI). Upstream: <https://github.com/KhronosGroup/SPIRV-Cross>.
License: Apache-2.0 (some Khronos headers MIT), see `LICENSE` and `LICENSES/`.

The Vulkan layer (`dm/gfx/vk/vk_spirv.cpp`, `dm/gfx/vk/hle_vk.m`) uses `spirv_cross::CompilerMSL` as a runtime fallback when a game passes a SPIR-V module to `vkCreateShaderModule` that is not in the offline `vk_shaders.metallib` (for example, FNA3D/SDL_GPU and DXVK games that generate SPIR-V lazily on first draw). `dm/host/Makefile` builds the 6 `.cpp` files here into `gen/spirv_cross/libspirv_cross.a`; the iOS build compiles the same files (`dm/ios/tools/gen_build.py` reads them from the Makefile).

Only the files required by `CompilerMSL` are kept: `spirv_cross.cpp`, `spirv_parser.cpp`, `spirv_cross_parsed_ir.cpp`, `spirv_cfg.cpp`, `spirv_glsl.cpp`, `spirv_msl.cpp`, and their headers (no HLSL, C++, Reflection, C API, or CLI).
