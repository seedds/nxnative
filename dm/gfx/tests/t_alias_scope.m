// Alias-scope tracking for relaxed draw passes (ad_pass, ad_note, ad_draw, ad_draw_stage in nvn_mtl.m):
// checks heap-aliased attachment/resolve detection, pool-relative slot texture handles across vertex,
// domain, task/mesh, lean-geometry and fragment stages (including S.rast_discard and late g_treg resolution),
// bindless image/texture reads, read-only storage buffers (sb_ro), task/mesh/lean-geometry storage writers,
// descriptor release on rp_end, and zero bookkeeping when draw_barriers is full.
#include "../nvn/nvn_mtl.m"
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static void reg_view(int tid, id<MTLTexture> tex) {
    os_unfair_lock_lock(&g_rmu);
    if (tid >= g_ntreg) {
        int nc = tid + 16;
        g_treg = realloc_or_die(g_treg, (size_t)nc * sizeof *g_treg, "t_alias_scope treg");
        memset(g_treg + g_ntreg, 0, (size_t)(nc - g_ntreg) * sizeof *g_treg);
        g_ntreg = nc;
    }
    if (g_treg[tid].view) { CFRelease(g_treg[tid].view); g_treg[tid].view = NULL; }
    g_treg[tid].ok = 1;
    g_treg[tid].view = (void *)CFBridgingRetain(tex);
    atomic_store_explicit(&g_tser[tid], 1, memory_order_release);
    os_unfair_lock_unlock(&g_rmu);
}

int main(void) { @autoreleasepool {
    mtl_init();
    if (!g_dev) { fprintf(stderr, "FAIL: no Metal device\n"); return 1; }

    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
    td.storageMode = MTLStorageModePrivate;
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    MTLSizeAndAlign sa = [g_dev heapTextureSizeAndAlignWithDescriptor:td];
    MTLHeapDescriptor *hd = [MTLHeapDescriptor new];
    hd.type = MTLHeapTypePlacement;
    hd.storageMode = MTLStorageModePrivate;
    hd.size = sa.size;
    id<MTLHeap> heap = [g_dev newHeapWithDescriptor:hd];
    id<MTLTexture> t1 = [heap newTextureWithDescriptor:td offset:0];
    id<MTLTexture> t2 = [heap newTextureWithDescriptor:td offset:0];
    id<MTLTexture> t1_view = [t1 newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm];
    id<MTLTexture> t2_view = [t2 newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm];
    id<MTLTexture> own = [g_dev newTextureWithDescriptor:td];
    id<MTLBuffer> buf = [g_dev newBufferWithLength:64 * 256 options:MTLResourceStorageModeShared];
    MTLTextureDescriptor *btd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
    btd.storageMode = MTLStorageModeShared;
    btd.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    id<MTLTexture> btex = [buf newTextureWithDescriptor:btd offset:0 bytesPerRow:256];
    res_add(heap); res_add(t1); res_add(t2); res_add(t1_view); res_add(t2_view); res_add(own); res_add(buf); res_add(btex);

    int game_mode = barrier_game();

    if (!game_mode) {
        // Under draw_barriers full, enc_r_begin_pass and ad_draw must skip bookkeeping.
        mtl_sub_begin();
        ad_clear();
        uint64_t wr0 = g_ad_wr, imgw0 = g_ad_imgw;
        MTL4RenderPassDescriptor *pd = [MTL4RenderPassDescriptor new];
        pd.colorAttachments[0].texture = t1; pd.colorAttachments[0].loadAction = MTLLoadActionClear; pd.colorAttachments[0].storeAction = MTLStoreActionStore;
        g_enc = enc_r_begin_pass(pd);
        CHECK("full mode: enc_r_begin_pass does not retain g_ad_pd", g_ad_pd == nil && g_rp.ad_mask == 0);
        CHECK("full mode: enc_r_begin_pass skips ad_note", g_ad_wr == wr0 && g_ad_n == 0);
        NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; fs->stage = 1;
        fs->rf.nb = 1; fs->rf.b[0].kind = NVN_RB_IMGP; fs->rf.b[0].rw = 1;
        pr->sh[1] = fs;
        ad_draw(pr);
        CHECK("full mode: ad_draw skips bookkeeping", g_ad_imgw == imgw0 && !g_ad_all);
        rp_end();
        mtl_sub_commit();
        mtl_finish();
        printf("t_alias_scope (full): %d checks, %d failed\n", checks, failed);
        return failed != 0;
    }

    // 1. ad_note / ad_pass: same texture vs aliased texture, views, resolveTexture, DontCare, buffer-backed.
    ad_clear();
    MTL4RenderPassDescriptor *d_dc = [MTL4RenderPassDescriptor new];
    d_dc.colorAttachments[0].texture = t1; d_dc.colorAttachments[0].storeAction = MTLStoreActionDontCare;
    ad_note(d_dc, 1u);
    CHECK("DontCare store does not dirty heap", g_ad_n == 0 && !g_ad_all);

    MTL4RenderPassDescriptor *d1 = [MTL4RenderPassDescriptor new];
    d1.colorAttachments[0].texture = t1; d1.colorAttachments[0].storeAction = MTLStoreActionStore;
    ad_note(d1, 1u);
    CHECK("Store to heap texture dirties one heap", g_ad_n == 1 && !g_ad_all);
    CHECK("Same texture attachment needs no flush", ad_pass(d1, 1u) == 0);

    MTL4RenderPassDescriptor *d1v = [MTL4RenderPassDescriptor new];
    d1v.colorAttachments[0].texture = t1_view;
    CHECK("View of same texture needs no flush", ad_pass(d1v, 1u) == 0);

    MTL4RenderPassDescriptor *d2 = [MTL4RenderPassDescriptor new];
    d2.colorAttachments[0].texture = t2;
    CHECK("Aliased texture on dirty heap needs flush", ad_pass(d2, 1u) == 1);

    MTL4RenderPassDescriptor *d2v = [MTL4RenderPassDescriptor new];
    d2v.colorAttachments[0].texture = t2_view;
    CHECK("View of aliased texture on dirty heap needs flush", ad_pass(d2v, 1u) == 1);

    MTL4RenderPassDescriptor *d_res = [MTL4RenderPassDescriptor new];
    d_res.colorAttachments[0].texture = own;
    d_res.colorAttachments[0].resolveTexture = t2;
    CHECK("Aliased resolveTexture on dirty heap needs flush (exact mask)", ad_pass(d_res, 1u | (1u << 8)) == 1);
    CHECK("Aliased resolveTexture on dirty heap needs flush (AD_MASK_ALL)", ad_pass(d_res, AD_MASK_ALL) == 1);

    MTL4RenderPassDescriptor *d_own = [MTL4RenderPassDescriptor new];
    d_own.colorAttachments[0].texture = own; d_own.colorAttachments[0].loadAction = MTLLoadActionClear; d_own.colorAttachments[0].storeAction = MTLStoreActionStore;
    CHECK("Unrelated own-storage attachment needs no flush", ad_pass(d_own, 1u) == 0);

    MTL4RenderPassDescriptor *d_buf = [MTL4RenderPassDescriptor new];
    d_buf.colorAttachments[0].texture = btex; d_buf.colorAttachments[0].storeAction = MTLStoreActionStore;
    ad_note(d_buf, 1u);
    CHECK("Buffer-backed attachment marks all dirty", g_ad_all == 1);

    // 1b. Sparse color + resolve + depth + stencil masks match AD_MASK_ALL identically.
    {
        MTLTextureDescriptor *dtd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatDepth32Float_Stencil8 width:64 height:64 mipmapped:NO];
        dtd.storageMode = MTLStorageModePrivate;
        dtd.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
        MTLSizeAndAlign dsa = [g_dev heapTextureSizeAndAlignWithDescriptor:dtd];
        MTLHeapDescriptor *dhd = [MTLHeapDescriptor new];
        dhd.type = MTLHeapTypePlacement; dhd.storageMode = MTLStorageModePrivate; dhd.size = dsa.size;
        id<MTLHeap> dheap = [g_dev newHeapWithDescriptor:dhd];
        id<MTLTexture> dt1 = [dheap newTextureWithDescriptor:dtd offset:0];
        id<MTLTexture> dt2 = [dheap newTextureWithDescriptor:dtd offset:0];
        res_add(dheap); res_add(dt1); res_add(dt2);

        // Sparse color slots 2 and 5 + depth + stencil
        MTL4RenderPassDescriptor *ds_a = [MTL4RenderPassDescriptor new];
        ds_a.colorAttachments[2].texture = t1; ds_a.colorAttachments[2].storeAction = MTLStoreActionStore;
        ds_a.colorAttachments[5].texture = own; ds_a.colorAttachments[5].storeAction = MTLStoreActionStore;
        ds_a.depthAttachment.texture = dt1; ds_a.depthAttachment.storeAction = MTLStoreActionStore;
        ds_a.stencilAttachment.texture = dt1; ds_a.stencilAttachment.storeAction = MTLStoreActionStore;
        uint32_t mask_a = (1u << 2) | (1u << 5) | AD_MASK_DEPTH | AD_MASK_STENCIL;

        ad_clear(); ad_note(ds_a, mask_a);
        int n_mask = g_ad_n, all_mask = g_ad_all;
        ad_clear(); ad_note(ds_a, AD_MASK_ALL);
        CHECK("Sparse color+DS ad_note matches AD_MASK_ALL", g_ad_n == n_mask && g_ad_n == 2 && g_ad_all == all_mask && !g_ad_all);

        // Aliased color slot 5, aliased resolve slot 3, aliased depth, aliased stencil, and bare mask 0
        MTL4RenderPassDescriptor *ds_c5 = [MTL4RenderPassDescriptor new];
        ds_c5.colorAttachments[5].texture = t2;
        CHECK("Sparse color[5] ad_pass matches AD_MASK_ALL", ad_pass(ds_c5, 1u << 5) == 1 && ad_pass(ds_c5, AD_MASK_ALL) == 1);

        MTL4RenderPassDescriptor *ds_r3 = [MTL4RenderPassDescriptor new];
        ds_r3.colorAttachments[3].texture = own; ds_r3.colorAttachments[3].resolveTexture = t2;
        CHECK("Sparse resolve[3] ad_pass matches AD_MASK_ALL", ad_pass(ds_r3, (1u << 3) | (1u << 11)) == 1 && ad_pass(ds_r3, AD_MASK_ALL) == 1);

        MTL4RenderPassDescriptor *ds_d = [MTL4RenderPassDescriptor new];
        ds_d.depthAttachment.texture = dt2;
        CHECK("Depth-only ad_pass matches AD_MASK_ALL", ad_pass(ds_d, AD_MASK_DEPTH) == 1 && ad_pass(ds_d, AD_MASK_ALL) == 1);

        MTL4RenderPassDescriptor *ds_s = [MTL4RenderPassDescriptor new];
        ds_s.stencilAttachment.texture = dt2;
        CHECK("Stencil-only ad_pass matches AD_MASK_ALL", ad_pass(ds_s, AD_MASK_STENCIL) == 1 && ad_pass(ds_s, AD_MASK_ALL) == 1);

        MTL4RenderPassDescriptor *ds_empty = [MTL4RenderPassDescriptor new];
        CHECK("Empty mask ad_pass needs no flush when not g_ad_all", ad_pass(ds_empty, 0) == 0 && ad_pass(ds_empty, AD_MASK_ALL) == 0);
        uint64_t wr0 = g_ad_wr;
        ad_note(ds_empty, 0);
        CHECK("Empty mask ad_note records no writes", g_ad_wr == wr0);

        // Second texture on same heap via stencil-only slot collapses g_ad entry to NULL -> any texture on dheap flushes.
        ds_s.stencilAttachment.storeAction = MTLStoreActionStore;
        ad_note(ds_s, AD_MASK_STENCIL);
        MTL4RenderPassDescriptor *ds_d1 = [MTL4RenderPassDescriptor new];
        ds_d1.depthAttachment.texture = dt1;
        CHECK("Stencil-only ad_note second heap texture triggers flush on dt1", ad_pass(ds_d1, AD_MASK_DEPTH) == 1 && ad_pass(ds_d1, AD_MASK_ALL) == 1);
    }

    // 2. Real relaxed pass + ad_draw tests (with aliases active so resource_vis has ResourceAlias).
    atomic_fetch_add(&g_image_heap_n, 1);
    mtl_sub_begin();

    // Pass 1 (full barrier): stores to t1 on heap via exact mask.
    MTL4RenderPassDescriptor *p1 = [MTL4RenderPassDescriptor new];
    p1.colorAttachments[0].texture = t1; p1.colorAttachments[0].loadAction = MTLLoadActionClear; p1.colorAttachments[0].storeAction = MTLStoreActionStore;
    g_stat_pass++;
    g_enc = enc_r_begin_pass_ex(p1, 0, 1u);
    CHECK("Pass 1 retains g_ad_pd and exact g_ad_mask while open", g_ad_pd == p1 && g_rp.ad_mask == 1u);
    rp_end();
    CHECK("rp_end clears g_ad_pd, g_ad_mask, and g_ad_relaxed", g_ad_pd == nil && g_rp.ad_mask == 0 && g_rp.ad_relaxed == 0);
    CHECK("Pass 1 left heap dirty with t1", g_ad_n == 1 && !g_ad_all && g_last_end_relaxed == 1);

    // Pass 2 (relaxed, unrelated attachment): fragment NVN_RB_TEX with S.tex_base != 0 reading t2 must flush mid-pass.
    S.tex_base = 64;
    reg_view(64 + 5, t2_view);
    S.tex[1][0] = 5;   // pool-relative handle 5 -> host tid 69
    NvProg *p_tex = [NvProg new]; NvShader *fs_tex = [NvShader new]; fs_tex->stage = 1;
    fs_tex->rf.nb = 1; fs_tex->rf.b[0].kind = NVN_RB_TEX; fs_tex->rf.b[0].reg = 0;
    p_tex->sh[1] = fs_tex;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    CHECK("Pass 2 begins relaxed without entry flush", g_rp.ad_relaxed == 1 && g_rp.ad_flushed == 0);
    uint64_t mid0 = g_ad_mid;
    ad_draw(p_tex);
    CHECK("S.tex_base != 0 fragment texture on dirty heap triggers mid-pass flush", g_ad_mid == mid0 + 1 && g_rp.ad_flushed == 1);
    rp_end();

    // Pass 3 (relaxed): dirty heap with t1 again, then test pool slot 0 (tex_slot0_id) in fragment shader.
    ad_clear(); ad_note(d1, 1u);
    reg_view(64, t2);   // pool slot 0 of pool starting at S.tex_base = 64
    S.tex[1][0] = 1ull << 20;   // nonzero sampler, texture ID 0 -> resolves via tex_slot0_id()
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    mid0 = g_ad_mid;
    ad_draw(p_tex);
    CHECK("Pool slot 0 fragment texture on dirty heap triggers mid-pass flush", g_ad_mid == mid0 + 1 && g_rp.ad_flushed == 1);
    rp_end();

    // Pass 4 (relaxed): NVN_RB_IMGP read-only in fragment shader triggers mid-pass unnamed flush.
    ad_clear(); ad_note(d1, 1u);
    NvProg *p_imgp_rd = [NvProg new]; NvShader *fs_imgp_rd = [NvShader new]; fs_imgp_rd->stage = 1;
    fs_imgp_rd->rf.nb = 1; fs_imgp_rd->rf.b[0].kind = NVN_RB_IMGP; fs_imgp_rd->rf.b[0].rw = 0;
    p_imgp_rd->sh[1] = fs_imgp_rd;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    uint64_t midbl0 = g_ad_mid_bl, imgw0 = g_ad_imgw;
    ad_draw(p_imgp_rd);
    CHECK("Read-only NVN_RB_IMGP in fragment shader triggers unnamed mid-pass flush", g_ad_mid_bl == midbl0 + 1 && g_rp.ad_flushed == 1 && g_ad_imgw == imgw0 && !g_ad_all);
    rp_end();

    // Pass 5 (relaxed): writable NVN_RB_IMGP marks all dirty and counts image writer.
    ad_clear();
    NvProg *p_imgp_wr = [NvProg new]; NvShader *fs_imgp_wr = [NvShader new]; fs_imgp_wr->stage = 1;
    fs_imgp_wr->rf.nb = 1; fs_imgp_wr->rf.b[0].kind = NVN_RB_IMGP; fs_imgp_wr->rf.b[0].rw = 1;
    p_imgp_wr->sh[1] = fs_imgp_wr;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    imgw0 = g_ad_imgw;
    ad_draw(p_imgp_wr);
    CHECK("Writable NVN_RB_IMGP marks g_ad_all and counts image writer", g_ad_imgw == imgw0 + 1 && g_ad_all == 1);
    rp_end();

    // Pass 6 (relaxed): sb_ro read-only storage buffer does NOT mark all dirty.
    ad_clear();
    NvProg *p_sbro = [NvProg new]; NvShader *vs_sbro = [NvShader new]; vs_sbro->stage = 0;
    vs_sbro->rf.nb = 1; vs_sbro->rf.b[0].kind = NVN_RB_SBUFP; vs_sbro->rf.b[0].reg = 2; vs_sbro->rf.b[0].rw = 1;
    vs_sbro->sb_ro = 1u << 2;
    p_sbro->sh[0] = vs_sbro;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    uint64_t sbufw0 = g_ad_sbufw;
    ad_draw(p_sbro);
    CHECK("sb_ro storage buffer does not dirty g_ad_all", g_ad_sbufw == sbufw0 && g_ad_all == 0);
    rp_end();

    // Pass 7 (relaxed): mesh shader storage buffer write via g_mtk.on (stripped from raster NvProg).
    ad_clear();
    NvProg *p_raster = [NvProg new];
    NvShader *ms_wr = [NvShader new]; ms_wr->stage = 4;
    ms_wr->rf.nb = 1; ms_wr->rf.b[0].kind = NVN_RB_SBUFP; ms_wr->rf.b[0].reg = 0; ms_wr->rf.b[0].rw = 1;
    g_mtk.on = 1; g_mtk.ts = nil; g_mtk.ms = ms_wr;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    sbufw0 = g_ad_sbufw;
    ad_draw(p_raster);
    CHECK("Mesh shader storage write under g_mtk.on marks g_ad_all", g_ad_sbufw == sbufw0 + 1 && g_ad_all == 1);
    g_mtk.on = 0; g_mtk.ms = nil;
    rp_end();

    // Pass 8 (relaxed): lean geometry shader storage image write via g_geo_mesh.on (stripped from raster NvProg).
    ad_clear();
    NvShader *gs_wr = [NvShader new]; gs_wr->stage = 2;
    gs_wr->rf.nb = 1; gs_wr->rf.b[0].kind = NVN_RB_IMG; gs_wr->rf.b[0].reg = 0; gs_wr->rf.b[0].rw = 1;
    g_geo_mesh.on = 1; g_geo_mesh.lean = gs_wr;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    imgw0 = g_ad_imgw;
    ad_draw(p_raster);
    CHECK("Lean geometry image write under g_geo_mesh.on marks g_ad_all", g_ad_imgw == imgw0 + 1 && g_ad_all == 1);
    g_geo_mesh.on = 0; g_geo_mesh.lean = nil;
    rp_end();

    // Pass 9 (relaxed): vertex-stage NVN_RB_TEX reading an aliased texture on a dirty heap must flush mid-pass (also with S.rast_discard = 1).
    ad_clear(); ad_note(d1, 1u);
    S.tex[0][0] = 5;   // pool-relative handle 5 -> host tid 69 (t2_view on heap)
    NvProg *p_vs_tex = [NvProg new]; NvShader *vs_tex = [NvShader new]; vs_tex->stage = 0;
    vs_tex->rf.nb = 1; vs_tex->rf.b[0].kind = NVN_RB_TEX; vs_tex->rf.b[0].reg = 0;
    p_vs_tex->sh[0] = vs_tex;
    S.rast_discard = 1;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    mid0 = g_ad_mid;
    ad_draw(p_vs_tex);
    CHECK("Vertex-stage slot texture on dirty heap triggers mid-pass flush (rast_discard=1)", g_ad_mid == mid0 + 1 && g_rp.ad_flushed == 1);
    S.rast_discard = 0;
    rp_end();

    // Pass 10 (relaxed): vertex-stage bindless read (NVN_RB_TEXU) triggers unnamed mid-pass flush, while fragment-only bindless read is skipped under rast_discard=1.
    ad_clear(); ad_note(d1, 1u);
    NvProg *p_fs_bl = [NvProg new]; NvShader *fs_bl = [NvShader new]; fs_bl->stage = 1;
    fs_bl->rf.nb = 1; fs_bl->rf.b[0].kind = NVN_RB_TEXU; fs_bl->rf.b[0].reg = 0;
    p_fs_bl->sh[1] = fs_bl;
    S.rast_discard = 1;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    midbl0 = g_ad_mid_bl;
    ad_draw(p_fs_bl);
    CHECK("Fragment-only bindless read skipped under rast_discard=1", g_ad_mid_bl == midbl0 && g_rp.ad_flushed == 0);
    NvProg *p_vs_bl = [NvProg new]; NvShader *vs_bl = [NvShader new]; vs_bl->stage = 0;
    vs_bl->rf.nb = 1; vs_bl->rf.b[0].kind = NVN_RB_TEXU; vs_bl->rf.b[0].reg = 0;
    p_vs_bl->sh[0] = vs_bl;
    ad_draw(p_vs_bl);
    CHECK("Vertex-stage bindless read triggers unnamed mid-pass flush (rast_discard=1)", g_ad_mid_bl == midbl0 + 1 && g_rp.ad_flushed == 1);
    S.rast_discard = 0;
    rp_end();

    // Pass 11 (relaxed): domain shader in pr->sh[0] (stage == 4) reads S.tex[4] and flushes on dirty heap.
    ad_clear(); ad_note(d1, 1u);
    S.tex[4][1] = 5;
    NvProg *p_tes_tex = [NvProg new]; NvShader *tes_tex = [NvShader new]; tes_tex->stage = 4;
    tes_tex->rf.nb = 1; tes_tex->rf.b[0].kind = NVN_RB_TEX; tes_tex->rf.b[0].reg = 1;
    p_tes_tex->sh[0] = tes_tex;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    mid0 = g_ad_mid;
    ad_draw(p_tes_tex);
    CHECK("Domain shader (pr->sh[0], stage 4) slot texture triggers mid-pass flush", g_ad_mid == mid0 + 1 && g_rp.ad_flushed == 1);
    rp_end();

    // Pass 12 (relaxed): unresolved task shader slot texture does not poison g_ad_seen; once resolved, ad_draw flushes.
    ad_clear(); ad_note(d1, 1u);
    S.tex[3][0] = 6;   // host tid 70 (not in g_treg yet)
    NvShader *ts_tex = [NvShader new]; ts_tex->stage = 3;
    ts_tex->rf.nb = 1; ts_tex->rf.b[0].kind = NVN_RB_TEX; ts_tex->rf.b[0].reg = 0;
    g_mtk.on = 1; g_mtk.ts = ts_tex; g_mtk.ms = nil;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    mid0 = g_ad_mid;
    ad_draw(p_raster);
    CHECK("Unresolved task slot texture does not poison seen cache", g_ad_mid == mid0 && g_rp.ad_flushed == 0);
    reg_view(64 + 6, t2_view);
    ad_draw(p_raster);
    CHECK("Task shader slot texture triggers mid-pass flush via ad_draw once resolved", g_ad_mid == mid0 + 1 && g_rp.ad_flushed == 1);
    g_mtk.on = 0; g_mtk.ts = nil;
    rp_end();

    // Pass 13 (relaxed): lean geometry shader slot texture triggers mid-pass flush.
    ad_clear(); ad_note(d1, 1u);
    S.tex[2][0] = 5;
    NvShader *gs_tex = [NvShader new]; gs_tex->stage = 2;
    gs_tex->rf.nb = 1; gs_tex->rf.b[0].kind = NVN_RB_TEX; gs_tex->rf.b[0].reg = 0;
    g_geo_mesh.on = 1; g_geo_mesh.lean = gs_tex;
    g_stat_pass++;
    g_enc = enc_r_begin_pass(d_own);
    mid0 = g_ad_mid;
    ad_draw(p_raster);
    CHECK("Lean geometry slot texture triggers mid-pass flush", g_ad_mid == mid0 + 1 && g_rp.ad_flushed == 1);
    g_geo_mesh.on = 0; g_geo_mesh.lean = nil;
    rp_end();

    // Pass 14 (relaxed): single-tenant NvRecycledHeap does not dirty g_ad[]; pairing (aliased=1) or external reuse dirties it.
    {
        ad_clear();
        id<MTLTexture> rht = rh_place(td);
        CHECK("rh_place allocates single-tenant recycled texture", rht != nil);
        if (rht) {
            res_add(rht);
            MTL4RenderPassDescriptor *drh = [MTL4RenderPassDescriptor new];
            drh.colorAttachments[0].texture = rht; drh.colorAttachments[0].loadAction = MTLLoadActionClear; drh.colorAttachments[0].storeAction = MTLStoreActionStore;
            ad_note(drh, 1u);
            CHECK("Single-tenant NvRecycledHeap does not dirty g_ad", g_ad_n == 0 && !g_ad_all);
            NvRecycledHeap *rh_owner = objc_getAssociatedObject(rht, &g_rh_owner_key);
            CHECK("NvRecycledHeap starts unaliased", rh_owner != nil && !atomic_load_explicit(&rh_owner->aliased, memory_order_acquire));
            atomic_store_explicit(&rh_owner->aliased, 1, memory_order_release);
            atomic_store_explicit(&g_ad_ext_dirty, 1, memory_order_release);
            CHECK("External dirty flag triggers entry flush via ad_pass", ad_pass(d_own, 1u) == 1 && g_ad_all == 1);
            ad_clear();
            ad_note(drh, 1u);
            CHECK("Aliased NvRecycledHeap dirties g_ad", g_ad_n == 1 && !g_ad_all);
        }
    }

    // Pass 15 (relaxed): mid-pass flush re-notes g_ad_pd with sparse g_ad_mask (slot 2).
    {
        ad_clear(); ad_note(d1, 1u);
        MTL4RenderPassDescriptor *p_sp = [MTL4RenderPassDescriptor new];
        p_sp.colorAttachments[2].texture = t1; p_sp.colorAttachments[2].loadAction = MTLLoadActionClear; p_sp.colorAttachments[2].storeAction = MTLStoreActionStore;
        S.tex[1][0] = 5;   // pool-relative handle 5 -> host tid 69 (t2_view on heap)
        g_stat_pass++;
        g_enc = enc_r_begin_pass_ex(p_sp, 0, 1u << 2);
        CHECK("Pass 15 retains sparse g_ad_mask", g_ad_pd == p_sp && g_rp.ad_mask == (1u << 2));
        mid0 = g_ad_mid;
        ad_draw(p_tex);
        CHECK("Mid-pass flush re-notes sparse slot 2 via g_ad_mask", g_ad_mid == mid0 + 1 && g_ad_n == 1 && !g_ad_all && ad_pass(d2, 1u) == 1);
        rp_end();
    }

    // Passes 16-20 (relaxed): a vertex-stage read of an earlier pass's target gets its own barrier when the game asked only for ORDER_FRAGMENTS | INVALIDATE_TEXTURE,
    // pass-end recording avoids self-attachment repeat barriers and g_ad_wr double-counting, rpw_scan caches non-matching tids per pass, and Q0 commit keeps g_rpw exact.
    {
        id<MTLTexture> other = [g_dev newTextureWithDescriptor:td];
        id<MTLTexture> other_view = [other newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm];
        res_add(other); res_add(other_view);
        reg_view(75, own); reg_view(76, t1_view); reg_view(77, other_view);
        NvProg *p_v = [NvProg new]; NvShader *v = [NvShader new]; v->stage = 0;
        v->rf.nb = 1; v->rf.b[0].kind = NVN_RB_TEX; v->rf.b[0].reg = 0; p_v->sh[0] = v;
        NvProg *p_f = [NvProg new]; NvShader *f = [NvShader new]; f->stage = 1;
        f->rf.nb = 1; f->rf.b[0].kind = NVN_RB_TEX; f->rf.b[0].reg = 0; p_f->sh[1] = f;
        MTL4RenderPassDescriptor *w = [MTL4RenderPassDescriptor new], *n = [MTL4RenderPassDescriptor new];
        w.colorAttachments[0].texture = own; w.colorAttachments[0].loadAction = MTLLoadActionClear; w.colorAttachments[0].storeAction = MTLStoreActionStore;
        n.colorAttachments[0].texture = other; n.colorAttachments[0].loadAction = MTLLoadActionClear; n.colorAttachments[0].storeAction = MTLStoreActionStore;
        uint64_t saved0 = S.tex[0][0], saved1 = S.tex[1][0];
        for (int k = 0; k < 4; k++) {   // 0: vertex read of the target; 1: fragment read; 2: vertex read of a texture no pass wrote; 3: the target written two passes earlier
            rpw_clear(); ad_clear(); g_prim_pend = 0; g_rp_wrote_buf = 0; g_last_end_relaxed = 1; g_game_barrier = 0;
            g_stat_pass++; g_enc = enc_r_begin_pass_ex(w, 0, 1u); rp_end();
            if (k == 3) { g_game_barrier = 0x12; g_stat_pass++; g_enc = enc_r_begin_pass_ex(n, 0, 1u); rp_end(); }
            g_game_barrier = 0x12;
            g_stat_pass++; g_enc = enc_r_begin_pass_ex(n, 0, 1u);
            S.tex[0][0] = S.tex[1][0] = k == 2 ? 12 : 11;   // pool-relative handles 11, 12 -> host tids 75, 76
            uint64_t b0 = g_prim_mid, rb0 = g_rpw_bar, wr0 = g_ad_wr;
            ad_draw(k == 1 ? p_f : p_v);
            int bars = (int)(g_prim_mid - b0);
            CHECK("relaxed entry before the draw", g_rp.ad_relaxed);
            CHECK("pre-fragment barrier does not double-count g_ad_wr", g_ad_wr == wr0);
            if (k == 0 || k == 3) {
                CHECK("vertex read of an earlier target: one barrier", bars == 1 && g_rpw_bar == rb0 + 1);
                ad_draw(p_v);
                CHECK("a second draw needs none", g_prim_mid == b0 + 1);
                // Sampling a view of the open pass's own attachment after g_rpw cleared must not re-trigger barriers.
                S.tex[0][0] = 13;   // pool-relative handle 13 -> host tid 77 (other_view)
                ad_draw(p_v);
                CHECK("open pass's own attachment does not re-trigger barrier", g_prim_mid == b0 + 1);
            } else {
                CHECK("fragment read or unwritten texture: no vertex barrier", bars == 0 && g_rpw_bar == rb0);
                if (k == 2) CHECK("unwritten texture tid cached in g_rpw_seen", g_rpw_nseen == 1 && g_rpw_seen[0] == 76);
            }
            if (k != 3) CHECK("open pass's own store is not in g_rpw before rp_end", !rpw_has((__bridge void *)other));
            rp_end();
            CHECK("rp_end notes the pass's store in g_rpw", rpw_has((__bridge void *)other));
        }
        // Pass 20 (relaxed): overflowing g_rpw_all fast path fires one barrier and clears g_rpw_all.
        rpw_clear();
        for (int i = 0; i <= RPW_MAX; i++) rpw_add((void *)(uintptr_t)(0x1000 + i));
        CHECK("an overflowing set covers every texture", g_rpw_all && rpw_has((void *)(uintptr_t)1));
        ad_clear(); g_prim_pend = 0; g_rp_wrote_buf = 0; g_last_end_relaxed = 1; g_game_barrier = 0x12;
        g_stat_pass++; g_enc = enc_r_begin_pass_ex(n, 0, 1u);
        S.tex[0][0] = 12;
        uint64_t b0 = g_prim_mid, rb0 = g_rpw_bar;
        ad_draw(p_v);
        CHECK("g_rpw_all triggers pre-fragment barrier and clears g_rpw", g_prim_mid == b0 + 1 && g_rpw_bar == rb0 + 1 && !g_rpw_all && g_rpw_n == 0);
        rp_end();
        S.tex[0][0] = saved0; S.tex[1][0] = saved1;
    }

    mtl_sub_commit();
    CHECK("Q0 commit preserves g_rpw without setting g_rpw_all", !g_rpw_all && g_rpw_n > 0);
    rpw_clear();

    // Pass 21: rp_end() / sub_flush_passes() reset the entire open-pass state struct (g_rp),
    // and sub_quiesce_encoders(0) closes an open copy encoder via enc_close_blit().
    {
        mtl_sub_begin();
        g_stat_pass++;
        g_enc = enc_r_begin_pass_ex(p1, 0, 1u);
        g_rp.mode = 1; g_rp.mesh_table = 1; g_rp.geo_nocolor = 1; g_rp.dual_c0 = 1;
        g_rp.rt_merged = 1; g_rp.rt_sub = 1; g_rp.rt_sub_ever = 1;
        g_rp.sm_pass = 1; g_rp.sm_lo = 1; g_rp.sm_hi = 3; g_rp.sm_cur = 2; g_rp.sm_applied = 1;
        g_rp.fsp_pass = 1; g_rp.fsp_n = 2; g_rp.fsp_phys = 1; g_rp.fsp_layer[0] = 3;
        g_rp.vis = 2; g_rp.has_vis = 1; g_rp.ad_flushed = 1; g_rp.draw_copy_ib = 0x1000;
        g_rp.vbar = 1; g_rp.order = 3; g_rp.late_res = 1; g_rp.vdraws = 3;
        sub_flush_passes();
        uint8_t rp_or = 0;
        for (size_t i = 0; i < sizeof g_rp; i++) rp_or |= ((const uint8_t *)&g_rp)[i];
        CHECK("sub_flush_passes closes g_enc and zeros all of g_rp", g_enc == nil && g_ad_pd == nil && rp_or == 0);
        (void)blit_open();
        CHECK("blit_open creates g_blit", g_blit != nil);
        sub_quiesce_encoders(0);
        CHECK("sub_quiesce_encoders closes g_blit", g_blit == nil);
        mtl_sub_commit();
    }

    // Pass 22 (relaxed): single-handle NVN_RB_TEXU resolves through a CPU-readable UBO so non-aliased
    // handles skip mid-pass flushes, aliased handles trigger named flushes, and unbound UBOs stay conservative.
    {
        uint8_t *ubo_mem = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        CHECK("Pass 22 UBO memory maps", ubo_mem != MAP_FAILED);
        if (ubo_mem != MAP_FAILED) {
            mtl_pool_add(ubo_mem, 4096);
            reg_view(64 + 14, own);
            reg_view(64 + 15, t2_view);
            NvProg *p_texu = [NvProg new]; NvShader *fs_texu = [NvShader new]; fs_texu->stage = 1;
            fs_texu->rf.nb = 1;
            fs_texu->rf.b[0].kind = NVN_RB_TEXU; fs_texu->rf.b[0].reg = 0; fs_texu->rf.b[0].off = 0; fs_texu->rf.b[0].n = 0;
            p_texu->sh[1] = fs_texu;

            mtl_sub_begin();
            g_pc_rep_tp = pc_tp();
            g_last_end_relaxed = 1; g_game_barrier = 0;
            S.tex_base = 64;
            S.ubo[1][0].addr = (uint64_t)(uintptr_t)ubo_mem; S.ubo[1][0].size = 256;

            // (a) Handle points to own (not on dirty heap): no mid-pass flush.
            *(uint64_t *)ubo_mem = 14ull;
            ad_clear(); ad_note(d1, 1u);
            g_stat_pass++; g_enc = enc_r_begin_pass(d_own);
            uint64_t mid0 = g_ad_mid, midbl0 = g_ad_mid_bl;
            ad_draw(p_texu);
            CHECK("Single-handle NVN_RB_TEXU to non-aliased texture skips mid-pass flush",
                  g_ad_mid == mid0 && g_ad_mid_bl == midbl0 && g_rp.ad_flushed == 0);
            rp_end();

            // (b) Handle points to t2_view (aliased on dirty heap): named mid-pass flush.
            *(uint64_t *)ubo_mem = 15ull;
            ad_clear(); ad_note(d1, 1u);
            g_stat_pass++; g_enc = enc_r_begin_pass(d_own);
            mid0 = g_ad_mid; midbl0 = g_ad_mid_bl;
            ad_draw(p_texu);
            CHECK("Single-handle NVN_RB_TEXU to aliased texture triggers named mid-pass flush",
                  g_ad_mid == mid0 + 1 && g_ad_mid_bl == midbl0 && g_rp.ad_flushed == 1);
            rp_end();

            // (c) Unbound UBO: conservative unnamed mid-pass flush.
            S.ubo[1][0].addr = 0; S.ubo[1][0].size = 0;
            ad_clear(); ad_note(d1, 1u);
            g_stat_pass++; g_enc = enc_r_begin_pass(d_own);
            mid0 = g_ad_mid; midbl0 = g_ad_mid_bl;
            ad_draw(p_texu);
            CHECK("Single-handle NVN_RB_TEXU with unbound UBO triggers conservative unnamed mid-pass flush",
                  g_ad_mid == mid0 && g_ad_mid_bl == midbl0 + 1 && g_rp.ad_flushed == 1);
            rp_end();

            mtl_sub_commit();
            mtl_pool_del(ubo_mem);
            munmap(ubo_mem, 4096);
        }
    }

    mtl_finish();
    atomic_fetch_sub(&g_image_heap_n, 1);

    printf("t_alias_scope (game): %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
