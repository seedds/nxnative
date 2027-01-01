// Public NVN image pool (NVN_RB_IMGP) GPU tests:
// 1. 3D image pool indexed by a handle loaded from a storage buffer (The Duskbloods' GXFogVolume_*), with an unrelated 2D IMAGE texture in the same pool (must map to the write sink, no [RED]).
// 2. Dynamic c2-picked 2D image pool without tex_dyn_slots, including a RegisterTexture-only texture bound via BindImages (img_pool_note_bound + image_prepare_shader upgrade).
// 3. Unaligned 1D buffer image pool (Persona 3 Reload's cp_ib_cb0_40000000_) using dm_buffer_write / dm_buffer_read / dm_buffer_width with p->bias and the negative-coordinate guard.
// 4. g_psnap_gen invalidation when img_pool_gpu rebuilds after a new registration.
// 5. GPU-selected NVN2 texture descriptors without IMAGE, and typed atomic image pool entries and sink.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#define dm_sdk_ounce default_sdk_ounce
int default_sdk_ounce(void);
#include "../nvn/hle_nvn.c"
#undef dm_sdk_ounce
#undef g_ft
#include <unistd.h>

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
void crash_install(void);
static _Atomic int test_switch2;
int dm_sdk_ounce(void) { return atomic_load_explicit(&test_switch2, memory_order_relaxed); }

#define P(name) ((NVNT_##name)nvn_lookup(#name))
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
static void require(int ok, const char *label) { CHECK(ok, label); if (!ok) exit(2); }

enum {
    POOL_BYTES    = 0x200000,
    COMMAND_BYTES = 0x20000,
    DESCRIPTORS   = 0x20000,
    SSBO_OFF      = 0x30000,
    READBACK_OFF  = 0x40000,
    TEX3D_OFF     = 0x60000,
    TEX2D_A_OFF   = 0x80000,
    TEX2D_B_OFF   = 0xA0000,
    TEX2D_C_OFF   = 0xC0000,
    BUF_IMG_OFF   = 0xE0000,
    GLYPH_OFF     = 0x100000,
    BC1_OFF       = 0x120000,
    CPU_R8_OFF    = 0x140000,
    BUF_F32_OFF   = 0x160000,
    BUF_RGBA32F_OFF = 0x180000,
    POOL_IDS      = 384,
};

static NVNdevice device;
static NVNqueue queue;
static NVNcommandBuffer command;
static NVNmemoryPool pool;
static NVNtexturePool textures;
static NVNbufferAddress base;
static uint8_t *memory;
static NSMutableArray *keep_shaders;

static void submit_and_wait(NVNcommandHandle h) {
    NVNsync sync; P(nvnSyncInitialize)(&sync, &device);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    P(nvnQueueFenceSync)(&queue, &sync, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNsyncWaitResult r = P(nvnSyncWait)(&sync, 5000000000ull);
    require(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "queue fence completes");
    CHECK(!mtl_last_commit_error(), "no Metal execution error");
    P(nvnSyncFinalize)(&sync);
}

static void make_program(NVNprogram *prog, id<MTLLibrary> lib, NSString *fn_name, const char *key, nvn_refl rf) {
    require(P(nvnProgramInitialize)(prog, &device), "program initializes");
    NvShader *sh = [NvShader new];
    [keep_shaders addObject:sh];
    sh->stage = 5;
    sh->fn = [lib newFunctionWithName:fn_name];
    require(sh->fn != nil, "shader function compiles");
    sh->ae = [sh->fn newArgumentEncoderWithBufferIndex:0];
    require(sh->ae != nil, "argument encoder builds");
    sh->arg_len = sh->ae.encodedLength;
    strlcpy(sh->key, key, sizeof sh->key);
    nvn_refl_free(&sh->rf);
    sh->rf = rf;
    if (rf.nb && rf.b) {
        sh->rf.b = calloc((size_t)rf.nb, sizeof(nvn_rbind));
        memcpy(sh->rf.b, rf.b, (size_t)rf.nb * sizeof(nvn_rbind));
        sh->rf.b_cap = (uint16_t)rf.nb;
    } else {
        sh->rf.b = NULL;
        sh->rf.b_cap = 0;
    }
    NvProg *np = [NvProg new];
    np->sh[5] = sh;
    prog_t *p = (prog_t *)prog;
    p->serial = nvn_new_serial();
    serial_put(p->serial, np);
}

int main(void) { @autoreleasepool {
    alarm(90);
    require(!setvbuf(stdout, NULL, _IONBF, 0), "unbuffered stdout");
    crash_install();
    setenv("DM_PSO_ARCHIVE", "off", 1);
    setenv("DM_PSO_PREBUILD", "0", 1);
    setenv("DM_PSO_USER", "/dev/null", 1);
    setenv("DM_PSO_RECORD", "/dev/null", 1);
    mtl_init();
    keep_shaders = [NSMutableArray array];

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "template<typename P> static inline __attribute__((always_inline)) auto dm_buffer_read(constant P* p, uint i, uint c)\n"
        "{\n    uint b = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(p) + p->bias)[i];\n"
        "    uint m = c + b;\n    return (&p->e[0])[i].read(m < b ? c : m);\n}\n"
        "template<typename P, typename V> static inline __attribute__((always_inline)) void dm_buffer_write(constant P* p, uint i, V v, uint c)\n"
        "{\n    uint b = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(p) + p->bias)[i];\n"
        "    uint m = c + b;\n    (&p->e[0])[i].write(v, m < b ? c : m);\n}\n"
        "template<typename P> static inline __attribute__((always_inline)) uint dm_buffer_width(constant P* p, uint i)\n"
        "{\n    uint b = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(p) + p->bias)[i];\n"
        "    return (&p->e[0])[i].get_width() - b;\n}\n"
        "struct spvPool_3d { uint n; ulong seen; array<texture3d<uint, access::read_write>, 1> e; };\n"
        "struct Args3d { constant spvPool_3d* img [[id(0)]]; device uint* ssbo [[id(1)]]; };\n"
        "kernel void write_3d_from_ssbo(constant Args3d& d [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
        "    uint h0 = d.ssbo[0] & 0xfffffu;\n"
        "    uint h1 = d.ssbo[1] & 0xfffffu;\n"
        "    uint i0 = min(h0, d.img->n);\n"
        "    uint i1 = min(h1, d.img->n);\n"
        "    if (tid == 0) {\n"
        "        (&d.img->e[0])[i0].write(uint4(0x55aa1234u, 0, 0, 0), uint3(2, 1, 1));\n"
        "        (&d.img->e[0])[i1].write(uint4(0xdeadbeefu, 0, 0, 0), uint3(0, 0, 0));\n"
        "    }\n"
        "}\n"
        "struct spvPool_2d { uint n; ulong seen; array<texture2d<uint, access::read_write>, 1> e; };\n"
        "struct C2 { uint4 _m0[256]; };\n"
        "struct Args2d { constant spvPool_2d* img [[id(0)]]; constant C2* c2 [[id(1)]]; };\n"
        "kernel void write_2d_from_c2(constant Args2d& d [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
        "    // DMSH_C2_IMG = 0x120 (vec4 index 18), stride 8 bytes: slot 0 in _m0[18].x, slot 1 in _m0[18].z\n"
        "    uint h = (tid == 0) ? d.c2->_m0[18].x : d.c2->_m0[18].z;\n"
        "    uint i = min(h & 0xfffffu, d.img->n);\n"
        "    (&d.img->e[0])[i].write(uint4(tid == 0 ? 0x11112222u : 0x33334444u, 0, 0, 0), uint2(1, 1));\n"
        "}\n"
        "struct spvPool_buf { uint n; uint bias; ulong seen; array<texture_buffer<uint, access::read_write>, 1> e; };\n"
        "struct ArgsBuf { constant spvPool_buf* img [[id(0)]]; device uint* ssbo [[id(1)]]; };\n"
        "kernel void rw_buf_from_ssbo(constant ArgsBuf& d [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
        "    uint i = min(d.ssbo[0] & 0xfffffu, d.img->n);\n"
        "    dm_buffer_write(d.img, i, uint4(0xdead0000u + tid, 0, 0, 0), tid);\n"
        "    if (tid == 0) {\n"
        "        dm_buffer_write(d.img, i, uint4(0xbadbadu, 0, 0, 0), 0xffffffffu);\n"
        "        d.ssbo[1] = dm_buffer_width(d.img, i);\n"
        "    }\n"
        "    threadgroup_barrier(mem_flags::mem_texture);\n"
        "    d.ssbo[2 + tid] = dm_buffer_read(d.img, i, tid).x;\n"
        "}\n"
        "kernel void atomic_buf_from_ssbo(constant ArgsBuf& d [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
        "    uint i = min(d.ssbo[tid] & 0xfffffu, d.img->n);\n"
        "    uint bias = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(d.img) + d.img->bias)[i];\n"
        "    d.ssbo[2 + tid] = (&d.img->e[0])[i].atomic_fetch_add(bias, 4u).x;\n"
        "}\n"
        "struct ArgsBufDirect { texture_buffer<uint, access::read_write> img [[id(0)]]; constant uint* tbias [[id(1)]]; device uint* ssbo [[id(2)]]; };\n"
        "kernel void atomic_buf_direct(constant ArgsBufDirect& d [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
        "    if (tid == 0) d.ssbo[2] = d.img.atomic_fetch_add(d.tbias[0], 5u).x;\n"
        "}\n"
        "struct PoolR8 { uint n; ulong seen; array<texture2d<float, access::write>, 1> e; };\n"
        "struct ArgsR8 { constant PoolR8* img [[id(0)]]; const device uint* ids [[id(1)]]; };\n"
        "kernel void write_implicit_r8(constant ArgsR8& d [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
        "    uint i = min(d.ids[tid] & 0xfffffu, d.img->n);\n"
        "    (&d.img->e[0])[i].write(float4(1), uint2(0));\n"
        "}\n"
        "struct ArgsDirect2d { texture2d<float, access::write> img [[id(0)]]; };\n"
        "kernel void write_direct_2d(constant ArgsDirect2d& d [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
        "    if (tid == 0) d.img.write(float4(1), uint2(0));\n"
        "}\n"
        options:nil error:&err];
    if (!lib) fprintf(stderr, "%s\n", err.localizedDescription.UTF8String);
    require(lib != nil, "test Metal shaders compile");

    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db); require(P(nvnDeviceInitialize)(&device, &db), "device initializes");
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &device);
    require(P(nvnQueueInitialize)(&queue, &qb), "queue initializes");
    require(!posix_memalign((void **)&memory, (size_t)getpagesize(), POOL_BYTES), "aligned pool storage");
    memset(memory, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &device);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, memory, POOL_BYTES); P(nvnMemoryPoolBuilderSetFlags)(&pb, 0x24);
    require(P(nvnMemoryPoolInitialize)(&pool, &pb), "memory pool initializes");
    base = P(nvnMemoryPoolGetBufferAddress)(&pool); require(base != 0, "pool GPU address");
    require(P(nvnTexturePoolInitialize)(&textures, &pool, DESCRIPTORS, POOL_IDS), "texture pool initializes");
    require(P(nvnCommandBufferInitialize)(&command, &device), "command buffer initializes");
    P(nvnCommandBufferAddCommandMemory)(&command, &pool, 0, COMMAND_BYTES);

    // 1. 3D image pool with handle from SSBO + unrelated 2D IMAGE texture in same pool
    NVNtexture tex3d, tex2d_unrelated;
    {
        NVNtextureBuilder tb = {0};
        P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
        P(nvnTextureBuilderSetFlags)(&tb, NVN_TEXTURE_FLAGS_IMAGE);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_3D);
        P(nvnTextureBuilderSetSize3D)(&tb, 4, 4, 2);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R32UI);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, TEX3D_OFF);
        require(P(nvnTextureInitialize)(&tex3d, &tb), "3D image initializes");
        P(nvnTexturePoolRegisterImage)(&textures, 300, &tex3d, NULL);

        P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
        P(nvnTextureBuilderSetFlags)(&tb, NVN_TEXTURE_FLAGS_IMAGE);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
        P(nvnTextureBuilderSetSize2D)(&tb, 4, 4);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R32UI);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, TEX2D_A_OFF);
        require(P(nvnTextureInitialize)(&tex2d_unrelated, &tb), "unrelated 2D image initializes");
        P(nvnTexturePoolRegisterImage)(&textures, 301, &tex2d_unrelated, NULL);
    }
    NVNprogram prog3d;
    {
        nvn_rbind _b[2] = {0}; nvn_refl rf = {.b = _b}; rf.nb = 2; rf.bindless = 1; rf.pool = 1; rf.tg[0] = rf.tg[1] = rf.tg[2] = 1;
        rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMGP, .rw = 1, .dtt = MTLTextureType3D, .dpf = NVN_DPF_UINT, .aid = 0};
        rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 1};
        make_program(&prog3d, lib, @"write_3d_from_ssbo", "imgp3d0000000001", rf);
    }
    ((uint32_t *)(memory + SSBO_OFF))[0] = 300;
    ((uint32_t *)(memory + SSBO_OFF))[1] = 301;   // 2D image ID: must hit 3D write sink, never touch tex2d_unrelated
    P(nvnMemoryPoolFlushMappedRange)(&pool, SSBO_OFF, 64);
    uint8_t red157_before = g_red_once[157], red32_before = g_red_once[32], red106_before = g_red_once[106];
    P(nvnCommandBufferBeginRecording)(&command);
    P(nvnCommandBufferSetTexturePool)(&command, &textures);
    P(nvnCommandBufferBindProgram)(&command, &prog3d, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
    P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
    const NVNcopyRegion reg3d = {0, 0, 0, 4, 4, 2};
    const NVNcopyRegion reg2d = {0, 0, 0, 4, 4, 1};
    P(nvnCommandBufferCopyTextureToBuffer)(&command, &tex3d, NULL, &reg3d, base + READBACK_OFF, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&command, &tex2d_unrelated, NULL, &reg2d, base + READBACK_OFF + 0x1000, 0);
    submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
    uint32_t *rb3d = (uint32_t *)(memory + READBACK_OFF);
    uint32_t *rb2d = (uint32_t *)(memory + READBACK_OFF + 0x1000);
    CHECK(rb3d[1 * 16 + 1 * 4 + 2] == 0x55aa1234u, "3D img_pool wrote voxel (2,1,1) via handle from SSBO");
    CHECK(rb2d[0] == 0, "unrelated 2D image ID in 3D img_pool hit write sink, leaving 2D texture untouched");
    CHECK(g_red_once[157] == red157_before && g_red_once[32] == red32_before && g_red_once[106] == red106_before, "3D img_pool skipped unrelated 2D image with zero [RED] mismatch logs");

    // 2. c2-picked 2D image pool (no tex_dyn_slots): one texture registered with RegisterTexture (no IMAGE flag!) and one with RegisterImage
    NVNtexture tex2d_regtex, tex2d_regimg;
    {
        NVNtextureBuilder tb = {0};
        P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
        P(nvnTextureBuilderSetSize2D)(&tb, 4, 4);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R32UI);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, TEX2D_B_OFF);
        require(P(nvnTextureInitialize)(&tex2d_regtex, &tb), "RegisterTexture-only 2D texture initializes");
        P(nvnTexturePoolRegisterTexture)(&textures, 310, &tex2d_regtex, NULL);   // deliberately NO IMAGE flag and RegisterTexture

        P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
        P(nvnTextureBuilderSetSize2D)(&tb, 4, 4);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R32UI);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, TEX2D_C_OFF);
        require(P(nvnTextureInitialize)(&tex2d_regimg, &tb), "RegisterImage 2D texture initializes");
        P(nvnTexturePoolRegisterImage)(&textures, 311, &tex2d_regimg, NULL);
    }
    NVNprogram prog2d;
    {
        nvn_rbind _b[2] = {0}; nvn_refl rf = {.b = _b}; rf.nb = 2; rf.bindless = 1; rf.pool = 1; rf.drv_read[2] = 1; rf.tg[0] = 2; rf.tg[1] = rf.tg[2] = 1;
        rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMGP, .rw = 1, .dtt = MTLTextureType2D, .dpf = NVN_DPF_UINT, .aid = 0};
        rf.b[1] = (nvn_rbind){.kind = NVN_RB_DRV2, .aid = 1};
        make_program(&prog2d, lib, @"write_2d_from_c2", "imgp2d0000000002", rf);
    }
    NVNimageHandle ihs[2] = { P(nvnDeviceGetImageHandle)(&device, 310), P(nvnDeviceGetImageHandle)(&device, 311) };
    P(nvnCommandBufferBeginRecording)(&command);
    P(nvnCommandBufferSetTexturePool)(&command, &textures);
    P(nvnCommandBufferBindProgram)(&command, &prog2d, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindImages)(&command, NVN_SHADER_STAGE_COMPUTE, 0, 2, ihs);
    P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
    P(nvnCommandBufferCopyTextureToBuffer)(&command, &tex2d_regtex, NULL, &reg2d, base + READBACK_OFF + 0x2000, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&command, &tex2d_regimg, NULL, &reg2d, base + READBACK_OFF + 0x3000, 0);
    submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
    CHECK(((uint32_t *)(memory + READBACK_OFF + 0x2000))[1 * 4 + 1] == 0x11112222u, "c2-picked img_pool wrote RegisterTexture-only bound image (slot 0)");
    CHECK(((uint32_t *)(memory + READBACK_OFF + 0x3000))[1 * 4 + 1] == 0x33334444u, "c2-picked img_pool wrote RegisterImage bound image (slot 1)");

    // 3. Unaligned 1D buffer image pool (p->bias + dm_buffer_write / read / width + negative-coord guard)
    NVNtexture texbuf;
    {
        NVNtextureBuilder tb = {0};
        P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
        P(nvnTextureBuilderSetFlags)(&tb, NVN_TEXTURE_FLAGS_IMAGE);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_BUFFER);
        P(nvnTextureBuilderSetSize1D)(&tb, 8);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R32UI);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, BUF_IMG_OFF + 4);   // 4-byte unaligned offset -> lead >= 1
        require(P(nvnTextureInitialize)(&texbuf, &tb), "unaligned buffer image initializes");
        P(nvnTexturePoolRegisterImage)(&textures, 320, &texbuf, NULL);
    }
    NVNprogram progbuf;
    {
        nvn_rbind _b[2] = {0}; nvn_refl rf = {.b = _b}; rf.nb = 2; rf.bindless = 1; rf.pool = 1; rf.tg[0] = 8; rf.tg[1] = rf.tg[2] = 1;
        rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMGP, .rw = 1, .dtt = MTLTextureTypeTextureBuffer, .dpf = NVN_DPF_UINT, .aid = 0};
        rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 1, .rw = 1};
        make_program(&progbuf, lib, @"rw_buf_from_ssbo", "imgpbf0000000003", rf);
    }
    memset(memory + BUF_IMG_OFF, 0, 64);
    memset(memory + SSBO_OFF, 0, 64);
    ((uint32_t *)(memory + SSBO_OFF))[0] = 320;
    P(nvnMemoryPoolFlushMappedRange)(&pool, BUF_IMG_OFF, 64);
    P(nvnMemoryPoolFlushMappedRange)(&pool, SSBO_OFF, 64);
    P(nvnCommandBufferBeginRecording)(&command);
    P(nvnCommandBufferSetTexturePool)(&command, &textures);
    P(nvnCommandBufferBindProgram)(&command, &progbuf, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
    P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
    submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
    uint32_t *buf_words = (uint32_t *)(memory + BUF_IMG_OFF);
    uint32_t *ssbo_words = (uint32_t *)(memory + SSBO_OFF);
    CHECK(buf_words[0] == 0, "negative-coordinate dm_buffer_write did not clobber guard word before unaligned buffer image");
    CHECK(ssbo_words[1] == 8u, "dm_buffer_width returned logical width (8), not aligned view width");
    int buf_ok = 1, rd_ok = 1;
    for (int i = 0; i < 8; i++) {
        buf_ok &= (buf_words[1 + i] == 0xdead0000u + (uint32_t)i);
        rd_ok &= (ssbo_words[2 + i] == 0xdead0000u + (uint32_t)i);
    }
    if (!buf_ok || !rd_ok) fprintf(stderr, "  buf[0..4]=%#x %#x %#x %#x %#x  rd[0..3]=%#x %#x %#x %#x\n", buf_words[0], buf_words[1], buf_words[2], buf_words[3], buf_words[4], ssbo_words[2], ssbo_words[3], ssbo_words[4], ssbo_words[5]);
    CHECK(buf_ok, "unaligned buffer img_pool dm_buffer_write wrote every element at offset +4");
    CHECK(rd_ok, "unaligned buffer img_pool dm_buffer_read read back every element at offset +4");

    // 4. g_psnap_gen increments when img_pool_gpu rebuilds after a new registration
    uint64_t pgen_before = g_psnap_gen;
    P(nvnTexturePoolRegisterImage)(&textures, 330, &tex3d, NULL);
    os_unfair_lock_lock(&g_rmu);
    nvn_rbind rb_probe = {.kind = NVN_RB_IMGP, .rw = 1, .dtt = MTLTextureType3D, .dpf = NVN_DPF_UINT};
    __unsafe_unretained id<MTLBuffer> pb_out = nil;
    uint64_t gpu_after = img_pool_gpu(&rb_probe, 0, &pb_out);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(gpu_after != 0 && pb_out != nil && g_psnap_gen > pgen_before, "img_pool_gpu rebuild bumps g_psnap_gen for argument-block invalidation");

    // A retired image view stays cached while the owner holds it, and refreshes into a separate argument buffer when forced to drop (e.g. storage takeover).
    uint64_t retired_serial = ((tex_t *)&tex2d_regimg)->serial;
    treg_retire_serial(retired_serial);
    own_note(retired_serial);
    nvn_rbind refresh_bind = {.kind = NVN_RB_IMGP, .rw = 1, .dtt = MTLTextureType2D, .dpf = NVN_DPF_UINT};
    mtl_sub_begin();
    __unsafe_unretained id<MTLBuffer> refresh_out = nil;
    os_unfair_lock_lock(&g_rmu);
    img_pool_gpu(&refresh_bind, 0, &refresh_out);
    id<MTLBuffer> earlier = refresh_out;
    require(earlier && g_treg[311].in_transient && g_treg[311].view, "the retired image resolves and is tracked for owner-driven retirement");
    const uint64_t *before = (const uint64_t *)((const uint8_t *)earlier.contents + DMSH_POOL_HEAD);
    const uint64_t stable_rid = before[310], retired_rid = before[311];
    const uint64_t old_reg = g_reg_gen, old_ser = g_ser_gen;
    os_unfair_lock_unlock(&g_rmu);
    require(mtl_wait(mtl_sub_commit(), 5000000000ull), "the image-pool submission completes");
    require(g_treg[311].view != NULL, "the owner-held retired image view stays cached across a plain submission");
    // Simulate a storage takeover / forced drop of retired views at submission end.
    os_unfair_lock_lock(&g_rmu);
    treg_drop_transient_all(1);
    os_unfair_lock_unlock(&g_rmu);
    require(!g_treg[311].view, "the retired image view is dropped on takeover");
    mtl_sub_begin();
    os_unfair_lock_lock(&g_rmu);
    require(g_reg_gen == old_reg && g_ser_gen == old_ser, "only the retired-view generation changed before the refresh");
    img_pool_gpu(&refresh_bind, 0, &refresh_out);
    require(refresh_out && refresh_out != earlier, "refresh writes a separate argument buffer");
    const uint64_t *after = (const uint64_t *)((const uint8_t *)refresh_out.contents + DMSH_POOL_HEAD);
    CHECK(after[310] == stable_rid, "refresh keeps the stable image's resource ID");
    CHECK(g_treg[311].view && after[311] == g_treg[311].view_rid, "refresh resolves the retired image again");
    CHECK(before[310] == stable_rid && before[311] == retired_rid, "refresh preserves the original table's contents");
    os_unfair_lock_unlock(&g_rmu);
    require(mtl_wait(mtl_sub_commit(), 5000000000ull), "the refreshed image-pool submission completes");

    // 5. Neither descriptor has IMAGE or appears in a BindImages call. R8 can be written through a float image, and BC1 uses the sink.
    atomic_store_explicit(&test_switch2, 1, memory_order_relaxed);
    NVNtexture glyph, compressed, cpu_r8;
    {
        NVNtextureBuilder tb = {0};
        P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
        P(nvnTextureBuilderSetSize2D)(&tb, 4, 4);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R8);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, GLYPH_OFF);
        require(P(nvnTextureInitialize)(&glyph, &tb), "flagless R8 image initializes");
        P(nvnTexturePoolRegisterTexture)(&textures, 340, &glyph, NULL);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA_DXT1);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, BC1_OFF);
        require(P(nvnTextureInitialize)(&compressed, &tb), "flagless compressed texture initializes");
        P(nvnTexturePoolRegisterTexture)(&textures, 341, &compressed, NULL);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R8);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, CPU_R8_OFF);
        require(P(nvnTextureInitialize)(&cpu_r8, &tb), "unflushed CPU-fed texture initializes");
        memory[CPU_R8_OFF] = 0x55;
        P(nvnTexturePoolRegisterTexture)(&textures, 342, &cpu_r8, NULL);
    }
    NVNprogram prog_r8, prog_atomic;
    {
        nvn_rbind _b[2] = {0}; nvn_refl rf = {.b = _b}; rf.nb = 2; rf.bindless = 1; rf.pool = 1; rf.tg[0] = 2; rf.tg[1] = rf.tg[2] = 1;
        rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMGP, .rw = 1, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .aid = 0};
        rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 1};
        make_program(&prog_r8, lib, @"write_implicit_r8", "imgp2d0000000005", rf);
        rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMGP, .rw = 1, .atom = 1, .dtt = MTLTextureTypeTextureBuffer, .dpf = NVN_DPF_UINT, .aid = 0};
        rf.b[1].rw = 1;
        make_program(&prog_atomic, lib, @"atomic_buf_from_ssbo", "imgpbf0000000006", rf);
    }
    ssbo_words[0] = 340; ssbo_words[1] = 341;
    P(nvnMemoryPoolFlushMappedRange)(&pool, SSBO_OFF, 64);
    P(nvnCommandBufferBeginRecording)(&command);
    P(nvnCommandBufferSetTexturePool)(&command, &textures);
    P(nvnCommandBufferBindProgram)(&command, &prog_r8, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
    P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
    P(nvnCommandBufferCopyTextureToBuffer)(&command, &glyph, NULL, &reg2d, base + READBACK_OFF + 0x4000, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&command, &cpu_r8, NULL, &reg2d, base + READBACK_OFF + 0x6000, 0);
    submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
    CHECK(memory[READBACK_OFF + 0x4000] == 255, "NVN2 image pool writes a flagless compatible color texture");
    CHECK(!tex_made((const tex_t *)&compressed), "writable image pool skips compressed textures without materializing them");
    os_unfair_lock_lock(&g_rmu);
    nvn_rbind ro_float_pool = {.kind = NVN_RB_IMGP, .rw = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    __unsafe_unretained id<MTLBuffer> ro_table = nil;
    img_pool_gpu(&ro_float_pool, 0, &ro_table);
    const uint32_t *ro_head = ro_table.contents;
    const uint64_t *ro_slots = (const uint64_t *)((const uint8_t *)ro_head + DMSH_POOL_HEAD);
    CHECK(ro_slots[341] == ro_slots[*ro_head], "read-only image pool maps compressed descriptors to the sink");
    CHECK(!tex_made((const tex_t *)&compressed), "read-only image pool skips compressed textures without materializing them");
    os_unfair_lock_unlock(&g_rmu);
    id<MTLTexture> bc = tex_mtl((const tex_t *)&compressed);
    CHECK(bc && !(bc.usage & MTLTextureUsageShaderWrite), "the compressed texture is resolved without shader write usage");
    CHECK(memory[READBACK_OFF + 0x6000] == 0x55, "a matching CPU-fed texture retains its unflushed contents");
    os_unfair_lock_lock(&g_rmu);
    nvn_rbind float_pool = {.kind = NVN_RB_IMGP, .rw = 1, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    __unsafe_unretained id<MTLBuffer> float_table = nil;
    img_pool_gpu(&float_pool, 0, &float_table);
    const uint32_t *float_head = float_table.contents;
    const uint64_t *float_slots = (const uint64_t *)((const uint8_t *)float_head + DMSH_POOL_HEAD);
    CHECK(float_slots[341] == float_slots[*float_head], "the compressed descriptor uses the write sink");
    os_unfair_lock_unlock(&g_rmu);
    tex_t unsupported = *(const tex_t *)&glyph;
    unsupported.d.format = NVN_FORMAT_DEPTH16;
    CHECK(!img_usage(&unsupported, MTLPixelFormatDepth16Unorm), "implicit depth texture retains its original usage");
    unsupported.d.format = NVN_FORMAT_R8;
    unsupported.d.samples = 4;
    CHECK(!img_usage(&unsupported, MTLPixelFormatR8Unorm), "implicit multisampled texture retains its original usage");

    // Select both the unaligned BUFFER descriptor and an invalid ID. The latter must have an atomic-capable sink.
    ssbo_words[0] = 320; ssbo_words[1] = 0xfffff;
    P(nvnMemoryPoolFlushMappedRange)(&pool, SSBO_OFF, 64);
    P(nvnCommandBufferBeginRecording)(&command);
    P(nvnCommandBufferSetTexturePool)(&command, &textures);
    P(nvnCommandBufferBindProgram)(&command, &prog_atomic, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
    P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
    submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
    CHECK(buf_words[0] == 0 && buf_words[1] == 0xdead0004u && buf_words[2] == 0xdead0001u, "image pool atomic increments only the addressed texel at offset +4");
    CHECK(ssbo_words[2] == 0xdead0000u, "image pool atomic returns the old texel");
    os_unfair_lock_lock(&g_rmu);
    nvn_rbind atomic_pool = {.kind = NVN_RB_IMGP, .rw = 1, .atom = 1, .dtt = MTLTextureTypeTextureBuffer, .dpf = NVN_DPF_UINT};
    __unsafe_unretained id<MTLBuffer> atomic_table = nil, write_table = nil;
    img_pool_gpu(&atomic_pool, 0, &atomic_table);
    uint32_t *atomic_head = atomic_table.contents;
    uint64_t *atomic_slots = (uint64_t *)((uint8_t *)atomic_head + DMSH_POOL_HEAD);
    CHECK(atomic_slots[*atomic_head] == dummy_img_atomic(atomic_pool.dtt, atomic_pool.dpf, 0).gpuResourceID._impl, "out-of-range ID has the atomic sink");
    atomic_pool.atom = 0;
    CHECK(img_pool_gpu(&atomic_pool, 0, &write_table) != atomic_table.gpuAddress, "ordinary and atomic pools with matching type and class use different tables");
    os_unfair_lock_unlock(&g_rmu);

    // 5b. Unaligned R32Float buffer texture (UE4 RecomputeTangents UAV, #4093) accessed atomically as uint:
    // both via bindless NVN_RB_IMGP (even after warming vc_set through a non-atomic uint pool) and via direct NVN_RB_IMG,
    // while a 16-byte RGBA32F buffer texture still maps to the atomic sink.
    NVNtexture texbuf_f32, texbuf_rgba32f;
    NVNprogram prog_atomic_direct;
    {
        NVNtextureBuilder tb = {0};
        P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_BUFFER);
        P(nvnTextureBuilderSetSize1D)(&tb, 8);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R32F);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, BUF_F32_OFF + 4);   // 4-byte unaligned offset -> lead >= 1
        require(P(nvnTextureInitialize)(&texbuf_f32, &tb), "unaligned R32F buffer texture initializes");
        P(nvnTexturePoolRegisterTexture)(&textures, 321, &texbuf_f32, NULL);

        P(nvnTextureBuilderSetSize1D)(&tb, 4);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA32F);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, BUF_RGBA32F_OFF);
        require(P(nvnTextureInitialize)(&texbuf_rgba32f, &tb), "RGBA32F buffer texture initializes");
        P(nvnTexturePoolRegisterImage)(&textures, 322, &texbuf_rgba32f, NULL);

        nvn_rbind _b[3] = {0}; nvn_refl rf = {.b = _b}; rf.nb = 3; rf.tbias_n = 1; rf.tg[0] = rf.tg[1] = rf.tg[2] = 1;
        rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMG, .reg = 0, .rw = 1, .atom = 1, .dtt = MTLTextureTypeTextureBuffer, .dpf = NVN_DPF_UINT, .aid = 0, .tbx = 1};
        rf.b[1] = (nvn_rbind){.kind = NVN_RB_TBIAS, .aid = 1};
        rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .rw = 1, .aid = 2};
        make_program(&prog_atomic_direct, lib, @"atomic_buf_direct", "imgpbf0000000007", rf);
    }
    uint32_t *f32_words = (uint32_t *)(memory + BUF_F32_OFF);
    uint32_t *rgba32f_words = (uint32_t *)(memory + BUF_RGBA32F_OFF);
    memset(f32_words, 0, 64);
    f32_words[1] = 0x12340000u;
    rgba32f_words[0] = 0x77777777u;
    P(nvnMemoryPoolFlushMappedRange)(&pool, BUF_F32_OFF, 64);
    P(nvnMemoryPoolFlushMappedRange)(&pool, BUF_RGBA32F_OFF, 64);
    // Warm vc_set for tid=321 via a non-atomic uint image pool first to ensure the cached buffer view is atomic-capable.
    os_unfair_lock_lock(&g_rmu);
    {
        nvn_rbind rw_uint_pool = {.kind = NVN_RB_IMGP, .rw = 1, .atom = 0, .dtt = MTLTextureTypeTextureBuffer, .dpf = NVN_DPF_UINT};
        __unsafe_unretained id<MTLBuffer> tmp_tbl = nil;
        img_pool_gpu(&rw_uint_pool, 0, &tmp_tbl);
    }
    os_unfair_lock_unlock(&g_rmu);
    ssbo_words[0] = 321; ssbo_words[1] = 322; ssbo_words[2] = 0; ssbo_words[3] = 0;
    P(nvnMemoryPoolFlushMappedRange)(&pool, SSBO_OFF, 64);
    P(nvnCommandBufferBeginRecording)(&command);
    P(nvnCommandBufferSetTexturePool)(&command, &textures);
    P(nvnCommandBufferBindProgram)(&command, &prog_atomic, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
    P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
    submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
    CHECK(f32_words[0] == 0 && f32_words[1] == 0x12340004u, "atomic uint image pool increments unaligned R32F buffer texture at offset +4");
    CHECK(ssbo_words[2] == 0x12340000u, "atomic uint image pool returns prior R32F raw bits");
    CHECK(rgba32f_words[0] == 0x77777777u, "32-bit atomic image pool maps 16-byte RGBA32F buffer texture to atomic sink");

    uint8_t red93_before = g_red_once[93], red32_direct_before = g_red_once[32];
    NVNimageHandle ih_f32 = P(nvnDeviceGetImageHandle)(&device, 321);
    P(nvnCommandBufferBeginRecording)(&command);
    P(nvnCommandBufferSetTexturePool)(&command, &textures);
    P(nvnCommandBufferBindProgram)(&command, &prog_atomic_direct, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindImages)(&command, NVN_SHADER_STAGE_COMPUTE, 0, 1, &ih_f32);
    P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
    P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
    submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
    CHECK(f32_words[0] == 0 && f32_words[1] == 0x12340009u, "direct atomic uint image slot increments unaligned R32F buffer texture at offset +4");
    CHECK(ssbo_words[2] == 0x12340004u, "direct atomic uint image slot returns prior R32F raw bits");
    CHECK(g_red_once[93] == red93_before && g_red_once[32] == red32_direct_before, "direct atomic R32F buffer slot logs zero [RED] errors");

    // 6. Injected pool_table_take allocation failures in img_pool_gpu (rebuild path, same-submission
    // patch path, and new-submission patch+rebuild fallback with live GPU execution under Metal validation).
    {
        P(nvnQueueFinish)(&queue);
        size_t saved_cap = g_pool_spare_cap;
        g_pool_spare_cap = 0;
        os_unfair_lock_lock(&g_rmu);
        while (g_npool_spare) defer_obj_release(spare_out(0));

        // 6a. First-ever rebuild allocation failure (no existing img_pool slot for this kind).
        nvn_rbind fresh_pool = {.kind = NVN_RB_IMGP, .rw = 1, .dtt = MTLTextureType2DArray, .dpf = NVN_DPF_UINT};
        uint64_t builds0 = g_stat_ipool_builds;
        __unsafe_unretained id<MTLBuffer> fb = nil;
        g_pool_table_fail = -1;
        uint64_t fb_gpu = img_pool_gpu(&fresh_pool, 0, &fb);
        g_pool_table_fail = 0;
        CHECK(g_pool_walk == 0, "image-pool rebuild failure leaves g_pool_walk cleared");
        CHECK(fb == g_pool_fallback_buf && fb_gpu >= fb.gpuAddress, "initial image-pool rebuild failure returns the pre-allocated fallback buffer");
        const uint8_t *fc = (const uint8_t *)fb.contents + (fb_gpu - fb.gpuAddress);
        CHECK(*(const uint32_t *)(const void *)fc == 0, "image-pool fallback table has bound n = 0");
        CHECK(*(const uint64_t *)(const void *)(fc + DMSH_POOL_HEAD) == dummy_img(fresh_pool.dtt, fresh_pool.dpf).gpuResourceID._impl, "image-pool fallback table holds the matching write sink at e[0]");
        CHECK(g_red_once[187] > 0 && g_stat_ipool_builds == builds0, "initial image-pool rebuild failure logs RED_ONCE 187 without counting a build");
        __unsafe_unretained id<MTLBuffer> built_ok = nil;
        img_pool_gpu(&fresh_pool, 0, &built_ok);
        CHECK(built_ok && built_ok != g_pool_fallback_buf && g_stat_ipool_builds == builds0 + 1, "subsequent image-pool lookup builds cleanly once allocation recovers");

        // 6b. Patch failure in the same submission: keeps the resident table untouched and recovers on the next lookup.
        __unsafe_unretained id<MTLBuffer> prev_buf = nil;
        uint64_t prev_gpu = img_pool_gpu(&float_pool, 0, &prev_buf);
        img_pool *ip = NULL;
        for (int i = 0; i < IMG_POOLS; i++) if (g_ipool[i].buf == prev_buf) { ip = &g_ipool[i]; break; }
        require(ip != NULL, "matched float image pool entry");
        os_unfair_lock_unlock(&g_rmu);

        P(nvnTexturePoolRegisterImage)(&textures, 343, &glyph, NULL);
        os_unfair_lock_lock(&g_rmu);
        uint64_t rg_before = ip->rg, patched0 = g_stat_ipool_patched, ibuilds0 = g_stat_ipool_builds;
        g_pool_table_fail = -1;
        __unsafe_unretained id<MTLBuffer> kept = nil;
        uint64_t kept_gpu = img_pool_gpu(&float_pool, 0, &kept);
        g_pool_table_fail = 0;
        CHECK(g_pool_walk == 0, "image-pool patch failure restores g_pool_walk = 0");
        CHECK(kept == prev_buf && kept_gpu == prev_gpu, "same-submission image-pool patch+rebuild failure reuses the resident table");
        CHECK(ip->buf == prev_buf && ip->rg == rg_before && g_stat_ipool_patched == patched0 && g_stat_ipool_builds == ibuilds0, "failed image-pool patch leaves table metadata and lists untouched");
        __unsafe_unretained id<MTLBuffer> patched_ok = nil;
        img_pool_gpu(&float_pool, 0, &patched_ok);
        CHECK(patched_ok && patched_ok != prev_buf && g_stat_ipool_patched == patched0 + 1 && ip->rg == atomic_load(&g_reg_gen), "image-pool patch succeeds once allocation recovers");
        while (g_npool_spare) defer_obj_release(spare_out(0));
        os_unfair_lock_unlock(&g_rmu);

        // 6c. New-submission patch+rebuild failure on a live atomic buffer-image dispatch:
        // earlier-submission table must NOT be reused, and the GPU must execute safely against the atomic fallback table.
        P(nvnTexturePoolRegisterImage)(&textures, 344, &texbuf, NULL);
        uint32_t before_word1 = buf_words[1];
        ssbo_words[0] = 320; ssbo_words[1] = 344;
        P(nvnMemoryPoolFlushMappedRange)(&pool, SSBO_OFF, 64);
        os_unfair_lock_lock(&g_rmu);
        g_pool_table_fail = -1;
        os_unfair_lock_unlock(&g_rmu);
        P(nvnCommandBufferBeginRecording)(&command);
        P(nvnCommandBufferSetTexturePool)(&command, &textures);
        P(nvnCommandBufferBindProgram)(&command, &prog_atomic, NVN_SHADER_STAGE_COMPUTE_BIT);
        P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
        P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
        submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
        P(nvnQueueFinish)(&queue);
        os_unfair_lock_lock(&g_rmu);
        g_pool_table_fail = 0;
        g_pool_spare_cap = saved_cap;
        os_unfair_lock_unlock(&g_rmu);
        CHECK(buf_words[1] == before_word1, "fallback atomic dispatch writes to the atomic sink without mutating guest buffer");

        // Recovery dispatch after allocation is re-enabled must apply the atomic increment to texbuf again.
        P(nvnCommandBufferBeginRecording)(&command);
        P(nvnCommandBufferSetTexturePool)(&command, &textures);
        P(nvnCommandBufferBindProgram)(&command, &prog_atomic, NVN_SHADER_STAGE_COMPUTE_BIT);
        P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
        P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
        submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
        CHECK(buf_words[1] == before_word1 + 8u, "atomic image pool recovers cleanly after allocation failure and updates both registered IDs");

        // 6d. Ghost-evicted retired texture (r->evicted == 1) must be skipped by img_pool_elem instead of re-uploaded.
        NVNtexture ev_tex = {0};
        {
            NVNtextureBuilder tb = {0};
            P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
            P(nvnTextureBuilderSetFlags)(&tb, NVN_TEXTURE_FLAGS_IMAGE);
            P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
            P(nvnTextureBuilderSetSize2D)(&tb, 4, 4);
            P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8);
            P(nvnTextureBuilderSetStorage)(&tb, &pool, TEX2D_B_OFF + 0x2000);
            require(P(nvnTextureInitialize)(&ev_tex, &tb), "evicted image-pool test texture initializes");
            P(nvnTexturePoolRegisterImage)(&textures, 345, &ev_tex, NULL);
            P(nvnTextureFinalize)(&ev_tex);
        }
        os_unfair_lock_lock(&g_rmu);
        treg_drop_views(&g_treg[345]);
        g_treg[345].evicted = 1;
        uint64_t ev_rid = 0; int ev_flags = 0, ev_dead = 0;
        int ev_found = img_pool_elem(345, &float_pool, &ev_rid, NULL, &ev_flags, &ev_dead);
        CHECK(!ev_found && !g_treg[345].view, "img_pool_elem skips ghost-evicted retired texture instead of re-uploading it");
        os_unfair_lock_unlock(&g_rmu);
        P(nvnTexturePoolRegisterTexture)(&textures, 345, NULL, NULL);
    }

    // 7. Default-on lazy ShaderWrite for non-IMAGE NVN2 textures (DM_NVN_LAZY_SW=1):
    // - Non-IMAGE NVN2 textures start without ShaderWrite (preserving Apple Silicon lossless compression).
    // - Writable NVN_RB_IMGP latches its (target, class, atom) class, sweeps materialized matching g_treg entries
    //   and g_alias entries (including unregistered standalone textures and NvImageHeap families), and never materializes unmaterialized textures.
    // - Non-buffer NVN_DPF_FLOAT (SUST.P Unknown) latches cover FLOAT, UINT, and SINT formats (matching img_needs_class_view_pf),
    //   while NVN_DPF_UINT/SINT latches keep ordinary FLOAT textures compressed and atomic latches stay scoped to pf_atomic formats.
    // - Direct NVN_RB_IMG writes to a non-IMAGE NvImageHeap family upgrade all siblings via fam_decompress without latching the class.
    if (lazy_sw_on()) {
        P(nvnQueueFinish)(&queue);
        atomic_store_explicit(&test_switch2, 1, memory_order_relaxed);
        atomic_store_explicit(&g_nvn2_sw_latched_mask, 0, memory_order_release);
        atomic_store_explicit(&g_nvn2_sw_unlatched_made, 0, memory_order_release);
        os_unfair_lock_lock(&g_rmu);
        for (int j = 0; j < IMG_POOLS; j++) g_iprep[j].valid = 0;
        os_unfair_lock_unlock(&g_rmu);

        NVNtexture lz_f = {0}, lz_u = {0}, lz_r32u = {0}, lz_post = {0}, lz_post_alias = {0}, lz_unmat = {0};
        NVNtexture fam_hi = {0}, fam_lo = {0}, dir_hi = {0}, dir_lo = {0};
        {
            NVNtextureBuilder tb = {0};
            P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
            P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
            P(nvnTextureBuilderSetSize2D)(&tb, 4, 4);
            P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R8);
            P(nvnTextureBuilderSetStorage)(&tb, &pool, 0x1A0000);
            require(P(nvnTextureInitialize)(&lz_f, &tb), "lazy 2D/FLOAT texture initializes");
            P(nvnTexturePoolRegisterTexture)(&textures, 346, &lz_f, NULL);

            P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8UI);
            P(nvnTextureBuilderSetStorage)(&tb, &pool, 0x1A2000);
            require(P(nvnTextureInitialize)(&lz_u, &tb), "lazy 2D/RGBA8UI texture initializes");
            P(nvnTexturePoolRegisterTexture)(&textures, 347, &lz_u, NULL);

            P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R32UI);
            P(nvnTextureBuilderSetStorage)(&tb, &pool, 0x1A4000);
            require(P(nvnTextureInitialize)(&lz_r32u, &tb), "lazy 2D/R32UI texture initializes");
            P(nvnTexturePoolRegisterTexture)(&textures, 348, &lz_r32u, NULL);

            // Pre-latch texture materialized BEFORE latch and registered into g_treg AFTER latch.
            P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R8);
            P(nvnTextureBuilderSetStorage)(&tb, &pool, 0x1A6000);
            require(P(nvnTextureInitialize)(&lz_post, &tb), "pre-latch unregistered 2D/FLOAT texture initializes");

            // Unmaterialized CPU-backed texture registered before latch (must stay unmaterialized during latch sweep).
            P(nvnTextureBuilderSetStorage)(&tb, &pool, 0x1A8000);
            require(P(nvnTextureInitialize)(&lz_unmat, &tb), "unmaterialized CPU-backed texture initializes");
            P(nvnTexturePoolRegisterTexture)(&textures, 349, &lz_unmat, NULL);

            // Unregistered compressed NvImageHeap resolution family (32x32 + 16x16) to verify g_comp_fams sweep on latch.
            P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8);
            P(nvnTextureBuilderSetSize2D)(&tb, 32, 32);
            P(nvnTextureBuilderSetStorage)(&tb, &pool, 0x1B0000);
            require(P(nvnTextureInitialize)(&fam_hi, &tb), "lazy family hi texture initializes");
            P(nvnTextureBuilderSetSize2D)(&tb, 16, 16);
            require(P(nvnTextureInitialize)(&fam_lo, &tb), "lazy family lo texture initializes");

            // Second compressed NvImageHeap family for direct NVN_RB_IMG test (7c).
            P(nvnTextureBuilderSetSize2D)(&tb, 32, 32);
            P(nvnTextureBuilderSetStorage)(&tb, &pool, 0x1C0000);
            require(P(nvnTextureInitialize)(&dir_hi, &tb), "direct family hi texture initializes");
            P(nvnTextureBuilderSetSize2D)(&tb, 16, 16);
            require(P(nvnTextureInitialize)(&dir_lo, &tb), "direct family lo texture initializes");
            P(nvnTexturePoolRegisterTexture)(&textures, 351, &dir_hi, NULL);
            P(nvnTexturePoolRegisterTexture)(&textures, 352, &dir_lo, NULL);
        }

        // Materialize standalone textures before any NVN_RB_IMGP latch.
        id<MTLTexture> mt_f0 = tex_mtl((const tex_t *)&lz_f);
        id<MTLTexture> mt_u0 = tex_mtl((const tex_t *)&lz_u);
        id<MTLTexture> mt_r32u0 = tex_mtl((const tex_t *)&lz_r32u);
        id<MTLTexture> mt_post0 = tex_mtl((const tex_t *)&lz_post);
        CHECK(mt_f0 && !(mt_f0.usage & MTLTextureUsageShaderWrite), "unlatched NVN2 2D/FLOAT starts without ShaderWrite");
        CHECK(mt_u0 && !(mt_u0.usage & MTLTextureUsageShaderWrite), "unlatched NVN2 2D/RGBA8UI starts without ShaderWrite");
        CHECK(mt_r32u0 && !(mt_r32u0.usage & MTLTextureUsageShaderWrite), "unlatched NVN2 2D/R32UI starts without ShaderWrite");
        CHECK(mt_post0 && !(mt_post0.usage & MTLTextureUsageShaderWrite), "pre-latch unregistered 2D/FLOAT starts without ShaderWrite");
        CHECK(!tex_made((const tex_t *)&lz_unmat), "unmaterialized CPU texture is not materialized before latch");

        // Build an unregistered compressed NvImageHeap family pair without ShaderWrite.
        {
            MTLTextureDescriptor *fd_hi = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:32 height:32 mipmapped:NO];
            fd_hi.storageMode = MTLStorageModePrivate; fd_hi.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            fd_hi.allowGPUOptimizedContents = YES;
            MTLTextureDescriptor *fd_lo = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:16 height:16 mipmapped:NO];
            fd_lo.storageMode = MTLStorageModePrivate; fd_lo.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            fd_lo.allowGPUOptimizedContents = YES;
            MTLSizeAndAlign fsz = [g_dev heapTextureSizeAndAlignWithDescriptor:fd_hi];
            MTLHeapDescriptor *hd = [MTLHeapDescriptor new];
            hd.type = MTLHeapTypePlacement; hd.storageMode = MTLStorageModePrivate; hd.size = fsz.size ? fsz.size : 65536;
            id<MTLHeap> fheap = [g_dev newHeapWithDescriptor:hd];
            require(fheap != nil, "lazy family MTLHeap created");
            NvImageHeap *fo = [NvImageHeap new]; fo->heap = fheap; fo->compressed = 1;
            id<MTLTexture> mt_hi = [fheap newTextureWithDescriptor:fd_hi offset:0];
            id<MTLTexture> mt_lo = [fheap newTextureWithDescriptor:fd_lo offset:0];
            require(mt_hi && mt_lo, "lazy family textures created on heap");
            objc_setAssociatedObject(mt_hi, &g_image_heap_owner_key, fo, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
            objc_setAssociatedObject(mt_lo, &g_image_heap_owner_key, fo, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
            tex_t *t_hi = (tex_t *)&fam_hi, *t_lo = (tex_t *)&fam_lo;
            comp_fam_add((__bridge void *)fo, t_hi->pool, t_hi->off, t_hi->d.format);
            atomic_fetch_add(&g_image_heap_n, 1);
            atomic_fetch_add(&g_image_heap_comp_n, 1);
            alias_key ak_hi = tex_alias_key(t_hi), ak_lo = tex_alias_key(t_lo);
            tex_put(t_hi->serial, mt_hi);
            tex_put(t_lo->serial, mt_lo);
            os_unfair_lock_lock(&g_smu);
            own_alias_put_locked(&ak_hi, mt_hi, 0);
            own_alias_put_locked(&ak_lo, mt_lo, 0);
            os_unfair_lock_unlock(&g_smu);
            CHECK(!(mt_hi.usage & MTLTextureUsageShaderWrite) && !(mt_lo.usage & MTLTextureUsageShaderWrite), "unregistered compressed family starts without ShaderWrite");
        }

        // 7a. Direct NVN_RB_IMG write to a non-IMAGE compressed NvImageHeap family (before any NVN_RB_IMGP latch):
        // must upgrade both siblings via fam_decompress preserving offset-0 aliasing, without latching the 2D/FLOAT class.
        NVNprogram prog_dir_2d = {0};
        {
            nvn_rbind _b[1] = {0}; nvn_refl rf = {.b = _b}; rf.nb = 1; rf.tg[0] = rf.tg[1] = rf.tg[2] = 1;
            rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMG, .reg = 0, .rw = 1, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .aid = 0};
            make_program(&prog_dir_2d, lib, @"write_direct_2d", "imgp2d0000000008", rf);

            MTLTextureDescriptor *dd_hi = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:32 height:32 mipmapped:NO];
            dd_hi.storageMode = MTLStorageModePrivate; dd_hi.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            dd_hi.allowGPUOptimizedContents = YES;
            MTLTextureDescriptor *dd_lo = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:16 height:16 mipmapped:NO];
            dd_lo.storageMode = MTLStorageModePrivate; dd_lo.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            dd_lo.allowGPUOptimizedContents = YES;
            MTLSizeAndAlign dsz = [g_dev heapTextureSizeAndAlignWithDescriptor:dd_hi];
            MTLHeapDescriptor *hd = [MTLHeapDescriptor new];
            hd.type = MTLHeapTypePlacement; hd.storageMode = MTLStorageModePrivate; hd.size = dsz.size ? dsz.size : 65536;
            id<MTLHeap> dheap = [g_dev newHeapWithDescriptor:hd];
            require(dheap != nil, "direct family MTLHeap created");
            NvImageHeap *dfo = [NvImageHeap new]; dfo->heap = dheap; dfo->compressed = 1;
            id<MTLTexture> mt_dhi = [dheap newTextureWithDescriptor:dd_hi offset:0];
            id<MTLTexture> mt_dlo = [dheap newTextureWithDescriptor:dd_lo offset:0];
            require(mt_dhi && mt_dlo, "direct family textures created on heap");
            objc_setAssociatedObject(mt_dhi, &g_image_heap_owner_key, dfo, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
            objc_setAssociatedObject(mt_dlo, &g_image_heap_owner_key, dfo, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
            tex_t *t_dhi = (tex_t *)&dir_hi, *t_dlo = (tex_t *)&dir_lo;
            comp_fam_add((__bridge void *)dfo, t_dhi->pool, t_dhi->off, t_dhi->d.format);
            atomic_fetch_add(&g_image_heap_n, 1);
            atomic_fetch_add(&g_image_heap_comp_n, 1);
            alias_key ak_dhi = tex_alias_key(t_dhi), ak_dlo = tex_alias_key(t_dlo);
            tex_put(t_dhi->serial, mt_dhi);
            tex_put(t_dlo->serial, mt_dlo);
            os_unfair_lock_lock(&g_smu);
            own_alias_put_locked(&ak_dhi, mt_dhi, 0);
            own_alias_put_locked(&ak_dlo, mt_dlo, 0);
            os_unfair_lock_unlock(&g_smu);

            NVNimageHandle ih_dir = P(nvnDeviceGetImageHandle)(&device, 351);
            P(nvnCommandBufferBeginRecording)(&command);
            P(nvnCommandBufferSetTexturePool)(&command, &textures);
            P(nvnCommandBufferBindProgram)(&command, &prog_dir_2d, NVN_SHADER_STAGE_COMPUTE_BIT);
            P(nvnCommandBufferBindImages)(&command, NVN_SHADER_STAGE_COMPUTE, 0, 1, &ih_dir);
            P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
            submit_and_wait(P(nvnCommandBufferEndRecording)(&command));

            id<MTLTexture> up_dhi = tex_made(t_dhi), up_dlo = tex_made(t_dlo);
            CHECK(up_dhi && up_dlo && (up_dhi.usage & MTLTextureUsageShaderWrite) && (up_dlo.usage & MTLTextureUsageShaderWrite), "direct NVN_RB_IMG upgrades both family siblings with ShaderWrite");
            NvImageHeap *dfo_hi = fam_owner(up_dhi, NULL), *dfo_lo = fam_owner(up_dlo, NULL);
            CHECK(dfo_hi && dfo_hi == dfo_lo && !dfo_hi->compressed && up_dhi.heap == up_dlo.heap && up_dhi.heapOffset == 0 && up_dlo.heapOffset == 0, "direct NVN_RB_IMG preserves offset-0 NvImageHeap aliasing");
            CHECK(atomic_load_explicit(&g_nvn2_sw_latched_mask, memory_order_acquire) == 0, "direct NVN_RB_IMG does not latch the NVN_RB_IMGP class bitmask");
            CHECK(!(tex_made((const tex_t *)&lz_f).usage & MTLTextureUsageShaderWrite), "unrelated 2D/FLOAT texture stays compressed after direct NVN_RB_IMG");
        }

        // 7b. End-to-end writable NVN_RB_IMGP (2D/FLOAT) dispatch latches 2D/FLOAT, upgrades materialized lz_f,
        // integer textures lz_u/lz_r32u (img_needs_class_view_pf admits all non-buffer classes under NVN_DPF_FLOAT),
        // unregistered fam_hi/fam_lo and lz_post in g_alias, writes lz_f on the GPU, and does not prematurely upgrade lz_unmat.
        uint64_t up0 = g_pfv_upgrades;
        memory[READBACK_OFF + 0x8000] = 0;
        ssbo_words[0] = 346; ssbo_words[1] = 346;
        P(nvnMemoryPoolFlushMappedRange)(&pool, SSBO_OFF, 64);
        P(nvnCommandBufferBeginRecording)(&command);
        P(nvnCommandBufferSetTexturePool)(&command, &textures);
        P(nvnCommandBufferBindProgram)(&command, &prog_r8, NVN_SHADER_STAGE_COMPUTE_BIT);
        P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
        P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
        P(nvnCommandBufferCopyTextureToBuffer)(&command, &lz_f, NULL, &reg2d, base + READBACK_OFF + 0x8000, 0);
        submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
        CHECK(memory[READBACK_OFF + 0x8000] == 255, "NVN_RB_IMGP latch sweep upgrades pre-materialized 2D/FLOAT texture and lands GPU store");
        CHECK((tex_made((const tex_t *)&lz_f).usage & MTLTextureUsageShaderWrite) != 0, "pre-materialized 2D/FLOAT texture now has ShaderWrite");
        CHECK((tex_made((const tex_t *)&lz_u).usage & MTLTextureUsageShaderWrite) != 0, "2D/RGBA8UI is upgraded when 2D/FLOAT (SUST.P Unknown) latches");
        CHECK((tex_made((const tex_t *)&lz_r32u).usage & MTLTextureUsageShaderWrite) != 0, "2D/R32UI is upgraded when 2D/FLOAT (SUST.P Unknown) latches");
        CHECK(nvn2_sw_tex_latched((const tex_t *)&lz_u, MTLPixelFormatRGBA8Uint), "post-latch 2D/UINT matches latched 2D/FLOAT class");
        CHECK(nvn2_sw_tex_latched((const tex_t *)&lz_u, MTLPixelFormatRGBA8Sint), "post-latch 2D/SINT matches latched 2D/FLOAT class");
        {
            os_unfair_lock_lock(&g_rmu);
            uint64_t u_rid = 0, r32_rid = 0; int fl = 0, dd = 0;
            int u_ok = img_pool_elem(347, &float_pool, &u_rid, NULL, &fl, &dd);
            int r32_ok = img_pool_elem(348, &float_pool, &r32_rid, NULL, &fl, &dd);
            os_unfair_lock_unlock(&g_rmu);
            CHECK(u_ok && u_rid != 0, "2D/FLOAT writable image pool admits upgraded 2D/RGBA8UI texture");
            CHECK(r32_ok && r32_rid != 0, "2D/FLOAT writable image pool admits upgraded 2D/R32UI texture");
        }
        {
            id<MTLTexture> up_hi = tex_made((const tex_t *)&fam_hi), up_lo = tex_made((const tex_t *)&fam_lo);
            CHECK(up_hi && up_lo && (up_hi.usage & MTLTextureUsageShaderWrite) && (up_lo.usage & MTLTextureUsageShaderWrite), "latch sweep upgrades unregistered compressed NvImageHeap siblings with ShaderWrite");
            NvImageHeap *fo_hi = fam_owner(up_hi, NULL), *fo_lo = fam_owner(up_lo, NULL);
            CHECK(fo_hi && fo_hi == fo_lo && !fo_hi->compressed && up_hi.heap == up_lo.heap && up_hi.heapOffset == 0 && up_lo.heapOffset == 0, "latch-upgraded family siblings alias offset 0 of the same MTLHeap");
        }
        CHECK((tex_made((const tex_t *)&lz_post).usage & MTLTextureUsageShaderWrite) != 0, "latch g_alias sweep upgrades unregistered pre-latch standalone GPU texture");
        CHECK(g_pfv_upgrades - up0 == 4, "latch sweep upgrades only the 4 pre-materialized standalone textures (not lz_unmat)");
        CHECK(tex_made((const tex_t *)&lz_unmat) && (tex_made((const tex_t *)&lz_unmat).usage & MTLTextureUsageShaderWrite) != 0, "lz_unmat receives ShaderWrite directly at post-latch materialization");

        // 7c. Initialize and register a brand-new NVNtexture aliasing pre-latch lz_post's storage AFTER the 2D/FLOAT latch:
        // because g_alias was swept on latch, the very first NVN_RB_IMGP dispatch resolves to writable storage and lands the GPU store.
        {
            NVNtextureBuilder tb = {0};
            P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
            P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
            P(nvnTextureBuilderSetSize2D)(&tb, 4, 4);
            P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_R8);
            P(nvnTextureBuilderSetStorage)(&tb, &pool, 0x1A6000);
            require(P(nvnTextureInitialize)(&lz_post_alias, &tb), "post-latch alias of pre-latch storage initializes");
        }
        P(nvnTexturePoolRegisterTexture)(&textures, 350, &lz_post_alias, NULL);
        memory[READBACK_OFF + 0x9000] = 0;
        ssbo_words[0] = 350; ssbo_words[1] = 350;
        P(nvnMemoryPoolFlushMappedRange)(&pool, SSBO_OFF, 64);
        P(nvnCommandBufferBeginRecording)(&command);
        P(nvnCommandBufferSetTexturePool)(&command, &textures);
        P(nvnCommandBufferBindProgram)(&command, &prog_r8, NVN_SHADER_STAGE_COMPUTE_BIT);
        P(nvnCommandBufferBindStorageBuffer)(&command, NVN_SHADER_STAGE_COMPUTE, 0, base + SSBO_OFF, 64);
        P(nvnCommandBufferDispatchCompute)(&command, 1, 1, 1);
        P(nvnCommandBufferCopyTextureToBuffer)(&command, &lz_post_alias, NULL, &reg2d, base + READBACK_OFF + 0x9000, 0);
        submit_and_wait(P(nvnCommandBufferEndRecording)(&command));
        CHECK((tex_made((const tex_t *)&lz_post_alias).usage & MTLTextureUsageShaderWrite) != 0, "post-latch alias over pre-latch storage resolves to upgraded writable texture");
        CHECK(memory[READBACK_OFF + 0x9000] == 255, "GPU store lands on first dispatch for post-latch alias of pre-latch storage");

        // 7d. Atomic latch isolation and RGB9E5Float cross-class matching.
        atomic_store_explicit(&g_nvn2_sw_latched_mask, 0, memory_order_release);
        int bit_2du_atom = nvn2_sw_class_bit(MTLTextureType2D, NVN_DPF_UINT, 1);
        require(bit_2du_atom >= 0, "valid atomic class bit for 2D/UINT");
        atomic_fetch_or_explicit(&g_nvn2_sw_latched_mask, 1ull << bit_2du_atom, memory_order_acq_rel);
        CHECK(nvn2_sw_tex_latched((const tex_t *)&lz_r32u, MTLPixelFormatR32Uint), "2D/UINT atomic latch matches R32Uint");
        CHECK(!nvn2_sw_tex_latched((const tex_t *)&lz_u, MTLPixelFormatRGBA8Uint), "2D/UINT atomic latch does not strip compression from non-atomic RGBA8Uint");
        int bit_2du = nvn2_sw_class_bit(MTLTextureType2D, NVN_DPF_UINT, 0);
        atomic_store_explicit(&g_nvn2_sw_latched_mask, 1ull << bit_2du, memory_order_release);
        CHECK(nvn2_sw_tex_latched((const tex_t *)&lz_f, MTLPixelFormatRGB9E5Float), "RGB9E5Float (PixelFormatView) matches non-atomic 2D/UINT latch across classes");
        CHECK(!nvn2_sw_tex_latched((const tex_t *)&lz_f, MTLPixelFormatRGBA8Unorm), "ordinary 2D/FLOAT stays unlatched when only 2D/UINT is latched");
        atomic_store_explicit(&g_nvn2_sw_latched_mask, 0, memory_order_release);

        P(nvnTexturePoolRegisterTexture)(&textures, 346, NULL, NULL);
        P(nvnTexturePoolRegisterTexture)(&textures, 347, NULL, NULL);
        P(nvnTexturePoolRegisterTexture)(&textures, 348, NULL, NULL);
        P(nvnTexturePoolRegisterTexture)(&textures, 349, NULL, NULL);
        P(nvnTexturePoolRegisterTexture)(&textures, 350, NULL, NULL);
        P(nvnTexturePoolRegisterTexture)(&textures, 351, NULL, NULL);
        P(nvnTexturePoolRegisterTexture)(&textures, 352, NULL, NULL);
        P(nvnProgramFinalize)(&prog_dir_2d);
        P(nvnTextureFinalize)(&lz_f); P(nvnTextureFinalize)(&lz_u); P(nvnTextureFinalize)(&lz_r32u);
        P(nvnTextureFinalize)(&lz_post); P(nvnTextureFinalize)(&lz_post_alias); P(nvnTextureFinalize)(&lz_unmat);
        P(nvnTextureFinalize)(&fam_hi); P(nvnTextureFinalize)(&fam_lo);
        P(nvnTextureFinalize)(&dir_hi); P(nvnTextureFinalize)(&dir_lo);
    }

    P(nvnQueueFinish)(&queue);
    P(nvnProgramFinalize)(&prog3d); P(nvnProgramFinalize)(&prog2d); P(nvnProgramFinalize)(&progbuf);
    P(nvnProgramFinalize)(&prog_r8); P(nvnProgramFinalize)(&prog_atomic); P(nvnProgramFinalize)(&prog_atomic_direct);
    P(nvnTextureFinalize)(&tex3d); P(nvnTextureFinalize)(&tex2d_unrelated); P(nvnTextureFinalize)(&tex2d_regtex);
    P(nvnTextureFinalize)(&tex2d_regimg); P(nvnTextureFinalize)(&texbuf); P(nvnTextureFinalize)(&texbuf_f32); P(nvnTextureFinalize)(&texbuf_rgba32f);
    P(nvnTextureFinalize)(&glyph); P(nvnTextureFinalize)(&compressed); P(nvnTextureFinalize)(&cpu_r8);
    P(nvnCommandBufferFinalize)(&command); P(nvnTexturePoolFinalize)(&textures);
    P(nvnMemoryPoolFinalize)(&pool); P(nvnQueueFinalize)(&queue); P(nvnDeviceFinalize)(&device);
    free(memory);
    printf("public NVN image pool: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
