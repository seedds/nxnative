// Exercise real manifest loading, shader loading, pipeline builds, cache claims and GPU draws.
// Synthetic shaders need no game files; old rows differ in unused state, while live changes and logical target 7 in a merged pass must remain distinct.
#define FRONT_PROGRESS_DEFINED
#include "../nvn/nvn_mtl.m"

typedef struct {
    int show_calls, hide_calls, out_of_bounds, monotonic_bad, show_after_hide, total_bad;
    long expected_total, last_done, hide_done, hide_total;
} prog_rec_t;
static os_unfair_lock g_test_prog_lock = OS_UNFAIR_LOCK_INIT;
static prog_rec_t g_test_prog;
static void test_prog_reset(long expected_total) {
    os_unfair_lock_lock(&g_test_prog_lock);
    memset(&g_test_prog, 0, sizeof g_test_prog);
    g_test_prog.expected_total = expected_total;
    g_test_prog.last_done = -1;
    os_unfair_lock_unlock(&g_test_prog_lock);
}
void front_progress(const char *title, long done, long total) {
    os_unfair_lock_lock(&g_test_prog_lock);
    if (g_test_prog.expected_total > 0) {
        if (total != g_test_prog.expected_total) g_test_prog.total_bad++;
        if (done < 0 || done > total) g_test_prog.out_of_bounds++;
        if (title) {
            if (g_test_prog.hide_calls > 0) g_test_prog.show_after_hide++;
            if (g_test_prog.last_done >= 0 && done < g_test_prog.last_done) g_test_prog.monotonic_bad++;
            g_test_prog.last_done = done;
            g_test_prog.show_calls++;
        } else {
            g_test_prog.hide_calls++;
            g_test_prog.hide_done = done;
            g_test_prog.hide_total = total;
        }
    }
    os_unfair_lock_unlock(&g_test_prog_lock);
}

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define EXPECT(name, want, got) do { uint64_t w_ = (want), g_ = (got); checks++; \
    if (w_ != g_) { fprintf(stderr, "%s: expected %llu, got %llu\n", name, (unsigned long long)w_, (unsigned long long)g_); failed++; } } while (0)

static int fixtures(NSString *dir) {
    NSString *source = @"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 vs(uint id [[vertex_id]]) { float2 uv = float2((id << 1) & 2, id & 2); return float4(uv * 2 - 1, 0, 1); }\n"
        "fragment float4 fs() { return float4(0.5, 0.25, 1, 0.5); }\n"
        "struct MeshVertex { float4 position [[position]]; };\n"
        "using Triangle = mesh<MeshVertex, void, 3, 1, topology::triangle>;\n"
        // a mesh shader with no task has an object function of its own that launches its blocks (dmsh_meshstage.py main0_o)
        "struct Block { uint first; };\n"
        "[[object]] void ms_o(object_data Block &b [[payload]], mesh_grid_properties g) { b.first = 0; g.set_threadgroups_per_grid(uint3(1, 1, 1)); }\n"
        "[[mesh]] void ms(Triangle out, const object_data Block &b [[payload]]) {\n"
        "  out.set_primitive_count(1);\n"
        "  out.set_vertex(0, MeshVertex{float4(-1, -1, 0.5, 1)}); out.set_index(0, 0);\n"
        "  out.set_vertex(1, MeshVertex{float4( 3, -1, 0.5, 1)}); out.set_index(1, 1);\n"
        "  out.set_vertex(2, MeshVertex{float4(-1,  3, 0.5, 1)}); out.set_index(2, 2);\n"
        "}\n"
        "[[mesh]] void ms_z(Triangle out, const object_data Block &b [[payload]]) { out.set_primitive_count(0); }\n"
        "kernel void cs(device uint *o [[buffer(0)]]) { o[0] = 42; }\n"
        "constant bool dm_pool_mark_off [[function_constant(218)]];\n"
        "struct CsPmArgs { constant uint *p [[id(0)]]; };\n"
        "kernel void cs_pm(constant CsPmArgs &a [[buffer(0)]], device uint *o [[buffer(1)]]) { o[0] = (!is_function_constant_defined(dm_pool_mark_off) || !dm_pool_mark_off) ? a.p[0] : 2u; }\n";
    NSString *metal = [dir stringByAppendingPathComponent:@"fixture.metal"];
    NSString *library = [dir stringByAppendingPathComponent:@"warm-vs.metallib"];
    if (![source writeToFile:metal atomically:YES encoding:NSUTF8StringEncoding error:nil]) return 0;
    NSTask *compiler = [NSTask new]; compiler.executableURL = [NSURL fileURLWithPath:@"/usr/bin/xcrun"];
    compiler.arguments = @[@"-sdk", @"macosx", @"metal", metal, @"-o", library];
    NSError *error = nil;
    if (![compiler launchAndReturnError:&error]) { fprintf(stderr, "fixture compiler: %s\n", error.localizedDescription.UTF8String); return 0; }
    [compiler waitUntilExit]; if (compiler.terminationStatus) return 0;
    if (![NSFileManager.defaultManager copyItemAtPath:library toPath:[dir stringByAppendingPathComponent:@"warm-fs.metallib"] error:nil]) return 0;
    if (![NSFileManager.defaultManager copyItemAtPath:library toPath:[dir stringByAppendingPathComponent:@"warm-ms.metallib"] error:nil]) return 0;
    if (![NSFileManager.defaultManager copyItemAtPath:library toPath:[dir stringByAppendingPathComponent:@"warm-cs.metallib"] error:nil]) return 0;
    if (![NSFileManager.defaultManager copyItemAtPath:library toPath:[dir stringByAppendingPathComponent:@"warm-cs-pm.metallib"] error:nil]) return 0;
    for (NSString *stage in @[@"vs", @"fs", @"ms", @"cs", @"cs-pm"]) {
        NSString *entry = [stage isEqualToString:@"cs-pm"] ? @"cs_pm" : stage;
        NSArray *binds = [stage isEqualToString:@"cs-pm"] ? @[@{@"kind": @"tex_pool", @"arg_id": @0, @"elem": @"texture2d<float>"}] : @[];
        NSMutableDictionary *reflection = [@{@"chain": @(DMSH_CHAIN), @"route": @"B", @"entry": entry, @"entry_z": entry, @"bindings": binds, @"vertex_inputs": @[]} mutableCopy];
        if ([stage isEqualToString:@"ms"]) { reflection[@"mesh_stage"] = @{@"kind": @"ms", @"threads": @1}; reflection[@"entry_z"] = @"ms_z"; reflection[@"entry_object"] = @"ms_o"; }
        NSData *json = [NSJSONSerialization dataWithJSONObject:reflection options:0 error:nil];
        if (![json writeToFile:[dir stringByAppendingPathComponent:[NSString stringWithFormat:@"warm-%@.json", stage]] atomically:YES]) return 0;
    }
    g_msl_dir = dir; g_shmap = @{@"warm-vs": @"vertex", @"warm-fs": @"pixel", @"warm-fs2": @"pixel", @"warm-other": @"pixel", @"warm-ms": @"mesh", @"warm-cs": @"compute", @"warm-cs-pm": @"compute"}.mutableCopy;
    return 1;
}

// Hold the real first library load, not a replacement shader loader. Two R tasks sharing warm-vs
// then reach warm_shader concurrently, while a different shader must still load successfully.
@interface WarmGateDevice : NSObject {
@public id<MTLDevice> device; dispatch_semaphore_t entered, release; _Atomic unsigned library_calls;
}
@end
@implementation WarmGateDevice
- (id)forwardingTargetForSelector:(SEL)selector { return device; }
- (id<MTLLibrary>)newLibraryWithData:(dispatch_data_t)data error:(NSError **)error {
    if (!atomic_fetch_add(&library_calls, 1)) {
        dispatch_semaphore_signal(entered);
        dispatch_semaphore_wait(release, DISPATCH_TIME_FOREVER);
    }
    return [device newLibraryWithData:data error:error];
}
@end

// Observe the second caller's lookup under the production dictionary lock. Even if the test
// releases the device gate immediately, the owner cannot publish until this caller unlocks.
@interface WarmLookupDictionary : NSObject {
@public NSMutableDictionary *dictionary; dispatch_semaphore_t second_lookup; unsigned lookups;
}
@end
@implementation WarmLookupDictionary
- (id)forwardingTargetForSelector:(SEL)selector { return dictionary; }
- (id)objectForKeyedSubscript:(id)key {
    if ([key isEqual:@"warm-vs"] && ++lookups == 2) dispatch_semaphore_signal(second_lookup);
    return dictionary[key];
}
@end

static NSString *row_pair(const pso_key *key, const char *fs_name, int merged) {
    NvShader *vs = [NvShader new], *fs = [NvShader new];
    strcpy(vs->key, "warm-vs"); strcpy(fs->key, fs_name); fs->stage = 1;
    pso_skey sk; char hex[sizeof sk * 2 + 1];
    pso_skey_from(key, vs, fs, merged, NULL, &sk); pso_skey_hex(&sk, hex);
    return [NSString stringWithFormat:@"R\t%s\n", hex];
}
static NSString *row(const pso_key *key, int merged) { return row_pair(key, "warm-fs", merged); }

static void pixels(id<MTLRenderPipelineState> pipeline, int mesh, uint8_t out[4]) {
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModeShared;
    id<MTLTexture> target = [g_dev newTextureWithDescriptor:td];
    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor new]; pass.colorAttachments[0].texture = target;
    pass.colorAttachments[0].loadAction = MTLLoadActionClear; pass.colorAttachments[0].clearColor = MTLClearColorMake(1, 0, 0, 1);
    pass.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLCommandQueue> queue = [g_dev newCommandQueue]; id<MTLCommandBuffer> cb = [queue commandBuffer];
    id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:pass];
    [enc setRenderPipelineState:pipeline];
    if (mesh) {
        MTLSize one = MTLSizeMake(1, 1, 1);
        [enc drawMeshThreadgroups:one threadsPerObjectThreadgroup:one threadsPerMeshThreadgroup:one];
    } else [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [enc endEncoding];
    [cb commit]; [cb waitUntilCompleted];
    EXPECT("GPU draw completed", MTLCommandBufferStatusCompleted, cb.status);
    [target getBytes:out bytesPerRow:16 fromRegion:MTLRegionMake2D(1, 1, 1, 1) mipmapLevel:0];
}

static void check_draw(const pso_key *raw, int merged, const uint8_t expected[4]) {
    NvShader *vs = g_shcache[@"warm-vs"], *fs = g_shcache[@"warm-fs"];
    if (!vs || !fs) { EXPECT("warmed shaders claimed", 1, 0); return; }
    state_reset(); S.color.blend_en = raw->blend_en; S.chmask.mask = raw->chmask; S.ms.a2c = raw->a2c;
    memcpy(S.blend, raw->blend, sizeof S.blend);
    memcpy(g_pass.cfmt, raw->cfmt, sizeof g_pass.cfmt); g_pass.dfmt = raw->dfmt; g_pass.sfmt = raw->sfmt; g_pass.samples = raw->samples;
    g_pso_lmap = merged ? raw->lmap : NULL;
    pso_key live; pso_key_fill(&live, vs, fs, raw->cfmt, raw->dfmt, raw->sfmt, raw->samples, merged);
    if (merged) memcpy(live.lmap, raw->lmap, sizeof live.lmap);
    EXPECT("live key finds warmed pipeline", 1, hm_get_id(&g_pso, &live) != nil);
    uint64_t before = g_pb_spec + g_pb_legacy;
    NvProg *program = [NvProg new]; program->sh[0] = vs; program->sh[1] = fs;
    id<MTLRenderPipelineState> warmed = pso_get(program, nil);
    EXPECT("draw lookup adds no pipeline build", before, g_pb_spec + g_pb_legacy);
    EXPECT("draw lookup returns a pipeline", 1, warmed != nil);
    if (!warmed) { g_pso_lmap = NULL; return; }
    // Build the descriptor from the unnormalized historical state as a rendering oracle.
    pso_key original = *raw; original.vs = (__bridge void *)vs; original.fs = (__bridge void *)fs;
    NSError *error = nil; id<MTLRenderPipelineState> reference = pso_build(pso_desc(&original, vs, fs, nil, merged), 0, &error);
    EXPECT("original descriptor builds", 1, reference != nil);
    if (reference) {
        uint8_t a[4], b[4]; pixels(warmed, 0, a); pixels(reference, 0, b);
        EXPECT("normalization preserves rendered pixels", 1, memcmp(a, b, sizeof a) == 0);
        int correct = 1; for (int i = 0; i < 4; i++) correct &= abs((int)a[i] - expected[i]) <= 1;
        EXPECT("pixels have the intended blend and channel mask", 1, correct);
    }
    g_pso_lmap = NULL;
}

static void singleflight(NSString *dir) {
    warm_load_begin(); g_warm_items = [NSMutableArray array]; atomic_store(&g_warm_ready, 0);
    WarmLookupDictionary *lookup = [WarmLookupDictionary new]; lookup->dictionary = g_warm_dict;
    lookup->second_lookup = dispatch_semaphore_create(0); g_warm_dict = (NSMutableDictionary *)lookup;
    for (NSString *name in @[@"warm-other", @"warm-fs2"]) for (NSString *extension in @[@"json", @"metallib"]) {
        NSString *source = [dir stringByAppendingPathComponent:[@"warm-fs." stringByAppendingString:extension]];
        NSString *target = [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"%@.%@", name, extension]];
        if (![NSFileManager.defaultManager fileExistsAtPath:target])
            EXPECT("fixture copied", 1, [NSFileManager.defaultManager copyItemAtPath:source toPath:target error:nil]);
    }
    pso_key key = {0}; key.cfmt[0] = MTLPixelFormatRGBA8Unorm; key.samples = 1; key.chmask = 15;
    NSString *manifest = [dir stringByAppendingPathComponent:@"concurrent.tsv"];
    NSString *text = [NSString stringWithFormat:@"S\twarm-vs\t0\n%@%@", row_pair(&key, "warm-fs", 0), row_pair(&key, "warm-fs2", 0)];
    EXPECT("concurrent manifest written", 1, [text writeToFile:manifest atomically:YES encoding:NSUTF8StringEncoding error:nil]);
    long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[manifest], &lines);
    EXPECT("legacy S row ignored, two R pairs are distinct warm tasks", 2, lines == 2 && tasks.count == 2 ? 2 : 0);
    if (tasks.count != 2) return;
    pso4_init();   // Match warm_start: initialize the real compiler before substituting the test device.
    WarmGateDevice *gate = [WarmGateDevice new]; gate->device = g_dev;
    gate->entered = dispatch_semaphore_create(0); gate->release = dispatch_semaphore_create(0);
    g_dev = (id<MTLDevice>)gate;
    dispatch_group_t callers = dispatch_group_create();
    dispatch_group_async(callers, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ warm_task(tasks[0]); });
    EXPECT("first real shader load reaches device gate", 0, dispatch_semaphore_wait(gate->entered, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC)));
    dispatch_group_async(callers, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ warm_task(tasks[1]); });
    EXPECT("second R task reaches warm-vs while its load is held", 0, dispatch_semaphore_wait(lookup->second_lookup, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC)));
    // A dedicated worker avoids a failed assertion hanging the test behind the very global load lock it is meant to catch.
    dispatch_group_t unrelated = dispatch_group_create();
    __block NvShader *other = nil;
    dispatch_group_async(unrelated, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ @autoreleasepool { other = warm_shader(@"warm-other", 1); } });
    EXPECT("unrelated shader finishes before owner is released", 0, dispatch_group_wait(unrelated, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC)));
    dispatch_semaphore_signal(gate->release);
    dispatch_group_wait(callers, DISPATCH_TIME_FOREVER); dispatch_group_wait(unrelated, DISPATCH_TIME_FOREVER);
    EXPECT("unrelated shader loaded", 1, other != nil);
    EXPECT("actual library loads", 4, atomic_load(&gate->library_calls));
    NvShader *published = warm_shader(@"warm-vs", 0);
    unsigned references = 0;
    for (WarmItem *item in g_warm_items) {
        if (item->kind == 1) { EXPECT("R task retains the published shader", 1, item->vs == published); references++; }
    }
    EXPECT("both real callers returned the same shader", 2, references);
    EXPECT("cached lookup returns the published shader", 1, warm_shader(@"warm-vs", 0) == published);
    EXPECT("cached lookups perform no library loads", 4, atomic_load(&gate->library_calls));
    g_dev = gate->device;
    warm_claim();
    NvShader *vs = g_shcache[@"warm-vs"];
    EXPECT("R tasks publish one shader identity", 1, vs == published);
    // Missing geometry reflection returns nil quietly. Warm callers share its negative result;
    // a later demand caller still retries, and succeeds once real reflection appears.
    EXPECT("failed warm load", 1, warm_shader(@"retry-gs", 2) == nil);
    NSDictionary *reflection = @{@"chain": @(DMSH_CHAIN), @"gs_slice": @{@"loc": @0, @"comp": @"x"}};
    NSString *path = [dir stringByAppendingPathComponent:@"retry-gs.json"];
    EXPECT("retry reflection written", 1, [[NSJSONSerialization dataWithJSONObject:reflection options:0 error:nil] writeToFile:path atomically:YES]);
    EXPECT("failure stays cached for this warm phase", 1, warm_shader(@"retry-gs", 2) == nil);
    EXPECT("demand loading still retries failed warm key", 1, shader_get(@"retry-gs", 2) != nil);
    EXPECT("retry fixture removed", 1, [NSFileManager.defaultManager removeItemAtPath:path error:nil]);
    g_warm_t0 = bp_now(); warm_finish();
    g_shcache = nil; nvn_hm_clear(&g_pso, hm_rel);
}

static void scenario(NSString *dir, int merged) {
    nvn_hm_clear(&g_pso, hm_rel); g_shcache = nil; g_warm_items = [NSMutableArray array];
    warm_load_begin();
    g_warm_rps = g_warm_claim_rps = 0; atomic_store(&g_warm_ready, 0);
    pso_key keys[4] = {0}; keys[0].cfmt[0] = MTLPixelFormatRGBA8Unorm; keys[0].samples = 1;
    int logical = merged ? 7 : 0;
    keys[0].chmask = 0xfu << (4 * logical);
    blend_st enabled = {.src_rgb = NVN_BLEND_FUNC_SRC_ALPHA, .dst_rgb = NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA,
        .src_a = NVN_BLEND_FUNC_SRC_ALPHA, .dst_a = NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA, .eq_rgb = NVN_BLEND_EQUATION_ADD, .eq_a = NVN_BLEND_EQUATION_ADD};
    if (merged) { memset(keys[0].lmap, 0xff, sizeof keys[0].lmap); keys[0].lmap[0] = 7; keys[0].blend_en = 1u << 7; keys[0].blend[7] = enabled; }
    keys[1] = keys[0];
    // Neither row matches byte-for-byte, but both describe the same pipeline.
    if (merged) keys[1].blend[1].src_rgb = NVN_BLEND_FUNC_DST_ALPHA;
    else { keys[1].blend_en = 1u << 7; keys[1].chmask |= 0xfu << 28; }   // old pso_key_fill copied no blend factors for absent targets
    keys[2] = keys[0]; keys[2].chmask = 2u << (4 * logical);   // a real write-mask difference
    keys[3] = keys[0]; keys[3].blend_en ^= 1u << logical;   // a real blend-enable difference
    if (!merged) keys[3].blend[0] = enabled;
    NSString *a = [dir stringByAppendingPathComponent:@"seed.tsv"], *b = [dir stringByAppendingPathComponent:@"user.tsv"];
    NSString *r0 = row(&keys[0], merged), *r1 = row(&keys[1], merged);
    EXPECT("historical rows differ before loading", 0, [r0 isEqual:r1]);
    NSString *seed = [r0 stringByAppendingString:r1];
    // The second list repeats both old rows, then changes two pieces of effective state.
    NSString *user = [NSString stringWithFormat:@"%@%@%@%@", r1, r0, row(&keys[2], merged), row(&keys[3], merged)];
    EXPECT("seed manifest written", 1, [seed writeToFile:a atomically:YES encoding:NSUTF8StringEncoding error:nil]);
    EXPECT("user manifest written", 1, [user writeToFile:b atomically:YES encoding:NSUTF8StringEncoding error:nil]);
    uint64_t before = g_pb_built + g_pb_reused + g_pb_archived + g_pb_legacy; g_warm_t0 = bp_now(); atomic_store(&g_warm_running, 1);
    long lines = 0; for (WarmTask *t in warm_parse(@[a, b], &lines)) warm_task(t);
    warm_finish();
    EXPECT("only three effective pipelines compiled across both manifests", 3, g_pb_built + g_pb_reused + g_pb_archived + g_pb_legacy - before);   // one of them for each pipeline built, whole or from a base
    EXPECT("only three render pipelines enqueued", 3, g_warm_rps);
    warm_claim();
    EXPECT("three warmed pipelines claimed into cache", 3, g_warm_claim_rps);
    EXPECT("cache has exactly three effective keys", 3, g_pso.n);
    const uint8_t plain[4] = {128, 64, 255, 128}, green[4] = {255, 64, 0, 255};
    const uint8_t blended[4] = {191, 32, 128, 191}, blended_green[4] = {255, 32, 0, 255};
    check_draw(&keys[0], merged, merged ? blended : plain);
    check_draw(&keys[1], merged, merged ? blended : plain);
    check_draw(&keys[2], merged, merged ? blended_green : green);
    check_draw(&keys[3], merged, merged ? plain : blended);
    printf("%s manifests: six rows -> %llu builds, %u cache keys\n", merged ? "merged" : "normal", (unsigned long long)g_warm_rps, g_pso.n);
}

static void native_mesh(NSString *dir) {
    state_reset();
    int old_depth = atomic_exchange(&g_depth_zero, 0);
    S.chmask.mask = 15;
    memset(g_pass.cfmt, 0, sizeof g_pass.cfmt);
    g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm; g_pass.dfmt = g_pass.sfmt = 0; g_pass.samples = 1;
    NvShader *live = shader_load(@"warm-ms", 4, 0), *fragment = shader_load(@"warm-fs", 1, 0);
    EXPECT("native mesh fixture loaded", 1, live != nil && fragment != nil);
    if (!live || !fragment) return;

    pso_key state;
    pso_key_fill(&state, live, fragment, g_pass.cfmt, 0, 0, 1, 0);
    pso_skey key; char hex[sizeof key * 2 + 1];
    pso_skey_from(&state, live, fragment, 0, NULL, &key); pso_skey_hex(&key, hex);
    NSString *valid = [NSString stringWithFormat:@"M\t-\t%s\n", hex];
    NSString *wrong_stage = [NSString stringWithFormat:@"M\twarm-fs\t%s\n", hex];
    key.vs_stage = 7; pso_skey_hex(&key, hex);
    NSString *raw = [NSString stringWithFormat:@"M\t-\t%s\n", hex];
    NSString *manifest = [dir stringByAppendingPathComponent:@"mesh.tsv"];
    NSString *text = [NSString stringWithFormat:@"S\twarm-ms\t7\nS\twarm-ms\t4\n%@%@%@%@", wrong_stage, raw, valid, valid];
    EXPECT("mesh manifest written", 1, [text writeToFile:manifest atomically:YES encoding:NSUTF8StringEncoding error:nil]);
    long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[manifest], &lines);
    EXPECT("legacy S rows ignored and one mesh pipeline kept after normalizing stage aliases", 1, lines);
    if (tasks.count != 1) return;
    warm_load_begin(); warm_task(tasks[0]);
    EXPECT("mesh warm task publishes the pipeline", 1, g_warm_items.count);
    if (g_warm_items.count != 1) return;
    WarmItem *item = g_warm_items[0];

    // A live shader loaded while prewarm was in flight has a different object identity.
    g_shcache = @{@"warm-ms": live, @"warm-fs": fragment}.mutableCopy;
    warm_claim();
    EXPECT("duplicate live shader objects claim the warm pipeline", 1, g_pso_mtk.n);
    g_mtk.ms = live;
    NvProg *raster = [NvProg new]; raster->sh[1] = fragment;
    uint64_t before = g_bp_pso_n;
    id<MTLRenderPipelineState> demanded = mtk_pso(raster);
    EXPECT("first demand returns the required mesh pipeline", 1, demanded != nil);
    EXPECT("duplicate live shader demand does not compile", before, g_bp_pso_n);
    EXPECT("duplicate live shader uses the warmed pipeline", 1, demanded == item->object);
    id<MTLRenderPipelineState> again = mtk_pso(raster);
    EXPECT("second demand reuses the pipeline", 1, again == demanded);
    EXPECT("second demand does not compile", before, g_bp_pso_n);

    g_shcache = nil;
    warm_enqueue(item); warm_claim();
    g_mtk.ms = g_shcache[@"warm-ms"]; raster->sh[1] = g_shcache[@"warm-fs"];
    id<MTLRenderPipelineState> warmed = mtk_pso(raster);
    EXPECT("first demand with identical shaders uses the warm pipeline", 1, warmed == item->object);
    EXPECT("warm hit does not compile", before, g_bp_pso_n);
    if (demanded && warmed) {
        uint8_t a[4], b[4];
        pixels(demanded, 1, a); pixels(warmed, 1, b);
        EXPECT("required and warmed mesh draws match", 1, memcmp(a, b, sizeof a) == 0);
        EXPECT("native mesh draw writes the triangle", 1, a[0] == 128 && a[1] == 64 && a[2] == 255 && a[3] == 128);
    }
    // A different depth entry must still miss: this fixture's ms_z emits no geometry.
    atomic_store(&g_depth_zero, 1);
    NvShader *other_depth = shader_load(@"warm-ms", 4, 0);
    EXPECT("different depth entry loaded", 1, other_depth && ![other_depth->ventry isEqualToString:live->ventry]);
    if (other_depth) {
        g_shcache[@"warm-ms"] = other_depth;
        unsigned count = g_pso_mtk.n;
        warm_enqueue(item); warm_claim();
        EXPECT("different depth entry is not claimed", count, g_pso_mtk.n);
        g_mtk.ms = other_depth;
        id<MTLRenderPipelineState> alternate = mtk_pso(raster);
        EXPECT("different depth entry builds its own pipeline", before + 1, g_bp_pso_n);
        EXPECT("different depth entry is not the warmed pipeline", 1, alternate && alternate != warmed);
        if (alternate) { uint8_t pixel[4]; pixels(alternate, 1, pixel); EXPECT("alternate entry preserves the clear color", 1, pixel[0] == 255 && pixel[1] == 0 && pixel[2] == 0 && pixel[3] == 255); }
    }
    atomic_store(&g_depth_zero, old_depth);
    pso_key depth = {.dfmt = MTLPixelFormatDepth32Float, .samples = 1};
    NSError *error = nil;
    EXPECT("depth-only native mesh pipeline uses the empty fragment", 1, mtk_build(&depth, nil, live, nil, &error, NULL) != nil);
    MTLRenderPipelineDescriptor *no_vertex = [MTLRenderPipelineDescriptor new];
    error = nil;
    EXPECT("missing vertex function returns an error", 1, dev_rps(no_vertex, &error) == nil && error.code == 3);
    error = nil;
    EXPECT("missing compute function returns an error", 1, dev_cps(nil, &error) == nil && error.code == 3);
    MTLMeshRenderPipelineDescriptor *no_fragment = [MTLMeshRenderPipelineDescriptor new];
    no_fragment.meshFunction = live->fn;
    error = nil;
    EXPECT("missing mesh fragment function returns an error", 1, dev_mps(no_fragment, &error) == nil && error.code == 3);
    MTLMeshRenderPipelineDescriptor *no_mesh = [MTLMeshRenderPipelineDescriptor new];
    no_mesh.fragmentFunction = fragment->fn;
    error = nil;
    EXPECT("missing mesh function returns an error", 1, dev_mps(no_mesh, &error) == nil && error.code == 3);
    g_mtk.ms = nil;
    g_warm_t0 = bp_now(); warm_finish();
}

static void geometry_reader(NSString *dir) {
    NSString *base = @"0123456789abcdef", *reader = [base stringByAppendingString:@"_bgv"];
    for (NSString *ext in @[@"metallib", @"json"]) {
        NSString *src = [dir stringByAppendingPathComponent:[@"warm-vs." stringByAppendingString:ext]];
        NSString *dst = [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"%@.%@", reader, ext]];
        EXPECT("bgv fixture copied", 1, [NSFileManager.defaultManager copyItemAtPath:src toPath:dst error:nil]);
    }
    g_shmap[base] = @"geometry";
    nvn_hm_clear(&g_pso, hm_rel); g_shcache = nil; g_warm_items = [NSMutableArray array];
    warm_load_begin();
    g_warm_rps = g_warm_claim_rps = 0; atomic_store(&g_warm_ready, 0);
    uint64_t stale0 = g_warm_skip_stale;
    pso_key key = {0}; key.cfmt[0] = MTLPixelFormatRGBA8Unorm; key.samples = 1; key.chmask = 15;
    NvShader *vs = [NvShader new], *fs = [NvShader new];
    strlcpy(vs->key, reader.UTF8String, sizeof vs->key); vs->stage = 0;
    strlcpy(fs->key, "warm-fs", sizeof fs->key); fs->stage = 1;
    pso_skey sk; char hex[sizeof sk * 2 + 1];
    pso_skey_from(&key, vs, fs, 0, NULL, &sk); pso_skey_hex(&sk, hex);
    NSString *valid = [NSString stringWithFormat:@"R\t%s\n", hex];
    sk.vs_stage = 2; pso_skey_hex(&sk, hex);
    NSString *bad_stage = [NSString stringWithFormat:@"R\t%s\n", hex];
    sk.vs_stage = 0; strlcpy(sk.vs, "warm-vs_bgv", sizeof sk.vs); pso_skey_hex(&sk, hex);
    NSString *wrong_map_stage = [NSString stringWithFormat:@"R\t%s\n", hex];
    strlcpy(sk.vs, "fedcba9876543210_bgv", sizeof sk.vs); pso_skey_hex(&sk, hex);
    NSString *missing_map = [NSString stringWithFormat:@"R\t%s\n", hex];
    strlcpy(sk.vs, "warm-vs", sizeof sk.vs); strlcpy(sk.fs, reader.UTF8String, sizeof sk.fs); pso_skey_hex(&sk, hex);
    NSString *bgv_in_fs = [NSString stringWithFormat:@"R\t%s\n", hex];
    NSString *manifest = [dir stringByAppendingPathComponent:@"bgv.tsv"];
    NSString *text = [NSString stringWithFormat:@"%@%@%@%@%@", bad_stage, wrong_map_stage, missing_map, bgv_in_fs, valid];
    EXPECT("bgv manifest written", 1, [text writeToFile:manifest atomically:YES encoding:NSUTF8StringEncoding error:nil]);
    long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[manifest], &lines);
    EXPECT("only valid _bgv R row accepted", 1, lines == 1 && tasks.count == 1 ? 1 : 0);
    EXPECT("missing _bgv base key and _bgv in fs counted as stale", 2, g_warm_skip_stale - stale0);
    if (tasks.count != 1) return;
    g_warm_t0 = bp_now(); atomic_store(&g_warm_running, 1);
    warm_task(tasks[0]);
    warm_finish();
    EXPECT("bgv render pipeline enqueued", 1, g_warm_rps);
    warm_claim();
    EXPECT("bgv render pipeline claimed", 1, g_warm_claim_rps);
    NvShader *claimed_vs = shader_get(reader, 0), *claimed_fs = shader_get(@"warm-fs", 1);
    EXPECT("bgv reader cached by shader_get", 1, claimed_vs != nil && claimed_fs != nil);
    if (!claimed_vs || !claimed_fs) return;
    state_reset(); S.chmask.mask = 15;
    memset(g_pass.cfmt, 0, sizeof g_pass.cfmt);
    g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm; g_pass.dfmt = g_pass.sfmt = 0; g_pass.samples = 1;
    uint64_t before = g_pb_spec + g_pb_legacy;
    NvProg *program = [NvProg new]; program->sh[0] = claimed_vs; program->sh[1] = claimed_fs;
    id<MTLRenderPipelineState> warmed = pso_get(program, nil);
    EXPECT("bgv draw hits warmed pipeline without compiling", before, g_pb_spec + g_pb_legacy);
    EXPECT("bgv draw returns a pipeline", 1, warmed != nil);
    if (warmed) {
        uint8_t px[4]; pixels(warmed, 0, px);
        EXPECT("bgv warmed pipeline renders expected pixels", 1, abs((int)px[0] - 128) <= 1 && abs((int)px[1] - 64) <= 1 && px[2] == 255 && abs((int)px[3] - 128) <= 1);
    }
    [g_shmap removeObjectForKey:base];
    g_shcache = nil; nvn_hm_clear(&g_pso, hm_rel);
}

static void budget_stop_case(NSString *dir) {
    nvn_hm_clear(&g_pso, hm_rel); g_shcache = nil; g_warm_items = [NSMutableArray array];
    warm_load_begin();
    g_warm_rps = g_warm_claim_rps = 0; atomic_store(&g_warm_ready, 0); atomic_store(&g_sweep_warm, 0);
    pso_key k0 = {0}, k1 = {0};
    k0.cfmt[0] = MTLPixelFormatRGBA8Unorm; k0.samples = 1; k0.chmask = 15;
    k1 = k0; k1.chmask = 3;
    NSString *manifest = [dir stringByAppendingPathComponent:@"budget.tsv"];
    NSString *text = [NSString stringWithFormat:@"%@%@", row(&k0, 0), row(&k1, 0)];
    EXPECT("budget manifest written", 1, [text writeToFile:manifest atomically:YES encoding:NSUTF8StringEncoding error:nil]);
    long lines = 0, skipped = 0;
    NSArray<WarmTask *> *tasks = warm_parse_cap(@[manifest], 1, &lines, &skipped);
    EXPECT("budget parse keeps 1 row and skips 1", 1, lines == 1 && skipped == 1 && atomic_load(&g_warm_capped) == 1);
    g_warm_t0 = bp_now(); atomic_store(&g_warm_running, 1);
    warm_prepare(tasks, lines);
    warm_finish();
    EXPECT("capped prepare builds only 1 pipeline", 1, g_warm_rps);
    EXPECT("capped prepare does not trigger archive sweep", 0, atomic_load(&g_sweep_warm));

    // Stopping on OS memory pressure before workers begin builds 0 pipelines and skips archive sweep.
    nvn_hm_clear(&g_pso, hm_rel); g_shcache = nil; g_warm_items = [NSMutableArray array];
    warm_load_begin();
    g_warm_rps = 0; atomic_store(&g_sweep_warm, 0);
    tasks = warm_parse_cap(@[manifest], 0, &lines, &skipped);
    EXPECT("uncapped budget manifest has 2 rows", 2, lines);
    warm_budget_begin(1);
    atomic_fetch_add(&g_mp_n[2], 1);
    g_warm_t0 = bp_now(); atomic_store(&g_warm_running, 1);
    warm_prepare(tasks, lines);
    warm_finish();
    EXPECT("memory pressure stops prepare before compiling", 0, g_warm_rps);
    EXPECT("pressure-stopped prepare sets budget stop reason 1", 1, atomic_load(&g_warm_budget_stop));
    EXPECT("pressure-stopped prepare does not trigger archive sweep", 0, atomic_load(&g_sweep_warm));
    g_shcache = nil; nvn_hm_clear(&g_pso, hm_rel);
}

static WarmTask *make_warm_task(int kind, NSString *vkey, NSString *fkey, NSString *tkey, NSUInteger nrows) {
    WarmTask *t = [WarmTask new];
    t->kind = kind;
    if (kind == 2) { t->key = vkey; t->stage = 5; }
    else {
        t->vkey = vkey; t->fkey = fkey; t->tkey = tkey;
        t->rs = [NSMutableArray arrayWithCapacity:nrows];
        NSData *dummy = [NSData dataWithBytes:"x" length:1];
        for (NSUInteger i = 0; i < nrows; i++) [t->rs addObject:dummy];
    }
    return t;
}

static void pool_mark_compute_case(NSString *dir) {
    // A C row whose compute kernel declares dm_pool_mark_off warms, claims, and exports both marks-on (probe/startup)
    // and marks-off (steady-frame) variants without changing the 2-column C row format (#4162).
    NSString *pm_list = [dir stringByAppendingPathComponent:@"pm_compute.tsv"];
    EXPECT("pm compute: manifest written", 1, [@"C\twarm-cs-pm\nC\twarm-cs\n" writeToFile:pm_list atomically:YES encoding:NSUTF8StringEncoding error:nil]);
    g_shcache = nil; nvn_hm_clear(&g_cps, NULL);
    g_warm_claim_cps = 0; g_warm_cps = 0; g_warm_done = 0;
    warm_load_begin();
    long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[pm_list], &lines);
    EXPECT("pm compute: parsed 2 C rows", 2, lines);
    for (WarmTask *t in tasks) warm_task(t);
    EXPECT("pm compute: loading mode built 3 compute pipelines (2 for warm-cs-pm + 1 for warm-cs)", 3, g_warm_cps);
    EXPECT("pm compute: loading mode counted 2 done rows", 2, atomic_load(&g_warm_done));
    warm_claim();
    EXPECT("pm compute: warm_claim installed all 3 variants in g_cps", 3, g_warm_claim_cps);
    NvShader *cs_pm = g_shcache[@"warm-cs-pm"];
    EXPECT("pm compute: cs_pm has tex_pool and dm_pool_mark_off", 1, cs_pm && cs_pm->rf.tex_pool && fn_has_pool_mark(cs_pm->fn));
    if (cs_pm) {
        id<MTLBuffer> saved_seen = g_seen_buf;
        if (!g_seen_buf) g_seen_buf = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
        uint64_t saved_frame = atomic_load(&g_cur_frame), saved_until = atomic_load(&g_pm_on_until);
        uint64_t built0 = g_cps_built;
        atomic_store(&g_pm_on_until, 2);
        atomic_store(&g_cur_frame, 0);   // probe/startup frame -> pool_mark_off() == 0
        id<MTLComputePipelineState> p_on = dispatch_pso(cs_pm);
        atomic_store(&g_cur_frame, 5);   // steady frame -> pool_mark_off() == 1
        id<MTLComputePipelineState> p_off = dispatch_pso(cs_pm);
        EXPECT("pm compute: loading mode hits both probe and steady dispatch_pso with 0 builds", 1, p_on && p_off && p_on != p_off && g_cps_built == built0);
        atomic_store(&g_cur_frame, saved_frame); atomic_store(&g_pm_on_until, saved_until);
        g_seen_buf = saved_seen;
    }
    if (g_comp4) {
        warm_load_begin();
        NSArray<MTL4PipelineDescriptor *> *exp_pm = pre_export_task(tasks[0]);
        NSArray<MTL4PipelineDescriptor *> *exp_plain = pre_export_task(tasks[1]);
        EXPECT("pm compute: pre_export_task exports 2 distinct descriptors for pool-marked kernel and 1 for plain",
               1, exp_pm.count == 2 && exp_plain.count == 1 && arch_key3(exp_pm[0]) != arch_key3(exp_pm[1]));
    }
    g_shcache = nil; nvn_hm_clear(&g_cps, NULL);
}

static void warm_order_case(void) {
    EXPECT("warm_order: empty array stays empty", 0, warm_order(@[]).count);
    WarmTask *solo = make_warm_task(2, @"c_only", nil, nil, 1);
    NSArray<WarmTask *> *one = warm_order(@[solo]);
    EXPECT("warm_order: single task stays unchanged", 1, one.count == 1 && one[0] == solo);

    // Interleave C, R, and M tasks:
    //   ts_big (M, task shader): 4 rows (t4, t6, t8, t10) — outranks all R chains (#4074)
    //   vs_a (R): 1 + 2 = 3 rows (t3, t9) and vs_b (R): 2 + 1 = 3 rows (t1, t7) — equal counts grouped by key in list order
    //   ms_solo (M, mesh shader): 2 rows (t2 without task + t8 with ts_big) — t2 ranks by mesh count (2) ahead of singletons
    //   single-row tasks (t0 C, t5 R, t11 M): keep original list order
    WarmTask *t0 = make_warm_task(2, @"c0", nil, nil, 1);
    WarmTask *t1 = make_warm_task(1, @"vs_b", @"fs0", nil, 2);
    WarmTask *t2 = make_warm_task(3, @"ms_solo", @"fs0", nil, 1);
    WarmTask *t3 = make_warm_task(1, @"vs_a", @"fs0", nil, 1);
    WarmTask *t4 = make_warm_task(3, @"ms0", @"fs0", @"ts_big", 1);
    WarmTask *t5 = make_warm_task(1, @"vs_single", @"fs0", nil, 1);
    WarmTask *t6 = make_warm_task(3, @"ms1", @"fs0", @"ts_big", 1);
    WarmTask *t7 = make_warm_task(1, @"vs_b", @"fs1", nil, 1);
    WarmTask *t8 = make_warm_task(3, @"ms_solo", @"fs1", @"ts_big", 1);
    WarmTask *t9 = make_warm_task(1, @"vs_a", @"fs1", nil, 2);
    WarmTask *t10 = make_warm_task(3, @"ms2", @"fs0", @"ts_big", 1);
    WarmTask *t11 = make_warm_task(3, @"ms_one", @"fs0", nil, 1);

    NSArray<WarmTask *> *got = warm_order(@[t0, t1, t2, t3, t4, t5, t6, t7, t8, t9, t10, t11]);
    NSArray<WarmTask *> *want = @[t4, t6, t8, t10, t3, t9, t1, t7, t2, t0, t5, t11];
    EXPECT("warm_order: longest claimed-shader chains first across R/M/C, grouped stably", 1, [got isEqualToArray:want]);
}

static NSString *compile_only_manifest(NSString *dir) {
    pso_key k0 = {0}, k1 = {0}, k_depth = {0};
    k0.cfmt[0] = MTLPixelFormatRGBA8Unorm; k0.samples = 1; k0.chmask = 15;
    k1 = k0; k1.chmask = 2;   // distinct color write mask sharing k0's Metal 4 base
    k_depth.dfmt = MTLPixelFormatDepth32Float; k_depth.samples = 1;
    NvShader *vs = [NvShader new], *ms = [NvShader new], *fs = [NvShader new];
    strcpy(vs->key, "warm-vs"); strcpy(ms->key, "warm-ms"); ms->stage = 4; strcpy(fs->key, "warm-fs"); fs->stage = 1;
    pso_skey sk_depth = {0}, sk_ms = {0}, sk_ms_depth = {0};
    char h_depth[sizeof(pso_skey) * 2 + 1], h_ms[sizeof(pso_skey) * 2 + 1], h_ms_depth[sizeof(pso_skey) * 2 + 1];
    pso_skey_from(&k_depth, vs, nil, 0, NULL, &sk_depth); pso_skey_hex(&sk_depth, h_depth);
    pso_key km = {0}; km.cfmt[0] = MTLPixelFormatRGBA8Unorm; km.samples = 1; km.chmask = 15;
    pso_skey_from(&km, ms, fs, 0, NULL, &sk_ms); pso_skey_hex(&sk_ms, h_ms);
    pso_key km_depth = {0}; km_depth.dfmt = MTLPixelFormatDepth32Float; km_depth.samples = 1;
    pso_skey_from(&km_depth, ms, nil, 0, NULL, &sk_ms_depth); pso_skey_hex(&sk_ms_depth, h_ms_depth);
    NSString *manifest = [dir stringByAppendingPathComponent:@"compile_only.tsv"];
    NSString *text = [NSString stringWithFormat:@"%@%@R\t%s\nC\twarm-cs\nM\t-\t%s\nM\t-\t%s\n", row(&k0, 0), row(&k1, 0), h_depth, h_ms, h_ms_depth];
    EXPECT("compile-only manifest written", 1, [text writeToFile:manifest atomically:YES encoding:NSUTF8StringEncoding error:nil]);
    return manifest;
}

static int run_compile_only_sub(const char *mode, NSString *dir, NSString *arch) {
    setenv("DM_PSO_ARCHIVE", arch.UTF8String, 1);
    setenv("DM_PSO_PREPARE", "1", 1);
    setenv("DM_PSO_PREBUILD", "0", 1);
    setenv("DM_NVN_PREDICT", "0", 1);
    unsetenv("DM_PSO_USER"); unsetenv("DM_SAVE");
    mtl_init();
    g_msl_dir = dir;
    g_shmap = @{@"warm-vs": @"vertex", @"warm-fs": @"pixel", @"warm-ms": @"mesh", @"warm-cs": @"compute"}.mutableCopy;
    NSString *manifest = compile_only_manifest(dir);
    setenv("DM_PSO_MANIFEST", manifest.UTF8String, 1);
    if (!strcmp(mode, "--compile-only-cold")) {
        setenv("DM_PSO_WARM_MAX", "1", 1);   // compile-only must ignore DM_PSO_WARM_MAX so chain changes compile every row
        warm_start();
        EXPECT("cold compile-only: active", 1, atomic_load(&g_warm_compile_only));
        EXPECT("cold compile-only: ignores DM_PSO_WARM_MAX", 0, atomic_load(&g_warm_capped));
        EXPECT("cold compile-only: compiles 2 R (a whole pipeline for each color variant) + 1 C + 2 M (incl. depth-only mtk_nop_fragment)", 5, atomic_load(&g_warm_compiled));
        EXPECT("cold compile-only: 0 initial archive hits", 0, atomic_load(&g_warm_arch_hits));
        EXPECT("cold compile-only: 0 specializations during prepare", 0, g_pb_spec);
        EXPECT("cold compile-only: retains no bases/compute/mesh in RAM", 1, g_pbase.n == 0 && g_cps.n == 0 && g_pso_mtk.n == 0);
        warm_claim();
        EXPECT("cold compile-only: hydrates only the non-archiveable depth-only R row", 1, g_pso.n == 1 && g_warm_claim_rps == 1 && g_warm_claim_cps == 0);
        EXPECT("cold compile-only: adopts newly written files into g_arch_ix before frame 1", 1, g_arch_ix.n >= 5);
        EXPECT("cold compile-only: writes warm_keys.bin cache (including depth-only M row)", 1, [NSFileManager.defaultManager fileExistsAtPath:[arch stringByAppendingPathComponent:@"warm_keys.bin"]]);
        // Same-session draws must hit the adopted archive with 0 recompiles and 0 draws-that-waited.
        uint64_t pb_built0 = g_pb_built, cps_built0 = g_cps_built, mtk_built0 = g_mtk_built;
        uint64_t pw_before = 0; for (int i = 0; i < 5; i++) pw_before += g_pw_n[i];
        NvShader *vs = shader_get(@"warm-vs", 0), *fs = shader_get(@"warm-fs", 1), *cs = shader_get(@"warm-cs", 5), *ms = shader_get(@"warm-ms", 4);
        EXPECT("cold compile-only: shaders load on demand", 1, vs && fs && cs && ms);
        if (vs && fs && cs && ms) {
            state_reset(); memset(g_pass.cfmt, 0, sizeof g_pass.cfmt);
            g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm; g_pass.dfmt = g_pass.sfmt = 0; g_pass.samples = 1;
            S.chmask.mask = 15;
            NvProg *pr = [NvProg new]; pr->sh[0] = vs; pr->sh[1] = fs;
            id<MTLRenderPipelineState> r0 = pso_get(pr, nil);
            S.chmask.mask = 2;
            id<MTLRenderPipelineState> r1 = pso_get(pr, nil);
            id<MTLComputePipelineState> cp = dispatch_pso(cs);
            S.chmask.mask = 15;
            g_mtk.ms = ms;
            id<MTLRenderPipelineState> mp = mtk_pso(pr);
            g_pass.cfmt[0] = 0; g_pass.dfmt = MTLPixelFormatDepth32Float;
            pr->sh[1] = nil;
            id<MTLRenderPipelineState> mp_depth = mtk_pso(pr);
            pr->sh[1] = fs;
            g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm; g_pass.dfmt = 0;
            g_mtk.ms = nil;
            uint64_t pw_after = 0; for (int i = 0; i < 5; i++) pw_after += g_pw_n[i];
            EXPECT("cold compile-only: same-session draws succeed", 1, r0 && r1 && cp && mp && mp_depth);
            EXPECT("cold compile-only: 0 recompiles on same-session R/C/M draws", 1, g_pb_built == pb_built0 && g_cps_built == cps_built0 && g_mtk_built == mtk_built0);
            EXPECT("cold compile-only: archived R draws count 0 waits", pw_before, pw_after);
            if (r0 && r1 && mp) {
                uint8_t p0[4], p1[4], pm[4];
                pixels(r0, 0, p0); pixels(r1, 0, p1); pixels(mp, 1, pm);
                EXPECT("cold compile-only: R variant 0 renders expected pixels", 1, abs((int)p0[0] - 128) <= 1 && abs((int)p0[1] - 64) <= 1 && p0[2] == 255);
                EXPECT("cold compile-only: R variant 1 honors channel mask", 1, p1[0] == 255 && abs((int)p1[1] - 64) <= 1 && p1[2] == 0);
                EXPECT("cold compile-only: M pipeline renders expected pixels", 1, abs((int)pm[0] - 128) <= 1 && abs((int)pm[1] - 64) <= 1 && pm[2] == 255);
            }
        }
    } else if (!strcmp(mode, "--compile-only-warm")) {
        // Plant an obsolete plain file, an obsolete pulling-base file (like an aborted prebuild left behind when DM_PSO_PREBUILD=0, #4075),
        // and a stale prebuilt.tsv beside the live files from cold run so warm_start() -> prepare_prebuild() sweeps them automatically.
        NSArray<NSString *> *live = [[NSFileManager.defaultManager contentsOfDirectoryAtPath:arch error:nil]
            filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4a'"]];
        EXPECT("warm compile-only: cold run left live archive files", 1, live.count >= 1);
        NSString *obs = [arch stringByAppendingPathComponent:@"99999-1.mtl4a"];
        NSString *obsp = [arch stringByAppendingPathComponent:@"p99998.mtl4a"];
        NSString *stale_stamp = [arch stringByAppendingPathComponent:@"prebuilt.tsv"];
        if (live.count) {
            EXPECT("warm compile-only: copied obsolete fixture", 1,
                   [NSFileManager.defaultManager copyItemAtPath:[arch stringByAppendingPathComponent:live[0]] toPath:obs error:nil]);
            EXPECT("warm compile-only: copied obsolete pulling fixture", 1,
                   [NSFileManager.defaultManager copyItemAtPath:[arch stringByAppendingPathComponent:live[0]] toPath:obsp error:nil]);
            uint64_t dead_key = 0xdeadbeefcafebabeull, dead_key2 = 0xdeadbeefcafebabfull;
            NSData *dk = [NSData dataWithBytes:&dead_key length:sizeof dead_key];
            NSData *dk2 = [NSData dataWithBytes:&dead_key2 length:sizeof dead_key2];
            EXPECT("warm compile-only: wrote obsolete index", 1, arch_keys_write(arch_keys_path(obs), dk, 1));
            EXPECT("warm compile-only: wrote obsolete pulling index", 1, arch_keys_write(arch_keys_path(obsp), dk2, 1));
            EXPECT("warm compile-only: wrote stale stamp", 1, [@"chain\toldchain\ndepth\tnear=-w\npairs\t0\t0000000000000000\nlibs\tall\n" writeToFile:stale_stamp atomically:YES encoding:NSUTF8StringEncoding error:nil]);
        }
        warm_start();
        EXPECT("warm compile-only: active", 1, atomic_load(&g_warm_compile_only));
        EXPECT("warm compile-only: 0 bases compiled", 0, atomic_load(&g_warm_compiled));
        EXPECT("warm compile-only: all 5 archiveable rows hit g_arch_ix", 5, atomic_load(&g_warm_arch_hits));
        EXPECT("warm compile-only: warm_keys.bin skips loading archiveable shaders (only 1 depth-only vs loaded)", 1, g_warm_shaders == 1);
        EXPECT("warm compile-only: 0 MTL4Archive state instantiations", 0, atomic_load(&g_arch_asks));
        EXPECT("warm compile-only: 0 specializations", 0, g_pb_spec);
        EXPECT("warm compile-only: retains no bases/compute/mesh in RAM", 1, g_pbase.n == 0 && g_cps.n == 0 && g_pso_mtk.n == 0);
        warm_claim();
        EXPECT("warm compile-only: cached non-archiveable depth-only row still hydrates upfront", 1, g_pso.n == 1 && g_warm_claim_rps == 1);
        EXPECT("warm compile-only: triggers arch_sweep", 1, atomic_load(&g_sweep_warm));
        EXPECT("warm compile-only: DM_PSO_PREBUILD=0 sets full sweep without pair walk", 3, atomic_load(&g_sweep_pairs));
        EXPECT("warm compile-only: arch_sweep retired unused obsolete plain file", 0, [NSFileManager.defaultManager fileExistsAtPath:obs]);
        EXPECT("warm compile-only: arch_sweep retired unused obsolete pulling file", 0, [NSFileManager.defaultManager fileExistsAtPath:obsp]);
        EXPECT("warm compile-only: arch_sweep unlinked stale prebuilt.tsv", 0, [NSFileManager.defaultManager fileExistsAtPath:stale_stamp]);
        for (NSString *lf in live)
            EXPECT("warm compile-only: arch_sweep preserved live file", 1, [NSFileManager.defaultManager fileExistsAtPath:[arch stringByAppendingPathComponent:lf]]);
    } else if (!strcmp(mode, "--compile-only-lowuse")) {
        // Low-use compaction via compact_low.tsv (#4216): warm_keys.bin must fall back for manifests referencing a listed
        // file, recapture its live entries into a new file, unlink the old file and compact_low.tsv, and leave warm_keys.bin ready.
        NSArray<NSString *> *run_files = [[NSFileManager.defaultManager contentsOfDirectoryAtPath:arch error:nil]
            filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4a' AND NOT self BEGINSWITH 'p'"]];
        EXPECT("lowuse compile-only: has plain run file", 1, run_files.count >= 1);
        if (run_files.count) {
            NSString *old_name = run_files[0];
            NSString *old_path = [arch stringByAppendingPathComponent:old_name];
            NSString *low_path = [arch stringByAppendingPathComponent:@"compact_low.tsv"];
            EXPECT("lowuse compile-only: wrote compact_low.tsv", 1, [[old_name stringByAppendingString:@"\n"] writeToFile:low_path atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            warm_start();
            EXPECT("lowuse compile-only: arch_compact_pick enabled compaction from compact_low.tsv", 1, g_compact_enabled);
            EXPECT("lowuse compile-only: bypassed warm_keys.bin and recaptured entries", 1, atomic_load(&g_compacted) >= 1 && atomic_load(&g_warm_compiled) >= 1);
            EXPECT("lowuse compile-only: no compaction failure", 0, atomic_load(&g_compact_bad));
            EXPECT("lowuse compile-only: removed old compacted file and keys", 0,
                   [NSFileManager.defaultManager fileExistsAtPath:old_path] || [NSFileManager.defaultManager fileExistsAtPath:arch_keys_path(old_path)]);
            EXPECT("lowuse compile-only: removed compact_low.tsv", 0, [NSFileManager.defaultManager fileExistsAtPath:low_path]);
        }
    } else if (!strcmp(mode, "--compile-only-lowuse-after")) {
        // The start after low-use compaction must hit warm_keys.bin cleanly with 0 compiles and 0 compaction.
        warm_start();
        EXPECT("lowuse-after compile-only: no compaction", 0, g_compact_enabled);
        EXPECT("lowuse-after compile-only: 0 compiles", 0, atomic_load(&g_warm_compiled));
        EXPECT("lowuse-after compile-only: warm_keys.bin skips loading archiveable shaders", 1, g_warm_shaders == 1);
    } else if (!strcmp(mode, "--compile-only-compact")) {
        // Force compaction over the plain run files from the earlier run, verifying compile-only recaptures and replaces them.
        pso4_init();
        NSArray<NSString *> *run_files = [[NSFileManager.defaultManager contentsOfDirectoryAtPath:arch error:nil]
            filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4a' AND NOT self BEGINSWITH 'p'"]];
        EXPECT("compact compile-only: has plain run file", 1, run_files.count >= 1);
        if (run_files.count) {
            NSMutableArray<NSString *> *paths = [NSMutableArray array];
            for (NSString *n in run_files) [paths addObject:[arch stringByAppendingPathComponent:n]];
            g_compact_files = paths; g_compact_enabled = 1;
            g_compact_state = calloc(paths.count + 1, 1);
            for (NSUInteger i = 0; i < paths.count; i++) g_compact_state[i] = 1;
            warm_load_begin();
            g_warm_t0 = bp_now();
            atomic_store(&g_warm_compile_only, 1);
            atomic_store(&g_warm_running, 1);
            long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[manifest], &lines);
            warm_prepare(tasks, lines);
            warm_finish();
            EXPECT("compact compile-only: recaptured compacted entries", 1, atomic_load(&g_compacted) >= 1);
            EXPECT("compact compile-only: no compaction failure", 0, atomic_load(&g_compact_bad));
            EXPECT("compact compile-only: removed old compacted file", 0, [NSFileManager.defaultManager fileExistsAtPath:paths[0]]);
            uint64_t cps_built0 = g_cps_built;
            NvShader *cs = shader_get(@"warm-cs", 5);
            EXPECT("compact compile-only: compute shader serves from newly adopted compacted archive with 0 compiles",
                   1, cs && dispatch_pso(cs) != nil && g_cps_built == cps_built0);
        }
    } else if (!strcmp(mode, "--compile-only-miss")) {
        // Delete all .mtl4a/.keys files while leaving warm_keys.bin intact: warm_keys_verify_hit must detect the
        // missing archive entries, fall back to full warm_prepare, and recompile every render, compute and mesh pipeline (#4007).
        for (NSString *n in [NSFileManager.defaultManager contentsOfDirectoryAtPath:arch error:nil])
            if ([n hasSuffix:@".mtl4a"] || [n hasSuffix:@".keys"])
                [NSFileManager.defaultManager removeItemAtPath:[arch stringByAppendingPathComponent:n] error:nil];
        EXPECT("miss compile-only: warm_keys.bin still present", 1, [NSFileManager.defaultManager fileExistsAtPath:[arch stringByAppendingPathComponent:@"warm_keys.bin"]]);
        warm_start();
        EXPECT("miss compile-only: fell back to full scan and recompiled all 5", 5, atomic_load(&g_warm_compiled));
        EXPECT("miss compile-only: 0 cached hits on missing archives", 0, atomic_load(&g_warm_arch_hits));
    } else if (!strcmp(mode, "--compile-only-busy")) {
        // Under fn_claim contention longer than g_fn_wait_ms, compile-only warm_prepare must defer and capture rather than
        // falling back to an uncaptured plain_rps build; when a direct non-deferred capture falls back (cap == 0), g_warm_compiled must not count it (#4007).
        pso4_init();
        NvShader *vs = shader_load(@"warm-vs", 0, 0), *fs = shader_load(@"warm-fs", 1, 0);
        EXPECT("busy compile-only: shaders loaded", 1, vs && fs);
        if (vs && fs) {
            state_reset(); memset(g_pass.cfmt, 0, sizeof g_pass.cfmt);
            g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm; g_pass.samples = 1; S.chmask.mask = 15;
            pso_key k0; pso_key_fill(&k0, vs, fs, g_pass.cfmt, 0, 0, 1, 0);
            MTLRenderPipelineDescriptor *rd = pso_desc(&k0, vs, fs, nil, 0);
            MTL4RenderPipelineDescriptor *b4 = pso_desc4(rd, !pso_whole_direct(rd), pso_off(&k0, fs, 0));
            uint64_t fk[3], *fkp = fk; int fn = fn_ids(b4, fk);
            EXPECT("busy compile-only: vertex fn claimed", 1, fn == 1 && fn_claim(fk, fn, 0));
            int saved_wait = g_fn_wait_ms; g_fn_wait_ms = 50;
            int plain0 = atomic_load(&g_fn_plain);
            uint64_t pb0 = g_pb_built;
            NSString *one_path = [dir stringByAppendingPathComponent:@"busy_one.tsv"];
            EXPECT("busy compile-only: single-row manifest written", 1, [row(&k0, 0) writeToFile:one_path atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            warm_load_begin(); g_warm_t0 = bp_now();
            atomic_store(&g_warm_compile_only, 1); atomic_store(&g_warm_running, 1);
            long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[one_path], &lines);
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 200 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fn_release(fkp, fn); });
            warm_prepare(tasks, lines);
            warm_finish();
            EXPECT("busy compile-only: deferred instead of plain fallback", plain0, atomic_load(&g_fn_plain));
            EXPECT("busy compile-only: captured into archive once released", 1, atomic_load(&g_warm_compiled));
            EXPECT("busy compile-only: g_pb_built counts captured base", pb0 + 1, g_pb_built);
            EXPECT("busy compile-only: adopted into g_arch_ix", 1, arch_index_has(b4, 0, NULL, NULL));

            // Now force a non-deferred fn_claim timeout (cap == 0 plain fallback): g_warm_compiled and g_pb_built must not count it.
            EXPECT("uncaptured compile-only: vertex fn claimed", 1, fn_claim(fk, fn, 0));
            uint64_t wc0 = atomic_load(&g_warm_compiled), pbu0 = g_pb_built, rps0 = g_warm_rps;
            int plain1 = atomic_load(&g_fn_plain);
            warm_compile_capture(1, b4, 0, 0, nil, 0);
            fn_release(fk, fn);
            g_fn_wait_ms = saved_wait;
            EXPECT("uncaptured compile-only: fell back to plain_rps", plain1 + 1, atomic_load(&g_fn_plain));
            EXPECT("uncaptured compile-only: g_warm_compiled ignores cap==0", wc0, atomic_load(&g_warm_compiled));
            EXPECT("uncaptured compile-only: g_pb_built ignores cap==0", pbu0, g_pb_built);
            EXPECT("uncaptured compile-only: row still processed", rps0 + 1, g_warm_rps);
        }
    } else if (!strcmp(mode, "--compile-only-progress-cold") || !strcmp(mode, "--compile-only-progress-partial")) {
        // Multi-list warm_start() under warm_keys.bin (#4122):
        // - cold: 3 lists (pso_user.tsv: 2 rows, seed pso_manifest.tsv: 3 rows including 1 non-archiveable depth-only row,
        //   downloaded pso_manifest.tsv.gz: 1 row -> 6 total) must drive one unified progress bar (total=6, 0<=done<=6,
        //   no close/reopen between lists).
        // - partial: seed + downloaded hit warm_keys.bin (3 cached lines + 1 cached non-archiveable row), while modified
        //   pso_user.tsv has 1 unarchived compute row (total=2 < cached_lines=3): progress must start at 0 of 2, stay
        //   in bounds, and still show instead of computing a negative ETA.
        // - standalone: warm_prepare(tasks, 1) with pre-seeded g_warm_done=50 must report 0..1 of 1.
        NSString *multi = [arch stringByAppendingPathComponent:@"multi_lists"];
        NSString *seed_dir = [multi stringByAppendingPathComponent:@"seed"];
        NSString *dl_dir = [multi stringByAppendingPathComponent:@"dl"];
        NSString *save_dir = [dl_dir stringByAppendingPathComponent:@"save"];
        [NSFileManager.defaultManager createDirectoryAtPath:seed_dir withIntermediateDirectories:YES attributes:nil error:nil];
        [NSFileManager.defaultManager createDirectoryAtPath:save_dir withIntermediateDirectories:YES attributes:nil error:nil];
        NSString *shmap_file = [seed_dir stringByAppendingPathComponent:@"shader_map.tsv"];
        NSString *seed_file = [seed_dir stringByAppendingPathComponent:@"pso_manifest.tsv"];
        NSString *user_file = [multi stringByAppendingPathComponent:@"pso_user.tsv"];
        NSString *dl_file = [dl_dir stringByAppendingPathComponent:@"pso_manifest.tsv.gz"];
        NSString *shmap_txt = @"warm-vs\tvertex\nwarm-fs\tpixel\nwarm-ms\tmesh\nwarm-cs\tcompute\n";
        EXPECT("progress multi: wrote shader_map.tsv", 1, [shmap_txt writeToFile:shmap_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
        g_shmap_path = shmap_file;
        unsetenv("DM_PSO_MANIFEST");
        setenv("DM_PSO_USER", user_file.UTF8String, 1);
        setenv("DM_SAVE", save_dir.UTF8String, 1);

        pso_key k0 = {0}, k1 = {0}, k2 = {0}, k3 = {0}, k_depth = {0};
        k0.cfmt[0] = MTLPixelFormatRGBA8Unorm; k0.samples = 1; k0.chmask = 15;
        k1 = k0; k1.chmask = 2;
        k2 = k0; k2.chmask = 7;
        k3 = k0; k3.chmask = 1;
        k_depth.dfmt = MTLPixelFormatDepth32Float; k_depth.samples = 1;
        NvShader *vs_k = [NvShader new], *ms_k = [NvShader new], *fs_k = [NvShader new];
        strcpy(vs_k->key, "warm-vs"); strcpy(ms_k->key, "warm-ms"); ms_k->stage = 4; strcpy(fs_k->key, "warm-fs"); fs_k->stage = 1;
        pso_skey sk_depth = {0}, sk_ms = {0}; char h_depth[sizeof(pso_skey) * 2 + 1], h_ms[sizeof(pso_skey) * 2 + 1];
        pso_skey_from(&k_depth, vs_k, nil, 0, NULL, &sk_depth); pso_skey_hex(&sk_depth, h_depth);
        pso_key km = {0}; km.cfmt[0] = MTLPixelFormatRGBA8Unorm; km.samples = 1; km.chmask = 15;
        pso_skey_from(&km, ms_k, fs_k, 0, NULL, &sk_ms); pso_skey_hex(&sk_ms, h_ms);

        if (!strcmp(mode, "--compile-only-progress-cold")) {
            NSString *user_txt = [NSString stringWithFormat:@"%@%@", row(&k0, 0), row(&k1, 0)];
            NSString *seed_txt = [NSString stringWithFormat:@"%@R\t%s\nM\t-\t%s\n", row(&k2, 0), h_depth, h_ms];
            NSString *dl_txt = row(&k3, 0);
            EXPECT("progress cold: wrote user list", 1, [user_txt writeToFile:user_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            EXPECT("progress cold: wrote seed list", 1, [seed_txt writeToFile:seed_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            EXPECT("progress cold: wrote dl list", 1, [dl_txt writeToFile:dl_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            pso4_init();
            NvShader *vs = shader_load(@"warm-vs", 0, 0), *fs = shader_load(@"warm-fs", 1, 0);
            EXPECT("progress cold: shaders loaded", 1, vs && fs);
            if (vs && fs) {
                state_reset(); memset(g_pass.cfmt, 0, sizeof g_pass.cfmt);
                g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm; g_pass.samples = 1; S.chmask.mask = 15;
                pso_key kb; pso_key_fill(&kb, vs, fs, g_pass.cfmt, 0, 0, 1, 0);
                MTLRenderPipelineDescriptor *rd = pso_desc(&kb, vs, fs, nil, 0);
                MTL4RenderPipelineDescriptor *b4 = pso_desc4(rd, 1, pso_off(&kb, fs, 0));
                uint64_t fk[3], *fkp = fk; int fn = fn_ids(b4, fk);
                EXPECT("progress cold: claimed vertex fn", 1, fn == 1 && fn_claim(fk, fn, 0));
                test_prog_reset(6);
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 650 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fn_release(fkp, fn); });
                warm_start();
                os_unfair_lock_lock(&g_test_prog_lock);
                prog_rec_t rec = g_test_prog;
                os_unfair_lock_unlock(&g_test_prog_lock);
                EXPECT("progress cold: showed progress screen", 1, rec.show_calls >= 1);
                EXPECT("progress cold: closed progress screen once", 1, rec.hide_calls);
                EXPECT("progress cold: never reopened after close between lists", 0, rec.show_after_hide);
                EXPECT("progress cold: every update used unified total 6", 0, rec.total_bad);
                EXPECT("progress cold: done never exceeded total or went negative", 0, rec.out_of_bounds);
                EXPECT("progress cold: done stayed monotonic across all 3 lists", 0, rec.monotonic_bad);
                EXPECT("progress cold: final hide reported 6 of 6", 1, rec.hide_done == 6 && rec.hide_total == 6);
                EXPECT("progress cold: wrote warm_keys.bin", 1, [NSFileManager.defaultManager fileExistsAtPath:[arch stringByAppendingPathComponent:@"warm_keys.bin"]]);
            }
        } else {
            // Seed (2 archiveable + 1 non-archiveable) and dl (1 archiveable) hit warm_keys.bin -> cached_lines == 3,
            // cached_na_datas has 1 depth-only row; modified user list has 1 unarchived compute row -> total == 2 (< cached_lines).
            EXPECT("progress partial: wrote modified user list", 1, [@"C\twarm-cs\n" writeToFile:user_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            pso4_init();
            NvShader *cs = shader_load(@"warm-cs", 5, 0);
            EXPECT("progress partial: compute shader loaded", 1, cs != nil);
            if (cs) {
                MTL4FunctionDescriptor *fd = fn4_of_b(cs->fn, FN_OFF_BORDER | FN_OFF_SPARSE);
                MTL4ComputePipelineDescriptor *cd = [MTL4ComputePipelineDescriptor new]; cd.computeFunctionDescriptor = fd;
                uint64_t fk[3], *fkp = fk; int fn = fn_ids(cd, fk);
                EXPECT("progress partial: claimed compute fn", 1, fn == 1 && fn_claim(fk, fn, 0));
                test_prog_reset(2);
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 650 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fn_release(fkp, fn); });
                warm_start();
                os_unfair_lock_lock(&g_test_prog_lock);
                prog_rec_t rec = g_test_prog;
                os_unfair_lock_unlock(&g_test_prog_lock);
                EXPECT("progress partial: showed screen even with cached_lines > total", 1, rec.show_calls >= 1);
                EXPECT("progress partial: closed screen once", 1, rec.hide_calls);
                EXPECT("progress partial: never reopened between na_tasks and scan_files", 0, rec.show_after_hide);
                EXPECT("progress partial: every update used live total 2 (na + scan)", 0, rec.total_bad);
                EXPECT("progress partial: done stayed within 0..2 despite cached_lines=3", 0, rec.out_of_bounds);
                EXPECT("progress partial: done stayed monotonic", 0, rec.monotonic_bad);
                EXPECT("progress partial: final hide reported 2 of 2", 1, rec.hide_done == 2 && rec.hide_total == 2);

                // Also verify standalone warm_prepare() when g_warm_done starts non-zero.
                NSString *solo_file = [multi stringByAppendingPathComponent:@"solo.tsv"];
                EXPECT("progress solo: wrote single-row list", 1, [@"C\twarm-cs\n" writeToFile:solo_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
                nvn_hm_clear(&g_arch_ix, NULL); nvn_hm_clear(&g_arch_ix3, NULL); g_arch4 = nil; g_arch4p = nil;
                warm_load_begin();
                atomic_store(&g_warm_done, 50);
                atomic_store(&g_warm_compile_only, 1);
                atomic_store(&g_warm_running, 1);
                long solo_lines = 0;
                NSArray<WarmTask *> *solo_tasks = warm_parse(@[solo_file], &solo_lines);
                EXPECT("progress solo: parsed 1 row", 1, solo_lines);
                EXPECT("progress solo: claimed compute fn", 1, fn_claim(fk, fn, 0));
                test_prog_reset(1);
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 650 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fn_release(fkp, fn); });
                warm_prepare(solo_tasks, solo_lines);
                warm_finish();
                os_unfair_lock_lock(&g_test_prog_lock);
                rec = g_test_prog;
                os_unfair_lock_unlock(&g_test_prog_lock);
                EXPECT("progress solo: showed screen despite pre-seeded g_warm_done=50", 1, rec.show_calls >= 1);
                EXPECT("progress solo: closed screen once", 1, rec.hide_calls);
                EXPECT("progress solo: every update used total 1", 0, rec.total_bad);
                EXPECT("progress solo: done stayed within 0..1", 0, rec.out_of_bounds);
                EXPECT("progress solo: final hide reported 1 of 1", 1, rec.hide_done == 1 && rec.hide_total == 1);
            }
        }
    } else if (!strcmp(mode, "--compile-only-pm-cold") || !strcmp(mode, "--compile-only-pm-warm")) {
        // Pool-marked compute C row in compile-only mode (#4162): cold compiles both marks-on and marks-off variants,
        // same-session probe and steady dispatches hit with 0 compiles, warm hits warm_keys.bin and arch_sweep keeps the file.
        NSString *pm_manifest = [arch stringByAppendingPathComponent:@"pm_manifest.tsv"];
        if (!strcmp(mode, "--compile-only-pm-cold")) {
            EXPECT("pm compile-only cold: wrote manifest", 1, [@"C\twarm-cs-pm\n" writeToFile:pm_manifest atomically:YES encoding:NSUTF8StringEncoding error:nil]);
        }
        setenv("DM_PSO_MANIFEST", pm_manifest.UTF8String, 1);
        g_shmap = @{@"warm-cs-pm": @"compute"}.mutableCopy;
        if (!strcmp(mode, "--compile-only-pm-cold")) {
            warm_start();
            EXPECT("pm compile-only cold: compiled both marks-on and marks-off variants", 2, atomic_load(&g_warm_compiled));
            EXPECT("pm compile-only cold: counted 1 done row and 2 compute pipelines", 1, atomic_load(&g_warm_done) == 1 && g_warm_cps == 2);
            EXPECT("pm compile-only cold: wrote warm_keys.bin", 1, [NSFileManager.defaultManager fileExistsAtPath:[arch stringByAppendingPathComponent:@"warm_keys.bin"]]);
            NvShader *cs_pm = shader_get(@"warm-cs-pm", 5);
            EXPECT("pm compile-only cold: loaded cs_pm", 1, cs_pm && cs_pm->rf.tex_pool);
            if (cs_pm) {
                if (!g_seen_buf) g_seen_buf = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
                uint64_t built0 = g_cps_built;
                atomic_store(&g_pm_on_until, 2);
                atomic_store(&g_cur_frame, 0);
                id<MTLComputePipelineState> p_on = dispatch_pso(cs_pm);
                atomic_store(&g_cur_frame, 5);
                id<MTLComputePipelineState> p_off = dispatch_pso(cs_pm);
                EXPECT("pm compile-only cold: same-session probe and steady dispatches hit archive with 0 compiles", 1, p_on && p_off && p_on != p_off && g_cps_built == built0);
            }
        } else {
            NSArray<NSString *> *live = [[NSFileManager.defaultManager contentsOfDirectoryAtPath:arch error:nil]
                filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4a'"]];
            EXPECT("pm compile-only warm: cold run left archive file", 1, live.count >= 1);
            NSString *obs = [arch stringByAppendingPathComponent:@"99999-1.mtl4a"];
            if (live.count) {
                EXPECT("pm compile-only warm: planted obsolete file", 1,
                       [NSFileManager.defaultManager copyItemAtPath:[arch stringByAppendingPathComponent:live[0]] toPath:obs error:nil]);
                uint64_t dead_key = 0xdeadbeef00004162ull;
                EXPECT("pm compile-only warm: wrote obsolete index", 1, arch_keys_write(arch_keys_path(obs), [NSData dataWithBytes:&dead_key length:sizeof dead_key], 1));
            }
            warm_start();
            EXPECT("pm compile-only warm: 0 compiles", 0, atomic_load(&g_warm_compiled));
            EXPECT("pm compile-only warm: both variants hit via warm_keys.bin without loading shaders", 1, atomic_load(&g_warm_arch_hits) == 2 && g_warm_shaders == 0);
            EXPECT("pm compile-only warm: arch_sweep retired obsolete file", 0, [NSFileManager.defaultManager fileExistsAtPath:obs]);
            for (NSString *lf in live)
                EXPECT("pm compile-only warm: arch_sweep preserved steady-frame compute archive file", 1, [NSFileManager.defaultManager fileExistsAtPath:[arch stringByAppendingPathComponent:lf]]);
        }
    } else if (!strncmp(mode, "--compile-only-dedup-", 21)) {
        // Cross-list and file-hash deduplication under warm_keys.bin (#4215).
        NSString *multi = [arch stringByAppendingPathComponent:@"dedup_lists"];
        NSString *seed_dir = [multi stringByAppendingPathComponent:@"seed"];
        NSString *dl_dir = [multi stringByAppendingPathComponent:@"dl"];
        NSString *save_dir = [dl_dir stringByAppendingPathComponent:@"save"];
        [NSFileManager.defaultManager createDirectoryAtPath:seed_dir withIntermediateDirectories:YES attributes:nil error:nil];
        [NSFileManager.defaultManager createDirectoryAtPath:save_dir withIntermediateDirectories:YES attributes:nil error:nil];
        NSString *shmap_file = [seed_dir stringByAppendingPathComponent:@"shader_map.tsv"];
        NSString *seed_file = [seed_dir stringByAppendingPathComponent:@"pso_manifest.tsv"];
        NSString *user_file = [multi stringByAppendingPathComponent:@"pso_user.tsv"];
        NSString *dl_file = [dl_dir stringByAppendingPathComponent:@"pso_manifest.tsv.gz"];
        NSString *shmap_txt = @"warm-vs\tvertex\nwarm-fs\tpixel\nwarm-ms\tmesh\nwarm-cs\tcompute\n";
        EXPECT("dedup: wrote shader_map.tsv", 1, [shmap_txt writeToFile:shmap_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
        g_shmap_path = shmap_file;
        unsetenv("DM_PSO_MANIFEST");
        setenv("DM_PSO_USER", user_file.UTF8String, 1);
        setenv("DM_SAVE", save_dir.UTF8String, 1);

        pso_key k0 = {0}, k1 = {0}, k2 = {0}, k_depth = {0};
        k0.cfmt[0] = MTLPixelFormatRGBA8Unorm; k0.samples = 1; k0.chmask = 15;
        k1 = k0; k1.chmask = 2;
        k2 = k0; k2.chmask = 7;
        k_depth.dfmt = MTLPixelFormatDepth32Float; k_depth.samples = 1;
        NvShader *vs_k = [NvShader new], *ms_k = [NvShader new], *fs_k = [NvShader new];
        strcpy(vs_k->key, "warm-vs"); strcpy(ms_k->key, "warm-ms"); ms_k->stage = 4; strcpy(fs_k->key, "warm-fs"); fs_k->stage = 1;
        pso_skey sk_depth = {0}, sk_ms = {0}; char h_depth[sizeof(pso_skey) * 2 + 1], h_ms[sizeof(pso_skey) * 2 + 1];
        pso_skey_from(&k_depth, vs_k, nil, 0, NULL, &sk_depth); pso_skey_hex(&sk_depth, h_depth);
        pso_key km = {0}; km.cfmt[0] = MTLPixelFormatRGBA8Unorm; km.samples = 1; km.chmask = 15;
        pso_skey_from(&km, ms_k, fs_k, 0, NULL, &sk_ms); pso_skey_hex(&sk_ms, h_ms);
        NSString *seed_txt = [NSString stringWithFormat:@"%@R\t%s\nM\t-\t%s\n", row(&k0, 0), h_depth, h_ms];

        if (!strcmp(mode, "--compile-only-dedup-cold")) {
            NSString *user_txt = [NSString stringWithFormat:@"%@R\t%s\n%@", row(&k0, 0), h_depth, row(&k1, 0)];
            EXPECT("dedup cold: wrote seed", 1, [seed_txt writeToFile:seed_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            EXPECT("dedup cold: wrote identical dl", 1, [seed_txt writeToFile:dl_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            EXPECT("dedup cold: wrote overlapping user", 1, [user_txt writeToFile:user_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            warm_start();
            EXPECT("dedup cold: prepares 4 unique rows across 3 lists (not 9)", 4, atomic_load(&g_warm_done));
            EXPECT("dedup cold: compiles 2 R (a whole pipeline for each color variant) + 1 M", 3, atomic_load(&g_warm_compiled));
            warm_claim();
            EXPECT("dedup cold: hydrates depth-only R row once", 1, g_pso.n == 1 && g_warm_claim_rps == 1);
            EXPECT("dedup cold: saves 2 warm_keys records (identical dl skipped)", 2, (int)warm_keys_load().count);
        } else if (!strcmp(mode, "--compile-only-dedup-warm")) {
            warm_start();
            EXPECT("dedup warm: 0 compiles", 0, atomic_load(&g_warm_compiled));
            EXPECT("dedup warm: counts 4 unique rows (3 cached arch + 1 cached depth-only)", 4, atomic_load(&g_warm_done));
            EXPECT("dedup warm: counts 3 unique arch_hits (identical dl not double-counted)", 3, atomic_load(&g_warm_arch_hits));
            EXPECT("dedup warm: loads only 1 shader for cached depth-only row", 1, g_warm_shaders);
            warm_claim();
            EXPECT("dedup warm: hydrates depth-only R row once", 1, g_pso.n == 1 && g_warm_claim_rps == 1);
        } else if (!strcmp(mode, "--compile-only-dedup-dl-update")) {
            // Downloaded list adds 1 new compute row on top of seed's 3 rows: seed hits cache, dl prepares only its 1-row delta,
            // and user re-deduplicates against seed+dl (preparing only k1; warm-ms from seed is never loaded).
            NSString *dl_txt = [seed_txt stringByAppendingString:@"C\twarm-cs\n"];
            EXPECT("dedup dl-update: wrote updated dl", 1, [dl_txt writeToFile:dl_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            warm_start();
            EXPECT("dedup dl-update: compiles only the 1 new compute row", 1, atomic_load(&g_warm_compiled));
            EXPECT("dedup dl-update: counts 5 unique rows total", 5, atomic_load(&g_warm_done));
            EXPECT("dedup dl-update: counts 1 compute and 1 mesh pipeline", 1, g_warm_cps == 1 && g_warm_mps == 1);
            EXPECT("dedup dl-update: never loads warm-ms from cached seed", 1, g_warm_shaders <= 3);
            EXPECT("dedup dl-update: saves 3 warm_keys records (seed, dl, user)", 3, (int)warm_keys_load().count);
        } else if (!strcmp(mode, "--compile-only-dedup-covered")) {
            // User list becomes a strict subset of seed + dl (different bytes/hash from both): caches as a 0-row record.
            NSString *user_txt = [NSString stringWithFormat:@"%@C\twarm-cs\n", row(&k0, 0)];
            EXPECT("dedup covered: wrote subset user", 1, [user_txt writeToFile:user_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            warm_start();
            EXPECT("dedup covered: 0 compiles", 0, atomic_load(&g_warm_compiled));
            EXPECT("dedup covered: counts 4 unique rows", 4, atomic_load(&g_warm_done));
            EXPECT("dedup covered: loads only 1 shader (cached depth-only)", 1, g_warm_shaders);
            EXPECT("dedup covered: saves 3 records including 0-row user record", 3, (int)warm_keys_load().count);
        } else if (!strcmp(mode, "--compile-only-dedup-covered-hit")) {
            warm_start();
            EXPECT("dedup covered-hit: 0 compiles", 0, atomic_load(&g_warm_compiled));
            EXPECT("dedup covered-hit: counts 4 unique rows", 4, atomic_load(&g_warm_done));
            EXPECT("dedup covered-hit: counts 3 unique arch_hits", 3, atomic_load(&g_warm_arch_hits));
            EXPECT("dedup covered-hit: loads only 1 shader (cached depth-only)", 1, g_warm_shaders);
        } else if (!strcmp(mode, "--compile-only-dedup-prior-changed")) {
            // Downloaded list drops C\twarm-cs\n (replacing it with k2) while user list (k0 + C\twarm-cs\n) stays unchanged:
            // user's dependent record hash must invalidate so C\twarm-cs\n is prepared from user.
            NSString *dl_txt = [seed_txt stringByAppendingString:row(&k2, 0)];
            EXPECT("dedup prior-changed: rewrote dl without compute row", 1, [dl_txt writeToFile:dl_file atomically:YES encoding:NSUTF8StringEncoding error:nil]);
            warm_start();
            EXPECT("dedup prior-changed: compiles only the new color variant", 1, atomic_load(&g_warm_compiled));
            EXPECT("dedup prior-changed: invalidated user record and prepared compute row", 1, g_warm_cps);
            EXPECT("dedup prior-changed: counts 5 unique rows", 5, atomic_load(&g_warm_done));
            EXPECT("dedup prior-changed: counts 3 unique arch_hits", 3, atomic_load(&g_warm_arch_hits));
        }
    }
    printf("t_pso_warm %s: %d checks, %d failed\n", mode, checks, failed);
    return failed != 0;
}

static void run_compile_only_suite(const char *self_path, NSString *dir) {
    char arch_tmpl[] = "/tmp/t_pso_warm_arch.XXXXXX";
    if (!mkdtemp(arch_tmpl)) { EXPECT("compile-only archive dir", 1, 0); return; }
    NSString *arch = @(arch_tmpl);
    for (NSString *mode in @[@"--compile-only-cold", @"--compile-only-warm", @"--compile-only-lowuse", @"--compile-only-lowuse-after", @"--compile-only-compact", @"--compile-only-miss"]) {
        NSTask *t = [NSTask new];
        t.executableURL = [NSURL fileURLWithPath:@(self_path)];
        t.arguments = @[mode, dir, arch];
        NSError *err = nil;
        int ok = [t launchAndReturnError:&err];
        if (ok) [t waitUntilExit];
        EXPECT(mode.UTF8String, 0, ok ? t.terminationStatus : 1);
    }
    [NSFileManager.defaultManager removeItemAtPath:arch error:nil];
    char busy_tmpl[] = "/tmp/t_pso_warm_busy.XXXXXX";
    if (!mkdtemp(busy_tmpl)) { EXPECT("compile-only busy archive dir", 1, 0); return; }
    NSString *busy_arch = @(busy_tmpl);
    NSTask *bt = [NSTask new];
    bt.executableURL = [NSURL fileURLWithPath:@(self_path)];
    bt.arguments = @[@"--compile-only-busy", dir, busy_arch];
    NSError *berr = nil;
    int bok = [bt launchAndReturnError:&berr];
    if (bok) [bt waitUntilExit];
    EXPECT("--compile-only-busy", 0, bok ? bt.terminationStatus : 1);
    [NSFileManager.defaultManager removeItemAtPath:busy_arch error:nil];
    char prog_tmpl[] = "/tmp/t_pso_warm_prog.XXXXXX";
    if (!mkdtemp(prog_tmpl)) { EXPECT("compile-only progress archive dir", 1, 0); return; }
    NSString *prog_arch = @(prog_tmpl);
    for (NSString *mode in @[@"--compile-only-progress-cold", @"--compile-only-progress-partial"]) {
        NSTask *pt = [NSTask new];
        pt.executableURL = [NSURL fileURLWithPath:@(self_path)];
        pt.arguments = @[mode, dir, prog_arch];
        NSError *perr = nil;
        int pok = [pt launchAndReturnError:&perr];
        if (pok) [pt waitUntilExit];
        EXPECT(mode.UTF8String, 0, pok ? pt.terminationStatus : 1);
    }
    [NSFileManager.defaultManager removeItemAtPath:prog_arch error:nil];
    char pm_tmpl[] = "/tmp/t_pso_warm_pm.XXXXXX";
    if (!mkdtemp(pm_tmpl)) { EXPECT("compile-only pm archive dir", 1, 0); return; }
    NSString *pm_arch = @(pm_tmpl);
    for (NSString *mode in @[@"--compile-only-pm-cold", @"--compile-only-pm-warm"]) {
        NSTask *pmt = [NSTask new];
        pmt.executableURL = [NSURL fileURLWithPath:@(self_path)];
        pmt.arguments = @[mode, dir, pm_arch];
        NSError *pmerr = nil;
        int pmok = [pmt launchAndReturnError:&pmerr];
        if (pmok) [pmt waitUntilExit];
        EXPECT(mode.UTF8String, 0, pmok ? pmt.terminationStatus : 1);
    }
    [NSFileManager.defaultManager removeItemAtPath:pm_arch error:nil];
    char dedup_tmpl[] = "/tmp/t_pso_warm_dedup.XXXXXX";
    if (!mkdtemp(dedup_tmpl)) { EXPECT("compile-only dedup archive dir", 1, 0); return; }
    NSString *dedup_arch = @(dedup_tmpl);
    for (NSString *mode in @[@"--compile-only-dedup-cold", @"--compile-only-dedup-warm", @"--compile-only-dedup-dl-update",
                             @"--compile-only-dedup-covered", @"--compile-only-dedup-covered-hit", @"--compile-only-dedup-prior-changed"]) {
        NSTask *dt = [NSTask new];
        dt.executableURL = [NSURL fileURLWithPath:@(self_path)];
        dt.arguments = @[mode, dir, dedup_arch];
        NSError *derr = nil;
        int dok = [dt launchAndReturnError:&derr];
        if (dok) [dt waitUntilExit];
        EXPECT(mode.UTF8String, 0, dok ? dt.terminationStatus : 1);
    }
    [NSFileManager.defaultManager removeItemAtPath:dedup_arch error:nil];
}

int main(int argc, char **argv) { @autoreleasepool {
    alarm(60);   // A regression in owner/waiter progress must fail rather than hang the suite.
    if (argc == 4 && !strncmp(argv[1], "--compile-only-", 15))
        return run_compile_only_sub(argv[1], @(argv[2]), @(argv[3]));
    setenv("DM_PSO_ARCHIVE", "off", 1); setenv("DM_NVN_PREDICT", "0", 1);
    unsetenv("DM_NVN_HILITE"); unsetenv("DM_PSO_RECORD"); unsetenv("DM_PSO_USER"); unsetenv("DM_SAVE");
    char dir[] = "/tmp/t_pso_warm.XXXXXX"; if (!mkdtemp(dir)) return 1;
    mtl_init();
    if (!fixtures(@(dir))) { fprintf(stderr, "failed to compile synthetic shader fixtures\n"); [NSFileManager.defaultManager removeItemAtPath:@(dir) error:nil]; return 1; }
    // The prebuild tool's default workers: as many compiles as Metal runs at once, however few cores level 0 has
    EXPECT("prebuild tool workers: Metal's concurrent compiles", g_dev.maximumConcurrentCompilationTaskCount, compile_tasks());
    singleflight(@(dir));
    scenario(@(dir), 0); scenario(@(dir), 1);
    native_mesh(@(dir));
    geometry_reader(@(dir));
    budget_stop_case(@(dir));
    pool_mark_compute_case(@(dir));
    warm_order_case();
    if (g_comp4) run_compile_only_suite(argv[0], @(dir));
    const char *mode = getenv("DM_PSO_MTL4");
    if (mode) EXPECT("requested compiler path selected", strcmp(mode, "0") != 0, g_comp4 != nil);
    [NSFileManager.defaultManager removeItemAtPath:@(dir) error:nil];
    printf("t_pso_warm: %d checks, %d failed; %s\n", checks, failed, g_comp4 ? "Metal 4" : "MTLDevice");
    return failed != 0;
} }
