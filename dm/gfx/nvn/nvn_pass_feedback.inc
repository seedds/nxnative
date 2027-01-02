// Same-pass tile feedback, depth self-sampling, and bounded depth snapshots (included by nvn_mtl.m).
// ---- Same-pass feedback read from the tile ----
// A draw whose every sample of an attachment of its open pass is a projective sample at its vertex shader's clip → screen varying (scr_proof), or a sample at its pixel position times
// 1 / the target's size (fpos_proof), reads this pixel of the attachment:
// on Apple's GPUs the readable-tile version (<key>_bf, dmsh_fetch.py) reads it from the tile ([[color(k)]]), which holds every earlier fragment of the pass in order. That is what NVN
// guarantees such a draw after a barrier (and one of the values it leaves undefined without one), so the draw needs no snapshot and the pass goes on. Breath of the Wild's and Tears
// of the Kingdom's G-buffer decals (4d3d5a4408c2e8d9, 7d1b1cac266f08f2) sample their targets so, and Splatoon Raiders' ink stamps their ink map (6a5b76a60670e513, a pass and a full
// 80 MB snapshot each before, GitHub #1063). Only in an open pass (its formats name the pipeline) or the pass the draw opens once its formats are learned (fb_early_after), only a single-level 2D view
// that is the attachment's level and layer in its own format with no channel mapping beyond filling missing channels (sw_tile), and not with the alpha test, a logic operation, multisampling, or a geometry or slice-merged draw. The pipeline is built in the background on first use, as sm_amp_get does: until it is there the draw
// takes a snapshot, so no frame waits for the compiler. lmap is the identity over the shader's outputs (an attachment it does not write keeps its content, as in pso_desc)
static int fb_tile_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_FB_TILE"); v = !(e && !strcmp(e, "0")); if (!v) MLOG("same-pass feedback sampling: no tile reads (DM_NVN_FB_TILE=0)"); } return v; }
static int geo_drawing(void);   // a draw of the geometry path (nvn_geometry.inc), whose pipeline is its own
static int mtk_drawing(void);   // a native task/mesh draw (nvn_geometry.inc)
static int pv_mesh_drawing(void);   // a draw of the pre-Apple10 LDTRAM mesh fallback (nvn_pv_mesh.inc)
static uint64_t g_fb_tile_draws, g_fb_tile_wait, g_fb_tseq; static id<MTLFunction> g_fb_tfn; static uint8_t g_fb_tlmap[8]; static pso_fz_desc g_fb_tdesc;
enum { FB_TP_MAX = 256 };
static struct { pso_key k; id<MTLRenderPipelineState> ps; int done; } g_fb_tp[FB_TP_MAX]; static int g_fb_tp_n; static os_unfair_lock g_fb_tp_lock = OS_UNFAIR_LOCK_INIT;
// A draw that opens its pass (no pass open at fb_tile_plan) can read the tile too: the pass loads the attachment, or clears it to what a waiting clear gave it, so the tile holds what a
// snapshot would. Its pipeline is named by the formats of a pass that is not open yet, so they are learned: the first such draw of a program on a set of targets that samples an
// attachment it writes takes its snapshot and notes the pass rp_begin_ex opened for it (fb_early_after); later ones plan with those formats and are checked against the pass that
// really opened. One that differs (another depth / stencil mode, an added attachment) ends that pass, takes the snapshot and opens it again, and after three of those the entry plans
// no more. Breath of the Wild opened about 3.75 passes a frame with such a draw, each a full-size copy (0.45 ms of a 6 ms frame on an M4 Max, 8% of the submit thread's
// instructions). DM_NVN_FB_TILE_EARLY=0: those draws take snapshots, as before
typedef struct { uint32_t cfmt[8], dfmt, sfmt, samples, tw, th; } fb_pinfo;
static struct { uint64_t key; fb_pinfo pi; uint8_t ok, fails; } g_fb_el[64];
static uint64_t g_fb_early_seq, g_fb_learn_seq, g_fb_early_key, g_fb_early_n, g_fb_early_miss; static int g_fb_noearly;
static int fb_early_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_FB_TILE_EARLY"); v = !(e && !strcmp(e, "0")); if (!v) MLOG("same-pass feedback sampling: a draw that opens its pass takes a snapshot (DM_NVN_FB_TILE_EARLY=0)"); } return v; }
static uint64_t fb_early_keyof(NvProg *pr) {
    uint64_t h = 0x9e3779b97f4a7c15ull ^ (uint64_t)(uintptr_t)pr->sh[0];
#define FB_MIX(v) (h = (h ^ (uint64_t)(v)) * 0xff51afd7ed558ccdull, h ^= h >> 29)
    FB_MIX((uintptr_t)pr->sh[1]); FB_MIX(R.rt.n);
    for (int k = 0; k < R.rt.n && k < 8; k++) { FB_MIX(R.rt.color[k] ? R.rt.color[k]->serial : 0); FB_MIX(R.rt.color[k] && R.rt.has_cview[k] && R.rt.cview[k].set_levels ? R.rt.cview[k].base_level + 1 : 0); }
    FB_MIX(R.rt.depth ? R.rt.depth->serial : 0);
#undef FB_MIX
    return h ? h : 1;
}
static void fb_pinfo_now(fb_pinfo *pi) { memset(pi, 0, sizeof *pi); memcpy(pi->cfmt, g_pass.cfmt, sizeof pi->cfmt); pi->dfmt = g_pass.dfmt; pi->sfmt = g_pass.sfmt; pi->samples = g_pass.samples; pi->tw = (uint32_t)g_pass.tw; pi->th = (uint32_t)g_pass.th; }
// After rp_begin_ex opened the pass of a draw fb_tile_plan met with none open. 0: the draw planned a tile read for a pass that is not this one (the caller goes back to a snapshot)
static int fb_early_after(void) {
    if (g_fb_learn_seq == g_draw_seq) { g_fb_learn_seq = 0; __typeof__(g_fb_el[0]) *e = &g_fb_el[g_fb_early_key & 63];
        if (e->key != g_fb_early_key) { e->key = g_fb_early_key; e->fails = 0; } fb_pinfo_now(&e->pi); e->ok = !g_rp.sm_pass; return 1; }
    if (g_fb_early_seq != g_draw_seq) return 1;
    g_fb_early_seq = 0; __typeof__(g_fb_el[0]) *e = &g_fb_el[g_fb_early_key & 63]; fb_pinfo now; fb_pinfo_now(&now);
    if (e->key == g_fb_early_key && !g_rp.sm_pass && !memcmp(&now, &e->pi, sizeof now)) { g_fb_early_n++; return 1; }   // NOLINT(bugprone-suspicious-memory-comparison): fb_pinfo_now zeroes the whole struct first
    if (e->key == g_fb_early_key) { e->pi = now; if (e->fails < 255) e->fails++; }
    g_fb_early_miss++;
    static int once; if (!once++) MLOG("same-pass feedback sampling: a draw planned a tile read for the pass it opens, and another pass opened (formats, size or a slice-merged pass); it takes a snapshot (first case pass %llu)", g_stat_pass);
    return 0;
}
static int fb_tile_ready(NvShader *vs, NvShader *fs, id<MTLFunction> fn, const uint8_t lmap[8], const pso_fz_desc *fz, const fb_pinfo *pi) {
    const uint8_t *l0 = g_pso_lmap; g_pso_lmap = lmap;   // the key pso_get makes for this draw (atest_key and lop_key read the mapping)
    pso_key k; pso_key_fill(&k, vs, fs, pi->cfmt, pi->dfmt, pi->sfmt, pi->samples, 1); g_pso_lmap = l0;
    memcpy(k.lmap, lmap, 8); k.fsfn = (__bridge void *)fn;
    if (hm_get_id(&g_pso, &k)) return 1;
    os_unfair_lock_lock(&g_fb_tp_lock); int i = 0; for (; i < g_fb_tp_n; i++) if (!memcmp(&g_fb_tp[i].k, &k, sizeof k)) break;   // NOLINT(bugprone-suspicious-memory-comparison): pso_key_fill zeroes the whole key first, padding included (as for sm_amp_get's table)
    if (i < g_fb_tp_n) { id ps = g_fb_tp[i].done ? g_fb_tp[i].ps : nil; os_unfair_lock_unlock(&g_fb_tp_lock);
        if (!ps) return 0;   // building, or failed (its snapshot stays)
        hm_put_id(&g_pso, &k, ps);
        pso_skey sk; char shex[sizeof sk * 2 + 1]; pso_skey_from(&k, vs, fs, 1, fz, &sk); pso_skey_hex(&sk, shex); pso_record("R\t%s\n", shex); pso_user_record("R\t%s\n", shex);   // prewarmed next time (kind 1: bf_fn)
        return 1; }
    if (g_fb_tp_n >= FB_TP_MAX) { os_unfair_lock_unlock(&g_fb_tp_lock); static int once; if (!once++) MLOG("same-pass feedback sampling: %d tile-reading pipelines built; later ones keep the snapshot", FB_TP_MAX); return 0; }
    g_fb_tp[i].k = k; g_fb_tp[i].ps = nil; g_fb_tp[i].done = 0; g_fb_tp_n++; os_unfair_lock_unlock(&g_fb_tp_lock);
    MTLRenderPipelineDescriptor *d = pso_desc(&k, vs, fs, fn, 1); uint64_t off = pso_off(&k, fs, 1); sb_pair sb = sb_pair_of(&k, vs, fs);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ @autoreleasepool { NSError *e = nil; id<MTLRenderPipelineState> ps = pso_build_ex_sb(d, off, sb, &e, 1, NULL);
        if (!ps) MLOG("[RED] same-pass feedback sampling: no tile-reading pipeline for vertex %s fragment %s: %s (its draws keep the snapshot)", vs->key, fs->key, e.localizedDescription.UTF8String);
        os_unfair_lock_lock(&g_fb_tp_lock); g_fb_tp[i].ps = ps; g_fb_tp[i].done = 1; os_unfair_lock_unlock(&g_fb_tp_lock); } });
    return 0;
}
// The bindings of sh that name a texture or an image (a slot, a handle in a uniform buffer, a table or a pool), as indices into rf.b in its order. The checks every draw makes of
// the textures it reads (fb_depth_rule, fb_prepare, ubd_conflict_textures) walk these alone: a material's fragment shader has two sampler bindings and more beside each texture
// (docs/reference/frame-rate.md, "Per-draw checks walked every reflected binding"). Made once a shader.
// lists_nb is stored last with release and read with acquire, so a thread that sees it set also sees both lists; the lists are made under g_sh_lists_lock, so two threads that both find them missing do not write them at once
static os_unfair_lock g_sh_lists_lock = OS_UNFAIR_LOCK_INIT;
static __attribute__((noinline)) void sh_lists_make(__unsafe_unretained NvShader *sh) {
    os_unfair_lock_lock(&g_sh_lists_lock);
    if (__atomic_load_n(&sh->lists_nb, __ATOMIC_ACQUIRE) == sh->rf.nb + 1) { os_unfair_lock_unlock(&g_sh_lists_lock); return; }   // another thread made them meanwhile
    int n = 0, m = 0, dn = 0, unk = 0;
    uint16_t dsr_um = 0, fb_um = 0;
    int dsr_bad = sh->rf.dyn || sh->rf.pool || sh->rf.htab;
    int fb_ok = !(sh->rf.dyn || sh->rf.pool || sh->rf.htab);
    uint8_t tidx[NVN_REFL_MAXB], bidx[NVN_REFL_MAXB], didx[NVN_REFL_MAXB];
    for (int i = 0; i < sh->rf.nb && i < NVN_REFL_MAXB; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        switch (b->kind) {
            case NVN_RB_TEX: case NVN_RB_TBUF: case NVN_RB_TEXU: case NVN_RB_TBUFU: case NVN_RB_IMG: case NVN_RB_IMGU: case NVN_RB_IMGQ:
            case NVN_RB_TEXD: case NVN_RB_TEXA: case NVN_RB_TEXP: case NVN_RB_TEXH: case NVN_RB_IMGP: tidx[n++] = (uint8_t)i; break;   // every kind ubd_conflict_textures, fb_prepare and fb_depth_rule act on (t_binding_lists)
            default: break;
        }
        switch (b->kind) {   // what ubd_conflict_sh looks at beside the textures: a buffer by slot or by address, global memory, a handle or an address kept in a uniform buffer
            case NVN_RB_CBUF: case NVN_RB_SBUFP: case NVN_RB_UBOP: case NVN_RB_GMEM:
            case NVN_RB_TEXU: case NVN_RB_SAMPU: case NVN_RB_SBUFU: case NVN_RB_SBUFQ: case NVN_RB_IMGU: case NVN_RB_TBUFU: bidx[m++] = (uint8_t)i; break;
            default: break;
        }
        switch (b->kind) {   // every binding draw_samples_rt inspects
            case NVN_RB_TEX: case NVN_RB_TBUF: case NVN_RB_IMG:
            case NVN_RB_TEXU: case NVN_RB_TBUFU: case NVN_RB_IMGU: case NVN_RB_SBUFU:
            case NVN_RB_SBUFP: case NVN_RB_SBUFQ: case NVN_RB_GMEM:
            case NVN_RB_TEXA: case NVN_RB_TEXD: case NVN_RB_TEXH: case NVN_RB_TEXP: case NVN_RB_IMGQ: case NVN_RB_IMGP:
                didx[dn++] = (uint8_t)i; break;
            default: break;
        }
        if (b->kind == NVN_RB_TEXU || b->kind == NVN_RB_TBUFU || b->kind == NVN_RB_IMGU || b->kind == NVN_RB_SBUFU) {
            if ((unsigned)b->reg < 16) dsr_um |= (uint16_t)(1u << b->reg); else dsr_bad = 1;
            if (b->soff) { if ((unsigned)b->sreg < 16) dsr_um |= (uint16_t)(1u << b->sreg); else if (b->sreg != DMSH_SREG_C2) dsr_bad = 1; }
        } else if (b->kind == NVN_RB_SBUFQ || b->kind == NVN_RB_GMEM || b->kind == NVN_RB_IMGQ) {
            dsr_bad = 1;
        }
        if (b->kind == NVN_RB_TEXU) {
            if ((unsigned)b->reg < 16) fb_um |= (uint16_t)(1u << b->reg); else fb_ok = 0;
            if (b->soff) { if ((unsigned)b->sreg < 16) fb_um |= (uint16_t)(1u << b->sreg); else if (b->sreg != DMSH_SREG_C2) fb_ok = 0; }
        } else if (b->kind == NVN_RB_TEXA || b->kind == NVN_RB_TEXD || b->kind == NVN_RB_TEXH || b->kind == NVN_RB_TEXP || b->kind == NVN_RB_IMGP || b->kind == NVN_RB_IMGU || b->kind == NVN_RB_IMGQ) {
            fb_ok = 0;
        }
        if (b->kind == NVN_RB_SBUFP || b->kind == NVN_RB_SBUFU || b->kind == NVN_RB_SBUFQ || b->kind == NVN_RB_GMEM) unk = 1;
    }
    size_t sz = (size_t)n + (size_t)m + (size_t)dn;
    if (!sz) {
        free(sh->lists_buf); sh->lists_buf = NULL;
        sh->tex_idx = NULL; sh->buf_idx = NULL; sh->dsr_idx = NULL;
    } else {
        uint8_t *buf = realloc(sh->lists_buf, sz);
        if (!buf) { os_unfair_lock_unlock(&g_sh_lists_lock); MDIE("shader binding list allocation failed"); }
        sh->lists_buf = buf;
        if (n) memcpy(buf, tidx, (size_t)n);
        if (m) memcpy(buf + n, bidx, (size_t)m);
        if (dn) memcpy(buf + n + m, didx, (size_t)dn);
        sh->tex_idx = n ? buf : NULL;
        sh->buf_idx = m ? buf + n : NULL;
        sh->dsr_idx = dn ? buf + n + m : NULL;
    }
    sh->tex_n = (uint8_t)n; sh->buf_n = (uint8_t)m; sh->dsr_n = (uint8_t)dn; sh->has_unk_buf = (uint8_t)unk;
    sh->dsr_ubo_mask = dsr_um; sh->dsr_ubo_bad = (uint8_t)dsr_bad;
    sh->fb_texu_mask = fb_um; sh->fb_texu_ok = (uint8_t)fb_ok;
    __atomic_store_n(&sh->lists_nb, (int16_t)(sh->rf.nb + 1), __ATOMIC_RELEASE);
    os_unfair_lock_unlock(&g_sh_lists_lock);
}
static inline void sh_lists(__unsafe_unretained NvShader *sh) { if (__builtin_expect(__atomic_load_n(&sh->lists_nb, __ATOMIC_ACQUIRE) != sh->rf.nb + 1, 0)) sh_lists_make(sh); }
static inline int sh_tex_list(__unsafe_unretained NvShader *sh, const uint8_t **l) { sh_lists(sh); *l = sh->tex_idx; return sh->tex_n; }
static inline int sh_buf_list(__unsafe_unretained NvShader *sh, const uint8_t **l) { sh_lists(sh); *l = sh->buf_idx; return sh->buf_n; }
static inline int big_or_vspan_pending(void) {
    return atomic_load_explicit(&g_big_chunked_n, memory_order_relaxed) != 0 ||
           atomic_load_explicit(&g_dead_span_n, memory_order_relaxed) != 0;
}
// Pre-promote any chunked large pool (or drain retired REACH_SPANs) that a shader's unknown-length bindings (size=0 SBUFP / SBUFU / SBUFQ / GMEM) will touch, before a render or compute encoder opens, so old chunks/spans are drained and freed first.
static void big_prepare_shader(__unsafe_unretained NvShader *sh, int nvn_stage) {
    if (!sh || !big_or_vspan_pending()) return;
    sh_lists(sh);
    int dead_span = atomic_load_explicit(&g_dead_span_n, memory_order_relaxed) != 0;
    if (!sh->has_unk_buf && !dead_span) return;
    int gm = 0;
    for (int i = 0; i < sh->buf_n; i++) {
        const nvn_rbind *b = &sh->rf.b[sh->buf_idx[i]];
        if (b->kind == NVN_RB_SBUFP) {
            if (b->reg < 16) {
                const p_bind_buf *u = &S.ssbo[nvn_stage][b->reg];
                if (u->addr && !u->size) big_prepare_addr(u->addr, "SBUFP size=0");
                else if (dead_span && u->addr && u->size >= VSPAN_DRAIN_MIN) {
                    uintptr_t dlo = 0, dhi = 0;
                    if (vspan_needs_drain_range(u->addr, u->size, &dlo, &dhi)) vspan_drain(dlo, dhi);
                }
            }
        } else if (b->kind == NVN_RB_SBUFU) {
            uint64_t addr = 0; ubo_read(nvn_stage, b->reg, b->off, 8, &addr);
            big_prepare_addr(ucb_handle_addr(addr), "SBUFU");
        } else if (b->kind == NVN_RB_SBUFQ) {
            uint64_t addr = 0; const uint8_t *pb = S.push[nvn_stage == 5 ? 1 : 0];
            if (b->off + 8u <= sizeof S.push[0]) memcpy(&addr, pb + b->off, 8);
            big_prepare_addr(ucb_handle_addr(addr), "SBUFQ");
        } else if (b->kind == NVN_RB_GMEM) {
            gm = 1;
        }
    }
    if (gm) big_prepare_gmem();
}
static void big_prepare_draw(__unsafe_unretained NvProg *pr, const p_draw_idx *di) {
    if (!big_or_vspan_pending()) return;
    if (di && di->ind) big_prepare_addr(di->ibuf, "indirect index buffer");
    if (!pr) return;
    for (int st = 0; st < 5; st++) if (pr->sh[st]) big_prepare_shader(pr->sh[st], st);
}
static int big_prog_needs_promote(__unsafe_unretained NvProg *pr) {
    if (!pr || !big_or_vspan_pending()) return 0;
    int dead_span = atomic_load_explicit(&g_dead_span_n, memory_order_relaxed) != 0;
    for (int st = 0; st < 5; st++) {
        NvShader *sh = pr->sh[st];
        if (!sh) continue;
        sh_lists(sh);
        if (!sh->has_unk_buf && !dead_span) continue;
        for (int i = 0; i < sh->buf_n; i++) {
            const nvn_rbind *b = &sh->rf.b[sh->buf_idx[i]];
            if (b->kind == NVN_RB_SBUFP) {
                if (b->reg < 16 && S.ssbo[st][b->reg].addr) {
                    if (!S.ssbo[st][b->reg].size) {
                        if (big_chunk_mem_for_addr(S.ssbo[st][b->reg].addr) || vspan_needs_drain_addr(S.ssbo[st][b->reg].addr, NULL, NULL)) return 1;
                    } else if (dead_span && S.ssbo[st][b->reg].size >= VSPAN_DRAIN_MIN &&
                               vspan_needs_drain_range(S.ssbo[st][b->reg].addr, S.ssbo[st][b->reg].size, NULL, NULL)) {
                        return 1;
                    }
                }
            } else if (b->kind == NVN_RB_SBUFU) {
                uint64_t addr = 0; ubo_read(st, b->reg, b->off, 8, &addr);
                uint64_t a = ucb_handle_addr(addr);
                if (big_chunk_mem_for_addr(a) || vspan_needs_drain_addr(a, NULL, NULL)) return 1;
            } else if (b->kind == NVN_RB_SBUFQ) {
                uint64_t addr = 0; const uint8_t *pb = S.push[0];
                if (b->off + 8u <= sizeof S.push[0]) memcpy(&addr, pb + b->off, 8);
                uint64_t a = ucb_handle_addr(addr);
                if (big_chunk_mem_for_addr(a) || vspan_needs_drain_addr(a, NULL, NULL)) return 1;
            } else if (b->kind == NVN_RB_GMEM) {
                if (big_gmem_needs_promote()) return 1;
            }
        }
    }
    return 0;
}
// The texture slots (bit per slot 0-255) whose attachment this draw reads from the tile; 0 = none (then g_fb_tfn and the rest are not this draw's)
// The game's last fragment-ordering barrier in this target sequence had ORDER_FRAGMENTS_TILED without ORDER_FRAGMENTS or ORDER_PRIMITIVES: by NVN's contract, later fragments
// read earlier results only at their own position, so a sample of an attachment that the chain could not prove is this pixel's ('tiled' fetch calls, for shaders bf_want.tsv lists)
// is read from the tile. Xenoblade Chronicles: Definitive Edition's ground and character blend decals (7c3deb5ce82631c6, 2fb171bd248a8982 and others) put 0x14
// (ORDER_FRAGMENTS_TILED | INVALIDATE_TEXTURE) before each draw that samples the 5-target G-buffer it writes, and their screen position comes from a projection the chain cannot
// follow. DM_NVN_FB_TILED=0 turns it off; ab alternates with DM_AB
static int g_fb_tiled_mode = -1;
static int fb_tiled_on(void) {
    if (g_fb_tiled_mode < 0) {
        g_fb_tiled_mode = sw_mode("DM_NVN_FB_TILED", 1);
        if (!g_fb_tiled_mode) MLOG("DM_NVN_FB_TILED=0: samples after a tiled barrier that the chain could not prove read a snapshot");
    }
    return sw_on(g_fb_tiled_mode);
}
static int fb_tile_plan(__unsafe_unretained NvProg *pr, uint32_t wm, uint64_t tile[4]) {
    __unsafe_unretained NvShader *vs = pr->sh[0], *fs = pr->sh[1]; memset(tile, 0, 4 * sizeof *tile);   // the program holds them (no retain and release a draw)
    int tiled_ok = g_fb_tiled_bar && fb_tiled_on() && !pr->sh[2] && !pr->sh[3] && !pr->sh[4];
    if (g_fb_mode != 1 || !vs || !fs->rf.nfc || !fs->rf.bf || (!(fs->rf.fc_proj | fs->rf.fc_fpos) && !tiled_ok) || !fs->rf.color_known || !fs->rf.nfo || !fb_tile_on()) return 0;
    fb_pinfo pi; int learn = 0;
    if (g_enc) { fb_pinfo_now(&pi); if (g_rp.sm_pass) return 0; }
    else {   // the draw opens its pass: the formats learned for this program on these targets (fb_early_after)
        if (!fb_early_on() || g_fb_noearly) return 0;
        uint64_t key = fb_early_keyof(pr); __typeof__(g_fb_el[0]) *e = &g_fb_el[key & 63]; g_fb_early_key = key;
        if (e->key != key) { learn = 1; memset(&pi, 0, sizeof pi); }   // not learned yet: noted below, once the draw is seen to sample an attachment it writes
        else if (!e->ok || e->fails >= 3) return 0;
        else pi = e->pi;
    }
    uint32_t cls;
    if (atest_on() || lop_on() || pi.samples > 1 || S.rast_discard || geo_drawing() || pv_mesh_drawing() || ((S.color.blend_en & 1) && blend_reads_src1(adv_blend(S.blend[0]))) || (!learn && pso_cls_cfmt(pi.cfmt, fs, &cls))) return 0;
    NSUInteger W = pi.tw, H = pi.th;
    uint64_t cloc[8] = {0}; const void *croot[8] = {0};
    int rtn = R.rt.n < 8 ? R.rt.n : 8;
    for (int k = 0; k < rtn; k++) if (R.rt.color[k] && ((wm | g_fb_wmask) >> k & 1)) cloc[k] = tex_loc_tag(R.rt.color[k]);
    int fx[32]; for (int i = 0; i < 32; i++) fx[i] = -1; uint8_t fbmask = 0;
    for (int i = 0; i < fs->rf.nb; i++) { const nvn_rbind *b = &fs->rf.b[i]; if (b->kind != NVN_RB_TEX || b->reg >= NTEX) continue;
        int tid = bound_tex_id(bound_tex(1, b->reg)); if (tid < 0) continue; uint64_t ser = tid_ser(tid); if (!ser) continue;
        uint64_t tloc = tid_loc(tid);
        uint8_t att = 0;
        for (int k = 0; k < rtn; k++) if (R.rt.color[k] && ((wm | g_fb_wmask) >> k & 1) &&
            (R.rt.color[k]->serial == ser || (cloc[k] && tloc == cloc[k] && fb_tid_aliases_rt(tid, R.rt.color[k], &croot[k])))) att |= (uint8_t)(1u << k);
        if (!att) continue;   // the texture only when it is an attachment this pass wrote, under g_rmu, and still the ID's
        os_unfair_lock_lock(&g_rmu); void *tv = NULL; if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && g_treg[tid].t.serial == ser) tex_fast_rid(tid, &tv); id<MTLTexture> t = (__bridge id<MTLTexture>)tv; os_unfair_lock_unlock(&g_rmu);
        if (!t) continue;
        for (int k = 0; k < rtn; k++) { if (!(att >> k & 1)) continue;   // nothing in this pass wrote it: read directly, as before
            if (learn) { g_fb_learn_seq = g_draw_seq; return 0; }   // its snapshot this time; fb_early_after notes the pass that opens (most draws that open a pass sample no attachment of it, and learn nothing)
            uint64_t aser; int lv, sl; rt_sub(&R.rt, k, &aser, &lv, &sl);
            NSUInteger tl = 0, ts = 0; id<MTLTexture> base = fb_mtl_root_off(t, &tl, &ts);
            if (t.textureType != MTLTextureType2D || t.mipmapLevelCount != 1 || t.sampleCount != 1 || tl != (NSUInteger)lv
                || ts != (NSUInteger)sl || t.pixelFormat != (MTLPixelFormat)pi.cfmt[k] || b->dtt != MTLTextureType2D
                || pf_int_kind(t.pixelFormat)   // an integer attachment: the readable-tile version reads every attachment as float, which violates Metal's type contract and crashes MTLCompilerService (pso_fz_valid)
                || !sw_tile(t)
                || MAX(base.width >> lv, 1ul) != W || MAX(base.height >> lv, 1ul) != H || (fs->rf.bf->fc_mixed[b->reg >> 6] >> (b->reg & 63) & 1)) break;
            int any = 0, ok = 1;
            for (int c = 0; c < fs->rf.nfc; c++) if (fs->rf.bf->fc_reg[c] == b->reg) {
                int c_ok = (fs->rf.fc_fpos >> c & 1) ? (fpos_proof(fs, c, W, H) || tiled_ok)
                         : (fs->rf.fc_proj >> c & 1) ? (scr_proof(pr, fs->rf.bf->fc_locn[c], W, H) || tiled_ok)
                         : tiled_ok;   // fc_tiled or plain varying_locn: read from tile only under ORDER_FRAGMENTS_TILED
                if (c_ok) any = 1; else ok = 0;
            }
            if (!ok || !any) break;
            for (int c = 0; c < fs->rf.nfc; c++) if (fs->rf.bf->fc_reg[c] == b->reg) fx[c] = k;
            fbmask |= (uint8_t)(1u << k); tile[b->reg >> 6] |= 1ull << (b->reg & 63);
            break; } }
    if (!fbmask) return 0;
    uint8_t lmap[8]; memset(lmap, 0xff, 8); for (int q = 0; q < 8; q++) if (fs->rf.color_mask >> q & 1) lmap[q] = (uint8_t)q;
    pso_fz_desc d; memset(&d, 0, sizeof d); d.kind = 1; d.fbmask = fbmask; for (int i = 0; i < 32; i++) d.fx[i] = (int8_t)fx[i];
    id<MTLFunction> fn = bf_fn(fs, fx, fbmask, lmap);
    if (!fn || !fb_tile_ready(vs, fs, fn, lmap, &d, &pi)) { g_fb_tile_wait += fn != nil; memset(tile, 0, 4 * sizeof *tile); return 0; }
    g_fb_tfn = fn; memcpy(g_fb_tlmap, lmap, 8); g_fb_tdesc = d;
    if (!g_enc) g_fb_early_seq = g_draw_seq;
    return 1;
}
// The levels a draw's sampler lets it fetch through texture slot reg (combined handle's sampler sid), counted from the view's base and capped at its last level n - 1: *lo to *hs carry
// weight, *hi also a level a linear mip filter fetches at weight 0 (the one above an integer LOD). 0 when unknown: only a combined handle's sampler (the shader's SAMPT binding of the
// same slot) is known here. The sampler's minimum and maximum LOD clamp whatever LOD the shader asks for (an explicit one too); without a mip filter it reads the base level. A texel
// fetch names its level without the sampler: the slot's reads are taken as samples
static int fb_reach(__unsafe_unretained const NvShader *fs, unsigned reg, int sid, int n, int *lo, int *hs, int *hi) {
    int combined = 0; for (int j = 0; j < fs->rf.nb && !combined; j++) combined = fs->rf.b[j].kind == NVN_RB_SAMPT && fs->rf.b[j].reg == reg;
    if (!combined || sid <= 0 || n < 1) return 0;
    os_unfair_lock_lock(&g_rmu); int ok = sid < g_nsreg && g_sreg_ok[sid]; samp_par sp = ok ? g_sreg[sid] : (samp_par){0}; os_unfair_lock_unlock(&g_rmu);
    if (!ok) return 0;
    if (sp.minf < 2) { *lo = *hs = *hi = 0; return 1; }   // minf 0, 1: no mip filter
    if (isnan(sp.lod_min) || isnan(sp.lod_max)) return 0;
    float lod_min, lod_max; samp_lod_clamp(sp.lod_min, sp.lod_max, &lod_min, &lod_max);
    float a = fminf(lod_min, 16.f), b = fminf(lod_max, 16.f);
    int l = (int)floorf(a), s = (int)ceilf(b), h = sp.minf >= 4 ? (int)floorf(b) + 1 : s;   // minf 4, 5: linear mip filter
    *lo = MIN(l, n - 1); *hs = MIN(s, n - 1); *hi = MIN(MAX(h, s), n - 1);
    return 1;
}
void mtl_fb_stats(uint64_t *snaps, uint64_t *reused, uint64_t *tile, uint64_t *wait) { *snaps = g_fb_count; *reused = g_fb_reuse; *tile = g_fb_tile_draws; *wait = g_fb_tile_wait; }   // the power line's feedback counts (hle_nvn.c)
// Look at the view encode_args will bind. Unknown views and images must retain both plane dependencies.
// When single-slot encode_args replaces a mismatched texture type with a typed zero dummy (tex_fit), the draw never reads the attachment.
static uint32_t fb_depth_planes_ex(int tid, uint64_t ser, const nvn_rbind *b) {
    os_unfair_lock_lock(&g_rmu);
    void *view = NULL; uint32_t vpf = (uint32_t)MTLPixelFormatInvalid;
    int dummy = 0;
    if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && g_treg[tid].t.serial == ser) {
        tex_fast_rid_meta(tid, &view, NULL, &vpf);
        if (view && b && b->kind == NVN_RB_TEX)
            dummy = tex_fit_dummy_kind((__bridge id<MTLTexture>)view, (MTLTextureType)b->dtt, b->f1d);
    }
    MTLPixelFormat format = view ? (MTLPixelFormat)vpf : MTLPixelFormatInvalid;
    os_unfair_lock_unlock(&g_rmu);
    if (dummy) return 0;
    switch (format) {
        case MTLPixelFormatDepth16Unorm: case MTLPixelFormatDepth32Float: case MTLPixelFormatDepth32Float_Stencil8: return FB_DS_DEPTH;
        case MTLPixelFormatStencil8: case MTLPixelFormatX32_Stencil8: return FB_DS_STENCIL;
        default: return FB_DS_BOTH;
    }
}
static uint32_t fb_depth_planes(int tid, uint64_t ser) { return fb_depth_planes_ex(tid, ser, NULL); }
// Which planes the fragment shader's uniform handles (TEXU) read: resolve as encode_args reads them. Fire Emblem Fortune's Weave's
// decals are bindless and write depth; taking every bindless shader as a depth reader ended the pass before each of them (about 30 passes a frame, each loading and storing four targets).
// texa: whether a table of handles in c2 (TEXA), not read here, counts as naming it
static uint32_t fb_texu_reads(ubo_local_rc *urc, __unsafe_unretained NvShader *fs, const tex_t *rt, uint64_t rt_loc, const void **rt_root, int texa) {
    uint64_t ser = rt->serial;
    uint32_t planes = 0;
    const uint8_t *texs; int ntexs = sh_tex_list(fs, &texs);
    for (int ti = 0; ti < ntexs; ti++) { const nvn_rbind *b = &fs->rf.b[texs[ti]]; if (b->kind == NVN_RB_TEXA) { if (texa) return FB_DS_BOTH; continue; }
        if (b->kind == NVN_RB_TEXH) { __unsafe_unretained id<MTLBuffer> pb = nil; int hit = 0;   // a table of a uniform buffer's handles: its serials (and aliased roots sharing {pool, off})
            os_unfair_lock_lock(&g_rmu); htab_gpu(1, b, &pb);
            const uint32_t *hw = (const uint32_t *)g_htab_last->copy;
            for (uint32_t k = 0; k < g_htab_last->n && !hit; k++) {
                uint64_t es = g_htab_last->ser[k];
                if (!es) continue;
                if (es == ser) { hit = 1; break; }
                if (rt_loc && hw) {
                    int htid = ubo_tex_id(hw[k * 2]);
                    if (htid >= 0 && tid_loc(htid) == rt_loc && fb_tid_aliases_rt_locked(htid, rt, rt_root)) hit = 1;
                }
            }
            os_unfair_lock_unlock(&g_rmu);
            if (hit) return FB_DS_BOTH; continue; }
        if (b->kind != NVN_RB_TEXU) continue;
        for (int k = 0; k < (b->n ? b->n : 1); k++) {
            int tid = ubo_tex_id(b->n ? ubo_local_handle(urc, 1, b->reg, b->off + 8 * k) : ubo_local_bind_handle(urc, 1, b));
            if (tid < 0) continue;
            uint64_t tser = tid_ser(tid);
            if (!tser) continue;
            if (tser == ser || (rt_loc && tid_loc(tid) == rt_loc && fb_tid_aliases_rt(tid, rt, rt_root))) {
                planes |= fb_depth_planes(tid, tser);
                if (planes == FB_DS_BOTH) return planes;
            } } }
    return planes;
}
// ---- The depth attachment sampled in its own pass ----
// On the console a draw that samples the depth attachment reads what is stored when it starts; on Apple's GPUs a depth attachment sampled in the pass that writes it reads whole
// compressed blocks of undefined content, and Metal has no tile read for depth. So, as for colour (the snapshot rule above), by what this pass and this draw write:
// - a draw that writes a plane it samples through a texture slot reads a copy, taken after the pass ends and reused until the game's next barrier
//   (NVN makes rendering visible to texture reads only through one). Ocarina of Time's cave and cliff fixtures (25a8adc977ff813d, a full-screen triangle that samples the scene depth
//   and writes it with LEQUAL, then its decals) painted black and sky-blue blocks over the rock; at Death Mountain Trail's cave entrance 1,000 such draws took about 190 copies, with
//   the same picture as a copy for each (PR #1917);
// - a draw that samples a plane an earlier draw or clear wrote, and does not write it itself, reuses an already-live snapshot for that texture slot if one was taken since the last
//   cache-invalidating barrier (and no clear invalidated it), keeping the pass open and avoiding a follow-up split on the next depth write (Pokémon Pokopia's soft particles); if no
//   snapshot is live yet, it ends the pass first and reads the stored plane (Red Dead Redemption's cloud fog, c0ab3c051753e36d, PR #1866), and promotes to a live snapshot only if a
//   second read-after-write split happens on the same target at the same barrier without cache invalidation (breaking repeated reader/writer ping-pong);
// - a draw that samples it first in its pass reads it directly, and a later draw that writes the same plane ends the pass (g_fb_dread).
// Reads it can name (a texture or image slot, a uniform-buffer handle by serial: fb_texu_reads), so it runs in depth-only passes too; there a handle table in c2 (TEXA), which it cannot
// read, does not count, and pool shaders and dynamic tables are taken as possible readers only in colour passes, as before (shadow passes would otherwise end at every draw). A read
// through an image slot or a handle by a draw that also writes depth stays in the pass: no copy can stand in for those. DM_NVN_FB_DEPTH=0 reads the attachment directly, as before
static uint64_t g_fb_dsnaps, g_fb_dsnap_reuse, g_fb_dsplit; static int g_fb_depth_m = -1;
static int fb_depth_on(void) {
    if (g_fb_depth_m < 0) { const char *e = getenv("DM_NVN_FB_DEPTH"); g_fb_depth_m = !(e && !strcmp(e, "0")); if (!g_fb_depth_m) MLOG("same-pass depth sampling: draws read their depth attachment in the pass (DM_NVN_FB_DEPTH=0)"); }
    return g_fb_depth_m;
}
// ---- Bounded depth snapshots (DM_NVN_FB_DEPTH_RECT) ----
// When a draw samples and writes a large depth atlas across repeated game barriers (e.g. a cached shadow atlas), copying the entire attachment every barrier wastes GPU copy bandwidth.
// Each depth snapshot cache entry remembers its root Metal texture and heap plus the pairwise-disjoint, 16-pixel tile-aligned rectangles written to that level/slice since the copy.
// On the next barrier, only those rectangles are blitted into the existing snapshot (or nothing if no write happened, leaving the pass open). Any untracked write (non-Load pass, layered
// pass, enc_r_begin, MSAA resolveTexture, blit/upload into the texture, heap alias, sparse pool remap, waiting clear, mesh-task draw, or unbounded viewport) forces a whole copy.
// Off by default (0); 1 enables, ab alternates with DM_AB for same-thermal measurement.
static int g_fbd_mode = -1, g_fbd_any;
static uint64_t g_fbd_snaps, g_fbd_whole, g_fbd_rects, g_fbd_none, g_fbd_bytes, g_fbd_bytes_whole;
static int fbd_on(void) {
    if (g_fbd_mode < 0) {
        g_fbd_mode = sw_mode("DM_NVN_FB_DEPTH_RECT", 1);
        if (g_fbd_mode == 0) MLOG("depth snapshots by rectangle off (DM_NVN_FB_DEPTH_RECT=0): whole depth level copied on each barrier");
    }
    return sw_on(g_fbd_mode);
}
static void fbd_written(id t) {
    if (!t) return;
    if (g_fb_pool_root) fb_pool_note_depth_write((id<MTLTexture>)t);
    if (!g_fbd_any) return;
    id<MTLTexture> root = (id<MTLTexture>)t;
    while (root.parentTexture) root = root.parentTexture;
    const void *b = (__bridge const void *)root, *h = (__bridge const void *)root.heap;
    for (int i = 0; i < FB_CACHE_MAX; i++) {
        fb_cache_t *e = &g_fbc[i];
        if (e->inc && (e->src == b || (e->heap && h && e->heap == h))) e->dfull = 1;
    }
}
static void fbd_pass_begin(MTL4RenderPassDescriptor *d, uint32_t att_mask, int main_pass) {
    if (!d || !att_mask) return;
    int layered = d.renderTargetArrayLength > 1;
    id<MTLTexture> dt = nil, st = nil;
    if (att_mask & AD_MASK_DEPTH) {
        MTLRenderPassDepthAttachmentDescriptor *da = d.depthAttachment;
        dt = da.texture;
        if (da.resolveTexture) ds_cc_inv(da.resolveTexture);
        if (dt && (!main_pass || layered)) ds_cc_inv(dt);
    }
    if (att_mask & AD_MASK_STENCIL) {
        MTLRenderPassStencilAttachmentDescriptor *sa = d.stencilAttachment;
        st = sa.texture;
        if (sa.resolveTexture) ds_cc_inv(sa.resolveTexture);
        if (st && (!main_pass || layered)) ds_cc_inv(st);
    }
    uint32_t cm = (att_mask & AD_MASK_COLOR) | ((att_mask & AD_MASK_RESOLVE) >> 8);
    for (uint32_t m = cm; m; m &= m - 1) {
        int i = __builtin_ctz(m);
        MTLRenderPassColorAttachmentDescriptor *c = d.colorAttachments[i];
        if ((att_mask & (1u << (i + 8))) && c.resolveTexture) col_cc_inv(c.resolveTexture);
        if ((att_mask & (1u << i)) && c.texture && (!main_pass || layered)) col_cc_inv(c.texture);
    }
    if (!g_fbd_any && !g_fb_pool_root) return;
    if (att_mask & AD_MASK_DEPTH) {
        MTLRenderPassDepthAttachmentDescriptor *da = d.depthAttachment;
        if (da.resolveTexture) fbd_written(da.resolveTexture);
        if (dt && (!main_pass || layered || da.loadAction == MTLLoadActionClear)) fbd_written(dt);
    }
    if (att_mask & AD_MASK_STENCIL) {
        MTLRenderPassStencilAttachmentDescriptor *sa = d.stencilAttachment;
        if (sa.resolveTexture) fbd_written(sa.resolveTexture);
        if (st && (!main_pass || layered || sa.loadAction == MTLLoadActionClear)) fbd_written(st);
    }
}
static void fbd_full_pass(void) {
    if (!g_fbd_any || !g_pass.dsrc) return;
    for (int i = 0; i < FB_CACHE_MAX; i++) {
        fb_cache_t *e = &g_fbc[i];
        if (e->inc && (e->src == g_pass.dsrc || (e->heap && g_pass.dheap && e->heap == g_pass.dheap))) e->dfull = 1;
    }
}
// Record a bounded write [x0, x1) x [y0, y1) to the open pass's depth/stencil attachment. Rectangles are snapped outward to 16-pixel tile boundaries and iteratively merged with any
// overlapping rectangle so all stored rectangles stay pairwise tile-disjoint (no concurrent Metal 4 blit race on shared compression blocks).
static void fbd_add(long x0, long y0, long x1, long y1) {
    if (!g_fbd_any || !g_pass.dsrc) return;
    long W = (long)g_pass.dw, H = (long)g_pass.dh;
    x0 = MAX(x0, 0); y0 = MAX(y0, 0); x1 = MIN(x1, W); y1 = MIN(y1, H);
    if (x1 <= x0 || y1 <= y0) return;
    x0 &= ~15l; y0 &= ~15l;
    x1 = MIN((x1 + 15l) & ~15l, W); y1 = MIN((y1 + 15l) & ~15l, H);
    for (int i = 0; i < FB_CACHE_MAX; i++) {
        fb_cache_t *e = &g_fbc[i];
        if (!e->inc || e->dfull) continue;
        if (e->src != g_pass.dsrc) {
            if (e->heap && g_pass.dheap && e->heap == g_pass.dheap) e->dfull = 1;
            continue;
        }
        if (e->lv != g_pass.dlv || e->sl != g_pass.dsl) continue;
        long ax0 = x0, ay0 = y0, ax1 = x1, ay1 = y1;
        int covered = 0;
        for (;;) {
            int merged = 0;
            for (int k = 0; k < e->nr; k++) {
                uint32_t *q = e->r[k];
                if ((long)q[0] < ax1 && ax0 < (long)q[2] && (long)q[1] < ay1 && ay0 < (long)q[3]) {
                    if ((long)q[0] <= ax0 && (long)q[1] <= ay0 && (long)q[2] >= ax1 && (long)q[3] >= ay1) { covered = 1; break; }
                    ax0 = MIN(ax0, (long)q[0]); ay0 = MIN(ay0, (long)q[1]);
                    ax1 = MAX(ax1, (long)q[2]); ay1 = MAX(ay1, (long)q[3]);
                    e->nr--;
                    if (k < e->nr) memcpy(e->r[k], e->r[e->nr], sizeof e->r[0]);
                    merged = 1;
                    break;
                }
            }
            if (covered || !merged) break;
        }
        if (covered) continue;
        if (e->nr == 16) {
            for (int k = 0; k < e->nr; k++) {
                ax0 = MIN(ax0, (long)e->r[k][0]); ay0 = MIN(ay0, (long)e->r[k][1]);
                ax1 = MAX(ax1, (long)e->r[k][2]); ay1 = MAX(ay1, (long)e->r[k][3]);
            }
            e->nr = 0;
        }
        e->r[e->nr][0] = (uint32_t)ax0; e->r[e->nr][1] = (uint32_t)ay0;
        e->r[e->nr][2] = (uint32_t)ax1; e->r[e->nr][3] = (uint32_t)ay1;
        e->nr++;
    }
}
static void fbd_draw_note(NvProg *pr, MTLPrimitiveType mp, MTLScissorRect sc, int unbounded) {
    if (!g_fbd_any || !g_pass.dsrc || S.rast_discard || !R.rt.depth) return;
    int dw = g_pass.hd && S.ds.dt && S.ds.dw;
    int sw = g_pass.hs && S.ds.st && (S.st_wmask[0] || S.st_wmask[1]);
    if (!dw && !sw) return;
    if (unbounded || g_pass.layered || (pr && pr->sh[0] && (pr->sh[0]->layer_out || pr->sh[0]->viewport_mask))) { fbd_full_pass(); return; }
    long x0 = (long)sc.x, y0 = (long)sc.y, x1 = (long)(sc.x + sc.width), y1 = (long)(sc.y + sc.height);
    // Point sprites are clipped by Metal to the scissor rect, not the viewport: only clip to viewport +/- 8 px for non-point primitives.
    if (mp != MTLPrimitiveTypePoint && S.has_vp) {
        double vx = S.vp[0][0], vy = S.vp[0][1], vw = S.vp[0][2], vh = S.vp[0][3];
        if (!(vx == vx && vy == vy && vw == vw && vh == vh) || fabs(vx) > 1e7 || fabs(vy) > 1e7 || fabs(vw) > 1e7 || fabs(vh) > 1e7) { fbd_full_pass(); return; }
        x0 = MAX(x0, (long)floor(MIN(vx, vx + vw)) - 8); x1 = MIN(x1, (long)ceil(MAX(vx, vx + vw)) + 8);
        y0 = MAX(y0, (long)floor(MIN(vy, vy + vh)) - 8); y1 = MIN(y1, (long)ceil(MAX(vy, vy + vh)) + 8);
    }
    fbd_add(x0, y0, x1, y1);
}
static void fbd_report(void) {
    if (!g_fbd_snaps || (g_fbd_snaps != 1 && g_fbd_snaps != 10 && g_fbd_snaps != 100 && g_fbd_snaps % 2000)) return;
    MLOG("depth snapshots by rectangle so far: %llu (%llu by rectangles, %llu with nothing to copy, %llu whole); copied %.1f MB where whole copies would have been %.1f MB",
         (unsigned long long)g_fbd_snaps, (unsigned long long)g_fbd_rects, (unsigned long long)g_fbd_none, (unsigned long long)g_fbd_whole,
         g_fbd_bytes / 1048576.0, g_fbd_bytes_whole / 1048576.0);
}
// Single-level view of e->snap in the shader's declared type (2D or 1-slice 2D array), format and swizzle, cached on e so repeated draws reuse it without view churn.
static id<MTLTexture> fb_depth_view(fb_cache_t *e, MTLPixelFormat pf, MTLTextureType vt, MTLTextureSwizzleChannels sw) {
    if (pf == e->snap.pixelFormat && vt == e->snap.textureType &&
        sw.red == MTLTextureSwizzleRed && sw.green == MTLTextureSwizzleGreen &&
        sw.blue == MTLTextureSwizzleBlue && sw.alpha == MTLTextureSwizzleAlpha)
        return e->snap;
    uint8_t ksw[4] = {(uint8_t)sw.red, (uint8_t)sw.green, (uint8_t)sw.blue, (uint8_t)sw.alpha};
    if (e->view && e->vpf == (uint32_t)pf && e->vtt == (uint8_t)vt && !memcmp(e->vsw, ksw, 4))
        return e->view;
    id<MTLTexture> v = [e->snap newTextureViewWithPixelFormat:pf textureType:vt levels:NSMakeRange(0, 1) slices:NSMakeRange(0, 1) swizzle:sw];
    if (!v) return nil;
    if (e->view) defer_obj_unref(e->view);
    e->view = v; e->vpf = (uint32_t)pf; e->vtt = (uint8_t)vt; memcpy(e->vsw, ksw, 4);
    return v;
}
// This draw's texture slot b, texture tid of serial ser, the depth attachment: substitute a copy of its level and layer; 0 when that cannot be (not a single-level 2D or 1-slice 2D-array view of it).
// reuse_only: only reuse a snapshot already live in g_fbc since the last cache-invalidating barrier (never allocate, evict, copy or end the pass).
static int fb_depth_snap(__unsafe_unretained NvShader *fs, const nvn_rbind *b, int tid, uint64_t ser, int reuse_only) {
    if (g_fb_n >= FB_SUB_MAX || (b->dtt != MTLTextureType2D && b->dtt != MTLTextureType2DArray)) return 0;
    if (reuse_only && (g_fb_mode != 1 || R.clear_d || R.clear_s || (g_nlc && lc_overlaps_tex(R.rt.depth)))) return 0;
    uint64_t dser; int lv, sl; rt_sub(&R.rt, 8, &dser, &lv, &sl);
    os_unfair_lock_lock(&g_rmu); void *tv = NULL; tex_fast_rid(tid, &tv); id<MTLTexture> t = (__bridge id<MTLTexture>)tv; os_unfair_lock_unlock(&g_rmu);
    if (!t || (t.textureType != MTLTextureType2D && (t.textureType != MTLTextureType2DArray || t.arrayLength != 1)) || t.sampleCount != 1 || t.mipmapLevelCount != 1) return 0;
    for (int q = 0; q < g_fb_n; q++) if (g_fb_src[q] == t && (g_fb_dtt[q] == 0xff || g_fb_dtt[q] == b->dtt)) return 1;
    NSUInteger tl = 0, ts = 0; id<MTLTexture> base = fb_mtl_root_off(t, &tl, &ts);
    if (tl != (NSUInteger)lv || ts != (NSUInteger)sl) return 0;
    NSUInteger w = MAX(base.width >> lv, 1ul), h = MAX(base.height >> lv, 1ul); int fresh = 0;
    const void *bptr = (__bridge const void *)base;
    int rect_on = !reuse_only && fbd_on();
    int sparse = R.rt.depth && R.rt.depth->pool && nvn_sparse_pool(R.rt.depth->pool);
    fb_cache_t *p = NULL; __unsafe_unretained id<MTLTexture> psnap = nil; int pfull = 1, pnr = 0; uint32_t pr_[16][4];
    if (rect_on && !sparse) {
        uint64_t spg = nvn_sparse_gen();
        for (int i = 0; i < FB_CACHE_MAX; i++) {
            fb_cache_t *c = &g_fbc[i];
            if (c->inc && c->snap && (c->ser == ser || (c->sub == g_sub_serial && c->root == bptr)) && c->lv == lv && c->sl == sl && c->src == bptr && c->sp_gen == spg) {
                p = c; psnap = c->snap; pfull = c->dfull; pnr = c->nr; memcpy(pr_, c->r, sizeof pr_); break;
            }
        }
        if (R.clear_d || R.clear_s || (g_nlc && lc_overlaps_tex(R.rt.depth)) || g_fb_mode == 2) pfull = 1;   // waiting clears on this depth target or DM_NVN_FB_SNAP=all always take a whole copy
    }
    fb_cache_t *e;
    fb_shape_t k = {base.pixelFormat, MTLTextureType2D, w, h, 1, 1};
    if (reuse_only) {
        e = fb_snap_live(ser, bptr, lv, sl, &k);
    } else {
        e = fb_snap_shape(ser, bptr, lv, sl, &k, g_fb_mode == 2, 0, &fresh);
        if (e && fresh) e->lvm = 1;
    }
    if (!e) return 0;
    id<MTLTexture> use = fb_depth_view(e, t.pixelFormat, (MTLTextureType)b->dtt, t.swizzle);
    if (!use) { if (!reuse_only) e->ser = 0; RED_ONCE(163, "same-pass depth sampling: cannot create the snapshot view (format %lu type %u); left as is", (unsigned long)t.pixelFormat, (unsigned)b->dtt); return 0; }
    int skipped_copy = 0;
    if (fresh) {
        int part = rect_on && !sparse && p && e == p && e->snap == psnap && !pfull;
        size_t bpp = base.pixelFormat == MTLPixelFormatDepth16Unorm ? 2 : base.pixelFormat == MTLPixelFormatDepth32Float_Stencil8 ? 5 : 4;
        uint64_t area = 0;
        if (part) for (int k = 0; k < pnr; k++) area += (uint64_t)(pr_[k][2] - pr_[k][0]) * (pr_[k][3] - pr_[k][1]);
        if (part && !pnr) {
            skipped_copy = 1;
            g_fbd_none++;
        } else {
            if (g_enc) g_fb_split++;
            if (g_nlc && lc_overlaps_tex(R.rt.depth)) lc_land_tex(R.rt.depth);
            rp_flush();   // the same for a clear still waiting (see fb_snap)
            id<MTL4ComputeCommandEncoder> bl = blit();
            if (part && !(pnr > 1 && area * 4 >= (uint64_t)w * h * 3)) {
                g_fbd_rects++;
                for (int k = 0; k < pnr; k++) {
                    uint32_t *q = pr_[k]; NSUInteger rw = q[2] - q[0], rh = q[3] - q[1];
                    enc_b_copy_texture(bl, base, (NSUInteger)sl, (NSUInteger)lv, MTLOriginMake(q[0], q[1], 0), MTLSizeMake(rw, rh, 1), e->snap, 0, 0, MTLOriginMake(q[0], q[1], 0));
                }
                g_fbd_bytes += area * bpp;
            } else {
                if (rect_on) g_fbd_whole++;
                enc_b_copy_texture(bl, base, (NSUInteger)sl, (NSUInteger)lv, MTLOriginMake(0, 0, 0), MTLSizeMake(w, h, 1), e->snap, 0, 0, MTLOriginMake(0, 0, 0));
                if (rect_on) g_fbd_bytes += (uint64_t)w * h * bpp;
            }
            e->bar = g_fb_bar; e->tbar = g_fb_tex_bar; e->sub = g_sub_serial;   // rp_flush() above closed any preceding pass and may have invalidated this serial before the fresh copy landed
            fb_pass_sync();
        }
        if (rect_on && !sparse) {
            e->inc = 1; e->src = (__bridge const void *)base; e->heap = (__bridge const void *)base.heap;
            e->sp_gen = nvn_sparse_gen(); e->dfull = 0; e->nr = 0;
            g_fbd_any = 1; g_fbd_snaps++; g_fbd_bytes_whole += (uint64_t)w * h * bpp;
            fbd_report();
        }
    } else g_fb_dsnap_reuse++;
    if (g_fb_use[g_fb_n] && g_fb_use[g_fb_n] != use) defer_obj_unref(g_fb_use[g_fb_n]);
    g_fb_src[g_fb_n] = t; g_fb_use[g_fb_n] = use; g_fb_rid[g_fb_n] = use.gpuResourceID._impl; g_fb_dtt[g_fb_n] = b->dtt; g_fb_n++;
    if (!fresh || skipped_copy) { PD("N %llu same-pass depth sampling: depth ser=%llu level %d layer %d: this draw samples the copy taken since the last %s", g_stat_pass + !g_enc, (unsigned long long)ser, lv, sl, skipped_copy ? "write" : "barrier"); return 1; }
    if (++g_fb_dsnaps == 1 || g_fb_dsnaps == 10 || g_fb_dsnaps == 1000 || g_fb_dsnaps % 100000 == 0)
        MLOG("same-pass depth sampling: copy #%llu, %llu draws reused one (frame %llu pass %llu, shader %s slot %d samples its depth attachment ser=%llu %lux%lu format %lu while writing it)", (unsigned long long)g_fb_dsnaps,
             (unsigned long long)g_fb_dsnap_reuse, (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass + !g_enc, fs->key, b->reg, (unsigned long long)ser, (unsigned long)w, (unsigned long)h, (unsigned long)base.pixelFormat);
    PD("N %llu same-pass depth sampling: depth ser=%llu level %d layer %d copied into a snapshot; this draw samples the snapshot", g_stat_pass + !g_enc, (unsigned long long)ser, lv, sl);
    return 1;
}
// The depth rule (above) for a draw whose pass has a depth attachment; dsw holds the planes written by this draw. Run before the colour attachments' snapshots and tile reads, which need the pass
// this decides on
static inline int fb_texu_clean(__unsafe_unretained NvShader *fs, uint64_t *kept_ugen, uint64_t *kept_huid, uint64_t rcg, uint64_t ubdv, uint64_t pgen, int np, int tb) {
    if (!fs->fb_texu_mask) return 1;
    if (g_pend_over || g_sbw_over || rcg != g_ubo_rc_gen || ubdv != g_ubd_ver || pgen != pool_gen_cur() || np != g_npend || tb != S.tex_base) return 0;
    if (*kept_ugen != g_args_ugen[1]) {
        int dirty = 0;
        for (unsigned m = fs->fb_texu_mask; m; m &= m - 1)
            if (g_ubo_sgen[1][__builtin_ctz(m)] > *kept_ugen) { dirty = 1; break; }
        if (dirty) {
            sh_hu_snap *sp = fs->ab_hu_snap;
            if (!sp || !sp->valid || (*kept_ugen != sp->first_ugen && (!*kept_huid || *kept_huid != sp->id)) || !sh_hu_snap_match(fs, 1)) return 0;
            *kept_huid = sp->id;
        }
        *kept_ugen = g_args_ugen[1];
    }
    return 1;
}
static inline uint64_t fb_cur_huid(__unsafe_unretained NvShader *fs) {
    sh_hu_snap *sp = fs->ab_hu_snap;
    return (sp && sp->valid && sp->match_res && sp->stage == 1 && sp->match_ugen == g_args_ugen[1] &&
            sp->match_dgen == g_hu_gen && sp->match_rcg == g_ubo_rc_gen && sp->match_ubdv == g_ubd_ver &&
            sp->match_pgen == pool_gen_cur() && sp->match_np == g_npend) ? sp->id : 0;
}
static void fb_depth_rule(ubo_local_rc *urc, __unsafe_unretained NvShader *fs, uint32_t dsw) {
    sh_lists(fs);
    uint64_t dser = R.rt.depth->serial, dloc = tex_loc_tag(R.rt.depth), fgen = fbc_gen_sub();
    if (fs->fb_texu_ok && dser && fs->fbd_dser == dser && fs->fbd_agen == g_args_gen[1] && fs->fbd_fgen == fgen &&
        fb_texu_clean(fs, &fs->fbd_ugen, &fs->fbd_huid, fs->fbd_rcg, fs->fbd_ubdv, fs->fbd_pgen, fs->fbd_np, fs->fbd_tb)) return;
    int slot[4], stid[4], ns = 0;
    const void *droot = NULL;
    uint32_t direct = fs->rf.bindless ? fb_texu_reads(urc, fs, R.rt.depth, dloc, &droot, R.rt.n > 0) : 0;
    uint32_t slot_planes[4];
    const uint8_t *texs; int ntexs = sh_tex_list(fs, &texs);
    for (int ti = 0; ti < ntexs; ti++) {
        int i = texs[ti]; const nvn_rbind *b = &fs->rf.b[i];
        int image = b->kind == NVN_RB_IMG && !b->rw && !b->atom && b->reg < 32;
        if (!image && (b->kind != NVN_RB_TEX || b->reg >= NTEX)) continue;
        int tid = bound_tex_id(image ? bound_img(1, b->reg) : bound_tex(1, b->reg));
        if (tid < 0) continue;
        uint64_t tser = tid_ser(tid);
        if (!tser) continue;
        if (tser != dser && (!dloc || tid_loc(tid) != dloc || !fb_tid_aliases_rt(tid, R.rt.depth, &droot))) continue;
        uint32_t planes = image ? FB_DS_BOTH : fb_depth_planes_ex(tid, tser, b);
        if (!planes) continue;
        if (!image && ns < 4) { slot[ns] = i; stid[ns] = tid; slot_planes[ns++] = planes; }
        else direct |= planes;
    }
    if (!ns && !direct) {
        if (fs->fb_texu_ok && dser && (!fs->fb_texu_mask || (!g_pend_over && !g_sbw_over))) {
            fs->fbd_dser = dser; fs->fbd_agen = g_args_gen[1]; fs->fbd_fgen = fgen;
            fs->fbd_ugen = g_args_ugen[1]; fs->fbd_huid = fb_cur_huid(fs); fs->fbd_rcg = g_ubo_rc_gen; fs->fbd_ubdv = g_ubd_ver;
            fs->fbd_pgen = pool_gen_cur(); fs->fbd_np = g_npend; fs->fbd_tb = S.tex_base;
        }
        return;
    }
    urc->probed = 0;   // below may call rp_flush / fb_depth_snap which can advance g_npend / g_ubo_rc_gen
    fs->fbd_dser = 0;
    if (!fb_depth_on()) { g_fb_dread |= FB_DS_BOTH; return; }
    // Resolve a clear before sampling its plane, including a clear that has not reached an encoder yet.
    uint32_t earlier = g_enc ? g_fb_dwrote : (R.clear_d ? FB_DS_DEPTH : 0) | (R.clear_s ? FB_DS_STENCIL : 0);
    int repeat_split = g_fb_mode == 1 && g_fb_dsplit_bar == g_fb_tex_bar && g_fb_dsplit_sub == g_sub_serial &&
                       (g_fb_dsplit_ser == dser || (g_fb_dsplit_root && g_fb_dsplit_root == fb_rt_root(R.rt.depth, &droot)));
    for (int q = 0; q < ns; q++) {
        if (slot_planes[q] & dsw) {
            if (fb_depth_snap(fs, &fs->rf.b[slot[q]], stid[q], dser, 0)) g_fb_stages |= 1u << 1;
            else direct |= slot_planes[q];
        } else if (g_enc && (slot_planes[q] & earlier) && !(direct & slot_planes[q]) &&
                   (fb_depth_snap(fs, &fs->rf.b[slot[q]], stid[q], dser, 1) ||
                    (repeat_split && fb_depth_snap(fs, &fs->rf.b[slot[q]], stid[q], dser, 0)))) {
            // Either reuse an already-live snapshot (0 splits, 0 copies), or—on a repeated read-after-write split at the same
            // cache-invalidating barrier—promote to a live snapshot once so interleaved depth writers and readers stop ping-ponging.
            g_fb_stages |= 1u << 1;
        } else {
            direct |= slot_planes[q];
        }
    }
    earlier = g_enc ? g_fb_dwrote : (R.clear_d ? FB_DS_DEPTH : 0) | (R.clear_s ? FB_DS_STENCIL : 0);
    // An unlanded pending clear (!g_enc) must always flush to DRAM before a direct read, even if this draw also writes that plane.
    if (direct & earlier & (g_enc ? ~dsw : FB_DS_BOTH)) {
        g_fb_split++; g_fb_dsplit++; rp_flush(); fb_pass_sync();
        g_fb_dsplit_ser = dser; g_fb_dsplit_root = fb_rt_root(R.rt.depth, &droot); g_fb_dsplit_bar = g_fb_tex_bar; g_fb_dsplit_sub = g_sub_serial;
        if (g_fb_dsplit == 1 || g_fb_dsplit == 1000 || g_fb_dsplit % 100000 == 0)
            MLOG("same-pass depth sampling: pass end #%llu, shader %s samples the depth/stencil plane of ser=%llu written earlier (frame %llu pass %llu)", (unsigned long long)g_fb_dsplit,
                 fs->key, (unsigned long long)dser, (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass);
        PD("N %llu same-pass depth sampling: this draw samples a plane of ser=%llu written earlier: the pass ended before it", g_stat_pass + 1, (unsigned long long)dser);
    }
    g_fb_dread |= direct;
}
// Compact list of depth-format descriptor IDs maintained incrementally via REG_LOG so fb_pool_copy_table
// does not scan hundreds of thousands of texture pool entries on every depth snapshot table reset. Caller holds g_rmu.
static int *g_depth_tids, g_ndepth_tids, g_depth_tids_cap;
static uint8_t *g_depth_tids_in; static int g_depth_tids_incap;
static uint64_t g_depth_tids_rg;
static int treg_is_depth(const treg_t *r) {
    return r->ok && !r->gone && (fmt_depth(r->t.d.format) || (r->has_v && r->v.set_format && fmt_depth(r->v.format)));
}
static void depth_tid_add(int id_) {
    if (id_ < 0) return;
    if (!g_depth_tids_in || id_ >= g_depth_tids_incap) {
        int nc = id_ + 4096;
        g_depth_tids_in = realloc_or_die(g_depth_tids_in, (size_t)nc, "depth descriptor membership");
        memset(g_depth_tids_in + g_depth_tids_incap, 0, (size_t)(nc - g_depth_tids_incap));
        g_depth_tids_incap = nc;
    }
    if (g_depth_tids_in[id_]) return;
    g_depth_tids_in[id_] = 1;
    if (g_ndepth_tids == g_depth_tids_cap) {
        g_depth_tids_cap = g_depth_tids_cap ? g_depth_tids_cap * 2 : 64;
        g_depth_tids = realloc_or_die(g_depth_tids, (size_t)g_depth_tids_cap * sizeof *g_depth_tids, "depth descriptors");
    }
    g_depth_tids[g_ndepth_tids++] = id_;
}
static void depth_tids_sync(void) {
    uint64_t rg = atomic_load(&g_reg_gen);
    if (rg == g_depth_tids_rg) return;
    if (g_depth_tids_rg && rg - g_depth_tids_rg < REG_LOG) {
        int known = 1;
        for (uint64_t g = g_depth_tids_rg + 1; g <= rg && known; g++) {
            int nid_, nsamp; known = reg_read(g, &nid_, &nsamp);
            if (!known) break;
            if (nsamp == 0 && nid_ >= 0 && nid_ < g_ntreg && treg_is_depth(&g_treg[nid_])) depth_tid_add(nid_);
        }
        if (known) { g_depth_tids_rg = rg; return; }
    }
    if (g_depth_tids_in) memset(g_depth_tids_in, 0, (size_t)g_depth_tids_incap);
    g_ndepth_tids = 0;
    for (int id_ = 0; id_ < g_ntreg; id_++) if (treg_is_depth(&g_treg[id_])) depth_tid_add(id_);
    g_depth_tids_rg = rg;
}
// Copy the pool table before changing it: draws already recorded and other stages still read the original entries.
// Use its actual resource IDs, including views over the same storage and 2D-to-array bridges.
static int fb_pool_copy_table(const nvn_rbind *b, const tex_t *depth, id<MTLTexture> root, id<MTLBuffer> *out) {
    __unsafe_unretained id<MTLBuffer> table = nil;
    pool_gpu(0, b->dtt, b->dpf, S.tex_base, &table);
    const pool_snap *snap = NULL;
    for (int i = 0; i < POOL_SNAPS; i++) if (g_psnap[i].buf == table) { snap = &g_psnap[i]; break; }
    // A table from the walk budget's fallback can still name views replaced by a newer registration.
    uint64_t need_rg = g_sub_reg_gen ? g_sub_reg_gen : atomic_load(&g_reg_gen);
    uint64_t need_sg = g_sub_ser_gen ? g_sub_ser_gen : atomic_load(&g_ser_gen);
    uint64_t sg_live = atomic_load(&g_ser_live_gen);
    if (!snap || snap->reg < need_rg || snap->ser < need_sg || snap->ser_live != sg_live) {
        PD("N %llu pool depth snapshot declined: texture table is waiting for registrations or storage changes", g_stat_pass);
        return 0;
    }
    const uint32_t n = *(const uint32_t *)table.contents;
    const uint64_t *entries = (const uint64_t *)((const uint8_t *)table.contents + DMSH_POOL_HEAD);
    const alias_key key = tex_alias_key(depth);
    depth_tids_sync();
    id<MTLBuffer> copy = nil;
    for (int k = 0; k < g_ndepth_tids; k++) {
        const int tid = g_depth_tids[k];
        if (tid < S.tex_base) continue;
        const uint32_t i = (uint32_t)(tid - S.tex_base);
        if (i >= n || tid >= g_ntreg || !entries[i] || entries[i] == entries[n]) continue;
        const treg_t *r = &g_treg[tid];
        if (!r->ok || r->t.pool != depth->pool || r->t.off != depth->off) continue;
        const alias_key other = tex_alias_key(&r->t);
        if (memcmp(&key, &other, sizeof key)) continue;
        const int bridge = pool_lk(b->dtt);
        id<MTLTexture> view = entries[i] == r->view_rid ? (__bridge id<MTLTexture>)r->view :
            (bridge >= 0 && entries[i] == r->palt_rid[bridge]) ? (__bridge id<MTLTexture>)r->palt[bridge] : nil;
        id<MTLTexture> backing = view;
        while (backing.parentTexture) backing = backing.parentTexture;
        // A descriptor for an earlier lifetime of the guest range can still name a separate Metal
        // allocation. It already samples independent storage, so keep the pool entry as it is.
        if (backing && backing != root && !backing.isSparse && !root.isSparse && !backing.buffer && !root.buffer &&
            (!backing.heap || backing.heap != root.heap)) continue;
        if (backing != root) {
            PD("N %llu pool depth snapshot declined: descriptor %d has an unresolved or shared backing", g_stat_pass, tid);
            pool_table_give(copy, -1, 0);
            return 0;
        }
        NSNumber *rid = @(entries[i]);
        id<MTLTexture> use = g_fb_pool_views[rid];
        if (!use) {
            use = view == root ? g_fb_pool_snapshot :
                [g_fb_pool_snapshot newTextureViewWithPixelFormat:view.pixelFormat textureType:view.textureType
                    levels:NSMakeRange(0, 1) slices:NSMakeRange(0, 1) swizzle:view.swizzle];
            if (!use) { pool_table_give(copy, -1, 0); return 0; }
            g_fb_pool_views[rid] = use;
        }
        if (!copy) {
            size_t len = DMSH_POOL_HEAD + sizeof(*entries) * (n + 1);
            copy = pool_table_take(len);
            if (!copy) return 0;
            memcpy(copy.contents, table.contents, len);
        }
        uint64_t *replaced = (uint64_t *)((uint8_t *)copy.contents + DMSH_POOL_HEAD);
        replaced[i] = use.gpuResourceID._impl;
    }
    *out = copy;
    return 1;
}
static id<MTLTexture> fb_pool_depth_texture(id<MTLTexture> root) {
    // The next copy is ordered after draws that read the previous one. Keep the last few shapes so
    // alternating between the main depth target and a smaller pass can reuse the allocations.
    static __strong id<MTLTexture> spares[4];
    static uint64_t used[4], sequence;
    NSUInteger w = root.width, h = root.height;
    MTLPixelFormat pf = root.pixelFormat;
    int slot = 0;
    for (int i = 0; i < 4; i++) {
        id<MTLTexture> t = spares[i];
        if (t && t.width == w && t.height == h && t.pixelFormat == pf) {
            used[i] = ++sequence;
            return t;
        }
        if (used[i] < used[slot]) slot = i;
    }
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:pf width:w height:h mipmapped:NO];
    desc.usage = MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView;
    desc.storageMode = MTLStorageModePrivate;
    id<MTLTexture> texture = rh_place(desc);
    if (!texture) texture = [g_dev newTextureWithDescriptor:desc];
    if (!texture) return nil;
    if (spares[slot]) defer_obj_release(spares[slot]);
    spares[slot] = texture;
    used[slot] = ++sequence;
    res_add(texture);
    return texture;
}
// An unknown pool lookup is allowed to sample the last depth visible after the game's barrier, just like a
// resolved feedback slot. Rebind its possible attachment entries to a copy so the pass can keep writing depth.
// Keep the previous conservative ordering for targets and table types this copy does not cover.
static int fb_pool_depth(NvShader *fs, uint32_t dsw) {
    const tex_t *depth = R.rt.depth;
    if (g_fb_mode != 1 || !fb_depth_on() || fs->rf.dyn) return 0;
    const view_t *dv = &R.rt.dview;
    const int other_view = R.rt.has_dview && ((dv->set_target && dv->target != NVN_TEXTURE_TARGET_2D) ||
        (dv->set_format && dv->format != depth->d.format) || (dv->set_levels && dv->base_level) || (dv->set_layers && dv->min_layer));
    if (other_view || depth->d.target != NVN_TEXTURE_TARGET_2D || depth->d.samples > 1) {
        PD("N %llu pool depth snapshot declined: attachment target %d, samples %d, distinct view %d", g_stat_pass,
            depth->d.target, depth->d.samples, other_view);
        return 0;
    }
    if (!(dsw | g_fb_dwrote) && !R.clear_d && !R.clear_s) return 0;
    id<MTLTexture> root = tex_get(depth->serial);
    if (!root || root.parentTexture || root.textureType != MTLTextureType2D || root.mipmapLevelCount != 1 ||
        root.sampleCount != 1 || !mtl_fmt_depth(root.pixelFormat) || root.pixelFormat == MTLPixelFormatX32_Stencil8) {
        PD("N %llu pool depth snapshot declined: depth texture not a single-level 2D root (type %lu, levels %lu, format %lu)",
           g_stat_pass, (unsigned long)root.textureType, (unsigned long)root.mipmapLevelCount, (unsigned long)root.pixelFormat);
        return 0;
    }
    const uint8_t *texs;
    int ntexs = sh_tex_list(fs, &texs), pools = 0, typed_pool = 0;
    for (int i = 0; i < ntexs; i++) {
        const nvn_rbind *b = &fs->rf.b[texs[i]];
        if (b->kind == NVN_RB_IMGP) {
            PD("N %llu pool depth snapshot declined: shader %s binds an image pool", g_stat_pass, fs->key);
            return 0;
        }
        if (b->kind != NVN_RB_TEXP) continue;
        typed_pool = 1;
        // The typed table can name this single-layer root only through a 2D view. A shader may also
        // use cube, volume or buffer pools for unrelated textures in the same draw.
        if (!fit_layers(root, (MTLTextureType)b->dtt)) continue;
        pools++;
    }
    if (!pools) return typed_pool;
    if (pools > FB_POOL_TABLES) return 0;
    const uint64_t reg = atomic_load(&g_reg_gen), storage = atomic_load(&g_ser_gen), storage_live = atomic_load(&g_ser_live_gen), sub = g_sub_serial;
    const uint64_t need_reg = g_sub_reg_gen ? g_sub_reg_gen : reg;
    const uint64_t need_storage = g_sub_ser_gen ? g_sub_ser_gen : storage;
    const int target_changed = g_fb_pool_root != root || g_fb_pool_ser != depth->serial;
    const int snap_changed = !g_fb_pool_snapshot || root.width != g_fb_pool_snapshot.width || root.height != g_fb_pool_snapshot.height ||
        root.pixelFormat != g_fb_pool_snapshot.pixelFormat;
    const int in_pass_dirty = g_enc && g_pass.dsrc == (__bridge const void *)root && g_fb_dwrote != 0;
    const int dirty = g_fb_pool_snap_dw_seq != g_fb_pool_dw_seq || in_pass_dirty;
    const int fresh = target_changed || ((g_fb_pool_bar != g_fb_tex_bar || g_fb_pool_sub != sub) && dirty) || R.clear_d || R.clear_s || (g_nlc && lc_overlaps_tex(depth));
    // A barrier, clear, or new submission changes the pixels copied into the snapshot, not the immutable resource IDs in the copied pool table.
    const int reset_tables = target_changed || snap_changed || g_fb_pool_reg < need_reg || g_fb_pool_storage < need_storage ||
        g_fb_pool_storage_live != storage_live || g_fb_pool_gen != g_tex_snap_gen || g_fb_pool_base != S.tex_base;
    if (reset_tables) {
        for (int i = 0; i < g_fb_pool_nt; i++) {
            pool_table_give(g_fb_pool_table[i].buf, -1, 0);
            g_fb_pool_table[i].buf = nil;
        }
        g_fb_pool_nt = 0;
        args_dirty(1);
    }
    if (fresh) {
        if (g_fb_pool_root != root) {
            defer_obj_unref(g_fb_pool_views);
            g_fb_pool_views = [NSMutableDictionary new];
        }
        if (!g_fb_pool_snapshot || root.width != g_fb_pool_snapshot.width || root.height != g_fb_pool_snapshot.height ||
            root.pixelFormat != g_fb_pool_snapshot.pixelFormat) {
            g_fb_pool_snapshot = fb_pool_depth_texture(root);
            if (!g_fb_pool_snapshot) return 0;
        }
        g_fb_pool_root = root; g_fb_pool_ser = depth->serial; g_fb_pool_bar = g_fb_tex_bar; g_fb_pool_sub = g_sub_serial;
        g_fb_pool_copied = 0;
    } else if (g_fb_pool_bar != g_fb_tex_bar || g_fb_pool_sub != sub) {
        g_fb_pool_bar = g_fb_tex_bar; g_fb_pool_sub = sub;
    }
    int copies = 0;
    for (int i = 0; i < ntexs; i++) {
        const nvn_rbind *b = &fs->rf.b[texs[i]];
        if (b->kind != NVN_RB_TEXP || !fit_layers(root, (MTLTextureType)b->dtt)) continue;
        int k = 0;
        while (k < g_fb_pool_nt && (g_fb_pool_table[k].dtt != b->dtt || g_fb_pool_table[k].dpf != b->dpf)) k++;
        if (k == g_fb_pool_nt) {
            if (k == FB_POOL_TABLES) return 0;
            os_unfair_lock_lock(&g_rmu);
            id<MTLBuffer> copy = nil;
            int ok = fb_pool_copy_table(b, depth, root, &copy);
            os_unfair_lock_unlock(&g_rmu);
            if (!ok) return 0;
            g_fb_pool_table[k].buf = copy; g_fb_pool_table[k].dtt = b->dtt; g_fb_pool_table[k].dpf = b->dpf;
            g_fb_pool_nt++;
        }
        copies |= g_fb_pool_table[k].buf != nil;
    }
    // The guest can register a texture while the replay prepares the next binding.
    if ((!g_sub_reg_gen && reg != atomic_load(&g_reg_gen)) || (!g_sub_ser_gen && storage != atomic_load(&g_ser_gen)) || storage_live != atomic_load(&g_ser_live_gen) || sub != g_sub_serial) return 0;
    g_fb_pool_reg = reg; g_fb_pool_storage = storage; g_fb_pool_storage_live = storage_live; g_fb_pool_gen = g_tex_snap_gen; g_fb_pool_base = S.tex_base;
    if (copies && !g_fb_pool_copied) {
        if (g_nlc && lc_overlaps_tex(depth)) lc_land_tex(depth);
        rp_flush();
        enc_b_copy_texture(blit(), root, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(root.width, root.height, 1),
            g_fb_pool_snapshot, 0, 0, MTLOriginMake(0, 0, 0));
        fb_pass_sync();
        g_fb_pool_copied = 1;
        g_fb_pool_snap_dw_seq = g_fb_pool_dw_seq;
        static uint64_t count;
        if (++count == 1 || count % 1000 == 0)
            MLOG("same-pass depth sampling: %llu pool snapshots (frame %llu, shader %s)", (unsigned long long)count,
                (unsigned long long)atomic_load(&g_cur_frame), fs->key);
    }
    return 1;
}
// The view of levels l0 + nl, slices s0 + ns of base (t's parent, or t) in t's format, type and swizzle that a draw sampling its own attachment is given (fb_prepare), from the
// view cache of base (vc_get; pad[0] = 1 keeps these apart from a registration's own views, which are made on the root texture). A mip-chain pass asked Metal for a new view at
// every such draw and retired the last (docs/reference/frame-rate.md, "Same-pass feedback views made at every draw"). Cached only while tid still holds serial ser
static id<MTLTexture> fb_view(int tid, uint64_t ser, id<MTLTexture> base, id<MTLTexture> t, NSUInteger l0, NSUInteger nl, NSUInteger s0, NSUInteger ns) {
    MTLTextureSwizzleChannels sw = t.swizzle;
    vc_key k; memset(&k, 0, sizeof k); k.pf = (uint32_t)t.pixelFormat; k.tt = (uint8_t)t.textureType; k.l0 = (uint32_t)l0; k.nl = (uint32_t)nl; k.s0 = (uint32_t)s0; k.ns = (uint32_t)ns;
    k.sw[0] = (uint8_t)sw.red; k.sw[1] = (uint8_t)sw.green; k.sw[2] = (uint8_t)sw.blue; k.sw[3] = (uint8_t)sw.alpha; k.pad[0] = 1;
    os_unfair_lock_lock(&g_rmu); id<MTLTexture> v = vc_get(base, &k); os_unfair_lock_unlock(&g_rmu);
    if (v) return v;
    v = [base newTextureViewWithPixelFormat:t.pixelFormat textureType:t.textureType levels:NSMakeRange(l0, nl) slices:NSMakeRange(s0, ns) swizzle:sw];
    if (v) { os_unfair_lock_lock(&g_rmu); if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone && g_treg[tid].t.serial == ser) vc_put(base, g_treg[tid].t.pool, &k, v); os_unfair_lock_unlock(&g_rmu); }
    return v;
}
// Most draws sample none of the pass's attachments; keep that negative finding across draws while the fragment shader, its bindings (g_args_gen[1]), texture registrations (g_fbc_gen) and targets stay unchanged.
static struct {
    const NvShader *fs;
    uint64_t agen, fgen, pass, setrt_n, dser, cser[8];
    uint64_t ugen, huid, rcg, ubdv, pgen;
    int n, np, tb;
    uint32_t cmask;
    uint8_t dup_omit;
} g_fbsc;
static inline int fbc_rt_same(uint64_t fgen, uint8_t dup_omit) {
    if (g_fbsc.dup_omit != dup_omit) return 0;
    if (g_fbsc.fgen == fgen && g_fbsc.pass == g_pass.serial && g_fbsc.setrt_n == g_setrt_n && g_setrt_n) return 1;
    if (R.rt.n != g_fbsc.n || (R.rt.depth ? R.rt.depth->serial : UINT64_MAX) != g_fbsc.dser) return 0;
    for (int k = 0; k < R.rt.n && k < 8; k++) if ((R.rt.color[k] ? R.rt.color[k]->serial : UINT64_MAX) != g_fbsc.cser[k]) return 0;
    return 1;
}
static void fbc_keep(__unsafe_unretained NvShader *fs, uint64_t fgen, uint32_t cmask, uint8_t dup_omit) {
    g_fbsc.fs = fs; g_fbsc.agen = g_args_gen[1]; g_fbsc.fgen = fgen;
    g_fbsc.pass = g_pass.serial; g_fbsc.setrt_n = g_setrt_n;
    g_fbsc.ugen = g_args_ugen[1]; g_fbsc.huid = fb_cur_huid(fs); g_fbsc.rcg = g_ubo_rc_gen; g_fbsc.ubdv = g_ubd_ver;
    g_fbsc.pgen = pool_gen_cur(); g_fbsc.np = g_npend; g_fbsc.tb = S.tex_base;
    g_fbsc.n = R.rt.n; g_fbsc.cmask = cmask; g_fbsc.dup_omit = dup_omit; g_fbsc.dser = R.rt.depth ? R.rt.depth->serial : UINT64_MAX;
    for (int k = 0; k < R.rt.n && k < 8; k++) g_fbsc.cser[k] = R.rt.color[k] ? R.rt.color[k]->serial : UINT64_MAX;
}
// Pre-fragment stages (vertex, tessellation, geometry, task, mesh) sampling the active depth/stencil attachment through a texture slot while the same draw writes that plane
// (defined next to vtx_feedback_split after nvn_geometry.inc / ad_prog_build).
static void fb_prefrag_depth(__unsafe_unretained NvProg *pr, uint32_t dsw);
static inline void fb_rebind_dirty(uint8_t mask) {
    for (uint8_t m = mask; m; m &= (uint8_t)(m - 1)) args_dirty(__builtin_ctz(m));
}
// Called before the draw opens its render pass: if a snapshot is needed, end the current render pass, copy the snapshot (or reuse a valid one) and register the substitution (used by this draw's argument encoding)
static __attribute__((noinline)) void fb_prepare_slow(__unsafe_unretained NvProg *pr);
static inline __attribute__((always_inline)) void fb_prepare(__unsafe_unretained NvProg *pr) {
    __unsafe_unretained NvShader *fs = pr ? pr->sh[1] : nil;
    int prefrag_ds = R.rt.depth && !S.rast_discard && ((S.ds.dt && S.ds.dw) || S.ds.st) &&
        (!pr || !pr->ad_built || (pr->ad_ltex_slot & 0x1du) || geo_drawing() || mtk_drawing());
    if (__builtin_expect(!fs && pr && g_enc && !prefrag_ds &&
        g_fb_pass == g_stat_pass && !(g_fb_dread | g_fb_rebind) &&
        !(g_fb_pool_seq && g_fb_pool_seq == g_draw_seq), 0)) {
        g_draw_seq++; g_fb_n = 0; g_fb_stages = 0;
        if (R.rt.depth && !S.rast_discard) {
            if (!(g_fb_dwrote & FB_DS_DEPTH) && S.ds.dt && S.ds.dw) g_fb_dwrote |= FB_DS_DEPTH;
            if (!(g_fb_dwrote & FB_DS_STENCIL) && stencil_draw_may_write()) g_fb_dwrote |= FB_DS_STENCIL;
        }
        return;
    }
    if (__builtin_expect(fs && g_enc && !prefrag_ds &&
        fs->fb_c_pass == g_pass.serial && fs->fb_c_setrt == g_setrt_n &&
        fs->fb_c_agen == g_args_gen[1] && fs->fb_c_fgen == fbc_gen_sub() &&
        fs->fb_c_spass == g_fb_pass && g_fb_pass == g_stat_pass &&
        !(g_fb_rmask | g_fb_dread | g_fb_rebind) &&
        !(g_fb_pool_seq && g_fb_pool_seq == g_draw_seq) &&
        fb_texu_clean(fs, &fs->fb_c_ugen, &fs->fb_c_huid, fs->fb_c_rcg, fs->fb_c_ubdv, fs->fb_c_pgen, fs->fb_c_np, fs->fb_c_tb), 1)) {
        g_draw_seq++; g_fb_n = 0; g_fb_stages = 0;
        if (__builtin_expect((fs->fb_c_cmask & ~g_fb_wmask) != 0 && !S.rast_discard, 0)) {   // a discarding draw writes no attachment
            uint32_t chm = S.chmask.mask;
            chm = (chm | (chm >> 1)) & 0x55555555u; chm = (chm | (chm >> 2)) & 0x11111111u;
            chm = (chm | (chm >> 3)) & 0x03030303u; chm = (chm | (chm >> 6)) & 0x000f000fu;
            g_fb_wmask |= fs->fb_c_cmask & ((chm | (chm >> 12)) & 0xffu) & (fs->rf.color_known ? fs->rf.color_mask : 0xffu);
        }
        uint32_t dsw_want = (uint32_t)((S.ds.dt && S.ds.dw) ? FB_DS_DEPTH : 0) | (S.ds.st ? FB_DS_STENCIL : 0);
        if (__builtin_expect(fs->fb_c_has_depth && (dsw_want & ~g_fb_dwrote) != 0 && !S.rast_discard, 0)) {
            if (!(g_fb_dwrote & FB_DS_DEPTH) && S.ds.dt && S.ds.dw) g_fb_dwrote |= FB_DS_DEPTH;
            if (!(g_fb_dwrote & FB_DS_STENCIL) && stencil_draw_may_write())
                g_fb_dwrote |= FB_DS_STENCIL;
        }
        return;
    }
    fb_prepare_slow(pr);
}
// Flush any unlanded pending clear or earlier writes to color attachment k before a direct read when a feedback view or snapshot cannot be substituted.
static void fb_color_flush_direct(int k, uint32_t wm) {
    if (!g_enc && R.clear_c[k]) {
        if (g_nlc && lc_overlaps_tex(R.rt.color[k])) lc_land_tex(R.rt.color[k]);
        rp_flush(); fb_pass_sync();
    } else if (g_enc && (g_fb_wmask >> k & 1)) {
        g_fb_split++; rp_end(); fb_pass_sync();
    }
    if (!(wm >> k & 1)) g_fb_rmask |= 1u << k;
}
static __attribute__((noinline)) void fb_prepare_slow(__unsafe_unretained NvProg *pr) {
    const int pool_was_active = g_fb_pool_seq && g_fb_pool_seq == g_draw_seq;
    g_draw_seq++; g_fb_n = 0; g_fb_stages = 0;
    if (g_fb_rebind) { fb_rebind_dirty(g_fb_rebind); g_fb_rebind = 0; }   // the previous draw had a substituted binding: re-encode those stages with the original bindings this time
    if (!pr || (!R.rt.n && !R.rt.depth) || !fb_mode()) { if (pool_was_active) args_dirty(1); return; }
    __unsafe_unretained NvShader *fs = pr->sh[1];   // the program holds it
    fb_pass_sync();
    uint32_t dsw = 0;
    if (R.rt.depth && !S.rast_discard) {
        if (S.ds.dt && S.ds.dw) dsw |= FB_DS_DEPTH;
        if (stencil_draw_may_write()) dsw |= FB_DS_STENCIL;
    }
    if (!fs) {
        if (pool_was_active) args_dirty(1);
        fb_ds_before_write(dsw);
        if (dsw) fb_prefrag_depth(pr, dsw);
        g_fb_dwrote |= dsw;
        if (g_fb_n) { g_fb_seq = g_draw_seq; g_fb_rebind = g_fb_stages; fb_rebind_dirty(g_fb_stages); }
        return;
    }   // vertex-only / pre-fragment depth-only draws can still write either plane and sample depth
    uint64_t fgen = fbc_gen_sub();
    uint8_t fb_omit = g_enc ? g_pass.dup_omit : rt_dup_omit(&R.rt, R.dup_prefer);
    int rt_same = g_fbsc.fs && fbc_rt_same(fgen, fb_omit);
    uint32_t rt_cmask;
    if (rt_same) rt_cmask = g_fbsc.cmask;
    else { rt_cmask = 0; for (int k = 0; k < R.rt.n && k < 8; k++) if (R.rt.color[k] && !(fb_omit >> k & 1)) rt_cmask |= 1u << k; }
    uint32_t chm = S.chmask.mask;
    chm = (chm | (chm >> 1)) & 0x55555555u; chm = (chm | (chm >> 2)) & 0x11111111u;
    chm = (chm | (chm >> 3)) & 0x03030303u; chm = (chm | (chm >> 6)) & 0x000f000fu;
    uint32_t wm = S.rast_discard ? 0 : rt_cmask & ((chm | (chm >> 12)) & 0xffu) & (fs->rf.color_known ? fs->rf.color_mask : 0xffu);
    if (__builtin_expect(g_enc && (wm & g_fb_rmask), 0)) { g_fb_split++; rp_end(); fb_pass_sync(); }   // an earlier draw of this pass read an attachment this one writes: it must not see these writes
    if (__builtin_expect(g_enc && (dsw & g_fb_dread), 0)) fb_ds_before_write(dsw);
    if (R.rt.depth && dsw) fb_prefrag_depth(pr, dsw);
    ubo_local_rc urc; urc.probed = 0;
    if (R.rt.depth) fb_depth_rule(&urc, fs, dsw);
    if (R.rt.n && R.rt.depth && g_fb_dread != FB_DS_BOTH) {
        if (fs->rf.pool && pool_ds_read(R.rt.depth)) {
            if (fb_pool_depth(fs, dsw)) {
                g_fb_pool_seq = g_draw_seq;
            } else {
                g_fb_dread_pool = 1;
                g_fb_dread |= FB_DS_BOTH;
            }
        }
        if (fs->rf.dyn) g_fb_dread |= FB_DS_BOTH;
    }
    if (pool_was_active != (g_fb_pool_seq == g_draw_seq)) args_dirty(1);
    sh_lists(fs);
    int fbc_hit = rt_same && g_fbsc.fs == fs && g_fbsc.agen == g_args_gen[1] && g_fbsc.fgen == fgen &&
                  fs->fb_texu_ok && fb_texu_clean(fs, &g_fbsc.ugen, &g_fbsc.huid, g_fbsc.rcg, g_fbsc.ubdv, g_fbsc.pgen, g_fbsc.np, g_fbsc.tb);
    int fbc_keepable = fs->fb_texu_ok && (!fs->fb_texu_mask || (!g_pend_over && !g_sbw_over));
    // When fbc_hit is true, no binding of fs names any color attachment of R.rt, so fb_tile_plan cannot find a tile-read attachment either.
    uint64_t tile[4]; int ntile = fbc_hit ? 0 : fb_tile_plan(pr, wm, tile);
    const uint8_t *texs; int ntexs = fbc_hit ? 0 : sh_tex_list(fs, &texs);
    uint64_t cser[8] = {0}, cser_min = UINT64_MAX, cser_max = 0, dser_cur = R.rt.depth ? R.rt.depth->serial : 0;
    uint64_t cloc[8] = {0}, cloc_min = UINT64_MAX, cloc_max = 0;
    const void *croot[8] = {0};
    int rtn = R.rt.n < 8 ? R.rt.n : 8;
    if (ntexs) {
        for (int k = 0; k < rtn; k++) if (R.rt.color[k] && !(fb_omit >> k & 1)) {
            uint64_t s = R.rt.color[k]->serial; cser[k] = s;
            if (s < cser_min) cser_min = s;
            if (s > cser_max) cser_max = s;
            uint64_t l = tex_loc_tag(R.rt.color[k]); cloc[k] = l;
            if (l) {
                if (l < cloc_min) cloc_min = l;
                if (l > cloc_max) cloc_max = l;
            }
        }
    }
    for (int ti = 0; ti < ntexs; ti++) {
        const nvn_rbind *b = &fs->rf.b[texs[ti]];
        if (b->kind == NVN_RB_TEXU && !fs->fb_texu_ok) fbc_keepable = 0;
        int image = b->kind == NVN_RB_IMG && !b->rw && !b->atom && b->reg < 32;
        // A texture named by one handle in a uniform buffer (TEXU): encode_args resolves it as below and substitutes the snapshot as it does a slot's (fb_snapshot_slot). FINAL FANTASY XII
        // THE ZODIAC AGE's limit-break echo (e40adef79f6f29b7, 6 draws a frame) samples the 1920x1080 layer it blends into through one: magenta strokes over the effect while only slots were
        // looked at here. A handle has no slot, so it never reads the tile, and its sampler is not a slot's, so no level is pinned for it. Arrays and tables of handles are not taken
        int texu = b->kind == NVN_RB_TEXU && !b->n;
        if (!image && !texu && (b->kind != NVN_RB_TEX || b->reg >= NTEX)) continue;
        uint64_t handle = image ? bound_img(1, b->reg) : texu ? ubo_local_bind_handle(&urc, 1, b) : bound_tex(1, b->reg);
        int tid = texu ? ubo_tex_id((uint32_t)handle) : bound_tex_id(handle); if (tid < 0) continue; uint64_t ser = tid_ser(tid); if (!ser) continue;
        uint64_t tloc = tid_loc(tid);
        int ser_in = ser >= cser_min && ser <= cser_max;
        int loc_in = tloc && tloc >= cloc_min && tloc <= cloc_max;
        if (__builtin_expect((!ser_in && !loc_in) || ser == dser_cur, 1)) continue;
        for (int k = 0; k < rtn; k++) {
            if (cser[k] != ser && (!cloc[k] || tloc != cloc[k] || !fb_tid_aliases_rt(tid, R.rt.color[k], &croot[k]))) continue;
            fbc_keepable = 0;
            if (!image && !texu && (tile[b->reg >> 6] >> (b->reg & 63) & 1)) { PD("N %llu same-pass feedback sampling: slot %d reads attachment %d ser=%llu from the tile", g_stat_pass + !g_enc, b->reg, k, (unsigned long long)cser[k]); continue; }   // fb_tile_plan
            uint64_t aser; int lv, sl; rt_sub(&R.rt, k, &aser, &lv, &sl);
            int img_unsnap = 0;
            os_unfair_lock_lock(&g_rmu);
            id<MTLTexture> t;
            if (image) {
                int real; uint64_t rid;
                t = img_binding(tid, b, &rid, &real);
                if (!real) t = nil;
                else if (!fb_image_view(tid, b, t)) { img_unsnap = 1; t = nil; }
            } else {
                void *tv = NULL; tex_fast_rid(tid, &tv); t = (__bridge id<MTLTexture>)tv;
            }
            os_unfair_lock_unlock(&g_rmu);
            if (!t) {
                if (img_unsnap && !g_enc && R.clear_c[k]) {
                    if (g_nlc && lc_overlaps_tex(R.rt.color[k])) lc_land_tex(R.rt.color[k]);
                    rp_flush(); fb_pass_sync();
                }
                continue;
            }
            int dup = 0; for (int q = 0; q < g_fb_n; q++) dup |= g_fb_src[q] == t && (g_fb_dtt[q] == 0xff || g_fb_dtt[q] == b->dtt); if (dup) continue;
            NSUInteger tl = 0, ts = 0; id<MTLTexture> base = fb_mtl_root_off(t, &tl, &ts);
            if (tl + t.mipmapLevelCount <= (NSUInteger)lv || tl > (NSUInteger)lv) continue;   // the sampled levels do not include the attachment's level (mip generation etc.): not feedback
            NSUInteger tn = t.textureType == MTLTextureType2DArray || t.textureType == MTLTextureTypeCubeArray || t.textureType == MTLTextureType2DMultisampleArray ? t.arrayLength * (t.textureType == MTLTextureTypeCubeArray ? 6 : 1) : t.textureType == MTLTextureTypeCube ? 6 : 1;
            uint32_t an = rt_view_layers(R.rt.color[k], &R.rt.cview[k], R.rt.has_cview[k], lv, sl);
            if (!g_rp.sm_pass && !g_rp.fsp_pass && base.textureType != MTLTextureType3D && (ts + tn <= (NSUInteger)sl || ts >= (NSUInteger)sl + an)) continue;   // nor any of its layers: not feedback
            // What the draw is given depends on the levels it reads (fb_reach), a: the attachment's level in the view. The attachment's level read through a texture holds no defined data
            // on Apple's GPUs while its pass renders it, and a linear mip filter fetches the level above an integer LOD even at weight 0: Donkey Kong Bananza's environment cube (128x128,
            // 8 levels, R11G11B10F, levels 1..7 each drawn from the one above with an explicit level) got NaN texels from sampling its full view; its reflections spread them over the scene
            // through the cube's prefilter, and bloom turned them into white blotches.
            // - One level other than the attachment's (a pinned sampler): a view of that level alone, whichever side it lies on. Donkey Kong Bananza's bloom chains (576x324 R11G11B10F,
            //   5 levels) upsample with ad1a5991aaad135e, its sampler's LOD clamp n + 1..n + 1; the view of the levels below clamped that read to n - 1: the stage intro's neon letters
            //   came out fat and filled. Several levels, all above the attachment's: the view as it is.
            // - Levels from below the attachment's, or no sampler known (a mip-chain pass that picks the level below with an explicit LOD through a sampler that clamps nothing: the cube
            //   above, agl's mip chain de4e1bfab0572149 in Ocarina of Time): a view of the levels below, with the same base and so the same level numbers. No copy. Exact when the clamp
            //   ends below the attachment's level; a shader that picks a level at or above it with its own LOD reads the view's last level instead (no game is known to do it).
            // - Otherwise the clamp starts at the attachment's level (a pinned read of the level the pass renders, a range or a fractional LOD from there up), or the pass renders the
            //   view's base level with no sampler known: a snapshot of the whole view, its type, sizes, layers and levels, so the shader's LODs and the sampler's clamp keep their meaning,
            //   with the levels the sampler can reach copied (every level when it is not known). A view of the attachment's level and layer alone is the single-level 2D snapshot this
            //   rule began with
            int n = (int)t.mipmapLevelCount, a = lv - (int)tl, lo = 0, hs = n - 1, hi = n - 1;
            int known = !image && !texu && fb_reach(fs, b->reg, (int)(handle >> 20), n, &lo, &hs, &hi);
            if (g_fb_mode == 1 && !((wm | g_fb_wmask) >> k & 1) && !R.clear_c[k]) { g_fb_rmask |= 1u << k; continue; }   // nothing in this pass has written or cleared it so far: read directly
            if (n != 1 && known && lo == hs && lo != a) {
                if (g_fb_n >= FB_SUB_MAX) {
                    fb_color_flush_direct(k, wm);
                    RED_ONCE(210, "same-pass feedback sampling: more than %d substitutions in one draw (shader %s); left as is", FB_SUB_MAX, fs->key);
                    continue;
                }
                id<MTLTexture> use = fb_view(tid, ser, base, t, tl + (NSUInteger)lo, 1, ts, tn);
                if (!use) { fb_color_flush_direct(k, wm); RED_ONCE(143, "same-pass feedback sampling: cannot make the view of level %lu that the sampler pins (format %lu); left as is", (unsigned long)(tl + (NSUInteger)lo), (unsigned long)t.pixelFormat); continue; }
                if (g_fb_use[g_fb_n] && g_fb_use[g_fb_n] != use) defer_obj_unref(g_fb_use[g_fb_n]);
                g_fb_src[g_fb_n] = t; g_fb_use[g_fb_n] = use; g_fb_rid[g_fb_n] = use.gpuResourceID._impl; g_fb_dtt[g_fb_n] = 0xff; g_fb_n++; g_fb_stages |= 1u << 1;
                static int once; if (!once++) MLOG("same-pass feedback sampling: shader %s renders level %d of a view of levels %lu+%lu; its sampler pins level %lu, which it samples alone", fs->key, lv, (unsigned long)tl, (unsigned long)t.mipmapLevelCount, (unsigned long)(tl + (NSUInteger)lo));
                continue;
            }
            if (known && lo > a) continue;   // a range of levels above the attachment's: the view as it is
            if (a > 0 && (!known || lo < a)) {
                if (g_fb_n >= FB_SUB_MAX) {
                    fb_color_flush_direct(k, wm);
                    RED_ONCE(210, "same-pass feedback sampling: more than %d substitutions in one draw (shader %s); left as is", FB_SUB_MAX, fs->key);
                    continue;
                }
                id<MTLTexture> use = fb_view(tid, ser, base, t, tl, (NSUInteger)a, ts, tn);
                if (!use) { fb_color_flush_direct(k, wm); RED_ONCE(82, "same-pass feedback sampling: cannot make the view of levels %lu+%d below the attachment (format %lu); left as is", (unsigned long)tl, a, (unsigned long)t.pixelFormat); continue; }
                if (g_fb_use[g_fb_n] && g_fb_use[g_fb_n] != use) defer_obj_unref(g_fb_use[g_fb_n]);
                g_fb_src[g_fb_n] = t; g_fb_use[g_fb_n] = use; g_fb_rid[g_fb_n] = use.gpuResourceID._impl; g_fb_dtt[g_fb_n] = 0xff; g_fb_n++; g_fb_stages |= 1u << 1;
                static int once; if (!once++) MLOG("same-pass feedback sampling: shader %s renders level %d of a view of levels %lu+%lu; it samples a view of the levels below (mip-chain pass)", fs->key, lv, (unsigned long)tl, (unsigned long)t.mipmapLevelCount);
                continue;
            }
            // The snapshot has the view's type; the draw samples a view of it in the type the shader declares (the host holds cube maps as 2D arrays: encode_args would fit one)
            int single = n == 1 && tn == 1 && t.textureType == MTLTextureType2D, ty = (int)t.textureType, vt = b->dtt;
            int fits = vt == ty || (ty == MTLTextureType2DArray && ((vt == MTLTextureTypeCube && tn == 6) || (vt == MTLTextureTypeCubeArray && tn % 6 == 0)))
                || ((ty == MTLTextureTypeCube || ty == MTLTextureTypeCubeArray) && vt == MTLTextureType2DArray);
            if (t.sampleCount != 1 || !fits || (single ? ty != MTLTextureType2D :
                    ty != MTLTextureType2D && ty != MTLTextureType2DArray && ty != MTLTextureTypeCube && ty != MTLTextureTypeCubeArray)) {
                fb_color_flush_direct(k, wm);
                RED_ONCE(80, "same-pass feedback sampling: a sampled view the snapshot cannot stand in for (type %lu as %u, levels %lu+%d, layers %lu+%lu, attachment level %d layer %d, shader %s); left as is",
                         (unsigned long)t.textureType, (unsigned)b->dtt, (unsigned long)tl, n, (unsigned long)ts, (unsigned long)tn, lv, sl, fs->key);
                continue; }
            if (g_fb_n >= FB_SUB_MAX) {
                fb_color_flush_direct(k, wm);
                RED_ONCE(210, "same-pass feedback sampling: more than %d substitutions in one draw (shader %s); left as is", FB_SUB_MAX, fs->key);
                continue;
            }
            if (!known) lo = 0, hi = n - 1;   // every level the shader may name
            uint32_t need = (uint32_t)(((2ull << hi) - 1) & ~((1ull << lo) - 1));
            fb_shape_t shp = {base.pixelFormat, t.textureType, MAX(base.width >> tl, 1ul), MAX(base.height >> tl, 1ul), single ? 1 : t.arrayLength, (NSUInteger)n};
            NSUInteger w = shp.w, h = shp.h; int fresh;
            fb_cache_t *e = fb_snap_shape(cser[k], (__bridge const void *)base, (int)tl, (int)ts, &shp, g_fb_mode == 2, image, &fresh);
            if (!e) { fb_color_flush_direct(k, wm); continue; }
            id<MTLTexture> snap = e->snap;
            uint32_t miss = (!g_enc && R.clear_c[k]) ? need : (need & ~e->lvm);   // a snapshot taken since the last barrier lacks levels an earlier draw did not reach: copy those too
            if (miss) {
                if (g_nlc && lc_overlaps_tex(R.rt.color[k])) lc_land_tex(R.rt.color[k]);
                rp_flush();   // ends the pass, or lands a clear still waiting to be its load action: the snapshot holds the cleared content (fb_snap)
                if (!fam_is_valid(base)) { fam_clear_whole(snap); }
                else {
                    id<MTL4ComputeCommandEncoder> be = blit();
                    for (int m = 0; m < n; m++) if (miss >> m & 1) for (NSUInteger q = 0; q < tn; q++)
                        enc_b_copy_texture(be, base, ts + q, tl + (NSUInteger)m, MTLOriginMake(0, 0, 0), MTLSizeMake(MAX(w >> m, 1ul), MAX(h >> m, 1ul), 1), snap, q, (NSUInteger)m, MTLOriginMake(0, 0, 0));
                }
                if (fresh || e->bar == ~0ull) e->bar = g_fb_bar;
                e->tbar = g_fb_tex_bar; e->sub = g_sub_serial;   // rp_flush() above closed any preceding pass and may have invalidated this serial before the fresh copy landed
                e->lvm |= miss;
            } else if (g_enc && (g_fb_rmask >> k & 1)) rp_end();   // an earlier draw of this pass read the attachment directly: it must not see this pass's writes
            if (!g_enc) fb_pass_sync();
            MTLTextureSwizzleChannels sw = t.swizzle;
            int same = t.pixelFormat == snap.pixelFormat && (int)snap.textureType == vt && sw.red == MTLTextureSwizzleRed && sw.green == MTLTextureSwizzleGreen && sw.blue == MTLTextureSwizzleBlue && sw.alpha == MTLTextureSwizzleAlpha;
            id<MTLTexture> use = same ? snap : [snap newTextureViewWithPixelFormat:t.pixelFormat textureType:(MTLTextureType)vt levels:NSMakeRange(0, (NSUInteger)n) slices:NSMakeRange(0, tn) swizzle:sw];
            if (!use) { fb_color_flush_direct(k, wm); RED_ONCE(81, "same-pass feedback sampling: cannot create the snapshot view (format %lu); left as is", (unsigned long)t.pixelFormat); continue; }
            if (g_fb_use[g_fb_n] && g_fb_use[g_fb_n] != use) defer_obj_unref(g_fb_use[g_fb_n]);
            g_fb_src[g_fb_n] = t; g_fb_use[g_fb_n] = use; g_fb_rid[g_fb_n] = use.gpuResourceID._impl; g_fb_dtt[g_fb_n] = (uint8_t)vt; g_fb_n++; g_fb_stages |= 1u << 1;
            if (!miss) { g_fb_reuse++; PD("N %llu same-pass feedback sampling: attachment %d ser=%llu level %d layer %d: this draw samples the snapshot taken since the last barrier", g_stat_pass + !g_enc, k, (unsigned long long)cser[k], lv, sl); continue; }
            if (!single) { static int once; if (!once++) MLOG("same-pass feedback sampling: shader %s renders level %d layer %d of a view of levels %lu+%d, layers %lu+%lu; it samples a snapshot of the view (levels %d..%d copied)",
                                                            fs->key, lv, sl, (unsigned long)tl, n, (unsigned long)ts, (unsigned long)tn, lo, hi); }
            g_fb_count++;
            if (g_fb_count == 1 || g_fb_count == 10 || g_fb_count == 1000 || g_fb_count % 100000 == 0)
                MLOG("same-pass feedback sampling: snapshot #%llu, %llu draws reused one, %llu read the tile (%llu waited for their pipeline), %llu passes ended before a write to an attachment read directly (frame %llu pass %llu, shader %s %s %d samples attachment %d ser=%llu %lux%lu format %lu)", (unsigned long long)g_fb_count, (unsigned long long)g_fb_reuse, (unsigned long long)g_fb_tile_draws, (unsigned long long)g_fb_tile_wait, (unsigned long long)g_fb_split,
                     (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass + !g_enc, fs->key, texu ? "handle in uniform slot" : image ? "image slot" : "slot", b->reg, k, (unsigned long long)cser[k], (unsigned long)w, (unsigned long)h, (unsigned long)base.pixelFormat);
            PD("N %llu same-pass feedback sampling: attachment %d ser=%llu level %d layer %d copied into a snapshot; this draw samples the snapshot", g_stat_pass + !g_enc, k, (unsigned long long)cser[k], lv, sl);
            if (g_fb_tiled_bar && !image && !texu) {
                int has_call = 0;
                for (int c = 0; c < fs->rf.nfc && fs->rf.bf; c++) has_call |= fs->rf.bf->fc_reg[c] == b->reg;
                if (!has_call) bf_want_note(fs->key);   // a tile read after the tiled barrier once bf_want.tsv lists it (DM_NVN_BF_WANT)
            }
        } }
    if (!fbc_hit) { if (fbc_keepable) fbc_keep(fs, fgen, rt_cmask, fb_omit); else g_fbsc.fs = NULL; }
    g_fb_wmask |= wm; g_fb_dwrote |= dsw;
    if (g_fb_n) { g_fb_seq = g_draw_seq; g_fb_rebind = g_fb_stages; fb_rebind_dirty(g_fb_stages); }
    if (!g_fb_rebind && !pool_was_active && g_fb_pool_seq != g_draw_seq && g_enc && g_fb_mode == 1 && !(g_fb_rmask | g_fb_dread) &&
        g_fbsc.fs == fs && g_fbsc.pass == g_pass.serial && g_fbsc.setrt_n == g_setrt_n && g_setrt_n &&
        g_fb_pass == g_stat_pass && fs->fb_texu_ok && (!fs->fb_texu_mask || (!g_pend_over && !g_sbw_over)) &&
        (!R.rt.depth || (R.rt.depth->serial && fs->fbd_dser == R.rt.depth->serial && fs->fbd_agen == g_args_gen[1] && fs->fbd_fgen == fgen &&
                         fb_texu_clean(fs, &fs->fbd_ugen, &fs->fbd_huid, fs->fbd_rcg, fs->fbd_ubdv, fs->fbd_pgen, fs->fbd_np, fs->fbd_tb)))) {
        fs->fb_c_pass = g_pass.serial; fs->fb_c_setrt = g_setrt_n;
        fs->fb_c_agen = g_args_gen[1]; fs->fb_c_fgen = fgen; fs->fb_c_spass = g_fb_pass;
        fs->fb_c_ugen = g_args_ugen[1]; fs->fb_c_huid = fb_cur_huid(fs); fs->fb_c_rcg = g_ubo_rc_gen; fs->fb_c_ubdv = g_ubd_ver;
        fs->fb_c_pgen = pool_gen_cur(); fs->fb_c_np = g_npend; fs->fb_c_tb = S.tex_base;
        fs->fb_c_cmask = (uint8_t)rt_cmask; fs->fb_c_has_depth = R.rt.depth != NULL;
    } else fs->fb_c_pass = 0;
    if (ntile) { g_fb_tseq = g_draw_seq; g_fb_tile_draws++;
        if (g_fb_tile_draws == 1 || g_fb_tile_draws == 1000 || g_fb_tile_draws % 100000 == 0)
            MLOG("same-pass feedback sampling: draw #%llu reads its attachments from the tile, %llu snapshots so far (frame %llu, shader %s, attachments %#x)", (unsigned long long)g_fb_tile_draws, (unsigned long long)g_fb_count,
                 (unsigned long long)atomic_load(&g_cur_frame), fs->key, g_fb_tdesc.fbmask); }
}
