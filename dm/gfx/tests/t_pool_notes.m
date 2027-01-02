// The tables of handles traced to no slot (pool_gpu) over noted changes: a pool added or removed records REG_POOL and no ID, so a table built before keeps its buffer when nothing
// it holds changed, takes again an ID whose storage came with a new pool, and the IDs of a finalized pool go to the dummy through notes of their own (treg_gone). A new submission
// takes again only the IDs whose entries were views of retired registrations, which went at the end of the last one, and a storage takeover builds nothing. A patch follows the
// walk's rules: past the budget an unread texture is not made (its entry is its stand-in, pool_stand), and a view the shader-read scan writes in place is taken again at the next submission. Each patched table holds
// what a table built whole holds.
// Ocarina of Time maps and unmaps virtual pool runs dozens of times a second and registers something between most of its draws; each of those walked its 33,025-entry texture table
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
uint64_t g_t0_ns;
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

enum { LEN = 1 << 20, IDS = 10 };
static uint64_t alias_taken(void) { os_unfair_lock_lock(&g_smu); uint64_t n = own_alias_stats_locked().taken; os_unfair_lock_unlock(&g_smu); return n; }   // shared textures a takeover evicted, in total
static uint8_t *pages(void) { uint8_t *m = mmap(NULL, LEN, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (m == MAP_FAILED) abort(); return m; }
static void *other_thread_note_fn(void *arg) { own_note(*(const uint64_t *)arg); return NULL; }
static void note_from_other_thread(uint64_t serial) { pthread_t th; pthread_create(&th, NULL, other_thread_note_fn, &serial); pthread_join(th, NULL); }
// The 2D float texture table at base 0, as a draw that reads it would ask for it
static id<MTLBuffer> table_current(void) {
    __unsafe_unretained id<MTLBuffer> b = nil;
    os_unfair_lock_lock(&g_rmu); pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &b); os_unfair_lock_unlock(&g_rmu);
    return b;
}
static id<MTLBuffer> table(void) {
    mtl_sub_begin();
    id<MTLBuffer> held = table_current();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the submission completed");
    return held;
}
static id<MTLBuffer> tbuf_table(void) {
    mtl_sub_begin();
    __unsafe_unretained id<MTLBuffer> b = nil;
    os_unfair_lock_lock(&g_rmu); pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_FLOAT, 0, &b); os_unfair_lock_unlock(&g_rmu);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the buffer-table submission completed");
    return b;
}
static uint32_t tbuf_lead_of(id<MTLBuffer> b, int i) {
    uint32_t off = *(const uint32_t *)(const void *)((const uint8_t *)b.contents + DMSH_POOL_BIAS);
    return ((const uint32_t *)(const void *)((const uint8_t *)b.contents + off))[i];
}
static pool_snap *snap(void) { for (int k = 0; k < POOL_SNAPS; k++) if (g_psnap[k].buf && !g_psnap[k].samp && g_psnap[k].dtt == MTLTextureType2D && g_psnap[k].dpf == NVN_DPF_FLOAT && !g_psnap[k].base) return &g_psnap[k]; return NULL; }
static uint64_t entry(id<MTLBuffer> b, int i) { return ((const uint64_t *)((const uint8_t *)b.contents + DMSH_POOL_HEAD))[i]; }
static uint64_t dummy_of(id<MTLBuffer> b) { return entry(b, (int)*(const uint32_t *)b.contents); }
static int lists(const pool_ids *l, int id_) { for (int i = 0; i < l->n; i++) if (l->v[i] == id_) return 1; return 0; }
// A patched table against the same table built whole (a bump the ring holds no note for) in the next submission, over the IDs the test registers. A retired registration's view is
// made again in each submission, so for its ID only whether it holds a texture can agree
static void same_as_whole(id<MTLBuffer> patched, const char *label) {
    uint64_t builds = g_stat_pool_builds; atomic_fetch_add(&g_reg_gen, 1);
    id<MTLBuffer> w = table();
    CHECK(g_stat_pool_builds == builds + 1, "a change without a note builds the table whole");
    int same = 1;
    for (int i = 0; i < IDS; i++) { int pd = entry(patched, i) == dummy_of(patched), wd = entry(w, i) == dummy_of(w);
        same &= pd == wd && (wd || g_treg[i].retired || entry(patched, i) == entry(w, i)); }
    CHECK(same, label);
}

void crash_install(void);
int main(void) { @autoreleasepool {
    crash_install();
    setenv("DM_NVN_RT_RECYCLE", "0", 1);   // textures with allocations of their own: one placed in a recycled heap is resident through its heap, whatever retires it
    mtl_init();
    uint8_t *ma = pages(), *mb = pages(), *mc = pages();
    // Pool A holds texture ID 1; pool B is a pool object whose storage the host does not map yet (a virtual pool before its first mapping): ID 2 there has no storage
    pool_t a = {0}, b = {0}; pool_builder_t pb = {.mem = ma, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&a, (const NVNmemoryPoolBuilder *)&pb), "pool A initialized");
    NVNtextureBuilder tb = {0}; NVNtexture t1 = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&a, 0);
    CHECK(h_nvnTextureInitialize(&t1, &tb), "texture on pool A initialized");
    b.magic = MAGIC('P', 'O', 'O', 'L'); b.mem = mb; b.size = LEN; b.flags = pb.flags;
    tex_t t2 = *(const tex_t *)&t1; t2.serial = nvn_new_serial(); t2.pool = &b; t2.mem = mb; mtl_tex_init(&t2);
    mtl_reg_tex(1, (const tex_t *)&t1, NULL); mtl_reg_tex(2, &t2, NULL);

    uint64_t builds = g_stat_pool_builds;
    id<MTLBuffer> b0 = table();
    CHECK(g_stat_pool_builds == builds + 1, "the first walk builds the table");
    CHECK(entry(b0, 1) != dummy_of(b0) && entry(b0, 2) == dummy_of(b0), "ID 1 holds its texture, ID 2 (no storage) the dummy");
    CHECK(snap() && lists(&snap()->dead, 2) && !lists(&snap()->dead, 1), "the table lists ID 2 as without storage");

    // A pool elsewhere: the table holds nothing it changes
    uint64_t kept = g_stat_pool_kept, pchg = g_stat_pool_pchg; mtl_pool_add(mc, LEN);
    id<MTLBuffer> b1 = table();
    CHECK(g_stat_pool_builds == builds + 1 && g_stat_pool_kept == kept + 1 && g_stat_pool_pchg == pchg + 1, "an unrelated pool keeps the table");
    CHECK(b1 == b0 && entry(b1, 2) == dummy_of(b1), "the same buffer, ID 2 still without storage");

    // ID 2's storage arrives: only it is taken again
    uint64_t patched = g_stat_pool_patched; mtl_pool_add(mb, LEN);
    id<MTLBuffer> b2 = table();
    CHECK(g_stat_pool_builds == builds + 1 && g_stat_pool_patched == patched + 1, "the pool that brings ID 2's storage patches the table");
    CHECK(b2 != b0 && entry(b2, 2) != dummy_of(b2) && entry(b2, 1) == entry(b0, 1), "ID 2 now holds its texture, ID 1 unchanged");
    CHECK(!lists(&snap()->dead, 2), "and leaves the list of IDs without storage");
    same_as_whole(b2, "the patched table holds what a table built whole does (pool added)");

    // Pool A finalized: ID 1 is marked gone with a note of its own, whatever else the Finalize changes
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&a);
    id<MTLBuffer> b3 = table();
    CHECK(g_treg[1].gone && entry(b3, 1) == dummy_of(b3), "the finalized pool's ID holds the dummy");
    CHECK(entry(b3, 2) == entry(b2, 2), "the other pool's ID is unchanged");

    // A bump the ring holds no note for still builds the table whole
    builds = g_stat_pool_builds; atomic_fetch_add(&g_reg_gen, 1);
    id<MTLBuffer> b4 = table();
    CHECK(g_stat_pool_builds == builds + 1 && entry(b4, 2) == entry(b3, 2), "a change without a note builds the table whole");

    // A retired registration: ID 3 names a CPU-written texture (a Metal texture of its own, which the sharing table does not hold) that the game has finalized. Its view lasts one
    // submission (treg_finish_submission), so the next submission takes ID 3 again instead of building the table whole
    NVNtexture t3 = {0}; h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&b, 65536);
    CHECK(h_nvnTextureInitialize(&t3, &tb), "texture on pool B initialized");
    uint8_t pixels[64]; for (int i = 0; i < 64; i++) pixels[i] = (uint8_t)(i + 32);
    NVNcopyRegion region = {0, 0, 0, 4, 4, 1}; h_nvnTextureWriteTexels(&t3, NULL, &region, pixels);
    mtl_reg_tex(3, (const tex_t *)&t3, NULL);
    id<MTLBuffer> b5 = table();
    CHECK(entry(b5, 3) != dummy_of(b5), "ID 3 holds its texture");
    // Run a replay between removal from the live serial table and retirement of the descriptor.
    tex_t *ending = (tex_t *)&t3;
    const uint64_t serial = ending->serial;
    os_unfair_lock_lock(&g_smu);
    int was_live = own_tex_end_locked(ending);
    os_unfair_lock_unlock(&g_smu);
    CHECK(was_live == 1, "the texture had a live owner before finalization");
    serial_del(serial);
    mtl_sub_begin();
    table_current();   // resolving the retired serial can itself publish a storage note
    id<MTLBuffer> in_between = table_current();
    CHECK(entry(in_between, 3) != dummy_of(in_between) && !lists(&snap()->trans, 3),
          "replay saw the descriptor as live before its views retired");
    uint64_t generation = atomic_load(&g_ser_gen);
    treg_retire_serial(serial);
    uint64_t retired_serial = 0;
    CHECK(own_note_at(generation + 1, &retired_serial) && retired_serial == serial,
          "retirement itself notifies later replays about the dropped view");
    id<MTLBuffer> b6 = table_current();
    CHECK(g_treg[3].retired && entry(b6, 3) != dummy_of(b6), "the finalized texture's ID still resolves in this submission");
    CHECK(snap()->trans_gen == g_treg_trans_gen && snap()->sub == 0 && snap()->trans.n == 0,
          "owner-held retired view arms trans_gen without crowding p->trans");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the submission completed");
    CHECK(g_treg[3].view != NULL, "its view stays cached while the ghost table still holds the texture");
    builds = g_stat_pool_builds; uint64_t schg = g_stat_pool_schg;
    id<MTLBuffer> b7 = table();
    CHECK(g_stat_pool_builds == builds && g_stat_pool_schg == schg, "a plain next submission does not re-walk owner-held retired IDs");
    CHECK(entry(b7, 3) != dummy_of(b7) && entry(b7, 2) == entry(b6, 2), "ID 3 keeps resolving, ID 2 unchanged");
    same_as_whole(b7, "the table holds what a table built whole does (retired ID)");
    h_nvnTextureFinalize(&t3);

    // A storage takeover: ID 4 names a finalized texture that resolves to a shared one (a pool the CPU cannot reach). When a texture of another description takes its storage,
    // the takeover drops the evicted texture's ghost serial entry with own_note(serial), so ser_sync drops ONLY ID 4's view (keeping unrelated retired ID 3's view cached!) and
    // the next submission patches ID 4 to dummy without rebuilding the table
    uint8_t *md = pages(); pool_t dpool = {0}; pool_builder_t pd = {.mem = md, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&dpool, (const NVNmemoryPoolBuilder *)&pd), "pool D initialized");
    NVNtexture t4 = {0}; h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&dpool, 0);
    CHECK(h_nvnTextureInitialize(&t4, &tb), "texture 4 initialized");
    mtl_reg_tex(4, (const tex_t *)&t4, NULL);
    table(); h_nvnTextureFinalize(&t4);
    id<MTLBuffer> b9 = table();
    CHECK(g_treg[4].retired && entry(b9, 4) != dummy_of(b9), "the finalized texture's ID resolves to the shared texture");
    CHECK(g_treg[4].view && snap()->trans_gen == g_treg_trans_gen && snap()->trans.n == 0,
          "its view stays cached while no takeover happened, guarded by trans_gen without crowding p->trans");
    builds = g_stat_pool_builds; schg = g_stat_pool_schg;
    id<MTLBuffer> b9b = table();
    CHECK(g_stat_pool_builds == builds && g_stat_pool_schg == schg && entry(b9b, 4) == entry(b9, 4), "another plain submission does not re-walk owner-held retired ID 4");
    atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); mtl_sub_begin(); mtl_wait(mtl_sub_commit(), 5000000000ull);   // until the sharing table no longer spares the entry
    NVNtexture t5 = {0}; h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_R32F); h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&dpool, 0);
    CHECK(h_nvnTextureInitialize(&t5, &tb), "texture 5 over the same storage initialized");
    mtl_reg_tex(5, (const tex_t *)&t5, NULL);
    builds = g_stat_pool_builds; uint64_t taken = alias_taken(), ep = g_treg_ep, tgen = g_treg_trans_gen;
    id<MTLBuffer> b10 = table();
    CHECK(alias_taken() > taken, "texture 5 took the storage over");
    CHECK(g_stat_pool_builds == builds && entry(b10, 5) != dummy_of(b10) && entry(b10, 4) == entry(b9, 4), "the takeover builds no table, and ID 4 keeps its entry in that submission");
    CHECK(g_treg_ep == ep && g_treg_trans_gen == tgen, "nor bumps g_treg_ep or invalidates unrelated retired views");
    CHECK(!g_treg[4].view && g_treg[3].view != NULL, "ID 4's view went via its serial note at submission end, while unrelated retired ID 3 kept its view");
    id<MTLBuffer> b11 = table();
    CHECK(g_stat_pool_builds == builds && entry(b11, 4) == dummy_of(b11) && entry(b11, 5) != dummy_of(b11) && entry(b11, 3) != dummy_of(b11),
          "the next submission patches ID 4 to dummy without building the table or disturbing ID 3");
    same_as_whole(b11, "the patched table holds what a table built whole does (takeover)");

    // Past the budget: a texture registered since the walk that no shader has read is not made, as in a walk (its entry is its stand-in, or the dummy with DM_NVN_POOL_STANDIN=0), and the table is patched rather than built whole. ID 6 names a
    // texture the game finalized before anything made it. Once a shader reads ID 6, the scan of the read bitmap makes it whatever the budget and forks the table via copy-on-write:
    // a view of a retired registration, which the table lists
    mtl_reg_tex(3, NULL, NULL); mtl_reg_tex(4, NULL, NULL); table(); table();   // no retired IDs left: the table lists none
    CHECK(snap()->sub == 0 && snap()->trans.n == 0, "a table without views of retired registrations");
    id<MTLBuffer> hog = [g_dev newBufferWithLength:pool_budget() + (1u << 20) options:MTLResourceStorageModePrivate];
    CHECK(hog && pool_budget_full(), "over the budget");
    NVNtexture t6 = {0}; h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&b, 131072);
    CHECK(h_nvnTextureInitialize(&t6, &tb), "texture 6 initialized");
    mtl_reg_tex(6, (const tex_t *)&t6, NULL);
    builds = g_stat_pool_builds; patched = g_stat_pool_patched; kept = g_stat_pool_kept;
    id<MTLBuffer> b12 = table();
    CHECK(g_stat_pool_builds == builds && g_stat_pool_patched + g_stat_pool_kept > patched + kept, "a registration past the budget patches the table");
    #define LEFT_OUT(buf, i) (!g_treg[i].view && (stand_on() ? g_treg[i].stand && entry(buf, i) == g_treg[i].stand_rid : entry(buf, i) == dummy_of(buf)))   // not the texture: its stand-in
    CHECK(LEFT_OUT(b12, 6) && snap()->left > 0 && !snap()->left_req, "the unread texture is left out");
    h_nvnTextureFinalize(&t6); table();
    CHECK(g_treg[6].retired && !tex_get(((const tex_t *)&t6)->serial) && LEFT_OUT(snap()->buf, 6), "finalized, it is still left out: nothing made it");
    id<MTLBuffer> b12b = snap()->buf; uint64_t b12b_e6 = entry(b12b, 6);
    ((uint32_t *)g_seen_buf.contents)[6 / 32] |= 1u << (6 % 32);
    mtl_sub_begin(); os_unfair_lock_lock(&g_rmu); pool_seen_scan();
    pool_snap *s = snap(); id<MTLBuffer> b13 = s->buf;
    CHECK(b13 != b12b && entry(b12b, 6) == b12b_e6 && entry(b13, 6) != dummy_of(b13), "a read updates the table via copy-on-write past the budget without mutating the prior buffer");
    CHECK(s->trans_gen == g_treg_trans_gen && s->sub == 0 && s->trans.n == 0,
          "owner-held retired view from pool_seen_scan arms trans_gen without crowding p->trans");
    os_unfair_lock_unlock(&g_rmu); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the submission completed");
    CHECK(g_treg[6].view != NULL, "the owner-held retired view stays cached without a takeover");
    builds = g_stat_pool_builds;
    id<MTLBuffer> b14 = table();
    CHECK(g_stat_pool_builds == builds && entry(b14, 6) != dummy_of(b14), "the next submission keeps ID 6 without building the table");
    hog = nil; mtl_reg_tex(6, NULL, NULL); atomic_fetch_add(&g_cur_frame, 1); table();   // clear the over-budget walk's p->left before the next subtest

    // A live sRGB / linear twin: ID 8's serial resolves to a view of the shared texture that ID 7, finalized since, made (srgb_twins in tex_mtl_). The view's entry counts as
    // holding that texture (count_add), so a texture of another description over the storage does not take it while ID 8 is live: with the view alone counted it went, the
    // takeover's note named no ID of the twin, and the tables kept naming a view whose parent had left the sharing table and then the residency set (GitHub issue #2125).
    // The walk after the twin's first resolution takes that resolution's note, so nothing but the takeover could send ID 8 anywhere
    uint8_t *me = pages(); pool_t epool = {0}; pool_builder_t pe = {.mem = me, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&epool, (const NVNmemoryPoolBuilder *)&pe), "pool E initialized");
    NVNtexture t7 = {0}, t8 = {0}, t9 = {0}, t10 = {0};
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&epool, 0);
    CHECK(h_nvnTextureInitialize(&t7, &tb), "texture 7 initialized");
    mtl_reg_tex(7, (const tex_t *)&t7, NULL); table();
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8_SRGB);
    CHECK(h_nvnTextureInitialize(&t8, &tb), "texture 8, its sRGB twin over the same storage, initialized");
    mtl_reg_tex(8, (const tex_t *)&t8, NULL);
    id<MTLBuffer> b15 = table();
    uint64_t s8 = ((const tex_t *)&t8)->serial;
    id<MTLTexture> v8 = serial_get(s8);
    id<MTLTexture> base8 = v8.parentTexture;
    CHECK(v8 && base8 && entry(b15, 8) != dummy_of(b15), "ID 8's serial resolves to a view of the shared texture");
    table();
    mtl_reg_tex(7, NULL, NULL); h_nvnTextureFinalize(&t7);
    atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); mtl_sub_begin(); mtl_wait(mtl_sub_commit(), 5000000000ull);   // until the sharing table no longer spares the entry
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_R32F);
    CHECK(h_nvnTextureInitialize(&t9, &tb), "texture 9 over the same storage initialized");
    mtl_reg_tex(9, (const tex_t *)&t9, NULL);
    builds = g_stat_pool_builds; taken = alias_taken(); ep = g_treg_ep;
    id<MTLBuffer> b16 = table();
    os_unfair_lock_lock(&g_smu); id<MTLTexture> now8 = (__bridge id)own_live_ref_locked(s8); int base_shared = own_shared_locked(base8), base_held = serial_table_holds((__bridge void *)base8); os_unfair_lock_unlock(&g_smu);
    CHECK(base_held && alias_taken() == taken && base_shared, "the twin's entry holds its view's parent, and texture 9 over the same storage leaves it shared");
    CHECK(now8 == v8 && g_treg_ep == ep, "ID 8's serial keeps its view, and no ID went down the slow path");
    CHECK(g_stat_pool_builds == builds && entry(b16, 8) == entry(b15, 8) && entry(b16, 9) != dummy_of(b16), "no table is built: the patch keeps ID 8's view and gives ID 9 its texture");
    same_as_whole(b16, "the patched table holds what a table built whole does (a texture over a live twin's base)");
    atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); mtl_sub_begin(); mtl_wait(mtl_sub_commit(), 5000000000ull);
    defer_drain();
    os_unfair_lock_lock(&g_res_mu); int base_res = [g_res_objects containsObject:base8]; os_unfair_lock_unlock(&g_res_mu);
    id<MTLBuffer> b17 = table();
    CHECK(!base8.heap && base_res && entry(b17, 8) == entry(b15, 8), "submissions later the table still names the view, and its parent, an allocation of its own, is resident");
    // The twin finalized and unregistered: nothing holds the base, and the next texture of another description over the storage takes it
    mtl_reg_tex(8, NULL, NULL); h_nvnTextureFinalize(&t8);
    atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); mtl_sub_begin(); mtl_wait(mtl_sub_commit(), 5000000000ull);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RG16F);
    CHECK(h_nvnTextureInitialize(&t10, &tb), "texture 10 over the same storage initialized");
    mtl_reg_tex(7, (const tex_t *)&t10, NULL);
    builds = g_stat_pool_builds; taken = alias_taken(); ep = g_treg_ep;
    id<MTLBuffer> b18 = table();
    os_unfair_lock_lock(&g_smu); base_shared = own_shared_locked(base8); base_held = serial_table_holds((__bridge void *)base8); os_unfair_lock_unlock(&g_smu);
    CHECK(!base_held && alias_taken() > taken && !base_shared, "with the twin finalized, texture 10 took the storage over and evicted the base");
    CHECK(g_stat_pool_builds == builds && g_treg_ep == ep && entry(b18, 8) == dummy_of(b18) && entry(b18, 7) != dummy_of(b18) && entry(b18, 9) != dummy_of(b18),
          "no table is built and no ID went down the slow path: the takeover's note names no ID");
    same_as_whole(b18, "the patched table holds what a table built whole does (a finalized twin's base taken over)");

    // More than 64 serial notes between syncs stay within SER_LOG (4096) instead of overflowing into a full epoch reset; own_epoch() and >SER_LOG notes still bump g_treg_ep
    ep = g_treg_ep;
    for (int i = 0; i < 100; i++) own_note(9000000ull + (uint64_t)i);
    os_unfair_lock_lock(&g_rmu); uint64_t ep_after = treg_ep(); os_unfair_lock_unlock(&g_rmu);
    CHECK(ep_after == ep, "100 serial notes between syncs do not bump g_treg_ep");
    own_epoch();
    os_unfair_lock_lock(&g_rmu); ep_after = treg_ep(); os_unfair_lock_unlock(&g_rmu);
    CHECK(ep_after == ep + 1, "own_epoch() bumps g_treg_ep through SER_LOG");
    ep = ep_after;
    for (int i = 0; i < SER_LOG + 1; i++) own_note(9100000ull + (uint64_t)i);
    os_unfair_lock_lock(&g_rmu); ep_after = treg_ep(); os_unfair_lock_unlock(&g_rmu);
    CHECK(ep_after == ep + 1, "more than SER_LOG notes between syncs fall back to a g_treg_ep bump");

    // A whole pool_walk rebuild (g_pool_walk = 1) must not refresh ghost_used on an idle finalized texture: otherwise own_epoch() / whole rebuilds prevent own_ghost_trim from evicting it.
    NVNtexture tw = {0}; h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&epool, 65536);
    CHECK(h_nvnTextureInitialize(&tw, &tb), "texture W initialized");
    uint64_t sw = ((const tex_t *)&tw)->serial;
    mtl_reg_tex(8, (const tex_t *)&tw, NULL);
    table();
    h_nvnTextureFinalize(&tw);
    table();
    CHECK(g_treg[8].retired && own_peek_ref(sw) != NULL, "finalized texture W is in g_ghost");
    atomic_fetch_add(&g_cur_frame, 1);
    for (uint64_t i = 0; i < NGHOST; i++) tex_put(9200000ull + i, [NSObject new]);
    atomic_fetch_add(&g_cur_frame, GHOST_IDLE - 1);
    own_epoch();   // forces ser_sync to drop retired views and pool_walk to rebuild whole
    builds = g_stat_pool_builds;
    id<MTLBuffer> b19 = table();
    CHECK(g_stat_pool_builds == builds + 1 && entry(b19, 8) != dummy_of(b19), "own_epoch() forces a whole pool_walk that still resolves retired ID 8");
    CHECK(own_peek_ref(sw) == NULL, "the whole pool_walk did not refresh ghost_used on idle texture W, so commit trimmed it");
    mtl_reg_tex(8, NULL, NULL);

    // Retired buffer textures: kept in g_alias without g_ghost entries, spared by overlapping buffer takeovers while registered (own_treg_hold),
    // reclaimed once their g_treg slot is overwritten without bumping g_treg_ep, evicted with own_epoch() if a non-buffer texture takes over their storage,
    // and incrementally patched (entries + leads[]) in TextureBuffer pool tables.
    {
        NVNtextureBuilder bb = {0}; h_nvnTextureBuilderSetDefaults(&bb);
        h_nvnTextureBuilderSetTarget(&bb, NVN_TEXTURE_TARGET_BUFFER);
        h_nvnTextureBuilderSetFormat(&bb, NVN_FORMAT_R32F);
        h_nvnTextureBuilderSetWidth(&bb, 64);
        h_nvnTextureBuilderSetHeight(&bb, 1);
        h_nvnTextureBuilderSetStorage(&bb, (NVNmemoryPool *)&epool, 0x20000);
        NVNtexture bt1 = {0}, bt2 = {0}, bt3 = {0}, bt4 = {0};
        CHECK(h_nvnTextureInitialize(&bt1, &bb), "buffer texture 1 initialized");
        uint64_t sb1 = ((const tex_t *)&bt1)->serial;
        mtl_reg_tex(8, (const tex_t *)&bt1, NULL);
        h_nvnTextureFinalize(&bt1);   // retired before first resolution
        id<MTLBuffer> tb0 = tbuf_table();
        id<MTLTexture> bm1 = (__bridge id<MTLTexture>)g_treg[8].view;
        CHECK(bm1 && g_treg[8].retired && own_peek_ref(sb1) == NULL, "retired buffer texture resolves through g_alias without entering g_ghost");
        CHECK(entry(tb0, 8) != dummy_of(tb0) && tbuf_lead_of(tb0, 8) == 0, "buffer pool table holds ID 8 with lead 0");

        // Unrelated 2D registration keeps the TextureBuffer table without rebuilding
        builds = g_stat_pool_builds; kept = g_stat_pool_kept;
        mtl_reg_tex(7, (const tex_t *)&t9, NULL);
        id<MTLBuffer> tb1 = tbuf_table();
        CHECK(tb1 == tb0 && g_stat_pool_builds == builds && g_stat_pool_kept == kept + 1, "unrelated 2D registration keeps the buffer pool table");

        // Overlapping buffer texture at an unaligned offset (+4 bytes -> lead 1) after ALIAS_IDLE: spares registered ID 8 and patches the table + leads[]
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "idle commit");
        h_nvnTextureBuilderSetStorage(&bb, (NVNmemoryPool *)&epool, 0x20004);
        CHECK(h_nvnTextureInitialize(&bt2, &bb), "overlapping buffer texture 2 initialized");
        mtl_reg_tex(9, (const tex_t *)&bt2, NULL);
        h_nvnTextureFinalize(&bt2);
        builds = g_stat_pool_builds; patched = g_stat_pool_patched; taken = alias_taken(); ep = g_treg_ep;
        id<MTLBuffer> tb2 = tbuf_table();
        os_unfair_lock_lock(&g_smu); int bm1_shared = own_shared_locked(bm1); os_unfair_lock_unlock(&g_smu);
        CHECK(bm1_shared && alias_taken() == taken && g_treg_ep == ep, "overlapping buffer texture spares still-registered retired buffer texture");
        CHECK(g_stat_pool_builds == builds && g_stat_pool_patched == patched + 1, "buffer pool table patches incrementally instead of rebuilding whole");
        CHECK(entry(tb2, 8) == entry(tb0, 8) && entry(tb2, 9) != dummy_of(tb2) && tbuf_lead_of(tb2, 8) == 0 && tbuf_lead_of(tb2, 9) == 1,
              "patched buffer pool table preserves ID 8 and writes ID 9 with unaligned lead 1");
        // Verify patched TextureBuffer table (entries + leads[]) matches a whole rebuild
        uint64_t bwhole = g_stat_pool_builds; atomic_fetch_add(&g_reg_gen, 1);
        id<MTLBuffer> tbw = tbuf_table();
        CHECK(g_stat_pool_builds == bwhole + 1 && entry(tb2, 8) == entry(tbw, 8) && entry(tb2, 9) == entry(tbw, 9) &&
              tbuf_lead_of(tb2, 8) == tbuf_lead_of(tbw, 8) && tbuf_lead_of(tb2, 9) == tbuf_lead_of(tbw, 9),
              "patched buffer pool table matches a whole rebuild (entries and leads)");

        // Overwrite ID 8's slot (releasing own_treg_hold on bm1): an overlapping buffer texture after ALIAS_IDLE reclaims dead bm1 without bumping g_treg_ep
        mtl_reg_tex(8, NULL, NULL);
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "idle commit after unregister");
        h_nvnTextureBuilderSetStorage(&bb, (NVNmemoryPool *)&epool, 0x20008);
        CHECK(h_nvnTextureInitialize(&bt3, &bb), "overlapping buffer texture 3 initialized");
        mtl_reg_tex(8, (const tex_t *)&bt3, NULL);
        h_nvnTextureFinalize(&bt3);
        builds = g_stat_pool_builds; taken = alias_taken(); ep = g_treg_ep;
        id<MTLBuffer> tb3 = tbuf_table();
        os_unfair_lock_lock(&g_smu); bm1_shared = own_shared_locked(bm1); os_unfair_lock_unlock(&g_smu);
        CHECK(!bm1_shared && alias_taken() > taken && g_treg_ep == ep && g_stat_pool_builds == builds,
              "unregistered dead buffer texture is reclaimed by buffer takeover without an epoch reset or full rebuild");
        CHECK(entry(tb3, 8) != dummy_of(tb3) && tbuf_lead_of(tb3, 8) == 2 && entry(tb3, 9) == entry(tb2, 9),
              "buffer pool table patches ID 8 (lead 2) while keeping registered ID 9");

        // A non-buffer 2D texture overlapping registered retired ID 9 after ALIAS_IDLE DOES evict it and bumps g_treg_ep (own_epoch)
        id<MTLTexture> bm2 = (__bridge id<MTLTexture>)g_treg[9].view;
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "idle commit before 2D takeover");
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&epool, 0x20000);
        CHECK(h_nvnTextureInitialize(&bt4, &tb), "overlapping 2D texture initialized");
        mtl_reg_tex(7, (const tex_t *)&bt4, NULL);
        ep = g_treg_ep;
        table();   // materializes bt4 -> alias_take_over evicts bm2 and emits own_epoch()
        os_unfair_lock_lock(&g_smu); int bm2_shared = own_shared_locked(bm2); os_unfair_lock_unlock(&g_smu);
        CHECK(!bm2_shared && g_treg_ep > ep, "non-buffer texture overlapping a registered retired buffer texture evicts it with own_epoch()");
        CHECK(g_treg[9].evicted && !g_treg[9].view, "storage takeover marks taken-over retired buffer texture evicted");
        id<MTLBuffer> tb_ev = tbuf_table();
        CHECK(entry(tb_ev, 9) == dummy_of(tb_ev) && !g_treg[9].view && g_treg[9].evicted,
              "TextureBuffer pool table keeps taken-over retired buffer texture dummy without recreating it");

        // image_prepare_one on a registered retired buffer image does not insert its serial into g_ghost,
        // and unrelated own_epoch() / OWN_NOTE_GHOST_EVICT must not mark a live-alias retired buffer descriptor evicted (#4093).
        h_nvnTextureBuilderSetStorage(&bb, (NVNmemoryPool *)&epool, 0x30000);
        NVNtexture bt5 = {0};
        CHECK(h_nvnTextureInitialize(&bt5, &bb), "retired buffer image initialized");
        uint64_t sb5 = ((const tex_t *)&bt5)->serial;
        mtl_reg_image(8, (const tex_t *)&bt5, NULL);
        h_nvnTextureFinalize(&bt5);
        nvn_rbind rb_img = {.kind = NVN_RB_IMG, .dtt = MTLTextureTypeTextureBuffer, .dpf = NVN_DPF_FLOAT, .rw = 1};
        mtl_sub_begin();
        image_prepare_one(8, &rb_img, 0);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "image_prepare_one submission completed");
        CHECK(own_peek_ref(sb5) == NULL, "image_prepare_one honors retired buffer texture without inserting into g_ghost");
        id<MTLBuffer> tb5 = tbuf_table();
        CHECK(entry(tb5, 8) != dummy_of(tb5) && g_treg[8].view && !g_treg[8].transient_sub && own_peek_ref(sb5) == NULL,
              "retired buffer image resolves in TextureBuffer pool as owner-held without g_ghost");
        // Unrelated own_epoch() drops cached retired views via treg_drop_transient_all(1) but must keep live-alias buffer descriptors non-evicted.
        own_epoch();
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        (void)treg_ep();
        int keep_after_epoch = !g_treg[8].view && !g_treg[8].evicted;
        uint64_t irid5 = 0; uint32_t ilead5 = ~0u; int iflags5 = 0, idead5 = 0;
        int igot5 = img_pool_elem(8, &rb_img, &irid5, &ilead5, &iflags5, &idead5);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "post-epoch img_pool_elem submission completed");
        CHECK(keep_after_epoch, "unrelated own_epoch() drops retired buffer view without marking live g_alias descriptor evicted");
        CHECK(igot5 && irid5 && ilead5 == 0 && g_treg[8].view && own_peek_ref(sb5) == NULL,
              "img_pool_elem resolves retired buffer image again after unrelated own_epoch() without g_ghost");
        own_epoch();
        id<MTLBuffer> tb5_ep = tbuf_table();
        CHECK(entry(tb5_ep, 8) != dummy_of(tb5_ep) && tbuf_lead_of(tb5_ep, 8) == 0 && !g_treg[8].evicted && own_peek_ref(sb5) == NULL,
              "TextureBuffer pool table resolves retired buffer descriptor again after unrelated own_epoch()");
        // Storage takeover on 0x30000 removes bt5's alias and DOES evict it from img_pool_elem, while a later matching buffer re-enables it.
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "idle commit before bt5 takeover");
        NVNtexture bt5_2d = {0}, bt5_new = {0};
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&epool, 0x30000);
        CHECK(h_nvnTextureInitialize(&bt5_2d, &tb), "overlapping 2D texture for bt5 takeover initialized");
        mtl_reg_tex(7, (const tex_t *)&bt5_2d, NULL);
        table();
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        irid5 = 0; iflags5 = 0; idead5 = 0;
        igot5 = img_pool_elem(8, &rb_img, &irid5, NULL, &iflags5, &idead5);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "post-takeover img_pool_elem submission completed");
        CHECK(g_treg[8].evicted && !igot5 && !g_treg[8].view,
              "img_pool_elem keeps retired buffer image evicted (dummy) after storage takeover removes its g_alias entry");
        mtl_reg_tex(7, NULL, NULL);
        h_nvnTextureFinalize(&bt5_2d);
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "idle commit before buffer reclaim");
        CHECK(h_nvnTextureInitialize(&bt5_new, &bb), "replacement matching buffer texture initialized");
        CHECK(tex_mtl_((const tex_t *)&bt5_new, NULL) != nil, "replacement matching buffer texture published in g_alias");
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        irid5 = 0; iflags5 = 0; idead5 = 0;
        igot5 = img_pool_elem(8, &rb_img, &irid5, NULL, &iflags5, &idead5);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "post-reclaim img_pool_elem submission completed");
        CHECK(igot5 && irid5 && !g_treg[8].evicted && own_peek_ref(sb5) == NULL,
              "img_pool_elem resolves evicted retired buffer image once a matching buffer reclaims g_alias, clearing evicted without g_ghost");
        h_nvnTextureFinalize(&bt5_new);

        mtl_reg_tex(7, NULL, NULL); mtl_reg_tex(8, NULL, NULL); mtl_reg_tex(9, NULL, NULL);
        h_nvnTextureFinalize(&bt4);
    }

    mtl_reg_tex(1, NULL, NULL); mtl_reg_tex(2, NULL, NULL); mtl_reg_tex(5, NULL, NULL); mtl_reg_tex(6, NULL, NULL); mtl_reg_tex(7, NULL, NULL); mtl_reg_tex(9, NULL, NULL);
    mtl_tex_release(&t2); h_nvnTextureFinalize(&t1); h_nvnTextureFinalize(&t5); h_nvnTextureFinalize(&t9); h_nvnTextureFinalize(&t10);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&dpool); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&epool);
    mtl_pool_del(mb); mtl_pool_del(mc);

    // Cell-indexed treg_sampled_pkg_notes: targeted note on CPU write, no spurious note on unrelated pool fault,
    // large (>16 MB) texture fallback list, and clean teardown from cells on unregister/pool finalize.
    {
        size_t big_len = 24u << 20;
        uint8_t *pm = mmap(NULL, big_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        uint8_t *um = pages();
        CHECK(pm != MAP_FAILED, "sampled_pkg test pool mapped");
        pool_t ppool = {0}, upool = {0};
        pool_builder_t ppb = {.mem = pm, .size = big_len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        pool_builder_t upb = {.mem = um, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&ppool, (const NVNmemoryPoolBuilder *)&ppb), "sampled_pkg pool initialized");
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&upool, (const NVNmemoryPoolBuilder *)&upb), "unrelated pool initialized");

        NVNtextureBuilder ptb = {0}; NVNtexture pt1 = {0}, pt2 = {0}, pt_big = {0};
        h_nvnTextureBuilderSetDefaults(&ptb);
        h_nvnTextureBuilderSetFormat(&ptb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetWidth(&ptb, 16); h_nvnTextureBuilderSetHeight(&ptb, 16);
        h_nvnTextureBuilderSetStorage(&ptb, (NVNmemoryPool *)&ppool, 0);
        CHECK(h_nvnTextureInitialize(&pt1, &ptb), "sampled_pkg tex 1 initialized");
        h_nvnTextureBuilderSetStorage(&ptb, (NVNmemoryPool *)&ppool, 512u << 10);
        CHECK(h_nvnTextureInitialize(&pt2, &ptb), "sampled_pkg tex 2 initialized");
        // >16 MB texture (2048x2048 RGBA8 = 16 MB + mipmap = >16 MB) exercises g_sampled_pkg_large
        h_nvnTextureBuilderSetWidth(&ptb, 2048); h_nvnTextureBuilderSetHeight(&ptb, 2048); h_nvnTextureBuilderSetLevels(&ptb, 2);
        h_nvnTextureBuilderSetStorage(&ptb, (NVNmemoryPool *)&ppool, 1u << 20);
        CHECK(h_nvnTextureInitialize(&pt_big, &ptb), "large sampled_pkg tex initialized");

        // Mark all three CPU-written via WriteTexels so they enter the packaged path
        uint8_t px[16 * 16 * 4]; memset(px, 0x11, sizeof px);
        NVNcopyRegion r16 = {0, 0, 0, 16, 16, 1};
        h_nvnTextureWriteTexels(&pt1, NULL, &r16, px);
        h_nvnTextureWriteTexels(&pt2, NULL, &r16, px);
        h_nvnTextureWriteTexels(&pt_big, NULL, &r16, px);
        mtl_reg_tex(1, (const tex_t *)&pt1, NULL);
        mtl_reg_tex(2, (const tex_t *)&pt2, NULL);
        mtl_reg_tex(3, (const tex_t *)&pt_big, NULL);
        id<MTLBuffer> sb0 = table();
        CHECK(g_treg[1].sampled_pkg == 1 && g_treg[2].sampled_pkg == 1 && g_treg[3].sampled_pkg == 3,
              "small textures indexed in cells (mode 1) and >16 MB texture in large list (mode 3)");

        // Unrelated pool fault moves nvn_dirty_now() but must not note any of our sampled packaged textures
        nvn_dirty_protect(um, 65536);
        uint64_t sg0 = atomic_load(&g_ser_gen);
        um[0] = 0x5a;
        id<MTLBuffer> sb1 = table();
        CHECK(atomic_load(&g_ser_gen) == sg0 && sb1 == sb0, "unrelated pool fault does not trigger spurious sampled_pkg notes");

        // Writing pt1's cell notes pt1 and patches its pool entry while keeping pt2 and pt_big unchanged
        uint64_t patched_before = g_stat_pool_patched;
        pm[0] = 0x22;
        id<MTLBuffer> sb2 = table();
        CHECK(g_stat_pool_patched == patched_before + 1 && entry(sb2, 1) != entry(sb1, 1) &&
              entry(sb2, 2) == entry(sb1, 2) && entry(sb2, 3) == entry(sb1, 3),
              "cell-indexed CPU write re-uploads and patches only the dirtied texture");

        // Writing pt_big's storage notes and patches pt_big through g_sampled_pkg_large
        patched_before = g_stat_pool_patched;
        pm[(1u << 20) + 64] = 0x33;
        id<MTLBuffer> sb3 = table();
        CHECK(g_stat_pool_patched == patched_before + 1 && entry(sb3, 3) != entry(sb2, 3) &&
              entry(sb3, 1) == entry(sb2, 1) && entry(sb3, 2) == entry(sb2, 2),
              "large (>16 MB) sampled_pkg texture still updates via g_sampled_pkg_large");

        // Registering an unrelated new memory pool must not trigger spurious notes on existing sampled_pkg textures
        uint8_t *nm = pages(); pool_t npool = {0};
        pool_builder_t npb = {.mem = nm, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        uint64_t sg_add = atomic_load(&g_ser_gen);
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&npool, (const NVNmemoryPoolBuilder *)&npb), "new unrelated pool initialized");
        id<MTLBuffer> sb_add = table();
        CHECK(atomic_load(&g_ser_gen) == sg_add && sb_add == sb3, "registering an unrelated pool does not trigger spurious sampled_pkg notes");
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&npool);
        munmap(nm, LEN);

        // Intra-submission OP_COPY_B2B into a bindless sampled packaged texture must notify pool_gpu before later draws in the same submission
        {
            uint8_t *src_mem = pages();
            memset(src_mem, 0x66, LEN);
            pool_t spool = {0};
            pool_builder_t spb = {.mem = src_mem, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
            CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&spool, (const NVNmemoryPoolBuilder *)&spb), "b2b source pool initialized");
            mtl_sub_begin();
            id<MTLBuffer> before_b2b = table_current();
            uint64_t e1_before = entry(before_b2b, 1);
            uint64_t reups_before = g_pkg_reuploads;
            uint64_t cuts_before = g_b2b_cuts;
            uint8_t cmd[40];
            op_hdr h0 = {.op = OP_COPY_B2B, .size = 32}, h1 = {.op = OP_END, .size = 8};
            uint64_t copy_src = (uint64_t)(uintptr_t)src_mem, copy_dst = (uint64_t)(uintptr_t)pm, copy_len = 4096;
            memcpy(cmd, &h0, 8);
            memcpy(cmd + 8, &copy_src, 8);
            memcpy(cmd + 16, &copy_dst, 8);
            memcpy(cmd + 24, &copy_len, 8);
            memcpy(cmd + 32, &h1, 8);
            mtl_exec(cmd);
            id<MTLBuffer> after_b2b = table_current();
            CHECK(after_b2b != before_b2b && entry(after_b2b, 1) != e1_before,
                  "intra-submission OP_COPY_B2B updates bindless pool table in the same submission");
            CHECK(entry(after_b2b, 2) == entry(before_b2b, 2),
                  "intra-submission OP_COPY_B2B leaves untouched bindless texture IDs unchanged");
            CHECK(g_pkg_reuploads == reups_before + 1 && g_b2b_cuts > cuts_before,
                  "intra-submission OP_COPY_B2B triggers dependent upload prefix cut and re-upload");
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "b2b submission completed");
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&spool);
            munmap(src_mem, LEN);
        }

        // Unregistering cleans up cell and large-list tracking completely
        mtl_reg_tex(1, NULL, NULL); mtl_reg_tex(2, NULL, NULL); mtl_reg_tex(3, NULL, NULL);
        CHECK(g_sampled_pkg_n == 0 && g_sampled_pkg_large_n == 0 && g_sampled_pkg_cells.n == 0,
              "unregistering sampled_pkg textures cleans cells and lists");

        h_nvnTextureFinalize(&pt1); h_nvnTextureFinalize(&pt2); h_nvnTextureFinalize(&pt_big);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&ppool); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&upool);
        munmap(pm, big_len); munmap(um, LEN);
    }

    // Bug 1: ghost-table eviction of retired bindless packaged textures must mark r->evicted + clear pool_seen so pool_walk
    // defers idle evicted textures instead of re-uploading them in a loop, while active bindless reads keep ghost LRU fresh.
    {
        enum { N = NGHOST + 4, ID_BASE = 200 };
        size_t glen = (size_t)N * 4096;
        uint8_t *gm = mmap(NULL, glen, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        CHECK(gm != MAP_FAILED, "ghost eviction pool mapped");
        memset(gm, 0x33, glen);
        pool_t gpool = {0};
        pool_builder_t gpb = {.mem = gm, .size = glen, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&gpool, (const NVNmemoryPoolBuilder *)&gpb), "ghost pool initialized");
        NVNtextureBuilder gtb = {0}; h_nvnTextureBuilderSetDefaults(&gtb);
        h_nvnTextureBuilderSetFormat(&gtb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetWidth(&gtb, 4); h_nvnTextureBuilderSetHeight(&gtb, 4);
        NVNtexture *gts = calloc(N, sizeof *gts);
        uint64_t *gsers = calloc(N, sizeof *gsers);
        CHECK(gts && gsers, "ghost test texture arrays allocated");
        uint8_t px[64]; memset(px, 0x77, sizeof px);
        NVNcopyRegion r4 = {0, 0, 0, 4, 4, 1};
        for (int i = 0; i < N; i++) {
            h_nvnTextureBuilderSetStorage(&gtb, (NVNmemoryPool *)&gpool, (ptrdiff_t)i * 4096);
            h_nvnTextureInitialize(&gts[i], &gtb);
            h_nvnTextureWriteTexels(&gts[i], NULL, &r4, px);
            gsers[i] = ((const tex_t *)&gts[i])->serial;
            mtl_reg_tex(ID_BASE + i, (const tex_t *)&gts[i], NULL);
            h_nvnTextureFinalize(&gts[i]);
        }
        (void)pool_seen_gpu();
        // Resolve all N retired textures into g_ghost (also mark ID_BASE and ID_BASE+1 as previously seen in g_seen_buf)
        ((uint32_t *)g_seen_buf.contents)[ID_BASE / 32] |= 1u << (ID_BASE % 32);
        ((uint32_t *)g_seen_buf.contents)[(ID_BASE + 1) / 32] |= 1u << ((ID_BASE + 1) % 32);
        table();
        // Clear folded marks as tu_pass does; then advance GHOST_IDLE frames while keeping ONLY ID_BASE active in g_seen_buf
        os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
        atomic_fetch_add(&g_cur_frame, GHOST_IDLE);
        ((uint32_t *)g_seen_buf.contents)[ID_BASE / 32] |= 1u << (ID_BASE % 32);
        // One submission runs pool_seen_scan (touching ID_BASE in g_ghost) and mtl_sub_commit -> own_ghost_trim (evicting idle ID_BASE+1..ID_BASE+4)
        table();
        CHECK(own_peek_ref(gsers[0]) != NULL && !g_treg[ID_BASE].evicted,
              "actively sampled retired bindless texture refreshes ghost LRU and survives own_ghost_trim");
        int evicted_idle = -1;
        for (int i = 1; i < N; i++) if (g_treg[ID_BASE + i].evicted) { evicted_idle = i; break; }
        CHECK(evicted_idle >= 0 && own_peek_ref(gsers[evicted_idle]) == NULL && !pool_seen(ID_BASE + evicted_idle),
              "ghost-trimmed idle retired texture is marked evicted and cleared from pool_seen");
        // Next pool walks must NOT re-upload the ghost-evicted texture
        uint64_t ups0 = g_pkg_uploads;
        table();
        table();
        CHECK(g_pkg_uploads == ups0 && own_peek_ref(gsers[evicted_idle]) == NULL && g_treg[ID_BASE + evicted_idle].evicted,
              "subsequent pool walks defer ghost-evicted retired textures instead of re-uploading them in a loop");
        // When a shader reads the evicted retired ID again, pool_seen_scan re-uploads it once and clears evicted
        int eid = ID_BASE + evicted_idle;
        ((uint32_t *)g_seen_buf.contents)[eid / 32] |= 1u << (eid % 32);
        table();
        CHECK(g_pkg_uploads == ups0 + 1 && own_peek_ref(gsers[evicted_idle]) != NULL && !g_treg[eid].evicted,
              "a real shader read re-uploads the ghost-evicted retired texture once and clears evicted");

        // Pipelined / shared-backing regression: a ghost-trimmed retired texture whose NvPkg is still alive in g_pkg_share
        // (e.g. held in g_deferred while the previous submission is in flight, or shared with another view) or whose GPU texture
        // lives in g_alias must NOT be resurrected back into g_ghost by subsequent pool_walks.
        NVNtexture shared_live = {0};
        h_nvnTextureBuilderSetStorage(&gtb, (NVNmemoryPool *)&gpool, (ptrdiff_t)evicted_idle * 4096);
        CHECK(h_nvnTextureInitialize(&shared_live, &gtb), "live texture sharing retired slot storage initialized");
        h_nvnTextureWriteTexels(&shared_live, NULL, &r4, px);
        // Materialize shared_live so g_pkg_share holds its NvPkg alive across ghost eviction of eid
        CHECK(tex_mtl_((const tex_t *)&shared_live, NULL) != nil, "shared live texture materialized into g_pkg_share");
        os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
        // Touch all currently-present retired serials and re-materialize one previously-evicted sibling while all entries are fresh
        // so g_ghost.n exceeds NGHOST before advancing the frame clock.
        uint64_t *others = calloc(N, sizeof *others);
        size_t nothers = 0;
        for (int i = 0; i < N; i++) others[nothers++] = gsers[i];
        own_ghost_touch_batch(others, nothers);
        for (int i = 1; i < N; i++) {
            if (i != evicted_idle && own_peek_ref(gsers[i]) == NULL) {
                CHECK(tex_mtl_(&g_treg[ID_BASE + i].t, NULL) != nil, "re-materialized sibling to push g_ghost past NGHOST");
                if (own_ghost_over_cap()) break;
            }
        }
        CHECK(own_ghost_over_cap(), "g_ghost exceeds NGHOST before pipelined eviction check");
        atomic_fetch_add(&g_cur_frame, GHOST_IDLE);
        // Touch every retired serial except evicted_idle so gsers[evicted_idle] is the sole idle LRU entry when own_ghost_trim runs
        nothers = 0;
        for (int i = 0; i < N; i++) if (i != evicted_idle) others[nothers++] = gsers[i];
        own_ghost_touch_batch(others, nothers);
        free(others);
        // Re-evict eid via own_ghost_trim while g_pkg_share still holds its NvPkg
        mtl_sub_begin();
        (void)table_current();
        uint64_t f_ev = mtl_sub_commit();
        CHECK(own_peek_ref(gsers[evicted_idle]) == NULL, "own_ghost_trim evicted the idle shared-backing retired serial");
        // Do NOT wait for f_ev before the next submission's pool_walk (pipelined submissions)
        uint64_t gputs_before = 0;
        os_unfair_lock_lock(&g_smu); gputs_before = own_stats_locked().ghost_puts; os_unfair_lock_unlock(&g_smu);
        mtl_sub_begin();
        (void)table_current();
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "pipelined post-eviction submission completed");
        CHECK(mtl_wait(f_ev, 5000000000ull), "prior eviction submission completed");
        uint64_t gputs_after = 0;
        os_unfair_lock_lock(&g_smu); gputs_after = own_stats_locked().ghost_puts; os_unfair_lock_unlock(&g_smu);
        CHECK(gputs_after == gputs_before && own_peek_ref(gsers[evicted_idle]) == NULL && g_treg[eid].evicted,
              "pool_walk does not resurrect ghost-evicted retired texture even while g_pkg_share still holds its NvPkg");
        // Same for a retired GPU texture backed by g_alias (non-packaged)
        NVNtexture alias_ret = {0};
        NVNtextureBuilder atb = {0}; h_nvnTextureBuilderSetDefaults(&atb);
        h_nvnTextureBuilderSetFormat(&atb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetWidth(&atb, 8); h_nvnTextureBuilderSetHeight(&atb, 8);
        h_nvnTextureBuilderSetFlags(&atb, NVN_TEXTURE_FLAGS_IMAGE);
        h_nvnTextureBuilderSetStorage(&atb, (NVNmemoryPool *)&gpool, 0);
        CHECK(h_nvnTextureInitialize(&alias_ret, &atb), "alias-backed retired texture initialized");
        uint64_t aser = ((const tex_t *)&alias_ret)->serial;
        int aid = ID_BASE + N;
        mtl_reg_tex(aid, (const tex_t *)&alias_ret, NULL);
        CHECK(tex_mtl_((const tex_t *)&alias_ret, NULL) != nil, "alias-backed texture materialized in g_alias");
        h_nvnTextureFinalize(&alias_ret);
        os_unfair_lock_lock(&g_rmu);
        g_treg[aid].evicted = 1;
        treg_drop_views(&g_treg[aid]);
        pool_seen_clear(aid);
        os_unfair_lock_unlock(&g_rmu);
        os_unfair_lock_lock(&g_smu); gputs_before = own_stats_locked().ghost_puts; os_unfair_lock_unlock(&g_smu);
        table();
        nvn_rbind img_b = {.dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .rw = 1};
        uint64_t irid = 0; int iflags = 0, idead = 0;
        os_unfair_lock_lock(&g_rmu);
        int igot = img_pool_elem(aid, &img_b, &irid, NULL, &iflags, &idead);
        os_unfair_lock_unlock(&g_rmu);
        os_unfair_lock_lock(&g_smu); gputs_after = own_stats_locked().ghost_puts; os_unfair_lock_unlock(&g_smu);
        CHECK(igot == 0 && gputs_after == gputs_before && own_peek_ref(aser) == NULL && g_treg[aid].evicted,
              "pool_walk and img_pool_elem do not resurrect ghost-evicted retired g_alias texture");
        mtl_reg_tex(aid, NULL, NULL);
        // Contrast: if a retired buffer texture ever entered g_ghost and is trimmed with OWN_NOTE_GHOST_EVICT while its g_alias backing is live,
        // ser_sync must NOT mark it evicted and img_pool_elem must keep resolving it without re-entering g_ghost.
        NVNtexture gbuf = {0};
        NVNtextureBuilder gbtb = {0}; h_nvnTextureBuilderSetDefaults(&gbtb);
        h_nvnTextureBuilderSetTarget(&gbtb, NVN_TEXTURE_TARGET_BUFFER);
        h_nvnTextureBuilderSetFormat(&gbtb, NVN_FORMAT_R32F);
        h_nvnTextureBuilderSetWidth(&gbtb, 64); h_nvnTextureBuilderSetHeight(&gbtb, 1);
        h_nvnTextureBuilderSetStorage(&gbtb, (NVNmemoryPool *)&gpool, 4096);
        CHECK(h_nvnTextureInitialize(&gbuf, &gbtb), "ghost-evict buffer texture initialized");
        uint64_t gbuf_ser = ((const tex_t *)&gbuf)->serial;
        mtl_reg_image(aid, (const tex_t *)&gbuf, NULL);
        h_nvnTextureFinalize(&gbuf);
        (void)tbuf_table();
        id<MTLTexture> gbuf_mtl = (__bridge id<MTLTexture>)g_treg[aid].view;
        CHECK(gbuf_mtl != nil && own_peek_ref(gbuf_ser) == NULL, "retired buffer texture materialized in g_alias without g_ghost");
        tex_put(gbuf_ser, gbuf_mtl);
        CHECK(own_peek_ref(gbuf_ser) != NULL && own_ghost_over_cap(), "retired buffer serial placed in g_ghost over cap");
        atomic_fetch_add(&g_cur_frame, GHOST_IDLE);
        own_ghost_touch_batch(gsers, N);
        own_ghost_trim();
        os_unfair_lock_lock(&g_smu); gputs_before = own_stats_locked().ghost_puts; os_unfair_lock_unlock(&g_smu);
        nvn_rbind gbuf_img_b = {.dtt = MTLTextureTypeTextureBuffer, .dpf = NVN_DPF_FLOAT, .rw = 1};
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        (void)treg_ep();
        int gbuf_keep = own_peek_ref(gbuf_ser) == NULL && !g_treg[aid].evicted;
        irid = 0; iflags = 0; idead = 0;
        igot = img_pool_elem(aid, &gbuf_img_b, &irid, NULL, &iflags, &idead);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "post-ghost-evict img_pool_elem submission completed");
        os_unfair_lock_lock(&g_smu); gputs_after = own_stats_locked().ghost_puts; os_unfair_lock_unlock(&g_smu);
        CHECK(gbuf_keep && igot && irid && gputs_after == gputs_before,
              "OWN_NOTE_GHOST_EVICT does not evict a retired buffer texture with live g_alias backing");
        mtl_reg_tex(aid, NULL, NULL);
        h_nvnTextureFinalize(&shared_live);

        for (int i = 0; i < N; i++) mtl_reg_tex(ID_BASE + i, NULL, NULL);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&gpool);
        free(gts); free(gsers); munmap(gm, glen);
    }

    // Bindless-only COMPRESSIBLE textures: unwritten render targets still hold the dummy (avoiding
    // Ocarina of Time's transient RT bloat), while CPU-written / packaged COMPRESSIBLE textures
    // resolve in pool_entry and pool_seen_scan instead of staying dummy forever.
    {
        uint8_t *cm = pages();
        pool_t cpool = {0};
        pool_builder_t cpb = {.mem = cm, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&cpool, (const NVNmemoryPoolBuilder *)&cpb), "compressible bindless pool initialized");
        NVNtextureBuilder ctb = {0}; h_nvnTextureBuilderSetDefaults(&ctb);
        h_nvnTextureBuilderSetFormat(&ctb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetWidth(&ctb, 8); h_nvnTextureBuilderSetHeight(&ctb, 8);
        h_nvnTextureBuilderSetFlags(&ctb, NVN_TEXTURE_FLAGS_COMPRESSIBLE);
        NVNtexture tc_rt = {0}, tc_cpu = {0}, tc_seen = {0};
        h_nvnTextureBuilderSetStorage(&ctb, (NVNmemoryPool *)&cpool, 0);
        CHECK(h_nvnTextureInitialize(&tc_rt, &ctb), "unwritten COMPRESSIBLE texture initialized");
        h_nvnTextureBuilderSetStorage(&ctb, (NVNmemoryPool *)&cpool, 16384);
        CHECK(h_nvnTextureInitialize(&tc_cpu, &ctb), "CPU-written COMPRESSIBLE texture initialized");
        h_nvnTextureBuilderSetStorage(&ctb, (NVNmemoryPool *)&cpool, 32768);
        CHECK(h_nvnTextureInitialize(&tc_seen, &ctb), "seen-scan CPU-written COMPRESSIBLE texture initialized");
        uint8_t px[8 * 8 * 4]; memset(px, 0x55, sizeof px);
        NVNcopyRegion r8 = {0, 0, 0, 8, 8, 1};
        h_nvnTextureWriteTexels(&tc_cpu, NULL, &r8, px);
        h_nvnTextureWriteTexels(&tc_seen, NULL, &r8, px);
        mtl_reg_tex(10, (const tex_t *)&tc_rt, NULL);
        mtl_reg_tex(11, (const tex_t *)&tc_cpu, NULL);
        id<MTLBuffer> cb0 = table();
        CHECK(pool_unwritten_target((const tex_t *)&tc_rt) == 1 && entry(cb0, 10) == dummy_of(cb0),
              "unwritten COMPRESSIBLE render target still holds dummy in bindless pool table");
        CHECK(pool_unwritten_target((const tex_t *)&tc_cpu) == 0 && entry(cb0, 11) != dummy_of(cb0),
              "CPU-written COMPRESSIBLE texture resolves in bindless pool table instead of dummy");
        // Exercise pool_seen_scan directly on an unmade CPU-written COMPRESSIBLE ID marked seen by a shader.
        mtl_reg_tex(12, (const tex_t *)&tc_seen, NULL);
        g_treg[12].evicted = 1;   // prevent initial walk from making it before pool_seen_scan runs
        (void)pool_seen_gpu();
        ((uint32_t *)g_seen_buf.contents)[12 / 32] |= 1u << (12 % 32);
        id<MTLBuffer> cb1 = table();
        CHECK(entry(cb1, 12) != dummy_of(cb1) && own_peek_ref(((const tex_t *)&tc_seen)->serial) != NULL,
              "pool_seen_scan resolves CPU-written COMPRESSIBLE texture instead of dropping it");
        // Verify that a serial-epoch reset (treg_drop_transient_all(1) -> g_treg_trans_gen++) forces a rebuild
        // of tables holding owner-held retired views even though p->trans is empty, and that p->dead stays
        // untouched across !pools patches without reallocation.
        h_nvnTextureFinalize(&tc_cpu);
        id<MTLBuffer> cb_ret = table();
        CHECK(g_treg[11].retired && entry(cb_ret, 11) != dummy_of(cb_ret) && snap()->trans.n == 0 && snap()->trans_gen == g_treg_trans_gen,
              "retired CPU-written texture resolves with trans_gen armed and empty p->trans");
        builds = g_stat_pool_builds;
        os_unfair_lock_lock(&g_rmu);
        treg_drop_transient_all(1);
        os_unfair_lock_unlock(&g_rmu);
        id<MTLBuffer> cb_reset = table();
        CHECK(g_stat_pool_builds == builds + 1 && entry(cb_reset, 11) != dummy_of(cb_reset) && snap()->trans_gen == g_treg_trans_gen,
              "treg_drop_transient_all(1) triggers a full rebuild via trans_gen even when p->trans is empty");
        // Verify p->dead is kept in place (same pointer, no reallocation) across !pools patches with no new dead IDs
        mtl_reg_tex(2, (const tex_t *)&t2, NULL);
        pool_t p_dead_tmp = {.magic = 0, .mem = cm, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        tex_t t_dead_tmp = *(const tex_t *)&tc_rt;
        t_dead_tmp.pool = &p_dead_tmp;
        mtl_reg_tex(13, &t_dead_tmp, NULL);
        table();
        int *dead_ptr = snap()->dead.v;
        CHECK(dead_ptr != NULL && lists(&snap()->dead, 13), "dead ID 13 recorded in p->dead");
        mtl_reg_tex(10, NULL, NULL);
        table();
        CHECK(snap()->dead.v == dead_ptr && lists(&snap()->dead, 13), "!pools patch without new dead IDs keeps p->dead in place");
        mtl_reg_tex(13, NULL, NULL); mtl_reg_tex(2, NULL, NULL);

        mtl_reg_tex(11, NULL, NULL); mtl_reg_tex(12, NULL, NULL);
        h_nvnTextureFinalize(&tc_rt); h_nvnTextureFinalize(&tc_seen);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&cpool);
        munmap(cm, LEN);
    }

    // tex_by_id_ref syncs g_ser_synced past its own publication notes (keeping view_ser valid across the next
    // treg_ep() while invalidating any other ID sharing the serial), and refuses to latch if another thread
    // concurrently bumped g_ser_gen.
    {
        pool_t spool = {0};
        pool_builder_t spb = {.mem = me, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&spool, (const NVNmemoryPoolBuilder *)&spb), "self-note pool initialized");
        NVNtexture tself = {0};
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetWidth(&tb, 8); h_nvnTextureBuilderSetHeight(&tb, 8);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&spool, 0x40000);
        CHECK(h_nvnTextureInitialize(&tself, &tb), "self-note test texture initialized");
        const tex_t *ts = (const tex_t *)&tself;
        mtl_reg_tex(14, ts, NULL);
        mtl_reg_tex(15, ts, NULL);
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        void *v14 = tex_fast(14);
        uint64_t ep1 = treg_ep();
        int keep14 = v14 != NULL && g_treg[14].view_ser == ep1;
        void *v15 = tex_fast(15);
        int keep15 = v15 != NULL && g_treg[15].view_ser == ep1;
        os_unfair_lock_unlock(&g_rmu);
        CHECK(keep14 && keep15, "first tex_by_id_ref publication leaves view_ser latched past treg_ep()");
        // Register a PFV-requiring view on ID 14 (R32UI over RGBA8) so ID 14 upgrades the shared texture:
        // ID 14 must latch to the new epoch while sibling ID 15 is invalidated.
        NVNtextureView tv_pfv = {0};
        h_nvnTextureViewSetDefaults(&tv_pfv);
        h_nvnTextureViewSetFormat(&tv_pfv, NVN_FORMAT_R32UI);
        mtl_reg_tex(14, ts, (const view_t *)&tv_pfv);
        os_unfair_lock_lock(&g_rmu);
        void *v14_pfv = tex_fast(14);
        uint64_t ep2 = treg_ep();
        int pfv14 = v14_pfv != NULL && g_treg[14].view_ser == ep2;
        int inv15 = g_treg[15].view_ser != ep2;
        // Concurrent note from another thread: treg_view_ser_latch must return 0 instead of swallowing it.
        uint64_t g0 = g_ser_synced, self0 = own_self_notes();
        own_note(ts->serial);
        note_from_other_thread(ts->serial);
        uint64_t latch_race = treg_view_ser_latch(&g_treg[14], ep2, g0, self0);
        (void)treg_ep();
        os_unfair_lock_unlock(&g_rmu);
        CHECK(pfv14 && inv15, "upgrade via ID 14 latches ID 14 and invalidates sibling ID 15");
        CHECK(latch_race == 0, "treg_view_ser_latch refuses to latch when another thread bumped g_ser_gen");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "self-note test submission completed");
        mtl_reg_tex(14, NULL, NULL); mtl_reg_tex(15, NULL, NULL);
        h_nvnTextureFinalize(&tself);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&spool);
    }

    // Streaming pool finalization and retired buffer-texture own_upgrade must patch pool tables via targeted notes
    // without bumping g_treg_ep or triggering whole-table rebuilds.
    {
        pool_t pfin = {0}, pbuf = {0};
        void *mf = mmap(NULL, LEN, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        void *mg = mmap(NULL, LEN, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        pool_builder_t pbf = {.mem = mf, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        pool_builder_t pbg = {.mem = mg, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pfin, (const NVNmemoryPoolBuilder *)&pbf), "targeted-finalize pool initialized");
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pbuf, (const NVNmemoryPoolBuilder *)&pbg), "targeted-upgrade buffer pool initialized");

        NVNtexture tfin = {0};
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetWidth(&tb, 8); h_nvnTextureBuilderSetHeight(&tb, 8);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pfin, 0);
        CHECK(h_nvnTextureInitialize(&tfin, &tb), "targeted-finalize texture initialized");
        mtl_reg_tex(16, (const tex_t *)&tfin, NULL);
        id<MTLBuffer> b_before = table();
        CHECK(entry(b_before, 16) != dummy_of(b_before), "ID 16 populated before pool finalization");

        uint64_t ep_before = g_treg_ep, builds_before = g_stat_pool_builds;
        h_nvnTextureFinalize(&tfin);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pfin);
        id<MTLBuffer> b_after = table();
        CHECK(entry(b_after, 16) == dummy_of(b_after), "ID 16 reverts to dummy after pool finalization");
        CHECK(g_treg_ep == ep_before && g_stat_pool_builds == builds_before,
              "pool finalization with shared textures patches pool table without bumping g_treg_ep or rebuilding whole");
        mtl_reg_tex(16, NULL, NULL);

        // Retired TARGET_BUFFER upgraded via own_upgrade (e.g. sparse_buf_tex_refresh) must notify its registered ID without own_epoch().
        NVNtextureBuilder bb = {0};
        h_nvnTextureBuilderSetDefaults(&bb);
        h_nvnTextureBuilderSetTarget(&bb, NVN_TEXTURE_TARGET_BUFFER);
        h_nvnTextureBuilderSetFormat(&bb, NVN_FORMAT_R32F);
        h_nvnTextureBuilderSetWidth(&bb, 64);
        h_nvnTextureBuilderSetStorage(&bb, (NVNmemoryPool *)&pbuf, 0x10000);
        NVNtexture tbu = {0};
        CHECK(h_nvnTextureInitialize(&tbu, &bb), "retired buffer texture for upgrade initialized");
        uint64_t sbu = ((const tex_t *)&tbu)->serial;
        mtl_reg_tex(17, (const tex_t *)&tbu, NULL);
        h_nvnTextureFinalize(&tbu);
        id<MTLBuffer> tb_before = tbuf_table();
        uint64_t rid_old = entry(tb_before, 17);
        CHECK(rid_old != dummy_of(tb_before) && g_treg[17].view && own_peek_ref(sbu) == NULL,
              "retired buffer texture ID 17 populated without g_ghost");

        id<MTLTexture> old_root = (__bridge id<MTLTexture>)g_treg[17].view;
        while (old_root.parentTexture) old_root = old_root.parentTexture;
        id<MTLBuffer> new_buf = [g_dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];
        res_add(new_buf);
        MTLTextureDescriptor *nd = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:MTLPixelFormatR32Float width:64 resourceOptions:new_buf.resourceOptions usage:MTLTextureUsageShaderRead];
        id<MTLTexture> new_root = [new_buf newTextureWithDescriptor:nd offset:0 bytesPerRow:256];
        res_add(new_root);

        ep_before = g_treg_ep; builds_before = g_stat_pool_builds;
        own_upgrade(old_root, new_root, sbu, nil);
        id<MTLBuffer> tb_after = tbuf_table();
        uint64_t rid_new = entry(tb_after, 17);
        CHECK(rid_new == new_root.gpuResourceID._impl && rid_new != rid_old,
              "own_upgrade updates retired buffer texture ID 17 to the new resource ID");
        CHECK(g_treg_ep == ep_before && g_stat_pool_builds == builds_before,
              "own_upgrade on retired buffer texture patches pool table without bumping g_treg_ep or rebuilding whole");

        mtl_reg_tex(17, NULL, NULL);
        defer_obj_release(new_root); defer_obj_release(new_buf);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pbuf);
        munmap(mf, LEN); munmap(mg, LEN);
    }

    // Stand-in creation time budget (g_stand_budget_ns): when stand_make() exhausts the per-frame time budget
    // (e.g. paging swapped guest textures on an 8 GB Mac), pool_stand() defers remaining IDs to g_stand_todo
    // and pool_stand_scan() drains them on subsequent frames while guaranteeing at least one stand-in per frame.
    {
        pool_t pstand = {0};
        void *ms = mmap(NULL, LEN, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        memset(ms, 0x33, LEN);
        pool_builder_t pbs = {.mem = ms, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pstand, (const NVNmemoryPoolBuilder *)&pbs), "stand-in budget pool initialized");
        NVNtexture st[4] = {0};
        for (int i = 0; i < 4; i++) {
            h_nvnTextureBuilderSetDefaults(&tb);
            h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
            h_nvnTextureBuilderSetWidth(&tb, 16); h_nvnTextureBuilderSetHeight(&tb, 16);
            h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pstand, (ptrdiff_t)i * 4096);
            CHECK(h_nvnTextureInitialize(&st[i], &tb), "stand-in budget texture initialized");
            mtl_reg_tex(20 + i, (const tex_t *)&st[i], NULL);
        }
        uint64_t saved_budget = g_stand_budget_ns;
        int saved_over = g_walk_over;
        g_walk_over = 1;
        g_stand_budget_ns = 1;   // 1 ns: first stand_make() exhausts budget on this frame
        atomic_fetch_add(&g_cur_frame, 1);
        os_unfair_lock_lock(&g_rmu);
        uint64_t r0 = pool_stand(20, MTLTextureType2D);
        uint64_t r1 = pool_stand(21, MTLTextureType2D);
        uint64_t r2 = pool_stand(22, MTLTextureType2D);
        uint64_t r3 = pool_stand(23, MTLTextureType2D);
        uint32_t todo_after_walk = g_stand_todo_n;
        uint32_t forked = 0;
        pool_stand_scan(&forked);   // same frame: budget still exhausted, must not make more
        uint32_t todo_same_frame = g_stand_todo_n;
        int s21_same = g_treg[21].stand != NULL;
        os_unfair_lock_unlock(&g_rmu);
        CHECK(r0 != 0 && r1 == 0 && r2 == 0 && r3 == 0 && todo_after_walk >= 3,
              "pool_stand makes first stand-in and defers remaining IDs once time budget is hit");
        CHECK(todo_same_frame == todo_after_walk && !s21_same,
              "pool_stand_scan stops on same frame when stand-in time budget is exhausted");

        atomic_fetch_add(&g_cur_frame, 1);
        os_unfair_lock_lock(&g_rmu);
        pool_stand_scan(&forked);   // next frame: resets budget, makes 1 more (ID 21), defers 22..23
        int s21_next = g_treg[21].stand != NULL, s22_next = g_treg[22].stand != NULL;
        os_unfair_lock_unlock(&g_rmu);
        CHECK(s21_next && !s22_next, "next frame advances one stand-in under 1 ns budget and keeps rest deferred");

        g_stand_budget_ns = saved_budget;
        atomic_fetch_add(&g_cur_frame, 1);
        os_unfair_lock_lock(&g_rmu);
        pool_stand_scan(&forked);   // restored 4 ms budget drains remaining IDs 22..23
        int s22_done = g_treg[22].stand != NULL, s23_done = g_treg[23].stand != NULL;
        os_unfair_lock_unlock(&g_rmu);
        CHECK(s22_done && s23_done, "restored 4 ms stand-in budget drains remaining deferred IDs");

        g_walk_over = saved_over;
        for (int i = 0; i < 4; i++) { mtl_reg_tex(20 + i, NULL, NULL); h_nvnTextureFinalize(&st[i]); }
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pstand);
        munmap(ms, LEN);
    }

    // Submission-scoped serial-retirement isolation (g_sub_ser_gen / g_ser_live_gen):
    // concurrent texture finalization (own_note_retire) during a submission does not re-walk or fork pool tables,
    // while a live own_note() invalidates immediately and the next submission sees the retired serial.
    {
        pool_t psub = {0};
        void *ms = mmap(NULL, LEN, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        memset(ms, 0x44, LEN);
        pool_builder_t pbs = {.mem = ms, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&psub, (const NVNmemoryPoolBuilder *)&pbs), "sub-ser-gen pool initialized");
        NVNtexture tlive = {0}, tconcur = {0};
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetWidth(&tb, 16); h_nvnTextureBuilderSetHeight(&tb, 16);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&psub, 0);
        CHECK(h_nvnTextureInitialize(&tlive, &tb), "sub-ser-gen live tex initialized");
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&psub, 4096);
        CHECK(h_nvnTextureInitialize(&tconcur, &tb), "sub-ser-gen concurrent tex initialized");
        mtl_reg_tex(30, (const tex_t *)&tlive, NULL);
        mtl_reg_tex(31, (const tex_t *)&tconcur, NULL);
        // Materialize both textures and settle the pool table before starting the frozen submission
        (void)table();
        (void)table();
        mtl_sub_begin();
        uint64_t sg_snap = atomic_load(&g_ser_gen);
        mtl_sub_set_ser_gen(sg_snap);
        id<MTLBuffer> p0 = table_current();
        uint64_t kept0 = g_stat_pool_kept, patched0 = g_stat_pool_patched;
        // Concurrent texture release bumps g_ser_gen via own_note_retire without bumping g_ser_live_gen:
        // pool_gpu must hit the fast path without even entering pool_walk!
        h_nvnTextureFinalize(&tconcur);
        id<MTLBuffer> p1 = table_current();
        CHECK(p1 == p0 && g_stat_pool_kept == kept0 && g_stat_pool_patched == patched0,
              "concurrent texture finalization (own_note_retire) does not re-walk or fork pool table mid-submission");
        // Live own_note() bumps g_ser_live_gen and IS observed immediately even while g_sub_ser_gen is frozen
        own_note(((const tex_t *)&tlive)->serial);
        (void)table_current();
        CHECK(g_stat_pool_kept + g_stat_pool_patched == kept0 + patched0 + 1,
              "live own_note() (g_ser_live_gen bump) is observed immediately mid-submission");
        mtl_sub_set_ser_gen(0);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "sub-ser-gen submission completed");
        // Next submission sees the retired serial cleanly
        mtl_reg_tex(30, NULL, NULL); mtl_reg_tex(31, NULL, NULL);
        h_nvnTextureFinalize(&tlive);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&psub);
        munmap(ms, LEN);
    }

    defer_drain(); munmap(ma, LEN); munmap(mb, LEN); munmap(mc, LEN); munmap(md, LEN); munmap(me, LEN);
    printf("t_pool_notes: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
