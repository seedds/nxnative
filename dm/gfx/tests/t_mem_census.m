// Double-residency memory census (mem_census, #1281): verifies classification of resident textures by NVN pool type
// (CPU_NO_ACCESS, CPU-visible, virtual/sparse), double-held vs single-stored GPU-only / placement sparse / zero-copy views,
// overlapping guest-range deduplication, wired pool byte attribution, D24S8->Depth32Float_Stencil8 expansion, tex_upgrade
// metadata preservation, host extras (recycled heaps, packaged spares, upload staging slots), and automatic logging on mem_trim.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static char g_census_sum[1024], g_census_dh[1024], g_census_ss[1024], g_census_he[1024], g_census_rp[1024], g_census_gm[1024], g_census_sp[1024], g_restop_line[1024], g_restop_bufs[4096];
static int census_capture(const char *why, void (^action)(void)) {
    g_census_sum[0] = g_census_dh[0] = g_census_ss[0] = g_census_he[0] = g_census_rp[0] = g_census_gm[0] = g_census_sp[0] = g_restop_line[0] = g_restop_bufs[0] = 0;
    if (fflush(stderr)) return -1;
    int saved = dup(2); if (saved < 0) return -1;
    FILE *tmp = tmpfile(); if (!tmp) { close(saved); return -1; }
    if (dup2(fileno(tmp), 2) < 0) { fclose(tmp); close(saved); return -1; }
    action();
    int flushed = fflush(stderr), restored = dup2(saved, 2); close(saved);
    if (flushed || restored < 0 || fseek(tmp, 0, SEEK_SET)) { fclose(tmp); return -1; }
    char line[8192], tag[128], rtag[128];
    snprintf(tag, sizeof tag, "] %s census: ", why);
    snprintf(rtag, sizeof rtag, "] %s: the residency set holds ", why);
    int n = 0; size_t bo = 0;
    while (fgets(line, sizeof line, tmp)) {
        const char *rt = strstr(line, rtag);
        if (rt) snprintf(g_restop_line, sizeof g_restop_line, "%s", rt + strlen(rtag));
        const char *bf = strstr(line, "]   buffer ");
        if (bf && bo + 1 < sizeof g_restop_bufs) {
            int w = snprintf(g_restop_bufs + bo, sizeof g_restop_bufs - bo, "%s", bf + 2);
            if (w > 0) bo += (size_t)w < sizeof g_restop_bufs - bo ? (size_t)w : sizeof g_restop_bufs - bo - 1;
        }
        const char *at = strstr(line, tag); if (!at) continue; n++;
        const char *sm = strstr(at, "textures named by serials, sharing or live descriptors' views "); if (sm) snprintf(g_census_sum, sizeof g_census_sum, "%s", sm);
        const char *dh = strstr(at, "double-held textures (guest + Metal): "); if (dh) snprintf(g_census_dh, sizeof g_census_dh, "%s", dh + strlen("double-held textures (guest + Metal): "));
        const char *ss = strstr(at, "single-stored textures: "); if (ss) snprintf(g_census_ss, sizeof g_census_ss, "%s", ss + strlen("single-stored textures: "));
        const char *he = strstr(at, "host extras: "); if (he) snprintf(g_census_he, sizeof g_census_he, "%s", he + strlen("host extras: "));
        const char *rp = strstr(at, "resident memory pools: "); if (rp) snprintf(g_census_rp, sizeof g_census_rp, "%s", rp + strlen("resident memory pools: "));
        const char *gm = strstr(at, "gmem_map-only pools: "); if (gm) snprintf(g_census_gm, sizeof g_census_gm, "%s", gm + strlen("gmem_map-only pools: "));
        const char *sp = strstr(at, "direct REACH_SPAN pools: "); if (sp) snprintf(g_census_sp, sizeof g_census_sp, "%s", sp + strlen("direct REACH_SPAN pools: "));
    }
    if (ferror(tmp)) n = -1;
    if (fclose(tmp)) n = -1;
    return n;
}
static void settle(void) {
    mtl_sub_commit(); mtl_drain(); mtl_sub_begin(); mtl_sub_commit(); mtl_drain();
    dispatch_sync(g_feedback_q, ^{}); defer_drain(); mtl_sub_begin();
}

int main(void) { @autoreleasepool {
    mtl_init();
    mtl_sub_begin();
    void *na_mem = NULL, *cv_mem = NULL;
    if (posix_memalign(&na_mem, 16384, 16 << 20) || posix_memalign(&cv_mem, 16384, 16 << 20)) abort();
    memset(na_mem, 0x3c, 16 << 20);
    memset(cv_mem, 0x5a, 16 << 20);
    pool_t na_pool = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .mem = na_mem, .size = 16 << 20};
    pool_t cv_pool = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .mem = cv_mem, .size = 16 << 20};
    mtl_pool_add(na_mem, na_pool.size); nvn_dirty_add_range(na_mem, na_pool.size);
    mtl_pool_add(cv_mem, cv_pool.size); nvn_dirty_add_range(cv_mem, cv_pool.size);

    // 1. CPU_NO_ACCESS packaged (512x512 RGBA8 = 1 MB) + CPU_NO_ACCESS init-fill (512x512 RGBA8 = 1 MB, non-compressible, non-zero storage)
    tex_t na_pkg = {.magic = MAGIC('T','E','X',0), .has_layout = 1, .serial = 96001, .pool = &na_pool, .mem = (uint8_t *)na_mem, .off = 0};
    na_pkg.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 512, .height = 512, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&na_pkg.d, &na_pkg.L); mtl_tex_init(&na_pkg);

    tex_t na_fill = {.magic = MAGIC('T','E','X',0), .serial = 96002, .pool = &na_pool, .mem = (uint8_t *)na_mem + (2 << 20), .off = 2 << 20};
    na_fill.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 512, .height = 512, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&na_fill.d, &na_fill.L); mtl_tex_init(&na_fill);

    // 2. CPU-visible packaged: two distinct textures over the same 1 MB guest range (non-sRGB-twin formats so g_pkg_share keeps two Metal copies while guest storage deduplicates to 1.0 MB)
    tex_t cv_pkg1 = {.magic = MAGIC('T','E','X',0), .has_layout = 1, .serial = 96003, .pool = &cv_pool, .mem = (uint8_t *)cv_mem, .off = 0};
    cv_pkg1.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 512, .height = 512, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&cv_pkg1.d, &cv_pkg1.L); mtl_tex_init(&cv_pkg1);

    tex_t cv_pkg2 = {.magic = MAGIC('T','E','X',0), .has_layout = 1, .serial = 96004, .pool = &cv_pool, .mem = (uint8_t *)cv_mem, .off = 0};
    cv_pkg2.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8UI, .width = 512, .height = 512, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&cv_pkg2.d, &cv_pkg2.L); mtl_tex_init(&cv_pkg2);

    // 3. Single-stored GPU-only D24S8 depth-stencil target in CPU_NO_ACCESS (1024x1024 -> 4 MB guest, >4 MB Metal D32F_S8 in a recycled heap)
    tex_t na_d24 = {.magic = MAGIC('T','E','X',0), .serial = 96005, .pool = &na_pool, .mem = (uint8_t *)na_mem + (4 << 20), .off = 4 << 20};
    na_d24.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_DEPTH24_STENCIL8, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE, .width = 1024, .height = 1024, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&na_d24.d, &na_d24.L); mtl_tex_init(&na_d24);

    // 4. Zero-copy linear texture in CPU-visible pool (512x512 RGBA8 = 1 MB, aligned stride)
    tex_t cv_lin = {.magic = MAGIC('T','E','X',0), .serial = 96006, .pool = &cv_pool, .mem = (uint8_t *)cv_mem + (4 << 20), .off = 4 << 20};
    cv_lin.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_LINEAR, .width = 512, .height = 512, .depth = 1, .levels = 1, .samples = 1, .stride = 2048};
    nvn_tex_layout(&cv_lin.d, &cv_lin.L); mtl_tex_init(&cv_lin);

    id<MTLTexture> t_nap = tex_mtl(&na_pkg), t_naf = tex_mtl(&na_fill), t_cv1 = tex_mtl(&cv_pkg1), t_cv2 = tex_mtl(&cv_pkg2), t_d24 = tex_mtl(&na_d24), t_lin = tex_mtl(&cv_lin);
    CHECK(t_nap && t_naf && t_cv1 && t_cv2 && t_d24 && t_lin && t_lin.buffer, "all six accounting textures resolve as expected");
    CHECK(t_lin.allocatedSize >= (16 << 20) && res_bytes(t_lin) == 0, "buffer-backed linear texture reports 0 extra residency bytes");

    // Upgrade na_pkg to allow PixelFormatView and verify its metadata survives the upgrade
    id<MTLTexture> t_nap_up = tex_upgrade_pfv(&na_pkg, t_nap, MTLPixelFormatRGBA8Unorm_sRGB);
    CHECK(t_nap_up && t_nap_up != t_nap, "CPU_NO_ACCESS packaged texture upgrades cleanly");
    t_nap = nil; t_nap_up = nil; t_naf = nil; t_cv1 = nil; t_cv2 = nil; t_d24 = nil; t_lin = nil;
    settle();

    // Trigger one re-upload on cv_pkg1 so it keeps a packaged spare in host extras
    dm_guest_write_prepare(cv_mem, 16384);
    ((uint8_t *)cv_mem)[0] ^= 0xff;
    CHECK(tex_mtl(&cv_pkg1) != nil, "CPU-visible packaged texture re-uploads and records a spare");

    int nlines = census_capture("t_double_res", ^{ mem_census("t_double_res"); });
    CHECK(nlines >= 7 && g_census_dh[0] && g_census_ss[0] && g_census_he[0], "census writes all three double-residency lines");

    unsigned long long na_n = 0, na_if_n = 0, cv_n = 0, cv_if_n = 0, vs_n = 0, tot_n = 0;
    double na_m = 0, na_g = 0, na_w = 0, na_if_m = 0, cv_m = 0, cv_g = 0, cv_w = 0, cv_if_m = 0, vs_m = 0, vs_g = 0, tot_m = 0, tot_g = 0, tot_w = 0;
    int parsed_dh = sscanf(g_census_dh,
        "CPU_NO_ACCESS %llu (Metal %lf MB, guest %lf MB, wired %lf MB; init-fill %llu, %lf MB); "
        "CPU-visible %llu (Metal %lf MB, guest %lf MB, wired %lf MB; init-fill %llu, %lf MB); "
        "virtual/sparse whole %llu (Metal %lf MB, guest %lf MB); "
        "total %llu (Metal %lf MB, guest %lf MB, wired %lf MB)",
        &na_n, &na_m, &na_g, &na_w, &na_if_n, &na_if_m,
        &cv_n, &cv_m, &cv_g, &cv_w, &cv_if_n, &cv_if_m,
        &vs_n, &vs_m, &vs_g, &tot_n, &tot_m, &tot_g, &tot_w);
    CHECK(parsed_dh == 19, "double-held census line parses cleanly");
    CHECK(na_n == 2 && na_if_n == 1 && na_m >= 1.9 && na_g >= 1.9 && na_g <= 2.2 && na_if_m >= 0.9,
          "CPU_NO_ACCESS double-held counts packaged + init-fill and survives tex_upgrade");
    CHECK(na_w == 0.0, "unwired CPU_NO_ACCESS pool reports 0.0 MB wired");
    CHECK(cv_n == 2 && cv_if_n == 0 && cv_m >= 1.9 && cv_g >= 0.9 && cv_g <= 1.1 && cv_w >= 0.9,
          "CPU-visible double-held deduplicates overlapping guest storage to 1 MB while keeping both Metal copies");
    CHECK(tot_n == 4 && tot_g >= 2.9 && tot_g <= 3.2, "double-held total sums across pool types");
    if (failed) fprintf(stderr, "  dh: %s", g_census_dh);

    unsigned long long go_na_n = 0, go_cv_n = 0, go_vs_n = 0, sp_n = 0, sp_h = 0, zc_n = 0, d24_n = 0;
    double go_na_m = 0, go_na_g = 0, go_na_w = 0, go_cv_m = 0, go_cv_g = 0, go_cv_w = 0, go_vs_m = 0, go_vs_g = 0;
    double sp_meta = 0, sp_hb = 0, sp_live = 0, sp_sh = 0, zc_g = 0, d24_m = 0, d24_g = 0;
    int parsed_ss = sscanf(g_census_ss,
        "GPU-only CPU_NO_ACCESS %llu (Metal %lf MB, guest %lf MB, wired %lf MB); "
        "GPU-only CPU-visible %llu (Metal %lf MB, guest %lf MB, wired %lf MB); "
        "GPU-only virtual/sparse %llu (Metal %lf MB, guest %lf MB); "
        "placement sparse %llu (meta %lf MB; %llu heaps %lf MB, live tiles %lf MB, shared %lf MB); "
        "zero-copy linear/buffer %llu (guest %lf MB); "
        "D24S8->D32F_S8 %llu (Metal %lf MB vs guest %lf MB)",
        &go_na_n, &go_na_m, &go_na_g, &go_na_w,
        &go_cv_n, &go_cv_m, &go_cv_g, &go_cv_w,
        &go_vs_n, &go_vs_m, &go_vs_g,
        &sp_n, &sp_meta, &sp_h, &sp_hb, &sp_live, &sp_sh,
        &zc_n, &zc_g, &d24_n, &d24_m, &d24_g);
    CHECK(parsed_ss == 22, "single-stored census line parses cleanly");
    CHECK(go_na_n == 1 && go_na_m >= 4.5 && go_na_g >= 3.9 && go_na_g <= 4.1 && go_na_w == 0.0,
          "GPU-only CPU_NO_ACCESS accounts for its recycled heap's Metal bytes");
    CHECK(zc_n == 1 && zc_g >= 0.9 && zc_g <= 1.1, "zero-copy linear texture is counted apart from double-held");
    CHECK(d24_n == 1 && d24_m > d24_g && d24_g >= 3.9, "D24S8->D32F_S8 expansion reports Metal > guest MB");
    if (failed) fprintf(stderr, "  ss: %s", g_census_ss);

    unsigned he_rh_n = 0; unsigned long long he_sp_n = 0, he_ar_n = 0, he_ht_n = 0, he_lb_n = 0;
    double he_rh_b = 0, he_sp_b = 0, he_up_b = 0, he_ar_b = 0, he_geo_b = 0, he_ht_b = 0, he_sn_b = 0, he_ed_b = 0, he_lb_b = 0;
    int parsed_he = sscanf(g_census_he,
        "waiting recycled heaps %u (%lf MB); packaged spares %llu (%lf MB); upload staging slots %lf MB; "
        "arena blocks %llu (%lf MB); geometry scratch %lf MB; host-internal textures %llu (%lf MB) + present snapshots %lf MB; "
        "edge snapshots %lf MB; shader library data %llu (%lf MB)",
        &he_rh_n, &he_rh_b, &he_sp_n, &he_sp_b, &he_up_b,
        &he_ar_n, &he_ar_b, &he_geo_b, &he_ht_n, &he_ht_b, &he_sn_b, &he_ed_b, &he_lb_n, &he_lb_b);
    CHECK(parsed_he == 14, "host-extras census line parses cleanly");
    CHECK(he_sp_n == 1 && he_sp_b >= 0.9, "re-upload spare is counted in host extras, not double-held");
    CHECK(he_ht_n == 0, "no game texture fell into host-internal textures");
    if (failed) fprintf(stderr, "  he: %s", g_census_he);

    // Wire the CPU_NO_ACCESS pool and confirm wired MB moves from 0 to match guest storage
    void *mb = NULL; uint64_t mo = 0;
    CHECK(mtl_addr((uint64_t)(uintptr_t)na_mem, na_pool.size, &mb, &mo), "CPU_NO_ACCESS pool wires cleanly");
    nlines = census_capture("t_double_res_wired", ^{ mem_census("t_double_res_wired"); });
    na_w = 0;
    sscanf(g_census_dh, "CPU_NO_ACCESS %llu (Metal %lf MB, guest %lf MB, wired %lf MB;", &na_n, &na_m, &na_g, &na_w);
    CHECK(nlines >= 7 && na_w >= 1.9 && na_w <= 2.2, "wiring CPU_NO_ACCESS pool reflects its double-held guest bytes as wired");

    // Memory pressure trim dispatches res_top and the census asynchronously off the submit thread
    mtl_sub_commit(); mtl_drain();
    atomic_store(&g_mp_want, 2);
    int mp_lines = census_capture("[mem] memory pressure", ^{ mtl_sub_begin(); mp_census_drain(); });
    CHECK(mp_lines >= 8 && g_restop_line[0] && g_census_dh[0] && g_census_he[0] && g_census_rp[0], "memory pressure trim logs res_top and the census automatically");
    settle();

    // After memory pressure trim, the packaged spare and upload staging slot blocks are reclaimed
    nlines = census_capture("t_after_trim", ^{ mem_census("t_after_trim"); });
    he_sp_n = 99; he_up_b = 99.0;
    sscanf(g_census_he, "waiting recycled heaps %u (%lf MB); packaged spares %llu (%lf MB); upload staging slots %lf MB;",
           &he_rh_n, &he_rh_b, &he_sp_n, &he_sp_b, &he_up_b);
    CHECK(nlines >= 7 && he_sp_n == 0 && he_up_b == 0.0, "trimmed spares and upload staging slots drop to 0 in host extras");

    // Clean up all textures and pools; verify census drops back to 0
    mtl_tex_release(&na_pkg); mtl_tex_release(&na_fill); mtl_tex_release(&cv_pkg1);
    mtl_tex_release(&cv_pkg2); mtl_tex_release(&na_d24); mtl_tex_release(&cv_lin);
    mtl_alias_drop_pool(&na_pool); mtl_alias_drop_pool(&cv_pool);
    nvn_dirty_remove_range(na_mem); mtl_pool_del(na_mem);
    nvn_dirty_remove_range(cv_mem); mtl_pool_del(cv_mem);
    settle();
    rh_trim_n(1, NULL); settle();

    nlines = census_capture("t_empty", ^{ mem_census("t_empty"); });
    tot_n = 99; go_na_n = 99; zc_n = 99; d24_n = 99;
    sscanf(g_census_dh, "CPU_NO_ACCESS %llu (Metal %lf MB, guest %lf MB, wired %lf MB; init-fill %llu, %lf MB); "
        "CPU-visible %llu (Metal %lf MB, guest %lf MB, wired %lf MB; init-fill %llu, %lf MB); "
        "virtual/sparse whole %llu (Metal %lf MB, guest %lf MB); total %llu",
        &na_n, &na_m, &na_g, &na_w, &na_if_n, &na_if_m,
        &cv_n, &cv_m, &cv_g, &cv_w, &cv_if_n, &cv_if_m,
        &vs_n, &vs_m, &vs_g, &tot_n);
    sscanf(g_census_ss, "GPU-only CPU_NO_ACCESS %llu (Metal %lf MB, guest %lf MB, wired %lf MB); "
        "GPU-only CPU-visible %llu (Metal %lf MB, guest %lf MB, wired %lf MB); "
        "GPU-only virtual/sparse %llu (Metal %lf MB, guest %lf MB); "
        "placement sparse %llu (meta %lf MB; %llu heaps %lf MB, live tiles %lf MB, shared %lf MB); "
        "zero-copy linear/buffer %llu (guest %lf MB); D24S8->D32F_S8 %llu",
        &go_na_n, &go_na_m, &go_na_g, &go_na_w,
        &go_cv_n, &go_cv_m, &go_cv_g, &go_cv_w,
        &go_vs_n, &go_vs_m, &go_vs_g,
        &sp_n, &sp_meta, &sp_h, &sp_hb, &sp_live, &sp_sh,
        &zc_n, &zc_g, &d24_n);
    CHECK(nlines >= 7 && tot_n == 0 && go_na_n == 0 && zc_n == 0 && d24_n == 0, "all categories return to 0 after release");

    // 5. Residency/census breakdowns: buffer-backed linear textures count 0 extra bytes and a shared resolution-family heap counts once
    mtl_pool_add(na_mem, na_pool.size); nvn_dirty_add_range(na_mem, na_pool.size);
    mtl_pool_add(cv_mem, cv_pool.size); nvn_dirty_add_range(cv_mem, cv_pool.size);
    tex_t lin_a = {.magic = MAGIC('T','E','X',0), .serial = 96101, .pool = &cv_pool, .mem = (uint8_t *)cv_mem + (1 << 20), .off = 1 << 20};
    lin_a.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_LINEAR, .width = 512, .height = 512, .depth = 1, .levels = 1, .samples = 1, .stride = 2048};
    nvn_tex_layout(&lin_a.d, &lin_a.L); mtl_tex_init(&lin_a);
    tex_t lin_b = {.magic = MAGIC('T','E','X',0), .serial = 96102, .pool = &cv_pool, .mem = (uint8_t *)cv_mem + (3 << 20), .off = 3 << 20};
    lin_b.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_LINEAR, .width = 512, .height = 512, .depth = 1, .levels = 1, .samples = 1, .stride = 2048};
    nvn_tex_layout(&lin_b.d, &lin_b.L); mtl_tex_init(&lin_b);
    tex_t fam_a = {.magic = MAGIC('T','E','X',0), .serial = 96103, .pool = &na_pool, .mem = (uint8_t *)na_mem + (8 << 20), .off = 8 << 20};
    fam_a.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE, .width = 1024, .height = 1024, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&fam_a.d, &fam_a.L); mtl_tex_init(&fam_a);
    tex_t fam_b = {.magic = MAGIC('T','E','X',0), .serial = 96104, .pool = &na_pool, .mem = (uint8_t *)na_mem + (8 << 20), .off = 8 << 20};
    fam_b.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE, .width = 768, .height = 768, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&fam_b.d, &fam_b.L); mtl_tex_init(&fam_b);
    mtl_reg_tex(10, &fam_a, NULL); mtl_reg_tex(11, &fam_b, NULL);
    id<MTLTexture> t_la = tex_mtl(&lin_a), t_lb = tex_mtl(&lin_b);
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> t_fa = tex_by_id(10), t_fb = tex_by_id(11);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(t_la && t_la.buffer && t_lb && t_lb.buffer && res_bytes(t_la) == 0 && res_bytes(t_lb) == 0, "multiple linear textures over one pool buffer count 0 extra residency bytes");
    CHECK(t_fa && t_fb && t_fa.heap && t_fa.heap == t_fb.heap, "resolution family textures share one placement heap");
    t_la = nil; t_lb = nil; t_fa = nil; t_fb = nil;
    settle();

    nlines = census_capture("t_breakdowns", ^{ res_top("t_breakdowns"); mem_census("t_breakdowns"); });
    unsigned long long rt_objs = 0, rt_tot_mb = 0, rt_ws = 0, rt_gpu = 0, rt_tex_n = 0, rt_tex_mb = 0;
    int parsed_rt = sscanf(g_restop_line, "%llu objects, %llu MB (Metal's recommended working set %llu MB, GPU allocated %llu MB): textures %llu, %llu MB;",
                           &rt_objs, &rt_tot_mb, &rt_ws, &rt_gpu, &rt_tex_n, &rt_tex_mb);
    CHECK(parsed_rt == 6 && rt_tex_mb < 16, "res_top does not double-count buffer-backed linear textures at the pool buffer's size");
    unsigned long long c_n0 = 0, c_b0 = 0, c_n1 = 0, c_b1 = 0, c_n2 = 0, c_b2 = 0, c_n3 = 0, c_b3 = 0, c_nb = 0, c_bb = 0, c_dr = 0, c_dret = 0, d_addr = 0, d_tex = 0, d_mb = 0, d_naive = 0;
    int parsed_sum = sscanf(g_census_sum,
        "textures named by serials, sharing or live descriptors' views %llu, %llu MB; "
        "only by retired descriptors' views %llu, %llu MB; "
        "only in the deferred-release queue %llu, %llu MB; "
        "named by nothing %llu, %llu MB; "
        "buffers %llu, %llu MB; "
        "descriptors %llu (%llu retired); "
        "storage addresses with several Metal textures %llu (%llu extra textures, %llu MB beyond each address's largest allocation, a heap counted once; %llu MB by each texture's own size)",
        &c_n0, &c_b0, &c_n1, &c_b1, &c_n2, &c_b2, &c_n3, &c_b3, &c_nb, &c_bb, &c_dr, &c_dret, &d_addr, &d_tex, &d_mb, &d_naive);
    CHECK(nlines >= 7 && parsed_sum == 16, "summary census line parses with heap-deduped and naive figures");
    CHECK(c_b0 < 16, "mem_census texture total excludes buffer-backed linear texture pool sizes");
    CHECK(d_addr == 1 && d_tex == 1 && d_mb == 0 && d_naive >= 2, "resolution family sharing one placement heap counts 0 extra MB by allocation vs >=2 MB naively");
    if (failed) { fprintf(stderr, "  rt: %s", g_restop_line); fprintf(stderr, "  sum: %s", g_census_sum); }

    mtl_tex_release(&lin_a); mtl_tex_release(&lin_b); mtl_tex_release(&fam_a); mtl_tex_release(&fam_b);
    mtl_alias_drop_pool(&na_pool); mtl_alias_drop_pool(&cv_pool);
    nvn_dirty_remove_range(na_mem); mtl_pool_del(na_mem);
    nvn_dirty_remove_range(cv_mem); mtl_pool_del(cv_mem);
    settle();
    rh_trim_n(1, NULL); settle();

    // 6. Per-pool residency breakdown: lazy ordinary-pool materialization, direct vs gmem_map-only vs non-resident pools, gmem_map-only breakdown, and res_top annotations
    void *p_dir = NULL, *p_gm = NULL, *p_nr = NULL;
    if (posix_memalign(&p_dir, 16384, 8 << 20) || posix_memalign(&p_gm, 16384, 12 << 20) || posix_memalign(&p_nr, 16384, 4 << 20)) abort();
    memset(p_dir, 0, 8 << 20); memset(p_gm, 0, 12 << 20); memset(p_nr, 0, 4 << 20);
    mtl_pool_add_flags(p_dir, 8 << 20, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    mtl_pool_add_flags(p_gm, 12 << 20, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    mtl_pool_add_flags(p_nr, 4 << 20, NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    {
        os_unfair_lock_lock(&g_mu);
        int idir = pool_held_base((uint64_t)(uintptr_t)p_dir, 1), igm = pool_held_base((uint64_t)(uintptr_t)p_gm, 1), inr = pool_held_base((uint64_t)(uintptr_t)p_nr, 1);
        int all_lazy = idir >= 0 && !g_pools[idir].buf && igm >= 0 && !g_pools[igm].buf && inr >= 0 && !g_pools[inr].buf;
        os_unfair_lock_unlock(&g_mu);
        CHECK(all_lazy, "ordinary pools defer zero-copy MTLBuffer allocation until first residency");
    }
    CHECK(mtl_addr((uint64_t)(uintptr_t)p_dir, 4096, &mb, &mo), "direct pool wires on mtl_addr");
    mtl_pool_addressed(p_gm, 12 << 20);
    CHECK(gmem_map() != nil, "gmem_map wires addressed pool without direct lookup");
    {
        os_unfair_lock_lock(&g_mu);
        int inr = pool_held_base((uint64_t)(uintptr_t)p_nr, 1);
        int nr_lazy = inr >= 0 && !g_pools[inr].buf && !g_pools[inr].res;
        os_unfair_lock_unlock(&g_mu);
        CHECK(nr_lazy, "non-resident ordinary pool stays unmaterialized after gmem_map");
    }

    nlines = census_capture("t_pool_use", ^{ res_top("t_pool_use"); mem_census("t_pool_use"); });
    unsigned long long rp_dn = 0, rp_db = 0, rp_gn = 0, rp_gb = 0, rp_on = 0, rp_ob = 0, rp_nn = 0, rp_nb = 0;
    int parsed_rp = sscanf(g_census_rp,
        "direct %llu (%llu MB); gmem_map-only %llu (%llu MB); other %llu (%llu MB); non-resident %llu (%llu MB)",
        &rp_dn, &rp_db, &rp_gn, &rp_gb, &rp_on, &rp_ob, &rp_nn, &rp_nb);
    CHECK(nlines >= 9 && parsed_rp == 8, "resident memory pools census line parses cleanly");
    CHECK(rp_dn == 1 && rp_db == 8 && rp_gn == 1 && rp_gb == 12 && rp_on == 0 && rp_nn == 1 && rp_nb == 4,
          "resident memory pools census separates direct, gmem_map-only, and non-resident pools");
    unsigned long long gmv_n = 0, gmv_b = 0, gmo_n = 0, gmo_b = 0, gmb_n = 0, gmb_b = 0, gmt_n = 0, gmt_b = 0, gmx_n = 0, gmx_b = 0, gme_n = 0, gme_b = 0, gmc_n = 0, gmc_b = 0, gmp_n = 0, gmp_b = 0;
    int parsed_gm = sscanf(g_census_gm,
        "virtual %llu (%llu MB), ordinary %llu (%llu MB); by reason: vbuf %llu (%llu MB), vtouch %llu (%llu MB), partial-vtex %llu (%llu MB), no-vtex %llu (%llu MB); flags: CPU_NO_ACCESS %llu (%llu MB), COMPRESSIBLE %llu (%llu MB)",
        &gmv_n, &gmv_b, &gmo_n, &gmo_b, &gmb_n, &gmb_b, &gmt_n, &gmt_b, &gmx_n, &gmx_b, &gme_n, &gme_b, &gmc_n, &gmc_b, &gmp_n, &gmp_b);
    CHECK(parsed_gm == 16 && gmv_n == 0 && gmo_n == 1 && gmo_b == 12 && gme_n == 1 && gme_b == 12 && gmc_n == 0 && gmp_n == 0,
          "gmem_map-only breakdown classifies ordinary no-vtex pool cleanly");
    CHECK(strstr(g_restop_bufs, "[pool flags 0x24, direct, other 1, tex 0]") != NULL,
          "res_top annotates directly looked-up shared pool with flags and counts");
    CHECK(strstr(g_restop_bufs, "[pool flags 0x22, gmem_map-only, other 0, tex 0]") != NULL,
          "res_top annotates gmem_map-only shared pool with flags and zero direct lookups");
    if (failed) { fprintf(stderr, "  rp: %s", g_census_rp); fprintf(stderr, "  gm: %s", g_census_gm); fprintf(stderr, "  bufs:\n%s", g_restop_bufs); }

    mtl_pool_del(p_dir); mtl_pool_del(p_gm); mtl_pool_del(p_nr);
    settle();
    free(p_dir); free(p_gm); free(p_nr);

    // 7. Carved partial-vtex pool census attribution & res_top ', sub' annotation (#4800)
    void *p_carve = NULL;
    if (posix_memalign(&p_carve, 16384, 8 << 20)) abort();
    memset(p_carve, 0, 8 << 20);
    pool_t carve_pool = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .mem = p_carve, .size = 8 << 20};
    mtl_pool_add_flags(p_carve, carve_pool.size, carve_pool.flags);
    // 1024x1024 RGBA8 block-linear = 4 MiB covering [0, 4 MiB) of the 8 MiB pool -> carved to 4 MiB sub-buffer over [4 MiB, 8 MiB)
    tex_t carve_tex = {.magic = MAGIC('T','E','X',0), .serial = 96201, .pool = &carve_pool, .mem = (uint8_t *)p_carve, .off = 0};
    carve_tex.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 1024, .height = 1024, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&carve_tex.d, &carve_tex.L); mtl_tex_init(&carve_tex);
    mtl_pool_addressed(p_carve, carve_pool.size);
    CHECK(gmem_map() != nil, "gmem_map carves 8 MiB partial-vtex pool to 4 MiB sub-buffer");
    nlines = census_capture("t_carve", ^{ res_top("t_carve"); mem_census("t_carve"); });
    gmv_n = gmv_b = gmo_n = gmo_b = gmb_n = gmb_b = gmt_n = gmt_b = gmx_n = gmx_b = gme_n = gme_b = gmc_n = gmc_b = gmp_n = gmp_b = 0;
    parsed_gm = sscanf(g_census_gm,
        "virtual %llu (%llu MB), ordinary %llu (%llu MB); by reason: vbuf %llu (%llu MB), vtouch %llu (%llu MB), partial-vtex %llu (%llu MB), no-vtex %llu (%llu MB); flags: CPU_NO_ACCESS %llu (%llu MB), COMPRESSIBLE %llu (%llu MB)",
        &gmv_n, &gmv_b, &gmo_n, &gmo_b, &gmb_n, &gmb_b, &gmt_n, &gmt_b, &gmx_n, &gmx_b, &gme_n, &gme_b, &gmc_n, &gmc_b, &gmp_n, &gmp_b);
    CHECK(nlines >= 8 && parsed_gm == 16 && gmo_n == 1 && gmo_b == 4 && gmx_n == 1 && gmx_b == 4,
          "census reports carved 4 MiB sub-buffer bytes (not 8 MiB whole pool) under partial-vtex");
    CHECK(strstr(g_restop_bufs, ", sub]") != NULL, "res_top annotates carved sub-buffer with ', sub'");
    if (failed) { fprintf(stderr, "  gm: %s", g_census_gm); fprintf(stderr, "  bufs:\n%s", g_restop_bufs); }
    mtl_tex_release(&carve_tex);
    mtl_pool_del(p_carve);
    settle();
    free(p_carve);

    // 8. Direct REACH_SPAN census attribution (count, MB, vbuf/unbuffered split, overlapping g_vtex MB)
    {
        void *sp_mem = NULL;
        if (posix_memalign(&sp_mem, 16384, 8 << 20)) abort();
        memset(sp_mem, 0, 8 << 20);
        const void *adds[2] = {sp_mem, (uint8_t *)sp_mem + (4 << 20)};
        const uint64_t szs[2] = {4 << 20, 4 << 20};
        mtl_pool_replace(NULL, 0, adds, szs, 2);
        pool_t sp_vpool = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL, .mem = sp_mem, .size = 8 << 20};
        tex_t sp_tex = {.magic = MAGIC('T','E','X',0), .serial = 96301, .pool = &sp_vpool, .mem = (uint8_t *)sp_mem + (4 << 20), .off = 4 << 20};
        sp_tex.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 1024, .height = 1024, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&sp_tex.d, &sp_tex.L); mtl_tex_init(&sp_tex);
        void *sb = NULL; uint64_t so = 0, sg = 0, sl = 0;
        CHECK(mtl_gpu_addr_len_why((uint64_t)(uintptr_t)sp_mem, MTL_LEN_UNKNOWN, &sb, &so, &sg, &sl, "SBUFQ") && sb && sl == (8 << 20),
              "unbuffered MTL_LEN_UNKNOWN creates 8 MiB REACH_SPAN over two virtual segments");
        nlines = census_capture("t_span", ^{ res_top("t_span"); mem_census("t_span"); });
        unsigned long long sp_cnt = 0, sp_mb = 0, sp_vb = 0, sp_ub = 0, sp_vt = 0;
        int parsed_sp = sscanf(g_census_sp, "%llu (%llu MB; vbuf-bounded %llu MB, unbuffered %llu MB, overlapping live g_vtex %llu MB)",
                               &sp_cnt, &sp_mb, &sp_vb, &sp_ub, &sp_vt);
        CHECK(nlines >= 9 && parsed_sp == 5 && sp_cnt == 1 && sp_mb == 8 && sp_vb == 0 && sp_ub == 8 && sp_vt == 4,
              "direct REACH_SPAN census reports count, unbuffered MB, and overlapping g_vtex MB");
        CHECK(strstr(g_restop_bufs, ", span(SBUFQ)]") != NULL, "res_top annotates REACH_SPAN with ', span(SBUFQ)'");
        if (failed) { fprintf(stderr, "  sp: %s", g_census_sp); fprintf(stderr, "  bufs:\n%s", g_restop_bufs); }
        mtl_tex_release(&sp_tex);
        mtl_pool_replace(adds, 2, NULL, NULL, 0);
        settle();
        free(sp_mem);
    }

    mtl_sub_commit(); mtl_drain(); free(na_mem); free(cv_mem);
    printf("t_mem_census: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
