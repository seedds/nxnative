// Unit tests for DM_EVENTS session lifecycle events (session_events.c + crash.c).
// Each scenario runs in a forked child so atexit, signal handlers, O_APPEND, and write-once gates
// exercise real process boundaries without cross-test state.
#include "../session_events.h"
#include <assert.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

void crash_install(void);

static int g_fails;
#define CHECK(cond, fmt, ...) do { if (!(cond)) { fprintf(stderr, "FAIL %s:%d: " fmt "\n", __FILE__, __LINE__, ##__VA_ARGS__); g_fails++; } } while (0)

static pid_t run_child(void (*fn)(const char *path, const char *dir), const char *path, const char *dir, int *exit_code, int *term_sig) {
    fflush(stdout); fflush(stderr);
    pid_t pid = fork();
    assert(pid >= 0);
    if (pid == 0) {
        int devnull = open("/dev/null", O_WRONLY);
        if (devnull >= 0) { dup2(devnull, 2); close(devnull); }
        fn(path, dir);
        _exit(0);
    }
    int st = 0;
    while (waitpid(pid, &st, 0) < 0) {}
    if (exit_code) *exit_code = WIFEXITED(st) ? WEXITSTATUS(st) : -1;
    if (term_sig) *term_sig = WIFSIGNALED(st) ? WTERMSIG(st) : 0;
    return pid;
}

static size_t read_file_all(const char *path, char *buf, size_t cap) {
    FILE *f = fopen(path, "r");
    if (!f) { buf[0] = 0; return 0; }
    size_t n = fread(buf, 1, cap - 1, f);
    buf[n] = 0;
    fclose(f);
    return n;
}

static int count_lines(const char *s) {
    int n = 0;
    for (; *s; s++) if (*s == '\n') n++;
    return n;
}

// 1. Unset or empty DM_EVENTS writes nothing.
static void child_unset(const char *path, const char *dir) {
    (void)path; (void)dir;
    unsetenv("DM_EVENTS");
    dm_session_events_init(NULL, "010015100B514000", 1);
    dm_session_events_start();
    exit(0);
}
static void child_empty(const char *path, const char *dir) {
    (void)path; (void)dir;
    setenv("DM_EVENTS", "", 1);
    dm_session_events_init(NULL, "010015100B514000", 1);
    dm_session_events_start();
    exit(0);
}

// 2. Normal start + exit(0) emits start then quit via atexit.
static void child_normal_quit(const char *path, const char *dir) {
    (void)dir;
    setenv("DM_EVENTS", path, 1);
    dm_session_events_init(NULL, "010015100B514000", 1);
    dm_session_events_start();
    dm_session_events_start();   // second start must be ignored
    exit(0);
}

// The lines a session writes between start and end: the first frame once, each commit, each commit's copy (DM_SAVE_SNAPSHOTS)
static void child_frame_commit_snapshot(const char *path, const char *dir) {
    (void)dir;
    setenv("DM_EVENTS", path, 1);
    dm_session_events_init(NULL, "010015100B514000", 1);
    dm_session_events_start();
    dm_session_events_frame();
    dm_session_events_frame();   // a second frame must be ignored
    dm_session_events_commit(0, 1);
    dm_session_events_snapshot(0, 1, "0123456789abcdef0123456789abcdef", "1-1");
    dm_session_events_commit(1, 2);
    exit(0);
}

// 3. Exit before start (e.g., cancelled settings window) writes nothing.
static void child_cancel_before_start(const char *path, const char *dir) {
    (void)dir;
    setenv("DM_EVENTS", path, 1);
    dm_session_events_init(NULL, "010015100B514000", 1);
    exit(0);
}

// 4. Signal crash (SIGSEGV) writes crash with sig=11 inside on_crash, even with stderr locked.
static void *hold_stderr(void *arg) {
    (void)arg;
    flockfile(stderr);
    for (;;) pause();
    return NULL;
}
static void child_sigsegv_locked_stderr(const char *path, const char *dir) {
    (void)dir;
    setenv("DM_EVENTS", path, 1);
    dm_session_events_init(NULL, "010015100B514000", 1);
    crash_install();
    dm_session_events_start();
    pthread_t th;
    pthread_create(&th, NULL, hold_stderr, NULL);
    usleep(20000);
    raise(SIGSEGV);
}

// 5. Pre-start SIGABRT emits standalone crash with metadata (no start line).
static void child_prestart_abort(const char *path, const char *dir) {
    (void)dir;
    setenv("DM_EVENTS", path, 1);
    dm_session_events_init(NULL, "01007EF00011E000", 1);
    crash_install();
    abort();
}

// 6. Mac gpu_lost -> exit(70): emits gpu_lost once, atexit must not append quit.
static void child_gpu_lost_exit70(const char *path, const char *dir) {
    (void)dir;
    setenv("DM_EVENTS", path, 1);
    dm_session_events_init(NULL, "010015100B514000", 1);
    crash_install();
    dm_session_events_start();
    dm_session_events_end_gpu_lost();
    exit(70);
}

// 7. iOS gpu_lost -> abort(): emits gpu_lost once, on_crash(SIGABRT) must not append crash.
static void child_gpu_lost_abort(const char *path, const char *dir) {
    (void)dir;
    setenv("DM_EVENTS", path, 1);
    dm_session_events_init(NULL, "010015100B514000", 1);
    crash_install();
    dm_session_events_start();
    dm_session_events_end_gpu_lost();
    abort();
}

// 8. boot_failed: emits standalone boot_failed with metadata; later start/atexit are ignored.
static void child_boot_failed(const char *path, const char *dir) {
    setenv("DM_EVENTS", "rel_events.jsonl", 1);
    dm_session_events_init(dir, "0100ABCD00000000", 1);
    dm_session_events_end_boot_failed();
    dm_session_events_start();
    exit(0);
}

// 9. Non-signal fatal host exit (svcBreak 42).
static void child_crash_exit42(const char *path, const char *dir) {
    (void)dir;
    setenv("DM_EVENTS", path, 1);
    dm_session_events_init(NULL, "010015100B514000", 1);
    dm_session_events_start();
    dm_session_events_end_crash_exit(42);
    _exit(42);
}

// 10. JSON escaping + concurrent end race across 8 threads -> exactly 1 end line.
static void *race_end(void *arg) {
    int id = (int)(intptr_t)arg;
    if (id % 3 == 0) dm_session_events_end_quit();
    else if (id % 3 == 1) dm_session_events_end_gpu_lost();
    else dm_session_events_end_crash_exit(86);
    return NULL;
}
static void child_escape_and_race(const char *path, const char *dir) {
    (void)dir;
    setenv("DM_EVENTS", path, 1);
    dm_session_events_init(NULL, "ID\"\\\n\t\x01", 1);
    dm_session_events_start();
    pthread_t th[8];
    for (int i = 0; i < 8; i++) pthread_create(&th[i], NULL, race_end, (void *)(intptr_t)i);
    for (int i = 0; i < 8; i++) pthread_join(th[i], NULL);
    exit(0);
}

int main(void) {
    const char *tmp = getenv("TMPDIR");
    if (!tmp || !*tmp) tmp = "/tmp";
    char dir[512];
    snprintf(dir, sizeof dir, "%s/t_session_events.XXXXXX", tmp);
    assert(mkdtemp(dir) != NULL);

    char path[640], buf[8192], expect_pid[64];
    int ec = 0, sig = 0;
    struct stat st;

    // 1. Unset / empty
    snprintf(path, sizeof path, "%s/unset.jsonl", dir);
    run_child(child_unset, path, dir, &ec, &sig);
    CHECK(ec == 0 && stat(path, &st) != 0, "unset DM_EVENTS creates no file");
    run_child(child_empty, path, dir, &ec, &sig);
    CHECK(ec == 0 && stat(path, &st) != 0, "empty DM_EVENTS creates no file");

    // 2. Normal quit + sequential append
    snprintf(path, sizeof path, "%s/normal.jsonl", dir);
    pid_t p1 = run_child(child_normal_quit, path, dir, &ec, &sig);
    CHECK(ec == 0, "normal quit exits 0");
    pid_t p2 = run_child(child_normal_quit, path, dir, &ec, &sig);
    CHECK(ec == 0, "second normal quit exits 0");
    read_file_all(path, buf, sizeof buf);
    CHECK(count_lines(buf) == 4, "two sequential runs append 4 lines, got %d:\n%s", count_lines(buf), buf);
    snprintf(expect_pid, sizeof expect_pid, "\"pid\":%d", (int)p1);
    CHECK(strstr(buf, expect_pid) != NULL, "first run pid present");
    snprintf(expect_pid, sizeof expect_pid, "\"pid\":%d", (int)p2);
    CHECK(strstr(buf, expect_pid) != NULL, "second run pid present");
    CHECK(strstr(buf, "\"schema\":1,\"ev\":\"start\"") != NULL, "start schema/ev present");
    CHECK(strstr(buf, "\"title_id\":\"010015100B514000\",\"version\":null,\"commit\":null,\"chain\":null}") != NULL, "start metadata fields exact: %s", buf);
    CHECK(strstr(buf, "\"ev\":\"end\"") != NULL && strstr(buf, "\"outcome\":\"quit\"}") != NULL, "quit end present");

    // 2b. frame, commit and snapshot lines
    snprintf(path, sizeof path, "%s/lines.jsonl", dir);
    run_child(child_frame_commit_snapshot, path, dir, &ec, &sig);
    read_file_all(path, buf, sizeof buf);
    CHECK(ec == 0 && count_lines(buf) == 6, "start, one frame, two commits, a snapshot and the quit end: 6 lines, got %d:\n%s", count_lines(buf), buf);
    CHECK(strstr(buf, "\"ev\":\"frame\",\"t\":") != NULL, "frame line present: %s", buf);
    CHECK(strstr(buf, "\"ev\":\"commit\"") && strstr(buf, ",\"user\":1,\"n\":1}") && strstr(buf, ",\"user\":2,\"n\":2}"), "commit lines carry user (1-based) and n: %s", buf);
    CHECK(strstr(buf, ",\"user\":1,\"n\":1,\"hash\":\"0123456789abcdef0123456789abcdef\",\"dir\":\"1-1\"}") != NULL, "snapshot line carries user, n, hash and dir: %s", buf);

    // 3. Cancel before start
    snprintf(path, sizeof path, "%s/cancel.jsonl", dir);
    run_child(child_cancel_before_start, path, dir, &ec, &sig);
    CHECK(ec == 0, "cancel exits 0");
    size_t n = read_file_all(path, buf, sizeof buf);
    CHECK(n == 0, "cancel before start writes 0 bytes, got %zu: %s", n, buf);

    // 4. SIGSEGV with stderr locked
    snprintf(path, sizeof path, "%s/sigsegv.jsonl", dir);
    run_child(child_sigsegv_locked_stderr, path, dir, &ec, &sig);
    CHECK(ec == 128 + SIGSEGV, "SIGSEGV exited %d (expected %d)", ec, 128 + SIGSEGV);
    read_file_all(path, buf, sizeof buf);
    CHECK(count_lines(buf) == 2, "SIGSEGV wrote 2 lines, got %d:\n%s", count_lines(buf), buf);
    CHECK(strstr(buf, "\"outcome\":\"crash\",\"sig\":11}") != NULL, "SIGSEGV wrote sig 11: %s", buf);

    // 5. Pre-start SIGABRT
    snprintf(path, sizeof path, "%s/prestart.jsonl", dir);
    run_child(child_prestart_abort, path, dir, &ec, &sig);
    CHECK(ec == 128 + SIGABRT, "pre-start abort exited %d", ec);
    read_file_all(path, buf, sizeof buf);
    CHECK(count_lines(buf) == 1, "pre-start abort wrote 1 line, got %d:\n%s", count_lines(buf), buf);
    CHECK(strstr(buf, "\"outcome\":\"crash\",\"sig\":6,\"title_id\":\"01007EF00011E000\"") != NULL, "pre-start crash includes metadata: %s", buf);

    // 6. gpu_lost + exit(70)
    snprintf(path, sizeof path, "%s/gpu_exit.jsonl", dir);
    run_child(child_gpu_lost_exit70, path, dir, &ec, &sig);
    CHECK(ec == 70, "gpu_lost exit(70) exited %d", ec);
    read_file_all(path, buf, sizeof buf);
    CHECK(count_lines(buf) == 2, "gpu_lost + exit(70) wrote 2 lines, got %d:\n%s", count_lines(buf), buf);
    CHECK(strstr(buf, "\"outcome\":\"gpu_lost\"}") != NULL && strstr(buf, "\"quit\"") == NULL, "gpu_lost suppresses atexit quit: %s", buf);

    // 7. gpu_lost + abort()
    snprintf(path, sizeof path, "%s/gpu_abort.jsonl", dir);
    run_child(child_gpu_lost_abort, path, dir, &ec, &sig);
    CHECK(ec == 128 + SIGABRT, "gpu_lost abort exited %d", ec);
    read_file_all(path, buf, sizeof buf);
    CHECK(count_lines(buf) == 2, "gpu_lost + abort() wrote 2 lines, got %d:\n%s", count_lines(buf), buf);
    CHECK(strstr(buf, "\"outcome\":\"gpu_lost\"}") != NULL && strstr(buf, "\"crash\"") == NULL, "gpu_lost suppresses SIGABRT crash: %s", buf);

    // 8. boot_failed with relative path under base_dir
    snprintf(path, sizeof path, "%s/rel_events.jsonl", dir);
    run_child(child_boot_failed, path, dir, &ec, &sig);
    CHECK(ec == 0, "boot_failed child exited 0");
    read_file_all(path, buf, sizeof buf);
    CHECK(count_lines(buf) == 1, "boot_failed wrote 1 line, got %d:\n%s", count_lines(buf), buf);
    CHECK(strstr(buf, "\"outcome\":\"boot_failed\",\"title_id\":\"0100ABCD00000000\"") != NULL, "boot_failed resolved relative path and included metadata: %s", buf);

    // 9. Non-signal fatal exit_code
    snprintf(path, sizeof path, "%s/exit42.jsonl", dir);
    run_child(child_crash_exit42, path, dir, &ec, &sig);
    CHECK(ec == 42, "svcBreak child exited 42");
    read_file_all(path, buf, sizeof buf);
    CHECK(count_lines(buf) == 2, "exit42 wrote 2 lines, got %d:\n%s", count_lines(buf), buf);
    CHECK(strstr(buf, "\"outcome\":\"crash\",\"exit_code\":42}") != NULL && strstr(buf, "\"sig\"") == NULL, "exit42 emits exit_code without sig: %s", buf);

    // 10. JSON escaping + concurrent end race
    snprintf(path, sizeof path, "%s/race.jsonl", dir);
    run_child(child_escape_and_race, path, dir, &ec, &sig);
    CHECK(ec == 0, "race child exited 0");
    read_file_all(path, buf, sizeof buf);
    CHECK(count_lines(buf) == 2, "8 racing threads wrote exactly 1 end line (2 total), got %d:\n%s", count_lines(buf), buf);
    CHECK(strstr(buf, "\"title_id\":\"ID\\\"\\\\\\n\\t\\u0001\"") != NULL, "JSON special chars escaped: %s", buf);

    // Cleanup
    const char *files[] = {"normal.jsonl", "cancel.jsonl", "sigsegv.jsonl", "prestart.jsonl", "gpu_exit.jsonl", "gpu_abort.jsonl", "rel_events.jsonl", "exit42.jsonl", "race.jsonl"};
    for (size_t i = 0; i < sizeof files / sizeof *files; i++) {
        snprintf(path, sizeof path, "%s/%s", dir, files[i]);
        unlink(path);
    }
    rmdir(dir);
    if (g_fails) return 1;
    puts("t_session_events: ok");
    return 0;
}
