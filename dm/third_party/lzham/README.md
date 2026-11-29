Source: https://github.com/richgel999/lzham_codec at commit `d379b1f` (`include/lzham.h` and `lzhamdecomp/*.h`, `lzhamdecomp/*.cpp` only — decompressor without the compressor or build scripts). License: Public Domain (`LICENSE`).

Use: `dm/gfx/tools/lzham.py` compiles `dm/gfx/tools/lzham_api.cpp` and `lzhamdecomp/*.cpp` into a cached shared library on demand with `clang++` so `dm/gfx/tools/datnx.py` can decode LZHAM-compressed `.DATNX` archive members in-process without an external `pylzham` install.

Local portability changes for Apple Silicon and modern clang/libc++:
- `lzhamdecomp/lzham_traits.h`: use `__is_pod(T)` on clang instead of the old libstdc++ internal `std::__is_pod<T>::__value`.
- `lzhamdecomp/lzham_core.h`: set `LZHAM_PLATFORM_PC` / `LZHAM_PLATFORM_PC_X64` / `LZHAM_PLATFORM_PC_X86` on `TARGET_OS_MAC` only for x86/x86_64 builds, keeping 64-bit little-endian unaligned loads on arm64.
- `lzhamdecomp/lzham_platform.h`: guard x86 `int $3` and `pause` inline assembly behind `__i386__ || __x86_64__` and fall back to `__builtin_trap()` on non-x86 targets.
- `lzhamdecomp/lzham_platform.cpp`: replace MSVC-syntax `__asm {int 3}` on macOS with `__builtin_trap()`.
