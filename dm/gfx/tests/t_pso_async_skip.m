// Verify async non-blocking PSO fallback (DM_PSO_ASYNC_SKIP) and compute prefetch (progpf_precompile_compute):
// 1. Default headless mode keeps synchronous compile (zero impact on single-frame tests/captures).
// 2. Under DM_PSO_ASYNC_SKIP=force, a cold render miss with no pulling stand-in kicks pp_bg_queue() and returns NULL
//    without blocking the submit thread, records demand early, and returns the compiled pipeline once ready with 0 wait.
// 3. Transform feedback, rasterizer discard, and storage-writing programs are never skipped even under async mode.
// 4. progpf_precompile_compute builds a compute pipeline off-thread into WarmItem(kind=2) so warm_claim + dispatch_pso hit g_cps.
#include "../nvn/nvn_mtl.m"
#include <unistd.h>
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(name, cond) do { checks++; if (!(cond)) { failed++; fprintf(stderr, "FAIL: %s (%d)\n", name, __LINE__); } } while (0)

int main(int argc, char **argv) { @autoreleasepool {
    alarm(90);
    int sync_mode = argc == 2 && !strcmp(argv[1], "--default-headless");
    setenv("DM_PSO_ARCHIVE", "off", 1);
    setenv("DM_PSO_MANIFEST", "off", 1);
    setenv("DM_PSO_PREBUILD", "0", 1);
    setenv("DM_PSO_HYBRID", "1", 1);
    setenv("DM_NVN_PREDICT", "0", 1);
    unsetenv("DM_SAVE");
    if (sync_mode) {
        unsetenv("DM_WINDOW");
        unsetenv("DM_PSO_ASYNC_SKIP");
    } else {
        setenv("DM_PSO_ASYNC_SKIP", "force", 1);
    }
    mtl_init();
    CHECK("Metal 4 hybrid path available", hybrid_on());
    if (!hybrid_on()) return 2;

    NSError *error = nil;
    NSString *src = @"#include <metal_stdlib>\n"
                    @"using namespace metal;\n"
                    @"vertex float4 v_main(uint i [[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
                    @"fragment float4 f_main() { return float4(0, 1, 0, 1); }\n"
                    @"kernel void c_main(device uint *out [[buffer(0)]], uint tid [[thread_position_in_grid]]) { out[tid] = tid; }\n";
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&error];
    CHECK("synthetic library compiles", lib != nil);
    if (!lib) return 2;

    NvShader *vs = [NvShader new], *fs = [NvShader new], *cs = [NvShader new];
    vs->stage = 0; fs->stage = 1; cs->stage = 5;
    vs->has_pull = 0; // no pulling entry -> exercises the exact "no pulling entry" / unarchived miss path
    fs->rf.color_known = 1; fs->rf.color_mask = 1;
    cs->rf.tg[0] = 32; cs->rf.tg[1] = 1; cs->rf.tg[2] = 1;
    strlcpy(vs->key, "aaaaaaaaaaaaaaaa_b", sizeof vs->key);
    strlcpy(fs->key, "bbbbbbbbbbbbbbbb_b", sizeof fs->key);
    strlcpy(cs->key, "cccccccccccccccc_b", sizeof cs->key);
    vs->fn = fn4_note([lib newFunctionWithName:@"v_main"], lib, @"v_main", nil);
    fs->fn = fn4_note([lib newFunctionWithName:@"f_main"], lib, @"f_main", nil);
    cs->fn = fn4_note([lib newFunctionWithName:@"c_main"], lib, @"c_main", nil);
    CHECK("synthetic functions exist", vs->fn && fs->fn && cs->fn);
    if (!vs->fn || !fs->fn || !cs->fn) return 2;

    NvProg *pr = [NvProg new]; pr->sh[0] = vs; pr->sh[1] = fs;
    state_reset(); memset(&g_pass, 0, sizeof g_pass);
    g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm; g_pass.samples = 1;

    if (sync_mode) {
        CHECK("headless default disables async skip", pso_async_skip_mode() == 0);
        S.chmask.mask = 15;
        id<MTLRenderPipelineState> ps = pso_get(pr, nil);
        CHECK("headless default compiles synchronously on call 1", ps != nil);
        CHECK("headless default records 0 async skips", atomic_load(&g_pso_async_skips) == 0);
        printf("t_pso_async_skip default-headless: %d checks, %d failed\n", checks, failed);
        return failed != 0;
    }

    CHECK("DM_PSO_ASYNC_SKIP=force enables async skip mode 2", pso_async_skip_mode() == 2);

    // Suspend pp_bg_queue workers so we can deterministically observe the non-blocking skip before completion
    dispatch_queue_t queues[8]; int nq = 0;
    for (int i = 0; i < 9; i++) {
        dispatch_queue_t q = pp_bg_queue();
        int seen = 0; for (int j = 0; j < nq; j++) seen |= q == queues[j];
        if (seen) break;
        queues[nq++] = q;
        dispatch_suspend(q);
    }

    S.chmask.mask = 15;
    uint64_t wait0 = g_pw_n[3] + g_pw_n[4];
    id<MTLRenderPipelineState> first = pso_get(pr, nil);
    CHECK("cold miss returns NULL without blocking", first == nil);
    CHECK("async skip counter increments on miss", atomic_load(&g_pso_async_skips) == 1);
    CHECK("submit thread wait counter stays 0", (g_pw_n[3] + g_pw_n[4]) == wait0);

    // Calling again while still pending skips cleanly without duplicate kicks
    id<MTLRenderPipelineState> second = pso_get(pr, nil);
    CHECK("pending miss still returns NULL", second == nil);
    CHECK("async skip counter increments while pending", atomic_load(&g_pso_async_skips) == 2);

    // Resume workers and wait for background compile to complete
    for (int i = 0; i < nq; i++) dispatch_resume(queues[i]);
    for (int i = 0; i < nq; i++) dispatch_sync(queues[i], ^{});

    id<MTLRenderPipelineState> ready = pso_get(pr, nil);
    CHECK("completed background build is claimed on next draw", ready != nil);
    CHECK("zero synchronous waits across full async lifecycle", (g_pw_n[3] + g_pw_n[4]) == wait0);

    // Safety guard 1: transform feedback draws must NEVER be skipped
    S.chmask.mask = 7;
    S.tf_on = 1;
    id<MTLRenderPipelineState> tf_ps = pso_get(pr, nil);
    CHECK("transform feedback draw compiles synchronously (never skipped)", tf_ps != nil);
    S.tf_on = 0;

    // Safety guard 2: storage-writing programs must NEVER be skipped
    NvProg *sw_pr = [NvProg new]; sw_pr->sh[0] = vs; sw_pr->sh[1] = fs;
    sw_pr->c_sw = 2; // cached storage write flag (1 + bitmask 1)
    S.chmask.mask = 3;
    id<MTLRenderPipelineState> sw_ps = pso_get(sw_pr, nil);
    CHECK("storage-writing program compiles synchronously (never skipped)", sw_ps != nil);

    // Compute prefetch: progpf_precompile_compute -> warm_claim -> dispatch_pso hits g_cps with 0 builds
    progpf_precompile_compute(cs, @(cs->key), 0);
    warm_claim();
    uint64_t built_before = atomic_load(&g_cps_built);
    id<MTLComputePipelineState> cps = dispatch_pso(cs);
    CHECK("prefetched compute pipeline is claimed by warm_claim and hits g_cps", cps != nil);
    CHECK("dispatch_pso performs 0 synchronous compute builds after prefetch", atomic_load(&g_cps_built) == built_before);

    printf("t_pso_async_skip force: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
