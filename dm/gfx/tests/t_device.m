// Standalone CPU-only unit test for Layer 0 nvn_device.m (linked without nvn_mtl.m, nvn_owner.m, hle_nvn.c, or a Metal GPU).
// Verifies zero reverse dependencies on the renderer: device factory hook, classic fallback path,
// budget/working-set helpers, aliasing visibility flags, commit feedback fanout, and slow-commit sampling.
#import "../nvn/nvn_device.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int dm_guest_file_active(void) { return 0; }

static int checks, failed;
#define CHECK(label, cond) do { checks++; if (!(cond)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

@interface FakeClassicDevice : NSObject
@property(readonly) NSString *name;
@property(readonly) BOOL hasUnifiedMemory;
- (id)newCommandQueue;
@end

@implementation FakeClassicDevice
- (NSString *)name { return @"FakeClassicGPU"; }
- (BOOL)hasUnifiedMemory { return YES; }
- (id)newCommandQueue { return [NSObject new]; }
@end

static int g_factory_calls;
static id<MTLDevice> fake_device_factory(void) {
    g_factory_calls++;
    return (id<MTLDevice>)[FakeClassicDevice new];
}

int main(void) { @autoreleasepool {
    // 1. Working-set and residency-budget pressure thresholds.
    CHECK("small_working_set identifies < 6 GiB devices",
          !small_working_set(0) && small_working_set(4ull << 30) && !small_working_set(6ull << 30));
    uint64_t ws = 100ull << 20;
    CHECK("res_budget_pressure tiers 0/1/2/3",
          res_budget_pressure(0, ws) == 0 &&
          res_budget_pressure(74ull << 20, ws) == 0 &&
          res_budget_pressure(75ull << 20, ws) == 1 &&
          res_budget_pressure(85ull << 20, ws) == 2 &&
          res_budget_pressure(92ull << 20, ws) == 3);

    // 2. Aliasing visibility flags.
    CHECK("resource_vis starts without ResourceAlias", resource_vis() == MTL4VisibilityOptionDevice);
    mtl_sparse_alias_delta(1);
    CHECK("mtl_sparse_alias_delta(+1) enables ResourceAlias",
          resource_vis() == (MTL4VisibilityOptionDevice | MTL4VisibilityOptionResourceAlias));
    mtl_sparse_alias_delta(-1);
    CHECK("mtl_sparse_alias_delta(-1) clears ResourceAlias", resource_vis() == MTL4VisibilityOptionDevice);

    // 3. Slow-commit sampling cadence (first 20, then every 100th).
    _Atomic uint64_t cnt = 0;
    int logged = 0;
    for (int i = 0; i < 120; i++) {
        uint64_t n = slow_commit_log_number(&cnt);
        if (i < 20) CHECK("first 20 slow commits log", n == (uint64_t)(i + 1));
        else if (i == 99) CHECK("100th slow commit logs", n == 100);
        else CHECK("intermediate slow commits suppressed", n == 0);
        if (n) logged++;
    }
    CHECK("exact slow-commit count logged in 120 samples", logged == 21);

    // 4. Snapshot residency accounting helpers.
    atomic_store(&g_res_alloc_bytes, 10u << 20);
    atomic_store(&g_tmp_res_alloc_bytes, 2u << 20);
    atomic_store(&g_snap_res_alloc_bytes, 4u << 20);
    CHECK("res_alloc_bytes sums without/with snapshots",
          res_alloc_bytes_without_snapshots() == (12u << 20) && res_alloc_bytes_total() == (16u << 20));
    char note[64] = "";
    snap_res_note(note, sizeof note);
    CHECK("snap_res_note formats non-zero snapshots", strstr(note, "(+4.0 MB snapshots)") != NULL);
    atomic_store(&g_snap_res_alloc_bytes, 0);
    snap_res_note(note, sizeof note);
    CHECK("snap_res_note clears on zero snapshots", note[0] == 0);

    // 5. DmCommitFB + DmPartFB block fanout.
    DmCommitFB *fb = [DmCommitFB new];
    __block int called = 0;
    __block double got_t0 = 0, got_t1 = 0;
    [fb addFeedbackHandler:^(id<MTL4CommitFeedback> f) { called++; got_t0 = f.GPUStartTime; got_t1 = f.GPUEndTime; }];
    [fb addFeedbackHandler:^(id<MTL4CommitFeedback> f) { (void)f; called++; }];
    DmPartFB *part = [DmPartFB new]; part->t0 = 1.25; part->t1 = 2.5;
    for (void (^b)(id<MTL4CommitFeedback>) in fb->blocks) b((id<MTL4CommitFeedback>)part);
    CHECK("DmCommitFB fans out to all blocks with DmPartFB timestamps", called == 2 && got_t0 == 1.25 && got_t1 == 2.5);

    // 6. Device factory hook and classic fallback path without a real GPU.
    setenv("DM_TEST_NO_METAL4", "1", 1);
    atomic_store(&g_classic_ok, 1);
    nvn_device_set_factory(fake_device_factory);
    int m4 = nvn_device_init_core();
    CHECK("nvn_device_init_core invokes custom factory and falls back to classic",
          g_factory_calls == 1 && m4 == 0 && g_classic == 1 && g_dev != nil && g_q != nil && g_q4 == nil && g_res == nil);
    CHECK("res_pending is 0 when idle", !res_pending());

    printf("t_device: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
