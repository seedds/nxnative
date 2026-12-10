// Conservative rasterization (SetConservativeRasterEnable, SetConservativeRasterDilate): Metal has none on Apple GPUs. A triangle draw (a list, strip or fan) made with it on is
// drawn with the vertex shader's conservative entry (dmsh_pull.py <entry>_cr, in the pulling library) in place of its vertex function, 3 vertices a triangle in place of its count:
// each vertex finds its triangle's three vertices from its vertex ID and the conservative block (cr_block: the primitive, the count, the first or base vertex, the index buffer, read
// on the GPU, and the restart index), runs the shader for all three and moves its corner outward, where the triangle's edges meet once each has moved half a pixel's extent along
// its normal plus the dilation (at most 0.75 pixels), its outputs the triangle's at that point. So every pixel the triangle touches is covered, as on Maxwell, and what the
// fragment shader gets inside the triangle is unchanged. It is the game's draw itself, in its render pass, with its fragment shader, blending, depth, stencil and culling (the
// expanded triangle keeps its facing). A deferred pass (defer_take) copies the draw and the state, and its replay comes back here. Indirect arguments are read on the CPU, as the
// wide-line path reads them (geo_indirect_args). A list's restart index drops the triangle it touches; a strip or fan with restart on is drawn as it is.
// Drawn as it is, with a [RED] line naming the reason: a vertex shader without a conservative entry (no pulling library, or one built before it), a strip or fan with restart.
// Programs with a geometry or tessellation stage, transform feedback and line polygon mode are left to their own paths. DM_NVN_CONSERVATIVE=0 draws every triangle as
// it is. Pokémon Scarlet's Switch 2 program turns it on as an area loads, but the draws it makes then have no vertices (rendering.md, "Conservative rasterization drawn by the
// vertex shader"). Tested on the GPU by t_conserv.m.
typedef struct { uint64_t ib; float vp[2]; float dilate; uint32_t prim, count; int32_t base; uint32_t isz, restart, ri, pad; } cr_block;   // dmsh_pull.py dm_conserv
_Static_assert(sizeof(cr_block) == 48, "cr_block: dmsh_pull.py dm_conserv's layout");
typedef struct { int on, miss; uint64_t block; uint32_t count, instances; } cr_state;   // count: the vertices of the expanded triangles
static cr_state g_cr;
static nvn_hmap g_pso_cr = {.klen = sizeof(pso_key)}, g_pso_cr_fail = {.klen = sizeof(pso_key)};   // conservative pipelines by key, and the keys that failed (submit thread)
static uint64_t g_cr_draws, g_cr_triangles;
static int cr_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_CONSERVATIVE"); v = !(e && !strcmp(e, "0")); } return v; }
static int cr_wanted(NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    int prim = dw ? dw->prim : di->prim;
    return S.conserv && (prim == 4 || prim == 5 || prim == 6) && pr && pr->sh[0] && !pr->sh[2] && !pr->sh[3] && !pr->sh[4] && !S.rast_discard && !S.tf_on &&
           S.poly.mode != NVN_POLYGON_MODE_LINE && cr_on();   // the polygon mode left at 0 (POINT) is drawn filled, as the host draws it elsewhere
}
// The draw's pipeline with the vertex shader's conservative entry and no vertex descriptor (as a pulling pipeline), and the fragment function and attachment map a merged pass
// gives it (g_pso_lmap, g_pso_fsfn, as pso_get); built on first need, then kept
static id<MTLRenderPipelineState> cr_pso(NvProg *pr) {
    NvShader *vs = pr->sh[0], *fs = pr->sh[1];
    if (!vs || !vs->crfn) return nil;
    pso_key k; pso_key_fill(&k, vs, fs, g_pass.cfmt, g_pass.dfmt, g_pass.sfmt, g_pass.samples, g_pso_lmap != NULL);
    memset(k.attr, 0, sizeof k.attr); memset(k.attr_hi, 0, sizeof k.attr_hi); memset(k.stream, 0, sizeof k.stream);   // the pipeline pulls its streams: no vertex layout in it
    if (g_pso_lmap) { memcpy(k.lmap, g_pso_lmap, 8); k.fsfn = (__bridge void *)g_pso_fsfn; }
    id<MTLRenderPipelineState> h = hm_get_id(&g_pso_cr, &k);
    if (h || hm_get_id(&g_pso_cr_fail, &k)) return h;
    MTLRenderPipelineDescriptor *d = pso_desc(&k, vs, fs, g_pso_fsfn, g_pso_lmap != NULL);
    d.vertexFunction = vs->crfn; d.vertexDescriptor = [MTLVertexDescriptor vertexDescriptor];
    NSError *e = nil; id<MTLRenderPipelineState> ps = pso_build(d, !k.border, &e);
    if (!ps) { hm_put_id(&g_pso_cr_fail, &k, NSNull.null); MLOG("[RED] conservative pipeline (vertex %s fragment %s): %s", vs->key, fs ? fs->key : "-", e.localizedDescription.UTF8String); return nil; }
    hm_put_id(&g_pso_cr, &k, ps);
    return ps;
}
// 1: drawn (or nothing to draw); 0: the caller draws the triangles as they are
static int cr_draw(NvProg *pr, const p_draw *dw0, const p_draw_idx *di0) {
    NvShader *vs = pr->sh[0];
    static int red;
    #define CR_NO(why) do { if (red++ < 6) MLOG("[RED] conservative triangles (vertex %s) drawn as they are: %s", vs->key, why); return 0; } while (0)
    (void)pull_fn(vs); if (!vs->crfn) CR_NO("its vertex shader has no conservative entry (pulling library)");
    if ((dw0 && dw0->mdi_cnt && !mdi_live(dw0->mdi_cnt, dw0->mdi_i)) || (di0 && di0->mdi_cnt && !mdi_live(di0->mdi_cnt, di0->mdi_i))) return 1;   // past a multi-draw's count
    p_draw dwl = dw0 ? *dw0 : (p_draw){0}; p_draw_idx dil = di0 ? *di0 : (p_draw_idx){0};   // an indirect draw's arguments go into these copies
    const p_draw *dw = dw0 ? &dwl : NULL; const p_draw_idx *di = di0 ? &dil : NULL;
    if (di && (di->itype < 0 || di->itype > 2)) CR_NO("index type");
    if (dw ? dw->ind : di->ind) {
        int drained = 0, r = geo_indirect_args(dw ? &dwl : NULL, di ? &dil : NULL, &drained, "conservative triangles");
        if (r < 0) CR_NO("indirect arguments");
        if (!r) return 1;
    }
    int prim = dw ? dw->prim : di->prim, count = dw ? dw->count : di->count, restart = di && S.restart.on;
    if (prim != 4 && restart) CR_NO("a strip or fan with primitive restart");
    uint64_t ntri = prim == 4 ? (uint64_t)(count / 3) : count < 3 ? 0 : (uint64_t)count - 2;
    if (!ntri || (dw ? dw->instances : di->instances) < 1) return 1;
    if (ntri > (UINT32_MAX - 3) / 3) CR_NO("too many triangles");
    uint32_t isz = di ? 1u << di->itype : 0; uint64_t ib = 0;
    if (di) { void *mb; uint64_t mo; if (!mtl_gpu_addr(di->ibuf, (uint64_t)count * isz, &mb, &mo, &ib)) CR_NO("index buffer not in GPU memory"); }
    NSUInteger vw, vh; bare_dims(&vw, &vh);
    id<MTLBuffer> bb; size_t bo = arena_alloc(sizeof(cr_block), &bb);
    cr_block cb = {ib, {S.has_vp ? fabsf(S.vp[0][2]) * 0.5f : vw * 0.5f, S.has_vp ? fabsf(S.vp[0][3]) * 0.5f : vh * 0.5f}, S.conserv_dilate, (uint32_t)prim, (uint32_t)count,
                   di ? di->base_vertex : dw->first, isz, (uint32_t)restart, S.restart.index & (isz == 1 ? UINT8_MAX : isz == 2 ? UINT16_MAX : UINT32_MAX), 0};
    memcpy((uint8_t *)bb.contents + bo, &cb, sizeof cb);
    g_cr = (cr_state){.on = 1, .block = bb.gpuAddress + bo, .count = (uint32_t)(ntri * 3), .instances = (uint32_t)(dw ? dw->instances : di->instances)};
    draw(dw, di);   // the game's draw, with the expanded triangles' pipeline and count (draw_: g_cr)
    int miss = g_cr.miss; memset(&g_cr, 0, sizeof g_cr);
    if (miss) CR_NO("no conservative pipeline");
    g_cr_draws++; g_cr_triangles += ntri;
    static int once; if (once++ < 3) MLOG("conservative triangles: dilation %.2f (vertex %s, fragment %s), %llu triangles drawn expanded%s", S.conserv_dilate, vs->key,
                                          pr->sh[1] ? pr->sh[1]->key : "-", (unsigned long long)ntri, di ? ", indexed" : "");
    if (g_cr_draws == 30 || g_cr_draws == 300 || g_cr_draws % 3000 == 0)
        MLOG("conservative triangles up to frame %llu: %llu draws, %llu triangles drawn expanded", (unsigned long long)atomic_load(&g_cur_frame), (unsigned long long)g_cr_draws,
             (unsigned long long)g_cr_triangles);
    return 1;
    #undef CR_NO
}
// At the draw's encode, in its pass: the expanded triangles' draw
static void cr_encode(id<MTLRenderCommandEncoder> en_) {
    id<MTL4RenderCommandEncoder> en = (id<MTL4RenderCommandEncoder>)en_;
    enc_r_vbuf(en, 15, g_cr.block); enc_r_draw_instanced(en, MTLPrimitiveTypeTriangle, 0, g_cr.count, g_cr.instances, (uint32_t)g_draw_binst);
}
