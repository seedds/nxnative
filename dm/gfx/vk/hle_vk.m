// Vulkan → Metal layer for games that render with Vulkan (Hades: The Forge renderer). The game's vk* imports bind to the functions here through the host's import
// table (hle.h swhle); the Vulkan loader (subsdk0) and NVIDIA's driver (subsdk1) are not loaded. vkGet{Instance,Device}ProcAddr look names up in the same table
// (a name ending in KHR is also tried without it, for extensions promoted to core 1.1); every name the game asks for is logged once.
// Model:
//   · one physical device shaped like the Switch's Tegra X1: Vulkan 1.1, one queue family, 3 memory types on one heap;
//   · device memory = one shared-storage MTLBuffer, created on the first buffer bind or map (memory that only backs images never gets one); images are
//     standalone private MTLTextures and ignore their memory binding, except linear 2D images, whose texture is made over the bound buffer;
//   · command buffers are recorded into a host list and replayed at vkQueueSubmit into one MTLCommandBuffer on this layer's own queue, which then signals g_ev
//     with the next value; fences complete from the completion handler; semaphores and pipeline barriers do nothing (one serial queue, Metal tracks hazards); events are
//     set by the host or by a submit (vkCmdWaitEvents waits for nothing: see docs/reference/rendering.md, Vulkan layer);
//     queries are results of their submit: timestamps its completion time, occlusion counts from a visibility buffer;
//   · shaders come from the offline library built by dm/gfx/tools/vk_shaders.py (<DM_MSL_DIR>/vk/): a module is found by the hash of its SPIR-V, and its table
//     row says which Metal slot each (set, binding) went to (an array of n descriptors: n slots from there; push constants: their own buffer slot);
//     vertex buffers sit at slot 30 - binding;
//     Compute shaders are kernels dispatched at their table row's local size on the same command buffer's compute encoder;
//   · swapchain images are registered with the NVN layer's present path (mtl_ext_tex), which shows a frame once g_ev reaches the value of the frame's last submit.
// Environment: DM_VK_LOG=1 logs object creation; DM_VK_CAPTURE=<dir> writes every SPIR-V module the game creates (sh_capture); DM_VK_PASS_JOIN=0 gives every render pass
// an encoder of its own (join_rp).
#define VK_NO_PROTOTYPES
#include "../../host/hle.h"
#include "../nvn/nvn_mtl.h"
#include "../nvn/nvn_dbnd.h"
#import "../nvn/host_msl.h"
#include "vk_spirv.h"
#include <vulkan/vulkan_core.h>
#include <vulkan/vulkan_vi.h>
#import <Metal/Metal.h>
#include <CommonCrypto/CommonDigest.h>
#include <CoreFoundation/CoreFoundation.h>
#include <math.h>
#include <stdatomic.h>
#include <time.h>

int mtl_fps_target(void);   // nvn_mtl.m: 60, or 30 when the frame rate is halved
int mtl_link_active(void); int mtl_link_silent(void); int mtl_link_wait_tick(int vsyncs, uint64_t timeout_ns);   // nvn_mtl.m: whether the display link presents, whether it has been silent for STALL_NS, and the wait for its ticks
void dm_vi_layer_crop(int c[4]);   // hle_vi.c: x, y, w, h the game last cropped its layer to (all 0 = none)

#define VLOG(...) LOG("[vk] " __VA_ARGS__)
#define RED1(...) do { static int once_; if (!once_) { once_ = 1; LOG("[vk] [RED] " __VA_ARGS__); } } while (0)
static int g_log;
#define OLOG(...) do { if (g_log) VLOG(__VA_ARGS__); } while (0)

// VK: one Vulkan function, checked against its PFN_ type and registered in the host's import table under its own name
#define VK(name, ret, ...)                                                                       \
    static ret h_##name(__VA_ARGS__);                                                            \
    static const PFN_##name chk_##name __attribute__((unused)) = h_##name;                       \
    DM_REGISTER("swhle", hle_ent, e_##name, {#name, (void *)h_##name}); \
    static ret h_##name(__VA_ARGS__)
// VKB: the same, run on the thread's big host stack (hle_bigstack.c; register arguments only): for the functions that call into Metal on game threads, whose stacks can be small
#define VKB(name, ret, ...)                                                                      \
    static ret h_##name(__VA_ARGS__) __attribute__((used));                                      \
    static const PFN_##name chk_##name __attribute__((unused)) = h_##name;                       \
    extern const char h_##name##_bs[];                                                           \
    __asm__(".text\n.p2align 2\n.globl _h_" #name "_bs\n.private_extern _h_" #name "_bs\n_h_" #name "_bs:\n" \
            "    adrp x16, _h_" #name "@PAGE\n    add x16, x16, _h_" #name "@PAGEOFF\n    b _dm_bigstack_enter\n"); \
    DM_REGISTER("swhle", hle_ent, e_##name, {#name, (void *)h_##name##_bs}); \
    static ret h_##name(__VA_ARGS__)
// VK_ALIAS: register a promoted core or extension alias for an existing VK() entry point
#define VK_ALIAS(alias, target)                                                                  \
    static const PFN_##alias chk_##alias __attribute__((unused)) = h_##target;                   \
    DM_REGISTER("swhle", hle_ent, e_##alias, {#alias, (void *)h_##target})

static uint32_t umin(uint32_t a, uint32_t b) { return a < b ? a : b; }
static uint32_t umax(uint32_t a, uint32_t b) { return a > b ? a : b; }

// ---------- Formats ----------
enum { K_COLOR, K_INT, K_DEPTH, K_DS, K_STENCIL, K_BLOCK };
typedef struct { VkFormat vk; MTLPixelFormat pf; MTLVertexFormat vf; uint8_t bytes, bw, bh, kind, conv; } fmt_t;   // bytes per texel, or per block (bw x bh) for compressed formats; conv: see FX
#define FC(v, p, x, b) {VK_FORMAT_##v, MTLPixelFormat##p, MTLVertexFormat##x, b, 1, 1, K_COLOR}
#define FI(v, p, x, b) {VK_FORMAT_##v, MTLPixelFormat##p, MTLVertexFormat##x, b, 1, 1, K_INT}
#define FD(v, p, b, k) {VK_FORMAT_##v, MTLPixelFormat##p, MTLVertexFormatInvalid, b, 1, 1, k}
#define FB(v, p, b, w, h) {VK_FORMAT_##v, MTLPixelFormat##p, MTLVertexFormatInvalid, b, w, h, K_BLOCK}
#define FV(v, x, b) {VK_FORMAT_##v, MTLPixelFormatInvalid, MTLVertexFormat##x, b, 1, 1, K_COLOR}
// Packed formats Metal has no texture for: the texture is the wider format and the host unpacks the texels into it (conv_unpack for linear images the CPU fills
// through their memory, GPU compute conv_b2i / conv_i2b for buffer <-> image copies). Super Mario 3D All-Stars' Super Mario 64 keeps its N64 textures so, R4G4 among them
enum { CV_NONE, CV_R4G4, CV_B4G4R4A4, CV_B5G6R5, CV_B5G5R5A1, CV_A4R4G4B4, CV_A4B4G4R4, CV_D24 };
#define FX(v, p, b, c) {VK_FORMAT_##v, MTLPixelFormat##p, MTLVertexFormatInvalid, b, 1, 1, K_COLOR, c}
#define FDX(v, p, b, k, c) {VK_FORMAT_##v, MTLPixelFormat##p, MTLVertexFormatInvalid, b, 1, 1, k, c}
static const fmt_t g_fmts[] = {
    FC(R8_UNORM, R8Unorm, UCharNormalized, 1), FC(R8_SNORM, R8Snorm, CharNormalized, 1), FI(R8_UINT, R8Uint, UChar, 1), FI(R8_SINT, R8Sint, Char, 1),
    FC(R8G8_UNORM, RG8Unorm, UChar2Normalized, 2), FC(R8G8_SNORM, RG8Snorm, Char2Normalized, 2), FI(R8G8_UINT, RG8Uint, UChar2, 2), FI(R8G8_SINT, RG8Sint, Char2, 2),
    FC(R8G8B8A8_UNORM, RGBA8Unorm, UChar4Normalized, 4), FC(R8G8B8A8_SNORM, RGBA8Snorm, Char4Normalized, 4), FI(R8G8B8A8_UINT, RGBA8Uint, UChar4, 4),
    FI(R8G8B8A8_SINT, RGBA8Sint, Char4, 4), FC(R8G8B8A8_SRGB, RGBA8Unorm_sRGB, Invalid, 4),
    FC(B8G8R8A8_UNORM, BGRA8Unorm, UChar4Normalized_BGRA, 4), FC(B8G8R8A8_SRGB, BGRA8Unorm_sRGB, Invalid, 4),
    FC(A8B8G8R8_UNORM_PACK32, RGBA8Unorm, UChar4Normalized, 4), FC(A8B8G8R8_SRGB_PACK32, RGBA8Unorm_sRGB, Invalid, 4),
    FC(A2B10G10R10_UNORM_PACK32, RGB10A2Unorm, UInt1010102Normalized, 4), FI(A2B10G10R10_UINT_PACK32, RGB10A2Uint, Invalid, 4),
    FC(B10G11R11_UFLOAT_PACK32, RG11B10Float, FloatRG11B10, 4), FC(E5B9G9R9_UFLOAT_PACK32, RGB9E5Float, FloatRGB9E5, 4),
    FC(R5G6B5_UNORM_PACK16, B5G6R5Unorm, Invalid, 2), FC(A1R5G5B5_UNORM_PACK16, BGR5A1Unorm, Invalid, 2), FC(R5G5B5A1_UNORM_PACK16, A1BGR5Unorm, Invalid, 2),
    FC(R4G4B4A4_UNORM_PACK16, ABGR4Unorm, Invalid, 2),   // Metal names a packed format's components from the low bits, Vulkan from the high bits
    FX(R4G4_UNORM_PACK8, RG8Unorm, 1, CV_R4G4), FX(B4G4R4A4_UNORM_PACK16, RGBA8Unorm, 2, CV_B4G4R4A4), FX(B5G6R5_UNORM_PACK16, RGBA8Unorm, 2, CV_B5G6R5),
    FX(B5G5R5A1_UNORM_PACK16, RGBA8Unorm, 2, CV_B5G5R5A1),
    FC(R16_UNORM, R16Unorm, UShortNormalized, 2), FC(R16_SNORM, R16Snorm, ShortNormalized, 2), FI(R16_UINT, R16Uint, UShort, 2), FI(R16_SINT, R16Sint, Short, 2),
    FC(R16_SFLOAT, R16Float, Half, 2),
    FC(R16G16_UNORM, RG16Unorm, UShort2Normalized, 4), FC(R16G16_SNORM, RG16Snorm, Short2Normalized, 4), FI(R16G16_UINT, RG16Uint, UShort2, 4),
    FI(R16G16_SINT, RG16Sint, Short2, 4), FC(R16G16_SFLOAT, RG16Float, Half2, 4),
    FC(R16G16B16A16_UNORM, RGBA16Unorm, UShort4Normalized, 8), FC(R16G16B16A16_SNORM, RGBA16Snorm, Short4Normalized, 8),
    FI(R16G16B16A16_UINT, RGBA16Uint, UShort4, 8), FI(R16G16B16A16_SINT, RGBA16Sint, Short4, 8), FC(R16G16B16A16_SFLOAT, RGBA16Float, Half4, 8),
    FI(R32_UINT, R32Uint, UInt, 4), FI(R32_SINT, R32Sint, Int, 4), FC(R32_SFLOAT, R32Float, Float, 4),
    FI(R32G32_UINT, RG32Uint, UInt2, 8), FI(R32G32_SINT, RG32Sint, Int2, 8), FC(R32G32_SFLOAT, RG32Float, Float2, 8),
    FI(R32G32B32_UINT, Invalid, UInt3, 12), FI(R32G32B32_SINT, Invalid, Int3, 12), FC(R32G32B32_SFLOAT, Invalid, Float3, 12),
    FI(R32G32B32A32_UINT, RGBA32Uint, UInt4, 16), FI(R32G32B32A32_SINT, RGBA32Sint, Int4, 16), FC(R32G32B32A32_SFLOAT, RGBA32Float, Float4, 16),
    FD(D16_UNORM, Depth16Unorm, 2, K_DEPTH), FDX(X8_D24_UNORM_PACK32, Depth32Float, 4, K_DEPTH, CV_D24), FD(D32_SFLOAT, Depth32Float, 4, K_DEPTH),
    FD(S8_UINT, Stencil8, 1, K_STENCIL), FDX(D24_UNORM_S8_UINT, Depth32Float_Stencil8, 4, K_DS, CV_D24), FD(D32_SFLOAT_S8_UINT, Depth32Float_Stencil8, 8, K_DS),
    FB(BC1_RGB_UNORM_BLOCK, BC1_RGBA, 8, 4, 4), FB(BC1_RGB_SRGB_BLOCK, BC1_RGBA_sRGB, 8, 4, 4), FB(BC1_RGBA_UNORM_BLOCK, BC1_RGBA, 8, 4, 4),
    FB(BC1_RGBA_SRGB_BLOCK, BC1_RGBA_sRGB, 8, 4, 4), FB(BC2_UNORM_BLOCK, BC2_RGBA, 16, 4, 4), FB(BC2_SRGB_BLOCK, BC2_RGBA_sRGB, 16, 4, 4),
    FB(BC3_UNORM_BLOCK, BC3_RGBA, 16, 4, 4), FB(BC3_SRGB_BLOCK, BC3_RGBA_sRGB, 16, 4, 4), FB(BC4_UNORM_BLOCK, BC4_RUnorm, 8, 4, 4),
    FB(BC4_SNORM_BLOCK, BC4_RSnorm, 8, 4, 4), FB(BC5_UNORM_BLOCK, BC5_RGUnorm, 16, 4, 4), FB(BC5_SNORM_BLOCK, BC5_RGSnorm, 16, 4, 4),
    FB(BC6H_UFLOAT_BLOCK, BC6H_RGBUfloat, 16, 4, 4), FB(BC6H_SFLOAT_BLOCK, BC6H_RGBFloat, 16, 4, 4), FB(BC7_UNORM_BLOCK, BC7_RGBAUnorm, 16, 4, 4),
    FB(BC7_SRGB_BLOCK, BC7_RGBAUnorm_sRGB, 16, 4, 4),
    FB(ETC2_R8G8B8_UNORM_BLOCK, ETC2_RGB8, 8, 4, 4), FB(ETC2_R8G8B8_SRGB_BLOCK, ETC2_RGB8_sRGB, 8, 4, 4),
    FB(ETC2_R8G8B8A1_UNORM_BLOCK, ETC2_RGB8A1, 8, 4, 4), FB(ETC2_R8G8B8A1_SRGB_BLOCK, ETC2_RGB8A1_sRGB, 8, 4, 4),
    FB(ETC2_R8G8B8A8_UNORM_BLOCK, EAC_RGBA8, 16, 4, 4), FB(ETC2_R8G8B8A8_SRGB_BLOCK, EAC_RGBA8_sRGB, 16, 4, 4),
    FB(EAC_R11_UNORM_BLOCK, EAC_R11Unorm, 8, 4, 4), FB(EAC_R11_SNORM_BLOCK, EAC_R11Snorm, 8, 4, 4),
    FB(EAC_R11G11_UNORM_BLOCK, EAC_RG11Unorm, 16, 4, 4), FB(EAC_R11G11_SNORM_BLOCK, EAC_RG11Snorm, 16, 4, 4),
    FB(ASTC_4x4_UNORM_BLOCK, ASTC_4x4_LDR, 16, 4, 4), FB(ASTC_4x4_SRGB_BLOCK, ASTC_4x4_sRGB, 16, 4, 4),
    FB(ASTC_5x4_UNORM_BLOCK, ASTC_5x4_LDR, 16, 5, 4), FB(ASTC_5x4_SRGB_BLOCK, ASTC_5x4_sRGB, 16, 5, 4),
    FB(ASTC_5x5_UNORM_BLOCK, ASTC_5x5_LDR, 16, 5, 5), FB(ASTC_5x5_SRGB_BLOCK, ASTC_5x5_sRGB, 16, 5, 5),
    FB(ASTC_6x5_UNORM_BLOCK, ASTC_6x5_LDR, 16, 6, 5), FB(ASTC_6x5_SRGB_BLOCK, ASTC_6x5_sRGB, 16, 6, 5),
    FB(ASTC_6x6_UNORM_BLOCK, ASTC_6x6_LDR, 16, 6, 6), FB(ASTC_6x6_SRGB_BLOCK, ASTC_6x6_sRGB, 16, 6, 6),
    FB(ASTC_8x5_UNORM_BLOCK, ASTC_8x5_LDR, 16, 8, 5), FB(ASTC_8x5_SRGB_BLOCK, ASTC_8x5_sRGB, 16, 8, 5),
    FB(ASTC_8x6_UNORM_BLOCK, ASTC_8x6_LDR, 16, 8, 6), FB(ASTC_8x6_SRGB_BLOCK, ASTC_8x6_sRGB, 16, 8, 6),
    FB(ASTC_8x8_UNORM_BLOCK, ASTC_8x8_LDR, 16, 8, 8), FB(ASTC_8x8_SRGB_BLOCK, ASTC_8x8_sRGB, 16, 8, 8),
    FB(ASTC_10x5_UNORM_BLOCK, ASTC_10x5_LDR, 16, 10, 5), FB(ASTC_10x5_SRGB_BLOCK, ASTC_10x5_sRGB, 16, 10, 5),
    FB(ASTC_10x6_UNORM_BLOCK, ASTC_10x6_LDR, 16, 10, 6), FB(ASTC_10x6_SRGB_BLOCK, ASTC_10x6_sRGB, 16, 10, 6),
    FB(ASTC_10x8_UNORM_BLOCK, ASTC_10x8_LDR, 16, 10, 8), FB(ASTC_10x8_SRGB_BLOCK, ASTC_10x8_sRGB, 16, 10, 8),
    FB(ASTC_10x10_UNORM_BLOCK, ASTC_10x10_LDR, 16, 10, 10), FB(ASTC_10x10_SRGB_BLOCK, ASTC_10x10_sRGB, 16, 10, 10),
    FB(ASTC_12x10_UNORM_BLOCK, ASTC_12x10_LDR, 16, 12, 10), FB(ASTC_12x10_SRGB_BLOCK, ASTC_12x10_sRGB, 16, 12, 10),
    FB(ASTC_12x12_UNORM_BLOCK, ASTC_12x12_LDR, 16, 12, 12), FB(ASTC_12x12_SRGB_BLOCK, ASTC_12x12_sRGB, 16, 12, 12),
    // Vertex-only formats: integers read as unnormalized floats (USCALED / SSCALED, Metal converts the integer formats to the shader's float type) and three components.
    // Super Mario Galaxy's GX vertex data is mostly these (positions as R16G16B16_SSCALED, colours as R8G8B8A8_USCALED…)
    FV(R8_USCALED, UChar, 1), FV(R8_SSCALED, Char, 1), FV(R8G8_USCALED, UChar2, 2), FV(R8G8_SSCALED, Char2, 2),
    FV(R8G8B8_UNORM, UChar3Normalized, 3), FV(R8G8B8_SNORM, Char3Normalized, 3), FV(R8G8B8_USCALED, UChar3, 3), FV(R8G8B8_SSCALED, Char3, 3),
    FV(R8G8B8_UINT, UChar3, 3), FV(R8G8B8_SINT, Char3, 3), FV(R8G8B8A8_USCALED, UChar4, 4), FV(R8G8B8A8_SSCALED, Char4, 4),
    FV(R16_USCALED, UShort, 2), FV(R16_SSCALED, Short, 2), FV(R16G16_USCALED, UShort2, 4), FV(R16G16_SSCALED, Short2, 4),
    FV(R16G16B16_UNORM, UShort3Normalized, 6), FV(R16G16B16_SNORM, Short3Normalized, 6), FV(R16G16B16_USCALED, UShort3, 6), FV(R16G16B16_SSCALED, Short3, 6),
    FV(R16G16B16_UINT, UShort3, 6), FV(R16G16B16_SINT, Short3, 6), FV(R16G16B16_SFLOAT, Half3, 6),
    FV(R16G16B16A16_USCALED, UShort4, 8), FV(R16G16B16A16_SSCALED, Short4, 8),
    FV(A2B10G10R10_SNORM_PACK32, Int1010102Normalized, 4),
};
static const fmt_t *g_fmt_by[VK_FORMAT_ASTC_12x12_SRGB_BLOCK + 1];
// VK_EXT_4444_formats: enum values are 1000340000 and up, past the dense table above indexed by VkFormat.
// Metal names packed components from the low bits and Vulkan from the high bits (MTLPixelFormatABGR4Unorm reads 0x4321 as R 4, G 3, B 2, A 1), so
// R4G4B4A4 matches ABGR4Unorm while A4R4G4B4 and A4B4G4R4 (alpha high) have no Metal equivalent. Both map to RGBA8Unorm over 2-byte guest texels,
// keeping Vulkan's RGBA channel order so sampling, blending, clears and color-attachment writes all agree.
static const fmt_t g_fmts_ext[] = {
    FX(A4R4G4B4_UNORM_PACK16, RGBA8Unorm, 2, CV_A4R4G4B4),   // A 15:12, R 11:8, G 7:4, B 3:0
    FX(A4B4G4R4_UNORM_PACK16, RGBA8Unorm, 2, CV_A4B4G4R4),   // A 15:12, B 11:8, G 7:4, R 3:0
};
static void fmt_init(void) { for (size_t i = 0; i < sizeof g_fmts / sizeof *g_fmts; i++) g_fmt_by[g_fmts[i].vk] = &g_fmts[i]; }
static const fmt_t *fmt_of(VkFormat f) {
    static pthread_once_t once = PTHREAD_ONCE_INIT; pthread_once(&once, fmt_init);
    if ((unsigned)f < sizeof g_fmt_by / sizeof *g_fmt_by) return g_fmt_by[f];
    for (size_t i = 0; i < sizeof g_fmts_ext / sizeof *g_fmts_ext; i++) if (g_fmts_ext[i].vk == f) return &g_fmts_ext[i];
    return NULL;
}
static int fmt_has_depth(const fmt_t *f) { return f && (f->kind == K_DEPTH || f->kind == K_DS); }
static int fmt_has_stencil(const fmt_t *f) { return f && (f->kind == K_STENCIL || f->kind == K_DS); }
static int fmt_is_signed_int(const fmt_t *f) {
    if (!f || f->kind != K_INT) return 0;
    switch (f->vk) {
    case VK_FORMAT_R8_SINT: case VK_FORMAT_R8G8_SINT: case VK_FORMAT_R8G8B8A8_SINT: case VK_FORMAT_R16_SINT: case VK_FORMAT_R16G16_SINT: case VK_FORMAT_R16G16B16A16_SINT:
    case VK_FORMAT_R32_SINT: case VK_FORMAT_R32G32_SINT: case VK_FORMAT_R32G32B32_SINT: case VK_FORMAT_R32G32B32A32_SINT: return 1;
    default: return 0;
    }
}
// VkClearColorValue is a union whose member the cleared format names: int32 for a signed integer format, uint32 for an unsigned one, float32 for every other. Metal takes
// doubles and converts them to the attachment's type, so the member must be read as its own type (a uint32 above INT32_MAX saturates a signed attachment)
static MTLClearColor fmt_clear_color(const fmt_t *f, const VkClearColorValue *v) {
    if (fmt_is_signed_int(f)) return MTLClearColorMake(v->int32[0], v->int32[1], v->int32[2], v->int32[3]);
    if (f && f->kind == K_INT) return MTLClearColorMake(v->uint32[0], v->uint32[1], v->uint32[2], v->uint32[3]);
    return MTLClearColorMake(v->float32[0], v->float32[1], v->float32[2], v->float32[3]);
}

// ---------- Device-wide state ----------
static id<MTLDevice> g_dev;
static id<MTLCommandQueue> g_q;
static id<MTLSharedEvent> g_ev;                 // signalled with ++g_ev_val at the end of every submit
static id<MTLDepthStencilState> g_dss_off;      // pipelines without depth / stencil
static MTLReadWriteTextureTier g_rw_tex_tier;
static MTLArgumentBuffersTier g_ab_tier;
static NSUInteger g_ab_sampler_limit;
static uint64_t g_ev_val;                       // under g_qmu
static _Atomic uint64_t g_done;                 // highest value whose command buffer has completed
static pthread_mutex_t g_qmu = PTHREAD_MUTEX_INITIALIZER, g_done_mu = PTHREAD_MUTEX_INITIALIZER, g_mem_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_done_cv = PTHREAD_COND_INITIALIZER;
static _Atomic uint64_t g_n_draw, g_n_pass, g_n_submit, g_n_copy, g_n_pso, g_n_disp, g_n_skip, g_n_skip_disp, g_n_comp_enc, g_mem_bytes;   // skipped draws / dispatches, and compute encoders created
static _Atomic uint64_t g_n_resume;   // render encoders that resumed a split pass (t_vk_fan)
static _Atomic uint64_t g_n_join;     // render passes drawn in the encoder of the pass before (join_rp)
static _Atomic uint32_t g_fan_pipes;   // triangle-fan pipelines created: until there is one, no command buffer is scanned for fans (fan_prepare)
static pthread_mutex_t g_ab_sampler_mu = PTHREAD_MUTEX_INITIALIZER;
static NSUInteger g_ab_sampler_count;
@interface VkSamplerMetal : NSObject
@property (nonatomic, strong) MTLSamplerDescriptor *descriptor;
@property (nonatomic, strong) id<MTLSamplerState> state;
@property (nonatomic, strong) id<MTLSamplerState> argumentState;
- (id<MTLSamplerState>)argumentSampler;
@end
static id<MTLSamplerState> ab_sampler_fail(void) {
    RED1("argument-buffer sampler creation failed or reached maxArgumentBufferSamplerCount device limit %lu", (unsigned long)g_ab_sampler_limit);
    return nil;
}
@implementation VkSamplerMetal
- (id<MTLSamplerState>)argumentSampler {
    pthread_mutex_lock(&g_ab_sampler_mu);
    if (!_argumentState) {
        if (g_ab_sampler_count >= g_ab_sampler_limit) {
            id<MTLSamplerState> failed = ab_sampler_fail(); pthread_mutex_unlock(&g_ab_sampler_mu); return failed;
        }
        MTLSamplerDescriptor *d = [_descriptor copy]; d.supportArgumentBuffers = YES;
        _argumentState = [g_dev newSamplerStateWithDescriptor:d];
        if (!_argumentState) {
            id<MTLSamplerState> failed = ab_sampler_fail(); pthread_mutex_unlock(&g_ab_sampler_mu); return failed;
        }
        g_ab_sampler_count++;
    }
    id<MTLSamplerState> result = _argumentState; pthread_mutex_unlock(&g_ab_sampler_mu); return result;
}
- (void)dealloc {
    if (_argumentState) { pthread_mutex_lock(&g_ab_sampler_mu); g_ab_sampler_count--; pthread_mutex_unlock(&g_ab_sampler_mu); }
}
@end

// Shader table (<DM_MSL_DIR>/vk/vk_shaders.tsv): resource kind u / b / t / s / c, its (set, binding) in the game's SPIR-V and the Metal slot it was moved to;
// p is the push-constant block; U / B / T / S are members of a set's argument buffer at buffer slot `slot`, with a separate Metal ID (+ element);
// o is a dynamic offset's index in q, and q is the slot of that offset buffer
typedef struct { char kind; uint8_t set, slot; uint16_t count, binding, arg_id; } shres;
typedef struct { unsigned stride; char signature[17]; } tess_layout;
typedef struct { uint32_t stride, pos_desc, loc_desc[32]; } geom_vtx_layout;
typedef struct {
    char key[17], entry[17], metal[52];
    int frag, comp, nres, geom_vp;   // geom_vp: location + 1
    uint16_t wg[3]; shres *res;     // res: owned for the loaded table's lifetime
    unsigned tess_domain, tess_points, tess_partition, tess_winding;
    tess_layout tess_input, tess_control, tess_patch;
    uint8_t geom_in, geom_out_prim, geom_inv; uint16_t geom_max_v, geom_max_p;
    geom_vtx_layout geom_vtx;
} shinfo;
enum { ST_VERT, ST_FRAG, ST_COMP, ST_TESS_VERT, ST_TESS_CTRL, ST_TESS_EVAL, ST_GEOM, ST_COUNT };
static int compute_encoder_stage(int st) { return st == ST_COMP || st == ST_TESS_VERT || st == ST_TESS_CTRL; }
static int is_arg(char k) { return k && strchr("UBTS", k); }
static shinfo *g_sh; static int g_nsh;
static id<MTLLibrary> g_lib;
static int sh_cmp(const void *a, const void *b) { return memcmp(((const shinfo *)a)->key, ((const shinfo *)b)->key, 16); }
static int sh_number(const char **p, unsigned *out) {
    if (**p < '0' || **p > '9') return 0;
    char *end; unsigned long value = strtoul(*p, &end, 10);
    if (value > UINT16_MAX) return 0;   // every numeric table field fits in the metadata's uint16_t
    *p = end; *out = (unsigned)value; return 1;
}
static int sh_u32(const char **p, uint32_t *out) {
    if (**p < '0' || **p > '9') return 0;
    char *end; unsigned long long value = strtoull(*p, &end, 10);
    if (value > UINT32_MAX) return 0;
    *p = end; *out = (uint32_t)value; return 1;
}
static int sh_geom_vtx(const char **p, geom_vtx_layout *g) {
    if (!sh_u32(p, &g->stride) || !g->stride || (g->stride % 4) || **p != ',') return 0;
    (*p)++;
    if (!sh_u32(p, &g->pos_desc)) return 0;
    while (**p == ',') {
        (*p)++;
        unsigned loc; uint32_t desc;
        if (!sh_number(p, &loc) || loc >= 32 || **p != '=') return 0;
        (*p)++;
        if (!sh_u32(p, &desc)) return 0;
        g->loc_desc[loc] = desc;
    }
    return !**p;
}
static int sh_tess_layout(const char **p, tess_layout *layout) {
    if (!sh_number(p, &layout->stride) || **p != ',') return 0;
    (*p)++;
    if (strspn(*p, "0123456789abcdef") != 16) return 0;
    memcpy(layout->signature, *p, 16);
    *p += 16;
    return !**p || **p == ';' || *(*p)++ == ',';
}
static int sh_tess_mode(const char **p, unsigned *value, unsigned max) {
    return sh_number(p, value) && *value && *value <= max && *(*p)++ == ',';
}
static int sh_read_resources(shinfo *s, char *res) {
    size_t count = 0;
    for (const char *p = res ? res : ""; *p;) {
        p += strspn(p, " \r"); if (!*p) break;
        count++; p += strcspn(p, " \r");
    }
    if (count > INT32_MAX) die("[vk] shader resource table is too large");
    s->nres = 0; s->res = NULL;
    if (!count) return 1;
    shres *entries = calloc(count, sizeof *entries);
    if (!entries) die("[vk] out of memory for shader resources");
    char *save = NULL;
    for (char *t = res ? strtok_r(res, " \r", &save) : NULL; t; t = strtok_r(NULL, " \r", &save)) {
        char k = t[0]; const char *p = t + 1; unsigned st, b, sl, n = 1, id;
        if (!strchr("ubtscpUBTSoq", k) || *p++ != ':' || !sh_number(&p, &st) || *p++ != '.' || !sh_number(&p, &b) ||
            *p++ != '=' || !sh_number(&p, &sl)) goto invalid;
        id = b;   // older argument-buffer tables used a binding as the ID
        if (*p == '*') { p++; if (!sh_number(&p, &n)) goto invalid; }
        if (*p == '@') { p++; if (!is_arg(k) || !sh_number(&p, &id)) goto invalid; }
        unsigned limit = k == 'o' ? 32 : k == 's' || k == 'c' ? 16 : 31;
        if (*p || st >= 8 || b >= 128 || !n || n > 4096 || sl >= limit || (size_t)s->nres >= count ||
            (!is_arg(k) && n > limit - sl) || (strchr("poq", k) && n != 1)) goto invalid;
        entries[s->nres++] = (shres){k, (uint8_t)st, (uint8_t)sl, (uint16_t)n, (uint16_t)b, (uint16_t)id};
        continue;
    invalid:
        LOG("[vk] [RED] shader table %s: invalid resource %s; shader refused", s->key, t);
        free(entries); s->nres = 0; return 0;
    }
    s->res = entries; return 1;
}
static void sh_read_table(FILE *f) {
    char *line = NULL; size_t length = 0; int cap = g_nsh;
    ssize_t n;
    while ((n = getline(&line, &length, f)) >= 0) {
        if (n && line[n - 1] == '\n') { line[--n] = 0; if (n && line[n - 1] == '\r') line[--n] = 0; }
        if (!n || line[0] == '#') continue;
        char *rest = line, *key = strsep(&rest, "\t"), *stage = strsep(&rest, "\t"), *res = strsep(&rest, "\t");   // strsep keeps the empty resource field of a shader without resources
        if (!key || !stage || !res || strlen(key) != 16) { LOG("[vk] [RED] malformed shader table row; shader refused"); continue; }
        shinfo s = {0}; memcpy(s.key, key, 16); s.frag = !strcmp(stage, "frag");
        if (rest) {
            strsep(&rest, "\t");   // source path, present in both table formats
            const char *entry = strsep(&rest, "\t"), *metal = strsep(&rest, "\t");
            if (entry && metal && strlen(entry) == 16 && metal[0] && strlen(metal) < sizeof s.metal) {
                strlcpy(s.entry, entry, sizeof s.entry); strlcpy(s.metal, metal, sizeof s.metal);
            }
        }
        if (!strncmp(stage, "comp:", 5)) {
            const char *p = stage + 5; unsigned x, y, z;
            if (!sh_number(&p, &x) || *p++ != ',' || !sh_number(&p, &y) || *p++ != ',' || !sh_number(&p, &z) || *p || !x || !y || !z) goto invalid_stage;
            s.comp = 1; s.wg[0] = (uint16_t)x; s.wg[1] = (uint16_t)y; s.wg[2] = (uint16_t)z;
        } else if (!strncmp(stage, "geomvp:", 7)) {
            const char *p = stage + 7; unsigned loc;
            if (!sh_number(&p, &loc) || *p || loc >= 32) goto invalid_stage;
            s.geom_vp = (int)loc + 1;
        } else if (!strncmp(stage, "geom:", 5)) {
            const char *p = stage + 5; unsigned in_v, out_p, max_v, max_p, inv;
            if (!sh_tess_mode(&p, &in_v, 3) || !sh_tess_mode(&p, &out_p, 3) || !sh_tess_mode(&p, &max_v, 256) ||
                !sh_tess_mode(&p, &max_p, 256) || !sh_number(&p, &inv) || !inv || inv > 255 || *p) goto invalid_stage;
            s.geom_in = (uint8_t)in_v; s.geom_out_prim = (uint8_t)out_p;
            s.geom_max_v = (uint16_t)max_v; s.geom_max_p = (uint16_t)max_p; s.geom_inv = (uint8_t)inv;
        } else if (!strncmp(stage, "vert:g:", 7)) {
            const char *p = stage + 7;
            if (!sh_geom_vtx(&p, &s.geom_vtx)) goto invalid_stage;
        } else if (!strncmp(stage, "vert:", 5)) {
            const char *p = stage + 5;
            if (!sh_tess_layout(&p, &s.tess_input) || !s.tess_input.stride) goto invalid_stage;
            if (*p) {
                if (strncmp(p, ";g:", 3)) goto invalid_stage;
                p += 3;
                if (!sh_geom_vtx(&p, &s.geom_vtx)) goto invalid_stage;
            }
        } else if (!strncmp(stage, "tesc:", 5) || !strncmp(stage, "tese:", 5)) {
            const char *p = stage + 5;
            int control = stage[3] == 'c';
            if (control && !sh_tess_mode(&p, &s.tess_points, 32)) goto invalid_stage;
            if (!sh_tess_mode(&p, &s.tess_domain, 4) || s.tess_domain < 3) goto invalid_stage;
            if (control && (!sh_tess_mode(&p, &s.tess_partition, 3) || !sh_tess_mode(&p, &s.tess_winding, 2) ||
                            !sh_tess_layout(&p, &s.tess_input) || !s.tess_input.stride)) goto invalid_stage;
            if (!sh_tess_layout(&p, &s.tess_control) || !sh_tess_layout(&p, &s.tess_patch) || *p) goto invalid_stage;
        } else if (strcmp(stage, "vert") && !s.frag) goto invalid_stage;
        if (!sh_read_resources(&s, res)) continue;
        if (g_nsh == cap) { cap = cap ? cap * 2 : 128; shinfo *q = realloc(g_sh, cap * sizeof *g_sh); if (!q) die("[vk] out of memory for the shader table"); g_sh = q; }
        g_sh[g_nsh++] = s;
        continue;
    invalid_stage:
        LOG("[vk] [RED] shader table %s: invalid stage %s; shader refused", key, stage);
    }
    free(line);
    if (ferror(f)) die("[vk] cannot read the shader table");
    qsort(g_sh, g_nsh, sizeof *g_sh, sh_cmp);   // looked up by key (Super Mario Galaxy creates over 3,000 modules at boot)
}
static void sh_load(void) {
    const char *d = getenv("DM_MSL_DIR"); char p[1024];
    if (!d) { LOG("[vk] [RED] DM_MSL_DIR not set: the Vulkan shader library cannot be found"); return; }
    snprintf(p, sizeof p, "%s/vk/vk_shaders.tsv", d);
    FILE *f = fopen(p, "r");
    if (!f) { LOG("[vk] [RED] cannot open %s (run dm/gfx/tools/vk_shaders.py first)", p); return; }
    sh_read_table(f); fclose(f);
    snprintf(p, sizeof p, "%s/vk/vk_shaders.metallib", d);
    NSError *err = nil;
    g_lib = [g_dev newLibraryWithURL:[NSURL fileURLWithPath:@(p)] error:&err];
    if (!g_lib) LOG("[vk] [RED] shader library failed to load %s: %s", p, err.localizedDescription.UTF8String);
}
static const shinfo *sh_find(const char *key) { shinfo k; memcpy(k.key, key, 16); return g_nsh ? bsearch(&k, g_sh, g_nsh, sizeof *g_sh, sh_cmp) : NULL; }

static id<MTLCounterSet> g_ts_set;
static id<MTLBuffer> g_ts_scratch;
static id<MTLEvent> g_ts_ev;
static uint64_t g_ts_ev_val;
static int g_ts_ok;   // 1 when classic Metal stage-boundary timestamp counter sampling is available

static void dev_init_once(void) {
    @autoreleasepool {
        g_dev = (__bridge id<MTLDevice>)mtl_device_classic();
        g_rw_tex_tier = g_dev.readWriteTextureSupport;
        g_ab_tier = g_dev.argumentBuffersSupport;
        g_ab_sampler_limit = g_dev.maxArgumentBufferSamplerCount;
        g_q = [g_dev newCommandQueueWithMaxCommandBufferCount:64]; g_q.label = @"vk";
        g_ev = [g_dev newSharedEvent];
        g_dss_off = [g_dev newDepthStencilStateWithDescriptor:[MTLDepthStencilDescriptor new]];
        if ([g_dev supportsCounterSampling:MTLCounterSamplingPointAtStageBoundary]) {
            for (id<MTLCounterSet> cs in g_dev.counterSets) {
                if ([cs.name isEqualToString:MTLCommonCounterSetTimestamp]) { g_ts_set = cs; break; }
            }
        }
        if (g_ts_set) {
            g_ts_scratch = [g_dev newBufferWithLength:4 options:MTLResourceStorageModePrivate];
            g_ts_ev = [g_dev newEvent];
            g_ts_ok = g_ts_scratch != nil && g_ts_ev != nil;
        }
        sh_load();
        VLOG("Metal device %s; %d shader table entries", g_dev.name.UTF8String, g_nsh);
    }
}
static void dev_init(void) { static pthread_once_t once = PTHREAD_ONCE_INIT; pthread_once(&once, dev_init_once); }
enum { MAX_VIEWPORTS = 16 };
static uint32_t max_viewports(void) {
    dev_init();
    return [g_dev supportsFamily:MTLGPUFamilyApple5] ? MAX_VIEWPORTS : 1;   // the host runs on Apple Silicon
}

// ---------- Objects ----------
// Dispatchable handles: their first word is where a loader keeps its dispatch table
struct VkInstance_T { void *loader; };
struct VkPhysicalDevice_T { void *loader; };
struct VkDevice_T { void *loader; };
struct VkQueue_T { void *loader; };
static struct VkInstance_T g_inst; static struct VkPhysicalDevice_T g_pdev; static struct VkDevice_T g_device; static struct VkQueue_T g_queue;

struct VkSurfaceKHR_T { void *win; };
struct VkDeviceMemory_T { VkDeviceSize size; uint32_t type; __strong id<MTLBuffer> buf; _Atomic(void *) raw; };
struct VkBuffer_T { VkDeviceSize size; VkBufferUsageFlags usage; VkDeviceMemory mem; VkDeviceSize off; };
struct VkBufferView_T { VkBuffer buf; const fmt_t *f; VkDeviceSize off, range; __strong id<MTLTexture> tex; };
struct VkImage_T { __strong id<MTLTexture> tex; const fmt_t *f; VkFormat fmt; VkImageType type; uint32_t w, h, d, mips, layers, samples; VkDeviceSize size; uint64_t serial;
                  VkImageUsageFlags usage; uint32_t pitch;   // pitch: row pitch of a linear image (its texture is made over the bound memory), 0 otherwise
                  __strong id<MTLBuffer> cbuf; VkDeviceSize coff; uint8_t *shadow; uint8_t conv_synced;   // a linear image of a converted format (fmt_t.conv): its memory's buffer (a reference of its own: Vulkan lets the memory be freed before the image is destroyed), last unpacked bytes, and whether the first upload completed
                  int swap; };   // one of a swap chain's images: the swap chain owns it
struct VkImageView_T { __strong id<MTLTexture> tex; VkImage img; VkFormat fmt; };
struct VkSampler_T { __strong id<MTLSamplerState> s; __strong VkSamplerMetal *ref; };
typedef struct {
    shinfo info;
    __strong id<MTLLibrary> lib;        // compiled Metal library for this entry
    __strong id<MTLLibrary> dual_lib;   // lazily compiled dual-source variant library
    char *msl_dual;                     // dual-source MSL source (NULL if not applicable)
    int tried_dual;
} rt_sh_entry;
typedef struct vk_rt_mod {
    char key[17];
    int nentries;
    rt_sh_entry *entries;
    struct vk_rt_mod *next;
} vk_rt_mod;
static pthread_mutex_t g_rt_mu = PTHREAD_MUTEX_INITIALIZER;
static vk_rt_mod *g_rt_head;

static MTLCompileOptions *rt_compile_options(void) {
    MTLCompileOptions *opts = [MTLCompileOptions new];
    opts.languageVersion = MTLLanguageVersion2_3;
    opts.preserveInvariance = YES;
    if (@available(macOS 15.0, iOS 18.0, *)) opts.mathMode = MTLMathModeRelaxed;
    else {
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
        opts.fastMathEnabled = NO;
#pragma clang diagnostic pop
    }
    return opts;
}
static vk_rt_mod *rt_mod_find_locked(const char *key) {
    for (vk_rt_mod *r = g_rt_head; r; r = r->next) if (!memcmp(r->key, key, 16)) return r;
    return NULL;
}
static void rt_mod_free(vk_rt_mod *r) {
    if (!r) return;
    for (int i = 0; i < r->nentries; i++) {
        r->entries[i].lib = nil;
        r->entries[i].dual_lib = nil;
        free(r->entries[i].info.res);
        free(r->entries[i].msl_dual);
    }
    free(r->entries);
    free(r);
}
static rt_sh_entry *rt_entry_of(vk_rt_mod *rt, const shinfo *s) {
    if (!rt || !s) return NULL;
    for (int i = 0; i < rt->nentries; i++) if (&rt->entries[i].info == s) return &rt->entries[i];
    return NULL;
}
static vk_rt_mod *rt_shader_get(const char *key, const void *code, size_t code_size, char errbuf[256]) {
    pthread_mutex_lock(&g_rt_mu);
    vk_rt_mod *hit = rt_mod_find_locked(key);
    pthread_mutex_unlock(&g_rt_mu);
    if (hit) return hit;

    vk_spirv_result res;
    if (!vk_spirv_translate(code, code_size, key, &res)) {
        strlcpy(errbuf, res.error[0] ? res.error : "runtime SPIR-V translator unavailable", 256);
        return NULL;
    }

    vk_rt_mod *mod = calloc(1, sizeof *mod);
    if (!mod) { vk_spirv_free(&res); strlcpy(errbuf, "out of memory", 256); return NULL; }
    memcpy(mod->key, key, 17);
    mod->entries = calloc((size_t)res.count, sizeof *mod->entries);
    if (!mod->entries) { vk_spirv_free(&res); free(mod); strlcpy(errbuf, "out of memory", 256); return NULL; }

    @autoreleasepool {
        MTLCompileOptions *opts = rt_compile_options();
        for (int i = 0; i < res.count; i++) {
            const vk_spirv_entry *src = &res.entries[i];
            NSError *err = nil;
            NSString *msl_src = [NSString stringWithUTF8String:src->msl];
            id<MTLLibrary> lib = msl_src ? [g_dev newLibraryWithSource:msl_src options:opts error:&err] : nil;
            if (!lib) {
                strlcpy(errbuf, err ? err.localizedDescription.UTF8String : "Metal compile failed", 256);
                vk_spirv_free(&res);
                rt_mod_free(mod);
                return NULL;
            }
            rt_sh_entry *dst = &mod->entries[mod->nentries++];
            memcpy(dst->info.key, key, 17);
            strlcpy(dst->info.entry, src->entry_key, sizeof dst->info.entry);
            strlcpy(dst->info.metal, src->metal_key, sizeof dst->info.metal);
            dst->info.frag = src->stage == 1;
            dst->info.comp = src->stage == 2;
            memcpy(dst->info.wg, src->wg, sizeof dst->info.wg);
            dst->info.nres = src->nres;
            if (src->nres > 0) {
                dst->info.res = calloc((size_t)src->nres, sizeof *dst->info.res);
                if (!dst->info.res) { vk_spirv_free(&res); rt_mod_free(mod); strlcpy(errbuf, "out of memory", 256); return NULL; }
                for (int j = 0; j < src->nres; j++) {
                    dst->info.res[j] = (shres){src->res[j].kind, src->res[j].set, src->res[j].slot,
                                               src->res[j].count, src->res[j].binding, src->res[j].arg_id};
                }
            }
            dst->lib = lib;
            if (src->msl_dual) dst->msl_dual = strdup(src->msl_dual);
        }
    }
    vk_spirv_free(&res);

    pthread_mutex_lock(&g_rt_mu);
    hit = rt_mod_find_locked(key);
    if (hit) {
        pthread_mutex_unlock(&g_rt_mu);
        rt_mod_free(mod);
        return hit;
    }
    mod->next = g_rt_head;
    g_rt_head = mod;
    pthread_mutex_unlock(&g_rt_mu);
    VLOG("runtime shader %s (%zu bytes of SPIR-V, %d %s)", key, code_size, mod->nentries, mod->nentries == 1 ? "entry" : "entries");
    return mod;
}
static id<MTLFunction> rt_dual_function(vk_rt_mod *rt, const shinfo *s, id<MTLLibrary> *out_lib) {
    rt_sh_entry *e = rt_entry_of(rt, s);
    if (!e || !e->msl_dual) return nil;
    pthread_mutex_lock(&g_rt_mu);
    if (!e->tried_dual) {
        e->tried_dual = 1;
        @autoreleasepool {
            NSError *err = nil;
            NSString *dual_src = [NSString stringWithUTF8String:e->msl_dual];
            e->dual_lib = dual_src ? [g_dev newLibraryWithSource:dual_src options:rt_compile_options() error:&err] : nil;
            if (!e->dual_lib) LOG("[vk] [RED] runtime dual-source shader %s failed to compile: %s", rt->key, err ? err.localizedDescription.UTF8String : "unknown");
        }
    }
    id<MTLLibrary> dlib = e->dual_lib;
    pthread_mutex_unlock(&g_rt_mu);
    if (!dlib) return nil;
    if (out_lib) *out_lib = dlib;
    return [dlib newFunctionWithName:[NSString stringWithFormat:@"vk_%s_d", s->entry[0] ? s->metal : rt->key]];
}

struct VkShaderModule_T { const shinfo *si; vk_rt_mod *rt; __strong id<MTLFunction> fn, fn_d; char key[17]; int tried_d; };   // fn_d: the dual-source variant vk_<key>_d, looked up on first use
static const shinfo *shader_entry(VkShaderModule m, const VkPipelineShaderStageCreateInfo *stage) {
    const shinfo *s = m->si;
    if (!s || !s->entry[0]) return s;   // single-entry libraries, and in-memory test shaders
    if (!stage->pName) return NULL;
    uint8_t hash[CC_SHA256_DIGEST_LENGTH]; char key[17];
    CC_SHA256(stage->pName, (CC_LONG)strlen(stage->pName), hash);
    for (int i = 0; i < 8; i++) snprintf(key + 2 * i, 3, "%02x", hash[i]);
    if (m->rt) {
        for (int i = 0; i < m->rt->nentries; i++) {
            const shinfo *e = &m->rt->entries[i].info;
            VkShaderStageFlagBits kind = e->frag ? VK_SHADER_STAGE_FRAGMENT_BIT : e->comp ? VK_SHADER_STAGE_COMPUTE_BIT : VK_SHADER_STAGE_VERTEX_BIT;
            if (kind == stage->stage && !strcmp(e->entry, key)) return e;
        }
        LOG("[vk] [RED] shader %s has no entry %s for stage %#x", m->key, stage->pName, stage->stage);
        return NULL;
    }
    while (s > g_sh && !memcmp(s[-1].key, m->key, 16)) s--;
    for (; s < g_sh + g_nsh && !memcmp(s->key, m->key, 16); s++) {
        VkShaderStageFlagBits kind = s->frag ? VK_SHADER_STAGE_FRAGMENT_BIT : s->comp ? VK_SHADER_STAGE_COMPUTE_BIT :
            s->geom_vp || s->geom_in ? VK_SHADER_STAGE_GEOMETRY_BIT : s->tess_points ? VK_SHADER_STAGE_TESSELLATION_CONTROL_BIT :
            s->tess_domain ? VK_SHADER_STAGE_TESSELLATION_EVALUATION_BIT : VK_SHADER_STAGE_VERTEX_BIT;
        if (kind == stage->stage && !strcmp(s->entry, key)) return s;
    }
    LOG("[vk] [RED] shader %s has no entry %s for stage %#x", m->key, stage->pName, stage->stage);
    return NULL;
}
static const char *shader_metal_key(VkShaderModule m, const shinfo *s) {
    return s && s->entry[0] ? s->metal : m->key;
}
static id<MTLLibrary> shader_lib(VkShaderModule m, const shinfo *s) {
    if (m->rt) {
        rt_sh_entry *e = rt_entry_of(m->rt, s);
        return e ? e->lib : nil;
    }
    return g_lib;
}
static id<MTLFunction> shader_function(VkShaderModule m, const shinfo *s) {
    if (s && s->entry[0]) return [shader_lib(m, s) newFunctionWithName:[NSString stringWithFormat:@"vk_%s", s->metal]];
    return m->fn;
}
struct VkPipelineCache_T { int unused; };
// A result is valid once the Metal command buffer that wrote it has completed (g_done >= ticket).
// Timestamps use that command buffer's completion time in ns (timestampPeriod 1).
struct VkQueryPool_T { VkQueryType type; uint32_t n; _Atomic uint64_t *val, *ticket; };
struct VkSemaphore_T { int unused; };
#define FENCE_NONE UINT64_MAX
struct VkFence_T { _Atomic uint64_t val; };   // 0 = signalled; FENCE_NONE = unsignalled with nothing pending; otherwise signalled once g_done reaches it
struct VkEvent_T { _Atomic uint64_t val; };   // the same encoding: set by the host (0), reset (FENCE_NONE), or set once the submit that sets it (its value) has completed

#define MAXB 64
enum { MAX_PUSH_DESCRIPTORS = 32 };
typedef struct { uint32_t binding, count, base; VkDescriptorType type; VkShaderStageFlags stages; int dyn, imm; } lbind;   // base: first element in a set's array; dyn: first dynamic offset in the set (-1 if not dynamic)
// refs: the handle and each set allocated from it (dsl_put frees on the last): Vulkan lets sets, and pipelines made with it, outlive vkDestroyDescriptorSetLayout
struct VkDescriptorSetLayout_T { _Atomic int refs; uint32_t n, total, ndyn; VkDescriptorSetLayoutCreateFlags flags; uint64_t key; lbind b[MAXB]; int8_t idx[128]; __strong VkSamplerMetal **imm; };
// A descriptor holds the Metal objects it was written with (retained), as a hardware descriptor holds a copy of the object's handle: a set may still name a view, sampler
// or buffer the game has destroyed (the hardware reads it only when a draw samples it), and the replay binds every element of an array the shader takes. Descriptors
// used to point at this layer's view / sampler / buffer structs, and Super Mario Galaxy 2 crashed reading a freed view's texture from element 1 of its 8-texture array
// when the ship took off after its first galaxy (GitHub issue 68). buf / off: the buffer's memory and its offset there plus the descriptor's; tex: an image view's
// texture or a texel buffer's
typedef struct { __strong id<MTLBuffer> buf; VkDeviceSize off; __strong id<MTLTexture> tex; __strong VkSamplerMetal *smp; } desc_t;
struct VkDescriptorPool_T { struct VkDescriptorSet_T *sets; };
struct VkDescriptorSet_T { VkDescriptorSetLayout L; VkDescriptorPool pool; struct VkDescriptorSet_T *prev, *next; desc_t *d; uint64_t gen; };   // d: L->total descriptors (ARC objects: no flexible array)
static _Atomic uint64_t g_set_gen;   // a new value at allocation and after every write/copy: cached argument buffers become stale
struct VkDescriptorUpdateTemplate_T { uint32_t n; VkPipelineBindPoint bp; VkDescriptorUpdateTemplateEntry e[]; };
struct VkPipelineLayout_T { uint32_t nset, pc_size; VkDescriptorSetLayout set[8]; uint64_t compat[8]; };   // compat: keys for the successive prefixes of the layout

typedef struct { VkFormat fmt; VkAttachmentLoadOp load, sload; VkAttachmentStoreOp store, sstore; } ratt;
struct VkRenderPass_T { uint32_t natt, ncol; ratt att[16]; int col[8], res[8], depth; };
struct VkFramebuffer_T { uint32_t n, w, h, layers; VkImageView v[16]; };
// Each stage's argument buffer is encoded from one set; keep its resources alive and resident once per encoder.
typedef struct { uint8_t slot, set; __strong id<MTLArgumentEncoder> enc; VkDescriptorSet s; uint64_t gen, enc_id, buf_serial; __strong id<MTLBuffer> buf; NSUInteger buf_off; __strong NSArray *keep;
                 __unsafe_unretained id<MTLResource> *ro, *rw; uint32_t nro, nrw, ro_cap, rw_cap; } abuf_t;
// VK_EXT_extended_dynamic_state: all twelve dynamic states of the extension, applied directly on Metal without pipeline-state variants
enum {
    EDS_CULL     = 1u << 0,
    EDS_WIND     = 1u << 1,
    EDS_PRIM     = 1u << 2,
    EDS_VP_COUNT = 1u << 3,
    EDS_SC_COUNT = 1u << 4,
    EDS_STRIDE   = 1u << 5,
    EDS_DTEST    = 1u << 6,
    EDS_DWRITE   = 1u << 7,
    EDS_DCMP     = 1u << 8,
    EDS_DB_EN    = 1u << 9,
    EDS_STEST    = 1u << 10,
    EDS_SOP      = 1u << 11,
    EDS_DSS_MASK = EDS_DTEST | EDS_DWRITE | EDS_DCMP | EDS_STEST | EDS_SOP,
};
typedef struct {
    uint8_t dtest, dwrite, dcmp, stest;
    uint8_t f_fail, f_pass, f_dfail, f_cmp, f_rmask, f_wmask;
    uint8_t b_fail, b_pass, b_dfail, b_cmp, b_rmask, b_wmask;
} dss_key_t;
typedef struct { uint8_t used; dss_key_t k; __strong id<MTLDepthStencilState> dss; } dss_ent_t;
static dss_ent_t g_dss_cache[256];   // replay is serial under g_qmu
struct VkPipeline_T {
    __strong id<MTLRenderPipelineState> pso; __strong id<MTLDepthStencilState> dss;
    const shinfo *vs, *fs; uint32_t vb_mask; uint8_t vb_slot[14]; uint32_t vb_stride[14];
    __strong id<MTLComputePipelineState> cpso; const shinfo *cs; MTLSize wg;
    __strong id<MTLComputePipelineState> tess_vertex[3], tess_control;
    const shinfo *tc, *te, *gs; uint32_t input_points; uint8_t geom;
    uint32_t pc_size, nset; VkDescriptorSetLayout set[8]; uint64_t compat[8];   // copied from its pipeline layout, which may be destroyed first
    MTLPrimitiveType prim; MTLCullMode cull; int cull_both; MTLWinding wind; MTLTriangleFillMode fill; MTLDepthClipMode clip;
    int fan, restart;   // a triangle fan, drawn as a list (fan_arrays, fan_indexed), and its primitive restart
    int bias, dyn_bias, dyn_blend; float bias_c, bias_s, bias_cl; float blend[4]; uint32_t sref_f, sref_b;
    int db_ok, db_en, dyn_db, dbk; float db[2];   // depth bounds test (nvn_dbnd.h): format/rasterizer eligibility, pipeline enable, dynamic flag, and static resolved state
    int stores;   // whether a graphics shader of it can write a buffer or an image: 0 not looked up yet, 1 no, 2 yes (pipe_stores)
    char keys[64]; int told;   // its shaders' keys, for the report of draws skipped (told: reported)
    uint32_t nviewport, eds;
    MTLViewport vp0, *vp; VkRect2D sc0, *sc;   // static state, with heap storage only for multiple viewports
    abuf_t ab[ST_COUNT][2]; int nab[ST_COUNT];   // at most two argument buffers per stage
    // Dynamic depth/stencil state: reference is the encoder's; depth/stencil test, write, compare, ops and masks resolve a cached MTLDepthStencilState
    VkLogicOp logic;   // not implemented (0 = none: VK_LOGIC_OP_CLEAR is not met)
    int has_depth, has_stencil, dtest, dwrite; MTLCompareFunction dcmp;
    int dyn_sref, dyn_smask, stencil; VkStencilOpState sf, sb; __strong id<MTLDepthStencilState> dss_dyn;
};
static int ab_init(VkPipeline p, int st, id<MTLFunction> fn, const shinfo *si) {
    if (!fn || !si) return 1;
    for (int i = 0; i < si->nres; i++) {
        const shres *r = &si->res[i]; int k;
        if (!is_arg(r->kind)) continue;
        for (k = 0; k < p->nab[st] && p->ab[st][k].slot != r->slot; k++) {}
        if (k < p->nab[st]) continue;
        if (k == 2) { RED1("shader %s: more than 2 argument buffers", si->key); return 0; }
        abuf_t *a = &p->ab[st][k]; a->slot = r->slot; a->set = r->set; a->enc = [fn newArgumentEncoderWithBufferIndex:r->slot];
        if (!a->enc) { RED1("shader %s: no argument encoder for buffer %u", si->key, r->slot); return 0; }
        p->nab[st]++;
    }
    return 1;
}
static void ab_free(VkPipeline p) {
    for (int st = 0; st < ST_COUNT; st++)
        for (int k = 0; k < 2; k++) {
            abuf_t *a = &p->ab[st][k]; a->enc = nil; a->buf = nil; a->keep = nil;
            free(a->ro); free(a->rw); a->ro = a->rw = NULL; a->ro_cap = a->rw_cap = a->nro = a->nrw = 0; a->buf_off = 0; a->buf_serial = 0;
        }
}
static int argbuf_ok(const shinfo *si) {
    if (!si) return 1;
    for (int i = 0; i < si->nres; i++) if (is_arg(si->res[i].kind)) {
        if (g_ab_tier != MTLArgumentBuffersTier2) {
            RED1("shader %s: argument buffers require Metal Tier2 (device %s)", si->key,
                 g_ab_tier == MTLArgumentBuffersTier2 ? "Tier2" : "Tier1");
            return 0;
        }
        return 1;
    }
    return 1;
}
struct VkCommandPool_T { struct VkCommandBuffer_T *cbs; };
typedef struct push_set { struct push_set *next; struct VkDescriptorSet_T set; } push_set;
typedef struct { uint64_t compat; VkDescriptorSet pushed; } recorded_set;
struct VkCommandBuffer_T {
    void *loader; VkCommandPool pool; struct VkCommandBuffer_T *prev, *next; uint8_t *buf; size_t n, cap;
    push_set *pushes;
    recorded_set sets[2][8];
};
struct VkSwapchainKHR_T { uint32_t n, next; VkImage img[4]; uint64_t ticket[4]; uint8_t held[4]; pthread_mutex_t mu; pthread_cond_t cv; };

static void *zalloc(size_t n) { void *p = calloc(1, n); if (!p) die("[vk] out of memory %zu", n); return p; }

// ---------- Instance and physical device ----------
static VkResult fill_names(const char *const *names, uint32_t n, uint32_t *count, VkExtensionProperties *p) {
    if (!p) { *count = n; return VK_SUCCESS; }
    uint32_t k = umin(*count, n);
    for (uint32_t i = 0; i < k; i++) { memset(&p[i], 0, sizeof p[i]); strlcpy(p[i].extensionName, names[i], sizeof p[i].extensionName); p[i].specVersion = 1; }
    *count = k; return k < n ? VK_INCOMPLETE : VK_SUCCESS;
}
static const char *const g_inst_ext[] = {"VK_KHR_surface", "VK_NN_vi_surface", "VK_KHR_get_physical_device_properties2", "VK_KHR_get_surface_capabilities2"};
static const char *const g_dev_ext[] = {"VK_KHR_swapchain", "VK_KHR_descriptor_update_template", "VK_KHR_maintenance1", "VK_KHR_get_memory_requirements2",
                                        "VK_KHR_dedicated_allocation", "VK_KHR_bind_memory2", "VK_EXT_extended_dynamic_state", "VK_EXT_4444_formats",
                                        VK_KHR_IMAGE_FORMAT_LIST_EXTENSION_NAME, VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME};
static void join_names(char *out, size_t n, const char *const *names, uint32_t count) {
    out[0] = 0; size_t o = 0;
    for (uint32_t i = 0; i < count && o + 2 < n; i++) o += snprintf(out + o, n - o, "%s%s", i ? " " : "", names[i]);
    if (!count) strlcpy(out, "none", n);
}

static const char k_vi_swapchain_layer[] = "VK_LAYER_NN_vi_swapchain";

VK(vkEnumerateInstanceVersion, VkResult, uint32_t *v) { *v = VK_API_VERSION_1_1; return VK_SUCCESS; }
VK(vkEnumerateInstanceLayerProperties, VkResult, uint32_t *n, VkLayerProperties *p) {
    if (!p) { *n = 1; return VK_SUCCESS; }
    if (!*n) return VK_INCOMPLETE;
    memset(&p[0], 0, sizeof p[0]);
    strlcpy(p[0].layerName, k_vi_swapchain_layer, sizeof p[0].layerName);
    p[0].specVersion = VK_API_VERSION_1_1;
    p[0].implementationVersion = 1;
    strlcpy(p[0].description, "Nintendo VI swapchain layer", sizeof p[0].description);
    *n = 1;
    return VK_SUCCESS;
}
VK(vkEnumerateInstanceExtensionProperties, VkResult, const char *layer, uint32_t *n, VkExtensionProperties *p) {
    if (layer) {
        *n = 0;
        return !strcmp(layer, k_vi_swapchain_layer) ? VK_SUCCESS : VK_ERROR_LAYER_NOT_PRESENT;
    }
    return fill_names(g_inst_ext, sizeof g_inst_ext / sizeof *g_inst_ext, n, p);
}
VK(vkCreateInstance, VkResult, const VkInstanceCreateInfo *ci, const VkAllocationCallbacks *a, VkInstance *out) {
    (void)a; g_log = getenv("DM_VK_LOG") != NULL;
    const VkApplicationInfo *ai = ci->pApplicationInfo; char ext[512];
    join_names(ext, sizeof ext, ci->ppEnabledExtensionNames, ci->enabledExtensionCount);
    VLOG("CreateInstance: application %s, engine %s, API %u.%u; extensions %s; %u layers", ai && ai->pApplicationName ? ai->pApplicationName : "-",
         ai && ai->pEngineName ? ai->pEngineName : "-", ai ? VK_API_VERSION_MAJOR(ai->apiVersion) : 0, ai ? VK_API_VERSION_MINOR(ai->apiVersion) : 0, ext, ci->enabledLayerCount);
    *out = &g_inst; return VK_SUCCESS;
}
VK(vkDestroyInstance, void, VkInstance i, const VkAllocationCallbacks *a) { (void)i; (void)a; }
// VK_EXT_debug_report: a game that enabled it calls its functions without checking the lookup (Super Mario 3D All-Stars' Super Mario 64 called the null pointer).
// The layer reports nothing, so the callback object is a token that is never called
VK(vkCreateDebugReportCallbackEXT, VkResult, VkInstance i, const VkDebugReportCallbackCreateInfoEXT *ci, const VkAllocationCallbacks *a, VkDebugReportCallbackEXT *out) {
    (void)i; (void)ci; (void)a; static uint64_t next; *out = (VkDebugReportCallbackEXT)(uintptr_t)(0x1000 + ++next); return VK_SUCCESS;
}
VK(vkDestroyDebugReportCallbackEXT, void, VkInstance i, VkDebugReportCallbackEXT cb, const VkAllocationCallbacks *a) { (void)i; (void)cb; (void)a; }
VK(vkDebugReportMessageEXT, void, VkInstance i, VkDebugReportFlagsEXT f, VkDebugReportObjectTypeEXT t, uint64_t o, size_t loc, int32_t code, const char *layer, const char *msg) {
    (void)i; (void)f; (void)t; (void)o; (void)loc; (void)code; VLOG("debug report from the game: %s: %s", layer ? layer : "-", msg ? msg : "-");
}
VK(vkEnumeratePhysicalDevices, VkResult, VkInstance i, uint32_t *n, VkPhysicalDevice *p) {
    (void)i; if (!p) { *n = 1; return VK_SUCCESS; }
    if (!*n) return VK_INCOMPLETE;
    *n = 1; p[0] = &g_pdev; return VK_SUCCESS;
}
// Properties and limits: a Tegra X1 under NVIDIA's Switch driver, except where Metal is stricter
static void pdev_props(VkPhysicalDeviceProperties *p) {
    memset(p, 0, sizeof *p);
    p->apiVersion = VK_API_VERSION_1_1; p->driverVersion = VK_MAKE_API_VERSION(0, 1, 0, 0); p->vendorID = 0x10de; p->deviceID = 0x92ba;
    p->deviceType = VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU; strlcpy(p->deviceName, "NVIDIA Tegra X1 (nvgpu)", sizeof p->deviceName);
    VkPhysicalDeviceLimits *l = &p->limits;
    l->maxImageDimension1D = l->maxImageDimension2D = l->maxImageDimensionCube = 16384; l->maxImageDimension3D = 2048; l->maxImageArrayLayers = 2048;
    l->maxTexelBufferElements = 1u << 27; l->maxUniformBufferRange = 65536; l->maxStorageBufferRange = 1u << 30; l->maxPushConstantsSize = 256;
    l->maxMemoryAllocationCount = 4096; l->maxSamplerAllocationCount = 4000; l->bufferImageGranularity = 1024; l->maxBoundDescriptorSets = 8;
    l->maxPerStageDescriptorSamplers = 16; l->maxPerStageDescriptorUniformBuffers = 15; l->maxPerStageDescriptorStorageBuffers = 16;
    l->maxPerStageDescriptorSampledImages = 31; l->maxPerStageDescriptorStorageImages = 8; l->maxPerStageDescriptorInputAttachments = 8; l->maxPerStageResources = 128;
    l->maxDescriptorSetSamplers = 4000; l->maxDescriptorSetUniformBuffers = 90; l->maxDescriptorSetUniformBuffersDynamic = 15;
    l->maxDescriptorSetStorageBuffers = 96; l->maxDescriptorSetStorageBuffersDynamic = 16; l->maxDescriptorSetSampledImages = 4096;
    l->maxDescriptorSetStorageImages = 4096; l->maxDescriptorSetInputAttachments = 8;
    l->maxVertexInputAttributes = 31; l->maxVertexInputBindings = 14; l->maxVertexInputAttributeOffset = 2047; l->maxVertexInputBindingStride = 2048; l->maxVertexOutputComponents = 128;
    l->maxFragmentInputComponents = 128; l->maxFragmentOutputAttachments = 8; l->maxFragmentDualSrcAttachments = 1; l->maxFragmentCombinedOutputResources = 16;
    l->maxComputeSharedMemorySize = 32768; l->maxComputeWorkGroupCount[0] = l->maxComputeWorkGroupCount[1] = l->maxComputeWorkGroupCount[2] = 65535;
    l->maxComputeWorkGroupInvocations = 1024; l->maxComputeWorkGroupSize[0] = l->maxComputeWorkGroupSize[1] = 1024; l->maxComputeWorkGroupSize[2] = 64;
    l->subPixelPrecisionBits = 8; l->subTexelPrecisionBits = 8; l->mipmapPrecisionBits = 8; l->maxDrawIndexedIndexValue = 0xffffffffu; l->maxDrawIndirectCount = 0xffffffffu;
    l->maxSamplerLodBias = 15; l->maxSamplerAnisotropy = 16; l->maxViewports = max_viewports(); l->maxViewportDimensions[0] = l->maxViewportDimensions[1] = 16384;
    l->viewportBoundsRange[0] = -32768; l->viewportBoundsRange[1] = 32767; l->viewportSubPixelBits = 8;
    l->minMemoryMapAlignment = 64; l->minTexelBufferOffsetAlignment = 256; l->minUniformBufferOffsetAlignment = 256; l->minStorageBufferOffsetAlignment = 256;
    l->minTexelOffset = -8; l->maxTexelOffset = 7; l->minTexelGatherOffset = -32; l->maxTexelGatherOffset = 31;
    l->minInterpolationOffset = -0.5f; l->maxInterpolationOffset = 0.4375f; l->subPixelInterpolationOffsetBits = 4;
    l->maxFramebufferWidth = l->maxFramebufferHeight = 16384; l->maxFramebufferLayers = 2048;
    l->framebufferColorSampleCounts = l->framebufferDepthSampleCounts = l->framebufferStencilSampleCounts = l->framebufferNoAttachmentsSampleCounts = 0x7;
    l->maxColorAttachments = 8; l->sampledImageColorSampleCounts = l->sampledImageIntegerSampleCounts = l->sampledImageDepthSampleCounts = l->sampledImageStencilSampleCounts = 0x7;
    l->storageImageSampleCounts = 1; l->maxSampleMaskWords = 1; l->timestampComputeAndGraphics = g_ts_ok ? 1 : 0; l->timestampPeriod = 1;
    l->maxClipDistances = 8; l->maxCullDistances = 0; l->maxCombinedClipAndCullDistances = 8; l->discreteQueuePriorities = 2;
    l->pointSizeRange[0] = 1; l->pointSizeRange[1] = 511; l->lineWidthRange[0] = l->lineWidthRange[1] = 1; l->pointSizeGranularity = 0.0625f; l->lineWidthGranularity = 0;
    l->strictLines = 1; l->standardSampleLocations = 1; l->optimalBufferCopyOffsetAlignment = 256; l->nonCoherentAtomSize = 64;
    // Metal blits accept texel-aligned pitches. REI pads staging rows to this optional hint but leaves bufferRowLength zero, which requests tight packing.
    l->optimalBufferCopyRowPitchAlignment = 1;
}
static void pdev_feats(VkPhysicalDeviceFeatures *f) {
    memset(f, 0, sizeof *f);
    f->robustBufferAccess = f->fullDrawIndexUint32 = f->imageCubeArray = f->independentBlend = f->sampleRateShading = f->dualSrcBlend = 1;
    f->multiDrawIndirect = f->drawIndirectFirstInstance = f->depthClamp = f->depthBiasClamp = f->fillModeNonSolid = f->largePoints = f->samplerAnisotropy = 1;
    f->textureCompressionETC2 = f->textureCompressionBC = f->textureCompressionASTC_LDR = f->occlusionQueryPrecise = f->fragmentStoresAndAtomics = 1;
    f->shaderImageGatherExtended = f->shaderClipDistance = f->shaderResourceMinLod = 1;
    f->multiViewport = max_viewports() > 1;
}
static void pdev_mem(VkPhysicalDeviceMemoryProperties *m) {
    memset(m, 0, sizeof *m);
    const VkMemoryPropertyFlags dl = VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, hv = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
    m->memoryTypeCount = 3;
    m->memoryTypes[0] = (VkMemoryType){dl, 0}; m->memoryTypes[1] = (VkMemoryType){dl | hv, 0}; m->memoryTypes[2] = (VkMemoryType){dl | hv | VK_MEMORY_PROPERTY_HOST_CACHED_BIT, 0};
    m->memoryHeapCount = 1; m->memoryHeaps[0] = (VkMemoryHeap){3ull << 30, VK_MEMORY_HEAP_DEVICE_LOCAL_BIT};
}
static void dedicated_req(void *pn) {
    for (VkBaseOutStructure *s = pn; s; s = s->pNext)
        if (s->sType == VK_STRUCTURE_TYPE_MEMORY_DEDICATED_REQUIREMENTS) { VkMemoryDedicatedRequirements *d = (void *)s; d->prefersDedicatedAllocation = d->requiresDedicatedAllocation = VK_FALSE; }
}
VK(vkGetPhysicalDeviceProperties, void, VkPhysicalDevice pd, VkPhysicalDeviceProperties *p) { (void)pd; pdev_props(p); }
VK(vkGetPhysicalDeviceProperties2, void, VkPhysicalDevice pd, VkPhysicalDeviceProperties2 *p) {
    (void)pd; pdev_props(&p->properties);
    for (VkBaseOutStructure *s = p->pNext; s; s = s->pNext)
        if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PUSH_DESCRIPTOR_PROPERTIES_KHR)
            ((VkPhysicalDevicePushDescriptorPropertiesKHR *)(void *)s)->maxPushDescriptors = MAX_PUSH_DESCRIPTORS;
}
VK(vkGetPhysicalDeviceFeatures, void, VkPhysicalDevice pd, VkPhysicalDeviceFeatures *f) { (void)pd; pdev_feats(f); }
static void pdev_feats_ext(void *pn) {
    for (VkBaseOutStructure *s = pn; s; s = s->pNext) {
        if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTENDED_DYNAMIC_STATE_FEATURES_EXT)
            ((VkPhysicalDeviceExtendedDynamicStateFeaturesEXT *)(void *)s)->extendedDynamicState = VK_TRUE;
        else if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_4444_FORMATS_FEATURES_EXT) {
            VkPhysicalDevice4444FormatsFeaturesEXT *x = (void *)s; x->formatA4R4G4B4 = x->formatA4B4G4R4 = VK_TRUE;
        } else if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SYNCHRONIZATION_2_FEATURES)
            ((VkPhysicalDeviceSynchronization2Features *)(void *)s)->synchronization2 = VK_TRUE;
        else if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DYNAMIC_RENDERING_FEATURES)
            ((VkPhysicalDeviceDynamicRenderingFeatures *)(void *)s)->dynamicRendering = VK_TRUE;
        else if (s->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES) {
            VkPhysicalDeviceVulkan13Features *x = (void *)s;
            x->synchronization2 = VK_TRUE; x->dynamicRendering = VK_TRUE;
        }
    }
}
VK(vkGetPhysicalDeviceFeatures2, void, VkPhysicalDevice pd, VkPhysicalDeviceFeatures2 *f) { (void)pd; pdev_feats(&f->features); pdev_feats_ext(f->pNext); }
VK(vkGetPhysicalDeviceMemoryProperties, void, VkPhysicalDevice pd, VkPhysicalDeviceMemoryProperties *m) { (void)pd; pdev_mem(m); }
VK(vkGetPhysicalDeviceMemoryProperties2, void, VkPhysicalDevice pd, VkPhysicalDeviceMemoryProperties2 *m) { (void)pd; pdev_mem(&m->memoryProperties); }
VK(vkGetPhysicalDeviceQueueFamilyProperties, void, VkPhysicalDevice pd, uint32_t *n, VkQueueFamilyProperties *p) {
    (void)pd; if (!p) { *n = 1; return; }
    if (!*n) return;
    dev_init();
    *n = 1; p[0] = (VkQueueFamilyProperties){VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT | VK_QUEUE_TRANSFER_BIT, 16, g_ts_ok ? 64u : 0u, {1, 1, 1}};   // every VkQueue is the same serial Metal queue
}
// Apple Metal's read-write texture format tiers: tier 1 supports R32 float/uint/sint, and tier 2 adds the formats below.
// https://developer.apple.com/documentation/metal/mtlreadwritetexturetier/tier1
// https://developer.apple.com/documentation/metal/mtlreadwritetexturetier/tier2
static int storage_image_supported(VkFormat f) {
    switch (f) {
        case VK_FORMAT_R32_SFLOAT: case VK_FORMAT_R32_UINT: case VK_FORMAT_R32_SINT:
            return g_rw_tex_tier == MTLReadWriteTextureTier1 || g_rw_tex_tier == MTLReadWriteTextureTier2;
        default: break;
    }
    if (g_rw_tex_tier != MTLReadWriteTextureTier2) return 0;
    switch (f) {
        case VK_FORMAT_R32G32B32A32_SFLOAT: case VK_FORMAT_R32G32B32A32_UINT: case VK_FORMAT_R32G32B32A32_SINT:
        case VK_FORMAT_R16G16B16A16_SFLOAT: case VK_FORMAT_R16G16B16A16_UINT: case VK_FORMAT_R16G16B16A16_SINT:
        case VK_FORMAT_R8G8B8A8_UNORM: case VK_FORMAT_R8G8B8A8_UINT: case VK_FORMAT_R8G8B8A8_SINT:
        case VK_FORMAT_R16_SFLOAT: case VK_FORMAT_R16_UINT: case VK_FORMAT_R16_SINT:
        case VK_FORMAT_R8_UNORM: case VK_FORMAT_R8_UINT: case VK_FORMAT_R8_SINT:
            return 1;
        default: return 0;
    }
}
VK(vkGetPhysicalDeviceFormatProperties, void, VkPhysicalDevice pd, VkFormat format, VkFormatProperties *p) {
    (void)pd; dev_init(); memset(p, 0, sizeof *p);
    const fmt_t *f = fmt_of(format); if (!f) return;
    if (f->vf != MTLVertexFormatInvalid) p->bufferFeatures |= VK_FORMAT_FEATURE_VERTEX_BUFFER_BIT;
    if (f->pf == MTLPixelFormatInvalid) return;
    VkFormatFeatureFlags t = VK_FORMAT_FEATURE_SAMPLED_IMAGE_BIT | VK_FORMAT_FEATURE_TRANSFER_SRC_BIT | VK_FORMAT_FEATURE_TRANSFER_DST_BIT | VK_FORMAT_FEATURE_BLIT_SRC_BIT;
    if (f->kind != K_INT && f->kind != K_STENCIL) t |= VK_FORMAT_FEATURE_SAMPLED_IMAGE_FILTER_LINEAR_BIT;
    if (storage_image_supported(format)) t |= VK_FORMAT_FEATURE_STORAGE_IMAGE_BIT;
    if (f->kind == K_COLOR || f->kind == K_INT) {
        t |= VK_FORMAT_FEATURE_COLOR_ATTACHMENT_BIT | VK_FORMAT_FEATURE_BLIT_DST_BIT;
        if (f->kind == K_COLOR) t |= VK_FORMAT_FEATURE_COLOR_ATTACHMENT_BLEND_BIT;
        if (!f->conv) p->bufferFeatures |= VK_FORMAT_FEATURE_UNIFORM_TEXEL_BUFFER_BIT;
    }
    if (f->kind == K_DEPTH || f->kind == K_DS || f->kind == K_STENCIL) t |= VK_FORMAT_FEATURE_DEPTH_STENCIL_ATTACHMENT_BIT;
    p->optimalTilingFeatures = t;
    p->linearTilingFeatures = f->kind == K_COLOR || f->kind == K_INT ? t : 0;
}
VK(vkGetPhysicalDeviceImageFormatProperties, VkResult, VkPhysicalDevice pd, VkFormat format, VkImageType type, VkImageTiling tiling, VkImageUsageFlags usage,
   VkImageCreateFlags flags, VkImageFormatProperties *p) {
    (void)pd; const fmt_t *f = fmt_of(format);
    if (!f || f->pf == MTLPixelFormatInvalid) return VK_ERROR_FORMAT_NOT_SUPPORTED;
    memset(p, 0, sizeof *p);
    p->maxExtent = type == VK_IMAGE_TYPE_3D ? (VkExtent3D){2048, 2048, 2048} : (VkExtent3D){16384, type == VK_IMAGE_TYPE_1D ? 1 : 16384, 1};
    p->maxMipLevels = 15; p->maxArrayLayers = type == VK_IMAGE_TYPE_3D ? 1 : 2048;
    p->sampleCounts = type == VK_IMAGE_TYPE_2D && tiling == VK_IMAGE_TILING_OPTIMAL && !(flags & VK_IMAGE_CREATE_CUBE_COMPATIBLE_BIT) &&
                      (usage & (VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT)) ? 0x7 : 1;
    p->maxResourceSize = 1ull << 32;
    return VK_SUCCESS;
}
// An image format list restricts the possible views. Mutable images already request Metal's pixel format view usage.
// A supported base format is insufficient when a format in the list cannot be represented by a texture view.
static int image_view_formats_supported(const void *next) {
    for (const VkBaseInStructure *s = next; s; s = s->pNext) if (s->sType == VK_STRUCTURE_TYPE_IMAGE_FORMAT_LIST_CREATE_INFO) {
        const VkImageFormatListCreateInfo *list = (const VkImageFormatListCreateInfo *)(const void *)s;
        for (uint32_t i = 0; i < list->viewFormatCount; i++) {
            const fmt_t *f = fmt_of(list->pViewFormats[i]);
            if (!f || f->pf == MTLPixelFormatInvalid) return 0;
        }
    }
    return 1;
}
VK(vkGetPhysicalDeviceImageFormatProperties2, VkResult, VkPhysicalDevice pd, const VkPhysicalDeviceImageFormatInfo2 *i, VkImageFormatProperties2 *p) {
    memset(&p->imageFormatProperties, 0, sizeof p->imageFormatProperties);
    if (!image_view_formats_supported(i->pNext)) return VK_ERROR_FORMAT_NOT_SUPPORTED;
    for (const VkBaseInStructure *x = i->pNext; x; x = x->pNext)
        if (x->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO && ((const VkPhysicalDeviceExternalImageFormatInfo *)x)->handleType)
            return VK_ERROR_FORMAT_NOT_SUPPORTED;
    for (VkBaseOutStructure *x = p->pNext; x; x = x->pNext)
        if (x->sType == VK_STRUCTURE_TYPE_EXTERNAL_IMAGE_FORMAT_PROPERTIES)
            ((VkExternalImageFormatProperties *)x)->externalMemoryProperties = (VkExternalMemoryProperties){0};
    return h_vkGetPhysicalDeviceImageFormatProperties(pd, i->format, i->type, i->tiling, i->usage, i->flags, &p->imageFormatProperties);
}
VK(vkGetImageSparseMemoryRequirements, void, VkDevice d, VkImage i, uint32_t *n, VkSparseImageMemoryRequirements *r) { (void)d; (void)i; (void)r; *n = 0; }

// ---------- Surface ----------
static VkExtent2D surf_ext(void) {
    // Match Switch 2 VI: 1080p handheld, the selected TV tier when docked.
    // A smaller Vulkan surface clips content drawn in the VI coordinates.
    int w, h;
    if (dm_sdk_ounce() && dm_vi_docked_res(&w, &h)) return (VkExtent2D){w, h};
    return (dm_opmode() || dm_sdk_ounce()) ? (VkExtent2D){1920, 1080} : (VkExtent2D){1280, 720};
}
VK(vkCreateViSurfaceNN, VkResult, VkInstance i, const VkViSurfaceCreateInfoNN *ci, const VkAllocationCallbacks *a, VkSurfaceKHR *out) {
    (void)i; (void)a; VkSurfaceKHR s = zalloc(sizeof *s); s->win = ci->window; *out = s;
    VLOG("CreateViSurfaceNN window %p", ci->window); return VK_SUCCESS;
}
VK(vkDestroySurfaceKHR, void, VkInstance i, VkSurfaceKHR s, const VkAllocationCallbacks *a) { (void)i; (void)a; free(s); }
VK(vkGetPhysicalDeviceSurfaceSupportKHR, VkResult, VkPhysicalDevice pd, uint32_t fam, VkSurfaceKHR s, VkBool32 *ok) { (void)pd; (void)s; *ok = fam == 0; return VK_SUCCESS; }
VK(vkGetPhysicalDeviceSurfaceCapabilitiesKHR, VkResult, VkPhysicalDevice pd, VkSurfaceKHR s, VkSurfaceCapabilitiesKHR *c) {
    (void)pd; (void)s; memset(c, 0, sizeof *c);
    c->minImageCount = 2; c->maxImageCount = 4; c->currentExtent = surf_ext(); c->minImageExtent = (VkExtent2D){1, 1}; c->maxImageExtent = (VkExtent2D){umax(1920, c->currentExtent.width), umax(1080, c->currentExtent.height)};
    // INHERIT as well: Super Mario Galaxy creates its swapchain with preTransform INHERIT and asserts when the surface does not list it (transforms are ignored here)
    c->maxImageArrayLayers = 1; c->currentTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR; c->supportedCompositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR;
    c->supportedTransforms = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR | VK_SURFACE_TRANSFORM_INHERIT_BIT_KHR;
    c->supportedUsageFlags = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_SAMPLED_BIT;
    return VK_SUCCESS;
}
VK(vkGetPhysicalDeviceSurfaceCapabilities2KHR, VkResult, VkPhysicalDevice pd, const VkPhysicalDeviceSurfaceInfo2KHR *s, VkSurfaceCapabilities2KHR *c) {
    return h_vkGetPhysicalDeviceSurfaceCapabilitiesKHR(pd, s->surface, &c->surfaceCapabilities);
}
static const VkSurfaceFormatKHR surface_formats[] = {
    {VK_FORMAT_B8G8R8A8_UNORM, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR}, {VK_FORMAT_R8G8B8A8_UNORM, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR},
    {VK_FORMAT_B8G8R8A8_SRGB, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR}, {VK_FORMAT_R8G8B8A8_SRGB, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR}
};
VK(vkGetPhysicalDeviceSurfaceFormatsKHR, VkResult, VkPhysicalDevice pd, VkSurfaceKHR s, uint32_t *n, VkSurfaceFormatKHR *f) {
    (void)pd; (void)s;
    const uint32_t k = sizeof surface_formats / sizeof *surface_formats;
    if (!f) { *n = k; return VK_SUCCESS; }
    uint32_t m = umin(*n, k); memcpy(f, surface_formats, m * sizeof *f); *n = m; return m < k ? VK_INCOMPLETE : VK_SUCCESS;
}
VK(vkGetPhysicalDeviceSurfaceFormats2KHR, VkResult, VkPhysicalDevice pd, const VkPhysicalDeviceSurfaceInfo2KHR *s, uint32_t *n, VkSurfaceFormat2KHR *f) {
    VkSurfaceFormatKHR formats[sizeof surface_formats / sizeof *surface_formats];
    VkResult result = h_vkGetPhysicalDeviceSurfaceFormatsKHR(pd, s->surface, n, f ? formats : NULL);
    if (f) for (uint32_t i = 0; i < *n; i++) f[i].surfaceFormat = formats[i];
    return result;
}
static const VkPresentModeKHR surface_present_modes[] = {
    VK_PRESENT_MODE_FIFO_KHR,
    VK_PRESENT_MODE_MAILBOX_KHR,
};
VK(vkGetPhysicalDeviceSurfacePresentModesKHR, VkResult, VkPhysicalDevice pd, VkSurfaceKHR s, uint32_t *n, VkPresentModeKHR *m) {
    (void)pd; (void)s;
    const uint32_t k = sizeof surface_present_modes / sizeof *surface_present_modes;
    if (!m) { *n = k; return VK_SUCCESS; }
    uint32_t c = umin(*n, k); memcpy(m, surface_present_modes, c * sizeof *m); *n = c; return c < k ? VK_INCOMPLETE : VK_SUCCESS;
}

// ---------- Device and queue ----------
VK(vkEnumerateDeviceLayerProperties, VkResult, VkPhysicalDevice pd, uint32_t *n, VkLayerProperties *p) { (void)pd; (void)p; *n = 0; return VK_SUCCESS; }
VK(vkEnumerateDeviceExtensionProperties, VkResult, VkPhysicalDevice pd, const char *layer, uint32_t *n, VkExtensionProperties *p) {
    (void)pd;
    if (layer) {
        *n = 0;
        return !strcmp(layer, k_vi_swapchain_layer) ? VK_SUCCESS : VK_ERROR_LAYER_NOT_PRESENT;
    }
    VkResult r = fill_names(g_dev_ext, sizeof g_dev_ext / sizeof *g_dev_ext, n, p);
    if (p && *n == sizeof g_dev_ext / sizeof *g_dev_ext) p[*n - 1].specVersion = VK_KHR_PUSH_DESCRIPTOR_SPEC_VERSION;
    return r;
}
VKB(vkCreateDevice, VkResult, VkPhysicalDevice pd, const VkDeviceCreateInfo *ci, const VkAllocationCallbacks *a, VkDevice *out) {
    (void)pd; (void)a; dev_init();
    char ext[512]; join_names(ext, sizeof ext, ci->ppEnabledExtensionNames, ci->enabledExtensionCount);
    uint32_t nq = 0; for (uint32_t i = 0; i < ci->queueCreateInfoCount; i++) nq += ci->pQueueCreateInfos[i].queueCount;
    VLOG("CreateDevice: %u queues; extensions %s", nq, ext);
    *out = &g_device; return VK_SUCCESS;
}
VK(vkDestroyDevice, void, VkDevice d, const VkAllocationCallbacks *a) { (void)d; (void)a; }
VK(vkGetDeviceQueue, void, VkDevice d, uint32_t fam, uint32_t idx, VkQueue *q) { (void)d; (void)fam; (void)idx; *q = &g_queue; }

VK(vkGetDeviceQueue2, void, VkDevice d, const VkDeviceQueueInfo2 *i, VkQueue *q) {
    if (i->flags) { *q = VK_NULL_HANDLE; return; }   // no protected queues
    h_vkGetDeviceQueue(d, i->queueFamilyIndex, i->queueIndex, q);
}

// ---------- Memory and buffers ----------
static id<MTLBuffer> mem_buf(VkDeviceMemory m) {
    void *r = atomic_load_explicit(&m->raw, memory_order_acquire);
    if (r) return (__bridge id<MTLBuffer>)r;
    pthread_mutex_lock(&g_mem_mu);
    if (!m->buf) {
        m->buf = [g_dev newBufferWithLength:m->size ? m->size : 16 options:MTLResourceStorageModeShared];
        if (!m->buf) LOG("[vk] [RED] cannot create an MTLBuffer of %llu bytes", (unsigned long long)m->size);
        else { atomic_store_explicit(&m->raw, (__bridge void *)m->buf, memory_order_release); g_mem_bytes += m->size; }
    }
    pthread_mutex_unlock(&g_mem_mu);
    return m->buf;
}
VK(vkAllocateMemory, VkResult, VkDevice d, const VkMemoryAllocateInfo *ai, const VkAllocationCallbacks *a, VkDeviceMemory *out) {
    (void)d; (void)a;
    if (ai->memoryTypeIndex >= 3) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    VkDeviceMemory m = zalloc(sizeof *m); m->size = ai->allocationSize; m->type = ai->memoryTypeIndex;
    OLOG("AllocateMemory %p %llu bytes type %u", (void *)m, (unsigned long long)m->size, m->type);
    *out = m; return VK_SUCCESS;
}
VKB(vkFreeMemory, void, VkDevice d, VkDeviceMemory m, const VkAllocationCallbacks *a) {
    (void)d; (void)a; if (!m) return;
    if (m->buf) g_mem_bytes -= m->size;
    m->buf = nil; free(m);
}
VKB(vkMapMemory, VkResult, VkDevice d, VkDeviceMemory m, VkDeviceSize off, VkDeviceSize size, VkMemoryMapFlags fl, void **pp) {
    (void)d; (void)size; (void)fl;
    if (m->type == 0) RED1("mapped invisible memory (type 0)");
    // @autoreleasepool: MTLBuffer.contents is NS_RETURNS_INNER_POINTER, so ARC emits objc_retainAutorelease(b);
    // guest pthreads have no enclosing pool, so transient per-frame allocations (e.g. bgfx) would leak until thread exit.
    @autoreleasepool {
        id<MTLBuffer> b = mem_buf(m); if (!b) return VK_ERROR_MEMORY_MAP_FAILED;
        *pp = (uint8_t *)b.contents + off;
    }
    return VK_SUCCESS;
}
VK(vkUnmapMemory, void, VkDevice d, VkDeviceMemory m) { (void)d; (void)m; }
VK(vkFlushMappedMemoryRanges, VkResult, VkDevice d, uint32_t n, const VkMappedMemoryRange *r) { (void)d; (void)n; (void)r; return VK_SUCCESS; }   // shared storage is coherent
VK(vkInvalidateMappedMemoryRanges, VkResult, VkDevice d, uint32_t n, const VkMappedMemoryRange *r) { (void)d; (void)n; (void)r; return VK_SUCCESS; }

VK(vkCreateBuffer, VkResult, VkDevice d, const VkBufferCreateInfo *ci, const VkAllocationCallbacks *a, VkBuffer *out) {
    (void)d; (void)a; VkBuffer b = zalloc(sizeof *b); b->size = ci->size; b->usage = ci->usage; *out = b; return VK_SUCCESS;
}
VK(vkDestroyBuffer, void, VkDevice d, VkBuffer b, const VkAllocationCallbacks *a) { (void)d; (void)a; free(b); }
VK(vkGetBufferMemoryRequirements, void, VkDevice d, VkBuffer b, VkMemoryRequirements *r) {
    (void)d; r->alignment = 256; r->size = (b->size + 255) & ~255ull; r->memoryTypeBits = 7;   // 256: Metal's constant-buffer offset alignment on the Mac
}
VK(vkGetBufferMemoryRequirements2, void, VkDevice d, const VkBufferMemoryRequirementsInfo2 *i, VkMemoryRequirements2 *r) {
    h_vkGetBufferMemoryRequirements(d, i->buffer, &r->memoryRequirements); dedicated_req(r->pNext);
}
VKB(vkBindBufferMemory, VkResult, VkDevice d, VkBuffer b, VkDeviceMemory m, VkDeviceSize off) {
    (void)d; b->mem = m; b->off = off; return mem_buf(m) ? VK_SUCCESS : VK_ERROR_OUT_OF_DEVICE_MEMORY;
}
VKB(vkBindBufferMemory2, VkResult, VkDevice d, uint32_t n, const VkBindBufferMemoryInfo *bi) {
    for (uint32_t i = 0; i < n; i++) { VkResult r = h_vkBindBufferMemory(d, bi[i].buffer, bi[i].memory, bi[i].memoryOffset); if (r) return r; }
    return VK_SUCCESS;
}
VK(vkCreateBufferView, VkResult, VkDevice d, const VkBufferViewCreateInfo *ci, const VkAllocationCallbacks *a, VkBufferView *out) {
    (void)d; (void)a; VkBufferView v = zalloc(sizeof *v); v->buf = ci->buffer; v->f = fmt_of(ci->format); v->off = ci->offset; v->range = ci->range;
    if (!v->f || v->f->pf == MTLPixelFormatInvalid || v->f->conv) RED1("buffer view format %d not mapped", ci->format);
    *out = v; return VK_SUCCESS;
}
VK(vkDestroyBufferView, void, VkDevice d, VkBufferView v, const VkAllocationCallbacks *a) { (void)d; (void)a; if (v) { v->tex = nil; free(v); } }
static id<MTLTexture> bview_tex(VkBufferView v) {   // texel buffer as a linear texture over the buffer's storage, made at first use
    if (v->tex || !v->f || v->f->pf == MTLPixelFormatInvalid || v->f->conv || !v->buf->mem) return v->tex;
    VkDeviceSize range = v->range == VK_WHOLE_SIZE ? v->buf->size - v->off : v->range, n = range / v->f->bytes;
    MTLTextureDescriptor *td = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:v->f->pf width:n resourceOptions:MTLResourceStorageModeShared usage:MTLTextureUsageShaderRead];
    v->tex = [mem_buf(v->buf->mem) newTextureWithDescriptor:td offset:v->buf->off + v->off bytesPerRow:n * v->f->bytes];
    if (!v->tex) RED1("cannot create the texel buffer (offset %llu)", (unsigned long long)(v->buf->off + v->off));
    return v->tex;
}

// ---------- Images, views, samplers ----------
static VkDeviceSize img_bytes(const fmt_t *f, uint32_t w, uint32_t h, uint32_t d, uint32_t mips, uint32_t layers, uint32_t samples) {
    VkDeviceSize s = 0;
    for (uint32_t m = 0; m < mips; m++) {
        uint32_t mw = umax(1, w >> m), mh = umax(1, h >> m), md = umax(1, d >> m);
        s += (VkDeviceSize)((mw + f->bw - 1) / f->bw) * ((mh + f->bh - 1) / f->bh) * md * f->bytes;
    }
    return s * layers * samples;
}
// ---------- Converted formats (fmt_t.conv) ----------
static VkImage *g_conv; static size_t g_nconv, g_capconv; static pthread_mutex_t g_convmu = PTHREAD_MUTEX_INITIALIZER;
static void conv_add(VkImage im) {
    pthread_mutex_lock(&g_convmu);
    if (g_nconv == g_capconv) {
        size_t cap = g_capconv ? g_capconv * 2 : 256; VkImage *n = realloc(g_conv, cap * sizeof *n);
        if (!n) die("[vk] out of memory %zu", cap * sizeof *n);
        g_conv = n; g_capconv = cap;
    }
    g_conv[g_nconv++] = im; pthread_mutex_unlock(&g_convmu);
}
static void conv_remove(VkImage im) {
    pthread_mutex_lock(&g_convmu);
    for (size_t i = 0; i < g_nconv; i++) if (g_conv[i] == im) { g_conv[i] = g_conv[--g_nconv]; break; }
    pthread_mutex_unlock(&g_convmu);
}
static uint32_t x4(uint32_t v) { return v * 17; } static uint32_t x5(uint32_t v) { return (v << 3) | (v >> 2); } static uint32_t x6(uint32_t v) { return (v << 2) | (v >> 4); }
static uint32_t conv_ob(int conv) { return conv == CV_R4G4 ? 2 : 4; }   // expanded texture bytes per texel
static void conv_row(int conv, const uint8_t *r, uint8_t *o, uint32_t n) {
    uint32_t ob = conv_ob(conv);
    for (uint32_t x = 0; x < n; x++, o += ob) {
        if (conv == CV_R4G4) { o[0] = (uint8_t)x4(r[x] >> 4); o[1] = (uint8_t)x4(r[x] & 15); continue; }
        uint32_t v = r[2 * x] | (uint32_t)r[2 * x + 1] << 8;
        switch (conv) {
            case CV_B4G4R4A4: o[0] = (uint8_t)x4(v >> 4 & 15); o[1] = (uint8_t)x4(v >> 8 & 15); o[2] = (uint8_t)x4(v >> 12); o[3] = (uint8_t)x4(v & 15); break;
            case CV_A4R4G4B4: o[0] = (uint8_t)x4(v >> 8 & 15); o[1] = (uint8_t)x4(v >> 4 & 15); o[2] = (uint8_t)x4(v & 15); o[3] = (uint8_t)x4(v >> 12); break;
            case CV_A4B4G4R4: o[0] = (uint8_t)x4(v & 15); o[1] = (uint8_t)x4(v >> 4 & 15); o[2] = (uint8_t)x4(v >> 8 & 15); o[3] = (uint8_t)x4(v >> 12); break;
            case CV_B5G6R5: o[0] = (uint8_t)x5(v & 31); o[1] = (uint8_t)x6(v >> 5 & 63); o[2] = (uint8_t)x5(v >> 11); o[3] = 255; break;
            case CV_B5G5R5A1: o[0] = (uint8_t)x5(v >> 1 & 31); o[1] = (uint8_t)x5(v >> 6 & 31); o[2] = (uint8_t)x5(v >> 11); o[3] = v & 1 ? 255 : 0; break;
        }
    }
}
static void conv_unpack(VkImage im, const uint8_t *src, uint8_t *dst) {   // one row after another; dst rows are tightly packed
    uint32_t ob = conv_ob(im->f->conv);
    for (uint32_t y = 0; y < im->h; y++) conv_row(im->f->conv, src + (size_t)y * im->pitch, dst + (size_t)y * im->w * ob, im->w);
}
// Before a submit: every converted linear image whose memory changed since it was last unpacked is unpacked again (the textures are small: N64 textures)
static void conv_sync(void) {
    static uint8_t *tmp; static size_t tcap;
    pthread_mutex_lock(&g_convmu);
    for (size_t i = 0; i < g_nconv; i++) {
        VkImage im = g_conv[i]; id<MTLBuffer> b = im->cbuf; if (!b || !im->tex) continue;
        const uint8_t *src = (const uint8_t *)b.contents + im->coff;
        if (im->conv_synced && !memcmp(src, im->shadow, im->size)) continue;
        uint32_t ob = conv_ob(im->f->conv); size_t need = (size_t)im->w * im->h * ob;
        if (!need) continue;
        memcpy(im->shadow, src, im->size);
        if (need > tcap) { uint8_t *n = realloc(tmp, need); if (!n) die("[vk] out of memory %zu", need); tmp = n; tcap = need; }
        conv_unpack(im, im->shadow, tmp);
        [im->tex replaceRegion:MTLRegionMake2D(0, 0, im->w, im->h) mipmapLevel:0 withBytes:tmp bytesPerRow:(NSUInteger)im->w * ob];
        im->conv_synced = 1;
    }
    pthread_mutex_unlock(&g_convmu);
}
VKB(vkCreateImage, VkResult, VkDevice d, const VkImageCreateInfo *ci, const VkAllocationCallbacks *a, VkImage *out) {
    (void)d; (void)a; dev_init();
    if (!image_view_formats_supported(ci->pNext)) return VK_ERROR_FORMAT_NOT_SUPPORTED;
    const fmt_t *f = fmt_of(ci->format);
    if (!f || f->pf == MTLPixelFormatInvalid) { LOG("[vk] [RED] image format %d not mapped", ci->format); return VK_ERROR_FORMAT_NOT_SUPPORTED; }
    // Linear 2D images with one level and layer alias their memory, as on the Switch: the texture is made over the bound buffer at vkBindImageMemory, with rows at
    // Metal's linear-texture alignment (which vkGetImageSubresourceLayout reports). Super Mario Galaxy fills staging images from the CPU this way and samples a 4x4 one
    if (ci->tiling == VK_IMAGE_TILING_LINEAR && ci->imageType == VK_IMAGE_TYPE_2D && ci->mipLevels <= 1 && ci->arrayLayers <= 1 && ci->samples <= 1 && f->kind != K_BLOCK && !fmt_has_depth(f) && !fmt_has_stencil(f)) {
        NSUInteger al = [g_dev minimumLinearTextureAlignmentForPixelFormat:f->pf]; if (!al) al = 256;
        VkImage im = zalloc(sizeof *im);
        im->f = f; im->fmt = ci->format; im->type = ci->imageType; im->w = ci->extent.width; im->h = umax(1, ci->extent.height); im->d = im->mips = im->layers = im->samples = 1;
        im->usage = ci->usage; im->pitch = (uint32_t)(((NSUInteger)im->w * f->bytes + al - 1) / al * al); im->size = (VkDeviceSize)im->pitch * im->h;
        OLOG("CreateImage %p %ux%u format %d linear (pitch %u) usage %#x", (void *)im, im->w, im->h, ci->format, im->pitch, ci->usage);
        *out = im; return VK_SUCCESS;
    }
    // Optimal-tiled converted images keep the wider Metal texture (f->pf) while image memory requirements and subresource layouts follow f->bytes;
    // buffer <-> image copies unpack/pack on the GPU (conv_b2i / conv_i2b).
    if (ci->tiling == VK_IMAGE_TILING_LINEAR) RED1("linear image %ux%u format %d levels %u layers %u: content does not follow the bound memory", ci->extent.width, ci->extent.height, ci->format, ci->mipLevels, ci->arrayLayers);
    @autoreleasepool {
        uint32_t layers = umax(1, ci->arrayLayers), samples = umax(1, ci->samples);
        int cube = (ci->flags & VK_IMAGE_CREATE_CUBE_COMPATIBLE_BIT) && layers % 6 == 0;
        MTLTextureDescriptor *td = [MTLTextureDescriptor new];
        td.pixelFormat = f->pf; td.width = ci->extent.width; td.height = umax(1, ci->extent.height); td.depth = umax(1, ci->extent.depth);
        td.mipmapLevelCount = umax(1, ci->mipLevels); td.sampleCount = samples;
        // A 1D image is a one-row 2D (array) texture, as in the NVN layer and in MoltenVK: Metal's 1D texture is no render target, has one level and no depth format, all of which
        // Vulkan's 1D image allows (Hades draws into a 512x1 colour target), and vk_shaders.py translates 1D images as texture2d (spirv-cross --msl-texture-1d-as-2d)
        if (ci->imageType == VK_IMAGE_TYPE_3D) td.textureType = MTLTextureType3D;
        else if (samples > 1) td.textureType = layers > 1 ? MTLTextureType2DMultisampleArray : MTLTextureType2DMultisample;
        else if (cube) td.textureType = layers > 6 ? MTLTextureTypeCubeArray : MTLTextureTypeCube;
        else td.textureType = layers > 1 ? MTLTextureType2DArray : MTLTextureType2D;
        td.arrayLength = cube ? layers / 6 : layers;
        MTLTextureUsage u = MTLTextureUsageShaderRead;
        if (ci->usage & (VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT | VK_IMAGE_USAGE_INPUT_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT)) u |= MTLTextureUsageRenderTarget;   // a transfer destination may be cleared (C_CLEARI: a clearing pass)
        if (samples > 1 && (ci->usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT) && f->kind == K_COLOR) u |= MTLTextureUsageRenderTarget;
        if (ci->usage & VK_IMAGE_USAGE_STORAGE_BIT) u |= MTLTextureUsageShaderWrite;
        // A stencil-aspect view of a depth-stencil image is an X32_Stencil8 view, which Metal allows only with the format-view usage (Vulkan needs no mutable-format flag for it;
        // the API validation layer aborts without it). As in the NVN layer, it costs nothing measured on a depth-stencil texture
        if ((ci->flags & VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT) || f->pf == MTLPixelFormatDepth32Float_Stencil8) u |= MTLTextureUsagePixelFormatView;
        td.usage = u; td.storageMode = MTLStorageModePrivate;
        id<MTLTexture> t = [g_dev newTextureWithDescriptor:td];
        if (!t) { LOG("[vk] [RED] cannot create image %ux%ux%u format %d levels %u layers %u", ci->extent.width, ci->extent.height, ci->extent.depth, ci->format, ci->mipLevels, layers); return VK_ERROR_OUT_OF_DEVICE_MEMORY; }
        VkImage im = zalloc(sizeof *im);
        im->tex = t; im->f = f; im->fmt = ci->format; im->type = ci->imageType; im->w = (uint32_t)td.width; im->h = (uint32_t)td.height; im->d = (uint32_t)td.depth;
        im->usage = ci->usage;
        im->mips = (uint32_t)td.mipmapLevelCount; im->layers = layers; im->samples = samples; im->size = img_bytes(f, im->w, im->h, im->d, im->mips, layers, samples);
        OLOG("CreateImage %p %ux%ux%u format %d levels %u layers %u usage %#x", (void *)im, im->w, im->h, im->d, ci->format, im->mips, layers, ci->usage);
        *out = im;
    }
    return VK_SUCCESS;
}
// A swap chain's image is not the game's to destroy, but Super Mario 3D All-Stars' Super Mario 64 destroys the images vkGetSwapchainImagesKHR gave it as it tears down (main+0x9500) and keeps the
// swap chain, as the console's driver lets it: ignored, or the swap chain would go on using freed memory
VKB(vkDestroyImage, void, VkDevice d, VkImage im, const VkAllocationCallbacks *a) { (void)d; (void)a; if (im && im->swap) return; if (im) { if (im->shadow) conv_remove(im); im->tex = nil; im->cbuf = nil; free(im->shadow); free(im); } }
VK(vkGetImageMemoryRequirements, void, VkDevice d, VkImage im, VkMemoryRequirements *r) {
    (void)d; r->alignment = 4096; r->size = (im->size + 4095) & ~4095ull; r->memoryTypeBits = 7;
}
VK(vkGetImageMemoryRequirements2, void, VkDevice d, const VkImageMemoryRequirementsInfo2 *i, VkMemoryRequirements2 *r) {
    h_vkGetImageMemoryRequirements(d, i->image, &r->memoryRequirements); dedicated_req(r->pNext);
}
VK(vkGetImageSubresourceLayout, void, VkDevice d, VkImage im, const VkImageSubresource *sr, VkSubresourceLayout *l) {   // a linear image's own pitch; others tightly packed, mip levels then layers
    (void)d; const fmt_t *f = im->f; VkDeviceSize off = 0;
    if (im->pitch) { l->offset = 0; l->rowPitch = im->pitch; l->depthPitch = l->arrayPitch = l->size = im->size; return; }
    for (uint32_t m = 0; m < sr->mipLevel && m < im->mips; m++) off += img_bytes(f, umax(1, im->w >> m), umax(1, im->h >> m), umax(1, im->d >> m), 1, im->layers, im->samples);
    uint32_t w = umax(1, im->w >> sr->mipLevel), h = umax(1, im->h >> sr->mipLevel), dd = umax(1, im->d >> sr->mipLevel);
    l->rowPitch = (VkDeviceSize)((w + f->bw - 1) / f->bw) * f->bytes; l->depthPitch = l->rowPitch * ((h + f->bh - 1) / f->bh);
    l->arrayPitch = l->depthPitch * dd; l->size = l->arrayPitch; l->offset = off + l->arrayPitch * sr->arrayLayer;
}
VKB(vkBindImageMemory, VkResult, VkDevice d, VkImage im, VkDeviceMemory m, VkDeviceSize off) {   // other images keep their own storage
    (void)d; if (!im->pitch) return VK_SUCCESS;
    id<MTLBuffer> b = mem_buf(m); if (!b) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    if (im->f->conv) {   // a texture of its own, unpacked from the memory before each submit that follows a change (conv_sync)
        @autoreleasepool {
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:im->f->pf width:im->w height:im->h mipmapped:NO];
            td.storageMode = MTLStorageModeShared; td.usage = MTLTextureUsageShaderRead; im->tex = [g_dev newTextureWithDescriptor:td];
        }
        if (!im->tex) return VK_ERROR_OUT_OF_DEVICE_MEMORY;
        im->cbuf = b; im->coff = off; im->shadow = zalloc(im->size); im->conv_synced = 0;
        conv_add(im);
        return VK_SUCCESS;
    }
    @autoreleasepool {
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:im->f->pf width:im->w height:im->h mipmapped:NO];
        td.storageMode = MTLStorageModeShared; td.resourceOptions = MTLResourceStorageModeShared;
        td.usage = MTLTextureUsageShaderRead | (im->usage & VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT ? MTLTextureUsageRenderTarget : 0) | (im->usage & VK_IMAGE_USAGE_STORAGE_BIT ? MTLTextureUsageShaderWrite : 0);
        im->tex = [b newTextureWithDescriptor:td offset:off bytesPerRow:im->pitch];
    }
    if (!im->tex) { LOG("[vk] [RED] cannot create linear image %ux%u format %d (offset %llu pitch %u)", im->w, im->h, im->fmt, (unsigned long long)off, im->pitch); return VK_ERROR_OUT_OF_DEVICE_MEMORY; }
    return VK_SUCCESS;
}
VKB(vkBindImageMemory2, VkResult, VkDevice d, uint32_t n, const VkBindImageMemoryInfo *bi) {
    for (uint32_t i = 0; i < n; i++) { VkResult r = h_vkBindImageMemory(d, bi[i].image, bi[i].memory, bi[i].memoryOffset); if (r) return r; }
    return VK_SUCCESS;
}

static MTLTextureSwizzle swz(VkComponentSwizzle s, MTLTextureSwizzle own) {
    switch (s) {
        case VK_COMPONENT_SWIZZLE_ZERO: return MTLTextureSwizzleZero;
        case VK_COMPONENT_SWIZZLE_ONE: return MTLTextureSwizzleOne;
        case VK_COMPONENT_SWIZZLE_R: return MTLTextureSwizzleRed;
        case VK_COMPONENT_SWIZZLE_G: return MTLTextureSwizzleGreen;
        case VK_COMPONENT_SWIZZLE_B: return MTLTextureSwizzleBlue;
        case VK_COMPONENT_SWIZZLE_A: return MTLTextureSwizzleAlpha;
        default: return own;
    }
}
VKB(vkCreateImageView, VkResult, VkDevice d, const VkImageViewCreateInfo *ci, const VkAllocationCallbacks *a, VkImageView *out) {
    (void)d; (void)a;
    VkImage im = ci->image; const fmt_t *f = fmt_of(ci->format);
    MTLPixelFormat pf = f && f->pf != MTLPixelFormatInvalid ? f->pf : im->f->pf;
    const VkImageSubresourceRange *r = &ci->subresourceRange;
    if (r->aspectMask == VK_IMAGE_ASPECT_STENCIL_BIT && pf == MTLPixelFormatDepth32Float_Stencil8) pf = MTLPixelFormatX32_Stencil8;
    uint32_t lv = r->levelCount == VK_REMAINING_MIP_LEVELS ? im->mips - r->baseMipLevel : r->levelCount;
    uint32_t ly = r->layerCount == VK_REMAINING_ARRAY_LAYERS ? im->layers - r->baseArrayLayer : r->layerCount;
    MTLTextureType tt;
    switch (ci->viewType) {
        case VK_IMAGE_VIEW_TYPE_1D_ARRAY: tt = MTLTextureType2DArray; break;   // a 1D image is a one-row 2D texture (vkCreateImage); a 1D view takes the 2D default below
        case VK_IMAGE_VIEW_TYPE_3D: tt = MTLTextureType3D; break;
        case VK_IMAGE_VIEW_TYPE_CUBE: tt = MTLTextureTypeCube; break;
        case VK_IMAGE_VIEW_TYPE_CUBE_ARRAY: tt = MTLTextureTypeCubeArray; break;
        case VK_IMAGE_VIEW_TYPE_2D_ARRAY: tt = im->samples > 1 ? MTLTextureType2DMultisampleArray : MTLTextureType2DArray; break;
        default: tt = im->samples > 1 ? MTLTextureType2DMultisample : MTLTextureType2D; break;
    }
    int bc1rgb = im->fmt == VK_FORMAT_BC1_RGB_UNORM_BLOCK || im->fmt == VK_FORMAT_BC1_RGB_SRGB_BLOCK;   // Metal decodes BC1 with punch-through alpha; Vulkan's RGB variant has none
    MTLTextureSwizzleChannels sw = MTLTextureSwizzleChannelsMake(swz(ci->components.r, MTLTextureSwizzleRed), swz(ci->components.g, MTLTextureSwizzleGreen),
                                                                 swz(ci->components.b, MTLTextureSwizzleBlue), bc1rgb ? MTLTextureSwizzleOne : swz(ci->components.a, MTLTextureSwizzleAlpha));
    int ident = sw.red == MTLTextureSwizzleRed && sw.green == MTLTextureSwizzleGreen && sw.blue == MTLTextureSwizzleBlue && sw.alpha == MTLTextureSwizzleAlpha;
    VkImageView v = zalloc(sizeof *v); v->img = im; v->fmt = f && f->pf != MTLPixelFormatInvalid ? ci->format : im->fmt;
    if (pf == im->tex.pixelFormat && tt == im->tex.textureType && !r->baseMipLevel && lv == im->mips && !r->baseArrayLayer && ly == im->layers && ident) v->tex = im->tex;
    else @autoreleasepool {
        v->tex = [im->tex newTextureViewWithPixelFormat:pf textureType:tt levels:NSMakeRange(r->baseMipLevel, lv)
                                                  slices:NSMakeRange(tt == MTLTextureType3D ? 0 : r->baseArrayLayer, tt == MTLTextureType3D ? 1 : ly) swizzle:sw];
        if (!v->tex) LOG("[vk] [RED] cannot create image view: format %d → %lu type %lu levels %u+%u layers %u+%u", im->fmt, (unsigned long)pf, (unsigned long)tt, r->baseMipLevel, lv, r->baseArrayLayer, ly);
    }
    *out = v; return VK_SUCCESS;
}
VKB(vkDestroyImageView, void, VkDevice d, VkImageView v, const VkAllocationCallbacks *a) { (void)d; (void)a; if (v) { v->tex = nil; free(v); } }

static MTLSamplerAddressMode addr_mode(VkSamplerAddressMode m) {
    switch (m) {
        case VK_SAMPLER_ADDRESS_MODE_REPEAT: return MTLSamplerAddressModeRepeat;
        case VK_SAMPLER_ADDRESS_MODE_MIRRORED_REPEAT: return MTLSamplerAddressModeMirrorRepeat;
        case VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_BORDER: return MTLSamplerAddressModeClampToBorderColor;
        case VK_SAMPLER_ADDRESS_MODE_MIRROR_CLAMP_TO_EDGE: return MTLSamplerAddressModeMirrorClampToEdge;
        default: return MTLSamplerAddressModeClampToEdge;
    }
}
VKB(vkCreateSampler, VkResult, VkDevice d, const VkSamplerCreateInfo *ci, const VkAllocationCallbacks *a, VkSampler *out) {
    (void)d; (void)a; dev_init();
    @autoreleasepool {
        MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new];
        sd.minFilter = ci->minFilter == VK_FILTER_LINEAR ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
        sd.magFilter = ci->magFilter == VK_FILTER_LINEAR ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
        sd.mipFilter = ci->mipmapMode == VK_SAMPLER_MIPMAP_MODE_LINEAR ? MTLSamplerMipFilterLinear : MTLSamplerMipFilterNearest;
        sd.sAddressMode = addr_mode(ci->addressModeU); sd.tAddressMode = addr_mode(ci->addressModeV); sd.rAddressMode = addr_mode(ci->addressModeW);
        sd.maxAnisotropy = ci->anisotropyEnable ? (NSUInteger)fminf(fmaxf(ci->maxAnisotropy, 1), 16) : 1;
        if (ci->compareEnable) sd.compareFunction = (MTLCompareFunction)ci->compareOp;   // VkCompareOp and MTLCompareFunction share their values
        sd.borderColor = ci->borderColor >= VK_BORDER_COLOR_FLOAT_OPAQUE_WHITE ? MTLSamplerBorderColorOpaqueWhite :
                         ci->borderColor >= VK_BORDER_COLOR_FLOAT_OPAQUE_BLACK ? MTLSamplerBorderColorOpaqueBlack : MTLSamplerBorderColorTransparentBlack;
        sd.lodMinClamp = ci->minLod; sd.lodMaxClamp = ci->maxLod;
        sd.normalizedCoordinates = !ci->unnormalizedCoordinates;
        sd.lodBias = fminf(fmaxf(ci->mipLodBias, -15), 15);   // Metal 26's sampler bias; the device reports maxSamplerLodBias 15
        VkSampler s = zalloc(sizeof *s); s->ref = [VkSamplerMetal new]; s->ref.descriptor = [sd copy];
        s->s = [g_dev newSamplerStateWithDescriptor:sd]; s->ref.state = s->s;
        if (!s->s) LOG("[vk] [RED] cannot create the sampler");
        *out = s;
    }
    return VK_SUCCESS;
}
VKB(vkDestroySampler, void, VkDevice d, VkSampler s, const VkAllocationCallbacks *a) {
    (void)d; (void)a;
    if (s) { s->s = nil; s->ref = nil; free(s); }
}

// ---------- Descriptor sets ----------
static uint64_t layout_hash(uint64_t h, uint64_t word) {
    // Fold fixed-width fields and finish each word before using the key as a prefix for the next set.
    h ^= word + 0x9e3779b97f4a7c15ull + (h << 6) + (h >> 2);
    return h ? h : 1;   // zero means no layout has been bound
}
static int is_dyn(VkDescriptorType t) { return t == VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC || t == VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC; }
VK(vkCreateDescriptorSetLayout, VkResult, VkDevice d, const VkDescriptorSetLayoutCreateInfo *ci, const VkAllocationCallbacks *a, VkDescriptorSetLayout *out) {
    (void)d; (void)a;
    if (ci->bindingCount > MAXB) { LOG("[vk] [RED] descriptor set layout with %u bindings, over %d", ci->bindingCount, MAXB); return VK_ERROR_OUT_OF_HOST_MEMORY; }
    VkDescriptorSetLayout L = zalloc(sizeof *L); memset(L->idx, -1, sizeof L->idx); L->refs = 1; L->flags = ci->flags;
    const VkDescriptorSetLayoutBinding *src[MAXB];
    for (uint32_t i = 0; i < ci->bindingCount; i++) {   // sorted by binding number: the order dynamic offsets are consumed in
        uint32_t j = i; src[i] = &ci->pBindings[i];
        while (j && src[j - 1]->binding > src[j]->binding) { const VkDescriptorSetLayoutBinding *t = src[j]; src[j] = src[j - 1]; src[j - 1] = t; j--; }
    }
    int nimm = 0;
    for (uint32_t i = 0; i < ci->bindingCount; i++) {
        const VkDescriptorSetLayoutBinding *b = src[i]; lbind *o = &L->b[L->n];
        if (b->binding >= 128) { LOG("[vk] [RED] binding number %u over 127", b->binding); continue; }
        o->binding = b->binding; o->count = b->descriptorCount; o->type = b->descriptorType; o->stages = b->stageFlags; o->base = L->total; o->dyn = -1;
        if (is_dyn(b->descriptorType)) { o->dyn = (int)L->ndyn; L->ndyn += b->descriptorCount; }
        o->imm = b->pImmutableSamplers && (b->descriptorType == VK_DESCRIPTOR_TYPE_SAMPLER || b->descriptorType == VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER);
        nimm += o->imm;
        L->idx[b->binding] = (int8_t)L->n++; L->total += b->descriptorCount;
    }
    if ((L->flags & VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT_KHR) && (L->total > MAX_PUSH_DESCRIPTORS || L->ndyn)) {
        free(L); return VK_ERROR_FEATURE_NOT_PRESENT;
    }
    if (nimm) {
        L->imm = (__strong VkSamplerMetal **)zalloc(umax(1, L->total) * sizeof *L->imm);
        for (uint32_t i = 0, k = 0; i < ci->bindingCount; i++) {
            const VkDescriptorSetLayoutBinding *b = src[i]; if (b->binding >= 128) continue;
            if (L->b[k].imm) for (uint32_t j = 0; j < b->descriptorCount; j++)
                L->imm[L->b[k].base + j] = b->pImmutableSamplers[j] ? b->pImmutableSamplers[j]->ref : nil;
            k++;
        }
    }
    L->key = layout_hash(L->flags, L->n);
    for (uint32_t i = 0; i < L->n; i++) {
        const lbind *b = &L->b[i];
        L->key = layout_hash(L->key, b->binding);
        L->key = layout_hash(L->key, b->count);
        L->key = layout_hash(L->key, b->type);
        L->key = layout_hash(L->key, b->stages);
        L->key = layout_hash(L->key, b->imm);
        if (b->imm) for (uint32_t j = 0; j < b->count; j++)
            L->key = layout_hash(L->key, (uintptr_t)(__bridge void *)L->imm[b->base + j]);
    }
    if (L->ndyn > 16) LOG("[vk] [RED] %u dynamic offsets in one set, over 16", L->ndyn);
    *out = L; return VK_SUCCESS;
}
static void dsl_put(VkDescriptorSetLayout L) {
    if (!L || atomic_fetch_sub(&L->refs, 1) != 1) return;
    if (L->imm) for (uint32_t i = 0; i < L->total; i++) L->imm[i] = nil;
    free(L->imm); free(L);
}
VK(vkDestroyDescriptorSetLayout, void, VkDevice d, VkDescriptorSetLayout L, const VkAllocationCallbacks *a) { (void)d; (void)a; dsl_put(L); }   // sets allocated from it keep it (refs)
VK(vkCreateDescriptorPool, VkResult, VkDevice d, const VkDescriptorPoolCreateInfo *ci, const VkAllocationCallbacks *a, VkDescriptorPool *out) {
    (void)d; (void)ci; (void)a; *out = zalloc(sizeof **out); return VK_SUCCESS;
}
// The sets that exist: a set freed with its pool (reset or destroyed) may still be named to vkFreeDescriptorSets, against the Vulkan rules: Super Mario 3D All-Stars' Super Mario 64 does so
// as it tears down on the way back to the launcher, and freeing the set again read freed memory (a crash in set_free). The console's driver lets it pass, and a free of a set that is gone is ignored here
static pthread_mutex_t g_sets_mu = PTHREAD_MUTEX_INITIALIZER; static CFMutableSetRef g_sets;
static void set_live(VkDescriptorSet s, int on) {
    pthread_mutex_lock(&g_sets_mu);
    if (!g_sets) g_sets = CFSetCreateMutable(NULL, 0, NULL);
    if (on) CFSetAddValue(g_sets, s); else CFSetRemoveValue(g_sets, s);
    pthread_mutex_unlock(&g_sets_mu);
}
static int set_is_live(VkDescriptorSet s) { pthread_mutex_lock(&g_sets_mu); int r = g_sets && CFSetContainsValue(g_sets, s); pthread_mutex_unlock(&g_sets_mu); return r; }
static void set_release_contents(VkDescriptorSet s) {
    for (uint32_t k = 0; k < s->L->total; k++) s->d[k] = (desc_t){0};
    dsl_put(s->L); free(s->d);
}
static void set_free(VkDescriptorSet s) {
    VkDescriptorPool p = s->pool; set_live(s, 0);
    if (s->prev) s->prev->next = s->next; else p->sets = s->next;
    if (s->next) s->next->prev = s->prev;
    set_release_contents(s); free(s);
}
VK(vkResetDescriptorPool, VkResult, VkDevice d, VkDescriptorPool p, VkDescriptorPoolResetFlags f) { (void)d; (void)f; while (p->sets) set_free(p->sets); return VK_SUCCESS; }
VK(vkDestroyDescriptorPool, void, VkDevice d, VkDescriptorPool p, const VkAllocationCallbacks *a) { (void)a; if (p) { h_vkResetDescriptorPool(d, p, 0); free(p); } }
VK(vkAllocateDescriptorSets, VkResult, VkDevice d, const VkDescriptorSetAllocateInfo *ai, VkDescriptorSet *out) {
    (void)d;
    for (uint32_t i = 0; i < ai->descriptorSetCount; i++) {
        VkDescriptorSetLayout L = ai->pSetLayouts[i];
        VkDescriptorSet s = zalloc(sizeof *s); s->d = zalloc(umax(1, L->total) * sizeof(desc_t));
        atomic_fetch_add(&L->refs, 1); s->L = L; s->pool = ai->descriptorPool; s->next = s->pool->sets; if (s->next) s->next->prev = s; s->pool->sets = s; set_live(s, 1); s->gen = ++g_set_gen;
        if (L->imm) for (uint32_t k = 0; k < L->total; k++) s->d[k].smp = L->imm[k];
        out[i] = s;
    }
    return VK_SUCCESS;
}
VK(vkFreeDescriptorSets, VkResult, VkDevice d, VkDescriptorPool p, uint32_t n, const VkDescriptorSet *s) {
    (void)d; (void)p; for (uint32_t i = 0; i < n; i++) if (s[i] && set_is_live(s[i])) set_free(s[i]);
    return VK_SUCCESS;
}
// Element `elem` of `binding`; an index past the binding's count continues into the next bindings (Vulkan's consecutive-binding updates)
static desc_t *set_elem(VkDescriptorSet s, uint32_t binding, uint32_t elem, const lbind **lb) {
    const VkDescriptorSetLayout L = s->L; int i = binding < 128 ? L->idx[binding] : -1;
    if (i < 0) { RED1("write descriptor: binding %u not in the layout", binding); return NULL; }
    while (elem >= L->b[i].count) { elem -= L->b[i].count; if (++i >= (int)L->n) { RED1("write descriptor past the end of the layout (binding %u)", binding); return NULL; } }
    *lb = &L->b[i]; return &s->d[L->b[i].base + elem];
}
static void desc_write(desc_t *e, const lbind *lb, VkDescriptorType t, const VkDescriptorImageInfo *ii, const VkDescriptorBufferInfo *bi, const VkBufferView *bv, uint32_t i) {
    switch (t) {
        case VK_DESCRIPTOR_TYPE_SAMPLER: if (!lb->imm) e->smp = ii[i].sampler ? ii[i].sampler->ref : nil; break;
        case VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER: e->tex = ii[i].imageView ? ii[i].imageView->tex : nil; if (!lb->imm) e->smp = ii[i].sampler ? ii[i].sampler->ref : nil; break;
        case VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE: case VK_DESCRIPTOR_TYPE_STORAGE_IMAGE: case VK_DESCRIPTOR_TYPE_INPUT_ATTACHMENT: e->tex = ii[i].imageView ? ii[i].imageView->tex : nil; break;
        case VK_DESCRIPTOR_TYPE_UNIFORM_TEXEL_BUFFER: case VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER: e->tex = bv[i] ? bview_tex(bv[i]) : nil; break;
        case VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER: case VK_DESCRIPTOR_TYPE_STORAGE_BUFFER: case VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC: case VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC: {
            VkBuffer b = bi[i].buffer; e->buf = b && b->mem ? mem_buf(b->mem) : nil; e->off = b ? b->off + bi[i].offset : 0; break;   // bound before the descriptor is written
        }
        default: RED1("descriptor type %d not implemented", t); break;
    }
}
// A copy takes the source descriptor whole, but a destination binding with immutable samplers keeps its own sampler, as a write does: Vulkan's updates (copies too)
// change only the image of a combined image sampler there, and a sampler-only copy into one is not allowed. A source's immutable sampler is part of what it copies
static void desc_copy(desc_t *e, const lbind *lb, const desc_t *s) {
    VkSamplerMetal *keep = e->smp;
    *e = *s;
    if (lb->imm) e->smp = keep;
}
static void write_descriptors(VkDescriptorSet s, const VkWriteDescriptorSet *w) {
    for (uint32_t j = 0; j < w->descriptorCount; j++) {
        const lbind *lb; desc_t *e = set_elem(s, w->dstBinding, w->dstArrayElement + j, &lb); if (!e) break;
        if (lb->imm) e->smp = s->L->imm[e - s->d];
        desc_write(e, lb, w->descriptorType, w->pImageInfo, w->pBufferInfo, w->pTexelBufferView, j);
    }
}
VK(vkUpdateDescriptorSets, void, VkDevice d, uint32_t nw, const VkWriteDescriptorSet *w, uint32_t nc, const VkCopyDescriptorSet *c) {
    (void)d;
    for (uint32_t i = 0; i < nw; i++) write_descriptors(w[i].dstSet, &w[i]);
    for (uint32_t i = 0; i < nc; i++)
        for (uint32_t j = 0; j < c[i].descriptorCount; j++) {
            const lbind *la, *lb; desc_t *s = set_elem(c[i].srcSet, c[i].srcBinding, c[i].srcArrayElement + j, &la), *t = set_elem(c[i].dstSet, c[i].dstBinding, c[i].dstArrayElement + j, &lb);
            if (s && t) desc_copy(t, lb, s);
        }
    for (uint32_t i = 0; i < nw; i++) if (w[i].dstSet) w[i].dstSet->gen = ++g_set_gen;
    for (uint32_t i = 0; i < nc; i++) if (c[i].dstSet) c[i].dstSet->gen = ++g_set_gen;
}
VK(vkCreateDescriptorUpdateTemplate, VkResult, VkDevice d, const VkDescriptorUpdateTemplateCreateInfo *ci, const VkAllocationCallbacks *a, VkDescriptorUpdateTemplate *out) {
    (void)d; (void)a;
    VkDescriptorUpdateTemplate t = zalloc(sizeof *t + ci->descriptorUpdateEntryCount * sizeof(VkDescriptorUpdateTemplateEntry));
    t->n = ci->descriptorUpdateEntryCount;
    if (ci->templateType == VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS_KHR) t->bp = ci->pipelineBindPoint;
    memcpy(t->e, ci->pDescriptorUpdateEntries, t->n * sizeof *t->e);
    *out = t; return VK_SUCCESS;
}
VK(vkDestroyDescriptorUpdateTemplate, void, VkDevice d, VkDescriptorUpdateTemplate t, const VkAllocationCallbacks *a) { (void)d; (void)a; free(t); }
static void write_template(VkDescriptorSet s, VkDescriptorUpdateTemplate t, const void *data) {
    for (uint32_t i = 0; i < t->n; i++) {
        const VkDescriptorUpdateTemplateEntry *en = &t->e[i];
        for (uint32_t j = 0; j < en->descriptorCount; j++) {
            const uint8_t *p = (const uint8_t *)data + en->offset + j * en->stride;
            const lbind *lb; desc_t *e = set_elem(s, en->dstBinding, en->dstArrayElement + j, &lb); if (!e) break;
            if (lb->imm) e->smp = s->L->imm[e - s->d];
            desc_write(e, lb, en->descriptorType, (const VkDescriptorImageInfo *)p, (const VkDescriptorBufferInfo *)p, (const VkBufferView *)p, 0);
        }
    }
}
VK(vkUpdateDescriptorSetWithTemplate, void, VkDevice d, VkDescriptorSet s, VkDescriptorUpdateTemplate t, const void *data) {
    (void)d; write_template(s, t, data); s->gen = ++g_set_gen;
}
VK(vkCreatePipelineLayout, VkResult, VkDevice d, const VkPipelineLayoutCreateInfo *ci, const VkAllocationCallbacks *a, VkPipelineLayout *out) {
    (void)d; (void)a; VkPipelineLayout l = zalloc(sizeof *l);
    if (ci->setLayoutCount > 8) LOG("[vk] [RED] pipeline layout with %u sets, over 8", ci->setLayoutCount);
    l->nset = umin(ci->setLayoutCount, 8); memcpy(l->set, ci->pSetLayouts, l->nset * sizeof *l->set);
    uint64_t ranges = 0;
    for (uint32_t i = 0; i < ci->pushConstantRangeCount; i++) {
        const VkPushConstantRange *r = &ci->pPushConstantRanges[i];
        l->pc_size = umax(l->pc_size, r->offset + r->size);
        ranges ^= layout_hash(layout_hash(r->stageFlags, r->offset), r->size);
    }
    uint64_t key = layout_hash(layout_hash(ci->flags, ci->pushConstantRangeCount), ranges);
    for (uint32_t i = 0; i < l->nset; i++) {
        VkDescriptorSetLayout set = l->set[i];
        if (set) atomic_fetch_add(&set->refs, 1);
        l->compat[i] = key = layout_hash(key, set ? set->key : 0);
    }
    if (l->pc_size > 256) { LOG("[vk] [RED] push constant range %u bytes, over 256", l->pc_size); l->pc_size = 256; }
    *out = l; return VK_SUCCESS;
}
VK(vkDestroyPipelineLayout, void, VkDevice d, VkPipelineLayout l, const VkAllocationCallbacks *a) {
    (void)d; (void)a;
    if (!l) return;
    for (uint32_t i = 0; i < l->nset; i++) dsl_put(l->set[i]);
    free(l);
}

// ---------- Render passes, framebuffers ----------
VK(vkCreateRenderPass, VkResult, VkDevice d, const VkRenderPassCreateInfo *ci, const VkAllocationCallbacks *a, VkRenderPass *out) {
    (void)d; (void)a;
    if (ci->attachmentCount > 16 || !ci->subpassCount) { LOG("[vk] [RED] render pass: %u attachments, %u subpasses", ci->attachmentCount, ci->subpassCount); return VK_ERROR_OUT_OF_HOST_MEMORY; }
    if (ci->subpassCount > 1) RED1("render pass has %u subpasses: only the first is used", ci->subpassCount);
    VkRenderPass rp = zalloc(sizeof *rp); rp->natt = ci->attachmentCount;
    for (uint32_t i = 0; i < rp->natt; i++) {
        const VkAttachmentDescription *at = &ci->pAttachments[i];
        rp->att[i] = (ratt){at->format, at->loadOp, at->stencilLoadOp, at->storeOp, at->stencilStoreOp};
    }
    const VkSubpassDescription *sp = &ci->pSubpasses[0];
    rp->ncol = umin(sp->colorAttachmentCount, 8);
    for (uint32_t i = 0; i < rp->ncol; i++) {
        uint32_t c = sp->pColorAttachments[i].attachment, r = sp->pResolveAttachments ? sp->pResolveAttachments[i].attachment : VK_ATTACHMENT_UNUSED;
        rp->col[i] = c == VK_ATTACHMENT_UNUSED ? -1 : (int)c; rp->res[i] = r == VK_ATTACHMENT_UNUSED ? -1 : (int)r;
    }
    rp->depth = sp->pDepthStencilAttachment && sp->pDepthStencilAttachment->attachment != VK_ATTACHMENT_UNUSED ? (int)sp->pDepthStencilAttachment->attachment : -1;
    if (sp->inputAttachmentCount) RED1("input attachments not implemented");
    *out = rp; return VK_SUCCESS;
}
// Commands are replayed at vkQueueSubmit and pipelines copy the formats, so nothing reads a render pass after its destroy: a command buffer that recorded it may not be submitted again (Vulkan), as for framebuffers
VK(vkDestroyRenderPass, void, VkDevice d, VkRenderPass rp, const VkAllocationCallbacks *a) { (void)d; (void)a; free(rp); }
VK(vkCreateFramebuffer, VkResult, VkDevice d, const VkFramebufferCreateInfo *ci, const VkAllocationCallbacks *a, VkFramebuffer *out) {
    (void)d; (void)a;
    if (ci->attachmentCount > 16) { LOG("[vk] [RED] framebuffer with %u attachments", ci->attachmentCount); return VK_ERROR_OUT_OF_HOST_MEMORY; }
    VkFramebuffer fb = zalloc(sizeof *fb); fb->n = ci->attachmentCount; fb->w = ci->width; fb->h = ci->height; fb->layers = ci->layers;
    memcpy(fb->v, ci->pAttachments, fb->n * sizeof *fb->v);
    *out = fb; return VK_SUCCESS;
}
VK(vkDestroyFramebuffer, void, VkDevice d, VkFramebuffer fb, const VkAllocationCallbacks *a) { (void)d; (void)a; free(fb); }

// ---------- Shaders and pipelines ----------
// DM_VK_CAPTURE=<dir> (Mac): every SPIR-V module the game creates is written to <dir>/<key>.spv. Super Mario Galaxy generates its GX shaders as SPIR-V at run time
// (over 3,000 at boot, from the pipeline database), so no game file holds them; vk_shaders.py translates a capture folder like a RomFS
static int sh_capture(const char *key, const void *code, size_t n) {
    static const char *dir; static int init;
    if (!init) { init = 1; dir = getenv("DM_VK_CAPTURE"); if (dir) VLOG("shader capture → %s", dir); }
    if (!dir) return 0;
    char p[1024]; snprintf(p, sizeof p, "%s/%s.spv", dir, key);
    if (access(p, F_OK) == 0) return 1;
    char t[1100]; snprintf(t, sizeof t, "%s.%d.tmp", p, getpid());
    FILE *f = fopen(t, "wb"); if (!f) { RED1("shader capture cannot write to %s", dir); return 1; }
    int ok = fwrite(code, 1, n, f) == n; ok &= fclose(f) == 0;
    if (ok) rename(t, p); else unlink(t);   // whole files only: a capture run may be killed at any time
    return 1;
}
VKB(vkCreateShaderModule, VkResult, VkDevice d, const VkShaderModuleCreateInfo *ci, const VkAllocationCallbacks *a, VkShaderModule *out) {
    (void)d; (void)a; dev_init();
    uint8_t h[CC_SHA256_DIGEST_LENGTH]; CC_SHA256(ci->pCode, (CC_LONG)ci->codeSize, h);
    VkShaderModule m = zalloc(sizeof *m);
    for (int i = 0; i < 8; i++) snprintf(m->key + 2 * i, 3, "%02x", h[i]);
    int capturing = sh_capture(m->key, ci->pCode, ci->codeSize);
    m->si = sh_find(m->key);
    @autoreleasepool {
        if (m->si && !m->si->entry[0] && !m->si->geom_vp && (!m->si->tess_domain || m->si->tess_points) && g_lib) {
            m->fn = [g_lib newFunctionWithName:[NSString stringWithFormat:@"vk_%s", m->key]];
        }
    }
    char rterr[256] = "";
    // Pure offline capture runs (DM_VK_CAPTURE without a prebuilt library) only collect SPIR-V to disk, avoiding
    // compiling thousands of boot-captured modules twice (e.g., Super Mario Galaxy's 3,089 GX shaders).
    if (!m->si && !(capturing && !g_lib)) {
        m->rt = rt_shader_get(m->key, ci->pCode, ci->codeSize, rterr);
        if (m->rt) {
            m->si = &m->rt->entries[0].info;
            @autoreleasepool {
                if (!m->si->entry[0]) m->fn = [m->rt->entries[0].lib newFunctionWithName:[NSString stringWithFormat:@"vk_%s", m->key]];
            }
        }
    }
    if (!m->fn && !(m->si && (m->si->geom_vp || m->si->entry[0] || m->si->tess_domain))) {
        if (rterr[0]) LOG("[vk] [RED] shader %s (%zu bytes of SPIR-V) is not in the library (runtime compile failed: %s)", m->key, ci->codeSize, rterr);
        else LOG("[vk] [RED] shader %s (%zu bytes of SPIR-V) is not in the library", m->key, ci->codeSize);
    } else OLOG("CreateShaderModule %s", m->key);
    *out = m; return VK_SUCCESS;
}
VKB(vkDestroyShaderModule, void, VkDevice d, VkShaderModule m, const VkAllocationCallbacks *a) { (void)d; (void)a; if (m) { m->fn = m->fn_d = nil; free(m); } }
// Pipeline caches hold nothing: the game's initial data is NVIDIA's binary cache (Super Mario Galaxy's data/database/vulkan/*.cache), and Metal keeps its own
VK(vkCreatePipelineCache, VkResult, VkDevice d, const VkPipelineCacheCreateInfo *ci, const VkAllocationCallbacks *a, VkPipelineCache *out) {
    (void)d; (void)ci; (void)a; *out = zalloc(sizeof **out); return VK_SUCCESS;
}
VK(vkDestroyPipelineCache, void, VkDevice d, VkPipelineCache c, const VkAllocationCallbacks *a) { (void)d; (void)a; free(c); }
VK(vkGetPipelineCacheData, VkResult, VkDevice d, VkPipelineCache c, size_t *n, void *data) { (void)d; (void)c; (void)data; *n = 0; return VK_SUCCESS; }
VK(vkMergePipelineCaches, VkResult, VkDevice d, VkPipelineCache dst, uint32_t n, const VkPipelineCache *src) { (void)d; (void)dst; (void)n; (void)src; return VK_SUCCESS; }

static MTLBlendFactor blend_f(VkBlendFactor f) {
    static const MTLBlendFactor t[] = {MTLBlendFactorZero, MTLBlendFactorOne, MTLBlendFactorSourceColor, MTLBlendFactorOneMinusSourceColor, MTLBlendFactorDestinationColor,
        MTLBlendFactorOneMinusDestinationColor, MTLBlendFactorSourceAlpha, MTLBlendFactorOneMinusSourceAlpha, MTLBlendFactorDestinationAlpha, MTLBlendFactorOneMinusDestinationAlpha,
        MTLBlendFactorBlendColor, MTLBlendFactorOneMinusBlendColor, MTLBlendFactorBlendAlpha, MTLBlendFactorOneMinusBlendAlpha, MTLBlendFactorSourceAlphaSaturated,
        MTLBlendFactorSource1Color, MTLBlendFactorOneMinusSource1Color, MTLBlendFactorSource1Alpha, MTLBlendFactorOneMinusSource1Alpha};
    return (unsigned)f < sizeof t / sizeof *t ? t[f] : MTLBlendFactorOne;
}
static MTLColorWriteMask write_mask(MTLPixelFormat pf, VkColorComponentFlags m) {   // the bit order is reversed: Vulkan R = 1 … A = 8, Metal R = 8 … A = 1
    if (pf == MTLPixelFormatRGB9E5Float) return (m & (VK_COLOR_COMPONENT_R_BIT | VK_COLOR_COMPONENT_G_BIT | VK_COLOR_COMPONENT_B_BIT)) ? MTLColorWriteMaskAll : MTLColorWriteMaskNone;
    return (m & VK_COLOR_COMPONENT_R_BIT ? MTLColorWriteMaskRed : 0) | (m & VK_COLOR_COMPONENT_G_BIT ? MTLColorWriteMaskGreen : 0) |
           (m & VK_COLOR_COMPONENT_B_BIT ? MTLColorWriteMaskBlue : 0) | (m & VK_COLOR_COMPONENT_A_BIT ? MTLColorWriteMaskAlpha : 0);
}
static MTLStencilDescriptor *stencil_d(const VkStencilOpState *s) {   // VkStencilOp / VkCompareOp share their values with Metal's
    MTLStencilDescriptor *d = [MTLStencilDescriptor new];
    d.stencilCompareFunction = (MTLCompareFunction)s->compareOp; d.stencilFailureOperation = (MTLStencilOperation)s->failOp;
    d.depthFailureOperation = (MTLStencilOperation)s->depthFailOp; d.depthStencilPassOperation = (MTLStencilOperation)s->passOp;
    d.readMask = s->compareMask; d.writeMask = s->writeMask;
    return d;
}
static MTLViewport vp_of(const VkViewport *v) { return (MTLViewport){v->x, v->y, v->width, v->height, v->minDepth, v->maxDepth}; }   // the shaders flip y, so the viewport stays as given
static int src1_factor(VkBlendFactor f) { return f >= VK_BLEND_FACTOR_SRC1_COLOR && f <= VK_BLEND_FACTOR_ONE_MINUS_SRC1_ALPHA; }
static int dual_source(const VkPipelineColorBlendStateCreateInfo *cb) {   // a blend factor reads the second source
    for (uint32_t i = 0; cb && i < cb->attachmentCount; i++) {
        const VkPipelineColorBlendAttachmentState *b = &cb->pAttachments[i];
        if (b->blendEnable && (src1_factor(b->srcColorBlendFactor) || src1_factor(b->dstColorBlendFactor) || src1_factor(b->srcAlphaBlendFactor) || src1_factor(b->dstAlphaBlendFactor))) return 1;
    }
    return 0;
}
// Specialization constants: SPIRV-Cross keeps each SpecId as a Metal function constant of the same index, and Metal builds no pipeline from a function that has constants
// until they are given (Super Mario 3D All-Stars' Super Mario 64). The values the pipeline gives are set; the others keep the defaults the translation wrote
static id<MTLFunction> spec_fn(id<MTLLibrary> lib, id<MTLFunction> fn, const VkSpecializationInfo *si) {
    if (!fn || !fn.functionConstantsDictionary.count) return fn;
    if (!lib) lib = g_lib;
    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
    for (MTLFunctionConstant *c in fn.functionConstantsDictionary.allValues)
        for (uint32_t i = 0; si && i < si->mapEntryCount; i++) {
            const VkSpecializationMapEntry *e = &si->pMapEntries[i];
            if (e->constantID != c.index || e->offset + e->size > si->dataSize) continue;
            const uint8_t *v = (const uint8_t *)si->pData + e->offset; uint32_t w = 0; memcpy(&w, v, e->size < 4 ? e->size : 4);
            if (c.type == MTLDataTypeBool) { bool b = w != 0; [cv setConstantValue:&b type:MTLDataTypeBool atIndex:c.index]; }   // a VkBool32
            else if (c.type == MTLDataTypeInt || c.type == MTLDataTypeUInt || c.type == MTLDataTypeFloat) [cv setConstantValue:&w type:c.type atIndex:c.index];
            else RED1("specialization constant of Metal type %lu not handled", (unsigned long)c.type);
        }
    NSError *err = nil;
    id<MTLFunction> f = [lib newFunctionWithName:fn.name constantValues:cv error:&err];
    if (!f) LOG("[vk] [RED] shader %s with its specialization constants: %s", fn.name.UTF8String, err.localizedDescription.UTF8String);
    return f;
}
static void pipe_layout_hold(VkPipeline p, VkPipelineLayout layout) {
    if (!layout) return;
    p->pc_size = layout->pc_size; p->nset = layout->nset;
    memcpy(p->compat, layout->compat, sizeof p->compat);
    for (uint32_t i = 0; i < p->nset; i++) if ((p->set[i] = layout->set[i])) atomic_fetch_add(&p->set[i]->refs, 1);
}
static MTLCullMode cull_mtl(VkCullModeFlags m) {
    return m == VK_CULL_MODE_FRONT_BIT ? MTLCullModeFront : m == VK_CULL_MODE_BACK_BIT ? MTLCullModeBack : MTLCullModeNone;
}
static MTLPrimitiveType prim_of(VkPrimitiveTopology t, int *fan) {
    *fan = 0;
    switch (t) {
        case VK_PRIMITIVE_TOPOLOGY_POINT_LIST: return MTLPrimitiveTypePoint;
        case VK_PRIMITIVE_TOPOLOGY_LINE_LIST: return MTLPrimitiveTypeLine;
        case VK_PRIMITIVE_TOPOLOGY_LINE_STRIP: return MTLPrimitiveTypeLineStrip;
        case VK_PRIMITIVE_TOPOLOGY_TRIANGLE_STRIP: return MTLPrimitiveTypeTriangleStrip;
        case VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST: return MTLPrimitiveTypeTriangle;
        case VK_PRIMITIVE_TOPOLOGY_TRIANGLE_FAN: *fan = 1; return MTLPrimitiveTypeTriangle;
        default: RED1("primitive topology %d not implemented", t); return MTLPrimitiveTypeTriangle;
    }
}
static id<MTLDepthStencilState> dss_get(const dss_key_t *k) {
    if (!k->dtest && !k->stest) return g_dss_off;
    uint32_t h = 2166136261u; const uint8_t *p = (const uint8_t *)k;
    for (size_t i = 0; i < sizeof *k; i++) h = (h ^ p[i]) * 16777619u;
    uint32_t base = h & 255u, slot = base;
    for (uint32_t i = 0; i < 8; i++) {
        uint32_t idx = (base + i) & 255u;
        if (!g_dss_cache[idx].used) { slot = idx; break; }
        if (!memcmp(&g_dss_cache[idx].k, k, sizeof *k)) return g_dss_cache[idx].dss;
    }
    MTLDepthStencilDescriptor *dd = [MTLDepthStencilDescriptor new];
    if (k->dtest) { dd.depthCompareFunction = (MTLCompareFunction)k->dcmp; dd.depthWriteEnabled = k->dwrite != 0; }
    if (k->stest) {
        VkStencilOpState f = {k->f_fail, k->f_pass, k->f_dfail, k->f_cmp, k->f_rmask, k->f_wmask, 0};
        VkStencilOpState b = {k->b_fail, k->b_pass, k->b_dfail, k->b_cmp, k->b_rmask, k->b_wmask, 0};
        dd.frontFaceStencil = stencil_d(&f); dd.backFaceStencil = stencil_d(&b);
    }
    id<MTLDepthStencilState> dss = [g_dev newDepthStencilStateWithDescriptor:dd];
    g_dss_cache[slot].used = 1; g_dss_cache[slot].k = *k; g_dss_cache[slot].dss = dss;
    return dss;
}
static int tess_layout_matches(const tess_layout *a, const tess_layout *b) {
    return a->stride == b->stride && !strcmp(a->signature, b->signature);
}
static int capture_vertex_build(VkPipeline p, MTLVertexDescriptor *vd, id<MTLFunction> vertex, const char *label) {
    NSError *err = nil;
    MTLComputePipelineDescriptor *cd = [MTLComputePipelineDescriptor new];
    cd.computeFunction = vertex;
    MTLStageInputOutputDescriptor *input = [MTLStageInputOutputDescriptor stageInputOutputDescriptor];
    input.indexBufferIndex = 30;
    for (uint32_t i = 0; i < 31; i++) {
        MTLVertexAttributeDescriptor *a = vd.attributes[i];
        if (a.format == MTLVertexFormatInvalid) continue;
        // Metal uses the same format numbers for vertex attributes and compute stage inputs, except for formats exclusive to one encoder.
        if (a.format > MTLVertexFormatFloatRGB9E5) return 0;
        input.attributes[i].format = (MTLAttributeFormat)a.format;
        input.attributes[i].offset = a.offset;
        input.attributes[i].bufferIndex = a.bufferIndex;
    }
    for (uint32_t i = 0; i < 14; i++) if (p->vb_mask >> i & 1) {
        unsigned slot = p->vb_slot[i];
        MTLVertexBufferLayoutDescriptor *old = vd.layouts[slot];
        input.layouts[slot].stride = old.stride;
        input.layouts[slot].stepRate = old.stepRate;
        input.layouts[slot].stepFunction = old.stepFunction == MTLVertexStepFunctionConstant ? MTLStepFunctionConstant :
                                           old.stepFunction == MTLVertexStepFunctionPerInstance ? MTLStepFunctionThreadPositionInGridY : MTLStepFunctionThreadPositionInGridX;
    }
    for (int i = 0; i < 3; i++) {
        if (i) {
            input.indexType = i == 1 ? MTLIndexTypeUInt16 : MTLIndexTypeUInt32;
            for (unsigned j = 0; j < 14; j++) if (p->vb_mask >> j & 1) {
                MTLBufferLayoutDescriptor *layout = input.layouts[p->vb_slot[j]];
                if (layout.stepFunction == MTLStepFunctionThreadPositionInGridX) layout.stepFunction = MTLStepFunctionThreadPositionInGridXIndexed;
            }
        }
        cd.stageInputDescriptor = input;
        p->tess_vertex[i] = [g_dev newComputePipelineStateWithDescriptor:cd options:MTLPipelineOptionNone reflection:NULL error:&err];
        if (!p->tess_vertex[i]) {
            LOG("[vk] [RED] %s vertex pipeline %s: %s", label, p->vs->key, err.localizedDescription.UTF8String);
            return 0;
        }
    }
    return 1;
}
static int tess_build(VkPipeline p, MTLRenderPipelineDescriptor *pd, MTLVertexDescriptor *vd,
                      const VkPipelineShaderStageCreateInfo *vs, const VkPipelineShaderStageCreateInfo *cs,
                      const VkPipelineShaderStageCreateInfo *es, uint32_t points) {
    if (!vs || !cs || !es || !points || points > 32 || (p->eds & EDS_PRIM)) return 0;
    p->tc = shader_entry(cs->module, cs); p->te = shader_entry(es->module, es);
    if (!p->vs || !p->tc || !p->te || !p->vs->tess_input.stride || !p->tc->tess_points || p->te->tess_points ||
        p->tc->tess_domain != p->te->tess_domain || !tess_layout_matches(&p->vs->tess_input, &p->tc->tess_input) ||
        !tess_layout_matches(&p->tc->tess_control, &p->te->tess_control) || !tess_layout_matches(&p->tc->tess_patch, &p->te->tess_patch)) return 0;
    id<MTLFunction> vertex = [g_lib newFunctionWithName:[NSString stringWithFormat:@"vk_%s_tv", shader_metal_key(vs->module, p->vs)]];
    id<MTLFunction> control = shader_function(cs->module, p->tc);
    id<MTLFunction> eval = [g_lib newFunctionWithName:[NSString stringWithFormat:@"vk_%s_te%u", shader_metal_key(es->module, p->te), p->tc->tess_points]];
    vertex = spec_fn(shader_lib(vs->module, p->vs), vertex, vs->pSpecializationInfo);
    control = spec_fn(shader_lib(cs->module, p->tc), control, cs->pSpecializationInfo);
    eval = spec_fn(shader_lib(es->module, p->te), eval, es->pSpecializationInfo);
    if (!vertex || !control || !eval || !argbuf_ok(p->tc) || !argbuf_ok(p->te)) return 0;
    NSError *err = nil;
    p->tess_control = [g_dev newComputePipelineStateWithFunction:control error:&err];
    if (!p->tess_control) {
        LOG("[vk] [RED] tessellation control pipeline %s: %s", p->tc->key, err.localizedDescription.UTF8String);
        return 0;
    }
    if (!capture_vertex_build(p, vd, vertex, "tessellation")) return 0;
    pd.vertexFunction = eval;
    pd.tessellationPartitionMode = (MTLTessellationPartitionMode)p->tc->tess_partition;
    // The evaluation shader flips clip-space Y. Reverse the generated patch order so normal Vulkan culling still applies.
    pd.tessellationOutputWindingOrder = p->tc->tess_winding == 1 ? MTLWindingCounterClockwise : MTLWindingClockwise;
    pd.maxTessellationFactor = 64;
    pd.tessellationFactorStepFunction = MTLTessellationFactorStepFunctionPerPatch;
    p->input_points = points;
    return ab_init(p, ST_TESS_VERT, vertex, p->vs) && ab_init(p, ST_TESS_CTRL, control, p->tc) && ab_init(p, ST_TESS_EVAL, eval, p->te);
}
static VkPipeline pipe_make(const VkGraphicsPipelineCreateInfo *ci) {
    VkPipeline p = zalloc(sizeof *p);
    pipe_layout_hold(p, ci->layout);
    @autoreleasepool {
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
        char keys[64] = ""; int dual = dual_source(ci->pColorBlendState), lacking = 0;   // lacking: the pipeline requests a fragment stage whose Metal function is missing from the library
        int geom_vp = 0, geom = 0;
        const VkPipelineShaderStageCreateInfo *vs_stage = NULL, *tc_stage = NULL, *te_stage = NULL, *gs_stage = NULL;
        for (uint32_t s = 0; s < ci->stageCount; s++) {
            const VkPipelineShaderStageCreateInfo *st = &ci->pStages[s];
            if (st->stage == VK_SHADER_STAGE_GEOMETRY_BIT) {
                const shinfo *si = shader_entry(st->module, st);
                if (si && si->geom_vp) geom_vp = si->geom_vp;
                else if (si && si->geom_in) { geom = 1; gs_stage = st; }
            }
        }
        VkPrimitiveTopology topology = ci->pInputAssemblyState ? ci->pInputAssemblyState->topology : VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
        int tess = topology == VK_PRIMITIVE_TOPOLOGY_PATCH_LIST;
        if (tess && geom) { geom = 0; gs_stage = NULL; }   // combined tessellation + geometry not implemented
        for (uint32_t s = 0; s < ci->stageCount; s++) {
            const VkPipelineShaderStageCreateInfo *st = &ci->pStages[s]; VkShaderModule m = st->module;
            if (st->stage == VK_SHADER_STAGE_VERTEX_BIT) {
                vs_stage = st;
                const shinfo *si = shader_entry(m, st);
                id<MTLFunction> fn = shader_function(m, si);
                if (geom_vp) {
                    fn = fn && topology == VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST && max_viewports() > 1
                        ? [g_lib newFunctionWithName:[NSString stringWithFormat:@"vk_%s_vp%d", shader_metal_key(m, si), geom_vp - 1]] : nil;
                    if (!fn) LOG("[vk] [RED] geometry viewport lowering unavailable for vertex shader %s at location %d (topology %d)", m->key, geom_vp - 1, topology);
                }
                pd.vertexFunction = spec_fn(shader_lib(m, si), fn, st->pSpecializationInfo); p->vs = si;
            }
            else if (st->stage == VK_SHADER_STAGE_FRAGMENT_BIT) {
                const shinfo *si = shader_entry(m, st);
                id<MTLFunction> fn = shader_function(m, si), variant = nil;
                id<MTLLibrary> flib = shader_lib(m, si);
                if (dual && m->rt) {
                    id<MTLLibrary> dlib = nil;
                    variant = rt_dual_function(m->rt, si, &dlib);
                    if (variant && dlib) flib = dlib;
                } else if (dual && si && si->entry[0])
                    variant = [g_lib newFunctionWithName:[NSString stringWithFormat:@"vk_%s_d", si->metal]];
                else if (dual && fn) {   // pipelines may be built on several threads
                    static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER; pthread_mutex_lock(&mu);
                    if (!m->tried_d) { m->tried_d = 1; m->fn_d = [g_lib newFunctionWithName:[NSString stringWithFormat:@"vk_%s_d", m->key]]; }
                    variant = m->fn_d;
                    pthread_mutex_unlock(&mu);
                }
                pd.fragmentFunction = spec_fn(flib, variant ?: fn, st->pSpecializationInfo); p->fs = si;
                lacking |= !pd.fragmentFunction;
            }
            else if (tess && st->stage == VK_SHADER_STAGE_TESSELLATION_CONTROL_BIT) tc_stage = st;
            else if (tess && st->stage == VK_SHADER_STAGE_TESSELLATION_EVALUATION_BIT) te_stage = st;
            else if (st->stage == VK_SHADER_STAGE_GEOMETRY_BIT && geom) p->gs = shader_entry(m, st);
            else if (st->stage != VK_SHADER_STAGE_GEOMETRY_BIT || !geom_vp) {
                RED1("shader stage %#x not implemented", st->stage);
                if (tess) lacking = 1;
            }
            strlcat(keys, s ? " " : "", sizeof keys); strlcat(keys, m->key, sizeof keys);
        }
        strlcpy(p->keys, keys, sizeof p->keys);
        if (!pd.vertexFunction) { LOG("[vk] [RED] pipeline has no usable vertex shader (%s)", keys); return p; }
        // A fragment stage the pipeline requests and the library has no function for refuses the pipeline: built without it, Metal makes a depth-only pipeline whose draws write no colour
        // and say nothing (Re:ZERO's 2D batches). A pipeline that requests no fragment stage at all (depth-only) is built, and so is one with a stage Metal has none of (reported above)
        if (lacking) { OLOG("pipeline %s not built: a stage is missing", keys); return p; }
        if (!argbuf_ok(p->vs) || !argbuf_ok(p->fs)) return p;
        const VkPipelineDynamicStateCreateInfo *dy = ci->pDynamicState;
        int dyn_vp = 0, dyn_sc = 0;
        for (uint32_t i = 0; dy && i < dy->dynamicStateCount; i++) {
            VkDynamicState s = dy->pDynamicStates[i];
            if (s == VK_DYNAMIC_STATE_VIEWPORT) dyn_vp = 1;
            else if (s == VK_DYNAMIC_STATE_SCISSOR) dyn_sc = 1;
            else if (s == VK_DYNAMIC_STATE_VIEWPORT_WITH_COUNT) { dyn_vp = 1; p->eds |= EDS_VP_COUNT; }
            else if (s == VK_DYNAMIC_STATE_SCISSOR_WITH_COUNT) { dyn_sc = 1; p->eds |= EDS_SC_COUNT; }
            else if (s == VK_DYNAMIC_STATE_VERTEX_INPUT_BINDING_STRIDE) p->eds |= EDS_STRIDE;
            else if (s == VK_DYNAMIC_STATE_CULL_MODE) p->eds |= EDS_CULL;
            else if (s == VK_DYNAMIC_STATE_FRONT_FACE) p->eds |= EDS_WIND;
            else if (s == VK_DYNAMIC_STATE_PRIMITIVE_TOPOLOGY) p->eds |= EDS_PRIM;
            else if (s == VK_DYNAMIC_STATE_DEPTH_TEST_ENABLE) p->eds |= EDS_DTEST;
            else if (s == VK_DYNAMIC_STATE_DEPTH_WRITE_ENABLE) p->eds |= EDS_DWRITE;
            else if (s == VK_DYNAMIC_STATE_DEPTH_COMPARE_OP) p->eds |= EDS_DCMP;
            else if (s == VK_DYNAMIC_STATE_DEPTH_BOUNDS_TEST_ENABLE) p->eds |= EDS_DB_EN;
            else if (s == VK_DYNAMIC_STATE_STENCIL_TEST_ENABLE) p->eds |= EDS_STEST;
            else if (s == VK_DYNAMIC_STATE_STENCIL_OP) p->eds |= EDS_SOP;
            else if (s == VK_DYNAMIC_STATE_STENCIL_REFERENCE) p->dyn_sref = 1;
            else if (s == VK_DYNAMIC_STATE_LINE_WIDTH) continue;   // Metal draws lines one pixel wide whatever the width (Super Mario 64 sets 1)
            else if (s == VK_DYNAMIC_STATE_DEPTH_BIAS) p->dyn_bias = 1;
            else if (s == VK_DYNAMIC_STATE_BLEND_CONSTANTS) p->dyn_blend = 1;
            else if (s == VK_DYNAMIC_STATE_DEPTH_BOUNDS) p->dyn_db = 1;
            else if (s == VK_DYNAMIC_STATE_STENCIL_COMPARE_MASK || s == VK_DYNAMIC_STATE_STENCIL_WRITE_MASK) p->dyn_smask |= s == VK_DYNAMIC_STATE_STENCIL_COMPARE_MASK ? 1 : 2;
            else RED1("dynamic state %d not implemented (the imports have no matching set function)", s);
        }
        const VkPipelineVertexInputStateCreateInfo *vi = ci->pVertexInputState;
        MTLVertexDescriptor *vd = [MTLVertexDescriptor vertexDescriptor];
        uint32_t buffer_used = (tess || geom) ? (1u << 28) | (1u << 30) : 0, used = 0;   // vertex capture writes at 28 and indexes at 30
        if (p->vs) for (int i = 0; i < p->vs->nres; i++) {
            const shres *r = &p->vs->res[i];
            if (r->slot >= 31) continue;
            if (strchr("UBTS", r->kind) || r->kind == 'p' || r->kind == 'q') buffer_used |= 1u << r->slot;
            else if (strchr("ub", r->kind)) for (uint32_t k = 0; k < r->count && r->slot + k < 31; k++) buffer_used |= 1u << (r->slot + k);
        }
        for (uint32_t i = 0; vi && i < vi->vertexAttributeDescriptionCount; i++) {
            const VkVertexInputAttributeDescription *at = &vi->pVertexAttributeDescriptions[i]; const fmt_t *f = fmt_of(at->format);
            if (!f || f->vf == MTLVertexFormatInvalid || at->location >= 31 || at->binding >= 14) { LOG("[vk] [RED] vertex attribute %u format %d not mapped", at->location, at->format); continue; }
            vd.attributes[at->location].format = f->vf; vd.attributes[at->location].offset = at->offset; used |= 1u << at->binding;
        }
        for (uint32_t i = 0; vi && i < vi->vertexBindingDescriptionCount; i++) {
            const VkVertexInputBindingDescription *b = &vi->pVertexBindingDescriptions[i];
            if (b->binding >= 14) { LOG("[vk] [RED] vertex binding %u over 13", b->binding); continue; }
            if (!(used >> b->binding & 1)) continue;
            int slot = 30; while (slot >= 0 && (buffer_used >> slot & 1)) slot--;
            if (slot < 0) { LOG("[vk] [RED] pipeline %s has no free Metal buffer slot for vertex input %u", keys, b->binding); return p; }
            buffer_used |= 1u << slot; p->vb_slot[b->binding] = (uint8_t)slot; p->vb_stride[b->binding] = b->stride;
            MTLVertexBufferLayoutDescriptor *l = vd.layouts[slot];
            if (p->eds & EDS_STRIDE) {
                l.stride = MTLBufferLayoutStrideDynamic;
                l.stepFunction = b->inputRate == VK_VERTEX_INPUT_RATE_INSTANCE ? MTLVertexStepFunctionPerInstance : MTLVertexStepFunctionPerVertex;
                l.stepRate = 1;
            }
            else if (b->stride) { l.stride = b->stride; l.stepFunction = b->inputRate == VK_VERTEX_INPUT_RATE_INSTANCE ? MTLVertexStepFunctionPerInstance : MTLVertexStepFunctionPerVertex; l.stepRate = 1; }
            else { l.stride = 16; l.stepFunction = MTLVertexStepFunctionConstant; l.stepRate = 0; }
            p->vb_mask |= 1u << b->binding;
        }
        for (uint32_t i = 0; vi && i < vi->vertexAttributeDescriptionCount; i++) {
            const VkVertexInputAttributeDescription *at = &vi->pVertexAttributeDescriptions[i];
            if (at->location < 31 && at->binding < 14) vd.attributes[at->location].bufferIndex = p->vb_slot[at->binding];
        }
        id<MTLFunction> geom_vtx_fn = nil, geom_mesh_fn = nil;
        if (tess) {
            uint32_t points = ci->pTessellationState ? ci->pTessellationState->patchControlPoints : 0;
            if (!tess_build(p, pd, vd, vs_stage, tc_stage, te_stage, points)) {
                LOG("[vk] [RED] tessellation pipeline %s: stages or patch layouts not supported", keys);
                return p;
            }
            p->prim = MTLPrimitiveTypeTriangle;
        } else if (geom) {
            if (!vs_stage || !gs_stage || !p->vs || !p->gs || !p->vs->geom_vtx.stride || !p->gs->geom_in || !argbuf_ok(p->gs)) {
                LOG("[vk] [RED] geometry pipeline %s: vertex capture or geometry mesh shader unavailable", keys);
                return p;
            }
            geom_vtx_fn = [g_lib newFunctionWithName:[NSString stringWithFormat:@"vk_%s_tv", shader_metal_key(vs_stage->module, p->vs)]];
            geom_vtx_fn = spec_fn(shader_lib(vs_stage->module, p->vs), geom_vtx_fn, vs_stage->pSpecializationInfo);
            geom_mesh_fn = spec_fn(shader_lib(gs_stage->module, p->gs), shader_function(gs_stage->module, p->gs), gs_stage->pSpecializationInfo);
            if (!geom_vtx_fn || !geom_mesh_fn || !capture_vertex_build(p, vd, geom_vtx_fn, "geometry")) {
                LOG("[vk] [RED] geometry pipeline %s: capture or mesh function unavailable", keys);
                return p;
            }
            p->prim = prim_of(topology, &p->fan);
            p->geom = 1;
        } else {
            pd.vertexDescriptor = vd;
            p->prim = prim_of(topology, &p->fan);
        }
        if (topology == VK_PRIMITIVE_TOPOLOGY_POINT_LIST) pd.inputPrimitiveTopology = MTLPrimitiveTopologyClassPoint;
        else if (topology == VK_PRIMITIVE_TOPOLOGY_LINE_LIST || topology == VK_PRIMITIVE_TOPOLOGY_LINE_STRIP) pd.inputPrimitiveTopology = MTLPrimitiveTopologyClassLine;
        p->restart = ci->pInputAssemblyState ? ci->pInputAssemblyState->primitiveRestartEnable != 0 : 0;
        if (p->fan) g_fan_pipes++;
        const VkPipelineRasterizationStateCreateInfo *rs = ci->pRasterizationState;
        VkCullModeFlags cm = rs ? rs->cullMode : VK_CULL_MODE_NONE;
        p->cull = cull_mtl(cm); p->cull_both = cm == VK_CULL_MODE_FRONT_AND_BACK;
        p->wind = rs && rs->frontFace == VK_FRONT_FACE_CLOCKWISE ? MTLWindingClockwise : MTLWindingCounterClockwise;   // framebuffer winding is the same once the shaders flip y
        p->fill = rs && rs->polygonMode == VK_POLYGON_MODE_LINE ? MTLTriangleFillModeLines : MTLTriangleFillModeFill;
        p->clip = rs && rs->depthClampEnable ? MTLDepthClipModeClamp : MTLDepthClipModeClip;
        if (rs && rs->depthBiasEnable) { p->bias = 1; p->bias_c = rs->depthBiasConstantFactor; p->bias_s = rs->depthBiasSlopeFactor; p->bias_cl = rs->depthBiasClamp; }
        if (rs && rs->rasterizerDiscardEnable) pd.rasterizationEnabled = NO;
        const VkPipelineMultisampleStateCreateInfo *ms = ci->pMultisampleState;
        pd.rasterSampleCount = ms ? umax(1, ms->rasterizationSamples) : 1; pd.alphaToCoverageEnabled = ms && ms->alphaToCoverageEnable;
        VkRenderPass rp = ci->renderPass;
        if (ci->subpass) RED1("pipeline uses subpass %u", ci->subpass);
        const VkPipelineColorBlendStateCreateInfo *cb = ci->pColorBlendState;
        if (cb && cb->logicOpEnable && cb->logicOp != VK_LOGIC_OP_COPY) p->logic = cb->logicOp;   // reported when it draws (pre_draw): Hagi creates every pipeline of its database at boot
        uint32_t ncol = 0; VkFormat col_fmt[8] = {0}; const fmt_t *df = NULL, *sf = NULL;
        if (rp) {
            ncol = rp->ncol;
            for (uint32_t i = 0; i < ncol; i++) { int at = rp->col[i]; col_fmt[i] = at >= 0 ? rp->att[at].fmt : VK_FORMAT_UNDEFINED; }
            df = sf = rp->depth >= 0 ? fmt_of(rp->att[rp->depth].fmt) : NULL;
        } else {
            const VkPipelineRenderingCreateInfo *ri = NULL;
            for (const VkBaseInStructure *s = ci->pNext; s; s = s->pNext)
                if (s->sType == VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO) { ri = (const void *)s; break; }
            if (ri) {
                if (ri->viewMask) RED1("dynamic rendering multiview (viewMask %#x) not implemented", ri->viewMask);
                if (ri->colorAttachmentCount > 8) RED1("dynamic rendering pipeline with %u color attachments (limit 8)", ri->colorAttachmentCount);
                ncol = umin(ri->colorAttachmentCount, 8);
                for (uint32_t i = 0; i < ncol; i++) col_fmt[i] = ri->pColorAttachmentFormats ? ri->pColorAttachmentFormats[i] : VK_FORMAT_UNDEFINED;
                if (ri->depthAttachmentFormat) df = fmt_of(ri->depthAttachmentFormat);
                if (ri->stencilAttachmentFormat) sf = fmt_of(ri->stencilAttachmentFormat);
            }
        }
        for (uint32_t i = 0; i < ncol; i++) {
            if (col_fmt[i] == VK_FORMAT_UNDEFINED) continue;
            const fmt_t *f = fmt_of(col_fmt[i]); MTLRenderPipelineColorAttachmentDescriptor *ca = pd.colorAttachments[i];
            ca.pixelFormat = f ? f->pf : MTLPixelFormatInvalid;
            if (cb && i < cb->attachmentCount) {
                const VkPipelineColorBlendAttachmentState *b = &cb->pAttachments[cb->attachmentCount > 1 ? i : 0];
                ca.writeMask = write_mask(ca.pixelFormat, b->colorWriteMask);
                if (b->blendEnable && f && f->kind == K_COLOR) {
                    ca.blendingEnabled = YES;
                    ca.sourceRGBBlendFactor = blend_f(b->srcColorBlendFactor); ca.destinationRGBBlendFactor = blend_f(b->dstColorBlendFactor); ca.rgbBlendOperation = (MTLBlendOperation)b->colorBlendOp;
                    ca.sourceAlphaBlendFactor = blend_f(b->srcAlphaBlendFactor); ca.destinationAlphaBlendFactor = blend_f(b->dstAlphaBlendFactor); ca.alphaBlendOperation = (MTLBlendOperation)b->alphaBlendOp;
                }
            }
        }
        if (cb) memcpy(p->blend, cb->blendConstants, sizeof p->blend);
        p->has_depth = fmt_has_depth(df); p->has_stencil = fmt_has_stencil(sf);
        if (p->has_depth) pd.depthAttachmentPixelFormat = df->pf;
        if (p->has_stencil) pd.stencilAttachmentPixelFormat = sf->pf;
        p->db_ok = p->has_depth && !(rs && rs->rasterizerDiscardEnable);
        if (p->dyn_db) { p->dbk = DBND_OFF; p->db[0] = 0; p->db[1] = 1; }   // Vulkan ignores static min/maxDepthBounds when dynamic
        const VkPipelineDepthStencilStateCreateInfo *ds = ci->pDepthStencilState;
        if ((p->has_depth || p->has_stencil) && ds) {
            p->dtest = ds->depthTestEnable != 0; p->dwrite = ds->depthWriteEnable != 0; p->dcmp = (MTLCompareFunction)ds->depthCompareOp;
            p->stencil = ds->stencilTestEnable != 0; p->sf = ds->front; p->sb = ds->back; p->sref_f = ds->front.reference; p->sref_b = ds->back.reference;
            MTLDepthStencilDescriptor *dd = [MTLDepthStencilDescriptor new];
            if (p->has_depth && p->dtest) { dd.depthCompareFunction = p->dcmp; dd.depthWriteEnabled = p->dwrite != 0; }
            if (p->has_stencil && p->stencil) { dd.frontFaceStencil = stencil_d(&ds->front); dd.backFaceStencil = stencil_d(&ds->back); }
            // Depth bounds test (nvn_dbnd.h): static bounds are resolved here; dynamic bounds (VK_DYNAMIC_STATE_DEPTH_BOUNDS) are resolved in pre_draw from vkCmdSetDepthBounds.
            // Without a depth format, or with rasterization off, it has nothing to test
            if (p->db_ok) {
                if (ds->depthBoundsTestEnable) p->db_en = 1;
                if (!p->dyn_db && (ds->depthBoundsTestEnable || (p->eds & EDS_DB_EN)))
                    p->dbk = dbnd_resolve(1, ds->minDepthBounds, ds->maxDepthBounds, p->db);
            }
            p->dss = [g_dev newDepthStencilStateWithDescriptor:dd];
        } else p->dss = g_dss_off;
        const VkPipelineViewportStateCreateInfo *vs = ci->pViewportState;
        uint32_t vp_cnt = (p->eds & EDS_VP_COUNT) ? 0 : (vs && vs->viewportCount ? vs->viewportCount : 0);
        uint32_t sc_cnt = (p->eds & EDS_SC_COUNT) ? 0 : (vs && vs->scissorCount ? vs->scissorCount : 0);
        uint32_t max_vp = max_viewports();
        if (vp_cnt > max_vp || sc_cnt > max_vp || (vp_cnt && sc_cnt && vp_cnt != sc_cnt)) {
            LOG("[vk] [RED] pipeline %s has unsupported viewport/scissor counts %u/%u", keys, vp_cnt, sc_cnt);
            return p;
        }
        p->nviewport = vp_cnt ? vp_cnt : sc_cnt ? sc_cnt : 1;
        if (!dyn_vp && vs && vs->pViewports && vp_cnt) {
            p->vp = p->nviewport == 1 ? &p->vp0 : zalloc(p->nviewport * sizeof *p->vp);
            for (uint32_t i = 0; i < p->nviewport; i++) p->vp[i] = vp_of(&vs->pViewports[i]);
        }
        if (!dyn_sc && vs && vs->pScissors && sc_cnt) {
            p->sc = p->nviewport == 1 ? &p->sc0 : zalloc(p->nviewport * sizeof *p->sc);
            memcpy(p->sc, vs->pScissors, p->nviewport * sizeof *p->sc);
        }
        NSError *err = nil;
        if (geom) {
            MTLMeshRenderPipelineDescriptor *mpd = [MTLMeshRenderPipelineDescriptor new];
            mpd.meshFunction = geom_mesh_fn;
            mpd.fragmentFunction = pd.rasterizationEnabled ? pd.fragmentFunction : nil;
            mpd.rasterSampleCount = pd.rasterSampleCount;
            mpd.alphaToCoverageEnabled = pd.alphaToCoverageEnabled;
            mpd.alphaToOneEnabled = pd.alphaToOneEnabled;
            for (int i = 0; i < 8; i++) mpd.colorAttachments[i] = pd.colorAttachments[i];
            mpd.depthAttachmentPixelFormat = pd.depthAttachmentPixelFormat;
            mpd.stencilAttachmentPixelFormat = pd.stencilAttachmentPixelFormat;
            p->pso = [g_dev newRenderPipelineStateWithMeshDescriptor:mpd options:MTLPipelineOptionNone reflection:NULL error:&err];
        } else {
            p->pso = [g_dev newRenderPipelineStateWithDescriptor:pd error:&err];
        }
        if (!p->pso) { static int n; if (n++ < 20) LOG("[vk] [RED] cannot build the pipeline (%s): %s", keys, err.localizedDescription.UTF8String); }
        else if ((geom && (!ab_init(p, ST_TESS_VERT, geom_vtx_fn, p->vs) || !ab_init(p, ST_GEOM, geom_mesh_fn, p->gs))) ||
                 (!tess && !geom && !ab_init(p, ST_VERT, pd.vertexFunction, p->vs)) || !ab_init(p, ST_FRAG, pd.fragmentFunction, p->fs)) {
            p->pso = nil; ab_free(p); LOG("[vk] [RED] graphics pipeline %s refused: argument-buffer initialization failed", keys);
        } else {
            g_n_pso++;
            if (geom_vp) OLOG("geometry viewport pipeline %s uses location %d and %u viewport(s)", keys, geom_vp - 1, p->nviewport);
        }
    }
    return p;
}
VKB(vkCreateGraphicsPipelines, VkResult, VkDevice d, VkPipelineCache c, uint32_t n, const VkGraphicsPipelineCreateInfo *ci, const VkAllocationCallbacks *a, VkPipeline *out) {
    (void)d; (void)c; (void)a; dev_init();
    for (uint32_t i = 0; i < n; i++) out[i] = pipe_make(&ci[i]);   // a pipeline Metal refuses is still handed out: its draws are skipped
    return VK_SUCCESS;
}
// A compute pipeline uses the shader's full local size; reducing it would change gl_LocalInvocationID.
static VkPipeline cpipe_make(const VkComputePipelineCreateInfo *ci) {
    VkPipeline p = zalloc(sizeof *p); pipe_layout_hold(p, ci->layout);
    const VkPipelineShaderStageCreateInfo *st = &ci->stage; VkShaderModule m = st->module;
    strlcpy(p->keys, m->key, sizeof p->keys);
    const shinfo *si = shader_entry(m, st);
    id<MTLFunction> stage_fn = shader_function(m, si);
    if (st->stage != VK_SHADER_STAGE_COMPUTE_BIT || !stage_fn || !si || !si->comp) {
        LOG("[vk] [RED] compute pipeline: shader %s is not a compute shader of the library", m->key); return p;
    }
    p->cs = si; p->wg = MTLSizeMake(si->wg[0], si->wg[1], si->wg[2]);
    if (!argbuf_ok(p->cs)) {
        LOG("[vk] [RED] compute pipeline %s refused: argument buffers require Metal Tier2 (device %s)", m->key,
            g_ab_tier == MTLArgumentBuffersTier2 ? "Tier2" : "Tier1"); return p;
    }
    @autoreleasepool {
        id<MTLFunction> fn = spec_fn(shader_lib(m, si), stage_fn, st->pSpecializationInfo); NSError *err = nil;
        if (fn) p->cpso = [g_dev newComputePipelineStateWithFunction:fn error:&err];
        if (!p->cpso) { LOG("[vk] [RED] cannot build the compute pipeline (%s): %s", m->key, err ? err.localizedDescription.UTF8String : "no function"); return p; }
        NSUInteger n = p->wg.width * p->wg.height * p->wg.depth;
        if (n > p->cpso.maxTotalThreadsPerThreadgroup) {
            LOG("[vk] [RED] compute pipeline %s refused: local size %lux%lux%lu exceeds the %lu threads per threadgroup Metal allows", m->key,
                (unsigned long)p->wg.width, (unsigned long)p->wg.height, (unsigned long)p->wg.depth, (unsigned long)p->cpso.maxTotalThreadsPerThreadgroup);
            p->cpso = nil; return p;
        }
        if (!ab_init(p, ST_COMP, fn, p->cs)) { p->cpso = nil; ab_free(p); LOG("[vk] [RED] compute pipeline %s refused: argument-buffer initialization failed", m->key); return p; }
        g_n_pso++; OLOG("compute pipeline %s, local size %lux%lux%lu", m->key, (unsigned long)p->wg.width, (unsigned long)p->wg.height, (unsigned long)p->wg.depth);
    }
    return p;
}
VKB(vkCreateComputePipelines, VkResult, VkDevice d, VkPipelineCache c, uint32_t n, const VkComputePipelineCreateInfo *ci, const VkAllocationCallbacks *a, VkPipeline *out) {
    (void)d; (void)c; (void)a; dev_init();
    for (uint32_t i = 0; i < n; i++) out[i] = cpipe_make(&ci[i]);   // as for graphics: a pipeline Metal refuses is handed out, and its dispatches are skipped
    return VK_SUCCESS;
}
VKB(vkDestroyPipeline, void, VkDevice d, VkPipeline p, const VkAllocationCallbacks *a) {
    (void)d; (void)a;
    if (!p) return;
    p->pso = nil; p->dss = nil; p->cpso = nil; p->dss_dyn = nil; ab_free(p);
    p->tess_control = nil;
    for (int i = 0; i < 3; i++) p->tess_vertex[i] = nil;
    for (uint32_t i = 0; i < p->nset; i++) dsl_put(p->set[i]);
    if (p->nviewport > 1) { free(p->vp); free(p->sc); }
    free(p);
}

// ---------- Command buffers: recording ----------
enum { C_BRP = 1, C_BREND, C_ERP, C_PIPE, C_SETS, C_VB, C_IB, C_VP, C_SC, C_DRAWI, C_COPYB, C_COPYB2I, C_DRAW, C_PUSH, C_COPYI, C_COPYI2B, C_QRESET, C_QTS, C_QBEGIN, C_QEND, C_CLEARI, C_STENCIL,
       C_DISPATCH, C_DYN, C_DRAWIND, C_FILL, C_UPDATE, C_RESOLVE, C_BLIT, C_EV, C_EXEC, C_QCOPY, C_CLEARA, C_BARRIER, C_VPC, C_SCC, C_EDS };
typedef struct { uint32_t op, size; } chdr;
typedef struct { VkRenderPass rp; VkFramebuffer fb; VkRect2D area; uint32_t nclear; VkClearValue clear[]; } c_brp;
typedef struct {
    VkImageView view, resolve;
    VkResolveModeFlagBits resolve_mode;
    VkAttachmentLoadOp load;
    VkAttachmentStoreOp store;
    VkClearValue clear;
} rend_att;
typedef struct {
    VkRenderingFlags flags;
    VkRect2D area;
    uint32_t layers, ncol;
    int has_depth, has_stencil;
    rend_att col[8], depth, stencil;
} c_brend;
typedef struct { VkPipeline p; int compute; } c_pipe;
typedef struct { uint32_t first, n, ndyn; int compute; VkDescriptorSet s[8]; uint64_t compat[8]; uint32_t dyn[]; } c_sets;
typedef struct { uint32_t first, n; VkBuffer b[14]; VkDeviceSize o[14]; VkDeviceSize s[14]; uint32_t smask; } c_vb;   // s/smask: strides from vkCmdBindVertexBuffers2EXT
typedef struct { VkBuffer b; VkDeviceSize o; VkIndexType t; } c_ib;
typedef struct { uint32_t first, n; VkViewport v[]; } c_vp;
typedef struct { uint32_t first, n; VkRect2D r[]; } c_sc;
typedef struct { uint32_t what, a, b, c, d, e; } c_eds;   // VK_EXT_extended_dynamic_state setters (what = EDS_*)
typedef struct { uint32_t count, inst, first; int32_t voff; uint32_t first_inst; } c_drawi;
typedef struct { VkBuffer src, dst; uint32_t n; VkBufferCopy r[]; } c_copyb;
typedef struct { VkBuffer src; VkImage dst; uint32_t n; VkBufferImageCopy r[]; } c_copyb2i;
typedef struct { uint32_t count, inst, first, first_inst; } c_draw;
typedef struct { uint32_t off, size; VkShaderStageFlags stages; uint8_t data[]; } c_push;
typedef struct { VkImage src, dst; uint32_t n; VkImageCopy r[]; } c_copyi;
typedef struct { VkImage src; VkBuffer dst; uint32_t n; VkBufferImageCopy r[]; } c_copyi2b;
typedef struct { VkQueryPool q; uint32_t first, n; VkPipelineStageFlagBits stage; } c_query;
typedef struct { int what; VkStencilFaceFlags faces; uint32_t v; } c_stencil;   // what: 0 compare mask, 1 write mask, 2 reference
typedef struct { VkImage im; int ds; VkClearValue v; uint32_t n; VkImageSubresourceRange r[]; } c_cleari;   // vkCmdClearColorImage / vkCmdClearDepthStencilImage
typedef struct { int what; float v[4]; } c_dyn;   // what: 0 blend constants, 1 depth bias (constant factor, clamp, slope factor)
typedef struct { VkBuffer b; VkDeviceSize o; uint32_t count, stride; int indexed; } c_drawind;   // Vk(DrawIndexed)IndirectCommand has the layout of Metal's indirect arguments
typedef struct { VkBuffer dst; VkDeviceSize off, size; uint32_t data; } c_fill;
typedef struct { VkBuffer dst; VkDeviceSize off; uint32_t size; uint8_t data[]; } c_update;
typedef struct { uint32_t x, y, z; VkBuffer b; VkDeviceSize o; } c_dispatch;   // b: VkDispatchIndirectCommand buffer, NULL for direct dispatch
typedef struct { VkImage src, dst; uint32_t n; VkImageResolve r[]; } c_resolve;
typedef struct { VkImage src, dst; VkFilter filter; uint32_t n; VkImageBlit r[]; } c_blit;
typedef struct { VkEvent e; int set; } c_ev;
typedef struct { uint32_t n; VkCommandBuffer cb[]; } c_exec;   // vkCmdExecuteCommands: secondary command buffers, replayed in place
typedef struct { VkQueryPool q; uint32_t first, n; VkBuffer dst; VkDeviceSize off, stride; VkQueryResultFlags fl; } c_qcopy;
typedef struct { uint32_t n, rects; VkClearAttachment attachments[]; } c_cleara;
static void *rec(VkCommandBuffer cb, uint32_t op, size_t sz) {
    size_t need = (sizeof(chdr) + sz + 7) & ~(size_t)7;
    if (cb->n + need > cb->cap) {
        size_t c = cb->cap ? cb->cap * 2 : 4096; while (c < cb->n + need) c *= 2;
        uint8_t *q = realloc(cb->buf, c); if (!q) die("[vk] out of command buffer memory %zu", c); cb->buf = q; cb->cap = c;
    }
    chdr *h = (chdr *)(cb->buf + cb->n); h->op = op; h->size = (uint32_t)need; cb->n += need;
    return h + 1;
}
VK(vkCreateCommandPool, VkResult, VkDevice d, const VkCommandPoolCreateInfo *ci, const VkAllocationCallbacks *a, VkCommandPool *out) {
    (void)d; (void)ci; (void)a; *out = zalloc(sizeof **out); return VK_SUCCESS;
}
static void cb_reset(VkCommandBuffer cb) {
    while (cb->pushes) {
        push_set *push = cb->pushes; cb->pushes = push->next;
        set_release_contents(&push->set); free(push);
    }
    memset(cb->sets, 0, sizeof cb->sets);
    cb->n = 0;
}
static void cb_dispose(VkCommandBuffer cb) {
    cb_reset(cb); free(cb->buf); free(cb);
}
static void cb_free(VkCommandBuffer cb) {
    VkCommandPool p = cb->pool;
    if (cb->prev) cb->prev->next = cb->next; else p->cbs = cb->next;
    if (cb->next) cb->next->prev = cb->prev;
    cb_dispose(cb);
}
VK(vkDestroyCommandPool, void, VkDevice d, VkCommandPool p, const VkAllocationCallbacks *a) {
    (void)d; (void)a;
    if (!p) return;
    for (VkCommandBuffer cb = p->cbs, next; cb; cb = next) {
        next = cb->next;
        cb_dispose(cb);
    }
    free(p);
}
VK(vkResetCommandPool, VkResult, VkDevice d, VkCommandPool p, VkCommandPoolResetFlags f) { (void)d; (void)f; for (VkCommandBuffer c = p->cbs; c; c = c->next) cb_reset(c); return VK_SUCCESS; }
VK(vkAllocateCommandBuffers, VkResult, VkDevice d, const VkCommandBufferAllocateInfo *ai, VkCommandBuffer *out) {
    (void)d;
    (void)ai->level;   // secondary command buffers are recorded alike and replayed where vkCmdExecuteCommands names them
    for (uint32_t i = 0; i < ai->commandBufferCount; i++) {
        VkCommandBuffer cb = zalloc(sizeof *cb); cb->pool = ai->commandPool;
        cb->next = cb->pool->cbs; if (cb->next) cb->next->prev = cb; cb->pool->cbs = cb;
        out[i] = cb;
    }
    return VK_SUCCESS;
}
VK(vkFreeCommandBuffers, void, VkDevice d, VkCommandPool p, uint32_t n, const VkCommandBuffer *cbs) { (void)d; (void)p; for (uint32_t i = 0; i < n; i++) if (cbs[i]) cb_free(cbs[i]); }
VK(vkBeginCommandBuffer, VkResult, VkCommandBuffer cb, const VkCommandBufferBeginInfo *bi) { (void)bi; cb_reset(cb); return VK_SUCCESS; }
VK(vkEndCommandBuffer, VkResult, VkCommandBuffer cb) { (void)cb; return VK_SUCCESS; }
VK(vkResetCommandBuffer, VkResult, VkCommandBuffer cb, VkCommandBufferResetFlags f) { (void)f; cb_reset(cb); return VK_SUCCESS; }
VK(vkCmdBeginRenderPass, void, VkCommandBuffer cb, const VkRenderPassBeginInfo *bi, VkSubpassContents sc) {
    (void)sc; uint32_t nc = umin(bi->clearValueCount, 16);
    c_brp *c = rec(cb, C_BRP, sizeof *c + nc * sizeof(VkClearValue));
    c->rp = bi->renderPass; c->fb = bi->framebuffer; c->area = bi->renderArea; c->nclear = nc;
    if (nc) memcpy(c->clear, bi->pClearValues, nc * sizeof(VkClearValue));
}
VK(vkCmdEndRenderPass, void, VkCommandBuffer cb) { rec(cb, C_ERP, 0); }
static rend_att copy_rend_att(const VkRenderingAttachmentInfo *a) {
    return (rend_att){a->imageView, a->resolveImageView, a->resolveMode, a->loadOp, a->storeOp, a->clearValue};
}
VK(vkCmdBeginRendering, void, VkCommandBuffer cb, const VkRenderingInfo *ri) {
    if (ri->viewMask) RED1("vkCmdBeginRendering multiview (viewMask %#x) not implemented", ri->viewMask);
    if (ri->colorAttachmentCount > 8) RED1("vkCmdBeginRendering with %u color attachments (limit 8)", ri->colorAttachmentCount);
    c_brend *c = rec(cb, C_BREND, sizeof *c);
    memset(c, 0, sizeof *c);
    c->flags = ri->flags; c->area = ri->renderArea; c->layers = umax(1, ri->layerCount);
    c->ncol = umin(ri->colorAttachmentCount, 8);
    for (uint32_t i = 0; i < c->ncol; i++) if (ri->pColorAttachments) c->col[i] = copy_rend_att(&ri->pColorAttachments[i]);
    if (ri->pDepthAttachment && ri->pDepthAttachment->imageView) { c->has_depth = 1; c->depth = copy_rend_att(ri->pDepthAttachment); }
    if (ri->pStencilAttachment && ri->pStencilAttachment->imageView) { c->has_stencil = 1; c->stencil = copy_rend_att(ri->pStencilAttachment); }
}
VK(vkCmdEndRendering, void, VkCommandBuffer cb) { rec(cb, C_ERP, 0); }
static int bind_point(VkPipelineBindPoint bp) {   // 1 compute, 0 graphics, -1 other
    if (bp == VK_PIPELINE_BIND_POINT_COMPUTE) return 1;
    if (bp == VK_PIPELINE_BIND_POINT_GRAPHICS) return 0;
    RED1("pipeline bind point %d not implemented", bp); return -1;
}
VK(vkCmdBindPipeline, void, VkCommandBuffer cb, VkPipelineBindPoint bp, VkPipeline p) {
    int k = bind_point(bp); if (k < 0) return;
    c_pipe *c = rec(cb, C_PIPE, sizeof *c); c->p = p; c->compute = k;
}
static void record_sets(VkCommandBuffer cb, int k, VkPipelineLayout l, uint32_t first, uint32_t n, const VkDescriptorSet *s, uint32_t ndyn, const uint32_t *dyn) {
    if (!n || first >= 8) return;
    n = umin(n, 8 - first);
    c_sets *c = rec(cb, C_SETS, sizeof *c + ndyn * sizeof(uint32_t));
    c->first = first; c->n = n; c->ndyn = ndyn; c->compute = k;
    memcpy(c->s, s, n * sizeof *s); if (ndyn) memcpy(c->dyn, dyn, ndyn * sizeof *dyn);
    if (l) memcpy(c->compat, l->compat, sizeof c->compat); else memset(c->compat, 0, sizeof c->compat);
    recorded_set *sets = cb->sets[k];
    for (uint32_t i = 0; i < first; i++)
        if (sets[i].compat != c->compat[i]) sets[i] = (recorded_set){.compat = c->compat[i]};
    for (uint32_t i = first; i < first + n; i++) {
        if (sets[i].compat && sets[i].compat != c->compat[i])
            for (uint32_t j = i + 1; j < 8; j++) sets[j] = (recorded_set){.compat = c->compat[j]};
        VkDescriptorSet ds = s[i - first];
        sets[i] = (recorded_set){c->compat[i], ds && !ds->pool ? ds : NULL};
    }
}
VK(vkCmdBindDescriptorSets, void, VkCommandBuffer cb, VkPipelineBindPoint bp, VkPipelineLayout l, uint32_t first, uint32_t n, const VkDescriptorSet *s, uint32_t ndyn, const uint32_t *dyn) {
    int k = bind_point(bp);
    if (k >= 0) record_sets(cb, k, l, first, n, s, ndyn, dyn);
}
// Every push records a snapshot. Later writes, and reuse of the guest's VkWriteDescriptorSet storage,
// cannot change what an earlier draw saw. The command buffer owns the snapshots until reset or free.
static VkDescriptorSet record_push_set(VkCommandBuffer cb, VkPipelineBindPoint bp, VkPipelineLayout l, uint32_t i) {
    int k = bind_point(bp);
    if (k < 0 || !l || i >= l->nset) return NULL;
    VkDescriptorSetLayout layout = l->set[i];
    if (!layout || !(layout->flags & VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT_KHR)) {
        RED1("push descriptor: set %u has no push descriptor layout", i); return NULL;
    }
    push_set *push = zalloc(sizeof *push);
    VkDescriptorSet ds = &push->set;
    atomic_fetch_add(&layout->refs, 1);
    ds->L = layout; ds->d = zalloc(umax(1, layout->total) * sizeof *ds->d); ds->gen = ++g_set_gen;
    const recorded_set *prev = &cb->sets[k][i];
    if (prev->pushed && prev->compat == l->compat[i])
        for (uint32_t j = 0; j < layout->total; j++) ds->d[j] = prev->pushed->d[j];
    push->next = cb->pushes; cb->pushes = push;
    record_sets(cb, k, l, i, 1, &ds, 0, NULL);
    return ds;
}
VK(vkCmdPushDescriptorSetKHR, void, VkCommandBuffer cb, VkPipelineBindPoint bp, VkPipelineLayout l, uint32_t i, uint32_t n, const VkWriteDescriptorSet *writes) {
    VkDescriptorSet ds = record_push_set(cb, bp, l, i);
    if (ds) for (uint32_t j = 0; j < n; j++) write_descriptors(ds, &writes[j]);
}
VK(vkCmdPushDescriptorSetWithTemplateKHR, void, VkCommandBuffer cb, VkDescriptorUpdateTemplate t, VkPipelineLayout l, uint32_t i, const void *data) {
    VkDescriptorSet ds = record_push_set(cb, t->bp, l, i);
    if (ds) write_template(ds, t, data);
}
static void rec_vb(VkCommandBuffer cb, uint32_t first, uint32_t n, const VkBuffer *b, const VkDeviceSize *o, const VkDeviceSize *strides) {
    if (!n || first >= 14) return;
    c_vb *c = rec(cb, C_VB, sizeof *c); c->first = first; c->n = umin(n, 14 - first); c->smask = 0;
    memcpy(c->b, b, c->n * sizeof *b); memcpy(c->o, o, c->n * sizeof *o); memset(c->s, 0, sizeof c->s);
    for (uint32_t i = 0; strides && i < c->n; i++) { c->s[i] = strides[i]; c->smask |= 1u << i; }
}
VK(vkCmdBindVertexBuffers, void, VkCommandBuffer cb, uint32_t first, uint32_t n, const VkBuffer *b, const VkDeviceSize *o) {
    rec_vb(cb, first, n, b, o, NULL);
}
// VK_EXT_extended_dynamic_state: Metal's setVertexBuffer:offset:attributeStride:atIndex: takes no byte length, so pSizes is ignored.
VK(vkCmdBindVertexBuffers2EXT, void, VkCommandBuffer cb, uint32_t first, uint32_t n, const VkBuffer *b, const VkDeviceSize *o, const VkDeviceSize *sizes, const VkDeviceSize *strides) {
    (void)sizes; rec_vb(cb, first, n, b, o, strides);
}
VK(vkCmdBindIndexBuffer, void, VkCommandBuffer cb, VkBuffer b, VkDeviceSize o, VkIndexType t) { c_ib *c = rec(cb, C_IB, sizeof *c); c->b = b; c->o = o; c->t = t; }
VK(vkCmdSetViewport, void, VkCommandBuffer cb, uint32_t first, uint32_t n, const VkViewport *v) {
    if (!n || first >= MAX_VIEWPORTS || n > MAX_VIEWPORTS - first) return;
    c_vp *c = rec(cb, C_VP, sizeof *c + n * sizeof *v);
    c->first = first; c->n = n; memcpy(c->v, v, n * sizeof *v);
}
VK(vkCmdSetScissor, void, VkCommandBuffer cb, uint32_t first, uint32_t n, const VkRect2D *r) {
    if (!n || first >= MAX_VIEWPORTS || n > MAX_VIEWPORTS - first) return;
    c_sc *c = rec(cb, C_SC, sizeof *c + n * sizeof *r);
    c->first = first; c->n = n; memcpy(c->r, r, n * sizeof *r);
}
VK(vkCmdSetViewportWithCountEXT, void, VkCommandBuffer cb, uint32_t n, const VkViewport *v) {
    if (!n || !v) return;
    n = umin(n, MAX_VIEWPORTS);
    c_vp *c = rec(cb, C_VPC, sizeof *c + n * sizeof *v);
    c->first = 0; c->n = n; memcpy(c->v, v, n * sizeof *v);
}
VK(vkCmdSetScissorWithCountEXT, void, VkCommandBuffer cb, uint32_t n, const VkRect2D *r) {
    if (!n || !r) return;
    n = umin(n, MAX_VIEWPORTS);
    c_sc *c = rec(cb, C_SCC, sizeof *c + n * sizeof *r);
    c->first = 0; c->n = n; memcpy(c->r, r, n * sizeof *r);
}
static void rec_eds(VkCommandBuffer cb, uint32_t what, uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e) {
    *(c_eds *)rec(cb, C_EDS, sizeof(c_eds)) = (c_eds){what, a, b, c, d, e};
}
VK(vkCmdSetCullModeEXT, void, VkCommandBuffer cb, VkCullModeFlags m) { rec_eds(cb, EDS_CULL, m, 0, 0, 0, 0); }
VK(vkCmdSetFrontFaceEXT, void, VkCommandBuffer cb, VkFrontFace f) { rec_eds(cb, EDS_WIND, (uint32_t)f, 0, 0, 0, 0); }
VK(vkCmdSetPrimitiveTopologyEXT, void, VkCommandBuffer cb, VkPrimitiveTopology t) {
    if (t == VK_PRIMITIVE_TOPOLOGY_TRIANGLE_FAN) g_fan_pipes++;
    rec_eds(cb, EDS_PRIM, (uint32_t)t, 0, 0, 0, 0);
}
VK(vkCmdSetDepthTestEnableEXT, void, VkCommandBuffer cb, VkBool32 e) { rec_eds(cb, EDS_DTEST, e != 0, 0, 0, 0, 0); }
VK(vkCmdSetDepthWriteEnableEXT, void, VkCommandBuffer cb, VkBool32 e) { rec_eds(cb, EDS_DWRITE, e != 0, 0, 0, 0, 0); }
VK(vkCmdSetDepthCompareOpEXT, void, VkCommandBuffer cb, VkCompareOp o) { rec_eds(cb, EDS_DCMP, (uint32_t)o, 0, 0, 0, 0); }
VK(vkCmdSetDepthBoundsTestEnableEXT, void, VkCommandBuffer cb, VkBool32 e) { rec_eds(cb, EDS_DB_EN, e != 0, 0, 0, 0, 0); }
VK(vkCmdSetStencilTestEnableEXT, void, VkCommandBuffer cb, VkBool32 e) { rec_eds(cb, EDS_STEST, e != 0, 0, 0, 0, 0); }
VK(vkCmdSetStencilOpEXT, void, VkCommandBuffer cb, VkStencilFaceFlags f, VkStencilOp fail, VkStencilOp pass, VkStencilOp dfail, VkCompareOp cmp) {
    rec_eds(cb, EDS_SOP, f, (uint32_t)fail, (uint32_t)pass, (uint32_t)dfail, (uint32_t)cmp);
}
// Vulkan 1.3 / 1.4 core names for promoted extended dynamic state and push descriptor commands
VK_ALIAS(vkCmdPushDescriptorSet, vkCmdPushDescriptorSetKHR);
VK_ALIAS(vkCmdPushDescriptorSetWithTemplate, vkCmdPushDescriptorSetWithTemplateKHR);
VK_ALIAS(vkCmdBindVertexBuffers2, vkCmdBindVertexBuffers2EXT);
VK_ALIAS(vkCmdSetViewportWithCount, vkCmdSetViewportWithCountEXT);
VK_ALIAS(vkCmdSetScissorWithCount, vkCmdSetScissorWithCountEXT);
VK_ALIAS(vkCmdSetCullMode, vkCmdSetCullModeEXT);
VK_ALIAS(vkCmdSetFrontFace, vkCmdSetFrontFaceEXT);
VK_ALIAS(vkCmdSetPrimitiveTopology, vkCmdSetPrimitiveTopologyEXT);
VK_ALIAS(vkCmdSetDepthTestEnable, vkCmdSetDepthTestEnableEXT);
VK_ALIAS(vkCmdSetDepthWriteEnable, vkCmdSetDepthWriteEnableEXT);
VK_ALIAS(vkCmdSetDepthCompareOp, vkCmdSetDepthCompareOpEXT);
VK_ALIAS(vkCmdSetDepthBoundsTestEnable, vkCmdSetDepthBoundsTestEnableEXT);
VK_ALIAS(vkCmdSetStencilTestEnable, vkCmdSetStencilTestEnableEXT);
VK_ALIAS(vkCmdSetStencilOp, vkCmdSetStencilOpEXT);
VK(vkCmdDrawIndexed, void, VkCommandBuffer cb, uint32_t count, uint32_t inst, uint32_t first, int32_t voff, uint32_t first_inst) {
    *(c_drawi *)rec(cb, C_DRAWI, sizeof(c_drawi)) = (c_drawi){count, inst, first, voff, first_inst};
}
VK(vkCmdCopyBuffer, void, VkCommandBuffer cb, VkBuffer src, VkBuffer dst, uint32_t n, const VkBufferCopy *r) {
    c_copyb *c = rec(cb, C_COPYB, sizeof *c + n * sizeof *r); c->src = src; c->dst = dst; c->n = n; memcpy(c->r, r, n * sizeof *r);
}
VK(vkCmdCopyBufferToImage, void, VkCommandBuffer cb, VkBuffer src, VkImage dst, VkImageLayout lay, uint32_t n, const VkBufferImageCopy *r) {
    (void)lay; c_copyb2i *c = rec(cb, C_COPYB2I, sizeof *c + n * sizeof *r); c->src = src; c->dst = dst; c->n = n; memcpy(c->r, r, n * sizeof *r);
}
VK(vkCmdDraw, void, VkCommandBuffer cb, uint32_t count, uint32_t inst, uint32_t first, uint32_t first_inst) {
    *(c_draw *)rec(cb, C_DRAW, sizeof(c_draw)) = (c_draw){count, inst, first, first_inst};
}
VK(vkCmdDispatch, void, VkCommandBuffer cb, uint32_t x, uint32_t y, uint32_t z) { *(c_dispatch *)rec(cb, C_DISPATCH, sizeof(c_dispatch)) = (c_dispatch){x, y, z, NULL, 0}; }
VK(vkCmdDispatchIndirect, void, VkCommandBuffer cb, VkBuffer b, VkDeviceSize o) { *(c_dispatch *)rec(cb, C_DISPATCH, sizeof(c_dispatch)) = (c_dispatch){0, 0, 0, b, o}; }
// Metal has no base-workgroup coordinate: report and skip a non-zero base rather than dispatching with wrong global ids.
VK(vkCmdDispatchBase, void, VkCommandBuffer cb, uint32_t bx, uint32_t by, uint32_t bz, uint32_t x, uint32_t y, uint32_t z) {
    if (bx || by || bz) { RED1("dispatch with a base workgroup (%u, %u, %u) not implemented", bx, by, bz); return; }
    h_vkCmdDispatch(cb, x, y, z);
}
VK(vkCmdSetBlendConstants, void, VkCommandBuffer cb, const float c[4]) { c_dyn *x = rec(cb, C_DYN, sizeof *x); x->what = 0; memcpy(x->v, c, 4 * sizeof *c); }
VK(vkCmdSetDepthBias, void, VkCommandBuffer cb, float c, float clamp, float slope) { c_dyn *x = rec(cb, C_DYN, sizeof *x); x->what = 1; x->v[0] = c; x->v[1] = clamp; x->v[2] = slope; x->v[3] = 0; }
VK(vkCmdSetLineWidth, void, VkCommandBuffer cb, float w) { (void)cb; (void)w; }   // Metal draws lines one pixel wide (wideLines is not advertised: the width is 1)
VK(vkCmdSetDepthBounds, void, VkCommandBuffer cb, float lo, float hi) { c_dyn *x = rec(cb, C_DYN, sizeof *x); x->what = 2; x->v[0] = lo; x->v[1] = hi; x->v[2] = x->v[3] = 0; }
VK(vkCmdSetDeviceMask, void, VkCommandBuffer cb, uint32_t m) { (void)cb; if (m != 1) RED1("device mask %#x: there is one device", m); }   // device groups of one device
static void rec_drawind(VkCommandBuffer cb, VkBuffer b, VkDeviceSize o, uint32_t count, uint32_t stride, int indexed) {
    *(c_drawind *)rec(cb, C_DRAWIND, sizeof(c_drawind)) = (c_drawind){b, o, count, stride, indexed};
}
VK(vkCmdDrawIndirect, void, VkCommandBuffer cb, VkBuffer b, VkDeviceSize o, uint32_t count, uint32_t stride) { rec_drawind(cb, b, o, count, stride, 0); }
VK(vkCmdDrawIndexedIndirect, void, VkCommandBuffer cb, VkBuffer b, VkDeviceSize o, uint32_t count, uint32_t stride) { rec_drawind(cb, b, o, count, stride, 1); }
VK(vkCmdFillBuffer, void, VkCommandBuffer cb, VkBuffer dst, VkDeviceSize off, VkDeviceSize size, uint32_t data) { *(c_fill *)rec(cb, C_FILL, sizeof(c_fill)) = (c_fill){dst, off, size, data}; }
VK(vkCmdUpdateBuffer, void, VkCommandBuffer cb, VkBuffer dst, VkDeviceSize off, VkDeviceSize size, const void *data) {   // at most 65536 bytes, by the spec
    if (!(dst->usage & VK_BUFFER_USAGE_TRANSFER_DST_BIT) || !size || size > 65536 || ((off | size) & 3) || off > dst->size || size > dst->size - off) {
        RED1("vkCmdUpdateBuffer destination usage, alignment or range"); return;
    }
    c_update *c = rec(cb, C_UPDATE, sizeof *c + size); c->dst = dst; c->off = off; c->size = (uint32_t)size; memcpy(c->data, data, size);
}
static int transfer_images(VkImage src, VkImageLayout sl, VkImage dst, VkImageLayout dl) {
    return (src->usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT) && (dst->usage & VK_IMAGE_USAGE_TRANSFER_DST_BIT) &&
        (sl == VK_IMAGE_LAYOUT_GENERAL || sl == VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL || sl == VK_IMAGE_LAYOUT_SHARED_PRESENT_KHR) &&
        (dl == VK_IMAGE_LAYOUT_GENERAL || dl == VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL || dl == VK_IMAGE_LAYOUT_SHARED_PRESENT_KHR);
}
VK(vkCmdBlitImage, void, VkCommandBuffer cb, VkImage src, VkImageLayout sl, VkImage dst, VkImageLayout dl, uint32_t n, const VkImageBlit *r, VkFilter f) {
    if (!transfer_images(src, sl, dst, dl) || src->samples != 1 || dst->samples != 1 || (f != VK_FILTER_NEAREST && f != VK_FILTER_LINEAR)) {
        RED1("vkCmdBlitImage usage, layout, sample count or filter"); return;
    }
    c_blit *c = rec(cb, C_BLIT, sizeof *c + n * sizeof *r);
    c->src = src; c->dst = dst; c->filter = f; c->n = n; memcpy(c->r, r, n * sizeof *r);
}
VK(vkCmdResolveImage, void, VkCommandBuffer cb, VkImage src, VkImageLayout sl, VkImage dst, VkImageLayout dl, uint32_t n, const VkImageResolve *r) {
    if (!transfer_images(src, sl, dst, dl) || src->fmt != dst->fmt || src->samples <= 1 || dst->samples != 1) {
        RED1("vkCmdResolveImage usage, layout, format or sample count"); return;
    }
    c_resolve *c = rec(cb, C_RESOLVE, sizeof *c + n * sizeof *r);
    c->src = src; c->dst = dst; c->n = n; memcpy(c->r, r, n * sizeof *r);
}
VK(vkCmdClearAttachments, void, VkCommandBuffer cb, uint32_t n, const VkClearAttachment *a, uint32_t nr, const VkClearRect *r) {
    c_cleara *c = rec(cb, C_CLEARA, sizeof *c + n * sizeof *a + nr * sizeof *r);
    c->n = n; c->rects = nr; memcpy(c->attachments, a, n * sizeof *a); memcpy(c->attachments + n, r, nr * sizeof *r);
}
VK(vkCmdNextSubpass, void, VkCommandBuffer cb, VkSubpassContents sc) { (void)cb; (void)sc; RED1("render passes with several subpasses not implemented: the next subpass draws into the first one's attachments"); }
// Events: one serial queue runs every command in order, so a wait on an event set earlier on the queue is already met; the event's state is for the host to read
VK(vkCreateEvent, VkResult, VkDevice d, const VkEventCreateInfo *ci, const VkAllocationCallbacks *a, VkEvent *out) {
    (void)d; (void)ci; (void)a; VkEvent e = zalloc(sizeof *e); atomic_store(&e->val, FENCE_NONE); *out = e; return VK_SUCCESS;
}
VK(vkDestroyEvent, void, VkDevice d, VkEvent e, const VkAllocationCallbacks *a) { (void)d; (void)a; free(e); }
VK(vkGetEventStatus, VkResult, VkDevice d, VkEvent e) { (void)d; uint64_t v = atomic_load(&e->val); return v != FENCE_NONE && atomic_load(&g_done) >= v ? VK_EVENT_SET : VK_EVENT_RESET; }
VK(vkSetEvent, VkResult, VkDevice d, VkEvent e) { (void)d; atomic_store(&e->val, 0); return VK_SUCCESS; }
VK(vkResetEvent, VkResult, VkDevice d, VkEvent e) { (void)d; atomic_store(&e->val, FENCE_NONE); return VK_SUCCESS; }
VK(vkCmdSetEvent, void, VkCommandBuffer cb, VkEvent e, VkPipelineStageFlags st) { (void)st; *(c_ev *)rec(cb, C_EV, sizeof(c_ev)) = (c_ev){e, 1}; }
VK(vkCmdResetEvent, void, VkCommandBuffer cb, VkEvent e, VkPipelineStageFlags st) { (void)st; *(c_ev *)rec(cb, C_EV, sizeof(c_ev)) = (c_ev){e, 0}; }
VK(vkCmdWaitEvents, void, VkCommandBuffer cb, uint32_t n, const VkEvent *e, VkPipelineStageFlags s, VkPipelineStageFlags d, uint32_t nm, const VkMemoryBarrier *m,
   uint32_t nb, const VkBufferMemoryBarrier *b, uint32_t ni, const VkImageMemoryBarrier *i) {
    (void)cb; (void)n; (void)e; (void)s; (void)d; (void)nm; (void)m; (void)nb; (void)b; (void)ni; (void)i;
}
VK(vkCmdExecuteCommands, void, VkCommandBuffer cb, uint32_t n, const VkCommandBuffer *cbs) {
    c_exec *c = rec(cb, C_EXEC, sizeof *c + n * sizeof *cbs); c->n = n; memcpy(c->cb, cbs, n * sizeof *cbs);
    memset(cb->sets, 0, sizeof cb->sets);   // a secondary has independent descriptor state
}
// Query results copied into a buffer are written when the submit completes (the pools' results are the CPU's): the CPU sees them after the submit's fence, a later GPU command
// of the same submit does not
VK(vkCmdCopyQueryPoolResults, void, VkCommandBuffer cb, VkQueryPool q, uint32_t first, uint32_t n, VkBuffer dst, VkDeviceSize off, VkDeviceSize stride, VkQueryResultFlags fl) {
    if (!n) return;
    uint32_t word = fl & VK_QUERY_RESULT_64_BIT ? 8 : 4;
    uint32_t row = word * (fl & VK_QUERY_RESULT_WITH_AVAILABILITY_BIT ? 2 : 1);
    if (first > q->n || n > q->n - first || !(dst->usage & VK_BUFFER_USAGE_TRANSFER_DST_BIT) || (off % word) || off > dst->size || row > dst->size - off ||
        (n > 1 && (stride < row || (stride % word) || stride > (dst->size - off - row) / (n - 1)))) {
        RED1("query copy range, destination usage or alignment"); return;
    }
    *(c_qcopy *)rec(cb, C_QCOPY, sizeof(c_qcopy)) = (c_qcopy){q, first, n, dst, off, stride, fl};
}
VK(vkCmdPushConstants, void, VkCommandBuffer cb, VkPipelineLayout l, VkShaderStageFlags st, uint32_t off, uint32_t size, const void *v) {
    (void)l;
    if (off >= 256 || size > 256 - off) { RED1("push constant out of range: offset %u length %u", off, size); return; }
    c_push *c = rec(cb, C_PUSH, sizeof *c + size); c->off = off; c->size = size; c->stages = st; memcpy(c->data, v, size);
}
VK(vkCmdCopyImage, void, VkCommandBuffer cb, VkImage src, VkImageLayout sl, VkImage dst, VkImageLayout dl, uint32_t n, const VkImageCopy *r) {
    (void)sl; (void)dl; c_copyi *c = rec(cb, C_COPYI, sizeof *c + n * sizeof *r); c->src = src; c->dst = dst; c->n = n; memcpy(c->r, r, n * sizeof *r);
}
static void rec_stencil(VkCommandBuffer cb, int what, VkStencilFaceFlags faces, uint32_t v) { *(c_stencil *)rec(cb, C_STENCIL, sizeof(c_stencil)) = (c_stencil){what, faces, v}; }
VK(vkCmdSetStencilCompareMask, void, VkCommandBuffer cb, VkStencilFaceFlags f, uint32_t v) { rec_stencil(cb, 0, f, v); }
VK(vkCmdSetStencilWriteMask, void, VkCommandBuffer cb, VkStencilFaceFlags f, uint32_t v) { rec_stencil(cb, 1, f, v); }
VK(vkCmdSetStencilReference, void, VkCommandBuffer cb, VkStencilFaceFlags f, uint32_t v) { rec_stencil(cb, 2, f, v); }
static void rec_clear(VkCommandBuffer cb, VkImage im, int ds, const VkClearValue *v, uint32_t n, const VkImageSubresourceRange *r) {
    c_cleari *c = rec(cb, C_CLEARI, sizeof *c + n * sizeof *r); c->im = im; c->ds = ds; c->v = *v; c->n = n; memcpy(c->r, r, n * sizeof *r);
}
VK(vkCmdClearColorImage, void, VkCommandBuffer cb, VkImage im, VkImageLayout lay, const VkClearColorValue *col, uint32_t n, const VkImageSubresourceRange *r) {
    (void)lay; VkClearValue v; v.color = *col; rec_clear(cb, im, 0, &v, n, r);
}
VK(vkCmdClearDepthStencilImage, void, VkCommandBuffer cb, VkImage im, VkImageLayout lay, const VkClearDepthStencilValue *dsv, uint32_t n, const VkImageSubresourceRange *r) {
    (void)lay; VkClearValue v; v.depthStencil = *dsv; rec_clear(cb, im, 1, &v, n, r);
}
VK(vkCmdCopyImageToBuffer, void, VkCommandBuffer cb, VkImage src, VkImageLayout lay, VkBuffer dst, uint32_t n, const VkBufferImageCopy *r) {
    (void)lay; c_copyi2b *c = rec(cb, C_COPYI2B, sizeof *c + n * sizeof *r); c->src = src; c->dst = dst; c->n = n; memcpy(c->r, r, n * sizeof *r);
}
VK(vkCmdResetQueryPool, void, VkCommandBuffer cb, VkQueryPool q, uint32_t first, uint32_t n) { *(c_query *)rec(cb, C_QRESET, sizeof(c_query)) = (c_query){q, first, n, 0}; }
VK(vkCmdWriteTimestamp, void, VkCommandBuffer cb, VkPipelineStageFlagBits st, VkQueryPool q, uint32_t i) { *(c_query *)rec(cb, C_QTS, sizeof(c_query)) = (c_query){q, i, 1, st}; }
VK(vkCmdBeginQuery, void, VkCommandBuffer cb, VkQueryPool q, uint32_t i, VkQueryControlFlags f) { (void)f; *(c_query *)rec(cb, C_QBEGIN, sizeof(c_query)) = (c_query){q, i, 1, 0}; }
VK(vkCmdEndQuery, void, VkCommandBuffer cb, VkQueryPool q, uint32_t i) { *(c_query *)rec(cb, C_QEND, sizeof(c_query)) = (c_query){q, i, 1, 0}; }
// Barriers order nothing here: one serial queue, and Metal tracks hazards between the passes and blits it encodes
VK(vkCmdPipelineBarrier, void, VkCommandBuffer cb, VkPipelineStageFlags s, VkPipelineStageFlags d, VkDependencyFlags f, uint32_t nm, const VkMemoryBarrier *m,
   uint32_t nb, const VkBufferMemoryBarrier *b, uint32_t ni, const VkImageMemoryBarrier *i) {
    (void)cb; (void)s; (void)d; (void)f; (void)nm; (void)m; (void)nb; (void)b; (void)ni; (void)i;
}

VK(vkCmdPipelineBarrier2, void, VkCommandBuffer cb, const VkDependencyInfo *i) {
    // The layer uses one queue and tracked Metal resources. Close the encoder at the dependency so the next one sees the previous writes.
    if (i->memoryBarrierCount || i->bufferMemoryBarrierCount || i->imageMemoryBarrierCount) rec(cb, C_BARRIER, 0);
}
VK(vkCmdSetEvent2, void, VkCommandBuffer cb, VkEvent e, const VkDependencyInfo *di) { (void)di; h_vkCmdSetEvent(cb, e, 0); }
VK(vkCmdResetEvent2, void, VkCommandBuffer cb, VkEvent e, VkPipelineStageFlags2 st) { (void)st; h_vkCmdResetEvent(cb, e, 0); }
VK(vkCmdWaitEvents2, void, VkCommandBuffer cb, uint32_t n, const VkEvent *e, const VkDependencyInfo *di) { (void)cb; (void)n; (void)e; (void)di; }
VK(vkCmdWriteTimestamp2, void, VkCommandBuffer cb, VkPipelineStageFlags2 st, VkQueryPool q, uint32_t i) {
    VkPipelineStageFlagBits s1 = (st == VK_PIPELINE_STAGE_2_TOP_OF_PIPE_BIT || st == VK_PIPELINE_STAGE_2_NONE)
        ? VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT : VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT;
    h_vkCmdWriteTimestamp(cb, s1, q, i);
}
VK(vkCmdCopyBuffer2, void, VkCommandBuffer cb, const VkCopyBufferInfo2 *ci) {
    VkBufferCopy stk[16], *r = ci->regionCount <= 16 ? stk : zalloc(ci->regionCount * sizeof *r);
    for (uint32_t i = 0; i < ci->regionCount; i++) r[i] = (VkBufferCopy){ci->pRegions[i].srcOffset, ci->pRegions[i].dstOffset, ci->pRegions[i].size};
    h_vkCmdCopyBuffer(cb, ci->srcBuffer, ci->dstBuffer, ci->regionCount, r);
    if (r != stk) free(r);
}
VK(vkCmdCopyImage2, void, VkCommandBuffer cb, const VkCopyImageInfo2 *ci) {
    VkImageCopy stk[16], *r = ci->regionCount <= 16 ? stk : zalloc(ci->regionCount * sizeof *r);
    for (uint32_t i = 0; i < ci->regionCount; i++) {
        const VkImageCopy2 *p = &ci->pRegions[i];
        r[i] = (VkImageCopy){p->srcSubresource, p->srcOffset, p->dstSubresource, p->dstOffset, p->extent};
    }
    h_vkCmdCopyImage(cb, ci->srcImage, ci->srcImageLayout, ci->dstImage, ci->dstImageLayout, ci->regionCount, r);
    if (r != stk) free(r);
}
VK(vkCmdCopyBufferToImage2, void, VkCommandBuffer cb, const VkCopyBufferToImageInfo2 *ci) {
    VkBufferImageCopy stk[16], *r = ci->regionCount <= 16 ? stk : zalloc(ci->regionCount * sizeof *r);
    for (uint32_t i = 0; i < ci->regionCount; i++) {
        const VkBufferImageCopy2 *p = &ci->pRegions[i];
        r[i] = (VkBufferImageCopy){p->bufferOffset, p->bufferRowLength, p->bufferImageHeight, p->imageSubresource, p->imageOffset, p->imageExtent};
    }
    h_vkCmdCopyBufferToImage(cb, ci->srcBuffer, ci->dstImage, ci->dstImageLayout, ci->regionCount, r);
    if (r != stk) free(r);
}
VK(vkCmdCopyImageToBuffer2, void, VkCommandBuffer cb, const VkCopyImageToBufferInfo2 *ci) {
    VkBufferImageCopy stk[16], *r = ci->regionCount <= 16 ? stk : zalloc(ci->regionCount * sizeof *r);
    for (uint32_t i = 0; i < ci->regionCount; i++) {
        const VkBufferImageCopy2 *p = &ci->pRegions[i];
        r[i] = (VkBufferImageCopy){p->bufferOffset, p->bufferRowLength, p->bufferImageHeight, p->imageSubresource, p->imageOffset, p->imageExtent};
    }
    h_vkCmdCopyImageToBuffer(cb, ci->srcImage, ci->srcImageLayout, ci->dstBuffer, ci->regionCount, r);
    if (r != stk) free(r);
}
VK(vkCmdBlitImage2, void, VkCommandBuffer cb, const VkBlitImageInfo2 *ci) {
    VkImageBlit stk[16], *r = ci->regionCount <= 16 ? stk : zalloc(ci->regionCount * sizeof *r);
    for (uint32_t i = 0; i < ci->regionCount; i++) {
        const VkImageBlit2 *p = &ci->pRegions[i];
        r[i] = (VkImageBlit){p->srcSubresource, {p->srcOffsets[0], p->srcOffsets[1]}, p->dstSubresource, {p->dstOffsets[0], p->dstOffsets[1]}};
    }
    h_vkCmdBlitImage(cb, ci->srcImage, ci->srcImageLayout, ci->dstImage, ci->dstImageLayout, ci->regionCount, r, ci->filter);
    if (r != stk) free(r);
}
VK(vkCmdResolveImage2, void, VkCommandBuffer cb, const VkResolveImageInfo2 *ci) {
    VkImageResolve stk[16], *r = ci->regionCount <= 16 ? stk : zalloc(ci->regionCount * sizeof *r);
    for (uint32_t i = 0; i < ci->regionCount; i++) {
        const VkImageResolve2 *p = &ci->pRegions[i];
        r[i] = (VkImageResolve){p->srcSubresource, p->srcOffset, p->dstSubresource, p->dstOffset, p->extent};
    }
    h_vkCmdResolveImage(cb, ci->srcImage, ci->srcImageLayout, ci->dstImage, ci->dstImageLayout, ci->regionCount, r);
    if (r != stk) free(r);
}

// ---------- Command buffers: replay at submit ----------
// Each render encoder counting an occlusion query gets a slot in the submit's visibility buffer,
// and each timestamp marker gets a slot in the submit's MTLCounterSampleBuffer.
// Apply the writes in replay order on Metal completion, including starts and timestamps.
enum { QW_OCC = 0, QW_START = 1, QW_TS = 2, QW_TS_FALLBACK = 3 };
typedef struct { VkQueryPool q; uint32_t idx; uint32_t slot; uint8_t kind; } query_write;
typedef struct {
    uint64_t v;
    id<MTLBuffer> vis; uint32_t nvis, cap;
    id<MTLCounterSampleBuffer> ts_buf; uint32_t nts, ts_cap, ts_seg_start;
    uint32_t nwrites, write_cap; query_write *writes;
} subq_t;
typedef struct { uint64_t offset; uint32_t count, isz, restart, inst; int32_t base; uint32_t first_inst; } fan_p;   // vk_fan.metal's Fan
typedef struct { const void *cmd; uint64_t at; VkBuffer ib; fan_p p; } fan_job;   // an indexed fan converted ahead (fan_prepare): its arguments at s->fan_out + at, its indices 32 bytes on
typedef struct {
    id<MTLCommandBuffer> cb; id<MTLRenderCommandEncoder> re; id<MTLBlitCommandEncoder> be; id<MTLComputeCommandEncoder> ce;
    const chdr *cmd; const uint8_t *cmd_end;   // the command being replayed and the end of its command buffer (fan_prepare scans ahead)
    id<MTLBuffer> fan_out; fan_job *fj; uint32_t nfj, fjcap, fji; const void *fan_from, *fan_to;   // the indexed fans of the current stretch of the pass, and the commands its scan covered
    VkPipeline pipe, applied, cpipe; uint32_t rt_w, rt_h, rt_layers;   // cpipe: the compute pipeline bound
    id<MTLDepthStencilState> cur_dss;
    struct { VkDescriptorSet s; uint64_t compat; uint32_t dyn[16]; } set[8], cset[8];   // graphics and compute bind points have separate sets
    VkBuffer vb[14]; VkDeviceSize vbo[14]; VkDeviceSize vbs[14]; uint32_t vb_smask;
    VkBuffer ib; VkDeviceSize ibo; MTLIndexType it; uint32_t isz;
    VkViewport vp[MAX_VIEWPORTS]; VkRect2D sc[MAX_VIEWPORTS]; uint32_t have_vp, have_sc, vp_n, sc_n; int vp_dirty, sc_dirty;
    uint8_t pc[ST_COUNT][256];   // push writes can address the same bytes independently by shader stage
    subq_t *sq;
    // The current render pass: its descriptor (attachments created with deferred store actions) and the store actions it ends with; cut = its encoder was ended
    // for a copy or dispatch in the middle of the pass and is resumed (loading the attachments) at the next draw
    MTLRenderPassDescriptor *rpd; const fmt_t *rt_color[8]; MTLStoreAction st_col[8], st_d, st_s; int cut;
    VkRect2D rp_area; id<MTLTexture> rp_res[8];   // deferred partial resolves until final end_rp
    // Consecutive passes on the same attachments share an encoder (join_rp). held: the pass has ended and its encoder waits for the next command; joined: the encoder holds
    // more than one pass, whose targets are rt_root, and join_chk: its next draw is checked against them whatever is bound; stored: a draw in it could write a buffer or image
    int held, joined, join_chk, stored; __unsafe_unretained id<MTLTexture> rt_root[10]; uint32_t nroot;
    VkQueryPool aq; uint32_t aq_first;   // the occlusion query running (occ_start)
    uint32_t sdyn[3][2]; int sdyn_set[3], s_dirty;   // dynamic stencil compare mask / write mask / reference, front and back (C_STENCIL)
    float blend[4], bias[3], db[2], db_cur[2]; int have_blend, have_bias, have_db, db_live, d_dirty;   // dynamic blend constants, depth bias and depth bounds (C_DYN); db_live/db_cur: encoder's active bounds
    // VK_EXT_extended_dynamic_state live state on the command buffer (C_EDS)
    VkCullModeFlags cull; MTLWinding wind; MTLPrimitiveType dyn_prim; int dyn_fan;
    int dtest, dwrite, db_en, stest; MTLCompareFunction dcmp; VkStencilOpState sop[2];
    int have_cull, have_wind, have_prim, have_dtest, have_dwrite, have_dcmp, have_db_en, have_stest, have_sop[2], eds_dirty;
    uint64_t enc_id;   // the render or compute encoder's number (g_enc_id), for argument-buffer residency
    // Per-encoder dirty tracking so unchanged state/VBs/descriptors/push-constants are not re-bound on every draw
    uint32_t vb_dirty, res_dirty, pc_dirty;
    int enc_cull, enc_wind, enc_fill, enc_clip;
} rs_t;
typedef __typeof__(((rs_t *)0)->set[0]) replay_set;
static inline void re_state_reset(rs_t *s) {
    s->applied = NULL; s->cur_dss = nil; s->vp_dirty = s->sc_dirty = 1; s->db_live = 0;
    s->vb_dirty = 0x3fffu; s->res_dirty = ~0u; s->pc_dirty = ~0u;
    s->enc_cull = s->enc_wind = s->enc_fill = s->enc_clip = -1;
    s->joined = s->join_chk = s->stored = 0;
}
// Reusable ring of shared staging slabs for transient push-descriptor argument buffers and small buffer updates (under g_qmu).
enum { VK_ARENA_N = 64, VK_ARENA_SLAB = 256u << 10 };
static struct { __strong id<MTLBuffer> buf; size_t used; uint64_t serial; } g_vk_arena[VK_ARENA_N];
static int g_vk_arena_cur = -1;
static id<MTLBuffer> vk_arena_alloc(uint64_t serial, size_t n, NSUInteger *off) {
    size_t align = (n + 255u) & ~(size_t)255u;
    if (align < 256u) align = 256u;
    if (g_vk_arena_cur >= 0) {
        __typeof__(g_vk_arena[0]) *a = &g_vk_arena[g_vk_arena_cur];
        if (a->buf && a->used + align <= a->buf.length) {
            *off = a->used; a->used += align; a->serial = serial; return a->buf;
        }
    }
    uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
    int k = -1;
    for (int i = 0; i < VK_ARENA_N; i++) {
        if (!g_vk_arena[i].buf || g_vk_arena[i].serial <= done) { k = i; break; }
    }
    size_t sz = align > VK_ARENA_SLAB ? align : VK_ARENA_SLAB;
    if (k >= 0 && g_vk_arena[k].buf && g_vk_arena[k].buf.length >= sz) {
        g_vk_arena[k].used = align; g_vk_arena[k].serial = serial; g_vk_arena_cur = k; *off = 0; return g_vk_arena[k].buf;
    }
    id<MTLBuffer> b = [g_dev newBufferWithLength:sz options:MTLResourceStorageModeShared];
    if (!b) return nil;
    if (k >= 0) { g_vk_arena[k].buf = b; g_vk_arena[k].used = align; g_vk_arena[k].serial = serial; g_vk_arena_cur = k; }
    *off = 0; return b;
}
static uint64_t g_enc_id;   // under g_qmu: numbers the render and compute encoders replay creates (rs_t.enc_id)
static void end_blit(rs_t *s) { if (s->be) { [s->be endEncoding]; s->be = nil; } }
static void fan_prepare(rs_t *s, const chdr *h);
static void split_submit(rs_t *s);
static void wait_done(uint64_t v);
static void end_comp(rs_t *s) { if (s->ce) { [s->ce endEncoding]; s->ce = nil; } }
static MTLStoreAction keep(MTLStoreAction a) { return a == MTLStoreActionMultisampleResolve || a == MTLStoreActionStoreAndMultisampleResolve ? MTLStoreActionStoreAndMultisampleResolve : MTLStoreActionStore; }
static int clip_rect(VkRect2D r, uint32_t w, uint32_t h, MTLScissorRect *out) {
    int64_t x0 = r.offset.x > 0 ? r.offset.x : 0, y0 = r.offset.y > 0 ? r.offset.y : 0;
    int64_t x1 = (int64_t)r.offset.x + r.extent.width, y1 = (int64_t)r.offset.y + r.extent.height;
    if (x1 > (int64_t)w) x1 = w;
    if (y1 > (int64_t)h) y1 = h;
    if (x1 <= x0 || y1 <= y0) return 0;
    *out = (MTLScissorRect){(NSUInteger)x0, (NSUInteger)y0, (NSUInteger)(x1 - x0), (NSUInteger)(y1 - y0)};
    return 1;
}
static int rect_covers_tex(VkRect2D area, id<MTLTexture> t, NSUInteger level) {
    if (!t) return 1;
    uint32_t w = (uint32_t)MAX(t.width >> level, 1u), h = (uint32_t)MAX(t.height >> level, 1u);
    return area.offset.x <= 0 && area.offset.y <= 0 &&
           (int64_t)area.offset.x + area.extent.width >= (int64_t)w &&
           (int64_t)area.offset.y + area.extent.height >= (int64_t)h;
}
// final: the pass's own store actions; otherwise everything is stored, to be loaded again when the pass resumes, and resolved: with no draw after the interruption no
// other encoder is opened, so this one is the pass's last
static void end_rp(rs_t *s, int final) {
    MTLRenderPassDescriptor *d = s->rpd;
    if (s->re) {
        for (int i = 0; i < 8; i++) if (d.colorAttachments[i].texture) [s->re setColorStoreAction:final ? s->st_col[i] : keep(s->st_col[i]) atIndex:i];
        if (d.depthAttachment.texture) [s->re setDepthStoreAction:final ? s->st_d : keep(s->st_d)];
        if (d.stencilAttachment.texture) [s->re setStencilStoreAction:final ? s->st_s : MTLStoreActionStore];
        [s->re endEncoding]; s->re = nil;
    }
    if (!final || !d) return;
    for (int i = 0; i < 8; i++) {
        id<MTLTexture> dst = s->rp_res[i];
        if (!dst) continue;
        s->rp_res[i] = nil;
        MTLRenderPassColorAttachmentDescriptor *src = d.colorAttachments[i];
        if (!src.texture) continue;
        uint32_t aw = (uint32_t)MAX(src.texture.width >> src.level, 1u), ah = (uint32_t)MAX(src.texture.height >> src.level, 1u);
        MTLScissorRect clip;
        if (!clip_rect(s->rp_area, umin(aw, (uint32_t)dst.width), umin(ah, (uint32_t)dst.height), &clip)) continue;
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:src.texture.pixelFormat width:aw height:ah mipmapped:NO];
        td.storageMode = MTLStorageModePrivate; td.usage = MTLTextureUsageRenderTarget;
        id<MTLTexture> temp = [g_dev newTextureWithDescriptor:td];
        if (!temp) { RED1("cannot allocate partial render pass resolve texture"); continue; }
        for (uint32_t layer = 0; layer < s->rt_layers; layer++) {
            MTLRenderPassDescriptor *rd = [MTLRenderPassDescriptor renderPassDescriptor];
            MTLRenderPassColorAttachmentDescriptor *rc = rd.colorAttachments[0];
            rc.texture = src.texture; rc.level = src.level; rc.slice = src.slice + layer;
            rc.resolveTexture = temp; rc.resolveLevel = 0; rc.resolveSlice = 0;
            rc.loadAction = MTLLoadActionLoad; rc.storeAction = MTLStoreActionStoreAndMultisampleResolve;
            [[s->cb renderCommandEncoderWithDescriptor:rd] endEncoding];
            id<MTLBlitCommandEncoder> be = [s->cb blitCommandEncoder];
            [be copyFromTexture:temp sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(clip.x, clip.y, 0)
                     sourceSize:MTLSizeMake(clip.width, clip.height, 1)
                      toTexture:dst destinationSlice:layer destinationLevel:0
              destinationOrigin:MTLOriginMake(clip.x, clip.y, 0)];
            [be endEncoding];
        }
    }
}
// A copy inside a render pass, which NVIDIA's driver runs: Super Mario Galaxy copies from its EFB in the middle of a pass (vkCmdCopyImage). The encoder ends here and
// the pass resumes at its next draw (resume_rp); without that, the rest of the pass's draws were dropped
static id<MTLBlitCommandEncoder> blit(rs_t *s, uint32_t op) {
    if (s->re) { static int n; if (n++ < 3) OLOG("copy inside a render pass (command %u): the pass is split and the next draw continues it", op); end_rp(s, 0); s->cut = 1; }
    end_comp(s);
    if (!s->be) s->be = [s->cb blitCommandEncoder];
    return s->be;
}
// The occlusion query running counts the render encoder there is, each from a slot of its own in the submit's visibility buffer. It may have begun outside a render pass (Vulkan lets a query span
// from before a pass to after it: Super Mario 3D All-Stars' Sunshine, Hagi's GX) and a pass's encoder may be split for a copy: every encoder started while it runs gets a slot
static void query_record(subq_t *s, VkQueryPool pool, uint32_t idx, uint32_t slot, uint8_t kind) {
    if (s->nwrites == s->write_cap) {
        uint32_t cap = s->write_cap ? 2 * s->write_cap : 16;
        query_write *next = realloc(s->writes, cap * sizeof *next);
        if (!next) die("[vk] out of memory for query writes");
        s->writes = next; s->write_cap = cap;
    }
    s->writes[s->nwrites++] = (query_write){pool, idx, slot, kind};
}
static void occ_start(rs_t *s) {
    subq_t *q = s->sq; if (!s->aq || !s->re) return;
    if (q->nvis == q->cap) { RED1("occlusion query: more encoders than the visibility buffer has slots"); return; }
    query_record(q, s->aq, s->aq_first, q->nvis, QW_OCC);
    [s->re setVisibilityResultMode:MTLVisibilityResultModeCounting offset:q->nvis * 8]; q->nvis++;
}
static void load_rp(rs_t *s) {
    end_blit(s); end_comp(s);
    MTLRenderPassDescriptor *d = s->rpd;
    for (int i = 0; i < 8; i++) if (d.colorAttachments[i].texture) d.colorAttachments[i].loadAction = MTLLoadActionLoad;
    if (d.depthAttachment.texture) d.depthAttachment.loadAction = MTLLoadActionLoad;
    if (d.stencilAttachment.texture) d.stencilAttachment.loadAction = MTLLoadActionLoad;
}
static void reopen_rp(rs_t *s) {
    fan_prepare(s, s->cmd);
    s->re = [s->cb renderCommandEncoderWithDescriptor:s->rpd]; s->cut = 0; g_n_resume++; s->enc_id = ++g_enc_id;
    re_state_reset(s);
    occ_start(s);
}
static void resume_rp(rs_t *s) { load_rp(s); reopen_rp(s); }

// An attachment opened with LOAD_OP_DONT_CARE is loaded, colour, depth and stencil alike: Vulkan leaves its contents undefined, the Switch's driver does no colour discard
// at render-pass begin or end (the macro it runs there is a no-op) and for depth and stencil only drops the ZCULL hints, so they survive there, and games read them.
// Re:ZERO's pfx pass blends its effects layer over the copy the pass before wrote into the same image, both opened with DONT_CARE; a DontCare load starts Apple's tiles
// empty, and the 3D world came out black. Its particle pass reopens the half-res depth with DONT_CARE and STORE, draws nothing, and the pfx pass samples that depth: a
// DontCare load stores whatever the tiles held (t_vk_dontcare; docs/reference/rendering.md, "Attachments opened with LOAD_OP_DONT_CARE")
static void clear_attachment_rects(rs_t *s, const VkClearAttachment *a, const VkClearRect *rects, uint32_t n);
static MTLStoreAction store_a(VkAttachmentStoreOp o) { return o == VK_ATTACHMENT_STORE_OP_DONT_CARE ? MTLStoreActionDontCare : MTLStoreActionStore; }
// Consecutive render passes on the same attachments, each loading what the one before stored, are drawn in one encoder. Kingdom Hearts II draws each effect as a pass of its own,
// one draw on the full-screen multisampled colour and depth, 100 to 300 times a frame: with an encoder each, a tile GPU loads and stores both targets every time (issue 1026).
// At its end a pass that could go on this way is held: its encoder stays open over the commands that only set state (sets_state). Any other command ends it with the pass's own
// store actions, and so does a pass that does not match. What a later pass could read of an earlier one ends the encoder first: resolves and copies are such commands, a
// draw that samples one of the targets splits it (samples_target), and a pass whose shaders can write buffers or images neither joins an earlier encoder nor is held for a later
// one, because Metal orders those writes between encoders only. A running occlusion query keeps an encoder per pass
static id<MTLTexture> tex_root(id<MTLTexture> t) { for (id<MTLTexture> p; (p = t.parentTexture);) t = p; return t; }
static int same_target(id<MTLTexture> a, id<MTLTexture> b) {   // two views of the same level and layer in the same format are one target
    if (a == b) return 1;
    return a && b && tex_root(a) == tex_root(b) && a.pixelFormat == b.pixelFormat && a.textureType == b.textureType &&
           a.parentRelativeLevel == b.parentRelativeLevel && a.parentRelativeSlice == b.parentRelativeSlice;
}
static int pipe_stores(VkPipeline p) {
    if (p->stores) return p->stores == 2;
    const shinfo *st[] = {p->vs, p->tc, p->te, p->gs, p->fs}; int yes = 0;
    for (size_t k = 0; k < sizeof st / sizeof *st && !yes; k++)
        for (int i = 0; st[k] && i < st[k]->nres && !yes; i++) {
            const shres *r = &st[k]->res[i];
            if (!r->kind || !strchr("btcBT", r->kind)) continue;
            VkDescriptorSetLayout L = r->set < p->nset ? p->set[r->set] : NULL; int bi = L && r->binding < 128 ? L->idx[r->binding] : -1;
            VkDescriptorType t = bi < 0 ? VK_DESCRIPTOR_TYPE_STORAGE_BUFFER : L->b[bi].type;   // not in the layout: taken as one it can write
            yes = t == VK_DESCRIPTOR_TYPE_STORAGE_BUFFER || t == VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC || t == VK_DESCRIPTOR_TYPE_STORAGE_IMAGE ||
                  t == VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER;
        }
    p->stores = yes ? 2 : 1; return yes;
}
static int sets_state(uint32_t op) {   // commands that only change what the next draw uses
    switch (op) {
        case C_PIPE: case C_SETS: case C_VB: case C_IB: case C_VP: case C_SC: case C_VPC: case C_SCC: case C_PUSH: case C_STENCIL: case C_DYN: case C_EDS: return 1;
    }
    return 0;
}
static int hold_rp(rs_t *s) {
    static int on = -1; if (on < 0) { const char *e = getenv("DM_VK_PASS_JOIN"); on = !e || atoi(e) != 0; }
    MTLRenderPassDescriptor *d = s->rpd;
    if (!on || !s->re || s->stored || s->aq || s->rt_layers != 1 || d.depthAttachment.resolveTexture) return 0;
    for (int i = 0; i < 8; i++) if (s->rp_res[i] || d.colorAttachments[i].resolveTexture) return 0;
    return 1;
}
static void finish_rp(rs_t *s) { end_rp(s, 1); s->cut = 0; s->rpd = nil; s->held = 0; }
static int join_rp(rs_t *s, const c_brp *c) {
    VkRenderPass rp = c->rp; VkFramebuffer fb = c->fb; MTLRenderPassDescriptor *d = s->rpd;
    uint32_t w = fb->w, h = fb->h, n = 0; id<MTLTexture> root[10];
    MTLStoreAction col[8], sd = s->st_d, ss = s->st_s;
    if (fb->layers != 1) return 0;
    for (uint32_t i = 0; i < 8; i++) {
        int a = i < rp->ncol ? rp->col[i] : -1; id<MTLTexture> t = a >= 0 && (uint32_t)a < fb->n ? fb->v[a]->tex : nil, o = d.colorAttachments[i].texture;
        col[i] = s->st_col[i];
        if (!t && !o) continue;
        if (!t || !o || !same_target(t, o)) return 0;
        const ratt *at = &rp->att[a];
        if (at->load == VK_ATTACHMENT_LOAD_OP_CLEAR || rp->res[i] >= 0 || fmt_of(at->fmt) != s->rt_color[i]) return 0;
        w = umin(w, (uint32_t)t.width); h = umin(h, (uint32_t)t.height);
        col[i] = rect_covers_tex(c->area, t, 0) ? store_a(at->store) : MTLStoreActionStore;
        root[n++] = tex_root(t);
    }
    int a = rp->depth; const ratt *at = a >= 0 && (uint32_t)a < fb->n ? &rp->att[a] : NULL; const fmt_t *f = at ? fmt_of(at->fmt) : NULL;
    id<MTLTexture> t = at ? fb->v[a]->tex : nil, od = d.depthAttachment.texture, os = d.stencilAttachment.texture;
    int has_d = f && fmt_has_depth(f), has_s = f && fmt_has_stencil(f);
    if (has_d != (od != nil) || has_s != (os != nil)) return 0;
    if ((has_d && (at->load == VK_ATTACHMENT_LOAD_OP_CLEAR || !same_target(t, od))) || (has_s && (at->sload == VK_ATTACHMENT_LOAD_OP_CLEAR || !same_target(t, os)))) return 0;
    if (t) {
        w = umin(w, (uint32_t)t.width); h = umin(h, (uint32_t)t.height);
        int full = rect_covers_tex(c->area, t, 0);
        sd = full ? store_a(at->store) : MTLStoreActionStore; ss = full ? store_a(at->sstore) : MTLStoreActionStore;
        root[n++] = tex_root(t);
    }
    if (!n || w != s->rt_w || h != s->rt_h) return 0;
    for (uint32_t i = 0; i < n; i++) if (root[i].buffer) return 0;   // a linear image: shaders can also read its memory as a buffer
    for (uint32_t i = 0; i < n; i++) s->rt_root[i] = root[i];
    memcpy(s->st_col, col, sizeof col); s->st_d = sd; s->st_s = ss;
    s->nroot = n; s->rp_area = c->area; s->joined = s->join_chk = 1; g_n_join++;
    return 1;
}
static VkDescriptorSet shader_set(const replay_set *sets, VkPipeline p, uint32_t i) {
    if (i >= 8) return NULL;
    VkDescriptorSet ds = sets[i].s;
    if (ds && !ds->pool && (!p || sets[i].compat != p->compat[i])) return NULL;
    return ds;
}
// Whether the next draw samples a target of the joined encoder: it must read what the earlier passes stored, which is still in the encoder's tiles
static int samples_target(rs_t *s, VkPipeline p) {
    const shinfo *st[] = {p->vs, p->tc, p->te, p->gs, p->fs}; uint32_t looked = 0;
    for (size_t k = 0; k < sizeof st / sizeof *st; k++)
        for (int i = 0; st[k] && i < st[k]->nres; i++) {
            const shres *r = &st[k]->res[i];
            if (!r->kind || !strchr("tcT", r->kind)) continue;
            VkDescriptorSet ds = shader_set(s->set, p, r->set); int bi = ds && r->binding < 128 ? ds->L->idx[r->binding] : -1;
            if (bi < 0) continue;
            const lbind *lb = &ds->L->b[bi]; uint32_t n = umin(r->count, lb->count);
            if ((looked += n) > 256) return 1;   // a large array: not worth looking through for each draw
            for (uint32_t j = 0; j < n; j++) {
                id<MTLTexture> t = ds->d[lb->base + j].tex; if (!t) continue;
                t = tex_root(t);
                for (uint32_t m = 0; m < s->nroot; m++) if (s->rt_root[m] == t) return 1;
            }
        }
    return 0;
}
static void begin_rp(rs_t *s, const c_brp *c) {
    if (s->held) { s->held = 0; if (join_rp(s, c)) return; }
    end_blit(s); end_comp(s);
    end_rp(s, 1); s->cut = 0;
    for (int i = 0; i < 8; i++) s->rp_res[i] = nil;
    s->rp_area = c->area;
    VkRenderPass rp = c->rp; VkFramebuffer fb = c->fb;
    MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
    uint32_t w = fb->w, h = fb->h;
    VkClearAttachment pclears[9]; uint32_t npclear = 0;
    for (uint32_t i = 0; i < rp->ncol; i++) {
        int a = rp->col[i]; if (a < 0 || (uint32_t)a >= fb->n) continue;
        const ratt *at = &rp->att[a]; MTLRenderPassColorAttachmentDescriptor *ca = d.colorAttachments[i];
        ca.texture = fb->v[a]->tex; w = umin(w, (uint32_t)ca.texture.width); h = umin(h, (uint32_t)ca.texture.height);
        int full_c = fb->layers == 1 && rect_covers_tex(c->area, ca.texture, ca.level);
        s->rt_color[i] = fmt_of(at->fmt);
        if (at->load == VK_ATTACHMENT_LOAD_OP_CLEAR && (uint32_t)a < c->nclear) {
            if (full_c) { ca.loadAction = MTLLoadActionClear; ca.clearColor = fmt_clear_color(s->rt_color[i], &c->clear[a].color); }
            else { ca.loadAction = MTLLoadActionLoad; pclears[npclear++] = (VkClearAttachment){.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT, .colorAttachment = i, .clearValue.color = c->clear[a].color}; }
        } else {
            ca.loadAction = MTLLoadActionLoad;
        }
        // Preserve pixels outside renderArea when store op is DONT_CARE.
        s->st_col[i] = full_c ? store_a(at->store) : MTLStoreActionStore;
        ca.storeAction = MTLStoreActionUnknown;
        int r = rp->res[i];
        if (r >= 0 && (uint32_t)r < fb->n) {
            id<MTLTexture> rt = fb->v[r]->tex;
            if (full_c && rect_covers_tex(c->area, rt, 0)) {
                ca.resolveTexture = rt;
                s->st_col[i] = at->store == VK_ATTACHMENT_STORE_OP_DONT_CARE ? MTLStoreActionMultisampleResolve : MTLStoreActionStoreAndMultisampleResolve;
            } else {
                s->st_col[i] = MTLStoreActionStore;
                s->rp_res[i] = rt;
            }
        }
    }
    if (rp->depth >= 0 && (uint32_t)rp->depth < fb->n) {
        int a = rp->depth; const ratt *at = &rp->att[a]; const fmt_t *f = fmt_of(at->fmt); id<MTLTexture> t = fb->v[a]->tex;
        w = umin(w, (uint32_t)t.width); h = umin(h, (uint32_t)t.height);
        int full_ds = fb->layers == 1 && rect_covers_tex(c->area, t, 0);
        VkImageAspectFlags ds_partial = 0;
        if (fmt_has_depth(f)) {
            if (at->load == VK_ATTACHMENT_LOAD_OP_CLEAR && (uint32_t)a < c->nclear) {
                if (full_ds) { d.depthAttachment.loadAction = MTLLoadActionClear; d.depthAttachment.clearDepth = c->clear[a].depthStencil.depth; }
                else { d.depthAttachment.loadAction = MTLLoadActionLoad; ds_partial |= VK_IMAGE_ASPECT_DEPTH_BIT; }
            } else {
                d.depthAttachment.loadAction = MTLLoadActionLoad;
            }
            d.depthAttachment.texture = t; s->st_d = full_ds ? store_a(at->store) : MTLStoreActionStore; d.depthAttachment.storeAction = MTLStoreActionUnknown;
        }
        if (fmt_has_stencil(f)) {
            if (at->sload == VK_ATTACHMENT_LOAD_OP_CLEAR && (uint32_t)a < c->nclear) {
                if (full_ds) { d.stencilAttachment.loadAction = MTLLoadActionClear; d.stencilAttachment.clearStencil = c->clear[a].depthStencil.stencil; }
                else { d.stencilAttachment.loadAction = MTLLoadActionLoad; ds_partial |= VK_IMAGE_ASPECT_STENCIL_BIT; }
            } else {
                d.stencilAttachment.loadAction = MTLLoadActionLoad;
            }
            d.stencilAttachment.texture = t; s->st_s = full_ds ? store_a(at->sstore) : MTLStoreActionStore; d.stencilAttachment.storeAction = MTLStoreActionUnknown;
        }
        if (ds_partial) pclears[npclear++] = (VkClearAttachment){.aspectMask = ds_partial, .clearValue.depthStencil = c->clear[a].depthStencil};
    }
    if (!rp->ncol && rp->depth < 0) { d.renderTargetWidth = fb->w; d.renderTargetHeight = fb->h; d.defaultRasterSampleCount = 1; }
    if (s->sq->vis) {
        d.visibilityResultBuffer = s->sq->vis;
        d.visibilityResultType = MTLVisibilityResultTypeAccumulate;   // Reset clears earlier encoders' slots too; the submit initialized this buffer to zero
    }
    s->rpd = d; s->rt_w = w; s->rt_h = h; s->rt_layers = fb->layers;
    if (npclear) {
        VkClearRect r = {c->area, 0, fb->layers};
        for (uint32_t i = 0; i < npclear; i++) clear_attachment_rects(s, &pclears[i], &r, 1);
    }
    fan_prepare(s, (const chdr *)((const uint8_t *)s->cmd + s->cmd->size));
    s->re = [s->cb renderCommandEncoderWithDescriptor:d]; s->enc_id = ++g_enc_id;
    // Dynamic viewport and scissor persist across render passes within a command buffer, as in Vulkan; the render target's size stands in only until the game sets them.
    // Resetting them at every pass drew Super Mario Galaxy's handheld UI 1.5x too big: it sets a 1280x720 viewport once and then draws through several passes into its 1920x1080 swapchain
    re_state_reset(s);
    g_n_pass++;
    occ_start(s);
}
static void begin_rend(rs_t *s, const c_brend *c) {
    end_blit(s); end_comp(s);
    end_rp(s, 1); s->cut = 0;
    for (int i = 0; i < 8; i++) { s->rp_res[i] = nil; s->rt_color[i] = NULL; }
    s->rp_area = c->area;
    MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
    int resuming = (c->flags & VK_RENDERING_RESUMING_BIT) != 0;
    int suspending = (c->flags & VK_RENDERING_SUSPENDING_BIT) != 0;
    uint32_t w = UINT32_MAX, h = UINT32_MAX; int any_att = 0;
    VkClearAttachment pclears[10]; uint32_t npclear = 0;
    for (uint32_t i = 0; i < c->ncol; i++) {
        const rend_att *at = &c->col[i];
        if (!at->view || !at->view->tex) continue;
        any_att = 1;
        MTLRenderPassColorAttachmentDescriptor *ca = d.colorAttachments[i];
        ca.texture = at->view->tex; w = umin(w, (uint32_t)ca.texture.width); h = umin(h, (uint32_t)ca.texture.height);
        int full_c = c->layers == 1 && rect_covers_tex(c->area, ca.texture, ca.level);
        s->rt_color[i] = fmt_of(at->view->fmt);
        if (!resuming && at->load == VK_ATTACHMENT_LOAD_OP_CLEAR) {
            if (full_c) { ca.loadAction = MTLLoadActionClear; ca.clearColor = fmt_clear_color(s->rt_color[i], &at->clear.color); }
            else { ca.loadAction = MTLLoadActionLoad; pclears[npclear++] = (VkClearAttachment){.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT, .colorAttachment = i, .clearValue.color = at->clear.color}; }
        } else {
            ca.loadAction = MTLLoadActionLoad;
        }
        s->st_col[i] = (!suspending && full_c) ? store_a(at->store) : MTLStoreActionStore;
        ca.storeAction = MTLStoreActionUnknown;
        if (at->resolve_mode != VK_RESOLVE_MODE_NONE && at->resolve && at->resolve->tex) {
            id<MTLTexture> rt = at->resolve->tex;
            if (!suspending && full_c && rect_covers_tex(c->area, rt, 0)) {
                ca.resolveTexture = rt;
                s->st_col[i] = at->store == VK_ATTACHMENT_STORE_OP_DONT_CARE ? MTLStoreActionMultisampleResolve : MTLStoreActionStoreAndMultisampleResolve;
            } else if (!suspending) {
                s->st_col[i] = MTLStoreActionStore;
                s->rp_res[i] = rt;
            }
        }
    }
    if (c->has_depth && c->depth.view && c->depth.view->tex) {
        const rend_att *at = &c->depth; const fmt_t *f = fmt_of(at->view->fmt); id<MTLTexture> t = at->view->tex;
        if (fmt_has_depth(f)) {
            any_att = 1; w = umin(w, (uint32_t)t.width); h = umin(h, (uint32_t)t.height);
            int full_d = c->layers == 1 && rect_covers_tex(c->area, t, 0);
            if (!resuming && at->load == VK_ATTACHMENT_LOAD_OP_CLEAR) {
                if (full_d) { d.depthAttachment.loadAction = MTLLoadActionClear; d.depthAttachment.clearDepth = at->clear.depthStencil.depth; }
                else { d.depthAttachment.loadAction = MTLLoadActionLoad; pclears[npclear++] = (VkClearAttachment){.aspectMask = VK_IMAGE_ASPECT_DEPTH_BIT, .clearValue.depthStencil = at->clear.depthStencil}; }
            } else {
                d.depthAttachment.loadAction = MTLLoadActionLoad;
            }
            d.depthAttachment.texture = t; s->st_d = (!suspending && full_d) ? store_a(at->store) : MTLStoreActionStore; d.depthAttachment.storeAction = MTLStoreActionUnknown;
            if (at->resolve_mode != VK_RESOLVE_MODE_NONE && at->resolve && at->resolve->tex) {
                if (!suspending && full_d && rect_covers_tex(c->area, at->resolve->tex, 0)) {
                    d.depthAttachment.resolveTexture = at->resolve->tex;
                    d.depthAttachment.depthResolveFilter = at->resolve_mode == VK_RESOLVE_MODE_MIN_BIT ? MTLMultisampleDepthResolveFilterMin :
                        at->resolve_mode == VK_RESOLVE_MODE_MAX_BIT ? MTLMultisampleDepthResolveFilterMax : MTLMultisampleDepthResolveFilterSample0;
                    s->st_d = at->store == VK_ATTACHMENT_STORE_OP_DONT_CARE ? MTLStoreActionMultisampleResolve : MTLStoreActionStoreAndMultisampleResolve;
                } else if (!suspending) RED1("partial dynamic rendering depth resolve not implemented");
            }
        }
    }
    if (c->has_stencil && c->stencil.view && c->stencil.view->tex) {
        const rend_att *at = &c->stencil; const fmt_t *f = fmt_of(at->view->fmt); id<MTLTexture> t = at->view->tex;
        if (t.pixelFormat == MTLPixelFormatX32_Stencil8) {
            if (c->has_depth && c->depth.view && c->depth.view->img == at->view->img && c->depth.view->tex) t = c->depth.view->tex;
            else if (at->view->img && at->view->img->tex) t = at->view->img->tex;
        }
        if (fmt_has_stencil(f)) {
            any_att = 1; w = umin(w, (uint32_t)t.width); h = umin(h, (uint32_t)t.height);
            int full_s = c->layers == 1 && rect_covers_tex(c->area, t, 0);
            if (!resuming && at->load == VK_ATTACHMENT_LOAD_OP_CLEAR) {
                if (full_s) { d.stencilAttachment.loadAction = MTLLoadActionClear; d.stencilAttachment.clearStencil = at->clear.depthStencil.stencil; }
                else { d.stencilAttachment.loadAction = MTLLoadActionLoad; pclears[npclear++] = (VkClearAttachment){.aspectMask = VK_IMAGE_ASPECT_STENCIL_BIT, .clearValue.depthStencil = at->clear.depthStencil}; }
            } else {
                d.stencilAttachment.loadAction = MTLLoadActionLoad;
            }
            d.stencilAttachment.texture = t; s->st_s = (!suspending && full_s) ? store_a(at->store) : MTLStoreActionStore; d.stencilAttachment.storeAction = MTLStoreActionUnknown;
            if (at->resolve_mode != VK_RESOLVE_MODE_NONE && at->resolve && at->resolve->tex && !suspending)
                RED1("dynamic rendering stencil resolve not implemented");
        }
    }
    if (!any_att) {
        w = umax(1, (uint32_t)MAX(0, c->area.offset.x) + c->area.extent.width);
        h = umax(1, (uint32_t)MAX(0, c->area.offset.y) + c->area.extent.height);
        d.renderTargetWidth = w; d.renderTargetHeight = h; d.defaultRasterSampleCount = 1;
    }
    if (c->layers > 1) d.renderTargetArrayLength = c->layers;
    if (s->sq->vis) {
        d.visibilityResultBuffer = s->sq->vis;
        d.visibilityResultType = MTLVisibilityResultTypeAccumulate;
    }
    s->rpd = d; s->rt_w = w; s->rt_h = h; s->rt_layers = c->layers;
    if (npclear) {
        VkClearRect r = {c->area, 0, c->layers};
        for (uint32_t i = 0; i < npclear; i++) clear_attachment_rects(s, &pclears[i], &r, 1);
    }
    fan_prepare(s, (const chdr *)((const uint8_t *)s->cmd + s->cmd->size));
    s->re = [s->cb renderCommandEncoderWithDescriptor:d]; s->enc_id = ++g_enc_id;
    re_state_reset(s);
    g_n_pass++;
    occ_start(s);
}
// Bind the resources a shader's table row lists, for one stage (ST_*)
static void put_buf(rs_t *s, int st, id<MTLBuffer> b, NSUInteger off, NSUInteger i) {
    if (compute_encoder_stage(st)) [s->ce setBuffer:b offset:off atIndex:i];
    else if (st == ST_FRAG) [s->re setFragmentBuffer:b offset:off atIndex:i];
    else if (st == ST_GEOM) [s->re setMeshBuffer:b offset:off atIndex:i];
    else [s->re setVertexBuffer:b offset:off atIndex:i];
}
static void put_tex(rs_t *s, int st, id<MTLTexture> t, NSUInteger i) {
    if (compute_encoder_stage(st)) [s->ce setTexture:t atIndex:i];
    else if (st == ST_FRAG) [s->re setFragmentTexture:t atIndex:i];
    else if (st == ST_GEOM) [s->re setMeshTexture:t atIndex:i];
    else [s->re setVertexTexture:t atIndex:i];
}
static void put_smp(rs_t *s, int st, id<MTLSamplerState> m, NSUInteger i) {
    if (compute_encoder_stage(st)) [s->ce setSamplerState:m atIndex:i];
    else if (st == ST_FRAG) [s->re setFragmentSamplerState:m atIndex:i];
    else if (st == ST_GEOM) [s->re setMeshSamplerState:m atIndex:i];
    else [s->re setVertexSamplerState:m atIndex:i];
}
static void bind_res(rs_t *s, VkPipeline p, const shinfo *si, int st) {
    if (!si) return;
    __typeof__(s->set[0]) *sets = st == ST_COMP ? s->cset : s->set;
    for (int i = 0; i < si->nres; i++) {
        const shres *r = &si->res[i];
        if (!strchr("ubtcs", r->kind) || !r->kind) continue;   // p: bind_push; argument buffers (upper case, o, q): bind_args
        VkDescriptorSet ds = shader_set(sets, p, r->set);
        if (!ds) { RED1("shader %s: set %u is not bound", si->key, r->set); continue; }
        const VkDescriptorSetLayout L = ds->L; int bi = r->binding < 128 ? L->idx[r->binding] : -1;
        if (bi < 0 || !L->b[bi].count) {
            char have[256] = ""; size_t o = 0;
            for (uint32_t k = 0; k < L->n && o + 8 < sizeof have; k++) o += snprintf(have + o, sizeof have - o, " %u", L->b[k].binding);
            const VkDescriptorSetLayout PL = r->set < p->nset ? p->set[r->set] : NULL;
            RED1("shader %s: %u.%u is not in the bound set's layout %p (it has:%s); the pipeline layout's set %u is %p%s", si->key, r->set, r->binding, (void *)L, have, r->set, (void *)PL,
                 PL && r->binding < 128 && PL->idx[r->binding] >= 0 ? ", which has this binding: the set was not rebound with the pipeline" : "");
            continue;
        }
        const lbind *lb = &L->b[bi]; uint32_t n = umin(r->count, lb->count);
        for (uint32_t k = 0; k < n; k++) {
            const desc_t *e = &ds->d[lb->base + k]; NSUInteger slot = r->slot + k;
            switch (r->kind) {
                case 'u': case 'b': {
                    if (!e->buf) { RED1("shader %s: buffer %u.%u[%u] is empty", si->key, r->set, r->binding, k); break; }
                    VkDeviceSize off = e->off; if (lb->dyn >= 0 && lb->dyn + k < 16) off += sets[r->set].dyn[lb->dyn + k];
                    put_buf(s, st, e->buf, off, slot);
                    break;
                }
                case 't': case 'c':
                    if (!e->tex) { RED1("shader %s: texture %u.%u[%u] is empty", si->key, r->set, r->binding, k); break; }
                    put_tex(s, st, e->tex, slot);
                    if (r->kind == 'c' && e->smp) put_smp(s, st, e->smp.state, slot);
                    break;
                case 's':
                    if (!e->smp || !e->smp.state) { RED1("shader %s: sampler %u.%u[%u] is empty", si->key, r->set, r->binding, k); break; }
                    put_smp(s, st, e->smp.state, slot);
                    break;
            }
        }
    }
}
static void bind_push(rs_t *s, VkPipeline p, const shinfo *si, int st) {   // the push-constant block (kind p): the whole range of the pipeline layout, at least 16 bytes
    if (!si) return;
    for (int i = 0; i < si->nres; i++) {
        if (si->res[i].kind != 'p') continue;
        uint32_t n = (umax(p->pc_size, 16) + 15) & ~15u; NSUInteger slot = si->res[i].slot;
        if (compute_encoder_stage(st)) [s->ce setBytes:s->pc[st] length:n atIndex:slot];
        else if (st == ST_FRAG) [s->re setFragmentBytes:s->pc[st] length:n atIndex:slot];
        else if (st == ST_GEOM) [s->re setMeshBytes:s->pc[st] length:n atIndex:slot];
        else [s->re setVertexBytes:s->pc[st] length:n atIndex:slot];
    }
}
static inline void ab_res_add(__unsafe_unretained id<MTLResource> **arr, uint32_t *n, uint32_t *cap, __unsafe_unretained id<MTLResource> r) {
    if (!r) return;
    __unsafe_unretained id<MTLResource> *p = *arr;
    for (uint32_t i = 0; i < *n; i++) if (p[i] == r) return;
    if (*n == *cap) {
        uint32_t nc = *cap ? *cap * 2u : 16u;
        void *np = realloc(p, nc * sizeof *p);
        if (!np) die("[vk] out of memory");
        p = (__unsafe_unretained id<MTLResource> *)np;
        *arr = p; *cap = nc;
    }
    p[(*n)++] = r;
}
static int ab_encode_ex(rs_t *s, abuf_t *a, VkDescriptorSet ds, const shinfo *si, uint64_t gen) {
    NSUInteger len = umax(16, (uint32_t)a->enc.encodedLength);
    if (s && !ds->pool) {
        a->buf = vk_arena_alloc(s->sq->v, len, &a->buf_off);
        a->buf_serial = s->sq->v;
    } else {
        a->buf = [g_dev newBufferWithLength:len options:MTLResourceStorageModeShared];
        a->buf_off = 0;
        a->buf_serial = 0;
    }
    if (!a->buf) {
        a->s = NULL; a->gen = 0; a->buf_serial = 0; a->nro = a->nrw = 0; a->keep = nil;
        RED1("cannot allocate an argument buffer for shader %s", si->key); return 0;
    }
    [a->enc setArgumentBuffer:a->buf offset:a->buf_off];
    a->nro = 0; a->nrw = 0;
    __unsafe_unretained id smp_stack[64];
    __unsafe_unretained id *smps = smp_stack;
    uint32_t nsmp = 0, smp_cap = 64;
    const struct VkDescriptorSetLayout_T *L = ds->L;
    for (int i = 0; i < si->nres; i++) {
        const shres *r = &si->res[i]; if (!is_arg(r->kind) || r->slot != a->slot) continue;
        int bi = r->binding < 128 ? L->idx[r->binding] : -1;
        if (bi < 0 || !L->b[bi].count) { RED1("shader %s: argument buffer member %u.%u is not in the bound set's layout", si->key, r->set, r->binding); continue; }
        const lbind *lb = &L->b[bi]; uint32_t n = umin(r->count, lb->count);
        for (uint32_t k = 0; k < n; k++) {
            const desc_t *e = &ds->d[lb->base + k]; NSUInteger aid = r->arg_id + k;
            switch (r->kind) {
                case 'T':
                    [a->enc setTexture:e->tex atIndex:aid];
                    if (e->tex) {
                        if (e->tex.usage & MTLTextureUsageShaderWrite) ab_res_add(&a->rw, &a->nrw, &a->rw_cap, e->tex);
                        else ab_res_add(&a->ro, &a->nro, &a->ro_cap, e->tex);
                    }
                    break;
                case 'S': {
                    id<MTLSamplerState> state = e->smp ? [e->smp argumentSampler] : nil;
                    if (e->smp && !state) {
                        if (smps != smp_stack) free(smps);
                        a->s = NULL; a->gen = 0; a->buf = nil; a->buf_serial = 0; a->nro = a->nrw = 0; a->keep = nil;
                        return 0;
                    }
                    [a->enc setSamplerState:state atIndex:aid];
                    if (e->smp) {
                        int dup = 0;
                        for (uint32_t j = 0; j < nsmp; j++) if (smps[j] == e->smp) { dup = 1; break; }
                        if (!dup) {
                            if (nsmp == smp_cap) {
                                uint32_t nc = smp_cap * 2u;
                                __unsafe_unretained id *ns = (__unsafe_unretained id *)malloc(nc * sizeof *ns);
                                if (!ns) die("[vk] out of memory");
                                memcpy(ns, smps, nsmp * sizeof *ns);
                                if (smps != smp_stack) free(smps);
                                smps = ns; smp_cap = nc;
                            }
                            smps[nsmp++] = e->smp;
                        }
                    }
                    break;
                }
                default:
                    [a->enc setBuffer:e->buf offset:e->off atIndex:aid];
                    if (e->buf) {
                        if (r->kind == 'B') ab_res_add(&a->rw, &a->nrw, &a->rw_cap, e->buf);
                        else ab_res_add(&a->ro, &a->nro, &a->ro_cap, e->buf);
                    }
                    break;   // U, B: the dynamic offset is added in the shader
            }
        }
    }
    uint32_t total = a->nro + a->nrw + nsmp;
    if (total) {
        NSMutableArray *keep = [NSMutableArray arrayWithCapacity:total];
        for (uint32_t i = 0; i < a->nro; i++) [keep addObject:a->ro[i]];
        for (uint32_t i = 0; i < a->nrw; i++) [keep addObject:a->rw[i]];
        for (uint32_t i = 0; i < nsmp; i++) [keep addObject:smps[i]];
        a->keep = keep;
    } else {
        a->keep = nil;
    }
    if (smps != smp_stack) free(smps);
    a->s = ds; a->gen = gen; a->enc_id = 0; return 1;
}
static int ab_encode(abuf_t *a, VkDescriptorSet ds, const shinfo *si, uint64_t gen) {
    return ab_encode_ex(NULL, a, ds, si, gen);
}
static int bind_args(rs_t *s, VkPipeline p, const shinfo *si, int st) {   // a stage's argument buffers and the dynamic offsets of the buffers in them
    if (!si || !p->nab[st]) return 1;
    __typeof__(s->set[0]) *sets = st == ST_COMP ? s->cset : s->set;
    for (int k = 0; k < p->nab[st]; k++) {
        abuf_t *a = &p->ab[st][k]; VkDescriptorSet ds = shader_set(sets, p, a->set);
        if (!ds) { RED1("shader %s: set %u (an argument buffer) is not bound", si->key, a->set); return 0; }
        // Use the same generation for the cache lookup and re-encoding. A new generation invalidates the cached
        // argument buffer when descriptors change or an allocation reuses a set address.
        uint64_t gen = ds->gen;
        if ((a->s != ds || a->gen != gen || !a->buf || (a->buf_serial && a->buf_serial != s->sq->v)) && !ab_encode_ex(s, a, ds, si, gen)) return 0;
        put_buf(s, st, a->buf, a->buf_off, a->slot);
        if (a->enc_id == s->enc_id) continue;
        a->enc_id = s->enc_id;
        if (compute_encoder_stage(st)) {
            if (a->nro) [s->ce useResources:a->ro count:a->nro usage:MTLResourceUsageRead];
            if (a->nrw) [s->ce useResources:a->rw count:a->nrw usage:MTLResourceUsageRead | MTLResourceUsageWrite];
        } else {
            MTLRenderStages rs = st == ST_FRAG ? MTLRenderStageFragment : st == ST_GEOM ? MTLRenderStageMesh : MTLRenderStageVertex;
            if (a->nro) [s->re useResources:a->ro count:a->nro usage:MTLResourceUsageRead stages:rs];
            if (a->nrw) [s->re useResources:a->rw count:a->nrw usage:MTLResourceUsageRead | MTLResourceUsageWrite stages:rs];
        }
    }
    uint32_t off[32] = {0}; int q = -1, n = 0;
    for (int i = 0; i < si->nres; i++) {
        const shres *r = &si->res[i];
        if (r->kind == 'q') { q = r->slot; continue; }
        if (r->kind != 'o' || r->slot >= 32) continue;
        VkDescriptorSet ds = r->set < 8 ? sets[r->set].s : NULL; int bi = ds && r->binding < 128 ? ds->L->idx[r->binding] : -1;
        if (bi >= 0 && ds->L->b[bi].dyn >= 0 && ds->L->b[bi].dyn < 16) off[r->slot] = sets[r->set].dyn[ds->L->b[bi].dyn];
        if (r->slot + 1 > n) n = r->slot + 1;
    }
    if (q >= 0) {
        NSUInteger len = ((NSUInteger)umax(4, n * 4) + 15) & ~(NSUInteger)15;
        if (compute_encoder_stage(st)) [s->ce setBytes:off length:len atIndex:q];
        else if (st == ST_FRAG) [s->re setFragmentBytes:off length:len atIndex:q];
        else if (st == ST_GEOM) [s->re setMeshBytes:off length:len atIndex:q];
        else [s->re setVertexBytes:off length:len atIndex:q];
    }
    return 1;
}
static MTLScissorRect metal_scissor(VkRect2D r, uint32_t w, uint32_t h) {
    // Metal requires the scissor to lie inside the render target.
    int64_t x1 = (int64_t)r.offset.x + r.extent.width, y1 = (int64_t)r.offset.y + r.extent.height;
    x1 = x1 < 0 ? 0 : x1 > w ? w : x1;
    y1 = y1 < 0 ? 0 : y1 > h ? h : y1;
    int64_t x0 = r.offset.x < 0 ? 0 : r.offset.x > x1 ? x1 : r.offset.x;
    int64_t y0 = r.offset.y < 0 ? 0 : r.offset.y > y1 ? y1 : r.offset.y;
    return (MTLScissorRect){(NSUInteger)x0, (NSUInteger)y0, (NSUInteger)(x1 - x0), (NSUInteger)(y1 - y0)};
}
static MTLPrimitiveType draw_prim(const rs_t *s, int *fan) {
    VkPipeline p = s->pipe;
    if ((p->eds & EDS_PRIM) && s->have_prim) { *fan = s->dyn_fan; return s->dyn_prim; }
    *fan = p->fan; return p->prim;
}
static void apply_viewports(rs_t *s, VkPipeline p) {
    uint32_t max_vp = max_viewports();
    if (s->vp_dirty) {
        uint32_t n = (p->eds & EDS_VP_COUNT) && s->vp_n ? umin(s->vp_n, max_vp) : p->nviewport;
        MTLViewport v[MAX_VIEWPORTS];
        const MTLViewport *vp = p->vp;
        if (!vp) {
            MTLViewport full = {0, 0, s->rt_w, s->rt_h, 0, 1};
            for (uint32_t i = 0; i < n; i++) v[i] = s->have_vp >> i & 1 ? vp_of(&s->vp[i]) : full;
            vp = v;
        }
        if (n == 1) [s->re setViewport:vp[0]]; else [s->re setViewports:vp count:n];
        s->vp_dirty = 0;
    }
    if (s->sc_dirty) {
        uint32_t n = (p->eds & EDS_SC_COUNT) && s->sc_n ? umin(s->sc_n, max_vp) : p->nviewport;
        MTLScissorRect rects[MAX_VIEWPORTS];
        VkRect2D full = {{0, 0}, {s->rt_w, s->rt_h}};
        for (uint32_t i = 0; i < n; i++) {
            VkRect2D r = p->sc ? p->sc[i] : s->have_sc >> i & 1 ? s->sc[i] : full;
            rects[i] = metal_scissor(r, s->rt_w, s->rt_h);
        }
        if (n == 1) [s->re setScissorRect:rects[0]]; else [s->re setScissorRects:rects count:n];
        s->sc_dirty = 0;
    }
}
static int vert_stage_of(VkPipeline p) { return p->geom ? ST_GEOM : p->input_points ? ST_TESS_EVAL : ST_VERT; }   // the stage its render pipeline takes vertices from
static int pre_draw(rs_t *s) {
    if (!s->re && s->cut) resume_rp(s);
    VkPipeline p = s->pipe; id<MTLRenderCommandEncoder> re = s->re;
    if (!re) { RED1("draw outside a render pass"); return 0; }
    if (!p) return 0;
    if (!p->pso) {   // a pipeline Metal did not build (a shader missing from the library, or refused): its draws are skipped, and each such pipeline is named once
        g_n_skip++;
        if (!p->told) { p->told = 1; LOG("[vk] [RED] draws skipped: the pipeline of shaders %s was not built", p->keys[0] ? p->keys : "(none)"); }
        return 0;
    }
    if (p->logic) { static uint64_t n; if (!n++) LOG("[vk] [RED] logic op %d not implemented: the pipeline draws with its shader's colour", p->logic); if (!(n % 1000)) LOG("[vk] logic op draws so far: %llu", (unsigned long long)n); }
    int cull_both = (p->eds & EDS_CULL) && s->have_cull ? s->cull == VK_CULL_MODE_FRONT_AND_BACK : p->cull_both;
    int dummy_fan = 0; MTLPrimitiveType prim = draw_prim(s, &dummy_fan);
    int draws_tris = p->geom ? p->gs->geom_out_prim == 3 : (prim == MTLPrimitiveTypeTriangle || prim == MTLPrimitiveTypeTriangleStrip);
    if (cull_both && draws_tris) return 0;
    int db_en = p->db_ok && ((p->eds & EDS_DB_EN) ? (s->have_db_en && s->db_en) : p->db_en);
    int dbk = DBND_OFF; float dbb[2] = {0, 1};
    if (db_en) {
        if (p->dyn_db) { if (s->have_db) dbk = dbnd_resolve(1, s->db[0], s->db[1], dbb); }
        else { dbk = p->dbk; dbb[0] = p->db[0]; dbb[1] = p->db[1]; }
    }
    if (dbk == DBND_EMPTY && mtl_depth_bounds_hw()) return 0;   // bounds no stored depth meets: nothing passes, and Metal refuses them (nvn_dbnd.h); drawn where the GPU has no test, as before
    if (s->joined && (s->join_chk || s->applied != p || (s->res_dirty & (1u << vert_stage_of(p) | 1u << ST_FRAG)))) {
        s->join_chk = 0;
        if (pipe_stores(p) || samples_target(s, p)) {
            end_rp(s, 0); s->cut = 1; resume_rp(s);
            re = s->re; if (!re) return 0;
        }
    }
    if (s->applied != p) {
        [re setRenderPipelineState:p->pso];
        if (!p->dyn_smask && !(p->eds & EDS_DSS_MASK)) {
            id<MTLDepthStencilState> dss = p->dss ? p->dss : g_dss_off;
            if (s->cur_dss != dss) { [re setDepthStencilState:dss]; s->cur_dss = dss; }
        }
        if (s->enc_fill != (int)p->fill) { [re setTriangleFillMode:p->fill]; s->enc_fill = (int)p->fill; }
        if (s->enc_clip != (int)p->clip) { [re setDepthClipMode:p->clip]; s->enc_clip = (int)p->clip; }
        [re setDepthBias:p->bias ? p->bias_c : 0 slopeScale:p->bias ? p->bias_s : 0 clamp:p->bias ? p->bias_cl : 0];
        [re setBlendColorRed:p->blend[0] green:p->blend[1] blue:p->blend[2] alpha:p->blend[3]];
        s->d_dirty = 1; s->s_dirty = 1; s->eds_dirty = 1;
        if (!p->dyn_sref) [re setStencilFrontReferenceValue:p->sref_f backReferenceValue:p->sref_b];
        VkPipeline old = s->applied;
        if (!old || old->nviewport != p->nviewport || ((old->eds ^ p->eds) & (EDS_VP_COUNT | EDS_SC_COUNT))) s->vp_dirty = s->sc_dirty = 1;
        else {
            if (old->vp != p->vp && (!old->vp || !p->vp || memcmp(old->vp, p->vp, p->nviewport * sizeof *p->vp))) s->vp_dirty = 1;
            if (old->sc || p->sc) s->sc_dirty = 1;
        }
        s->res_dirty = ~0u; s->pc_dirty = ~0u; s->stored |= pipe_stores(p);
        if (!old || old->vb_mask != p->vb_mask || ((old->eds ^ p->eds) & EDS_STRIDE) ||
            memcmp(old->vb_slot, p->vb_slot, sizeof p->vb_slot) ||
            ((p->eds & EDS_STRIDE) && memcmp(old->vb_stride, p->vb_stride, sizeof p->vb_stride)))
            s->vb_dirty = 0x3fffu;
        s->applied = p;
    }
    if (s->eds_dirty) {
        MTLCullMode cull = (p->eds & EDS_CULL) && s->have_cull ? cull_mtl(s->cull) : p->cull;
        MTLWinding wind = (p->eds & EDS_WIND) && s->have_wind ? s->wind : p->wind;
        if (s->enc_cull != (int)cull) { [re setCullMode:cull]; s->enc_cull = (int)cull; }
        if (s->enc_wind != (int)wind) { [re setFrontFacingWinding:wind]; s->enc_wind = (int)wind; }
        s->eds_dirty = 0;
    }
    if (s->d_dirty) {   // dynamic blend constants and depth bias, after the pipeline's own (a pipeline's depth bias applies only when it enables depth bias)
        if (p->dyn_blend && s->have_blend) [re setBlendColorRed:s->blend[0] green:s->blend[1] blue:s->blend[2] alpha:s->blend[3]];
        if (p->dyn_bias && p->bias && s->have_bias) [re setDepthBias:s->bias[0] slopeScale:s->bias[2] clamp:s->bias[1]];
        s->d_dirty = 0;
    }
    if (dbk == DBND_TEST && mtl_depth_bounds_hw()) {
        if (!s->db_live || s->db_cur[0] != dbb[0] || s->db_cur[1] != dbb[1]) {
            [re setDepthTestMinBound:dbb[0] maxBound:dbb[1]];
            s->db_cur[0] = dbb[0]; s->db_cur[1] = dbb[1]; s->db_live = 1;
        }
    } else if (s->db_live) {
        [re setDepthTestMinBound:0 maxBound:1];
        s->db_live = 0;
    }
    if (s->s_dirty) {   // dynamic stencil reference and cached MTLDepthStencilState (stencil masks + VK_EXT_extended_dynamic_state depth/stencil)
        if (p->dyn_sref) [re setStencilFrontReferenceValue:s->sdyn_set[2] ? s->sdyn[2][0] : p->sref_f backReferenceValue:s->sdyn_set[2] ? s->sdyn[2][1] : p->sref_b];
        if (p->dyn_smask || (p->eds & EDS_DSS_MASK)) {
            int dtest = p->has_depth && ((p->eds & EDS_DTEST) && s->have_dtest ? s->dtest : p->dtest);
            int dwrite = dtest && ((p->eds & EDS_DWRITE) && s->have_dwrite ? s->dwrite : p->dwrite);
            MTLCompareFunction dcmp = dtest ? ((p->eds & EDS_DCMP) && s->have_dcmp ? s->dcmp : p->dcmp) : MTLCompareFunctionAlways;
            int stest = p->has_stencil && ((p->eds & EDS_STEST) && s->have_stest ? s->stest : p->stencil);
            VkStencilOpState f = p->sf, b = p->sb;
            if ((p->dyn_smask & 1) && s->sdyn_set[0]) { f.compareMask = s->sdyn[0][0]; b.compareMask = s->sdyn[0][1]; }
            if ((p->dyn_smask & 2) && s->sdyn_set[1]) { f.writeMask = s->sdyn[1][0]; b.writeMask = s->sdyn[1][1]; }
            if ((p->eds & EDS_SOP) && s->have_sop[0]) { f.failOp = s->sop[0].failOp; f.passOp = s->sop[0].passOp; f.depthFailOp = s->sop[0].depthFailOp; f.compareOp = s->sop[0].compareOp; }
            if ((p->eds & EDS_SOP) && s->have_sop[1]) { b.failOp = s->sop[1].failOp; b.passOp = s->sop[1].passOp; b.depthFailOp = s->sop[1].depthFailOp; b.compareOp = s->sop[1].compareOp; }
            dss_key_t k = {0};
            if (dtest) { k.dtest = 1; k.dwrite = dwrite != 0; k.dcmp = (uint8_t)dcmp; }
            if (stest) {
                k.stest = 1;
                k.f_fail = (uint8_t)f.failOp; k.f_pass = (uint8_t)f.passOp; k.f_dfail = (uint8_t)f.depthFailOp; k.f_cmp = (uint8_t)f.compareOp; k.f_rmask = (uint8_t)(f.compareMask & 0xFF); k.f_wmask = (uint8_t)(f.writeMask & 0xFF);
                k.b_fail = (uint8_t)b.failOp; k.b_pass = (uint8_t)b.passOp; k.b_dfail = (uint8_t)b.depthFailOp; k.b_cmp = (uint8_t)b.compareOp; k.b_rmask = (uint8_t)(b.compareMask & 0xFF); k.b_wmask = (uint8_t)(b.writeMask & 0xFF);
            }
            id<MTLDepthStencilState> dss = dss_get(&k);
            if (s->cur_dss != dss) { [re setDepthStencilState:dss]; s->cur_dss = dss; }
        }
        s->s_dirty = 0;
    }
    if (s->vp_dirty || s->sc_dirty) apply_viewports(s, p);
    const shinfo *vert = p->geom ? p->gs : p->input_points ? p->te : p->vs;
    int vert_stage = vert_stage_of(p);
    if (s->res_dirty & (1u << vert_stage)) {
        bind_res(s, p, vert, vert_stage);
        if (!bind_args(s, p, vert, vert_stage)) return 0;
        s->res_dirty &= ~(1u << vert_stage);
    }
    if (s->res_dirty & (1u << ST_FRAG)) {
        bind_res(s, p, p->fs, ST_FRAG);
        if (!bind_args(s, p, p->fs, ST_FRAG)) return 0;
        s->res_dirty &= ~(1u << ST_FRAG);
    }
    if (s->pc_dirty & (1u << vert_stage)) { bind_push(s, p, vert, vert_stage); s->pc_dirty &= ~(1u << vert_stage); }
    if (s->pc_dirty & (1u << ST_FRAG)) { bind_push(s, p, p->fs, ST_FRAG); s->pc_dirty &= ~(1u << ST_FRAG); }
    if (p->input_points || p->geom) return 1;
    uint32_t vb_need = p->vb_mask & s->vb_dirty;
    if (vb_need) {
        for (uint32_t m = vb_need; m; m &= m - 1u) {
            uint32_t i = (uint32_t)__builtin_ctz(m);
            VkBuffer b = s->vb[i]; if (!b || !b->mem) { RED1("vertex buffer %u not bound", i); return 0; }
            if (p->eds & EDS_STRIDE) {
                NSUInteger stride = (s->vb_smask >> i & 1) ? (NSUInteger)s->vbs[i] : p->vb_stride[i];
                [re setVertexBuffer:mem_buf(b->mem) offset:b->off + s->vbo[i] attributeStride:stride atIndex:p->vb_slot[i]];
            } else {
                [re setVertexBuffer:mem_buf(b->mem) offset:b->off + s->vbo[i] atIndex:p->vb_slot[i]];
            }
        }
        s->vb_dirty &= ~vb_need;
    }
    return 1;
}
// Native Metal tessellation consumes three kinds of records produced by the control kernel: output vertices,
// per-patch varyings, and the half-precision factors used by the hardware tessellator. Each draw may reuse
// the same private buffer after the previous render encoder ends; Metal orders tracked resources on g_q.
static id<MTLBuffer> g_tess_scratch;
static NSUInteger tess_align(NSUInteger bytes) { return (bytes + 255) & ~(NSUInteger)255; }
static int capture_vertex_dispatch(rs_t *s, VkPipeline p, uint32_t count, uint32_t instances, uint32_t first, int32_t base, uint32_t first_instance, int indexed) {
    for (uint32_t i = 0; i < 14; i++) if ((p->vb_mask >> i & 1) && (!s->vb[i] || !s->vb[i]->mem)) {
        RED1("vertex capture buffer %u not bound", i); return 0;
    }
    if (s->re) { end_rp(s, 0); s->cut = 1; }
    end_blit(s); end_comp(s);
    s->ce = [s->cb computeCommandEncoder]; s->enc_id = ++g_enc_id;
    if (!s->ce) { RED1("cannot create vertex capture compute encoder"); return 0; }
    id<MTLComputePipelineState> vp = p->tess_vertex[indexed ? s->isz / 2 : 0];
    [s->ce setComputePipelineState:vp];
    bind_res(s, p, p->vs, ST_TESS_VERT); bind_push(s, p, p->vs, ST_TESS_VERT);
    if (!bind_args(s, p, p->vs, ST_TESS_VERT)) { end_comp(s); return 0; }
    [s->ce setBuffer:g_tess_scratch offset:0 atIndex:28];
    for (uint32_t i = 0; i < 14; i++) if (p->vb_mask >> i & 1) {
        VkBuffer b = s->vb[i];
        if (p->eds & EDS_STRIDE) {
            NSUInteger stride = s->vb_smask >> i & 1 ? s->vbs[i] : p->vb_stride[i];
            [s->ce setBuffer:mem_buf(b->mem) offset:b->off + s->vbo[i] attributeStride:stride atIndex:p->vb_slot[i]];
        } else [s->ce setBuffer:mem_buf(b->mem) offset:b->off + s->vbo[i] atIndex:p->vb_slot[i]];
    }
    if (indexed) [s->ce setBuffer:mem_buf(s->ib->mem) offset:s->ib->off + s->ibo + (VkDeviceSize)first * s->isz atIndex:30];
    [s->ce setStageInRegion:MTLRegionMake2D(indexed ? (NSUInteger)base : first, first_instance, count, instances)];
    [s->ce dispatchThreads:MTLSizeMake(count, instances, 1) threadsPerThreadgroup:MTLSizeMake(vp.threadExecutionWidth, 1, 1)];
    return 1;
}
static void tess_draw(rs_t *s, uint32_t count, uint32_t instances, uint32_t first, int32_t base, uint32_t first_instance, int indexed) {
    VkPipeline p = s->pipe;
    if (!count || !instances || !p->pso) return;
    if (!s->rpd || (indexed && (!s->ib || !s->ib->mem || (s->isz != 2 && s->isz != 4)))) {
        RED1("tessellation draw has no render pass or supported index buffer"); return;
    }
    uint32_t per_instance = count / p->input_points;
    if (!per_instance) return;
    count = per_instance * p->input_points;
    uint64_t patches = (uint64_t)per_instance * instances;
    if (patches > UINT32_MAX / 32) { RED1("tessellation patch count exceeds supported draw size"); return; }
    NSUInteger capture = tess_align(patches * p->input_points * p->vs->tess_input.stride);
    NSUInteger varyings = tess_align(patches * p->tc->tess_points * p->tc->tess_control.stride);
    NSUInteger per_patch = tess_align(patches * p->tc->tess_patch.stride);
    NSUInteger factors = tess_align(patches * (p->tc->tess_domain == 3 ? sizeof(MTLTriangleTessellationFactorsHalf) : sizeof(MTLQuadTessellationFactorsHalf)));
    NSUInteger total = capture + varyings + per_patch + factors;
    if (total > g_dev.maxBufferLength) { RED1("tessellation scratch exceeds Metal buffer limits"); return; }
    if (g_tess_scratch.length < total) g_tess_scratch = [g_dev newBufferWithLength:total options:MTLResourceStorageModePrivate];
    if (!g_tess_scratch) { RED1("cannot allocate tessellation scratch"); return; }
    if (!capture_vertex_dispatch(s, p, count, instances, first, base, first_instance, indexed)) return;
    [s->ce memoryBarrierWithScope:MTLBarrierScopeBuffers];
    [s->ce setComputePipelineState:p->tess_control];
    bind_res(s, p, p->tc, ST_TESS_CTRL); bind_push(s, p, p->tc, ST_TESS_CTRL);
    if (!bind_args(s, p, p->tc, ST_TESS_CTRL)) { end_comp(s); return; }
    uint32_t params[] = {p->input_points, (uint32_t)patches};
    [s->ce setBytes:params length:sizeof params atIndex:29];
    [s->ce setBuffer:g_tess_scratch offset:0 atIndex:22];
    [s->ce setBuffer:g_tess_scratch offset:capture atIndex:28];
    [s->ce setBuffer:g_tess_scratch offset:capture + varyings atIndex:27];
    [s->ce setBuffer:g_tess_scratch offset:capture + varyings + per_patch atIndex:26];
    [s->ce dispatchThreadgroups:MTLSizeMake(patches, 1, 1) threadsPerThreadgroup:MTLSizeMake(p->tc->tess_points, 1, 1)];
    end_comp(s);
    if (!pre_draw(s)) return;
    [s->re setVertexBuffer:g_tess_scratch offset:capture atIndex:22];
    [s->re setVertexBuffer:g_tess_scratch offset:capture + varyings atIndex:20];
    [s->re setVertexBuffer:g_tess_scratch offset:capture + varyings + per_patch atIndex:26];
    [s->re setTessellationFactorBuffer:g_tess_scratch offset:capture + varyings + per_patch instanceStride:0];
    [s->re drawPatches:p->tc->tess_points patchStart:0 patchCount:patches patchIndexBuffer:nil patchIndexBufferOffset:0 instanceCount:1 baseInstance:0];
    g_n_draw++;
}
typedef struct {
    uint32_t prim_count, verts_per_inst, prims_per_inst, topology, vtx_stride, pos_desc;
    uint32_t loc_desc[32];
} geom_params_t;
static void geom_draw(rs_t *s, uint32_t count, uint32_t instances, uint32_t first, int32_t base, uint32_t first_instance, int indexed) {
    VkPipeline p = s->pipe;
    if (!count || !instances) return;
    if (!p->pso) { (void)pre_draw(s); return; }
    if (!s->rpd || (indexed && (!s->ib || !s->ib->mem || (s->isz != 2 && s->isz != 4)))) {
        RED1("geometry draw has no render pass or supported index buffer"); return;
    }
    int fan = 0; MTLPrimitiveType prim = draw_prim(s, &fan);
    uint32_t topo = 0, prims_per_inst = 0;
    if (fan) { RED1("geometry shader with triangle fan topology not implemented"); return; }
    if (p->gs->geom_in == 1 && prim == MTLPrimitiveTypePoint) { topo = 0; prims_per_inst = count; }
    else if (p->gs->geom_in == 2 && prim == MTLPrimitiveTypeLine) { topo = 1; prims_per_inst = count / 2; }
    else if (p->gs->geom_in == 2 && prim == MTLPrimitiveTypeLineStrip) { topo = 2; prims_per_inst = count >= 2 ? count - 1 : 0; }
    else if (p->gs->geom_in == 3 && prim == MTLPrimitiveTypeTriangle) { topo = 3; prims_per_inst = count / 3; }
    else if (p->gs->geom_in == 3 && prim == MTLPrimitiveTypeTriangleStrip) { topo = 4; prims_per_inst = count >= 3 ? count - 2 : 0; }
    else { RED1("geometry shader input primitive %u mismatches topology %lu", p->gs->geom_in, (unsigned long)prim); return; }
    if (!prims_per_inst) return;
    uint64_t total_verts = (uint64_t)count * instances;
    uint64_t total_prims = (uint64_t)prims_per_inst * instances;
    uint64_t total_groups = total_prims * p->gs->geom_inv;
    if (total_prims > UINT32_MAX || total_groups > UINT32_MAX) { RED1("geometry draw primitive count exceeds supported size"); return; }
    uint64_t need = total_verts * p->vs->geom_vtx.stride;
    if (need > g_dev.maxBufferLength) { RED1("geometry capture scratch exceeds Metal buffer limits"); return; }
    NSUInteger total = tess_align((NSUInteger)need);
    if (g_tess_scratch.length < total) g_tess_scratch = [g_dev newBufferWithLength:total options:MTLResourceStorageModePrivate];
    if (!g_tess_scratch) { RED1("cannot allocate geometry capture scratch"); return; }
    if (!capture_vertex_dispatch(s, p, count, instances, first, base, first_instance, indexed)) return;
    end_comp(s);
    if (!pre_draw(s)) return;
    geom_params_t gp = {
        (uint32_t)total_prims, count, prims_per_inst, topo, p->vs->geom_vtx.stride / 4, p->vs->geom_vtx.pos_desc, {0}
    };
    memcpy(gp.loc_desc, p->vs->geom_vtx.loc_desc, sizeof gp.loc_desc);
    [s->re setMeshBuffer:g_tess_scratch offset:0 atIndex:28];
    [s->re setMeshBytes:&gp length:sizeof gp atIndex:29];
    [s->re drawMeshThreadgroups:MTLSizeMake((NSUInteger)total_groups, 1, 1)
        threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1)
        threadsPerMeshThreadgroup:MTLSizeMake(1, 1, 1)];
    g_n_draw++;
}
// ---------- Triangle fans ----------
// Metal has no fan topology: a fan draws as a triangle list whose triangle i is (i+1, i+2, 0), Vulkan's order, so the first (provoking) vertex is the rim's; putting the anchor
// first changes flat-shaded attributes. A draw without indices indexes one shared list, its first vertex the base vertex, which keeps VertexIndex and BaseVertex.
// Indexed fans are converted on the GPU (dm/gfx/msl/vk_fan.metal), since copies earlier in the submission may write their indices. All of them up to the next command that may
// split the render encoder are converted in one compute pass before the encoder starts (fan_prepare): Vulkan copies nothing inside a render pass, and the copies this layer
// runs there anyway split the pass (blit), so the indices a stretch of the pass reads are final when it begins. Converting at each draw would split the encoder there, storing
// and loading every attachment once per draw. A restart index ends a fan (compared before vertexOffset is added); the conversion then compacts the runs into one list and
// writes its length into the draw's indirect arguments. docs/reference/rendering.md, "Vulkan triangle fans"; t_vk_fan
static id<MTLBuffer> g_fan_ib; static uint64_t g_fan_tris;   // the shared list (replay holds g_qmu); one it replaced stays alive in the command buffers that use it
static id<MTLBuffer> fan_shared(uint32_t tris) {
    if (tris > g_fan_tris) {
        uint64_t n = g_fan_tris ? g_fan_tris : 4096; while (n < tris) n *= 2;
        if (n * 12 > g_dev.maxBufferLength) n = tris;
        id<MTLBuffer> b = n * 12 <= g_dev.maxBufferLength ? [g_dev newBufferWithLength:n * 12 options:MTLResourceStorageModeShared] : nil;
        if (!b) { RED1("cannot allocate triangle fan indices (%u triangles)", tris); return nil; }
        uint32_t *ix = b.contents;
        for (uint64_t i = 0; i < n; i++) { ix[3 * i] = (uint32_t)i + 1; ix[3 * i + 1] = (uint32_t)i + 2; ix[3 * i + 2] = 0; }
        g_fan_ib = b; g_fan_tris = n;
    }
    return g_fan_ib;
}
static void fan_arrays(rs_t *s, const c_draw *x) {
    if (x->count < 3) return;
    id<MTLBuffer> b = fan_shared(x->count - 2); if (!b) return;
    [s->re drawIndexedPrimitives:MTLPrimitiveTypeTriangle indexCount:(NSUInteger)(x->count - 2) * 3 indexType:MTLIndexTypeUInt32 indexBuffer:b
              indexBufferOffset:0 instanceCount:x->inst baseVertex:x->first baseInstance:x->first_inst];
}
static int fan_scan_passes(uint32_t op) {   // commands that never end a render encoder; any other ends the scan
    switch (op) {
        case C_PIPE: case C_SETS: case C_VB: case C_IB: case C_VP: case C_SC: case C_VPC: case C_SCC: case C_DRAWI: case C_DRAW: case C_PUSH:
        case C_QRESET: case C_QBEGIN: case C_QEND: case C_STENCIL: case C_DYN: case C_EDS: return 1;
    }
    return 0;
}
static id<MTLBuffer> fan_convert(id<MTLCommandBuffer> cb, const fan_job *jobs, uint32_t n, uint64_t size) {
    if (!n) return nil;
    static id<MTLComputePipelineState> ps; static int failed;
    if (!ps && !failed) {
        NSError *e = nil; id<MTLLibrary> lib = host_msl_lib(g_dev, nil, "vk_fan", &e);
        id<MTLFunction> fn = [lib newFunctionWithName:@"vk_fan"];
        ps = fn ? [g_dev newComputePipelineStateWithFunction:fn error:&e] : nil;
        if (!ps) { failed = 1; LOG("[vk] [RED] cannot build the triangle fan conversion (indexed fans are not drawn): %s", e.localizedDescription.UTF8String); }
    }
    if (!ps) return nil;
    id<MTLBuffer> out = size <= g_dev.maxBufferLength ? [g_dev newBufferWithLength:size options:MTLResourceStorageModeShared] : nil;
    if (!out) { RED1("cannot allocate triangle fan indices (%llu bytes)", (unsigned long long)size); return nil; }
    id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
    [ce setComputePipelineState:ps];
    for (uint32_t i = 0; i < n; i++) {
        const fan_job *j = &jobs[i];
        [ce setBuffer:mem_buf(j->ib->mem) offset:0 atIndex:0]; [ce setBuffer:out offset:j->at + 32 atIndex:1]; [ce setBuffer:out offset:j->at atIndex:2];
        [ce setBytes:&j->p length:sizeof j->p atIndex:3];
        NSUInteger threads = j->p.restart ? 1 : j->p.count - 2;   // restart compacts the runs without crossing a marker
        [ce dispatchThreads:MTLSizeMake(threads, 1, 1) threadsPerThreadgroup:MTLSizeMake(MIN(threads, ps.threadExecutionWidth), 1, 1)];
    }
    [ce endEncoding];
    return out;
}
static void fan_draw_converted(rs_t *s, id<MTLBuffer> out, uint64_t at) {
    [s->re drawIndexedPrimitives:MTLPrimitiveTypeTriangle indexType:MTLIndexTypeUInt32 indexBuffer:out indexBufferOffset:at + 32
                  indirectBuffer:out indirectBufferOffset:at];
}
// Converts the indexed fans from command h up to the end of the stretch of the pass the encoder about to start covers, into one buffer, in one compute pass
static void fan_prepare(rs_t *s, const chdr *h) {
    s->nfj = s->fji = 0; s->fan_out = nil; s->fan_from = s->fan_to = h;
    if (!g_fan_pipes) return;
    VkPipeline pipe = s->pipe; VkBuffer ib = s->ib; VkDeviceSize ibo = s->ibo; uint32_t isz = s->isz; uint64_t size = 0;
    int have_prim = s->have_prim, dyn_fan = s->dyn_fan;
    for (; (const uint8_t *)h < s->cmd_end && fan_scan_passes(h->op); h = (const chdr *)((const uint8_t *)h + h->size)) {
        const void *c = h + 1;
        if (h->op == C_PIPE && !((const c_pipe *)c)->compute) pipe = ((const c_pipe *)c)->p;
        else if (h->op == C_EDS && ((const c_eds *)c)->what == EDS_PRIM) { have_prim = 1; dyn_fan = ((const c_eds *)c)->a == VK_PRIMITIVE_TOPOLOGY_TRIANGLE_FAN; }
        else if (h->op == C_IB) { const c_ib *x = c; ib = x->b; ibo = x->o; isz = x->t == VK_INDEX_TYPE_UINT32 ? 4 : 2; }
        else if (h->op == C_DRAWI) {
            const c_drawi *x = c;
            int is_fan = pipe && ((pipe->eds & EDS_PRIM) && have_prim ? dyn_fan : pipe->fan);
            if (!is_fan || x->count < 3 || !x->inst || !ib || !ib->mem) continue;
            if (s->nfj == s->fjcap) { s->fjcap = s->fjcap ? 2 * s->fjcap : 16; fan_job *q = realloc(s->fj, s->fjcap * sizeof *s->fj); if (!q) die("[vk] out of memory"); s->fj = q; }
            s->fj[s->nfj++] = (fan_job){c, size, ib, {ib->off + ibo + (VkDeviceSize)x->first * isz, x->count, isz, (uint32_t)pipe->restart, x->inst, x->voff, x->first_inst}};
            size += (32 + (uint64_t)(x->count - 2) * 12 + 31) & ~31ull;   // arguments, then indices
        }
    }
    s->fan_to = h;
    s->fan_out = fan_convert(s->cb, s->fj, s->nfj, size);
    if (!s->fan_out) s->nfj = 0;
}
static const fan_job *fan_job_of(rs_t *s, const void *cmd) {   // draws replay in the order they were scanned
    while (s->fji < s->nfj && (const uint8_t *)s->fj[s->fji].cmd < (const uint8_t *)cmd) s->fji++;
    return s->fji < s->nfj && s->fj[s->fji].cmd == cmd ? &s->fj[s->fji] : NULL;
}
static void fan_indexed(rs_t *s, const c_drawi *x) {
    if (x->count < 3) return;
    const fan_job *j = fan_job_of(s, x);
    if (!j && ((const uint8_t *)x < (const uint8_t *)s->fan_from || (const uint8_t *)x >= (const uint8_t *)s->fan_to)) {
        // Past the scan, which a command stopped that did not end the encoder after all: split it here, converting from this draw on
        end_rp(s, 0); s->cut = 1;
        if (!pre_draw(s)) return;
        j = fan_job_of(s, x);
    }
    if (!j) return;   // not converted: reported by fan_prepare
    fan_draw_converted(s, s->fan_out, j->at);
}

static void fan_indirect(rs_t *s, const c_drawind *x) {
    // The argument buffer may have been written by the GPU. Finish that work before
    // sizing the generated indices, then use the direct fan draw and conversion paths.
    split_submit(s);
    const uint8_t *args = (const uint8_t *)mem_buf(x->b->mem).contents + x->b->off + x->o;
    if (!x->indexed) {
        if (!pre_draw(s)) return;
        for (uint32_t i = 0; i < x->count; i++) {
            VkDrawIndirectCommand v;
            memcpy(&v, args + (size_t)i * x->stride, sizeof v);
            if (v.vertexCount < 3 || !v.instanceCount) continue;
            c_draw draw = {v.vertexCount, v.instanceCount, v.firstVertex, v.firstInstance};
            fan_arrays(s, &draw); g_n_draw++;
        }
        return;
    }
    fan_job *jobs = zalloc((size_t)x->count * sizeof *jobs);
    uint64_t size = 0; uint32_t n = 0;
    for (uint32_t i = 0; i < x->count; i++) {
        VkDrawIndexedIndirectCommand v;
        memcpy(&v, args + (size_t)i * x->stride, sizeof v);
        if (v.indexCount < 3 || !v.instanceCount) continue;
        VkDeviceSize offset = s->ib->off + s->ibo + (VkDeviceSize)v.firstIndex * s->isz;
        fan_p p = {offset, v.indexCount, s->isz, (uint32_t)s->pipe->restart, v.instanceCount, v.vertexOffset, v.firstInstance};
        jobs[n++] = (fan_job){NULL, size, s->ib, p};
        size += (32 + (uint64_t)(v.indexCount - 2) * 12 + 31) & ~31ull;
    }
    id<MTLBuffer> out = fan_convert(s->cb, jobs, n, size);
    if (out && pre_draw(s)) {
        for (uint32_t i = 0; i < n; i++) fan_draw_converted(s, out, jobs[i].at);
        g_n_draw += n;
    }
    free(jobs);
}
static void write_query_result(uint8_t *out, uint64_t value, int available, VkQueryResultFlags flags) {
    size_t word = flags & VK_QUERY_RESULT_64_BIT ? 8 : 4;
    if (available || (flags & VK_QUERY_RESULT_PARTIAL_BIT)) memcpy(out, &value, word);
    if (flags & VK_QUERY_RESULT_WITH_AVAILABILITY_BIT) {
        uint64_t status = available;
        memcpy(out + word, &status, word);
    }
}

static void copy_queries(rs_t *s, const c_qcopy *x) {
    if (!x->dst->mem) { RED1("query results copied into a buffer without bound memory"); return; }
    if (x->first >= x->q->n) return;
    uint32_t n = umin(x->n, x->q->n - x->first);
    if (!n) return;
    uint64_t pending = 0;
    for (uint32_t i = 0; i < n; i++) {
        uint64_t t = x->q->ticket[x->first + i];
        if (t != FENCE_NONE && t > pending) pending = t;
    }
    // The host's query values are collected on Metal completion. Resolve the prefix when
    // needed, then encode a transfer so later GPU work observes the writes in order.
    if (pending == s->sq->v) split_submit(s);
    else if (pending && (x->fl & VK_QUERY_RESULT_WAIT_BIT)) wait_done(pending);
    uint64_t done = atomic_load(&g_done);
    size_t word = x->fl & VK_QUERY_RESULT_64_BIT ? 8 : 4;
    size_t elem = word * (x->fl & VK_QUERY_RESULT_WITH_AVAILABILITY_BIT ? 2 : 1);
    id<MTLBuffer> stage = [g_dev newBufferWithLength:n * elem options:MTLResourceStorageModeShared];
    if (!stage) { RED1("cannot allocate staging for query copies"); return; }
    uint8_t *dst = stage.contents;
    id<MTLBuffer> buffer = mem_buf(x->dst->mem);
    for (uint32_t i = 0; i < n; i++) {
        uint32_t k = x->first + i;
        int available = x->q->ticket[k] <= done;
        size_t start = available || (x->fl & VK_QUERY_RESULT_PARTIAL_BIT) ? 0 : word;
        if (start == elem) continue;
        write_query_result(dst + i * elem, available ? x->q->val[k] : 0, available, x->fl);
        id<MTLBlitCommandEncoder> be = blit(s, C_QCOPY);
        [be copyFromBuffer:stage sourceOffset:i * elem + start toBuffer:buffer
          destinationOffset:x->dst->off + x->off + i * x->stride + start size:elem - start];
    }
}

static uint32_t mip_dim(uint32_t size, uint32_t level) { return level < 32 ? umax(1, size >> level) : 1; }
static int transfer_layers(VkImage im, VkImageSubresourceLayers layers) {
    return im->tex && layers.mipLevel < im->mips &&
        layers.layerCount && layers.baseArrayLayer < im->layers && layers.layerCount <= im->layers - layers.baseArrayLayer;
}
static int offset_in_2d(VkOffset3D p, uint32_t w, uint32_t h) { return p.x >= 0 && p.y >= 0 && (uint32_t)p.x <= w && (uint32_t)p.y <= h; }
static int blit_offset(VkImage im, uint32_t mip, VkOffset3D p) {
    return offset_in_2d(p, mip_dim(im->w, mip), mip_dim(im->h, mip)) && p.z >= 0 && (uint32_t)p.z <= mip_dim(im->d, mip);
}
static void split_for_transfer(rs_t *s) {
    if (s->re) { end_rp(s, 0); s->cut = 1; }
    end_blit(s); end_comp(s);
}

static const char transfer_msl[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct V { float4 pos [[position]]; float2 uv; };\n"
    "vertex V blit_vs(uint i [[vertex_id]], constant float4 &uv [[buffer(0)]]) {"
    " float2 t=float2(i&1,i>>1); return {float4(t*float2(2,-2)+float2(-1,1),0,1), mix(uv.xy,uv.zw,t)}; }\n"
    "fragment float4 blit_float(V v [[stage_in]], texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]]) { return t.sample(s,v.uv); }\n"
    "uint2 pixel_coord(float2 uv, uint2 size) { return min(uint2(max(uv,0.0)*float2(size)),size-1); }\n"
    "fragment uint4 blit_uint(V v [[stage_in]], texture2d<uint> t [[texture(0)]]) { return t.read(pixel_coord(v.uv,uint2(t.get_width(),t.get_height()))); }\n"
    "fragment int4 blit_int(V v [[stage_in]], texture2d<int> t [[texture(0)]]) { return t.read(pixel_coord(v.uv,uint2(t.get_width(),t.get_height()))); }\n"
    "struct D { float z [[depth(any)]]; };\n"
    "fragment D blit_depth(V v [[stage_in]], depth2d<float> t [[texture(0)]]) { return {t.read(pixel_coord(v.uv,uint2(t.get_width(),t.get_height())))}; }\n"
    "fragment uint4 resolve_uint(V v [[stage_in]], texture2d_ms<uint> t [[texture(0)]]) { return t.read(pixel_coord(v.uv,uint2(t.get_width(),t.get_height())),0u); }\n"
    "fragment int4 resolve_int(V v [[stage_in]], texture2d_ms<int> t [[texture(0)]]) { return t.read(pixel_coord(v.uv,uint2(t.get_width(),t.get_height())),0u); }\n";
enum { BLIT_FLOAT, BLIT_UINT, BLIT_INT, RESOLVE_UINT, RESOLVE_INT, BLIT_DEPTH };
static id<MTLRenderPipelineState> transfer_pso(MTLPixelFormat format, int variant) {
    static id<MTLLibrary> lib;
    static NSMutableDictionary<NSNumber *, id<MTLRenderPipelineState>> *psos;
    static NSString *const fn[] = {@"blit_float", @"blit_uint", @"blit_int", @"resolve_uint", @"resolve_int", @"blit_depth"};
    NSNumber *key = @((NSUInteger)format * 8 + variant);
    id<MTLRenderPipelineState> p = psos[key];   // replay is serial under g_qmu
    if (p) return p;
    NSError *err = nil;
    if (!lib) lib = [g_dev newLibraryWithSource:@(transfer_msl) options:nil error:&err];
    if (lib) {
        MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
        d.vertexFunction = [lib newFunctionWithName:@"blit_vs"];
        d.fragmentFunction = [lib newFunctionWithName:fn[variant]];
        if (variant == BLIT_DEPTH) d.depthAttachmentPixelFormat = format;
        else d.colorAttachments[0].pixelFormat = format;
        p = [g_dev newRenderPipelineStateWithDescriptor:d error:&err];
    }
    if (!p) { LOG("[vk] [RED] image transfer pipeline for format %lu: %s", (unsigned long)format, err.localizedDescription.UTF8String); return nil; }
    if (!psos) psos = [NSMutableDictionary new];
    psos[key] = p;
    return p;
}

static id<MTLTexture> transfer_view(id<MTLTexture> tex, NSUInteger level, NSUInteger layer, MTLTextureType type) {
    if (tex.textureType == type && tex.mipmapLevelCount == 1) return tex;
    return [tex newTextureViewWithPixelFormat:tex.pixelFormat textureType:type levels:NSMakeRange(level, 1) slices:NSMakeRange(layer, 1)];
}
static void draw_transfer(rs_t *s, id<MTLTexture> src, id<MTLTexture> dst, uint32_t mip, uint32_t layer,
                          VkOffset3D a, VkOffset3D b, MTLViewport vp, int variant, VkFilter filter) {
    id<MTLRenderPipelineState> pso = transfer_pso(dst.pixelFormat, variant);
    if (!pso) return;
    split_for_transfer(s);
    float uv[4] = {(float)a.x / src.width, (float)a.y / src.height, (float)b.x / src.width, (float)b.y / src.height};
    MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
    MTLRenderPassAttachmentDescriptor *attachment = d.colorAttachments[0];
    if (variant == BLIT_DEPTH) attachment = d.depthAttachment;
    attachment.texture = dst; attachment.level = mip; attachment.slice = layer;
    attachment.loadAction = MTLLoadActionLoad; attachment.storeAction = MTLStoreActionStore;
    id<MTLRenderCommandEncoder> e = [s->cb renderCommandEncoderWithDescriptor:d];
    [e setRenderPipelineState:pso]; [e setViewport:vp]; [e setVertexBytes:uv length:sizeof uv atIndex:0]; [e setFragmentTexture:src atIndex:0];
    if (variant == BLIT_DEPTH) {
        static id<MTLDepthStencilState> write_depth;
        if (!write_depth) {
            MTLDepthStencilDescriptor *ds = [MTLDepthStencilDescriptor new];
            ds.depthCompareFunction = MTLCompareFunctionAlways; ds.depthWriteEnabled = YES;
            write_depth = [g_dev newDepthStencilStateWithDescriptor:ds];
        }
        [e setDepthStencilState:write_depth];
    } else if (variant == BLIT_FLOAT) {
        static id<MTLSamplerState> samplers[2];
        int linear = filter == VK_FILTER_LINEAR;
        if (!samplers[linear]) {
            MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new];
            sd.minFilter = sd.magFilter = linear ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
            samplers[linear] = [g_dev newSamplerStateWithDescriptor:sd];
        }
        [e setFragmentSamplerState:samplers[linear] atIndex:0];
    }
    [e drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4]; [e endEncoding]; g_n_copy++;
}

static void blit_image(rs_t *s, const c_blit *x) {
    VkImage a = x->src, b = x->dst;
    int sk = a->f->kind, dk = b->f->kind, sign = fmt_is_signed_int(a->f);
    int volume = a->type == VK_IMAGE_TYPE_3D || b->type == VK_IMAGE_TYPE_3D;
    for (uint32_t i = 0; i < x->n; i++) {
        const VkImageBlit *r = &x->r[i];
        VkImageSubresourceLayers src = r->srcSubresource, dst = r->dstSubresource;
        VkOffset3D a0 = r->srcOffsets[0], a1 = r->srcOffsets[1], b0 = r->dstOffsets[0], b1 = r->dstOffsets[1];
        VkImageAspectFlags aspect = src.aspectMask;
        if (!transfer_layers(a, src) || !transfer_layers(b, dst) || src.layerCount != dst.layerCount || aspect != dst.aspectMask ||
            !blit_offset(a, src.mipLevel, a0) || !blit_offset(a, src.mipLevel, a1) || !blit_offset(b, dst.mipLevel, b0) || !blit_offset(b, dst.mipLevel, b1)) {
            RED1("invalid or unsupported vkCmdBlitImage region"); continue;
        }
        int dx = b1.x - b0.x, dy = b1.y - b0.y, dz = b1.z - b0.z;
        if (!dx || !dy || !dz || a0.x == a1.x || a0.y == a1.y || a0.z == a1.z) continue;
        int color = aspect == VK_IMAGE_ASPECT_COLOR_BIT;
        int exact_aspect = (color && (sk == K_COLOR || sk == K_INT || sk == K_BLOCK)) ||
                           (sk == K_DEPTH && aspect == VK_IMAGE_ASPECT_DEPTH_BIT) || (sk == K_STENCIL && aspect == VK_IMAGE_ASPECT_STENCIL_BIT) ||
                           (sk == K_DS && aspect == (VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT));
        int copy = exact_aspect && a->fmt == b->fmt && a->type == b->type && dx > 0 && dy > 0 && dz > 0 &&
                   dx == a1.x - a0.x && dy == a1.y - a0.y && dz == a1.z - a0.z &&
                   (x->filter == VK_FILTER_NEAREST || (sk != K_INT && sk != K_DEPTH && sk != K_STENCIL && sk != K_DS));
        int depth = aspect == VK_IMAGE_ASPECT_DEPTH_BIT && fmt_has_depth(a->f) && a->fmt == b->fmt && x->filter == VK_FILTER_NEAREST;
        int color_transfer = color && (sk == K_COLOR || sk == K_INT || sk == K_BLOCK) && (dk == K_COLOR || dk == K_INT) &&
                             ((sk == K_INT) == (dk == K_INT)) && (sk != K_INT || (sign == fmt_is_signed_int(b->f) && x->filter == VK_FILTER_NEAREST));
        if (!copy && (volume || a0.z || b0.z || a1.z != 1 || b1.z != 1 || (!depth && !color_transfer))) {
            RED1("unsupported vkCmdBlitImage format or region: format %d type %d (%d,%d,%d)-(%d,%d,%d) to %d type %d (%d,%d,%d)-(%d,%d,%d), aspect %#x filter %d",
                 a->fmt, a->type, a0.x, a0.y, a0.z, a1.x, a1.y, a1.z, b->fmt, b->type, b0.x, b0.y, b0.z, b1.x, b1.y, b1.z, aspect, x->filter);
            continue;
        }
        for (uint32_t l = 0; l < src.layerCount; l++) {
            uint32_t sl = src.baseArrayLayer + l, dl = dst.baseArrayLayer + l;
            if (copy) {
                [blit(s, C_BLIT) copyFromTexture:a->tex sourceSlice:sl sourceLevel:src.mipLevel sourceOrigin:MTLOriginMake(a0.x,a0.y,a0.z)
                                       sourceSize:MTLSizeMake(dx,dy,dz) toTexture:b->tex destinationSlice:dl destinationLevel:dst.mipLevel
                                destinationOrigin:MTLOriginMake(b0.x,b0.y,b0.z)];
                g_n_copy++; continue;
            }
            id<MTLTexture> view = transfer_view(a->tex, src.mipLevel, sl, MTLTextureType2D);
            if (!view) { RED1("vkCmdBlitImage source view unavailable"); continue; }
            VkOffset3D start = {dx < 0 ? a1.x : a0.x, dy < 0 ? a1.y : a0.y}, end = {dx < 0 ? a0.x : a1.x, dy < 0 ? a0.y : a1.y};
            MTLViewport vp = {umin(b0.x,b1.x), umin(b0.y,b1.y), abs(dx), abs(dy), 0, 1};
            int variant = sk == K_INT ? (sign ? BLIT_INT : BLIT_UINT) : BLIT_FLOAT;
            if (depth) variant = BLIT_DEPTH;
            draw_transfer(s, view, b->tex, dst.mipLevel, dl, start, end, vp, variant, x->filter);
        }
    }
}

static void resolve_image(rs_t *s, const c_resolve *x) {
    VkImage a = x->src, b = x->dst;
    if (a->type != VK_IMAGE_TYPE_2D || b->type != VK_IMAGE_TYPE_2D || (a->f->kind != K_COLOR && a->f->kind != K_INT)) {
        RED1("vkCmdResolveImage requires a 2D color format"); return;
    }
    for (uint32_t i = 0; i < x->n; i++) {
        const VkImageResolve *r = &x->r[i];
        VkImageSubresourceLayers src = r->srcSubresource, dst = r->dstSubresource;
        VkOffset3D so = r->srcOffset, dest = r->dstOffset;
        VkExtent3D size = r->extent;
        uint32_t aw = mip_dim(a->w, src.mipLevel), ah = mip_dim(a->h, src.mipLevel), bw = mip_dim(b->w, dst.mipLevel), bh = mip_dim(b->h, dst.mipLevel);
        if (!transfer_layers(a, src) || !transfer_layers(b, dst) || src.aspectMask != VK_IMAGE_ASPECT_COLOR_BIT || dst.aspectMask != src.aspectMask ||
            src.layerCount != dst.layerCount || so.z || dest.z || size.depth != 1 || !size.width || !size.height ||
            !offset_in_2d(so, aw, ah) || !offset_in_2d(dest, bw, bh) || size.width > aw - so.x || size.height > ah - so.y || size.width > bw - dest.x || size.height > bh - dest.y) {
            RED1("invalid or unsupported vkCmdResolveImage region"); continue;
        }
        int full = !so.x && !so.y && !dest.x && !dest.y && size.width == aw && size.height == ah && aw == bw && ah == bh;
        for (uint32_t l = 0; l < src.layerCount; l++) {
            uint32_t sl = src.baseArrayLayer + l, dl = dst.baseArrayLayer + l;
            if (a->f->kind == K_INT) {
                id<MTLTexture> view = transfer_view(a->tex, src.mipLevel, sl, MTLTextureType2DMultisample);
                if (!view) { RED1("integer vkCmdResolveImage source view unavailable"); continue; }
                VkOffset3D end = {so.x + size.width, so.y + size.height};
                MTLViewport vp = {dest.x, dest.y, size.width, size.height, 0, 1};
                draw_transfer(s, view, b->tex, dst.mipLevel, dl, so, end, vp, fmt_is_signed_int(a->f) ? RESOLVE_INT : RESOLVE_UINT, VK_FILTER_NEAREST);
                continue;
            }
            id<MTLTexture> target = b->tex;
            if (!full) {   // Metal resolves the entire source; commit only the requested rectangle to the destination.
                MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:a->tex.pixelFormat width:aw height:ah mipmapped:NO];
                td.storageMode = MTLStorageModePrivate; td.usage = MTLTextureUsageRenderTarget;
                target = [g_dev newTextureWithDescriptor:td];
                if (!target) { RED1("cannot allocate partial resolve texture"); continue; }
            }
            split_for_transfer(s);
            MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
            MTLRenderPassColorAttachmentDescriptor *color = d.colorAttachments[0];
            color.texture = a->tex; color.level = src.mipLevel; color.slice = sl;
            color.resolveTexture = target; color.resolveLevel = full ? dst.mipLevel : 0; color.resolveSlice = full ? dl : 0;
            color.loadAction = MTLLoadActionLoad; color.storeAction = MTLStoreActionStoreAndMultisampleResolve;
            [[s->cb renderCommandEncoderWithDescriptor:d] endEncoding];
            if (!full) [blit(s, C_RESOLVE) copyFromTexture:target sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(so.x,so.y,0)
                                                 sourceSize:MTLSizeMake(size.width,size.height,1) toTexture:b->tex destinationSlice:dl destinationLevel:dst.mipLevel
                                          destinationOrigin:MTLOriginMake(dest.x,dest.y,0)];
            g_n_copy++;
        }
    }
}
static int clear_covers_attachment(MTLRenderPassAttachmentDescriptor *a, const VkClearRect *rects, uint32_t n) {
    if (!a.texture) return 1;   // VK_ATTACHMENT_UNUSED and an absent depth / stencil aspect have no effect
    for (uint32_t i = 0; i < n; i++) {
        const VkClearRect *r = &rects[i];
        if (!r->baseArrayLayer && r->layerCount == 1 && !r->rect.offset.x && !r->rect.offset.y &&
            r->rect.extent.width == MAX(a.texture.width >> a.level, 1u) && r->rect.extent.height == MAX(a.texture.height >> a.level, 1u)) return 1;
    }
    return 0;
}
// vkCmdClearAttachments is independent of all game graphics state. A load action handles whole attachments; otherwise use the host's precompiled clear triangle in a
// separate load/store pass for each selected view layer. The game's encoder resumes through reopen_rp, restoring its bindings and allocating a new occlusion-query slot.
// Helper passes have no visibility buffer: Vulkan permits clears to contribute to occlusion queries, but does not require them to do so.
typedef struct { uint32_t color, depth, stencil, samples, kind; } attachment_clear_key;
static id<MTLRenderPipelineState> attachment_clear_pso(MTLRenderPassDescriptor *d, const fmt_t *f) {
    id<MTLTexture> color = d.colorAttachments[0].texture, depth = d.depthAttachment.texture, stencil = d.stencilAttachment.texture;
    id<MTLTexture> t = color ?: depth ?: stencil;
    attachment_clear_key k = {(uint32_t)color.pixelFormat, (uint32_t)depth.pixelFormat, (uint32_t)stencil.pixelFormat, (uint32_t)t.sampleCount,
        f && f->kind == K_INT ? (fmt_is_signed_int(f) ? 2u : 1u) : 0u};
    static NSMutableDictionary<NSData *, id<MTLRenderPipelineState>> *cache;
    NSData *key = [NSData dataWithBytes:&k length:sizeof k]; id<MTLRenderPipelineState> pso = cache[key]; if (pso) return pso;
    static id<MTLLibrary> lib; static int failed;
    if (failed) return nil;
    NSError *e = nil;
    if (!lib) lib = host_msl_lib(g_dev, nil, "clear", &e);
    if (!lib) { failed = 1; LOG("[vk] [RED] attachment clear shaders: %s", e.localizedDescription.UTF8String); return nil; }
    MTLRenderPipelineDescriptor *p = [MTLRenderPipelineDescriptor new];
    p.vertexFunction = [lib newFunctionWithName:@"clr_vs"];
    if (color) {
        static const char *types[] = {"float", "uint", "int"};
        p.fragmentFunction = [lib newFunctionWithName:[NSString stringWithFormat:@"clr_fs_0_%s", types[k.kind]]];
        p.colorAttachments[0].pixelFormat = color.pixelFormat;
    }
    p.depthAttachmentPixelFormat = depth.pixelFormat; p.stencilAttachmentPixelFormat = stencil.pixelFormat; p.rasterSampleCount = t.sampleCount;
    pso = [g_dev newRenderPipelineStateWithDescriptor:p error:&e];
    if (!pso) { LOG("[vk] [RED] attachment clear pipeline (%u/%u/%u, %u samples): %s", k.color, k.depth, k.stencil, k.samples, e.localizedDescription.UTF8String); return nil; }
    if (!cache) cache = [NSMutableDictionary new]; cache[key] = pso; return pso;
}
static id<MTLDepthStencilState> attachment_clear_dss(int depth, int stencil) {
    static id<MTLDepthStencilState> cache[2][2];
    if (cache[depth][stencil]) return cache[depth][stencil];
    MTLDepthStencilDescriptor *d = [MTLDepthStencilDescriptor new]; d.depthCompareFunction = MTLCompareFunctionAlways; d.depthWriteEnabled = depth;
    if (stencil) {
        MTLStencilDescriptor *st = [MTLStencilDescriptor new]; st.stencilCompareFunction = MTLCompareFunctionAlways; st.depthStencilPassOperation = MTLStencilOperationReplace;
        st.writeMask = 0xff; d.frontFaceStencil = d.backFaceStencil = st;
    }
    return cache[depth][stencil] = [g_dev newDepthStencilStateWithDescriptor:d];
}
static void attachment_clear_layer(MTLRenderPassAttachmentDescriptor *dst, MTLRenderPassAttachmentDescriptor *src, uint32_t layer) {
    dst.texture = src.texture; dst.level = src.level;
    if (src.texture.textureType == MTLTextureType3D) dst.depthPlane = src.depthPlane + layer;
    else dst.slice = src.slice + layer;   // src.texture is already the Vulkan view, including its base mip and array layer
    dst.loadAction = MTLLoadActionLoad; dst.storeAction = MTLStoreActionStore;
}
static void clear_attachment_rects(rs_t *s, const VkClearAttachment *a, const VkClearRect *rects, uint32_t n) {
    MTLRenderPassDescriptor *source = s->rpd;
    BOOL color = a->aspectMask == VK_IMAGE_ASPECT_COLOR_BIT;
    BOOL depth = (a->aspectMask & VK_IMAGE_ASPECT_DEPTH_BIT) && source.depthAttachment.texture;
    BOOL stencil = (a->aspectMask & VK_IMAGE_ASPECT_STENCIL_BIT) && source.stencilAttachment.texture;
    MTLRenderPassAttachmentDescriptor *at = color ? source.colorAttachments[a->colorAttachment] : depth ? source.depthAttachment : source.stencilAttachment;
    if (!at.texture || (!color && !depth && !stencil)) return;
    const fmt_t *f = color ? s->rt_color[a->colorAttachment] : NULL;
    float z = depth ? a->clearValue.depthStencil.depth : 0;
    for (uint32_t layer = 0; layer < s->rt_layers; layer++) {
        BOOL selected = NO;
        for (uint32_t j = 0; j < n; j++) if (layer >= rects[j].baseArrayLayer && layer - rects[j].baseArrayLayer < rects[j].layerCount) { selected = YES; break; }
        if (!selected) continue;
        MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
        if (color) attachment_clear_layer(d.colorAttachments[0], at, layer);
        else {
            // Bind both planes when present, preserving the plane this clear does not write.
            if (source.depthAttachment.texture) attachment_clear_layer(d.depthAttachment, source.depthAttachment, layer);
            if (source.stencilAttachment.texture) attachment_clear_layer(d.stencilAttachment, source.stencilAttachment, layer);
        }
        id<MTLRenderPipelineState> pso = attachment_clear_pso(d, f); if (!pso) return;
        id<MTLRenderCommandEncoder> en = [s->cb renderCommandEncoderWithDescriptor:d];
        [en setRenderPipelineState:pso]; [en setDepthStencilState:attachment_clear_dss(depth, stencil)];
        [en setVertexBytes:&z length:sizeof z atIndex:0];
        if (color) [en setFragmentBytes:&a->clearValue.color length:sizeof a->clearValue.color atIndex:0];   // retain integer bits, including values above INT32_MAX
        if (stencil) [en setStencilReferenceValue:a->clearValue.depthStencil.stencil];
        uint32_t aw = (uint32_t)MAX(at.texture.width >> at.level, 1u), ah = (uint32_t)MAX(at.texture.height >> at.level, 1u);
        [en setViewport:(MTLViewport){0, 0, aw, ah, 0, 1}];
        [en setCullMode:MTLCullModeNone];
        for (uint32_t j = 0; j < n; j++) {
            const VkClearRect *r = &rects[j];
            if (layer < r->baseArrayLayer || layer - r->baseArrayLayer >= r->layerCount) continue;
            MTLScissorRect sc;
            if (!clip_rect(r->rect, aw, ah, &sc)) continue;
            [en setScissorRect:sc];
            [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
        }
        [en endEncoding];
    }
}
static void clear_attachments(rs_t *s, const c_cleara *x) {
    MTLRenderPassDescriptor *d = s->rpd;
    if ((!s->re && !s->cut) || !d) { RED1("vkCmdClearAttachments outside a render pass"); return; }
    if (!x->n || !x->rects) return;
    const VkClearRect *rects = (const void *)(x->attachments + x->n);
    BOOL whole = s->rt_layers == 1 && d.renderTargetArrayLength <= 1;
    for (uint32_t i = 0; i < x->n; i++) {
        const VkClearAttachment *a = &x->attachments[i];
        NSUInteger color = a->colorAttachment;
        if (a->aspectMask == VK_IMAGE_ASPECT_COLOR_BIT && color >= 8) { RED1("vkCmdClearAttachments color attachment exceeds the host limit"); return; }
        if (a->aspectMask == VK_IMAGE_ASPECT_COLOR_BIT && !clear_covers_attachment(d.colorAttachments[color], rects, x->rects)) whole = NO;
        if ((a->aspectMask & VK_IMAGE_ASPECT_DEPTH_BIT) && !clear_covers_attachment(d.depthAttachment, rects, x->rects)) whole = NO;
        if ((a->aspectMask & VK_IMAGE_ASPECT_STENCIL_BIT) && !clear_covers_attachment(d.stencilAttachment, rects, x->rects)) whole = NO;
    }
    if (s->re) end_rp(s, 0);
    load_rp(s);
    if (!whole) {
        for (uint32_t i = 0; i < x->n; i++) clear_attachment_rects(s, &x->attachments[i], rects, x->rects);
        reopen_rp(s); return;
    }
    for (uint32_t i = 0; i < x->n; i++) {
        const VkClearAttachment *a = &x->attachments[i];
        if (a->aspectMask == VK_IMAGE_ASPECT_COLOR_BIT) {
            MTLRenderPassColorAttachmentDescriptor *color = d.colorAttachments[a->colorAttachment];
            if (!color.texture) continue;
            color.loadAction = MTLLoadActionClear;
            color.clearColor = fmt_clear_color(s->rt_color[a->colorAttachment], &a->clearValue.color);
        }
        if (a->aspectMask & VK_IMAGE_ASPECT_DEPTH_BIT) {
            d.depthAttachment.loadAction = MTLLoadActionClear;
            d.depthAttachment.clearDepth = a->clearValue.depthStencil.depth;
        }
        if (a->aspectMask & VK_IMAGE_ASPECT_STENCIL_BIT) {
            d.stencilAttachment.loadAction = MTLLoadActionClear;
            d.stencilAttachment.clearStencil = a->clearValue.depthStencil.stencil;
        }
    }
    reopen_rp(s);
}
// GPU compute unpack/pack for converted formats (fmt_t.conv) in buffer <-> image copies: executes on the command buffer's serial Metal queue so
// GPU-written staging buffers and render-target readbacks observe exact submission order with no pipeline stall.
_Static_assert(CV_R4G4 == 1 && CV_B4G4R4A4 == 2 && CV_B5G6R5 == 3 && CV_B5G5R5A1 == 4 && CV_A4R4G4B4 == 5 && CV_A4B4G4R4 == 6 && CV_D24 == 7,
               "conv_msl expects CV_* enum values 1..7");
typedef struct {
    uint64_t pack_off, pack_bpr, pack_bpi, exp_bpr, exp_bpi;
    uint32_t conv, w, h, d, ob, pad;
} conv_copy_params_t;
static const char conv_msl[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct ConvParams {\n"
    "    ulong pack_off, pack_bpr, pack_bpi, exp_bpr, exp_bpi;\n"
    "    uint conv, w, h, d, ob, pad;\n"
    "};\n"
    "static inline uint cx4(uint v) { return v * 17u; }\n"
    "static inline uint cx5(uint v) { return (v << 3) | (v >> 2); }\n"
    "static inline uint cx6(uint v) { return (v << 2) | (v >> 4); }\n"
    "static inline uint cp4(uint c) { return (c * 15u + 127u) / 255u; }\n"
    "static inline uint cp5(uint c) { return (c * 31u + 127u) / 255u; }\n"
    "static inline uint cp6(uint c) { return (c * 63u + 127u) / 255u; }\n"
    "kernel void conv_unpack_buf(device const uchar *src [[buffer(0)]], device uchar *dst [[buffer(1)]],\n"
    "                            constant ConvParams &p [[buffer(2)]], uint3 gid [[thread_position_in_grid]]) {\n"
    "    if (gid.x >= p.w || gid.y >= p.h || gid.z >= p.d) return;\n"
    "    ulong so = p.pack_off + ulong(gid.z) * p.pack_bpi + ulong(gid.y) * p.pack_bpr;\n"
    "    ulong eo = ulong(gid.z) * p.exp_bpi + ulong(gid.y) * p.exp_bpr + ulong(gid.x) * p.ob;\n"
    "    if (p.conv == 1u) { uchar b = src[so + gid.x]; dst[eo] = uchar(cx4(b >> 4)); dst[eo + 1] = uchar(cx4(b & 15u)); return; }\n"
    "    if (p.conv == 7u) {\n"
    "        ulong sp = so + ulong(gid.x) * 4u;\n"
    "        uint w = uint(src[sp]) | (uint(src[sp + 1]) << 8) | (uint(src[sp + 2]) << 16);\n"
    "        uint bits = as_type<uint>(float(w) / 16777215.0f);\n"
    "        dst[eo] = uchar(bits); dst[eo + 1] = uchar(bits >> 8); dst[eo + 2] = uchar(bits >> 16); dst[eo + 3] = uchar(bits >> 24);\n"
    "        return;\n"
    "    }\n"
    "    ulong sp = so + ulong(gid.x) * 2u;\n"
    "    uint v = uint(src[sp]) | (uint(src[sp + 1]) << 8);\n"
    "    uint r = 0, g = 0, b = 0, a = 255;\n"
    "    if (p.conv == 2u) { r = cx4((v >> 4) & 15u); g = cx4((v >> 8) & 15u); b = cx4(v >> 12); a = cx4(v & 15u); }\n"
    "    else if (p.conv == 3u) { r = cx5(v & 31u); g = cx6((v >> 5) & 63u); b = cx5(v >> 11); a = 255u; }\n"
    "    else if (p.conv == 4u) { r = cx5((v >> 1) & 31u); g = cx5((v >> 6) & 31u); b = cx5(v >> 11); a = (v & 1u) ? 255u : 0u; }\n"
    "    else if (p.conv == 5u) { r = cx4((v >> 8) & 15u); g = cx4((v >> 4) & 15u); b = cx4(v & 15u); a = cx4(v >> 12); }\n"
    "    else if (p.conv == 6u) { r = cx4(v & 15u); g = cx4((v >> 4) & 15u); b = cx4((v >> 8) & 15u); a = cx4(v >> 12); }\n"
    "    dst[eo] = uchar(r); dst[eo + 1] = uchar(g); dst[eo + 2] = uchar(b); dst[eo + 3] = uchar(a);\n"
    "}\n"
    "kernel void conv_pack_buf(device const uchar *src [[buffer(0)]], device uchar *dst [[buffer(1)]],\n"
    "                          constant ConvParams &p [[buffer(2)]], uint3 gid [[thread_position_in_grid]]) {\n"
    "    if (gid.x >= p.w || gid.y >= p.h || gid.z >= p.d) return;\n"
    "    ulong eo = ulong(gid.z) * p.exp_bpi + ulong(gid.y) * p.exp_bpr + ulong(gid.x) * p.ob;\n"
    "    ulong so = p.pack_off + ulong(gid.z) * p.pack_bpi + ulong(gid.y) * p.pack_bpr;\n"
    "    if (p.conv == 1u) { dst[so + gid.x] = uchar((cp4(src[eo]) << 4) | cp4(src[eo + 1])); return; }\n"
    "    if (p.conv == 7u) {\n"
    "        uint bits = uint(src[eo]) | (uint(src[eo + 1]) << 8) | (uint(src[eo + 2]) << 16) | (uint(src[eo + 3]) << 24);\n"
    "        float d = as_type<float>(bits);\n"
    "        float c = isnan(d) ? 0.0f : clamp(d, 0.0f, 1.0f);\n"
    "        uint v = min(uint(rint(c * 16777215.0f)), 0xffffffu);\n"
    "        ulong dp = so + ulong(gid.x) * 4u;\n"
    "        dst[dp] = uchar(v); dst[dp + 1] = uchar(v >> 8); dst[dp + 2] = uchar(v >> 16); dst[dp + 3] = 0u;\n"
    "        return;\n"
    "    }\n"
    "    uint r = src[eo], g = src[eo + 1], b = src[eo + 2], a = src[eo + 3], v = 0;\n"
    "    if (p.conv == 2u) v = (cp4(b) << 12) | (cp4(g) << 8) | (cp4(r) << 4) | cp4(a);\n"
    "    else if (p.conv == 3u) v = (cp5(b) << 11) | (cp6(g) << 5) | cp5(r);\n"
    "    else if (p.conv == 4u) v = (cp5(b) << 11) | (cp5(g) << 6) | (cp5(r) << 1) | (a >= 128u ? 1u : 0u);\n"
    "    else if (p.conv == 5u) v = (cp4(a) << 12) | (cp4(r) << 8) | (cp4(g) << 4) | cp4(b);\n"
    "    else if (p.conv == 6u) v = (cp4(a) << 12) | (cp4(b) << 8) | (cp4(g) << 4) | cp4(r);\n"
    "    ulong dp = so + ulong(gid.x) * 2u;\n"
    "    dst[dp] = uchar(v); dst[dp + 1] = uchar(v >> 8);\n"
    "}\n";
static id<MTLComputePipelineState> conv_copy_pso(int pack) {
    static id<MTLLibrary> lib;
    static id<MTLComputePipelineState> psos[2];
    static int failed;
    if (psos[pack] || failed) return psos[pack];
    NSError *err = nil;
    if (!lib) {
        MTLCompileOptions *opts = [MTLCompileOptions new];
        if (@available(macOS 15.0, iOS 18.0, *)) {
            opts.mathMode = MTLMathModeSafe;
        } else {
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
            opts.fastMathEnabled = NO;
#pragma clang diagnostic pop
        }
        lib = [g_dev newLibraryWithSource:@(conv_msl) options:opts error:&err];
    }
    if (lib) {
        id<MTLFunction> fn = [lib newFunctionWithName:pack ? @"conv_pack_buf" : @"conv_unpack_buf"];
        if (fn) psos[pack] = [g_dev newComputePipelineStateWithFunction:fn error:&err];
    }
    if (!psos[pack]) { failed = 1; LOG("[vk] [RED] converted format copy kernel (%s): %s", pack ? "pack" : "unpack", err ? err.localizedDescription.UTF8String : "missing function"); }
    return psos[pack];
}
static int conv_copy_setup(VkImage im, id<MTLBuffer> buf, uint64_t buf_off, const VkBufferImageCopy *r, NSUInteger pitch, NSUInteger bpi, conv_copy_params_t *out, uint64_t *total_out) {
    const fmt_t *f = im->f; int is3d = im->type == VK_IMAGE_TYPE_3D;
    uint32_t ew = r->imageExtent.width, eh = r->imageExtent.height, ed = is3d ? r->imageExtent.depth : 1;
    uint32_t nslices = is3d ? ed : r->imageSubresource.layerCount;
    if (!ew || !eh || !ed || !nslices) return 0;
    if (!transfer_layers(im, r->imageSubresource) || r->imageOffset.x < 0 || r->imageOffset.y < 0 || (is3d && r->imageOffset.z < 0)) {
        RED1("converted format copy out of image bounds (format %d)", (int)im->fmt); return 0;
    }
    uint32_t mw = mip_dim(im->w, r->imageSubresource.mipLevel), mh = mip_dim(im->h, r->imageSubresource.mipLevel), md = is3d ? mip_dim(im->d, r->imageSubresource.mipLevel) : 1;
    if ((uint64_t)r->imageOffset.x + ew > mw || (uint64_t)r->imageOffset.y + eh > mh || (is3d && (uint64_t)r->imageOffset.z + ed > md)) {
        RED1("converted format copy region exceeds mip extent (format %d)", (int)im->fmt); return 0;
    }
    uint32_t ob = conv_ob(f->conv);
    uint64_t exp_bpr = (uint64_t)ew * ob, exp_bpi = exp_bpr * eh;
    if (eh && exp_bpi / eh != exp_bpr) { RED1("converted format copy size overflow (format %d)", (int)im->fmt); return 0; }
    uint64_t total_exp = exp_bpi * nslices;
    if (total_exp / nslices != exp_bpi || total_exp > g_dev.maxBufferLength) { RED1("converted format copy buffer too large (format %d)", (int)im->fmt); return 0; }
    uint64_t need_pack = (uint64_t)(nslices - 1) * bpi + (uint64_t)(eh - 1) * pitch + (uint64_t)ew * f->bytes;
    if (buf_off > buf.length || need_pack > buf.length - buf_off) {
        RED1("converted format copy exceeds buffer bounds (format %d, off %llu need %llu len %llu)", (int)im->fmt,
             (unsigned long long)buf_off, (unsigned long long)need_pack, (unsigned long long)buf.length);
        return 0;
    }
    *out = (conv_copy_params_t){buf_off, pitch, bpi, exp_bpr, exp_bpi, (uint32_t)f->conv, ew, eh, nslices, ob, 0};
    *total_out = total_exp;
    return 1;
}
static void conv_copy_dispatch(rs_t *s, id<MTLComputePipelineState> pso, id<MTLBuffer> src, id<MTLBuffer> dst, const conv_copy_params_t *p) {
    split_for_transfer(s);
    id<MTLComputeCommandEncoder> ce = [s->cb computeCommandEncoder];
    if (!ce) { RED1("cannot create compute encoder for converted format copy"); return; }
    [ce setComputePipelineState:pso];
    [ce setBuffer:src offset:0 atIndex:0];
    [ce setBuffer:dst offset:0 atIndex:1];
    [ce setBytes:p length:sizeof *p atIndex:2];
    [ce dispatchThreadgroups:MTLSizeMake((p->w + 15) / 16, (p->h + 15) / 16, p->d) threadsPerThreadgroup:MTLSizeMake(16, 16, 1)];
    [ce endEncoding];
}
static void conv_b2i(rs_t *s, id<MTLBuffer> sb, uint64_t src_off, VkImage im, const VkBufferImageCopy *r, NSUInteger pitch, NSUInteger bpi, MTLBlitOption opt) {
    conv_copy_params_t p; uint64_t total_exp = 0;
    if (!conv_copy_setup(im, sb, src_off, r, pitch, bpi, &p, &total_exp)) return;
    id<MTLComputePipelineState> pso = conv_copy_pso(0);
    if (!pso) return;
    id<MTLBuffer> tb = [g_dev newBufferWithLength:(NSUInteger)total_exp options:MTLResourceStorageModePrivate];
    if (!tb) { RED1("cannot allocate %llu-byte staging buffer for converted upload (format %d)", (unsigned long long)total_exp, (int)im->fmt); return; }
    conv_copy_dispatch(s, pso, sb, tb, &p);
    id<MTLBlitCommandEncoder> be = blit(s, C_COPYB2I);
    int is3d = im->type == VK_IMAGE_TYPE_3D;
    if (is3d) {
        [be copyFromBuffer:tb sourceOffset:0 sourceBytesPerRow:(NSUInteger)p.exp_bpr sourceBytesPerImage:(NSUInteger)p.exp_bpi
                sourceSize:MTLSizeMake(p.w, p.h, p.d) toTexture:im->tex
          destinationSlice:0 destinationLevel:r->imageSubresource.mipLevel
         destinationOrigin:MTLOriginMake(r->imageOffset.x, r->imageOffset.y, r->imageOffset.z) options:opt];
    } else {
        for (uint32_t l = 0; l < p.d; l++)
            [be copyFromBuffer:tb sourceOffset:(NSUInteger)(l * p.exp_bpi) sourceBytesPerRow:(NSUInteger)p.exp_bpr
           sourceBytesPerImage:im->layers > 1 ? (NSUInteger)p.exp_bpi : 0
                    sourceSize:MTLSizeMake(p.w, p.h, 1) toTexture:im->tex
              destinationSlice:r->imageSubresource.baseArrayLayer + l destinationLevel:r->imageSubresource.mipLevel
             destinationOrigin:MTLOriginMake(r->imageOffset.x, r->imageOffset.y, 0) options:opt];
    }
}
static void conv_i2b(rs_t *s, VkImage im, id<MTLBuffer> db, uint64_t dst_off, const VkBufferImageCopy *r, NSUInteger pitch, NSUInteger bpi, MTLBlitOption opt) {
    conv_copy_params_t p; uint64_t total_exp = 0;
    if (!conv_copy_setup(im, db, dst_off, r, pitch, bpi, &p, &total_exp)) return;
    id<MTLComputePipelineState> pso = conv_copy_pso(1);
    if (!pso) return;
    id<MTLBuffer> tb = [g_dev newBufferWithLength:(NSUInteger)total_exp options:MTLResourceStorageModePrivate];
    if (!tb) { RED1("cannot allocate %llu-byte staging buffer for converted readback (format %d)", (unsigned long long)total_exp, (int)im->fmt); return; }
    id<MTLBlitCommandEncoder> be = blit(s, C_COPYI2B);
    int is3d = im->type == VK_IMAGE_TYPE_3D;
    if (is3d) {
        [be copyFromTexture:im->tex sourceSlice:0 sourceLevel:r->imageSubresource.mipLevel
               sourceOrigin:MTLOriginMake(r->imageOffset.x, r->imageOffset.y, r->imageOffset.z)
                 sourceSize:MTLSizeMake(p.w, p.h, p.d)
                   toBuffer:tb destinationOffset:0 destinationBytesPerRow:(NSUInteger)p.exp_bpr destinationBytesPerImage:(NSUInteger)p.exp_bpi options:opt];
    } else {
        for (uint32_t l = 0; l < p.d; l++)
            [be copyFromTexture:im->tex sourceSlice:r->imageSubresource.baseArrayLayer + l sourceLevel:r->imageSubresource.mipLevel
                   sourceOrigin:MTLOriginMake(r->imageOffset.x, r->imageOffset.y, 0)
                     sourceSize:MTLSizeMake(p.w, p.h, 1)
                       toBuffer:tb destinationOffset:(NSUInteger)(l * p.exp_bpi) destinationBytesPerRow:(NSUInteger)p.exp_bpr destinationBytesPerImage:(NSUInteger)p.exp_bpi options:opt];
    }
    conv_copy_dispatch(s, pso, tb, db, &p);
}
// Aspect-aware buffer pitch and Metal blit option shared by C_COPYB2I and C_COPYI2B.
// For combined depth/stencil formats, Vulkan packs a single aspect tightly (1-byte stencil or 4-byte float depth), matching Metal's per-aspect blit options.
static void buf_img_layout(const fmt_t *f, const VkBufferImageCopy *r, NSUInteger *bpr_out, NSUInteger *bpi_out, MTLBlitOption *opt_out) {
    uint32_t rl = r->bufferRowLength ? r->bufferRowLength : r->imageExtent.width;
    uint32_t ih = r->bufferImageHeight ? r->bufferImageHeight : r->imageExtent.height;
    MTLBlitOption opt = MTLBlitOptionNone;
    NSUInteger tb = f->bytes;
    if (f->kind == K_DS) {
        int st = (r->imageSubresource.aspectMask & VK_IMAGE_ASPECT_STENCIL_BIT) != 0;
        opt = st ? MTLBlitOptionStencilFromDepthStencil : MTLBlitOptionDepthFromDepthStencil;
        tb = st ? 1 : 4;
    }
    NSUInteger bpr = (NSUInteger)((rl + f->bw - 1) / f->bw) * tb;
    *bpr_out = bpr;
    *bpi_out = bpr * ((ih + f->bh - 1) / f->bh);
    *opt_out = opt;
}
static void write_timestamp(rs_t *s, const c_query *x) {
    if (x->first >= x->q->n) return;
    subq_t *q = s->sq;
    x->q->ticket[x->first] = q->v;
    if (g_ts_ok && q->ts_buf && q->nts < q->ts_cap) {
        split_for_transfer(s);
        uint32_t slot = q->nts++;
        // Classic Metal on Apple Silicon only samples at stage boundaries and may overlap independent encoders across pipes.
        // Bracket a minimal scratch blit encoder with device-local MTLEvent barriers to capture an ordered GPU point per marker.
        uint64_t ev0 = ++g_ts_ev_val;
        [s->cb encodeSignalEvent:g_ts_ev value:ev0];
        [s->cb encodeWaitForEvent:g_ts_ev value:ev0];
        MTLBlitPassDescriptor *bpd = [MTLBlitPassDescriptor blitPassDescriptor];
        MTLBlitPassSampleBufferAttachmentDescriptor *sa = bpd.sampleBufferAttachments[0];
        sa.sampleBuffer = q->ts_buf;
        if (x->stage == VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT) {
            sa.startOfEncoderSampleIndex = slot;
            sa.endOfEncoderSampleIndex = MTLCounterDontSample;
        } else {
            sa.startOfEncoderSampleIndex = MTLCounterDontSample;
            sa.endOfEncoderSampleIndex = slot;
        }
        id<MTLBlitCommandEncoder> be = [s->cb blitCommandEncoderWithDescriptor:bpd];
        [be fillBuffer:g_ts_scratch range:NSMakeRange(0, 4) value:0];
        [be endEncoding];
        uint64_t ev1 = ++g_ts_ev_val;
        [s->cb encodeSignalEvent:g_ts_ev value:ev1];
        [s->cb encodeWaitForEvent:g_ts_ev value:ev1];
        query_record(q, x->q, x->first, slot, QW_TS);
    } else {
        query_record(q, x->q, x->first, 0, QW_TS_FALLBACK);
    }
}
static void clear_replayed_pushes(replay_set *sets) {
    for (uint32_t i = 0; i < 8; i++)
        if (sets[i].s && !sets[i].s->pool) sets[i] = (replay_set){0};
}
static void replay_ops(rs_t *s, VkCommandBuffer cb) {
    const chdr *prev_cmd = s->cmd; const uint8_t *prev_end = s->cmd_end;
    s->cmd_end = cb->buf + cb->n;
    for (size_t o = 0; o < cb->n;) {
        const chdr *h = (const chdr *)(cb->buf + o); const void *c = h + 1; o += h->size; s->cmd = h;
        if (s->held && h->op != C_BRP && !sets_state(h->op)) finish_rp(s);
        switch (h->op) {
            case C_BRP: begin_rp(s, c); break;
            case C_BREND: begin_rend(s, c); break;
            case C_ERP: if (hold_rp(s)) s->held = 1; else finish_rp(s); break;
            case C_PIPE: { const c_pipe *x = c; if (x->compute) s->cpipe = x->p; else s->pipe = x->p; break; }
            case C_SETS: {
                const c_sets *x = c; uint32_t k = 0; replay_set *sets = x->compute ? s->cset : s->set;
                int push = x->s[0] && !x->s[0]->pool;
                for (uint32_t i = 0; i < x->first; i++) {
                    VkDescriptorSet old = sets[i].s;
                    if (sets[i].compat != x->compat[i] && (!old || push || !old->pool)) {
                        sets[i].s = NULL; sets[i].compat = x->compat[i];
                    }
                }
                for (uint32_t i = 0; i < x->n && x->first + i < 8; i++) {
                    uint32_t si = x->first + i;
                    if (sets[si].compat && sets[si].compat != x->compat[si])
                        for (uint32_t j = si + 1; j < 8; j++) {
                            VkDescriptorSet old = sets[j].s;
                            if (!old || push || !old->pool) { sets[j].s = NULL; sets[j].compat = x->compat[j]; }
                        }
                    VkDescriptorSet ds = x->s[i]; sets[si].s = ds; sets[si].compat = x->compat[si];
                    for (uint32_t j = 0; ds && j < ds->L->ndyn; j++, k++) if (j < 16) sets[si].dyn[j] = k < x->ndyn ? x->dyn[k] : 0;
                }
                if (!x->compute) s->res_dirty = ~0u;
                break;
            }
            case C_DISPATCH: {   // Vulkan dispatches are outside render passes; Metal tracks hazards between passes, blits and compute encoders
                const c_dispatch *x = c; VkPipeline p = s->cpipe;
                if (!p) { g_n_skip_disp++; break; }
                if (!p->cpso) {
                    g_n_skip_disp++;
                    if (!p->told) { p->told = 1; LOG("[vk] [RED] dispatch skipped: compute pipeline %s was not built", p->keys[0] ? p->keys : "(none)"); }
                    break;
                }
                if (!x->b && (!x->x || !x->y || !x->z)) break;
                if (x->b && !x->b->mem) { RED1("indirect dispatch: the buffer has no bound memory"); g_n_skip_disp++; break; }
                if (s->re) { end_rp(s, 0); s->cut = 1; }
                end_blit(s);
                if (!s->ce) { s->ce = [s->cb computeCommandEncoder]; s->enc_id = ++g_enc_id; if (s->ce) g_n_comp_enc++; }
                if (!s->ce) { RED1("cannot create a compute encoder"); g_n_skip_disp++; break; }
                [s->ce setComputePipelineState:p->cpso];
                bind_res(s, p, p->cs, ST_COMP); bind_push(s, p, p->cs, ST_COMP);
                if (!bind_args(s, p, p->cs, ST_COMP)) { g_n_skip_disp++; break; }
                if (x->b) [s->ce dispatchThreadgroupsWithIndirectBuffer:mem_buf(x->b->mem) indirectBufferOffset:x->b->off + x->o threadsPerThreadgroup:p->wg];
                else [s->ce dispatchThreadgroups:MTLSizeMake(x->x, x->y, x->z) threadsPerThreadgroup:p->wg];
                g_n_disp++;
                break;
            }
            case C_DYN: {
                const c_dyn *x = c;
                if (x->what == 0) { memcpy(s->blend, x->v, sizeof s->blend); s->have_blend = 1; }
                else if (x->what == 1) { memcpy(s->bias, x->v, sizeof s->bias); s->have_bias = 1; }
                else { s->db[0] = x->v[0]; s->db[1] = x->v[1]; s->have_db = 1; }
                s->d_dirty = 1; break;
            }
            case C_DRAWIND: {
                const c_drawind *x = c;
                if (!x->count) break;
                if (s->pipe && s->pipe->input_points) { RED1("indirect tessellation draw not implemented"); break; }
                if (s->pipe && s->pipe->geom) { RED1("indirect geometry draw not implemented"); break; }
                if (!pre_draw(s)) break;
                if (!x->b->mem) { RED1("indirect draw: the buffer has no bound memory"); break; }
                if (x->indexed && (!s->ib || !s->ib->mem)) { RED1("index buffer not bound"); break; }
                int fan = 0; MTLPrimitiveType prim = draw_prim(s, &fan);
                if (fan) { fan_indirect(s, x); break; }
                id<MTLBuffer> ab = mem_buf(x->b->mem);
                for (uint32_t i = 0; i < x->count; i++) {
                    NSUInteger ao = x->b->off + x->o + (NSUInteger)i * x->stride;
                    if (x->indexed) [s->re drawIndexedPrimitives:prim indexType:s->it indexBuffer:mem_buf(s->ib->mem) indexBufferOffset:s->ib->off + s->ibo indirectBuffer:ab indirectBufferOffset:ao];
                    else [s->re drawPrimitives:prim indirectBuffer:ab indirectBufferOffset:ao];
                    g_n_draw++;
                }
                break;
            }
            case C_FILL: {   // Metal fills bytes: a 4-byte pattern whose bytes differ is copied from a buffer filled with it
                const c_fill *x = c; VkBuffer b = x->dst;
                if (!b->mem) { RED1("a filled buffer has no bound memory"); break; }
                VkDeviceSize n = x->size == VK_WHOLE_SIZE ? (b->size - x->off) & ~(VkDeviceSize)3 : x->size;
                if (!n) break;
                id<MTLBlitCommandEncoder> be = blit(s, h->op); id<MTLBuffer> db = mem_buf(b->mem); uint8_t b0 = x->data & 0xFF;
                if (x->data == b0 * 0x01010101u) [be fillBuffer:db range:NSMakeRange(b->off + x->off, n) value:b0];
                else {
                    id<MTLBuffer> t = [g_dev newBufferWithLength:n options:MTLResourceStorageModeShared]; uint32_t *w = t.contents;
                    for (VkDeviceSize i = 0; i < n / 4; i++) w[i] = x->data;
                    [be copyFromBuffer:t sourceOffset:0 toBuffer:db destinationOffset:b->off + x->off size:n];
                }
                g_n_copy++;
                break;
            }
            case C_UPDATE: {   // the recorded bytes, copied in submission order from a staging slab (or dedicated buffer for huge updates)
                const c_update *x = c;
                if (!x->dst->mem) { RED1("an updated buffer has no bound memory"); break; }
                if (!x->size) break;
                NSUInteger soff = 0;
                id<MTLBuffer> t = x->size <= 65536 ? vk_arena_alloc(s->sq->v, x->size, &soff) : [g_dev newBufferWithLength:x->size options:MTLResourceStorageModeShared];
                if (!t) { RED1("cannot make a buffer for the %u bytes of a buffer update", x->size); break; }
                memcpy((uint8_t *)t.contents + soff, x->data, x->size);
                [blit(s, h->op) copyFromBuffer:t sourceOffset:soff toBuffer:mem_buf(x->dst->mem) destinationOffset:x->dst->off + x->off size:x->size];
                g_n_copy++;
                break;
            }
            case C_RESOLVE: resolve_image(s, c); break;
            case C_BLIT: blit_image(s, c); break;
            case C_CLEARA: clear_attachments(s, c); break;
            case C_BARRIER: split_for_transfer(s); break;
            case C_EV: { const c_ev *x = c; atomic_store(&x->e->val, x->set ? s->sq->v : FENCE_NONE); break; }
            case C_EXEC: {   // inside the primary's render pass, if it is in one
                const c_exec *x = c;
                clear_replayed_pushes(s->set); clear_replayed_pushes(s->cset);
                s->res_dirty = ~0u;
                for (uint32_t i = 0; i < x->n; i++) if (x->cb[i]) {
                    replay_ops(s, x->cb[i]);
                    clear_replayed_pushes(s->set); clear_replayed_pushes(s->cset);
                    s->res_dirty = ~0u;
                }
                break;
            }
            case C_QCOPY: copy_queries(s, c); break;
            case C_VB: {
                const c_vb *x = c;
                for (uint32_t i = 0; i < x->n; i++) {
                    uint32_t k = x->first + i;
                    int changed = s->vb[k] != x->b[i] || s->vbo[k] != x->o[i];
                    s->vb[k] = x->b[i]; s->vbo[k] = x->o[i];
                    if (x->smask >> i & 1) {
                        if (!(s->vb_smask >> k & 1) || s->vbs[k] != x->s[i]) changed = 1;
                        s->vbs[k] = x->s[i]; s->vb_smask |= 1u << k;
                    }
                    if (changed) s->vb_dirty |= 1u << k;
                }
                break;
            }
            case C_VPC: {
                const c_vp *x = c; memcpy(s->vp + x->first, x->v, x->n * sizeof *x->v);
                s->have_vp |= ((1u << x->n) - 1) << x->first; s->vp_n = x->n; s->vp_dirty = 1; break;
            }
            case C_SCC: {
                const c_sc *x = c; memcpy(s->sc + x->first, x->r, x->n * sizeof *x->r);
                s->have_sc |= ((1u << x->n) - 1) << x->first; s->sc_n = x->n; s->sc_dirty = 1; break;
            }
            case C_EDS: {
                const c_eds *x = c;
                switch (x->what) {
                    case EDS_CULL: s->cull = x->a; s->have_cull = 1; s->eds_dirty = 1; break;
                    case EDS_WIND: s->wind = (VkFrontFace)x->a == VK_FRONT_FACE_CLOCKWISE ? MTLWindingClockwise : MTLWindingCounterClockwise; s->have_wind = 1; s->eds_dirty = 1; break;
                    case EDS_PRIM: s->dyn_prim = prim_of((VkPrimitiveTopology)x->a, &s->dyn_fan); s->have_prim = 1; break;
                    case EDS_DTEST: s->dtest = x->a != 0; s->have_dtest = 1; s->s_dirty = 1; break;
                    case EDS_DWRITE: s->dwrite = x->a != 0; s->have_dwrite = 1; s->s_dirty = 1; break;
                    case EDS_DCMP: if (x->a <= VK_COMPARE_OP_ALWAYS) { s->dcmp = (MTLCompareFunction)x->a; s->have_dcmp = 1; s->s_dirty = 1; } break;
                    case EDS_DB_EN: s->db_en = x->a != 0; s->have_db_en = 1; break;
                    case EDS_STEST: s->stest = x->a != 0; s->have_stest = 1; s->s_dirty = 1; break;
                    case EDS_SOP:
                        if (x->b <= VK_STENCIL_OP_DECREMENT_AND_WRAP && x->c <= VK_STENCIL_OP_DECREMENT_AND_WRAP &&
                            x->d <= VK_STENCIL_OP_DECREMENT_AND_WRAP && x->e <= VK_COMPARE_OP_ALWAYS) {
                            if (x->a & VK_STENCIL_FACE_FRONT_BIT) { s->sop[0].failOp = (VkStencilOp)x->b; s->sop[0].passOp = (VkStencilOp)x->c; s->sop[0].depthFailOp = (VkStencilOp)x->d; s->sop[0].compareOp = (VkCompareOp)x->e; s->have_sop[0] = 1; }
                            if (x->a & VK_STENCIL_FACE_BACK_BIT) { s->sop[1].failOp = (VkStencilOp)x->b; s->sop[1].passOp = (VkStencilOp)x->c; s->sop[1].depthFailOp = (VkStencilOp)x->d; s->sop[1].compareOp = (VkCompareOp)x->e; s->have_sop[1] = 1; }
                            s->s_dirty = 1;
                        }
                        break;
                }
                break;
            }
            case C_IB: { const c_ib *x = c; s->ib = x->b; s->ibo = x->o; s->it = x->t == VK_INDEX_TYPE_UINT32 ? MTLIndexTypeUInt32 : MTLIndexTypeUInt16; s->isz = x->t == VK_INDEX_TYPE_UINT32 ? 4 : 2; break; }
            case C_VP: {
                const c_vp *x = c; memcpy(s->vp + x->first, x->v, x->n * sizeof *x->v);
                s->have_vp |= ((1u << x->n) - 1) << x->first; s->vp_dirty = 1; break;
            }
            case C_SC: {
                const c_sc *x = c; memcpy(s->sc + x->first, x->r, x->n * sizeof *x->r);
                s->have_sc |= ((1u << x->n) - 1) << x->first; s->sc_dirty = 1; break;
            }
            case C_DRAWI: {
                const c_drawi *x = c;
                if (s->pipe && s->pipe->input_points) { tess_draw(s, x->count, x->inst, x->first, x->voff, x->first_inst, 1); break; }
                if (s->pipe && s->pipe->geom) { geom_draw(s, x->count, x->inst, x->first, x->voff, x->first_inst, 1); break; }
                if (!x->count || !x->inst || !pre_draw(s)) break;
                if (!s->ib || !s->ib->mem) { RED1("index buffer not bound"); break; }
                int fan = 0; MTLPrimitiveType prim = draw_prim(s, &fan);
                if (fan) { fan_indexed(s, x); g_n_draw++; break; }
                [s->re drawIndexedPrimitives:prim indexCount:x->count indexType:s->it indexBuffer:mem_buf(s->ib->mem)
                           indexBufferOffset:s->ib->off + s->ibo + (VkDeviceSize)x->first * s->isz instanceCount:x->inst baseVertex:x->voff baseInstance:x->first_inst];
                g_n_draw++;
                break;
            }
            case C_COPYB: {
                const c_copyb *x = c; if (!x->src->mem || !x->dst->mem) { RED1("a copied buffer has no bound memory"); break; }
                id<MTLBlitCommandEncoder> be = blit(s, h->op); id<MTLBuffer> sb = mem_buf(x->src->mem), db = mem_buf(x->dst->mem);
                for (uint32_t i = 0; i < x->n; i++)
                    [be copyFromBuffer:sb sourceOffset:x->src->off + x->r[i].srcOffset toBuffer:db destinationOffset:x->dst->off + x->r[i].dstOffset size:x->r[i].size];
                g_n_copy += x->n;
                break;
            }
            case C_COPYB2I: {
                const c_copyb2i *x = c; VkImage im = x->dst; const fmt_t *f = im->f;
                if (!x->src->mem || !im->tex) { RED1("the upload buffer has no bound memory or the image was not created"); break; }
                id<MTLBuffer> sb = mem_buf(x->src->mem);
                for (uint32_t i = 0; i < x->n; i++) {
                    const VkBufferImageCopy *r = &x->r[i];
                    NSUInteger bpr, bpi; MTLBlitOption opt;
                    buf_img_layout(f, r, &bpr, &bpi, &opt);
                    if (f->conv && opt != MTLBlitOptionStencilFromDepthStencil) { conv_b2i(s, sb, x->src->off + r->bufferOffset, im, r, bpr, bpi, opt); continue; }
                    id<MTLBlitCommandEncoder> be = blit(s, h->op);
                    int is3d = im->type == VK_IMAGE_TYPE_3D;
                    for (uint32_t l = 0; l < (is3d ? 1 : r->imageSubresource.layerCount); l++)
                        [be copyFromBuffer:sb sourceOffset:x->src->off + r->bufferOffset + l * bpi sourceBytesPerRow:bpr sourceBytesPerImage:is3d || im->layers > 1 ? bpi : 0
                                sourceSize:MTLSizeMake(r->imageExtent.width, r->imageExtent.height, is3d ? r->imageExtent.depth : 1) toTexture:im->tex
                          destinationSlice:is3d ? 0 : r->imageSubresource.baseArrayLayer + l destinationLevel:r->imageSubresource.mipLevel
                         destinationOrigin:MTLOriginMake(r->imageOffset.x, r->imageOffset.y, is3d ? r->imageOffset.z : 0) options:opt];
                }
                g_n_copy += x->n;
                break;
            }
            case C_DRAW: {
                const c_draw *x = c;
                if (s->pipe && s->pipe->input_points) { tess_draw(s, x->count, x->inst, x->first, 0, x->first_inst, 0); break; }
                if (s->pipe && s->pipe->geom) { geom_draw(s, x->count, x->inst, x->first, 0, x->first_inst, 0); break; }
                if (!x->count || !x->inst || !pre_draw(s)) break;
                int fan = 0; MTLPrimitiveType prim = draw_prim(s, &fan);
                if (fan) { fan_arrays(s, x); g_n_draw++; break; }
                [s->re drawPrimitives:prim vertexStart:x->first vertexCount:x->count instanceCount:x->inst baseInstance:x->first_inst];
                g_n_draw++;
                break;
            }
            case C_PUSH: {
                const c_push *x = c;
                const VkShaderStageFlags stages[ST_COUNT] = {VK_SHADER_STAGE_VERTEX_BIT, VK_SHADER_STAGE_FRAGMENT_BIT, VK_SHADER_STAGE_COMPUTE_BIT,
                    VK_SHADER_STAGE_VERTEX_BIT, VK_SHADER_STAGE_TESSELLATION_CONTROL_BIT, VK_SHADER_STAGE_TESSELLATION_EVALUATION_BIT, VK_SHADER_STAGE_GEOMETRY_BIT};
                for (int st = 0; st < ST_COUNT; st++) if (x->stages & stages[st]) {
                    memcpy(s->pc[st] + x->off, x->data, x->size);
                    s->pc_dirty |= 1u << st;
                }
                break;
            }
            case C_COPYI: {
                const c_copyi *x = c; VkImage a = x->src, b = x->dst;
                if (!a->tex || !b->tex) { RED1("a copied image was not created"); break; }
                if (a->tex.pixelFormat != b->tex.pixelFormat) { RED1("image copy between different formats (%d → %d) not implemented", a->fmt, b->fmt); break; }
                id<MTLBlitCommandEncoder> be = blit(s, h->op);
                for (uint32_t i = 0; i < x->n; i++) {
                    const VkImageCopy *r = &x->r[i]; int a3 = a->type == VK_IMAGE_TYPE_3D, b3 = b->type == VK_IMAGE_TYPE_3D;
                    uint32_t nl = a3 ? 1 : r->srcSubresource.layerCount;
                    for (uint32_t l = 0; l < nl; l++)
                        [be copyFromTexture:a->tex sourceSlice:a3 ? 0 : r->srcSubresource.baseArrayLayer + l sourceLevel:r->srcSubresource.mipLevel
                               sourceOrigin:MTLOriginMake(r->srcOffset.x, r->srcOffset.y, a3 ? r->srcOffset.z : 0)
                                 sourceSize:MTLSizeMake(r->extent.width, r->extent.height, a3 ? r->extent.depth : 1) toTexture:b->tex
                           destinationSlice:b3 ? 0 : r->dstSubresource.baseArrayLayer + l destinationLevel:r->dstSubresource.mipLevel
                          destinationOrigin:MTLOriginMake(r->dstOffset.x, r->dstOffset.y, b3 ? r->dstOffset.z : 0)];
                }
                g_n_copy += x->n;
                break;
            }
            case C_COPYI2B: {   // read-back into a buffer (shared storage: the CPU sees it once the submit's fence has signalled)
                const c_copyi2b *x = c; VkImage im = x->src; const fmt_t *f = im->f;
                if (!x->dst->mem || !im->tex) { RED1("the readback buffer has no bound memory or the image was not created"); break; }
                id<MTLBuffer> db = mem_buf(x->dst->mem);
                for (uint32_t i = 0; i < x->n; i++) {
                    const VkBufferImageCopy *r = &x->r[i]; int is3d = im->type == VK_IMAGE_TYPE_3D;
                    NSUInteger bpr, bpi; MTLBlitOption opt;
                    buf_img_layout(f, r, &bpr, &bpi, &opt);
                    if (f->conv && opt != MTLBlitOptionStencilFromDepthStencil) { conv_i2b(s, im, db, x->dst->off + r->bufferOffset, r, bpr, bpi, opt); continue; }
                    id<MTLBlitCommandEncoder> be = blit(s, h->op);
                    for (uint32_t l = 0; l < (is3d ? 1 : r->imageSubresource.layerCount); l++)
                        [be copyFromTexture:im->tex sourceSlice:is3d ? 0 : r->imageSubresource.baseArrayLayer + l sourceLevel:r->imageSubresource.mipLevel
                               sourceOrigin:MTLOriginMake(r->imageOffset.x, r->imageOffset.y, is3d ? r->imageOffset.z : 0)
                                 sourceSize:MTLSizeMake(r->imageExtent.width, r->imageExtent.height, is3d ? r->imageExtent.depth : 1)
                                   toBuffer:db destinationOffset:x->dst->off + r->bufferOffset + l * bpi destinationBytesPerRow:bpr destinationBytesPerImage:bpi options:opt];
                }
                g_n_copy += x->n;
                break;
            }
            case C_QRESET: { const c_query *x = c; for (uint32_t i = 0; i < x->n && x->first + i < x->q->n; i++) x->q->ticket[x->first + i] = FENCE_NONE; break; }
            case C_QTS: write_timestamp(s, c); break;
            case C_QBEGIN: {
                const c_query *x = c; subq_t *q = s->sq;
                if (!s->re && s->cut) resume_rp(s);
                if (x->q->type != VK_QUERY_TYPE_OCCLUSION) { RED1("query type %d not implemented", x->q->type); break; }
                if (!q->vis || x->first >= x->q->n) { RED1("occlusion query past its pool"); break; }
                s->aq = x->q; s->aq_first = x->first; x->q->ticket[x->first] = FENCE_NONE;
                query_record(q, x->q, x->first, 0, QW_START);
                occ_start(s);
                break;
            }
            case C_STENCIL: { const c_stencil *x = c; if (x->faces & VK_STENCIL_FACE_FRONT_BIT) s->sdyn[x->what][0] = x->v; if (x->faces & VK_STENCIL_FACE_BACK_BIT) s->sdyn[x->what][1] = x->v;
                              s->sdyn_set[x->what] = 1; s->s_dirty = 1; break; }
            case C_CLEARI: {   // an image cleared outside a render pass (Super Mario 3D All-Stars' Super Mario 64 clears its depth buffer so): a pass per level and layer/depth plane that only clears
                const c_cleari *x = c; VkImage im = x->im;
                if (!im || !im->tex) { RED1("a cleared image was not created"); break; }
                if (s->re) { end_rp(s, 0); s->cut = 1; }
                end_blit(s); end_comp(s);
                int is3d = im->type == VK_IMAGE_TYPE_3D;
                for (uint32_t i = 0; i < x->n; i++) {
                    const VkImageSubresourceRange *r = &x->r[i];
                    if (r->baseMipLevel >= im->mips) continue;
                    uint32_t rem_m = im->mips - r->baseMipLevel;
                    uint32_t nm = r->levelCount == VK_REMAINING_MIP_LEVELS ? rem_m : umin(r->levelCount, rem_m);
                    uint32_t nl_arr = 0;
                    if (!is3d) {
                        if (r->baseArrayLayer >= im->layers) continue;
                        uint32_t rem_l = im->layers - r->baseArrayLayer;
                        nl_arr = r->layerCount == VK_REMAINING_ARRAY_LAYERS ? rem_l : umin(r->layerCount, rem_l);
                    }
                    for (uint32_t m = 0; m < nm; m++) {
                        uint32_t level = r->baseMipLevel + m;
                        uint32_t nl = is3d ? mip_dim(im->d, level) : nl_arr;
                        for (uint32_t l = 0; l < nl; l++) {
                            MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
                            if (!x->ds) {
                                MTLRenderPassColorAttachmentDescriptor *a = d.colorAttachments[0]; a.texture = im->tex; a.level = level;
                                if (is3d) { a.slice = 0; a.depthPlane = l; } else a.slice = r->baseArrayLayer + l;
                                a.loadAction = MTLLoadActionClear; a.storeAction = MTLStoreActionStore;
                                a.clearColor = fmt_clear_color(im->f, &x->v.color);
                            } else {
                                if (fmt_has_depth(im->f) && (r->aspectMask & VK_IMAGE_ASPECT_DEPTH_BIT)) {
                                    MTLRenderPassDepthAttachmentDescriptor *a = d.depthAttachment; a.texture = im->tex; a.level = level;
                                    if (is3d) { a.slice = 0; a.depthPlane = l; } else a.slice = r->baseArrayLayer + l;
                                    a.loadAction = MTLLoadActionClear; a.storeAction = MTLStoreActionStore; a.clearDepth = x->v.depthStencil.depth;
                                }
                                if (fmt_has_stencil(im->f) && (r->aspectMask & VK_IMAGE_ASPECT_STENCIL_BIT)) {
                                    MTLRenderPassStencilAttachmentDescriptor *a = d.stencilAttachment; a.texture = im->tex; a.level = level;
                                    if (is3d) { a.slice = 0; a.depthPlane = l; } else a.slice = r->baseArrayLayer + l;
                                    a.loadAction = MTLLoadActionClear; a.storeAction = MTLStoreActionStore; a.clearStencil = x->v.depthStencil.stencil;
                                }
                                if (!d.depthAttachment.texture && !d.stencilAttachment.texture) continue;
                            }
                            [[s->cb renderCommandEncoderWithDescriptor:d] endEncoding];
                        }
                    }
                }
                break;
            }
            case C_QEND: {
                if (s->aq) s->aq->ticket[s->aq_first] = s->sq->v;
                s->aq = NULL;
                if (s->re) [s->re setVisibilityResultMode:MTLVisibilityResultModeDisabled offset:0];
                break;
            }
            default: LOG("[vk] [RED] unknown command %u in the command buffer", h->op); o = cb->n; break;
        }
    }
    s->cmd = prev_cmd; s->cmd_end = prev_end;
}
static void replay(rs_t *s, VkCommandBuffer cb) {
    replay_ops(s, cb);
    if (s->held) finish_rp(s);
    if (s->re || s->cut) { RED1("render pass not ended when the command buffer ended"); end_rp(s, 1); s->cut = 0; }
    end_blit(s); end_comp(s);
    free(s->fj); s->fj = NULL; s->nfj = s->fjcap = 0; s->fan_out = nil;
}
// Per command buffer, before it is replayed: occlusion queries begun, encoders an active query may span (passes and commands that split a pass's encoder between C_QBEGIN and C_QEND),
// and timestamp markers, secondary buffers included. A command splits the encoder once at most. A draw may, whatever its pipeline: with a geometry shader or tessellation each does
// (capture_vertex_dispatch), and an indexed fan does where fan_prepare did not see it (fan_indexed). Splits outside any active query consume no visibility slot.
static void count_ops(VkCommandBuffer c, uint32_t *cap, uint32_t *nsplit, uint32_t *nts, int *in_q, int depth) {
    for (size_t o = 0; o < c->n; o += ((const chdr *)(c->buf + o))->size) {
        const chdr *h = (const chdr *)(c->buf + o); uint32_t op = h->op;
        if (op == C_QBEGIN) { (*cap)++; *in_q = 1; }
        else if (op == C_QEND) *in_q = 0;
        *nts += op == C_QTS;
        if (*in_q)
            *nsplit += op == C_BRP || op == C_BREND || op == C_COPYB || op == C_COPYB2I || op == C_COPYI || op == C_COPYI2B || op == C_CLEARI || op == C_DISPATCH ||
                       op == C_FILL || op == C_UPDATE || op == C_RESOLVE || op == C_BLIT || op == C_QCOPY || op == C_QTS || op == C_EXEC || op == C_BARRIER || op == C_CLEARA ||
                       op == C_DRAW || op == C_DRAWI || op == C_DRAWIND;
        if (op == C_EXEC && depth < 2) { const c_exec *x = (const void *)(h + 1); for (uint32_t i = 0; i < x->n; i++) if (x->cb[i]) count_ops(x->cb[i], cap, nsplit, nts, in_q, depth + 1); }
    }
}

// ---------- Queue, fences, semaphores ----------
static int fence_done(VkFence f) { uint64_t v = atomic_load(&f->val); return v != FENCE_NONE && atomic_load(&g_done) >= v; }
static void done_advance(uint64_t v, int failed) {
    pthread_mutex_lock(&g_done_mu);
    if (failed && g_ev && g_ev.signaledValue < v) g_ev.signaledValue = v;   // Metal may complete a failed command buffer without executing encodeSignalEvent:
    if (v > atomic_load(&g_done)) atomic_store(&g_done, v);
    pthread_cond_broadcast(&g_done_cv);
    pthread_mutex_unlock(&g_done_mu);
}
static uint64_t submit_segment(id<MTLCommandBuffer> cb, subq_t *q, VkFence fence, int last) {
    uint64_t v = ++g_ev_val;
    uint32_t ts_from = q->ts_seg_start, ts_count = q->nts - ts_from;
    q->ts_seg_start = q->nts;
    [cb encodeSignalEvent:g_ev value:v];
    if (fence) atomic_store(&fence->val, v);
    [cb addCompletedHandler:^(id<MTLCommandBuffer> c) {
        int failed = c.status == MTLCommandBufferStatusError || c.error != nil;
        if (c.error) { static int k; if (k++ < 20) LOG("[vk] [RED] command buffer error (submission %llu): %s", (unsigned long long)v, c.error.localizedDescription.UTF8String); }
        uint64_t at = c.GPUEndTime > 0 ? (uint64_t)(c.GPUEndTime * 1e9) : now_ns();
        const uint64_t *visibility = q->vis.contents;
        NSData *tsd = (q->ts_buf && ts_count) ? [q->ts_buf resolveCounterRange:NSMakeRange(ts_from, ts_count)] : nil;
        const MTLCounterResultTimestamp *tsr = tsd.bytes;
        size_t tsn = tsd.length / sizeof *tsr;
        for (uint32_t i = 0; i < q->nwrites; i++) {
            const query_write *w = &q->writes[i];
            if (w->kind == QW_TS) {
                uint32_t k = w->slot - ts_from;
                uint64_t raw = (tsr && k < tsn) ? tsr[k].timestamp : MTLCounterErrorValue;
                w->q->val[w->idx] = (raw != MTLCounterErrorValue && raw != 0) ? raw : at;
            } else if (w->kind == QW_TS_FALLBACK) w->q->val[w->idx] = at;
            else if (w->kind == QW_START) w->q->val[w->idx] = 0;
            else w->q->val[w->idx] += visibility[w->slot];
        }
        if (last) { q->vis = nil; q->ts_buf = nil; free(q->writes); free(q); }
        done_advance(v, failed);   // publish completion only after the query writes
    }];
    [cb commit];
    return v;
}

static void split_submit(rs_t *s) {
    if (s->re) { end_rp(s, 0); s->cut = 1; }
    end_blit(s); end_comp(s);
    wait_done(submit_segment(s->cb, s->sq, NULL, 0));
    s->sq->nwrites = 0; s->sq->v = g_ev_val + 1;
    s->cb = [g_q commandBuffer];
}

// Empty submissions and small buffer-only transfers need no Metal command buffer when the queue is idle:
// every VkBuffer is backed by MTLResourceStorageModeShared memory, so executing them under g_qmu preserves
// exact submission order and visibility to subsequent GPU submissions without a GPU round-trip.
enum { HOST_TRANSFER_LIMIT = 1024 * 1024 };
static int host_buf_range(VkBuffer b, VkDeviceSize off, VkDeviceSize sz, uint8_t **ptr_out) {
    if (!b || !b->mem) return 0;
    id<MTLBuffer> mb = mem_buf(b->mem);
    if (!mb) return 0;
    VkDeviceSize base = b->off + off;
    if (base < b->off || base > mb.length || sz > mb.length - base) return 0;
    void *p = mb.contents;
    if (!p && sz) return 0;
    if (ptr_out) *ptr_out = (uint8_t *)p + base;
    return 1;
}
static int host_scan_cb(VkCommandBuffer cb, int allow_buf, int *has_buf, uint64_t *bytes, int depth) {
    if (!cb) return 1;
    for (size_t o = 0; o < cb->n; o += ((const chdr *)(cb->buf + o))->size) {
        const chdr *h = (const chdr *)(cb->buf + o);
        const void *c = h + 1;
        switch (h->op) {
            case C_BARRIER: break;
            case C_EXEC: {
                if (depth >= 2) return 0;
                const c_exec *x = c;
                for (uint32_t i = 0; i < x->n; i++)
                    if (!host_scan_cb(x->cb[i], allow_buf, has_buf, bytes, depth + 1)) return 0;
                break;
            }
            case C_COPYB: {
                if (!allow_buf) return 0;
                const c_copyb *x = c;
                if (!x->src || !x->src->mem || !x->dst || !x->dst->mem) return 0;
                for (uint32_t i = 0; i < x->n; i++) {
                    VkDeviceSize sz = x->r[i].size;
                    if (sz > HOST_TRANSFER_LIMIT - *bytes) return 0;
                    if (!host_buf_range(x->src, x->r[i].srcOffset, sz, NULL) ||
                        !host_buf_range(x->dst, x->r[i].dstOffset, sz, NULL)) return 0;
                    *bytes += sz;
                }
                *has_buf = 1;
                break;
            }
            case C_FILL: {
                if (!allow_buf) return 0;
                const c_fill *x = c;
                if (!x->dst || !x->dst->mem || x->off > x->dst->size) return 0;
                VkDeviceSize sz = x->size == VK_WHOLE_SIZE ? (x->dst->size - x->off) & ~(VkDeviceSize)3 : x->size;
                if (((x->dst->off + x->off) & 3) || (sz & 3) || sz > HOST_TRANSFER_LIMIT - *bytes) return 0;
                if (!host_buf_range(x->dst, x->off, sz, NULL)) return 0;
                *bytes += sz;
                *has_buf = 1;
                break;
            }
            case C_UPDATE: {
                if (!allow_buf) return 0;
                const c_update *x = c;
                if (!x->dst || !x->dst->mem || x->size > HOST_TRANSFER_LIMIT - *bytes) return 0;
                if (!host_buf_range(x->dst, x->off, x->size, NULL)) return 0;
                *bytes += x->size;
                *has_buf = 1;
                break;
            }
            default: return 0;
        }
    }
    return 1;
}
static void host_exec_cb(VkCommandBuffer cb, int depth) {
    if (!cb) return;
    for (size_t o = 0; o < cb->n; o += ((const chdr *)(cb->buf + o))->size) {
        const chdr *h = (const chdr *)(cb->buf + o);
        const void *c = h + 1;
        switch (h->op) {
            case C_BARRIER: break;
            case C_EXEC: {
                if (depth >= 2) break;
                const c_exec *x = c;
                for (uint32_t i = 0; i < x->n; i++) host_exec_cb(x->cb[i], depth + 1);
                break;
            }
            case C_COPYB: {
                const c_copyb *x = c;
                for (uint32_t i = 0; i < x->n; i++) {
                    uint8_t *sp = NULL, *dp = NULL;
                    if (x->r[i].size && host_buf_range(x->src, x->r[i].srcOffset, x->r[i].size, &sp) &&
                        host_buf_range(x->dst, x->r[i].dstOffset, x->r[i].size, &dp))
                        memmove(dp, sp, x->r[i].size);
                }
                g_n_copy += x->n;
                break;
            }
            case C_FILL: {
                const c_fill *x = c;
                VkDeviceSize sz = x->size == VK_WHOLE_SIZE ? (x->dst->size - x->off) & ~(VkDeviceSize)3 : x->size;
                if (!sz) break;
                uint8_t *dp = NULL;
                if (host_buf_range(x->dst, x->off, sz, &dp)) {
                    uint8_t b0 = x->data & 0xFF;
                    if (x->data == b0 * 0x01010101u) memset(dp, b0, sz);
                    else { uint32_t *w = (uint32_t *)dp; for (VkDeviceSize i = 0; i < sz / 4; i++) w[i] = x->data; }
                }
                g_n_copy++;
                break;
            }
            case C_UPDATE: {
                const c_update *x = c;
                if (!x->size) break;
                uint8_t *dp = NULL;
                if (host_buf_range(x->dst, x->off, x->size, &dp)) memcpy(dp, x->data, x->size);
                g_n_copy++;
                break;
            }
            default: break;
        }
    }
}
static int try_host_submit(uint32_t n, const VkSubmitInfo *si, VkFence f) {
    int idle = atomic_load(&g_done) >= g_ev_val;
    int has_buf = 0;
    uint64_t bytes = 0;
    for (uint32_t i = 0; i < n; i++)
        for (uint32_t j = 0; j < si[i].commandBufferCount; j++)
            if (!host_scan_cb(si[i].pCommandBuffers[j], idle, &has_buf, &bytes, 0)) return 0;
    if (has_buf) {
        for (uint32_t i = 0; i < n; i++)
            for (uint32_t j = 0; j < si[i].commandBufferCount; j++)
                host_exec_cb(si[i].pCommandBuffers[j], 0);
    }
    if (f) atomic_store(&f->val, g_ev_val);
    g_n_submit++;
    return 1;
}

VKB(vkQueueSubmit, VkResult, VkQueue q, uint32_t n, const VkSubmitInfo *si, VkFence f) {
    (void)q; dm_gfx_enter();   // blocks while the app is in the background (iOS allows no GPU work there)
    @autoreleasepool {
        conv_sync();
        pthread_mutex_lock(&g_qmu);
        if (!try_host_submit(n, si, f)) {
            id<MTLCommandBuffer> cb = [g_q commandBuffer];
            subq_t *sq = zalloc(sizeof *sq); sq->v = g_ev_val + 1; uint32_t nsplit = 0, nts = 0;
            for (uint32_t i = 0; i < n; i++)   // occlusion and timestamp queries need their buffers before the first encoder
                for (uint32_t j = 0; j < si[i].commandBufferCount; j++) { int in_q = 0; count_ops(si[i].pCommandBuffers[j], &sq->cap, &nsplit, &nts, &in_q, 0); }
            if (sq->cap) {
                sq->cap += nsplit;
                sq->vis = [g_dev newBufferWithLength:sq->cap * 8 options:MTLResourceStorageModeShared]; memset(sq->vis.contents, 0, sq->cap * 8);
            }
            if (nts && g_ts_ok) {
                MTLCounterSampleBufferDescriptor *csd = [MTLCounterSampleBufferDescriptor new];
                csd.counterSet = g_ts_set;
                csd.storageMode = MTLStorageModeShared;
                csd.sampleCount = nts;
                NSError *cerr = nil;
                sq->ts_buf = [g_dev newCounterSampleBufferWithDescriptor:csd error:&cerr];
                if (sq->ts_buf) sq->ts_cap = nts;
                else RED1("cannot create timestamp counter sample buffer (%u samples): %s", nts, cerr ? cerr.localizedDescription.UTF8String : "unknown");
            }
            for (uint32_t i = 0; i < n; i++)
                for (uint32_t j = 0; j < si[i].commandBufferCount; j++) {
                    rs_t s = {0}; s.cb = cb; s.sq = sq;
                    replay(&s, si[i].pCommandBuffers[j]); cb = s.cb;
                }
            submit_segment(cb, sq, f, 1);
            g_n_submit++;
        }
        pthread_mutex_unlock(&g_qmu);
    }
    dm_gfx_leave();
    return VK_SUCCESS;
}
VKB(vkQueueSubmit2, VkResult, VkQueue q, uint32_t n, const VkSubmitInfo2 *si, VkFence f) {
    uint32_t total_cb = 0;
    for (uint32_t i = 0; i < n; i++) total_cb += si[i].commandBufferInfoCount;
    VkSubmitInfo stk_si[16], *sub = n <= 16 ? stk_si : zalloc(n * sizeof *sub);
    VkCommandBuffer stk_cb[32], *cbs = total_cb <= 32 ? stk_cb : zalloc(umax(1, total_cb) * sizeof *cbs);
    uint32_t off = 0;
    for (uint32_t i = 0; i < n; i++) {
        uint32_t cnt = si[i].commandBufferInfoCount;
        for (uint32_t j = 0; j < cnt; j++) cbs[off + j] = si[i].pCommandBufferInfos[j].commandBuffer;
        sub[i] = (VkSubmitInfo){.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = cnt, .pCommandBuffers = cnt ? &cbs[off] : NULL};
        off += cnt;
    }
    VkResult r = h_vkQueueSubmit(q, n, sub, f);
    if (sub != stk_si) free(sub);
    if (cbs != stk_cb) free(cbs);
    return r;
}
VK(vkQueueBindSparse, VkResult, VkQueue q, uint32_t n, const VkBindSparseInfo *bi, VkFence f) {
    (void)q; (void)bi; if (n) RED1("sparse binding not implemented");
    if (f) atomic_store(&f->val, 0);
    return n ? VK_ERROR_FEATURE_NOT_PRESENT : VK_SUCCESS;
}
static void wait_done(uint64_t v) {
    pthread_mutex_lock(&g_done_mu);
    while (atomic_load(&g_done) < v) pthread_cond_wait(&g_done_cv, &g_done_mu);
    pthread_mutex_unlock(&g_done_mu);
}
void dm_vk_drain(void) { pthread_mutex_lock(&g_qmu); uint64_t v = g_ev_val; pthread_mutex_unlock(&g_qmu); wait_done(v); }   // dm_gfx_suspend (hle_nvn.c)
VKB(vkQueueWaitIdle, VkResult, VkQueue q) { (void)q; pthread_mutex_lock(&g_qmu); uint64_t v = g_ev_val; pthread_mutex_unlock(&g_qmu); wait_done(v); return VK_SUCCESS; }
VKB(vkDeviceWaitIdle, VkResult, VkDevice d) { (void)d; return h_vkQueueWaitIdle(&g_queue); }
VK(vkCreateFence, VkResult, VkDevice d, const VkFenceCreateInfo *ci, const VkAllocationCallbacks *a, VkFence *out) {
    (void)d; (void)a; VkFence f = zalloc(sizeof *f); atomic_store(&f->val, ci->flags & VK_FENCE_CREATE_SIGNALED_BIT ? 0 : FENCE_NONE); *out = f; return VK_SUCCESS;
}
VK(vkDestroyFence, void, VkDevice d, VkFence f, const VkAllocationCallbacks *a) { (void)d; (void)a; free(f); }
VK(vkResetFences, VkResult, VkDevice d, uint32_t n, const VkFence *f) { (void)d; for (uint32_t i = 0; i < n; i++) atomic_store(&f[i]->val, FENCE_NONE); return VK_SUCCESS; }
VK(vkGetFenceStatus, VkResult, VkDevice d, VkFence f) { (void)d; return fence_done(f) ? VK_SUCCESS : VK_NOT_READY; }
VKB(vkWaitForFences, VkResult, VkDevice d, uint32_t n, const VkFence *fs, VkBool32 all, uint64_t timeout) {
    (void)d; uint64_t t0 = now_ns(); int warned = 0;
    pthread_mutex_lock(&g_done_mu);
    for (;;) {
        uint32_t k = 0; for (uint32_t i = 0; i < n; i++) k += fence_done(fs[i]);
        if (all ? k == n : k > 0) { pthread_mutex_unlock(&g_done_mu); return VK_SUCCESS; }
        uint64_t el = now_ns() - t0;
        if (el >= timeout) { pthread_mutex_unlock(&g_done_mu); return VK_TIMEOUT; }
        if (!warned && el > 5000000000ull) { warned = 1; LOG("[vk] [RED] fence wait over 5 s (%u fences, %u done; a fence never submitted never completes)", n, k); }
        uint64_t left = timeout - el, step = left < 100000000ull ? left : 100000000ull;
        struct timespec ts = {(time_t)(step / 1000000000ull), (long)(step % 1000000000ull)};
        pthread_cond_timedwait_relative_np(&g_done_cv, &g_done_mu, &ts);
    }
}
VK(vkCreateQueryPool, VkResult, VkDevice d, const VkQueryPoolCreateInfo *ci, const VkAllocationCallbacks *a, VkQueryPool *out) {
    (void)d; (void)a;
    if (ci->queryType != VK_QUERY_TYPE_TIMESTAMP && ci->queryType != VK_QUERY_TYPE_OCCLUSION) LOG("[vk] [RED] query pool type %d not implemented", ci->queryType);
    VkQueryPool q = zalloc(sizeof *q); q->type = ci->queryType; q->n = ci->queryCount;
    q->val = zalloc(umax(1, q->n) * sizeof *q->val); q->ticket = zalloc(umax(1, q->n) * sizeof *q->ticket);
    for (uint32_t i = 0; i < q->n; i++) q->ticket[i] = FENCE_NONE;
    VLOG("query pool %p: type %d, %u queries", (void *)q, q->type, q->n);
    *out = q; return VK_SUCCESS;
}
VK(vkDestroyQueryPool, void, VkDevice d, VkQueryPool q, const VkAllocationCallbacks *a) { (void)d; (void)a; if (q) { free(q->val); free(q->ticket); free(q); } }
VKB(vkGetQueryPoolResults, VkResult, VkDevice d, VkQueryPool q, uint32_t first, uint32_t n, size_t size, void *data, VkDeviceSize stride, VkQueryResultFlags fl) {
    (void)d; VkResult res = VK_SUCCESS; int w64 = fl & VK_QUERY_RESULT_64_BIT, av = fl & VK_QUERY_RESULT_WITH_AVAILABILITY_BIT;
    for (uint32_t i = 0; i < n && first + i < q->n; i++) {
        uint32_t k = first + i; uint64_t t = q->ticket[k];
        if (t != FENCE_NONE && (fl & VK_QUERY_RESULT_WAIT_BIT)) wait_done(t);   // a query no submit has written yet stays unavailable instead of waiting forever
        int ok = t != FENCE_NONE && atomic_load(&g_done) >= t;
        uint8_t *p = (uint8_t *)data + (size_t)i * stride; if ((size_t)(p - (uint8_t *)data) + (w64 ? 8 : 4) * (av ? 2 : 1) > size) break;
        write_query_result(p, ok ? q->val[k] : 0, ok, fl);
        if (!ok) res = VK_NOT_READY;
    }
    return res;
}
VK(vkCreateSemaphore, VkResult, VkDevice d, const VkSemaphoreCreateInfo *ci, const VkAllocationCallbacks *a, VkSemaphore *out) {
    (void)d; (void)ci; (void)a; *out = zalloc(sizeof **out); return VK_SUCCESS;   // every submit runs in order on one queue: waits are already satisfied
}
VK(vkDestroySemaphore, void, VkDevice d, VkSemaphore s, const VkAllocationCallbacks *a) { (void)d; (void)a; free(s); }

// ---------- Swapchain and present ----------
VKB(vkCreateSwapchainKHR, VkResult, VkDevice d, const VkSwapchainCreateInfoKHR *ci, const VkAllocationCallbacks *a, VkSwapchainKHR *out) {
    (void)d; (void)a; dev_init();
    const fmt_t *f = fmt_of(ci->imageFormat);
    if (!f || f->pf == MTLPixelFormatInvalid) { LOG("[vk] [RED] swap chain format %d not mapped", ci->imageFormat); return VK_ERROR_FORMAT_NOT_SUPPORTED; }
    VkSwapchainKHR sc = zalloc(sizeof *sc); sc->n = umin(umax(ci->minImageCount, 2), 4);
    pthread_mutex_init(&sc->mu, NULL);
    pthread_cond_init(&sc->cv, NULL);
    @autoreleasepool {
        for (uint32_t i = 0; i < sc->n; i++) {
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:f->pf width:ci->imageExtent.width height:ci->imageExtent.height mipmapped:NO];
            td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead | (ci->imageUsage & VK_IMAGE_USAGE_STORAGE_BIT ? MTLTextureUsageShaderWrite : 0);
            td.storageMode = MTLStorageModePrivate;
            VkImage im = zalloc(sizeof *im); im->swap = 1;
            im->tex = [g_dev newTextureWithDescriptor:td]; im->f = f; im->fmt = ci->imageFormat; im->type = VK_IMAGE_TYPE_2D;
            im->usage = ci->imageUsage;
            im->w = ci->imageExtent.width; im->h = ci->imageExtent.height; im->d = im->mips = im->layers = im->samples = 1;
            im->serial = mtl_ext_tex((__bridge void *)im->tex);
            sc->img[i] = im;
        }
    }
    VLOG("swap chain %ux%u format %d, %u images (at least %u requested), present mode %d", ci->imageExtent.width, ci->imageExtent.height, ci->imageFormat, sc->n, ci->minImageCount, ci->presentMode);
    *out = sc; return VK_SUCCESS;
}
VKB(vkDestroySwapchainKHR, void, VkDevice d, VkSwapchainKHR sc, const VkAllocationCallbacks *a) {
    (void)d; (void)a; if (!sc) return;
    for (uint32_t i = 0; i < sc->n; i++) { if (sc->ticket[i]) mtl_present_wait(sc->ticket[i]); }
    // The present path keeps each texture until its presents have completed on the GPU, then lets it go (mtl_ext_tex_release); kept for good before, at every recreation
    for (uint32_t i = 0; i < sc->n; i++) { mtl_ext_tex_release(sc->img[i]->serial); sc->img[i]->tex = nil; free(sc->img[i]); }
    pthread_cond_destroy(&sc->cv);
    pthread_mutex_destroy(&sc->mu);
    free(sc);
}
VK(vkGetSwapchainImagesKHR, VkResult, VkDevice d, VkSwapchainKHR sc, uint32_t *n, VkImage *out) {
    (void)d; if (!out) { *n = sc->n; return VK_SUCCESS; }
    uint32_t k = umin(*n, sc->n); memcpy(out, sc->img, k * sizeof *out); *n = k; return k < sc->n ? VK_INCOMPLETE : VK_SUCCESS;
}
static uint64_t g_next_acq;   // pacing without the display link: the earliest time of the next acquire (one frame period after the previous one)
static uint64_t vk_now_default(void) { return now_ns(); }
static int vk_ticket_ready_default(uint64_t tk) { return !tk || mtl_present_texture_ready(tk, 0); }
static int vk_ticket_wait_default(uint64_t tk, uint64_t timeout_ns) { return !tk || mtl_present_wait_timeout(tk, timeout_ns); }
static void vk_sleep_default(uint64_t ns) { struct timespec ts = {(time_t)(ns / 1000000000ull), (long)(ns % 1000000000ull)}; nanosleep(&ts, NULL); }
static uint64_t (*g_vk_now_ns)(void) = vk_now_default;
static int (*g_vk_ticket_ready)(uint64_t tk) = vk_ticket_ready_default;
static int (*g_vk_ticket_wait)(uint64_t tk, uint64_t timeout_ns) = vk_ticket_wait_default;
static void (*g_vk_sleep_ns)(uint64_t ns) = vk_sleep_default;
static int (*g_vk_link_active)(void) = mtl_link_active;
static int (*g_vk_link_silent)(void) = mtl_link_silent;
static int (*g_vk_link_wait_tick)(int vsyncs, uint64_t timeout_ns) = mtl_link_wait_tick;

static uint64_t vk_rem_ns(uint64_t dl) {
    if (dl == UINT64_MAX) return UINT64_MAX;
    uint64_t now = g_vk_now_ns();
    return now >= dl ? 0 : dl - now;
}
// Snapshot unheld slots and prefer an immediately ready image starting at sc->next, else the unheld image with the oldest pending ticket.
// Returns 1 if an unheld candidate exists (with *out_ready set when ready now), or 0 if every image is currently held by the guest.
static int vk_pick_image(VkSwapchainKHR sc, uint32_t *out_idx, uint64_t *out_tk, int *out_ready) {
    uint8_t held[sizeof sc->held]; uint64_t ticket[sizeof sc->ticket / sizeof sc->ticket[0]];
    const uint32_t n = sc->n;
    pthread_mutex_lock(&sc->mu);
    const uint32_t start = sc->next;
    memcpy(held, sc->held, sizeof held);
    memcpy(ticket, sc->ticket, sizeof ticket);
    pthread_mutex_unlock(&sc->mu);
    for (uint32_t off = 0; off < n; off++) {
        uint32_t c = (start + off) % n;
        if (!held[c] && g_vk_ticket_ready(ticket[c])) { *out_idx = c; *out_tk = ticket[c]; *out_ready = 1; return 1; }
    }
    int found = 0; uint32_t best = 0; uint64_t best_tk = UINT64_MAX;
    for (uint32_t off = 0; off < n; off++) {
        uint32_t c = (start + off) % n;
        if (!held[c] && (!found || ticket[c] < best_tk)) { found = 1; best = c; best_tk = ticket[c]; }
    }
    if (found) { *out_idx = best; *out_tk = best_tk; *out_ready = 0; return 1; }
    *out_ready = 0;
    return 0;
}
// Try to atomically claim an already-ready unheld image whose ticket has not changed since it was checked.
static int vk_try_claim(VkSwapchainKHR sc, uint32_t idx, uint64_t expected_tk) {
    pthread_mutex_lock(&sc->mu);
    int ok = !sc->held[idx] && sc->ticket[idx] == expected_tk;
    if (ok) { sc->held[idx] = 1; sc->next = (idx + 1) % sc->n; }
    pthread_mutex_unlock(&sc->mu);
    return ok;
}
// FIFO pacing for blocking callers, bounded by one monotonic deadline dl. Returns 1 when paced (with *next_acq_out set for commit on success), 0 on deadline expiry.
static int vk_pace_wait(uint64_t dl, uint64_t *next_acq_out) {
    uint64_t period = 1000000000ull / (uint64_t)mtl_fps_target();
    if (g_vk_link_active()) {
        uint64_t cap = 2 * period, rem = vk_rem_ns(dl);
        if (dl != UINT64_MAX && !rem) return 0;
        if (!(rem < cap && g_vk_link_silent())) {
            if (rem < cap) cap = rem;
            if (g_vk_link_wait_tick((int)(60 / mtl_fps_target()), cap)) {
                *next_acq_out = g_vk_now_ns() + period;
                return 1;
            }
            if (dl != UINT64_MAX && g_vk_now_ns() >= dl) return 0;   // caller deadline expired: do not fall through to nanosleep
        }
    }
    uint64_t now = g_vk_now_ns();
    if (g_next_acq > now) {
        uint64_t need = g_next_acq - now;
        if (dl != UINT64_MAX) {
            uint64_t rem = now >= dl ? 0 : dl - now;
            if (need > rem) {
                if (rem) g_vk_sleep_ns(rem);
                return 0;
            }
        }
        g_vk_sleep_ns(need);
        now = g_vk_now_ns();
    }
    *next_acq_out = g_next_acq && now < g_next_acq + period ? g_next_acq + period : now + period;
    return 1;
}
VKB(vkAcquireNextImageKHR, VkResult, VkDevice d, VkSwapchainKHR sc, uint64_t timeout, VkSemaphore sem, VkFence f, uint32_t *idx) {
    (void)d; (void)sem;
    if (timeout == 0) {
        for (uint32_t tries = 0; tries < sc->n + 1; tries++) {
            uint32_t c = 0; uint64_t tk = 0; int ready = 0;
            if (!vk_pick_image(sc, &c, &tk, &ready) || !ready) return VK_NOT_READY;
            if (vk_try_claim(sc, c, tk)) {
                if (f) atomic_store(&f->val, 0);
                *idx = c; return VK_SUCCESS;
            }
        }
        return VK_NOT_READY;
    }
    uint64_t start = g_vk_now_ns();
    uint64_t dl = timeout == UINT64_MAX || timeout > UINT64_MAX - start ? UINT64_MAX : start + timeout;
    uint64_t next_acq = g_next_acq;
    if (!vk_pace_wait(dl, &next_acq)) return VK_TIMEOUT;
    for (;;) {
        uint32_t c = 0; uint64_t tk = 0; int ready = 0;
        if (vk_pick_image(sc, &c, &tk, &ready)) {
            if (!ready) {
                uint64_t rem = vk_rem_ns(dl);
                if (!rem || !g_vk_ticket_wait(tk, rem)) return VK_TIMEOUT;
            }
            if (vk_try_claim(sc, c, tk)) {
                g_next_acq = next_acq;
                if (f) atomic_store(&f->val, 0);
                *idx = c; return VK_SUCCESS;
            }
            continue;
        }
        // Every image is currently held by the guest: wait for vkQueuePresentKHR to release one within the remaining budget
        pthread_mutex_lock(&sc->mu);
        int all_held = 1;
        for (uint32_t j = 0; j < sc->n; j++) if (!sc->held[j]) { all_held = 0; break; }
        if (all_held) {
            if (dl == UINT64_MAX) {
                pthread_cond_wait(&sc->cv, &sc->mu);
            } else {
                uint64_t rem = vk_rem_ns(dl);
                if (!rem) { pthread_mutex_unlock(&sc->mu); return VK_TIMEOUT; }
                struct timespec rel = {(time_t)(rem / 1000000000ull), (long)(rem % 1000000000ull)};
                pthread_cond_timedwait_relative_np(&sc->cv, &sc->mu, &rel);
            }
        }
        pthread_mutex_unlock(&sc->mu);
    }
}
static uint64_t g_frames;
static void frame_end(void) {
    static uint64_t pd, pp, pj, ps, pc, pdisp, pq, psdisp;
    uint64_t f = ++g_frames, dr = g_n_draw, pa = g_n_pass, jo = g_n_join, su = g_n_submit, co = g_n_copy, di = g_n_disp, sk = g_n_skip, sd = g_n_skip_disp;
    if (f <= 3 || f % 300 == 0)
        VLOG("frame %llu: draws %llu (skipped %llu), dispatches %llu (skipped %llu), passes %llu (and %llu joined to the one before), submits %llu, copies %llu (since the last record, %llu frames); pipelines so far %llu, buffer memory %.1f MB",
             (unsigned long long)f, (unsigned long long)(dr - pd), (unsigned long long)(sk - pq), (unsigned long long)(di - pdisp), (unsigned long long)(sd - psdisp),
             (unsigned long long)(pa - pp), (unsigned long long)(jo - pj), (unsigned long long)(su - ps), (unsigned long long)(co - pc), (unsigned long long)(f <= 3 ? 1 : 300), (unsigned long long)g_n_pso, g_mem_bytes / 1048576.0);
    if (f <= 3 || f % 300 == 0) { pd = dr; pp = pa; pj = jo; ps = su; pc = co; pdisp = di; pq = sk; psdisp = sd; }
    dm_guest_frame_tick();
}
VKB(vkQueuePresentKHR, VkResult, VkQueue q, const VkPresentInfoKHR *pi) {
    (void)q; dm_gfx_enter();
    pthread_mutex_lock(&g_qmu); uint64_t v = g_ev_val; pthread_mutex_unlock(&g_qmu);
    int crop[4]; dm_vi_layer_crop(crop);   // the vi layer crop (hle_vi.c): Super Mario Galaxy shows the top-left 1280x720 of its 1920x1080 swapchain in handheld mode
    for (uint32_t i = 0; i < pi->swapchainCount; i++) {
        VkSwapchainKHR sc = pi->pSwapchains[i]; uint32_t k = pi->pImageIndices[i];
        uint32_t n = umin(sc->n, (uint32_t)(sizeof sc->img / sizeof *sc->img));
        int fit = crop[2] > 0 && crop[3] > 0 && k < n && (uint32_t)(crop[0] + crop[2]) <= sc->img[k]->w && (uint32_t)(crop[1] + crop[3]) <= sc->img[k]->h;
        if (k < n) {
            uint64_t tk = mtl_present_ext(sc->img[k]->serial, 1.0 / mtl_fps_target(), (__bridge void *)g_ev, v, fit ? crop : NULL, 0);   // top row first
            pthread_mutex_lock(&sc->mu);
            sc->ticket[k] = tk;
            sc->held[k] = 0;
            pthread_cond_broadcast(&sc->cv);
            pthread_mutex_unlock(&sc->mu);
        }
        if (pi->pResults) pi->pResults[i] = VK_SUCCESS;
    }
    dm_gfx_leave();
    frame_end();
    return VK_SUCCESS;
}

// ---------- Function lookup ----------
static void *vk_lookup(const char *name) {
    static const hle_ent *sec; static unsigned long sz;
    if (!name || strncmp(name, "vk", 2)) return NULL;
    if (!sec) sec = (const hle_ent *)getsectiondata(DM_HOST_IMAGE, "__DATA", "swhle", &sz);
    void *fn = NULL; size_t n = strlen(name);
    for (int pass = 0; pass < 2 && !fn; pass++) {
        size_t len = pass ? n - 3 : n;
        if (pass && (n < 4 || strcmp(name + n - 3, "KHR"))) break;   // second pass: an extension function promoted to core under the name without KHR
        for (unsigned long i = 0; i < sz / sizeof *sec && !fn; i++) if (!strncmp(sec[i].name, name, len) && !sec[i].name[len]) fn = sec[i].fn;
    }
    static const char *seen[512]; static int nseen; static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&mu);
    int known = 0; for (int i = 0; i < nseen; i++) if (!strcmp(seen[i], name)) { known = 1; break; }
    if (!known && nseen < 512) { seen[nseen++] = strdup(name); VLOG("lookup %s → %s", name, fn ? "host implementation" : "none (returns null)"); }
    pthread_mutex_unlock(&mu);
    return fn;
}
VK(vkGetInstanceProcAddr, PFN_vkVoidFunction, VkInstance i, const char *name) { (void)i; return (PFN_vkVoidFunction)vk_lookup(name); }
VK(vkGetDeviceProcAddr, PFN_vkVoidFunction, VkDevice d, const char *name) { (void)d; return (PFN_vkVoidFunction)vk_lookup(name); }
