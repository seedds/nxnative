// Exercise the production SVC dispatcher, including its fatal path, without game files.
#include "../dm.h"
#include <assert.h>
#include <errno.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

static int heap_mprotect(void *addr, size_t size, int prot);
static void *heap_mmap(void *addr, size_t size, int prot, int flags, int fd, off_t offset);
static _Noreturn void heap_abort(void);
// Substitution is confined to this translation unit; production needs no test API.
#define mprotect heap_mprotect
#define mmap heap_mmap
#define abort heap_abort
#ifndef HLE_SVC_SOURCE
#define HLE_SVC_SOURCE "../hle_svc.c"
#endif
#include HLE_SVC_SOURCE
#undef abort
#undef mprotect
#undef mmap

module_t *g_mod;
int g_nmod;
struct dm_flags g_flag;
int dm_sdk_ounce(void) { return 0; }   // No SDK module is loaded in this fixture.
void hlecount_svc(int num) { (void)num; }
int svc_thread(int num, uint64_t *regs) { (void)num; (void)regs; return 0; }
const hle_readonly_shmem *hle_get_readonly_shmem(uint32_t handle) { (void)handle; return NULL; }
uint32_t hle_new_transfer_memory(hle_transfer_memory memory) { (void)memory; return 0; }
int hle_get_transfer_memory(uint32_t handle, hle_transfer_memory *memory) { (void)handle; (void)memory; return 0; }
module_t *module_of(const void *p) { (void)p; return NULL; }
void dm_backtrace(uint64_t fp) { (void)fp; }
const uint32_t dm_exl_process_handle = 0xFFFF8001u;
int dm_exl_rtld_query(uint64_t addr, uint64_t *base, uint64_t *size, uint64_t *state, uint64_t *perm) { (void)addr; (void)base; (void)size; (void)state; (void)perm; return 0; }
uint64_t dm_exl_rtld_base(void) { return 0; }
uint64_t dm_exl_rtld_size(void) { return 0; }
int dm_exl_view_source_ok(uint64_t src, uint64_t size) { (void)src; (void)size; return 0; }
void dm_exl_code_prepare(uint64_t src) { (void)src; }
int dm_exl_view_add(uint64_t dst, uint64_t src, uint64_t size) { (void)dst; (void)src; (void)size; return 0; }
int dm_exl_view_remove(uint64_t dst, uint64_t src, uint64_t size) { (void)dst; (void)src; (void)size; return 0; }
void guest_clock_read_wait(void) {}
uint64_t guest_ns(void) { return 0; }
uint64_t guest_ticks(void) { return 0; }
uint64_t dm_entropy64(void) { return 0; }
int thr_limit_used(void) { return 0; }
int dm_ue_heap_owns(uint64_t a, uint64_t n) { (void)a; (void)n; return 0; } // No Unreal allocator is installed in this fixture.
void dm_guest_write_prepare(void *addr, size_t size) { (void)addr; (void)size; }
// This fixture calls the SVC dispatcher directly, without rewritten guest gates.
void gate_obs_set(int id, void (*fn)(uint64_t *, int)) { (void)id; (void)fn; }

static size_t page, old_size, requested;
static int calls, map_calls, injected_error, injected_map_error, last_prot;
static volatile sig_atomic_t abort_validated;
static void *last_addr;
static size_t last_size;
static uint64_t regs[31];
static const uint64_t sentinel = 0xabcdef1234567890ull;

static int heap_mprotect(void *addr, size_t size, int prot) {
    calls++; last_addr = addr; last_size = size; last_prot = prot;
    // The production state must not be published before the host operation.
    assert(g_heap_cur == old_size && regs[0] == sentinel && regs[1] == requested);
    if (injected_error) { errno = injected_error; return -1; }
    return mprotect(addr, size, prot);
}
static void *heap_mmap(void *addr, size_t size, int prot, int flags, int fd, off_t offset) {
    if (flags & MAP_FIXED) {
        map_calls++; last_addr = addr; last_size = size; last_prot = prot;
        assert(flags == (MAP_PRIVATE | MAP_ANON | MAP_FIXED) && fd == -1 && offset == 0);
        assert(g_heap_cur == old_size && regs[0] == sentinel && regs[1] == requested);
        if (injected_map_error) { errno = injected_map_error; return MAP_FAILED; }
    }
    return mmap(addr, size, prot, flags, fd, offset);
}
static int correct_call(void) {
    int grow = requested > old_size;
    return calls == (grow || injected_map_error ? 1 : 0) && map_calls == (grow ? 0 : 1) &&
        last_addr == g_heap + (grow ? old_size : requested) &&
        last_size == (grow ? requested - old_size : old_size - requested) &&
        last_prot == (grow ? PROT_READ | PROT_WRITE : PROT_NONE);
}
static void aborted(int sig) { _exit(sig == SIGABRT && abort_validated ? 77 : 78); }
static _Noreturn void heap_abort(void) {
    // Observe the exact state at die(), before letting the real abort run.
    if (!injected_error || errno != injected_error || !correct_call() ||
        g_heap_cur != old_size || regs[0] != sentinel || regs[1] != requested ||
        !dm_guest_heap_readable((uint64_t)g_heap, old_size) ||
        dm_guest_heap_readable((uint64_t)g_heap, old_size + 1)) _exit(78);
    abort_validated = 1;   // An unrelated assertion abort must not pass the failure test.
    abort();
}
static void request(size_t size) {
    old_size = g_heap_cur; requested = size; calls = map_calls = 0;
    memset(regs, 0, sizeof regs); regs[0] = sentinel; regs[1] = size;
    assert(svc_dispatch(0x01, regs, 0) == 0);
}
static void success(size_t size) {
    injected_error = 0;
    request(size);
    assert(g_heap_cur == size && regs[0] == 0 && regs[1] == (uint64_t)g_heap);
    assert(size == old_size ? calls == 0 && map_calls == 0 : correct_call());
    assert(dm_guest_heap_readable((uint64_t)g_heap, size));
    assert(!dm_guest_heap_readable((uint64_t)g_heap, size + 1));
    if (size) { g_heap[0] = 0x5a; g_heap[size - 1] = 0xa5; }
}
static void failure(size_t size, int error) {
    fflush(NULL);
    pid_t p = fork(); assert(p >= 0);
    if (!p) {
        signal(SIGABRT, aborted); alarm(5);
        injected_error = injected_map_error = error;
        request(size);
        _exit(79);   // Any return to the guest, even with untouched registers, is wrong.
    }
    int status; assert(waitpid(p, &status, 0) == p);
    if (!WIFEXITED(status) || WEXITSTATUS(status) != 77) {
        fprintf(stderr, "SetHeapSize failure did not preserve state and abort (status=%d)\n", status);
        exit(1);
    }
}
static void used_memory(size_t heap_size) {
    uint64_t r[31] = {0, I_UsedMem};
    assert(svc_dispatch(0x29, r, 0) == 0);
    assert(r[0] == 0 && r[1] == heap_size + DM_GAME_MEM_USED);
}
int main(void) {
    // A graphics mod grows the heap reservation and the pool by the same
    // amount. Test in a child so the original limits are still exercised.
    pid_t child = fork();
    assert(child >= 0);
    if (!child) {
        setenv("DM_HEAP_EXTRA", "1600", 1);
        mem_init();
        const uint64_t extra = 1600ull << 20;
        assert(g_heap_cap == RESERVE - DM_GAME_MEM_ALIAS - DM_GAME_MEM_STACK - 0x10000000 + extra);
        uint64_t r[31] = {0, I_TotalMem};
        assert(svc_dispatch(0x29, r, 0) == 0 && r[0] == 0 && r[1] == DM_GAME_APP_POOL + extra);
        _exit(0);
    }
    int status;
    assert(waitpid(child, &status, 0) == child && WIFEXITED(status) && WEXITSTATUS(status) == 0);
    unsetenv("DM_HEAP_EXTRA");
    mem_init();
    assert(APP_POOL == DM_GAME_APP_POOL);
    page = (size_t)getpagesize(); g_heap_cap = 4 * page;
    assert(g_heap_cap < APP_POOL);
    // The reservation stays lazy; only four host pages of its heap are used.
    success(2 * page); used_memory(2 * page);   // initial growth
    success(3 * page); used_memory(3 * page);   // further growth
    success(page); used_memory(page);         // shrink
    injected_error = EACCES; errno = EACCES; request(page);   // unchanged: no host operation despite stale errno
    assert(calls == 0 && map_calls == 0 && g_heap_cur == page && regs[0] == 0 && regs[1] == (uint64_t)g_heap);
    failure(3 * page, ENOMEM); failure(3 * page, EACCES);   // failed growth
    success(3 * page);                        // successful retry from the unchanged parent state
    failure(page, ENOMEM); failure(page, EACCES);         // failed shrink
    failure(0, EACCES);                       // failed release of the whole heap
    success(0); used_memory(0);
    success(0);                              // unchanged empty heap
    success(page); success(0);               // regrowth after release
    success(3 * page);
    injected_map_error = ENOMEM;             // failed replacement, successful protection fallback
    success(page); used_memory(page);
    success(0); used_memory(0);
    injected_map_error = 0;
    success(page); success(0);               // regrowth after the fallback release
    free(g_alias_bits); free(g_alias_exposed);
    assert(munmap(g_as, RESERVE) == 0);
    puts("SetHeapSize production dispatcher: growth, shrink, unchanged, zero, failure state and fail-fast passed");
    return 0;
}
