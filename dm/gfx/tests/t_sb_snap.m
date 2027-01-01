// Submit-time compute storage-buffer snapshots (DM_NVN_SB_SNAP, issue #3983):
// - pooled 256-byte-aligned GPU slabs preserve submit-time read-only compute storage bytes across post-submit CPU overwrites (plain OP_BIND_SSBO and compact OPC_BUFS);
// - sub-page GPU-write tracking (sbw_hits_exact, ubwp_since_exact) allows a read-only storage buffer sharing a 4 KB page with a GPU-written storage buffer to snapshot cleanly;
// - same-submission GPU writes (CopyBufferToBuffer, ClearBuffer, earlier compute write) and cross-submission in-flight GPU writes invalidate stale snapshots even when DM_NVN_UB_SNAP=0;
// - same-dispatch writable-slot aliasing (both sized and size-0) refuses the snapshot;
// - WaitEvent (in-submit and cross-submission nq_pending_events) suppresses submit-time snapshots so CPU writes before nvnEventSignal are seen;
// - CPU_NO_ACCESS pools and > SBQ_MAX bindings skip snapshotting;
// - lossless g_cs_ro growth (>256 serials) and sbq_trim(0) release all idle slabs cleanly.
#include <game_profile.h>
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
    POOL_BYTES = 8 << 20,
    CMD_OFF = 0, CMD_LEN = 0x80000,
    CTL_OFF = 0x80000, CTL_LEN = 0x40000,
    // Shared 4 KB page at 0x100000: GPU counter at +0x000 (64 B), CPU read-only input at +0x200 (256 B)
    PAGE_OFF = 0x100000,
    GPU_CTR_OFF = PAGE_OFF + 0x000,
    RO_IN_OFF = PAGE_OFF + 0x200,
    // Dedicated output, staging, event, and oversized buffer
    OUT_OFF = 0x110000,
    SRC_OFF = 0x120000,
    EVENT_OFF = 0x130000,
    BIG_OFF = 0x200000,
    BIG_LEN = 192 << 10, // > SBQ_MAX (128 KiB)
};

static NVNdevice device;
static NVNqueue queue;
static NVNmemoryPool pool, gpu_pool;
static NVNcommandBuffer cmd;
static NVNevent event;
static uint8_t *memory, *gpu_mem;
static uint64_t ctl_cur, cmd_cur;
static NVNprogram prog_copy, prog_write, prog_alias;

static void reset_cmd(void) {
    if (cmd_cur + 0x4000 > CMD_LEN) cmd_cur = 0;
    if (ctl_cur + 0x2000 > CTL_LEN) ctl_cur = 0;
    P(nvnCommandBufferAddCommandMemory)(&cmd, &pool, CMD_OFF + cmd_cur, 0x4000);
    P(nvnCommandBufferAddControlMemory)(&cmd, memory + CTL_OFF + ctl_cur, 0x2000);
    cmd_cur += 0x4000;
    ctl_cur += 0x2000;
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

static NvShader *make_cs(id<MTLLibrary> lib, NSString *name, int ro_slot, int rw_slot, int use_sb_ro_bit) {
    NvShader *cs = [NvShader new];
    cs->stage = 5;
    cs->fn = [lib newFunctionWithName:name];
    cs->ae = [cs->fn newArgumentEncoderWithBufferIndex:0];
    cs->rf.tg[0] = cs->rf.tg[1] = cs->rf.tg[2] = 1;
    int nb = 0;
    if (ro_slot >= 0) {
        cs->rf.b[nb++] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = use_sb_ro_bit ? 1 : 0, .reg = (uint8_t)ro_slot, .aid = 0};
        if (use_sb_ro_bit) cs->sb_ro |= 1u << ro_slot;
    }
    if (rw_slot >= 0) {
        cs->rf.b[nb++] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = (uint8_t)rw_slot, .aid = (uint8_t)(ro_slot >= 0 ? 1 : 0)};
    }
    cs->rf.nb = nb;
    return cs;
}

static void init_prog(NVNprogram *p, NvShader *cs) {
    require(P(nvnProgramInitialize)(p, &device), "program initialized");
    prog_t *pt = (prog_t *)p;
    pt->serial = nvn_new_serial();
    NvProg *np = [NvProg new];
    np->sh[5] = cs;
    serial_put(pt->serial, np);
}

static uint32_t *u32_at(size_t off) { return (uint32_t *)(void *)(memory + off); }

int main(void) { @autoreleasepool {
    if (setvbuf(stdout, NULL, _IONBF, 0)) abort();
    mtl_init();
    int snap_on = mtl_sb_snap_on();
    printf("mode: DM_NVN_SB_SNAP=%d DM_NVN_UB_SNAP=%d\n", snap_on, mtl_ub_snap_mode());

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
    *(uint32_t *)gpu_mem = 0x55667788u;
    P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &device);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, gpu_mem, 64 << 10);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    require(P(nvnMemoryPoolInitialize)(&gpu_pool, &pb), "CPU_NO_ACCESS pool initialized");

    NVNeventBuilder eb = {0}; P(nvnEventBuilderSetDefaults)(&eb); P(nvnEventBuilderSetStorage)(&eb, &pool, EVENT_OFF);
    require(P(nvnEventInitialize)(&event, &eb), "event initialized");
    require(P(nvnCommandBufferInitialize)(&cmd, &device), "command buffer initialized");

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct CopyArgs { device const uint *in_buf [[id(0)]]; device uint *out_buf [[id(1)]]; };\n"
        "kernel void copy4(constant CopyArgs &a [[buffer(0)]], uint3 p [[thread_position_in_grid]]) {\n"
        "  if (!any(p != uint3(0))) { for (uint i = 0; i < 4; i++) a.out_buf[i] = a.in_buf[i]; }\n"
        "}\n"
        "struct WriteArgs { device uint *dst [[id(0)]]; };\n"
        "kernel void write_magic(constant WriteArgs &a [[buffer(0)]], uint3 p [[thread_position_in_grid]]) {\n"
        "  if (!any(p != uint3(0))) { a.dst[0] = 0xCAFEBABEu; a.dst[1] = 0xDEADBEEFu; }\n"
        "}\n"
        "struct AliasArgs { device const uint *in_buf [[id(0)]]; device uint *rw_buf [[id(1)]]; device uint *out_buf [[id(2)]]; };\n"
        "kernel void alias_copy(constant AliasArgs &a [[buffer(0)]], uint3 p [[thread_position_in_grid]]) {\n"
        "  if (!any(p != uint3(0))) { a.out_buf[0] = a.in_buf[0] + 1u; }\n"
        "}\n"
        options:nil error:&err];
    require(lib != nil, "synthetic compute shaders compiled");

    // prog_copy: slot 0 marked rw=1 in reflection with sb_ro bit 0 set (as translated NVN shaders declare device buffers with cb_extent sb_ro)
    init_prog(&prog_copy, make_cs(lib, @"copy4", 0, 1, 1));
    init_prog(&prog_write, make_cs(lib, @"write_magic", -1, 0, 0));
    {
        NvShader *ca = make_cs(lib, @"alias_copy", 0, 1, 0);
        ca->rf.b[ca->rf.nb++] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 2, .aid = 2};
        init_prog(&prog_alias, ca);
    }

    uint64_t ctr_addr = (uint64_t)(uintptr_t)(memory + GPU_CTR_OFF);
    uint64_t in_addr = (uint64_t)(uintptr_t)(memory + RO_IN_OFF);
    uint64_t out_addr = (uint64_t)(uintptr_t)(memory + OUT_OFF);
    uint64_t src_addr = (uint64_t)(uintptr_t)(memory + SRC_OFF);
    uint64_t big_addr = (uint64_t)(uintptr_t)(memory + BIG_OFF);
    uint64_t gpu_only_addr = (uint64_t)(uintptr_t)gpu_mem;

    // Warm up prog_copy / prog_alias once so cs_ro_publish runs (synthetic tests put NvProg directly in serial_put).
    u32_at(RO_IN_OFF)[0] = 0x01020304u;
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, in_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    require(u32_at(OUT_OFF)[0] == 0x01020304u, "warmup copy4 ran");
    if (snap_on) require(mtl_cs_ro_mask(((prog_t *)&prog_copy)->serial) == 1u, "prog_copy learned RO mask bit 0");

    // 1. Post-submit CPU overwrite (plain OP_BIND_SSBO + held replay queue): snapshot preserves submit-time bytes.
    for (int i = 0; i < 4; i++) u32_at(RO_IN_OFF)[i] = 0x11111110u + (uint32_t)i;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, in_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h1 = P(nvnCommandBufferEndRecording)(&cmd);
    nvn_queue_test_hold(1);
    NVNsync s1; submit_async(h1, &s1);
    for (int i = 0; i < 4; i++) u32_at(RO_IN_OFF)[i] = 0x22222220u + (uint32_t)i;
    nvn_queue_test_hold(0);
    wait_sync(&s1);
    uint32_t want1 = snap_on ? 0x11111110u : 0x22222220u;
    CHECK(u32_at(OUT_OFF)[0] == want1 && u32_at(OUT_OFF)[3] == want1 + 3u,
          "post-submit CPU overwrite on RO compute SSBO (plain bind)");

    // 2. Compact OPC_BUFS (nvnCommandBufferBindStorageBuffers) + persistent compute program across submits.
    for (int i = 0; i < 4; i++) u32_at(RO_IN_OFF)[i] = 0x33333330u + (uint32_t)i;
    memset(memory + OUT_OFF, 0, 64);
    NVNbufferRange rgs[2] = {{in_addr, 256}, {out_addr, 256}};
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindStorageBuffers)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, 2, rgs);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h2 = P(nvnCommandBufferEndRecording)(&cmd);
    nvn_queue_test_hold(1);
    NVNsync s2; submit_async(h2, &s2);
    for (int i = 0; i < 4; i++) u32_at(RO_IN_OFF)[i] = 0x44444440u + (uint32_t)i;
    nvn_queue_test_hold(0);
    wait_sync(&s2);
    uint32_t want2 = snap_on ? 0x33333330u : 0x44444440u;
    CHECK(u32_at(OUT_OFF)[0] == want2 && u32_at(OUT_OFF)[3] == want2 + 3u,
          "post-submit CPU overwrite on RO compute SSBO (compact OPC_BUFS + persistent program)");

    // 3. Sub-page sharing (same 4 KB page): earlier compute dispatch in SAME submission writes +0x000..+0x040;
    //    subsequent copy4 reads +0x200..+0x300 while CPU overwrites +0x200 post-submit (sbw_hits_exact).
    u32_at(GPU_CTR_OFF)[0] = 0;
    for (int i = 0; i < 4; i++) u32_at(RO_IN_OFF)[i] = 0x55555550u + (uint32_t)i;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_write, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ctr_addr, 64);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    P(nvnCommandBufferBarrier)(&cmd, NVN_BARRIER_ORDER_PRIMITIVES_BIT);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffers)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, 2, rgs);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h3 = P(nvnCommandBufferEndRecording)(&cmd);
    nvn_queue_test_hold(1);
    NVNsync s3; submit_async(h3, &s3);
    for (int i = 0; i < 4; i++) u32_at(RO_IN_OFF)[i] = 0x66666660u + (uint32_t)i;
    nvn_queue_test_hold(0);
    wait_sync(&s3);
    uint32_t want3 = snap_on ? 0x55555550u : 0x66666660u;
    CHECK(u32_at(GPU_CTR_OFF)[0] == 0xCAFEBABEu && u32_at(OUT_OFF)[0] == want3,
          "same-page disjoint GPU write in same submission does not reject RO SSBO snapshot (sbw_hits_exact)");

    // 4. Sub-page sharing across submissions (ubwp_since_exact): Sub 1 writes +0x000..+0x040 (in flight when Sub 2 submits),
    //    Sub 2 reads +0x200..+0x300 while CPU overwrites +0x200 post-submit.
    u32_at(GPU_CTR_OFF)[0] = 0;
    for (int i = 0; i < 4; i++) u32_at(RO_IN_OFF)[i] = 0x77777770u + (uint32_t)i;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_write, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ctr_addr, 64);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h4a = P(nvnCommandBufferEndRecording)(&cmd);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffers)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, 2, rgs);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h4b = P(nvnCommandBufferEndRecording)(&cmd);
    nvn_queue_test_hold(1);
    NVNsync s4a, s4b;
    submit_async(h4a, &s4a);
    submit_async(h4b, &s4b);
    for (int i = 0; i < 4; i++) u32_at(RO_IN_OFF)[i] = 0x88888880u + (uint32_t)i;
    nvn_queue_test_hold(0);
    wait_sync(&s4a);
    wait_sync(&s4b);
    uint32_t want4 = snap_on ? 0x77777770u : 0x88888880u;
    CHECK(u32_at(GPU_CTR_OFF)[0] == 0xCAFEBABEu && u32_at(OUT_OFF)[0] == want4,
          "same-page disjoint in-flight GPU write in earlier submission does not reject RO SSBO snapshot (ubwp_since_exact)");

    // 5. Same-submission GPU writes OVERLAPPING the RO SSBO (CopyBufferToBuffer, ClearBuffer, earlier compute write) MUST invalidate the snapshot.
    u32_at(SRC_OFF)[0] = 0xAABBCCDDu;
    u32_at(RO_IN_OFF)[0] = 0x12345678u;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToBuffer)(&cmd, src_addr, in_addr, 16, 0);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffers)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, 2, rgs);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    CHECK(u32_at(OUT_OFF)[0] == 0xAABBCCDDu, "same-submission CopyBufferToBuffer invalidates RO SSBO snapshot");

    u32_at(RO_IN_OFF)[0] = 0x12345678u;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferClearBuffer)(&cmd, in_addr, 16, 0x0F1E2D3Cu);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffers)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, 2, rgs);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    CHECK(u32_at(OUT_OFF)[0] == 0x0F1E2D3Cu, "same-submission ClearBuffer invalidates RO SSBO snapshot");

    u32_at(RO_IN_OFF)[0] = 0x12345678u;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_write, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, in_addr, 64);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    P(nvnCommandBufferBarrier)(&cmd, NVN_BARRIER_ORDER_PRIMITIVES_BIT);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffers)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, 2, rgs);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    CHECK(u32_at(OUT_OFF)[0] == 0xCAFEBABEu, "same-submission overlapping compute write invalidates RO SSBO snapshot");

    // 6. Cross-submission in-flight GPU write OVERLAPPING the RO SSBO MUST invalidate the snapshot (ubwp_since_exact).
    u32_at(RO_IN_OFF)[0] = 0x00001111u;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_write, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, in_addr, 64);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h6a = P(nvnCommandBufferEndRecording)(&cmd);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffers)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, 2, rgs);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h6b = P(nvnCommandBufferEndRecording)(&cmd);
    uint64_t fence6 = mtl_last_fence();
    nvn_queue_test_hold(1);
    NVNsync s6a, s6b;
    submit_async(h6a, &s6a);
    submit_async(h6b, &s6b);
    nvn_queue_test_hold(0);
    wait_sync(&s6a);
    wait_sync(&s6b);
    CHECK(u32_at(OUT_OFF)[0] == 0xCAFEBABEu && mtl_last_fence() >= fence6 + 2,
          "cross-submission in-flight GPU write invalidates RO SSBO snapshot");

    // 6b. Unfenced submits can share a compute encoder. In that case a Metal barrier must
    //     order the two dispatches even if the GPU happens to return the right value (#4129).
    u32_at(RO_IN_OFF)[0] = 0x00002222u;
    memset(memory + OUT_OFF, 0, 64);
    uint64_t fence6b = mtl_last_fence(), barriers6b = mtl_blit_barriers();
    nvn_queue_test_hold(1);
    P(nvnQueueSubmitCommands)(&queue, 1, &h6a);
    NVNsync s6c; submit_async(h6b, &s6c);
    nvn_queue_test_hold(0);
    wait_sync(&s6c);
    uint64_t commits = mtl_last_fence() - fence6b;
    CHECK(u32_at(OUT_OFF)[0] == 0xCAFEBABEu && (commits >= 2 || (commits == 1 && mtl_blit_barriers() > barriers6b)),
          "unfenced compute submits preserve write-to-read order across commits or an encoder barrier");

    // 7. Same-dispatch writable-slot alias (both sized and size-0) MUST refuse the snapshot.
    //    Warm up prog_alias first.
    u32_at(RO_IN_OFF)[0] = 10u;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_alias, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, in_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, src_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 2, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    require(u32_at(OUT_OFF)[0] == 11u, "warmup alias_copy ran");

    // 7a. Sized overlap: slot 0 = in_addr (256), slot 1 = in_addr (256), overwrite post-submit -> snapshot refused so GPU reads live value (100 -> 101).
    uint64_t used_before = g_sbq_used;
    u32_at(RO_IN_OFF)[0] = 50u;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_alias, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, in_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, in_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 2, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h7a = P(nvnCommandBufferEndRecording)(&cmd);
    nvn_queue_test_hold(1);
    NVNsync s7a; submit_async(h7a, &s7a);
    u32_at(RO_IN_OFF)[0] = 100u;
    nvn_queue_test_hold(0);
    wait_sync(&s7a);
    CHECK(u32_at(OUT_OFF)[0] == 101u && g_sbq_used == used_before,
          "same-dispatch sized writable overlap refuses RO SSBO snapshot");

    // 7b. Size-0 writable overlap: slot 1 bound at earlier address ctr_addr with size=0 (covers rest of pool including in_addr).
    used_before = g_sbq_used;
    u32_at(RO_IN_OFF)[0] = 200u;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_alias, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, in_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, ctr_addr, 0);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 2, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h7b = P(nvnCommandBufferEndRecording)(&cmd);
    nvn_queue_test_hold(1);
    NVNsync s7b; submit_async(h7b, &s7b);
    u32_at(RO_IN_OFF)[0] = 300u;
    nvn_queue_test_hold(0);
    wait_sync(&s7b);
    CHECK(u32_at(OUT_OFF)[0] == 301u && g_sbq_used == used_before,
          "same-dispatch size-0 writable overlap refuses RO SSBO snapshot");

    // 8. WaitEvent suppression: in-submit and cross-submission nq_pending_events let CPU write before signaling.
    *(volatile uint32_t *)(memory + EVENT_OFF) = 0;
    u32_at(RO_IN_OFF)[0] = 0x11110000u;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferWaitEvent)(&cmd, &event, NVN_EVENT_WAIT_MODE_EQUAL, 1);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffers)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, 2, rgs);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h8a = P(nvnCommandBufferEndRecording)(&cmd);
    NVNsync s8a; submit_async(h8a, &s8a);
    u32_at(RO_IN_OFF)[0] = 0x99990000u;
    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 1);
    wait_sync(&s8a);
    CHECK(u32_at(OUT_OFF)[0] == 0x99990000u, "in-submit WaitEvent suppresses RO SSBO snapshot");

    *(volatile uint32_t *)(memory + EVENT_OFF) = 0;
    u32_at(RO_IN_OFF)[0] = 0xAAAA0000u;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferWaitEvent)(&cmd, &event, NVN_EVENT_WAIT_MODE_EQUAL, 2);
    NVNcommandHandle h8b1 = P(nvnCommandBufferEndRecording)(&cmd);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffers)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, 2, rgs);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h8b2 = P(nvnCommandBufferEndRecording)(&cmd);
    NVNsync s8b1, s8b2;
    submit_async(h8b1, &s8b1);
    submit_async(h8b2, &s8b2);
    u32_at(RO_IN_OFF)[0] = 0xBBBB0000u;
    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 2);
    wait_sync(&s8b1);
    wait_sync(&s8b2);
    CHECK(u32_at(OUT_OFF)[0] == 0xBBBB0000u, "cross-submission nq_pending_events suppresses RO SSBO snapshot");

    // 9. CPU_NO_ACCESS pool and oversized (> SBQ_MAX) bindings skip snapshotting cleanly and still run.
    used_before = g_sbq_used;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, gpu_only_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    CHECK(u32_at(OUT_OFF)[0] == 0x55667788u && g_sbq_used == used_before,
          "CPU_NO_ACCESS pool skips RO SSBO snapshot");

    used_before = g_sbq_used;
    u32_at(BIG_OFF)[0] = 0xFEEDFACEu;
    memset(memory + OUT_OFF, 0, 64);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, big_addr, BIG_LEN);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
    CHECK(u32_at(OUT_OFF)[0] == 0xFEEDFACEu && g_sbq_used == used_before,
          "oversized (> SBQ_MAX) binding skips RO SSBO snapshot");

    // 10. Lossless g_cs_ro growth past initial 256-slot capacity.
    int ro_ok = 1;
    for (uint64_t s = 9000001ull; s < 9000301ull; s++) mtl_cs_ro_learn(s, (uint32_t)((s & 0xfffeu) | 1u));
    for (uint64_t s = 9000001ull; s < 9000301ull; s++) if (mtl_cs_ro_mask(s) != (uint32_t)((s & 0xfffeu) | 1u)) { ro_ok = 0; break; }
    CHECK(ro_ok && g_cs_ro_cap >= 512, "g_cs_ro grows losslessly past 256 compute programs");

    // 11. Slab trimming releases all idle slabs cleanly.
    mtl_drain();
    unsigned freed_n = 0;
    (void)sbq_trim(0, &freed_n);
    CHECK(g_sbq_slabs_live == 0 && g_sbq_live_bytes == 0, "sbq_trim(0) releases all idle slabs cleanly");
    CHECK(!mtl_last_commit_error(), "no GPU error");

    printf("checks: %d, failures: %d (sbq_used=%llu sbq_gpu=%llu slabs_made=%llu)\n",
           checks, failures, (unsigned long long)g_sbq_used, (unsigned long long)g_sbq_gpu, (unsigned long long)g_sbq_slabs_made);
    return failures ? 1 : 0;
} }
