// DM_NVN_TEXDUMP / DM_NVN_SNAPRAW / DM_NVN_TEXSNAP / DM_NVN_KEYSNAP across array layers,
// face-split + face-merge passes, and slice-merged MRT passes (PR #4737).
// Default runs CPU-only checks (CI); `--metal` also runs real GPU renders and checks every PNG/raw file.
#include "../nvn/nvn_mtl.m"
#include <dirent.h>
#include <time.h>
#include <unistd.h>

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static void test_target_path_cpu(void) {
    const char *saved = g_td_path;
    char buf[1024];

    g_td_path = "/tmp/d_%d.png";
    CHECK(td_target_path(buf, sizeof buf, 5, 0, 0, -1) && !strcmp(buf, "/tmp/d_500.png"),
          "single-digit layer/mip preserves ser*100+sl*10+lv");
    CHECK(td_target_path(buf, sizeof buf, 5, 3, 2, -1) && !strcmp(buf, "/tmp/d_532.png"),
          "single-digit non-zero layer and mip encode in decimal index");
    CHECK(td_target_path(buf, sizeof buf, 5, 10, 0, -1) && !strcmp(buf, "/tmp/d_0_t5_l10_m0.png"),
          "layer >= 10 spells out subresource instead of spilling into serial 6");
    CHECK(td_target_path(buf, sizeof buf, 6, 0, 0, -1) && !strcmp(buf, "/tmp/d_600.png"),
          "serial 6 layer 0 keeps its own path distinct from serial 5 layer 10");
    CHECK(td_target_path(buf, sizeof buf, 5, 0, 10, -1) && !strcmp(buf, "/tmp/d_0_t5_l0_m10.png"),
          "mip >= 10 spells out subresource instead of spilling into layer 1");
    uint64_t big_ser = (uint64_t)INT_MAX / 100u + 1u;
    char want_big[128];
    snprintf(want_big, sizeof want_big, "/tmp/d_0_t%llu_l0_m0.png", (unsigned long long)big_ser);
    CHECK(td_target_path(buf, sizeof buf, big_ser, 0, 0, -1) && !strcmp(buf, want_big),
          "serial exceeding INT_MAX/100 falls back to explicit suffix");
    CHECK(td_target_path(buf, sizeof buf, 5, 0, 1, 12) && !strcmp(buf, "/tmp/d_0_s012_5_1.png"),
          "TEXSNAP inserts _s<pass>_<ser>_<lv> before extension");

    g_td_path = "/tmp/dir.with.dot/out_%d";
    CHECK(td_target_path(buf, sizeof buf, 5, 10, 0, -1) && !strcmp(buf, "/tmp/dir.with.dot/out_0_t5_l10_m0"),
          "dot in parent directory without extension appends suffix at end");
    CHECK(td_target_path(buf, sizeof buf, 5, 0, 2, 7) && !strcmp(buf, "/tmp/dir.with.dot/out_0_s007_5_2"),
          "TEXSNAP ignores dots before last slash");

    char tiny[12];
    g_td_path = "/tmp/d_%d.png";
    CHECK(!td_target_path(tiny, sizeof tiny, 5, 0, 0, -1), "small buffer fails cleanly on short format");
    CHECK(!td_target_path(tiny, sizeof tiny, 5, 10, 0, -1), "small buffer fails cleanly on expanded suffix");

    g_td_path = saved;
}

static void test_pass_color_serial_cpu(void) {
    typeof(R) rsave = R;
    int na_save = g_fsm_na;
    fsm_draw fsave[FSM_MAX];
    memcpy(fsave, g_fsm, sizeof fsave);

    tex_t t0 = {.serial = 100}, t1 = {.serial = 101};
    memset(&R, 0, sizeof R);
    R.rt.n = 2; R.rt.color[0] = &t0; R.rt.color[1] = &t1;
    g_fsm_na = 0;
    CHECK(pass_color_serial(0) == 100 && pass_color_serial(1) == 101 && pass_color_serial(2) == 0,
          "normal pass serial lookup respects R.rt.n");

    R.rt.n = 4;
    for (int i = 0; i < 4; i++) R.rt.color[i] = &t0;
    g_fsm_na = 7;
    for (int k = 0; k < 7; k++) g_fsm[k].ser = 200u + (uint64_t)k;
    CHECK(pass_color_serial(0) == 100, "face-merged attachment 0 keeps first draw serial");
    CHECK(pass_color_serial(1) == 200 && pass_color_serial(2) == 201,
          "face-merged attachments inside R.rt.n take joined draw serials");
    CHECK(pass_color_serial(5) == 204 && pass_color_serial(7) == 206,
          "face-merged attachments beyond R.rt.n take joined draw serials safely");
    CHECK(pass_color_serial(8) == 0, "attachment beyond g_fsm_na and R.rt.n returns 0");

    memcpy(g_fsm, fsave, sizeof fsave);
    g_fsm_na = na_save;
    R = rsave;
}

static void *stage_texdump_worker(void *arg) {
    dm_gfx_texdump_next((const char *)arg);
    return NULL;
}

static void test_texdump_next_cpu(void) {
    const char *env_save = getenv("DM_NVN_TEXDUMP");
    char *env_copy = env_save ? strdup(env_save) : NULL;
    uint64_t cur_save = atomic_load(&g_cur_frame);

    // 1. Live request before first td_note stages cleanly without calling td_note/td_dump on caller thread
    //    and takes precedence over DM_NVN_TEXDUMP=0:... even when g_cur_frame > 0.
    setenv("DM_NVN_TEXDUMP", "0:/tmp/env_%d.png", 1);
    g_td_frame = -2; g_td_done = 0; g_td_layers = 0; g_td_lcount = 0; g_td_lframe = -1;
    g_td_path = NULL; g_td_list = nil;
    atomic_store(&g_cur_frame, 5);
    dm_gfx_texdump_next("/tmp/live_%d.png");
    CHECK(g_td_frame == -2 && g_td_done == 0 && atomic_load(&g_td_req_pending) == 1,
          "dm_gfx_texdump_next stages request without mutating active state or running td_note on caller");
    td_note(nil, 0);
    CHECK(atomic_load(&g_td_req_pending) == 0 && g_td_frame == 6 && g_td_done == 0 && g_td_layers == 0 &&
          g_td_path && !strcmp(g_td_path, "/tmp/live_%d.png"),
          "td_note applies staged live request and ignores DM_NVN_TEXDUMP=0");

    // 2. Live request overrides an active DM_NVN_TEXDUMP=layers= filter and clears layer state.
    setenv("DM_NVN_TEXDUMP", "layers=999:/tmp/layer_%d.png", 1);
    g_td_frame = -2; g_td_done = 0; g_td_layers = 0; g_td_lcount = 0; g_td_lframe = -1;
    g_td_path = NULL; g_td_list = nil;
    atomic_store(&g_cur_frame, 10);
    td_note(nil, 0);
    CHECK(g_td_layers == 999 && g_td_frame == 10 && g_td_lframe == 10,
          "DM_NVN_TEXDUMP=layers arms layer selector on first td_note");
    dm_gfx_texdump_next("/tmp/override_%d.png");
    CHECK(g_td_layers == 999 && g_td_frame == 10,
          "staging live request leaves active layer state intact until replay thread consumes it");
    atomic_store(&g_cur_frame, 11);
    td_note(nil, 0);
    CHECK(g_td_layers == 0 && g_td_lcount == 0 && g_td_lframe == -1 && g_td_frame == 11 && g_td_done == 0 &&
          g_td_path && !strcmp(g_td_path, "/tmp/override_%d.png"),
          "td_note clears active layers= filter when applying live request");

    // 3. Live request overrides an already-completed layers= dump (g_td_done=1, g_td_lcount>=g_td_layers),
    //    and a second staged request replaces an unconsumed one cleanly.
    g_td_layers = 5; g_td_lcount = 12; g_td_lframe = 11; g_td_frame = 11; g_td_done = 1;
    atomic_store(&g_cur_frame, 20);
    dm_gfx_texdump_next("/tmp/first_%d.png");
    dm_gfx_texdump_next("/tmp/second_%d.png");
    atomic_store(&g_cur_frame, 21);
    td_note(nil, 0);
    CHECK(g_td_layers == 0 && g_td_lcount == 0 && g_td_lframe == -1 && g_td_frame == 21 && g_td_done == 0 &&
          g_td_path && !strcmp(g_td_path, "/tmp/second_%d.png"),
          "td_note clears completed layers= state and takes newest staged request");

    // 4. Cross-thread handoff from a DM_CTL-like background pthread to the replay thread.
    g_td_layers = 7; g_td_lcount = 3; g_td_lframe = 21; g_td_frame = 21; g_td_done = 0;
    atomic_store(&g_cur_frame, 30);
    pthread_t th;
    int rc = pthread_create(&th, NULL, stage_texdump_worker, (void *)"/tmp/thread_%d.png");
    CHECK(rc == 0, "spawn background thread to stage live texdump request");
    if (rc == 0) pthread_join(th, NULL);
    atomic_store(&g_cur_frame, 31);
    td_note(nil, 0);
    CHECK(g_td_layers == 0 && g_td_frame == 31 && g_td_done == 0 &&
          g_td_path && !strcmp(g_td_path, "/tmp/thread_%d.png"),
          "background-staged live texdump request applies cleanly on replay thread");

    // Restore clean state for subsequent tests.
    free(g_td_path_owned); g_td_path_owned = NULL; g_td_path = NULL;
    g_td_list = nil; g_td_frame = -2; g_td_done = 0; g_td_layers = 0; g_td_lcount = 0; g_td_lframe = -1;
    atomic_store(&g_cur_frame, cur_save);
    if (env_copy) { setenv("DM_NVN_TEXDUMP", env_copy, 1); free(env_copy); }
    else unsetenv("DM_NVN_TEXDUMP");
}

typedef struct { uint8_t p[65536]; size_t n; } chain;
static void emit(chain *c, unsigned op, const void *a, size_t n) {
    size_t sz = (8 + n + 7) & ~7ull;
    if (c->n + sz > sizeof c->p) abort();
    op_hdr h = {op, (uint32_t)sz};
    memcpy(c->p + c->n, &h, 8);
    if (n) memcpy(c->p + c->n + 8, a, n);
    c->n += sz;
}
static tex_t make_array_tex(uint64_t serial, int layers, int levels) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial, .off = (int64_t)serial << 20};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D_ARRAY, .format = NVN_FORMAT_RGBA8,
                        .width = 8, .height = 8, .depth = layers, .levels = levels, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    return t;
}
static NvProg *make_prog(id<MTLLibrary> lib, prog_t *pg, NSString *fs_name, const char *key, uint8_t cmask) {
    static uint64_t next_ser = 950000;
    pg->serial = ++next_ser;
    NvShader *vs = [NvShader new], *fs = [NvShader new];
    vs->stage = 0; fs->stage = 1;
    vs->fn = fn4_note([lib newFunctionWithName:@"v"], lib, @"v", nil);
    fs->fn = fn4_note([lib newFunctionWithName:fs_name], lib, fs_name, nil);
    snprintf(vs->key, sizeof vs->key, "td_vs");
    snprintf(fs->key, sizeof fs->key, "%s", key);
    fs->rf.color_known = 1; fs->rf.color_mask = cmask;
    fs->rf.fcols_known = 1; fs->rf.fcols = cmask;
    NvProg *p = [NvProg new]; p->sh[0] = vs; p->sh[1] = fs;
    serial_put(pg->serial, p);
    return p;
}
static void emit_faces(chain *c, const tex_t *t, int level, int base) {
    p_set_rt r = {.n = 6};
    for (int i = 0; i < 6; i++) {
        r.color[i] = t; r.has_cview[i] = 1;
        r.cview[i] = (view_t){.set_levels = 1, .set_layers = 1, .base_level = (uint8_t)level,
                              .nlevels = 1, .min_layer = (uint16_t)(base + 5 - i), .nlayers = 1};
    }
    emit(c, OP_SET_RT, &r, sizeof r);
    p_draw d = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};
    emit(c, OP_DRAW, &d, sizeof d);
}
static void emit_mrt_slice(chain *c, const tex_t *a, const tex_t *b, int layer) {
    p_set_rt r = {.n = 2};
    r.color[0] = a; r.has_cview[0] = 1; r.cview[0] = (view_t){.set_layers = 1, .min_layer = (uint16_t)layer, .nlayers = 1};
    r.color[1] = b; r.has_cview[1] = 1; r.cview[1] = (view_t){.set_layers = 1, .min_layer = (uint16_t)layer, .nlayers = 1};
    emit(c, OP_SET_RT, &r, sizeof r);
    p_draw d = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};
    emit(c, OP_DRAW, &d, sizeof d);
}
static void wait_amp_builds(void) {
    struct timespec ts = {0, 1000000};
    for (int i = 0; i < g_sm_amp_n; i++) {
        for (int k = 0; k < 2000; k++) {
            os_unfair_lock_lock(&g_sm_amp_lock);
            int done = g_sm_amp[i].done;
            os_unfair_lock_unlock(&g_sm_amp_lock);
            if (done) break;
            nanosleep(&ts, NULL);
        }
    }
}
static void clear_array(const tex_t *t, int levels, int layers) {
    id<MTLTexture> mt = tex_mtl(t);
    id<MTLCommandBuffer> cb = [g_q commandBuffer];
    for (int lv = 0; lv < levels; lv++) {
        for (int sl = 0; sl < layers; sl++) {
            MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
            d.colorAttachments[0].texture = mt;
            d.colorAttachments[0].level = (NSUInteger)lv;
            d.colorAttachments[0].slice = (NSUInteger)sl;
            d.colorAttachments[0].loadAction = MTLLoadActionClear;
            d.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0);
            d.colorAttachments[0].storeAction = MTLStoreActionStore;
            [[cb renderCommandEncoderWithDescriptor:d] endEncoding];
        }
    }
    [cb commit]; [cb waitUntilCompleted];
}
static void run_chain(chain *c) {
    state_reset(); memset(&R, 0, sizeof R); g_csh_n = 0;
    mtl_sub_begin(); mtl_exec(c->p); mtl_sub_commit(); mtl_drain();
}
static int file_exists(const char *path) { return access(path, R_OK) == 0; }
static int check_raw_rgba8(const char *path, NSUInteger dim, const uint8_t want[4]) {
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    char hdr[128], end = 0;
    unsigned long w = 0, h = 0, pf = 0;
    size_t row = 0;
    size_t bytes = dim * dim * 4u;
    uint8_t data[256] = {0};
    int ok = bytes <= sizeof data && fgets(hdr, sizeof hdr, f) && !feof(f) &&
             sscanf(hdr, "%lu %lu %lu %zu%c", &w, &h, &pf, &row, &end) == 5 && end == '\n' &&
             w == (unsigned long)dim && h == (unsigned long)dim &&
             pf == (unsigned long)MTLPixelFormatRGBA8Unorm && row == dim * 4u &&
             fread(data, 1, bytes, f) == bytes;
    fclose(f);
    if (!ok) return 0;
    for (size_t i = 0; i < dim * dim; i++) if (memcmp(data + i * 4u, want, 4) != 0) return 0;
    return 1;
}
static void clean_dir(const char *dir) {
    DIR *d = opendir(dir);
    if (!d) return;
    struct dirent *de;
    while ((de = readdir(d))) {
        if (de->d_name[0] == '.') continue;
        char p[1024];
        snprintf(p, sizeof p, "%s/%s", dir, de->d_name);
        unlink(p);
    }
    closedir(d);
    rmdir(dir);
}

static void test_metal_texdump(void) {
    mtl_init();
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@
        "#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint id [[vertex_id]]) { return float4(id == 1 ? 3.0 : -1.0, id == 2 ? 3.0 : -1.0, 0.0, 1.0); }\n"
        "struct Six { float4 c0 [[color(0)]], c1 [[color(1)]], c2 [[color(2)]], c3 [[color(3)]], c4 [[color(4)]], c5 [[color(5)]]; };\n"
        "fragment Six six_x() { return {float4(0,1,1,1), float4(0.2,0.8,1,1), float4(0.4,0.6,1,1), float4(0.6,0.4,1,1), float4(0.8,0.2,1,1), float4(1,0,1,1)}; }\n"
        "fragment Six six_y() { return {float4(0,1,0.5,1), float4(0.2,0.8,0.5,1), float4(0.4,0.6,0.5,1), float4(0.6,0.4,0.5,1), float4(0.8,0.2,0.5,1), float4(1,0,0.5,1)}; }\n"
        "struct Two { float4 c0 [[color(0)]], c1 [[color(1)]]; };\n"
        "fragment Two mrt_5() { return {float4(0.2,0,0,1), float4(0,0.2,0,1)}; }\n"
        "fragment Two mrt_4() { return {float4(0.6,0,0,1), float4(0,0.6,0,1)}; }\n"
        "fragment Two mrt_3() { return {float4(1.0,0,0,1), float4(0,1.0,0,1)}; }\n"
        "fragment float4 dummy() { return float4(1,1,1,1); }\n"
        options:nil error:&err];
    CHECK(lib != nil, "compile Metal shader library");
    if (!lib) { fprintf(stderr, "shader error: %s\n", err.localizedDescription.UTF8String); return; }

    prog_t pg_x = {0}, pg_y = {0}, pg_m5 = {0}, pg_m4 = {0}, pg_m3 = {0}, pg_d = {0};
    make_prog(lib, &pg_x, @"six_x", "td_six_x", 0x3f);
    make_prog(lib, &pg_y, @"six_y", "td_six_y", 0x3f);
    make_prog(lib, &pg_m5, @"mrt_5", "td_mrt_5", 0x03);
    make_prog(lib, &pg_m4, @"mrt_4", "td_mrt_4", 0x03);
    make_prog(lib, &pg_m3, @"mrt_3", "td_mrt_3", 0x03);
    make_prog(lib, &pg_d, @"dummy", "td_dummy", 0x01);

    tex_t x = make_array_tex(8101, 6, 2);
    tex_t y = make_array_tex(8102, 12, 2);   // layers 10 and 11 exercise the fallback name (no collision with 8103)
    tex_t s0 = make_array_tex(8103, 6, 1);
    tex_t s1 = make_array_tex(8104, 6, 1);
    tex_t trig = make_array_tex(8105, 1, 1); trig.d.target = NVN_TEXTURE_TARGET_2D; nvn_tex_layout(&trig.d, &trig.L);

    chain work = {0};
    const struct { const tex_t *t; const prog_t *pg; int lv, base; } order[6] = {
        {&x, &pg_x, 0, 0}, {&x, &pg_x, 1, 0},
        {&y, &pg_y, 0, 0}, {&y, &pg_y, 1, 0},
        {&y, &pg_y, 0, 6}, {&y, &pg_y, 1, 6},
    };
    for (int i = 0; i < 6; i++) {
        p_bind_program bp = {order[i].pg, 3};
        emit(&work, OP_BIND_PROGRAM, &bp, sizeof bp);
        emit_faces(&work, order[i].t, order[i].lv, order[i].base);
    }
    const struct { const prog_t *pg; int sl; } slices[3] = {
        {&pg_m5, 5}, {&pg_m4, 4}, {&pg_m3, 3},   // descending: first draw slice 5 != sm_lo (3)
    };
    for (int i = 0; i < 3; i++) {
        p_bind_program bp = {slices[i].pg, 3};
        emit(&work, OP_BIND_PROGRAM, &bp, sizeof bp);
        emit_mrt_slice(&work, &s0, &s1, slices[i].sl);
    }
    emit(&work, OP_END, NULL, 0);

    // Warm up face-split and slice-merge pipelines before the capture frame.
    run_chain(&work);
    wait_amp_builds();
    clear_array(&x, 2, 6);
    clear_array(&y, 2, 12);
    clear_array(&s0, 1, 6);
    clear_array(&s1, 1, 6);

    char tmpl[] = "/tmp/dm_t_texdump_XXXXXX";
    char *dir = mkdtemp(tmpl);
    CHECK(dir != NULL, "create temporary dump directory");
    if (!dir) return;

    char dump_spec[512];
    snprintf(dump_spec, sizeof dump_spec, "10:%s/t_%%d.png", dir);
    setenv("DM_NVN_TEXDUMP", dump_spec, 1);
    setenv("DM_NVN_SNAPRAW", "1", 1);
    setenv("DM_NVN_TEXSNAP", "0", 1);
    g_td_frame = -2; g_td_done = 0; g_td_layers = 0; g_td_lcount = 0; g_td_lframe = -1; g_td_list = nil;
    g_ts_n = -1; g_ts_on = 0; g_ts_curf = ~0ull;

    const char *fs_sw = getenv("DM_NVN_FACE_SPLIT"), *fm_sw = getenv("DM_NVN_FACE_MERGE");
    int split_on = !(fs_sw && !strcmp(fs_sw, "0"));
    int merge_on = split_on && !(fm_sw && !strcmp(fm_sw, "0"));

    uint64_t fsp0 = g_fsp_npass, fsm0 = g_fsm_moved, sm0 = g_sm_ncont;
    atomic_store(&g_cur_frame, 10);
    run_chain(&work);
    CHECK(!mtl_last_commit_error(), "capture frame completes without GPU error");
    CHECK(g_fsp_npass - fsp0 == (uint64_t)(split_on ? (merge_on ? 2 : 6) : 0),
          "face-split pass count matches switch mode");
    CHECK(g_fsm_moved - fsm0 == (uint64_t)(merge_on ? 4 : 0),
          "face-merge moved draw count matches switch mode");
    CHECK(!sm_on() || !sm_mrt_on() || g_sm_ncont - sm0 == 2,
          "MRT slice-merged pass continues across layers 5, 4, 3");

    // Advance to frame 11 and open one pass so td_note triggers td_dump() on the frame boundary.
    chain next = {0};
    p_bind_program bpd = {&pg_d, 3};
    p_set_rt rtd = {.n = 1}; rtd.color[0] = &trig;
    p_draw tri = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};
    emit(&next, OP_BIND_PROGRAM, &bpd, sizeof bpd);
    emit(&next, OP_SET_RT, &rtd, sizeof rtd);
    emit(&next, OP_DRAW, &tri, sizeof tri);
    emit(&next, OP_END, NULL, 0);
    atomic_store(&g_cur_frame, 11);
    run_chain(&next);

    // Check every face of x (layers 0..5, mips 0..1) and y (layers 0..11, mips 0..1).
    int face_ok = 1;
    for (int lv = 0; lv < 2; lv++) {
        NSUInteger dim = 8u >> lv;
        for (int sl = 0; sl < 6; sl++) {
            int k = 5 - sl;
            uint8_t want[4] = {(uint8_t)(51 * k), (uint8_t)(255 - 51 * k), 255, 255};
            char png[1024], raw[1048];
            snprintf(png, sizeof png, "%s/t_%d.png", dir, 8101 * 100 + sl * 10 + lv);
            snprintf(raw, sizeof raw, "%s.raw", png);
            if (!file_exists(png) || !check_raw_rgba8(raw, dim, want)) face_ok = 0;
        }
        for (int sl = 0; sl < 12; sl++) {
            int k = 5 - (sl % 6);
            uint8_t want[4] = {(uint8_t)(51 * k), (uint8_t)(255 - 51 * k), 128, 255};
            char png[1024], raw[1048];
            if (sl < 10) snprintf(png, sizeof png, "%s/t_%d.png", dir, 8102 * 100 + sl * 10 + lv);
            else snprintf(png, sizeof png, "%s/t_0_t8102_l%d_m%d.png", dir, sl, lv);
            snprintf(raw, sizeof raw, "%s.raw", png);
            if (!file_exists(png) || !check_raw_rgba8(raw, dim, want)) face_ok = 0;
        }
    }
    CHECK(face_ok, "every face-split layer/mip PNG and SNAPRAW file exists with exact layer pixels");

    // Check slice-merged MRT targets s0 (8103) and s1 (8104): layers 5, 4, 3 present and exact; layer 0 absent.
    int sm_ok = 1;
    const uint8_t sm_vals[3] = {51, 153, 255};   // 0.2, 0.6, 1.0 for slices 5, 4, 3
    for (int i = 0; i < 3; i++) {
        int sl = 5 - i;
        uint8_t w0[4] = {sm_vals[i], 0, 0, 255}, w1[4] = {0, sm_vals[i], 0, 255};
        char p0[1024], r0[1048], p1[1024], r1[1048];
        snprintf(p0, sizeof p0, "%s/t_%d.png", dir, 8103 * 100 + sl * 10);
        snprintf(r0, sizeof r0, "%s.raw", p0);
        snprintf(p1, sizeof p1, "%s/t_%d.png", dir, 8104 * 100 + sl * 10);
        snprintf(r1, sizeof r1, "%s.raw", p1);
        if (!file_exists(p0) || !check_raw_rgba8(r0, 8, w0)) sm_ok = 0;
        if (!file_exists(p1) || !check_raw_rgba8(r1, 8, w1)) sm_ok = 0;
    }
    char absent0[1024], absent1[1024];
    snprintf(absent0, sizeof absent0, "%s/t_%d.png", dir, 8103 * 100);
    snprintf(absent1, sizeof absent1, "%s/t_%d.png", dir, 8104 * 100);
    if (file_exists(absent0) || file_exists(absent1)) sm_ok = 0;
    CHECK(sm_ok, "slice-merged MRT targets dump drawn layers 5/4/3 without phantom layer 0");

    // Check TEXSNAP pass 0 deduplication and joined serial attribution.
    char ts_x_png[1024], ts_x_raw[1048], ts_y_png[1024], ts_y_raw[1048];
    snprintf(ts_x_png, sizeof ts_x_png, "%s/t_0_s000_8101_0.png", dir);
    snprintf(ts_x_raw, sizeof ts_x_raw, "%s/t_810100.png_s000.raw", dir);
    snprintf(ts_y_png, sizeof ts_y_png, "%s/t_0_s000_8102_0.png", dir);
    snprintf(ts_y_raw, sizeof ts_y_raw, "%s/t_810200.png_s000.raw", dir);
    uint8_t x_sl0[4] = {255, 0, 255, 255}, y_sl0[4] = {255, 0, 128, 255};
    CHECK(file_exists(ts_x_png) && check_raw_rgba8(ts_x_raw, 8, x_sl0),
          "TEXSNAP pass 0 saves attachment 0 PNG and raw");
    CHECK(file_exists(ts_y_png) == merge_on && (!merge_on || check_raw_rgba8(ts_y_raw, 8, y_sl0)),
          "TEXSNAP pass 0 saves joined texture under its own serial only when face-merged");

    // Verify exact file count in directory: 36 face pairs + 6 slice-merged pairs + (1 or 2) TEXSNAP pairs = 86 or 88 files.
    int nfiles = 0;
    DIR *d = opendir(dir);
    if (d) { struct dirent *de; while ((de = readdir(d))) if (de->d_name[0] != '.') nfiles++; closedir(d); }
    int want_files = (36 + 6 + (merge_on ? 2 : 1)) * 2;
    CHECK(nfiles == want_files, "exact PNG + raw file count with no duplicates or collisions");

    // Verify DM_NVN_TEXDUMP=layers=<n> counts 6 face-split draws + 3 MRT slice-merged layers = 9 regardless of merging.
    char layer_spec[512];
    snprintf(layer_spec, sizeof layer_spec, "layers=999:%s/l_%%d.png", dir);
    setenv("DM_NVN_TEXDUMP", layer_spec, 1);
    unsetenv("DM_NVN_TEXSNAP");
    g_td_frame = -2; g_td_done = 0; g_td_layers = 0; g_td_lcount = 0; g_td_lframe = -1; g_td_list = nil;
    g_ts_n = -1; g_ts_on = 0; g_ts_curf = ~0ull;
    atomic_store(&g_cur_frame, 20);
    run_chain(&work);
    CHECK(g_td_lcount == 9, "DM_NVN_TEXDUMP=layers counts 6 face-split + 3 MRT slice draws identically across merge modes");

    // Verify a live dm_gfx_texdump_next request overrides the active layers=999 filter and dumps frame 21.
    char live_path[512], live_png[1024], live_raw[1048];
    snprintf(live_path, sizeof live_path, "%s/live_%%d.png", dir);
    dm_gfx_texdump_next(live_path);
    atomic_store(&g_cur_frame, 21);
    run_chain(&next);
    atomic_store(&g_cur_frame, 22);
    run_chain(&next);
    snprintf(live_png, sizeof live_png, "%s/live_%d.png", dir, (int)(trig.serial * 100));
    snprintf(live_raw, sizeof live_raw, "%s.raw", live_png);
    const uint8_t white[4] = {255, 255, 255, 255};
    CHECK(g_td_layers == 0 && g_td_done == 1 && file_exists(live_png) && check_raw_rgba8(live_raw, 8, white),
          "dm_gfx_texdump_next overrides active layers= filter and dumps next frame");

    // Verify ks_note records joined attachment serials from pass_color_serial.
    char ks_spec[512];
    snprintf(ks_spec, sizeof ks_spec, "td_six:0:1:%s", dir);
    setenv("DM_NVN_KEYSNAP", ks_spec, 1);
    ks_reset();
    MTL4RenderPassDescriptor *pd = [MTL4RenderPassDescriptor new];
    pd.colorAttachments[0].texture = tex_mtl(&x); pd.colorAttachments[0].level = 0; pd.colorAttachments[0].slice = 0;
    pd.colorAttachments[1].texture = tex_mtl(&y); pd.colorAttachments[1].level = 0; pd.colorAttachments[1].slice = 0;
    pd.colorAttachments[2].texture = tex_mtl(&y); pd.colorAttachments[2].level = 0; pd.colorAttachments[2].slice = 6;
    memset(&R, 0, sizeof R);
    R.rt.n = 6; for (int i = 0; i < 6; i++) R.rt.color[i] = &x;
    g_fsm_na = 2; g_fsm[0].ser = y.serial; g_fsm[1].ser = y.serial;
    ks_note(pd, 3);
    CHECK(g_ks_pass_natt == 3 && g_ks_pass_att[0].ser == 8101 && g_ks_pass_att[1].ser == 8102 && g_ks_pass_att[2].ser == 8102,
          "ks_note records joined face-merge attachment serials instead of R.rt.color[i]");
    g_fsm_na = 0;
    ks_reset();

    clean_dir(dir);
}

static void test_metal_texraw(void) {
    mtl_init();
    char dir[256];
    snprintf(dir, sizeof dir, "/tmp/t_texraw_%d", (int)getpid());
    clean_dir(dir);
    CHECK(mkdir(dir, 0755) == 0, "create texraw temp dir");

    // 1. 2D RGBA8 with 4 mips: distinct pixels per level; verify level 2 dump and out-of-range rejection.
    MTLTextureDescriptor *d2 = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:8 height:8 mipmapped:YES];
    d2.storageMode = MTLStorageModeShared;
    id<MTLTexture> t2 = [g_dev newTextureWithDescriptor:d2];
    CHECK(t2 != nil, "create 2D mipmapped texture for texraw");
    if (t2) {
        for (NSUInteger lv = 0; lv < 4; lv++) {
            NSUInteger e = 8u >> lv;
            uint8_t px[8 * 8 * 4];
            for (NSUInteger i = 0; i < e * e; i++) {
                px[i * 4 + 0] = (uint8_t)(0x10u + lv * 0x20u);
                px[i * 4 + 1] = (uint8_t)(i + 1u);
                px[i * 4 + 2] = (uint8_t)(0xA0u + lv);
                px[i * 4 + 3] = 0xFFu;
            }
            [t2 replaceRegion:MTLRegionMake2D(0, 0, e, e) mipmapLevel:lv withBytes:px bytesPerRow:e * 4u];
        }
        serial_put(8201, t2);
        char p_ok[512], p_oob[512];
        snprintf(p_ok, sizeof p_ok, "%s/mip2.raw", dir);
        snprintf(p_oob, sizeof p_oob, "%s/oob.raw", dir);
        dm_gfx_texraw(8201, 2, p_ok);
        dm_gfx_texraw(8201, 4, p_oob);
        CHECK(!file_exists(p_oob), "texraw rejects out-of-range mip level without creating output file");
        FILE *f = fopen(p_ok, "rb");
        int ok = 0;
        if (f) {
            char hdr[128], end = 0;
            unsigned long w = 0, h = 0, pf = 0, row = 0;
            uint8_t data[64] = {0};
            ok = fgets(hdr, sizeof hdr, f) &&
                 sscanf(hdr, "%lu %lu %lu %lu%c", &w, &h, &pf, &row, &end) == 5 && end == '\n' &&
                 w == 2 && h == 2 && pf == (unsigned long)MTLPixelFormatRGBA8Unorm && row == 32 &&
                 fread(data, 1, sizeof data, f) == sizeof data;
            fclose(f);
            if (ok) {
                const uint8_t want0[8] = {0x50, 1, 0xA2, 0xFF, 0x50, 2, 0xA2, 0xFF};
                const uint8_t want1[8] = {0x50, 3, 0xA2, 0xFF, 0x50, 4, 0xA2, 0xFF};
                ok = !memcmp(data, want0, 8) && !memcmp(data + 32, want1, 8);
            }
        }
        CHECK(ok, "texraw dumps requested 2D mip level with exact padded header and pixels");
        serial_del(8201);
    }

    // 2. 3D RGBA8 (4x4x4, 3 mips): level 1 shrinks depth to 2 planes.
    MTLTextureDescriptor *d3 = [MTLTextureDescriptor new];
    d3.textureType = MTLTextureType3D;
    d3.pixelFormat = MTLPixelFormatRGBA8Unorm;
    d3.width = 4; d3.height = 4; d3.depth = 4; d3.mipmapLevelCount = 3;
    d3.storageMode = MTLStorageModeShared;
    id<MTLTexture> t3 = [g_dev newTextureWithDescriptor:d3];
    CHECK(t3 != nil, "create 3D mipmapped texture for texraw");
    if (t3) {
        uint8_t lv1[2 * 2 * 2 * 4];
        for (NSUInteger z = 0; z < 2; z++)
            for (NSUInteger i = 0; i < 4; i++) {
                size_t o = (z * 4u + i) * 4u;
                lv1[o + 0] = (uint8_t)(0x30u + z * 0x40u);
                lv1[o + 1] = (uint8_t)(i + 1u);
                lv1[o + 2] = 0xCCu;
                lv1[o + 3] = 0xFFu;
            }
        [t3 replaceRegion:MTLRegionMake3D(0, 0, 0, 2, 2, 2) mipmapLevel:1 slice:0 withBytes:lv1 bytesPerRow:8 bytesPerImage:16];
        serial_put(8202, t3);
        char p3[512];
        snprintf(p3, sizeof p3, "%s/3d_mip1.raw", dir);
        dm_gfx_texraw(8202, 1, p3);
        FILE *f = fopen(p3, "rb");
        int ok = 0;
        if (f) {
            char hdr[128], end = 0;
            unsigned long w = 0, h = 0, pf = 0, row = 0, ns = 0;
            uint8_t data[128] = {0};
            ok = fgets(hdr, sizeof hdr, f) &&
                 sscanf(hdr, "%lu %lu %lu %lu %lu%c", &w, &h, &pf, &row, &ns, &end) == 6 && end == '\n' &&
                 w == 2 && h == 2 && pf == (unsigned long)MTLPixelFormatRGBA8Unorm && row == 32 && ns == 2 &&
                 fread(data, 1, sizeof data, f) == sizeof data;
            fclose(f);
            if (ok) {
                const uint8_t z0r0[8] = {0x30, 1, 0xCC, 0xFF, 0x30, 2, 0xCC, 0xFF};
                const uint8_t z1r1[8] = {0x70, 3, 0xCC, 0xFF, 0x70, 4, 0xCC, 0xFF};
                ok = !memcmp(data, z0r0, 8) && !memcmp(data + 64 + 32, z1r1, 8);
            }
        }
        CHECK(ok, "texraw shrinks 3D depth with mip level and writes every plane");
        serial_del(8202);
    }

    // 3. 1x1 BC3 mip inside an NvPkg: row=16 holds the full 16-byte compressed block.
    MTLTextureDescriptor *dbc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBC3_RGBA width:4 height:4 mipmapped:YES];
    dbc.storageMode = MTLStorageModeShared;
    id<MTLTexture> tbc = [g_dev newTextureWithDescriptor:dbc];
    CHECK(tbc != nil, "create BC3 mipmapped texture for texraw");
    if (tbc) {
        const uint8_t blk0[16] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16};
        const uint8_t blk2[16] = {0xA1,0xB2,0xC3,0xD4,0xE5,0xF6,0x11,0x22,0x33,0x44,0x55,0x66,0x77,0x88,0x99,0xAA};
        [tbc replaceRegion:MTLRegionMake2D(0, 0, 4, 4) mipmapLevel:0 withBytes:blk0 bytesPerRow:16];
        [tbc replaceRegion:MTLRegionMake2D(0, 0, 1, 1) mipmapLevel:2 withBytes:blk2 bytesPerRow:16];
        NvPkg *pk = [NvPkg new];
        pk->tex = tbc;
        serial_put(8203, pk);
        char pbc[512];
        snprintf(pbc, sizeof pbc, "%s/bc3_mip2.raw", dir);
        dm_gfx_texraw(8203, 2, pbc);
        FILE *f = fopen(pbc, "rb");
        int ok = 0;
        if (f) {
            char hdr[128], end = 0;
            unsigned long w = 0, h = 0, pf = 0, row = 0;
            uint8_t data[16] = {0};
            ok = fgets(hdr, sizeof hdr, f) &&
                 sscanf(hdr, "%lu %lu %lu %lu%c", &w, &h, &pf, &row, &end) == 5 && end == '\n' &&
                 w == 1 && h == 1 && pf == (unsigned long)MTLPixelFormatBC3_RGBA && row == 16 &&
                 fread(data, 1, sizeof data, f) == sizeof data && !memcmp(data, blk2, 16);
            fclose(f);
        }
        CHECK(ok, "texraw unwraps NvPkg and dumps a 1x1 BC3 mip block");
        serial_del(8203);
    }

    // 4. Buffer texture is rejected cleanly instead of triggering a Metal blit validation error.
    id<MTLBuffer> tb_buf = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    MTLTextureDescriptor *dtb = [MTLTextureDescriptor new];
    dtb.textureType = MTLTextureTypeTextureBuffer;
    dtb.pixelFormat = MTLPixelFormatRGBA8Unorm;
    dtb.width = 16; dtb.height = 1; dtb.depth = 1; dtb.mipmapLevelCount = 1;
    dtb.storageMode = MTLStorageModeShared;
    id<MTLTexture> ttb = tb_buf ? [tb_buf newTextureWithDescriptor:dtb offset:0 bytesPerRow:64] : nil;
    CHECK(ttb != nil, "create TextureBuffer for texraw rejection check");
    if (ttb) {
        serial_put(8204, ttb);
        char ptb[512];
        snprintf(ptb, sizeof ptb, "%s/tbuf.raw", dir);
        dm_gfx_texraw(8204, 0, ptb);
        CHECK(!file_exists(ptb), "texraw rejects TextureBuffer without blitting or creating output file");
        serial_del(8204);
    }

    // 5. Frame-dump DM_NVN_TEXRAW=info skips a 2x MSAA texture, still saves the single-sample target,
    // and rounds a 1x1 BC3 texture's row up to a full 16-byte compressed block.
    MTLTextureDescriptor *dms = [MTLTextureDescriptor new];
    dms.textureType = MTLTextureType2DMultisample;
    dms.pixelFormat = MTLPixelFormatRGBA8Unorm;
    dms.width = 8; dms.height = 8; dms.sampleCount = 2;
    dms.usage = MTLTextureUsageRenderTarget;
    dms.storageMode = MTLStorageModePrivate;
    id<MTLTexture> tms = [g_dev newTextureWithDescriptor:dms];
    MTLTextureDescriptor *dr = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:8 height:8 mipmapped:NO];
    dr.storageMode = MTLStorageModeShared;
    id<MTLTexture> tr = [g_dev newTextureWithDescriptor:dr];
    MTLTextureDescriptor *dbc1 = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBC3_RGBA width:1 height:1 mipmapped:NO];
    dbc1.storageMode = MTLStorageModeShared;
    id<MTLTexture> tbc1 = [g_dev newTextureWithDescriptor:dbc1];
    CHECK(tms != nil && tr != nil && tbc1 != nil, "create MSAA, resolve, and 1x1 BC3 textures for td_dump TEXRAW");
    if (tms && tr && tbc1) {
        uint8_t rpx[8 * 8 * 4];
        for (int i = 0; i < 64; i++) {
            rpx[i * 4 + 0] = (uint8_t)(0x20 + i);
            rpx[i * 4 + 1] = (uint8_t)(0x80 + i);
            rpx[i * 4 + 2] = 0x55;
            rpx[i * 4 + 3] = 0xFF;
        }
        [tr replaceRegion:MTLRegionMake2D(0, 0, 8, 8) mipmapLevel:0 withBytes:rpx bytesPerRow:32];
        const uint8_t bc1_blk[16] = {0x10,0x21,0x32,0x43,0x54,0x65,0x76,0x87,0x98,0xA9,0xBA,0xCB,0xDC,0xED,0xFE,0x0F};
        [tbc1 replaceRegion:MTLRegionMake2D(0, 0, 1, 1) mipmapLevel:0 withBytes:bc1_blk bytesPerRow:16];
        NvPkg *pk1 = [NvPkg new];
        pk1->tex = tbc1;
        serial_put(8205, tms);
        serial_put(8206, tr);
        serial_put(8207, pk1);

        int saved_ti_n = g_texinfo_n;
        uint64_t saved_ti_ser[TEXINFO_MAX];
        memcpy(saved_ti_ser, g_texinfo_ser, sizeof saved_ti_ser);
        const char *saved_td_path = g_td_path;
        NSMutableArray *saved_td_list = g_td_list;
        int saved_td_done = g_td_done;

        os_unfair_lock_lock(&g_texinfo_lk);
        g_texinfo_ser[0] = 8205; g_texinfo_ser[1] = 8206; g_texinfo_ser[2] = 8207;
        g_texinfo_n = 3;
        os_unfair_lock_unlock(&g_texinfo_lk);

        char pat[512];
        snprintf(pat, sizeof pat, "%s/td_%%d.png", dir);
        g_td_path = pat;
        g_td_list = [NSMutableArray array];
        g_td_done = 0;
        setenv("DM_NVN_TEXRAW", "info", 1);
        td_dump();
        unsetenv("DM_NVN_TEXRAW");

        os_unfair_lock_lock(&g_texinfo_lk);
        g_texinfo_n = saved_ti_n;
        memcpy(g_texinfo_ser, saved_ti_ser, sizeof saved_ti_ser);
        os_unfair_lock_unlock(&g_texinfo_lk);
        g_td_path = saved_td_path;
        g_td_list = saved_td_list;
        g_td_done = saved_td_done;

        char p_ms[512], p_res[512], p_bc1[512];
        snprintf(p_ms, sizeof p_ms, "%s/td_8205.png.raw", dir);
        snprintf(p_res, sizeof p_res, "%s/td_8206.png.raw", dir);
        snprintf(p_bc1, sizeof p_bc1, "%s/td_8207.png.raw", dir);
        CHECK(!file_exists(p_ms), "DM_NVN_TEXRAW=info skips 2x MSAA texture without writing output");

        FILE *fr = fopen(p_res, "rb");
        int res_ok = 0;
        if (fr) {
            char hdr[128], end = 0;
            unsigned long w = 0, h = 0, dz = 0, pf = 0; size_t row = 0;
            uint8_t got[8 * 8 * 4] = {0};
            res_ok = fgets(hdr, sizeof hdr, fr) &&
                     sscanf(hdr, "%lu %lu %lu %lu %zu%c", &w, &h, &dz, &pf, &row, &end) == 6 && end == '\n' &&
                     w == 8 && h == 8 && dz == 1 && pf == (unsigned long)MTLPixelFormatRGBA8Unorm && row == 32 &&
                     fread(got, 1, sizeof got, fr) == sizeof got && !memcmp(got, rpx, sizeof rpx);
            fclose(fr);
        }
        CHECK(res_ok, "DM_NVN_TEXRAW=info continues past MSAA and dumps single-sample resolve pixels");

        FILE *fb = fopen(p_bc1, "rb");
        int bc_ok = 0;
        if (fb) {
            char hdr[128], end = 0;
            unsigned long w = 0, h = 0, dz = 0, pf = 0; size_t row = 0;
            uint8_t got[16] = {0};
            bc_ok = fgets(hdr, sizeof hdr, fb) &&
                    sscanf(hdr, "%lu %lu %lu %lu %zu%c", &w, &h, &dz, &pf, &row, &end) == 6 && end == '\n' &&
                    w == 1 && h == 1 && dz == 1 && pf == (unsigned long)MTLPixelFormatBC3_RGBA && row == 16 &&
                    fread(got, 1, sizeof got, fb) == sizeof got && !memcmp(got, bc1_blk, sizeof bc1_blk);
            fclose(fb);
        }
        CHECK(bc_ok, "DM_NVN_TEXRAW=info rounds 1x1 BC3 row up to a 16-byte block and dumps exact bytes");

        serial_del(8205);
        serial_del(8206);
        serial_del(8207);
    }

    clean_dir(dir);
}

int main(int argc, char **argv) { @autoreleasepool {
    test_target_path_cpu();
    test_pass_color_serial_cpu();
    test_texdump_next_cpu();
    if (argc > 1 && !strcmp(argv[1], "--metal")) {
        test_metal_texdump();
        test_metal_texraw();
    }
    printf("t_texdump: %s (%d/%d checks)\n", failed ? "FAILED" : "ok", checks - failed, checks);
    return failed != 0;
} }
