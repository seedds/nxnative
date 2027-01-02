// Indirect draw expansion, GPU-written 8-bit indices, primitive restart, and indirect-count multi-draws (included by nvn_mtl.m).
// ---------- Indirect draws Metal cannot take as they are ----------
// Quads and triangle fans (DrawArraysIndirect), and indexed quads / fans / 8-bit indices (DrawElementsIndirect). The {count, instances, first, ...} record is usually written by the GPU earlier
// in the frame (Hyrule Warriors: Age of Calamity draws GPU-driven effects as indirect quads in its first battle), so the CPU cannot expand it at replay. A compute pass converts each record into
// MTLDrawIndexedPrimitivesIndirectArguments in the frame arena, and the draw becomes an indexed indirect draw: arrays index the shared g_quad_ib / g_fan_ib with first as the base vertex,
// indexed ones are expanded into a 32-bit list of at most IXC_CAP indices. The compute pass cannot run inside a render pass. When the first such draw is met, ixc_run converts it and every
// such draw after it up to the next buffer write outside a render pass (copy, update / fill, texture → buffer, dispatch: they bump g_wr_epoch), so each record is read after its last writer
// and the later draws find their conversion. Only a draw met inside an open render pass with no conversion yet splits that pass.
#define IXC_MAX 128
#define IXC_CAP (3 * 16384)
typedef struct { uint64_t ind, ibuf; int32_t prim, itype; uint64_t args, ixb; uint32_t ixlen; } ixc_ent;   // args 0: the record could not be converted
static ixc_ent g_ixc[IXC_MAX]; static int g_ixc_n; static uint64_t g_ixc_epoch, g_ixc_sub, g_ixc_runs, g_ixc_splits, g_ixc_wr = ~0ull;
// The kernels: dm/gfx/msl/ixc.metal
static int ixc_wanted(const p_draw *dw, const p_draw_idx *di) {
    if (dw) return dw->ind && (dw->prim == 6 || dw->prim == 7);
    return di->ind && di->prim != 8 && (di->prim == 6 || di->prim == 7 || di->itype == 0) && !big_ind_should_resolve(di->ibuf);
}
static const ixc_ent *ixc_find(const p_draw *dw, const p_draw_idx *di) {
    if (g_ixc_epoch != g_wr_epoch || g_ixc_sub != g_sub_serial) return NULL;
    uint64_t ind = dw ? dw->ind : di->ind, ib = dw ? 0 : di->ibuf; int prim = dw ? dw->prim : di->prim, it = dw ? -1 : di->itype;
    for (int i = 0; i < g_ixc_n; i++) if (g_ixc[i].ind == ind && g_ixc[i].ibuf == ib && g_ixc[i].prim == prim && g_ixc[i].itype == it) return &g_ixc[i];
    return NULL;
}
static void ixc_take(const p_draw *dw, const p_draw_idx *di) {
    if (g_ixc_n < IXC_MAX && !ixc_find(dw, di)) g_ixc[g_ixc_n++] = (ixc_ent){dw ? dw->ind : di->ind, dw ? 0 : di->ibuf, dw ? dw->prim : di->prim, dw ? -1 : di->itype, 0, 0, 0};
}
static void ixc_run(const p_draw *dw, const p_draw_idx *di) {
    static id<MTLComputePipelineState> ps[2]; static id<MTL4ArgumentTable> at; static int failed;
    if (failed) return;
    if (!at) { NSError *e = nil; id<MTLLibrary> lib = host_lib("ixc", &e);
        for (int k = 0; k < 2 && lib; k++) { id<MTLFunction> f = [lib newFunctionWithName:k ? @"ixc_expand" : @"ixc_arrays"]; ps[k] = f ? dev_cps(f, &e) : nil; }
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxBufferBindCount = 1; at = ps[0] && ps[1] ? rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]) : nil;
        if (!at) { failed = 1; MLOG("[RED] indirect draw conversion: cannot create the compute pipeline %s (indirect draws of quads / fans / 8-bit indices are skipped)", e.localizedDescription.UTF8String); return; } }
    if (g_ixc_epoch != g_wr_epoch || g_ixc_sub != g_sub_serial || g_ixc_n > IXC_MAX - 8) { g_ixc_n = 0; g_ixc_epoch = g_wr_epoch; g_ixc_sub = g_sub_serial; g_ixc_wr = ~0ull; }
    int n0 = g_ixc_n; ixc_take(dw, di);
    if (g_exec_next && g_ret_n <= 8) {   // Later draws in replay order (current list → callers → the rest of this submission), up to the next buffer write
        op_cursor cur = {.p = g_exec_next, .ret_n = g_ret_n}; memcpy(cur.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
        const uint8_t *q; op_hdr h; const void *a;
        for (int guard = 0; guard < 200000 && g_ixc_n < IXC_MAX && op_next(&cur, &q, &h, &a); guard++) {
            if (h.op == OP_DISPATCH || h.op == OP_RT_DISPATCH || h.op == OP_AS_BUILD || h.op == OP_AS_COPY || h.op == OP_COPY_B2B || h.op == OP_UPDATE_UB || h.op == OP_CLEAR_BUF || h.op == OP_COPY_T2B) break;
            p_draw dt; p_draw_idx it; const p_draw *d = h.op == OP_DRAW ? draw_rec(a, h.size, &dt) : NULL; const p_draw_idx *x = h.op == OP_DRAW_IDX ? draw_idx_rec(a, h.size, &it) : NULL;
            if (d && ixc_wanted(d, NULL)) ixc_take(d, NULL);
            else if (x && ixc_wanted(NULL, x)) ixc_take(NULL, x);
        }
    }
    if (g_enc) { g_ixc_splits++; PD("M %llu indirect draw conversion: render pass split here", g_stat_pass); rp_end(); }
    enc_close_blit();
    int n = g_ixc_n - n0, na = 0; if (n <= 0) return;
    if (__builtin_expect(big_or_vspan_pending(), 0)) {
        for (int i = 0; i < n; i++) if (g_ixc[n0 + i].itype >= 0) big_prepare_addr(g_ixc[n0 + i].ibuf, "indirect index buffer (ixc)");
    }
    typedef struct { uint64_t rec, args; uint32_t prim, cap; } ajob;
    typedef struct { uint64_t rec, ib, out, args; uint32_t prim, isz, ilen, cap; } ejob;
    id<MTLBuffer> ab; size_t ao = arena_alloc((size_t)n * (32 + sizeof(ajob)), &ab); uint64_t ag = ab.gpuAddress + ao;   // n argument records (32 bytes apart), then the arrays jobs
    ajob *aj = (ajob *)((uint8_t *)ab.contents + ao + (size_t)n * 32);
    id<MTL4ComputeCommandEncoder> ce = enc_c_begin(); [ce setArgumentTable:at];
    for (int i = 0; i < n; i++) {
        ixc_ent *e = &g_ixc[n0 + i]; uint64_t rec, ib = 0; void *mb; uint64_t mo; e->args = 0;
        if (!mtl_gpu_addr(e->ind, e->itype < 0 ? 16 : 20, &mb, &mo, &rec)) continue;
        if (e->itype < 0) {   // DrawArraysIndirect quads / fans: the shared index buffers, one thread per record
            if (e->prim == 7) quad_ib_make(); else fan_ib_make();
            e->ixb = e->prim == 7 ? g_quad_gpu : g_fan_gpu; e->ixlen = (uint32_t)(e->prim == 7 ? g_quad_ib.length : g_fan_ib.length);
            aj[na++] = (ajob){rec, ag + 32 * (uint64_t)i, (uint32_t)e->prim, e->ixlen / 4}; e->args = ag + 32 * (uint64_t)i;
        } else {   // DrawElementsIndirect: expanded into a 32-bit list, one thread per output index
            if (!mtl_gpu_addr_why(e->ibuf, MTL_LEN_UNKNOWN, &mb, &mo, &ib, "indirect index buffer (ixc)")) continue;
            id<MTLBuffer> ob; size_t oo = arena_alloc(IXC_CAP * 4 + sizeof(ejob), &ob);
            ejob *j = (ejob *)((uint8_t *)ob.contents + oo + IXC_CAP * 4);
            *j = (ejob){rec, ib, ob.gpuAddress + oo, ag + 32 * (uint64_t)i, (uint32_t)e->prim, e->itype == 0 ? 1u : e->itype == 1 ? 2u : 4u, (uint32_t)MIN(((__bridge id<MTLBuffer>)mb).length - mo, 0xffffffffull), IXC_CAP};
            at_addr(at, ob.gpuAddress + oo + IXC_CAP * 4, 0, "index conversion table slot", 0); [ce setComputePipelineState:ps[1]];
            enc_c_dispatch(ce, MTLSizeMake(IXC_CAP / 64, 1, 1), MTLSizeMake(64, 1, 1));
            e->ixb = ob.gpuAddress + oo; e->ixlen = IXC_CAP * 4; e->args = ag + 32 * (uint64_t)i;
            { static int once; if (!once++) MLOG("indirect indexed draw (primitive %d, %d-byte indices) expanded to 32-bit indices on the GPU, at most %d", e->prim, e->itype == 0 ? 1 : e->itype == 1 ? 2 : 4, IXC_CAP); }
        }
    }
    if (na) { at_addr(at, ag + (uint64_t)n * 32, 0, "index conversion table slot", 0); [ce setComputePipelineState:ps[0]]; enc_c_dispatch(ce, MTLSizeMake((NSUInteger)na, 1, 1), MTLSizeMake(1, 1, 1)); }
    enc_c_end(ce);
    args_dirty_all();
    if (g_ixc_wr == ~0ull) g_ixc_wr = g_vbuf_write_epoch;
    if (!g_ixc_runs++) MLOG("indirect draw conversion: first time, %d draws (records for quads / fans / 8-bit indices become indexed indirect arguments in a compute pass before the render pass)", n);
    else if (g_ixc_runs % 3600 == 0) MLOG("indirect draw conversion: %llu times, render pass split %llu times", (unsigned long long)g_ixc_runs, (unsigned long long)g_ixc_splits);
    // DM_NVN_IXCLOG=<n>: logs the first n conversions (record → arguments) once the GPU has run them
    static int lg = -1; if (lg < 0) { const char *v = getenv("DM_NVN_IXCLOG"); lg = v ? atoi(v) : 0; }
    for (int i = 0; i < n && lg > 0; i++) { const ixc_ent *e = &g_ixc[n0 + i]; if (!e->args) continue; lg--;
        const uint32_t *src = (const uint32_t *)(uintptr_t)e->ind, *arg = (const uint32_t *)((const uint8_t *)ab.contents + ao + 32 * (size_t)i);
        int prim = e->prim, it = e->itype; unsigned long long fr = (unsigned long long)atomic_load(&g_cur_frame), pass = g_stat_pass, splits = g_ixc_splits; id<MTLBuffer> keep = ab;
        [g_commit_blocks addObject:^{ (void)keep; MLOG("indirect draw conversion frame %llu pass %llu: primitive %d index type %d record %u,%u,%u,%u → arguments %u,%u,%u,%d,%u (splits so far %llu)", fr, pass, prim, it, src[0], src[1], src[2], src[3], arg[0], arg[1], arg[2], (int)arg[3], arg[4], splits); }]; }
}
// ---------- 8-bit indices written by the GPU earlier in the submission ----------
// Metal has no 8-bit index type, so draw widens 8-bit indices to 16-bit on the CPU at replay. When a buffer write encoded earlier in this submission (copy / update / fill,
// see pend_hits) covers them, the CPU reads the bytes from before that write (Tears of the Kingdom). Those draws are widened on the GPU instead: a compute pass reads the
// 8-bit indices from a 16-byte-aligned address, with the byte shift as a constant (index data may start anywhere), and writes 16-bit ones into the frame arena, which lives
// until the submission completes. As in ixc_run, a compute pass cannot run inside a render pass: the first such draw widens itself and every such draw after it up to the next
// buffer write outside a render pass, so only a draw met inside an open render pass with no widening yet splits it. Draws whose indices no write covers keep the CPU widening.
// Adapted from MacNativeGames' widen_u8_gpu (github.com/ly05010419/MacNativeGames, MIT).
#define WIDE_MAX 256
typedef struct { uint64_t ibuf; int32_t count; uint64_t gpu; } wide_ent;   // gpu: the 16-bit indices in the frame arena (0: not widened)
static wide_ent g_wide[WIDE_MAX]; static int g_wide_n; static uint64_t g_wide_epoch, g_wide_sub, g_wide_runs, g_wide_draws, g_wide_splits, g_wide_wr = ~0ull;
// The kernel wide_u8: dm/gfx/msl/wide.metal
static int wide_wanted(const p_draw_idx *di) { return !di->ind && di->itype == 0 && di->prim != 6 && di->prim != 7 && di->prim != 8 && di->count > 0 && !(di->prim == 4 && S.restart.on && S.restart.index < 256u) && pend_hits(di->ibuf, (uint64_t)di->count); }
static const wide_ent *wide_find(const p_draw_idx *di) {
    if (g_wide_epoch != g_wr_epoch || g_wide_sub != g_sub_serial) return NULL;
    for (int i = 0; i < g_wide_n; i++) if (g_wide[i].ibuf == di->ibuf && g_wide[i].count == di->count) return &g_wide[i];
    return NULL;
}
static void wide_take(const p_draw_idx *di) { if (g_wide_n < WIDE_MAX && !wide_find(di)) g_wide[g_wide_n++] = (wide_ent){di->ibuf, di->count, 0}; }
// The face-split pass's draw (fsp_plan): once per target the draw writes, into its layer, with that target's pipeline
static void fsp_encode(id<MTLRenderCommandEncoder> en, MTLPrimitiveType mp, const p_draw *dw, const p_draw_idx *di) {
    uint64_t gpu = 0, il = 0; MTLIndexType ty = MTLIndexTypeUInt32;
    if (di && di->itype == 0) {   // 8-bit indices, widened to 16 bits as draw does: on the GPU before the pass when written in this submission (wide_run), else here
        const wide_ent *w = wide_wanted(di) ? wide_find(di) : NULL; ty = MTLIndexTypeUInt16; il = (uint64_t)di->count * 2;
        if (w && w->gpu) gpu = w->gpu;
        else { void *mb; uint64_t mo; const uint8_t *src;
            if (!mtl_addr(di->ibuf, di->count, &mb, &mo) || !(src = [(__bridge id<MTLBuffer>)mb contents])) { RED_ONCE(22, "index buffer is in no memory pool"); return; }
            __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(((size_t)di->count * 2 + 15) & ~(size_t)15, &ab); (void)ab;
            uint16_t *d = (uint16_t *)(void *)at.cpu; src += mo;
            for (int32_t i = 0; i < di->count; i++) d[i] = src[i];
            gpu = at.gpu; }
    } else if (di) { void *mb; uint64_t mo, blen = 0;
        if (!mtl_gpu_addr_len(di->ibuf, (uint64_t)di->count * (di->itype == 1 ? 2 : 4), &mb, &mo, &gpu, &blen)) { RED_ONCE(22, "index buffer is in no memory pool"); return; }
        il = blen - mo; ty = di->itype == 1 ? MTLIndexTypeUInt16 : MTLIndexTypeUInt32; }
    int vis_on = g_vis_counting && g_vis_need && g_rp.has_vis, last = -1;
    if (vis_on) {
        for (int i = g_rp.fsp_n - 1; i >= 0; i--) if (g_fsp_ps[i]) { last = i; break; }
        if (last > 0 && g_rp.vis) { enc_r_visibility((id<MTL4RenderCommandEncoder>)en, MTLVisibilityResultModeDisabled, 0); g_rp.vis = 0; }
    }
    for (int i = 0; i < g_rp.fsp_n; i++) { __unsafe_unretained id<MTLRenderPipelineState> ps = g_fsp_ps[i]; if (!ps) continue;
        // Count once per draw on its last face (matching the un-split MRT draw). Counting on the last face rather than face 0 also avoids ending a standalone
        // slot-0 pass in Disabled(0), which drops slot 0's count to 0 on Apple M4 Pro Metal 4 (MTL4RenderCommandEncoder).
        if (vis_on && i == last) {
            if (g_vis_n < VIS_SLOTS) {
                g_vis_cur = (int)g_vis_n++; g_vis_cur_pass = g_pass.serial;
                if (g_nvs == g_vscap) { g_vscap = g_vscap ? g_vscap * 2 : 64; g_vs = realloc_or_die(g_vs, g_vscap * sizeof *g_vs, "the visibility slots"); }
                g_vs[g_nvs++] = (vis_slot){(void *)CFBridgingRetain(g_vis), (uint32_t)g_vis_cur};
                enc_r_visibility((id<MTL4RenderCommandEncoder>)en, MTLVisibilityResultModeCounting, (NSUInteger)g_vis_cur * 8); g_rp.vis = g_vis_cur + 1;
            } else RED_ONCE(35, "visibility slots exhausted");
        }
        if (ps != g_enc_pso) { enc_r_pso(en, ps); g_enc_pso = ps; }
        [(id<MTL4RenderCommandEncoder>)en setColorAttachmentMap:g_rp.fsp_phys ? g_fsm_map[g_rp.fsp_phys][i] : g_fsp_map[i]];
        MTLVertexAmplificationViewMapping vm = {0, g_rp.fsp_layer[i]}; [(id<MTL4RenderCommandEncoder>)en setVertexAmplificationCount:1 viewMappings:&vm];
        if (di) enc_r_draw_indexed(en, mp, di->count, ty, gpu, il, 1, di->base_vertex, di->base_instance);
        else enc_r_draw(en, mp, dw->first, dw->count);
    }
}
// Face-split draws merged by level (DM_NVN_FACE_MERGE, on by default; 0 off, ab alternates with DM_AB). Mario Kart World filters three cube chains a frame (two cube textures, one
// of them an array of two cubes), seven levels each, every level a face-split pass of its own (fsp_plan): 21 passes. Each level of a chain samples only the chain's source cube, so the
// three chains' passes of one level size can be one pass with three attachments: 21 passes a frame become 7, and the GPU time of a race frame is about 0.5 ms shorter on an M3 Max
// (docs/reference/rendering.md, "Face-split passes of one level size, one per texture"). When a face-split pass is about to open, fsm_plan scans the ops after its draw in
// replay order (as cs_hoist_try does), applying state ops and target
// changes, for face-split draws into other textures or layers whose level has the same size, format and layer count. One joins the pass when nothing passed over reads or writes its
// targets and nothing passed over writes what it samples. Every draw passed over must draw into colour targets only and sample known textures (TEX and read-only IMG slots: no
// bindless, pool, handle, buffer-texture, storage or global memory reads); the scan stops at any other draw or op (a clear, a copy, a dispatch, an inline update, a query). fsm_run
// draws the joined draws after the pass's own draw with their own state, and the replay skips them where it reaches them (fsm_take)
static int fsm_on(void) { static int m = -1; if (m < 0) { m = sw_mode("DM_NVN_FACE_MERGE", 1); if (!m) MLOG("DM_NVN_FACE_MERGE=0: each face-split draw keeps a pass of its own"); } return sw_on(m); }
static int fsm_taken_has(const uint8_t *p) { for (int i = 0; i < g_fsm_ntaken; i++) if (g_fsm_taken[i] == p) return 1; return 0; }
static int fsm_take(const uint8_t *p) { for (int i = 0; i < g_fsm_ntaken; i++) if (g_fsm_taken[i] == p) { g_fsm_taken[i] = g_fsm_taken[--g_fsm_ntaken]; return 1; } return 0; }
// Texture serials identify views of one texture. Storage ranges also cover distinct
// serials sharing a backing pool and overlaps with buffer reads.
typedef struct { uint64_t serial, lo, hi; } fsm_access;
static int fsm_resource(fsm_access *out, uint64_t serial, uint64_t addr, uint64_t size) {
    if (addr && (!size || size > UINT64_MAX - addr || nvn_sparse_alias(addr, addr + size))) return 0;
    *out = (fsm_access){serial, addr, addr ? addr + size : 0};
    return 1;
}
static int fsm_tex_access(fsm_access *out, const tex_t *tex) {
    return fsm_resource(out, tex->serial, (uint64_t)tex->mem, tex->L.size);
}
static int fsm_overlap(fsm_access a, fsm_access b) {
    return (a.serial && a.serial == b.serial) || (a.hi && b.hi && a.lo < b.hi && b.lo < a.hi);
}
static int fsm_add_read(fsm_access *out, int *n, int cap, fsm_access a) {
    if (!a.serial && !a.hi) return 1;
    for (int i = 0; i < *n; i++)
        if (out[i].serial == a.serial && out[i].lo == a.lo && out[i].hi == a.hi) return 1;
    if (*n == cap) return 0;
    out[(*n)++] = a;
    return 1;
}
// Collect this draw's complete read set, independent of the earlier draws' reads.
static int fsm_reads(NvProg *pr, const p_draw *dw, const p_draw_idx *di, fsm_access *out, int *n, int cap) {
    if (S.tf_on || S.rast_discard || (dw && (dw->ind || dw->mdi_cnt)) || (di && (di->ind || di->mdi_cnt))) return 0;
    for (int i = 0; i < 16; i++) {
        fsm_access a;
        if (!fsm_resource(&a, 0, S.vbuf[i].address, S.vbuf[i].size) || !fsm_add_read(out, n, cap, a)) return 0;
    }
    if (di) {
        fsm_access a;
        if ((unsigned)di->itype > 2 || di->count <= 0 ||
            !fsm_resource(&a, 0, di->ibuf, (uint64_t)di->count << di->itype) || !fsm_add_read(out, n, cap, a)) return 0;
    }
    for (int st = 0; st < 2; st++) {
        __unsafe_unretained NvShader *sh = pr->sh[st];
        if (!sh) continue;
        if (sh->rf.bindless || sh->rf.pool || sh->rf.dyn || sh->rf.htab) return 0;
        for (int i = 0; i < sh->rf.nb; i++) {
            const nvn_rbind *b = &sh->rf.b[i];
            fsm_access a;
            uint64_t h;
            switch (b->kind) {
                case NVN_RB_CBUF: case NVN_RB_UBOP: {
                    if (b->reg >= 16) return 0;
                    const p_bind_buf *u = &S.ubo[st][b->reg];
                    if (!fsm_resource(&a, 0, u->addr, u->size) || !fsm_add_read(out, n, cap, a)) return 0;
                    continue;
                }
                case NVN_RB_SAMP: case NVN_RB_SUPPORT: case NVN_RB_C1: case NVN_RB_DRV0: case NVN_RB_DRV2:
                case NVN_RB_SAMPT: case NVN_RB_SAMPU: case NVN_RB_SAMPI: case NVN_RB_SAMPD: case NVN_RB_SAMPA:
                case NVN_RB_SAMPP: case NVN_RB_SAMPH: case NVN_RB_BORDER: case NVN_RB_PUSH: case NVN_RB_CBSIZE:
                case NVN_RB_TBIAS: case NVN_RB_SBLEN:
                    continue;
                case NVN_RB_TEX:
                    if (b->reg >= NTEX) return 0;
                    h = bound_tex(st, b->reg);
                    break;
                case NVN_RB_IMG:
                    if (b->rw || b->atom || b->reg >= 32) return 0;
                    h = bound_img(st, b->reg);
                    break;
                default:
                    return 0;
            }
            int tid = bound_tex_id(h);
            if (tid < 0) continue;
            os_unfair_lock_lock(&g_rmu);
            tex_t tex = tid < g_ntreg && g_treg[tid].ok ? g_treg[tid].t : (tex_t){0};
            os_unfair_lock_unlock(&g_rmu);
            if (!tex.serial || !fsm_tex_access(&a, &tex) || !fsm_add_read(out, n, cap, a)) return 0;
        }
    }
    return 1;
}
// Only already-realized layered targets with plain level/layer views may join.
// Inspecting one here cannot upgrade it, mark a write, or open another encoder.
typedef struct {
    __unsafe_unretained id<MTLTexture> tex;
    NSUInteger level, lo, hi;
    uint8_t layer[8];
} fsm_tgt;
static int fsm_target(int n, fsm_tgt *o) {
    const tex_t *t = R.rt.color[0];
    id<MTLTexture> tex = tex_made(t);
    if (!tex || !(tex.usage & MTLTextureUsageRenderTarget) || tex.sampleCount != 1 ||
        (tex.textureType != MTLTextureType2DArray && tex.textureType != MTLTextureTypeCube && tex.textureType != MTLTextureTypeCubeArray)) return 0;
    NSUInteger slices[8], used = 0;
    *o = (fsm_tgt){.tex = tex, .lo = NSUIntegerMax};
    NSUInteger count = tex.arrayLength * (tex.textureType == MTLTextureType2DArray ? 1 : 6);
    for (int i = 0; i < n; i++) {
        const view_t *v = &R.rt.cview[i];
        if (!R.rt.color[i] || R.rt.color[i]->serial != t->serial || !R.rt.has_cview[i] || v->set_format || !v->set_layers) return 0;
        NSUInteger level = v->set_levels ? v->base_level : 0;
        NSUInteger layer = v->min_layer;
        if (level >= tex.mipmapLevelCount || (i && level != o->level) || layer >= count) return 0;
        o->level = level;
        slices[i] = layer;
        o->lo = MIN(o->lo, layer);
        o->hi = MAX(o->hi, layer);
        for (int j = 0; j < i; j++) if (slices[j] == layer) return 0;
    }
    if (o->hi - o->lo >= 8) return 0;
    for (int i = 0; i < n; i++) {
        o->layer[i] = (uint8_t)(slices[i] - o->lo);
        used |= (NSUInteger)1 << o->layer[i];
    }
    return used == ((NSUInteger)1 << (o->hi - o->lo + 1)) - 1;
}
static int fsm_scissor_empty(NSUInteger tw, NSUInteger th) {   // draw_'s test: the draw would be dropped
    if (!R.has_sc || S.rast_discard) return 0;
    long x0 = R.sc.x < 0 ? 0 : R.sc.x, y0 = R.sc.y <= 0 ? 0 : R.sc.y, x1 = (long)R.sc.x + R.sc.w, y1 = (long)R.sc.y + R.sc.h;
    if (x1 > (long)tw) x1 = (long)tw; if (y1 > (long)th) y1 = (long)th;
    return x1 <= x0 || y1 <= y0;
}
static int rtmd_conflict_prog(__unsafe_unretained NvProg *pr, const p_draw *dw, const p_draw_idx *di);
// The draw about to open a face-split pass (fsp_plan admitted it, g_fsp_plan): plan the later draws that join it (g_fsm, g_fsm_np)
static void fsm_plan(NvProg *pr0, const p_draw *dw0, const p_draw_idx *di0) {
    g_fsm_np = 0; g_fsm_drain = 0;
    // Stops at any OP_RESET_COUNTER / OP_REPORT_COUNTER below, so every joined draw stays between the same samples-passed reset and report and counts once via fsp_encode.
    if (!fsm_on() || !g_exec_next || g_ret_n > 8 || g_nlc || g_nubd || !pr0) return;
    if (g_fsm_taken_sub != g_sub_serial) { g_fsm_ntaken = 0; g_fsm_taken_sub = g_sub_serial; }   // a submission's moved draws are all reached in it
    if (g_fsm_ntaken > FSM_TAKEN - FSM_MAX) return;
    fsm_tgt t0; int n0 = g_fsp_plan.n; uint32_t fmt0 = g_fsp_plan.fmt;
    size_t bpp = mtl_pf_bytes((MTLPixelFormat)fmt0);
    int max_join = bpp && bpp <= 64 ? (int)(64 / bpp) - 1 : 0;   // stay within Apple7/8's 64 B/px color-attachment tile budget (4 B/8 B: up to 7 joined = 8 targets; 16 B: up to 3 = 4 targets)
    if (max_join > FSM_MAX) max_join = FSM_MAX;
    if (g_vis_counting && g_vis_need) {   // Metal forbids reusing a visibility offset after Disabled in the same encoder: each joined draw takes a fresh slot
        int vis_room = g_vis_n < VIS_SLOTS ? (int)(VIS_SLOTS - g_vis_n) - 1 : VIS_SLOTS - 1;
        if (max_join > vis_room) max_join = vis_room;
    }
    if (max_join <= 0 || !fsm_target(n0, &t0)) return;
    NSUInteger w0 = mip_extent(t0.tex.width, t0.level), h0 = mip_extent(t0.tex.height, t0.level), nl0 = t0.hi - t0.lo + 1;
    enum { FW = 48, FR = 128 };
    typedef struct { fsm_access a; NSUInteger level, lo, hi; } fsm_write;
    fsm_write wr[FW];
    fsm_access rd[FR];
    int nw = 1, nr = 0;
    if (!fsm_reads(pr0, dw0, di0, rd, &nr, FR) || !fsm_tex_access(&wr[0].a, R.rt.color[0])) return;
    wr[0].level = t0.level; wr[0].lo = t0.lo; wr[0].hi = t0.hi;
    static typeof(S) Ssave; memcpy(&Ssave, &S, sizeof S); typeof(R) Rsave = R; int pso_dirty = g_pso_dirty, dss_dirty = g_dss_dirty;
    __typeof__(g_fsp_plan) fp = g_fsp_plan; __unsafe_unretained id<MTLRenderPipelineState> fps[8]; for (int i = 0; i < 8; i++) fps[i] = g_fsp_ps[i];
    op_cursor cur = {.p = g_exec_next}; for (int k = 0; k < g_ret_n; k++) cur.ret[cur.ret_n++] = g_ret[k];
    for (int guard = 0, passed = 0; guard < 2048 && passed < 32 && g_fsm_np < max_join; guard++) {
        const uint8_t *q; op_hdr h; const void *a;
        if (!op_next(&cur, &q, &h, &a)) break;
        if (h.op == OP_SET_RT) { R.rt = *(const p_set_rt *)a; R.has_rt = 1; continue; }
        if (h.op == OP_BARRIER) continue;   // no draw that joins depends on what it orders (below)
        if (h.op == OP_DRAW || h.op == OP_DRAW_IDX) {
            if (fsm_taken_has(q)) continue;   // joined an earlier pass: drawn there
            p_draw td; p_draw_idx ti; const p_draw *d = h.op == OP_DRAW ? draw_rec(a, h.size, &td) : NULL; const p_draw_idx *x = h.op == OP_DRAW_IDX ? draw_idx_rec(a, h.size, &ti) : NULL;
            prog_resolve(); __unsafe_unretained NvProg *pr = S.prog ? prog_get(S.prog) : nil;
            int n = 0; while (R.has_rt && n < R.rt.n && n < 8 && R.rt.color[n]) n++;
            if (!pr || !pr->sh[0] || !pr->sh[1] || pr->sh[2] || pr->sh[3] || pr->sh[4] || !R.has_rt || R.rt.depth || n < 1) break;   // colour targets only
            fsm_access reads[FR], targets[8];
            int nc = 0, known = fsm_reads(pr, d, x, reads, &nc, FR);
            for (int i = 0; i < R.rt.n && i < 8 && known; i++)
                if (R.rt.color[i]) known = fsm_tex_access(&targets[i], R.rt.color[i]);
            if (!known) break;
            const tex_t *c0 = R.rt.color[0];
            fsm_tgt t;
            int join = n == n0 && fsm_target(n0, &t) && t.hi - t.lo + 1 == nl0
                && mip_extent(t.tex.width, t.level) == w0 && mip_extent(t.tex.height, t.level) == h0
                && S.poly.cull != NVN_FACE_FRONT_AND_BACK && !fsm_scissor_empty(w0, h0);
            for (int i = 0; i < nc && join; i++)
                for (int j = 0; j < nw && join; j++) join = !fsm_overlap(reads[i], wr[j].a);
            for (int j = 0; j < nw && join; j++) {
                const fsm_write *w = &wr[j];
                if (w->a.serial == c0->serial) join = w->level != t.level || w->hi < t.lo || t.hi < w->lo;
                else join = !fsm_overlap(w->a, targets[0]);
            }
            for (int i = 0; i < nr && join; i++) join = !fsm_overlap(rd[i], targets[0]);
            for (int i = 0; i < nc && join; i++) join = !fsm_overlap(reads[i], targets[0]);
            if (join) {
                fsp_plan(pr, d, x);
                join = g_fsp_plan.on && g_fsp_plan.n == n0 && g_fsp_plan.fmt == fmt0;
            }
            for (int i = 0; i < nc && known; i++) known = fsm_add_read(rd, &nr, FR, reads[i]);
            if (!known || nw == FW) break;
            if (join) {
                fsm_draw *m = &g_fsm[g_fsm_np++];
                m->op = q; m->rt = R.rt; m->level = t.level; m->slice = t.lo; m->ser = c0->serial; m->n = n0;
                memcpy(m->layer, t.layer, sizeof m->layer);
                for (int i = 0; i < 8; i++) m->ps[i] = g_fsp_ps[i];
                ua_prepare_prog(pr, 0x1f);
                image_prepare(pr, 0x1f); vbuf_prepare(&pr->sh[0]->rf, d, x);
                if (g_nrtmd && !g_fsm_drain && (rtmd_overlaps_alias(c0) || rtmd_conflict_prog(pr, d, x))) g_fsm_drain = 1;
                wr[nw++] = (fsm_write){targets[0], t.level, t.lo, t.hi};
                continue;
            }
            passed++;
            // Every attached target, including attachments after a hole, may be written.
            for (int i = 0; i < R.rt.n && i < 8; i++) {
                if (!R.rt.color[i]) continue;
                NSUInteger level = R.rt.has_cview[i] && R.rt.cview[i].set_levels ? R.rt.cview[i].base_level : 0;
                int have = 0;
                for (int j = 0; j < nw && !have; j++)
                    have = wr[j].a.serial == targets[i].serial && wr[j].level == level && wr[j].hi == NSUIntegerMax;
                if (have) continue;
                if (nw == FW) { passed = 32; break; }
                wr[nw++] = (fsm_write){targets[i], level, 0, NSUIntegerMax};
            }
            continue; }
        if (h.op == OP_UPDATE_UB) break;
        if (state_op(h.op, a)) continue;
        break;
    }
    memcpy(&S, &Ssave, sizeof S); R = Rsave; g_pso_dirty = pso_dirty; g_dss_dirty = dss_dirty; state_restore_caches(); prog_resolve();
    g_fsp_plan = fp; for (int i = 0; i < 8; i++) g_fsp_ps[i] = fps[i];
}
static void fsm_attach(MTL4RenderPassDescriptor *pd) {
    MTLRenderPassColorAttachmentDescriptor *c0 = pd.colorAttachments[0]; NSUInteger nl = pd.renderTargetArrayLength ? pd.renderTargetArrayLength : 1;
    for (int k = 0; k < g_fsm_np && k < FSM_MAX; k++) { fsm_draw *m = &g_fsm[k]; MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[k + 1];
        if (c.texture || !c0.texture) break;
        attach(c, m->rt.color[0], &m->rt.cview[0], m->rt.has_cview[0], 1);
        id<MTLTexture> t = c.texture;
        NSUInteger layers = t.textureType == MTLTextureTypeCube || t.textureType == MTLTextureTypeCubeArray ? t.arrayLength * 6 : t.arrayLength;
        if (!t || c.level != m->level || t.pixelFormat != c0.texture.pixelFormat || t.textureType == MTLTextureType2D || t.textureType == MTLTextureType3D || m->slice + nl > layers
            || mip_extent(t.width, c.level) != mip_extent(c0.texture.width, c0.level) || mip_extent(t.height, c.level) != mip_extent(c0.texture.height, c0.level)) { pd.colorAttachments[k + 1] = nil; break; }
        c.slice = m->slice; c.loadAction = MTLLoadActionLoad; c.storeAction = MTLStoreActionStore;
        rt_mirror_add(m->rt.color[0], t, c.level, m->slice, k + 1);
        if (c.level == 0) { ua_before_read(m->rt.color[0], t); ua_pend_add(m->rt.color[0], t, 1, 0, 0, g_fb_bar); }
        uint64_t b = att_bytes(t, c.level) * nl; g_bw_load += b; g_bw_store += b;
        PD("P %llu c%d ser=%llu fmt=%lu %lux%lu ms1 lv%lu sl%lu load mtl=%p layers=%lu", g_stat_pass + 1, k + 1, (unsigned long long)m->ser, (unsigned long)t.pixelFormat, (unsigned long)t.width,
           (unsigned long)t.height, (unsigned long)c.level, (unsigned long)c.slice, (__bridge void *)t, (unsigned long)nl);
        g_fsm_na = k + 1;
    }
    if (!g_fsm_na) return;
    if (!g_fsm_map[1][0]) for (int k = 1; k <= FSM_MAX; k++) for (int i = 0; i < 8; i++) { g_fsm_map[k][i] = [MTLLogicalToPhysicalColorAttachmentMap new]; [g_fsm_map[k][i] setPhysicalIndex:(NSUInteger)k forLogicalIndex:(NSUInteger)i]; }
    g_fsm_npass++;
    static int once; if (!once++) MLOG("face-split draws merged by level: %d later face-split draws of the same level size joined the pass (first case pass %llu; DM_NVN_FACE_MERGE)", g_fsm_na, g_stat_pass + 1);
    PD("L %llu face-split draws of %d later targets joined this pass as attachments 1-%d", g_stat_pass + 1, g_fsm_na, g_fsm_na);
}
static int draw_passdump_all(void) {
    static int all = -1; if (all < 0) all = getenv("DM_NVN_PASSDUMP_ALL") != NULL;
    return all;
}
static __attribute__((noinline, cold)) void draw_passdump_row(__unsafe_unretained NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    if (!dw && !di) return;
    PD("d %llu bv=%d bi=%d first=%d vs=%s fs=%s vc=%d inst=%d blend=%#x b0=%#llx dt=%d dw=%d df=%d cull=%d st=%d sf=%d,%d sop=%d,%d,%d/%d,%d,%d smask=%#x,%#x/%#x,%#x sref=%#x,%#x ib=%#llx it=%d cmask=%#x b1=%#llx b2=%#llx b3=%#llx po=%d/%g,%g,%g dc=%d", g_stat_pass, di ? di->base_vertex : 0, dw ? dw->base_instance : di->base_instance, dw ? dw->first : 0, pr->sh[0] ? pr->sh[0]->key : "-", pr->sh[1] ? pr->sh[1]->key : "-",
       dw ? dw->count : di->count, dw ? dw->instances : di->instances, S.color.blend_en, (unsigned long long)*(uint64_t *)&S.blend[0], (int)S.ds.dt, (int)S.ds.dw, (int)S.ds.df, (int)S.poly.cull,
       (int)S.ds.st, (int)S.ds.sf_f, (int)S.ds.sf_b, (int)S.ds.fail_f, (int)S.ds.zfail_f, (int)S.ds.zpass_f,
       (int)S.ds.fail_b, (int)S.ds.zfail_b, (int)S.ds.zpass_b, S.st_vmask[0], S.st_vmask[1], S.st_wmask[0], S.st_wmask[1], S.st_ref[0], S.st_ref[1],
       di ? (unsigned long long)di->ibuf : 0ull, di ? di->itype : 0, S.chmask.mask, (unsigned long long)*(uint64_t *)&S.blend[1], (unsigned long long)*(uint64_t *)&S.blend[2], (unsigned long long)*(uint64_t *)&S.blend[3],
       (int)S.poly.offset_en, S.po.factor, S.po.units, S.po.clamp, S.depth_clamp);
}
// A joined draw on the open face-split pass, with the state the ops before it set: what draw_ does for a face-split draw (fsp_plan admits only a vertex and a fragment shader, no depth or
// stencil target, no blending, logic operation, alpha test or storage writes). 1 drawn, 0 not (the replay draws it where it is), -1 the pass ended
static int fsm_encode(id<MTL4RenderCommandEncoder> en, NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    NSUInteger tw = g_pass.tw, th = g_pass.th;
    MTLViewport v = S.has_vp ? (MTLViewport){S.vp[0][0], S.vp[0][1], S.vp[0][2], S.vp[0][3], S.dr[0], S.dr[1]} : (MTLViewport){0, 0, tw, th, 0, 1};
    if (vp_origin_ll()) { v.originY += v.height; v.height = -v.height; }
    { uint32_t sw; memcpy(&sw, S.vp_sw[0], 4); if (sw == 0x100) { v.originY += v.height; v.height = -v.height; } else if (sw) return 0; }
    MTLScissorRect sc = {0, 0, tw, th};
    if (R.has_sc && !S.rast_discard) {
        long x0 = R.sc.x < 0 ? 0 : R.sc.x, y0 = R.sc.y <= 0 ? 0 : R.sc.y, x1 = (long)R.sc.x + R.sc.w, y1 = (long)R.sc.y + R.sc.h;
        if (x1 > (long)tw) x1 = (long)tw; if (y1 > (long)th) y1 = (long)th;
        if (x1 <= x0 || y1 <= y0) return 0;
        sc = (MTLScissorRect){(NSUInteger)x0, (NSUInteger)y0, (NSUInteger)(x1 - x0), (NSUInteger)(y1 - y0)};
    }
    if (S.poly.cull == NVN_FACE_FRONT_AND_BACK) return 0;
    enc_r_viewport(en, v); g_ed.vp = v; g_ed.ok |= ED_VP;
    enc_r_scissor(en, sc); g_ed.sc = sc; g_ed.ok |= ED_SC;
    int cu = S.poly.cull == NVN_FACE_FRONT ? MTLCullModeFront : S.poly.cull == NVN_FACE_BACK ? MTLCullModeBack : MTLCullModeNone;
    int wi = (S.poly.front == NVN_FRONT_FACE_CCW) != g_queue_origin_ll ? MTLWindingCounterClockwise : MTLWindingClockwise;
    int fi = S.poly.mode == NVN_POLYGON_MODE_LINE ? MTLTriangleFillModeLines : MTLTriangleFillModeFill;
    if (!(g_ed.ok & ED_CULL) || g_ed.cull != cu) { enc_r_cull(en, (MTLCullMode)cu); g_ed.cull = cu; g_ed.ok |= ED_CULL; }
    if (!(g_ed.ok & ED_WIND) || g_ed.wind != wi) { enc_r_winding(en, (MTLWinding)wi); g_ed.wind = wi; g_ed.ok |= ED_WIND; }
    if (!(g_ed.ok & ED_FILL) || g_ed.fill != fi) { enc_r_fill(en, (MTLTriangleFillMode)fi); g_ed.fill = fi; g_ed.ok |= ED_FILL; }
    if (ub_padded_prepare_sh(pr->sh[0], pr->sh[0]->stage == 4 ? 4 : 0, 0) ||
        ub_padded_prepare_sh(pr->sh[1], 1, 0)) return 0;
    if (bind_vbufs(en, &pr->sh[0]->rf, dw, di) >= 0) return 0;
    vconv_bind(en, pr->sh[0], S.rast_discard, dw, di);
    int fsp_sb_keep = sb_fits_elig3(NULL, pr->sh[0], pr->sh[1]);
    if (fsp_sb_keep) g_args_sblen_keep = 1;
    encode_args((id<MTLCommandEncoder>)(id)en, pr->sh[0], pr->sh[0]->stage == 4 ? 4 : 0, 1);
    if ((id)g_enc == (id)en) encode_args((id<MTLCommandEncoder>)(id)en, pr->sh[1], 1, 0);
    if (fsp_sb_keep) g_args_sblen_keep = 0;
    if ((id)g_enc != (id)en) return -1;   // binding upgraded a texture, which ended the pass (draw_)
    ad_draw(pr);
    if (pr->sh[1]->has_bz) bz_bind((id<MTLCommandEncoder>)(id)en, NULL);
    g_stat_draw++; g_ua_rp_bar = g_fb_bar;
    if (passdump() && draw_passdump_all()) draw_passdump_row(pr, dw, di);
    fsp_encode((id<MTLRenderCommandEncoder>)en, (dw ? dw->prim : di->prim) == 5 ? MTLPrimitiveTypeTriangleStrip : MTLPrimitiveTypeTriangle, dw, di);
    return 1;
}
// After the pass's own draw: the joined draws, each with the state the ops before it set; then the pass's state again
static void fsm_run(id<MTL4RenderCommandEncoder> en) {
    int n = g_fsm_na; g_fsm_na = 0;
    if (!n || !g_exec_next) return;
    static typeof(S) Ssave; memcpy(&Ssave, &S, sizeof S); typeof(R) Rsave = R; int pso_dirty = g_pso_dirty, dss_dirty = g_dss_dirty, fn = g_rp.fsp_n;
    uint8_t fl[8]; memcpy(fl, g_rp.fsp_layer, sizeof fl); __unsafe_unretained id<MTLRenderPipelineState> fps[8]; for (int i = 0; i < 8; i++) fps[i] = g_fsp_ps[i];
    op_cursor cur = {.p = g_exec_next}; for (int k = 0; k < g_ret_n; k++) cur.ret[cur.ret_n++] = g_ret[k];
    for (int guard = 0, k = 0; guard < 4096 && k < n; guard++) {
        const uint8_t *q; op_hdr h; const void *a;
        if (!op_next(&cur, &q, &h, &a)) break;
        if (h.op == OP_SET_RT) { R.rt = *(const p_set_rt *)a; R.has_rt = 1; continue; }
        if (h.op == OP_DRAW || h.op == OP_DRAW_IDX) {
            if (q != g_fsm[k].op) continue;
            p_draw td; p_draw_idx ti; const p_draw *d = h.op == OP_DRAW ? draw_rec(a, h.size, &td) : NULL; const p_draw_idx *x = h.op == OP_DRAW_IDX ? draw_idx_rec(a, h.size, &ti) : NULL;
            prog_resolve(); __unsafe_unretained NvProg *pr = S.prog ? prog_get(S.prog) : nil;
            g_rp.fsp_n = g_fsm[k].n; memcpy(g_rp.fsp_layer, g_fsm[k].layer, sizeof g_rp.fsp_layer); for (int i = 0; i < 8; i++) g_fsp_ps[i] = g_fsm[k].ps[i]; g_rp.fsp_phys = k + 1;
            int r = pr && pr->sh[0] && pr->sh[1] ? fsm_encode(en, pr, d, x) : 0;
            g_rp.fsp_phys = 0;
            if (r < 0) break;   // the pass ended: the rest are drawn where they are
            if (r > 0) { td_joined(&g_fsm[k]);
                g_fsm_taken[g_fsm_ntaken++] = q; g_fsm_moved++; PD("L %llu face-split draw into ser=%llu lv%lu sl%lu joined as attachment %d", g_stat_pass, (unsigned long long)g_fsm[k].ser,
                                                                            (unsigned long)g_fsm[k].level, (unsigned long)g_fsm[k].slice, k + 1); }
            k++; continue; }
        if (h.op == OP_BARRIER || state_op(h.op, a)) continue;
        break;   // fsm_plan passed only state, targets, barriers and draws
    }
    memcpy(&S, &Ssave, sizeof S); R = Rsave; g_pso_dirty = 1 | pso_dirty; g_dss_dirty = 1 | dss_dirty; state_restore_caches(); prog_resolve();
    g_rp.fsp_n = fn; memcpy(g_rp.fsp_layer, fl, sizeof fl); for (int i = 0; i < 8; i++) g_fsp_ps[i] = fps[i];
}
static void wide_run(const p_draw_idx *di) {
    static id<MTLComputePipelineState> ps; static id<MTL4ArgumentTable> at; static int failed;
    if (failed) return;
    if (!at) { NSError *e = nil; id<MTLLibrary> lib = host_lib("wide", &e); id<MTLFunction> f = lib ? [lib newFunctionWithName:@"wide_u8"] : nil;
        ps = f ? dev_cps(f, &e) : nil;
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxBufferBindCount = 1; at = ps ? rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]) : nil;
        if (!at) { failed = 1; MLOG("[RED] 8-bit index GPU expansion: cannot create the compute pipeline %s (the CPU expands them as before)", e.localizedDescription.UTF8String); return; } }
    if (g_wide_epoch != g_wr_epoch || g_wide_sub != g_sub_serial || g_wide_n > WIDE_MAX - 8) { g_wide_n = 0; g_wide_epoch = g_wr_epoch; g_wide_sub = g_sub_serial; g_wide_wr = ~0ull; }
    int n0 = g_wide_n; wide_take(di);
    if (g_exec_next && g_ret_n <= 8) {   // Later draws in replay order (current list → callers → the rest of this submission), up to the next buffer write
        op_cursor cur = {.p = g_exec_next, .ret_n = g_ret_n}; memcpy(cur.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
        const uint8_t *q; op_hdr h; const void *a;
        for (int guard = 0; guard < 200000 && g_wide_n < WIDE_MAX && op_next(&cur, &q, &h, &a); guard++) {
            if (h.op == OP_DISPATCH || h.op == OP_RT_DISPATCH || h.op == OP_AS_BUILD || h.op == OP_AS_COPY || h.op == OP_COPY_B2B || h.op == OP_UPDATE_UB || h.op == OP_CLEAR_BUF || h.op == OP_COPY_T2B) break;
            p_draw_idx it; const p_draw_idx *x = h.op == OP_DRAW_IDX ? draw_idx_rec(a, h.size, &it) : NULL;
            if (x && wide_wanted(x)) wide_take(x);
        }
    }
    int n = g_wide_n - n0; if (n <= 0) return;
    if (g_enc) { g_wide_splits++; PD("M %llu 8-bit index GPU expansion: render pass split here", g_stat_pass); rp_end(); }
    enc_close_blit();
    typedef struct { uint64_t src, dst; uint32_t n, shift; } wjob;
    id<MTLBuffer> jb; size_t jo = arena_alloc((size_t)n * sizeof(wjob), &jb); wjob *jp = (wjob *)((uint8_t *)jb.contents + jo);
    id<MTL4ComputeCommandEncoder> ce = enc_c_begin(); [ce setArgumentTable:at]; [ce setComputePipelineState:ps];
    for (int i = 0; i < n; i++) {
        wide_ent *e = &g_wide[n0 + i]; void *mb; uint64_t mo, src; e->gpu = 0;
        if (!mtl_gpu_addr(e->ibuf, (uint64_t)e->count, &mb, &mo, &src)) continue;   // the draw reports it (RED_ONCE 22)
        id<MTLBuffer> ob; size_t oo = arena_alloc((size_t)e->count * 2, &ob);
        jp[i] = (wjob){src & ~15ull, ob.gpuAddress + oo, (uint32_t)e->count, (uint32_t)(src & 15)};
        at_addr(at, jb.gpuAddress + jo + (uint64_t)i * sizeof(wjob), 0, "wide index table slot", 0);
        enc_c_dispatch(ce, MTLSizeMake(((NSUInteger)e->count + 63) / 64, 1, 1), MTLSizeMake(64, 1, 1));
        e->gpu = ob.gpuAddress + oo;
    }
    enc_c_end(ce);
    args_dirty_all();
    g_wide_draws += (uint64_t)n; if (g_wide_wr == ~0ull) g_wide_wr = g_vbuf_write_epoch;
    if (!g_wide_runs++) MLOG("8-bit index GPU expansion: first time, %d draws (the indices have GPU-side writes in this submission; a compute pass expands them to 16 bits before the render pass)", n);
    else if (g_wide_runs % 3600 == 0) MLOG("8-bit index GPU expansion: %llu times, %llu draws, render pass split %llu times", (unsigned long long)g_wide_runs, (unsigned long long)g_wide_draws, (unsigned long long)g_wide_splits);
}
// ---------- Direct triangle lists with NVN primitive restart ----------
// Metal only restarts strip topologies (and only at fixed all-ones values), so restart markers in direct triangle lists shift triangle grouping and read the marker as a vertex index
// (MGS4's Virtual Range). When the CPU sees the same indices the GPU will read (index_cpu_view), a cached range check (ix_range) or short-circuit scan skips lists without any marker,
// and lists with markers are compacted into one 32-bit triangle list in the frame arena via nvn_expand_primitive (preserving primitive IDs, base vertex and instancing).
// When indices have queued/in-flight GPU writes, sparse aliases, unaligned addresses or non-host-readable storage, a batched compute pass ahead of the render pass (prim_restart.metal)
// compacts them on the GPU and writes indirect draw arguments into the frame arena — no CPU wait, and no draw skipped.
#define TRST_MAX 256
typedef struct { uint64_t ibuf, backing; int32_t count; int itype, prim; uint64_t restart; uint32_t inst; int32_t base; uint32_t binst; uint64_t gpu, args; } trst_ent;
static trst_ent g_trst[TRST_MAX]; static int g_trst_n;
static uint64_t g_trst_epoch, g_trst_sub, g_trst_pool, g_trst_sparse, g_trst_runs, g_trst_draws, g_trst_splits, g_trst_wr = ~0ull, g_trst_last_frame;
static uint64_t g_trst_lo, g_trst_hi; static int g_trst_unknown;
static uint64_t g_trst_scan_gen, g_trst_pre_sub, g_trst_pre_scan, g_trst_pre_mdx, g_trst_pre_vwr, g_trst_pre_sp, g_trst_pre_pool; static int g_trst_pre_clean;
static int trst_batch_live(void) {
    return g_trst_n && g_trst_epoch == g_wr_epoch && g_trst_sub == g_sub_serial && g_trst_sparse == nvn_sparse_gen();
}
static int trst_live(void) {
    return trst_batch_live() && g_trst_pool == pool_gen_cur();
}
// The current draw already resolved its indices. Preparing its render
// resources can register other pools before it uses the arena's result.
static int trst_prepared(const trst_ent *e) {
    return e && e->ibuf && e->args && trst_batch_live();
}
// Record writes when queued (including deferred uniforms) and permit the
// byte-range copies to advance the epoch without discarding disjoint results.
// Unknown writers still invalidate the table through the normal epoch.
static void trst_note_write(uint64_t dst, uint64_t n, int advance) {
    if (!trst_batch_live()) return;
    // A copy orders earlier shader writes too. A disjoint destination only
    // proves independence when those shaders cannot have changed the indices.
    if (advance && g_trst_wr != g_vbuf_write_epoch) return;
    uint64_t lo = nvn_sparse_backing_span(dst, n);
    if (!lo || g_trst_unknown || (lo < g_trst_hi && g_trst_lo < lo + n)) {
        for (int i = 0; i < g_trst_n; i++) {
            trst_ent *e = &g_trst[i];
            uint64_t bytes = (uint64_t)e->count << e->itype;
            if (!lo || !e->backing || (lo < e->backing + bytes && e->backing < lo + n)) e->ibuf = 0;
        }
    }
    if (advance) g_trst_epoch++;
}
// Quad strips always need assembly, even with restart disabled. Keep disabled
// distinct from every possible 32-bit marker in the batch key.
static inline uint64_t trst_restart(p_prim_restart rst) { return rst.on ? rst.index : UINT64_MAX; }
static inline size_t trst_capacity(int prim, uint32_t count) {
    return prim == 8 ? nvn_quad_strip_triangles(count) * 3 : count;
}
static inline int trst_active_for(const p_draw_idx *di, p_prim_restart rst) {
    if (!di || di->ind || di->mdi_cnt || di->count <= 0 || (unsigned)di->itype > 2) return 0;
    if (di->prim == 8) return di->count >= 4 && trst_capacity(8, di->count) <= UINT32_MAX / 4u;
    if (di->prim != 4 || !rst.on) return 0;
    unsigned isz = 1u << di->itype;
    return (uint64_t)rst.index < (1ull << (8u * isz));
}
static const trst_ent *trst_find(const p_draw_idx *di, uint64_t restart) {
    if (!di->ibuf || !trst_live()) return NULL;
    uint32_t inst = di->instances > 0 ? (uint32_t)di->instances : 1u, binst = (uint32_t)di->base_instance;
    for (int i = 0; i < g_trst_n; i++)
        if (g_trst[i].ibuf == di->ibuf && g_trst[i].count == di->count && g_trst[i].itype == di->itype && g_trst[i].prim == di->prim && g_trst[i].restart == restart
            && g_trst[i].inst == inst && g_trst[i].base == di->base_vertex && g_trst[i].binst == binst) return &g_trst[i];
    return NULL;
}
static inline int trst_needed(const p_draw_idx *di, p_prim_restart rst) {
    return trst_active_for(di, rst) && !trst_find(di, trst_restart(rst)) && !index_cpu_view_(di, 1);
}
static void trst_take(const p_draw_idx *di, uint64_t restart, uint64_t backing) {
    uint32_t inst = di->instances > 0 ? (uint32_t)di->instances : 1u;
    g_trst[g_trst_n++] = (trst_ent){di->ibuf, backing, di->count, di->itype, di->prim, restart, inst, di->base_vertex, (uint32_t)di->base_instance, 0, 0};
    if (backing) {
        g_trst_lo = MIN(g_trst_lo, backing);
        g_trst_hi = MAX(g_trst_hi, backing + ((uint64_t)di->count << di->itype));
    } else {
        g_trst_unknown = 1;
    }
}
static inline int ix_has_index(const uint8_t *src, int isz, int32_t count, uint32_t target) {
    if (isz == 1) return memchr(src, (int)target, (size_t)count) != NULL;
    int32_t i = 0;
    if (isz == 2) {
        const uint16_t *p = (const uint16_t *)(const void *)src;
        uint16x8_t t = vdupq_n_u16((uint16_t)target);
        for (; count - i >= 8; i += 8) if (vmaxvq_u16(vceqq_u16(vld1q_u16(p + i), t))) return 1;
        for (; i < count; i++) if (p[i] == (uint16_t)target) return 1;
        return 0;
    }
    const uint32_t *p = (const uint32_t *)(const void *)src;
    uint32x4_t t = vdupq_n_u32(target);
    for (; count - i >= 4; i += 4) if (vmaxvq_u32(vceqq_u32(vld1q_u32(p + i), t))) return 1;
    for (; i < count; i++) if (p[i] == target) return 1;
    return 0;
}
static int tri_restart_present(const p_draw_idx *di, const uint8_t *src, int isz, uint32_t restart) {
    uint32_t mn, mx;
    if (!nvn_sparse_gen() && src == (const uint8_t *)(uintptr_t)di->ibuf && ix_range(di, &mn, &mx) && (restart < mn || restart > mx)) return 0;
    return ix_has_index(src, isz, di->count, restart);
}
static const trst_ent *trst_run(const p_draw_idx *di) {
    static id<MTLComputePipelineState> ps; static id<MTL4ArgumentTable> at; static int failed;
    if (failed) return NULL;
    if (!at) { NSError *e = nil; id<MTLLibrary> lib = host_lib("prim_restart", &e); id<MTLFunction> f = lib ? [lib newFunctionWithName:@"prim_restart_tri"] : nil;
        ps = f ? dev_cps(f, &e) : nil;
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxBufferBindCount = 1; at = ps ? rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]) : nil;
        if (!at) { failed = 1; MLOG("[RED] primitive assembly on GPU: cannot create the compute pipeline %s", e.localizedDescription.UTF8String); return NULL; } }
    if (di && g_enc) { g_trst_splits++; PD("M %llu primitive assembly on GPU: render pass split here", g_stat_pass); rp_end(); }
    if (di) ubd_land();   // deferred updates precede the index reads, including writes through sparse aliases
    if (!trst_live() || g_trst_n > TRST_MAX - 8) {
        g_trst_n = 0; g_trst_epoch = g_wr_epoch; g_trst_sub = g_sub_serial; g_trst_wr = ~0ull;
        g_trst_pool = pool_gen_cur(); g_trst_sparse = nvn_sparse_gen();
        g_trst_lo = UINT64_MAX; g_trst_hi = 0; g_trst_unknown = 0;
    }
    if (di) {
        const trst_ent *cached = trst_find(di, trst_restart(S.restart));
        if (cached) return cached;
    }
    int n0 = g_trst_n;
    if (di) trst_take(di, trst_restart(S.restart), nvn_sparse_backing_span(di->ibuf, (uint64_t)di->count << di->itype));
    int scan_clean = 0;
    if (g_exec_next && g_ret_n <= 8) {
        op_cursor cur = {.p = g_exec_next, .ret_n = g_ret_n, .pass_multi = 1}; memcpy(cur.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
        p_prim_restart rst = S.restart;
        struct { uint64_t dst, bytes; } raw_ub[32];
        struct { uint64_t lo, hi; } updates[32];
        int nraw = 0, nu = 0, ub_over = 0, ub_resolved = 0, ub_stop = 0, guard = 0;
        uint64_t last_dst = 0, last_bytes = 0;
        const uint8_t *q; op_hdr h; const void *a;
        for (; guard < 200000 && g_trst_n < TRST_MAX && op_next(&cur, &q, &h, &a); guard++) {
            if (h.op == OP_DISPATCH || h.op == OP_RT_DISPATCH || h.op == OP_AS_BUILD || h.op == OP_AS_COPY ||
                h.op == OP_COPY_B2B || h.op == OP_CLEAR_BUF || h.op == OP_COPY_T2B) break;
            if (h.op == OP_UPDATE_UB) {
                if (ub_over) continue;
                uint64_t dst, bytes;
                if (h.size < 24) { ub_over = 1; continue; }
                memcpy(&dst, a, 8); memcpy(&bytes, (const uint8_t *)a + 8, 8);
                if (!bytes || (dst == last_dst && bytes == last_bytes)) continue;
                last_dst = dst; last_bytes = bytes;
                if (ub_resolved) {
                    uint64_t lo = nvn_sparse_backing_span(dst, bytes), hi = lo + bytes;
                    if (!lo || bytes > UINT64_MAX - lo) { ub_over = 1; continue; }
                    int i;
                    for (i = 0; i < nu; i++) if (lo <= updates[i].hi && updates[i].lo <= hi) {
                        updates[i].lo = MIN(lo, updates[i].lo); updates[i].hi = MAX(hi, updates[i].hi); break;
                    }
                    if (i == nu) {
                        if (nu == (int)(sizeof updates / sizeof updates[0])) { ub_over = 1; continue; }
                        updates[nu++] = (typeof(updates[0])){lo, hi};
                    }
                } else {
                    if (bytes > UINT64_MAX - dst) { ub_over = 1; continue; }
                    int i;
                    for (i = 0; i < nraw; i++) if (raw_ub[i].dst == dst && raw_ub[i].bytes == bytes) break;
                    if (i == nraw) {
                        if (nraw == (int)(sizeof raw_ub / sizeof raw_ub[0])) { ub_over = 1; continue; }
                        raw_ub[nraw++] = (typeof(raw_ub[0])){dst, bytes};
                    }
                }
                continue;
            }
            if (h.op == OP_BARRIER && h.size >= 12) { uint32_t bits; memcpy(&bits, a, sizeof bits); if (bits & GAME_BARRIER_FULL) break; continue; }
            if (!di && g_trst_n == n0 && h.op == OP_SET_RT && h.size >= 8 + sizeof(p_set_rt) && R.has_rt) {
                const p_set_rt *r = a; int sl_;
                if (!rt_same(&R.rt, r) && !rt_prefix(&R.rt, r) && !sm_rt_slice(&R.rt, r, &sl_)) { ub_stop = 1; break; }
                continue;
            }
            if (h.op == OP_PRIM_RESTART && h.size >= 8 + sizeof(p_prim_restart)) { memcpy(&rst, a, sizeof rst); continue; }
            if (h.op == OP_DRAW_IDX) {
                p_draw_idx it; const p_draw_idx *x = draw_idx_rec(a, h.size, &it);
                if (!trst_needed(x, rst)) continue;
                if (ub_over) { ub_stop = 1; break; }
                if (!ub_resolved) {
                    ub_resolved = 1;
                    for (int r = 0; r < nraw; r++) {
                        uint64_t lo = nvn_sparse_backing_span(raw_ub[r].dst, raw_ub[r].bytes);
                        if (!lo || raw_ub[r].bytes > UINT64_MAX - lo) { ub_over = 1; break; }
                        uint64_t hi = lo + raw_ub[r].bytes;
                        int i;
                        for (i = 0; i < nu; i++) if (lo <= updates[i].hi && updates[i].lo <= hi) {
                            updates[i].lo = MIN(lo, updates[i].lo); updates[i].hi = MAX(hi, updates[i].hi); break;
                        }
                        if (i == nu) {
                            if (nu == (int)(sizeof updates / sizeof updates[0])) { ub_over = 1; break; }
                            updates[nu++] = (typeof(updates[0])){lo, hi};
                        }
                    }
                    if (ub_over) { ub_stop = 1; break; }
                }
                uint64_t bytes = (uint64_t)x->count << x->itype;
                uint64_t lo = nvn_sparse_backing_span(x->ibuf, bytes);
                int hit = nu && !lo;
                for (int i = 0; i < nu && !hit; i++) hit = lo < updates[i].hi && updates[i].lo < lo + bytes;
                if (hit) ub_stop = 1;
                else trst_take(x, trst_restart(rst), lo);
            }
        }
        scan_clean = !ub_stop && g_trst_n < TRST_MAX && guard < 200000;
    }
    int n = g_trst_n - n0;
    if (n <= 0) {
        g_trst_pre_clean = scan_clean;
        if (scan_clean) {
            g_trst_pre_sub = g_sub_serial; g_trst_pre_scan = g_trst_scan_gen; g_trst_pre_mdx = g_mdx_epoch;
            g_trst_pre_vwr = g_vbuf_write_epoch; g_trst_pre_sp = nvn_sparse_gen(); g_trst_pre_pool = pool_gen_cur();
        }
        return di ? trst_find(di, trst_restart(S.restart)) : NULL;
    }
    if (!di && g_nubd) { ubd_land(); g_trst_epoch = g_wr_epoch; g_trst_pool = pool_gen_cur(); g_trst_sparse = nvn_sparse_gen(); }
    typedef struct { uint64_t src, dst, args; uint32_t count, shift, isz, restart, inst; int32_t base; uint32_t binst, flags; } rjob;
    _Static_assert(sizeof(rjob) == 56, "rjob must match prim_restart.metal");
    int idx[TRST_MAX]; uint64_t srcs[TRST_MAX]; int nj = 0;
    for (int i = 0; i < n; i++) {
        trst_ent *e = &g_trst[n0 + i]; e->gpu = 0; e->args = 0;
        if (e->count <= 0 || (unsigned)e->itype > 2 || trst_capacity(e->prim, e->count) > UINT32_MAX / 4u) continue;
        uint64_t bytes = (uint64_t)e->count << e->itype, src = 0;
        if (!ib_gpu_addr(e->ibuf, bytes, &src, NULL)) continue;
        idx[nj] = n0 + i; srcs[nj] = src; nj++;
    }
    if (!nj) return NULL;
    id<MTLBuffer> jb; size_t jo = arena_alloc((size_t)nj * sizeof(rjob), &jb); rjob *jp = (rjob *)((uint8_t *)jb.contents + jo);
    for (int k = 0; k < nj; k++) {
        trst_ent *e = &g_trst[idx[k]]; uint64_t src = srcs[k];
        size_t ib_bytes = (trst_capacity(e->prim, e->count) * 4 + 15) & ~(size_t)15;
        id<MTLBuffer> ob; size_t oo = arena_alloc(ib_bytes + 32, &ob);
        uint64_t dst = ob.gpuAddress + oo, args = dst + ib_bytes;
        jp[k] = (rjob){src & ~15ull, dst, args, (uint32_t)e->count, (uint32_t)(src & 15ull), 1u << e->itype, (uint32_t)e->restart,
                       e->inst, e->base, e->binst, (e->prim == 8 ? 1u : 0u) | (e->restart == UINT64_MAX ? 2u : 0u)};
        e->gpu = dst; e->args = args;
    }
    id<MTL4ComputeCommandEncoder> ce = dispatch_enc(); [ce setArgumentTable:at]; [ce setComputePipelineState:ps];
    at_addr(at, jb.gpuAddress + jo, 0, "triangle-list restart table slot", 0);
    enc_c_dispatch(ce, MTLSizeMake((NSUInteger)nj, 1, 1), MTLSizeMake(256, 1, 1));
    [ce setArgumentTable:g_ct]; g_blit_ct = 1;
    args_dirty_all();
    g_trst_draws += (uint64_t)nj; if (g_trst_wr == ~0ull) g_trst_wr = g_vbuf_write_epoch;
    g_trst_last_frame = atomic_load_explicit(&g_cur_frame, memory_order_relaxed);
    g_trst_pre_clean = scan_clean;
    if (scan_clean) {
        g_trst_pre_sub = g_sub_serial; g_trst_pre_scan = g_trst_scan_gen; g_trst_pre_mdx = g_mdx_epoch;
        g_trst_pre_vwr = g_vbuf_write_epoch; g_trst_pre_sp = nvn_sparse_gen(); g_trst_pre_pool = pool_gen_cur();
    }
    PD("T %llu restart compact ib=%#llx count=%d jobs=%d", g_stat_pass, (unsigned long long)(di ? di->ibuf : g_trst[n0].ibuf), di ? di->count : g_trst[n0].count, nj);
    if (!g_trst_runs++) MLOG("primitive assembly on GPU: first time, %d draws (triangle lists with restart or quad strips)", nj);
    else if (g_trst_runs % 3600 == 0) MLOG("primitive assembly on GPU: %llu times, %llu draws, render pass split %llu times", (unsigned long long)g_trst_runs, (unsigned long long)g_trst_draws, (unsigned long long)g_trst_splits);
    return di ? &g_trst[n0] : NULL;
}
// Pre-compact upcoming GPU primitive-restart / quad-strip draws before opening a render pass (as mdx_prescan does for
// multi-draws), avoiding mid-pass splits once the game has used GPU primitive assembly.
static void trst_prescan(void) {
    static uint64_t ep = ~0ull, sub, setrt;
    if (!g_trst_runs || (ep == g_wr_epoch && sub == g_sub_serial && (g_trst_pre_clean || setrt == g_setrt_n))) return;
    // Go dormant after 60 frames with no GPU primitive-assembly hits (e.g. a single loading-screen draw);
    // trst_prepare still handles any later draw on demand via trst_run(di), which re-arms prescan immediately.
    uint64_t cf = atomic_load_explicit(&g_cur_frame, memory_order_relaxed);
    if (cf > g_trst_last_frame && cf - g_trst_last_frame > 60) return;
    if (g_trst_pre_clean && g_trst_pre_sub == g_sub_serial && g_trst_pre_scan == g_trst_scan_gen &&
        g_trst_pre_mdx == g_mdx_epoch && g_trst_pre_vwr == g_vbuf_write_epoch &&
        g_trst_pre_sp == nvn_sparse_gen() && g_trst_pre_pool == pool_gen_cur() &&
        (!g_trst_n || trst_live())) {
        ep = g_wr_epoch; sub = g_sub_serial; setrt = g_setrt_n;
        return;
    }
    ep = g_wr_epoch; sub = g_sub_serial; setrt = g_setrt_n;
    trst_run(NULL);
}
// Diagnostic DM_NVN_UBP_CHECK=1: each shadow made from memory (ubp_get) is checked against the GPU. The pass ends, the deferred updates land, the replay waits for the GPU (as an indirect-count
// multi-draw does), and the bytes the draw would have read from the shadow are compared with memory, which now holds exactly what the GPU reads. The draw then goes on as without the shadows
static void mdi_wait(void);
static uint64_t g_ubpk_same, g_ubpk_diff;
static int ubp_check_on(void) { static int v = -1; if (v < 0) { v = getenv("DM_NVN_UBP_CHECK") != NULL; if (v) MLOG("DM_NVN_UBP_CHECK: every uniform shadow made from memory is compared with the GPU's memory after the updates land (slow)"); } return v; }
static void ubp_check(uint64_t lo, uint64_t hi, const uint8_t *sh) {
    ubc_wait(g_ubp_ready);   // the shadow ubp_get just returned may still be filled by the copy worker
    size_t n = (size_t)(hi - lo); uint8_t *tmp = malloc(n); memcpy(tmp, sh, n);
    mdi_wait();
    const uint8_t *m = (const uint8_t *)(uintptr_t)lo; size_t bad = 0, first = 0;
    for (size_t i = 0; i < n; i++) if (tmp[i] != m[i]) { if (!bad++) first = i; }
    if (bad) { g_ubpk_diff++; if (g_ubpk_diff <= 10) MLOG("[RED] uniform shadow check: [%#llx +%zu] differs from the GPU's memory in %zu bytes, first at +%zu (shadow %02x, memory %02x) frame %llu pass %llu",
        (unsigned long long)lo, n, bad, first, tmp[first], m[first], (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass); }
    else g_ubpk_same++;
    if ((g_ubpk_same + g_ubpk_diff) % 2000 == 0) MLOG("uniform shadow check: %llu equal, %llu different", (unsigned long long)g_ubpk_same, (unsigned long long)g_ubpk_diff);
    free(tmp);
}
// Whether this draw needs more from the inline updates deferred in the open pass than the uniform shadows give (see mtl_sub_update): a uniform binding they cover only in part whose rest
// cannot be read from memory (ubp_get; a binding counts only as far as the shader can read it, cb_len), a bindless handle in such a part, or their data read as vertices, indices, indirect
// arguments or a storage buffer. Then the pass ends first and the updates land before the draw, as before
static int ubd_buffer_texture_hit(int tid, int *is_tbuf) {   // caller holds g_rmu; metadata only, no texture creation inside an open pass
    if (tid < 0 || tid >= g_ntreg || !g_treg[tid].ok || g_treg[tid].gone) return 0;
    const tex_t *t = &g_treg[tid].t;
    if (t->d.target != NVN_TEXTURE_TARGET_BUFFER) return 0;
    if (is_tbuf) *is_tbuf = 1;
    int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    uint64_t lo = (uint64_t)(uintptr_t)t->mem, n = (uint64_t)t->d.width * (uint64_t)bpb;
    return n > UINT64_MAX - lo || ubd_overlaps_phys(lo, lo + n);
}
static int ubd_conflict_textures(__unsafe_unretained NvShader *sh, int st) {
    if (!g_nubd || (unsigned)st >= NVN_RESOURCE_STAGES) return 0;
    uint64_t fgen = fbc_gen_load();
    if (sh->ubdt_agen == g_args_gen[st] && sh->ubdt_fgen == fgen) return 0;
    const uint8_t *texs; int ntexs = sh_tex_list(sh, &texs);
    if (!ntexs) { sh->ubdt_agen = g_args_gen[st]; sh->ubdt_fgen = fgen; return 0; }   // no texture binding: nothing to look up, and no lock
    // Until any NVN_TEXTURE_TARGET_BUFFER texture is registered, no slot- or UBO-bound texture can be a buffer texture.
    // Check only static pool/handle buffer-texture bindings without taking g_rmu; registering a buffer texture sets g_has_tbuf_tex
    // (release) and bumps g_fbc_gen, invalidating every cached ubdt_fgen and ubsc_fgen.
    if (!atomic_load_explicit(&g_has_tbuf_tex, memory_order_acquire)) {
        int hit = 0;
        for (int ti = 0; ti < ntexs && !hit; ti++) {
            const nvn_rbind *b = &sh->rf.b[texs[ti]];
            if (b->kind == NVN_RB_TEXP) hit = b->f1d || b->dtt == MTLTextureTypeTextureBuffer;
            else if (b->kind == NVN_RB_TEXH || b->kind == NVN_RB_IMGP) hit = b->dtt == MTLTextureTypeTextureBuffer;
        }
        if (!hit) { sh->ubdt_agen = g_args_gen[st]; sh->ubdt_fgen = fgen; }
        else sh->ubdt_agen = 0;
        return hit;
    }
    int hit = 0, keep = 1, is_tbuf = 0;
    os_unfair_lock_lock(&g_rmu);
    for (int ti = 0; ti < ntexs && !hit; ti++) {
        const nvn_rbind *b = &sh->rf.b[texs[ti]];
        switch (b->kind) {
        case NVN_RB_TEXP: hit = b->f1d || b->dtt == MTLTextureTypeTextureBuffer; if (hit) keep = 0; break;
        case NVN_RB_TEXH: case NVN_RB_IMGP: hit = b->dtt == MTLTextureTypeTextureBuffer; if (hit) keep = 0; break;   // selected on the GPU: any update may overlap
        case NVN_RB_TEX: case NVN_RB_TBUF: hit = ubd_buffer_texture_hit(bound_tex_id(bound_tex(st, b->reg)), &is_tbuf); break;
        case NVN_RB_TEXU: case NVN_RB_TBUFU:
            keep = 0;
            for (int k = 0; k < (b->n ? b->n : 1) && !hit; k++) hit = ubd_buffer_texture_hit(ubo_tex_id(b->n ? ubo_handle(st, b->reg, b->off + 8u * (unsigned)k) : ubo_bind_handle(st, b)), &is_tbuf);
            break;
        case NVN_RB_IMG: hit = b->reg < 32 && ubd_buffer_texture_hit(bound_tex_id(bound_img(st, b->reg)), &is_tbuf); break;
        case NVN_RB_IMGU: keep = 0; hit = ubd_buffer_texture_hit(ubo_tex_id(ubo_handle(st, b->reg, b->off)), &is_tbuf); break;
        case NVN_RB_IMGQ: keep = 0; hit = ubd_buffer_texture_hit(ubo_tex_id(push_handle(st, b->off)), &is_tbuf); break;
        case NVN_RB_TEXD:
            for (int k = 0; k < b->n && k < 128 && !hit; k++) hit = ubd_buffer_texture_hit(bound_tex_id(bound_handle(S.tex[st][k] ? S.tex[st][k] : S.tex[st][NVN_SEPTEX_SLOT0 + k])), &is_tbuf);
            break;
        case NVN_RB_TEXA:
            keep = 0;
            for (int k = 0; k < b->n && !hit; k++) hit = ubd_buffer_texture_hit(bound_tex_id(c2_handle(st, b->off + 8u * (unsigned)k)), &is_tbuf);
            break;
        default: break;
        }
    }
    os_unfair_lock_unlock(&g_rmu);
    if (!hit && keep && !is_tbuf) { sh->ubdt_agen = g_args_gen[st]; sh->ubdt_fgen = fgen; }
    else sh->ubdt_agen = 0;
    return hit;
}
// Whether a storage buffer bound by address alone (NVN_RB_SBUFQ / NVN_RB_SBUFU) overlaps any deferred OP_UPDATE_UB.
// Uses mtl_pool_span so conflict checks never create chunks or promote a large pool before encoding.
static int ubd_sbuf_addr_hit(uint64_t addr) {
    if (!addr) return 0;
    uint64_t plo = 0, phi = 0;
    if (!mtl_pool_span(addr, &plo, &phi) || phi <= addr) return 0;
    return ubd_overlaps_phys(addr, phi);
}
static inline __attribute__((always_inline)) int ubd_conflict_b(__unsafe_unretained NvShader *sh, int st, const nvn_rbind *b) {   // one binding of ubd_conflict_sh_
    if (b->kind == NVN_RB_GMEM) { if (ubd_hits(0, UINT64_MAX)) return 1; return 0; }   // reads any pool
    if (b->kind == NVN_RB_SBUFQ) {
        uint64_t addr = 0; const uint8_t *pb = S.push[st == 5 ? 1 : 0];
        if (b->off + 8u <= sizeof S.push[0]) memcpy(&addr, pb + b->off, 8);
        return ubd_sbuf_addr_hit(ucb_handle_addr(addr));
    }
    if (b->reg >= 16) return 0;
    const p_bind_buf *u = b->kind == NVN_RB_SBUFP ? &S.ssbo[st][b->reg] : &S.ubo[st][b->reg];
    if (!u->addr) return 0;
    if (b->kind == NVN_RB_CBUF) { uint64_t g, ul = cb_len(sh, b->reg, u->size); const uint8_t *c;
        if (ul > UINT64_MAX - u->addr || ubd_alias_hits(u->addr, u->addr + ul)) return 1;
        if (ubd_hits(u->addr, u->addr + ul) && !ubd_covers(u->addr, u->addr + ul)) {
            g_ubd_partn++;
            if (!ubp_get(u->addr, u->addr + ul, &g, &c)) { g_ubp_refused++; return 1; }
            if (ubp_check_on()) { ubp_check(u->addr, u->addr + ul, c); return 1; } } }
    else if (b->kind == NVN_RB_TEXU || b->kind == NVN_RB_SAMPU || b->kind == NVN_RB_SBUFU || b->kind == NVN_RB_IMGU || b->kind == NVN_RB_TBUFU) { uint64_t h = u->addr + (b->n ? 0 : b->off), n = b->n ? 8ull * b->n : b->kind == NVN_RB_SBUFU ? 8 : 4; uint64_t g; const uint8_t *c;   // an array: its handles at 8k
        if (n > UINT64_MAX - h || ubd_alias_hits(h, h + n)) return 1;
        if (ubd_hits(h, h + n) && !ubd_covers(h, h + n)) { g_ubd_partn++; if (!ubp_get(h, h + n, &g, &c)) { g_ubp_refused++; return 1; } }
        if (b->soff && b->sreg < 16) { uint64_t h2 = S.ubo[st][b->sreg].addr + (b->soff - 1u);
            if (4ull > UINT64_MAX - h2 || ubd_alias_hits(h2, h2 + 4)) return 1;
            if (ubd_hits(h2, h2 + 4) && !ubd_covers(h2, h2 + 4)) { g_ubd_partn++; if (!ubp_get(h2, h2 + 4, &g, &c)) { g_ubp_refused++; return 1; } } }
        if (b->kind == NVN_RB_SBUFU) {
            if (b->n) { if (ubd_hits(0, UINT64_MAX)) return 1; }
            else { uint64_t addr = 0; ubo_read(st, b->reg, b->off, 8, &addr); if (ubd_sbuf_addr_hit(ucb_handle_addr(addr))) return 1; }
        } }
    else if (b->kind == NVN_RB_SBUFP) {
        if (u->size) { if (u->size > UINT64_MAX - u->addr || ubd_overlaps_phys(u->addr, u->addr + u->size)) return 1; }
        else if (ubd_sbuf_addr_hit(u->addr)) return 1;
    }
    else if (b->kind == NVN_RB_UBOP) { if (u->size && (u->size > UINT64_MAX - u->addr || ubd_overlaps_phys(u->addr, u->addr + u->size))) return 1; }
    return 0;
}
static int ubd_conflict_sh_(__unsafe_unretained NvShader *sh, int st) {
    if (ubd_conflict_textures(sh, st)) return 1;
    const uint8_t *bufs; int nbufs = sh_buf_list(sh, &bufs);   // the other kinds (samplers, textures by slot, the host's own blocks) are nothing to this walk
    for (int bi = 0; bi < nbufs; bi++) if (ubd_conflict_b(sh, st, &sh->rf.b[bufs[bi]])) return 1;
    return 0;
}
static int ubd_conflict_ubo(__unsafe_unretained NvShader *sh, int st, uint64_t kept_ugen) {   // only the bindings whose uniform slot changed since kept_ugen
    if (!sh->ubd_nu) {
        int n = 0;
        for (int i = 0; i < sh->rf.nb && n <= (int)sizeof sh->ubd_ix; i++) {
            const nvn_rbind *b = &sh->rf.b[i]; if (b->reg >= 16) continue;
            int k = b->kind;
            if (k == NVN_RB_CBUF || k == NVN_RB_UBOP || k == NVN_RB_TEXU || k == NVN_RB_SAMPU || k == NVN_RB_SBUFU || k == NVN_RB_IMGU || k == NVN_RB_TBUFU) {
                if (n < (int)sizeof sh->ubd_ix) sh->ubd_ix[n] = (uint8_t)i;
                n++;
            }
        }
        sh->ubd_nu = n > (int)sizeof sh->ubd_ix ? 0xff : (uint8_t)(n + 1);
        if (sh->ubd_nu == 0xff) return ubd_conflict_sh_(sh, st);
    }
    for (int j = 0; j < sh->ubd_nu - 1; j++) {
        const nvn_rbind *b = &sh->rf.b[sh->ubd_ix[j]];
        if (b->reg < 16 && g_ubo_sgen[st][b->reg] <= kept_ugen && (!b->soff || b->sreg >= 16 || g_ubo_sgen[st][b->sreg] <= kept_ugen)) continue;
        if (ubd_conflict_b(sh, st, b)) return 1;
    }
    return 0;
}
static int ubd_conflict_sh(__unsafe_unretained NvShader *sh, int st) {   // one stage's bindings (encode_args binds the vertex, fragment and compute stages)
    if ((unsigned)st >= NVN_RESOURCE_STAGES) return ubd_conflict_sh_(sh, st);
    uint64_t fgen = fbc_gen_load(), sgen = nvn_sparse_gen_fast();
    int env_ok = !g_ubd_has_alias && g_ubd_sparse_gen == sgen;
    if (sh->ubsc_ver == g_ubd_ver && sh->ubsc_sgen == sgen && sh->ubsc_agen == g_args_gen[st] && sh->ubsc_fgen == fgen) {
        uint64_t cur_ugen = sh->ubsc_use_env && env_ok ? g_args_ubd_ugen[st] : g_args_ugen[st];
        if (sh->ubsc_ugen == cur_ugen) return 0;
        if (sh->ubd_nu != 0xff) {
            uint64_t p0 = g_ubd_partn; int r = ubd_conflict_ubo(sh, st, sh->ubsc_ugen);
            if (!r && g_ubd_partn == p0) sh->ubsc_ugen = cur_ugen; else sh->ubsc_ver = 0;
            return r;
        }
    }
    // Fully covered deferred updates (ubd_covers == 1) depend only on (g_ubd_ver, sgen, bindings) and never read host memory,
    // so they are safe to cache across draws; only partial-cover ubp_get lookups (g_ubd_partn) depend on live GPU write hazards.
    uint64_t p0 = g_ubd_partn; int r = ubd_conflict_sh_(sh, st);
    if (!r && g_ubd_partn == p0 && sh->ubdt_agen == g_args_gen[st] && sh->ubdt_fgen == fgen) {
        int use_env = env_ok && args_cbuf_only(sh) && !sh->ab_hu_mask;   // a UBO holding handles or addresses (SBUFU) can move outside the updates' envelope while its target goes into it
        sh->ubsc_agen = g_args_gen[st]; sh->ubsc_ver = g_ubd_ver; sh->ubsc_sgen = sgen; sh->ubsc_fgen = fgen; sh->ubsc_use_env = (uint8_t)use_env;
        sh->ubsc_ugen = use_env ? g_args_ubd_ugen[st] : g_args_ugen[st];
    } else sh->ubsc_ver = 0;
    return r;
}
static __attribute__((noinline)) int ubd_conflict_slow(__unsafe_unretained NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    uint64_t sgen = nvn_sparse_gen_fast();
    if (g_vbuf_ubd_ver != g_ubd_ver || g_vbuf_ubd_sgen != sgen) { g_vbuf_ubd_clean = 0; g_vbuf_ubd_ver = g_ubd_ver; g_vbuf_ubd_sgen = sgen; }
    unsigned vm = pr && pr->sh[0] ? vs_streams(&pr->sh[0]->rf) : 0xffffu;
    for (unsigned m = vm & ~(unsigned)g_vbuf_ubd_clean; m; m &= m - 1) {
        int s_ = __builtin_ctz(m);
        uint64_t va = S.vbuf[s_].address, vsz = S.vbuf[s_].size;
        if (va && vsz && (vsz > UINT64_MAX - va || ubd_overlaps_phys(va, va + vsz))) return 1;
        g_vbuf_ubd_clean |= (uint16_t)(1u << s_);
    }
    if (di && di->ibuf) {
        if (di->ind) { if (ubd_sbuf_addr_hit(di->ibuf)) return 1; }
        else {
            uint64_t ib = di->count > 0 ? ((uint64_t)di->count << ((unsigned)di->itype <= 2 ? (unsigned)di->itype : 2u)) : 0;
            if (ib && (ib > UINT64_MAX - di->ibuf || ubd_overlaps_phys(di->ibuf, di->ibuf + ib))) return 1;
        }
    }
    uint64_t ind = dw ? dw->ind : di ? di->ind : 0;
    if (ind && (32ull > UINT64_MAX - ind || ubd_overlaps_phys(ind, ind + 32))) return 1;
    for (int st = 0; pr && st < 2; st++) if (pr->sh[st] && ubd_conflict_sh(pr->sh[st], st)) return 1;
    return 0;
}
static inline __attribute__((always_inline)) int ubd_conflict(__unsafe_unretained NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    uint64_t sgen = nvn_sparse_gen_fast();
    if (__builtin_expect(pr && g_vbuf_ubd_ver == g_ubd_ver && g_vbuf_ubd_sgen == sgen, 1)) {
        __unsafe_unretained NvShader *vs = pr->sh[0], *fs = pr->sh[1];
        unsigned vm = vs ? vs_streams(&vs->rf) : 0xffffu;
        if (__builtin_expect(!(vm & ~(unsigned)g_vbuf_ubd_clean), 1)) {
            uint64_t ib = di ? di->ibuf : 0, ib_bytes = di && !di->ind && di->count > 0 ? ((uint64_t)di->count << ((unsigned)di->itype <= 2 ? (unsigned)di->itype : 2u)) : 0;
            uint64_t ind = dw ? dw->ind : di ? di->ind : 0;
            int env_ok = !g_ubd_has_alias && g_ubd_sparse_gen == sgen;
            if (__builtin_expect((!ib || (env_ok && !di->ind && (!ib_bytes || (ib_bytes <= UINT64_MAX - ib && (ib + ib_bytes <= g_ubd_env_lo || ib >= g_ubd_env_hi))))) &&
                                 (!ind || (env_ok && 32ull <= UINT64_MAX - ind && (ind + 32ull <= g_ubd_env_lo || ind >= g_ubd_env_hi))), 1)) {
                uint64_t ver = g_ubd_ver, fgen = fbc_gen_load();
                int vs_ok = !vs || (vs->ubsc_ver == ver && vs->ubsc_sgen == sgen && vs->ubsc_agen == g_args_gen[0] && vs->ubsc_fgen == fgen &&
                                    vs->ubsc_ugen == (vs->ubsc_use_env && env_ok ? g_args_ubd_ugen[0] : g_args_ugen[0]));
                int fs_ok = !fs || (fs->ubsc_ver == ver && fs->ubsc_sgen == sgen && fs->ubsc_agen == g_args_gen[1] && fs->ubsc_fgen == fgen &&
                                    fs->ubsc_ugen == (fs->ubsc_use_env && env_ok ? g_args_ubd_ugen[1] : g_args_ugen[1]));
                if (__builtin_expect(vs_ok && fs_ok, 1)) return 0;
            }
        }
    }
    return ubd_conflict_slow(pr, dw, di);
}
// The same for a dispatch: updates kept past their pass (DM_NVN_UB_LAZY) land before a dispatch that reads or writes their memory through a storage buffer or its indirect arguments, or reads a
// part of a uniform binding the shadows cannot give (else they would land after it, at the next copy into the encoder it shares, dispatch_enc). Uniform reads they cover take shadows (encode_args)
static int ubd_conflict_cs(NvShader *cs, uint64_t ind) { return (ind && (12ull > UINT64_MAX - ind || ubd_overlaps_phys(ind, ind + 12))) || ubd_conflict_sh(cs, 5); }
// Whether a draw or dispatch can read or overwrite backing storage with deferred rt_mirror writes (g_rtmd).
static int rtmd_sbuf_addr_hit(uint64_t addr) {
    if (!addr) return 0;
    uint64_t plo = 0, phi = 0;
    if (!mtl_pool_span(addr, &plo, &phi) || phi <= addr) return 1;
    return rtmd_hits_range(addr, phi);
}
static int rtmd_conflict_sh(__unsafe_unretained NvShader *sh, int st) {
    if (!sh || sh->stage >= 6) return 0;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        switch (b->kind) {
            case NVN_RB_GMEM: case NVN_RB_IMGU: case NVN_RB_IMGQ: case NVN_RB_IMGP: case NVN_RB_TBUFU:
                return 1;
            case NVN_RB_IMG:
                if (b->rw) return 1;
                if (b->reg < 32) {
                    int tid = bound_tex_id(bound_img(sh->stage, b->reg));
                    if (tid >= 0) {
                        os_unfair_lock_lock(&g_rmu); tex_t t = tid < g_ntreg && g_treg[tid].ok ? g_treg[tid].t : (tex_t){0}; os_unfair_lock_unlock(&g_rmu);
                        if (t.serial && rtmd_overlaps_alias(&t)) return 1;
                    }
                }
                break;
            case NVN_RB_TBUF: {
                int tid = bound_tex_id(bound_tex(sh->stage, b->reg));
                if (tid >= 0) {
                    os_unfair_lock_lock(&g_rmu); tex_t t = tid < g_ntreg && g_treg[tid].ok ? g_treg[tid].t : (tex_t){0}; os_unfair_lock_unlock(&g_rmu);
                    if (t.serial && rtmd_overlaps_tex(&t)) return 1;
                }
                break;
            }
            case NVN_RB_SBUFQ: {
                uint64_t addr = 0; const uint8_t *pb = S.push[st == 5 ? 1 : 0];
                if (b->off + 8u <= sizeof S.push[0]) memcpy(&addr, pb + b->off, 8);
                if (rtmd_sbuf_addr_hit(ucb_handle_addr(addr))) return 1;
                break;
            }
            case NVN_RB_SBUFU: {
                if (b->n || b->reg >= 16) return 1;
                const p_bind_buf *u = &S.ubo[st][b->reg];
                if (u->addr) {
                    uint64_t ul = u->size ? u->size : 1;
                    if (rtmd_hits_range(u->addr, u->addr + ul)) return 1;
                    uint64_t addr = 0; ubo_read(st, b->reg, b->off, 8, &addr);
                    if (rtmd_sbuf_addr_hit(ucb_handle_addr(addr))) return 1;
                }
                break;
            }
            case NVN_RB_SBUFP:
                if (b->reg < 16) {
                    const p_bind_buf *u = &S.ssbo[st][b->reg];
                    if (u->addr && (u->size ? rtmd_hits_range(u->addr, u->addr + u->size) : rtmd_sbuf_addr_hit(u->addr))) return 1;
                }
                break;
            case NVN_RB_CBUF: case NVN_RB_UBOP: case NVN_RB_TEXU: case NVN_RB_SAMPU:
                if (b->reg < 16) {
                    const p_bind_buf *u = &S.ubo[st][b->reg];
                    uint64_t ul = b->kind == NVN_RB_CBUF ? cb_len(sh, b->reg, u->size) : (u->size ? u->size : 1);
                    if (u->addr && rtmd_hits_range(u->addr, u->addr + ul)) return 1;
                }
                break;
            default: break;
        }
    }
    return 0;
}
static int rtmd_conflict_prog(__unsafe_unretained NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    if (!pr) return 1;
    unsigned vm = pr->sh[0] ? vs_streams(&pr->sh[0]->rf) : 0xffffu;
    for (unsigned m = vm; m; m &= m - 1) {
        int s_ = __builtin_ctz(m);
        uint64_t va = S.vbuf[s_].address, vsz = S.vbuf[s_].size;
        if (va && vsz && (vsz > UINT64_MAX - va || rtmd_hits_range(va, va + vsz))) return 1;
    }
    if (di && di->ibuf) {
        if (di->ind) { if (rtmd_sbuf_addr_hit(di->ibuf)) return 1; }
        else { uint64_t ib = (uint64_t)di->count * 4; if (ib > UINT64_MAX - di->ibuf || rtmd_hits_range(di->ibuf, di->ibuf + ib)) return 1; }
    }
    uint64_t ind = dw ? dw->ind : di ? di->ind : 0; if (ind && rtmd_sbuf_addr_hit(ind)) return 1;
    uint64_t cnt = dw ? dw->mdi_cnt : di ? di->mdi_cnt : 0; if (cnt && rtmd_hits_range(cnt, cnt + 4)) return 1;
    for (int st = 0; st < 5; st++) if (pr->sh[st] && rtmd_conflict_sh(pr->sh[st], st)) return 1;
    return 0;
}
static int bcp_sbuf_addr_hit(uint64_t addr) {
    if (!addr) return 0;
    uint64_t plo = 0, phi = 0;
    if (!mtl_pool_span(addr, &plo, &phi) || phi <= addr) return 1;
    return bcp_pend_hits_range(addr, phi);
}
static int bcp_tid_hits(int tid, int include_written) {
    if (tid < 0) return 0;
    os_unfair_lock_lock(&g_rmu);
    tex_t t = tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone ? g_treg[tid].t : (tex_t){0};
    os_unfair_lock_unlock(&g_rmu);
    if (!t.mem) return 0;
    return include_written ? bcp_pend_hits_tex(&t) : bcp_pend_hits_other(&t);
}
// Whether a compute dispatch can observe any deferred compressed-alias write (g_bcp_pend): direct/UBO/push/array texture or image binding touching the
// other side (or an overlapping texture other than the written side itself), bindless pool after a cache-invalidating barrier/submission boundary, or
// raw/buffer/indirect memory reads overlapping a CPU-mirrored (gsb_target) compressed-alias partner.
static int bcp_conflict_cs(NvShader *cs, uint64_t ind) {
    if (!g_nbcp || !cs) return 0;
    int any_bar = bcp_pend_any_bar();
    int any_gsb = any_bar && bcp_pend_any_gsb();
    if (ind && any_gsb && bcp_pend_hits_range(ind, ind + 12)) return 1;
    for (int i = 0; i < cs->rf.nb; i++) {
        const nvn_rbind *b = &cs->rf.b[i];
        switch (b->kind) {
            case NVN_RB_TEX:
                if (bcp_tid_hits(bound_tex_id(bound_tex(5, b->reg)), 0)) return 1;
                break;
            case NVN_RB_TEXU:
                if (any_gsb && b->reg < 16) {
                    const p_bind_buf *u = &S.ubo[5][b->reg];
                    uint64_t ul = u->size ? u->size : 1;
                    if (u->addr && bcp_pend_hits_range(u->addr, u->addr + ul)) return 1;
                }
                if (!b->n) {
                    if (bcp_tid_hits(ubo_tex_id(ubo_bind_handle(5, b)), 0)) return 1;
                } else {
                    for (int k = 0; k < b->n; k++) if (bcp_tid_hits(ubo_tex_id(ubo_handle(5, b->reg, b->off + 8 * k)), 0)) return 1;
                }
                break;
            case NVN_RB_TEXD:
                for (int k = 0; k < b->n; k++) {
                    uint64_t hk = k < 128 ? (S.tex[5][k] ? S.tex[5][k] : S.tex[5][NVN_SEPTEX_SLOT0 + k]) : 0;
                    if (bcp_tid_hits(bound_tex_id(bound_handle(hk)), 0)) return 1;
                }
                break;
            case NVN_RB_TEXA:
                for (int k = 0; k < b->n; k++) if (bcp_tid_hits(bound_tex_id(c2_handle(5, b->off + 8u * k)), 0)) return 1;
                break;
            case NVN_RB_TEXH: {
                if (b->reg >= 16) break;
                const p_bind_buf *u = &S.ubo[5][b->reg];
                uint32_t bytes = u->addr && u->size > b->off ? (uint32_t)MIN(u->size - b->off, 65536u) & ~7u : 0;
                if (any_gsb && u->addr && u->size && bcp_pend_hits_range(u->addr, u->addr + u->size)) return 1;
                static uint8_t hbuf[65536];
                for (uint32_t off = 0; off < bytes; off += 4096) ubo_read(5, b->reg, b->off + off, MIN(bytes - off, 4096u), hbuf + off);
                const uint32_t *hw = (const uint32_t *)hbuf;
                for (uint32_t k = 0; k < bytes / 8; k++) if (hw[k * 2] && bcp_tid_hits(ubo_tex_id(hw[k * 2]), 0)) return 1;
                break;
            }
            case NVN_RB_IMG:
                if (b->reg < 32 && bcp_tid_hits(bound_tex_id(bound_img(5, b->reg)), 0)) return 1;
                break;
            case NVN_RB_IMGU:
                if (bcp_tid_hits(ubo_tex_id(ubo_handle(5, b->reg, b->off)), 0)) return 1;
                break;
            case NVN_RB_IMGQ:
                if (bcp_tid_hits(ubo_tex_id(push_handle(5, b->off)), 0)) return 1;
                break;
            case NVN_RB_TEXP: case NVN_RB_IMGP:
                if (any_bar) return 1;
                break;
            case NVN_RB_GMEM: case NVN_RB_TBUFU:
                if (any_gsb) return 1;
                break;
            case NVN_RB_TBUF:
                if (any_gsb && bcp_tid_hits(bound_tex_id(bound_tex(5, b->reg)), 1)) return 1;
                break;
            case NVN_RB_SBUFQ:
                if (any_gsb) {
                    uint64_t addr = 0; const uint8_t *pb = S.push[1];
                    if (b->off + 8u <= sizeof S.push[0]) memcpy(&addr, pb + b->off, 8);
                    if (bcp_sbuf_addr_hit(ucb_handle_addr(addr))) return 1;
                }
                break;
            case NVN_RB_SBUFU:
                if (any_gsb) {
                    if (b->n || b->reg >= 16) return 1;
                    const p_bind_buf *u = &S.ubo[5][b->reg];
                    if (u->addr) {
                        uint64_t ul = u->size ? u->size : 1;
                        if (bcp_pend_hits_range(u->addr, u->addr + ul)) return 1;
                        uint64_t addr = 0; ubo_read(5, b->reg, b->off, 8, &addr);
                        if (bcp_sbuf_addr_hit(ucb_handle_addr(addr))) return 1;
                    }
                }
                break;
            case NVN_RB_SBUFP:
                if (any_gsb && b->reg < 16) {
                    const p_bind_buf *u = &S.ssbo[5][b->reg];
                    if (u->addr && (u->size ? bcp_pend_hits_range(u->addr, u->addr + u->size) : bcp_sbuf_addr_hit(u->addr))) return 1;
                }
                break;
            case NVN_RB_CBUF: case NVN_RB_UBOP: case NVN_RB_SAMPU:
                if (any_gsb && b->reg < 16) {
                    const p_bind_buf *u = &S.ubo[5][b->reg];
                    uint64_t ul = b->kind == NVN_RB_CBUF ? cb_len(cs, b->reg, u->size) : (u->size ? u->size : 1);
                    if (u->addr && bcp_pend_hits_range(u->addr, u->addr + ul)) return 1;
                }
                break;
            default: break;
        }
    }
    return 0;
}
static int rtmd_conflict_cs(NvShader *cs, uint64_t ind) { return (ind && rtmd_hits_range(ind, ind + 12)) || rtmd_conflict_sh(cs, 5); }
// Draws of an indirect-count multi-draw (hle_nvn.c nvnCommandBufferMultiDrawElementsIndirectCount): draw i is made only while i < the u32 count the game's GPU culling wrote earlier in the
// submission. Metal cannot skip draws by a count in GPU memory. Most such draws are masked on the GPU (mdx_run below); the rest (quads, fans and 8-bit indices, whose records ixc_run
// converts, and records or counts in no Metal buffer) wait here: before the first such draw after GPU writes (a dispatch, copy, update or fill since the last wait, g_wr_epoch; or a new
// submission) the replay ends the render pass, commits what it has encoded and waits for it, then reads the count on the CPU; later draws of the group use the same value
static uint64_t g_mdi_waits, g_mdi_epoch = ~0ull, g_mdi_sub, g_mdi_addr, g_mdi_wr = ~0ull; static uint32_t g_mdi_count;
static void mdi_wait(void) {
    int ok = gpu_read_wait(WS_MDI);
    if (!ok) RED_ONCE(97, "indirect-count multi-draw: the GPU did not finish within 10 s; the count is read anyway");
    if (!g_mdi_waits++) MLOG("indirect-count multi-draw: first wait for the GPU-written count at frame %llu pass %llu", (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass);
}
static uint32_t mdi_count(uint64_t cnt) {
    if (cnt != g_mdi_addr || g_mdi_epoch != g_wr_epoch || g_mdi_sub != g_sub_serial) {
        // no write since this submission's last drain can have changed the count (drw_valid): read it without another
        int fresh = drw_valid() && !drw_hits(cnt, 4) && !nvn_sparse_alias(cnt, cnt + 4);
        if (!fresh && (g_mdi_epoch != g_wr_epoch || g_mdi_sub != g_sub_serial)) { mdi_wait(); g_mdi_epoch = g_wr_epoch; g_mdi_sub = g_sub_serial; g_mdi_wr = g_vbuf_write_epoch; }
        uint32_t v = 0;
        if (nvn_host_readable(cnt, 4)) memcpy(&v, (const void *)(uintptr_t)cnt, 4);
        else RED_ONCE(98, "indirect-count multi-draw: the count at %#llx is in an unmapped page of a sparse pool, nothing drawn", (unsigned long long)cnt);
        g_mdi_addr = cnt; g_mdi_count = v;
    }
    return g_mdi_count;
}
static int mdi_live(uint64_t cnt, int i) { return (uint32_t)i < mdi_count(cnt); }
// Resolve DrawElementsIndirect into a direct indexed draw on an unpromoted BIG_MIN chunked pool (small_working_set):
// reads {count, instances, firstIndex, baseVertex, baseInstance} once per GPU write epoch so the index buffer resolves
// a bounded stride chunk instead of promoting and wiring the whole multi-GB pool (issue #4250).
// Returns: 1 = resolved into *out, 0 = empty / past indirect count (skip draw), -1 = unreadable or out of range (fall back).
static int big_ind_resolve(const p_draw_idx *di, p_draw_idx *out) {
    if (di->mdi_cnt) sub_haz_span(di->mdi_cnt, 4, SUB_HAZ_BUF_READ);
    sub_haz_span(di->ind, 20, SUB_HAZ_BUF_READ);
    if (di->mdi_cnt && !mdi_live(di->mdi_cnt, di->mdi_i)) return 0;
    int fresh = drw_valid() && !drw_hits_backing(di->ind, 20) && !nvn_sparse_alias(di->ind, di->ind + 20);
    if (!fresh && (g_mdi_epoch != g_wr_epoch || g_mdi_sub != g_sub_serial || (g_mdi_wr != ~0ull && g_mdi_wr != g_vbuf_write_epoch))) {
        mdi_wait();
        g_mdi_epoch = g_wr_epoch; g_mdi_sub = g_sub_serial; g_mdi_wr = g_vbuf_write_epoch;
    }
    if (!mtl_addr_known(di->ind, 20) || !nvn_host_readable(di->ind, 20)) return -1;
    uint32_t a[5] = {0};
    memcpy(a, (const void *)(uintptr_t)di->ind, 20);
    if (!a[0] || !a[1]) return 0;
    if (a[0] > INT32_MAX || a[1] > INT32_MAX || (unsigned)di->itype > 2) return -1;
    uint64_t first_bytes = (uint64_t)a[2] << di->itype;
    uint64_t count_bytes = (uint64_t)a[0] << di->itype;
    if (first_bytes > UINT64_MAX - di->ibuf || count_bytes > UINT64_MAX - (di->ibuf + first_bytes)) return -1;
    if (!mtl_addr_known(di->ibuf + first_bytes, count_bytes)) return -1;
    *out = *di;
    out->count = (int32_t)a[0];
    out->instances = (int32_t)a[1];
    out->ibuf = di->ibuf + first_bytes;
    out->base_vertex = (int32_t)a[3];
    out->base_instance = (int32_t)a[4];
    out->ind = 0;
    out->mdi_cnt = 0;
    out->mdi_i = 0;
    static uint64_t n_res;
    if (!n_res++) MLOG("indirect indexed draw on chunked large pool: resolved extent from indirect record (%u indices, first %u, %u-byte) without promoting whole pool", a[0], a[2], 1u << di->itype);
    return 1;
}
// ---------- Indirect-count multi-draws masked on the GPU ----------
// The wait above held the submitting thread for the GPU at every GPU-driven pass: in Monster Hunter Rise's Kamura Village, 14 of the 20 ms a submission took on an iPhone were that wait
// (6 ms of work), and the game ran at 36–54 fps. Instead a compute pass copies each such draw's record into the frame arena, or zeros for a draw past the count, and the draw reads the copy:
// past the count it draws nothing, and the CPU never waits. As in ixc_run, a compute pass cannot run inside a render pass: at the first such draw with no copy yet, mdx_run copies it and every
// such draw after it in replay order up to the next write that could change a record or count (a dispatch, copy, fill or texture → buffer copy, which bump g_mdx_epoch; a uniform update only
// when it covers one: g_mdx_stop), so only a draw met inside an open render pass splits it. Copies are found by record, count address and draw index (mdx_idx) in an open-addressing table, valid for one g_mdx_tag
// (Kamura Village draws the same records with two counts between the same writes: keyed by the record alone, the second multi-draw found no copy and waited for the GPU each frame)
#define MDX_SLOTS 65536   // a power of two; a scan fills at most a quarter
#define MDXR_SLOTS 128    // contiguous OP_MULTI_DRAW ranges masked per epoch via mdx_mask_range / GPU ICB (zero g_mdx table pollution)
enum { MDX_ICB_MIN = 8, ICB_SLOTS = 8, ICB_CAP_INIT = 16384, ICB_CAP_MAX = 262144 };
static int g_mdi_icb = -1;
static inline int mdi_icb_on(void) {
    if (__builtin_expect(g_mdi_icb >= 0, 1)) return g_mdi_icb;
    const char *e = getenv("DM_NVN_MDI_ICB");
    g_mdi_icb = !(e && !strcmp(e, "0"));
    if (!g_mdi_icb) MLOG("DM_NVN_MDI_ICB=0: OP_MULTI_DRAW uses per-draw indirect masking instead of GPU ICB (diagnostic)");
    return g_mdi_icb;
}
static const p_multi_draw *g_mdx_range;   // only while replaying a compact range through the GPU mask
static uint64_t g_mdx_range_out;          // GPU address of the current record inside a contiguous mdx_mask_range / sib_plan_range output buffer
static uint32_t g_mdx_range_words;        // mdx.metal words used to populate g_mdx_range_out (distinguishes native vs pv_mesh grid)
static uint64_t g_mdx_range_ib_gpu, g_mdx_range_ib_len;   // compacted sparse index buffer for g_mdx_range (0 when non-sparse)
static __unsafe_unretained id<MTLIndirectCommandBuffer> g_mdx_icb;   // active GPU-encoded ICB for the current draw_multi call (nil when not using ICB)
static uint64_t g_mdx_icb_range_gpu;      // GPU address of MTLIndirectCommandBufferExecutionRange for g_mdx_icb
static int g_mdx_icb_reject;              // set by draw_body if an unexpected non-ICB draw mode is entered; draw_multi falls back to mdx_mask_range
typedef struct { uint64_t ind, cnt, out, tag, ibuf, ib_gpu, ib_len; uint32_t words, i; uint8_t itype; } mdx_ent;   // out: GPU address of the copy, 0 when the record or count is in no Metal buffer (those draws wait, mdi_live); words: full mdx.metal words (low 3 bits word count + high bits for pre-Apple10 pv_mesh); i: mdx_idx
typedef struct { uint64_t ind, cnt, out, tag, ibuf, ib_gpu, ib_len, icb_range_gpu; void *icb; int64_t stride; uint32_t max_n, words; uint8_t itype, prim, use_icb; } mdxr_ent;   // contiguous OP_MULTI_DRAW range: either masked into 48-byte-spaced records at out, or GPU-encoded into icb at icb_range_gpu
typedef struct { uint64_t ind, site, gpu, tag; void *buf; uint8_t *cpu; } mdx_c0_ent;   // per-draw c0 slice whose +DMSH_C0_MESH_DIM mdx_mask filled on the GPU
static mdx_ent g_mdx[MDX_SLOTS]; static mdx_c0_ent g_mdx_c0[MDX_SLOTS]; static mdxr_ent g_mdxr[MDXR_SLOTS]; static int g_mdx_n, g_mdx_c0_n, g_mdxr_n; static uint64_t g_mdx_tag = 1, g_mdx_ep = ~0ull, g_mdx_sub, g_mdx_sparse, g_mdx_runs, g_mdx_splits, g_mdx_draws, g_mdx_fast, g_mdx_pre, g_mdx_icb_calls, g_mdx_icb_max, g_mdx_wr = ~0ull; static const uint8_t *g_mdx_stop;
// Sparse indirect index buffer compaction (dm/gfx/msl/mdx.metal sib_plan / sib_plan_range / sib_copy):
// When an indirect indexed draw's index buffer lies inside a sparse virtual pool with mapped runs beyond its first
// contiguous Metal buffer (e.g. a virtual geometry pool with an unmapped hole between vertex and index regions),
// GPU-side compaction copies each live draw's indices through the sparse page table into a per-submission linear
// staging buffer and rewrites firstIndex, with zero CPU-GPU wait and zero extra wired RAM for unmapped holes.
static int ib_is_sparse(uint64_t ibuf) {
    if (!ibuf || !nvn_sparse_gen()) return 0;
    static struct { uint64_t ibuf, sgen, pgen; int8_t val; } memo[64];
    uint64_t sg = nvn_sparse_gen(), pg = pool_gen_cur();
    unsigned slot = (unsigned)(((ibuf >> 12) * 0x9E3779B97F4A7C15ull) >> (64 - 6));
    if (memo[slot].ibuf == ibuf && memo[slot].sgen == sg && memo[slot].pgen == pg) return memo[slot].val;
    int val = 0;
    uint64_t span = nvn_vpool_mapped_span(ibuf);
    if (span) {
        // Read-only contiguous-run check (mtl_pool_span) avoids materializing a giant unused
        // REACH_SPAN MTLBuffer when the sparse virtual pool has an unmapped hole before page_top.
        uint64_t clo = 0, chi = 0;
        if (!mtl_pool_span(ibuf, &clo, &chi) || chi < ibuf || chi - ibuf < span) val = 1;
    }
    memo[slot] = (typeof(memo[0])){ibuf, sg, pg, (int8_t)val};
    return val;
}
enum { SIB_MAPS = 16, SIB_SLOTS = 8 };
static const uint64_t SIB_POOL_SPAN_MAX = 4ull << 30;   // share one page table per sparse virtual pool up to 4 GiB mapped span (<= 8 MiB table)
static struct {
    uint64_t base, end, pool_gen, sparse_gen, vmap_gen, phys_gen;
    uint32_t page_cnt;
    uint8_t has_shadow;
    __strong id<MTLBuffer> pages;
} g_sib_maps[SIB_MAPS];
static unsigned g_sib_maps_rr;
static int sib_pages_for(uint64_t addr, uint64_t *pg_gpu, uint32_t *pg_off, uint32_t *pg_cnt) {
    uint64_t vg = nvn_sparse_gen();
    if (!vg || !addr) return 0;
    uint64_t pg = pool_gen_cur();
    // Fast path: reuse an existing pool-covering page table without taking g_vp_mu.
    for (int i = 0; i < SIB_MAPS; i++) {
        typeof(g_sib_maps[0]) *e = &g_sib_maps[i];
        if (e->pool_gen == pg && e->sparse_gen == vg && addr >= e->base && addr < e->end) {
            if (!e->pages || !e->page_cnt) return 0;
            uint64_t pidx = (addr - e->base) >> 12;
            if (pidx >= e->page_cnt) return 0;
            *pg_gpu = e->pages.gpuAddress + pidx * sizeof(uint64_t);
            *pg_off = (uint32_t)(addr & 0xFFFu);
            *pg_cnt = (uint32_t)(e->page_cnt - pidx);
            return 1;
        }
    }
    uint64_t lo = 0, hi = 0, vmgen = 0;
    int hsh = 0;
    if (!nvn_vpool_mapped_bounds(addr, &lo, &hi, &vmgen, &hsh) || addr >= hi) return 0;
    if (hi - lo > SIB_POOL_SPAN_MAX) lo = addr & ~0xFFFull;
    uint64_t phys_pg = atomic_load_explicit(&g_phys_pool_gen, memory_order_acquire);
    // Medium path: if another sparse virtual pool streamed (bumping global sgen/pgen) but this
    // pool's own map_gen and physical backing pools did not change, keep the existing page table.
    if (!hsh) {
        for (int i = 0; i < SIB_MAPS; i++) {
            typeof(g_sib_maps[0]) *e = &g_sib_maps[i];
            if (!e->has_shadow && e->pages && e->vmap_gen == vmgen && e->phys_gen == phys_pg
                    && e->base == lo && e->end == hi && addr >= e->base && addr < e->end) {
                e->pool_gen = pg; e->sparse_gen = vg;
                uint64_t pidx = (addr - e->base) >> 12;
                if (pidx >= e->page_cnt) return 0;
                *pg_gpu = e->pages.gpuAddress + pidx * sizeof(uint64_t);
                *pg_off = (uint32_t)(addr & 0xFFFu);
                *pg_cnt = (uint32_t)(e->page_cnt - pidx);
                return 1;
            }
        }
    }
    uint64_t span = hi - lo;
    id<MTLBuffer> table = nil;
    uint32_t count = 0;
    if (span) {
        const uint8_t **source = nvn_sparse_buffer_pages(lo, &span, 0);
        if (source) {
            uint64_t n = sp_pages_n(lo, span);
            if (n <= UINT32_MAX) {
                count = (uint32_t)n;
                table = [g_dev newBufferWithLength:n * sizeof(uint64_t) options:MTLResourceStorageModeShared];
                if (!table) MDIE("sparse index page table of %llu pages", (unsigned long long)n);
                uint64_t *page = table.contents;
                for (uint64_t i = 0; i < n;) {
                    if (!source[i]) { page[i++] = 0; continue; }
                    uint64_t end = i + 1;
                    while (end < n && (uintptr_t)source[end] == (uintptr_t)source[end - 1] + 0x1000) end++;
                    // Resolve per backing buffer so page-table construction never materializes a cross-segment REACH_SPAN.
                    while (i < end) {
                        void *buf; uint64_t off, gpu, blen = 0;
                        if (!mtl_gpu_addr_len((uintptr_t)source[i], 0x1000, &buf, &off, &gpu, &blen)) { page[i++] = 0; continue; }
                        uint64_t avail = blen > off ? (blen - off) >> 12 : 1;
                        uint64_t step = avail ? MIN(end - i, avail) : 1;
                        for (uint64_t j = 0; j < step; j++) page[i + j] = gpu + (j << 12);
                        i += step;
                    }
                }
                res_add(table); res_commit();
            }
            free(source);
        }
    }
    int slot = -1;
    for (int i = 0; i < SIB_MAPS; i++) {
        if (!g_sib_maps[i].pages || g_sib_maps[i].pool_gen != pg || g_sib_maps[i].sparse_gen != vg) { slot = i; break; }
    }
    if (slot < 0) slot = (int)((g_sib_maps_rr++) & (SIB_MAPS - 1));
    typeof(g_sib_maps[0]) *e = &g_sib_maps[slot];
    if (e->pages) defer_obj_release(e->pages);
    e->base = lo; e->end = lo + span; e->pool_gen = pg; e->sparse_gen = vg;
    e->vmap_gen = vmgen; e->phys_gen = phys_pg; e->has_shadow = (uint8_t)(hsh != 0);
    e->page_cnt = count; e->pages = table;
    if (!table || !count || addr < lo || addr >= lo + span) return 0;
    uint64_t pidx = (addr - lo) >> 12;
    if (pidx >= count) return 0;
    *pg_gpu = table.gpuAddress + pidx * sizeof(uint64_t);
    *pg_off = (uint32_t)(addr & 0xFFFu);
    *pg_cnt = (uint32_t)(count - pidx);
    return 1;
}
typedef struct { __strong id<MTLBuffer> ib, jobs, curs; uint64_t sub; _Atomic int in_use; } sib_slot;
static sib_slot g_sib_ring[SIB_SLOTS];
static sib_slot *g_sib_cur;
static _Atomic uint64_t g_sib_ib_cap = 16ull << 20;
static _Atomic uint32_t g_sib_jobs_cap = 32768u;
static uint64_t g_sib_ce_sub;
static const void *g_sib_ce_last;
static sib_slot *sib_acquire(void) {
    if (g_sib_cur && g_sib_cur->sub == g_sub_serial) return g_sib_cur;
    sib_slot *s = NULL;
    for (int pass = 0; pass < 2 && !s; pass++) {
        for (int i = 0; i < SIB_SLOTS; i++) {
            int expected = 0;
            if (atomic_compare_exchange_strong_explicit(&g_sib_ring[i].in_use, &expected, 1, memory_order_acq_rel, memory_order_relaxed)) {
                s = &g_sib_ring[i]; break;
            }
        }
        if (!s && g_fence) mtl_wait_at(g_fence, UINT64_MAX, WS_ALLOC);
    }
    if (!s) MDIE("sparse indirect index staging ring exhausted");
    uint64_t want_ib = atomic_load_explicit(&g_sib_ib_cap, memory_order_relaxed);
    uint32_t want_jobs = atomic_load_explicit(&g_sib_jobs_cap, memory_order_relaxed);
    int added = 0;
    if (!s->ib || s->ib.length < want_ib) {
        if (s->ib) defer_obj_release(s->ib);
        s->ib = [g_dev newBufferWithLength:(NSUInteger)want_ib options:MTLResourceStorageModePrivate];
        if (!s->ib) MDIE("sparse indirect index staging buffer (%llu bytes)", (unsigned long long)want_ib);
        s->ib.label = @"SIB compact indices"; res_add(s->ib); added = 1;
    }
    size_t jbytes = (size_t)want_jobs * 32u;
    if (!s->jobs || s->jobs.length < jbytes) {
        if (s->jobs) defer_obj_release(s->jobs);
        s->jobs = [g_dev newBufferWithLength:jbytes options:MTLResourceStorageModePrivate];
        if (!s->jobs) MDIE("sparse indirect index job buffer (%zu bytes)", jbytes);
        s->jobs.label = @"SIB copy jobs"; res_add(s->jobs); added = 1;
    }
    if (!s->curs) {
        s->curs = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
        if (!s->curs) MDIE("sparse indirect index cursor buffer");
        s->curs.label = @"SIB cursors"; res_add(s->curs); added = 1;
    }
    if (added) res_commit();
    uint32_t *c = (uint32_t *)s->curs.contents;
    c[0] = 0; c[1] = 0; c[2] = 0; c[3] = (uint32_t)MIN((uint64_t)s->ib.length, (uint64_t)UINT32_MAX);
    s->sub = g_sub_serial;
    g_sib_cur = s;
    id<MTLBuffer> curs_keep = s->curs;
    [g_commit_blocks addObject:^{
        const uint32_t *cc = (const uint32_t *)curs_keep.contents;
        uint32_t ob = cc[1], oj = cc[2];
        if (ob) {
            uint64_t cur = atomic_load_explicit(&g_sib_ib_cap, memory_order_relaxed);
            if (cur < (128ull << 20)) atomic_store_explicit(&g_sib_ib_cap, cur * 2, memory_order_relaxed);
            static int n; if (n++ < 4) MLOG("sparse indirect index staging overflowed %llu MB; growing buffer", (unsigned long long)(cur >> 20));
        }
        if (oj) {
            uint32_t cur = atomic_load_explicit(&g_sib_jobs_cap, memory_order_relaxed);
            if (cur < 262144u) atomic_store_explicit(&g_sib_jobs_cap, cur * 2, memory_order_relaxed);
            static int n; if (n++ < 4) MLOG("sparse indirect index job list overflowed %u jobs; growing buffer", cur);
        }
        atomic_store_explicit(&s->in_use, 0, memory_order_release);
    }];
    return s;
}
// Per-submission ring of private MTLIndirectCommandBuffers for GPU-encoded OP_MULTI_DRAW (dm/gfx/msl/mdx.metal icb_plan / icb_encode).
// Slots are allocated lazily only when a game uses OP_MULTI_DRAW >= MDX_ICB_MIN, starting at ICB_CAP_INIT commands (~10.9 MB)
// and auto-growing on completion if a submission's actual live draw count exceeds capacity.
typedef struct { __strong id<MTLIndirectCommandBuffer> icb; __strong id<MTLBuffer> curs; uint64_t sub; uint32_t cap; _Atomic int in_use; } icb_slot;
static icb_slot g_icb_ring[ICB_SLOTS];
static icb_slot *g_icb_cur;
static _Atomic uint32_t g_icb_cap = ICB_CAP_INIT;
static icb_slot *icb_acquire(void) {
    if (g_icb_cur && g_icb_cur->sub == g_sub_serial) return g_icb_cur;
    icb_slot *s = NULL;
    for (int pass = 0; pass < 2 && !s; pass++) {
        for (int i = 0; i < ICB_SLOTS; i++) {
            int expected = 0;
            if (atomic_compare_exchange_strong_explicit(&g_icb_ring[i].in_use, &expected, 1, memory_order_acq_rel, memory_order_relaxed)) {
                s = &g_icb_ring[i]; break;
            }
        }
        if (!s && g_fence) mtl_wait_at(g_fence, UINT64_MAX, WS_ALLOC);
    }
    if (!s) MDIE("multi-draw indirect command buffer ring exhausted");
    uint32_t want_cap = atomic_load_explicit(&g_icb_cap, memory_order_relaxed);
    int added = 0;
    if (!s->icb || s->cap < want_cap) {
        if (s->icb) defer_obj_release(s->icb);
        MTLIndirectCommandBufferDescriptor *desc = [MTLIndirectCommandBufferDescriptor new];
        desc.commandTypes = MTLIndirectCommandTypeDraw | MTLIndirectCommandTypeDrawIndexed;
        desc.inheritPipelineState = YES;
        desc.inheritBuffers = YES;
        desc.maxVertexBufferBindCount = 0;
        desc.maxFragmentBufferBindCount = 0;
        s->icb = [g_dev newIndirectCommandBufferWithDescriptor:desc maxCommandCount:want_cap options:MTLResourceStorageModePrivate];
        if (!s->icb) MDIE("multi-draw indirect command buffer (%u commands)", want_cap);
        s->icb.label = @"MDX multi-draw ICB"; res_add(s->icb); s->cap = want_cap; added = 1;
    }
    if (!s->curs) {
        s->curs = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
        if (!s->curs) MDIE("multi-draw ICB cursor buffer");
        s->curs.label = @"MDX ICB cursors"; res_add(s->curs); added = 1;
    }
    if (added) res_commit();
    uint32_t *c = (uint32_t *)s->curs.contents;
    c[0] = 0; c[1] = 0; c[2] = s->cap; c[3] = 0;
    s->sub = g_sub_serial;
    g_icb_cur = s;
    id<MTLBuffer> curs_keep = s->curs;
    uint32_t cap_used = s->cap;
    [g_commit_blocks addObject:^{
        const uint32_t *cc = (const uint32_t *)curs_keep.contents;
        uint32_t req = cc[1];
        if (req > cap_used) {
            uint32_t cur = atomic_load_explicit(&g_icb_cap, memory_order_relaxed);
            uint32_t next = cur;
            while (next < req && next < ICB_CAP_MAX) next <<= 1;
            if (next > ICB_CAP_MAX) next = ICB_CAP_MAX;
            if (next > cur) atomic_store_explicit(&g_icb_cap, next, memory_order_relaxed);
            static int n;
            if (req > ICB_CAP_MAX) RED_ONCE(208, "multi-draw ICB exceeded %u live commands in one submission (%u requested; trailing draws truncated)", (unsigned)ICB_CAP_MAX, req);
            else if (n++ < 4) MLOG("multi-draw ICB needed %u commands (cap %u); growing to %u", req, cap_used, next);
        }
        atomic_store_explicit(&s->in_use, 0, memory_order_release);
    }];
    return s;
}
static inline int mdx_icb_ok_m(const p_multi_draw *m, uint32_t words) {
    if (!mdi_icb_on() || passdump()) return 0;
    if (!m || m->max < MDX_ICB_MIN || (words >> 4) != 0) return 0;
    if (m->itype == 0) return 0;
    return m->prim == 0 || m->prim == 1 || m->prim == 3 || m->prim == 4 || m->prim == 5;
}
typedef struct { uint64_t lo, hi; } mdx_rng;
static mdx_rng *g_mdx_rng; static int g_mdx_rng_n, g_mdx_rng_cap;
static uint64_t g_mdx_lo = UINT64_MAX, g_mdx_hi; static int g_mdx_unknown;   // sorted disjoint sparse-backing ranges (and bounding hull) of records and counts in the active g_mdx_tag (for OP_UPDATE_UB invalidation)
// g_mdx_wr: the shader-write count (g_vbuf_write_epoch, swrite_note) when this tag's first copies were made, ~0 before. Draws can write records too, which NVN orders for indirect
// fetch by ORDER_PRIMITIVES or ORDER_INDIRECT_DATA (GAME_BARRIER_FULL): such a barrier after a shader write since then ends the copies (g_mdx_epoch, at OP_BARRIER), and the draws after it copy again.
// A primitive barrier also orders a draw-written visibility flag used as a count; keeping its earlier zero copy hid Bayonetta 3's colour draws after its depth prepass.
// The kernels mdx_mask and mdx_mask_range: dm/gfx/msl/mdx.metal
static int pv_hw(void);
static uint32_t pv_mdx_extra_bst(const prog_t *const bst[5], const p_draw *dw, const p_draw_idx *di);
// Shader pairs whose pipeline Metal's AGX compiler refuses with supportIndirectCommandBuffers=YES (e.g. Xcode 27.3 / macOS 27.3.1
// "AGX: second-level indirections not handled in EI uniform ABI" on gmem_map fragment shaders): draw_multi falls back to mdx_mask_range
// (icb=0) and mdx_run_core prescan pre-masks them non-ICB so no later frame splits a render pass or wastes an ICB encode.
enum { ICB_NO_MAX = 256 };
static struct { const void *vs, *fs; } g_icb_no[ICB_NO_MAX];
static int g_icb_no_n;
static void icb_no_add(__unsafe_unretained NvShader *vs, __unsafe_unretained NvShader *fs) {
    const void *vp = (__bridge const void *)vs, *fp = (__bridge const void *)fs;
    for (int i = 0; i < g_icb_no_n; i++) if (g_icb_no[i].vs == vp && g_icb_no[i].fs == fp) return;
    if (g_icb_no_n < ICB_NO_MAX) g_icb_no[g_icb_no_n++] = (typeof(g_icb_no[0])){vp, fp};
}
static int icb_no_has_bst(const prog_t *const bst[5]) {
    if (!g_icb_no_n || !bst[0]) return 0;
    __unsafe_unretained NvProg *pv = PROG_GET(bst[0]);
    __unsafe_unretained NvProg *pf = bst[1] == bst[0] ? pv : (bst[1] ? PROG_GET(bst[1]) : nil);
    const void *vp = (__bridge const void *)(pv ? pv->sh[0] : nil);
    const void *fp = (__bridge const void *)(pf ? pf->sh[1] : nil);
    for (int i = 0; i < g_icb_no_n; i++) if (g_icb_no[i].vs == vp && g_icb_no[i].fs == fp) return 1;
    return 0;
}
static inline int mdx_live(void) { return g_mdx_ep == g_mdx_epoch && g_mdx_sub == g_sub_serial && g_mdx_sparse == nvn_sparse_gen(); }
static int mdx_rng_cmp(const void *a, const void *b) {
    uint64_t al = ((const mdx_rng *)a)->lo, bl = ((const mdx_rng *)b)->lo;
    return al < bl ? -1 : al > bl ? 1 : 0;
}
static inline void mdx_rng_reset(void) { g_mdx_rng_n = 0; g_mdx_lo = UINT64_MAX; g_mdx_hi = 0; g_mdx_unknown = 0; }
static void mdx_rng_add(uint64_t addr, uint64_t blo, uint64_t bytes) {
    if (!addr || !bytes || g_mdx_unknown) return;
    if (!blo || bytes > UINT64_MAX - blo) { g_mdx_unknown = 1; return; }
    uint64_t bhi = blo + bytes;
    if (blo < g_mdx_lo) g_mdx_lo = blo;
    if (bhi > g_mdx_hi) g_mdx_hi = bhi;
    if (g_mdx_rng_n) {
        mdx_rng *last = &g_mdx_rng[g_mdx_rng_n - 1];
        if (blo <= last->hi && bhi >= last->lo) {
            if (blo < last->lo) last->lo = blo;
            if (bhi > last->hi) last->hi = bhi;
            return;
        }
    }
    if (g_mdx_rng_n == g_mdx_rng_cap) {
        g_mdx_rng_cap = g_mdx_rng_cap ? g_mdx_rng_cap * 2 : 64;
        g_mdx_rng = realloc_or_die(g_mdx_rng, (size_t)g_mdx_rng_cap * sizeof *g_mdx_rng, "indirect-count mask backing ranges");
    }
    g_mdx_rng[g_mdx_rng_n++] = (mdx_rng){blo, bhi};
}
static void mdx_rng_finish(void) {
    if (g_mdx_unknown || g_mdx_rng_n <= 1) return;
    int need_sort = 0;
    for (int i = 1; i < g_mdx_rng_n; i++) if (g_mdx_rng[i].lo <= g_mdx_rng[i - 1].hi) { need_sort = 1; break; }
    if (need_sort) {
        qsort(g_mdx_rng, (size_t)g_mdx_rng_n, sizeof *g_mdx_rng, mdx_rng_cmp);
        int w = 0;
        for (int i = 1; i < g_mdx_rng_n; i++) {
            if (g_mdx_rng[i].lo <= g_mdx_rng[w].hi) {
                if (g_mdx_rng[i].hi > g_mdx_rng[w].hi) g_mdx_rng[w].hi = g_mdx_rng[i].hi;
            } else g_mdx_rng[++w] = g_mdx_rng[i];
        }
        g_mdx_rng_n = w + 1;
    }
    g_mdx_lo = g_mdx_rng[0].lo;
    g_mdx_hi = g_mdx_rng[g_mdx_rng_n - 1].hi;
}
static inline int mdx_rng_hits(uint64_t blo, uint64_t bhi) {
    if (g_mdx_unknown) return 1;
    if (!g_mdx_rng_n || blo >= g_mdx_hi || bhi <= g_mdx_lo) return 0;
    int lo = 0, hi = g_mdx_rng_n;
    while (lo < hi) {
        int mid = lo + (hi - lo) / 2;
        if (g_mdx_rng[mid].hi <= blo) lo = mid + 1;
        else hi = mid;
    }
    return lo < g_mdx_rng_n && g_mdx_rng[lo].lo < bhi;
}
static void mdx_note_update(const uint8_t *p, uint64_t dst, uint64_t n) {
    if (p && p == g_mdx_stop) { g_mdx_epoch++; g_mdx_stop = NULL; return; }
    if (!n || !mdx_live() || (!g_mdx_n && !g_mdxr_n)) return;
    if (g_mdx_unknown) { g_mdx_epoch++; g_mdx_stop = NULL; return; }
    uint64_t blo = nvn_sparse_backing_span(dst, n);
    if (!blo || n > UINT64_MAX - blo || mdx_rng_hits(blo, blo + n)) {
        g_mdx_epoch++; g_mdx_stop = NULL; g_trst_scan_gen++;
    }
}
static int mdx_wanted(const p_draw *dw, const p_draw_idx *di) {
    if ((dw ? dw->prim : di->prim) == 8) return 0;
    if (dw) return dw->mdi_cnt && !ixc_wanted(dw, NULL);
    if (ixc_wanted(NULL, di)) return 0;
    return di->mdi_cnt || (di->ind && di->itype >= 1 && ib_is_sparse(di->ibuf));
}
static int mdx_multi_span(uint64_t ind, int64_t stride, uint32_t max_n, uint64_t width, uint64_t *lo, uint64_t *span) {
    if (!ind || !max_n) return 0;
    uint64_t step = stride < 0 ? 0ull - (uint64_t)stride : (uint64_t)stride, back;
    if (__builtin_mul_overflow((uint64_t)(max_n - 1u), step, &back) || back > (uint64_t)INT64_MAX) return 0;
    uint64_t base = ind;
    if (stride < 0 && __builtin_sub_overflow(base, back, &base)) return 0;
    uint64_t bytes;
    if (__builtin_add_overflow(back, width, &bytes) || bytes > UINT64_MAX - base) return 0;
    *lo = base; *span = bytes;
    return 1;
}
static int mdx_wanted_multi(const p_multi_draw *m) {
    if (!m->cnt || !m->ind || m->max <= 0 || m->max > MDX_SLOTS) return 0;
    uint64_t lo, span;
    if (!mdx_multi_span(m->ind, m->stride, (uint32_t)m->max, m->itype < 0 ? 16ull : 20ull, &lo, &span)) return 0;
    p_draw arr = {.prim = m->prim, .instances = 1, .ind = m->ind, .mdi_cnt = m->cnt};
    p_draw_idx idx = {.prim = m->prim, .itype = m->itype, .instances = 1, .ibuf = m->ibuf, .ind = m->ind, .mdi_cnt = m->cnt};
    return m->itype < 0 ? mdx_wanted(&arr, NULL) : mdx_wanted(NULL, &idx);
}
static int mdxr_find_icb(uint64_t ind, uint64_t cnt, int64_t stride, uint32_t max_n, uint32_t words, uint64_t ibuf, uint8_t itype, uint8_t prim, uint8_t use_icb, uint64_t *out, uint64_t *ib_gpu, uint64_t *ib_len, void **icb_out, uint64_t *range_gpu_out) {
    if (!mdx_live()) return 0;
    for (int i = 0; i < g_mdxr_n; i++) {
        const mdxr_ent *e = &g_mdxr[i];
        if (e->tag == g_mdx_tag && e->ind == ind && e->cnt == cnt && e->stride == stride && e->max_n == max_n && e->words == words && e->ibuf == ibuf && e->itype == itype && e->prim == prim && e->use_icb == use_icb) {
            if (out) *out = e->out;
            if (ib_gpu) *ib_gpu = e->ib_gpu;
            if (ib_len) *ib_len = e->ib_len;
            if (icb_out) *icb_out = e->icb;
            if (range_gpu_out) *range_gpu_out = e->icb_range_gpu;
            return 1;
        }
    }
    return 0;
}
static int mdxr_find_sib(uint64_t ind, uint64_t cnt, int64_t stride, uint32_t max_n, uint32_t words, uint64_t ibuf, uint8_t itype, uint64_t *out, uint64_t *ib_gpu, uint64_t *ib_len) {
    return mdxr_find_icb(ind, cnt, stride, max_n, words, ibuf, itype, 0, 0, out, ib_gpu, ib_len, NULL, NULL);
}
static int mdxr_find(uint64_t ind, uint64_t cnt, int64_t stride, uint32_t max_n, uint32_t words, uint64_t *out) {
    return mdxr_find_sib(ind, cnt, stride, max_n, words, 0, 0, out, NULL, NULL);
}
// The draw's index in its multi-draw, which mdx_mask compares with the count: two multi-draws can reach one record at different indices, and only one of them may be past the count.
// 0 where no count is read (an indirect mesh draw, words bit 3), so those draws share a copy whatever their index
static inline uint32_t mdx_idx(uint32_t words, uint32_t i) { return (words & 7u) >= 4u && !(words & 8u) ? i : 0; }
static mdx_ent *mdx_slot_ib(uint64_t ind, uint64_t cnt, uint32_t words, uint32_t i, uint64_t ibuf, uint8_t itype) {   // its entry in this tag, or the free slot for it; i: mdx_idx
    uint64_t key_ib = ibuf ? (ibuf ^ ((uint64_t)itype << 56)) : 0;
    for (uint64_t h = ((ind ^ cnt * 0xD6E8FEB86659FD93ull ^ ((uint64_t)i << 32 | words) * 0xBF58476D1CE4E5B9ull ^ key_ib * 0x94D049BB133111EBull) * 0x9E3779B97F4A7C15ull) >> 48;; h = (h + 1) & (MDX_SLOTS - 1)) {
        mdx_ent *e = &g_mdx[h];
        if (e->tag != g_mdx_tag || (e->ind == ind && e->cnt == cnt && e->words == words && e->i == i && e->ibuf == ibuf && e->itype == itype)) return e;
    }
}
static mdx_ent *mdx_slot(uint64_t ind, uint64_t cnt, uint32_t words, uint32_t i) { return mdx_slot_ib(ind, cnt, words, i, 0, 0); }
static int mdx_find_sib(uint64_t ind, uint64_t cnt, uint32_t words, int i, uint64_t ibuf, uint8_t itype, uint64_t *out, uint64_t *ib_gpu, uint64_t *ib_len) {   // → 1 when mdx_run has taken this draw (*out: its copy, or 0)
    if (!mdx_live()) return 0;
    const mdx_ent *e = mdx_slot_ib(ind, cnt, words, mdx_idx(words, (uint32_t)i), ibuf, itype); if (e->tag != g_mdx_tag) return 0;
    *out = e->out; if (ib_gpu) *ib_gpu = e->ib_gpu; if (ib_len) *ib_len = e->ib_len; return 1;
}
static int mdx_find_ex(uint64_t ind, uint64_t cnt, uint32_t words, int i, uint64_t *out) {
    return mdx_find_sib(ind, cnt, words, i, 0, 0, out, NULL, NULL);
}
static uint64_t mdx_site(const uint8_t *p, const uint8_t *const *ret, int ret_n) {
    uint64_t h = (uint64_t)(uintptr_t)p * 0x9E3779B97F4A7C15ull ^ ((uint64_t)(uint32_t)ret_n << 32);
    for (int i = 0; i < ret_n; i++) { h ^= (uint64_t)(uintptr_t)ret[i]; h *= 0xBF58476D1CE4E5B9ull; h ^= h >> 27; }
    return h ? h : 1;
}
static mdx_c0_ent *mdx_c0_slot(uint64_t ind, uint64_t site) {
    for (uint64_t h = ((ind ^ site * 0xD6E8FEB86659FD93ull) * 0x9E3779B97F4A7C15ull) >> 48;; h = (h + 1) & (MDX_SLOTS - 1)) { mdx_c0_ent *e = &g_mdx_c0[h]; if (e->tag != g_mdx_tag || (e->ind == ind && e->site == site)) return e; }
}
static int mdx_find_c0(uint64_t ind, uint64_t site, __unsafe_unretained id<MTLBuffer> *buf, uint64_t *gpu, uint8_t **cpu) {
    if (!mdx_live() || !ind) return 0;
    const mdx_c0_ent *e = mdx_c0_slot(ind, site); if (e->tag != g_mdx_tag || !e->cpu) return 0;
    *buf = (__bridge id<MTLBuffer>)e->buf; *gpu = e->gpu; *cpu = e->cpu; return 1;
}
static int csh_has(const uint8_t *p);
static void lc_land_storage_range(uint64_t lo, uint64_t hi);
static uint64_t mdx_run_core(const p_draw *dw, const p_draw_idx *di, const p_multi_draw *lead_m, uint32_t lead_extra, int allow_icb) {
    static id<MTLComputePipelineState> ps, ps_range, ps_sib, ps_sib_range, ps_sib_copy, ps_icb_plan, ps_icb_enc; static id<MTL4ArgumentTable> at; static int failed;
    if (failed) return 0;
    if (!at) { NSError *e = nil; id<MTLLibrary> lib = host_lib("mdx", &e);
        id<MTLFunction> f = [lib newFunctionWithName:@"mdx_mask"];
        id<MTLFunction> fr = [lib newFunctionWithName:@"mdx_mask_range"];
        id<MTLFunction> fs = [lib newFunctionWithName:@"sib_plan"];
        id<MTLFunction> fsr = [lib newFunctionWithName:@"sib_plan_range"];
        id<MTLFunction> fsc = [lib newFunctionWithName:@"sib_copy"];
        id<MTLFunction> fip = [lib newFunctionWithName:@"icb_plan"];
        id<MTLFunction> fie = [lib newFunctionWithName:@"icb_encode"];
        ps = f ? dev_cps(f, &e) : nil;
        ps_range = fr ? dev_cps(fr, &e) : nil;
        ps_sib = fs ? dev_cps(fs, &e) : nil;
        ps_sib_range = fsr ? dev_cps(fsr, &e) : nil;
        ps_sib_copy = fsc ? dev_cps(fsc, &e) : nil;
        ps_icb_plan = fip ? dev_cps(fip, &e) : nil;
        ps_icb_enc = fie ? dev_cps(fie, &e) : nil;
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxBufferBindCount = 1; at = (ps && ps_range && ps_sib && ps_sib_range && ps_sib_copy && ps_icb_plan && ps_icb_enc) ? rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]) : nil;
        if (!at) { failed = 1; MLOG("[RED] indirect-count multi-draw masking: cannot create the compute pipeline %s (those draws wait for the GPU)", e.localizedDescription.UTF8String); return 0; } }
    if (!mdx_live() || g_mdx_n > MDX_SLOTS / 4 || g_mdx_c0_n > MDX_SLOTS / 4 || g_mdxr_n >= MDXR_SLOTS) {
        g_mdx_tag++; g_mdx_n = 0; g_mdx_c0_n = 0; g_mdxr_n = 0; g_mdx_ep = g_mdx_epoch; g_mdx_sub = g_sub_serial; g_mdx_sparse = nvn_sparse_gen(); g_mdx_wr = ~0ull;
        mdx_rng_reset(); g_mdx_stop = NULL;
    }
    int had_prior = g_mdx_n || g_mdx_c0_n || g_mdxr_n;
    enum { QMAX = MDX_SLOTS / 4 };
    static struct { mdx_ent *e; mdx_c0_ent *c0; uint64_t ind, cnt, iblo, cblo, site, ibuf; uint32_t i, words; uint8_t itype, sparse; } q[QMAX]; int nq = 0;
    struct { mdxr_ent *e; uint64_t ind, lo, cnt, span, iblo, cblo, ibuf; int64_t stride; uint32_t max_n, words; uint8_t itype, prim, sparse, use_icb; } rq[MDXR_SLOTS]; int nrq = 0;
    uint64_t lo = UINT64_MAX, hi = 0; int unk = 0;   // sparse-backing hull of q[] and rq[], for OP_UPDATE_UB checks
    #define MDX_HULL(BLO, BYTES) do { if (!(BLO) || (BYTES) > UINT64_MAX - (BLO)) unk = 1; else { if ((BLO) < lo) lo = (BLO); if ((BLO) + (BYTES) > hi) hi = (BLO) + (BYTES); } } while (0)
    #define MDX_TAKE_IB(IND, CNT, I, W, IBUF, ITYPE, SP) do { uint32_t i_ = mdx_idx((W), (uint32_t)(I)); uint64_t kb_ = (SP) ? (IBUF) : 0; uint8_t kt_ = (SP) ? (uint8_t)(ITYPE) : 0; mdx_ent *e_ = mdx_slot_ib((IND), (CNT), (W), i_, kb_, kt_); if (e_->tag != g_mdx_tag && nq < QMAX) { *e_ = (mdx_ent){(IND), (CNT), 0, g_mdx_tag, kb_, 0, 0, (W), i_, kt_}; g_mdx_n++; \
        uint32_t bw_ = (W) & 7u; uint64_t ilen_ = 4ull * (bw_ ? bw_ : 2u); int has_cnt_ = bw_ >= 4u && !((W) & 8u); \
        uint64_t iblo_ = nvn_sparse_backing_span((IND), ilen_), cblo_ = has_cnt_ ? nvn_sparse_backing_span((CNT), 4) : 0; \
        q[nq].e = e_; q[nq].c0 = NULL; q[nq].ind = (IND); q[nq].cnt = (CNT); q[nq].iblo = iblo_; q[nq].cblo = cblo_; q[nq].site = 0; q[nq].ibuf = kb_; q[nq].itype = kt_; q[nq].sparse = (uint8_t)(SP); q[nq].i = (uint32_t)(I); q[nq++].words = (W); \
        MDX_HULL(iblo_, ilen_); if (has_cnt_) MDX_HULL(cblo_, 4); } } while (0)
    #define MDX_TAKE(IND, CNT, I, W) MDX_TAKE_IB((IND), (CNT), (I), (W), 0, 0, 0)
    #define MDX_TAKE_3D(IND, SITE) do { mdx_ent *e_ = mdx_slot((IND), (IND) + 1, 3u, 0); mdx_c0_ent *c0_ = (IND) ? mdx_c0_slot((IND), (SITE)) : NULL; \
        int need_e = e_->tag != g_mdx_tag, need_c = c0_ && c0_->tag != g_mdx_tag; \
        if ((need_e || need_c) && nq < QMAX) { \
            if (need_e) { *e_ = (mdx_ent){(IND), (IND) + 1, 0, g_mdx_tag, 0, 0, 0, 3u, 0, 0}; g_mdx_n++; } \
            if (need_c) { *c0_ = (mdx_c0_ent){(IND), (SITE), 0, g_mdx_tag, NULL, NULL}; g_mdx_c0_n++; } \
            uint64_t iblo_ = nvn_sparse_backing_span((IND), 12); \
            q[nq].e = need_e ? e_ : NULL; q[nq].c0 = need_c ? c0_ : NULL; q[nq].ind = (IND); q[nq].cnt = (IND) + 1; q[nq].iblo = iblo_; q[nq].cblo = 0; q[nq].site = (SITE); q[nq].ibuf = 0; q[nq].itype = 0; q[nq].sparse = 0; \
            q[nq].i = DMSH_MESH_GRID; q[nq++].words = 3u; MDX_HULL(iblo_, 12); } } while (0)
    #define MDXR_TAKE(M, W, ICB_ALLOW) do { int64_t st_ = (M)->stride; uint32_t mn_ = (uint32_t)(M)->max, bw_ = (W) & 7u; \
        int sp_ib_ = (M)->itype >= 1 && ib_is_sparse((M)->ibuf); \
        uint8_t ui_ = ((ICB_ALLOW) && mdx_icb_ok_m((M), (W))) ? 1 : 0; \
        uint64_t kb_ = (sp_ib_ || (ui_ && (M)->itype >= 1)) ? (M)->ibuf : 0; \
        uint8_t kt_ = (sp_ib_ || (ui_ && (M)->itype >= 1)) ? (uint8_t)(M)->itype : 0; \
        uint8_t pr_ = ui_ ? (uint8_t)(M)->prim : 0; \
        uint64_t rlo_ = 0, sp_ = 0; \
        int dup_ = !mdx_multi_span((M)->ind, st_, mn_, 4ull * bw_, &rlo_, &sp_); \
        for (int rk_ = 0; !dup_ && rk_ < g_mdxr_n; rk_++) if (g_mdxr[rk_].tag == g_mdx_tag && g_mdxr[rk_].ind == (M)->ind && g_mdxr[rk_].cnt == (M)->cnt && g_mdxr[rk_].stride == st_ && g_mdxr[rk_].max_n == mn_ && g_mdxr[rk_].words == (W) && g_mdxr[rk_].ibuf == kb_ && g_mdxr[rk_].itype == kt_ && g_mdxr[rk_].prim == pr_ && g_mdxr[rk_].use_icb == ui_) { dup_ = 1; break; } \
        if (!dup_ && g_mdxr_n < MDXR_SLOTS && nrq < MDXR_SLOTS) { \
            uint64_t iblo_ = nvn_sparse_backing_span(rlo_, sp_), cblo_ = nvn_sparse_backing_span((M)->cnt, 4); \
            mdxr_ent *re_ = &g_mdxr[g_mdxr_n++]; *re_ = (mdxr_ent){(M)->ind, (M)->cnt, 0, g_mdx_tag, kb_, 0, 0, 0, NULL, st_, mn_, (W), kt_, pr_, ui_}; \
            rq[nrq].e = re_; rq[nrq].ind = (M)->ind; rq[nrq].lo = rlo_; rq[nrq].cnt = (M)->cnt; rq[nrq].span = sp_; rq[nrq].iblo = iblo_; rq[nrq].cblo = cblo_; rq[nrq].ibuf = kb_; rq[nrq].itype = kt_; rq[nrq].prim = pr_; rq[nrq].sparse = (uint8_t)sp_ib_; rq[nrq].use_icb = ui_; rq[nrq].stride = st_; rq[nrq].max_n = mn_; rq[nrq++].words = (W); \
            MDX_HULL(iblo_, sp_); MDX_HULL(cblo_, 4); \
        } } while (0)
    if (lead_m) MDXR_TAKE(lead_m, (lead_m->itype < 0 ? 4u : 5u) | lead_extra, allow_icb);
    else if (dw && dw->prim == DM_PRIM_MESH_TASKS) MDX_TAKE(dw->ind, dw->ind, DMSH_MESH_GRID, 0);
    else if (dw && dw->prim == DM_PRIM_MESH_TASKS_3D) MDX_TAKE_3D(dw->ind, g_exec_cur ? mdx_site(g_exec_cur, g_ret, g_ret_n) : 0);
    else if (dw) MDX_TAKE(dw->ind, dw->mdi_cnt ? dw->mdi_cnt : dw->ind, dw->mdi_i, 4u | lead_extra);
    else if (di) {
        int sp_ib = di->itype >= 1 && ib_is_sparse(di->ibuf);
        uint32_t w = 5u | lead_extra | (di->mdi_cnt ? 0u : 8u);
        MDX_TAKE_IB(di->ind, di->mdi_cnt ? di->mdi_cnt : di->ind, di->mdi_i, w, di->ibuf, di->itype, sp_ib);   // words 0 / 3: 1D / 3D indirect mesh draw; high bits: pre-Apple10 pv_mesh
    }
    int lead_has_q = !lead_m && (dw || di) && nq > 0;
    int lead_has_rq = lead_m && nrq > 0;
    if (g_mdx_range && (dw || di)) {
        const p_multi_draw *m = g_mdx_range;
        int sp_r = di && di->itype >= 1 && ib_is_sparse(di->ibuf);   // pv_mdx_next / mdx_next look copies up by index buffer
        for (int i = (dw ? dw->mdi_i : di->mdi_i) + 1; i < m->max && nq < QMAX; i++) {
            uint64_t ind = m->ind + (uint64_t)i * (uint64_t)m->stride;
            MDX_TAKE_IB(ind, m->cnt, i, (dw ? 4u : 5u) | lead_extra, di ? di->ibuf : 0, di ? di->itype : 0, sp_r);
        }
    } else if (g_exec_next && g_ret_n <= 8) {   // later draws in replay order (current list → callers → the rest of this submission)
        op_cursor cur = {.p = g_exec_next, .ret_n = g_ret_n, .pass_multi = 1}; memcpy(cur.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
        const uint8_t *p; op_hdr h; const void *a;
        int track_pv = !pv_hw(), track_prog = track_pv || g_icb_no_n != 0; const prog_t *sp[5]; if (track_prog) memcpy(sp, S.bst, sizeof sp);
        struct { uint64_t lo, hi; const uint8_t *p; } ub[64]; int nub = 0;   // OP_UPDATE_UB ranges seen ahead: never pre-mask a later draw whose record or count they overwrite
        #define MDX_UB_HIT(ADDR, BYTES, STOP_OUT) ({ int hit_ = 0; if (nub) { \
            uint64_t blo_ = nvn_sparse_backing_span((ADDR), (BYTES)); \
            if (!blo_ || (BYTES) > UINT64_MAX - blo_) { hit_ = 1; *(STOP_OUT) = ub[0].p; } \
            else for (int u_ = 0; u_ < nub; u_++) if (blo_ < ub[u_].hi && ub[u_].lo < blo_ + (BYTES)) { hit_ = 1; *(STOP_OUT) = ub[u_].p; break; } \
        } hit_; })
        for (int guard = 0; guard < 200000 && nq < QMAX && nrq < MDXR_SLOTS && op_next(&cur, &p, &h, &a); guard++) {
            if (h.op == OP_DISPATCH) { if (csh_has(p)) continue; break; }
            if (h.op == OP_RT_DISPATCH || h.op == OP_AS_BUILD || h.op == OP_AS_COPY || h.op == OP_COPY_B2B || h.op == OP_CLEAR_BUF || h.op == OP_COPY_T2B || h.op == OP_TF_STATE) break;
            if (track_pv && h.op == OP_RAST_DISCARD) break;
            if (track_prog && h.op == OP_BIND_PROGRAM) {
                const p_bind_program *b = a; int gb = gfx_stage_bits(b->stages);
                if (b->prog && (gb & 1)) { uint8_t m = prog_stage_mask(b->prog); if ((m & 0x1e) && !(m & (1u | PROG_ST_MESH | PROG_ST_UNKNOWN))) gb &= ~1; }
                for (int st = 0; st < 5; st++) if (gb >> st & 1) sp[st] = b->prog;
                continue;
            }
            if (h.op == OP_UPDATE_UB) {
                uint64_t d, n;
                if (h.size < 24) { g_mdx_stop = p; break; }
                memcpy(&d, a, 8); memcpy(&n, (const uint8_t *)a + 8, 8);
                if (!n) continue;
                uint64_t blo = nvn_sparse_backing_span(d, n);
                if (!blo || n > UINT64_MAX - blo) { g_mdx_stop = p; break; }
                uint64_t bhi = blo + n;
                int hit = unk && (nq || nrq);
                for (int k = 0; !hit && blo < hi && lo < bhi && k < nq; k++) {
                    uint32_t bw = q[k].words & 7u; uint64_t ilen = 4ull * (bw ? bw : 2u); int hc = bw >= 4u && !(q[k].words & 8u);
                    hit = !q[k].iblo || (blo < q[k].iblo + ilen && q[k].iblo < bhi) || (hc && (!q[k].cblo || (blo < q[k].cblo + 4 && q[k].cblo < bhi)));
                }
                for (int k = 0; !hit && blo < hi && lo < bhi && k < nrq; k++) {
                    hit = !rq[k].iblo || !rq[k].cblo || (blo < rq[k].iblo + rq[k].span && rq[k].iblo < bhi) || (blo < rq[k].cblo + 4 && rq[k].cblo < bhi);
                }
                if (hit) { g_mdx_stop = p; break; }
                int merged = 0;
                for (int u = 0; u < nub; u++) if (blo == ub[u].lo && bhi == ub[u].hi) { ub[u].p = p; merged = 1; break; }
                if (!merged) {
                    if (nub == (int)(sizeof ub / sizeof ub[0])) { g_mdx_stop = p; break; }
                    ub[nub++] = (typeof(ub[0])){blo, bhi, p};
                }
                continue;
            }
            if (h.op == OP_MULTI_DRAW) {
                const p_multi_draw *m = a;
                if (mdx_wanted_multi(m)) {
                    uint32_t bw = m->itype < 0 ? 4u : 5u, pe = 0;
                    if (track_pv) {
                        p_draw arr = {.prim = m->prim, .instances = 1, .ind = m->ind, .mdi_cnt = m->cnt};
                        p_draw_idx idx = {.prim = m->prim, .itype = m->itype, .instances = 1, .ibuf = m->ibuf, .ind = m->ind, .mdi_cnt = m->cnt};
                        pe = m->itype < 0 ? pv_mdx_extra_bst(sp, &arr, NULL) : pv_mdx_extra_bst(sp, NULL, &idx);
                    }
                    uint64_t rlo, spn;
                    if (mdx_multi_span(m->ind, m->stride, (uint32_t)m->max, 4ull * bw, &rlo, &spn)) {
                        const uint8_t *st = NULL;
                        if (MDX_UB_HIT(rlo, spn, &st) || MDX_UB_HIT(m->cnt, 4, &st)) { g_mdx_stop = st; break; }
                        MDXR_TAKE(m, bw | pe, !pe && !icb_no_has_bst(sp));
                    }
                }
                continue;
            }
            p_draw dt; p_draw_idx it; const p_draw *d = h.op == OP_DRAW ? draw_rec(a, h.size, &dt) : NULL; const p_draw_idx *x = h.op == OP_DRAW_IDX ? draw_idx_rec(a, h.size, &it) : NULL;
            const uint8_t *st = NULL;
            if (d && d->prim == DM_PRIM_MESH_TASKS && d->ind) {
                if (MDX_UB_HIT(d->ind, 8, &st)) { g_mdx_stop = st; break; }
                MDX_TAKE(d->ind, d->ind, DMSH_MESH_GRID, 0);
            } else if (d && d->prim == DM_PRIM_MESH_TASKS_3D && d->ind) {
                if (MDX_UB_HIT(d->ind, 12, &st)) { g_mdx_stop = st; break; }
                MDX_TAKE_3D(d->ind, mdx_site(p, cur.ret, cur.ret_n));
            } else if (d && d->ind) {
                uint32_t pe = track_pv ? pv_mdx_extra_bst(sp, d, NULL) : 0;
                if (pe) {
                    if (MDX_UB_HIT(d->ind, 16, &st) || (d->mdi_cnt && MDX_UB_HIT(d->mdi_cnt, 4, &st))) { g_mdx_stop = st; break; }
                    MDX_TAKE(d->ind, d->mdi_cnt ? d->mdi_cnt : d->ind, d->mdi_i, 4u | pe);
                } else if (mdx_wanted(d, NULL)) {
                    if (MDX_UB_HIT(d->ind, 16, &st) || MDX_UB_HIT(d->mdi_cnt, 4, &st)) { g_mdx_stop = st; break; }
                    MDX_TAKE(d->ind, d->mdi_cnt, d->mdi_i, 4u);
                }
            } else if (x && x->ind) {
                uint32_t pe = track_pv ? pv_mdx_extra_bst(sp, NULL, x) : 0;
                if (pe) {
                    int sp_ib = x->itype >= 1 && ib_is_sparse(x->ibuf);
                    if (MDX_UB_HIT(x->ind, 20, &st) || (x->mdi_cnt && MDX_UB_HIT(x->mdi_cnt, 4, &st))) { g_mdx_stop = st; break; }
                    MDX_TAKE_IB(x->ind, x->mdi_cnt ? x->mdi_cnt : x->ind, x->mdi_i, 5u | pe, x->ibuf, x->itype, sp_ib);
                } else if (mdx_wanted(NULL, x)) {
                    int sp_ib = x->itype >= 1 && ib_is_sparse(x->ibuf);
                    if (MDX_UB_HIT(x->ind, 20, &st) || (x->mdi_cnt && MDX_UB_HIT(x->mdi_cnt, 4, &st))) { g_mdx_stop = st; break; }
                    MDX_TAKE_IB(x->ind, x->mdi_cnt ? x->mdi_cnt : x->ind, x->mdi_i, 5u | (x->mdi_cnt ? 0u : 8u), x->ibuf, x->itype, sp_ib);
                }
            }
        }
        #undef MDX_UB_HIT
    }
    #undef MDXR_TAKE
    #undef MDX_TAKE_3D
    #undef MDX_TAKE
    #undef MDX_TAKE_IB
    #undef MDX_HULL
    if (!nq && !nrq) return 0;
    if (g_enc) { g_mdx_splits++; PD("M %llu indirect-count multi-draw masking: render pass split here", g_stat_pass); rp_end(); }
    if (__builtin_expect(sub_haz_active(SUB_HAZ_STORAGE), 0)) {
        for (int k = 0; sub_haz_active(SUB_HAZ_STORAGE) && k < nq; k++) {
            uint32_t bw_ = q[k].words & 7u; uint64_t ilen_ = 4ull * (bw_ ? bw_ : 2u);
            int has_cnt_ = bw_ >= 4u && !(q[k].words & 8u);
            if (q[k].ind <= UINT64_MAX - ilen_) sub_haz_range(q[k].ind, q[k].ind + ilen_, SUB_HAZ_STORAGE);
            if (has_cnt_ && q[k].cnt <= UINT64_MAX - 4) sub_haz_range(q[k].cnt, q[k].cnt + 4, SUB_HAZ_STORAGE);
        }
        for (int k = 0; sub_haz_active(SUB_HAZ_STORAGE) && k < nrq; k++) {
            sub_haz_range(rq[k].lo, rq[k].lo + rq[k].span, SUB_HAZ_STORAGE);
            if (rq[k].cnt <= UINT64_MAX - 4) sub_haz_range(rq[k].cnt, rq[k].cnt + 4, SUB_HAZ_STORAGE);
        }
    }
    ubd_land();
    // rp_end() (rt_mirror_defer / gsb_swz / draw_copy_flush) or rt_mirror_drain() may bump g_mdx_epoch, and a concurrent virtual map may bump nvn_sparse_gen(), before our compute pass runs.
    // The entries in q[] / rq[] are about to be resolved and masked AFTER those flushes, so they are fresh for the new epoch/gen; drop only any earlier entries from before rp_end().
    uint64_t cur_sparse = nvn_sparse_gen();
    int sparse_changed = g_mdx_sparse != cur_sparse;
    if (g_mdx_ep != g_mdx_epoch || sparse_changed) {
        if (had_prior) {
            g_mdx_tag++; g_mdx_n = 0; g_mdx_c0_n = 0; g_mdxr_n = 0; g_mdx_wr = ~0ull;
            mdx_rng_reset(); g_mdx_stop = NULL;
            for (int k = 0; k < nq; k++) {
                if (q[k].e || (q[k].words == 3u && q[k].c0)) {
                    uint32_t i_ = mdx_idx(q[k].words, q[k].i); mdx_ent *e_ = mdx_slot_ib(q[k].ind, q[k].cnt, q[k].words, i_, q[k].ibuf, q[k].itype);
                    if (e_->tag != g_mdx_tag) { *e_ = (mdx_ent){q[k].ind, q[k].cnt, 0, g_mdx_tag, q[k].ibuf, 0, 0, q[k].words, i_, q[k].itype}; g_mdx_n++; q[k].e = e_; }
                    else q[k].e = NULL;
                }
                if (q[k].c0) {
                    mdx_c0_ent *c0_ = mdx_c0_slot(q[k].ind, q[k].site);
                    if (c0_->tag != g_mdx_tag) { *c0_ = (mdx_c0_ent){q[k].ind, q[k].site, 0, g_mdx_tag, NULL, NULL}; g_mdx_c0_n++; q[k].c0 = c0_; }
                    else q[k].c0 = NULL;
                }
            }
            for (int k = 0; k < nrq; k++) {
                mdxr_ent *re_ = &g_mdxr[g_mdxr_n++];
                *re_ = (mdxr_ent){rq[k].ind, rq[k].cnt, 0, g_mdx_tag, rq[k].ibuf, 0, 0, 0, NULL, rq[k].stride, rq[k].max_n, rq[k].words, rq[k].itype, rq[k].prim, rq[k].use_icb};
                rq[k].e = re_;
            }
        } else if (sparse_changed) {
            mdx_rng_reset();
        }
        g_mdx_ep = g_mdx_epoch;
        g_mdx_sparse = cur_sparse;
    }
    for (int k = 0; k < nq; k++) {
        uint32_t bw_ = q[k].words & 7u; uint64_t ilen_ = 4ull * (bw_ ? bw_ : 2u);
        int has_cnt_ = bw_ >= 4u && !(q[k].words & 8u);
        uint64_t iblo_ = sparse_changed ? nvn_sparse_backing_span(q[k].ind, ilen_) : q[k].iblo;
        mdx_rng_add(q[k].ind, iblo_, ilen_);
        if (has_cnt_) {
            uint64_t cblo_ = sparse_changed ? nvn_sparse_backing_span(q[k].cnt, 4) : q[k].cblo;
            mdx_rng_add(q[k].cnt, cblo_, 4);
        }
    }
    for (int k = 0; k < nrq; k++) {
        uint64_t iblo_ = sparse_changed ? nvn_sparse_backing_span(rq[k].lo, rq[k].span) : rq[k].iblo;
        uint64_t cblo_ = sparse_changed ? nvn_sparse_backing_span(rq[k].cnt, 4) : rq[k].cblo;
        mdx_rng_add(rq[k].lo, iblo_, rq[k].span);
        mdx_rng_add(rq[k].cnt, cblo_, 4);
    }
    mdx_rng_finish();
    typedef struct { uint64_t rec, cnt, out; uint32_t i, words; } mjob;
    typedef struct { uint64_t rec, cnt, out; int64_t stride; uint32_t max_n, words; } mrjob;
    typedef struct { uint64_t rec, cnt, out, pages, curs, disp, jobs; uint32_t i, words, isz, page_off, page_cnt; } sib_pjob;
    typedef struct { uint64_t rec, cnt, out, pages, curs, disp, jobs; int64_t stride; uint32_t max_n, words, isz, page_off, page_cnt; } sib_prjob;
    typedef struct { uint64_t jobs, out_ib; uint32_t jobs_cap, pad; } sib_cargs;
    typedef struct {
        uint64_t icb, rec, cnt, ib_gpu, ib_len, pages, scurs, sdisp, sjobs, range_out, disp_out, icurs;
        int64_t stride;
        uint32_t max_n, prim, itype, flags, page_off, page_cnt;
    } icb_rjob;
    typedef struct { uint64_t jobs; uint32_t n, pad; } icb_plan_args;
    _Static_assert(sizeof(mrjob) <= 48, "mrjob must fit in the 48-byte header before masked records");
    _Static_assert(sizeof(sib_prjob) <= 96, "sib_prjob must fit in the 96-byte header before masked records");
    _Static_assert(sizeof(icb_rjob) == 128, "icb_rjob must match mdx.metal layout");
    int nq_plain = 0, nq_sib = 0, nrq_sib = 0, nrq_icb = 0;
    for (int k = 0; k < nq; k++) { if (q[k].sparse) nq_sib++; else nq_plain++; }
    for (int k = 0; k < nrq; k++) { if (rq[k].sparse) nrq_sib++; if (rq[k].use_icb) nrq_icb++; }
    // Promote any chunked BIG_MIN index buffer or drain overlapping retired spans before opening `ce`
    // (matches ixc_run and big_prepare_draw; avoids closing g_blit out from under a held local `ce`).
    if (__builtin_expect(nrq_icb && big_or_vspan_pending(), 0)) {
        for (int k = 0; k < nrq; k++) {
            if (rq[k].use_icb && !rq[k].sparse && (rq[k].words & 7u) == 5u && rq[k].ibuf)
                big_prepare_addr(rq[k].ibuf, "indirect index buffer (mdx)");
        }
    }
    sib_slot *sib = (nq_sib || nrq_sib) ? sib_acquire() : NULL;
    icb_slot *icbs = nrq_icb ? icb_acquire() : NULL;
    uint64_t sib_disp_gpu = 0;
    uint32_t sib_jobs_cap = sib ? (uint32_t)(sib->jobs.length / 32u) : 0;
    if (sib) {
        id<MTLBuffer> db; size_t doff = arena_alloc(16, &db);
        uint32_t *dw_ = (uint32_t *)((uint8_t *)db.contents + doff);
        dw_[0] = 0; dw_[1] = 1; dw_[2] = 1; dw_[3] = sib_jobs_cap;
        sib_disp_gpu = db.gpuAddress + doff;
    }
    uint64_t total_draws = (uint64_t)nq;
    id<MTL4ComputeCommandEncoder> ce = nil;
    int sib_dispatched = 0;
    if (nq_plain > 0) {
        int nj = (nq_plain + 63) & ~63;
        id<MTLBuffer> ab; size_t ao = arena_alloc((size_t)nj * sizeof(mjob) + (size_t)nq_plain * 48, &ab);   // the jobs (padded to whole threadgroups), then the copies 48 bytes apart (3D mesh adds {count, 0} at +32; pv_mesh puts {gx, inst, 1} at +32)
        mjob *j = (mjob *)((uint8_t *)ab.contents + ao); uint64_t og = ab.gpuAddress + ao + (uint64_t)nj * sizeof(mjob);
        memset(j, 0, (size_t)nj * sizeof(mjob));
        int pi = 0;
        for (int k = 0; k < nq; k++) {
            if (q[k].sparse) continue;
            mdx_ent *e = q[k].e; mdx_c0_ent *c0 = q[k].c0; void *mb; uint64_t mo, rg, cg = 0, out_g = 0; uint32_t bw = q[k].words & 7u; int mesh = bw == 0 || bw == 3, no_cnt = (q[k].words & 8u) != 0u;
            if (!mtl_gpu_addr(q[k].ind, 4 * (bw ? bw : 2), &mb, &mo, &rg) || (!mesh && !no_cnt && !mtl_gpu_addr(q[k].cnt, 4, &mb, &mo, &cg))) { pi++; continue; }
            if (e) { e->out = out_g = og + 48 * (uint64_t)pi; }
            if (c0) { __unsafe_unretained id<MTLBuffer> cb; arena_at cat = arena_take_u(DMSH_DRV_SIZE, &cb); c0->buf = (__bridge void *)cb; c0->gpu = cat.gpu; c0->cpu = cat.cpu; cg = cat.gpu + DMSH_C0_MESH_DIM; }
            else if (bw == 0) cg = rg;
            j[pi++] = (mjob){rg, cg, out_g, q[k].i, q[k].words};
        }
        ce = dispatch_enc(); g_blit_busy++; [ce setArgumentTable:at]; at_addr(at, ab.gpuAddress + ao, 0, "multi-draw indirect table slot", 0); [ce setComputePipelineState:ps];
        enc_c_dispatch(ce, MTLSizeMake((NSUInteger)nj / 64, 1, 1), MTLSizeMake(64, 1, 1));
    }
    if (nq_sib > 0 && sib) {
        int nj = (nq_sib + 63) & ~63;
        id<MTLBuffer> ab; size_t ao = arena_alloc((size_t)nj * sizeof(sib_pjob) + (size_t)nq_sib * 48, &ab);
        sib_pjob *j = (sib_pjob *)((uint8_t *)ab.contents + ao); uint64_t og = ab.gpuAddress + ao + (uint64_t)nj * sizeof(sib_pjob);
        memset(j, 0, (size_t)nj * sizeof(sib_pjob));
        int si = 0, any = 0;
        for (int k = 0; k < nq; k++) {
            if (!q[k].sparse) continue;
            mdx_ent *e = q[k].e; void *mb; uint64_t mo, rg, cg = 0, pg_gpu = 0; uint32_t pg_off = 0, pg_cnt = 0;
            int no_cnt = (q[k].words & 8u) != 0u;
            if (!mtl_gpu_addr(q[k].ind, 20, &mb, &mo, &rg) || (!no_cnt && !mtl_gpu_addr(q[k].cnt, 4, &mb, &mo, &cg)) || !sib_pages_for(q[k].ibuf, &pg_gpu, &pg_off, &pg_cnt)) { si++; continue; }
            uint64_t out_g = og + 48 * (uint64_t)si;
            if (e) { e->out = out_g; e->ib_gpu = sib->ib.gpuAddress; e->ib_len = sib->ib.length; }
            j[si++] = (sib_pjob){rg, cg, out_g, pg_gpu, sib->curs.gpuAddress, sib_disp_gpu, sib->jobs.gpuAddress, q[k].i, q[k].words, q[k].itype == 1 ? 2u : 4u, pg_off, pg_cnt};
            any = 1;
        }
        if (any) {
            if (!ce) { ce = dispatch_enc(); g_blit_busy++; [ce setArgumentTable:at]; }
            if (g_sib_ce_sub == g_sub_serial && g_sib_ce_last == (__bridge const void *)ce)
                [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
            at_addr(at, ab.gpuAddress + ao, 0, "sparse indirect draw plan slot", 0);
            [ce setComputePipelineState:ps_sib];
            enc_c_dispatch(ce, MTLSizeMake((NSUInteger)nj / 64, 1, 1), MTLSizeMake(64, 1, 1));
            sib_dispatched = 1;
        }
    }
    if (nrq > 0) {
        if (nrq_icb > 0 && icbs) {
            size_t rjobs_bytes = (size_t)nrq_icb * sizeof(icb_rjob);
            size_t ranges_bytes = ((size_t)nrq_icb * 8u + 15u) & ~(size_t)15u;
            size_t disps_bytes = (size_t)nrq_icb * 16u;
            id<MTLBuffer> ab;
            size_t ao = arena_alloc(16u + rjobs_bytes + ranges_bytes + disps_bytes, &ab);
            uint8_t *base_cpu = (uint8_t *)ab.contents + ao;
            uint64_t base_gpu = ab.gpuAddress + ao;
            icb_plan_args *pargs = (icb_plan_args *)base_cpu;
            icb_rjob *rjobs = (icb_rjob *)(base_cpu + 16u);
            uint64_t rjobs_gpu = base_gpu + 16u;
            uint64_t ranges_gpu = rjobs_gpu + rjobs_bytes;
            uint64_t disps_gpu = ranges_gpu + ranges_bytes;
            uint64_t icb_res_id = icbs->icb.gpuResourceID._impl;
            uint32_t ci = 0;
            int icb_has_sib = 0;
            for (int k = 0; k < nrq; k++) {
                if (!rq[k].use_icb) continue;
                void *mb; uint64_t mo, lg = 0, cg = 0;
                if (!mtl_gpu_addr(rq[k].lo, rq[k].span, &mb, &mo, &lg) || !mtl_gpu_addr(rq[k].cnt, 4, &mb, &mo, &cg)) continue;
                uint64_t rg = lg + (rq[k].ind - rq[k].lo);
                int indexed = (rq[k].words & 7u) == 5u;
                uint64_t ib_gpu = 0, ib_len = 0, pg_gpu = 0;
                uint32_t pg_off = 0, pg_cnt = 0;
                uint32_t flags = indexed ? 1u : 0u;
                if (indexed) {
                    if (rq[k].sparse) {
                        if (!sib || !sib_pages_for(rq[k].ibuf, &pg_gpu, &pg_off, &pg_cnt)) continue;
                        ib_gpu = sib->ib.gpuAddress;
                        ib_len = sib->ib.length;
                        flags |= 2u;
                        icb_has_sib = 1;
                    } else {
                        if (!ib_gpu_addr_why(rq[k].ibuf, MTL_LEN_UNKNOWN, &ib_gpu, &ib_len, NULL)) continue;
                    }
                }
                uint64_t range_g = ranges_gpu + 8ull * ci;
                uint64_t disp_g = disps_gpu + 16ull * ci;
                rjobs[ci] = (icb_rjob){
                    .icb = icb_res_id, .rec = rg, .cnt = cg, .ib_gpu = ib_gpu, .ib_len = ib_len,
                    .pages = pg_gpu, .scurs = (flags & 2u) ? sib->curs.gpuAddress : 0,
                    .sdisp = (flags & 2u) ? sib_disp_gpu : 0, .sjobs = (flags & 2u) ? sib->jobs.gpuAddress : 0,
                    .range_out = range_g, .disp_out = disp_g, .icurs = icbs->curs.gpuAddress,
                    .stride = rq[k].stride, .max_n = rq[k].max_n, .prim = rq[k].prim,
                    .itype = indexed ? (uint32_t)rq[k].itype : 0u, .flags = flags,
                    .page_off = pg_off, .page_cnt = pg_cnt,
                };
                rq[k].e->icb = (__bridge void *)icbs->icb;
                rq[k].e->icb_range_gpu = range_g;
                if (flags & 2u) { rq[k].e->ib_gpu = ib_gpu; rq[k].e->ib_len = ib_len; }
                ci++;
                total_draws += rq[k].max_n;
            }
            if (ci > 0) {
                pargs->jobs = rjobs_gpu; pargs->n = ci; pargs->pad = 0;
                if (!ce) { ce = dispatch_enc(); g_blit_busy++; [ce setArgumentTable:at]; }
                if (icb_has_sib && !sib_dispatched && g_sib_ce_sub == g_sub_serial && g_sib_ce_last == (__bridge const void *)ce)
                    [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
                at_addr(at, base_gpu, 0, "multi-draw ICB plan args", 0);
                [ce setComputePipelineState:ps_icb_plan];
                enc_c_dispatch(ce, MTLSizeMake((NSUInteger)((ci + 63u) / 64u), 1, 1), MTLSizeMake(64, 1, 1));
                [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
                [ce setComputePipelineState:ps_icb_enc];
                for (uint32_t j = 0; j < ci; j++) {
                    at_addr(at, rjobs_gpu + (uint64_t)j * sizeof(icb_rjob), 0, "multi-draw ICB encode job", 0);
                    enc_c_dispatch_indirect(ce, disps_gpu + 16ull * j, MTLSizeMake(64, 1, 1));
                }
                if (icb_has_sib) sib_dispatched = 1;
                static int once_icb;
                if (!once_icb++) MLOG("multi-draw indirect command buffer: first run (%u range%s encoded on GPU, %u-command private ICB)", ci, ci == 1 ? "" : "s", icbs->cap);
            }
        }
        for (int k = 0; k < nrq; k++) {
            if (rq[k].use_icb) continue;
            void *mb; uint64_t mo, lg = 0, cg = 0;
            if (!mtl_gpu_addr(rq[k].lo, rq[k].span, &mb, &mo, &lg) || !mtl_gpu_addr(rq[k].cnt, 4, &mb, &mo, &cg)) continue;
            uint64_t rg = lg + (rq[k].ind - rq[k].lo);
            if (rq[k].sparse && sib) {
                uint64_t pg_gpu = 0; uint32_t pg_off = 0, pg_cnt = 0;
                if (!sib_pages_for(rq[k].ibuf, &pg_gpu, &pg_off, &pg_cnt)) continue;
                id<MTLBuffer> ab; size_t ao = arena_alloc(96 + (size_t)rq[k].max_n * 48, &ab);
                uint64_t og = ab.gpuAddress + ao + 96;
                sib_prjob rj = {rg, cg, og, pg_gpu, sib->curs.gpuAddress, sib_disp_gpu, sib->jobs.gpuAddress, rq[k].stride, rq[k].max_n, rq[k].words, rq[k].itype == 1 ? 2u : 4u, pg_off, pg_cnt};
                memcpy((uint8_t *)ab.contents + ao, &rj, sizeof rj);
                rq[k].e->out = og; rq[k].e->ib_gpu = sib->ib.gpuAddress; rq[k].e->ib_len = sib->ib.length;
                if (!ce) { ce = dispatch_enc(); g_blit_busy++; [ce setArgumentTable:at]; }
                if (!sib_dispatched && g_sib_ce_sub == g_sub_serial && g_sib_ce_last == (__bridge const void *)ce)
                    [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
                at_addr(at, ab.gpuAddress + ao, 0, "sparse multi-draw indirect range slot", 0);
                [ce setComputePipelineState:ps_sib_range];
                enc_c_dispatch(ce, MTLSizeMake((NSUInteger)((rq[k].max_n + 63u) / 64u), 1, 1), MTLSizeMake(64, 1, 1));
                sib_dispatched = 1;
            } else {
                id<MTLBuffer> ab; size_t ao = arena_alloc(48 + (size_t)rq[k].max_n * 48, &ab);
                uint64_t og = ab.gpuAddress + ao + 48;
                mrjob rj = {rg, cg, og, rq[k].stride, rq[k].max_n, rq[k].words};
                memcpy((uint8_t *)ab.contents + ao, &rj, sizeof rj);
                rq[k].e->out = og;
                if (!ce) { ce = dispatch_enc(); g_blit_busy++; [ce setArgumentTable:at]; }
                at_addr(at, ab.gpuAddress + ao, 0, "multi-draw indirect range slot", 0);
                [ce setComputePipelineState:ps_range];
                enc_c_dispatch(ce, MTLSizeMake((NSUInteger)((rq[k].max_n + 63u) / 64u), 1, 1), MTLSizeMake(64, 1, 1));
            }
            total_draws += rq[k].max_n;
        }
    }
    if (sib_dispatched && sib && ce) {
        id<MTLBuffer> cb_; size_t co_ = arena_alloc(sizeof(sib_cargs), &cb_);
        sib_cargs ca = {sib->jobs.gpuAddress, sib->ib.gpuAddress, sib_jobs_cap, 0};
        memcpy((uint8_t *)cb_.contents + co_, &ca, sizeof ca);
        [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
        at_addr(at, cb_.gpuAddress + co_, 0, "sparse indirect index copy args", 0);
        [ce setComputePipelineState:ps_sib_copy];
        enc_c_dispatch_indirect(ce, sib_disp_gpu, MTLSizeMake(256, 1, 1));
        g_sib_ce_sub = g_sub_serial; g_sib_ce_last = (__bridge const void *)ce;
        static int once; if (!once++) MLOG("sparse indirect index buffer compaction: first run (GPU-side copy through sparse page table, %llu MB staging)", (unsigned long long)(sib->ib.length >> 20));
    }
    if (ce) { [ce setArgumentTable:g_ct]; g_blit_ct = 1; g_blit_busy--; }
    args_dirty_all();
    g_mdx_draws += total_draws; if (g_mdx_wr == ~0ull) g_mdx_wr = g_vbuf_write_epoch;
    if (!g_mdx_runs++) MLOG("indirect-count multi-draw masking: first time, %llu draws (their records are copied on the GPU, zeros past the count, before the render pass)", (unsigned long long)total_draws);
    else if (g_mdx_runs % 3600 == 0) MLOG("indirect-count multi-draw masking: %llu times, %llu draws (%llu encoded alone, mdx_next; %llu ICB calls covering %llu max draws), render pass split %llu times (scans at a pass's opening %llu); waits for the GPU-written count %llu",
                                          (unsigned long long)g_mdx_runs, (unsigned long long)g_mdx_draws, (unsigned long long)g_mdx_fast, (unsigned long long)g_mdx_icb_calls, (unsigned long long)g_mdx_icb_max, (unsigned long long)g_mdx_splits, (unsigned long long)g_mdx_pre, (unsigned long long)g_mdi_waits);
    if (lead_has_rq) return rq[0].e ? (rq[0].e->out ? rq[0].e->out : rq[0].e->icb_range_gpu) : 0;
    if (lead_has_q) return q[0].e ? q[0].e->out : 0;
    return 0;
}
static uint64_t mdx_run_ex(const p_draw *dw, const p_draw_idx *di, uint32_t lead_extra) { return mdx_run_core(dw, di, NULL, lead_extra, 1); }
static uint64_t mdx_run_multi_ex(const p_multi_draw *m, uint32_t lead_extra, int allow_icb) { return mdx_run_core(NULL, NULL, m, lead_extra, allow_icb); }
static uint64_t mdx_run_multi(const p_multi_draw *m, uint32_t lead_extra) { return mdx_run_multi_ex(m, lead_extra, 1); }
static uint64_t mdx_run(const p_draw *dw, const p_draw_idx *di) { return mdx_run_ex(dw, di, 0); }
// A render pass about to open for a draw that is not such a multi-draw: the multi-draws after it (up to the next write, as mdx_run scans) are copied now, before the pass, so that none of
// them opens the copy inside the pass and splits it. Mario Kart World's scene passes (2048x1152, colour and depth loaded again: 20 MB) were split this way at every frame. Once per epoch
// and submission: a scan taken up to its stop leaves nothing for a second one. Only in a game that has drawn such a multi-draw or an indirect mesh draw (g_mdx_runs): in others the scan
// would walk each submission's draws for nothing.
static void mdx_prescan(void) {
    static uint64_t ep = ~0ull, sub;
    if (!g_mdx_runs || (ep == g_mdx_epoch && sub == g_sub_serial)) return;
    ep = g_mdx_epoch; sub = g_sub_serial; g_mdx_pre++;
    mdx_run(NULL, NULL);
}
// The draws of one multi-draw are recorded back to back with the same state, and only the first few are live: each one replayed right after the one before it (no op between them,
// the same open pass) is encoded alone, without the rest of draw's work, which cost a whole draw for each masked one (about 1.5 µs on an M4 Pro, 1,100 a frame in Kamura Village)
static struct { const uint8_t *next; const void *enc; uint64_t cnt, ig, il, pass; int i; MTLPrimitiveType mp; MTLIndexType it; } g_mdxc;
static void mdx_chain(uint64_t cnt, int i, MTLPrimitiveType mp, MTLIndexType it, uint64_t ig, uint64_t il) {
    const uint8_t *next = g_mdx_range ? g_exec_cur : g_exec_next;
    g_mdxc = !next ? (typeof(g_mdxc)){0} : (typeof(g_mdxc)){next, (__bridge const void *)g_enc, cnt, ig, il, g_stat_pass, i, mp, it};
}
static int mdx_next(const p_draw *dw, const p_draw_idx *di) {
    uint64_t cnt = dw ? dw->mdi_cnt : di->mdi_cnt, out, sib_ig = 0, sib_il = 0; int i = dw ? dw->mdi_i : di->mdi_i;
    if (!cnt || !g_mdxc.next || g_mdxc.next != g_exec_cur || !g_enc || g_mdxc.enc != (__bridge const void *)g_enc || g_mdxc.pass != g_stat_pass || g_mdxc.cnt != cnt || g_mdxc.i + 1 != i
        || passdump()) return 0;
    int sp = di && di->itype >= 1 && ib_is_sparse(di->ibuf);
    if (!mdx_find_sib(dw ? dw->ind : di->ind, cnt, dw ? 4u : 5u, i, sp ? di->ibuf : 0, sp ? (uint8_t)di->itype : 0, &out, &sib_ig, &sib_il) || !out) return 0;
    if (sp && sib_ig != g_mdxc.ig) return 0;
    if (dw) enc_r_draw_indirect(g_enc, g_mdxc.mp, out); else enc_r_draw_indexed_indirect(g_enc, g_mdxc.mp, g_mdxc.it, g_mdxc.ig, g_mdxc.il, out);
    g_stat_draw++; g_ua_rp_bar = g_fb_bar; g_mdx_fast++; g_mdxc.next = g_mdx_range ? g_exec_cur : g_exec_next; g_mdxc.i = i;
    return 1;
}
