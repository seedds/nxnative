// Submit-time buffer-to-texture upload snapshots (DM_NVN_B2T_SNAP, issue #3711):
// - single-copy 256-byte-aligned GPU slabs preserve submit-time bytes across post-submit CPU overwrites (RGBA8, BC3, unaligned offsets, custom row stride);
// - legal pre-submit CPU writes and handle resubmission see the latest bytes at each submit;
// - same-submission GPU writes (CopyBufferToBuffer, ClearBuffer, CopyTextureToBuffer, compute linear image store) invalidate stale submit-time snapshots;
// - cross-submission in-flight GPU writes (CopyBufferToBuffer, compute linear image store) invalidate stale snapshots via ubwp_since even when DM_NVN_UB_SNAP=0;
// - WaitEvent (in-submit and cross-submission nq_pending_events) suppresses submit-time snapshots so CPU writes before nvnEventSignal are seen;
// - CPU_NO_ACCESS pools skip snapshotting;
// - slab pooling, oversized slabs, and b2tq_trim(0) release all idle slabs cleanly.
#include "game_profile.h"
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
#define P(name) ((NVNT_##name)nvn_lookup(#name))

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failures;
#define CHECK(c, name) do { int ok_ = !!(c); checks++; failures += !ok_; printf("%s: %s\n", ok_ ? "PASS" : "FAIL", name); } while (0)
static void require(int ok, const char *name) { CHECK(ok, name); if (!ok) exit(2); }

enum {
    W = 8, H = 8, BYTES = W * H * 4,
    POOL_BYTES = 16 << 20,
    CMD_OFF = 0, CMD_LEN = 0x80000,
    TEX_DST = 0x80000, TEX_SRC = 0x90000, TEX_BC3 = 0xa0000, TEX_BC3_LIN = 0xb0000, TEX_BIG = 0x100000,
    DESC_POOL = 0x8f0000, OUTPUT = 0x900000, EVENT = 0x910000,
    STAGE = 0x920000, GPU_SRC = 0x930000, STAGE_BIG = 0xa00000,
    LIN_W = 16, LIN_H = 4, LIN_ROW = LIN_W * 16, LIN_BYTES = LIN_ROW * LIN_H,
    BIG_W = 1024, BIG_H = 1280, BIG_BYTES = BIG_W * BIG_H * 4, // 5 MiB (> B2TQ_SLAB_BYTES = 4 MiB)
};

static NVNdevice device;
static NVNqueue queue;
static NVNmemoryPool pool, gpu_pool;
static NVNtexturePool tex_pool;
static NVNcommandBuffer cmd;
static NVNevent event;
static NVNtexture tex_dst, tex_src, tex_bc3, tex_bc3_lin, tex_lin_img, tex_big;
static NVNprogram prog_lin_a, prog_lin_b;
static uint8_t *memory, *gpu_mem;
static NVNbufferAddress output_addr;
static const NVNcopyRegion region = {0, 0, 0, W, H, 1};

static void fill_rgba(uint8_t *dst, size_t nbytes, uint8_t r, uint8_t g, uint8_t b, uint8_t a) {
    uint8_t px[4] = {r, g, b, a};
    for (size_t i = 0; i < nbytes; i += 4) memcpy(dst + i, px, 4);
}
static int check_rgba(unsigned off, uint8_t r, uint8_t g, uint8_t b, uint8_t a) {
    const uint8_t want[4] = {r, g, b, a};
    for (int i = 0; i < W * H; i++)
        if (memcmp(memory + OUTPUT + off + i * 4, want, 4)) return 0;
    return 1;
}
static void submit_and_finish(NVNcommandHandle h) {
    NVNsync s; P(nvnSyncInitialize)(&s, &device);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    P(nvnQueueFenceSync)(&queue, &s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNsyncWaitResult r = P(nvnSyncWait)(&s, 5000000000ull);
    require(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "queue work completed");
    P(nvnSyncFinalize)(&s);
}
static void submit_async(NVNcommandHandle h, NVNsync *s) {
    P(nvnSyncInitialize)(s, &device);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    P(nvnQueueFenceSync)(&queue, s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
}
static void wait_sync(NVNsync *s) {
    NVNsyncWaitResult r = P(nvnSyncWait)(s, 5000000000ull);
    require(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "async queue work completed");
    P(nvnSyncFinalize)(s);
}
static void init_tex(NVNtexture *t, int w, int h, NVNformat fmt, size_t off) {
    NVNtextureBuilder tb = {0}; P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
    P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D); P(nvnTextureBuilderSetSize2D)(&tb, w, h);
    P(nvnTextureBuilderSetFormat)(&tb, fmt); P(nvnTextureBuilderSetStorage)(&tb, &pool, off);
    require(P(nvnTextureInitialize)(t, &tb), "texture initialized");
}

int main(void) { @autoreleasepool {
    if (setvbuf(stdout, NULL, _IONBF, 0)) abort();
    mtl_init();
    int snap_on = mtl_b2t_snap_on();
    printf("mode: DM_NVN_B2T_SNAP=%d DM_NVN_UB_SNAP=%d\n", snap_on, mtl_ub_snap_mode());

    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db);
    require(P(nvnDeviceInitialize)(&device, &db), "device initialized");
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &device);
    require(P(nvnQueueInitialize)(&queue, &qb), "queue initialized");
    require(!posix_memalign((void **)&memory, getpagesize(), POOL_BYTES), "main pool storage allocated");
    memset(memory, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &device);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, memory, POOL_BYTES); P(nvnMemoryPoolBuilderSetFlags)(&pb, 0x22);
    require(P(nvnMemoryPoolInitialize)(&pool, &pb), "main pool initialized");

    require(!posix_memalign((void **)&gpu_mem, getpagesize(), 64 << 10), "gpu-only pool storage allocated");
    memset(gpu_mem, 0, 64 << 10);
    fill_rgba(gpu_mem, BYTES, 10, 20, 30, 255);
    P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &device);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, gpu_mem, 64 << 10); P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    require(P(nvnMemoryPoolInitialize)(&gpu_pool, &pb), "CPU_NO_ACCESS pool initialized");

    NVNbufferBuilder bb = {0}; NVNbuffer out_buf;
    P(nvnBufferBuilderSetDefaults)(&bb); P(nvnBufferBuilderSetDevice)(&bb, &device);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, OUTPUT, BYTES * 8);
    require(P(nvnBufferInitialize)(&out_buf, &bb), "readback buffer initialized");
    output_addr = P(nvnBufferGetAddress)(&out_buf);
    require(P(nvnTexturePoolInitialize)(&tex_pool, &pool, DESC_POOL, 512), "texture pool initialized");

    NVNeventBuilder eb = {0}; P(nvnEventBuilderSetDefaults)(&eb); P(nvnEventBuilderSetStorage)(&eb, &pool, EVENT);
    require(P(nvnEventInitialize)(&event, &eb), "event initialized");

    require(P(nvnCommandBufferInitialize)(&cmd, &device), "command buffer initialized");
    P(nvnCommandBufferAddCommandMemory)(&cmd, &pool, CMD_OFF, CMD_LEN);
    init_tex(&tex_dst, W, H, NVN_FORMAT_RGBA8, TEX_DST);
    init_tex(&tex_src, W, H, NVN_FORMAT_RGBA8, TEX_SRC);
    init_tex(&tex_bc3, W, H, NVN_FORMAT_RGBA_DXT5_SRGB, TEX_BC3);
    init_tex(&tex_bc3_lin, LIN_W * 4, LIN_H * 4, NVN_FORMAT_RGBA_DXT5_SRGB, TEX_BC3_LIN);
    init_tex(&tex_big, BIG_W, BIG_H, NVN_FORMAT_RGBA8, TEX_BIG);
    {
        NVNtextureBuilder tb = {0}; P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
        P(nvnTextureBuilderSetFlags)(&tb, NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_IMAGE);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
        P(nvnTextureBuilderSetSize2D)(&tb, LIN_W, LIN_H);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA32UI);
        P(nvnTextureBuilderSetStride)(&tb, LIN_ROW);
        P(nvnTextureBuilderSetStorage)(&tb, &pool, STAGE);
        require(P(nvnTextureInitialize)(&tex_lin_img, &tb), "linear 2D RGBA32UI image initialized");
        P(nvnTexturePoolRegisterImage)(&tex_pool, 300, &tex_lin_img, NULL);
    }

    // 1. Post-submit CPU overwrite (RGBA8 + custom row stride + unaligned BC3)
    puts("CASE 1: post-submit CPU overwrite on RGBA8, strided RGBA8, and unaligned BC3");
    const size_t strided_row = 64; // > W*4 (32)
    uint8_t bc3_pattern[64];
    for (size_t i = 0; i < sizeof bc3_pattern; i++) bc3_pattern[i] = (uint8_t)(0x31u + i * 7u);
    fill_rgba(memory + STAGE, BYTES, 255, 0, 0, 255);
    for (int y = 0; y < H; y++) fill_rgba(memory + STAGE + 0x1000 + (size_t)y * strided_row, W * 4, 0, 255, 0, 255);
    memcpy(memory + STAGE + 0x2002, bc3_pattern, sizeof bc3_pattern); // +2 unaligned BC3 offset

    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE), &tex_dst, NULL, &region, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_dst, NULL, &region, output_addr, 0);
    P(nvnCommandBufferSetCopyRowStride)(&cmd, (ptrdiff_t)strided_row);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE + 0x1000), &tex_dst, NULL, &region, 0);
    P(nvnCommandBufferSetCopyRowStride)(&cmd, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_dst, NULL, &region, output_addr + BYTES, 0);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE + 0x2002), &tex_bc3, NULL, &region, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_bc3, NULL, &region, output_addr + BYTES * 2, 0);
    NVNcommandHandle h1 = P(nvnCommandBufferEndRecording)(&cmd);

    nvn_queue_test_hold(1);
    NVNsync s1; submit_async(h1, &s1);
    memset(memory + STAGE, 0, 0x3000); // overwrite staging right after submit while replay is still held
    nvn_queue_test_hold(0);
    wait_sync(&s1);
    if (snap_on) {
        CHECK(check_rgba(0, 255, 0, 0, 255), "RGBA8 upload retains submit-time red after post-submit overwrite");
        CHECK(check_rgba(BYTES, 0, 255, 0, 255), "strided RGBA8 upload retains submit-time green after post-submit overwrite");
        CHECK(!memcmp(memory + OUTPUT + BYTES * 2, bc3_pattern, sizeof bc3_pattern), "unaligned BC3 upload retains submit-time blocks after post-submit overwrite");
    } else {
        CHECK(check_rgba(0, 0, 0, 0, 0), "DM_NVN_B2T_SNAP=0 reads overwritten staging bytes (baseline)");
    }

    // 2. Legal pre-submit fill + handle resubmission with new staging data
    puts("CASE 2: pre-submit fill and handle resubmission");
    memset(memory + STAGE, 0, BYTES);
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE), &tex_dst, NULL, &region, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_dst, NULL, &region, output_addr, 0);
    NVNcommandHandle h_reuse = P(nvnCommandBufferEndRecording)(&cmd);

    fill_rgba(memory + STAGE, BYTES, 0, 255, 0, 255); // written after record, before submit
    nvn_queue_test_hold(1);
    NVNsync s2; submit_async(h_reuse, &s2);
    memset(memory + STAGE, 0, BYTES);
    nvn_queue_test_hold(0);
    wait_sync(&s2);
    if (snap_on) CHECK(check_rgba(0, 0, 255, 0, 255), "pre-submit fill sees green and survives post-submit clear");
    else CHECK(check_rgba(0, 0, 0, 0, 0), "DM_NVN_B2T_SNAP=0 sees cleared staging");

    fill_rgba(memory + STAGE, BYTES, 0, 0, 255, 255); // updated before 2nd submit of same handle
    nvn_queue_test_hold(1);
    NVNsync s2b; submit_async(h_reuse, &s2b);
    memset(memory + STAGE, 0, BYTES);
    nvn_queue_test_hold(0);
    wait_sync(&s2b);
    if (snap_on) CHECK(check_rgba(0, 0, 0, 255, 255), "resubmitted handle snapshots updated blue bytes");
    else CHECK(check_rgba(0, 0, 0, 0, 0), "DM_NVN_B2T_SNAP=0 sees cleared staging on resubmit");

    // 3. Same-submission GPU writes invalidate submit-time snapshot (B2B, ClearBuffer, T2B)
    puts("CASE 3: same-submission GPU writes (B2B, ClearBuffer, T2B) override snapshot");
    fill_rgba(memory + STAGE, BYTES, 255, 0, 0, 255);
    fill_rgba(memory + GPU_SRC, BYTES, 0, 0, 255, 255);
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToBuffer)(&cmd, (uintptr_t)(memory + GPU_SRC), (uintptr_t)(memory + STAGE), BYTES, 0);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE), &tex_dst, NULL, &region, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_dst, NULL, &region, output_addr, 0);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    CHECK(check_rgba(0, 0, 0, 255, 255), "same-submit CopyBufferToBuffer overrides stale submit-time snapshot");

    fill_rgba(memory + STAGE, BYTES, 255, 0, 0, 255);
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferClearBuffer)(&cmd, (uintptr_t)(memory + STAGE), BYTES, 0xff00ff00u); // RGBA8 green
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE), &tex_dst, NULL, &region, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_dst, NULL, &region, output_addr, 0);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    CHECK(check_rgba(0, 0, 255, 0, 255), "same-submit ClearBuffer overrides stale submit-time snapshot");

    // Seed tex_src with cyan (0, 255, 255, 255), then T2B -> STAGE -> B2T -> tex_dst in one submit
    fill_rgba(memory + GPU_SRC, BYTES, 0, 255, 255, 255);
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + GPU_SRC), &tex_src, NULL, &region, 0);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));

    fill_rgba(memory + STAGE, BYTES, 255, 0, 0, 255);
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_src, NULL, &region, (uintptr_t)(memory + STAGE), 0);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE), &tex_dst, NULL, &region, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_dst, NULL, &region, output_addr, 0);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    CHECK(check_rgba(0, 0, 255, 255, 255), "same-submit CopyTextureToBuffer overrides stale submit-time snapshot");

    // 4. Cross-submission in-flight GPU write invalidates snapshot via ubwp_since
    puts("CASE 4: cross-submission in-flight GPU write invalidates snapshot via ubwp_since");
    fill_rgba(memory + STAGE, BYTES, 255, 0, 0, 255);
    fill_rgba(memory + GPU_SRC, BYTES, 255, 255, 0, 255); // yellow
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToBuffer)(&cmd, (uintptr_t)(memory + GPU_SRC), (uintptr_t)(memory + STAGE), BYTES, 0);
    NVNcommandHandle h_gpu_wr = P(nvnCommandBufferEndRecording)(&cmd);

    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE), &tex_dst, NULL, &region, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_dst, NULL, &region, output_addr, 0);
    NVNcommandHandle h_b2t_rd = P(nvnCommandBufferEndRecording)(&cmd);

    uint64_t gpu_rejects_before = g_b2ts_gpu;
    nvn_queue_test_hold(1);
    NVNsync s4a, s4b;
    submit_async(h_gpu_wr, &s4a);
    submit_async(h_b2t_rd, &s4b); // submitted while STAGE still holds red and Sub 4a hasn't run yet!
    nvn_queue_test_hold(0);
    wait_sync(&s4a);
    wait_sync(&s4b);
    CHECK(check_rgba(0, 255, 255, 0, 255), "cross-submit in-flight GPU write produces yellow instead of stale red snapshot");
    if (snap_on) CHECK(g_b2ts_gpu > gpu_rejects_before, "ubwp_since rejected the stale cross-submit snapshot");

    // 5. Cross-submission WaitEvent suppresses submit-time snapshot so CPU writes before signal are seen
    puts("CASE 5: WaitEvent suppresses submit-time snapshot");
    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 0);
    fill_rgba(memory + STAGE, BYTES, 255, 0, 0, 255);
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferWaitEvent)(&cmd, &event, NVN_EVENT_WAIT_MODE_EQUAL, 1);
    NVNcommandHandle h_wait = P(nvnCommandBufferEndRecording)(&cmd);

    NVNsync s5a, s5b;
    submit_async(h_wait, &s5a);
    submit_async(h_b2t_rd, &s5b); // submitted while event is still unsignaled (nq_pending_events > 0)
    fill_rgba(memory + STAGE, BYTES, 128, 64, 255, 255); // CPU writes purple before signaling event
    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 1);
    wait_sync(&s5a);
    wait_sync(&s5b);
    CHECK(check_rgba(0, 128, 64, 255, 255), "WaitEvent-guarded upload observes CPU bytes written before nvnEventSignal");

    // 6. CPU_NO_ACCESS pool skips snapshotting
    puts("CASE 6: CPU_NO_ACCESS pool skips snapshotting");
    uint64_t used_before = g_b2ts_used;
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)gpu_mem, &tex_dst, NULL, &region, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_dst, NULL, &region, output_addr, 0);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    CHECK(check_rgba(0, 10, 20, 30, 255), "CPU_NO_ACCESS pool upload lands intact");
    CHECK(g_b2ts_used == used_before, "CPU_NO_ACCESS pool upload did not use b2tq snapshot");

    // 7. Oversized slab (> B2TQ_SLAB_BYTES) + b2tq_trim(0) cleanup
    puts("CASE 7: oversized upload slab and b2tq_trim(0)");
    fill_rgba(memory + STAGE_BIG, BIG_BYTES, 77, 88, 99, 255);
    const NVNcopyRegion big_reg = {0, 0, 0, BIG_W, BIG_H, 1};
    const NVNcopyRegion sample_reg = {BIG_W - W, BIG_H - H, 0, W, H, 1};
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE_BIG), &tex_big, NULL, &big_reg, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_big, NULL, &sample_reg, output_addr, 0);
    NVNcommandHandle h_big = P(nvnCommandBufferEndRecording)(&cmd);

    nvn_queue_test_hold(1);
    NVNsync s7; submit_async(h_big, &s7);
    memset(memory + STAGE_BIG, 0, BIG_BYTES);
    nvn_queue_test_hold(0);
    wait_sync(&s7);
    if (snap_on) {
        CHECK(check_rgba(0, 77, 88, 99, 255), "5 MiB oversized upload retains submit-time tail bytes after overwrite");
        CHECK(g_b2tq_slabs_live > 0 && g_b2tq_live_bytes >= BIG_BYTES, "b2tq allocated slab for 5 MiB upload");
        unsigned trimmed = 0;
        uint64_t freed = b2tq_trim(0, &trimmed);
        CHECK(trimmed > 0 && freed >= BIG_BYTES && g_b2tq_slabs_live == 0 && g_b2tq_live_bytes == 0, "b2tq_trim(0) releases all idle slabs");
    } else {
        CHECK(check_rgba(0, 0, 0, 0, 0), "DM_NVN_B2T_SNAP=0 reads cleared 5 MiB staging");
    }

    // 8. Compute image store to buffer-backed linear 2D texture invalidates submit-time b2tq snapshot (same-submit + cross-submit)
    puts("CASE 8: compute linear image store invalidates b2tq snapshot");
    {
        NSString *src = @""
            "#include <metal_stdlib>\n"
            "using namespace metal;\n"
            "struct Args { texture2d<uint, access::write> out_img [[id(0)]]; };\n"
            "kernel void fill_a(constant Args &a [[buffer(0)]], uint2 gid [[thread_position_in_grid]]) {\n"
            "    if (gid.x < 16u && gid.y < 4u) a.out_img.write(uint4(0x11223344u, 0x55667788u, 0x99AABBCCu, 0xDDEEFF00u), gid);\n"
            "}\n"
            "kernel void fill_b(constant Args &a [[buffer(0)]], uint2 gid [[thread_position_in_grid]]) {\n"
            "    if (gid.x < 16u && gid.y < 4u) a.out_img.write(uint4(0xCAFEBABEu, 0x13579BDFu, 0x2468ACE0u, 0x0F1E2D3Cu), gid);\n"
            "}\n";
        NSError *err = nil;
        id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&err];
        require(lib != nil && !err, "linear image compute test library compiled");
        struct { NVNprogram *pr; NSString *fn; const char *key; } progs[2] = {
            {&prog_lin_a, @"fill_a", "linimg0000000001"},
            {&prog_lin_b, @"fill_b", "linimg0000000002"},
        };
        for (int i = 0; i < 2; i++) {
            NvShader *cs = [NvShader new];
            cs->stage = 5;
            strlcpy(cs->key, progs[i].key, sizeof cs->key);
            cs->fn = [lib newFunctionWithName:progs[i].fn];
            cs->ae = [cs->fn newArgumentEncoderWithBufferIndex:0];
            cs->rf.tg[0] = 16; cs->rf.tg[1] = 4; cs->rf.tg[2] = 1;
            cs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMG, .rw = 1, .reg = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_UINT};
            cs->rf.nb = 1;
            require(P(nvnProgramInitialize)(progs[i].pr, &device), "compute program initialized");
            prog_t *pt = (prog_t *)progs[i].pr;
            pt->serial = nvn_new_serial();
            NvProg *np = [NvProg new];
            np->sh[5] = cs;
            serial_put(pt->serial, np);
        }

        NVNimageHandle ih = P(nvnDeviceGetImageHandle)(&device, 300);
        const NVNcopyRegion lin_reg = {0, 0, 0, LIN_W * 4, LIN_H * 4, 1};
        const uint32_t want_a[4] = {0x11223344u, 0x55667788u, 0x99AABBCCu, 0xDDEEFF00u};
        const uint32_t want_b[4] = {0xCAFEBABEu, 0x13579BDFu, 0x2468ACE0u, 0x0F1E2D3Cu};
        uint8_t expect_a[LIN_BYTES], expect_b[LIN_BYTES];
        for (size_t off = 0; off < LIN_BYTES; off += 16) {
            memcpy(expect_a + off, want_a, 16);
            memcpy(expect_b + off, want_b, 16);
        }

        // 8a. Same-submission compute linear image write -> CopyBufferToTexture
        memset(memory + STAGE, 0xAA, LIN_BYTES);
        memset(memory + OUTPUT, 0, LIN_BYTES);
        P(nvnCommandBufferBeginRecording)(&cmd);
        P(nvnCommandBufferSetTexturePool)(&cmd, &tex_pool);
        P(nvnCommandBufferBindProgram)(&cmd, &prog_lin_a, NVN_SHADER_STAGE_COMPUTE_BIT);
        P(nvnCommandBufferBindImage)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ih);
        P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
        P(nvnCommandBufferBarrier)(&cmd, 0x21);
        P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE), &tex_bc3_lin, NULL, &lin_reg, 0);
        P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_bc3_lin, NULL, &lin_reg, output_addr, 0);
        submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
        CHECK(!memcmp(memory + OUTPUT, expect_a, LIN_BYTES), "same-submit compute linear image store overrides stale b2tq snapshot");

        // 8b. Cross-submission compute linear image write -> CopyBufferToTexture
        memset(memory + STAGE, 0xBB, LIN_BYTES);
        memset(memory + OUTPUT, 0, LIN_BYTES);
        P(nvnCommandBufferBeginRecording)(&cmd);
        P(nvnCommandBufferSetTexturePool)(&cmd, &tex_pool);
        P(nvnCommandBufferBindProgram)(&cmd, &prog_lin_b, NVN_SHADER_STAGE_COMPUTE_BIT);
        P(nvnCommandBufferBindImage)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ih);
        P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
        NVNcommandHandle h_lin_wr = P(nvnCommandBufferEndRecording)(&cmd);

        P(nvnCommandBufferBeginRecording)(&cmd);
        P(nvnCommandBufferCopyBufferToTexture)(&cmd, (uintptr_t)(memory + STAGE), &tex_bc3_lin, NULL, &lin_reg, 0);
        P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &tex_bc3_lin, NULL, &lin_reg, output_addr, 0);
        NVNcommandHandle h_lin_rd = P(nvnCommandBufferEndRecording)(&cmd);

        uint64_t gpu_rejects_lin = g_b2ts_gpu;
        nvn_queue_test_hold(1);
        NVNsync s8a, s8b;
        submit_async(h_lin_wr, &s8a);
        submit_async(h_lin_rd, &s8b);
        nvn_queue_test_hold(0);
        wait_sync(&s8a);
        wait_sync(&s8b);
        CHECK(!memcmp(memory + OUTPUT, expect_b, LIN_BYTES), "cross-submit compute linear image store overrides stale b2tq snapshot");
        if (snap_on) CHECK(g_b2ts_gpu > gpu_rejects_lin, "ubwp_since rejected stale cross-submit snapshot after linear image write");
    }

    P(nvnQueueFinish)(&queue);
    P(nvnProgramFinalize)(&prog_lin_b); P(nvnProgramFinalize)(&prog_lin_a);
    P(nvnTextureFinalize)(&tex_lin_img); P(nvnTextureFinalize)(&tex_bc3_lin);
    P(nvnTextureFinalize)(&tex_big); P(nvnTextureFinalize)(&tex_bc3); P(nvnTextureFinalize)(&tex_src); P(nvnTextureFinalize)(&tex_dst);
    P(nvnTexturePoolFinalize)(&tex_pool);
    P(nvnCommandBufferFinalize)(&cmd); P(nvnBufferFinalize)(&out_buf); P(nvnEventFinalize)(&event);
    P(nvnMemoryPoolFinalize)(&gpu_pool); P(nvnMemoryPoolFinalize)(&pool); P(nvnQueueFinalize)(&queue); P(nvnDeviceFinalize)(&device);
    free(gpu_mem); free(memory);
    printf("b2t snap: %d checks, %d failed\n", checks, failures);
    return failures != 0;
} }
