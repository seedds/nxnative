// Memory pressure frees the Metal copies of uploaded textures nothing used for 30 s (pkg_evict_idle): the copy leaves the residency set, its texture ID's pool table entry reads the dummy,
// a pool walk does not make it again up front, and a shader's next read through the pool does. A texture used lately, one the GPU wrote and a pinned one stay. On small devices (< 6 GB
// working set) a sweep every PKG_SWEEP_DS frees them without pressure (pkg_sweep)
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
static void finish(void) { CHECK("submission completes", mtl_wait(mtl_sub_commit(), 5000000000ull)); CHECK("GPU has no submission error", !mtl_last_commit_error()); }
static int resident(id o) { os_unfair_lock_lock(&g_res_mu); int r = [g_res_objects containsObject:o]; os_unfair_lock_unlock(&g_res_mu); return r; }
enum { NT = 4, ID0 = 401 };   // 0 idle, 1 used lately, 2 written by the GPU, 3 pinned
static uint64_t entry(int id_, uint64_t *dummy) {   // the pool table's entry for id_ after a walk, in a submission of its own
    __unsafe_unretained id<MTLBuffer> tb = nil; uint64_t v;
    mtl_sub_begin(); os_unfair_lock_lock(&g_rmu);
    pool_gpu(0, MTLTextureType2D, 0, 0, &tb);
    const uint64_t *e = (const uint64_t *)((const uint8_t *)tb.contents + DMSH_POOL_HEAD); uint32_t n = *(const uint32_t *)tb.contents;
    v = e[id_]; if (dummy) *dummy = e[n];
    os_unfair_lock_unlock(&g_rmu); finish();
    return v;
}
int main(void) { @autoreleasepool {
    mtl_init();
    g_tu_manual = 1; g_tu_now = 1000;
    CHECK("small_working_set matches < 6 GB", small_working_set(5461ull << 20) && !small_working_set(6ull << 30) && !small_working_set(12124ull << 20) && !small_working_set(0));
    size_t one = 1u << 20, poolsize = NT * one; uint8_t *mem = NULL; if (posix_memalign((void **)&mem, getpagesize(), poolsize)) abort(); memset(mem, 0x5a, poolsize);
    pool_t pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = mem, .size = poolsize, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    mtl_pool_add(mem, poolsize); nvn_dirty_add_range(mem, poolsize);
    tex_t t[NT];
    for (int i = 0; i < NT; i++) {
        t[i] = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .has_layout = 1, .serial = 88100 + (uint64_t)i, .pool = &pool, .mem = mem + (size_t)i * one, .off = (int64_t)(i * one)};
        t[i].d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 256, .height = 256, .depth = 1, .levels = 1, .samples = 1}; nvn_tex_layout(&t[i].d, &t[i].L);
        mtl_tex_init(&t[i]); mtl_reg_tex(ID0 + i, &t[i], NULL);
    }
    (void)pool_seen_gpu();
    // A shader reads all four through the pool: each is made
    for (int i = 0; i < NT; i++) ((uint32_t *)g_seen_buf.contents)[(ID0 + i) / 32] |= 1u << ((ID0 + i) % 32);
    uint64_t dummy = 0, made[NT];
    (void)entry(ID0, &dummy);
    for (int i = 0; i < NT; i++) { made[i] = entry(ID0 + i, NULL); CHECK("a read texture is made", made[i] && made[i] != dummy); }
    NvPkg *pk[NT]; __weak id<MTLTexture> copy[NT];
    for (int i = 0; i < NT; i++) { pk[i] = tex_get(t[i].serial); CHECK("uploaded as a package", [pk[i] isKindOfClass:[NvPkg class]] && pk[i]->tex && resident(pk[i]->tex)); copy[i] = pk[i]->tex; }
    pthread_mutex_lock(&g_gws_mu); gws_set((uintptr_t)t[2].mem, (uintptr_t)t[2].mem + t[2].L.size); pthread_mutex_unlock(&g_gws_mu);   // the GPU wrote texture 2's storage
    mtl_tex_pin(t[3].serial);
    // Clear folded shader read bits (as tu_pass does once a second), then advance the clock 40 s (400 deciseconds) while keeping texture 1 fresh
    os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
    g_tu_now = 1400;
    uint32_t old = g_tu_now - 400;
    for (int i = 0; i < NT; i++) { g_treg[ID0 + i].used = i == 1 ? g_tu_now : old; pk[i]->used_tu = i == 1 ? g_tu_now : old; }
    uint64_t was_n = g_evict_n;
    pk[0] = pk[1] = pk[2] = pk[3] = nil;
    atomic_store(&g_mp_want, 2);
    mtl_sub_begin(); finish();   // the trim runs at the submission's start
    CHECK("one texture freed", g_evict_n == was_n + 1);
    CHECK("the idle texture's serial no longer resolves to its copy", tex_get(t[0].serial) == nil);
    CHECK("the used, GPU-written and pinned ones stay", tex_get(t[1].serial) && tex_get(t[2].serial) && tex_get(t[3].serial));
    CHECK("its texture ID is marked", g_treg[ID0].evicted && !g_treg[ID0].view && !pool_seen(ID0));
    mtl_drain(); defer_drain_wait(); res_commit();
    @autoreleasepool { id<MTLTexture> c = copy[0]; CHECK("the freed copy left the residency set", !c || !resident(c)); }
    @autoreleasepool { id<MTLTexture> c = copy[1]; CHECK("the used one is still resident", c && resident(c)); }
    // The walk leaves it the dummy (it would make a texture this small up front), the others keep theirs
    CHECK("the table entry reads the dummy", entry(ID0, NULL) == dummy);
    CHECK("again at the next walk", entry(ID0, NULL) == dummy && tex_get(t[0].serial) == nil);
    CHECK("the used texture's entry is unchanged", entry(ID0 + 1, NULL) == made[1]);
    // A shader reads it: made again at the next scan
    ((uint32_t *)g_seen_buf.contents)[ID0 / 32] |= 1u << (ID0 % 32);
    uint64_t back = entry(ID0, NULL);
    CHECK("a read makes it again", back && back != dummy && [tex_get(t[0].serial) isKindOfClass:[NvPkg class]]);
    os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
    // Without memory pressure (and sweep off) nothing goes
    g_sweep_on = 0;
    for (int i = 0; i < NT; i++) { g_treg[ID0 + i].used = old; NvPkg *p = tex_get(t[i].serial); if ([p isKindOfClass:[NvPkg class]]) p->used_tu = old; }
    was_n = g_evict_n; mtl_sub_begin(); finish();
    CHECK("no pressure, no eviction", g_evict_n == was_n && tex_get(t[0].serial));
    // A small device's sweep (pkg_sweep): the same texture, idle again, goes without pressure; the next sweep waits PKG_SWEEP_DS
    for (int i = 0; i < NT; i++) { g_treg[ID0 + i].used = i == 1 ? g_tu_now : old; NvPkg *p = tex_get(t[i].serial); if ([p isKindOfClass:[NvPkg class]]) p->used_tu = i == 1 ? g_tu_now : old; }
    g_sweep_on = 1; g_sweep_last = 0; was_n = g_evict_n; uint64_t sweep0 = g_sweep_n;
    mtl_sub_begin(); finish();
    CHECK("a small device's sweep frees the idle texture without pressure", g_evict_n == was_n + 1 && g_sweep_n == sweep0 + 1 && tex_get(t[0].serial) == nil);
    CHECK("and leaves the used, GPU-written and pinned ones", tex_get(t[1].serial) && tex_get(t[2].serial) && tex_get(t[3].serial));
    ((uint32_t *)g_seen_buf.contents)[ID0 / 32] |= 1u << (ID0 % 32);
    CHECK("a read makes it again", entry(ID0, NULL) != dummy && [tex_get(t[0].serial) isKindOfClass:[NvPkg class]]);
    os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
    { NvPkg *p = tex_get(t[0].serial); if (p) p->used_tu = old; } g_treg[ID0].used = old;
    was_n = g_evict_n; mtl_sub_begin(); finish();
    CHECK("the next sweep waits PKG_SWEEP_DS", g_evict_n == was_n && tex_get(t[0].serial));
    g_tu_now += PKG_SWEEP_DS;
    was_n = g_evict_n; mtl_sub_begin(); finish();
    CHECK("after PKG_SWEEP_DS the next sweep runs and frees it", g_evict_n == was_n + 1 && tex_get(t[0].serial) == nil);
    g_sweep_on = 0;
    // Sustained OS memory pressure on a >= 6 GB device (g_sweep_on == 0): a pressure event arrives while the texture is fresh (initial mem_trim frees nothing);
    // once the texture ages past PKG_IDLE_DS while pressure remains elevated (no second OS event), pkg_sweep frees it and credits g_mp_freed/g_mp_trims.
    ((uint32_t *)g_seen_buf.contents)[ID0 / 32] |= 1u << (ID0 % 32);
    CHECK("reloaded for sustained-pressure check", entry(ID0, NULL) != dummy && [tex_get(t[0].serial) isKindOfClass:[NvPkg class]]);
    os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
    { NvPkg *p = tex_get(t[0].serial); if (p) p->used_tu = g_tu_now; } g_treg[ID0].used = g_tu_now;
    g_treg[ID0 + 1].used = g_tu_now; { NvPkg *p = tex_get(t[1].serial); if (p) p->used_tu = g_tu_now; }
    // On macOS default mp_act_level() is 2: warn (1) alone does not trigger sustained sweep
    mem_pressure_event(1);
    g_tu_now += PKG_IDLE_DS + PKG_SWEEP_DS;
    g_treg[ID0 + 1].used = g_tu_now; { NvPkg *p = tex_get(t[1].serial); if (p) p->used_tu = g_tu_now; }
    was_n = g_evict_n; mtl_sub_begin(); finish();
    CHECK("below mp_act_level sustained warn does not evict on macOS", TARGET_OS_IPHONE || (g_evict_n == was_n && tex_get(t[0].serial)));
    // Critical (2) arrives while texture 0 is fresh: initial mem_trim evicts nothing and stamps g_sweep_last
    g_treg[ID0].used = g_tu_now; { NvPkg *p = tex_get(t[0].serial); if (p) p->used_tu = g_tu_now; }
    mem_pressure_event(2);
    was_n = g_evict_n; uint64_t mp_trims0 = atomic_load(&g_mp_trims), mp_freed0 = atomic_load(&g_mp_freed); sweep0 = atomic_load(&g_sweep_n);
    mtl_sub_begin(); finish();
    CHECK("fresh texture survives initial critical trim", g_evict_n == was_n && tex_get(t[0].serial) && atomic_load(&g_mp_trims) == mp_trims0 + 1 && g_sweep_last == g_tu_now);
    // Advance past PKG_IDLE_DS with no new OS event while g_mp_cur remains 2: sustained sweep evicts texture 0 and credits pressure counters
    g_tu_now += PKG_IDLE_DS;
    g_treg[ID0 + 1].used = g_tu_now; { NvPkg *p = tex_get(t[1].serial); if (p) p->used_tu = g_tu_now; }
    was_n = g_evict_n; mp_trims0 = atomic_load(&g_mp_trims); mp_freed0 = atomic_load(&g_mp_freed);
    mtl_sub_begin(); finish();
    CHECK("sustained pressure sweep evicts newly idle texture without another event", g_evict_n == was_n + 1 && tex_get(t[0].serial) == nil);
    CHECK("sustained pressure eviction credits pressure counters, not non-pressure sweep", atomic_load(&g_mp_trims) == mp_trims0 + 1 && atomic_load(&g_mp_freed) > mp_freed0 && atomic_load(&g_sweep_n) == sweep0);
    CHECK("sustained pressure sweep keeps used, GPU-written and pinned textures", tex_get(t[1].serial) && tex_get(t[2].serial) && tex_get(t[3].serial));
    // Returning to normal (0) stops sustained pressure sweeping
    ((uint32_t *)g_seen_buf.contents)[ID0 / 32] |= 1u << (ID0 % 32);
    CHECK("reloaded after sustained-pressure eviction", entry(ID0, NULL) != dummy && [tex_get(t[0].serial) isKindOfClass:[NvPkg class]]);
    os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
    mem_pressure_event(0);
    g_tu_now += PKG_IDLE_DS + PKG_SWEEP_DS;
    g_treg[ID0 + 1].used = g_tu_now; { NvPkg *p = tex_get(t[1].serial); if (p) p->used_tu = g_tu_now; }
    was_n = g_evict_n; mtl_sub_begin(); finish();
    CHECK("return to normal stops sustained pressure sweep", g_evict_n == was_n && tex_get(t[0].serial));
    // Critical pressure (lv == 2) uses PKG_IDLE_CRIT_DS (5 s) instead of PKG_IDLE_DS (30 s):
    // a texture idle 10 s survives warn trim and non-pressure sweep, is evicted by critical trim, while a 2 s-idle texture survives critical trim.
    uint32_t idle10 = g_tu_now - 100, idle2 = g_tu_now - 20;
    g_treg[ID0].used = idle10; { NvPkg *p = tex_get(t[0].serial); if (p) p->used_tu = idle10; }
    g_treg[ID0 + 1].used = idle2; { NvPkg *p = tex_get(t[1].serial); if (p) p->used_tu = idle2; }
    was_n = g_evict_n; atomic_store(&g_mp_want, 1); mtl_sub_begin(); finish();
    CHECK("10 s-idle texture survives warn trim (30 s cutoff)", g_evict_n == was_n && tex_get(t[0].serial) && tex_get(t[1].serial));
    g_sweep_on = 1; g_sweep_last = 0; was_n = g_evict_n; mtl_sub_begin(); finish();
    CHECK("10 s-idle texture survives non-pressure sweep (30 s cutoff)", g_evict_n == was_n && tex_get(t[0].serial) && tex_get(t[1].serial));
    g_sweep_on = 0;
    was_n = g_evict_n; atomic_store(&g_mp_want, 2); mtl_sub_begin(); finish();
    CHECK("critical trim evicts 10 s-idle texture and keeps 2 s-idle texture", g_evict_n == was_n + 1 && tex_get(t[0].serial) == nil && tex_get(t[1].serial) != nil);
    // Sustained critical pressure sweep also uses PKG_IDLE_CRIT_DS (5 s) without waiting a full 30 s.
    ((uint32_t *)g_seen_buf.contents)[ID0 / 32] |= 1u << (ID0 % 32);
    CHECK("reloaded for sustained critical-cutoff check", entry(ID0, NULL) != dummy && [tex_get(t[0].serial) isKindOfClass:[NvPkg class]]);
    os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
    g_treg[ID0].used = g_tu_now; { NvPkg *p = tex_get(t[0].serial); if (p) p->used_tu = g_tu_now; }
    g_treg[ID0 + 1].used = g_tu_now; { NvPkg *p = tex_get(t[1].serial); if (p) p->used_tu = g_tu_now; }
    mem_pressure_event(2);
    was_n = g_evict_n; mtl_sub_begin(); finish();
    CHECK("fresh texture survives initial critical trim before sustained sweep", g_evict_n == was_n && tex_get(t[0].serial));
    g_tu_now += PKG_SWEEP_DS;   // 10 s later (>= PKG_SWEEP_DS and >= PKG_IDLE_CRIT_DS, < PKG_IDLE_DS)
    g_treg[ID0 + 1].used = g_tu_now; { NvPkg *p = tex_get(t[1].serial); if (p) p->used_tu = g_tu_now; }
    was_n = g_evict_n; mtl_sub_begin(); finish();
    CHECK("sustained critical sweep evicts 10 s-idle texture using 5 s critical cutoff", g_evict_n == was_n + 1 && tex_get(t[0].serial) == nil && tex_get(t[1].serial) != nil);
    mem_pressure_event(0);

    // Pause / unfocus gap clamping in tu_clock_advance(): a multi-minute submission gap must not advance g_tu_now
    // past PKG_IDLE_DS or TU_IDLE_WARN_DS and evict live scene textures on the first resumed submission,
    // while active submissions at normal cadence advance exact wall-clock deciseconds and still evict idle textures.
    {
        ((uint32_t *)g_seen_buf.contents)[ID0 / 32] |= 1u << (ID0 % 32);
        CHECK("reloaded for pause-clamp check", entry(ID0, NULL) != dummy && [tex_get(t[0].serial) isKindOfClass:[NvPkg class]]);
        os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
        g_tu_last_ns = 0; g_tu_active_ns = 0;
        uint64_t tns = 1000000000ull;
        tu_clock_advance(tns);
        CHECK("tu_clock_advance initializes g_tu_now to 1", g_tu_now == 1);
        tns += 100000000ull; tu_clock_advance(tns);
        tns += 300000000ull; tu_clock_advance(tns);
        CHECK("normal <=400 ms submission gaps advance exact deciseconds", g_tu_now == 5);
        g_treg[ID0].used = g_tu_now; { NvPkg *p = tex_get(t[0].serial); if (p) p->used_tu = g_tu_now; }
        g_sweep_last = g_tu_now;
        g_sweep_on = 1;
        // Three long unfocus/suspend pauses (62 s, 140 s, 384 s): each clamps to 400 ms (4 ds < TU_IDLE_WARN_DS = 5).
        tns += 62000000000ull; tu_clock_advance(tns);
        CHECK("62 s gap clamps to 4 ds (below 5 ds warn cutoff)", g_tu_now == 9);
        tns += 140000000000ull; tu_clock_advance(tns);
        tns += 384000000000ull; tu_clock_advance(tns);
        CHECK("three multi-minute pauses advance only 12 ds total", g_tu_now == 17);
        was_n = g_evict_n;
        g_sweep_last = 0;
        pkg_sweep();
        CHECK("live scene texture survives pkg_sweep after multi-minute unfocus pauses", g_evict_n == was_n && tex_get(t[0].serial) != nil);
        // Active play (305 steps of 100 ms = 30.5 s >= PKG_IDLE_DS) still ages out an idle texture normally.
        for (int s = 0; s < 305; s++) { tns += 100000000ull; tu_clock_advance(tns); }
        CHECK("active 100 ms submissions advance 305 ds", g_tu_now == 322);
        g_treg[ID0 + 1].used = g_tu_now; { NvPkg *p = tex_get(t[1].serial); if (p) p->used_tu = g_tu_now; }
        was_n = g_evict_n;
        pkg_sweep();
        CHECK("idle texture still evicts after 30 s of active submissions", g_evict_n == was_n + 1 && tex_get(t[0].serial) == nil && tex_get(t[1].serial) != nil);
        g_sweep_on = 0;
    }

    os_unfair_lock_lock(&g_smu); char why[256] = ""; int ok = own_check_locked(why, sizeof why); os_unfair_lock_unlock(&g_smu);
    CHECK("resource owner invariants hold", ok);
    if (!ok) fprintf(stderr, "own_check_locked: %s\n", why);
    mtl_tex_unpin(t[3].serial);
    for (int i = 0; i < NT; i++) { mtl_reg_tex(ID0 + i, NULL, NULL); mtl_tex_release(&t[i]); }
    mtl_drain(); mtl_alias_drop_pool(&pool); nvn_dirty_remove_range(mem); mtl_pool_del(mem); mtl_drain(); free(mem);
    printf("t_pkg_evict: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
