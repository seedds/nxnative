// The pipeline archive made offline and bundled with the app (DM_PSO_BUNDLE, pso_bundle_open / pso_bundle_covers in nvn_mtl.m), made here as build_ipa.sh makes it: tiny shader
// libraries and their reflection, a pair list, then dm/gfx/tools/pso_offline.py (metal-tt) for this Mac's GPU. Checks: the archive for this GPU opens and comes first among the files of
// bases without a vertex layout; with a matching stamp the prebuild builds only the pairs left to the device (a function with constants) and takes nothing from the compiler otherwise,
// and a draw of a covered pair takes its base from the bundle and captures nothing for the device's own archive;
// a stamp of another depth mode or other pairs runs the device's prebuild, which still takes the bundled bases it finds; an archive whose bases the probe does not find is not trusted;
// a folder without this GPU's file and a file that is no archive leave no archive; the compute shaders of the shader map have their pipelines in the archive (cps_new: nothing
// built), and a shader with function constants or not in the map is built as before; a pulling and a shadow-input library whose entry points the reflection names otherwise than
// the shader's own are loaded by those names (shader_load, pull_load, vin_fn), and the archive holds the base pre_desc makes of them.
// Without metal-tt (no Metal toolchain) it says so and passes
#include "../nvn/nvn_mtl.m"
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define EXPECT(name, want, ...) do { uint64_t w = (want), g = (__VA_ARGS__); checks++; if (w != g) { fprintf(stderr, "%s: expected %llu, got %llu\n", name, (unsigned long long)w, (unsigned long long)g); failed++; } } while (0)

static int sh(NSString *cmd) { int r = system(cmd.UTF8String); return WIFEXITED(r) ? WEXITSTATUS(r) : -1; }
static void put(NSString *path, NSString *text) { [NSFileManager.defaultManager createDirectoryAtPath:path.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil]; [text writeToFile:path atomically:YES encoding:NSUTF8StringEncoding error:nil]; }
static int lib(NSString *dir, NSString *name, NSString *src) {   // <dir>/<name>.metallib from MSL, with the SDK's compiler
    put([NSString stringWithFormat:@"%@/%@.metal", dir, name], src);
    return sh([NSString stringWithFormat:@"cd %@ && xcrun -sdk macosx metal -c %@.metal -o %@.air && xcrun -sdk macosx metallib %@.air -o %@.metallib && rm %@.metal %@.air", dir, name, name, name, name, name, name]);
}
static void reset_counts(void) { g_pre_done = g_pre_built = g_pre_archived = g_pre_skipped = g_pre_failed = 0; }

int main(void) { @autoreleasepool {
    char tmp[PATH_MAX]; snprintf(tmp, sizeof tmp, "%s/t_pso_bundle.XXXXXX", getenv("TMPDIR") ?: "/tmp"); if (!mkdtemp(tmp)) abort();
    NSString *root = @(tmp), *msl = [root stringByAppendingFormat:@"/msl/b-%s", DMSH_CHAIN], *tables = [root stringByAppendingPathComponent:@"tables"];
    NSString *bundle = [root stringByAppendingPathComponent:@"bundle"], *arch = [root stringByAppendingPathComponent:@"archive"];
    // A magic number alone cannot establish an archive: these are the known crash inputs, checked without calling Metal.
    NSString *bad = [root stringByAppendingPathComponent:@"bad.mtl4a"];
    const uint8_t magics[][4] = {{0xcf, 0xfa, 0xed, 0xfe}, {0xcb, 0xfe, 0xba, 0xbe}, {0xca, 0xfe, 0xba, 0xbe}, {0xca, 0xfe, 0xba, 0xbf}};
    for (unsigned i = 0; i < sizeof magics / sizeof magics[0]; i++) {
        [[NSData dataWithBytes:magics[i] length:4] writeToFile:bad atomically:YES];
        EXPECT("archive guard: bare magic refused", 0, arch_file_ok(bad));
        NSMutableData *header = [NSMutableData dataWithLength:32]; memcpy(header.mutableBytes, magics[i], 4); [header writeToFile:bad atomically:YES];
        EXPECT("archive guard: bare header refused", 0, arch_file_ok(bad));
    }
    // # cover padding sections are skipped by pre_parse and pre_parse_files, resetting on # kind: and isolating headerless later files (no Metal compiler needed).
    @autoreleasepool {
        NSString *cov = @"# kind: evidence\nv1\tf1\n# cover: single-stage padding pairs\nv1\tf2\n# kind: evidence\nv1\tfc\n# cover\nv1\tf3\n";
        EXPECT("cover: pre_parse skips # cover and resets on # kind:", 2, pre_parse(cov).count);
        EXPECT("cover: pre_parse_files isolates headerless second file", 2, pre_parse_files(@[@"# kind: evidence\nv1\tf1\n# cover: padding\nv1\tf2\n", @"v1\tfc\n"]).count);
        EXPECT("cover: pre_parse_files deduplicates across files", 1, pre_parse_files(@[@"v1\tf1\n", @"v1\tf1\n"]).count);
        EXPECT("cover: pre_parse_files deduplicates with extra columns", 1, pre_parse_files(@[@"v1\tf1\textra\n", @"v1\tf1\n"]).count);
        NSMutableSet<NSString *> *left = [NSMutableSet set];
        pre_parse_into(@"v1\tf1\textra\n# cover\nv1\tf2\n", nil, left);
        EXPECT("cover: pre_parse_into keys by vertex and pixel", 1, left.count == 1 && [left containsObject:pre_pair_key(@"v1", @"f1")] && ![left containsObject:pre_pair_key(@"v1", @"f2")]);
        NSMutableString *big1 = [NSMutableString string], *big2 = [NSMutableString string];
        for (int i = 0; i < 10000; i++) [big1 appendFormat:@"v%06d\tf%06d\n", i, i];
        for (int i = 10000; i < 20000; i++) [big2 appendFormat:@"v%06d\tf%06d\n", i, i];
        uint64_t t0 = bp_now();
        NSArray<NSArray<NSString *> *> *big_pairs = pre_parse_files(@[big1, big2]);
        uint64_t elapsed_ms = (bp_now() - t0) / 1000000ull;
        EXPECT("cover: pre_parse_files handles 20,000 distinct pairs linearly", 1, big_pairs.count == 20000 && elapsed_ms < 2000);
    }
    NSString *v = @"#include <metal_stdlib>\nusing namespace metal;\nstruct V { float4 p [[position]]; };\n"
        "vertex V main0(uint id [[vertex_id]]) { V o; float2 uv = float2((id << 1) & 2, id & 2); o.p = float4(uv * 2 - 1, 0, 1); return o; }\n"
        "vertex V main0_z(uint id [[vertex_id]]) { V o; float2 uv = float2((id << 1) & 2, id & 2); o.p = float4(uv * 2 - 1, 0.5, 1); return o; }\n";
    NSString *f = @"#include <metal_stdlib>\nusing namespace metal;\nfragment float4 main0() { return float4(%d, %d, 0, 1); }\n";
    NSString *fc = @"#include <metal_stdlib>\nusing namespace metal;\nconstant bool k [[function_constant(0)]];\nfragment float4 main0() { return is_function_constant_defined(k) ? float4(1) : float4(0); }\n";
    NSString *k = @"#include <metal_stdlib>\nusing namespace metal;\nkernel void main0(device uint *o [[buffer(0)]], uint i [[thread_position_in_grid]]) { o[i] = i * %d; }\n";
    NSString *kc = @"#include <metal_stdlib>\nusing namespace metal;\nconstant uint m [[function_constant(0)]];\n"
        "kernel void main0(device uint *o [[buffer(0)]], uint i [[thread_position_in_grid]]) { o[i] = is_function_constant_defined(m) ? m : i; }\n";
    [NSFileManager.defaultManager createDirectoryAtPath:msl withIntermediateDirectories:YES attributes:nil error:nil];
    if (lib(msl, @"v1_bp", v) || lib(msl, @"f1_b", [NSString stringWithFormat:f, 1, 0]) || lib(msl, @"f2_b", [NSString stringWithFormat:f, 0, 1]) || lib(msl, @"fc_b", fc) ||
        lib(msl, @"c1_b", [NSString stringWithFormat:k, 2]) || lib(msl, @"c2_b", [NSString stringWithFormat:k, 4]) ||
        lib(msl, @"c3_b", [NSString stringWithFormat:k, 5]) || lib(msl, @"cc_b", kc)) {
        printf("t_pso_bundle: no Metal compiler (xcrun metal), GPU checks not run; %d file checks failed\n", failed); return failed != 0; }
    put([msl stringByAppendingPathComponent:@"v1_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"entry\": \"main0\", \"entry_z\": \"main0_z\", \"pull\": {}, \"vertex_inputs\": []}", DMSH_CHAIN]);
    for (NSString *k in @[@"f1", @"f2", @"fc"]) put([msl stringByAppendingFormat:@"/%@_b.json", k], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"entry\": \"main0\"}", DMSH_CHAIN]);
    for (NSString *c in @[@"c1", @"c2", @"c3", @"cc"]) put([msl stringByAppendingFormat:@"/%@_b.json", c], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"route\": \"B\", \"bindings\": [], \"stage\": \"cs\", \"entry\": \"main0\"%@}",
                                                DMSH_CHAIN, @""]);
    put([tables stringByAppendingPathComponent:@"shader_map.tsv"], @"package\tindex\tstage\tdm_ctl_sha16\tsource\ncs.bin\t0\tcompute\tc1\tx\ncs.bin\t1\tcompute\tc2\tx\ncs.bin\t2\tcompute\tcc\tx\n");
    put([tables stringByAppendingPathComponent:@"shader_pairs.tsv"], @"# pairs\nv1\tf1\nv1\tf2\nv1\tfc\n");
    setenv("DM_NVN_SHMAP", [tables stringByAppendingPathComponent:@"shader_map.tsv"].UTF8String, 1);
    setenv("DM_MSL_DIR", [root stringByAppendingPathComponent:@"msl"].UTF8String, 1);
    setenv("DM_PSO_ARCHIVE", arch.UTF8String, 1); setenv("DM_PSO_MANIFEST", "off", 1);
    mtl_init();
    NSString *gpu = g_dev.architecture.name;
    // the archive as build_ipa.sh makes it (the tool's own folder: this file is dm/gfx/tests/t_pso_bundle.m)
    NSString *tool = [[@(__FILE__) stringByDeletingLastPathComponent] stringByAppendingPathComponent:@"../tools/pso_offline.py"];
    if (sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/shader_pairs.tsv --shader-map %@/shader_map.tsv --out %@ --work %@/work > %@/pso_offline.log 2>&1",
            tool, gpu, msl, tables, tables, bundle, root, root])) {
        NSString *log = [NSString stringWithContentsOfFile:[root stringByAppendingPathComponent:@"pso_offline.log"] encoding:NSUTF8StringEncoding error:nil];
        if ([log containsString:@"metal-tt is not available"]) { printf("t_pso_bundle: no metal-tt (xcodebuild -downloadComponent MetalToolchain), GPU checks not run; %d file checks failed\n", failed); return failed != 0; }
        fprintf(stderr, "pso_offline.py failed:\n%s\n", log.UTF8String); return 1;
    }
    EXPECT("bundle: this GPU's archive", 1, [NSFileManager.defaultManager fileExistsAtPath:[bundle stringByAppendingFormat:@"/%@.mtl4a", gpu]]);
    NSData *archiveBytes = [NSData dataWithContentsOfFile:[bundle stringByAppendingFormat:@"/%@.mtl4a", gpu]];
    // Verify pso_offline.py actually trimmed metal-tt's archive on macOS (detects layout drift in future toolchains).
    {
        NSString *untrimmed = [root stringByAppendingPathComponent:@"bundle_untrimmed"];
        int urc = sh([NSString stringWithFormat:@"DM_PSO_ARCH_TRIM=0 python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/shader_pairs.tsv --shader-map %@/shader_map.tsv --out %@ --work %@/work > %@/pso_offline_untrimmed.log 2>&1",
                      tool, gpu, msl, tables, tables, untrimmed, root, root]);
        NSData *untrimmedBytes = !urc ? [NSData dataWithContentsOfFile:[untrimmed stringByAppendingFormat:@"/%@.mtl4a", gpu]] : nil;
        EXPECT("bundle trim: trimmed offline archive is strictly smaller than DM_PSO_ARCH_TRIM=0", 1,
               urc == 0 && untrimmedBytes.length > archiveBytes.length);
    }
    EXPECT("archive guard: real offline archive accepted", 1, arch_file_ok([bundle stringByAppendingFormat:@"/%@.mtl4a", gpu]));
    // what the open reads first (arch_open): the records outside __TEXT (__AIR_DATA) and the libraries (__TEXT,__metallib), not the GPU code
    @autoreleasepool {
        NSString *ap = [bundle stringByAppendingFormat:@"/%@.mtl4a", gpu]; arch_reads rd = {0};
        EXPECT("archive reads: offline archive checked", 1, arch_file_check(ap, &rd));
        EXPECT("archive reads: offline archive, records and libraries", 2, rd.n);
        uint64_t tot = 0; for (int i = 0; i < rd.n; i++) tot += rd.len[i];
        EXPECT("archive reads: offline archive, less than the file", 1, tot > 0 && tot < archiveBytes.length);
        NSError *e = nil; EXPECT("archive reads: offline archive opens", 1, arch_open(ap, &e) != nil);
        EXPECT("archive reads: not an archive opens nothing", 1, arch_open(bad, &e) == nil);
    }
    for (NSUInteger len = 32; len < archiveBytes.length; len = MIN(len * 2, archiveBytes.length)) {
        [[archiveBytes subdataWithRange:NSMakeRange(0, len)] writeToFile:bad atomically:YES];
        EXPECT("archive guard: truncated offline archive refused", 0, arch_file_ok(bad));
    }
    // Both standard universal wrappers must retain their slice bounds, including 64-bit offsets that cannot fit in the file.
    for (int wide = 0; wide < 2; wide++) {
        NSMutableData *wrapped = [NSMutableData dataWithLength:64];
        struct fat_header *fh = wrapped.mutableBytes; fh->magic = OSSwapHostToBigInt32(wide ? FAT_MAGIC_64 : FAT_MAGIC); fh->nfat_arch = OSSwapHostToBigInt32(1);
        if (wide) {
            struct fat_arch_64 *a = (void *)((uint8_t *)wrapped.mutableBytes + sizeof *fh);
            a->offset = OSSwapHostToBigInt64(64); a->size = OSSwapHostToBigInt64(archiveBytes.length);
        } else {
            struct fat_arch *a = (void *)((uint8_t *)wrapped.mutableBytes + sizeof *fh);
            a->offset = OSSwapHostToBigInt32(64); a->size = OSSwapHostToBigInt32((uint32_t)archiveBytes.length);
        }
        [wrapped appendData:archiveBytes]; [wrapped writeToFile:bad atomically:YES];
        EXPECT("archive guard: universal GPU image accepted", 1, arch_file_ok(bad));
        if (wide) ((struct fat_arch_64 *)((uint8_t *)wrapped.mutableBytes + sizeof *fh))->offset = UINT64_MAX;
        else ((struct fat_arch *)((uint8_t *)wrapped.mutableBytes + sizeof *fh))->size = UINT32_MAX;
        [wrapped writeToFile:bad atomically:YES];
        EXPECT("archive guard: universal slice outside file refused", 0, arch_file_ok(bad));
    }
    NSMutableData *broken = [archiveBytes mutableCopy];
    struct mach_header_64 *mh = broken.mutableBytes;
    EXPECT("archive fixture: one GPU image", MH_MAGIC_64, mh->magic);
    ((struct load_command *)((uint8_t *)broken.mutableBytes + sizeof *mh))->cmdsize = 0;
    [broken writeToFile:bad atomically:YES];
    EXPECT("archive guard: invalid load command refused", 0, arch_file_ok(bad));
    NSString *rest = [NSString stringWithContentsOfFile:[bundle stringByAppendingPathComponent:@"rest_pairs.tsv"] encoding:NSUTF8StringEncoding error:nil];
    EXPECT("bundle: one pair left to the device", 1, [rest isEqualToString:@"v1\tfc\n"]);
    setenv("DM_PSO_BUNDLE", bundle.UTF8String, 1);
    shmap_load(); pso4_init();
    EXPECT("bundle: opened", 1, g_arch_bundles.count == 1);
    EXPECT("bundle: indexed via DMPSOIX3 .keys (kept out of unindexed g_arch4p)", 1, g_arch_ix3.n == 4 && g_arch4p.count == 0 && arch_is_indexed(g_arch_bundles.firstObject));
    // compute pipelines: the shader map's compute shaders come from the bundle (via g_arch_ix3 + lookupArchives); a shader with function constants and one the map does not have are built
    @autoreleasepool {
        NvShader *c1 = shader_load(@"c1_b", 5, 0), *c2 = shader_load(@"c2_b", 5, 0), *c3 = shader_load(@"c3_b", 5, 0), *cc = shader_load(@"cc_b", 5, 0); NSError *err = nil;
        EXPECT("compute: shaders loaded", 1, c1 && c2 && c3 && cc);
        uint64_t a0 = g_cps_arch, b0 = g_cps_built; int n0 = g_arch_new;
        EXPECT("compute: a pipeline", 1, c1 && cps_new(c1->fn, &err) != nil);
        EXPECT("compute: a second pipeline", 1, c2 && cps_new(c2->fn, &err) != nil);
        EXPECT("compute: both from the bundle", a0 + 2, g_cps_arch);
        EXPECT("compute: nothing built", b0, g_cps_built);
        // After the first hit promoted the bundle's ArchCompat to state == 1, arch_index_has hits in O(1) with zero Metal archive probes.
        MTL4ComputePipelineDescriptor *cd1 = [MTL4ComputePipelineDescriptor new]; cd1.computeFunctionDescriptor = fn4_of_b(c1->fn, 0);
        MTL4RenderPipelineDescriptor *rd1 = pre_desc(@"v1", @"f1", 0);
        ArchCompat *bc = objc_getAssociatedObject(g_arch_bundles.firstObject, &g_arch_compat_tag);
        EXPECT("bundle index: ArchCompat promoted to state 1 after first hit", 1, bc && atomic_load(&bc->state) == 1);
        uint64_t asks0 = atomic_load(&g_arch_asks);
        EXPECT("bundle index: arch_index_has hits render and compute in O(1) with 0 asks", 1, arch_index_has(rd1, 0, NULL, NULL) && arch_index_has(cd1, 1, NULL, NULL) && atomic_load(&g_arch_asks) == asks0);
        // Simulate an incompatible OS update (state == 0 on a key that misses the archive): first arch_index_has probe flips state to -1, second skips with 0 asks.
        if (bc) {
            MTL4ComputePipelineDescriptor *cd3 = [MTL4ComputePipelineDescriptor new]; cd3.computeFunctionDescriptor = fn4_of_b(c3->fn, 0);
            uint64_t k3 = arch_key3(cd3);
            if (k3) {
                nvn_hm_put(&g_arch_ix3, &k3, (__bridge void *)g_arch_bundles.firstObject);
                atomic_store(&bc->state, 0);
                uint64_t asks1 = atomic_load(&g_arch_asks);
                EXPECT("bundle index: incompatible probe misses and marks state -1", 1, !arch_index_has(cd3, 1, NULL, NULL) && atomic_load(&bc->state) == -1 && atomic_load(&g_arch_asks) == asks1 + 1);
                EXPECT("bundle index: state -1 skips without further probes", 1, !arch_index_has(cd3, 1, NULL, NULL) && atomic_load(&g_arch_asks) == asks1 + 1);
                nvn_hm_del(&g_arch_ix3, &k3);
                atomic_store(&bc->state, 1);
            }
        }
        EXPECT("compute with constants: a pipeline", 1, cc && cps_new(cc->fn, &err) != nil);
        EXPECT("compute not in the map: a pipeline", 1, c3 && cps_new(c3->fn, &err) != nil);
        EXPECT("compute with constants, not in the map: built", b0 + 2, g_cps_built);
        EXPECT("compute with constants, not in the map: not from the bundle", a0 + 2, g_cps_arch);
        dispatch_sync(arch_harvest_q(), ^{});
        EXPECT("compute not in the map: captured into this device's archive, the one with constants not", n0 + 1, g_arch_new);
    }
    // A separate output forces one base per compiler invocation, then metal-pack merges both for this GPU.
    NSString *batched = [root stringByAppendingPathComponent:@"batched"];
    if (sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/shader_pairs.tsv --out %@ --work %@/batch-work --batch-size 1 > %@/pso_batched.log 2>&1",
            tool, gpu, msl, tables, batched, root, root])) {
        NSString *log = [NSString stringWithContentsOfFile:[root stringByAppendingPathComponent:@"pso_batched.log"] encoding:NSUTF8StringEncoding error:nil];
        fprintf(stderr, "batched pso_offline.py failed:\n%s\n", log.UTF8String); return 1;
    }
    NSString *batchPath = [batched stringByAppendingFormat:@"/%@.mtl4a", gpu];
    EXPECT("batched archive: container accepted", 1, arch_file_ok(batchPath));
    id<MTL4Archive> batchArchive = arch_file_ok(batchPath) ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:batchPath] error:nil] : nil;
    EXPECT("batched archive: opened", 1, batchArchive != nil);
    EXPECT("batched archive: first group's base", 1, [batchArchive newRenderPipelineStateWithDescriptor:pre_desc(@"v1", @"f1", 0) error:nil] != nil);
    EXPECT("batched archive: second group's base", 1, [batchArchive newRenderPipelineStateWithDescriptor:pre_desc(@"v1", @"f2", 0) error:nil] != nil);
    EXPECT("batched archive: absent depth entry stays absent", 0, [batchArchive newRenderPipelineStateWithDescriptor:pre_desc(@"v1", @"f1", 1) error:nil] != nil);
    // An archive in more files than one (pso_offline.py PART_OBJECT_BYTES / PART_BYTES / PART_PIPELINES; metal-pack's 32-bit AIR_OBJECT / section_64 offsets wrap at 4 GiB): here a
    // file per group, <gpu>-part-01-of-03.mtl4a ... -part-03-of-03.mtl4a; the host opens every one in parallel, takes a base from each and detects any missing part (including part 1
    // or part 2 of a 2-part archive)
    NSString *parted = [root stringByAppendingPathComponent:@"parted"];
    if (sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/shader_pairs.tsv --shader-map %@/shader_map.tsv --out %@ --work %@/parted-work --batch-size 1 --part-pipelines 1 > %@/pso_parted.log 2>&1",
            tool, gpu, msl, tables, tables, parted, root, root])) {
        NSString *log = [NSString stringWithContentsOfFile:[root stringByAppendingPathComponent:@"pso_parted.log"] encoding:NSUTF8StringEncoding error:nil];
        fprintf(stderr, "pso_offline.py in parts failed:\n%s\n", log.UTF8String); return 1;
    }
    NSArray<NSString *> *partNames = [[[NSFileManager.defaultManager contentsOfDirectoryAtPath:parted error:nil] filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self BEGINSWITH %@ AND self ENDSWITH '.mtl4a'", [gpu stringByAppendingString:@"-part-"]]] sortedArrayUsingSelector:@selector(compare:)];
    EXPECT("parts: a file per group (two bases, the compute pipelines)", 3, partNames.count);
    EXPECT("parts: no unnumbered single file beside parts", 0, [NSFileManager.defaultManager fileExistsAtPath:[parted stringByAppendingFormat:@"/%@.mtl4a", gpu]]);
    EXPECT("parts: every file carries its number and count", 1, [partNames[0] hasSuffix:@"-part-01-of-03.mtl4a"] && [partNames[1] hasSuffix:@"-part-02-of-03.mtl4a"] && [partNames[2] hasSuffix:@"-part-03-of-03.mtl4a"]);
    @autoreleasepool {
        NSArray<id<MTL4Archive>> *realAll = g_arch_bundles; NSString *realDir = g_bundle_dir;
        nvn_hmap savedIx3 = g_arch_ix3; memset(&g_arch_ix3, 0, sizeof g_arch_ix3); g_arch_ix3.klen = sizeof(uint64_t);
        NSMutableArray *list = [NSMutableArray array];
        setenv("DM_PSO_BUNDLE", parted.UTF8String, 1); pso_bundle_open(list, arch_plan(nil));
        EXPECT("parts: indexed parts stay out of unindexed archp", 0, list.count);
        EXPECT("parts: every file one of the bundle's", 3, g_arch_bundles.count);
        EXPECT("parts: all 4 pipelines indexed across the 3 parts", 4, g_arch_ix3.n);
        EXPECT("parts: part 1 owns v1+f1 in g_arch_ix3", 1, g_arch_bundles.count == 3 && arch_index_find(pre_desc(@"v1", @"f1", 0), NULL) == g_arch_bundles[0]);
        EXPECT("parts: part 2 owns v1+f2 in g_arch_ix3", 1, g_arch_bundles.count == 3 && arch_index_find(pre_desc(@"v1", @"f2", 0), NULL) == g_arch_bundles[1]);
        EXPECT("parts: render parts tagged render-only", 1, arch_has_kind(g_arch_bundles[0], ARCH_KIND_RENDER) && !arch_has_kind(g_arch_bundles[0], ARCH_KIND_COMPUTE));
        EXPECT("parts: compute part tagged compute-only", 1, !arch_has_kind(g_arch_bundles[2], ARCH_KIND_RENDER) && arch_has_kind(g_arch_bundles[2], ARCH_KIND_COMPUTE));
        EXPECT("parts: the first group's base", 1, bundle_render(pre_desc(@"v1", @"f1", 0)) != nil);
        EXPECT("parts: the second group's base", 1, bundle_render(pre_desc(@"v1", @"f2", 0)) != nil);
        EXPECT("parts: the second group's base is not in the first file", 0, [g_arch_bundles[0] newRenderPipelineStateWithDescriptor:pre_desc(@"v1", @"f2", 0) error:nil] != nil);
        NvShader *c1p = shader_load(@"c1_b", 5, 0);
        MTL4ComputePipelineDescriptor *cp = [MTL4ComputePipelineDescriptor new]; cp.computeFunctionDescriptor = fn4_of_b(c1p->fn, 0);
        EXPECT("parts: part 3 owns compute pipeline in g_arch_ix3", 1, g_arch_bundles.count == 3 && arch_index_find(cp, NULL) == g_arch_bundles[2]);
        EXPECT("parts: compute pipeline found in compute-only part", 1, bundle_compute(cp) != nil);
        // Legacy unindexed parts (without .keys): only render-bearing parts enter archp (first part first).
        NSString *unidxDir = [root stringByAppendingPathComponent:@"parted_unindexed"];
        [NSFileManager.defaultManager createDirectoryAtPath:unidxDir withIntermediateDirectories:YES attributes:nil error:nil];
        for (NSString *pn in partNames)
            [NSFileManager.defaultManager copyItemAtPath:[parted stringByAppendingPathComponent:pn] toPath:[unidxDir stringByAppendingPathComponent:pn] error:nil];
        [list removeAllObjects]; setenv("DM_PSO_BUNDLE", unidxDir.UTF8String, 1); pso_bundle_open(list, arch_plan(nil));
        EXPECT("parts (legacy unindexed): only render-bearing parts enter archp", 2, list.count);
        EXPECT("parts (legacy unindexed): the first file first", 1, g_arch_bundles.count && list.count && list[0] == g_arch_bundles[0]);
        [list removeAllObjects]; setenv("DM_PSO_BUNDLE", parted.UTF8String, 1); pso_bundle_open(list, arch_plan(nil));
        NSString *txt = [NSString stringWithContentsOfFile:[tables stringByAppendingPathComponent:@"shader_pairs.tsv"] encoding:NSUTF8StringEncoding error:nil];
        NSString *prest = [NSString stringWithContentsOfFile:[parted stringByAppendingPathComponent:@"rest_pairs.tsv"] encoding:NSUTF8StringEncoding error:nil];
        EXPECT("parts: the probe finds the bases of every file", 1, pso_bundle_covers(pre_parse(txt), pre_stamp(txt, 0), 0, prest));
        g_arch_bundles = @[g_arch_bundles[0]];
        EXPECT("parts: without the other files the probe misses theirs", 0, pso_bundle_covers(pre_parse(txt), pre_stamp(txt, 0), 0, prest));
        // The last file holds only the compute pipelines, so the probe, which samples bases, finds every one without it: the names' count says it is missing
        NSString *first = [parted stringByAppendingPathComponent:partNames.firstObject], *last = [parted stringByAppendingPathComponent:partNames.lastObject];
        NSString *held = [root stringByAppendingPathComponent:@"held-part.mtl4a"];
        EXPECT("parts: last file set aside", 1, [NSFileManager.defaultManager moveItemAtPath:last toPath:held error:nil]);
        [list removeAllObjects]; pso_bundle_open(list, arch_plan(nil));
        EXPECT("parts: a missing last file is seen", 0, g_arch_bundle_whole);
        EXPECT("parts: the other files' bases are still taken", 1, bundle_render(pre_desc(@"v1", @"f2", 0)) != nil);
        EXPECT("parts: a missing file fails the probe that found every base", 0, pso_bundle_covers(pre_parse(txt), pre_stamp(txt, 0), 0, prest));
        [NSFileManager.defaultManager moveItemAtPath:held toPath:last error:nil];
        // Missing part 1 is also detected while parts 2..3 still open
        EXPECT("parts: first file set aside", 1, [NSFileManager.defaultManager moveItemAtPath:first toPath:held error:nil]);
        [list removeAllObjects]; pso_bundle_open(list, arch_plan(nil));
        EXPECT("parts: a missing first file is seen", 0, g_arch_bundle_whole);
        EXPECT("parts: remaining parts still open", 2, g_arch_bundles.count);
        EXPECT("parts: remaining part's base still taken", 1, bundle_render(pre_desc(@"v1", @"f2", 0)) != nil);
        [NSFileManager.defaultManager moveItemAtPath:held toPath:first error:nil];
        // Missing part 2 of a 2-part archive (where part 2 holds only compute pipelines) is caught because part 1 carries -part-01-of-02
        NSString *two = [root stringByAppendingPathComponent:@"parted2"];
        EXPECT("parts 2: built", 0, sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/shader_pairs.tsv --shader-map %@/shader_map.tsv --out %@ --work %@/parted2-work --batch-size 1 --part-pipelines 2 > %@/pso_parted2.log 2>&1",
                                        tool, gpu, msl, tables, tables, two, root, root]));
        NSString *two2 = [two stringByAppendingFormat:@"/%@-part-02-of-02.mtl4a", gpu];
        EXPECT("parts 2: second file removed", 1, [NSFileManager.defaultManager removeItemAtPath:two2 error:nil]);
        [list removeAllObjects]; setenv("DM_PSO_BUNDLE", two.UTF8String, 1); pso_bundle_open(list, arch_plan(nil));
        EXPECT("parts 2: missing part 2 of 2 is seen", 0, g_arch_bundle_whole);
        EXPECT("parts 2: probe fails even though part 1 has every render base", 0, pso_bundle_covers(pre_parse(txt), pre_stamp(txt, 0), 0, prest));
        // A stray unnumbered single file beside parts is flagged
        setenv("DM_PSO_BUNDLE", parted.UTF8String, 1);
        NSString *stray = [parted stringByAppendingFormat:@"/%@.mtl4a", gpu];
        put(stray, @"x");
        [list removeAllObjects]; pso_bundle_open(list, arch_plan(nil));
        EXPECT("parts: stray single file beside parts flagged", 0, g_arch_bundle_whole);
        [NSFileManager.defaultManager removeItemAtPath:stray error:nil];
        // Strict digit parsing rejects non-numeric suffixes
        long nn = 0, mm = 0; NSString *pre = [gpu stringByAppendingString:@"-part-"];
        EXPECT("parts: strict parser accepts 01-of-03", 1, arch_part_number([gpu stringByAppendingString:@"-part-01-of-03.mtl4a"], pre, &nn, &mm) && nn == 1 && mm == 3);
        EXPECT("parts: strict parser rejects 01x-of-03", 0, arch_part_number([gpu stringByAppendingString:@"-part-01x-of-03.mtl4a"], pre, &nn, &mm));
        EXPECT("parts: strict parser rejects 01-of-01", 0, arch_part_number([gpu stringByAppendingString:@"-part-01-of-01.mtl4a"], pre, &nn, &mm));
        [list removeAllObjects]; pso_bundle_open(list, arch_plan(nil));
        EXPECT("parts: every file back, whole again", 1, g_arch_bundle_whole && pso_bundle_covers(pre_parse(txt), pre_stamp(txt, 0), 0, prest));
        // Compute-only bundle (cover-only shader_pairs.tsv + compute shaders, as on Unreal / single-stage titles):
        // opened into g_arch_bundles for compute lookups, excluded from archp (g_arch4p), and skipped without archive queries on render lookups.
        NSString *compPairs = [tables stringByAppendingPathComponent:@"cover_only_pairs.tsv"];
        put(compPairs, @"# kind: evidence\n# cover: single-stage padding pairs\nv1\tf1\n");
        NSString *compOnly = [root stringByAppendingPathComponent:@"compute_only"];
        EXPECT("compute-only bundle: built", 0, sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@ --shader-map %@/shader_map.tsv --out %@ --work %@/comp-work > %@/pso_comp_only.log 2>&1",
                                                   tool, gpu, msl, compPairs, tables, compOnly, root, root]));
        [list removeAllObjects]; setenv("DM_PSO_BUNDLE", compOnly.UTF8String, 1); pso_bundle_open(list, arch_plan(nil));
        EXPECT("compute-only bundle: opened into g_arch_bundles", 1, g_arch_bundles.count);
        EXPECT("compute-only bundle: excluded from render archp", 0, list.count);
        EXPECT("compute-only bundle: tagged compute-only", 1, g_arch_bundles.count == 1 && !arch_has_kind(g_arch_bundles[0], ARCH_KIND_RENDER) && arch_has_kind(g_arch_bundles[0], ARCH_KIND_COMPUTE));
        EXPECT("compute-only bundle: compute lookup hits", 1, bundle_compute(cp) != nil);
        EXPECT("compute-only bundle: render lookup returns nil", 1, bundle_render(pre_desc(@"v1", @"f1", 0)) == nil);
        {
            NSArray<id<MTL4Archive>> *saved4p = g_arch4p, *saved4 = g_arch4;
            uint64_t asks0 = atomic_load(&g_arch_asks);
            g_arch4p = g_arch_bundles; g_arch4 = @[];
            EXPECT("compute-only bundle: arch_lookup skips compute-only archive for render", 1, arch_lookup(pre_desc(@"v1", @"f1", 0), 0, NULL) == nil);
            EXPECT("compute-only bundle: zero archive queries on skipped render lookup", asks0, atomic_load(&g_arch_asks));
            g_arch4p = saved4p; g_arch4 = saved4;
        }
        // Render-only bundle (built with --no-compute): tagged render-only, indexed via DMPSOIX3, and skipped on compute lookups.
        [list removeAllObjects]; setenv("DM_PSO_BUNDLE", batched.UTF8String, 1); pso_bundle_open(list, arch_plan(nil));
        EXPECT("render-only bundle: opened and indexed via DMPSOIX3", 1, g_arch_bundles.count == 1 && list.count == 0 && g_arch_ix3.n == 2);
        EXPECT("render-only bundle: tagged render-only", 1, arch_has_kind(g_arch_bundles[0], ARCH_KIND_RENDER) && !arch_has_kind(g_arch_bundles[0], ARCH_KIND_COMPUTE));
        EXPECT("render-only bundle: compute lookup returns nil", 1, bundle_compute(cp) == nil);
        EXPECT("render-only bundle: render lookup hits", 1, bundle_render(pre_desc(@"v1", @"f1", 0)) != nil);
        nvn_hm_clear(&g_arch_ix3, NULL); g_arch_ix3 = savedIx3;
        g_arch_bundle_whole = 1; g_arch_bundles = realAll; g_bundle_dir = realDir; setenv("DM_PSO_BUNDLE", bundle.UTF8String, 1);
    }
    // Whether a vertex shader writes the layer is its reflection's layer_out (dmsh_entry.py layer_out), as shader_load takes it, not the layer's name in its library: one with layer
    // entry points of its own (entry_layer, vs_layer_entry) names it there, and its main0 pairs get a base. One whose main0 writes it (layer_out) gets none: its pipelines take an input
    // primitive class
    NSString *vl = @"#include <metal_stdlib>\nusing namespace metal;\nstruct V { float4 p [[position]]; };\nstruct L { float4 p [[position]]; uint l [[render_target_array_index]]; };\n"
        "vertex V main0(uint id [[vertex_id]]) { V o; o.p = float4(float(id & 1), float(id >> 1), 0, 1); return o; }\n"
        "vertex L main0_l(uint id [[vertex_id]]) { L o; o.p = float4(float(id & 1), float(id >> 1), 0, 1); o.l = 1; return o; }\n";
    if (!lib(msl, @"vl_b", vl) && !lib(msl, @"vw_b", vl)) {
        put([msl stringByAppendingPathComponent:@"vl_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"entry\": \"main0\", \"entry_layer\": \"main0_l\", \"vertex_inputs\": []}", DMSH_CHAIN]);
        put([msl stringByAppendingPathComponent:@"vw_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"entry\": \"main0\", \"layer_out\": true, \"vertex_inputs\": []}", DMSH_CHAIN]);
        EXPECT("prebuild: a library with layer entry points of its own gets main0's base", 1, pre_desc(@"vl", @"f1", 0) != nil);
        EXPECT("prebuild: a vertex shader whose main0 writes the layer (layer_out) gets none", 0, pre_desc(@"vw", @"f1", 0) != nil);
    }
    // The border corrections' constant in a pulling library's main0_z, its second function, at the near = 0 depth mode: metal-tt specializes only a library's first function
    // ("cannot find private metadata at offset '8'"), so pso_offline.py specializes it from a library of its own (needs_cut), and the base serves pre_desc through the whole library
    // (Nintendo Switch Sports Resort: 2,401 bases of 124 such libraries had left the archive refused)
    NSString *vb = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_border_off [[function_constant(%d)]];\n"
        "constant bool dm_border_live = !is_function_constant_defined(dm_border_off) || !dm_border_off;\nstruct V { float4 p [[position]]; };\n"
        "vertex V main0(uint id [[vertex_id]]) { V o; o.p = float4(float(id & 1), float(id >> 1), dm_border_live ? 0.25 : 0, 1); return o; }\n"
        "vertex V main0_z(uint id [[vertex_id]]) { V o; o.p = float4(float(id & 1), float(id >> 1), dm_border_live ? 0.75 : 0.5, 1); return o; }\n", DMSH_BORDER_FC];
    if (!lib(msl, @"vb_bp", vb)) {
        put([msl stringByAppendingPathComponent:@"vb_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"entry\": \"main0\", \"entry_z\": \"main0_z\", \"pull\": {}, \"vertex_inputs\": []}", DMSH_CHAIN]);
        put([tables stringByAppendingPathComponent:@"border.tsv"], @"vb\tf1\n");
        NSString *zero = [root stringByAppendingPathComponent:@"zero"];
        int rc = sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/border.tsv --out %@ --work %@/zero-work --depth zero --no-compute > %@/pso_zero.log 2>&1",
                     tool, gpu, msl, tables, zero, root, root]);
        EXPECT("border constant in main0_z: pso_offline.py made the archive", 0, rc);
        if (rc) fprintf(stderr, "%s\n", [NSString stringWithContentsOfFile:[root stringByAppendingPathComponent:@"pso_zero.log"] encoding:NSUTF8StringEncoding error:nil].UTF8String);
        NSString *zeroPath = [zero stringByAppendingFormat:@"/%@.mtl4a", gpu];
        id<MTL4Archive> zeroArchive = arch_file_ok(zeroPath) ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:zeroPath] error:nil] : nil;
        EXPECT("border constant in main0_z: archive opened", 1, zeroArchive != nil);
        EXPECT("border constant in main0_z: the host's specialized base found", 1, [zeroArchive newRenderPipelineStateWithDescriptor:pre_desc(@"vb", @"f1", 1) error:nil] != nil);
        EXPECT("border constant in main0_z: no main0 base", 0, [zeroArchive newRenderPipelineStateWithDescriptor:pre_desc(@"vb", @"f1", 0) error:nil] != nil);
        int zc = 0, zv = 0; NSData *zk = arch_keys_read_ver(arch_keys_path(zeroPath), &zc, &zv);
        uint64_t zkey = arch_key3(pre_desc(@"vb", @"f1", 1));
        EXPECT("border constant in main0_z: DMPSOIX3 key matches host arch_key3 (whole library hash despite needs_cut)", 1,
               zc == 1 && zv == 3 && zk.length == sizeof(uint64_t) && *(const uint64_t *)zk.bytes == zkey);
    }
    // Pixel shaders with dm_bz_fc + dm_rop_fc (alone and beside dm_border_off): pso_offline.py specializes both to BLEND_FC_DYNAMIC (and dm_border_off = true),
    // so both pre_desc and hybrid_get (FN_OFF_BORDER, fn_load's dynamic constants) find the base in the archive, while specialized steady-state words (0/0 or 0/0x1050) are distinct
    NSString *fb = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_border_off [[function_constant(%d)]];\n"
        "constant uint dm_bz_fc [[function_constant(%d)]];\nconstant uint dm_rop_fc [[function_constant(%d)]];\n"
        "fragment float4 main0() { return float4(is_function_constant_defined(dm_border_off) && dm_border_off ? 1 : 0, is_function_constant_defined(dm_bz_fc) ? float(dm_bz_fc & 1u) : 0, is_function_constant_defined(dm_rop_fc) ? float(dm_rop_fc & 1u) : 0, 1); }\n",
        DMSH_BORDER_FC, DMSH_BLEND_ZERO_FC, DMSH_BLEND_ROUND_FC];
    NSString *fb0 = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "constant uint dm_bz_fc [[function_constant(%d)]];\nconstant uint dm_rop_fc [[function_constant(%d)]];\n"
        "fragment float4 main0() { return float4(0, is_function_constant_defined(dm_bz_fc) ? float(dm_bz_fc & 1u) : 0, is_function_constant_defined(dm_rop_fc) ? float(dm_rop_fc & 1u) : 0, 1); }\n",
        DMSH_BLEND_ZERO_FC, DMSH_BLEND_ROUND_FC];
    if (!lib(msl, @"fb_b", fb) && !lib(msl, @"fb0_b", fb0)) {
        put([msl stringByAppendingPathComponent:@"fb_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"entry\": \"main0\", \"blend_zero\": true}", DMSH_CHAIN]);
        put([msl stringByAppendingPathComponent:@"fb0_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"entry\": \"main0\", \"blend_zero\": true}", DMSH_CHAIN]);
        put([tables stringByAppendingPathComponent:@"blend.tsv"], @"v1\tfb\nv1\tfb0\n");
        NSString *bo = [root stringByAppendingPathComponent:@"blend"];
        int rc = sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/blend.tsv --out %@ --work %@/blend-work --depth gl --no-compute > %@/pso_blend.log 2>&1",
                     tool, gpu, msl, tables, bo, root, root]);
        EXPECT("blend constant: pso_offline.py made the archive", 0, rc);
        if (rc) fprintf(stderr, "%s\n", [NSString stringWithContentsOfFile:[root stringByAppendingPathComponent:@"pso_blend.log"] encoding:NSUTF8StringEncoding error:nil].UTF8String);
        NSString *boPath = [bo stringByAppendingFormat:@"/%@.mtl4a", gpu];
        id<MTL4Archive> boArchive = arch_file_ok(boPath) ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:boPath] error:nil] : nil;
        EXPECT("blend constant: archive opened", 1, boArchive != nil);
        MTL4RenderPipelineDescriptor *db = pre_desc(@"v1", @"fb", 0), *db0 = pre_desc(@"v1", @"fb0", 0);
        EXPECT("blend+border: pre_desc base found", 1, db && [boArchive newRenderPipelineStateWithDescriptor:db error:nil] != nil);
        EXPECT("blend-only: pre_desc base found", 1, db0 && [boArchive newRenderPipelineStateWithDescriptor:db0 error:nil] != nil);
        id<MTLLibrary> vl = lib_from_file([msl stringByAppendingPathComponent:@"v1_bp.metallib"], NULL);
        id<MTLFunction> vf = fn4_note([vl newFunctionWithName:@"main0"], vl, @"main0", nil);
        for (NSString *fk in @[@"fb_b", @"fb0_b"]) {
            id<MTLLibrary> fl = lib_from_file([msl stringByAppendingFormat:@"/%@.metallib", fk], NULL);
            id<MTLFunction> ff = fn_load(fl, @"main0", nil);
            MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
            d.vertexFunction = vf; d.fragmentFunction = ff; d.vertexDescriptor = [MTLVertexDescriptor vertexDescriptor]; d.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
            MTL4RenderPipelineDescriptor *p0 = pso_desc4(d, 1, FN_OFF_BORDER);
            MTL4RenderPipelineDescriptor *p1 = pso_desc4(d, 1, fn_off_blend(FN_OFF_BORDER, 0, 0));
            MTL4RenderPipelineDescriptor *p2 = pso_desc4(d, 1, fn_off_blend(FN_OFF_BORDER, 0, 0x1050));
            EXPECT("hybrid stand-in (FN_OFF_BORDER, dynamic blend/ROP) matches pair archive", 1, p0 && [boArchive newRenderPipelineStateWithDescriptor:p0 error:nil] != nil);
            EXPECT("steady-state blend/ROP 0/0 is distinct", 0, p1 && [boArchive newRenderPipelineStateWithDescriptor:p1 error:nil] != nil);
            EXPECT("steady-state blend/ROP 0/0x1050 is distinct", 0, p2 && [boArchive newRenderPipelineStateWithDescriptor:p2 error:nil] != nil);
            int bc = 0, bv = 0; NSData *bk = arch_keys_read_ver(arch_keys_path(boPath), &bc, &bv);
            uint64_t pk0 = p0 ? arch_key3(p0) : 0; int found_k = 0;
            if (bk && pk0) { const uint64_t *kv = bk.bytes; for (NSUInteger i = 0; i < bk.length / sizeof(uint64_t); i++) if (kv[i] == pk0) found_k = 1; }
            EXPECT("hybrid stand-in DMPSOIX3 key matches pso_offline.py .keys", 1, bc == 1 && bv == 3 && found_k);
        }
    }
    // KK3 ballot workaround constant (dm_mwa3_fc) in both render and compute shaders: pso_offline.py specializes it as nvn_mtl.m mwa_on does (false by default),
    // so both bases and compute pipelines stay in the offline archive and hit on lookup through pre_desc, fn_load and cps_new_b
    NSString *fm = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_mwa3_fc [[function_constant(%d)]];\n"
        "fragment float4 main0() { return float4(is_function_constant_defined(dm_mwa3_fc) && dm_mwa3_fc ? 1 : 0, 0, 0, 1); }\n", DMSH_MWA_FC];
    NSString *cm = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_mwa3_fc [[function_constant(%d)]];\n"
        "kernel void main0(device uint *out [[buffer(0)]]) { out[0] = is_function_constant_defined(dm_mwa3_fc) && dm_mwa3_fc ? 1u : 0u; }\n", DMSH_MWA_FC];
    if (!lib(msl, @"fm_b", fm) && !lib(msl, @"cm_b", cm)) {
        put([msl stringByAppendingPathComponent:@"fm_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"entry\": \"main0\"}", DMSH_CHAIN]);
        put([msl stringByAppendingPathComponent:@"cm_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"stage\": \"cs\", \"entry\": \"main0\"}", DMSH_CHAIN]);
        put([tables stringByAppendingPathComponent:@"mwa.tsv"], @"v1\tfm\n");
        put([tables stringByAppendingPathComponent:@"mwa_map.tsv"], @"p\t0\tcompute\tcm\ts\n");
        NSString *mw = [root stringByAppendingPathComponent:@"mwa"];
        int rc = sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/mwa.tsv --shader-map %@/mwa_map.tsv --out %@ --work %@/mwa-work --depth gl > %@/pso_mwa.log 2>&1",
                     tool, gpu, msl, tables, tables, mw, root, root]);
        EXPECT("mwa constant: pso_offline.py made the archive", 0, rc);
        if (rc) fprintf(stderr, "%s\n", [NSString stringWithContentsOfFile:[root stringByAppendingPathComponent:@"pso_mwa.log"] encoding:NSUTF8StringEncoding error:nil].UTF8String);
        NSString *mwPath = [mw stringByAppendingFormat:@"/%@.mtl4a", gpu];
        id<MTL4Archive> mwArchive = arch_file_ok(mwPath) ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:mwPath] error:nil] : nil;
        EXPECT("mwa constant: archive opened", 1, mwArchive != nil);
        EXPECT("mwa constant: render base in archive (no rest_pairs)", 0, [NSFileManager.defaultManager fileExistsAtPath:[mw stringByAppendingPathComponent:@"rest_pairs.tsv"]]);
        MTL4RenderPipelineDescriptor *dm = pre_desc(@"v1", @"fm", 0);
        EXPECT("mwa constant: pre_desc render base found in archive", 1, dm && [mwArchive newRenderPipelineStateWithDescriptor:dm error:nil] != nil);
        id<MTLLibrary> cl = lib_from_file([msl stringByAppendingPathComponent:@"cm_b.metallib"], NULL);
        id<MTLFunction> cf = fn_load(cl, @"main0", NULL);
        MTL4ComputePipelineDescriptor *cd = [MTL4ComputePipelineDescriptor new]; cd.computeFunctionDescriptor = fn4_of_b(cf, FN_OFF_BORDER | FN_OFF_SPARSE);
        EXPECT("mwa constant: compute shader recognized as host-specialized", 1, fd_host_fc(cd.computeFunctionDescriptor));
        EXPECT("mwa constant: compute pipeline found in archive", 1, [mwArchive newComputePipelineStateWithDescriptor:cd error:nil] != nil);
    }
    // Sized sparse storage elision constant (dm_sparse_off) in both render and compute shaders: pso_offline.py and pre_fn specialize dm_sparse_off = true
    // (the common non-sparse fast path), so pre_desc, hybrid_get/pso_desc4 (FN_OFF_BORDER | FN_OFF_SPARSE), and warm_task/dispatch_pso compute lookups hit the archive,
    // while sparse-bound pipelines (omitting FN_OFF_SPARSE) remain distinct.
    NSString *fs_sp = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_sparse_off [[function_constant(%d)]];\n"
        "fragment float4 main0() { return float4(is_function_constant_defined(dm_sparse_off) && dm_sparse_off ? 1 : 0, 0, 0, 1); }\n", DMSH_SPARSE_OFF_FC];
    NSString *cs_sp = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_sparse_off [[function_constant(%d)]];\n"
        "kernel void main0(device uint *out [[buffer(0)]]) { out[0] = is_function_constant_defined(dm_sparse_off) && dm_sparse_off ? 1u : 0u; }\n", DMSH_SPARSE_OFF_FC];
    if (!lib(msl, @"fsp_b", fs_sp) && !lib(msl, @"csp_b", cs_sp)) {
        put([msl stringByAppendingPathComponent:@"fsp_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"entry\": \"main0\"}", DMSH_CHAIN]);
        put([msl stringByAppendingPathComponent:@"csp_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"stage\": \"cs\", \"entry\": \"main0\"}", DMSH_CHAIN]);
        put([tables stringByAppendingPathComponent:@"sparse.tsv"], @"v1\tfsp\n");
        put([tables stringByAppendingPathComponent:@"sparse_map.tsv"], @"p\t0\tcompute\tcsp\ts\n");
        NSString *sp = [root stringByAppendingPathComponent:@"sparse"];
        int rc = sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/sparse.tsv --shader-map %@/sparse_map.tsv --out %@ --work %@/sparse-work --depth gl > %@/pso_sparse.log 2>&1",
                     tool, gpu, msl, tables, tables, sp, root, root]);
        EXPECT("sparse constant: pso_offline.py made the archive", 0, rc);
        if (rc) fprintf(stderr, "%s\n", [NSString stringWithContentsOfFile:[root stringByAppendingPathComponent:@"pso_sparse.log"] encoding:NSUTF8StringEncoding error:nil].UTF8String);
        NSString *spPath = [sp stringByAppendingFormat:@"/%@.mtl4a", gpu];
        id<MTL4Archive> spArchive = arch_file_ok(spPath) ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:spPath] error:nil] : nil;
        EXPECT("sparse constant: archive opened", 1, spArchive != nil);
        MTL4RenderPipelineDescriptor *ds = pre_desc(@"v1", @"fsp", 0);
        EXPECT("sparse constant: pre_desc render base found in archive", 1, ds && [spArchive newRenderPipelineStateWithDescriptor:ds error:nil] != nil);
        id<MTLLibrary> vl = lib_from_file([msl stringByAppendingPathComponent:@"v1_bp.metallib"], NULL);
        id<MTLLibrary> fl = lib_from_file([msl stringByAppendingPathComponent:@"fsp_b.metallib"], NULL);
        MTLRenderPipelineDescriptor *rd = [MTLRenderPipelineDescriptor new];
        rd.vertexFunction = fn4_note([vl newFunctionWithName:@"main0"], vl, @"main0", nil);
        rd.fragmentFunction = fn_load(fl, @"main0", NULL);
        rd.vertexDescriptor = [MTLVertexDescriptor vertexDescriptor]; rd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
        MTL4RenderPipelineDescriptor *rFast = pso_desc4(rd, 1, FN_OFF_BORDER | FN_OFF_SPARSE), *rSparse = pso_desc4(rd, 1, FN_OFF_BORDER);
        EXPECT("sparse constant: non-sparse render base (FN_OFF_BORDER|FN_OFF_SPARSE) hits archive", 1, rFast && [spArchive newRenderPipelineStateWithDescriptor:rFast error:nil] != nil);
        EXPECT("sparse constant: sparse-bound render base (FN_OFF_BORDER) is distinct", 0, rSparse && [spArchive newRenderPipelineStateWithDescriptor:rSparse error:nil] != nil);
        id<MTLLibrary> cl = lib_from_file([msl stringByAppendingPathComponent:@"csp_b.metallib"], NULL);
        id<MTLFunction> cf = fn_load(cl, @"main0", NULL);
        MTL4ComputePipelineDescriptor *cdFast = [MTL4ComputePipelineDescriptor new]; cdFast.computeFunctionDescriptor = fn4_of_b(cf, FN_OFF_BORDER | FN_OFF_SPARSE);
        MTL4ComputePipelineDescriptor *cdSparse = [MTL4ComputePipelineDescriptor new]; cdSparse.computeFunctionDescriptor = fn4_of_b(cf, FN_OFF_BORDER);
        EXPECT("sparse constant: non-sparse compute (FN_OFF_BORDER|FN_OFF_SPARSE) hits archive", 1, [spArchive newComputePipelineStateWithDescriptor:cdFast error:nil] != nil);
        EXPECT("sparse constant: sparse-bound compute (FN_OFF_BORDER) is distinct", 0, [spArchive newComputePipelineStateWithDescriptor:cdSparse error:nil] != nil);
        int sc = 0, sv = 0; NSData *sk = arch_keys_read_ver(arch_keys_path(spPath), &sc, &sv);
        uint64_t rfk = rFast ? arch_key3(rFast) : 0, cfk = arch_key3(cdFast), csk = arch_key3(cdSparse);
        int has_r = 0, has_cf = 0, has_cs = 0;
        if (sk) {
            const uint64_t *kv = sk.bytes;
            for (NSUInteger i = 0; i < sk.length / sizeof(uint64_t); i++) {
                if (kv[i] == rfk) has_r = 1;
                if (kv[i] == cfk) has_cf = 1;
                if (kv[i] == csk) has_cs = 1;
            }
        }
        EXPECT("sparse constant: DMPSOIX3 keys match specialized render and compute (and exclude sparse-bound variant)", 1,
               sc == 1 && sv == 3 && rfk && cfk && csk && has_r && has_cf && !has_cs);
        // dm_sparse_off = true -> false fallback (issue #4112): descriptor cloning, export key, archive lookup/index fallback, and in-process bad-stage memory.
        MTL4RenderPipelineDescriptor *rFb = (MTL4RenderPipelineDescriptor *)mtl4_desc_sparse_off_false(rFast);
        MTL4ComputePipelineDescriptor *cdFb = (MTL4ComputePipelineDescriptor *)mtl4_desc_sparse_off_false(cdFast);
        EXPECT("sparse fallback: mtl4_desc_sparse_off_false flips dm_sparse_off to NO on render & compute", 1,
               rFb && cdFb && !fd_sparse_off_true(rFb.fragmentFunctionDescriptor) && !fd_sparse_off_true(cdFb.computeFunctionDescriptor) &&
               arch_key3(rFb) == arch_key3(rSparse) && arch_key3(cdFb) == arch_key3(cdSparse));
        EXPECT("sparse fallback: nil when already dm_sparse_off = false", 1,
               mtl4_desc_sparse_off_false(rSparse) == nil && mtl4_desc_sparse_off_false(cdSparse) == nil);
        // Exporter emits sparse_fallback_key matching arch_key(rFb) for descriptors with dm_sparse_off = true.
        {
            Mtl4Export *ex = [Mtl4Export new];
            ex->libs_map = [NSMutableDictionary dictionary]; ex->lfns_map = [NSMutableDictionary dictionary]; ex->sfns_map = [NSMutableDictionary dictionary];
            ex->libs_arr = [NSMutableArray array]; ex->lfns_arr = [NSMutableArray array]; ex->sfns_arr = [NSMutableArray array];
            ex->pipelines = [NSMutableArray array]; ex->seen = [NSMutableSet set];
            EXPECT("sparse fallback: mtl4_export_add accepts render descriptor", 1, mtl4_export_add(ex, rFast));
            NSDictionary *pe = ex->pipelines.firstObject;
            NSString *wantFbHex = [NSString stringWithFormat:@"%016llx", (unsigned long long)arch_key(rFb)];
            EXPECT("sparse fallback: export includes sparse_fallback_key matching arch_key(rFb)", 1,
                   pe && [pe[@"sparse_fallback_key"] isEqualToString:wantFbHex] && ![pe[@"key"] isEqualToString:wantFbHex]);
        }
        // Build a real metal-tt archive holding ONLY dm_sparse_off = false variants and verify host lookup/index fallback hits with zero compiles and healthy ArchCompat.
        NSString *spFbDir = [root stringByAppendingPathComponent:@"sparse_fb"];
        [[NSFileManager defaultManager] createDirectoryAtPath:spFbDir withIntermediateDirectories:YES attributes:nil error:nil];
        NSString *spFbArchivePath = [spFbDir stringByAppendingFormat:@"/%@.mtl4a", gpu];
        NSString *spFbJson = [spFbDir stringByAppendingPathComponent:@"fb.mtl4-json"];
        NSString *spFbScript = [NSString stringWithFormat:
            @"{\"libraries\": [{\"label\": \"v1_bp\", \"path\": \"%@/v1_bp.metallib\"}, {\"label\": \"fsp_b\", \"path\": \"%@/fsp_b.metallib\"}, {\"label\": \"csp_b\", \"path\": \"%@/csp_b.metallib\"}],\n"
            " \"function_descriptors\": {\"library_function_descriptors\": ["
            "{\"label\": \"v\", \"library\": \"lib:v1_bp\", \"name\": \"main0\"},"
            "{\"label\": \"f\", \"library\": \"lib:fsp_b\", \"name\": \"main0\"},"
            "{\"label\": \"c\", \"library\": \"lib:csp_b\", \"name\": \"main0\"}],"
            "\"specialized_function_descriptors\": ["
            "{\"label\": \"fs\", \"function_descriptor\": \"fnd:f\", \"constant_values\": [{\"id_type\": \"FunctionConstantIndex\", \"id\": {\"data\": %d}, \"value_type\": \"ConstantBool\", \"value\": {\"data\": false}}]},"
            "{\"label\": \"cs\", \"function_descriptor\": \"fnd:c\", \"constant_values\": [{\"id_type\": \"FunctionConstantIndex\", \"id\": {\"data\": %d}, \"value_type\": \"ConstantBool\", \"value\": {\"data\": false}}]}]},\n"
            " \"pipeline_descriptors\": {\"render_pipeline_descriptors\": [{\"vertex_function_descriptor\": \"fnd:v\", \"fragment_function_descriptor\": \"fnd:fs\", \"color_attachments\": ["
            "{\"pixel_format\":\"Unspecialized\",\"write_mask\":\"Unspecialized\",\"blending_state\":\"Unspecialized\",\"alpha_blend_operation\":\"Unspecialized\",\"rgb_blend_operation\":\"Unspecialized\",\"destination_alpha_blend_factor\":\"Unspecialized\",\"destination_rgb_blend_factor\":\"Unspecialized\",\"source_alpha_blend_factor\":\"Unspecialized\",\"source_rgb_blend_factor\":\"Unspecialized\"},"
            "{\"pixel_format\":\"Unspecialized\",\"write_mask\":\"Unspecialized\",\"blending_state\":\"Unspecialized\",\"alpha_blend_operation\":\"Unspecialized\",\"rgb_blend_operation\":\"Unspecialized\",\"destination_alpha_blend_factor\":\"Unspecialized\",\"destination_rgb_blend_factor\":\"Unspecialized\",\"source_alpha_blend_factor\":\"Unspecialized\",\"source_rgb_blend_factor\":\"Unspecialized\"},"
            "{\"pixel_format\":\"Unspecialized\",\"write_mask\":\"Unspecialized\",\"blending_state\":\"Unspecialized\",\"alpha_blend_operation\":\"Unspecialized\",\"rgb_blend_operation\":\"Unspecialized\",\"destination_alpha_blend_factor\":\"Unspecialized\",\"destination_rgb_blend_factor\":\"Unspecialized\",\"source_alpha_blend_factor\":\"Unspecialized\",\"source_rgb_blend_factor\":\"Unspecialized\"},"
            "{\"pixel_format\":\"Unspecialized\",\"write_mask\":\"Unspecialized\",\"blending_state\":\"Unspecialized\",\"alpha_blend_operation\":\"Unspecialized\",\"rgb_blend_operation\":\"Unspecialized\",\"destination_alpha_blend_factor\":\"Unspecialized\",\"destination_rgb_blend_factor\":\"Unspecialized\",\"source_alpha_blend_factor\":\"Unspecialized\",\"source_rgb_blend_factor\":\"Unspecialized\"},"
            "{\"pixel_format\":\"Unspecialized\",\"write_mask\":\"Unspecialized\",\"blending_state\":\"Unspecialized\",\"alpha_blend_operation\":\"Unspecialized\",\"rgb_blend_operation\":\"Unspecialized\",\"destination_alpha_blend_factor\":\"Unspecialized\",\"destination_rgb_blend_factor\":\"Unspecialized\",\"source_alpha_blend_factor\":\"Unspecialized\",\"source_rgb_blend_factor\":\"Unspecialized\"},"
            "{\"pixel_format\":\"Unspecialized\",\"write_mask\":\"Unspecialized\",\"blending_state\":\"Unspecialized\",\"alpha_blend_operation\":\"Unspecialized\",\"rgb_blend_operation\":\"Unspecialized\",\"destination_alpha_blend_factor\":\"Unspecialized\",\"destination_rgb_blend_factor\":\"Unspecialized\",\"source_alpha_blend_factor\":\"Unspecialized\",\"source_rgb_blend_factor\":\"Unspecialized\"},"
            "{\"pixel_format\":\"Unspecialized\",\"write_mask\":\"Unspecialized\",\"blending_state\":\"Unspecialized\",\"alpha_blend_operation\":\"Unspecialized\",\"rgb_blend_operation\":\"Unspecialized\",\"destination_alpha_blend_factor\":\"Unspecialized\",\"destination_rgb_blend_factor\":\"Unspecialized\",\"source_alpha_blend_factor\":\"Unspecialized\",\"source_rgb_blend_factor\":\"Unspecialized\"},"
            "{\"pixel_format\":\"Unspecialized\",\"write_mask\":\"Unspecialized\",\"blending_state\":\"Unspecialized\",\"alpha_blend_operation\":\"Unspecialized\",\"rgb_blend_operation\":\"Unspecialized\",\"destination_alpha_blend_factor\":\"Unspecialized\",\"destination_rgb_blend_factor\":\"Unspecialized\",\"source_alpha_blend_factor\":\"Unspecialized\",\"source_rgb_blend_factor\":\"Unspecialized\"}]}],"
            "\"compute_pipeline_descriptors\": [{\"compute_function_descriptor\": \"fnd:cs\"}]}}\n",
            msl, msl, msl, DMSH_SPARSE_OFF_FC, DMSH_SPARSE_OFF_FC];
        put(spFbJson, spFbScript);
        NSOperatingSystemVersion osV = NSProcessInfo.processInfo.operatingSystemVersion;
        NSString *osMin = [NSString stringWithFormat:@"%ld.0", (long)osV.majorVersion];
        int fbRc = sh([NSString stringWithFormat:@"xcrun -sdk macosx metal-tt -arch %@ -macos-version-min %@ %@ -o %@ > %@/fb_tt.log 2>&1", gpu, osMin, spFbJson, spFbArchivePath, spFbDir]);
        EXPECT("sparse fallback: metal-tt built dm_sparse_off=false archive", 0, fbRc);
        if (!fbRc) {
            id<MTL4Archive> fbArch = arch_file_ok(spFbArchivePath) ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:spFbArchivePath] error:nil] : nil;
            EXPECT("sparse fallback: archive opened", 1, fbArch != nil);
            if (fbArch) {
                uint64_t fbKeys[2] = {arch_key3(rFb), arch_key3(cdFb)};
                NSData *fbKeyData = [NSData dataWithBytes:fbKeys length:sizeof fbKeys];
                nvn_hmap savedIx3 = g_arch_ix3;
                g_arch_ix3 = (nvn_hmap){.klen = sizeof(uint64_t)};
                NSArray<id<MTL4Archive>> *savedBundles = g_arch_bundles; NSString *savedBdir = g_bundle_dir; int savedWhole = g_arch_bundle_whole;
                arch_bundle_index(fbArch, @"fb.mtl4a", 128, fbKeyData, 3);
                g_arch_bundles = @[fbArch]; g_bundle_dir = spFbDir; g_arch_bundle_whole = 1;
                MTL4PipelineDescriptor *usedR = nil, *usedC = nil;
                EXPECT("sparse fallback: arch_index_has_sparse hits render fallback via DMPSOIX3", 1, arch_index_has_sparse(rFast, 0, NULL, NULL, &usedR) && usedR != nil);
                EXPECT("sparse fallback: arch_index_has_sparse hits compute fallback via DMPSOIX3", 1, arch_index_has_sparse(cdFast, 1, NULL, NULL, &usedC) && usedC != nil);
                MTL4PipelineDescriptor *luR = nil, *luC = nil;
                EXPECT("sparse fallback: arch_lookup_sparse_ex hits render fallback", 1, arch_lookup_sparse_ex(rFast, 0, NULL, NULL, &luR) != nil && luR != nil);
                EXPECT("sparse fallback: arch_lookup_sparse_ex hits compute fallback", 1, arch_lookup_sparse_ex(cdFast, 1, NULL, NULL, &luC) != nil && luC != nil);
                ArchCompat *c = objc_getAssociatedObject(fbArch, &g_arch_compat_tag);
                EXPECT("sparse fallback: ArchCompat stays healthy (>= 0) after miss-then-fallback hit", 1, !c || atomic_load(&c->state) >= 0);
                // pso_bundle_covers probe succeeds when the bundled archive holds dm_sparse_off = false fallback base.
                put([spFbDir stringByAppendingPathComponent:@"prebuilt.tsv"], pre_stamp(@"v1\tfsp\n", 0));
                EXPECT("sparse fallback: pso_bundle_covers accepts fallback base", 1, pso_bundle_covers(@[@[@"v1", @"fsp"]], pre_stamp(@"v1\tfsp\n", 0), 0, nil));
                // In-process bad-stage memory records crashing sparse stage and matches future descriptors with it.
                EXPECT("sparse fallback: initially not marked bad", 0, sparse_desc_known_bad(rFast));
                sparse_desc_mark_bad(rFast);
                EXPECT("sparse fallback: marked bad after crash", 1, sparse_desc_known_bad(rFast));
                EXPECT("sparse fallback: does not mark unrelated compute shader bad", 0, sparse_desc_known_bad(cdFast));
                nvn_hm_clear(&g_sparse_bad, NULL);
                nvn_hm_clear(&g_arch_ix3, NULL);
                g_arch_ix3 = savedIx3;
                g_arch_bundles = savedBundles; g_bundle_dir = savedBdir; g_arch_bundle_whole = savedWhole;
            }
        }
    }
    // Pool read-mark specialization (dm_pool_mark_off) in compute shaders (#4162): pso_offline.py bundles both marks-on (false) and steady-frame marks-off (true)
    // variants for C rows listed in --manifest, while keeping map-only shaders single-variant (marks-on only) so undispatched kernels are not doubled.
    NSString *cs_pm_m = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_pool_mark_off [[function_constant(%d)]];\n"
        "kernel void main0(device uint *out [[buffer(0)]]) { out[0] = (!is_function_constant_defined(dm_pool_mark_off) || !dm_pool_mark_off) ? 1u : 2u; }\n", DMSH_POOL_MARK_FC];
    NSString *cs_pm_u = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_pool_mark_off [[function_constant(%d)]];\n"
        "kernel void main0(device uint *out [[buffer(0)]]) { out[0] = (!is_function_constant_defined(dm_pool_mark_off) || !dm_pool_mark_off) ? 3u : 4u; }\n", DMSH_POOL_MARK_FC];
    if (!lib(msl, @"cpm_m_b", cs_pm_m) && !lib(msl, @"cpm_u_b", cs_pm_u)) {
        put([msl stringByAppendingPathComponent:@"cpm_m_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"stage\": \"cs\", \"entry\": \"main0\"}", DMSH_CHAIN]);
        put([msl stringByAppendingPathComponent:@"cpm_u_b.json"], [NSString stringWithFormat:@"{\"chain\": \"%s\", \"stage\": \"cs\", \"entry\": \"main0\"}", DMSH_CHAIN]);
        put([tables stringByAppendingPathComponent:@"pm_pairs.tsv"], @"v1\tf1\n");
        put([tables stringByAppendingPathComponent:@"pm_map.tsv"], @"p\t0\tcompute\tcpm_m\ts\np\t1\tcompute\tcpm_u\ts\n");
        put([tables stringByAppendingPathComponent:@"pm_manifest.tsv"], @"C\tcpm_m_b\n");
        NSString *pmOut = [root stringByAppendingPathComponent:@"pm_compute"];
        int rc = sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/pm_pairs.tsv --shader-map %@/pm_map.tsv --manifest %@/pm_manifest.tsv --out %@ --work %@/pm-work --depth gl > %@/pso_pm.log 2>&1",
                     tool, gpu, msl, tables, tables, tables, pmOut, root, root]);
        EXPECT("pool-mark compute: pso_offline.py made the archive", 0, rc);
        if (rc) fprintf(stderr, "%s\n", [NSString stringWithContentsOfFile:[root stringByAppendingPathComponent:@"pso_pm.log"] encoding:NSUTF8StringEncoding error:nil].UTF8String);
        NSString *pmPath = [pmOut stringByAppendingFormat:@"/%@.mtl4a", gpu];
        id<MTL4Archive> pmArchive = arch_file_ok(pmPath) ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:pmPath] error:nil] : nil;
        EXPECT("pool-mark compute: archive opened", 1, pmArchive != nil);
        id<MTLLibrary> ml = lib_from_file([msl stringByAppendingPathComponent:@"cpm_m_b.metallib"], NULL);
        id<MTLLibrary> ul = lib_from_file([msl stringByAppendingPathComponent:@"cpm_u_b.metallib"], NULL);
        id<MTLFunction> mf = fn_load(ml, @"main0", NULL), uf = fn_load(ul, @"main0", NULL);
        MTL4ComputePipelineDescriptor *mOn = [MTL4ComputePipelineDescriptor new]; mOn.computeFunctionDescriptor = fn4_of_b(mf, FN_OFF_BORDER | FN_OFF_SPARSE);
        MTL4ComputePipelineDescriptor *mOff = [MTL4ComputePipelineDescriptor new]; mOff.computeFunctionDescriptor = fn4_of_b(mf, FN_OFF_BORDER | FN_OFF_POOL_MARK | FN_OFF_SPARSE);
        MTL4ComputePipelineDescriptor *uOn = [MTL4ComputePipelineDescriptor new]; uOn.computeFunctionDescriptor = fn4_of_b(uf, FN_OFF_BORDER | FN_OFF_SPARSE);
        MTL4ComputePipelineDescriptor *uOff = [MTL4ComputePipelineDescriptor new]; uOff.computeFunctionDescriptor = fn4_of_b(uf, FN_OFF_BORDER | FN_OFF_POOL_MARK | FN_OFF_SPARSE);
        EXPECT("pool-mark compute: manifest kernel hits both marks-on and steady marks-off in archive",
               1, pmArchive && [pmArchive newComputePipelineStateWithDescriptor:mOn error:nil] != nil && [pmArchive newComputePipelineStateWithDescriptor:mOff error:nil] != nil);
        EXPECT("pool-mark compute: map-only kernel has marks-on only (not doubled)",
               1, pmArchive && [pmArchive newComputePipelineStateWithDescriptor:uOn error:nil] != nil && [pmArchive newComputePipelineStateWithDescriptor:uOff error:nil] == nil);
        int pc = 0, pv = 0; NSData *pk = arch_keys_read_ver(arch_keys_path(pmPath), &pc, &pv);
        uint64_t km_on = arch_key3(mOn), km_off = arch_key3(mOff), ku_on = arch_key3(uOn), ku_off = arch_key3(uOff);
        int has_m_on = 0, has_m_off = 0, has_u_on = 0, has_u_off = 0;
        if (pk) {
            const uint64_t *kv = pk.bytes;
            for (NSUInteger i = 0; i < pk.length / sizeof(uint64_t); i++) {
                if (kv[i] == km_on) has_m_on = 1;
                if (kv[i] == km_off) has_m_off = 1;
                if (kv[i] == ku_on) has_u_on = 1;
                if (kv[i] == ku_off) has_u_off = 1;
            }
        }
        EXPECT("pool-mark compute: DMPSOIX3 keys include manifest marks-on/off and map-only marks-on (excluding map-only marks-off)",
               1, pc == 1 && pv == 3 && km_on && km_off && ku_on && ku_off && km_on != km_off && has_m_on && has_m_off && has_u_on && !has_u_off);
    }
    EXPECT("batched archive: full coverage stamp preserved", 1, [[NSString stringWithContentsOfFile:[batched stringByAppendingPathComponent:@"prebuilt.tsv"] encoding:NSUTF8StringEncoding error:nil]
            isEqualToString:[NSString stringWithContentsOfFile:[bundle stringByAppendingPathComponent:@"prebuilt.tsv"] encoding:NSUTF8StringEncoding error:nil]]);
    // its stamp matches: only the pair with function constants is built here
    reset_counts();
    EXPECT("covered: one pair built on the device", 1, pso_prebuild(1, 1, QOS_CLASS_USER_INITIATED));
    EXPECT("covered: its base compiled", 1, g_pre_built);
    EXPECT("covered: nothing else", 0, g_pre_archived + g_pre_skipped + g_pre_failed);
    EXPECT("covered: again, nothing to do", -1, pso_prebuild(1, 1, QOS_CLASS_USER_INITIATED));
    // a draw of a covered pair (its pulling pipeline, as pso_desc_pull makes it) takes the base from the bundle: nothing compiled, nothing captured for the device's own archive
    @autoreleasepool {
        id<MTLLibrary> vl = lib_from_file([msl stringByAppendingPathComponent:@"v1_bp.metallib"], NULL), fl = lib_from_file([msl stringByAppendingPathComponent:@"f1_b.metallib"], NULL);
        MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
        d.vertexFunction = fn4_note([vl newFunctionWithName:@"main0"], vl, @"main0", nil); d.fragmentFunction = fn4_note([fl newFunctionWithName:@"main0"], fl, @"main0", nil);
        d.vertexDescriptor = [MTLVertexDescriptor vertexDescriptor]; d.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm; d.label = PSO_PULL;
        uint64_t built0 = g_pb_built, arch0 = g_pb_archived; int new0 = g_arch_new; NSError *err = nil;
        EXPECT("covered draw: a pipeline", 1, pso_build(d, 0, &err) != nil);
        EXPECT("covered draw: its base from the bundle", arch0 + 1, g_pb_archived);
        EXPECT("covered draw: none compiled", built0, g_pb_built);
        EXPECT("covered draw: nothing captured for the device's archive", new0, g_arch_new);
    }
    // the near = 0 depth mode: not what the archive was made for, so the device's prebuild runs, and its main0_z bases are not in the archive
    [NSFileManager.defaultManager removeItemAtPath:[arch stringByAppendingPathComponent:@"prebuilt.tsv"] error:nil];
    reset_counts(); atomic_store(&g_depth_zero, 1);
    EXPECT("other depth mode: every pair", 3, pso_prebuild(1, 1, QOS_CLASS_USER_INITIATED));
    EXPECT("other depth mode: every base compiled", 3, g_pre_built);
    atomic_store(&g_depth_zero, 0);
    // other pairs (a second list): the device's prebuild runs and takes the bundled bases it finds
    [NSFileManager.defaultManager removeItemAtPath:[arch stringByAppendingPathComponent:@"prebuilt.tsv"] error:nil];
    put([tables stringByAppendingPathComponent:@"more.tsv"], @"v1\tf2\nv1\tfc\n"); setenv("DM_PSO_PAIRS", [tables stringByAppendingPathComponent:@"more.tsv"].UTF8String, 1);
    reset_counts();
    EXPECT("other pairs: every pair", 3, pso_prebuild(1, 1, QOS_CLASS_USER_INITIATED));
    EXPECT("other pairs: two bases from the bundle", 2, g_pre_archived);
    EXPECT("other pairs: one compiled", 1, g_pre_built);
    unsetenv("DM_PSO_PAIRS");
    // a matching stamp but an archive without the bases (here: one of the device's own files): the probe finds none, so it is not trusted
    @autoreleasepool {
        NSString *txt = [NSString stringWithContentsOfFile:[tables stringByAppendingPathComponent:@"shader_pairs.tsv"] encoding:NSUTF8StringEncoding error:nil];
        NSString *own = [arch stringByAppendingPathComponent:[[[NSFileManager.defaultManager contentsOfDirectoryAtPath:arch error:nil] filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self BEGINSWITH 'p' AND self ENDSWITH '.mtl4a'"]] firstObject]];
        NSArray<id<MTL4Archive>> *realAll = g_arch_bundles; NSError *e = nil;
        id<MTL4Archive> otherA = [g_dev newArchiveWithURL:[NSURL fileURLWithPath:own] error:&e]; g_arch_bundles = otherA ? @[otherA] : @[];
        EXPECT("archive guard: real serialized archive accepted", 1, arch_file_ok(own));
        arch_reads rd = {0}; EXPECT("archive reads: serialized archive checked", 1, arch_file_check(own, &rd));
        EXPECT("archive reads: serialized archive, records and libraries", 1, rd.n >= 2);
        EXPECT("archive reads: serialized archive opens", 1, arch_open(own, &e) != nil);
        EXPECT("probe: another archive opened", 1, g_arch_bundles.count == 1);
        EXPECT("probe: its bases are not this run's", 0, pso_bundle_covers(pre_parse(txt), pre_stamp(txt, 0), 0, rest));
        g_arch_bundles = realAll;
        EXPECT("probe: the bundled archive holds them", 1, pso_bundle_covers(pre_parse(txt), pre_stamp(txt, 0), 0, rest));
        EXPECT("probe: not for the other depth mode", 0, pso_bundle_covers(pre_parse(txt), pre_stamp(txt, 1), 1, rest));
        // Raw-pair sampling can hit only ineligible pairs: 0 of 0 lookups must not suppress the device prebuild.
        NSMutableString *sparse = [NSMutableString string];
        for (int i = 0; i < PRE_PROBE; i++) [sparse appendFormat:@"missing%d\tf1\n", i];
        [sparse appendString:@"v1\tf1\n"];
        put([bundle stringByAppendingPathComponent:@"prebuilt.tsv"], pre_stamp(sparse, 0));
        EXPECT("probe: no eligible sample cannot establish coverage", 0, pso_bundle_covers(pre_parse(sparse), pre_stamp(sparse, 0), 0, nil));
        put([bundle stringByAppendingPathComponent:@"prebuilt.tsv"], pre_stamp(txt, 0));
    }
    // cover-only shader_pairs.tsv builds zero bases in pso_prebuild
    @autoreleasepool {
        NSString *sp = [tables stringByAppendingPathComponent:@"shader_pairs.tsv"];
        NSString *saved = [NSString stringWithContentsOfFile:sp encoding:NSUTF8StringEncoding error:nil];
        [NSFileManager.defaultManager removeItemAtPath:[arch stringByAppendingPathComponent:@"prebuilt.tsv"] error:nil];
        put(sp, @"# kind: evidence\n# cover: single-stage padding pairs\nv1\tf1\nv1\tf2\n");
        reset_counts();
        EXPECT("cover-only: pso_prebuild builds nothing", -1, pso_prebuild(1, 1, QOS_CLASS_USER_INITIATED));
        EXPECT("cover-only: zero bases built or archived", 0, g_pre_built + g_pre_archived);
        put(sp, saved);
    }
    // a folder without this GPU's archive, and a file that is no archive (Metal crashed on one, and on a bare Mach-O header too): no archive, no crash
    @autoreleasepool {
        NSArray<id<MTL4Archive>> *realAll = g_arch_bundles; NSString *realDir = g_bundle_dir; NSString *other = [root stringByAppendingPathComponent:@"other"];
        put([other stringByAppendingPathComponent:@"applegpu_g99x.mtl4a"], @"x");
        NSMutableArray *list = [NSMutableArray array];
        setenv("DM_PSO_BUNDLE", other.UTF8String, 1); pso_bundle_open(list, arch_plan(nil));
        EXPECT("no file for this GPU: none opened", 0, list.count + g_arch_bundles.count);
        put([other stringByAppendingFormat:@"/%@.mtl4a", gpu], @"not an archive");   // Metal's own loadFromURL crashed on it: never handed to Metal
        pso_bundle_open(list, arch_plan(nil));
        EXPECT("not an archive: none opened", 0, list.count + g_arch_bundles.count);
        EXPECT("not an archive: refused before Metal", 0, arch_file_ok([other stringByAppendingFormat:@"/%@.mtl4a", gpu]));
        setenv("DM_PSO_BUNDLE", "off", 1); pso_bundle_open(list, arch_plan(nil));
        EXPECT("off: none opened", 0, list.count);
        g_arch_bundles = realAll; g_bundle_dir = realDir;
    }
    // The entry points of a vertex shader's pulling and shadow-input libraries are the ones its reflection names under `pull` and `vin` (side_entry), which need not be the shader's
    // own: one compile unit that holds a shader's entry points and its pulling ones cannot name both main0. shader_load takes the names for pull_load and vin_fn, pre_desc for the
    // base, and pso_offline.py (vertex_entry) puts that base into the archive. A reflection that names none there means the shader's own names, as the libraries have them today
    @autoreleasepool {
        NSString *(^vsrc)(NSArray<NSString *> *) = ^(NSArray<NSString *> *names) {
            NSMutableString *s = [@"#include <metal_stdlib>\nusing namespace metal;\nstruct V { float4 p [[position]]; };\n" mutableCopy]; int i = 0;
            for (NSString *n in names) [s appendFormat:@"vertex V %@(uint id [[vertex_id]]) { V o; o.p = float4(float(id & 1), float(id >> 1), %d * 0.125, 1); return o; }\n", n, i++];
            return s; };
        NSArray *ownNames = @[@"main0", @"main0_z"], *ownPull = @[@"main0", @"main0_z", @"main0_wl", @"main0_z_wl"];
        if (!lib(msl, @"vn_b", vsrc(ownNames)) && !lib(msl, @"vn_bp", vsrc(@[@"main0_p", @"main0_zp", @"main0_wl", @"main0_z_wl"])) && !lib(msl, @"vn_bv", vsrc(@[@"main0_v", @"main0_zv"])) &&
            !lib(msl, @"vo_b", vsrc(ownNames)) && !lib(msl, @"vo_bp", vsrc(ownPull)) && !lib(msl, @"vo_bv", vsrc(ownNames))) {
            NSString *refl = @"{\"chain\": \"%s\", \"route\": \"B\", \"bindings\": [], \"entry\": \"main0\", \"entry_z\": \"main0_z\", \"vertex_inputs\": [{\"location\": 0, \"msl_type\": \"uint4\"}], "
                "\"pull\": {%@\"slot\": 16, \"inputs\": [0]}, \"vin\": {%@\"shadow\": [{\"location\": 0, \"float\": 16, \"sint\": 17}]}}";
            put([msl stringByAppendingPathComponent:@"vn_b.json"], [NSString stringWithFormat:refl, DMSH_CHAIN,
                @"\"entry\": \"main0_p\", \"entry_z\": \"main0_zp\", \"entry_wl\": \"main0_wl\", \"entry_z_wl\": \"main0_z_wl\", ", @"\"entry\": \"main0_v\", \"entry_z\": \"main0_zv\", "]);
            put([msl stringByAppendingPathComponent:@"vo_b.json"], [NSString stringWithFormat:refl, DMSH_CHAIN, @"", @""]);   // names none
            for (int z = 0; z < 2; z++) {
                atomic_store(&g_depth_zero, z);
                NvShader *vn = shader_load(@"vn_b", 0, 0), *vo = shader_load(@"vo_b", 0, 0);
                EXPECT("entry names: shaders loaded", 1, vn && vn->fn && vo && vo->fn);
                if (!vn || !vo) continue;
                EXPECT("named: the shader's own entry", 1, [vn->fn.name isEqualToString:z ? @"main0_z" : @"main0"]);
                EXPECT("named: the pulling entry", 1, [pull_fn(vn).name isEqualToString:z ? @"main0_zp" : @"main0_p"]);
                EXPECT("named: the wide-line entry", 1, [vn->wlfn.name isEqualToString:z ? @"main0_z_wl" : @"main0_wl"]);
                EXPECT("named: the shadow-input entry", 1, [vin_fn(vn).name isEqualToString:z ? @"main0_zv" : @"main0_v"]);
                EXPECT("unnamed: the pulling entry has the shader's own name", 1, [pull_fn(vo).name isEqualToString:z ? @"main0_z" : @"main0"]);
                EXPECT("unnamed: the wide-line entry", 1, [vo->wlfn.name isEqualToString:z ? @"main0_z_wl" : @"main0_wl"]);
                EXPECT("unnamed: the shadow-input entry", 1, [vin_fn(vo).name isEqualToString:z ? @"main0_z" : @"main0"]);
            }
            atomic_store(&g_depth_zero, 0);
            put([tables stringByAppendingPathComponent:@"names.tsv"], @"vn\tf1\n");
            NSString *named = [root stringByAppendingPathComponent:@"named"];
            int rc = sh([NSString stringWithFormat:@"python3 %@ --platform macos --gpu %@ --msl %@ --pairs %@/names.tsv --out %@ --work %@/named-work --no-compute > %@/pso_named.log 2>&1",
                         tool, gpu, msl, tables, named, root, root]);
            EXPECT("named: pso_offline.py made the archive", 0, rc);
            if (rc) fprintf(stderr, "%s\n", [NSString stringWithContentsOfFile:[root stringByAppendingPathComponent:@"pso_named.log"] encoding:NSUTF8StringEncoding error:nil].UTF8String);
            NSString *namedPath = [named stringByAppendingFormat:@"/%@.mtl4a", gpu];
            id<MTL4Archive> namedArchive = arch_file_ok(namedPath) ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:namedPath] error:nil] : nil;
            MTL4RenderPipelineDescriptor *d0 = pre_desc(@"vn", @"f1", 0), *d1 = pre_desc(@"vn", @"f1", 1);
            EXPECT("named: archive opened", 1, namedArchive != nil);
            EXPECT("named: the prebuild's bases name the pulling library's entry points", 1, d0 != nil && d1 != nil);
            EXPECT("named: the host's base found in the archive", 1, d0 && [namedArchive newRenderPipelineStateWithDescriptor:d0 error:nil] != nil);
            EXPECT("named: no base of the near = 0 entry", 0, d1 && [namedArchive newRenderPipelineStateWithDescriptor:d1 error:nil] != nil);
            // When a bundled archive covers every pair (no rest_pairs.tsv), pso_prebuild must still trigger arch_sweep (g_sweep_pairs = 3)
            // so dead device plain and p*.mtl4a files (plus any superseded device prebuilt.tsv) are retired (#4075).
            if (namedArchive) {
                NSString *sp = [tables stringByAppendingPathComponent:@"shader_pairs.tsv"];
                NSString *savedPairs = [NSString stringWithContentsOfFile:sp encoding:NSUTF8StringEncoding error:nil];
                NSArray<id<MTL4Archive>> *savedBundles = g_arch_bundles; NSString *savedBdir = g_bundle_dir; int savedWhole = g_arch_bundle_whole;
                NSArray<ArchUse *> *savedUse = g_arch_use; NSString *savedAdir = g_arch_dir;
                NSString *barch = [root stringByAppendingPathComponent:@"bundle_sweep_arch"];
                NSString *bplain = [barch stringByAppendingPathComponent:@"99994-1.mtl4a"];
                NSString *bpf = [barch stringByAppendingPathComponent:@"p99995.mtl4a"];
                NSString *bstamp = [barch stringByAppendingPathComponent:@"prebuilt.tsv"];
                put(bplain, @"x"); put(bpf, @"x"); put(bstamp, @"chain\told\n");
                put(sp, @"vn\tf1\n");
                g_arch_bundles = @[namedArchive]; g_bundle_dir = named; g_arch_bundle_whole = 1; g_arch_dir = barch;
                ArchUse *bu1 = [ArchUse new]; bu1->path = bplain; bu1->pf = 0;
                ArchUse *bu2 = [ArchUse new]; bu2->path = bpf; bu2->pf = 1;
                g_arch_use = @[bu1, bu2];
                atomic_store(&g_sweep_warm, 1); atomic_store(&g_sweep_pairs, 0);
                EXPECT("bundle-covered sweep: pso_prebuild builds nothing", -1, pso_prebuild(1, 1, QOS_CLASS_USER_INITIATED));
                EXPECT("bundle-covered sweep: sets full sweep mode", 3, atomic_load(&g_sweep_pairs));
                EXPECT("bundle-covered sweep: retired unused device plain file", 0, [NSFileManager.defaultManager fileExistsAtPath:bplain]);
                EXPECT("bundle-covered sweep: retired unused device p*.mtl4a", 0, [NSFileManager.defaultManager fileExistsAtPath:bpf]);
                EXPECT("bundle-covered sweep: unlinked superseded device prebuilt.tsv", 0, [NSFileManager.defaultManager fileExistsAtPath:bstamp]);
                atomic_store(&g_sweep_warm, 0); atomic_store(&g_sweep_pairs, 0);
                g_arch_use = savedUse; g_arch_dir = savedAdir;
                g_arch_bundles = savedBundles; g_bundle_dir = savedBdir; g_arch_bundle_whole = savedWhole;
                put(sp, savedPairs);
            }
        }
    }
    [NSFileManager.defaultManager removeItemAtPath:root error:nil];
    printf("t_pso_bundle: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
