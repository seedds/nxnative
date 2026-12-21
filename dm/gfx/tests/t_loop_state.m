// Compute loop containment readback lifetime (POST_LOOP_HIT before g_done advances under DM_NVN_FAST_WAKE)
// and deferred OP_UPDATE_UB ordering before address-bound storage buffer compute dispatches (NVN_RB_SBUFQ / NVN_RB_SBUFU).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } else printf("PASS: %s\n", label); } while (0)

static const char *COPY_SBUF_MSL =
    "#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "struct Args { device uint *src [[id(0)]]; device uint *dst [[id(1)]]; };\n"
    "kernel void main0(constant Args &a [[buffer(0)]]) {\n"
    "    a.dst[0] = a.src[0];\n"
    "}\n";

static NvShader *make_copy_shader(id<MTLLibrary> lib, const char *key, uint8_t src_kind) {
    NvShader *cs = [NvShader new];
    cs->stage = 5;
    snprintf(cs->key, sizeof cs->key, "%s", key);
    cs->fn = [lib newFunctionWithName:@"main0"];
    cs->ae = [cs->fn newArgumentEncoderWithBufferIndex:0];
    cs->rf.tg[0] = 1; cs->rf.tg[1] = 1; cs->rf.tg[2] = 1;
    cs->rf.nb = 2;
    cs->rf.b[0] = (nvn_rbind){.kind = src_kind, .reg = 0, .off = src_kind == NVN_RB_SBUFQ ? 0x20 : 0, .rw = 0, .aid = 0};
    cs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .rw = 1, .aid = 1};
    return cs;
}

static void test_loop_state_fast_wake(void) {
    // 1. Clean kernel: fast-wake completes the submission, then immediate arena reuse overwrites the slot with 1.
    // Reading in post_run (before g_done unlocks arena reuse) must leave loop_reported == 0 even after feedback drains.
    NvShader *clean = [NvShader new];
    clean->stage = 5; snprintf(clean->key, sizeof clean->key, "aaaa000000000001"); clean->rf.loop_sites = 3;
    mtl_sub_begin();
    uint64_t gpu_clean = loop_state(clean);
    CHECK(gpu_clean != 0, "loop_state allocates hit state for guarded kernel");
    uint64_t f1 = mtl_sub_commit();
    CHECK(mtl_wait_at(f1, 5000000000ull, WS_SYNC), "fast-wake completes clean submission");
    // Force immediate reuse of the just-completed arena block and clobber its bytes with non-UINT32_MAX data.
    mtl_sub_begin();
    NvArena *recycled = nil;
    os_unfair_lock_lock(&g_mu);
    recycled = arena_new(4096);
    os_unfair_lock_unlock(&g_mu);
    memset(recycled->cpu, 0x01, 4096);
    [g_sub_arenas addObject:recycled];
    uint64_t f1b = mtl_sub_commit();
    CHECK(mtl_wait(f1b, 5000000000ull), "arena-reuse submission completes");
    mtl_drain();
    CHECK(atomic_load(&clean->loop_reported) == 0, "clobbering recycled arena after fast-wake causes no false loop cap report");

    // 2. Capped kernel: GPU writes site 2 into the hit slot; post_early reports it immediately before feedback/reuse.
    NvShader *hit = [NvShader new];
    hit->stage = 5; snprintf(hit->key, sizeof hit->key, "aaaa000000000002"); hit->rf.loop_sites = 3;
    id<MTLBuffer> src = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
    res_add(src);
    *(uint32_t *)src.contents = 2u;
    mtl_sub_begin();
    uint64_t gpu_hit = loop_state(hit);
    CHECK(gpu_hit != 0 && g_cur_arena != nil, "loop_state allocates hit state in current arena");
    uint64_t hit_off = (gpu_hit + DMSH_LOOP_HIT) - g_cur_arena->gpu;
    id<MTL4ComputeCommandEncoder> e = blit();
    enc_b_copy_buffer(e, src, 0, g_cur_arena->buf, hit_off, 4);
    uint64_t f2 = mtl_sub_commit();
    CHECK(mtl_wait_at(f2, 5000000000ull, WS_SYNC), "fast-wake completes capped submission");
    CHECK(atomic_load(&hit->loop_reported) == 1, "capped kernel is reported immediately during fast-wake post_run before arena reuse");
    mtl_drain();
    res_remove(src);
}

static void test_ubd_sbuf_dispatch(void) {
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@(COPY_SBUF_MSL) options:nil error:&err];
    CHECK(lib != nil, "compiled runtime compute shader for SBUFQ/SBUFU ordering test");
    if (!lib) { fprintf(stderr, "metal compile error: %s\n", err.localizedDescription.UTF8String); return; }

    size_t pool_sz = 65536;
    uint8_t *mem = mmap(NULL, pool_sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(mem != MAP_FAILED, "mapped guest pool for SBUFQ/SBUFU GPU test");
    mtl_pool_add(mem, pool_sz);

    uint64_t base = (uint64_t)(uintptr_t)mem;
    uint64_t src_addr = base + 4096;
    uint64_t dst_addr = base + 16384;
    uint64_t ubo_addr = base + 24576;

    // 1. NVN_RB_SBUFQ: deferred OP_UPDATE_UB must land before compute dispatch reads via push-constant address.
    NvShader *cs_q = make_copy_shader(lib, "bbbb000000000001", NVN_RB_SBUFQ);
    prog_t pq = {.serial = 975001}; NvProg *npq = [NvProg new]; npq->sh[5] = cs_q; serial_put(pq.serial, npq);
    *(uint32_t *)(uintptr_t)src_addr = 0x11111111u;
    *(uint32_t *)(uintptr_t)dst_addr = 0u;
    uint32_t want_q = 0x12345678u;

    mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
    mtl_sub_update(&want_q, src_addr, sizeof want_q);
    CHECK(g_nubd > 0, "SBUFQ test queued deferred OP_UPDATE_UB outside render pass");
    _Alignas(p_push_const) uint8_t pc_raw[sizeof(p_push_const) + 8];
    p_push_const *pc = (p_push_const *)pc_raw;
    *pc = (p_push_const){.compute = 1, .offset = 0x20, .size = 8};
    memcpy(pc->data, &src_addr, 8);
    state_op(OP_PUSH_CONST, pc);
    S.ssbo[5][0] = (p_bind_buf){.addr = dst_addr, .size = 256};
    S.cprog = &pq;
    p_dispatch dp = {.x = 1, .y = 1, .z = 1};
    dispatch(&dp);
    CHECK(g_nubd == 0, "dispatch landed deferred OP_UPDATE_UB before NVN_RB_SBUFQ kernel");
    uint64_t fq = mtl_sub_commit();
    CHECK(mtl_wait(fq, 5000000000ull), "SBUFQ submission completed");
    mtl_drain();
    CHECK(*(uint32_t *)(uintptr_t)dst_addr == want_q, "NVN_RB_SBUFQ compute shader read deferred OP_UPDATE_UB value");

    // 2. NVN_RB_SBUFU: deferred OP_UPDATE_UB on target buffer must land before compute dispatch reads via UBO pointer.
    NvShader *cs_u = make_copy_shader(lib, "bbbb000000000002", NVN_RB_SBUFU);
    prog_t pu = {.serial = 975002}; NvProg *npu = [NvProg new]; npu->sh[5] = cs_u; serial_put(pu.serial, npu);
    *(uint32_t *)(uintptr_t)src_addr = 0x22222222u;
    *(uint32_t *)(uintptr_t)dst_addr = 0u;
    *(uint64_t *)(uintptr_t)ubo_addr = src_addr;
    uint32_t want_u = 0x87654321u;

    mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
    mtl_sub_update(&want_u, src_addr, sizeof want_u);
    CHECK(g_nubd > 0, "SBUFU test queued deferred OP_UPDATE_UB outside render pass");
    S.ubo[5][0] = (p_bind_buf){.addr = ubo_addr, .size = 256};
    S.ssbo[5][0] = (p_bind_buf){.addr = dst_addr, .size = 256};
    S.cprog = &pu;
    dispatch(&dp);
    CHECK(g_nubd == 0, "dispatch landed deferred OP_UPDATE_UB before NVN_RB_SBUFU kernel");
    uint64_t fu = mtl_sub_commit();
    CHECK(mtl_wait(fu, 5000000000ull), "SBUFU submission completed");
    mtl_drain();
    CHECK(*(uint32_t *)(uintptr_t)dst_addr == want_u, "NVN_RB_SBUFU compute shader read deferred OP_UPDATE_UB value");

    mtl_pool_del(mem);
    munmap(mem, pool_sz);
}

int main(void) { @autoreleasepool {
    alarm(60);
    mtl_init();
    if (!g_dev) { fprintf(stderr, "no Metal device\n"); return 1; }
    test_loop_state_fast_wake();
    test_ubd_sbuf_dispatch();
    mtl_drain();
    printf("t_loop_state: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
