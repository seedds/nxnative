// Unit tests for crash.c's focus-aware non-killing freeze observer (DM_STALL_LOG, issue #2886).
#include <errno.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static _Atomic int g_test_focus = 1;
static _Atomic int g_test_frozen = 0;
static int test_focus_seen(void) { return atomic_load(&g_test_focus); }
static int test_clock_frozen(void) { return atomic_load(&g_test_frozen); }
#define dm_focus_seen test_focus_seen
#define guest_clock_frozen test_clock_frozen

#include "../crash.c"
#undef dm_focus_seen
#undef guest_clock_frozen

module_t *g_mod;
int g_nmod;
module_t *module_of(const void *p) { (void)p; return NULL; }

static int checks, failed;
#define CHECK(c, ...) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

static _Atomic int g_dump_calls, g_wait_calls;
static void on_dump(void) { fprintf(stderr, "[dm] test-thread-dump\n"); atomic_fetch_add(&g_dump_calls, 1); }
static void on_wait(void) { fprintf(stderr, "[dm] test-wait-dump\n"); atomic_fetch_add(&g_wait_calls, 1); }

static int count_substr(const char *hay, const char *needle) {
    int n = 0;
    for (const char *p = strstr(hay, needle); p; p = strstr(p + 1, needle)) n++;
    return n;
}

static void test_parse(void) {
    CHECK(stall_log_parse(NULL) == 10000000000ull, "default DM_STALL_LOG is 10 s");
    CHECK(stall_log_parse("0") == 0, "DM_STALL_LOG=0 disables freeze observer");
    CHECK(stall_log_parse("-3") == 0, "negative DM_STALL_LOG disables freeze observer");
    CHECK(stall_log_parse("abc") == 0, "non-numeric DM_STALL_LOG disables freeze observer");
    CHECK(stall_log_parse("15") == 15000000000ull, "DM_STALL_LOG=15 sets 15 s");
    CHECK(stall_log_parse("99999") == 3600000000000ull, "DM_STALL_LOG caps at 3600 s");
}

static void test_state_machine(void) {
    const uint64_t T = 10000000000ull;   // 10 s
    stall_log_state st = {0};
    uint64_t el = 0;

    // 1. Never fires before the first frame, or when disabled, or if last_ns > now.
    CHECK(!stall_log_check(&st, 0, 0, 50 * T, T, 1, &el), "no frame presented yet");
    CHECK(!stall_log_check(&st, 1, 1000, 50 * T, 0, 1, &el), "disabled threshold");
    CHECK(!stall_log_check(&st, 1, 2000, 1000, T, 1, &el), "last_ns newer than now does not underflow");

    // 2. Normal active playback: frames keep arriving, never fires.
    st = (stall_log_state){0};
    for (uint64_t f = 1; f <= 5; f++)
        CHECK(!stall_log_check(&st, f, f * 1000000000ull, f * 1000000000ull + 500000000ull, T, 1, &el), "advancing frames do not fire");

    // 3. Freeze on frame 5 while focused: fires once at +10 s, then stays quiet for the same frame.
    CHECK(!stall_log_check(&st, 5, 5000000000ull, 14999999999ull, T, 1, &el), "just before threshold");
    CHECK(stall_log_check(&st, 5, 5000000000ull, 15000000000ull, T, 1, &el), "fires at threshold");
    CHECK(el == T, "elapsed equals silence duration (%llu)", (unsigned long long)el);
    CHECK(!stall_log_check(&st, 5, 5000000000ull, 30000000000ull, T, 1, &el), "does not repeat for same frozen frame");

    // 4. Unfocused / keyboard / host-paused holds off and resets the silence window on resume.
    CHECK(!stall_log_check(&st, 6, 31000000000ull, 32000000000ull, T, 0, &el), "held off while inactive");
    CHECK(!stall_log_check(&st, 6, 31000000000ull, 200000000000ull, T, 0, &el), "held off across long pause");
    CHECK(!stall_log_check(&st, 6, 31000000000ull, 201000000000ull, T, 1, &el), "resume does not immediately fire on stale last frame");
    CHECK(!stall_log_check(&st, 6, 31000000000ull, 210999999999ull, T, 1, &el), "waits full threshold after resume");
    CHECK(stall_log_check(&st, 6, 31000000000ull, 211000000000ull, T, 1, &el), "fires after full focused silence post-resume");
    CHECK(el == T, "post-resume elapsed counts only focused time (%llu)", (unsigned long long)el);

    // 5. Caps at 4 dumps per run even if distinct freezes keep happening.
    CHECK(stall_log_check(&st, 7, 220000000000ull, 230000000000ull, T, 1, &el), "dump 3");
    CHECK(stall_log_check(&st, 8, 240000000000ull, 250000000000ull, T, 1, &el), "dump 4");
    CHECK(!stall_log_check(&st, 9, 260000000000ull, 270000000000ull, T, 1, &el), "capped at 4 dumps per run");
}

static void test_live_thread(void) {
    int logs[2];
    CHECK(!pipe(logs), "pipe");
    pid_t child = fork();
    CHECK(child >= 0, "fork");
    if (!child) {
        close(logs[0]);
        dup2(logs[1], STDERR_FILENO);
        close(logs[1]);
        unsetenv("DM_WATCH");
        unsetenv("DM_WATCH_STALL");
        setenv("DM_STALL_LOG", "10", 1);
        crash_set_dump_hook(on_dump);
        crash_set_wait_dump(on_wait);
        crash_install();
        // No frames presented yet: watchdog thread must stay unstarted.
        if (atomic_load(&g_watch_started)) _exit(10);
        // Shorten threshold for fast test execution.
        atomic_store(&g_stall_log_ns, 80000000ull);   // 80 ms
        // Hold off while unfocused (e.g. background or library applet) and while host-paused (e.g. keyboard/prepare).
        atomic_store(&g_test_focus, 2);
        crash_watch_frame();
        usleep(200000);
        if (atomic_load(&g_dump_calls) != 0) _exit(11);
        atomic_store(&g_test_focus, 1);
        atomic_store(&g_test_frozen, 1);
        usleep(200000);
        if (atomic_load(&g_dump_calls) != 0) _exit(12);
        // Return to active focused state with no new frames: must dump once and stay alive.
        atomic_store(&g_test_frozen, 0);
        for (int i = 0; i < 300 && atomic_load(&g_wait_calls) == 0; i++) usleep(10000);
        // Stay alive past another full threshold to verify the observer does not repeat-fire.
        usleep(160000);
        int dc = atomic_load(&g_dump_calls), wc = atomic_load(&g_wait_calls);
        fflush(stderr);
        _exit(dc == 1 && wc == 1 ? 0 : 20 + dc);
    }
    close(logs[1]);
    char buf[8192]; size_t used = 0; ssize_t n;
    while ((n = read(logs[0], buf + used, sizeof buf - 1 - used)) > 0) used += (size_t)n;
    buf[used] = 0; close(logs[0]);
    int status = 0;
    CHECK(waitpid(child, &status, 0) == child, "waitpid");
    CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0, "live freeze observer child exited cleanly (status %d, exit %d): %s",
          status, WIFEXITED(status) ? WEXITSTATUS(status) : -1, buf);
    CHECK(count_substr(buf, "[RED] freeze: no frame presented") == 1, "expected exactly 1 red freeze line, got %d",
          count_substr(buf, "[RED] freeze: no frame presented"));
    CHECK(strstr(buf, "test-thread-dump") != NULL, "dump hook ran");
    CHECK(strstr(buf, "test-wait-dump") != NULL, "wait dump hook ran");
}

int main(void) {
    alarm(30);
    test_parse();
    test_state_machine();
    test_live_thread();
    printf("t_stall_log: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}
