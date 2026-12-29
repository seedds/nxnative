// Cloud save sync unit test (takes seconds): dm/host/save_sync.c through hle_fs.c's own save mount and Commit, with a plain folder standing in for iCloud Drive.
// Each device's game session runs in a child process (the host's sync state is once per process, as it is once per start of the app); the parent checks what each left
// in its save, its backups and the cloud. All expected values are written by hand from the semantics in save_sync.h:
//   (1) packing: a save with folders, a guest name and a device save comes back the same (contents, guest name, dates); the hash ignores dates and .DS_Store and sees contents;
//       a file cut short, a flipped byte, a byte too many and a path out of the save are refused
//   (2) ss_decide's table: both changed, the newer one wins; with a front end that asks, it asks, whatever the times say
//   (3) Mac A has a save and the cloud none: A's session sends it; iPhone B has none: B's session brings it in; B saves: the cloud has B's
//   (4) A starts again: only the cloud's changed: it comes in, and A's old save is kept in A's backups ("local")
//   (5) both changed, the cloud's newer, with a front end that asks (DM_SAVE_SYNC_CHOICE): B played without sync, A sent a newer save; B starts with sync and no
//       choice yet ("ask"): neither replaces the other; with the player's choice of the cloud's: A's comes in, B's is kept
//   (6) both changed, this one newer, with a front end that asks: A played without sync later than B sent; A starts with no choice yet, then with a choice made on
//       another cloud save: nothing is replaced; with the player's choice of this one: A's goes out, B's is kept in A's backups ("cloud")
//   (6b) a one-shot choice is used once: save_sync_choice_used() latches on cloud:/local: mounts (even when fetch fails, never on ask/offline/other user) so hle_oe.c retires it
//        to "ask" on execve, and mount_once_user applies choices only on conflicts (way == SS_ASK), so restarts before send or after cloud reverts never replay a stale choice
//   (7) the Mac launcher's send after the host exited: a save the host committed and did not send goes out
//   (8) the game's own folder (<folder>/<title ID>) chosen as the folder
//   (9) a new backup removes the oldest of its side beyond 10, and leaves the other side's and the player's own folders
//   (10) the launcher's DM_SAVE with a trailing slash: the same <save>.sync as the host's
//   (11) the cloud cannot be read at the start (a download that does not come in time), and can when the game saves: the cloud's changed save is not replaced,
//        neither by the sender nor by the Mac launcher after the host; the player's "offline" choice with the cloud unreadable all along sends nothing
//   (12) the first play on a new Mac, the cloud's save not read at the start: the new save does not replace the cloud's progress; the next start, with a front end
//        that asks, asks; the player's choice of the cloud's brings it in and keeps the new one
//   (13) a damaged file in the cloud: no save to lose, this device's replaces it and the file is kept in the backups ("cloud")
//   (14) no front end asks: both changed, the newer one wins at the start (the cloud's: it comes in, this one is kept); the cloud not read at the start and this
//        device's save newer: not sent that session, the next start sends it and keeps the cloud's in the backups ("cloud")
//   (17) the cloud shows no save though this device synced one there (removed, wrong folder, or iCloud has not listed it yet): with a front end that asks,
//        the report says conflict=1 cloud=0, the start sends nothing, nor does the launcher after the host; the player's local:none sends; no front end sends, as before
//   (18) conflict cloud backup rotates to newest 10 and keeps user folders
//   (19) a copy of the save at each start ("start"), sync on or off: one when the save changed since the newest copy, none when it did not, when DM_SAVE_BACKUPS=0,
//        or when there is no save; the oldest beyond 10 go while sync's backups and player folders stay; an unwritable backups folder does not stop the game;
//        with sync on, the copy is the save the game starts from (the cloud's when it came in); after a pull that did not finish, the copy is this device's save put back,
//        and a save the mount refuses (a journal that cannot be put back or read) is not copied
//   (20b) the game calls ExtendSaveData (or ExtendDeviceSaveData) before its first save mount: the cloud's newer save comes in all the same and stays in the cloud, with a
//        front end that asks and without one, for a user the front end did not pick and for the device save; the size the game was given stays; a pull cut short is put back first
#include "../save_sync.h"
static int test_snapshot_committed_unlocked(const char *save, const char *snap);
#define ss_snapshot_committed_unlocked test_snapshot_committed_unlocked
#include "../hle_fs.c"
#undef ss_snapshot_committed_unlocked
#include <ctype.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <sys/time.h>
#include <sys/sysctl.h>

static pthread_mutex_t g_snap_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_snap_cv = PTHREAD_COND_INITIALIZER;
static int g_snap_barrier_on, g_snap_entered, g_snap_hold_ms, g_snap_check_states;
static _Atomic int g_snap_writer_step;
static _Atomic int g_snap_writer_raced;
static _Atomic int g_snap_seen_count;
static _Atomic int g_snap_invalid_state;
static _Atomic int g_snap_seen_21;

static int read_small(const char *p, char *buf, size_t n) {
    FILE *f = fopen(p, "r");
    if (!f) return 0;
    size_t k = fread(buf, 1, n - 1, f);
    fclose(f);
    buf[k] = 0;
    return 1;
}

static int valid_snap_state(const char *snap, int *is_21) {
    char p[PATH_MAX], a[16] = "", d[16] = "", asz[64] = "", dsz[64] = "";
    snprintf(p, sizeof p, "%s/ver.txt", snap);
    if (!read_small(p, a, sizeof a)) return 0;
    snprintf(p, sizeof p, "%s_device/ver.txt", snap);
    if (!read_small(p, d, sizeof d)) return 0;
    snprintf(p, sizeof p, "%s.size", snap);
    (void)read_small(p, asz, sizeof asz);
    snprintf(p, sizeof p, "%s_device.size", snap);
    (void)read_small(p, dsz, sizeof dsz);
    // Actual local sequence is:
    //   1/1: acc="1" (64/2), dev="1" (40/3)
    //   2/1: acc="2" (64/2 or 80/4), dev="1" (40/3)
    //   2/2: acc="2" (80/4), dev="2" (40/3 or 48/4)
    // A torn state such as 1/2 (acc="1", dev="2") or a mismatched .size is never valid.
    int a1 = !strcmp(a, "1"), a2 = !strcmp(a, "2");
    int d1 = !strcmp(d, "1"), d2 = !strcmp(d, "2");
    int as1 = !strcmp(asz, "67108864 2097152\n"), as2 = !strcmp(asz, "83886080 4194304\n");
    int ds1 = !strcmp(dsz, "41943040 3145728\n"), ds2 = !strcmp(dsz, "50331648 4194304\n");
    if (is_21) *is_21 = (a2 && d1 && as2 && ds1);
    if (a1 && d1 && as1 && ds1) return 1;
    if (a2 && d1 && (as1 || as2) && ds1) return 1;
    if (a2 && d2 && as2 && (ds1 || ds2)) return 1;
    return 0;
}

static int test_snapshot_committed_unlocked(const char *save, const char *snap) {
    int hold_ms = 0, step_before = 0, check_states = 0;
    pthread_mutex_lock(&g_snap_mu);
    check_states = g_snap_check_states;
    if (g_snap_barrier_on) {
        g_snap_barrier_on = 0;
        g_snap_entered = 1;
        hold_ms = g_snap_hold_ms;
        step_before = atomic_load(&g_snap_writer_step);
        pthread_cond_broadcast(&g_snap_cv);
    }
    pthread_mutex_unlock(&g_snap_mu);
    if (hold_ms > 0) {
        usleep((useconds_t)hold_ms * 1000);
        if (atomic_load(&g_snap_writer_step) != step_before) atomic_store(&g_snap_writer_raced, 1);
    }
    int r = ss_snapshot_committed_unlocked(save, snap);
    if (hold_ms > 0 && atomic_load(&g_snap_writer_step) != step_before) atomic_store(&g_snap_writer_raced, 1);
    if (!r && check_states) {
        int is_21 = 0;
        atomic_fetch_add(&g_snap_seen_count, 1);
        if (!valid_snap_state(snap, &is_21)) atomic_store(&g_snap_invalid_state, 1);
        if (is_21) atomic_store(&g_snap_seen_21, 1);
    }
    return r;
}

typedef struct {
    const uint64_t *uid;
    int do_acc;
    int do_dev;
    int err;
} snap_writer_t;

static void *snap_writer_thread(void *arg) {
    snap_writer_t *w = arg;
    pthread_mutex_lock(&g_snap_mu);
    while (!g_snap_entered) pthread_cond_wait(&g_snap_cv, &g_snap_mu);
    pthread_mutex_unlock(&g_snap_mu);
    if (w->do_acc) {
        if (h_fs_Commit("save") != RES_OK) { w->err |= 1; return NULL; }
        atomic_store(&g_snap_writer_step, 21);
        if (h_fs_ExtendSave(w->uid, 80 << 20, 4 << 20) != RES_OK) { w->err |= 2; return NULL; }
    }
    if (w->do_dev) {
        if (h_fs_Commit("CommonSave") != RES_OK) { w->err |= 4; return NULL; }
        atomic_store(&g_snap_writer_step, 22);
        if (h_fs_ExtendDeviceSave(48 << 20, 4 << 20) != RES_OK) { w->err |= 8; return NULL; }
    }
    return NULL;
}

static int stage_ver(const char *path, const char *val) {
    uint64_t h = 0;
    if (h_fs_OpenFile(&h, path, MODE_WRITE) != RES_OK) {
        if (h_fs_CreateFile(path, (int64_t)strlen(val)) != RES_OK || h_fs_OpenFile(&h, path, MODE_WRITE) != RES_OK) return -1;
    }
    int bad = h_fs_SetFileSize(h, (int64_t)strlen(val)) != RES_OK ||
              h_fs_WriteFile(h, 0, val, strlen(val), NULL) != RES_OK;
    h_fs_CloseFile(h);
    return bad ? -1 : 0;
}

static int cloud_archive_valid(const char *bundle, const char *tmp_dir, char want_acc, char want_dev) {
    char out[PATH_MAX], p[PATH_MAX], a[16] = "", d[16] = "", asz[64] = "", dsz[64] = "";
    snprintf(out, sizeof out, "%s/unpacked", tmp_dir);
    if (rm_tree(out) && errno != ENOENT) return 0;
    ss_meta m;
    if (ss_read(bundle, out, &m) != SS_READ_OK) return 0;
    snprintf(p, sizeof p, "%s/save/ver.txt", out);
    if (!read_small(p, a, sizeof a)) return 0;
    snprintf(p, sizeof p, "%s/save_device/ver.txt", out);
    if (!read_small(p, d, sizeof d)) return 0;
    snprintf(p, sizeof p, "%s/save.size", out);
    (void)read_small(p, asz, sizeof asz);
    snprintf(p, sizeof p, "%s/save_device.size", out);
    (void)read_small(p, dsz, sizeof dsz);
    int ok = a[0] == want_acc && a[1] == 0 && d[0] == want_dev && d[1] == 0;
    if (want_acc == '1') ok &= !strcmp(asz, "67108864 2097152\n");
    else if (want_acc == '2') ok &= !strcmp(asz, "83886080 4194304\n");
    if (want_dev == '1') ok &= !strcmp(dsz, "41943040 3145728\n");
    else if (want_dev == '2') ok &= !strcmp(dsz, "50331648 4194304\n");
    return ok;
}

extern int (*t_game_imports)(const char *);
static int dual_save_imports(const char *prefix) { return !strcmp(prefix, "_ZN2nn2fs13MountSaveData"); }

struct dm_flags g_flag; uint64_t g_t0_ns;
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_MONOTONIC); }
void dm_guest_write_prepare(void *a, size_t n) { (void)a; (void)n; }

static int fails, checks;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; printf("  ✗ "); } else printf("  ✓ "); printf(__VA_ARGS__); printf("\n"); fflush(stdout); } while (0)
static void put(const char *p, const char *s) { FILE *f = fopen(p, "w"); fputs(s, f); fclose(f); }
static int same(const char *p, const char *s) {
    char b[64] = {0}; FILE *f = fopen(p, "r"); if (!f) return 0; size_t k = fread(b, 1, sizeof b - 1, f); fclose(f);
    return k == strlen(s) && !memcmp(b, s, k);
}
static int copy_file(const char *src, const char *dst) {
    FILE *in = fopen(src, "rb"), *out = in ? fopen(dst, "wb") : NULL;
    if (!in || !out) { if (in) fclose(in); if (out) fclose(out); return 0; }
    unsigned char buf[4096]; size_t n; int ok = 1;
    do {
        n = fread(buf, 1, sizeof buf, in);
        if (n && fwrite(buf, 1, n, out) != n) { ok = 0; break; }
    } while (n == sizeof buf);
    if (ferror(in)) ok = 0;
    if (fclose(out)) ok = 0;
    fclose(in);
    return ok;
}
static int same_file(const char *a, const char *b) {
    FILE *fa = fopen(a, "rb"), *fb = fa ? fopen(b, "rb") : NULL;
    if (!fa || !fb) { if (fa) fclose(fa); if (fb) fclose(fb); return 0; }
    unsigned char ba[4096], bb[4096]; int eq = 1;
    for (;;) {
        size_t na = fread(ba, 1, sizeof ba, fa), nb = fread(bb, 1, sizeof bb, fb);
        if (na != nb || memcmp(ba, bb, na)) { eq = 0; break; }
        if (na < sizeof ba) { eq = !ferror(fa) && !ferror(fb); break; }
    }
    fclose(fa); fclose(fb);
    return eq;
}
static void mkd(const char *p) { char c[1200]; snprintf(c, sizeof c, "%s", p); for (char *s = c + 1; *s; s++) if (*s == '/') { *s = 0; mkdir(c, 0755); *s = '/'; } mkdir(c, 0755); }
static void set_mtime(const char *p, time_t t) { struct timeval tv[2] = {{t, 0}, {t, 0}}; utimes(p, tv); }
static time_t mtime_of(const char *p) { struct stat st; return stat(p, &st) ? 0 : st.st_mtimespec.tv_sec; }
static int exists(const char *p) { return !access(p, F_OK); }

static int is_side_backup(const char *name, const char *side) {
    if (strlen(name) < 20) return 0;
    const char *s = name + 19;
    if (*s != ' ') return 0;
    s++;
    size_t sl = strlen(side);
    if (strncmp(s, side, sl)) return 0;
    if (!s[sl]) return 1;
    if (s[sl] != ' ' || !s[sl + 1]) return 0;
    for (s += sl + 1; *s; s++) if (!isdigit((unsigned char)*s)) return 0;
    return 1;
}
static int cmp_backup_name(const char *a, const char *b) {
    int c = strncmp(a, b, 19);
    if (c) return c;
    const char *sa = strrchr(a + 19, ' '), *sb = strrchr(b + 19, ' ');
    unsigned long na = sa && isdigit((unsigned char)sa[1]) ? strtoul(sa + 1, NULL, 10) : 1;
    unsigned long nb = sb && isdigit((unsigned char)sb[1]) ? strtoul(sb + 1, NULL, 10) : 1;
    return na < nb ? -1 : na > nb ? 1 : strcmp(a, b);
}
// The newest backup of a save for `side` ("YYYY-MM-DD HH.MM.SS <side>" or with " <k>"), "" when there is none
static void backup_of(const char *save, const char *side, char *out, size_t n) {
    char dir[1200]; snprintf(dir, sizeof dir, "%s-backups", save); out[0] = 0;
    DIR *d = opendir(dir); struct dirent *e; char best[256] = "";
    while (d && (e = readdir(d))) if (is_side_backup(e->d_name, side) && (!*best || cmp_backup_name(e->d_name, best) > 0)) strlcpy(best, e->d_name, sizeof best);
    if (d) closedir(d);
    if (*best) snprintf(out, n, "%s/%s", dir, best);
}
// What the cloud holds of the game file, unpacked into a folder of its own
static int cloud_has(const char *cloud_file, const char *root, const char *file, const char *value) {
    static int k; char into[1200], p[1400]; ss_meta m;
    snprintf(into, sizeof into, "%s/peek%d", root, k++); mkd(into);
    if (ss_read(cloud_file, into, &m)) return 0;
    snprintf(p, sizeof p, "%s/save/%s", into, file); return same(p, value);
}

static Result write_save(const char *path, const char *s) {           // create -> open -> set size -> write -> close, as a game does
    uint64_t h; h_fs_CreateFile(path, 0); Result r = h_fs_OpenFile(&h, path, MODE_WRITE); if (r) return r;
    h_fs_SetFileSize(h, (int64_t)strlen(s));
    r = h_fs_WriteFile(h, 0, s, strlen(s), NULL); h_fs_CloseFile(h); return r;
}

enum { NOT_SENT = 64 };   // run(): the flush did not leave the save in step with the cloud
enum { READABLE, LATE, UNREADABLE };   // run(): the cloud's file all along, only after the save mount (a download that did not come in time), never

static int child_status(pid_t pid) {
    if (pid < 0) return -1;
    int status;
    pid_t waited;
    do { waited = waitpid(pid, &status, 0); } while (waited < 0 && errno == EINTR);
    return waited == pid && WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

// Launcher calls can leave a fetch thread running briefly. Do them in children so
// the test driver stays single-threaded when it forks the next game session.
static int launcher_report(const char *save, const char *folder, int user, int wait_ms, char *out, size_t n) {
    char *report = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANON, -1, 0);
    if (report == MAP_FAILED) return -1;
    pid_t pid = fork();
    if (pid == 0) _exit(save_sync_report_user(save, DM_GAME_ID, folder, user, wait_ms, report, n) != 0);
    int status = child_status(pid);
    if (status == 0) memcpy(out, report, n);
    munmap(report, n);
    return status == 0 ? 0 : -1;
}

static int launcher_send(const char *save, int user) {
    pid_t pid = fork();
    if (pid == 0) _exit(save_sync_after_exit_user(save, DM_GAME_ID, user));
    return child_status(pid);
}

// One start of the game on a device: the save mount (the cloud's save comes in), then, with a file, the game writing it and committing, then a flush (the iPhone app
// going to the background). cloud NULL: sync off; choice: DM_SAVE_SYNC_CHOICE; cf: the cloud's file, made unreadable as `reach` says.
// Returns the child's failed steps, plus NOT_SENT when the flush did not leave the save in step with the cloud
static int run(const char *save, const char *cloud, const char *file, const char *value, const char *choice, const char *cf, int reach) {
    fflush(stdout); fflush(stderr);
    if (reach != READABLE) chmod(cf, 0);
    pid_t p = fork();
    if (!p) {
        setenv("DM_SAVE", save, 1);
        if (cloud) setenv("DM_SAVE_SYNC", cloud, 1); else unsetenv("DM_SAVE_SYNC");
        if (choice) setenv("DM_SAVE_SYNC_CHOICE", choice, 1); else unsetenv("DM_SAVE_SYNC_CHOICE");
        int bad = h_fs_MountSave("save", NULL) != RES_OK;
        if (reach == LATE) chmod(cf, 0644);
        if (file) { char gp[256]; snprintf(gp, sizeof gp, "save:/%s", file); bad += write_save(gp, value) != RES_OK; bad += h_fs_Commit("save") != RES_OK; }
        if (cloud && save_sync_flush(10000) != 1) bad += NOT_SENT;
        fflush(stdout); fflush(stderr); _exit(bad);
    }
    int st; waitpid(p, &st, 0);
    if (reach != READABLE) chmod(cf, 0644);
    return WIFEXITED(st) ? WEXITSTATUS(st) : 99;
}
static int session(const char *save, const char *cloud, const char *file, const char *value) { return run(save, cloud, file, value, NULL, NULL, READABLE); }
// A start that ends right after Commit (before QUIET_MS sends) and checks whether save_sync_choice_used() latched as expected
static int run_unsent(const char *save, const char *cloud, const char *file, const char *value, const char *choice, const char *cf, int reach, int expect_used) {
    fflush(stdout); fflush(stderr);
    if (reach != READABLE && cf) chmod(cf, 0);
    pid_t p = fork();
    if (!p) {
        setenv("DM_SAVE", save, 1);
        if (cloud) setenv("DM_SAVE_SYNC", cloud, 1); else unsetenv("DM_SAVE_SYNC");
        if (choice) setenv("DM_SAVE_SYNC_CHOICE", choice, 1); else unsetenv("DM_SAVE_SYNC_CHOICE");
        int bad = h_fs_MountSave("save", NULL) != RES_OK;
        if (save_sync_choice_used() != expect_used) bad += 16;
        if (file) { char gp[256]; snprintf(gp, sizeof gp, "save:/%s", file); bad += write_save(gp, value) != RES_OK; bad += h_fs_Commit("save") != RES_OK; }
        fflush(stdout); fflush(stderr); _exit(bad);
    }
    int st = child_status(p);
    if (reach != READABLE && cf) chmod(cf, 0644);
    return st;
}
// A start in which the game extends its save (user -1: the device save) before it mounts any, then with `mount` mounts it and flushes. In a child as every start is: the first
// use of a save in a process syncs it, once. 1: the extension failed, 2: the mount failed, plus NOT_SENT; -1 or anything else: the host stopped the game
static int extend_start(const char *save, const char *cloud, const char *choice, int user, int size_mb, int journal_mb, int mount) {
    fflush(stdout); fflush(stderr);
    pid_t p = fork();
    if (!p) {
        const uint64_t uid[2] = {DM_UID0 + (uint64_t)(user < 0 ? 0 : user), DM_UID1};
        t_game_imports = dual_save_imports;
        setenv("DM_SAVE", save, 1);
        if (cloud) setenv("DM_SAVE_SYNC", cloud, 1); else unsetenv("DM_SAVE_SYNC");
        if (choice) setenv("DM_SAVE_SYNC_CHOICE", choice, 1); else unsetenv("DM_SAVE_SYNC_CHOICE");
        int64_t size = (int64_t)size_mb << 20, journal = (int64_t)journal_mb << 20;
        int bad = (user < 0 ? h_fs_ExtendDeviceSave(size, journal) : h_fs_ExtendSave(uid, size, journal)) != RES_OK;
        if (mount && (user < 0 ? h_fs_MountDeviceSave("save") : h_fs_MountSave("save", uid)) != RES_OK) bad += 2;
        if (mount && cloud && save_sync_flush(10000) != 1) bad += NOT_SENT;
        fflush(stdout); fflush(stderr); _exit(bad);
    }
    return child_status(p);
}
// DM_SAVE_SYNC_CHOICE for the cloud's save as it is now: "<side>:<its hash>"
static const char *choice_of(const char *side, const char *cf) {
    static char c[64]; ss_meta m;
    if (ss_read(cf, NULL, &m)) snprintf(c, sizeof c, "%s:none", side); else snprintf(c, sizeof c, "%s:%s", side, m.hash);
    return c;
}
static int backups(const char *save, const char *side) {   // how many backups of that side
    char dir[1200]; snprintf(dir, sizeof dir, "%s-backups", save);
    int k = 0; DIR *d = opendir(dir); struct dirent *e;
    while (d && (e = readdir(d))) k += is_side_backup(e->d_name, side);
    if (d) closedir(d);
    return k;
}

int main(int argc, char **argv) {
    int shard = -1;
    if (argc == 3 && !strcmp(argv[1], "--check-lock")) {
        setenv("DM_SAVE", argv[2], 1);
        unsetenv("DM_SAVE_SYNC");
        Result r = h_fs_MountSave("save", NULL);
        return r == RES_OK ? 0 : r == RES_TARGET_LOCKED ? 2 : 3;
    }
    if (argc == 3 && !strcmp(argv[1], "--shard")) {
        char *end = NULL;
        long v = strtol(argv[2], &end, 10);
        if (!argv[2][0] || (end && *end) || v < 0 || v >= 5) {
            fprintf(stderr, "invalid --shard %s (expected 0..4)\n", argv[2]);
            return 2;
        }
        shard = (int)v;
    } else if (argc != 1) {
        fprintf(stderr, "usage: %s [--shard 0..4 | --check-lock <dir>]\n", argv[0]);
        return 2;
    }
    char root[1024]; const char *sp = getenv("TMPDIR"); snprintf(root, sizeof root, "%s/t_save_sync.XXXXXX", sp ? sp : "/private/tmp");
    if (!mkdtemp(root)) { perror("mkdtemp"); return 1; }
    char p[1400], q[1400], u[1400], bundle[1400], back[1400], id[24];
    char A[1200] = "", B[1200] = "", cloud[1200] = "", cf[1400] = "";
    ss_meta m, m2;
    for (size_t i = 0; i <= strlen(DM_GAME_ID); i++) id[i] = (char)toupper((unsigned char)DM_GAME_ID[i]);

    if (shard < 0 || shard == 0) {
    printf("(1) packing\n");
    char P[1200]; snprintf(P, sizeof P, "%s/pack/save", root);
    snprintf(p, sizeof p, "%s/sub", P); mkd(p); snprintf(p, sizeof p, "%s/empty", P); mkd(p); snprintf(p, sizeof p, "%s_device", P); mkd(p);
    snprintf(p, sizeof p, "%s/a", P); put(p, "hello"); set_mtime(p, 1000000000);
    snprintf(p, sizeof p, "%s/sub/b", P); put(p, "xy"); setxattr(p, FS_GUEST_NAME, "B", 1, 0, XATTR_NOFOLLOW); set_mtime(p, 1000000100);
    snprintf(p, sizeof p, "%s/sub/.dm-case-1", P); put(p, "alias"); setxattr(p, FS_GUEST_NAME, "CaseFile", 8, 0, XATTR_NOFOLLOW); set_mtime(p, 1000000075);
    snprintf(p, sizeof p, "%s_device/d", P); put(p, "dev"); set_mtime(p, 1000000050);
    CHECK(!ss_scan(P, &m) && m.files == 4 && strlen(m.hash) == SS_HASH && m.saved == 1000000100, "scan: 4 files, a 32-digit hash, saved = the newest file's date (%d files, saved %lld)", m.files, (long long)m.saved);
    snprintf(bundle, sizeof bundle, "%s/pack/save.dmsync", root);
    CHECK(!ss_pack(P, "0100abc", bundle, &m2) && !strcmp(m2.hash, m.hash) && !strcmp(m2.title, "0100ABC"), "pack: the same hash as the scan, the title ID in capitals (%s)", m2.title);
    CHECK(!ss_read(bundle, NULL, &m2) && !strcmp(m2.hash, m.hash) && m2.files == 4 && m2.saved == 1000000100 && !strcmp(m2.title, "0100ABC") && m2.device[0], "read: hash, files, date, title and device come back (from %s)", m2.device);
    snprintf(u, sizeof u, "%s/pack/out", root); mkd(u);
    CHECK(!ss_read(bundle, u, &m2), "unpack");
    snprintf(p, sizeof p, "%s/save/a", u); snprintf(q, sizeof q, "%s/save/sub/b", u);
    char g[16] = {0}; ssize_t gl = getxattr(q, FS_GUEST_NAME, g, sizeof g - 1, 0, XATTR_NOFOLLOW);
    CHECK(same(p, "hello") && same(q, "xy") && gl == 1 && g[0] == 'B', "files and the guest name (hle_fs.c's FS_GUEST_NAME) come back");
    snprintf(q, sizeof q, "%s/save/sub/.dm-case-1", u);
    memset(g, 0, sizeof g); gl = getxattr(q, FS_GUEST_NAME, g, sizeof g - 1, 0, XATTR_NOFOLLOW);
    CHECK(same(q, "alias") && gl == 8 && !strcmp(g, "CaseFile"), "a .dm-case-1 alias round-trips its original guest name and contents");
    CHECK(mtime_of(p) == 1000000000, "a file's date comes back (%lld)", (long long)mtime_of(p));
    snprintf(p, sizeof p, "%s/save/empty", u); snprintf(q, sizeof q, "%s/save_device/d", u);
    struct stat st; CHECK(!stat(p, &st) && S_ISDIR(st.st_mode) && same(q, "dev"), "an empty folder and the device save come back");
    snprintf(p, sizeof p, "%s/save", u); CHECK(!ss_scan(p, &m2) && !strcmp(m2.hash, m.hash), "the unpacked save has the original's hash");
    snprintf(p, sizeof p, "%s/a", P); set_mtime(p, 1200000000);
    CHECK(!ss_scan(P, &m2) && !strcmp(m2.hash, m.hash) && m2.saved == 1200000000, "another date, the same hash (the date still says which is newer)");
    snprintf(p, sizeof p, "%s/.DS_Store", P); put(p, "finder");
    CHECK(!ss_scan(P, &m2) && !strcmp(m2.hash, m.hash), "Finder's .DS_Store is not part of the save");
    snprintf(p, sizeof p, "%s/a", P); put(p, "hellO");
    CHECK(!ss_scan(P, &m2) && strcmp(m2.hash, m.hash), "one changed byte, another hash");
    snprintf(p, sizeof p, "%s/pack/none", root); mkd(p);
    CHECK(!ss_scan(p, &m2) && !m2.files && !m2.hash[0], "an empty folder is no save: no files, no hash");
    {   FILE *f = fopen(bundle, "rb"); fseek(f, 0, SEEK_END); long n = ftell(f); rewind(f); char *b = malloc((size_t)n + 1); fread(b, 1, (size_t)n, f); fclose(f);
        snprintf(p, sizeof p, "%s/pack/bad.dmsync", root);
        f = fopen(p, "wb"); fwrite(b, 1, (size_t)n - 1, f); fclose(f); CHECK(ss_read(p, NULL, &m2) && !m2.files, "a file cut short by one byte is refused");
        f = fopen(p, "wb"); fwrite(b, 1, (size_t)n, f); fputc(0, f); fclose(f); CHECK(ss_read(p, NULL, &m2), "a byte too many is refused");
        b[n - 12] ^= 1; f = fopen(p, "wb"); fwrite(b, 1, (size_t)n, f); fclose(f); CHECK(ss_read(p, NULL, &m2), "a flipped byte in the contents is refused (the hash)");
        free(b);
    }
    {   // one entry, save/../escaped, in an otherwise well-formed file
        uint8_t hdr[144] = {0}, h[24] = {2}; uint32_t one = 1, n = 1; uint16_t pl = 15; uint64_t sz = 1;
        memcpy(hdr, "DMSYNC1\n", 8); memcpy(hdr + 8, &one, 4); memcpy(hdr + 12, &n, 4); memcpy(h + 2, &pl, 2); memcpy(h + 8, &sz, 8);
        snprintf(p, sizeof p, "%s/pack/escape.dmsync", root); FILE *f = fopen(p, "wb");
        fwrite(hdr, 1, sizeof hdr, f); fwrite(h, 1, sizeof h, f); fwrite("save/../escaped", 1, 15, f); fputc('z', f); fwrite("DMSYNCE\n", 1, 8, f); fclose(f);
        snprintf(u, sizeof u, "%s/pack/esc/in", root); mkd(u); snprintf(q, sizeof q, "%s/pack/esc/in/escaped", root);
        char q2[1400]; snprintf(q2, sizeof q2, "%s/pack/esc/escaped", root);
        CHECK(ss_read(p, u, &m2) && !exists(q) && !exists(q2), "a path that leaves the save is refused, and nothing is written");
    }

    printf("(2) which way\n");
    int both;
    CHECK(ss_decide("", "", "", 0, 0, 0, &both) == SS_KEEP && !both, "no save anywhere: keep");
    CHECK(ss_decide("L", "", "", 0, 0, 0, &both) == SS_PUSH && !both, "nothing in the cloud: send");
    CHECK(ss_decide("", "", "R", 0, 0, 0, &both) == SS_PULL && !both, "nothing here: bring in");
    CHECK(ss_decide("X", "B", "X", 0, 0, 0, &both) == SS_KEEP && !both, "the same here and in the cloud: keep");
    CHECK(ss_decide("B", "B", "R", 9, 1, 0, &both) == SS_PULL && !both, "only the cloud's changed: bring in, even with an older date");
    CHECK(ss_decide("L", "B", "B", 1, 9, 0, &both) == SS_PUSH && !both, "only this one changed: send, even with an older date");
    CHECK(ss_decide("L", "B", "R", 10, 20, 0, &both) == SS_PULL && both, "both changed, the cloud's newer: bring in");
    CHECK(ss_decide("L", "B", "R", 20, 10, 0, &both) == SS_PUSH && both, "both changed, this one newer: send");
    CHECK(ss_decide("L", "", "R", 20, 10, 0, &both) == SS_PUSH && both, "a first sync with a save of its own counts as both changed");
    CHECK(ss_decide("L", "B", "R", 10, 10, 0, &both) == SS_PUSH && both, "the same date: this device's is kept");
    CHECK(ss_decide("L", "B", "R", 10, 20, 1, &both) == SS_ASK && both, "a front end asks: both changed, the cloud's newer: ask");
    CHECK(ss_decide("L", "B", "R", 20, 10, 1, &both) == SS_ASK && both, "a front end asks: both changed, this one newer: ask");
    CHECK(ss_decide("L", "", "R", 20, 10, 1, &both) == SS_ASK && both, "a front end asks: a first sync with a save of its own: ask");
    CHECK(ss_decide("B", "B", "R", 9, 1, 1, &both) == SS_PULL && !both, "a front end asks: only the cloud's changed still comes in");
    CHECK(ss_decide("B", "B", "", 0, 0, 1, &both) == SS_ASK && both, "a front end asks: no save in the cloud though this device synced one: ask, not send");
    CHECK(ss_decide("L", "B", "", 0, 0, 1, &both) == SS_ASK && both, "a front end asks: the same with this device's save changed");
    CHECK(ss_decide("L", "", "", 0, 0, 1, &both) == SS_PUSH && !both, "a front end asks: nothing in the cloud and never synced: send");
    CHECK(ss_decide("B", "B", "", 0, 0, 0, &both) == SS_PUSH && both, "no front end: no save in the cloud though this device synced one: send, as before");

    snprintf(A, sizeof A, "%s/mac/save", root); snprintf(B, sizeof B, "%s/iphone/save", root); snprintf(cloud, sizeof cloud, "%s/iCloud Drive/nxnative Saves", root);
    mkd(A); mkd(B); mkd(cloud);
    snprintf(cf, sizeof cf, "%s/%s/save.dmsync", cloud, id);

    printf("(3) Mac -> cloud -> iPhone\n");
    snprintf(p, sizeof p, "%s/game.dat", A); put(p, "v1");
    CHECK(session(A, cloud, NULL, NULL) == 0 && cloud_has(cf, root, "game.dat", "v1"), "the Mac's first session with sync sends its save");
    snprintf(p, sizeof p, "%s.sync", A); CHECK(exists(p), "and remembers it as in step (%s)", p);
    snprintf(p, sizeof p, "%s.sync-tmp", A); CHECK(!exists(p), "nothing is left beside the save");
    snprintf(p, sizeof p, "%s/game.dat", B);
    CHECK(session(B, cloud, NULL, NULL) == 0 && same(p, "v1"), "the iPhone's first session brings it in");
    CHECK(!backups(B, "local"), "with no save of its own, the iPhone keeps no local backup");
    CHECK(session(B, cloud, "game.dat", "v2") == 0 && cloud_has(cf, root, "game.dat", "v2"), "the iPhone saves: the cloud has its save");

    printf("(4) the cloud's changed\n");
    snprintf(p, sizeof p, "%s/game.dat", A);
    CHECK(session(A, cloud, NULL, NULL) == 0 && same(p, "v2"), "the Mac starts again: the iPhone's save comes in");
    backup_of(A, "local", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
    CHECK(*back && same(q, "v1"), "the Mac's old save is kept (%s)", back);

    printf("(5) both changed, the cloud's newer\n");
    snprintf(p, sizeof p, "%s/game.dat", B);
    CHECK(session(B, NULL, "game.dat", "v4") == 0 && same(p, "v4"), "the iPhone plays with sync off");
    set_mtime(p, time(NULL) - 100);
    CHECK(session(A, cloud, "game.dat", "v5") == 0 && cloud_has(cf, root, "game.dat", "v5"), "then the Mac saves and sends");
    CHECK(run(B, cloud, NULL, NULL, "ask", NULL, READABLE) == NOT_SENT && same(p, "v4") && cloud_has(cf, root, "game.dat", "v5") && !backups(B, "local") && !backups(B, "cloud"),
          "the iPhone starts with sync and no choice yet: it plays with its own, nothing is sent, the newer Mac save stays in the cloud");
    CHECK(run(B, cloud, NULL, NULL, choice_of("cloud", cf), NULL, READABLE) == 0 && same(p, "v5"), "the player chooses the cloud's: the Mac save comes in");
    backup_of(B, "local", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
    CHECK(*back && same(q, "v4"), "the iPhone's own is kept (%s)", back);

    printf("(6) both changed, this one newer\n");
    snprintf(p, sizeof p, "%s/game.dat", A);
    CHECK(session(A, NULL, "game.dat", "v6") == 0, "the Mac plays with sync off");
    set_mtime(p, time(NULL) + 100);
    CHECK(session(B, cloud, "game.dat", "v7") == 0 && cloud_has(cf, root, "game.dat", "v7"), "the iPhone saves and sends");
    char old_choice[64]; snprintf(old_choice, sizeof old_choice, "%s", choice_of("local", cf));
    CHECK(run(A, cloud, NULL, NULL, "ask", NULL, READABLE) == NOT_SENT && same(p, "v6") && cloud_has(cf, root, "game.dat", "v7") && !backups(A, "cloud"),
          "the Mac starts with sync and no choice yet: its newer save stays here and is not sent, the iPhone's stays in the cloud");
    CHECK(session(B, cloud, "game.dat", "v7b") == 0 && cloud_has(cf, root, "game.dat", "v7b"), "the iPhone saves again");
    CHECK(run(A, cloud, NULL, NULL, old_choice, NULL, READABLE) == NOT_SENT && same(p, "v6") && cloud_has(cf, root, "game.dat", "v7b"),
          "a choice made on the cloud's save before that one replaces nothing");
    {   ss_meta here; char own[64] = "";   // the token names the cloud's save, not this device's (the launchers sent local:<this device's hash> until this was checked)
        if (!ss_scan(A, &here)) snprintf(own, sizeof own, "local:%s", here.hash);
        CHECK(*own && run(A, cloud, NULL, NULL, own, NULL, READABLE) == NOT_SENT && same(p, "v6") && cloud_has(cf, root, "game.dat", "v7b"),
              "local:<this device's hash> is not a choice for the cloud's save: nothing is replaced"); }
    CHECK(run(A, cloud, NULL, NULL, choice_of("local", cf), NULL, READABLE) == 0 && same(p, "v6") && cloud_has(cf, root, "game.dat", "v6"),
          "the player chooses this one: it goes out");
    backup_of(A, "cloud", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
    CHECK(*back && same(q, "v7b"), "the iPhone's save it replaced in the cloud is kept on the Mac (%s)", back);
    }

    if (shard < 0 || shard == 1) {
    printf("(6b) a choice is used once: retired on execve and ignored outside conflicts\n");
    {   // nn::oe::RequestToRelaunchApplication / RestartProgram / ExecuteProgram: save_sync_choice_used() tells hle_oe.c to hand off "ask",
        // and mount_once_user only applies cloud:/local: when ss_decide returned SS_ASK (even if the same env is reused directly)
        char R[1200], S[1200], cloud8[1200], cf8[1400], once[64], old_local[64], log8[1200];
        snprintf(R, sizeof R, "%s/mac-restart/save", root); snprintf(S, sizeof S, "%s/iphone-restart/save", root);
        snprintf(cloud8, sizeof cloud8, "%s/iCloud Drive/Restart Saves", root); mkd(R); mkd(S); mkd(cloud8);
        snprintf(cf8, sizeof cf8, "%s/%s/save.dmsync", cloud8, id);
        snprintf(log8, sizeof log8, "%s/restart.log", root);
        snprintf(p, sizeof p, "%s/game.dat", S); put(p, "phone");
        CHECK(session(S, cloud8, NULL, NULL) == 0 && cloud_has(cf8, root, "game.dat", "phone"), "the iPhone sends its save");
        snprintf(p, sizeof p, "%s/game.dat", R); put(p, "mac");
        // ask and offline never latch save_sync_choice_used()
        CHECK(run_unsent(R, cloud8, NULL, NULL, "ask", NULL, READABLE, 0) == 0, "ask does not latch save_sync_choice_used");
        CHECK(run_unsent(R, cloud8, NULL, NULL, "offline", NULL, READABLE, 0) == 0, "offline does not latch save_sync_choice_used");
        snprintf(once, sizeof once, "%s", choice_of("cloud", cf8));
        // Even if the first fetch fails (got < 0), the one-shot choice is latched so a restart hands off "ask" instead of overwriting progress played offline
        CHECK(run_unsent(R, cloud8, "game.dat", "mac-offline", once, cf8, UNREADABLE, 1) == 0 && same(p, "mac-offline") && cloud_has(cf8, root, "game.dat", "phone"),
              "a cloud:<hash> mount whose fetch failed still latches save_sync_choice_used");
        CHECK(run(R, cloud8, NULL, NULL, "ask", NULL, READABLE) == NOT_SENT && same(p, "mac-offline") && cloud_has(cf8, root, "game.dat", "phone"),
              "after retiring to ask, a restart keeps the offline progress until the player chooses again");
        // Normal restart within QUIET_MS after applying cloud:<hash>
        CHECK(run_unsent(R, cloud8, "game.dat", "progress", once, NULL, READABLE, 1) == 0 && same(p, "progress") && cloud_has(cf8, root, "game.dat", "phone"),
              "the player chooses the cloud's, plays on and saves; the game restarts itself with nothing sent yet");
        backup_of(R, "local", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
        CHECK(*back && same(q, "mac-offline"), "the choice was applied at the first start: the Mac's own save is kept (%s)", back);
        CHECK(run(R, cloud8, NULL, NULL, once, NULL, READABLE) == 0 && same(p, "progress"), "even with the same env, the restarted game keeps the progress (way == SS_PUSH, not SS_ASK)");
        CHECK(cloud_has(cf8, root, "game.dat", "progress") && backups(R, "local") == 1, "and the progress goes to the cloud (%d local backups)", backups(R, "local"));
        // Stale local:<hash> must not override a non-conflict SS_PULL when the cloud later reverts to that hash, and emits no [RED]
        snprintf(old_local, sizeof old_local, "local:%s", once + 6);
        snprintf(p, sizeof p, "%s/game.dat", S);
        CHECK(session(S, cloud8, "game.dat", "phone") == 0 && cloud_has(cf8, root, "game.dat", "phone"), "the iPhone reverts the cloud to its earlier save");
        snprintf(p, sizeof p, "%s/game.dat", R);
        {   fflush(stdout); fflush(stderr);
            pid_t cp = fork();
            if (!cp) {
                freopen(log8, "w", stderr);
                setenv("DM_SAVE", R, 1); setenv("DM_SAVE_SYNC", cloud8, 1); setenv("DM_SAVE_SYNC_CHOICE", old_local, 1);
                int bad = h_fs_MountSave("save", NULL) != RES_OK;
                if (save_sync_flush(10000) != 1) bad += NOT_SENT;
                fflush(stderr); _exit(bad);
            }
            int st = child_status(cp);
            char lb[4096] = ""; FILE *lf = fopen(log8, "r"); if (lf) { size_t n = fread(lb, 1, sizeof lb - 1, lf); lb[n] = 0; fclose(lf); }
            CHECK(st == 0 && same(p, "phone") && cloud_has(cf8, root, "game.dat", "phone") && !strstr(lb, "[RED]") && !strstr(lb, "the player's choice"),
                  "stale local:<hash> does not override non-conflict SS_PULL, emits no [RED] and does not mislabel the log");
        }
        // A choice the first start could not use yet still holds when a conflict is reached (e.g. a collection's menu mounted no save)
        snprintf(p, sizeof p, "%s/game.dat", S);
        CHECK(session(S, NULL, "game.dat", "phone2") == 0 && session(R, cloud8, "game.dat", "mac2") == 0, "both change again");
        snprintf(once, sizeof once, "%s", choice_of("cloud", cf8));
        CHECK(run(S, cloud8, NULL, NULL, once, NULL, READABLE) == 0 && same(p, "mac2"), "an unused choice still resolves a conflict");
    }
    }

    if (shard < 0 || shard == 0) {
    printf("(7) the Mac launcher after the host\n");
    snprintf(p, sizeof p, "%s/game.dat", A); put(p, "v8");
    setenv("DM_SAVE_SYNC", cloud, 1);
    CHECK(launcher_send(A, 0) == 1 && cloud_has(cf, root, "game.dat", "v8"), "a save the host left unsent goes out");
    time_t sent = mtime_of(cf);
    sleep(1);
    CHECK(launcher_send(A, 0) == 1 && mtime_of(cf) == sent, "a second time there is nothing to send (the cloud's file is not rewritten)");
    unsetenv("DM_SAVE_SYNC");
    CHECK(launcher_send(A, 0) == 1, "sync off: nothing to do");

    {   // foreign-title bundles at the destination must never be overwritten or accepted as synced
        char fa[1200], fempty[1200], fcloud[1200], fcf[1400], fbase[1400], bsnap[1400], cfsnap[1400], fdata[1400];
        char low_id[32]; ss_meta fm;
        snprintf(fa, sizeof fa, "%s/foreign/a/save", root); mkd(fa);
        snprintf(fempty, sizeof fempty, "%s/foreign/empty/save", root); mkd(fempty);
        snprintf(fcloud, sizeof fcloud, "%s/foreign/cloud", root); mkd(fcloud);
        snprintf(fcf, sizeof fcf, "%s/%s/save.dmsync", fcloud, id);
        snprintf(fbase, sizeof fbase, "%s.sync", fa);
        snprintf(bsnap, sizeof bsnap, "%s/foreign/base.snap", root);
        snprintf(cfsnap, sizeof cfsnap, "%s/foreign/cloud.snap", root);
        snprintf(fdata, sizeof fdata, "%s/game.dat", fa);
        for (size_t i = 0; i < sizeof low_id - 1 && id[i]; i++) { low_id[i] = (char)tolower((unsigned char)id[i]); low_id[i + 1] = 0; }

        put(fdata, "a1");
        setenv("DM_SAVE_SYNC", fcloud, 1);
        CHECK(launcher_send(fa, 0) == 1 && cloud_has(fcf, root, "game.dat", "a1") && copy_file(fbase, bsnap),
              "foreign title: seed title A and its base");

        // (a) valid title B bundle holding title A's old payload (matching A's base)
        CHECK(!ss_pack(fa, "010000000000000B", fcf, &fm) && copy_file(fcf, cfsnap), "foreign title: plant title B bundle with old A payload");
        put(fdata, "a2");
        CHECK(launcher_send(fa, 0) == 0 && same_file(fcf, cfsnap) && same_file(fbase, bsnap),
              "foreign title with old A payload: unsent, destination bytes and base file unchanged");

        // (b) valid title B bundle holding the same hash as A's new local save
        CHECK(!ss_pack(fa, "010000000000000B", fcf, &fm) && copy_file(fcf, cfsnap), "foreign title: plant title B bundle with new A payload");
        CHECK(launcher_send(fa, 0) == 0 && same_file(fcf, cfsnap) && same_file(fbase, bsnap),
              "foreign title with same hash as new local save: unsent, destination bytes and base file unchanged");

        // (c) valid empty title B bundle
        CHECK(!ss_pack(fempty, "010000000000000B", fcf, &fm) && !ss_read(fcf, NULL, &fm) && fm.files == 0 && copy_file(fcf, cfsnap),
              "foreign title: plant valid empty title B bundle");
        CHECK(launcher_send(fa, 0) == 0 && same_file(fcf, cfsnap) && same_file(fbase, bsnap),
              "valid empty foreign title bundle: unsent, destination bytes and base file unchanged");

        // (d) normal same-title sending (case-insensitive title match)
        char fa_old[1200]; snprintf(fa_old, sizeof fa_old, "%s/foreign/a_old/save", root); mkd(fa_old);
        snprintf(p, sizeof p, "%s/game.dat", fa_old); put(p, "a1");
        CHECK(!ss_pack(fa_old, low_id, fcf, &fm), "same title: restore title A bundle with old base payload (lowercase title)");
        CHECK(launcher_send(fa, 0) == 1 && cloud_has(fcf, root, "game.dat", "a2") && !ss_read(fcf, NULL, &fm) && !strcasecmp(fm.title, DM_GAME_ID),
              "same title: edit sends normally and updates the destination");
        unsetenv("DM_SAVE_SYNC");
    }

    printf("(8) the game's own folder chosen\n");
    char C[1200], own[1300]; snprintf(C, sizeof C, "%s/mac2/save", root); mkd(C); snprintf(own, sizeof own, "%s/%s", cloud, id);
    snprintf(p, sizeof p, "%s/game.dat", C);
    CHECK(session(C, own, NULL, NULL) == 0 && same(p, "v8"), "<folder>/<title ID> itself as the folder: the save in it comes in");
    snprintf(q, sizeof q, "%s/%s", own, id); CHECK(!exists(q), "and no second <title ID> folder is made inside it");

    printf("(9) old backups go\n");
    snprintf(q, sizeof q, "%s-backups", C);
    for (int i = 0; i < 12; i++) { snprintf(p, sizeof p, "%s/2001-01-01 00.00.%02d local/save", q, i); mkd(p); }
    snprintf(p, sizeof p, "%s/2001-01-01 00.00.00 cloud", q); mkd(p); snprintf(p, sizeof p, "%s/my copy", q); mkd(p);
    snprintf(p, sizeof p, "%s/2001-01-01 00.00.00 local 2", q); mkd(p);
    CHECK(session(B, cloud, "game.dat", "v9") == 0 && cloud_has(cf, root, "game.dat", "v9"), "the iPhone saves again");
    snprintf(p, sizeof p, "%s/game.dat", C);
    CHECK(session(C, own, NULL, NULL) == 0 && same(p, "v9"), "the second Mac brings it in, keeping its own");
    int locals = 0; DIR *d = opendir(q); struct dirent *e;
    while (d && (e = readdir(d))) { size_t l = strlen(e->d_name); locals += l > 6 && (!strcmp(e->d_name + l - 6, " local") || strstr(e->d_name, " local ")); }
    if (d) closedir(d);
    backup_of(C, "local", back, sizeof back); snprintf(u, sizeof u, "%s/save/game.dat", back);
    CHECK(locals == 10 && same(u, "v8"), "10 local backups stay, the new one among them (%d)", locals);
    snprintf(p, sizeof p, "%s/2001-01-01 00.00.00 local 2", q); snprintf(u, sizeof u, "%s/2001-01-01 00.00.02 local", q);
    char u2[1400]; snprintf(u2, sizeof u2, "%s/2001-01-01 00.00.03 local", q);
    CHECK(!exists(p) && !exists(u) && exists(u2), "the four oldest went (00, 00 2, 01, 02)");
    snprintf(p, sizeof p, "%s/2001-01-01 00.00.00 cloud", q); snprintf(u, sizeof u, "%s/my copy", q);
    CHECK(exists(p) && exists(u), "the other side's backups and a folder of the player's stay");

    printf("(10) the Mac launcher's DM_SAVE with a slash after it\n");
    snprintf(p, sizeof p, "%s/game.dat", C); put(p, "v10");
    snprintf(u, sizeof u, "%s/", C); setenv("DM_SAVE_SYNC", own, 1);
    CHECK(launcher_send(u, 0) == 1 && cloud_has(cf, root, "game.dat", "v10"), "it goes out");
    snprintf(p, sizeof p, "%s/.sync", C); CHECK(!exists(p), "and the sync state is beside the save, not inside it");
    unsetenv("DM_SAVE_SYNC");
    }

    if (shard < 0 || shard == 2) {
    printf("(11) the cloud cannot be read at the start\n");
    char M[1200], N[1200], P2[1200], cloud2[1200], cf2[1400];
    snprintf(M, sizeof M, "%s/mac3/save", root); snprintf(N, sizeof N, "%s/mac4/save", root); snprintf(P2, sizeof P2, "%s/iphone2/save", root);
    snprintf(cloud2, sizeof cloud2, "%s/iCloud Drive/Other Saves", root); mkd(M); mkd(N); mkd(P2); mkd(cloud2);
    snprintf(cf2, sizeof cf2, "%s/%s/save.dmsync", cloud2, id);
    snprintf(p, sizeof p, "%s/game.dat", M); put(p, "m1");
    CHECK(session(M, cloud2, NULL, NULL) == 0 && session(P2, cloud2, "game.dat", "p1") == 0 && cloud_has(cf2, root, "game.dat", "p1"), "the Mac sends m1, the iPhone brings it in and sends p1");
    CHECK(run(M, cloud2, "game.dat", "m2", NULL, cf2, LATE) == NOT_SENT && same(p, "m2") && cloud_has(cf2, root, "game.dat", "p1") && !backups(M, "cloud"),
          "the Mac starts before the cloud's save can be read and saves m2: the iPhone's p1 stays in the cloud, nothing is moved into the Mac's backups");
    setenv("DM_SAVE_SYNC", cloud2, 1);
    CHECK(launcher_send(M, 0) == 0 && cloud_has(cf2, root, "game.dat", "p1"), "nor does the Mac launcher's send after the host replace it");
    unsetenv("DM_SAVE_SYNC");
    CHECK(run(M, cloud2, "game.dat", "m3", "offline", cf2, UNREADABLE) == NOT_SENT && same(p, "m3") && cloud_has(cf2, root, "game.dat", "p1"),
          "the player plays offline with the cloud unreadable all along: m3 is played, nothing is sent");
    CHECK(run(M, cloud2, NULL, NULL, choice_of("cloud", cf2), NULL, READABLE) == 0 && same(p, "p1"), "with the cloud back, the player chooses the iPhone's: it comes in");
    backup_of(M, "local", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
    CHECK(*back && same(q, "m3"), "and the Mac's m3 is kept (%s)", back);
    // Offline session must never send even when the cloud folder is empty or becomes readable during play, on both sender and Mac post-exit paths
    {   char OF[1200], ocloud[1200], ocf[1400], op[1400];
        snprintf(OF, sizeof OF, "%s/offline_fresh/save", root); snprintf(ocloud, sizeof ocloud, "%s/iCloud Drive/Offline Fresh", root);
        mkd(OF); mkd(ocloud); snprintf(ocf, sizeof ocf, "%s/%s/save.dmsync", ocloud, id);
        snprintf(op, sizeof op, "%s/game.dat", OF); put(op, "seed");
        CHECK(run(OF, ocloud, "game.dat", "off1", "offline", NULL, READABLE) == NOT_SENT && same(op, "off1") && !exists(ocf),
              "offline session with fresh cloud: local save intact, flush reports unsent, no cloud file created");
        backup_of(OF, "start", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
        CHECK(*back && same(q, "seed"), "offline session still keeps the normal start backup (%s)", back);
        setenv("DM_SAVE_SYNC", ocloud, 1); setenv("DM_SAVE_SYNC_CHOICE", "offline", 1);
        CHECK(launcher_send(OF, 0) == 0 && !exists(ocf),
              "offline post-exit sender reports unsent and creates no cloud file");
        unsetenv("DM_SAVE_SYNC_CHOICE"); unsetenv("DM_SAVE_SYNC");
        CHECK(run(OF, ocloud, NULL, NULL, "ask", NULL, READABLE) == 0 && same(op, "off1") && cloud_has(ocf, root, "game.dat", "off1"),
              "following ordinary launch compares and sends the offline save");
        // Previously synced cloud that becomes readable during play: offline still suppresses sending, next ordinary launch syncs
        CHECK(run(M, cloud2, "game.dat", "m4", "offline", cf2, LATE) == NOT_SENT && same(p, "m4") && cloud_has(cf2, root, "game.dat", "p1"),
              "offline session on previously synced save whose cloud becomes readable during play: unsent, cloud untouched");
        setenv("DM_SAVE_SYNC", cloud2, 1); setenv("DM_SAVE_SYNC_CHOICE", "offline", 1);
        CHECK(launcher_send(M, 0) == 0 && cloud_has(cf2, root, "game.dat", "p1"),
              "offline post-exit sender leaves previously synced cloud untouched");
        unsetenv("DM_SAVE_SYNC_CHOICE"); unsetenv("DM_SAVE_SYNC");
        CHECK(run(M, cloud2, NULL, NULL, "ask", NULL, READABLE) == 0 && same(p, "m4") && cloud_has(cf2, root, "game.dat", "m4"),
              "following ordinary launch sends the offline progress over the unchanged cloud base");
        // Restore cloud2/M to p1 so later sections see the same state as before
        CHECK(session(P2, cloud2, "game.dat", "p1") == 0 && session(M, cloud2, NULL, NULL) == 0 && cloud_has(cf2, root, "game.dat", "p1"),
              "restore cloud2 to p1 for subsequent checks");
    }

    printf("(12) the first play on a new Mac\n");
    snprintf(p, sizeof p, "%s/game.dat", N);
    CHECK(run(N, cloud2, "game.dat", "n1", NULL, cf2, LATE) == NOT_SENT && same(p, "n1") && cloud_has(cf2, root, "game.dat", "p1"),
          "the new Mac starts before the cloud's save can be read and the game makes a new save: the cloud's progress stays");
    CHECK(run(N, cloud2, NULL, NULL, "ask", NULL, READABLE) == NOT_SENT && same(p, "n1") && cloud_has(cf2, root, "game.dat", "p1"), "its next start, with no choice yet, replaces nothing");
    CHECK(run(N, cloud2, NULL, NULL, choice_of("cloud", cf2), NULL, READABLE) == 0 && same(p, "p1"), "the player chooses the cloud's: it comes in");
    backup_of(N, "local", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
    CHECK(*back && same(q, "n1"), "and the new save is kept (%s)", back);
    CHECK(session(N, cloud2, "game.dat", "n2") == 0 && cloud_has(cf2, root, "game.dat", "n2"), "from then on its saves go out");

    printf("(13) a damaged file in the cloud\n");
    {   char ln13[2048];
        put(cf2, "DMSYNC1\nnot a save");
        CHECK(!launcher_report(N, cloud2, 0, 0, ln13, sizeof ln13) && strstr(ln13, "cloud=0 ") && strstr(ln13, "conflict=0"),
              "a damaged file is not reported as a missing-save conflict (%s)", ln13);
        CHECK(run(N, cloud2, NULL, NULL, "ask", NULL, READABLE) == 0 && cloud_has(cf2, root, "game.dat", "n2"),
              "with a front end that asks, this device's unchanged save replaces the damaged file");
        backup_of(N, "cloud", back, sizeof back); snprintf(q, sizeof q, "%s/save.dmsync", back);
        CHECK(*back && same(q, "DMSYNC1\nnot a save"), "the damaged file is kept (%s)", back);
        unlink(q); rmdir(back);
        put(cf2, "DMSYNC1\nnot a save 2");
        CHECK(session(N, cloud2, "game.dat", "n3") == 0 && cloud_has(cf2, root, "game.dat", "n3"), "this device's save replaces it");
        backup_of(N, "cloud", back, sizeof back); snprintf(q, sizeof q, "%s/save.dmsync", back);
        CHECK(*back && same(q, "DMSYNC1\nnot a save 2"), "the damaged file is kept (%s)", back);
    }
    }

    if (shard < 0 || shard == 1) {
    printf("(14) no front end asks: the newer one wins\n");
    char X[1200], Y[1200], cloud3[1200], cf3[1400];
    snprintf(X, sizeof X, "%s/mac5/save", root); snprintf(Y, sizeof Y, "%s/iphone3/save", root); snprintf(cloud3, sizeof cloud3, "%s/iCloud Drive/Third Saves", root);
    mkd(X); mkd(Y); mkd(cloud3); snprintf(cf3, sizeof cf3, "%s/%s/save.dmsync", cloud3, id);
    snprintf(p, sizeof p, "%s/game.dat", X);
    CHECK(session(Y, cloud3, "game.dat", "y1") == 0 && session(X, cloud3, NULL, NULL) == 0 && same(p, "y1"), "the iPhone sends y1, the Mac brings it in");
    CHECK(session(X, NULL, "game.dat", "x1") == 0, "the Mac plays with sync off");
    set_mtime(p, time(NULL) - 100);
    CHECK(session(Y, cloud3, "game.dat", "y2") == 0 && cloud_has(cf3, root, "game.dat", "y2"), "the iPhone saves and sends a newer save");
    CHECK(session(X, cloud3, NULL, NULL) == 0 && same(p, "y2"), "the Mac starts with sync: the iPhone's newer save comes in");
    backup_of(X, "local", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
    CHECK(*back && same(q, "x1"), "and the Mac's own is kept (%s)", back);
    CHECK(session(Y, cloud3, "game.dat", "y3") == 0 && cloud_has(cf3, root, "game.dat", "y3"), "the iPhone saves again");
    CHECK(run(X, cloud3, "game.dat", "x2", NULL, cf3, LATE) == NOT_SENT && same(p, "x2") && cloud_has(cf3, root, "game.dat", "y3") && !backups(X, "cloud"),
          "the Mac starts before the cloud's save can be read and saves x2: not sent that session");
    CHECK(session(X, cloud3, NULL, NULL) == 0 && same(p, "x2") && cloud_has(cf3, root, "game.dat", "x2"), "its next start finds its save the newer one: it goes out");
    backup_of(X, "cloud", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
    CHECK(*back && same(q, "y3"), "and the iPhone's save it replaced is kept on the Mac (%s)", back);

    printf("(15) the report a front end reads before it plays\n");
    char R1[1200], R2[1200], cloud4[1200], cf4[1400], own4[1400], line[2048];
    snprintf(R1, sizeof R1, "%s/mac6/save", root); snprintf(R2, sizeof R2, "%s/iphone4/save", root);
    snprintf(cloud4, sizeof cloud4, "%s/iCloud Drive/Fourth Saves", root); snprintf(own4, sizeof own4, "%s/%s", cloud4, id);
    mkd(R1); mkd(R2); mkd(cloud4); snprintf(cf4, sizeof cf4, "%s/%s/save.dmsync", cloud4, id);
#define REPORT(save, folder) (!launcher_report(save, folder, 0, 0, line, sizeof line) && !strchr(line, '\n'))
    CHECK(!strcmp(dm_save_title(), DM_GAME_ID), "the title the iPhone launcher names the cloud file with is the profile's");
    CHECK(REPORT(R1, cloud4) && strstr(line, "sync=1 cloud=0 ") && strstr(line, "local=- ") && strstr(line, "conflict=0"),
          "no save here, none in the cloud: no conflict, nothing to replace (%s)", line);
    snprintf(p, sizeof p, "%s/game.dat", R1); put(p, "r1-with-progress");
    CHECK(REPORT(R1, cloud4) && strstr(line, "files=1 size=16 ") && strstr(line, "chash=- ") && strstr(line, "conflict=0"),
          "a save here, the cloud's empty: no conflict, the mount sends it (%s)", line);
    CHECK(session(R1, cloud4, NULL, NULL) == 0 && cloud_has(cf4, root, "game.dat", "r1-with-progress"), "the session sends it");
    CHECK(REPORT(R1, cloud4) && strstr(line, "cloud=1 ") && strstr(line, "csize=16 ") && strstr(line, "sametitle=1 ") && strstr(line, "conflict=0") && !strstr(line, "cdevice=- "),
          "the same save here and in the cloud: no conflict, the cloud's device named (%s)", line);
    CHECK(REPORT(R1, own4) && strstr(line, "cloud=1 ") && strstr(line, "csize=16 "),
          "the game's own folder chosen as the folder: the same file as the mount's (%s)", line);
    snprintf(p, sizeof p, "%s/game.dat", R2);
    CHECK(REPORT(R2, cloud4) && strstr(line, "local=- ") && strstr(line, "cfiles=1 ") && strstr(line, "conflict=0"),
          "the cloud has one and this device none: it comes in, no conflict (%s)", line);
    CHECK(session(R2, cloud4, NULL, NULL) == 0 && same(p, "r1-with-progress"), "and the session brings it in");
    CHECK(session(R2, NULL, "game.dat", "r2") == 0 && same(p, "r2"), "the iPhone plays with sync off and saves r2");
    set_mtime(p, time(NULL) - 100);
    CHECK(session(R1, cloud4, "game.dat", "r3-more-progress") == 0 && cloud_has(cf4, root, "game.dat", "r3-more-progress"), "then the Mac saves more and sends it");
    snprintf(p, sizeof p, "%s/game.dat", R2); put(p, "new"); set_mtime(p, time(NULL) + 45);
    // the cloud's save was sent from this machine, so its device is this machine's model, as save_sync.c names it: a GitHub runner, a virtual machine, is "VirtualMac2,1"
    char model[64] = "", want[96]; size_t mlen = sizeof model;
    if (sysctlbyname("hw.model", model, &mlen, NULL, 0) || !model[0]) snprintf(model, sizeof model, "unknown");
    snprintf(want, sizeof want, "cdevice=%s ", model);
    CHECK(REPORT(R2, cloud4) && strstr(line, "conflict=1") && strstr(line, "cfiles=1 ") && strstr(line, want),
          "both changed: the report says conflict, with the cloud's device (%s)", line);
    CHECK(strstr(line, " pull=0") != NULL, "no pull pending (%s)", line);
    {   // a pull that did not finish: what is in place may be half the cloud's, so no comparison is offered; the start's mount puts this device's save back first
        char J[1300]; snprintf(J, sizeof J, "%s.pull", R2); put(J, "kept\t\nfolder\t0\t1\t0\t0\nfolder\t1\t0\t0\t0\n");
        CHECK(REPORT(R2, cloud4) && strstr(line, " pull=1") && strstr(line, "conflict=0"), "a pending pull: said so, and no conflict offered (%s)", line);
        unlink(J);
    }
    {   // the incident of the PR: the new game's save is the newer by date, so the player needs the sizes to tell them apart
        char *cs = strstr(line, "csaved="), *sv = strstr(line, " saved=");
        CHECK(cs && sv && atoll(sv + 7) > atoll(cs + 7) && strstr(line, " size=3 ") && strstr(line, "csize=16 "),
              "this device's date is the newer, its save the smaller (%s)", line);
    }
    chmod(cf4, 0);
    CHECK(REPORT(R2, cloud4) && strstr(line, "cloud=-1 ") && strstr(line, "chash=- ") && strstr(line, "conflict=0"),
          "the cloud cannot be read: said so, and no conflict to offer (%s)", line);
    chmod(cf4, 0644);
    CHECK(REPORT(R2, "0") && strstr(line, "sync=0 cloud=0 ") && !strstr(line, "local=- ") && strstr(line, "conflict=0"),
          "sync off: the local save alone is reported (%s)", line);
    setenv("DM_SAVE_SYNC", cloud4, 1);
    CHECK(REPORT(R2, NULL) && strstr(line, "conflict=1"), "no folder given: DM_SAVE_SYNC's, as the mount reads it (%s)", line);
    unsetenv("DM_SAVE_SYNC");
    CHECK(REPORT(R2, NULL) && strstr(line, "sync=0 "), "and with no DM_SAVE_SYNC, sync is off (%s)", line);
    snprintf(q, sizeof q, "%s.sync-tmp", R2);
    CHECK(access(q, F_OK), "the reports leave no files behind");
#undef REPORT

    {   // (15) a pull's journal the start cannot put back (this device's folder is neither in place nor in the backups it names): the game's save mount stops rather than
        // play on, commit and send a half-replaced save; the save and the journal are left as they were. With the journal gone, the mount goes on
        char S15[1200], J[1300], A[1300]; snprintf(S15, sizeof S15, "%s/s15/save", root); mkd(S15);
        snprintf(A, sizeof A, "%s/a", S15); put(A, "mine");
        snprintf(J, sizeof J, "%s.pull", S15); put(J, "kept\t/nonexistent/backup\nfolder\t0\t2\t1\t1\nfolder\t1\t0\t0\t0\n");
        CHECK(session(S15, NULL, NULL, NULL) != 0, "(15) the save mount stops");
        CHECK(same(A, "mine") && exists(J), "(15) the save and the journal are left as they were");
        unlink(J);
        CHECK(session(S15, NULL, NULL, NULL) == 0 && same(A, "mine"), "(15) with no journal the mount goes on");
    }

    printf("(16) a save folder that cannot be read is not an empty one\n");
    {   char U[1200], UD[1300], cloud5[1200], cf5[1400], into[1300];
        snprintf(U, sizeof U, "%s/mac7/save", root); snprintf(UD, sizeof UD, "%s_device", U);
        snprintf(cloud5, sizeof cloud5, "%s/iCloud Drive/Fifth Saves", root); snprintf(cf5, sizeof cf5, "%s/%s/save.dmsync", cloud5, id);
        mkd(U); mkd(UD); mkd(cloud5);
        snprintf(p, sizeof p, "%s/game.dat", U); put(p, "a1"); snprintf(q, sizeof q, "%s/dev.dat", UD); put(q, "d1");
        static int peek;   // the cloud's device save, unpacked into a folder of its own
#define CLOUD_DEVICE(value) (snprintf(into, sizeof into, "%s/peek16-%d", root, peek++), mkd(into), !ss_read(cf5, into, &m) && \
                             (snprintf(q, sizeof q, "%s/save_device/dev.dat", into), same(q, value)))
        CHECK(session(U, cloud5, NULL, NULL) == 0 && cloud_has(cf5, root, "game.dat", "a1") && CLOUD_DEVICE("d1"), "the Mac sends both saves, the game's and the device's");
        put(p, "a2"); chmod(UD, 0);
        setenv("DM_SAVE_SYNC", cloud5, 1);
        CHECK(launcher_send(U, 0) == 0, "the game's save changed and the device save cannot be read: the launcher does not send");
        CHECK(cloud_has(cf5, root, "game.dat", "a1") && CLOUD_DEVICE("d1"), "the cloud keeps both, the device save included");
        CHECK(session(U, cloud5, NULL, NULL) == 0 && cloud_has(cf5, root, "game.dat", "a1") && CLOUD_DEVICE("d1"), "a start does not send either (sync is off for that session)");
        chmod(UD, 0755);
        CHECK(launcher_send(U, 0) == 1 && cloud_has(cf5, root, "game.dat", "a2") && CLOUD_DEVICE("d1"), "readable again: both go out");
        unsetenv("DM_SAVE_SYNC");
#undef CLOUD_DEVICE
    }
    }

    if (shard < 0 || shard == 3) {
    printf("(17) no save in the cloud, though this device synced one there\n");
    {   char W[1200], V[1200], cloud6[1200], cf6[1400], hid[1500], ln6[2048];
        snprintf(W, sizeof W, "%s/iphone5/save", root); snprintf(V, sizeof V, "%s/mac8/save", root);
        snprintf(cloud6, sizeof cloud6, "%s/iCloud Drive/Sixth Saves", root); snprintf(cf6, sizeof cf6, "%s/%s/save.dmsync", cloud6, id); snprintf(hid, sizeof hid, "%s.hidden", cf6);
        mkd(W); mkd(V); mkd(cloud6);
        snprintf(p, sizeof p, "%s/game.dat", W); put(p, "w1-old");
        CHECK(session(W, cloud6, NULL, NULL) == 0 && cloud_has(cf6, root, "game.dat", "w1-old"), "the iPhone sends w1-old");
        CHECK(session(V, cloud6, NULL, NULL) == 0 && session(V, cloud6, "game.dat", "v2-progress") == 0 && cloud_has(cf6, root, "game.dat", "v2-progress"),
              "the Mac brings it in, plays on and sends v2-progress");
        rename(cf6, hid);   // the iPhone's app reinstalled, the folder picked again: iCloud has not listed the Mac's file on the iPhone yet
        CHECK(!launcher_report(W, cloud6, 0, 0, ln6, sizeof ln6) && strstr(ln6, "cloud=0 ") && strstr(ln6, "conflict=1") && strstr(ln6, "chash=- "),
              "the report: no cloud save, and a conflict to ask about (%s)", ln6);
        CHECK(run(W, cloud6, NULL, NULL, "ask", NULL, READABLE) == 0 && same(p, "w1-old") && !exists(cf6),
              "the start with a front end that asks: plays this device's, sends nothing over the cloud it could not see");
        CHECK(run(W, cloud6, "game.dat", "w2", "offline", NULL, READABLE) == NOT_SENT && same(p, "w2") && !exists(cf6), "nor does a save during a game played without sending");
        setenv("DM_SAVE_SYNC", cloud6, 1);
        CHECK(launcher_send(W, 0) == 0 && !exists(cf6), "nor the Mac-style send after the host");
        unsetenv("DM_SAVE_SYNC");
        rename(hid, cf6);   // iCloud lists it
        CHECK(cloud_has(cf6, root, "game.dat", "v2-progress"), "the Mac's progress is still the cloud's");
        CHECK(run(W, cloud6, NULL, NULL, "ask", NULL, READABLE) == NOT_SENT && same(p, "w2") && cloud_has(cf6, root, "game.dat", "v2-progress"),
              "the next start sees it: both changed, nothing replaced until the player chooses");
        CHECK(run(W, cloud6, NULL, NULL, choice_of("cloud", cf6), NULL, READABLE) == 0 && same(p, "v2-progress"), "the player chooses the cloud's: it comes in");
        rename(cf6, hid);
        put(p, "w3");
        CHECK(run(W, cloud6, NULL, NULL, "local:none", NULL, READABLE) == 0 && cloud_has(cf6, root, "game.dat", "w3"), "the player's local:none: this device's save is sent");
        unlink(hid); unlink(cf6); put(p, "w4");   // the cloud's file removed for good, and this device saves on
        CHECK(session(W, cloud6, NULL, NULL) == 0 && cloud_has(cf6, root, "game.dat", "w4"), "no front end asks: sent, as before");
    }
    printf("(18) conflict cloud backup rotates to newest 10 and keeps user folders\n");
    {   char K[1200], L[1200], cloud7[1200], cf7[1400], bdir[1300];
        snprintf(K, sizeof K, "%s/mac9/save", root); snprintf(L, sizeof L, "%s/iphone6/save", root);
        snprintf(cloud7, sizeof cloud7, "%s/iCloud Drive/Seventh Saves", root); mkd(K); mkd(L); mkd(cloud7);
        snprintf(cf7, sizeof cf7, "%s/%s/save.dmsync", cloud7, id);
        snprintf(p, sizeof p, "%s/game.dat", K); put(p, "k0");
        CHECK(session(K, cloud7, NULL, NULL) == 0 && session(L, cloud7, "game.dat", "l1") == 0, "Mac sends k0 and iPhone advances cloud to l1");
        CHECK(session(K, NULL, "game.dat", "k1") == 0, "Mac diverges offline with k1");
        snprintf(bdir, sizeof bdir, "%s-backups", K);
        for (int i = 1; i <= 10; i++) {
            char mark[32];
            snprintf(p, sizeof p, "%s/2001-01-01 00.00.%02d cloud/save", bdir, i); mkd(p);
            snprintf(p, sizeof p, "%s/2001-01-01 00.00.%02d cloud/save/mark.txt", bdir, i);
            snprintf(mark, sizeof mark, "old-%02d", i); put(p, mark);
        }
        snprintf(p, sizeof p, "%s/player-folder", bdir); mkd(p);
        snprintf(p, sizeof p, "%s/player-folder/keep.txt", bdir); put(p, "mine");
        CHECK(run(K, cloud7, NULL, NULL, choice_of("local", cf7), NULL, READABLE) == 0 && cloud_has(cf7, root, "game.dat", "k1"),
              "local choice backs up cloud save and sends k1");
        int clouds = 0; DIR *bd = opendir(bdir); struct dirent *be;
        while (bd && (be = readdir(bd))) {
            size_t l = strlen(be->d_name);
            clouds += l > 6 && (!strcmp(be->d_name + l - 6, " cloud") || strstr(be->d_name, " cloud "));
        }
        if (bd) closedir(bd);
        backup_of(K, "cloud", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
        snprintf(p, sizeof p, "%s/2001-01-01 00.00.01 cloud", bdir);
        snprintf(u, sizeof u, "%s/2001-01-01 00.00.02 cloud/save/mark.txt", bdir);
        char userf[1400]; snprintf(userf, sizeof userf, "%s/player-folder/keep.txt", bdir);
        CHECK(clouds == 10 && *back && same(q, "l1") && !exists(p) && same(u, "old-02") && same(userf, "mine"),
              "exactly 10 completed cloud backups stay with l1 published, oldest pruned and user folder intact (%d)", clouds);
    }
    printf("(19) a copy of the save at each start\n");
    {
        char S[1200], E[1200], W[1200], O[1200], cloud8[1200];
        snprintf(S, sizeof S, "%s/start-a/save", root); snprintf(E, sizeof E, "%s/start-empty/save", root);
        snprintf(W, sizeof W, "%s/start-ro/save", root); snprintf(O, sizeof O, "%s/start-off/save", root);
        snprintf(cloud8, sizeof cloud8, "%s/iCloud Drive/Eighth Saves", root);
        mkd(S); mkd(E); mkd(W); mkd(O); mkd(cloud8);
        snprintf(p, sizeof p, "%s/game.dat", S); put(p, "s1");
        snprintf(p, sizeof p, "%s_device", S); mkd(p); snprintf(p, sizeof p, "%s_device/dev.dat", S); put(p, "d1");
        CHECK(session(S, NULL, NULL, NULL) == 0 && backups(S, "start") == 1, "a start with a save and sync off makes one copy (%d)", backups(S, "start"));
        backup_of(S, "start", back, sizeof back);
        snprintf(q, sizeof q, "%s/save/game.dat", back); snprintf(u, sizeof u, "%s/save_device/dev.dat", back);
        char hf[1500]; snprintf(hf, sizeof hf, "%s/.hash", back);
        CHECK(*back && same(q, "s1") && same(u, "d1") && exists(hf), "it holds the save, device save, and cached .hash (%s)", back);
        CHECK(session(S, NULL, "game.dat", "s2") == 0 && backups(S, "start") == 1, "the next start, save unchanged: no copy, though the game then saves (%d)", backups(S, "start"));
        CHECK(session(S, NULL, NULL, NULL) == 0 && backups(S, "start") == 2, "the start after it, save changed: one more (%d)", backups(S, "start"));
        backup_of(S, "start", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
        CHECK(*back && same(q, "s2"), "the newest holds what the game saved (%s)", back);
        snprintf(p, sizeof p, "%s/game.dat", S); CHECK(same(p, "s2"), "the save itself is untouched");
        CHECK(session(E, NULL, NULL, NULL) == 0, "a first start with no save");
        snprintf(q, sizeof q, "%s-backups", E); CHECK(!exists(q), "makes no copy");
        snprintf(p, sizeof p, "%s/game.dat", O); put(p, "opt-out");
        setenv("DM_SAVE_BACKUPS", "0", 1);
        CHECK(session(O, NULL, NULL, NULL) == 0, "DM_SAVE_BACKUPS=0 mounts normally");
        unsetenv("DM_SAVE_BACKUPS");
        snprintf(q, sizeof q, "%s-backups", O); CHECK(!exists(q), "DM_SAVE_BACKUPS=0 creates no backups folder");
        snprintf(q, sizeof q, "%s-backups", S);
        for (int i = 0; i < 12; i++) { snprintf(p, sizeof p, "%s/2001-01-01 00.00.%02d start/save", q, i); mkd(p); }
        snprintf(p, sizeof p, "%s/2001-01-01 00.00.00 local", q); mkd(p);
        snprintf(p, sizeof p, "%s/2001-01-01 00.00.00 cloud", q); mkd(p);
        snprintf(p, sizeof p, "%s/my copy", q); mkd(p);
        snprintf(p, sizeof p, "%s/game.dat", S); put(p, "s3");
        CHECK(session(S, NULL, NULL, NULL) == 0 && backups(S, "start") == 10, "with 14 start copies already there, a new one leaves the newest 10 (%d)", backups(S, "start"));
        snprintf(p, sizeof p, "%s/2001-01-01 00.00.04 start", q); snprintf(u, sizeof u, "%s/2001-01-01 00.00.05 start", q);
        CHECK(!exists(p) && exists(u), "the five oldest went (00 to 04)");
        snprintf(p, sizeof p, "%s/2001-01-01 00.00.00 local", q); snprintf(u, sizeof u, "%s/2001-01-01 00.00.00 cloud", q);
        char u3[1400]; snprintf(u3, sizeof u3, "%s/my copy", q);
        CHECK(exists(p) && exists(u) && exists(u3), "sync's backups and a folder of the player's stay");
        snprintf(p, sizeof p, "%s/game.dat", W); put(p, "w1");
        snprintf(q, sizeof q, "%s-backups", W); mkd(q); chmod(q, 0555);
        CHECK(session(W, NULL, "game.dat", "w2") == 0 && backups(W, "start") == 0, "an unwritable backups folder makes no copy and still lets the game mount, save and commit");
        chmod(q, 0755);
        snprintf(p, sizeof p, "%s/game.dat", W); CHECK(same(p, "w2"), "what it saved is in the save");
        snprintf(p, sizeof p, "%s/game.dat", W); put(p, "w3");
        CHECK(session(W, cloud8, NULL, NULL) == 0 && session(E, cloud8, NULL, NULL) == 0, "with sync on, one device sends w3 and another brings it in");
        snprintf(p, sizeof p, "%s/game.dat", E);
        backup_of(E, "start", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
        CHECK(same(p, "w3") && *back && same(q, "w3") && !backups(E, "local"), "the start copy is the save the game starts from, the cloud's (%s)", back);
        snprintf(p, sizeof p, "%s/game.dat", W); put(p, "w4"); snprintf(p, sizeof p, "%s/game.dat", E); put(p, "e1"); set_mtime(p, time(NULL) - 100);
        CHECK(session(W, cloud8, NULL, NULL) == 0 && session(E, cloud8, NULL, NULL) == 0, "both change; the newer, from the other device, comes in");
        backup_of(E, "local", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
        snprintf(u, sizeof u, "%s/game.dat", E);
        CHECK(same(u, "w4") && *back && same(q, "e1"), "sync still keeps this device's own save as a local backup (%s)", back);
        backup_of(E, "start", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
        CHECK(*back && same(q, "w4") && backups(E, "start") == 2, "and the start copy holds the save it brought in (%d)", backups(E, "start"));
        {   // a pull cut short after its swap: the next start puts this device's save back, then copies it
            char P19[1200], K19[1300], KS19[1400], J19[1300]; struct stat st19;
            snprintf(P19, sizeof P19, "%s/start-pull/save", root); mkd(P19); snprintf(p, sizeof p, "%s/game.dat", P19); put(p, "cloud");
            snprintf(K19, sizeof K19, "%s-backups/2001-01-01 00.00.00 local", P19); snprintf(KS19, sizeof KS19, "%s/save", K19); mkd(KS19);
            snprintf(p, sizeof p, "%s/game.dat", KS19); put(p, "mine"); stat(KS19, &st19);
            snprintf(J19, sizeof J19, "%s.pull", P19); FILE *jf = fopen(J19, "w");
            fprintf(jf, "kept\t%s\nfolder\t0\t2\t%llu\t%llu\nfolder\t1\t0\t0\t0\n", K19, (unsigned long long)st19.st_dev, (unsigned long long)st19.st_ino); fclose(jf);
            CHECK(session(P19, NULL, NULL, NULL) == 0 && !exists(J19), "a pull cut short: the next start puts this device's save back and mounts it");
            snprintf(p, sizeof p, "%s/game.dat", P19); backup_of(P19, "start", back, sizeof back); snprintf(q, sizeof q, "%s/save/game.dat", back);
            CHECK(same(p, "mine") && *back && same(q, "mine") && backups(P19, "start") == 1, "the start copy is this device's save put back, not the cloud's half (%s)", back);
        }
        {   // a save the mount refuses is not copied; once the journal is gone, the mount goes on and copies
            char P20[1200], J20[1300]; snprintf(P20, sizeof P20, "%s/start-refuse/save", root); mkd(P20); snprintf(p, sizeof p, "%s/game.dat", P20); put(p, "half");
            snprintf(J20, sizeof J20, "%s.pull", P20); put(J20, "kept\t/nonexistent/backup\nfolder\t0\t2\t1\t1\nfolder\t1\t0\t0\t0\n");
            CHECK(session(P20, NULL, NULL, NULL) != 0 && backups(P20, "start") == 0, "a journal that cannot be put back: the mount stops, and no start copy (%d)", backups(P20, "start"));
            put(J20, "not a journal\n");
            CHECK(session(P20, NULL, NULL, NULL) != 0 && backups(P20, "start") == 0, "a journal that cannot be read: the same (%d)", backups(P20, "start"));
            unlink(J20);
            CHECK(session(P20, NULL, NULL, NULL) == 0 && backups(P20, "start") == 1, "with no journal the mount goes on and copies the save (%d)", backups(P20, "start"));
        }
    }
    printf("(20) save capacity records round-trip, capacity-only change, backups, and older-bundle restore\n");
    {
        char croot[1200], nacp_path[1300], src[1300], dst1[1300], dst2[1300], dst3[1300], devonly[1300], bnd[1300];
        snprintf(croot, sizeof croot, "%s/cap", root); mkd(croot);
        snprintf(nacp_path, sizeof nacp_path, "%s/control.nacp", croot);
        static uint8_t cnacp[0x4000]; memset(cnacp, 0, sizeof cnacp);
        const int64_t acc_base[2] = {62 << 20, 1 << 20}, dev_base[2] = {32 << 20, 2 << 20};
        const int64_t acc_max[2] = {128 << 20, 8 << 20}, dev_max[2] = {64 << 20, 4 << 20};
        memcpy(cnacp + 0x3080, acc_base, sizeof acc_base); memcpy(cnacp + 0x3090, dev_base, sizeof dev_base);
        memcpy(cnacp + 0x3148, acc_max, sizeof acc_max);   memcpy(cnacp + 0x3158, dev_max, sizeof dev_max);
        FILE *nf = fopen(nacp_path, "wb"); fwrite(cnacp, 1, sizeof cnacp, nf); fclose(nf);
        setenv("DM_CONTROL_NACP", nacp_path, 1);
        const uint64_t uid1[2] = {DM_UID0, DM_UID1};
        int64_t sz = -1, jrn = -1;

        // Account extension (96/4) + progress file round-trips through ss_pack/ss_read without inventing a device record
        snprintf(src, sizeof src, "%s/src/save", croot); mkd(src);
        snprintf(p, sizeof p, "%s/progress.dat", src); put(p, "slot1"); set_mtime(p, 1000000100);
        ss_meta m0, m1, mdev;
        CHECK(!ss_scan(src, &m0) && m0.files == 1, "cap: initial scan before extend");
        CHECK(extend_start(src, NULL, NULL, 0, 96, 4, 0) == 0, "cap: extend account save to 96/4 MiB");
        CHECK(!ss_scan(src, &m1) && m1.files == 1 && m1.bytes == m0.bytes && strcmp(m1.hash, m0.hash) != 0,
              "cap: account capacity-only change alters hash without changing file count or bytes");
        snprintf(bnd, sizeof bnd, "%s/acc.dmsync", croot);
        CHECK(!ss_pack(src, DM_GAME_ID, bnd, &m2) && !strcmp(m2.hash, m1.hash), "cap: pack account-extended save");
        snprintf(dst1, sizeof dst1, "%s/dst1", croot); mkd(dst1);
        CHECK(!ss_read(bnd, dst1, &m2) && !strcmp(m2.hash, m1.hash) && m2.files == 1, "cap: restore into fresh directory");
        snprintf(p, sizeof p, "%s/save", dst1); setenv("DM_SAVE", p, 1);
        snprintf(q, sizeof q, "%s/save/progress.dat", dst1);
        CHECK(same(q, "slot1") && h_fs_SaveSize(&sz, &jrn, uid1) == RES_OK && sz == (96 << 20) && jrn == (4 << 20),
              "cap: restored account save keeps progress file and 96/4 MiB capacity");
        CHECK(h_fs_DeviceSaveSize(&sz, &jrn) == RES_OK && sz == (32 << 20) && jrn == (2 << 20),
              "cap: device capacity stays at declared 32/2 MiB base when not extended");
        CHECK(!ss_scan(p, &m2) && !strcmp(m2.hash, m1.hash), "cap: restored directory scans to the same hash");

        // Independent device extension (48/4) even with no save_device/ directory (ACNH layout)
        CHECK(extend_start(src, NULL, NULL, -1, 48, 4, 0) == 0, "cap: extend device save to 48/4 MiB");
        CHECK(!ss_scan(src, &mdev) && mdev.files == 1 && strcmp(mdev.hash, m1.hash) != 0,
              "cap: device capacity-only change alters hash independently");
        snprintf(bnd, sizeof bnd, "%s/both.dmsync", croot);
        CHECK(!ss_pack(src, DM_GAME_ID, bnd, &m2) && !strcmp(m2.hash, mdev.hash), "cap: pack account+device extended save");
        snprintf(dst2, sizeof dst2, "%s/dst2", croot); mkd(dst2);
        CHECK(!ss_read(bnd, dst2, &m2) && !strcmp(m2.hash, mdev.hash), "cap: restore account+device capacities");
        snprintf(p, sizeof p, "%s/save", dst2); setenv("DM_SAVE", p, 1);
        CHECK(h_fs_SaveSize(&sz, &jrn, uid1) == RES_OK && sz == (96 << 20) && jrn == (4 << 20) &&
              h_fs_DeviceSaveSize(&sz, &jrn) == RES_OK && sz == (48 << 20) && jrn == (4 << 20),
              "cap: account (96/4) and device (48/4) capacities round-trip independently without save_device dir");

        // Device-only extension (no account .size) round-trips without affecting account size
        snprintf(devonly, sizeof devonly, "%s/devonly/save", croot); mkd(devonly);
        snprintf(p, sizeof p, "%s/island.dat", devonly); put(p, "island");
        CHECK(extend_start(devonly, NULL, NULL, -1, 48, 4, 0) == 0, "cap: device-only extend");
        snprintf(bnd, sizeof bnd, "%s/devonly.dmsync", croot);
        CHECK(!ss_pack(devonly, DM_GAME_ID, bnd, &m2), "cap: pack device-only extended save");
        snprintf(dst3, sizeof dst3, "%s/dst3", croot); mkd(dst3);
        CHECK(!ss_read(bnd, dst3, &m2), "cap: restore device-only extended save");
        snprintf(p, sizeof p, "%s/save", dst3); setenv("DM_SAVE", p, 1);
        CHECK(h_fs_SaveSize(&sz, &jrn, uid1) == RES_OK && sz == (62 << 20) && jrn == (1 << 20) &&
              h_fs_DeviceSaveSize(&sz, &jrn) == RES_OK && sz == (48 << 20) && jrn == (4 << 20),
              "cap: device-only extension keeps account at 62/1 base and restores device 48/4");

        // Malformed type-3 bundles are refused by ss_read (0-file bundle with size entry, bad path, invalid payload)
        {
            uint8_t hdr[144] = {0}, h[24] = {3}; uint32_t ver = 1, n = 1; uint16_t pl = 9; uint64_t esz = 18;
            memcpy(hdr, "DMSYNC1\n", 8); memcpy(hdr + 8, &ver, 4); memcpy(hdr + 12, &n, 4);
            memcpy(h + 2, &pl, 2); memcpy(h + 8, &esz, 8);
            snprintf(p, sizeof p, "%s/bad-size-only.dmsync", croot);
            FILE *bf = fopen(p, "wb");
            fwrite(hdr, 1, sizeof hdr, bf); fwrite(h, 1, sizeof h, bf); fwrite("save.size", 1, 9, bf); fwrite("100663296 4194304\n", 1, 18, bf); fwrite("DMSYNCE\n", 1, 8, bf); fclose(bf);
            CHECK(ss_read(p, NULL, &m2) != 0, "cap: type-3 size record with 0 save files is refused");
            snprintf(p, sizeof p, "%s/bad-size-path.dmsync", croot);
            pl = 10; memcpy(h + 2, &pl, 2);
            bf = fopen(p, "wb");
            fwrite(hdr, 1, sizeof hdr, bf); fwrite(h, 1, sizeof h, bf); fwrite("other.size", 1, 10, bf); fwrite("100663296 4194304\n", 1, 18, bf); fwrite("DMSYNCE\n", 1, 8, bf); fclose(bf);
            CHECK(ss_read(p, NULL, &m2) != 0, "cap: type-3 entry with disallowed path is refused");
        }

        // End-to-end cloud sync + live sender wake on capacity-only extend + start backup + restoring older bundle over existing save
        char CA[1200], CB[1200], ccloud[1200], ccf[1400], older_src[1200], older_bnd[1300];
        snprintf(CA, sizeof CA, "%s/devA/save", croot); snprintf(CB, sizeof CB, "%s/devB/save", croot);
        snprintf(ccloud, sizeof ccloud, "%s/cloud", croot);
        snprintf(ccf, sizeof ccf, "%s/%s/save.dmsync", ccloud, id);
        mkd(CA); mkd(CB); mkd(ccloud);
        snprintf(p, sizeof p, "%s/progress.dat", CA); put(p, "v1");
        CHECK(session(CA, ccloud, NULL, NULL) == 0 && session(CB, ccloud, NULL, NULL) == 0, "cap sync: initial sync of unextended save");
        // Capacity-only extension during live session wakes sender and syncs to cloud without a Commit
        fflush(stdout); fflush(stderr);
        pid_t cp = fork();
        if (!cp) {
            setenv("DM_SAVE", CA, 1); setenv("DM_SAVE_SYNC", ccloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
            int bad = h_fs_MountSave("save", NULL) != RES_OK;
            bad += h_fs_ExtendSave(uid1, 96 << 20, 4 << 20) != RES_OK;
            if (save_sync_flush(10000) != 1) bad += NOT_SENT;
            fflush(stdout); fflush(stderr); _exit(bad);
        }
        int cst = 0; waitpid(cp, &cst, 0);
        CHECK(WIFEXITED(cst) && WEXITSTATUS(cst) == 0, "cap sync: capacity-only ExtendSaveData wakes sender and flushes to cloud");
        // Device B pulls the capacity-only update and preserves it in its start backup
        CHECK(session(CB, ccloud, NULL, NULL) == 0, "cap sync: Device B pulls capacity-only update");
        setenv("DM_SAVE", CB, 1);
        CHECK(h_fs_SaveSize(&sz, &jrn, uid1) == RES_OK && sz == (96 << 20) && jrn == (4 << 20),
              "cap sync: Device B reports restored 96/4 MiB account capacity");
        backup_of(CB, "start", back, sizeof back);
        snprintf(q, sizeof q, "%s/save.size", back);
        CHECK(*back && exists(q) && backups(CB, "start") == 2, "cap sync: start backup records the updated save.size (%d copies)", backups(CB, "start"));
        // Removing .hash still deduplicates via ss_scan (which reads backup's save.size)
        snprintf(q, sizeof q, "%s/.hash", back); unlink(q);
        CHECK(session(CB, NULL, NULL, NULL) == 0 && backups(CB, "start") == 2, "cap sync: start backup deduplicates via ss_scan with save.size");
        // Extending device capacity offline triggers a new start copy on next start (capacity-only change detected)
        CHECK(extend_start(CB, NULL, NULL, -1, 48, 4, 0) == 0, "cap sync: extend device save offline on Device B");
        CHECK(session(CB, NULL, NULL, NULL) == 0 && backups(CB, "start") == 3, "cap sync: device capacity-only change creates a new start backup");
        backup_of(CB, "start", back, sizeof back);
        snprintf(p, sizeof p, "%s/save.size", back); snprintf(q, sizeof q, "%s/save_device.size", back);
        CHECK(*back && exists(p) && exists(q), "cap sync: newest start backup holds both save.size and save_device.size");

        // Restore an older bundle (no .size entries) over Device B (which has both save.size and save_device.size)
        snprintf(older_src, sizeof older_src, "%s/older/save", croot); mkd(older_src);
        snprintf(p, sizeof p, "%s/progress.dat", older_src); put(p, "older-v0");
        snprintf(older_bnd, sizeof older_bnd, "%s/older.dmsync", croot);
        ss_meta m_older;
        CHECK(!ss_pack(older_src, DM_GAME_ID, ccf, &m_older), "cap sync: plant older bundle without size records in cloud");
        CHECK(run(CB, ccloud, NULL, NULL, choice_of("cloud", ccf), NULL, READABLE) == 0,
              "cap sync: pull older bundle over existing save with prior size records");
        setenv("DM_SAVE", CB, 1);
        snprintf(p, sizeof p, "%s.size", CB); snprintf(q, sizeof q, "%s_device.size", CB);
        CHECK(!exists(p) && !exists(q) &&
              h_fs_SaveSize(&sz, &jrn, uid1) == RES_OK && sz == (62 << 20) && jrn == (1 << 20) &&
              h_fs_DeviceSaveSize(&sz, &jrn) == RES_OK && sz == (32 << 20) && jrn == (2 << 20),
              "cap sync: restoring older bundle clears destination's prior size records back to declared base");
        backup_of(CB, "local", back, sizeof back);
        snprintf(p, sizeof p, "%s/save.size", back); snprintf(q, sizeof q, "%s/save_device.size", back);
        CHECK(*back && exists(p) && exists(q), "cap sync: destination's prior size records are preserved in local backup");
        CHECK(!ss_scan(CB, &m2) && !strcmp(m2.hash, m_older.hash), "cap sync: live save hash matches restored older bundle");
        backup_of(CB, "start", back, sizeof back);
        snprintf(p, sizeof p, "%s/save.size", back); snprintf(q, sizeof q, "%s/save_device.size", back);
        CHECK(*back && !exists(p) && !exists(q), "cap sync: start backup of restored older bundle holds no stale size records");

        printf("(20b) ExtendSaveData before the first save mount\n");
        static const struct { const char *what, *choice; int user, ext, jrn; } first[] = {
            {"a front end that asks", "ask", 0, 96, 4},   // the size the cloud's save already has
            {"no front end", NULL, 0, 96, 4},
            {"no front end, larger than the cloud's", NULL, 0, 112, 4},
            {"user 2, not the one picked", "ask", 1, 96, 4},
            {"the device save", NULL, -1, 48, 4},
        };
        for (size_t k = 0; k < sizeof first / sizeof *first; k++) {
            const char *what = first[k].what, *folder = first[k].user < 0 ? "_device" : first[k].user ? "_user2" : "";
            const int user = first[k].user, slot = user < 0 ? 0 : user, was = user < 0 ? 40 : 64, now = user < 0 ? 48 : 96;
            const uint64_t uid[2] = {DM_UID0 + (uint64_t)slot, DM_UID1};
            char R[1300], XA[1310], XB[1310], base[1320], xcloud[1310], xcf[1400], fa[1400], fb[1400], rep[1024] = "", plays[16] = "", holds[16] = ""; ss_meta before, after;
            snprintf(R, sizeof R, "%s/first%zu", croot, k);
            snprintf(XA, sizeof XA, "%s/A", R); mkd(XA); snprintf(XA, sizeof XA, "%s/A/save", R);
            snprintf(XB, sizeof XB, "%s/B", R); mkd(XB); snprintf(XB, sizeof XB, "%s/B/save", R);
            snprintf(xcloud, sizeof xcloud, "%s/cloud", R); mkd(xcloud);
            snprintf(xcf, sizeof xcf, "%s/%s/%s", xcloud, id, slot ? "save_user2.dmsync" : "save.dmsync");
            snprintf(base, sizeof base, "%s%s", XB, slot ? folder : "");
            snprintf(p, sizeof p, "%s%s", XA, folder); mkd(p);
            snprintf(fa, sizeof fa, "%s%s/progress.dat", XA, folder); snprintf(fb, sizeof fb, "%s%s/progress.dat", XB, folder);
            if (slot) for (int d = 0; d < 2; d++) { setenv("DM_SAVE", d ? XB : XA, 1); CHECK(dm_account_create_user(slot) == 0, "extend first, %s: registered on device %c", what, "AB"[d]); }
            // Both devices in step at v1; then A plays on to v2 and extends its save. Only the cloud's save changed since B last synced
            put(fa, "v1"); set_mtime(fa, 1000000000);
            CHECK(extend_start(XA, xcloud, NULL, user, was, 2, 1) == 0 && extend_start(XB, xcloud, NULL, user, was, 2, 1) == 0 && same(fb, "v1"), "extend first, %s: both devices hold v1", what);
            put(fa, "v2"); set_mtime(fa, time(NULL) - 60);
            CHECK(extend_start(XA, xcloud, NULL, user, now, 4, 1) == 0 && !ss_read(xcf, NULL, &before) &&
                  !launcher_report(base, xcloud, slot, 2000, rep, sizeof rep) && strstr(rep, "conflict=0"), "extend first, %s: A sent v2, and B is not in conflict with it", what);
            int w = extend_start(XB, xcloud, first[k].choice, user, first[k].ext, first[k].jrn, 1);
            read_small(fb, plays, sizeof plays);
            CHECK(!strcmp(plays, "v2") && w == 0, "extend first, %s: B plays v2 and is in step with the cloud (plays %s, status %d)", what, plays, w);
            snprintf(p, sizeof p, "%s/peek", R); int whole = !ss_read(xcf, p, &after);
            snprintf(q, sizeof q, "%s/%s/progress.dat", p, user < 0 ? "save_device" : "save"); read_small(q, holds, sizeof holds);
            CHECK(whole && !strcmp(holds, "v2") && !backups(base, "cloud") && (first[k].ext > now || !strcmp(before.hash, after.hash)), "extend first, %s: the cloud still holds v2 (holds %s)", what, holds);
            setenv("DM_SAVE", XB, 1);
            CHECK((user < 0 ? h_fs_DeviceSaveSize(&sz, &jrn) : h_fs_SaveSize(&sz, &jrn, uid)) == RES_OK && sz == (int64_t)first[k].ext << 20 && jrn == (int64_t)first[k].jrn << 20,
                  "extend first, %s: the save has the size the game asked for (%lld MB)", what, (long long)(sz >> 20));
            CHECK(!launcher_report(base, xcloud, slot, 2000, rep, sizeof rep) && strstr(rep, "conflict=0"), "extend first, %s: the next start has nothing to ask", what);
        }
        {   // a device with no save yet, and a cloud save without a size record: the extension the game was told of outlives the mount
            char N[1300], ncloud[1300], ncf[1400];
            snprintf(N, sizeof N, "%s/firstnew/save", croot); snprintf(ncloud, sizeof ncloud, "%s/firstnew/cloud", croot);
            snprintf(ncf, sizeof ncf, "%s/%s", ncloud, id); mkd(ncf); snprintf(ncf, sizeof ncf, "%s/%s/save.dmsync", ncloud, id);
            CHECK(!ss_pack(older_src, DM_GAME_ID, ncf, &m2) && extend_start(N, ncloud, "ask", 0, 96, 4, 1) == 0, "extend first, a new device: the game starts");
            setenv("DM_SAVE", N, 1); snprintf(p, sizeof p, "%s/progress.dat", N);
            CHECK(same(p, "older-v0") && h_fs_SaveSize(&sz, &jrn, uid1) == RES_OK && sz == (96 << 20) && jrn == (4 << 20),
                  "extend first, a new device: the cloud's save came in and the extension stays (%lld MB)", (long long)(sz >> 20));
        }
        {   // a pull cut short after the save's folder moved and before its size record did: put back before the record is written again, or it could never be
            char C[1200], K[1300], KS[1400], J[1300]; struct stat fst, zst;
            snprintf(C, sizeof C, "%s/firstcut/save", croot); mkd(C); snprintf(p, sizeof p, "%s/progress.dat", C); put(p, "cloud");
            snprintf(K, sizeof K, "%s-backups/2001-01-01 00.00.00 local", C); snprintf(KS, sizeof KS, "%s/save", K); mkd(KS);
            snprintf(q, sizeof q, "%s/progress.dat", KS); put(q, "mine"); stat(KS, &fst);
            snprintf(q, sizeof q, "%s.size", C); put(q, "67108864 2097152\n"); stat(q, &zst);
            snprintf(J, sizeof J, "%s.pull", C); FILE *jf = fopen(J, "w");
            fprintf(jf, "kept\t%s\nfolder\t0\t2\t%llu\t%llu\nfolder\t1\t0\t0\t0\nsize\t0\t1\t%llu\t%llu\nsize\t1\t0\t0\t0\n", K,
                    (unsigned long long)fst.st_dev, (unsigned long long)fst.st_ino, (unsigned long long)zst.st_dev, (unsigned long long)zst.st_ino); fclose(jf);
            int w = extend_start(C, NULL, NULL, 0, 96, 4, 1), next = session(C, NULL, NULL, NULL);
            CHECK(w == 0 && !exists(J) && same(p, "mine"), "extend first, a pull cut short: this device's save is put back and mounted (status %d)", w);
            setenv("DM_SAVE", C, 1);
            CHECK(next == 0 && h_fs_SaveSize(&sz, &jrn, uid1) == RES_OK && sz == (96 << 20) && jrn == (4 << 20), "extend first, a pull cut short: so does the next start, with the extension (status %d)", next);
        }

        unsetenv("DM_SAVE"); unsetenv("DM_CONTROL_NACP");
    }
    }

    if (shard < 0 || shard == 2) {
    printf("(21) save store ownership: competing processes, crash release, aliases, independent roots/users, pre-mount extend, launcher defer, exec\n");
    {
        char lroot[1200], LA[1200], LB[1200], lcloud[1200], lcf[1200], nacp_l[1200];
        const uint64_t uid1[2] = {DM_UID0, DM_UID1};
        const uint64_t uid2[2] = {DM_UID0 + 1, DM_UID1};
        snprintf(lroot, sizeof lroot, "%s/lock", root);
        snprintf(LA, sizeof LA, "%s/saveA", lroot);
        snprintf(LB, sizeof LB, "%s/saveB", lroot);
        snprintf(lcloud, sizeof lcloud, "%s/cloud", lroot);
        snprintf(lcf, sizeof lcf, "%s/%s/save.dmsync", lcloud, DM_GAME_ID);
        snprintf(nacp_l, sizeof nacp_l, "%s/control.nacp", lroot);
        mkd(LA); mkd(LB); mkd(lcloud);
        static uint8_t lnacp[0x4000];
        memset(lnacp, 0, sizeof lnacp);
        const int64_t acc[2] = {62 << 20, 1 << 20}, dev[2] = {32 << 20, 2 << 20};
        const int64_t mx[2] = {128 << 20, 8 << 20}, dmx[2] = {64 << 20, 4 << 20};
        memcpy(lnacp + 0x3080, acc, sizeof acc); memcpy(lnacp + 0x3090, dev, sizeof dev);
        memcpy(lnacp + 0x3148, mx, sizeof mx); memcpy(lnacp + 0x3158, dmx, sizeof dmx);
        FILE *nf = fopen(nacp_l, "wb"); fwrite(lnacp, 1, sizeof lnacp, nf); fclose(nf);
        setenv("DM_CONTROL_NACP", nacp_l, 1);

        // Register a second local user on LA before launching competing processes
        setenv("DM_SAVE", LA, 1);
        CHECK(dm_account_create_user(1) == 0, "lock: register second local user on LA");

        // A capacity extension before the first mount takes the store's lock as a mount does; another process gets it once this one has exited
        {
            char pre_save[1200];
            snprintf(pre_save, sizeof pre_save, "%s/pre_extend", lroot);
            fflush(stdout); fflush(stderr);
            pid_t pext = fork();
            if (!pext) {
                setenv("DM_SAVE", pre_save, 1); unsetenv("DM_SAVE_SYNC");
                int bad = h_fs_ExtendSave(uid1, 96 << 20, 4 << 20) != RES_OK;
                bad += h_fs_ExtendDeviceSave(48 << 20, 4 << 20) != RES_OK;
                _exit(bad);
            }
            int st = 0; waitpid(pext, &st, 0);
            CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0, "lock: capacity extension before first mount succeeds");
            // While a second process mounts pre_save, it reads back the extended capacity cleanly
            fflush(stdout); fflush(stderr);
            pid_t pmnt = fork();
            if (!pmnt) {
                setenv("DM_SAVE", pre_save, 1); unsetenv("DM_SAVE_SYNC");
                int64_t s1 = 0, j1 = 0, s2 = 0, j2 = 0;
                int bad = h_fs_MountSave("save", NULL) != RES_OK;
                bad += h_fs_SaveSize(&s1, &j1, uid1) != RES_OK || s1 != (96 << 20) || j1 != (4 << 20);
                bad += h_fs_DeviceSaveSize(&s2, &j2) != RES_OK || s2 != (48 << 20) || j2 != (4 << 20);
                _exit(bad);
            }
            waitpid(pmnt, &st, 0);
            CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0, "lock: another process mounts after pre-mount capacity extension");
        }

        // Two competing processes on APFS: A mounts + aliases + dual device save + writes "A",
        // B fails on LA (writable, device, RO, extend, after_exit) while succeeding on independent LB and user 2,
        // A commits "A" and exits, then B acquires LA and reads "A" + launcher uploads.
        {
            int ready[2], go[2];
            CHECK(pipe(ready) == 0 && pipe(go) == 0, "lock: create sync pipes");
            fflush(stdout); fflush(stderr);
            pid_t pa = fork();
            if (!pa) {
                close(ready[0]); close(go[1]);
                t_game_imports = dual_save_imports;
                setenv("DM_SAVE", LA, 1); setenv("DM_SAVE_SYNC", lcloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
                int bad = 0;
                bad += h_fs_MountSave("save", uid1) != RES_OK;
                bad += h_fs_MountSave("alias", uid1) != RES_OK;
                bad += h_fs_MountDeviceSave("CommonSave") != RES_OK;
                bad += h_fs_MountSaveRO("ro", DM_GAME_PROGRAM_ID, uid1) != RES_OK;
                bad += h_fs_ExtendSave(uid1, 80 << 20, 2 << 20) != RES_OK;
                bad += h_fs_ExtendDeviceSave(40 << 20, 2 << 20) != RES_OK;
                uint64_t h = 0;
                if (h_fs_CreateFile("save:/slot.dat", 1) != RES_OK || h_fs_OpenFile(&h, "save:/slot.dat", MODE_WRITE) != RES_OK ||
                    h_fs_WriteFile(h, 0, "A", 1, NULL) != RES_OK) bad++;
                if (h) h_fs_CloseFile(h);
                uint64_t dh = 0;
                if (h_fs_CreateFile("CommonSave:/dev.dat", 1) != RES_OK || h_fs_OpenFile(&dh, "CommonSave:/dev.dat", MODE_WRITE) != RES_OK ||
                    h_fs_WriteFile(dh, 0, "D", 1, NULL) != RES_OK) bad++;
                if (dh) h_fs_CloseFile(dh);
                char b = bad ? 'E' : 'R';
                (void)write(ready[1], &b, 1);
                char cmd = 0;
                (void)read(go[0], &cmd, 1);
                // Verify A's uncommitted write survived B's rejected attempts, then commit
                if (h_fs_Commit("save") != RES_OK) bad++;
                if (h_fs_Commit("CommonSave") != RES_OK) bad++;
                close(ready[1]); close(go[0]);
                _exit(bad);
            }
            close(ready[1]); close(go[0]);
            char sig = 0;
            CHECK(read(ready[0], &sig, 1) == 1 && sig == 'R', "lock: process A owns LA (primary + alias + device + RO + extend) and wrote uncommitted A");
            close(ready[0]);

            // Competing process B tries every primary/device entry point on LA, plus independent root LB and independent local user 2
            fflush(stdout); fflush(stderr);
            pid_t pb = fork();
            if (!pb) {
                t_game_imports = dual_save_imports;
                setenv("DM_SAVE", LA, 1); setenv("DM_SAVE_SYNC", lcloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
                int bad = 0;
                if (h_fs_MountSave("save", uid1) != RES_TARGET_LOCKED) bad |= 1;
                if (h_fs_MountDeviceSave("CommonSave") != RES_TARGET_LOCKED) bad |= 2;
                if (h_fs_MountSaveRO("ro", DM_GAME_PROGRAM_ID, uid1) != RES_TARGET_LOCKED) bad |= 4;
                if (h_fs_ExtendSave(uid1, 96 << 20, 4 << 20) != RES_TARGET_LOCKED) bad |= 8;
                if (h_fs_ExtendDeviceSave(48 << 20, 4 << 20) != RES_TARGET_LOCKED) bad |= 16;
                if (save_sync_after_exit(LA, DM_GAME_ID) != 0) bad |= 32;
                // Additional local user 2 on LA has an independent store
                if (h_fs_MountSave("u2", uid2) != RES_OK) bad |= 64;
                if (h_fs_ExtendSave(uid2, 80 << 20, 2 << 20) != RES_OK) bad |= 128;
                uint64_t uh = 0;
                if (h_fs_CreateFile("u2:/u2.dat", 2) != RES_OK || h_fs_OpenFile(&uh, "u2:/u2.dat", MODE_WRITE) != RES_OK ||
                    h_fs_WriteFile(uh, 0, "U2", 2, NULL) != RES_OK) bad |= 256;
                if (uh) h_fs_CloseFile(uh);
                if (h_fs_Commit("u2") != RES_OK) bad |= 256;
                // Independent save root LB mounts and commits cleanly while A owns LA
                setenv("DM_SAVE", LB, 1);
                if (h_fs_MountSave("saveB", NULL) != RES_OK) bad |= 512;
                uint64_t bh = 0;
                if (h_fs_CreateFile("saveB:/b.dat", 1) != RES_OK || h_fs_OpenFile(&bh, "saveB:/b.dat", MODE_WRITE) != RES_OK ||
                    h_fs_WriteFile(bh, 0, "B", 1, NULL) != RES_OK) bad |= 1024;
                if (bh) h_fs_CloseFile(bh);
                if (h_fs_Commit("saveB") != RES_OK) bad |= 1024;
                _exit(bad ? 1 : 0);
            }
            int stb = 0; waitpid(pb, &stb, 0);
            CHECK(WIFEXITED(stb) && WEXITSTATUS(stb) == 0,
                  "lock: process B refused on LA (mount/device/RO/extend/after_exit) while succeeding on user 2 and independent root LB");

            // Tell A to commit and exit
            char c = 'G'; (void)write(go[1], &c, 1); close(go[1]);
            int sta = 0; waitpid(pa, &sta, 0);
            CHECK(WIFEXITED(sta) && WEXITSTATUS(sta) == 0, "lock: process A commits A + device D and exits cleanly");

            snprintf(p, sizeof p, "%s/slot.dat", LA);
            snprintf(q, sizeof q, "%s_device/dev.dat", LA);
            CHECK(same(p, "A") && same(q, "D"), "lock: A's committed files survived B's rejected attempts");
            snprintf(p, sizeof p, "%s_user2/u2.dat", LA);
            snprintf(q, sizeof q, "%s/b.dat", LB);
            CHECK(same(p, "U2") && same(q, "B"), "lock: B's user 2 and independent root LB committed cleanly");

            // After A exits, Mac launcher post-exit send acquires LA's lock and uploads A
            setenv("DM_SAVE_SYNC", lcloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
            CHECK(launcher_send(LA, 0) == 1 && cloud_has(lcf, root, "slot.dat", "A"),
                  "lock: save_sync_after_exit acquires LA after A exits and uploads A");

            // And a new process B2 can mount LA and read "A"
            fflush(stdout); fflush(stderr);
            pid_t pb2 = fork();
            if (!pb2) {
                setenv("DM_SAVE", LA, 1); unsetenv("DM_SAVE_SYNC");
                int bad = h_fs_MountSave("save", uid1) != RES_OK;
                uint64_t h = 0; char buf[8] = {0}; size_t got = 0;
                if (h_fs_OpenFile(&h, "save:/slot.dat", MODE_READ) != RES_OK ||
                    h_fs_ReadFile(&got, h, 0, buf, sizeof buf) != RES_OK || got != 1 || buf[0] != 'A') bad++;
                if (h) h_fs_CloseFile(h);
                _exit(bad);
            }
            int stb2 = 0; waitpid(pb2, &stb2, 0);
            CHECK(WIFEXITED(stb2) && WEXITSTATUS(stb2) == 0, "lock: process B acquires LA after A exits and reads A");
        }

        // Crash (SIGKILL) releases OS flock immediately so B can acquire LA and recover cleanly
        {
            int ready[2];
            CHECK(pipe(ready) == 0, "lock: create crash-test pipe");
            fflush(stdout); fflush(stderr);
            pid_t pk = fork();
            if (!pk) {
                close(ready[0]);
                setenv("DM_SAVE", LA, 1); unsetenv("DM_SAVE_SYNC");
                int bad = h_fs_MountSave("save", uid1) != RES_OK;
                uint64_t h = 0;
                if (h_fs_OpenFile(&h, "save:/slot.dat", MODE_WRITE) != RES_OK ||
                    h_fs_WriteFile(h, 0, "X", 1, NULL) != RES_OK) bad++;
                if (h) h_fs_CloseFile(h);
                char b = bad ? 'E' : 'R';
                (void)write(ready[1], &b, 1);
                close(ready[1]);
                for (;;) pause();
            }
            close(ready[1]);
            char sig = 0;
            CHECK(read(ready[0], &sig, 1) == 1 && sig == 'R', "lock: crash holder owns LA with uncommitted X");
            close(ready[0]);

            // Confirm contention while holder is alive
            fflush(stdout); fflush(stderr);
            pid_t pc = fork();
            if (!pc) {
                setenv("DM_SAVE", LA, 1); unsetenv("DM_SAVE_SYNC");
                _exit(h_fs_MountSave("save", uid1) == RES_TARGET_LOCKED ? 0 : 1);
            }
            int stc = 0; waitpid(pc, &stc, 0);
            CHECK(WIFEXITED(stc) && WEXITSTATUS(stc) == 0, "lock: competing mount refused before crash");

            kill(pk, SIGKILL);
            int stk = 0; waitpid(pk, &stk, 0);
            CHECK(WIFSIGNALED(stk) && WTERMSIG(stk) == SIGKILL, "lock: crash holder killed with SIGKILL");

            // After SIGKILL, OS releases flock and B mounts LA, seeing committed "A" (not uncommitted "X")
            fflush(stdout); fflush(stderr);
            pid_t pb3 = fork();
            if (!pb3) {
                setenv("DM_SAVE", LA, 1); unsetenv("DM_SAVE_SYNC");
                int bad = h_fs_MountSave("save", uid1) != RES_OK;
                uint64_t h = 0; char buf[8] = {0}; size_t got = 0;
                if (h_fs_OpenFile(&h, "save:/slot.dat", MODE_READ) != RES_OK ||
                    h_fs_ReadFile(&got, h, 0, buf, sizeof buf) != RES_OK || got != 1 || buf[0] != 'A') bad++;
                if (h) h_fs_CloseFile(h);
                _exit(bad);
            }
            int stb3 = 0; waitpid(pb3, &stb3, 0);
            CHECK(WIFEXITED(stb3) && WEXITSTATUS(stb3) == 0, "lock: process B acquires LA after SIGKILL and sees committed A");
        }

        // A hand-over by execve (oe::ExecuteProgram, hle_oe.c prog_exec) releases the store first, so the next program mounts at once
        {
            fflush(stdout); fflush(stderr);
            pid_t px = fork();
            if (!px) {
                setenv("DM_SAVE", LA, 1); unsetenv("DM_SAVE_SYNC");
                if (h_fs_MountSave("save", uid1) != RES_OK) _exit(10);
                save_store_release_all();
                execl(argv[0], argv[0], "--check-lock", LA, (char *)NULL);
                _exit(11);
            }
            int stx = 0;
            pid_t wp;
            do { wp = waitpid(px, &stx, 0); } while (wp < 0 && errno == EINTR);
            CHECK(wp == px && WIFEXITED(stx) && WEXITSTATUS(stx) == 0,
                  "lock: the program started by execve mounts the save its predecessor released (wp=%d px=%d st=0x%x exited=%d code=%d sig=%d)",
                  (int)wp, (int)px, (unsigned)stx, WIFEXITED(stx), WIFEXITED(stx) ? WEXITSTATUS(stx) : -1, WIFSIGNALED(stx) ? WTERMSIG(stx) : 0);
        }

        unsetenv("DM_SAVE"); unsetenv("DM_SAVE_SYNC"); unsetenv("DM_CONTROL_NACP");
    }
    }

    if (shard < 0 || shard == 4) {
    printf("(22) atomic committed save snapshot: deterministic 1/1 -> 2/1 -> 2/2 barrier\n");
    {
        char sroot[1200], SS[1200], scloud[1200], scf[1200], nacp_s[1200];
        const uint64_t uid1[2] = {DM_UID0, DM_UID1};
        snprintf(sroot, sizeof sroot, "%s/snap", root);
        snprintf(SS, sizeof SS, "%s/save", sroot);
        snprintf(scloud, sizeof scloud, "%s/cloud", sroot);
        snprintf(scf, sizeof scf, "%s/%s/save.dmsync", scloud, DM_GAME_ID);
        snprintf(nacp_s, sizeof nacp_s, "%s/control.nacp", sroot);
        mkd(SS); mkd(scloud);
        static uint8_t snacp[0x4000];
        memset(snacp, 0, sizeof snacp);
        const int64_t acc[2] = {62 << 20, 1 << 20}, dev[2] = {32 << 20, 2 << 20};
        const int64_t mx[2] = {128 << 20, 8 << 20}, dmx[2] = {64 << 20, 4 << 20};
        memcpy(snacp + 0x3080, acc, sizeof acc); memcpy(snacp + 0x3090, dev, sizeof dev);
        memcpy(snacp + 0x3148, mx, sizeof mx); memcpy(snacp + 0x3158, dmx, sizeof dmx);
        FILE *nf = fopen(nacp_s, "wb"); fwrite(snacp, 1, sizeof snacp, nf); fclose(nf);

        // Phase 1: deterministic barrier at 1/1 while writer attempts 1/1 -> 2/1 -> 2/2.
        // Snapshot holds (g_path_lock, g_lock) once across all 4 components, blocking writer until snapshot completes;
        // snapshot captures exact 1/1 (never 1/2), then writer finishes 2/2 and flush publishes exact 2/2.
        {
            char SS1[1200], sc1[1200], scf1[1200], tmp1[1200];
            snprintf(SS1, sizeof SS1, "%s/p1/save", sroot);
            snprintf(sc1, sizeof sc1, "%s/p1/cloud", sroot);
            snprintf(scf1, sizeof scf1, "%s/%s/save.dmsync", sc1, DM_GAME_ID);
            snprintf(tmp1, sizeof tmp1, "%s/p1/check", sroot);
            mkd(SS1); mkd(sc1); mkd(tmp1);
            fflush(stdout); fflush(stderr);
            pid_t p1 = fork();
            if (!p1) {
                t_game_imports = dual_save_imports;
                setenv("DM_SAVE", SS1, 1); setenv("DM_SAVE_SYNC", sc1, 1);
                setenv("DM_CONTROL_NACP", nacp_s, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
                if (h_fs_MountSave("save", uid1) != RES_OK || h_fs_MountDeviceSave("CommonSave") != RES_OK) _exit(1);
                if (stage_ver("save:/ver.txt", "1") || stage_ver("CommonSave:/ver.txt", "1")) _exit(2);
                if (h_fs_Commit("save") != RES_OK || h_fs_Commit("CommonSave") != RES_OK) _exit(3);
                if (h_fs_ExtendSave(uid1, 64 << 20, 2 << 20) != RES_OK || h_fs_ExtendDeviceSave(40 << 20, 3 << 20) != RES_OK) _exit(4);
                if (save_sync_flush(10000) != 1) _exit(5);
                if (!cloud_archive_valid(scf1, tmp1, '1', '1')) _exit(6);

                // Stage uncommitted "2" in both mounts (committed state is still 1/1)
                if (stage_ver("save:/ver.txt", "2") || stage_ver("CommonSave:/ver.txt", "2")) _exit(7);
                pthread_mutex_lock(&g_snap_mu);
                g_snap_barrier_on = 1; g_snap_entered = 0; g_snap_hold_ms = 25; g_snap_check_states = 1;
                pthread_mutex_unlock(&g_snap_mu);
                atomic_store(&g_snap_writer_step, 11);
                atomic_store(&g_snap_writer_raced, 0);
                atomic_store(&g_snap_invalid_state, 0);
                snap_writer_t w = { .uid = uid1, .do_acc = 1, .do_dev = 1, .err = 0 };
                pthread_t wt;
                if (pthread_create(&wt, NULL, snap_writer_thread, &w)) _exit(8);
                char snap_path[PATH_MAX];
                snprintf(snap_path, sizeof snap_path, "%s/manual_snap", tmp1);
                if (dm_fs_snapshot_committed(SS1, snap_path) != 0) _exit(9);
                pthread_join(wt, NULL);
                if (w.err || atomic_load(&g_snap_writer_raced) || atomic_load(&g_snap_invalid_state)) _exit(10);
                // Verify the snapshot taken at the barrier is exact 1/1 (never torn 1/2)
                char ver_a[16] = "", ver_d[16] = "", pchk[PATH_MAX];
                snprintf(pchk, sizeof pchk, "%s/ver.txt", snap_path);
                if (!read_small(pchk, ver_a, sizeof ver_a) || strcmp(ver_a, "1")) _exit(11);
                snprintf(pchk, sizeof pchk, "%s_device/ver.txt", snap_path);
                if (!read_small(pchk, ver_d, sizeof ver_d) || strcmp(ver_d, "1")) _exit(12);
                // Now flush 2/2 to cloud and verify published archive is exact 2/2
                if (save_sync_flush(10000) != 1) _exit(13);
                if (!cloud_archive_valid(scf1, tmp1, '2', '2')) _exit(14);
                _exit(0);
            }
            int st1 = 0; waitpid(p1, &st1, 0);
            CHECK(WIFEXITED(st1) && WEXITSTATUS(st1) == 0,
                  "snap: barrier at 1/1 blocks 1/1->2/1->2/2 until snapshot completes (exact 1/1 then 2/2, never torn)");
        }

        // Phase 2: commit 1/1 -> 2/1, arm barrier on the live sender thread while writer attempts 2/1 -> 2/2.
        // Sender captures exact 2/1 under lock, blocks writer during snapshot, and every published archive matches an actual local state.
        {
            char SS2[1200], sc2[1200], scf2[1200], tmp2[1200];
            snprintf(SS2, sizeof SS2, "%s/p2/save", sroot);
            snprintf(sc2, sizeof sc2, "%s/p2/cloud", sroot);
            snprintf(scf2, sizeof scf2, "%s/%s/save.dmsync", sc2, DM_GAME_ID);
            snprintf(tmp2, sizeof tmp2, "%s/p2/check", sroot);
            mkd(SS2); mkd(sc2); mkd(tmp2);
            fflush(stdout); fflush(stderr);
            pid_t p2 = fork();
            if (!p2) {
                t_game_imports = dual_save_imports;
                setenv("DM_SAVE", SS2, 1); setenv("DM_SAVE_SYNC", sc2, 1);
                setenv("DM_CONTROL_NACP", nacp_s, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
                if (h_fs_MountSave("save", uid1) != RES_OK || h_fs_MountDeviceSave("CommonSave") != RES_OK) _exit(1);
                if (stage_ver("save:/ver.txt", "1") || stage_ver("CommonSave:/ver.txt", "1")) _exit(2);
                if (h_fs_Commit("save") != RES_OK || h_fs_Commit("CommonSave") != RES_OK) _exit(3);
                if (h_fs_ExtendSave(uid1, 64 << 20, 2 << 20) != RES_OK || h_fs_ExtendDeviceSave(40 << 20, 3 << 20) != RES_OK) _exit(4);
                if (save_sync_flush(10000) != 1 || !cloud_archive_valid(scf2, tmp2, '1', '1')) _exit(5);

                // Stage "2" in both mounts, commit 1/1 -> 2/1, then race live sender flush against 2/1 -> 2/2
                if (stage_ver("save:/ver.txt", "2") || stage_ver("CommonSave:/ver.txt", "2")) _exit(6);
                if (h_fs_Commit("save") != RES_OK || h_fs_ExtendSave(uid1, 80 << 20, 4 << 20) != RES_OK) _exit(7);

                pthread_mutex_lock(&g_snap_mu);
                g_snap_barrier_on = 1; g_snap_entered = 0; g_snap_hold_ms = 25; g_snap_check_states = 1;
                pthread_mutex_unlock(&g_snap_mu);
                atomic_store(&g_snap_writer_step, 21);
                atomic_store(&g_snap_writer_raced, 0);
                atomic_store(&g_snap_seen_count, 0);
                atomic_store(&g_snap_invalid_state, 0);
                atomic_store(&g_snap_seen_21, 0);
                snap_writer_t w = { .uid = uid1, .do_acc = 0, .do_dev = 1, .err = 0 };
                pthread_t wt;
                if (pthread_create(&wt, NULL, snap_writer_thread, &w)) _exit(8);
                if (save_sync_flush(10000) != 1) _exit(9);
                pthread_join(wt, NULL);
                if (w.err || atomic_load(&g_snap_writer_raced) || atomic_load(&g_snap_invalid_state)) _exit(10);
                if (!atomic_load(&g_snap_seen_21) || atomic_load(&g_snap_seen_count) < 1) _exit(11);
                // Final flush settles cloud to exact 2/2
                if (save_sync_flush(10000) != 1 || !cloud_archive_valid(scf2, tmp2, '2', '2')) _exit(12);
                if (atomic_load(&g_snap_invalid_state)) _exit(13);
                _exit(0);
            }
            int st2 = 0; waitpid(p2, &st2, 0);
            CHECK(WIFEXITED(st2) && WEXITSTATUS(st2) == 0,
                  "snap: live sender barrier at 2/1 blocks 2/1->2/2, snapshots exact 2/1, and publishes exact 2/2 with zero torn states");
        }

        // Phase 3: repeated concurrent 1/1 -> 2/1 -> 2/2 transitions racing snapshots verify zero torn states across all rounds
        {
            char SS3[1200], tmp3[1200];
            snprintf(SS3, sizeof SS3, "%s/p3/save", sroot);
            snprintf(tmp3, sizeof tmp3, "%s/p3/snaps", sroot);
            mkd(SS3); mkd(tmp3);
            fflush(stdout); fflush(stderr);
            pid_t p3 = fork();
            if (!p3) {
                t_game_imports = dual_save_imports;
                setenv("DM_SAVE", SS3, 1); unsetenv("DM_SAVE_SYNC");
                setenv("DM_CONTROL_NACP", nacp_s, 1);
                if (h_fs_MountSave("save", uid1) != RES_OK || h_fs_MountDeviceSave("CommonSave") != RES_OK) _exit(1);
                if (stage_ver("save:/ver.txt", "1") || stage_ver("CommonSave:/ver.txt", "1")) _exit(2);
                if (h_fs_Commit("save") != RES_OK || h_fs_Commit("CommonSave") != RES_OK) _exit(3);
                if (h_fs_ExtendSave(uid1, 64 << 20, 2 << 20) != RES_OK || h_fs_ExtendDeviceSave(40 << 20, 3 << 20) != RES_OK) _exit(4);
                for (int r = 0; r < 12; r++) {
                    // Reset committed state to 1/1 via files and direct .size restore, then stage 2/2
                    char szp[PATH_MAX];
                    if (stage_ver("save:/ver.txt", "1") || stage_ver("CommonSave:/ver.txt", "1")) _exit(5);
                    if (h_fs_Commit("save") != RES_OK || h_fs_Commit("CommonSave") != RES_OK) _exit(6);
                    snprintf(szp, sizeof szp, "%s.size", SS3); put(szp, "67108864 2097152\n");
                    snprintf(szp, sizeof szp, "%s_device.size", SS3); put(szp, "41943040 3145728\n");
                    if (stage_ver("save:/ver.txt", "2") || stage_ver("CommonSave:/ver.txt", "2")) _exit(7);
                    pthread_mutex_lock(&g_snap_mu);
                    g_snap_barrier_on = 1; g_snap_entered = 0; g_snap_hold_ms = 2; g_snap_check_states = 1;
                    pthread_mutex_unlock(&g_snap_mu);
                    atomic_store(&g_snap_writer_step, 11);
                    atomic_store(&g_snap_writer_raced, 0);
                    atomic_store(&g_snap_invalid_state, 0);
                    snap_writer_t w = { .uid = uid1, .do_acc = 1, .do_dev = 1, .err = 0 };
                    pthread_t wt;
                    if (pthread_create(&wt, NULL, snap_writer_thread, &w)) _exit(8);
                    char spath[PATH_MAX];
                    snprintf(spath, sizeof spath, "%s/r%d", tmp3, r);
                    if (dm_fs_snapshot_committed(SS3, spath) != 0) _exit(9);
                    // Also take a second unblocked snapshot mid-transition
                    char spath2[PATH_MAX];
                    snprintf(spath2, sizeof spath2, "%s/r%d_mid", tmp3, r);
                    if (dm_fs_snapshot_committed(SS3, spath2) != 0) _exit(10);
                    pthread_join(wt, NULL);
                    if (w.err || atomic_load(&g_snap_writer_raced) || atomic_load(&g_snap_invalid_state)) _exit(11);
                }
                _exit(0);
            }
            int st3 = 0; waitpid(p3, &st3, 0);
            CHECK(WIFEXITED(st3) && WEXITSTATUS(st3) == 0,
                  "snap: 12 concurrent 1/1->2/1->2/2 barrier rounds produce zero torn snapshots");
        }
        unsetenv("DM_SAVE"); unsetenv("DM_SAVE_SYNC"); unsetenv("DM_CONTROL_NACP");
    }
    printf("(23) per-user cloud sync: user 1 (save.dmsync + device) and user 2 (save_user2.dmsync) stay isolated\n");
    {
        char uroot[1024], devA[1200], devB[1200], ucloud[1200], cf1[1200], cf2[1200], f1[1200], f2[1200], fd[1200], bdir[1200], rep[1024];
        const uint64_t uid1[2] = {DM_UID0, DM_UID1};
        const uint64_t uid2[2] = {DM_UID0 + 1, DM_UID1};
        snprintf(uroot, sizeof uroot, "%s/per_user", root);
        snprintf(devA, sizeof devA, "%s/devA/save", uroot);
        snprintf(devB, sizeof devB, "%s/devB/save", uroot);
        snprintf(ucloud, sizeof ucloud, "%s/cloud", uroot);
        snprintf(cf1, sizeof cf1, "%s/%s/save.dmsync", ucloud, DM_GAME_ID);
        snprintf(cf2, sizeof cf2, "%s/%s/save_user2.dmsync", ucloud, DM_GAME_ID);
        mkd(devA); mkd(devB); mkd(ucloud);
        setenv("DM_SAVE", devA, 1);
        CHECK(dm_account_add_user("Alice") == 1, "per-user: register user 2 on device A");
        setenv("DM_SAVE", devB, 1);
        CHECK(dm_account_add_user("Alice") == 1, "per-user: register user 2 on device B");

        // Device A writes user 1 + device save AND user 2 in one session, flushes both to distinct cloud archives
        fflush(stdout); fflush(stderr);
        pid_t p = fork();
        if (!p) {
            t_game_imports = dual_save_imports;
            setenv("DM_SAVE", devA, 1); setenv("DM_SAVE_SYNC", ucloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE"); unsetenv("DM_USER");
            if (h_fs_MountDeviceSave("CommonSave") != RES_OK || h_fs_MountSave("u1", uid1) != RES_OK || h_fs_MountSave("u2", uid2) != RES_OK) _exit(1);
            if (stage_ver("CommonSave:/dev.txt", "shared-dev") || stage_ver("u1:/slot.txt", "user1-v1") || stage_ver("u2:/slot.txt", "user2-v1")) _exit(2);
            if (h_fs_Commit("CommonSave") != RES_OK || h_fs_Commit("u1") != RES_OK || h_fs_Commit("u2") != RES_OK) _exit(3);
            if (save_sync_flush(10000) != 1) _exit(4);
            _exit(0);
        }
        int st = 0; waitpid(p, &st, 0);
        CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0 && !access(cf1, F_OK) && !access(cf2, F_OK),
              "per-user: user 1 -> save.dmsync and user 2 -> save_user2.dmsync in the same cloud folder");

        // Verify save_user2.dmsync contains user2-v1 and NO save_device/
        {
            char unpack[1200]; ss_meta m2;
            snprintf(unpack, sizeof unpack, "%s/unpack2", uroot);
            CHECK(ss_read(cf2, unpack, &m2) == SS_READ_OK && m2.files == 1, "per-user: save_user2.dmsync verifies cleanly");
            snprintf(f2, sizeof f2, "%s/save/slot.txt", unpack);
            snprintf(fd, sizeof fd, "%s/save_device", unpack);
            CHECK(same(f2, "user2-v1") && access(fd, F_OK) == -1, "per-user: save_user2.dmsync holds user 2 save only, no save_device");
        }

        // Device B starts as DM_USER=2: pulls user2-v1 into save_user2 without touching user 1 or save_device
        fflush(stdout); fflush(stderr);
        p = fork();
        if (!p) {
            t_game_imports = dual_save_imports;
            setenv("DM_SAVE", devB, 1); setenv("DM_SAVE_SYNC", ucloud, 1); setenv("DM_USER", "2", 1); setenv("DM_SAVE_SYNC_CHOICE", "ask", 1);
            if (h_fs_MountSave("u2", uid2) != RES_OK) _exit(1);
            _exit(0);
        }
        waitpid(p, &st, 0);
        snprintf(f1, sizeof f1, "%s/slot.txt", devB);
        snprintf(f2, sizeof f2, "%s_user2/slot.txt", devB);
        snprintf(fd, sizeof fd, "%s_device/dev.txt", devB);
        CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0 && same(f2, "user2-v1") && access(f1, F_OK) == -1 && access(fd, F_OK) == -1,
              "per-user: device B pulls user 2 without pulling user 1 or save_device");

        // Conflict on user 2 only: Device A updates user 2 to A2, Device B updates user 2 offline to B2
        fflush(stdout); fflush(stderr);
        p = fork();
        if (!p) {
            setenv("DM_SAVE", devA, 1); setenv("DM_SAVE_SYNC", ucloud, 1); setenv("DM_USER", "2", 1); unsetenv("DM_SAVE_SYNC_CHOICE");
            if (h_fs_MountSave("u2", uid2) != RES_OK) _exit(1);
            if (stage_ver("u2:/slot.txt", "user2-A2") || h_fs_Commit("u2") != RES_OK) _exit(2);
            if (save_sync_flush(10000) != 1) _exit(3);
            _exit(0);
        }
        waitpid(p, &st, 0);
        CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0, "per-user: device A uploads user2-A2");

        fflush(stdout); fflush(stderr);
        p = fork();
        if (!p) {
            setenv("DM_SAVE", devB, 1); unsetenv("DM_SAVE_SYNC"); setenv("DM_USER", "2", 1);
            if (h_fs_MountSave("u2", uid2) != RES_OK) _exit(1);
            if (stage_ver("u2:/slot.txt", "user2-B2") || h_fs_Commit("u2") != RES_OK) _exit(2);
            _exit(0);
        }
        waitpid(p, &st, 0);
        CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0 && same(f2, "user2-B2"), "per-user: device B saves user2-B2 offline");

        // save_sync_report_user detects user 2 conflict while user 1 shows no conflict
        char devB_u2[1200];
        snprintf(devB_u2, sizeof devB_u2, "%s_user2", devB);
        CHECK(!launcher_report(devB_u2, ucloud, 1, 2000, rep, sizeof rep) && strstr(rep, "conflict=1"),
              "per-user: save_sync_report_user detects conflict on user 2");
        char chash[SS_HASH + 1] = "";
        const char *cp = strstr(rep, "chash=");
        if (cp) { memcpy(chash, cp + 6, SS_HASH); chash[SS_HASH] = 0; }
        CHECK(strlen(chash) == SS_HASH, "per-user: report provides cloud hash for user 2");
        CHECK(!launcher_report(devB, ucloud, 0, 2000, rep, sizeof rep) && strstr(rep, "conflict=0"),
              "per-user: user 1 report is independent of user 2 conflict");

        // Resolve user 2 conflict choosing local:chash while ALSO mounting shared device save (slot 0) in the same process:
        // slot 0 must NOT apply user 2's DM_SAVE_SYNC_CHOICE hash; slot 1 pushes user2-B2 via save_sync_after_exit_user
        char choice_env[64]; snprintf(choice_env, sizeof choice_env, "local:%s", chash);
        fflush(stdout); fflush(stderr);
        p = fork();
        if (!p) {
            t_game_imports = dual_save_imports;
            setenv("DM_SAVE", devB, 1); setenv("DM_SAVE_SYNC", ucloud, 1); setenv("DM_USER", "2", 1); setenv("DM_SAVE_SYNC_CHOICE", choice_env, 1);
            if (h_fs_MountDeviceSave("CommonSave") != RES_OK || h_fs_MountSave("u2", uid2) != RES_OK) _exit(1);
            if (save_sync_flush(10000) != 1) _exit(2);
            _exit(0);
        }
        waitpid(p, &st, 0);
        snprintf(bdir, sizeof bdir, "%s_user2-backups", devB);
        CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0 && same(fd, "shared-dev") && same(f2, "user2-B2") && !access(bdir, F_OK),
              "per-user: local choice resolves user 2 conflict, keeps user 2 backup, and pulls shared device save cleanly");

        // Post-exit upload for user 2 (Mac launcher path) uploads uncommitted-to-cloud user2-B3 to save_user2.dmsync
        fflush(stdout); fflush(stderr);
        p = fork();
        if (!p) {
            setenv("DM_SAVE", devB, 1); unsetenv("DM_SAVE_SYNC"); setenv("DM_USER", "2", 1);
            if (h_fs_MountSave("u2", uid2) != RES_OK) _exit(1);
            if (stage_ver("u2:/slot.txt", "user2-B3") || h_fs_Commit("u2") != RES_OK) _exit(2);
            _exit(0);
        }
        waitpid(p, &st, 0);
        setenv("DM_SAVE_SYNC", ucloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
        CHECK(launcher_send(devB_u2, 1) == 1, "per-user: save_sync_after_exit_user uploads user 2");
        {
            char unpack[1200]; ss_meta m2;
            snprintf(unpack, sizeof unpack, "%s/unpack3", uroot);
            CHECK(ss_read(cf2, unpack, &m2) == SS_READ_OK, "per-user: save_user2.dmsync readable after post-exit send");
            snprintf(f2, sizeof f2, "%s/save/slot.txt", unpack);
            CHECK(same(f2, "user2-B3"), "per-user: save_user2.dmsync holds user2-B3");
            // User 1's save.dmsync still untouched (user1-v1)
            snprintf(unpack, sizeof unpack, "%s/unpack1", uroot);
            CHECK(ss_read(cf1, unpack, &m2) == SS_READ_OK, "per-user: user 1 save.dmsync still readable");
            snprintf(f1, sizeof f1, "%s/save/slot.txt", unpack);
            CHECK(same(f1, "user1-v1"), "per-user: user 1 save.dmsync untouched by user 2 post-exit upload");
        }

        // Live sender preemption: user 1 commits repeatedly within QUIET_MS while user 2 mounts a newer local save (want=1);
        // user 2's save_user2.dmsync must upload immediately without waiting for user 1's quiet window or a flush
        {
            char f2_live[1200];
            snprintf(f2_live, sizeof f2_live, "%s_user2/slot.txt", devA);
            fflush(stdout); fflush(stderr);
            p = fork();
            if (!p) {
                setenv("DM_SAVE", devA, 1); unsetenv("DM_SAVE_SYNC"); setenv("DM_USER", "2", 1);
                if (h_fs_MountSave("u2", uid2) != RES_OK) _exit(1);
                if (stage_ver("u2:/slot.txt", "user2-urgent") || h_fs_Commit("u2") != RES_OK) _exit(2);
                _exit(0);
            }
            waitpid(p, &st, 0);
            CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0 && same(f2_live, "user2-urgent"),
                  "per-user: device A prepares newer offline user 2 save for urgent mount");
            unlink(cf2);
            fflush(stdout); fflush(stderr);
            p = fork();
            if (!p) {
                t_game_imports = dual_save_imports;
                setenv("DM_SAVE", devA, 1); setenv("DM_SAVE_SYNC", ucloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE"); unsetenv("DM_USER");
                if (h_fs_MountSave("u1", uid1) != RES_OK) _exit(1);
                if (stage_ver("u1:/slot.txt", "user1-busy-0") || h_fs_Commit("u1") != RES_OK) _exit(2);
                usleep(100000);   // let sender enter slot 0's QUIET_MS wait
                if (h_fs_MountSave("u2", uid2) != RES_OK) _exit(3);   // sets slot 1 want=1
                int uploaded = 0;
                for (int round = 0; round < 10; round++) {
                    char v[32]; snprintf(v, sizeof v, "user1-busy-%d", round + 1);
                    if (stage_ver("u1:/slot.txt", v) || h_fs_Commit("u1") != RES_OK) _exit(4);
                    usleep(150000);   // keep slot 0 busy well inside QUIET_MS (3000 ms)
                    if (!access(cf2, F_OK)) { uploaded = 1; break; }
                }
                _exit(uploaded ? 0 : 5);
            }
            waitpid(p, &st, 0);
            CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0,
                  "per-user: live sender preempts busy slot 0 quiet wait to upload urgent slot 1");
        }
        unsetenv("DM_SAVE"); unsetenv("DM_SAVE_SYNC"); unsetenv("DM_USER"); unsetenv("DM_SAVE_SYNC_CHOICE");
    }

    printf("(24) destination-bound history and multi-program shared save identity\n");
    {
        char droot[1200], dev[1200], cloudA[1200], cloudB[1200], cloudC[1200], linkA[1200];
        char cfA[1400], cfB[1400], cfC[1400], sf[1400], rep[1024];
        snprintf(droot, sizeof droot, "%s/dest-switch", root);
        snprintf(dev, sizeof dev, "%s/save", droot);
        snprintf(cloudA, sizeof cloudA, "%s/cloudA", droot);
        snprintf(cloudB, sizeof cloudB, "%s/cloudB", droot);
        snprintf(cloudC, sizeof cloudC, "%s/cloudC", droot);
        snprintf(linkA, sizeof linkA, "%s/linkA", droot);
        snprintf(cfA, sizeof cfA, "%s/%s/save.dmsync", cloudA, DM_GAME_ID);
        snprintf(cfB, sizeof cfB, "%s/%s/save.dmsync", cloudB, DM_GAME_ID);
        snprintf(cfC, sizeof cfC, "%s/%s/save.dmsync", cloudC, DM_GAME_ID);
        snprintf(sf, sizeof sf, "%s/prog.dat", dev);
        mkd(dev); mkd(cloudA); mkd(cloudB); mkd(cloudC);
        CHECK(!symlink(cloudA, linkA), "dest-switch: create symlink alias to cloudA");

        // Repro 1: sync destination A (v1), switch to destination B and save v2, return to destination A (still v1):
        // report must flag conflict=1 and mount must never silently roll back v2 to v1.
        CHECK(session(dev, cloudA, "prog.dat", "v1") == 0 && cloud_has(cfA, droot, "prog.dat", "v1"),
              "dest-switch: destination A synced v1");
        set_mtime(sf, 1700000100);
        // Re-sync v1 with earlier timestamp so cfA has mtime 1700000100.
        {
            ss_meta mv1; char p_tmp[1400];
            snprintf(p_tmp, sizeof p_tmp, "%s/%s", cloudA, DM_GAME_ID); mkd(p_tmp);
            CHECK(!ss_pack(dev, DM_GAME_ID, cfA, &mv1) && mv1.saved == 1700000100, "dest-switch: seed cfA timestamp");
        }
        // Switching to symlink alias of cloudA keeps the same canonical destination (no false conflict).
        CHECK(!launcher_report(dev, linkA, 0, 2000, rep, sizeof rep) && strstr(rep, "conflict=0"),
              "dest-switch: symlink alias to destination A reports no conflict");
        // Switch to empty destination B, save v2 (newer timestamp), sync to B.
        CHECK(session(dev, cloudB, "prog.dat", "v2") == 0 && cloud_has(cfB, droot, "prog.dat", "v2"),
              "dest-switch: destination B synced v2");
        CHECK(cloud_has(cfA, droot, "prog.dat", "v1"), "dest-switch: destination A still holds v1");
        // Return to destination A: unmatched history must report conflict=1 (not conflict=0).
        CHECK(!launcher_report(dev, cloudA, 0, 2000, rep, sizeof rep) && strstr(rep, "cloud=1 ") && strstr(rep, "conflict=1"),
              "dest-switch: returning to destination A reports conflict=1 (%s)", rep);
        // Mount with DM_SAVE_SYNC_CHOICE=ask must keep local v2 and not roll back to v1.
        CHECK(run(dev, cloudA, NULL, NULL, "ask", cfA, READABLE) == NOT_SENT && same(sf, "v2") && cloud_has(cfA, droot, "prog.dat", "v1"),
              "dest-switch: mount with ask keeps v2 and does not roll back to v1");
        // Mount without front-end choice picks newer v2 (not stale v1), backs up v1, and updates A.
        CHECK(run(dev, cloudA, NULL, NULL, NULL, cfA, READABLE) == 0 && same(sf, "v2") && cloud_has(cfA, droot, "prog.dat", "v2"),
              "dest-switch: mount without choice keeps newer v2 and updates destination A");

        // Direct switch from synced destination A (v2) to destination C already holding older v0 (no intermediate save):
        // must report conflict=1 and never silently pull v0 over v2.
        {
            char seedC[1200], seedCf[1400]; ss_meta mv0;
            snprintf(seedC, sizeof seedC, "%s/seedC/save", droot); mkd(seedC);
            snprintf(seedCf, sizeof seedCf, "%s/prog.dat", seedC); put(seedCf, "v0"); set_mtime(seedCf, 1700000000);
            snprintf(p, sizeof p, "%s/%s", cloudC, DM_GAME_ID); mkd(p);
            CHECK(!ss_pack(seedC, DM_GAME_ID, cfC, &mv0), "dest-switch: seed destination C with older v0");
        }
        CHECK(!launcher_report(dev, cloudC, 0, 2000, rep, sizeof rep) && strstr(rep, "conflict=1"),
              "dest-switch: switching directly to destination C holding older v0 reports conflict=1");
        CHECK(run(dev, cloudC, NULL, NULL, "ask", cfC, READABLE) == NOT_SENT && same(sf, "v2") && cloud_has(cfC, droot, "prog.dat", "v0"),
              "dest-switch: direct switch to destination C with ask does not roll back v2 to v0");

        // Legacy destination-less .sync file: silent upgrade when local == remote, conflict when local != remote even if base == local.
        {
            char sp[1400]; ss_meta cur;
            CHECK(!ss_scan(dev, &cur), "legacy .sync: scan current v2");
            snprintf(sp, sizeof sp, "%s.sync", dev);
            { FILE *f = fopen(sp, "w"); fprintf(f, "base\t%s\n", cur.hash); fclose(f); }
            // Diverged destination C (v0) with legacy base == local (v2): must NOT roll back!
            CHECK(!launcher_report(dev, cloudC, 0, 2000, rep, sizeof rep) && strstr(rep, "conflict=1"),
                  "legacy .sync: diverged cloud with legacy base==local reports conflict=1");
            CHECK(run(dev, cloudC, NULL, NULL, "ask", cfC, READABLE) == NOT_SENT && same(sf, "v2"),
                  "legacy .sync: mount with ask does not roll back over legacy base");
            // Matching destination A (v2): reports no conflict and silently upgrades .sync with cloud/title/user lines.
            CHECK(!launcher_report(dev, cloudA, 0, 2000, rep, sizeof rep) && strstr(rep, "conflict=0"),
                  "legacy .sync: matching cloud reports no conflict");
            CHECK(run(dev, cloudA, NULL, NULL, "ask", cfA, READABLE) == 0 && same(sf, "v2"),
                  "legacy .sync: matching mount succeeds");
            char buf[2048] = ""; FILE *f = fopen(sp, "r"); size_t got = f ? fread(buf, 1, sizeof buf - 1, f) : 0; if (f) fclose(f); buf[got] = 0;
            CHECK(strstr(buf, "cloud\t") && strstr(buf, "title\t") && strstr(buf, "user\t0"),
                  "legacy .sync: matching mount upgrades .sync with destination, title, and user");
        }

        // Repro 2: multi-program applications share one DM_SAVE and sync under program 0's stable application title ID.
        {
            char mroot[1200], prof[1400], msave[1200], mcloud[1200], mf[1400];
            char cf0[1400], cf1[1400], cf2[1400];
            snprintf(mroot, sizeof mroot, "%s/multi-prog", root);
            snprintf(prof, sizeof prof, "%s/game_profile.tsv", mroot);
            snprintf(msave, sizeof msave, "%s/save", mroot);
            snprintf(mcloud, sizeof mcloud, "%s/cloud", mroot);
            snprintf(mf, sizeof mf, "%s/slot.dat", msave);
            snprintf(cf0, sizeof cf0, "%s/010049900F546000/save.dmsync", mcloud);
            snprintf(cf1, sizeof cf1, "%s/010049900F546001/save.dmsync", mcloud);
            snprintf(cf2, sizeof cf2, "%s/010049900F546002/save.dmsync", mcloud);
            mkd(msave); mkd(mcloud);
            put(prof,
                "[program 0]\n"
                "id\t010049900F546000\n"
                "title_id\t010049900F546000\n"
                "name\tSuper Mario 3D All-Stars\n"
                "program_id\t0x010049900F546000\n"
                "modules\tmain sdk\n"
                "[program 1]\n"
                "id\t010049900F546001\n"
                "title_id\t010049900F546001\n"
                "name\tSuper Mario 64\n"
                "program_id\t0x010049900F546001\n"
                "modules\tmain sdk\n"
                "[program 2]\n"
                "id\t010049900F546002\n"
                "title_id\t010049900F546002\n"
                "name\tSuper Mario Sunshine\n"
                "program_id\t0x010049900F546002\n"
                "modules\tmain sdk\n");

            // Program 0 syncs v1 under 010049900F546000.
            fflush(stdout); fflush(stderr);
            pid_t mp = fork();
            if (!mp) {
                setenv("DM_PROGRAM", "0", 1);
                if (!dm_game_load_file(prof)) _exit(90);
                setenv("DM_SAVE", msave, 1); setenv("DM_SAVE_SYNC", mcloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
                int bad = strcmp(DM_GAME_ID, "010049900F546000") != 0 || strcmp(dm_save_title(), "010049900F546000") != 0;
                bad += h_fs_MountSave("save", NULL) != RES_OK;
                bad += write_save("save:/slot.dat", "v1") != RES_OK || h_fs_Commit("save") != RES_OK;
                if (save_sync_flush(10000) != 1) bad += NOT_SENT;
                _exit(bad);
            }
            CHECK(child_status(mp) == 0 && cloud_has(cf0, mroot, "slot.dat", "v1"),
                  "multi-prog: program 0 syncs v1 under application ID 010049900F546000");

            // Program 1 (Super Mario 64) shares DM_SAVE, saves v2, and syncs under the SAME application ID 010049900F546000.
            fflush(stdout); fflush(stderr);
            mp = fork();
            if (!mp) {
                setenv("DM_PROGRAM", "1", 1);
                if (!dm_game_load_file(prof)) _exit(90);
                setenv("DM_SAVE", msave, 1); setenv("DM_SAVE_SYNC", mcloud, 1); setenv("DM_SAVE_SYNC_CHOICE", "ask", 1);
                int bad = strcmp(DM_GAME_ID, "010049900F546001") != 0 || strcmp(dm_save_title(), "010049900F546000") != 0;
                bad += h_fs_MountSave("save", NULL) != RES_OK;
                bad += write_save("save:/slot.dat", "v2") != RES_OK || h_fs_Commit("save") != RES_OK;
                if (save_sync_flush(10000) != 1) bad += NOT_SENT;
                _exit(bad);
            }
            CHECK(child_status(mp) == 0 && same(mf, "v2") && cloud_has(cf0, mroot, "slot.dat", "v2") && !exists(cf1) && !exists(cf2),
                  "multi-prog: program 1 updates shared 010049900F546000 archive with v2 and creates no child archive");

            // Return to Program 0: report says no conflict, mount keeps v2 (no rollback).
            {
                char mrep[1024] = "";
                fflush(stdout); fflush(stderr);
                mp = fork();
                if (!mp) {
                    setenv("DM_PROGRAM", "0", 1);
                    if (!dm_game_load_file(prof)) _exit(90);
                    int r = save_sync_report_user(msave, dm_save_title(), mcloud, 0, 2000, mrep, sizeof mrep);
                    _exit(r != 0 || !strstr(mrep, "conflict=0") || !strstr(mrep, "cloud=1 "));
                }
                CHECK(child_status(mp) == 0, "multi-prog: returning to program 0 reports cloud=1 conflict=0");
            }
            fflush(stdout); fflush(stderr);
            mp = fork();
            if (!mp) {
                setenv("DM_PROGRAM", "0", 1);
                if (!dm_game_load_file(prof)) _exit(90);
                setenv("DM_SAVE", msave, 1); setenv("DM_SAVE_SYNC", mcloud, 1); setenv("DM_SAVE_SYNC_CHOICE", "ask", 1);
                int bad = h_fs_MountSave("save", NULL) != RES_OK;
                if (save_sync_flush(10000) != 1) bad += NOT_SENT;
                _exit(bad);
            }
            CHECK(child_status(mp) == 0 && same(mf, "v2") && cloud_has(cf0, mroot, "slot.dat", "v2"),
                  "multi-prog: returning to program 0 keeps v2 in step with no rollback");

            // Cross-prefix Switch 2 Edition child (0100965017338000 -> 0400965017338001) also resolves dm_save_title() to program 0.
            char prof2[1400];
            snprintf(prof2, sizeof prof2, "%s/jamboree_profile.tsv", mroot);
            put(prof2,
                "[program 0]\n"
                "id\t0100965017338000\n"
                "title_id\t0100965017338000\n"
                "name\tSuper Mario Party Jamboree\n"
                "program_id\t0x0100965017338000\n"
                "modules\tmain sdk\n"
                "[program 1]\n"
                "id\t0400965017338001\n"
                "title_id\t0400965017338001\n"
                "name\tJamboree TV\n"
                "program_id\t0x0400965017338001\n"
                "modules\tmain sdk\n");
            fflush(stdout); fflush(stderr);
            mp = fork();
            if (!mp) {
                setenv("DM_PROGRAM", "1", 1);
                if (!dm_game_load_file(prof2)) _exit(90);
                _exit(strcmp(DM_GAME_ID, "0400965017338001") != 0 || strcmp(dm_save_title(), "0100965017338000") != 0);
            }
            CHECK(child_status(mp) == 0, "multi-prog: Switch 2 child program 0400965017338001 resolves dm_save_title() to 0100965017338000");

            // Repro 3: derived-alias editions (profile ID != application title ID) sync only under application title ID,
            // matching the Mac/iOS launcher's DMTitleID, leaving any pre-existing base-edition archive untouched.
            struct { const char *label, *profile_id, *title_id, *program_id; int seed_base; } cases[] = {
                {"p5r-asia", "01005CA01580E000", "010066E01650A000", "0x010066E01650A000", 1},
                {"valiant-standalone", "01006C70146A2002", "0100A1400B11A000", "0x0100A1400B11A000", 0},
            };
            for (size_t ci = 0; ci < sizeof cases / sizeof cases[0]; ci++) {
                char droot[1200], dprof[1400], dsave[1200], dcloud[1200], df[1400];
                char cf_app[1400], cf_prof[1400], base_seed[1200], p_prof_dir[1400];
                snprintf(droot, sizeof droot, "%s/derived-%s", root, cases[ci].label);
                snprintf(dprof, sizeof dprof, "%s/game_profile.tsv", droot);
                snprintf(dsave, sizeof dsave, "%s/save", droot);
                snprintf(dcloud, sizeof dcloud, "%s/cloud", droot);
                snprintf(df, sizeof df, "%s/slot.dat", dsave);
                snprintf(cf_app, sizeof cf_app, "%s/%s/save.dmsync", dcloud, cases[ci].title_id);
                snprintf(cf_prof, sizeof cf_prof, "%s/%s/save.dmsync", dcloud, cases[ci].profile_id);
                mkd(dsave); mkd(dcloud);
                if (cases[ci].seed_base) {
                    snprintf(base_seed, sizeof base_seed, "%s/base-seed", droot);
                    snprintf(p_prof_dir, sizeof p_prof_dir, "%s/%s", dcloud, cases[ci].profile_id);
                    mkd(base_seed); mkd(p_prof_dir);
                    char bf[1400]; snprintf(bf, sizeof bf, "%s/slot.dat", base_seed);
                    put(bf, "us-eu-edition-save");
                    ss_meta bm;
                    CHECK(!ss_pack(base_seed, cases[ci].profile_id, cf_prof, &bm), "derived-alias: seed base edition archive");
                }
                char ptxt[1024];
                snprintf(ptxt, sizeof ptxt,
                    "[program 0]\n"
                    "id\t%s\n"
                    "title_id\t%s\n"
                    "name\tDerived Edition\n"
                    "program_id\t%s\n"
                    "modules\tmain sdk\n",
                    cases[ci].profile_id, cases[ci].title_id, cases[ci].program_id);
                put(dprof, ptxt);

                // Host mount + commit + flush, followed by Mac launcher post-exit sync using packed DMTitleID (title_id).
                fflush(stdout); fflush(stderr);
                mp = fork();
                if (!mp) {
                    unsetenv("DM_PROGRAM");
                    if (!dm_game_load_file(dprof)) _exit(90);
                    setenv("DM_SAVE", dsave, 1); setenv("DM_SAVE_SYNC", dcloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
                    int bad = strcmp(DM_GAME_ID, cases[ci].profile_id) != 0
                           || strcmp(DM_GAME_TITLE_ID, cases[ci].title_id) != 0
                           || strcmp(dm_save_title(), cases[ci].title_id) != 0;
                    bad += h_fs_MountSave("save", NULL) != RES_OK;
                    bad += write_save("save:/slot.dat", "derived-v1") != RES_OK || h_fs_Commit("save") != RES_OK;
                    if (save_sync_flush(10000) != 1) bad += NOT_SENT;
                    _exit(bad);
                }
                CHECK(child_status(mp) == 0 && same(df, "derived-v1") && cloud_has(cf_app, droot, "slot.dat", "derived-v1"),
                      "derived-alias: host syncs under application title_id");
                // Post-exit launcher sync (uses DMTitleID == title_id) succeeds cleanly and creates no second archive.
                fflush(stdout); fflush(stderr);
                mp = fork();
                if (!mp) {
                    setenv("DM_SAVE_SYNC", dcloud, 1); unsetenv("DM_SAVE_SYNC_CHOICE");
                    _exit(save_sync_after_exit_user(dsave, cases[ci].title_id, 0) != 1);
                }
                CHECK(child_status(mp) == 0, "derived-alias: post-exit sync matches host archive");
                if (cases[ci].seed_base) {
                    CHECK(cloud_has(cf_prof, droot, "slot.dat", "us-eu-edition-save"),
                          "derived-alias: pre-existing base edition archive is preserved untouched");
                } else {
                    CHECK(!exists(cf_prof), "derived-alias: no archive created under shared profile ID");
                }
                // Next launch: launcher report and host mount agree with conflict=0.
                fflush(stdout); fflush(stderr);
                mp = fork();
                if (!mp) {
                    unsetenv("DM_PROGRAM");
                    if (!dm_game_load_file(dprof)) _exit(90);
                    char rep[1024] = "";
                    int r = save_sync_report_user(dsave, dm_save_title(), dcloud, 0, 2000, rep, sizeof rep);
                    if (r != 0 || !strstr(rep, "conflict=0") || !strstr(rep, "cloud=1 ")) _exit(91);
                    setenv("DM_SAVE", dsave, 1); setenv("DM_SAVE_SYNC", dcloud, 1); setenv("DM_SAVE_SYNC_CHOICE", "ask", 1);
                    int bad = h_fs_MountSave("save", NULL) != RES_OK;
                    if (save_sync_flush(10000) != 1) bad += NOT_SENT;
                    _exit(bad);
                }
                CHECK(child_status(mp) == 0 && same(df, "derived-v1") && cloud_has(cf_app, droot, "slot.dat", "derived-v1"),
                      "derived-alias: next launch stays in step with no false conflict");
            }
        }
    }
    }
    printf("== save sync: %d checks, %d failed ==\n", checks, fails);
    if (!fails) rm_tree(root);
    return fails != 0;
}
