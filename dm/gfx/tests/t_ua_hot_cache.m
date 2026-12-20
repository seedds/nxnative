// DM_NVN_UA_HOT_CACHE unit test: fuzzes ua_reg_idx (add/update/remove/empty-cell), ua_note_write_ex
// (format/size/compressible changes), ua_drop_pool/ua_drain_drops, and =ab toggles, asserting identical
// g_ua_hot bitmap and g_ua_bdirty contents with cache ON vs OFF.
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

typedef struct {
    uint64_t hot_mask;
    uint32_t bdirty_mask;
} snap_t;

static tex_t make_tex(const void *mem, const void *pool, uint32_t fmt, uint32_t w, uint32_t h, uint32_t flags) {
    tex_t t; memset(&t, 0, sizeof t);
    t.mem = (void *)mem; t.pool = (void *)pool;
    t.d.target = NVN_TEXTURE_TARGET_2D;
    t.d.format = fmt; t.d.width = w; t.d.height = h; t.d.depth = 1; t.d.levels = 1; t.d.samples = 0; t.d.flags = flags;
    return t;
}

static void reset_ua_state(void) {
    os_unfair_lock_lock(&g_ua_reg_lk);
    if (g_ua_reg.cap) {
        for (uint32_t i = 0; i < g_ua_reg.cap; i++) free(g_ua_reg.vals[i]);
        free(g_ua_reg.keys); free(g_ua_reg.vals);
        memset(&g_ua_reg, 0, sizeof g_ua_reg); g_ua_reg.klen = sizeof(const void *);
    }
    free(g_ua_pos.p); memset(&g_ua_pos, 0, sizeof g_ua_pos);
    g_nua_reg_ev = 0; g_ua_reg_ev_over = 0; g_ua_cell_gen_seq = 0;
    atomic_store(&g_ua_reg_gen, 0);
    os_unfair_lock_unlock(&g_ua_reg_lk);

    if (g_ua_wr.cap) {
        for (uint32_t i = 0; i < g_ua_wr.cap; i++) free(g_ua_wr.vals[i]);
        free(g_ua_wr.keys); free(g_ua_wr.vals);
        memset(&g_ua_wr, 0, sizeof g_ua_wr); g_ua_wr.klen = sizeof(const void *);
    }
    for (int i = 0; i < 64; i++) atomic_store(&g_ua_bits[i], 0);
    if (g_ua_hot) memset(g_ua_hot, 0, g_ua_hot_words * sizeof *g_ua_hot);
    g_ua_hot_n = 0; g_ua_reg_seen = 0; g_ua_gen = 0; g_nua_bdirty = 0;
    g_ua_hot_cache_lockless = g_ua_hot_cache_cell = g_ua_hot_cache_miss = 0;
}

static void run_fuzz(int mode, id<MTLTexture> dummy_mt, snap_t *out, int nsteps) {
    reset_ua_state();
    g_ua_hot_cache_mode = mode;

    const void *mems[4]  = {(const void *)0x100000, (const void *)0x200000, (const void *)0x300000, (const void *)0x400000};
    const void *pools[2] = {(const void *)0x1000,   (const void *)0x2000};
    const uint32_t fmts[4] = {NVN_FORMAT_RGBA8, NVN_FORMAT_R32UI, NVN_FORMAT_RGBA16F, NVN_FORMAT_RG16F};
    uint32_t rng = 0x13579bdfu;
    int reg_live[8] = {0};
    tex_t reg_tex[8];

    for (int step = 0; step < nsteps; step++) {
        if (mode == 2) atomic_store(&g_cur_frame, (uint64_t)(step * 3));
        rng = rng * 1664525u + 1013904223u;
        int op = (int)(rng % 10u);
        int mi = (int)((rng >> 4) & 3u);
        int tid = (int)((rng >> 6) & 7u);
        uint32_t fmt = fmts[(rng >> 9) & 3u];
        uint32_t w = (fmt == NVN_FORMAT_RGBA16F) ? 32u : 64u;
        uint32_t h = 64u;
        uint32_t flags = ((rng >> 11) & 1u) ? NVN_TEXTURE_FLAGS_COMPRESSIBLE : 0u;

        if (op < 3) {
            // Register / update tid at mems[mi]
            if (reg_live[tid]) ua_reg_idx(tid, &reg_tex[tid], 0);
            reg_tex[tid] = make_tex(mems[mi], pools[mi & 1], fmt, w, h, flags);
            ua_reg_idx(tid, &reg_tex[tid], 1);
            reg_live[tid] = 1;
        } else if (op == 3) {
            // Unregister tid (exercises empty-cell deletion)
            if (reg_live[tid]) { ua_reg_idx(tid, &reg_tex[tid], 0); reg_live[tid] = 0; }
        } else if (op == 4 && (step % 25) == 0) {
            // Pool drop + drain
            ua_drop_pool(pools[mi & 1]);
            ua_drain_drops();
        } else {
            // Writer write at mems[mi]
            tex_t wt = make_tex(mems[mi], pools[mi & 1], fmt, w, h, flags);
            ua_note_write_ex(&wt, dummy_mt, 0, 0, (uint64_t)step);
        }
        ua_hot_refresh();

        uint64_t hm = 0;
        for (int id = 0; id < 8; id++) if (ua_hot_test(id)) hm |= 1ull << id;
        uint32_t bm = 0;
        for (uint32_t i = 0; i < g_nua_bdirty; i++) {
            for (int m = 0; m < 4; m++) if (g_ua_bdirty[i] == mems[m]) bm |= 1u << m;
        }
        out[step].hot_mask = hm;
        out[step].bdirty_mask = bm;
        // Clear bdirty periodically like bindless sync does
        if ((step & 7) == 7) {
            for (uint32_t i = 0; i < g_nua_bdirty; i++) {
                ua_entry *e = nvn_hm_get(&g_ua_wr, &g_ua_bdirty[i]);
                if (e) e->bdirty = 0;
            }
            g_nua_bdirty = 0;
        }
    }
}

int main(void) { @autoreleasepool {
    mtl_init();
    if (!g_dev) { fprintf(stderr, "FAIL: no Metal device\n"); return 1; }
    g_sub_thread = pthread_self();
    atomic_store(&g_sub_thread_set, 1);

    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
    td.storageMode = MTLStorageModePrivate;
    id<MTLTexture> dummy_mt = [g_dev newTextureWithDescriptor:td];

    enum { NSTEPS = 300 };
    snap_t ref[NSTEPS], on[NSTEPS], ab[NSTEPS];
    run_fuzz(0, dummy_mt, ref, NSTEPS);
    run_fuzz(1, dummy_mt, on, NSTEPS);
    uint64_t ll = g_ua_hot_cache_lockless, ch = g_ua_hot_cache_cell, ms = g_ua_hot_cache_miss;
    CHECK("ON mode exercised lockless, cell, and miss paths", ll > 0 && ch > 0 && ms > 0);

    int diff_on = 0;
    for (int i = 0; i < NSTEPS; i++) {
        if (ref[i].hot_mask != on[i].hot_mask || ref[i].bdirty_mask != on[i].bdirty_mask) {
            fprintf(stderr, "ON mismatch step %d: hot %#llx vs %#llx, bdirty %#x vs %#x\n",
                    i, (unsigned long long)ref[i].hot_mask, (unsigned long long)on[i].hot_mask, ref[i].bdirty_mask, on[i].bdirty_mask);
            diff_on++; break;
        }
    }
    CHECK("ON mode matches OFF mode bit-for-bit across 300 fuzz steps", diff_on == 0);

    run_fuzz(2, dummy_mt, ab, NSTEPS);
    int diff_ab = 0;
    for (int i = 0; i < NSTEPS; i++) {
        if (ref[i].hot_mask != ab[i].hot_mask || ref[i].bdirty_mask != ab[i].bdirty_mask) {
            fprintf(stderr, "AB mismatch step %d: hot %#llx vs %#llx, bdirty %#x vs %#x\n",
                    i, (unsigned long long)ref[i].hot_mask, (unsigned long long)ab[i].hot_mask, ref[i].bdirty_mask, ab[i].bdirty_mask);
            diff_ab++; break;
        }
    }
    CHECK("AB mode matches OFF mode bit-for-bit across 300 fuzz steps", diff_ab == 0);

    printf("t_ua_hot_cache: %d checks, %d failed (lockless=%llu cell=%llu miss=%llu)\n",
           checks, failed, (unsigned long long)ll, (unsigned long long)ch, (unsigned long long)ms);
    return failed != 0;
} }
