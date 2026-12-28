// Drive the real archive initialization with a phone-sized VM map. Sparse, valid containers stand in for large archives; the device counts opens and compiles, so a
// rejected set must never reach Metal, create a serializer, or retire a usable file. Each case runs in a fresh process (pso4_init is dispatch_once).
#import <Metal/Metal.h>
#include <mach/mach.h>
static kern_return_t admission_task_info(task_name_t, task_flavor_t, task_info_t, mach_msg_type_number_t *);
static kern_return_t admission_region(vm_map_t, vm_address_t *, vm_size_t *, natural_t *, vm_region_recurse_info_t, mach_msg_type_number_t *);
#define task_info admission_task_info
#define vm_region_recurse_64 admission_region
#include "../nvn/nvn_mtl.m"
#undef task_info
#undef vm_region_recurse_64

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed, unknown, native, map_fail;
static uint64_t vm_lo, vm_hi;
static struct { uint64_t at, size; } regions[4];
static int nr;
#define EXPECT(name, want, got) do { checks++; uint64_t w = (want), g = (got); if (w != g) { failed++; fprintf(stderr, "%s: expected %llu, got %llu\n", name, (unsigned long long)w, (unsigned long long)g); } } while (0)

static kern_return_t admission_task_info(task_name_t task, task_flavor_t flavor, task_info_t out, mach_msg_type_number_t *n) {
    if (native) return task_info(task, flavor, out, n);
    if (unknown || flavor != TASK_VM_INFO) return KERN_FAILURE;
    task_vm_info_data_t *v = (void *)out; memset(v, 0, sizeof *v);
    v->min_address = vm_lo; v->max_address = vm_hi; *n = TASK_VM_INFO_COUNT;
    return KERN_SUCCESS;
}
static kern_return_t admission_region(vm_map_t task, vm_address_t *a, vm_size_t *size, natural_t *depth, vm_region_recurse_info_t out, mach_msg_type_number_t *n) {
    if (native) return vm_region_recurse_64(task, a, size, depth, out, n);
    if (map_fail) return KERN_FAILURE;
    for (int i = 0; i < nr; i++) if (regions[i].at + regions[i].size > *a) {
        *a = regions[i].at; *size = regions[i].size;
        vm_region_submap_info_data_64_t *in = (void *)out; memset(in, 0, sizeof *in);
        in->is_submap = i == 0;   // the whole top-level submap is occupied, including any gaps inside it
        *n = VM_REGION_SUBMAP_INFO_COUNT_64; return KERN_SUCCESS;
    }
    return KERN_INVALID_ADDRESS;
}

@interface AdmissionGPU : NSObject
@property(readonly) NSString *name;
@end
@implementation AdmissionGPU
- (NSString *)name { return @"testgpu"; }
@end
@interface AdmissionDevice : NSObject { @public int opens, compilers, renders, computes; id pipeline; }
@end
@implementation AdmissionDevice
- (id)architecture { return [AdmissionGPU new]; }
- (id)newArchiveWithURL:(NSURL *)url error:(NSError **)error { opens++; return [NSObject new]; }
- (id)newCompilerWithDescriptor:(id)descriptor error:(NSError **)error { compilers++; return nil; }
- (id)newRenderPipelineStateWithDescriptor:(id)descriptor error:(NSError **)error { renders++; return pipeline; }
- (id)newComputePipelineStateWithFunction:(id)function error:(NSError **)error { computes++; return pipeline; }
@end

static void archive_os(NSString *path, uint64_t bytes, uint32_t platform, uint32_t minos, int with_bv) {
    [NSFileManager.defaultManager createDirectoryAtPath:path.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
    int fd = open(path.fileSystemRepresentation, O_CREAT | O_EXCL | O_WRONLY, 0600); if (fd < 0) abort();
    uint32_t ncmds = with_bv ? 2 : 1;
    uint32_t szcmds = (uint32_t)sizeof(struct note_command) + (with_bv ? (uint32_t)sizeof(struct build_version_command) : 0);
    struct mach_header_64 h = {.magic = MH_MAGIC_64, .filetype = MH_GPU_EXECUTE, .ncmds = ncmds, .sizeofcmds = szcmds};
    struct note_command note = {.cmd = LC_NOTE, .cmdsize = sizeof note, .offset = sizeof h + szcmds, .size = 1};
    memcpy(note.data_owner, "AIR_PIPELINE", sizeof "AIR_PIPELINE");
    if (write(fd, &h, sizeof h) != sizeof h || write(fd, &note, sizeof note) != sizeof note) abort();
    if (with_bv) {
        struct build_version_command bv = {.cmd = LC_BUILD_VERSION, .cmdsize = sizeof bv, .platform = platform, .minos = minos};
        if (write(fd, &bv, sizeof bv) != sizeof bv) abort();
    }
    if (ftruncate(fd, (off_t)bytes)) abort();
    close(fd); EXPECT("fixture container valid", 1, arch_file_ok(path));
}
static void archive(NSString *path, uint64_t bytes) { archive_os(path, bytes, 0, 0, 0); }
static void archive_fat_os(NSString *path, uint32_t p0, uint32_t m0, uint32_t p1, uint32_t m1) {
    [NSFileManager.defaultManager createDirectoryAtPath:path.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
    int fd = open(path.fileSystemRepresentation, O_CREAT | O_EXCL | O_WRONLY, 0600); if (fd < 0) abort();
    uint32_t szcmds = (uint32_t)(sizeof(struct note_command) + sizeof(struct build_version_command));
    uint32_t slen = (uint32_t)(sizeof(struct mach_header_64) + szcmds + 16);
    uint32_t off0 = (uint32_t)(sizeof(struct fat_header) + 2 * sizeof(struct fat_arch));
    uint32_t off1 = off0 + slen;
    struct fat_header fh = {.magic = OSSwapHostToBigInt32(FAT_MAGIC), .nfat_arch = OSSwapHostToBigInt32(2)};
    struct fat_arch fa[2] = {
        {.offset = OSSwapHostToBigInt32(off0), .size = OSSwapHostToBigInt32(slen)},
        {.offset = OSSwapHostToBigInt32(off1), .size = OSSwapHostToBigInt32(slen)},
    };
    if (write(fd, &fh, sizeof fh) != sizeof fh || write(fd, fa, sizeof fa) != sizeof fa) abort();
    uint32_t ps[2] = {p0, p1}, ms[2] = {m0, m1};
    for (int i = 0; i < 2; i++) {
        struct mach_header_64 h = {.magic = MH_MAGIC_64, .filetype = MH_GPU_EXECUTE, .ncmds = 2, .sizeofcmds = szcmds};
        struct note_command note = {.cmd = LC_NOTE, .cmdsize = sizeof note, .offset = sizeof h + szcmds, .size = 1};
        memcpy(note.data_owner, "AIR_PIPELINE", sizeof "AIR_PIPELINE");
        struct build_version_command bv = {.cmd = LC_BUILD_VERSION, .cmdsize = sizeof bv, .platform = ps[i], .minos = ms[i]};
        char pad[16] = {0};
        if (write(fd, &h, sizeof h) != sizeof h || write(fd, &note, sizeof note) != sizeof note ||
            write(fd, &bv, sizeof bv) != sizeof bv || write(fd, pad, sizeof pad) != sizeof pad) abort();
    }
    close(fd); EXPECT("fat fixture container valid", 1, arch_file_ok(path));
}
static uint32_t pack_ver(NSInteger maj, NSInteger min, NSInteger pat) {
    return ((uint32_t)maj << 16) | ((uint32_t)MIN(MAX(min, 0), 255) << 8) | (uint32_t)MIN(MAX(pat, 0), 255);
}

int main(int argc, char **argv) { @autoreleasepool {
    if (argc != 2) return 2;
    const uint64_t G = 1ull << 30;
    NSOperatingSystemVersion os = NSProcessInfo.processInfo.operatingSystemVersion;
    const uint32_t host_plat = PLATFORM_MACOS;
    if (!strcmp(argv[1], "os-rules")) {
        char tmp[] = "/tmp/t_pso_admission.XXXXXX"; if (!mkdtemp(tmp)) abort();
        NSString *root = @(tmp);
        AdmissionDevice *dev = [AdmissionDevice new]; g_dev = (id)dev;
        NSString *ok0 = [root stringByAppendingPathComponent:@"ok0.mtl4a"];
        NSString *ok_exact = [root stringByAppendingPathComponent:@"ok_exact.mtl4a"];
        NSString *bad_old = [root stringByAppendingPathComponent:@"bad_old.mtl4a"];
        NSString *bad_new = [root stringByAppendingPathComponent:@"bad_new.mtl4a"];
        NSString *bad_minor = [root stringByAppendingPathComponent:@"bad_minor.mtl4a"];
        NSString *bad_patch = [root stringByAppendingPathComponent:@"bad_patch.mtl4a"];
        NSString *bad_plat = [root stringByAppendingPathComponent:@"bad_plat.mtl4a"];
        NSString *fat_mix = [root stringByAppendingPathComponent:@"fat_mix.mtl4a"];
        NSString *fat_bad = [root stringByAppendingPathComponent:@"fat_bad.mtl4a"];
        archive_os(ok0, 4096, host_plat, pack_ver(os.majorVersion, 0, 0), 1);
        archive_os(ok_exact, 4096, host_plat, pack_ver(os.majorVersion, os.minorVersion, os.patchVersion), 1);
        archive_os(bad_old, 4096, host_plat, pack_ver(os.majorVersion - 1, 0, 0), 1);
        archive_os(bad_new, 4096, host_plat, pack_ver(os.majorVersion + 1, 0, 0), 1);
        archive_os(bad_minor, 4096, host_plat, pack_ver(os.majorVersion, os.minorVersion + 1, 0), 1);
        archive_os(bad_patch, 4096, host_plat, pack_ver(os.majorVersion, os.minorVersion, os.patchVersion + 1), 1);
        archive_os(bad_plat, 4096, PLATFORM_IOS, pack_ver(os.majorVersion, 0, 0), 1);
        archive_fat_os(fat_mix, host_plat, pack_ver(os.majorVersion + 1, 0, 0), host_plat, pack_ver(os.majorVersion, 0, 0));
        archive_fat_os(fat_bad, host_plat, pack_ver(os.majorVersion + 1, 0, 0), PLATFORM_IOS, pack_ver(os.majorVersion, 0, 0));
        arch_reads rd = {0};
        EXPECT("os-rules: major.0.0 ok", 1, arch_file_check(ok0, &rd) && !rd.os_bad);
        memset(&rd, 0, sizeof rd); EXPECT("os-rules: exact ok", 1, arch_file_check(ok_exact, &rd) && !rd.os_bad);
        memset(&rd, 0, sizeof rd); EXPECT("os-rules: older major bad", 1, arch_file_check(bad_old, &rd) && rd.os_bad);
        memset(&rd, 0, sizeof rd); EXPECT("os-rules: newer major bad", 1, arch_file_check(bad_new, &rd) && rd.os_bad);
        if (os.minorVersion < 255) { memset(&rd, 0, sizeof rd); EXPECT("os-rules: newer minor bad", 1, arch_file_check(bad_minor, &rd) && rd.os_bad); }
        if (os.patchVersion < 255) { memset(&rd, 0, sizeof rd); EXPECT("os-rules: newer patch bad", 1, arch_file_check(bad_patch, &rd) && rd.os_bad); }
        memset(&rd, 0, sizeof rd); EXPECT("os-rules: wrong platform bad", 1, arch_file_check(bad_plat, &rd) && rd.os_bad);
        memset(&rd, 0, sizeof rd); EXPECT("os-rules: fat mixed slice ok", 1, arch_file_check(fat_mix, &rd) && !rd.os_bad);
        memset(&rd, 0, sizeof rd); EXPECT("os-rules: fat all bad", 1, arch_file_check(fat_bad, &rd) && rd.os_bad);
        NSError *err = nil;
        EXPECT("os-rules: arch_open skips incompatible", 1, arch_open(bad_new, &err) == nil && err != nil && [err.localizedDescription containsString:@"not compatible with current OS"]);
        EXPECT("os-rules: incompatible never reaches Metal", 0, dev->opens);
        err = nil;
        EXPECT("os-rules: arch_open opens compatible", 1, arch_open(ok0, &err) != nil && err == nil);
        EXPECT("os-rules: compatible reaches Metal", 1, dev->opens);
        [NSFileManager.defaultManager removeItemAtPath:root error:nil];
        printf("t_pso_admission %s: %d checks, %d failed\n", argv[1], checks, failed);
        return failed != 0;
    }
    if (!strcmp(argv[1], "bundle-os-mismatch") || !strcmp(argv[1], "device-os-mismatch")) {
        int dev_bad = !strcmp(argv[1], "device-os-mismatch");
        vm_lo = G; vm_hi = vm_lo + 7 * G + G / 2;   // 3.5 GiB gap after 4 GiB guest reservation (max 1.5 GiB archives + 2 GiB reserve)
        regions[nr++] = (typeof(regions[0])){vm_lo, 4 * G};
        char tmp[] = "/tmp/t_pso_admission.XXXXXX"; if (!mkdtemp(tmp)) abort();
        NSString *root = @(tmp), *bundle = [root stringByAppendingPathComponent:@"bundle"], *device = [root stringByAppendingPathComponent:@"device"];
        NSString *b0 = [bundle stringByAppendingPathComponent:@"testgpu.mtl4a"];
        NSString *b1 = [bundle stringByAppendingPathComponent:@"testgpu-prewarm-00.mtl4a"];
        NSString *d0 = [device stringByAppendingPathComponent:@"0.mtl4a"];
        NSString *dp = [device stringByAppendingPathComponent:@"p00001.mtl4a"];
        NSString *stamp = [device stringByAppendingPathComponent:@"prebuilt.tsv"];
        [NSFileManager.defaultManager createDirectoryAtPath:device withIntermediateDirectories:YES attributes:nil error:nil];
        [@"keep this stamp\n" writeToFile:stamp atomically:YES encoding:NSUTF8StringEncoding error:nil];
        if (dev_bad) {
            // Incompatible old-OS device prebuild file (2.5 GiB) + valid 1.0 GiB file would exceed the 3.5 GiB gap if counted; admission must skip it so pso4_init retires it.
            archive_os(dp, 2 * G + G / 2, host_plat, pack_ver(os.majorVersion - 1, 0, 0), 1);
            archive_os(d0, G, host_plat, pack_ver(os.majorVersion, 0, 0), 1);
        } else {
            // Incompatible bundled archives (3.0 GiB total) + valid 1.5 GiB device archive would exceed the 3.5 GiB gap if bundled files were counted (issue #3561 Run 2).
            archive_os(b0, G + G / 2, host_plat, pack_ver(os.majorVersion + 1, 0, 0), 1);
            archive_os(b1, G + G / 2, host_plat, pack_ver(os.majorVersion + 1, 0, 0), 1);
            archive_os(d0, G + G / 2, host_plat, pack_ver(os.majorVersion, 0, 0), 1);
        }
        setenv("DM_PSO_BUNDLE", bundle.UTF8String, 1); setenv("DM_PSO_ARCHIVE", device.UTF8String, 1); setenv("DM_PSO_MTL4", "1", 1);
        AdmissionDevice *dev = [AdmissionDevice new]; dev->pipeline = [NSObject new]; g_dev = (id)dev;
        pso4_init();
        EXPECT("os-mismatch: compatible device file opened only", 1, dev->opens);
        EXPECT("os-mismatch: Metal 4 admitted", 1, dev->compilers);
        EXPECT("os-mismatch: valid device archive preserved", 1, [NSFileManager.defaultManager fileExistsAtPath:d0]);
        if (dev_bad) {
            EXPECT("device-os-mismatch: old prebuild retired", 0, [NSFileManager.defaultManager fileExistsAtPath:dp]);
            EXPECT("device-os-mismatch: prebuild stamp unlinked", 0, [NSFileManager.defaultManager fileExistsAtPath:stamp]);
        } else {
            EXPECT("bundle-os-mismatch: bundle files untouched", 1, [NSFileManager.defaultManager fileExistsAtPath:b0] && [NSFileManager.defaultManager fileExistsAtPath:b1]);
            EXPECT("bundle-os-mismatch: prebuild stamp preserved", 1, [[NSString stringWithContentsOfFile:stamp encoding:NSUTF8StringEncoding error:nil] isEqualToString:@"keep this stamp\n"]);
        }
        [NSFileManager.defaultManager removeItemAtPath:root error:nil];
        printf("t_pso_admission %s: %d checks, %d failed\n", argv[1], checks, failed);
        return failed != 0;
    }
    int exact = !strcmp(argv[1], "exact"), fragmented = !strcmp(argv[1], "fragmented");
    int admit = !strcmp(argv[1], "ample") || !strcmp(argv[1], "native") || exact, empty = !strcmp(argv[1], "empty");
    unknown = !strcmp(argv[1], "unknown"); native = !strcmp(argv[1], "native");
    map_fail = !strcmp(argv[1], "map-fail");
    vm_lo = G; vm_hi = vm_lo + (admit ? 16 : empty ? 5 : fragmented ? 9 : 7) * G;
    if (exact) vm_hi = vm_lo + 7 * G + G / 2;
    regions[nr++] = (typeof(regions[0])){vm_lo, 4 * G};   // guest reservation
    if (fragmented) regions[nr++] = (typeof(regions[0])){vm_lo + 5 * G + G / 2, G / 2};
    char tmp[] = "/tmp/t_pso_admission.XXXXXX"; if (!mkdtemp(tmp)) abort();
    NSString *root = @(tmp), *bundle = [root stringByAppendingPathComponent:@"bundle"], *device = [root stringByAppendingPathComponent:@"device"];
    NSArray<NSString *> *paths = @[[bundle stringByAppendingPathComponent:@"testgpu.mtl4a"], [bundle stringByAppendingPathComponent:@"testgpu-prewarm-00.mtl4a"], [device stringByAppendingPathComponent:@"0.mtl4a"]];
    if (!empty) for (NSString *p in paths) archive(p, G / 2);
    NSString *stamp = [device stringByAppendingPathComponent:@"prebuilt.tsv"];
    [NSFileManager.defaultManager createDirectoryAtPath:device withIntermediateDirectories:YES attributes:nil error:nil];
    [@"keep this stamp\n" writeToFile:stamp atomically:YES encoding:NSUTF8StringEncoding error:nil];
    setenv("DM_PSO_BUNDLE", bundle.UTF8String, 1); setenv("DM_PSO_ARCHIVE", device.UTF8String, 1); setenv("DM_PSO_MTL4", "1", 1);
    AdmissionDevice *dev = [AdmissionDevice new]; dev->pipeline = [NSObject new]; g_dev = (id)dev;
    pso4_init();
    EXPECT("archive set admitted together", admit ? 3 : 0, dev->opens);
    EXPECT("no compiler on rejection", admit ? 1 : 0, dev->compilers);
    EXPECT("no serializer on rejection", 0, g_arch_cap);
    if (admit && !native) {
        // Newly prebuilt p*.mtl4a files must also obey the 2 GiB address-space reserve before being opened in-run.
        // exact: 1.5 GiB existing + 2.0 GiB reserve fills the 3.5 GiB gap (no room for +0.5 GiB); ample: 12 GiB gap fits it.
        // Adjust vm_hi for exact to reflect the 1.5 GiB already mapped by pso4_init (mocked regions do not grow on open).
        if (exact) regions[nr++] = (typeof(regions[0])){vm_lo + 4 * G, G + G / 2};
        NSString *pnew = [device stringByAppendingPathComponent:@"p00001.mtl4a"];
        archive(pnew, G / 2);
        g_comp4 = (id)[NSObject new];
        arch_adopt_prebuilt();
        g_comp4 = nil;
        EXPECT("adopt respects VA reserve", exact ? 3 : 4, dev->opens);
        unlink(pnew.fileSystemRepresentation);
    }
    EXPECT("fallback disables hybrids", 0, hybrid_on());
    g_shmap = [NSMutableDictionary dictionary]; g_warm_started = 1;   // no shaders or prewarm tasks in this fixture
    EXPECT("fallback skips prebuild", -1, pso_prebuild(1, 1, QOS_CLASS_USER_INITIATED));
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    id<MTLLibrary> lib = [MTLCreateSystemDefaultDevice() newLibraryWithSource:@"#include <metal_stdlib>\nvertex metal::float4 v() { return 0; }\nkernel void k() {}" options:nil error:nil];
    d.vertexFunction = [lib newFunctionWithName:@"v"];
    EXPECT("fixture vertex function", 1, d.vertexFunction != nil);
    EXPECT("render through the device", 1, pso_build(d, 1, NULL) == dev->pipeline);
    id<MTLFunction> k = [lib newFunctionWithName:@"k"];   // dev_cps returns an error for a nil function before reaching the device
    EXPECT("fixture compute function", 1, k != nil);
    EXPECT("compute through the device", 1, cps_new(k, NULL) == dev->pipeline);
    EXPECT("render device call", 1, dev->renders); EXPECT("compute device call", 1, dev->computes);
    if (!empty) for (NSString *p in paths) EXPECT("valid archive preserved", 1, [NSFileManager.defaultManager fileExistsAtPath:p]);
    EXPECT("prebuild stamp preserved", 1, [[NSString stringWithContentsOfFile:stamp encoding:NSUTF8StringEncoding error:nil] isEqualToString:@"keep this stamp\n"]);
    [NSFileManager.defaultManager removeItemAtPath:root error:nil];
    printf("t_pso_admission %s: %d checks, %d failed\n", argv[1], checks, failed);
    return failed != 0;
} }
