// Compute dispatch hoisting, PSO cache rotation/prefetch, compute dispatch, and buffer<->texture copies (included by nvn_mtl.m).
// ---------- Compute dispatches moved ahead of the render pass they would split (DM_NVN_CS_HOIST) ----------
// Metal cannot run a compute dispatch inside a render pass, so a dispatch between two draws of one pass ends it, and on a tile-based GPU every attachment is stored and loaded again:
// Breath of the Wild runs one GPU particle dispatch per emitter between the G-buffer's effect draws, six to eight splits of a 1600x900 G-buffer a frame (about 350 MB of attachment
// traffic). When a draw opens a pass, the ops after it are scanned up to the first op that would end the pass anyway; each dispatch met on the way runs right away, before the pass
// opens, if moving it ahead of the draws before it in that stretch changes nothing they read or write: it writes no memory those draws read (vertex, index, indirect, uniform and
// storage buffers; storage buffers count as written by the dispatch), samples no colour attachment of the pass, writes no image, and the draws write no memory (no storage buffer,
// image or transform feedback). Replay then skips it, and the pass stays open across it. A dispatch that samples the pass's depth attachment sees it as the pass began, so it moves
// only while no draw before it in the pass has depth writes on (until then that depth is the same; Breath of the Wild's particle collision samples the G-buffer depth). On by default
// (0 off): Breath of the Wild at 900p on an M2 Max, 28 → 8 compute encoders and 149 → 129 render passes a frame, frame p50 10.2 → 8.8 ms
// A game barrier of CSH_BAR's bits alone does not stop the scan: it orders memory, the draws scanned write none, what a moved dispatch would overwrite of their reads is compared
// (csh_hit), and a dispatch moved from behind the barrier keeps it against the dispatches moved before it (g_dsp_game_bar). Link's Awakening puts each cut-grass emitter's dispatch
// between two barriers (0x20 before it, 0x1 after it) inside the 2048x2048 shadow pass: eight splits a frame, 20 MB loaded and 16 MB stored each
enum { CSH_BAR = NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_INVALIDATE_SHADER_BIT };
static int cshoist_on(void) { static int m = -1; if (m < 0) { const char *e = getenv("DM_NVN_CS_HOIST"); m = !(e && !strcmp(e, "0")); if (!m) MLOG("DM_NVN_CS_HOIST=0: compute dispatches between the draws of a pass end it"); } return m; }
typedef struct { uint64_t lo, hi; } csh_rng;
enum { CSH_RN = 1024, CSH_MAX = 64 };
static const uint8_t *g_csh_op[CSH_MAX]; static int g_csh_n; static uint64_t g_csh_moved, g_csh_depth, g_csh_stop[8];   // dispatches run ahead and not yet met by replay; moved, of them sampling the pass's depth; why scans stopped
static int csh_has(const uint8_t *p) { for (int i = 0; i < g_csh_n; i++) if (g_csh_op[i] == p) return 1; return 0; }
static int csh_take(const uint8_t *p) { for (int i = 0; i < g_csh_n; i++) if (g_csh_op[i] == p) { g_csh_op[i] = g_csh_op[--g_csh_n]; return 1; } return 0; }
static int csh_add(csh_rng *r, int *n, uint64_t a, uint64_t sz) {
    if (!a) return 1;
    // Sparse virtual addresses can name the same storage through different
    // pools. A guest-address comparison cannot establish independence there.
    if (!sz || sz > UINT64_MAX - a || *n >= CSH_RN || nvn_sparse_alias(a, a + sz)) return 0;
    r[(*n)++] = (csh_rng){a, a + sz}; return 1;
}
// A range a draw reads, listed once: the scan's first draw has what every draw shares, the last ones their emitter's (the first and last 32 are looked at)
static int csh_read(csh_rng *r, int *n, uint64_t a, uint64_t sz) {
    for (int i = 0; i < *n; i++) { if (i == 32 && *n > 64) i = *n - 32; if (r[i].lo == a && r[i].hi == a + sz) return 1; }
    return csh_add(r, n, a, sz);
}
static int csh_hit(const csh_rng *a, int na, const csh_rng *b, int nb) { for (int i = 0; i < na; i++) for (int j = 0; j < nb; j++) if (a[i].lo < b[j].hi && b[j].lo < a[i].hi) return 1; return 0; }
static uint64_t csh_sbuf_len(uint64_t addr, uint64_t size) {
    if (!addr || size) return size;
    uint64_t plo = 0, phi = 0;
    return mtl_pool_span(addr, &plo, &phi) && phi > addr ? phi - addr : 0;
}
static int csh_attachment_hit(uint64_t addr, uint64_t size) {
    if (!addr) return 0;
    csh_rng access[1]; int na = 0; if (!csh_add(access, &na, addr, size)) return 1;
    for (int k = 0; k < 9; k++) {
        const tex_t *t = k == 8 ? R.rt.depth : k < R.rt.n ? R.rt.color[k] : NULL;
        if (!t || !t->mem) continue;
        csh_rng storage[1]; int ns = 0;
        if (!csh_add(storage, &ns, (uint64_t)t->mem, t->L.size) || csh_hit(access, na, storage, ns)) return 1;
    }
    return 0;
}
// The memory a draw reads besides textures; 0 when it cannot be listed or the draw may write memory
static int csh_draw_reads(NvProg *pr, const p_draw *dw, const p_draw_idx *di, csh_rng *r, int *n) {
    if (!pr || pr->sh[2] || pr->sh[3] || pr->sh[4] || S.rast_discard || S.tf_on || (dw && dw->mdi_cnt) || (di && (di->mdi_cnt || di->ind))) return 0;
    for (int k = 0; k < 16; k++) if (S.vbuf[k].size && !csh_read(r, n, S.vbuf[k].address, S.vbuf[k].size)) return 0;   // an empty stream reads no guest memory
    if (di && !csh_read(r, n, di->ibuf, (uint64_t)(di->count > 0 ? di->count : 0) * 4 + 16)) return 0;
    if (!csh_read(r, n, dw ? dw->ind : di ? di->ind : 0, 32)) return 0;
    for (int st = 0; st < 2; st++) { __unsafe_unretained NvShader *sh = pr->sh[st]; if (!sh) continue;
        if (sh->rf.bindless || sh->rf.dyn) return 0;
        for (int i = 0; i < sh->rf.nb; i++) { const nvn_rbind *b = &sh->rf.b[i];
            switch (b->kind) {
                case NVN_RB_CBUF: case NVN_RB_UBOP: if (b->reg < 16 && !csh_read(r, n, S.ubo[st][b->reg].addr, S.ubo[st][b->reg].size)) return 0; break;
                case NVN_RB_TEX: { uint64_t h = bound_tex(st, b->reg); int tid = bound_tex_id(h); if (tid < 0) break;
                    os_unfair_lock_lock(&g_rmu); tex_t t = tid < g_ntreg && g_treg[tid].ok ? g_treg[tid].t : (tex_t){0}; os_unfair_lock_unlock(&g_rmu);
                    // Linear and buffer textures can read directly from pool
                    // buffers. Include storage even when reflection calls it TEX.
                    if (!t.serial || !csh_read(r, n, (uint64_t)t.mem, t.L.size)) return 0;
                    break; }
                case NVN_RB_TEXU: case NVN_RB_TEXD: case NVN_RB_TEXA: return 0;
                case NVN_RB_SBUFP: {   // one the shader only reads (light lists) is a read like a uniform buffer's
                    if (b->reg >= 16 || (b->rw && !(sh->sb_ro >> b->reg & 1))) return 0;
                    uint64_t addr = S.ssbo[st][b->reg].addr, sz = csh_sbuf_len(addr, S.ssbo[st][b->reg].size);
                    if (!csh_read(r, n, addr, sz)) return 0;
                    break; }
                case NVN_RB_SBUFU: case NVN_RB_SBUFQ: case NVN_RB_IMG: case NVN_RB_IMGU: case NVN_RB_IMGQ: case NVN_RB_IMGP: case NVN_RB_TBUF: case NVN_RB_GMEM: return 0;   // may write memory, or reads memory not listed here
                default: break; } } }
    return 1;
}
// A dispatch at its place in the stream (S as it is there): its writable storage buffers (in w), and whether it samples a colour attachment of the pass (refused) or the depth (*depth)
static int csh_cs(NvShader *cs, const p_dispatch *dp, csh_rng *w, int *nw, int *depth) {
    if (!cs || cs->builtin || dp->ind || cs->rf.bindless || cs->rf.dyn) return 0;
    for (int i = 0; i < cs->rf.nb; i++) { const nvn_rbind *b = &cs->rf.b[i];
        switch (b->kind) {
            case NVN_RB_SBUFP: {
                if (b->reg >= 16) return 0;
                uint64_t addr = S.ssbo[5][b->reg].addr, sz = csh_sbuf_len(addr, S.ssbo[5][b->reg].size);
                int is_rw = b->rw && !(cs->sb_ro >> b->reg & 1);
                if (csh_attachment_hit(addr, sz) || (is_rw && !csh_add(w, nw, addr, sz))) return 0;
                break; }
            case NVN_RB_CBUF: case NVN_RB_UBOP: if (b->reg >= 16 || csh_attachment_hit(S.ubo[5][b->reg].addr, S.ubo[5][b->reg].size)) return 0; break;
            case NVN_RB_SBUFU: case NVN_RB_SBUFQ: case NVN_RB_IMG: case NVN_RB_IMGU: case NVN_RB_IMGQ: case NVN_RB_IMGP: case NVN_RB_TEXU: case NVN_RB_TEXD: case NVN_RB_TEXA: case NVN_RB_GMEM: return 0;
            case NVN_RB_TEX: case NVN_RB_TBUF: { uint64_t h = bound_tex(5, b->reg); int tid = bound_tex_id(h); if (tid < 0) break;
                os_unfair_lock_lock(&g_rmu); tex_t t = tid < g_ntreg && g_treg[tid].ok ? g_treg[tid].t : (tex_t){0}; os_unfair_lock_unlock(&g_rmu);
                if (!t.serial) return 0;
                for (int k = 0; k < R.rt.n && k < 8; k++) if (tex_storage_overlap(&t, R.rt.color[k])) return 0;
                if (tex_storage_overlap(&t, R.rt.depth)) *depth = 1;
                break; }
            default: break; } }
    return 1;
}
// Whether a dispatch comes before the first op that would stop cs_hoist_try's scan, looking at op codes only. Most passes have none: the scan then saved and restored the
// whole replay state (S, R) and marked every argument table dirty at each pass's first draw for nothing (BotW: 2.5% of the submit thread in those copies alone).
// Ops it cannot rule out (draws whose reads may stop the full scan) count as passable, so a 1 here only means the full scan may move something
static int csh_dispatch_ahead(void) {
    op_cursor cur = {.p = g_exec_next}; for (int k = 0; k < g_ret_n; k++) cur.ret[cur.ret_n++] = g_ret[k];
    for (int guard = 0; guard < 4096; guard++) {
        const uint8_t *q; op_hdr hq; const void *aq;
        if (!op_next(&cur, &q, &hq, &aq)) return 0;
        switch (hq.op) {
            case OP_DISPATCH: return 1;
            case OP_BARRIER: { uint32_t bits; memcpy(&bits, aq, sizeof bits); if (bits & ~(uint32_t)CSH_BAR) return 0; continue; }
            case OP_DRAW: case OP_DRAW_IDX:
            case OP_ALPHA_REF: case OP_BIND_IMG: case OP_BIND_PROGRAM: case OP_BIND_SAMP: case OP_BIND_SSBO: case OP_BIND_STATE: case OP_BIND_TEX: case OP_BIND_TEX1:
            case OP_BIND_UBO: case OP_BIND_UBO_SMALL: case OP_BIND_VATTR: case OP_BIND_VBUF: case OP_BIND_VBUF1: case OP_BIND_VSTREAM: case OP_BLEND_COLOR: case OP_COPY_STRIDE:
            case OP_DEPTH_CLAMP: case OP_DEPTH_BOUNDS: case OP_DEPTH_RANGE: case OP_POLY_OFFSET: case OP_PRIM_RESTART: case OP_PUSH_CONST: case OP_RAST_DISCARD: case OP_RENDER_COND: case OP_SCISSOR: case OP_SET_SAMP_POOL:
            case OP_SET_TEX_POOL: case OP_STENCIL: case OP_TF_BIND: case OP_VIEWPORTS: case OP_VP_SWIZZLE:
                continue;
            default: return 0;   // OP_TF_STATE and everything state_op does not take stop the full scan too
        }
    }
    return 0;   // cs_hoist_try also stops at 4096 ops, so no dispatch past the guard can be reached
}
static int cs_hoist_try(NvProg *pr0, const p_draw *dw0, const p_draw_idx *di0) {
    if (!g_exec_next || g_ret_n > 8 || R.clear_d || R.clear_s) return 0;
    for (int i = 0; i < 8; i++) if (R.clear_c[i]) return 0;   // a clear this pass takes as its load action comes before anything a moved dispatch could read
    if (!csh_dispatch_ahead()) { g_csh_stop[5]++; return 0; }
    static csh_rng rd[CSH_RN]; int nrd = 0;
    if (!csh_draw_reads(pr0, dw0, di0, rd, &nrd)) { g_csh_stop[0]++; return 0; }
    op_cursor cur = {.p = g_exec_next}; for (int k = 0; k < g_ret_n; k++) cur.ret[cur.ret_n++] = g_ret[k];
    static typeof(S) Ssave; memcpy(&Ssave, &S, sizeof S); typeof(R) Rsave = R; int pso_dirty = g_pso_dirty, dss_dirty = g_dss_dirty, moved = 0;
    int dwrote = R.rt.depth && (S.ds.dw || S.ds.st), bar = 0;   // dwrote: either plane, a compute texture view may read stencil; bar: a game barrier passed since the last dispatch
    int nran = g_csh_n; uint64_t ran = 0; _Static_assert(CSH_MAX <= 64, "ran holds a bit for each");   // dispatches an earlier scan ran, not yet met by replay: the pass they were moved ahead of ended (a snapshot, a write) and opens again before them
    for (int guard = 0; guard < 4096; guard++) {
        const uint8_t *q; op_hdr hq; const void *aq;
        if (!op_next(&cur, &q, &hq, &aq)) break;
        if (hq.op == OP_BARRIER) { uint32_t bits; memcpy(&bits, aq, sizeof bits); if (bits & ~(uint32_t)CSH_BAR) { g_csh_stop[5]++; break; } bar |= bits != 0; continue; }
        // SetRenderEnable / SetRenderEnableConditional only gate graphics draws and clears, never compute dispatches, and do not end the render pass.
        // For conditional mode (rc->mode < 2), record the 32-byte report range in rd so no hoisted dispatch can overwrite the condition memory.
        if (hq.op == OP_RENDER_COND) {
            const p_render_cond *rc = aq;
            if (rc->mode < 2 && !csh_add(rd, &nrd, rc->addr, 32)) { g_csh_stop[5]++; break; }
            continue;
        }
        if (hq.op == OP_DRAW || hq.op == OP_DRAW_IDX) {
            p_draw tdw; p_draw_idx tdi; const p_draw *d = hq.op == OP_DRAW ? draw_rec(aq, hq.size, &tdw) : NULL; const p_draw_idx *x = hq.op == OP_DRAW_IDX ? draw_idx_rec(aq, hq.size, &tdi) : NULL;
            prog_resolve(); __unsafe_unretained NvProg *pr = S.prog ? prog_get(S.prog) : nil;
            if (!csh_draw_reads(pr, d, x, rd, &nrd)) { g_csh_stop[1]++; break; }
            if (R.rt.depth && (S.ds.dw || S.ds.st)) dwrote = 1;
            continue; }
        if (hq.op == OP_DISPATCH) {
            int done = 0; for (int i = 0; i < nran && !done; i++) if (!(ran >> i & 1) && g_csh_op[i] == q) { ran |= 1ull << i; done = 1; }
            if (done) continue;   // not a second time
            const p_dispatch *dp = aq; __unsafe_unretained NvShader *cs = S.cprog && prog_get(S.cprog) ? prog_get(S.cprog)->sh[5] : nil;
            static csh_rng wr[CSH_RN]; int nwr = 0, depth = 0;
            if (!csh_cs(cs, dp, wr, &nwr, &depth)) { g_csh_stop[2]++; break; }
            if (depth && dwrote) { g_csh_stop[7]++; break; }   // it would miss depth the draws before it wrote
            if (csh_hit(wr, nwr, rd, nrd)) { g_csh_stop[3]++; break; }   // the draws before it read what it writes
            if (g_nlc && lc_stage_conflicts(cs, 5)) { g_csh_stop[5]++; break; }   // would need to land a waiting clear ahead of earlier draws
            if (g_csh_n >= CSH_MAX) { g_csh_stop[4]++; break; }
            PD("H %llu dispatch %s moved ahead of the pass%s", g_stat_pass + 1, cs->key, depth ? " (samples the pass's depth, which no draw before it wrote)" : "");
            if (bar) { g_dsp_game_bar = 1; bar = 0; }   // after the dispatches moved before it, as the game ordered them
            dispatch(dp); g_csh_op[g_csh_n++] = q; g_csh_moved++; g_csh_depth += depth; moved++;
            continue; }
        if (hq.op == OP_TF_STATE) { g_csh_stop[5]++; break; }   // saves/restores counters in GPU memory
        if (state_op(hq.op, aq)) continue;
        g_csh_stop[5]++; break;   // anything else may end the pass, write memory or depend on the order (copies, updates, clears, targets, queries)
    }
    if (cur.bad) g_csh_stop[6]++;
    memcpy(&S, &Ssave, sizeof S); R = Rsave; g_pso_dirty = pso_dirty || moved; g_dss_dirty = dss_dirty || moved; state_restore_caches(); prog_resolve();
    { static int once; if (moved && !once++) MLOG("compute dispatches moved ahead of the render pass they would split (DM_NVN_CS_HOIST): first case pass %llu, %d dispatches", g_stat_pass + 1, moved); }
    return moved;
}
void mtl_geomesh_stats(uint64_t *n, uint64_t *wait, uint64_t *run_draws, uint64_t *runs, uint64_t ends[5]) { *n = g_geo_mesh_n; *wait = g_geo_mesh_wait; *run_draws = g_mrun_draws; *runs = g_mrun_runs; memcpy(ends, g_mrun_ends, sizeof g_mrun_ends); }
// Geometry draws the compute path drew since the last call, by reason, and the three pairs that drew most of them: "<n> draws; <reason> <n>, ...; most: <vertex>+<geometry> (<reason>) <n>, ..."
// → the draws (0: none, nothing written)
uint64_t mtl_geocomp_stats(char *out, size_t cap) {
    static uint64_t prev[GCP_N]; uint64_t total = 0; size_t o = 0; out[0] = 0;
    os_unfair_lock_lock(&g_gcp_lk);   // gcp_count runs on the encoding thread
    for (int w = 0; w < GCP_N; w++) total += g_gcp[w] - prev[w];
    if (!total) { g_gcp_npair = 0; os_unfair_lock_unlock(&g_gcp_lk); return 0; }
    o += (size_t)snprintf(out + o, o < cap ? cap - o : 0, "%llu draws;", (unsigned long long)total);
    int first = 1;
    for (int w = 0; w < GCP_N; w++) if (g_gcp[w] != prev[w]) { o += (size_t)snprintf(out + o, o < cap ? cap - o : 0, "%s %s %llu", first ? "" : ",", g_gcp_name[w], (unsigned long long)(g_gcp[w] - prev[w])); first = 0; prev[w] = g_gcp[w]; }
    o += (size_t)snprintf(out + o, o < cap ? cap - o : 0, "; most:");
    for (int k = 0; k < 3; k++) {
        int best = -1; for (int i = 0; i < g_gcp_npair; i++) if (g_gcp_pair[i].n && (best < 0 || g_gcp_pair[i].n > g_gcp_pair[best].n)) best = i;
        if (best < 0) break;
        o += (size_t)snprintf(out + o, o < cap ? cap - o : 0, "%s %s+%s (%s) %llu", k ? "," : "", g_gcp_pair[best].vs ? g_gcp_pair[best].vs->key : "-", g_gcp_pair[best].gs ? g_gcp_pair[best].gs->key : "-",
                              g_gcp_name[g_gcp_pair[best].why], (unsigned long long)g_gcp_pair[best].n);
        g_gcp_pair[best].n = 0;
    }
    g_gcp_npair = 0; os_unfair_lock_unlock(&g_gcp_lk);
    return total;
}
void mtl_geohoist_stats(uint64_t *moved, uint64_t *runs, uint64_t *stops) { *moved = g_geo_hoisted; *runs = g_geo_hoist_runs; memset(stops, 0, 6 * sizeof *stops); stops[3] = g_geo_dependency_splits; }
void mtl_cshoist_stats(uint64_t *moved, uint64_t *depth, uint64_t *stops) { *moved = g_csh_moved; *depth = g_csh_depth; for (int i = 0; i < 8; i++) stops[i] = g_csh_stop[i]; }
// Physical color attachments the selected pipeline can write. A merged pass remaps logical outputs and channel masks; a specialized fragment's outputs are unknown here.
static uint32_t draw_color_writes(__unsafe_unretained NvProg *pr) {
    __unsafe_unretained NvShader *fs = pr ? pr->sh[1] : nil;   // the program holds it: no retain and release a draw (as below, where a draw's helpers name its shaders)
    if (!fs || S.rast_discard) return 0;
    uint32_t outputs = g_pso_fsfn || !fs->rf.color_known ? UINT32_MAX : fs->rf.color_mask;
    if (__builtin_expect(!g_pso_lmap, 1)) {
        uint32_t cm = S.chmask.mask;
        cm = (cm | (cm >> 1)) & 0x55555555u;
        cm = (cm | (cm >> 2)) & 0x11111111u;
        cm = (cm | (cm >> 3)) & 0x03030303u;
        cm = (cm | (cm >> 6)) & 0x000f000fu;
        return ((cm | (cm >> 12)) & 0xffu) & outputs;
    }
    uint32_t mask = 0;
    for (int i = 0; i < 8; i++) {
        unsigned l = g_pso_lmap[i];
        if (l < 8 && ((S.chmask.mask >> (4 * l)) & 0xf) && (outputs >> l & 1)) mask |= 1u << i;
    }
    return mask;
}
// Large calls take one record regardless of the declared maximum. The fast path masks the strided range in one
// dispatch (mdx_mask_range / sib_plan_range, supporting positive, negative and zero strides) for both native and
// pre-Apple10 pv_mesh draws; conversion paths need a resolved count. Beyond the mask table's capacity read the count once, so
// even an INT_MAX maximum with only a few live draws does not allocate or encode billions of masked draws.
static void draw_multi(const p_multi_draw *m) {
    if (!m->cnt || m->max <= 0) return;
    ubd_land();   // a deferred inline update can feed the count or any record in the range
    if (__builtin_expect(g_nlc != 0, 0)) {
        if (m->cnt <= UINT64_MAX - 4) lc_land_storage_range(m->cnt, m->cnt + 4);
        else lc_land_storage_backed();
        if (m->ind) {
            uint64_t lo, span;
            if (mdx_multi_span(m->ind, m->stride, (uint32_t)m->max, m->itype < 0 ? 16ull : 20ull, &lo, &span))
                lc_land_storage_range(lo, lo + span);
            else lc_land_storage_backed();
        }
    }
    p_draw arr = {.prim = m->prim, .instances = 1, .ind = m->ind, .mdi_cnt = m->cnt};
    p_draw_idx idx = {.prim = m->prim, .itype = m->itype, .instances = 1, .ibuf = m->ibuf, .ind = m->ind, .mdi_cnt = m->cnt};
    p_draw *dw = m->itype < 0 ? &arr : NULL;
    p_draw_idx *di = dw ? NULL : &idx;
    uint32_t n = (uint32_t)m->max;
    uint32_t pv_ex = !pv_hw() ? pv_mdx_extra_bst(S.bst, dw, di) : 0;
    int big_ind = di && big_ind_should_resolve(di->ibuf);
    if (!big_ind && n <= MDX_SLOTS && mdx_wanted(dw, di)) {
        uint32_t bw = dw ? 4u : 5u, rw = bw | pv_ex; uint64_t og = 0, sib_ig = 0, sib_il = 0, icb_rg = 0; void *icb_ptr = NULL;
        int can_icb = !pv_ex && !icb_no_has_bst(S.bst) && mdx_icb_ok_m(m, bw) && !g_vsdump_on && !g_ks_left && !S.tf_on && !S.rast_discard && !g_geo_program && !g_pvm.on && !g_mtk.on && !g_geo_mesh.on && !g_wl.on && !g_rp.fsp_pass;
        if (can_icb) {
            uint64_t kb_i = m->itype >= 1 ? m->ibuf : 0; uint8_t kt_i = m->itype >= 1 ? (uint8_t)m->itype : 0; uint8_t pr_i = (uint8_t)m->prim;
            if (!mdxr_find_icb(m->ind, m->cnt, m->stride, n, bw, kb_i, kt_i, pr_i, 1, NULL, NULL, NULL, &icb_ptr, &icb_rg)) {
                if (mdx_run_multi_ex(m, 0, 1))
                    mdxr_find_icb(m->ind, m->cnt, m->stride, n, bw, kb_i, kt_i, pr_i, 1, NULL, NULL, NULL, &icb_ptr, &icb_rg);
            }
            if (icb_ptr && icb_rg) {
                g_mdxc.next = NULL; g_pvm_mdxc.next = NULL;
                g_mdx_icb = (__bridge id<MTLIndirectCommandBuffer>)icb_ptr;
                g_mdx_icb_range_gpu = icb_rg;
                g_mdx_icb_reject = 0;
                arr.mdi_i = idx.mdi_i = 0;
                draw(dw, di);
                g_mdx_icb = nil; g_mdx_icb_range_gpu = 0;
                if (!g_mdx_icb_reject) {
                    g_md_masked_calls++; g_md_masked += n; g_mdx_icb_calls++; g_mdx_icb_max += n;
                    return;
                }
                g_mdx_icb_reject = 0;
            }
        }
        int sp = di && m->itype >= 1 && ib_is_sparse(m->ibuf);
        uint64_t kb = sp ? m->ibuf : 0; uint8_t kt = sp ? (uint8_t)m->itype : 0;
        if (!mdxr_find_sib(m->ind, m->cnt, m->stride, n, rw, kb, kt, &og, &sib_ig, &sib_il)) {
            og = mdx_run_multi_ex(m, pv_ex, 0);
            if (og) mdxr_find_sib(m->ind, m->cnt, m->stride, n, rw, kb, kt, &og, &sib_ig, &sib_il);
        }
        if (og) {
            g_md_masked_calls++; g_md_masked += n;
            g_mdxc.next = NULL; g_pvm_mdxc.next = NULL;
            g_mdx_range = m; g_mdx_range_out = og; g_mdx_range_words = rw; g_mdx_range_ib_gpu = sib_ig; g_mdx_range_ib_len = sib_il;
            arr.mdi_i = idx.mdi_i = 0;
            draw(dw, di);
            g_mdx_range_out = 0; g_mdx_range_words = 0; g_mdx_range_ib_gpu = 0; g_mdx_range_ib_len = 0;
            if (n > 1 && g_mdxc.next && g_mdxc.next == g_exec_cur && g_enc && g_mdxc.enc == (__bridge const void *)g_enc && g_mdxc.pass == g_stat_pass && g_mdxc.cnt == m->cnt && g_mdxc.i == 0 && !passdump()) {
                if (dw) {
                    for (uint32_t i = 1; i < n; i++) enc_r_draw_indirect(g_enc, g_mdxc.mp, og + 48ull * i);
                } else {
                    for (uint32_t i = 1; i < n; i++) enc_r_draw_indexed_indirect(g_enc, g_mdxc.mp, g_mdxc.it, g_mdxc.ig, g_mdxc.il, og + 48ull * i);
                }
                g_stat_draw += n - 1; g_ua_rp_bar = g_fb_bar; g_mdx_fast += n - 1;
            } else if (n > 1 && g_pvm_mdxc.next && g_pvm_mdxc.next == g_exec_cur && g_enc && g_pvm_mdxc.enc == (__bridge const void *)g_enc && g_pvm_mdxc.pass == g_stat_pass && g_pvm_mdxc.cnt == m->cnt && g_pvm_mdxc.i == 0 && !passdump()) {
                pv_mdx_draw_range(og, n);
            } else {
                for (uint32_t i = 1; i < n; i++) {
                    arr.mdi_i = idx.mdi_i = (int32_t)i;
                    arr.ind = idx.ind = m->ind + (uint64_t)i * (uint64_t)m->stride;
                    g_mdx_range_out = og + 48ull * i; g_mdx_range_words = rw; g_mdx_range_ib_gpu = sib_ig; g_mdx_range_ib_len = sib_il;
                    draw(dw, di);
                }
                g_mdx_range_out = 0; g_mdx_range_words = 0; g_mdx_range_ib_gpu = 0; g_mdx_range_ib_len = 0;
            }
            g_mdx_range = NULL;
            g_mdxc.next = NULL; g_pvm_mdxc.next = NULL;
            return;
        }
    }
    n = MIN(n, mdi_count(m->cnt));
    arr.mdi_cnt = idx.mdi_cnt = 0; g_md_counted_calls++; g_md_counted += n;
    for (uint32_t i = 0; i < n; i++) {
        arr.mdi_i = idx.mdi_i = (int32_t)i;
        arr.ind = idx.ind = m->ind + (uint64_t)i * (uint64_t)m->stride;
        draw(dw, di);
    }
    g_mdx_range = NULL;
    g_mdxc.next = NULL; g_pvm_mdxc.next = NULL;
}
static void draw_(const p_draw *dw, const p_draw_idx *di);
// Diagnostic switch for measuring an upper bound DM_NVN_SKIP_FS=<fragment key>[,<fragment key>...] (none by default): drops all draws of these fragment shaders (the picture will be wrong;
// only used in real-device ABA to measure "how much GPU time this class of draws is worth in total"), and the same-process alternating measurement's phase (DM_NVN_UB). Task / mesh
// draws (mesh_tasks_draw) take it too: before, they went past it, so a bisection by fragment key never dropped a mesh draw
static __attribute__((noinline, cold)) int skip_fs_draw_slow(__unsafe_unretained NvProg *pr) {
    static char sk[16][20];
    if (g_skip_fs_n < 0) { g_skip_fs_n = 0; for (const char *q = getenv("DM_NVN_SKIP_FS"); q && *q && g_skip_fs_n < 16; q = strchr(q, ',') ? strchr(q, ',') + 1 : q + strlen(q)) { size_t n = strcspn(q, ","); if (n > 16) n = 16; memcpy(sk[g_skip_fs_n], q, n); sk[g_skip_fs_n++][n] = 0; }
                   if (g_skip_fs_n) MLOG("DM_NVN_SKIP_FS: dropping the draws of %d fragment shaders (diagnostic; the picture is wrong)", g_skip_fs_n); }
    if (!pr || !pr->sh[1]) return 0;
    if (g_ub_n > 0 && ub_skip(pr->sh[1]->key)) return 1;   // In-process alternating measurement: this phase drops this class
    for (int i = 0; i < g_skip_fs_n; i++) if (!strncmp(pr->sh[1]->key, sk[i], strlen(sk[i]))) return 1;
    return 0;
}
static int rt_has_depth(void) {
    if (g_enc) return g_pass.hd && R.rt.depth != NULL;
    if (!R.has_rt || !R.rt.depth) return 0;
    uint32_t nf = R.rt.has_dview && R.rt.dview.set_format ? R.rt.dview.format : R.rt.depth->d.format, pf = 0;
    return nvn_fmt_to_mtl((int)nf, &pf, NULL) && (pf == MTLPixelFormatDepth16Unorm || pf == MTLPixelFormatDepth32Float || pf == MTLPixelFormatDepth32Float_Stencil8);
}
static __attribute__((noinline, cold)) void draw_entry_passdump_cold(const p_draw *dw, const p_draw_idx *di) {
    if (!dw && !di) return;
    NvProg *p = g_geo_program ? g_geo_program : S.prog ? prog_get(S.prog) : nil;
    PD("j %llu draw-entry vs=%s fs=%s gs=%s prim=%d count=%d instances=%d indexed=%d indirect=%#llx discard=%d feedback=%d", g_stat_pass + !g_enc,
       p && p->sh[0] ? p->sh[0]->key : "-", p && p->sh[1] ? p->sh[1]->key : "-", p && p->sh[2] ? p->sh[2]->key : "-",
       dw ? dw->prim : di->prim, dw ? dw->count : di->count, dw ? dw->instances : di->instances, di != NULL,
       (unsigned long long)(dw ? dw->ind : di->ind), S.rast_discard, S.tf_on);
}
static __attribute__((noinline, cold)) void draw_indlog_cold(uint64_t ia, const p_draw_idx *di) {
    unsigned long long pass = g_stat_pass + !g_enc, fr = (unsigned long long)atomic_load(&g_cur_frame); uint64_t ib = di ? di->ibuf : 0; int isz = di ? (di->itype == 0 ? 1 : di->itype == 1 ? 2 : 4) : 0;
    uint32_t e_[2] = {0}; vm_size_t eg = 0; int eok = vm_read_overwrite(mach_task_self(), (vm_address_t)ia, sizeof e_, (vm_address_t)e_, &eg) == KERN_SUCCESS; uint32_t e0 = e_[0], e1 = e_[1];
    [g_commit_blocks addObject:^{
        uint32_t a[16] = {0}, ix[6] = {0}; vm_size_t got = 0; int ok = vm_read_overwrite(mach_task_self(), (vm_address_t)ia, sizeof a, (vm_address_t)a, &got) == KERN_SUCCESS;
        uint8_t raw[24] = {0}; int ok_i = ok && ib && vm_read_overwrite(mach_task_self(), (vm_address_t)(ib + (uint64_t)a[2] * (uint64_t)isz), (vm_size_t)(6 * isz), (vm_address_t)raw, &got) == KERN_SUCCESS;
        for (int k = 0; ok_i && k < 6; k++) ix[k] = isz == 1 ? raw[k] : isz == 2 ? ((uint16_t *)raw)[k] : ((uint32_t *)raw)[k];
        if (!ok) MLOG("[pass] indirect args F%llu pass %llu at %#llx: unreadable", fr, pass, (unsigned long long)ia);
        else MLOG("[pass] indirect args F%llu pass %llu at %#llx: %u %u %u %d %u (at encode %s%u %u)%s indices %u %u %u %u %u %u; words 5-15 %x %x %x %x %x %x %x %x %x %x %x", fr, pass, (unsigned long long)ia,
                  a[0], a[1], a[2], (int)a[3], a[4], eok ? "" : "unreadable ", e0, e1, ok_i ? "" : " (index buffer unreadable)", ix[0], ix[1], ix[2], ix[3], ix[4], ix[5],
                  a[5], a[6], a[7], a[8], a[9], a[10], a[11], a[12], a[13], a[14], a[15]); }];
}
static __attribute__((noinline, cold)) void draw_passdump_cold(__unsafe_unretained NvProg *pr, const p_draw *dw, const p_draw_idx *di, int prim, MTLScissorRect sc, NSUInteger tw, NSUInteger th) {
    if (!dw && !di) return;
    static uint64_t last_pass = ~0ull; int all = draw_passdump_all();
    if (all || g_kd_force) draw_passdump_row(pr, dw, di);
    if (all && pr->sh[0]) {   // Content fingerprint of each constant buffer of the vertex stage (to judge whether a draw is completely identical across frames: used by the shadow cache etc.); when unreadable (a write pending execution in this submit) record P
        char ub[400]; size_t o = 0; NvShader *v = pr->sh[0];
        for (int i = 0; i < v->rf.nb && o < sizeof ub - 40; i++) if (v->rf.b[i].kind == NVN_RB_CBUF && v->rf.b[i].reg < 16) {
            const p_bind_buf *u = &S.ubo[0][v->rf.b[i].reg]; void *mb; uint64_t mo; const uint8_t *base; uint64_t h = 1469598103934665603ull;
            if (!u->addr || !u->size) { o += snprintf(ub + o, sizeof ub - o, " r%d=-", v->rf.b[i].reg); continue; }
            if (pend_hits(u->addr, u->size) || !mtl_addr(u->addr, u->size, &mb, &mo) || !(base = [(__bridge id<MTLBuffer>)mb contents])) { o += snprintf(ub + o, sizeof ub - o, " r%d=P/%llu", v->rf.b[i].reg, (unsigned long long)u->size); continue; }
            uint64_t h64 = 0; for (uint64_t q = 0; q < u->size; q++) { h = (h ^ base[mo + q]) * 1099511628211ull; if (q == 63) h64 = h; }   // h64: the first 64 bytes (world matrix vec0–3 of the object buffer)
            { static uint64_t hp = ~0ull; static int hn; if (hp != g_stat_pass) { hp = g_stat_pass; hn = 0; }   // For the first 6 draws of each render pass, additionally print buffers of <= 608 bytes in hex (to compare byte by byte which fields changed across frames)
              if (hn < 12 && u->size <= 608 && v->rf.b[i].reg == 3) { hn++; char hx[1300]; for (uint64_t q = 0; q < u->size; q++) snprintf(hx + 2 * q, 3, "%02x", base[mo + q]); PD("x %llu r%d %s", g_stat_pass, v->rf.b[i].reg, hx); } }
            o += snprintf(ub + o, sizeof ub - o, " r%d=%016llx/%llu/%016llx", v->rf.b[i].reg, (unsigned long long)h, (unsigned long long)u->size, (unsigned long long)h64); }
        PD("u %llu%s", g_stat_pass, o ? ub : ""); }
    if (all) { char vb[1600]; size_t o = 0; o += snprintf(vb + o, sizeof vb - o, "nattr=%d", S.nattr);
        for (int i = 0; i < S.nattr && i < 32 && o < sizeof vb - 100; i++) { int st = S.attr[i].stream; if (!S.attr[i].fmt) continue;   // only attributes with a format
            o += snprintf(vb + o, sizeof vb - o, " a%d{fmt=%#x off=%d s=%d stride=%u div=%u vb=%#llx/%llu}", i, S.attr[i].fmt, S.attr[i].offset, st,
                          st < 16 ? S.stream[st].stride : 0, st < 16 ? S.stream[st].divisor : 0, st < 16 ? (unsigned long long)S.vbuf[st].address : 0ull, st < 16 ? (unsigned long long)S.vbuf[st].size : 0ull); }
        PD("v %llu %s", g_stat_pass, vb);
        // DM_NVN_CBDUMP + DM_NVN_CBDUMP_KEY=vertex shader key: also save that draw's vertex streams and indices (F<frame>_p<pass>_vb<stream>_<address>.bin / _ib_<address>.bin)
        const char *cbd = getenv("DM_NVN_CBDUMP"), *cbk = getenv("DM_NVN_CBDUMP_KEY");
        if (cbd && cbk && pr->sh[0] && !strcmp(pr->sh[0]->key, cbk)) {
            char fp[1024];
            for (int st = 0; st < 16; st++) if (S.vbuf[st].address && S.vbuf[st].size) {
                snprintf(fp, sizeof fp, "%s/F%llu_p%llu_vb%d_%llx.bin", cbd, (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass, st, (unsigned long long)S.vbuf[st].address);
                FILE *f = fopen(fp, "wb"); if (f) { fwrite((const void *)S.vbuf[st].address, 1, S.vbuf[st].size, f); fclose(f); } }
            if (di && di->ibuf) {
                snprintf(fp, sizeof fp, "%s/F%llu_p%llu_ib%d_%llx.bin", cbd, (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass, di->itype, (unsigned long long)di->ibuf);
                FILE *f = fopen(fp, "wb"); if (f) { fwrite((const void *)di->ibuf, 1, (size_t)di->count << (di->itype == 2 ? 2 : di->itype), f); fclose(f); } }
        } }
    if (last_pass != g_stat_pass) {
        last_pass = g_stat_pass;
        PD("D %llu prim=%d vc=%d inst=%d blend=%#x wm=%#x dt=%d dw=%d df=%d st=%d sc=%lu,%lu,%lu,%lu tgt=%lux%lu vp=%.0f,%.0f,%.0f,%.0f dr=%g,%g lo=%u", g_stat_pass, prim,
           dw ? dw->count : di->count, dw ? dw->instances : di->instances, S.color.blend_en, S.chmask.mask, (int)S.ds.dt, (int)S.ds.dw, (int)S.ds.df, (int)S.ds.st,
           (unsigned long)sc.x, (unsigned long)sc.y, (unsigned long)sc.width, (unsigned long)sc.height, (unsigned long)tw, (unsigned long)th,
           S.has_vp ? S.vp[0][0] : 0, S.has_vp ? S.vp[0][1] : 0, S.has_vp ? S.vp[0][2] : (float)tw, S.has_vp ? S.vp[0][3] : (float)th, S.has_vp ? S.dr[0] : 0.f, S.has_vp ? S.dr[1] : 1.f, (unsigned)S.color.logic_op);
        PD("s %llu front cmp=%u fail=%u zfail=%u pass=%u ref=%#x read=%#x write=%#x back cmp=%u fail=%u zfail=%u pass=%u ref=%#x read=%#x write=%#x cull=%u winding=%u", g_stat_pass,
           S.ds.sf_f, S.ds.fail_f, S.ds.zfail_f, S.ds.zpass_f, S.st_ref[0], S.st_vmask[0], S.st_wmask[0],
           S.ds.sf_b, S.ds.fail_b, S.ds.zfail_b, S.ds.zpass_b, S.st_ref[1], S.st_vmask[1], S.st_wmask[1], S.poly.cull, S.poly.front);
    }
}
static uint8_t bias_clamp_mode_for(NvProg *pr, int has_color, int has_depth, int count_stats) {
    int sw = bc_sw_mode();
    if (!sw || !sw_on(sw)) return 0;
    if (!S.depth_clamp || !has_depth || has_color) return 0;
    if (!(S.poly.offset_en & NVN_POLYGON_OFFSET_ENABLE_FILL)) return 0;
    if (S.po.factor == 0.0f && S.po.units == 0.0f) return 0;
    if (S.rast_discard || S.tf_on || g_wl.on || g_pvm.on || g_geo_mesh.on || g_mtk.on || g_pso_lmap || g_rp.sm_pass || g_rp.fsp_pass) return 0;
    if (!pr || pr->sh[2] || pr->sh[3] || pr->sh[4] || !pr->sh[0] || !pr->sh[0]->has_bc || pr->sh[0]->layer_out) return 0;
    NvShader *fs = pr->sh[1];
    if (fs && (!fs->noop_depth || S.ms.a2c || atest_on())) { if (count_stats) g_bc_skipped_fs++; return 0; }
    uint8_t mode = (S.po.factor >= 0.0f && S.po.units >= 0.0f && S.po.clamp >= 0.0f) ? 1 :
                   (S.po.factor <= 0.0f && S.po.units <= 0.0f && S.po.clamp <= 0.0f) ? 2 : 3;
    if (!bc_vs_fn(pr->sh[0], 0) || !bc_fs_fn(mode)) return 0;
    if (count_stats) g_bc_draws++;
    return mode;
}
static inline uint8_t draw_bias_clamp(NvProg *pr) { return bias_clamp_mode_for(pr, g_pass.has_color, g_pass.hd, 1); }
static void draw_body(const p_draw *dw, const p_draw_idx *di);
static void draw(const p_draw *dw, const p_draw_idx *di) { cp_stamp start = cp_begin(); if (dw && DM_IS_MESH_TASKS(dw->prim)) mesh_tasks_draw(dw); else draw_(dw, di); cp_end(5, start); }
// The pass dump's line for every attachment of a draw pass and the alias decision (see g_ad), for matching against a frame map
static void ad_dump(MTL4RenderPassDescriptor *d, int need, int relaxed) {
    if (!passdump()) return;
    PD("A %llu alias: pass %s, flush by the rule %d, heaps dirty %d%s", (unsigned long long)g_stat_pass, relaxed ? "relaxed" : "full barrier", need, g_ad_n, g_ad_all ? " (all)" : "");
    for (int k = 0; k < 10; k++) { id<MTLTexture> t = k < 8 ? d.colorAttachments[k].texture : k == 8 ? d.depthAttachment.texture : d.stencilAttachment.texture; if (!t) continue;
        void *base = NULL, *o = ad_owner(t, &base); int bb = t.isSparse ? 2 : 0; id<MTLTexture> u = t; while (u && !bb) { bb = u.buffer != nil; u = u.parentTexture; }
        int hit = 0, same = 0; for (int i = 0; o && i < g_ad_n; i++) if (g_ad[i].owner == o) { hit = 1; same = g_ad[i].tex == base; }
        MTLStoreAction sa = k < 8 ? d.colorAttachments[k].storeAction : k == 8 ? d.depthAttachment.storeAction : d.stencilAttachment.storeAction;
        MTLLoadAction la = k < 8 ? d.colorAttachments[k].loadAction : k == 8 ? d.depthAttachment.loadAction : d.stencilAttachment.loadAction;
        PD("A %llu alias: %s%d %lux%lu fmt %lu load %lu store %lu: %s%s heap=%p%s", (unsigned long long)g_stat_pass, k < 8 ? "c" : k == 8 ? "d" : "s", k < 8 ? k : 0, (unsigned long)t.width, (unsigned long)t.height,
           (unsigned long)t.pixelFormat, (unsigned long)la, (unsigned long)sa, o ? "in a heap" : bb == 2 ? "sparse" : bb ? "buffer-backed" : "own storage", t.parentTexture ? " (a view)" : "", o,
           !hit ? "" : same ? ", heap dirty by this texture" : ", HEAP DIRTY BY ANOTHER TEXTURE"); }
}
// ad_sh_flags bits: 0..2 = lw (1 imgw, 2 sbufw, 4 gmemw), 3 = has_bl (resources host cannot name), 4 = has_tex (NVN_RB_TEX or NVN_RB_TEXU), 5 = has_tex_slot (NVN_RB_TEX only), 7 = computed.
static __attribute__((noinline)) uint8_t ad_sh_flags_build(__unsafe_unretained NvShader *sh) {
    uint8_t f = 0x80u;
    for (int i = 0; i < sh->rf.nb; i++) { const nvn_rbind *b = &sh->rf.b[i]; int k = b->kind;
        if (b->rw) {
            if (k == NVN_RB_IMG || k == NVN_RB_IMGU || k == NVN_RB_IMGQ || k == NVN_RB_IMGP) f |= 1u;
            else if ((k == NVN_RB_SBUFP && !(b->reg < 32 && (sh->sb_ro >> b->reg & 1))) || k == NVN_RB_SBUFU || k == NVN_RB_SBUFQ) f |= 2u;
            else if (k == NVN_RB_GMEM) f |= 4u;
        }
        if (k == NVN_RB_TEX && b->reg < NTEX) f |= 16u | 32u;
        else if (k == NVN_RB_TEXU && !b->n && b->reg < 16 && (!b->soff || b->sreg < 16)) f |= 16u;
        else if (k == NVN_RB_TEXU || k == NVN_RB_TEXD || k == NVN_RB_TEXA || k == NVN_RB_TEXP || k == NVN_RB_TEXH || k == NVN_RB_IMG || k == NVN_RB_IMGU || k == NVN_RB_IMGQ || k == NVN_RB_IMGP || k == NVN_RB_TBUF || k == NVN_RB_TBUFU || k == NVN_RB_GMEM) f |= 8u;
    }
    sh->ad_sh_flags = f;
    return f;
}
static inline void ad_sh_scan(__unsafe_unretained NvShader *sh, int is_fs, int slot_bit, uint8_t *lw, uint8_t *lbl, uint16_t *ltex) {
    if (!sh) return;
    uint8_t f = __builtin_expect(sh->ad_sh_flags != 0, 1) ? sh->ad_sh_flags : ad_sh_flags_build(sh);
    *lw |= f & 7u;
    if (f & 8u) *lbl |= is_fs ? 2u : 1u;
    if (f & 16u) *ltex |= (uint16_t)(1u << slot_bit);
}
static __attribute__((noinline)) void ad_prog_build(__unsafe_unretained NvProg *pr) {
    uint8_t lw = 0, lbl = 0; uint16_t ltex = 0, ltex_slot = 0;
    for (int st = 0; st < 6; st++) {
        __unsafe_unretained NvShader *s = pr->sh[st];
        if (!s) continue;
        ad_sh_scan(s, st == 1, st, &lw, &lbl, &ltex);
        if (s->ad_sh_flags & 32u) ltex_slot |= (uint16_t)(1u << st);
    }
    pr->ad_lw = lw; pr->ad_lbl = lbl; pr->ad_ltex = ltex; pr->ad_ltex_slot = ltex_slot; pr->ad_built = 1;
}
static inline int ad_texu_tid(int st, const nvn_rbind *b, int *unknown) {
    uint64_t usz = 0; const uint8_t *ubase = ubo_rc_base(st, b->reg, &usz);
    if (!ubase) { *unknown = 1; return -1; }
    uint32_t hw = 0;
    if (b->off >= 0 && (uint64_t)b->off + 4 <= usz) memcpy(&hw, ubase + b->off, 4);
    if (b->soff) {
        uint64_t ssz = 0; const uint8_t *sbase = ubo_rc_base(st, b->sreg, &ssz);
        if (!sbase) { *unknown = 1; return -1; }
        uint32_t other = 0; int so = b->soff - 1;
        if (so >= 0 && (uint64_t)so + 4 <= ssz) memcpy(&other, sbase + so, 4);
        hw |= b->raw_id ? other << 20 : other;
    }
    *unknown = 0;
    return ubo_tex_id(hw);
}
static uint64_t g_ad_seen_pass; static uint32_t g_ad_seen[256]; static int g_ad_nseen;   // slot textures already checked in this pass
static inline int ad_scan_tex(__unsafe_unretained NvShader *sh, int st, int *why) {
    if (!sh) return 0;
    if (g_ad_seen_pass != g_stat_pass) { g_ad_seen_pass = g_stat_pass; g_ad_nseen = 0; }
    for (int i = 0; i < sh->rf.nb; i++) { const nvn_rbind *b = &sh->rf.b[i];
        int tid = -1;
        if (b->kind == NVN_RB_TEX && b->reg < NTEX) tid = bound_tex_id(bound_tex(st, b->reg));
        else if (b->kind == NVN_RB_TEXU && !b->n && b->reg < 16 && (!b->soff || b->sreg < 16)) {
            int unk = 0; tid = ad_texu_tid(st, b, &unk);
            if (unk) { *why = 2; return 1; }
        } else continue;
        if (tid < 0) continue;
        int q = 0; for (; q < g_ad_nseen; q++) if (g_ad_seen[q] == (uint32_t)tid) break;
        if (q < g_ad_nseen) continue;
        os_unfair_lock_lock(&g_rmu); void *tv = (tid < g_ntreg && g_treg[tid].ok) ? g_treg[tid].view : NULL; id<MTLTexture> t = (__bridge id<MTLTexture>)tv; os_unfair_lock_unlock(&g_rmu);
        if (!tv) continue;   // unresolved texture slot
        if (g_ad_nseen < 256) g_ad_seen[g_ad_nseen++] = (uint32_t)tid; else { *why = 2; return 1; }
        void *base = NULL, *o = ad_owner(t, &base); if (!o) continue;
        for (int j = 0; j < g_ad_n; j++) if (g_ad[j].owner == o && g_ad[j].tex != base) { *why = 1; return 1; } }
    return 0;
}
// Whether a pre-fragment stage of the draw samples a texture an earlier draw pass stored to and no barrier has covered for those stages (g_rpw)
static int rpw_scan(__unsafe_unretained NvShader *sh, int st) {
    if (!sh) return 0;
    if (g_rpw_seen_pass != g_stat_pass) { g_rpw_seen_pass = g_stat_pass; g_rpw_nseen = 0; }
    for (int i = 0; i < sh->rf.nb; i++) { const nvn_rbind *b = &sh->rf.b[i];
        int tid = -1;
        if (b->kind == NVN_RB_TEX && b->reg < NTEX) tid = bound_tex_id(bound_tex(st, b->reg));
        else if (b->kind == NVN_RB_TEXU && !b->n && b->reg < 16 && (!b->soff || b->sreg < 16)) {
            int unk = 0; tid = ad_texu_tid(st, b, &unk);
            if (unk) return 1;
        } else continue;
        if (tid < 0) continue;
        int q = 0; for (; q < g_rpw_nseen; q++) if (g_rpw_seen[q] == (uint32_t)tid) break;
        if (q < g_rpw_nseen) continue;
        os_unfair_lock_lock(&g_rmu); id<MTLTexture> t = (tid < g_ntreg && g_treg[tid].ok) ? (__bridge id<MTLTexture>)(void *)g_treg[tid].view : nil; os_unfair_lock_unlock(&g_rmu);
        if (!t) continue;
        while (t.parentTexture) t = t.parentTexture;
        if (rpw_has((__bridge void *)t)) return 1;
        if (g_rpw_nseen < 256) g_rpw_seen[g_rpw_nseen++] = (uint32_t)tid; }
    return 0;
}
static void ad_flush_mid(int why, __unsafe_unretained NvShader *sh) {
    if (why == 1) g_ad_mid++; else g_ad_mid_bl++;
    PD("A %llu alias: mid-pass flush before a draw (%s), sh=%.16s", (unsigned long long)g_stat_pass, why == 1 ? "a slot texture on a heap another texture wrote" : "a texture or write the host cannot name", sh ? sh->key : "-");
    [g_enc barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()];
    g_rp.ad_flushed = 1; g_prim_pend = 0; g_rp_wrote_buf = 0; rpw_clear(); ad_clear(); if (g_ad_pd) ad_note(g_ad_pd, g_rp.ad_mask);   // the pass's own stores are still to come
}
// A pre-fragment stage that samples an attachment the open pass cleared or drew into: the texture still holds what an earlier pass stored, as this pass's results reach it only when the
// pass ends, and Metal has no barrier from the fragment stage back to the vertex stage inside a pass. End the pass (a clear still waiting for this draw's pass gets one of its own); ad_draw then orders the next pass's vertex work after its stores (g_rpw).
// Without this only the fragment stage was covered (fb_prepare's snapshots). A read of an attachment the pass has only loaded stays in it.
static uint64_t g_vtx_split;
// Whether the view texture tid reads the level and a layer attachment k (8: depth) is drawn at, as fb_prepare tests it: a vertex stage reading mip N - 1 or another layer while the pass draws mip N
// is not feedback. A pass that merged the draws of several layers, a 3D target and a view of a view are taken as overlapping
static int vtx_view_hits(int k, int tid) {
    uint64_t aser; int lv, sl; rt_sub(&R.rt, k, &aser, &lv, &sl);
    os_unfair_lock_lock(&g_rmu); void *tv = NULL; tex_fast_rid(tid, &tv); id<MTLTexture> t = (__bridge id<MTLTexture>)tv; os_unfair_lock_unlock(&g_rmu);
    if (!t) return 1;
    NSUInteger tl = 0, ts = 0; id<MTLTexture> base = fb_mtl_root_off(t, &tl, &ts);
    if ((NSUInteger)lv < tl || (NSUInteger)lv >= tl + t.mipmapLevelCount) return 0;
    if (g_rp.sm_pass || g_rp.fsp_pass || base.textureType == MTLTextureType3D) return 1;
    MTLTextureType tt = t.textureType; int cube = tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray;
    NSUInteger tn = (tt == MTLTextureType2DArray || tt == MTLTextureTypeCubeArray || tt == MTLTextureType2DMultisampleArray ? t.arrayLength : 1) * (cube ? 6 : 1);
    const tex_t *rt = k == 8 ? R.rt.depth : R.rt.color[k];
    const view_t *v = k == 8 ? &R.rt.dview : &R.rt.cview[k];
    int has_v = k == 8 ? R.rt.has_dview : R.rt.has_cview[k];
    uint32_t an = rt_view_layers(rt, v, has_v, lv, sl);
    return (NSUInteger)sl < ts + tn && ts < (NSUInteger)sl + an;
}
static void fb_prefrag_depth_stage(__unsafe_unretained NvShader *sh, int st, uint32_t dsw, uint64_t dser, uint64_t dloc, const void **droot) {
    const uint8_t *texs; int ntexs = sh_tex_list(sh, &texs);
    for (int ti = 0; ti < ntexs && g_fb_n < FB_SUB_MAX; ti++) {
        const nvn_rbind *b = &sh->rf.b[texs[ti]];
        if (b->kind != NVN_RB_TEX || b->reg >= NTEX) continue;
        int tid = bound_tex_id(bound_tex(st, b->reg));
        if (tid < 0) continue;
        uint64_t tser = tid_ser(tid);
        if (!tser) continue;
        if (tser != dser && (!dloc || tid_loc(tid) != dloc || !fb_tid_aliases_rt(tid, R.rt.depth, droot))) continue;
        if (!(fb_depth_planes_ex(tid, tser, b) & dsw)) continue;
        if (fb_depth_snap(sh, b, tid, dser, 0)) g_fb_stages |= (uint8_t)(1u << st);
    }
}
static void fb_prefrag_depth(__unsafe_unretained NvProg *pr, uint32_t dsw) {
    if (!R.rt.depth || !dsw || !fb_depth_on()) return;
    if (__builtin_expect(!pr->ad_built, 0)) ad_prog_build(pr);
    uint16_t mask = pr->ad_ltex_slot & 0x1du;
    if (!mask && !g_mtk.on && !(g_geo_mesh.on && g_geo_mesh.lean)) return;
    uint64_t dser = R.rt.depth->serial, dloc = tex_loc_tag(R.rt.depth);
    const void *droot = NULL;
    for (uint16_t m = mask; m; m &= (uint16_t)(m - 1)) {
        int st = __builtin_ctz(m); __unsafe_unretained NvShader *sh = pr->sh[st];
        if (sh) fb_prefrag_depth_stage(sh, st == 0 && sh->stage == 4 ? 4 : st, dsw, dser, dloc, &droot);
    }
    if (g_mtk.on) {
        if (g_mtk.ts) fb_prefrag_depth_stage(g_mtk.ts, 3, dsw, dser, dloc, &droot);
        if (g_mtk.ms) fb_prefrag_depth_stage(g_mtk.ms, 4, dsw, dser, dloc, &droot);
    }
    if (g_geo_mesh.on && g_geo_mesh.lean) fb_prefrag_depth_stage(g_geo_mesh.lean, 2, dsw, dser, dloc, &droot);
}
static int vtx_split_stage(__unsafe_unretained NvShader *sh, int st, uint32_t color, uint32_t ds) {   // sh's texture slots, bound at stage st
    uint64_t dloc = ds && R.rt.depth ? tex_loc_tag(R.rt.depth) : 0;
    const void *droot = NULL;
    uint64_t cloc[8] = {0}; const void *croot[8] = {0};
    int rtn = R.rt.n < 8 ? R.rt.n : 8;
    for (int k = 0; k < rtn; k++) if ((color >> k & 1) && R.rt.color[k]) cloc[k] = tex_loc_tag(R.rt.color[k]);
    int has_snap = (unsigned)st < 5 && (g_fb_stages >> st & 1u) && g_fb_n && g_fb_seq == g_draw_seq;
    for (int i = 0; i < sh->rf.nb; i++) { const nvn_rbind *b = &sh->rf.b[i]; if (b->kind != NVN_RB_TEX || b->reg >= NTEX) continue;
        int tid = bound_tex_id(bound_tex(st, b->reg)); if (tid < 0) continue; uint64_t ser = tid_ser(tid); if (!ser) continue;
        if (has_snap) {
            os_unfair_lock_lock(&g_rmu); void *tv = NULL; tex_fast_rid(tid, &tv); id<MTLTexture> t = (__bridge id<MTLTexture>)tv; os_unfair_lock_unlock(&g_rmu);
            if (t && fb_snapshot_slot(st, t, b->dtt) >= 0) continue;
        }
        uint64_t tloc = tid_loc(tid);
        int hit = ds && R.rt.depth && (R.rt.depth->serial == ser || (dloc && tloc == dloc && fb_tid_aliases_rt(tid, R.rt.depth, &droot))) && vtx_view_hits(8, tid);
        for (int k = 0; k < rtn && !hit; k++) hit = (color >> k & 1) && R.rt.color[k] &&
            (R.rt.color[k]->serial == ser || (cloc[k] && tloc == cloc[k] && fb_tid_aliases_rt(tid, R.rt.color[k], &croot[k]))) && vtx_view_hits(k, tid);
        if (!hit) continue;
        static int once; if (!once++) MLOG("a pre-fragment stage samples an attachment its own pass clears or wrote: the pass ends before the draw (first case pass %llu, shader %s)", (unsigned long long)(g_stat_pass + !g_enc), sh->key);
        PD("M %llu stage %d samples ser=%llu, which the pass %s; split here", (unsigned long long)(g_stat_pass + !g_enc), st, (unsigned long long)ser, g_enc ? "wrote" : "would clear");
        g_vtx_split++; if (!g_enc) rp_begin_ex(1);
        rp_end(); return 1; }
    return 0;
}
static __attribute__((noinline)) void vtx_feedback_split(__unsafe_unretained NvProg *pr) {
    if (!pr) return;
    uint32_t color = 0, ds = 0;
    if (g_enc) { color = (uint32_t)g_rp.att_wrote >> 2; ds = g_rp.att_wrote & FB_DS_BOTH; }
    else {   // the pass this draw opens would clear them as it loads
        if (!R.has_rt) return;
        for (int k = 0; k < R.rt.n && k < 8; k++) if (R.clear_c[k]) color |= 1u << k;
        ds = (R.clear_d ? FB_DS_DEPTH : 0) | (R.clear_s ? FB_DS_STENCIL : 0);
    }
    if (!color && !ds) return;
    if (__builtin_expect(!pr->ad_built, 0)) ad_prog_build(pr);
    for (uint16_t m = pr->ad_ltex_slot & 0x1du; m; m &= (uint16_t)(m - 1)) {
        int st = __builtin_ctz(m); __unsafe_unretained NvShader *sh = pr->sh[st];
        if (sh && vtx_split_stage(sh, st == 0 && sh->stage == 4 ? 4 : st, color, ds)) return;
    }
    // Native task / mesh draws and lean geometry reach draw() with a stand-in raster program: their own stages, bound where ad_draw looks for them
    if (g_mtk.on && ((g_mtk.ts && vtx_split_stage(g_mtk.ts, 3, color, ds)) || (g_mtk.ms && vtx_split_stage(g_mtk.ms, 4, color, ds)))) return;
    if (g_geo_mesh.on && g_geo_mesh.lean) vtx_split_stage(g_geo_mesh.lean, 2, color, ds);
}
// Before each draw of a draw pass (after encode_args and any pass-reopen recovery): the writer kinds of the draw's program, and, in a relaxed pass whose flush is not encoded yet, any active stage's texture reads
static void ad_draw_ex(__unsafe_unretained NvProg *pr, int indirect) {
    if (!pr || !barrier_game()) return;
    ad_sync_ext();
    if (__builtin_expect(!pr->ad_built, 0)) ad_prog_build(pr);
    uint8_t lw = pr->ad_lw, lbl = pr->ad_lbl; uint16_t ltex = pr->ad_ltex;   // lw: writes a storage image 1, a storage buffer 2, global memory 4; lbl: pre-fragment 1 / fragment 2 reads resources the host cannot name here; ltex: stages with NVN_RB_TEX slots
    __unsafe_unretained NvShader *ts = nil, *ms = nil, *lean = nil;
    if (__builtin_expect(g_mtk.on, 0)) {
        ts = g_mtk.ts; ms = g_mtk.ms;
        if (ts) ad_sh_scan(ts, 0, 6, &lw, &lbl, &ltex);
        if (ms) ad_sh_scan(ms, 0, 7, &lw, &lbl, &ltex);
    }
    if (__builtin_expect(g_geo_mesh.on, 0)) {
        lean = g_geo_mesh.lean;
        if (lean) ad_sh_scan(lean, 0, 8, &lw, &lbl, &ltex);
    }
    if (lw) { g_ad_all = 1; if (lw & 1) g_ad_imgw++; if (lw & 2) g_ad_sbufw++; if (lw & 4) g_ad_gmemw++; }   // a storage writer flushes before itself (its writes may land on aliased memory read or written earlier)
    if (g_enc && g_rp.ad_relaxed && !g_rp.ad_flushed && (g_ad_n || g_ad_all)) {
        int flush = 0, why = 0; __unsafe_unretained NvShader *hit = !S.rast_discard ? pr->sh[1] : pr->sh[0];
        if (g_ad_all || (lbl & 1) || (!S.rast_discard && (lbl & 2))) { flush = 1; why = 2; }   // a writer kind without a heap, or reads the host cannot name: nothing finer is known
        else if (ltex) {
            if (!flush && (ltex & (1u << 0)) && pr->sh[0]) { flush = ad_scan_tex(pr->sh[0], pr->sh[0]->stage == 4 ? 4 : 0, &why); if (flush) hit = pr->sh[0]; }
            if (!flush && !S.rast_discard && (ltex & (1u << 1)) && pr->sh[1]) { flush = ad_scan_tex(pr->sh[1], 1, &why); if (flush) hit = pr->sh[1]; }
            if (!flush && (ltex & (1u << 2)) && pr->sh[2]) { flush = ad_scan_tex(pr->sh[2], 2, &why); if (flush) hit = pr->sh[2]; }
            if (!flush && (ltex & (1u << 3)) && pr->sh[3]) { flush = ad_scan_tex(pr->sh[3], 3, &why); if (flush) hit = pr->sh[3]; }
            if (!flush && (ltex & (1u << 4)) && pr->sh[4]) { flush = ad_scan_tex(pr->sh[4], 4, &why); if (flush) hit = pr->sh[4]; }
            if (!flush && (ltex & (1u << 6)) && ts && ts != pr->sh[3]) { flush = ad_scan_tex(ts, 3, &why); if (flush) hit = ts; }
            if (!flush && (ltex & (1u << 7)) && ms && ms != pr->sh[4]) { flush = ad_scan_tex(ms, 4, &why); if (flush) hit = ms; }
            if (!flush && (ltex & (1u << 8)) && lean && lean != pr->sh[2]) { flush = ad_scan_tex(lean, 2, &why); if (flush) hit = lean; }
        }
        if (flush) ad_flush_mid(why, hit); }
    if (g_enc && !g_prim_pend && g_rp.ad_relaxed && (g_rpw_n || g_rpw_all) && (ltex & ~(1u << 1))) {
        int hit = g_rpw_all;
        if (!hit && (ltex & 1u) && pr->sh[0]) hit = rpw_scan(pr->sh[0], pr->sh[0]->stage == 4 ? 4 : 0);
        for (int st = 2; st < 5 && !hit; st++) if ((ltex >> st & 1u) && pr->sh[st]) hit = rpw_scan(pr->sh[st], st);
        if (!hit && (ltex >> 6 & 1u) && ts && ts != pr->sh[3]) hit = rpw_scan(ts, 3);
        if (!hit && (ltex >> 7 & 1u) && ms && ms != pr->sh[4]) hit = rpw_scan(ms, 4);
        if (!hit && (ltex >> 8 & 1u) && lean && lean != pr->sh[2]) hit = rpw_scan(lean, 2);
        if (hit) { g_prim_pend = 1; g_rpw_bar++; PD("A %llu a pre-fragment stage samples an earlier pass's target: barrier before the draw", (unsigned long long)g_stat_pass); }
    }
    if (g_enc && g_prim_pend && (indirect || lw || S.tf_on || (lbl & 1) || (ltex & ~(1u << 1)))) {
        [g_enc barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageVertex | MTLStageObject | MTLStageMesh visibilityOptions:MTL4VisibilityOptionDevice];
        g_prim_pend = 0; g_prim_mid++; rpw_clear();
    }
    if (lw) g_ad_all = 1;   // and its own writes stay in the set past that flush (ad_clear emptied it)
    if (lw || S.tf_on) g_rp_wrote_buf = 1;
}
static void ad_draw(__unsafe_unretained NvProg *pr) { ad_draw_ex(pr, 0); }
static void draw_(const p_draw *dw, const p_draw_idx *di) {
    bcp_stage_frame bcp_f = bcp_stage_push();
    draw_body(dw, di);
    bcp_stage_pop(bcp_f);
    if (__builtin_expect(g_ks_armed, 0)) ks_finish();
}
// The draw itself, once its pass, pipeline and state are set: draw_body, and pm_mark_draw for a probe frame's read marks.
// chain = 0: a multi-draw indirect is not chained past this draw (mdx_chain), so its next draw returns to draw_body.
static void draw_issue(__unsafe_unretained id en, MTLPrimitiveType mp, int prim, const p_draw *dw, const p_draw_idx *di,
                       const trst_ent *tr, const uint8_t *tr_src, uint64_t mdx, uint64_t sib_ig, uint64_t sib_il, int chain) {
    if (!dw && !di) return;
    if (g_mdx_icb) {
        enc_r_exec_icb(en, g_mdx_icb, g_mdx_icb_range_gpu);
        return;
    }
    // A draw with 0 primitives (the game does send count=0) draws no pixels, so skip encoding; Metal requires the count to be non-zero, otherwise the validation layer aborts on the spot (measured on the camp / wilderness / combat pages)
    if ((dw && dw->ind) || (di && di->ind)) {   // DrawArraysIndirect / DrawElementsIndirect: NVN's argument records {count, instances, first, base instance} and {count, instances, first index,
        // base vertex, base instance} have the layouts of MTLDrawPrimitivesIndirectArguments and MTLDrawIndexedPrimitivesIndirectArguments; quads, fans and 8-bit indices use the converted ones (ixc_run)
        const ixc_ent *e = ixc_wanted(dw, di) ? ixc_find(dw, di) : NULL; void *ab; uint64_t ao, ag = 0, ig = 0, il = 0;
        uint64_t ind = dw ? dw->ind : di->ind;
        if (ixc_wanted(dw, di)) { if (e && e->args) enc_r_draw_indexed_indirect(en, mp, MTLIndexTypeUInt32, e->ixb, e->ixlen, e->args); else RED_ONCE(88, "indirect draw skipped: the arguments for primitive %d were not converted (argument address %#llx is in no memory pool, or the conversion pipeline was not created)", prim, (unsigned long long)ind); }
        else if (!mdx && !mtl_gpu_addr(ind, dw ? 16 : 20, &ab, &ao, &ag)) RED_ONCE(88, "indirect draw skipped: argument address %#llx is in no memory pool", (unsigned long long)ind);
        else if (dw) { enc_r_draw_indirect(en, mp, mdx ? mdx : ag); if (mdx && chain) mdx_chain(dw->mdi_cnt, dw->mdi_i, mp, MTLIndexTypeUInt32, 0, 0); }
        else if (mdx && sib_ig) { MTLIndexType ty = di->itype == 1 ? MTLIndexTypeUInt16 : MTLIndexTypeUInt32;
            enc_r_draw_indexed_indirect(en, mp, ty, sib_ig, sib_il, mdx); if (chain && di->mdi_cnt) mdx_chain(di->mdi_cnt, di->mdi_i, mp, ty, sib_ig, sib_il); }
        else if (!ib_gpu_addr_why(di->ibuf, MTL_LEN_UNKNOWN, &ig, &il, "indirect index buffer")) { void nvn_vpool_note(uint64_t, char *, size_t); char nb[256] = ""; nvn_vpool_note(di->ibuf, nb, sizeof nb);
            RED_ONCE(22, "indirect indexed draw skipped: index buffer %#llx is in no memory pool (pass %llu)%s", (unsigned long long)di->ibuf, (unsigned long long)g_stat_pass, nb); }
        else { MTLIndexType ty = di->itype == 1 ? MTLIndexTypeUInt16 : MTLIndexTypeUInt32;
            enc_r_draw_indexed_indirect(en, mp, ty, ig, il, mdx ? mdx : ag); if (mdx && chain && di->mdi_cnt) mdx_chain(di->mdi_cnt, di->mdi_i, mp, ty, ig, il); }
    } else if (prim == 8) {
        if (di && trst_prepared(tr)) {
            enc_r_draw_indexed_indirect(en, mp, MTLIndexTypeUInt32, tr->gpu, trst_capacity(prim, di->count) * 4, tr->args);
            return;
        }
        uint64_t gpu = 0;
        uint32_t count = quad_strip_cpu(dw, di, &gpu);
        int instances = dw ? dw->instances : di->instances;
        if (count) enc_r_draw_indexed(en, mp, count, MTLIndexTypeUInt32, gpu, (NSUInteger)count * 4,
                                     instances > 0 ? instances : 1, dw ? dw->first : di->base_vertex, dw ? dw->base_instance : di->base_instance);
    } else if (dw && prim == 7) {   // Quads: shared indices 0,1,2,0,2,3
        quad_ib_make();
        if (dw->count >= 4) enc_r_draw_indexed(en, mp, (dw->count / 4) * 6, MTLIndexTypeUInt32, g_quad_gpu, g_quad_ib.length, dw->instances > 0 ? dw->instances : 1, dw->first, dw->base_instance);
    } else if (dw && prim == 6) {   // triangle fans (13 Sentinels): shared indices (0, i, i+1), first as the base vertex
        fan_ib_make();
        if (dw->count >= 3) enc_r_draw_indexed(en, mp, (dw->count - 2) * 3, MTLIndexTypeUInt32, g_fan_gpu, g_fan_ib.length, dw->instances > 0 ? dw->instances : 1, dw->first, dw->base_instance);
    } else if (dw) {
        if (dw->count && (dw->instances > 1 || dw->base_instance)) enc_r_draw_instanced(en, mp, dw->first, dw->count, dw->instances > 0 ? dw->instances : 1, dw->base_instance);
        else if (dw->count) enc_r_draw(en, mp, dw->first, dw->count);
    } else if (di) {
        if (prim == 6 || prim == 7) {
                                        // indexed triangle fans / quads (13 Sentinels): at replay the indices are read from guest memory and expanded into a 32-bit triangle list in this frame's arena (as for 8-bit indices)
            int isz = di->itype == 0 ? 1 : di->itype == 1 ? 2 : 4;
            uint32_t nt = prim == 7 ? (uint32_t)(di->count / 4) * 2 : di->count >= 3 ? (uint32_t)di->count - 2 : 0;
            if (!nt) return;
            void *mb; uint64_t mo; const uint8_t *src;
            if (!mtl_addr(di->ibuf, (uint64_t)di->count * isz, &mb, &mo) || !(src = [(__bridge id<MTLBuffer>)mb contents])) { RED_ONCE(22, "index buffer is in no memory pool"); return; }
            if (pend_hits(di->ibuf, (uint64_t)di->count * isz)) RED_ONCE(73, "triangle fan / quad index buffer has GPU-side writes in this submission: expanded from the current content");
            src += mo;
            __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(((size_t)nt * 12 + 15) & ~(size_t)15, &ab); (void)ab;
            uint32_t *d = (uint32_t *)(void *)at.cpu;
            // With primitive restart on, the restart index (compared before the base vertex is added) ends a fan or quad and the next one starts after it: they were joined across it,
            // and the extra triangles cleared parts of Luigi's Mansion 3's cached shadow depth (straight light edges on the garage floor, PR #110). At most nt triangles come out
            uint32_t count = nvn_expand_primitive(d, src, (uint32_t)di->count, (unsigned)isz, (unsigned)prim, S.restart.on, S.restart.index);
            if (count) enc_r_draw_indexed(en, mp, count, MTLIndexTypeUInt32, at.gpu, (NSUInteger)count * 4, di->instances ? di->instances : 1, di->base_vertex, di->base_instance);
            return;
        }
        if (trst_active_for(di, S.restart)) {
            if (trst_prepared(tr)) {
                enc_r_draw_indexed_indirect(en, mp, MTLIndexTypeUInt32, tr->gpu, trst_capacity(prim, di->count) * 4, tr->args);
                return;
            }
            const uint8_t *src = tr_src ? tr_src : index_cpu_view_(di, 1);
            if (src) {
                int isz = 1 << di->itype;
                if (tri_restart_present(di, src, isz, S.restart.index)) {
                    __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(((size_t)di->count * 4 + 15) & ~(size_t)15, &ab); (void)ab;
                    uint32_t count = nvn_expand_primitive((uint32_t *)(void *)at.cpu, src, (uint32_t)di->count, (unsigned)isz, 4, 1, S.restart.index);
                    if (count) enc_r_draw_indexed(en, mp, count, MTLIndexTypeUInt32, at.gpu, (NSUInteger)count * 4, di->instances ? di->instances : 1, di->base_vertex, di->base_instance);
                    return;
                }
            } else {
                RED_ONCE(189, "triangle-list primitive restart: GPU compaction unavailable for %#llx (%d indices); drawing indices as-is", (unsigned long long)di->ibuf, di->count);
            }
        }
        if (di->itype == 0) {
                                // 8-bit indices: Metal only has 16 / 32-bit. At replay they are read from guest memory and widened to 16-bit in this frame's arena (SMBW's full-screen passes and the final copy into the window all use 8-bit indices; without this the whole screen is black)
            if (!di->count) return;
            if (prim == 3 || prim == 5 || prim == 11 || prim == 13) { static int once; if (!once++) MLOG("8-bit indices in a strip (primitive %d, first case pass %llu): a primitive restart index 0xff stays 0x00ff when widened, which Metal does not restart on", prim, g_stat_pass); }
            const wide_ent *w = wide_wanted(di) ? wide_find(di) : NULL;
            if (w && w->gpu) {   // written earlier in this submission: widened on the GPU before this pass (wide_run)
                enc_r_draw_indexed(en, mp, di->count, MTLIndexTypeUInt16, w->gpu, (NSUInteger)di->count * 2, di->instances ? di->instances : 1, di->base_vertex, di->base_instance);
                return;
            }
            void *mb; uint64_t mo; const uint8_t *src;
            if (!mtl_addr(di->ibuf, di->count, &mb, &mo) || !(src = [(__bridge id<MTLBuffer>)mb contents])) { RED_ONCE(22, "index buffer is in no memory pool"); return; }
            if (pend_hits(di->ibuf, di->count)) RED_ONCE(48, "8-bit index buffer has GPU-side writes in this submission and the GPU expansion failed: expanded from the current content");
            __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(((size_t)di->count * 2 + 15) & ~(size_t)15, &ab); (void)ab;
            uint16_t *d = (uint16_t *)(void *)at.cpu; src += mo;
            for (int32_t i = 0; i < di->count; i++) d[i] = src[i];
            enc_r_draw_indexed(en, mp, di->count, MTLIndexTypeUInt16, at.gpu, (NSUInteger)di->count * 2, di->instances ? di->instances : 1, di->base_vertex, di->base_instance);
            return;
        }
        uint64_t gpu, rem = 0;
        if (!ib_gpu_addr(di->ibuf, (uint64_t)di->count * (di->itype == 1 ? 2 : 4), &gpu, &rem)) { RED_ONCE(22, "index buffer is in no memory pool"); return; }
        if (di->count) enc_r_draw_indexed(en, mp, di->count, di->itype == 1 ? MTLIndexTypeUInt16 : MTLIndexTypeUInt32, gpu, rem,
                di->instances ? di->instances : 1, di->base_vertex, di->base_instance);
    }
}
// Read marks in a probe frame without changing its picture (DM_NVN_POOL_MARK_SPLIT, default 1; docs/reference/shaders.md, "Read marks changed the picture of probe frames").
// On Apple GPUs a fragment function with a device/texture store and no [[early_fragment_tests]] writes and tests depth as interpolated position.z instead of rasterizer depth (~1% of pixels
// off by 1+ ULP, breaking EQUAL passes). A probe frame's draw whose marks would hit that path (pm_depth_late) draws with the unmarked steady pipeline, then issues a non-writing marking
// draw of the same geometry (dm_pool_mark compiled in, zero colour write mask, no blend/a2c/atest/logic, no depth/stencil test or write, no occlusion counting) without mutating S.
// Marking pipelines record their R rows (demand_record / pso_record / pso_user_record) so prewarm covers them and arch_sweep keeps their archive files; cold or unresident bases build
// off the submit thread on pp_bg_queue while skipping that probe frame's marking draw (#4145).
static unsigned long long g_pm_split_draws, g_pm_split_skipped, g_pm_split_deferred;
static id<MTLDepthStencilState> pm_nop_dss(void) {
    static id<MTLDepthStencilState> s; static id<MTLDevice> dev;
    if (!s || dev != g_dev) { dev = g_dev; s = [g_dev newDepthStencilStateWithDescriptor:[MTLDepthStencilDescriptor new]]; }
    return s;
}
static id<MTLRenderPipelineState> pm_mark_pso(NvProg *pr, int use_pull, uint32_t vbuf_bias, int *deferred) {
    if (deferred) *deferred = 0;
    __unsafe_unretained NvShader *vs = pr->sh[0], *fs = pr->sh[1];
    if (!vs || !fs) return nil;
    pso_key k; pso_key_fill(&k, vs, fs, g_pass.cfmt, g_pass.dfmt, g_pass.sfmt, g_pass.samples, 0);
    pso_key_vbuf_bias(&k, vbuf_bias);
    k.chmask = 0; k.blend_en = 0; memset(k.blend, 0, sizeof k.blend);
    k.a2c = 0; k.atest = 0; k.logic = 0; k.early_read_only = 0; k.pool_mark_off = 0;
    pso_key_norm(&k, 0);
    if (use_pull && !pull_conversion(vs, &k)) {   // a hybrid_get stand-in already ran with dm_pool_mark_off = false
        if (deferred) *deferred = 1;
        return nil;
    }
    nvn_hmap *cache = use_pull ? &g_pso_hy : &g_pso;
    nvn_hmap *evict = use_pull ? &g_pso_hy_evict : &g_pso_evict;
    nvn_hmap *warm = use_pull ? &g_pso_hy_warm : &g_pso_warm;
    nvn_hmap *fail = use_pull ? &g_pso_pull_fail : &g_pso_fail;
    __unsafe_unretained id<MTLRenderPipelineState> c = (__bridge id<MTLRenderPipelineState>)pso_gen_get(cache, evict, warm, &k);
    if (c) return c;
    if (hm_get_id(fail, &k)) return nil;
    uint64_t bt = bp_now();
    id<MTLRenderPipelineState> ps = nil;
    int archived = 0;
    int st = pso_pend_try_a(&k, &ps, &archived);
    if (st == 1) {
        demand_record(&k, vs, fs);
        if (deferred) *deferred = 1;
        g_bp_pso_ns += bp_now() - bt;
        return nil;
    }
    if (st == 2) {
        if (ps) {
            g_pp_taken++;
            pso_gen_put(cache, evict, warm, &k, ps, archived);
            if (use_pull) g_hy_made++;
            pso_skey sk; char shex[sizeof sk * 2 + 1]; pso_skey_from(&k, vs, fs, 0, NULL, &sk); pso_skey_hex(&sk, shex);
            pso_record("R\t%s\n", shex); pso_user_record("R\t%s\n", shex);
        } else {
            hm_put_id(fail, &k, NSNull.null);
        }
        g_bp_pso_n++; g_bp_pso_ns += bp_now() - bt;
        return ps ? hm_get_id(cache, &k) : nil;
    }
    MTLRenderPipelineDescriptor *d = use_pull ? pso_desc_pull(&k, vs, fs) : pso_desc(&k, vs, fs, nil, 0);
    if (!d) {
        hm_put_id(fail, &k, NSNull.null);
        g_bp_pso_n++; g_bp_pso_ns += bp_now() - bt;
        return nil;
    }
    uint64_t off = pso_off(&k, fs, 0);
    // Specialize immediately only when the Metal 4 base is already resident in g_pbase (shared base or after g_pp slot reclamation),
    // avoiding archive lookups, archive misses, and compilation on the submit thread.
    pso4_init();
    if (g_comp4 && ![d.label isEqualToString:PSO_FACE] && !([d.label isEqualToString:PSO_WHOLE] && pso_desc_has_src1_mrt(d)) && pso_desc_formats_valid(d, NULL, NULL)) {
        pbase_key bk; pbase_key_of(d, off, &bk);
        os_unfair_lock_lock(&g_pbase_lock);
        int have_base = pso_gen_peek(&g_pbase, &g_pbase_warm, &bk) != NULL;
        os_unfair_lock_unlock(&g_pbase_lock);
        if (have_base) {
            NSError *e = nil;
            ps = pso_build_ex_sb(d, off, sb_pair_of(&k, vs, fs), &e, 0, &archived);
            if (ps) {
                pso_gen_put(cache, evict, warm, &k, ps, archived);
                if (use_pull) g_hy_made++;
                pso_skey sk; char shex[sizeof sk * 2 + 1]; pso_skey_from(&k, vs, fs, 0, NULL, &sk); pso_skey_hex(&sk, shex);
                pso_record("R\t%s\n", shex); pso_user_record("R\t%s\n", shex);
                g_bp_pso_n++; g_bp_pso_ns += bp_now() - bt;
                return hm_get_id(cache, &k);
            }
        }
    }
    demand_record(&k, vs, fs);
    (void)pso_pend_demand_d(&k, d, fs);
    if (deferred) *deferred = 1;
    g_pm_split_deferred++;
    g_bp_pso_ns += bp_now() - bt;
    return nil;
}
static void pm_mark_draw(__unsafe_unretained id en, NvProg *pr, int use_pull, uint32_t vbuf_bias, MTLPrimitiveType mp, int prim, const p_draw *dw,
                         const p_draw_idx *di, const trst_ent *tr, const uint8_t *tr_src, uint64_t mdx, uint64_t sib_ig, uint64_t sib_il, __unsafe_unretained id<MTLRenderPipelineState> ps) {
    int deferred = 0;
    __unsafe_unretained id<MTLRenderPipelineState> mps = pm_mark_pso(pr, use_pull, vbuf_bias, &deferred);
    if (!mps) {
        if (!deferred && !g_pm_split_skipped++)
            MLOG("pool read marks: no marking pipeline for vertex %s fragment %s: this draw's reads are not marked in this probe frame",
                 pr->sh[0] ? pr->sh[0]->key : "-", pr->sh[1] ? pr->sh[1]->key : "-");
        return;
    }
    int vis = g_rp.vis;
    if (vis) enc_r_visibility(en, MTLVisibilityResultModeDisabled, 0);
    enc_r_pso(en, mps); enc_r_dss(en, pm_nop_dss());
    draw_issue(en, mp, prim, dw, di, tr, tr_src, mdx, sib_ig, sib_il, 0);
    enc_r_pso(en, ps); g_enc_pso = ps;
    if (g_enc_dss) enc_r_dss(en, g_enc_dss);
    if (vis) enc_r_visibility(en, MTLVisibilityResultModeCounting, (NSUInteger)(vis - 1) * 8);
    if (!g_pm_split_draws++) MLOG("pool read marks: probe frames split late-depth draws so steady depth is preserved (DM_NVN_POOL_MARK_SPLIT)");
}
static int pm_split_mode(void) { static int m = -1; if (m < 0) m = sw_mode("DM_NVN_POOL_MARK_SPLIT", 1); return m; }
// True when compiling dm_pool_mark into pr's fragment shader would move depth testing or depth writing onto Apple Silicon's late interpolated-position.z path.
// Covers both depth-writing draws and read-only depth-testing draws whose selected entry lacks [[early_fragment_tests]].
static int pm_depth_late(NvProg *pr, int early_read_only) {
    __unsafe_unretained NvShader *fs = pr->sh[1];
    if (!fs || !fs->rf.tex_pool || fs->rf.writes_depth || !g_pass.hd || !R.rt.depth || !S.ds.dt) return 0;
    if (!S.ds.dw && S.ds.df == NVN_DEPTH_FUNC_ALWAYS) return 0;
    if (fs->rf.early_z) return 0;
    if (fs->early_fn && (!fs->early_read_only || early_read_only) && !S.ms.a2c &&
        !atest_key(fs, g_pass.cfmt, NULL) && !lop_on()) {
        uint32_t cls = 0;
        int dual = 0;
        if (fs->rf.color_known && (fs->rf.color_mask & 2) && g_pass.cfmt[0] && (S.color.blend_en & 1) && !pf_int_kind((MTLPixelFormat)g_pass.cfmt[0])) {
            blend_st b = adv_blend(S.blend[0]);
            dual = blend_is_src1(b.src_rgb) || blend_is_src1(b.dst_rgb) || blend_is_src1(b.src_a) || blend_is_src1(b.dst_a);
        }
        if (!dual && !pso_cls_cfmt(g_pass.cfmt, fs, &cls)) return 0;
    }
    return 1;
}
// Plain draw path only, and only when issuing the geometry a second time repeats nothing except read marks (no storage/image writes, no transform feedback).
static int pm_split_ok(NvProg *pr) {
    return sw_on(pm_split_mode()) && !g_mtk.on && !g_geo_mesh.on && !g_pvm.on && !g_wl.on && !g_rp.fsp_pass && !g_geo_program && !g_rp.sm_pass && !g_pso_lmap && !(g_fb_tseq == g_draw_seq && g_fb_tfn) &&
        !S.rast_discard && !S.tf_on && !prog_swrites(pr);
}
static inline const trst_ent *trst_prepare(const p_draw_idx *di, const uint8_t **src_out) {
    if (src_out) *src_out = NULL;
    if (!trst_active_for(di, S.restart) || g_geo_program || g_geo_mesh.on || g_pvm.on || g_wl.on) return NULL;
    const trst_ent *e = trst_find(di, trst_restart(S.restart));
    if (e) return e;
    const uint8_t *src = index_cpu_view_(di, 1);
    if (src) { if (src_out) *src_out = src; return NULL; }
    return trst_run(di);
}
// True when this draw uses dual-source blending on target 0 alongside extra color attachments (1..7) and will build through a pipeline path subject to Metal's validateWithDevice:5101
// MRT+dual-source rejection (MTLDevice, PSO_WHOLE / reads_prim_id, or mesh pipelines). Those draws split into a color-0-only render pass (keeping depth/stencil; Maxwell leaves attachments 1..7 untouched).
static int draw_needs_dual_c0(NvProg *pr) {
    if (!R.has_rt || !R.rt.color[0] || !(S.color.blend_en & 1) || lop_on() || S.rast_discard || g_geo_omit_colors) return 0;
    if (!blend_reads_src1(adv_blend(S.blend[0]))) return 0;
    __unsafe_unretained NvShader *fs = pr ? pr->sh[1] : nil;
    if (!fs) return 0;
    if (fs->rf.color_known && (!(fs->rf.color_mask & 1) || !(fs->rf.color_mask & 2) || !fs->u_dual)) return 0;
    int has_hi = 0;
    for (int i = 1; i < R.rt.n && i < 8; i++) if (R.rt.color[i]) { has_hi = 1; break; }
    if (!has_hi && g_enc) for (int i = 1; i < 8; i++) if (g_pass.cfmt[i]) { has_hi = 1; break; }
    if (!has_hi) return 0;
    pso4_init();
    if (g_comp4 && !g_mtk.on && !g_geo_mesh.on && !g_pvm.on && !fs->rf.reads_prim_id) return 0;
    MTLPixelFormat f0 = g_enc ? (MTLPixelFormat)g_pass.cfmt[0] : rt_view_fmt_predict(R.rt.color[0], tex_mtl_replay(R.rt.color[0]), &R.rt.cview[0], R.rt.has_cview[0]);
    return f0 != MTLPixelFormatInvalid && !pf_int_kind(f0);
}
static void draw_body(const p_draw *dw, const p_draw_idx *di) {
    if (!dw && !di) return;
    g_draw_binst = (uint32_t)(dw ? dw->base_instance : di->base_instance);   // c0 + 0x644 of the stages that read the driver segment (encode_args)
    if (__builtin_expect(passdump(), 0)) draw_entry_passdump_cold(dw, di);
    // An empty direct draw invokes no shader and changes no resources; indirect counts belong to the GPU.
    // Skipping before pass setup and buffer resolution also prevents a 0-byte index lookup from hitting big_lookup's len <= 1 unknown-length promotion.
    if (!g_geo_program && ((dw && !dw->ind && !dw->mdi_cnt && dw->count <= 0) || (di && !di->ind && !di->mdi_cnt && di->count <= 0))) {
        PD("Z %llu draw skipped (before the pass begins): empty direct draw (count=%d)", g_stat_pass + !g_enc, dw ? dw->count : di->count);
        return;
    }
    // An indirect draw's arguments (and an indexed one's first indices) at encode and as the GPU left them (read once the submission completed, after any GPU culling earlier in it
    // wrote them): in pass-dumped frames, and for the first n indirect draws with DM_NVN_INDLOG=n
    static long indlog = -1; if (__builtin_expect(indlog < 0, 0)) { const char *v = getenv("DM_NVN_INDLOG"); indlog = v ? atol(v) : 0; }
    uint64_t ia = dw ? dw->ind : di->ind;
    if (__builtin_expect(ia && (passdump() || indlog > 0), 0)) { if (indlog > 0) indlog--; draw_indlog_cold(ia, di); }
    p_draw arr_direct;
    p_draw_idx ind_direct;
    if (__builtin_expect(!g_geo_program && (dw ? dw->prim : di->prim) == 8, 0)) {
        // Resolve indirect arguments before sizing the strip. The index data
        // itself can stay GPU-side, including custom restart and odd runs.
        if (di && (unsigned)di->itype > 2) { RED_ONCE(205, "invalid quad strip index type %d", di->itype); return; }
        if (ia) {
            uint64_t cnt = dw ? dw->mdi_cnt : di->mdi_cnt;
            uint64_t arg_bytes = dw ? 16 : 20;
            if (cnt) sub_haz_span(cnt, 4, SUB_HAZ_BUF_READ | SUB_HAZ_SPARSE);
            sub_haz_span(ia, arg_bytes, SUB_HAZ_BUF_READ | SUB_HAZ_SPARSE);
            if (cnt && !mdi_live(cnt, dw ? dw->mdi_i : di->mdi_i)) return;
            int drained = 0;
            if (dw) { arr_direct = *dw; dw = &arr_direct; }
            else { ind_direct = *di; di = &ind_direct; }
            if (geo_indirect_args(dw ? &arr_direct : NULL, di ? &ind_direct : NULL, &drained, "quad strip") <= 0) return;
            g_draw_binst = (uint32_t)(dw ? dw->base_instance : di->base_instance);
        }
        int count = dw ? dw->count : di->count;
        if (count < 4) return;
        if (trst_capacity(8, count) > UINT32_MAX / 4u) { RED_ONCE(206, "quad strip too large (%d vertices)", count); return; }
    }
    if (__builtin_expect(!g_geo_program && di && di->ind && big_ind_should_resolve(di->ibuf), 0)) {
        int r = big_ind_resolve(di, &ind_direct);
        if (r == 0) return;
        if (r > 0) { di = &ind_direct; g_draw_binst = (uint32_t)di->base_instance; }
    }
    __unsafe_unretained NvProg *bound_pr = nil;
    if (!g_geo_program && S.prog) {
        bound_pr = PROG_GET(S.prog);
        if (!g_wl.on && wl_wanted(bound_pr, dw, di)) { if (g_mdx_icb) { g_mdx_icb_reject = 1; return; } if (wl_draw(bound_pr, dw, di)) return; }   // lines wider than a pixel (nvn_wline.inc)
        if (!g_pvm.on && !g_wl.on && pv_mesh_wanted(bound_pr, dw, di)) { if (g_mdx_icb) { g_mdx_icb_reject = 1; return; } if (pv_mesh_draw(bound_pr, dw, di)) return; }   // pre-Apple10 LDTRAM per-vertex mesh fallback (nvn_pv_mesh.inc)
        if (bound_pr && (dw ? dw->prim : di->prim) == 14 && bound_pr->sh[3] && bound_pr->sh[4]) {   // patches, with or without a geometry shader after the domain: nvn_tess.inc
            if (g_mdx_icb) { g_mdx_icb_reject = 1; return; }
            if ((dw && dw->mdi_cnt && !mdi_live(dw->mdi_cnt, dw->mdi_i)) || (di && di->mdi_cnt && !mdi_live(di->mdi_cnt, di->mdi_i))) return;
            if (__builtin_expect(big_or_vspan_pending(), 0)) big_prepare_draw(bound_pr, di);
            ua_prepare_prog(bound_pr, 0x1f);
            image_prepare(bound_pr, 0x1f);
            tess_draw(bound_pr, dw, di); return;
        }
        if (bound_pr && bound_pr->sh[2] && bound_pr->sh[2]->geo_vertices) {
            if (g_mdx_icb) { g_mdx_icb_reject = 1; return; }
            if ((dw && dw->mdi_cnt && !mdi_live(dw->mdi_cnt, dw->mdi_i)) || (di && di->mdi_cnt && !mdi_live(di->mdi_cnt, di->mdi_i))) return;
            if (__builtin_expect(big_or_vspan_pending(), 0)) big_prepare_draw(bound_pr, di);
            ua_prepare_prog(bound_pr, 0x1f);
            image_prepare(bound_pr, (1u << 0) | (1u << 2));
            geo_draw(bound_pr, dw, di, 0); return;
        }
    }
    if (!g_geo_mesh.on) geo_mesh_flush_draw();   // another draw (a geometry draw decides in geo_mesh_draw): a waiting run of mesh draws goes first
    if (g_enc && g_rp.geo_nocolor != g_geo_omit_colors) rp_end();
    if (g_enc && g_rp.fsp_pass) rp_end();   // a face-split pass holds its one draw (fsp_plan)
    if (g_enc && !g_geo_program && !g_geo_mesh.on) pass_split_try();
    int mdx_on = !g_mdx_icb && !g_pvm.on && ((dw && dw->mdi_cnt) || (di && (di->mdi_cnt || (di->ind && di->itype >= 1 && ib_is_sparse(di->ibuf))))) ? mdx_wanted(dw, di) : 0;   // an indirect-count multi-draw or sparse-index indirect draw masked/compacted on the GPU (mdx_run)
    if (!g_mdx_icb && !g_pvm.on && !mdx_on && ((di && di->mdi_cnt && !mdi_live(di->mdi_cnt, di->mdi_i)) || (dw && dw->mdi_cnt && !mdi_live(dw->mdi_cnt, dw->mdi_i)))) return;   // past the multi-draw's count
    if (mdx_on && mdx_next(dw, di)) return;   // the next draw of a masked multi-draw: only the draw is encoded
    g_mdxc.next = NULL; g_pvm_mdxc.next = NULL;
    if (!S.prog) { RED_ONCE(18, "no program bound before the draw"); PD("Z %llu draw skipped: no program bound", g_stat_pass + !g_enc); return; }
    __unsafe_unretained NvProg *pr = g_geo_program ? g_geo_program : (bound_pr ?: PROG_GET(S.prog));
    if (!g_enc) g_nua_pend = 0;   // discard any pending image write from an earlier draw that exited before opening a pass
    ua_prepare_prog(pr, 0x1f);
    if (__builtin_expect(pr && pr->c_img != 1, 0)) image_prepare(pr, 0x1f);
    if (__builtin_expect(pr && (pr->gs_miss[0] || pr->sh[2]), 0)) draw_gs_check(pr);   // a geometry stage left with no function (see prog_fold_gs)
    if (g_mdx_icb && (S.tf_on || S.rast_discard)) { g_mdx_icb_reject = 1; return; }
    if (!g_geo_program && S.rast_discard && S.tf_on) { if (tf_draw(pr, dw, di)) bcp_stage_commit(); return; }
    // Feedback captures rasterized draws too (Donkey Kong Country: Tropical Freeze's fur).
    if (!g_geo_program && S.tf_on && pr && pr->sh[0] && pr->sh[0]->tf_fn && tf_draw(pr, dw, di)) bcp_stage_commit_keep();
    // Rasterizer discard suppresses fragments, not vertex execution or its storage and image writes (the build gives such a vertex shader main0_discard).
    // Xenoblade Chronicles 3 uses vertex-only work before its skinned-model draws; Metroid Prime Remastered fills its fog volume with image stores from points.
    if (S.rast_discard && (!pr->sh[0] || !pr->sh[0]->discard_fn)) { PD("Z %llu draw skipped: rasterizer discard with no vertex storage or image writes vs=%s", g_stat_pass + !g_enc, pr->sh[0] ? pr->sh[0]->key : "-"); return; }
    // A plain raster draw whose program has no vertex shader can never obtain a Metal pipeline;
    // return before lc_take / rp_begin_ex so it neither lands unrelated waiting clears nor opens an empty load-only render pass.
    if (!g_mtk.on && !g_geo_mesh.on && !g_pvm.on && !g_wl.on && !S.rast_discard && (!pr || !pr->sh[0])) {
        PD("Z %llu draw skipped (before the pass begins): no vertex shader (fragment %s)", g_stat_pass + !g_enc, pr && pr->sh[1] ? pr->sh[1]->key : "-");
        return;
    }
    if (g_nubd && (g_enc || ubd_lazy()) && ubd_conflict(pr, dw, di)) { g_ubd_conflicts++; rp_end(); ubd_land(); }   // land the deferred inline updates before this draw (see ubd_conflict)
    if (__builtin_expect(g_nrtmd != 0, 0) && rtmd_conflict_prog(pr, dw, di)) rt_mirror_drain();
    if (__builtin_expect(g_vsdump_on != 0, 0)) vertex_dump(pr->sh[0], dw, di);
    if (__builtin_expect(g_nlc != 0, 0)) {
        uint64_t l0 = g_lc_landed;
        if (!g_enc) lc_take(pr);   // waiting clears: this pass's load actions, or landed before it when conflicting (see lc_take)
        else lc_resolve_prog(pr);   // open pass: land only waiting clears this draw can observe (ending this pass first if any)
        if (g_lc_landed != l0) {
            ua_prepare_prog(pr, 0x1f);
            if (__builtin_expect(pr && pr->c_img != 1, 0)) image_prepare(pr, 0x1f);
        }
    }
    if (!g_pvm.on && ixc_wanted(dw, di) && !ixc_find(dw, di)) ixc_run(dw, di);   // indirect quads / fans / 8-bit indices: converted on the GPU before the render pass, at their own place in the replay (see ixc_run)
    uint64_t mdx = 0, sib_ig = 0, sib_il = 0;   // the masked copy of the record (mdx_run); a draw it could not copy waits for the count instead
    if (g_mdx_icb) {
        // Already prepared in the per-submission ICB by draw_multi / mdx_run_core.
    } else if (mdx_on) { uint64_t ind = dw ? dw->ind : di->ind, cnt = dw ? dw->mdi_cnt : di->mdi_cnt; int i = dw ? dw->mdi_i : di->mdi_i;
        uint32_t bw = dw ? 4u : (cnt ? 5u : (5u | 8u)); uint64_t kcnt = cnt ? cnt : ind;
        int sp = di && di->itype >= 1 && ib_is_sparse(di->ibuf);
        uint64_t kb = sp ? di->ibuf : 0; uint8_t kt = sp ? (uint8_t)di->itype : 0;
        if (g_mdx_range_out) { mdx = g_mdx_range_out; sib_ig = g_mdx_range_ib_gpu; sib_il = g_mdx_range_ib_len; }
        else if (!mdx_find_sib(ind, kcnt, bw, i, kb, kt, &mdx, &sib_ig, &sib_il)) {
            mdx = mdx_run(dw, di);
            if (mdx) mdx_find_sib(ind, kcnt, bw, i, kb, kt, &mdx, &sib_ig, &sib_il);
        }
        if (!mdx && cnt && !mdi_live(cnt, i)) return; }
    else if (!g_enc && g_exec_next) mdx_prescan();   // the pass this draw opens: its multi-draws copied first (see mdx_prescan)
    if (di && !g_wl.on && !g_pvm.on && wide_wanted(di) && !wide_find(di)) wide_run(di);   // 8-bit indices written earlier in this submission: widened on the GPU before the render pass (see wide_run)
    // Draws that cannot draw anything (both faces culled, empty scissor) return before the render pass is opened: otherwise the render pass is already open and on TBDR the whole attachment is loaded and stored for nothing
    // (Mac character select page: 3 render passes are opened only because of such draws, all loaded, zero draws)
    // DM_NVN_SKIP_FS / DM_NVN_UB (skip_fs_draw)
    if (skip_fs_draw(pr)) return;
    if (S.poly.cull == NVN_FACE_FRONT_AND_BACK && !S.rast_discard && !g_wl.on) { PD("Z %llu draw skipped (before the pass begins): both faces culled", g_stat_pass + !g_enc); return; }
    if (__builtin_expect(S.dbnd.on, 0) && !S.rast_discard && rt_has_depth() && dbnd_on()) {
        float b_[2];
        if (dbnd_resolve(1, S.dbnd.lo, S.dbnd.hi, b_) == DBND_EMPTY && dbnd_hw()) {
            g_dbnd_empty++; static int once; if (!once++) MLOG("depth bounds %g..%g: no stored depth passes, so draws with such bounds are skipped", S.dbnd.lo, S.dbnd.hi);
            PD("Z %llu draw skipped (before the pass begins): depth bounds %g..%g pass nothing", g_stat_pass + !g_enc, S.dbnd.lo, S.dbnd.hi); return;
        }
    }
    g_samples_fb_left = 1;
    int rt_sampled = g_rp.rt_merged && draw_samples_rt(pr); g_samples_fb_left = 0;
    if (!rt_sampled) rt_sub_check(pr);
    if (rt_sampled) { static int once; if (!once++) MLOG("same-target continuation: a draw in the continued pass samples an attachment; split here (first case pass %llu)", g_stat_pass);
        PD("M %llu a draw in the continued pass samples an attachment (%s); split here", g_stat_pass, g_dsr_why ?: "?"); { static int nw; if (nw++ < 6) MLOG("continued pass split: %s (pass %llu)", g_dsr_why ?: "?", g_stat_pass); } rp_end(); }
    if (pr && __builtin_expect(!pr->ad_built, 0)) ad_prog_build(pr);
    if (g_enc && g_vis_counting && g_vis_need && g_vis_n >= VIS_SLOTS) rp_end();   // this draw's query needs a slot and the buffer is bound for the whole pass: the next pass begins with a new one (rp_begin_ex)
    if (g_enc && g_rp_aw) {
        NSUInteger dw_ = 0, dh_ = 0;
        rpa_draw_far(g_pass.tw, g_pass.th, R.has_sc, &R.sc, S.has_vp, S.vp[0], S.poly.mode == NVN_POLYGON_MODE_FILL && !g_wl.on && rpa_tri_prim(dw ? dw->prim : di->prim), &dw_, &dh_);
        if (dw_ > g_rp_aw || dh_ > g_rp_ah) rp_end();   // leaves the pass's render area
    }
    if (R.has_rt && __builtin_expect(g_enc ? g_pass.dup_omit != 0 : rt_dup_has(&R.rt), 0)) {
        uint8_t cur_omit = g_enc ? g_pass.dup_omit : rt_dup_omit(&R.rt, R.dup_prefer);
        uint8_t want = rt_draw_write_slots(&R.rt, pr->sh[1]);
        uint8_t new_omit = rt_dup_next_omit(&R.rt, cur_omit, want);
        if (new_omit != cur_omit) {
            if (g_enc) {
                PD("M %llu duplicate colour slot active owner switched (omit %#x -> %#x); pass split here", g_stat_pass, cur_omit, new_omit);
                rp_end();
            } else {
                int conflict = 0;
                for (int k = 0; k < R.rt.n && k < 8 && !conflict; k++)
                    if ((new_omit >> k & 1) && R.clear_c[k])
                        for (int o = 0; o < R.rt.n && o < 8; o++)
                            if (!(new_omit >> o & 1) && rt_slot_same(&R.rt, k, o)) { if (!rt_slot_same_fmt(&R.rt, k, o)) conflict = 1; break; }
                if (conflict) { rp_begin_ex(1); rp_end(); }
            }
            R.dup_prefer = (uint8_t)~new_omit;
        }
    }
    int dual_c0 = draw_needs_dual_c0(pr);
    if (g_enc && g_rp.dual_c0 != dual_c0) {
        PD("M %llu dual-source MRT pass split (dual_c0 %d -> %d)", g_stat_pass, g_rp.dual_c0, dual_c0);
        rp_end();
    }
    if (__builtin_expect(g_enc && g_rp.unused_dc, 0)) {
        // An attachment opened with DontCare by pass_unused_load_mask has no tile contents in this pass.
        // If a later draw (for example from a coalesced submission) needs it, close this pass first so
        // sd_finish elides its unwritten store and the next pass loads the intact DRAM contents.
        uint32_t udc_chk = g_rp.unused_dc;
        if (g_rp.rt_sub) {
            uint32_t am = R.rt.depth ? 0x300u : 0u;
            for (int k = 0; k < R.rt.n && k < 8; k++) if (R.rt.color[k]) am |= 1u << k;
            udc_chk &= am;
        }
        uint32_t need = !udc_chk ? 0u : (g_mtk.on || g_geo_mesh.on || g_pvm.on || g_wl.on || g_geo_program ||
                         g_fb_n || g_fb_early_seq == g_draw_seq || g_fb_learn_seq == g_draw_seq ||
                         !pr || pr->sh[2] || pr->sh[3] || pr->sh[4])
            ? udc_chk
            : pass_draw_used_mask_shaders(pr->sh[0], pr->sh[1], &S.chmask, &S.color, &S.ds, &S.dbnd, S.rast_discard, udc_chk);
        if (need) {
            PD("M %llu draw uses an attachment opened without load (%#x); pass split here", g_stat_pass, need);
            rp_end();
        }
    }
    if (__builtin_expect(big_or_vspan_pending(), 0)) big_prepare_draw(pr, di);
    fb_prepare(pr);   // same-pass feedback sampling: copy the snapshot first (see fb_prepare)
    if (pr && __builtin_expect((pr->ad_ltex_slot & 0x1du) != 0 || g_mtk.on || g_geo_mesh.on, 0)) vtx_feedback_split(pr);   // after fb_prepare (substituted depth snapshots keep the pass open) and before order_draw
    if (__builtin_expect(g_enc && pr && pr->c_sw != 1 && (g_rp.order || g_rp.vdraws), 0)) order_draw(pr, g_rp.sm_pass || g_geo_mesh.on || g_mtk.on || g_pvm.on);   // a write after an ordering barrier or earlier draws in the pass
    if (R.has_sc && !g_enc && !S.rast_discard && !(R.sc.x <= 0 && R.sc.y <= 0 && (long)R.sc.x + R.sc.w > 0 && (long)R.sc.y + R.sc.h > 0)) {
        NSUInteger tw0 = 0, th0 = 0; rt_dims(&tw0, &th0);
        long x0 = R.sc.x < 0 ? 0 : R.sc.x, y0 = R.sc.y < 0 ? 0 : R.sc.y, x1 = (long)R.sc.x + R.sc.w, y1 = (long)R.sc.y + R.sc.h;
        if (x1 > (long)tw0) x1 = tw0; if (y1 > (long)th0) y1 = th0;
        if (x1 <= x0 || y1 <= y0) { PD("Z %llu draw skipped (before the pass begins): empty scissor (%d,%d %dx%d, target %lux%lu)", g_stat_pass + 1, R.sc.x, R.sc.y, R.sc.w, R.sc.h, (unsigned long)tw0, (unsigned long)th0); return; }
    }
    if (!g_enc && dual_c0) {
        if (g_nlc && !g_lc_landing) lc_take_rt(0xff);
        int pend_hi = 0;
        for (int i = 1; i < R.rt.n && i < 8; i++) pend_hi |= R.clear_c[i];
        if (pend_hi) { rp_begin_ex(1); rp_end(); }
    }
    if (!g_enc && !g_geo_program && cshoist_on() && !g_split_resume) {
        if (cs_hoist_try(pr, dw, di) && !g_enc && g_exec_next) mdx_prescan();   // see DM_NVN_CS_HOIST; pre-mask multi-draws after hoisted dispatches in the same open compute encoder
    }
    g_split_resume = 0;
    {
        int ub_gpu = 0;
        if (pr->sh[0]) ub_gpu |= ub_padded_prepare_sh(pr->sh[0], pr->sh[0]->stage == 4 ? 4 : 0, !g_mdx_icb);
        if ((!g_mdx_icb || !ub_gpu) && pr->sh[1] && !S.rast_discard) ub_gpu |= ub_padded_prepare_sh(pr->sh[1], 1, !g_mdx_icb);
        if ((!g_mdx_icb || !ub_gpu) && g_mtk.on) {
            if (g_mtk.ts) ub_gpu |= ub_padded_prepare_sh(g_mtk.ts, 3, !g_mdx_icb);
            if ((!g_mdx_icb || !ub_gpu) && g_mtk.ms) ub_gpu |= ub_padded_prepare_sh(g_mtk.ms, 4, !g_mdx_icb);
        }
        if ((!g_mdx_icb || !ub_gpu) && g_geo_mesh.on && g_geo_mesh.lean) ub_gpu |= ub_padded_prepare_sh(g_geo_mesh.lean, 2, !g_mdx_icb);
        if (g_mdx_icb && ub_gpu) { g_mdx_icb_reject = 1; return; }
    }
    g_rp_layered = pr->sh[0] && pr->sh[0]->layer_out;
    if (g_enc && g_pass.layered != g_rp_layered) rp_end();   // a layered pass only for layer-writing vertex shaders (see rp_begin_ex)
    if (g_enc && g_rp.sm_pass && draw_samples_rt(pr)) { PD("M %llu a draw in the slice-merged pass samples its attachment; split here", g_stat_pass); rp_end(); }
    if (g_enc && g_rp.sm_pass && (g_wl.on || g_pvm.on || g_mdx_icb)) { PD("M %llu a wide line, pv_mesh, or ICB multi-draw in the slice-merged pass: split here", g_stat_pass); rp_end(); }   // its pipeline is not amplified
    const uint8_t *tr_src = NULL;
    const trst_ent *tr = di ? trst_prepare(di, &tr_src) : NULL;
    if (!g_enc && g_exec_next) trst_prescan();
    if (!g_enc && !g_rp_layered && !dual_c0 && g_exec_next && !g_geo_program && !g_wl.on && !g_pvm.on && !g_mdx_icb && sm_on()) sm_plan(pr);
    if (!g_enc && !g_rp_layered && !dual_c0 && !g_geo_program && !g_wl.on && !g_pvm.on && !g_mtk.on && !g_geo_mesh.on) fsp_plan(pr, dw, di);
    if (g_mdx_icb && g_fsp_plan.on) { g_fsp_plan.on = 0; g_mdx_icb_reject = 1; return; }
    if (g_fsp_plan.on) fsm_plan(pr, dw, di);   // later face-split draws of the same level size that can join this pass (DM_NVN_FACE_MERGE)
    int is_rep = pc_tp() == g_pc_rep_tp;
    const nvn_refl *vertex = pr->sh[0] ? &pr->sh[0]->rf : NULL;
    unsigned vused = vertex ? vs_streams(vertex) : 0;
    int allow_bias = !g_geo_program && !g_mtk.on && !g_pvm.on && !g_wl.on && !g_rp.sm_pass && !g_sm_plan.on && !g_fsp_plan.on && !S.rast_discard && !S.tf_on;
    uint32_t vbuf_bias = (g_geo_mesh.on || (g_pvm.on && vertex && vertex->pvm_pull)) ? vbuf_prepare_slow(vertex, dw, di, 1, 0) : g_pvm.on ? 0 : vbuf_prepare_draw_ex(vertex, vused, dw, di, allow_bias, is_rep);
    g_dual_c0 = dual_c0;
    g_fd_dw = dw; g_fd_di = di; g_fd_pr = pr;
    __unsafe_unretained id en = g_enc ? (id)g_enc : (id)rp_begin_ex(0);   // unretained: g_enc holds the strong reference for the pass
    g_fd_dw = NULL; g_fd_di = NULL; g_fd_pr = nil;
    g_rp_layered = 0; g_dual_c0 = 0; g_sm_plan.on = 0; g_fsp_plan.on = 0;
    if (!en) { PD("Z %llu draw skipped: the render pass did not begin vs=%.16s fs=%.16s", g_stat_pass, pr && pr->sh[0] ? pr->sh[0]->key : "-", pr && pr->sh[1] ? pr->sh[1]->key : "-"); return; }   // Z lines: why a draw was dropped at these early returns
    if (__builtin_expect(g_fb_early_seq == g_draw_seq || g_fb_learn_seq == g_draw_seq, 0) && !fb_early_after()) {   // planned a tile read for another pass than the one that opened: its snapshot, then the pass again
        rp_end(); g_fb_noearly = 1; fb_prepare(pr); g_fb_noearly = 0;
        g_rp_layered = pr->sh[0] && pr->sh[0]->layer_out; g_dual_c0 = dual_c0;
        if (di && !trst_prepared(tr)) tr = trst_prepare(di, &tr_src);
        if (g_geo_mesh.on || (g_pvm.on && vertex && vertex->pvm_pull)) vbuf_prepare_slow(vertex, dw, di, 1, 0);
        else if (!g_pvm.on) vbuf_bias = vbuf_prepare_draw_ex(vertex, vused, dw, di, allow_bias, is_rep);
        en = (id)rp_begin_ex(0); g_rp_layered = 0; g_dual_c0 = 0;
        if (!en) return;
    }
    uint64_t draw_pgen = pool_gen_cur();
    // The pipeline depends only on (program, render pass targets, blend / color / write mask / multisample state, vertex layout): if these did not change, reuse the previous one
    // … and on whether a sampler the draw binds has a border colour twin (pso_key.border), early-depth read-only eligibility, or pool read-mark elision.
    uint8_t bc = draw_bias_clamp(pr);
    int border = bc ? (pr->sh[0] && border_need(pr->sh[0], pr->sh[0]->stage)) : prog_border(pr);
    int early_read_only = bc ? 0 : pso_early_read_only(pr->sh[1]);
    int pool_rd = bc ? (pr->sh[0] && pr->sh[0]->rf.pool) : ((pr->sh[0] && pr->sh[0]->rf.pool) || (pr->sh[1] && pr->sh[1]->rf.pool));
    int img_rw = bc ? (pr->sh[0] && pr->sh[0]->rf.img_pool_rw) : ((pr->sh[0] && pr->sh[0]->rf.img_pool_rw) || (pr->sh[1] && pr->sh[1]->rf.img_pool_rw));
    int sparse = bc ? sbuf_sparse_need_sh(pr->sh[0], pr->sh[0] ? pr->sh[0]->stage : 0) : (sbuf_sparse_need_sh(pr->sh[0], pr->sh[0] ? pr->sh[0]->stage : 0) || sbuf_sparse_need_sh(pr->sh[1], 1));
    if (g_geo_mesh.on && g_geo_mesh.lean) {
        NvShader *gl = g_geo_mesh.lean;
        border = border || border_need(gl, 2);
        pool_rd = pool_rd || gl->rf.pool;
        img_rw = img_rw || gl->rf.img_pool_rw;
        sparse = sparse || sbuf_sparse_need_sh(gl, 2);
    }
    int pm_off = pool_rd && !img_rw && pool_mark_off();
    int pm_split = !g_mdx_icb && !bc && pool_rd && !pm_off && pm_depth_late(pr, early_read_only) && pm_split_ok(pr);
    if (pm_split) pm_off = 1;
    uint8_t sb_checked = bc ? sb_checked_need(pr->sh[0], NULL)
                       : g_mtk.on ? sb_checked_need3(g_mtk.ts, g_mtk.ms, pr->sh[1])
                       : g_geo_mesh.on ? sb_checked_need3(pr->sh[0], g_geo_mesh.lean, pr->sh[1])
                       : sb_checked_need(pr->sh[0], pr->sh[1]);
    uint8_t use_icb = g_mdx_icb != nil;
    uint16_t pso_flags = (uint16_t)((border != 0) | ((early_read_only != 0) << 1) | ((pm_off != 0) << 2) | ((sparse != 0) << 3) | ((bc & 3) << 4) | ((use_icb != 0) << 6) | ((uint16_t)sb_checked << 8));
    static uint16_t cur_pso_flags;
    static uint32_t cur_vbuf_bias;
    static __unsafe_unretained id<MTLRenderPipelineState> cur_ps; static NvProg *cur_pr; static uint64_t cur_ps_pass; static int cur_pull;   // cur_pull: a hybrid (pulling) pipeline, asked for again at the next draw
    if (g_fb_tseq == g_draw_seq && g_fb_tfn) { g_pso_lmap = g_fb_tlmap; g_pso_fsfn = g_fb_tfn; g_pso_fz = g_fb_tdesc; PSO_DIRTY(); }   // same-pass feedback read from the tile (fb_tile_plan)
    if (g_mtk.on) { cur_ps = mtk_pso(pr); cur_pull = 0; cur_pr = nil; if (!cur_ps) { g_mtk.miss = 1; return; } }   // a task / mesh draw (mesh_tasks_draw)
    else if (g_geo_mesh.on) {
        static NvProg *mp_pr; static void *mp_fn, *mp_ps; static uint64_t mp_pass, mp_gen; static uint16_t mp_flags;
        if (mp_ps && pr == mp_pr && (__bridge void *)g_geo_mesh.fn == mp_fn && mp_pass == g_pass.serial && mp_gen == g_mpso_sgen && mp_flags == pso_flags && pc_tp() == g_pc_rep_tp) {
            cur_ps = g_geo_mesh.ps = (__bridge id<MTLRenderPipelineState>)mp_ps;
        } else {
            cur_ps = geo_mesh_pso(pr); mp_ps = (__bridge void *)cur_ps; mp_pr = pr; mp_fn = (__bridge void *)g_geo_mesh.fn; mp_pass = g_pass.serial; mp_gen = g_mpso_sgen; mp_flags = pso_flags;
        }
        cur_pull = 1; if (cur_pr) cur_pr = nil; if (!cur_ps) { g_geo_mesh.miss = 1; return; } }   // a mesh draw (geo_mesh_draw): pulls its streams; the next draw fetches its own pipeline; none yet: the compute path draws
    else if (g_pvm.on) { cur_ps = pv_mesh_pso(pr); cur_pull = vertex ? vertex->pvm_pull : 0; cur_pr = nil; if (!cur_ps) { g_pvm.miss = 1; return; } }   // pre-Apple10 LDTRAM mesh fallback (nvn_pv_mesh.inc)
    else if (g_wl.on) { cur_ps = wl_pso(pr); cur_pull = 1; cur_pr = nil; if (!cur_ps) { g_wl.miss = 1; return; } }   // a wide line drawn as quads (nvn_wline.inc): pulls its streams; the next draw fetches its own pipeline
    else if (g_rp.fsp_pass) { cur_ps = nil; for (int i = 0; i < g_rp.fsp_n && !cur_ps; i++) cur_ps = g_fsp_ps[i]; cur_pull = 0; cur_pr = nil; g_pso_dirty = 1; }   // a face-split draw: its pipelines (fsp_encode); the next draw fetches its own
    else if (g_pso_dirty || pr != cur_pr || cur_ps_pass != g_pass.serial || pso_flags != cur_pso_flags || cur_vbuf_bias != vbuf_bias) {
        cur_vbuf_bias = vbuf_bias;
        if (__builtin_expect(pc_tp() == g_pc_rep_tp && !vbuf_bias && !S.rast_discard && !g_rp.sm_pass && !g_pso_lmap &&
                             pr->pso_c_ps && pr->pso_c_stgen == g_pso_st_sgen && pr->pso_c_pass == g_pass.serial && pr->pso_c_flags == pso_flags, 1)) {
            cur_ps = (__bridge id<MTLRenderPipelineState>)pr->pso_c_ps; cur_pull = 0; cur_pr = pr; cur_ps_pass = g_pass.serial; cur_pso_flags = pso_flags; g_pso_dirty = 0;
        } else {
            g_pso_amp = g_rp.sm_pass; g_pso_bc = bc; g_pso_icb = use_icb; cur_ps = pso_get_pm(pr, pm_split ? 1 : -1, vbuf_bias); g_pso_amp = 0; g_pso_bc = 0; g_pso_icb = 0; cur_pull = g_pso_pull; cur_pr = pr; cur_ps_pass = g_pass.serial; cur_pso_flags = pso_flags; g_pso_dirty = !cur_ps || cur_pull;
            if (cur_ps && !cur_pull && !vbuf_bias && !S.rast_discard && !g_rp.sm_pass && !g_pso_lmap && pc_tp() == g_pc_rep_tp) {
                pr->pso_c_ps = (__bridge void *)cur_ps; pr->pso_c_stgen = g_pso_st_sgen; pr->pso_c_pass = g_pass.serial; pr->pso_c_flags = pso_flags;
            }
        }
    }
    if (!cur_ps && g_rp.sm_pass) {   // a draw whose amplified pipeline is not built yet (sm_amp_get queued it): the slice-merged pass ends and the draw opens a pass of its own
        g_sm_nwait++; PD("M %llu slice-merged pass: no amplified pipeline yet for vertex %s fragment %s; split here", g_stat_pass, pr->sh[0] ? pr->sh[0]->key : "-", pr->sh[1] ? pr->sh[1]->key : "-");
        rp_end(); en = (id)rp_begin_ex(0); if (!en) return;
        g_pso_icb = use_icb; cur_ps = pso_get(pr, nil); g_pso_icb = 0; cur_pull = g_pso_pull; cur_pr = pr; cur_ps_pass = g_pass.serial; cur_pso_flags = pso_flags; g_pso_dirty = !cur_ps || cur_pull; }
    uint32_t raster_mask = draw_color_writes(pr);   // Capture the physical mapping before resetting the merged pipeline state.
    uint8_t lm_copy[8]; const uint8_t *draw_lmap = g_pso_lmap ? memcpy(lm_copy, g_pso_lmap, sizeof lm_copy) : NULL;   // the same for the blend words (bz_bind, below)
    if (g_pso_lmap) { g_pso_lmap = NULL; g_pso_fsfn = nil; memset(&g_pso_fz, 0, sizeof g_pso_fz); PSO_DIRTY(); }   // The next draw fetches again according to its own situation
    __unsafe_unretained id<MTLRenderPipelineState> ps = cur_ps;
    if (!ps) {
        if (use_icb) {
            icb_no_add(pr->sh[0], pr->sh[1]);
            g_mdx_icb_reject = 1;
            return;
        }
        PD("Z %llu draw skipped: no render pipeline (vertex %s fragment %s)", g_stat_pass, pr->sh[0] ? pr->sh[0]->key : "-", pr->sh[1] ? pr->sh[1]->key : "-"); return;
    }
    if (ps != g_enc_pso) { enc_r_pso(en, ps); g_enc_pso = ps; }
    if (g_rp.sm_pass && g_rp.sm_applied != g_rp.sm_cur) {   // the layer this draw goes to (see g_sm_plan)
        MTLVertexAmplificationViewMapping vm = {0, (uint32_t)(g_rp.sm_cur - g_rp.sm_lo)}; [(id<MTL4RenderCommandEncoder>)en setVertexAmplificationCount:1 viewMappings:&vm]; g_rp.sm_applied = g_rp.sm_cur; }
    static __unsafe_unretained id<MTLDepthStencilState> cur_ds; static uint64_t cur_ds_pass;
    // Diagnostic DM_NVN_DEPTHOVR=fragment shader key prefix,...: those draws compare depth with ALWAYS, which tells "the depth test rejects every fragment" from "nothing rasterizes" (with DM_NVN_HILITE); unset = unchanged
    static char dko[8][24]; static int ndko = -1;
    if (ndko < 0) { ndko = 0; const char *e = getenv("DM_NVN_DEPTHOVR");
        for (const char *q = e; q && *q && ndko < 8; q = strchr(q, ',') ? strchr(q, ',') + 1 : q + strlen(q)) { size_t n = strcspn(q, ","); if (n > 23) n = 23; memcpy(dko[ndko], q, n); dko[ndko++][n] = 0; } }
    int eff_hd = R.rt.depth ? g_pass.hd : 0, eff_hs = R.rt.depth ? g_pass.hs : 0;
    if (ndko) { int ovr = 0; for (int i = 0; i < ndko && pr->sh[1]; i++) ovr |= !strncmp(pr->sh[1]->key, dko[i], strlen(dko[i]));
        unsigned df0 = (unsigned)S.ds.df; if (ovr) S.ds.df = 8; cur_ds = dss_get(eff_hd, eff_hs); S.ds.df = df0; cur_ds_pass = g_pass.serial; g_dss_dirty = 0; }
    else if (g_dss_dirty || cur_ds_pass != g_pass.serial) { cur_ds = dss_get(eff_hd, eff_hs); cur_ds_pass = g_pass.serial; g_dss_dirty = 0; }
    if (cur_ds != g_enc_dss) { enc_r_dss(en, cur_ds); g_enc_dss = cur_ds; }
    NSUInteger tw = g_pass.tw, th = g_pass.th;
    {
        int pos_far = pr->sh[0] && pr->sh[0]->rf.pos_far && !pr->sh[2] && !pr->sh[3] && !pr->sh[4];
        int vp_oll = vp_origin_ll();
        unsigned ed_need = g_ed_dirty | (~g_ed.ok & ED_ALL_DYN);
        if (pos_far != g_ed.pos_far || bc != g_ed.bc) ed_need |= ED_BIAS | ED_CLIP;
        if (vp_oll != g_ed.vp_oll) ed_need |= ED_VP;
        if (g_queue_origin_ll != g_ed.q_oll) ed_need |= ED_WIND;
        if (__builtin_expect(g_wl.on || S.dbnd.on || pc_tp() != g_pc_rep_tp, 0)) ed_need = ED_ALL_DYN;
        if (ed_need) {
            // Each face has its own reference value (SetStencilRef takes a face), as it has its own compare function, operations and masks in dss_get
            // (docs/reference/rendering.md, "Front and back stencil reference values")
            if (ed_need & ED_SREF) {
                uint32_t sr = S.st_ref[0], sb = S.st_ref[1];
                if (!(g_ed.ok & ED_SREF) || g_ed.sref != sr || g_ed.sref_b != sb) { enc_r_stencil_ref(en, sr, sb); g_ed.sref = sr; g_ed.sref_b = sb; g_ed.ok |= ED_SREF; }
            }
            // Viewport / scissor (clamped within the target size)
            if (ed_need & ED_VP) {
                MTLViewport v = S.has_vp ? (MTLViewport){S.vp[0][0], S.vp[0][1], S.vp[0][2], S.vp[0][3], S.dr[0], S.dr[1]} : (MTLViewport){0, 0, tw, th, 0, 1};
                if (vp_oll) { v.originY += v.height; v.height = -v.height; }   // the viewport command's recording device origin
                // Viewport swizzle: NEGATIVE_Y negates clip y, the same as the viewport flipped about its centre; facing is decided after it on the GPU as in Metal, so the winding stays.
                // Other swizzles (axis exchanges, negated x / z / w) are no viewport change and are drawn unswizzled
                { uint32_t sw; memcpy(&sw, S.vp_sw[0], 4);
                  if (sw == 0x100) { v.originY += v.height; v.height = -v.height; }
                  else if (sw) RED_ONCE(108, "viewport swizzle %d,%d,%d,%d not implemented (drawn unswizzled)", S.vp_sw[0][0], S.vp_sw[0][1] ^ 2, S.vp_sw[0][2] ^ 4, S.vp_sw[0][3] ^ 6); }
                if (!(g_ed.ok & ED_VP) || g_ed.vp.originX != v.originX || g_ed.vp.originY != v.originY || g_ed.vp.width != v.width || g_ed.vp.height != v.height || g_ed.vp.znear != v.znear || g_ed.vp.zfar != v.zfar) { enc_r_viewport(en, v); g_ed.vp = v; g_ed.ok |= ED_VP; }
                g_ed.vp_oll = vp_oll;
            }
            if (ed_need & ED_SC) {
                NSUInteger stw = g_rp_aw ? g_rp_aw : tw, sth = g_rp_ah ? g_rp_ah : th;
                MTLScissorRect sc = {0, 0, stw, sth};
                if (R.has_sc && !S.rast_discard) {   // raster state cannot suppress vertex storage writes
                    long x0 = R.sc.x < 0 ? 0 : R.sc.x, y0 = R.sc.y <= 0 ? 0 : R.sc.y, x1 = (long)R.sc.x + R.sc.w, y1 = (long)R.sc.y + R.sc.h;
                    if (x1 > (long)stw) x1 = stw; if (y1 > (long)sth) y1 = sth;
                    if (x1 <= x0 || y1 <= y0) { PD("Z %llu draw skipped: empty scissor (%d,%d %dx%d, target %lux%lu)", g_stat_pass, R.sc.x, R.sc.y, R.sc.w, R.sc.h, (unsigned long)stw, (unsigned long)sth); return; }
                    sc = (MTLScissorRect){(NSUInteger)x0, (NSUInteger)y0, (NSUInteger)(x1 - x0), (NSUInteger)(y1 - y0)};
                }
                if (!(g_ed.ok & ED_SC) || memcmp(&g_ed.sc, &sc, sizeof sc)) { enc_r_scissor(en, sc); g_ed.sc = sc; g_ed.ok |= ED_SC; }
            }
            if ((ed_need & ED_CULL) && S.poly.cull == NVN_FACE_FRONT_AND_BACK && !S.rast_discard && !g_wl.on) { PD("Z %llu draw skipped: both faces culled", g_stat_pass); return; }
            // Depth bounds: a pass without a depth attachment has no stored depth to test, as on the Switch. Bounds that no stored depth meets pass no fragment (nvn_dbnd.h)
            // and Metal refuses them: skip the draw on a GPU with the test. A GPU without it draws as if the test were off, those draws too
            if (ed_need & ED_DBND) {
                int dbk = DBND_OFF; float dbb[2] = {0, 1};
                if (__builtin_expect(S.dbnd.on, 0) && g_pass.hd && R.rt.depth && dbnd_on()) dbk = dbnd_resolve(1, S.dbnd.lo, S.dbnd.hi, dbb);
                if (dbk == DBND_EMPTY && !S.rast_discard && dbnd_hw()) {
                    g_dbnd_empty++; static int once; if (!once++) MLOG("depth bounds %g..%g: no stored depth passes, so draws with such bounds are skipped", S.dbnd.lo, S.dbnd.hi);
                    PD("Z %llu draw skipped: depth bounds %g..%g pass nothing", g_stat_pass, S.dbnd.lo, S.dbnd.hi); return;
                }
                if (dbk == DBND_TEST ? dbnd_hw() : g_dbnd_hw > 0) { if (dbk == DBND_TEST) g_dbnd_draws++; enc_dbnd(en, dbb); }   // (0, 1) turns the test off again on an encoder an earlier draw gave bounds
                else g_ed.ok |= ED_DBND;
            }
            if (ed_need & (ED_CULL | ED_WIND | ED_FILL | ED_BIAS | ED_CLIP)) {
                int cu = g_wl.on ? MTLCullModeNone : S.poly.cull == NVN_FACE_FRONT ? MTLCullModeFront : S.poly.cull == NVN_FACE_BACK ? MTLCullModeBack : MTLCullModeNone;   // a line has no faces: its quads are never culled
                int wi = (S.poly.front == NVN_FRONT_FACE_CCW) != g_queue_origin_ll ? MTLWindingCounterClockwise : MTLWindingClockwise;   // NVN's raster flip is captured when the queue is initialized, rather than when the device origin changes.
                int fi = S.poly.mode == NVN_POLYGON_MODE_LINE && !g_wl.on ? MTLTriangleFillModeLines : MTLTriangleFillModeFill, cl = !S.depth_clamp;   // depth clip off = SetDepthClamp
                int own_bias = (S.poly.offset_en & (g_wl.on ? NVN_POLYGON_OFFSET_ENABLE_LINE : NVN_POLYGON_OFFSET_ENABLE_FILL)) != 0;   // a wide line: the enable for lines
                float bi[3] = {0, 0, 0}; if (own_bias) { bi[0] = S.po.units; bi[1] = S.po.factor; bi[2] = S.po.clamp; }
                // Depth on the far plane (docs/reference/rendering.md), a workaround for Apple's rasterizer: a vertex shader with z = w puts every vertex at the viewport's far value, and
                // NVIDIA's GPU fills such a triangle with exactly that value, but Apple's gives many of its pixels a depth up to 2^-23 short of it (any depth that is the same at all three
                // vertices comes out inexact; an M4 Pro and an M5: 9 to 43 % of the pixels). Two layers drawn there then fight: Mario Kart 8 Deluxe's Sky-High Sundae draws a red panorama
                // and the blue sky over it there, and the blue lost its depth test by one step in blocks. A constant bias of 16 units past the far value with depth clamping puts every
                // pixel exactly on it (2 units already did). Only a far value above the near one: Metal scales a float target's bias by the depth's exponent, so near 0 (a reversed range)
                // the bias is nothing and the pixels stay 2^-24 off (open). A draw with the game's own polygon offset keeps it; a geometry or tessellation stage writes its own position
                if (bc) { bi[0] = bi[1] = bi[2] = 0; cl = 0; }
                else if (pos_far && !own_bias && !g_wl.on && (S.has_vp ? S.dr[1] > S.dr[0] : 1)) { bi[0] = 16; cl = 0; }
                if (!(g_ed.ok & ED_CULL) || g_ed.cull != cu) { enc_r_cull(en, (MTLCullMode)cu); g_ed.cull = cu; g_ed.ok |= ED_CULL; }
                if (!(g_ed.ok & ED_WIND) || g_ed.wind != wi) { enc_r_winding(en, (MTLWinding)wi); g_ed.wind = wi; g_ed.ok |= ED_WIND; }
                if (!(g_ed.ok & ED_FILL) || g_ed.fill != fi) { enc_r_fill(en, (MTLTriangleFillMode)fi); g_ed.fill = fi; g_ed.ok |= ED_FILL; }
                if (!(g_ed.ok & ED_BIAS) || g_ed.bias[0] != bi[0] || g_ed.bias[1] != bi[1] || g_ed.bias[2] != bi[2]) { enc_r_depth_bias(en, bi[0], bi[1], bi[2]); memcpy(g_ed.bias, bi, sizeof bi); g_ed.ok |= ED_BIAS; }
                if (!(g_ed.ok & ED_CLIP) || g_ed.clip != cl) { enc_r_depth_clip(en, cl); g_ed.clip = cl; g_ed.ok |= ED_CLIP; }
                g_ed.pos_far = pos_far; g_ed.bc = bc; g_ed.q_oll = g_queue_origin_ll;
            }
            if (ed_need & ED_BLEND) {
                if (!(g_ed.ok & ED_BLEND) || g_ed.blend[0] != S.blend_color[0] || g_ed.blend[1] != S.blend_color[1] || g_ed.blend[2] != S.blend_color[2] || g_ed.blend[3] != S.blend_color[3]) { enc_r_blend_color(en, S.blend_color[0], S.blend_color[1], S.blend_color[2], S.blend_color[3]); memcpy(g_ed.blend, S.blend_color, sizeof g_ed.blend); g_ed.ok |= ED_BLEND; }
            }
            if (!g_wl.on && !S.dbnd.on && pc_tp() == g_pc_rep_tp) g_ed_dirty = 0;
            else if (g_wl.on) g_ed_dirty |= ED_CULL | ED_FILL | ED_BIAS | ED_CLIP;
        }
    }
    if (cur_pull) { pull_bind(en, vertex, dw, di); g_hy_draws += !g_geo_mesh.on && !g_pvm.on && !g_wl.on; }   // a pulling pipeline reads the streams itself (no conversion either: dm_fetch decodes every format)
    else if (!g_mtk.on && !g_pvm.on) {
        int bad = bind_vbufs_ex(en, vertex, vused, draw_pgen, is_rep, g_geo_vrange ? g_geo_vrange : dw, g_geo_vrange ? NULL : di, vbuf_bias);
        if (bad >= 0) {
            RED_ONCE(158, "vertex stream %d's buffer %#llx is in no memory pool; draw skipped", bad, (unsigned long long)S.vbuf[bad].address);
            PD("Z %llu draw skipped: stream %d range %#llx+%llu has no mapped vertex binding", g_stat_pass, bad,
               (unsigned long long)S.vbuf[bad].address, (unsigned long long)S.vbuf[bad].size);
            return;
        }
        if (pr->sh[0]) vconv_bind(en, pr->sh[0], S.rast_discard, g_geo_vrange ? g_geo_vrange : dw, g_geo_vrange ? NULL : di);   // integer inputs fed float-type formats or 8 / 16-bit integers of the other sign (see vconv_ncomp, vconv_int); a lean geometry draw: the vertices its indices name
    }
    g_kd_force = kd_draw(pr, dw, di);
    g_sb_flip = 0;
    int fsp_sb_keep = g_rp.fsp_pass && sb_fits_elig3(NULL, pr->sh[0], pr->sh[1]);
    int geo_sb_keep = g_geo_mesh.on && ((pr->sh[0] && atomic_load_explicit(&pr->sh[0]->sb_live, memory_order_relaxed) != 0) ||
                                        (g_geo_mesh.lean && atomic_load_explicit(&g_geo_mesh.lean->sb_live, memory_order_relaxed) != 0));
    if (geo_sb_keep || fsp_sb_keep) g_args_sblen_keep = 1;
    if (pr->sh[0]) encode_args(en, pr->sh[0], pr->sh[0]->stage == 4 ? 4 : 0, 1);
    if (geo_sb_keep || fsp_sb_keep) g_args_sblen_keep = 0;
    if (g_enc == en && g_tess_buf) { enc_r_vbuf(en, 14, g_tess_buf); enc_r_vbuf(en, 15, g_tess_info); }   // the hull's outputs for the domain (nvn_tess.inc)
    int ks_w = (__builtin_expect(g_ks_left != 0, 0) && g_enc == en && pr->sh[1] && !S.rast_discard && !bc) ? ks_begin_draw(pr->sh[1]) : 0;
    if (fsp_sb_keep) g_args_sblen_keep = 1;
    if (g_enc == en && pr->sh[1] && !S.rast_discard && !bc) encode_args(en, pr->sh[1], 1, 0);
    if (fsp_sb_keep) g_args_sblen_keep = 0;
    g_ks_watch = 0;
    if (g_enc == en && g_mtk.on) {
        if (g_mtk.ts) encode_args(en, g_mtk.ts, 3, 0);
        if (g_enc == en) encode_args(en, g_mtk.ms, 4, 1);
    }
    if (g_enc == en && g_geo_mesh.on) {
        int lean_sb_keep = geo_sb_keep || (pr->sh[0] && atomic_load_explicit(&pr->sh[0]->sb_live, memory_order_relaxed) != 0);
        if (lean_sb_keep) g_args_sblen_keep = 1;
        geo_mesh_bind(en);
        if (lean_sb_keep) g_args_sblen_keep = 0;
    }
    // Binding a texture view can upgrade its texture first (tex_upgrade: a format view of a texture made without PixelFormatView), and the upgrade's copy goes through blit(),
    // which ends the render pass: en is then an ended encoder, and drawing on it crashed in the driver (AGX reads its released context: Need for Speed: Hot Pursuit Remastered,
    // a 4096x1024 texture sampled through another format's view at its first loading screen; Monster Hunter Stories 3, a task/mesh shader upgrading a texture before
    // drawMeshThreadgroupsWithIndirectBuffer on the active blit compute encoder). The texture is upgraded now, so the draw is encoded again in a new pass
    if (g_enc != en) {
        if (ks_w) ks_clear_draw();
        static int again; if (again >= 4) { RED_ONCE(130, "binding a draw's arguments ended its render pass too many times; draw skipped"); return; }
        PD("M %llu binding the draw's arguments ended the render pass (texture upgrade); encoded again", g_stat_pass);
        again++; draw_(dw, di); again--; return;
    }
    // sb_note / sb_note_addr latched a new non-fitting slot in sb_live: refetch the pipeline with the updated per-binding mask
    if (__builtin_expect(g_sb_flip, 0)) {
        g_sb_flip = 0;
        if (sb_checked != 255) {
            if (g_mtk.on) {
                id<MTLRenderPipelineState> rps = mtk_pso(pr);
                if (!rps) { g_mtk.miss = 1; return; }
                cur_ps = ps = rps;
                if (ps != g_enc_pso) { enc_r_pso(en, ps); g_enc_pso = ps; }
            } else if (g_geo_mesh.on) {
                id<MTLRenderPipelineState> rps = geo_mesh_pso(pr);
                if (!rps) { g_geo_mesh.miss = 1; return; }   // checked variant building in background: fall back to compute path for this draw
                cur_ps = ps = rps;
                if (ps != g_enc_pso) { enc_r_pso(en, ps); g_enc_pso = ps; }
                int keep = (pr->sh[0] && atomic_load_explicit(&pr->sh[0]->sb_live, memory_order_relaxed) != 0) ||
                           (g_geo_mesh.lean && atomic_load_explicit(&g_geo_mesh.lean->sb_live, memory_order_relaxed) != 0);
                if (keep) {
                    g_args_sblen_keep = 1;
                    if (pr->sh[0] && pr->sh[0]->ab_sblen_skipped) encode_args(en, pr->sh[0], pr->sh[0]->stage == 4 ? 4 : 0, 1);
                    if (g_enc == en && g_geo_mesh.lean && g_geo_mesh.lean->ab_sblen_skipped) geo_mesh_bind(en);
                    g_args_sblen_keep = 0;
                    if (g_enc != en) { g_geo_mesh.miss = 1; return; }
                }
            } else if (g_pvm.on) {
                id<MTLRenderPipelineState> rps = pv_mesh_pso(pr);
                if (!rps) { g_pvm.miss = 1; return; }
                cur_ps = ps = rps;
                if (ps != g_enc_pso) { enc_r_pso(en, ps); g_enc_pso = ps; }
            } else if (g_wl.on) {
                id<MTLRenderPipelineState> rps = wl_pso(pr);
                if (!rps) { g_wl.miss = 1; return; }
                cur_ps = ps = rps;
                if (ps != g_enc_pso) { enc_r_pso(en, ps); g_enc_pso = ps; }
            } else if (cur_pr == pr) {
                if (ks_w) ks_clear_draw();
                static int again_sb; if (again_sb) return;   // sb_live is sticky: the second draw cannot flip again
                PSO_DIRTY(); again_sb = 1; draw_(dw, di); again_sb = 0; return;
            }
        }
    }
    ad_draw_ex(pr, (dw && dw->ind) || (di && di->ind) || g_mdx_icb != nil);   // alias writers of this draw, and its alias flush when it reads what the pass's entry did not cover (see g_ad)
    if (__builtin_expect(ks_w, 0)) ks_check_match(pr, dw, di);
    // The fragment state the translated pixel shader reads beside its bindings (also for a shader without any): the alpha test, the blend words under the draw's map, the logic
    // operation. Bound here, on the encoder the draw goes to, rather than in encode_args, which only binds the shader's own resources and does not know the draw's map
    if (bc) {
        bc_bind(en);
    } else if (pr->sh[1] && !S.rast_discard) {
        __unsafe_unretained NvShader *fs = pr->sh[1];
        if ((fs->has_alpha || fs->u_alpha) && atest_on()) at_bind(en);
        if (fs->has_bz) bz_bind(en, draw_lmap);
        if ((fs->has_logic || fs->u_logic) && lop_on()) lo_bind(en);
    }
    int prim = dw ? dw->prim : di->prim;
    MTLPrimitiveType mp;
    if (g_wl.on) mp = MTLPrimitiveTypeTriangle;   // a wide line's quads (nvn_wline.inc)
    else switch (prim) {
        case 0: mp = MTLPrimitiveTypePoint; break; case 1: mp = MTLPrimitiveTypeLine; break; case 3: mp = MTLPrimitiveTypeLineStrip; break;
        case 4: case 6: case 7: case 8: mp = MTLPrimitiveTypeTriangle; break; case 5: mp = MTLPrimitiveTypeTriangleStrip; break;   // 6 triangle fan, 7 quads, 8 quad strip: expanded into triangle lists
        default: { static int n; if (n++ < 8) MLOG("[RED] primitive type %d not implemented (vertex %s hull %s domain %s fragment %s; draw skipped)", prim, pr->sh[0] ? pr->sh[0]->key : "-",
                                                    pr->sh[3] ? pr->sh[3]->key : "-", pr->sh[4] ? pr->sh[4]->key : "-", pr->sh[1] ? pr->sh[1]->key : "-"); }
            PD("Z %llu draw skipped: primitive type %d", g_stat_pass, prim); return;
    }
    if (g_vis_counting && g_vis_need && !g_rp.fsp_pass) {   // Occlusion query counting: a new slot for this render pass (fsp_encode allocates one per face-split draw on its last face)
        if (!g_rp.has_vis) RED_ONCE(34, "occlusion query counting began in a pass without a visibility buffer (the first reset happened mid-pass); that pass's samples are not counted");
        else {
            if (g_vis_cur < 0 || g_vis_cur_pass != g_pass.serial) {
                if (g_vis_n >= VIS_SLOTS) RED_ONCE(35, "visibility slots exhausted");
                else { g_vis_cur = (int)g_vis_n++; g_vis_cur_pass = g_pass.serial;
                    if (g_nvs == g_vscap) { g_vscap = g_vscap ? g_vscap * 2 : 64; g_vs = realloc_or_die(g_vs, g_vscap * sizeof *g_vs, "the visibility slots"); }
                    g_vs[g_nvs++] = (vis_slot){(void *)CFBridgingRetain(g_vis), (uint32_t)g_vis_cur}; }
            }
            if (g_vis_cur >= 0 && g_rp.vis != g_vis_cur + 1) { enc_r_visibility(en, MTLVisibilityResultModeCounting, (NSUInteger)g_vis_cur * 8); g_rp.vis = g_vis_cur + 1; }
        }
    }
    else if (g_vis_counting && !g_vis_need) {   // no report can see this draw (vis_need_scan)
        if (!g_vis_unseen++) MLOG("occlusion queries: draws between a samples-passed report and the next reset are not counted (first in pass %llu)", g_stat_pass);
        if (g_rp.vis) { enc_r_visibility(en, MTLVisibilityResultModeDisabled, 0); g_rp.vis = 0; } }
    g_stat_draw++; g_ua_rp_bar = g_fb_bar;
    if (enc_label_on() && !g_el_draws++ && pr->sh[1]) { memcpy(g_el_key, pr->sh[1]->key, 8); g_el_key[8] = 0; }
    if (__builtin_expect(passdump(), 0)) draw_passdump_cold(pr, dw, di, prim, g_ed.sc, tw, th);
    g_kd_force = 0;
    udc_note_draw(pr, raster_mask);
    g_rp.att_wrote |= (uint16_t)((raster_mask & (uint32_t)~g_pass.dup_omit & 0xffu) << 2);
    if (!S.rast_discard && R.rt.depth) {
        int dw_now = g_pass.hd && S.ds.dt && S.ds.dw;
        int sw_now = g_pass.hs && stencil_draw_may_write();
        if (dw_now) g_rp.att_wrote |= FB_DS_DEPTH;
        if (sw_now) g_rp.att_wrote |= FB_DS_STENCIL;
        if (dw_now || sw_now) {
            NSUInteger fx = 0, fy = 0;
            rpa_draw_far(tw, th, R.has_sc, &R.sc, S.has_vp, S.vp[0], S.poly.mode == NVN_POLYGON_MODE_FILL && !g_wl.on && rpa_tri_prim(prim), &fx, &fy);
            if (dw_now) { if ((uint32_t)fx > g_rp.ds_dw) g_rp.ds_dw = (uint32_t)fx; if ((uint32_t)fy > g_rp.ds_dh) g_rp.ds_dh = (uint32_t)fy; }
            if (sw_now) { if ((uint32_t)fx > g_rp.ds_sw) g_rp.ds_sw = (uint32_t)fx; if ((uint32_t)fy > g_rp.ds_sh) g_rp.ds_sh = (uint32_t)fy; }
        }
    }
    fbd_draw_note(pr, mp, g_ed.sc, g_mtk.on);
    if (__builtin_expect(pr && pr->c_sw != 1, 0)) swrite_note(pr);
    if (__builtin_expect(!g_rp.late_res, 0)) order_note(pr);
    bcp_stage_commit();
    g_rp.vdraws |= (g_mtk.on || g_geo_mesh.on || g_pvm.on) ? 2 : 1;
    if (g_rp.fsp_pass) { fsp_encode(en, mp, dw, di); if (g_fsm_na) fsm_run((id<MTL4RenderCommandEncoder>)en); rp_end(); return; }
    if (g_mtk.on) { mtk_encode(en); return; }
    if (g_geo_mesh.on) { geo_mesh_encode(en); return; }
    if (g_pvm.on) { pv_mesh_encode(en); return; }
    if (g_wl.on) { wl_encode(en); return; }   // nvn_wline.inc: 6 vertices a segment
    if (g_geo_program) {
        if (g_tess_ind) { enc_r_draw_indirect(en, mp, g_tess_ind); return; }   // nvn_tess.inc: the expansion kernel's vertex count
        if (g_geo_count) enc_r_draw_indexed(en, mp, g_geo_count, MTLIndexTypeUInt32, g_geo_indices, g_geo_index_bytes, 1, 0, (uint32_t)g_draw_binst);   // geo_lean_tri's slots
        else enc_r_draw_indexed_indirect(en, mp, MTLIndexTypeUInt32, g_geo_indices, g_geo_index_bytes, g_geo_args);
        return;
    }
    draw_issue(en, mp, prim, dw, di, tr, tr_src, mdx, sib_ig, sib_il, !pm_split);   // a probe frame's split draw is not chained: the next draw of a multi-draw comes back here for its own marks
    if (pm_split) pm_mark_draw(en, pr, cur_pull, vbuf_bias, mp, prim, dw, di, tr, tr_src, mdx, sib_ig, sib_il, ps);
}
// Compute pipelines by shader and whether the pipeline is without the border corrections: a dispatch takes that function unless a sampler it binds needs them (border_need, cps_new_b),
// as a draw does, and the prewarm builds the common one
typedef struct { const void *cs; uintptr_t off; uint64_t sb; } cps_key;
static nvn_hmap g_cps = {.klen = sizeof(cps_key)};
static nvn_hmap g_cps_evict = {.klen = sizeof(cps_key)}, g_cps_warm = {.klen = sizeof(cps_key)};
// Proactive two-generation (hot / warm) rotation for archive-backed Metal 4 pipelines (#4223):
// AGX allocates compiled shader variants in 16 MiB GPU slabs and never unmaps allocated slabs,
// but releasing unused MTLRenderPipelineState / MTLComputePipelineState objects frees slots
// inside existing slabs for reuse and returns CPU-side pipeline metadata immediately.
// Rotating proactively once archive-backed `hot` entries reach the watermark keeps total live
// pipelines bounded to 1..2 generations (avoiding AGX's compiled-variants limit and unbounded
// footprint growth across long multi-area sessions) with zero per-draw overhead.
// DM_PSO_CACHE_CAP=<n> overrides the per-generation watermark (0 disables rotation).
enum { PSO_CACHE_CAP_DEFAULT = 2000, PSO_CACHE_CAP_SMALL = 1000 };
static const uint64_t PSO_ROTATE_MIN_NS = 5000000000ull;
static uint64_t g_pso_rot_last, g_pso_rot_count, g_pso_rot_retired;
static uint32_t pso_cache_cap_for(uint64_t working_set, const char *env) {
    if (env && *env) {
        errno = 0;
        char *end = NULL;
        unsigned long v = strtoul(env, &end, 10);
        if (errno == 0 && end != env && *end == '\0') return v > UINT32_MAX ? UINT32_MAX : (uint32_t)v;
    }
    return small_working_set(working_set) ? PSO_CACHE_CAP_SMALL : PSO_CACHE_CAP_DEFAULT;
}
static uint32_t pso_cache_cap(void) {
    if (g_pre_tool) return 0;
    return pso_cache_cap_for(g_dev ? (uint64_t)g_dev.recommendedMaxWorkingSetSize : 0, getenv("DM_PSO_CACHE_CAP"));
}
static uint32_t pso_cache_rotate_all(const char *why, int drain_warm_only) {
    uint32_t rp = 0, hy = 0, mtk = 0, cp = 0, pb = 0;
    uint32_t warm_left = 0, pinned_left = 0;
    @autoreleasepool {
        NSMutableArray *pb_drop = [NSMutableArray array];
        if (drain_warm_only) {
            rp = pso_gen_drain_warm(&g_pso_warm, NULL, pso_retire_obj, nil);
            hy = pso_gen_drain_warm(&g_pso_hy_warm, NULL, pso_retire_obj, nil);
            mtk = pso_gen_drain_warm(&g_pso_mtk_warm, NULL, pso_retire_obj, nil);
            cp = pso_gen_drain_warm(&g_cps_warm, NULL, pso_retire_obj, nil);
            os_unfair_lock_lock(&g_pbase_lock);
            pb = pso_gen_drain_warm(&g_pbase_warm, &g_pbase_trimmed, NULL, pb_drop);
            os_unfair_lock_unlock(&g_pbase_lock);
        } else {
            rp = pso_gen_rotate(&g_pso, &g_pso_evict, &g_pso_warm, NULL, pso_retire_obj, nil);
            hy = pso_gen_rotate(&g_pso_hy, &g_pso_hy_evict, &g_pso_hy_warm, NULL, pso_retire_obj, nil);
            mtk = pso_gen_rotate(&g_pso_mtk, &g_pso_mtk_evict, &g_pso_mtk_warm, NULL, pso_retire_obj, nil);
            cp = pso_gen_rotate(&g_cps, &g_cps_evict, &g_cps_warm, NULL, pso_retire_obj, nil);
            os_unfair_lock_lock(&g_pbase_lock);
            pb = pso_gen_rotate(&g_pbase, &g_pbase_arch, &g_pbase_warm, &g_pbase_trimmed, NULL, pb_drop);
            atomic_store_explicit(&g_pbase_arch_n, g_pbase_arch.n, memory_order_relaxed);
            os_unfair_lock_unlock(&g_pbase_lock);
            PSO_DIRTY();
        }
        for (id o in pb_drop) pso_retire_obj(o);
        [pb_drop removeAllObjects];
        warm_left = g_pso_warm.n + g_pso_hy_warm.n + g_pso_mtk_warm.n + g_cps_warm.n;
        pinned_left = g_pso.n + g_pso_hy.n + g_pso_mtk.n + g_cps.n;
    }
    uint32_t retired = rp + hy + mtk + cp + pb;
    if (!drain_warm_only) g_pso_rot_count++;
    g_pso_rot_retired += retired;
    if (!drain_warm_only || retired) {
        MLOG("pipeline cache %s (%s): retired %u (render %u, hybrid %u, mesh %u, compute %u, bases %u); warm %u, pinned/hot %u",
             drain_warm_only ? "warm drain" : "rotation", why, retired, rp, hy, mtk, cp, pb, warm_left, pinned_left);
    }
    return retired;
}
static uint32_t pso_cache_pressure_trim(int critical) {
    if (!critical || !g_comp4) return 0;
    uint32_t cap = pso_cache_cap();
    if (!cap) return 0;
    uint32_t warm_n = g_pso_warm.n + g_pso_hy_warm.n + g_pso_mtk_warm.n + g_cps_warm.n;
    os_unfair_lock_lock(&g_pbase_lock);
    warm_n += g_pbase_warm.n;
    os_unfair_lock_unlock(&g_pbase_lock);
    if (warm_n) return pso_cache_rotate_all("memory pressure critical", 1);
    uint32_t gpu_hot = atomic_load_explicit(&g_pbase_arch_n, memory_order_relaxed) + g_pso_mtk_evict.n + g_cps_evict.n;
    uint32_t tot_hot = g_pso_evict.n + g_pso_hy_evict.n + g_pso_mtk_evict.n + g_cps_evict.n;
    uint32_t half = cap > 1 ? cap / 2 : 1;
    if (gpu_hot >= half || tot_hot >= cap) {
        g_pso_rot_last = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        return pso_cache_rotate_all("memory pressure critical", 0);
    }
    return 0;
}
static void pso_cache_tick(void) {
    if (!g_comp4) return;
    uint32_t cap = pso_cache_cap();
    if (!cap) return;
    uint64_t gpu_hot = (uint64_t)atomic_load_explicit(&g_pbase_arch_n, memory_order_relaxed) + g_pso_mtk_evict.n + g_cps_evict.n;
    uint64_t tot_hot = (uint64_t)g_pso_evict.n + g_pso_hy_evict.n + g_pso_mtk_evict.n + g_cps_evict.n;
    uint64_t cap64 = cap;
    if (gpu_hot < cap64 && tot_hot < cap64 * 2) return;
    int hard = (gpu_hot >= cap64 * 2) || (tot_hot >= cap64 * 4);
    uint64_t now = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    if (!hard && g_pso_rot_last && now >= g_pso_rot_last && now - g_pso_rot_last < PSO_ROTATE_MIN_NS) return;
    g_pso_rot_last = now;
    pso_cache_rotate_all("watermark", 0);
}
// shader_load can return distinct objects for a prefetch and a warm task. The library key is
// immutable during a run; the selected entry (including entry_z) distinguishes depth variants.
// Both loaders use the library's default function constants. Never equate unnamed test/stub shaders.
static int warm_mesh_shader_equal(NvShader *a, NvShader *b) {
    if (a == b) return 1;
    return a && b && a->fn && b->fn && a->key[0] && !strcmp(a->key, b->key) &&
           a->stage == b->stage && a->ventry.length && [a->ventry isEqualToString:b->ventry] &&
           [a->fn.name isEqualToString:b->fn.name] && a->mesh_kind == b->mesh_kind &&
           a->mesh_threads == b->mesh_threads && a->mesh_payload == b->mesh_payload && a->mesh_notask == b->mesh_notask;
}
static void warm_claim(void) {
    if (!atomic_exchange_explicit(&g_warm_ready, 0, memory_order_acq_rel)) return;
    os_unfair_lock_lock(&g_warm_lock);
    NSArray<WarmItem *> *items = [g_warm_items copy];
    [g_warm_items removeAllObjects];
    os_unfair_lock_unlock(&g_warm_lock);
    for (WarmItem *item in items) {
        if (item->kind == 0) {
            if (!g_shcache) g_shcache = [NSMutableDictionary dictionary];
            if (!g_shcache[item->key]) { g_shcache[item->key] = item->shader; g_warm_claim_shaders++; }
        } else if (item->kind == 1 || item->kind == 3) {
            if (!g_shcache) g_shcache = [NSMutableDictionary dictionary];
            NvShader *vs = g_shcache[item->vs_key], *fs = item->fs_key.length ? g_shcache[item->fs_key] : nil;
            if (!vs) { vs = item->vs; g_shcache[item->vs_key] = vs; g_warm_claim_shaders++; }
            if (item->fs_key.length && !fs) { fs = item->fs; g_shcache[item->fs_key] = fs; g_warm_claim_shaders++; }
            if (item->kind == 3) {
                NvShader *ts = item->ts_key ? g_shcache[item->ts_key] : nil;
                if (item->ts_key && !ts) { ts = item->ts; g_shcache[item->ts_key] = ts; g_warm_claim_shaders++; }
                // Claim under the live objects, but only for the same library and selected entry.
                if (warm_mesh_shader_equal(vs, item->vs) && warm_mesh_shader_equal(fs, item->fs) && warm_mesh_shader_equal(ts, item->ts)) mtk_claim(&item->pso, ts, vs, fs, item->object, item->archived);
                else MLOG("native mesh prewarm: live shader variant differs, recompile if required (%s)", vs->key);
            } else {
                item->pso.vs = (__bridge void *)vs; item->pso.fs = (__bridge void *)fs;
                nvn_hmap *cache = item->pull ? &g_pso_hy : &g_pso;
                nvn_hmap *evict = item->pull ? &g_pso_hy_evict : &g_pso_evict;
                nvn_hmap *warm = item->pull ? &g_pso_hy_warm : &g_pso_warm;
                if (!pso_gen_peek(cache, warm, &item->pso)) { pso_gen_put(cache, evict, warm, &item->pso, item->object, item->archived); g_warm_claim_rps++; }
            }
        } else {
            NvShader *cs = g_shcache[item->key];
            if (!cs) { cs = item->shader; if (!g_shcache) g_shcache = [NSMutableDictionary dictionary]; g_shcache[item->key] = cs; g_warm_claim_shaders++; }
            cps_key key = {(__bridge const void *)cs, (uintptr_t)item->off, (item->off & FN_OFF_SB) ? 0xFFFFFFFFu : 0u};
            if (!pso_gen_peek(&g_cps, &g_cps_warm, &key)) { pso_gen_put(&g_cps, &g_cps_evict, &g_cps_warm, &key, item->object, item->archived); g_warm_claim_cps++; }
        }
    }
}
// Dedicated queues for program-creation library prefetch: separate from pp_bg_queue() (utility QoS pipeline compiles) so background compiles never stall shader library loading.
static dispatch_queue_t progpf_queue(void) {
    static dispatch_queue_t q[4]; static int n; static _Atomic unsigned rr; static dispatch_once_t once;
    dispatch_once(&once, ^{ int pc = 0; size_t sz = sizeof pc; if (sysctlbyname("hw.perflevel0.physicalcpu", &pc, &sz, NULL, 0) || pc < 2) pc = 2;
        n = pc / 2 > 4 ? 4 : pc / 2; if (n < 1) n = 1;
        for (int i = 0; i < n; i++) q[i] = dispatch_queue_create("dm.nvn.prog-prefetch", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INITIATED, 0)); });
    return q[atomic_fetch_add(&rr, 1) % (unsigned)n];
}
// A Mac development run can build a missing stage here while nvnProgramSetShaders still has the input bytes.
// A program's libraries are loaded in the background when the game makes the program (most of them while it loads a scene), and the next submission
// takes them (warm_claim) instead of its first draw loading each on the submit thread: in Donkey Kong Bananza a level's first frames loaded 3 to 7 libraries there, 20-90 ms
// with the drive idle and up to 4 s with it busy. A draw that comes before its library has loaded loads it itself, as before. DM_NVN_PREFETCH=0 turns it off
static _Atomic uint64_t g_progpf_loaded;
static _Atomic int g_progpf_on = -1;
// Default on only when shader libraries borrow reclaimable file mappings (macOS, or DM_MSL_LIB_COPY=0). When libraries
// are copied into malloc (iOS default, #2965), eager program-creation prefetch loads thousands of never-drawn shaders
// into permanent dirty memory (#3561); DM_NVN_PREFETCH=1/0 overrides explicitly.
static int prefetch_on(void) {
    int v = atomic_load_explicit(&g_progpf_on, memory_order_relaxed);
    if (v < 0) {
        const char *e = getenv("DM_NVN_PREFETCH");
        v = e && *e ? strcmp(e, "0") != 0 : lib_borrow();
        int expected = -1;
        if (atomic_compare_exchange_strong_explicit(&g_progpf_on, &expected, v, memory_order_relaxed, memory_order_relaxed)) {
            if (!v && !(e && *e))
                MLOG("shader prefetch at program creation: off while shader libraries are copied into memory (DM_NVN_PREFETCH=1 turns it on)");
        } else {
            v = expected;
        }
    }
    return v;
}
void mtl_prog_prefetch(const prog_t *cp) {
    prog_t *p = (prog_t *)cp;
    if (!g_dev) return;
    int prefetch = prefetch_on();
    shader_live_configure();
    if (!prefetch && !shader_live_active()) return;
    shmap_read_once();   // the map only: the prewarm starts on the submit thread (shmap_load)
    int zero = program_depth_zero(p);
    for (unsigned i = 0; i < p->nstage; i++) {
        uint8_t md[8]; if (!prog_key(p, i, md)) MDIE("program stage %u has no shader key", i);
        NSString *k = [NSString stringWithFormat:@"%02x%02x%02x%02x%02x%02x%02x%02x", md[0], md[1], md[2], md[3], md[4], md[5], md[6], md[7]];
        NSString *stage = shader_stage(k);
        if (!stage && shader_live_active() && !builtin_has(k.UTF8String)) {
            shader_live_compile(k, &p->sd[i]);
            stage = shader_stage(k);
        }
        if (!prefetch) continue;
        int st = stage ? stage_of(stage) : -1;
        if (st < 0) continue;   // not in the package: a built-in kernel (prog_get)
        uint32_t gen = atomic_load(&g_depth_dev_gen);
        NSString *pc = [k stringByAppendingString:@"_b"], *ck = shcache_key(pc, st, zero);
        if (!progpf_first(ck)) continue;
        dispatch_async(progpf_queue(), ^{ @autoreleasepool {
            NvShader *sh = shader_load_z(pc, st, 0, zero, gen);
            if (sh && st == 0 && sh->has_pull && !sh->layer_out && hybrid_on()) pull_load(sh);   // its pulling entry too, as the prewarm does (warm_shader)
            if (!sh) return;
            WarmItem *item = [WarmItem new]; item->kind = 0; item->key = ck; item->shader = sh; warm_enqueue(item);
            if (!g_progpf_loaded++) MLOG("shader prefetch at program creation: first library %s loaded in the background (DM_NVN_PREFETCH=0 turns it off)", pc.UTF8String);
        } });
    }
}
// Dispatches share the open copy encoder (a Metal 4 compute encoder) with the copies and dispatches around them, each ordered after everything the encoder already holds by a barrier inside it,
// as a texture copy is (blit). An encoder of their own, with full queue barriers on both sides, cost the GPU a drain per dispatch: Hyrule Warriors: Age of Calamity's battles after the first cutscene
// run about 1,060 small dispatches a frame, and the Mac GPU went from 6.7 to 16 ms a frame at the same draws, the iPhone's from 15 to about 50 (17 fps).
static id<MTL4ComputeCommandEncoder> dispatch_enc(void) {
    id<MTL4ComputeCommandEncoder> e = blit_open();
    if (g_blit_ops) blit_barrier();
    g_bw_lo[0] = 0; g_bw_hi[0] = ~0ull; g_bw_n = 1; g_br_n = 0; g_blit_ops = 1;   // recorded as "everything written": the next copy or dispatch gets a barrier
    if (!g_blit_ct) { [e setArgumentTable:g_ct]; g_blit_ct = 1; }
    args_dirty_all();
    return e;
}
// DM_CTL bufsnap (hle_hid.c): guest memory as the GPU leaves it right after the next dispatch of a shader, copied in the same encoder behind a barrier and saved when the
// submission completes. A read of guest memory at some later moment sees what later work of the frame, or the next frame's clear, left there (PRAGMATA's culling chain)
static pthread_mutex_t g_bs_mu = PTHREAD_MUTEX_INITIALIZER; static char g_bs_key[32], g_bs_path[512]; static uint64_t g_bs_addr; static size_t g_bs_n; static int g_bs_on;
void dm_gfx_bufsnap(const char *key, uint64_t a, size_t n, const char *path) {
    pthread_mutex_lock(&g_bs_mu); snprintf(g_bs_key, sizeof g_bs_key, "%s", key); snprintf(g_bs_path, sizeof g_bs_path, "%s", path); g_bs_addr = a; g_bs_n = n; g_bs_on = 1; pthread_mutex_unlock(&g_bs_mu);
    MLOG("DM_CTL: bufsnap of %#llx + %zu bytes after the next dispatch of %s → %s", (unsigned long long)a, n, key, path);
}
static void bufsnap_after(NvShader *cs, id ce) {
    if (!g_bs_on) return;
    pthread_mutex_lock(&g_bs_mu);
    if (!g_bs_on || strncmp(cs->key, g_bs_key, strlen(g_bs_key))) { pthread_mutex_unlock(&g_bs_mu); return; }
    uint64_t a = g_bs_addr; size_t n = g_bs_n; NSString *path = @(g_bs_path); g_bs_on = 0; pthread_mutex_unlock(&g_bs_mu);
    void *mb; uint64_t mo;
    if (!n || !mtl_addr(a, n, &mb, &mo)) { MLOG("[RED] bufsnap: %#llx + %zu bytes is in no memory pool", (unsigned long long)a, n); return; }
    id<MTLBuffer> dst = [g_dev newBufferWithLength:n options:MTLResourceStorageModeShared];
    if (!dst) { MLOG("[RED] bufsnap: no buffer of %zu bytes", n); return; }
    res_add(dst); res_commit();
    [(id<MTL4ComputeCommandEncoder>)ce barrierAfterEncoderStages:MTLStageDispatch | MTLStageBlit beforeEncoderStages:MTLStageDispatch | MTLStageBlit visibilityOptions:blit_vis()];
    [(id<MTL4ComputeCommandEncoder>)ce copyFromBuffer:(__bridge id<MTLBuffer>)mb sourceOffset:mo toBuffer:dst destinationOffset:0 size:n];
    g_bw_lo[0] = 0; g_bw_hi[0] = ~0ull; g_bw_n = 1; g_br_n = 0; g_blit_ops = 1;   // recorded as "everything written", as blit() does: the next copy or dispatch is ordered after it (a dispatch ordered by the game's barriers would otherwise overwrite what the copy still reads)
    NSString *key = @(cs->key);
    [g_commit_blocks addObject:^{
        BOOL ok = [[NSData dataWithBytes:dst.contents length:n] writeToFile:path atomically:NO];
        res_remove(dst);   // only this snapshot owns the buffer; submission completion commits the removal if idle
        MLOG("bufsnap after %s: %zu bytes %s %s", key.UTF8String, n, ok ? "saved to" : "could not be written to", path.UTF8String);
    }];
}
// Compute dispatches are ordered by the game's own barriers, as NVN orders them (DM_NVN_DISPATCH_BARRIER=full: each after everything before it in its encoder, as before; game, the
// default; ab alternates the two with the DM_AB phases, for measurement). NVN makes a dispatch's writes visible to later work when the game asks with nvnCommandBufferBarrier; the full
// order made the GPU run every dispatch of an encoder one at a time. Kirby Air Riders' particle systems are about 230 dispatches a frame in one encoder: 6.6-9.8 ms of GPU time at
// about 30 us each, 0.4-1.2 ms ordered by the game's barriers, 0.15 ms with no barrier at all (measured with the copy encoder's barriers removed, which also drops the ones the game asked for, and faults). Their
// memory ranges cannot replace the game's barriers: the systems share the buffers they write, and 91 % of the dispatches met an earlier one's range. A dispatch gets a barrier when the
// game issued one since the dispatch before it, when it reads a range a copy wrote or writes one a copy read or wrote since the last barrier (uniform updates, uploads: the host's own
// order), or when its sets are full; what it writes and reads is kept apart from the copies' sets (g_dw, g_dr), so that later copies are ordered after it and later dispatches are not.
// A dispatch with a binding whose reach is no range (an image, a buffer texture, a handle in a uniform slot, global memory traced to no storage buffer) keeps the full order on both
// sides, as do the host's own dispatches (dispatch_enc). The driver's own segments are no guest memory. A draw pass ends the copy encoder and begins with its own barrier
static int dbar_game(void) {
    static int v = -1;
    if (v < 0) { const char *e = getenv("DM_NVN_DISPATCH_BARRIER"); v = e && !strncmp(e, "ab", 2) ? sw_mode("DM_NVN_DISPATCH_BARRIER", 0) : !(e && !strcmp(e, "full"));
        if (!v) MLOG("DM_NVN_DISPATCH_BARRIER=full: every compute dispatch is ordered after everything before it in its encoder (diagnostic)"); }
    return sw_on(v);
}
static geo_access cs_access_of(NvShader *sh, uint64_t ind) {   // the guest memory a dispatch reads and writes through its bindings and its indirect record; unknown when a binding's reach is no range
    geo_access a = {0};
    if (ind) geo_access_add(&a, ind, 12, 0);
    for (int i = 0; i < sh->rf.nb && !a.unknown_read && !a.unknown_write; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        switch (b->kind) {
        case NVN_RB_CBUF: case NVN_RB_UBOP: case NVN_RB_SBUFP: {
            if (b->reg >= 16) { a.unknown_write = 1; break; }
            const p_bind_buf *u = b->kind == NVN_RB_SBUFP ? &S.ssbo[5][b->reg] : &S.ubo[5][b->reg];
            geo_access_add(&a, u->addr, b->kind == NVN_RB_CBUF ? cb_len(sh, b->reg, u->size) : u->size, b->kind == NVN_RB_SBUFP && b->rw && !(sh->sb_ro >> b->reg & 1));
            break; }
        case NVN_RB_SUPPORT: case NVN_RB_C1: case NVN_RB_DRV0: case NVN_RB_DRV2: case NVN_RB_CBSIZE: case NVN_RB_TBIAS: case NVN_RB_SBLEN:
        case NVN_RB_BORDER: case NVN_RB_SAMP: case NVN_RB_SAMPT: break;
        default: a.unknown_write = 1;
        }
    }
    return a;
}
// NVN barriers order guest dispatches. Without known ranges, treat the
// dispatch as reading and writing all memory for the host's copies, in both
// directions. The diagnostic override restores the former full ordering.
static int dbar_unknown_game(void) {
    static int mode = -1;
    if (mode < 0) mode = sw_mode("DM_NVN_DISPATCH_RANGELESS", 1);
    return sw_on(mode);
}
static uint64_t g_dbar_game, g_dbar_copy, g_dbar_unknown, g_dbar_free, g_dbar_ufree;
void mtl_dispatch_barrier_stats(uint64_t *game, uint64_t *copy, uint64_t *unknown, uint64_t *none) {   // the periodic [nvn] line (hle_nvn.c)
    *game = g_dbar_game; *copy = g_dbar_copy; *unknown = g_dbar_unknown; *none = g_dbar_free + g_dbar_ufree; }
static id<MTL4ComputeCommandEncoder> dispatch_enc_cs(NvShader *cs, uint64_t ind) {
    if (!dbar_game()) { g_dsp_game_bar = 0; return dispatch_enc(); }
    geo_access a = cs_access_of(cs, ind);
    int unknown = a.unknown_read || a.unknown_write;
    if (unknown && !dbar_unknown_game()) { g_dbar_unknown++; g_dsp_game_bar = 0; return dispatch_enc(); }
    if (unknown) {
        id<MTL4ComputeCommandEncoder> e = blit_open();
        if (g_blit_ops && (g_dsp_game_bar || g_bw_n || g_br_n)) { g_dbar_unknown++; blit_barrier(); } else g_dbar_ufree++;   // after the game's barrier or a copy: as before
        g_dsp_game_bar = 0;
        g_dw_lo[0] = 0; g_dw_hi[0] = ~0ull; g_dw_n = 1; g_dr_lo[0] = 0; g_dr_hi[0] = ~0ull; g_dr_n = 1;   // read and written everything, for the copies after it (blit_buf, blit)
        g_blit_ops++;
        if (!g_blit_ct) { [e setArgumentTable:g_ct]; g_blit_ct = 1; }
        return e;
    }
    id<MTL4ComputeCommandEncoder> e = blit_open();
    int copy = g_dr_n + a.n > DW_MAX || g_dw_n + a.n > DW_MAX;
    for (int i = 0; i < a.n && !copy; i++) copy = bw_hit(a.r[i].lo, a.r[i].hi) || (a.r[i].write && br_hit(a.r[i].lo, a.r[i].hi));
    if (g_blit_ops && (g_dsp_game_bar || copy)) { if (g_dsp_game_bar) g_dbar_game++; else g_dbar_copy++; blit_barrier(); } else g_dbar_free++;
    g_dsp_game_bar = 0;
    for (int i = 0; i < a.n; i++) {   // a range already in its set is not added again: the systems share their tables
        uint64_t *lo = a.r[i].write ? g_dw_lo : g_dr_lo, *hi = a.r[i].write ? g_dw_hi : g_dr_hi; int *n = a.r[i].write ? &g_dw_n : &g_dr_n, have = 0;
        for (int k = 0; k < *n && !have; k++) have = lo[k] == a.r[i].lo && hi[k] == a.r[i].hi;
        if (!have) { lo[*n] = a.r[i].lo; hi[(*n)++] = a.r[i].hi; }
    }
    g_blit_ops++;
    if (!g_blit_ct) { [e setArgumentTable:g_ct]; g_blit_ct = 1; }
    return e;
}
// GPU-only compute containment (#2664), with one abort word per submission and one hit record per kernel in it. Reading the hit record in post_run (POST_LOOP_HIT) runs before
// post_complete raises g_done, so DM_NVN_FAST_WAKE cannot recycle and overwrite the arena slot before the hit is checked. The hit records are separate from the shared abort: a
// kernel shortened by another's runaway must not be blamed. A recorded site is the lowest numbered site that exhausted its function budget, not proof that this loop caused the original bug.
static void loop_hit_complete(void *shader, const volatile uint32_t *slot, uint64_t fence) {
    NvShader *cs = CFBridgingRelease(shader);
    uint32_t site = *slot;
    if (site != UINT32_MAX && !atomic_exchange(&cs->loop_reported, 1))
        MLOG("[RED] loop cap hit: submission %llu, kernel %s, loop site %u (loop_sites in its reflection; cause open)",
             (unsigned long long)fence, cs->key, site);
}
static uint64_t loop_state(NvShader *cs) {
    if (!cs->rf.loop_sites) return 0;
    static uint64_t sub, abort_gpu;
    uint64_t fence = atomic_load(&g_fence) + 1;
    if (sub != fence) {
        __unsafe_unretained id<MTLBuffer> ab = nil; arena_at at = arena_take_u(4, &ab);
        *(uint32_t *)at.cpu = 0;
        abort_gpu = at.gpu; sub = fence;
    }
    if (cs->loop_sub != fence) {
        __unsafe_unretained id<MTLBuffer> b = nil; arena_at at = arena_take_u(DMSH_LOOP_BYTES, &b);
        uint32_t hit = UINT32_MAX;
        memcpy(at.cpu, &abort_gpu, sizeof abort_gpu); memcpy(at.cpu + DMSH_LOOP_HIT, &hit, sizeof hit);
        if (!cs->loop_sub) MLOG("compute loop containment: kernel %s, %u loop sites (including helpers)", cs->key, cs->rf.loop_sites);
        cs->loop_sub = fence; cs->loop_gpu = at.gpu;
        post((post_op){.kind = POST_LOOP_HIT, .val = (volatile uint32_t *)(at.cpu + DMSH_LOOP_HIT), .vis = (void *)CFBridgingRetain(cs)});
    }
    return cs->loop_gpu;
}
enum { CPS_DIED_RETRY_MAX = 3 };
static id<MTLComputePipelineState> dispatch_pso(NvShader *cs) {
    int off = cps_off(cs, border_need(cs, 5), cs->rf.tex_pool && !cs->rf.img_pool_rw && pool_mark_off(), sbuf_sparse_need_sh(cs, 5));
    uint32_t sb = cps_sb_mask(cs);
    cps_key k = {(__bridge const void *)cs, (uintptr_t)off, sb};
    id<MTLComputePipelineState> ps = (__bridge id<MTLComputePipelineState>)pso_gen_get(&g_cps, &g_cps_evict, &g_cps_warm, &k);
    if (!ps) {
        if (cs->cps_failed) return nil;   // asked again at every dispatch, Mario Kart World's refused shaders took 3,138 pipeline builds in 60 s
        NSError *e = nil; uint64_t bt = bp_now(); int archived = 0; ps = cps_new_b_sb(cs->fn, off, sb, &e, &archived);
        g_bp_pso_n++; g_bp_pso_ns += bp_now() - bt;
        if (!ps) {
            int interrupted = err_compiler_died(e);
            int retry = interrupted && ++cs->cps_died_retries < CPS_DIED_RETRY_MAX;
            if (!retry) cs->cps_failed = 1;
            MLOG("[RED] failed to create compute pipeline for %s: %s (%s)", cs->key, e.localizedDescription.UTF8String,
                 retry ? "this dispatch is skipped, a later dispatch can retry"
                       : interrupted ? "compiler service died repeatedly, its dispatches are skipped" : "its dispatches are skipped");
            return nil;
        }
        cs->cps_died_retries = 0;
        // A pipeline's thread limit falls with the kernel's registers on the M1 and M2 (dmsh_rewrite.py max_threads); a dispatch of the shader's local size past it runs no invocation
        NSUInteger want = (NSUInteger)MAX(cs->rf.tg[0], 1) * MAX(cs->rf.tg[1], 1) * MAX(cs->rf.tg[2], 1);
        if (!cs->builtin && cs->rf.tg[0] && want > ps.maxTotalThreadsPerThreadgroup) {
            cs->cps_failed = 1;
            MLOG("[RED] compute pipeline for %s allows %lu threads a threadgroup, its local size %ux%ux%u needs %lu (its dispatches are skipped)", cs->key,
                 (unsigned long)ps.maxTotalThreadsPerThreadgroup, cs->rf.tg[0], cs->rf.tg[1], cs->rf.tg[2], (unsigned long)want);
            return nil;
        }
        pso_record("C\t%s\n", cs->key);
        if (cs->key[0]) pso_user_record("C\t%s\n", cs->key);
        pso_gen_put(&g_cps, &g_cps_evict, &g_cps_warm, &k, ps, archived);
    }
    return ps;
}
// An empty direct grid invokes no shader and changes no resources. Metal
// rejects it; indirect counts belong to the GPU and are left untouched.
static int dispatch_empty(const p_dispatch *dp) { return !dp->ind && (!dp->x || !dp->y || !dp->z); }
static void dispatch_(const p_dispatch *dp) {
    if (dispatch_empty(dp)) return;
    g_wr_epoch++; g_mdx_epoch++;
    if (!S.cprog) { RED_ONCE(27, "no program bound before the dispatch"); return; }
    // DispatchComputeIndirect: the group counts {x, y, z} at ind (MTLDispatchThreadgroupsIndirectArguments) are usually written by the GPU earlier in the frame; Metal reads them when the dispatch runs
    void *ib = NULL; uint64_t io = 0, ig = 0;
    if (dp->ind && !mtl_gpu_addr(dp->ind, 12, &ib, &io, &ig)) { RED_ONCE(94, "indirect dispatch skipped: argument address %#llx is in no memory pool", (unsigned long long)dp->ind); return; }
    if (dp->ind) { static int once; if (!once++) MLOG("indirect dispatch: first time (the GPU reads the threadgroup counts from %#llx)", (unsigned long long)dp->ind); }
    NvProg *pr = prog_get(S.cprog);
    NvShader *cs = pr->sh[5];
    if (!cs) { RED_ONCE(28, "the dispatched program has no compute shader (or it is not mapped)"); return; }
    if (dp->ind) ind_fly_put(cs->key, dp->ind, io, ib);
    if (passdump()) { uint32_t n[3] = {0, 0, 0}; if (dp->ind && nvn_host_readable(dp->ind, 12)) memcpy(n, (const void *)(uintptr_t)dp->ind, 12);
        PD("g %llu dispatch %s %ux%ux%u indirect=%#llx (now %u %u %u)", g_stat_pass, cs->key, dp->x, dp->y, dp->z, (unsigned long long)dp->ind, n[0], n[1], n[2]); }
    int ndve = cs->builtin ? -1 : ndve_dispatch_index(cs);
    id<MTLComputePipelineState> ps = nil;
    if (ndve < 0 && !(ps = dispatch_pso(cs))) return;
    if (cs->builtin) {   // Built-in compute kernel: n = uniform buffer 0, src = storage buffer 0, dst = storage buffer 1
        const p_bind_buf *u = &S.ubo[5][0], *a0 = &S.ssbo[5][0], *a1 = &S.ssbo[5][1];
        void *ub, *sb, *db; uint64_t uo, so, dof;
        if (!mtl_addr(u->addr, 4, &ub, &uo) || !mtl_addr(a0->addr, 8, &sb, &so) || !mtl_addr(a1->addr, 8, &db, &dof)) { RED_ONCE(30, "embedded compute kernel %s does not have all its buffers bound", cs->builtin); return; }
        if (!cs->logged++) {
            module_t *m = module_of((void *)dp->caller);
            MLOG("embedded compute kernel %s first dispatch: call site %s+%#llx, threadgroups %dx%dx%d, element count (current CPU-side value) %u", cs->builtin, m ? m->name : "?",
                 m ? (unsigned long long)(dp->caller - (uint64_t)m->base) : (unsigned long long)dp->caller, dp->x, dp->y, dp->z, *(uint32_t *)u->addr);
        }
        if (g_nlc) lc_land();
        if (g_nrtmd) rt_mirror_drain();
        rp_end(); enc_close_blit();
        args_dirty_all();
        id<MTL4ComputeCommandEncoder> ce = enc_c_begin();
        enc_c_pso(ce, ps);
        enc_c_args(ce, ((__bridge id<MTLBuffer>)ub).gpuAddress + uo, 0); enc_c_args(ce, ((__bridge id<MTLBuffer>)sb).gpuAddress + so, 1); enc_c_args(ce, ((__bridge id<MTLBuffer>)db).gpuAddress + dof, 2);   // Built-in compute kernel: cold path, take the addresses directly
        if (dp->ind) enc_c_dispatch_indirect(ce, ig, MTLSizeMake(32, 1, 1)); else enc_c_dispatch(ce, MTLSizeMake(dp->x, dp->y, dp->z), MTLSizeMake(32, 1, 1));
        enc_c_end(ce);
        return;
    }
    const uint16_t *tg = cs->rf.tg;
    if (!tg[0]) { RED_ONCE(29, "compute shader lacks threadgroup size reflection"); return; }
    // A store the shader makes on its very first invocation only, before the others run on the Switch: the build takes it out of the shader (dmsh_rewrite.py first_store), as Apple's GPUs start workgroups in no order
    if (dp->ind || (dp->x && dp->y && dp->z)) for (int i = 0; i < cs->rf.nfirst; i++)
        storage_initial_store(&S.ssbo[5][cs->rf.first[i].reg], cs->rf.first[i].word, cs->rf.first[i].value);
    if (g_nubd && ubd_conflict_cs(cs, dp->ind)) { g_ubd_conflicts++; ubd_land(); }   // see ubd_conflict_cs
    if (__builtin_expect(g_nrtmd != 0, 0) && rtmd_conflict_cs(cs, dp->ind)) rt_mirror_drain();
    if (g_enc) rp_end();
    else {
        int pend = R.clear_d || R.clear_s; for (int i = 0; i < 8; i++) pend |= R.clear_c[i];
        if (pend) { if (g_cb) lc_push(); else rp_flush(); }
    }
    if (g_nlc) {
        if (ndve >= 0 || (up_mfx_wanted(cs) && !dp->ind && sw_on(g_up_mfx_mode))) lc_land();
        else lc_resolve_stage(cs, 5);
    }
    if (__builtin_expect(g_nbcp != 0, 0) && bcp_conflict_cs(cs, dp->ind)) bcp_flush();
    ua_prepare_shader(cs, 5);
    image_prepare(pr, 0x20);
    // NDVE needs the prepared bindings and sees the whole sequence even when a translated pipeline is unavailable.
    if (ndve >= 0) { if (g_nbcp) bcp_flush(); if (ndve_engine_dispatch(cs, ndve)) return; }
    if (!ps && !(ps = dispatch_pso(cs))) return;
    if (up_mfx_wanted(cs) && !dp->ind && sw_on(g_up_mfx_mode)) { if (g_nbcp) bcp_flush(); if (up_mfx_encode(cs)) return; }   // the game's upscaler, drawn by MetalFX instead (DM_UPSCALER=metalfx, or ab in its DM_AB phases)
    // Threadgroup memory past Metal's 32 KB, in a device buffer (dmsh_rewrite.py tg_spill): a slice for every workgroup of the grid. An indirect dispatch's grid is in GPU memory, written earlier
    // in the frame: the replay waits for the GPU (as an indirect-count multi-draw does, mdi_wait) and reads it. Mario Kart World's spilled dispatches are all direct, of 1 to 3 workgroups
    uint64_t tg_groups = 0;
    if (cs->rf.tg_spill) {
        uint32_t n[3] = {(uint32_t)dp->x, (uint32_t)dp->y, (uint32_t)dp->z};
        if (dp->ind) {
            mdi_wait();
            if (!nvn_host_readable(dp->ind, 12)) { RED_ONCE(161, "indirect dispatch of %s with threadgroup memory in a device buffer: its counts at %#llx are in an unmapped page of a sparse pool; skipped", cs->key, (unsigned long long)dp->ind); return; }
            memcpy(n, (const void *)(uintptr_t)dp->ind, 12);
            static int once; if (!once++) MLOG("compute shader %s: indirect dispatch with threadgroup memory in a device buffer; the replay waits for the GPU to read its %ux%ux%u workgroups", cs->key, n[0], n[1], n[2]);
        }
        tg_groups = MAX((uint64_t)n[0] * n[1] * n[2], 1ull);
        if (tg_groups > (g_dev.maxBufferLength - (4u << 20)) / cs->rf.tg_spill) { RED_ONCE(162, "dispatch of %s: %llu workgroups of %u bytes of threadgroup memory exceed Metal's largest buffer; skipped", cs->key, (unsigned long long)tg_groups, cs->rf.tg_spill); return; }
    }
    g_dispatch_dim[0] = (uint32_t)dp->x; g_dispatch_dim[1] = (uint32_t)dp->y; g_dispatch_dim[2] = (uint32_t)dp->z;   // read back by the driver segment c0 (encode_args_)
    g_dispatch_ind = dp->ind != 0;
    g_c0_dim_buf = nil;
    // A sampled format view may upgrade its texture and copy its pixels. Prepare the compute table before dispatch_enc's copy-to-dispatch barrier,
    // so any upgrade copy lands before the barrier instead of racing the dispatch (#1743).
    if (__builtin_expect(big_or_vspan_pending(), 0)) {
        uint64_t pgen0 = pool_gen_cur();
        big_prepare_shader(cs, 5);
        if (dp->ind && pool_gen_cur() != pgen0) {
            if (!mtl_gpu_addr(dp->ind, 12, &ib, &io, &ig)) { RED_ONCE(94, "indirect dispatch skipped: argument address %#llx is in no memory pool", (unsigned long long)dp->ind); return; }
            ind_fly_put(cs->key, dp->ind, io, ib);
        }
    }
    if (__builtin_expect(!pr->cs_ro_pub && S.cprog->serial, 0)) cs_ro_publish(S.cprog->serial, pr);
    g_sb_flip = 0;
    ub_padded_prepare_sh(cs, 5, 1);
    encode_args(nil, cs, 5, 0);
    if (__builtin_expect(g_sb_flip, 0)) { g_sb_flip = 0; if (!cs->builtin && !(ps = dispatch_pso(cs))) return; }   // sb_note turned its length-table tests on: refetch the checked pipeline
    id<MTL4ComputeCommandEncoder> ce = dispatch_enc_cs(cs, dp->ind);
    if (__builtin_expect(cs->rf.has_as && g_as_dirty, 0)) { as_barrier(); g_as_dirty = 0; }
    enc_c_pso(ce, ps);
    if (cs->rf.loop_sites) enc_c_args(ce, loop_state(cs), DMSH_LOOP_SLOT);
    if (tg_groups) {
        __strong id<MTLBuffer> tb = nil; size_t to = arena_alloc((size_t)(tg_groups * cs->rf.tg_spill), &tb);
        enc_c_args(ce, tb.gpuAddress + to, DMSH_TG_SLOT);
        static int once; if (!once++) MLOG("compute shader %s: %u bytes of threadgroup memory a workgroup, past Metal's %d, from a device buffer (first dispatch %llu workgroups)", cs->key, cs->rf.tg_spill, DMSH_TG_MAX, (unsigned long long)tg_groups);
    }
    if (dp->ind) {   // The shader reads the group counts from c0 + 0x200: copy the GPU-written ones there first (Metal 4 orders nothing inside an encoder without a barrier)
        if (g_c0_dim_buf) { [ce copyFromBuffer:(__bridge id<MTLBuffer>)ib sourceOffset:io toBuffer:g_c0_dim_buf destinationOffset:g_c0_dim_off size:12];
            if (dm_sdk_ounce()) [ce copyFromBuffer:(__bridge id<MTLBuffer>)ib sourceOffset:io toBuffer:g_c0_dim_buf destinationOffset:g_c0_dim_off - DMSH_C0_DISPATCH + DMSH_C0_DISPATCH_NVN2 size:12];
            [ce barrierAfterEncoderStages:MTLStageBlit beforeEncoderStages:MTLStageDispatch visibilityOptions:resource_vis()]; }
        enc_c_dispatch_indirect(ce, ig, MTLSizeMake(tg[0], tg[1], tg[2]));
    } else enc_c_dispatch(ce, MTLSizeMake(dp->x, dp->y, dp->z), MTLSizeMake(tg[0], tg[1], tg[2]));
    bufsnap_after(cs, ce);
    bcp_stage_commit();
}
// Image stores into a side of a compressed-alias pair (image_prepare noted them) stay coalesced in g_bcp_pend across consecutive dispatches writing the same atlas,
// and flush lazily before any reader, other-side writer, render pass, copy, clear, or submission boundary observes the pair (bcp_conflict_cs / rp_begin_ex_ / sub_quiesce_encoders).
static void dispatch(const p_dispatch *dp) {
    bcp_stage_frame bcp_f = bcp_stage_push();
    dispatch_(dp);
    bcp_stage_pop(bcp_f);
    if (g_enc && !dispatch_empty(dp)) rp_end();   // one skipped for an error ends the pass too, matching pass_unused_load_mask
    if (g_nua_pend && !g_enc) ua_flush(0);
}
// GPU: texture -> buffer (row stride taken from SetCopyRowStride, layer stride from SetCopyImageStride, 0 = tightly packed)
// A copy at a level the host texture lacks (more levels declared than its size holds, tex_desc) is skipped: Metal does not check the level of a blit
static int tex_level_ok(id<MTLTexture> t, NSUInteger level, const char *what) {
    if (level < t.mipmapLevelCount) return 1;
    RED_ONCE(116, "%s at level %lu of a texture with %lu levels: skipped (first case)", what, (unsigned long)level, (unsigned long)t.mipmapLevelCount);
    return 0;
}
// The RGB565 family's red / blue exchange (rb_packed_shift) on the GPU, for copies between guest memory and a host texture: the copy runs on the GPU timeline, after GPU writes earlier in the
// submission, so its bytes can only be converted there. wb bytes of each of rows rows in nz images, from src (row / img apart) to dst (drow / dimg apart); src == dst converts in place.
// Dispatched in the copy encoder, ordered by its barriers (dispatch_enc)
static int rb_swap_gpu(uint64_t src, size_t row, size_t img, uint64_t dst, size_t drow, size_t dimg, size_t wb, size_t rows, size_t nz, int shift) {
    static id<MTLComputePipelineState> ps; static int failed;
    if (failed) return 0;
    if (!ps) {
        NSError *e = nil; id<MTLLibrary> lib = host_lib("rb_swap", &e);
        id<MTLFunction> fn = [lib newFunctionWithName:@"rb_swap"];
        ps = fn ? dev_cps(fn, &e) : nil;
        if (!ps) { failed = 1; MLOG("[RED] cannot create the red / blue exchange for RGB565-family copies: %s", e.localizedDescription.UTF8String); return 0; }
    }
    id<MTLBuffer> pb; size_t po = arena_alloc(48, &pb);
    struct { uint64_t s, d; uint32_t w, h, row, img, drow, dimg, shift; } *p = (void *)((uint8_t *)pb.contents + po);
    *p = (typeof(*p)){src, dst, (uint32_t)(wb / 2), (uint32_t)rows, (uint32_t)row, (uint32_t)img, (uint32_t)drow, (uint32_t)dimg, (uint32_t)shift};
    id<MTL4ComputeCommandEncoder> e = dispatch_enc();
    at_addr(g_ct, pb.gpuAddress + po, 0, "row swap table slot", 0); enc_c_pso(e, ps);
    enc_c_dispatch(e, MTLSizeMake((wb / 2 + 63) / 64, rows, nz), MTLSizeMake(64, 1, 1));
    static int once; if (!once++) MLOG("RGB565-family copy between guest memory and a host texture: red and blue exchanged on the GPU (first case %zux%zux%zu texels)", wb / 2, rows, nz);
    return 1;
}
// Three-component (RGB8 / RGB16 / RGB32) expansion (pack == 0: 3 → 4, alpha = one) and packing (pack == 1: 4 → 3) on the GPU,
// ordered on the GPU timeline with buffer ↔ texture copies (dm/gfx/msl/rgb3_conv.metal).
static int rgb3_conv_gpu(int pack, uint64_t src, size_t srow, size_t simg, uint64_t dst, size_t drow, size_t dimg, uint32_t w, uint32_t h, uint32_t nz, uint32_t comp, uint32_t one) {
    static id<MTLComputePipelineState> ps[2]; static int failed[2];
    if (failed[pack]) return 0;
    if (!ps[pack]) {
        NSError *e = nil; id<MTLLibrary> lib = host_lib("rgb3_conv", &e);
        id<MTLFunction> fn = [lib newFunctionWithName:pack ? @"rgb3_pack" : @"rgb3_expand"];
        ps[pack] = fn ? dev_cps(fn, &e) : nil;
        if (!ps[pack]) { failed[pack] = 1; MLOG("[RED] cannot create the three-component %s pipeline: %s", pack ? "pack" : "expand", e.localizedDescription.UTF8String); return 0; }
    }
    id<MTLBuffer> pb; size_t po = arena_alloc(64, &pb);
    struct { uint64_t s, d, srow, simg, drow, dimg; uint32_t w, h, comp, one; } *p = (void *)((uint8_t *)pb.contents + po);
    *p = (typeof(*p)){src, dst, (uint64_t)srow, (uint64_t)simg, (uint64_t)drow, (uint64_t)dimg, w, h, comp, one};
    id<MTL4ComputeCommandEncoder> e = dispatch_enc();
    at_addr(g_ct, pb.gpuAddress + po, 0, "rgb3 conv table slot", 0); enc_c_pso(e, ps[pack]);
    enc_c_dispatch(e, MTLSizeMake((w + 63u) / 64u, h, nz), MTLSizeMake(64, 1, 1));
    static int once[2]; if (!once[pack]++) MLOG("three-component %s on the GPU (first case %ux%ux%u texels, %u B/comp)", pack ? "texture→buffer pack" : "buffer→texture expand", w, h, nz, comp);
    return 1;
}
// Metal requires buffer<->texture copy offsets, row strides, and (for multi-slice / 3D copies) image strides to be multiples of the texture's pixel or compressed-block byte size;
// Apple Silicon hardware silently truncates misaligned offsets/strides and Metal API validation aborts. NVN accepts arbitrary linear byte offsets and strides (A Hat in Time uploads
// a 256x256 BC1 splash from +2 mod 8, issue #3514). Stage misaligned copies through a 256-byte-aligned frame-arena slot on the GPU so command order is preserved.
static size_t copy_buf_align(id<MTLTexture> t, int bpb) {
    size_t a = mtl_pf_block_bytes(t.pixelFormat);
    if (a) return a;
    if (t.pixelFormat == MTLPixelFormatDepth16Unorm) return 2;
    if (t.pixelFormat == MTLPixelFormatDepth32Float) return 4;
    if (t.pixelFormat == MTLPixelFormatStencil8) return 1;
    return bpb > 0 ? (size_t)bpb : 0;
}
// Whether a copy into or out of this host texture crosses between the guest's order and Metal's for the RGB565 family: the red bit position (rb_packed_shift), 0 for other formats and for a
// texture on a pool's buffer, which holds the guest's bits (linear and buffer textures)
static int rb_copy_shift(const tex_t *t, id<MTLTexture> mt) { return mt.buffer ? 0 : rb_packed_shift(t->d.format); }
// The host depth/stencil substitute has separate float and stencil planes.
static void copy_d24s8_to_buffer(id<MTLTexture> t, uint64_t serial, const NVNcopyRegion *r, unsigned level,
                                 unsigned layer, unsigned slices, id<MTLBuffer> dst, size_t offset, size_t row,
                                 size_t image) {
    size_t width = r->width, height = r->height;
    if (row < width * 4 || row > UINT32_MAX || image > UINT32_MAX ||
        image < (height - 1) * row + width * 4 ||
        layer + (uint64_t)slices > t.arrayLength * (t.textureType == MTLTextureTypeCube ||
                                                     t.textureType == MTLTextureTypeCubeArray ? 6u : 1u)) {
        MLOG("[RED] invalid D24S8 texture-to-buffer layout");
        return;
    }

    static id<MTLComputePipelineState> pipeline;
    if (!pipeline) {
        NSError *error = nil;
        id<MTLFunction> fn = [host_lib("pack_d24s8", &error) newFunctionWithName:@"pack_d24s8"];
        pipeline = fn ? dev_cps(fn, &error) : nil;
        if (!pipeline) {
            MLOG("[RED] cannot create D24S8 copy packer: %s", error.localizedDescription.UTF8String);
            return;
        }
    }

    // The submission arena keeps both planes and the arguments resident through GPU completion.
    size_t depth_row = (width * 4 + 255) & ~(size_t)255;
    size_t stencil_row = (width + 255) & ~(size_t)255;
    size_t depth_image = depth_row * height, stencil_image = stencil_row * height;
    id<MTLBuffer> depths, stencils, parameters;
    size_t depth_offset = arena_alloc(depth_image * slices, &depths);
    size_t stencil_offset = arena_alloc(stencil_image * slices, &stencils);
    struct {
        uint64_t depth, stencil, dst;
        uint32_t width, height, depth_pitch, stencil_pitch, row, image;
    } params = {depths.gpuAddress + depth_offset, stencils.gpuAddress + stencil_offset, dst.gpuAddress + offset,
                (uint32_t)width, (uint32_t)height, (uint32_t)(depth_row / 4), (uint32_t)stencil_row,
                (uint32_t)row, (uint32_t)image};
    size_t parameter_offset = arena_alloc(sizeof params, &parameters);
    memcpy((uint8_t *)parameters.contents + parameter_offset, &params, sizeof params);

    MTLOrigin origin = MTLOriginMake(r->xoffset, r->yoffset, 0);
    MTLSize extent = MTLSizeMake(width, height, 1);
    PD("T src=%llu dst=buffer", (unsigned long long)serial);
    id<MTL4ComputeCommandEncoder> encoder = blit();
    for (unsigned z = 0; z < slices; ++z) {
        enc_b_copy_texture_buffer_opt(encoder, t, layer + z, level, origin, extent, depths,
                                     depth_offset + z * depth_image, depth_row, 0, MTLBlitOptionDepthFromDepthStencil);
        enc_b_copy_texture_buffer_opt(encoder, t, layer + z, level, origin, extent, stencils,
                                     stencil_offset + z * stencil_image, stencil_row, 0, MTLBlitOptionStencilFromDepthStencil);
    }
    encoder = dispatch_enc();
    at_addr(g_ct, parameters.gpuAddress + parameter_offset, 0, "D24S8 packing args", 0);
    enc_c_pso(encoder, pipeline);
    enc_c_dispatch(encoder, MTLSizeMake((width + 63) / 64, height, slices), MTLSizeMake(64, 1, 1));
}

static void copy_t2b(const p_copy_b2t *c, uint32_t size) {
    if (g_nbcp && !g_enc) bcp_flush();
    rp_flush();   // Materialize pending clears before reading, matching copy_t2t.
    g_wr_epoch++; g_mdx_epoch++;
    id<MTLTexture> t = tex_mtl_all(c->tex);
    if (!t) return;
    unsigned level = c->has_view && c->view.set_levels ? c->view.base_level : 0, layer0 = c->has_view && c->view.set_layers ? c->view.min_layer : 0;
    if (level == 0) ua_before_read(c->tex, t);
    int bw, bh, bpb = nvn_fmt_bpb(c->tex->d.format, &bw, &bh);
    if (!tex_level_ok(t, level, "texture-to-buffer copy")) return;
    const p_copy_strides *cs = copy_strides(c, size); int64_t rs = cs ? cs->row : S.copy_stride, is = cs ? cs->image : S.copy_img_stride;   // S: OP_COPY_STRIDE of an older capture
    size_t wb = (size_t)((c->r.width + bw - 1) / bw) * (size_t)bpb;
    size_t row = rs ? (size_t)rs : wb;
    size_t rows = (size_t)((c->r.height + bh - 1) / bh), img = is ? (size_t)is : row * rows;   // per layer: SetCopyImageStride, else tightly packed
    int is3d = c->tex->d.target == 2, nz = c->r.depth ? c->r.depth : 1;
    void *mb; uint64_t mo;
    if (!mtl_addr(c->src, img * nz, &mb, &mo)) { RED_ONCE(194, "texture→buffer copy destination is in no memory pool"); return; }
    sub_haz_tex(c->tex, SUB_HAZ_RTMD_ALIAS);
    sub_haz_span(c->src, img * nz, SUB_HAZ_RTMD);
    sbw_note(c->src, img * nz, SBW_GPU);
    if (!fam_is_valid(t)) { mtl_sub_fill(c->src, img * nz, 0); return; }   // cross-size read of a compressed family: zero without decoding another size's blocks or disturbing the live size
    id<MTLBuffer> db = (__bridge id<MTLBuffer>)mb;
    // The depth/stencil mode selects an aspect for sampling. The packed copy retains both.
    if (!c->flags && !is3d && c->r.width > 0 && c->r.height > 0 && nz > 0 &&
        c->r.zoffset >= 0 && c->tex->d.format == NVN_FORMAT_DEPTH24_STENCIL8 &&
        (!c->has_view || !c->view.set_format || c->view.format == NVN_FORMAT_DEPTH24_STENCIL8) &&
        t.pixelFormat == MTLPixelFormatDepth32Float_Stencil8 && t.sampleCount == 1) {
        copy_d24s8_to_buffer(t, c->tex->serial, &c->r, level, layer0 + c->r.zoffset, nz, db, mo, row, img);
        return;
    }
    if (c->r.width > 0 && c->r.height > 0 && nz > 0) PD("T src=%llu dst=buffer", (unsigned long long)c->tex->serial);
    int rgb3 = rgb3_comp_bytes(c->tex->d.format);
    if (rgb3) {
        if (c->r.width <= 0 || !rows || nz <= 0) return;
        size_t trow = (size_t)c->r.width * (size_t)rgb3 * 4u, timg = trow * rows;
        id<MTLBuffer> tb; uint64_t to = arena_alloc(timg * (size_t)nz, &tb);
        id<MTL4ComputeCommandEncoder> b = blit();
        if (is3d)
            enc_b_copy_texture_buffer(b, t, 0, level, MTLOriginMake(c->r.xoffset, c->r.yoffset, c->r.zoffset), MTLSizeMake(c->r.width, c->r.height, nz), tb, to, trow, nz > 1 ? timg : 0);
        else
            for (int z = 0; z < nz; z++)
                enc_b_copy_texture_buffer(b, t, layer0 + c->r.zoffset + z, level, MTLOriginMake(c->r.xoffset, c->r.yoffset, 0), MTLSizeMake(c->r.width, c->r.height, 1), tb, to + (size_t)z * timg, trow, 0);
        if (!rgb3_conv_gpu(1, tb.gpuAddress + to, trow, timg, db.gpuAddress + mo, row, img, (uint32_t)c->r.width, (uint32_t)rows, (uint32_t)nz, (uint32_t)rgb3, 0))
            RED_ONCE(192, "three-component texture→buffer copy format %#x: GPU packing failed; buffer not written", c->tex->d.format);
        return;
    }
    size_t align = copy_buf_align(t, bpb);
    int bad_off = align > 1 && (mo % align != 0);
    int bad_row = align > 1 && (row % align != 0);
    int bad_img = align > 1 && nz > 1 && (img % align != 0);
    int staged = (bad_off || bad_row || bad_img) && wb && rows && nz > 0;
    id<MTLBuffer> tb = db; uint64_t to = mo;
    size_t trow = row, timg = img;
    if (staged) {
        trow = (wb + align - 1) / align * align;
        timg = trow * rows;
        to = arena_alloc(timg * (size_t)nz, &tb);
    }
    id<MTL4ComputeCommandEncoder> b = blit();
    if (is3d)
        enc_b_copy_texture_buffer(b, t, 0, level, MTLOriginMake(c->r.xoffset, c->r.yoffset, c->r.zoffset), MTLSizeMake(c->r.width, c->r.height, nz), tb, to, trow, nz > 1 ? timg : 0);
    else
        for (int z = 0; z < nz; z++)
            enc_b_copy_texture_buffer(b, t, layer0 + c->r.zoffset + z, level, MTLOriginMake(c->r.xoffset, c->r.yoffset, 0), MTLSizeMake(c->r.width, c->r.height, 1), tb, to + (size_t)z * timg, trow, 0);
    int shift = rb_copy_shift(c->tex, t);   // into the guest's order, in the buffer
    if (shift) { uint64_t a = tb.gpuAddress + to;
        if (!rb_swap_gpu(a, trow, timg, a, trow, timg, wb, rows, nz, shift)) RED_ONCE(6, "RGB565-family texture→buffer copy left in Metal's order: red and blue exchanged"); }
    if (staged) {
        size_t avail = img * (size_t)nz;
        id<MTL4ComputeCommandEncoder> e = blit();
        if (row == trow && trow == wb && (nz == 1 || img == timg)) {
            size_t n = MIN(timg * (size_t)nz, avail);
            if (n) enc_b_copy_buffer(e, tb, to, db, mo, n);
        } else if (row == trow && trow == wb) {
            for (int z = 0; z < nz; z++) {
                size_t dst_off = (size_t)z * img, n = dst_off < avail ? MIN(timg, avail - dst_off) : 0;
                if (n) enc_b_copy_buffer(e, tb, to + (size_t)z * timg, db, mo + dst_off, n);
            }
        } else {
            for (int z = 0; z < nz; z++) for (size_t y = 0; y < rows; y++) {
                size_t dst_off = (size_t)z * img + y * row, n = dst_off < avail ? MIN(wb, avail - dst_off) : 0;
                if (n) enc_b_copy_buffer(e, tb, to + (size_t)z * timg + y * trow, db, mo + dst_off, n);
            }
        }
    }
}
// ReadTexels from the texture's storage, undoing its block-linear layout (mtl_read_texels)
static void read_texels_storage(const tex_t *t, unsigned level, unsigned layer0, const NVNcopyRegion *r, uint8_t *dst, size_t row, size_t img) {
    int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    if (!bpb || r->xoffset < 0 || r->yoffset < 0 || r->zoffset < 0 || r->width < 0 || r->height < 0 || r->depth < 0) {
        RED_ONCE(195, "ReadTexels deswizzle failed"); return;
    }
    if (!r->width || !r->height) return;
    size_t wb = ((size_t)r->width + (size_t)bw - 1) / (size_t)bw * (size_t)bpb;
    size_t hb = ((size_t)r->height + (size_t)bh - 1) / (size_t)bh;
    size_t x0 = (size_t)(r->xoffset / bw) * (size_t)bpb, y0 = (size_t)(r->yoffset / bh);
    int nz = r->depth ? r->depth : 1, is3d = t->d.target == 2;
    // A sparse pool's texture is read through a copy gathered from its page table, unmapped pages as 0, as pkg_upload_ uploads it: where nothing is mapped its address range is
    // inaccessible (reading the storage directly stopped the host with SIGBUS)
    const uint8_t *mem = t->mem; uint8_t *part = NULL;
    if (t->pool && nvn_sparse_pool(t->pool)) {
        if (!(part = malloc(t->L.size ? t->L.size : 1))) MDIE("sparse texture copy of %llu bytes failed", (unsigned long long)t->L.size);
        nvn_sparse_copy(t->pool, part, (uint64_t)(uintptr_t)t->mem, t->L.size); mem = part;
    }
    // Decode only the requested rectangle: SnowRunner's Switch 2 Edition reads back small parts of a texture over and over while it loads, and decoding the whole level for each read
    // held one frame for 33 s.
    int fail = x0 > UINT32_MAX || y0 > UINT32_MAX || wb > UINT32_MAX || hb > UINT32_MAX;
    if (!fail && is3d)
        fail = nvn_deswizzle_region(&t->d, level, 0, mem, (uint32_t)x0, (uint32_t)y0, (uint32_t)r->zoffset, (uint32_t)wb, (uint32_t)hb, (uint32_t)nz, dst, row, img);
    else if (!fail)
        for (int z = 0; z < nz && !fail; z++)
            fail = nvn_deswizzle_region(&t->d, level, layer0 + (unsigned)r->zoffset + (unsigned)z, mem, (uint32_t)x0, (uint32_t)y0, 0, (uint32_t)wb, (uint32_t)hb, 1, dst + (size_t)z * img, row, 0);
    if (fail) RED_ONCE(195, "ReadTexels deswizzle failed");
    free(part);
}
static void mtl_read_texels_wait(const tex_t *t, id<MTLTexture> mt) {
    if (on_sub_thread() || !atomic_load_explicit(&g_sub_thread_set, memory_order_acquire)) {
        mtl_finish_gpu_at(WS_READTEX);
        return;
    }
    id<MTLTexture> root = mt;
    while (root.parentTexture) root = root.parentTexture;
    // Buffer-backed textures can be written by arbitrary GPU buffer ops (copy_b2b / SSBO / gmem) whose range table is submit-thread owned.
    if (root.buffer) { mtl_finish_gpu_at(WS_READTEX); return; }
    uint64_t f = atomic_load_explicit(&g_tex_wfence[tex_wf_slot((__bridge const void *)root)], memory_order_acquire);
    id<MTLHeap> h = root.heap;
    if (h) {
        uint64_t fh = atomic_load_explicit(&g_tex_wfence[tex_wf_slot((__bridge const void *)h)], memory_order_acquire);
        if (fh > f) f = fh;
    }
    if ((root.usage & MTLTextureUsageShaderWrite) || (t->d.flags & NVN_TEXTURE_FLAGS_IMAGE)
        || (h && (fam_owner(root, NULL) || atomic_load_explicit(&g_pair_n, memory_order_relaxed)))) {
        uint64_t fi = atomic_load_explicit(&g_tex_wfence_rw_img, memory_order_acquire);
        if (fi > f) f = fi;
    }
    if (f) mtl_wait_at(f, UINT64_MAX, WS_READTEX);
    else if (ws_on()) ws_put(WS_READTEX, 0, 0);
    if (!f || [tex_get(t->serial) isKindOfClass:[NvPkg class]]) up_wait_zero(&g_up_pending, WS_READTEX);
}
// CPU texture read (ReadTexels): for packaged textures the pool memory is the ground truth, de-layout and read directly; the rest are read back from the MTLTexture by blit (the caller has already waited for the GPU per NVN rules)
void mtl_read_texels(const tex_t *t, unsigned level, unsigned layer0, const NVNcopyRegion *r, uint8_t *dst, size_t row, size_t img) {
    PD("U cpu_read ser=%llu lv%u sl%u xyz=%d,%d,%d size=%d,%d,%d dst=%p row=%lu img=%lu", t->serial, level, layer0, r->xoffset, r->yoffset, r->zoffset, r->width, r->height, r->depth, dst, (unsigned long)row, (unsigned long)img);
    int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    size_t wb = (size_t)((r->width + bw - 1) / bw) * bpb, hb = (r->height + bh - 1) / bh, x0 = (size_t)(r->xoffset / bw) * bpb, y0 = r->yoffset / bh;
    int nz = r->depth ? r->depth : 1, is3d = t->d.target == 2;
    // A texture whose content the host takes from guest memory (tex_from_storage) is read there, on whatever thread asks, without resolving (and maybe uploading) the host texture:
    // the upload batch belongs to the submit thread. Tears of the Kingdom reads textures of its sparse pool on its own threads (bake::ModuleMgr); resolved there, the texture was
    // re-uploaded on that thread and up_owner_check aborted, a few seconds after the app came back from the background (#471).
    // That includes a tex_dirty_upload texture the CPU wrote since registration but the submit thread has not resolved yet: Tears of the Kingdom fills 1024x1024 BC4 material
    // textures from the CPU, reads them back with ReadTexels on its own thread before any draw uses them, and copies the blocks into its 5120x5120 roughness atlas. Read from the
    // never-uploaded host texture they were zeros, the atlas stayed empty, and the opening cave's stone blocks got roughness 0 and no torch light
    int mr = movie_read_texels(t, level, layer0, r, dst, row);
    if (mr > 0) return;
    int nvn_ft_written(const tex_t *);
    // A 2D linear texture whose storage holds its content (linear_storage_ok) is read from there, by rows of its stride, on whatever thread asks, as the textures below: its storage
    // holds what the CPU wrote, and the GPU's copies into it once they complete (tex_storage_dst; a view's land there anyway). Resolving it here instead, off the submit thread, would
    // make an unresolved one a private texture the CPU's later writes never reach, and an uploaded one whose pages changed would be uploaded on this thread (up_owner_check). One the
    // GPU may render or store into counts while it is CPU-written, or before its first use while the GPU has not written its storage; once resolved as a GPU texture (cpu_unc_drop, or
    // the GPU wrote first) it is read back from that
    int lin_cpu = !mr && (linear_gpu_may_write(t) ? tex_cpu_written(t) || (!tex_get(t->serial) && linear_storage_ok(t)) : linear_storage_ok(t))
                  && t->pool && !nvn_sparse_pool(t->pool) && t->d.target == NVN_TEXTURE_TARGET_2D && t->d.levels <= 1 && t->d.samples <= 1 && bw == 1 && bh == 1;
    if (lin_cpu) {
        size_t srow = tex_linear_row(t);
        size_t row_extent = MAX(srow, (size_t)t->d.width * bpb);
        if (level || layer0 + r->zoffset || nz != 1 || !srow || x0 > row_extent || wb > row_extent - x0 || y0 + hb > t->L.size / srow) {
            RED_ONCE(155, "ReadTexels of a linear texture outside its one level of rows (%ux%u format %#x, stride %zu)", t->d.width, t->d.height, t->d.format, srow);
            memset(dst, 0, img * nz); return;
        }
        mtl_finish_gpu_at(WS_READTEX);   // what the GPU writes into it is stored in its storage by its submission (gsb_store), and a view's lands there anyway
        for (size_t y = 0; y < hb; y++) linear_copy_row(dst + y * row, t->mem, t->L.size, (y0 + y) * srow + x0, wb);
        return;
    }
    if (!mr && (tex_from_storage(t) || (t->mem && nvn_ft_written(t)))) { read_texels_storage(t, level, layer0, r, dst, row, img); return; }
    // A guest thread can live indefinitely without draining its outer pool: release readback temporaries here, after the GPU and CPU copies finish.
    // Finding: docs/reference/memory.md, GPU readback without an autorelease pool.
    @autoreleasepool {
    // Off the submit thread, tex_mtl_ itself says when the content is the storage: the look above can be overtaken (the submit thread marks the texture CPU-written meanwhile), and a
    // texture no thread has resolved is read there rather than made here (GitHub issue #1814)
    int in_storage = 0; AP_B;
    id<MTLTexture> mt = tex_mtl_(t, &in_storage); AP_E(4);
    if (in_storage) { read_texels_storage(t, level, layer0, r, dst, row, img); return; }
    if (!mt || !tex_level_ok(mt, level, "CPU readback") || !fam_is_valid(mt)) { memset(dst, 0, img * nz); return; }
    mtl_read_texels_wait(t, mt);
    int rgb3 = rgb3_comp_bytes(t->d.format);
    size_t mwb = rgb3 ? (size_t)r->width * (size_t)rgb3 * 4u : wb;
    id<MTLBuffer> buf = [g_dev newBufferWithLength:mwb * hb * nz options:MTLResourceStorageModeShared];
    if (!buf) { memset(dst, 0, img * nz); return; }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    for (int z = 0; z < nz; z++)
        [b copyFromTexture:mt sourceSlice:is3d ? 0 : layer0 + r->zoffset + z sourceLevel:level sourceOrigin:MTLOriginMake(r->xoffset, r->yoffset, is3d ? r->zoffset + z : 0)
                sourceSize:MTLSizeMake(r->width, r->height, 1) toBuffer:buf destinationOffset:z * mwb * hb destinationBytesPerRow:mwb destinationBytesPerImage:mwb * hb];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    if (rgb3) rgb3_pack_rows(dst, row, img, (const uint8_t *)buf.contents, mwb, mwb * hb, (size_t)r->width, hb, (size_t)nz, rgb3);
    else for (int z = 0; z < nz; z++) for (size_t y = 0; y < hb; y++) memcpy(dst + z * img + y * row, (uint8_t *)buf.contents + z * wb * hb + y * wb, wb);
    int shift = rb_copy_shift(t, mt); if (shift) rb_swap_rows(dst, wb, hb, (size_t)nz, row, img, shift);   // into the guest's order
    }
}
// Whether a texture's storage is where the host takes its content from, now or once the CPU writes it: tex_mtl_'s packaged textures (a packaged layout, CPU-written, uploaded) and those
// tex_flush_upload / tex_dirty_upload registered and has not resolved yet; not one the GPU owns. What the GPU writes into such a texture is stored into its storage as well (gsb_store), as
// the hardware writes it, so that an upload from the storage carries it. A LINEAR texture counts once it is CPU-written (linear_storage_ok, one no view can take): a view's writes land in
// the storage it is made on. One the GPU may render or store into does not: a GPU write makes it a GPU texture (cpu_unc_drop). A texture of a sparse pool that tex_from_storage uploads
// whole counts too: its storage is the physical memory mapped behind it, which the GPU write is stored into through the page table (gsb_swz), and every later upload gathers from (a
// virtual pool is CPU_NO_ACCESS: the CPU writes the physical pools). Not a placement sparse texture (sparse_make), whose tiles hold what the GPU wrote (sparse_gpu_wrote)
static int tex_storage_dst(const tex_t *t) {
    if (t->mem && t->pool && (t->pool->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) {
        if (!nvn_sparse_pool(t->pool) || !tex_from_storage(t) || t->d.samples > 1 || mtl_tex_gpu_owned(t->serial)) return 0;
        __unsafe_unretained id o = tex_get(t->serial);
        return !([o isKindOfClass:[NvPkg class]] && ((NvPkg *)o)->ps);
    }
    if (!t->mem || !t->pool || (t->pool->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_VIRTUAL)) || t->d.samples > 1 || t->d.target == NVN_TEXTURE_TARGET_BUFFER
        || (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET | NVN_TEXTURE_FLAGS_COMPRESSIBLE))
        // A compressed format cannot be shader-written. IMAGE does not stop
        // tex_cpu_content uploading it, so GPU copies must update that storage
        // as well; otherwise a subsequent storage read sees the old bytes.
        || ((t->d.flags & NVN_TEXTURE_FLAGS_IMAGE) && !fmt_compressed(t->d.format))
        || ((t->d.flags & NVN_TEXTURE_FLAGS_LINEAR) && !tex_cpu_written(t))) return 0;
    if (t->has_layout || tex_cpu_written(t)) return !mtl_tex_gpu_owned(t->serial);
    if (nvn_ft_tracked(t->serial) && !(t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED)) return !mtl_tex_gpu_owned(t->serial);
    return [tex_get(t->serial) isKindOfClass:[NvPkg class]];
}
static size_t mtl_pf_block_bytes(MTLPixelFormat pf) {   // bytes per texel, or per block of a compressed format; 0 when not known
    int bb = bc_block_bytes(pf); if (bb) return (size_t)bb;
    if (pf >= MTLPixelFormatASTC_4x4_sRGB && pf <= MTLPixelFormatASTC_12x12_HDR) return 16;
    if (pf >= MTLPixelFormatEAC_R11Unorm && pf <= MTLPixelFormatETC2_RGB8A1_sRGB) return pf == MTLPixelFormatEAC_RG11Unorm || pf == MTLPixelFormatEAC_RG11Snorm || pf == MTLPixelFormatEAC_RGBA8 || pf == MTLPixelFormatEAC_RGBA8_sRGB ? 16 : 8;
    return mtl_pf_bytes(pf);
}
static int b2tq_find_clean(const p_copy_b2t *c, size_t bytes, __strong id<MTLBuffer> *out_buf, uint64_t *out_off) {
    mtl_b2tq *t = g_b2tq_cur_tab;
    if (!t || !t->n || !g_b2tq_cur_base || !bytes) return 0;
    uintptr_t ptr = (uintptr_t)c, base = (uintptr_t)g_b2tq_cur_base;
    if (ptr < base + 8 || ptr - base - 8 > UINT32_MAX) return 0;
    uint32_t rec_off = (uint32_t)(ptr - base - 8);
    while (t->cur < t->n && t->ent[t->cur].rec_off < rec_off) t->cur++;
    if (t->cur >= t->n || t->ent[t->cur].rec_off != rec_off) return 0;
    const b2tq_ent *e = &t->ent[t->cur++];
    if (e->addr != c->src || e->len != (uint64_t)bytes) return 0;
    if (g_sbw_over || g_pend_over || pend_hits(e->addr, bytes) || sbw_hits(e->addr, e->addr + bytes) || ubwp_since(e->addr, e->addr + bytes, t->done)) {
        g_b2ts_gpu++;
        return 0;
    }
    if (g_gml_on) { pthread_mutex_lock(&g_gsr_mu); uint64_t i = g_gsr_n++ % GSR_N; g_gsr[i].fence = g_fence + 1; g_gsr[i].lo = e->addr; g_gsr[i].hi = e->addr + bytes; pthread_mutex_unlock(&g_gsr_mu); }
    g_b2ts_used++;
    *out_buf = (__bridge id<MTLBuffer>)e->buf;
    *out_off = e->off;
    return 1;
}
static void copy_b2t(const p_copy_b2t *c, uint32_t size) {
    if (g_nbcp && !g_enc) bcp_flush();
    if (!c->tex) return;
    rp_flush();   // materialize pending R.clear_* in order before copying into the target (matching copy_t2b)
    sub_haz_tex(c->tex, SUB_HAZ_RTMD_TEX);
    id<MTLTexture> t = tex_mtl_all(c->tex); sparse_gpu_wrote(c->tex); tu_wrote(t);
    if (!t) { PD("C ser=%llu (no host texture)", c->tex->serial); return; }
    tex_t pair; int paired = bcp_before(c->tex, t, &pair);   // a side of a compressed-alias pair: filled first, the copied region goes into its other side after
    int bw, bh, bpb = nvn_fmt_bpb(c->tex->d.format, &bw, &bh);
    unsigned level = c->has_view && c->view.set_levels ? c->view.base_level : 0, layer0 = c->has_view && c->view.set_layers ? c->view.min_layer : 0;
    if (!tex_level_ok(t, level, "buffer-to-texture copy")) return;
    int ua_whole = level == 0 && !c->r.xoffset && !c->r.yoffset && (NSUInteger)c->r.width == t.width && (NSUInteger)c->r.height == t.height;
    if (level == 0 && !ua_whole) ua_before_read(c->tex, t);
    const p_copy_strides *cs = copy_strides(c, size); int64_t rs = cs ? cs->row : S.copy_stride, is = cs ? cs->image : S.copy_img_stride;   // S: OP_COPY_STRIDE of an older capture
    size_t wb = (size_t)((c->r.width + bw - 1) / bw) * (size_t)bpb;
    size_t row = rs ? (size_t)rs : wb;
    size_t rows = (size_t)((c->r.height + bh - 1) / bh), img = is ? (size_t)is : row * rows;   // per layer: SetCopyImageStride, else tightly packed
    int is3d = c->tex->d.target == 2, nz = c->r.depth ? c->r.depth : 1;
    PD("C ser=%llu target %d %ux%ux%u format %#x lv%u sl%u region %d,%d,%d %dx%dx%d from %#llx row %zu image %zu", c->tex->serial, c->tex->d.target, c->tex->d.width, c->tex->d.height, c->tex->d.depth,
       c->tex->d.format, level, layer0, c->r.xoffset, c->r.yoffset, c->r.zoffset, c->r.width, c->r.height, c->r.depth, (unsigned long long)c->src, row, img);
    sub_haz_span(c->src, img * (size_t)nz, SUB_HAZ_RTMD);
    id<MTLBuffer> sb;
    uint64_t mo;
    if (!b2tq_find_clean(c, img * (size_t)nz, &sb, &mo)) {
        void *mb;
        if (!mtl_addr(c->src, img * nz, &mb, &mo)) { RED_ONCE(23, "buffer→texture copy source is in no memory pool"); return; }
        sb = (__bridge id<MTLBuffer>)mb;
    }
    g_cut_copy = 1;
    if (is3d && passdump()) { const char *dd = getenv("DM_NVN_CBDUMP"); if (dd) {   // the source bytes of a 3D upload, beside the uniform dumps (F<frame>_c3d_<serial>.bin)
        char p[1024]; snprintf(p, sizeof p, "%s/F%llu_c3d_%llu.bin", dd, (unsigned long long)atomic_load(&g_cur_frame), (unsigned long long)c->tex->serial);
        FILE *f = fopen(p, "wb"); if (f) { fwrite((const uint8_t *)sb.contents + mo, 1, img * nz, f); fclose(f); } } }
    int rgb3 = rgb3_comp_bytes(c->tex->d.format);
    uint64_t gsrc = sb.gpuAddress + mo; size_t grow = row, gimg = img;   // the guest's bytes, the storage's order (gsb_store_buf)
    if (rgb3) {
        if (c->r.width <= 0 || !rows || nz <= 0) return;
        size_t drow = (size_t)c->r.width * (size_t)rgb3 * 4u, dimg = drow * rows;
        id<MTLBuffer> ab; size_t ao = arena_alloc(dimg * (size_t)nz, &ab);
        if (!rgb3_conv_gpu(0, gsrc, grow, gimg, ab.gpuAddress + ao, drow, dimg, (uint32_t)c->r.width, (uint32_t)rows, (uint32_t)nz, (uint32_t)rgb3, rgb3_alpha_bits(c->tex->d.format))) {
            RED_ONCE(191, "three-component buffer→texture copy format %#x: GPU expansion failed; copy skipped", c->tex->d.format);
            return;
        }
        sb = ab; mo = ao; row = drow; img = dimg;
    } else {
        size_t align = copy_buf_align(t, bpb);
        int bad_off = align > 1 && (mo % align != 0);
        int bad_row = align > 1 && (row % align != 0);
        int bad_img = align > 1 && nz > 1 && (img % align != 0);
        if ((bad_off || bad_row || bad_img) && wb && rows && nz > 0) {
            size_t avail = img * (size_t)nz;
            size_t drow = bad_row ? (wb + align - 1) / align * align : row;
            size_t dimg = (bad_row || bad_img) ? drow * rows : (nz > 1 ? img : row * rows);
            size_t need = dimg * (size_t)nz;
            id<MTLBuffer> ab; size_t ao = arena_alloc(need, &ab);
            id<MTL4ComputeCommandEncoder> e = blit();
            if (!bad_row && !bad_img) {
                size_t n = MIN(need, avail);
                if (n) enc_b_copy_buffer(e, sb, mo, ab, ao, n);
            } else if (!bad_row) {
                for (int z = 0; z < nz; z++) {
                    size_t so = (size_t)z * img, n = so < avail ? MIN(dimg, avail - so) : 0;
                    if (n) enc_b_copy_buffer(e, sb, mo + so, ab, ao + (size_t)z * dimg, n);
                }
            } else {
                for (int z = 0; z < nz; z++) for (size_t y = 0; y < rows; y++) {
                    size_t so = (size_t)z * img + y * row, n = so < avail ? MIN(wb, avail - so) : 0;
                    if (n) enc_b_copy_buffer(e, sb, mo + so, ab, ao + (size_t)z * dimg + y * drow, n);
                }
            }
            sb = ab; mo = ao; row = drow; img = dimg;
        }
        // Into Metal's order (rb_copy_shift): converted on the GPU into a staging area of the frame arena, which the blit copies from
        int shift = rb_copy_shift(c->tex, t);
        gsrc = sb.gpuAddress + mo; grow = row; gimg = img;   // the guest's bytes, the storage's order (gsb_store_buf)
        if (shift) {
            id<MTLBuffer> ab; size_t ao = arena_alloc(wb * rows * nz, &ab);
            if (rb_swap_gpu(sb.gpuAddress + mo, row, img, ab.gpuAddress + ao, wb, wb * rows, wb, rows, nz, shift)) { sb = ab; mo = ao; row = wb; img = wb * rows; }
            else RED_ONCE(7, "RGB565-family buffer→texture copy left in the guest's order: red and blue exchanged");
        }
    }
    int fam_full = !c->r.xoffset && !c->r.yoffset && (NSUInteger)c->r.width == MAX(t.width >> level, 1ul) && (NSUInteger)c->r.height == MAX(t.height >> level, 1ul);
    fam_prepare_write(t, fam_full);
    id<MTL4ComputeCommandEncoder> b = blit();
    if (is3d)
        enc_b_copy_buffer_texture(b, sb, mo, row, nz > 1 ? img : 0, MTLSizeMake(c->r.width, c->r.height, nz), t, 0, level, MTLOriginMake(c->r.xoffset, c->r.yoffset, c->r.zoffset));
    else
        for (int z = 0; z < nz; z++)
            enc_b_copy_buffer_texture(b, sb, mo + (size_t)z * img, row, 0, MTLSizeMake(c->r.width, c->r.height, 1), t, layer0 + c->r.zoffset + z, level, MTLOriginMake(c->r.xoffset, c->r.yoffset, 0));
    // The copy writes the texture's storage too, as the hardware's does, when the CPU can read it: stored on the GPU after it, from the same source bytes (gsb_store_buf). Yoshi's Crafted
    // World's texture streamer (Unreal's RHIAsyncReallocateTexture2D) copies resident levels on the GPU into a texture it fills from the CPU, uploaded from its storage; Star Fox streams
    // BC7 arrays a level of a layer per copy; LEGO Star Wars: The Skywalker Saga fills BC6H volumes a slice per copy and moves them by copying their storage (GitHub #1856)
    gsb_store_buf(c->tex, level, is3d ? (unsigned)c->r.zoffset : layer0 + (unsigned)c->r.zoffset, (unsigned)nz, &c->r, gsrc, grow, gimg);
    if (paired) bcp_after_to(c->tex, &pair, level, layer0 + (unsigned)c->r.zoffset, &c->r);
    if (level == 0) ua_note_write(c->tex, t, 0, 0);
    fb_snap_invalidate(c->tex->serial);
}

// Texture copies a blit cannot do -- a format change, a scaled region or a mirrored one (MIRROR_X / MIRROR_Y) (Link's Awakening converts its 1408x792 RG11B10F scene to RGBA16F every frame; Super Mario 3D World scales 1920x1080 to 1280x720
// when leaving the title): one render pass per layer that draws the source region into the destination region, nearest or (LINEAR_FILTER) bilinear. Float, unorm and sRGB formats only, 2D / 2D array,
// destinations that can be render targets; anything else returns 0 and keeps the red line. Depth (Depth32Float / Depth32Float_Stencil8 / Depth16Unorm into the same format; Kirby Air Riders halves a 4096x4096 Depth16Unorm shadow map) is drawn by writing depth from the fragment shader,
// always nearest, and stencil is written from the fragment shader too ([[stencil]] export, read through an X32_Stencil8 view of the source). Link's Awakening halves its depth-stencil buffer twice
// (1920x1080 → 960x540 → 480x270) and its depth-of-field mask pass only writes where stencil bit 1 is clear: with the stencil left as the new texture's undefined content, the mask kept its
// clear value 1.0 (full blur) everywhere and the whole picture was out of focus. Without a stencil view the stencil is cleared to 0 instead
static int fmt_int_or_ds(MTLPixelFormat f) {
    switch (f) {
        case MTLPixelFormatR8Uint: case MTLPixelFormatR8Sint: case MTLPixelFormatR16Uint: case MTLPixelFormatR16Sint: case MTLPixelFormatRG8Uint: case MTLPixelFormatRG8Sint:
        case MTLPixelFormatR32Uint: case MTLPixelFormatR32Sint: case MTLPixelFormatRG16Uint: case MTLPixelFormatRG16Sint: case MTLPixelFormatRGBA8Uint: case MTLPixelFormatRGBA8Sint:
        case MTLPixelFormatRGB10A2Uint: case MTLPixelFormatRG32Uint: case MTLPixelFormatRG32Sint: case MTLPixelFormatRGBA16Uint: case MTLPixelFormatRGBA16Sint:
        case MTLPixelFormatRGBA32Uint: case MTLPixelFormatRGBA32Sint: case MTLPixelFormatDepth16Unorm: case MTLPixelFormatDepth32Float: case MTLPixelFormatStencil8:
        case MTLPixelFormatDepth32Float_Stencil8: case MTLPixelFormatX32_Stencil8: return 1;
        default: return 0;
    }
}
// flags: the copy's NVN_COPY_FLAGS_MIRROR_X_BIT / _Y_BIT, and the host's own COPY_T2T_SQUARE, COPY_T2T_EDGE and COPY_T2T_CLAMP (no NVN copy flags: the guest's copies pass only the bits they check).
// COPY_T2T_SQUARE draws each colour channel squared keeping its sign, c * |c| (copy.metal fsq: an upscaler's square-rooted input into linear colour, up_mfx_encode).
// COPY_T2T_EDGE (colour, unmirrored) copies the source region 1:1 to the destination's origin, and the rest of the destination region, a band right of and below it, repeats the
// region's last column and row (the source coordinates clamped to the region's texel centres): the input of a MetalFX scaler made for a box larger than the content (up_mfx_encode).
// Only the destination region's pixels are rendered (the pass's render area), and their old content is not loaded: every one of them is drawn
// COPY_T2T_CLAMP keeps bilinear samples inside the source region while scaling it to the destination (DLSS fallback).
enum { COPY_T2T_SQUARE = 1 << 30, COPY_T2T_EDGE = 1 << 29, COPY_T2T_CLAMP = 1 << 28 };
static int copy_t2t_draw(id<MTLTexture> s, id<MTLTexture> d, unsigned sl, unsigned ss, unsigned dl, unsigned ds, const NVNcopyRegion *sr, const NVNcopyRegion *dr, int linear, int flags) {
    static NSMutableDictionary<NSNumber *, id<MTLRenderPipelineState>> *pso; static id<MTLFunction> vf, ff, fq, fd, fds; static id<MTLSamplerState> samp[2]; static id<MTL4ArgumentTable> at; static id<MTLDepthStencilState> dss, dss_s; static int failed;
    if (failed || sr->width <= 0 || sr->height <= 0 || dr->width <= 0 || dr->height <= 0) return 0;
    int depth = (s.pixelFormat == MTLPixelFormatDepth32Float || s.pixelFormat == MTLPixelFormatDepth32Float_Stencil8 || s.pixelFormat == MTLPixelFormatDepth16Unorm) && d.pixelFormat == s.pixelFormat, stencil = depth && d.pixelFormat == MTLPixelFormatDepth32Float_Stencil8;
    int edge = !!(flags & COPY_T2T_EDGE);
    int bounded = edge || (flags & COPY_T2T_CLAMP);
    if (edge && (depth || dr->xoffset || dr->yoffset || dr->width < sr->width || dr->height < sr->height || (flags & (NVN_COPY_FLAGS_MIRROR_X_BIT | NVN_COPY_FLAGS_MIRROR_Y_BIT)))) return 0;
    if (!depth && (fmt_int_or_ds(s.pixelFormat) || fmt_int_or_ds(d.pixelFormat))) return 0;
    if (mtl_fmt_block(d.pixelFormat) || !(d.usage & MTLTextureUsageRenderTarget) || s.sampleCount > 1 || d.sampleCount > 1) return 0;
    if (!pso) {
        NSError *e = nil; id<MTLLibrary> lib = host_lib("copy", &e);
        vf = [lib newFunctionWithName:@"vs"]; ff = [lib newFunctionWithName:@"fs"]; fq = [lib newFunctionWithName:@"fsq"]; fd = [lib newFunctionWithName:@"fsd"]; fds = [lib newFunctionWithName:@"fsds"];
        MTLDepthStencilDescriptor *dd = [MTLDepthStencilDescriptor new]; dd.depthCompareFunction = MTLCompareFunctionAlways; dd.depthWriteEnabled = YES; dss = [g_dev newDepthStencilStateWithDescriptor:dd];
        MTLStencilDescriptor *sd_ = [MTLStencilDescriptor new]; sd_.stencilCompareFunction = MTLCompareFunctionAlways; sd_.depthStencilPassOperation = MTLStencilOperationReplace;   // Replace writes the [[stencil]] output
        dd.frontFaceStencil = dd.backFaceStencil = sd_; dss_s = [g_dev newDepthStencilStateWithDescriptor:dd];
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxTextureBindCount = 2; ad.maxSamplerStateBindCount = 1; ad.maxBufferBindCount = 1; at = rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]);
        for (int i = 0; i < 2; i++) { MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new]; sd.minFilter = sd.magFilter = i ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
            sd.sAddressMode = sd.tAddressMode = MTLSamplerAddressModeClampToEdge; sd.supportArgumentBuffers = YES; samp[i] = [g_dev newSamplerStateWithDescriptor:sd]; }
        if (!vf || !ff || !fq || !fd || !fds || !dss || !dss_s || !at || !samp[0] || !samp[1]) { failed = 1; MLOG("[RED] cannot create the pipelines for format-converting / scaling texture copies: %s", e.localizedDescription.UTF8String); return 0; }
        pso = [NSMutableDictionary dictionary];
    }
    // A registered source can be a view already. Make the copy's views from
    // the resident root, composing level/slice offsets and preserving swizzle.
    id<MTLTexture> root = s; NSUInteger rl = sl, rs = ss;
    while (root.parentTexture) { rl += root.parentRelativeLevel; rs += root.parentRelativeSlice; root = root.parentTexture; }
    // Stencil: read through a stencil-only view of the source (one per layer below); without one it is cleared to 0
    id<MTLTexture> stv0 = stencil && s.pixelFormat == MTLPixelFormatDepth32Float_Stencil8 ? [root newTextureViewWithPixelFormat:MTLPixelFormatX32_Stencil8 textureType:MTLTextureType2D levels:NSMakeRange(rl, 1) slices:NSMakeRange(rs + sr->zoffset, 1)] : nil;
    int scopy = stv0 != nil;
    int square = (flags & COPY_T2T_SQUARE) && !depth;
    NSNumber *pk = @((d.pixelFormat * 2 + scopy) * 2 + square);
    id<MTLRenderPipelineState> ps = pso[pk];
    if (!ps) {
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new]; pd.vertexFunction = vf; pd.fragmentFunction = depth ? (scopy ? fds : fd) : square ? fq : ff;
        if (depth) { pd.depthAttachmentPixelFormat = d.pixelFormat; if (stencil) pd.stencilAttachmentPixelFormat = d.pixelFormat; } else pd.colorAttachments[0].pixelFormat = d.pixelFormat;
        NSError *e = nil; ps = dev_rps(pd, &e);
        if (!ps) { RED_ONCE(83, "format-converting / scaling texture copy: cannot create the pipeline for destination format %lu: %s", (unsigned long)d.pixelFormat, e.localizedDescription.UTF8String); return 0; }
        pso[pk] = ps;
    }
    unsigned sw = MAX(s.width >> sl, 1ul), sh = MAX(s.height >> sl, 1ul), dw = MAX(d.width >> dl, 1ul), dh = MAX(d.height >> dl, 1ul);
    if ((unsigned)(dr->xoffset + dr->width) > dw || (unsigned)(dr->yoffset + dr->height) > dh) return 0;
    int nz = sr->depth ? sr->depth : 1;
    rp_end(); enc_close_blit();
    for (int z = 0; z < nz; z++) {
        id<MTLTexture> sv = [root newTextureViewWithPixelFormat:s.pixelFormat textureType:MTLTextureType2D levels:NSMakeRange(rl, 1) slices:NSMakeRange(rs + sr->zoffset + z, 1) swizzle:s.swizzle];
        id<MTLBuffer> pb; size_t po = arena_alloc(48, &pb);   // parameters in the frame arena (resident already): a fresh 32-byte buffer per copy was a residency add, a commit and a release (Link's Awakening, about 11 a frame)
        if (!sv || !pb) { RED_ONCE(84, "format-converting / scaling texture copy: cannot create the source view / argument block"); return z > 0; }
        float *p = (float *)((uint8_t *)pb.contents + po); p[0] = sr->xoffset; p[1] = sr->yoffset; p[2] = edge ? 1 : (float)sr->width / dr->width; p[3] = edge ? 1 : (float)sr->height / dr->height;
        if (flags & NVN_COPY_FLAGS_MIRROR_X_BIT) { p[0] += sr->width; p[2] = -p[2]; }   // mirrored: walk the source region from its far edge
        if (flags & NVN_COPY_FLAGS_MIRROR_Y_BIT) { p[1] += sr->height; p[3] = -p[3]; }
        p[4] = dr->xoffset; p[5] = dr->yoffset; p[6] = sw; p[7] = sh;
        p[8] = bounded ? sr->xoffset + 0.5f : -FLT_MAX; p[9] = bounded ? sr->yoffset + 0.5f : -FLT_MAX;
        p[10] = bounded ? sr->xoffset + sr->width - 0.5f : FLT_MAX; p[11] = bounded ? sr->yoffset + sr->height - 0.5f : FLT_MAX;
        MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
        MTLRenderPassAttachmentDescriptor *a = depth ? (MTLRenderPassAttachmentDescriptor *)rp.depthAttachment : (MTLRenderPassAttachmentDescriptor *)rp.colorAttachments[0];
        int whole = edge || (!dr->xoffset && !dr->yoffset && (unsigned)dr->width == dw && (unsigned)dr->height == dh);   // the copy draws every pixel of the level (no blending, no discard): its old content is not loaded (Link's Awakening copies its scene this way every frame)
        if (edge) { rp.renderTargetWidth = (NSUInteger)dr->width; rp.renderTargetHeight = (NSUInteger)dr->height; }   // or of its render area, which COPY_T2T_EDGE's region is (at the origin)
        a.texture = d; a.level = dl; a.slice = ds + dr->zoffset + z; a.loadAction = whole ? MTLLoadActionDontCare : MTLLoadActionLoad; a.storeAction = MTLStoreActionStore;
        id<MTLTexture> stv = scopy ? (z ? [root newTextureViewWithPixelFormat:MTLPixelFormatX32_Stencil8 textureType:MTLTextureType2D levels:NSMakeRange(rl, 1) slices:NSMakeRange(rs + sr->zoffset + z, 1)] : stv0) : nil;
        if (stencil) { MTLRenderPassStencilAttachmentDescriptor *st = rp.stencilAttachment; st.texture = d; st.level = dl; st.slice = a.slice; st.loadAction = scopy ? (whole ? MTLLoadActionDontCare : MTLLoadActionLoad) : MTLLoadActionClear; st.clearStencil = 0; st.storeAction = MTLStoreActionStore; }
        id<MTL4RenderCommandEncoder> en = enc_r_begin(rp);
        if (depth) [en setDepthStencilState:scopy ? dss_s : dss];
        [en setArgumentTable:at atStages:MTLRenderStageFragment];
        [at setTexture:sv.gpuResourceID atIndex:0]; if (stv) [at setTexture:stv.gpuResourceID atIndex:1]; [at setSamplerState:samp[!!linear && !depth].gpuResourceID atIndex:0]; at_addr(at, pb.gpuAddress + po, 0, "texture copy draw table slot", 0);
        [en setViewport:(MTLViewport){dr->xoffset, dr->yoffset, dr->width, dr->height, 0, 1}];
        [en setScissorRect:(MTLScissorRect){(NSUInteger)dr->xoffset, (NSUInteger)dr->yoffset, (NSUInteger)dr->width, (NSUInteger)dr->height}];
        [en setRenderPipelineState:ps]; [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; enc_r_end(en);
        defer_obj_unref(sv); if (stv) defer_obj_unref(stv);   // released after this submission has run
    }
    args_dirty_all(); g_dss_dirty = 1; PSO_DIRTY();
    { static int once[2]; if (!once[depth]++) MLOG("format-converting / scaling texture copy: first case %dx%d format %lu → %dx%d format %lu%s%s", sr->width, sr->height, (unsigned long)s.pixelFormat, dr->width, dr->height, (unsigned long)d.pixelFormat,
                                                    linear && !depth ? " (bilinear)" : "", stencil ? (scopy ? " (depth + stencil)" : " (no stencil view possible, cleared to 0)") : ""); }
    return 1;
}
// nvnCommandBufferDrawTexture: the source region of a texture (texels, through the handle's sampler) drawn into the destination region of each bound colour target (pixels in the window's
// coordinates, which are the targets' own rows in either window origin, since the host keeps the Switch's memory layout). Streets of Rage 4 draws each movie frame (the intro, the
// title's flames) into its 1920x1080 scene target this way, from a second texture pool; without it the screen stayed black. The handle's IDs are the host table's (moved to the
// bound pools when this command executes). As a texture copy, its own render pass per target after the pass in progress (the analyses treat it as one),
// with the scissor and the channel mask; a float or unorm target only, and blending is not applied (a red line when it is on)
static void draw_tex(const p_draw_tex *c) {
    static NSMutableDictionary<NSNumber *, id<MTLRenderPipelineState>> *pso; static id<MTLFunction> vf, ff; static id<MTL4ArgumentTable> at; static int failed;
    if (failed || g_rc_skip || !R.has_rt) return;
    float dw = c->d.x1 - c->d.x0, dh = c->d.y1 - c->d.y0;
    if (dw == 0 || dh == 0) return;
    if (!pso) {
        NSError *e = nil; id<MTLLibrary> lib = host_lib("draw_tex", &e);
        vf = [lib newFunctionWithName:@"vs"]; ff = [lib newFunctionWithName:@"fs"];
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxTextureBindCount = 1; ad.maxSamplerStateBindCount = 1; ad.maxBufferBindCount = 1; at = rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]);
        if (!vf || !ff || !at) { failed = 1; MLOG("[RED] cannot create the pipeline for nvnCommandBufferDrawTexture: %s", e.localizedDescription.UTF8String); return; }
        pso = [NSMutableDictionary dictionary];
    }
    os_unfair_lock_lock(&g_rmu);
    uint64_t h = bound_handle(c->h); int tid = bound_tex_id(h);
    tex_t src_t = {0}; int has_src_t = tid >= 0 && tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone;
    if (has_src_t) src_t = g_treg[tid].t;
    id<MTLTexture> t = tid >= 0 ? tex_by_id(tid) : nil;
    int sid = bound_samp_id(h);
    id<MTLSamplerState> ss = samp_by_id(sid);
    if (t && ss && sid > 0 && g_sview_g[sid] && !nvn_aniso_tex((unsigned)t.mipmapLevelCount)) ss = (__bridge id<MTLSamplerState>)g_sview_g[sid];
    os_unfair_lock_unlock(&g_rmu);
    if (!t || !ss) { RED_ONCE(122, "DrawTexture: texture handle %#llx has no texture or sampler", (unsigned long long)c->h); return; }
    if (t.textureType != MTLTextureType2D || fmt_int_or_ds(t.pixelFormat)) { RED_ONCE(123, "DrawTexture: source type %lu format %lu not drawn (2D float / unorm only)", (unsigned long)t.textureType, (unsigned long)t.pixelFormat); return; }
    if (!fam_is_valid(t)) t = dummy_tex(MTLTextureType2D, NVN_DPF_FLOAT);
    if (S.color.blend_en) RED_ONCE(124, "DrawTexture with blending on (targets %#x): drawn without it", (unsigned)S.color.blend_en);
    rp_flush(); rp_end(); enc_close_blit();   // pending clears of the targets land first, as for copy_t2t
    if (has_src_t) ua_before_read(&src_t, t);
    for (int k = 0; k < R.rt.n && k < 8; k++) {
        const tex_t *rt = R.rt.color[k]; if (!rt) continue;
        uint32_t wm = (S.chmask.mask >> (4 * k)) & 0xf; if (!wm) continue;
        id<MTLTexture> d = tex_mtl_replay(rt); uint64_t ser; int lv, sl; rt_sub(&R.rt, k, &ser, &lv, &sl);
        if (!d || fmt_int_or_ds(d.pixelFormat) || mtl_fmt_block(d.pixelFormat) || !(d.usage & MTLTextureUsageRenderTarget)) { RED_ONCE(125, "DrawTexture: target %d (format %lu) not drawn", k, d ? (unsigned long)d.pixelFormat : 0ul); continue; }
        // A GPU write as a pass's would be (attach): noted for the sparse and use bookkeeping; a side of a compressed-alias pair filled first and copied into its other side after the
        // pass, which is stored into storage the CPU can read (rt_mirror_flush stores a pass's)
        sparse_gpu_wrote(rt); tu_wrote(d); fb_snap_invalidate(rt->serial); tex_t pair; int paired = bcp_before(rt, d, &pair);
        NSNumber *pk = @(d.pixelFormat * 16 + wm);
        id<MTLRenderPipelineState> ps = pso[pk];
        if (!ps) {
            MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new]; pd.vertexFunction = vf; pd.fragmentFunction = ff; pd.colorAttachments[0].pixelFormat = d.pixelFormat;
            pd.colorAttachments[0].writeMask = mtl_color_write_mask(d.pixelFormat, wm);
            NSError *e = nil; ps = dev_rps(pd, &e);
            if (!ps) { RED_ONCE(126, "DrawTexture: cannot create the pipeline for target format %lu: %s", (unsigned long)d.pixelFormat, e.localizedDescription.UTF8String); continue; }
            pso[pk] = ps;
        }
        NSUInteger tw = MAX(d.width >> lv, 1ul), th = MAX(d.height >> lv, 1ul);
        // the destination rectangle (either corner order) within the target and the scissor
        double x0 = MIN(c->d.x0, c->d.x1), x1 = MAX(c->d.x0, c->d.x1), y0 = MIN(c->d.y0, c->d.y1), y1 = MAX(c->d.y0, c->d.y1);
        if (R.has_sc) { x0 = MAX(x0, (double)R.sc.x); y0 = MAX(y0, (double)R.sc.y); x1 = MIN(x1, (double)R.sc.x + R.sc.w); y1 = MIN(y1, (double)R.sc.y + R.sc.h); }
        x0 = MAX(x0, 0.0); y0 = MAX(y0, 0.0); x1 = MIN(x1, (double)tw); y1 = MIN(y1, (double)th);
        NSUInteger sx = (NSUInteger)ceil(x0 - 0.5), sy = (NSUInteger)ceil(y0 - 0.5), ex = (NSUInteger)ceil(x1 - 0.5), ey = (NSUInteger)ceil(y1 - 0.5);   // pixels whose centres are inside
        if (ex <= sx || ey <= sy) continue;
        int ua_whole = lv == 0 && sx == 0 && sy == 0 && ex == tw && ey == th && (wm & mtl_pf_chmask(d.pixelFormat)) == mtl_pf_chmask(d.pixelFormat);
        if (lv == 0 && !ua_whole) ua_before_read(rt, d);
        id<MTLBuffer> pb; size_t po = arena_alloc(32, &pb);
        if (!pb) { RED_ONCE(127, "DrawTexture: no argument block"); return; }
        float *q = (float *)((uint8_t *)pb.contents + po);
        q[0] = c->d.x0; q[1] = c->d.y0; q[2] = (c->s.x1 - c->s.x0) / dw; q[3] = (c->s.y1 - c->s.y0) / dh;
        q[4] = c->s.x0; q[5] = c->s.y0; q[6] = (float)t.width; q[7] = (float)t.height;
        MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new]; MTLRenderPassColorAttachmentDescriptor *a = rp.colorAttachments[0];
        a.texture = d; a.level = lv; a.slice = sl; a.loadAction = fam_is_valid(d) ? MTLLoadActionLoad : MTLLoadActionClear; a.clearColor = MTLClearColorMake(0, 0, 0, 0); a.storeAction = MTLStoreActionStore;
        enc_close_blit();   // (a fill or the previous target's copies, above)
        id<MTL4RenderCommandEncoder> en = enc_r_begin(rp);
        [en setArgumentTable:at atStages:MTLRenderStageFragment];
        [at setTexture:t.gpuResourceID atIndex:0]; [at setSamplerState:ss.gpuResourceID atIndex:0]; at_addr(at, pb.gpuAddress + po, 0, "draw texture table slot", 0);
        [en setViewport:(MTLViewport){0, 0, tw, th, 0, 1}];
        [en setScissorRect:(MTLScissorRect){sx, sy, ex - sx, ey - sy}];
        [en setRenderPipelineState:ps]; [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; enc_r_end(en);
        fam_mark_valid(d);
        { NVNcopyRegion rr = {(int)sx, (int)sy, 0, (int)(ex - sx), (int)(ey - sy), 1}; gsb_store(rt, d, (unsigned)lv, (unsigned)sl, 1, &rr); if (paired) bcp_after_to(rt, &pair, (unsigned)lv, (unsigned)sl, &rr); if (lv == 0) ua_note_write(rt, d, 0, 0); }
        PD("T %llu draw texture id %d → target %d ser=%llu region %g,%g..%g,%g from %g,%g..%g,%g", g_stat_pass, (int)(c->h & 0xfffff), k, (unsigned long long)rt->serial, c->d.x0, c->d.y0, c->d.x1, c->d.y1, c->s.x0, c->s.y0, c->s.x1, c->s.y1);
        { static int once; if (!once++) MLOG("DrawTexture: first case %gx%g texels of a %lux%lu texture (format %lu) → %gx%g pixels of target %d (%lux%lu, format %lu)", c->s.x1 - c->s.x0, c->s.y1 - c->s.y0,
                                            (unsigned long)t.width, (unsigned long)t.height, (unsigned long)t.pixelFormat, dw, dh, k, (unsigned long)tw, (unsigned long)th, (unsigned long)d.pixelFormat); }
    }
    args_dirty_all(); g_dss_dirty = 1; PSO_DIRTY();
}
