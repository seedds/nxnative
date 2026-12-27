// Lockstep (DM_LOCKSTEP=1) and the encode thread's submission merging (nvn_rec.h, held submissions): with the encode thread on, a submission that reaches it while the GPU still
// runs earlier work is held and goes to the queue in one commit with the ones after it. Whether it is held is the GPU's progress at that host moment (rx_inflight), so under
// lockstep the commits, and with them the GPU timestamps the game reads back and the order of the GPU's write-backs, would differ per run: under lockstep every submission is
// committed on its own. Three submissions recorded while the encode thread is held by a queue block and "the GPU runs earlier work" is the counter raised by hand (as t_feedback.m's
// merge_case): with lockstep off they go in one commit (main's merging; DM_NVN_SUB_MERGE=0 is main's switch for the other way, run as a reference), under lockstep in three.
// The mode is the environment's (check_t_lockstep_merge runs all three); dm_lockstep_running() is hle_thread.c's in the host (lockstep from the main thread's first
// instruction): here it is on from the start whenever DM_LOCKSTEP is
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
int dm_lockstep_running(void) { return dm_lockstep(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } else fprintf(stderr, "ok: %s\n", label); } while (0)

static void target(tex_t *t, uint64_t serial) {
    *t = (tex_t){.magic=MAGIC('T','E','X',0), .serial=serial};
    t->d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_RGBA8, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    MTLTextureDescriptor *d = tex_desc(t, 0); d.storageMode = MTLStorageModeShared;
    id<MTLTexture> texture = [g_dev newTextureWithDescriptor:d];
    CHECK(texture != nil, "render target created");
    res_add(texture); mtl_tex_init(t); serial_put(serial, texture);
}
static void clear(MTLClearColor color) { R.clear_c[0] = 1; R.cc[0] = color; CHECK(rp_begin() != nil, "render pass opens"); }

int main(void) { @autoreleasepool {
    alarm(60);
    const char *sm = getenv("DM_NVN_SUB_MERGE"); int ls = dm_lockstep(), nomerge = sm && !strcmp(sm, "0");
    mtl_init();
    CHECK(rec_on(), "Metal encoding runs on its own thread (DM_NVN_ENC_THREAD), where submissions are merged");
    if (!rec_on()) { printf("lockstep merge: %d checks, %d failed\n", checks, failed); return 1; }
    tex_t colour; target(&colour, 99820);
    // one submission first: the encode thread starts with the first one (g_rb_started), and only then do queue operations go through it
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour; clear(MTLClearColorMake(0, 0, 0, 1)); rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && g_rb_started, "a first submission completes and starts the encode thread");
    int hold_lim = (int)rx_hold_limit();
    rec_drain(); for (int i = 0; i < 20000 && (atomic_load(&g_rx_fly) || atomic_load(&g_seg_inflight)); i++) usleep(100);
    uint64_t cbs0 = g_rx_cbs, merged0 = g_rx_merged;
    dispatch_semaphore_t gate = dispatch_semaphore_create(0);
    atomic_fetch_add(&g_rx_busy_hold, hold_lim);
    rec_queue_block(^{ dispatch_semaphore_wait(gate, DISPATCH_TIME_FOREVER); }); rec_publish();
    uint64_t f[3];
    for (int k = 0; k < 3; k++) {
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour;
        clear(MTLClearColorMake(k == 0, k == 1, k == 2, 1)); rp_end();
        f[k] = mtl_sub_commit();
    }
    dispatch_semaphore_signal(gate);
    for (int i = 0; i < 50000 && g_done < f[2]; i++) usleep(100);
    CHECK(g_done >= f[2], "three submissions behind running work complete");
    atomic_fetch_sub(&g_rx_busy_hold, hold_lim);
    rec_drain();
    uint64_t merged = g_rx_merged - merged0, cbs = g_rx_cbs - cbs0;
    if (ls) CHECK(merged == 0 && cbs == 3, "under lockstep, consecutive submissions are not merged by host timing");
    else if (nomerge) CHECK(merged == 0 && cbs == 3, "DM_NVN_SUB_MERGE=0: each submission is its own commit");
    else CHECK(merged == 3 && cbs == 1, "lockstep off: submissions behind running work go to the queue in one commit");
    fprintf(stderr, "  (DM_LOCKSTEP %d, DM_NVN_SUB_MERGE %s: %llu merged, %llu commits)\n", ls, sm ? sm : "default", (unsigned long long)merged, (unsigned long long)cbs);
    printf("lockstep merge: %d checks, %d failed\n", checks, failed);
    fflush(stdout); fflush(stderr);
    _exit(failed != 0);
} }
