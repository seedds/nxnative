// InvalidateMappedRange synchronization with pending GPU writes (issues #4049, #4146):
// - by default (invalidate_wait off / DM_NVN_INVALIDATE_WAIT=0), InvalidateMappedRange follows NVN's
//   non-blocking CPU cache-invalidate semantics: no write ranges are tracked and overlapping queued
//   GPU writes do not block InvalidateMappedRange;
// - with invalidate_wait on (or DM_NVN_INVALIDATE_WAIT=1), nvnMemoryPoolInvalidateMappedRange /
//   nvnBufferInvalidateMappedRange wait for overlapping queued or in-flight GPU writes (sized and
//   size-0 compute SSBOs, CopyBufferToBuffer, ClearBuffer) so unsynchronized CPU readbacks observe
//   them without an explicit nvnSyncWait;
// - non-overlapping ranges and learned read-only compute SSBO inputs do not stall on held work;
// - a queue parked on an unsignaled CPU event does not deadlock InvalidateMappedRange, and once
//   the CPU signals the event, a follow-up InvalidateMappedRange waits and observes the write;
// - a read waits for the command buffer that writes its range, not for the rest of the writer's
//   submission: a write ahead of a parked wait in the same submission is waited for and observed,
//   even when a later parked node writes the same range and appears earlier in nq_writes.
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
    POOL_BYTES = 4 << 20,
    CMD_OFF = 0, CMD_LEN = 0x80000,
    CTL_OFF = 0x80000, CTL_LEN = 0x40000,
    RO_OFF = 0x100000,
    OUT_OFF = 0x110000,
    OTHER_OFF = 0x120000,
    SRC_OFF = 0x130000,
    EVENT_OFF = 0x140000,
    UNBOUND_OFF = 0x200000,
};

static NVNdevice device;
static NVNqueue queue;
static NVNmemoryPool pool;
static NVNcommandBuffer cmd;
static NVNevent event;
static uint8_t *memory;
static uint64_t ctl_cur, cmd_cur;
static NVNprogram prog_copy;

static void reset_cmd(void) {
    if (cmd_cur + 0x4000 > CMD_LEN) cmd_cur = 0;
    if (ctl_cur + 0x2000 > CTL_LEN) ctl_cur = 0;
    P(nvnCommandBufferAddCommandMemory)(&cmd, &pool, CMD_OFF + cmd_cur, 0x4000);
    P(nvnCommandBufferAddControlMemory)(&cmd, memory + CTL_OFF + ctl_cur, 0x2000);
    cmd_cur += 0x4000;
    ctl_cur += 0x2000;
}

static id<MTLSharedEvent> g_gate;   // holds the Metal queue (cases 5 and 6)
static void *release_gate_after_ms(void *arg) {
    useconds_t ms = (useconds_t)(uintptr_t)arg;
    usleep(ms * 1000u);
    g_gate.signaledValue = 1;
    return NULL;
}

static void *release_hold_then_gate(void *arg) {
    (void)arg;
    usleep(20 * 1000u);
    nvn_queue_test_hold(0);
    usleep(80 * 1000u);
    g_gate.signaledValue = 1;
    return NULL;
}

static void *release_hold_after_ms(void *arg) {
    useconds_t ms = (useconds_t)(uintptr_t)arg;
    usleep(ms * 1000u);
    nvn_queue_test_hold(0);
    return NULL;
}

static uint32_t *u32_at(size_t off) { return (uint32_t *)(void *)(memory + off); }

int main(void) { @autoreleasepool {
    if (setvbuf(stdout, NULL, _IONBF, 0)) abort();
    mtl_init();

    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db);
    require(P(nvnDeviceInitialize)(&device, &db), "device initialized");
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &device);
    require(P(nvnQueueInitialize)(&queue, &qb), "queue initialized");

    require(posix_memalign((void **)&memory, 16384, POOL_BYTES) == 0, "pool memory aligned");
    memset(memory, 0, POOL_BYTES);
    NVNmemoryPoolBuilder mpb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&mpb);
    P(nvnMemoryPoolBuilderSetDevice)(&mpb, &device);
    P(nvnMemoryPoolBuilderSetFlags)(&mpb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&mpb, memory, POOL_BYTES);
    require(P(nvnMemoryPoolInitialize)(&pool, &mpb), "pool initialized");
    require(P(nvnCommandBufferInitialize)(&cmd, &device), "command buffer initialized");

    NVNeventBuilder eb = {0}; P(nvnEventBuilderSetDefaults)(&eb);
    P(nvnEventBuilderSetStorage)(&eb, &pool, EVENT_OFF);
    require(P(nvnEventInitialize)(&event, &eb), "event initialized");

    NSString *src = @""
        "#include <metal_stdlib>\n"
        "using namespace metal;\n"
        "struct Args { device const uint *in_buf [[id(0)]]; device uint *out_buf [[id(1)]]; };\n"
        "kernel void copy_u32(constant Args &a [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
        "    if (tid == 0) a.out_buf[0] = a.in_buf[0] ^ 0x5A5A5A5Au;\n"
        "}\n";
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&err];
    require(lib != nil && !err, "compute test library compiled");

    NvShader *cs = [NvShader new];
    cs->stage = 5;
    cs->fn = [lib newFunctionWithName:@"copy_u32"];
    cs->ae = [cs->fn newArgumentEncoderWithBufferIndex:0];
    cs->rf.tg[0] = cs->rf.tg[1] = cs->rf.tg[2] = 1;
    cs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 0, .reg = 0, .aid = 0};
    cs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 1, .aid = 1};
    cs->rf.nb = 2;

    require(P(nvnProgramInitialize)(&prog_copy, &device), "program initialized");
    prog_t *pt = (prog_t *)&prog_copy;
    pt->serial = nvn_new_serial();
    NvProg *np = [NvProg new];
    np->sh[5] = cs;
    serial_put(pt->serial, np);

    NVNbufferAddress base = P(nvnMemoryPoolGetBufferAddress)(&pool);
    NVNbufferAddress ro_addr = base + RO_OFF;
    NVNbufferAddress out_addr = base + OUT_OFF;
    NVNbufferAddress src_addr = base + SRC_OFF;
    NVNbufferAddress unbound_addr = base + UNBOUND_OFF;

    NVNbuffer out_buf;
    NVNbufferBuilder bb = {0}; P(nvnBufferBuilderSetDefaults)(&bb);
    P(nvnBufferBuilderSetDevice)(&bb, &device);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, UNBOUND_OFF, 1088);
    require(P(nvnBufferInitialize)(&out_buf, &bb), "buffer initialized");

    if (!nq_invalidate_wait_on()) {
        // Default non-blocking NVN semantics (#4146): overlapping queued writes neither record
        // nq_writes entries nor block InvalidateMappedRange.
        u32_at(RO_OFF)[0] = 0x12345678u;
        u32_at(OUT_OFF)[0] = 0;
        u32_at(UNBOUND_OFF)[0] = 0;
        u32_at(OTHER_OFF)[0] = 0;
        u32_at(SRC_OFF)[0] = 0xDEAD1234u;
        nvn_queue_test_hold(1);
        reset_cmd();
        P(nvnCommandBufferBeginRecording)(&cmd);
        P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
        P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ro_addr, 256);
        P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, out_addr, 256);
        P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
        P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, unbound_addr, 0);
        P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
        P(nvnCommandBufferCopyBufferToBuffer)(&cmd, src_addr, base + OTHER_OFF, 64, 0);
        NVNcommandHandle h0 = P(nvnCommandBufferEndRecording)(&cmd);
        P(nvnQueueSubmitCommands)(&queue, 1, &h0);

        CHECK(atomic_load_explicit(&nq_writes_n, memory_order_acquire) == 0, "no pending write ranges tracked when invalidate_wait is off");
        uint64_t t0 = now_ns();
        P(nvnMemoryPoolInvalidateMappedRange)(&pool, OUT_OFF, 256);
        P(nvnBufferInvalidateMappedRange)(&out_buf, 0, 1088);
        P(nvnMemoryPoolInvalidateMappedRange)(&pool, OTHER_OFF, 64);
        uint64_t dt_off = (now_ns() - t0) / 1000000ull;
        CHECK(dt_off < 50 && u32_at(OUT_OFF)[0] == 0 && u32_at(UNBOUND_OFF)[0] == 0 && u32_at(OTHER_OFF)[0] == 0,
              "invalidate returns immediately without waiting on held GPU writes when off");

        nvn_queue_test_hold(0);
        P(nvnQueueFinish)(&queue);
        CHECK(u32_at(OUT_OFF)[0] == (0x12345678u ^ 0x5A5A5A5Au), "sized compute SSBO write completes on QueueFinish");
        CHECK(u32_at(UNBOUND_OFF)[0] == (0x12345678u ^ 0x5A5A5A5Au), "unbounded compute SSBO write completes on QueueFinish");
        CHECK(u32_at(OTHER_OFF)[0] == 0xDEAD1234u, "CopyBufferToBuffer completes on QueueFinish");
        CHECK(!mtl_last_commit_error(), "no GPU error");
        printf("checks: %d, failures: %d\n", checks, failures);
        return failures ? 1 : 0;
    }

    // 1. Queued sized compute SSBO write observed via InvalidateMappedRange without nvnSyncWait.
    u32_at(RO_OFF)[0] = 0x12345678u;
    u32_at(OUT_OFF)[0] = 0;
    nvn_queue_test_hold(1);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ro_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    NVNcommandHandle h = P(nvnCommandBufferEndRecording)(&cmd);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);

    // Non-overlapping range must return immediately even while the queue is held.
    uint64_t t0 = now_ns();
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OTHER_OFF, 1088);
    uint64_t dt_other = (now_ns() - t0) / 1000000ull;
    CHECK(dt_other < 50 && u32_at(OUT_OFF)[0] == 0, "non-overlapping invalidate does not block on held GPU write");

    // Release queue asynchronously; overlapping invalidate must wait and observe the write.
    pthread_t rel;
    require(pthread_create(&rel, NULL, release_hold_after_ms, (void *)(uintptr_t)40) == 0, "release thread spawned");
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OUT_OFF, 256);
    pthread_join(rel, NULL);
    CHECK(u32_at(OUT_OFF)[0] == (0x12345678u ^ 0x5A5A5A5Au), "sized compute SSBO write visible after pool invalidate");

    // Verify cs_ro_publish learned ro=1, wr=2 on the first dispatch.
    uint32_t ro_m = 0, wr_m = 0;
    mtl_cs_sb_masks(pt->serial, &ro_m, &wr_m);
    CHECK(ro_m == 1u && wr_m == 2u, "mtl_cs_sb_masks learned ro=1 wr=2");

    // 2. Unbounded (size == 0) compute SSBO write observed via nvnBufferInvalidateMappedRange,
    //    while learned RO slot 0 does NOT stall on held work.
    u32_at(RO_OFF)[0] = 0xCAFEBABEu;
    u32_at(UNBOUND_OFF)[0] = 0;
    nvn_queue_test_hold(1);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ro_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, unbound_addr, 0);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    h = P(nvnCommandBufferEndRecording)(&cmd);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);

    t0 = now_ns();
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, RO_OFF, 256);
    uint64_t dt_ro = (now_ns() - t0) / 1000000ull;
    CHECK(dt_ro < 50 && u32_at(UNBOUND_OFF)[0] == 0, "learned RO compute SSBO invalidate does not block on held write");

    require(pthread_create(&rel, NULL, release_hold_after_ms, (void *)(uintptr_t)40) == 0, "release thread spawned");
    P(nvnBufferInvalidateMappedRange)(&out_buf, 0, 1088);
    pthread_join(rel, NULL);
    CHECK(u32_at(UNBOUND_OFF)[0] == (0xCAFEBABEu ^ 0x5A5A5A5Au), "unbounded (size=0) compute SSBO write visible after buffer invalidate");

    // 3. CopyBufferToBuffer and ClearBuffer observed via InvalidateMappedRange without nvnSyncWait.
    u32_at(SRC_OFF)[0] = 0xDEAD1234u;
    u32_at(OUT_OFF)[0] = 0;
    u32_at(OTHER_OFF)[0] = 0;
    nvn_queue_test_hold(1);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferCopyBufferToBuffer)(&cmd, src_addr, out_addr, 64, 0);
    P(nvnCommandBufferClearBuffer)(&cmd, base + OTHER_OFF, 64, 0x778899AAu);
    h = P(nvnCommandBufferEndRecording)(&cmd);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    require(pthread_create(&rel, NULL, release_hold_after_ms, (void *)(uintptr_t)40) == 0, "release thread spawned");
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OUT_OFF, 64);
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OTHER_OFF, 64);
    pthread_join(rel, NULL);
    CHECK(u32_at(OUT_OFF)[0] == 0xDEAD1234u, "CopyBufferToBuffer visible after invalidate");
    CHECK(u32_at(OTHER_OFF)[0] == 0x778899AAu, "ClearBuffer visible after invalidate");

    // 4. Deadlock guard: queue parked on an unsignaled CPU event returns promptly from
    //    InvalidateMappedRange; once signaled, follow-up invalidate observes the GPU write.
    u32_at(EVENT_OFF)[0] = 0;
    u32_at(RO_OFF)[0] = 0x33445566u;
    u32_at(OUT_OFF)[0] = 0;
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferWaitEvent)(&cmd, &event, NVN_EVENT_WAIT_MODE_EQUAL, 1);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ro_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    h = P(nvnCommandBufferEndRecording)(&cmd);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);

    t0 = now_ns();
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OUT_OFF, 256);
    uint64_t dt_parked = (now_ns() - t0) / 1000000ull;
    CHECK(dt_parked < 500 && u32_at(OUT_OFF)[0] == 0, "invalidate does not deadlock on CPU-event-parked queue");

    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 1);
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OUT_OFF, 256);
    CHECK(u32_at(OUT_OFF)[0] == (0x33445566u ^ 0x5A5A5A5Au), "invalidate observes write after CPU signals event");

    // 5. A write ahead of a wait in the same submission: the read waits for the command buffer that
    //    writes its range, while the rest of the submission stays parked on an unsignaled CPU event.
    //    The GPU is held by a shared-event gate, so the read must wait for that command buffer's fence:
    //    with the submission's receipt (unpublished while parked) it gave up at once and read stale memory.
    NVNevent later; P(nvnEventBuilderSetStorage)(&eb, &pool, EVENT_OFF + 64);
    require(P(nvnEventInitialize)(&later, &eb), "second event initialized");
    u32_at(EVENT_OFF + 64)[0] = 0;
    u32_at(RO_OFF)[0] = 0x0BADF00Du;
    u32_at(OUT_OFF)[0] = 0;
    u32_at(OTHER_OFF)[0] = 0;
    g_gate = [g_dev newSharedEvent];
    require(g_gate != nil, "gate event created");
    pthread_mutex_lock(&g_sub_mu); os_unfair_lock_lock(&g_res_mu); [g_q4 waitForEvent:g_gate value:1]; os_unfair_lock_unlock(&g_res_mu); pthread_mutex_unlock(&g_sub_mu);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ro_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    P(nvnCommandBufferWaitEvent)(&cmd, &later, NVN_EVENT_WAIT_MODE_EQUAL, 1);
    P(nvnCommandBufferClearBuffer)(&cmd, base + OTHER_OFF, 64, 0x10203040u);
    h = P(nvnCommandBufferEndRecording)(&cmd);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    require(pthread_create(&rel, NULL, release_gate_after_ms, (void *)(uintptr_t)100) == 0, "gate release thread spawned");
    t0 = now_ns();
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OUT_OFF, 256);
    uint64_t dt_head = (now_ns() - t0) / 1000000ull;
    uint32_t head = u32_at(OUT_OFF)[0];   // read as the invalidate returns, before the gate thread is joined
    pthread_join(rel, NULL);
    CHECK(head == (0x0BADF00Du ^ 0x5A5A5A5Au), "a write ahead of a parked wait is observed after invalidate");
    CHECK(dt_head >= 50 && dt_head < 2000, "the read waited for the held GPU, not for the parked rest of the submission");
    CHECK(u32_at(OTHER_OFF)[0] == 0, "the rest of the submission is still parked");
    P(nvnEventSignal)(&later, NVN_EVENT_SIGNAL_MODE_WRITE, 1);
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OTHER_OFF, 64);
    CHECK(u32_at(OTHER_OFF)[0] == 0x10203040u, "the rest of the submission runs once its event is signaled");

    // 6. Overlapping write on BOTH sides of a parked CPU event wait, with swap-remove placing the
    //    parked node's receipt ahead of the earlier node's receipt in nq_writes: aborting on the
    //    parked receipt must still harvest the earlier node's published fence and wait for the GPU.
    NVNevent later2; P(nvnEventBuilderSetStorage)(&eb, &pool, EVENT_OFF + 128);
    require(P(nvnEventInitialize)(&later2, &eb), "third event initialized");
    u32_at(EVENT_OFF + 128)[0] = 0;
    // Leave one completed write in nq_writes[0] so pruning swaps the last entry (R2) ahead of R1.
    P(nvnQueueFinish)(&queue);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferClearBuffer)(&cmd, base + OTHER_OFF, 64, 0x22334455u);
    h = P(nvnCommandBufferEndRecording)(&cmd);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    P(nvnQueueFinish)(&queue);
    u32_at(RO_OFF)[0] = 0x13572468u;
    u32_at(OUT_OFF)[0] = 0;
    g_gate = [g_dev newSharedEvent];
    require(g_gate != nil, "second gate event created");
    pthread_mutex_lock(&g_sub_mu); os_unfair_lock_lock(&g_res_mu); [g_q4 waitForEvent:g_gate value:1]; os_unfair_lock_unlock(&g_res_mu); pthread_mutex_unlock(&g_sub_mu);
    nvn_queue_test_hold(1);
    reset_cmd();
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_copy, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, ro_addr, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 1, out_addr, 256);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    P(nvnCommandBufferWaitEvent)(&cmd, &later2, NVN_EVENT_WAIT_MODE_EQUAL, 1);
    P(nvnCommandBufferClearBuffer)(&cmd, out_addr, 64, 0x11223344u);
    h = P(nvnCommandBufferEndRecording)(&cmd);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    require(pthread_create(&rel, NULL, release_hold_then_gate, NULL) == 0, "hold-then-gate thread spawned");
    t0 = now_ns();
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OUT_OFF, 256);
    uint64_t dt_overlap = (now_ns() - t0) / 1000000ull;
    uint32_t head2 = u32_at(OUT_OFF)[0];
    pthread_join(rel, NULL);
    CHECK(head2 == (0x13572468u ^ 0x5A5A5A5Au), "abort on parked overlapping write still waits for earlier node's fence");
    CHECK(dt_overlap >= 50 && dt_overlap < 2000, "overlapping read waited for held GPU before aborting parked tail");
    P(nvnEventSignal)(&later2, NVN_EVENT_SIGNAL_MODE_WRITE, 1);
    P(nvnMemoryPoolInvalidateMappedRange)(&pool, OUT_OFF, 256);
    CHECK(u32_at(OUT_OFF)[0] == 0x11223344u, "parked overlapping write runs once its event is signaled");

    P(nvnQueueFinish)(&queue);
    CHECK(!mtl_last_commit_error(), "no GPU error");

    printf("checks: %d, failures: %d\n", checks, failures);
    return failures ? 1 : 0;
} }
