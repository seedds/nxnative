// Unit tests for Wall #1 (T-360) pool_gpu optimizations:
// 1. DM_NVN_POOL_TRANS_INPLACE (0|1|ab): in-place pool_snap.trans / pool_snap.dead maintenance
//    with O(1) pos[] index map across !stale / !pools patches, retired textures, re-registrations,
//    gone/dead pools, stale transitions, and DM_AB phase flips.
// 2. DM_NVN_POOL_ENTRY_FAST (0|1|ab): pre-filtering pool_entry on r->tt1 == 0 by tex_reg_target vs dtt
//    (strictly preserving pool_bridge_pair + pool_seen_t across 2D, 2DArray, Cube, CubeArray, 3D, Buffer)
//    and stamp-deduplicating ids[] in pool_walk.
// 3. Default-OFF (=0) purity and silence (zero counters, no pos[] index allocated, no [pool_trans]/[pool_entry_fast] logs).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, msg) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

static uint64_t entry(id<MTLBuffer> b, int i) { return ((const uint64_t *)((const uint8_t *)b.contents + DMSH_POOL_HEAD))[i]; }
static uint64_t dummy(id<MTLBuffer> b) { return entry(b, (int)*(const uint32_t *)b.contents); }

static id<MTLBuffer> table_dpf(int dtt, int dpf) {
    mtl_sub_begin();
    __unsafe_unretained id<MTLBuffer> b = nil;
    os_unfair_lock_lock(&g_rmu); pool_gpu(0, dtt, dpf, 0, &b); os_unfair_lock_unlock(&g_rmu);
    id<MTLBuffer> held = b;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "submission completed");
    CHECK(!mtl_last_commit_error(), "submission has no GPU error");
    return held;
}
static id<MTLBuffer> table(int dtt) { return table_dpf(dtt, NVN_DPF_FLOAT); }

static pool_snap *find_snap(int dtt) {
    for (int k = 0; k < POOL_SNAPS; k++) {
        if (g_psnap[k].buf && !g_psnap[k].samp && g_psnap[k].dtt == dtt && g_psnap[k].dpf == NVN_DPF_FLOAT && !g_psnap[k].base)
            return &g_psnap[k];
    }
    return NULL;
}

static void read_mark(int i, int dtt) {
    pool_seen_gpu();
    atomic_fetch_or((_Atomic uint32_t *)g_seen_buf.contents + seen_sec(dtt) * POOL_SEEN_WORDS + i / 32, 1u << (i % 32));
}

static void fill_tex(const tex_t *t, uint8_t v) {
    int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    unsigned layers = t->d.target == NVN_TEXTURE_TARGET_2D_ARRAY || t->d.target == NVN_TEXTURE_TARGET_CUBEMAP_ARRAY ? t->d.depth
                    : t->d.target == NVN_TEXTURE_TARGET_CUBEMAP ? 6 : 1;
    unsigned z = t->d.target == NVN_TEXTURE_TARGET_3D ? t->d.depth : 1;
    size_t pitch = (size_t)((t->d.width + bw - 1) / bw) * bpb, rows = (t->d.height + bh - 1) / bh;
    uint8_t *lin = malloc(pitch * rows * z);
    if (!lin) abort();
    for (unsigned y = 0; y < layers; y++) {
        memset(lin, v + 4 * (int)y, pitch * rows * z);
        if (nvn_swizzle(&t->d, 0, y, lin, pitch, t->mem)) abort();
    }
    free(lin);
}

static void check_pool_ids_invariants(const pool_ids *l, const char *label) {
    if (l->n < 0) {
        CHECK(!l->v && !l->pos, label);
        return;
    }
    // Verify zero duplicates in v[0..n-1]
    int dup = 0;
    for (int i = 0; i < l->n && !dup; i++) {
        for (int j = i + 1; j < l->n; j++) {
            if (l->v[i] == l->v[j]) { dup = 1; break; }
        }
    }
    CHECK(!dup, label);
    if (l->pos) {
        int nonzero = 0;
        for (int id_ = 0; id_ < l->pos_cap; id_++) if (l->pos[id_]) nonzero++;
        CHECK(nonzero == l->n, "pos[] non-zero count equals l->n");
        for (int i = 0; i < l->n; i++) {
            int id_ = l->v[i];
            CHECK(id_ >= 0 && id_ < l->pos_cap && l->pos[id_] == (uint16_t)(i + 1), "pos[v[i]] == i + 1");
        }
    }
}

static int ids_contains(const pool_ids *l, int id_) {
    if (l->n <= 0) return 0;
    for (int i = 0; i < l->n; i++) if (l->v[i] == id_) return 1;
    return 0;
}

static void check_ids_set_eq(const pool_ids *l, const int *exp, int nexp, const char *msg) {
    int ok = (l->n == nexp);
    for (int i = 0; ok && i < nexp; i++) ok = ids_contains(l, exp[i]);
    CHECK(ok, msg);
    check_pool_ids_invariants(l, msg);
}

static tex_t make_tex(pool_t *p, size_t off, uint64_t serial, int target, uint32_t w, uint32_t h, uint32_t d, uint8_t fill_v) {
    tex_t t = {0};
    t.magic = MAGIC('T', 'E', 'X', 0);
    t.has_layout = (target != NVN_TEXTURE_TARGET_BUFFER);
    t.serial = serial;
    t.pool = p;
    t.off = off;
    t.mem = (uint8_t *)p->mem + off;
    t.d = (nvn_texdesc){
        .target = target,
        .format = target == NVN_TEXTURE_TARGET_BUFFER ? NVN_FORMAT_R32F : NVN_FORMAT_RGBA8,
        .width = w, .height = h, .depth = d, .levels = 1, .samples = 1,
    };
    nvn_tex_layout(&t.d, &t.L);
    if (target != NVN_TEXTURE_TARGET_BUFFER) fill_tex(&t, fill_v);
    else memset(t.mem, fill_v, 256);
    mtl_tex_init(&t);
    return t;
}

int main(void) { @autoreleasepool {
    mtl_init();
    const int trans_mode = pool_trans_inplace_mode();
    const int efast_mode = pool_entry_fast_mode();
    const int is_ab = (trans_mode >= 2 || efast_mode >= 2);
    mtl_set_frame(0);

    // Primary pool (live throughout) + secondary pool (finalized to exercise gone/dead)
    enum { SLOT = 1 << 16, N1 = 24, LEN1 = N1 * SLOT, LEN2 = 4 * SLOT };
    uint8_t *mem1 = mmap(NULL, LEN1, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    uint8_t *mem2 = mmap(NULL, LEN2, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem1 == MAP_FAILED || mem2 == MAP_FAILED) abort();
    pool_t p1 = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = mem1, .size = LEN1, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    pool_t p2 = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = mem2, .size = LEN2, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    mtl_pool_add(mem1, LEN1);
    mtl_pool_add(mem2, LEN2);

    // -------------------------------------------------------------------------
    // PART 1: pool_entry type pre-filtering (r->tt1 == 0) + pool_bridge_pair + pool_seen_t
    // -------------------------------------------------------------------------
    const int ID_2D      = 10;
    const int ID_2D_BR   = 11;   // 2D bridged into 2DArray via pool_seen_t
    const int ID_2DA     = 12;
    const int ID_3D      = 13;
    const int ID_CUBE    = 14;   // unviewed cubemap (base is 2DArray)
    const int ID_CUBEV   = 15;   // viewed cubemap (view is Cube)
    const int ID_CUBEA   = 16;   // cubemap array
    const int ID_BUF     = 17;   // buffer texture
    const int ID_RECT    = 18;   // rectangle (maps to 2D)
    const int ID_2D_BR0  = 19;   // 2D registered after 2D walk, bridged into 2DArray with tt1 == 0

    tex_t t_2d    = make_tex(&p1, 0 * SLOT, 980001, NVN_TEXTURE_TARGET_2D,            16, 16, 1,  0x21);
    tex_t t_2dbr  = make_tex(&p1, 1 * SLOT, 980002, NVN_TEXTURE_TARGET_2D,            16, 16, 1,  0x22);
    tex_t t_2da   = make_tex(&p1, 2 * SLOT, 980003, NVN_TEXTURE_TARGET_2D_ARRAY,      16, 16, 2,  0x23);
    tex_t t_3d    = make_tex(&p1, 3 * SLOT, 980004, NVN_TEXTURE_TARGET_3D,            16, 16, 2,  0x24);
    tex_t t_cube  = make_tex(&p1, 4 * SLOT, 980005, NVN_TEXTURE_TARGET_CUBEMAP,       16, 16, 6,  0x25);
    tex_t t_cubev = make_tex(&p1, 5 * SLOT, 980006, NVN_TEXTURE_TARGET_CUBEMAP,       16, 16, 6,  0x26);
    tex_t t_cubea = make_tex(&p1, 6 * SLOT, 980007, NVN_TEXTURE_TARGET_CUBEMAP_ARRAY, 16, 16, 12, 0x27);
    tex_t t_buf   = make_tex(&p1, 7 * SLOT, 980008, NVN_TEXTURE_TARGET_BUFFER,        32, 1,  1,  0x28);
    tex_t t_rect  = make_tex(&p1, 8 * SLOT, 980009, NVN_TEXTURE_TARGET_RECTANGLE,     16, 16, 1,  0x29);
    tex_t t_2dbr0 = make_tex(&p1, 16 * SLOT, 980010, NVN_TEXTURE_TARGET_2D,           16, 16, 1,  0x2a);

    view_t v_cube = {.set_target = 1, .target = NVN_TEXTURE_TARGET_CUBEMAP};

    mtl_reg_tex(ID_2D,    &t_2d,    NULL);
    mtl_reg_tex(ID_2D_BR, &t_2dbr,  NULL);
    mtl_reg_tex(ID_2DA,   &t_2da,   NULL);
    mtl_reg_tex(ID_3D,    &t_3d,    NULL);
    mtl_reg_tex(ID_CUBE,  &t_cube,  NULL);
    mtl_reg_tex(ID_CUBEV, &t_cubev, &v_cube);
    mtl_reg_tex(ID_CUBEA, &t_cubea, NULL);
    mtl_reg_tex(ID_BUF,   &t_buf,   NULL);
    mtl_reg_tex(ID_RECT,  &t_rect,  NULL);

    // Bridge marks: ID_2D_BR read through 2DArray, ID_CUBE read through Cube and 2D, ID_CUBEA read through CubeArray
    read_mark(ID_2D_BR, MTLTextureType2DArray);
    read_mark(ID_CUBE,  MTLTextureTypeCube);
    read_mark(ID_CUBE,  MTLTextureType2D);
    read_mark(ID_CUBEA, MTLTextureTypeCubeArray);

    // Ensure r->tt1 == 0 for all freshly registered IDs before walking 2D table
    for (int id_ = ID_2D; id_ <= ID_RECT; id_++) CHECK(g_treg[id_].tt1 == 0, "fresh reg starts with tt1 == 0");

    // Walk 2D table FIRST (while all non-2D textures still have tt1 == 0!)
    id<MTLBuffer> tab2d = table(MTLTextureType2D);
    CHECK(entry(tab2d, ID_2D)    != dummy(tab2d), "2D table holds 2D texture");
    CHECK(entry(tab2d, ID_2D_BR) != dummy(tab2d), "2D table holds 2D texture also bridged to 2DArray");
    CHECK(entry(tab2d, ID_RECT)  != dummy(tab2d), "2D table holds RECTANGLE texture");
    CHECK(entry(tab2d, ID_CUBE)  != dummy(tab2d), "2D table bridges seen CUBEMAP via pool_fit");
    CHECK(entry(tab2d, ID_2DA)   == dummy(tab2d), "2D table skips unseen 2DArray");
    CHECK(entry(tab2d, ID_3D)    == dummy(tab2d), "2D table skips 3D");
    CHECK(entry(tab2d, ID_CUBEV) == dummy(tab2d), "2D table skips unseen viewed CUBEMAP");
    CHECK(entry(tab2d, ID_CUBEA) == dummy(tab2d), "2D table skips unseen CUBEMAP_ARRAY");
    CHECK(entry(tab2d, ID_BUF)   == dummy(tab2d), "2D table skips BUFFER");

    if (efast_mode == 1) {
        // Under DM_NVN_POOL_ENTRY_FAST=1, pre-filtered textures were never resolved during the 2D walk!
        CHECK(g_treg[ID_2DA].tt1 == 0 && !g_treg[ID_2DA].view, "prefilt skipped unseen 2DArray without resolving view");
        CHECK(g_treg[ID_3D].tt1 == 0 && !g_treg[ID_3D].view,   "prefilt skipped 3D without resolving view");
        CHECK(g_treg[ID_CUBEV].tt1 == 0 && !g_treg[ID_CUBEV].view, "prefilt skipped unseen viewed Cube without resolving view");
        CHECK(g_treg[ID_BUF].tt1 == 0 && !g_treg[ID_BUF].view, "prefilt skipped Buffer without resolving view");
        CHECK(atomic_load(&g_pef_prefilt_skip) >= 5, "prefilt_skip counter recorded skips");
        CHECK(atomic_load(&g_pef_prefilt_bridge) >= 1, "prefilt_bridge counter recorded seen Cube->2D bridge");
    }

    // Register ID_2D_BR0 after the 2D walk so its tt1 is still 0 when the 2DArray table walks it
    mtl_reg_tex(ID_2D_BR0, &t_2dbr0, NULL);
    read_mark(ID_2D_BR0, MTLTextureType2DArray);
    CHECK(g_treg[ID_2D_BR0].tt1 == 0, "ID_2D_BR0 starts with tt1 == 0 before 2DArray walk");

    // Now walk 2DArray, Cube, CubeArray, 3D, and TextureBuffer tables — every type must populate identically
    id<MTLBuffer> tab2da = table(MTLTextureType2DArray);
    CHECK(entry(tab2da, ID_2DA)    != dummy(tab2da), "2DArray table holds 2DArray");
    CHECK(entry(tab2da, ID_2D_BR)  != dummy(tab2da), "2DArray table bridges seen 2D via pool_fit");
    CHECK(entry(tab2da, ID_2D_BR0) != dummy(tab2da), "2DArray table bridges seen 2D with tt1==0 via pool_fit");
    CHECK(entry(tab2da, ID_CUBE)   != dummy(tab2da), "2DArray table holds unviewed Cube directly");
    CHECK(entry(tab2da, ID_CUBEA)  != dummy(tab2da), "2DArray table holds unviewed CubeArray directly");
    CHECK(entry(tab2da, ID_2D)     == dummy(tab2da), "2DArray table skips unseen 2D");
    CHECK(entry(tab2da, ID_3D)     == dummy(tab2da), "2DArray table skips 3D");
    CHECK(entry(tab2da, ID_BUF)    == dummy(tab2da), "2DArray table skips Buffer");

    id<MTLBuffer> tabc = table(MTLTextureTypeCube);
    CHECK(entry(tabc, ID_CUBE)  != dummy(tabc), "Cube table bridges seen unviewed Cube");
    CHECK(entry(tabc, ID_CUBEV) != dummy(tabc), "Cube table holds viewed Cube directly");
    CHECK(entry(tabc, ID_2D)    == dummy(tabc), "Cube table skips 2D");
    CHECK(entry(tabc, ID_3D)    == dummy(tabc), "Cube table skips 3D");

    id<MTLBuffer> tabca = table(MTLTextureTypeCubeArray);
    CHECK(entry(tabca, ID_CUBEA) != dummy(tabca), "CubeArray table bridges seen CubeArray");
    CHECK(entry(tabca, ID_2D)    == dummy(tabca), "CubeArray table skips 2D");

    id<MTLBuffer> tab3d = table(MTLTextureType3D);
    CHECK(entry(tab3d, ID_3D)  != dummy(tab3d), "3D table holds 3D");
    CHECK(entry(tab3d, ID_2D)  == dummy(tab3d), "3D table skips 2D");
    CHECK(entry(tab3d, ID_BUF) == dummy(tab3d), "3D table skips Buffer");

    id<MTLBuffer> tabbuf = table(MTLTextureTypeTextureBuffer);
    CHECK(entry(tabbuf, ID_BUF) != dummy(tabbuf), "Buffer table holds Buffer");
    CHECK(entry(tabbuf, ID_2D)  == dummy(tabbuf), "Buffer table skips 2D");

    // -------------------------------------------------------------------------
    // PART 2: ids[] deduplication in pool_walk + self-note view_ser coherence
    // -------------------------------------------------------------------------
    tex_t t_dup_a = make_tex(&p1, 9 * SLOT,  980020, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x31);
    tex_t t_dup_b = make_tex(&p1, 10 * SLOT, 980021, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x32);
    tex_t t_dup_c = make_tex(&p1, 17 * SLOT, 980022, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x33);
    const int ID_DUP = 20, ID_DUP2 = 21;
    uint64_t dedup_before = atomic_load(&g_pef_dedup_drop);
    // Register ID_DUP and ID_DUP2 repeatedly (reg notes + serial notes on same IDs) before one pool_walk patch
    mtl_reg_tex(ID_DUP, &t_dup_a, NULL);
    mtl_reg_tex(ID_DUP, &t_dup_b, NULL);
    mtl_reg_tex(ID_DUP, &t_dup_a, NULL);
    mtl_reg_tex(ID_DUP, &t_dup_b, NULL);
    mtl_reg_tex(ID_DUP2, &t_dup_c, NULL);
    own_note(t_dup_b.serial);
    own_note(t_dup_b.serial);
    own_note(t_dup_c.serial);
    tab2d = table(MTLTextureType2D);
    CHECK(entry(tab2d, ID_DUP) != dummy(tab2d) && entry(tab2d, ID_DUP2) != dummy(tab2d), "deduped ID_DUP and ID_DUP2 resolve cleanly");
    os_unfair_lock_lock(&g_rmu);
    {
        uint64_t ep = treg_ep();
        CHECK(g_treg[ID_DUP].view_ser == ep && g_treg[ID_DUP2].view_ser == ep,
              "deduped freshly materialized textures keep view_ser == treg_ep() after pool_walk");
    }
    os_unfair_lock_unlock(&g_rmu);
    if (efast_mode == 1) {
        CHECK(atomic_load(&g_pef_dedup_drop) > dedup_before, "pool_walk stamp-dedup dropped duplicate IDs");
    }

    // -------------------------------------------------------------------------
    // PART 3: p->trans & p->dead in-place maintenance across normal updates,
    //         retired textures, re-registrations, gone, dead/pools, stale, and DM_AB flips
    // -------------------------------------------------------------------------
    const int ID_RET1 = 30;
    const int ID_RET2 = 31;
    const int ID_RET3 = 32;
    const int ID_LIVE = 33;
    const int ID_GONE = 34;   // in p2, will become gone
    const int ID_DEAD = 35;   // temporarily invalid pool magic -> dead -> revived via REG_POOL

    tex_t t_ret1 = make_tex(&p1, 11 * SLOT, 980030, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x41);
    tex_t t_ret2 = make_tex(&p1, 12 * SLOT, 980031, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x42);
    tex_t t_ret3 = make_tex(&p1, 13 * SLOT, 980032, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x43);
    tex_t t_live = make_tex(&p1, 14 * SLOT, 980033, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x44);
    tex_t t_repl = make_tex(&p1, 15 * SLOT, 980034, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x45);
    tex_t t_gone = make_tex(&p2, 0 * SLOT,  980035, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x46);

    mtl_reg_tex(ID_RET1, &t_ret1, NULL);
    mtl_reg_tex(ID_RET2, &t_ret2, NULL);
    mtl_reg_tex(ID_RET3, &t_ret3, NULL);
    mtl_reg_tex(ID_LIVE, &t_live, NULL);
    mtl_reg_tex(ID_GONE, &t_gone, NULL);

    // Initial walk: all live -> p->trans is empty
    tab2d = table(MTLTextureType2D);
    os_unfair_lock_lock(&g_rmu);
    pool_snap *ps2d = find_snap(MTLTextureType2D);
    CHECK(ps2d != NULL, "2D pool_snap exists");
    check_ids_set_eq(&ps2d->trans, NULL, 0, "no retired IDs yet -> p->trans empty");
    os_unfair_lock_unlock(&g_rmu);

    // Retire RET1, RET2, GONE (their textures stay in g_ghost so pool_entry resolves them with t == 2)
    mtl_tex_release(&t_ret1);
    mtl_tex_release(&t_ret2);
    mtl_tex_release(&t_gone);

    tab2d = table(MTLTextureType2D);
    CHECK(entry(tab2d, ID_RET1) != dummy(tab2d), "retired RET1 resolved through g_ghost");
    CHECK(entry(tab2d, ID_RET2) != dummy(tab2d), "retired RET2 resolved through g_ghost");
    CHECK(entry(tab2d, ID_GONE) != dummy(tab2d), "retired GONE resolved through g_ghost");
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    {
        int exp[] = {ID_RET1, ID_RET2, ID_GONE};
        check_ids_set_eq(&ps2d->trans, exp, 3, "p->trans tracks RET1, RET2, GONE");
        CHECK(ps2d->trans_gen == g_treg_trans_gen, "trans_gen armed");
    }
    os_unfair_lock_unlock(&g_rmu);

    // Normal !stale && !pools patch: touch ID_LIVE, verify p->trans kept in place with zero duplicates
    uint64_t pt_kept_before = atomic_load(&g_pt_trans_kept);
    mtl_reg_tex(ID_LIVE, &t_repl, NULL);
    tab2d = table(MTLTextureType2D);
    CHECK(entry(tab2d, ID_LIVE) != dummy(tab2d), "ID_LIVE updated in !stale patch");
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    {
        int exp[] = {ID_RET1, ID_RET2, ID_GONE};
        check_ids_set_eq(&ps2d->trans, exp, 3, "!stale patch preserves exact p->trans set");
        if (trans_mode == 1) CHECK(atomic_load(&g_pt_trans_kept) > pt_kept_before, "trans_kept incremented on !stale patch");
    }
    os_unfair_lock_unlock(&g_rmu);

    // Append another retired ID (RET3) in a !stale patch
    mtl_tex_release(&t_ret3);
    tab2d = table(MTLTextureType2D);
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    {
        int exp[] = {ID_RET1, ID_RET2, ID_GONE, ID_RET3};
        check_ids_set_eq(&ps2d->trans, exp, 4, "!stale patch appends newly retired RET3");
        if (trans_mode == 1) CHECK(ps2d->trans.pos != NULL, "in-place mode maintains pos[] index");
    }
    os_unfair_lock_unlock(&g_rmu);

    // Re-register RET1 with a LIVE texture -> RET1 must be removed from p->trans!
    mtl_reg_tex(ID_RET1, &t_live, NULL);
    tab2d = table(MTLTextureType2D);
    CHECK(entry(tab2d, ID_RET1) != dummy(tab2d), "re-registered live RET1 resolves");
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    {
        int exp[] = {ID_RET2, ID_GONE, ID_RET3};
        check_ids_set_eq(&ps2d->trans, exp, 3, "re-registering RET1 as live removes it from p->trans");
    }
    os_unfair_lock_unlock(&g_rmu);

    // Finalize p2 -> ID_GONE becomes gone -> must be removed from p->trans and table entry becomes dummy!
    p2.magic = 0;
    treg_finalize_pool(&p2, nil);
    mtl_pool_del(mem2);
    tab2d = table(MTLTextureType2D);
    CHECK(g_treg[ID_GONE].gone == 1, "treg_finalize_pool marked ID_GONE as gone");
    CHECK(entry(tab2d, ID_GONE) == dummy(tab2d), "gone texture becomes dummy in pool table");
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    {
        int exp[] = {ID_RET2, ID_RET3};
        check_ids_set_eq(&ps2d->trans, exp, 2, "gone ID_GONE removed from p->trans");
    }
    os_unfair_lock_unlock(&g_rmu);

    // Dead-storage ID (p->dead) -> kept across !pools patches, revived on REG_POOL
    pool_t p_dead = {.magic = 0, .mem = mem2, .size = LEN2, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    tex_t t_dead = make_tex(&p_dead, 1 * SLOT, 980036, NVN_TEXTURE_TARGET_2D, 16, 16, 1, 0x47);
    mtl_reg_tex(ID_DEAD, &t_dead, NULL);
    tab2d = table(MTLTextureType2D);
    CHECK(entry(tab2d, ID_DEAD) == dummy(tab2d), "dead-storage ID holds dummy");
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    {
        int exp_d[] = {ID_DEAD};
        check_ids_set_eq(&ps2d->dead, exp_d, 1, "p->dead records dead-storage ID");
    }
    os_unfair_lock_unlock(&g_rmu);

    // Another !pools patch keeps ID_DEAD in p->dead
    mtl_reg_tex(ID_LIVE, &t_live, NULL);
    tab2d = table(MTLTextureType2D);
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    {
        int exp_d[] = {ID_DEAD};
        check_ids_set_eq(&ps2d->dead, exp_d, 1, "!pools patch keeps ID_DEAD in p->dead");
    }
    os_unfair_lock_unlock(&g_rmu);

    // Revive p_dead pool -> mtl_pool_add emits REG_POOL -> pools=1 re-evaluates p->dead and resolves ID_DEAD!
    p_dead.magic = MAGIC('P', 'O', 'O', 'L');
    mtl_pool_add(mem2, LEN2);
    tab2d = table(MTLTextureType2D);
    CHECK(entry(tab2d, ID_DEAD) != dummy(tab2d), "REG_POOL revives ID_DEAD from p->dead");
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    check_ids_set_eq(&ps2d->dead, NULL, 0, "revived ID_DEAD cleared from p->dead");
    os_unfair_lock_unlock(&g_rmu);

    // Stale transition via treg_drop_transient_all(1) -> g_treg_trans_gen++ -> stale == 1 rebuilds p->trans
    os_unfair_lock_lock(&g_rmu);
    treg_drop_transient_all(1);
    os_unfair_lock_unlock(&g_rmu);
    tab2d = table(MTLTextureType2D);
    CHECK(entry(tab2d, ID_RET2) != dummy(tab2d), "stale patch re-resolves RET2");
    CHECK(entry(tab2d, ID_RET3) != dummy(tab2d), "stale patch re-resolves RET3");
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    {
        int exp[] = {ID_RET2, ID_RET3};
        check_ids_set_eq(&ps2d->trans, exp, 2, "stale patch preserves RET2 and RET3");
    }
    os_unfair_lock_unlock(&g_rmu);

    // -------------------------------------------------------------------------
    // PART 4: DM_AB phase flips (frames 0 -> 60 -> 120 -> 180 -> 300) + f300 counter hook
    // -------------------------------------------------------------------------
    const uint64_t frames[] = {60, 120, 180, 240, 300};
    for (int fi = 0; fi < 5; fi++) {
        mtl_set_frame(frames[fi]);
        // Alternate touching live & re-registering/emptying a temp slot across phase flips
        mtl_reg_tex(ID_LIVE, (fi & 1) ? &t_repl : &t_live, NULL);
        tab2d = table(MTLTextureType2D);
        CHECK(entry(tab2d, ID_LIVE) != dummy(tab2d), "phase-flip live entry valid");
        CHECK(entry(tab2d, ID_RET2) != dummy(tab2d), "phase-flip retired RET2 entry valid");
        CHECK(entry(tab2d, ID_RET3) != dummy(tab2d), "phase-flip retired RET3 entry valid");
        os_unfair_lock_lock(&g_rmu);
        ps2d = find_snap(MTLTextureType2D);
        int exp[] = {ID_RET2, ID_RET3};
        check_ids_set_eq(&ps2d->trans, exp, 2, "phase flip maintains exact p->trans set");
        if (!pool_trans_inplace_on()) {
            CHECK(ps2d->trans.pos == NULL && ps2d->dead.pos == NULL, "OFF phase frees pos[] cleanly");
        }
        os_unfair_lock_unlock(&g_rmu);
    }

    // Remove remaining retired IDs (RET2, RET3) -> p->trans becomes empty and trans_gen == 0
    mtl_reg_tex(ID_RET2, NULL, NULL);
    mtl_reg_tex(ID_RET3, NULL, NULL);
    tab2d = table(MTLTextureType2D);
    CHECK(entry(tab2d, ID_RET2) == dummy(tab2d) && entry(tab2d, ID_RET3) == dummy(tab2d), "cleared retired IDs become dummy");
    os_unfair_lock_lock(&g_rmu);
    ps2d = find_snap(MTLTextureType2D);
    check_ids_set_eq(&ps2d->trans, NULL, 0, "clearing all retired IDs empties p->trans");
    CHECK(ps2d->trans_gen == 0, "empty p->trans clears trans_gen to 0");
    os_unfair_lock_unlock(&g_rmu);

    // -------------------------------------------------------------------------
    // PART 5: Default-OFF (=0) purity checks
    // -------------------------------------------------------------------------
    if (trans_mode == 0) {
        CHECK(atomic_load(&g_pt_calls) == 0 && atomic_load(&g_pt_trans_kept) == 0 &&
              atomic_load(&g_pt_dead_kept) == 0 && atomic_load(&g_pt_add) == 0 &&
              atomic_load(&g_pt_del) == 0 && atomic_load(&g_pt_idx) == 0,
              "DM_NVN_POOL_TRANS_INPLACE=0 leaves all [pool_trans] counters at 0");
    }
    if (efast_mode == 0) {
        CHECK(atomic_load(&g_pef_prefilt_skip) == 0 && atomic_load(&g_pef_prefilt_bridge) == 0 &&
              atomic_load(&g_pef_dedup_drop) == 0 && atomic_load(&g_pef_ids_kept) == 0,
              "DM_NVN_POOL_ENTRY_FAST=0 leaves all [pool_entry_fast] counters at 0");
    }
    if (is_ab) {
        CHECK(atomic_load(&g_pt_calls) > 0 || trans_mode == 0, "AB mode exercised in-place trans path in ON phases");
    }

    // Cleanup
    for (int id_ = ID_2D; id_ <= ID_DEAD; id_++) mtl_reg_tex(id_, NULL, NULL);
    mtl_tex_release(&t_2d); mtl_tex_release(&t_2dbr); mtl_tex_release(&t_2da); mtl_tex_release(&t_3d);
    mtl_tex_release(&t_cube); mtl_tex_release(&t_cubev); mtl_tex_release(&t_cubea); mtl_tex_release(&t_buf);
    mtl_tex_release(&t_rect); mtl_tex_release(&t_2dbr0); mtl_tex_release(&t_dup_a); mtl_tex_release(&t_dup_b); mtl_tex_release(&t_dup_c);
    mtl_tex_release(&t_live); mtl_tex_release(&t_repl); mtl_tex_release(&t_dead);
    mtl_pool_del(mem1); mtl_pool_del(mem2); mtl_drain();
    munmap(mem1, LEN1); munmap(mem2, LEN2);

    fprintf(stderr, "t_pool_fast (trans=%d efast=%d): %d checks, %d failed\n", trans_mode, efast_mode, checks, failed);
    return failed ? 1 : 0;
} }
