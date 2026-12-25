// Retained library input must outlive its temporary source mapping. A synthetic device keeps every buffer, including on failure; no GPU or game files needed.
#import <Metal/Metal.h>
#include <mach/mach.h>
#include <sys/mman.h>
static void *library_map(void *, size_t, int, int, int, off_t);
static int library_unmap(void *, size_t);
static dispatch_data_t library_data_create(const void *, size_t, dispatch_queue_t, dispatch_block_t);
static dispatch_data_t library_data_subrange(dispatch_data_t, size_t, size_t);
static kern_return_t library_task_info(task_name_t, task_flavor_t, task_info_t, mach_msg_type_number_t *);
#define mmap library_map
#define munmap library_unmap
#define dispatch_data_create library_data_create
#define dispatch_data_create_subrange library_data_subrange
#define task_info library_task_info
#include "../nvn/nvn_mtl.m"
#undef mmap
#undef munmap
#undef dispatch_data_create
#undef dispatch_data_create_subrange
#undef task_info

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static _Atomic int live_maps; static int checks, failed, reject_library, fail_data_create, fail_subrange, tight_vm, loose, source_fd;
static _Atomic size_t live_bytes; static size_t peak_bytes, map_budget;   // a borrowed mapping's destructor runs on a global queue
#define EXPECT(name, want, got) do { checks++; uint64_t w_ = (want), g_ = (got); if (w_ != g_) { failed++; fprintf(stderr, "%s: expected %llu, got %llu\n", name, (unsigned long long)w_, (unsigned long long)g_); } } while (0)
static size_t pages(size_t n) { size_t pg = (size_t)getpagesize(); return (n + pg - 1) / pg * pg; }
static void *library_map(void *p, size_t n, int prot, int flags, int fd, off_t off) {
    size_t need = pages(n);
    if (need > map_budget || live_bytes > map_budget - need) { errno = ENOMEM; return MAP_FAILED; }
    void *v = mmap(p, n, prot, flags, fd, off);
    if (v != MAP_FAILED) { live_maps++; live_bytes += need; peak_bytes = MAX(peak_bytes, (size_t)live_bytes); if (fd != g_lib_arena_fd) source_fd = fd; }
    return v;
}
static int library_unmap(void *p, size_t n) {
    int r = munmap(p, n); if (!r) { live_bytes -= pages(n); live_maps--; } return r;   // bytes first: live_maps at 0 means the accounting is done
}
static dispatch_data_t library_data_create(const void *buf, size_t sz, dispatch_queue_t q, dispatch_block_t dtor) {
    if (fail_data_create) return NULL;
    return dispatch_data_create(buf, sz, q, dtor);
}
static dispatch_data_t library_data_subrange(dispatch_data_t d, size_t off, size_t sz) {
    if (fail_subrange) return NULL;
    return dispatch_data_create_subrange(d, off, sz);
}
static kern_return_t library_task_info(task_name_t task, task_flavor_t flavor, task_info_t out, mach_msg_type_number_t *n) {
    if (tight_vm && flavor == TASK_VM_INFO) return KERN_FAILURE;
    return task_info(task, flavor, out, n);
}

@interface LibraryDevice : NSObject { @public NSMutableArray *data; }
@end
@implementation LibraryDevice
- (id)newLibraryWithData:(dispatch_data_t)d error:(NSError **)error {
    int sliced = (!loose && atomic_load(&g_msl_img_whole_state) == 1) || atomic_load(&g_lib_arena_state) == 1;
    if (sliced || lib_borrow()) EXPECT("mapped or sliced backing still live when Metal takes the data", 1, live_maps > 0);
    else EXPECT("source mapping gone before Metal retains the data", 0, live_maps);
    if (loose) EXPECT("loose descriptor closed before entering Metal", 1, source_fd == g_lib_arena_fd || fcntl(source_fd, F_GETFD) == -1);
    if (!data) data = [NSMutableArray array]; [data addObject:d];
    if (reject_library) { if (error) *error = [NSError errorWithDomain:@"fixture" code:1 userInfo:nil]; return nil; }
    return [NSObject new];
}
@end

int main(void) { @autoreleasepool {
    char tmp[] = "/tmp/t_library_data.XXXXXX"; if (!mkdtemp(tmp)) return 2;
    NSString *root = @(tmp), *folder = [root stringByAppendingPathComponent:@"msl"];
    NSString *file = [folder stringByAppendingPathComponent:@"fixture.metallib"];
    NSString *file2 = [folder stringByAppendingPathComponent:@"fixture2.metallib"];
    [NSFileManager.defaultManager createDirectoryAtPath:folder withIntermediateDirectories:YES attributes:nil error:nil];
    NSMutableData *bytes = [NSMutableData dataWithLength:65537], *bytes2 = [NSMutableData dataWithLength:65537];
    for (NSUInteger i = 0; i < bytes.length; i++) {
        ((uint8_t *)bytes.mutableBytes)[i] = (uint8_t)(i * 17);
        ((uint8_t *)bytes2.mutableBytes)[i] = (uint8_t)(i * 31 + 7);
    }
    EXPECT("loose fixture written", 1, [bytes writeToFile:file atomically:YES]);
    LibraryDevice *dev = [LibraryDevice new]; g_dev = (id)dev; g_lib_copy_mode = 1;   // forced copy (DM_MSL_LIB_COPY=1) first
    map_budget = pages(bytes.length); loose = 1;   // one source mapping fits; retained input buffers must not consume the mapping budget
    for (int i = 0; i < 128; i++) { @autoreleasepool {
        id lib = lib_from_file(file, NULL);
        EXPECT("every library loads under a one-library mapping budget", 1, lib != nil);
        EXPECT("library keeps its content digest", 1, [objc_getAssociatedObject(lib, &g_lib_tag) isEqual:lib_digest(bytes.bytes, bytes.length)]);
    } }
    EXPECT("peak source mappings fit one library", map_budget, peak_bytes);
    reject_library = 1; NSError *error = nil;
    EXPECT("Metal load failure returned", 1, lib_from_file(file, &error) == nil && error != nil);
    EXPECT("failure leaves no source mapping", 0, live_maps); reject_library = 0;
    map_budget = 0;
    EXPECT("source mmap failure preserves ENOMEM", 1, lib_from_file(file, &error) == nil && [error.domain isEqual:NSPOSIXErrorDomain] && error.code == ENOMEM);
    map_budget = pages(bytes.length); loose = 0;

    // Forced copy on a packed image: does not map whole, copies the unaligned payload and releases the temporary mapping immediately.
    NSString *packer = [[@(__FILE__) stringByDeletingLastPathComponent] stringByAppendingPathComponent:@"../../tools/shader_lib.py"];
    NSTask *pack = [NSTask new]; pack.executableURL = [NSURL fileURLWithPath:@"/usr/bin/python3"];
    pack.arguments = @[packer, @"pack", folder];
    if (![pack launchAndReturnError:nil]) return 2;
    [pack waitUntilExit]; EXPECT("image packed", 0, pack.terminationStatus);
    g_msl_dir = folder;
    id lib = lib_from_file(file, NULL);
    EXPECT("forced-copy image library loads under the same budget", 1, lib != nil);
    EXPECT("forced-copy image does not map whole", 2, atomic_load(&g_msl_img_whole_state));
    EXPECT("image has the same content digest", 1, [objc_getAssociatedObject(lib, &g_lib_tag) isEqual:lib_digest(bytes.bytes, bytes.length)]);
    EXPECT("no source mappings survive any library", 0, live_maps);
    EXPECT("owned library data count matches succeeded loads", 129, atomic_load(&g_lib_data_n));
    EXPECT("owned library data bytes match succeeded loads", 129 * bytes.length, atomic_load(&g_lib_data_bytes));
    EXPECT("owned library data allocation failures zero", 0, atomic_load(&g_lib_data_fails));
    [NSFileManager.defaultManager removeItemAtPath:[folder stringByAppendingString:@".img"] error:nil];
    for (dispatch_data_t d in dev->data) {
        const void *p = NULL; size_t n = 0; dispatch_data_t mapped = dispatch_data_create_map(d, &p, &n);
        EXPECT("retained data has exact bytes after source deletion", 1, mapped && n == bytes.length && !memcmp(p, bytes.bytes, n));
    }
    msl_image_reset(); g_msl_dir = nil; dev->data = nil;
    EXPECT("missing file reports an error", 1, lib_from_file(file, &error) == nil && error != nil);

    // DM_MSL_LIB_COPY parsing: default slices packed images and borrows loose files on Mac / copies on iOS; =1 forces copy; =0 borrows loose files everywhere.
    unsetenv("DM_MSL_LIB_COPY"); g_lib_copy_mode = -1;
    EXPECT("default copy mode is 0", 0, lib_copy_mode());
    EXPECT("default does not force copy", 0, lib_copy_forced());
    EXPECT("the Mac borrows loose files by default", TARGET_OS_OSX, lib_borrow());
    setenv("DM_MSL_LIB_COPY", "", 1); g_lib_copy_mode = -1;
    EXPECT("empty DM_MSL_LIB_COPY keeps default", 0, lib_copy_mode());
    EXPECT("empty DM_MSL_LIB_COPY keeps borrow default", TARGET_OS_OSX, lib_borrow());
    setenv("DM_MSL_LIB_COPY", "1", 1); g_lib_copy_mode = -1;
    EXPECT("DM_MSL_LIB_COPY=1 forces copy", 1, lib_copy_forced());
    EXPECT("DM_MSL_LIB_COPY=1 disables borrow", 0, lib_borrow());
    setenv("DM_MSL_LIB_COPY", "01", 1); g_lib_copy_mode = -1;
    EXPECT("DM_MSL_LIB_COPY=01 forces copy", 1, lib_copy_forced());
    EXPECT("DM_MSL_LIB_COPY=01 disables borrow", 0, lib_borrow());
    setenv("DM_MSL_LIB_COPY", "0", 1); g_lib_copy_mode = -1;
    EXPECT("DM_MSL_LIB_COPY=0 does not force copy", 0, lib_copy_forced());
    EXPECT("DM_MSL_LIB_COPY=0 borrows", 1, lib_borrow()); unsetenv("DM_MSL_LIB_COPY");

    // Borrowed loose files (Mac default / DM_MSL_LIB_COPY=0): one mapping per library, lives as long as Metal's data, releases on failure too.
    g_lib_copy_mode = 2; loose = 1; map_budget = 64 * pages(bytes.length);
    [NSFileManager.defaultManager createDirectoryAtPath:folder withIntermediateDirectories:YES attributes:nil error:nil];
    EXPECT("loose fixture written again", 1, [bytes writeToFile:file atomically:YES]);
    @autoreleasepool { for (int i = 0; i < 8; i++) {
        id l = lib_from_file(file, NULL);
        EXPECT("borrowed loose library loads", 1, l != nil);
        EXPECT("borrowed loose library keeps its content digest", 1, [objc_getAssociatedObject(l, &g_lib_tag) isEqual:lib_digest(bytes.bytes, bytes.length)]);
    } }
    EXPECT("one live mapping per loose library Metal holds", 8, live_maps);
    for (dispatch_data_t d in dev->data) {
        const void *p = NULL; size_t n = 0; dispatch_data_t mapped = dispatch_data_create_map(d, &p, &n);
        EXPECT("borrowed loose data has the file's bytes", 1, mapped && n == bytes.length && !memcmp(p, bytes.bytes, n));
    }
    reject_library = 1; error = nil;
    @autoreleasepool { EXPECT("borrowed load failure returned with Metal's error", 1, lib_from_file(file, &error) == nil && [error.domain isEqual:@"fixture"]); }
    reject_library = 0;
    EXPECT("Metal keeps the rejected library's mapping while it holds the data", 9, live_maps);
    fail_data_create = 1; error = nil;
    @autoreleasepool { EXPECT("borrowed dispatch_data failure returns ENOMEM", 1, lib_from_file(file, &error) == nil && [error.domain isEqual:NSPOSIXErrorDomain] && error.code == ENOMEM); }
    fail_data_create = 0;
    EXPECT("borrowed dispatch_data failure unmaps immediately", 9, live_maps);
    EXPECT("borrowed dispatch_data failure recorded", 1, atomic_load(&g_lib_data_fails));
    EXPECT("borrowed dispatch_data failure bytes recorded", bytes.length, atomic_load(&g_lib_data_fail_bytes));
    dev->data = nil;
    for (int i = 0; i < 200 && live_maps; i++) usleep(10000);   // the destructor runs on a global queue
    EXPECT("every borrowed loose mapping released with Metal's data", 0, live_maps);
    EXPECT("every borrowed loose mapping byte released", 0, live_bytes);

    // Packed image in default mode: mapped whole ONCE, every library gets a subrange slice (unaligned offsets included), survives image unlink/reset until Metal releases all slices.
    EXPECT("second loose fixture written", 1, [bytes2 writeToFile:file2 atomically:YES]);
    NSTask *pack2 = [NSTask new]; pack2.executableURL = [NSURL fileURLWithPath:@"/usr/bin/python3"];
    pack2.arguments = @[packer, @"pack", folder];
    if (![pack2 launchAndReturnError:nil]) return 2;
    [pack2 waitUntilExit]; EXPECT("two-file image packed for slice test", 0, pack2.terminationStatus);
    NSString *imgPath = [folder stringByAppendingString:@".img"];
    size_t imgSize = (size_t)[[NSFileManager.defaultManager attributesOfItemAtPath:imgPath error:nil] fileSize];
    g_msl_dir = folder; loose = 0; g_lib_copy_mode = 0; peak_bytes = 0; map_budget = pages(imgSize);
    @autoreleasepool { for (int i = 0; i < 32; i++) {
        id l1 = lib_from_file(file, NULL);
        id l2 = lib_from_file(file2, NULL);
        EXPECT("sliced image library 1 loads", 1, l1 != nil);
        EXPECT("sliced image library 2 loads", 1, l2 != nil);
        EXPECT("sliced library 1 keeps its content digest", 1, [objc_getAssociatedObject(l1, &g_lib_tag) isEqual:lib_digest(bytes.bytes, bytes.length)]);
        EXPECT("sliced library 2 keeps its content digest", 1, [objc_getAssociatedObject(l2, &g_lib_tag) isEqual:lib_digest(bytes2.bytes, bytes2.length)]);
    } }
    EXPECT("packed image mapped whole", 1, atomic_load(&g_msl_img_whole_state));
    EXPECT("only one live mapping for all 64 sliced libraries", 1, live_maps);
    EXPECT("peak mapping bytes equal one whole image", pages(imgSize), peak_bytes);
    fail_subrange = 1; error = nil;
    @autoreleasepool { EXPECT("slice subrange failure returns ENOMEM", 1, lib_from_file(file, &error) == nil && [error.domain isEqual:NSPOSIXErrorDomain] && error.code == ENOMEM); }
    fail_subrange = 0;
    EXPECT("slice subrange failure recorded", 2, atomic_load(&g_lib_data_fails));
    EXPECT("slice subrange failure bytes recorded", 2 * bytes.length, atomic_load(&g_lib_data_fail_bytes));
    reject_library = 1; error = nil;
    @autoreleasepool { EXPECT("sliced load failure returns Metal's error", 1, lib_from_file(file2, &error) == nil && [error.domain isEqual:@"fixture"]); }
    reject_library = 0;
    EXPECT("whole image stays one mapping after rejected slice", 1, live_maps);
    [NSFileManager.defaultManager removeItemAtPath:imgPath error:nil];
    msl_image_reset(); g_msl_dir = nil;
    EXPECT("whole mapping stays alive while Metal retains subranges", 1, live_maps);
    for (NSUInteger i = 0; i < dev->data.count; i++) {
        const void *p = NULL; size_t n = 0; dispatch_data_t mapped = dispatch_data_create_map(dev->data[i], &p, &n);
        NSData *want = (i == 64 || (i < 64 && (i & 1))) ? bytes2 : bytes;
        EXPECT("sliced image data has exact bytes after image unlink and reset", 1, mapped && n == want.length && !memcmp(p, want.bytes, n));
    }
    dev->data = nil;
    for (int i = 0; i < 200 && live_maps; i++) usleep(10000);
    EXPECT("whole image mapping released once all subranges are released", 0, live_maps);
    EXPECT("whole image mapping bytes released", 0, live_bytes);

    // Packed image fallback: when address space bounds are unavailable (or whole-image mmap exceeds budget), fall back to per-entry mapping cleanly.
    [NSFileManager.defaultManager createDirectoryAtPath:folder withIntermediateDirectories:YES attributes:nil error:nil];
    EXPECT("fallback fixture 1 written", 1, [bytes writeToFile:file atomically:YES]);
    EXPECT("fallback fixture 2 written", 1, [bytes2 writeToFile:file2 atomically:YES]);
    NSTask *pack3 = [NSTask new]; pack3.executableURL = [NSURL fileURLWithPath:@"/usr/bin/python3"];
    pack3.arguments = @[packer, @"pack", folder];
    if (![pack3 launchAndReturnError:nil]) return 2;
    [pack3 waitUntilExit]; EXPECT("image packed for fallback test", 0, pack3.terminationStatus);
    g_msl_dir = folder; loose = 0; g_lib_copy_mode = 2; map_budget = 64 * pages(bytes.length);
    tight_vm = 1;
    @autoreleasepool { for (int i = 0; i < 4; i++) {
        id l = lib_from_file(file, NULL);
        EXPECT("tight-VM fallback library loads per entry", 1, l != nil);
        EXPECT("tight-VM fallback keeps its content digest", 1, [objc_getAssociatedObject(l, &g_lib_tag) isEqual:lib_digest(bytes.bytes, bytes.length)]);
    } }
    tight_vm = 0;
    EXPECT("tight-VM declined whole-image map", 2, atomic_load(&g_msl_img_whole_state));
    EXPECT("tight-VM borrowed fallback keeps one mapping per library", 4, live_maps);
    dev->data = nil;
    for (int i = 0; i < 200 && live_maps; i++) usleep(10000);
    EXPECT("tight-VM fallback mappings released cleanly", 0, live_maps);
    msl_image_reset();

    // Whole-image mmap failure (budget fits one entry but not the two-file image): falls back to per-entry mapping without losing libraries.
    g_lib_copy_mode = 2; map_budget = pages(bytes.length);
    @autoreleasepool {
        id l = lib_from_file(file2, NULL);
        EXPECT("mmap-ENOMEM fallback library loads per entry", 1, l != nil);
        EXPECT("mmap-ENOMEM fallback keeps its content digest", 1, [objc_getAssociatedObject(l, &g_lib_tag) isEqual:lib_digest(bytes2.bytes, bytes2.length)]);
    }
    EXPECT("mmap-ENOMEM declined whole-image map", 2, atomic_load(&g_msl_img_whole_state));
    EXPECT("mmap-ENOMEM fallback holds one entry mapping", 1, live_maps);
    dev->data = nil;
    for (int i = 0; i < 200 && live_maps; i++) usleep(10000);
    EXPECT("mmap-ENOMEM fallback mapping released cleanly", 0, live_maps);
    msl_image_reset();

    // Whole-image dispatch_data_create failure: immediately unmaps the whole image and declines whole-image slicing.
    g_lib_copy_mode = 0; map_budget = pages(imgSize); fail_data_create = 1; error = nil;
    @autoreleasepool { EXPECT("whole-image data wrapper failure also fails per-entry data create cleanly", 1, lib_from_file(file, &error) == nil && [error.domain isEqual:NSPOSIXErrorDomain] && error.code == ENOMEM); }
    fail_data_create = 0;
    EXPECT("whole-image data wrapper failure unmaps immediately", 0, live_maps);
    EXPECT("whole-image data wrapper failure sets fallback state", 2, atomic_load(&g_msl_img_whole_state));
    msl_image_reset(); g_msl_dir = nil;

    EXPECT("library data count includes all succeeded loads", 206, atomic_load(&g_lib_data_n));
    EXPECT("library data bytes include all succeeded loads", 206 * bytes.length, atomic_load(&g_lib_data_bytes));

    // iOS loose-file sparse arena mode (!lib_borrow && !lib_copy_forced): packs loose .metallib loads into ONE
    // unlinked file-backed MAP_SHARED mapping, unmapping each loose source file before entering Metal, and falling
    // back seamlessly to owned malloc copies once the arena cap is reached.
    [NSFileManager.defaultManager removeItemAtPath:imgPath error:nil];
    [NSFileManager.defaultManager createDirectoryAtPath:folder withIntermediateDirectories:YES attributes:nil error:nil];
    EXPECT("arena loose fixture 1 written", 1, [bytes writeToFile:file atomically:YES]);
    EXPECT("arena loose fixture 2 written", 1, [bytes2 writeToFile:file2 atomically:YES]);
    g_lib_copy_mode = 3;   // neither forced copy (1) nor borrow (2 or 0 on macOS), matching iOS default mode
    g_lib_arena_mode = 1;
    g_lib_arena_min_free = 0;
    size_t arenaCap = 4 * pages(bytes.length);   // room for 3 aligned 65537-byte slices; 4th overflows cleanly to malloc fallback
    g_lib_arena_cap = arenaCap;
    map_budget = arenaCap + pages(bytes.length);
    peak_bytes = 0; loose = 1;
    @autoreleasepool {
        for (int i = 0; i < 6; i++) {
            id l = lib_from_file((i & 1) ? file2 : file, NULL);
            NSData *want = (i & 1) ? bytes2 : bytes;
            EXPECT("arena-backed or overflow loose library loads", 1, l != nil);
            EXPECT("arena-backed or overflow loose library keeps digest", 1, [objc_getAssociatedObject(l, &g_lib_tag) isEqual:lib_digest(want.bytes, want.length)]);
        }
    }
    int arenaFd = g_lib_arena_fd;
    EXPECT("sparse file arena active", 1, atomic_load(&g_lib_arena_state));
    EXPECT("only ONE live mapping backs all arena-sliced loose libraries", 1, live_maps);
    EXPECT("peak mappings bounded to arena + one temporary source file", arenaCap + pages(bytes.length), peak_bytes);
    for (NSUInteger i = 0; i < dev->data.count; i++) {
        const void *p = NULL; size_t n = 0; dispatch_data_t mapped = dispatch_data_create_map(dev->data[i], &p, &n);
        NSData *want = (i & 1) ? bytes2 : bytes;
        EXPECT("arena-sliced and overflow loose libraries hold exact bytes", 1, mapped && n == want.length && !memcmp(p, want.bytes, n));
    }
    lib_arena_reset();
    EXPECT("arena mapping stays alive while Metal retains subrange slices", 1, live_maps);
    dev->data = nil;
    for (int i = 0; i < 200 && live_maps; i++) usleep(10000);
    EXPECT("arena mapping released once Metal drops all slices", 0, live_maps);
    EXPECT("arena descriptor closed once Metal drops all slices", -1, fcntl(arenaFd, F_GETFD));

    [NSFileManager.defaultManager removeItemAtPath:root error:nil];
    printf("t_library_data: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
