// The scheduler lock G (hle_thread.c g_lock): a thread SVC that finds it taken tries again before it sleeps, and sleeps at once with no tries (DM_SCHED_LOCK_SPIN=0). Either way it
// gets the lock and its answer. The lock is held for 50 ms, so the caller is at g_lock well inside the hold on any machine, and the tries are without a practical end where the
// caller must get it within them; the last case has many threads take the lock at the default count, and every one of their updates under it must be there.
#define DM_TEST_SCHED_LOCK
#include "../hle_thread.c"
#include <assert.h>
#include <unistd.h>

pthread_key_t g_key18, g_keytls, g_keytlr, g_keygate;
_Alignas(4096) uint64_t dm_gate_top[1024];
const uint8_t dm_gate_stubs[16 * 1024];
void dm_thread_enter(uint64_t entry, uint64_t arg, uint64_t sp) { (void)entry; (void)arg; (void)sp; abort(); }

static int g_fails;
#define CHECK(c, ...) do { int ok_ = (c); if (!ok_) g_fails++; printf("%s ", ok_ ? "✓" : "✗"); printf(__VA_ARGS__); printf("\n"); } while (0)
static uint32_t g_handle;
static void *query(void *a) { uint64_t *r = a; r[1] = g_handle; svc_thread(0x0C, r); return NULL; }   // GetThreadPriority takes G
static void held(const char *what, int spin, int want_tried) {
    g_sched_spin = spin;
    uint64_t r[31] = {0}; pthread_t pt;
    g_lock(); uint64_t tried = g_sched_tried, slept = g_sched_slept;
    pthread_create(&pt, NULL, query, r);
    usleep(50000); g_unlock();
    pthread_join(pt, NULL);
    g_lock(); tried = g_sched_tried - tried; slept = g_sched_slept - slept; g_unlock();
    CHECK(r[0] == 0 && r[1] == 44 && tried == (uint64_t)want_tried && slept == (uint64_t)!want_tried, "%s: answer %#llx, priority %llu, got it within the tries %llu, slept %llu", what,
          (unsigned long long)r[0], (unsigned long long)r[1], (unsigned long long)tried, (unsigned long long)slept);
}
enum { THREADS = 8, ROUNDS = 50000 };
static uint64_t g_sum;
static void *adder(void *a) { (void)a; for (int i = 0; i < ROUNDS; i++) { g_lock(); g_sum++; g_unlock(); } return NULL; }
int main(void) {
    alarm(120);
    int dflt = g_sched_spin;
    g_handle = svc_thread_main_init();
    CHECK(dflt == 100 && g_sched_spin == dflt, "the default is %d tries", dflt);
    setenv("DM_SCHED_LOCK_SPIN", "0", 1); sched_spin_init(); CHECK(g_sched_spin == 0, "DM_SCHED_LOCK_SPIN=0: no tries");
    setenv("DM_SCHED_LOCK_SPIN", "250", 1); sched_spin_init(); CHECK(g_sched_spin == 250, "DM_SCHED_LOCK_SPIN=250: 250 tries");
    held("the lock let go within the tries", INT32_MAX, 1);
    held("no tries", 0, 0);
    held("the lock held past the tries", 1, 0);
    g_sched_spin = dflt;
    pthread_t pt[THREADS]; for (int i = 0; i < THREADS; i++) pthread_create(&pt[i], NULL, adder, NULL);
    for (int i = 0; i < THREADS; i++) pthread_join(pt[i], NULL);
    CHECK(g_sum == (uint64_t)THREADS * ROUNDS, "%d threads at the default count: %llu updates under the lock of %d", THREADS, (unsigned long long)g_sum, THREADS * ROUNDS);
    printf(g_fails ? "FAILED: %d\n" : "all passed\n", g_fails);
    return g_fails != 0;
}
