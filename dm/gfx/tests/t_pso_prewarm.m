// The prebuild tool's prewarm lists (DM_PSO_PREBUILD=tool, mtl_pso_prebuild_tool, pre_warm_lists) and the files its bundle form (DM_PSO_PREBUILD_OUT) makes for the app (<GPU>-prewarm-<NN>.mtl4a,
// pso_bundle_open_prewarm, and prewarm-<NN>.mtl4-json, each period as a pipelines script), on synthetic shaders with a vertex layout. Checks: a pso_key written as a prewarm row (pso_skey) decodes to the same Metal descriptor the draw's own key gives (vertex attribute format, offset, stream and stride),
// so the base the tool captures is the base a run asks for; the tool writes one file per flush period (g_arch_period_max lowered to 2: 5 bases, 3 files) and a stamp with the depth
// mode, its device form writes the lists' bases into the device's archive with no scripts, and DM_PSO_MANIFEST=off leaves the lists out; and the host opens those files with the bundle and searches them first among the files of bases with a vertex layout, before the device's own archive, skips a file that is
// no archive, takes the keys of a file's index (<file>.keys, which the tool puts beside it) into the archive's index and a file without one into the files of bases with a vertex
// layout, finds the tool's bases without compiling, finds the device's own bases after them, and compiles what neither holds.
// The tool and the open run in processes of their own (the archive opens once per process): this binary runs itself with --tool and --open.
// Without the Metal compiler (xcrun metal) it says so and passes
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define EXPECT(name, want, got) do { uint64_t w_ = (uint64_t)(want), g_ = (uint64_t)(got); checks++; \
    if (w_ != g_) { fprintf(stderr, "%s: expected %llu, got %llu\n", name, (unsigned long long)w_, (unsigned long long)g_); failed++; } } while (0)

static void put(NSString *path, NSString *text) { [NSFileManager.defaultManager createDirectoryAtPath:path.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil]; [text writeToFile:path atomically:YES encoding:NSUTF8StringEncoding error:nil]; }
static int fixtures(NSString *msl, NSString *tables) {
    NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\n"
        "constant bool dm_border_off [[function_constant(216)]];\n"
        "struct VIn { float4 p [[attribute(0)]]; };\n"
        "struct MOut { float4 p [[position]]; };\n"
        "struct MPay { uint n; uint pad[3]; };\n"
        "using MM = metal::mesh<MOut, void, 3, 1, topology::triangle>;\n"
        "vertex float4 vs(VIn in [[stage_in]]) { return in.p; }\n"
        "fragment float4 fs() { return float4(0.5, 0.25, is_function_constant_defined(dm_border_off) && dm_border_off ? 1.0 : 0.75, 0.5); }\n"
        "kernel void cs(device uint *o [[buffer(0)]], uint i [[thread_position_in_grid]]) { o[i] = i; }\n"
        "[[object]] void ts(object_data MPay &pay [[payload]], mesh_grid_properties mgp) { pay.n = 1; mgp.set_threadgroups_per_grid(uint3(1, 1, 1)); }\n"
        "[[mesh]] void ms(MM out, const object_data MPay &pay [[payload]], uint t [[thread_index_in_threadgroup]]) {\n"
        "    if (t == 0) { out.set_primitive_count(pay.n); for (uint i = 0; i < 3; i++) { MOut v; v.p = float4(float(i), 0, 0, 1); out.set_vertex(i, v); out.set_index(i, i); } }\n"
        "}\n";
    put([msl stringByAppendingPathComponent:@"warm-vs.metal"], src);
    NSTask *t = [NSTask new]; t.executableURL = [NSURL fileURLWithPath:@"/usr/bin/xcrun"]; t.currentDirectoryURL = [NSURL fileURLWithPath:msl];
    t.arguments = @[@"-sdk", @"macosx", @"metal", @"-c", @"warm-vs.metal", @"-o", @"warm-vs.air"]; t.standardOutput = NSFileHandle.fileHandleWithNullDevice; t.standardError = NSFileHandle.fileHandleWithNullDevice;
    if (![t launchAndReturnError:nil]) return 0;
    [t waitUntilExit]; if (t.terminationStatus) return 0;
    NSTask *tl = [NSTask new]; tl.executableURL = [NSURL fileURLWithPath:@"/usr/bin/xcrun"]; tl.currentDirectoryURL = [NSURL fileURLWithPath:msl];
    tl.arguments = @[@"-sdk", @"macosx", @"metallib", @"warm-vs.air", @"-o", @"warm-vs.metallib"]; tl.standardOutput = NSFileHandle.fileHandleWithNullDevice; tl.standardError = NSFileHandle.fileHandleWithNullDevice;
    if (![tl launchAndReturnError:nil]) return 0;
    [tl waitUntilExit]; if (tl.terminationStatus) return 0;
    NSFileManager *fm = NSFileManager.defaultManager;
    [fm removeItemAtPath:[msl stringByAppendingPathComponent:@"warm-vs.air"] error:nil];
    for (NSString *dst in @[@"warm-fs.metallib", @"warm-cs.metallib", @"warm-ts.metallib", @"warm-ms.metallib"])
        if (![fm copyItemAtPath:[msl stringByAppendingPathComponent:@"warm-vs.metallib"] toPath:[msl stringByAppendingPathComponent:dst] error:nil]) return 0;
    [fm removeItemAtPath:[msl stringByAppendingPathComponent:@"warm-vs.metal"] error:nil];
    put([msl stringByAppendingPathComponent:@"warm-vs.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"vs\", \"entry_z\": \"vs\", \"bindings\": [], \"vertex_inputs\": [{\"location\": 0, \"msl_type\": \"float4\"}]}", DMSH_CHAIN]);
    put([msl stringByAppendingPathComponent:@"warm-fs.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"fs\", \"bindings\": [], \"vertex_inputs\": []}", DMSH_CHAIN]);
    put([msl stringByAppendingPathComponent:@"warm-cs.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"cs\", \"bindings\": []}", DMSH_CHAIN]);
    put([msl stringByAppendingPathComponent:@"warm-ts.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"ts\", \"bindings\": [], \"mesh_stage\": {\"kind\": \"ts\", \"threads\": 32, \"payload\": 16}}", DMSH_CHAIN]);
    put([msl stringByAppendingPathComponent:@"warm-ms.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"ms\", \"bindings\": [], \"mesh_stage\": {\"kind\": \"ms\", \"threads\": 32, \"task\": true}}", DMSH_CHAIN]);
    put([tables stringByAppendingPathComponent:@"shader_map.tsv"], @"package\tindex\tstage\tdm_ctl_sha16\tsource\np.bin\t0\tvertex\twarm-vs\tx\np.bin\t1\tpixel\twarm-fs\tx\np.bin\t2\tcompute\twarm-cs\tx\np.bin\t3\ttask\twarm-ts\tx\np.bin\t4\tmesh\twarm-ms\tx\n");
    return 1;
}
static int float4_fmt(void) { for (int f = 1; f < 256; f++) if (vfmt(f) == MTLVertexFormatFloat4) return f; return 0; }
// The key a draw with one float4 attribute at this offset (stream 0, stride 32) makes
static pso_key key_at(NvShader *vs, NvShader *fs, unsigned offset) {
    state_reset(); S.nattr = 1; S.attr[0] = (va_st){.fmt = (uint32_t)float4_fmt(), .offset = offset, .stream = 0}; S.stream[0] = (vs_st){.stride = 32};
    uint32_t cfmt[8] = {MTLPixelFormatRGBA8Unorm}; pso_key k; pso_key_fill(&k, vs, fs, cfmt, 0, 0, 1, 0); return k;
}
static NSString *row_of(const pso_key *k) {
    NvShader *vs = [NvShader new], *fs = [NvShader new]; strcpy(vs->key, "warm-vs"); strcpy(fs->key, "warm-fs"); fs->stage = 1;
    pso_skey sk; char hex[sizeof sk * 2 + 1]; pso_skey_from(k, vs, fs, 0, NULL, &sk); pso_skey_hex(&sk, hex);
    return [NSString stringWithFormat:@"R\t%s\n", hex];
}
static MTLRenderPipelineDescriptor *desc_of(const pso_key *raw, NvShader *vs, NvShader *fs) { pso_key k = *raw; k.vs = (__bridge void *)vs; k.fs = (__bridge void *)fs; return pso_desc(&k, vs, fs, nil, 0); }
static int run_self(NSArray<NSString *> *args, NSDictionary<NSString *, NSString *> *env, NSString *log) {   // this binary again, with the log in a file
    NSMutableDictionary *e = [NSProcessInfo.processInfo.environment mutableCopy]; [e addEntriesFromDictionary:@{@"DM_MSL_DIR": @(getenv("DM_MSL_DIR")), @"DM_NVN_SHMAP": @(getenv("DM_NVN_SHMAP")), @"DM_NVN_PREDICT": @"0"}]; [e addEntriesFromDictionary:env];
    NSTask *t = [NSTask new]; t.executableURL = [NSURL fileURLWithPath:NSProcessInfo.processInfo.arguments[0]]; t.arguments = args; t.environment = e;
    [NSFileManager.defaultManager createFileAtPath:log contents:nil attributes:nil]; NSFileHandle *h = [NSFileHandle fileHandleForWritingAtPath:log]; t.standardOutput = h; t.standardError = h;
    NSError *err = nil; if (![t launchAndReturnError:&err]) return -1;
    [t waitUntilExit]; return t.terminationStatus;
}
static NSArray<NSString *> *mtl4a(NSString *dir) { return [[[NSFileManager.defaultManager contentsOfDirectoryAtPath:dir error:nil] filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4a'"]] sortedArrayUsingSelector:@selector(compare:)]; }
static NSString *slurp(NSString *p) { return [NSString stringWithContentsOfFile:p encoding:NSUTF8StringEncoding error:nil] ?: @""; }

static int mesh_normal(void) { return 1; }
static int mesh_warning(void) { return 2; }
static uint64_t mesh_low_room(void) { return 1ull << 30; }
static uint64_t mesh_room(void) { return 2ull << 30; }

// --open <root>: the app's side. The bundle holds the tool's bases (offsets 0 and 16 to 28) in 3 files (the last one without its index) and one file that is no archive, the device's archive holds offset 4
static int open_run(NSString *root) {
    NvShader *vs = shader_load(@"warm-vs", 0, 0), *fs = shader_load(@"warm-fs", 1, 0);
    EXPECT("open: shaders loaded", 1, vs && fs);
    if (!vs || !fs) return 1;
    pso4_init();
    EXPECT("open: no pairs bundle for this GPU, so none", 1, g_arch_bundles.count == 0);
    EXPECT("open: the 3 prewarm files opened, the junk file left out", 3, g_prewarm_files);
    EXPECT("open: the file with no index first among the files of bases with a vertex layout, then the device's file", 2, g_arch4.count);
    EXPECT("open: the 3 prewarm files kept open", 3, g_prewarm_open.count);
    EXPECT("open: the other two are named by the index", 1, g_arch_ix.n > 0 && ![g_arch4 containsObject:g_prewarm_open[0]] && ![g_arch4 containsObject:g_prewarm_open[1]] && g_arch4[0] == g_prewarm_open[2]);
    int in_bundle[40], in_device[40]; memset(in_bundle, 0, sizeof in_bundle); memset(in_device, 0, sizeof in_device);
    unsigned offs[] = {0, 4, 8, 16, 20, 24, 28}; int named_n = 0; NSString *indexed_row = nil;
    for (unsigned o = 0; o < sizeof offs / sizeof offs[0]; o++) {
        pso_key k = key_at(vs, fs, offs[o]); MTL4RenderPipelineDescriptor *b = pso_desc4(desc_of(&k, vs, fs), 1, !k.border);
        for (id<MTL4Archive> a in g_prewarm_open) if ([a newRenderPipelineStateWithDescriptor:b error:nil]) in_bundle[offs[o]]++;
        for (NSUInteger i = g_arch4.count - 1; i < g_arch4.count; i++) if ([g_arch4[i] newRenderPipelineStateWithDescriptor:b error:nil]) in_device[offs[o]]++;
        uint64_t key = arch_key(b); id<MTL4Archive> named = key ? (__bridge id<MTL4Archive>)nvn_hm_get(&g_arch_ix, &key) : nil;
        int bundled = offs[o] != 4 && offs[o] != 8;   // 5 bases in files of 2, 2 and 1: the index names 4 of them, the file without one holds the fifth
        if (named) { indexed_row = row_of(&k); named_n++; EXPECT("open: the index names a prewarm file that holds the base", 1, [named newRenderPipelineStateWithDescriptor:b error:nil] != nil && [g_prewarm_open containsObject:named] && named != g_prewarm_open[2]); }
        else if (bundled) EXPECT("open: the base with no index entry is in the first of the files of bases with a vertex layout", 1, [g_arch4[0] newRenderPipelineStateWithDescriptor:b error:nil] != nil);
    }
    for (unsigned o = 0; o < sizeof offs / sizeof offs[0]; o++) {
        int bundled = offs[o] != 4 && offs[o] != 8;
        EXPECT("open: a tool base is in one prewarm file", bundled, in_bundle[offs[o]]);
        EXPECT("open: only the device's own base is in the device's file", offs[o] == 4, in_device[offs[o]]);
    }
    EXPECT("open: the index names 4 of the 5 tool bases", 4, named_n);
    uint64_t built0 = g_pb_built, arch0 = g_pb_archived; NSError *err = nil;
    for (unsigned o = 0; o < sizeof offs / sizeof offs[0]; o++) {
        pso_key k = key_at(vs, fs, offs[o]); NSString *nm = [NSString stringWithFormat:@"open: a pipeline for the attribute at %u", offs[o]];
        EXPECT(nm.UTF8String, 1, pso_build(desc_of(&k, vs, fs), !k.border, &err) != nil);
    }
    EXPECT("open: 6 bases taken from the files", 6, g_pb_archived - arch0);
    EXPECT("open: only the one in no file compiled", 1, g_pb_built - built0);
    if (indexed_row) {
        warm_load_begin();
        atomic_store(&g_warm_compile_only, 1);
        atomic_store(&g_warm_capped, 1);
        uint64_t before = g_pb_built;
        NSString *list = [root stringByAppendingPathComponent:@"render-preload.tsv"];
        pso_key absent = key_at(vs, fs, 8);
        put(list, row_of(&absent));
        g_warm_avail_fn = mesh_room;
        EXPECT("render: unindexed row stays cold even with a live base", 0, warm_user_pair(list, 0, 1, mesh_normal));
        EXPECT("render: no item queued for a miss", 0, g_warm_items.count);
        put(list, indexed_row);
        EXPECT("render: zero disables", 0, warm_user_pair(list, 0, 0, mesh_normal));
        EXPECT("render: pressure skips lookup", 0, warm_user_pair(list, 0, 1, mesh_warning));
        g_warm_avail_fn = mesh_low_room;
        EXPECT("render: insufficient headroom skips lookup", 0, warm_user_pair(list, 0, 1, mesh_normal));
        g_warm_avail_fn = mesh_room;
        EXPECT("render: specialize one indexed base", 1, warm_user_pair(list, 0, 1, mesh_normal));
        g_warm_avail_fn = NULL;
        EXPECT("render: no new base compiled", before, g_pb_built);
        EXPECT("render: does not change progress or cap", 1, !atomic_load(&g_warm_done) && atomic_load(&g_warm_capped));
        warm_claim();
        EXPECT("render: claimed once and evictable", 1, g_pso.n == 1 && g_pso_evict.n == 1);
    }
    printf("t_pso_prewarm open: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}

static int open_mesh_run(NSString *list) {
    NvShader *ts = shader_load(@"warm-ts", 3, 0), *ms = shader_load(@"warm-ms", 4, 0), *fs = shader_load(@"warm-fs", 1, 0);
    EXPECT("open-mesh: shaders loaded", 1, ts && ms && fs);
    if (!ts || !ms || !fs) return 1;
    pso4_init();
    EXPECT("open-mesh: 1 prewarm file opened with 1 indexed key", 1, g_prewarm_files == 1 && g_arch_ix.n == 1);
    state_reset(); pso_key mk; memset(&mk, 0, sizeof mk); mk.cfmt[0] = MTLPixelFormatRGBA8Unorm; mk.samples = 1; mk.chmask = 0xf;
    uint64_t a0 = g_mtk_arch, b0 = g_mtk_built; NSError *err = nil; int arch = 0;
    id<MTLRenderPipelineState> ps = mtk_build(&mk, ts, ms, fs, &err, &arch);
    EXPECT("open-mesh: mtk_build succeeded", 1, ps != nil);
    EXPECT("open-mesh: served from archive without compiling", 1, arch == 1 && g_mtk_arch - a0 == 1 && g_mtk_built - b0 == 0);
    warm_load_begin();
    atomic_store(&g_warm_compile_only, 1);
    atomic_store(&g_warm_capped, 1);
    EXPECT("disabled preload leaves warm state alone", 0, warm_user_pair(list, 0, 0, mesh_normal));
    g_warm_avail_fn = mesh_low_room;
    EXPECT("low working set headroom skips lookup", 0, warm_user_pair(list, 1, 0, mesh_normal));
    g_warm_avail_fn = mesh_room;
    EXPECT("existing system warning skips lookup before a dispatch event", 0, warm_user_pair(list, 1, 0, mesh_warning));
    atomic_store(&g_mp_cur, 1);
    EXPECT("pressure skips lookup", 0, warm_user_pair(list, 1, 0, mesh_normal));
    atomic_store(&g_mp_cur, 0);
    uint64_t prior = g_mtk_built;
    NSString *missing = [list stringByAppendingString:@".miss"];
    pso_key other = mk; other.cfmt[0] = MTLPixelFormatRGBA16Float;
    pso_skey alt; char hex[sizeof alt * 2 + 1];
    pso_skey_from(&other, ms, fs, 0, NULL, &alt); pso_skey_hex(&alt, hex);
    put(missing, [NSString stringWithFormat:@"M\twarm-ts\t%s\n", hex]);
    EXPECT("different pixel format stays cold", 0, warm_user_pair(missing, 1, 0, mesh_normal));
    EXPECT("unindexed variant publishes no pipeline", 0, g_warm_items.count);
    setenv("DM_PSO_MESH_PRIORITY", "1", 1);
    NSData *ordered = [@"M\ta\nR\tx\nM\tb\nM\tc\nM\td\nM\te\nM\tf" dataUsingEncoding:NSUTF8StringEncoding];
    EXPECT("slow first, newest every third, never overlap", 1,
           [warm_user_rows(ordered, @[@"M\ts"], 4, 0, 1) isEqualToData:[@"M\ts\nM\ta\nM\tb\nM\tf\nM\tc\nM\td\nM\te\n" dataUsingEncoding:NSUTF8StringEncoding]]);
    EXPECT("disabled keeps original order", 1, [warm_user_rows(ordered, nil, 4, 0, 0)
           isEqualToData:[@"M\ta\nM\tb\nM\tc\nM\td\nM\te\nM\tf\n" dataUsingEncoding:NSUTF8StringEncoding]]);
    EXPECT("render rows stay separate", 1, [warm_user_rows(ordered, nil, 4, 1, 0)
           isEqualToData:[@"R\tx\n" dataUsingEncoding:NSUTF8StringEncoding]]);
    NSMutableString *many = [NSMutableString string];
    for (int i = 0; i < 301; ++i) [many appendFormat:@"M\t%d\n", i];
    NSString *mixed = [[NSString alloc] initWithData:warm_user_rows([many dataUsingEncoding:NSUTF8StringEncoding], nil, 64, 0, 1) encoding:NSUTF8StringEncoding];
    EXPECT("ring wraps beyond candidate cap", 1, [mixed hasPrefix:@"M\t0\nM\t1\nM\t300\nM\t2\nM\t3\nM\t299\n"] &&
           [mixed containsString:@"M\t285\n"] && ![mixed containsString:@"M\t284\n"]);
    pso_skey exact; pso_skey_from(&mk, ms, fs, 0, NULL, &exact); pso_skey_hex(&exact, hex);
    mesh_priority_note(0, 80000000, "warm-ts", hex);
    mesh_priority_note(1, 33333333, "warm-ts", hex);
    EXPECT("cold compile and fast hit ignored", 0, g_mesh_priority.count);
    mesh_priority_note(1, 154000000, "warm-ts", hex);
    mesh_priority_note(1, 86000000, "next-ts", hex);
    for (int i=0; i<20; ++i) {
        char task[24]; snprintf(task, sizeof task, "unused-%d", i);
        mesh_priority_note(1, 40000000, task, hex);
    }
    mesh_priority_note(1, 40000000, "warm-ts", hex);
    mesh_priority_note(1, 40000000, "warm-ts", hex);
    EXPECT("slowest survives recent overflow and repeated faster hit", 1, [g_mesh_priority.firstObject hasPrefix:@"M\twarm-ts\t"]);
    EXPECT("second peak still sorted", 1, [g_mesh_priority[1] hasPrefix:@"M\tnext-ts\t"]);
    EXPECT("newer breaks ties", 1, [g_mesh_priority[2] hasPrefix:@"M\tunused-19\t"]);
    mesh_priority_note(1, 34000000, "too-cheap", hex);
    EXPECT("smaller hit leaves full list intact", 1, [g_mesh_priority.lastObject hasPrefix:@"M\tunused-6\t"]);
    EXPECT("local history bounded", MESH_PRIORITY_MAX, g_mesh_priority.count);
    put(mesh_priority_path(missing), @"M\tinvalid\tdeadbeef\nR\tbad\n");
    EXPECT("reject malformed or non-mesh records", 0, mesh_priority_read(missing).count);
    mesh_priority_save(missing);
    EXPECT("save retains exact recent rows", MESH_PRIORITY_MAX, mesh_priority_read(missing).count);
    EXPECT("highest cost row wins", 1, [mesh_priority_read(missing).firstObject hasPrefix:@"M\twarm-ts\t"]);
    EXPECT("original file untouched", 1, [[NSString stringWithContentsOfFile:missing encoding:NSUTF8StringEncoding error:nil] hasPrefix:@"M\twarm-ts\t"]);
    EXPECT("pressure wins over slow rows", 0, warm_user_pair(missing, 1, 0, mesh_warning));
    setenv("DM_PSO_MESH_PRIORITY","0",1);
    EXPECT("switch restores original order", 0, warm_user_pair(missing, 1, 0, mesh_normal));
    setenv("DM_PSO_MESH_PRIORITY","1",1);
    // One exact row is also present in the ordinary list. A shared seen
    // set must filter it before the second pass can spend its spare time.
    NSString *exactRow = mesh_priority_read(missing).firstObject;
    NSString *missRow = [NSString stringWithContentsOfFile:missing encoding:NSUTF8StringEncoding error:nil];
    put(missing, [NSString stringWithFormat:@"%@\n%@", exactRow, missRow]);
    warm_user_pass m = {0};
    NSArray<WarmTask *> *tasks = warm_user_begin(&m, missing, 2, mesh_normal, 0);
    EXPECT("one valid priority row", 1, m.priority);
    EXPECT("exact priority hit precedes missing ordinary row", 1, m.slow_hits);
    EXPECT("same row in history and ordinary list acquired once", 1, m.hits);
    EXPECT("both states remain distinct", 2, tasks.count);
    EXPECT("priority task is issued once", 1, g_warm_items.count);
    // Exercise the continuation with a simulated prior hit. Only the miss
    // remains; replaying the first row would publish a second warm item.
    m.tried = 1;
    warm_user_fill(&m, tasks, mesh_normal, 0, 0);
    EXPECT("exhausted time leaves next candidate untouched", 1, m.timed_out && m.tried == 1);
    warm_user_pass pressure = m;
    warm_user_fill(&pressure, tasks, mesh_warning, 0, UINT64_MAX);
    EXPECT("a warning stops resume", 1, pressure.blocked && pressure.tried == 1);
    warm_user_fill(&pressure, tasks, mesh_normal, 0, UINT64_MAX);
    EXPECT("pressure stop sticks through resume", 1, pressure.tried);
    warm_user_pass room = m;
    room.avail += (128ull << 20) + 1;
    warm_user_fill(&room, tasks, mesh_normal, 0, UINT64_MAX);
    EXPECT("original memory budget is retained on resume", 1, room.blocked && room.tried == 1);
    warm_user_fill(&m, tasks, mesh_normal, 0, UINT64_MAX);
    EXPECT("only the missing state remains after continuation", 1, m.tried == 2 && m.hits == 1 && !m.blocked);
    EXPECT("no repeated acquisition on resume", 1, g_warm_items.count);
    g_warm_avail_fn = NULL;
    EXPECT("preload keeps existing cap", 1, atomic_load(&g_warm_capped));
    EXPECT("no live compilation", prior, g_mtk_built);
    EXPECT("preload does not advance progress", 0, atomic_load(&g_warm_done));
    warm_claim();
    EXPECT("submit thread claimed the mesh pipeline", 1, g_pso_mtk.n);
    printf("t_pso_prewarm open-mesh: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}

int main(int argc, char **argv) { @autoreleasepool {
    alarm(240);
    unsetenv("DM_NVN_HILITE"); unsetenv("DM_PSO_RECORD"); unsetenv("DM_PSO_USER"); unsetenv("DM_SAVE"); setenv("DM_NVN_PREDICT", "0", 1);
    if (argc >= 3 && !strcmp(argv[1], "--tool")) {   // DM_PSO_PREBUILD=tool, the flush period as small as a test can make it
        if (getenv("T_PERIOD")) g_arch_period_max = atoi(getenv("T_PERIOD"));
        // T_HARVEST_HOLD=<ms>: the harvest queue (arch_harvest) busy that long, as a slow capture of a compute pipeline the MTLDevice built makes it
        if (getenv("T_HARVEST_HOLD")) { useconds_t us = (useconds_t)atoi(getenv("T_HARVEST_HOLD")) * 1000; dispatch_async(arch_harvest_q(), ^{ usleep(us); }); }
        return mtl_pso_prebuild_tool() == 1 ? 0 : 1;
    }
    if (argc >= 3 && !strcmp(argv[1], "--open")) { mtl_init(); shmap_load(); return open_run(@(argv[2])); }
    if (argc >= 3 && !strcmp(argv[1], "--open-mesh")) { mtl_init(); shmap_load(); return open_mesh_run(@(argv[2])); }
    const uint64_t ms = 1000000ull;
    EXPECT("no extra time without learned hits", 0, warm_mesh_spare(2030*ms, 85*ms, 0));
    EXPECT("learned time is a hard credit ceiling", 50*ms, warm_mesh_spare(2030*ms, 85*ms, 50*ms));
    EXPECT("mesh overrun charged against render slack", 385*ms, warm_mesh_spare(2030*ms, 85*ms, 550*ms));
    EXPECT("never borrow over 400 ms", 400*ms, warm_mesh_spare(2000*ms, 5*ms, 900*ms));
    EXPECT("full render budget prevents more mesh work", 0, warm_mesh_spare(2000*ms, 500*ms, 900*ms));
    EXPECT("mesh overrun drains slack", 0, warm_mesh_spare(2600*ms, 20*ms, 900*ms));
    EXPECT("only an expired first budget qualifies", 0, warm_mesh_spare(1000*ms, 20*ms, 900*ms));
    NSMutableSet<NSData *> *ids = [NSMutableSet set];
    pso_record_index(ids, [@"# ignored\nR\ta\n\nR\ta\nM\tb" dataUsingEncoding:NSUTF8StringEncoding]);
    EXPECT("record index skips comments, blank lines and duplicates", 2, ids.count);
    EXPECT("record index includes the last row without a newline", 1, [ids containsObject:pso_record_id("M\tb", 3)]);
    EXPECT("record index distinguishes row kinds", 0, [ids containsObject:pso_record_id("R\tb", 3)]);
    char tmp[PATH_MAX]; snprintf(tmp, sizeof tmp, "%s/t_pso_prewarm.XXXXXX", getenv("TMPDIR") ?: "/tmp"); if (!mkdtemp(tmp)) abort();
    NSString *root = @(tmp), *msl = [root stringByAppendingFormat:@"/msl/b-%s", DMSH_CHAIN], *tables = [root stringByAppendingPathComponent:@"tables"];
    if (!fixtures(msl, tables)) { printf("t_pso_prewarm: no Metal compiler (xcrun metal), not run\n"); [NSFileManager.defaultManager removeItemAtPath:root error:nil]; return 0; }
    setenv("DM_PSO_ARCHIVE", "off", 1); setenv("DM_MSL_DIR", [root stringByAppendingPathComponent:@"msl"].UTF8String, 1); setenv("DM_NVN_SHMAP", [tables stringByAppendingPathComponent:@"shader_map.tsv"].UTF8String, 1); setenv("DM_PSO_MANIFEST", "off", 1);
    mtl_init(); shmap_load();
    NSString *gpu = g_dev.architecture.name;
    NvShader *vs = shader_load(@"warm-vs", 0, 0), *fs = shader_load(@"warm-fs", 1, 0);
    EXPECT("fixture shaders loaded", 1, vs && fs);
    if (!vs || !fs) return 1;
    // skey -> descriptor: the row a run records (pso_skey_from of the draw's key), parsed as warm_parse does, gives the draw's own descriptor and base key
    for (unsigned off = 0; off < 24; off += 8) {
        pso_key live = key_at(vs, fs, off);
        NSString *row = row_of(&live); NSString *list = [root stringByAppendingPathComponent:@"one.tsv"]; put(list, row);
        long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[list], &lines);
        EXPECT("round trip: one task of one row", 1, tasks.count == 1 && lines == 1 && tasks[0]->kind == 1 && tasks[0]->rs.count == 1);
        if (tasks.count != 1) continue;
        pso_skey sk; [tasks[0]->rs[0] getBytes:&sk length:sizeof sk];
        EXPECT("round trip: shader names", 1, !strcmp(sk.vs, "warm-vs") && !strcmp(sk.fs, "warm-fs"));
        pso_key k = sk.k; k.vs = (__bridge void *)vs; k.fs = (__bridge void *)fs;
        MTLRenderPipelineDescriptor *a = pso_desc(&live, vs, fs, nil, 0), *b = pso_desc(&k, vs, fs, nil, 0);
        MTLVertexAttributeDescriptor *va = b.vertexDescriptor.attributes[0]; MTLVertexBufferLayoutDescriptor *vl = b.vertexDescriptor.layouts[VB_SLOT(0)];
        EXPECT("round trip: vertex format", MTLVertexFormatFloat4, va.format);
        EXPECT("round trip: vertex offset", off, va.offset);
        EXPECT("round trip: buffer slot", VB_SLOT(0), va.bufferIndex);
        EXPECT("round trip: stride", 32, vl.stride);
        pbase_key ka, kb; pbase_key_of(a, 0, &ka); pbase_key_of(b, 0, &kb);
        EXPECT("round trip: the same base key", 0, memcmp(&ka, &kb, sizeof ka));
        MTL4RenderPipelineDescriptor *ma = pso_desc4(a, 1, 0), *mb = pso_desc4(b, 1, 0);
        EXPECT("round trip: a Metal 4 descriptor", 1, ma && mb);
        EXPECT("round trip: the colour state left open", MTLPixelFormatUnspecialized, mb.colorAttachments[0].pixelFormat);
    }
    // sb_checked: eligible c[0] storage shaders default to sb_checked = 0 (fast path, FN_OFF_SB set, matching existing manifests directly).
    // Once sb_live latches, live draws key sb_checked = 1 (omitting FN_OFF_SB), and a manifest row recorded with sb_checked = 1 stays sb_checked = 1 on prewarm.
    // Ineligible shaders (rf.sblen && !rf.sblen_fits, e.g. SBUFU / SBUFQ) keep sb_checked = 0 and sb_note never flips them.
    {
        vs->rf.sblen = 1; vs->rf.sblen_fits = 1;
        pso_key live = key_at(vs, fs, 8);
        EXPECT("sb_checked: eligible pair keys fast path (0)", 0, live.sb_checked);
        EXPECT("sb_checked: fast path sets FN_OFF_SB", FN_OFF_SB, pso_off(&live, fs, 0) & FN_OFF_SB);
        vs->sb_live = 1;
        pso_key checked = key_at(vs, fs, 8);
        EXPECT("sb_checked: after sb_live draw keys checked (1)", 1, checked.sb_checked);
        EXPECT("sb_checked: checked omits FN_OFF_SB", 0, pso_off(&checked, fs, 0) & FN_OFF_SB);
        NSString *list = [root stringByAppendingPathComponent:@"sb.tsv"]; put(list, row_of(&checked));
        long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[list], &lines);
        EXPECT("sb_checked: one task", 1, tasks.count == 1 && tasks[0]->rs.count == 1);
        if (tasks.count == 1) {
            pso_skey sk; [tasks[0]->rs[0] getBytes:&sk length:sizeof sk];
            EXPECT("sb_checked: manifest row preserves sb_checked = 1", 1, sk.k.sb_checked);
            pso_key warm = sk.k; warm.vs = (__bridge void *)vs; warm.fs = (__bridge void *)fs;
            EXPECT("sb_checked: prewarm key matches checked live key", 0, memcmp(&warm, &checked, sizeof warm));
            EXPECT("sb_checked: prewarm omits FN_OFF_SB for checked row", 0, pso_off(&warm, fs, 0) & FN_OFF_SB);
        }
        vs->sb_live = 0;
        // sb_note: eligible fitting binding keeps sb_live = 0; size == 0 or unaligned or room < size latches sb_live = 1.
        // sb_note_addr (SBUFU / SBUFQ): aligned ordinary whole pool stays fast; sparse/virtual (whole_ord == 0), unaligned, or dummy (!hit) latches sb_live = 1.
        nvn_rbind rb = {.kind = NVN_RB_SBUFP, .reg = 0, .sbx = 1};
        nvn_rbind rbq = {.kind = NVN_RB_SBUFQ, .reg = 0, .sbx = 1};
        p_bind_buf fit = {.addr = 0x1000, .size = 64}, unaligned = {.addr = 0x1002, .size = 64};
        g_sb_flip = 0; sb_note(vs, &rb, &fit, 64);
        EXPECT("sb_note: fitting aligned SBUFP stays fast", 0, vs->sb_live | g_sb_flip);
        sb_note(vs, &rb, &unaligned, 64);
        EXPECT("sb_note: unaligned SBUFP latches sb_live", 1, vs->sb_live && g_sb_flip);
        vs->sb_live = 0; g_sb_flip = 0;
        sb_note_addr(vs, &rbq, 0x1000, 1, 1);
        EXPECT("sb_note_addr: aligned ordinary whole pool SBUFQ stays fast", 0, vs->sb_live | g_sb_flip);
        sb_note_addr(vs, &rbq, 0x1000, 1, 0);
        EXPECT("sb_note_addr: virtual/sparse or chunked SBUFQ latches sb_live", 1, vs->sb_live && g_sb_flip);
        vs->sb_live = 0; g_sb_flip = 0;
        sb_note_addr(vs, &rbq, 0x1002, 1, 1);
        EXPECT("sb_note_addr: unaligned SBUFQ latches sb_live", 1, vs->sb_live && g_sb_flip);
        vs->sb_live = 0; g_sb_flip = 0;
        sb_note_addr(vs, &rbq, 0x1000, 0, 1);
        EXPECT("sb_note_addr: dummy SBUFQ latches sb_live", 1, vs->sb_live && g_sb_flip);
        vs->sb_live = 0; vs->rf.sblen_fits = 0; g_sb_flip = 0;
        sb_note(vs, &rb, NULL, 0);
        sb_note_addr(vs, &rbq, 0, 0, 0);
        EXPECT("sb_note: ineligible shader never flips", 0, vs->sb_live | g_sb_flip);
        vs->rf.sblen = 0;
    }
    // the tool: 5 bases with a period of 2 captures
    NSString *bundle = [root stringByAppendingPathComponent:@"bundle"], *work1 = [root stringByAppendingPathComponent:@"work1"];
    NSString *rows = @"";
    const unsigned tool_offs[] = {0, 16, 20, 24, 28};
    for (unsigned i = 0; i < 5; i++) { pso_key k = key_at(vs, fs, tool_offs[i]); rows = [rows stringByAppendingString:row_of(&k)]; }
    put([tables stringByAppendingPathComponent:@"pso_manifest.tsv"], [@"S\twarm-vs\t0\nC\tnot-in-the-map\n" stringByAppendingString:rows]);   // the default list, beside the shader map; S and stale C rows build nothing
    NSDictionary *tool = @{@"DM_PSO_PREBUILD": @"tool", @"DM_PSO_ARCHIVE": work1, @"DM_PSO_PREBUILD_OUT": bundle, @"DM_PSO_MANIFEST": @"", @"T_PERIOD": @"2", @"DM_PSO_BUNDLE": @"off"};
    EXPECT("tool: exit 0", 0, run_self(@[@"--tool", root], tool, [root stringByAppendingPathComponent:@"tool1.log"]));
    NSString *log1 = slurp([root stringByAppendingPathComponent:@"tool1.log"]);
    NSArray<NSString *> *files = mtl4a(bundle);
    EXPECT("tool: 5 bases, 2 to a period: 3 files", 3, files.count);
    for (NSUInteger i = 0; i < files.count; i++) {
        NSString *want = [NSString stringWithFormat:@"%@-prewarm-%02lu.mtl4a", gpu, (unsigned long)i];
        EXPECT("tool: file name", 1, [files[i] isEqualToString:want]);
        EXPECT("tool: file is an archive", 1, arch_file_ok([bundle stringByAppendingPathComponent:files[i]]));
    }
    EXPECT("tool: log names the bases", 1, [log1 containsString:@"5 render pipelines (bases 5 compiled, 0 already archived)"]);
    NSString *stamp = slurp([bundle stringByAppendingPathComponent:@"prewarm.tsv"]);
    EXPECT("tool: stamp, depth near=-w", 1, [stamp containsString:@"depth\tnear=-w\n"] && [stamp containsString:@"files\t3\n"] && [stamp containsString:@"lines\t5\n"]);
    for (NSUInteger i = 0; i < files.count; i++) {   // each period is also a pipelines script, for metal-tt and the other GPUs
        NSData *js = [NSData dataWithContentsOfFile:[bundle stringByAppendingFormat:@"/prewarm-%02lu.mtl4-json", (unsigned long)i]];
        id j = js ? [NSJSONSerialization JSONObjectWithData:js options:0 error:nil] : nil;
        NSArray *libraries = [j isKindOfClass:NSDictionary.class] ? j[@"libraries"] : nil;
        EXPECT("tool: each file has its pipelines script, with its libraries", 1, libraries.count > 0);
    }
    // the tool again on the same work folder: the bases are in its files, nothing is compiled, the output is the same
    EXPECT("tool again: exit 0", 0, run_self(@[@"--tool", root], tool, [root stringByAppendingPathComponent:@"tool1b.log"]));
    NSString *log1b = slurp([root stringByAppendingPathComponent:@"tool1b.log"]);
    EXPECT("tool again: none compiled", 1, [log1b containsString:@"(bases 0 compiled, 5 already archived)"]);
    EXPECT("tool again: same files", 3, mtl4a(bundle).count);
    // the device's own base (offset 4), made by the tool for the zero depth mode into another folder and used as a device archive file
    NSString *devout = [root stringByAppendingPathComponent:@"devout"], *dev = [root stringByAppendingPathComponent:@"dev"], *list2 = [root stringByAppendingPathComponent:@"two.tsv"];
    { pso_key k = key_at(vs, fs, 4); put(list2, row_of(&k)); }
    NSDictionary *tool2 = @{@"DM_PSO_PREBUILD": @"tool", @"DM_PSO_ARCHIVE": [root stringByAppendingPathComponent:@"work2"], @"DM_PSO_PREBUILD_OUT": devout, @"DM_PSO_MANIFEST": list2,
                            @"DM_PSO_PREBUILD_DEPTH": @"zero", @"DM_PSO_BUNDLE": @"off"};
    EXPECT("tool 2: exit 0", 0, run_self(@[@"--tool", root], tool2, [root stringByAppendingPathComponent:@"tool2.log"]));
    EXPECT("tool 2: stamp, depth near=0", 1, [slurp([devout stringByAppendingPathComponent:@"prewarm.tsv"]) containsString:@"depth\tnear=0\n"]);
    NSError *err = nil; [NSFileManager.defaultManager createDirectoryAtPath:dev withIntermediateDirectories:YES attributes:nil error:nil];
    BOOL copied = [NSFileManager.defaultManager copyItemAtPath:[devout stringByAppendingFormat:@"/%@-prewarm-00.mtl4a", gpu] toPath:[dev stringByAppendingPathComponent:@"00000.mtl4a"] error:&err];
    EXPECT("device file copied", 1, copied);
    for (NSUInteger i = 0; i < files.count; i++) {
        NSString *kp = [bundle stringByAppendingPathComponent:[files[i].stringByDeletingPathExtension stringByAppendingString:@".keys"]]; int cx = 0;
        EXPECT("tool: each file has its index, complete", 1, arch_keys_read(kp, &cx).length >= sizeof(uint64_t) && cx);
    }
    EXPECT("tool: the last file's index removed for the open", 1, unlink([bundle stringByAppendingFormat:@"/%@-prewarm-02.keys", gpu].fileSystemRepresentation) == 0);
    put([bundle stringByAppendingFormat:@"/%@-prewarm-09.mtl4a", gpu], @"not an archive");   // Metal crashes on such a file: never handed to it
    // the bundle form without a work folder: a failure, not an empty success
    EXPECT("bundle form without a work folder: fails", 1, run_self(@[@"--tool", root], @{@"DM_PSO_PREBUILD": @"tool", @"DM_PSO_ARCHIVE": @"off", @"DM_PSO_PREBUILD_OUT": [root stringByAppendingPathComponent:@"out3"], @"DM_PSO_MANIFEST": @"", @"DM_PSO_BUNDLE": @"off"}, [root stringByAppendingPathComponent:@"tool3.log"]));
    // the device form (the NSP script's --platform mac, regress.py): the lists' bases go into the device's archive, with no pipelines script and no files for an app
    NSString *devarch = [root stringByAppendingPathComponent:@"devarch"];
    EXPECT("device form: exit 0", 0, run_self(@[@"--tool", root], @{@"DM_PSO_PREBUILD": @"tool", @"DM_PSO_ARCHIVE": devarch, @"DM_PSO_PREBUILD_OUT": @"", @"DM_PSO_MANIFEST": @"", @"DM_PSO_BUNDLE": @"off"}, [root stringByAppendingPathComponent:@"tool4.log"]));
    EXPECT("device form: the 5 bases compiled into the device's archive", 1, [slurp([root stringByAppendingPathComponent:@"tool4.log"]) containsString:@"(bases 5 compiled, 0 already archived)"] && mtl4a(devarch).count > 0);
    EXPECT("device form: no pipelines script", 0, [[NSFileManager.defaultManager contentsOfDirectoryAtPath:devarch error:nil] filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4-json'"]].count);
    // DM_PSO_MANIFEST=off: the lists are left to the first start
    NSString *nowarm = [root stringByAppendingPathComponent:@"nowarm"];
    EXPECT("manifest off: exit 0", 0, run_self(@[@"--tool", root], @{@"DM_PSO_PREBUILD": @"tool", @"DM_PSO_ARCHIVE": nowarm, @"DM_PSO_PREBUILD_OUT": @"", @"DM_PSO_MANIFEST": @"off", @"DM_PSO_BUNDLE": @"off"}, [root stringByAppendingPathComponent:@"tool5.log"]));
    EXPECT("manifest off: nothing built", 1, ![slurp([root stringByAppendingPathComponent:@"tool5.log"]) containsString:@"prewarm lines"] && mtl4a(nowarm).count == 0);
    // a compute row: the MTLDevice builds it, the harvest queue captures it in the background; the bundle waits for that capture (a slow one was left out, and written
    // at exit, where Metal's pipelines-script serializer met a finalized C library and the tool crashed)
    NSString *out6 = [root stringByAppendingPathComponent:@"out6"], *list6 = [root stringByAppendingPathComponent:@"six.tsv"], *log6p = [root stringByAppendingPathComponent:@"tool6.log"];
    put(list6, @"C\twarm-cs\n");
    EXPECT("compute row: exit 0", 0, run_self(@[@"--tool", root], @{@"DM_PSO_PREBUILD": @"tool", @"DM_PSO_ARCHIVE": [root stringByAppendingPathComponent:@"work6"], @"DM_PSO_PREBUILD_OUT": out6,
                                                                      @"DM_PSO_MANIFEST": list6, @"DM_PSO_BUNDLE": @"off", @"T_HARVEST_HOLD": @"500"}, log6p));
    NSString *log6 = slurp(log6p); NSRange cap = [log6 rangeOfString:@"and 1 compute pipelines written"], out = [log6 rangeOfString:@"for the app to bundle"];
    EXPECT("compute row: captured before the bundle is made", 1, cap.location != NSNotFound && out.location != NSNotFound && cap.location < out.location);
    EXPECT("compute row: its file in the bundle", 1, mtl4a(out6).count);
    EXPECT("compute row: the stamp counts it", 1, [slurp([out6 stringByAppendingPathComponent:@"prewarm.tsv"]) containsString:@"files\t1\n"]);
    EXPECT("compute row: nothing written at exit", 0, [log6 containsString:@"pipeline archive at exit"]);
    // the app's side
    NSDictionary *app = @{@"DM_PSO_BUNDLE": bundle, @"DM_PSO_ARCHIVE": dev, @"DM_PSO_MANIFEST": @"off", @"DM_PSO_PREBUILD": @"0", @"MTL_DEBUG_LAYER": @"1"};
    int r = run_self(@[@"--open", root], app, [root stringByAppendingPathComponent:@"open.log"]);
    NSString *olog = slurp([root stringByAppendingPathComponent:@"open.log"]);
    EXPECT("open: exit 0", 0, r);
    if (r) fprintf(stderr, "%s\n", olog.UTF8String);
    EXPECT("open: log, prewarm files", 1, [olog containsString:@"prewarm archive bundled with the app: 3 of 4 files, 2 with an index of 4 bases"] && [olog containsString:@"[RED] prewarm archive bundled with the app"]);
    // DM_PSO_PREBUILD=export: direct descriptor export (no MTL4Compiler compiles) -> metal-tt -> open_run finds every base via its exported arch_key
    NSString *expdir = [root stringByAppendingPathComponent:@"export"], *explogp = [root stringByAppendingPathComponent:@"export.log"];
    NSDictionary *expenv = @{@"DM_PSO_PREBUILD": @"export", @"DM_PSO_PREBUILD_OUT": expdir, @"DM_PSO_MANIFEST": @""};
    EXPECT("export: exit 0", 0, run_self(@[@"--tool", root], expenv, explogp));
    NSString *explog = slurp(explogp);
    EXPECT("export: log names exported pipelines", 1, [explog containsString:@"exported 5 unique pipelines from 5 prewarm lines"]);
    NSData *expdata = [NSData dataWithContentsOfFile:[expdir stringByAppendingPathComponent:@"prewarm_export.json"]];
    NSDictionary *expdoc = expdata ? [NSJSONSerialization JSONObjectWithData:expdata options:0 error:nil] : nil;
    NSArray *exppipes = [expdoc[@"pipelines"] isKindOfClass:NSArray.class] ? expdoc[@"pipelines"] : nil;
    EXPECT("export: valid json with 5 pipelines", 5, exppipes.count);
    EXPECT("export: stamp has pipelines 5", 1, [slurp([expdir stringByAppendingPathComponent:@"prewarm.tsv"]) containsString:@"pipelines\t5\n"]);
    // Compile the exported descriptors with real metal-tt via pso_offline.prewarm_compile, then open and look up every base with Metal 4
    NSString *exp_bundle = [root stringByAppendingPathComponent:@"exp_bundle"], *exp_work = [root stringByAppendingPathComponent:@"exp_work"];
    NSString *dev2 = [root stringByAppendingPathComponent:@"dev2"];
    [NSFileManager.defaultManager createDirectoryAtPath:exp_bundle withIntermediateDirectories:YES attributes:nil error:nil];
    [NSFileManager.defaultManager createDirectoryAtPath:dev2 withIntermediateDirectories:YES attributes:nil error:nil];
    BOOL copied2 = [NSFileManager.defaultManager copyItemAtPath:[devout stringByAppendingFormat:@"/%@-prewarm-00.mtl4a", gpu] toPath:[dev2 stringByAppendingPathComponent:@"00000.mtl4a"] error:nil];
    EXPECT("export device file copied", 1, copied2);
    NSString *pycode = @"import os, sys; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(sys.argv[6])), '../tools')); import pso_offline as po; "
                       "osmin = po.os_min_default('macos'); tv = po.tool_version('macos'); "
                       "po.prewarm_compile(sys.argv[1], sys.argv[2], [sys.argv[3]], 'macos', osmin, tv, sys.argv[4], sys.argv[5], 2)";
    NSTask *pt = [NSTask new]; pt.executableURL = [NSURL fileURLWithPath:@"/usr/bin/env"];
    pt.arguments = @[@"python3", @"-c", pycode, expdir, exp_bundle, gpu, exp_work, msl, NSProcessInfo.processInfo.arguments[0]];
    NSString *ptlogp = [root stringByAppendingPathComponent:@"exp_tt.log"];
    [NSFileManager.defaultManager createFileAtPath:ptlogp contents:nil attributes:nil];
    NSFileHandle *pth = [NSFileHandle fileHandleForWritingAtPath:ptlogp]; pt.standardOutput = pth; pt.standardError = pth;
    if ([pt launchAndReturnError:nil]) {
        [pt waitUntilExit];
        if (pt.terminationStatus == 0) {
            EXPECT("export -> metal-tt: 3 archive files", 3, mtl4a(exp_bundle).count);
            EXPECT("export -> metal-tt: drop last index for open_run parity", 1, unlink([exp_bundle stringByAppendingFormat:@"/%@-prewarm-02.keys", gpu].fileSystemRepresentation) == 0);
            put([exp_bundle stringByAppendingFormat:@"/%@-prewarm-09.mtl4a", gpu], @"not an archive");
            NSDictionary *exp_app = @{@"DM_PSO_BUNDLE": exp_bundle, @"DM_PSO_ARCHIVE": dev2, @"DM_PSO_MANIFEST": @"off", @"DM_PSO_PREBUILD": @"0", @"MTL_DEBUG_LAYER": @"1"};
            int er = run_self(@[@"--open", root], exp_app, [root stringByAppendingPathComponent:@"exp_open.log"]);
            NSString *eolog = slurp([root stringByAppendingPathComponent:@"exp_open.log"]);
            EXPECT("export -> metal-tt -> open: exit 0", 0, er);
            if (er) fprintf(stderr, "%s\n", eolog.UTF8String);
            EXPECT("export -> metal-tt -> open: all 5 bases served", 1, [eolog containsString:@"prewarm archive bundled with the app: 3 of 4 files, 2 with an index of 4 bases"]);
        } else {
            fprintf(stderr, "export -> metal-tt failed (%d): %s\n", pt.terminationStatus, slurp(ptlogp).UTF8String);
            EXPECT("export -> metal-tt: exit 0", 0, pt.terminationStatus);
        }
    }
    // Also verify exporting a mesh pipeline (M row) + specialized fragment function -> real metal-tt -> mtk_build archive hit
    NSString *m_list = [root stringByAppendingPathComponent:@"mesh.tsv"], *m_exp = [root stringByAppendingPathComponent:@"mesh_export"], *m_bundle = [root stringByAppendingPathComponent:@"mesh_bundle"], *m_work = [root stringByAppendingPathComponent:@"mesh_work"];
    {
        NvShader *ms_sh = [NvShader new], *fs_sh = [NvShader new]; strcpy(ms_sh->key, "warm-ms"); ms_sh->stage = 4; strcpy(fs_sh->key, "warm-fs"); fs_sh->stage = 1;
        state_reset(); uint32_t cfmt[8] = {MTLPixelFormatRGBA8Unorm}; pso_key mk; memset(&mk, 0, sizeof mk); mk.cfmt[0] = cfmt[0]; mk.samples = 1; mk.chmask = 0xf;
        pso_skey msk; char mhex[sizeof msk * 2 + 1]; pso_skey_from(&mk, ms_sh, fs_sh, 0, NULL, &msk); pso_skey_hex(&msk, mhex);
        put(m_list, [NSString stringWithFormat:@"M\twarm-ts\t%s\n", mhex]);
    }
    EXPECT("export mesh: exit 0", 0, run_self(@[@"--tool", root], @{@"DM_PSO_PREBUILD": @"export", @"DM_PSO_PREBUILD_OUT": m_exp, @"DM_PSO_MANIFEST": m_list}, [root stringByAppendingPathComponent:@"mesh_export.log"]));
    NSData *mdata = [NSData dataWithContentsOfFile:[m_exp stringByAppendingPathComponent:@"prewarm_export.json"]];
    NSDictionary *mdoc = mdata ? [NSJSONSerialization JSONObjectWithData:mdata options:0 error:nil] : nil;
    NSArray *mpipes = [mdoc[@"pipelines"] isKindOfClass:NSArray.class] ? mdoc[@"pipelines"] : nil;
    NSDictionary *mfds = [mdoc[@"function_descriptors"] isKindOfClass:NSDictionary.class] ? mdoc[@"function_descriptors"] : nil;
    NSArray *mspecs = [mfds[@"specialized_function_descriptors"] isKindOfClass:NSArray.class] ? mfds[@"specialized_function_descriptors"] : nil;
    EXPECT("export mesh: 1 pipeline with specialized fragment", 1, mpipes.count == 1 && mspecs.count == 1);
    [NSFileManager.defaultManager createDirectoryAtPath:m_bundle withIntermediateDirectories:YES attributes:nil error:nil];
    NSTask *mpt = [NSTask new]; mpt.executableURL = [NSURL fileURLWithPath:@"/usr/bin/env"];
    mpt.arguments = @[@"python3", @"-c", pycode, m_exp, m_bundle, gpu, m_work, msl, NSProcessInfo.processInfo.arguments[0]];
    NSString *mptlogp = [root stringByAppendingPathComponent:@"mesh_tt.log"];
    [NSFileManager.defaultManager createFileAtPath:mptlogp contents:nil attributes:nil];
    NSFileHandle *mpth = [NSFileHandle fileHandleForWritingAtPath:mptlogp]; mpt.standardOutput = mpth; mpt.standardError = mpth;
    if ([mpt launchAndReturnError:nil]) {
        [mpt waitUntilExit];
        EXPECT("export mesh -> metal-tt: exit 0", 0, mpt.terminationStatus);
        if (mpt.terminationStatus) fprintf(stderr, "export mesh -> metal-tt failed: %s\n", slurp(mptlogp).UTF8String);
        NSString *mkeys = [m_bundle stringByAppendingFormat:@"/%@-prewarm-00.keys", gpu];
        EXPECT("export mesh -> metal-tt: 1 archive and 1 keys file", 1, mtl4a(m_bundle).count == 1 && [NSFileManager.defaultManager fileExistsAtPath:mkeys]);
        NSDictionary *m_app = @{@"DM_PSO_BUNDLE": m_bundle, @"DM_PSO_ARCHIVE": @"off", @"DM_PSO_MANIFEST": @"off", @"DM_PSO_PREBUILD": @"0", @"MTL_DEBUG_LAYER": @"1"};
        int mr = run_self(@[@"--open-mesh", m_list], m_app, [root stringByAppendingPathComponent:@"mesh_open.log"]);
        EXPECT("export mesh -> metal-tt -> open: exit 0", 0, mr);
        if (mr) fprintf(stderr, "%s\n", slurp([root stringByAppendingPathComponent:@"mesh_open.log"]).UTF8String);
    }
    [NSFileManager.defaultManager removeItemAtPath:root error:nil];
    printf("t_pso_prewarm: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
