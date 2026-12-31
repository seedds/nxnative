// Exercise the production dispatcher with real backing, including protection
// failures and concurrent operations. No alternate allocator implementation.
#include "../dm.h"
#include <assert.h>
#include <errno.h>
#include <signal.h>
#include <stdatomic.h>
#include <sys/mman.h>
#if __has_feature(address_sanitizer) || __has_feature(thread_sanitizer)
#include <sys/syscall.h>
#endif
#include <sys/wait.h>
#include <unistd.h>

static int memory_mprotect(void *addr, size_t size, int prot);
static void *memory_mmap(void *addr, size_t size, int prot, int flags, int fd, off_t offset);
static int memory_pthread_create(pthread_t *thread, const pthread_attr_t *attr, void *(*entry)(void *), void *arg);
static _Noreturn void memory_abort(void);
static int memory_getpagesize(void) {
#ifdef TEST_PAGE_16K
    assert(getpagesize() <= 0x4000);
    return 0x4000;
#else
    return getpagesize();
#endif
}
// The guest-file watcher against a scripted disk (watcher_disk): what it asks the system once a second. Every other thread gets the real calls
#include <sys/param.h>
#include <sys/mount.h>
static unsigned memory_sleep(unsigned seconds);
static int memory_fstatfs(int fd, struct statfs *fs);
static int memory_mincore(const void *addr, size_t len, char *vec);
static _Noreturn void memory_exit(int code);
#include <CoreFoundation/CoreFoundation.h>
static Boolean memory_url_property(CFURLRef url, CFStringRef key, void *value, CFErrorRef *error);
#define getpagesize memory_getpagesize
#define mprotect memory_mprotect
#define mmap memory_mmap
#define pthread_create memory_pthread_create
#define abort memory_abort
#define sleep memory_sleep
#define fstatfs memory_fstatfs
#define mincore memory_mincore
#define _exit memory_exit
#define CFURLCopyResourcePropertyForKey memory_url_property
#include "../hle_svc.c"
#undef CFURLCopyResourcePropertyForKey
#undef _exit
#undef mincore
#undef fstatfs
#undef sleep
#undef abort
#undef pthread_create
#undef mprotect
#undef mmap
#undef getpagesize

static int file_worker_starts;
static int memory_pthread_create(pthread_t *thread, const pthread_attr_t *attr, void *(*entry)(void *), void *arg) {
    if (entry == guest_file_thread) {
        // Check the state at creation so the result does not depend on when the watcher first runs.
        assert(g_gf_n > 0);
        assert(g_heap && g_stack && g_alias && g_alias_cap);
        assert(g_alias_bits && g_alias_exposed && g_alias_rel && g_alias_aged);
        ++file_worker_starts;
    }
    return pthread_create(thread, attr, entry, arg);
}

// The disk of watcher_disk, in bytes, second by second (index 0 is the first second): free space, dirty bytes of the guest files still in memory, and what the system could purge
typedef struct { const char *name; int seconds; double avail[12], dirty[12], purgeable[12]; } disk_script;
static _Thread_local const disk_script *t_disk; static _Thread_local int t_disk_sec; static _Thread_local size_t t_disk_seen; static _Thread_local unsigned *t_disk_imp_calls;
static unsigned memory_sleep(unsigned seconds) {
    if (!t_disk) return sleep(seconds);
    if (++t_disk_sec >= t_disk->seconds) pthread_exit((void *)(intptr_t)0);   // the script is over and the game still runs
    return 0;
}
static int memory_fstatfs(int fd, struct statfs *fs) {
    if (!t_disk) return fstatfs(fd, fs);
    memset(fs, 0, sizeof *fs); fs->f_bsize = 4096; fs->f_bavail = (uint64_t)(t_disk->avail[t_disk_sec] / 4096);
    return 0;
}
static int memory_mincore(const void *addr, size_t len, char *vec) {   // the first pages of the guest's memory are the dirty ones
    if (!t_disk) return mincore(addr, len, vec);
    if (addr == (const void *)g_as) t_disk_seen = 0;
    size_t pg = (size_t)memory_getpagesize(), pages = (len + pg - 1) / pg;
    memset(vec, 0, pages);   // one answer for every page, a last part of one too, as mincore gives
    for (size_t i = 0; i < pages; i++, t_disk_seen += pg) if (t_disk_seen < (size_t)t_disk->dirty[t_disk_sec]) vec[i] = MINCORE_INCORE | MINCORE_MODIFIED;
    return 0;
}
static Boolean memory_url_property(CFURLRef url, CFStringRef key, void *value, CFErrorRef *error) {
    if (!t_disk) return CFURLCopyResourcePropertyForKey(url, key, value, error);
    if (t_disk_imp_calls) (*t_disk_imp_calls)++;
    int64_t v = (int64_t)(t_disk->avail[t_disk_sec] + t_disk->purgeable[t_disk_sec]);
    *(CFNumberRef *)value = CFNumberCreate(NULL, kCFNumberSInt64Type, &v);
    return true;
}
static _Noreturn void memory_exit(int code) {
    if (t_disk) pthread_exit((void *)(intptr_t)((t_disk_sec + 1) * 1000 + code));   // the watcher stopped the game
    _exit(code);
}

static module_t test_modules[2];
module_t *g_mod = test_modules;
int g_nmod;
struct dm_flags g_flag;
void hlecount_svc(int num) { (void)num; }
int svc_thread(int num, uint64_t *regs) { (void)num; (void)regs; return 0; }
static const uint8_t readonly_bytes[0x8000] = { 0x53, [0x7fff] = 0x49 };
static const hle_readonly_shmem readonly_memory = { readonly_bytes, sizeof readonly_bytes };
const hle_readonly_shmem *hle_get_readonly_shmem(uint32_t handle) { return handle == 0x1042 ? &readonly_memory : NULL; }
static hle_transfer_memory transfer_memory;
uint32_t hle_new_transfer_memory(hle_transfer_memory memory) { transfer_memory = memory; return 0x1043; }
int hle_get_transfer_memory(uint32_t handle, hle_transfer_memory *memory) {
    if (handle != 0x1043 || !transfer_memory.size) return 0;
    *memory = transfer_memory;
    return 1;
}
void dm_backtrace(uint64_t fp) { (void)fp; }
// No exlaunch plugin in this fixture (hle_exl.c): no stand-in rtld, and no module code a MapProcessMemory view could be made of
const uint32_t dm_exl_process_handle = 0xFFFF8001u;
int dm_exl_rtld_query(uint64_t addr, uint64_t *base, uint64_t *size, uint64_t *state, uint64_t *perm) { (void)addr; (void)base; (void)size; (void)state; (void)perm; return 0; }
uint64_t dm_exl_rtld_base(void) { return 0; }
uint64_t dm_exl_rtld_size(void) { return 0; }
int dm_exl_view_source_ok(uint64_t src, uint64_t size) { (void)src; (void)size; return 0; }
void dm_exl_code_prepare(uint64_t src) { (void)src; }
int dm_exl_view_add(uint64_t dst, uint64_t src, uint64_t size) { (void)dst; (void)src; (void)size; return 0; }
int dm_exl_view_remove(uint64_t dst, uint64_t src, uint64_t size) { (void)dst; (void)src; (void)size; return 0; }
static int test_sdk_major = 16;
int dm_sdk_major(void) { return test_sdk_major; }
int dm_sdk_ounce(void) {
#ifdef TEST_SDK_OUNCE
    return TEST_SDK_OUNCE;
#else
    return 0;
#endif
}
void guest_clock_read_wait(void) {}
void dm_clock_poll(uint64_t site, const uint64_t *regs) { (void)site; (void)regs; }
uint64_t guest_ns(void) { return 0; }
uint64_t guest_ticks(void) { return 0; }
uint64_t dm_entropy64(void) { return 0; }
int thr_limit_used(void) { return 0; }
int dm_ue_heap_owns(uint64_t a, uint64_t n) { (void)a; (void)n; return 0; } // No Unreal allocator is installed in this fixture.
// This fixture calls the SVC dispatcher directly, without rewritten guest gates.
void gate_obs_set(int id, void (*fn)(uint64_t *, int)) { (void)id; (void)fn; }
module_t *module_of(const void *p) {
    uintptr_t a = (uintptr_t)p;
    for (int i = 0; i < g_nmod; ++i) {
        uintptr_t b = (uintptr_t)g_mod[i].base;
        if (a >= b && a - b < g_mod[i].size) return &g_mod[i];
        if (g_mod[i].patch_off < 0 && a >= b + g_mod[i].patch_off && a < b + g_mod[i].patch_off + g_mod[i].patch_len) return &g_mod[i];
    }
    return NULL;
}

#ifdef TEST_REAL_DIRTY
#include "../../gfx/nvn/nvn_dirty.h"
static void (*write_prepare)(void *, size_t);
static int (*fault_hook)(void *, int, void *);
void dm_fault_hook_register(int (*fn)(void *, int, void *)) { fault_hook = fn; }
void dm_guest_write_prep_register(void (*fn)(void *, size_t)) { write_prepare = fn; }
static void memory_fault(int sig, siginfo_t *info, void *ctx) {
    if (fault_hook && fault_hook(info->si_addr, 1, ctx)) return;
    _exit(128 + sig);
}
#endif
static _Atomic unsigned prepares, protects;
static uintptr_t readonly_base;
static size_t readonly_size;
void dm_guest_write_prepare(void *addr, size_t size) {
    atomic_fetch_add(&prepares, 1);
#ifdef TEST_REAL_DIRTY
    if (write_prepare) write_prepare(addr, size);
#endif
    if (readonly_size && (uintptr_t)addr < readonly_base + readonly_size && readonly_base < (uintptr_t)addr + size) {
        assert(!mprotect((void *)readonly_base, readonly_size, PROT_READ | PROT_WRITE));
        readonly_size = 0;
    }
}

static int fail_protect, fail_mmap, fail_mmap_after;
static size_t mmap_size_limit;
static uint64_t *failure_regs, failure_input[3];
static int64_t failure_mapped;
static size_t failure_heap;
static int failure_nmap;
static unsigned failure_prepares;
static int memory_mprotect(void *addr, size_t size, int prot) {
    size_t pg = memory_getpagesize();
    assert(!((uintptr_t)addr & (pg - 1)) && !(size & (pg - 1)) && size);
    atomic_fetch_add(&protects, 1);
    if (fail_protect) { errno = EACCES; return -1; }
    return mprotect(addr, size, prot);
}
static void *memory_mmap(void *addr, size_t size, int prot, int flags, int fd, off_t offset) {
    if (fail_mmap || (mmap_size_limit && size > mmap_size_limit)) { errno = ENOMEM; return MAP_FAILED; }
    if (fail_mmap_after > 0 && --fail_mmap_after == 0) { errno = ENOMEM; return MAP_FAILED; }
    return mmap(addr, size, prot, flags, fd, offset);
}
static _Noreturn void memory_abort(void) {
    // Only the production fatal path reaches this wrapper; assertion failures
    // cannot pass these checks. No guest return or metadata publication allowed.
    if (!fail_protect || errno != EACCES || !failure_regs ||
        memcmp(failure_regs, failure_input, sizeof failure_input) ||
        g_alias_mapped != failure_mapped || g_heap_cur != failure_heap ||
        g_nmap != failure_nmap || prepares != failure_prepares) _exit(78);
    _exit(77);
}
enum { P = 0x1000, BAD = 0xd401, OOM = 0xd001, LIMIT = 0x10801 };
static uintptr_t alias, stack, heap;
static uint64_t call(unsigned svc, uint64_t x0, uint64_t x1, uint64_t x2) {
    uint64_t r[31] = {x0, x1, x2}; svc_dispatch(svc, r, 0); return r[0];
}
static uint64_t pages(int commit, uintptr_t a, size_t n) { return call(commit ? 0x2c : 0x2d, a, n, 0); }
static uint64_t resize(size_t n) { return call(1, 0, n, 0); }
static uint64_t map(uintptr_t d, uintptr_t s, size_t n) { return call(4, d, s, n); }
static uint64_t unmap(uintptr_t d, uintptr_t s, size_t n) { return call(5, d, s, n); }
static uint64_t info(unsigned id) {
    uint64_t r[31] = {0, id}; svc_dispatch(0x29, r, 0); assert(!r[0]); return r[1];
}
typedef struct { uint64_t base, size; uint32_t state, attr, perm, ipc, device, reserved; } memory_info;
static memory_info query(uintptr_t a) {
    uint8_t out[57]; memset(out, 0xa7, sizeof out);
    uint64_t r[31] = {(uintptr_t)(out + 1), 0, a}; svc_dispatch(6, r, 0);
    assert(!r[0] && !r[1] && out[0] == 0xa7);
    for (unsigned i = 41; i < sizeof out; ++i) assert(out[i] == 0xa7);
    memory_info m; memcpy(&m, out + 1, sizeof m);
    assert(!m.ipc && !m.device && !m.reserved && m.size && a >= m.base && a - m.base < m.size);
    return m;
}
static void expect(uintptr_t a, uintptr_t base, size_t size, unsigned state, unsigned attr, unsigned perm) {
    memory_info m = query(a);
    assert(m.base == base && m.size == size && m.state == state && m.attr == attr && m.perm == perm);
}
static uint32_t shared_svc(int svc, uint32_t handle, uintptr_t addr, size_t size, unsigned permission) {
    uint64_t regs[31] = { handle, addr, size, permission };
    svc_dispatch(svc, regs, 0);
    return (uint32_t)regs[0];
}
static void readonly_shared_memory(void) {
    uintptr_t addr = stack + 0x10000;
    size_t size = sizeof readonly_bytes;
    assert(shared_svc(0x13, 0, addr, size, 1) == 0xe401u);
    assert(shared_svc(0x13, 0x1042, addr, size, 3) == 0xd801u);
    assert(shared_svc(0x13, 0x1042, heap, size, 1) == 0xdc01u);
    assert(shared_svc(0x13, 0x1042, alias, size, 1) == 0xdc01u);
    assert(shared_svc(0x13, 0x1042, alias - memory_getpagesize(), size, 1) == 0xdc01u);
    assert(!pages(1, alias, size));
    assert(!map(addr, alias, size));
    assert(shared_svc(0x13, 0x1042, addr, size, 1) == BAD);
    assert(!unmap(addr, alias, size));
    const uintptr_t destinations[] = {addr, (uintptr_t)g_as};
    for (size_t i = 0; i < sizeof destinations / sizeof *destinations; i++) {
        uintptr_t dst = destinations[i];
        assert(!shared_svc(0x13, 0x1042, dst, size, 1));
        expect(dst, dst, size, 6, 0, 1);
        assert(!memcmp((void *)dst, readonly_bytes, size));
        assert(shared_svc(0x13, 0x1042, dst, size, 1) == BAD);
        assert(!shared_svc(0x14, 0x1042, dst, size, 0));
        assert(query(dst).state == 0);
    }
    assert(!pages(0, alias, size));
}
static void transfer_memory_setup(void) {
    uintptr_t addr = alias + 0x10000;
    size_t size = memory_getpagesize();
    assert(shared_svc(0x15, 0, addr, size, 0) == BAD);   // unbacked
    assert(!pages(1, addr, size));
    assert(shared_svc(0x15, 0, addr + 1, size, 0) == 0xcc01u);
    assert(shared_svc(0x15, 0, addr, size - 1, 0) == 0xca01u);
    assert(shared_svc(0x15, 0, addr, size, 2) == 0xd801u);
    uint64_t regs[31] = {0, addr, size, 0};
    svc_dispatch(0x15, regs, 0);
    assert(!regs[0] && regs[1] == 0x1043 && transfer_memory.address == addr);
    *(uint8_t *)addr = 0x42;
    hle_transfer_mapping mapping = {0};
    assert(hle_map_transfer_memory(&mapping, 0x1043, size, 0));
    assert(mapping.address == addr && *(uint8_t *)mapping.address == 0x42);
    assert(!hle_map_transfer_memory(&mapping, 0x1042, size, 0));
    assert(!hle_map_transfer_memory(&mapping, 0x1043, size * 2, 0));
    assert(!hle_map_transfer_memory(&mapping, 0x1043, size, 1));
    transfer_memory.size = 0;   // The guest closed its own handle.
    assert(pages(0, addr, size) == BAD);
    hle_unmap_transfer_memory(&mapping);
    hle_unmap_transfer_memory(&mapping);
    assert(!pages(0, addr, size));
    transfer_memory = (hle_transfer_memory){addr, size, 0};
    assert(!hle_map_transfer_memory(&mapping, 0x1043, size, 0));
}
static void fatal(unsigned svc, uint64_t x0, uint64_t x1, uint64_t x2) {
    fflush(NULL); pid_t pid = fork(); assert(pid >= 0);
    if (!pid) {
        alarm(5);
        uint64_t r[31] = {x0, x1, x2}; failure_regs = r;
        memcpy(failure_input, r, sizeof failure_input);
        failure_mapped = g_alias_mapped; failure_heap = g_heap_cur;
        // Releases first replace the mapping, then fall back to mprotect. Both
        // must fail to exercise the fatal path without publishing metadata.
        failure_nmap = g_nmap; failure_prepares = prepares; fail_protect = fail_mmap = 1;
        svc_dispatch(svc, r, 0); _exit(79);
    }
    int status; assert(waitpid(pid, &status, 0) == pid);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 77);
}

static void alias_lifecycle(void) {
    assert(!pages(1, alias + 4 * P, 4 * P));
    memset((void *)(alias + 4 * P), 0x53, 4 * P);
    assert(!pages(1, alias + 6 * P, 4 * P));
    assert(g_alias_mapped == 6 * P);
    expect(alias + 7 * P, alias + 4 * P, 6 * P, 5, 0, 3);
    expect((uintptr_t)g_as, (uintptr_t)g_as, heap - (uintptr_t)g_as, 0, 0, 0);
    expect(stack, heap, alias + 4 * P - heap, 0, 0, 0);
    expect(alias + 10 * P, alias + 10 * P, (uintptr_t)g_as + g_reserve - alias - 10 * P, 0, 0, 0);
    for (size_t i = 0; i < 4 * P; ++i) assert(((uint8_t *)alias)[4 * P + i] == 0x53);
    for (size_t i = 8 * P; i < 10 * P; ++i) assert(((uint8_t *)alias)[i] == 0);
    unsigned before = protects;
    assert(!pages(1, alias + 4 * P, 6 * P) && protects == before);
    assert(!pages(0, alias + 5 * P, P));
    expect(alias + 5 * P, alias + 5 * P, P, 0, 0, 0);
    expect(alias + 6 * P, alias + 6 * P, 4 * P, 5, 0, 3);
    assert(*(uint8_t *)(alias + 4 * P) == 0x53 && *(uint8_t *)(alias + 6 * P) == 0x53);
    assert(!pages(1, alias + 5 * P, P));
    for (size_t i = 0; i < P; ++i) assert(((uint8_t *)alias)[5 * P + i] == 0);
    assert(*(uint8_t *)(alias + 4 * P) == 0x53);
    assert(!pages(0, alias, 16 * P) && !pages(0, alias, 16 * P) && !g_alias_mapped);
    // First commit of a logical sibling after its host page was writable must
    // clear retained bytes, even though that logical page was never committed.
    size_t pg = memory_getpagesize();
    assert(!pages(1, alias, P));
    if (pg > P) {
        memset((void *)(alias + P), 0xa9, P);
        assert(!pages(1, alias + P, P));
        for (size_t i = 0; i < P; ++i) assert(((uint8_t *)alias)[P + i] == 0);
    }
    assert(!pages(0, alias, pg));
    assert(pages(1, alias, 0) == BAD && pages(1, alias + 1, P) == BAD);
    assert(pages(1, alias, P + 1) == BAD && pages(1, alias - P, P) == BAD);
    assert(pages(1, UINTPTR_MAX - P + 1, 2 * P) == BAD);
    assert(pages(1, alias + g_alias_cap - P, 2 * P) == BAD);
}

// Device-shared memory (an NVN memory pool's storage, hle_nvn.c) stays mapped until the last pool releases it.
static void device_shared_refused(void) {
    assert(!pages(1, alias, 16 * P));
    memset((void *)alias, 0x6d, 16 * P);
    int64_t mapped = g_alias_mapped;
    dm_device_share((void *)(alias + 4 * P), 4 * P, 1); dm_device_share((void *)(alias + 4 * P), 4 * P, 1);   // two pools over the same storage
    assert(pages(0, alias + 7 * P, 2 * P) == BAD && pages(0, alias, 16 * P) == BAD && pages(0, alias + 4 * P, 4 * P) == BAD);
    assert(g_alias_mapped == mapped);
    for (size_t i = 0; i < 16 * P; ++i) assert(((uint8_t *)alias)[i] == 0x6d);
    assert(!pages(0, alias + 12 * P, 4 * P) && !pages(0, alias, 2 * P));   // beside it: given back
    assert(!pages(1, alias + 2 * P, 2 * P) && !pages(1, alias + 8 * P, 2 * P));   // touching it on either side: still allowed
    dm_device_share((void *)(alias + 4 * P), 4 * P, 0);
    assert(pages(0, alias + 4 * P, P) == BAD);   // the other pool still holds it
    dm_device_share((void *)(alias + 4 * P), 4 * P, 0);
    assert(!pages(0, alias, 16 * P) && !g_alias_mapped);
    assert(!resize(4 * 1024 * 1024));
    dm_device_share((void *)(heap + 3 * 1024 * 1024), P, 1);
    assert(resize(2 * 1024 * 1024) == BAD && g_heap_cur == 4 * 1024 * 1024);
    dm_device_share((void *)(heap + 3 * 1024 * 1024), P, 0);
    dm_device_share((void *)(heap + 1024 * 1024), P, 1);
    assert(!resize(2 * 1024 * 1024) && g_heap_cur == 2 * 1024 * 1024);   // below the new end: left alone
    assert(resize(0) == BAD);
    dm_device_share((void *)(heap + 1024 * 1024), P, 0);
    assert(!resize(0));

    size_t pg = memory_getpagesize(), size = 2 * pg - P;
    uintptr_t dst = stack + P;
    assert(!pages(1, alias, size));
    memset((void *)alias, 0x43, size);
    assert(!map(dst, alias, size));
    *(uint8_t *)dst = 0x52;
    // The first guest page can block the unmap even when it is outside the whole host pages being reclaimed.
    dm_device_share((void *)dst, P, 1);
    assert(unmap(dst, alias, size) == BAD);
    expect(dst, dst, size, 0xb, 0, 3);
    assert(*(uint8_t *)alias == 0x43 && *(uint8_t *)dst == 0x52);
    dm_device_share((void *)dst, P, 0);
    assert(!unmap(dst, alias, size) && *(uint8_t *)alias == 0x52);
    assert(!pages(0, alias, size));
}

// Unmap the middle mapping while the 4 KiB neighbors on both sides are still live.
static void stack_pages_released(void) {
    size_t pg = memory_getpagesize(), last = 3 * pg - P, size = last - P;
    uintptr_t dst = stack + P, src = alias + P;
    assert(!pages(1, alias, 3 * pg));
    memset((void *)src, 0x5a, size);
    *(uint8_t *)alias = 0x18;
    *(uint8_t *)(alias + last) = 0x29;
    assert(!map(stack, alias, P) && !map(stack + last, alias + last, P));
    assert(!map(dst, src, size));
    memset((void *)dst, 0x6b, size);
    assert(!unmap(dst, src, size));
    assert(*(uint8_t *)src == 0x6b && *(uint8_t *)(src + size - 1) == 0x6b);
    assert(*(uint8_t *)stack == 0x18 && *(uint8_t *)(stack + last) == 0x29);
    if (g_gf_n) {
        assert(*(uint8_t *)(stack + pg) == 0x6b);
    } else {
        size_t native_pg = (size_t)getpagesize();
        for (uintptr_t p = stack + pg; p < stack + 2 * pg; p += native_pg) {
            char resident;
            assert(!mincore((void *)p, native_pg, &resident) && !(resident & MINCORE_INCORE));
        }
    }
    memset((void *)src, 0x7c, size);
    assert(!map(dst, src, size) && *(uint8_t *)dst == 0x7c && *(uint8_t *)(dst + size - 1) == 0x7c);
    assert(!unmap(dst, src, size));
    assert(!unmap(stack, alias, P) && !unmap(stack + last, alias + last, P));
    assert(!pages(0, alias, 3 * pg));
}

static void ownership(void) {
    assert(!pages(1, alias, 16 * P));
    memset((void *)alias, 0x34, 16 * P);
    assert(!map(stack + P, alias + P, 2 * P));
    expect(alias + P, alias + P, 2 * P, 5, 1, 0);
    expect(alias, alias, P, 5, 0, 3);
    expect(alias + 3 * P, alias + 3 * P, 13 * P, 5, 0, 3);
    expect(stack + P, stack + P, 2 * P, 0xb, 0, 3);
    assert(map(stack + 8 * P, alias + 2 * P, P) == BAD);
    assert(map(stack + 2 * P, alias + 8 * P, P) == BAD);
    assert(pages(0, alias, 4 * P) == BAD);
    // SDK StandardAllocator extends committed windows across existing stacks.
    // Recommit must preserve the borrowed source and its authoritative copy.
    assert(!pages(1, alias, 4 * P));
    assert(!pages(0, alias, P));
    assert(!pages(1, alias, 4 * P)); // initializes a hole beside the borrowed source
    assert(!pages(1, alias + 15 * P, 2 * P));
    expect(alias + P, alias + P, 2 * P, 5, 1, 0);
    assert(*(uint8_t *)(alias + P) == 0x34);
    assert(call(2, alias + P, P, 3) == BAD && call(3, alias + P, P, 0) == BAD);
    assert(unmap(stack + P, alias + P, P) == BAD);
    assert(unmap(stack + P, alias + 4 * P, 2 * P) == BAD);
    assert(!pages(0, alias, P) && !pages(1, alias, P));
    assert(*(uint8_t *)(alias + P) == 0x34);
    memset((void *)(stack + P), 0x76, 2 * P);
    readonly_base = alias; readonly_size = memory_getpagesize();
    assert(!mprotect((void *)readonly_base, readonly_size, PROT_READ));
    assert(!unmap(stack + P, alias + P, 2 * P) && !readonly_size);
    for (size_t i = P; i < 3 * P; ++i) assert(((uint8_t *)alias)[i] == 0x76);
    expect(alias + P, alias, 17 * P, 5, 0, 3);
    assert(!pages(0, alias, 17 * P));
    assert(map(stack, alias, P) == BAD);
    assert(map(stack + 1, alias, P) == 0xcc01 && map(stack, alias, 0) == 0xca01);
    assert(map(alias, alias, P) == 0xdc01 && map(stack, UINTPTR_MAX - P + 1, 2 * P) == BAD);
    assert(!resize(4 * 1024 * 1024));
    assert(!map(stack, heap + 3 * 1024 * 1024, P));
    assert(resize(2 * 1024 * 1024) == BAD && g_heap_cur == 4 * 1024 * 1024);
    assert(!resize(6 * 1024 * 1024));
    *(uint8_t *)stack = 0x91;
    assert(!unmap(stack, heap + 3 * 1024 * 1024, P));
    assert(*(uint8_t *)(heap + 3 * 1024 * 1024) == 0x91);
    assert(!resize(0));
}

static void module_sources(void) {
    uint8_t *b = mmap(NULL, 0x20000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(b != MAP_FAILED);
    g_mod[0] = (module_t){.base=b, .size=0x20000, .text_end=0x2800, .ro_off=0x2800,
        .data_off=0x3000, .patch_off=0x1e000, .key_page_off=0x8000, .key_page_size=0x4000, .loaded=1};
    g_nmod = 1;
    assert(!mprotect(b, 0x4000, PROT_READ));
    assert(!mprotect(b + 0x8000, 0x4000, PROT_READ));
    assert(!mprotect(b + 0x1c000, 0x4000, PROT_READ));
    assert(map(stack, (uintptr_t)b + 0x3000, P) == BAD);
    assert(map(stack, (uintptr_t)b + 0x7000, 2 * P) == BAD);
    assert(map(stack, (uintptr_t)b + 0x1b000, 2 * P) == BAD);
    assert(!map(stack, (uintptr_t)b + 0x4000, P));
    expect((uintptr_t)b + 0x4000, (uintptr_t)b + 0x4000, P, 4, 1, 0);
    expect((uintptr_t)b + 0x8000, (uintptr_t)b + 0x8000, 0x4000, 4, 0, 1);
    *(uint8_t *)stack = 0x62;
    assert(!unmap(stack, (uintptr_t)b + 0x4000, P) && b[0x4000] == 0x62);
    g_mod[0].nro = 1;
    assert(!map(stack, (uintptr_t)b + 0x4000, P));
    assert(!svc_nro_deactivate(&g_mod[0]) && g_mod[0].loaded);
    assert(!unmap(stack, (uintptr_t)b + 0x4000, P));
    assert(svc_nro_deactivate(&g_mod[0]) && !g_mod[0].loaded);
    assert(map(stack, (uintptr_t)b + 0x4000, P) == BAD);
    g_nmod = 0; memset(g_mod, 0, sizeof test_modules); assert(!munmap(b, 0x20000));
}

// A module with the patch area before the base and a second one after the image (patch_nso.py TWO, EA SPORTS FC 27's 185.6 MB of text): data and bss end at the back area,
// which is reported as CodeData+RX and is no mapping source, like a patch area after the image
static void module_back_patch(void) {
    uint8_t *a = mmap(NULL, 0x30000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0), *b = a + 0x8000;
    assert(a != MAP_FAILED);
    g_mod[0] = (module_t){.base=b, .size=0x28000, .text_end=0x2800, .ro_off=0x2800, .data_off=0x3000, .patch_off=-0x8000, .patch_len=0x4000, .image_size=0x28000,
        .file_image_len=0x4000, .key_page_off=0x10000, .key_page_size=0x4000, .back_off=0x20000, .back_len=0x8000, .loaded=1};
    g_nmod = 1;
    assert(!mprotect(b, 0x4000, PROT_READ));
    assert(!mprotect(b + 0x10000, 0x4000, PROT_READ));
    assert(!mprotect(b + 0x20000, 0x8000, PROT_READ));
    expect((uintptr_t)b - 0x8000, (uintptr_t)b - 0x8000, 0x4000, 4, 0, 5);
    expect((uintptr_t)b - 0x4000, (uintptr_t)b - 0x4000, 0x4000, 0, 0, 0);
    expect((uintptr_t)b + 0x4000, (uintptr_t)b + 0x4000, 0xc000, 4, 0, 3);
    expect((uintptr_t)b + 0x14000, (uintptr_t)b + 0x14000, 0xc000, 4, 0, 3);
    expect((uintptr_t)b + 0x20000, (uintptr_t)b + 0x20000, 0x8000, 4, 0, 5);
    expect((uintptr_t)b + 0x27000, (uintptr_t)b + 0x20000, 0x8000, 4, 0, 5);
    assert(map(stack, (uintptr_t)b + 0x1f000, 2 * P) == BAD);
    assert(map(stack, (uintptr_t)b + 0x20000, P) == BAD);
    assert(!map(stack, (uintptr_t)b + 0x14000, P));
    assert(!unmap(stack, (uintptr_t)b + 0x14000, P));
    g_nmod = 0; memset(g_mod, 0, sizeof test_modules); assert(!munmap(a, 0x30000));
}

// The SDK's module parser starts at zero and advances to each returned block's end.
static void process_memory_walk(void) {
    const uintptr_t nso = 0x10000, nro = 0x30000;
    g_mod[0] = (module_t){.base = (uint8_t *)nro, .size = 3 * P, .ro_off = P, .data_off = 2 * P, .nro = 1};
    g_mod[1] = (module_t){.base = (uint8_t *)nso, .size = 3 * P, .ro_off = P, .data_off = 2 * P, .loaded = 1};
    g_nmod = 2;
    expect(0, 0, nso, 0, 0, 0);
    expect(nso, nso, P, 3, 0, 5);
    expect(nso + P, nso + P, P, 3, 0, 1);
    assert(query(nro).state == 0);
    g_mod[0].loaded = 1;
    expect(nro - 1, nso + 3 * P, nro - (nso + 3 * P), 0, 0, 0);
    expect(nro, nro, P, 3, 0, 5);

    uintptr_t cursor = 0;
    unsigned code_blocks = 0;
    for (unsigned i = 0; i < 20; ++i) {
        memory_info m = query(cursor);
        code_blocks += m.state == 3;
        uintptr_t next = m.base + m.size;
        if (!next) {
            assert(m.state == 0x10 && m.perm == 0 && code_blocks == 4);
            expect(UINTPTR_MAX, m.base, m.size, 0x10, 0, 0);
            g_nmod = 0; memset(g_mod, 0, sizeof test_modules);
            return;
        }
        assert(next > cursor);
        cursor = next;
    }
    assert(!"whole-process QueryMemory walk did not terminate");
}

// Apple has no pthread_barrier. The gate makes races deterministic at entry,
// without assumptions about which operation wins the memory-state lock.
typedef struct { pthread_mutex_t mu; pthread_cond_t cv; unsigned waiting; } gate;
static void gate_wait(gate *g) {
    assert(!pthread_mutex_lock(&g->mu));
    if (++g->waiting == 2) assert(!pthread_cond_broadcast(&g->cv));
    else while (g->waiting < 2) assert(!pthread_cond_wait(&g->cv, &g->mu));
    assert(!pthread_mutex_unlock(&g->mu));
}
typedef struct { gate *start; unsigned svc; uint64_t a, b, c, result; } task;
static void *compete(void *arg) {
    task *t = arg; gate_wait(t->start); t->result = call(t->svc, t->a, t->b, t->c); return NULL;
}
static void race(task *a, task *b) {
    gate g = {PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, 0};
    a->start = b->start = &g; pthread_t ta, tb;
    assert(!pthread_create(&ta, NULL, compete, a) && !pthread_create(&tb, NULL, compete, b));
    assert(!pthread_join(ta, NULL) && !pthread_join(tb, NULL));
    assert(!pthread_cond_destroy(&g.cv) && !pthread_mutex_destroy(&g.mu));
}
static void concurrency(void) {
    for (unsigned i = 0; i < 40; ++i) {
        task h = {.svc=1, .b=8 * 1024 * 1024}, p = {.svc=0x2c, .a=alias, .b=8 * 1024 * 1024};
        race(&h, &p);
        if (mem_map_limit_on()) assert((!h.result && p.result == LIMIT) || (h.result == LIMIT && !p.result));
        else assert(!h.result && !p.result);
        assert(info(I_UsedMem) == DM_GAME_MEM_USED + g_heap_cur + (mem_map_limit_on() ? g_alias_mapped : 0));
        assert(!pages(0, alias, p.b) && !resize(0));
        assert(!pages(1, alias, P));
        task m = {.svc=4, .a=stack, .b=alias, .c=P}, d = {.svc=0x2d, .a=alias, .b=P};
        race(&m, &d);
        assert((!m.result && d.result == BAD) || (m.result == BAD && !d.result));
        if (!m.result) assert(!unmap(stack, alias, P));
        assert(!pages(0, alias, P));
        assert(!resize(4 * 1024 * 1024));
        m.b = heap + 3 * 1024 * 1024; h.b = 2 * 1024 * 1024;
        race(&m, &h);
        assert((!m.result && h.result == BAD) || (m.result == BAD && !h.result));
        if (!m.result) assert(!unmap(stack, m.b, P));
        assert(!resize(0));
        assert(!pages(1, alias, 2 * P));
        m.b = alias;
        task other = {.svc=4, .a=stack + 0x4000, .b=alias, .c=P};
        race(&m, &other);
        assert((!m.result && other.result == BAD) || (m.result == BAD && !other.result));
        assert(!unmap(m.result ? other.a : m.a, alias, P));
        other.a = stack; other.b = alias + P;
        race(&m, &other);
        assert((!m.result && other.result == BAD) || (m.result == BAD && !other.result));
        assert(!unmap(stack, m.result ? other.b : m.b, P));
        assert(!pages(0, alias, 2 * P));
    }
}
static void fragmented_queries(void) {
    // Independent byte-sized model checks word boundaries and free runs across
    // the alias partition. Preserve every live page's marker on overlapping maps.
    enum { N = 160 };
    unsigned char live[N] = {0}; uint32_t rng = 0x13579b;
    for (unsigned step = 0; step < 1000; ++step) {
        rng = rng * 1664525 + 1013904223; unsigned first = rng % N;
        rng = rng * 1664525 + 1013904223; unsigned n = 1 + rng % (N - first);
        int commit = (rng >> 20) & 1;
        assert(!pages(commit, alias + first * P, n * P));
        for (unsigned i = first; i < first + n; ++i) {
            if (commit) {
                assert(*(uint8_t *)(alias + i * P) == (live[i] ? 0x57 : 0));
                *(uint8_t *)(alias + i * P) = 0x57;
            }
            live[i] = commit;
        }
        unsigned total = 0;
        for (unsigned i = 0; i < N; ++i) {
            total += live[i];
            unsigned lo = i, hi = i + 1;
            while (lo && live[lo - 1] == live[i]) --lo;
            while (hi < N && live[hi] == live[i]) ++hi;
            uintptr_t b = !live[i] && !lo ? heap : alias + lo * P;
            uintptr_t e = !live[i] && hi == N ? (uintptr_t)g_as + g_reserve : alias + hi * P;
            expect(alias + i * P, b, e - b, live[i] ? 5 : 0, 0, live[i] ? 3 : 0);
        }
        assert(g_alias_mapped == total * P);
    }
    assert(!pages(0, alias, N * P));
}
static void lazy_commit(void) {
    size_t n = DM_GAME_APP_POOL - DM_GAME_MEM_USED, pg = memory_getpagesize();
    char *resident = malloc(n / pg); assert(resident);
    assert(!pages(1, alias, n));
    assert(!mincore((void *)alias, n, resident));
    size_t count = 0;
    for (size_t i = 0; i < n / pg; ++i) count += !!(resident[i] & MINCORE_INCORE);
    assert(count < 32); // metadata scans must not fault the anonymous backing in
    ((uint8_t *)alias)[0] = 0x98;
    assert(!pages(0, alias, pg) && !pages(1, alias, pg));
    for (size_t i = 0; i < pg; ++i) assert(((uint8_t *)alias)[i] == 0);
    assert(!pages(0, alias, n)); free(resident);
}
static void metadata_limit(void) {
    assert(!pages(1, alias, (MAX_MAP + 1) * P));
    for (unsigned i = 0; i < MAX_MAP; ++i) assert(!map(stack + i * P, alias + i * P, P));
    unsigned before = protects;
    assert(map(stack + MAX_MAP * P, alias + MAX_MAP * P, P) == 0xce01);
    assert(protects == before && g_nmap == MAX_MAP);
    expect(alias + MAX_MAP * P, alias + MAX_MAP * P, P, 5, 0, 3);
    // Releasing one destination makes its metadata available again.
    assert(!unmap(stack + 123 * P, alias + 123 * P, P));
    assert(!map(stack + 123 * P, alias + MAX_MAP * P, P));
    assert(protects == before + 1);
    for (unsigned i = 0; i < MAX_MAP; ++i)
        assert(!unmap(stack + i * P, alias + (i == 123 ? MAX_MAP : i) * P, P));
    assert(!pages(0, alias, (MAX_MAP + 1) * P));
}
#ifdef TEST_REAL_DIRTY
static _Atomic int dirty_done;
static void *protect_worker(void *unused) {
    (void)unused;
    while (!atomic_load(&dirty_done)) nvn_dirty_protect((void *)alias, P);
    return NULL;
}
static void dirty_integration(void) {
    struct sigaction sa = {.sa_sigaction=memory_fault, .sa_flags=SA_SIGINFO};
    sigemptyset(&sa.sa_mask);
    assert(!sigaction(SIGBUS, &sa, NULL) && !sigaction(SIGSEGV, &sa, NULL));
    size_t pg = memory_getpagesize(); assert(pg > P);
    assert(!pages(1, alias, 2 * pg));
    nvn_dirty_add_range((void *)alias, P);
    nvn_dirty_add_range((void *)(alias + P), P);
    *(uint8_t *)alias = 0x29;
    for (unsigned i = 0; i < 20; ++i) {
        nvn_dirty_protect((void *)alias, P);
        nvn_dirty_protect((void *)(alias + P), P);
        uint64_t stamp = nvn_dirty_now();
        assert(!pages(0, alias + P, P) && !pages(1, alias + P, P));
        assert(nvn_dirty_since((void *)alias, P, stamp));
        assert(nvn_dirty_since((void *)(alias + P), P, stamp));
        assert(*(uint8_t *)alias == 0x29 && *(uint8_t *)(alias + P) == 0);
        assert(!map(stack, alias, P));
        *(uint8_t *)stack = 0x29;
        nvn_dirty_protect((void *)alias, P); stamp = nvn_dirty_now();
        assert(!unmap(stack, alias, P));
        assert(nvn_dirty_since((void *)alias, P, stamp));
    }
    pthread_t thread; assert(!pthread_create(&thread, NULL, protect_worker, NULL));
    for (unsigned i = 0; i < 1000; ++i) {
        assert(!pages(0, alias + P, P) && !pages(1, alias + P, P));
        assert(!map(stack, alias, P)); *(uint8_t *)stack = 0x29;
        assert(!unmap(stack, alias, P));
        assert(*(uint8_t *)alias == 0x29 && *(uint8_t *)(alias + P) == 0);
    }
    atomic_store(&dirty_done, 1); assert(!pthread_join(thread, NULL));
    nvn_dirty_remove_range((void *)alias); nvn_dirty_remove_range((void *)(alias + P));
    assert(!pages(0, alias, 2 * pg));
    puts("real GPU dirty tracking: shared-page recommit, copyback and concurrent protection passed");
}
#endif
static void failures(void) {
    fatal(0x2c, alias, 0x4000, 0);
    assert(!pages(1, alias, 0x4000));
    fatal(0x2d, alias, 0x4000, 0);
    fatal(4, stack, alias, P);
    assert(!pages(0, alias, 0x4000));
    fatal(1, 0, 0x200000, 0);
    assert(!resize(0x200000)); fatal(1, 0, 0, 0); assert(!resize(0));
}
static void release_fallback(void) {
    size_t pg = memory_getpagesize();
    assert(!pages(1, alias, pg));
    memset((void *)alias, 0x53, pg);
    fail_mmap = 1;
    assert(!pages(0, alias, pg));
    assert(!g_alias_mapped);
    expect(alias, heap, (uintptr_t)g_as + g_reserve - heap, 0, 0, 0);
    fail_mmap = 0;
    // The fallback retained the old backing: recommit must still clear it.
    assert(!pages(1, alias, pg));
    for (size_t i = 0; i < pg; ++i) assert(((uint8_t *)alias)[i] == 0);
    assert(!pages(0, alias, pg));
    assert(!resize(0x200000));
    fail_mmap = 1;
    assert(!resize(0) && !g_heap_cur);
    fail_mmap = 0;
}
// A heap given back reads 0 when it grows again: a fresh mapping in anonymous memory, and SetHeapSize's zeroing with the guest in files (DM_GUEST_FILE), where the pages keep their bytes
// Wire/unwire individual test pages so background OS sync/pageout cannot clear MINCORE_MODIFIED mid-scan.
// Under ASan/TSan on Darwin, sanitizer_common DYLD-interposes mlock/munlock into silent no-ops (user_wired_count
// stays 0, even through dlsym), so call SYS_mlock/SYS_munlock directly there for these 2-4 test pages.
static int wire_page(const void *addr, size_t len) {
#if __has_feature(address_sanitizer) || __has_feature(thread_sanitizer)
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    return syscall(SYS_mlock, addr, len);
#pragma clang diagnostic pop
#else
    return mlock(addr, len);
#endif
}
static int unwire_page(const void *addr, size_t len) {
#if __has_feature(address_sanitizer) || __has_feature(thread_sanitizer)
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    return syscall(SYS_munlock, addr, len);
#pragma clang diagnostic pop
#else
    return munlock(addr, len);
#endif
}
// The rule that puts the guest in files: the switch when it is set, otherwise a pool and the host's margin over a known room to the memory limit
static void file_rule(void) {
    unsetenv("DM_GUEST_FILE_HOST");
    const uint64_t G = 1ull << 30, M = 1ull << 20, pool9 = 9 * G, pool3 = 0xCD500000, h9 = guest_host_margin(pool9), h3 = guest_host_margin(pool3);
    assert(h9 == pool9 / 2 && h3 == pool3 / 2);   // half the pool
    assert(guest_file_wanted(NULL, pool9, h9, 8 * G) && guest_file_wanted("", pool9, h9, 6 * G));   // Mario Kart World's pool on an 8 and a 6 GiB limit
    assert(guest_file_wanted(NULL, pool9, h9, 11 * G + 993 * M));   // and on the iPad of issue #1184, where the pool alone fitted and the host's memory did not
    assert(!guest_file_wanted(NULL, pool9, 0, 11 * G + 993 * M));   // the rule before the margin
    assert(!guest_file_wanted(NULL, pool3, h3, 7 * G + 993 * M) && !guest_file_wanted(NULL, pool3, h3, 5 * G + 819 * M));   // a Switch game's pool stays anonymous with 8 and 6 GiB limits
    assert(!guest_file_wanted(NULL, pool9, h9, 0));   // no limit known: the Mac
    assert(!guest_file_wanted("0", pool9, h9, 8 * G) && guest_file_wanted("1", pool3, h3, 12 * G) && guest_file_wanted("1", pool3, h3, 0));
    setenv("DM_GUEST_FILE_HOST", "1G", 1); assert(guest_host_margin(pool9) == G);
    setenv("DM_GUEST_FILE_HOST", "0", 1); assert(!guest_host_margin(pool9));
    unsetenv("DM_GUEST_FILE_HOST");

    // Sound O(1) dirty upper bound: min(opened, hw.memsize), falling back to opened when memsize is 0.
    assert(guest_file_dirty_upper(15 * G, 8 * G) == 8 * G);
    assert(guest_file_dirty_upper(5 * G, 8 * G) == 5 * G);
    assert(guest_file_dirty_upper(15 * G, 0) == 15 * G);

    // mincore trigger: skip when avail >= min_free + upper + 2 GiB (or min_free == 0 / avail < 0); run when tight.
    const uint64_t min_free = 2 * G, upper8 = 8 * G;
    assert(!guest_file_need_mincore((double)(12 * G), min_free, upper8));
    assert(guest_file_need_mincore((double)(12 * G - 4096), min_free, upper8));
    assert(!guest_file_need_mincore(1.0 * (double)G, 0, upper8));
    assert(!guest_file_need_mincore(-1.0, min_free, upper8));

    // Reserve calculation: when mincore ran, a 0 dirty count stays 0 (never falls back to upper and triggers exit 87);
    // when mincore failed (< 0), it falls back to 0; when mincore was skipped, it uses the live upper bound.
    assert(guest_file_need_bytes(1, 0.0, upper8) == 0.0);
    assert(guest_file_need_bytes(1, 512.0 * (double)M, upper8) == 512.0 * (double)M);
    assert(guest_file_need_bytes(1, -1.0, upper8) == 0.0);
    assert(guest_file_need_bytes(0, 0.0, upper8) == (double)upper8);
    assert(guest_file_need_bytes(0, 128.0 * (double)M, upper8) == (double)upper8);

    // Chunked multi-slice (> 16 MiB) guest_file_mincore_range: exact dirty-page count across slice boundaries + msync reset.
    {
        size_t pg = (size_t)getpagesize();
        size_t span = (size_t)GF_MINCORE_SLICE_BYTES + 4 * M;   // 20 MiB -> forces >= 2 slices with sched_yield()
        char tmpl[] = "/tmp/t_svc_mincore.XXXXXX";
        int mfd = mkstemp(tmpl);
        assert(mfd >= 0 && !unlink(tmpl) && !ftruncate(mfd, (off_t)span));
        uint8_t *fm = mmap(NULL, span, PROT_READ | PROT_WRITE, MAP_SHARED, mfd, 0);
        assert(fm != MAP_FAILED);

        size_t dirty0 = 0;
        assert(!guest_file_mincore_range(fm, span, pg, &dirty0) && dirty0 == 0);
        // Wire the 4 pages before dirtying them so background OS sync/pageout cannot flush them and clear MINCORE_MODIFIED mid-scan.
        const size_t offs[4] = {0, (size_t)GF_MINCORE_SLICE_BYTES - pg, (size_t)GF_MINCORE_SLICE_BYTES, span - pg};
        for (int i = 0; i < 4; i++) {
            assert(!wire_page(fm + offs[i], pg));
            fm[offs[i]] = (uint8_t)(0x11 * (i + 1));
        }
        size_t dirty1 = 0;
        assert(!guest_file_mincore_range(fm, span, pg, &dirty1) && dirty1 == 4);
        for (int i = 0; i < 4; i++) assert(!unwire_page(fm + offs[i], pg));
        assert(!msync(fm, span, MS_SYNC));
        // Only the written pages have to be clean: a sync can also fill the sparse file's holes, and those pages of zeros, never written here, can still be dirty when msync returns.
        size_t dirty2 = 0;
        for (int i = 0; i < 4; i++) assert(!guest_file_mincore_range(fm + offs[i], pg, pg, &dirty2));
        assert(dirty2 == 0);
        assert(!munmap(fm, span));
        close(mfd);
    }
}
// With the guest in files, what the game gives back in the alias region is punched out by the sweep once it has stayed given back over a whole sweep interval: a page mapped again in between keeps
// its blocks, the rest give theirs back and read 0 when mapped again
static double file_blocks(void) { double b = 0; struct stat st; for (int i = 0; i < g_gf_n; i++) if (!fstat(g_gf_tab[i], &st)) b += st.st_blocks * 512.0; return b; }
static void file_sweep(void) {
    if (!g_gf_n) return;
    size_t pg = memory_getpagesize(); uintptr_t a = alias + 64 * pg;
    guest_file_sweep(); guest_file_sweep();                       // what the tests before gave back
    assert(!pages(1, a, 8 * pg));
    memset((void *)a, 0x77, 8 * pg); assert(!msync((void *)a, 8 * pg, MS_SYNC));
    double b0 = file_blocks(); uint64_t p0 = g_gf_punched;
    assert(b0 >= 8.0 * pg);
    assert(!pages(0, a, 8 * pg));
    guest_file_sweep();                                           // given back since the last sweep: only aged
    assert(g_gf_punched == p0 && file_blocks() == b0);
    assert(!pages(1, a, pg));                                     // in use again: not punched
    guest_file_sweep();
    assert(g_gf_punched == p0 + 7 * pg && file_blocks() <= b0 - 7.0 * pg);
    for (size_t i = 0; i < pg; ++i) assert(((uint8_t *)a)[i] == 0);   // zeroed when mapped again (alias_initialize), as before
    assert(!pages(1, a + pg, 7 * pg));
    for (size_t i = 0; i < 7 * pg; ++i) assert(((uint8_t *)a)[pg + i] == 0);
    assert(!pages(0, a, 8 * pg));
    guest_file_sweep(); guest_file_sweep();
}
static int region_external_pager(const void *addr) {
    vm_address_t a = (vm_address_t)addr; vm_size_t sz = 0; natural_t depth = 0;
    vm_region_submap_info_data_64_t in; mach_msg_type_number_t cnt = VM_REGION_SUBMAP_INFO_COUNT_64;
    for (;;) {
        assert(vm_region_recurse_64(mach_task_self(), &a, &sz, &depth, (vm_region_recurse_info_t)&in, &cnt) == KERN_SUCCESS);
        if (in.is_submap) { depth++; continue; }
        assert(a <= (vm_address_t)addr && (vm_address_t)addr < a + sz);
        return in.external_pager != 0;
    }
}
static void file_bss(void) {
    size_t pg = memory_getpagesize();
    size_t bss_len = (g_gf_n && g_gf_chunk_pref <= (64ull << 20)) ? g_gf_chunk_pref + 2 * pg : 8 * pg;
    size_t total = pg + bss_len + pg;   // [w_page | bss | key_page]
    uint8_t *img = mmap(NULL, total, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(img != MAP_FAILED);
    uint8_t *w_page = img, *bss = img + pg, *key_page = bss + bss_len;
    memset(w_page, 0x11, pg);
    memset(key_page, 0x22, pg);

    // Unaligned base or length is always rejected and left anonymous.
    assert(!dm_guest_file_map_bss("bad", bss + 0x100, pg));
    assert(!dm_guest_file_map_bss("bad", bss, pg + 0x100));
    assert(!dm_guest_file_map_bss("empty", bss, 0));

    if (!g_gf_n) {
        // DM_GUEST_FILE inactive: module .bss stays anonymous.
        assert(!dm_guest_file_map_bss("main", bss, bss_len));
        assert(!dm_guest_file_active() && !region_external_pager(bss));
        assert(!munmap(img, total));
        return;
    }

    // mmap failure leaves .bss anonymous and writable without disturbing neighbors.
    fail_mmap = 1;
    assert(!dm_guest_file_map_bss("main", bss, bss_len));
    fail_mmap = 0;
    assert(atomic_load(&g_gf_nbss) == 0 && !region_external_pager(bss));
    bss[0] = 0x33;
    assert(bss[0] == 0x33 && w_page[0] == 0x11 && key_page[0] == 0x22);

    // Partial-chunk mmap failure (chunk 0 maps, chunk 1 fails) rolls chunk 0 back to anonymous RW.
    if (bss_len > g_gf_chunk_pref) {
        fail_mmap_after = 2;
        assert(!dm_guest_file_map_bss("main", bss, bss_len));
        fail_mmap_after = 0;
        assert(atomic_load(&g_gf_nbss) == 0 && !region_external_pager(bss) && !region_external_pager(bss + bss_len - pg));
        bss[0] = 0x44;
        assert(bss[0] == 0x44 && w_page[0] == 0x11 && key_page[0] == 0x22);
    }

    // Active DM_GUEST_FILE backs .bss with sparse shared files (multi-chunk when bss_len > chunk).
    assert(dm_guest_file_map_bss("main", bss, bss_len) == 1);
    assert(atomic_load(&g_gf_nbss) == 1 && dm_guest_file_active());
    int want_chunks = bss_len > g_gf_chunk_pref ? 2 : 1;
    assert(g_gf_bss[0].nfds == want_chunks && g_gf_bss[0].base == bss && g_gf_bss[0].size == bss_len);
    assert(!region_external_pager(w_page) && !region_external_pager(key_page));
    assert(region_external_pager(bss) && region_external_pager(bss + bss_len - pg));
    assert(w_page[0] == 0x11 && w_page[pg - 1] == 0x11 && key_page[0] == 0x22 && key_page[pg - 1] == 0x22);
    // Fresh sparse file reads all zero (previous anonymous byte 0x33 is replaced).
    assert(bss[0] == 0 && bss[bss_len - 1] == 0);

    // Touch pages in the first and last chunks: guest_file_bss_dirty and guest_file_dirty count them and msync allocates file blocks.
    // Wire the 2 touched pages while checking dirty counts so background OS sync/pageout cannot flush them mid-scan, and check .bss directly
    // so concurrent flushing or sweeping of earlier g_as dirty pages cannot mask the +2-page delta.
    size_t bss_dirty0 = 0;
    assert(!guest_file_bss_dirty(pg, &bss_dirty0) && bss_dirty0 == 0);
    assert(!wire_page(bss, pg) && !wire_page(bss + bss_len - pg, pg));
    memset(bss, 0x5a, pg);
    memset(bss + bss_len - pg, 0xa5, pg);
    size_t bss_dirty1 = 0;
    assert(!guest_file_bss_dirty(pg, &bss_dirty1) && bss_dirty1 == 2);
    assert(guest_file_dirty(pg) >= 2.0 * pg);
    assert(!unwire_page(bss, pg) && !unwire_page(bss + bss_len - pg, pg));
    assert(!msync(bss, pg, MS_SYNC) && !msync(bss + bss_len - pg, pg, MS_SYNC));
    size_t bss_dirty2 = 0;   // of the written pages alone: these files are sparse too (file_rule)
    assert(!guest_file_mincore_range(bss, pg, pg, &bss_dirty2) && !guest_file_mincore_range(bss + bss_len - pg, pg, pg, &bss_dirty2) && bss_dirty2 == 0);
    double bss_blocks = 0;
    for (int k = 0; k < g_gf_bss[0].nfds; k++) {
        struct stat st;
        assert(!fstat(g_gf_bss[0].fds[k], &st));
        bss_blocks += st.st_blocks * 512.0;
    }
    assert(bss_blocks >= 2.0 * pg);

    guest_file_bss_untrack(bss);
    assert(atomic_load(&g_gf_nbss) == 0);
    assert(!munmap(img, total));
}
// The watcher itself (guest_file_thread), a second at a time: the second it stops the game in (exit code 87), 0 when the game still runs at the script's end
typedef struct { const disk_script *disk; unsigned imp_calls; } watcher_disk_ctx;
static void *watcher_disk_thread(void *arg) {
    watcher_disk_ctx *ctx = arg;
    t_disk = ctx->disk; t_disk_sec = -1; t_disk_imp_calls = &ctx->imp_calls;
    return guest_file_thread(NULL);   // leaves through memory_sleep or memory_exit (pthread_exit)
}
static int watcher_disk_run(const disk_script *d, unsigned *imp_calls_out) {
    watcher_disk_ctx ctx = {d, 0};
    pthread_t th; void *code = NULL;
    assert(!(pthread_create)(&th, NULL, watcher_disk_thread, &ctx) && !pthread_join(th, &code));
    int second = (int)(intptr_t)code / 1000, exit_code = (int)(intptr_t)code % 1000;
    assert(exit_code == (second ? 87 : 0));
    if (imp_calls_out) *imp_calls_out = ctx.imp_calls;
    if (second) printf("watcher: %s: stopped in second %d\n", d->name, second); else printf("watcher: %s: went on\n", d->name);
    return second;
}
static void watcher_disk(void) {
    if (g_gf_n) return;   // the guest-file runs have the real watcher at work on the same state
    const double M = 1 << 20;
    char tmpl[] = "/tmp/t_svc_watcher.XXXXXX"; int fd = mkstemp(tmpl);
    assert(fd >= 0 && !unlink(tmpl));
    uint64_t min0 = g_gf_min_free; int tab0 = g_gf_tab[0];
    char dir0[sizeof g_gf_dir]; memcpy(dir0, g_gf_dir, sizeof dir0); snprintf(g_gf_dir, sizeof g_gf_dir, "/tmp");   // where the purgeable space is asked for
    g_gf_tab[0] = fd; g_gf_n = 1; g_gf_min_free = (uint64_t)(100 * M);
    assert(guest_file_opened_bytes((size_t)memory_getpagesize()) >= (uint64_t)(12 * M));   // room for the script's dirty pages
    // 12 MB dirty, and the kernel writes them out from the third second on: the free space falls by what the dirty pages no longer need. The room left is 105 MB throughout, over the 100
    unsigned imp_calls = 0;
    disk_script flushed = {"dirty pages written out", 9, {117*M, 117*M, 109*M, 105*M, 105*M, 105*M, 105*M, 105*M, 105*M}, {12*M, 12*M, 4*M, 0, 0, 0, 0, 0, 0}, {0}};
    assert(watcher_disk_run(&flushed, &imp_calls) == 0 && imp_calls == 1);
    // The same with something else filling the disk: the room falls under the minimum in the fifth second, and the game is stopped then
    disk_script full = {"the disk fills up", 9, {117*M, 117*M, 109*M, 101*M, 95*M, 90*M, 85*M, 80*M, 75*M}, {12*M, 12*M, 4*M, 0, 0, 0, 0, 0, 0}, {0}};
    assert(watcher_disk_run(&full, NULL) == 5);
    // Short of f_bavail, with enough the system can purge: the game goes on, and stops once f_bavail's own room is under half the minimum
    disk_script purge = {"the system can purge", 9, {117*M, 117*M, 90*M, 80*M, 80*M, 80*M, 80*M, 80*M, 80*M}, {12*M, 12*M, 4*M, 0, 0, 0, 0, 0, 0}, {500*M, 500*M, 500*M, 500*M, 500*M, 500*M, 500*M, 500*M, 500*M}};
    assert(watcher_disk_run(&purge, NULL) == 0);
    disk_script half = {"under half the minimum", 9, {117*M, 117*M, 90*M, 49*M, 49*M, 49*M, 49*M, 49*M, 49*M}, {12*M, 12*M, 4*M, 0, 0, 0, 0, 0, 0}, {500*M, 500*M, 500*M, 500*M, 500*M, 500*M, 500*M, 500*M, 500*M}};
    assert(watcher_disk_run(&half, NULL) == 4);
    // The purgeable space, 40 MB, is asked for in the third second; the free space goes on falling. In the sixth the two together are 95 MB, under the minimum: the figure of the
    // third second (130 MB) must not carry the game on to the next time it is asked for
    disk_script spent = {"the purgeable space is not enough", 9, {117*M, 117*M, 90*M, 70*M, 62*M, 55*M, 54*M, 53*M, 52*M}, {12*M, 12*M, 4*M, 0, 0, 0, 0, 0, 0}, {40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M}};
    assert(watcher_disk_run(&spent, NULL) == 6);
    // In second 11 dirty pages are freshly counted (sec % 10 == 1) while purgeable space is still from second 3 (imp_at != sec): when f_bavail falls because purgeable caches grew
    // (real important capacity 55 + 60 = 115 MB >= 100 MB), the watcher must re-read purgeable space before stopping rather than exiting on the lowered second-3 figure (95 MB)
    disk_script purge_grew = {"purgeable space grew by second 11", 12,
        {117*M, 117*M, 90*M, 85*M, 85*M, 85*M, 85*M, 85*M, 85*M, 85*M, 55*M, 55*M},
        {12*M, 12*M, 4*M, 0, 0, 0, 0, 0, 0, 0, 0, 0},
        {40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 60*M, 60*M}};
    assert(watcher_disk_run(&purge_grew, &imp_calls) == 0 && imp_calls == 2);
    // Same second-11 drop with purgeable space still 40 MB (real important capacity 55 + 40 = 95 MB < 100 MB): re-reads and stops in second 11
    disk_script purge_short11 = {"purgeable space short in second 11", 12,
        {117*M, 117*M, 90*M, 85*M, 85*M, 85*M, 85*M, 85*M, 85*M, 85*M, 55*M, 55*M},
        {12*M, 12*M, 4*M, 0, 0, 0, 0, 0, 0, 0, 0, 0},
        {40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M, 40*M}};
    assert(watcher_disk_run(&purge_short11, NULL) == 11);
    g_gf_n = 0; g_gf_tab[0] = tab0; g_gf_min_free = min0; memcpy(g_gf_dir, dir0, sizeof dir0); close(fd);
}
static void heap_regrow(void) {
    assert(!resize(4 * 1024 * 1024));
    memset((void *)(heap + 3 * 1024 * 1024), 0x5a, P);
    assert(!resize(2 * 1024 * 1024) && !resize(4 * 1024 * 1024));
    for (size_t i = 0; i < P; ++i) assert(((uint8_t *)heap)[3 * 1024 * 1024 + i] == 0);
    assert(!resize(0));
}
typedef struct { uint64_t addr; size_t size, guard; } pending_probe_t;
static void *pending_probe_worker(void *arg) {
    pending_probe_t *p = arg;
    p->addr = dm_stack_alloc(p->size, P, 0, p->guard);
    return NULL;
}
static void assert_stack_guards_free(uint64_t dst, size_t size, size_t guard) {
    memory_info lo = query(dst - guard), hi = query(dst + size);
    assert(lo.state == 0 && lo.base <= dst - guard && lo.base + lo.size >= dst);
    assert(hi.state == 0 && hi.base <= dst + size && hi.base + hi.size >= dst + size + guard);
}
static void stack_placement(void) {
    const size_t G = 0x10000, M = 1024 * 1024;
    size_t pg = memory_getpagesize(), stack_cap = info(I_StackSize);
    assert(dm_stack_region_matches(stack, stack + stack_cap));
    assert(!dm_stack_region_matches(stack, stack + stack_cap - P));
    assert(!dm_stack_region_matches(alias, alias + DM_GAME_MEM_ALIAS));
    assert(!dm_stack_region_matches(heap, heap + g_heap_cap));
    assert(!dm_stack_alloc(0, P, 0, G) && !dm_stack_alloc(P, 0, 0, G) && !dm_stack_alloc(P, 0x800, 0, G) && !dm_stack_alloc(stack_cap, P, 0, G));

    // Back 14 MB in the alias region (APP_POOL 16 MB - MEM_USED 2 MB).
    assert(!pages(1, alias, 14 * M));

    // Dual-ended packing: small stacks (< 2 MB) pack bottom-up, large stacks (>= 2 MB) top-down,
    // each host-page aligned with exact guard pages verified through QueryMemory.
    uint64_t s0 = dm_stack_alloc(M, P, 0, G);
    assert(s0 == stack + G && !(s0 & (pg - 1)) && !map(s0, alias, M));
    assert_stack_guards_free(s0, M, G);

    uint64_t big0 = dm_stack_alloc(2 * M, P, 0, G);
    assert(big0 == stack + stack_cap - G - 2 * M && !(big0 & (pg - 1)) && !map(big0, alias + M, 2 * M));
    assert_stack_guards_free(big0, 2 * M, G);

    uint64_t s1 = dm_stack_alloc(M, P, 0, G);
    assert(s1 == s0 + M + G && !(s1 & (pg - 1)) && !map(s1, alias + 3 * M, M));
    assert_stack_guards_free(s1, M, G);

    uint64_t big1 = dm_stack_alloc(2 * M, P, 0, G);
    assert(big1 == big0 - G - 2 * M && !(big1 & (pg - 1)) && !map(big1, alias + 4 * M, 2 * M));
    assert_stack_guards_free(big1, 2 * M, G);

    // Churn small and large stacks across waves: 20 MB region holds 14 MB live (four 2 MB + six 1 MB) without fragmentation failure.
    uint64_t smalls[6] = {s0, s1}, bigs[4] = {big0, big1};
    uint64_t ssrc[6] = {alias, alias + 3 * M}, bsrc[4] = {alias + M, alias + 4 * M};
    for (int i = 2; i < 6; ++i) {
        ssrc[i] = alias + (6 + (size_t)(i - 2)) * M;
        smalls[i] = dm_stack_alloc(M, P, 0, G);
        assert(smalls[i] && !map(smalls[i], ssrc[i], M));
        assert_stack_guards_free(smalls[i], M, G);
    }
    for (int i = 2; i < 4; ++i) {
        bsrc[i] = alias + (10 + 2 * (size_t)(i - 2)) * M;
        bigs[i] = dm_stack_alloc(2 * M, P, 0, G);
        assert(bigs[i] && !map(bigs[i], bsrc[i], 2 * M));
        assert_stack_guards_free(bigs[i], 2 * M, G);
    }

    // Exhaustion: 14 MB + 10 guards live leaves less than (stack_cap - 14 MB) contiguous, so a request larger than the gap returns 0 cleanly.
    assert(!dm_stack_alloc(stack_cap - 14 * M, P, 0, G));

    // Unmap alternating small/large stacks and reallocate repeatedly: freed gaps are reused cleanly.
    for (int round = 0; round < 16; ++round) {
        int si = round % 6, bi = round % 4;
        assert(!unmap(smalls[si], ssrc[si], M));
        assert(!unmap(bigs[bi], bsrc[bi], 2 * M));
        smalls[si] = dm_stack_alloc(M, P, 0, G);
        bigs[bi] = dm_stack_alloc(2 * M, P, 0, G);
        assert(smalls[si] && bigs[bi]);
        assert(!map(smalls[si], ssrc[si], M) && !map(bigs[bi], bsrc[bi], 2 * M));
        assert_stack_guards_free(smalls[si], M, G);
        assert_stack_guards_free(bigs[bi], 2 * M, G);
    }
    for (int i = 0; i < 6; ++i) assert(!unmap(smalls[i], ssrc[i], M));
    for (int i = 0; i < 4; ++i) assert(!unmap(bigs[i], bsrc[i], 2 * M));

    // Concurrent in-flight hint: a second thread asking before the first maps gets a disjoint slot,
    // and both MapMemory calls succeed without collision.
    pending_probe_t probe = {.size = 2 * M, .guard = G};
    pthread_t pt; assert(!pthread_create(&pt, NULL, pending_probe_worker, &probe));
    assert(!pthread_join(pt, NULL));
    assert(probe.addr != 0);
    uint64_t second = dm_stack_alloc(2 * M, P, 0, G);
    assert(second && (second + 2 * M + G <= probe.addr || probe.addr + 2 * M + G <= second));
    assert(!map(probe.addr, alias, 2 * M) && !map(second, alias + 2 * M, 2 * M));
    assert(!unmap(probe.addr, alias, 2 * M) && !unmap(second, alias + 2 * M, 2 * M));

    // Pass-2 fallback: a stale pending hint from an exited thread cannot cause false OOM when the region needs that space.
    if (stack_cap == DM_GAME_MEM_STACK) {
        pending_probe_t stale = {.size = 11 * M, .guard = G};
        assert(!pthread_create(&pt, NULL, pending_probe_worker, &stale));
        assert(!pthread_join(pt, NULL));
        assert(stale.addr != 0);
        uint64_t reclaim = dm_stack_alloc(11 * M, P, 0, G);
        assert(reclaim && !map(reclaim, alias, 11 * M) && !unmap(reclaim, alias, 11 * M));
    }

    // Explicit non-zero align_offset is respected (SDK 12+ AllocateSpace contract).
    uint64_t aligned = dm_stack_alloc(P, 0x10000, 0x3000, 0x4000);
    assert(aligned && ((aligned - 0x3000) % 0x10000) == 0 && !map(aligned, alias, P) && !unmap(aligned, alias, P));

    assert(!pages(0, alias, 14 * M));
    assert(!g_nmap && !g_alias_mapped);
}
// Exercise the real host helper through SDK-shaped test entry points. Its stack
// allocation must reach MapMemory as guest backing and outlive SDK copyback.
#include "../hle_guestthread.c"
static void (*helper_entry)(void *);
static void *helper_arg, *helper_stack;
static size_t helper_size;
static int helper_started, helper_destroyed, helper_freed;
void dm_thread_mark_host(void) {}
void dm_thread_register_host(int prio) { (void)prio; }
void dm_thread_exit_host(void) {}
uint32_t thr_cur_handle(void) { return 0x1001; }
static void *helper_malloc(size_t n) {
    assert(n < 0x200000); assert(!resize(0x200000));
    return (void *)(heap + 32); // unaligned allocation, like SDK malloc
}
static void helper_free(void *p) {
    assert(p == (void *)(heap + 32) && helper_destroyed);
    assert(*(uint8_t *)helper_stack == 0x87); // DestroyThread already copied back
    helper_freed = 1; assert(!resize(0));
}
static int helper_create(void *tt, void (*fn)(void *), void *arg, void *source, size_t n, int prio) {
    (void)tt; (void)prio; helper_entry = fn; helper_arg = arg; helper_stack = source; helper_size = n;
    return (int)map(stack, (uintptr_t)source, n);
}
static void helper_start(void *tt) { (void)tt; helper_entry(helper_arg); helper_started = 1; }
static void helper_wait(void *tt) { (void)tt; assert(helper_started); }
static void helper_destroy(void *tt) {
    (void)tt; assert(!unmap(stack, (uintptr_t)helper_stack, helper_size)); helper_destroyed = 1;
}
void *guest_sym(const char *name) {
    if (!strcmp(name, "malloc")) return helper_malloc;
    if (!strcmp(name, "free")) return helper_free;
    if (!strcmp(name, "_ZN2nn2os12CreateThreadEPNS0_10ThreadTypeEPFvPvES3_S3_mi")) return helper_create;
    if (!strcmp(name, "_ZN2nn2os11StartThreadEPNS0_10ThreadTypeE")) return helper_start;
    if (!strcmp(name, "_ZN2nn2os10WaitThreadEPNS0_10ThreadTypeE")) return helper_wait;
    if (!strcmp(name, "_ZN2nn2os13DestroyThreadEPNS0_10ThreadTypeE")) return helper_destroy;
    assert(0); return NULL;
}
static void helper_body(void *arg) { assert(arg == &helper_started); *(uint8_t *)stack = 0x87; }
static void guest_helper(void) {
    void *tt = dm_guest_thread_spawn(helper_body, &helper_started, 9, 0x10000);
    assert(helper_started && !helper_destroyed && !helper_freed);
    assert(resize(0) == BAD);
    dm_guest_thread_join(tt); assert(helper_freed && !g_nmap && !g_heap_cur);
}
static void *init_worker(void *arg) { *(uint64_t *)arg = info(I_AliasAddr); return NULL; }
// The block: 256 MB in front, the heap region, the stack region, the alias region up to its end. The heap size is the profile's, whatever the stack and alias regions' sizes.
static void layout_order(void) {
    assert(file_worker_starts == (g_gf_n > 0));
    assert(info(I_HeapAddr) == (uint64_t)(uintptr_t)g_as + 0x10000000);
    assert(info(I_HeapSize) == DM_GAME_MEM_RESERVE - DM_GAME_MEM_ALIAS - DM_GAME_MEM_STACK - 0x10000000);
    assert(info(I_StackAddr) == info(I_HeapAddr) + info(I_HeapSize) && info(I_StackSize) == g_stack_cap);
    assert(info(I_AliasAddr) == info(I_StackAddr) + info(I_StackSize));
    if (DM_GAME_MEM_ALIAS_ALIGN) assert(info(I_AliasAddr) % DM_GAME_MEM_ALIAS_ALIGN == 0);
    if (DM_GAME_MEM_39BIT) assert(info(I_AslrAddr) + info(I_AslrSize) <= UINT64_C(1) << 39);   // mem_39bit: the whole block below 2^39
    assert(info(I_AliasAddr) + info(I_AliasSize) == info(I_AslrAddr) + info(I_AslrSize));
    assert(info(I_AslrAddr) == (uint64_t)(uintptr_t)g_as && info(I_AslrSize) == g_reserve);
}
static void ios_va_expansion(void) {
    // Alias policy predicate: only VAM profiles (sys_resource != 0 and mem_alias > 256 MB) under 16 GiB with DM_ALIAS_SIZE unset.
    assert(ios_alias_expand_allowed(NULL, 0x1800000, 0x98000000) == 1);
    assert(ios_alias_expand_allowed("", 0x1800000, 0x98000000) == 1);
    assert(ios_alias_expand_allowed("0x98000000", 0x1800000, 0x98000000) == 0);
    assert(ios_alias_expand_allowed(NULL, 0, 0x98000000) == 0);
    assert(ios_alias_expand_allowed(NULL, 0x2000000, 0x10000000) == 0);
    assert(ios_alias_expand_allowed(NULL, 0x1800000, IOS_PROBE_ALIAS) == 0);
    assert(ios_alias_expand_allowed(NULL, 0x1800000, IOS_PROBE_ALIAS + 0x10000000) == 0);

    // Stack policy predicate: any profile under Horizon's 2 GiB stack region with DM_STACK_SIZE unset.
    assert(ios_stack_expand_allowed(NULL, 0x10000000) == 1);
    assert(ios_stack_expand_allowed("", 0x28000000) == 1);
    assert(ios_stack_expand_allowed("0x10000000", 0x10000000) == 0);
    assert(ios_stack_expand_allowed(NULL, DM_SWITCH_STACK) == 0);
    assert(ios_stack_expand_allowed(NULL, DM_SWITCH_STACK + 0x10000000) == 0);

    // TotK's iOS VAM layout: stack_offset = 2.375 GiB (256 MB front + 2.125 GiB heap), base_stack = 256 MB, base_alias = 2.375 GiB.
    const size_t vam_off = 0x98000000ull, base_st = 0x10000000ull, base_al = 0x98000000ull;
    // Non-VAM layout (GRID Autosport): stack_offset = 3.50 GiB (256 MB front + 3.25 GiB heap), base_stack = 256 MB, base_alias = 256 MB.
    const size_t nvam_off = 0xe0000000ull, nvam_al = 0x10000000ull;
    size_t got_st = 0, got_al = 0;

    // Entitled iOS task (64 GiB single-mmap ceiling): VAM profile expands both stack (2 GiB) and alias (16 GiB), trimming 16 GiB headroom.
    mmap_size_limit = (size_t)64 << 30;
    uint8_t *p = reserve_guest_as(vam_off, base_st, base_al, 0, 1, 1, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == DM_SWITCH_STACK && got_al == IOS_PROBE_ALIAS);
    assert(!munmap(p, vam_off + got_st + got_al));

    // Entitled iOS task on non-VAM profile (GRID Autosport): expands stack to 2 GiB while keeping 256 MB alias.
    p = reserve_guest_as(nvam_off, base_st, nvam_al, 0, 1, 0, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == DM_SWITCH_STACK && got_al == nvam_al);
    assert(!munmap(p, nvam_off + got_st + got_al));

    // Alignment padding is included in the probe and preserved in the returned mapping.
    size_t pad = (size_t)0x100000000ull - (size_t)memory_getpagesize();
    p = reserve_guest_as(vam_off, base_st, base_al, pad, 1, 1, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == DM_SWITCH_STACK && got_al == IOS_PROBE_ALIAS);
    assert(!munmap(p, vam_off + got_st + got_al + pad));

    // Unentitled iOS task (6 GiB ceiling): probe fails cleanly and falls back to the 5.0 GiB VAM / 4.0 GiB non-VAM profile blocks.
    mmap_size_limit = (size_t)6 << 30;
    p = reserve_guest_as(vam_off, base_st, base_al, 0, 1, 1, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == base_st && got_al == base_al);
    assert(!munmap(p, vam_off + got_st + got_al));
    p = reserve_guest_as(nvam_off, base_st, nvam_al, 0, 1, 0, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == base_st && got_al == nvam_al);
    assert(!munmap(p, nvam_off + got_st + got_al));

    // Borderline VA (enough for expanded block alone, not enough for +16 GiB headroom): falls back to preserve headroom.
    mmap_size_limit = vam_off + DM_SWITCH_STACK + IOS_PROBE_ALIAS + ((size_t)4 << 30);
    p = reserve_guest_as(vam_off, base_st, base_al, 0, 1, 1, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == base_st && got_al == base_al);
    assert(!munmap(p, vam_off + got_st + got_al));

    // Independent overrides: DM_STACK_SIZE keeps base stack while expanding alias; DM_ALIAS_SIZE keeps base alias while expanding stack; both off keeps base.
    mmap_size_limit = (size_t)64 << 30;
    p = reserve_guest_as(vam_off, base_st, base_al, 0, 0, 1, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == base_st && got_al == IOS_PROBE_ALIAS);
    assert(!munmap(p, vam_off + got_st + got_al));
    p = reserve_guest_as(vam_off, base_st, base_al, 0, 1, 0, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == DM_SWITCH_STACK && got_al == base_al);
    assert(!munmap(p, vam_off + got_st + got_al));
    p = reserve_guest_as(vam_off, base_st, base_al, 0, 0, 0, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == base_st && got_al == base_al);
    assert(!munmap(p, vam_off + got_st + got_al));

    // Profile already >= 16 GiB alias (20 GiB): keeps 20 GiB alias untouched while still expanding stack to 2 GiB when headroom fits.
    const size_t wide = (size_t)20 << 30;
    p = reserve_guest_as(vam_off, base_st, wide, 0, 1, 1, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == DM_SWITCH_STACK && got_al == wide);
    assert(!munmap(p, vam_off + got_st + got_al));

    // Very wide profile (50 GiB alias) on 64 GiB ceiling: stack probe with +16 GiB headroom fails cleanly and keeps base block.
    const size_t very_wide = (size_t)50 << 30;
    p = reserve_guest_as(vam_off, base_st, very_wide, 0, 1, 0, &got_st, &got_al);
    assert(p != MAP_FAILED && got_st == base_st && got_al == very_wide);
    assert(!munmap(p, vam_off + got_st + got_al));

    // When even the base reservation exceeds the task limit, return MAP_FAILED with base sizes recorded.
    mmap_size_limit = (size_t)1 << 30;
    p = reserve_guest_as(vam_off, base_st, base_al, 0, 1, 1, &got_st, &got_al);
    assert(p == MAP_FAILED && got_st == base_st && got_al == base_al && errno == ENOMEM);
    mmap_size_limit = 0;
}
#if !TARGET_OS_IPHONE && !__has_feature(address_sanitizer)
static void mem_39bit_reservation(void) {
    const uint64_t top = UINT64_C(1) << 39;
    const size_t front = (size_t)2 << 30, gb = (size_t)1 << 30;
    size_t got = 0;
    // Normal Mac probe: shrinks below 64 GB to the largest candidate that fits below 2^39.
    uint8_t *p = reserve_below_2_39(front, 0, SWITCH_ALIAS, 2 * gb, &got);
    assert(p != MAP_FAILED && got >= 2 * gb && got <= SWITCH_ALIAS);
    assert((uint64_t)(uintptr_t)p <= top - (uint64_t)(front + got));
    assert(!munmap(p, front + got));
    // Exact request (want == floor, as when DM_ALIAS_SIZE is set): honors that exact size when it fits below 2^39.
    p = reserve_below_2_39(front, 0, 2 * gb, 2 * gb, &got);
    assert(p != MAP_FAILED && got == 2 * gb && (uint64_t)(uintptr_t)p <= top - (uint64_t)(front + got));
    assert(!munmap(p, front + got));
    // Tight ceiling: steps down to the largest fitting candidate (4 GB under front + 5 GB).
    mmap_size_limit = front + 5 * gb;
    p = reserve_below_2_39(front, 0, SWITCH_ALIAS, 2 * gb, &got);
    assert(p != MAP_FAILED && got == 4 * gb && (uint64_t)(uintptr_t)p <= top - (uint64_t)(front + got));
    assert(!munmap(p, front + got));
    // Nothing fits at or above floor: returns MAP_FAILED cleanly so mem_init_once falls back to reserve_guest_as.
    mmap_size_limit = front + gb;
    got = 0;
    p = reserve_below_2_39(front, 0, SWITCH_ALIAS, 2 * gb, &got);
    assert(p == MAP_FAILED && got == 0);
    mmap_size_limit = 0;
}
#endif
static void snowdrop_pools_gate(void) {
    // Exercise OBS_SNOWDROP_POOLS and OBS_SNOWDROP_PAGES across Mac (64 GB), entitled iOS (16 GB),
    // unentitled iOS (4.375 GB), DM_KEEP_ALIAS_CUTS=1 (region_check), and fail-safe field validation.
    size_t saved_cap = g_alias_cap;
    const char *prev_keep = getenv("DM_KEEP_ALIAS_CUTS");
    char saved_keep[64]; int had_keep = prev_keep != NULL;
    if (had_keep) snprintf(saved_keep, sizeof saved_keep, "%s", prev_keep);
    unsetenv("DM_KEEP_ALIAS_CUTS");

    struct { uint8_t pad[0x90]; uint64_t sizes[3]; } obj;
    const int param = 19 | (22 << 5) | ((0x90 >> 3) << 10);
    uint64_t regs[31];

    // 1. Mac (64 GB) and entitled iOS (16 GB): alias_room() >= 12 GB keeps native 4/4/4 GB and 65,536 pages.
    for (size_t cap_gb = 16; cap_gb <= 64; cap_gb += 48) {
        g_alias_cap = cap_gb << 30;
        obj.sizes[0] = obj.sizes[1] = obj.sizes[2] = SNOWDROP_POOL_ORIG;
        memset(regs, 0, sizeof regs);
        regs[19] = (uint64_t)(uintptr_t)&obj;
        regs[22] = SNOWDROP_TOTAL_ORIG;
        snowdrop_pools(regs, param);
        assert(obj.sizes[0] == SNOWDROP_POOL_ORIG && obj.sizes[1] == SNOWDROP_POOL_ORIG && obj.sizes[2] == SNOWDROP_POOL_ORIG);
        assert(regs[0] == SNOWDROP_TOTAL_ORIG && regs[22] == SNOWDROP_TOTAL_ORIG);
        snowdrop_pages(regs, 0);
        assert(regs[5] == 0x10000);
    }

    // 2. Unentitled iOS (4.375 GB): alias_room() < 12 GB writes the compact profile split and matching page limit.
    g_alias_cap = UINT64_C(0x118000000);
    obj.sizes[0] = obj.sizes[1] = obj.sizes[2] = SNOWDROP_POOL_ORIG;
    memset(regs, 0, sizeof regs);
    regs[19] = (uint64_t)(uintptr_t)&obj;
    regs[22] = SNOWDROP_TOTAL_ORIG;
    snowdrop_pools(regs, param);
    uint64_t want_total = DM_GAME_SNOWDROP_LARGE + DM_GAME_SNOWDROP_512K + DM_GAME_SNOWDROP_64K;
    assert(obj.sizes[0] == DM_GAME_SNOWDROP_64K && obj.sizes[1] == DM_GAME_SNOWDROP_512K && obj.sizes[2] == DM_GAME_SNOWDROP_LARGE);
    assert(regs[0] == want_total && regs[22] == want_total);
    snowdrop_pages(regs, 0);
    assert(regs[5] == (DM_GAME_SNOWDROP_LARGE >> 16));

    // 3. DM_KEEP_ALIAS_CUTS=1 on 64 GB Mac (region_check): forces compact layout.
    g_alias_cap = SWITCH_ALIAS;
    setenv("DM_KEEP_ALIAS_CUTS", "1", 1);
    obj.sizes[0] = obj.sizes[1] = obj.sizes[2] = SNOWDROP_POOL_ORIG;
    memset(regs, 0, sizeof regs);
    regs[19] = (uint64_t)(uintptr_t)&obj;
    regs[22] = SNOWDROP_TOTAL_ORIG;
    snowdrop_pools(regs, param);
    assert(obj.sizes[0] == DM_GAME_SNOWDROP_64K && obj.sizes[1] == DM_GAME_SNOWDROP_512K && obj.sizes[2] == DM_GAME_SNOWDROP_LARGE);
    assert(regs[0] == want_total && regs[22] == want_total);
    snowdrop_pages(regs, 0);
    assert(regs[5] == (DM_GAME_SNOWDROP_LARGE >> 16));
    unsetenv("DM_KEEP_ALIAS_CUTS");

    // 4. Fail-safe: unexpected field values are left untouched and keep native 12 GB / 65,536 pages.
    g_alias_cap = UINT64_C(0x118000000);
    obj.sizes[0] = 0x1234; obj.sizes[1] = SNOWDROP_POOL_ORIG; obj.sizes[2] = SNOWDROP_POOL_ORIG;
    memset(regs, 0, sizeof regs);
    regs[19] = (uint64_t)(uintptr_t)&obj;
    regs[22] = SNOWDROP_TOTAL_ORIG;
    snowdrop_pools(regs, param);
    assert(obj.sizes[0] == 0x1234 && regs[0] == SNOWDROP_TOTAL_ORIG && regs[22] == SNOWDROP_TOTAL_ORIG);
    snowdrop_pages(regs, 0);
    assert(regs[5] == 0x10000);

    g_alias_cap = saved_cap;
    if (had_keep) setenv("DM_KEEP_ALIAS_CUTS", saved_keep, 1);
}
static void monolith_region_gate(void) {
    // Exercise OBS_MONOLITH_REGION across Mac (128 GB Switch 2 alias), entitled iOS (16 GB single-container
    // and 34 GB dual-container with and without SDK region tracking), unentitled iOS (4.375 GB), and zero-room fallback.
    size_t saved_cap = g_alias_cap;
    int saved_calls = atomic_load(&g_monolith_calls);
    uint64_t saved_res = atomic_load(&g_monolith_reserved);
    int saved_nrgn = g_nrgn;
    uint64_t regs[31];

    // 1. Mac 128 GB alias: single and dual containers both keep native 60 GB.
    g_alias_cap = SWITCH2_ALIAS;
    atomic_store(&g_monolith_calls, 0); atomic_store(&g_monolith_reserved, 0); g_nrgn = 0;
    memset(regs, 0, sizeof regs);
    monolith_region(regs, 1);
    assert(regs[0] == MONOLITH_REGION_ORIG);

    atomic_store(&g_monolith_calls, 0); atomic_store(&g_monolith_reserved, 0); g_nrgn = 0;
    monolith_region(regs, 2);
    assert(regs[0] == MONOLITH_REGION_ORIG);
    region_t r1 = {.off = 0x3e00000, .size = MONOLITH_REGION_ORIG};
    region_t *saved_rgn = g_rgn; int saved_rgn_cap = g_rgn_cap;
    g_rgn = &r1; g_nrgn = 1; g_rgn_cap = 1;
    monolith_region(regs, 2);
    assert(regs[0] == MONOLITH_REGION_ORIG);
    g_rgn = saved_rgn; g_nrgn = 0; g_rgn_cap = saved_rgn_cap;

    // 2. Entitled iOS 16 GB probed alias (XC3 / XCX SW2, 1 container): gets 15.6875 GB (0x3ec000000),
    // leaving 256+ MB for the 64 MB extra region and keeping the 4 GB first arena + 9 GB physical probe viable.
    g_alias_cap = IOS_PROBE_ALIAS;
    atomic_store(&g_monolith_calls, 0); atomic_store(&g_monolith_reserved, 0); g_nrgn = 0;
    monolith_region(regs, 1);
    assert(regs[0] == UINT64_C(0x3ec000000));

    // 3. Entitled iOS 34 GB alias (XC2 SW2, 2 containers): splits evenly (~16.84 GB each) with g_rgn tracking.
    g_alias_cap = UINT64_C(0x880000000);
    atomic_store(&g_monolith_calls, 0); atomic_store(&g_monolith_reserved, 0); g_nrgn = 0;
    monolith_region(regs, 2);
    uint64_t c1 = regs[0];
    assert(c1 == UINT64_C(0x436000000));
    r1.off = 0x3e00000; r1.size = c1;
    g_rgn = &r1; g_nrgn = 1; g_rgn_cap = 1;
    monolith_region(regs, 2);
    uint64_t c2 = regs[0];
    assert(c2 == UINT64_C(0x436000000));
    assert(0x3e00000 + c1 + c2 + 0x10000000 <= g_alias_cap);
    g_rgn = saved_rgn; g_nrgn = 0; g_rgn_cap = saved_rgn_cap;

    // 4. Fallback when SDK region gates did not populate g_rgn: call 2 still accounts for call 1's reservation.
    atomic_store(&g_monolith_calls, 0); atomic_store(&g_monolith_reserved, 0); g_nrgn = 0;
    monolith_region(regs, 2);
    assert(regs[0] == UINT64_C(0x436000000));
    monolith_region(regs, 2);
    assert(regs[0] == UINT64_C(0x436000000));

    // 5. Unentitled iOS 4.375 GB alias and zero-room edge case (never returns 0).
    g_alias_cap = UINT64_C(0x118000000);
    atomic_store(&g_monolith_calls, 0); atomic_store(&g_monolith_reserved, 0); g_nrgn = 0;
    monolith_region(regs, 1);
    assert(regs[0] == UINT64_C(0x104000000));
    g_alias_cap = 0x10000000;
    atomic_store(&g_monolith_calls, 0); atomic_store(&g_monolith_reserved, 0); g_nrgn = 0;
    monolith_region(regs, 1);
    assert(regs[0] == MONOLITH_REGION_ORIG);

    g_alias_cap = saved_cap;
    atomic_store(&g_monolith_calls, saved_calls);
    atomic_store(&g_monolith_reserved, saved_res);
    g_nrgn = saved_nrgn;
}
static void re_engine_region_gate(void) {
    // Exercise OBS_RE_ENGINE_REGION across Mac (128 GB Switch 2 alias), entitled iOS (16 GB probed alias
    // with QMI fn 1 before VA and QMI fn 2 after VA), intermediate 8 GB alias, unentitled iOS (4.375 GB),
    // and DM_KEEP_ALIAS_CUTS=1 (region_check).
    size_t saved_cap = g_alias_cap;
    uint64_t saved_va = atomic_load(&g_re_va_size);
    uint64_t saved_gpu = atomic_load(&g_re_gpu_cap);
    int saved_nrgn = g_nrgn;
    region_t *saved_rgn = g_rgn; int saved_rgn_cap = g_rgn_cap;
    const char *prev_keep = getenv("DM_KEEP_ALIAS_CUTS");
    char saved_keep[64]; int had_keep = prev_keep != NULL;
    if (had_keep) snprintf(saved_keep, sizeof saved_keep, "%s", prev_keep);
    unsetenv("DM_KEEP_ALIAS_CUTS");

    uint64_t regs[31];
    const int p_va = 3;                // x3, is_gpu = 0
    const int p_gpu_pre = 10 | (1 << 5); // x10, is_gpu = 1
    const int p_gpu_ret = 9 | (1 << 5);  // x9, is_gpu = 1

    // 1. Mac 128 GB alias: QMI fn 1 -> VA -> (VA reserved in g_rgn) -> QMI fn 2 all keep native 32 GB / 16 GB.
    g_alias_cap = SWITCH2_ALIAS;
    atomic_store(&g_re_va_size, 0); atomic_store(&g_re_gpu_cap, 0); g_nrgn = 0;
    memset(regs, 0, sizeof regs);
    re_engine_region(regs, p_gpu_pre);
    re_engine_region(regs, p_va);
    assert(regs[10] == RE_ENGINE_GPU_ORIG && regs[3] == RE_ENGINE_VA_ORIG);
    region_t r_va = {.off = 0x4410000, .size = regs[3]};
    g_rgn = &r_va; g_nrgn = 1; g_rgn_cap = 1;
    re_engine_region(regs, p_gpu_ret);
    assert(regs[9] == RE_ENGINE_GPU_ORIG);
    g_rgn = saved_rgn; g_nrgn = 0; g_rgn_cap = saved_rgn_cap;

    // 2. Entitled iOS 16 GB probed alias: QMI fn 1 and QMI fn 2 agree across VA reservation, and VA + GPU + headroom fit 16 GB.
    g_alias_cap = IOS_PROBE_ALIAS;
    atomic_store(&g_re_va_size, 0); atomic_store(&g_re_gpu_cap, 0); g_nrgn = 0;
    memset(regs, 0, sizeof regs);
    re_engine_region(regs, p_gpu_pre);
    re_engine_region(regs, p_va);
    uint64_t va16 = regs[3], gpu16 = regs[10];
    uint64_t pool_bound = (uint64_t)DM_GAME_APP_POOL;
    if (!pool_bound || pool_bound > RE_ENGINE_GPU_ORIG) pool_bound = RE_ENGINE_GPU_ORIG;
    if (pool_bound == UINT64_C(0x240000000)) {
        // Switch 2 9 GB app_pool: 8.34375 GB VA (0x216000000) + 7.3203125 GB GPU cap (0x1d4800000).
        assert(va16 == UINT64_C(0x216000000) && gpu16 == UINT64_C(0x1d4800000));
    } else {
        assert(va16 > RE_ENGINE_VA_COMPACT && gpu16 >= RE_ENGINE_GPU_COMPACT);
    }
    uint64_t gpu_used16 = gpu16 < pool_bound ? gpu16 : pool_bound;
    assert(0x3e00000 + va16 + gpu_used16 + STDALLOC_LATER <= g_alias_cap);
    r_va.size = va16; g_rgn = &r_va; g_nrgn = 1; g_rgn_cap = 1;
    re_engine_region(regs, p_gpu_ret);
    assert(regs[9] == gpu16);   // post-VA QMI fn 2 gets the exact same cap as pre-VA QMI fn 1
    g_rgn = saved_rgn; g_nrgn = 0; g_rgn_cap = saved_rgn_cap;

    // 3. Intermediate 8 GB alias: scales proportionally and fits inside 8 GB.
    g_alias_cap = UINT64_C(0x200000000);
    atomic_store(&g_re_va_size, 0); atomic_store(&g_re_gpu_cap, 0); g_nrgn = 0;
    memset(regs, 0, sizeof regs);
    re_engine_region(regs, p_va);
    re_engine_region(regs, p_gpu_ret);
    uint64_t gpu_used8 = regs[9] < pool_bound ? regs[9] : pool_bound;
    assert(regs[3] >= RE_ENGINE_VA_COMPACT && regs[9] >= RE_ENGINE_GPU_COMPACT);
    assert(0x3e00000 + regs[3] + gpu_used8 + STDALLOC_LATER <= g_alias_cap);

    // 4. Unentitled iOS 4.375 GB alias: exact compact 1.25 GB VA + 2.75 GB GPU cap.
    g_alias_cap = UINT64_C(0x118000000);
    atomic_store(&g_re_va_size, 0); atomic_store(&g_re_gpu_cap, 0); g_nrgn = 0;
    memset(regs, 0, sizeof regs);
    re_engine_region(regs, p_gpu_pre);
    re_engine_region(regs, p_va);
    re_engine_region(regs, p_gpu_ret);
    assert(regs[3] == RE_ENGINE_VA_COMPACT && regs[10] == RE_ENGINE_GPU_COMPACT && regs[9] == RE_ENGINE_GPU_COMPACT);

    // 5. DM_KEEP_ALIAS_CUTS=1 on 128 GB Mac (region_check): forces compact 1.25 GB VA + 2.75 GB GPU cap.
    g_alias_cap = SWITCH2_ALIAS;
    setenv("DM_KEEP_ALIAS_CUTS", "1", 1);
    atomic_store(&g_re_va_size, 0); atomic_store(&g_re_gpu_cap, 0); g_nrgn = 0;
    memset(regs, 0, sizeof regs);
    re_engine_region(regs, p_va);
    re_engine_region(regs, p_gpu_pre);
    assert(regs[3] == RE_ENGINE_VA_COMPACT && regs[10] == RE_ENGINE_GPU_COMPACT);
    unsetenv("DM_KEEP_ALIAS_CUTS");

    g_alias_cap = saved_cap;
    atomic_store(&g_re_va_size, saved_va);
    atomic_store(&g_re_gpu_cap, saved_gpu);
    g_rgn = saved_rgn; g_nrgn = saved_nrgn; g_rgn_cap = saved_rgn_cap;
    if (had_keep) setenv("DM_KEEP_ALIAS_CUTS", saved_keep, 1);
}
int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--heap-probe")) {
        mem_init();
        assert(resize(g_heap_cap + 0x200000) == OOM);
        g_nmod = 1; g_mod[0].size = 0xa00000;   // modules larger than mem_used: the pool less the used memory reported still fits, a page more does not
        assert(!resize(DM_GAME_APP_POOL - DM_GAME_MEM_USED) && !resize(0));
        assert(resize(DM_GAME_APP_POOL - DM_GAME_MEM_USED + 0x200000) == LIMIT);
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "--alias-probe")) {   // DM_ALIAS_SIZE sets the alias region; the heap stays as the profile has it
        mem_init();
        assert(info(I_AliasSize) == 0x10000000);
        layout_order();
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "--stack-probe")) {   // DM_STACK_SIZE sets the stack region; exercises compact-region exhaustion and pass-2 stale-hint reclaim
        mem_init();
        alias = info(I_AliasAddr); stack = info(I_StackAddr); heap = info(I_HeapAddr);
        assert(info(I_StackSize) == DM_GAME_MEM_STACK);
        layout_order();
        stack_placement();
        return 0;
    }
#if !TARGET_OS_IPHONE && DM_GAME_MEM_39BIT
    // A gap just large enough for the profile must still work when the Mac's 2 GB stack would not fit.
    if (!getenv("DM_STACK_SIZE") && !getenv("DM_ALIAS_SIZE")) {
        pid_t p = fork(); assert(p >= 0);
        if (!p) {
            mmap_size_limit = DM_GAME_MEM_RESERVE;
            mem_init();
            assert(info(I_StackSize) == DM_GAME_MEM_STACK && info(I_AliasSize) == DM_GAME_MEM_ALIAS);
            layout_order();
            _exit(0);
        }
        int st = 0;
        assert(waitpid(p, &st, 0) == p && WIFEXITED(st) && WEXITSTATUS(st) == 0);
    }
#endif
    // SVC 0x07 ExitProcess: the SDK's exit/_exit path ends with it, and it must end the process rather than return into nn::diag::Abort
    // (Portal 2's LAN crash: Plat_ExitProcess → _exit → svcExitProcess fell through to an empty diag abort). A child process checks the exit status.
    { pid_t p = fork(); assert(p >= 0);
      if (!p) { uint64_t regs[31] = {0}; svc_dispatch(0x07, regs, 0); _exit(99); }
      int st = 0; assert(waitpid(p, &st, 0) == p && WIFEXITED(st) && WEXITSTATUS(st) == 0);
    }
#if !TARGET_OS_IPHONE
    if (!getenv("DM_ALIAS_SIZE")) {
        // SDK 0 (36-bit process layout): Mac reservation uses the 4 GB 36-bit alias floor, stays within 2^36,
        // and (outside ASan) stays in one 64 GB window with low 36 bits >= 8 GB so modules/host stacks cannot collide.
        pid_t p = fork(); assert(p >= 0);
        if (!p) {
            test_sdk_major = 0;
            mem_init();
            size_t want_alias = DM_GAME_MEM_ALIAS > DM_SWITCH_ALIAS_36 ? DM_GAME_MEM_ALIAS : DM_SWITCH_ALIAS_36;
            size_t cap_alias = ((UINT64_C(1) << 36) - ((uintptr_t)g_alias - (uintptr_t)g_as)) & ~((size_t)getpagesize() - 1);
            if (want_alias > cap_alias) want_alias = cap_alias;
            assert(info(I_AliasSize) == want_alias);
            assert(g_reserve <= (UINT64_C(1) << 36));
#if !__has_feature(address_sanitizer)
            uint64_t lo = (uint64_t)(uintptr_t)g_as, hi = lo + (uint64_t)g_reserve;
            assert(hi <= (UINT64_C(1) << 40));
            assert((lo >> 36) == ((hi - 1) >> 36));
            assert((lo & ((UINT64_C(1) << 36) - 1)) >= (UINT64_C(8) << 30));
#endif
            _exit(0);
        }
        int st = 0; assert(waitpid(p, &st, 0) == p && WIFEXITED(st) && WEXITSTATUS(st) == 0);
    }
#endif
    pthread_t threads[8]; uint64_t addresses[8];
    for (unsigned i = 0; i < 8; ++i) assert(!pthread_create(&threads[i], NULL, init_worker, &addresses[i]));
    for (unsigned i = 0; i < 8; ++i) { assert(!pthread_join(threads[i], NULL)); assert(addresses[i] == addresses[0]); }
    alias = addresses[0]; stack = info(I_StackAddr); heap = info(I_HeapAddr);
    assert(info(I_CoreMask) == (dm_sdk_ounce() ? 0x3f : 0x7));
#if !TARGET_OS_IPHONE
    if (!getenv("DM_STACK_SIZE"))
        assert(info(I_StackSize) == DM_SWITCH_STACK);
    if (!getenv("DM_ALIAS_SIZE")) {
        size_t want_alias = dm_sdk_ounce() ? SWITCH2_ALIAS : SWITCH_ALIAS;
        if (DM_GAME_MEM_39BIT) assert(info(I_AliasSize) >= ((size_t)2 << 30) && info(I_AliasSize) <= want_alias);   // mem_39bit: what fits below 2^39
        else assert(info(I_AliasSize) == want_alias);   // the Mac's alias region is the console's (64 GB Switch 1, 128 GB Switch 2), whatever the profile can give an iPhone; DM_ALIAS_SIZE=<mem_alias> runs these tests on an iPhone's
#if !__has_feature(address_sanitizer)
        assert((uint64_t)(uintptr_t)g_as + g_reserve < UINT64_C(1) << 40);
#endif
    }
#endif
    watcher_disk();
    layout_order(); readonly_shared_memory(); transfer_memory_setup();
    lazy_commit(); alias_lifecycle(); device_shared_refused(); ownership(); stack_pages_released(); module_sources(); module_back_patch(); process_memory_walk(); failures(); release_fallback(); file_rule(); file_sweep(); file_bss(); heap_regrow(); stack_placement(); concurrency(); fragmented_queries();
    guest_helper();
    if (!mem_map_limit_on()) metadata_limit();
#ifdef TEST_REAL_DIRTY
    dirty_integration();
#endif
    assert(!g_nmap && !g_alias_mapped && !g_heap_cur);
    assert(info(I_UsedMem) == DM_GAME_MEM_USED);
    uint64_t unknown_info[31] = {0, 0x55};
    svc_dispatch(0x29, unknown_info, 0);
    assert(unknown_info[0] == 0xf001 && unknown_info[1] == 0x55);
    {
        // Unimplemented SVCs log a single [RED] line and keep returning 0.
        int pfd[2], saved_err = dup(STDERR_FILENO);
        assert(saved_err >= 0 && !pipe(pfd));
        fflush(stderr);
        assert(dup2(pfd[1], STDERR_FILENO) >= 0);
        close(pfd[1]);
        uint64_t unimpl1[31] = {1, 2, 3}, unimpl2[31] = {4, 5, 6};
        assert(svc_dispatch(0xfe, unimpl1, 0) == 0 && unimpl1[0] == 0);
        assert(svc_dispatch(0xfe, unimpl2, 0) == 0 && unimpl2[0] == 0);
        fflush(stderr);
        assert(dup2(saved_err, STDERR_FILENO) >= 0);
        close(saved_err);
        char buf[512] = {0};
        ssize_t n = read(pfd[0], buf, sizeof buf - 1);
        close(pfd[0]);
        assert(n > 0);
        char *first = strstr(buf, "[RED] SVC 0xfe ");
        assert(first && strstr(first, "(placeholder returns success)"));
        assert(!strstr(first + 1, "[RED] SVC 0xfe "));
    }
    // Offline NRO copies are not extra guest memory: the game allocates their buffers in its heap. Ordinary modules' large bss still counts.
    g_nmod = 2;
    g_mod[0] = (module_t){.size=0x10000000, .file_image_len=0x100000, .patch_off=-0x2000000};
    g_mod[1] = (module_t){.size=0x160000000, .file_image_len=0x100000, .patch_off=-0x2000000, .nro=1};
    assert(info(I_UsedMem) == DM_GAME_MEM_USED + 0xff00000);
    assert(info(I_UsedNonSys) == DM_GAME_MEM_USED + 0xff00000);
    g_mod[0].back_len = 0x40000;   // a back patch area (patch_nso.py TWO) is code from the file, not bss
    assert(info(I_UsedMem) == DM_GAME_MEM_USED + 0xfec0000);
    // SetHeapSize charges the used memory GetInfo reports, not the size of the rewritten modules (patch areas and key pages): a heap of total − used fits however large the host's copies
    // are (MIO: Memories in Orbit, 68 MB of modules against the default 64 MB, was refused the heap nninitStartup asks for; GitHub issue #941). A byte more is ResultLimitReached
    g_nmod = 1; g_mod[0] = (module_t){.size=4 * DM_GAME_APP_POOL, .patch_off=0x100000};
    assert(info(I_UsedMem) == DM_GAME_MEM_USED);
    size_t room = (DM_GAME_APP_POOL - info(I_UsedMem)) & ~(size_t)0x1fffff;
    assert(room <= g_heap_cap && !resize(room) && info(I_UsedMem) == DM_GAME_MEM_USED + room && !resize(0));
    assert(resize(DM_GAME_APP_POOL - DM_GAME_MEM_USED + P) == 0x10801 && !g_heap_cur);
    g_nmod = 0;
    // dm_guest_regions and SDK 0 36-bit HIPC address resolution: resolves backed heap, mapped stack, and mapped alias
    // addresses when unique, leaves unbacked pointers unchanged, and rejects ambiguous 64 GB collisions.
    {
        uint64_t reg_as = 0, reg_as_n = 0, reg_stack = 0, reg_stack_n = 0;
        dm_guest_regions(&reg_as, &reg_as_n, &reg_stack, &reg_stack_n);
        assert(reg_as == (uintptr_t)g_as && reg_as_n == g_reserve && reg_stack == stack && reg_stack_n == info(I_StackSize));

        uint64_t low_mask = (UINT64_C(1) << 36) - 1, out = 0;
        assert(!resize(0x200000));
        uint64_t h_ptr = heap + 0x1234;
        assert(dm_guest_as_resolve_36(h_ptr & low_mask, 0x100, &out) == 1 && out == h_ptr);
        uint64_t h_unbacked = (heap + g_heap_cur + 0x1000) & low_mask;
        assert(dm_guest_as_resolve_36(h_unbacked, 0x100, &out) == 0 && out == h_unbacked);

        assert(!pages(1, alias, 0x20000));
        uint64_t a_ptr = alias + 0x4560;
        assert(dm_guest_as_resolve_36(a_ptr & low_mask, 0x100, &out) == 1 && out == a_ptr);
        uint64_t a_unbacked = (alias + 0x30000) & low_mask;
        assert(dm_guest_as_resolve_36(a_unbacked, 0x100, &out) == 0 && out == a_unbacked);

        uint64_t s_dst = dm_stack_alloc(0x10000, P, 0, 0x4000);
        assert(s_dst && !map(s_dst, alias, 0x10000));
        assert(dm_guest_as_resolve_36((s_dst + 0x800) & low_mask, 0x80, &out) == 1 && out == s_dst + 0x800);
        assert(!unmap(s_dst, alias, 0x10000));
        assert(!pages(0, alias, 0x20000));
        assert(!resize(0));

        // Synthetic >64 GB block check: unique backed candidates resolve, unbacked stay unchanged,
        // and two backed candidates separated by 64 GB (e.g. live heap at h=7 and mapped alias at h=8,
        // or mapped stack at h=7 and mapped alias at h=8) are rejected as ambiguous (-1, out=0).
        uint8_t *orig_as = g_as, *orig_heap = g_heap, *orig_alias = g_alias;
        size_t orig_res = g_reserve, orig_hcur = g_heap_cur, orig_acap = g_alias_cap;
        g_as = (uint8_t *)(uintptr_t)0x7000000000ull;
        g_reserve = 0x1160000000ull;
        g_heap = (uint8_t *)(uintptr_t)0x7010000000ull;
        g_heap_cur = 0x1000000ull;
        g_alias = (uint8_t *)(uintptr_t)0x8010000000ull;
        g_alias_cap = orig_acap;
        uint64_t alias_pg_12 = 0x02000000ull >> 12;   // 0x8012000000 (within 256 MB minimum alias cap)
        atomic_store(&g_alias_bits[alias_pg_12 >> 6], UINT64_C(1) << (alias_pg_12 & 63));
        assert(dm_guest_as_resolve_36(0x010000100ull, 0x40, &out) == 1 && out == 0x7010000100ull);   // unique backed heap at h=7
        assert(dm_guest_as_resolve_36(0x012000100ull, 0x40, &out) == 1 && out == 0x8012000100ull);   // unallocated at h=7, unique backed alias at h=8
        assert(dm_guest_as_resolve_36(0x012004100ull, 0x40, &out) == 0 && out == 0x012004100ull);    // unbacked at both h=7 and h=8 -> unchanged
        assert(dm_guest_as_resolve_36(0x0f0000100ull, 0x40, &out) == 0 && out == 0x0f0000100ull);    // outside g_as at every h -> unchanged
        // Exact collision repro: live heap at 0x7010000100 and mapped alias at 0x8010000100 both serialize to 0x10000100.
        atomic_store(&g_alias_bits[0], 1ull);
        assert(dm_guest_as_resolve_36(0x010000100ull, 0x40, &out) == -1 && out == 0);                // ambiguous: heap at h=7 vs alias at h=8
        g_heap_cur = 0;
        assert(dm_guest_as_resolve_36(0x010000100ull, 0x40, &out) == 1 && out == 0x8010000100ull);   // unambiguous once heap is unbacked
        // Stack/shared mapping at h=7 colliding with mapped alias at h=8 is also rejected.
        int orig_nmap = g_nmap;
        g_map[0] = (typeof(g_map[0])){.base = 0x7012000000ull, .size = 0x10000ull, .src = 0x7010000000ull, .state = 0x0B};
        g_nmap = 1;
        assert(dm_guest_as_resolve_36(0x012000100ull, 0x40, &out) == -1 && out == 0);
        g_nmap = orig_nmap;
        atomic_store(&g_alias_bits[0], 0ull);
        atomic_store(&g_alias_bits[alias_pg_12 >> 6], 0ull);
        g_as = orig_as; g_reserve = orig_res; g_heap = orig_heap; g_heap_cur = orig_hcur; g_alias = orig_alias; g_alias_cap = orig_acap;
    }
    snowdrop_pools_gate();
    monolith_region_gate();
    re_engine_region_gate();
    free(g_alias_bits); free(g_alias_exposed); assert(!munmap(g_as, g_reserve));
    ios_va_expansion();
#if !TARGET_OS_IPHONE && !__has_feature(address_sanitizer)
    mem_39bit_reservation();
#endif
    printf("memory SVCs passed (ounce=%d, map limit=%d, host page=%d, guest files %d)\n", dm_sdk_ounce(), mem_map_limit_on(), memory_getpagesize(), g_gf_n);
    return 0;
}
