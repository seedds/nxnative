// Reading the shader map is one thing and starting the prewarm another. The map is read once from any thread (shmap_read_once: the prefetch at nvnProgramSetShaders, the submit thread), inside a
// dispatch_once; the prewarm and its prepare step run on the submit path, at the first submission, and reach shmap_load again (pso_prebuild). With the prewarm inside the once, that second call on
// the same thread trapped in _dispatch_once_wait: every game with a window and a prebuild, at its first program.
static unsigned g_freeze_mask;
static int g_freeze_on[8], g_freeze_off[8];
static void test_clock_freeze(int reason, int on) {
    if (reason >= 0 && reason < 8) {
        if (on) { g_freeze_mask |= 1u << reason; g_freeze_on[reason]++; }
        else { g_freeze_mask &= ~(1u << reason); g_freeze_off[reason]++; }
    }
}
#include "../nvn/nvn_mtl.m"
#include <stdlib.h>
#include <unistd.h>

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int g_checks, g_failed;
#define EXPECT_EQ(name, want, got) do { \
    long long w_ = (long long)(want), g_ = (long long)(got); g_checks++; \
    printf("%s expected %lld -> got %lld %s\n", name, w_, g_, w_ == g_ ? "OK" : "FAIL"); \
    g_failed += w_ != g_; \
} while (0)

static uint64_t g_test_avail_bytes;
static uint64_t test_avail_bytes(void) { return g_test_avail_bytes; }

static void put(NSString *dir, NSString *name, NSString *text) {
    if (![text writeToFile:[dir stringByAppendingPathComponent:name] atomically:YES encoding:NSUTF8StringEncoding error:nil]) { printf("cannot write %s\n", name.UTF8String); exit(2); }
}

static NSData * _Nonnull gzip_utf8(NSString *text) {
    NSData *src = [text dataUsingEncoding:NSUTF8StringEncoding];
    if (!src) abort();
    z_stream zs = {0};
    if (deflateInit2(&zs, Z_DEFAULT_COMPRESSION, Z_DEFLATED, 15 + 16, 8, Z_DEFAULT_STRATEGY) != Z_OK) abort();
    zs.next_in = (Bytef *)src.bytes; zs.avail_in = (uInt)src.length;
    NSMutableData *out = [NSMutableData dataWithCapacity:src.length + 64];
    if (!out) abort();
    uint8_t chunk[4096];
    int rc;
    do {
        zs.next_out = chunk; zs.avail_out = sizeof chunk;
        rc = deflate(&zs, Z_FINISH);
        size_t have = sizeof chunk - zs.avail_out;
        if (have) [out appendBytes:chunk length:have];
    } while (rc == Z_OK);
    deflateEnd(&zs);
    if (rc != Z_STREAM_END) abort();
    return out;
}

int main(void) { @autoreleasepool {
    static const nvn_pso_sys_ops pso_sys = { .clock_freeze_fn = test_clock_freeze };
    nvn_pso_set_sys_ops(&pso_sys);
    char tmpl[] = "/tmp/t_shmap_warm.XXXXXX";
    if (!mkdtemp(tmpl)) { perror("mkdtemp"); return 2; }
    NSString *dir = @(tmpl);
    NSString *lib = [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"b-%s", DMSH_CHAIN]];
    [NSFileManager.defaultManager createDirectoryAtPath:lib withIntermediateDirectories:YES attributes:nil error:nil];
    put(lib, @"inputs.tsv", [NSString stringWithFormat:@"game\t%s\ninputs\taaaaaaaaaaaa\n", DM_GAME_ID]);
    NSString *head = [NSString stringWithFormat:@"# chain b-%s inputs aaaaaaaaaaaa", DMSH_CHAIN];
    put(dir, @"c1_full.tsv", [head stringByAppendingString:@"\n00112233aabbccdd\n"]);
    put(dir, @"cb_extent.tsv", [head stringByAppendingString:@"\n# comment\n00112233aabbccdd\t0:64\n"]);
    put(dir, @"shader_map.tsv", @"# no shaders\n");
    put(dir, @"pso_manifest.tsv", @"# an empty seed list: the prepare step goes on to the prebuild\n");
    setenv("DM_NVN_SHMAP", [dir stringByAppendingPathComponent:@"shader_map.tsv"].UTF8String, 1);
    setenv("DM_MSL_DIR", tmpl, 1);
    setenv("DM_PSO_PREPARE", "1", 1);   // as with a window (front_metal_layer here has none)
    unsetenv("DM_PSO_MANIFEST"); unsetenv("DM_SAVE"); unsetenv("DM_PSO_PREBUILD"); unsetenv("DM_PSO_HYBRID");
    mtl_init();

    EXPECT_EQ("table_head_ok accepts clean header", 1, table_head_ok(head, head));
    EXPECT_EQ("table_head_ok accepts CRLF header", 1, table_head_ok([head stringByAppendingString:@"\r"], head));
    EXPECT_EQ("table_head_ok accepts legacy timestamp header", 1, table_head_ok([head stringByAppendingString:@" 2026-11-01T21:36:26+00:00"], head));
    EXPECT_EQ("table_head_ok rejects extended inputs digest", 0, table_head_ok([head stringByAppendingString:@"0"], head));
    EXPECT_EQ("table_head_ok rejects nil header", 0, table_head_ok(nil, head));

    shmap_read_once();   // what the prefetch does at the game's first program
    EXPECT_EQ("the map is read without starting the prewarm", 0, g_warm_started);
    EXPECT_EQ("c1_full.tsv loaded with clean header", 1, g_c1_full_valid && [g_c1_full containsObject:@"00112233aabbccdd"]);
    EXPECT_EQ("cb_extent.tsv loaded with clean header", 1, [g_cb_ext[@"00112233aabbccdd"] isEqualToString:@"0:64"]);

    warm_enqueue([WarmItem new]);   // a library the prefetch finished before the first submission
    EXPECT_EQ("an item finished before the prewarm starts is kept", 1, g_warm_items.count);

    mtl_prepare();   // the first submission: the prewarm, then the prebuild, which calls shmap_load again on this thread
    EXPECT_EQ("the first submission starts the prewarm", 1, g_warm_started);
    EXPECT_EQ("the prepare step balanced its guest clock freeze (reason 3)", 1, g_freeze_on[3] == 1 && g_freeze_off[3] == 1);
    EXPECT_EQ("pso4_init balanced its guest clock freeze (reason 4)", 1, g_freeze_on[4] == 1 && g_freeze_off[4] == 1);
    EXPECT_EQ("no guest clock freeze left held after prepare", 0, g_freeze_mask);
    EXPECT_EQ("the prebuild path was reached: the compiler it needs exists", 1, hybrid_on());
    EXPECT_EQ("the item is still there", 1, g_warm_items.count);

    mtl_prepare(); shmap_load();   // later calls: nothing starts twice
    EXPECT_EQ("the prewarm starts once", 1, g_warm_started);
    EXPECT_EQ("later calls do not freeze again", 1, g_freeze_on[3] == 1 && g_freeze_on[4] == 1);

    // _bgv compute-path geometry reader parsing in warm_parse (no Metal toolchain needed)
    g_shmap[@"0123456789abcdef"] = @"geometry";
    g_shmap[@"1111111111111111"] = @"vertex";
    g_shmap[@"2222222222222222"] = @"pixel";
    pso_key pk = {0}; pk.cfmt[0] = MTLPixelFormatRGBA8Unorm; pk.samples = 1; pk.chmask = 15;
    NvShader *vs = [NvShader new], *fs = [NvShader new];
    strlcpy(vs->key, "0123456789abcdef_bgv", sizeof vs->key); vs->stage = 0;
    strlcpy(fs->key, "2222222222222222_b", sizeof fs->key); fs->stage = 1;
    pso_skey sk; char hex[sizeof sk * 2 + 1];
    pso_skey_from(&pk, vs, fs, 0, NULL, &sk); pso_skey_hex(&sk, hex);
    NSString *valid = [NSString stringWithFormat:@"R\t%s\n", hex];
    sk.vs_stage = 2; pso_skey_hex(&sk, hex);
    NSString *bad_stage = [NSString stringWithFormat:@"R\t%s\n", hex];
    sk.vs_stage = 0; strlcpy(sk.vs, "1111111111111111_bgv", sizeof sk.vs); pso_skey_hex(&sk, hex);
    NSString *wrong_stage = [NSString stringWithFormat:@"R\t%s\n", hex];
    strlcpy(sk.vs, "fedcba9876543210_bgv", sizeof sk.vs); pso_skey_hex(&sk, hex);
    NSString *missing = [NSString stringWithFormat:@"R\t%s\n", hex];
    strlcpy(sk.vs, "1111111111111111_b", sizeof sk.vs); strlcpy(sk.fs, "0123456789abcdef_bgv", sizeof sk.fs); pso_skey_hex(&sk, hex);
    NSString *bgv_fs = [NSString stringWithFormat:@"R\t%s\n", hex];
    put(dir, @"bgv.tsv", [NSString stringWithFormat:@"%@%@%@%@%@", bad_stage, wrong_stage, missing, bgv_fs, valid]);
    uint64_t stale0 = g_warm_skip_stale; long lines = 0;
    NSArray<WarmTask *> *tasks = warm_parse(@[[dir stringByAppendingPathComponent:@"bgv.tsv"]], &lines);
    EXPECT_EQ("warm_parse accepts only the valid _bgv R row", 1, lines == 1 && tasks.count == 1 && [tasks[0]->vkey isEqualToString:@"0123456789abcdef_bgv"]);
    EXPECT_EQ("warm_parse counts missing _bgv and fragment _bgv as stale", 2, g_warm_skip_stale - stale0);

    // gzipped manifest support: single-member, multi-member, empty, corrupt, seed preference, warm_parse, and pso_user_record dedup
    g_shmap[@"3333333333333333"] = @"compute";
    NSString *gz_path = [dir stringByAppendingPathComponent:@"pso_manifest.tsv.gz"];
    NSData *gz1 = gzip_utf8(valid);
    NSData *gz2 = gzip_utf8(@"C\t3333333333333333_b\n");
    NSMutableData *multi = [NSMutableData dataWithData:gz1]; [multi appendData:gz2];
    [multi writeToFile:gz_path atomically:YES];
    EXPECT_EQ("pso_manifest_read inflates multi-member gzip", 1, [[pso_manifest_read(gz_path) stringByTrimmingCharactersInSet:NSCharacterSet.newlineCharacterSet] isEqualToString:[[valid stringByAppendingString:@"C\t3333333333333333_b"] stringByTrimmingCharactersInSet:NSCharacterSet.newlineCharacterSet]]);
    NSString *empty_gz = [dir stringByAppendingPathComponent:@"empty.tsv.gz"];
    [gzip_utf8(@"") writeToFile:empty_gz atomically:YES];
    EXPECT_EQ("pso_manifest_read inflates empty gzip to empty string", 1, [pso_manifest_read(empty_gz) isEqualToString:@""]);
    NSString *trunc_gz = [dir stringByAppendingPathComponent:@"trunc.tsv.gz"];
    [[gz1 subdataWithRange:NSMakeRange(0, gz1.length - 4)] writeToFile:trunc_gz atomically:YES];
    EXPECT_EQ("pso_manifest_read rejects truncated gzip", 1, pso_manifest_read(trunc_gz) == nil);
    NSString *junk_gz = [dir stringByAppendingPathComponent:@"junk.tsv.gz"];
    NSMutableData *junk = [NSMutableData dataWithData:gz1]; [junk appendBytes:"junk" length:4];
    [junk writeToFile:junk_gz atomically:YES];
    EXPECT_EQ("pso_manifest_read rejects trailing non-gzip garbage", 1, pso_manifest_read(junk_gz) == nil);
    NSArray<NSString *> *wp = warm_paths(NULL);
    EXPECT_EQ("warm_paths prefers pso_manifest.tsv.gz over pso_manifest.tsv", 1, wp.count == 1 && [wp[0] isEqualToString:gz_path]);
    long gz_lines = 0;
    NSArray<WarmTask *> *gz_tasks = warm_parse(wp, &gz_lines);
    EXPECT_EQ("warm_parse reads gzipped manifest rows", 1, gz_lines == 2 && gz_tasks.count == 2);
    NSString *user_tsv = [dir stringByAppendingPathComponent:@"pso_user.tsv"];
    setenv("DM_PSO_USER", user_tsv.UTF8String, 1);
    g_pso_user_checked = 0; g_pso_user = NULL; pso_seen_reset();
    pso_user_record("C\t3333333333333333_b\n");   // already in pso_manifest.tsv.gz
    pso_user_record("C\t4444444444444444_b\n");   // new row
    if (g_pso_user) { fclose(g_pso_user); g_pso_user = NULL; }
    NSString *user_out = [NSString stringWithContentsOfFile:user_tsv encoding:NSUTF8StringEncoding error:nil];
    EXPECT_EQ("pso_user_record deduplicates against pso_manifest.tsv.gz", 1, [user_out isEqualToString:@"C\t4444444444444444_b\n"]);
    [NSFileManager.defaultManager removeItemAtPath:gz_path error:nil];
    wp = warm_paths(NULL);
    EXPECT_EQ("warm_paths falls back to pso_manifest.tsv when .gz is absent", 1, wp.count == 2 && [wp[0] isEqualToString:user_tsv] && [wp[1] isEqualToString:[dir stringByAppendingPathComponent:@"pso_manifest.tsv"]]);

    // Downloaded manifest beside DM_SAVE's parent: merged additively after bundled seed and deduplicated by pso_user_record
    NSString *dl_root = [dir stringByAppendingPathComponent:@"docs"];
    NSString *dl_save = [dl_root stringByAppendingPathComponent:@"save"];
    [NSFileManager.defaultManager createDirectoryAtPath:dl_save withIntermediateDirectories:YES attributes:nil error:nil];
    NSString *dl_gz = [dl_root stringByAppendingPathComponent:@"pso_manifest.tsv.gz"];
    g_shmap[@"5555555555555555"] = @"compute";
    [gzip_utf8(@"C\t5555555555555555_b\n") writeToFile:dl_gz atomically:YES];
    setenv("DM_SAVE", dl_save.UTF8String, 1);
    unsetenv("DM_PSO_USER");
    wp = warm_paths(NULL);
    EXPECT_EQ("warm_paths appends downloaded pso_manifest.tsv.gz after bundled seed", 1, wp.count == 2 && [wp[0] isEqualToString:[dir stringByAppendingPathComponent:@"pso_manifest.tsv"]] && [wp[1] isEqualToString:dl_gz]);
    long dl_lines = 0;
    NSArray<WarmTask *> *dl_tasks = warm_parse(wp, &dl_lines);
    EXPECT_EQ("warm_parse merges downloaded manifest rows", 1, dl_lines == 1 && dl_tasks.count == 1 && [dl_tasks[0]->key isEqualToString:@"5555555555555555_b"]);
    g_shmap_path = nil;
    wp = warm_paths(NULL);
    EXPECT_EQ("warm_paths uses the downloaded manifest without a shader map path", 1, wp.count == 1 && [wp[0] isEqualToString:dl_gz]);
    NSString *dl_user = [dl_root stringByAppendingPathComponent:@"pso_user.tsv"];
    g_pso_user_checked = 0; g_pso_user = NULL; pso_seen_reset();
    pso_user_record("C\t5555555555555555_b\n");   // already in downloaded manifest
    pso_user_record("C\t6666666666666666_b\n");   // new row
    if (g_pso_user) { fclose(g_pso_user); g_pso_user = NULL; }
    NSString *dl_user_out = [NSString stringWithContentsOfFile:dl_user encoding:NSUTF8StringEncoding error:nil];
    EXPECT_EQ("pso_user_record deduplicates against the downloaded manifest without a shader map path", 1, [dl_user_out isEqualToString:@"C\t6666666666666666_b\n"]);
    unsetenv("DM_SAVE");

    // Bounded prewarm (DM_PSO_WARM_MAX): user-first ordering, row capping, pso_user_record promotion of skipped seed rows, headroom/pressure budget, and prefetch default
    g_shmap_path = [dir stringByAppendingPathComponent:@"shader_map.tsv"];
    g_shmap[@"4444444444444444"] = @"compute";
    g_shmap[@"6666666666666666"] = @"compute";
    g_shmap[@"7777777777777777"] = @"compute";
    g_shmap[@"8888888888888888"] = @"compute";
    unsetenv("DM_PSO_WARM_MAX");
    EXPECT_EQ("warm_max_lines defaults to no limit", 0, warm_max_lines());
    setenv("DM_PSO_WARM_MAX", "3", 1);
    EXPECT_EQ("warm_max_lines reads DM_PSO_WARM_MAX", 3, warm_max_lines());
    g_pre_tool = 1;
    EXPECT_EQ("warm_max_lines stays unbounded for offline prebuild tool", 0, warm_max_lines());
    g_pre_tool = 0;
    setenv("DM_PSO_WARM_MAX", "0", 1);
    EXPECT_EQ("warm_max_lines=0 disables cap", 0, warm_max_lines());
    setenv("DM_PSO_WARM_MAX", "-10", 1);
    EXPECT_EQ("warm_max_lines ignores negative values", 0, warm_max_lines());
    setenv("DM_PSO_WARM_MAX", "bogus", 1);
    EXPECT_EQ("warm_max_lines ignores non-numeric values", 0, warm_max_lines());

    put(dir, @"pso_manifest.tsv", @"# seed\nC\t3333333333333333_b\nC\t5555555555555555_b\nC\t7777777777777777_b\nC\t8888888888888888_b\n");
    put(dir, @"pso_user.tsv", @"C\t4444444444444444_b\nC\t6666666666666666_b\n");
    setenv("DM_PSO_USER", user_tsv.UTF8String, 1);
    unsetenv("DM_PSO_WARM_MAX");
    wp = warm_paths(NULL);
    EXPECT_EQ("warm_paths puts pso_user.tsv first on live launch even when unbounded", 1, wp.count == 2 && [wp[0] isEqualToString:user_tsv] && [wp[1] isEqualToString:[dir stringByAppendingPathComponent:@"pso_manifest.tsv"]]);
    g_pre_tool = 1;
    wp = warm_paths(NULL);
    EXPECT_EQ("warm_paths keeps seed first for offline prebuild tool", 1, wp.count == 2 && [wp[0] isEqualToString:[dir stringByAppendingPathComponent:@"pso_manifest.tsv"]] && [wp[1] isEqualToString:user_tsv]);
    g_pre_tool = 0;
    setenv("DM_PSO_WARM_MAX", "3", 1);
    wp = warm_paths(NULL);
    EXPECT_EQ("warm_paths puts pso_user.tsv first when bounded", 1, wp.count == 2 && [wp[0] isEqualToString:user_tsv] && [wp[1] isEqualToString:[dir stringByAppendingPathComponent:@"pso_manifest.tsv"]]);

    long cap_lines = 0, cap_skipped = 0;
    NSArray<WarmTask *> *cap_tasks = warm_parse_cap(wp, 3, &cap_lines, &cap_skipped);
    EXPECT_EQ("warm_parse_cap keeps 3 rows across user then seed", 3, cap_lines);
    EXPECT_EQ("warm_parse_cap reports 3 skipped rows", 3, cap_skipped);
    EXPECT_EQ("warm_parse_cap sets g_warm_capped", 1, atomic_load(&g_warm_capped));
    EXPECT_EQ("warm_parse_cap prioritizes both user rows before first seed row", 1,
              cap_tasks.count == 3 &&
              [cap_tasks[0]->key isEqualToString:@"4444444444444444_b"] &&
              [cap_tasks[1]->key isEqualToString:@"6666666666666666_b"] &&
              [cap_tasks[2]->key isEqualToString:@"3333333333333333_b"]);

    // When capped, a skipped seed row built on demand is recorded into pso_user.tsv so the next launch warms it first, while existing user rows stay deduplicated.
    g_pso_user_checked = 0; g_pso_user = NULL; pso_seen_reset();
    pso_user_record("C\t4444444444444444_b\n");   // already in pso_user.tsv
    pso_user_record("C\t8888888888888888_b\n");   // in seed past cap -> must be promoted into pso_user.tsv
    if (g_pso_user) { fclose(g_pso_user); g_pso_user = NULL; }
    user_out = [NSString stringWithContentsOfFile:user_tsv encoding:NSUTF8StringEncoding error:nil];
    EXPECT_EQ("pso_user_record promotes skipped seed row when capped", 1,
              [user_out isEqualToString:@"C\t4444444444444444_b\nC\t6666666666666666_b\nC\t8888888888888888_b\n"]);

    // Exact fit does not mark g_warm_capped.
    cap_lines = cap_skipped = 0;
    cap_tasks = warm_parse_cap(@[user_tsv], 3, &cap_lines, &cap_skipped);
    EXPECT_EQ("warm_parse_cap exact fit keeps all 3 rows", 3, cap_lines);
    EXPECT_EQ("warm_parse_cap exact fit skips 0 rows", 0, cap_skipped);
    EXPECT_EQ("warm_parse_cap exact fit clears g_warm_capped", 0, atomic_load(&g_warm_capped));

    // Diagnostic line count excludes blanks and comments, and counts duplicates, stale rows, and capped rows in one pass.
    NSString *diag_tsv = [dir stringByAppendingPathComponent:@"pso_diag.tsv"];
    put(dir, @"pso_diag.tsv",
        @"# comment\n\n"
         "C\t4444444444444444_b\n"
         "C\t4444444444444444_b\n"
         "C\tdeadbeefdeadbeef_b\n"
         "C\t6666666666666666_b\n"
         "C\t7777777777777777_b");
    NSString *diag_log = [dir stringByAppendingPathComponent:@"diag_stderr.txt"];
    int saved_err = dup(STDERR_FILENO);
    int log_fd = open(diag_log.UTF8String, O_CREAT | O_TRUNC | O_WRONLY, 0644);
    fflush(stderr); dup2(log_fd, STDERR_FILENO); close(log_fd);
    cap_lines = cap_skipped = 0;
    cap_tasks = warm_parse_cap(@[diag_tsv], 2, &cap_lines, &cap_skipped);
    fflush(stderr); dup2(saved_err, STDERR_FILENO); close(saved_err);
    NSString *diag_out = [NSString stringWithContentsOfFile:diag_log encoding:NSUTF8StringEncoding error:nil] ?: @"";
    NSString *want_diag = [NSString stringWithFormat:@"pipeline prewarm list %@: 5 lines", diag_tsv];
    EXPECT_EQ("warm_parse_cap keeps 2 rows before cap with duplicates and stale entries", 2, cap_lines);
    EXPECT_EQ("warm_parse_cap skips 1 row past cap", 1, cap_skipped);
    EXPECT_EQ("warm_parse_cap logs exact per-file non-blank non-comment count", 1, [diag_out containsString:want_diag]);

    // M rows: exact 3-column check, task shader deduplication, and exact fit followed by a duplicate row does not trip cap.
    g_shmap[@"aaaaaaaaaaaaaaaa"] = @"task";
    g_shmap[@"bbbbbbbbbbbbbbbb"] = @"mesh";
    g_shmap[@"cccccccccccccccc"] = @"pixel";
    pso_skey msk = {0};
    strcpy(msk.vs, "bbbbbbbbbbbbbbbb_b"); msk.vs_stage = 4;
    strcpy(msk.fs, "cccccccccccccccc_b"); msk.fs_stage = 1;
    msk.k.cfmt[0] = MTLPixelFormatBGRA8Unorm; msk.k.samples = 1;
    char mhex[sizeof(pso_skey) * 2 + 1]; pso_skey_hex(&msk, mhex);
    NSString *mesh_tsv = [dir stringByAppendingPathComponent:@"pso_mesh.tsv"];
    put(dir, @"pso_mesh.tsv",
        [NSString stringWithFormat:
            @"M\t-\t%s\n"
             "M\taaaaaaaaaaaaaaaa_b\t%s\n"
             "M\taaaaaaaaaaaaaaaa_b\t%s\textra\n"
             "M\t-\t%s", mhex, mhex, mhex, mhex]);
    cap_lines = cap_skipped = 0;
    cap_tasks = warm_parse_cap(@[mesh_tsv], 2, &cap_lines, &cap_skipped);
    EXPECT_EQ("warm_parse_cap accepts both distinct M rows and rejects 4-col M row", 2, cap_lines);
    EXPECT_EQ("warm_parse_cap trailing duplicate M row at exact fit skips 0 and stays uncapped", 1, cap_skipped == 0 && !atomic_load(&g_warm_capped));
    EXPECT_EQ("warm_parse_cap preserves M task keys", 1,
              cap_tasks.count == 2 && cap_tasks[0]->kind == 3 && cap_tasks[0]->tkey == nil &&
              cap_tasks[1]->kind == 3 && [cap_tasks[1]->tkey isEqualToString:@"aaaaaaaaaaaaaaaa_b"]);

    // Padding validation: state_bind_state clears blend_st.pad, warm_parse rejects non-zero pso_pad, and dirty blend_st.pad deduplicates.
    state_reset();
    p_bind_state brec = {.kind = 0};
    blend_st bs = {.target = 0, .src_rgb = NVN_BLEND_FUNC_SRC_ALPHA, .dst_rgb = NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA,
                   .src_a = NVN_BLEND_FUNC_ONE, .dst_a = NVN_BLEND_FUNC_ZERO, .eq_rgb = NVN_BLEND_EQUATION_ADD, .eq_a = NVN_BLEND_EQUATION_ADD, .pad = 0x91a5};
    memcpy(brec.bytes, &bs, sizeof bs);
    state_bind_state(&brec);
    EXPECT_EQ("state_bind_state zeroes blend_st upper padding bits", 0, (long long)S.blend[0].pad);
    g_pso_dirty = 0;
    bs.pad = 0x7f00; memcpy(brec.bytes, &bs, sizeof bs);
    state_bind_state(&brec);
    EXPECT_EQ("rebinding identical blend state with different upper padding bits stays clean", 0, g_pso_dirty);

    pso_skey pad_ok = {0}, pad_dirty = {0}, pad_bad = {0};
    strcpy(pad_ok.vs, "1111111111111111_b"); pad_ok.vs_stage = 0;
    strcpy(pad_ok.fs, "cccccccccccccccc_b"); pad_ok.fs_stage = 1;
    pad_ok.k.cfmt[0] = MTLPixelFormatBGRA8Unorm; pad_ok.k.samples = 1; pad_ok.k.blend_en = 1; pad_ok.k.chmask = 0xf;
    pad_ok.k.blend[0] = bs; pad_ok.k.blend[0].pad = 0;
    pad_dirty = pad_ok; pad_dirty.k.blend[0].pad = 0x91a5;
    pad_bad = pad_ok; pad_bad.k.bias_clamp = 4;
    pso_skey pad_bad_sb = pad_ok; pad_bad_sb.k.sb_checked = 2;
    char h_ok[sizeof(pso_skey) * 2 + 1], h_dirty[sizeof(pso_skey) * 2 + 1], h_bad[sizeof(pso_skey) * 2 + 1], h_bad_sb[sizeof(pso_skey) * 2 + 1], h_mbad[sizeof(pso_skey) * 2 + 1];
    pso_skey_hex(&pad_ok, h_ok); pso_skey_hex(&pad_dirty, h_dirty); pso_skey_hex(&pad_bad, h_bad); pso_skey_hex(&pad_bad_sb, h_bad_sb);
    pso_skey msk_bad = msk; msk_bad.k.bias_clamp = 1; pso_skey_hex(&msk_bad, h_mbad);
    NSString *pad_tsv = [dir stringByAppendingPathComponent:@"pso_pad.tsv"];
    put(dir, @"pso_pad.tsv",
        [NSString stringWithFormat:@"R\t%s\nR\t%s\nR\t%s\nR\t%s\nM\t-\t%s\n", h_ok, h_dirty, h_bad, h_bad_sb, h_mbad]);
    cap_lines = cap_skipped = 0;
    cap_tasks = warm_parse_cap(@[pad_tsv], 0, &cap_lines, &cap_skipped);
    EXPECT_EQ("warm_parse accepts clean row, deduplicates dirty blend_st.pad, and rejects invalid bias_clamp/sb_checked R and M rows", 1, cap_lines);

    // Pair-grouping boundaries (#3561): live launches reset same-pair R bucketing at file boundaries and every WARM_PAIR_WINDOW
    // accepted rows so late community-manifest state variants cannot hoist ahead of pso_user.tsv or early-game shaders.
    {
        g_shmap[@"2222222222222222"] = @"vertex";
        pso_skey ra1 = {0}, ra2 = {0}, ra3 = {0};
        strcpy(ra1.vs, "1111111111111111_b"); ra1.vs_stage = 0;
        strcpy(ra1.fs, "cccccccccccccccc_b"); ra1.fs_stage = 1;
        ra1.k.cfmt[0] = MTLPixelFormatBGRA8Unorm; ra1.k.samples = 1; ra1.k.chmask = 0xf;
        ra2 = ra1; ra2.k.chmask = 0x7;
        ra3 = ra1; ra3.k.chmask = 0x3;
        char ha1[sizeof(pso_skey) * 2 + 1], ha2[sizeof(pso_skey) * 2 + 1], ha3[sizeof(pso_skey) * 2 + 1];
        pso_skey_hex(&ra1, ha1); pso_skey_hex(&ra2, ha2); pso_skey_hex(&ra3, ha3);

        NSString *u_pair = [dir stringByAppendingPathComponent:@"pair_user.tsv"];
        NSString *s_pair = [dir stringByAppendingPathComponent:@"pair_seed.tsv"];
        put(dir, @"pair_user.tsv", [NSString stringWithFormat:@"R\t%s\nC\t4444444444444444_b\n", ha1]);
        put(dir, @"pair_seed.tsv", [NSString stringWithFormat:@"R\t%s\nR\t%s\n", ha1, ha2]);   // ha1 duplicate + ha2 new variant

        g_pre_tool = 0;
        cap_lines = cap_skipped = 0;
        cap_tasks = warm_parse_cap(@[u_pair, s_pair], 0, &cap_lines, &cap_skipped);
        EXPECT_EQ("live warm_parse_cap keeps exact-row dedup across files", 3, cap_lines);
        EXPECT_EQ("live warm_parse_cap does not hoist seed R variants into pso_user.tsv tasks", 1,
                  cap_tasks.count == 3 &&
                  cap_tasks[0]->kind == 1 && cap_tasks[0]->rs.count == 1 &&
                  cap_tasks[1]->kind == 2 && [cap_tasks[1]->key isEqualToString:@"4444444444444444_b"] &&
                  cap_tasks[2]->kind == 1 && cap_tasks[2]->rs.count == 1);

        g_pre_tool = 1;
        cap_lines = cap_skipped = 0;
        cap_tasks = warm_parse_cap(@[u_pair, s_pair], 0, &cap_lines, &cap_skipped);
        EXPECT_EQ("offline prebuild tool keeps cross-file pair grouping", 1,
                  cap_lines == 3 && cap_tasks.count == 2 &&
                  cap_tasks[0]->kind == 1 && cap_tasks[0]->rs.count == 2 &&
                  cap_tasks[1]->kind == 2);
        g_pre_tool = 0;

        // Within one file: rows within WARM_PAIR_WINDOW coalesce, while a row past the window starts a new task.
        NSMutableString *win_txt = [NSMutableString stringWithFormat:@"R\t%s\nR\t%s\n", ha1, ha2];
        pso_skey rb = {0};
        strcpy(rb.vs, "2222222222222222_b"); rb.vs_stage = 0;
        strcpy(rb.fs, "cccccccccccccccc_b"); rb.fs_stage = 1;
        rb.k.cfmt[0] = MTLPixelFormatBGRA8Unorm; rb.k.samples = 1; rb.k.chmask = 0xf;
        char hb[sizeof(pso_skey) * 2 + 1];
        for (int i = 0; i < WARM_PAIR_WINDOW - 2; i++) {
            rb.k.stream[0].stride = (uint32_t)(i + 1) * 4;
            pso_skey_hex(&rb, hb);
            [win_txt appendFormat:@"R\t%s\n", hb];
        }
        [win_txt appendFormat:@"R\t%s\n", ha3];
        NSString *win_tsv = [dir stringByAppendingPathComponent:@"pair_win.tsv"];
        put(dir, @"pair_win.tsv", win_txt);

        cap_lines = cap_skipped = 0;
        cap_tasks = warm_parse_cap(@[win_tsv], 0, &cap_lines, &cap_skipped);
        EXPECT_EQ("live warm_parse_cap accepts all rows across pair window", WARM_PAIR_WINDOW + 1, cap_lines);
        EXPECT_EQ("live warm_parse_cap groups same-window R rows and splits past WARM_PAIR_WINDOW", 1,
                  cap_tasks.count == 3 &&
                  cap_tasks[0]->kind == 1 && [cap_tasks[0]->vkey isEqualToString:@"1111111111111111_b"] && cap_tasks[0]->rs.count == 2 &&
                  cap_tasks[1]->kind == 1 && [cap_tasks[1]->vkey isEqualToString:@"2222222222222222_b"] && (long)cap_tasks[1]->rs.count == WARM_PAIR_WINDOW - 2 &&
                  cap_tasks[2]->kind == 1 && [cap_tasks[2]->vkey isEqualToString:@"1111111111111111_b"] && cap_tasks[2]->rs.count == 1);

        g_pre_tool = 1;
        cap_lines = cap_skipped = 0;
        cap_tasks = warm_parse_cap(@[win_tsv], 0, &cap_lines, &cap_skipped);
        EXPECT_EQ("offline prebuild tool keeps whole-manifest pair grouping past WARM_PAIR_WINDOW", 1,
                  cap_lines == WARM_PAIR_WINDOW + 1 && cap_tasks.count == 2 &&
                  cap_tasks[0]->kind == 1 && cap_tasks[0]->rs.count == 3);
        g_pre_tool = 0;
    }
    unsetenv("DM_PSO_WARM_MAX");

    // Memory headroom and OS pressure budget checks (independent of DM_PSO_WARM_MAX)
    unsetenv("DM_PSO_WARM_MAX");
    unsetenv("DM_NVN_MEM_PRESSURE");
    g_warm_avail_fn = test_avail_bytes;
    g_test_avail_bytes = 4ull << 30;
    warm_budget_begin(!g_pre_tool);
    EXPECT_EQ("warm_budget_begin active even with DM_PSO_WARM_MAX=0", 1, atomic_load(&g_warm_budget_active));
    EXPECT_EQ("warm_budget_begin reserves 75% headroom floor for 4 GiB", (long long)(3ull << 30), (long long)atomic_load(&g_warm_avail_floor));
    g_test_avail_bytes = (3ull << 30) + (64ull << 20);
    EXPECT_EQ("warm_budget_exceeded allows above floor", 0, warm_budget_exceeded());
    g_test_avail_bytes = (3ull << 30) - (1ull << 20);
    EXPECT_EQ("warm_budget_exceeded trips below floor", 1, warm_budget_exceeded());
    EXPECT_EQ("low headroom records stop reason 2", 2, atomic_load(&g_warm_budget_stop));

    g_test_avail_bytes = 1200ull << 20;
    warm_budget_begin(1);
    EXPECT_EQ("warm_budget_begin clamps floor to 1 GiB when avail0 > 1 GiB", (long long)(1ull << 30), (long long)atomic_load(&g_warm_avail_floor));
    g_test_avail_bytes = 800ull << 20;
    warm_budget_begin(1);
    EXPECT_EQ("warm_budget_begin keeps 75% floor when avail0 <= 1 GiB", (long long)(600ull << 20), (long long)atomic_load(&g_warm_avail_floor));

    // Pure warm_budget_floor() contract across macOS (25% spend) and iOS (12.5% spend up to a 7 GiB reserve, 25% above 9.33 GiB).
    EXPECT_EQ("warm_budget_floor returns 0 for 0 headroom", 0, (long long)warm_budget_floor(0, 1));
    EXPECT_EQ("macOS warm_budget_floor uses 75% at 8 GiB", (long long)(6ull << 30), (long long)warm_budget_floor(8ull << 30, 0));
    EXPECT_EQ("iOS warm_budget_floor uses 87.5% at 800 MiB", (long long)(700ull << 20), (long long)warm_budget_floor(800ull << 20, 1));
    EXPECT_EQ("iOS warm_budget_floor uses 87.5% at 1.2 GiB (1050 MiB > 1 GiB)", (long long)(1050ull << 20), (long long)warm_budget_floor(1200ull << 20, 1));
    EXPECT_EQ("iOS warm_budget_floor clamps 1.05 GiB to 1 GiB floor", (long long)(1ull << 30), (long long)warm_budget_floor(1075ull << 20, 1));
    EXPECT_EQ("iOS warm_budget_floor keeps 87.5% at 6 GiB (768 MiB spend)", (long long)((6ull << 30) - (768ull << 20)), (long long)warm_budget_floor(6ull << 30, 1));
    EXPECT_EQ("iOS warm_budget_floor keeps 7 GiB at 8 GiB (1 GiB spend)", (long long)(7ull << 30), (long long)warm_budget_floor(8ull << 30, 1));
    EXPECT_EQ("iOS warm_budget_floor holds 7 GiB reserve at 9 GiB", (long long)(7ull << 30), (long long)warm_budget_floor(9ull << 30, 1));
    EXPECT_EQ("iOS warm_budget_floor restores 75% (3 GiB spend) at 12 GiB", (long long)(9ull << 30), (long long)warm_budget_floor(12ull << 30, 1));

    // macOS default pressure level (2 = critical only) ignores warn and trips on critical.
    g_test_avail_bytes = 4ull << 30;
    warm_budget_begin(1);
    EXPECT_EQ("macOS default pressure level is critical-only", 2, atomic_load(&g_warm_mp_level));
    atomic_fetch_add(&g_mp_n[1], 1);
    EXPECT_EQ("macOS default ignores OS memory pressure warn", 0, warm_budget_exceeded());
    atomic_fetch_add(&g_mp_n[2], 1);
    EXPECT_EQ("macOS default trips on OS memory pressure critical", 1, warm_budget_exceeded());
    EXPECT_EQ("OS memory pressure critical records stop reason 1", 1, atomic_load(&g_warm_budget_stop));

    // iOS pressure level (DM_NVN_MEM_PRESSURE=1) trips on warn too.
    setenv("DM_NVN_MEM_PRESSURE", "1", 1);
    warm_budget_begin(1);
    EXPECT_EQ("warm_budget_exceeded clear before pressure event", 0, warm_budget_exceeded());
    atomic_fetch_add(&g_mp_n[1], 1);
    EXPECT_EQ("warm_budget_exceeded trips on OS memory pressure warn at level 1", 1, warm_budget_exceeded());
    EXPECT_EQ("OS memory pressure warn records stop reason 1", 1, atomic_load(&g_warm_budget_stop));

    // DM_NVN_MEM_PRESSURE=0 disables pressure stop while keeping headroom floor active.
    setenv("DM_NVN_MEM_PRESSURE", "0", 1);
    g_test_avail_bytes = 4ull << 30;
    warm_budget_begin(1);
    atomic_fetch_add(&g_mp_n[2], 1);
    EXPECT_EQ("DM_NVN_MEM_PRESSURE=0 ignores pressure event while above floor", 0, warm_budget_exceeded());
    g_test_avail_bytes = (3ull << 30) - (1ull << 20);
    EXPECT_EQ("DM_NVN_MEM_PRESSURE=0 still trips on headroom floor", 1, warm_budget_exceeded());
    EXPECT_EQ("headroom stop reason remains 2 with DM_NVN_MEM_PRESSURE=0", 2, atomic_load(&g_warm_budget_stop));

    // Real warm_prepare + warm_finish with memory pressure active: stops before building and skips arch_sweep.
    setenv("DM_NVN_MEM_PRESSURE", "1", 1);
    warm_load_begin();
    g_warm_rps = g_warm_cps = g_warm_mps = 0; atomic_store(&g_sweep_warm, 0);
    cap_lines = cap_skipped = 0;
    cap_tasks = warm_parse_cap(@[user_tsv], 0, &cap_lines, &cap_skipped);
    warm_budget_begin(1);
    atomic_fetch_add(&g_mp_n[1], 1);
    g_warm_t0 = bp_now(); atomic_store(&g_warm_running, 1);
    warm_prepare(cap_tasks, cap_lines);
    warm_finish();
    EXPECT_EQ("warm_prepare stops before running tasks under OS memory pressure", 0, atomic_load(&g_warm_done));
    EXPECT_EQ("warm_finish clears g_warm_running after budget stop", 0, atomic_load(&g_warm_running));
    EXPECT_EQ("warm_finish does not trigger arch_sweep after budget stop", 0, atomic_load(&g_sweep_warm));

    // Offline prebuild tool disables the memory guard completely.
    unsetenv("DM_NVN_MEM_PRESSURE");
    g_pre_tool = 1;
    warm_budget_begin(1);
    g_test_avail_bytes = 16ull << 20;
    atomic_fetch_add(&g_mp_n[2], 1);
    EXPECT_EQ("offline prebuild tool disables memory guard", 0, warm_budget_exceeded());
    g_pre_tool = 0;
    g_warm_avail_fn = NULL;

    // macOS working-set headroom helper, live macOS prewarm budget floor, small-working-set archived community skip, and archived g_pbase trim.
    EXPECT_EQ("warm_mac_avail_bytes returns 0 when limit is 0", 0, (long long)warm_mac_avail_bytes(0, 100 << 20, 200 << 20));
    EXPECT_EQ("warm_mac_avail_bytes uses max(footprint, gpu_alloc)", (long long)(3ull << 30), (long long)warm_mac_avail_bytes(5ull << 30, 1ull << 30, 2ull << 30));
    EXPECT_EQ("warm_mac_avail_bytes uses footprint when larger than gpu_alloc", (long long)(2ull << 30), (long long)warm_mac_avail_bytes(5ull << 30, 3ull << 30, 1ull << 30));
    EXPECT_EQ("warm_mac_avail_bytes clamps to 1 when over limit so budget trips", 1, (long long)warm_mac_avail_bytes(5ull << 30, 6ull << 30, 1ull << 30));
    EXPECT_EQ("live macOS warm_avail_bytes reports non-zero headroom", 1, warm_avail_bytes() > 0);
    warm_budget_begin(1);
    EXPECT_EQ("live macOS warm_budget_begin sets non-zero headroom floor", 1, atomic_load(&g_warm_avail_floor) > 0);
    warm_load_begin();

    EXPECT_EQ("warm_skip_community triggers on <6 GiB with user list and indexed archive", 1,
              warm_skip_community(5ull << 30, 1, 100, 1, 0, 0, 0, 0, 0));
    EXPECT_EQ("warm_skip_community triggers on <6 GiB with bundled prewarm archive and no user list", 1,
              warm_skip_community(5ull << 30, 1, 100, 0, 2, 0, 0, 0, 0));
    EXPECT_EQ("warm_skip_community stays off on >=6 GiB working set", 0,
              warm_skip_community(6ull << 30, 1, 100, 1, 2, 0, 0, 0, 0));
    EXPECT_EQ("warm_skip_community stays off without Metal 4 or indexed archive", 0,
              warm_skip_community(5ull << 30, 0, 100, 1, 2, 0, 0, 0, 0) || warm_skip_community(5ull << 30, 1, 0, 1, 2, 0, 0, 0, 0));
    EXPECT_EQ("warm_skip_community stays off on cold device without user list or bundled prewarm", 0,
              warm_skip_community(5ull << 30, 1, 100, 0, 0, 0, 0, 0, 0));
    EXPECT_EQ("warm_skip_community respects pre_tool, compacting, explicit DM_PSO_WARM_MAX, and explicit DM_PSO_MANIFEST", 0,
              warm_skip_community(5ull << 30, 1, 100, 1, 2, 1, 0, 0, 0) ||
              warm_skip_community(5ull << 30, 1, 100, 1, 2, 0, 1, 0, 0) ||
              warm_skip_community(5ull << 30, 1, 100, 1, 2, 0, 0, 1, 0) ||
              warm_skip_community(5ull << 30, 1, 100, 1, 2, 0, 0, 0, 1));
    {
        int skipped_comm = 0;
        NSArray<NSString *> *both = @[user_tsv, [dir stringByAppendingPathComponent:@"pso_manifest.tsv"]];
        NSArray<NSString *> *f1 = warm_filter_paths(both, user_tsv, 1, &skipped_comm);
        EXPECT_EQ("warm_filter_paths keeps only pso_user.tsv when skipping community manifests", 1,
                  skipped_comm == 1 && f1.count == 1 && [f1[0] isEqualToString:user_tsv]);
        NSArray<NSString *> *seed_only = @[[dir stringByAppendingPathComponent:@"pso_manifest.tsv"]];
        NSArray<NSString *> *f2 = warm_filter_paths(seed_only, user_tsv, 1, &skipped_comm);
        EXPECT_EQ("warm_filter_paths drops community manifest when no pso_user.tsv exists yet", 1,
                  skipped_comm == 1 && f2.count == 0);
        NSArray<NSString *> *f3 = warm_filter_paths(both, user_tsv, 0, &skipped_comm);
        EXPECT_EQ("warm_filter_paths leaves paths untouched when skip_community is 0", 1,
                  skipped_comm == 0 && f3.count == 2);
    }
    {
        pbase_key bk_arch = {0}, bk_comp = {0};
        bk_arch.samples = 1; bk_comp.samples = 2;
        NSObject *o_arch = [NSObject new], *o_comp = [NSObject new];
        os_unfair_lock_lock(&g_pbase_lock);
        hm_put_id(&g_pbase, &bk_arch, o_arch);
        hm_put_id(&g_pbase, &bk_comp, o_comp);
        nvn_hm_put(&g_pbase_arch, &bk_arch, (void *)1);
        os_unfair_lock_unlock(&g_pbase_lock);
        uint64_t trimmed = pbase_trim_archived();
        os_unfair_lock_lock(&g_pbase_lock);
        int arch_gone = hm_get_id(&g_pbase, &bk_arch) == nil;
        int arch_trimmed = nvn_hm_get(&g_pbase_trimmed, &bk_arch) != NULL;
        int comp_kept = hm_get_id(&g_pbase, &bk_comp) == o_comp;
        uint32_t arch_left = g_pbase_arch.n;
        hm_rel(nvn_hm_del(&g_pbase, &bk_comp));
        nvn_hm_del(&g_pbase_trimmed, &bk_arch);
        os_unfair_lock_unlock(&g_pbase_lock);
        EXPECT_EQ("pbase_trim_archived drops archived base, records it as trimmed, and keeps freshly compiled base", 1,
                  trimmed == 1 && arch_gone && arch_trimmed && comp_kept && arch_left == 0);
    }

    // Prefetch defaults to off when shader libraries are copied into malloc (!lib_borrow()), overridable by DM_NVN_PREFETCH.
    unsetenv("DM_NVN_PREFETCH");
    setenv("DM_MSL_LIB_COPY", "0", 1); atomic_store(&g_lib_copy_mode, -1); atomic_store(&g_progpf_on, -1);
    EXPECT_EQ("prefetch_on defaults on when borrowing file mappings", 1, prefetch_on());
    setenv("DM_MSL_LIB_COPY", "1", 1); atomic_store(&g_lib_copy_mode, -1); atomic_store(&g_progpf_on, -1);
    EXPECT_EQ("prefetch_on defaults off when copying libraries into malloc", 0, prefetch_on());
    setenv("DM_NVN_PREFETCH", "1", 1); atomic_store(&g_progpf_on, -1);
    EXPECT_EQ("DM_NVN_PREFETCH=1 overrides copy-mode default", 1, prefetch_on());
    setenv("DM_MSL_LIB_COPY", "0", 1); setenv("DM_NVN_PREFETCH", "0", 1); atomic_store(&g_lib_copy_mode, -1); atomic_store(&g_progpf_on, -1);
    EXPECT_EQ("DM_NVN_PREFETCH=0 overrides borrow-mode default", 0, prefetch_on());
    unsetenv("DM_MSL_LIB_COPY"); unsetenv("DM_NVN_PREFETCH"); atomic_store(&g_lib_copy_mode, -1); atomic_store(&g_progpf_on, -1);

    // Multi-program sibling NVN shader libraries (DM_PROGRAMS): primary keeps its own keys; sibling-only keys resolve from the sibling's
    // folder or packed .img library, and sibling inputs.tsv / c1_full.tsv / cb_extent.tsv load lazily on first shader load without st_game false reds.
    {
        int own_idx = (int)(DM_GAME_PROGRAM_ID & 0xfff);
        int sib1_idx = own_idx == 0 ? 1 : 0;
        int sib2_idx = (own_idx == 2 || sib1_idx == 2) ? 3 : 2;
        int vk_idx = sib2_idx + 1, dup_idx = sib2_idx + 2;
        NSString *sib1 = [dir stringByAppendingPathComponent:@"sib1"];
        NSString *sib1_lib = [sib1 stringByAppendingPathComponent:[NSString stringWithFormat:@"b-%s", DMSH_CHAIN]];
        [NSFileManager.defaultManager createDirectoryAtPath:sib1_lib withIntermediateDirectories:YES attributes:nil error:nil];
        put(sib1_lib, @"inputs.tsv", @"game\t010019D01D736000\ninputs\tbbbbbbbbbbbb\n");
        NSString *s1head = [NSString stringWithFormat:@"# chain b-%s inputs bbbbbbbbbbbb", DMSH_CHAIN];
        put(sib1, @"c1_full.tsv", [s1head stringByAppendingString:@"\ncccc000000000003\n"]);
        put(sib1, @"cb_extent.tsv", [s1head stringByAppendingString:@"\ncccc000000000003\t1:128\n"]);
        put(sib1, @"shader_map.tsv", @"package\tgroup\tstage\tkey\tnote\n"
                                      "v0\tmain\tvertex\t00112233aabbccdd\tshared-with-primary\n"
                                      "v0\trdb\tpixel\tcccc000000000003\tsibling-only\n");
        put(sib1_lib, @"cccc000000000003_b.json", [NSString stringWithFormat:@"{\"chain\":\"%s\",\"entry\":\"main0\"}", DMSH_CHAIN]);

        // Sibling 2: packed b-<chain>.img (no loose folder), verifying msl_data / msl_has / lazy tables on a sibling image
        NSString *sib2 = [dir stringByAppendingPathComponent:@"sib2"];
        [NSFileManager.defaultManager createDirectoryAtPath:sib2 withIntermediateDirectories:YES attributes:nil error:nil];
        NSString *s2head = [NSString stringWithFormat:@"# chain b-%s inputs cccccccccccc", DMSH_CHAIN];
        put(sib2, @"c1_full.tsv", [s2head stringByAppendingString:@"\ndddd000000000004\n"]);
        put(sib2, @"cb_extent.tsv", [s2head stringByAppendingString:@"\ndddd000000000004\t2:256\n"]);
        put(sib2, @"shader_map.tsv", @"package\tgroup\tstage\tkey\tnote\n"
                                      "v0\trdb\tcompute\tdddd000000000004\tsibling-img#NDSR@0x10\n");
        {
            const char *in_txt = "game\t010019D01D736002\ninputs\tcccccccccccc\n";
            char js_txt[128];
            snprintf(js_txt, sizeof js_txt, "{\"chain\":\"%s\",\"entry\":\"main0\"}", DMSH_CHAIN);
            size_t in_len = strlen(in_txt), js_len = strlen(js_txt);
            const char *n0 = "dddd000000000004_b.json", *n1 = "inputs.tsv";   // sorted alphabetically as msl_image_find requires
            size_t n0l = strlen(n0), n1l = strlen(n1);
            uint64_t data_off = 32, js_off = data_off, in_off = js_off + js_len;
            uint64_t idx_off = in_off + in_len, idx_sz = 3 * sizeof(img_ent) + n0l + n1l;
            NSMutableData *buf = [NSMutableData dataWithLength:(NSUInteger)(idx_off + idx_sz)];
            uint8_t *p = buf.mutableBytes;
            uint64_t hd[3] = {idx_off, idx_sz, 3};
            memcpy(p, "DMROMFS1", 8); memcpy(p + 8, hd, sizeof hd);
            memcpy(p + js_off, js_txt, js_len); memcpy(p + in_off, in_txt, in_len);
            img_ent e[3] = {
                {1, 2, 0, 0, 0, 0},
                {js_off, js_len, 0, (uint16_t)n0l, 1, 0},
                {in_off, in_len, (uint32_t)n0l, (uint16_t)n1l, 1, 0},
            };
            memcpy(p + idx_off, e, sizeof e);
            memcpy(p + idx_off + sizeof e, n0, n0l);
            memcpy(p + idx_off + sizeof e + n0l, n1, n1l);
            NSString *img_path = [sib2 stringByAppendingPathComponent:[NSString stringWithFormat:@"b-%s.img", DMSH_CHAIN]];
            [buf writeToFile:img_path atomically:YES];
        }

        // Seed primary with 00112233aabbccdd so we verify primary ownership wins over sibling 1
        g_shmap[@"00112233aabbccdd"] = @"vertex";
        g_sib_libs = nil; g_shlib = nil;
        NSString *ptsv = [dir stringByAppendingPathComponent:@"programs.tsv"];
        put(dir, @"programs.tsv", [NSString stringWithFormat:
            @"# multi-program test\n"
             "%d\tDM_MSL_DIR=%@\tDM_NVN_SHMAP=%@\n"
             "%d\tDM_MSL_DIR=%@\tDM_NVN_SHMAP=%@\n"
             "%d\tDM_MSL_DIR=%@\tDM_NVN_SHMAP=%@\n"
             "%d\tDM_MSL_DIR=%@\n"
             "%d\tDM_MSL_DIR=%@\tDM_NVN_SHMAP=%@\n",
            own_idx, dir, [dir stringByAppendingPathComponent:@"shader_map.tsv"],
            sib1_idx, sib1, [sib1 stringByAppendingPathComponent:@"shader_map.tsv"],
            sib2_idx, sib2, [sib2 stringByAppendingPathComponent:@"shader_map.tsv"],
            vk_idx, sib1,
            dup_idx, sib1, [sib1 stringByAppendingPathComponent:@"shader_map.tsv"]]);
        setenv("DM_PROGRAMS", ptsv.UTF8String, 1);
        dm_programs_each(shmap_add_sibling_cb, NULL);
        unsetenv("DM_PROGRAMS");

        EXPECT_EQ("exactly two distinct NVN sibling libraries registered", 2, (long long)g_sib_libs.count);
        EXPECT_EQ("primary keeps ownership of shared key", 0, msl_lib_index(@"00112233aabbccdd_b"));
        EXPECT_EQ("sibling 1 key merged into g_shmap", 1, [shader_stage(@"cccc000000000003") isEqualToString:@"pixel"]);
        EXPECT_EQ("sibling 1 key maps to library 1", 1, msl_lib_index(@"cccc000000000003_b"));
        EXPECT_EQ("sibling 2 key merged into g_shmap", 1, [shader_stage(@"dddd000000000004") isEqualToString:@"compute"]);
        EXPECT_EQ("sibling 2 upscaler key recorded", 1, [g_up_keys containsObject:@"dddd000000000004"]);
        EXPECT_EQ("sibling 2 key maps to library 2", 2, msl_lib_index(@"dddd000000000004_b"));
        EXPECT_EQ("sibling 1 tables remain lazy until first load", 0, atomic_load(&g_sib_libs[0]->tables_loaded));
        EXPECT_EQ("sibling 2 tables remain lazy until first load", 0, atomic_load(&g_sib_libs[1]->tables_loaded));

        msl_sib_tables_load(g_sib_libs[0]);
        EXPECT_EQ("sibling 1 c1_full loaded against its own stamp", 1, g_sib_libs[0]->c1_full_valid && [g_sib_libs[0]->c1_full containsObject:@"cccc000000000003"]);
        EXPECT_EQ("sibling 1 cb_extent loaded against its own stamp", 1, [g_sib_libs[0]->cb_ext[@"cccc000000000003"] isEqualToString:@"1:128"]);
        NSDictionary *j1 = pre_json(@"cccc000000000003");
        EXPECT_EQ("pre_json reads sibling 1 folder reflection", 1, [j1[@"entry"] isEqualToString:@"main0"]);

        msl_sib_tables_load(g_sib_libs[1]);
        EXPECT_EQ("sibling 2 packed .img c1_full loaded against its own stamp", 1, g_sib_libs[1]->c1_full_valid && [g_sib_libs[1]->c1_full containsObject:@"dddd000000000004"]);
        EXPECT_EQ("sibling 2 packed .img cb_extent loaded against its own stamp", 1, [g_sib_libs[1]->cb_ext[@"dddd000000000004"] isEqualToString:@"2:256"]);
        NSDictionary *j2 = pre_json(@"dddd000000000004");
        EXPECT_EQ("pre_json reads sibling 2 packed .img reflection", 1, [j2[@"entry"] isEqualToString:@"main0"]);
        EXPECT_EQ("pre_lib_absent finds sibling 2 packed .img file", 0, pre_lib_absent(@"dddd000000000004", @"_b.json"));

        msl_image_reset();
        EXPECT_EQ("msl_image_reset closes sibling image slots", 1, atomic_load(&g_msl_slots[2].img) == NULL);
        g_sib_libs = nil; g_shlib = nil;

        // The same two libraries inside an app whose name has letters outside ASCII (#3644's app has a Korean name). programs.tsv gets the path as dm/mac/launcher.c writes it: the
        // UTF-8 bytes realpath() reads back from the file system, each letter in the form the folder was made with, in one piece or in parts (e and its accent).
        NSString *korean = @"\uC0BC\uAD6D\uC9C0" "8 REMAKE.app", *accent = @"Pok\u00E9mon.app";
        NSArray<NSString *> *apps = @[@"Three Kingdoms 8 REMAKE.app", korean, korean.decomposedStringWithCanonicalMapping, accent, accent.decomposedStringWithCanonicalMapping];
        for (NSUInteger i = 0; i < apps.count; i++) {
            // One folder per name: APFS takes both forms of a name for the same file
            NSString *top = [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"app%lu", (unsigned long)i]];
            char made[PATH_MAX], app[PATH_MAX];
            snprintf(made, sizeof made, "%s/%s", top.UTF8String, apps[i].UTF8String);
            if (mkdir(top.UTF8String, 0755) || mkdir(made, 0755) || !realpath(made, app)) { perror(made); return 2; }
            NSString *app1 = [@(app) stringByAppendingPathComponent:@"sib1"], *app2 = [@(app) stringByAppendingPathComponent:@"sib2"];
            if (![NSFileManager.defaultManager copyItemAtPath:sib1 toPath:app1 error:nil] || ![NSFileManager.defaultManager copyItemAtPath:sib2 toPath:app2 error:nil]) { printf("cannot copy the siblings into %s\n", app); return 2; }
            // Keys of this round's own, as the shader table keeps those of the rounds before
            NSString *k1 = [NSString stringWithFormat:@"eeee%012lu", (unsigned long)i], *k2 = [NSString stringWithFormat:@"ffff%012lu", (unsigned long)i];
            put(app1, @"shader_map.tsv", [NSString stringWithFormat:@"v0\trdb\tpixel\t%@\tsibling-only\n", k1]);
            put(app2, @"shader_map.tsv", [NSString stringWithFormat:@"v0\trdb\tcompute\t%@\tsibling-img\n", k2]);
            FILE *tsv = fopen(ptsv.UTF8String, "w");
            if (!tsv) { perror("programs.tsv"); return 2; }
            fprintf(tsv, "%d\tDM_MSL_DIR=%s/none\tDM_NVN_SHMAP=%s/sib1/shader_map.tsv\n", dup_idx, app, app);   // a library that is not there: skipped with a line in the log
            fprintf(tsv, "%d\tDM_MSL_DIR=%s/sib1\tDM_NVN_SHMAP=%s/sib1/shader_map.tsv\n", sib1_idx, app, app);
            fprintf(tsv, "%d\tDM_MSL_DIR=%s/sib2\tDM_NVN_SHMAP=%s/sib2/shader_map.tsv\n", sib2_idx, app, app);
            fclose(tsv);
            setenv("DM_PROGRAMS", ptsv.UTF8String, 1);
            dm_programs_each(shmap_add_sibling_cb, NULL);
            unsetenv("DM_PROGRAMS");

            char what[256];
            snprintf(what, sizeof what, "%s (%zu bytes): sibling libraries found", apps[i].UTF8String, strlen(apps[i].UTF8String));
            EXPECT_EQ(what, 2, (long long)g_sib_libs.count);
            EXPECT_EQ("  its folder library holds the first sibling's shader", 1, msl_lib_index(k1) == 1 && msl_data([msl_dir_at(1) stringByAppendingPathComponent:@"cccc000000000003_b.json"]) != nil);
            EXPECT_EQ("  its .img library holds the second sibling's shader", 1, msl_lib_index(k2) == 2 && msl_data([msl_dir_at(2) stringByAppendingPathComponent:@"dddd000000000004_b.json"]) != nil);
            msl_image_reset();
            g_sib_libs = nil; g_shlib = nil;
        }
    }

    // Two-generation (hot / warm) pipeline cache rotation (#4223): policy parsing, warm promotion,
    // pinned preservation, weak-ref deallocation, g_pbase_trimmed recording, in-flight GPU deferral,
    // watermark + cooldown + hard-cap triggers, and critical memory-pressure warm drain.
    {
        EXPECT_EQ("pso_cache_cap_for defaults to 2000 on >= 6 GB working set", 2000, pso_cache_cap_for(8ull << 30, NULL));
        EXPECT_EQ("pso_cache_cap_for defaults to 1000 on < 6 GB working set", 1000, pso_cache_cap_for(4ull << 30, NULL));
        EXPECT_EQ("pso_cache_cap_for allows 0 to disable rotation", 0, pso_cache_cap_for(8ull << 30, "0"));
        EXPECT_EQ("pso_cache_cap_for parses positive override", 3500, pso_cache_cap_for(4ull << 30, "3500"));
        EXPECT_EQ("pso_cache_cap_for falls back on invalid string", 2000, pso_cache_cap_for(8ull << 30, "abc"));

        // 1. Two-generation lifecycle across g_pso, g_pso_hy, g_pso_mtk, g_cps, and g_pbase.
        uint64_t f0 = g_fence, d0 = atomic_load(&g_done);
        g_fence = 0; atomic_store(&g_done, 0);
        pso_key rk_cold = {0}, rk_hot = {0}, rk_pin = {0};
        rk_cold.samples = 1; rk_hot.samples = 2; rk_pin.samples = 4;
        pso_key hk_cold = {0}, mk_cold = {0}, mk_pin = {0};
        hk_cold.samples = 1; mk_cold.samples = 1; mk_pin.samples = 2;
        cps_key ck_cold = {(const void *)0x1001, 0}, ck_pin = {(const void *)0x1002, 0};
        pbase_key bk_cold = {0}, bk_hot = {0}, bk_pin = {0};
        bk_cold.samples = 1; bk_hot.samples = 2; bk_pin.samples = 4;

        NSHashTable *weak_cold = [NSHashTable weakObjectsHashTable];
        NSHashTable *weak_hot = [NSHashTable weakObjectsHashTable];
        NSHashTable *weak_pin = [NSHashTable weakObjectsHashTable];
        @autoreleasepool {
            NSObject *r_cold = [NSObject new], *r_hot = [NSObject new], *r_pin = [NSObject new];
            NSObject *h_cold = [NSObject new], *m_cold = [NSObject new], *m_pin = [NSObject new];
            NSObject *c_cold = [NSObject new], *c_pin = [NSObject new];
            NSObject *b_cold = [NSObject new], *b_hot = [NSObject new], *b_pin = [NSObject new];
            [weak_cold addObject:r_cold]; [weak_cold addObject:h_cold]; [weak_cold addObject:m_cold];
            [weak_cold addObject:c_cold]; [weak_cold addObject:b_cold];
            [weak_hot addObject:r_hot]; [weak_hot addObject:b_hot];
            [weak_pin addObject:r_pin]; [weak_pin addObject:m_pin]; [weak_pin addObject:c_pin]; [weak_pin addObject:b_pin];

            pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &rk_cold, r_cold, 1);
            pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &rk_hot, r_hot, 1);
            pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &rk_pin, r_pin, 0);
            pso_gen_put(&g_pso_hy, &g_pso_hy_evict, &g_pso_hy_warm, &hk_cold, h_cold, 1);
            pso_gen_put(&g_pso_mtk, &g_pso_mtk_evict, &g_pso_mtk_warm, &mk_cold, m_cold, 1);
            pso_gen_put(&g_pso_mtk, &g_pso_mtk_evict, &g_pso_mtk_warm, &mk_pin, m_pin, 0);
            pso_gen_put(&g_cps, &g_cps_evict, &g_cps_warm, &ck_cold, c_cold, 1);
            pso_gen_put(&g_cps, &g_cps_evict, &g_cps_warm, &ck_pin, c_pin, 0);
            os_unfair_lock_lock(&g_pbase_lock);
            pso_gen_put(&g_pbase, &g_pbase_arch, &g_pbase_warm, &bk_cold, b_cold, 1);
            pso_gen_put(&g_pbase, &g_pbase_arch, &g_pbase_warm, &bk_hot, b_hot, 1);
            pso_gen_put(&g_pbase, &g_pbase_arch, &g_pbase_warm, &bk_pin, b_pin, 0);
            atomic_store_explicit(&g_pbase_arch_n, g_pbase_arch.n, memory_order_relaxed);
            os_unfair_lock_unlock(&g_pbase_lock);
        }

        uint64_t st0 = g_pso_st_sgen, mp0 = g_mpso_sgen;
        g_pso_dirty = 0;
        uint32_t ret1 = pso_cache_rotate_all("unit-1", 0);
        EXPECT_EQ("rotate 1 retires 0 entries when warm was empty", 0, ret1);
        EXPECT_EQ("rotate 1 bumps PSO_DIRTY() state generations", 1,
                  g_pso_dirty == 1 && g_pso_st_sgen == st0 + 1 && g_mpso_sgen == mp0 + 1);
        EXPECT_EQ("rotate 1 keeps pinned entries in hot and moves evictable to warm", 1,
                  g_pso.n == 1 && g_pso_warm.n == 2 && g_pso_evict.n == 0 &&
                  g_pso_mtk.n == 1 && g_pso_mtk_warm.n == 1 &&
                  g_cps.n == 1 && g_cps_warm.n == 1 &&
                  atomic_load(&g_pbase_arch_n) == 0);
        mtl_res_count snap;
        mtl_res_snapshot(&snap);
        EXPECT_EQ("mtl_res_snapshot counts hot + warm across g_pso and g_cps", 1, snap.pso == 3 && snap.cps == 2);

        // Peek finds warm entries without promoting them.
        EXPECT_EQ("pso_gen_peek sees warm entry without promoting", 1,
                  pso_gen_peek(&g_pso, &g_pso_warm, &rk_cold) != NULL && g_pso_warm.n == 2 && g_pso_evict.n == 0);

        // Promote active entries from warm -> hot.
        int ev_hot = 0;
        EXPECT_EQ("pso_gen_get promotes active render pipeline from warm to hot", 1,
                  pso_gen_get_ex(&g_pso, &g_pso_evict, &g_pso_warm, &rk_hot, &ev_hot) != NULL &&
                  ev_hot == 1 && g_pso.n == 2 && g_pso_warm.n == 1 && g_pso_evict.n == 1);
        os_unfair_lock_lock(&g_pbase_lock);
        int ev_bhot = 0;
        void *pb_hit = pso_gen_get_ex(&g_pbase, &g_pbase_arch, &g_pbase_warm, &bk_hot, &ev_bhot);
        atomic_store_explicit(&g_pbase_arch_n, g_pbase_arch.n, memory_order_relaxed);
        os_unfair_lock_unlock(&g_pbase_lock);
        EXPECT_EQ("pso_gen_get promotes active base from warm to hot", 1,
                  pb_hit != NULL && ev_bhot == 1 && atomic_load(&g_pbase_arch_n) == 1);

        // Rotate 2: cold warm entries retire & deallocate; promoted entries survive in warm; pinned stay in hot.
        uint32_t ret2 = pso_cache_rotate_all("unit-2", 0);
        EXPECT_EQ("rotate 2 retires all 5 untouched warm entries", 5, ret2);
        @autoreleasepool {
            EXPECT_EQ("rotate 2 deallocates all 5 retired cold objects when GPU idle", 0, (long long)weak_cold.allObjects.count);
            EXPECT_EQ("rotate 2 keeps promoted active objects alive in warm", 2, (long long)weak_hot.allObjects.count);
            EXPECT_EQ("rotate 2 keeps pinned objects alive in hot", 4, (long long)weak_pin.allObjects.count);
        }
        os_unfair_lock_lock(&g_pbase_lock);
        int cold_trimmed = nvn_hm_get(&g_pbase_trimmed, &bk_cold) != NULL;
        int hot_trimmed = nvn_hm_get(&g_pbase_trimmed, &bk_hot) != NULL;
        os_unfair_lock_unlock(&g_pbase_lock);
        EXPECT_EQ("rotate 2 records retired base in g_pbase_trimmed and spares active base", 1, cold_trimmed && !hot_trimmed);

        // 2. In-flight Metal 4 GPU submission defers release until g_done reaches g_fence.
        g_fence = 42; atomic_store(&g_done, 41);
        uint32_t ret3 = pso_cache_rotate_all("unit-inflight", 0);
        EXPECT_EQ("rotate 3 retires the 2 remaining warm entries", 2, ret3);
        @autoreleasepool {
            EXPECT_EQ("in-flight GPU fence keeps retired pipelines alive before g_done advances", 2, (long long)weak_hot.allObjects.count);
        }
        atomic_store(&g_done, 42);
        defer_drain();
        @autoreleasepool {
            EXPECT_EQ("defer_drain releases retired pipelines once g_done reaches g_fence", 0, (long long)weak_hot.allObjects.count);
        }

        // 3. Watermark trigger, 5 s cooldown, hard-cap bypass, critical pressure warm drain, and DM_PSO_CACHE_CAP=0.
        g_fence = 0; atomic_store(&g_done, 0);
        id saved_comp4 = g_comp4;
        g_comp4 = (id)[NSObject new];   // non-nil sentinel so pso_cache_tick / pso_cache_pressure_trim run without Metal device
        setenv("DM_PSO_CACHE_CAP", "4", 1);
        g_pso_rot_last = 0;
        uint64_t rot0 = g_pso_rot_count;
        for (uint32_t i = 0; i < 3; i++) {
            cps_key ck = {(const void *)(uintptr_t)(0x2000 + i), 0};
            pso_gen_put(&g_cps, &g_cps_evict, &g_cps_warm, &ck, [NSObject new], 1);
        }
        pso_cache_tick();
        EXPECT_EQ("pso_cache_tick stays idle below cap", (long long)rot0, (long long)g_pso_rot_count);

        { cps_key ck = {(const void *)(uintptr_t)0x2003, 0}; pso_gen_put(&g_cps, &g_cps_evict, &g_cps_warm, &ck, [NSObject new], 1); }
        pso_cache_tick();
        EXPECT_EQ("pso_cache_tick rotates when gpu_hot reaches cap", (long long)(rot0 + 1), (long long)g_pso_rot_count);
        EXPECT_EQ("pso_cache_tick moved 4 compute entries to warm", 4, g_cps_warm.n);

        // Immediately refilling to cap within 5 s cooldown does not thrash.
        for (uint32_t i = 0; i < 4; i++) {
            cps_key ck = {(const void *)(uintptr_t)(0x2100 + i), 0};
            pso_gen_put(&g_cps, &g_cps_evict, &g_cps_warm, &ck, [NSObject new], 1);
        }
        pso_cache_tick();
        EXPECT_EQ("pso_cache_tick honors 5 s anti-thrash cooldown at 1x cap", (long long)(rot0 + 1), (long long)g_pso_rot_count);

        // Critical pressure drains already-cold warm entries without disturbing hot.
        uint32_t drained = pso_cache_pressure_trim(1);
        EXPECT_EQ("critical pressure drains warm entries first without rotating hot", 1,
                  drained == 4 && g_cps_warm.n == 0 && g_cps_evict.n == 4 && g_pso_rot_count == rot0 + 1);

        // Second critical pressure with warm empty and hot >= cap/2 rotates hot -> warm.
        uint32_t rot_crit = pso_cache_pressure_trim(1);
        EXPECT_EQ("critical pressure rotates hot -> warm when warm is empty and hot >= cap/2", 1,
                  rot_crit == 0 && g_cps_warm.n == 4 && g_cps_evict.n == 0 && g_pso_rot_count == rot0 + 2);

        // Reaching 2x cap bypasses the 5 s cooldown.
        for (uint32_t i = 0; i < 8; i++) {
            cps_key ck = {(const void *)(uintptr_t)(0x2200 + i), 0};
            pso_gen_put(&g_cps, &g_cps_evict, &g_cps_warm, &ck, [NSObject new], 1);
        }
        pso_cache_tick();
        EXPECT_EQ("pso_cache_tick bypasses cooldown at 2x hard cap", (long long)(rot0 + 3), (long long)g_pso_rot_count);

        // DM_PSO_CACHE_CAP=0 disables both tick and pressure trim.
        setenv("DM_PSO_CACHE_CAP", "0", 1);
        uint32_t dis_drain = pso_cache_pressure_trim(1);
        pso_cache_tick();
        EXPECT_EQ("DM_PSO_CACHE_CAP=0 disables rotation and pressure drain", 1,
                  dis_drain == 0 && g_pso_rot_count == rot0 + 3);

        // Clean up test state.
        unsetenv("DM_PSO_CACHE_CAP");
        g_comp4 = saved_comp4;
        g_pso_rot_last = 0;
        nvn_hm_clear(&g_pso, hm_rel); nvn_hm_clear(&g_pso_evict, NULL); nvn_hm_clear(&g_pso_warm, hm_rel);
        nvn_hm_clear(&g_pso_hy, hm_rel); nvn_hm_clear(&g_pso_hy_evict, NULL); nvn_hm_clear(&g_pso_hy_warm, hm_rel);
        nvn_hm_clear(&g_pso_mtk, hm_rel); nvn_hm_clear(&g_pso_mtk_evict, NULL); nvn_hm_clear(&g_pso_mtk_warm, hm_rel);
        nvn_hm_clear(&g_cps, hm_rel); nvn_hm_clear(&g_cps_evict, NULL); nvn_hm_clear(&g_cps_warm, hm_rel);
        os_unfair_lock_lock(&g_pbase_lock);
        nvn_hm_clear(&g_pbase, hm_rel); nvn_hm_clear(&g_pbase_arch, NULL); nvn_hm_clear(&g_pbase_warm, hm_rel); nvn_hm_clear(&g_pbase_trimmed, NULL);
        atomic_store_explicit(&g_pbase_arch_n, 0, memory_order_relaxed);
        os_unfair_lock_unlock(&g_pbase_lock);
        g_fence = f0; atomic_store(&g_done, d0);
    }

    // Compact NvShader size, lazy c[1] materialization / zero-bank sharing / content dedup, and ae==nil argument length.
    {
        EXPECT_EQ("NvShader compact instance size <= 2048 bytes", 1, class_getInstanceSize([NvShader class]) <= 2048);

        // Compact g_shmap table parses bytes without populating g_shmap dictionary, while explicit overrides in g_shmap win.
        NSMutableDictionary *saved_shmap = g_shmap;
        NSMutableDictionary *saved_owner = g_shmap_tbl_owner;
        g_shmap_tbl_owner = [NSMutableDictionary dictionary];
        g_shmap = g_shmap_tbl_owner;
        const char *tsv = "package\tindex\tstage\tdm_ctl_sha16\tsource\n"
                          "pkg\t0\tvertex\taaaa1111bbbb2222\t-\n"
                          "pkg\t1\tgeometry\tcccc3333dddd4444\t-\n";
        EXPECT_EQ("shmap_parse_bytes adds 2 compact entries", 2, (long long)shmap_parse_bytes(tsv, strlen(tsv), 0));
        EXPECT_EQ("shmap_parse_bytes leaves g_shmap dictionary empty", 0, (long long)g_shmap.count);
        EXPECT_EQ("shmap_stage_only resolves compact vertex entry", 1, [shmap_stage_only(@"aaaa1111bbbb2222") isEqualToString:@"vertex"]);
        EXPECT_EQ("shmap_stage_only resolves compact geometry entry", 1, [shmap_stage_only(@"cccc3333dddd4444") isEqualToString:@DMSH_KIND_GEOMETRY]);
        g_shmap[@"aaaa1111bbbb2222"] = @"compute";
        EXPECT_EQ("g_shmap override takes precedence over compact table", 1, [shmap_stage_only(@"aaaa1111bbbb2222") isEqualToString:@"compute"]);
        g_shmap = saved_shmap;
        g_shmap_tbl_owner = saved_owner;

        // All-zero c[1] marks c1_zero with 0 bank allocations (CPU-only, no Metal device needed).
        size_t alloc0 = g_c1_alloc_bytes;
        uint64_t cnt0 = g_c1_count;
        NvShader *sz = [[NvShader alloc] initCompact];
        strlcpy(sz->key, "c1zero0000000001_b", sizeof sz->key);
        sz->rf.has_c1 = 1; sz->rf.c1_len = 64; sz->rf.c1 = calloc(1, 64);
        c1_ensure(sz);
        EXPECT_EQ("all-zero c1 marks c1_zero with 0 bank bytes", 1, sz->c1_zero && !sz->c1buf && !sz->rf.c1 && g_c1_alloc_bytes == alloc0 && g_c1_count == cnt0);

        // shader_arg_len computes encoded length cleanly when ae == nil.
        NvShader *sarg = [[NvShader alloc] initCompact];
        sarg->rf.b = calloc(2, sizeof(nvn_rbind));
        sarg->rf.b_cap = 2;
        sarg->rf.nb = 2;
        sarg->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
        sarg->rf.b[1] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 1, .aid = 2, .n = 4};
        EXPECT_EQ("shader_arg_len with ae == nil computes 8 * (max_aid + 1)", 48, (long long)shader_arg_len(sarg));
        EXPECT_EQ("shader_arg_len caches into arg_len with ae still nil", 1, sarg->ae == nil && sarg->arg_len == 48);

        // Compact ub_fix metadata: skips fixw <= 64, preserves full 64 KiB (16384 words) in 256 B blocks, and clamps oversized fixw.
        NvShader *suf = [[NvShader alloc] initCompact];
        suf->rf.b = calloc(4, sizeof(nvn_rbind));
        suf->rf.b_cap = 4;
        suf->rf.nb = 4;
        suf->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .fixw = 64};
        suf->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 1, .fixw = 65};
        suf->rf.b[2] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 2, .fixw = 16384};
        suf->rf.b[3] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 3, .fixw = 20000};
        ub_fix_init_sh(suf);
        EXPECT_EQ("ub_fix_init_sh stores 3 entries above 256 B", 3, (long long)suf->ub_fix_n);
        EXPECT_EQ("ub_fix_init_sh packs fixw=65 as 1x256B block", 1,
                  suf->ub_fix_reg[0] == 1 && suf->ub_fix_short256[0] == 1 && suf->ub_fix_words[0] == 65);
        EXPECT_EQ("ub_fix_init_sh packs 64 KiB (fixw=16384) as 255x256B blocks", 1,
                  suf->ub_fix_reg[1] == 2 && suf->ub_fix_short256[1] == 255 && suf->ub_fix_words[1] == 16384);
        EXPECT_EQ("ub_fix_init_sh clamps fixw > 16384 to 64 KiB", 1,
                  suf->ub_fix_reg[2] == 3 && suf->ub_fix_short256[2] == 255 && suf->ub_fix_words[2] == 16384);
    }

    [NSFileManager.defaultManager removeItemAtPath:dir error:nil];
    printf("%d checks, %d failed\n", g_checks, g_failed);
    return g_failed != 0;
} }
