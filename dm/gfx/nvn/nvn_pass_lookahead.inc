// Replay cursor, command-stream lookaheads, and level-grouped render passes (included by nvn_mtl.m).
// ---------- Replay position: the lookaheads (cs_hoist_try, lc, mdx_prescan, ixc / wide scans, geometry runs) walk on from here with op_next ----------
static const uint8_t *g_exec_next;   // The op following the current draw in the replay
static const uint8_t *g_exec_cur;    // The current draw's own op (set with g_exec_next)
static const uint8_t *g_ret[16]; static int g_ret_n;   // Call return stack of the replay (at OP_CALL the caller's next op is pushed)
static const uint64_t *g_rest; static int g_nrest;      // Handles in this submission still to be replayed after the current handle
void mtl_exec_rest(const uint64_t *h, int n) { g_rest = h; g_nrest = n; }
typedef struct { const uint8_t *p, *ret[8]; int ret_n, rest_i, bad, pass_multi; } op_cursor;   // pass_multi: a scan that moves no work steps over indirect multi-draws
static int op_next(op_cursor *c, const uint8_t **out, op_hdr *oh, const void **oa) {
    for (int guard = 0; guard < 1000000; guard++) {
        if (!c->p) return 0;
        op_hdr h; memcpy(&h, c->p, sizeof h); const void *a = c->p + 8;
        switch (h.op) {
            // The live draws and their argument addresses are resolved at replay. A speculative scan cannot move work across this range.
            case OP_MULTI_DRAW: if (c->pass_multi) break; c->bad = 1; return 0;
            case OP_END:
                if (c->ret_n) c->p = c->ret[--c->ret_n];
                else if (c->rest_i < g_nrest) c->p = (const uint8_t *)g_rest[c->rest_i++];
                else { c->p = NULL; return 0; }
                continue;
            case OP_JUMP: memcpy(&c->p, a, 8); continue;
            case OP_CALL: { uint64_t t; memcpy(&t, a, 8); if (c->ret_n >= 8) { c->bad = 1; return 0; }
                c->ret[c->ret_n++] = c->p + h.size; c->p = (const uint8_t *)t; continue; }
            default: break;
        }
        const uint8_t *p = c->p; c->p += h.size;
        if (out) *out = p; if (oh) *oh = h; if (oa) *oa = a; return 1;
    }
    c->bad = 1; return 0;
}
// A draw counts samples for occlusion queries only while a report can see them. A reset drops the slots since the last report unread
// (Occlusion queries), so after a samples-passed reset or report whose next samples-passed op in this submission is a reset, the draws up to it count into slots nothing reads:
// they are encoded with counting off and take no slot (draw_). The reported values are the same. When the next op is a report, or the scan does not find one (the submission's
// end, which adds its last slots at completion; 20,000 ops; a call stack deeper than the cursor's), they count as before. Ocarina of Time puts its own reset and report around
// each queried draw (about 1,800 a frame), and every other draw in between counted: on an M1 at Kokiri Forest about -0.2 ms of GPU time a frame (PR #2574)
static void vis_need_scan(const uint8_t *next) {   // at a samples-passed reset or report: next, the op after it in replay order
    g_vis_need = 1;
    if (!next || g_ret_n > 8) return;
    op_cursor cur = {.p = next, .ret_n = g_ret_n, .pass_multi = 1}; memcpy(cur.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
    const uint8_t *q; op_hdr h; const void *a;
    for (int guard = 0; guard < 20000 && op_next(&cur, &q, &h, &a); guard++) {
        if (h.op != OP_RESET_COUNTER && h.op != OP_REPORT_COUNTER) continue;
        uint64_t t; memcpy(&t, a, 8); if ((t & ~(3ull << 62)) != NVN_COUNTER_TYPE_SAMPLES_PASSED) continue;
        g_vis_need = h.op == OP_REPORT_COUNTER; return;
    }
}
static void draw(const p_draw *dw, const p_draw_idx *di);
static void sd_need(sd_att *t, int why) { if (!t->state) { t->state = 1; t->why = (uint8_t)why; } }   // why: 1 a draw reads it as a texture 2 as an attachment, drawn before cleared 3 copy 4 texture clear 5 scanned to the end undecided 6 no start point / index unavailable
static void sd_finish(void) {
    if (!g_nsd) return;
    // Unchanged, loaded attachments already have their content in memory. Their proof depends only on writes in this pass, independently of future bindless readers or the optional lookahead.
    for (int i = 0; i < g_nsd; i++) sd_need(&g_sd[i], 6);   // Pass ended outside the list / index unavailable: always write back
    // If a combined depth-stencil compressed family attachment was cross-size sanitized on one plane and the other plane is stored, store both planes so both hold valid compressed blocks
    int ds_store = 0; void *ds_tex = NULL;
    for (int i = 0; i < g_nsd; i++) { sd_att *t = &g_sd[i]; if (t->depth && t->fam_san) ds_tex = t->fam_tex; }
    if (ds_tex) for (int i = 0; i < g_nsd; i++) { sd_att *t = &g_sd[i]; if (t->depth && t->fam_tex == ds_tex && !(t->load && !t->wrote)) ds_store = 1; }
    for (int i = 0; i < g_nsd; i++) {
        sd_att *t = &g_sd[i]; int udc_dead = t->load && !t->wrote;
        // A loaded color tile with no raster output or clear holds only the old memory contents. Storing it can overwrite image writes to the same texture
        // (Dark Souls' image-only AO pass). Mixed tile/image writers retain their store.
        int img_dead = t->depth == 0 && t->load && t->img && !t->rast;
        int dead = (udc_dead || img_dead) && !(ds_store && t->depth && t->fam_tex == ds_tex);
        MTLStoreAction sa = dead ? MTLStoreActionDontCare : MTLStoreActionStore;
        if (t->depth == 1) [g_enc setDepthStoreAction:sa]; else if (t->depth == 2) [g_enc setStencilStoreAction:sa]; else [g_enc setColorStoreAction:sa atIndex:(NSUInteger)t->idx];
        if (t->wrote) fb_snap_invalidate(t->ser);   // a closed pass that wrote this color or depth/stencil target makes any pre-pass snapshot stale (Mario Tennis Fever #4058, Kirby #4115)
        if (t->depth && t->fam_tex) {
            id<MTLTexture> dtex = (__bridge id<MTLTexture>)t->fam_tex;
            if (!dead) {
                fam_mark_valid(dtex);
                fb_pool_note_depth_write(dtex);
                int cleared = (g_rp.ds_cc_cl & (t->depth == 1 ? 1u : 2u)) != 0;
                if (cleared) {
                    if ((g_rp.ds_cc_cl & 4u) && !g_rp.ds_whole && !t->img) {
                        ds_cc_ent *ce = ds_cc_find(dtex, 1);
                        if (t->depth == 1) { ce->d_ok = 1; ce->dval = g_rp.ds_cval_d; ce->d_dw = g_rp.ds_dw; ce->d_dh = g_rp.ds_dh; }
                        else { ce->s_ok = 1; ce->sval = g_rp.ds_cval_s; ce->s_dw = g_rp.ds_sw; ce->s_dh = g_rp.ds_sh; }
                    } else {
                        ds_cc_ent *ce = ds_cc_find(dtex, 0);
                        if (ce) { if (t->depth == 1) ce->d_ok = 0; else ce->s_ok = 0; }
                    }
                } else {
                    ds_cc_ent *ce = ds_cc_find(dtex, 0);
                    if (ce) {
                        if (g_rp.ds_whole || t->img) {
                            if (t->depth == 1) ce->d_ok = 0; else ce->s_ok = 0;
                        } else if (t->depth == 1 && g_rp.ds_dw) {
                            if (g_rp.ds_dw > ce->d_dw) ce->d_dw = g_rp.ds_dw;
                            if (g_rp.ds_dh > ce->d_dh) ce->d_dh = g_rp.ds_dh;
                        } else if (t->depth == 2 && g_rp.ds_sw) {
                            if (g_rp.ds_sw > ce->s_dw) ce->s_dw = g_rp.ds_sw;
                            if (g_rp.ds_sh > ce->s_dh) ce->s_dh = g_rp.ds_sh;
                        }
                    }
                }
            } else if (!udc_dead) {
                ds_cc_ent *ce = ds_cc_find(dtex, 0);
                if (ce) { if (t->depth == 1) ce->d_ok = 0; else ce->s_ok = 0; }
            }
        } else if (t->fam_tex) {
            id<MTLTexture> ctex = (__bridge id<MTLTexture>)t->fam_tex;
            if (!dead) {
                fam_mark_valid(ctex);
                int cleared = (g_rp.col_cc_cl >> t->idx & 1) != 0;
                if (cleared && g_stat_draw == g_ua_rp_draws && !g_rp.ds_whole && !t->img && !t->wwhy) {
                    col_cc_ent *ce = col_cc_find(ctex, 1);
                    ce->ok = 1; ce->cc = g_rp.col_cc_val[t->idx];
                } else {
                    col_cc_inv(ctex);
                }
            } else if (!udc_dead) {
                col_cc_inv(ctex);
            }
        }
        g_sd_n_all++; if (dead) { g_sd_n_dead++; g_sd_dead_bytes += t->bytes; g_bw_store -= t->bytes; if (udc_dead) g_udc_saved_bytes += t->bytes; }
        if (!t->state) t->why = 5;
        PD("Z %llu %s ser=%llu lv%u sl%u %s why=%d by=%s slot=%d", g_stat_pass, t->depth == 1 ? "d" : t->depth == 2 ? "s" : "c", (unsigned long long)t->ser, t->lv, t->sl, dead ? "dontcare" : "store", dead ? 0 : t->why, t->why == 1 && t->wkey ? t->wkey : "-", t->wslot);
        PD("U %llu %s ser=%llu lv%u sl%u runtime=%s reason=%s state=%d load=%d", g_stat_pass, t->depth == 1 ? "d" : t->depth == 2 ? "s" : "c", (unsigned long long)t->ser, t->lv, t->sl, t->wrote ? "written" : "unwritten", t->wwhy == 1 ? "image_write" : t->wwhy == 2 ? "color_write_mask" : t->wwhy == 4 ? "depth_write" : t->wwhy == 5 ? "stencil_write" : "none", t->state, t->load);
    }
    g_nsd = 0; g_sd_pend = 0; g_sd_dup_mask = 0;
}
// Continue scanning in real replay order: current list -> callers at each level (return stack from the top down) -> remaining handles of this submit; the render pass necessarily ends when the submit ends (rp_flush before commit)
// Coverage proof (holds only if all are satisfied; anything unrecognized is treated as not holding):
//   Shader: the vertex position xyz is taken as-is from one vertex attribute, w is 1 or the same attribute's .w (dmsh_reflect raster_facts); the fragment does not discard, does not write sample_mask, and writes this color index
//   State: this attachment has no blending, a full write mask, no alpha-to-coverage, fill mode, no depth test (or ALWAYS), no stencil test, single sample, not 3D
//   Vertices: non-indexed or 8 / 16 / 32-bit indexed draws, with indices and positions both read from CPU-visible pool memory; the scissor / viewport / geometry / winding / depth clipping decisions are in nvn_cover.h (pure functions, with unit tests)
// Read float2/3/4 or half2/3/4 attribute a of all vertices (non-indexed or 8 / 16 / 32-bit indexed; vertex number = first + k or index value + base_vertex), with missing components filled with 0 / 1 per the fetch rules.
// Returns 0 on success, a reason code on failure (6 vertex count / index type, 7 attribute index, 8 format / stream, 9 out of bounds, 10 address)

int nvn_dpool_base(const void *pool, int tex);   // hle_nvn.c: where a descriptor pool's IDs start in the host table
static inline void state_scissor(const void *a) {
    R.sc = *(const p_scissor *)a; R.has_sc = 1; g_ed_dirty |= ED_SC;
}
static inline int state_ne(const void *a, const void *b, size_t n) { return memcmp(a, b, n) != 0; }
static inline void state_bind_state(const void *a) {
    const p_bind_state *b = a;
    switch (b->kind) {
        case 0: { blend_st bs; memcpy(&bs, b->bytes, sizeof bs); bs.pad = 0; blend_st *d = &S.blend[bs.target];
            if (state_ne(d, &bs, sizeof bs)) { *d = bs; PSO_DIRTY(); } break; }
        case 1: if (state_ne(&S.color, b->bytes, sizeof S.color)) { memcpy(&S.color, b->bytes, sizeof S.color); PSO_DIRTY(); } break;
        case 2: if (state_ne(&S.chmask, b->bytes, sizeof S.chmask)) { memcpy(&S.chmask, b->bytes, sizeof S.chmask); PSO_DIRTY(); } break;
        case 3: if (state_ne(&S.ms, b->bytes, sizeof S.ms)) { memcpy(&S.ms, b->bytes, sizeof S.ms); PSO_DIRTY(); } break;
        case 4: if (state_ne(&S.poly, b->bytes, sizeof S.poly)) { memcpy(&S.poly, b->bytes, sizeof S.poly); g_ed_dirty |= ED_CULL | ED_WIND | ED_FILL | ED_BIAS | ED_CLIP; } break;
        case 5: if (state_ne(&S.ds, b->bytes, sizeof S.ds)) { memcpy(&S.ds, b->bytes, sizeof S.ds); g_dss_dirty = 1; } break;
    }
}
static inline void state_bind_vattr(const void *a) {
    const p_bind_vattr *b = a;
    int n = b->n < 0 ? 0 : b->n > 32 ? 32 : b->n;
    if (S.nattr != n || memcmp(S.attr, b->st, 4 * (size_t)n)) { memcpy(S.attr, b->st, 4 * (size_t)n); S.nattr = n; g_vattr_gen++; PSO_DIRTY_V(); }
}
static inline void state_bind_vstream(const void *a) {
    const p_bind_vstream *b = a;
    int n = b->n < 0 ? 0 : b->n > 16 ? 16 : b->n;
    if (S.nstream != n || memcmp(S.stream, b->st, 8 * (size_t)n)) {
        for (int i = 0; i < n; i++) if (S.stream[i].stride != b->st[i].stride) g_vbuf_dirty |= 1u << i;
        memcpy(S.stream, b->st, 8 * (size_t)n); S.nstream = n; g_vstream_gen++; PSO_DIRTY_V();
    }
}
static inline void state_vbuf_range(unsigned slot, NVNbufferRange range) {
    if (S.vbuf[slot].address == range.address && S.vbuf[slot].size == range.size) return;
    S.vbuf[slot] = range;
    uint32_t bit = 1u << slot;
    g_vbuf_dirty |= bit;
    if (g_vbuf_ubd_ver == g_ubd_ver) {
        uint64_t a = range.address, n = range.size;
        int clean = !a || !n || (ubd_sparse_fast_ok() && n <= UINT64_MAX - a && (a + n <= g_ubd_env_lo || a >= g_ubd_env_hi));
        if (clean) g_vbuf_ubd_clean |= (uint16_t)bit; else g_vbuf_ubd_clean &= (uint16_t)~bit;
    }
    if (__builtin_expect(!(g_vbuf_unaligned_mask & 0x10000u), 1)) {
        if ((range.address & 3) && range.size) g_vbuf_unaligned_mask |= bit; else g_vbuf_unaligned_mask &= ~bit;
    }
}
static inline void state_bind_vbuf1(const void *a) {
    const p_bind_vbuf1 *b = a;
    if (b->index < 16) state_vbuf_range(b->index, (NVNbufferRange){b->addr, b->size});
}
static inline void state_bind_ubo_small(const void *a) {
    const p_bind_ubo_small *b = a;
    unsigned st = b->stage, idx = b->index;
    if (st < NVN_RESOURCE_STAGES && idx < 16) {
        S.ubo_set[st] |= (uint16_t)(1u << idx);
        p_bind_buf *d = &S.ubo[st][idx];
        if (d->addr != b->addr || d->size != (uint64_t)b->size || d->stage != (int32_t)st || d->index != (int32_t)idx) {
            if (d->size != (uint64_t)b->size || (d->addr != 0) != (b->addr != 0)) g_cbsize_gen[st]++;
            d->stage = (int32_t)st; d->index = (int32_t)idx; d->addr = b->addr; d->size = b->size;
            args_dirty_ubo_reg((int)st, (int)idx);
            uint64_t sz = b->size ? (uint64_t)b->size : 1ull;
            if (__builtin_expect(g_nubd > 0 && b->addr && (!ubd_sparse_fast_ok() || sz > UINT64_MAX - b->addr || (b->addr + sz > g_ubd_env_lo && b->addr < g_ubd_env_hi)), 0))
                g_args_ubd_ugen[st] = g_args_seq;
        }
    }
}
static inline void state_bind_ubo(const void *a) {
    const p_bind_buf *b = a;
    if ((unsigned)b->stage < NVN_RESOURCE_STAGES && (unsigned)b->index < 16) {
        S.ubo_set[b->stage] |= (uint16_t)(1u << b->index);
        p_bind_buf *d = &S.ubo[b->stage][b->index];
        if (d->addr != b->addr || d->size != b->size || d->stage != b->stage || d->index != b->index) {
            if (d->size != b->size || (d->addr != 0) != (b->addr != 0)) g_cbsize_gen[b->stage]++;
            *d = *b;
            args_dirty_ubo_reg(b->stage, b->index);
            uint64_t sz = b->size ? b->size : 1ull;
            if (__builtin_expect(g_nubd > 0 && b->addr && (!ubd_sparse_fast_ok() || sz > UINT64_MAX - b->addr || (b->addr + sz > g_ubd_env_lo && b->addr < g_ubd_env_hi)), 0))
                g_args_ubd_ugen[b->stage] = g_args_seq;
        }
    }
}
static inline void state_bind_ssbo(const void *a) {
    const p_bind_buf *b = a;
    if ((unsigned)b->stage < NVN_RESOURCE_STAGES && (unsigned)b->index < 16) {
        p_bind_buf *d = &S.ssbo[b->stage][b->index];
        if (d->addr != b->addr || d->size != b->size || d->stage != b->stage || d->index != b->index) {
            *d = *b;
            args_dirty_ssbo_reg(b->stage, b->index);
        }
    }
}
static inline void state_bind_tex1(const void *a) {
    const p_bind_tex1 *b = a;
    uint64_t h = (uint32_t)b->h;
    if ((unsigned)b->stage < NVN_RESOURCE_STAGES && (unsigned)b->slot < NTEX && S.tex[b->stage][b->slot] != h) {
        S.tex[b->stage][b->slot] = h;
        args_dirty_tex_slot(b->stage, b->slot);
    }
}
static inline void state_bind_program(const void *a) {
    const p_bind_program *bp_ = a;
    // Native NVN2 selects RT from the initialized program's identity,
    // before intersecting the caller mask. Any nonzero mask binds RT;
    // NULL with bit0x100 does not clear its separate binding.
    const prog_t *p = bp_->prog;
    if (__builtin_expect(bp_->stages && p && !p->nstage && p->serial, 0)) {
        __unsafe_unretained NvProg *pr = serial_get(p->serial);
        if (!pr) pr = rtp_restore(p->serial);
        if (pr && pr->raytracing) {
            if (p != S.rprog) { S.rprog = p; args_dirty(NVN_RT_RESOURCE_STAGE); }
            return;
        }
    }
    if (__builtin_expect((bp_->stages & 0x20) && bp_->prog != S.cprog, 0)) { S.cprog = bp_->prog; args_dirty_cprog(); }
    int gbits = gfx_stage_bits(bp_->stages);
    if (__builtin_expect(gbits != 0, 1)) { const prog_t *np = bind_stages(bp_->prog, gbits); if (np != S.prog) { S.prog = np; PSO_DIRTY_PROG(); } }
}
static int state_op(uint32_t op, const void *a) {
    switch (op) {
        case OP_SCISSOR: state_scissor(a); break;
        // The pool bound when the draw runs, as on the GPU (a command buffer that binds none keeps the queue's): handles a shader reads from a uniform buffer are resolved only here,
        // so all handles take this base. Dark Souls Remastered keeps 12 sampler pools with different samplers under the same IDs and its map materials read their handles from uniform
        // memory; resolved in the first pool, the walls' tiling textures took a clamp-to-edge sampler and smeared sideways
        case OP_SET_TEX_POOL: case OP_SET_SAMP_POOL: { int tex = op == OP_SET_TEX_POOL, b = nvn_dpool_base(((const p_set_pool *)a)->pool, tex);
            if (b != (tex ? S.tex_base : S.samp_base)) { if (tex) S.tex_base = b; else S.samp_base = b; args_dirty_all(); }
            break; }
        // The compute stage has a binding of its own: a compute bind used to replace the one bound program, so a draw after a dispatch found the compute program (or none) and was
        // dropped, and a dispatch after a graphics bind found no compute shader. Hyrule Warriors: Age of Calamity interleaves them; its movie's NV12 → RGB draw was dropped and the intro played black
        case OP_BIND_PROGRAM: state_bind_program(a); break;
        case OP_BIND_STATE: state_bind_state(a); break;
        case OP_BIND_VATTR: state_bind_vattr(a); break;
        case OP_BIND_VSTREAM: state_bind_vstream(a); break;
        case OP_BIND_VBUF1: state_bind_vbuf1(a); break;
        case OP_BIND_VBUF: { p_bind_vbuf tmp; const p_bind_vbuf *b = vbuf_rec(op, a, &tmp); memcpy(&S.vbuf[b->first], b->r, sizeof *b->r * b->n);
            for (int k = 0; k < b->n; k++) { int s_ = b->first + k; if ((unsigned)s_ >= 16) continue;
                uint32_t bit = 1u << s_; uint64_t va = b->r[k].address, vsz = b->r[k].size;
                g_vbuf_dirty |= bit;
                if (g_vbuf_ubd_ver == g_ubd_ver) {
                    int clean = !va || !vsz || (ubd_sparse_fast_ok() && vsz <= UINT64_MAX - va && (va + vsz <= g_ubd_env_lo || va >= g_ubd_env_hi));
                    if (clean) g_vbuf_ubd_clean |= (uint16_t)bit; else g_vbuf_ubd_clean &= (uint16_t)~bit;
                }
                if (!(g_vbuf_unaligned_mask & 0x10000u)) {
                    if ((va & 3) && vsz) g_vbuf_unaligned_mask |= bit; else g_vbuf_unaligned_mask &= ~bit;
                }
            }
            break; }
        case OP_BIND_UBO_SMALL: state_bind_ubo_small(a); break;
        case OP_BIND_UBO: state_bind_ubo(a); break;
        case OP_BIND_SSBO: state_bind_ssbo(a); break;
        case OP_BIND_TEX1: state_bind_tex1(a); break;
        case OP_BIND_TEX: { p_bind_handles t1; const p_bind_handles *b = bind_rec(op, a, &t1);
            if (b->n < 0 || b->n > 32) {   // the recorder never writes more than 32 (bind_handles): the record was overwritten after it was recorded
                static int once; if (!once++) { const uint8_t *q = (const uint8_t *)a; char hx[3 * 96 + 1]; for (int k = 0; k < 96; k++) snprintf(hx + 3 * k, 4, "%02x ", q[k - 32]);
                    MLOG("[RED] bind record at %p (pass %llu) holds count %d: overwritten after recording; bytes from -0x20: %s", a, g_stat_pass + 1, b->n, hx); }
                break; }
            bh_fresh(b);
            if (resource_range_fits(b->stage, b->first, b->n, NTEX) && memcmp(&S.tex[b->stage][b->first], b->h, 8 * b->n)) {
                uint64_t seq = ++g_args_seq;
                g_args_gen[b->stage] = seq; g_args_bind_gen[b->stage] = seq; g_args_ngen[b->stage] = seq; g_tex_gen[b->stage] = seq;
                for (int k = 0; k < b->n; k++) {
                    if (S.tex[b->stage][b->first + k] != b->h[k]) { S.tex[b->stage][b->first + k] = b->h[k]; g_tex_sgen[b->stage][b->first + k] = seq; }
                }
            } break; }
        case OP_BIND_SAMP: { const p_bind_handles *b = a; bh_fresh(b);
            if (resource_range_fits(b->stage, b->first, b->n, 128) && memcmp(&S.samp[b->stage][b->first], b->h, 8 * b->n)) {
                uint64_t seq = ++g_args_seq;
                g_args_gen[b->stage] = seq; g_args_bind_gen[b->stage] = seq; g_args_ngen[b->stage] = seq; g_samp_gen[b->stage] = seq;
                for (int k = 0; k < b->n; k++) {
                    if (S.samp[b->stage][b->first + k] != b->h[k]) { S.samp[b->stage][b->first + k] = b->h[k]; g_samp_sgen[b->stage][b->first + k] = seq; }
                }
            } break; }
        case OP_BIND_IMG: { const p_bind_handles *b = a; bh_fresh(b); if (resource_range_fits(b->stage, b->first, b->n, 32)) { if (memcmp(&S.img[b->stage][b->first], b->h, 8 * b->n)) { memcpy(&S.img[b->stage][b->first], b->h, 8 * b->n); args_dirty(b->stage); } } else RED_ONCE(31, "image slots out of range stage %d first %d count %d", b->stage, b->first, b->n); break; }
        case OP_STENCIL: {
            const p_stencil *b = a;
            if (b->which != 2) g_dss_dirty = 1; else g_ed_dirty |= ED_SREF;
            for (int f = 0; f < 2; f++) if (b->face & (1 << f)) { if (b->which == 0) S.st_vmask[f] = b->value_mask; else if (b->which == 1) S.st_wmask[f] = b->mask; else S.st_ref[f] = b->ref; }
            break;
        }
        case OP_POLY_OFFSET: S.po = *(const p_poly_offset *)a; g_ed_dirty |= ED_BIAS; break;
        case OP_VIEWPORTS: { const p_viewports *b = a;
            for (int i = 0; i < b->n; i++) { memcpy(S.vp[b->first + i], b->v[i], 16); S.vp_origin[b->first + i] = b->origin; }
            S.has_vp = 1; g_ed_dirty |= ED_VP | ED_BIAS | ED_CLIP; break; }
        case OP_DEPTH_RANGE: { const p_depth_range *b = a; S.dr[0] = b->n; S.dr[1] = b->f; g_ed_dirty |= ED_VP | ED_BIAS | ED_CLIP; break; }
        case OP_DEPTH_CLAMP: S.depth_clamp = ((const p_depth_clamp *)a)->on; g_ed_dirty |= ED_CLIP; break;
        case OP_DEPTH_BOUNDS: S.dbnd = *(const p_depth_bounds *)a; g_ed_dirty |= ED_DBND; break;   // encoder state set by draw_, not part of the pipeline
        case OP_PATCH_SIZE: S.patch_size = ((const p_patch_size *)a)->n; break;
        case OP_LINE_WIDTH: S.line_width = ((const p_line_width *)a)->w; break;
        case OP_VP_SWIZZLE: { const p_vp_swizzle *b = a; memcpy(S.vp_sw[b->first], b->sw, 4 * (size_t)b->n); g_ed_dirty |= ED_VP; break; }
        case OP_BLEND_COLOR: memcpy(S.blend_color, ((const p_blend_color *)a)->rgba, 16); g_ed_dirty |= ED_BLEND; break;
        case OP_ALPHA_REF: S.alpha_ref = ((const p_alpha_ref *)a)->ref; break;   // data for at_bind, not part of the pipeline
        case OP_PUSH_CONST: { const p_push_const *b = a;
            uint8_t *dst = S.push[b->compute ? 1 : 0] + b->offset;
            if (!memcmp(dst, b->data, b->size)) break;
            memcpy(dst, b->data, b->size);
            uint64_t seq = ++g_args_seq;
            g_push_gen[b->compute ? 1 : 0] = seq;
            for (int st = 0; st < 6; st++) if ((st == 5) == (b->compute != 0)) { g_args_gen[st] = seq; g_args_ngen[st] = seq; }
            break; }
        case OP_COPY_STRIDE: { const p_copy_stride *cs = a; if (cs->image) S.copy_img_stride = cs->stride; else S.copy_stride = cs->stride; break; }
        case OP_TF_BIND: { const p_tf_bind *b = a; if (b->index >= 0 && b->index < 4) S.tf[b->index] = *b; break; }
        case OP_TF_STATE: { const p_tf_state *b = a; S.tf_on = b->what == 0 || b->what == 3; break; }
        case OP_PRIM_RESTART: S.restart = *(const p_prim_restart *)a; break;
        case OP_RAST_DISCARD: S.rast_discard = ((const p_rast_discard *)a)->on; PSO_DIRTY(); g_ed_dirty |= ED_SC | ED_CULL | ED_DBND; break;
        default: return 0;
    }
    return 1;
}

static void rt_sub(const p_set_rt *r, int k, uint64_t *ser, int *lv, int *sl);

// Prediction for parallel precompilation (see the note before pso_get): scan from after the current operation to the end of this submit, replaying only state; at a draw, compute the pipeline key from "the state at that time + that render pass's attachment formats" and dispatch those not yet built to the background.
// Whether a render pass actually attaches depth / stencil is only decided at replay (depth-only / stencil-only / neither attached are omitted), so one key is computed for each possible attach mode -- guessing too many only means wasted background compiles and does not affect the result.
// The shader libraries of the programs bound in the rest of the submission, loaded in parallel before the prediction walks it. The first submission in a new area binds a few
// hundred shaders the run has not loaded yet, and loading them one by one on the submit thread (library, functions, argument encoder, reflection) took about 1 s of the frame that
// entered Zora's Domain on a cold start (Breath of the Wild, M2 Max: 220 libraries). shader_load runs on the warm-up thread as well, so it may run off the submit thread; the results
// enter the cache here, on the submit thread, as shader_get enters them. With hybrid pipelines a vertex shader's pulling entry is loaded with it. Called by the first pipeline miss of
// a submission (pso_predict_rest), so a run whose shaders are all loaded never walks the commands for it
static os_unfair_lock g_pf_lock = OS_UNFAIR_LOCK_INIT;
static uint64_t g_pf_n, g_pf_ns;
static void shader_prefetch_rest(void) {
    if (!g_exec_next || !g_shmap) return;   // no shader map loaded yet: no game shader resolved so far (the graphics tests register their programs themselves)
    if (!g_shcache) g_shcache = [NSMutableDictionary dictionary];
    uint32_t gen = atomic_load(&g_depth_dev_gen);
    NSMutableArray<NSString *> *keys = [NSMutableArray array], *ckeys = [NSMutableArray array];
    NSMutableArray<NSNumber *> *stages = [NSMutableArray array], *depths = [NSMutableArray array];
    NSMutableSet<NSString *> *seen = [NSMutableSet set];
    op_cursor cur = {.p = g_exec_next};
    for (int guard = 0; guard < 200000; guard++) {
        const uint8_t *q; op_hdr hq; const void *aq;
        if (!op_next(&cur, &q, &hq, &aq)) break;
        if (hq.op != OP_BIND_PROGRAM) continue;
        const p_bind_program *bp_ = aq; const prog_t *pg = bp_->prog;
        if (!pg || (pg->serial && serial_get(pg->serial))) continue;   // resolved already
        int zero = program_depth_zero(pg);
        for (unsigned i = 0; i < pg->nstage; i++) {
            uint8_t md[8]; if (!prog_key(pg, i, md)) MDIE("program stage %u has no shader key", i);
            NSString *k = [NSString stringWithFormat:@"%02x%02x%02x%02x%02x%02x%02x%02x", md[0], md[1], md[2], md[3], md[4], md[5], md[6], md[7]];
            NSString *stage = shmap_stage_only(k); int st = stage ? stage_of(stage) : -1;
            if (st < 0) continue;
            NSString *lk = [k stringByAppendingString:@"_b"], *ck = shcache_key(lk, st, zero);
            if (g_shcache[ck] || [seen containsObject:ck]) continue;
            [seen addObject:ck]; [keys addObject:lk]; [ckeys addObject:ck]; [stages addObject:@(st)]; [depths addObject:@(zero)];
        }
    }
    NSUInteger n = keys.count; if (n < 2) return;   // one alone loads as fast where its draw needs it
    uint64_t t0 = bp_now(); int hy = hybrid_on();
    NSMutableArray *res = [NSMutableArray arrayWithCapacity:n]; for (NSUInteger i = 0; i < n; i++) [res addObject:NSNull.null];
    dispatch_apply(n, DISPATCH_APPLY_AUTO, ^(size_t i) { @autoreleasepool {
        NvShader *o = shader_load_z(keys[i], stages[i].intValue, 0, depths[i].intValue, gen);
        if (o && hy && o->stage == 0 && o->has_pull && !o->layer_out) pull_load(o);
        os_unfair_lock_lock(&g_pf_lock); if (o) res[i] = o; os_unfair_lock_unlock(&g_pf_lock);
    } });
    unsigned got = 0;
    for (NSUInteger i = 0; i < n; i++) { NvShader *o = res[i]; if ((id)o == NSNull.null) continue;
        g_shcache[ckeys[i]] = o; got++; progpf_first(ckeys[i]); }
    uint64_t dt = bp_now() - t0; g_bp_lib_n += got; g_bp_lib_ns += dt; g_pf_n += got; g_pf_ns += dt;
    static int logged; if (logged++ < 8) MLOG("shader prefetch: %u of %lu shader libraries the rest of the submission binds loaded in parallel in %.1f ms", got, (unsigned long)n, dt / 1e6);
}
// The pipeline of k needs no compile and no archive: its base is made, so its draw takes it for a specialization (pso_build_ex(..., 0), before any stand-in). The prediction asks
// this before it prepares a stand-in or hands a build over. Its candidates include each draw's key without the depth and stencil attachment, for a pass that attaches them on
// demand; a base does not depend on those formats, so such a key shares the base of the key the draws use, is rarely drawn, and so never enters g_pso. The prediction made a
// pulling stand-in for every one of them, each an archive lookup on the submit thread, in every run again: Ocarina of Time's castle town, 160 stand-ins / 104 ms in one frame.
// g_pp_easy: the keys this held for (submit thread; a base stays made for the process), which later predictions leave out of their candidates
static nvn_hmap g_pp_easy = {.klen = sizeof(pso_key)};
// *dp: the key's descriptor (nil without Metal 4 bases); *bkp (when given): its base's key, *bkp_ok set when there is one (not a whole pipeline, legal attachments)
static int pso_base_made_d(const pso_key *k, NvShader *vs, NvShader *fs, MTLRenderPipelineDescriptor **dp, pbase_key *bkp, int *bkp_ok) {
    if (dp) *dp = nil; if (bkp_ok) *bkp_ok = 0;
    pso4_init(); if (!g_comp4) return 0;
    MTLRenderPipelineDescriptor *d = pso_desc(k, vs, fs, nil, 0); if (dp) *dp = d;
    if ([d.label isEqualToString:PSO_FACE] || ([d.label isEqualToString:PSO_WHOLE] && pso_desc_has_src1_mrt(d)) || !pso_desc_formats_valid(d, NULL, NULL)) return 0;
    pbase_key bk; pbase_key_of_sb(d, pso_off(k, fs, 0), sb_pair_of(k, vs, fs), &bk); if (bkp) { *bkp = bk; *bkp_ok = 1; }
    os_unfair_lock_lock(&g_pbase_lock);
    int made = pso_gen_peek(&g_pbase, &g_pbase_warm, &bk) != NULL || nvn_hm_get(&g_pbase_trimmed, &bk) != NULL;
    os_unfair_lock_unlock(&g_pbase_lock);
    return made;
}
static int pso_base_made(const pso_key *k, NvShader *vs, NvShader *fs) { return pso_base_made_d(k, vs, fs, NULL, NULL, NULL); }
// The bases of predicted keys, looked up in the background. With hybrid pipelines the prediction used to make the pulling stand-in of every proposed key whose base was not
// made yet, on the submit thread: an archive lookup of the pulling base and a specialization each, outside the budget of two builds, to learn whether its draw would wait.
// On an iPhone 17 in Ocarina of Time's Hyrule Field and Castle Town a first visit spent 0.8-7.4 ms a prediction there, up to 3.5 s of the submit thread per 300 frames,
// at 12-22 fps. A lookup's result is the base, and a base found (g_pbase) or known missing (g_pbase_miss) holds for the process whichever thread looked it up: so the
// prediction now hands each proposed key's lookup to a background worker (pso_bg_look): the base of the key's own pipeline (pso_build_ex(..., 0), which its draw tries first),
// else its pulling base; when neither is there the draw will wait, so the worker admits the key's build within the prediction's budget (pso_pend_kick_d), and the pulling base is
// built for the pair's next miss (hy_base_kick), as hybrid_get does. The draw then finds its base made and only specializes it (tens of microseconds), or takes its stand-in
// from the pulling base made. A draw that comes while its lookup is still queued looks it up itself, and the worker then finds it made; one that comes while the worker holds
// the base's lookup waits for its archive result (PbaseBuild.looked), before any compile, and takes the base it found.
// g_pp_looked: the bases handed over (submit thread), by the key of the key's own base: a base serves every key that shares it (a key and its variant without depth and stencil)
// and is looked up once; workers: one serial queue per performance core (at most 4), at user-initiated QoS, for draws that may come in the same frame
static nvn_hmap g_pp_looked = {.klen = sizeof(pbase_key)};
static dispatch_queue_t bgl_queue(void) {
    static dispatch_queue_t q[4]; static int n; static _Atomic unsigned rr; static dispatch_once_t once;
    dispatch_once(&once, ^{ int pc = 0; size_t sz = sizeof pc; if (sysctlbyname("hw.perflevel0.physicalcpu", &pc, &sz, NULL, 0) || pc < 2) pc = 2;
        n = pc > 4 ? 4 : pc;
        for (int i = 0; i < n; i++) q[i] = dispatch_queue_create("dm.nvn.pso-look", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INITIATED, 0)); });
    return q[atomic_fetch_add(&rr, 1) % (unsigned)n];
}
static void pso_bg_look(const pso_key *k, MTLRenderPipelineDescriptor *full, MTLRenderPipelineDescriptor *pull, uint64_t off, uint64_t pull_off, sb_pair sb, int spec, PsoPredictBudget *budget) {   // the submit thread; spec: pso_pend_kick_d's
    pso_key kc = *k; g_bgl_n++;
    dispatch_async(bgl_queue(), ^{ @autoreleasepool {
        uint64_t t0 = bp_now(); NSError *e = nil;
        id<MTLRenderPipelineState> ps = pso_build_ex_sb(full, off, sb, &e, 0, NULL);
        if (!ps && pull) { ps = pso_build_ex_sb(pull, pull_off, sb, &e, 0, NULL); if (!ps) hy_base_kick_sb(pull, pull_off, sb); }
        if (ps) g_bgl_found++;
        else if (pso_pend_kick_d(&kc, full, spec, budget)) g_pp_admit++;   // a draw met at once is admitted whatever runs, a guess within the budget
        g_bgl_ns += bp_now() - t0; g_bgl_done++;
    } });
}
static uint8_t bias_clamp_mode_for(NvProg *pr, int has_color, int has_depth, int count_stats);
static void pso_predict_rest_(void);
static void pso_predict_rest(void) { uint64_t t0 = bp_now(); shader_prefetch_rest(); pso_predict_rest_(); g_pt_pred_n++; g_pt_pred_ns += bp_now() - t0; }
// state_op also sets the scissor, which lives in R, not S: it is restored with S. Without that the replay went on with the last scissor of the rest of the submission until its next
// OP_SCISSOR. OCTOPATH TRAVELER II (Unreal Engine 4.27) with pipelines built on demand: from Castti's opening flashback and the battlefield of Hikari's opening on, the picture was bright
// green and white, in every run with the prediction and in none without it (DM_NVN_PREDICT=0); a short prewarm list hid it, as fewer pipelines missed
static void pso_predict_rest_(void) {
    if (!g_exec_next) return;
    static typeof(S) Ssave; memcpy(&Ssave, &S, sizeof S);
    // Prediction replays OP_SCISSOR into R as well as the pipeline state in S.
    typeof(R.sc) sc0 = R.sc; int has_sc0 = R.has_sc;
    int pso_dirty = g_pso_dirty, dss_dirty = g_dss_dirty;
    uint8_t bc0 = g_pso_bc, icb0 = g_pso_icb;
    g_pso_bc = 0; g_pso_icb = 0;   // op_next stops at OP_MULTI_DRAW; predicted draws are ordinary OP_DRAW / OP_DRAW_IDX
    uint32_t cf[8], cf_all[8]; memcpy(cf, g_pass.cfmt, sizeof cf); memcpy(cf_all, g_pass.cfmt, sizeof cf_all);
    p_set_rt pred_rt = R.rt; int pred_has_dup = R.has_rt && rt_dup_has(&R.rt); uint8_t pred_omit = g_pass.dup_omit;
    if (pred_has_dup) {
        for (int i = 0; i < pred_rt.n && i < 8; i++) {
            const tex_t *color = pred_rt.color[i];
            if (!color || nvn_fmt_bc(color->d.format)) continue;
            id<MTLTexture> t = tex_made(color);
            if (t) { uint32_t cpf = (uint32_t)rt_view_fmt_predict(color, t, &pred_rt.cview[i], pred_rt.has_cview[i]); if (cpf) cf_all[i] = cpf; }
        }
    }
    uint32_t df = g_pass.dfmt, sf = g_pass.sfmt, samples = g_pass.samples, dfull = df, sfull = sf; int kicked0 = (int)g_pp_kicked, draws = 0;
    int targets_known = 1;
    op_cursor cur = {.p = g_exec_next};
    // Collect likely attachment keys before alternatives, then admit only a small batch. Global dispatch and Metal do not promise compile order.
    enum { QN = 160 }; static struct { pso_key k; void *vs, *fs; } qa[QN], qb[QN]; int na = 0, nb = 0;
    for (int guard = 0; guard < 200000 && na < QN; guard++) {
        const uint8_t *q; op_hdr hq; const void *aq;
        if (!op_next(&cur, &q, &hq, &aq)) break;
        if (hq.op == OP_SET_RT) {
            const p_set_rt *r = aq; memset(cf, 0, sizeof cf); memset(cf_all, 0, sizeof cf_all); dfull = sfull = 0; samples = 1; targets_known = 1;
            pred_rt = *r; pred_has_dup = rt_dup_has(r); pred_omit = rt_dup_omit(r, 0);
            // Only inspect textures already made. Resolving a future attachment can upload it and wait for the GPU, ending the encoder of the draw asking for a pipeline.
            for (int i = 0; i < r->n && i < 8; i++) {
                const tex_t *color = r->color[i];
                if (!color || nvn_fmt_bc(color->d.format)) continue;   // BC targets are never attached directly (see attach)
                id<MTLTexture> t = tex_made(color);
                if (!t) { targets_known = 0; break; }
                uint32_t cpf = (uint32_t)rt_view_fmt_predict(color, t, &r->cview[i], r->has_cview[i]);
                if (cpf) { cf_all[i] = cpf; if (!(pred_omit >> i & 1)) cf[i] = cpf; samples = (uint32_t)t.sampleCount; }
            }
            id<MTLTexture> dt = r->depth ? tex_made(r->depth) : nil;
            if (r->depth && !dt) targets_known = 0;
            if (dt) { MTLPixelFormat f = dt.pixelFormat; samples = (uint32_t)dt.sampleCount;
                dfull = f != MTLPixelFormatStencil8 ? (uint32_t)f : 0; sfull = (f == MTLPixelFormatStencil8 || f == MTLPixelFormatDepth32Float_Stencil8) ? (uint32_t)f : 0; }
            df = dfull; sf = sfull; continue;
        }
        if (hq.op == OP_DRAW || hq.op == OP_DRAW_IDX) {
            if (!targets_known || S.rast_discard) continue;   // unresolved attachments and non-rasterizing pipelines are handled at draw time
            draws++;
            __unsafe_unretained NvProg *pr = S.prog ? prog_get(S.prog) : nil; if (!pr || !pr->sh[0]) continue;
            __unsafe_unretained NvShader *vs = pr->sh[0], *fs = pr->sh[1];
            const uint32_t *cf_use = cf;
            uint32_t cf_dup[8];
            if (pred_has_dup) {
                pred_omit = rt_dup_next_omit(&pred_rt, pred_omit, rt_draw_write_slots(&pred_rt, fs));
                for (int i = 0; i < 8; i++) cf_dup[i] = (pred_omit >> i & 1) ? 0 : cf_all[i];
                cf_use = cf_dup;
            }
            int pred_has_color = 0; for (int i = 0; i < 8; i++) if (cf_use[i]) { pred_has_color = 1; break; }
            const uint32_t dv[4] = {dfull, 0, 0, dfull}, sv[4] = {sfull, 0, sfull, 0};
            for (int v = 0; v < 4; v++) {
                if (v && dv[v] == dv[0] && sv[v] == sv[0]) continue;
                if (v == 2 && !sfull) continue; if (v == 3 && (!dfull || !sfull)) continue;
                g_pso_bc = bias_clamp_mode_for(pr, pred_has_color, dv[v] != 0, 0);
                g_pso_pred = 1;
                pso_key k; pso_key_fill(&k, vs, fs, cf_use, dv[v], sv[v], samples, 0);
                g_pso_pred = 0;
                g_pso_bc = 0;
                NvShader *kfs = k.bias_clamp ? nil : fs;
                if ((!g_comp4 || (kfs && kfs->rf.reads_prim_id)) && pso_key_keeps_src1_mrt(&k, kfs)) pso_key_drop_mrt_for_dual(&k);   // matches live draws' color-0-only pass split on MTLDevice / PSO_WHOLE
                // A key with a stand-in already drew with it and asked for its own build then (pso_pend_demand): it is no candidate. Without this a prediction proposed
                // each such key again until its build landed, a pso_base_made descriptor on the submit thread each (issue #2438)
                if (pso_gen_peek(&g_pso, &g_pso_warm, &k) || hm_get_id(&g_pp_easy, &k) || pso_gen_peek(&g_pso_hy, &g_pso_hy_warm, &k)) continue;
                int dup = 0; for (int i = 0; i < (v ? nb : na) && !dup; i++) dup = !memcmp(&(v ? qb : qa)[i].k, &k, sizeof k);
                if (dup) continue;
                if (!v && na < QN) { qa[na].k = k; qa[na].vs = (__bridge void *)vs; qa[na].fs = (__bridge void *)kfs; na++; }
                else if (v && nb < QN) { qb[nb].k = k; qb[nb].vs = (__bridge void *)vs; qb[nb].fs = (__bridge void *)kfs; nb++; }
            }
            continue;
        }
        if (hq.op == OP_CLEAR_COLOR || hq.op == OP_CLEAR_DS) continue;
        state_op(hq.op, aq);
    }
    (void)df; (void)sf;
    // Demand first: this runs after the draw's own pipeline is built. A predicted key whose base is made needs no compile (pso_base_made) and takes nothing here. With hybrid
    // pipelines a predicted draw whose pulling stand-in is ready will not wait, and builds its own pipeline on demand (pso_pend_demand). The rest are draws that would wait (a pair
    // whose pulling base is not made yet): each draw met with its attachments as they are (qa) is admitted, then at most PSO_PREDICT_BUDGET guesses with other depth / stencil
    // attachments (qb). With hybrid pipelines a key whose base is not made has its lookup handed to the background (pso_bg_look), which admits its build when its draw would wait,
    // as the same rule says (a draw met at once, a guess within the budget); the submit thread makes no stand-in and asks no archive for it
    int admitted = 0, qb_looked = 0, hy = hybrid_on();
    PsoPredictBudget *budget = [PsoPredictBudget new];
    for (int i = 0; i < na + nb && (i < na || admitted + qb_looked < PSO_PREDICT_BUDGET); i++) {
        const pso_key *qk = i < na ? &qa[i].k : &qb[i - na].k; NvShader *qv = (__bridge NvShader *)(i < na ? qa[i].vs : qb[i - na].vs), *qf = (__bridge NvShader *)(i < na ? qa[i].fs : qb[i - na].fs);
        if (pso_gen_peek(&g_pso, &g_pso_warm, qk)) continue;
        MTLRenderPipelineDescriptor *d = nil; pbase_key bk; int bk_ok = 0;
        if (pso_base_made_d(qk, qv, qf, &d, &bk, &bk_ok)) { hm_put_id(&g_pp_easy, qk, NSNull.null); continue; }
        if (hy && d && bk_ok) {
            if (hm_get_id(&g_pp_looked, &bk)) continue;   // its base is being looked up, or was: found it is made by now, missing its build was admitted or its draw waits
            hm_put_id(&g_pp_looked, &bk, NSNull.null);
            if (i >= na) qb_looked++;
            pso_bg_look(qk, d, qv->has_pull ? pso_desc_pull(qk, qv, qf) : nil, pso_off(qk, qf, 0), (qk->border ? 0u : FN_OFF_BORDER) | (qk->sparse ? 0u : FN_OFF_SPARSE) | (qk->sb_checked ? 0u : FN_OFF_SB) | (qk->gmem_wide ? FN_OFF_GMEM_WIDE : 0u), sb_pair_of(qk, qv, qf), i < na ? 2 : 1, budget);
            continue;
        }
        if (hy && hybrid_get(qk, qv, qf) != nil) continue;   // a whole pipeline (no base to look up): its stand-in, as before
        if (i < na) g_pp_admit += (uint64_t)pso_pend_kick_next(qk, qv, qf);
        else admitted += pso_pend_kick(qk, qv, qf, budget);
    }
    g_pp_admit += (uint64_t)admitted;
    memcpy(&S, &Ssave, sizeof S); R.sc = sc0; R.has_sc = has_sc0; g_pso_dirty = pso_dirty; g_dss_dirty = dss_dirty; g_pso_bc = bc0; g_pso_icb = icb0; state_restore_caches(); prog_resolve();
    static int logged; if (g_pp_kicked > (uint64_t)kicked0 && logged++ < 20) MLOG("parallel precompile: %d draws left in this submission, %d pipelines handed to the background", draws, (int)g_pp_kicked - kicked0);
}



// SetRenderTargets naming the targets of the open pass goes on in that pass. On a tile-based GPU a new pass loads and stores its whole attachments however little it draws; on the Switch the call costs nothing.
// Splatoon Raiders sets its 6400x6400 ink map again before each of about 150 occlusion queries a frame (one draw each, sampling the map, writing nothing): 150 passes of about 1 ms, 42 GB of attachment loads a frame,
// about 6 fps in the first level. What a pass end gave the draws around it is covered this way: sampling a colour attachment by fb_prepare; a game barrier by barrier_game; sampling the depth attachment (or what the host cannot see, bindless) ends the pass there, since
// its memory holds nothing of this pass until then; and a draw writing depth or stencil after a draw of the pass read that attachment ends it too (fb_prepare), since the GPU stores the pass tile by tile, so the earlier reads would see the later writes in the tiles already done.
// Its water reads the scene's depth and the next draw writes the water's own: without that rule, grey blocks of tiles all over the sea. A pass with no colour attachment ends as before. DM_NVN_RT_CONTINUE=0 ends every pass as before
static int rtc_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_RT_CONTINUE"); v = !(e && !strcmp(e, "0")); if (!v) MLOG("DM_NVN_RT_CONTINUE=0: setting the same render targets again ends the pass"); } return v; }
// Two views select the same subresources and format: only the fields their flags set count (the rest, and _rsv, may hold anything the game left in its stack slot)
static int view_same(const view_t *x, const view_t *y) {
    if (x->set_levels != y->set_levels || x->set_layers != y->set_layers || x->set_format != y->set_format || x->set_target != y->set_target || x->set_swizzle != y->set_swizzle || x->set_dsmode != y->set_dsmode) return 0;
    if (x->set_levels && (x->base_level != y->base_level || x->nlevels != y->nlevels)) return 0;
    if (x->set_layers && (x->min_layer != y->min_layer || x->nlayers != y->nlayers)) return 0;
    if (x->set_format && x->format != y->format) return 0;
    if (x->set_target && x->target != y->target) return 0;
    if (x->set_swizzle && memcmp(x->swz, y->swz, 4)) return 0;
    if (x->set_dsmode && x->dsmode != y->dsmode) return 0;
    return 1;
}
static const char *g_rt_diff;   // why the last rt_same said no (the pass dump's M line)
static int rt_same(const p_set_rt *a, const p_set_rt *b);
static int rt_ncolor(const p_set_rt *a) { int n = a->n; while (n > 0 && !a->color[n - 1]) n--; return n; }
// b is a leading part of a: b's colour slots are a's first ones (texture and view), the rest of a's are not in b, the depth / stencil target is the same,
// and the extra trailing targets did not shrink the open pass's bounds or alter its sample count.
// Xenoblade Chronicles: Definitive Edition binds its 8-target G-buffer for each character's skinning draw, then the first 5 of them with the same depth for the character's draws
static int rtsub_on(void) { static int m = -1; if (m < 0) { m = sw_mode("DM_NVN_RT_SUBSET", 1); if (!m) MLOG("DM_NVN_RT_SUBSET=0: a leading part of the open pass's targets begins a pass of its own"); } return sw_on(m); }
static int rt_sub_depth_on(void) { static int m = -1; if (m < 0) { m = sw_mode("DM_NVN_RT_SUB_DEPTH", 1); if (!m) MLOG("DM_NVN_RT_SUB_DEPTH=0: depth-drop and depth-preattach pass continuations are off"); } return sw_on(m); }
static int rt_leads(const p_set_rt *a, const p_set_rt *b) {   // the targets alone: all a scan can compare before the pass is open (g_pass still describes the one before it)
    int na = rt_ncolor(a), nb = rt_ncolor(b);
    int depth_drop = rt_sub_depth_on() && a->depth != NULL && b->depth == NULL;
    if (nb < 1 || nb > na) return 0;
    if (nb < na && !rtsub_on()) return 0;
    if (nb == na && !depth_drop) return 0;
    p_set_rt x = *a; x.n = nb; for (int k = nb; k < 8; k++) { x.color[k] = NULL; x.has_cview[k] = 0; }
    if (depth_drop) { x.depth = NULL; x.has_dview = 0; }
    return rt_same(&x, b);
}
static int rt_prefix(const p_set_rt *a, const p_set_rt *b) {
    if (!rt_leads(a, b)) return 0;
    NSUInteger bw = 0, bh = 0; uint32_t bsamp = 0;
    for (int k = 0, nb = rt_ncolor(b); k < nb; k++) {
        const tex_t *t = b->color[k]; if (!t || rt_dup_slot(b, k) || nvn_fmt_bc(t->d.format)) continue;
        uint32_t lv = b->has_cview[k] && b->cview[k].set_levels ? b->cview[k].base_level : 0, w = 0, h = 0;
        tex_lsize(t, lv, &w, &h, NULL); bw = bw ? MIN(bw, w) : w; bh = bh ? MIN(bh, h) : h; bsamp = t->d.samples > 1 ? gpu_samples((uint32_t)t->d.samples) : 1;
    }
    if (b->depth) {
        const tex_t *t = b->depth; uint32_t lv = b->has_dview && b->dview.set_levels ? b->dview.base_level : 0, w = 0, h = 0;
        tex_lsize(t, lv, &w, &h, NULL); bw = bw ? MIN(bw, w) : w; bh = bh ? MIN(bh, h) : h; bsamp = t->d.samples > 1 ? gpu_samples((uint32_t)t->d.samples) : 1;
    }
    return bw && g_pass.tw == bw && g_pass.th == bh && g_pass.samples == bsamp;
}
static int rt_same(const p_set_rt *a, const p_set_rt *b) {   // Same set of targets: compare by texture serial and view (not by object pointer: the game may copy texture objects by value)
    int na = a->n, nb = b->n;   // trailing empty colour slots do not change the set
    while (na > 0 && !a->color[na - 1]) na--;
    while (nb > 0 && !b->color[nb - 1]) nb--;
    if (na != nb) { g_rt_diff = "n"; return 0; }
    if (!a->depth != !b->depth || (a->depth && a->depth->serial != b->depth->serial)) { g_rt_diff = "depth"; return 0; }
    if (a->depth) { view_t z = {0}; if (!view_same(a->has_dview ? &a->dview : &z, b->has_dview ? &b->dview : &z)) { g_rt_diff = "dview"; return 0; } }
    for (int k = 0; k < na && k < 8; k++) {
        if (!a->color[k] != !b->color[k] || (a->color[k] && a->color[k]->serial != b->color[k]->serial)) { g_rt_diff = "color"; return 0; }
        if (a->color[k]) { view_t z = {0}; if (!view_same(a->has_cview[k] ? &a->cview[k] : &z, b->has_cview[k] ? &b->cview[k] : &z)) { g_rt_diff = "cview"; return 0; } }
    }
    g_rt_diff = NULL; return 1;
}
// A colour view's format that is the texture's own changes nothing: the view as if it set none (games name it anyway)
static inline view_t view_own_fmt(view_t v, const tex_t *t) { if (v.set_format && t && v.format == t->d.format) { v.set_format = 0; v.format = 0; } return v; }
// Slice-merged passes (see g_sm_plan). sm_rt_slice: b names the same colour targets as a (1..8 leading colour attachments, no depth / stencil, distinct textures, same view)
// except the view's first layer, which goes to *slice. Several colour targets and 3D texture depth planes require DM_NVN_SLICE_MRT (on by default; 0 off, ab alternates with DM_AB)
static int sm_on(void) { static int m = -1; if (m < 0) { const char *e = getenv("DM_NVN_SLICE_MERGE"); m = !(e && !strcmp(e, "0")); if (!m) MLOG("DM_NVN_SLICE_MERGE=0: passes into other layers of one texture level stay apart"); } return m; }
static int sm_nc(const p_set_rt *a) { int n = 0; while (n < a->n && n < 8 && a->color[n]) n++; for (int k = n; k < a->n && k < 8; k++) if (a->color[k]) return -1; return n; }
static int sm_mrt_on(void) { static int m = -1; if (m < 0) { m = sw_mode("DM_NVN_SLICE_MRT", 1); if (!m) MLOG("DM_NVN_SLICE_MRT=0: only passes into one colour target of an array or cube texture are slice-merged"); } return sw_on(m); }
static int tex_storage_overlap(const tex_t *a, const tex_t *b);
static int sm_rt_slice(const p_set_rt *a, const p_set_rt *b, int *slice) {
    if (a->depth || b->depth) return 0;
    int n = sm_nc(a); if (n < 1 || sm_nc(b) != n || (n > 1 && !sm_mrt_on())) return 0;
    for (int k = 0; k < n; k++) {
        for (int j = 0; j < k; j++) if (tex_storage_overlap(a->color[j], a->color[k])) return 0;   // distinct, non-aliasing targets
        if (a->color[k]->serial != b->color[k]->serial || !a->has_cview[k] || !b->has_cview[k] || b->cview[k].min_layer != b->cview[0].min_layer || a->cview[k].min_layer != a->cview[0].min_layer) return 0;
        view_t x = view_own_fmt(a->cview[k], a->color[k]), y = view_own_fmt(b->cview[k], b->color[k]);
        int t3 = a->color[k]->d.target == NVN_TEXTURE_TARGET_3D;   // a 3D texture's view names its own target: its layers are depth planes
        if (!x.set_layers || !y.set_layers || x.set_format || y.set_format
            || (x.set_target && x.target != NVN_TEXTURE_TARGET_2D && !(t3 && x.target == NVN_TEXTURE_TARGET_3D))
            || (y.set_target && y.target != NVN_TEXTURE_TARGET_2D && !(t3 && y.target == NVN_TEXTURE_TARGET_3D))) return 0;
        x.min_layer = y.min_layer = 0; if (!view_same(&x, &y)) return 0;
    }
    *slice = b->cview[0].min_layer; return 1;
}
// A layer change can keep the same ordering as two draws inside a pass. OP_BARRIER still records
// primitive order and invalidates feedback snapshots. Shader writes and attachment reads still
// split at replay (order_draw, draw_samples_rt), and the next pass retains g_game_barrier.
static int sm_barrier_ok(uint32_t bits) {
    if (!bits) return 1;
    if (!barrier_game() || (bits & ~(NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT))) return 0;
    return !(bits & NVN_BARRIER_ORDER_PRIMITIVES_BIT) || barrier_prim_on();
}
// From the op after the draw that opens a pass: look ahead through state, draws and potentially
// deferred uploads. A copy that sub_copy_defer_ub cannot defer ends the pass at its original op.
// Returns the number of switches; lo..hi and the mask of layers drawn into
static int sm_scan(const uint8_t *p, const p_set_rt *rt, int cur, int *lo, int *hi, uint64_t *mask) {
    int n = 0; *lo = *hi = cur; *mask = cur < 64 ? 1ull << cur : 0;
    for (int guard = 0; guard < 4096 && p; guard++) {
        op_hdr h; memcpy(&h, p, sizeof h); const void *a = p + 8;
        switch (h.op) {
            case OP_JUMP: { const uint8_t *t; memcpy(&t, a, 8); p = t; continue; }
            case OP_SET_RT: { int sl; if (!sm_rt_slice(rt, a, &sl) || sl >= 64) return n;
                if (sl != cur) { n++; cur = sl; if (sl < *lo) *lo = sl; if (sl > *hi) *hi = sl; *mask |= 1ull << sl; } break; }
            case OP_BARRIER: { uint32_t bits; memcpy(&bits, a, 4); if (!sm_barrier_ok(bits)) return n; break; }
            case OP_RAST_DISCARD: if (((const p_rast_discard *)a)->on) return n; break;
            case OP_COPY_B2B: {
                uint64_t bytes; memcpy(&bytes, (const uint8_t *)a + 16, 8);
                if (!ubd_on() || bytes > UBQ_MAX) return n;
                break; }
            case OP_UPDATE_UB: if (!ubd_on()) return n; break;
            case OP_DRAW: case OP_DRAW_IDX: case OP_VIEWPORTS: case OP_SCISSOR: case OP_DEPTH_RANGE: case OP_BIND_PROGRAM: case OP_BIND_STATE: case OP_BIND_VATTR: case OP_BIND_VSTREAM:
            case OP_BIND_VBUF: case OP_BIND_VBUF1: case OP_BIND_UBO: case OP_BIND_UBO_SMALL: case OP_BIND_SSBO: case OP_BIND_TEX: case OP_BIND_TEX1: case OP_BIND_SAMP: case OP_BIND_IMG: case OP_STENCIL: case OP_POLY_OFFSET:
            case OP_BLEND_COLOR: case OP_ALPHA_REF: case OP_PUSH_CONST: case OP_DEPTH_CLAMP: case OP_DEPTH_BOUNDS: case OP_PATCH_SIZE: case OP_LINE_WIDTH: case OP_VP_SWIZZLE: case OP_PRIM_RESTART: case OP_SET_TEX_POOL: case OP_SET_SAMP_POOL: case OP_COPY_STRIDE: break;
            default: return n;
        }
        p += h.size;
    }
    return n;
}
// The draw about to open a pass: plan it as slice-merged when its targets are one layer of array, cube or 3D texture levels and the next targets switch to other layers of those levels
// (every layer between the lowest and the highest drawn into), and the draw's amplified pipeline is built (else it is queued, and this pass stays as it is)
static int draw_samples_rt(NvProg *pr); static int fb_mode(void); static int fb_depth_on(void);
// ---- Level-grouped runs (DM_NVN_LEVEL_GROUP, on by default; 0 off, ab alternates with DM_AB) ----
// A run of one-draw passes into the levels and layers of one cube or array texture, face by face (level 0..n of layer a, then of layer b), with nothing between them but state and
// direct draws of one pure-raster VS+FS program (no shader writes, no bindless/dynamic/pool/storage bindings, no draw sampling the texture or any storage alias of it, no transform
// feedback or rasterizer discard), is replayed grouped by level: every pass of one level, then the next level, ending with the last original segment's level so post-run state matches.
// Every segment must write the exact same state slots/kinds/ranges (rg_op_sig), so reordering segments cannot leak state across slots or leave different state at the end of the run.
// Each level's passes then become one layered pass (slice merge, sm_scan).
static int g_rg_mode = -1;   // DM_NVN_LEVEL_GROUP's mode (-1: not read yet); file-scope so a test can toggle it
static int rg_on(void) { if (g_rg_mode < 0) { g_rg_mode = sw_mode("DM_NVN_LEVEL_GROUP", 1); if (!g_rg_mode) MLOG("DM_NVN_LEVEL_GROUP=0: one-draw passes into the levels of a cube texture keep their order"); } return sw_on(g_rg_mode); }
// b names the same single non-3D colour target as a, the same texture and view except its first level and layer (*lv, *sl)
static int rg_rt(const p_set_rt *a, const p_set_rt *b, int *lv, int *sl) {
    if (a->depth || b->depth || a->n < 1 || b->n < 1 || !a->color[0] || !b->color[0] || a->color[0]->serial != b->color[0]->serial
        || a->color[0]->d.target == NVN_TEXTURE_TARGET_3D || !a->has_cview[0] || !b->has_cview[0]) return 0;
    for (int k = 1; k < 8; k++) if ((k < a->n && a->color[k]) || (k < b->n && b->color[k])) return 0;
    view_t x = view_own_fmt(a->cview[0], a->color[0]), y = view_own_fmt(b->cview[0], b->color[0]);
    if (!x.set_layers || !y.set_layers || x.set_format || y.set_format || (x.set_target && x.target != NVN_TEXTURE_TARGET_2D) || (y.set_target && y.target != NVN_TEXTURE_TARGET_2D)) return 0;
    int lb = y.set_levels ? y.base_level : 0;   // a render target view without levels draws into level 0: the same as naming level 0 alone
    if (!x.set_levels) { x.set_levels = 1; x.nlevels = 1; } if (!y.set_levels) { y.set_levels = 1; y.nlevels = 1; }
    x.min_layer = y.min_layer = 0; x.base_level = y.base_level = 0; if (!view_same(&x, &y)) return 0;
    *lv = lb; *sl = b->cview[0].min_layer; return 1;
}
static int rg_prog_ok(NvProg *pr) {
    if (!pr || !pr->sh[0] || pr->sh[0]->layer_out || pr->sh[2] || pr->sh[3] || pr->sh[4] || prog_swrites(pr)) return 0;
    for (int st = 0; st < 2; st++) { __unsafe_unretained NvShader *sh = pr->sh[st]; if (!sh) continue;
        if (sh->rf.bindless || sh->rf.dyn || sh->rf.pool) return 0;
        for (int i = 0; i < sh->rf.nb; i++) { const nvn_rbind *b = &sh->rf.b[i];
            if (b->rw) return 0;
            if (b->kind == NVN_RB_TEXD || b->kind == NVN_RB_TEXA || b->kind == NVN_RB_TEXH || b->kind == NVN_RB_TEXP
                || b->kind == NVN_RB_TEXU || b->kind == NVN_RB_IMGU || b->kind == NVN_RB_IMGQ || b->kind == NVN_RB_IMGP || b->kind == NVN_RB_TBUFU
                || b->kind == NVN_RB_GMEM || b->kind == NVN_RB_SBUFP || b->kind == NVN_RB_SBUFU || b->kind == NVN_RB_SBUFQ) return 0;
        }
    }
    return 1;
}
// Exact state-target signature of an op inside a regrouped segment: two ops match iff they overwrite the exact same state slots/kinds/ranges.
static uint64_t rg_op_sig(uint32_t op, const void *a) {
    switch (op) {
        case OP_VIEWPORTS: { const p_viewports *b = a; return ((uint64_t)op << 32) | ((uint64_t)(uint16_t)b->first << 16) | (uint16_t)b->n; }
        case OP_VP_SWIZZLE: { const p_vp_swizzle *b = a; return ((uint64_t)op << 32) | ((uint64_t)(uint16_t)b->first << 16) | (uint16_t)b->n; }
        case OP_BIND_STATE: { const p_bind_state *b = a; uint32_t sub = 0; if (b->kind == 0) { blend_st bs; memcpy(&bs, b->bytes, sizeof bs); sub = (uint32_t)bs.target; }
            return ((uint64_t)op << 32) | ((uint64_t)(uint16_t)b->kind << 16) | (uint16_t)sub; }
        case OP_STENCIL: { const p_stencil *b = a; return ((uint64_t)op << 32) | ((uint64_t)(uint16_t)b->which << 16) | (uint16_t)b->face; }
        case OP_BIND_VBUF: case OP_BIND_VBUF1: { p_bind_vbuf tmp; const p_bind_vbuf *b = vbuf_rec(op, a, &tmp);
            return ((uint64_t)OP_BIND_VBUF << 32) | ((uint64_t)(uint16_t)b->first << 16) | (uint16_t)b->n; }
        case OP_BIND_UBO: case OP_BIND_UBO_SMALL: { p_bind_buf tmp; const p_bind_buf *b = bind_buf_rec(op, a, &tmp);
            return ((uint64_t)OP_BIND_UBO << 32) | ((uint64_t)(uint16_t)b->stage << 16) | (uint16_t)b->index; }
        case OP_BIND_TEX: case OP_BIND_TEX1: { p_bind_handles tmp; const p_bind_handles *b = bind_rec(op, a, &tmp);
            return ((uint64_t)OP_BIND_TEX << 32) | ((uint64_t)(uint8_t)b->stage << 24) | ((uint64_t)(uint16_t)b->first << 8) | (uint8_t)b->n; }
        case OP_BIND_SAMP: { const p_bind_handles *b = a;
            return ((uint64_t)op << 32) | ((uint64_t)(uint8_t)b->stage << 24) | ((uint64_t)(uint16_t)b->first << 8) | (uint8_t)b->n; }
        case OP_PUSH_CONST: { const p_push_const *b = a;
            return ((uint64_t)op << 32) | ((uint64_t)(b->compute != 0) << 31) | ((uint64_t)(uint16_t)b->offset << 15) | (uint16_t)b->size; }
        default: return (uint64_t)op << 32;
    }
}
enum { RG_SEGS = 192, RG_BUFS = 32, RG_OPS = 64 };
static uint8_t *g_rg_buf[RG_BUFS]; static size_t g_rg_cap[RG_BUFS]; static int g_rg_next;
static const uint8_t *g_rg_redirect;   // mtl_exec continues here after the draw that planned it
static uint64_t g_rg_runs, g_rg_segs;
static int rg_in_buf(const uint8_t *p) {
    for (int i = 0; i < RG_BUFS; i++) if (g_rg_buf[i] && p >= g_rg_buf[i] && p < g_rg_buf[i] + g_rg_cap[i]) return 1;
    return 0;
}
// From the op after the opening draw (p): the run's segments, each from the op after the previous draw through its own draw. Returns the regrouped copy, or NULL
static const uint8_t *rg_plan(const uint8_t *p, NvProg *pr) {
    // Occlusion queries: the scan stops at any samples-passed reset or report (default below), so a regrouped run lies between two of them, and the report sums every pass's
    // visibility slot: a run's draws move between passes, but all of them stay between the same reset and report, so the sum is the same.
    if (!rg_on() || !p || rg_in_buf(p) || S.tf_on || S.rast_discard || !rg_prog_ok(pr)) return NULL;
    int lv0, sl0; if (!rg_rt(&R.rt, &R.rt, &lv0, &sl0)) return NULL;
    const tex_t *t0 = R.rt.color[0]; uint64_t tser = t0->serial;
    struct { const uint8_t *op[RG_OPS]; uint64_t sig[RG_OPS]; int nop, lv; } *seg = calloc(RG_SEGS, sizeof *seg); if (!seg) return NULL;
    int nseg = 0; const uint8_t *end = NULL;
    // Segments end at their draw: the ops after a draw (viewport, scissor, target, bindings) set up the next one. The ops after the last draw are the tail
    const uint8_t *cur_op[RG_OPS]; uint64_t cur_sig[RG_OPS]; int ncur = 0, cur_lv = -1, cur_rt = 0, bad = 0;
    for (int guard = 0; guard < 8192 && p; guard++) {
        op_hdr h; memcpy(&h, p, sizeof h); const void *a = p + 8;
        if (h.op == OP_JUMP) { const uint8_t *t; memcpy(&t, a, 8); p = t; continue; }
        int ok = 1, lv = -1, sl;
        switch (h.op) {
            case OP_SET_RT: if (!rg_rt(&R.rt, a, &lv, &sl)) ok = 0; break;
            case OP_BARRIER: { int32_t bits; memcpy(&bits, a, 4); if (bits) ok = 0; break; }
            case OP_BIND_PROGRAM: { const p_bind_program *b = a;
                if (!S.prog || b->prog != S.prog || S.bst[0] != S.prog || S.bst[1] != S.prog || S.bst[2] || S.bst[3] || S.bst[4]
                    || (b->stages & ~0x1f) || (b->stages & 3) != 3) ok = 0;
                break; }
            case OP_BIND_TEX: case OP_BIND_TEX1: { p_bind_handles t1; const p_bind_handles *b = bind_rec(h.op, a, &t1);
                if (b->src || b->n < 0 || b->n > 32) { ok = 0; break; }
                for (int k = 0; k < b->n && ok; k++) {
                    uint64_t hd = bound_handle(b->h[k]); int tid = bound_tex_id(hd); if (tid < 0) continue;
                    os_unfair_lock_lock(&g_rmu); tex_t tb = tid < g_ntreg && g_treg[tid].ok ? g_treg[tid].t : (tex_t){0}; os_unfair_lock_unlock(&g_rmu);
                    if (!tb.serial || tex_storage_overlap(&tb, t0)) ok = 0; } break; }
            case OP_DRAW: { p_draw tmp; const p_draw *d = draw_rec(a, h.size, &tmp);
                if (d->ind || d->mdi_cnt || DM_IS_MESH_TASKS(d->prim)) ok = 0; break; }
            case OP_DRAW_IDX: { p_draw_idx tmp; const p_draw_idx *d = draw_idx_rec(a, h.size, &tmp);
                if (d->ind || d->mdi_cnt) ok = 0; break; }
            case OP_VIEWPORTS: case OP_SCISSOR: case OP_DEPTH_RANGE: case OP_BIND_STATE: case OP_BIND_VATTR: case OP_BIND_VSTREAM:
            case OP_BIND_VBUF: case OP_BIND_VBUF1: case OP_BIND_UBO: case OP_BIND_UBO_SMALL: case OP_BIND_SAMP: case OP_STENCIL: case OP_POLY_OFFSET:
            case OP_BLEND_COLOR: case OP_ALPHA_REF: case OP_PUSH_CONST: case OP_DEPTH_CLAMP: case OP_DEPTH_BOUNDS: case OP_LINE_WIDTH: case OP_VP_SWIZZLE: case OP_PRIM_RESTART: break;
            default: ok = 0;
        }
        if (!ok || ncur >= RG_OPS) { end = p; break; }
        cur_op[ncur] = p; cur_sig[ncur] = rg_op_sig(h.op, a); ncur++;
        if (h.op == OP_SET_RT) { if (cur_rt) bad = 1; cur_rt = 1; cur_lv = lv; }
        if (h.op == OP_DRAW || h.op == OP_DRAW_IDX) {
            if (!cur_rt || nseg >= RG_SEGS) { bad = 1; break; }   // every segment switches the target once, before its draw
            memcpy(seg[nseg].op, cur_op, (size_t)ncur * sizeof *cur_op);
            memcpy(seg[nseg].sig, cur_sig, (size_t)ncur * sizeof *cur_sig);
            seg[nseg].nop = ncur; seg[nseg].lv = cur_lv; nseg++; ncur = 0; cur_rt = 0; }
        p += h.size;
    }
    if (bad || cur_rt) nseg = 0;   // a target switch with no draw after it in the run: leave it as it is
    const uint8_t *tail[RG_OPS]; int ntail = 0; for (int k = 0; k < ncur; k++) tail[ntail++] = cur_op[k];
    const uint8_t *r = NULL;
    // A run worth it: several levels, every segment writes the exact same state targets/slots as the first, levels interleave, and the last original segment is not at lv0
    // (placing its level last guarantees seg[nseg - 1] runs last before tail, keeping post-run state identical to original order)
    int nlv = 0, lvs[16], same = nseg >= 4 && seg[nseg - 1].lv != lv0, inter = 0;
    for (int i = 0; i < nseg && same; i++) {
        if (seg[i].nop != seg[0].nop) same = 0;
        for (int k = 0; k < seg[i].nop && same; k++) if (seg[i].sig[k] != seg[0].sig[k]) same = 0;
        int found = seg[i].lv == lv0; for (int j = 0; j < nlv && !found; j++) found = lvs[j] == seg[i].lv;
        if (!found) { if (nlv >= 16) same = 0; else lvs[nlv++] = seg[i].lv; }
        if (i && seg[i].lv != seg[i - 1].lv) inter++;
    }
    if (same && end && nlv >= 1 && inter >= 2) {
        size_t n = 0;
        for (int i = 0; i < nseg; i++) for (int k = 0; k < seg[i].nop; k++) { op_hdr h; memcpy(&h, seg[i].op[k], 8); n += h.size; }
        for (int k = 0; k < ntail; k++) { op_hdr h; memcpy(&h, tail[k], 8); n += h.size; }
        n += 16;
        int bi = g_rg_next++ % RG_BUFS;
        if (g_rg_cap[bi] < n) { free(g_rg_buf[bi]); g_rg_buf[bi] = malloc(n); g_rg_cap[bi] = g_rg_buf[bi] ? n : 0; }
        uint8_t *o = g_rg_buf[bi];
        if (o) {
            size_t w = 0;
            int last_lv = seg[nseg - 1].lv, order[1 + 16], no = 0;
            order[no++] = lv0;
            for (int j = 0; j < nlv; j++) if (lvs[j] != last_lv) order[no++] = lvs[j];
            order[no++] = last_lv;   // seg[nseg - 1] is guaranteed to execute last before tail
            for (int q = 0; q < no; q++) for (int i = 0; i < nseg; i++) if (seg[i].lv == order[q])
                for (int k = 0; k < seg[i].nop; k++) { op_hdr h; memcpy(&h, seg[i].op[k], 8); memcpy(o + w, seg[i].op[k], h.size); w += h.size; }
            for (int k = 0; k < ntail; k++) { op_hdr h; memcpy(&h, tail[k], 8); memcpy(o + w, tail[k], h.size); w += h.size; }
            op_hdr j = {OP_JUMP, 16}; memcpy(o + w, &j, 8); memcpy(o + w + 8, &end, 8); w += 16;
            r = o; g_rg_runs++; g_rg_segs += (uint64_t)nseg;
            if (g_rg_runs == 1) MLOG("level-grouped run: %d one-draw passes into %d levels of texture ser=%llu replayed level by level (first case pass %llu; DM_NVN_LEVEL_GROUP)", nseg + 1, no, (unsigned long long)tser, g_stat_pass + 1);
            PD("M %llu level-grouped run: %d segments, %d levels", g_stat_pass + 1, nseg, no);
        }
    }
    free(seg);
    return r;
}
static void sm_plan(NvProg *pr) {
    g_sm_plan.on = 0;
#define SMNO(w) do { PD("M %llu no slice merge: %s", g_stat_pass + 1, w); return; } while (0)
    if (!pr || !pr->sh[0] || pr->sh[0]->layer_out) return;
    if (R.clear_d || R.clear_s) SMNO("clear");
    for (int i = 0; i < 8; i++) if (R.clear_c[i]) SMNO("clear");
    int cur; if (!sm_rt_slice(&R.rt, &R.rt, &cur) || cur >= 64) { if (R.rt.color[0] && R.rt.has_cview[0]) { const view_t *v = &R.rt.cview[0];
            PD("M %llu no slice merge: targets (n %d, view levels %d layers %d fmt %d target %d=%d, min_layer %d)", g_stat_pass + 1, sm_nc(&R.rt), v->set_levels, v->set_layers, v->set_format, v->set_target, v->target, v->min_layer); } return; }
    if (draw_samples_rt(pr)) SMNO("samples its target");
    int nc = sm_nc(&R.rt); uint32_t cf[8] = {0}; NSUInteger nlay = NSUIntegerMax, w0 = 0, h0 = 0;
    id<MTLTexture> t = nil;
    for (int k = 0; k < nc; k++) {
        id<MTLTexture> tk = tex_mtl_replay(R.rt.color[k]);
        if (!tk || tk.sampleCount != 1 || mtl_fmt_block(tk.pixelFormat) || mtl_fmt_depth(tk.pixelFormat)
            || (tk.textureType != MTLTextureType2DArray && tk.textureType != MTLTextureTypeCube && tk.textureType != MTLTextureTypeCubeArray && (tk.textureType != MTLTextureType3D || !sm_mrt_on()))) SMNO("texture");
        NSUInteger lv = R.rt.cview[k].set_levels ? R.rt.cview[k].base_level : 0;
        NSUInteger wk = mip_extent(tk.width, lv), hk = mip_extent(tk.height, lv);
        if (!k) { t = tk; w0 = wk; h0 = hk; }
        else if (wk != w0 || hk != h0 || (tk.textureType == MTLTextureType3D) != (t.textureType == MTLTextureType3D)) SMNO("sizes");
        // a 3D texture's layers are the depth planes of the attached level (layered rendering selects the plane); the level is the view's first, as attach sets it
        NSUInteger nl = tk.textureType == MTLTextureType3D ? mip_extent(tk.depth, lv)
                      : tk.arrayLength * (tk.textureType == MTLTextureType2DArray ? 1 : 6); if (nl < nlay) nlay = nl;
        cf[k] = (uint32_t)tk.pixelFormat;
    }
    int lo, hi; uint64_t mask; const uint8_t *from = g_exec_next, *rg = NULL;
    if (!sm_scan(from, &R.rt, cur, &lo, &hi, &mask)) {   // the next target is another level: the run, regrouped by level (rg_plan)
        rg = rg_plan(g_exec_next, pr); if (!rg) SMNO("scan");
        from = rg;
        if (!sm_scan(from, &R.rt, cur, &lo, &hi, &mask)) SMNO("scan after regroup"); }
    if (__builtin_popcountll(mask) != hi - lo + 1 || (NSUInteger)hi >= nlay) SMNO("layers");
    __typeof__(g_pass) keep = g_pass; memset(g_pass.cfmt, 0, sizeof g_pass.cfmt); for (int k = 0; k < nc; k++) g_pass.cfmt[k] = cf[k]; g_pass.dfmt = g_pass.sfmt = 0; g_pass.samples = 1;   // the key pso_get makes in the pass
    g_pso_amp = 1; id ps = pso_get(pr, nil); g_pso_amp = 0; g_pass = keep;
    if (!ps) { g_sm_nwait++; SMNO("pipeline building"); }
    if (rg) g_rg_redirect = rg;   // redirect replay only once the slice-merged pass is committed
    g_sm_plan.on = 1; g_sm_plan.lo = lo; g_sm_plan.hi = hi;
#undef SMNO
}
// Face-split draws (DM_NVN_FACE_SPLIT, on by default; 0 off, ab alternates with DM_AB). A full-screen draw whose colour targets are several layers of one texture level, a target per
// layer, computes all of them in each fragment thread: Mario Kart World filters its reflection cube maps so (GearPassShader 4744589bb8f9f7dd, DrivePassShaderDefault 765844f5609bb11b), each
// of the six outputs from its own face's direction with 32 cube samples, levels 64x64 down to 2x2, three chains a frame. A 64x64 level is 128 SIMD groups of 192 samples each, which the GPU
// cannot keep enough of in flight. Drawn once per layer instead, each draw with a pipeline that has only that output (the compiler drops the others' work: pso_build_ex PSO_FACE) and
// sends it to the one layered attachment (the encoder's colour attachment map) at its layer (the vertex amplification view mapping slice-merged passes use), the same samples run in six
// times the threads. The pixels are the same: each output is the same function of the same inputs, written to the same texel. Only for a draw that cannot tell: a few vertices and one
// instance, no blending, alpha to coverage, logic operation or alpha test, no depth or stencil target, no discard or sample mask, nothing written but its colour outputs (a storage or
// image write would happen once per layer), every target written, no read of its own targets, and a texture whose layers the pass can attach together. The pass holds that one draw
// (rp_begin_ex, then rp_end). docs/reference/rendering.md, "A draw into the six faces of a cube level at once ran short of threads"
static void fsp_plan(NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    g_fsp_plan.on = 0;
    static int mode = -1; if (mode < 0) { mode = sw_mode("DM_NVN_FACE_SPLIT", 1); if (!mode) MLOG("DM_NVN_FACE_SPLIT=0: a draw into several layers of one texture level keeps a target per layer"); }
    int n = 0; while (R.has_rt && n < R.rt.n && n < 8 && R.rt.color[n]) n++;   // the leading targets; none after them
    if (!sw_on(mode) || !pr || !pr->sh[0] || !pr->sh[1] || pr->sh[2] || pr->sh[3] || pr->sh[4] || pr->sh[0]->layer_out || !R.has_rt || R.rt.depth || n < 4) return;
    for (int i = n; i < R.rt.n && i < 8; i++) if (R.rt.color[i]) return;
    if (S.rast_discard || S.tf_on || S.ms.a2c || S.color.blend_en || R.clear_d || R.clear_s || g_pso_lmap) return;
    for (int i = 0; i < 8; i++) if (R.clear_c[i]) return;
    if (dw ? dw->ind || dw->mdi_cnt || dw->base_instance || dw->count < 3 || dw->count > 6 || dw->instances > 1 || (dw->prim != 4 && dw->prim != 5)
           : di->ind || di->mdi_cnt || di->count < 3 || di->count > 6 || di->instances > 1 || (di->prim != 4 && di->prim != 5) || (di->prim == 4 && S.restart.on)) return;
    __unsafe_unretained NvShader *vs = pr->sh[0], *fs = pr->sh[1];
    if (!fs->rf.color_known || fs->rf.may_discard || fs->rf.writes_smask) return;
    for (int st = 0; st < 2; st++) for (int i = 0; i < pr->sh[st]->rf.nb; i++) if (pr->sh[st]->rf.b[i].rw) return;
    for (int i = 1; i < n; i++) if (R.rt.color[i]->serial != R.rt.color[0]->serial) return;   // the views' formats: rp_begin_ex checks the attachments
    if (draw_samples_rt(pr)) return;
    id<MTLTexture> t = tex_mtl_replay(R.rt.color[0]);
    if (!t || t.sampleCount != 1 || mtl_fmt_block(t.pixelFormat) || mtl_fmt_depth(t.pixelFormat) || pf_int_kind(t.pixelFormat)
        || (t.textureType != MTLTextureType2DArray && t.textureType != MTLTextureTypeCube && t.textureType != MTLTextureTypeCubeArray)) return;
    pso4_init(); if (!g_comp4) return;   // the colour attachment map needs Metal 4 pipelines (pso_build_ex PSO_FACE)
    if (!g_fsp_map[0]) for (int i = 0; i < 8; i++) { g_fsp_map[i] = [MTLLogicalToPhysicalColorAttachmentMap new]; [g_fsp_map[i] setPhysicalIndex:0 forLogicalIndex:(NSUInteger)i]; }
    int wait = 0;
    for (int i = 0; i < 8; i++) g_fsp_ps[i] = nil;
    for (int i = 0; i < n; i++) if (!(fs->rf.color_mask >> i & 1) || !((S.chmask.mask >> (4 * i)) & 0xf)) return;   // every target written: the pass's store follows its one attachment's writes (sd_finish)
    // The pipelines of the draw before, when its face 0 key is this one's: a face's key differs from face 0's only in where the format stands, so the others are the same too. A cube
    // filter chain draws its levels with one program, and the six key fills and lookups a draw made were about 1 % of the replay thread in a Mario Kart World race (M3 Max)
    static pso_key last; static int last_n; static __unsafe_unretained id<MTLRenderPipelineState> last_ps[8];
    for (int i = 0; i < n; i++) {
        uint32_t cf[8] = {0}; cf[i] = (uint32_t)t.pixelFormat;
        pso_key k; pso_key_fill(&k, vs, fs, cf, 0, 0, 1, 0);
        if (k.logic || k.atest) return;
        k.fsfn = FSP_MARK; k.sb_checked = sb_fits_elig3(NULL, vs, fs) ? 255 : 0;   // planned before the draw binds, drawn without draw_body's refetch after sb_note: keeps the length-table tests
        if (!i && last_n == n && !memcmp(&k, &last, sizeof k)) { for (int q = 0; q < n; q++) g_fsp_ps[q] = last_ps[q]; break; }   // NOLINT(bugprone-suspicious-memory-comparison): pso_key_fill zeroes the whole key first
        if (!i) last = k;
        g_fsp_ps[i] = sm_amp_get(&k, vs, fs); wait |= !g_fsp_ps[i];
    }
    last_n = wait ? 0 : n; if (!wait) for (int q = 0; q < n; q++) last_ps[q] = g_fsp_ps[q];
    if (wait) { g_fsp_nwait++; return; }   // built in the background (sm_amp_get): this draw keeps its targets
    g_fsp_plan.on = 1; g_fsp_plan.n = n; g_fsp_plan.fmt = (uint32_t)t.pixelFormat;
}
// Experimental RT range candidate: only ignore positive nlevels differences not used by the actual render attachments; other fields stay word-for-word identical.
static int tex_storage_overlap_direct(const tex_t *a, const tex_t *b) {
    if (!a || !b) return 0;
    if (a->serial == b->serial) return 1;
    if (!a->mem || !b->mem) return 0;
    uint64_t x = (uint64_t)a->mem, y = (uint64_t)b->mem;
    if (!a->L.size || !b->L.size || a->L.size > UINT64_MAX - x || b->L.size > UINT64_MAX - y) return 1;
    return x < y + b->L.size && y < x + a->L.size;
}
static int tex_storage_overlap(const tex_t *a, const tex_t *b) {
    if (!a || !b) return 0;
    if (tex_storage_overlap_direct(a, b)) return 1;
    if (!a->mem || !b->mem) return 0;
    return nvn_sparse_ranges_overlap((uint64_t)a->mem, a->L.size, (uint64_t)b->mem, b->L.size);
}
static int g_samples_fb_left;   // draw_samples_rt: a fragment texture that is a colour attachment does not count: fb_prepare answers for it, as for any draw of a pass
static const char *g_dsr_why;   // what draw_samples_rt found (the pass dump's split line)
static int rt_texu_mode(void) { static int m = -1; if (m < 0) { m = sw_mode("DM_NVN_RT_TEXU", 1); if (!m) MLOG("DM_NVN_RT_TEXU=0: continued passes keep conservative storage-buffer and TEXA/IMGU/TBUFU splits"); } return m; }
static inline int rt_texu_on(void) { return sw_on(rt_texu_mode()); }
static struct { uint64_t lo, hi, safe_ver; } g_dsr_dm[64];
static uint64_t g_dsr_mru_lo[4], g_dsr_mru_hi[4], g_dsr_sp_pgen;
static unsigned g_dsr_mru_n, g_dsr_mru_next;
static int dsr_pool_span(uint64_t addr, uint64_t *lo, uint64_t *hi, uint64_t rt_ver, int *pool_safe) {
    uint64_t pgen = pool_gen_cur();
    if (__builtin_expect(pgen != g_dsr_sp_pgen, 0)) {
        memset(g_dsr_dm, 0, sizeof g_dsr_dm); g_dsr_mru_n = 0; g_dsr_sp_pgen = pgen;
    }
    unsigned h = (unsigned)((addr >> 22) & 63u);
    if (__builtin_expect(addr >= g_dsr_dm[h].lo && addr < g_dsr_dm[h].hi, 1)) {
        *lo = g_dsr_dm[h].lo; *hi = g_dsr_dm[h].hi;
        if (pool_safe) *pool_safe = g_dsr_dm[h].safe_ver == rt_ver;
        return 1;
    }
    for (unsigned k = 0; k < g_dsr_mru_n; k++) {
        if (addr >= g_dsr_mru_lo[k] && addr < g_dsr_mru_hi[k]) {
            g_dsr_dm[h].lo = g_dsr_mru_lo[k]; g_dsr_dm[h].hi = g_dsr_mru_hi[k]; g_dsr_dm[h].safe_ver = 0;
            *lo = g_dsr_mru_lo[k]; *hi = g_dsr_mru_hi[k];
            if (pool_safe) *pool_safe = 0;
            return 1;
        }
    }
    if (!mtl_pool_span(addr, lo, hi) || *hi <= *lo) return 0;
    g_dsr_dm[h].lo = *lo; g_dsr_dm[h].hi = *hi; g_dsr_dm[h].safe_ver = 0;
    unsigned slot = g_dsr_mru_n < 4 ? g_dsr_mru_n++ : (g_dsr_mru_next++ & 3u);
    g_dsr_mru_lo[slot] = *lo; g_dsr_mru_hi[slot] = *hi;
    if (pool_safe) *pool_safe = 0;
    return 1;
}
static inline void dsr_pool_mark_safe(uint64_t addr, uint64_t plo, uint64_t phi, uint64_t rt_ver) {
    unsigned h = (unsigned)((addr >> 22) & 63u);
    if (g_dsr_dm[h].lo == plo && g_dsr_dm[h].hi == phi) g_dsr_dm[h].safe_ver = rt_ver;
}
static int dsr_range_hits_rt(uint64_t lo, uint64_t hi, int rt_n, const uint64_t *rt_lo, const uint64_t *rt_hi,
                             uint64_t min_lo, uint64_t max_hi, int has_mem, int any_bad, uint16_t rt_sa, uint16_t rt_sra) {
    if (!lo || hi <= lo) return 1;
    if (!any_bad && !rt_sa && !rt_sra && (!has_mem || hi <= min_lo || lo >= max_hi)) return 0;
    for (int j = 0; j < rt_n; j++) if (rt_hi[j] && lo < rt_hi[j] && rt_lo[j] < hi) return 1;
    if (rt_hi[8] && lo < rt_hi[8] && rt_lo[8] < hi) return 1;
    if (rt_sra && nvn_sparse_alias(lo, hi)) return 1;
    if (rt_sa && nvn_sparse_read_alias(lo, hi)) return 1;
    return 0;
}
static int dsr_sbuf_hits_rt(ubo_local_rc *urc, int st, const nvn_rbind *b, int rt_n, uint64_t rt_ver, const uint64_t *rt_lo, const uint64_t *rt_hi,
                            uint64_t min_lo, uint64_t max_hi, int has_mem, int any_bad, uint16_t rt_sa, uint16_t rt_sra) {
    uint64_t lo = 0, hi = 0, plo = 0, phi = 0, paddr = 0;
    if (b->kind == NVN_RB_SBUFP) {
        if (b->reg >= 16) return 1;
        const p_bind_buf *u = &S.ssbo[st][b->reg];
        if (!u->addr) return 1;
        if (u->size) {
            if (u->size > UINT64_MAX - u->addr) return 1;
            lo = u->addr; hi = u->addr + u->size;
        } else {
            if (!any_bad && !rt_sa && !rt_sra && (!has_mem || u->addr >= max_hi)) return 0;
            int psafe = 0;
            if (!dsr_pool_span(u->addr, &plo, &phi, rt_ver, &psafe) || phi <= u->addr) return 1;
            if (__builtin_expect(psafe, 1)) return 0;
            paddr = u->addr; lo = u->addr; hi = phi;
        }
    } else if (b->kind == NVN_RB_SBUFU) {
        if (b->n || b->reg >= 16) return 1;
        uint64_t addr = 0;
        if (!ubo_local_read(urc, st, b->reg, b->off, 8, &addr)) return 1;
        addr = ucb_handle_addr(addr);
        if (!addr) return 1;
        if (!any_bad && !rt_sa && !rt_sra && (!has_mem || addr >= max_hi)) return 0;
        int psafe = 0;
        if (!dsr_pool_span(addr, &plo, &phi, rt_ver, &psafe) || phi <= addr) return 1;
        if (__builtin_expect(psafe, 1)) return 0;
        paddr = addr; lo = addr; hi = phi;
    } else if (b->kind == NVN_RB_SBUFQ) {
        uint64_t addr = 0;
        if (b->off + 8u > sizeof S.push[0]) return 1;
        memcpy(&addr, S.push[st == 5 ? 1 : 0] + b->off, 8);
        addr = ucb_handle_addr(addr);
        if (!addr) return 1;
        if (!any_bad && !rt_sa && !rt_sra && (!has_mem || addr >= max_hi)) return 0;
        int psafe = 0;
        if (!dsr_pool_span(addr, &plo, &phi, rt_ver, &psafe) || phi <= addr) return 1;
        if (__builtin_expect(psafe, 1)) return 0;
        paddr = addr; lo = addr; hi = phi;
    } else {
        return 1;
    }
    int hit = dsr_range_hits_rt(lo, hi, rt_n, rt_lo, rt_hi, min_lo, max_hi, has_mem, any_bad, rt_sa, rt_sra);
    if (!hit && paddr && !dsr_range_hits_rt(plo, phi, rt_n, rt_lo, rt_hi, min_lo, max_hi, has_mem, any_bad, rt_sa, rt_sra))
        dsr_pool_mark_safe(paddr, plo, phi, rt_ver);
    return hit;
}
typedef struct { int tid; uint8_t fb_col; uint8_t fb_dep; } dsr_tid_ent;
typedef struct { uint64_t gen; int tid; } dsr_safe_ent;
static dsr_safe_ent g_dsr_safe[1024];
static uint64_t g_dsr_safe_gen, g_dsr_safe_rtver, g_dsr_safe_rg;
static const char *dsr_check_tids(const dsr_tid_ent *ents, int n, int rt_n, uint64_t safe_gen, uint64_t safe_rg,
                                  const uint64_t *c_ser, uint64_t c_ser_min, uint64_t c_ser_max,
                                  const uint64_t *c_lo, const uint64_t *c_hi, uint64_t c_min_lo, uint64_t c_max_hi,
                                  int c_has_mem, int fast_disjoint, uint16_t rt_sa, uint16_t rt_sra) {
    uint64_t t_ser[64], t_mem[64], t_sz[64];
    int need_lock = 0;
    for (int i = 0; i < n; i++) {
        if (!treg_span_read(ents[i].tid, &t_ser[i], &t_mem[i], &t_sz[i])) { need_lock = 1; break; }
    }
    int can_cache = 0;
    if (__builtin_expect(need_lock, 0)) {
        os_unfair_lock_lock(&g_rmu);
        can_cache = atomic_load_explicit(&g_reg_gen, memory_order_relaxed) == safe_rg;
        for (int i = 0; i < n; i++) {
            int tid = ents[i].tid;
            if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok) {
                const tex_t *tp = &g_treg[tid].t;
                t_ser[i] = tp->serial; t_mem[i] = (uint64_t)tp->mem; t_sz[i] = tp->L.size;
            } else {
                t_ser[i] = 0; t_mem[i] = 0; t_sz[i] = 0;
            }
        }
        os_unfair_lock_unlock(&g_rmu);
    } else {
        can_cache = atomic_load_explicit(&g_reg_gen, memory_order_acquire) == safe_rg;
    }
    for (int i = 0; i < n; i++) {
        uint64_t ser = t_ser[i], mem = t_mem[i], sz = t_sz[i];
        if (!ser) return "unreg";
        int t_bad = mem && (!sz || sz > UINT64_MAX - mem);
        uint64_t t_hi = mem && !t_bad ? mem + sz : 0;
        int skip_mem = !mem || (!t_bad && fast_disjoint && (!c_has_mem || t_hi <= c_min_lo || mem >= c_max_hi));
        if (__builtin_expect(skip_mem && (ser < c_ser_min || ser > c_ser_max), 1)) {
            if (can_cache) g_dsr_safe[ents[i].tid & 1023] = (dsr_safe_ent){safe_gen, ents[i].tid};
            continue;
        }
        int t_sa = -1, t_sra = -1;
        int colour_slot = 0, depth_slot = 0;
        for (int j = 0; j < rt_n; j++) if (c_ser[j] || c_hi[j]) {
            if (c_ser[j] == ser) {
                if (ents[i].fb_col) colour_slot = 1;
                else return "color-alias";
            } else if (!skip_mem && c_hi[j]) {
                if (t_bad || (mem < c_hi[j] && c_lo[j] < t_hi)) return "color-alias";
                if ((rt_sra >> j) & 1) { if (t_sa < 0) t_sa = nvn_sparse_alias(mem, t_hi); if (t_sa) return "color-alias"; }
                if ((rt_sa >> j) & 1) { if (t_sra < 0) t_sra = nvn_sparse_read_alias(mem, t_hi); if (t_sra) return "color-alias"; }
            }
        }
        if (colour_slot) continue;
        if (c_ser[8] || c_hi[8]) {
            if (c_ser[8] == ser) {
                if (ents[i].fb_dep) { depth_slot = 1; continue; }   // fb_depth_rule orders only fragment reads
                return "depth-alias";
            }
            if (!skip_mem && c_hi[8]) {
                if (t_bad || (mem < c_hi[8] && c_lo[8] < t_hi)) return "depth-alias";
                if ((rt_sra >> 8) & 1) { if (t_sa < 0) t_sa = nvn_sparse_alias(mem, t_hi); if (t_sa) return "depth-alias"; }
                if ((rt_sa >> 8) & 1) { if (t_sra < 0) t_sra = nvn_sparse_read_alias(mem, t_hi); if (t_sra) return "depth-alias"; }
            }
        }
        if (can_cache && !depth_slot) g_dsr_safe[ents[i].tid & 1023] = (dsr_safe_ent){safe_gen, ents[i].tid};
    }
    return NULL;
}
static inline void sh_lists(NvShader *sh);
#define DSR(w) do { g_dsr_why = (w); return 1; } while (0)
static int draw_samples_rt(NvProg *pr) {   // Keep storage-alias guards for resolved handles as well as ordinary slots
    g_dsr_why = NULL;
    if (!pr) DSR("noprog");
    // Cache sparse/backing-alias bits and attachment VA bounds for the current render targets across draws in the same pass:
    // ordinary physical render targets never overlap or back virtual pools, so disjoint ranges reject in 2 compares.
    static uint64_t c_sgen = UINT64_MAX, c_rt_ver = 0, c_ser[9], c_mem[9], c_sz[9], c_lo[9], c_hi[9], c_min_lo, c_max_hi, c_ser_min, c_ser_max;
    static int c_n = -1, c_has_mem, c_any_bad; static uint16_t c_sa, c_sra;
    uint64_t sgen = nvn_sparse_gen_fast();
    int rt_n = R.rt.n < 0 ? 0 : R.rt.n < 8 ? R.rt.n : 8;
    const tex_t *dt = R.rt.depth;
    int hit = (c_sgen == sgen && c_n == rt_n && (dt ? dt->serial : 0) == c_ser[8] && (uint64_t)(dt ? dt->mem : NULL) == c_mem[8] && (dt ? dt->L.size : 0) == c_sz[8]);
    for (int j = 0; hit && j < rt_n; j++) {
        const tex_t *rt = R.rt.color[j];
        if ((rt ? rt->serial : 0) != c_ser[j] || (uint64_t)(rt ? rt->mem : NULL) != c_mem[j] || (rt ? rt->L.size : 0) != c_sz[j]) hit = 0;
    }
    if (!hit) {
        c_rt_ver++;
        c_sgen = sgen; c_n = rt_n; c_sa = c_sra = 0; c_has_mem = 0; c_any_bad = 0; c_min_lo = UINT64_MAX; c_max_hi = 0; c_ser_min = UINT64_MAX; c_ser_max = 0;
        for (int j = 0; j < rt_n; j++) {
            const tex_t *rt = R.rt.color[j];
            c_ser[j] = rt ? rt->serial : 0; c_mem[j] = (uint64_t)(rt ? rt->mem : NULL); c_sz[j] = rt ? rt->L.size : 0;
            if (c_ser[j]) { if (c_ser[j] < c_ser_min) c_ser_min = c_ser[j]; if (c_ser[j] > c_ser_max) c_ser_max = c_ser[j]; }
            c_lo[j] = 0; c_hi[j] = 0;
            if (rt && rt->mem) {
                uint64_t y = (uint64_t)rt->mem;
                if (rt->L.size && rt->L.size <= UINT64_MAX - y) {
                    uint64_t y1 = y + rt->L.size;
                    c_lo[j] = y; c_hi[j] = y1; c_has_mem = 1;
                    if (y < c_min_lo) c_min_lo = y;
                    if (y1 > c_max_hi) c_max_hi = y1;
                    if (nvn_sparse_alias(y, y1)) c_sa |= (uint16_t)(1u << j);
                    if (nvn_sparse_read_alias(y, y1)) c_sra |= (uint16_t)(1u << j);
                } else {
                    c_any_bad = 1; c_hi[j] = UINT64_MAX;
                }
            }
        }
        c_ser[8] = dt ? dt->serial : 0; c_mem[8] = (uint64_t)(dt ? dt->mem : NULL); c_sz[8] = dt ? dt->L.size : 0;
        if (c_ser[8]) { if (c_ser[8] < c_ser_min) c_ser_min = c_ser[8]; if (c_ser[8] > c_ser_max) c_ser_max = c_ser[8]; }
        c_lo[8] = 0; c_hi[8] = 0;
        if (dt && dt->mem) {
            uint64_t y = (uint64_t)dt->mem;
            if (dt->L.size && dt->L.size <= UINT64_MAX - y) {
                uint64_t y1 = y + dt->L.size;
                c_lo[8] = y; c_hi[8] = y1; c_has_mem = 1;
                if (y < c_min_lo) c_min_lo = y;
                if (y1 > c_max_hi) c_max_hi = y1;
                if (nvn_sparse_alias(y, y1)) c_sa |= (uint16_t)(1u << 8);
                if (nvn_sparse_read_alias(y, y1)) c_sra |= (uint16_t)(1u << 8);
            } else {
                c_any_bad = 1; c_hi[8] = UINT64_MAX;
            }
        }
    }
    uint16_t rt_sa = c_sa, rt_sra = c_sra;
    // A redundant SetRenderTargets of the exact same targets with no intervening barrier, no subset change,
    // no in-pass shader writes, and no pending pass-end mirror/alias flush is a state-only no-op in NVN:
    // unknown bindless texture/buffer pools cannot legally observe earlier writes of this pass without a
    // barrier, while direct/uniform handles (and fb_prepare / fb_pool_depth) remain checked as usual.
    int same_nobar = g_samples_fb_left == 1 && g_enc && !g_rp.rt_sub_ever && g_fb_bar == g_pass_fb_bar
        && !g_pass_swrite && !g_nrtm && !g_nbcrt && !g_nbcp;
    int narrow = rt_texu_on();
    int dsr_flags = (g_samples_fb_left & 3) | (same_nobar << 2) | (narrow << 3) | ((fb_mode() != 0) << 4) | ((fb_depth_on() != 0) << 5);
    uint64_t cur_rg_live = atomic_load_explicit(&g_reg_gen, memory_order_acquire);
    uint64_t cur_rg = 0, cur_sg = 0, cur_sgl = 0, cur_pg = 0, cur_pgen = 0, cur_rcg = 0, cur_ubdv = 0;
    int cur_np = 0, cur_nu = 0;
    int can_memo = g_enc && g_pass.serial && !g_pend_over && !g_sbw_over;
    if (can_memo) {
        cur_rg = g_sub_reg_gen ? g_sub_reg_gen : cur_rg_live;
        cur_sg = g_sub_ser_gen ? g_sub_ser_gen : atomic_load_explicit(&g_ser_gen, memory_order_acquire);
        cur_sgl = atomic_load_explicit(&g_ser_live_gen, memory_order_acquire);
        cur_pg = atomic_load_explicit(&g_prog_ser_gen, memory_order_acquire);
        cur_pgen = pool_gen_cur();
        cur_rcg = g_ubo_rc_gen; cur_ubdv = g_ubd_ver; cur_np = g_npend; cur_nu = g_nubd;
    }
    if (__builtin_expect(c_rt_ver != g_dsr_safe_rtver || cur_rg_live != g_dsr_safe_rg, 0)) {
        g_dsr_safe_gen++; g_dsr_safe_rtver = c_rt_ver; g_dsr_safe_rg = cur_rg_live;
    }
    uint64_t safe_gen = g_dsr_safe_gen;
    int fast_disjoint = !c_any_bad && !rt_sa && !rt_sra;
    dsr_tid_ent tids[64]; int ntids = 0;
    uint8_t st_checked = 0;
    for (int st = 0; st < 5; st++) { __unsafe_unretained NvShader *sh = pr->sh[st]; if (!sh) continue;
        sh_lists(sh);
        if (can_memo && !sh->dsr_ubo_bad && sh->dsr_c_pass == g_pass.serial && sh->dsr_c_rtver == c_rt_ver &&
            sh->dsr_c_flags == dsr_flags && sh->dsr_c_tb == S.tex_base && sh->dsr_c_agen == g_args_gen[st] &&
            sh->dsr_c_rg == cur_rg && sh->dsr_c_sg == cur_sg && sh->dsr_c_sgl == cur_sgl && sh->dsr_c_pg == cur_pg && sh->dsr_c_pgen == cur_pgen &&
            (!sh->dsr_ubo_mask || (sh->dsr_c_np == cur_np && sh->dsr_c_nu == cur_nu && sh->dsr_c_rcg == cur_rcg && sh->dsr_c_ubdv == cur_ubdv))) {
            int ubo_ok = 1;
            if (sh->dsr_ubo_mask && sh->dsr_c_ugen != g_args_ugen[st]) {
                for (unsigned m = sh->dsr_ubo_mask; m; m &= m - 1)
                    if (g_ubo_sgen[st][__builtin_ctz(m)] > sh->dsr_c_ugen) { ubo_ok = 0; break; }
                if (ubo_ok) {
                    sh->dsr_c_ugen = g_args_ugen[st];
                } else {
                    sh_hu_snap *sp = sh->ab_hu_snap;
                    if (sp && sp->valid && (sh->dsr_c_ugen == sp->first_ugen || (sh->dsr_c_huid && sh->dsr_c_huid == sp->id)) && sh_hu_snap_match(sh, st)) {
                        sh->dsr_c_ugen = g_args_ugen[st];
                        sh->dsr_c_huid = sp->id;
                        ubo_ok = 1;
                    }
                }
            }
            if (ubo_ok) continue;
        }
        int handles = st <= 1 && g_samples_fb_left && fb_mode();   // Resolve vertex and fragment uniform handles; slice merging keeps its conservative guard.
        if (!same_nobar && (sh->rf.dyn || sh->rf.pool || (sh->rf.bindless && !handles))) DSR("unknown-handles");
        ubo_local_rc urc; urc.probed = 0;
        for (int di = 0; di < sh->dsr_n; di++) { const nvn_rbind *b = &sh->rf.b[sh->dsr_idx[di]];
            // A raw/storage buffer can read or write an attachment's pool bytes, including a mirror written only at pass end.
            // Without pool/dyn reflection the shader cannot index texture pools, so a disjoint [lo, hi) range proves no attachment alias.
            if (!same_nobar && (b->kind == NVN_RB_GMEM || b->kind == NVN_RB_SBUFP || b->kind == NVN_RB_SBUFU || b->kind == NVN_RB_SBUFQ)) {
                if (!narrow || b->kind == NVN_RB_GMEM
                    || dsr_sbuf_hits_rt(&urc, st, b, rt_n, c_rt_ver, c_lo, c_hi, c_min_lo, c_max_hi, c_has_mem, c_any_bad, rt_sa, rt_sra))
                    DSR(sh->rf.bindless ? "bindless-buffer" : "storage-buffer");
                continue;
            }
            // Tables, pool reads and dynamic/push image handles have no complete attachment proof here; TEXA/IMGU/TBUFU resolve when narrow is on.
            int res_u = narrow && handles && (b->kind == NVN_RB_IMGU || b->kind == NVN_RB_TBUFU);
            int res_a = narrow && handles && b->kind == NVN_RB_TEXA;
            if (!same_nobar && (b->kind == NVN_RB_TEXD || b->kind == NVN_RB_TEXH || b->kind == NVN_RB_TEXP || b->kind == NVN_RB_IMGQ || b->kind == NVN_RB_IMGP
                || (!res_a && b->kind == NVN_RB_TEXA) || (!res_u && (b->kind == NVN_RB_IMGU || b->kind == NVN_RB_TBUFU)))) DSR("unknown-binding");
            if (same_nobar && (b->kind == NVN_RB_IMGQ || b->kind == NVN_RB_IMGP || (!res_u && b->kind == NVN_RB_IMGU))) DSR("unknown-binding");
            int texu = b->kind == NVN_RB_TEXU;
            if (texu && !handles) DSR("texu");
            if (!texu && !res_u && !res_a && b->kind != NVN_RB_IMG && b->kind != NVN_RB_TEX && b->kind != NVN_RB_TBUF) continue;
            if ((texu || res_u) && b->n > 512) DSR("unknown-binding");
            if (res_a && (!b->n || b->n > 512)) DSR("unknown-binding");
            uint8_t fb_col = (uint8_t)(g_samples_fb_left == 1 && st == 1 && b->kind == NVN_RB_TEX);
            uint8_t fb_dep = (uint8_t)(g_samples_fb_left == 1 && st == 1 && handles && fb_depth_on() && (texu || b->kind == NVN_RB_TEX));
            int n = (texu || res_u || res_a) && b->n ? b->n : 1;
            const uint8_t *dsr_ubase = NULL; uint64_t dsr_usz = 0;
            if (n > 1 && (texu || res_u) && (unsigned)b->reg < 16) {
                if (!(urc.probed & (1u << b->reg))) { urc.probed |= (uint16_t)(1u << b->reg); urc.base[b->reg] = ubo_rc_base(st, b->reg, &urc.sz[b->reg]); }
                dsr_ubase = urc.base[b->reg]; dsr_usz = urc.sz[b->reg];
            }
            for (int k = 0; k < n; k++) {
                int tid;
                if (texu) {
                    if (__builtin_expect(dsr_ubase != NULL, 1)) {
                        int off = b->off + 8 * k; uint32_t hw = 0;
                        if (off >= 0 && (uint64_t)off + 4 <= dsr_usz) memcpy(&hw, dsr_ubase + off, 4);
                        tid = ubo_tex_id(hw);
                    } else tid = ubo_tex_id(b->n ? ubo_local_handle(&urc, st, b->reg, b->off + 8 * k) : ubo_local_bind_handle(&urc, st, b));
                } else if (res_u) {
                    if (__builtin_expect(dsr_ubase != NULL, 1)) {
                        int off = b->off + 8 * k; uint32_t hw = 0;
                        if (off >= 0 && (uint64_t)off + 4 <= dsr_usz) memcpy(&hw, dsr_ubase + off, 4);
                        tid = ubo_tex_id(hw);
                    } else tid = ubo_tex_id(b->kind == NVN_RB_TBUFU ? (b->n ? ubo_local_handle(&urc, st, b->reg, b->off + 8 * k) : ubo_local_bind_handle(&urc, st, b))
                                                             : ubo_local_handle(&urc, st, b->reg, b->off + (b->n ? 8 * k : 0)));
                } else if (res_a) {
                    tid = bound_tex_id(c2_handle(st, b->off + 8u * (unsigned)k));
                } else {
                    uint64_t h = b->kind == NVN_RB_IMG ? (b->reg < 32 && sh->stage < 6 ? bound_img(sh->stage, b->reg) : 0) : (sh->stage < 6 ? bound_tex(sh->stage, b->reg) : 0);
                    tid = bound_tex_id(h);
                }
                if (tid < 0) continue;   // an unbound handle reads the dummy, as in encode_args
                if (__builtin_expect(g_dsr_safe[tid & 1023].gen == safe_gen && g_dsr_safe[tid & 1023].tid == tid, 1)) continue;
                if (ntids && tids[ntids - 1].tid == tid && tids[ntids - 1].fb_col == fb_col && tids[ntids - 1].fb_dep == fb_dep) continue;
                tids[ntids++] = (dsr_tid_ent){tid, fb_col, fb_dep};
                if (ntids == 64) {
                    const char *why = dsr_check_tids(tids, ntids, rt_n, safe_gen, cur_rg_live, c_ser, c_ser_min, c_ser_max, c_lo, c_hi, c_min_lo, c_max_hi, c_has_mem, fast_disjoint, rt_sa, rt_sra);
                    if (why) DSR(why);
                    ntids = 0;
                }
            }
        }
        st_checked |= (uint8_t)(1u << st);
    }
    if (ntids) {
        const char *why = dsr_check_tids(tids, ntids, rt_n, safe_gen, cur_rg_live, c_ser, c_ser_min, c_ser_max, c_lo, c_hi, c_min_lo, c_max_hi, c_has_mem, fast_disjoint, rt_sa, rt_sra);
        if (why) DSR(why);
    }
    if (can_memo && st_checked && !g_pend_over && !g_sbw_over) {
        for (int st = 0; st < 5; st++) if ((st_checked >> st) & 1) {
            __unsafe_unretained NvShader *sh = pr->sh[st];
            if (!sh || sh->dsr_ubo_bad) continue;
            sh->dsr_c_pass = g_pass.serial; sh->dsr_c_rtver = c_rt_ver; sh->dsr_c_flags = dsr_flags;
            sh->dsr_c_tb = S.tex_base; sh->dsr_c_np = cur_np; sh->dsr_c_nu = cur_nu;
            sh->dsr_c_rcg = cur_rcg; sh->dsr_c_ubdv = cur_ubdv;
            sh->dsr_c_rg = cur_rg; sh->dsr_c_sg = cur_sg; sh->dsr_c_sgl = cur_sgl; sh->dsr_c_pg = cur_pg; sh->dsr_c_pgen = cur_pgen;
            sh->dsr_c_agen = g_args_gen[st]; sh->dsr_c_ugen = g_args_ugen[st];
            sh_hu_snap *sp = sh->ab_hu_snap;
            sh->dsr_c_huid = (sp && sp->valid && sp->match_res && sp->stage == (uint8_t)st && sp->match_ugen == g_args_ugen[st] &&
                              sp->match_dgen == g_hu_gen && sp->match_rcg == cur_rcg && sp->match_ubdv == cur_ubdv &&
                              sp->match_pgen == cur_pgen && sp->match_np == cur_np) ? sp->id : 0;
        }
    }
    return 0;
}
#undef DSR
// The whole render pass's need for depth / stencil (bits: 1 depth 2 stencil; 3 = both needed or cannot be proven). Starting from the draw that opens the render pass, scan in real replay order to the end of the render pass:
// the attached clears and this draw's state are counted first; later draws accumulate by their depth-stencil state; anything unprovable such as a mid-pass clear or nesting too deep is treated as both needed
// Pure-clear render pass hoisting: when a render pass is opened, scan forward, and if the shape is "several draws of this render pass -> several groups (SetRenderTargets + only clears) -> back to the same targets as this render pass",
// then hoist those groups of clears to execute before this render pass and skip them at their original positions, and on returning to the same targets the same-target continuation picks up -- this render pass's attachments are no longer stored whole and loaded again for the clears sandwiched in between
// (character select page: grunge and particles both draw 28 / 27 level 0 + depth, with only levels 1 and 2 cleared in between).
// Equivalence conditions (hoist only if all hold, otherwise leave as-is): the scan range has only draws, state and these clears, no copies / dispatches / texture clears / sub-lists; the cleared subresources (texture + level + layer)
// are disjoint from this render pass's attachments; the cleared textures are neither on any current texture / image slot nor bound within the scan range (conservative: regardless of whether the program samples them); the scissor at the time of the clear covers the whole block (same requirement as executing at the original position)
static inline uint64_t h_ser(uint64_t h) { return tid_ser(bound_tex_id(h)); }
static void rt_sub(const p_set_rt *r, int k, uint64_t *ser, int *lv, int *sl) {   // Subresource of attachment k (0–7 color, 8 depth)
    const tex_t *t = k == 8 ? r->depth : r->color[k]; const view_t *v = k == 8 ? &r->dview : &r->cview[k]; int hv = k == 8 ? r->has_dview : r->has_cview[k];
    *ser = t ? t->serial : 0; *lv = hv && v->set_levels ? v->base_level : 0; *sl = hv && v->set_layers ? v->min_layer : 0;
}
// Component cmp of vector vec of the uniform slot as the draw reads it: the last write queued in this submission when that is an inline update covering it (pend_read), else memory
// when nothing queued writes it; not read otherwise. Splatoon Raiders sets its ink stamps' coordinate scale by an inline update before each stamp
// A uniform reference: constant buffer slot << 16 | vec4 index (0..4095, a 64 KB buffer) << 2 | component (nvn_refl.m)
static int ubo_float(int slot, uint32_t ref, float *out) {
    int sl = ref >> 16, vec = ref >> 2 & 4095, cmp = ref & 3, kind;
    if ((unsigned)slot >= NVN_RESOURCE_STAGES || (unsigned)sl >= 16) return 0;
    const p_bind_buf *u = &S.ubo[slot][sl]; uint64_t off = (uint64_t)vec * 16 + (uint64_t)cmp * 4;
    if (!u->addr || off + 4 > u->size) return 0;
    if (pend_read(u->addr + off, 4, out, &kind)) return 1;
    if (pend_hits(u->addr + off, 4)) return 0;
    void *mb; uint64_t mo; const uint8_t *base;
    if (!mtl_addr(u->addr + off, 4, &mb, &mo) || !(base = [(__bridge id<MTLBuffer>)mb contents])) return 0;
    memcpy(out, base + mo, 4); return 1;
}
// While an occlusion query is counting, a skipped draw should have contributed passed samples: it only does not matter if "there is no report before the next reset".
// Looking forward in replay order from after this draw: sample count reset encountered first -> does not matter (return 1); sample count report encountered first, or the end cannot be seen (submit ends) -> matters (return 0)
// A pixel-position sample (dmsh_fetch.py 'frag_pos', gl_FragCoord.xy * (U, V)) reads this pixel's texel center when U and V, as this draw reads them, are 1 / the W x H target's size
// (within 1/256 of a texel at the far edge). gl_FragCoord is the pixel center whatever the viewport, and a lower-left window origin stores the image bottom-up, so its rows and
// gl_FragCoord.y move together. Splatoon Raiders' ink stamps read their 6400x6400 map at gl_FragCoord * (1/6400) (GitHub #1063)
static int fpos_proof(NvShader *fs, int c, NSUInteger W, NSUInteger H) {
    float u, v;
    if (c < 0 || c >= 32 || !fs->rf.bf || !(fs->rf.fc_fpos >> c & 1) || !W || !H || !ubo_float(1, fs->rf.bf->fc_scale[c][0], &u) || !ubo_float(1, fs->rf.bf->fc_scale[c][1], &v)) return 0;
    return fabs((double)u * W - 1) * W < 1.0 / 256 && fabs((double)v * H - 1) * H < 1.0 / 256;
}
static unsigned mtl_pf_chmask(MTLPixelFormat pf);
// A sampled view whose channel mapping gives what a read of the tile gives: the format's own channels in place, and those it lacks either as they are or as the 0, 0, 1 a sample fills
// in, which a tile read fills in too (t_feedback checks RG8 on the GPU; an M4 Pro gives 0, 0, 1 for every R and RG format). Splatoon Raiders' RG8 ink map is sampled through (red, green, zero, one)
static int sw_tile(id<MTLTexture> t) {
    MTLTextureSwizzleChannels s = t.swizzle; MTLTextureSwizzle a[4] = {s.red, s.green, s.blue, s.alpha}; unsigned has = mtl_pf_chmask(t.pixelFormat);
    for (int q = 0; q < 4; q++) if (a[q] != (MTLTextureSwizzle)(MTLTextureSwizzleRed + q) && ((has >> q & 1) || a[q] != (q == 3 ? MTLTextureSwizzleOne : MTLTextureSwizzleZero))) return 0;
    return 1;
}
// A projective sample (dmsh_fetch.py 'proj', in.m_X.xy / in.m_X.w) reads this pixel's texel center: X is the vertex shader's clip → screen varying (scr_locn, dmsh_fetch.py screen_varyings),
// nothing between it and the rasterizer (no tessellation or geometry stage), the viewport is the whole W x H target with no swizzle, and the window origin is the upper left (lower left
// flips the viewport). Nothing is read from the draw's vertices: the varying is this fragment's position by construction, up to the interpolation's rounding (the sample
// lands within float precision of the texel center, which the tile read returns exactly)
static int scr_proof(NvProg *pr, int locn, NSUInteger W, NSUInteger H) {
    NvShader *vs = pr->sh[0];
    if (!vs || locn < 0 || locn >= 32 || !(vs->rf.scr_locn >> locn & 1) || pr->sh[2] || pr->sh[3] || pr->sh[4]) return 0;
    if (g_queue_origin_ll || vp_origin_ll()) return 0;
    if (S.vp_sw[0][0] || S.vp_sw[0][1] || S.vp_sw[0][2] || S.vp_sw[0][3]) return 0;
    return !S.has_vp || (S.vp[0][0] == 0 && S.vp[0][1] == 0 && S.vp[0][2] == (float)W && S.vp[0][3] == (float)H);
}
// One draw of the later pass: verify and produce the specialization. Returns 0 = cannot be proven (the caller ends the merged render pass and reopens with the original targets)
// Diagnostic DM_NVN_KEYDUMP=<fragment shader key prefix>[:<count, default 6>[:<frame interval>]]: watch only this class of draws (for real devices; no frame number to guess). The first N matching draws force PASSDUMP's per-binding lines on (K / B / d:
// textures with format / view / channel swizzle, samplers with LOD clamps), plus [kd] lines: vertex attribute formats, each vertex stream (first 4 vertices of per-vertex streams, all instances of per-instance streams) and every value of each uniform buffer of both stages.
// Run the same switch once on the Mac and once on the device and compare item by item to see which input differs on the device (Super Mario 3D World + Bowser's Fury's magenta squares in 1-1: particle 5e4de7561c670fee, iPhone only, not reproducible on the Mac)
static void kd_floats(const char *what, int reg, uint64_t addr, uint64_t size, uint64_t cap) {
    void *mb; uint64_t mo; const uint8_t *base;
    if (!addr || !size) { fprintf(stderr, "[kd]   %s r%d unbound\n", what, reg); return; }
    if (!mtl_addr(addr, 1, &mb, &mo) || !(base = [(__bridge id<MTLBuffer>)mb contents])) { fprintf(stderr, "[kd]   %s r%d addr=%#llx not in a memory pool\n", what, reg, (unsigned long long)addr); return; }
    uint64_t n = MIN(size, cap) / 4; const float *v = (const float *)(base + mo);
    fprintf(stderr, "[kd]   %s r%d addr=%#llx size=%llu%s\n", what, reg, (unsigned long long)addr, (unsigned long long)size, pend_hits(addr, size) ? " (pending writes in this submission)" : "");
    for (uint64_t i = 0; i < n; i += 16) {
        char line[1024]; size_t o = 0;
        for (uint64_t k = i; k < n && k < i + 16 && o < sizeof line - 24; k++) o += snprintf(line + o, sizeof line - o, " %.6g", v[k]);
        fprintf(stderr, "[kd]     +%#06llx%s\n", (unsigned long long)(i * 4), line);
    }
}
static int kd_draw(NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    static char key[24]; static int left = -1, every; static uint64_t last = ~0ull;
    if (left < 0) { left = 0; const char *e = getenv("DM_NVN_KEYDUMP");
        if (e && *e) { size_t n = strcspn(e, ":"); if (n > 23) n = 23; memcpy(key, e, n); key[n] = 0; const char *c = strchr(e, ':'); left = c ? atoi(c + 1) : 6; every = c && strchr(c + 1, ':') ? atoi(strchr(c + 1, ':') + 1) : 0;
            MLOG("DM_NVN_KEYDUMP: fragment shader %s, %d draws logged in detail%s ([kd] / [pass] lines)", key, left, every ? ", at most once every that many frames" : ""); } }
    if (left <= 0 || !pr->sh[1] || strncmp(pr->sh[1]->key, key, strlen(key))) return 0;
    uint64_t fr = atomic_load(&g_cur_frame);
    if (every > 0 && last != ~0ull && fr < last + (uint64_t)every) return 0;   // at most once every `every` frames: samples spread over the session, no need to guess the frame of the scene
    last = fr; left--;
    int count = dw ? dw->count : di->count, inst = dw ? dw->instances : di->instances, first = dw ? dw->first : 0, binst = dw ? dw->base_instance : di->base_instance;
    fprintf(stderr, "[kd] F%llu pass %llu vs=%s fs=%s prim %d vertices %d instances %d first %d base_vertex %d base_instance %d target %s\n", (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass,
            pr->sh[0] ? pr->sh[0]->key : "-", pr->sh[1]->key, dw ? dw->prim : di->prim, count, inst, first, di ? di->base_vertex : 0, binst, R.rt.n && R.rt.color[0] ? "yes" : "no");
    for (int i = 0; i < S.nattr && i < 32; i++) fprintf(stderr, "[kd]   attr %d format %#x offset %u stream %u\n", i, (unsigned)S.attr[i].fmt, (unsigned)S.attr[i].offset, (unsigned)S.attr[i].stream);
    for (int s_ = 0; s_ < S.nstream && s_ < 16; s_++) {
        uint32_t st = S.stream[s_].stride, dv = S.stream[s_].divisor;
        fprintf(stderr, "[kd]   stream %d stride %u divisor %u buffer %#llx size %llu\n", s_, st, dv, (unsigned long long)S.vbuf[s_].address, (unsigned long long)S.vbuf[s_].size);
        if (!S.vbuf[s_].address || !st) continue;
        uint64_t from = (uint64_t)(dv ? binst : (di ? di->base_vertex : first)) * st, n = (uint64_t)st * (dv ? (uint64_t)MIN(inst, 8) : 4);
        if (from < S.vbuf[s_].size) kd_floats("stream", s_, S.vbuf[s_].address + from, MIN(n, S.vbuf[s_].size - from), 512);
    }
    for (int stg = 0; stg < 2; stg++) { NvShader *sh = pr->sh[stg]; if (!sh) continue;
        for (int i = 0; i < sh->rf.nb; i++) if (sh->rf.b[i].kind == NVN_RB_CBUF && sh->rf.b[i].reg < 16) {
            const p_bind_buf *u = &S.ubo[stg][sh->rf.b[i].reg]; kd_floats(stg ? "fragment uniform" : "vertex uniform", sh->rf.b[i].reg, u->addr, u->size, 4096); } }
    return 1;
}
// Diagnostic DM_NVN_KEYSNAP=<fragment shader key prefix>[:<Metal pixel format>[:<count>]]:<dir>: snapshot the bound fragment source textures/images and color attachments of up to count
// (default 1) matching draws as raw files on the replay stream while transient sources are still alive. Format 0 or omitted matches any format; a non-zero format matches draws where
// any bound fragment source or color attachment has that Metal pixel format (e.g. 23 = R16Uint). Each raw file carries the text header "<width> <height> <Metal format> <bytes per row>\n"
// followed by raw level/slice bytes (same header as DM_NVN_SNAPRAW).
enum { KS_MAX_SRC = 16, KS_MAX_SAMP = 16 };
typedef struct { __strong id<MTLTexture> tex; int slot, tid, is_img; uint64_t ser; NSUInteger lv, sl; MTLPixelFormat pf; uint8_t swz[4]; } ks_tex_ent;
typedef struct { int reg, sid; samp_par sp; } ks_samp_ent;
static char g_ks_key[24], g_ks_dir[512]; static size_t g_ks_key_len; static uint32_t g_ks_fmt; static int g_ks_seq;
static ks_tex_ent g_ks_pass_att[8], g_ks_att[8], g_ks_src[KS_MAX_SRC];
static ks_samp_ent g_ks_samp[KS_MAX_SAMP];
static int g_ks_natt, g_ks_nsrc, g_ks_nsamp, g_ks_seq_cur;
static uint64_t g_ks_frame, g_ks_pass;
static void ks_init(void) {
    g_ks_left = 0; g_ks_key[0] = 0; g_ks_key_len = 0; g_ks_fmt = 0; g_ks_dir[0] = 0;
    const char *e = getenv("DM_NVN_KEYSNAP");
    if (!e || !*e) return;
    const char *last = strrchr(e, ':');
    if (!last || last == e || !last[1]) { MLOG("[RED] DM_NVN_KEYSNAP=%s: expected <fs key>[:<fmt>[:<count>]]:<dir>", e); return; }
    strlcpy(g_ks_dir, last + 1, sizeof g_ks_dir);
    char spec[128]; size_t slen = (size_t)(last - e); if (slen >= sizeof spec) slen = sizeof spec - 1;
    memcpy(spec, e, slen); spec[slen] = 0;
    char *c1 = strchr(spec, ':'), *c2 = c1 ? strchr(c1 + 1, ':') : NULL;
    if (c1) *c1 = 0;
    if (c2) *c2 = 0;
    strlcpy(g_ks_key, spec, sizeof g_ks_key); g_ks_key_len = strlen(g_ks_key);
    if (!g_ks_key_len) { MLOG("[RED] DM_NVN_KEYSNAP=%s: empty shader key prefix", e); return; }
    g_ks_fmt = c1 && c1[1] ? (uint32_t)strtoul(c1 + 1, NULL, 0) : 0;
    int cnt = c2 && c2[1] ? atoi(c2 + 1) : 1;
    if (cnt < 1) cnt = 1;
    g_ks_left = cnt;
    MLOG("DM_NVN_KEYSNAP: fragment shader %s, format %u%s, up to %d draw(s) → %s ([keysnap] lines)", g_ks_key, g_ks_fmt, g_ks_fmt ? "" : " (any)", g_ks_left, g_ks_dir);
}
static void ks_clear_draw(void) {
    for (int i = 0; i < g_ks_nsrc; i++) g_ks_src[i].tex = nil;
    for (int i = 0; i < g_ks_natt; i++) g_ks_att[i].tex = nil;
    g_ks_nsrc = 0; g_ks_natt = 0; g_ks_nsamp = 0; g_ks_watch = 0; g_ks_armed = 0;
}
static void ks_pass_clear(void) {
    for (int i = 0; i < g_ks_pass_natt; i++) g_ks_pass_att[i].tex = nil;
    g_ks_pass_natt = 0;
}
static void ks_reset(void) {
    ks_clear_draw(); ks_pass_clear();
    g_ks_left = -1; g_ks_seq = 0; g_ks_key[0] = 0; g_ks_key_len = 0; g_ks_fmt = 0; g_ks_dir[0] = 0;
}
static void ks_note(MTL4RenderPassDescriptor *pd, NSUInteger nc) {
    if (g_ks_left < 0) ks_init();
    ks_pass_clear();
    if (g_ks_left <= 0 || !pd) return;
    for (NSUInteger i = 0; i < nc && i < 8; i++) {
        id<MTLTexture> t = pd.colorAttachments[i].texture; if (!t) continue;
        ks_tex_ent *e = &g_ks_pass_att[g_ks_pass_natt++];
        e->tex = t; e->slot = (int)i; e->tid = -1; e->is_img = 0;
        e->ser = pass_color_serial(i);
        e->lv = pd.colorAttachments[i].level;
        e->sl = t.textureType == MTLTextureType3D ? pd.colorAttachments[i].depthPlane : pd.colorAttachments[i].slice;
        e->pf = t.pixelFormat;
        e->swz[0] = (uint8_t)t.swizzle.red; e->swz[1] = (uint8_t)t.swizzle.green; e->swz[2] = (uint8_t)t.swizzle.blue; e->swz[3] = (uint8_t)t.swizzle.alpha;
    }
}
static void ks_record_tex(id<MTLTexture> t, int reg, int tid, uint64_t ser, int is_img) {
    if (!t || g_ks_nsrc >= KS_MAX_SRC) return;
    ks_tex_ent *e = &g_ks_src[g_ks_nsrc++];
    e->tex = t; e->slot = reg; e->tid = tid; e->is_img = is_img; e->ser = ser; e->lv = 0; e->sl = 0; e->pf = t.pixelFormat;
    e->swz[0] = (uint8_t)t.swizzle.red; e->swz[1] = (uint8_t)t.swizzle.green; e->swz[2] = (uint8_t)t.swizzle.blue; e->swz[3] = (uint8_t)t.swizzle.alpha;
}
static void ks_record_samp(int reg, int sid, const samp_par *sp) {
    if (!sp || g_ks_nsamp >= KS_MAX_SAMP) return;
    g_ks_samp[g_ks_nsamp++] = (ks_samp_ent){.reg = reg, .sid = sid, .sp = *sp};
}
static int ks_begin_draw(NvShader *fs) {
    if (g_ks_left < 0) ks_init();
    if (g_ks_left <= 0 || !fs || strncmp(fs->key, g_ks_key, g_ks_key_len)) return 0;
    ks_clear_draw();
    g_ks_watch = 1;
    return 1;
}
static int ks_check_match(NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    int hit = g_ks_fmt == 0;
    for (int i = 0; !hit && i < g_ks_nsrc; i++) hit = (uint32_t)g_ks_src[i].pf == g_ks_fmt;
    for (int i = 0; !hit && i < g_ks_pass_natt; i++) hit = (uint32_t)g_ks_pass_att[i].pf == g_ks_fmt;
    if (!hit) { ks_clear_draw(); return 0; }
    g_ks_natt = g_ks_pass_natt;
    for (int i = 0; i < g_ks_natt; i++) g_ks_att[i] = g_ks_pass_att[i];
    g_ks_seq_cur = g_ks_seq++;
    g_ks_frame = atomic_load(&g_cur_frame);
    g_ks_pass = g_stat_pass;
    int prim = dw ? dw->prim : di->prim, vc = dw ? dw->count : di->count, inst = dw ? dw->instances : di->instances;
    MLOG("[keysnap] #%d F%llu pass %llu vs=%s fs=%s prim=%d vc=%d inst=%d sc=%lu,%lu,%lu,%lu vp=%g,%g,%g,%g src=%d att=%d",
         g_ks_seq_cur, (unsigned long long)g_ks_frame, (unsigned long long)g_ks_pass,
         pr->sh[0] ? pr->sh[0]->key : "-", pr->sh[1] ? pr->sh[1]->key : "-", prim, vc, inst,
         (unsigned long)g_ed.sc.x, (unsigned long)g_ed.sc.y, (unsigned long)g_ed.sc.width, (unsigned long)g_ed.sc.height,
         S.has_vp ? S.vp[0][0] : 0.0f, S.has_vp ? S.vp[0][1] : 0.0f, S.has_vp ? S.vp[0][2] : 0.0f, S.has_vp ? S.vp[0][3] : 0.0f,
         g_ks_nsrc, g_ks_natt);
    for (int i = 0; i < g_ks_nsamp; i++) {
        const samp_par *sp = &g_ks_samp[i].sp;
        MLOG("[keysnap]   samp reg%d sid=%d mag=%d min=%d wrap=%d,%d,%d lod=%g..%g aniso=%g cmp=%d/%d",
             g_ks_samp[i].reg, g_ks_samp[i].sid, (int)sp->magf, (int)sp->minf, (int)sp->ws, (int)sp->wt, (int)sp->wr,
             sp->lod_min, sp->lod_max, sp->aniso, (int)sp->cmp_mode, (int)sp->cmp_func);
    }
    int first = dw ? dw->first : 0, binst = dw ? dw->base_instance : di->base_instance;
    for (int s_ = 0; s_ < S.nstream && s_ < 16; s_++) {
        uint32_t st = S.stream[s_].stride, dv = S.stream[s_].divisor;
        if (!S.vbuf[s_].address || !st) continue;
        uint64_t from = (uint64_t)(dv ? binst : (di ? di->base_vertex : first)) * st, n = (uint64_t)st * (dv ? (uint64_t)MIN(inst, 8) : 4);
        if (from < S.vbuf[s_].size) kd_floats("stream", s_, S.vbuf[s_].address + from, MIN(n, S.vbuf[s_].size - from), 512);
    }
    g_ks_left--;
    g_ks_armed = 1;
    return 1;
}
static size_t ks_pf_bytes(MTLPixelFormat pf, MTLBlitOption *opt) {
    *opt = MTLBlitOptionNone;
    size_t n = mtl_pf_bytes(pf); if (n) return n;
    if (pf == MTLPixelFormatDepth16Unorm) return 2;
    if (pf == MTLPixelFormatDepth32Float) return 4;
    if (pf == MTLPixelFormatStencil8 || pf == MTLPixelFormatX32_Stencil8) return 1;
    if (pf == MTLPixelFormatDepth32Float_Stencil8) { *opt = MTLBlitOptionDepthFromDepthStencil; return 4; }
    return 0;
}
static void ks_finish(void) {
    g_ks_armed = 0;
    rp_end();
    mkdir(g_ks_dir, 0755);
    typedef struct { char path[1024]; const char *kind; int slot; uint64_t ser; NSUInteger w, h, lv, sl; MTLPixelFormat pf; size_t row, sz; uint8_t swz[4]; } ks_job;
    id<MTLBuffer> jbuf[KS_MAX_SRC + 8];
    ks_job jobs[KS_MAX_SRC + 8]; int nj = 0;
    for (int pass = 0; pass < 2; pass++) {
        ks_tex_ent *arr = pass ? g_ks_att : g_ks_src;
        int n = pass ? g_ks_natt : g_ks_nsrc;
        for (int i = 0; i < n && nj < (int)(sizeof jobs / sizeof jobs[0]); i++) {
            const ks_tex_ent *e = &arr[i];
            const char *kind = pass ? "att" : (e->is_img ? DMSH_KIND_IMG : "src");
            if (!e->tex) continue;
            id<MTLTexture> root = e->tex; NSUInteger lv = e->lv, sl = e->sl;
            while (root.parentTexture) { lv += root.parentRelativeLevel; sl += root.parentRelativeSlice; root = root.parentTexture; }
            if (root.storageMode == MTLStorageModeMemoryless || root.sampleCount > 1 || root.textureType == MTLTextureTypeTextureBuffer || mtl_fmt_block(root.pixelFormat)) {
                MLOG("[keysnap]   %s%d ser=%llu fmt=%lu skipped (storage=%lu samples=%lu type=%lu root_fmt=%lu)", kind, e->slot, (unsigned long long)e->ser, (unsigned long)e->pf,
                     (unsigned long)root.storageMode, (unsigned long)root.sampleCount, (unsigned long)root.textureType, (unsigned long)root.pixelFormat); continue; }
            MTLBlitOption opt = MTLBlitOptionNone, ropt = MTLBlitOptionNone;
            size_t bpp = ks_pf_bytes(e->pf, &opt), rbpp = ks_pf_bytes(root.pixelFormat, &ropt);
            if (!bpp || (e->pf != root.pixelFormat && rbpp != bpp)) {
                MLOG("[keysnap]   %s%d ser=%llu fmt=%lu skipped (unsupported bpp %zu / root fmt %lu)", kind, e->slot, (unsigned long long)e->ser, (unsigned long)e->pf, bpp, (unsigned long)root.pixelFormat); continue; }
            if (opt == MTLBlitOptionNone && ropt != MTLBlitOptionNone) opt = ropt;
            int d3 = root.textureType == MTLTextureType3D;
            NSUInteger max_sl = d3 ? MAX(root.depth >> lv, 1ul) : root.arrayLength * (root.textureType == MTLTextureTypeCube || root.textureType == MTLTextureTypeCubeArray ? 6 : 1);
            if (lv >= root.mipmapLevelCount || sl >= max_sl) {
                MLOG("[keysnap]   %s%d ser=%llu fmt=%lu skipped (lv=%lu/%lu sl=%lu/%lu)", kind, e->slot, (unsigned long long)e->ser, (unsigned long)e->pf,
                     (unsigned long)lv, (unsigned long)root.mipmapLevelCount, (unsigned long)sl, (unsigned long)max_sl); continue; }
            NSUInteger w = MAX(root.width >> lv, 1ul);
            NSUInteger h = (root.textureType == MTLTextureType1D || root.textureType == MTLTextureType1DArray) ? 1 : MAX(root.height >> lv, 1ul);
            size_t row = w * bpp, sz = row * h;
            id<MTLBuffer> buf = [g_dev newBufferWithLength:sz options:MTLResourceStorageModeShared];
            if (!buf) { MLOG("[RED] [keysnap] failed to allocate %zu-byte readback buffer", sz); continue; }
            res_add(buf);
            if (opt != MTLBlitOptionNone)
                enc_b_copy_texture_buffer_opt(blit(), root, d3 ? 0 : sl, lv, MTLOriginMake(0, 0, d3 ? sl : 0), MTLSizeMake(w, h, 1), buf, 0, row, sz, opt);
            else
                enc_b_copy_texture_buffer(blit(), root, d3 ? 0 : sl, lv, MTLOriginMake(0, 0, d3 ? sl : 0), MTLSizeMake(w, h, 1), buf, 0, row, sz);
            ks_job *j = &jobs[nj]; jbuf[nj] = buf; nj++;
            j->kind = kind; j->slot = e->slot; j->ser = e->ser; j->w = w; j->h = h; j->lv = lv; j->sl = sl; j->pf = e->pf; j->row = row; j->sz = sz;
            memcpy(j->swz, e->swz, 4);
            snprintf(j->path, sizeof j->path, "%s/ks%d_F%llu_p%llu_%s%s%d_ser%llu_fmt%lu.raw", g_ks_dir, g_ks_seq_cur, (unsigned long long)g_ks_frame, (unsigned long long)g_ks_pass,
                     kind, pass ? "" : "_r", e->slot, (unsigned long long)e->ser, (unsigned long)e->pf);
        }
    }
    enc_close_blit();
    if (nj > 0) {
        int ok = gpu_read_wait(WS_DIAG);
        for (int i = 0; i < nj; i++) {
            ks_job *j = &jobs[i]; id<MTLBuffer> buf = jbuf[i];
            if (ok) {
                FILE *f = fopen(j->path, "wb");
                if (f) { fprintf(f, "%lu %lu %lu %zu\n", (unsigned long)j->w, (unsigned long)j->h, (unsigned long)j->pf, j->row); fwrite(buf.contents, 1, j->sz, f); fclose(f); }
                const uint8_t *p = (const uint8_t *)buf.contents;
                char hex[64] = ""; size_t ho = 0;
                for (size_t k = 0; k < j->sz && k < 16 && ho < sizeof hex - 4; k++) ho += (size_t)snprintf(hex + ho, sizeof hex - ho, "%s%02x", k ? " " : "", p[k]);
                MLOG("[keysnap]   %s%d ser=%llu fmt=%lu %lux%lu lv=%lu sl=%lu swz=%d%d%d%d → %s%s; first bytes %s",
                     j->kind, j->slot, (unsigned long long)j->ser, (unsigned long)j->pf, (unsigned long)j->w, (unsigned long)j->h, (unsigned long)j->lv, (unsigned long)j->sl,
                     j->swz[0], j->swz[1], j->swz[2], j->swz[3], j->path, f ? "" : " (write failed)", hex);
                res_remove(buf);
            } else {
                defer_obj_release(buf);
            }
            jbuf[i] = nil;
        }
        if (!ok) MLOG("[RED] [keysnap] #%d GPU readback timed out; %d raw file(s) not written", g_ks_seq_cur, nj);
    }
    ks_clear_draw();
}
// Same-pass feedback sampling: a texture view this draw's fragment stage samples includes the level and layer of a color attachment of the current render pass, and the pass writes that attachment
// (agl's post-effect program in Super Mario 3D World + Bowser's Fury, Captain Toad and Super Mario Odyssey writes the tone-mapped RGB10A2 image as an attachment while sampling it). On the Switch the read
// returns the content from before this draw; on Metal, writing and sampling the same attachment within one render pass is undefined: the M4 Pro happens to read correctly, while the A20 Pro and the Apple M6
// now and then read whole 16x16 blocks as (1,0,1), (0,0,0) or (0,1,0) (blocks of the compressed attachment caught while another tile stores them).
// The fix: before such a draw opens its render pass, end the current render pass (the attachment lands in memory), copy that level and layer into a snapshot texture in the replay stream, make this draw
// sample the snapshot; later draws reopen the render pass as usual (loading the attachment). A view over several levels or layers (mip-chain and layer passes) gets what the levels its sampler
// reads need (fb_prepare): a view without the attachment's level, or a snapshot of the whole view; other shapes are reported once.
// Which draws: those that write the sampled attachment (channel mask and fragment output) or follow a draw of the same Metal pass that wrote it; a draw that samples an attachment nothing in its pass has
// written reads it directly, and a later draw of that pass that writes it starts a new pass (on a tiled GPU the earlier reads in other tiles could see these writes). Which snapshot: NVN makes rendering
// visible to texture reads only through nvnCommandBufferBarrier, so a snapshot taken since the game's last barrier (and in this submission) holds everything the game may expect to read; later such
// draws reuse it without ending the pass, unless the pass also read that attachment directly. Breath of the Wild's G-buffer decals write and sample their own targets, about 460 draws a frame outdoors:
// a fresh snapshot for each took the Mac's GPU time from about 4 to 28 ms a frame, reuse until a barrier needs about ten a frame (GPU time within the noise of none).
// A game barrier between such draws makes the next one take a fresh snapshot, and Tears of the Kingdom's shrines set one before each decal (0x12, about 263 a frame): about 284
// snapshots a frame, each a pass end and full-size copies (GitHub #737). A draw that samples the attachment at its own pixel reads the tile instead (fb_tile_plan): no pass end, no copy.
// DM_NVN_FB_SNAP=0 none, all a fresh snapshot for every draw sampling an attachment of its pass (diagnostic); DM_NVN_FB_TILE=0 no tile reads
static int g_fb_mode = -1;   // 0 none, 1 writers with reuse until a barrier, 2 every sampling draw, fresh
static uint64_t g_fb_reuse, g_fb_split;   // draws that reused a snapshot; passes ended before a write to an attachment an earlier draw read
static uint64_t g_fb_pass = UINT64_MAX; static uint32_t g_fb_wmask, g_fb_rmask, g_fb_dread, g_fb_dwrote;   // color slots written and read directly; depth/stencil planes read and written
typedef struct { uint64_t ser, bar, tbar, sub, use, draw; int lv, sl; uint32_t lvm; __strong id<MTLTexture> snap, view; uint32_t vpf; uint8_t vtt, vsw[4];
    const void *root, *src, *heap; uint64_t sp_gen; int inc, dfull, nr; uint32_t r[16][4]; } fb_cache_t;   // use: when it was last taken or reused (g_fbc_use); draw: the draw it was last handed to (g_draw_seq); lvm: the levels copied into it (fb_prepare's range snapshots); view/vpf/vtt/vsw: cached single-level view of snap (fb_depth_view); root: root MTLTexture backing the snapshot (valid within e->sub for cross-alias lookup/invalidation); src/heap/sp_gen/inc/dfull/nr/r: incremental bounded depth snapshot state (DM_NVN_FB_DEPTH_RECT)
enum { FB_CACHE_MAX = 16 };
static fb_cache_t g_fbc[FB_CACHE_MAX]; static uint64_t g_fbc_use;
static int fb_mode(void) {
    if (g_fb_mode < 0) { const char *e = getenv("DM_NVN_FB_SNAP"); g_fb_mode = e && !strcmp(e, "0") ? 0 : e && !strcmp(e, "all") ? 2 : 1;
        if (g_fb_mode != 1) MLOG("same-pass feedback sampling snapshot: %s (DM_NVN_FB_SNAP)", g_fb_mode ? "a fresh one for every draw sampling an attachment of its pass" : "off"); }
    return g_fb_mode;
}
static inline void fb_pass_sync(void) { uint64_t p = g_stat_pass + !g_enc; if (p != g_fb_pass) { g_fb_pass = p; g_fb_wmask = g_fb_rmask = g_fb_dread = g_fb_dwrote = 0; g_fb_dread_pool = 0; } }
static void fb_ds_note_write(uint32_t planes) { fb_pass_sync(); g_fb_dwrote |= planes; }
static void fb_ds_before_write(uint32_t planes) {
    if (g_enc && (planes & g_fb_dread)) {
        g_fb_split++; g_fb_split_pool += g_fb_dread_pool; rp_end(); fb_pass_sync();
    }
}
// A snapshot's shape: a single-level 2D texture for a view of the attachment's level alone, else the sampled view's type, size of its base level, layers and levels (fb_prepare)
typedef struct { MTLPixelFormat pf; MTLTextureType type; NSUInteger w, h, arr, nl; } fb_shape_t;
static inline int fb_shape(const fb_cache_t *e, const fb_shape_t *k) {
    return e->snap && e->snap.pixelFormat == k->pf && e->snap.textureType == k->type && e->snap.width == k->w && e->snap.height == k->h && e->snap.arrayLength == k->arr && e->snap.mipmapLevelCount == k->nl;
}
// A later draw may still reuse it: texture-sampled snapshots (NVN_RB_TEX / NVN_RB_TEXU) live until a texture-cache-invalidating barrier (g_fb_tex_bar), so INVALIDATE_SHADER (0x20)
// without INVALIDATE_TEXTURE (0x10) keeps them in both depth-only and colour passes (Link's Awakening has 0x20 before each cut-grass emitter's dispatch inside its shadow pass, which
// made about four copies of 20 MB a frame, each with a pass end). Shader-image snapshots (NVN_RB_IMG, sh_cache = 1) also end on INVALIDATE_SHADER (g_fb_bar).
static inline int fb_live(const fb_cache_t *e, int sh_cache) { return e->ser && e->tbar == g_fb_tex_bar && (!sh_cache || e->bar == g_fb_bar) && e->sub == g_sub_serial; }
// The snapshot of an attachment's level and layer: the cached one (valid: *fresh = 0) or a texture to copy into (*fresh = 1; the entry is then valid from this barrier and submission on).
// A new key takes an entry whose texture already has its format and size, one no later draw can reuse first, else the least recently used. Taking the entries in turn made a texture for
// nearly every snapshot when a frame snapshots several sizes: Tears of the Kingdom's 4-5 a frame (1600x896 down to 400x224) each made one, 4-6 GB of textures every 300 frames on the Mac
// and a residency commit for each texture added and each removed (GitHub #931). The callers copy after rp_flush, not only after the open pass ends: a clear with no draw after it waits
// to be the load action of the pass this draw opens (R.clear_c / clear_d), so a copy taken before it held what the attachment had before the clear, which a game sees only up to its clear
// (a clear, a barrier, then a draw that samples and writes the target; from issue #1932's patch).
// An entry handed to the current draw is never taken for another key of that draw: its snapshot is bound already, and a copy into it would replace what the earlier binding reads. With
// every entry live, a draw sampling two attachments of one format and size found the first one's entry the only one of that shape and copied the second over it (PR #813). A draw binds
// at most FB_SUB_MAX substitutions (g_fb_n), and FB_CACHE_MAX snapshot entries are sized to match so all attachments of a pass can be snapshotted simultaneously (the red line below)
// Walk a view chain to its root MTLTexture, accumulating level and slice offsets (for sRGB/linear twins and mip-prefix views).
static inline id<MTLTexture> fb_mtl_root_off(__unsafe_unretained id<MTLTexture> t, NSUInteger *lv_out, NSUInteger *sl_out) {
    NSUInteger tl = 0, ts = 0;
    while (t && t.parentTexture) { tl += t.parentRelativeLevel; ts += t.parentRelativeSlice; t = t.parentTexture; }
    if (lv_out) *lv_out = tl;
    if (sl_out) *sl_out = ts;
    return t;
}
static inline id<MTLTexture> fb_mtl_root(__unsafe_unretained id<MTLTexture> t) { return fb_mtl_root_off(t, NULL, NULL); }
// Root MTLTexture backing a serial, borrowed from the owner (NULL if none or NvPkg).
static inline const void *fb_ser_root(uint64_t ser) {
    if (!ser) return NULL;
    id o = (__bridge id)own_peek_ref(ser);
    if (!o || ![o conformsToProtocol:@protocol(MTLTexture)]) return NULL;
    return (__bridge const void *)fb_mtl_root((id<MTLTexture>)o);
}
// Root MTLTexture backing an attachment tex_t, resolved on demand only when an alias candidate shares its {pool, off}.
static const void *fb_rt_root(const tex_t *rt, const void **cache) {
    if (*cache) return *cache;
    if (!rt) return NULL;
    const void *r = fb_ser_root(rt->serial);
    if (!r) {
        id<MTLTexture> mt = tex_mtl_replay(rt);
        r = (__bridge const void *)fb_mtl_root(mt);
    }
    *cache = r;
    return r;
}
// Whether registered texture tid (whose serial != rt->serial, already filtered by tid_loc(tid) == tex_loc_tag(rt)) shares rt's root MTLTexture (own_alias, sRGB/linear twin, or mip-prefix view).
static int fb_tid_aliases_rt_locked(int tid, const tex_t *rt, const void **rt_root_cache) {
    const void *rroot = fb_rt_root(rt, rt_root_cache);
    if (!rroot) return 0;
    void *tv = NULL;
    if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone) tex_fast_rid(tid, &tv);
    id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
    return t && (__bridge const void *)fb_mtl_root(t) == rroot;
}
static int fb_tid_aliases_rt(int tid, const tex_t *rt, const void **rt_root_cache) {
    const void *rroot = fb_rt_root(rt, rt_root_cache);
    if (!rroot) return 0;
    os_unfair_lock_lock(&g_rmu);
    void *tv = NULL;
    if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone) tex_fast_rid(tid, &tv);
    id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
    os_unfair_lock_unlock(&g_rmu);
    return t && (__bridge const void *)fb_mtl_root(t) == rroot;
}
static fb_cache_t *fb_snap_live(uint64_t ser, const void *root, int lv, int sl, const fb_shape_t *k) {
    for (int i = 0; i < FB_CACHE_MAX; i++) {
        fb_cache_t *e = &g_fbc[i];
        if (e->snap && (e->ser == ser || (root && e->sub == g_sub_serial && e->root == root)) && e->lv == lv && e->sl == sl && fb_live(e, 0) && fb_shape(e, k)) {
            e->use = ++g_fbc_use; e->draw = g_draw_seq; return e;
        }
    }
    return NULL;
}
static uint64_t g_fb_dsplit_ser, g_fb_dsplit_bar, g_fb_dsplit_sub;   // last (depth serial, texture barrier, submission) where fb_depth_rule ended a pass for a read-only draw
static const void *g_fb_dsplit_root;
static void fb_snap_invalidate(uint64_t ser) {
    if (!ser) return;
    if (g_fb_dsplit_ser == ser) { g_fb_dsplit_ser = 0; g_fb_dsplit_root = NULL; }
    int any_live = g_fb_dsplit_ser != 0 && g_fb_dsplit_sub == g_sub_serial && g_fb_dsplit_root != NULL;
    for (int i = 0; i < FB_CACHE_MAX; i++) {
        if (g_fbc[i].ser == ser) { g_fbc[i].bar = ~0ull; g_fbc[i].tbar = ~0ull; }
        else if (g_fbc[i].ser && g_fbc[i].tbar != ~0ull && g_fbc[i].sub == g_sub_serial && g_fbc[i].root) any_live = 1;
    }
    if (!any_live) return;
    const void *root = fb_ser_root(ser);
    if (!root) return;
    for (int i = 0; i < FB_CACHE_MAX; i++) if (g_fbc[i].sub == g_sub_serial && g_fbc[i].root == root) { g_fbc[i].bar = ~0ull; g_fbc[i].tbar = ~0ull; }
    if (g_fb_dsplit_sub == g_sub_serial && g_fb_dsplit_root == root) { g_fb_dsplit_ser = 0; g_fb_dsplit_root = NULL; }
}
static fb_cache_t *fb_snap_shape(uint64_t ser, const void *root, int lv, int sl, const fb_shape_t *k, int force, int sh_cache, int *fresh) {
    fb_cache_t *e = NULL;
    for (int i = 0; i < FB_CACHE_MAX; i++) if (g_fbc[i].snap && (g_fbc[i].ser == ser || (root && g_fbc[i].sub == g_sub_serial && g_fbc[i].root == root)) && g_fbc[i].lv == lv && g_fbc[i].sl == sl) {
        if (fb_shape(&g_fbc[i], k) && fb_live(&g_fbc[i], sh_cache)) { e = &g_fbc[i]; break; }
        if (!e && g_fbc[i].draw != g_draw_seq) e = &g_fbc[i];
    }
    if (e && !fb_shape(e, k)) { e->ser = 0; e->root = NULL; e = NULL; }   // the attachment was made again in another format or size, or the view's shape changed: its snapshot is no longer this key's
    if (e && (!force || e->draw == g_draw_seq) && fb_live(e, sh_cache)) { e->use = ++g_fbc_use; e->draw = g_draw_seq; *fresh = 0; return e; }
    if (!e) {   // by rank: same shape and not live, not live, same shape (every entry live), least recently used within a rank; none this draw holds
        int best = 1 << 30;
        for (int i = 0; i < FB_CACHE_MAX; i++) { fb_cache_t *c = &g_fbc[i]; if (c->draw && c->draw == g_draw_seq) continue;
            int r = fb_live(c, 0) ? (fb_shape(c, k) ? 2 : 3) : fb_shape(c, k) ? 0 : 1;
            if (r < best || (r == best && c->use < e->use)) { best = r; e = c; } }
        if (!e) { RED_ONCE(170, "same-pass feedback sampling: every snapshot entry is held by this draw; the attachment is read as it is"); return NULL; }
        if (e->snap && !fb_shape(e, k)) { if (e->view) { defer_obj_unref(e->view); e->view = nil; } defer_obj_release(e->snap); e->snap = nil; }
    }
    if (!e->snap) { MTLTextureDescriptor *d = [MTLTextureDescriptor new];
        d.textureType = k->type; d.pixelFormat = k->pf; d.width = k->w; d.height = k->h; d.arrayLength = k->arr; d.mipmapLevelCount = k->nl;
        d.usage = MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView; d.storageMode = MTLStorageModePrivate;
        e->snap = rh_place(d); if (!e->snap) e->snap = [g_dev newTextureWithDescriptor:d];   // recycled memory: a resized attachment's snapshot takes the heap of an earlier size's
        if (!e->snap) { e->ser = 0; e->root = NULL; return NULL; } res_add(e->snap); }   // full queue barriers separate a copy from the draws that read the earlier content
    e->ser = ser; e->root = root; e->lv = lv; e->sl = sl; e->bar = g_fb_bar; e->tbar = g_fb_tex_bar; e->sub = g_sub_serial; e->use = ++g_fbc_use; e->draw = g_draw_seq; e->lvm = 0; e->src = NULL; e->heap = NULL; e->sp_gen = 0; e->inc = 0; e->dfull = 0; e->nr = 0; *fresh = 1; return e;
}
// The attachment's level and layer alone, which the caller copies when it is fresh
static fb_cache_t *fb_snap(uint64_t ser, int lv, int sl, MTLPixelFormat pf, NSUInteger w, NSUInteger h, int force, int *fresh) {
    fb_shape_t k = {pf, MTLTextureType2D, w, h, 1, 1}; fb_cache_t *e = fb_snap_shape(ser, NULL, lv, sl, &k, force, 0, fresh);
    if (e && *fresh) e->lvm = 1;
    return e;
}
