# SPIRV-Cross (core + MSL subset)

The core SPIR-V parser/IR and Metal Shading Language backend from SPIRV-Cross upstream `main` commit `41c2648c7d1d45b9c97922af2f6ad75e26802c29` (2026-12-04, unpatched; the same pinned revision as the offline `spirv-cross` CLI). Upstream: <https://github.com/KhronosGroup/SPIRV-Cross>.
License: Apache-2.0 (some Khronos headers MIT), see `LICENSE` and `LICENSES/`.

The Vulkan layer (`dm/gfx/vk/vk_spirv.cpp`, `dm/gfx/vk/hle_vk.m`) uses `spirv_cross::CompilerMSL` as a runtime fallback when a game passes a SPIR-V module to `vkCreateShaderModule` that is not in the offline `vk_shaders.metallib` (for example, FNA3D/SDL_GPU and DXVK games that generate SPIR-V lazily on first draw). `dm/host/Makefile` builds the 6 `.cpp` files here into `gen/spirv_cross/libspirv_cross.a`; the iOS build compiles the same files (`dm/ios/tools/gen_build.py` reads them from the Makefile).

Only the files required by `CompilerMSL` are kept: `spirv_cross.cpp`, `spirv_parser.cpp`, `spirv_cross_parsed_ir.cpp`, `spirv_cfg.cpp`, `spirv_glsl.cpp`, `spirv_msl.cpp`, and their headers (no HLSL, C++, Reflection, C API, or CLI).
