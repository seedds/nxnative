// Symbols the offline net tests need from the host once the production transport is linked.
// guest_sym is loader.c and dm_thread_native_wait is hle_thread.c. Those files also define
// the guest clock and the sleeps t_net_eventfd.c and t_net_loopback.c supply, and these
// tests load no module and run no guest thread: both functions then do nothing.
// dm_guest_write_prepare is crash.c, linked beside this file. DM_NET_LINK_CLOCK is only
// for t_server_environment, which does not include hle_net.c: the production hle_net.c
// object linked beside it still times its waits with the guest clock.
#include "../dm.h"
#include <time.h>

void *guest_sym(const char *name) { (void)name; return NULL; }
void dm_thread_native_wait(int entering) { (void)entering; }

#ifdef DM_NET_LINK_CLOCK
__thread _Atomic int dm_host_work;
uint64_t guest_ns(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec; }
int dm_detclock_enabled(void) { return 0; }
void dm_guest_sleep_ns(int64_t ns) { struct timespec ts = {ns / 1000000000, ns % 1000000000}; nanosleep(&ts, NULL); }
void dm_guest_cond_wait_ns(pthread_cond_t *c, pthread_mutex_t *m, int64_t ns) { struct timespec ts = {ns / 1000000000, ns % 1000000000}; pthread_cond_timedwait_relative_np(c, m, &ts); }
#endif
