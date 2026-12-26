// No read of the guest clock comes before one that ended earlier, on any thread, while the clock freezes and runs again (hle_os.c wall_guest_ns). Readers run beside the freezes, some held up
// after each atomic access and time read, as a thread is that loses its CPU there; in the second round so is the thread that freezes the clock. Then threads read the clock in a tight loop beside
// many freezes, where a CPU that loads the freeze's count before it reads the counter shows (without the 2 us of guest_clock_freeze_apply about 1 freeze in 100 has a read that goes back 40 to 125 ns).
#include <mach/mach_time.h>
#include <stdatomic.h>
#include <stdint.h>
#include <time.h>
#include <unistd.h>
static __thread unsigned t_late;   // us
static void late(void) { if (t_late) usleep(t_late); }
static uint64_t test_ticks(void) { uint64_t t = clock_gettime_nsec_np(CLOCK_UPTIME_RAW); late(); return t; }
#define mach_absolute_time() test_ticks()
#define mach_timebase_info(tb) ((tb)->numer = (tb)->denom = 1)
#undef atomic_store
#undef atomic_load
#define atomic_store(p, v) do { atomic_store_explicit(p, v, memory_order_seq_cst); late(); } while (0)
#define atomic_load(p) ({ __auto_type v_ = atomic_load_explicit(p, memory_order_seq_cst); late(); v_; })
#include "../hle_os.c"
#include <assert.h>
#include <stdio.h>

module_t *g_mod; int g_nmod;
int dm_sdk_modules(module_t **out, int max) { (void)out; (void)max; return 0; }
__thread _Atomic int dm_host_work;
void *module_sym(module_t *m, const char *name) { (void)m; (void)name; return NULL; }
void *guest_sym(const char *name) { (void)name; return NULL; }
int dm_sdk_ounce(void) { return 1; }
void crash_watch_frame(void) {}
void dm_thread_native_wait(int entering) { (void)entering; }

static _Atomic int g_stop; static _Atomic uint64_t g_seen, g_back;   // the latest time read; the furthest a read went back
static void *reader(void *p) {
    uint64_t n = 0; t_late = (unsigned)(uintptr_t)p;
    while (!atomic_load_explicit(&g_stop, memory_order_seq_cst)) {
        uint64_t before = atomic_load_explicit(&g_seen, memory_order_seq_cst), t = guest_ns(), back = atomic_load_explicit(&g_back, memory_order_relaxed);
        while (t < before && before - t > back && !atomic_compare_exchange_weak(&g_back, &back, before - t)) {}
        while (before < t && !atomic_compare_exchange_weak(&g_seen, &before, t)) {}
        n++;
    }
    assert(n); return NULL;
}
static void round_of(unsigned freeze_late) {
    enum { N = 6 }; pthread_t th[N];
    atomic_store(&g_stop, 0);
    for (int i = 0; i < N; i++) assert(!pthread_create(&th[i], NULL, reader, (void *)(uintptr_t)(i < 3 ? 0 : 200 * (i - 2))));
    for (int i = 0; i < 40; i++) {
        usleep(3000); t_late = freeze_late; guest_clock_freeze_for(2, 1); t_late = 0;
        uint64_t t = guest_ns(); usleep(3000); assert(guest_clock_frozen() && guest_ns() == t);
        t_late = freeze_late; guest_clock_freeze_for(2, 0); t_late = 0; assert(!guest_clock_frozen());
    }
    atomic_store(&g_stop, 1);
    for (int i = 0; i < N; i++) assert(!pthread_join(th[i], NULL));
}
static void *tight_reader(void *p) {
    uint64_t last = 0, far = 0; (void)p;
    while (!atomic_load_explicit(&g_stop, memory_order_relaxed)) { uint64_t t = guest_ns(); if (t < last && last - t > far) far = last - t; last = t; }
    uint64_t back = atomic_load_explicit(&g_back, memory_order_relaxed);
    while (far > back && !atomic_compare_exchange_weak(&g_back, &back, far)) {}
    return NULL;
}
static void many_freezes(void) {
    enum { N = 4 }; pthread_t th[N];
    atomic_store(&g_stop, 0);
    for (int i = 0; i < N; i++) assert(!pthread_create(&th[i], NULL, tight_reader, NULL));
    for (int i = 0; i < 40000; i++) { guest_clock_freeze_for(2, i & 1); for (volatile int k = 0; k < (i & 1 ? 300 : 3000); k++) {} }
    atomic_store(&g_stop, 1);
    for (int i = 0; i < N; i++) assert(!pthread_join(th[i], NULL));
    guest_clock_freeze_for(2, 0);
}
int main(void) {
    alarm(60);
    round_of(0); round_of(500); many_freezes();
    uint64_t back = atomic_load(&g_back);
    if (back) { printf("FAIL: a read of the guest clock went back %llu ns\n", (unsigned long long)back); return 1; }
    printf("PASS: no read goes back while the clock freezes and runs again\n");
    return 0;
}
