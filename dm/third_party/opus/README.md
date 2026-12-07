# libopus (Opus decoder subset)

The single-stream and multi-stream Opus decoders from libopus 1.5.2 (release archive `opus-1.5.2.tar.gz`, 2024-04-12), unmodified. Upstream: <https://opus-codec.org> / <https://gitlab.xiph.org/xiph/opus>.
License: BSD 3-Clause, see `COPYING`; authors in `AUTHORS`.

The host implements Horizon's `hwopus` service (`nn::codec::HardwareOpusDecoder`, `HardwareOpusMultiStreamDecoder`, and the C / manager APIs) on it (`dm/host/hle_codec.c`), isolated from guest modules just as Switch's `hwopus` sysmodule is. `dm/host/Makefile` builds every `.c` here into `gen/opus/libopus.a`; the iOS build compiles the same files (`dm/ios/tools/gen_build.py` reads them from the Makefile).

Only the files the arm64 floating-point decoder needs are kept: the 68 `.c` sources and 69 headers pulled in by linking the single-stream and multi-stream decoders (no encoder, no fixed-point SILK, no DNN/DRED/OSCE, no runtime CPU detection). Configuration is passed via compiler `-D` flags (`OPUS_BUILD`, `USE_ALLOCA`, `HAVE_LRINTF`, `HAVE_LRINT`, and the baseline arm64 NEON intrinsic flags `OPUS_ARM_MAY_HAVE_NEON_INTR`, `OPUS_ARM_PRESUME_NEON_INTR`, `OPUS_ARM_PRESUME_AARCH64_NEON_INTR`) with no `config.h`, so its include paths never collide with `dm/third_party/dav1d/config/config.h` in the flat iOS Xcode build.
