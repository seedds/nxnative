// Standalone CPU-only unit test for Layer 2 nvn_shader.m (linked with Layer 0 nvn_device.m,
// Layer 1 nvn_owner.m + nvn_mem.m, nvn_refl.m, dmsh_chain.c, nvn_tex.c, and game_profile.c —
// no nvn_mtl.m, no hle_nvn.c, no host_msl.m, no Metal GPU).
// Verifies zero reverse link-time dependencies on Layers 3-4, downward runtime hook dispatch,
// I/O op hook dispatch, want lists, shader map parsing/stage lookup, sibling indices, depth mode,
// function-constant value tracking, host specialization bitmasks, and library content digests.
#import "../nvn/nvn_shader.h"
#include "../nvn/host_msl.h"
#include "../../host/dm.h"
#include <objc/runtime.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

// Minimal host / dirty / sparse / host_msl stubs for standalone linking without hle_nvn.c or nvn_mtl.m.
int dm_guest_file_active(void) { return 0; }
void nvn_dirty_open(const void *addr, size_t len) { (void)addr; (void)len; }
void nvn_dirty_close(void) {}
_Atomic uint64_t g_nvn_vp_gen;
int nvn_sparse_alias(uint64_t lo, uint64_t hi) { (void)lo; (void)hi; return 0; }
int nvn_sparse_read_alias(uint64_t lo, uint64_t hi) { (void)lo; (void)hi; return 0; }
__thread _Atomic int dm_host_work;
void nvn_ctl_lens(const void *control, uint32_t *nctl, uint32_t *ncode) {
    (void)control;
    if (nctl) *nctl = 0;
    if (ncode) *ncode = 0;
}
static const uint8_t g_fake_host_msl[] = "fake-bias-clamp-metallib";
const void *host_msl_bytes(const char *name, size_t *out_len) {
    if (name && !strcmp(name, "bias_clamp")) {
        if (out_len) *out_len = sizeof(g_fake_host_msl) - 1;
        return g_fake_host_msl;
    }
    if (out_len) *out_len = 0;
    return NULL;
}
id<MTLLibrary> host_msl_lib(id<MTLDevice> dev, id<MTL4Compiler> compiler, const char *name, NSError **out_error) {
    (void)dev; (void)compiler; (void)name;
    if (out_error) *out_error = nil;
    return nil;
}

static int checks, failed;
#define CHECK(label, cond) do { checks++; if (!(cond)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static int g_warm_calls, g_pso4_calls, g_dev_fn_calls, g_host_lib_calls;
static void stub_warm_start(void) { g_warm_calls++; }
static int stub_has_pso4(void) { g_pso4_calls++; return 0; }
static id<MTLFunction> stub_dev_fn(id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv, NSError **out) {
    (void)lib; (void)name; (void)cv;
    g_dev_fn_calls++;
    if (out) *out = nil;
    return nil;
}
static id<MTLLibrary> stub_host_lib(const char *name, NSError **out) {
    (void)name;
    g_host_lib_calls++;
    if (out) *out = nil;
    return nil;
}

static int g_task_info_calls;
static kern_return_t stub_task_info_fail(task_name_t task, task_flavor_t flavor, task_info_t out, mach_msg_type_number_t *n) {
    (void)task; (void)flavor; (void)out; (void)n;
    g_task_info_calls++;
    return KERN_FAILURE;
}

int main(void) { @autoreleasepool {
    char tmp[] = "/tmp/t_shader.XXXXXX";
    if (!mkdtemp(tmp)) { fprintf(stderr, "mkdtemp failed\n"); return 2; }
    NSString *root = @(tmp);

    // 1. Runtime hooks: shmap_load invokes warm_start exactly once; fn_spec dispatches has_pso4_compiler + dev_fn; bc_fs_fn dispatches host_lib.
    nvn_shader_hooks hooks = {
        .warm_start = stub_warm_start,
        .has_pso4_compiler = stub_has_pso4,
        .dev_fn = stub_dev_fn,
        .host_lib = stub_host_lib,
    };
    nvn_shader_set_runtime_hooks(&hooks);

    NSString *shmapPath = [root stringByAppendingPathComponent:@"shader_map.tsv"];
    NSString *mslRoot = [root stringByAppendingPathComponent:@"msl"];
    NSString *tsv =
        @"# comment line\n"
         "package\tidx\tstage\tkey\tnotes\n"
         "pkg0\t0\tvertex\t1111222233334444\t\n"
         "pkg0\t1\tpixel\t5555666677778888\t\n"
         "pkg0\t2\tcompute\t9999aaaabbbbcccc\t#NDSR@0x100\n"
         "pkg0\t3\tmesh\tddddeeeeffff0001\t\n";
    CHECK("fixture shader_map.tsv written", [tsv writeToFile:shmapPath atomically:YES encoding:NSUTF8StringEncoding error:nil]);
    setenv("DM_NVN_SHMAP", shmapPath.fileSystemRepresentation, 1);
    setenv("DM_MSL_DIR", mslRoot.fileSystemRepresentation, 1);

    shmap_load();
    shmap_load();
    CHECK("shmap_load triggers warm_start hook once", g_warm_calls == 1);
    CHECK("shmap_stage_only resolves vertex/pixel/compute/mesh from compact table",
          [shmap_stage_only(@"1111222233334444") isEqualToString:@"vertex"] &&
          [shmap_stage_only(@"5555666677778888") isEqualToString:@"pixel"] &&
          [shmap_stage_only(@"9999aaaabbbbcccc") isEqualToString:@"compute"] &&
          [shmap_stage_only(@"ddddeeeeffff0001") isEqualToString:@"mesh"]);
    CHECK("compute #NDSR@0x note recorded in g_up_keys", [g_up_keys containsObject:@"9999aaaabbbbcccc"]);
    CHECK("missing key returns nil", shmap_stage_only(@"0000000000000000") == nil);

    // 2. Stage mapping and prog_stage_bit.
    CHECK("stage_of maps all NVN/NVN2 stages",
          stage_of(@"vertex") == 0 && stage_of(@"pixel") == 1 && stage_of(@"geometry") == 2 &&
          stage_of(@"hull") == 3 && stage_of(@"domain") == 4 && stage_of(@"compute") == 5 &&
          stage_of(@"task") == 3 && stage_of(@"mesh") == 4 &&
          stage_of(@"raytracing") == NVN_RT_RESOURCE_STAGE && stage_of(@"invalid") == -1);
    CHECK("prog_stage_bit sets PROG_ST_MESH for mesh and PROG_ST_UNKNOWN for unknown",
          prog_stage_bit(@"vertex") == (1u << 0) &&
          prog_stage_bit(@"mesh") == ((1u << 4) | PROG_ST_MESH) &&
          prog_stage_bit(@"bogus") == PROG_ST_UNKNOWN);

    // 3. table_head_ok and side_entry.
    CHECK("table_head_ok matches exact or space-suffixed header and strips CR",
          table_head_ok(@"# chain b-abc inputs deadbeef", @"# chain b-abc inputs deadbeef") &&
          table_head_ok(@"# chain b-abc inputs deadbeef 2026-01-01\r", @"# chain b-abc inputs deadbeef") &&
          !table_head_ok(@"# chain b-abc inputs deadbeef2", @"# chain b-abc inputs deadbeef") &&
          !table_head_ok(nil, @"# chain b-abc inputs deadbeef"));
    CHECK("side_entry prefers non-empty dictionary entry and falls back to own",
          [side_entry(@{@"entry": @"main_pull"}, @"entry", @"main0") isEqualToString:@"main_pull"] &&
          [side_entry(@{@"entry": @""}, @"entry", @"main0") isEqualToString:@"main0"] &&
          [side_entry(nil, @"entry", @"main0") isEqualToString:@"main0"]);

    // 4. Depth mode & shcache_key & program_depth_zero.
    mtl_device_reset_depth();
    uint32_t gen0 = atomic_load(&g_depth_dev_gen);
    mtl_set_depth_zero(1);
    CHECK("mtl_set_depth_zero toggles g_depth_zero", atomic_load(&g_depth_zero) == 1);
    prog_t pr = {0};
    pr.depth = PROG_DEPTH_UNSET;
    CHECK("program_depth_zero inherits global when UNSET", program_depth_zero(&pr) == 1);
    pr.depth = PROG_DEPTH_MINUS_W;
    CHECK("program_depth_zero respects explicit MINUS_W override", program_depth_zero(&pr) == 0);
    pr.depth = PROG_DEPTH_ZERO;
    CHECK("program_depth_zero respects explicit ZERO override", program_depth_zero(&pr) == 1);
    CHECK("shcache_key appends #z only for depth-sensitive stages when zero=1",
          [shcache_key(@"abcd_b", 0, 1) isEqualToString:@"abcd_b#z"] &&
          [shcache_key(@"abcd_b", 2, 1) isEqualToString:@"abcd_b#z"] &&
          [shcache_key(@"abcd_b", 4, 1) isEqualToString:@"abcd_b#z"] &&
          [shcache_key(@"abcd_b", 1, 1) isEqualToString:@"abcd_b"] &&
          [shcache_key(@"abcd_b", 0, 0) isEqualToString:@"abcd_b"]);
    mtl_device_reset_depth();
    CHECK("mtl_device_reset_depth clears g_depth_zero and bumps gen",
          atomic_load(&g_depth_zero) == 0 && atomic_load(&g_depth_dev_gen) == gen0 + 1);

    // 5. Want list deduplication and route suffix handling.
    NSString *missPath = [root stringByAppendingPathComponent:@"missing.txt"];
    setenv("DM_NVN_MISSING_KEYS", missPath.fileSystemRepresentation, 1);
    shader_missing_note("0123456789abcdef_b");
    shader_missing_note("0123456789abcdef");      // duplicate
    shader_missing_note("fedcba9876543210_bg0");  // geometry route suffix ignored
    shader_missing_note("fedcba9876543210");
    NSString *missContents = [NSString stringWithContentsOfFile:missPath encoding:NSUTF8StringEncoding error:nil];
    CHECK("shader_missing_note deduplicates and filters non-_b suffixes",
          [missContents isEqualToString:@"0123456789abcdef\nfedcba9876543210\n"]);

    // 6. fn_off_* specialization bit packing.
    uint64_t off = fn_off_blend(FN_OFF_BORDER | FN_OFF_SPARSE | 0xff00u, 0x1234u, 0x56789au);
    CHECK("fn_off_blend / bz / rop round-trip cleanly",
          (off & FN_OFF_MASK) == (FN_OFF_BORDER | FN_OFF_SPARSE) &&
          fn_off_bz(off) == 0x1234u && fn_off_rop(off) == 0x56789au &&
          fn_off_canon(off) == off);
    CHECK("plain FN_OFF mask keeps bz/rop dynamic",
          fn_off_bz(FN_OFF_BORDER) == DMSH_BLEND_FC_DYNAMIC &&
          fn_off_rop(FN_OFF_BORDER) == DMSH_BLEND_FC_DYNAMIC);

    // 7. Function constant value recording & lookup via fn4_spec_desc.
    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
    fc_set_bool(cv, DMSH_BORDER_FC, YES);
    fc_set_int(cv, 3, -7);
    fc_set_uint(cv, DMSH_SB_FITS_FC, 0x55u);
    MTL4LibraryFunctionDescriptor *ld = [MTL4LibraryFunctionDescriptor new];
    ld.name = @"main0";
    MTL4SpecializedFunctionDescriptor *sd = fn4_spec_desc(ld, cv);
    NSDictionary<NSNumber *, NSArray *> *rec = fc_lookup(sd.constantValues);
    CHECK("fc_lookup preserves recorded bool/int/uint constants",
          [rec[@(DMSH_BORDER_FC)][0] isEqual:@"ConstantBool"] && [rec[@(DMSH_BORDER_FC)][1] boolValue] &&
          [rec[@3][0] isEqual:@"ConstantInt"] && [rec[@3][1] intValue] == -7 &&
          [rec[@(DMSH_SB_FITS_FC)][0] isEqual:@"ConstantUInt"] && [rec[@(DMSH_SB_FITS_FC)][1] unsignedIntValue] == 0x55u);

    // 8. Content digest and host_msl tagging without Metal GPU.
    NSString *d1 = lib_digest("hello", 5);
    NSString *d2 = lib_digest("hello", 5);
    NSString *d3 = lib_digest("world", 5);
    CHECK("lib_digest is deterministic 32-hex prefix of SHA-256",
          d1.length == 32 && [d1 isEqualToString:d2] && ![d1 isEqualToString:d3]);
    id fakeLib = [NSObject new];
    lib_tag_host((id<MTLLibrary>)fakeLib, "bias_clamp");
    NSString *hostTag = objc_getAssociatedObject(fakeLib, &g_lib_tag);
    CHECK("lib_tag_host tags with host_msl:<name>:<digest>",
          [hostTag hasPrefix:@"host_msl:bias_clamp:"] && hostTag.length == strlen("host_msl:bias_clamp:") + 32);

    // 9. Downward hooks for fn_spec and bc_fs_fn.
    (void)fn_spec((id<MTLLibrary>)fakeLib, @"main0", cv, NULL);
    CHECK("fn_spec queries has_pso4_compiler and falls back to dev_fn hook",
          g_pso4_calls == 1 && g_dev_fn_calls == 1);
    CHECK("bc_fs_fn dispatches host_lib hook", bc_fs_fn(1) == nil && g_host_lib_calls == 1);

    // 10. I/O ops hook: arch_vm_room honors task_info_fn.
    nvn_shader_io_ops io = { .task_info_fn = stub_task_info_fail };
    nvn_shader_set_io_ops(&io);
    uint64_t free_va = 1, largest = 1;
    CHECK("arch_vm_room fails cleanly when task_info_fn returns KERN_FAILURE",
          arch_vm_room(&free_va, &largest) == 0 && g_task_info_calls == 1);
    nvn_shader_set_io_ops(NULL);
    CHECK("arch_vm_room succeeds with default task_info",
          arch_vm_room(&free_va, &largest) == 1 && largest > 0);

    // 11. NvShader arg_len, cb_len, c1_stats, and c1_ensure all-zero fast path.
    NvShader *sh = [NvShader new];
    sh->rf.nb = 2;
    sh->rf.b[0].aid = 1; sh->rf.b[0].n = 0;
    sh->rf.b[1].aid = 4; sh->rf.b[1].n = 3;
    CHECK("shader_arg_len computes 8 * (max_aid + 1)", shader_arg_len(sh) == 8ul * 7ul);
    sh->cb_ext = calloc(16, sizeof *sh->cb_ext);
    sh->cb_ext[2] = 128;
    CHECK("cb_len clamps to cb_ext when smaller than binding",
          cb_len(sh, 2, 1024) == 128 && cb_len(sh, 2, 64) == 64 && cb_len(sh, 3, 1024) == 1024);
    sh->rf.has_c1 = 1;
    sh->rf.c1_len = 64;
    sh->rf.c1 = calloc(1, 64);
    c1_ensure(sh);
    uint32_t c1_bufs = 99; uint64_t c1_alloc = 99, c1_data = 99;
    c1_stats(&c1_bufs, &c1_alloc, &c1_data);
    CHECK("c1_ensure marks all-zero c1 without allocating Metal banks",
          sh->c1_zero == 1 && sh->c1buf == nil && sh->rf.c1 == NULL && c1_bufs == 0 && c1_alloc == 0 && c1_data == 0);

    // Clean up temp fixture directory.
    unsetenv("DM_NVN_SHMAP");
    unsetenv("DM_MSL_DIR");
    unsetenv("DM_NVN_MISSING_KEYS");
    [NSFileManager.defaultManager removeItemAtPath:root error:nil];

    printf("t_shader: %d/%d checks passed\n", checks - failed, checks);
    return failed ? 1 : 0;
} }
