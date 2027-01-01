// Render targets another one drew over (nvn_mtl.m's tu_pass, nvn_owner.m's own_alias_dead_locked): a shared render target goes once another target of its pool wrote its bytes after
// its last use and it has stayed unused for TU_IDLE. One read every frame stays, as does one nothing overlaps, one whose overlapping neighbour wrote before its last use, and one a pin
// holds. A released target's serial no longer resolves, its texture ID drops its view (a pool walk reads it as the dummy until a pass writes it), and its next use makes it again.
// Last, a pass over 4,000 covered targets (it prints the time).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static tex_t target(pool_t *pool, uint64_t serial, int64_t off, NVNformat format, unsigned w) {
    tex_t t = {.magic = MAGIC('T','E','X',0), .serial = serial, .pool = pool, .mem = pool->mem + off, .off = off};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = format, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE, .width = w, .height = w, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L); mtl_tex_init(&t); return t;
}
static int shared(id o) { os_unfair_lock_lock(&g_smu); int r = own_shared_locked(o); os_unfair_lock_unlock(&g_smu); return r; }
static int covered(id o) { own_use u; return tu_use_of(o, &u); }
static void at(uint32_t now) { g_tu_now = now; }
static void submissions(void) { atomic_fetch_add(&g_cur_frame, ALIAS_IDLE); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "submission completes"); mtl_sub_begin(); }   // past ALIAS_IDLE frames: no lookup found them lately
static void pass(uint32_t now) { submissions(); at(now); g_tu_last = now - 10; tu_pass(); }
static void drawn(id<MTLTexture> t) { tu_wrote(t); }

int main(void) { @autoreleasepool {
    mtl_init(); mtl_sub_begin(); g_tu_manual = 1;
    void *mem = NULL; posix_memalign(&mem, 16384, 64 << 20); memset(mem, 0, 64 << 20);
    pool_t pool = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_COMPRESSIBLE, .mem = mem, .size = 64 << 20};
    at(100);
    tex_t a = target(&pool, 97001, 0, NVN_FORMAT_RGBA8, 64), b = target(&pool, 97002, 0, NVN_FORMAT_R32F, 64);           // b over a's bytes
    tex_t c = target(&pool, 97003, 1 << 20, NVN_FORMAT_RGBA8, 64);                                                         // nothing over it
    tex_t d = target(&pool, 97004, 2 << 20, NVN_FORMAT_RGBA8, 64), e = target(&pool, 97005, 2 << 20, NVN_FORMAT_R32F, 64); // e over d, d read every frame
    tex_t f = target(&pool, 97006, 3 << 20, NVN_FORMAT_RGBA8, 64), g = target(&pool, 97007, 3 << 20, NVN_FORMAT_R32F, 64); // g over f, f pinned
    tex_t h = target(&pool, 97008, 4 << 20, NVN_FORMAT_RGBA8, 64), i = target(&pool, 97009, 4 << 20, NVN_FORMAT_R32F, 64); // i wrote before h was made, h drew over i
    id<MTLTexture> ta = tex_mtl(&a), tc = tex_mtl(&c), td = tex_mtl(&d), tf = tex_mtl(&f), ti = tex_mtl(&i);
    CHECK(ta && (ta.usage & MTLTextureUsageRenderTarget) && covered(ta), "a compressible render target of a GPU-only pool is covered");
    drawn(ta); drawn(tc); drawn(td); drawn(tf); drawn(ti);
    at(110);
    id<MTLTexture> tb = tex_mtl(&b), te = tex_mtl(&e), tg = tex_mtl(&g), th = tex_mtl(&h);
    CHECK(tb && tb != ta && shared(ta) && shared(tb), "another description over the bytes leaves the target a live object resolves to (the takeover)");
    drawn(tb); drawn(te); drawn(tg); drawn(th);
    mtl_tex_pin(f.serial);
    for (uint32_t now = 120; now <= 160; now += 10) { at(now); CHECK(tex_mtl(&d) == td, "the target read every frame resolves to its texture"); }
    {   // c's texture ID, bound (a use) and then not
        mtl_reg_tex(5, &a, NULL); mtl_reg_tex(6, &c, NULL);
        os_unfair_lock_lock(&g_rmu); void *va = NULL, *vc = NULL; at(100); tex_fast_rid(5, &va); at(160); tex_fast_rid(6, &vc); os_unfair_lock_unlock(&g_rmu);
        CHECK(va && vc, "the IDs have views");
    }
    pass(160);
    CHECK(!shared(ta) && !tex_get(a.serial), "a target drawn over and unused for TU_IDLE goes, with its serial entry");
    CHECK(pool_unwritten_target(&a), "a pool walk reads it as the dummy until a pass writes it");
    os_unfair_lock_lock(&g_rmu); CHECK(!g_treg[5].view, "its texture ID dropped its view"); CHECK(g_treg[6].view != NULL, "an ID of a target that stays keeps its view"); os_unfair_lock_unlock(&g_rmu);
    CHECK(shared(tb) && tex_get(b.serial) == tb, "the target that drew over it stays (written after nothing over it)");
    CHECK(shared(tc), "a target nothing overlaps stays");
    CHECK(shared(td), "a target read every frame stays");
    CHECK(shared(tf) && tex_get(f.serial) == tf, "a pinned target stays");
    CHECK(shared(th), "a target whose neighbour wrote before its last use stays");
    CHECK(!shared(ti), "and the neighbour it drew over goes");
    CHECK(g_tu_n == 2 && g_tu_pinned == 1, "two released, one kept by a pin");
    mtl_tex_unpin(f.serial);
    at(170);
    id<MTLTexture> ta2 = tex_mtl(&a); drawn(ta2);
    CHECK(ta2 && ta2 != ta && shared(ta2) && tex_get(a.serial) == ta2 && covered(ta2), "drawn into again, it is made again and covered");
    CHECK(g_tu_remade == 1, "and counted as made again");
    pass(175);
    CHECK(!shared(tb) && shared(ta2), "b goes in turn: a2 drew over its bytes after its last use");
    CHECK(!shared(tf) && shared(tg), "unpinned, the target drawn over goes");
    os_unfair_lock_lock(&g_smu); char why[256] = ""; int ok = own_check_locked(why, sizeof why); os_unfair_lock_unlock(&g_smu);
    CHECK(ok, why);
    {   // An overwrite within a resolution family reuses the same heap. An independent writer can still replace its backing.
        const int64_t off = 5 << 20;
        at(180);
        tex_t big = target(&pool, 97010, off, NVN_FORMAT_RGBA8, 512), small = target(&pool, 97011, off, NVN_FORMAT_RGBA8, 128);
        id<MTLTexture> large_view = tex_mtl(&big); drawn(large_view);
        at(195);
        id<MTLTexture> small_view = tex_mtl(&small); drawn(small_view);
        CHECK(large_view != small_view && large_view.heap && large_view.heap == small_view.heap, "both descriptions share a resolution heap");
        pass(235);
        CHECK(shared(large_view) && tex_get(big.serial) == large_view, "a write to the same allocation keeps the inactive descriptor");
        at(240);
        tex_t other = target(&pool, 97012, off + (256 << 10), NVN_FORMAT_R32F, 128);
        id<MTLTexture> writer = tex_mtl(&other); drawn(writer);
        CHECK(writer.heap != large_view.heap, "the writer has independently allocated overlapping storage");
        pass(270);
        CHECK(!shared(large_view) && shared(small_view), "an independent write in a later cell reclaims only the overlapping descriptor");
        mtl_tex_release(&big); mtl_tex_release(&small); mtl_tex_release(&other);
    }
    {   // Non-COMPRESSIBLE and IMAGE GPU-only writable textures: tracked by tu_pass and evicted while live when no bindless image pool is active,
        // marking evicted treg entries so pool_walk keeps them dummy instead of remaking them, plus tu_upgrade across tex_upgrade and NvPkg range takeover.
        const int64_t off = 6 << 20;
        at(280);
        tex_t nc_a = target(&pool, 97020, off, NVN_FORMAT_RGBA8, 64);
        nc_a.d.flags = 0;   // non-COMPRESSIBLE
        tex_t nc_b = target(&pool, 97021, off, NVN_FORMAT_R32F, 64);
        nc_b.d.flags = 0;   // non-COMPRESSIBLE writer
        tex_t im_a = target(&pool, 97026, off + (256 << 10), NVN_FORMAT_RGBA8, 64);
        im_a.d.flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE | NVN_TEXTURE_FLAGS_IMAGE;
        tex_t im_b = target(&pool, 97027, off + (256 << 10), NVN_FORMAT_R32F, 64);
        im_b.d.flags = NVN_TEXTURE_FLAGS_IMAGE;
        id<MTLTexture> t_nca = tex_mtl(&nc_a); drawn(t_nca);
        id<MTLTexture> t_ima = tex_mtl(&im_a); drawn(t_ima);
        CHECK(t_nca && covered(t_nca), "non-COMPRESSIBLE writable GPU-only texture is tracked by tu_pass");
        CHECK(t_ima && covered(t_ima), "IMAGE writable GPU-only texture is tracked by tu_pass");
        mtl_reg_tex(12, &nc_a, NULL);
        os_unfair_lock_lock(&g_rmu); void *v12 = NULL; tex_fast_rid(12, &v12); os_unfair_lock_unlock(&g_rmu);
        CHECK(v12 != NULL, "non-COMPRESSIBLE target registered at ID 12 has a view");
        at(285);
        id<MTLTexture> t_ncb = tex_mtl(&nc_b); drawn(t_ncb);
        id<MTLTexture> t_imb = tex_mtl(&im_b); drawn(t_imb);
        uint64_t saved_ipool_builds0 = g_stat_ipool_builds;
        g_stat_ipool_builds = 0;
        pass(320);
        CHECK(!shared(t_nca) && !tex_get(nc_a.serial) && shared(t_ncb), "overwritten live non-COMPRESSIBLE target is evicted when no bindless image pool is active");
        CHECK(!shared(t_ima) && !tex_get(im_a.serial) && shared(t_imb), "overwritten live COMPRESSIBLE|IMAGE target is evicted when no bindless image pool is active");
        os_unfair_lock_lock(&g_rmu);
        CHECK(g_treg[12].view == NULL && g_treg[12].evicted == 1, "evicted non-COMPRESSIBLE target drops view and marks treg evicted");
        int gone12 = 0, left12 = 0, lreq12 = 0, tr12 = 0, dead12 = 0;
        uint64_t pe12 = pool_entry(0, MTLTextureType2D, NVN_DPF_FLOAT, 12, UINT64_MAX, &gone12, &left12, &lreq12, &tr12, &dead12, NULL);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(pe12 == 0 && !tex_get(nc_a.serial), "pool_entry keeps evicted non-COMPRESSIBLE GPU-only target dummy without remaking it");
        g_stat_ipool_builds = saved_ipool_builds0;
        mtl_reg_tex(12, NULL, NULL);
        mtl_tex_release(&nc_a); mtl_tex_release(&im_a); mtl_tex_release(&im_b);
        // Upgraded texture retains tu_pass coverage via tu_upgrade
        id<MTLTexture> t_up = tex_upgrade_pfv(&nc_b, t_ncb, MTLPixelFormatR32Uint);
        CHECK(t_up && t_up != t_ncb && covered(t_up), "tex_upgrade transfers tu_pass coverage to the upgraded texture");
        mtl_tex_release(&nc_b);
        // NvPkg upload over an idle unheld g_alias texture's pool range evicts the dead g_alias texture
        void *cmem = NULL; posix_memalign(&cmem, 16384, 1 << 20); memset(cmem, 0, 1 << 20);
        pool_t cpool = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .mem = cmem, .size = 1 << 20};
        mtl_pool_add(cmem, cpool.size); nvn_dirty_add_range(cmem, cpool.size);
        tex_t ga = {.magic = MAGIC('T','E','X',0), .serial = 97022, .pool = &cpool, .mem = cmem, .off = 0};
        ga.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE, .width = 64, .height = 64, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&ga.d, &ga.L); mtl_tex_init(&ga);
        id<MTLTexture> t_ga = tex_mtl(&ga);
        CHECK(t_ga && shared(t_ga), "GPU texture in CPU-visible pool published to sharing table");
        mtl_tex_release(&ga);
        submissions();   // advance ALIAS_IDLE frames so t_ga is idle and unheld
        tex_t pk_over = {.magic = MAGIC('T','E','X',0), .has_layout = 1, .serial = 97023, .pool = &cpool, .mem = cmem, .off = 0};
        pk_over.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 64, .height = 64, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&pk_over.d, &pk_over.L); mtl_tex_init(&pk_over);
        id<MTLTexture> t_pk = tex_mtl(&pk_over);
        CHECK(t_pk && !shared(t_ga), "NvPkg upload over the same storage evicts idle unheld g_alias texture");
        mtl_tex_release(&pk_over);
        mtl_alias_drop_pool(&cpool); nvn_dirty_remove_range(cmem); mtl_pool_del(cmem); free(cmem);
        // Live COMPRESSIBLE ShaderWrite target is spared by tu_pass while bindless image pools are active (preventing an img_pool_elem 3 s churn loop),
        // and evicted cleanly once finalized (including when a retired/late lookup still holds it in g_ghost).
        at(290);
        tex_t ip_a = target(&pool, 97024, 7 << 20, NVN_FORMAT_RGBA8, 64);
        ip_a.d.flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE | NVN_TEXTURE_FLAGS_IMAGE;
        tex_t ip_b = target(&pool, 97025, 7 << 20, NVN_FORMAT_R32F, 64);
        id<MTLTexture> t_ipa = tex_mtl(&ip_a); drawn(t_ipa);
        at(295);
        id<MTLTexture> t_ipb = tex_mtl(&ip_b); drawn(t_ipb);
        uint64_t saved_ipool_builds = g_stat_ipool_builds;
        g_stat_ipool_builds = 1;
        pass(330);
        CHECK(shared(t_ipa), "live COMPRESSIBLE ShaderWrite target stays while bindless image pools are active");
        mtl_tex_release(&ip_a);
        tex_put(ip_a.serial, t_ipa);   // finalized serial still held in g_ghost
        CHECK(!own_live_ref(ip_a.serial) && own_peek_ref(ip_a.serial) == (__bridge const void *)t_ipa, "finalized ShaderWrite target sits in g_ghost");
        pass(340);
        CHECK(!shared(t_ipa) && !own_peek_ref(ip_a.serial) && shared(t_ipb), "finalized ShaderWrite target in g_ghost is still evicted by tu_pass");
        g_stat_ipool_builds = saved_ipool_builds;
        mtl_tex_release(&ip_b);
    }
    {   // Residency-budget pressure (mem_trim -> tu_pass_pressure): evicts drawn-over targets well before TU_IDLE (3 s),
        // escalates immediately from 85% warn to 92% critical, keeps pool_mark_off disabled at >=75%, and honors the skipped-mark probe floor.
        uint64_t real_ws = (uint64_t)g_dev.recommendedMaxWorkingSetSize;
        uint64_t saved_res = atomic_load(&g_res_alloc_bytes);
        uint32_t saved_bt_last = g_budget_trim_last, saved_tu_last = g_tu_last, saved_tu_now = g_tu_now;
        int saved_bt_lv = g_budget_trim_lv;
        int saved_pm_skip = g_pm_skipped_since_tu; uint32_t saved_pm_tu = g_pm_probe_tu;
        uint64_t saved_pm_until = atomic_load(&g_pm_on_until), saved_frame = atomic_load(&g_cur_frame);
        (void)pool_seen_gpu();
        atomic_store(&g_pm_on_until, 0);
        atomic_store(&g_cur_frame, 1001);   // non-probe frame
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 76ull);
        CHECK(!pool_mark_off(), "pool_mark_off stays disabled at >=75% working set");

        // At 74% (bp == 0), tu_tick_step keeps TU_IDLE (3 s); at 76% (bp == 1), it uses the 0.5 s warn cutoff
        // without waiting for 85% mem_trim, while sparing targets still below 0.5 s (critical-only 0.2 s).
        {
            g_pm_skipped_since_tu = 0; g_pm_probe_tu = 0;
            g_budget_trim_last = 0; g_budget_trim_lv = 0;
            at(390);
            tex_t t1a = target(&pool, 97026, (6 << 20) + (512 << 10), NVN_FORMAT_RGBA8, 64), t1b = target(&pool, 97027, (6 << 20) + (512 << 10), NVN_FORMAT_R32F, 64);
            id<MTLTexture> mt1a = tex_mtl(&t1a); drawn(mt1a);
            at(391);
            id<MTLTexture> mt1b = tex_mtl(&t1b); drawn(mt1b);
            at(393);
            tex_t t2a = target(&pool, 97028, (6 << 20) + (640 << 10), NVN_FORMAT_RGBA8, 64), t2b = target(&pool, 97029, (6 << 20) + (640 << 10), NVN_FORMAT_R32F, 64);
            id<MTLTexture> mt2a = tex_mtl(&t2a); drawn(mt2a);
            at(394);
            id<MTLTexture> mt2b = tex_mtl(&t2b); drawn(mt2b);
            atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "bp==1 tick setup submission completes");
            mtl_sub_begin();
            at(396);   // t1a idle 0.6 s (>= 0.5 s warn, < 3 s), t2a idle 0.3 s (< 0.5 s warn)
            g_tu_last = 385;
            atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 74ull);
            tu_tick_step();
            CHECK(shared(mt1a) && shared(mt2a), "74% (bp==0) tu_tick_step keeps 0.6 s idle target under 3 s TU_IDLE");
            g_tu_last = 385;
            atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 76ull);
            tu_tick_step();
            CHECK(!shared(mt1a) && shared(mt1b) && shared(mt2a) && g_budget_trim_lv == 0,
                  "76% (bp==1) tu_tick_step evicts 0.6 s drawn-over target while sparing 0.3 s target and without triggering 85% mem_trim");
            mtl_tex_release(&t1a); mtl_tex_release(&t1b); mtl_tex_release(&t2a); mtl_tex_release(&t2b);
        }

        g_pm_skipped_since_tu = 0; g_pm_probe_tu = 0;
        g_budget_trim_last = 0; g_budget_trim_lv = 0;
        at(400);
        tex_t pa = target(&pool, 97030, 7 << 20, NVN_FORMAT_RGBA8, 64), pb = target(&pool, 97031, 7 << 20, NVN_FORMAT_R32F, 64);
        id<MTLTexture> t_pa = tex_mtl(&pa); drawn(t_pa);
        at(401);
        id<MTLTexture> t_pb = tex_mtl(&pb); drawn(t_pb);
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "warn setup submission completes");
        at(406);   // only 0.6 s idle (< TU_IDLE = 3 s, >= TU_IDLE_WARN_DS = 0.5 s)
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 86ull);
        mtl_sub_begin();   // triggers mem_trim (bp == 2 warn)
        CHECK(!shared(t_pa) && shared(t_pb) && g_budget_trim_lv == 2, "86% budget mem_trim evicts drawn-over render target at 0.6 s idle");
        // Eviction inside mem_trim (outside open submission) stamps g_fence, so already-completed GPU work drains immediately in the same trim.
        pthread_mutex_lock(&g_deferred_mu); unsigned long pa_wait = (unsigned long)g_deferred.count; pthread_mutex_unlock(&g_deferred_mu);
        os_unfair_lock_lock(&g_rh_lk); unsigned pa_rh = g_rh_n; os_unfair_lock_unlock(&g_rh_lk);
        CHECK(pa_wait == 0 && pa_rh == 0, "mem_trim retires evicted targets behind g_fence and drains them + heaps in the same commit");

        // Escalate 86% -> 93% within 0.3 s (well inside 10 s warn cooldown) and 3 frames (< ALIAS_IDLE = 8, >= TU_ALIAS_IDLE_CRIT = 2)
        tex_t ca = target(&pool, 97032, (7 << 20) + (128 << 10), NVN_FORMAT_RGBA16F, 64), cb = target(&pool, 97033, (7 << 20) + (128 << 10), NVN_FORMAT_R32F, 64);
        tex_t la = target(&pool, 97034, (7 << 20) + (256 << 10), NVN_FORMAT_RGBA8, 64), lb = target(&pool, 97035, (7 << 20) + (256 << 10), NVN_FORMAT_R32F, 64);
        id<MTLTexture> t_ca = tex_mtl(&ca); drawn(t_ca);
        id<MTLTexture> t_la = tex_mtl(&la); drawn(t_la);
        at(407);
        id<MTLTexture> t_cb = tex_mtl(&cb); drawn(t_cb);
        id<MTLTexture> t_lb = tex_mtl(&lb); drawn(t_lb);
        atomic_fetch_add(&g_cur_frame, 3);
        at(409);   // 0.3 s idle (< 0.5 s warn, >= 0.2 s critical)
        CHECK(tex_mtl(&la) == t_la, "active neighbor target refreshed on current frame");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "critical setup submission completes");
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 93ull);
        mtl_sub_begin();   // escalates immediately from bp==2 to bp==3
        CHECK(!shared(t_ca) && shared(t_cb) && shared(t_la) && g_budget_trim_lv == 3, "93% escalation fires immediately and evicts 0.3 s / 3-frame dead target while keeping active target");

        // Probe safety floor: when shader read marks were skipped since t=415, a target used at t=420 is spared at t=426 (floor 13 ds) until a newer mark-ON frame runs.
        atomic_store(&g_res_alloc_bytes, saved_res);
        at(420);
        tex_t sa = target(&pool, 97036, (7 << 20) + (512 << 10), NVN_FORMAT_RGBA8, 64), sb = target(&pool, 97037, (7 << 20) + (512 << 10), NVN_FORMAT_R32F, 64);
        id<MTLTexture> t_sa = tex_mtl(&sa); drawn(t_sa);
        at(421);
        id<MTLTexture> t_sb = tex_mtl(&sb); drawn(t_sb);
        submissions();
        at(426);
        g_pm_skipped_since_tu = 1; g_pm_probe_tu = 415;
        (void)tu_pass_pressure(1);
        CHECK(shared(t_sa), "tu_pass_pressure respects skipped-mark probe safety floor");
        g_pm_probe_tu = 425;   // mark-ON frame ran at 425 -> floor = 3 ds, sa idle 6 ds >= 3
        (void)tu_pass_pressure(1);
        CHECK(!shared(t_sa) && shared(t_sb), "tu_pass_pressure evicts once mark-ON probe is recent");

        // In-flight GPU read mark (gated fence): crossing 76% -> 93% must NOT advance g_pm_probe_tu until the
        // complete mark-ON frame finishes on the GPU, preserving live target ID 27 while still evicting older dead targets.
        {
            const int tid = 27;
            pm_probe_sync(); g_pm_pend_head = 0; g_pm_pend_n = 0;
            g_pm_cur_open = 0; g_pm_cur_on = 0; g_pm_cur_skip = 0; g_pm_cur_fence = 0; g_pm_cur_tu = 0; g_pm_sub_on = 0;
            at(400);
            tex_t old_a = target(&pool, 97038, (7 << 20) + (640 << 10), NVN_FORMAT_RGBA8, 64), old_b = target(&pool, 97039, (7 << 20) + (640 << 10), NVN_FORMAT_R32F, 64);
            id<MTLTexture> t_olda = tex_mtl(&old_a); drawn(t_olda);
            at(401);
            id<MTLTexture> t_oldb = tex_mtl(&old_b); drawn(t_oldb);

            at(420);
            tex_t live_a = target(&pool, 97040, (7 << 20) + (768 << 10), NVN_FORMAT_RGBA8, 64), live_b = target(&pool, 97041, (7 << 20) + (768 << 10), NVN_FORMAT_R32F, 64);
            tex_t dead_a = target(&pool, 97042, (7 << 20) + (896 << 10), NVN_FORMAT_RGBA8, 64), dead_b = target(&pool, 97043, (7 << 20) + (896 << 10), NVN_FORMAT_R32F, 64);
            id<MTLTexture> t_livea = tex_mtl(&live_a); drawn(t_livea);
            id<MTLTexture> t_deada = tex_mtl(&dead_a); drawn(t_deada);
            mtl_reg_tex(tid, &live_a, NULL);
            os_unfair_lock_lock(&g_rmu); void *v27 = NULL; tex_fast_rid(tid, &v27); os_unfair_lock_unlock(&g_rmu);
            CHECK(v27 != NULL, "texture ID 27 starts with a live view");
            at(421);
            id<MTLTexture> t_liveb = tex_mtl(&live_b); drawn(t_liveb);
            id<MTLTexture> t_deadb = tex_mtl(&dead_b); drawn(t_deadb);
            submissions();   // settle setup targets and move past ALIAS_IDLE frames

            // Clear any prior seen bit for ID 27 so only the gated GPU write can stamp it.
            os_unfair_lock_lock(&g_rmu); pool_seen_clear(tid); os_unfair_lock_unlock(&g_rmu);
            g_pm_skipped_since_tu = 1;
            g_pm_probe_tu = 420;   // last completed mark-ON probe was at t=420

            // Frame 1100 at t=426, 76% budget: pool_mark_off() selects marks-ON, GPU write to g_seen_buf is gated on `gate`.
            id<MTLSharedEvent> gate = [g_dev newSharedEvent];
            id<MTLBuffer> bit_src = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
            *(uint32_t *)bit_src.contents = 1u << (tid & 31);
            res_add(bit_src); res_commit();
            at(426);
            atomic_store(&g_cur_frame, 1100);
            atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 76ull);
            CHECK(!pool_mark_off(), "76% budget selects marks-ON pipeline");
            CHECK(g_pm_probe_tu == 420, "selecting marks-ON pipeline does not advance g_pm_probe_tu before GPU completion");
            mtl_wait_gl_event((__bridge void *)gate, 1);
            NSUInteger seen_off = ((NSUInteger)seen_sec(MTLTextureType2D) * POOL_SEEN_WORDS + ((unsigned)tid >> 5)) * sizeof(uint32_t);
            enc_b_copy_buffer(blit_open(), bit_src, 0, g_seen_buf, seen_off, sizeof(uint32_t));
            uint64_t probe_fence = mtl_sub_commit();
            CHECK(mtl_completed_fence() < probe_fence, "gated probe submission stays in flight");

            // Frame 1101 at t=426, 93% critical pressure while probe_fence is still in flight:
            // floor stays (426 - 420) + 2 = 8 ds, sparing ID 27 (idle 6 ds) while evicting old_a (idle 26 ds).
            atomic_store(&g_cur_frame, 1101);
            g_budget_trim_lv = 2; g_budget_trim_last = 426;
            atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 93ull);
            mtl_sub_begin();   // escalates bp 2 -> 3 and runs mem_trim -> tu_pass_pressure(1)
            CHECK(g_pm_probe_tu == 420, "in-flight probe fence keeps g_pm_probe_tu at previous completed probe");
            CHECK(shared(t_livea) && tex_get(live_a.serial) == t_livea, "pressure trim spares target whose read mark is in flight");
            os_unfair_lock_lock(&g_rmu); CHECK(g_treg[tid].view != NULL, "texture ID 27 keeps its view while read mark is in flight"); os_unfair_lock_unlock(&g_rmu);
            CHECK(!shared(t_olda) && shared(t_oldb), "pressure trim still evicts older dead targets beyond the completed-probe floor");
            CHECK(shared(t_deada), "dead target within completed-probe floor waits for probe completion");

            // Complete probe_fence: bit 27 arrives in g_seen_buf and g_pm_probe_tu relaxes to 426.
            gate.signaledValue = 1;
            CHECK(mtl_wait(probe_fence, 5000000000ull), "gated probe submission completes once signaled");
            (void)tu_pass_pressure(1);
            CHECK(g_pm_probe_tu == 426 && !g_pm_skipped_since_tu, "completed mark-ON frame advances g_pm_probe_tu and clears g_pm_skipped_since_tu");
            CHECK(shared(t_livea) && tex_get(live_a.serial) == t_livea, "live target stays after completed probe delivers its read mark");
            os_unfair_lock_lock(&g_rmu); CHECK(g_treg[tid].view != NULL, "texture ID 27 keeps its view after completed probe"); os_unfair_lock_unlock(&g_rmu);
            CHECK(!shared(t_deada) && shared(t_deadb), "unread dead target evicts once the mark-ON probe completes");

            // Mid-frame partial submission: a completed submission within the same frame must not advance g_pm_probe_tu
            // until the frame closes (later submissions in that frame have not run yet).
            at(430);
            atomic_store(&g_cur_frame, 1110);
            atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 76ull);
            CHECK(!pool_mark_off(), "frame 1110 sub 1 marks ON");
            uint64_t f_mid = mtl_sub_commit();
            CHECK(mtl_wait(f_mid, 5000000000ull), "frame 1110 sub 1 completes");
            mtl_sub_begin();   // still frame 1110 (sub 2)
            CHECK(g_pm_probe_tu == 426, "g_pm_probe_tu does not advance mid-frame before frame 1110 ends");
            atomic_store(&g_cur_frame, 1111);
            pm_probe_sync();
            CHECK(g_pm_probe_tu == 430, "g_pm_probe_tu advances once frame 1110 ends and its fence is complete");

            // Partial-skip frame: skipping marks in sub 1 disqualifies the frame even if sub 2 turns marks ON.
            at(435);
            atomic_store(&g_cur_frame, 1120);
            atomic_store(&g_res_alloc_bytes, 0);
            CHECK(pool_mark_off() == 1, "frame 1120 sub 1 skips marks below 75%");
            atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 76ull);
            CHECK(!pool_mark_off(), "frame 1120 sub 2 turns marks ON at 76%");
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "frame 1120 completes");
            atomic_store(&g_cur_frame, 1121);
            mtl_sub_begin();
            CHECK(g_pm_probe_tu == 430, "partial-skip frame is not promoted as a complete mark-ON probe");

            // Speculative precompile (g_pso_pred == 1) must not mutate probe state or g_pm_skipped_since_tu.
            at(440);
            atomic_store(&g_cur_frame, 1130);
            int saved_skip_flag = g_pm_skipped_since_tu;
            g_pm_skipped_since_tu = 0;
            g_pso_pred = 1;
            atomic_store(&g_res_alloc_bytes, 0);
            CHECK(pool_mark_off() == 1 && !g_pm_skipped_since_tu, "g_pso_pred does not set g_pm_skipped_since_tu");
            atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 76ull);
            CHECK(!pool_mark_off(), "g_pso_pred returns marks-ON at 76%");
            g_pso_pred = 0;
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "frame 1130 completes");
            atomic_store(&g_cur_frame, 1131);
            mtl_sub_begin();
            CHECK(g_pm_probe_tu == 430, "g_pso_pred calls do not promote a probe frame");
            g_pm_skipped_since_tu = saved_skip_flag;

            // Pipelined multi-frame completion: two mark-ON frames in flight advance g_pm_probe_tu in order without starvation.
            id<MTLSharedEvent> gate1 = [g_dev newSharedEvent], gate2 = [g_dev newSharedEvent];
            at(445);
            atomic_store(&g_cur_frame, 1140);
            atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 76ull);
            CHECK(!pool_mark_off(), "pipelined frame 1140 marks ON");
            mtl_wait_gl_event((__bridge void *)gate1, 1);
            uint64_t f1140 = mtl_sub_commit();
            at(446);
            atomic_store(&g_cur_frame, 1141);
            mtl_sub_begin();
            CHECK(!pool_mark_off(), "pipelined frame 1141 marks ON while 1140 is in flight");
            mtl_wait_gl_event((__bridge void *)gate2, 1);
            uint64_t f1141 = mtl_sub_commit();
            atomic_store(&g_cur_frame, 1142);
            mtl_sub_begin();
            CHECK(g_pm_probe_tu == 430, "neither pipelined frame advances g_pm_probe_tu while both are in flight");
            gate1.signaledValue = 1;
            CHECK(mtl_wait(f1140, 5000000000ull), "pipelined frame 1140 completes");
            pm_probe_sync();
            CHECK(g_pm_probe_tu == 445, "completing frame 1140 advances g_pm_probe_tu while frame 1141 stays in flight");
            gate2.signaledValue = 1;
            CHECK(mtl_wait(f1141, 5000000000ull), "pipelined frame 1141 completes");
            pm_probe_sync();
            CHECK(g_pm_probe_tu == 446 && !g_pm_skipped_since_tu, "completing frame 1141 advances g_pm_probe_tu to 446");

            // Critical mem_trim GPU drain: when residency is >= 92% and >= 32 MB of evicted targets wait behind an in-flight GPU submission,
            // mem_trim waits for g_fence, drains g_deferred, releases the texture's placement heap via rh_trim_n(1), drops g_res before returning,
            // and credits g_mp_freed once for the reclaimed heap (without double-counting the placed texture).
            {
                const int64_t boff = 16 << 20;   // 16..48 MB of the 64 MB pool
                at(460);
                tex_t big_a = target(&pool, 97050, boff, NVN_FORMAT_RGBA16F, 2048);   // 32 MB render target
                tex_t big_b = target(&pool, 97051, boff, NVN_FORMAT_RGBA8, 2048);     // 16 MB writer over big_a
                uint64_t big_heap_sz = 0;
                @autoreleasepool {
                    id<MTLTexture> t_biga = tex_mtl(&big_a); drawn(t_biga);
                    at(461);
                    id<MTLTexture> t_bigb = tex_mtl(&big_b); drawn(t_bigb);
                    CHECK(t_biga && t_biga.heap && t_bigb, "32 MB target and overlapping writer allocated on placement heaps");
                    big_heap_sz = t_biga.heap.size;
                }
                rh_trim_n(1, NULL);
                res_commit();
                uint64_t res_before = atomic_load(&g_res_alloc_bytes);
                atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
                // Keep big_a/big_b's setup submission briefly in flight on a separate thread-signaled event (~20 ms) while mem_trim runs at 93%.
                id<MTLSharedEvent> drain_gate = [g_dev newSharedEvent];
                mtl_wait_gl_event((__bridge void *)drain_gate, 1);
                uint64_t f_big = mtl_sub_commit();
                CHECK(mtl_completed_fence() < f_big, "critical-drain setup submission starts in flight");
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
                    drain_gate.signaledValue = 1;
                });
                at(465);
                g_budget_trim_lv = 2; g_budget_trim_last = 465;
                g_pm_skipped_since_tu = 0;
                uint64_t mp_freed_before = atomic_load(&g_mp_freed);
                atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 93ull);
                mtl_sub_begin();   // escalates bp 2 -> 3, evicts 32 MB big_a, waits for f_big, drains g_deferred + g_rh + g_res
                uint64_t res_after = atomic_load(&g_res_alloc_bytes);
                uint64_t mp_freed_delta = atomic_load(&g_mp_freed) - mp_freed_before;
                pthread_mutex_lock(&g_deferred_mu); unsigned long big_wait = (unsigned long)g_deferred.count; pthread_mutex_unlock(&g_deferred_mu);
                os_unfair_lock_lock(&g_rh_lk); unsigned big_rh = g_rh_n; os_unfair_lock_unlock(&g_rh_lk);
                CHECK(tex_get(big_a.serial) == nil && tex_get(big_b.serial) != nil, "critical mem_trim evicts 32 MB overwritten target while keeping writer");
                CHECK(mtl_completed_fence() >= f_big && big_wait == 0 && big_rh == 0 && res_after + (32ull << 20) <= res_before, "critical mem_trim drains in-flight GPU work and frees >=32 MB placement heap from g_res before returning");
                CHECK(big_heap_sz >= (32ull << 20) && mp_freed_delta == big_heap_sz && g_tu_last == 465,
                      "critical mem_trim counts reclaimed placement heap once in g_mp_freed and updates g_tu_last");
                mtl_tex_release(&big_a); mtl_tex_release(&big_b);
            }

            // Pre-evicted placed target in g_deferred: when an earlier pass (tu_tick_step or a prior warn trim) already evicted a >=32 MB
            // placed target behind an in-flight fence before critical mem_trim runs, pend_bytes must count its unique placement heap so
            // critical mem_trim still waits, drains g_deferred + g_rh + g_res, and counts the reclaimed heap once in g_mp_freed.
            {
                const int64_t poff = 32 << 20;   // 32..64 MB of the 64 MB pool (disjoint from big_b at 16..32 MB)
                at(470);
                tex_t pre_a = target(&pool, 97052, poff, NVN_FORMAT_RGBA16F, 2048);   // 32 MB render target
                tex_t pre_b = target(&pool, 97053, poff, NVN_FORMAT_RGBA8, 2048);     // 16 MB writer over pre_a
                uint64_t pre_heap_sz = 0;
                @autoreleasepool {
                    id<MTLTexture> t_prea = tex_mtl(&pre_a); drawn(t_prea);
                    at(471);
                    id<MTLTexture> t_preb = tex_mtl(&pre_b); drawn(t_preb);
                    CHECK(t_prea && t_prea.heap && t_preb, "pre-eviction test target and writer allocated on placement heaps");
                    pre_heap_sz = t_prea.heap.size;
                }
                rh_trim_n(1, NULL);
                res_commit();
                uint64_t res_before = atomic_load(&g_res_alloc_bytes);
                atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
                id<MTLSharedEvent> pre_gate = [g_dev newSharedEvent];
                mtl_wait_gl_event((__bridge void *)pre_gate, 1);
                uint64_t f_pre = mtl_sub_commit();
                CHECK(mtl_completed_fence() < f_pre, "pre-eviction setup submission starts in flight");
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
                    pre_gate.signaledValue = 1;
                });
                at(475);
                g_tu_last = 465;
                g_pm_skipped_since_tu = 0;
                atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 93ull);
                // Periodic pass runs before critical mem_trim and moves pre_a into g_deferred behind in-flight f_pre.
                tu_tick_step();
                pthread_mutex_lock(&g_deferred_mu); unsigned long pre_queued = (unsigned long)g_deferred.count; pthread_mutex_unlock(&g_deferred_mu);
                CHECK(tex_get(pre_a.serial) == nil && tex_get(pre_b.serial) != nil && pre_queued > 0 && mtl_completed_fence() < f_pre,
                      "earlier tu_tick_step evicts 32 MB placed target into g_deferred while f_pre is still in flight");
                // Critical re-trim fires 1 s after previous trim (g_budget_trim_last == 465): tu_pass_pressure finds 0 new targets,
                // so pend_bytes must recognize pre_a's placement heap in g_deferred and drain f_pre.
                g_budget_trim_lv = 3; g_budget_trim_last = 465;
                uint64_t mp_freed_before = atomic_load(&g_mp_freed);
                atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 93ull);
                mtl_sub_begin();
                uint64_t res_after = atomic_load(&g_res_alloc_bytes);
                uint64_t mp_freed_delta = atomic_load(&g_mp_freed) - mp_freed_before;
                pthread_mutex_lock(&g_deferred_mu); unsigned long pre_wait = (unsigned long)g_deferred.count; pthread_mutex_unlock(&g_deferred_mu);
                os_unfair_lock_lock(&g_rh_lk); unsigned pre_rh = g_rh_n; os_unfair_lock_unlock(&g_rh_lk);
                CHECK(mtl_completed_fence() >= f_pre && pre_wait == 0 && pre_rh == 0 && res_after + (32ull << 20) <= res_before,
                      "critical mem_trim counts pre-evicted placement heap in g_deferred, waits for f_pre, and drops g_res");
                CHECK(pre_heap_sz >= (32ull << 20) && mp_freed_delta == pre_heap_sz,
                      "critical mem_trim counts pre-evicted reclaimed placement heap once in g_mp_freed");
                mtl_tex_release(&pre_a); mtl_tex_release(&pre_b);
            }

            mtl_reg_tex(tid, NULL, NULL);
            defer_obj_release(bit_src);
            mtl_tex_release(&old_a); mtl_tex_release(&old_b);
            mtl_tex_release(&live_a); mtl_tex_release(&live_b);
            mtl_tex_release(&dead_a); mtl_tex_release(&dead_b);
            atomic_store(&g_res_alloc_bytes, saved_res);
            pm_probe_sync(); g_pm_pend_head = 0; g_pm_pend_n = 0;
            g_pm_cur_open = 0; g_pm_cur_on = 0; g_pm_cur_skip = 0; g_pm_cur_fence = 0; g_pm_cur_tu = 0; g_pm_sub_on = 0;
        }

        mtl_tex_release(&pa); mtl_tex_release(&pb); mtl_tex_release(&ca); mtl_tex_release(&cb);
        mtl_tex_release(&la); mtl_tex_release(&lb); mtl_tex_release(&sa); mtl_tex_release(&sb);
        g_budget_trim_last = saved_bt_last; g_budget_trim_lv = saved_bt_lv;
        g_tu_last = saved_tu_last; g_tu_now = saved_tu_now;
        g_pm_skipped_since_tu = saved_pm_skip; g_pm_probe_tu = saved_pm_tu;
        atomic_store(&g_pm_on_until, saved_pm_until); atomic_store(&g_cur_frame, saved_frame);
        mp_census_drain();
        os_unfair_lock_lock(&g_smu); char why2[256] = ""; int ok2 = own_check_locked(why2, sizeof why2); os_unfair_lock_unlock(&g_smu);
        CHECK(ok2, why2);
    }
    {   // The cost: 4,000 covered targets in 2,000 overlapping pairs, half of them released
        enum { N = 2000 }; static tex_t ts[2 * N];
        at(300);
        for (int k = 0; k < N; k++) { ts[2 * k] = target(&pool, 98000 + 2 * k, (8 << 20) + ((int64_t)k << 14), NVN_FORMAT_RGBA8, 32); drawn(tex_mtl(&ts[2 * k])); }
        at(310);
        for (int k = 0; k < N; k++) { ts[2 * k + 1] = target(&pool, 98001 + 2 * k, (8 << 20) + ((int64_t)k << 14), NVN_FORMAT_R32F, 32); drawn(tex_mtl(&ts[2 * k + 1])); }
        uint64_t n0 = g_tu_n, ns0 = g_tu_ns;
        int64_t rounds = 0; for (uint32_t now = 350; g_tu_n - n0 < N && rounds < 20; now += 10, rounds++) pass(now);
        double ms = (g_tu_ns - ns0) / 1e6 / (double)rounds;
        printf("a pass over %u covered targets: %.3f ms (%lld passes released %llu)\n", g_tu.n + (unsigned)(g_tu_n - n0), ms, (long long)rounds, (unsigned long long)(g_tu_n - n0));
        CHECK(g_tu_n - n0 == N, "every target drawn over goes, TU_MAX a pass");
        CHECK(ms < 20, "a pass stays short");
        for (int k = 0; k < 2 * N; k++) mtl_tex_release(&ts[k]);
    }
    {   // Periodic tu_pass prunes idle unheld NVN_TEXTURE_TARGET_BUFFER views from g_alias while sparing g_treg-held ones and leaving g_tu_n unchanged
        void *bmem = NULL; posix_memalign(&bmem, 16384, 1 << 20); memset(bmem, 0, 1 << 20);
        pool_t bpool = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .mem = bmem, .size = 1 << 20};
        mtl_pool_add(bmem, bpool.size); nvn_dirty_add_range(bmem, bpool.size);
        tex_t b_idle = {.magic = MAGIC('T','E','X',0), .serial = 99501, .pool = &bpool, .mem = bmem, .off = 0};
        b_idle.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_BUFFER, .format = NVN_FORMAT_RGBA8, .width = 64, .height = 1, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&b_idle.d, &b_idle.L); mtl_tex_init(&b_idle);
        tex_t b_held = {.magic = MAGIC('T','E','X',0), .serial = 99502, .pool = &bpool, .mem = (uint8_t *)bmem + 4096, .off = 4096};
        b_held.d = b_idle.d;
        nvn_tex_layout(&b_held.d, &b_held.L); mtl_tex_init(&b_held);
        id<MTLTexture> t_bi = tex_mtl(&b_idle), t_bh = tex_mtl(&b_held);
        CHECK(t_bi && t_bh && shared(t_bi) && shared(t_bh), "buffer textures published to sharing table");
        mtl_reg_tex(20, &b_held, NULL);
        mtl_tex_release(&b_idle); mtl_tex_release(&b_held);
        os_unfair_lock_lock(&g_rmu); void *v20 = NULL; tex_fast_rid(20, &v20); os_unfair_lock_unlock(&g_rmu);
        CHECK(v20 != NULL, "retired registered buffer texture has a cached treg view");
        uint64_t tu_n_before = g_tu_n;
        atomic_fetch_add(&g_cur_frame, ALIAS_BUF_IDLE);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "buffer-trim setup submission completes");
        mtl_sub_begin();
        at(600); g_tu_last = 590; tu_pass();
        CHECK(!shared(t_bi) && shared(t_bh), "tu_pass prunes idle unheld buffer texture while sparing treg-held retired buffer texture");
        CHECK(g_tu_n == tu_n_before, "buffer-texture pruning does not distort overwritten render-target counter g_tu_n");
        mtl_reg_tex(20, NULL, NULL);
        mtl_alias_drop_pool(&bpool); nvn_dirty_remove_range(bmem); mtl_pool_del(bmem); free(bmem);
        os_unfair_lock_lock(&g_smu); char why3[256] = ""; int ok3 = own_check_locked(why3, sizeof why3); os_unfair_lock_unlock(&g_smu);
        CHECK(ok3, why3);
    }
    mtl_tex_release(&a); mtl_tex_release(&b); mtl_tex_release(&c); mtl_tex_release(&d); mtl_tex_release(&e); mtl_tex_release(&f); mtl_tex_release(&g); mtl_tex_release(&h); mtl_tex_release(&i);
    mtl_sub_commit(); mtl_drain(); CHECK(!mtl_last_commit_error(), "no GPU error");
    printf("t_dead_targets: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
