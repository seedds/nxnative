// Passthrough geometry drawn as mesh draws through mtl_exec, and those draws gathered into runs (nvn_geometry.inc geo_mesh_take).
// Six draws of the test lean kernel (test_dmsh_geometry.py --fixture): each with its own uniform (its depth) and its own storage
// counter, a scissor between the fourth and the fifth. Each triangle covers one pixel column of a 128x4 depth target; the kernel
// keeps it when bit 0 of vertex t's x is set. The depth of every column and every draw's counter must be the same whether the draws
// are dispatched one by one (DM_NVN_GEO_MESH_RUN=0) or in runs, and in runs the scissor must cut only the draws after it.
// Then again with samples-passed counting on (a counter reset before the draws, a report after them; Donkey Kong Bananza draws its depth prepass so): the draws still join runs,
// and the report holds every sample the draws passed (the draws cover separate columns, so the count is the same in any order).
// Then with a fragment shader that reads a uniform buffer and discards when its x is set, bound for draw 2 alone: draws with the same fragment bindings share a run, a change
// of them draws the waiting run first (geo_mesh_ft_change), so draw 2's columns stay clear and the others keep their depth. Draw 3 goes directly before the scissor.
// Finally, inline updates aliasing the geometry stage's storage counter (updates=1) or an indexed mesh draw's index buffer (updates=2) must precede the draw rather than landing at pass end.
// A depth-only mesh pipeline also draws a restart-enabled list whose indices contain no markers.
#define main geometry_fixture_main
#include "t_geometry.m"
#undef main
enum { MR_W = 128, MR_H = 4, MR_TRIS = 64, MR_DRAWS = 6 };
static const unsigned mr_first[MR_DRAWS] = {0, 5, 60, 37, 41, 61}, mr_count[MR_DRAWS] = {5, 32, 1, 4, 17, 3}, mr_scissored = 4;   // first triangle, triangles; draws from 4 on after the scissor
static int mr_bit(unsigned v) { return v % 5 != 2; }
static int mr_discard(unsigned k) { return k == 2; }   // the fragment case: draws whose fragment uniform discards   // the kernel keeps triangle t of a draw when vertex (first + t)'s bit is set
static NvProg *mr_nolib;   // the test pair's kernel after another vertex shader, which has no mesh library
enum { MR_DEPTH_RESTART = 3, MR_SB_FLIP = 4 };
static int dbnd_sent;
static void dbnd_take(float lo, float hi) { (void)lo; (void)hi; dbnd_sent++; }
// frag: 0 depth_only, 1 UBO fragment shader (NVN_RB_CBUF), 2 push-constant fragment shader (NVN_RB_PUSH)
// bounds: 0 none, 1 on a GPU taken as having the depth bounds test, 2 on one without; updates: 0 none, 1 stage-2 SSBO counter, 2 indexed draw index buffer, 3 depth-only restart, 4 non-fitting SSBO size (flips sb_live)
static int run_case(NSString *directory, int pass, int counting, int frag, int bounds, int updates) {
    NSError *error = nil;
    id<MTLLibrary> vl = [g_dev newLibraryWithURL:[NSURL fileURLWithPath:[directory stringByAppendingPathComponent:@"vertex.metallib"]] error:&error];
    id<MTLLibrary> ll = [g_dev newLibraryWithURL:[NSURL fileURLWithPath:[directory stringByAppendingPathComponent:@"lean.metallib"]] error:&error];
    if (!vl || !ll) { fprintf(stderr, "fixture missing: %s\n", error.description.UTF8String); return 1; }
    static NvProg *pr, *pk, *pp, *pd; static prog_t cp, ck, cpush, cd;
    if (!pr) {
        g_msl_dir = directory; g_shcache = [NSMutableDictionary dictionary];
        pr = [NvProg new];
        NvShader *vs = shader(vl, @"main0", 0, NULL, 0); strcpy(vs->key, "7e57000000000a00_b");
        vs->rf.nb = 1; vs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0}; vs->ae = [vs->fn newArgumentEncoderWithBufferIndex:0]; vs->arg_len = vs->ae.encodedLength;
        vs->has_pull = 1; vs->rf.nv = 1; vs->rf.v[0].ct = NVN_CT_FLOAT; vs->rf.v[0].nvn = vs->rf.v[0].loc = 0;
        NvShader *fs = shader(vl, @"depth_only", 1, NULL, 0);
        NvShader *gs = shader(ll, @"main0", 2, NULL, 0); strcpy(gs->key, "7e57000000000b00_b"); gs->geo_vertices = 3; gs->geo_invocations = 1; gs->geo_output = 3; gs->geo_stride = 134; gs->geo_index_stride = 6;
        NvShader *lean = shader(ll, @"main0", 2, NULL, 0); strcpy(lean->key, "7e57000000000b00_bl3"); lean->geo_vertices = 3; lean->geo_invocations = 1;
        lean->fn = fn_load(ll, @"main0", &error);
        // slots by member order (the block is a plain struct: the translator numbers its ids 0, 1, 2, 3 ...; the test kernel's 1, 2, 4, 5 are only names)
        lean->rf.nb = 4; lean->rf.b[0] = (nvn_rbind){.kind = NVN_RB_GEOMETRY, .reg = 0, .aid = 0}; lean->rf.b[1] = (nvn_rbind){.kind = NVN_RB_GEOMETRY, .reg = 1, .aid = 1};
        lean->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 2, .rw = 1, .sbx = 1};
        lean->rf.b[3] = (nvn_rbind){.kind = NVN_RB_SBLEN, .reg = DMSH_SBLEN_BANK, .aid = 3};
        lean->rf.sblen = 1; lean->rf.sblen_fits = 1;
        lean->ae = [lean->fn newArgumentEncoderWithBufferIndex:0]; lean->arg_len = lean->ae.encodedLength;
        lean->geo_slot = malloc(GEO_CAPTURE_WORDS * sizeof *lean->geo_slot); for (int k = 0; k < GEO_CAPTURE_WORDS; k++) lean->geo_slot[k] = -1;
        lean->geo_slot[36] = 0; lean->geo_words = 1;   // reads.json: [36]
        g_shcache[@"7e57000000000b00_bl3"] = lean;
        pr->sh[0] = vs; pr->sh[1] = fs; pr->sh[2] = gs;
        static NSMutableArray *keep; keep = [NSMutableArray arrayWithObjects:pr, vs, fs, gs, lean, nil];
        cp.serial = 8950; serial_put(cp.serial, pr);
        pk = [NvProg new];   // the same pair with a fragment shader that reads a uniform buffer
        NvShader *fk = shader(vl, @"depth_keep", 1, NULL, 0); strcpy(fk->key, "7e57000000000c00_b");
        fk->rf.nb = 1; fk->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0}; fk->ae = [fk->fn newArgumentEncoderWithBufferIndex:0]; fk->arg_len = fk->ae.encodedLength;
        pk->sh[0] = vs; pk->sh[1] = fk; pk->sh[2] = gs; [keep addObjectsFromArray:@[pk, fk]];
        NvShader *v2 = shader(vl, @"main0", 0, NULL, 0); strcpy(v2->key, "7e57000000000d00_b");
        v2->rf.nb = 1; v2->rf.b[0] = vs->rf.b[0]; v2->ae = vs->ae; v2->arg_len = vs->arg_len; v2->has_pull = 1; v2->rf.nv = 1; v2->rf.v[0] = vs->rf.v[0];
        mr_nolib = [NvProg new]; mr_nolib->sh[0] = v2; mr_nolib->sh[1] = fs; mr_nolib->sh[2] = gs; [keep addObjectsFromArray:@[mr_nolib, v2]];
        ck.serial = 8951; serial_put(ck.serial, pk);
        pp = [NvProg new];   // the same pair with a fragment shader reading NVN2 push constants
        NvShader *fp = shader(vl, @"depth_keep", 1, NULL, 0); strcpy(fp->key, "7e57000000000e00_b");
        fp->rf.nb = 1; fp->rf.b[0] = (nvn_rbind){.kind = NVN_RB_PUSH, .aid = 0}; fp->ae = [fp->fn newArgumentEncoderWithBufferIndex:0]; fp->arg_len = fp->ae.encodedLength;
        pp->sh[0] = vs; pp->sh[1] = fp; pp->sh[2] = gs; [keep addObjectsFromArray:@[pp, fp]];
        cpush.serial = 8953; serial_put(cpush.serial, pp);
        pd = [NvProg new]; pd->sh[0] = vs; pd->sh[2] = gs;
        cd.serial = 8952; serial_put(cd.serial, pd); [keep addObject:pd];
    }
    tex_t depth = {.magic = MAGIC('T','E','X',0), .serial = 8960 + (uint64_t)pass};
    depth.d.width = MR_W; depth.d.height = MR_H; depth.d.depth = depth.d.samples = depth.d.levels = 1; depth.d.target = NVN_TEXTURE_TARGET_2D; depth.d.format = NVN_FORMAT_DEPTH32F;
    uint8_t *mem; if (posix_memalign((void **)&mem, getpagesize(), 131072)) abort(); memset(mem, 0, 131072); mtl_pool_add(mem, 131072);
    float *vtx = (float *)(mem + 65536);   // triangle G covers pixel column 2G at every row: (x0, -1) (x0, 3) (x0 + 2w, -1), w a column
    for (unsigned g = 0; g < MR_TRIS; g++) {
        float w = 2.0f / MR_W, x0 = -1 + 2 * g * w;
        const float xy[3][2] = {{x0, -1}, {x0, 3}, {x0 + 2 * w, -1}};
        for (unsigned c = 0; c < 3; c++) { unsigned v = 3 * g + c; float *p = vtx + 4 * v; p[0] = xy[c][0]; p[1] = xy[c][1]; p[2] = 0; p[3] = 1;
            uint32_t bits; memcpy(&bits, &p[0], 4); bits = (bits & ~1u) | (uint32_t)mr_bit(v); memcpy(&p[0], &bits, 4); }
    }
    float *uni = (float *)(mem + 98304); uint32_t *ctr = (uint32_t *)(mem + 102400);
    for (unsigned k = 0; k < MR_DRAWS; k++) uni[64 * k + 2] = 0.1f * (k + 1);   // each draw's own depth, 256 bytes apart
    size_t used = 0;
    #define EMIT(OP,X) do {size_t z=(8+sizeof(X)+7)&~7ull;op_hdr h={OP,(uint32_t)z};memcpy(mem+used,&h,8);memcpy(mem+used+8,&(X),sizeof(X));used+=z;}while(0)
    p_set_rt rt = {.n = 0}; rt.depth = &depth; EMIT(OP_SET_RT, rt);
    p_viewports vp = {.n = 1}; vp.v[0][2] = MR_W; vp.v[0][3] = MR_H; EMIT(OP_VIEWPORTS, vp);
    p_scissor all = {0, 0, MR_W, MR_H}; EMIT(OP_SCISSOR, all);
    p_clear_ds cl = {.depth = 1, .depth_mask = 1}; EMIT(OP_CLEAR_DS, cl);
    int depth_restart = updates == MR_DEPTH_RESTART;
    p_bind_program bp = {depth_restart ? &cd : frag == 2 ? &cpush : frag ? &ck : &cp, 7}; EMIT(OP_BIND_PROGRAM, bp);
    if (depth_restart) { p_prim_restart rst = {1, UINT32_MAX}; EMIT(OP_PRIM_RESTART, rst); }
    if (bounds) { p_depth_bounds db = {1, 0.5f, 1}; EMIT(OP_DEPTH_BOUNDS, db); }
    // The attribute stays 4-byte aligned even when the stream base is not.
    unsigned offset = depth_restart ? 2 : 0;
    p_bind_vattr va = {.n = 1}; va_st attribute = {.fmt = NVN_FORMAT_RGBA32F, .offset = offset}; memcpy(va.st, &attribute, 4); EMIT(OP_BIND_VATTR, va);
    p_bind_vstream stream = {.n = 1}; stream.st[0].stride = 16; EMIT(OP_BIND_VSTREAM, stream);
    p_bind_vbuf vb = {.n = 1}; vb.r[0] = (NVNbufferRange){(uint64_t)vtx - offset, MR_TRIS * 3 * 16 + offset}; EMIT(OP_BIND_VBUF, vb);
    uint64_t *rep = (uint64_t *)(mem + 106496); rep[0] = UINT64_MAX;   // the samples-passed report (counter, time)
    float *fu = (float *)(mem + 110592); fu[64] = 1;   // the fragment uniforms: keep (x 0), discard (x 1)
    uint32_t *idx = (uint32_t *)(mem + 114688);   // zero-initialized; updates == 2 fills each draw's indices inline right before its indexed draw
    if (depth_restart) for (unsigned v = 0; v < 3 * MR_TRIS; v++) idx[v] = v;
    if (counting) { uint64_t t = NVN_COUNTER_TYPE_SAMPLES_PASSED; EMIT(OP_RESET_COUNTER, t); }
    for (unsigned k = 0; k < MR_DRAWS; k++) {
        if (k == mr_scissored) { p_scissor cut = {0, 0, 120, MR_H}; EMIT(OP_SCISSOR, cut); }   // ends the run: columns 120 on keep the earlier draws, not the later ones
        if (updates == 1) {   // An inline update aliases the geometry stage's storage counter. It must precede that kernel's atomic add.
            struct { uint64_t dst, n; uint32_t value, pad; } u = {(uint64_t)(ctr + 4 * k), 4, 100, 0};
            EMIT(OP_UPDATE_UB, u);
        } else if (updates == 2) {   // An inline update fills the draw's index buffer right before the indexed mesh draw.
            uint32_t nidx = 3 * mr_count[k];
            uint64_t bytes = (uint64_t)nidx * 4, dst = (uint64_t)(idx + 3 * mr_first[k]);
            size_t z = (8 + 16 + (size_t)bytes + 7) & ~7ull;
            op_hdr h = {OP_UPDATE_UB, (uint32_t)z};
            memcpy(mem + used, &h, 8); memcpy(mem + used + 8, &dst, 8); memcpy(mem + used + 16, &bytes, 8);
            uint32_t *dst_ix = (uint32_t *)(mem + used + 24);
            for (uint32_t j = 0; j < nidx; j++) dst_ix[j] = 3 * mr_first[k] + j;
            used += z;
        }
        p_bind_buf u = {.stage = 0, .index = 0, .addr = (uint64_t)(uni + 64 * k), .size = 16}; EMIT(OP_BIND_UBO, u);
        p_bind_buf c = {.stage = 2, .index = 0, .addr = (uint64_t)(ctr + 4 * k), .size = updates == MR_SB_FLIP ? 131072 : 16}; EMIT(OP_BIND_SSBO, c);
        if (frag == 1 && (!k || mr_discard(k) != mr_discard(k - 1))) { p_bind_buf f = {.stage = 1, .index = 0, .addr = (uint64_t)(fu + 64 * mr_discard(k)), .size = 16}; EMIT(OP_BIND_UBO, f); }
        if (frag == 2 && (!k || mr_discard(k) != mr_discard(k - 1))) {
            struct { uint16_t compute, offset; uint32_t size; float v[4]; } pc = {0, 0, 16, {mr_discard(k) ? 1.0f : 0.0f, 0, 0, 0}};
            EMIT(OP_PUSH_CONST, pc);
        }
        if (updates == 2 || depth_restart) {
            p_draw_idx d = {.prim = 4, .itype = 2, .count = (int32_t)(3 * mr_count[k]), .instances = 1, .ibuf = (uint64_t)(idx + 3 * mr_first[k])}; EMIT(OP_DRAW_IDX, d);
        } else {
            p_draw d = {.prim = 4, .first = (int32_t)(3 * mr_first[k]), .count = (int32_t)(3 * mr_count[k]), .instances = 1}; EMIT(OP_DRAW, d);
        }
    }
    if (counting) { uint64_t rc[2] = {NVN_COUNTER_TYPE_SAMPLES_PASSED, (uint64_t)(uintptr_t)rep}; EMIT(OP_REPORT_COUNTER, rc); }
    op_hdr end = {OP_END, 8}; memcpy(mem + used, &end, 8);
    #undef EMIT
    state_reset(); memset(&R, 0, sizeof R); S.ds.dt = 1; S.ds.dw = 1; S.ds.df = 2;   // LESS, written
    uint64_t runs0 = g_mrun_runs, rdraws0 = g_mrun_draws, mesh0 = g_geo_mesh_n, za0 = g_za_total, copies0 = g_vbuf_copies;
    g_dbnd_hw = bounds ? bounds == 1 : -1; g_dbnd_test_enc = bounds ? dbnd_take : NULL; dbnd_sent = 0;
    mtl_sub_begin(); mtl_exec(mem);
    id<MTLBuffer> b = [g_dev newBufferWithLength:MR_W * MR_H * 4 options:MTLResourceStorageModeShared]; res_add(b);
    [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(MR_W, MR_H, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:MR_W * 4 destinationBytesPerImage:MR_W * MR_H * 4];
    finish(); if (counting) mtl_drain();   // the report is written when the command buffer's completion work runs
    g_dbnd_hw = -1; g_dbnd_test_enc = NULL;
    unsigned batched = !geo_mesh_run_on() || bounds == 1 || updates == 1 || updates == 2 ? 0 : frag ? MR_DRAWS - 1 : MR_DRAWS;
    int ready = g_geo_mesh_n - mesh0 == MR_DRAWS && g_mrun_draws - rdraws0 >= batched;   // the pipelines are built in the background: earlier passes draw some other way
    int bad = 0;
    if (ready) {
        EXPECT("mesh-local geometry scratch is not a missing GPU binding", 0, g_za_total - za0);
        if (depth_restart) EXPECT("mesh pulling uses an unaligned stream base without a copy", 0, g_vbuf_copies - copies0);
        const float *px = b.contents; unsigned drawn = 0;
        for (unsigned g = 0; g < MR_TRIS; g++) {
            float want = 1;
            for (unsigned k = 0; k < MR_DRAWS; k++) if (g >= mr_first[k] && g < mr_first[k] + mr_count[k] && mr_bit(3 * mr_first[k] + g - mr_first[k]) && (k < mr_scissored || 2 * g < 120) && !(frag && mr_discard(k))) want = 0.1f * (k + 1);
            for (unsigned y = 0; y < MR_H; y++) { float got = px[y * MR_W + 2 * g];
                if (fabsf(got - want) > 1e-5f) { fprintf(stderr, "triangle %u row %u: depth %g, expected %g\n", g, y, got, want); bad = 1; } }
        }
        for (unsigned i = 0; i < MR_W * MR_H; i++) drawn += px[i] != 1;   // each pixel is covered by one triangle at most: one sample passed for each written
        if (counting) EXPECT("samples-passed counting on: the report holds every sample the draws passed", drawn, rep[0]);
        for (unsigned k = 0; k < MR_DRAWS; k++) EXPECT("each draw's kernel ran once per triangle with its own counter", mr_count[k] + (updates == 1 ? 100 : 0), ctr[4 * k]);
        if (bounds) EXPECT(bounds == 1 ? "depth bounds on a GPU with the test: the bounds sent" : "depth bounds on a GPU without the test: no call", bounds == 1, dbnd_sent > 0);
        if (bounds == 1) EXPECT("depth bounds that can reject, with depth written: every draw drawn alone, no run", 0, g_mrun_runs - runs0);
        else if (geo_mesh_run_on() && (updates == 1 || updates == 2)) EXPECT("each draw goes directly before an update or the list end", 0, g_mrun_runs - runs0);
        else if (geo_mesh_run_on() && frag) EXPECT("fragment bindings split the draws into three runs, with a direct draw before the scissor", 3, g_mrun_runs - runs0);
        else if (geo_mesh_run_on()) EXPECT(counting ? "with counting on, the scissor and the report split the draws into two runs" : "the scissor and the end split the draws into two runs", 2, g_mrun_runs - runs0);
        else EXPECT("no runs with DM_NVN_GEO_MESH_RUN=0", 0, g_mrun_runs - runs0);
        EXPECT("mesh draws in the runs", batched, g_mrun_draws - rdraws0);
    }
    res_remove(b); mtl_tex_release(&depth); mtl_pool_del(mem); mtl_drain(); free(mem);
    return bad ? -1 : ready;
}
static void test_geo_pso_sb_fits(int non_fitting) {
    NvShader *lean = g_shcache[@"7e57000000000b00_bl3"];
    EXPECT("lean shader cached", 1, lean != nil); if (!lean) return;
    uint8_t *mem; if (posix_memalign((void **)&mem, getpagesize(), 65536)) abort(); memset(mem, 0, 65536); mtl_pool_add(mem, 65536);
    id<MTLBuffer> scratch = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared]; res_add(scratch);
    memset(scratch.contents, 0, 256);
    uint32_t *ctr = (uint32_t *)(mem + 4096);
    state_reset(); memset(&R, 0, sizeof R);
    g_geo_bind[0] = scratch.gpuAddress; g_geo_bind[1] = scratch.gpuAddress + 128;
    S.ssbo[2][0] = (p_bind_buf){.stage = 2, .index = 0, .addr = (uint64_t)ctr, .size = non_fitting ? 131072 : 16};
    mtl_sub_begin();
    id<MTL4ComputeCommandEncoder> ce = enc_c_begin();
    args_dirty_all(); encode_args((id)ce, lean, 2, 0);
    id<MTLComputePipelineState> ps = geo_pso_for(lean, "geometry compute", 0, 0);
    EXPECT("geo_pso_for built", 1, ps != nil);
    if (ps) {
        EXPECT("geo_pso sb_live matches fit", non_fitting ? 1 : 0, atomic_load(&lean->sb_live) != 0);
        EXPECT("geo_pso sblen_skip matches fit", non_fitting ? 0 : 1, lean->ab_sblen_skipped);
        enc_c_pso(ce, ps);
        enc_c_dispatch(ce, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
    }
    enc_c_end(ce); finish();
    EXPECT("compute geo_pso bounded SSBO atomic ran", 1, ctr[0]);
    res_remove(scratch); mtl_pool_del(mem); mtl_drain(); free(mem);
}
int main(int argc, char **argv) { @autoreleasepool {
    if (argc != 2) return 2;
    char record[256]; snprintf(record, sizeof record, "%s/t_geometry_mesh_record_%d.tsv", NSTemporaryDirectory().UTF8String, (int)getpid()); unlink(record);
    setenv("DM_PSO_RECORD", record, 1); setenv("DM_PSO_USER", "/dev/null", 1);   // the pipeline record (pso_record) is opened at its first line
    mtl_init();
    int r = 0;
    for (int pass = 0; pass < 40 && !(r = run_case(@(argv[1]), pass, 0, 0, 0, 0)); pass++) usleep(100000);   // until the mesh pipelines (single and run) are built
    if (r < 0 || failed) return 1;
    if (!r) { fprintf(stderr, "the mesh pipelines were never ready\n"); return 1; }
    test_geo_pso_sb_fits(0);   // compute geometry path with fitting SSBO (sblen_skip=1 -> geo_pso_for specializes dm_sb_fits=0xFFFFFFFFu)
    if ((r = run_case(@(argv[1]), 40, 1, 0, 0, 0)) <= 0 || failed) { if (!r) fprintf(stderr, "with counting on, the draws did not join runs\n"); return 1; }
    r = 0; for (int pass = 41; pass < 81 && !(r = run_case(@(argv[1]), pass, 0, 1, 0, 0)); pass++) usleep(100000);   // the fragment case's pipelines
    if (r <= 0 || failed) { if (!r) fprintf(stderr, "the fragment case's mesh pipelines were never ready\n"); return 1; }
    r = 0; for (int pass = 180; pass < 220 && !(r = run_case(@(argv[1]), pass, 0, 2, 0, 0)); pass++) usleep(100000);   // push-constant fragment shader (g_push_gen[0] must stay clean across mesh draws)
    if (r <= 0 || failed) { if (!r) fprintf(stderr, "the push-constant fragment case's mesh pipelines were never ready\n"); return 1; }
    for (int bounds = 1; bounds <= 2; bounds++)
        if ((r = run_case(@(argv[1]), 81 + bounds, 0, 0, bounds, 0)) <= 0 || failed) { if (!r) fprintf(stderr, "with depth bounds %s, the draws did not draw as expected\n", bounds == 1 ? "applied" : "not applied"); return 1; }
    for (int updates = 1; updates <= 2; updates++)
        if ((r = run_case(@(argv[1]), 83 + updates, 0, 0, 0, updates)) <= 0 || failed) { if (!r) fprintf(stderr, "the deferred-update case %d did not use mesh draws\n", updates); return 1; }
    r = 0; for (int pass = 100; pass < 140 && !(r = run_case(@(argv[1]), pass, 1, 0, 0, MR_DEPTH_RESTART)); pass++) usleep(100000);
    if (r <= 0 || failed) { if (!r) fprintf(stderr, "depth-only restart-enabled draws did not use the mesh pipeline\n"); return 1; }
    // Non-fitting SSBO size (131072 > pool room -> sb_live flips, sblen populated with real Metal buffer bounds): checked compute path and checked mesh pipeline both keep word-0 atomics alive.
    r = 0; for (int pass = 140; pass < 180 && !(r = run_case(@(argv[1]), pass, 0, 0, 0, MR_SB_FLIP)); pass++) usleep(100000);
    if (r <= 0 || failed) { if (!r) fprintf(stderr, "checked mesh pipeline after sb_live flip was never ready\n"); return 1; }
    test_geo_pso_sb_fits(1);
    {   // the log's compute-path line (mtl_geocomp_stats): the first passes drew while the mesh pipelines were built, the test pair's vertex and geometry keys among the most
        char gc[768]; uint64_t n = mtl_geocomp_stats(gc, sizeof gc); printf("geometry compute path: %s\n", gc);
        EXPECT("the compute path's draws are counted", 1, n > 0);
        EXPECT("with the reason they took it", 1, strstr(gc, "mesh pipeline being built") != NULL);
        EXPECT("and the pair", 1, strstr(gc, "7e57000000000a00_b+7e57000000000b00_b") != NULL);
        EXPECT("a second call has nothing new", 0, mtl_geocomp_stats(gc, sizeof gc)); }
    {   // a lean pair with no mesh library: the compute path draws it, and the pipeline record names it once as a G row (geo_mesh_fn), for dmsh_build.py's mesh_pairs
        p_draw d = {.prim = 4, .first = 0, .count = 3, .instances = 1};
        EXPECT("a lean pair with no mesh library takes the compute path", 1, geo_mesh_fn(mr_nolib, &d, NULL) == nil && g_geo_why == GCP_NOLIB);
        EXPECT("for every draw", 1, geo_mesh_fn(mr_nolib, &d, NULL) == nil);
        // Indirect draws record count == 0; topology is checked before indirectness and direct count
        p_draw d_ind = {.prim = 4, .count = 0, .instances = 1, .ind = 0x1000};
        p_draw_idx di_ind = {.prim = 4, .itype = 2, .count = 0, .instances = 1, .ind = 0x1000};
        p_draw d_short = {.prim = 4, .count = 2, .instances = 1};
        p_draw d_pt_ind = {.prim = 0, .count = 0, .instances = 1, .ind = 0x1000};
        EXPECT("indirect triangle list is classified as indirect", 1, geo_mesh_fn(mr_nolib, &d_ind, NULL) == nil && g_geo_why == GCP_IND);
        EXPECT("indirect indexed triangle list is classified as indirect", 1, geo_mesh_fn(mr_nolib, NULL, &di_ind) == nil && g_geo_why == GCP_IND);
        EXPECT("short direct triangle list is classified as short", 1, geo_mesh_fn(mr_nolib, &d_short, NULL) == nil && g_geo_why == GCP_SHORT);
        EXPECT("indirect point list is classified as not a triangle list", 1, geo_mesh_fn(mr_nolib, &d_pt_ind, NULL) == nil && g_geo_why == GCP_PRIM);
        NSString *t = [NSString stringWithContentsOfFile:@(record) encoding:NSUTF8StringEncoding error:nil] ?: @"";
        EXPECT("the pipeline record holds its G row once", 1, (int)[t componentsSeparatedByString:@"G\t7e57000000000d00\t7e57000000000b00\n"].count - 1);
        EXPECT("and none for the pair with a mesh library", 0, (int)[t rangeOfString:@"G\t7e57000000000a00"].length);
        unlink(record); }
    if (failed) return 1;
    printf("geometry mesh %s: %d checks passed\n", geo_mesh_run_on() ? "runs" : "single draws", checks); return 0;
}}
