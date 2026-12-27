// Stubs for t_condvar: host facilities of hle_thread.c that the unit test does not use
#include "../dm.h"
struct dm_flags g_flag;
uint64_t g_t0_ns;
void crash_thread_init(void) {}
#ifndef DM_TEST_REAL_THREAD
void guest_thread_init(void) {}
void guest_thread_set_handle(uint32_t handle) { (void)handle; }
void guest_gate_stack(int own_stack) { (void)own_stack; }
#endif
// The notification scheduler test supplies a C entry for real thread SVCs.
#ifndef DM_TEST_THREAD_ENTER
void dm_thread_enter(uint64_t entry, uint64_t arg, uint64_t sp) { (void)entry; (void)arg; (void)sp; abort(); }
#endif
void *guest_sym(const char *name) { (void)name; return NULL; }
// The pause tests supply a module_of that reports guest code per thread (the SIGUSR2 handler declines to stop host code).
#ifndef DM_TEST_MODULE_OF
module_t *module_of(const void *p) { (void)p; return NULL; }
#endif
#include <mach/mach_time.h>
#ifdef DM_TEST_LOCKSTEP_CLOCK   // t_lockstep: the guest clock moves only when the run order moves it (hle_os.c dm_det_advance_to in the host)
#include <stdatomic.h>
_Atomic uint64_t t_guest_clock = 11000000000ull;
void dm_det_advance_to(uint64_t g) { uint64_t c = atomic_load(&t_guest_clock); while (c < g && !atomic_compare_exchange_weak(&t_guest_clock, &c, g)) {} }
#endif
#ifndef DM_TEST_GUEST_CLOCK
uint64_t now_ns(void) { static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb); return mach_absolute_time() * tb.numer / tb.denom; }
#ifdef DM_TEST_LOCKSTEP_CLOCK
uint64_t guest_ns(void) { return atomic_load(&t_guest_clock); }
#else
uint64_t guest_ns(void) { return now_ns(); }
#endif
int dm_detclock_enabled(void) { return 0; }
__thread uint64_t dm_clock_reads;   // guest clock reads per thread (hle_os.c in the host; thr_yield reads it)
__thread uint64_t dm_clock_ticks[4];
#endif
__thread _Atomic int dm_host_work;   // referenced by hle_thread.c; in the host it is defined in hle_nvn.c
#ifndef DM_TEST_REAL_THREAD
pthread_key_t g_key18;   // read by hle_thread.c's SVC entry and pause signal; in the host it is defined in loader.c (never created here: those paths do not run)
#endif
