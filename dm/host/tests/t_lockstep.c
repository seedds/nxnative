// Lockstep's lone wait (hle_thread.c ls_yield, ls_lone_time): a game thread that yields alone while a host entry sleeps on a guest-clock deadline moves the clock towards
// it, 100 µs per 64 yields, until the deadline expires and the entry gets its turn; nothing else moves the clock here (t_condvar_stub.c DM_TEST_LOCKSTEP_CLOCK), so without
// the move the entry would never run. Controls: fewer than 64 yields, a game thread in a host wait, or no deadline leave the clock where it is
#include "../hle_thread.c"
#include <assert.h>
#include <unistd.h>

extern _Atomic uint64_t t_guest_clock;
static int slot; static _Atomic int ran;
static void *sleeper(void *a) { (void)a; dm_lockstep_host_begin(slot, 11000000000ull + 1000000); atomic_store(&ran, 1); dm_lockstep_host_end(slot); return NULL; }
static void yields(int n) { for (int i = 0; i < n; i++) ls_yield_here(); }
static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)
int main(void) {
    alarm(20);
    setenv("DM_LOCKSTEP", "1", 1);
    svc_thread_main_init();
    thr_t *me = pthread_getspecific(g_keythr); assert(me && g_ls_on && g_ls_holder == &me->turn);
    uint64_t base = 0; slot = dm_lockstep_host_slot(&base);
    CHECK(slot >= 0 && base == 11000000000ull, "a host entry gets a slot and the guest clock as its base");
    if (slot < 0) { printf("lockstep lone wait: %d checks, %d failed\n", checks, fails); return 1; }
    pthread_t th; pthread_create(&th, NULL, sleeper, NULL);
    for (int armed = 0; !armed; ) { g_lock(); armed = g_ls_host[slot].gtimer; g_unlock(); if (!armed) usleep(1000); }
    yields(63);
    CHECK(atomic_load(&t_guest_clock) == 11000000000ull && !atomic_load(&ran), "63 yields alone leave the clock");
    me->native_wait = 1; yields(64 * 20); me->native_wait = 0;
    CHECK(atomic_load(&t_guest_clock) == 11000000000ull && !atomic_load(&ran), "a game thread in a host wait: yields alone leave the clock (its return is host timing)");
    yields(64 * 9);
    CHECK(atomic_load(&t_guest_clock) == 11000000000ull + 900000 && !atomic_load(&ran), "64 yields alone move the clock 100 µs, nine times");
    yields(64);
    CHECK(atomic_load(&t_guest_clock) == 11000000000ull + 1000000, "the tenth move lands on the deadline, not past it");
    CHECK(atomic_load(&ran), "the sleeper's deadline expired and it ran on its turn");
    CHECK(g_ls_holder == &me->turn, "the turn came back to the yielding thread");
    pthread_join(th, NULL);
    yields(64 * 4);
    CHECK(atomic_load(&t_guest_clock) == 11000000000ull + 1000000, "no deadline pending: yields alone leave the clock");
    printf("lockstep lone wait: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
