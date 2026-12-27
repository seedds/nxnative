// Lockstep (DM_LOCKSTEP=1) and a 32-bit game's counter read: arm32_entry.S's cntpct trampoline reads the system counter through arm32_read_cntpct (hle_arm32.c). The 64-bit
// gate (hle.c G_CNTPCT) calls guest_clock_read_wait first, which under lockstep reaches dm_thread_clock_read (hle_thread.c): the GPU at rest, the clock's 2 µs move before the
// first present and the busy-wait poll every 64 reads, which hands the turn on. A 32-bit read must take part in the run order the same way, or a 32-bit game that waits on the
// clock in guest code never hands on its turn. With lockstep off, main reads the counter directly (no dm_clock_reads count, no clock-read hook); that is pinned as the neighbour.
// guest_clock_read_wait is the test's stand-in for hle_os.c's (it counts the read and calls the lockstep hook as hle_os.c does; the suspension wait is left out), and
// dm_thread_clock_read only counts. Each mode runs in its own process (dm_lockstep() is read once): lockstep off in a child, on in the parent
#include "../hle_arm32.c"
#include <assert.h>
#include <sys/wait.h>
#include <unistd.h>

// What hle_arm32.c needs of the rest of the host: none of it runs here
void arm32_enter(arm32_ctx_t *ctx, uint32_t entry_pc) { (void)ctx; (void)entry_pc; abort(); }
void arm32_dispatch_indirect(void) { abort(); }
void arm32_svc_trampoline(void) { abort(); }
void arm32_fallback_trampoline(void) { abort(); }
void arm32_cntpct_trampoline(void) { abort(); }
void arm32_hle_trampoline(void) { abort(); }
uint32_t arm32_pop_notification(void) { abort(); }
void dm_thread_native_wait(int on) { (void)on; }
pthread_key_t g_keytlr;
Result sf_send_sync_request(uint32_t h, uint32_t *m, uint64_t size) { (void)h; (void)m; (void)size; abort(); }
uint64_t svc_dispatch(int num, uint64_t *regs) { (void)num; (void)regs; abort(); }
__thread uint64_t dm_clock_reads;
static unsigned n_ticks, n_hook;
uint64_t guest_ticks(void) { n_ticks++; return 0x123456789ull; }
void dm_thread_clock_read(void) { n_hook++; }
void guest_clock_read_wait(void) { dm_clock_reads++; if (dm_lockstep()) dm_thread_clock_read(); }   // hle_os.c's, without the suspension wait

static int checks, fails, ls;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s%s (line %d)\n", ls ? "" : "lockstep off: ", msg, __LINE__); } \
                           else fprintf(stderr, "ok: %s%s\n", ls ? "" : "lockstep off: ", msg); } while (0)

static void run_case(void) {
    uint64_t r0 = dm_clock_reads; unsigned h0 = n_hook, t0 = n_ticks;
    uint64_t v = arm32_read_cntpct();
    uint64_t dr = dm_clock_reads - r0; unsigned dh = n_hook - h0, dt = n_ticks - t0;
    if (ls) CHECK(v == 0x123456789ull && dt == 1 && dr == 1 && dh == 1, "a 32-bit counter read under lockstep goes through the run order");
    else CHECK(v == 0x123456789ull && dt == 1 && dr == 0 && dh == 0, "a 32-bit counter read is main's direct read of the counter");
    fprintf(stderr, "  (value %#llx, counter reads %u, dm_clock_reads +%llu, clock-read hook %u)\n", (unsigned long long)v, dt, (unsigned long long)dr, dh);
}

int main(void) {
    alarm(10);
    int pfd[2]; assert(!pipe(pfd));
    fflush(stdout); fflush(stderr);
    pid_t pid = fork(); assert(pid >= 0);
    if (!pid) {
        alarm(10); close(pfd[0]); unsetenv("DM_LOCKSTEP"); ls = 0;
        run_case();
        int v[2] = {checks, fails}; ssize_t w = write(pfd[1], v, sizeof v); (void)w;
        fflush(stderr); _exit(0);
    }
    close(pfd[1]);
    int v[2] = {0, 0}, st = 0; ssize_t rd = read(pfd[0], v, sizeof v); waitpid(pid, &st, 0);
    if (rd != (ssize_t)sizeof v || !WIFEXITED(st)) { checks++; fails++; fprintf(stderr, "FAIL: the lockstep-off run did not finish (status %#x)\n", st); }
    else { checks += v[0]; fails += v[1]; }
    setenv("DM_LOCKSTEP", "1", 1); ls = 1;
    run_case();
    printf("lockstep 32-bit counter read: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
