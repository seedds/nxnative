// A whole clear waiting as a lazy clear (lc_push) lands before a later scissored clear of the same target, never after it: the pass a triangle clear opens takes it as its load
// action (clear_color_tri, clear_ds_tri), and a scissored zero clear's copy lands it first (clear_rect_zero). FINAL FANTASY IX clears the window whole, then its 4:3 field view
// with a scissor, and draws the field in that pass; the whole clear landed in the next pass and wiped the field.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static uint8_t ops[8192]; static size_t nops;
static void *op(uint32_t code, size_t size) { op_hdr h = {code, (uint32_t)(sizeof h + size)}; memcpy(ops + nops, &h, sizeof h); void *a = ops + nops + sizeof h; memset(a, 0, size); nops += h.size; return a; }

static void adjacent_texture_clears(void) {
    tex_t t[2];
    id<MTLTexture> targets[2];
    const size_t snapshot_offset = (sizeof(p_clear_tex) + 7) & ~(size_t)7;
    nops = 0;
    for (int i = 0; i < 2; i++) {
        t[i] = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .serial = (uint64_t)(99820 + i),
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
        MTLTextureDescriptor *desc = tex_desc(&t[i], 0);
        desc.usage |= MTLTextureUsageRenderTarget;
        targets[i] = [g_dev newTextureWithDescriptor:desc];
        CHECK(targets[i], "the independent clear target allocates");
        if (!targets[i]) return;
        res_add(targets[i]); mtl_tex_init(&t[i]); serial_put(t[i].serial, targets[i]);
        p_clear_tex *clear = op(OP_CLEAR_TEX, snapshot_offset + sizeof(tex_t));
        tex_t *snap = (void *)((uint8_t *)clear + snapshot_offset);
        *snap = t[i];
        *clear = (p_clear_tex){.tex = snap, .r = {0, 0, 0, 8, 8, 1}, .mask = 0xf, .c.f = {i == 0, i == 1, 0, 1}};
    }
    op(OP_END, 0);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    int encoders = g_cm_enc;
    mtl_exec(ops);
    CHECK(g_cm_enc == encoders + 1, "consecutive full clears use one render encoder");
    id<MTLBuffer> out = [g_dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];
    res_add(out);
    for (int i = 0; i < 2; i++)
        enc_b_copy_texture_buffer(blit(), targets[i], 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, (NSUInteger)i * 2048, 256, 2048);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "batched clear completes with Metal validation");
    for (int i = 0; i < 2; i++) {
        const uint8_t want[4] = {i == 0 ? 255 : 0, i == 1 ? 255 : 0, 0, 255};
        int exact = 1;
        for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++)
            exact &= !memcmp((const uint8_t *)out.contents + i * 2048 + y * 256 + x * 4, want, sizeof want);
        CHECK(exact, "each attachment has its exact clear colour");
        mtl_tex_release(&t[i]);
    }
}

static void selective_persist_many_targets(void) {
    enum { N = 10 };
    tex_t t[N]; id<MTLTexture> mt[N];
    for (int i = 0; i < N; i++) {
        t[i] = (tex_t){.magic = MAGIC('T','E','X',0), .serial = (uint64_t)(99840 + i),
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
        MTLTextureDescriptor *d = tex_desc(&t[i], 0); d.usage |= MTLTextureUsageRenderTarget;
        mt[i] = [g_dev newTextureWithDescriptor:d];
        CHECK(mt[i] != nil, "selective persist target allocates");
        if (!mt[i]) return;
        res_add(mt[i]); mtl_tex_init(&t[i]); serial_put(t[i].serial, mt[i]);
    }
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    uint64_t t0, l0, t1, l1; mtl_lc_stats(&t0, &l0);
    for (int i = 0; i < N; i++) {
        p_set_rt rt = {.n = 1, .color = {&t[i]}};
        R.rt = rt; R.has_rt = 1; R.clear_c[0] = 1;
        R.cc[0] = MTLClearColorMake((i + 1) / 16.0, (N - i) / 16.0, 0.5, 1.0);
        lc_push();
    }
    CHECK(g_nlc == N, "all 10 cleared targets stay queued beyond legacy 8-slot cap");
    for (int i = N - 1; i >= 0; i--) {
        p_set_rt rt = {.n = 1, .color = {&t[i]}};
        R.rt = rt; R.has_rt = 1;
        CHECK(rp_begin() != nil, "target pass opens adopting its queued clear");
        rp_end();
    }
    mtl_lc_stats(&t1, &l1);
    CHECK(g_nlc == 0 && t1 - t0 == N && l1 - l0 == 0, "all 10 queued clears are adopted across unrelated passes with 0 landed");
    id<MTLBuffer> out = [g_dev newBufferWithLength:N * 2048 options:MTLResourceStorageModeShared]; res_add(out);
    for (int i = 0; i < N; i++)
        enc_b_copy_texture_buffer(blit(), mt[i], 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, (NSUInteger)i * 2048, 256, 2048);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "selective persist submission completes cleanly");
    int exact = 1;
    for (int i = 0; i < N; i++) {
        uint8_t wr = (uint8_t)lrintf(((i + 1) / 16.0f) * 255.f), wg = (uint8_t)lrintf(((N - i) / 16.0f) * 255.f), wb = (uint8_t)lrintf(0.5f * 255.f);
        const uint8_t *px = (const uint8_t *)out.contents + i * 2048;
        exact &= abs(px[0] - wr) <= 1 && abs(px[1] - wg) <= 1 && abs(px[2] - wb) <= 1 && px[3] == 255;
        mtl_tex_release(&t[i]);
    }
    CHECK(exact, "all 10 adopted targets hold their exact clear colours");
}

static void selective_midpass_sample(void) {
    tex_t a = {.magic = MAGIC('T','E','X',0), .serial = 99860, .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
    tex_t b = a, c = a; b.serial = 99861; c.serial = 99862;
    MTLTextureDescriptor *d = tex_desc(&a, 0); d.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> ma = [g_dev newTextureWithDescriptor:d], mb = [g_dev newTextureWithDescriptor:d], mc = [g_dev newTextureWithDescriptor:d];
    CHECK(ma && mb && mc, "midpass sample targets allocate"); if (!ma || !mb || !mc) return;
    res_add(ma); res_add(mb); res_add(mc);
    mtl_tex_init(&a); mtl_tex_init(&b); mtl_tex_init(&c);
    serial_put(a.serial, ma); serial_put(b.serial, mb); serial_put(c.serial, mc);
    const int tid_a = 710;
    mtl_reg_tex(tid_a, &a, NULL);
    NvProg *pr = [NvProg new]; pr->sh[1] = [NvShader new]; pr->sh[1]->stage = 1;
    pr->sh[1]->rf.nb = 1; pr->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .dtt = MTLTextureType2D};
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.rt = (p_set_rt){.n = 1, .color = {&a}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1); lc_push();
    R.rt = (p_set_rt){.n = 1, .color = {&b}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1); lc_push();
    R.rt = (p_set_rt){.n = 1, .color = {&c}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    CHECK(rp_begin() != nil && g_enc != nil, "target C pass opens while A and B stay queued");
    CHECK(g_nlc == 2, "A and B remain waiting while C is open");
    uint64_t t0, l0, t1, l1, t2, l2; mtl_lc_stats(&t0, &l0);
    S.tex[1][0] = tid_a;
    lc_resolve_prog(pr);
    mtl_lc_stats(&t1, &l1);
    CHECK(g_enc == nil && l1 - l0 == 1 && g_nlc == 1, "midpass draw sampling A closes C, lands only A, and keeps B queued");
    R.rt = (p_set_rt){.n = 1, .color = {&b}}; R.has_rt = 1;
    CHECK(rp_begin() != nil, "B opens after A landed"); rp_end();
    mtl_lc_stats(&t2, &l2);
    CHECK(g_nlc == 0 && t2 - t1 == 1 && l2 == l1, "unrelated target B is still adopted with no extra clear pass");
    id<MTLBuffer> out = [g_dev newBufferWithLength:3 * 2048 options:MTLResourceStorageModeShared]; res_add(out);
    enc_b_copy_texture_buffer(blit(), ma, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, 0, 256, 2048);
    enc_b_copy_texture_buffer(blit(), mb, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, 2048, 256, 2048);
    enc_b_copy_texture_buffer(blit(), mc, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, 4096, 256, 2048);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "midpass sample submission completes cleanly");
    const uint8_t wa[4] = {0, 255, 0, 255}, wb[4] = {0, 0, 255, 255}, wc[4] = {255, 0, 0, 255};
    CHECK(!memcmp((const uint8_t *)out.contents, wa, 4) && !memcmp((const uint8_t *)out.contents + 2048, wb, 4) && !memcmp((const uint8_t *)out.contents + 4096, wc, 4),
          "A, B and C all hold their exact clear colours");
    mtl_tex_release(&a); mtl_tex_release(&b); mtl_tex_release(&c);
}

static void selective_dispatch_and_copy(void) {
    tex_t a = {.magic = MAGIC('T','E','X',0), .serial = 99870, .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
    tex_t b = a, c = a, src = a; b.serial = 99871; c.serial = 99872; src.serial = 99873;
    MTLTextureDescriptor *d = tex_desc(&a, 0); d.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> ma = [g_dev newTextureWithDescriptor:d], mb = [g_dev newTextureWithDescriptor:d], mc = [g_dev newTextureWithDescriptor:d], ms = [g_dev newTextureWithDescriptor:d];
    CHECK(ma && mb && mc && ms, "dispatch/copy targets allocate"); if (!ma || !mb || !mc || !ms) return;
    res_add(ma); res_add(mb); res_add(mc); res_add(ms);
    mtl_tex_init(&a); mtl_tex_init(&b); mtl_tex_init(&c); mtl_tex_init(&src);
    serial_put(a.serial, ma); serial_put(b.serial, mb); serial_put(c.serial, mc); serial_put(src.serial, ms);
    const int tid_a = 711;
    mtl_reg_tex(tid_a, &a, NULL);
    NvShader *cs = [NvShader new]; cs->stage = 5; cs->rf.nb = 1; cs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .dtt = MTLTextureType2D};
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    // Initialize src to yellow via a real clear pass.
    R.rt = (p_set_rt){.n = 1, .color = {&src}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 1, 0, 1);
    rp_begin(); rp_end();
    // Queue A (red), B (green), C (blue).
    R.rt = (p_set_rt){.n = 1, .color = {&a}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1); lc_push();
    R.rt = (p_set_rt){.n = 1, .color = {&b}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1); lc_push();
    R.rt = (p_set_rt){.n = 1, .color = {&c}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1); lc_push();
    uint64_t t0, l0, t1, l1, t2, l2, t3, l3; mtl_lc_stats(&t0, &l0);
    S.tex[5][0] = tid_a;
    lc_resolve_stage(cs, 5);
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 - l0 == 1 && g_nlc == 2, "compute stage reading A lands only A and leaves B and C waiting");
    // Full-surface T2T copy src -> B discards B's waiting clear without landing it.
    p_copy_t2t cp_full = {.src = &src, .dst = &b, .sr = {0, 0, 0, 8, 8, 1}, .dr = {0, 0, 0, 8, 8, 1}};
    copy_t2t_enc(&cp_full);
    mtl_lc_stats(&t2, &l2);
    CHECK(l2 == l1 && g_nlc == 1, "full-surface T2T copy overwrites B without landing B's waiting clear, keeping C queued");
    // Partial T2T copy src -> C (4x4 top-left) lands C's waiting clear first so the rest stays blue.
    p_copy_t2t cp_part = {.src = &src, .dst = &c, .sr = {0, 0, 0, 4, 4, 1}, .dr = {0, 0, 0, 4, 4, 1}};
    copy_t2t_enc(&cp_part);
    mtl_lc_stats(&t3, &l3);
    CHECK(l3 - l2 == 1 && g_nlc == 0, "partial T2T copy lands C's waiting clear before copying into its subrect");
    id<MTLBuffer> out = [g_dev newBufferWithLength:2 * 2048 options:MTLResourceStorageModeShared]; res_add(out);
    enc_b_copy_texture_buffer(blit(), mb, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, 0, 256, 2048);
    enc_b_copy_texture_buffer(blit(), mc, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, 2048, 256, 2048);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "dispatch/copy submission completes cleanly");
    const uint8_t yellow[4] = {255, 255, 0, 255}, blue[4] = {0, 0, 255, 255};
    int ok_b = 1, ok_c = 1;
    for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) {
        ok_b &= !memcmp((const uint8_t *)out.contents + y * 256 + x * 4, yellow, 4);
        const uint8_t *want = (x < 4 && y < 4) ? yellow : blue;
        ok_c &= !memcmp((const uint8_t *)out.contents + 2048 + y * 256 + x * 4, want, 4);
    }
    CHECK(ok_b && ok_c, "full copy overwrote B with yellow and partial copy left C blue outside 4x4");
    mtl_tex_release(&a); mtl_tex_release(&b); mtl_tex_release(&c); mtl_tex_release(&src);
}

static void selective_partial_overlap_order(void) {
    tex_t arr = {.magic = MAGIC('T','E','X',0), .serial = 99875,
        .d = {.target = NVN_TEXTURE_TARGET_2D_ARRAY, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 4, .levels = 1, .samples = 1}};
    MTLTextureDescriptor *d = tex_desc(&arr, 0); d.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
    CHECK(mt != nil, "overlap array target allocates"); if (!mt) return;
    res_add(mt); mtl_tex_init(&arr); serial_put(arr.serial, mt);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    p_set_rt rt_all = {.n = 1, .color = {&arr}}, rt_one = rt_all;
    rt_one.has_cview[0] = 1; rt_one.cview[0] = (view_t){.set_layers = 1, .min_layer = 0, .nlayers = 1};
    uint64_t t0, l0, t1, l1, t2, l2; mtl_lc_stats(&t0, &l0);
    R.rt = rt_all; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1); lc_push();
    R.rt = rt_one; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1); lc_push();
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 - l0 == 1 && g_nlc == 1, "pushing single-layer clear lands older 4-layer clear first in order");
    R.rt = rt_one; R.has_rt = 1; rp_begin(); rp_end();
    mtl_lc_stats(&t2, &l2);
    CHECK(t2 - t1 == 1 && l2 == l1 && g_nlc == 0, "single-layer pass adopts the newer layer-0 clear");
    id<MTLBuffer> out = [g_dev newBufferWithLength:4 * 2048 options:MTLResourceStorageModeShared]; res_add(out);
    for (int sl = 0; sl < 4; sl++)
        enc_b_copy_texture_buffer(blit(), mt, sl, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, (NSUInteger)sl * 2048, 256, 2048);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "overlap order submission completes cleanly");
    const uint8_t red[4] = {255, 0, 0, 255}, blue[4] = {0, 0, 255, 255};
    CHECK(!memcmp((const uint8_t *)out.contents, red, 4) && !memcmp((const uint8_t *)out.contents + 2048, blue, 4) &&
          !memcmp((const uint8_t *)out.contents + 4096, blue, 4) && !memcmp((const uint8_t *)out.contents + 6144, blue, 4),
          "layer 0 is red and layers 1..3 remain blue");
    mtl_tex_release(&arr);
}

static void pass_split_tail_lookahead(void) {
    tex_t a = {.magic = MAGIC('T','E','X',0), .serial = 99880}, b = {.magic = MAGIC('T','E','X',0), .serial = 99881};
    p_set_rt rt_a = {.n = 1, .color = {&a}}, rt_b = {.n = 1, .color = {&b}};
    memset(&R, 0, sizeof R); R.rt = rt_a; R.has_rt = 1; g_ret_n = 0;
    nops = 0;
    for (int i = 0; i < 5; i++) *(p_draw *)op(OP_DRAW, sizeof(p_draw)) = (p_draw){.prim = 4, .count = 3, .instances = 1};
    *(p_set_rt *)op(OP_SET_RT, sizeof rt_b) = rt_b;
    op(OP_END, 0);
    g_exec_next = ops;
    CHECK(pass_split_enough_left(16) == 0, "pass_split_enough_left skips split when only 5 draws remain before RT change");
    nops = 0;
    for (int i = 0; i < 20; i++) *(p_draw *)op(OP_DRAW, sizeof(p_draw)) = (p_draw){.prim = 4, .count = 3, .instances = 1};
    *(p_set_rt *)op(OP_SET_RT, sizeof rt_b) = rt_b;
    op(OP_END, 0);
    g_exec_next = ops;
    CHECK(pass_split_enough_left(16) == 1, "pass_split_enough_left allows split when 20 draws remain");
    nops = 0;
    for (int i = 0; i < 5; i++) *(p_draw *)op(OP_DRAW, sizeof(p_draw)) = (p_draw){.prim = 4, .count = 3, .instances = 1};
    *(p_set_rt *)op(OP_SET_RT, sizeof rt_a) = rt_a;
    for (int i = 0; i < 15; i++) *(p_draw *)op(OP_DRAW, sizeof(p_draw)) = (p_draw){.prim = 4, .count = 3, .instances = 1};
    *(p_set_rt *)op(OP_SET_RT, sizeof rt_b) = rt_b;
    op(OP_END, 0);
    g_exec_next = ops;
    CHECK(pass_split_enough_left(16) == 1, "pass_split_enough_left counts draws across a redundant same-RT SetRenderTargets");
    g_exec_next = NULL;
}

static void selective_cubemap_subresources(void) {
    enum { FACES = 6, MIPS = 5, SIZE = 64 };
    void *mem = mmap(NULL, 0x100000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    void *other_mem = mmap(NULL, 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(mem != MAP_FAILED && other_mem != MAP_FAILED, "cubemap lazy clear pools allocate");
    if (mem == MAP_FAILED || other_mem == MAP_FAILED) return;
    pool_t pool = {.magic = MAGIC('P','O','O','L'), .mem = mem, .size = 0x100000, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    mtl_pool_add(mem, 0x100000); mtl_pool_add(other_mem, 0x10000);
    tex_t cube = {.magic = MAGIC('T','E','X',0), .serial = 99890, .mem = mem, .pool = &pool, .off = 0,
        .d = {.target = NVN_TEXTURE_TARGET_CUBEMAP, .format = NVN_FORMAT_RGBA8, .width = SIZE, .height = SIZE, .depth = 6, .levels = MIPS, .samples = 1}};
    nvn_tex_layout(&cube.d, &cube.L);
    MTLTextureDescriptor *d = tex_desc(&cube, 0); d.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
    CHECK(mt != nil, "cubemap lazy clear target allocates");
    if (!mt) { mtl_pool_del(mem); mtl_pool_del(other_mem); munmap(mem, 0x100000); munmap(other_mem, 0x10000); return; }
    res_add(mt); mtl_tex_init(&cube); serial_put(cube.serial, mt);

    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    uint64_t t0, l0, t1, l1; mtl_lc_stats(&t0, &l0);
    // Clear all 6 faces x 5 mip levels individually (exact DKB environment-probe pattern).
    for (unsigned f = 0; f < FACES; f++) {
        for (unsigned m = 0; m < MIPS; m++) {
            p_set_rt rt = {.n = 1, .color = {&cube}, .has_cview = {1}};
            rt.cview[0] = (view_t){.set_levels = 1, .base_level = m, .nlevels = 1, .set_layers = 1, .min_layer = f, .nlayers = 1};
            R.rt = rt; R.has_rt = 1; R.clear_c[0] = 1;
            R.cc[0] = MTLClearColorMake((f + 1) / 8.0, (m + 1) / 8.0, 0.25, 1.0);
            lc_push();
        }
    }
    mtl_lc_stats(&t1, &l1);
    CHECK(g_nlc == FACES * MIPS && l1 == l0, "all 30 disjoint cubemap face/mip clears stay queued with 0 landed");

    // An SSBO bound in a disjoint memory pool must not flush queued storage-backed clears.
    NvProg *pr_ssbo = [NvProg new]; pr_ssbo->sh[1] = [NvShader new]; pr_ssbo->sh[1]->stage = 1;
    pr_ssbo->sh[1]->rf.nb = 1; pr_ssbo->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0};
    S.ssbo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)other_mem, .size = 0x1000};
    lc_resolve_prog(pr_ssbo);
    mtl_lc_stats(&t1, &l1);
    CHECK(g_nlc == FACES * MIPS && l1 == l0, "disjoint SSBO does not flush queued storage-backed cubemap clears");

    // Open 5 colors-6 passes (one per mip) adopting all 6 faces as load-action clears.
    for (unsigned m = 0; m < MIPS; m++) {
        p_set_rt rt = {.n = FACES};
        for (unsigned f = 0; f < FACES; f++) {
            rt.color[f] = &cube; rt.has_cview[f] = 1;
            rt.cview[f] = (view_t){.set_levels = 1, .base_level = m, .nlevels = 1, .set_layers = 1, .min_layer = f, .nlayers = 1};
        }
        R.rt = rt; R.has_rt = 1;
        lc_take(pr_ssbo);
        CHECK(rp_begin() != nil, "6-face mip pass opens adopting its 6 queued clears");
        rp_end();
    }
    mtl_lc_stats(&t1, &l1);
    CHECK(g_nlc == 0 && t1 - t0 == FACES * MIPS && l1 == l0, "all 30 cubemap clears are adopted across 5 6-face passes with 0 landed");
    id<MTLBuffer> out = [g_dev newBufferWithLength:FACES * MIPS * 256 options:MTLResourceStorageModeShared]; res_add(out);
    for (unsigned f = 0; f < FACES; f++)
        for (unsigned m = 0; m < MIPS; m++)
            enc_b_copy_texture_buffer(blit(), mt, f, m, MTLOriginMake(0, 0, 0), MTLSizeMake(1, 1, 1), out, (NSUInteger)(f * MIPS + m) * 256, 256, 256);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "cubemap subresource clear submission completes cleanly");
    int exact = 1;
    for (unsigned f = 0; f < FACES; f++) for (unsigned m = 0; m < MIPS; m++) {
        const uint8_t *px = (const uint8_t *)out.contents + (f * MIPS + m) * 256;
        uint8_t wr = (uint8_t)lrintf(((f + 1) / 8.0f) * 255.f), wg = (uint8_t)lrintf(((m + 1) / 8.0f) * 255.f), wb = (uint8_t)lrintf(0.25f * 255.f);
        exact &= abs(px[0] - wr) <= 1 && abs(px[1] - wg) <= 1 && abs(px[2] - wb) <= 1 && px[3] == 255;
    }
    CHECK(exact, "all 30 cubemap face/mip subresources hold their exact clear colours");

    // Overlapping layer ranges on the same mip must still land the older clear first, and an overlapping SSBO must land storage-backed clears.
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    mtl_lc_stats(&t0, &l0);
    {
        p_set_rt rt02 = {.n = 1, .color = {&cube}, .has_cview = {1}};
        rt02.cview[0] = (view_t){.set_levels = 1, .base_level = 0, .nlevels = 1, .set_layers = 1, .min_layer = 0, .nlayers = 3};
        R.rt = rt02; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1); lc_push();
        p_set_rt rt1 = {.n = 1, .color = {&cube}, .has_cview = {1}};
        rt1.cview[0] = (view_t){.set_levels = 1, .base_level = 0, .nlevels = 1, .set_layers = 1, .min_layer = 1, .nlayers = 1};
        R.rt = rt1; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1); lc_push();
        mtl_lc_stats(&t1, &l1);
        CHECK(l1 - l0 == 1 && g_nlc == 1, "overlapping layer range on same mip lands older clear in order");
        S.ssbo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)mem, .size = 0x1000};
        lc_resolve_prog(pr_ssbo);
        mtl_lc_stats(&t1, &l1);
        CHECK(l1 - l0 == 2 && g_nlc == 0, "SSBO overlapping texture storage lands queued storage-backed clear");

        // Unified sub_haz_span(SUB_HAZ_BUF_READ) enforces LC -> RTMD -> UBD in one call:
        // landing a storage-backed lazy clear may enqueue a deferred RT mirror in g_rtmd,
        // which must be drained along with any overlapping deferred UBO update.
        rt_mirror_drain();
        uint32_t ub_val[4] = {1, 2, 3, 4};
        if (ubd_on() && ubd_lazy()) {
            enc_close_blit();
            mtl_sub_update(ub_val, (uint64_t)(uintptr_t)mem, sizeof ub_val);
            CHECK(g_nubd >= 1, "deferred UBO update queued before sub_haz_span");
        }
        R.rt = rt1; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1); lc_push();
        CHECK(g_nlc == 1 && g_nrtmd == 0, "storage-backed lazy clear queued before sub_haz_span");
        sub_haz_span((uint64_t)(uintptr_t)mem, 64, SUB_HAZ_BUF_READ);
        CHECK(g_nlc == 0 && g_nrtmd == 0 && g_nubd == 0,
              "sub_haz_span(SUB_HAZ_BUF_READ) resolves LC, resulting RTMD mirror, and UBD in canonical order");
    }
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "overlap and SSBO hazard submission completes cleanly");
    {
        uint8_t *lin = malloc(SIZE * SIZE * 4);
        int ok = 1;
        // Face 1 mip 0 was cleared blue; face 2 mip 0 was cleared red by the 3-face standalone clear;
        // face 3 mip 0 and face 2 mip 1 must retain their first-submission colours in guest storage.
        const uint8_t blue[4] = {0, 0, 255, 255}, red[4] = {255, 0, 0, 255};
        ok &= !nvn_deswizzle(&cube.d, 0, 1, cube.mem, lin, SIZE * 4) && !memcmp(lin, blue, 4);
        ok &= !nvn_deswizzle(&cube.d, 0, 2, cube.mem, lin, SIZE * 4) && !memcmp(lin, red, 4);
        ok &= !nvn_deswizzle(&cube.d, 0, 3, cube.mem, lin, SIZE * 4) && abs(lin[0] - 128) <= 1 && abs(lin[1] - 32) <= 1 && abs(lin[2] - 64) <= 1 && lin[3] == 255;
        ok &= !nvn_deswizzle(&cube.d, 1, 2, cube.mem, lin, (SIZE >> 1) * 4) && abs(lin[0] - 96) <= 1 && abs(lin[1] - 64) <= 1 && abs(lin[2] - 64) <= 1 && lin[3] == 255;
        free(lin);
        CHECK(ok, "standalone 3-face cubemap clear mirrors face 2 to guest storage without disturbing untouched faces or mips");
    }
    mtl_tex_release(&cube);
    mtl_pool_del(mem); mtl_pool_del(other_mem);
    munmap(mem, 0x100000); munmap(other_mem, 0x10000);
}

static void clear_only_barrier_transparency(void) {
    if (!barrier_game()) return;
    tex_t a = {.magic = MAGIC('T','E','X',0), .serial = 99895,
        .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
    tex_t t = a, out = a; t.serial = 99896; out.serial = 99897;
    MTLTextureDescriptor *d = tex_desc(&a, 0); d.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> ma = [g_dev newTextureWithDescriptor:d], mt = [g_dev newTextureWithDescriptor:d], mo = [g_dev newTextureWithDescriptor:d];
    CHECK(ma && mt && mo, "barrier transparency targets allocate");
    if (!ma || !mt || !mo) return;
    res_add(ma); res_add(mt); res_add(mo);
    mtl_tex_init(&a); mtl_tex_init(&t); mtl_tex_init(&out);
    serial_put(a.serial, ma); serial_put(t.serial, mt); serial_put(out.serial, mo);
    const int tid_t = 712;
    mtl_reg_tex(tid_t, &t, NULL);
    NvProg *pr_vs = [NvProg new]; pr_vs->sh[0] = [NvShader new]; pr_vs->sh[0]->stage = 0;
    pr_vs->sh[0]->rf.nb = 1; pr_vs->sh[0]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .dtt = MTLTextureType2D};

    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    p_set_rt rt_a = {.n = 1, .color = {&a}}, rt_t = {.n = 1, .color = {&t}}, rt_o = {.n = 1, .color = {&out}};

    // 1a. Relaxed pass on A, queued lazy clear on T, pending ORDER_PRIMITIVES | INVALIDATE_TEXTURE,
    //     then lc_take for a vertex shader sampling T: lc_land_group must preserve GAME_BARRIER_FULL for Out.
    R.rt = rt_a; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    rp_begin(); rp_end();
    CHECK(g_last_end_relaxed == 1 && g_game_barrier == 0, "prior draw pass ends relaxed with no pending barrier");
    R.rt = rt_t; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1);
    lc_push();
    g_game_barrier |= NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT;
    g_fb_bar++;
    uint64_t full0 = g_bar_full, skip0 = g_bar_skip, mid0 = g_prim_mid, t0, l0, t1, l1;
    int prim_defer = barrier_prim_on();
    int entry_alias_flush = (resource_vis() & MTL4VisibilityOptionResourceAlias) && !(alias_scope() && sw_on(alias_scope()));
    mtl_lc_stats(&t0, &l0);
    R.rt = rt_o; R.has_rt = 1;
    S.tex[0][0] = tid_t;
    lc_take(pr_vs);
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 - l0 == 1 && g_bar_full == full0 && g_bar_skip == skip0 + 1, "lc_land_group lands T relaxed without burning the full barrier");
    CHECK((g_game_barrier & GAME_BARRIER_FULL) == NVN_BARRIER_ORDER_PRIMITIVES_BIT && g_last_end_relaxed == 1, "lc_land_group preserves GAME_BARRIER_FULL for the next draw pass");
    rp_begin();
    if (prim_defer) {
        CHECK(g_bar_full == full0 && g_bar_skip == skip0 + 2 && g_game_barrier == 0 && g_prim_pend == !entry_alias_flush,
              "draw pass after lc_land_group defers ORDER_PRIMITIVES into g_prim_pend and clears g_game_barrier");
        ad_draw(pr_vs);
        CHECK(g_prim_mid == mid0 + (uint64_t)!entry_alias_flush && g_prim_pend == 0,
              "vertex shader draw after lc_land_group flushes the deferred ORDER_PRIMITIVES barrier");
    } else {
        CHECK(g_bar_full == full0 + 1 && g_bar_skip == skip0 + 1 && g_game_barrier == 0 && g_prim_pend == 0,
              "draw pass after lc_land_group takes the full consumer barrier and clears g_game_barrier");
    }
    rp_end();

    // 1b. OP_BARRIER(ORDER_PRIMITIVES | INVALIDATE_TEXTURE) followed by OP_END landing a queued clear
    //     must preserve GAME_BARRIER_FULL for the next command list's draw pass.
    R.rt = rt_t; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0.5, 1);
    lc_push();
    full0 = g_bar_full; skip0 = g_bar_skip; mid0 = g_prim_mid; mtl_lc_stats(&t0, &l0);
    nops = 0;
    *(int32_t *)op(OP_BARRIER, 4) = NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT;
    op(OP_END, 0);
    mtl_exec(ops);
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 - l0 == 1 && g_bar_full == full0 && g_bar_skip == skip0 + 1 && (g_game_barrier & GAME_BARRIER_FULL) == NVN_BARRIER_ORDER_PRIMITIVES_BIT,
          "OP_END lc_land after OP_BARRIER preserves GAME_BARRIER_FULL");
    R.rt = rt_o; R.has_rt = 1;
    rp_begin();
    if (prim_defer) {
        CHECK(g_bar_full == full0 && g_bar_skip == skip0 + 2 && g_game_barrier == 0 && g_prim_pend == !entry_alias_flush,
              "next command list draw pass defers ORDER_PRIMITIVES into g_prim_pend");
        ad_draw(pr_vs);
        CHECK(g_prim_mid == mid0 + (uint64_t)!entry_alias_flush && g_prim_pend == 0,
              "next command list vertex shader draw flushes the deferred ORDER_PRIMITIVES barrier");
    } else {
        CHECK(g_bar_full == full0 + 1 && g_game_barrier == 0 && g_prim_pend == 0,
              "next command list draw pass takes the full consumer barrier");
    }
    rp_end();

    // 1c. When a prior relaxed pass wrote a buffer/storage (g_rp_wrote_buf), lc_land_group preserves both
    //     ORDER_PRIMITIVES and g_rp_wrote_buf so the follow-up draw pass still takes an immediate full entry barrier.
    if (!entry_alias_flush) {
        g_rp_wrote_buf = 1;
        R.rt = rt_t; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0.2, 0.8, 0.2, 1);
        lc_push();
        g_game_barrier |= NVN_BARRIER_ORDER_PRIMITIVES_BIT;
        full0 = g_bar_full; skip0 = g_bar_skip;
        lc_land();
        CHECK(g_bar_full == full0 && g_bar_skip == skip0 + 1 && g_rp_wrote_buf == 1 && (g_game_barrier & GAME_BARRIER_FULL) == NVN_BARRIER_ORDER_PRIMITIVES_BIT,
              "lc_land preserves g_rp_wrote_buf and ORDER_PRIMITIVES across clear-only pass");
        R.rt = rt_o; R.has_rt = 1;
        rp_begin(); rp_end();
        CHECK(g_bar_full == full0 + 1 && g_game_barrier == 0 && g_rp_wrote_buf == 0 && g_prim_pend == 0,
              "draw pass after buffer write + lc_land takes immediate full entry barrier even with DM_NVN_BARRIER_PRIM");
    }

    // 2. rp_flush (rp_begin_ex(1)) with ORDER_INDIRECT_DATA pending must preserve GAME_BARRIER_FULL.
    //    With !g_rp_wrote_buf and DM_NVN_BARRIER_PRIM on, the follow-up draw pass defers ORDER_INDIRECT_DATA into
    //    g_prim_pend (flushed before any indirect draw via ad_draw_ex(pr, 1), not by a plain direct draw); when
    //    g_rp_wrote_buf is set or DM_NVN_BARRIER_PRIM is off, it takes an immediate full entry barrier.
    R.rt = rt_t; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1);
    g_game_barrier = NVN_BARRIER_ORDER_INDIRECT_DATA_BIT;
    full0 = g_bar_full; skip0 = g_bar_skip; mid0 = g_prim_mid;
    rp_flush();
    CHECK(g_bar_full == full0 && g_bar_skip == skip0 + 1 && g_game_barrier == NVN_BARRIER_ORDER_INDIRECT_DATA_BIT, "rp_flush preserves ORDER_INDIRECT_DATA");
    R.rt = rt_o; R.has_rt = 1;
    rp_begin();
    if (prim_defer) {
        CHECK(g_bar_full == full0 && g_bar_skip == skip0 + 2 && g_game_barrier == 0 && g_prim_pend == !entry_alias_flush,
              "draw pass after rp_flush + ORDER_INDIRECT_DATA (!g_rp_wrote_buf) defers into g_prim_pend");
        NvProg *pr_plain = [NvProg new]; pr_plain->sh[0] = [NvShader new]; pr_plain->sh[0]->stage = 0; pr_plain->sh[1] = [NvShader new]; pr_plain->sh[1]->stage = 1;
        ad_draw_ex(pr_plain, 0);
        CHECK(g_prim_mid == mid0 && g_prim_pend == !entry_alias_flush,
              "plain direct draw does not flush deferred ORDER_INDIRECT_DATA");
        ad_draw_ex(pr_plain, 1);
        CHECK(g_prim_mid == mid0 + (uint64_t)!entry_alias_flush && g_prim_pend == 0,
              "indirect draw flushes deferred ORDER_INDIRECT_DATA");
    } else {
        CHECK(g_bar_full == full0 + 1 && g_game_barrier == 0 && g_prim_pend == 0,
              "draw pass after rp_flush takes the full consumer barrier");
    }
    rp_end();
    if (!entry_alias_flush) {
        g_rp_wrote_buf = 1;
        R.rt = rt_t; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0.5, 1, 1);
        g_game_barrier = NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_INDIRECT_DATA_BIT;
        full0 = g_bar_full; skip0 = g_bar_skip;
        rp_flush();
        CHECK(g_bar_full == full0 && g_bar_skip == skip0 + 1 && g_rp_wrote_buf == 1 &&
              (g_game_barrier & GAME_BARRIER_FULL) == (NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_INDIRECT_DATA_BIT),
              "rp_flush preserves g_rp_wrote_buf and combined ORDER_PRIMITIVES|ORDER_INDIRECT_DATA");
        R.rt = rt_o; R.has_rt = 1;
        rp_begin(); rp_end();
        CHECK(g_bar_full == full0 + 1 && g_game_barrier == 0 && g_rp_wrote_buf == 0 && g_prim_pend == 0,
              "draw pass after buffer write + ORDER_INDIRECT_DATA takes immediate full entry barrier");
    }

    // 3. Relaxed clear-only pass with no GAME_BARRIER_FULL adds zero extra full barriers.
    R.rt = rt_t; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0.5, 0.5, 0, 1);
    lc_push();
    full0 = g_bar_full; skip0 = g_bar_skip;
    lc_land();
    R.rt = rt_o; R.has_rt = 1;
    rp_begin(); rp_end();
    CHECK(g_bar_full == full0 && g_bar_skip == skip0 + 2, "clear-only pass without GAME_BARRIER_FULL stays relaxed with no extra full barrier");

    // 4. Clear-only pass after g_last_end_relaxed == 0 (e.g. MetalFX or queue switch) must leave g_last_end_relaxed == 0
    //    so the next draw pass still takes its full consumer barrier.
    g_last_end_relaxed = 0; g_game_barrier = 0;
    R.rt = rt_t; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0.5, 0.5, 1);
    lc_push();
    full0 = g_bar_full; skip0 = g_bar_skip;
    lc_land();
    CHECK(g_bar_full == full0 + 1 && g_bar_skip == skip0 && g_last_end_relaxed == 0, "clear-only pass after unrelaxed work ends full and keeps g_last_end_relaxed == 0");
    R.rt = rt_o; R.has_rt = 1;
    rp_begin(); rp_end();
    CHECK(g_bar_full == full0 + 2 && g_last_end_relaxed == 1, "draw pass after unrelaxed clear-only pass still takes its full consumer barrier");

    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "barrier transparency submission completes cleanly");
    mtl_tex_release(&a); mtl_tex_release(&t); mtl_tex_release(&out);
}

static void lc_resolve_negative_cache_invalidation(void) {
    tex_t a = {.magic = MAGIC('T','E','X',0), .serial = 99940, .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
    tex_t b = a; b.serial = 99941;
    MTLTextureDescriptor *d = tex_desc(&a, 0); d.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> ma = [g_dev newTextureWithDescriptor:d], mb = [g_dev newTextureWithDescriptor:d];
    CHECK(ma && mb, "lc_resolve cache test targets allocate"); if (!ma || !mb) return;
    res_add(ma); res_add(mb);
    mtl_tex_init(&a); mtl_tex_init(&b);
    serial_put(a.serial, ma); serial_put(b.serial, mb);
    const int tid_a = 760, tid_b = 761;
    mtl_reg_tex(tid_a, &a, NULL);
    mtl_reg_tex(tid_b, &b, NULL);
    uint8_t *ub_mem = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(ub_mem != MAP_FAILED, "lc_resolve cache test UBO allocates"); if (ub_mem == MAP_FAILED) return;
    mtl_pool_add(ub_mem, 4096);

    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    // 1. Static NVN_RB_TEX negative cache hit + invalidations (g_args_gen, g_lc_gen, g_reg_gen).
    R.rt = (p_set_rt){.n = 1, .color = {&a}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    lc_push();
    S.tex[1][0] = (uint64_t)tid_b;
    g_args_gen[1]++;
    NvShader *fs_slot = [NvShader new]; fs_slot->stage = 1; fs_slot->rf.nb = 1;
    fs_slot->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0};
    lc_resolve_stage(fs_slot, 1);
    CHECK(g_nlc == 1 && fs_slot->lc_c_gen == g_lc_gen, "static-slot shader populates lc_resolve negative cache when disjoint");
    lc_resolve_stage(fs_slot, 1);
    CHECK(g_nlc == 1, "static-slot shader negative cache hit keeps disjoint clear queued");
    S.tex[1][0] = (uint64_t)tid_a;
    g_args_gen[1]++;
    lc_resolve_stage(fs_slot, 1);
    CHECK(g_nlc == 0, "bumping g_args_gen invalidates lc_resolve negative cache and lands conflicting clear");

    R.rt = (p_set_rt){.n = 1, .color = {&a}}; R.has_rt = 1; R.clear_c[0] = 1;
    lc_push();
    S.tex[1][0] = (uint64_t)tid_b;
    g_args_gen[1]++;
    lc_resolve_stage(fs_slot, 1);
    CHECK(g_nlc == 1 && fs_slot->lc_c_gen == g_lc_gen, "re-populates negative cache for tid_b");
    mtl_reg_tex(tid_b, &a, NULL);
    lc_resolve_stage(fs_slot, 1);
    CHECK(g_nlc == 0, "re-registering texture ID bumps g_reg_gen and invalidates lc_resolve negative cache");
    mtl_reg_tex(tid_b, &b, NULL);

    // 2. NVN_RB_TEXU negative cache hit + invalidations (g_lc_gen and UBO slot change).
    uint32_t h_b = (uint32_t)tid_b, h_a = (uint32_t)tid_a;
    memcpy(ub_mem, &h_b, 4);
    memcpy(ub_mem + 256, &h_a, 4);
    S.ubo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)ub_mem, .size = 256};
    g_args_ugen[1]++; g_ubo_sgen[1][0] = g_args_ugen[1];
    R.rt = (p_set_rt){.n = 1, .color = {&a}}; R.has_rt = 1; R.clear_c[0] = 1;
    lc_push();
    NvShader *fs_texu = [NvShader new]; fs_texu->stage = 1; fs_texu->rf.nb = 1; fs_texu->rf.bindless = 1;
    fs_texu->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 0, .off = 0};
    lc_resolve_stage(fs_texu, 1);
    CHECK(g_nlc == 1 && fs_texu->lc_c_gen == g_lc_gen, "NVN_RB_TEXU shader populates lc_resolve negative cache when disjoint");
    g_args_ugen[1]++; g_ubo_sgen[1][1] = g_args_ugen[1];
    lc_resolve_stage(fs_texu, 1);
    CHECK(g_nlc == 1 && fs_texu->lc_c_ugen == g_args_ugen[1], "unrelated UBO slot change preserves NVN_RB_TEXU lc_resolve negative cache");
    S.ubo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)(ub_mem + 256), .size = 256};
    g_args_ugen[1]++; g_ubo_sgen[1][0] = g_args_ugen[1];
    lc_resolve_stage(fs_texu, 1);
    CHECK(g_nlc == 0, "binding a conflicting NVN_RB_TEXU UBO invalidates lc_resolve negative cache and lands clear");

    S.ubo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)ub_mem, .size = 256};
    g_args_ugen[1]++; g_ubo_sgen[1][0] = g_args_ugen[1];
    R.rt = (p_set_rt){.n = 1, .color = {&a}}; R.has_rt = 1; R.clear_c[0] = 1;
    lc_push();
    lc_resolve_stage(fs_texu, 1);
    CHECK(g_nlc == 1 && fs_texu->lc_c_gen == g_lc_gen, "NVN_RB_TEXU shader caches disjoint state against a");
    R.rt = (p_set_rt){.n = 1, .color = {&b}}; R.has_rt = 1; R.clear_c[0] = 1;
    lc_push();
    lc_resolve_stage(fs_texu, 1);
    CHECK(g_nlc == 1, "pushing conflicting clear for b bumps g_lc_gen, invalidates cache, and lands only b");

    lc_land();
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "lc_resolve negative cache test submission completes cleanly");
    mtl_pool_del(ub_mem); munmap(ub_mem, 4096);
    mtl_tex_release(&a); mtl_tex_release(&b);
}

static void selective_img_ubo_and_pool_take(void) {
    tex_t a = {.magic = MAGIC('T','E','X',0), .serial = 99890, .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
    tex_t b = a, buf_img = a; b.serial = 99891; buf_img.serial = 99892; buf_img.d.target = NVN_TEXTURE_TARGET_BUFFER; buf_img.d.height = 1;
    MTLTextureDescriptor *d = tex_desc(&a, 0); d.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> ma = [g_dev newTextureWithDescriptor:d], mb = [g_dev newTextureWithDescriptor:d];
    CHECK(ma && mb, "img_ubo/pool_take targets allocate"); if (!ma || !mb) return;
    res_add(ma); res_add(mb);
    mtl_tex_init(&a); mtl_tex_init(&b);
    serial_put(a.serial, ma); serial_put(b.serial, mb);
    const int tid_a = 720, tid_buf = 721;
    mtl_reg_tex(tid_a, &a, NULL);
    mtl_reg_tex(tid_buf, &buf_img, NULL);
    uint8_t *ub_mem = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(ub_mem != MAP_FAILED, "ubo backing allocates"); if (ub_mem == MAP_FAILED) return;
    mtl_pool_add(ub_mem, 4096);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    // Queue A and B, then cross a barrier.
    R.rt = (p_set_rt){.n = 1, .color = {&a}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1); lc_push();
    R.rt = (p_set_rt){.n = 1, .color = {&b}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1); lc_push();
    g_fb_bar++;
    // Compute with NVN_RB_IMGU pointing at unrelated buffer image tid_buf + buffer NVN_RB_IMGP must not land A or B.
    uint32_t h_buf = (uint32_t)tid_buf; memcpy(ub_mem, &h_buf, 4);
    S.ubo[5][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)ub_mem, .size = 256};
    NvShader *cs = [NvShader new]; cs->stage = 5; cs->rf.nb = 2;
    cs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMGU, .reg = 0, .off = 0, .dtt = MTLTextureTypeTextureBuffer};
    cs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_IMGP, .reg = 0, .dtt = MTLTextureTypeTextureBuffer};
    uint64_t t0, l0, t1, l1, t2, l2; mtl_lc_stats(&t0, &l0);
    CHECK(!lc_stage_conflicts(cs, 5), "unrelated IMGU + buffer IMGP does not conflict with 2D waiting clears");
    lc_resolve_stage(cs, 5);
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 == l0 && g_nlc == 2, "unrelated IMGU + buffer IMGP leaves A and B waiting");
    // IMGQ pointing at A lands only A and keeps B waiting.
    NvShader *cs_q = [NvShader new]; cs_q->stage = 5; cs_q->rf.nb = 1;
    cs_q->rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMGQ, .off = 0, .dtt = MTLTextureType2D};
    uint32_t h_a = (uint32_t)tid_a; memcpy(S.push[1], &h_a, 4);
    CHECK(lc_stage_conflicts(cs_q, 5), "overlapping IMGQ reports conflict");
    lc_resolve_stage(cs_q, 5);
    mtl_lc_stats(&t2, &l2);
    CHECK(l2 - l1 == 1 && g_nlc == 1, "overlapping IMGQ lands only A and keeps B waiting");
    // Re-queue A before barrier (with a distinct clear value so color clean-clear elision does not skip landing it), then open a pass on B with a bindless tex_pool FS (unknown_tex):
    // B (writable in chmask) is taken as MTLLoadActionClear, while unrelated A lands before the barrier.
    R.rt = (p_set_rt){.n = 1, .color = {&a}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1); lc_push();
    g_fb_bar++;
    NvProg *pr_pool = [NvProg new]; pr_pool->sh[1] = [NvShader new]; pr_pool->sh[1]->stage = 1;
    pr_pool->sh[1]->rf.nb = 1; pr_pool->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXP, .dtt = MTLTextureType2D};
    R.rt = (p_set_rt){.n = 1, .color = {&b}}; R.has_rt = 1; R.clear_c[0] = 0;
    S.chmask.mask = 0xfu;
    uint64_t t3, l3; mtl_lc_stats(&t2, &l2);
    lc_take(pr_pool);
    mtl_lc_stats(&t3, &l3);
    CHECK(R.clear_c[0] == 1 && t3 - t2 == 1 && l3 - l2 == 1 && g_nlc == 0, "lc_take with tex_pool adopts writable target B and lands unrelated A");
    // With color write mask disabled on slot 0, lc_take must NOT adopt B before unknown_tex lands it.
    R.clear_c[0] = 0;
    R.rt = (p_set_rt){.n = 1, .color = {&b}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1); lc_push();
    g_fb_bar++;
    R.rt = (p_set_rt){.n = 1, .color = {&b}}; R.has_rt = 1; R.clear_c[0] = 0;
    S.chmask.mask = 0u;
    uint64_t t4, l4; mtl_lc_stats(&t3, &l3);
    lc_take(pr_pool);
    mtl_lc_stats(&t4, &l4);
    CHECK(R.clear_c[0] == 0 && t4 == t3 && l4 - l3 == 1 && g_nlc == 0, "lc_take with tex_pool lands read-only color attachment B instead of adopting");
    mtl_sub_commit(); mtl_drain();
    mtl_pool_del(ub_mem); munmap(ub_mem, 4096);
    mtl_tex_release(&a); mtl_tex_release(&b);
}

static void storage_buffer_op_hazards(void) {
    void *mem = mmap(NULL, 0x20000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(mem != MAP_FAILED, "storage buffer hazard pool allocates");
    if (mem == MAP_FAILED) return;
    memset(mem, 0x11, 0x20000);
    pool_t pool = {.magic = MAGIC('P','O','O','L'), .mem = mem, .size = 0x20000, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    mtl_pool_add(mem, 0x20000);
    // Linear CPU-visible render target (tex_from_storage == 1) backed by mem[0..4096).
    tex_t lin = {.magic = MAGIC('T','E','X',0), .serial = 99910, .mem = mem, .pool = &pool, .off = 0,
        .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1,
              .flags = NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET, .stride = 256}};
    nvn_tex_layout(&lin.d, &lin.L);
    mtl_tex_init(&lin);
    id<MTLTexture> mt = tex_mtl(&lin);
    CHECK(mt != nil, "linear storage-backed RT allocates");
    if (!mt) { mtl_pool_del(mem); munmap(mem, 0x20000); return; }

    uint64_t base = (uint64_t)(uintptr_t)mem;
    uint64_t copy_dst = base + 0x10000;
    const uint32_t red_px = 0xff0000ffu, green_px = 0xff00ff00u, blue_px = 0xffff0000u;

    // 1. RAW: queued clear to red -> OP_COPY_B2B reading RT storage must land the clear first.
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    p_set_rt rt = {.n = 1, .color = {&lin}}, empty = {0};
    R.rt = rt; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    lc_push(); R.rt = empty;
    CHECK(g_nlc == 1, "storage-backed clear queued before COPY_B2B");
    sub_copy(base, copy_dst, 256, 1);
    CHECK(g_nlc == 0, "sub_copy reading overlapping storage lands queued clear immediately");
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "COPY_B2B hazard submission completes");
    uint32_t got = 0; memcpy(&got, (uint8_t *)mem + 0x10000, 4);
    CHECK(got == red_px, "OP_COPY_B2B reads cleared red pixel from storage");

    // 2. WAW: queued clear to red -> OP_CLEAR_BUF(green) writing RT storage must land the clear first so green survives.
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.rt = rt; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    lc_push(); R.rt = empty;
    mtl_sub_fill(base, 256, green_px);
    CHECK(g_nlc == 0, "mtl_sub_fill writing overlapping storage lands queued clear immediately");
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "CLEAR_BUF hazard submission completes");
    memcpy(&got, mem, 4);
    CHECK(got == green_px, "OP_CLEAR_BUF write is not overwritten by older queued clear");

    // 3. WAW: queued clear to red -> OP_UPDATE_UB(blue) writing RT storage must land the clear first so blue survives.
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.rt = rt; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    lc_push(); R.rt = empty;
    mtl_sub_update(&blue_px, base, 4);
    CHECK(g_nlc == 0, "mtl_sub_update writing overlapping storage lands queued clear immediately");
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "UPDATE_UB hazard submission completes");
    memcpy(&got, mem, 4);
    CHECK(got == blue_px, "OP_UPDATE_UB write is not overwritten by older queued clear");

    mtl_tex_release(&lin);
    mtl_alias_drop_pool(&pool);
    mtl_pool_del(mem);
    munmap(mem, 0x20000);
}

static void pending_clear_before_clear_tex_and_b2t(void) {
    void *mem = mmap(NULL, 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(mem != MAP_FAILED, "b2t source pool allocates");
    if (mem == MAP_FAILED) return;
    mtl_pool_add(mem, 0x10000);
    // Fill source buffer with yellow RGBA8 (255, 255, 0, 255) for OP_COPY_B2T.
    for (int i = 0; i < 64; i++) { ((uint8_t *)mem)[i * 4 + 0] = 255; ((uint8_t *)mem)[i * 4 + 1] = 255; ((uint8_t *)mem)[i * 4 + 2] = 0; ((uint8_t *)mem)[i * 4 + 3] = 255; }

    tex_t t[3]; id<MTLTexture> mt[3];
    for (int i = 0; i < 3; i++) {
        t[i] = (tex_t){.magic = MAGIC('T','E','X',0), .serial = (uint64_t)(99920 + i),
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
        MTLTextureDescriptor *d = tex_desc(&t[i], 0); d.usage |= MTLTextureUsageRenderTarget;
        mt[i] = [g_dev newTextureWithDescriptor:d];
        CHECK(mt[i] != nil, "pending clear ordering target allocates");
        if (!mt[i]) { mtl_pool_del(mem); munmap(mem, 0x10000); return; }
        res_add(mt[i]); mtl_tex_init(&t[i]); serial_put(t[i].serial, mt[i]);
    }
    const size_t snap_off = (sizeof(p_clear_tex) + 7) & ~(size_t)7;

    // 1. OP_SET_RT(t0) -> OP_CLEAR_COLOR(red) -> OP_CLEAR_TEX(t0, partial 4x4 blue) -> rp_flush:
    //    red must land first so 4x4 stays blue and outside stays red.
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    p_set_rt rt0 = {.n = 1, .color = {&t[0]}};
    nops = 0;
    *(p_set_rt *)op(OP_SET_RT, sizeof rt0) = rt0;
    *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){0, 0xf, {1, 0, 0, 1}};
    p_clear_tex *ct = op(OP_CLEAR_TEX, snap_off + sizeof(tex_t));
    tex_t *snap = (void *)((uint8_t *)ct + snap_off); *snap = t[0];
    *ct = (p_clear_tex){.tex = snap, .r = {0, 0, 0, 4, 4, 1}, .mask = 0xf, .c.f = {0, 0, 1, 1}};
    op(OP_END, 0);
    mtl_exec(ops);
    CHECK(!R.clear_c[0], "OP_CLEAR_TEX flushes pending R.clear_c");

    // 2. OP_SET_RT(t1) -> OP_CLEAR_COLOR(red) -> batched OP_CLEAR_TEX(t1=green, t2=blue) -> rp_flush:
    //    t1 must end up green (not overwritten by older red R.clear_c[0]).
    p_set_rt rt1 = {.n = 1, .color = {&t[1]}};
    nops = 0;
    *(p_set_rt *)op(OP_SET_RT, sizeof rt1) = rt1;
    *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){0, 0xf, {1, 0, 0, 1}};
    for (int j = 0; j < 2; j++) {
        p_clear_tex *c = op(OP_CLEAR_TEX, snap_off + sizeof(tex_t));
        tex_t *s = (void *)((uint8_t *)c + snap_off); *s = t[1 + j];
        *c = (p_clear_tex){.tex = s, .r = {0, 0, 0, 8, 8, 1}, .mask = 0xf, .c.f = {0, j == 0 ? 1.f : 0.f, j == 1 ? 1.f : 0.f, 1}};
    }
    op(OP_END, 0);
    mtl_exec(ops);
    CHECK(!R.clear_c[0], "clear_tex_batch flushes pending R.clear_c");

    // 3. OP_SET_RT(t2) -> OP_CLEAR_COLOR(red) -> OP_COPY_B2T(yellow 4x4 into t2):
    //    red must land first so 4x4 stays yellow and outside stays red.
    p_set_rt rt2 = {.n = 1, .color = {&t[2]}};
    nops = 0;
    *(p_set_rt *)op(OP_SET_RT, sizeof rt2) = rt2;
    *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){0, 0xf, {1, 0, 0, 1}};
    *(p_copy_b2t *)op(OP_COPY_B2T, sizeof(p_copy_b2t)) = (p_copy_b2t){.src = (uint64_t)(uintptr_t)mem, .tex = &t[2], .r = {0, 0, 0, 4, 4, 1}};
    op(OP_END, 0);
    mtl_exec(ops);
    CHECK(!R.clear_c[0], "OP_COPY_B2T flushes pending R.clear_c");

    id<MTLBuffer> out = [g_dev newBufferWithLength:3 * 2048 options:MTLResourceStorageModeShared]; res_add(out);
    for (int i = 0; i < 3; i++)
        enc_b_copy_texture_buffer(blit(), mt[i], 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, (NSUInteger)i * 2048, 256, 2048);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "pending clear vs CLEAR_TEX/COPY_B2T submission completes");

    const uint8_t red[4] = {255, 0, 0, 255}, green[4] = {0, 255, 0, 255}, blue[4] = {0, 0, 255, 255}, yellow[4] = {255, 255, 0, 255};
    int ok0 = 1, ok1 = 1, ok2 = 1;
    for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) {
        int in4 = x < 4 && y < 4;
        ok0 &= !memcmp((const uint8_t *)out.contents + y * 256 + x * 4, in4 ? blue : red, 4);
        ok1 &= !memcmp((const uint8_t *)out.contents + 2048 + y * 256 + x * 4, green, 4);
        ok2 &= !memcmp((const uint8_t *)out.contents + 4096 + y * 256 + x * 4, in4 ? yellow : red, 4);
    }
    CHECK(ok0, "partial OP_CLEAR_TEX preserves prior pending R.clear_c outside rect and wins inside rect");
    CHECK(ok1, "batched OP_CLEAR_TEX wins over prior pending R.clear_c");
    CHECK(ok2, "partial OP_COPY_B2T preserves prior pending R.clear_c outside rect and wins inside rect");

    for (int i = 0; i < 3; i++) mtl_tex_release(&t[i]);
    mtl_pool_del(mem);
    munmap(mem, 0x10000);
}

static void rt_dims_defers_materialization(void) {
    static pool_t pl = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_COMPRESSIBLE};
    tex_t mip = {.magic = MAGIC('T','E','X',0), .serial = 99930, .pool = &pl,
        .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 64, .height = 32, .depth = 1, .levels = 2, .samples = 1}};
    tex_t t = {.magic = MAGIC('T','E','X',0), .serial = 99931, .pool = &pl,
        .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 64, .height = 32, .depth = 1, .levels = 1, .samples = 1}};
    nvn_tex_layout(&mip.d, &mip.L);
    nvn_tex_layout(&t.d, &t.L);
    mtl_tex_init(&mip); mtl_tex_init(&t);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.rt = (p_set_rt){.n = 1, .color = {&mip}, .has_cview = {1}, .cview = {{.set_levels = 1, .base_level = 1, .nlevels = 1}}};
    R.has_rt = 1;
    NSUInteger tw = 0, th = 0;
    rt_dims(&tw, &th);
    CHECK(tw == 32 && th == 16, "rt_dims returns selected mip dimensions from NVN metadata");
    CHECK(tex_get(mip.serial) == nil, "rt_dims does not materialize a multi-level target");
    R.rt = (p_set_rt){.n = 1, .color = {&t}};
    R.has_rt = 1;
    rt_dims(&tw, &th);
    CHECK(tw == 64 && th == 32 && tex_get(t.serial) == nil, "rt_dims does not materialize a single-level target before g_zp_open");
    uint64_t zpc0 = g_zp_cleared;
    CHECK(rp_begin() != nil, "first pass materializes target inside g_zp_open");
    rp_end();
    CHECK(g_zp_cleared == zpc0 + 1, "first-use target zeroing folds into opening pass load clear");
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "rt_dims zero-fold submission completes");
    mtl_tex_release(&mip); mtl_tex_release(&t);
    mtl_alias_drop_pool(&pl);
}

static void color_clean_clear_elision(void) {
    tex_t c = {.magic = MAGIC('T','E','X',0), .serial = 99895,
        .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
    tex_t other = c; other.serial = 99896;
    MTLTextureDescriptor *d = tex_desc(&c, 0); d.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> mc = [g_dev newTextureWithDescriptor:d], mo = [g_dev newTextureWithDescriptor:d];
    CHECK(mc != nil && mo != nil, "color clean-clear targets allocate");
    if (!mc || !mo) return;
    res_add(mc); res_add(mo); mtl_tex_init(&c); mtl_tex_init(&other); serial_put(c.serial, mc); serial_put(other.serial, mo);

    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    // 1. First standalone clear to (0, 0, 0, 0) lands and records clean-clear state.
    R.rt = (p_set_rt){.n = 1, .color = {&c}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 0);
    lc_push();
    uint64_t t0, l0, t1, l1, p0 = g_stat_pass; mtl_lc_stats(&t0, &l0);
    lc_land();
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 - l0 == 1 && g_stat_pass == p0 + 1, "first standalone color clear lands");

    // 2. Repeating the exact same clear while an unrelated pass is open elides without closing the open pass.
    R.rt = (p_set_rt){.n = 1, .color = {&other}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1);
    id<MTL4RenderCommandEncoder> open_enc = rp_begin();
    CHECK(open_enc != nil, "unrelated pass opens");
    typeof(R) saved_r = R;
    R.rt = (p_set_rt){.n = 1, .color = {&c}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 0);
    lc_push();
    R = saved_r;
    uint64_t p1 = g_stat_pass; mtl_lc_stats(&t0, &l0);
    lc_land();
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 == l0 && g_stat_pass == p1 && g_enc == open_enc, "repeat identical color clear elides without closing open pass");
    rp_end();

    // 3. Different clear value (1, 0, 0, 1) lands and updates DRAM.
    R.rt = (p_set_rt){.n = 1, .color = {&c}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    lc_push();
    uint64_t p2 = g_stat_pass; mtl_lc_stats(&t0, &l0);
    lc_land();
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 - l0 == 1 && g_stat_pass == p2 + 1, "different color clear value lands");

    // 4. Blit write invalidates clean-clear state so a subsequent clear to (1, 0, 0, 1) lands and restores red.
    id<MTLBuffer> zb = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared]; res_add(zb);
    memset(zb.contents, 0, 256);
    enc_b_copy_buffer_texture(blit(), zb, 0, 32, 256, MTLSizeMake(8, 8, 1), mc, 0, 0, MTLOriginMake(0, 0, 0));
    enc_close_blit();
    R.rt = (p_set_rt){.n = 1, .color = {&c}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    lc_push();
    uint64_t p3 = g_stat_pass; mtl_lc_stats(&t0, &l0);
    lc_land();
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 - l0 == 1 && g_stat_pass == p3 + 1, "blit write invalidates color clean-clear so subsequent clear lands");

    id<MTLBuffer> rb = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared]; res_add(rb);
    enc_b_copy_texture_buffer(blit(), mc, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), rb, 0, 32, 256);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "color clean-clear submission completes");
    const uint8_t *px = rb.contents;
    int all_red = 1; for (int i = 0; i < 64; i++) all_red &= (px[4*i]==255 && px[4*i+1]==0 && px[4*i+2]==0 && px[4*i+3]==255);
    CHECK(all_red, "invalidated color clear restores red pixels in DRAM");
    mtl_tex_release(&c); mtl_tex_release(&other);
}

static void clear_tex_lazy_fold(void) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99895,
        .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
    MTLTextureDescriptor *d = tex_desc(&t, 0); d.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
    CHECK(mt != nil, "clear_tex lazy fold target allocates");
    if (!mt) return;
    res_add(mt); mtl_tex_init(&t); serial_put(t.serial, mt);
    const size_t snap_off = (sizeof(p_clear_tex) + 7) & ~(size_t)7;
    nops = 0;
    p_clear_tex *cl = op(OP_CLEAR_TEX, snap_off + sizeof(tex_t));
    tex_t *snap = (void *)((uint8_t *)cl + snap_off);
    *snap = t;
    *cl = (p_clear_tex){.tex = snap, .r = {0, 0, 0, 8, 8, 1}, .mask = 0xf, .c.f = {0.25f, 0.5f, 0.75f, 1.0f}};
    p_set_rt *rt = op(OP_SET_RT, sizeof(p_set_rt));
    rt->n = 1; rt->color[0] = &t;
    // Partial scissor clear after OP_SET_RT opens the render pass on t and should adopt the waiting OP_CLEAR_TEX clear.
    p_scissor *sc = op(OP_SCISSOR, sizeof(p_scissor));
    *sc = (p_scissor){0, 0, 4, 8};
    p_clear_color *cc = op(OP_CLEAR_COLOR, sizeof(p_clear_color));
    *cc = (p_clear_color){.index = 0, .mask = 0xf, .rgba = {1.0f, 0.0f, 0.0f, 1.0f}};
    op(OP_END, 0);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    uint64_t t0, l0, t1, l1; mtl_lc_stats(&t0, &l0);
    int enc0 = g_cm_enc;
    mtl_exec(ops);
    mtl_lc_stats(&t1, &l1);
    CHECK(t1 - t0 == 1 && l1 - l0 == 0, "whole-level OP_CLEAR_TEX folds into the following render pass");
    CHECK(g_cm_enc == enc0 + 1, "folded OP_CLEAR_TEX + render pass uses 1 encoder");
    id<MTLBuffer> out = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared]; res_add(out);
    enc_b_copy_texture_buffer(blit(), mt, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, 0, 256, 2048);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "clear_tex lazy fold completes cleanly");
    int ok = 1;
    for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) {
        const uint8_t *px = (const uint8_t *)out.contents + y * 256 + x * 4;
        if (x < 4) ok &= px[0] == 255 && px[1] == 0 && px[2] == 0 && px[3] == 255;
        else ok &= abs(px[0] - 64) <= 1 && abs(px[1] - 128) <= 1 && abs(px[2] - 191) <= 1 && px[3] == 255;
    }
    CHECK(ok, "clear_tex lazy fold preserves clear colour outside scissored region and writes inside");
    mtl_tex_release(&t);
}
static void layered_clear_feedback_case(void) {
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct L { float4 p [[position]]; uint l [[render_target_array_index]]; };\n"
        "vertex L vl(uint i [[vertex_id]]) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return {float4(p[i],0,1),0u}; }\n"
        "struct A { texture2d<float, access::read> src [[id(0)]]; };\n"
        "fragment float4 fl(float4 p [[position]], constant A &a [[buffer(0)]]) { return a.src.read(uint2(p.xy)); }\n"
        options:nil error:&err];
    CHECK(lib != nil, "layered clear feedback shaders compile");
    if (!lib) return;

    // 1. Both layers of a 2-layer 2D array start green, receive a lazy red clear across both layers,
    //    then a layered draw writes layer 0 while its fragment shader reads layer 1: layer 0 must read red.
    tex_t arr = {.magic = MAGIC('T','E','X',0), .serial = 99930,
        .d = {.target = NVN_TEXTURE_TARGET_2D_ARRAY, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 2, .levels = 1, .samples = 1}};
    nvn_tex_layout(&arr.d, &arr.L);
    MTLTextureDescriptor *ad = tex_desc(&arr, 0); ad.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:ad];
    CHECK(mt != nil && mt.arrayLength == 2, "2-layer array target allocates");
    if (!mt) return;
    res_add(mt); mtl_tex_init(&arr); serial_put(arr.serial, mt);
    const int tid_l1 = 740;
    view_t v_l1 = {.set_target = 1, .target = NVN_TEXTURE_TARGET_2D, .set_layers = 1, .min_layer = 1, .nlayers = 1};
    mtl_reg_tex(tid_l1, &arr, &v_l1);

    prog_t pg = {.serial = 99931};
    NvProg *pr = [NvProg new]; pr->sh[0] = [NvShader new]; pr->sh[1] = [NvShader new];
    pr->sh[0]->fn = [lib newFunctionWithName:@"vl"]; pr->sh[0]->layer_out = 1;
    pr->sh[1]->fn = [lib newFunctionWithName:@"fl"]; pr->sh[1]->stage = 1; strcpy(pr->sh[1]->key, "1a7e2edc1ea20001");
    pr->sh[1]->ae = [pr->sh[1]->fn newArgumentEncoderWithBufferIndex:0]; pr->sh[1]->arg_len = pr->sh[1]->ae.encodedLength;
    pr->sh[1]->rf.nb = 1; pr->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .aid = 0, .dtt = MTLTextureType2D};
    pr->sh[1]->rf.color_known = 1; pr->sh[1]->rf.color_mask = 1;
    serial_put(pg.serial, pr);

    // Seed both layers green first.
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    p_set_rt rt_all = {.n = 1, .color = {&arr}};
    nops = 0;
    *(p_set_rt *)op(OP_SET_RT, sizeof rt_all) = rt_all;
    *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){.index = 0, .mask = 0xf, .rgba = {0, 1, 0, 1}};
    op(OP_END, 0);
    mtl_exec(ops);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "layered array green seed completes");

    // Queue a lazy red clear over both layers (SET_RT + CLEAR_COLOR + SET_RT), then draw layer 0 reading layer 1.
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    uint64_t t0, l0, t1, l1; mtl_lc_stats(&t0, &l0);
    nops = 0;
    *(p_set_rt *)op(OP_SET_RT, sizeof rt_all) = rt_all;
    *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){.index = 0, .mask = 0xf, .rgba = {1, 0, 0, 1}};
    *(p_set_rt *)op(OP_SET_RT, sizeof rt_all) = rt_all;
    *(p_bind_program *)op(OP_BIND_PROGRAM, sizeof(p_bind_program)) = (p_bind_program){.prog = &pg, .stages = 3};
    p_bind_tex1 *bt = op(OP_BIND_TEX1, sizeof(p_bind_tex1));
    bt->stage = 1; bt->slot = 0; bt->h = (uint64_t)tid_l1;
    *(p_draw *)op(OP_DRAW, sizeof(p_draw)) = (p_draw){.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};
    op(OP_END, 0);
    mtl_exec(ops);
    mtl_lc_stats(&t1, &l1);
    CHECK(l1 > l0, "multi-layer lazy clear resolves before draw instead of absorbing ahead of shader reads");
    id<MTLBuffer> out = [g_dev newBufferWithLength:4096 options:MTLResourceStorageModeShared]; res_add(out);
    for (int s = 0; s < 2; s++)
        enc_b_copy_texture_buffer(blit(), mt, (NSUInteger)s, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, (NSUInteger)s * 2048, 256, 2048);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "layered clear feedback submission completes without GPU error");
    const uint8_t red[4] = {255, 0, 0, 255};
    int bad0 = 0, bad1 = 0;
    for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) {
        bad0 += memcmp((const uint8_t *)out.contents + y * 256 + x * 4, red, 4) != 0;
        bad1 += memcmp((const uint8_t *)out.contents + 2048 + y * 256 + x * 4, red, 4) != 0;
    }
    CHECK(!bad0 && !bad1, "layered lazy clear: layer 0 reads red from layer 1 (not stale green) and layer 1 is red");
    mtl_tex_release(&arr);

    // 2. Single-layer 2D mip-chain downsample still absorbs its target-level clear into R.clear_c[0].
    tex_t mip = {.magic = MAGIC('T','E','X',0), .serial = 99932,
        .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 2, .samples = 1}};
    MTLTextureDescriptor *md = tex_desc(&mip, 0); md.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> mmt = [g_dev newTextureWithDescriptor:md];
    CHECK(mmt != nil, "mip-chain target allocates");
    if (mmt) {
        res_add(mmt); mtl_tex_init(&mip); serial_put(mip.serial, mmt);
        const int tid_m0 = 741;
        view_t v_m0 = {.set_levels = 1, .base_level = 0, .nlevels = 1};
        mtl_reg_tex(tid_m0, &mip, &v_m0);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        p_set_rt rt_m1 = {.n = 1, .color = {&mip}, .has_cview = {1}, .cview = {{.set_levels = 1, .base_level = 1, .nlevels = 1}}};
        R.rt = rt_m1; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1);
        lc_push();
        R.rt = rt_m1; R.has_rt = 1; S.tex[1][0] = tid_m0;
        mtl_lc_stats(&t0, &l0);
        lc_take(pr);
        mtl_lc_stats(&t1, &l1);
        CHECK(R.clear_c[0] == 1 && t1 - t0 == 1 && l1 == l0, "single-layer 2D mip-chain downsample still absorbs target-level clear");
        R.clear_c[0] = 0;
        mtl_sub_commit(); mtl_drain();
        mtl_tex_release(&mip);
    }

    // 3. Storage-backed linear RT with overlapping SSBO falls back to resolve-first in lc_take.
    void *smem = mmap(NULL, 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(smem != MAP_FAILED, "SSBO resolve-first pool allocates");
    if (smem != MAP_FAILED) {
        pool_t spool = {.magic = MAGIC('P','O','O','L'), .mem = smem, .size = 0x10000, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        mtl_pool_add(smem, 0x10000);
        tex_t lin = {.magic = MAGIC('T','E','X',0), .serial = 99933, .mem = smem, .pool = &spool, .off = 0,
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1,
                  .flags = NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET, .stride = 256}};
        nvn_tex_layout(&lin.d, &lin.L);
        mtl_tex_init(&lin);
        id<MTLTexture> lmt = tex_mtl(&lin);
        CHECK(lmt != nil, "SSBO resolve-first linear target allocates");
        if (lmt) {
            NvProg *pr_sb = [NvProg new]; pr_sb->sh[1] = [NvShader new]; pr_sb->sh[1]->stage = 1;
            pr_sb->sh[1]->rf.nb = 1; pr_sb->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0};
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
            p_set_rt rt_lin = {.n = 1, .color = {&lin}};
            R.rt = rt_lin; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 1, 1);
            lc_push();
            R.rt = rt_lin; R.has_rt = 1;
            S.ssbo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)smem, .size = 4096};
            mtl_lc_stats(&t0, &l0);
            lc_take(pr_sb);
            mtl_lc_stats(&t1, &l1);
            CHECK(R.clear_c[0] == 0 && l1 - l0 == 1 && g_nlc == 0, "storage-backed clear with overlapping SSBO lands via resolve-first in lc_take");
            mtl_sub_commit(); mtl_drain();
            mtl_tex_release(&lin);
        }
        mtl_pool_del(smem);
        munmap(smem, 0x10000);
    }
    serial_del(pg.serial);
}
// 4 mip-chain reads (and >FB_SUB_MAX views) must not starve a later binding's pending lazy clear:
// both binding orders (cleared target first vs fifth, and past FB_SUB_MAX) must read the red clear, never stale green.
static void mip_exhaustion_lazy_clear_case(void) {
    NSError *err = nil;
    NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 vm(uint i [[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        "struct A5 { texture2d<float> t0 [[id(0)]]; texture2d<float> t1 [[id(1)]]; texture2d<float> t2 [[id(2)]]; texture2d<float> t3 [[id(3)]]; texture2d<float> t4 [[id(4)]]; };\n"
        "struct Out5 { float4 c0 [[color(0)]]; float4 c1 [[color(1)]]; float4 c2 [[color(2)]]; float4 c3 [[color(3)]]; float4 c4 [[color(4)]]; };\n"
        "fragment Out5 fm_first(float4 p [[position]], constant A5 &a [[buffer(0)]]) {\n"
        "  uint2 xy = uint2(p.xy); Out5 o;\n"
        "  o.c0 = a.t1.read(xy, 0); o.c1 = a.t2.read(xy, 0); o.c2 = a.t3.read(xy, 0); o.c3 = a.t4.read(xy, 0); o.c4 = a.t0.read(xy, 0); return o;\n"
        "}\n"
        "fragment Out5 fm_fifth(float4 p [[position]], constant A5 &a [[buffer(0)]]) {\n"
        "  uint2 xy = uint2(p.xy); Out5 o;\n"
        "  o.c0 = a.t0.read(xy, 0); o.c1 = a.t1.read(xy, 0); o.c2 = a.t2.read(xy, 0); o.c3 = a.t3.read(xy, 0); o.c4 = a.t4.read(xy, 0); return o;\n"
        "}\n"
        "struct A17 {\n"
        "  texture2d<float> t0 [[id(0)]]; texture2d<float> t1 [[id(1)]]; texture2d<float> t2 [[id(2)]]; texture2d<float> t3 [[id(3)]];\n"
        "  texture2d<float> t4 [[id(4)]]; texture2d<float> t5 [[id(5)]]; texture2d<float> t6 [[id(6)]]; texture2d<float> t7 [[id(7)]];\n"
        "  texture2d<float> t8 [[id(8)]]; texture2d<float> t9 [[id(9)]]; texture2d<float> t10 [[id(10)]]; texture2d<float> t11 [[id(11)]];\n"
        "  texture2d<float> t12 [[id(12)]]; texture2d<float> t13 [[id(13)]]; texture2d<float> t14 [[id(14)]]; texture2d<float> t15 [[id(15)]];\n"
        "  texture2d<float> t16 [[id(16)]];\n"
        "};\n"
        "struct Out6 { float4 c0 [[color(0)]]; float4 c1 [[color(1)]]; float4 c2 [[color(2)]]; float4 c3 [[color(3)]]; float4 c5 [[color(5)]]; };\n"
        "fragment Out6 fm_over(float4 p [[position]], constant A17 &a [[buffer(0)]]) {\n"
        "  uint2 xy = uint2(p.xy); Out6 o;\n"
        "  o.c0 = a.t0.read(xy, 0); o.c1 = a.t1.read(xy, 0); o.c2 = a.t2.read(xy, 0); o.c3 = a.t3.read(xy, 0); o.c5 = a.t16.read(xy, 0); return o;\n"
        "}\n";
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&err];
    CHECK(lib != nil, "mip-exhaustion lazy clear shader library compiles");
    if (!lib) return;

    tex_t mips[4], tgt, dst;
    id<MTLTexture> mmt[4] = {nil}, tmt = nil, dmt = nil;
    for (int i = 0; i < 4; i++) {
        mips[i] = (tex_t){.magic = MAGIC('T','E','X',0), .serial = 99940ull + (uint64_t)i,
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 16, .height = 16, .depth = 1, .levels = 2, .samples = 1}};
        MTLTextureDescriptor *md = tex_desc(&mips[i], 0); md.usage |= MTLTextureUsageRenderTarget;
        mmt[i] = [g_dev newTextureWithDescriptor:md];
        CHECK(mmt[i] != nil, "mip-chain texture allocates");
        if (!mmt[i]) return;
        res_add(mmt[i]); mtl_tex_init(&mips[i]); serial_put(mips[i].serial, mmt[i]);
        mtl_reg_tex(750 + i, &mips[i], NULL);
    }
    tgt = (tex_t){.magic = MAGIC('T','E','X',0), .serial = 99944,
        .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
    dst = tgt; dst.serial = 99945;
    MTLTextureDescriptor *td = tex_desc(&tgt, 0); td.usage |= MTLTextureUsageRenderTarget;
    tmt = [g_dev newTextureWithDescriptor:td]; dmt = [g_dev newTextureWithDescriptor:td];
    CHECK(tmt != nil && dmt != nil, "cleared target and readback output allocate");
    if (!tmt || !dmt) return;
    res_add(tmt); res_add(dmt); mtl_tex_init(&tgt); mtl_tex_init(&dst);
    serial_put(tgt.serial, tmt); serial_put(dst.serial, dmt);
    const int tid_tgt = 754;
    mtl_reg_tex(tid_tgt, &tgt, NULL);

    // Register FB_SUB_MAX distinct mip views (4 mip textures x 4 distinct swizzles) to force FB_SUB_MAX overflow.
    _Static_assert(FB_SUB_MAX == 16, "update fm_over / A17 if FB_SUB_MAX changes");
    const uint8_t swz_r[4] = {NVN_TEXTURE_SWIZZLE_R, NVN_TEXTURE_SWIZZLE_G, NVN_TEXTURE_SWIZZLE_B, NVN_TEXTURE_SWIZZLE_A};
    for (int i = 0; i < FB_SUB_MAX; i++) {
        view_t sv = {.set_swizzle = 1, .swz = {swz_r[i >> 2], NVN_TEXTURE_SWIZZLE_G, NVN_TEXTURE_SWIZZLE_B, NVN_TEXTURE_SWIZZLE_A}};
        mtl_reg_tex(760 + i, &mips[i & 3], &sv);
    }

    p_set_rt rt_tgt = {.n = 1, .color = {&tgt}};
    p_set_rt rt5 = {.n = 5, .color = {&mips[0], &mips[1], &mips[2], &mips[3], &tgt}};
    for (int i = 0; i < 4; i++) { rt5.has_cview[i] = 1; rt5.cview[i] = (view_t){.set_levels = 1, .base_level = 1, .nlevels = 1}; }
    id<MTLBuffer> out = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared]; res_add(out);
    const uint8_t red[4] = {255, 0, 0, 255};

    for (int order = 0; order < 2; order++) {
        prog_t pg = {.serial = 99946ull + (uint64_t)order};
        NvProg *pr = [NvProg new]; pr->sh[0] = [NvShader new]; pr->sh[1] = [NvShader new];
        pr->sh[0]->fn = [lib newFunctionWithName:@"vm"];
        pr->sh[1]->fn = [lib newFunctionWithName:order == 0 ? @"fm_first" : @"fm_fifth"];
        pr->sh[1]->stage = 1; snprintf(pr->sh[1]->key, sizeof pr->sh[1]->key, "1a7e2edc1ea2001%d", order);
        pr->sh[1]->ae = [pr->sh[1]->fn newArgumentEncoderWithBufferIndex:0]; pr->sh[1]->arg_len = pr->sh[1]->ae.encodedLength;
        pr->sh[1]->rf.nb = 5;
        pr->sh[1]->rf.color_known = 1; pr->sh[1]->rf.color_mask = 0x1fu;
        for (int i = 0; i < 5; i++)
            pr->sh[1]->rf.b[i] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = (uint16_t)i, .aid = (uint16_t)i, .dtt = MTLTextureType2D};
        serial_put(pg.serial, pr);

        // Seed tgt green (previous frame contents).
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        nops = 0;
        *(p_set_rt *)op(OP_SET_RT, sizeof rt_tgt) = rt_tgt;
        *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){.index = 0, .mask = 0xf, .rgba = {0, 1, 0, 1}};
        op(OP_END, 0);
        mtl_exec(ops);
        CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "mip exhaustion seed completes");

        // Queue lazy red clear on tgt, switch to 4 mip-chain attachments + tgt, and draw.
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        nops = 0;
        *(p_set_rt *)op(OP_SET_RT, sizeof rt_tgt) = rt_tgt;
        *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){.index = 0, .mask = 0xf, .rgba = {1, 0, 0, 1}};
        *(p_set_rt *)op(OP_SET_RT, sizeof rt5) = rt5;
        *(p_bind_program *)op(OP_BIND_PROGRAM, sizeof(p_bind_program)) = (p_bind_program){.prog = &pg, .stages = 3};
        for (int i = 0; i < 5; i++) {
            p_bind_tex1 *bt = op(OP_BIND_TEX1, sizeof(p_bind_tex1));
            bt->stage = 1; bt->slot = i;
            bt->h = (uint64_t)(order == 0 ? (i == 0 ? tid_tgt : 750 + i - 1) : (i == 4 ? tid_tgt : 750 + i));
        }
        *(p_draw *)op(OP_DRAW, sizeof(p_draw)) = (p_draw){.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};
        op(OP_END, 0);
        mtl_exec(ops);
        enc_b_copy_texture_buffer(blit(), tmt, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, 0, 256, 2048);
        CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "mip exhaustion draw submission completes");
        int bad = 0;
        for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++)
            bad += memcmp((const uint8_t *)out.contents + y * 256 + x * 4, red, 4) != 0;
        CHECK(!bad, order == 0 ? "cleared target first after 4 mip-chain views reads 64 red pixels"
                               : "cleared target fifth after 4 mip-chain views reads 64 red pixels (not stale green)");
        serial_del(pg.serial);
    }

    // Overflow past FB_SUB_MAX: 16 distinct mip-chain views + 17th binding reading the lazy-cleared target into dst (color 5).
    {
        p_set_rt rt6 = rt5; rt6.n = 6; rt6.color[5] = &dst;
        prog_t pg = {.serial = 99948};
        NvProg *pr = [NvProg new]; pr->sh[0] = [NvShader new]; pr->sh[1] = [NvShader new];
        pr->sh[0]->fn = [lib newFunctionWithName:@"vm"];
        pr->sh[1]->fn = [lib newFunctionWithName:@"fm_over"];
        pr->sh[1]->stage = 1; strcpy(pr->sh[1]->key, "1a7e2edc1ea20019");
        pr->sh[1]->ae = [pr->sh[1]->fn newArgumentEncoderWithBufferIndex:0]; pr->sh[1]->arg_len = pr->sh[1]->ae.encodedLength;
        pr->sh[1]->rf.nb = FB_SUB_MAX + 1;
        pr->sh[1]->rf.color_known = 1; pr->sh[1]->rf.color_mask = 0x2fu;   // writes c0..c3 and c5 (reads c4)
        for (int i = 0; i <= FB_SUB_MAX; i++)
            pr->sh[1]->rf.b[i] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = (uint16_t)i, .aid = (uint16_t)i, .dtt = MTLTextureType2D};
        serial_put(pg.serial, pr);

        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        nops = 0;
        *(p_set_rt *)op(OP_SET_RT, sizeof rt_tgt) = rt_tgt;
        *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){.index = 0, .mask = 0xf, .rgba = {0, 1, 0, 1}};
        op(OP_END, 0);
        mtl_exec(ops);
        CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "FB_SUB_MAX overflow seed completes");

        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        nops = 0;
        *(p_set_rt *)op(OP_SET_RT, sizeof rt_tgt) = rt_tgt;
        *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){.index = 0, .mask = 0xf, .rgba = {1, 0, 0, 1}};
        *(p_set_rt *)op(OP_SET_RT, sizeof rt6) = rt6;
        *(p_bind_program *)op(OP_BIND_PROGRAM, sizeof(p_bind_program)) = (p_bind_program){.prog = &pg, .stages = 3};
        for (int i = 0; i < FB_SUB_MAX; i++) {
            p_bind_tex1 *bt = op(OP_BIND_TEX1, sizeof(p_bind_tex1));
            bt->stage = 1; bt->slot = i; bt->h = 760ull + (uint64_t)i;
        }
        p_bind_tex1 *bt = op(OP_BIND_TEX1, sizeof(p_bind_tex1));
        bt->stage = 1; bt->slot = FB_SUB_MAX; bt->h = (uint64_t)tid_tgt;
        *(p_draw *)op(OP_DRAW, sizeof(p_draw)) = (p_draw){.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};
        op(OP_END, 0);
        mtl_exec(ops);
        enc_b_copy_texture_buffer(blit(), dmt, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, 0, 256, 2048);
        CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "FB_SUB_MAX overflow draw submission completes");
        int bad = 0;
        for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++)
            bad += memcmp((const uint8_t *)out.contents + y * 256 + x * 4, red, 4) != 0;
        CHECK(!bad, "binding past FB_SUB_MAX still flushes pending lazy clear and reads 64 red pixels");
        serial_del(pg.serial);
    }

    for (int i = 0; i < 4; i++) mtl_tex_release(&mips[i]);
    mtl_tex_release(&tgt); mtl_tex_release(&dst);
}
// Re-entrant lazy-clear landing via attach -> tex_cpu_content -> gpu_read_wait -> lc_land_storage_backed:
// 1. Inner lc_land_storage_backed must defer lc_compact() while the outer lc_land_tex loop is active so later
//    matching entries in g_lc[] are not shifted past gi and skipped.
// 2. g_lc_landing must stay nested (> 0) across the inner lc_land_group and return to 0 afterward.
// 3. Running this nested chain on a 512 KB thread stack must not overflow (issue #4822).
static void *reentrant_gpu_read_wait_lazy_clear_run(void *arg) {
    (void)arg;
    @autoreleasepool {
        void *smem = mmap(NULL, 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        CHECK(smem != MAP_FAILED, "re-entrant lazy clear pool allocates");
        if (smem == MAP_FAILED) return NULL;
        pool_t spool = {.magic = MAGIC('P','O','O','L'), .mem = smem, .size = 0x10000,
                        .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        mtl_pool_add(smem, 0x10000);
        tex_t a0 = {.magic = MAGIC('T','E','X',0), .serial = 99940, .mem = (uint8_t *)smem + 0x0000, .pool = &spool, .off = 0x0000,
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
        tex_t a1 = {.magic = MAGIC('T','E','X',0), .serial = 99941, .mem = (uint8_t *)smem + 0x2000, .pool = &spool, .off = 0x2000,
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
        tex_t sb = {.magic = MAGIC('T','E','X',0), .serial = 99942, .mem = (uint8_t *)smem + 0x8000, .pool = &spool, .off = 0x8000,
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1,
                  .flags = NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET, .stride = 256}};
        tex_t probe = {.magic = MAGIC('T','E','X',0), .serial = 99943, .mem = (uint8_t *)smem + 0x0000, .pool = &spool, .off = 0x0000,
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 64, .height = 64, .depth = 1, .levels = 1, .samples = 1}};
        nvn_tex_layout(&a0.d, &a0.L); nvn_tex_layout(&a1.d, &a1.L);
        nvn_tex_layout(&sb.d, &sb.L); nvn_tex_layout(&probe.d, &probe.L);
        mtl_tex_init(&a0); mtl_tex_init(&a1); mtl_tex_init(&sb);

        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        R.rt = (p_set_rt){.n = 1, .color = {&a0}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
        lc_push();
        R.rt = (p_set_rt){.n = 1, .color = {&a1}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1);
        lc_push();
        R.rt = (p_set_rt){.n = 1, .color = {&sb}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1);
        lc_push();
        CHECK(g_nlc == 3, "re-entrant test queues a0, a1 and storage-backed sb");

        // Trigger tex_cpu_content -> mtl_gpu_write_wait_tex -> gpu_read_wait(WS_UPALLOC) -> lc_land_storage_backed when landing a0.
        pend_add((uint64_t)(uintptr_t)a0.mem, a0.L.size, 0);
        uint64_t t0, l0, t1, l1; mtl_lc_stats(&t0, &l0);
        lc_land_tex(&probe);
        mtl_lc_stats(&t1, &l1);
        CHECK(g_nlc == 0 && g_lc_landing == 0 && g_lc_iter == 0 && g_lc_need_compact == 0,
              "re-entrant gpu_read_wait -> lc_land_storage_backed lands a0, sb and a1 without skipping a1");
        CHECK(l1 - l0 == 3, "all three clears landed across nested gpu_read_wait");

        id<MTLTexture> ma0 = tex_get(a0.serial), ma1 = tex_get(a1.serial), msb = tex_get(sb.serial);
        CHECK(ma0 != nil && ma1 != nil && msb != nil, "re-entrant test textures materialized");
        if (ma0 && ma1 && msb) {
            id<MTLBuffer> out = [g_dev newBufferWithLength:3 * 2048 options:MTLResourceStorageModeShared]; res_add(out);
            id<MTLTexture> mts[3] = {ma0, ma1, msb};
            for (int i = 0; i < 3; i++)
                enc_b_copy_texture_buffer(blit(), mts[i], 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, (NSUInteger)i * 2048, 256, 2048);
            CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "re-entrant lazy clear submission completes cleanly");
            const uint8_t want[3][4] = {{255, 0, 0, 255}, {0, 255, 0, 255}, {0, 0, 255, 255}};
            CHECK(!memcmp((const uint8_t *)out.contents + 0 * 2048, want[0], 4) &&
                  !memcmp((const uint8_t *)out.contents + 1 * 2048, want[1], 4) &&
                  !memcmp((const uint8_t *)out.contents + 2 * 2048, want[2], 4),
                  "re-entrant lazy clears wrote exact red, green and blue pixels");
        } else {
            mtl_sub_commit();
        }
        mtl_drain();
        mtl_tex_release(&a0); mtl_tex_release(&a1); mtl_tex_release(&sb);
        mtl_pool_del(smem);
        munmap(smem, 0x10000);
    }
    return NULL;
}
static void reentrant_gpu_read_wait_lazy_clear_case(void) {
    pthread_attr_t a; pthread_attr_init(&a); pthread_attr_setstacksize(&a, 512u << 10);
    pthread_t th;
    int rc = pthread_create(&th, &a, reentrant_gpu_read_wait_lazy_clear_run, NULL);
    pthread_attr_destroy(&a);
    CHECK(rc == 0, "512 KB stack thread starts for re-entrant lazy clear test");
    if (rc == 0) pthread_join(th, NULL);
}

int main(void) { @autoreleasepool {
    mtl_init();
    id<MTLCommandQueue> queue = [g_dev newCommandQueue];
    // kind 0: a colour clear drawn as a triangle; 1: a zero colour clear copied into the rectangle; 2: a depth clear drawn as a triangle
    struct { int kind, side; p_scissor scissor; float whole, part; uint64_t taken, landed; const char *label; } cases[] = {
        {0, 8, {2, 1, 3, 2}, 1.f, .5f, 1, 0, "waiting whole colour clear, then a scissored colour clear drawn as a triangle: the triangle's pass takes it as its load action"},
        {1, 8, {2, 1, 3, 2}, 1.f, 0.f, 0, 1, "waiting whole colour clear, then a scissored zero clear copied into its rectangle: it lands before the copy"},
        {2, 8, {2, 1, 3, 2}, .75f, .25f, 1, 0, "waiting whole depth clear, then a scissored depth clear drawn as a triangle: the triangle's pass takes it as its load action"},
        {1, 1536, {2, 1, 1532, 1533}, 1.f, 0.f, 0, 1, "a scissored zero clear taller than one copy changes only its rectangle"},
    };
    for (unsigned i = 0; i < sizeof cases / sizeof *cases; i++) {
        int depth = cases[i].kind == 2, side = cases[i].side;
        p_scissor sc = cases[i].scissor;
        tex_t t = {.magic = MAGIC('T','E','X',0), .serial = 99801 + i};
        t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = depth ? NVN_FORMAT_DEPTH32F : NVN_FORMAT_RGBA8, .width = side, .height = side, .depth = 1, .levels = 1, .samples = 1};
        MTLTextureDescriptor *d = tex_desc(&t, 0); d.usage |= MTLTextureUsageRenderTarget;
        id<MTLTexture> base = [g_dev newTextureWithDescriptor:d];
        CHECK(base != nil, "target allocates"); if (!base) continue;
        MTLRenderPassDescriptor *init = [MTLRenderPassDescriptor renderPassDescriptor];   // old content, distinct from both clears
        if (depth) { init.depthAttachment.texture = base; init.depthAttachment.loadAction = MTLLoadActionClear; init.depthAttachment.storeAction = MTLStoreActionStore; init.depthAttachment.clearDepth = .5; }
        else { init.colorAttachments[0].texture = base; init.colorAttachments[0].loadAction = MTLLoadActionClear; init.colorAttachments[0].storeAction = MTLStoreActionStore; init.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 1, 1); }
        id<MTLCommandBuffer> cb = [queue commandBuffer]; [[cb renderCommandEncoderWithDescriptor:init] endEncoding]; [cb commit]; [cb waitUntilCompleted];
        res_add(base); mtl_tex_init(&t); serial_put(t.serial, base);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        uint64_t taken0, landed0; mtl_lc_stats(&taken0, &landed0);
        p_set_rt rt = {0}; if (depth) rt.depth = &t; else { rt.n = 1; rt.color[0] = &t; }
        nops = 0;
        *(p_set_rt *)op(OP_SET_RT, sizeof rt) = rt;
        float w = cases[i].whole, p = cases[i].part;
        if (depth) *(p_clear_ds *)op(OP_CLEAR_DS, sizeof(p_clear_ds)) = (p_clear_ds){.depth = w, .depth_mask = 1};
        else *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){0, 0xf, {w, 0, 0, 1}};
        *(p_set_rt *)op(OP_SET_RT, sizeof rt) = rt;   // the same targets again with no draw: the whole clear waits (lc_push)
        *(p_scissor *)op(OP_SCISSOR, sizeof sc) = sc;
        if (depth) *(p_clear_ds *)op(OP_CLEAR_DS, sizeof(p_clear_ds)) = (p_clear_ds){.depth = p, .depth_mask = 1};
        else *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){0, 0xf, {p, p, p, p}};
        op(OP_END, 0);
        mtl_exec(ops);
        uint64_t taken1, landed1; mtl_lc_stats(&taken1, &landed1);
        mtl_sub_commit(); mtl_drain();
        CHECK(!mtl_last_commit_error(), "replay completes without GPU error");
        size_t row = (size_t)side * 4, image = row * side;
        id<MTLBuffer> out = [g_dev newBufferWithLength:image options:MTLResourceStorageModeShared];
        CHECK(out != nil, "readback buffer allocates"); if (!out) { mtl_tex_release(&t); continue; }
        cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
        [b copyFromTexture:base sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(side, side, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:row destinationBytesPerImage:image];
        [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
        int valid = 1;
        for (int y = 0; y < side; y++) for (int x = 0; x < side; x++) {
            int inside = x >= sc.x && x < sc.x + sc.w && y >= sc.y && y < sc.y + sc.h;
            float v = inside ? p : w;
            const uint8_t *px = (const uint8_t *)out.contents + y * row + x * 4;
            if (depth) { float got; memcpy(&got, px, 4); valid &= got == v; }
            else { uint8_t r = (uint8_t)lrintf(v * 255), a = inside ? r : 255, g = inside ? r : 0;
                valid &= abs(px[0] - r) <= 1 && abs(px[1] - g) <= 1 && abs(px[2] - g) <= 1 && abs(px[3] - a) <= 1; }
        }
        CHECK(valid, cases[i].label);
        CHECK(taken1 - taken0 == cases[i].taken && landed1 - landed0 == cases[i].landed, "waiting clears taken / landed as expected");
        printf("case %u: %s %s (taken %llu, landed %llu)\n", i, cases[i].label, valid ? "PASS" : "FAIL", (unsigned long long)(taken1 - taken0), (unsigned long long)(landed1 - landed0));
        mtl_tex_release(&t);
    }
    CHECK(zero_buf(1).length == (4u << 20), "the large rectangle keeps the zero buffer at 4 MiB");
    adjacent_texture_clears();
    // Bindless/pool shader adopts a waiting clear for its own writable target via lc_take even after a barrier,
    // while landing an unrelated target's waiting clear once a barrier intervenes.
    {
        tex_t t = {.magic = MAGIC('T','E','X',0), .serial = 99830,
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
        tex_t other = t; other.serial = 99832;
        MTLTextureDescriptor *d = tex_desc(&t, 0); d.usage |= MTLTextureUsageRenderTarget;
        id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d], mo = [g_dev newTextureWithDescriptor:d];
        CHECK(mt != nil && mo != nil, "bindless lazy clear target allocates");
        if (mt && mo) {
            res_add(mt); res_add(mo); mtl_tex_init(&t); mtl_tex_init(&other); serial_put(t.serial, mt); serial_put(other.serial, mo);
            NvProg *pr = [NvProg new]; pr->sh[1] = [NvShader new]; pr->sh[1]->stage = 1; pr->sh[1]->rf.bindless = 1; pr->sh[1]->rf.pool = 1;
            for (int with_bar = 0; with_bar < 2; with_bar++) {
                state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
                p_set_rt rt = {.n = 1, .color = {&t}}, rt_view = rt, rt_other = {.n = 1, .color = {&other}}, empty = {0};
                rt_view.has_cview[0] = 1; rt_view.cview[0] = (view_t){.set_format = 1, .format = NVN_FORMAT_RGBA8, .set_levels = 1, .base_level = 0, .nlevels = 1};
                R.rt = rt; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1);
                lc_push(); R.rt = empty;
                if (with_bar) g_fb_bar++;
                R.rt = rt_view; R.has_rt = 1;
                uint64_t t0, l0, t1, l1; mtl_lc_stats(&t0, &l0);
                lc_take(pr);
                mtl_lc_stats(&t1, &l1);
                CHECK((t1 - t0) == 1 && (l1 - l0) == 0,
                      with_bar ? "bindless draw adopts writable target clear even after barrier" : "bindless draw adopts barrier-free waiting clear");
                R.clear_c[0] = 0;
                R.rt = rt; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(with_bar ? 0.5 : 0.0, 1, 0, 1);
                lc_push(); R.rt = empty;
                if (with_bar) g_fb_bar++;
                R.rt = rt_other; R.has_rt = 1;
                mtl_lc_stats(&t0, &l0);
                lc_take(pr);
                mtl_lc_stats(&t1, &l1);
                CHECK((t1 - t0) == 0 && (l1 - l0) == (uint64_t)with_bar,
                      with_bar ? "bindless draw lands unrelated waiting clear after barrier" : "bindless draw keeps unrelated barrier-free waiting clear");
                mtl_sub_commit(); mtl_drain();
            }
            mtl_tex_release(&t); mtl_tex_release(&other);
        }
    }
    // A waiting clear covering multiple layers must not be adopted by a single-layer view of layer 0.
    {
        tex_t arr = {.magic = MAGIC('T','E','X',0), .serial = 99831,
            .d = {.target = NVN_TEXTURE_TARGET_2D_ARRAY, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 4, .levels = 1, .samples = 1}};
        MTLTextureDescriptor *d = tex_desc(&arr, 0); d.usage |= MTLTextureUsageRenderTarget;
        id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d]; CHECK(mt != nil, "array lazy clear target allocates");
        if (mt) {
            res_add(mt); mtl_tex_init(&arr); serial_put(arr.serial, mt);
            NvProg *pr = [NvProg new]; pr->sh[1] = [NvShader new]; pr->sh[1]->stage = 1;
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
            p_set_rt rt_all = {.n = 1, .color = {&arr}}, rt_one = rt_all, empty = {0};
            rt_one.has_cview[0] = 1; rt_one.cview[0] = (view_t){.set_layers = 1, .min_layer = 0, .nlayers = 1};
            R.rt = rt_all; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1);
            lc_push(); R.rt = empty;
            R.rt = rt_one; R.has_rt = 1;
            uint64_t t0, l0, t1, l1; mtl_lc_stats(&t0, &l0);
            uint64_t p0 = g_stat_pass, bwl0 = g_bw_load;
            lc_take(pr);
            mtl_lc_stats(&t1, &l1);
            CHECK((t1 - t0) == 0 && (l1 - l0) == 1, "multi-layer waiting clear lands instead of being adopted by single-layer view");
            CHECK(g_stat_pass == p0 && g_bw_load == bwl0, "multi-layer standalone clear does not open an extra empty Load+Store pass");
            mtl_sub_commit(); mtl_drain();
            mtl_tex_release(&arr);
        }
    }
    selective_persist_many_targets();
    selective_midpass_sample();
    selective_dispatch_and_copy();
    selective_partial_overlap_order();
    selective_cubemap_subresources();
    selective_img_ubo_and_pool_take();
    pass_split_tail_lookahead();
    clear_only_barrier_transparency();
    lc_resolve_negative_cache_invalidation();
    storage_buffer_op_hazards();
    pending_clear_before_clear_tex_and_b2t();
    rt_dims_defers_materialization();
    color_clean_clear_elision();
    clear_tex_lazy_fold();
    layered_clear_feedback_case();
    mip_exhaustion_lazy_clear_case();
    reentrant_gpu_read_wait_lazy_clear_case();

    // Interleaved same-dimension color + depth clears batch in lc_land(), and mtl_exec_keep_lc(1) preserves
    // queued clears across OP_END so the next command buffer in a coalesced submission can adopt them.
    {
        tex_t c[2], d[2]; id<MTLTexture> mc[2], md[2];
        int ok_alloc = 1;
        for (int i = 0; i < 2; i++) {
            c[i] = (tex_t){.magic = MAGIC('T','E','X',0), .serial = (uint64_t)(99920 + i),
                .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
            d[i] = (tex_t){.magic = MAGIC('T','E','X',0), .serial = (uint64_t)(99922 + i),
                .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_DEPTH24_STENCIL8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
            MTLTextureDescriptor *dc = tex_desc(&c[i], 0), *dd = tex_desc(&d[i], 0);
            dc.usage |= MTLTextureUsageRenderTarget; dd.usage |= MTLTextureUsageRenderTarget;
            mc[i] = [g_dev newTextureWithDescriptor:dc]; md[i] = [g_dev newTextureWithDescriptor:dd];
            if (!mc[i] || !md[i]) { ok_alloc = 0; break; }
            res_add(mc[i]); res_add(md[i]); mtl_tex_init(&c[i]); mtl_tex_init(&d[i]);
            serial_put(c[i].serial, mc[i]); serial_put(d[i].serial, md[i]);
        }
        CHECK(ok_alloc, "batched color+depth targets allocate");
        if (ok_alloc) {
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
            for (int i = 0; i < 2; i++) {
                R.rt = (p_set_rt){.n = 1, .color = {&c[i]}}; R.has_rt = 1; R.clear_c[0] = 1;
                R.cc[0] = MTLClearColorMake(i == 0 ? 1 : 0, i == 1 ? 1 : 0, 0, 1);
                lc_push();
                R.rt = (p_set_rt){.n = 0, .depth = &d[i]}; R.has_rt = 1; R.clear_d = 1; R.cd = i == 0 ? 0.25 : 0.75; R.clear_s = 1; R.cs = (uint32_t)(i + 1);
                lc_push();
            }
            int enc0 = g_cm_enc;
            lc_land();
            CHECK(g_cm_enc == enc0 + 2, "interleaved 2 color + 2 depth clears batch into 2 render encoders");
            id<MTLBuffer> out = [g_dev newBufferWithLength:2 * 2048 options:MTLResourceStorageModeShared]; res_add(out);
            for (int i = 0; i < 2; i++)
                enc_b_copy_texture_buffer(blit(), mc[i], 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), out, (NSUInteger)i * 2048, 256, 2048);
            CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "batched color+depth clears complete cleanly");
            const uint8_t w0[4] = {255, 0, 0, 255}, w1[4] = {0, 255, 0, 255};
            CHECK(!memcmp((const uint8_t *)out.contents, w0, 4) && !memcmp((const uint8_t *)out.contents + 2048, w1, 4),
                  "batched color+depth clears wrote exact colours");

            // mtl_exec_keep_lc(1) preserves clears across OP_END so the next command buffer adopts them.
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
            nops = 0;
            *(p_set_rt *)op(OP_SET_RT, sizeof(p_set_rt)) = (p_set_rt){.n = 1, .color = {&c[0]}};
            *(p_clear_color *)op(OP_CLEAR_COLOR, sizeof(p_clear_color)) = (p_clear_color){.index = 0, .mask = 0xf, .rgba = {0, 0, 1, 1}};
            *(p_set_rt *)op(OP_SET_RT, sizeof(p_set_rt)) = (p_set_rt){.n = 1, .color = {&c[1]}};
            op(OP_END, 0);
            uint64_t t0, l0, t1, l1; mtl_lc_stats(&t0, &l0);
            mtl_exec_keep_lc(1);
            mtl_exec(ops);
            CHECK(g_nlc == 1, "mtl_exec_keep_lc(1) retains lazy clear across OP_END");
            mtl_exec_keep_lc(0);
            R.rt = (p_set_rt){.n = 1, .color = {&c[0]}}; R.has_rt = 1;
            CHECK(rp_begin() != nil, "next pass adopts retained clear");
            rp_end();
            mtl_lc_stats(&t1, &l1);
            CHECK(g_nlc == 0 && t1 - t0 == 1 && l1 == l0, "retained clear is adopted with zero clear-only passes");

            // Before-barrier same-dimension clears batch in lc_land_before_bar() and are landed ahead of
            // pass opening when lc_take() sees an upcoming bindless draw in the same pass (avoiding a mid-pass split).
            tex_t tgt = {.magic = MAGIC('T','E','X',0), .serial = 99924,
                .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1}};
            MTLTextureDescriptor *dtgt = tex_desc(&tgt, 0); dtgt.usage |= MTLTextureUsageRenderTarget;
            id<MTLTexture> mtgt = [g_dev newTextureWithDescriptor:dtgt];
            CHECK(mtgt != nil, "prescan target allocates");
            if (mtgt) {
                res_add(mtgt); mtl_tex_init(&tgt); serial_put(tgt.serial, mtgt);
                R.rt = (p_set_rt){.n = 1, .color = {&c[0]}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1); lc_push();
                R.rt = (p_set_rt){.n = 1, .color = {&c[1]}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1); lc_push();
                g_fb_bar++;   // mark both clears as before-barrier
                NvProg *pr_clean = [NvProg new]; pr_clean->sh[0] = [NvShader new]; pr_clean->sh[0]->stage = 0; pr_clean->sh[1] = [NvShader new]; pr_clean->sh[1]->stage = 1;
                NvProg *pr_pool = [NvProg new]; pr_pool->sh[0] = [NvShader new]; pr_pool->sh[0]->stage = 0; pr_pool->sh[1] = [NvShader new]; pr_pool->sh[1]->stage = 1; pr_pool->sh[1]->rf.pool = 1;
                prog_t gp_pool = {.magic = MAGIC('P','R','G',0), .serial = 99925, .nstage = 2};
                serial_put(gp_pool.serial, pr_pool);
                nops = 0;
                *(p_bind_program *)op(OP_BIND_PROGRAM, sizeof(p_bind_program)) = (p_bind_program){.prog = &gp_pool, .stages = 0x3};
                *(p_draw *)op(OP_DRAW, sizeof(p_draw)) = (p_draw){.prim = 4, .count = 3, .instances = 1};
                op(OP_END, 0);
                g_exec_next = ops; g_ret_n = 0;
                R.rt = (p_set_rt){.n = 1, .color = {&tgt}}; R.has_rt = 1;
                mtl_lc_stats(&t0, &l0);
                lc_take(pr_clean);
                g_exec_next = NULL;
                mtl_lc_stats(&t1, &l1);
                CHECK(g_nlc == 0 && l1 - l0 == 1,
                      "lc_take prescan batches two before-barrier clears into 1 pass ahead of upcoming bindless draw");
                mtl_tex_release(&tgt);
            }
            mtl_sub_commit(); mtl_drain();
            for (int i = 0; i < 2; i++) { mtl_tex_release(&c[i]); mtl_tex_release(&d[i]); }
        }
    }

    printf("lazy clear order: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
