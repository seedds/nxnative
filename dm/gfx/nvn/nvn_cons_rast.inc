// Conservative rasterization (SetConservativeRasterEnable / SetConservativeRasterDilate): Metal has no native conservative rasterizer. When enabled on a filled polygon draw
// (triangles, strips, fans, quads or quad strips), the draw runs in its own render pass with the vertex shader's conservative-raster entry (dmsh_pull.py <entry>_cr, in the
// pulling library) and 3 vertices per triangle: each vertex reads its triangle's three vertex IDs from the draw block (cr_block), evaluates the shader for all three corners,
// shifts each triangle edge outward in screen space by (0.5 + dilate) * (|nx| + |ny|) pixels (the L-infinity Minkowski sum with the dilated pixel box, Maxwell /
// GL_NV_conservative_raster_dilate semantics), intersects adjacent shifted edges with an 8*r miter cap, computes exact screen-space affine depth clamped to
// [min(0, zmin), max(1, zmax)], and keeps each corner's positive w and original varyings so interpolated varyings stay inside the triangle's convex hull. Winding, face
// culling, polygon offset, depth clamp, blending, MSAA and gl_PrimitiveID are preserved.
// Indexed strips, fans, lists or quads that actually contain a primitive-restart index are expanded on the CPU into a triangle list in the frame arena so sub-strip winding
// parity and fan hubs reset cleanly at each restart; draws without restarts read the game's index buffer directly on the GPU. Programs with geometry/tessellation stages,
// non-fill polygon modes, transform feedback or shaders without a pulling library fall back to normal rasterization (with a [RED] line when a pulling entry is missing).
// Tested on the GPU by t_cons_rast.m.
typedef struct { uint64_t ib; float vp[2]; float dilate; uint32_t prim, count; int32_t base; uint32_t isz, restart, ri, pad0; } cr_block;   // dmsh_pull.py dm_cr_draw
_Static_assert(sizeof(cr_block) == 48, "cr_block: dmsh_pull.py dm_cr_draw's layout");
typedef struct { int on, miss; uint64_t block; uint32_t count, instances; } cr_state;   // count: 3 * triangle count
static cr_state g_cr;
static nvn_hmap g_pso_cr = {.klen = sizeof(pso_key)}, g_pso_cr_fail = {.klen = sizeof(pso_key)};   // conservative-raster pipelines by key, and keys that failed (submit thread)
static uint64_t g_cr_draws, g_cr_tris;
static int cr_wanted(NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    int prim = dw ? dw->prim : di->prim;
    return S.cons_rast_en && prim >= 4 && prim <= 8 && pr && pr->sh[0] && !pr->sh[2] && !pr->sh[3] && !pr->sh[4]
        && S.poly.mode == NVN_POLYGON_MODE_FILL && S.poly.cull != NVN_FACE_FRONT_AND_BACK && !S.rast_discard && !S.tf_on;
}
// The draw's pipeline with the vertex shader's conservative-raster entry and no vertex descriptor (pulling pipeline), preserving merged-pass attachment maps and fragment state.
static id<MTLRenderPipelineState> cr_pso(NvProg *pr) {
    NvShader *vs = pr->sh[0], *fs = pr->sh[1];
    if (!vs || !vs->crfn) return nil;
    pso_key k; pso_key_fill(&k, vs, fs, g_pass.cfmt, g_pass.dfmt, g_pass.sfmt, g_pass.samples, g_pso_lmap != NULL);
    memset(k.attr, 0, sizeof k.attr); memset(k.attr_hi, 0, sizeof k.attr_hi); memset(k.stream, 0, sizeof k.stream);   // pulls its streams: no vertex layout in the pipeline
    if (g_pso_lmap) { memcpy(k.lmap, g_pso_lmap, 8); k.fsfn = (__bridge void *)g_pso_fsfn; }
    id<MTLRenderPipelineState> h = hm_get_id(&g_pso_cr, &k);
    if (h || hm_get_id(&g_pso_cr_fail, &k)) return h;
    MTLRenderPipelineDescriptor *d = pso_desc(&k, vs, fs, g_pso_fsfn, g_pso_lmap != NULL);
    d.vertexFunction = vs->crfn; d.vertexDescriptor = [MTLVertexDescriptor vertexDescriptor];
    NSError *e = nil; id<MTLRenderPipelineState> ps = pso_build(d, !k.border, &e);
    if (!ps) { hm_put_id(&g_pso_cr_fail, &k, NSNull.null); MLOG("[RED] conservative-raster pipeline (vertex %s fragment %s): %s", vs->key, fs ? fs->key : "-", e.localizedDescription.UTF8String); return nil; }
    hm_put_id(&g_pso_cr, &k, ps);
    return ps;
}
// Expand an indexed triangle strip (5) or quad strip (8) with primitive restarts into a uint32 triangle list, resetting strip parity / pairs at each restart index.
static uint32_t cr_expand_strip(uint32_t *out, const uint8_t *src, uint32_t count, unsigned isz, int prim, uint32_t ri) {
    uint32_t used = 0, have = 0, v0 = 0, v1 = 0, v2 = 0;
    for (uint32_t i = 0; i < count; i++) {
        uint32_t idx = isz == 1 ? src[i] : isz == 2 ? ((const uint16_t *)(const void *)src)[i] : ((const uint32_t *)(const void *)src)[i];
        if (idx == ri) { have = 0; continue; }
        if (prim == 5) {
            if (have >= 2) {
                int odd = (have & 1u) != 0u;
                out[used++] = v0; out[used++] = odd ? idx : v1; out[used++] = odd ? v1 : idx;
            }
            v0 = v1; v1 = idx; have++;
        } else {
            if (have == 0) v0 = idx;
            else if (have == 1) v1 = idx;
            else if (have == 2) v2 = idx;
            else {
                out[used++] = v0; out[used++] = v1; out[used++] = idx;
                out[used++] = v0; out[used++] = idx; out[used++] = v2;
                v0 = v2; v1 = idx; have = 2; continue;
            }
            have++;
        }
    }
    return used;
}
// 1: drawn (or nothing to draw); 0: caller falls back to normal rasterization
static int cr_draw(NvProg *pr, const p_draw *dw0, const p_draw_idx *di0) {
    NvShader *vs = pr->sh[0];
    static int red;
    #define CR_NO(why) do { if (red++ < 6) MLOG("[RED] conservative raster (dilate %.2f, vertex %s) drawn without expansion: %s", S.cons_rast_dilate, vs->key, why); return 0; } while (0)
    (void)pull_fn(vs); if (!vs->crfn) CR_NO("its vertex shader has no conservative-raster entry (pulling library)");
    if ((dw0 && dw0->mdi_cnt && !mdi_live(dw0->mdi_cnt, dw0->mdi_i)) || (di0 && di0->mdi_cnt && !mdi_live(di0->mdi_cnt, di0->mdi_i))) return 1;
    p_draw dwl = dw0 ? *dw0 : (p_draw){0}; p_draw_idx dil = di0 ? *di0 : (p_draw_idx){0};
    const p_draw *dw = dw0 ? &dwl : NULL; const p_draw_idx *di = di0 ? &dil : NULL;
    if (di && (di->itype < 0 || di->itype > 2)) CR_NO("index type");
    if (dw ? dw->ind : di->ind) {
        int drained = 0, r = geo_indirect_args(dw ? &dwl : NULL, di ? &dil : NULL, &drained, "conservative raster");
        if (r < 0) CR_NO("indirect arguments");
        if (!r) return 1;
    }
    int prim = dw ? dw->prim : di->prim, count = dw ? dw->count : di->count;
    uint32_t isz = di ? 1u << di->itype : 0u;
    uint32_t ri = S.restart.index & (isz == 1 ? UINT8_MAX : isz == 2 ? UINT16_MAX : UINT32_MAX);
    int restart = di && S.restart.on && (isz == 4 || S.restart.index <= ri);
    int instances = dw ? dw->instances : di->instances;
    if (count < 3 || instances < 1) return 1;
    uint64_t ib = 0;
    if (di && restart) {
        const uint8_t *src = index_cpu_view_(di, 1);
        if (src && tri_restart_present(di, src, (int)isz, ri)) {
            uint64_t max_tri = prim == 4 ? (uint64_t)count / 3 : prim == 7 ? ((uint64_t)count / 4) * 2 : prim == 8 ? (((uint64_t)count - 2) / 2) * 2 : (uint64_t)count - 2;
            if (max_tri > (UINT32_MAX - 3) / 3) CR_NO("too many triangles");
            if (!max_tri) return 1;
            __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(((size_t)max_tri * 12 + 15) & ~(size_t)15, &ab); (void)ab;
            uint32_t out_n = (prim == 5 || prim == 8) ? cr_expand_strip((uint32_t *)(void *)at.cpu, src, (uint32_t)count, isz, prim, ri)
                                                      : nvn_expand_primitive((uint32_t *)(void *)at.cpu, src, (uint32_t)count, isz, (unsigned)prim, 1, ri);
            if (!out_n) return 1;
            ib = at.gpu; prim = 4; count = (int)out_n; isz = 4; restart = 0;
        } else if (!src && (prim == 5 || prim == 6 || prim == 8)) {
            CR_NO("GPU-written indexed strip/fan with primitive restart");
        }
    }
    uint64_t ntri = prim == 4 ? (uint64_t)count / 3 : (prim == 5 || prim == 6) ? (count >= 3 ? (uint64_t)count - 2 : 0)
                  : prim == 7 ? ((uint64_t)count / 4) * 2 : (count >= 4 ? (((uint64_t)count - 2) / 2) * 2 : 0);
    if (!ntri) return 1;
    if (ntri > (UINT32_MAX - 3) / 3) CR_NO("too many triangles");
    if (di && !ib) { void *mb; uint64_t mo; if (!mtl_gpu_addr(di->ibuf, (uint64_t)count * isz, &mb, &mo, &ib)) CR_NO("index buffer not in GPU memory"); }
    NSUInteger vw, vh; bare_dims(&vw, &vh);
    id<MTLBuffer> bb; size_t bo = arena_alloc(sizeof(cr_block), &bb);
    cr_block cb = {ib, {S.has_vp ? fabsf(S.vp[0][2]) * 0.5f : vw * 0.5f, S.has_vp ? fabsf(S.vp[0][3]) * 0.5f : vh * 0.5f},
                   S.cons_rast_dilate, (uint32_t)prim, (uint32_t)count, di ? di->base_vertex : dw->first, isz, (uint32_t)restart, ri, 0};
    memcpy((uint8_t *)bb.contents + bo, &cb, sizeof cb);
    g_cr = (cr_state){.on = 1, .block = bb.gpuAddress + bo, .count = (uint32_t)(ntri * 3), .instances = (uint32_t)instances};
    draw(dw, di);
    int miss = g_cr.miss; memset(&g_cr, 0, sizeof g_cr);
    if (miss) CR_NO("no conservative-raster pipeline");
    g_cr_draws++; g_cr_tris += ntri;
    static int once; if (once++ < 3) MLOG("conservative raster: dilate %.2f (vertex %s, fragment %s), %llu triangles%s", S.cons_rast_dilate, vs->key, pr->sh[1] ? pr->sh[1]->key : "-",
                                          (unsigned long long)ntri, di ? ", indexed" : "");
    if (g_cr_draws == 30 || g_cr_draws == 300 || g_cr_draws % 3000 == 0)
        MLOG("conservative raster up to frame %llu: %llu draws, %llu triangles", (unsigned long long)atomic_load(&g_cur_frame), (unsigned long long)g_cr_draws, (unsigned long long)g_cr_tris);
    return 1;
    #undef CR_NO
}
static void cr_encode(id<MTLRenderCommandEncoder> en_) {
    id<MTL4RenderCommandEncoder> en = (id<MTL4RenderCommandEncoder>)en_;
    enc_r_vbuf(en, 15, g_cr.block); enc_r_draw_instanced(en, MTLPrimitiveTypeTriangle, 0, g_cr.count, g_cr.instances, (uint32_t)g_draw_binst);
}
