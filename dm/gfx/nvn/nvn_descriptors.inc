// Texture/sampler descriptor registry, view caches, draw state, and vertex buffer binding (included by nvn_mtl.m).
// ---------- Descriptor pool: texture ID / sampler ID → object ----------
// At registration the whole texture object is snapshotted (NVN semantics: the descriptor has been written into the pool); view: the MTLTexture for that ID (a view or the base texture, held via CFBridgingRetain) and the serial-table / guest-write generations at the time it was obtained.
// Hot fields read/written by tex_fast, tex_fast_rid_meta, treg_fam_valid, and tu_pass come first so they sit contiguously within a single 128-byte cache line.
typedef struct { int ok, view_pkg; void *view, *view_fam; const void *view_span; uint64_t view_rid, view_fam_wh, view_ser, view_dirty, view_rgen; uint32_t view_pf, used; uint8_t view_tt, view_nl, view_sw;
                 tex_t t; view_t v; int has_v; void *view_tbuf_root; uint64_t view_tbuf_ser, view_id, view_stamp;   // view_pkg: CPU-written (packaged); only those depend on guest writes (view_rgen for single-range view_span, else view_dirty); view_pf / view_tt / view_nl / view_fam / view_fam_wh: immutable pixelFormat / textureType / mipmapLevelCount / compressed NvImageHeap owner (retained via view) and effective geometry of view; view_tbuf_root / view_tbuf_ser: root MTLTexture and serial counted in own_treg_hold_serial for NVN_TEXTURE_TARGET_BUFFER
                 void *palt[5], *palt_of[5]; uint64_t palt_rid[5];   // Four layered views (pool_lk) and the sampled buffer's float view. Pool snapshots can keep all of them at once.
                 void *alt, *alt_of; uint64_t alt_rid; uint8_t alt_type;   // alt: compatible view used when the shader's declared type differs from view (tex_fit), alt_of = the view it was built from
                 void *im, *im_of; uint64_t im_rid;                       // im: the view an image slot reads in the shader's pixel class (img_fit), im_of = the view it was built from
                 void *rows, *rows_of; uint64_t rows_rid; uint32_t rows_lead, rows_w, rows_pf; uint8_t rows_dpf, rows_biased, rows_tt;   // rows: retained cache of tbuf_as_2d's persistent 2D-row view (dropped on treg_drop_views; valid while rows_of == tv)
                 int prev, next, pool_prev, pool_next, retired, gone; uint64_t transient_sub; uint8_t tt1, sp, evicted, in_transient, in_pool;   // prev / next: descriptor index + 1, by texture serial; pool_prev / pool_next: descriptor index + 1, by memory pool (g_treg_pool); gone: its memory pool was finalized (treg_finalize_pool); sp: in g_treg_sp; evicted: idle package freed (pkg_evict_idle); in_transient: tracked in g_treg_transient; in_pool: linked in g_treg_pool
                 void *stand; uint64_t stand_rid, stand_sum, reg_frame; uint8_t stand_tt1, stand_no, sampled_pkg;
                 uint32_t sampled_pkg_pos, sampled_pkg_aux_pos; uintptr_t sampled_pkg_lo, sampled_pkg_hi; uint64_t used_sub; } treg_t;   // stand: what its pool table entries hold while its texture is not made (pool_stand; retained), stand_tt1 its texture type + 1, stand_no: it can have none (STAND_NO), or none until a mapping notes its pages (STAND_WAIT); reg_frame: the frame of the registration; used_sub: g_sub_serial of last direct non-walk bind (for retired ghost LRU refresh)
_Static_assert(offsetof(treg_t, view_sw) + sizeof(((treg_t *)0)->view_sw) <= 128, "treg_t hot lookup fields fit within one 128-byte cache line");
enum { STAND_NO = 1, STAND_WAIT = 2 };   // treg_t.stand_no: no stand-in while the registration stands; none until a mapping over its pages notes it (treg_sparse_notes)
static treg_t *g_treg; static int g_ntreg;
static uint64_t *g_treg_occ; static int g_ntreg_occ;   // 1-bit occupancy map mirroring g_treg[id].ok (under g_rmu), so mtl_unreg_tex_range skips empty pool slots without striding across treg_t
static nvn_hmap g_treg_serial = {.klen = 8};   // serial → first registered descriptor index + 1; mutated under g_rmu + g_treg_ser_lk (readers holding either lock are excluded from writers)
static nvn_hmap g_treg_pool = {.klen = 8};     // pool → first registered descriptor index + 1; under g_rmu, so treg_finalize_pool avoids scanning all g_ntreg slots
static int treg_serial_held(uint64_t serial) { return nvn_hm_get(&g_treg_serial, &serial) != NULL; }   // a pool ID registers it; caller holds g_rmu or g_treg_ser_lk
// Texture ID views are valid for an epoch (view_ser), not for every serial table change: ser_sync takes the notes (own_note) and sends only the IDs registered with a noted serial
// down the slow path; a change without a note starts a new epoch, which sends them all (what every g_ser_gen bump did before). A battle map in Fire Emblem: Fortune's Weave changes a
// few serials a frame (the per-stage program ring in bind_stages among them), and each change made the next pool walk (pool_gpu) resolve all ~5,000 IDs again, 2 ms a frame.
// A sparse mapping that changes a texture's pages is a note too (treg_sparse_notes). Under g_rmu
static uint64_t g_treg_ep = 1, g_ser_synced = 1;
static void treg_drop_views(treg_t *r);
static void treg_drop_transient_all(int force);
static void pool_seen_clear(int id_);
static int alias_shared(const tex_t *t);
// A retired descriptor is owner-held while its serial lives in g_by_serial/g_ghost/g_tex_pins, or (for buffer textures, which stay in g_alias without g_ghost) while g_alias still holds its view.
static int treg_retired_owned(const tex_t *t) {
    return (t->serial && own_peek_ref(t->serial) != NULL) || (t->d.target == NVN_TEXTURE_TARGET_BUFFER && alias_shared(t));
}
static void ser_sync(void) {
    uint64_t sg = atomic_load(&g_ser_gen);
    int ok = sg - g_ser_synced <= SER_LOG;
    for (uint64_t g = g_ser_synced + 1; ok && g <= sg; g++) {
        uint64_t serial = 0; uint8_t flags = 0;
        if (!own_note_info_at(g, &serial, &flags)) { ok = 0; break; }
        if (!serial) continue;
        int evicted = -1;
        for (int k = (int)(uintptr_t)nvn_hm_get(&g_treg_serial, &serial); k; k = g_treg[k - 1].next) {
            treg_t *r = &g_treg[k - 1];
            r->view_ser = 0;
            if (r->retired && (r->view || (flags & OWN_NOTE_GHOST_EVICT))) {
                if (evicted < 0) evicted = own_peek_ref(serial) == NULL;
                if (evicted) {
                    if (r->view) { treg_drop_views(r); r->transient_sub = 0; }
                    if ((flags & OWN_NOTE_GHOST_EVICT) && !(r->t.d.target == NVN_TEXTURE_TARGET_BUFFER && alias_shared(&r->t))) { r->evicted = 1; pool_seen_clear(k - 1); }
                }
            }
        }
    }
    if (!ok) { g_treg_ep++; treg_drop_transient_all(1); }
    g_ser_synced = sg;
}
static inline uint64_t treg_ep(void) { if (g_ser_gen != g_ser_synced) ser_sync(); return g_treg_ep; }
// A sampled pool can keep a resource ID across CPU writes to its backing storage. Note the
// written textures at the next submission, as for sparse mappings, so pool_walk re-resolves
// those IDs and patches a new table while earlier submissions keep theirs.
// Indexed by 256 KB address cells (SPKG_CELL_SHIFT) so submissions with a few dirtied host pages
// check only the sampled packaged textures overlapping those pages instead of scanning all live IDs.
enum { SPKG_CELL_SHIFT = 18, SPKG_MAX_CELLS = 64 };   // 256 KB cells; textures > 16 MB live in g_sampled_pkg_large
typedef struct { int *ids; uint32_t n, cap; } spkg_cell;
static int *g_sampled_pkg_ids, *g_sampled_pkg_nospan, *g_sampled_pkg_large;
static size_t g_sampled_pkg_n, g_sampled_pkg_cap;
static size_t g_sampled_pkg_nospan_n, g_sampled_pkg_nospan_cap;
static size_t g_sampled_pkg_large_n, g_sampled_pkg_large_cap;
static _Atomic size_t g_sampled_pkg_live, g_sampled_pkg_nospan_live;
static nvn_hmap g_sampled_pkg_cells = {.klen = 8};   // (addr >> SPKG_CELL_SHIFT) -> spkg_cell *, under g_rmu
static int treg_sampled_pkg(const treg_t *r) {
    return r->ok && !r->gone && r->view && r->view_pkg && r->t.serial && (!r->t.pool || !nvn_sparse_pool(r->t.pool));
}
static void spkg_cell_add(uint64_t cell, int tid) {   // caller holds g_rmu
    spkg_cell *c = nvn_hm_get(&g_sampled_pkg_cells, &cell);
    if (!c) { c = calloc(1, sizeof *c); if (!c) MDIE("sampled pool texture cell allocation failed"); nvn_hm_put(&g_sampled_pkg_cells, &cell, c); }
    if (c->n == c->cap) { c->cap = c->cap ? c->cap * 2 : 4; c->ids = realloc_or_die(c->ids, c->cap * sizeof *c->ids, "sampled pool texture cell"); }
    c->ids[c->n++] = tid;
}
static void spkg_cell_del(uint64_t cell, int tid) {   // caller holds g_rmu
    spkg_cell *c = nvn_hm_get(&g_sampled_pkg_cells, &cell);
    if (!c) return;
    for (uint32_t i = 0; i < c->n; i++) if (c->ids[i] == tid) {
        c->ids[i] = c->ids[--c->n];
        if (!c->n) { nvn_hm_del(&g_sampled_pkg_cells, &cell); free(c->ids); free(c); }
        return;
    }
}
static void treg_sampled_pkg_del(int tid) {   // caller holds g_rmu
    treg_t *r = &g_treg[tid];
    uint8_t mode = r->sampled_pkg;
    if (!mode) return;
    uint32_t pos = r->sampled_pkg_pos;
    if (pos < g_sampled_pkg_n && g_sampled_pkg_ids[pos] == tid) {
        int last = g_sampled_pkg_ids[--g_sampled_pkg_n];
        if (pos < g_sampled_pkg_n) { g_sampled_pkg_ids[pos] = last; g_treg[last].sampled_pkg_pos = pos; }
    }
    if (mode == 1) {
        uint64_t c0 = (uint64_t)(r->sampled_pkg_lo >> SPKG_CELL_SHIFT), c1 = (uint64_t)((r->sampled_pkg_hi - 1) >> SPKG_CELL_SHIFT);
        for (uint64_t c = c0; c <= c1; c++) spkg_cell_del(c, tid);
    } else if (mode == 2) {
        uint32_t ap = r->sampled_pkg_aux_pos;
        if (ap < g_sampled_pkg_nospan_n && g_sampled_pkg_nospan[ap] == tid) {
            int last = g_sampled_pkg_nospan[--g_sampled_pkg_nospan_n];
            if (ap < g_sampled_pkg_nospan_n) { g_sampled_pkg_nospan[ap] = last; g_treg[last].sampled_pkg_aux_pos = ap; }
        }
    } else if (mode == 3) {
        uint32_t ap = r->sampled_pkg_aux_pos;
        if (ap < g_sampled_pkg_large_n && g_sampled_pkg_large[ap] == tid) {
            int last = g_sampled_pkg_large[--g_sampled_pkg_large_n];
            if (ap < g_sampled_pkg_large_n) { g_sampled_pkg_large[ap] = last; g_treg[last].sampled_pkg_aux_pos = ap; }
        }
    }
    r->sampled_pkg = 0;
    atomic_store_explicit(&g_sampled_pkg_live, g_sampled_pkg_n, memory_order_release);
    atomic_store_explicit(&g_sampled_pkg_nospan_live, g_sampled_pkg_nospan_n, memory_order_release);
}
static void treg_sampled_pkg_add(int tid) {   // caller holds g_rmu on the submit thread
    treg_t *r = &g_treg[tid];
    if (!treg_sampled_pkg(r)) { if (r->sampled_pkg) treg_sampled_pkg_del(tid); return; }
    uintptr_t lo = (uintptr_t)r->t.mem, hi = r->t.mem && r->t.L.size ? lo + r->t.L.size : lo;
    uint8_t want = 1;
    if (!r->view_span || hi <= lo) want = 2;
    else {
        uint64_t c0 = (uint64_t)(lo >> SPKG_CELL_SHIFT), c1 = (uint64_t)((hi - 1) >> SPKG_CELL_SHIFT);
        if (c1 - c0 + 1 > SPKG_MAX_CELLS) want = 3;
    }
    if (r->sampled_pkg) {
        if (r->sampled_pkg == want && (want != 1 || (r->sampled_pkg_lo == lo && r->sampled_pkg_hi == hi))) return;
        treg_sampled_pkg_del(tid);
    }
    if (g_sampled_pkg_n == g_sampled_pkg_cap) {
        g_sampled_pkg_cap = g_sampled_pkg_cap ? 2 * g_sampled_pkg_cap : 256;
        g_sampled_pkg_ids = realloc_or_die(g_sampled_pkg_ids, g_sampled_pkg_cap * sizeof *g_sampled_pkg_ids, "sampled pool texture IDs");
    }
    r->sampled_pkg_pos = (uint32_t)g_sampled_pkg_n;
    g_sampled_pkg_ids[g_sampled_pkg_n++] = tid;
    r->sampled_pkg_lo = lo; r->sampled_pkg_hi = hi;
    if (want == 1) {
        uint64_t c0 = (uint64_t)(lo >> SPKG_CELL_SHIFT), c1 = (uint64_t)((hi - 1) >> SPKG_CELL_SHIFT);
        for (uint64_t c = c0; c <= c1; c++) spkg_cell_add(c, tid);
    } else if (want == 2) {
        if (g_sampled_pkg_nospan_n == g_sampled_pkg_nospan_cap) {
            g_sampled_pkg_nospan_cap = g_sampled_pkg_nospan_cap ? 2 * g_sampled_pkg_nospan_cap : 32;
            g_sampled_pkg_nospan = realloc_or_die(g_sampled_pkg_nospan, g_sampled_pkg_nospan_cap * sizeof *g_sampled_pkg_nospan, "sampled pool untracked IDs");
        }
        r->sampled_pkg_aux_pos = (uint32_t)g_sampled_pkg_nospan_n;
        g_sampled_pkg_nospan[g_sampled_pkg_nospan_n++] = tid;
    } else {
        if (g_sampled_pkg_large_n == g_sampled_pkg_large_cap) {
            g_sampled_pkg_large_cap = g_sampled_pkg_large_cap ? 2 * g_sampled_pkg_large_cap : 32;
            g_sampled_pkg_large = realloc_or_die(g_sampled_pkg_large, g_sampled_pkg_large_cap * sizeof *g_sampled_pkg_large, "sampled pool large IDs");
        }
        r->sampled_pkg_aux_pos = (uint32_t)g_sampled_pkg_large_n;
        g_sampled_pkg_large[g_sampled_pkg_large_n++] = tid;
    }
    r->sampled_pkg = want;
    atomic_store_explicit(&g_sampled_pkg_live, g_sampled_pkg_n, memory_order_release);
    atomic_store_explicit(&g_sampled_pkg_nospan_live, g_sampled_pkg_nospan_n, memory_order_release);
}
static int spkg_pg_cmp(const void *a, const void *b) {
    uintptr_t x = *(const uintptr_t *)a, y = *(const uintptr_t *)b;
    return (x > y) - (x < y);
}
static void treg_sampled_pkg_notes(int force_full) {
    static uint64_t checked_dirty, dlog_cur, add_cur;
    if (!atomic_load_explicit(&g_sampled_pkg_live, memory_order_acquire)) return;
    uint64_t dirty = nvn_dirty_now();
    if (!force_full && checked_dirty == dirty && nvn_dirty_log_now() == dlog_cur) return;
    checked_dirty = dirty;
    enum { DLOG_BATCH = 512, ADD_BATCH = 64, ADD_CELL_MAX = 256 };
    uintptr_t pgs[DLOG_BATCH], add_rngs[ADD_BATCH][2];
    int npg = nvn_dirty_log_take(&dlog_cur, pgs, DLOG_BATCH);
    int nadd = nvn_dirty_add_take(&add_cur, add_rngs, ADD_BATCH);
    int full = force_full || npg < 0 || nadd < 0;
    if (!full && !npg && !nadd && !atomic_load_explicit(&g_sampled_pkg_nospan_live, memory_order_acquire)) return;
    os_unfair_lock_lock(&g_rmu);
    if (full) {
        for (size_t i = 0; i < g_sampled_pkg_n; ) {
            int tid = g_sampled_pkg_ids[i];
            treg_t *r = &g_treg[tid];
            if (!treg_sampled_pkg(r)) { treg_sampled_pkg_del(tid); continue; }
            if (!r->view_span || nvn_dirty_since_span(r->view_span, r->t.mem, r->t.L.size, r->view_stamp)) own_note(r->t.serial);
            i++;
        }
    } else {
        for (size_t i = 0; i < g_sampled_pkg_nospan_n; ) {
            int tid = g_sampled_pkg_nospan[i];
            treg_t *r = &g_treg[tid];
            if (!treg_sampled_pkg(r)) { treg_sampled_pkg_del(tid); continue; }
            own_note(r->t.serial);
            i++;
        }
        if (npg > 0) {
            if (npg > 1) qsort(pgs, (size_t)npg, sizeof pgs[0], spkg_pg_cmp);
            int u = 0;
            for (int k = 0; k < npg; k++) if (!u || pgs[k] != pgs[u - 1]) pgs[u++] = pgs[k];
            uintptr_t host_pg = (uintptr_t)getpagesize();
            for (size_t i = 0; i < g_sampled_pkg_large_n; ) {
                int tid = g_sampled_pkg_large[i];
                treg_t *r = &g_treg[tid];
                if (!treg_sampled_pkg(r)) { treg_sampled_pkg_del(tid); continue; }
                uintptr_t lo = (uintptr_t)r->t.mem, hi = lo + r->t.L.size;
                int a = 0, b = u;
                while (a < b) { int m = (a + b) / 2; if (pgs[m] + host_pg <= lo) a = m + 1; else b = m; }
                if (a < u && pgs[a] < hi && (!r->view_span || nvn_dirty_since_span(r->view_span, r->t.mem, r->t.L.size, r->view_stamp))) own_note(r->t.serial);
                i++;
            }
            for (int p0 = 0; p0 < u; ) {
                uint64_t cell = (uint64_t)(pgs[p0] >> SPKG_CELL_SHIFT);
                int p1 = p0 + 1;
                while (p1 < u && (uint64_t)(pgs[p1] >> SPKG_CELL_SHIFT) == cell) p1++;
                spkg_cell *c = nvn_hm_get(&g_sampled_pkg_cells, &cell);
                if (c) {
                    for (uint32_t j = 0; j < c->n; ) {
                        int tid = c->ids[j];
                        treg_t *r = &g_treg[tid];
                        if (!treg_sampled_pkg(r)) {
                            int last = c->n == 1;
                            treg_sampled_pkg_del(tid);
                            if (last) break;
                            continue;
                        }
                        uintptr_t lo = (uintptr_t)r->t.mem, hi = lo + r->t.L.size;
                        int hit = 0;
                        for (int k = p0; k < p1; k++) if (pgs[k] < hi && pgs[k] + host_pg > lo) { hit = 1; break; }
                        if (hit && (!r->view_span || nvn_dirty_since_span(r->view_span, r->t.mem, r->t.L.size, r->view_stamp))) own_note(r->t.serial);
                        j++;
                    }
                }
                p0 = p1;
            }
        }
        for (int ai = 0; ai < nadd; ai++) {
            uintptr_t alo = add_rngs[ai][0], ahi = add_rngs[ai][1];
            if (ahi <= alo) continue;
            uint64_t c0 = (uint64_t)(alo >> SPKG_CELL_SHIFT), c1 = (uint64_t)((ahi - 1) >> SPKG_CELL_SHIFT);
            if (c1 - c0 + 1 <= ADD_CELL_MAX) {
                for (size_t i = 0; i < g_sampled_pkg_large_n; ) {
                    int tid = g_sampled_pkg_large[i];
                    treg_t *r = &g_treg[tid];
                    if (!treg_sampled_pkg(r)) { treg_sampled_pkg_del(tid); continue; }
                    if (r->sampled_pkg_lo < ahi && r->sampled_pkg_hi > alo &&
                        (!r->view_span || nvn_dirty_since_span(r->view_span, r->t.mem, r->t.L.size, r->view_stamp))) own_note(r->t.serial);
                    i++;
                }
                for (uint64_t cell = c0; cell <= c1; cell++) {
                    spkg_cell *c = nvn_hm_get(&g_sampled_pkg_cells, &cell);
                    if (!c) continue;
                    for (uint32_t j = 0; j < c->n; ) {
                        int tid = c->ids[j];
                        treg_t *r = &g_treg[tid];
                        if (!treg_sampled_pkg(r)) {
                            int last = c->n == 1;
                            treg_sampled_pkg_del(tid);
                            if (last) break;
                            continue;
                        }
                        if (r->sampled_pkg_lo < ahi && r->sampled_pkg_hi > alo &&
                            (!r->view_span || nvn_dirty_since_span(r->view_span, r->t.mem, r->t.L.size, r->view_stamp))) own_note(r->t.serial);
                        j++;
                    }
                }
            } else {
                for (size_t i = 0; i < g_sampled_pkg_n; ) {
                    int tid = g_sampled_pkg_ids[i];
                    treg_t *r = &g_treg[tid];
                    if (!treg_sampled_pkg(r)) { treg_sampled_pkg_del(tid); continue; }
                    if (r->sampled_pkg_lo < ahi && r->sampled_pkg_hi > alo &&
                        (!r->view_span || nvn_dirty_since_span(r->view_span, r->t.mem, r->t.L.size, r->view_stamp))) own_note(r->t.serial);
                    i++;
                }
            }
        }
    }
    os_unfair_lock_unlock(&g_rmu);
}
// Sparse mappings as serial notes. A mapping request changes what a texture of a sparse pool reads (its page table, nvn_sparse_copy) with no registration, serial change or CPU
// write: the ID views, pool tables, handle tables and argument blocks that hold the texture's resource ID kept reading its old pages, as nothing sent its IDs through tex_mtl_
// again. So at each submission's start the requests since the last (nvn_sparse_notes) note the serial of every registered texture whose storage they overlap (own_note): its IDs
// resolve again (ser_sync), which uploads it again or follows the mappings (tex_mtl_, sparse_look), and the pool tables patch just those IDs (pool_gpu). A submission sees the
// mappings made before it (sparse_checked), so those made during its replay are noted at the next one. Before, once any sparse mapping existed, every serial change sent every ID
// down the slow path and built every texture pool table whole, and a mapping change with no serial change in between was not seen at all (PR #1721, NicholasDominici)
static int *g_treg_sp; static size_t g_ntreg_sp, g_treg_sp_cap;   // the IDs registered with a texture of a sparse pool (treg_t.sp; one that no longer holds one leaves at the next note), under g_rmu
static uint64_t g_sp_noted, g_prun_noted, g_sp_sh_noted, g_sp_dlog_noted;   // the mapping, pool-run-replacement, shadow-write, and WATCH_SPARSE dirty-page ring cursors noted so far (the submit thread)
static uint64_t g_sp_notes_sw, g_sp_notes_over;   // nvn_dirty_sparse_writes() covered by treg_sparse_notes, and overflow epoch bumped on any truncated/overflowed note log
static uint64_t g_stat_ipool_spkg_sel_skip, g_stat_ipool_spkg_fallback, g_stat_sparse_clean_reuse;
static void tb2_gone_drop_bufs(const void *const *bufs, int nb);
static void treg_sparse_notes(void) {
    uint64_t sw_snap = nvn_dirty_sparse_writes();   // snapshot before pulling notes so every watch_signal (sp_dlog before sw++) and vshadow_written (under g_vp_mu) included in sw_snap is covered
    uint64_t sg_now = nvn_sparse_gen();
    uint64_t pg_now = atomic_load_explicit(&g_prun_gen, memory_order_acquire);
    uint64_t sh_now = nvn_sparse_shadow_gen();
    uint64_t spd_now = nvn_dirty_sparse_log_now();
    if (sg_now == g_sp_noted && pg_now == g_prun_noted && sh_now == g_sp_sh_noted &&
        spd_now == g_sp_dlog_noted && sw_snap == g_sp_notes_sw) return;
    enum { NOTES = 4096, SP_DLOG_MAX = 512 }; static uint64_t (*r)[2], (*pr)[2], (*shr)[2], *ser; static const void *pbufs[PRUN_N]; static size_t ser_cap;
    if (!r) r = realloc_or_die(NULL, NOTES * sizeof *r, "the sparse mapping notes");
    if (!pr) pr = realloc_or_die(NULL, PRUN_N * sizeof *pr, "the sparse run notes");
    if (!shr) shr = realloc_or_die(NULL, NOTES * sizeof *shr, "the sparse shadow write notes");
    int n = sg_now != g_sp_noted ? nvn_sparse_notes(&g_sp_noted, r, NOTES) : 0, m = 0;   // n < 0: too many to look at, every sparse texture is noted
    if (n > 0) {   // sorted and joined: disjoint ranges in order, so the first that ends past a texture's start is the only one that can overlap it
        qsort(r, (size_t)n, sizeof r[0], sp_cmp);
        for (int k = 1; k < n; k++) { if (r[k][0] <= r[m][1]) { if (r[k][1] > r[m][1]) r[m][1] = r[k][1]; } else { m++; r[m][0] = r[k][0]; r[m][1] = r[k][1]; } }
        m++;
    }
    int npb = 0;
    int pn = pg_now != g_prun_noted ? prun_notes_take(&g_prun_noted, pr, pbufs, &npb, PRUN_N) : 0, pm = 0;
    if (pn > 0) {
        qsort(pr, (size_t)pn, sizeof pr[0], sp_cmp);
        for (int k = 1; k < pn; k++) { if (pr[k][0] <= pr[pm][1]) { if (pr[k][1] > pr[pm][1]) pr[pm][1] = pr[k][1]; } else { pm++; pr[pm][0] = pr[k][0]; pr[pm][1] = pr[k][1]; } }
        pm++;
    }
    int shn = (sh_now != g_sp_sh_noted || sw_snap != g_sp_notes_sw) ? nvn_sparse_shadow_notes(&g_sp_sh_noted, shr, NOTES) : 0, shm = 0;
    if (shn > 0) {
        qsort(shr, (size_t)shn, sizeof shr[0], sp_cmp);
        for (int k = 1; k < shn; k++) { if (shr[k][0] <= shr[shm][1]) { if (shr[k][1] > shr[shm][1]) shr[shm][1] = shr[k][1]; } else { shm++; shr[shm][0] = shr[k][0]; shr[shm][1] = shr[k][1]; } }
        shm++;
    }
    uintptr_t sp_pgs[SP_DLOG_MAX]; uint64_t sp_blks[SP_DLOG_MAX];
    int sp_npg = (spd_now != g_sp_dlog_noted || sw_snap != g_sp_notes_sw) ? nvn_dirty_sparse_log_take(&g_sp_dlog_noted, sp_pgs, SP_DLOG_MAX) : 0;
    int sp_nblks = sp_npg > 0 ? sp_dedup_blks(sp_pgs, sp_npg, sp_blks) : 0;
    int phys_chg = sp_npg != 0;
    if (n < 0 || pn < 0 || shn < 0 || sp_npg < 0) g_sp_notes_over++;
    if (!n && !pn && !shn && !phys_chg) { g_sp_notes_sw = sw_snap; return; }
    size_t ns = 0, w = 0;
    os_unfair_lock_lock(&g_rmu);
    if (pn) tb2_gone_drop_bufs(pbufs, npb);
    for (size_t i = 0; i < g_ntreg_sp; i++) {
        int id_ = g_treg_sp[i]; treg_t *rp = &g_treg[id_];
        // Pool finalization marks its descriptors gone under g_rmu before the object may be freed.
        if (!rp->ok || rp->gone || !rp->t.pool || !nvn_sparse_pool(rp->t.pool)) { rp->sp = 0; continue; }
        g_treg_sp[w++] = id_;
        uint64_t lo = (uint64_t)(uintptr_t)rp->t.mem, hi = lo + rp->t.L.size;
        int hit = n < 0;
        if (!hit && m) { int a = 0, b = m; while (a < b) { int c = (a + b) / 2; if (r[c][1] <= lo) a = c + 1; else b = c; } hit = a < m && r[a][0] < hi; }
        int buf_backed = rp->t.d.target == NVN_TEXTURE_TARGET_BUFFER || (rp->t.d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET));
        if (!hit && buf_backed && pn) {
            if (pn < 0) hit = 1;
            else { int a = 0, b = pm; while (a < b) { int c = (a + b) / 2; if (pr[c][1] <= lo) a = c + 1; else b = c; } hit = a < pm && pr[a][0] < hi; }
        }
        int write_hit = 0;
        if (!hit && rp->view && (rp->view_pkg || rp->t.d.target == NVN_TEXTURE_TARGET_BUFFER)) {
            if (shn < 0) write_hit = 1;
            else if (shm) { int a = 0, b = shm; while (a < b) { int c = (a + b) / 2; if (shr[c][1] <= lo) a = c + 1; else b = c; } write_hit = a < shm && shr[a][0] < hi; }
            if (!write_hit && phys_chg) {
                if (rp->t.d.target == NVN_TEXTURE_TARGET_BUFFER) {
                    id<MTLTexture> root = (__bridge id<MTLTexture>)rp->view;
                    while (root.parentTexture) root = root.parentTexture;
                    NvSparseTbuf *stb = objc_getAssociatedObject(root, &g_tbuf_sparse_key);
                    if (stb && (stb->sp_untracked || nvn_sparse_since(rp->t.pool, lo, stb->mapped_end, ~0ull, stb->stamp))) write_hit = 1;
                } else {
                    id h = (__bridge id)own_peek_ref(rp->t.serial);
                    if ([h isKindOfClass:[NvPkg class]]) {
                        NvPkg *pk = (NvPkg *)h;
                        if (pk->ps) {
                            NvSparse *ps = (NvSparse *)pk->ps;
                            if (!ps->gpu) {
                                if (sp_npg < 0) { if (nvn_sparse_since(rp->t.pool, lo, rp->t.L.size, ~0ull, ps->stamp)) write_hit = 1; }
                                else if (sp_nblks && sp_pidx_has_any(ps, sp_blks, sp_nblks)) write_hit = 1;
                            }
                        }
                        else if (pk->sp_untracked) write_hit = 1;
                        else {
                            int exact_pk = pk->sparse && pk->pool == rp->t.pool && pk->mem == (uintptr_t)lo && pk->size == rp->t.L.size;
                            uint64_t chk_sw = nvn_dirty_sparse_writes(), chk_vg = nvn_sparse_gen();
                            if (nvn_sparse_since(rp->t.pool, lo, rp->t.L.size, pk->vgen, pk->stamp)) {
                                pk->wseen = ~0ull;   // invalidate cached sw equality in case watch_signal published sp_dlog before incrementing g_sparse_writes
                                write_hit = 1;
                            } else if (exact_pk) {
                                pk->vseen = chk_vg;
                                pk->wseen = chk_sw;
                                g_stat_sparse_clean_reuse++;
                            }
                        }
                    } else if (!h) {
                        write_hit = 1;
                    }
                }
            }
        }
        if (!hit && !write_hit) continue;
        if (hit && rp->stand_no == STAND_WAIT) rp->stand_no = 0;   // a stand-in refused for an unmapped page: looked at again (stand_make_)
        if (!rp->t.serial) continue;
        if (ns == ser_cap) { ser_cap = ser_cap ? ser_cap * 2 : 64; ser = realloc_or_die(ser, ser_cap * sizeof *ser, "the sparse mapping notes"); }
        ser[ns++] = rp->t.serial;
    }
    g_ntreg_sp = w;
    os_unfair_lock_unlock(&g_rmu);
    if (ns > 1) qsort(ser, ns, sizeof *ser, sp_cmp);
    for (size_t i = 0; i < ns; i++) if (!i || ser[i] != ser[i - 1]) own_note(ser[i]);
    g_sp_notes_sw = sw_snap;
}
static int *g_treg_transient; static size_t g_ntreg_transient, g_treg_transient_cap;
static uint64_t g_treg_trans_gen = 1;
static int g_treg_sub_transient_any;
static uint64_t g_retired_used_sub;   // g_sub_serial when any retired registration was directly bound outside pool_walk
static uint64_t *g_retired_used_sers; static size_t g_nretired_used_sers, g_retired_used_cap;
static inline void treg_retired_used_note(uint64_t ser) {
    if (g_retired_used_sub != g_sub_serial) { g_retired_used_sub = g_sub_serial; g_nretired_used_sers = 0; }
    if (!ser) return;
    if (__builtin_expect(g_nretired_used_sers == g_retired_used_cap, 0)) {
        size_t nc = g_retired_used_cap ? g_retired_used_cap * 2 : 64;
        g_retired_used_sers = realloc_or_die(g_retired_used_sers, nc * sizeof *g_retired_used_sers, "retired descriptor ghost touch list");
        g_retired_used_cap = nc;
    }
    g_retired_used_sers[g_nretired_used_sers++] = ser;
}
// Lock-free copy of texture ID → serial (the replay hot path only needs the serial): texture IDs are 20 bits, fixed 1M entries (BSS, only touched pages are used),
// release write at registration, relaxed atomic read on the reader side, without entering g_rmu (the former h_ser locked and unlocked on every lookup, thousands of times per frame in the camp)
static _Atomic uint64_t g_tser[1 << 20];
static _Atomic uint64_t g_tloc[1 << 20];   // non-zero hash of (pool, off) for lock-free aliased-backing feedback prefilter; 0 when no pool / empty
static _Atomic int g_has_aniso_lone;       // 1 once any sampler has a game-anisotropy twin (g_srid_g[sid] != 0)
// Lock-free seqlock mirror of (serial, mem, L.size) for dsr_check_tids: written under g_rmu in reg_tex_locked_ex, read without g_rmu on replay.
typedef struct {
    _Atomic uint32_t seq;   // odd while updating under g_rmu, even when stable
    uint32_t pad;
    _Atomic uint64_t ser, mem, sz;
} treg_span_t;
static treg_span_t g_tspan[1 << 20];
static inline int treg_span_read(int tid, uint64_t *ser, uint64_t *mem, uint64_t *sz) {
    if (__builtin_expect((unsigned)tid >= (1u << 20), 0)) return 0;
    const treg_span_t *sp = &g_tspan[tid];
    uint32_t s0 = atomic_load_explicit(&sp->seq, memory_order_acquire);
    if (__builtin_expect(s0 & 1u, 0)) return 0;
    uint64_t vser = atomic_load_explicit(&sp->ser, memory_order_relaxed);
    uint64_t vmem = atomic_load_explicit(&sp->mem, memory_order_relaxed);
    uint64_t vsz = atomic_load_explicit(&sp->sz, memory_order_relaxed);
    atomic_thread_fence(memory_order_acquire);
    if (__builtin_expect(atomic_load_explicit(&sp->seq, memory_order_relaxed) != s0, 0)) return 0;
    *ser = vser; *mem = vmem; *sz = vsz;
    return 1;
}
static inline uint64_t tid_ser(int tid) { return tid >= 0 && tid < (1 << 20) ? atomic_load_explicit(&g_tser[tid], memory_order_relaxed) : 0; }
static inline uint64_t tid_loc(int tid) { return tid >= 0 && tid < (1 << 20) ? atomic_load_explicit(&g_tloc[tid], memory_order_relaxed) : 0; }
static inline uint64_t tex_loc_tag(const tex_t *t) {
    if (!t || !t->pool) return 0;
    uint64_t h = ((uint64_t)(uintptr_t)t->pool * 0x9e3779b97f4a7c15ull) ^ ((uint64_t)t->off * 0xbf58476d1ce4e5b9ull);
    h ^= h >> 30;
    return h ? h : 1;
}
// Generation bumped whenever a texture ID's registration metadata changes (mtl_reg_tex / treg_gone) or S/R is reset, switched, or restored outside state_op.
// Readers snapshot it before scanning (acquire) and stamp negative caches with the pre-scan value so concurrent registrations (release) always invalidate.
// g_fbc_live_gen tracks immediate invalidations (pool finalizations, state resets) that must be observed mid-submission even while g_sub_fbc_gen freezes concurrent mtl_reg_tex churn.
static _Atomic uint64_t g_fbc_gen = 1;
static _Atomic uint64_t g_fbc_live_gen = 1;
static inline uint64_t fbc_gen_load(void) { return atomic_load_explicit(&g_fbc_gen, memory_order_acquire); }
static inline void fbc_gen_bump(void) { atomic_fetch_add_explicit(&g_fbc_gen, 1, memory_order_release); }
static inline void fbc_gen_bump_live(void) {
    atomic_fetch_add_explicit(&g_fbc_gen, 1, memory_order_release);
    atomic_fetch_add_explicit(&g_fbc_live_gen, 1, memory_order_release);
}
uint64_t mtl_fbc_gen_now(void) { return fbc_gen_load(); }
static inline uint64_t fbc_gen_sub(void) {
    if (!g_sub_fbc_gen) return fbc_gen_load();
    return (1ull << 63) | (g_sub_fbc_gen + atomic_load_explicit(&g_fbc_live_gen, memory_order_acquire));
}
static samp_par *g_sreg; static uint8_t *g_sreg_ok; static uint64_t *g_sreg_occ; static int g_nsreg_occ; static void **g_sview; static uint64_t *g_srid; static int g_nsreg;   // g_sview: sampler ID → MTLSamplerState (retained); g_sreg_occ mirrors g_sreg_ok (under g_rmu)
static void **g_sview_w; static uint64_t *g_srid_w; static float (*g_sbk)[4];   // a sampler's twin for a border colour Metal lacks (retained, NULL = none) and the shader's factors k (see nvn_border.h)
static void **g_sview_g; static uint64_t *g_srid_g;   // a sampler DM_NVN_ANISO raised: its state at the game's own anisotropy, for single-level textures (retained, NULL = not raised; nvn_aniso.h)
static void **g_sview_wg; static uint64_t *g_srid_wg;   // matching game-anisotropy border twin when a raised sampler also has a border twin (retained, NULL = none)
static void **g_sview_u; static uint64_t *g_srid_u;   // unnormalized-coordinate twin for NVN_TEXTURE_TARGET_RECTANGLE textures/views (retained, lazily created)
static void **g_sview_wu; static uint64_t *g_srid_wu;   // matching unnormalized border twin when a rectangle texture uses a custom-border sampler (retained, NULL = none)
static _Atomic int g_has_rect_tex;   // 1 once any NVN_TEXTURE_TARGET_RECTANGLE texture or view has been registered
static _Atomic int g_has_tbuf_tex;   // 1 once any NVN_TEXTURE_TARGET_BUFFER texture has been registered (skip g_rmu walk in ubd_conflict_textures until then)
static _Atomic int g_border_any;   // a sampler needing corrections has been registered (sticky). Set before its lazy Metal creation, so its very first draw keeps the corrections
static int border_need(__unsafe_unretained NvShader *sh, int nvn_stage);
// Memory pool Finalize: for texture IDs whose registered texture lives on this pool, drop the cached MTLTexture (view or base texture). The cache used to be released only when the ID was registered again,
// so a linear texture built directly on a pool kept the whole pool buffer alive (6 to 17 finalized 16 MB pool buffers stayed alive in Engage's title demo). If the ID is still used, the next lookup rebuilds it on the slow path
static void treg_drop_im(treg_t *r) { if (r->im) { defer_obj_unref((__bridge id)r->im); CFRelease(r->im); r->im = r->im_of = NULL; r->im_rid = 0; } }   // the image class view (img_fit)
static void treg_drop_views(treg_t *r) {
    if (r->sampled_pkg) treg_sampled_pkg_del((int)(r - g_treg));
    if (r->view_tbuf_root) { own_treg_hold_serial(r->view_tbuf_root, -1, r->view_tbuf_ser); r->view_tbuf_root = NULL; r->view_tbuf_ser = 0; }
    if (r->view) { defer_obj_unref((__bridge id)r->view); CFRelease(r->view); r->view = NULL; r->view_fam = NULL; r->view_span = NULL; r->view_id = r->view_rid = r->view_fam_wh = r->view_rgen = 0; r->view_pf = 0; r->view_tt = 0; r->view_nl = 0; r->view_sw = 0; }
    if (r->alt) { defer_obj_unref((__bridge id)r->alt); CFRelease(r->alt); r->alt = r->alt_of = NULL; r->alt_rid = 0; }
    if (r->rows) { defer_obj_unref((__bridge id)r->rows); CFRelease(r->rows); r->rows = r->rows_of = NULL; r->rows_rid = 0; }
    for (unsigned k = 0; k < sizeof r->palt / sizeof r->palt[0]; k++) if (r->palt[k]) { defer_obj_unref((__bridge id)r->palt[k]); CFRelease(r->palt[k]); r->palt[k] = r->palt_of[k] = NULL; r->palt_rid[k] = 0; }
    treg_drop_im(r);
}
// The stand-in goes with the registration, or when the ID's texture is made (tex_by_id): tables that still name it are read by submissions up to the open one at most (defer_obj_unref)
static uint64_t g_stand_live, g_stand_done;   // held now; let go because the texture was made
static void treg_drop_stand(treg_t *r) {
    if (r->stand) { defer_obj_unref((__bridge id)r->stand); CFRelease(r->stand); r->stand = NULL; r->stand_rid = 0; g_stand_live--; }
    r->stand_no = 0;
}
static void treg_unlink(int id_) {
    treg_t *r = &g_treg[id_];
    if (!r->ok || !r->t.serial) return;
    if (r->prev) g_treg[r->prev - 1].next = r->next;
    else {
        os_unfair_lock_lock(&g_treg_ser_lk);
        if (r->next) nvn_hm_put(&g_treg_serial, &r->t.serial, (void *)(uintptr_t)r->next);
        else nvn_hm_del(&g_treg_serial, &r->t.serial);
        os_unfair_lock_unlock(&g_treg_ser_lk);
    }
    if (r->next) g_treg[r->next - 1].prev = r->prev;
    r->prev = r->next = 0;
}
static void treg_retire_serial(uint64_t ser) {
    // Finalize retires the API object, not the descriptor's copied metadata.
    // Keeping its cached Metal views until that ID is registered again pins
    // streamed uploads in IDs that the game never reuses. Late reads still
    // resolve the snapshot through tex_mtl;
    // only their submission keeps a transient view alive. Walk this serial's
    // descriptors, rather than scanning the whole ID space at each Finalize.
    os_unfair_lock_lock(&g_rmu);
    int head = (int)(uintptr_t)nvn_hm_get(&g_treg_serial, &ser);
    for (int n = head; n; n = g_treg[n - 1].next) {
        treg_t *r = &g_treg[n - 1]; r->retired = 1; treg_drop_views(r);
    }
    // Replay can consume serial_del's note before the descriptors retire. Notify it again
    // while holding the descriptor lock so tables pick up the change to view lifetime.
    if (head) own_note_retire(ser);
    os_unfair_lock_unlock(&g_rmu);
}
static void pool_snap_res_check(void);
static void treg_res_check(void) {
    if (!g_res_check_on) return;
    os_unfair_lock_lock(&g_rmu);
    uint64_t ep = treg_ep();
    for (int i = 0; i < g_ntreg; i++) {
        treg_t *r = &g_treg[i];
        if (!r->ok) continue;
        if (r->gone) {
            if (r->view && g_res_missing < 40) {
                g_res_missing++;
                MLOG("[RED] missing residency #%d: treg.gone.view slot %d still caches view %p", g_res_missing, i, r->view);
            }
            continue;
        }
        if (r->stand) res_check((__bridge id)r->stand, "treg.stand", i);
        if (!r->view || r->view_ser != ep) continue;
        id<MTLTexture> v = (__bridge id<MTLTexture>)r->view;
        res_check(v, "treg.view", i);
        if (r->alt && r->alt_of == r->view) res_check((__bridge id)r->alt, "treg.alt", i);
        if (r->im && r->im_of == r->view) res_check((__bridge id)r->im, "treg.im", i);
        id<MTLTexture> root = v; while (root.parentTexture) root = root.parentTexture;
        for (unsigned k = 0; k < sizeof r->palt / sizeof r->palt[0]; k++) if (r->palt[k] && r->palt_of[k] == (__bridge void *)root) res_check((__bridge id)r->palt[k], "treg.palt", i);
    }
    pool_snap_res_check();
    os_unfair_lock_unlock(&g_rmu);
}
static void treg_drop_transient_all(int force) {   // caller holds g_rmu
    size_t w = 0; int dropped_owned = 0;
    for (size_t i = 0; i < g_ntreg_transient; i++) {
        int tid = g_treg_transient[i];
        treg_t *r = &g_treg[tid];
        if (!r->ok || !r->retired || !r->view) { r->in_transient = 0; r->transient_sub = 0; continue; }
        if (force || (r->transient_sub && r->transient_sub == g_sub_serial)) {
            if (!r->transient_sub) {
                dropped_owned = 1;
                if (r->t.serial && !treg_retired_owned(&r->t)) {
                    // A sparse TARGET_BUFFER dropped because its virtual pages were unmapped (own_drop_object) is not idle-evicted or taken over;
                    // only mark it evicted when another texture in g_alias took over its storage.
                    int sparse_buf_unmap = 0;
                    if (r->t.d.target == NVN_TEXTURE_TARGET_BUFFER && r->t.pool && nvn_sparse_pool(r->t.pool)) {
                        alias_key ak = tex_alias_key(&r->t);
                        sparse_buf_unmap = !own_alias_overlaps(&ak);
                    }
                    if (!sparse_buf_unmap) { r->evicted = 1; pool_seen_clear(tid); }
                }
            }
            treg_drop_views(r); r->transient_sub = 0; r->in_transient = 0;
            continue;
        }
        g_treg_transient[w++] = tid;
    }
    g_ntreg_transient = w;
    if (force && dropped_owned) g_treg_trans_gen++;
}
static void treg_ghost_touch_sub(void) {
    size_t ns = (g_retired_used_sub == g_sub_serial) ? g_nretired_used_sers : 0;
    g_nretired_used_sers = 0;
    if (!ns || !own_ghost_any()) return;
    own_ghost_touch_batch(g_retired_used_sers, ns);
}
static void treg_finish_submission(void) {
    // Owner-held retired views stay valid across submissions until the owner releases their backing (ghost eviction, storage takeover, or pool finalization
    // via own_note -> ser_sync), eliminating per-submission drop/rebuild churn on multi-submission frames.
    // Unowned retired views (transient_sub == g_sub_serial) still drop at submission end.
    if (!g_treg_sub_transient_any && atomic_load_explicit(&g_ser_gen, memory_order_relaxed) == g_ser_synced) return;
    os_unfair_lock_lock(&g_rmu);
    if (g_ser_gen != g_ser_synced) ser_sync();
    if (g_treg_sub_transient_any) treg_drop_transient_all(0);
    g_treg_sub_transient_any = 0;
    os_unfair_lock_unlock(&g_rmu);
}
// Texture views by the Metal texture they are views of and their parameters, beside the per-ID view (treg_t.view). One cache for every way a game reaches a texture again:
// - KTGL (Age of Calamity) registers a texture into the next ID of a ring before every bind (about 21,000 registrations a frame in battle after the first cutscene, 5 in 6 of them a
//   different texture than the ID held), so the per-ID view was rebuilt for nearly every bind: half the registrations ended in a new Metal view, 45% of the replay's time.
// - A texture the game has finalized while one of its IDs is still registered resolves through g_ghost. Kept for live textures only, every submission that read the ID made a view
//   again, released at the submission's end (treg_finish_submission): Ocarina of Time (Switch 2) made about 330 views a frame in Kokiri Forest, 310 of them again (PR #2482).
// - A render target initialized again every frame over the same storage gets a new serial in a new ID, and the sharing table hands it the Metal texture the last frame's had
//   (own_alias_take). Kept by serial, its views (a depth texture's (R, 0, 0, 1), RGBX's alpha 1, sRGB views, image slots' writable views) were made again every frame: Ocarina of
//   Time, about 40 a frame (PR #2542).
// The key is the Metal texture itself. A view retains its parent, so the address cannot name another texture while its entry exists, and a re-upload or format-view upgrade that
// replaces a texture gives its readers another key. An entry is made only while the owner holds its texture (an entry, a pin or the sharing table, own_holds_locked: anything else would
// have nothing to let it go), and goes at the first commit after the owner lets the texture go (vc_commit: the owner runs under g_smu, which cannot take g_rmu, so it lists them,
// own_gone_take_locked), when its pool is finalized (treg_drop_pool_views), and with all the others past VC_MAX textures. Under g_rmu
typedef struct { uint32_t pf, l0, nl, s0, ns; uint8_t tt, sw[4], pad[3]; } vc_key;
enum { VC_WAYS = 8, VC_WAYS_MAX = 64, VC_MAX = 16384 };   // inline 8 ways, grown up to 64 when a mip chain or array texture holds more distinct views (avoids FIFO thrashing on retired registrations)
struct vc_set { const void *pool; uint64_t key; struct vc_set *pool_prev, *pool_next; uint8_t in_pool; unsigned n, cap, next; vc_key *k; void **view; vc_key k0[VC_WAYS]; void *v0[VC_WAYS];   // view: retained
                void *rows, *rows_src; uint64_t rows_rid, rows_n, rows_off; };   // rows: a texture buffer as 2D rows (tbuf_as_2d; retained, resident), rows_n: its element count, rows_src, rows_off: the pool's buffer and the offset in it
static nvn_hmap g_vc = {.klen = 8};        // the Metal texture's address → vc_set
static nvn_hmap g_vc_pool = {.klen = 8};   // pool → head of vc_set list, under g_rmu, so vc_drop_pool avoids scanning g_vc
static uint64_t g_vc_hit, g_vc_new, g_vc_uncached;
static void vc_pool_link(vc_set *s) {
    if (!s || !s->pool || s->in_pool) return;
    uint64_t pk = (uint64_t)(uintptr_t)s->pool;
    vc_set *head = nvn_hm_get(&g_vc_pool, &pk);
    s->pool_prev = NULL; s->pool_next = head;
    if (head) head->pool_prev = s;
    nvn_hm_put(&g_vc_pool, &pk, s);
    s->in_pool = 1;
}
static void vc_pool_unlink(vc_set *s) {
    if (!s || !s->in_pool) return;
    uint64_t pk = (uint64_t)(uintptr_t)s->pool;
    if (s->pool_prev) s->pool_prev->pool_next = s->pool_next;
    else if (s->pool_next) nvn_hm_put(&g_vc_pool, &pk, s->pool_next);
    else nvn_hm_del(&g_vc_pool, &pk);
    if (s->pool_next) s->pool_next->pool_prev = s->pool_prev;
    s->pool_prev = s->pool_next = NULL;
    s->in_pool = 0;
}
static inline uint64_t vc_addr(id<MTLTexture> t) { return (uint64_t)(uintptr_t)(__bridge void *)t; }
// Lets a texture buffer's rows go, with the second mapping they view when it is not the pool's own buffer src (nvn_rows_alias)
static _Atomic uint64_t g_tb2_retire_gen = 1;
static void tb2_retire(void *rows, const void *src) {
    atomic_fetch_add_explicit(&g_tb2_retire_gen, 1, memory_order_release);
    id<MTLTexture> v = (__bridge id)rows; id<MTLBuffer> b = v.buffer;
    defer_obj_release(v);
    if (b && (__bridge const void *)b != src) defer_obj_release(b);
    CFRelease(rows);
}
static void vc_rows_drop(vc_set *s) { if (s->rows) { tb2_retire(s->rows, s->rows_src); s->rows = s->rows_src = NULL; s->rows_rid = s->rows_n = s->rows_off = 0; } }
static vc_set *vc_set_new(const void *pool) {
    vc_set *s = calloc(1, sizeof *s);
    if (!s) return NULL;
    s->pool = pool; s->cap = VC_WAYS; s->k = s->k0; s->view = s->v0;
    return s;
}
static void vc_set_free(void *p) {
    vc_set *s = p;
    if (!s) return;
    for (unsigned i = 0; i < s->n; i++) if (s->view[i]) { defer_obj_unref((__bridge id)s->view[i]); CFRelease(s->view[i]); }
    if (s->k && s->k != s->k0) free(s->k);
    if (s->view && s->view != s->v0) free(s->view);
    vc_rows_drop(s);
    free(s);
}
static id<MTLTexture> vc_set_get(vc_set *s, const vc_key *k) {
    if (!s) return nil;
    for (unsigned i = 0; i < s->n; i++) if (s->view[i] && !memcmp(&s->k[i], k, sizeof *k)) { g_vc_hit++; return (__bridge id<MTLTexture>)s->view[i]; }
    return nil;
}
static id<MTLTexture> vc_get(id<MTLTexture> base, const vc_key *k) {
    uint64_t a = vc_addr(base);
    return vc_set_get(nvn_hm_get(&g_vc, &a), k);
}
static vc_set *vc_set_for(id<MTLTexture> base, const void *pool) {   // base's entry, made if the owner holds base
    uint64_t a = vc_addr(base); vc_set *s = nvn_hm_get(&g_vc, &a); if (s) return s;
    os_unfair_lock_lock(&g_smu); int held = own_holds_locked((__bridge const void *)base); os_unfair_lock_unlock(&g_smu);   // lock order g_rmu, then g_smu
    if (!held) return NULL;
    if (g_vc.n >= VC_MAX) { nvn_hm_clear(&g_vc_pool, NULL); nvn_hm_clear(&g_vc, vc_set_free); }
    if (!(s = vc_set_new(pool))) return NULL;
    s->key = a;
    nvn_hm_put(&g_vc, &a, s);
    vc_pool_link(s);
    return s;
}
// The owner tables hold an uploaded texture's package, so the package keeps views of its backing and
// of its sampled mip range. Their lifetimes follow the exact Metal objects when a re-upload replaces them.
static vc_set **vc_package_set(NvPkg *pkg, id<MTLTexture> base) {
    if (!pkg) return NULL;
    if (base == pkg->tex || base == pkg->twin) return &pkg->tex_views;
    if (base == pkg->view) return &pkg->sample_views;
    return NULL;
}
static id<MTLTexture> vc_get_registered(id<MTLTexture> base, const vc_key *k, uint64_t serial, NvPkg **pkg) {
    id<MTLTexture> v = vc_get(base, k);
    if (v) return v;
    id object = (__bridge id)own_peek_ref(serial);
    if (![object isKindOfClass:[NvPkg class]]) return nil;
    *pkg = object;
    vc_set **set = vc_package_set(*pkg, base);
    return set ? vc_set_get(*set, k) : nil;
}
static int vc_put_registered(id<MTLTexture> base, const void *pool, const vc_key *k, id<MTLTexture> v, NvPkg *pkg) {
    g_vc_new++;
    vc_set **set = vc_package_set(pkg, base);
    if (set && !*set) *set = vc_set_new(NULL);
    vc_set *s = set ? *set : vc_set_for(base, pool);
    if (!s) { g_vc_uncached++; return 0; }
    unsigned i;
    if (s->n < s->cap) {
        i = s->n++;
    } else if (s->cap < VC_WAYS_MAX) {
        unsigned nc = s->cap * 2;
        if (nc > VC_WAYS_MAX) nc = VC_WAYS_MAX;
        vc_key *nk = malloc(nc * sizeof *nk);
        void **nv = malloc(nc * sizeof *nv);
        if (nk && nv) {
            memcpy(nk, s->k, s->n * sizeof *nk);
            memcpy(nv, s->view, s->n * sizeof *nv);
            if (s->k != s->k0) free(s->k);
            if (s->view != s->v0) free(s->view);
            s->k = nk; s->view = nv; s->cap = nc;
            i = s->n++;
        } else {
            free(nk); free(nv);
            i = s->next++ % s->cap;
            if (s->view[i]) { defer_obj_unref((__bridge id)s->view[i]); CFRelease(s->view[i]); }
        }
    } else {
        i = s->next++ % s->cap;
        if (s->view[i]) { defer_obj_unref((__bridge id)s->view[i]); CFRelease(s->view[i]); }
    }
    s->k[i] = *k; s->view[i] = (void *)CFBridgingRetain(v);
    return 1;
}
static void vc_put(id<MTLTexture> base, const void *pool, const vc_key *k, id<MTLTexture> v) {
    vc_put_registered(base, pool, k, v, nil);
}
// At each commit (mtl_sub_commit, after own_ghost_trim, whose evictions it takes): the entries of the textures the owner let go since the last one, or, when it let go of more than it
// lists, of every texture it no longer holds. An address listed may have been held again since, or be another object's by now (one no entry here retains): each is looked at again
static void vc_commit(void) {
    static vc_set **drop; static unsigned drop_cap;
    os_unfair_lock_lock(&g_rmu);
    os_unfair_lock_lock(&g_smu);
    const void *const *gone; unsigned n, nd = 0;
    int over = own_gone_take_locked(&gone, &n);
    if (g_vc.n && (over || n)) {
        if (drop_cap < g_vc.n) { drop_cap = g_vc.cap; drop = realloc_or_die(drop, drop_cap * sizeof *drop, "the texture views of released textures"); }
        if (over) for (uint32_t i = 0; i < g_vc.cap;) {   // a deletion shifts later entries back into slot i: look at it again
            vc_set *s = g_vc.vals[i]; uint64_t a; memcpy(&a, g_vc.keys + (size_t)i * 8, 8);
            if (s && !own_holds_locked((const void *)(uintptr_t)a)) { vc_pool_unlink(s); nvn_hm_del(&g_vc, &a); drop[nd++] = s; }
            else i++;
        }
        else for (unsigned j = 0; j < n; j++) {
            uint64_t a = (uintptr_t)gone[j]; vc_set *s = nvn_hm_get(&g_vc, &a);
            if (s && !own_holds_locked(gone[j])) { vc_pool_unlink(s); nvn_hm_del(&g_vc, &a); drop[nd++] = s; }
        }
    }
    os_unfair_lock_unlock(&g_smu);
    for (unsigned i = 0; i < nd; i++) vc_set_free(drop[i]);   // the views' releases outside g_smu
    os_unfair_lock_unlock(&g_rmu);
}
void mtl_vc_stats(unsigned *n, uint64_t *hit, uint64_t *made, uint64_t *uncached) {
    os_unfair_lock_lock(&g_rmu);
    *n = g_vc.n; *hit = g_vc_hit; *made = g_vc_new; *uncached = g_vc_uncached;
    os_unfair_lock_unlock(&g_rmu);
}
static void tb2_gone_clear(void);
static void vc_drop_pool(const void *pool) {   // caller holds g_rmu
    tb2_gone_clear();
    uint64_t pk = (uint64_t)(uintptr_t)pool;
    for (vc_set *s = nvn_hm_del(&g_vc_pool, &pk); s;) {
        vc_set *nx = s->pool_next;
        s->pool_prev = s->pool_next = NULL;
        s->in_pool = 0;
        nvn_hm_del(&g_vc, &s->key);
        vc_set_free(s);
        s = nx;
    }
}
// A texture buffer bound to a slot whose 1D integer fetches the translator made 2D reads of rows of NVN_TBUF_ROW texels (nvn_refl f1d; Program.cs RecordTexelFetch1D): a linear 2D texture of
// such rows over the same pool memory, so the shader reads the buffer. Maxwell reads 1D textures and texture buffers with the same instruction and the descriptor decides; without a type
// answer the translator read them as 2D, and Age of Calamity's light and decal lists (and Three Houses' lighting) read the dummy texture, zeros. Kept with the texture's views (vc_set),
// checked against the buffer texture it was made from. Caller holds g_rmu
static uint64_t g_tb2_binds, g_tb2_made, g_tb2_fail, g_tb2_copy, g_tb2_copy_bytes;
// Metal views a buffer texture only at a multiple of the device's linear-texture alignment for its format, and that alignment is larger on an iPhone than on a Mac: Three Houses keeps two
// copies of its light list 32 bytes apart, so on the phone one of them read zeros and its lighting alternated between lit and unlit frames. When the rows are fine and only the offset is
// not, they are copied into the submission's arena (256-byte offsets, already resident) and read there, one copy per texture per submission. A workaround for the platform limit, with the
// gaps of tbuf_shadow: the copy holds what the CPU wrote before the submission was encoded, and a pool the CPU cannot access reads 0. Caller holds g_rmu
enum { TB2_STAGE = 64 };
static struct { __unsafe_unretained id<MTLTexture> src, view; uint64_t epoch, rid; } g_tb2_stage[TB2_STAGE];   // view: alive until the submission is done (defer_obj_release)
static id<MTLTexture> tbuf_rows_copy(id<MTLTexture> t, id<MTLBuffer> src, size_t off, MTLPixelFormat pf, uint32_t w, uint32_t h, uint32_t row, NSUInteger al, uint64_t *rid) {   // off: the texture's own pool offset
    if (!src || off >= src.length) return nil;
    // Querying contents itself is invalid for private storage under Metal validation.
    if (src.storageMode == MTLStorageModePrivate || !src.contents) { RED_ONCE(137, "texture buffer at pool offset %#zx (not a multiple of the %lu-byte linear-texture alignment) in a pool the CPU cannot access: the slot reads 0", off, (unsigned long)al); return nil; }
    unsigned k = (unsigned)(((uintptr_t)(__bridge void *)t >> 4) % TB2_STAGE);
    if (g_tb2_stage[k].src == t && g_tb2_stage[k].epoch == g_fence + 1) { *rid = g_tb2_stage[k].rid; return g_tb2_stage[k].view; }   // copied for this submission already
    size_t need = (size_t)row * h, n = src.length - off < need ? src.length - off : need;
    id<MTLBuffer> ab; size_t ao = arena_alloc(need + (al > 256 ? al : 0), &ab); ao = (ao + al - 1) / al * al;
    memcpy((uint8_t *)ab.contents + ao, (const uint8_t *)src.contents + off, n); memset((uint8_t *)ab.contents + ao + n, 0, need - n);
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:pf width:w height:h mipmapped:NO];
    d.resourceOptions = ab.resourceOptions; d.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> v = [ab newTextureWithDescriptor:d offset:ao bytesPerRow:row];
    if (!v) { RED_ONCE(138, "cannot make the aligned 2D rows of a texture buffer (%ux%u, row %u, pool offset %#zx)", w, h, row, off); return nil; }
    defer_obj_release(v);   // the arena is resident and recycled once the submission is done; the view goes then too
    g_tb2_stage[k].src = t; g_tb2_stage[k].view = v; g_tb2_stage[k].epoch = g_fence + 1; g_tb2_stage[k].rid = *rid = v.gpuResourceID._impl;
    if (!g_tb2_copy++) MLOG("texture buffer at pool offset %#zx (not a multiple of the %lu-byte linear-texture alignment) read through aligned rows %ux%u of %u bytes (first case)", off, (unsigned long)al, w, h, row);
    g_tb2_copy_bytes += n;
    return v;
}
// DM_TBUF_ALIGN=<bytes> (diagnostic): a larger linear-texture alignment than the device's, to reproduce an iPhone's on a Mac
static NSUInteger tbuf_align(NSUInteger al) { static long v = -1; if (v < 0) { const char *e = getenv("DM_TBUF_ALIGN"); v = e && *e ? strtol(e, NULL, 0) : 0; if (v < 0) v = 0; } return (NSUInteger)v > al ? (NSUInteger)v : al; }
// The format a texture buffer's rows are viewed in. dpf is the class the shader declares: a shader with no type answer declares float, and KTGL's (Pokemon Pokopia's light and decal lists, 32-bit
// integer buffers in slots 16..21) fetches through it and takes the result's bits back with as_type<int>. Reading an integer texture through a float declaration is undefined in Metal,
// so it is viewed as the float format of the same size, whose read hands the stored bits over unchanged
static MTLPixelFormat tbuf_view_format(MTLPixelFormat pf, int dpf) {
    if (dpf != NVN_DPF_FLOAT) return pf;
    switch (pf) {
    case MTLPixelFormatR32Uint: case MTLPixelFormatR32Sint: return MTLPixelFormatR32Float;
    case MTLPixelFormatRG32Uint: case MTLPixelFormatRG32Sint: return MTLPixelFormatRG32Float;
    case MTLPixelFormatRGBA32Uint: case MTLPixelFormatRGBA32Sint: return MTLPixelFormatRGBA32Float;
    default: return pf;
    }
}
// Rows of a buffer texture the owner no longer holds, which its registered ID outlives (Unreal Engine 5.4 on the Switch 2 keeps its buffer descriptors so, in pools it reuses): no texture to keep them with, so by
// what they view. A view retains its buffer: emptied with the pools, so that a finalized pool's memory goes. Yoshi and the Mysterious Book made a new view for nearly every bind before this, 30,000 a second.
// A finalized texture the owner still holds (its ghost entry, the sharing table) keeps its rows with its other views (vc_set_for): this direct-mapped table missed on about a third of the binds of Yoshi's
// menus, which read finalized textures' rows only (114,091 binds to frame 5,100 made 40,308 views; kept with the texture, 169,774 made 788)
enum { TB2_WAYS = 1024 };
static struct { void *buf; uint64_t off, n, vf, rid; void *v; } g_tb2_gone[TB2_WAYS];
static int g_tb2_gone_n;
static void tb2_gone_clear(void) {
    if (!g_tb2_gone_n) return;
    for (int i = 0; i < TB2_WAYS; i++) if (g_tb2_gone[i].v) { tb2_retire(g_tb2_gone[i].v, g_tb2_gone[i].buf); memset(&g_tb2_gone[i], 0, sizeof g_tb2_gone[i]); }
    g_tb2_gone_n = 0;
}
static void tb2_gone_drop_bufs(const void *const *bufs, int nb) {   // caller holds g_rmu
    if (!g_tb2_gone_n) return;
    if (nb < 0) { tb2_gone_clear(); return; }
    for (int i = 0; i < TB2_WAYS && nb > 0; i++) {
        if (!g_tb2_gone[i].v) continue;
        for (int j = 0; j < nb; j++) if (g_tb2_gone[i].buf == bufs[j]) {
            tb2_retire(g_tb2_gone[i].v, g_tb2_gone[i].buf); memset(&g_tb2_gone[i], 0, sizeof g_tb2_gone[i]); g_tb2_gone_n--;
            break;
        }
    }
}
static int big_can_drain_now(void) {
    return !g_enc && !g_blit_busy && !g_tf_enc && !g_side_enc &&
           (!g_cb_enc || g_cb_enc == g_blit) &&
           (!atomic_load(&g_sub_thread_set) || on_sub_thread());
}
// Drop every unpinned buffer-backed texture (TARGET_BUFFER / LINEAR) and its cached views whose backing MTLBuffer is in `old_bufs`, so replaced chunk buffers can deallocate instead of staying pinned.
// When `gpu_drained` is 1 (GPU is idle after gpu_read_wait / mtl_finish_gpu), also removes those dropped textures from g_deferred and g_res immediately so the caller's res_commit reclaims them before allocating a whole-pool buffer.
static void big_drop_chunk_textures(NSArray<id<MTLBuffer>> *old_bufs, int gpu_drained) { @autoreleasepool {
    if (!old_bufs.count) return;
    CFMutableSetRef buf_set = CFSetCreateMutable(NULL, (CFIndex)old_bufs.count, NULL);
    if (!buf_set) return;
    NSUInteger nb = old_bufs.count;
    const void **raw_bufs = malloc(nb * sizeof *raw_bufs);
    for (NSUInteger i = 0; i < nb; i++) {
        const void *p = (__bridge const void *)old_bufs[i];
        CFSetAddValue(buf_set, p);
        if (raw_bufs) raw_bufs[i] = p;
    }
    CFMutableSetRef dropped_objs = CFSetCreateMutable(NULL, 0, NULL);
    nvn_hmap gone_ser = {.klen = 8}, *gs = &gone_ser;
    os_unfair_lock_lock(&g_rmu);
    os_unfair_lock_lock(&g_smu);
    own_drop_where_locked(^int(id o) {
        id<MTLBuffer> rb = tex_root_buf(o);
        if (!rb || !CFSetContainsValue(buf_set, (__bridge const void *)rb) || tex_object_pinned(o)) return 0;
        if (dropped_objs) CFSetAddValue(dropped_objs, (__bridge const void *)o);
        return 1;
    }, ^(uint64_t serial) { nvn_hm_put(gs, &serial, (void *)1); });
    __block alias_key *aks = NULL; __block uint32_t naks = 0, caks = 0;
    own_alias_each_locked(^(const alias_key *k, id o) {
        id<MTLBuffer> rb = tex_root_buf(o);
        if (!rb || !CFSetContainsValue(buf_set, (__bridge const void *)rb) || tex_object_pinned(o)) return;
        if (dropped_objs) CFSetAddValue(dropped_objs, (__bridge const void *)o);
        if (naks == caks) {
            uint32_t nc = caks ? caks * 2 : 16;
            alias_key *nk = realloc(aks, nc * sizeof *nk); if (!nk) return;
            aks = nk; caks = nc;
        }
        aks[naks++] = *k;
    });
    for (uint32_t j = 0; j < naks; j++) own_alias_del_locked(&aks[j]);
    free(aks);
    os_unfair_lock_unlock(&g_smu);
    int any_treg_dropped = 0;
    for (int i = 0; i < g_ntreg; i++) {
        treg_t *r = &g_treg[i];
        if (!r->ok) continue;
        int hit = r->t.serial && nvn_hm_get(&gone_ser, &r->t.serial) != NULL;
        if (!hit && r->view) {
            id<MTLBuffer> rb = tex_root_buf((__bridge id)r->view);
            if (rb && CFSetContainsValue(buf_set, (__bridge const void *)rb)) hit = 1;
        }
        if (hit) { treg_drop_views(r); reg_bump(i, 0); any_treg_dropped = 1; }
    }
    for (uint32_t i = 0; i < g_vc.cap; ) {
        vc_set *s = g_vc.vals[i];
        if (!s) { i++; continue; }
        uint64_t a; memcpy(&a, g_vc.keys + (size_t)i * 8, 8);
        const void *rb = s->rows ? s->rows_src : NULL;
        if ((dropped_objs && CFSetContainsValue(dropped_objs, (const void *)(uintptr_t)a)) || (rb && CFSetContainsValue(buf_set, rb))) {
            vc_pool_unlink(s);
            nvn_hm_del(&g_vc, &a);
            vc_set_free(s);
            continue;
        }
        i++;
    }
    if (raw_bufs) tb2_gone_drop_bufs(raw_bufs, (int)nb);
    else tb2_gone_drop_bufs(NULL, -1);
    os_unfair_lock_unlock(&g_rmu);
    if (any_treg_dropped && (!atomic_load(&g_sub_thread_set) || on_sub_thread())) {
        // Advance the submission registration/retirement floors so bindless pool tables and cached argument blocks
        // rebuild within this submission instead of holding freed/unresident gpuResourceIDs.
        if (g_sub_reg_gen) g_sub_reg_gen = mtl_reg_gen_now();
        if (g_sub_ser_gen) g_sub_ser_gen = mtl_ser_gen_now();
        if (g_sub_fbc_gen) g_sub_fbc_gen = mtl_fbc_gen_now();
        fbc_gen_bump_live();
        args_dirty_all();
    }
    if (gpu_drained) defer_drain_buffers(buf_set);
    free(raw_bufs);
    free(gone_ser.keys); free(gone_ser.vals);
    if (dropped_objs) CFRelease(dropped_objs);
    CFRelease(buf_set);
} }
static void big_retired_chunks_flush_ex(int gpu_drained) {
    if (!atomic_load_explicit(&g_big_retire_n, memory_order_acquire)) return;
    NSArray<id<MTLBuffer>> *bufs = nil;
    os_unfair_lock_lock(&g_big_retire_lk);
    if (g_big_retire.count) { bufs = [g_big_retire copy]; [g_big_retire removeAllObjects]; }
    atomic_store_explicit(&g_big_retire_n, 0, memory_order_release);
    os_unfair_lock_unlock(&g_big_retire_lk);
    if (bufs.count) big_drop_chunk_textures(bufs, gpu_drained);
}
static void big_retired_chunks_flush(void) { big_retired_chunks_flush_ex(0); }
static void vspan_drain_ex(uintptr_t lo, uintptr_t hi, int allow_gpu_wait) {
    if (!atomic_load_explicit(&g_dead_span_n, memory_order_acquire)) return;
    int drained = 0;
    @autoreleasepool {
        int can_drain = big_can_drain_now();
        if (can_drain) big_retired_chunks_flush();
        defer_drain();
        res_commit();
        int ov = 0, und = 0; uint64_t bytes = 0;
        os_unfair_lock_lock(&g_mu);
        int alive = vspan_dead_query_locked(lo, hi, &ov, &bytes, &und);
        os_unfair_lock_unlock(&g_mu);
        if (alive && und && can_drain && allow_gpu_wait) {
            uint64_t ws = g_dev ? (uint64_t)g_dev.recommendedMaxWorkingSetSize : 0;
            if (ov || bytes >= (32ull << 20) || res_budget_pressure(res_alloc_bytes_total(), ws) >= 1) {
                drained = 1;
                if (g_cb && on_sub_thread()) {
                    drained = gpu_read_wait(WS_DIAG);
                    up_wait_zero(&g_up_pending, WS_DIAG);
                    args_dirty_all();
                } else if (!g_cb) {
                    mtl_finish_gpu();
                } else {
                    drained = 0;
                }
                if (drained) {
                    @autoreleasepool {
                        NSMutableArray<id<MTLBuffer>> *dead_bufs = [NSMutableArray array];
                        os_unfair_lock_lock(&g_big_retire_lk);
                        if (g_big_retire.count) { [dead_bufs addObjectsFromArray:g_big_retire]; [g_big_retire removeAllObjects]; }
                        atomic_store_explicit(&g_big_retire_n, 0, memory_order_release);
                        os_unfair_lock_unlock(&g_big_retire_lk);
                        os_unfair_lock_lock(&g_mu);
                        vspan_dead_snapshot_locked(dead_bufs);
                        os_unfair_lock_unlock(&g_mu);
                        if (dead_bufs.count) big_drop_chunk_textures(dead_bufs, 1);
                        dead_bufs = nil;
                    }
                    defer_drain_wait();
                    res_commit();
                }
            }
        }
    }
    os_unfair_lock_lock(&g_mu);
    vspan_dead_refresh_locked();
    if (drained) vspan_dead_mark_drained_locked();
    os_unfair_lock_unlock(&g_mu);
}
static void vspan_drain(uintptr_t lo, uintptr_t hi) { vspan_drain_ex(lo, hi, 1); }
// Called from mtl_lookup_why_ex retry: never call gpu_read_wait while g_cb is open (callers such as
// encode_args_, dispatch_, sib_pages_for, ixc_run, and copy_buf hold live encoding state and pointers).
static void vspan_drain_lookup(uintptr_t lo, uintptr_t hi) { vspan_drain_ex(lo, hi, !g_cb); }
// Proactive drain of accumulated retired REACH_SPANs at safe boundaries (mtl_sub_begin when g_cb == nil,
// or pre-pass big_prepare_gmem when gmem_map is about to rebuild over a retired span): prevents virtual
// pool remap bursts from piling up GBs of retired spans in g_deferred across submissions.
static int vspan_dead_over_threshold(void) {
    if (!atomic_load_explicit(&g_dead_span_n, memory_order_acquire)) return 0;
    uint64_t bytes = 0; int und = 0;
    os_unfair_lock_lock(&g_mu);
    vspan_dead_query_locked(0, 0, NULL, &bytes, &und);
    os_unfair_lock_unlock(&g_mu);
    if (!und || !bytes) return 0;
    uint64_t ws = g_dev ? (uint64_t)g_dev.recommendedMaxWorkingSetSize : 0;
    uint64_t thresh = res_budget_pressure(res_alloc_bytes_total(), ws) >= 1 ? (uint64_t)VSPAN_DRAIN_MIN : (uint64_t)VSPAN_SUB_DRAIN_MIN;
    return bytes >= thresh;
}
static void vspan_drain_sub_begin(void) {
    if (vspan_dead_over_threshold()) vspan_drain_ex(0, 0, 1);
}
// Promote a large chunked pool (`mem`) to a single whole-pool buffer without double-wiring prior chunks alongside it:
// drain in-flight GPU work, drop buffer-backed textures viewing the old chunks, remove and release the old chunks via res_commit(), and only then allocate and commit the whole-pool buffer.
// Caller holds no locks and no active command encoder (outside rp_begin / dispatch_enc / enc_c_begin).
static void big_promote(const void *mem, const char *why) { @autoreleasepool {
    os_unfair_lock_lock(&g_mu);
    int idx = big_by_mem(mem);
    if (idx < 0 || g_big[idx].full) { os_unfair_lock_unlock(&g_mu); return; }
    if (!g_big[idx].has_chunks) {
        int n = big_full_locked(&g_big[idx], why);
        if (n >= 0) pool_res(n);
        os_unfair_lock_unlock(&g_mu);
        return;
    }
    os_unfair_lock_unlock(&g_mu);
    int drained = 1;
    if (g_cb && on_sub_thread()) {
        drained = gpu_read_wait(WS_DIAG);
        up_wait_zero(&g_up_pending, WS_DIAG);
        args_dirty_all();
    } else if (!g_cb) {
        mtl_finish_gpu();
    } else {
        drained = 0;
    }
    if (drained) defer_drain_wait();
    uint64_t retired_n = 0, retired_mb = 0;
    @autoreleasepool {
        NSMutableArray<id<MTLBuffer>> *old_bufs = [NSMutableArray array];
        os_unfair_lock_lock(&g_big_retire_lk);
        if (g_big_retire.count) { [old_bufs addObjectsFromArray:g_big_retire]; [g_big_retire removeAllObjects]; }
        atomic_store_explicit(&g_big_retire_n, 0, memory_order_release);
        os_unfair_lock_unlock(&g_big_retire_lk);
        os_unfair_lock_lock(&g_mu);
        idx = big_by_mem(mem);
        if (idx < 0 || g_big[idx].full) {
            os_unfair_lock_unlock(&g_mu);
            if (old_bufs.count) big_drop_chunk_textures(old_bufs, drained);
            return;
        }
        for (int i = 0; i < g_npool; i++)
            if (g_pools[i].key == mem && g_pools[i].reach != REACH_WHOLE && g_pools[i].buf) [old_bufs addObject:g_pools[i].buf];
        os_unfair_lock_unlock(&g_mu);
        if (old_bufs.count) big_drop_chunk_textures(old_bufs, drained);
        NSMutableArray<id<MTLBuffer>> *gone = [NSMutableArray array];
        os_unfair_lock_lock(&g_mu);
        idx = big_by_mem(mem);
        if (idx >= 0 && !g_big[idx].full) big_take_chunks_locked(&g_big[idx], gone);
        if (!drained && gone.count) {
            big_retire_chunks_note(gone);
            pool_gone_release(gone);
        }
        os_unfair_lock_unlock(&g_mu);
        retired_n = gone.count;
        for (id<MTLBuffer> o in gone) retired_mb += o.length;
        if (drained) {
            for (id<MTLBuffer> o in gone) res_remove(o);
            for (id<MTLBuffer> o in old_bufs) res_remove(o);
        }
        old_bufs = nil;
        gone = nil;
    }
    if (drained) res_commit();   // reclaim prior chunks from Metal before allocating the whole-pool buffer
    os_unfair_lock_lock(&g_mu);
    idx = big_by_mem(mem);
    if (idx < 0 || g_big[idx].full) { os_unfair_lock_unlock(&g_mu); return; }
    big_pool *b = &g_big[idx];
    int n = big_new(b, b->a, b->b, b->b, REACH_WHOLE);
    if (n >= 0) {
        b->full = n + 1;
        NSMutableArray<id<MTLBuffer>> *stray = [NSMutableArray array];
        big_take_chunks_locked(b, stray);
        if (stray.count) {
            big_retire_chunks_note(stray);
            pool_gone_release(stray);
        }
        pool_res(b->full - 1);
        static int nl; if (nl++ < 16)
            MLOG("memory pool %p+%llu MB: one buffer of the whole pool (%s); %s %llu prior chunks (%llu MB)", b->mem, (unsigned long long)((b->hi - b->lo) >> 20),
                 why ? why : "unknown length", drained ? "retired" : "defer-retiring", (unsigned long long)retired_n, (unsigned long long)(retired_mb >> 20));
    }
    os_unfair_lock_unlock(&g_mu);
} }
static const void *big_chunk_mem_for_addr(uint64_t addr) {
    if (!addr || !atomic_load_explicit(&g_big_chunked_n, memory_order_relaxed)) return NULL;
    const void *mem = NULL;
    os_unfair_lock_lock(&g_mu);
    int k = big_of(addr);
    if (k >= 0 && !g_big[k].full && g_big[k].has_chunks) {
        uintptr_t blo = 0, bhi = 0;
        if (!big_bbuf_bound(addr, g_big[k].lo, g_big[k].hi, &blo, &bhi)) mem = g_big[k].mem;
    }
    os_unfair_lock_unlock(&g_mu);
    return mem;
}
static void big_prepare_addr(uint64_t addr, const char *why) {
    const void *mem = big_chunk_mem_for_addr(addr);
    if (mem) big_promote(mem, why);
    uintptr_t dlo = 0, dhi = 0;
    if (vspan_needs_drain_addr(addr, &dlo, &dhi)) vspan_drain(dlo, dhi);
}
// On < 6 GiB working sets (8 GB iOS devices), avoid wiring a multi-GB chunked pool whole for DrawElementsIndirect
// when its index buffer is not bounded by a compact NVNbuffer (raw nvnMemoryPoolGetBufferAddress or a giant mega-buffer).
enum { BIG_IND_BBUF_MAX = 64u << 20 };
static int g_big_ind_resolve_force = -1;   // unit-test override (-1: follow small_working_set; 0: off; 1: on)
static int big_ind_should_resolve(uint64_t ibuf) {
    if (!ibuf || !atomic_load_explicit(&g_big_n, memory_order_relaxed)) return 0;
    int on = g_big_ind_resolve_force >= 0 ? g_big_ind_resolve_force
                                          : small_working_set(g_dev ? g_dev.recommendedMaxWorkingSetSize : 0);
    if (!on) return 0;
    int need = 0;
    os_unfair_lock_lock(&g_mu);
    int k = big_of(ibuf);
    if (k >= 0 && !g_big[k].full) {
        uintptr_t blo = 0, bhi = 0;
        if (!big_bbuf_bound(ibuf, g_big[k].lo, g_big[k].hi, &blo, &bhi) ||
            (uint64_t)(bhi - (uintptr_t)ibuf) > BIG_IND_BBUF_MAX)
            need = 1;
    }
    os_unfair_lock_unlock(&g_mu);
    return need;
}
static int big_gmem_needs_promote(void) {
    if (atomic_load_explicit(&g_dead_span_n, memory_order_relaxed) &&
        atomic_load_explicit(&g_pool_gen, memory_order_relaxed) != g_gmem_gen &&
        vspan_dead_over_threshold()) return 1;
    if (!atomic_load_explicit(&g_big_chunked_n, memory_order_relaxed)) return 0;
    int hit = 0;
    os_unfair_lock_lock(&g_mu);
    for (int k = 0; k < g_nbig && !hit; k++)
        if (!g_big[k].full && g_big[k].has_chunks && addr_meets(g_big[k].lo, g_big[k].hi)) hit = 1;
    os_unfair_lock_unlock(&g_mu);
    return hit;
}
static void big_prepare_gmem(void) {
    if (atomic_load_explicit(&g_dead_span_n, memory_order_relaxed) &&
        atomic_load_explicit(&g_pool_gen, memory_order_relaxed) != g_gmem_gen &&
        vspan_dead_over_threshold()) vspan_drain(0, 0);
    if (!atomic_load_explicit(&g_big_chunked_n, memory_order_relaxed)) return;
    const void *mems[BIG_MAX]; int nm = 0;
    os_unfair_lock_lock(&g_mu);
    for (int k = 0; k < g_nbig && nm < BIG_MAX; k++)
        if (!g_big[k].full && g_big[k].has_chunks && addr_meets(g_big[k].lo, g_big[k].hi)) mems[nm++] = g_big[k].mem;
    os_unfair_lock_unlock(&g_mu);
    for (int i = 0; i < nm; i++) big_promote(mems[i], "raw global memory's pool table");
}
static id<MTLTexture> tbuf_as_2d_ex(int tid, id<MTLTexture> t, int dpf, uint64_t *rid, uint32_t *bias, int *cacheable, int lead_in) {
    if (cacheable) *cacheable = 0;
    if (tid < 0 || tid >= g_ntreg || !g_treg[tid].ok) return nil;
    const tex_t *tt = &g_treg[tid].t; MTLPixelFormat vf = tbuf_view_format(t.pixelFormat, dpf);
    // the texture's own offset and width: its view starts the elements of tbuf_lead before it
    id<MTLTexture> root = t; while (root.parentTexture) root = root.parentTexture;
    int bw, bh; uint32_t bpb = (uint32_t)nvn_fmt_bpb(tt->d.format, &bw, &bh), lead = lead_in >= 0 ? (uint32_t)lead_in : tbuf_lead(tid, t), w, h, row;
    id<MTLBuffer> buf = root.buffer;
    uint64_t goff = root.bufferOffset + (uint64_t)lead * bpb, gn = t.width - lead, gvf = vf; void *gbuf = (__bridge void *)buf;
    if (bias) { *bias = lead; goff = root.bufferOffset; gn = t.width; }   // live rows: the shader moves the linear coordinate before wrapping it
    unsigned gi = (unsigned)((((uintptr_t)gbuf >> 4) ^ goff * 0x9E3779B97F4A7C15ull ^ gn * 31 ^ gvf) >> 7) % TB2_WAYS;
    if (g_tb2_gone[gi].v && g_tb2_gone[gi].buf == gbuf && g_tb2_gone[gi].off == goff && g_tb2_gone[gi].n == gn && g_tb2_gone[gi].vf == gvf) { g_tb2_binds++; *rid = g_tb2_gone[gi].rid; if (cacheable) *cacheable = 1; return (__bridge id<MTLTexture>)g_tb2_gone[gi].v; }
    uint64_t ra = vc_addr(root); vc_set *s = nvn_hm_get(&g_vc, &ra);   // kept with the buffer texture the rows are of
    if (s && s->rows) {   // the rows hold what the buffer they view holds, whichever descriptor asks: Unreal Engine 5.4's vertex factories register new ones over the same memory, and comparing the texture as well made a new view per bind (Yoshi and the Mysterious Book: 14.7 million over 14.8 million binds)
        id<MTLTexture> rv = (__bridge id<MTLTexture>)s->rows;
        if (s->rows_src == gbuf && s->rows_off == goff && rv.pixelFormat == vf && s->rows_n == gn) { g_tb2_binds++; *rid = s->rows_rid; if (cacheable) *cacheable = 1; return rv; }
    }
    NSUInteger al = tbuf_align([g_dev minimumLinearTextureAlignmentForPixelFormat:t.pixelFormat]);
    int rows = buf && bw == 1 && bh == 1 && nvn_tbuf_rows((uint32_t)gn, bpb, (uint32_t)al, &w, &h, &row);
    if (rows && goff % al) {   // the rows are fine, the pool offset is not: read them from an aligned copy (tbuf_rows_copy)
        id<MTLTexture> sv = tbuf_rows_copy(t, buf, goff, vf, w, h, row, al, rid);
        if (sv) { g_tb2_binds++; return sv; }
    }
    if (!rows || goff % al) {
        if (!g_tb2_fail++) MLOG("[RED] texture buffer (texture ID %d, %llu elements of format %#x at pool offset %llu) has no 2D-row form for a wrapped 1D fetch: the slot reads 0", tid, (unsigned long long)gn, tt->d.format, (unsigned long long)goff);
        return nil;
    }
    // The rows are whole, the elements need not fill the last one, and a pool may end with them: Metal refuses a view past the buffer, so the rows are then of a second mapping of the same
    // pages with zeros after them. Dropping the row instead lost the elements in it (The Adventures of Elliot: The Millennium Tales: the last 7,380 vertex tangents of a floor)
    id<MTLBuffer> vb = buf; size_t voff = (size_t)goff;
    if (goff + (uint64_t)row * h > buf.length) {
        id<MTLBuffer> ab = nvn_rows_alias(g_dev, buf, (size_t)goff, (size_t)row * h, &voff);
        if (ab) {
            int had_alias = (resource_vis() & MTL4VisibilityOptionResourceAlias) != 0;
            rows_alias_attach(ab, buf);
            vb = ab; res_add(ab);
            if (!had_alias && g_cb_enc) [(id<MTL4CommandEncoder>)g_cb_enc barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()];
        } else {
            RED_ONCE(193, "the last 2D row of a texture buffer (%ux%u, row %u) ends past its pool's buffer (offset %#llx of %#lx), which cannot be mapped again: its elements read 0", w, h, row, (unsigned long long)goff, (unsigned long)buf.length);
            while (h > 1 && goff + (uint64_t)row * h > buf.length) h--;
            if (goff + (uint64_t)row * h > buf.length) return nil;
        }
    }
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:vf width:w height:h mipmapped:NO];
    d.resourceOptions = vb.resourceOptions; d.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> v = [vb newTextureWithDescriptor:d offset:voff bytesPerRow:row];
    if (!v) { if (!g_tb2_fail++) MLOG("[RED] cannot create the 2D-row form of a texture buffer: %ux%u format %lu row %u bytes at pool offset %llu", w, h, (unsigned long)t.pixelFormat, row, (unsigned long long)goff); if (vb != buf) defer_obj_release(vb); return nil; }
    if (!g_tb2_made++) MLOG("texture buffer read by wrapped 1D fetches: bound as %ux%u rows of %u bytes (texture ID %d, %llu elements; first case)", w, h, row, tid, (unsigned long long)gn);
    res_add(v);
    *rid = v.gpuResourceID._impl; g_tb2_binds++;
    if ((s = vc_set_for(root, tt->pool))) { vc_rows_drop(s); s->rows = (void *)CFBridgingRetain(v); s->rows_src = gbuf; s->rows_off = goff; s->rows_rid = *rid; s->rows_n = gn; }
    else {   // a texture the owner no longer holds: kept by what they view, which descriptors of other textures over the same memory share
        if (g_tb2_gone[gi].v) tb2_retire(g_tb2_gone[gi].v, g_tb2_gone[gi].buf);
        else g_tb2_gone_n++;
        g_tb2_gone[gi].buf = gbuf; g_tb2_gone[gi].off = goff; g_tb2_gone[gi].n = gn; g_tb2_gone[gi].vf = gvf; g_tb2_gone[gi].rid = *rid; g_tb2_gone[gi].v = (void *)CFBridgingRetain(v);
    }
    if (cacheable) *cacheable = 1;
    return v;
}
static id<MTLTexture> tbuf_as_2d(int tid, id<MTLTexture> t, int dpf, uint64_t *rid, uint32_t *bias) {
    return tbuf_as_2d_ex(tid, t, dpf, rid, bias, NULL, -1);
}
static id<MTLTexture> tbuf_rows_binding(int tid, id<MTLTexture> t, const nvn_rbind *b, int k, uint32_t *tbias, uint64_t *rid) {
    if (!t || t.textureType != MTLTextureTypeTextureBuffer || b->dtt != MTLTextureType2D || !(b->f1d || b->kind == NVN_RB_TEXU)) return t;
    uint32_t *bias = tbias && b->tbx ? tbias + b->tbx - 1 + k : NULL;
    uint32_t lead = tbuf_lead(tid, t);
    uint32_t width = (uint32_t)(t.width - lead);
    if (bias) bias[b->n ? b->n : 1] = width;
    int cacheable = 0;
    id<MTLTexture> v = tbuf_as_2d_ex(tid, t, b->dpf, rid, bias, &cacheable, (int)lead);
    if (v && cacheable && tid >= 0 && tid < g_ntreg && g_treg[tid].ok) {
        treg_t *r = &g_treg[tid];
        if (r->rows != (__bridge void *)v) {
            if (r->rows) { defer_obj_unref((__bridge id)r->rows); CFRelease(r->rows); }
            r->rows = (void *)CFBridgingRetain(v);
        }
        r->rows_of = (__bridge void *)t; r->rows_rid = *rid;
        r->rows_lead = lead; r->rows_w = width; r->rows_dpf = b->dpf; r->rows_biased = (uint8_t)(bias != NULL);
        r->rows_tt = (uint8_t)v.textureType; r->rows_pf = (uint32_t)v.pixelFormat;
    }
    return v;
}
static inline __attribute__((always_inline)) void *tbuf_rows_fast(int tid, void *tv, const nvn_rbind *b, int k, uint32_t *tbias, uint64_t *rid, uint8_t *vtt, uint32_t *vpf) {
    uint32_t *bias = tbias && b->tbx ? tbias + b->tbx - 1 + k : NULL;
    if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok) {
        const treg_t *r = &g_treg[tid];
        if (__builtin_expect(r->rows && r->rows_of == tv && r->rows_dpf == b->dpf &&
                             (!r->rows_lead || r->rows_biased == (uint8_t)(bias != NULL)), 1)) {
            if (bias) { bias[0] = r->rows_lead; bias[b->n ? b->n : 1] = r->rows_w; }
            *rid = r->rows_rid;
            if (vtt) *vtt = r->rows_tt;
            if (vpf) *vpf = r->rows_pf;
            g_tb2_binds++;
            return r->rows;
        }
    }
    id<MTLTexture> v = tbuf_rows_binding(tid, (__bridge id<MTLTexture>)tv, b, k, tbias, rid);
    if (!v) return NULL;
    if (vtt) *vtt = (uint8_t)v.textureType;
    if (vpf) *vpf = (uint32_t)v.pixelFormat;
    return (__bridge void *)v;
}
void mtl_tb2_stats(uint64_t *binds, uint64_t *made, uint64_t *fail, uint64_t *copy, uint64_t *copy_bytes) { *binds = g_tb2_binds; *made = g_tb2_made; *fail = g_tb2_fail; *copy = g_tb2_copy; *copy_bytes = g_tb2_copy_bytes; }
// The ID stays registered, as in the game's texture pool, but its storage is gone: nothing may make its texture until the game registers the ID again. A descriptor costs nothing
// until a shader samples through it, so a game may leave such an ID in a slot a draw binds and does not read, and a walk over every ID (pool_gpu) reaches them all. Unlike the pool
// object's magic this holds when a new pool takes the old object's address, and it cannot race nvnMemoryPoolFinalize: that sets it under g_rmu before it tears anything down and before
// the game can free the object, so for a reader holding g_rmu an ID not marked names a pool object that still exists. Under g_rmu
// Every view the ID caches goes (treg_drop_views), as at a full unregister, behind the open submission's fence: a gone ID is read as the dummy, so nothing reaches them until a
// registration makes them again. It released only the primary view, and the image view when there was one: the type-compatible view (tex_fit) and the pool tables' views (pool_fit)
// kept their texture, a pool-backed one the whole pool buffer, until the ID was registered with other data (PR #923; registering the same data keeps the views)
// Index of implicit (non-NVN_TEXTURE_FLAGS_IMAGE) resolution-family-shaped registrations by (pool, off), under g_rmu,
// so Ounce image_prepare_shader inspects only live compressed families in O(|g_comp_fams|) instead of scanning g_treg.
typedef struct { uint64_t pool; int64_t off; } imshape_key;
typedef struct { int *ids; uint32_t n, cap; } imshape_bucket;
static nvn_hmap g_imshape_treg = {.klen = sizeof(imshape_key)};
static int imshape_treg_wants(const tex_t *t) {
    return image_shape(t) && !(t->d.flags & NVN_TEXTURE_FLAGS_IMAGE) && !fmt_compressed(t->d.format) && !fmt_depth(t->d.format);
}
static void imshape_treg_idx(int id_, const tex_t *t, int add) {
    if (id_ < 0 || !imshape_treg_wants(t)) return;
    imshape_key k = {(uint64_t)(uintptr_t)t->pool, t->off};
    imshape_bucket *b = nvn_hm_get(&g_imshape_treg, &k);
    if (add) {
        if (!b) { b = calloc(1, sizeof *b); if (!b) MDIE("image-shape registration index allocation failed"); nvn_hm_put(&g_imshape_treg, &k, b); }
        for (uint32_t i = 0; i < b->n; i++) if (b->ids[i] == id_) return;
        if (b->n == b->cap) { b->cap = b->cap ? b->cap * 2 : 4; b->ids = realloc_or_die(b->ids, b->cap * sizeof *b->ids, "image-shape registration bucket"); }
        b->ids[b->n++] = id_;
    } else if (b) {
        for (uint32_t i = 0; i < b->n; i++) if (b->ids[i] == id_) {
            b->ids[i] = b->ids[--b->n];
            if (!b->n) { nvn_hm_del(&g_imshape_treg, &k); free(b->ids); free(b); }
            return;
        }
    }
}
static void treg_gone(treg_t *r) {
    int was = r->gone;
    if (!was) { reg_bump((int)(r - g_treg), 0); bcp_idx((int)(r - g_treg), &r->t, 0); ua_reg_idx((int)(r - g_treg), &r->t, 0); imshape_treg_idx((int)(r - g_treg), &r->t, 0); }   // its pool table entries become the dummy: the tables take the ID again (pool_gpu); no pair side while its storage is gone
    r->gone = 1;
    if (!was) fbc_gen_bump_live();
    treg_drop_views(r);
    treg_drop_stand(r);
}
static void treg_pool_unlink(int id_) {
    treg_t *r = &g_treg[id_];
    if (!r->in_pool) return;
    uint64_t pk = (uint64_t)(uintptr_t)r->t.pool;
    if (r->pool_prev) g_treg[r->pool_prev - 1].pool_next = r->pool_next;
    else if (r->pool_next) nvn_hm_put(&g_treg_pool, &pk, (void *)(uintptr_t)r->pool_next);
    else nvn_hm_del(&g_treg_pool, &pk);
    if (r->pool_next) g_treg[r->pool_next - 1].pool_prev = r->pool_prev;
    r->pool_prev = r->pool_next = 0;
    r->in_pool = 0;
}
static void treg_pool_link(int id_) {
    treg_t *r = &g_treg[id_];
    if (!r->ok || r->gone || !r->t.pool || r->in_pool) return;
    uint64_t pk = (uint64_t)(uintptr_t)r->t.pool;
    int head = (int)(uintptr_t)nvn_hm_get(&g_treg_pool, &pk);
    r->pool_prev = 0; r->pool_next = head;
    if (head) g_treg[head - 1].pool_prev = id_ + 1;
    nvn_hm_put(&g_treg_pool, &pk, (void *)(uintptr_t)(id_ + 1));
    r->in_pool = 1;
}
static void treg_finalize_pool(const void *pool, void (^drop_owner)(const uint64_t *gone_sers, size_t ngone)) {
    uint64_t stack_sers[64], *sers = stack_sers;
    size_t ns = 0, cap = sizeof stack_sers / sizeof stack_sers[0];
    os_unfair_lock_lock(&g_rmu);
    vc_drop_pool(pool);
    uint64_t pk = (uint64_t)(uintptr_t)pool;
    for (int k = (int)(uintptr_t)nvn_hm_del(&g_treg_pool, &pk); k;) {
        treg_t *r = &g_treg[k - 1];
        k = r->pool_next;
        r->pool_prev = r->pool_next = 0;
        r->in_pool = 0;
        if (!r->ok || (const void *)r->t.pool != pool) continue;
        if (r->t.serial) {
            if (ns == cap) {
                size_t nc = cap * 2;
                uint64_t *nb = sers == stack_sers ? malloc(nc * sizeof *nb) : realloc(sers, nc * sizeof *nb);
                if (!nb) MDIE("finalized pool descriptor serial list");
                if (sers == stack_sers) memcpy(nb, stack_sers, ns * sizeof *nb);
                sers = nb; cap = nc;
            }
            sers[ns++] = r->t.serial;
        }
        treg_gone(r);
    }
    if (drop_owner) drop_owner(sers, ns);
    os_unfair_lock_unlock(&g_rmu);
    if (sers != stack_sers) free(sers);
}
static void treg_drop_unmap_range(const void *pool, int64_t lo, int64_t hi) {
    uint64_t *sers = NULL; uint32_t nser = 0; int dropped_held_buf = 0;
    os_unfair_lock_lock(&g_rmu);
    os_unfair_lock_lock(&g_smu);
    own_pool_unmap_range_locked(pool, lo, hi, &sers, &nser, &dropped_held_buf);
    os_unfair_lock_unlock(&g_smu);
    for (uint32_t i = 0; i < nser; i++)
        for (int k = (int)(uintptr_t)nvn_hm_get(&g_treg_serial, &sers[i]); k; k = g_treg[k - 1].next)
            treg_drop_views(&g_treg[k - 1]);
    if (dropped_held_buf) {
        // Retired NVN_TEXTURE_TARGET_BUFFER descriptors live in g_alias without g_ghost, so own_pool_unmap_range_locked cannot list their serials.
        // Drop their cached views and emit targeted notes here (without setting evicted or clearing pool_seen) instead of triggering a full own_epoch(),
        // which would otherwise make treg_drop_transient_all(1) mistake the virtual-page remap for an idle/takeover eviction and defer the live buffer to dummy.
        uint64_t pk = (uint64_t)(uintptr_t)pool;
        for (int k = (int)(uintptr_t)nvn_hm_get(&g_treg_pool, &pk); k; k = g_treg[k - 1].pool_next) {
            treg_t *r = &g_treg[k - 1];
            if (!r->ok || r->gone || !r->view || r->t.d.target != NVN_TEXTURE_TARGET_BUFFER) continue;
            int64_t rlo = r->t.off, rhi = rlo + (int64_t)r->t.L.size;
            if (rhi <= lo || rlo >= hi) continue;
            treg_drop_views(r); r->transient_sub = 0;
            if (r->t.serial) own_note(r->t.serial);
            else reg_bump(k - 1, 0);
        }
    }
    os_unfair_lock_unlock(&g_rmu);
    free(sers);
}
// Which texture IDs shaders read through a pool (dmsh_reflect.py pool_arrays): a bitmap the shaders set, one bit an ID, which the host folds into g_seen_done at each submission. A handle read from game
// memory may name any registered texture, and only the GPU knows which, so without this every texture had to be made in case it is read (pool_gpu)
enum { POOL_SEEN_WORDS = (1u << 20) / 32 };
static __strong id<MTLBuffer> g_seen_buf; static uint32_t g_seen_done[POOL_SEEN_WORDS]; static uint32_t g_seen_todo[POOL_SEEN_WORDS]; static uint64_t g_seen_sub = ~0ull;
static inline int pool_seen(int id_) { return id_ >= 0 && (g_seen_done[(unsigned)id_ >> 5] >> (id_ & 31) & 1); }
// The bitmap has one section per texture type of the table read (a table's head names its own: pool_seen_gpu_t), so the host knows through which type a shader read an ID: a table of
// another type than the ID's texture holds a view of it (pool_fit) only when a shader read the ID through that type. A shader reads each table through handles of the type of its
// texture instruction, so a mark in a section is a read of that type, not a probe. 2D tables use section 0, the bitmap's start; pool_seen is any section's mark
enum { POOL_SEEN_TYPES = 10 };   // MTLTextureType 1D (0) to TextureBuffer (9)
static inline unsigned seen_sec(int dtt) { return dtt == (int)MTLTextureType2D ? 0u : dtt == 0 ? (unsigned)MTLTextureType2D : (unsigned)dtt; }
_Alignas(8) static uint32_t g_seen_typed[POOL_SEEN_TYPES][POOL_SEEN_WORDS];   // the marks by section, folded at each submission as g_seen_done is
static inline int pool_seen_t(int id_, int dtt) {
    if (dtt < 0 || dtt >= POOL_SEEN_TYPES) return pool_seen(id_);
    return id_ >= 0 && id_ < (int)(POOL_SEEN_WORDS * 32) && (g_seen_typed[seen_sec(dtt)][(unsigned)id_ >> 5] >> (id_ & 31) & 1);
}
// An emptied ID has not been read: what the game puts into it next is another use (mtl_reg_tex)
static void pool_seen_clear(int id_) {
    if (id_ < 0 || id_ >= (int)(POOL_SEEN_WORDS * 32)) return;
    uint32_t b = 1u << (id_ & 31);
    g_seen_done[(unsigned)id_ >> 5] &= ~b;
    g_seen_todo[(unsigned)id_ >> 5] &= ~b;
    for (unsigned s_ = 0; s_ < POOL_SEEN_TYPES; s_++) {
        g_seen_typed[s_][(unsigned)id_ >> 5] &= ~b;
        if (g_seen_buf) atomic_fetch_and((_Atomic uint32_t *)g_seen_buf.contents + s_ * POOL_SEEN_WORDS + ((unsigned)id_ >> 5), ~b);
    }
}
// The ID now holds a texture of another type: the marks of the types shaders read it through were the old texture's, and kept they made the next walk report the new one as read
// through them (Resident Evil 4 puts its 1x1 default texture into the IDs of the 256x256 cubes it lets go, and a 3D texture into an ID a 2D one had: "[pool-type] … read through a
// type 5 texture pool table" the frame after, nine times over the opening). The read mark itself stays (see mtl_reg_tex); a shader that reads the new texture through a type marks it again
static void pool_seen_retype(int id_) {
    if (id_ < 0 || id_ >= (int)(POOL_SEEN_WORDS * 32)) return;
    uint32_t b = 1u << (id_ & 31);
    for (unsigned s_ = 0; s_ < POOL_SEEN_TYPES; s_++) {
        g_seen_typed[s_][(unsigned)id_ >> 5] &= ~b;
        if (g_seen_buf) atomic_fetch_and((_Atomic uint32_t *)g_seen_buf.contents + s_ * POOL_SEEN_WORDS + ((unsigned)id_ >> 5), ~b);
    }
}
static _Atomic uint64_t g_pm_on_until = 2;   // keep dm_pool_mark active through this frame (startup, active streaming bursts)
static uint64_t g_pm_warm_streak, g_pm_warm_last, g_pm_warm_cool_until;
static uint64_t g_pm_tu_probe_frame, g_pm_tu_probe_fence;   // 1-frame mark-ON probe before tu_pass() runs
static int g_pm_skipped_since_tu;
static void pool_mark_warm(uint64_t frames) {
    uint64_t f = atomic_load(&g_cur_frame);
    if (f > 60) {
        // After startup, cap consecutive warm extensions to 2 frames with a 6-frame cooldown so steady
        // open-world streaming cannot pin dm_pool_mark / pm_mark_draw permanently ON every frame.
        if (f < g_pm_warm_cool_until) return;
        if (f == g_pm_warm_last + 1) {
            if (++g_pm_warm_streak >= 2) { g_pm_warm_cool_until = f + 6; g_pm_warm_streak = 0; return; }
        } else if (f > g_pm_warm_last + 1) {
            g_pm_warm_streak = 0;
        }
        g_pm_warm_last = f;
    }
    uint64_t want = f + frames;
    uint64_t cur = atomic_load_explicit(&g_pm_on_until, memory_order_relaxed);
    while (want > cur && !atomic_compare_exchange_weak_explicit(&g_pm_on_until, &cur, want, memory_order_relaxed, memory_order_relaxed)) {}
}
// The NVN target a registration is read as: its view's, if the view sets one
static int tex_reg_target_of(const tex_t *t, const view_t *v) { return v && v->set_target ? (int)v->target : t->d.target; }
static int tex_reg_target(const treg_t *r) { return tex_reg_target_of(&r->t, r->has_v ? &r->v : NULL); }
void mtl_reg_tex_gone(int tid) {
    os_unfair_lock_lock(&g_rmu);
    if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok) treg_gone(&g_treg[tid]);
    os_unfair_lock_unlock(&g_rmu);
}
static int treg_log_want(void) {
    static int want = -2;
    if (want == -2) { const char *e = getenv("DM_NVN_TREG_ID"); want = e ? atoi(e) : -1; }
    return want;
}
static int reg_tex_locked_ex(int id_, const tex_t *t, const view_t *v, int bump_fbc) {   // caller holds g_rmu; 1: the ID already held this, -1: it was empty and stays so, or is negative
    if (id_ < 0 || (!t && (id_ >= g_ntreg || !g_treg[id_].ok))) return -1;
    if (id_ >= g_ntreg) {
        int n = id_ + 1024;
        g_treg = realloc_or_die(g_treg, n * sizeof *g_treg, "the texture registrations");
        memset(g_treg + g_ntreg, 0, (n - g_ntreg) * sizeof *g_treg);
        int nw = (n + 63) / 64;
        if (nw > g_ntreg_occ) {
            g_treg_occ = realloc_or_die(g_treg_occ, (size_t)nw * sizeof *g_treg_occ, "the texture registration bitmap");
            memset(g_treg_occ + g_ntreg_occ, 0, (size_t)(nw - g_ntreg_occ) * sizeof *g_treg_occ);
            g_ntreg_occ = nw;
        }
        g_ntreg = n;
    }
    // Registering what the ID already holds changes nothing: its view and the registration generation stay (the lookup still checks the base texture). About 1 in 6 of the
    // registrations KTGL (Age of Calamity) makes before every bind repeat the ID's texture; the rest cycle textures through its IDs (the view cache below, vc_get)
    treg_t *rr = &g_treg[id_];
    int same = t && rr->ok && rr->has_v == (v != NULL) &&
               rr->t.serial == t->serial && rr->t.magic == t->magic && rr->t.pool == t->pool && rr->t.mem == t->mem && rr->t.off == t->off &&
               rr->t.has_layout == t->has_layout && rr->t.set_swz == t->set_swz && rr->t.stencil == t->stencil && rr->t.swz == t->swz &&
               !memcmp(&rr->t.d, &t->d, sizeof t->d) &&
               rr->t.L.size == t->L.size && rr->t.L.layer_size == t->L.layer_size && rr->t.L.align == t->L.align &&
               rr->t.L.layers == t->L.layers && rr->t.L.bpb == t->L.bpb && rr->t.L.tileH == t->L.tileH && rr->t.L.tileD == t->L.tileD &&
               !memcmp(rr->t.layout, t->layout, sizeof t->layout) &&
               (!v || !memcmp(&rr->v, v, sizeof *v));
    int was_gone = rr->gone;
    if (was_gone) { rr->gone = 0; reg_bump(id_, 0); if (rr->ok) { bcp_idx(id_, &rr->t, 1); ua_reg_idx(id_, &rr->t, 1); imshape_treg_idx(id_, &rr->t, 1); if (same) treg_pool_link(id_); } }   // registered again (pool storage made anew), even with the same data; a pair side again
    if (!same) {
        // The read mark (pool_seen) is the ID's: shaders read an ID, whatever texture the game puts into it, so the mark stays while the ID holds a texture and the next walk makes the new
        // one under the read budget (POOL_REQ_BYTES). Cleared on every change, it left a streamed replacement to the walk's room (pool_room), which is 0 once pool_budget() is spent:
        // Ocarina of Time allocates 15-18 GB against a 909 MB budget on a 24 GB Mac, and when its streaming replaced the 17 textures of the castle town wall's material set (3-7 MB each,
        // each step registered twice, 4-5 frames apart), each registration's first read found the dummy, and the wall, the rocks and the trees drew black for one frame, twice (PR #2022).
        // A render target no pass has written stays the dummy all the same (pool_unwritten_target). A texture streamed into an ID no shader has read yet holds its stand-in until its first read (pool_stand, issue #1969).
        // An empty slot (!rr->ok) has no live texture whose read history should carry over (e.g. a shader read of an unregistered slot, a finalized pool's range reused by another pool, or a late GPU mark after a move), so first registration starts clean.
        reg_bump(id_, 0); if (!t || !rr->ok) pool_seen_clear(id_); else if (tex_reg_target(rr) != tex_reg_target_of(t, v)) pool_seen_retype(id_);
        treg_unlink(id_); treg_pool_unlink(id_); treg_drop_views(rr); treg_drop_stand(rr);
        rr->tt1 = 0; rr->reg_frame = atomic_load(&g_cur_frame);
        if (rr->ok) { bcp_idx(id_, &rr->t, 0); ua_reg_idx(id_, &rr->t, 0); imshape_treg_idx(id_, &rr->t, 0); }
        rr->ok = t != NULL;
        if (t) g_treg_occ[(unsigned)id_ >> 6] |= 1ull << (id_ & 63);
        else g_treg_occ[(unsigned)id_ >> 6] &= ~(1ull << (id_ & 63));
        if (t) rr->t = *t; rr->has_v = v != NULL; if (v) rr->v = *v;
        if (t) treg_pool_link(id_);
        if (t && tex_reg_target_of(t, v) == NVN_TEXTURE_TARGET_RECTANGLE) atomic_store_explicit(&g_has_rect_tex, 1, memory_order_relaxed);
        if (t && t->d.target == NVN_TEXTURE_TARGET_BUFFER) atomic_store_explicit(&g_has_tbuf_tex, 1, memory_order_release);
        if (t) { bcp_idx(id_, t, 1); ua_reg_idx(id_, t, 1); imshape_treg_idx(id_, t, 1); }   // a side of a compressed-alias pair, found by its storage
        rr->retired = 0; rr->transient_sub = 0; rr->evicted = 0; rr->used = 0; rr->used_sub = 0;
        if (t && t->serial) {
            rr->retired = !own_tex_live(t->serial);
            rr->next = (int)(uintptr_t)nvn_hm_get(&g_treg_serial, &t->serial);
            if (rr->next) g_treg[rr->next - 1].prev = id_ + 1;
            os_unfair_lock_lock(&g_treg_ser_lk);
            nvn_hm_put(&g_treg_serial, &t->serial, (void *)(uintptr_t)(id_ + 1));
            os_unfair_lock_unlock(&g_treg_ser_lk);
        }
    }
    // The scan can remove a gone ID before an identical registration revives it.
    if ((!same || was_gone) && t && !rr->sp && t->pool && nvn_sparse_pool(t->pool)) {
        if (g_ntreg_sp == g_treg_sp_cap) { g_treg_sp_cap = g_treg_sp_cap ? g_treg_sp_cap * 2 : 256; g_treg_sp = realloc_or_die(g_treg_sp, g_treg_sp_cap * sizeof *g_treg_sp, "the sparse texture IDs"); }
        g_treg_sp[g_ntreg_sp++] = id_; rr->sp = 1;
    }
    if (!same && id_ < (1 << 20)) {
        treg_span_t *sp = &g_tspan[id_];
        uint32_t seq = atomic_load_explicit(&sp->seq, memory_order_relaxed);
        atomic_store_explicit(&sp->seq, seq + 1u, memory_order_relaxed);
        atomic_thread_fence(memory_order_release);
        atomic_store_explicit(&sp->ser, t ? t->serial : 0, memory_order_relaxed);
        atomic_store_explicit(&sp->mem, t ? (uint64_t)t->mem : 0, memory_order_relaxed);
        atomic_store_explicit(&sp->sz, t ? t->L.size : 0, memory_order_relaxed);
        atomic_store_explicit(&sp->seq, seq + 2u, memory_order_release);
        atomic_store_explicit(&g_tloc[id_], tex_loc_tag(t), memory_order_release);
        atomic_store_explicit(&g_tser[id_], t ? t->serial : 0, memory_order_release);
    }
    if (bump_fbc && (!same || was_gone)) fbc_gen_bump();
    return same;
}
static int reg_tex_locked(int id_, const tex_t *t, const view_t *v) { return reg_tex_locked_ex(id_, t, v, 1); }
void mtl_unreg_tex_range(int base, int count) {
    if (count <= 0) return;
    int64_t lo64 = base < 0 ? 0 : (int64_t)base;
    int64_t hi64 = (int64_t)base + (int64_t)count;
    if (hi64 <= lo64) return;
    int want = treg_log_want(), logged_want = 0, any = 0;
    os_unfair_lock_lock(&g_rmu);
    int lo = (int)lo64;
    int hi = hi64 > g_ntreg ? g_ntreg : (int)hi64;
    if (lo < hi) {
        int wi0 = lo >> 6, wi1 = (hi - 1) >> 6;
        for (int wi = wi0; wi <= wi1; wi++) {
            uint64_t mask = ~0ull;
            if (wi == wi0) mask &= ~0ull << (lo & 63);
            if (wi == wi1 && (hi & 63)) mask &= (1ull << (hi & 63)) - 1;
            uint64_t w = g_treg_occ[wi] & mask;
            while (w) {
                int bit = __builtin_ctzll(w);
                w &= w - 1;
                int id_ = (wi << 6) + bit;
                if (reg_tex_locked_ex(id_, NULL, NULL, 0) >= 0) {
                    any = 1;
                    if (id_ == want) logged_want = 1;
                }
            }
        }
        if (any) fbc_gen_bump();
    }
    os_unfair_lock_unlock(&g_rmu);
    if (logged_want)
        MLOG("TREG id %d frame %llu → ser=0 0x0 format=0x0 target -1 levels 0 view 0 (levels 0:0+0 layers 0:0+0 target 0:0)",
             want, (unsigned long long)atomic_load(&g_cur_frame));
}
void mtl_reg_tex(int tid, const tex_t *t, const view_t *v) {
    os_unfair_lock_lock(&g_rmu);
    const int same = reg_tex_locked(tid, t, v);
    os_unfair_lock_unlock(&g_rmu);
    if (same < 0) return;
    // Both lines below give the view's levels and layers as pool_first_read does, "set:first+count", and its target as "set:target": the guest's values (count 0: the rest; a 2D
    // view or a 3D texture still has one layer, tex_by_id_ref), which say which levels a draw through this ID samples
    {   // DM_NVN_TREG_ID=n logs every registration of texture ID n: what it holds from then on, and when (the frame being recorded)
        if (treg_log_want() == tid) MLOG("TREG id %d frame %llu %s ser=%llu %ux%u format=%#x target %d levels %u view %d (levels %d:%u+%u layers %d:%u+%u target %d:%d)", tid, (unsigned long long)atomic_load(&g_cur_frame), same ? "(the same)" : "→",
                              t ? (unsigned long long)t->serial : 0ull, t ? t->d.width : 0, t ? t->d.height : 0, t ? t->d.format : 0, t ? (int)t->d.target : -1, t ? t->d.levels : 0, v != NULL,
                              v ? v->set_levels : 0, v ? v->base_level : 0, v ? v->nlevels : 0, v ? v->set_layers : 0, v ? v->min_layer : 0, v ? v->nlayers : 0, v ? v->set_target : 0, v ? v->target : 0);
    }
    {   // DM_NVN_TEXINFO=WxH also logs registrations of textures of that size: the channel swizzle from the builder and from the view, and the view's levels
        static int ti = -1; static uint32_t tw, th; static uint64_t n;
        if (ti < 0) { const char *e = getenv("DM_NVN_TEXINFO"); ti = e && sscanf(e, "%ux%u", &tw, &th) == 2; }
        if (ti && t && t->d.width == tw && t->d.height == th && (n++ < 40 || n % 600 == 0))
            MLOG("TEXINFO register id %d ser=%llu format=%#x levels %u creation swizzle %d:%d%d%d%d view %d view swizzle %d:%d%d%d%d view format %d:%#x view levels %d:%u+%u layers %d:%u+%u target %d:%d",
                 tid, (unsigned long long)t->serial, t->d.format, t->d.levels,
                 t->set_swz, t->swz & 7, t->swz >> 3 & 7, t->swz >> 6 & 7, t->swz >> 9 & 7, v != NULL, v ? v->set_swizzle : 0, v ? v->swz[0] : 0, v ? v->swz[1] : 0, v ? v->swz[2] : 0, v ? v->swz[3] : 0,
                 v ? v->set_format : 0, v ? v->format : 0, v ? v->set_levels : 0, v ? v->base_level : 0, v ? v->nlevels : 0, v ? v->set_layers : 0, v ? v->min_layer : 0, v ? v->nlayers : 0,
                 v ? v->set_target : 0, v ? v->target : 0);
    }
}
// RegisterImage explicitly declares image use. Keep that intent in the host snapshot without changing the guest texture or forcing every render target to lose Metal's compression.
// If it already has a backing, image_prepare
// adds the usage before the first draw / dispatch that uses this descriptor, preserving the previous GPU content through tex_upgrade.
void mtl_reg_image(int tid, const tex_t *t, const view_t *v) {
    if (!t) { mtl_reg_tex(tid, NULL, v); return; }
    tex_t image = *t; image.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
    mtl_reg_tex(tid, &image, v);
}
void mtl_reg_samp(int sid, const samp_par *sp) {
    int id_ = sid; if (id_ < 0) return;
    void *old[6]; int nold = 0;
    os_unfair_lock_lock(&g_rmu);
    if (!sp && (id_ >= g_nsreg || !g_sreg_ok[id_])) { os_unfair_lock_unlock(&g_rmu); return; }
    // NOLINTNEXTLINE(bugprone-suspicious-memory-comparison) -- nvn_obj.h asserts that samp_par has no padding. Only bit-identical descriptors reuse the cached Metal states.
    if (sp && id_ < g_nsreg && g_sreg_ok[id_] && !memcmp(&g_sreg[id_], sp, sizeof *sp)) { os_unfair_lock_unlock(&g_rmu); return; }
    if (id_ >= g_nsreg) { int n = id_ + 256; g_sreg = realloc_or_die(g_sreg, n * sizeof *g_sreg, "the sampler registrations"); g_sreg_ok = realloc_or_die(g_sreg_ok, n, "the sampler registrations"); g_sview = realloc_or_die(g_sview, n * sizeof *g_sview, "the sampler registrations"); g_srid = realloc_or_die(g_srid, n * sizeof *g_srid, "the sampler registrations");
        g_sview_w = realloc_or_die(g_sview_w, n * sizeof *g_sview_w, "the sampler registrations"); g_srid_w = realloc_or_die(g_srid_w, n * sizeof *g_srid_w, "the sampler registrations"); g_sbk = realloc_or_die(g_sbk, n * sizeof *g_sbk, "the sampler registrations");
        g_sview_g = realloc_or_die(g_sview_g, n * sizeof *g_sview_g, "the sampler registrations"); g_srid_g = realloc_or_die(g_srid_g, n * sizeof *g_srid_g, "the sampler registrations");
        g_sview_wg = realloc_or_die(g_sview_wg, n * sizeof *g_sview_wg, "the sampler registrations"); g_srid_wg = realloc_or_die(g_srid_wg, n * sizeof *g_srid_wg, "the sampler registrations");
        g_sview_u = realloc_or_die(g_sview_u, n * sizeof *g_sview_u, "the sampler registrations"); g_srid_u = realloc_or_die(g_srid_u, n * sizeof *g_srid_u, "the sampler registrations");
        g_sview_wu = realloc_or_die(g_sview_wu, n * sizeof *g_sview_wu, "the sampler registrations"); g_srid_wu = realloc_or_die(g_srid_wu, n * sizeof *g_srid_wu, "the sampler registrations");
        memset(g_sreg_ok + g_nsreg, 0, n - g_nsreg); memset(g_sview + g_nsreg, 0, (n - g_nsreg) * sizeof *g_sview); memset(g_srid + g_nsreg, 0, (n - g_nsreg) * sizeof *g_srid);
        memset(g_sview_w + g_nsreg, 0, (n - g_nsreg) * sizeof *g_sview_w); memset(g_srid_w + g_nsreg, 0, (n - g_nsreg) * sizeof *g_srid_w);
        memset(g_sview_g + g_nsreg, 0, (n - g_nsreg) * sizeof *g_sview_g); memset(g_srid_g + g_nsreg, 0, (n - g_nsreg) * sizeof *g_srid_g);
        memset(g_sview_wg + g_nsreg, 0, (n - g_nsreg) * sizeof *g_sview_wg); memset(g_srid_wg + g_nsreg, 0, (n - g_nsreg) * sizeof *g_srid_wg);
        memset(g_sview_u + g_nsreg, 0, (n - g_nsreg) * sizeof *g_sview_u); memset(g_srid_u + g_nsreg, 0, (n - g_nsreg) * sizeof *g_srid_u);
        memset(g_sview_wu + g_nsreg, 0, (n - g_nsreg) * sizeof *g_sview_wu); memset(g_srid_wu + g_nsreg, 0, (n - g_nsreg) * sizeof *g_srid_wu);
        int nw = (n + 63) / 64;
        if (nw > g_nsreg_occ) {
            g_sreg_occ = realloc_or_die(g_sreg_occ, (size_t)nw * sizeof *g_sreg_occ, "the sampler registration bitmap");
            memset(g_sreg_occ + g_nsreg_occ, 0, (size_t)(nw - g_nsreg_occ) * sizeof *g_sreg_occ);
            g_nsreg_occ = nw;
        }
        g_nsreg = n; }
    if (g_sview[id_]) { old[nold++] = g_sview[id_]; g_sview[id_] = NULL; g_srid[id_] = 0; }
    if (g_sview_w[id_]) { old[nold++] = g_sview_w[id_]; g_sview_w[id_] = NULL; g_srid_w[id_] = 0; }
    if (g_sview_g[id_]) { old[nold++] = g_sview_g[id_]; g_sview_g[id_] = NULL; g_srid_g[id_] = 0; }
    if (g_sview_wg[id_]) { old[nold++] = g_sview_wg[id_]; g_sview_wg[id_] = NULL; g_srid_wg[id_] = 0; }
    if (g_sview_u[id_]) { old[nold++] = g_sview_u[id_]; g_sview_u[id_] = NULL; g_srid_u[id_] = 0; }
    if (g_sview_wu[id_]) { old[nold++] = g_sview_wu[id_]; g_sview_wu[id_] = NULL; g_srid_wu[id_] = 0; }
    g_sreg_ok[id_] = sp != NULL;
    if (sp) g_sreg_occ[(unsigned)id_ >> 6] |= 1ull << (id_ & 63);
    else g_sreg_occ[(unsigned)id_ >> 6] &= ~(1ull << (id_ & 63));
    if (sp) {
        g_sreg[id_] = *sp;
        int bn, bw; float k[4]; const uint8_t wrap[3] = {sp->ws, sp->wt, sp->wr};
        if (nvn_border(sp->border, wrap, sp->reduction, &bn, &bw, k)) atomic_store(&g_border_any, 1);
    }
    reg_bump(id_, 1);
    os_unfair_lock_unlock(&g_rmu);
    if (nold) {
        // Metal 4 argument buffers hold only the 64-bit gpuResourceID and do not retain MTLSamplerState. Keep retired samplers alive until any open or committed submission finishes on the GPU (same ordering as pool_gone_release).
        atomic_thread_fence(memory_order_seq_cst);
        uint64_t open = atomic_load(&g_sub_open);
        uint64_t fence = open ? open : atomic_load(&g_fence);
        @autoreleasepool { for (int i = 0; i < nold; i++) { defer_obj_at((__bridge id)old[i], 1, fence); CFRelease(old[i]); } }
    }
}
void mtl_unreg_samp_range(int base, int count) {
    if (count <= 0) return;
    int64_t lo64 = base < 0 ? 0 : (int64_t)base;
    int64_t hi64 = (int64_t)base + (int64_t)count;
    if (hi64 <= lo64) return;
    void *old_stk[64];
    void **old = old_stk;
    size_t nold = 0, cap = sizeof old_stk / sizeof old_stk[0];
    int has_rect = atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed);
    os_unfair_lock_lock(&g_rmu);
    int lo = (int)lo64;
    int hi = hi64 > g_nsreg ? g_nsreg : (int)hi64;
    if (lo < hi) {
        int wi0 = lo >> 6, wi1 = (hi - 1) >> 6;
        for (int wi = wi0; wi <= wi1; wi++) {
            uint64_t mask = ~0ull;
            if (wi == wi0) mask &= ~0ull << (lo & 63);
            if (wi == wi1 && (hi & 63)) mask &= (1ull << (hi & 63)) - 1;
            uint64_t w = g_sreg_occ[wi] & mask;
            g_sreg_occ[wi] &= ~w;
            while (w) {
                int bit = __builtin_ctzll(w);
                w &= w - 1;
                int id_ = (wi << 6) + bit;
                void *slot_old[6]; int ns = 0;
                if (g_sview[id_]) {
                    slot_old[ns++] = g_sview[id_]; g_sview[id_] = NULL; g_srid[id_] = 0;
                    if (g_sview_w[id_]) { slot_old[ns++] = g_sview_w[id_]; g_sview_w[id_] = NULL; g_srid_w[id_] = 0; }
                    if (g_sview_g[id_]) { slot_old[ns++] = g_sview_g[id_]; g_sview_g[id_] = NULL; g_srid_g[id_] = 0; }
                    if (g_sview_wg[id_]) { slot_old[ns++] = g_sview_wg[id_]; g_sview_wg[id_] = NULL; g_srid_wg[id_] = 0; }
                }
                if (has_rect && g_sview_u[id_]) {
                    slot_old[ns++] = g_sview_u[id_]; g_sview_u[id_] = NULL; g_srid_u[id_] = 0;
                    if (g_sview_wu[id_]) { slot_old[ns++] = g_sview_wu[id_]; g_sview_wu[id_] = NULL; g_srid_wu[id_] = 0; }
                }
                if (ns && nold + (size_t)ns > cap) {
                    size_t ncap = cap * 2;
                    while (ncap < nold + (size_t)ns) ncap *= 2;
                    void **nv = old == old_stk ? malloc(ncap * sizeof *nv) : realloc(old, ncap * sizeof *nv);
                    if (!nv) { os_unfair_lock_unlock(&g_rmu); MDIE("retired sampler list: out of memory"); }
                    if (old == old_stk) memcpy(nv, old_stk, nold * sizeof *nv);
                    old = nv; cap = ncap;
                }
                for (int k = 0; k < ns; k++) old[nold++] = slot_old[k];
                g_sreg_ok[id_] = 0;
                reg_bump(id_, 1);
            }
        }
    }
    os_unfair_lock_unlock(&g_rmu);
    if (nold) {
        atomic_thread_fence(memory_order_seq_cst);
        uint64_t open = atomic_load(&g_sub_open);
        uint64_t fence = open ? open : atomic_load(&g_fence);
        @autoreleasepool {
            defer_objs_at(old, nold, 1, fence);
            for (size_t i = 0; i < nold; i++) CFRelease(old[i]);
        }
    }
    if (old != old_stk) free(old);
}
// Handles of deferred binds (BindTexturesDeferred) are read at execution: the record keeps the address of the handles (see hle_nvn.c); every reader of a bind record refreshes it first. Command memory is writable, so it is updated in place
static inline void bh_fresh(const p_bind_handles *b) {
    if (b->defer && b->src && b->n > 0 && b->n <= 32) memcpy((void *)b->h, (const void *)(uintptr_t)b->src, 8 * (size_t)b->n);
}
static MTLTextureType ttype(int target, int fallback) {
    switch (target) { case 0: return MTLTextureType2D; case 1: case 7: return MTLTextureType2D; case 2: return MTLTextureType3D;   // 1D as one-row 2D (see where textures are created)
        case 3: return MTLTextureType2DArray; case 4: return MTLTextureType2DArray; case 5: return MTLTextureType2DMultisample;
        case 6: return MTLTextureType2DMultisampleArray; case 8: return MTLTextureTypeCube; case 9: return MTLTextureTypeCubeArray; }
    return (MTLTextureType)fallback;
}
// Out-of-pool texture ID = empty slot: the game itself uses GetSeparateTextureHandle(0xFFFFF) to get a handle and bind it to unused slots (measured call site main+0x1746820,
// texture pool capacity 15256) and never registers that ID. Read 0 per D3D / empty-slot semantics (the same all-zero dummy textures as unbound), no failure; unregistered IDs inside the pool are still reported a failure
static _Atomic int g_tpool_n; static uint64_t g_stat_tex_oob;
// The same for sampler IDs: Super Mario Party binds the combined handle 0xFFFFFFFF (texture ID 0xFFFFF, sampler ID 4095) to unused slots, past its 512-entry sampler pool (issue #2513)
static _Atomic int g_spool_n; static uint64_t g_stat_samp_oob;
// NVN window origin. In lower-left mode (GL convention, NVN's default) NDC y = -1 lands on a render target's first memory row and window y grows with the row; Metal puts NDC y = +1 on the first row.
// Viewport and scissor rectangles, fragment coordinates, copies and texture coordinates all address the same memory rows in both conventions, so only the direction inside the viewport differs:
// lower-left draws get a viewport of negative height (and the opposite front-face winding), and the window image, stored bottom-up, is flipped at present (and in raw screenshots).
// Link's Awakening keeps the default: read as upper-left, every texture it renders and samples came out consistently flipped and cancelled out, except where the game compensates for the
// convention itself (text rendered into textures for the title and the menus came out upside down, and a MIRROR_Y copy of the frame)
static _Atomic int g_origin_ll;
void mtl_set_origin_lower_left(int on) { if (atomic_exchange(&g_origin_ll, on) != on) MLOG("window origin: %s", on ? "lower left (GL)" : "upper left"); }
static int g_queue_origin_ll;   // SET_WINDOW_ORIGIN's raster flip is queue state, independent of later device-origin changes.
void mtl_set_queue_origin_lower_left(int on) { g_queue_origin_ll = on != 0; }
void mtl_set_tex_pool_n(int n) { g_tpool_n = n; }
void mtl_set_samp_pool_n(int n) { g_spool_n = n; }
static id<MTLTexture> treg_tex(const treg_t *r) {   // Caller holds g_rmu
    if (r->gone) return tex_made(&r->t);
    if (!r->retired) return tex_mtl(&r->t);
    AP_B; id<MTLTexture> owned = nil; tex_mtl_resolve(&r->t, NULL, 1, &owned); AP_E(4); return owned;
}
// The upload stamp of the packaged texture an ID's view was made from (tex_by_id's guest-write shortcut); none for sparse ones (their page table changes too) or another base. Untracked storage
// (no span, excluding direct-uploaded movie textures which emit serial notes) starts no write generation, so its ID keeps none either: every lookup asks tex_mtl_, which uploads it again in each submission. Caller holds g_rmu
static void treg_pkg_stamp(treg_t *rp, id<MTLTexture> base) {
    rp->view_span = NULL; if (!rp->view_pkg) { if (rp->sampled_pkg) treg_sampled_pkg_del((int)(rp - g_treg)); return; }
    id h = (__bridge id)own_peek_ref(rp->t.serial); NvPkg *pk = [h isKindOfClass:[NvPkg class]] ? h : nil;
    if (pk && !pk->sparse && (pk->tex == base || pk->twin == base)) { if (pk->span) { rp->view_span = pk->span; rp->view_stamp = pk->stamp; } else if (!pk->movie_gen) rp->view_dirty = ~0ull; }
    if (rp->sampled_pkg) treg_sampled_pkg_add((int)(rp - g_treg));
}
// The channel swizzle of an ID's view (sw; returns whether it is not the identity) and the Metal format its view asks for (*view_pf, 0: the texture's own), over a base texture of format
// base_pf; in_place: the base reads guest memory in place (a linear or buffer texture). The rule is described where tex_by_id applies it; an ID's stand-in takes the same (stand_make)
static int treg_swizzle(const treg_t *r, MTLPixelFormat base_pf, int in_place, uint8_t sw[4], uint32_t *view_pf) {
    uint8_t fsw[4]; int need_sw = 0; *view_pf = 0;
    sw[0] = MTLTextureSwizzleRed; sw[1] = MTLTextureSwizzleGreen; sw[2] = MTLTextureSwizzleBlue; sw[3] = MTLTextureSwizzleAlpha;
    if (!(r->has_v && r->v.set_format && nvn_fmt_to_mtl(r->v.format, view_pf, fsw) && *view_pf)) nvn_fmt_to_mtl(r->t.d.format, NULL, fsw);
    if (!in_place) for (int c = 0; c < 4; c++) if (fsw[c] >= MTLTextureSwizzleRed) fsw[c] = (uint8_t)(MTLTextureSwizzleRed + c);
    // Metal cannot cast a depth texture to its single-channel colour equivalent. Use the same depth storage,
    // but present (R, 0, 0, 1) to the NVN swizzle: a float shader reading Metal depth can see depth in G and B too.
    if ((base_pf == MTLPixelFormatDepth32Float && *view_pf == MTLPixelFormatR32Float) ||
        (base_pf == MTLPixelFormatDepth16Unorm && *view_pf == MTLPixelFormatR16Unorm)) {
        *view_pf = (uint32_t)base_pf;
        fsw[1] = fsw[2] = MTLTextureSwizzleZero;
        fsw[3] = MTLTextureSwizzleOne;
    }
    if (r->has_v && r->v.set_swizzle) memcpy(sw, r->v.swz, 4);
    else if (r->t.set_swz) for (int c = 0; c < 4; c++) sw[c] = (uint8_t)(r->t.swz >> (3 * c) & 7);
    for (int c = 0; c < 4; c++) {
        if (sw[c] > MTLTextureSwizzleAlpha) sw[c] = (uint8_t)(MTLTextureSwizzleRed + c);
        if (sw[c] >= MTLTextureSwizzleRed) sw[c] = fsw[sw[c] - MTLTextureSwizzleRed];
        if (sw[c] != MTLTextureSwizzleRed + c) need_sw = 1;
    }
    return need_sw;
}
// Latch rp->view_rgen safely after treg_pkg_stamp: if the span matches sp0 (captured before the lookup), rg0 is already pre-check;
// if view_span was newly populated (first resolution or changed pool), capture a fresh generation and verify the texture is still clean before latching.
static void treg_pkg_rgen_latch(treg_t *rp, const void *sp0, uint64_t rg0) {
    if (!rp->view_span) { rp->view_rgen = 0; return; }
    if (rp->view_span == sp0) { rp->view_rgen = rg0; return; }
    uint64_t rg1 = nvn_dirty_span_gen(rp->view_span);
    rp->view_rgen = !nvn_dirty_since_span(rp->view_span, rp->t.mem, rp->t.L.size, rp->view_stamp) ? rg1 : 0;
}
static inline __attribute__((always_inline)) int treg_view_fresh(const treg_t *r) {
    return !r->view_pkg || (r->view_span ? r->view_rgen == nvn_dirty_span_gen(r->view_span) : r->view_dirty == nvn_dirty_now());
}
// Sync g_ser_synced past serial notes emitted by tex_by_id_ref's own resolution/upgrade (so the next treg_ep()
// does not immediately wipe rp->view_ser back to 0, while still clearing any other ID sharing the serial).
// If another thread bumped g_ser_gen concurrently (self1 == self0 or g_ser_synced advanced by more than our own
// notes), return 0 so the next lookup takes the slow path; skip treg_ep() while a retired rp still holds rp->view.
static uint64_t treg_view_ser_latch(const treg_t *rp, uint64_t sg, uint64_t g0, uint64_t self0) {
    if (atomic_load_explicit(&g_ser_gen, memory_order_acquire) == g0) return sg;
    uint64_t self1 = own_self_notes();
    if (self1 == self0 || (rp->view && rp->retired)) return 0;
    uint64_t ep = treg_ep();
    return (g_ser_synced - g0 == self1 - self0) ? ep : 0;
}
// Caller holds g_rmu through the handoff. The registration owns every non-null result in rp->view.
#define tex_by_id(tid) ((__bridge id<MTLTexture>)tex_by_id_ref(tid))
static void *tex_by_id_ref(int tid) {
    if (g_tpool_n && tid >= g_tpool_n) { if (!g_stat_tex_oob++) MLOG("texture ID %d outside the pool (capacity %d) treated as an empty slot: reads 0", tid, g_tpool_n); return NULL; }
    if (tid < 0 || tid >= g_ntreg || !g_treg[tid].ok) {
        if (tid == 0xfffff) { if (!g_stat_tex_oob++) MLOG("texture ID %d (all-ones sentinel) not registered: treated as an empty slot: reads 0", tid); return NULL; }
        RED_ONCE(10, "texture ID %d not registered", tid); return NULL;
    }
    treg_t *rp = &g_treg[tid];
    if (!g_pool_walk) {
        rp->used = g_tu_now;   // a binding: a use (tu_pass)
        if (__builtin_expect(rp->retired && rp->used_sub != g_sub_serial, 0)) { rp->used_sub = g_sub_serial; treg_retired_used_note(rp->t.serial); }
    }
    const void *sp0 = rp->view_span;
    uint64_t sg = treg_ep(), dg = nvn_dirty_now(), rg0 = nvn_dirty_span_gen(sp0);   // Take the generations first and then look up: if a change happens in between, the next time must take the slow path
    uint64_t g0 = g_ser_synced, self0 = own_self_notes();
    if (rp->view && rp->view_ser == sg && (!rp->view_pkg || (sp0 ? rp->view_rgen == rg0 : rp->view_dirty == dg))) return rp->view;
    // A packaged texture whose pages nobody wrote since its upload stamp is what tex_mtl_ would find clean (the same test): keep the view without the serial table lookup
    if (rp->view && rp->view_ser == sg && sp0 && !nvn_dirty_since_span(sp0, rp->t.mem, rp->t.L.size, rp->view_stamp)) { rp->view_dirty = dg; rp->view_rgen = rg0; return rp->view; }
    id<MTLTexture> v = (__bridge id<MTLTexture>)rp->view;
    // Guest writes (nvn_dirty_now / nvn_dirty_span_gen) matter only to textures taken from their storage (tex_from_storage: packaged, CPU-written, sparse pools, CPU-visible SPARSE compressed):
    // a texture that becomes CPU-written later bumps g_ser_gen once (mtl_tex_cpu_written), which sends its ID through here again.
    // Before, every guest write to any protected page sent every texture ID, render targets included, down this path
    id<MTLTexture> base = nil;
    if (v) {   // The serial table or guest memory has changed: check whether the base texture was re-uploaded and replaced; if so the view is invalidated
        base = treg_tex(rp);
        // base is nil when the ID has no texture now (a gone texture not made again, a texture that could not be made): a cached base texture has no parent either, so nil == nil
        // used to keep the cached texture and mark it valid again, and the fast paths (tex_fast_rid) gave the pool tables its resource ID after the host had released it and dropped
        // its residency: GPU page faults in the shaders that sample it (docs/reference/rendering.md, "A texture ID with no texture kept its cached view")
        if (base && (base == v || v.parentTexture == base || (base.parentTexture && !base.parentRelativeLevel && !base.parentRelativeSlice && v.parentTexture == base.parentTexture))) { rp->view_pkg = !rp->gone && tex_from_storage(&rp->t); rp->view_ser = treg_view_ser_latch(rp, sg, g0, self0); rp->view_dirty = dg; treg_pkg_stamp(rp, base); treg_pkg_rgen_latch(rp, sp0, rg0); return rp->view; }
        if (rp->view_tbuf_root) { own_treg_hold_serial(rp->view_tbuf_root, -1, rp->view_tbuf_ser); rp->view_tbuf_root = NULL; rp->view_tbuf_ser = 0; }
        defer_obj_unref(v); CFRelease(rp->view); rp->view = NULL; rp->view_fam = NULL; rp->view_span = NULL; rp->view_rid = rp->view_fam_wh = rp->view_rgen = 0; rp->view_pf = 0; rp->view_tt = 0; rp->view_nl = 0; rp->view_sw = 0; v = nil;
    } else base = treg_tex(rp);
    rp->view_pkg = !rp->gone && tex_from_storage(&rp->t);   // the first resolution can discover CPU-written storage
    treg_t r = *rp;
    if (!base) { if (rp->gone) { static uint64_t n; if (n++ < 4) MLOG("texture ID %d read after its memory pool was finalized ser=%llu %ux%u format %#x: treated as an empty slot (%llu so far)", tid, (unsigned long long)rp->t.serial, rp->t.d.width, rp->t.d.height, rp->t.d.format, (unsigned long long)n); } return NULL; }
    v = base;
    // Channel swizzle: the view's if set, otherwise the one from texture building; identity builds no view (SMBW's font cache is (1 1 1 R): without the swizzle glyphs become white blocks).
    // Its channels name components of the NVN format, which the format's own mapping finds in Metal's (nvn_fmt_to_mtl: alpha 1 for RGBX and the like, red and blue swapped for the RGB565 family, all four reversed for RGBA4),
    // the view format's if Metal has it, else the texture's (GitHub PR #66: The Legend of Zelda: Echoes of Wisdom's hearts are an RGB565 mask, drawn as red rectangles without the swap).
    // The swap is for bits in the guest's order, so only for textures that read guest memory in place (linear and buffer textures): every other host texture holds Metal's order, uploads
    // included (rb_packed_shift): for them only the format's alpha 1 remains
    uint8_t sw[4]; uint32_t view_pf = 0; int need_sw = treg_swizzle(&r, base.pixelFormat, base.buffer != nil, sw, &view_pf);
    // Stencil mode (nvnTextureViewSetDepthStencilMode STENCIL): the view reads the stencil of a depth-stencil texture, through Metal's stencil-only format. The shader declares a float texture and
    // takes the raw bits (the translator has no integer texture type): a read of the integer view gives the stencil value in those bits. Pokémon Legends: Z-A's deferred lighting tests stencil bit 6
    // this way and discards; reading depth instead, the bit followed the depth value and the whole lit picture was striped
    // A texture built in stencil mode (nvnTextureBuilderSetDepthStencilMode, Unreal Engine 4.27's stencil shader resources) reads stencil the same way unless a view sets the mode
    int want_st = r.has_v && r.v.set_dsmode ? r.v.dsmode == NVN_TEXTURE_DEPTH_STENCIL_MODE_STENCIL : r.t.stencil;
    int stv = want_st && base.pixelFormat == MTLPixelFormatDepth32Float_Stencil8;
    if (want_st && !stv)
        RED_ONCE(200, "stencil-mode texture view of Metal format %lu (texture ID %d): no stencil-only view, depth is read", (unsigned long)base.pixelFormat, tid);
    if ((r.has_v && (r.v.set_format || r.v.set_levels || r.v.set_layers || r.v.set_target)) || need_sw || stv) {
        if (!r.has_v) memset(&r.v, 0, sizeof r.v);
        uint32_t pf = view_pf ? view_pf : (uint32_t)base.pixelFormat;
        if (stv) {
            pf = MTLPixelFormatX32_Stencil8;
            // NVN's stencil mode exposes stencil on each component. Metal's view exposes it on red;
            // map every component selector to red while preserving explicit zero and one.
            for (int c = 0; c < 4; c++) if (sw[c] >= MTLTextureSwizzleRed) sw[c] = MTLTextureSwizzleRed;
            need_sw = 1;
        }
        if (r.v.set_format && nvn_fmt_bc(rp->t.d.format) && !nvn_fmt_bc(r.v.format)) {   // the raw blocks of a BC texture through an uncompressed view (see rt_view_fmt): Metal has no such view
            RED_ONCE(86, "Metal cannot create the raw-block view of a compressed texture (NVN format %#x → view %#x): treated as an empty slot", rp->t.d.format, r.v.format);
            return NULL;
        }
        if (r.v.set_format && tex_need_pfv(base.pixelFormat, (MTLPixelFormat)pf) && !(base.usage & MTLTextureUsagePixelFormatView))
            base = tex_upgrade_pfv(&rp->t, base, (MTLPixelFormat)pf);
        // The view's levels count from the texture's level 0, which a sparse texture's host texture may start past (tex_level_shift): Resident Evil 4's streamed 512x512 and 1024x1024
        // textures, with only their two or three smallest levels mapped, are sampled through views of levels 1 + 0 and 2 + 0, which read past the host texture's one level and were left out
        NSUInteger lb = tex_level_shift(&rp->t, base), n = base.mipmapLevelCount + lb;
        NSUInteger l0 = r.v.set_levels ? r.v.base_level : 0;
        if (l0 >= n) { RED_ONCE(109, "texture view id %d starts at mip %lu beyond %lu levels", tid, (unsigned long)l0, (unsigned long)n); return NULL; }
        NSUInteger nl = r.v.set_levels && r.v.nlevels ? r.v.nlevels : n - l0;
        // A level count past the texture's levels is cut to those it has, as deko3d's Tegra descriptor writer clips the maximum level (Echoes of Wisdom: levels 1 + 7 of a seven-level texture,
        // which Metal's validation refuses)
        if (nl > n - l0) nl = n - l0;
        // Levels finer than the first mapped one are sampled from it, as the texture's own binding is (sparse_view)
        if (l0 < lb) { NSUInteger end = l0 + nl; l0 = lb; nl = end > lb ? end - lb : 1; }
        l0 -= lb;
        NSUInteger total = base.textureType == MTLTextureType3D ? 1 : base.arrayLength * (base.textureType == MTLTextureTypeCube || base.textureType == MTLTextureTypeCubeArray ? 6 : 1);
        NSUInteger s0 = base.textureType == MTLTextureType3D ? 0 : (r.v.set_layers ? r.v.min_layer : 0);
        if (s0 >= total) {
            RED_ONCE(207, "texture view id %d starts at layer %lu past the %lu of its texture: an empty slot", tid, (unsigned long)s0, (unsigned long)total);
            return NULL;
        }
        NSUInteger ns = base.textureType == MTLTextureType3D ? 1 : (r.v.set_layers && r.v.nlayers ? r.v.nlayers : total - s0);
        // A view that sets no target reads as the texture's own target (tex_reg_target), not as the host texture's type: the host keeps cubes and cube arrays as 2D arrays, so
        // falling back to that type made a CUBEMAP texture viewed through layers 0 + 1 a one-layer 2D array, which no cube slot can take (tex_fit binds the zero cube). Yo-kai Watch 4++
        // registers its 128x128 environment cube map that way (levels 0 + 7, layers 0 + 1, no target): its diffuse ambient term read zero, and every face turned from the sun was dark blue
        MTLTextureType tt = ttype(tex_reg_target(&r), base.textureType);
        if ((tt == MTLTextureType2D || tt == MTLTextureType2DMultisample) && ns > 1) ns = 1;
        // A cube view whose layer range is not whole cubes of faces counts its layers in cubes, as the hardware's texture header does for cube maps (Pokémon Sword's environment maps:
        // 6-layer 2D array textures sampled through views with target CUBEMAP and layers 0 + 1, as the outdoors loads). Metal counts faces, and its validation aborts on a cube view of 1 slice
        if ((tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray) && ns % 6) {
            int fits = (s0 + ns) * 6 <= total;
            static int noted; if (fits && !noted++) MLOG("[nvn-mtl] cube texture view of %u + %u layers (texture ID %d, %lu faces): counted in cubes, as the hardware does", (unsigned)s0, (unsigned)ns, tid, (unsigned long)total);
            if (!fits) RED_ONCE(110, "cube texture view of %u + %u layers past the %lu faces of texture ID %d: read as a 2D array", (unsigned)s0, (unsigned)ns, (unsigned long)total, tid);
            if (fits) { s0 *= 6; ns *= 6; } else tt = MTLTextureType2DArray;
        }
        // A layer count past the texture's layers is cut to those it has, as the level count is above (BRIGANDINE ABYSS, Unreal Engine 5.5: 6-face cube maps viewed as cubes of
        // layers 0 + 36, which Metal's validation answers by aborting the process). A cube view keeps whole cubes, at most one for a single cube; a view with no layer left is an empty slot
        if (base.textureType != MTLTextureType3D) {
            if (ns > total - s0) {
                NSUInteger cut = total - s0;
                if (tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray) cut -= cut % 6;
                if (tt == MTLTextureTypeCube && cut > 6) cut = 6;
                if (!cut) { RED_ONCE(207, "texture view id %d has no usable layers from %lu of %lu (type %lu): an empty slot", tid, (unsigned long)s0, (unsigned long)total, (unsigned long)tt); return NULL; }
                static int noted; if (!noted++) MLOG("texture view of layers %lu + %lu past the %lu of texture ID %d: cut to %lu", (unsigned long)s0, (unsigned long)ns, (unsigned long)total, tid, (unsigned long)cut);
                ns = cut;
            }
            if (tt == MTLTextureTypeCube && ns > 6) ns = 6;
        }
        vc_key k; memset(&k, 0, sizeof k); k.pf = pf; k.tt = (uint8_t)tt; k.l0 = (uint32_t)l0; k.nl = (uint32_t)nl; k.s0 = (uint32_t)s0; k.ns = (uint32_t)ns; memcpy(k.sw, sw, 4);
        NvPkg *pkg = nil;
        if (!(v = vc_get_registered(base, &k, rp->t.serial, &pkg))) {
            id<MTLTexture> root = base; NSUInteger rl = l0, rs = s0;
            while (root.parentTexture) { rl += root.parentRelativeLevel; rs += root.parentRelativeSlice; root = root.parentTexture; }
            v = need_sw ? [root newTextureViewWithPixelFormat:(MTLPixelFormat)pf textureType:tt levels:NSMakeRange(rl, nl) slices:NSMakeRange(rs, ns) swizzle:MTLTextureSwizzleChannelsMake(sw[0], sw[1], sw[2], sw[3])]
                        : [root newTextureViewWithPixelFormat:(MTLPixelFormat)pf textureType:tt levels:NSMakeRange(rl, nl) slices:NSMakeRange(rs, ns)];
            if (!v) { RED_ONCE(11, "cannot create texture view id %d", tid); v = base; }
            else vc_put_registered(base, rp->t.pool, &k, v, pkg);
        }
    }
    uint64_t view_ser = treg_view_ser_latch(rp, sg, g0, self0);
    if (rp->retired) {
        if (!rp->in_transient) {
            if (g_ntreg_transient == g_treg_transient_cap) {
                g_treg_transient_cap = g_treg_transient_cap ? g_treg_transient_cap * 2 : 64;
                g_treg_transient = realloc_or_die(g_treg_transient, g_treg_transient_cap * sizeof *g_treg_transient, "the transient texture registrations");
            }
            g_treg_transient[g_ntreg_transient++] = tid; rp->in_transient = 1;
        }
        if (!treg_retired_owned(&rp->t)) { rp->transient_sub = g_sub_serial; g_treg_sub_transient_any = 1; }
        else rp->transient_sub = 0;
    }
    rp->view = (void *)CFBridgingRetain(v); rp->view_rid = v.gpuResourceID._impl; rp->view_tt = (uint8_t)v.textureType; rp->view_nl = (uint8_t)v.mipmapLevelCount; rp->view_pf = (uint32_t)v.pixelFormat;
    { MTLTextureUsage vu = v.usage; rp->view_sw = (uint8_t)(((vu & MTLTextureUsageShaderWrite) != 0) | ((!(vu & MTLTextureUsageShaderWrite) && (v.parentTexture.usage & MTLTextureUsageShaderWrite)) ? 2u : 0u)); }
    if (rp->t.d.target == NVN_TEXTURE_TARGET_BUFFER) {
        id<MTLTexture> rt_ = v;
        while (rt_.parentTexture) rt_ = rt_.parentTexture;
        rp->view_tbuf_root = (__bridge void *)rt_;
        rp->view_tbuf_ser = rp->t.serial;
        own_treg_hold_serial(rp->view_tbuf_root, 1, rp->view_tbuf_ser);
    }
    { uint64_t fwh = 0; NvImageHeap *fo = fam_owner(v, &fwh); rp->view_fam = (fo && fo->compressed) ? (__bridge void *)fo : NULL; rp->view_fam_wh = rp->view_fam ? fwh : 0; }
    rp->view_ser = view_ser; rp->view_dirty = dg; treg_pkg_stamp(rp, base); treg_pkg_rgen_latch(rp, sp0, rg0);
    if (!g_pool_walk) rp->evicted = 0;
    if (rp->stand) { treg_drop_stand(rp); g_stand_done++; }   // the tables take the ID again (own_note), or are updated by pool_seen_scan
    return rp->view;
}
// Hot-path object fetch: if the table entry is valid, return the table-held pointer directly (without ARC retain / autorelease), otherwise take the slow path to build / validate. Caller holds g_rmu.
static inline __attribute__((always_inline)) void *tex_fast(int tid) {
    uint64_t ep = treg_ep();   // first: a sync clears view_ser of the IDs whose serials changed, which the test below must see
    if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && g_treg[tid].view && g_treg[tid].view_ser == ep && treg_view_fresh(&g_treg[tid])) {
        if (!g_pool_walk) { g_treg[tid].used = g_tu_now; if (__builtin_expect(g_treg[tid].retired && g_treg[tid].used_sub != g_sub_serial, 0)) { g_treg[tid].used_sub = g_sub_serial; treg_retired_used_note(g_treg[tid].t.serial); } }
        return g_treg[tid].view;
    }
    return tex_by_id_ref(tid);
}
// The texture type the shader declares differs from the one the descriptor gives: use a compatible view. Maxwell sample instructions carry their own dimension, and a non-array instruction reading a 2D array texture reads layer 0;
// on Metal a 2D array bound to a texture2d argument is a type mismatch with undefined reads (measured: one fixed value). Super Mario 3D World + Bowser's Fury creates its pre-lighting buffer as a one-layer 2D array
// and the deferred lighting shader samples it as 2D: the ambient light of the whole picture became one colour, washed out white. A 2D texture in a cube or 3D slot, or a 3D texture in a 2D array slot, reads zero;
// any other mismatch is reported once. Caller holds g_rmu
#define DMY_NT 10   // one dummy per MTLTextureType value, 1D (0) to TextureBuffer (9)
static id<MTLTexture> dummy_tex(int dtt, int dpf); static uint64_t g_dummy_tex_rid[DMY_NT][4];
// The layers a view of t takes for a slot declared as want, or 0 when no view bridges the two types. 2D, 2D array, cube and cube array are all layers to Maxwell, which keeps a cube's faces as six
// of them; the declared type only says how many layers the view takes, for sampling and image access alike. Measured on an M4 Pro, a mismatched cube reads face 0 in every direction through a cube
// array argument and layer 0 at every index through a 2D array argument (Splatoon Raiders binds a cube view in a slot its sky-like shader declares as a cube array, index 0); the view reads every
// face. A cube read as 2D is face 0, as a non-array access of a 2D array is layer 0 (Atelier Ryza DX leaves cube textures in slots that its draws read as 2D, a different texture from run to run).
// A Metal cube's arrayLength is 1 and a cube array's counts cubes
static NSUInteger fit_layers(id<MTLTexture> t, MTLTextureType want) {
    MTLTextureType have = t.textureType;
    NSUInteger layers = have == MTLTextureType2D ? 1 : have == MTLTextureType2DArray ? t.arrayLength : have == MTLTextureTypeCube || have == MTLTextureTypeCubeArray ? t.arrayLength * 6 : 0;
    if (!layers) return 0;
    if (want == MTLTextureType2D) return 1;
    if (want == MTLTextureType2DArray) return layers;
    if (want == MTLTextureTypeCube && layers >= 6) return 6;   // a cube array read as a cube: the first cube
    if (want == MTLTextureTypeCubeArray && layers >= 6) return layers / 6 * 6;
    return 0;
}
// Pure type-compatible view of t when fit_layers bridges have -> want, else nil. Handle-array callers (htab_gpu, TEXU array, TEXD, TEXA) call this directly so any unbridgeable
// element falls back to the caller's own typed zero resource without being counted as a real binding. Caller holds g_rmu
static id<MTLTexture> tex_fit_view(int tid, id<MTLTexture> t, MTLTextureType want, uint64_t *rid) {
    NSUInteger ns = fit_layers(t, want);
    if (!ns || tid < 0 || tid >= g_ntreg) return nil;
    treg_t *r = &g_treg[tid];
    if (r->alt && r->alt_of == (__bridge void *)t && r->alt_type == (uint8_t)want) { *rid = r->alt_rid; return (__bridge id<MTLTexture>)r->alt; }
    if (r->alt) { defer_obj_unref((__bridge id)r->alt); CFRelease(r->alt); r->alt = r->alt_of = NULL; r->alt_rid = 0; }
    // Made from the texture under t, with t's levels, slices and swizzle: Metal takes a view's residency from the texture it was made from, and t is often a view itself (the view
    // cache's). A view of it read as not resident although the texture under both is in the residency set (shader validation, "Texture is not resident": Breath of the Wild's
    // 64x64 cube read from a 2D-array view, found with nvn_replay); such reads are undefined
    id<MTLTexture> base = t; NSUInteger l0 = 0, s0 = 0;
    while (base.parentTexture) { l0 += base.parentRelativeLevel; s0 += base.parentRelativeSlice; base = base.parentTexture; }
    id<MTLTexture> v = [base newTextureViewWithPixelFormat:t.pixelFormat textureType:want levels:NSMakeRange(l0, t.mipmapLevelCount) slices:NSMakeRange(s0, ns) swizzle:t.swizzle];
    if (!v) { RED_ONCE(77, "cannot create a type-compatible texture view: %lu → %lu (texture ID %d)", (unsigned long)t.textureType, (unsigned long)want, tid); return nil; }
    r->alt = (void *)CFBridgingRetain(v); r->alt_of = (__bridge void *)t; r->alt_type = (uint8_t)want; r->alt_rid = v.gpuResourceID._impl;
    *rid = r->alt_rid; return v;
}
// Whether single-slot encode_args replaces t with a typed zero dummy (tex_fit / buffer-texture fallback) rather than binding t or a view of it.
static int tex_fit_dummy_kind(id<MTLTexture> t, MTLTextureType want, int allow_tbuf_2d) {
    MTLTextureType have = t.textureType;
    if (have == want || fit_layers(t, want)) return 0;
    if (have == MTLTextureTypeTextureBuffer && want == MTLTextureType2D && allow_tbuf_2d) return 0;
    if (have == MTLTextureTypeTextureBuffer || want == MTLTextureTypeTextureBuffer) return 1;
    if ((want == MTLTextureTypeCube || want == MTLTextureTypeCubeArray) &&
        (have == MTLTextureType2D || have == MTLTextureType3D || (have == MTLTextureType2DArray && t.arrayLength < 6))) return 1;
    if (want == MTLTextureType3D && (have == MTLTextureType2D || have == MTLTextureType2DArray)) return 1;
    if ((want == MTLTextureType2D || want == MTLTextureType2DArray) && have == MTLTextureType3D) return 1;
    return 0;
}
// Single-slot texture fitting: returns a compatible view when one exists, or a typed zero texture for supported unbridgeable mismatches (otherwise nil so the caller reports tex_mis_note). Caller holds g_rmu
static id<MTLTexture> tex_fit(int tid, id<MTLTexture> t, MTLTextureType want, int dpf, uint64_t *rid) {
    id<MTLTexture> v = tex_fit_view(tid, t, want, rid);
    if (v) return v;
    MTLTextureType have = t.textureType;
    // A one-layer 2D texture in a cube slot has no cube view (Pokémon Legends: Z-A binds one to a cube sampler on its character creation screen, a placeholder for an environment map): the zero cube,
    // a defined read, instead of a type mismatch whose reads are undefined. The same for a 2D array of fewer than 6 layers, which is how the host holds some 2D textures (Mario Kart 8 Deluxe binds
    // an NVN 2D texture, format 0x44, at slot 10 of two pixel shaders that declare a cube there, as a race loads), or a 3D texture (The Game of Life 2's outfit shaders).
    int fallback = 0;
    if ((want == MTLTextureTypeCube || want == MTLTextureTypeCubeArray) &&
        (have == MTLTextureType2D || have == MTLTextureType3D || (have == MTLTextureType2DArray && t.arrayLength < 6))) {
        // Uniform-controlled branches can leave unused cube inputs holding incompatible descriptors (Echoes of Wisdom).
        // Binding alone cannot establish that a mismatched input is sampled; this supported fallback is informational.
        static int noted; if (!noted++) MLOG("cube binding fallback: texture ID %d has a %s descriptor; zero cube bound (the shader may leave this input unused)",
                                             tid, have == MTLTextureType3D ? "3D" : "2D");
        fallback = 1;
    // The same for a 2D texture or 2D array in a 3D slot: Metal makes a 3D view only of a 3D texture. Batman: Arkham Knight's shaders sample a volume through separate texture slots where
    // the game has left 2D render targets bound (553c51835a24a36a samples separate slot 2 as 3D at world coordinates, the slot holding a 720x406 RGBA16F target), from the first frames of
    // New Story on; the zero volume instead of a type mismatch whose reads are undefined. What the Switch's texture unit reads there is not known
    } else if (want == MTLTextureType3D && (have == MTLTextureType2D || have == MTLTextureType2DArray)) {
        static int noted; if (!noted++) MLOG("3D binding fallback: texture ID %d is %s %lux%lu (Metal format %lu); zero 3D texture bound", tid, have == MTLTextureType2D ? "2D" : "a 2D array",
                                             (unsigned long)t.width, (unsigned long)t.height, (unsigned long)t.pixelFormat);
        fallback = 1;
    // Metal cannot view a 3D texture as 2D or 2D array. The Game of Life 2's board water binds one as 2D. Ocarina of Time's UI merge shaders bind one as 2D array
    // while the active branch skips sampling it. What the Switch reads if sampled is not known.
    } else if ((want == MTLTextureType2D || want == MTLTextureType2DArray) && have == MTLTextureType3D) {
        const char *type = want == MTLTextureType2D ? "2D" : "2D array";
        static int noted; if (!noted++) MLOG("%s binding fallback: texture ID %d is 3D %lux%lux%lu (Metal format %lu); zero %s bound (the shader may leave this input unused)",
                                             type, tid, (unsigned long)t.width, (unsigned long)t.height, (unsigned long)t.depth, (unsigned long)t.pixelFormat, type);
        fallback = 1;
    }
    if (!fallback) return nil;
    id<MTLTexture> z = dummy_tex((int)want, dpf);
    *rid = z ? g_dummy_tex_rid[want % DMY_NT][dpf & 3] : 0;
    return z;
}
// A texture pool table (pool_gpu) holds textures of its declared type. To Maxwell 2D, 2D-array, cube and cube-array textures are all layers (fit_layers), and the host keeps cubes and
// cube arrays as 2D arrays, so a type-strict table missed reads the guest makes correctly: a cube read through a cube table (every bindless cube read sampled zero: PRAGMATA's
// reflections and ambient light), and PRAGMATA's Character_CabinDisplay material (ps ecd01ea9b68f5390), which samples its sprite slots, 2D textures, through a texture2d_array
// table (Cabin's monitor face was black). A table of another layered type holds the view tex_fit would make for a slot bind, for an ID a shader read through that type
// (pool_seen_t). What no view serves (a 2D or 3D texture read as a cube, a non-square array as a cube) holds the dummy, as tex_fit binds the zero texture; GL and Vulkan leave
// such a read undefined. Its own cache (palt), released with the ID's views (treg_drop_views). One view per table type: a texture read through two other types (a cube read as
// a cube and as a 2D array, a cube array as cubes and as a cube array) is in tables of both at once, and a table stands over submissions while no registration or storage changes
// (pool_gpu), so the view one type's table holds must not go when another type's table takes the ID. Caller holds g_rmu
static int pool_lk(int tt) { return tt == MTLTextureType2D ? 0 : tt == MTLTextureType2DArray ? 1 : tt == MTLTextureTypeCube ? 2 : tt == MTLTextureTypeCubeArray ? 3 : -1; }   // a layered type's view slot (palt)
static int pool_bridge_pair(int have, int want) { return have != want && pool_lk(have) >= 0 && pool_lk(want) >= 0; }   // which of them a view serves: fit_layers
static uint64_t pool_fit(int id_, id<MTLTexture> t, int dtt) {
    int k = pool_lk(dtt);
    if (id_ < 0 || id_ >= g_ntreg || !t || k < 0) return 0;
    treg_t *r = &g_treg[id_];
    id<MTLTexture> base = t; NSUInteger l0 = 0, s0 = 0;   // made from the texture under t, as in tex_fit (residency)
    while (base.parentTexture) { l0 += base.parentRelativeLevel; s0 += base.parentRelativeSlice; base = base.parentTexture; }
    // Kept while it covers what t does: the ID's lookup may return the base texture or the cached view of it from one walk to the next (tex_fast_rid)
    if (r->palt[k] && r->palt_of[k] == (__bridge void *)base) { id<MTLTexture> v = (__bridge id<MTLTexture>)r->palt[k];
        if (v.parentRelativeLevel == l0 && v.parentRelativeSlice == s0 && v.mipmapLevelCount == t.mipmapLevelCount && v.pixelFormat == t.pixelFormat) return r->palt_rid[k]; }
    if (r->palt[k]) { defer_obj_unref((__bridge id)r->palt[k]); CFRelease(r->palt[k]); r->palt[k] = r->palt_of[k] = NULL; r->palt_rid[k] = 0; }
    NSUInteger ns = fit_layers(t, (MTLTextureType)dtt); if (!ns) return 0;
    if ((dtt == MTLTextureTypeCube || dtt == MTLTextureTypeCubeArray) && t.width != t.height) return 0;   // a cube's faces are square
    id<MTLTexture> v = [base newTextureViewWithPixelFormat:t.pixelFormat textureType:(MTLTextureType)dtt levels:NSMakeRange(l0, t.mipmapLevelCount) slices:NSMakeRange(s0, ns) swizzle:t.swizzle];
    if (!v) { RED_ONCE(169, "texture pool table: cannot create a type-compatible texture view: %lu → %d (texture ID %d)", (unsigned long)t.textureType, dtt, id_); return 0; }
    r->palt[k] = (void *)CFBridgingRetain(v); r->palt_of[k] = (__bridge void *)base; r->palt_rid[k] = v.gpuResourceID._impl;
    return r->palt_rid[k];
}
// A texture a shader read through a table of a type no view of it serves: the table holds the dummy there. Once per ID, at most 256 a run
static uint32_t g_pool_tlog[(1u << 20) / 32]; static unsigned g_pool_tlog_n;
static void pool_type_note(int id_, int have, int want) {
    if (id_ < 0 || id_ >= (1 << 20) || !pool_seen_t(id_, want) || (g_pool_tlog[id_ >> 5] >> (id_ & 31) & 1) || g_pool_tlog_n >= 256) return;
    g_pool_tlog[id_ >> 5] |= 1u << (id_ & 31); g_pool_tlog_n++;
    const tex_t *t = id_ < g_ntreg ? &g_treg[id_].t : NULL;
    MLOG("[RED] [pool-type] texture ID %d (ser=%llu %ux%u format %#x target %d) is Metal type %d, read through a type %d texture pool table: left out (dummy), no view serves it", id_,
         t ? (unsigned long long)t->serial : 0ull, t ? t->d.width : 0, t ? t->d.height : 0, t ? t->d.format : 0, t ? t->d.target : -1, have, want);
}
// A texture type mismatch no view bridges, reported once per shader and texture slot with what is bound: one report per run used to hide that Hyrule Warriors: Age of Calamity has
// thousands of shaders reading its light and decal lists, buffer textures, through slots translated as 2D. For a buffer texture: its element count and how far its offset in the
// pool buffer is from the alignment a linear texture there needs. The total goes on the memory stats line. Caller holds g_rmu
static uint64_t g_tex_mis_n, g_tex_mis_shown;
uint64_t mtl_tex_mis_count(void) { return g_tex_mis_n; }
static void tex_mis_note(NvShader *sh, int stage, int slot, int tid, id<MTLTexture> t, MTLTextureType want, const char *outcome) {
    g_tex_mis_n++;
    if (slot < 0 || slot >= 256 || (sh->mis[slot >> 6] >> (slot & 63) & 1)) return;
    sh->mis[slot >> 6] |= 1ull << (slot & 63);
    if (g_tex_mis_shown++ >= 64) return;
    const tex_t *tt = tid >= 0 && tid < g_ntreg && g_treg[tid].ok ? &g_treg[tid].t : NULL;
    char bt[96] = "";
    if (t.textureType == MTLTextureTypeTextureBuffer) snprintf(bt, sizeof bt, ", %lu elements at pool offset %lu, %lu past the linear-texture alignment", (unsigned long)t.width, (unsigned long)t.bufferOffset,
                                                                (unsigned long)(t.bufferOffset % [g_dev minimumLinearTextureAlignmentForPixelFormat:t.pixelFormat]));
    MLOG("[RED] texture type mismatch: shader %s (stage %d) declares slot %d as Metal type %lu, texture ID %d is type %lu (NVN target %d, format %#x, Metal format %lu%s); %s", sh->key, stage, slot,
         (unsigned long)want, tid, (unsigned long)t.textureType, tt ? (int)tt->d.target : -1, tt ? (unsigned)tt->d.format : 0u, (unsigned long)t.pixelFormat, bt, outcome);
}
// Pixel class of a Metal format as a shader's texture type sees it (NVN_DPF_*): the Uint / Sint formats, everything else reads as float
static int mtl_pf_dpf(MTLPixelFormat pf) {
    switch ((int)pf) {
        case 13: case 23: case 33: case 53: case 63: case 73: case 91: case 103: case 113: case 123: return NVN_DPF_UINT;
        case 14: case 24: case 34: case 54: case 64: case 74: case 104: case 114: case 124: return NVN_DPF_SINT;
    }
    return NVN_DPF_FLOAT;
}
static inline int img_needs_class_view_pf(MTLTextureType tt, MTLPixelFormat pf, int dpf) {
    if (dpf == NVN_DPF_FLOAT && tt != MTLTextureTypeTextureBuffer) return 0;
    return dpf == NVN_DPF_FLOAT ? tbuf_view_format(pf, dpf) != pf : mtl_pf_dpf(pf) != dpf;
}
static int img_needs_class_view(id<MTLTexture> t, int dpf) {
    return img_needs_class_view_pf(t.textureType, t.pixelFormat, dpf);
}
// An image slot the shader declares as uint / int holding a texture of another class: on the Switch the shader's image format decides how the texel's bits are read. FINAL FANTASY TACTICS -
// The Ivalice Chronicles' UI composite blends into the RGBA8 window texture in software, loading it as r32ui and unpacking the four bytes (uirender.tec, fragment 4cf1975ed1e36590); bound as
// it was, an RGBA8Unorm texture in a texture2d<uint> argument read undefined values and translucent UI came out yellow and white. The slot gets a view of the same texel size in the
// shader's class; a texture made without the format-view usage is upgraded before the next draw pass (img_fit_upgrade), three textures in that game. Caller holds g_rmu
static int g_imfit_pend[16];
static void img_fit_upgrade(void) {
    os_unfair_lock_lock(&g_rmu);
    for (int i = 0; i < g_imfit_npend; i++) { int tid = g_imfit_pend[i];
        if (tid < 0 || tid >= g_ntreg || !g_treg[tid].ok || g_treg[tid].gone) continue;
        id<MTLTexture> b = tex_mtl_replay(&g_treg[tid].t); if (b.parentTexture) b = b.parentTexture;
        if (b && !(b.usage & MTLTextureUsagePixelFormatView)) {
            pfv_latch_add(b.pixelFormat, b.textureType);
            tex_upgrade_pfv(&g_treg[tid].t, b, MTLPixelFormatR32Uint);
        } }
    g_imfit_npend = 0;
    os_unfair_lock_unlock(&g_rmu);
}
// The same view, in the texture's own class, for a swizzled view (the channel mapping of tex_by_id): Metal gives a swizzled view only the read usage (a base of usage 0x7, a view of 0x1),
// so an RGBX8 or RGB565 image was bound as the dummy and its writes were lost. An image takes no channel mapping, as a Vulkan storage image view must have the identity swizzle.
// The view also takes the type the shader declares, with the layers fit_layers gives, as tex_fit does for sampling: Metal drops the stores to a 2D array bound to a texture2d argument.
// Mario Kart World's blob shadows (GitHub issue #1648): a compute pass writes the mips of each layer of two R8 2D arrays through one-layer array views in image slots its shader declares
// 2D; levels 1 and 2 stayed zero, and the decal that samples them drew a dark box around each kart's shadow
// A 32-bit integer buffer image can also be read or written through a float declaration, as in LEGO Star Wars' exposure histogram. Use a float view of the same buffer so the integer
// atomic slots and float load/store slots see the same bits, with the same coordinate bias (tbuf_lead).
// An sRGB texture's image is its linear twin (pf_srgb_linear; no format-view usage needed for that pair): NVN's image loads and stores convert no sRGB, as OpenGL's image units, whose
// formats have no sRGB ones, while Metal decodes a read and encodes a write through an sRGB format. Star Fox's upscaler network (ddc729bcdb4c8df9) samples its RGBA8_SRGB input, which
// the game encodes once more beforehand, and stores its output, sRGB-encoded already, into an RGBA8_SRGB image (1536x864): Metal encoded it a second time, and the picture came out
// pale and washed out, its dark parts lifted (median 0.16 → 0.46) and with them the bloom's haze and the fur's grain
// Pixel format required by Metal for an atomic image binding (32-bit R32Uint/R32Sint, or 64-bit RG32Uint on Apple9+).
static MTLPixelFormat img_atomic_pf(int dpf, int atom) {
    if (atom == 2) return dev_atomic64() ? MTLPixelFormatRG32Uint : MTLPixelFormatInvalid;
    if (atom == 1) return dpf == NVN_DPF_SINT ? MTLPixelFormatR32Sint : MTLPixelFormatR32Uint;
    return MTLPixelFormatInvalid;
}
// Zero-copy sibling texture buffer directly on base's backing MTLBuffer in format `pf` (same texel byte size, offset, width, and row pitch) with full tbuf_usage(pf),
// including MTLTextureUsageShaderAtomic when pf_atomic(pf). Metal rejects texture atomics on a newTextureViewWithPixelFormat: view of a non-atomic base (e.g. UE4's
// FRecomputeTangentsPerTrianglePassCS running atomic_fetch_add on an R32Float UAV buffer in Stellar Blade, #4093). Shares base.buffer's residency; cached in vc_set. Caller holds g_rmu.
static id<MTLTexture> tbuf_format_view(id<MTLTexture> base, MTLPixelFormat pf) {
    id<MTLBuffer> buf = base.buffer;
    if (!buf || base.textureType != MTLTextureTypeTextureBuffer || pf == MTLPixelFormatInvalid) return nil;
    size_t sb = mtl_pf_bytes(base.pixelFormat), db = mtl_pf_bytes(pf);
    if (!sb || sb != db) return nil;
    NSUInteger al = tbuf_view_align(pf), off = base.bufferOffset, row = base.bufferBytesPerRow;
    if (!al || (off % al) || (row % al) || off + row > buf.length) return nil;
    MTLTextureDescriptor *d = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:pf width:base.width resourceOptions:buf.resourceOptions usage:tbuf_usage(pf)];
    return [buf newTextureWithDescriptor:d offset:off bytesPerRow:row];
}
static id<MTLTexture> img_fit_for(int tid, id<MTLTexture> t, int dpf, MTLTextureType want, int atom, uint64_t *rid) {
    size_t n = mtl_pf_bytes(t.pixelFormat); int u = dpf == NVN_DPF_UINT, cls = img_needs_class_view(t, dpf);
    const char *class_name = dpf == NVN_DPF_FLOAT ? "float" : u ? "uint" : "int";
    MTLPixelFormat lin = pf_srgb_linear(t.pixelFormat);
    MTLPixelFormat apf = atom && want == MTLTextureTypeTextureBuffer && t.textureType == MTLTextureTypeTextureBuffer ? img_atomic_pf(dpf, atom) : MTLPixelFormatInvalid;
    if (apf != MTLPixelFormatInvalid && mtl_pf_bytes(apf) != n) apf = MTLPixelFormatInvalid;
    MTLPixelFormat pf = apf != MTLPixelFormatInvalid ? apf
                      : !cls ? (lin != MTLPixelFormatInvalid ? lin : t.pixelFormat) : dpf == NVN_DPF_FLOAT ? tbuf_view_format(t.pixelFormat, dpf)
                      : n == 1 ? (u ? MTLPixelFormatR8Uint : MTLPixelFormatR8Sint) : n == 2 ? (u ? MTLPixelFormatR16Uint : MTLPixelFormatR16Sint) : n == 4 ? (u ? MTLPixelFormatR32Uint : MTLPixelFormatR32Sint)
                      : n == 8 ? (u ? MTLPixelFormatRG32Uint : MTLPixelFormatRG32Sint) : n == 16 ? (u ? MTLPixelFormatRGBA32Uint : MTLPixelFormatRGBA32Sint) : MTLPixelFormatInvalid;
    id<MTLTexture> base = t; NSUInteger l0 = 0, s0 = 0;
    while (base.parentTexture) { l0 += base.parentRelativeLevel; s0 += base.parentRelativeSlice; base = base.parentTexture; }
    if (pf == MTLPixelFormatInvalid || tid < 0 || tid >= g_ntreg) {
        RED_ONCE(106, "image read as %s in the shader, texture of Metal format %lu (texture ID %d): no view of that class, bound as is (reads undefined)", class_name, (unsigned long)t.pixelFormat, tid); return nil; }
    NSUInteger ns = t.textureType != want ? fit_layers(t, want) : t.textureType == MTLTextureType3D ? 1 : t.arrayLength * (t.textureType == MTLTextureTypeCube || t.textureType == MTLTextureTypeCubeArray ? 6 : 1);
    if (!ns) {
        RED_ONCE(157, "image slot declared as Metal type %lu holds texture ID %d of type %lu (Metal format %lu, %lux%lu): no view bridges them, bound as is (its accesses are undefined, its stores lost)",
                 (unsigned long)want, tid, (unsigned long)t.textureType, (unsigned long)t.pixelFormat, (unsigned long)t.width, (unsigned long)t.height); return nil; }
    if (cls && !(base.usage & MTLTextureUsagePixelFormatView)) {   // made without the format-view usage (it costs lossless compression, so textures get it only when needed): upgraded before the next
        int seen = 0; for (int i = 0; i < g_imfit_npend; i++) seen |= g_imfit_pend[i] == tid;   // draw pass opens, as an upgrade copies the texture and so cannot run inside this draw's pass;
        if (!seen && g_imfit_npend < 16) g_imfit_pend[g_imfit_npend++] = tid;                  // until then the slot is bound as is
        return nil; }
    treg_t *r = &g_treg[tid];
    if (r->im && r->im_of == (__bridge void *)t && ((__bridge id<MTLTexture>)r->im).pixelFormat == pf && ((__bridge id<MTLTexture>)r->im).textureType == want) { *rid = r->im_rid; return (__bridge id<MTLTexture>)r->im; }
    if (r->im) { defer_obj_unref((__bridge id)r->im); CFRelease(r->im); r->im = r->im_of = NULL; r->im_rid = 0; }
    // Kept with the texture (vc_get), as tex_by_id's are: a render target initialized again each frame binds a new ID with a new serial over the same texture
    vc_key k; memset(&k, 0, sizeof k); k.pf = (uint32_t)pf; k.tt = (uint8_t)want; k.l0 = (uint32_t)l0; k.nl = (uint32_t)t.mipmapLevelCount; k.s0 = (uint32_t)s0; k.ns = (uint32_t)ns;
    k.sw[0] = MTLTextureSwizzleRed; k.sw[1] = MTLTextureSwizzleGreen; k.sw[2] = MTLTextureSwizzleBlue; k.sw[3] = MTLTextureSwizzleAlpha;   // no channel mapping: the same view as tex_by_id's of these parameters
    id<MTLTexture> v = vc_get(base, &k);
    if (!v) {
        v = want == MTLTextureTypeTextureBuffer && base.textureType == MTLTextureTypeTextureBuffer && base.buffer && pf_atomic(pf)
          ? tbuf_format_view(base, pf)
          : [base newTextureViewWithPixelFormat:pf textureType:want levels:NSMakeRange(l0, t.mipmapLevelCount) slices:NSMakeRange(s0, ns)];
        if (v) vc_put(base, r->t.pool, &k, v);
    }
    if (!v) { RED_ONCE(107, "cannot create the image view of class %s, Metal type %lu (texture ID %d, Metal format %lu, type %lu)", !cls ? "unchanged" : class_name, (unsigned long)want, tid, (unsigned long)t.pixelFormat, (unsigned long)t.textureType); return nil; }
    { static int once; if (cls && !once++) MLOG("image read in another class than its texture: first case texture ID %d Metal format %lu → %lu", tid, (unsigned long)t.pixelFormat, (unsigned long)pf); }
    { static int once; if (t.textureType != want && !once++) MLOG("image slot of another type than its texture: first case texture ID %d, Metal type %lu → %lu, %lu layers", tid, (unsigned long)t.textureType, (unsigned long)want, (unsigned long)ns); }
    { static int once; if (!cls && pf != t.pixelFormat && !once++) MLOG("sRGB texture bound as an image: loaded and stored raw through a view of its linear format, first case texture ID %d Metal format %lu → %lu", tid, (unsigned long)t.pixelFormat, (unsigned long)pf); }
    r->im = (void *)CFBridgingRetain(v); r->im_of = (__bridge void *)t; r->im_rid = v.gpuResourceID._impl;
    *rid = r->im_rid; return v;
}
static id<MTLTexture> img_fit(int tid, id<MTLTexture> t, int dpf, MTLTextureType want, uint64_t *rid) { return img_fit_for(tid, t, dpf, want, 0, rid); }
// A 32-bit integer texture in a slot the shader declares float: a shader with no type answer declares float (the answer table cannot say: the texture's format is known only here), and Metroid Prime
// Remastered's clustered lighting (fde1a3e769219a77 and the other world materials) fetches its R32Uint light grid through it and takes the bits back with as_type<int>. Reading an integer texture through
// a float declaration is undefined in Metal: an M6 happens to hand the bits over (no visible change), an M2 was reported to read wrong light offsets (GitHub issue #783). The slot gets the float view of
// the same size, whose read hands the stored bits over unchanged, as texture buffers do (tbuf_view_format). A texture made without the format-view usage is upgraded before the next draw pass
// (img_fit_upgrade); until then it is bound as is. Caller holds g_rmu
static id<MTLTexture> tex_float_fit(int tid, id<MTLTexture> t, uint64_t *rid) {
    MTLPixelFormat pf = tbuf_view_format(t.pixelFormat, NVN_DPF_FLOAT);
    if (pf == t.pixelFormat || tid < 0 || tid >= g_ntreg || t.textureType == MTLTextureTypeTextureBuffer) return nil;
    id<MTLTexture> base = t.parentTexture ? t.parentTexture : t;
    if (!(base.usage & MTLTextureUsagePixelFormatView)) {
        int seen = 0; for (int i = 0; i < g_imfit_npend; i++) seen |= g_imfit_pend[i] == tid;
        if (!seen && g_imfit_npend < 16) g_imfit_pend[g_imfit_npend++] = tid;
        return nil; }
    treg_t *r = &g_treg[tid];
    if (r->im && r->im_of == (__bridge void *)t && ((__bridge id<MTLTexture>)r->im).pixelFormat == pf && ((__bridge id<MTLTexture>)r->im).textureType == t.textureType) { *rid = r->im_rid; return (__bridge id<MTLTexture>)r->im; }
    if (r->im) { defer_obj_unref((__bridge id)r->im); CFRelease(r->im); r->im = r->im_of = NULL; r->im_rid = 0; }
    NSUInteger l0 = t.parentTexture ? t.parentRelativeLevel : 0, s0 = t.parentTexture ? t.parentRelativeSlice : 0;
    NSUInteger ns = t.textureType == MTLTextureType3D ? 1 : t.arrayLength * (t.textureType == MTLTextureTypeCube || t.textureType == MTLTextureTypeCubeArray ? 6 : 1);
    id<MTLTexture> v = [base newTextureViewWithPixelFormat:pf textureType:t.textureType levels:NSMakeRange(l0, t.mipmapLevelCount) slices:NSMakeRange(s0, ns) swizzle:t.swizzle];
    if (!v) { RED_ONCE(199, "cannot create the float view of an integer texture (texture ID %d, Metal format %lu)", tid, (unsigned long)t.pixelFormat); return nil; }
    { static int once; if (!once++) MLOG("integer texture sampled as float: first case texture ID %d Metal format %lu read through format %lu", tid, (unsigned long)t.pixelFormat, (unsigned long)pf); }
    r->im = (void *)CFBridgingRetain(v); r->im_of = (__bridge void *)t; r->im_rid = v.gpuResourceID._impl;
    *rid = r->im_rid; return v;
}
static inline __attribute__((always_inline)) uint64_t tex_fast_rid_meta(int tid, void **out, uint8_t *tt, uint32_t *pf) {
    uint64_t ep = treg_ep();   // first, as in tex_fast
    if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && g_treg[tid].view && g_treg[tid].view_ser == ep && treg_view_fresh(&g_treg[tid])) {
        if (!g_pool_walk) { g_treg[tid].used = g_tu_now; if (__builtin_expect(g_treg[tid].retired && g_treg[tid].used_sub != g_sub_serial, 0)) { g_treg[tid].used_sub = g_sub_serial; treg_retired_used_note(g_treg[tid].t.serial); } }   // a binding: a use (tu_pass)
        if (out) *out = g_treg[tid].view;
        if (tt) *tt = g_treg[tid].view_tt;
        if (pf) *pf = g_treg[tid].view_pf;
        return g_treg[tid].view_rid; }
    id<MTLTexture> t = tex_by_id(tid); if (out) *out = (__bridge void *)t;
    if (t && tid >= 0 && tid < g_ntreg && (__bridge void *)t == g_treg[tid].view) {
        if (tt) *tt = g_treg[tid].view_tt;
        if (pf) *pf = g_treg[tid].view_pf;
        return g_treg[tid].view_rid; }   // the view tex_by_id kept: its resource ID and metadata without a message per ID (pool_gpu, encode_args_full)
    if (t) {
        if (tt) *tt = (uint8_t)t.textureType;
        if (pf) *pf = (uint32_t)t.pixelFormat;
        return t.gpuResourceID._impl; }
    return 0;
}
static inline __attribute__((always_inline)) uint64_t tex_fast_rid(int tid, void **out) {
    return tex_fast_rid_meta(tid, out, NULL, NULL);
}
// Hot-path compressed resolution-family checks using the immutable owner/geometry cached on treg_t beside rp->view (no parentTexture / objc_getAssociatedObject per bind). Caller holds g_rmu.
static inline __attribute__((always_inline)) int treg_fam_valid(int tid, __unsafe_unretained id<MTLTexture> t) {
    if (tid >= 0 && tid < g_ntreg && (g_treg[tid].view == (__bridge void *)t || (g_treg[tid].im == (__bridge void *)t && g_treg[tid].im_of == g_treg[tid].view))) {
        void *fam = g_treg[tid].view_fam;
        return __builtin_expect(!fam, 1) || atomic_load_explicit(&((__bridge NvImageHeap *)fam)->valid_wh, memory_order_acquire) == g_treg[tid].view_fam_wh;
    }
    return fam_is_valid(t);
}
static inline __attribute__((always_inline)) int treg_fam_pool_ok(int tid, __unsafe_unretained id<MTLTexture> t, uint64_t serial) {
    if (tid >= 0 && tid < g_ntreg && g_treg[tid].view == (__bridge void *)t) {
        void *fam = g_treg[tid].view_fam;
        if (__builtin_expect(!fam, 1)) return 1;
        __unsafe_unretained NvImageHeap *fo = (__bridge NvImageHeap *)fam; uint64_t fwh = g_treg[tid].view_fam_wh;
        fam_track_pool_serial(fo, serial, fwh);
        return atomic_load_explicit(&fo->valid_wh, memory_order_acquire) == fwh;
    }
    if (!atomic_load_explicit(&g_image_heap_comp_n, memory_order_relaxed)) return 1;
    uint64_t fwh = 0; NvImageHeap *fo = fam_owner(t, &fwh);
    if (!fo || !fo->compressed) return 1;
    fam_track_pool_serial(fo, serial, fwh);
    return atomic_load_explicit(&fo->valid_wh, memory_order_acquire) == fwh;
}
static MTLSamplerAddressMode wrapm(int w) {
    switch (w) { case 0: case 7: return MTLSamplerAddressModeClampToEdge; case 1: return MTLSamplerAddressModeRepeat;
        case 3: case 2: return MTLSamplerAddressModeMirrorClampToEdge; case 5: case 4: return MTLSamplerAddressModeClampToBorderColor;
        case 6: return MTLSamplerAddressModeMirrorRepeat; }
    return MTLSamplerAddressModeRepeat;
}
// The driver seeds slot 0 of each sampler pool (NVN SDKs 11.4.3 / 15.3.0 and NVN2 SDK 20.5.19).
// All pools can share this Metal state. Use a distinct ID because 0 in replay means no binding.
enum { SAMP_POOL_ZERO = -1 };
static uint64_t g_samp_zero_rid, g_samp_zero_u_rid;
static void *g_samp_zero_v;
static id<MTLSamplerState> samp_pool_zero(void) {   // Caller holds g_rmu
    static id<MTLSamplerState> s;
    if (!s) {
        MTLSamplerDescriptor *d = [MTLSamplerDescriptor new];
        d.minFilter = d.magFilter = MTLSamplerMinMagFilterLinear;
        d.mipFilter = MTLSamplerMipFilterNotMipmapped;
        d.sAddressMode = d.tAddressMode = d.rAddressMode = MTLSamplerAddressModeClampToEdge;
        d.lodMaxClamp = 15;
        d.supportArgumentBuffers = YES;
        s = [g_dev newSamplerStateWithDescriptor:d];
        g_samp_zero_rid = s.gpuResourceID._impl;
        g_samp_zero_v = (__bridge void *)s;
    }
    return s;
}
static id<MTLSamplerState> samp_pool_zero_u(void) {   // Unnormalized twin of reserved pool sampler 0. Caller holds g_rmu
    static id<MTLSamplerState> s;
    if (!s) {
        MTLSamplerDescriptor *d = [MTLSamplerDescriptor new];
        d.normalizedCoordinates = NO;
        d.minFilter = d.magFilter = MTLSamplerMinMagFilterLinear;
        d.mipFilter = MTLSamplerMipFilterNotMipmapped;
        d.sAddressMode = d.tAddressMode = d.rAddressMode = MTLSamplerAddressModeClampToEdge;
        d.lodMaxClamp = 15;
        d.supportArgumentBuffers = YES;
        s = [g_dev newSamplerStateWithDescriptor:d];
        g_samp_zero_u_rid = s.gpuResourceID._impl;
    }
    return s;
}
static MTLSamplerAddressMode rect_wrapm(uint8_t w) {   // Metal requires clamp-to-edge/zero/border for normalizedCoordinates=NO (same as NVN rectangle textures)
    MTLSamplerAddressMode m = wrapm(w);
    return (m == MTLSamplerAddressModeClampToEdge || m == MTLSamplerAddressModeClampToZero || m == MTLSamplerAddressModeClampToBorderColor)
        ? m : MTLSamplerAddressModeClampToEdge;
}
static inline int treg_is_rect(int tid) {   // Caller holds g_rmu
    return atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed) && tid >= 0 && tid < g_ntreg && g_treg[tid].ok && tex_reg_target(&g_treg[tid]) == NVN_TEXTURE_TARGET_RECTANGLE;
}
// Maxwell / D3D11–12 clamps LOD as max(min, min(max, lod)), so lod_min takes precedence when lod_min > lod_max.
// Metal evaluates min(max(lod, lodMinClamp), lodMaxClamp), where lodMaxClamp wins instead (measured on Apple M4 Pro:
// lodMinClamp=2.3, lodMaxClamp=0.0 samples mip 0.0). Raising lodMaxClamp to at least lodMinClamp matches Maxwell.
static inline void samp_lod_clamp(float raw_min, float raw_max, float *out_min, float *out_max) {
    float lo = raw_min > 0.f ? raw_min : 0.f;
    float hi = raw_max > lo ? raw_max : lo;
    *out_min = lo;
    *out_max = hi;
}
// Unnormalized-coordinate sampler twin for NVN_TEXTURE_TARGET_RECTANGLE textures/views (GL_TEXTURE_TARGET_RECTANGLE / TIC normalized_coords=0).
// On NVN the same sampler ID can pair with both 2D (normalized) and RECTANGLE (unnormalized) textures, so this state is created lazily per sid. Caller holds g_rmu.
static id<MTLSamplerState> samp_rect(int sid, int border, uint64_t *rid_out) {
    if (sid == SAMP_POOL_ZERO) { id<MTLSamplerState> s = samp_pool_zero_u(); *rid_out = g_samp_zero_u_rid; return s; }
    if (sid <= 0 || sid >= g_nsreg || !g_sreg_ok[sid]) return nil;
    if (!border && g_sview_u[sid]) { *rid_out = g_srid_u[sid]; return (__bridge id<MTLSamplerState>)g_sview_u[sid]; }
    if (border && g_sview_wu[sid]) { *rid_out = g_srid_wu[sid]; return (__bridge id<MTLSamplerState>)g_sview_wu[sid]; }
    if (!g_sview_u[sid]) {
        samp_par p = g_sreg[sid];
        MTLSamplerDescriptor *d = [MTLSamplerDescriptor new];
        d.normalizedCoordinates = NO;
        d.magFilter = p.magf ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
        d.minFilter = (p.minf == 1 || p.minf == 3 || p.minf == 5) ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
        d.mipFilter = MTLSamplerMipFilterNotMipmapped;   // Metal requires NotMipmapped and maxAnisotropy=1 for unnormalized coordinates
        d.sAddressMode = rect_wrapm(p.ws); d.tAddressMode = rect_wrapm(p.wt); d.rAddressMode = rect_wrapm(p.wr);
        float lod_min, lod_max; samp_lod_clamp(p.lod_min, p.lod_max, &lod_min, &lod_max);
        d.lodMinClamp = lod_min; d.lodMaxClamp = lod_max;
        d.lodBias = p.lod_bias < -16 ? -16 : p.lod_bias > 15.99f ? 15.99f : p.lod_bias;
        d.maxAnisotropy = 1;
        if (p.cmp_mode) d.compareFunction = (MTLCompareFunction)(p.cmp_func - 1);
        int bn, bw; float k[4]; const uint8_t wrap[3] = { p.ws, p.wt, p.wr }; int twin = nvn_border(p.border, wrap, p.reduction, &bn, &bw, k);
        d.borderColor = (MTLSamplerBorderColor)bn;
        d.supportArgumentBuffers = YES;
        id<MTLSamplerState> s = [g_dev newSamplerStateWithDescriptor:d];
        if (s) { g_sview_u[sid] = (void *)CFBridgingRetain(s); g_srid_u[sid] = s.gpuResourceID._impl; }
        if (s && twin) {
            d.borderColor = (MTLSamplerBorderColor)bw; id<MTLSamplerState> t = [g_dev newSamplerStateWithDescriptor:d];
            if (t) { g_sview_wu[sid] = (void *)CFBridgingRetain(t); g_srid_wu[sid] = t.gpuResourceID._impl; }
        }
    }
    if (border && g_sview_wu[sid]) { *rid_out = g_srid_wu[sid]; return (__bridge id<MTLSamplerState>)g_sview_wu[sid]; }
    if (g_sview_u[sid]) { *rid_out = g_srid_u[sid]; return (__bridge id<MTLSamplerState>)g_sview_u[sid]; }
    return nil;
}
static id<MTLSamplerState> samp_by_id(int sid) {   // Caller holds g_rmu
    if (sid == SAMP_POOL_ZERO) return samp_pool_zero();
    if (g_spool_n && sid >= g_spool_n) { if (!g_stat_samp_oob++) MLOG("sampler ID %d outside the pool (capacity %d) treated as an empty slot", sid, g_spool_n); return nil; }
    if (sid < 0 || sid >= g_nsreg || !g_sreg_ok[sid]) {
        if (sid == 0xfff) { if (!g_stat_samp_oob++) MLOG("sampler ID %d (all-ones sentinel) not registered: treated as an empty slot", sid); return nil; }
        RED_ONCE(12, "sampler ID %d not registered", sid); return nil;
    }
    if (g_sview[sid]) return (__bridge id<MTLSamplerState>)g_sview[sid];
    samp_par p = g_sreg[sid];
    MTLSamplerDescriptor *d = [MTLSamplerDescriptor new];
    d.magFilter = p.magf ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
    d.minFilter = (p.minf == 1 || p.minf == 3 || p.minf == 5) ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
    d.mipFilter = p.minf <= 1 ? MTLSamplerMipFilterNotMipmapped : (p.minf == 2 || p.minf == 3) ? MTLSamplerMipFilterNearest : MTLSamplerMipFilterLinear;
    d.sAddressMode = wrapm(p.ws); d.tAddressMode = wrapm(p.wt); d.rAddressMode = wrapm(p.wr);
    float lod_min, lod_max; samp_lod_clamp(p.lod_min, p.lod_max, &lod_min, &lod_max);
    d.lodMinClamp = lod_min; d.lodMaxClamp = lod_max;
    d.lodBias = p.lod_bias < -16 ? -16 : p.lod_bias > 15.99f ? 15.99f : p.lod_bias;   // SetLodBias: Maxwell's sampler bias, Metal 26's range [-16, 15.99]
    static int aniso_floor = -1;
    if (aniso_floor < 0) {
        aniso_floor = nvn_aniso_env(getenv("DM_NVN_ANISO"));
        if (aniso_floor) MLOG("DM_NVN_ANISO: surface samplers filter with anisotropy %d or more", aniso_floor);
    }
    float aniso = nvn_aniso_floor(p.minf, p.magf, p.cmp_mode, p.reduction, p.lod_min, p.lod_max, p.aniso, aniso_floor);
    NSUInteger game_aniso = p.aniso < 1 ? 1 : p.aniso > 16 ? 16 : (NSUInteger)p.aniso;
    d.maxAnisotropy = aniso < 1 ? 1 : aniso > 16 ? 16 : (NSUInteger)aniso;
    if (p.cmp_mode) d.compareFunction = (MTLCompareFunction)(p.cmp_func - 1);
    // Reduction (NVN 1 min / 2 max): the minimum or maximum of the texels a filtered sample covers, per channel (Metal 26). Pokémon Legends: Z-A builds its depth pyramid with a min sampler
    // (151607c7a92386cc reads the level above at an explicit LOD) and tests occlusion boxes against it; averaged, the pyramid is nearer than the scene at depth edges. Metal ignores the reduction
    // with a nearest or no mip filter, so such samplers filter mips linearly: at the integer LODs reductions are used with that gives the same level, and a sampler without mips keeps to the base
    // level through the LOD clamp
    if (p.reduction == 1 || p.reduction == 2) {
        d.reductionMode = p.reduction == 1 ? MTLSamplerReductionModeMinimum : MTLSamplerReductionModeMaximum;
        if (d.mipFilter == MTLSamplerMipFilterNotMipmapped) { d.lodMinClamp = 0; d.lodMaxClamp = 0; }
        d.mipFilter = MTLSamplerMipFilterLinear;
    }
    int bn, bw; float k[4]; const uint8_t wrap[3] = { p.ws, p.wt, p.wr }; int twin = nvn_border(p.border, wrap, p.reduction, &bn, &bw, k);   // border colours Metal lacks (nvn_border.h)
    d.borderColor = (MTLSamplerBorderColor)bn;
    d.supportArgumentBuffers = YES;
    id<MTLSamplerState> s = [g_dev newSamplerStateWithDescriptor:d];
    if (s) { g_sview[sid] = (void *)CFBridgingRetain(s); g_srid[sid] = s.gpuResourceID._impl; }
    int raised_aniso = s && d.maxAnisotropy != game_aniso;
    if (raised_aniso) {   // DM_NVN_ANISO raised it: keep the game's own state too, for single-level textures (nvn_aniso.h nvn_aniso_tex)
        NSUInteger raised = d.maxAnisotropy; d.maxAnisotropy = game_aniso;
        id<MTLSamplerState> g = [g_dev newSamplerStateWithDescriptor:d];
        if (g) { g_sview_g[sid] = (void *)CFBridgingRetain(g); g_srid_g[sid] = g.gpuResourceID._impl; atomic_store_explicit(&g_has_aniso_lone, 1, memory_order_relaxed); }
        d.maxAnisotropy = raised;
    }
    if (s && twin) {
        d.borderColor = (MTLSamplerBorderColor)bw; id<MTLSamplerState> t = [g_dev newSamplerStateWithDescriptor:d];
        if (t) { g_sview_w[sid] = (void *)CFBridgingRetain(t); g_srid_w[sid] = t.gpuResourceID._impl; memcpy(g_sbk[sid], k, sizeof k); }
        if (t && raised_aniso) {   // matching game-anisotropy border twin so r + (w - r) * k never mixes raised and game anisotropy
            d.maxAnisotropy = game_aniso;
            id<MTLSamplerState> tg = [g_dev newSamplerStateWithDescriptor:d];
            if (tg) { g_sview_wg[sid] = (void *)CFBridgingRetain(tg); g_srid_wg[sid] = tg.gpuResourceID._impl; }
        }
        static int nlog; if (nlog++ < 16) MLOG("sampler ID %d: border colour %g,%g,%g,%g, which Metal lacks: Metal colour %d, corrected in the shaders through a twin of colour %d", sid, p.border[0], p.border[1], p.border[2], p.border[3], bn, bw);
    }
    return s;
}
static inline __attribute__((always_inline)) void *samp_fast(int sid) {
    if (sid > 0 && sid < g_nsreg && g_sreg_ok[sid] && g_sview[sid]) return g_sview[sid];
    if (sid == SAMP_POOL_ZERO && g_samp_zero_v) return g_samp_zero_v;
    return (__bridge void *)samp_by_id(sid);
}
static inline int samp_known(int sid) {
    return sid == SAMP_POOL_ZERO || (sid > 0 && sid < g_nsreg && g_sreg_ok[sid]);
}
static inline uint64_t samp_rid(int sid) {
    return sid == SAMP_POOL_ZERO ? g_samp_zero_rid : sid > 0 && sid < g_nsreg ? g_srid[sid] : 0;
}

// Per-frame scratch arenas and geometry private scratch live in nvn_mem.m (Layer 1).
// arena_begin / arena_commit stay here because they invalidate replay caches and trim gmem_pool.
void arena_begin(void) {
    g_arena_epoch++; g_ubo_rc_gen++; g_hu_gen++;
    if (!g_arenas) { g_arenas = [NSMutableArray array]; g_sub_arenas = [NSMutableArray array]; }
    g_cur_arena = nil;
    arena_trim(ARENA_IDLE);
    ubq_trim(ARENA_IDLE, NULL);
    b2tq_trim(ARENA_IDLE, NULL);
    sbq_trim(ARENA_IDLE, NULL);
    gmem_pool_trim(ARENA_IDLE, NULL);
    if (g_arena_next) { NvArena *a = g_arena_next; g_arena_next = nil; [g_arenas removeObjectIdenticalTo:a]; [g_sub_arenas addObject:a]; g_cur_arena = a; }
}
void arena_commit(uint64_t fence) {
    g_arena_epoch++; g_ubo_rc_gen++; g_hu_gen++;
    geo_big_commit(fence);
    for (NvArena *a in g_sub_arenas) { a->fence = fence; [g_arenas addObject:a]; }
    [g_sub_arenas removeAllObjects];
    g_arena_next = arena_share_on() && g_cur_arena && g_cur_arena->len <= ARENA_KEEP && g_cur_arena->used + 256 <= g_cur_arena->len ? g_cur_arena : nil;
    g_cur_arena = nil;
}

// ---------- Draw state ----------
static struct {
    const prog_t *prog;
    const prog_t *cprog;       // compute program: NVN binds it apart from the graphics stages (see OP_BIND_PROGRAM in state_op)
    const prog_t *rprog;       // ray-tracing program: native RT binding does not replace graphics or compute
    p_prim_restart restart;
    const prog_t *bst[5];      // program bound per stage (NVN stage bits 1 vertex 2 fragment 4 geometry 8 / 16 tessellation, indices as in NvProg.sh), see bind_stages
    blend_st blend[8]; color_st color; chmask_st chmask; ms_st ms; poly_st poly; ds_st ds;
    va_st attr[32]; int nattr; vs_st stream[16]; int nstream;
    NVNbufferRange vbuf[16];
    p_bind_buf ubo[NVN_RESOURCE_STAGES][16], ssbo[NVN_RESOURCE_STAGES][16]; uint16_t ubo_set[NVN_RESOURCE_STAGES];   // ubo_set: the uniform slots a bind has set (cbuf_slot: an empty binding the game made, apart from a slot never bound)
    uint64_t tex[NVN_RESOURCE_STAGES][NTEX], samp[NVN_RESOURCE_STAGES][128], img[NVN_RESOURCE_STAGES][32];   // pool-relative hardware handles; resolved against the active pools only when read
    uint64_t acceleration[9][32];   // NVN2 AS bindings belong to the queue, including compute5 and ray-tracing8
    uint32_t st_vmask[2], st_wmask[2], st_ref[2];
    p_poly_offset po; float vp[16][4]; float dr[2]; uint8_t vp_origin[16]; int has_vp; int depth_clamp; int patch_size; float line_width; uint8_t vp_sw[16][4];   // vp_sw: viewport swizzles XOR the identity (p_vp_swizzle)
    float blend_color[4], alpha_ref; int64_t copy_stride, copy_img_stride;   // alpha_ref: SetAlphaRef (at_bind)
    p_depth_bounds dbnd;   // SetDepthBounds as the game set it (draw_ resolves it, nvn_dbnd.h); off after state_reset, as on a new NVN queue
    uint8_t push[2][DMSH_PUSH_BLOCKS * DMSH_PUSH_SIZE];   // separate eight-bank NVN2 graphics/compute groups (p_push_const); RT consumes the compute group
    p_tf_bind tf[4]; int tf_on, rast_discard;   // capture buffers and enables; byte offsets and captured count stay on the GPU (nvn_feedback.inc)
    int tex_base, samp_base;   // host-table bases of the texture / sampler pool bound (OP_SET_TEX_POOL / OP_SET_SAMP_POOL), for every descriptor handle, whether bound explicitly or read from uniforms
} S;
// Explicit viewports carry the device origin at recording time, independently of
// the submitting queue's raster flip and later device changes. Legacy records and
// the implicit full-target viewport keep the current device-origin fallback.
static int vp_origin_ll(void) {
    return S.vp_origin[0] ? S.vp_origin[0] == NVN_WINDOW_ORIGIN_MODE_LOWER_LEFT + 1 : atomic_load_explicit(&g_origin_ll, memory_order_relaxed);
}
static inline int resource_range_fits(int stage, int first, int count, int slots) {
    return (unsigned)stage < NVN_RESOURCE_STAGES && first >= 0 && count >= 0 && first <= slots && count <= slots - first;
}
// Resolve the hardware's relative IDs at use, after command lists have inherited or changed the queue's pools. Never save these host IDs into command memory or binding state.
static inline uint64_t bound_handle(uint64_t h) {
    uint32_t w = (uint32_t)h;
    if (!w) return 0;
    unsigned t = w & 0xfffff, s = w >> 20;
    uint64_t tb = t ? t + (uint64_t)S.tex_base : 0;
    if (tb > 0xfffffu) tb = 0xfffffu;
    return tb | (s ? s + (uint64_t)S.samp_base : 0) << 20;
}
static inline int bound_samp_id(uint64_t h) {
    int sid = (int)(h >> 20);
    return sid || !h ? sid : SAMP_POOL_ZERO;
}
// Pool slot 0 is reserved by NVN, so a non-zero handle whose texture ID is 0 (e.g. a combined
// handle with a nonzero sampler ID, or uniform bits like 1.0f = 0x3f800000) resolves to slot 0
// of the active pool only when the game actually registered a texture there; otherwise it stays
// unbound (-1) without raising a "not registered" [RED].
static inline int tex_slot0_id(void) {
    int b = S.tex_base;
    return b >= 0 && b < (1 << 20) && atomic_load_explicit(&g_tser[b], memory_order_acquire) ? b : -1;
}
static inline int bound_tex_id(uint64_t h) {
    if (!h) return -1;
    int tid = (int)(h & 0xfffff);
    return tid ? tid : tex_slot0_id();
}
static inline uint64_t bound_tex(int stage, int reg) {
    if ((unsigned)stage >= NVN_RESOURCE_STAGES || (unsigned)reg >= NTEX) return 0;
    return bound_handle(tex_slot_h(S.tex[stage], S.img[stage], reg));
}
static inline uint64_t bound_img(int stage, int reg) {
    if ((unsigned)stage >= NVN_RESOURCE_STAGES || (unsigned)reg >= 32) return 0;
    return bound_handle(S.img[stage][reg]);
}
// The handle c2 holds at byte b, as encode_args fills the table (DRV2): a combined slot (past slot 31 the image there, tex_slot_h), a separate texture, else none
static uint64_t c2_handle(int stage, unsigned b) {
    if ((unsigned)stage >= NVN_RESOURCE_STAGES) return 0;
    if (b >= DMSH_C2_TEX && b < DMSH_C2_SEPTEX && !((b - DMSH_C2_TEX) % DMSH_C2_ROW)) return bound_tex(stage, (b - DMSH_C2_TEX) / DMSH_C2_ROW);
    if (b >= DMSH_C2_SEPTEX && b < DMSH_C2_SAMP && !((b - DMSH_C2_SEPTEX) % DMSH_C2_ROW)) return bound_handle(S.tex[stage][NVN_SEPTEX_SLOT0 + (b - DMSH_C2_SEPTEX) / DMSH_C2_ROW]);
    if (b >= DMSH_C2_SAMP && b < DMSH_C2_SAMP + DMSH_C2_ROW * DMSH_C2_SEP_SLOTS && !((b - DMSH_C2_SAMP) % DMSH_C2_ROW)) return bound_handle(S.samp[stage][(b - DMSH_C2_SAMP) / DMSH_C2_ROW]);
    return 0;
}
// Argument blocks are valid by generation, not by a flag per stage. Each change of a stage's bindings takes the next number of one sequence for every stage: g_args_gen for any binding,
// g_args_ugen for what its uniform slots point at only (OP_BIND_UBO, ubd_dirty). A block keeps the numbers it was written at (NvShader ab_gen / ab_ugen) and is reused only while both still
// hold, patched when only the uniform one moved (encode_args_). A flag cleared by whichever shader wrote the stage's block last told the next shader on that stage nothing: another shader
// of the stage could write in between, clear it, and leave the first one's block from before the change looking current (PR #2249)
static uint64_t g_args_seq = NVN_RESOURCE_STAGES, g_args_gen[NVN_RESOURCE_STAGES] = {1, 2, 3, 4, 5, 6, 7}, g_args_ugen[NVN_RESOURCE_STAGES];   // the starting numbers differ per stage: a block is never current on a stage it was not written for
static uint64_t g_args_bind_gen[NVN_RESOURCE_STAGES] = {1, 2, 3, 4, 5, 6, 7};   // non-UBO, non-push stage binding generation (not bumped by OP_PUSH_CONST)
static uint64_t g_args_ngen[NVN_RESOURCE_STAGES] = {1, 2, 3, 4, 5, 6, 7};   // non-UBO/SSBO stage generation (geo_mesh_encode patches when only g_geo_bind / UBO / SSBO changed)
static uint64_t g_args_other_gen[NVN_RESOURCE_STAGES] = {1, 2, 3, 4, 5, 6, 7};   // bumped on anything other than UBO/SSBO/TEX/SAMP/PUSH/compute-program binds (gates encode_args_patch_slots)
static uint64_t g_push_gen[2] = {1, 2};   // bumped on OP_PUSH_CONST (0 graphics, 1 compute): only shaders with push bindings check it
static uint64_t g_tex_gen[NVN_RESOURCE_STAGES], g_samp_gen[NVN_RESOURCE_STAGES], g_ssbo_gen[NVN_RESOURCE_STAGES], g_img_gen[NVN_RESOURCE_STAGES], g_as_gen[NVN_RESOURCE_STAGES];
static uint64_t g_args_ubd_ugen[NVN_RESOURCE_STAGES], g_ubo_sgen[NVN_RESOURCE_STAGES][16], g_ssbo_sgen[NVN_RESOURCE_STAGES][16];   // g_args_ubd_ugen: bumped only when a UBO change can overlap [g_ubd_env_lo, g_ubd_env_hi); g_ubo_sgen / g_ssbo_sgen: per-slot last change seq
static uint64_t g_tex_sgen[NVN_RESOURCE_STAGES][NTEX], g_samp_sgen[NVN_RESOURCE_STAGES][128];   // per-slot last texture / separate-sampler bind seq
static uint64_t g_cbsize_gen[NVN_RESOURCE_STAGES] = {1, 2, 3, 4, 5, 6, 7};   // bumped when any UBO slot's bound size or bound/unbound presence changes on a stage
static uint64_t g_vattr_gen = 1, g_vstream_gen = 1;   // bumped on OP_BIND_VATTR / OP_BIND_VSTREAM and state restores
static uint32_t g_vbuf_unaligned_mask = 0x10000u;   // bit s: stream s has non-zero size and (address & 3) != 0; bit 16: unknown / rescan needed
static uint64_t g_args_wrote[NVN_RESOURCE_STAGES];   // g_args_seq when the stage last wrote a block: a stage changed since then needs no new number (ubd_dirty)
static inline void args_dirty(int st) { uint64_t seq = ++g_args_seq; g_args_gen[st] = seq; g_args_bind_gen[st] = seq; g_args_ngen[st] = seq; g_args_other_gen[st] = seq; g_img_gen[st] = seq; g_as_gen[st] = seq; }
static inline void args_dirty_ubo(int st) { g_args_ugen[st] = ++g_args_seq; }
static inline void args_dirty_ubo_reg(int st, int reg) { uint64_t seq = ++g_args_seq; g_args_ugen[st] = seq; g_ubo_sgen[st][reg] = seq; }
static inline void args_dirty_ssbo_reg(int st, int reg) { uint64_t seq = ++g_args_seq; g_args_gen[st] = seq; g_args_bind_gen[st] = seq; g_ssbo_gen[st] = seq; g_ssbo_sgen[st][reg] = seq; }
static inline void args_dirty_tex_slot(int st, int slot) { uint64_t seq = ++g_args_seq; g_args_gen[st] = seq; g_args_bind_gen[st] = seq; g_args_ngen[st] = seq; g_tex_gen[st] = seq; g_tex_sgen[st][slot] = seq; }
static inline void args_dirty_as(int st) { uint64_t seq = ++g_args_seq; g_args_gen[st] = seq; g_args_bind_gen[st] = seq; g_args_ngen[st] = seq; g_args_other_gen[st] = seq; g_as_gen[st] = seq; }
static inline void args_dirty_cprog(void) { uint64_t seq = ++g_args_seq; g_args_gen[5] = seq; g_args_bind_gen[5] = seq; g_args_ngen[5] = seq; }
static inline void args_dirty_all(void) {
    for (int st = 0; st < NVN_RESOURCE_STAGES; st++) {
        args_dirty(st);
        uint64_t seq = g_args_seq;
        g_tex_gen[st] = seq; g_samp_gen[st] = seq; g_ssbo_gen[st] = seq;
        g_args_ubd_ugen[st] = seq;
    }
    g_push_gen[0] = ++g_args_seq; g_push_gen[1] = ++g_args_seq;
}
static inline void cbsize_dirty_all(void) { for (int st = 0; st < NVN_RESOURCE_STAGES; st++) g_cbsize_gen[st]++; }
static inline int args_changed(int st) { return g_args_gen[st] > g_args_wrote[st] || g_args_ugen[st] > g_args_wrote[st]; }   // a binding of the stage changed since it last wrote a block
// A deferred inline update changes what the draws after it read through the uniform bindings it overlaps (they get a shadow): the argument blocks of those stages are written again.
// Only those: marking every stage made each later draw encode all of its blocks again, which with the updates kept across passes cost about 1.5 ms a frame in Breath of the Wild.
// Only the uniform slots change, so it marks them as a binding change does (args_dirty_ubo): a block whose shader reads its uniforms only as uniforms is patched (encode_args_)
typedef struct { uint64_t addr, sz, sgen, backing; uint8_t alias; } ubd_sp_cache;
static ubd_sp_cache g_ubd_sp_c[NVN_RESOURCE_STAGES][16];
static int ubd_dirty(uint64_t lo, uint64_t hi) {
    int hit = 0;
    uint64_t sgen = nvn_sparse_gen_fast();
    int sparse = sgen && hi > lo && nvn_sparse_read_alias(lo, hi);
    uint64_t plo = 0, phi = 0;
    if (sparse) {
        uint64_t n = hi - lo, b = nvn_sparse_backing_span(lo, n);
        if (b && n <= UINT64_MAX - b) { plo = b; phi = b + n; }
    }
    for (int st = 0; st < NVN_RESOURCE_STAGES; st++) {
        uint16_t mask = S.ubo_set[st];
        if (!mask) continue;
        uint64_t seq = 0;
        while (mask) {
            int r = __builtin_ctz(mask);
            mask &= (uint16_t)(mask - 1);
            const p_bind_buf *u = &S.ubo[st][r];
            uint64_t sz = u->size > UINT64_MAX - 255ull ? UINT64_MAX : u->size ? (u->size + 255ull) & ~UINT64_C(255) : 1ull;
            if (!u->addr) continue;
            int ov = sz > UINT64_MAX - u->addr || (lo < u->addr + sz && u->addr < hi);
            if (!ov && sparse) {
                ubd_sp_cache *c = &g_ubd_sp_c[st][r];
                if (c->addr != u->addr || c->sz != sz || c->sgen != sgen) {
                    c->addr = u->addr; c->sz = sz; c->sgen = sgen;
                    c->alias = (uint8_t)(nvn_sparse_read_alias(u->addr, u->addr + sz) != 0);
                    c->backing = c->alias ? nvn_sparse_backing_span(u->addr, sz) : 0;
                }
                if (c->alias) {
                    if (plo) {
                        uint64_t ub = c->backing;
                        ov = (ub && sz <= UINT64_MAX - ub) ? (plo < ub + sz && ub < phi) : 1;
                    } else ov = 1;
                }
            }
            if (ov) {
                if (!seq) { seq = ++g_args_seq; g_args_ugen[st] = seq; g_args_ubd_ugen[st] = seq; }
                g_ubo_sgen[st][r] = seq;
                hit = 1;
            }
        }
    }
    return hit;
}
static void ubd_dirty_ranges(const uint64_t *los, const uint64_t *his, int nr) {   // sorted disjoint [los[k], his[k])
    if (nr <= 0) return;
    for (int st = 0; st < NVN_RESOURCE_STAGES; st++) {
        uint64_t seq = 0;
        for (int r = 0; r < 16; r++) {
            const p_bind_buf *u = &S.ubo[st][r];
            if (!u->addr) continue;
            uint64_t sz = u->size > UINT64_MAX - 255ull ? UINT64_MAX : u->size ? (u->size + 255ull) & ~UINT64_C(255) : 1ull;
            int hit = sz > UINT64_MAX - u->addr;
            if (!hit) {
                uint64_t ulo = u->addr, uhi = ulo + sz;
                int a = 0, b = nr;
                while (a < b) { int m = (a + b) / 2; if (his[m] <= ulo) a = m + 1; else b = m; }
                hit = a < nr && los[a] < uhi;
            }
            if (hit) {
                if (!seq) { seq = ++g_args_seq; g_args_ugen[st] = seq; g_args_ubd_ugen[st] = seq; }
                g_ubo_sgen[st][r] = seq;
            }
        }
    }
}
// NVN permits byte-aligned vertex streams; Metal drops the low two address bits. Keep an aligned copy in the submission arena.
// A CPU copy is safe only without GPU writers (including earlier submissions and sparse aliases). Otherwise copy on the GPU before
// opening the draw's encoder. Guest writes and pool remaps invalidate reuse; scratch copies themselves do not change guest memory.
// The same copy bounds a stream the draw reads past: Maxwell's fetch stops at the size the stream was bound with and reads zeros beyond it, Metal's reads on into
// whatever follows. Such a stream (vbuf_need) gets the bound bytes followed by zeros up to the last byte the draw reads. Super Mario Odyssey's agl mist composite
// draws 9 vertices from a 36-byte stream holding one full-screen triangle: the 6 vertices past it read the pool's next bytes, which drew a second triangle of the
// mist over the scene (hard-edged white slabs in the Cascade Kingdom)
#define VBUF_COPY_MAX (64u << 20)
typedef struct { uint64_t gpu, epoch, writes; uint32_t sbw; int npend; } vbuf_copy;
static nvn_hmap g_vbuf_unaligned = {.klen = 24};
static uint64_t g_vbuf_write_epoch;   // shader writes invalidate snapshots without disturbing indirect conversions of the same draw
static uint64_t g_vbuf_need[16];   // per stream: the bytes the draw reads when that is more than the bound size, else 0
static uint64_t vbuf_unaligned(uint64_t addr, uint64_t size, uint64_t need, int prepare) {   // need: 0, or the copy's length (more than size; zeros past size)
    uint64_t key[3] = {addr, size, need}, len = need > size ? need : size; vbuf_copy *c = nvn_hm_get(&g_vbuf_unaligned, key);
    if (c && !prepare) return c->gpu;
    if (c) {
        int changed = c->epoch != g_wr_epoch || c->writes != g_vbuf_write_epoch || c->sbw != g_sbw_gen || c->npend != g_npend;
        int dirty = size && (g_pend_over || g_sbw_over || (changed && nvn_sparse_read_alias(addr, addr + size))
            || (changed && sbw_hits(addr, addr + size))
            || (c->npend != g_npend && pend_last(addr, size) >= c->npend));
        if (!dirty) { c->epoch = g_wr_epoch; c->writes = g_vbuf_write_epoch; c->sbw = g_sbw_gen; c->npend = g_npend; return c->gpu; }
    }
    void *mb = NULL; uint64_t mo = 0;
    if (len > VBUF_COPY_MAX || (size && !mtl_addr(addr, size, &mb, &mo))) {
        if (need) RED_ONCE(121, "a draw reads %llu bytes of the vertex stream at %#llx, bound with %llu: no copy padded with zeros, so Metal reads past the bound range", (unsigned long long)need, (unsigned long long)addr, (unsigned long long)size);
        else RED_ONCE(120, "vertex stream at an address not 4-byte aligned (%#llx, %llu bytes) could not be copied: bound as it is, which Metal reads from the aligned address below", (unsigned long long)addr, (unsigned long long)size);
        return 0;
    }
    id<MTLBuffer> src = (__bridge id<MTLBuffer>)mb;
    int cpu = !size || (!pend_hits(addr, size) && !g_sbw_over && !sbw_hits(addr, addr + size) && !hw_sub_hits(addr, addr + size) && !gw_live(addr, addr + size)
        && !nvn_sparse_read_alias(addr, addr + size) && nvn_host_readable(addr, size) && src.contents);
    if (!cpu && !prepare) MDIE("unaligned vertex stream was not prepared before its render encoder");
    id<MTLBuffer> ab; size_t off = arena_alloc((size_t)len, &ab);
    if (len > size) memset((uint8_t *)ab.contents + off + size, 0, (size_t)(len - size));   // the bytes past the bound range read as zeros
    if (cpu) { if (size) memcpy((uint8_t *)ab.contents + off, (const uint8_t *)src.contents + mo, (size_t)size); }
    else {
        g_blit_alias = 1;
        id<MTL4ComputeCommandEncoder> e = blit();   // lands deferred updates and orders all preceding GPU writes, including aliases
        g_blit_alias = 1;
        enc_b_copy_buffer(e, src, mo, ab, off, size);
    }
    g_vbuf_copies++; g_vbuf_copy_bytes += size;
    if (!c) { c = malloc(sizeof *c); if (!c) MDIE("cannot allocate vertex copy cache entry"); nvn_hm_put(&g_vbuf_unaligned, key, c); }
    *c = (vbuf_copy){ab.gpuAddress + off, g_wr_epoch, g_vbuf_write_epoch, g_sbw_gen, g_npend}; return c->gpu;
}
// The last element a draw reads from stream st: [*last]; 0 = not known on the CPU (indirect, multi-draw, or a per-vertex stream of an indexed draw, whose indices are not scanned here)
static int vstream_last(int st, const p_draw *dw, const p_draw_idx *di, uint64_t *last) {
    if ((unsigned)st >= 16) return 0;   // an absent stream has no known vertex range (vconv_bind binds zero for it)
    if ((dw && (dw->ind || dw->mdi_cnt)) || (di && (di->ind || di->mdi_cnt)) || (!dw && !di)) return 0;
    uint32_t stride = S.stream[st].stride, div = S.stream[st].divisor;
    if (!stride) { *last = 0; return 1; }
    if (div) { int32_t n = dw ? dw->instances : di->instances, b = dw ? dw->base_instance : di->base_instance; if (n < 1) n = 1; if (b < 0) return 0; *last = (uint64_t)b + (uint64_t)(n - 1) / div; return 1; }
    if (!dw || dw->first < 0 || dw->count <= 0) return 0;
    *last = (uint64_t)dw->first + (uint64_t)dw->count - 1; return 1;
}
static unsigned g_vbuf_need_mask;   // the streams g_vbuf_need holds a non-zero size for: only those are cleared at the next draw
// → the streams the inputs read (as vs_streams)
static unsigned vbuf_need(const nvn_refl *rf, const p_draw *dw, const p_draw_idx *di) {   // fills g_vbuf_need for the inputs the vertex shader reads
    for (unsigned m = g_vbuf_need_mask; m; m &= m - 1) g_vbuf_need[__builtin_ctz(m)] = 0;
    g_vbuf_need_mask = 0; unsigned used = 0;
    for (int v = 0; rf && v < rf->nv; v++) {
        int a = rf->v[v].nvn; if (a >= 32 || a >= S.nattr || !S.attr[a].fmt) continue;
        int st = S.attr[a].stream, eb = vattr_bytes(S.attr[a].fmt); uint64_t last;
        if (st < 16) used |= 1u << st;
        if (st >= 16 || !eb || !S.vbuf[st].address || !vstream_last(st, dw, di, &last)) continue;
        uint64_t end = last * S.stream[st].stride + S.attr[a].offset + (uint64_t)eb;
        if (end > S.vbuf[st].size && end > g_vbuf_need[st]) { g_vbuf_need[st] = end; g_vbuf_need_mask |= 1u << st; }
    }
    return used;
}
static const nvn_refl *g_vss_rf; static uint64_t g_vss_vgen; static unsigned g_vss_m;
static __attribute__((noinline)) unsigned vs_streams_slow(const nvn_refl *rf) {
    unsigned m = 0;
    for (int v = 0; rf && v < rf->nv; v++) { int a = rf->v[v].nvn; if (a < 32 && a < S.nattr && S.attr[a].fmt && S.attr[a].stream < 16) m |= 1u << S.attr[a].stream; }
    if (pc_tp() == g_pc_rep_tp) { g_vss_rf = rf; g_vss_vgen = g_vattr_gen; g_vss_m = m; }
    return m;
}
// Resolved guest streams are separate from the table cache: vconv_bind may overwrite a stream's table slot.
// Take the pool generation before resolving, so a concurrent pool change forces a fresh lookup next time.
static inline unsigned vs_streams(const nvn_refl *rf) {   // the streams the vertex shader's inputs read (bit per stream), memoized by (rf, g_vattr_gen) on the replay thread
    if (__builtin_expect(pc_tp() == g_pc_rep_tp && rf == g_vss_rf && g_vattr_gen == g_vss_vgen, 1)) return g_vss_m;
    return vs_streams_slow(rf);
}
static inline unsigned vstream_cd_mask(void) {   // streams where vstream_last can succeed for an indexed draw (stride == 0 or divisor != 0)
    static uint64_t last_sgen; static unsigned last_m;
    if (__builtin_expect(g_vstream_gen == last_sgen, 1)) return last_m;
    unsigned m = 0;
    for (int st = 0; st < 16; st++) if (!S.stream[st].stride || S.stream[st].divisor) m |= 1u << st;
    last_sgen = g_vstream_gen; last_m = m;
    return m;
}
// Two bias bits per vertex stream (0..3 bytes moved from the base into its attributes).
static inline unsigned vbuf_bias_of(uint32_t bias, unsigned stream) {
    return stream < 16 ? (bias >> (2u * stream)) & 3u : 0u;
}
// Move the low address bits (1..3 bytes) from the base into the attributes of a
// stream of byte components (or naturally aligned 16-bit components at +2).
// Resolve the aligned prefix and the stream together.
static unsigned vbuf_can_bias(const nvn_refl *rf, unsigned stream) {
    if (stream >= 16) return 0;
    uint64_t addr = S.vbuf[stream].address, size = S.vbuf[stream].size;
    unsigned rem = (unsigned)(addr & 3u);
    if (!rem || !size || size > UINT64_MAX - addr) return 0;
    for (int v = 0; v < rf->nv; v++) {
        unsigned a = rf->v[v].nvn;
        if (a >= 32 || a >= S.nattr || S.attr[a].stream != stream || !S.attr[a].fmt) continue;
        va_st attr = S.attr[a];
        if (attr.offset >= (1u << 19) - rem) return 0;
        if (attr.fmt == 0x9A) continue;   // BGRA8_UNORM: 8-bit components, 1-byte aligned
        unsigned component = (attr.fmt - 1u) % 12u;
        if (attr.fmt > 0x30 || component >= 9) return 0;
        if (component >= 4 && (rem != 2 || ((attr.offset | S.stream[stream].stride) & 1))) return 0;
    }
    void *buffer;
    uint64_t offset, gpu;
    return mtl_gpu_addr(addr - rem, size + rem, &buffer, &offset, &gpu) && !(gpu & 3) ? rem : 0;
}
static __attribute__((noinline)) uint32_t vbuf_prepare_slow(const nvn_refl *rf, const p_draw *dw, const p_draw_idx *di, int pull, int allow_bias) {
    static uint64_t sub, gen, sparse;
    int memo = pc_tp() == g_pc_rep_tp;
    if (memo && (g_vbuf_unaligned_mask & 0x10000u)) {
        uint32_t um = 0;
        for (int s = 0; s < 16; s++) if ((S.vbuf[s].address & 3) && S.vbuf[s].size) um |= 1u << s;
        g_vbuf_unaligned_mask = um;
    }
    if (!memo || g_vbuf_unaligned.n) {
        uint64_t pool_gen = pool_gen_cur(), sparse_gen = nvn_sparse_gen();
        if (sub != g_sub_serial || gen != pool_gen || sparse != sparse_gen) nvn_hm_clear(&g_vbuf_unaligned, free);
        sub = g_sub_serial; gen = pool_gen; sparse = sparse_gen;
    }
    unsigned used;
    if (memo && di && !dw && !g_vbuf_need_mask) {
        used = vs_streams(rf);
        if (used & vstream_cd_mask()) used = vbuf_need(rf, dw, di);
    } else {
        used = vbuf_need(rf, dw, di);
    }
    // Pulling moves the low address bits into the attribute offsets. It
    // needs the ordered zero-padded copies, but no native-fetch alignment copies.
    unsigned align = pull ? 0 : (rf ? used : 0xffffu);
    uint32_t bias = 0;
    for (unsigned m = align | g_vbuf_need_mask; m; m &= m - 1) { int s = __builtin_ctz(m); if (!(((S.vbuf[s].address & 3) && S.vbuf[s].size) || g_vbuf_need[s])) continue;   // an empty stream no draw reads past has no bytes to align
        unsigned b = allow_bias && rf && !g_vbuf_need[s] ? vbuf_can_bias(rf, (unsigned)s) : 0;
        if (b) { bias |= b << (2u * (unsigned)s); continue; }
        if (g_vbuf_need[s]) { static int once; if (!once++) MLOG("a draw reads %llu bytes of vertex stream %d, bound with %llu: bound as a copy with zeros past the bound range, as Maxwell's fetch reads them", (unsigned long long)g_vbuf_need[s], s, (unsigned long long)S.vbuf[s].size); }
        vbuf_unaligned(S.vbuf[s].address, S.vbuf[s].size, g_vbuf_need[s], 1);
    }
    return bias;
}
static inline __attribute__((always_inline)) uint32_t vbuf_prepare_draw_ex(const nvn_refl *rf, unsigned used, const p_draw *dw, const p_draw_idx *di, int allow_bias, int is_rep) {
    if (__builtin_expect(is_rep && !g_vbuf_unaligned.n && !g_vbuf_need_mask && !(g_vbuf_unaligned_mask & 0x10000u) && di && !dw, 1)) {
        unsigned look = rf ? used : 0xffffu;
        if (__builtin_expect(!(used & vstream_cd_mask()) && !(g_vbuf_unaligned_mask & look), 1)) return 0;
    }
    return vbuf_prepare_slow(rf, dw, di, 0, allow_bias);
}
static inline __attribute__((always_inline)) uint32_t vbuf_prepare_draw(const nvn_refl *rf, const p_draw *dw, const p_draw_idx *di, int allow_bias) {
    unsigned used = rf ? vs_streams(rf) : 0;
    return vbuf_prepare_draw_ex(rf, used, dw, di, allow_bias, pc_tp() == g_pc_rep_tp);
}
static inline void vbuf_prepare(const nvn_refl *rf, const p_draw *dw, const p_draw_idx *di) { vbuf_prepare_draw(rf, dw, di, 0); }
static void ix_minmax(const void *p, int isz, int32_t count, uint32_t *mn, uint32_t *mx);
static int index_report_pending(uint64_t lo, uint64_t n) {
    return hw_sub_hits(lo, lo + n) || hw_live(lo, lo + n);
}
static int index_reports_pending(uint64_t lo, uint64_t n) {
    // A GPU drain does not publish the reports synthesized by the host at
    // submission completion. Check their virtual and physical ranges too.
    if (g_sbw_over || g_hw_overflow_fence > g_done) return 1;
    if (!g_nhw_sub && g_done >= g_fence) return 0;
    if (index_report_pending(lo, n)) return 1;
    if (g_hw_virtual_fence > g_done) return nvn_sparse_read_alias(lo, lo + n);
    return nvn_sparse_backing_address_hits(lo, n, index_report_pending);
}
// A direct indexed draw's indices when the CPU and GPU see the same bytes.
// Restart checks may also reuse a completed drain's proof for sparse aliases.
static const uint8_t *index_cpu_view_(const p_draw_idx *di, int after_drain) {
    if (!di || di->ind || di->mdi_cnt || di->count <= 0 || !di->ibuf || (unsigned)di->itype > 2) return NULL;
    int isz = 1 << di->itype;
    uint64_t addr = di->ibuf, bytes = (uint64_t)di->count * isz, end = addr + bytes;
    if (end < addr || (addr & (isz - 1))) return NULL;
    if (nvn_sparse_read_alias(addr, end)) {
        if (!after_drain || g_pend_over || !drw_valid() || drw_hits_backing(addr, bytes) || index_reports_pending(addr, bytes)) return NULL;
    } else if (pend_hits(addr, bytes) || g_sbw_over || sbw_hits(addr, end) || hw_sub_hits(addr, end) || gw_live(addr, end)) return NULL;
    // As in ubo_read, the pool wraps the guest bytes in place. Asking for buf.contents even once at creation
    // makes ARC retain the buffer until the creating thread drains its autorelease pool, possibly past the last fence.
    if (__builtin_expect(!pc_get(addr, bytes), 0)) {
        void *mb; uint64_t mo;
        if (!mtl_addr(addr, bytes, &mb, &mo)) return NULL;
    }
    return nvn_host_readable(addr, bytes) ? (const uint8_t *)(uintptr_t)addr : NULL;
}
static const uint8_t *index_cpu_view(const p_draw_idx *di) { return index_cpu_view_(di, 0); }
// A failed full-stream lookup can recover a prefix for a direct indexed draw when the CPU can see the same indices the GPU will read.
// Returns 1 with the highest effective vertex index in *last, 0 when indices cannot be read on the CPU (or all indices are restart markers),
// and -1 when CPU-visible indices demonstrably produce an out-of-range vertex index.
static int vbuf_index_last(const p_draw_idx *di, uint64_t *last) {
    const uint8_t *src = index_cpu_view(di);
    if (!src) return 0;
    int isz = 1 << di->itype;
    uint32_t mn = UINT32_MAX, mx = 0;
    if (S.restart.on && (uint64_t)S.restart.index < (1ull << (8u * (unsigned)isz))) {
        uint32_t rst = S.restart.index;
        if (isz == 1) for (int32_t i = 0; i < di->count; i++) { uint32_t x = src[i]; if (x == rst) continue; if (x < mn) mn = x; if (x > mx) mx = x; }
        else if (isz == 2) for (int32_t i = 0; i < di->count; i++) { uint32_t x = ((const uint16_t *)(const void *)src)[i]; if (x == rst) continue; if (x < mn) mn = x; if (x > mx) mx = x; }
        else for (int32_t i = 0; i < di->count; i++) { uint32_t x = ((const uint32_t *)(const void *)src)[i]; if (x == rst) continue; if (x < mn) mn = x; if (x > mx) mx = x; }
        if (mn > mx) return 0;
    } else {
        ix_minmax(src, isz, di->count, &mn, &mx);
    }
    int64_t hi = (int64_t)mx + di->base_vertex;
    if ((int64_t)mn + di->base_vertex < 0 || hi > UINT32_MAX) return -1;
    *last = (uint64_t)hi;
    return 1;
}
// A draw can bind from an offset in a buffer with the full buffer size, as Snowdrop does for its UI. The declared tail can extend
// beyond its pool while every vertex this draw fetches is mapped. Only narrow a failed lookup when the draw and all its formats give a known end.
static uint64_t vbuf_draw_bytes(int st, const nvn_refl *rf, const p_draw *dw, const p_draw_idx *di) {
    uint64_t last, attr_end = 0;
    for (int v = 0; rf && v < rf->nv; v++) {
        int a = rf->v[v].nvn;
        if (a >= 32 || a >= S.nattr || !S.attr[a].fmt || S.attr[a].stream != st) continue;
        int width = vattr_bytes(S.attr[a].fmt);
        if (!width) return 0;
        uint64_t end = S.attr[a].offset + (uint64_t)width;
        if (end > attr_end) attr_end = end;
    }
    if (!attr_end) return 0;
    if (!vstream_last(st, dw, di, &last)) {
        if (S.stream[st].divisor) return 0;
        int ir = vbuf_index_last(di, &last);
        if (ir <= 0) return ir < 0 ? UINT64_MAX : 0;
    }
    uint64_t stride = S.stream[st].stride;
    if (stride && last > (UINT64_MAX - attr_end) / stride) return UINT64_MAX;
    return last * stride + attr_end;
}
// A vertex stream can bind from an offset inside a memory pool with a declared size extending past the pool end (MGS4's double-buffered
// dynamic VFX ring buffer) or past the mapped pages of a sparse virtual pool (RE Engine on Monster Hunter Stories 3). When the draw cannot
// bound the fetched range on the CPU (e.g. an indirect draw or GPU-written index buffer), fall back to the contiguous mapped prefix [addr, phi).
static int vbuf_pool_prefix(uint64_t addr, uint64_t size, void **mb, uint64_t *mo, uint64_t *gpu, uint64_t *mapped_out) {
    uint64_t plo = 0, phi = 0;
    if (!mtl_pool_span(addr, &plo, &phi) || phi <= addr) return 0;
    uint64_t mapped = phi - addr;
    if (mapped >= size || !mtl_gpu_addr(addr, mapped, mb, mo, gpu)) return 0;
    if (mapped_out) *mapped_out = mapped;
    return 1;
}
static id<MTLBuffer> vertex_constants(void) {
    static id<MTLBuffer> b;
    if (!b) {
        b = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared]; res_add(b);
        ((uint32_t *)b.contents)[7] = 0x3f800000;
    }
    return b;
}
// Returns the first stream the vertex shader reads (rf) whose non-zero address is in no memory pool, or -1. Such a slot would keep the buffer an earlier draw bound
// there, so the caller skips the draw, as for an index buffer in no pool; a stream with address 0 reads the zero buffer through the vertex descriptor (ZERO_ATTR)
static unsigned g_vbuf_prefix_mask;
static uint64_t g_vbuf_prefix_bytes[16];   // the same limit applies to any CPU/GPU format conversion for this draw
static uint64_t g_vbuf_clean_pgen;
// Replay-thread pool-range memo for vertex streams (bind_vbufs, pull_layout_fill), index buffers (ib_gpu_addr), uniform misses (cb_gpu_addr_miss), and storage buffers (encode_args).
// 256-set x 2-way (512-entry) O(1) TLB indexed by 4 MiB chunk (matching VRUN_SEG_SHIFT = 22): eliminates linear scans and cuts multi-segment misses on high-draw scenes.
static struct { uint64_t addr, size, gpu, gen; pc_ent pc; } g_vbm[16];
enum { PC_TLB_BITS = 8, PC_TLB_SETS = 1 << PC_TLB_BITS };
typedef struct { uint64_t gen; pc_ent pc; } pc_tlb_way;
static pc_tlb_way g_pc_tlb[PC_TLB_SETS][2];
static uint8_t g_pc_tlb_rr[PC_TLB_SETS];
static inline unsigned pc_tlb_set(uint64_t addr) { return (unsigned)(((addr >> 22) * 0x9E3779B97F4A7C15ull) >> (64 - PC_TLB_BITS)); }
static inline __attribute__((always_inline)) const pc_ent *vbp_lookup_ref(uint64_t gen, uint64_t addr, uint64_t size, uint64_t *gpu) {
    if (__builtin_expect(size != MTL_LEN_UNKNOWN && size > UINT64_MAX - addr, 0)) return NULL;
    const pc_tlb_way *s = g_pc_tlb[pc_tlb_set(addr)];
    if (s[0].gen == gen && addr >= s[0].pc.lo && addr < s[0].pc.hi && pc_holds(&s[0].pc, addr, size)) {
        *gpu = s[0].pc.gpu + (addr - s[0].pc.base); return &s[0].pc;
    }
    if (s[1].gen == gen && addr >= s[1].pc.lo && addr < s[1].pc.hi && pc_holds(&s[1].pc, addr, size)) {
        *gpu = s[1].pc.gpu + (addr - s[1].pc.base); return &s[1].pc;
    }
    return NULL;
}
static inline __attribute__((always_inline)) int vbp_lookup(uint64_t gen, uint64_t addr, uint64_t size, pc_ent *out, uint64_t *gpu) {
    const pc_ent *pc = vbp_lookup_ref(gen, addr, size, gpu);
    if (!pc) return 0;
    *out = *pc;
    return 1;
}
static inline void vbp_insert_addr(uint64_t gen, uint64_t addr, const pc_ent *c) {
    unsigned idx = pc_tlb_set(addr);
    pc_tlb_way *s = g_pc_tlb[idx];
    if (s[0].gen == gen && s[0].pc.lo == c->lo && s[0].pc.hi == c->hi) { s[0].pc = *c; return; }
    if (s[1].gen == gen && s[1].pc.lo == c->lo && s[1].pc.hi == c->hi) { s[1].pc = *c; return; }
    int w = s[0].gen != gen ? 0 : s[1].gen != gen ? 1 : (g_pc_tlb_rr[idx] ^= 1);
    s[w].gen = gen; s[w].pc = *c;
}
static __attribute__((noinline)) int ib_gpu_addr_miss(uint64_t addr, uint64_t len, uint64_t gen, int memo, uint64_t *gpu, uint64_t *rem, const char *why) {
    void *mb; uint64_t mo, blen = 0;
    if (!mtl_gpu_addr_len_why(addr, len, &mb, &mo, gpu, &blen, why)) return 0;
    if (memo) {
        const pc_ent *c = pc_get(addr, len);
        if (c && c->buf == (__bridge id<MTLBuffer>)mb) vbp_insert_addr(gen, addr, c);
    }
    if (rem) *rem = blen - mo;
    return 1;
}
static inline __attribute__((always_inline)) int ib_gpu_addr_why(uint64_t addr, uint64_t len, uint64_t *gpu, uint64_t *rem, const char *why) {
    if (__builtin_expect(pc_tp() == g_pc_rep_tp, 1)) {
        uint64_t gen = pool_gen_cur();
        const pc_ent *pc = vbp_lookup_ref(gen, addr, len, gpu);
        if (__builtin_expect(pc != NULL, 1)) {
            if (rem) *rem = pc->blen - (addr - pc->base);
            return 1;
        }
        return ib_gpu_addr_miss(addr, len, gen, 1, gpu, rem, why);
    }
    return ib_gpu_addr_miss(addr, len, 0, 0, gpu, rem, why);
}
static inline __attribute__((always_inline)) int ib_gpu_addr(uint64_t addr, uint64_t len, uint64_t *gpu, uint64_t *rem) {
    return ib_gpu_addr_why(addr, len, gpu, rem, NULL);
}
static int bind_vbufs_ex(__unsafe_unretained id<MTL4RenderCommandEncoder> en, const nvn_refl *rf, unsigned used, uint64_t gen, int rng, const p_draw *dw, const p_draw_idx *di, uint32_t bias) {
    static uint64_t zero_gpu;
    int bad = -1;
    // Only the streams the vertex shader's inputs read are bound: the pipeline's vertex descriptor names no other (pso_desc takes the same inputs), and a game leaves the streams
    // of earlier meshes bound, each looked up and compared draw after draw (docs/reference/frame-rate.md, "Vertex streams the shader does not read looked up every draw").
    // With no vertex shader (a draw without one, or a unit test) every bound stream is, as before. Unread streams still count in ubd_conflict and vbuf_prepare, and their table
    // slots keep what they held, which no pipeline of this draw reads
    unsigned want = rf ? used : 0xffffu;
    if (__builtin_expect(gen != g_vbuf_clean_pgen, 0)) { g_vbuf_dirty = 0xffffu; g_vbuf_clean_pgen = gen; }
    int fast_dirty = rng && !g_vbuf_need_mask && !(g_vbuf_unaligned_mask & (0x10000u | want)) && !g_vbuf_prefix_mask;
    unsigned wm = fast_dirty ? (want & g_vbuf_dirty) : want;
    if (g_vbuf_prefix_mask) g_vbuf_prefix_mask = 0;
    int batch_rec = rec_on() != 0;
    uint64_t bgpu[16], bss[16];
    uint32_t bn = 0;
    for (; wm; wm &= wm - 1) {
        int s = __builtin_ctz(wm);
        uint64_t addr = S.vbuf[s].address, gpu;
        if (!addr) { if (rng) g_vbuf_dirty &= ~(1u << s); continue; }
        uint64_t size = S.vbuf[s].size ? S.vbuf[s].size : 1;
        if (__builtin_expect(bias != 0 || !fast_dirty, 0)) {
            unsigned b = vbuf_bias_of(bias, (unsigned)s);
            if (b) { addr -= b; size += b; }
            else if (((addr & 3) && S.vbuf[s].size) || g_vbuf_need[s]) {
                uint64_t c = vbuf_unaligned(addr, S.vbuf[s].size, g_vbuf_need[s], 0);
                if (c) {
                    g_vbm[s].addr = 0;
                    g_vbuf_dirty |= 1u << s;   // An in-range draw must replace the padded copy even if the guest binding is unchanged.
                    enc_r_vbuf_vb_s(en, VB_SLOT(s), c, S.stream[s].stride);
                    continue;
                }
            }
        }
        __typeof__(g_vbm[0]) *m = &g_vbm[s];
        if (m->addr == addr && m->size == size && m->gen == gen) { gpu = m->gpu; g_vbuf_reuse++; }
        else if (rng && m->gen == gen && addr >= m->pc.lo && addr < m->pc.hi && size <= UINT64_MAX - addr && pc_holds(&m->pc, addr, size)) {
            gpu = m->pc.gpu + (addr - m->pc.base); m->addr = addr; m->size = size; m->gpu = gpu; g_vbuf_reuse++;
        } else if (rng && vbp_lookup(gen, addr, size, &m->pc, &gpu)) {
            m->addr = addr; m->size = size; m->gpu = gpu; m->gen = gen; g_vbuf_reuse++;
        } else {
            void *mb; uint64_t mo; g_vbuf_resolve++;
            if (!mtl_gpu_addr(addr, size, &mb, &mo, &gpu)) {
                m->addr = 0; m->pc.hi = 0;
                uint64_t bytes = !(addr & 3) && (used >> s & 1) ? vbuf_draw_bytes(s, rf, dw, di) : 0;
                uint64_t mapped = 0;
                if (bytes && bytes < size && mtl_gpu_addr(addr, bytes, &mb, &mo, &gpu)) {
                    g_vbuf_prefix_mask |= 1u << s;
                    g_vbuf_prefix_bytes[s] = bytes;
                    PD("v %llu stream %d at %#llx: mapped %llu of %llu declared bytes for this draw", g_stat_pass, s,
                       (unsigned long long)addr, (unsigned long long)bytes, (unsigned long long)size);
                    enc_r_vbuf_vb_s(en, VB_SLOT(s), gpu, S.stream[s].stride);   // this lookup only proved the current draw's range
                    continue;
                }
                if (!bytes && !(addr & 3) && (used >> s & 1) && vbuf_pool_prefix(addr, size, &mb, &mo, &gpu, &mapped)) {
                    g_vbuf_prefix_mask |= 1u << s;
                    g_vbuf_prefix_bytes[s] = mapped;
                    PD("v %llu stream %d at %#llx: mapped pool prefix %llu of %llu declared bytes", g_stat_pass, s,
                       (unsigned long long)addr, (unsigned long long)mapped, (unsigned long long)size);
                    enc_r_vbuf_vb_s(en, VB_SLOT(s), gpu, S.stream[s].stride);
                    continue;
                }
                if (bad < 0 && used >> s & 1) bad = s;   // a stale stream no input reads is no matter
                continue;
            }
            m->addr = addr; m->size = size; m->gpu = gpu; m->gen = gen;
            if (rng) { const pc_ent *c = pc_get(addr, size); if (c && c->buf == (__bridge id<MTLBuffer>)mb) { m->pc = *c; vbp_insert_addr(gen, addr, c); } else m->pc.hi = 0; }
        }
        NSUInteger slot = VB_SLOT(s);
        uint32_t stride = S.stream[s].stride;
        if (batch_rec) {
            uint32_t bit = 1u << slot;
            za_check(gpu, "vertex table slot", (long)slot);
            if ((g_vt_valid & bit) && (g_vt_stride_valid & bit) && g_vt_addr[slot] == gpu && g_vt_stride[slot] == stride) {
                g_vbuf_skip++;
            } else {
                g_vt_addr[slot] = gpu; g_vt_stride[slot] = stride; g_vt_valid |= bit; g_vt_stride_valid |= bit; g_vbuf_set++;
                bgpu[bn] = gpu; bss[bn] = (uint64_t)stride | ((uint64_t)slot << 32); bn++;
            }
        } else {
            enc_r_vbuf_vb_s(en, slot, gpu, stride);
        }
        if (rng) g_vbuf_dirty &= ~(1u << s);
    }
    if (bn) {
        if (bn == 1) rec_table_addr_stride(g_vt, bgpu[0], (uint32_t)bss[0], (NSUInteger)(bss[0] >> 32));
        else rec_table_addr_stride_n(g_vt, bgpu, bss, bn);
    }
    if (__builtin_expect(!zero_gpu, 0)) zero_gpu = vertex_constants().gpuAddress;
    if (__builtin_expect(!(g_vt_valid & (1u << 30)) || g_vt_addr[30] != zero_gpu, 0))
        enc_r_vbuf_vb(en, 30, zero_gpu);
    else g_vbuf_skip++;
    return bad;
}
static int bind_vbufs_(__unsafe_unretained id<MTL4RenderCommandEncoder> en, const nvn_refl *rf, const p_draw *dw, const p_draw_idx *di, uint32_t bias) {
    unsigned used = rf ? vs_streams(rf) : 0;
    return bind_vbufs_ex(en, rf, used, pool_gen_cur(), pc_tp() == g_pc_rep_tp, dw, di, bias);
}
static int bind_vbufs(__unsafe_unretained id<MTL4RenderCommandEncoder> en, const nvn_refl *rf, const p_draw *dw, const p_draw_idx *di) { return bind_vbufs_(en, rf, dw, di, 0); }
// The per-draw layout block of a pulling pipeline (dm/gfx/tools/dmsh_pull.metal dm_vlayout, at buffer 16): per stream the base address, stride and divisor, per NVN attribute (all 32)
// its state word. A base address is kept 4-byte aligned, its low bits moved into its attributes' offsets (dm_fetch reads whole words where the element is aligned); elements keep their
// components' alignment as for Metal's own fetch (16-bit components at even addresses, packed 32-bit words at multiples of 4). An attribute whose stream has no buffer reads zeros,
// as through the zero buffer (t_pull.m)
enum { PULL_SLOT = 16 };   // = dmsh_pull.py SLOT
typedef struct { uint64_t base; uint32_t stride, divisor; } pull_stream;
typedef struct { pull_stream s[16]; uint32_t attr[32]; } pull_layout;
_Static_assert(sizeof(pull_layout) == 384, "dmsh_pull.metal dm_vlayout");
static void pull_layout_fill(pull_layout *Lp, const nvn_refl *rf, const p_draw *dw, const p_draw_idx *di) {
    memset(Lp->s, 0, sizeof Lp->s); uint32_t lo[16] = {0};
    uint64_t gen = pool_gen_cur();
    int rng = pc_tp() == g_pc_rep_tp;
    unsigned want = rf ? vs_streams(rf) : 0xffffu;   // as bind_vbufs: the streams the shader's inputs read (every one with no shader given); an attribute of another stream is never fetched
    uint32_t nz_mask = 0, any_lo = 0, bad_mask = 0;
    for (unsigned wm = want; wm; wm &= wm - 1) {
        int st = __builtin_ctz(wm);
        uint64_t addr = S.vbuf[st].address, gpu; void *mb; uint64_t mo;
        if (!addr) continue;
        if (!g_vbuf_need[st] || !(gpu = vbuf_unaligned(addr, S.vbuf[st].size, g_vbuf_need[st], 0))) {   // a stream the draw reads past: its copy padded with zeros (vbuf_need)
            uint64_t size = S.vbuf[st].size ? S.vbuf[st].size : 1;
            __typeof__(g_vbm[0]) *m = &g_vbm[st];
            if (rng && m->addr == addr && m->size == size && m->gen == gen) gpu = m->gpu;
            else if (rng && m->gen == gen && addr >= m->pc.lo && addr < m->pc.hi && size <= UINT64_MAX - addr && pc_holds(&m->pc, addr, size)) {
                gpu = m->pc.gpu + (addr - m->pc.base); m->addr = addr; m->size = size; m->gpu = gpu;
            } else if (rng && vbp_lookup(gen, addr, size, &m->pc, &gpu)) {
                m->addr = addr; m->size = size; m->gpu = gpu; m->gen = gen;
            } else if (mtl_gpu_addr(addr, size, &mb, &mo, &gpu)) {
                if (rng) { m->addr = addr; m->size = size; m->gpu = gpu; m->gen = gen;
                    const pc_ent *c = pc_get(addr, size); if (c && c->buf == (__bridge id<MTLBuffer>)mb) { m->pc = *c; vbp_insert_addr(gen, addr, c); } else m->pc.hi = 0; }
            } else {
                uint64_t bytes = !(addr & 3) ? vbuf_draw_bytes(st, rf, dw, di) : 0;
                if (!((bytes && bytes < size && bytes <= UINT64_MAX - 3 && mtl_gpu_addr(addr, (bytes + 3) & ~3ull, &mb, &mo, &gpu))
                      || (!bytes && !(addr & 3) && vbuf_pool_prefix(addr, size, &mb, &mo, &gpu, NULL)))) {
                    bad_mask |= 1u << st; continue;   // the pulling shader loads whole words
                }
            }
        }
        uint32_t l = (uint32_t)(gpu & 3);
        Lp->s[st].base = gpu & ~3ull; lo[st] = l; any_lo |= l; nz_mask |= 1u << st;
        Lp->s[st].stride = S.stream[st].stride; Lp->s[st].divisor = S.stream[st].divisor;
    }
    int can_cache = !any_lo && !bad_mask && pc_tp() == g_pc_rep_tp;
    static struct { uint64_t vgen; uint32_t nz, want; uint32_t attr[32]; } g_pull_ac[4];   // the attributes for a vertex attribute state, the streams with a buffer and those the shader reads
    static unsigned g_pull_ac_next;
    if (__builtin_expect(can_cache, 1)) {
        uint64_t vg = g_vattr_gen;
        for (int i = 0; i < 4; i++) {
            if (g_pull_ac[i].vgen == vg && g_pull_ac[i].nz == nz_mask && g_pull_ac[i].want == want) {
                memcpy(Lp->attr, g_pull_ac[i].attr, sizeof Lp->attr);
                return;
            }
        }
    }
    memset(Lp->attr, 0, sizeof Lp->attr);
    for (int a = 0; a < 32 && a < S.nattr; a++) {
        va_st v = S.attr[a];
        if (!v.fmt) continue;
        if (v.stream < 16) {
            if (!(want >> v.stream & 1)) continue;
            if (!(nz_mask >> v.stream & 1) && S.vbuf[v.stream].address) RED_ONCE(159, "vertex stream %d's buffer %#llx is in no memory pool; its attributes read zeros", v.stream, (unsigned long long)S.vbuf[v.stream].address);
            v.offset += lo[v.stream];
        }
        memcpy(&Lp->attr[a], &v, 4);
    }
    if (can_cache) {
        unsigned slot = g_pull_ac_next++ & 3u;
        g_pull_ac[slot].vgen = g_vattr_gen; g_pull_ac[slot].nz = nz_mask; g_pull_ac[slot].want = want;
        memcpy(g_pull_ac[slot].attr, Lp->attr, sizeof Lp->attr);
    }
}
static void pull_bind(__unsafe_unretained id<MTL4RenderCommandEncoder> en, const nvn_refl *rf, const p_draw *dw, const p_draw_idx *di) {
    __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(sizeof(pull_layout), &ab); (void)ab;
    pull_layout_fill((pull_layout *)(void *)at.cpu, rf, dw, di);
    enc_r_vbuf(en, PULL_SLOT, at.gpu);
}
// Size of an attachment-less pass (rp_begin_ex_): the far corner of viewport 0, else of the scissor, clamped to Metal's 1..16384
static void bare_dims(NSUInteger *w, NSUInteger *h) {
    double x1 = S.has_vp ? MAX(S.vp[0][0], S.vp[0][0] + S.vp[0][2]) : R.has_sc ? (double)R.sc.x + R.sc.w : 1;
    double y1 = S.has_vp ? MAX(S.vp[0][1], S.vp[0][1] + S.vp[0][3]) : R.has_sc ? (double)R.sc.y + R.sc.h : 1;
    *w = (NSUInteger)MIN(MAX(ceil(x1), 1.0), 16384.0); *h = (NSUInteger)MIN(MAX(ceil(y1), 1.0), 16384.0);
}
// The open draw pass has a draw whose shaders write an image or a storage buffer. NVN orders later draws after those writes when the game asks with nvnCommandBufferBarrier
// (ORDER_PRIMITIVES / ORDER_FRAGMENTS / ORDER_FRAGMENTS_TILED); Metal gives no order between draws of one render pass for shader writes, so such a barrier ends the pass and the next draw opens one
// behind the full consumer barrier. FINAL FANTASY TACTICS - The Ivalice Chronicles composites its UI into the window texture in software, a read-modify-write of the image by draw after
// draw in one attachment-less pass with barrier bits 0x12 between them: without the split a later element read the window before the earlier one had landed and wrote the old pixels
// back (the dialog boxes had holes the size of their text)
// The same barrier also orders the other way: the earlier draws' work finishes before a later draw writes, so a write cannot reach memory they still read. Xenoblade Chronicles 2 skins
// each character with a vertex-only draw that writes its blended bone matrices from slot 0 of one shared buffer, which the character's draws then read, and puts ORDER_PRIMITIVES before
// the next character's: in one pass, the earlier character's later vertices read the next one's matrices (meshes stretched across the scene to another character, for a frame).
// → the stages that write an image or a storage buffer: bit 0 vertex, bit 1 fragment, bit 2 another
static int prog_swrites(NvProg *pr) {
    if (pr && pr->c_sw) return pr->c_sw - 1;
    int w = 0;
    for (int st = 0; pr && st < 6; st++) { __unsafe_unretained NvShader *sh = pr->sh[st]; if (!sh) continue;
        for (int i = 0; i < sh->rf.nb; i++) {
            const nvn_rbind *b = &sh->rf.b[i];
            if (!b->rw) continue;
            if (b->kind == NVN_RB_SBUFP && b->reg < 32 && (sh->sb_ro >> b->reg & 1)) continue;
            if (b->kind == NVN_RB_IMG || b->kind == NVN_RB_IMGU || b->kind == NVN_RB_IMGQ || b->kind == NVN_RB_IMGP || b->kind == NVN_RB_SBUFP || b->kind == NVN_RB_SBUFU || b->kind == NVN_RB_SBUFQ || b->kind == NVN_RB_GMEM) { w |= st == 0 ? 1 : st == 1 ? 2 : 4; break; }
        }
    }
    if (pr) pr->c_sw = (int8_t)(w + 1);
    return w;
}
static void order_note(NvProg *pr) {   // after each draw of the pass: does it read memory in a stage after the vertex stage (anything bound there but samplers and driver data)
    for (int st = 1; pr && st < 6 && !g_rp.late_res; st++) { __unsafe_unretained NvShader *sh = pr->sh[st]; if (!sh) continue;
        for (int i = 0; i < sh->rf.nb; i++) { int k = sh->rf.b[i].kind;
            if (k != NVN_RB_SAMP && k != NVN_RB_SAMPT && k != NVN_RB_SAMPU && k != NVN_RB_SAMPI && k != NVN_RB_SAMPD && k != NVN_RB_SAMPA && k != NVN_RB_SAMPP && k != NVN_RB_SAMPH && k != NVN_RB_SUPPORT && k != NVN_RB_C1 && k != NVN_RB_DRV0 && k != NVN_RB_DRV2 && k != NVN_RB_PUSH && k != NVN_RB_CBSIZE && k != NVN_RB_TBIAS && k != NVN_RB_SBLEN) { g_rp.late_res = 1; break; } } }
}
// A draw that writes:
// 1. After an ordering barrier in a pass whose earlier draws did not write (g_pass_order): when those draws read memory only in their vertex stage, or the barrier orders only primitives
//    (whose fragments NVN leaves unordered too), a barrier inside the pass from the vertex stage to the stages that write keeps the pass and its attachments (the skinning draws come in the
//    middle of Xenoblade Chronicles 2's geometry pass, and ending it there split it about a hundred times a frame). Otherwise, or for a write in another stage, or in a slice-merged,
//    task/mesh or deferred pass, the pass ends first: Metal has no barrier from the fragment stage back to the vertex stage inside a pass, and MTLStageVertex does not order task/mesh stages.
// 2. With no game barrier, after earlier draws of the pass since its last vertex-stage barrier (g_pass_vdraws): on NVIDIA's GPUs a draw's vertex work runs after the earlier draws' vertex
//    fetch, and games count on it; inside a Metal render pass the vertex work of several draws overlaps, so a later vertex-stage write can reach memory an earlier draw still reads
//    (Xenoblade Chronicles X writes each batch of foliage instances into the same 16 slots of one buffer, ORDER_PRIMITIVES after it, draws the batch, and starts the next writer with no
//    barrier before it). A barrier inside the pass from the vertex stage to the vertex stage before any vertex-stage write keeps that order (or ends the pass when task/mesh or slice-merge
//    is involved).
static int vbar_pass_on(void) { static int m = -1; if (m < 0) { m = sw_mode("DM_NVN_VBAR_PASS", 1); if (!m) MLOG("DM_NVN_VBAR_PASS=0: a game barrier after vertex-stage shader writes ends the draw pass"); } return sw_on(m); }
static void order_draw(NvProg *pr, int merged) {   // merged: a slice-merged, task/mesh or deferred pass
    int w = g_enc ? prog_swrites(pr) : 0;
    if (!w) return;
    if (g_rp.order) {
        if (!(w & 4) && !((g_rp.order & 2) && g_rp.late_res) && !merged && !(g_rp.vdraws & 2)) {
            [g_enc barrierAfterEncoderStages:MTLStageVertex beforeEncoderStages:(w & 1 ? MTLStageVertex : 0) | (w & 2 ? MTLStageFragment : 0) visibilityOptions:resource_vis()];
            g_rp.order = 0; g_rp.vbar = 1; if (w & 1) g_rp.vdraws = 0; g_order_vbar++;
            static int once; if (!once++) MLOG("a shader write after a game barrier in a draw pass: a barrier from the vertex stage in the pass (first case pass %llu)", g_stat_pass);
            PD("M %llu a shader write after an ordering barrier; barrier from the vertex stage in the pass", g_stat_pass);
            return;
        }
        static int once; if (!once++) MLOG("a draw with shader writes after a game barrier in a draw pass: the pass ends before it (first case pass %llu)", g_stat_pass);
        PD("M %llu a draw with shader writes after an ordering barrier; split here", g_stat_pass); rp_end();
        return;
    }
    if (!(g_rp.vdraws && (w & 1))) return;
    if (!(w & 4) && !merged && !(g_rp.vdraws & 2)) {
        [g_enc barrierAfterEncoderStages:MTLStageVertex beforeEncoderStages:MTLStageVertex visibilityOptions:resource_vis()];
        g_rp.vdraws = 0; g_rp.vbar = 1; g_order_vbar++;
        static int once; if (!once++) MLOG("a vertex-stage shader write after other draws in a draw pass: a barrier from their vertex stage before it (first case pass %llu)", g_stat_pass);
        PD("M %llu a vertex-stage write after draws of the pass: barrier from the vertex stage before it", g_stat_pass);
        return;
    }
    static int once; if (!once++) MLOG("a vertex-stage shader write after other draws in a draw pass: the pass ends before it (first case pass %llu)", g_stat_pass);
    PD("M %llu a vertex-stage write after draws of the pass; split here", g_stat_pass); rp_end();
}
static void swrite_note(NvProg *pr) {
    if (!pr) return;
    int w = prog_swrites(pr); g_pass_swst |= w;
    if (w) { g_pass_swrite = 1; g_vbuf_write_epoch++; }
}
// Active colour slots a draw writes into r (respecting shader output mask, output map, channel write masks, and dual-source blending on slot 0).
static uint8_t rt_draw_write_slots(const p_set_rt *r, __unsafe_unretained NvShader *fs) {
    if (!fs || S.rast_discard) return 0;
    uint32_t sm = fs->rf.color_known ? fs->rf.color_mask : UINT32_MAX;
    uint32_t om = fs->rf.omap_known ? fs->rf.omap : UINT32_MAX;
    int dual0 = (S.color.blend_en & 1) && (blend_is_src1(S.blend[0].src_rgb) || blend_is_src1(S.blend[0].dst_rgb) || blend_is_src1(S.blend[0].src_a) || blend_is_src1(S.blend[0].dst_a));
    uint8_t m = 0;
    for (int i = 0; i < r->n && i < 8; i++) {
        if (!r->color[i] || (dual0 && i >= 1)) continue;
        if ((sm >> i & 1) && (((S.chmask.mask & om) >> (4 * i)) & 0xf)) m |= (uint8_t)(1u << i);
    }
    return m;
}
static inline int stencil_face_may_write(uint32_t wmask, uint32_t rmask, uint8_t cmp, uint8_t fail, uint8_t zfail, uint8_t zpass, int dt) {
    uint8_t wm = (uint8_t)(wmask & 0xffu), rm = (uint8_t)(rmask & 0xffu);
    if (!wm) return 0;
    uint8_t zf = dt ? zfail : NVN_STENCIL_OP_KEEP;   // depth test disabled always passes, so zfail cannot run
    if (cmp == NVN_STENCIL_FUNC_NEVER) return fail != NVN_STENCIL_OP_KEEP;
    if (cmp == NVN_STENCIL_FUNC_ALWAYS) return zf != NVN_STENCIL_OP_KEEP || zpass != NVN_STENCIL_OP_KEEP;
    if (fail == NVN_STENCIL_OP_KEEP && zf == NVN_STENCIL_OP_KEEP && zpass == NVN_STENCIL_OP_KEEP) return 0;
    // EQUAL with wmask subset of rmask, KEEP on fail, and KEEP/REPLACE on pass/zfail can only write back bits that already equal ref.
    if (cmp == NVN_STENCIL_FUNC_EQUAL && !(wm & ~rm) && fail == NVN_STENCIL_OP_KEEP &&
        (zf == NVN_STENCIL_OP_KEEP || zf == NVN_STENCIL_OP_REPLACE) &&
        (zpass == NVN_STENCIL_OP_KEEP || zpass == NVN_STENCIL_OP_REPLACE))
        return 0;
    return 1;
}
static inline int stencil_draw_may_write(void) {
    if (!S.ds.st) return 0;
    return stencil_face_may_write(S.st_wmask[0], S.st_vmask[0], S.ds.sf_f, S.ds.fail_f, S.ds.zfail_f, S.ds.zpass_f, S.ds.dt) ||
           stencil_face_may_write(S.st_wmask[1], S.st_vmask[1], S.ds.sf_b, S.ds.fail_b, S.ds.zfail_b, S.ds.zpass_b, S.ds.dt);
}
static __attribute__((noinline)) void udc_note_draw_slow(__unsafe_unretained NvProg *pr, uint32_t raster_mask) {
    int image_write = pr && pr->c_iw ? pr->c_iw - 1 : 0;
    if (pr && !pr->c_iw) {
        for (int st = 0; st < 6; st++) { __unsafe_unretained NvShader *sh = pr->sh[st]; if (!sh) continue;
            // A writable image, atomic image pointer or storage pointer may alias an attachment. Do not infer its identity from bound texture slots (bindless shaders need not use them).
            for (int i = 0; i < sh->rf.nb; i++) { const nvn_rbind *b = &sh->rf.b[i];
                if (b->kind == NVN_RB_SBUFP && b->reg < 32 && (sh->sb_ro >> b->reg & 1)) continue;
                if (b->rw && (b->kind == NVN_RB_IMG || b->kind == NVN_RB_IMGU || b->kind == NVN_RB_IMGQ || b->kind == NVN_RB_IMGP || b->kind == NVN_RB_SBUFP || b->kind == NVN_RB_SBUFU || b->kind == NVN_RB_SBUFQ || b->kind == NVN_RB_GMEM)) { image_write = 1; break; } }
            if (image_write) break;
        }
        pr->c_iw = (int8_t)(image_write + 1);
    }
    if (R.has_rt && __builtin_expect(g_sd_dup_mask != 0, 0)) {
        __unsafe_unretained NvShader *fs = pr ? pr->sh[1] : nil;
        uint8_t written = rt_draw_write_slots(&R.rt, fs);
        for (int i = 0; i < R.rt.n && i < 8; i++)   // an omitted duplicate slot really written simultaneously with its attached sibling: those writes are lost (see rt_dup_omit)
            if ((g_sd_dup_mask >> i & 1) && (written >> i & 1))
                RED_ONCE(79, "color slot %d holds the same texture as an earlier slot (ser=%llu) and this draw writes it (mask %#x): these writes are lost", i, (unsigned long long)R.rt.color[i]->serial, (S.chmask.mask >> (4 * i)) & 0xf);
    }
    int has_d = R.rt.depth != NULL;
    int st_w = has_d && stencil_draw_may_write();
    {
        uint32_t want = (raster_mask & 0xffu) | (image_write ? (1u << 10) : 0u) | (has_d && S.ds.dt && S.ds.dw ? (1u << 8) : 0u) | (st_w ? (1u << 9) : 0u);
        if (!(want & g_sd_pend)) return;
    }
    uint32_t pend = 0;
    for (int i = 0; i < g_nsd; i++) {
        sd_att *t = &g_sd[i];
        // The draw already accounted for the pipeline's channel masks and physical output mapping.
        int color_write = t->depth == 0 && t->idx >= 0 && (raster_mask >> t->idx & 1);
        if (image_write) t->img = 1;
        if (color_write) t->rast = 1;
        if (image_write) { t->wrote = 1; t->wwhy = 1; }
        else if (color_write) { t->wrote = 1; t->wwhy = 2; }
        else if (t->depth == 1 && has_d && S.ds.dt && S.ds.dw) { t->wrote = 1; t->wwhy = 4; }
        else if (t->depth == 2 && st_w) { t->wrote = 1; t->wwhy = 5; }
        if (t->depth == 0 && t->idx >= 0 && (!t->wrote || !t->rast)) pend |= 1u << t->idx;
        else if (t->depth == 1 && !t->wrote) pend |= 1u << 8;
        else if (t->depth == 2 && !t->wrote) pend |= 1u << 9;
        if (!t->img || !t->wrote) pend |= 1u << 10;
    }
    g_sd_pend = pend;
}
static inline __attribute__((always_inline)) void udc_note_draw(__unsafe_unretained NvProg *pr, uint32_t raster_mask) {
    if (__builtin_expect(!g_sd_dup_mask && pr && pr->c_iw == 1, 1)) {
        int has_d = R.rt.depth != NULL;
        uint32_t want = (raster_mask & 0xffu) | (has_d && S.ds.dt && S.ds.dw ? (1u << 8) : 0u) | (has_d && stencil_draw_may_write() ? (1u << 9) : 0u);
        if (__builtin_expect(!(want & g_sd_pend), 1)) return;
    }
    udc_note_draw_slow(pr, raster_mask);
}
// NVN's BindProgram(program, stage bits) binds per stage: the stages in the bits take that program's shaders (a null program unbinds them), the other stages stay.
// Metroid Dread's depth prepass calls BindProgram(program, vertex | fragment), then BindProgram(null, fragment): only the vertex shader remains and depth is drawn.
// Every bind used to replace S.prog as a whole, a null program meant "no program bound", and the prepass's ~140 draws per frame were all dropped: depth stayed empty, the G-buffer's depth EQUAL test passed no pixel, and scenes and characters were black.
// When every stage comes from the same program, that program is the effective one (all of Mario's and Engage's binds are like this, so nothing changes for them); otherwise a composite is made: a host-made prog_t carrying only a serial, whose NvProg in the serial table takes each stage from its source program (a null fragment = a vertex-only pipeline)
// NVN2's task and mesh bits (0x40, 0x80) of a program bind: stages 3 and 4, where those shaders are kept (hle_nvn.c st_host)
static inline int gfx_stage_bits(int stages) { return (stages & 0x1f) | (stages & 0x40 ? 8 : 0) | (stages & 0x80 ? 16 : 0); }
// A non-null graphics program bound with the vertex bit but carrying no vertex or mesh shader leaves the vertex stage bound as it was: Little Busters! Converted Edition
// makes one single-stage program per shader and binds each with all graphics bits (BindProgram(vs, 0x1f), then BindProgram(ps, 0x1f)); without this the pixel bind replaced
// the vertex slot, every draw had no vertex shader (pso_get_), and the screen stayed black. Fragment, geometry and tessellation still unbind when absent (Xenoblade Chronicles 2
// binds vertex-only programs with 0x1f after VS+FS; Mario Kart World and Ocarina of Time bind depth-only task/mesh programs with 0xff / 0xc3), NVN2 mesh programs still replace
// the vertex slot, and NULL, compute-only and partially unmapped programs stay as before.
static const prog_t *bind_stages(const prog_t *p, int stages) {
    if (p && (stages & 1)) {
        uint8_t m = prog_stage_mask(p);
        if ((m & 0x1e) && !(m & (1u | PROG_ST_MESH | PROG_ST_UNKNOWN))) stages &= ~1;
    }
    for (int st = 0; st < 5; st++) if (stages >> st & 1) S.bst[st] = p;
    const prog_t *v = S.bst[0] ? S.bst[0] : S.bst[4];   // a mesh program has no vertex stage
    if (!v) return NULL;
    int same = 1; for (int st = 1; st < 5; st++) if (S.bst[st] && S.bst[st] != v && !(v->serial && S.bst[st]->serial == v->serial)) same = 0;
    if (same && S.bst[1] && (S.bst[1] == v || (v->serial && S.bst[1]->serial == v->serial))) return v;
    enum { NCMP = 512, NCMP_HT = 1024, NCMP_MASK = NCMP_HT - 1 };
    static prog_t cp[NCMP]; static uint64_t cs[NCMP][5]; static int ncp, next;
    static uint16_t ht[NCMP_HT];   // 0 = empty, slot + 1 otherwise
    // Key by stage program serial (never by command-memory prog_t* pointer, which varies per recording / frame).
    uint64_t cur_s[5], h = 0x9e3779b97f4a7c15ull;
    for (int st = 0; st < 5; st++) {
        uint64_t s = S.bst[st] ? (S.bst[st]->serial ? S.bst[st]->serial : ((uint64_t)(uintptr_t)S.bst[st] | (1ull << 63))) : 0;
        cur_s[st] = s;
        h ^= s + 0x9e3779b97f4a7c15ull + (h << 6) + (h >> 2);
    }
    uint32_t slot0 = (uint32_t)((h ^ (h >> 32)) & NCMP_MASK);
    for (uint32_t p = slot0; ht[p]; p = (p + 1u) & NCMP_MASK) {
        int i = (int)ht[p] - 1;
        if (cs[i][0] == cur_s[0] && cs[i][1] == cur_s[1] && cs[i][2] == cur_s[2] && cs[i][3] == cur_s[3] && cs[i][4] == cur_s[4]) return &cp[i];
    }
    int i = ncp < NCMP ? ncp++ : next++ % NCMP;
    // Never the slot S.prog names: OP_BIND_PROGRAM tells a change by the pointer (np != S.prog), so a new combination returned in the bound slot would keep the last draw's state as
    // if nothing changed (stale argument blocks, PR #2249). It can when the bound combination is the next to be replaced: more than NCMP combinations, a hit on the oldest, then a miss
    if (&cp[i] == S.prog) i = next++ % NCMP;
    if (cp[i].serial) {
        uint64_t oh = 0x9e3779b97f4a7c15ull;
        for (int st = 0; st < 5; st++) oh ^= cs[i][st] + 0x9e3779b97f4a7c15ull + (oh << 6) + (oh >> 2);
        uint32_t dp = (uint32_t)((oh ^ (oh >> 32)) & NCMP_MASK);
        while (ht[dp] && (int)ht[dp] - 1 != i) dp = (dp + 1u) & NCMP_MASK;
        if (ht[dp]) {
            uint32_t hole = dp;
            for (uint32_t np = (hole + 1u) & NCMP_MASK; ht[np]; np = (np + 1u) & NCMP_MASK) {
                int j = (int)ht[np] - 1;
                uint64_t jh = 0x9e3779b97f4a7c15ull;
                for (int st = 0; st < 5; st++) jh ^= cs[j][st] + 0x9e3779b97f4a7c15ull + (jh << 6) + (jh >> 2);
                uint32_t home = (uint32_t)((jh ^ (jh >> 32)) & NCMP_MASK);
                if (((hole - home) & NCMP_MASK) < ((np - home) & NCMP_MASK)) { ht[hole] = ht[np]; hole = np; }
            }
            ht[hole] = 0;
        }
        prog_serial_del(cp[i].serial);
    }
    NvProg *o = [NvProg new];
    for (int st = 0; st < 5; st++) { cs[i][st] = cur_s[st]; if (S.bst[st]) { __unsafe_unretained NvProg *src = prog_get(S.bst[st]); o->sh[st] = src ? src->sh[st] : nil; } }
    prog_fold_gs(o);   // the geometry stage came from another program (see prog_fold_gs)
    memset(&cp[i], 0, sizeof cp[i]); cp[i].magic = MAGIC('P', 'R', 'O', 'G'); cp[i].serial = nvn_new_serial(); prog_serial_put(cp[i].serial, o);
    uint32_t ip = slot0; while (ht[ip]) ip = (ip + 1u) & NCMP_MASK;
    ht[ip] = (uint16_t)(i + 1);
    { static int once; if (!once++) MLOG("per-stage program binding: first combined program (vertex %s fragment %s)", o->sh[0] ? o->sh[0]->key : "-", o->sh[1] ? o->sh[1]->key : "-"); }
    return &cp[i];
}
// S.prog after S was copied back from a saved state (the precompile prediction, the fusion probe and redraw, deferred draws). A combined program is a slot of the ring above, and binds
// replayed after the save can give the slot the saved pointer names to another combination. AI: THE SOMNIUM FILES (Unity 2017.4) binds its vertex and fragment programs apart; the
// prediction over a 280-draw submission (pso_predict_rest) made more than NCMP combinations, and the draw after it ran Legacy Shaders/VertexLit's shadow vertex shader with
// PSYNC/BG_AlphaTest's shadow pixel shader, a pipeline Metal refused (the pixel shader reads two outputs that vertex shader does not write). The combination is taken again from S.bst
static void prog_resolve(void) {
    const prog_t *np = bind_stages(NULL, 0); if (np == S.prog) return;
    S.prog = np; PSO_DIRTY_PROG();
    static unsigned n; if (!n++ || !(n & (n - 1))) MLOG("combined program taken again after a state restore: its ring slot had been reused (%u times so far)", n);
}
static inline void state_restore_caches(void) {
    args_dirty_all(); cbsize_dirty_all(); fbc_gen_bump_live();
    g_ed_dirty = ED_ALL_DYN;
    g_vattr_gen++; g_vstream_gen++;
    g_vbuf_unaligned_mask = 0x10000u; g_vbuf_dirty = 0xffffu; g_vbuf_ubd_clean = 0;
    g_pso_st_sgen++; g_mpso_sgen++;
}
static int g_state_inited;
static void state_reset(void) {
    g_rc_skip=0; g_fb_tiled_bar = 0;
    g_state_inited = 1;
    memset(&S, 0, sizeof S);
    g_pso_dirty = g_dss_dirty = 1; state_restore_caches();
    for (int i = 0; i < 8; i++) S.blend[i] = (blend_st){i, NVN_BLEND_FUNC_ONE, NVN_BLEND_FUNC_ZERO, NVN_BLEND_FUNC_ONE, NVN_BLEND_FUNC_ZERO, NVN_BLEND_EQUATION_ADD, NVN_BLEND_EQUATION_ADD};
    S.color = (color_st){0, NVN_LOGIC_OP_COPY, NVN_ALPHA_FUNC_ALWAYS}; S.chmask.mask = 0xffffffffu;
    S.poly = (poly_st){NVN_FACE_NONE, NVN_FRONT_FACE_CCW, NVN_POLYGON_MODE_FILL, 0};
    S.ds = (ds_st){0, 1, NVN_DEPTH_FUNC_LESS, 0, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_FUNC_ALWAYS, 1, 1, 1, 1, 1, 1};
    S.st_vmask[0] = S.st_vmask[1] = S.st_wmask[0] = S.st_wmask[1] = 0xff; S.dr[1] = 1;
    S.patch_size = 3;   // NVN's default control points per patch (SetPatchSize), as OpenGL's
    S.line_width = 1;
}

// GPU bindings belong to a queue, including across submissions. FFX/X-2 destroys its launcher's queue before creating a game's: a global S kept freed launcher programs in S.bst,
// and X-2's first fragment-only bind dereferenced that stale vertex program in keys_hash. Separate queues also retain their own bindings when submissions alternate (Three Houses).
typedef struct queue_state { uint64_t serial; typeof(S) s; typeof(R) r; tex_t rt_tex[9]; uint64_t rt_pins[9]; prog_t programs[7]; int rc_skip; struct queue_state *next; } queue_state;
static queue_state *g_queue_states, *g_active_queue;
// Recording snapshots belong to command memory, not to the queue. Keep only the
// bound target descriptions after CPU replay, before this submission can finish
// and let the game overwrite those bytes. Metal objects keep their existing
// fence-based lifetimes; no texel data is copied here.
static void rt_preserve_bound(void) {
    if (!R.has_rt) return;
    static tex_t replay_tex[9];   // The standalone replay tool has no NVN queue.
    tex_t *owned = g_active_queue ? g_active_queue->rt_tex : replay_tex;
    const tex_t *source[9]; unsigned pending = 0;
    for (int k = 0; k < 9; k++) {
        source[k] = k == 8 ? R.rt.depth : k < R.rt.n ? R.rt.color[k] : NULL;
        if (source[k] && source[k] != &owned[k]) pending |= 1u << k;
    }
    if (g_active_queue) for(int k=0;k<9;k++) {
        uint64_t serial=source[k]?source[k]->serial:0, old=g_active_queue->rt_pins[k];
        if(serial!=old) { mtl_tex_pin(serial); mtl_tex_unpin(old); g_active_queue->rt_pins[k]=serial; }
    }
    if (!pending) return;
    tex_t next[9];   // Read every source first: retained targets can be reordered or aliased.
    for (int k = 0; k < 9; k++) if (pending & (1u << k)) next[k] = *source[k];
    for (int k = 0; k < 9; k++) if (pending & (1u << k)) {
        owned[k] = next[k];
        if (k == 8) R.rt.depth = &owned[k]; else R.rt.color[k] = &owned[k];
    }
}
// Jobs own immutable program descriptors; the queue owns copies of bindings that survive a job.
static void queue_program_preserve(void) {
    queue_state *q=g_active_queue; if(!q) return;
    const prog_t *bound[7]={S.bst[0],S.bst[1],S.bst[2],S.bst[3],S.bst[4],S.cprog,S.rprog};
    int changed=0;
    for(int i=0;i<7;i++) if(bound[i] && ((uintptr_t)bound[i]<(uintptr_t)q->programs || (uintptr_t)bound[i]>=(uintptr_t)(q->programs+7))) changed=1;
    if(!changed) return;
    prog_t next[7]={0}; int index[7],count=0;
    for(int i=0;i<7;i++) {
        index[i]=-1; if(!bound[i]) continue;
        int k=0; while(k<count && next[k].serial!=bound[i]->serial) k++;
        if(k==count) { mtl_prog_snapshot(&next[k],bound[i]); count++; }
        index[i]=k;
    }
    for(int i=0;i<7;i++) if(q->programs[i].serial) mtl_prog_unpin(&q->programs[i]);
    memset(q->programs,0,sizeof q->programs);
    for(int i=0;i<count;i++) q->programs[i]=next[i];
    for(int i=0;i<5;i++) S.bst[i]=index[i]<0?NULL:&q->programs[index[i]];
    S.cprog=index[5]<0?NULL:&q->programs[index[5]];
    S.rprog=index[6]<0?NULL:&q->programs[index[6]]; S.prog=bind_stages(NULL,0); args_dirty_all();
}
void mtl_queue_activate(uint64_t serial) {   // caller holds the submission lock
    if (g_active_queue && g_active_queue->serial == serial) return;
    // Another NVN queue's work begins here: the relaxed end barrier of the last draw pass (DM_NVN_BARRIER=game) orders only that queue's own next pass (up to its nvnCommandBufferBarrier bits); another queue's work after an event or sync wait must see all prior writes, vertex and indirect fetch included.
    g_last_end_relaxed = 0; g_fb_tiled_bar = 0;
    if (g_active_queue) { g_active_queue->s = S; g_active_queue->r = R; g_active_queue->rc_skip=g_rc_skip; }
    queue_state *q = g_queue_states;
    while (q && q->serial != serial) q = q->next;
    if (q) { S = q->s; R = q->r; g_rc_skip=q->rc_skip; prog_resolve(); }
    else {
        q = calloc(1, sizeof *q); if (!q) MDIE("queue state allocation failed");
        q->serial = serial; q->next = g_queue_states; g_queue_states = q;
        state_reset(); memset(&R, 0, sizeof R);
    }
    g_active_queue = q; g_pso_dirty = g_dss_dirty = 1; state_restore_caches();
}
void mtl_queue_forget(uint64_t serial) {   // caller holds the submission lock
    queue_state **p = &g_queue_states;
    while (*p && (*p)->serial != serial) p = &(*p)->next;
    if (!*p) return;
    queue_state *q = *p; *p = q->next;
    if (g_active_queue == q) { g_active_queue = NULL; state_reset(); memset(&R, 0, sizeof R); }
    for(int i=0;i<7;i++) if(q->programs[i].serial) mtl_prog_unpin(&q->programs[i]);
    for(int i=0;i<9;i++) mtl_tex_unpin(q->rt_pins[i]);
    free(q);
}
// A finalized program leaves the bindings of every queue: NVN reads a program only when it is bound, so a game may finalize one that a queue still has bound and reuse its memory.
// Fortune's Weave does this when its title screen hands over to the opening demo: the pointer stayed in the active queue's bindings, went into its saved state when another queue submitted,
// and switching back to that queue combined its stages from the reused memory (keys_hash on float data)
static int prog_unbind(typeof(S) *s, const prog_t *p) {
    int n = 0;
    if (s->prog == p) s->prog = NULL, n++;
    if (s->cprog == p) s->cprog = NULL, n++;
    if (s->rprog == p) s->rprog = NULL, n++;
    for (int st = 0; st < 5; st++) if (s->bst[st] == p) s->bst[st] = NULL, n++;
    return n;
}
void mtl_prog_forget(const prog_t *p) {   // caller holds the submission lock
    const prog_t *prog = S.prog, *cprog = S.cprog, *rprog = S.rprog;
    const prog_t *host = p && p->serial ? own_prog_find(p->serial) : NULL;
    int active = prog_unbind(&S, p) > 0, inactive = 0;
    if (host && host != p && prog_unbind(&S, host) > 0) active = 1;
    if (active) S.prog = bind_stages(NULL, 0);   // a composite of p's stage and another program's: taken again from the stages left (a saved queue's is at its activation, prog_resolve)
    if (S.prog != prog || S.cprog != cprog || S.rprog != rprog) { PSO_DIRTY(); args_dirty_all(); }
    for (queue_state *q = g_queue_states; q; q = q->next) if (q != g_active_queue) {
        int hit = prog_unbind(&q->s, p);
        if (host && host != p) hit += prog_unbind(&q->s, host);
        if (hit) inactive++;
    }
    if (active || inactive) { static unsigned n; if (!n++ || !(n & (n - 1))) MLOG("finalized program %p dropped from queue bindings (active queue %d, inactive queues %d; %u times so far)", (const void *)p, active, inactive, n); }
}

// A texture pool's n registrations go from ID from on to ID to on (hle_nvn.c dpool_reach), with their last use and what is marked as read under the old IDs, and every queue that has the pool bound
// follows. The caller holds the submission lock, so nothing is being replayed; work already given to the GPU keeps its views and tables, as when a game registers another texture into an ID it has drawn
// with. A gone registration (treg_gone) is not taken along, as its memory pool may be freed. from, to and n are multiples of 256
void mtl_tex_pool_move(int from, int to, int n) {
    os_unfair_lock_lock(&g_rmu);
    for (int i = 0; i < n && from + i < g_ntreg; i++) {
        const treg_t *o = &g_treg[from + i];
        if (!o->ok || o->gone) continue;
        const tex_t t = o->t; const view_t v = o->v; const int has_v = o->has_v; const uint32_t used = o->used; const uint64_t used_sub = o->used_sub; const uint8_t evicted = o->evicted;
        reg_tex_locked(to + i, &t, has_v ? &v : NULL);   // it may move g_treg
        treg_t *r = &g_treg[to + i]; r->used = used; r->used_sub = used_sub; r->evicted = evicted;
    }
    _Atomic uint32_t *sb = g_seen_buf ? (_Atomic uint32_t *)g_seen_buf.contents : NULL;
    for (int w = 0; w < n / 32; w++) {
        const int a = from / 32 + w, b = to / 32 + w;
        g_seen_done[b] = g_seen_done[a]; g_seen_todo[b] = g_seen_todo[a];
        g_seen_done[a] = 0; g_seen_todo[a] = 0;
        for (int s_ = 0; s_ < POOL_SEEN_TYPES; s_++) {
            g_seen_typed[s_][b] = g_seen_typed[s_][a];
            g_seen_typed[s_][a] = 0;
            if (sb) atomic_store_explicit(sb + (size_t)s_ * POOL_SEEN_WORDS + (size_t)a, 0, memory_order_relaxed);
        }
    }
    for (int i = 0; i < n; i++) reg_tex_locked(from + i, NULL, NULL);
    os_unfair_lock_unlock(&g_rmu);
    if (S.tex_base == from) { S.tex_base = to; args_dirty_all(); }
    for (queue_state *q = g_queue_states; q; q = q->next) if (q != g_active_queue && q->s.tex_base == from) q->s.tex_base = to;
}

// *_UI2F / *_I2F formats (0x51-0x68, R8 R16 R32 RG8 … RGBA32, unsigned then signed): integers that the fetch converts to float without normalizing (200 → 200.0).
// Native 8 / 16-bit formats can feed float inputs (or usable float shadows of integer inputs); 32-bit integer-to-float stage-in is not supported.
// Integer shader inputs fed float-type vertex formats (half, unorm / snorm 8 and 16, 10:10:10:2, 11:11:10, BGRA8). Maxwell's fetch converts by the format and the register holds float32
// bits, which such shaders take back with as_type<float> (`int_inputs` declared the input uint because its first translation only bit-cast it). Metal can neither convert into an integer
// input nor build such a pipeline, and reading the raw bytes as integers (vfmt_for_ct's fallback) gives denormals: Fire Emblem: Three Houses' and Age of Calamity's soldiers and Claude came
// out flat tan, their UVs collapsed onto one texel. So the replay converts these attributes on the CPU into float32 bits, four components with the missing ones (0, 0, 0, 1.0) as the fetch
// fills them, in the frame arena, and the pipeline reads them as UInt4 / Int4 from buffer slots of their own (VCONV_SLOT0 + n, in reflection order; slots 1-12 are unused by translated shaders)
static int vconv_ncomp(int f) {   // components of an NVN float-type vertex format that needs the conversion; 0 = not one
    switch (f) {
        // Reinterpreting Float1/2/3 as UInt1/2/3 preserves supplied bits but pads w
        // with integer 1. The float fetch (or CPU fallback) must supply float 1.0.
        // Float4 has no missing components and keeps the direct reinterpretation.
        case 0x01: case 0x02: case 0x05: case 0x06: case 0x07: case 0x0A: return 1;
        case 0x0D: case 0x0E: case 0x11: case 0x12: case 0x13: case 0x16: return 2;
        case 0x19: case 0x1A: case 0x1D: case 0x1E: case 0x1F: case 0x22: case 0x3F: return 3;
        case 0x25: case 0x26: case 0x29: case 0x2A: case 0x2B: case 0x3D: case 0x69: case 0x9A: return 4;
    }
    return 0;
}
// 8- and 16-bit integer formats: Maxwell's fetch widens each component into the 32-bit register by the format's own signedness (sign for SINT, zero for UINT). Metal reads them only into
// an input of the same signedness, and vfmt_for_ct's switch to the other sign keeps the 8 / 16 bits but widens them the other way. So an input of the other signedness takes the 32-bit
// values converted here too. Fire Emblem: Three Houses: the terrain's heights are RGBA16I into a uint input; negative heights read as 32768-65535 and the ground under close-up
// cameras was never drawn (the lighting then saw depth 0 and painted fog there)
static inline int vconv_int(int f, int *bits, int *sgn) {   // components of an 8 / 16-bit integer format (with its component size and signedness); 0 = not one
    // by format: components | 0x10 16-bit | 0x20 signed (per component count: UI8, I8, UI16, I16). A table, as every float input of every draw asks (vconv_wanted)
    static const uint8_t T[256] = { [0x03] = 0x01, [0x04] = 0x21, [0x08] = 0x11, [0x09] = 0x31, [0x0F] = 0x02, [0x10] = 0x22, [0x14] = 0x12, [0x15] = 0x32,
                                    [0x1B] = 0x03, [0x1C] = 0x23, [0x20] = 0x13, [0x21] = 0x33, [0x27] = 0x04, [0x28] = 0x24, [0x2C] = 0x14, [0x2D] = 0x34 };
    unsigned e = (unsigned)f < 256 ? T[f] : 0; if (!e) return 0;
    *bits = e & 0x10 ? 16 : 8; *sgn = e >> 5 & 1; return (int)(e & 7);
}
static int vconv_size(int f) {   // bytes of one element
    int ib, is, in = vconv_int(f, &ib, &is); if (in) return in * ib / 8;
    if ((in = vconv_i2f(f, &ib, &is))) return in * ib / 8;
    switch (f) { case 0x01: case 0x02: return 1; case 0x05: case 0x06: case 0x07: case 0x0D: case 0x0E: return 2; case 0x19: case 0x1A: return 3;
                 case 0x1D: case 0x1E: case 0x1F: return 6; case 0x16: case 0x29: case 0x2A: case 0x2B: return 8; case 0x22: return 12; }
    return 4;
}
static float vconv_uf(uint32_t v, int mbits) {   // unsigned small float of R11G11B10F: 5-bit exponent (bias 15), mbits-bit mantissa
    uint32_t e = v >> mbits & 31, m = v & ((1u << mbits) - 1);
    if (!e) return ldexpf((float)m, -14 - mbits);
    if (e == 31) return m ? NAN : INFINITY;
    return ldexpf(1.0f + (float)m / (float)(1u << mbits), (int)e - 15);
}
static void vconv_elem(int f, const uint8_t *p, float o[4]) {
    if (f == NVN_FORMAT_RGB10A2UI) {
        uint32_t w; memcpy(&w, p, 4);
        uint32_t u[4] = { w & 1023, (w >> 10) & 1023, (w >> 20) & 1023, w >> 30 };
        memcpy(o, u, sizeof u); return;
    }
    int ib, is, in = vconv_int(f, &ib, &is);
    if (in) {   // integer format: the register's 32-bit value, the missing components (0, 0, 0, 1) as integers
        uint32_t u[4] = { 0, 0, 0, 1 };
        for (int i = 0; i < in; i++) {
            if (ib == 8) u[i] = is ? (uint32_t)(int32_t)(int8_t)p[i] : p[i];
            else { uint16_t h; memcpy(&h, p + 2 * i, 2); u[i] = is ? (uint32_t)(int32_t)(int16_t)h : h; } }
        memcpy(o, u, sizeof u); return; }
    o[0] = o[1] = o[2] = 0; o[3] = 1;
    if ((in = vconv_i2f(f, &ib, &is))) {   // integers read as floats: each value as a float, the missing components (0, 0, 0, 1.0)
        for (int i = 0; i < in; i++) {
            if (ib == 8) o[i] = is ? (float)(int8_t)p[i] : (float)p[i];
            else if (ib == 16) { uint16_t h; memcpy(&h, p + 2 * i, 2); o[i] = is ? (float)(int16_t)h : (float)h; }
            else { uint32_t w; memcpy(&w, p + 4 * i, 4); o[i] = is ? (float)(int32_t)w : (float)w; } }
        return; }
    int n = vconv_ncomp(f);
    for (int i = 0; i < n; i++) switch (f) {
        case 0x0A: case 0x16: case 0x22: memcpy(o + i, p + 4 * i, 4); break;   // NOLINT(clang-analyzer-unix.cstring.UninitializedRead): guest vertex bytes passed via uint64_t address (t_float_pad)
        case 0x01: case 0x0D: case 0x19: case 0x25: o[i] = p[i] / 255.0f; break;
        case 0x02: case 0x0E: case 0x1A: case 0x26: o[i] = fmaxf((int8_t)p[i] / 127.0f, -1.0f); break;
        case 0x05: case 0x11: case 0x1D: case 0x29: { _Float16 h; memcpy(&h, p + 2 * i, 2); o[i] = (float)h; break; }
        case 0x06: case 0x12: case 0x1E: case 0x2A: { uint16_t u; memcpy(&u, p + 2 * i, 2); o[i] = u / 65535.0f; break; }
        case 0x07: case 0x13: case 0x1F: case 0x2B: { int16_t s; memcpy(&s, p + 2 * i, 2); o[i] = fmaxf(s / 32767.0f, -1.0f); break; }
        case 0x9A: o[i] = p[i == 3 ? 3 : 2 - i] / 255.0f; break;   // BGRA8 unorm: the fetch hands the shader R, G, B, A
        case 0x3D: case 0x69: case 0x3F: {
            uint32_t w; memcpy(&w, p, 4);
            if (f == 0x3F) o[i] = vconv_uf(i == 0 ? w & 0x7ff : i == 1 ? w >> 11 & 0x7ff : w >> 22, i == 2 ? 5 : 6);
            else { uint32_t bits = i == 3 ? 2 : 10, v = w >> (10 * i) & ((1u << bits) - 1);
                   if (f == 0x3D) o[i] = (float)v / (float)((1u << bits) - 1);
                   else { int32_t sv = (int32_t)(v << (32 - bits)) >> (32 - bits); o[i] = fmaxf((float)sv / (float)((1u << (bits - 1)) - 1), -1.0f); } }
            break; }
    }
}
// Shadow inputs instead of the conversion / pulling: a vertex shader with integer inputs or as_type<int|uint>-used float4 inputs also has a library <key>_bv (dmsh_vin.py) whose entry points
// declare each shadowed input again in the other component classes at unused Metal attribute indices in 0-30 (preferring 16-30, then 0-15), and OR the bits into the input the body reads. A pipeline sends each attribute to the declaration of its
// format's class (half / normalized formats to the float one, 8 / 16-bit integers to the one of their own sign) and the zero buffer to the others, and Metal's fetch then gives the
// shader Maxwell's register bits: no CPU conversion, whatever mix of formats the pipeline has (Age of Calamity's soldiers feed Half2 beside RGBA8UI and Short2 to one shader; the
// conversion was about a quarter of its replay thread in battle). Capture / geometry / discard entries keep the conversion. DM_NVN_VCONV_CPU=1 also forces i2f float inputs onto the CPU
static inline int vin_fmt(const pso_key *k, int a) { return a >= 32 ? 0 : k ? pso_key_attr(k, a).fmt : a < S.nattr ? S.attr[a].fmt : 0; }   // as pso_key_fill fills the key
// The component type input v takes its attribute as: the class of the attribute's format when a shadow of that class exists (on), else the declared type
static int vin_ct(const nvn_refl *rf, int v, int f, int on) {
    int ct = rf->v[v].ct, ib, is;
    if (!(on & VIN_SHADOW)) return ct;
    int want = vconv_ncomp(f) || (vconv_i2f(f, &ib, &is) && ib < 32) ? NVN_CT_FLOAT : vconv_int(f, &ib, &is) ? (is ? NVN_CT_INT : NVN_CT_UINT) : ct;
    return want != ct && rf->v[v].sh[want] != 0xff ? want : ct;
}
// Shared descriptor / draw routing: ordinary entry points allow native 8 / 16-bit i2f into float inputs, and use shadows only when needed and usable.
// Special capture / geometry / discard entry points and the explicit CPU override keep their existing conversion and slot selection.
static int vin_on(NvShader *vs, const pso_key *k, int tf) {
    const nvn_refl *rf = &vs->rf;
    if (tf || vin_cpu()) return 0;
    if (!rf->has_vin) return VIN_NATIVE_I2F;
    int need = 0; for (int v = 0; v < rf->nv && !need; v++) need = vin_ct(rf, v, vin_fmt(k, rf->v[v].nvn), VIN_SHADOW) != rf->v[v].ct;
    return VIN_NATIVE_I2F | (need && vin_fn(vs) != nil ? VIN_SHADOW : 0);
}
// A float input fed an 8 / 16-bit integer format takes the same 32-bit register values through a Float4 attribute, which Metal passes through bit for bit: Monster Hunter Rise's
// skinned vertex shaders (40609cd5c1443df4, 1369a37113da0012) read RGBA8UI attribute 5 as flags (as_type<int>(x) & 2 ...) and also as a float, so the build leaves the input float
static int vconv_wanted(const nvn_refl *rf, int v, const pso_key *k, int on) {   // same route flags from vin_on at descriptor and bind time; 0 for capture hazard checks
    int a = rf->v[v].nvn, ct = rf->v[v].ct, ib, is;
    if (a >= 32) return 0;
    int f = vin_fmt(k, a);
    if (f == NVN_FORMAT_RGB10A2UI) return 1;   // no native Metal fetch: pull or unpack on the CPU for special entries
    if (vconv_i2f(f, &ib, &is)) return ib == 32 || !(on & VIN_NATIVE_I2F) || vin_ct(rf, v, f, on) != NVN_CT_FLOAT;
    if (ct == NVN_CT_FLOAT) return vconv_int(f, &ib, &is) > 0 && vin_ct(rf, v, f, on) == ct;
    if (ct != NVN_CT_UINT && ct != NVN_CT_INT) return 0;
    if (vin_ct(rf, v, f, on) != ct) return 0;   // a shadow input takes it
    return vconv_ncomp(f) || (vconv_int(f, &ib, &is) && is != (ct == NVN_CT_INT));
}
// Whether the pipeline for key k draws with the vertex shader's pulling entry as its own pipeline (pull_pso): an attribute of its layout needs the CPU conversion (vconv_wanted, after
// the shadow inputs took what they can) and the shader has a pulling library. dm_fetch decodes every format on the GPU into the register words Maxwell's fetch gives, for the
// vertices drawn only (docs/reference/rendering.md, "Attributes the vertex fetch cannot read, pulled"). DM_NVN_VCONV_CPU=1 keeps the CPU conversion
static int pull_conversion(NvShader *vs, const pso_key *k) {
    if (!vs->has_pull || vs->layer_out || vin_cpu()) return 0;
    int on = vin_on(vs, k, 0);
    for (int v = 0; v < vs->rf.nv; v++) if (vconv_wanted(&vs->rf, v, k, on)) return 1;
    return 0;
}
// nv elements from src (stride bytes apart) into d, four 32-bit values each. Integer, integer-read-as-float and half formats have loops
// of their own with the format decoded once; other formats use vconv_elem, which decodes it for every element
static void vconv_fill(int f, uint64_t src, uint32_t stride, uint64_t nv, float *d) {
    const uint8_t *p = (const uint8_t *)(uintptr_t)src; uint32_t *u = (uint32_t *)d; int ib, is, in = vconv_int(f, &ib, &is);
    if (in) {   // as vconv_elem: the register's 32-bit value, the missing components (0, 0, 0, 1)
        for (uint64_t i = 0; i < nv; i++, p += stride, u += 4) {
            u[0] = u[1] = u[2] = 0; u[3] = 1;
            for (int c = 0; c < in; c++) {
                if (ib == 8) u[c] = is ? (uint32_t)(int32_t)(int8_t)p[c] : p[c];
                else { uint16_t h; memcpy(&h, p + 2 * c, 2); u[c] = is ? (uint32_t)(int32_t)(int16_t)h : h; } } }
        return; }
    if ((in = vconv_i2f(f, &ib, &is))) {   // as vconv_elem: float values, the missing components (0, 0, 0, 1.0)
        for (uint64_t i = 0; i < nv; i++, p += stride, d += 4) {
            d[0] = d[1] = d[2] = 0; d[3] = 1;
            for (int c = 0; c < in; c++) {
                if (ib == 8) d[c] = is ? (float)(int8_t)p[c] : (float)p[c];
                else if (ib == 16) { uint16_t h; memcpy(&h, p + 2 * c, 2); d[c] = is ? (float)(int16_t)h : (float)h; }
                else { uint32_t w; memcpy(&w, p + 4 * c, 4); d[c] = is ? (float)(int32_t)w : (float)w; } } }
        return; }
    if (f == 0x05 || f == 0x11 || f == 0x1D || f == 0x29) {   // R16F … RGBA16F
        int n = vconv_ncomp(f);
        for (uint64_t i = 0; i < nv; i++, p += stride, d += 4) {
            d[0] = d[1] = d[2] = 0; d[3] = 1;
            for (int c = 0; c < n; c++) { _Float16 h; memcpy(&h, p + 2 * c, 2); d[c] = (float)h; } }
        return; }
    for (uint64_t i = 0; i < nv; i++) vconv_elem(f, p + i * stride, d + 4 * i);
}
// Draw-range CPU vertex conversion (first needed on Age of Calamity): convert only the vertices each draw reads. KTGL binds whole mesh pools (up to ~590,000 vertices) and draws parts of them, so
// converting the bound range came to millions of vertices a frame in a battle with hundreds of soldiers: 24 of the 32 ms the replay took per frame on the Mac (26 fps at
// a 30 or a 60 fps target). The range is first / count, or for a direct indexed draw the indices' smallest and largest plus the base vertex; the conversion is bound as many
// vertices before its start as the range starts at. The indices' range is kept while their pages stay unwritten (write-protected as packaged textures, nvn_dirty_protect),
// and never trusted again once a GPU copy, update or fill is queued on them (pend_add). Keeping the conversions too did not pay: the soldiers' attributes change every frame.
// DM_NVN_VCONV_CHECK=1 scans the indices again at every reuse and reports differences. DM_NVN_VCONV_RANGE=0 / 1 overrides the default (on)
enum { IR_MAX = 1 << 16, IR_SPAN = 8 };   // IR_MAX: cap before clear; IR_SPAN: <= 8 4 KB pages go in level 0 (4 KB), wider ranges in level 1 (1 MB)
typedef struct { uint64_t ibuf; int32_t count, itype; } ir_key;
typedef struct { uint32_t mn, mx; uint64_t stamp, seen, lo, n; const void *span; int gpuw; } ir_ent;   // gpuw: a GPU write was queued on the indices: never trusted again
typedef struct { ir_ent *e; uint32_t next; } ir_node;   // 1-based next into g_ir_nodes (0 = end)
typedef struct { nvn_hmap map; uint64_t *order; uint32_t order_n, order_cap; } ir_level;   // exact region id → 1-based head in g_ir_nodes; order: sorted keys for wide writes
static nvn_hmap g_ir = {.klen = sizeof(ir_key)};
static ir_level g_ir_lv[2] = { {.map = {.klen = 8}}, {.map = {.klen = 8}} };
static const unsigned g_ir_shift[2] = { 12, 20 };   // level 0: 4 KB pages, level 1: 1 MB regions
static ir_node *g_ir_nodes; static uint32_t g_ir_node_n, g_ir_node_cap, g_ir_live;
static uint64_t g_ir_cand, g_vc_stat, g_vc_conv, g_vc_whole, g_vc_checks, g_vc_bad;   // g_ir_cand: candidate checks in vc_gpu_write; g_vc_conv / g_vc_whole: vertices converted / in the bound ranges
static int vc_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_VCONV_RANGE"); v = e && *e ? atoi(e) != 0 : 1; if (e && *e) MLOG("vertex conversion of the draw's vertices only: %s", v ? "on" : "off"); } return v; }
static int vc_check(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_VCONV_CHECK"); v = e && *e && atoi(e); } return v; }
static uint32_t ir_node_push(ir_ent *e, uint32_t next) {
    if (g_ir_node_n == g_ir_node_cap) {
        if (g_ir_node_cap > UINT32_MAX / 2) MDIE("index-range reverse index node limit reached");
        uint32_t cap = g_ir_node_cap ? g_ir_node_cap * 2 : 1024;
        ir_node *p = realloc(g_ir_nodes, (size_t)cap * sizeof *p);
        if (!p) MDIE("no memory for the index-range reverse index");
        g_ir_nodes = p; g_ir_node_cap = cap;
    }
    g_ir_nodes[g_ir_node_n] = (ir_node){e, next};
    return ++g_ir_node_n;   // 1-based handle (0 means empty in nvn_hmap)
}
static uint32_t ir_order_lower(const ir_level *lv, uint64_t key) {
    uint32_t lo = 0, hi = lv->order_n;
    while (lo < hi) { uint32_t mid = lo + (hi - lo) / 2; if (lv->order[mid] < key) lo = mid + 1; else hi = mid; }
    return lo;
}
static void ir_order_add(ir_level *lv, uint64_t key) {
    uint32_t at = ir_order_lower(lv, key);
    if (at < lv->order_n && lv->order[at] == key) return;
    if (lv->order_n == lv->order_cap) {
        if (lv->order_cap > UINT32_MAX / 2) MDIE("index-range region order limit reached");
        uint32_t cap = lv->order_cap ? lv->order_cap * 2 : 64;
        uint64_t *p = realloc(lv->order, (size_t)cap * sizeof *p);
        if (!p) MDIE("no memory for the index-range region order");
        lv->order = p; lv->order_cap = cap;
    }
    memmove(lv->order + at + 1, lv->order + at, (lv->order_n - at) * sizeof *lv->order);
    lv->order[at] = key; lv->order_n++;
}
static void ir_clear(void) {
    nvn_hm_clear(&g_ir, free);
    for (int l = 0; l < 2; l++) { nvn_hm_clear(&g_ir_lv[l].map, NULL); g_ir_lv[l].order_n = 0; }
    g_ir_node_n = 0; g_ir_live = 0;
}
static void ir_index_add(ir_ent *e) {   // brand-new entry e (e->n > 0, e->lo + e->n does not wrap)
    uint64_t last = e->lo + e->n - 1;
    int l = (last >> g_ir_shift[0]) - (e->lo >> g_ir_shift[0]) < IR_SPAN ? 0 : 1;
    ir_level *lv = &g_ir_lv[l]; unsigned sh = g_ir_shift[l];
    for (uint64_t r = e->lo >> sh, r1 = last >> sh; r <= r1; r++) {
        uint32_t head = (uint32_t)(uintptr_t)nvn_hm_get(&lv->map, &r);
        if (!head) ir_order_add(lv, r);
        nvn_hm_put(&lv->map, &r, (void *)(uintptr_t)ir_node_push(e, head));
    }
    g_ir_live++;
}
static void ir_visit_bucket(ir_level *lv, uint64_t r, uint64_t dst, uint64_t last) {
    uint32_t head = (uint32_t)(uintptr_t)nvn_hm_get(&lv->map, &r);
    if (!head) return;
    uint32_t new_head = head, prev = 0, cur = head;
    while (cur) {
        ir_node *nd = &g_ir_nodes[cur - 1];
        uint32_t nxt = nd->next; ir_ent *e = nd->e;
        g_ir_cand++;
        if (!e->gpuw && dst <= e->lo + e->n - 1 && last >= e->lo) { e->gpuw = 1; g_ir_live--; }
        if (e->gpuw) { if (prev) g_ir_nodes[prev - 1].next = nxt; else new_head = nxt; }
        else prev = cur;
        cur = nxt;
    }
    if (new_head != head) {
        if (new_head) nvn_hm_put(&lv->map, &r, (void *)(uintptr_t)new_head);
        else nvn_hm_del(&lv->map, &r);
    }
}
static void vc_gpu_write(uint64_t dst, uint64_t n) {   // pend_add: a GPU write queued on [dst, dst + n)
    vk_gpu_write(dst, n ? n : 1);
    if (!n || !g_ir_live) return;
    uint64_t last = n > UINT64_MAX - dst ? UINT64_MAX : dst + n - 1;
    for (int l = 0; l < 2 && g_ir_live; l++) {
        ir_level *lv = &g_ir_lv[l];
        if (!lv->map.n) continue;
        uint64_t r0 = dst >> g_ir_shift[l], r1 = last >> g_ir_shift[l];
        if (r1 - r0 >= IR_SPAN) {
            for (uint32_t i = ir_order_lower(lv, r0); i < lv->order_n && lv->order[i] <= r1 && g_ir_live; i++)
                ir_visit_bucket(lv, lv->order[i], dst, last);
        } else {
            for (uint64_t r = r0; r <= r1 && g_ir_live; r++) ir_visit_bucket(lv, r, dst, last);
        }
    }
}
static void ix_minmax(const void *p, int isz, int32_t count, uint32_t *mn, uint32_t *mx) {
    uint32_t a = UINT32_MAX, b = 0;
    if (isz == 1) for (int32_t i = 0; i < count; i++) { uint32_t x = ((const uint8_t *)p)[i]; if (x < a) a = x; if (x > b) b = x; }
    else if (isz == 2) for (int32_t i = 0; i < count; i++) { uint32_t x = ((const uint16_t *)p)[i]; if (x < a) a = x; if (x > b) b = x; }
    else for (int32_t i = 0; i < count; i++) { uint32_t x = ((const uint32_t *)p)[i]; if (x < a) a = x; if (x > b) b = x; }
    *mn = a; *mx = b;
}
// Smallest and largest index of a direct indexed draw whose indices no GPU write queued in this submission covers; 0 = not known (the whole bound range is converted)
static int ix_range(const p_draw_idx *di, uint32_t *mn, uint32_t *mx) {
    int isz = di->itype == 0 ? 1 : di->itype == 1 ? 2 : 4; uint64_t n = (uint64_t)di->count * (uint64_t)isz;
    if (di->ind || di->mdi_cnt || di->count <= 0 || !di->ibuf || n > UINT64_MAX - di->ibuf || pend_hits(di->ibuf, n)) return 0;
    const void *p = (const void *)(uintptr_t)di->ibuf;
    ir_key k = {di->ibuf, di->count, di->itype}; ir_ent *e = nvn_hm_get(&g_ir, &k); uint64_t now = nvn_dirty_now();
    if (e && e->gpuw) return 0;
    if (e && (now == e->seen || !nvn_dirty_since_span(e->span, p, (size_t)n, e->stamp))) {
        e->seen = now; *mn = e->mn; *mx = e->mx;
        if (vc_check()) { uint32_t a, b; ix_minmax(p, isz, di->count, &a, &b); g_vc_checks++;
            if ((a != e->mn || b != e->mx) && g_vc_bad++ < 20) MLOG("[RED] vertex conversion: the kept index range of %#llx (%d indices) is %u-%u, the indices now %u-%u", (unsigned long long)di->ibuf, di->count, e->mn, e->mx, a, b); }
        return 1;
    }
    const void *span = nvn_dirty_span(p, (size_t)n);
    if (!span) return 0;   // not in a tracked memory pool
    if (!e) {
        if (g_ir.n >= IR_MAX) ir_clear();
        e = calloc(1, sizeof *e);
        if (!e) MDIE("no memory for the index-range cache");
        e->lo = di->ibuf; e->n = n;
        nvn_hm_put(&g_ir, &k, e);
        ir_index_add(e);
    }
    e->stamp = e->seen = nvn_dirty_now(); nvn_dirty_protect(p, (size_t)n); e->span = span;   // take the stamp, protect, then read (as pkg_upload)
    ix_minmax(p, isz, di->count, &e->mn, &e->mx); *mn = e->mn; *mx = e->mx;
    return 1;
}
// The vertex ids a direct draw reads: [*lo, *hi]; 0 = not known (indirect, multi-draw, indices not known)
static int vc_draw_range(const p_draw *dw, const p_draw_idx *di, int64_t *lo, int64_t *hi) {
    if (dw) { if (dw->ind || dw->mdi_cnt || dw->count <= 0) return 0; *lo = dw->first; *hi = (int64_t)dw->first + dw->count - 1; return 1; }
    uint32_t mn, mx; if (!di || !ix_range(di, &mn, &mx)) return 0;
    *lo = (int64_t)mn + di->base_vertex; *hi = (int64_t)mx + di->base_vertex; return 1;
}
// Kept conversions: a conversion whose source bytes have not changed is bound again in later submissions, not made again. A football stadium's streams (EA SPORTS FC 27, 8- and
// 16-bit integers into float inputs) come to 7.65 million vertices a submission, 122 MB written every frame: 26.8 ms of the submitting thread on an M4. A key (range, format,
// layout) is only noted at its first submission, with 64 samples of its source; from the next one that finds the samples unchanged, its conversion is made into a buffer of its own and kept while
//   - no game or host write reached the source: the pages wholly inside it are write-protected (nvn_dirty_protect, as a kept index range), and the bytes before and after them, in
//     pages the stream shares with other data, are compared with a copy, so a neighbour that is written every frame neither drops the conversion nor takes a fault for it;
//   - no GPU write was queued on it (vk_gpu_write: copies, updates, fills, transform feedback, writable storage bindings), and none was in flight or queued when it was made.
// A source that changed drops its conversion (the buffer is released once the submissions that read it complete; it is never rewritten) and is tried again after 32 submissions,
// twice as many after each further change (VK_STRIKES), so a stream the game rewrites every frame costs a write-protection that often. Not kept: ranges below vk_min() vertices
// (the conversion costs less than the bookkeeping), sources outside tracked pools, anything while the game has sparse mappings (a write through an alias takes no fault), and
// conversions past VK_BYTES in all. A key not drawn for VK_IDLE submissions is forgotten. DM_NVN_VCONV_KEEP=0 turns it off, =n sets the smallest range kept
enum { VK_MAX = 1024, VK_ENTS = 8192, VK_IDLE = 600, VK_STRIKES = 10 };
static const uint64_t VK_BYTES = 256ull << 20;
typedef struct { uint64_t addr, size, v0, nv, nt; uint32_t fmt, off, stride, zero; } vk_key;
typedef struct { vk_key k; void *buf; uint64_t gpu, bytes, lo, n, plo, pn, stamp, seen, ok, used, kept, retry; const void *span; uint8_t *edge; uint64_t sig; uint32_t strikes; int li; } vk_ent;   // buf: retained; [lo, lo+n): the source bytes, [plo, plo+pn): its protected pages; edge: a copy of the rest; ok: the submission it was last found unchanged in; li: its place in g_vk_list
static nvn_hmap g_vk = {.klen = sizeof(vk_key)};
static vk_ent *g_vk_list[VK_MAX]; static int g_vk_n;   // the entries that hold a conversion
static uint64_t g_vk_bytes, g_vk_lo = UINT64_MAX, g_vk_hi, g_vk_swept, g_vk_reused, g_vk_made, g_vk_dropped, g_vk_why[4];   // g_vk_lo / hi: the span of the kept sources; reused: vertices bound from a kept conversion, made / dropped: conversions, why: dropped by a write to its pages, to its bytes in a shared page, by the GPU, as not drawn (the vertex conversion line)
static int vk_min(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_VCONV_KEEP"); v = e && *e ? atoi(e) : 4096; if (v < 0) v = 0; if (v == 1) v = 4096; if (!v) MLOG("DM_NVN_VCONV_KEEP=0: vertex conversions are made again every submission"); } return v; }
static void vk_drop(vk_ent *e, int strike, int why) {   // the conversion goes; the entry stays for its next try
    if (e->buf) {
        g_vk_why[why]++;
        id<MTLBuffer> b = (__bridge_transfer id<MTLBuffer>)e->buf; e->buf = NULL; defer_obj_release(b);
        g_vk_bytes -= e->bytes; g_vk_list[e->li] = g_vk_list[--g_vk_n]; g_vk_list[e->li]->li = e->li; g_vk_dropped++;
        if (!g_vk_n) { g_vk_lo = UINT64_MAX; g_vk_hi = 0; }
    }
    free(e->edge); e->edge = NULL;
    if (strike) { if (e->strikes < VK_STRIKES) e->strikes++; e->retry = g_sub_serial + (16ull << e->strikes); }
}
static void vk_gpu_write(uint64_t dst, uint64_t n) {
    if (!g_vk_n) return;
    if (!n) { while (g_vk_n) vk_drop(g_vk_list[0], 1, 2); return; }
    if (dst >= g_vk_hi || n > UINT64_MAX - dst || dst + n <= g_vk_lo) return;
    for (int i = g_vk_n; i-- > 0;) { vk_ent *e = g_vk_list[i]; if (dst < e->lo + e->n && dst + n > e->lo) vk_drop(e, 1, 2); }
}
static void vk_gpu_write_ranges(const uint64_t *los, const uint64_t *his, int nr) {   // sorted disjoint [los[k], his[k])
    if (!g_vk_n || nr <= 0) return;
    if (his[nr - 1] <= g_vk_lo || los[0] >= g_vk_hi) return;
    for (int i = g_vk_n; i-- > 0;) {
        vk_ent *e = g_vk_list[i];
        uint64_t elo = e->lo, ehi = elo + e->n;
        int a = 0, b = nr;
        while (a < b) { int m = (a + b) / 2; if (his[m] <= elo) a = m + 1; else b = m; }
        if (a < nr && los[a] < ehi) vk_drop(e, 1, 2);
    }
}
static void vk_free(void *v) { vk_ent *e = v; vk_drop(e, 0, 3); free(e); }
static void vk_sweep(void) {   // every 64 submissions: keys not drawn for VK_IDLE submissions go
    if (g_sub_serial - g_vk_swept < 64) return;
    g_vk_swept = g_sub_serial;
    static vk_ent *old[256]; int n = 0;   // a removal moves entries, so they are listed first; the rest goes at the next sweep
    for (uint32_t i = 0; i < g_vk.cap && n < 256; i++) { vk_ent *e = g_vk.vals[i]; if (e && g_sub_serial - e->used > VK_IDLE) old[n++] = e; }
    for (int i = 0; i < n; i++) { vk_key k = old[i]->k; nvn_hm_del(&g_vk, &k); vk_free(old[i]); }
}
static int vk_edges_same(const vk_ent *e) {
    uint64_t head = e->pn ? e->plo - e->lo : e->n, tail = e->pn ? e->lo + e->n - (e->plo + e->pn) : 0;
    return !memcmp(e->edge, (const void *)(uintptr_t)e->lo, (size_t)head) && !memcmp(e->edge + head, (const void *)(uintptr_t)(e->lo + e->n - tail), (size_t)tail);
}
static void vconv_fill(int f, uint64_t src, uint32_t stride, uint64_t nv, float *d);
// 64 samples of the source: a key whose samples differ from its last sighting's is being rewritten, and is not kept (a change the samples miss is found once it is kept)
static uint64_t vk_sig(uint64_t src, uint64_t sn) {
    uint64_t h = sn, step = sn > 8 ? (sn - 8) / 63 : 0;
    if (sn < 8) { uint64_t w = 0; memcpy(&w, (const void *)(uintptr_t)src, (size_t)sn); return w + 1; }
    for (int i = 0; i < 64; i++) { uint64_t w; memcpy(&w, (const void *)(uintptr_t)(src + i * step), 8); h = (h ^ w) * 0x9E3779B97F4A7C15ull; h ^= h >> 29; }
    return h;
}
// The kept conversion of k (nv elements of es bytes from src, then zeros up to nt), made when it is due; 0 = none: the caller converts into the frame arena
static uint64_t vk_get(const vk_key *k, uint64_t src, uint64_t es) {
    int mn = vk_min();
    if (!mn || k->nt < (uint64_t)mn || !k->nv || !k->stride) return 0;
    vk_ent *e = nvn_hm_get(&g_vk, k);
    if (!e) {
        if (g_vk.n >= VK_ENTS) return 0;   // the sweep makes room
        e = calloc(1, sizeof *e); e->k = *k; e->used = g_sub_serial; e->retry = g_sub_serial + 1; e->sig = vk_sig(src, (k->nv - 1) * k->stride + es); nvn_hm_put(&g_vk, k, e); return 0;
    }
    e->used = g_sub_serial;
    if (e->buf) {
        if (e->ok == g_sub_serial) { g_vk_reused += k->nv; return e->gpu; }
        uint64_t now = nvn_dirty_now();
        int pages = e->pn && now != e->seen && nvn_dirty_since_span(e->span, (const void *)(uintptr_t)e->plo, (size_t)e->pn, e->stamp);
        if (!pages && vk_edges_same(e)) {
            e->seen = now; e->ok = g_sub_serial; g_vk_reused += k->nv;
            if (e->strikes && g_sub_serial - e->kept > VK_IDLE) e->strikes = 0;
            return e->gpu;
        }
        vk_drop(e, 1, pages ? 0 : 1); e->sig = vk_sig(e->lo, e->n); return 0;
    }
    uint64_t sn = (k->nv - 1) * k->stride + es, bytes = k->nt * 16, sig = vk_sig(src, sn); int changed = sig != e->sig; e->sig = sig;
    if (changed && g_sub_serial >= e->retry) { vk_drop(e, 1, 0); return 0; }   // rewritten since its last sighting
    if (g_sub_serial < e->retry || g_vk_n >= VK_MAX || g_vk_bytes + bytes > VK_BYTES) return 0;
    if (nvn_sparse_gen() || pend_hits(src, sn) || g_sbw_over || sbw_hits(src, src + sn) || gw_live(src, src + sn)) { vk_drop(e, 1, 2); return 0; }   // the GPU writes it, or may
    const void *span = nvn_dirty_span((const void *)(uintptr_t)src, (size_t)sn);
    if (!span) { e->retry = UINT64_MAX; return 0; }   // not in a tracked memory pool
    id<MTLBuffer> b = [g_dev newBufferWithLength:(NSUInteger)bytes options:MTLResourceStorageModeShared];
    if (!b) return 0;
    uint64_t pg = (uint64_t)getpagesize(), plo = (src + pg - 1) & ~(pg - 1), phi = (src + sn) & ~(pg - 1), pn = phi > plo ? phi - plo : 0;
    uint64_t head = pn ? plo - src : sn, tail = pn ? src + sn - phi : 0;
    e->edge = malloc((size_t)(head + tail) + 1);
    if (!e->edge) { e->retry = g_sub_serial + 1; return 0; }
    e->lo = src; e->n = sn; e->plo = plo; e->pn = pn; e->span = span;
    e->stamp = e->seen = nvn_dirty_now(); if (pn) nvn_dirty_protect((const void *)(uintptr_t)plo, (size_t)pn);   // take the stamp, protect, then read (as ix_range)
    memcpy(e->edge, (const void *)(uintptr_t)src, (size_t)head); memcpy(e->edge + head, (const void *)(uintptr_t)(src + sn - tail), (size_t)tail);
    float *d = (float *)b.contents;
    vconv_fill((int)k->fmt, src, k->stride, k->nv, d);
    if (k->nt > k->nv) { static const uint8_t zeros[16]; vconv_fill((int)k->fmt, (uint64_t)(uintptr_t)zeros, 0, k->nt - k->nv, d + 4 * k->nv); }
    // the copy was taken before the conversion read the same bytes: a write between the two is found now, and one after it at the next submission
    if (!vk_edges_same(e)) { free(e->edge); e->edge = NULL; e->retry = g_sub_serial + 1; return 0; }
    res_add(b); e->gpu = b.gpuAddress; e->bytes = bytes; e->buf = (__bridge_retained void *)b; e->ok = e->kept = g_sub_serial;
    e->li = g_vk_n; g_vk_list[g_vk_n++] = e; g_vk_bytes += bytes; g_vk_made++;
    if (src < g_vk_lo) g_vk_lo = src; if (src + sn > g_vk_hi) g_vk_hi = src + sn;
    return e->gpu;
}
static void vc_stat(void) {   // every 3600 submissions
    if (g_sub_serial - g_vc_stat < 3600) return;
    if (g_vc_stat) MLOG("vertex conversion: %.0f vertices per submission (the bound ranges: %.0f; from kept conversions %.0f more: %d kept, %llu MB, %llu made, %llu dropped: %llu by a write, %llu by a write to a shared page, %llu by the GPU, %llu not drawn), %u index ranges kept%s; shadow-input libraries loaded %llu (not usable %llu), pipelines built with them %llu", g_vc_conv / 3600.0, g_vc_whole / 3600.0, g_vk_reused / 3600.0, g_vk_n, (unsigned long long)(g_vk_bytes >> 20), (unsigned long long)g_vk_made, (unsigned long long)g_vk_dropped, (unsigned long long)g_vk_why[0], (unsigned long long)g_vk_why[1], (unsigned long long)g_vk_why[2], (unsigned long long)g_vk_why[3], g_ir.n,
        vc_check() ? [NSString stringWithFormat:@"; checked %llu, %llu differed", (unsigned long long)g_vc_checks, (unsigned long long)g_vc_bad].UTF8String : "",
        (unsigned long long)g_vin_loaded, (unsigned long long)g_vin_failed, (unsigned long long)g_vin_psos);
    g_vc_stat = g_sub_serial; g_vc_conv = g_vc_whole = g_vk_reused = 0;
}
static void vconv_note(int f, int ct) {   // once per kind of conversion
    if (f == NVN_FORMAT_RGB10A2UI) return;   // expected packed integer conversion
    int ib, is;
    if (vconv_i2f(f, &ib, &is)) { static int once; if (!once++) MLOG("vertex attribute format %#x (integers read as floats): CPU fallback converted at replay and bound separately", f); }
    else if (ct == NVN_CT_FLOAT) RED_ONCE(99, "vertex attribute format %#x (8 / 16-bit integer) feeds a float input: the 32-bit register values Maxwell's fetch makes are bound as float bit patterns, converted on the CPU at replay", f);
    else if (vconv_ncomp(f)) RED_ONCE(89, "vertex attribute format %#x feeds an integer input: converted to float32 bit patterns on the CPU at replay and bound separately (the conversion Maxwell does on vertex fetch)", f);
    else RED_ONCE(96, "vertex attribute format %#x (8 / 16-bit integer) feeds an integer input of the opposite signedness: extended to 32 bits with the format's own signedness on the CPU at replay and bound separately", f);
}
// Per submission, one conversion per (range, format, layout): KTGL draws the same mesh several times a frame (depth, shadow, G-buffer)
static struct { uint64_t addr, size, serial, v0, nv, nt; uint32_t fmt, off, stride; uint64_t gpu; } g_vconv[64]; static int g_vconv_next;
static uint64_t g_vconv_sub;
static __attribute__((noinline)) void vconv_bind_slow(__unsafe_unretained id<MTL4RenderCommandEncoder> en, __unsafe_unretained NvShader *vs, int tf, const p_draw *dw, const p_draw_idx *di) {   // tf: capture / geometry / discard entry (no shadows or native i2f)
    if (__builtin_expect(g_vconv_sub != g_sub_serial, 0)) { g_vconv_sub = g_sub_serial; vc_stat(); vk_sweep(); }
    uint8_t tfb = (uint8_t)(tf != 0);
    int on_rep = pc_tp() == g_pc_rep_tp;
    if (on_rep && vs->vc_vgen == g_vattr_gen && vs->vc_tf == tfb && !vs->vc_any) return;
    const nvn_refl *rf = &vs->rf; int slot = VCONV_SLOT0, vc = vc_on(), rk = -1, on = vin_on(vs, NULL, tf); int64_t rlo = 0, rhi = 0;   // rk: the draw's vertex range is known (-1 = not looked up yet)
    int any = 0;
    for (int v = 0; v < rf->nv && slot < VCONV_SLOT0 + VCONV_MAX; v++) {
        if (!vconv_wanted(rf, v, NULL, on) || rf->v[v].nvn >= 32 || rf->v[v].nvn >= S.nattr) continue;   // S.attr holds 32
        any = 1;
        int a = rf->v[v].nvn, st = S.attr[a].stream, f = S.attr[a].fmt; uint32_t off = S.attr[a].offset, stride = st < 16 ? S.stream[st].stride : 0;
        uint64_t addr = st < 16 ? S.vbuf[st].address : 0, size = st < 16 ? S.vbuf[st].size : 0, gpu = 0;
        if (st < 16 && (g_vbuf_prefix_mask >> st & 1)) size = g_vbuf_prefix_bytes[st];
        uint64_t es = (uint64_t)vconv_size(f), v0 = 0, nv = size >= off + es ? stride == 0 ? 1 : (size - off - es) / stride + 1 : 0, whole = nv;
        if (vc && nv && stride && !S.stream[st].divisor) {   // per-vertex stream: only the vertices the draw reads
            if (rk < 0) rk = vc_draw_range(dw, di, &rlo, &rhi);
            int64_t a0 = rlo < 0 ? 0 : rlo, a1 = rhi < (int64_t)nv - 1 ? rhi : (int64_t)nv - 1;
            if (rk && a0 <= a1) { v0 = (uint64_t)a0; nv = (uint64_t)(a1 - a0 + 1); }
        }
        // Elements past the bound range read as zeros on Maxwell (vbuf_need): the conversion goes on to the last one the draw reads with the conversion of zero bytes
        uint64_t last, nt = nv; int lk = vstream_last(st, dw, di, &last);
        if (!lk && rk > 0 && stride && !S.stream[st].divisor && rhi >= 0) { last = (uint64_t)rhi; lk = 1; }
        if (lk && last + 1 > v0 + nv) nt = last + 1 - v0;
        for (int i = 0; i < 64 && !gpu; i++) if (g_vconv[i].serial == g_sub_serial && g_vconv[i].addr == addr && g_vconv[i].size == size && g_vconv[i].v0 == v0 && g_vconv[i].nv == nv && g_vconv[i].nt == nt && g_vconv[i].fmt == (uint32_t)f && g_vconv[i].off == off && g_vconv[i].stride == stride) gpu = g_vconv[i].gpu;
        if (!gpu && addr && nt && nt * 16 <= (64u << 20)) {
            vk_key kk = {addr, size, v0, nv, nt, (uint32_t)f, off, stride, 0};
            if ((gpu = vk_get(&kk, addr + off + v0 * stride, es))) { g_vc_whole += whole; vconv_note(f, rf->v[v].ct); }
        }
        if (!gpu && addr) {
            // 64 MiB, 4,194,304 vertices: at 4 MiB a longer range stayed unconverted (red line 90) and a stadium's 915,138-vertex stream of 16-bit integers read as floats drew stretched
            if (nt && nt * 16 <= (64u << 20)) {
                id<MTLBuffer> b; size_t o = arena_alloc((size_t)nt * 16, &b); float *d = (float *)((uint8_t *)b.contents + o);
                if (nv) vconv_fill(f, addr + off + v0 * stride, stride, nv, d);
                if (nt > nv) { static const uint8_t zeros[16]; vconv_fill(f, (uint64_t)(uintptr_t)zeros, 0, nt - nv, d + 4 * nv); }
                gpu = b.gpuAddress + o;
                g_vc_conv += nv; g_vc_whole += whole;
                int c = g_vconv_next++ % 64; g_vconv[c].addr = addr; g_vconv[c].size = size; g_vconv[c].v0 = v0; g_vconv[c].nv = nv; g_vconv[c].nt = nt; g_vconv[c].serial = g_sub_serial; g_vconv[c].fmt = (uint32_t)f; g_vconv[c].off = off; g_vconv[c].stride = stride; g_vconv[c].gpu = gpu;
                vconv_note(f, rf->v[v].ct);
            } else if (nt) RED_ONCE(90, "vertex attribute conversion: a range of %llu vertices exceeds the per-frame staging (format %#x)", (unsigned long long)nt, f);
        }
        if (gpu) enc_r_vbuf(en, (NSUInteger)slot, gpu - v0 * 16);   // vertex id v0 reads the first converted element
        slot++;
    }
    if (on_rep) { vs->vc_vgen = g_vattr_gen; vs->vc_tf = tfb; vs->vc_any = (uint8_t)any; }
}
static inline __attribute__((always_inline)) void vconv_bind(__unsafe_unretained id<MTL4RenderCommandEncoder> en, __unsafe_unretained NvShader *vs, int tf, const p_draw *dw, const p_draw_idx *di) {
    if (__builtin_expect(g_vconv_sub == g_sub_serial && pc_tp() == g_pc_rep_tp && vs->vc_vgen == g_vattr_gen && vs->vc_tf == (uint8_t)(tf != 0) && !vs->vc_any, 1)) return;
    vconv_bind_slow(en, vs, tf, dw, di);
}
static const uint8_t *g_pso_lmap; static id<MTLFunction> g_pso_fsfn; static pso_fz_desc g_pso_fz;
static nvn_hmap g_dss;
// Side-library loaders (typed_fn, at_fn, lo_fn, bc_fs_fn, bc_vs_fn, bf_fn) live in nvn_shader.m (Layer 2).
// NVN's alpha test (ColorStateSetAlphaTest and SetAlphaRef; Maxwell's fixed-function test of the alpha a pixel shader writes to colour 0, before blending): Metal has none.
// A pipeline drawn with an alpha function other than ALWAYS takes its fragment from the shader's side library <key>_bx (dmsh_alpha.py: <entry>_a runs the body and compares
// colour 0's alpha with the function and reference at fragment buffer DMSH_ALPHA_BUFFER), and its draws bind them there (at_bind). The function and the
// reference are data, not part of the pipeline: one pipeline serves every function, and a draw that changes the reference every frame (a dissolve) keeps it. As in OpenGL,
// there is no test when colour 0 goes to an integer target
static inline int atest_on(void) { return S.color.alpha_func && S.color.alpha_func != NVN_ALPHA_FUNC_ALWAYS; }
static uint32_t atest_key(NvShader *fs, const uint32_t cfmt[8], const uint8_t *lmap) {   // pso_key.atest; lmap: a merged pass's physical → logical targets
    if (!fs || !atest_on()) return 0;
    // Comparisons consume SPH output-0 alpha (word 18 bit 3), not an MSL float4's padding. As in Ryujinx EmitterContext.PrepareForReturn, NEVER is unconditional.
    if (S.color.alpha_func != NVN_ALPHA_FUNC_NEVER && fs->rf.omap_known && !(fs->rf.omap & 8)) return 0;
    for (int i = 0; i < 8; i++) if (cfmt[i] && (lmap ? lmap[i] : i) == 0 && pf_int_kind((MTLPixelFormat)cfmt[i])) return 0;
    if (!fs->has_alpha) { RED_ONCE(128, "shader %s draws with alpha function %u but has no alpha test entry point (its colour 0 has no float alpha): drawn without the test", fs->key, S.color.alpha_func); return 0; }
    return 1;
}
// The function and reference (dmsh_alpha.py dm_alpha_state) at fragment buffer DMSH_ALPHA_BUFFER: a copy in the frame arena per value and pass, since the pass's earlier draws
// still read the one before
static void at_bind(id<MTLCommandEncoder> en) {
    static uint64_t gpu, pass; static uint32_t last[2];
    uint32_t v[2] = {S.color.alpha_func, 0}; memcpy(&v[1], &S.alpha_ref, 4);
    if (!gpu || pass != g_pass.serial || memcmp(v, last, sizeof v)) {
        __strong id<MTLBuffer> b; size_t off = arena_alloc(sizeof v, &b); memcpy((uint8_t *)b.contents + off, v, sizeof v);
        gpu = b.gpuAddress + off; pass = g_pass.serial; memcpy(last, v, sizeof v);
    }
    enc_r_args((id<MTL4RenderCommandEncoder>)en, MTLRenderStageFragment, gpu, DMSH_ALPHA_BUFFER);
}
// NVIDIA's float blender takes a term whose weight is 0 as 0 whatever the colour ("zero times anything is zero": SET_BLEND_FLOAT_OPTION, method 0x670 of the 3D engine, which NVN's
// driver sets in its start-up command list, the word 0x80010670 in a game's sdk module); Apple's multiplies as IEEE does, so a NaN or Inf colour a game writes with a zero weight
// (Ocarina of Time's mist: NaN at alpha 0 under SRC_ALPHA) reaches the target and spreads from there. Metal has no such option, so a pixel shader zeroes a non-finite source colour
// itself where its weight is zero (dmsh_rewrite.py blend_zero), and which outputs have such a weight comes from here: DMSH_BLEND_ZERO_BITS bits per colour output, for a floating-point
// target that blends by a sum or difference with a source colour factor of SRC_ALPHA (1: zero where alpha is 0) or ONE_MINUS_SRC_ALPHA (2: where alpha is 1). A factor of ZERO needs
// nothing: Apple's blender leaves that term out, NaN or not (dm/gfx/tests/t_blend_zero.m measures each case). An output whose destination factor reads the
// source colour keeps 0: zeroing the source would also change that term, where NVIDIA keeps the NaN. With blending off, MIN / MAX (no weights) and every other factor the bits are 0
// and the shader returns its colour as it is. DM_NVN_BLEND_ZERO=0 gives 0 for every draw (Apple's blender as it is), for A/B runs
static uint32_t bz_word(const uint8_t *lm) { return bz_word_for(g_pass.cfmt, lm, S.color.blend_en, S.blend); }
static inline int lop_on(void);
static uint32_t rop_word(const uint8_t *lm) { return rop_word_for(g_pass.cfmt, lm, S.color.blend_en, S.blend, lop_on()); }   // lm as bz_word's
// The two words at fragment buffer DMSH_BLEND_BUFFER (zero, round), for every draw of a shader that reads them: a copy in the frame arena per value and pass, as at_bind.
// lm is the draw's map, the one its pipeline was made with (draw_ passes its copy: it clears g_pso_lmap once it has the pipeline)
static uint32_t g_bz_last[2];   // the words bz_bind bound last (t_blend_zero, t_rop_round)
static uint64_t g_bz_gpu, g_bz_pass, g_bz_sgen;
static __attribute__((noinline)) void bz_bind_slow(__unsafe_unretained id<MTLCommandEncoder> en, const uint8_t *lm) {
    uint32_t v[2] = {bz_word(lm), rop_word(lm)};
    if (!g_bz_gpu || g_bz_pass != g_pass.serial || memcmp(v, g_bz_last, sizeof v)) {
        __unsafe_unretained id<MTLBuffer> b; arena_at at = arena_take_u(16, &b); (void)b;
        memset(at.cpu, 0, 16); memcpy(at.cpu, v, sizeof v);
        g_bz_gpu = at.gpu; g_bz_pass = g_pass.serial; memcpy(g_bz_last, v, sizeof v);
        if (v[0]) { static uint64_t n; if (++n <= 3 || !(n & (n - 1))) MLOG("blend: a zero source weight on a floating-point target (outputs %#x): a non-finite colour is blended as 0 there, as NVIDIA's blender does (%llu passes or states so far)", v[0], (unsigned long long)n); }
    }
    g_bz_sgen = !lm ? g_mpso_sgen : 0;
    enc_r_args((id<MTL4RenderCommandEncoder>)en, MTLRenderStageFragment, g_bz_gpu, DMSH_BLEND_BUFFER);
}
static inline __attribute__((always_inline)) void bz_bind(__unsafe_unretained id<MTLCommandEncoder> en, const uint8_t *lm) {
    if (__builtin_expect(pc_tp() == g_pc_rep_tp && !lm && g_bz_gpu && g_bz_pass == g_pass.serial && g_bz_sgen == g_mpso_sgen, 1)) {
        enc_r_args((id<MTL4RenderCommandEncoder>)en, MTLRenderStageFragment, g_bz_gpu, DMSH_BLEND_BUFFER);
        return;
    }
    bz_bind_slow(en, lm);
}
// NVN's logic operations (ColorStateSetLogicOp: the bits a pixel shader writes combined with the target's, in place of blending; integer and normalized targets, as in OpenGL and Vulkan): Metal has none.
// A pipeline drawn with an operation other than COPY takes the typed-output entry point with its operation on (typed_fn), or in a shader without one fn's entry point from the shader's side library <key>_bx, instead
// (dmsh_logic.py: <entry>_l runs the body, reads each output's attachment and combines the two), and its draws bind the operation and the targets' channel masks at fragment buffer
// DMSH_LOGIC_BUFFER (lo_bind). Xenoblade Chronicles 2 ORs probe indices into its RG32Uint light probe lists; Skyward Sword HD ORs fog into the alpha of its RGBA8Unorm frame. A target
// with no bits to combine (floating point, sRGB, signed) keeps COPY, with a red line. The operation takes the place of blending (blending stays off in pso_desc), as both APIs define
static inline int lop_on(void) { return S.color.logic_op != NVN_LOGIC_OP_COPY; }
static int unorm_chan_masks(MTLPixelFormat f, uint32_t m[4]) {   // the bits each channel of a normalized colour format stores (alpha of a format without it: any, Metal drops the write); 0: not one
    uint32_t b = 0;
    switch (f) {
        case MTLPixelFormatR8Unorm: case MTLPixelFormatRG8Unorm: case MTLPixelFormatRGBA8Unorm: case MTLPixelFormatBGRA8Unorm: b = 0xffu; break;
        case MTLPixelFormatR16Unorm: case MTLPixelFormatRG16Unorm: case MTLPixelFormatRGBA16Unorm: b = 0xffffu; break;
        case MTLPixelFormatRGB10A2Unorm: m[0] = m[1] = m[2] = 0x3ffu; m[3] = 3u; return 1;
        case MTLPixelFormatB5G6R5Unorm: m[0] = m[2] = 0x1fu; m[1] = 0x3fu; m[3] = 0xffu; return 1;
        case MTLPixelFormatBGR5A1Unorm: m[0] = m[1] = m[2] = 0x1fu; m[3] = 1u; return 1;
        default: return 0;
    }
    for (int c = 0; c < 4; c++) m[c] = b;
    return 1;
}
static uint32_t lop_key(const pso_key *k, NvShader *fs, int merged) {   // pso_key.logic, after the formats and the alpha test are in k
    if (!fs || !lop_on()) return 0;
    int any = 0, norm = 0, other = 0;
    for (int i = 0; i < 8; i++) if (k->cfmt[i] && (!fs->rf.color_known || (fs->rf.color_mask >> i & 1)) && (k->chmask >> (4 * i) & 0xf)) {
        uint32_t bits[4]; any = 1;
        if (unorm_chan_masks((MTLPixelFormat)k->cfmt[i], bits)) norm = 1; else if (pf_int_kind((MTLPixelFormat)k->cfmt[i])) other = 1;
    }
    if (!any) return 0;   // no colour written (Xenoblade Chronicles 2's probe boxes mark stencil with the operation still set): nothing to combine
    if (merged) { RED_ONCE(134, "logic operation %u in a merged pass (shader %s): drawn with COPY", S.color.logic_op, fs->key); return 0; }
    int u = 0; if (fs->u_logic) for (int i = 0; i < 8; i++) u |= k->cfmt[i] && pf_int_kind((MTLPixelFormat)k->cfmt[i]) == 1;   // an unsigned target the typed-output entry point serves
    if (!u && (other || !norm)) { RED_ONCE(133, "shader %s draws with logic operation %u into a target with no bits to combine (floating point, sRGB, signed) or an integer target it has no entry point for: drawn with COPY", fs->key, S.color.logic_op); return 0; }
    if (k->atest && !(fs->u_logic && fs->u_alpha)) { RED_ONCE(142, "shader %s draws with logic operation %u and an alpha test, which no library combines: drawn with COPY", fs->key, S.color.logic_op); return 0; }   // the typed-output entry point holds both
    if (!fs->has_logic && !fs->u_logic) { RED_ONCE(135, "shader %s draws with logic operation %u but has no logic operation entry point: drawn with COPY", fs->key, S.color.logic_op); return 0; }
    return 1;
}
static void uint_chan_masks(MTLPixelFormat f, uint32_t m[4]) {   // the bits each channel of an unsigned integer format holds: the operation's result is cut to them, as the hardware writes them
    uint32_t b = f == MTLPixelFormatR8Uint || f == MTLPixelFormatRG8Uint || f == MTLPixelFormatRGBA8Uint ? 0xffu : f == MTLPixelFormatR16Uint || f == MTLPixelFormatRG16Uint || f == MTLPixelFormatRGBA16Uint ? 0xffffu : 0xffffffffu;
    for (int c = 0; c < 4; c++) m[c] = b;
    if (f == MTLPixelFormatRGB10A2Uint) { m[0] = m[1] = m[2] = 0x3ffu; m[3] = 3u; }
}
// The operation and the channel masks (dmsh_logic.py dm_logic_state) at fragment buffer DMSH_LOGIC_BUFFER: a copy in the frame arena per value and pass, as at_bind
static void lo_bind(id<MTLCommandEncoder> en) {
    static uint64_t gpu, pass; static uint32_t last[36];
    uint32_t v[36] = {S.color.logic_op};
    for (int i = 0; i < 8; i++) if (g_pass.cfmt[i]) {   // a target with neither keeps masks of zero: its float output passes through (dmsh_logic.py dm_logic_norm)
        MTLPixelFormat f = (MTLPixelFormat)g_pass.cfmt[i];
        if (pf_int_kind(f)) uint_chan_masks(f, &v[4 + 4 * i]); else unorm_chan_masks(f, &v[4 + 4 * i]);
    }
    if (!gpu || pass != g_pass.serial || memcmp(v, last, sizeof v)) {
        __strong id<MTLBuffer> b; size_t off = arena_alloc(sizeof v, &b); memcpy((uint8_t *)b.contents + off, v, sizeof v);
        gpu = b.gpuAddress + off; pass = g_pass.serial; memcpy(last, v, sizeof v);
    }
    enc_r_args((id<MTL4RenderCommandEncoder>)en, MTLRenderStageFragment, gpu, DMSH_LOGIC_BUFFER);
}
// Software polygon offset before depth clamp for depth-only / no-op-FS shadow passes (issue #4194, DM_NVN_BIAS_CLAMP=0|1|ab):
// Apple Silicon clamps depth before applying setDepthBias and drops slope-scale bias on clamped fragments. When active on a color-less pass
// with depth clamp and polygon offset enabled, draw with the VS's <key>_bd entry (exporting unclamped clip (z, w) at user(locn0)) and the shared
// host fragment shader (dm/gfx/msl/bias_clamp.metal: bc_fs_greater / bc_fs_less / bc_fs_any), zeroing hardware setDepthBias while keeping MTLDepthClipModeClamp.
static int bc_sw_mode(void) { static int m = -1; if (m < 0) m = sw_mode("DM_NVN_BIAS_CLAMP", 1); return m; }
static uint64_t g_bc_draws, g_bc_skipped_fs;
static void bc_bind(id<MTLCommandEncoder> en) {
    static uint64_t gpu, pass; static uint32_t last[8];
    float zn = S.has_vp ? S.dr[0] : 0.0f, zf = S.has_vp ? S.dr[1] : 1.0f;
    float r_fixed = 0.0f;
    if (g_pass.dfmt == (uint32_t)MTLPixelFormatDepth16Unorm) r_fixed = 1.0f / 65535.0f;
    else if (g_pass.nvn_dfmt == 0x33 || g_pass.nvn_dfmt == 0x35) r_fixed = 1.0f / 16777215.0f;
    float v[8] = { zn, zf - zn, zn < zf ? zn : zf, zn > zf ? zn : zf, S.po.units, S.po.factor, S.po.clamp, r_fixed };
    uint32_t vb[8]; memcpy(vb, v, sizeof vb);
    if (!gpu || pass != g_pass.serial || memcmp(vb, last, sizeof vb)) {
        __strong id<MTLBuffer> b; size_t off = arena_alloc(sizeof vb, &b); memcpy((uint8_t *)b.contents + off, vb, sizeof vb);
        gpu = b.gpuAddress + off; pass = g_pass.serial; memcpy(last, vb, sizeof vb);
    }
    enc_r_args((id<MTL4RenderCommandEncoder>)en, MTLRenderStageFragment, gpu, DMSH_BIAS_BUFFER);
}
typedef struct { uint64_t addr, size, pgen, sgen; uint8_t sparse; } sbx_slot_cache;
static sbx_slot_cache g_sbx_ubo_c[NVN_RESOURCE_STAGES][16], g_sbx_ssbo_c[NVN_RESOURCE_STAGES][16];
static inline int sbuf_sparse_slot_check(const p_bind_buf *u, sbx_slot_cache *c, uint64_t pgen, uint64_t sgen) {
    if (!u->addr || !u->size || (u->addr & 3) || u->size / 4 > INT32_MAX) return 0;
    if (c->addr == u->addr && c->size == u->size && c->pgen == pgen && c->sgen == sgen) return c->sparse;
    void *mb; uint64_t mo = 0, gpu = 0, blen = 0;
    int sp = 0;
    if (!(mtl_gpu_addr_len(u->addr, u->size, &mb, &mo, &gpu, &blen) && blen > mo && blen - mo >= u->size))
        sp = nvn_sparse_alias(u->addr, u->addr + u->size) != 0;
    c->addr = u->addr; c->size = u->size; c->pgen = pgen; c->sgen = sgen; c->sparse = (uint8_t)sp;
    return sp;
}
// Whether any sized storage/uniform binding on sh may need the sparse page-table fallback (sbuf_sparse).
// Fast path: returns 0 immediately when the shader has no sized bounded slots or no sparse virtual pool has ever been mapped.
static int sbuf_sparse_need_sh(NvShader *sh, int nvn_stage) {
    if (!sh || !sh->rf.sblen) return 0;
    uint16_t um = sh->rf.sbx_ubo_mask, sm = sh->rf.sbx_ssbo_mask;
    if (!(um | sm)) return 0;
    uint64_t sgen = nvn_sparse_gen_fast();
    if (!sgen) return 0;
    uint64_t pgen = pool_gen_cur();
    while (um) {
        int r = __builtin_ctz(um); um &= (uint16_t)(um - 1);
        if (sbuf_sparse_slot_check(&S.ubo[nvn_stage][r], &g_sbx_ubo_c[nvn_stage][r], pgen, sgen)) return 1;
    }
    while (sm) {
        int r = __builtin_ctz(sm); sm &= (uint16_t)(sm - 1);
        if (sbuf_sparse_slot_check(&S.ssbo[nvn_stage][r], &g_sbx_ssbo_c[nvn_stage][r], pgen, sgen)) return 1;
    }
    return 0;
}
// The host function-constant specialization a pipeline of key k is built with (fn_off): without border corrections when no bound sampler has a twin,
// exact per-output (dm_bz_fc, dm_rop_fc) words masked to fs's declared colour outputs when fs has dm_blend0 (pure function of (k, fs, merged) so prewarmed rows keep their keys and
// predictions never read g_pass.cfmt), without pool read marks when steady-state pools need none, and without the sized sparse storage fallback when every bounded storage/uniform binding
// fits in its direct Metal buffer
static int pool_mark_off(void);
// Early tests can count a discarded fragment or update its attachments before the discard.
// With only a read-only depth comparison and no observed query, its rejection is invisible to the game.
static int g_pso_pred;   // set while pso_predict_rest_ fills predicted keys (uses predicted dfmt instead of live R.rt.depth)
static inline int pso_early_read_only(NvShader *fs) {
    return fs && fs->early_read_only && (g_pso_pred || R.rt.depth) && S.ds.dt && !S.ds.dw && S.ds.df != NVN_DEPTH_FUNC_ALWAYS &&
        !S.ds.st && !(g_vis_counting && g_vis_need);
}
// Pipeline key: current state S + pass formats (normal pass; a merged pass additionally carries lmap / specialized function, filled in by pso_get)
static void pso_key_fill(pso_key *k, NvShader *vs, NvShader *fs, const uint32_t cfmt[8], uint32_t dfmt, uint32_t sfmt, uint32_t samples, int lmap) {
    memset(k, 0, sizeof *k);
    k->vs = (__bridge void *)vs; k->fs = (__bridge void *)fs;
    memcpy(k->cfmt, cfmt, sizeof k->cfmt); k->dfmt = dfmt; k->sfmt = sfmt; k->samples = samples;
    k->blend_en = S.color.blend_en; k->chmask = S.chmask.mask; k->a2c = S.ms.a2c;
    k->bias_clamp = g_pso_bc;
    k->icb = g_pso_icb;
    if (k->bias_clamp) {
        k->fs = NULL;
        k->atest = 0; k->logic = 0; k->early_read_only = 0;
        k->pool_mark_off = vs->rf.pool && !vs->rf.img_pool_rw && pool_mark_off();
        k->sparse = sbuf_sparse_need_sh(vs, vs->stage) ? 2 : 0;
        k->sb_checked = sb_checked_need(vs, NULL);
        k->gmem_wide = atomic_load_explicit(&g_gmem_need_radix, memory_order_relaxed) != 0;
        k->border = border_need(vs, vs->stage);
    } else {
        k->atest = atest_key(fs, cfmt, lmap ? g_pso_lmap : NULL);
        for (int i = 0; i < 8; i++) if (k->cfmt[i] || lmap) k->blend[i] = S.blend[i];
        k->logic = lop_key(k, fs, lmap);
        k->early_read_only = !lmap && dfmt && !k->a2c && !k->atest && !k->logic && pso_early_read_only(fs);
        k->pool_mark_off = ((vs && vs->rf.pool) || (fs && fs->rf.pool)) && !(vs && vs->rf.img_pool_rw) && !(fs && fs->rf.img_pool_rw) && pool_mark_off();
        k->sparse = sbuf_sparse_need_sh(vs, vs ? vs->stage : 0) || sbuf_sparse_need_sh(fs, 1) ? 2 : 0;
        k->sb_checked = sb_checked_need(vs, fs);
        k->gmem_wide = atomic_load_explicit(&g_gmem_need_radix, memory_order_relaxed) != 0;
        k->border = border_need(vs, vs->stage) || border_need(fs, 1);   // as prog_border, which the draw compares
    }
    const nvn_refl *rf = &vs->rf;
    for (int v = 0; v < rf->nv; v++) { int a = rf->v[v].nvn; if (a < 32 && a < S.nattr) { if (a < 16) k->attr[a] = S.attr[a]; else k->attr_hi[a - 16] = S.attr[a]; int st = S.attr[a].stream; if (st < 16) k->stream[st] = S.stream[st]; } }
    pso_key_norm(k, lmap);
}
static void pso_key_vbuf_bias(pso_key *key, uint32_t bias) {
    if (!bias) return;
    for (int a = 0; a < 32; a++) {
        va_st *attr = a < 16 ? &key->attr[a] : &key->attr_hi[a - 16];
        if (attr->fmt) attr->offset += vbuf_bias_of(bias, attr->stream);
    }
}
