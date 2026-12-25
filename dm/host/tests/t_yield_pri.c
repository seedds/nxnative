// A guest yield keeps the thread's priority (hle_thread.c yield_cpu, DM_YIELD_PRI), through real yield SVCs on one guest thread: which call gives up the core.
// Darwin's sched_yield lowers the caller to the lowest priority for up to a scheduler quantum when its core is wanted; thread_switch without depression does not.
#include "../dm.h"
#include <assert.h>
#include <mach/mach.h>
#include <mach/mach_traps.h>
#include <mach/thread_switch.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static unsigned switches, sched_yields;
static mach_port_name_t last_thread; static int last_option; static mach_msg_timeout_t last_ms;
static kern_return_t test_thread_switch(mach_port_name_t thread, int option, mach_msg_timeout_t ms) { switches++; last_thread = thread; last_option = option; last_ms = ms; return KERN_SUCCESS; }
static int test_sched_yield(void) { sched_yields++; return 0; }
#define thread_switch test_thread_switch
#define sched_yield test_sched_yield
#include "../hle_thread.c"
#undef thread_switch
#undef sched_yield

static void other_svc(void) { thr_t *me = pthread_getspecific(g_keythr); assert(me); uint64_t r[32] = {0, me->handle}; svc_thread(0x0C, r); }   // GetThreadPriority: ends a run of yields
// One SleepThread(ns) of a loop that keeps x19-x28 (no progress), as the first yield of a run: it gives up the core (the back-off starts 2 ms into a run)
static void yield_svc(int64_t ns) {
    other_svc();
    uint64_t r[32] = {(uint64_t)ns}; for (int i = 19; i <= 28; i++) r[i] = 0x1000 + (uint64_t)i;
    svc_thread(0x0B, r);
}
static void expect(int64_t ns, int option, mach_msg_timeout_t ms) {
    unsigned s0 = switches, y0 = sched_yields;
    yield_svc(ns);
    if (switches != s0 + 1 || sched_yields != y0 || last_thread != MACH_PORT_NULL || last_option != option || last_ms != ms) {
        fprintf(stderr, "[RED] SleepThread(%lld): %u thread_switch calls (option %d, %u ms), %u sched_yield calls; expected one thread_switch with option %d and %u ms\n",
                (long long)ns, switches - s0, last_option, (unsigned)last_ms, sched_yields - y0, option, (unsigned)ms);
        abort();
    }
}
static void expect_sched_yield(int64_t ns) {
    unsigned s0 = switches, y0 = sched_yields;
    yield_svc(ns);
    assert(switches == s0 && sched_yields == y0 + 1);
}
int main(void) {
    alarm(20);
    unsetenv("DM_YIELD_PRI");
    svc_thread_main_init();
    // The two yields that pass the core to threads of the caller's priority or higher, and a sleep too short to sleep: no depression
    expect(0, SWITCH_OPTION_NONE, 0);
    expect(-1, SWITCH_OPTION_NONE, 0);
    expect(1000, SWITCH_OPTION_NONE, 0);
    // YieldToAnyThread lets lower priorities run: depressed, for 1 ms at most
    expect(-2, SWITCH_OPTION_DEPRESS, 1);
    // DM_YIELD_PRI=0, and ab with no graphics layer to give the phases (off, as ab without DM_AB): sched_yield, as before
    setenv("DM_YIELD_PRI", "0", 1); yield_spin_init();
    expect_sched_yield(0); expect_sched_yield(-1); expect_sched_yield(-2);
    setenv("DM_YIELD_PRI", "ab", 1); yield_spin_init();
    expect_sched_yield(0);
    setenv("DM_YIELD_PRI", "1", 1); yield_spin_init();
    expect(0, SWITCH_OPTION_NONE, 0);
    unsetenv("DM_YIELD_PRI"); yield_spin_init();
    expect(-2, SWITCH_OPTION_DEPRESS, 1);
    puts("t_yield_pri: ok");
    return 0;
}
