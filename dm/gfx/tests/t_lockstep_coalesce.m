// Lockstep (DM_LOCKSTEP=1) and the queue worker's coalescing (nvn_queue.inc, NQ_COMMANDS): the worker pulls the next command submission of the same queue and frame into the
// Metal submission it is building when that submission is already queued (and mtl_sub_can_coalesce allows it), so how the game's submissions are grouped into Metal submissions
// depends on how far the game thread has submitted by the time the worker looks, which is host timing. Under lockstep the grouping decides the GPU timestamps the game reads back
// and the order of the GPU's write-backs, so the worker must not coalesce there. Two command buffers that only clear a render target (an open render pass, which the worker may
// coalesce) are submitted while the queue is held (nvn_queue_test_hold: the worker takes no queued work), so both are queued when it looks; the count of Metal submissions
// committed for them (mtl_last_fence) tells one group from two. With lockstep off main coalesces them into one; under lockstep each is its own. The mode is the environment's
// (check_t_lockstep_coalesce runs both); dm_lockstep_running is t_lockstep_coalesce_ls.c's.
// Also: a settle with a pending mapped-event wait (21, lockstep) and a failed SyncWait's length (29, both modes), below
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

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } else fprintf(stderr, "ok: %s\n", label); } while (0)
enum { W = 8, H = 8, POOL_BYTES = 2 << 20, CMD_OFF = 0, CMD_LEN = 0x80000, TEX_A = 0x80000, EV_OFF = 0xa0000 };

static NVNevent event;
static NVNdevice device; static NVNqueue queue; static NVNmemoryPool pool; static NVNcommandBuffer cmd; static NVNtexture target; static uint8_t *memory;
static NVNcommandHandle record_clear(float r, float g) {
    P(nvnCommandBufferBeginRecording)(&cmd);
    const NVNtexture *colors[] = {&target}; const float c[] = {r, g, 0, 1};
    P(nvnCommandBufferSetRenderTargets)(&cmd, 1, colors, NULL, NULL, NULL);
    P(nvnCommandBufferSetViewports)(&cmd, 0, 1, (const float[]){0, 0, W, H});
    P(nvnCommandBufferSetScissor)(&cmd, 0, 0, W, H);
    P(nvnCommandBufferClearColor)(&cmd, 0, c, 15);
    return P(nvnCommandBufferEndRecording)(&cmd);
}
static int finish(void) {
    NVNsync s; P(nvnSyncInitialize)(&s, &device);
    P(nvnQueueFenceSync)(&queue, &s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNsyncWaitResult r = P(nvnSyncWait)(&s, 5000000000ull); P(nvnSyncFinalize)(&s);
    return r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED;
}

// A clear behind a wait on the event word reaching 1
static NVNcommandHandle record_wait_clear(void) {
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferWaitEvent)(&cmd, &event, NVN_EVENT_WAIT_MODE_EQUAL, 1);
    const NVNtexture *colors[] = {&target}; const float c[] = {0, 0, 1, 1};
    P(nvnCommandBufferSetRenderTargets)(&cmd, 1, colors, NULL, NULL, NULL);
    P(nvnCommandBufferClearColor)(&cmd, 0, c, 15);
    return P(nvnCommandBufferEndRecording)(&cmd);
}
// 21 (lockstep): the game sets an event word the queue waits on by a plain store through mapped pool memory (not nvnEventSignal), then the thread on turn settles the GPU
// (dm_nvn_gpu_settle, as at its next SVC or clock read). The worker sees such a store only at its 1 ms poll, and meanwhile the queue counts as at rest, so a settle that does
// not look again lets the waiting work land up to 1 ms later, between two SVCs. Five rounds: in each the work must be committed when the settle returns. Neighbour: the same
// with nvnEventSignal, which wakes the worker
static int settle_round(int plain) {
    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 0);
    NVNcommandHandle h = record_wait_clear();
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    usleep(20000);   // the worker has seen the wait and parked on it
    uint64_t f0 = mtl_last_fence();
    if (plain) *(volatile uint32_t *)(memory + EV_OFF) = 1; else P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 1);
    dm_nvn_gpu_settle();
    int landed = mtl_last_fence() > f0;
    finish();
    return landed;
}
// 29 (both modes): a SyncWait on a fence behind a wait that is never satisfied. Lockstep raises a short timeout to 50 ms for the GPU; on failure it must answer TIMEOUT_EXPIRED
// after that one wait, not wait a second time (100 ms). Lockstep off: main's answer after the game's own 10 ms
static NVNsyncWaitResult failed_wait(uint64_t *ms) {
    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 0);
    NVNcommandHandle h = record_wait_clear();
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    NVNsync s; P(nvnSyncInitialize)(&s, &device);
    P(nvnQueueFenceSync)(&queue, &s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    uint64_t t0 = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    NVNsyncWaitResult r = P(nvnSyncWait)(&s, 10000000ull);
    *ms = (clock_gettime_nsec_np(CLOCK_MONOTONIC) - t0) / 1000000;
    P(nvnSyncFinalize)(&s);
    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 1);   // let the queue go on
    finish();
    return r;
}

int main(void) { @autoreleasepool {
    alarm(60);
    int ls = dm_lockstep();
    mtl_init();
    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db);
    CHECK(P(nvnDeviceInitialize)(&device, &db), "device initialized");
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &device);
    CHECK(P(nvnQueueInitialize)(&queue, &qb), "queue initialized");
    if (posix_memalign((void **)&memory, getpagesize(), POOL_BYTES)) abort();
    memset(memory, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &device);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, memory, POOL_BYTES); P(nvnMemoryPoolBuilderSetFlags)(&pb, 0x24);
    CHECK(P(nvnMemoryPoolInitialize)(&pool, &pb), "pool initialized");
    CHECK(P(nvnCommandBufferInitialize)(&cmd, &device), "command buffer initialized");
    P(nvnCommandBufferAddCommandMemory)(&cmd, &pool, CMD_OFF, CMD_LEN);
    NVNtextureBuilder tb = {0}; P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
    P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D); P(nvnTextureBuilderSetSize2D)(&tb, W, H);
    P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8); P(nvnTextureBuilderSetStorage)(&tb, &pool, TEX_A);
    CHECK(P(nvnTextureInitialize)(&target, &tb), "render target initialized");

    NVNcommandHandle warm = record_clear(0, 0);   // a first submission: the queue worker and the target's Metal texture come up outside the measured part
    P(nvnQueueSubmitCommands)(&queue, 1, &warm);
    CHECK(finish(), "a first submission completes");

    NVNcommandHandle h1 = record_clear(1, 0), h2 = record_clear(0, 1);
    uint64_t f0 = mtl_last_fence();
    nvn_queue_test_hold(1);
    P(nvnQueueSubmitCommands)(&queue, 1, &h1);
    P(nvnQueueSubmitCommands)(&queue, 1, &h2);
    nvn_queue_test_hold(0);
    CHECK(finish(), "two clears submitted while the queue was held complete");
    uint64_t n = mtl_last_fence() - f0;
    if (ls) CHECK(n == 2, "under lockstep the queue worker does not coalesce NQ_COMMANDS submissions");
    else CHECK(n == 1, "lockstep off: the queue worker coalesces two queued NQ_COMMANDS submissions into one Metal submission");
    fprintf(stderr, "  (DM_LOCKSTEP %d: %llu Metal submission(s) for the two)\n", ls, (unsigned long long)n);

    NVNeventBuilder eb = {0}; P(nvnEventBuilderSetDefaults)(&eb); P(nvnEventBuilderSetStorage)(&eb, &pool, EV_OFF);
    CHECK(P(nvnEventInitialize)(&event, &eb), "event initialized");
    if (ls) {
        int plain = 0, signalled = 0;
        for (int i = 0; i < 5; i++) { plain += settle_round(1); signalled += settle_round(0); }
        CHECK(plain == 5, "under lockstep a settle with a pending mapped-event wait finds the game's store before it reports rest");
        CHECK(signalled == 5, "under lockstep a settle after nvnEventSignal returns with the waiting work committed");
        fprintf(stderr, "  (work committed when the settle returned: after a plain store %d of 5, after nvnEventSignal %d of 5)\n", plain, signalled);
    }
    uint64_t ms = 0; NVNsyncWaitResult r = failed_wait(&ms);
    if (ls) CHECK(r == NVN_SYNC_WAIT_RESULT_TIMEOUT_EXPIRED && ms >= 45 && ms < 80, "in lockstep a failed SyncWait waits once");
    else CHECK(r == NVN_SYNC_WAIT_RESULT_TIMEOUT_EXPIRED && ms >= 9 && ms < 40, "a failed SyncWait answers after the game's own timeout (main)");
    fprintf(stderr, "  (DM_LOCKSTEP %d: a SyncWait of 10 ms on a fence that does not signal answered %d after %llu ms)\n", ls, (int)r, (unsigned long long)ms);
    printf("lockstep coalesce: %d checks, %d failed\n", checks, failed);
    fflush(stdout); fflush(stderr);
    _exit(failed != 0);
} }
