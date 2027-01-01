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
        "}\n"
        // the storage case (sb_run): one bounded storage slot in each stage, its length test under dm_sb_fits as dmsh_rewrite.py sb_fits writes it. Each stage passes on or writes a colour
        "constant uint dm_sb_fits [[function_constant(223)]];\n"
        "constant uint sb_mask = is_function_constant_defined(dm_sb_fits) ? dm_sb_fits : 0u;\n"
        "struct SbLen { uint4 row[1]; };\n"
        "struct SbArgs { device uint *s0 [[id(0)]]; constant SbLen *c27 [[id(1)]]; };\n"
        "static bool sb_in(constant SbArgs &a) { return (sb_mask & 1u) != 0u || a.c27->row[0].x < a.c27->row[0].y; }\n"
        "static float4 sb_corner(uint i) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        "struct SbOut { float4 p [[position]]; float v; };\n"
        "vertex SbOut sbvs(uint i [[vertex_id]], constant SbArgs &a [[buffer(0)]]) { return SbOut{sb_corner(i), sb_in(a) ? float(a.s0[0]) / 255.0 : 0.0}; }\n"
        "fragment float4 sbfs(SbOut in [[stage_in]], constant SbArgs &a [[buffer(0)]]) { return float4(in.v, sb_in(a) ? float(a.s0[0]) / 255.0 : 0.0, 0, 1); }\n"
        "struct SbBlock { uint first; };\n"
        "[[object]] void sbos(object_data SbBlock &b [[payload]], mesh_grid_properties grid) { b.first = 0; grid.set_threadgroups_per_grid(uint3(1, 1, 1)); }\n"
        "[[mesh]] void sbms(metal::mesh<SbOut, void, 3, 1, topology::triangle> m, constant SbArgs &a [[buffer(0)]], uint t [[thread_index_in_threadgroup]]) {\n"
        "    if (t) return; if (sb_in(a)) a.s0[0] = 77u;\n"
        "    for (uint i = 0; i < 3; i++) { m.set_vertex(i, SbOut{sb_corner(i), 0.2}); m.set_index(i, i); } m.set_primitive_count(1); }\n";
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
    for (NSString *dst in @[@"warm-fs.metallib", @"warm-cs.metallib", @"warm-ts.metallib", @"warm-ms.metallib", @"sb-vs.metallib", @"sb-fs.metallib", @"sb-ms.metallib"])
        if (![fm copyItemAtPath:[msl stringByAppendingPathComponent:@"warm-vs.metallib"] toPath:[msl stringByAppendingPathComponent:dst] error:nil]) return 0;
    [fm removeItemAtPath:[msl stringByAppendingPathComponent:@"warm-vs.metal"] error:nil];
    put([msl stringByAppendingPathComponent:@"warm-vs.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"vs\", \"entry_z\": \"vs\", \"bindings\": [], \"vertex_inputs\": [{\"location\": 0, \"msl_type\": \"float4\"}]}", DMSH_CHAIN]);
    put([msl stringByAppendingPathComponent:@"warm-fs.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"fs\", \"bindings\": [], \"vertex_inputs\": []}", DMSH_CHAIN]);
    put([msl stringByAppendingPathComponent:@"warm-cs.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"cs\", \"bindings\": []}", DMSH_CHAIN]);
    put([msl stringByAppendingPathComponent:@"warm-ts.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"ts\", \"bindings\": [], \"mesh_stage\": {\"kind\": \"ts\", \"threads\": 32, \"payload\": 16}}", DMSH_CHAIN]);
    put([msl stringByAppendingPathComponent:@"warm-ms.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"entry\": \"ms\", \"bindings\": [], \"mesh_stage\": {\"kind\": \"ms\", \"threads\": 32, \"task\": true}}", DMSH_CHAIN]);
    for (NSArray<NSString *> *e in @[@[@"sb-vs", @"\"entry\": \"sbvs\", \"entry_z\": \"sbvs\", \"vertex_inputs\": []"], @[@"sb-fs", @"\"entry\": \"sbfs\", \"vertex_inputs\": []"],
                                      @[@"sb-ms", @"\"entry\": \"sbms\", \"entry_object\": \"sbos\", \"mesh_stage\": {\"kind\": \"ms\", \"threads\": 32}"]])
        put([msl stringByAppendingPathComponent:[e[0] stringByAppendingString:@".json"]], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", %@, \"bindings\": ["
            "{\"kind\": \"%s\", \"reg\": 0, \"arg_id\": 0, \"rw\": %@, \"sbx\": 0, \"msl_name\": \"s0\"}, {\"kind\": \"%s\", \"arg_id\": 1, \"msl_name\": \"c27\"}]}",
            DMSH_CHAIN, e[1], DMSH_KIND_SBUF, [e[0] isEqualToString:@"sb-ms"] ? @"true" : @"false", DMSH_KIND_SBLEN]);
    put([tables stringByAppendingPathComponent:@"shader_map.tsv"], @"package\tindex\tstage\tdm_ctl_sha16\tsource\np.bin\t0\tvertex\twarm-vs\tx\np.bin\t1\tpixel\twarm-fs\tx\np.bin\t2\tcompute\twarm-cs\tx\np.bin\t3\ttask\twarm-ts\tx\np.bin\t4\tmesh\twarm-ms\tx\n"
        "p.bin\t5\tvertex\tsb-vs\tx\np.bin\t6\tpixel\tsb-fs\tx\np.bin\t7\tmesh\tsb-ms\tx\n");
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
// The rows with sb_checked = 1, as hosts from before this byte was always 0 wrote them
static NSString *sb_rows_1(NSString *rows) {
    NSMutableArray<NSString *> *out = [NSMutableArray array]; size_t at = 2 * (offsetof(pso_skey, k) + offsetof(pso_key, sb_checked)), n = 2 * sizeof(pso_skey);
    for (NSString *l in [rows componentsSeparatedByString:@"\n"]) [out addObject:l.length < n ? l : [l stringByReplacingCharactersInRange:NSMakeRange(l.length - n + at, 2) withString:@"01"]];
    return [out componentsJoinedByString:@"\n"];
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
    unsigned offs[] = {0, 4, 8, 16, 20, 24, 28}; int named_n = 0;
    for (unsigned o = 0; o < sizeof offs / sizeof offs[0]; o++) {
        pso_key k = key_at(vs, fs, offs[o]); MTLRenderPipelineDescriptor *d = desc_of(&k, vs, fs); MTL4RenderPipelineDescriptor *b = pso_desc4(d, !pso_whole_direct(d), !k.border);
        for (id<MTL4Archive> a in g_prewarm_open) if ([a newRenderPipelineStateWithDescriptor:b error:nil]) in_bundle[offs[o]]++;
        for (NSUInteger i = g_arch4.count - 1; i < g_arch4.count; i++) if ([g_arch4[i] newRenderPipelineStateWithDescriptor:b error:nil]) in_device[offs[o]]++;
        uint64_t key = arch_key(b); id<MTL4Archive> named = key ? (__bridge id<MTL4Archive>)nvn_hm_get(&g_arch_ix, &key) : nil;
        int bundled = offs[o] != 4 && offs[o] != 8;   // 5 bases in files of 2, 2 and 1: the index names 4 of them, the file without one holds the fifth
        if (named) { named_n++; EXPECT("open: the index names a prewarm file that holds the base", 1, [named newRenderPipelineStateWithDescriptor:b error:nil] != nil && [g_prewarm_open containsObject:named] && named != g_prewarm_open[2]); }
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
    (void)root;
    printf("t_pso_prewarm open: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}

static int open_mesh_run(void) {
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
    printf("t_pso_prewarm open-mesh: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}

// --sb <folder> <start>: a game's start with its pso_user.tsv in <folder>. The first submission runs the lists' prewarm (warm_start), then two draws, each with one storage slot of its pair
// that does not fit: a vertex shader's buffer larger than its pool, and a mesh shader's slot with nothing bound, whose store the length test must drop. The pixel shader's slot fits
static int sb_run(NSString *dir, const char *start) {
    setenv("DM_PSO_USER", [dir stringByAppendingPathComponent:@"pso_user.tsv"].UTF8String, 1); setenv("DM_PSO_PREPARE", "1", 1);
    mtl_init(); shmap_load();
    uint8_t *mem; if (posix_memalign((void **)&mem, (size_t)getpagesize(), 65536)) abort();
    memset(mem, 0, 65536); mtl_pool_add(mem, 65536);
    uint32_t *a = (uint32_t *)(void *)(mem + 32768), *b = (uint32_t *)(void *)(mem + 36864); a[0] = 200; b[0] = 100;
    tex_t rt = {.magic = MAGIC('T','E','X',0), .serial = 9100};
    rt.d.width = rt.d.height = 8; rt.d.depth = rt.d.samples = rt.d.levels = 1; rt.d.target = NVN_TEXTURE_TARGET_2D; rt.d.format = NVN_FORMAT_RGBA8;
    mtl_sub_begin();
    printf("%s: the prewarm compiled %llu pipelines and found %llu in the archive\n", start, (unsigned long long)atomic_load(&g_warm_compiled), (unsigned long long)atomic_load(&g_warm_arch_hits));
    if (!strcmp(start, "archived")) EXPECT("sb: a start whose archive holds what the draws used compiles nothing", 0, atomic_load(&g_warm_compiled));
    NvShader *fs = shader_get(@"sb-fs", 1); static prog_t cp[2];
    for (int mesh = 0; mesh < 2; mesh++) {
        NvProg *pr = [NvProg new]; pr->sh[mesh ? 4 : 0] = shader_get(mesh ? @"sb-ms" : @"sb-vs", mesh ? 4 : 0); pr->sh[1] = fs;
        int loaded = fs && pr->sh[mesh ? 4 : 0] && fs->rf.sblen_fits && pr->sh[mesh ? 4 : 0]->rf.sblen_fits;
        EXPECT("sb: shaders loaded, their slots under dm_sb_fits", 1, loaded);
        if (!loaded) return 1;
        cp[mesh] = (prog_t){.magic = MAGIC('P','R','O','G'), .serial = 9101 + (uint64_t)mesh}; serial_put(cp[mesh].serial, pr);
        size_t used = 0;
        #define EMIT(OP, X) do { size_t z = (8 + sizeof(X) + 7) & ~7ull; op_hdr h = {OP, (uint32_t)z}; memcpy(mem + used, &h, 8); memcpy(mem + used + 8, &(X), sizeof(X)); used += z; } while (0)
        p_set_rt sr = {.n = 1}; sr.color[0] = &rt; EMIT(OP_SET_RT, sr);
        p_viewports vp = {.n = 1}; vp.v[0][2] = vp.v[0][3] = 8; EMIT(OP_VIEWPORTS, vp);
        p_scissor all = {0, 0, 8, 8}; EMIT(OP_SCISSOR, all);
        p_clear_color cc = {.index = 0, .mask = 15, .rgba = {0, 0, 1, 1}}; EMIT(OP_CLEAR_COLOR, cc);
        p_bind_program bp = {&cp[mesh], mesh ? 0x12 : 3}; EMIT(OP_BIND_PROGRAM, bp);
        p_bind_buf big = {.stage = 0, .index = 0, .addr = (uint64_t)a, .size = 131072}, fit = {.stage = 1, .index = 0, .addr = (uint64_t)b, .size = 16};
        if (!mesh) EMIT(OP_BIND_SSBO, big);
        EMIT(OP_BIND_SSBO, fit);
        p_draw d = {.prim = mesh ? DM_PRIM_MESH_TASKS : 4, .count = mesh ? 1 : 3, .instances = 1}; EMIT(OP_DRAW, d);
        #undef EMIT
        op_hdr end = {OP_END, 8}; memcpy(mem + used, &end, 8);
        if (mesh) mtl_sub_begin();
        state_reset(); memset(&R, 0, sizeof R); mtl_exec(mem);
        id<MTLBuffer> out = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared]; if (!out) abort(); res_add(out);
        [blit() copyFromTexture:tex_mtl(&rt) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(8, 8, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
        EXPECT("sb: the draw ran", 1, mtl_wait(mtl_sub_commit(), 20000000000ull) && !mtl_last_commit_error());
        const uint8_t *px = (const uint8_t *)out.contents + 4 * 32 + 16;
        EXPECT("sb: one slot of the pair does not fit", 1, !atomic_load(&fs->sb_live) && atomic_load(&pr->sh[mesh ? 4 : 0]->sb_live) == 1);
        if (!mesh) EXPECT("sb: the vertex shader's storage read, whose slot does not fit", 200, px[0]);
        else EXPECT("sb: the mesh shader's store to an empty slot is dropped, so other empty slots still read 0", 0, *(const uint32_t *)dummy_buf().contents);
        EXPECT(mesh ? "sb: the pixel shader's storage read, whose slot fits, in a mesh draw" : "sb: the pixel shader's storage read, whose slot fits", 100, px[1]);
        res_remove(out);
    }
    printf("t_pso_prewarm sb, %s: %d checks, %d failed\n", start, checks, failed);
    fflush(stdout); exit(failed != 0);   // atexit writes the archive, as a game's end does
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
    if (argc >= 2 && !strcmp(argv[1], "--open-mesh")) { mtl_init(); shmap_load(); return open_mesh_run(); }
    if (argc >= 4 && !strcmp(argv[1], "--sb")) return sb_run(@(argv[2]), argv[3]);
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
    // sb_checked counts, in a run, the storage slots of the pair that do not fit; which slots, and in which stage, only the live shaders know (sb_live). So a row says 0 whatever the
    // draw's count was, a row from an older host that says 1 reads as 0, and the prewarm builds the key the pair's first draw asks for.
    {
        vs->rf.sblen = 1; vs->rf.sblen_fits = 1;
        pso_key live = key_at(vs, fs, 8);
        EXPECT("sb_checked: eligible pair keys fast path (0)", 0, live.sb_checked);
        EXPECT("sb_checked: fast path sets FN_OFF_SB", FN_OFF_SB, pso_off(&live, fs, 0) & FN_OFF_SB);
        vs->sb_live = 1;
        pso_key checked = key_at(vs, fs, 8);
        EXPECT("sb_checked: after sb_live draw keys checked (1)", 1, checked.sb_checked);
        EXPECT("sb_checked: checked omits FN_OFF_SB", 0, pso_off(&checked, fs, 0) & FN_OFF_SB);
        pso_key all = checked; all.sb_checked = 255;   // DM_NVN_SB_FITS=0
        EXPECT("sb_checked: the row of a draw is the same whatever its count", 1, [row_of(&live) isEqualToString:row_of(&checked)] && [row_of(&live) isEqualToString:row_of(&all)]);
        NSString *list = [root stringByAppendingPathComponent:@"sb.tsv"]; put(list, [row_of(&live) stringByAppendingString:sb_rows_1(row_of(&live))]);
        long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[list], &lines);
        EXPECT("sb_checked: a row and its older form with 1 are one task of one row", 1, tasks.count == 1 && tasks[0]->rs.count == 1);
        if (tasks.count == 1) {
            pso_skey sk; [tasks[0]->rs[0] getBytes:&sk length:sizeof sk];
            pso_key warm = sk.k; warm.vs = (__bridge void *)vs; warm.fs = (__bridge void *)fs;
            EXPECT("sb_checked: prewarm key matches the pair's first draw", 0, memcmp(&warm, &live, sizeof warm));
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
    // Starts of a game with one pso_user.tsv each (sb_run): what the first start recorded, or an older host's rows, must not change what the next one draws
    {
        struct { const char *name; NSDictionary *env; int old_rows, off_first; } sb[] = {
            {"MTLDevice pipelines", @{@"DM_PSO_MTL4": @"0", @"DM_PSO_ARCHIVE": @""}, 0, 0}, {"MTLDevice pipelines, an older host's rows", @{@"DM_PSO_MTL4": @"0", @"DM_PSO_ARCHIVE": @""}, 1, 0},
            {"MTLDevice pipelines, DM_NVN_SB_FITS=0 at the first start", @{@"DM_PSO_MTL4": @"0", @"DM_PSO_ARCHIVE": @""}, 0, 1},
            {"no archive", @{@"DM_PSO_ARCHIVE": @"off"}, 0, 0}, {"Metal 4 pipelines and an archive", @{@"DM_PSO_ARCHIVE": @""}, 0, 0}};
        for (unsigned i = 0; i < sizeof sb / sizeof sb[0]; i++) {
            NSString *dir = [root stringByAppendingFormat:@"/sb%u", i], *user = [dir stringByAppendingPathComponent:@"pso_user.tsv"]; put(user, @"");
            for (int start = 0; start < 2; start++) {
                NSMutableDictionary *env = [@{@"DM_PSO_MANIFEST": @"", @"DM_PSO_PREBUILD": @"0", @"DM_PSO_BUNDLE": @"off"} mutableCopy]; [env addEntriesFromDictionary:sb[i].env];
                if (sb[i].off_first && !start) env[@"DM_NVN_SB_FITS"] = @"0";
                if (sb[i].old_rows && start) put(user, sb_rows_1(slurp(user)));
                NSString *log = [dir stringByAppendingFormat:@"/%d.log", start];
                int r = run_self(@[@"--sb", dir, !start ? @"first" : i == 4 ? @"archived" : @"second"], env, log);
                if (r) fprintf(stderr, "%s, %s start:\n", sb[i].name, start ? "second" : "first");
                if (r || getenv("T_SB_LOG")) for (NSString *l in [slurp(log) componentsSeparatedByString:@"\n"]) if (![l hasPrefix:@"[dm]"] || getenv("T_SB_LOG")) fprintf(stderr, "  %s\n", l.UTF8String);
                EXPECT("sb: the start draws right", 0, r);
            }
        }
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
        int mr = run_self(@[@"--open-mesh"], m_app, [root stringByAppendingPathComponent:@"mesh_open.log"]);
        EXPECT("export mesh -> metal-tt -> open: exit 0", 0, mr);
        if (mr) fprintf(stderr, "%s\n", slurp([root stringByAppendingPathComponent:@"mesh_open.log"]).UTF8String);
    }
    [NSFileManager.defaultManager removeItemAtPath:root error:nil];
    printf("t_pso_prewarm: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
