// nn::fs: on the real device it goes through the fsp-srv service; the host connects directly to the Mac file system. Mount name → host directory:
//   rom   → $DM_ROMFS (default $DM_ROOT/romfs, read-only; the game parses the storage blocks in it itself)
//   save  → $DM_SAVE (must be set, pointing to this run's copy of the standard save save_ref; if unset, report a failure and abort)
//   temp  → $DM_TEMP (default $DM_ROOT/run/platform/temp)
//   sdmc (any name MountSdCard is given) → $DM_SDCARD (default $DM_ROOT/sdmc, releasable on Unmount)
// Paths look like "rom:/data/x". FileHandle / DirectoryHandle are 8 bytes passed by value, here they store the host fd (FH_OUT) / DIR*.
// Struct layout follows the public Horizon ABI: DirectoryEntry = {char name[0x301], pad[3], s8 type, pad[3], s64 size} (0x310 bytes).
#include "hle.h"
#include "account_users.h"
#include <mach/mach.h>
#include "front.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <stdio.h>
#include <stdatomic.h>
#include <sys/clonefile.h>
#include <sys/xattr.h>
#include "romfs_image.h"
#include "programs_tsv.h"
#include "arh1.h"
#include <ctype.h>
#include <fts.h>
#include "save_sync.h"

#define RES_PATH_NOT_FOUND 0x202u      // fs module 2, description 1
#define RES_PATH_EXISTS    0x402u      // fs module 2, description 2
#define RES_MOUNT_NAME_EXISTS 0x7802u  // fs module 2, description 60: ResultMountNameAlreadyExists
#define RES_TARGET_LOCKED  0xE02u      // fs module 2, description 7: ResultTargetLocked
#define RES_RENAME_OTHER_FS 0x2F2402u  // fs module 2, description 6034: ResultRenameToOtherFileSystem
#define RES_INVALID_SIZE      0x2F5C02u // fs module 2, description 6062: ResultInvalidSize
#define RES_EXT_SIZE_TOO_LARGE 0x2F6402u // fs module 2, description 6066: ResultExtensionSizeTooLarge
#define RES_EXT_SIZE_INVALID  0x2F6602u // fs module 2, description 6067: ResultExtensionSizeInvalid
enum { MODE_READ = 1, MODE_WRITE = 2, MODE_APPEND = 4 };
enum { ENT_DIR = 0, ENT_FILE = 1 };
enum { DIRMODE_DIR = 1, DIRMODE_FILE = 2 };

typedef struct { char name[0x301]; uint8_t pad0[3]; int8_t type; uint8_t pad1[3]; int64_t size; } DirectoryEntry;
_Static_assert(sizeof(DirectoryEntry) == 0x310, "DirectoryEntry layout");

#define MAX_MOUNT 512   // Monster Hunter Rise mounts every add-on content it owns (aoc0 … : 252 licences in the folder) right after the first-boot settings: 16 ended in "mount table full"
// Save transactions (HLE audit items 1–3): on the real device a save can be rolled back as a whole before commit, and after a crash / kill a remount sees only the version from the last Commit.
// Host: at mount, the committed directory commit (= $DM_SAVE) is clonefile'd as a whole tree into the working directory <commit>.work (APFS copy-on-write, nearly zero cost), and the mount points at the working directory,
// all game reads and writes happen in the working directory; Commit = clonefile(work → <commit>.new), then renamex_np(RENAME_SWAP) swaps it atomically with commit, then the swapped-out old version is deleted.
// Killed at any moment, commit is either the old version or the new version, never half-written / a mix of old and new; the next mount discards leftover .work / .new.
// RomFS image (dm/tools/romfs_image.py): DM_ROMFS may name one image file instead of a folder. Its index is read at mount; a file handle is then an entry of the image
// (IMG_HANDLE, bit 58 set, never a valid fd), read with pread at its offset in the one descriptor kept open, and a directory lists its consecutive child entries.
// One file instead of a few hundred thousand copies to an iPhone at full speed: a folder copy of Tears of the Kingdom's 304,000 files ran the phone's file service out of open files
#define IMG_HANDLE(mi, k) ((1ull << 58) | ((uint64_t)(mi) << 32) | (uint64_t)(k))
#define IMG_H(h) (((h) >> 58) == 1)
#define IMG_M(h) ((int)(((h) >> 32) & 0x3ffffff))
#define IMG_K(h) ((uint32_t)(h))
// An ARH1 index or archive that mod folders change (vf_open, "Archive members of mod folders"): bit 57 (bit 61 after FH_OUT), slot in bits 0..23, generation in bits 24..56
#define VF_HANDLE(slot, gen) ((1ull << 57) | (((uint64_t)(gen) & 0x1ffffffffull) << 24) | ((uint64_t)(slot) & 0xffffffu))
#define VF_H(h) (((h) >> 57) == 1)
#define VF_SLOT(h) ((uint32_t)((h) & 0xffffffu))
#define VF_GEN(h) ((uint64_t)(((h) >> 24) & 0x1ffffffffull))
// On Horizon a FileHandle is a pointer to the SDK's FileAccessor, a heap object, so its low bits are clear, and a game may use them: Metroid Prime 4's file device masks
// them off (handle & ~7) before ReadFile, which read image entry 7 as entry 0 (another file, then a null pointer at boot). The guest sees the host's handle shifted
// left by 4, 16-byte aligned as AArch64 heap blocks are (the image flag then lands on bit 62, as before): FH_OUT where a handle goes to the guest, FH_IN in each call that takes one
#define FH_OUT(h) ((uint64_t)(h) << 4)
#define FH_IN(h) ((uint64_t)(h) >> 4)
typedef struct {
    char name[32]; char dir[1024]; char overlay[4096]; char commit[1024];
    romfs_img *img;                  // non-NULL: dir is a RomFS image file
    int ro, immutable;
    int releasable;                  // save data, add-on content and cache storage release their names at Unmount
    int released;                    // a releasable entry after its Unmount: kept for open handles and a later mount of its target, matched by no name (mnt_is)
    int txn_root;                    // canonical mount entry for this backing transaction, or -1
    int sync_user;                   // cloud-sync slot (0..DM_USERS-1) for save mounts, or -1
    _Atomic int poison;              // failure state belongs to this backing, not to the process
    _Atomic uint64_t work_gen;       // bumped when rollback swaps out the working tree, invalidating prior writable handles
    _Atomic uint64_t mount_gen;      // bumped on mount/reuse/unmount to invalidate stale archive cache entries
    _Atomic uint64_t first_write_ns;
} mount_t;
static mount_t g_mnt[MAX_MOUNT];   // commit non-empty = transactional save mount
static int g_nmnt;
// Whether entry m is mounted under the n-byte name s; a released entry (host_unmount) is under none
static int mnt_is(const mount_t *m, const char *s, size_t n) { return !m->released && strlen(m->name) == n && !strncmp(m->name, s, n); }
static int mnt_named(const mount_t *m, const char *name) { return mnt_is(m, name, strlen(name)); }
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_path_lock = PTHREAD_MUTEX_INITIALIZER;
static void path_unlock(pthread_mutex_t **m) { pthread_mutex_unlock(*m); }
#define PATH_LOCK() pthread_mutex_t *path_guard __attribute__((cleanup(path_unlock))) = &g_path_lock; pthread_mutex_lock(path_guard)
static uint8_t g_fmode[65536];              // fd → open mode
static _Atomic uint16_t g_ftxn[65536];       // fd → 1-based canonical transaction index, or 0
static _Atomic uint64_t g_fgen[65536];       // fd → txn_root work_gen captured at open
static _Atomic int g_save_writes;           // number of writes on the save mount (shared by the injection point and the commit log)
static pthread_once_t g_save_test_once = PTHREAD_ONCE_INIT;
static int g_save_kill_n, g_save_fail_n, g_save_fail_e;
static void save_test_init(void) {
    const char *k = getenv("DM_TEST_KILL_AT"), *f = getenv("DM_TEST_FS_FAIL");
    g_save_kill_n = k && !strncmp(k, "write:", 6) ? atoi(k + 6) : 0;
    if (f && !strncmp(f, "write:", 6)) { g_save_fail_n = atoi(f + 6); const char *c = strchr(f + 6, ':'); g_save_fail_e = c ? atoi(c + 1) : ENOSPC; }
}
static pthread_rwlock_t g_txn_lock[MAX_MOUNT];
static pthread_once_t g_txn_lock_once = PTHREAD_ONCE_INIT;
static void txn_locks_init(void) { for (int i = 0; i < MAX_MOUNT; i++) pthread_rwlock_init(&g_txn_lock[i], NULL); }
static void txn_unlock(pthread_rwlock_t **m) { if (*m) pthread_rwlock_unlock(*m); }
// Write failures are refused per transaction: on the real device save space is reserved when the save is created, overwrites cannot fail, and the game does not check the return values of WriteFile / SetFileSize either, it Commits as usual after a failure
// (after injecting a failure on the 1st write, the committed save file was 0 bytes). When a host write fails (disk full etc., really possible on iOS):
// if any save write / set-size failed between the last Commit and this Commit, this Commit is refused -- the committed version is unchanged, the working directory is discarded and re-cloned from the committed version,
// and the front end is notified (front_save_failed); the next transaction (the game's next full save rewrite) is attempted as usual and committed if it succeeds. Each backing save records its own first error.
// The same host directory can have several guest mount names, but independent
// save directories must never consume each other's failure state.
static void save_poison_txn(int txn, int e) {
    // Callers use a published, permanent mount slot. Failed fd I/O does not
    // hold the path lock, so it must not read the mutable mount count.
    if (txn < 0 || txn >= MAX_MOUNT) return;
    int z = 0;
    atomic_compare_exchange_strong(&g_mnt[txn].poison, &z, e ? e : EIO);
}
static void save_poison(int e) { // Test helper: poison the first mounted transaction.
    for (int i = 0; i < g_nmnt; i++) if (g_mnt[i].txn_root == i) { save_poison_txn(i, e); return; }
}
// The default weak implementation only logs (Mac); the iOS front end provides a strong implementation of the same name that shows a native alert. Called on the game thread, the front end switches to the main thread itself
__attribute__((weak)) void front_save_failed(int err) { LOG("front_save_failed(errno=%d): no front end attached (default weak implementation)", err); }
// DM_FSLOG=<file>: each ReadFile logs one TSV line "seconds since boot\tguest path\toffset\tlength\tguest buffer address" (which bytes boot read, for offline reverse lookup against the manifest).
// The path is the one the file was opened by: a host file's per descriptor (g_fdpath), a packed RomFS image entry's per mount and entry (g_imgpath, one array per mount at its first
// logged open), as an image handle is no descriptor. Every open of an image entry is the same handle, so an entry open twice at once under two spellings logs the latest one.
// The first open of either kind opens the log, as a game may read its RomFS before it opens any host file
static FILE *g_fslog; static char *g_fdpath[4096]; static char **g_imgpath[MAX_MOUNT]; static _Atomic int g_fslog_ready; static pthread_mutex_t g_fslog_lock = PTHREAD_MUTEX_INITIALIZER;
static void fslog_init(void) {   // under the lock: another thread's first open waits until the log is open, and its path is noted in it
    if (atomic_load_explicit(&g_fslog_ready, memory_order_acquire)) return;
    pthread_mutex_lock(&g_fslog_lock);
    if (!atomic_load_explicit(&g_fslog_ready, memory_order_relaxed)) {
        const char *e = getenv("DM_FSLOG"); if (e && !(g_fslog = fopen(e, "w"))) die("cannot open DM_FSLOG %s", e);
        if (g_fslog) setvbuf(g_fslog, NULL, _IOLBF, 0);   // line-buffered: runs end at the time-limit alarm or a crash, which never flush stdio
        atomic_store_explicit(&g_fslog_ready, 1, memory_order_release);
    }
    pthread_mutex_unlock(&g_fslog_lock);
}
static void fslog_open(uint64_t h, const char *path) {   // h: the host handle (FH_IN form), a descriptor or an image entry
    fslog_init(); if (!g_fslog) return;
    pthread_mutex_lock(&g_fslog_lock);
    char **slot = NULL;
    if (IMG_H(h)) { int mi = IMG_M(h);
        if (!g_imgpath[mi]) g_imgpath[mi] = calloc(g_mnt[mi].img->n, sizeof *g_imgpath[mi]);
        if (g_imgpath[mi]) slot = &g_imgpath[mi][IMG_K(h)];
    } else if (h < 4096) slot = &g_fdpath[h];
    if (slot && (!*slot || strcmp(*slot, path))) { free(*slot); *slot = strdup(path); }
    pthread_mutex_unlock(&g_fslog_lock);
}
static const char *fslog_path(uint64_t h) {   // under g_fslog_lock
    const char *p = IMG_H(h) ? (g_imgpath[IMG_M(h)] ? g_imgpath[IMG_M(h)][IMG_K(h)] : NULL) : h < 4096 ? g_fdpath[h] : NULL;
    return p ? p : "?";
}

// First-use stalls of the RomFS image's reads (DM_FS_STALL_MS=<ms>, default 8; 0 = off): each successful read of the first image mount is timed (one clock pair) and told apart by the
// bytes it covers, as a set of the image ranges read this session: a read with any byte not read before waited on new bytes ("first use": the storage's cold latency), a read of
// bytes already read is served by the OS cache ("repeat"). Totals and the worst read of both classes, and a histogram of the first-use reads' times for p50 and p99, sit under one
// mutex (a game's loader threads read in parallel). Folder mounts, add-on content and every image after the first are not measured: their reads never touch these counters
typedef struct { uint64_t a, b; } fs_rng;   // [a, b) in image coordinates
enum { STALL_BUCKETS = 160, STALL_DEFAULT_MS = 8, STALL_FLOOD = 16 };
static struct { fs_rng *r; uint64_t n, cap;   // the coverage set: ascending, no empty entries
    uint64_t reads[2], bytes[2], ns[2], worst[2];   // [0] first use, [1] repeat
    uint32_t hist[STALL_BUCKETS];   // first-use read times in quarter-octaves of microseconds
    uint64_t stalls, sum_bytes, next_sum_ns; } g_stall;
static pthread_mutex_t g_stall_lock = PTHREAD_MUTEX_INITIALIZER;
static _Atomic int g_stall_ms = -1;   // -1 unread; 0 off: the read path then costs this one relaxed load
static _Atomic int g_stall_mi = -1;   // the mount index whose image is measured: the first image mount that is not add-on content

// Insert [a, b) and merge with the entries it overlaps (a right-adjacent one stays its own): returns the bytes it added, 0 when all of it was covered. O(log n) to find, O(k) over the k entries it touches
static uint64_t fs_rng_add(uint64_t a, uint64_t b) {
    fs_rng *s = g_stall.r; uint64_t *n = &g_stall.n;
    if (a >= b) return 0;
    uint64_t lo = 0, hi = *n;
    while (lo < hi) { uint64_t mid = lo + (hi - lo) / 2; if (s[mid].b < a) lo = mid + 1; else hi = mid; }   // the first entry whose b >= a
    uint64_t i = lo, covered = 0, ka = a, kb = b;
    while (i < *n && s[i].a < b) {
        uint64_t ia = s[i].a > a ? s[i].a : a, ib = s[i].b < b ? s[i].b : b;
        if (ib > ia) covered += ib - ia;
        if (s[i].a < ka) ka = s[i].a;
        if (s[i].b > kb) kb = s[i].b;
        i++;
    }
    if (covered >= b - a) return 0;
    uint64_t rest = *n - i, need = lo + 1 + rest;
    if (need > g_stall.cap) { uint64_t nc = g_stall.cap ? g_stall.cap * 2 : 64; while (need > nc) nc *= 2; fs_rng *t = realloc(s, nc * sizeof *t); if (!t) return 0; s = g_stall.r = t; g_stall.cap = nc; }
    if (rest && i != lo + 1) memmove(s + lo + 1, s + i, rest * sizeof *s);
    s[lo] = (fs_rng){ka, kb}; *n = need;
    return b - a - covered;
}
static int stall_bucket(uint64_t ns) {   // microseconds below 4 take a bucket each, then four buckets to every doubling
    uint64_t us = ns / 1000; if (us < 4) return (int)us;
    int e = 63 - __builtin_clzll(us), b = (e - 1) * 4 + (int)((us >> (e - 2)) & 3);
    return b < STALL_BUCKETS ? b : STALL_BUCKETS - 1;
}
static double stall_bucket_hi_ms(int b) {   // the upper edge of a bucket in ms
    if (b < 4) return (b + 1) / 1e3;
    int e = b / 4 + 1, sub = b % 4; return (double)((uint64_t)(5 + sub) << (e - 2)) / 1e3;
}
static double stall_pct_ms(double p) {   // the p-th percentile of the first-use reads, as the upper edge of its bucket (at most 25% over the read's time); caller holds the lock
    uint64_t want = (uint64_t)(p * (double)g_stall.reads[0] + 0.999999), seen = 0;
    if (want < 1) want = 1;
    for (int b = 0; b < STALL_BUCKETS; b++) if ((seen += g_stall.hist[b]) >= want) return stall_bucket_hi_ms(b);
    return g_stall.worst[0] / 1e6;
}
static void stall_summary_line(void) {   // the totals so far; caller holds no lock
    pthread_mutex_lock(&g_stall_lock);
    uint64_t r0 = g_stall.reads[0], b0 = g_stall.bytes[0], n0 = g_stall.ns[0], w0 = g_stall.worst[0], r1 = g_stall.reads[1], b1 = g_stall.bytes[1], n1 = g_stall.ns[1], w1 = g_stall.worst[1];
    double p50 = stall_pct_ms(0.50), p99 = stall_pct_ms(0.99);
    if (p99 > w0 / 1e6) p99 = w0 / 1e6;   // a bucket's edge never reads above the worst
    if (p50 > w0 / 1e6) p50 = w0 / 1e6;
    g_stall.sum_bytes = b0;
    pthread_mutex_unlock(&g_stall_lock);
    LOG("[fs] image reads: first use %llu reads, %.1f MiB, %.0f ms (p50 %.1f, p99 %.1f, worst %.1f); repeat %llu reads, %.1f MiB, %.0f ms (worst %.1f)",
        (unsigned long long)r0, b0 / 1048576.0, n0 / 1e6, p50, p99, w0 / 1e6, (unsigned long long)r1, b1 / 1048576.0, n1 / 1e6, w1 / 1e6);
}
// The graceful exit and atexit (a player's quit): one summary when first-use bytes grew since the last one
void dm_fs_stall_summary(void) {
    pthread_mutex_lock(&g_stall_lock); int grew = g_stall.bytes[0] > g_stall.sum_bytes; pthread_mutex_unlock(&g_stall_lock);
    if (grew) stall_summary_line();
}
static int stall_init(void) {
    const char *e = getenv("DM_FS_STALL_MS"); int ms = e && *e ? atoi(e) : STALL_DEFAULT_MS;
    if (ms < 0) ms = STALL_DEFAULT_MS;
    int unset = -1; atomic_compare_exchange_strong_explicit(&g_stall_ms, &unset, ms, memory_order_relaxed, memory_order_relaxed);
    return atomic_load_explicit(&g_stall_ms, memory_order_relaxed);
}
// Whether reads of mount mi are measured: an image that is not add-on content, the first one that reads
static int stall_mount(int mi) {
    const mount_t *m = &g_mnt[mi];
    if (!m->img || m->releasable) return 0;
    int cur = atomic_load_explicit(&g_stall_mi, memory_order_relaxed);
    if (cur < 0) { int none = -1; if (atomic_compare_exchange_strong_explicit(&g_stall_mi, &none, mi, memory_order_relaxed, memory_order_relaxed)) { atexit(dm_fs_stall_summary); return 1; } cur = none; }
    return cur == mi;
}
// One successful image read of [a, a + len) in image coordinates between t0 and t1. The first STALL_FLOOD stalls log, then the power-of-two counts; a summary follows at most every 10 s while first-use bytes grow
static void stall_note(uint64_t a, size_t len, uint64_t t0, uint64_t t1, int thr_ms) {
    if (!len) return;
    uint64_t ns = t1 - t0, stall = 0; int sum = 0;
    pthread_mutex_lock(&g_stall_lock);
    uint64_t added = fs_rng_add(a, a + len);
    int c = added ? 0 : 1;   // a read with any new byte waited on it
    g_stall.reads[c]++; g_stall.bytes[c] += added ? added : len; g_stall.ns[c] += ns; if (ns > g_stall.worst[c]) g_stall.worst[c] = ns;
    if (!c) { g_stall.hist[stall_bucket(ns)]++; if (ns >= (uint64_t)thr_ms * 1000000ull) stall = ++g_stall.stalls; }
    if (!g_stall.next_sum_ns) g_stall.next_sum_ns = t1 + 10000000000ull;
    else if (t1 >= g_stall.next_sum_ns) { g_stall.next_sum_ns = t1 + 10000000000ull; sum = g_stall.bytes[0] > g_stall.sum_bytes; }
    pthread_mutex_unlock(&g_stall_lock);
    if (stall && (stall <= STALL_FLOOD || !(stall & (stall - 1)))) {
        if (stall <= STALL_FLOOD) LOG("[fs] first-use read waited %.1f ms for %.1f KiB at image offset 0x%llx", ns / 1e6, len / 1024.0, (unsigned long long)a);
        else LOG("[fs] first-use read waited %.1f ms for %.1f KiB at image offset 0x%llx (stall %llu)", ns / 1e6, len / 1024.0, (unsigned long long)a, (unsigned long long)stall);
    }
    if (sum) stall_summary_line();
}

static const char *envdir(const char *var, const char *rel, char *buf, size_t n) {
    const char *v = getenv(var);
    if (v) return v;
    snprintf(buf, n, "%s%s/%s", getenv("DM_ROOT") ?: getenv("HOME"), getenv("DM_ROOT") ? "" : "/dm-work", rel); return buf;
}

// Steps that end in a failed write: test injection DM_TEST_FS_FAILAT=<point>[:<count>][,...] -- in a save transaction, mountclone (clone the work directory at mount),
// reclone (reclone after a refused commit), guestname (write the guest name after a rename), renameback (rename rollback) fail with ENOSPC for the first <count> times (default 1),
// to check "no exit, committed version unchanged, next commit works" (tests/t_fs.c 6). Without the variable it costs one getenv
static int dm_fs_test_fail(const char *pt) {
    static char spec[256]; static int cnt[8]; const char *e = getenv("DM_TEST_FS_FAILAT"); if (!e || !e[0]) return 0;
    if (strcmp(spec, e)) { strlcpy(spec, e, sizeof spec); memset(cnt, 0, sizeof cnt); }   // a new set of injections starts counting from zero
    size_t L = strlen(pt); int k = 0;
    for (const char *q = spec; *q && k < 8; k++) { const char *end = strchr(q, ','); size_t n = end ? (size_t)(end - q) : strlen(q);
        if (n >= L && !strncmp(q, pt, L) && (n == L || q[L] == ':')) { int lim = n > L ? atoi(q + L + 1) : 1; if (cnt[k] < lim) { cnt[k]++; errno = ENOSPC; LOG("DM_TEST_FS_FAILAT: %s fails with ENOSPC (#%d)", pt, cnt[k]); return 1; } return 0; }
        q = end ? end + 1 : q + n; }
    return 0;
}
static int rm_tree(const char *p);
// Reads and checks a RomFS image's header and index; NULL (and a red line) when it is not a complete image
static romfs_img *img_open(const char *path) {
    romfs_img *m = romfs_image_open(path);
    if (m) LOG("fs RomFS image %s: %llu entries", path, (unsigned long long)m->n);
    else LOG("[RED] fs RomFS image %s is not a complete image (copied in part? errno=%d)", path, errno);
    if (m && m->damaged) LOG("[RED] fs RomFS image %s: damaged files %llu: they failed the NCA's hash check when it was extracted (a damaged NSP, --allow-damaged); a crash or a wrong picture may come from their bytes", path, (unsigned long long)m->damaged);
    return m;
}
// The entry a path names in an image: each component is a binary search of its directory's children, which the packer sorted by name (bytes, a shorter prefix first)
static int64_t img_find(const romfs_img *m, const char *rest) {
    uint64_t k = 0;
    while (*rest) {
        while (*rest == '/') rest++;
        if (!*rest) break;
        const char *end = strchr(rest, '/'); if (!end) end = rest + strlen(rest);
        size_t len = end - rest;
        if (!(len == 1 && rest[0] == '.')) {
            if (m->e[k].type) { errno = ENOTDIR; return -1; }
            uint64_t lo = m->e[k].a, hi = lo + m->e[k].b; int found = 0;
            while (lo < hi) {
                uint64_t mid = lo + (hi - lo) / 2; const img_ent *x = &m->e[mid];
                int c = memcmp(m->names + x->name, rest, x->nlen < len ? x->nlen : len);
                if (!c) c = (x->nlen > len) - (x->nlen < len);
                if (!c) { k = mid; found = 1; break; }
                if (c < 0) lo = mid + 1; else hi = mid;
            }
            if (!found) { errno = ENOENT; return -1; }
        }
        rest = end;
    }
    return (int64_t)k;
}
// Horizon's file system accessor turns each backslash in a path into a slash before it normalizes the path (FileSystemAccessor::SetUpPath, InitializeWithReplaceBackslash),
// on every mount but the PC host's: Metroid Prime 4 (SDK 19) names its RomFS files rom:\StartupUI.pak. Each guest path resolver takes p through here first: p itself, or
// its copy in buf with slashes (a path too long for buf is left as it is, and is not found)
static const char *fwd_slashes(const char *p, char *buf, size_t n) {
    if (!p || !strchr(p, '\\') || strlen(p) >= n) return p;
    size_t i = 0; for (; p[i]; i++) buf[i] = p[i] == '\\' ? '/' : p[i];
    buf[i] = 0; return buf;
}
static int norm_rest(const char *rest, char *out, size_t n);
static const char *normalize_rest(const char *rest, char *out, size_t n);
static int rom_overlay_path(const mount_t *m, const char *rest, char *out, size_t n);
// A path on an image mount: returns 1 with the mount in *mi and the entry in *k (-1 with errno set when there is none); 0 for a path on any other mount, or one an overlay folder (DM_ROMFS_OVERLAY) has, which then opens as a host file
static int img_path(const char *p, int *mi, int64_t *k) {
    PATH_LOCK(); char fwd[1024]; p = fwd_slashes(p, fwd, sizeof fwd); const char *c = p ? strchr(p, ':') : NULL; if (!c) return 0;
    size_t ln = c - p;
    for (int i = 0; i < g_nmnt; i++) {
        if (!mnt_is(&g_mnt[i], p, ln)) continue;
        if (!g_mnt[i].img) return 0;
        char normed[1024]; const char *rest = normalize_rest(c + 1, normed, sizeof normed); *mi = i;
        if (!rest) { *k = -1; return 1; }
        char ov[1024]; if (g_mnt[i].overlay[0] && rom_overlay_path(&g_mnt[i], rest, ov, sizeof ov)) return 0;
        *k = img_find(g_mnt[i].img, rest); return 1;
    }
    return 0;
}
static void save_old_names(const char *from, const char *to);
static void vf_invalidate_mount(int mi);
static Result mount_impl(const char *name, const char *dir, int ro, int txn, int releasable, int immutable, const char *overlay, int sync_user) {
    const char *ov = overlay && *overlay ? overlay : "";
    pthread_once(&g_txn_lock_once, txn_locks_init);
    PATH_LOCK(); pthread_mutex_lock(&g_lock);
    int back = -1, root = -1;
    for (int i = 0; i < g_nmnt; i++) {
        const mount_t *m = &g_mnt[i];
        const char *backing = m->commit[0] ? m->commit : m->dir;
        if (mnt_named(m, name)) {
            // A second save caller does not own the first caller's mount.
            // Returning success would let either caller unmount the active transaction.
            Result r = RES_MOUNT_NAME_EXISTS;
            if (!txn) r = !strcmp(backing, dir) && m->ro == ro && m->immutable == immutable ? RES_OK : RES_PATH_EXISTS;
            pthread_mutex_unlock(&g_lock); return r;
        }
        if (strcmp(backing, dir)) continue;
        if (txn && !m->released && m->txn_root >= 0) root = m->txn_root;
        if (!releasable || !m->releasable || !m->released) continue;
        if (txn) {
            // Reuse released save entries. Read-only save entries hold no image or transaction handle.
            if (m->txn_root >= 0 && (back < 0 || i == m->txn_root)) back = i;
            else if (back < 0 && m->ro && !m->immutable) back = i;
        } else if (m->txn_root < 0 && m->ro == ro && m->immutable == immutable) back = i;
    }
    if (!txn && back >= 0) {
        strlcpy(g_mnt[back].name, name, sizeof g_mnt[0].name);
        strlcpy(g_mnt[back].overlay, ov, sizeof g_mnt[0].overlay);
        g_mnt[back].released = 0;
        atomic_fetch_add(&g_mnt[back].mount_gen, 1);
        pthread_mutex_unlock(&g_lock);
        if (!ro) mkdir(dir, 0755);
        LOG("fs mount %s: → %s (%s%sthe entry it had before its unmount)", name, dir, ro ? "read-only, " : "", ov[0] ? "overlay first, " : "");
        return RES_OK;
    }
    if (back < 0 && g_nmnt >= MAX_MOUNT) die("mount table full");
    int slot = back >= 0 ? back : g_nmnt++;
    mount_t *m = &g_mnt[slot];
    strlcpy(m->name, name, sizeof m->name);
    m->ro = ro; m->immutable = immutable; m->releasable = releasable; m->released = 0;
    strlcpy(m->overlay, ov, sizeof m->overlay);
    atomic_fetch_add(&m->mount_gen, 1);
    // The transaction directory cannot be set up (leftovers cannot be cleared / clone failed, which really happens on a full disk): do not exit; mount the committed directory read-only -- saves still read, every write fails, commits are no-ops, the committed version is untouched, and the front end is told
    // (each of these three failures used to call die: with the phone's storage full the game exited as soon as it mounted its saves)
    int txn_err = 0;
    if (root >= 0) {   // a second writable name shares the live transaction, including its pending writes
        if (slot != root) { strlcpy(m->commit, g_mnt[root].commit, sizeof m->commit); strlcpy(m->dir, g_mnt[root].dir, sizeof m->dir); }
        m->txn_root = root;
        m->sync_user = g_mnt[root].sync_user;
    } else if (txn) {
        m->commit[0] = 0; m->txn_root = -1; m->sync_user = -1;
        char work[1100], neu[1100]; snprintf(work, sizeof work, "%s.work", dir); snprintf(neu, sizeof neu, "%s.new", dir);
        mkdir(dir, 0755);
        save_old_names(dir, dir);   // after the cloud's save came in (it may hold such names too), and under the locks the cloud sender's snapshot takes (dm_fs_snapshot_committed)
        const char *why = NULL;
        if (!access(work, F_OK) && rm_tree(work)) why = "cannot clear the work directory left over from last time";
        else if (!access(neu, F_OK) && rm_tree(neu)) why = "cannot clear the .new left over from last time";
        else if (dm_fs_test_fail("mountclone") || clonefile(dir, work, 0))   // ENOTSUP: HFS+ and exFAT can neither clone nor swap directories (RENAME_SWAP), so no transaction can work on them
            why = errno == ENOTSUP ? "the save folder's filesystem cannot clone directories (save transactions need APFS: set DM_SAVE to a folder on an APFS volume)" : "cloning the work directory failed";
        if (why) { txn_err = errno ? errno : EIO; m->ro = 1; m->immutable = 0; strlcpy(m->dir, dir, sizeof m->dir);
            LOG("[RED] save transaction: %s (%s, errno=%d) -- mounting the committed directory %s read-only instead: saves cannot be written this session, the committed version is unchanged", why, work, txn_err, dir); }
        else {
            strlcpy(m->commit, dir, sizeof m->commit);
            m->txn_root = slot;
            m->sync_user = sync_user;
            atomic_store(&m->poison, 0);
            atomic_fetch_add(&m->work_gen, 1);
            atomic_store(&m->first_write_ns, 0);
            strlcpy(m->dir, work, sizeof m->dir); }
    } else { m->commit[0] = 0; m->txn_root = -1; m->sync_user = -1; strlcpy(m->dir, dir, sizeof m->dir); }
    m->img = NULL;
    struct stat ist;
    if (ro && !txn) {   // game files: a RomFS folder, or a RomFS image file in its place
        // A path that is neither is a stale or mistyped one (an old run command still naming the RomFS folder a rebuild replaced with RomFS.img): stop here, not at the game's
        // first failed read (Echoes of Wisdom crashed 0.3 s after nnMain, GitHub issue #615). Add-on content and system data check their own paths before they mount
        if (stat(dir, &ist) || !(S_ISDIR(ist.st_mode) || S_ISREG(ist.st_mode)))
            die("the game files %s (%s:) are missing: neither a folder nor a RomFS image (the rom mount is DM_ROMFS, or $DM_ROOT/romfs when DM_ROMFS is unset)", dir, name);
        if (S_ISREG(ist.st_mode) && !(m->img = img_open(dir))) die("the game files %s are not a complete RomFS image", dir);
    }
    pthread_mutex_unlock(&g_lock);
    if (txn_err) front_save_failed(txn_err);
    if (!ro && !txn) mkdir(dir, 0755);
    LOG("fs mount %s: → %s%s%s", name, m->dir, ro || txn_err ? " (read-only)" : txn ? " (transactional save: work directory, swapped in atomically on Commit)" : "", m->overlay[0] ? " (overlay first)" : "");
    return RES_OK;
}
static Result mount_save_ex(const char *name, const char *dir, int ro, int txn, int sync_user) { return mount_impl(name, dir, ro, txn, 1, 0, NULL, sync_user); }
static Result mount_ex(const char *name, const char *dir, int ro, int txn) { return mount_impl(name, dir, ro, txn, 1, 0, NULL, -1); }
static Result mount(const char *name, const char *dir, int ro) { return mount_impl(name, dir, ro, 0, 0, ro, NULL, -1); }

// Add-on content and cache storage under a name the game gives back. On Horizon Unmount releases the name and the next mount under it gets the target it names: Pokémon Friends'
// AocVersionCheker mounts each add-on as "AVCtitle", reads its AocVersion/AocVersion_<label>.json and unmounts it, and Taiko no Tatsujin: Rhythm Festival's plugin mounts cache
// storage index 1, unmounts it, and mounts index 2 under the same name. The host's table keeps its entries, as an open image file names its entry by index (IMG_HANDLE): Unmount
// marks a releasable entry released (host_unmount; it keeps its name for the log, and no name lookup matches it, mnt_is), and a later mount of the same target and mode takes that
// entry back under the same lock, so cycling indices does not grow the table. A different target under a name still in use is refused with RES_PATH_EXISTS, as on Horizon.
static Result mount_releasable(const char *name, const char *dir, int ro) { return mount_impl(name, dir, ro, 0, 1, ro, NULL, -1); }
// Unmount of a host mount: returns 1 if the host owns the name (releasing it when releasable; the entry and any open image stay so handles left open still read),
// 0 when the name is not in the host's table (so h_fs_Unmount may release an SDK-owned mount with no host lock held)
static int host_unmount(const char *name) {
    char released_dir[sizeof g_mnt[0].dir] = "";
    int found = 0, released_mi = -1;
    {
        PATH_LOCK(); pthread_mutex_lock(&g_lock);
        for (int i = 0; i < g_nmnt; i++)
            if (mnt_named(&g_mnt[i], name)) {
                found = 1;
                if (g_mnt[i].releasable) {
                    g_mnt[i].released = 1;
                    atomic_fetch_add(&g_mnt[i].mount_gen, 1);
                    released_mi = i;
                    strlcpy(released_dir, g_mnt[i].dir, sizeof released_dir);
                    int txn = g_mnt[i].txn_root;
                    if (txn >= 0) {
                        int j = 0;
                        while (j < g_nmnt && (g_mnt[j].released || g_mnt[j].txn_root != txn)) j++;
                        if (j == g_nmnt) {
                            // The next writable mount clones the committed save. Old writable handles cannot touch that transaction.
                            pthread_rwlock_wrlock(&g_txn_lock[txn]);
                            atomic_fetch_add(&g_mnt[txn].work_gen, 1);
                            pthread_rwlock_unlock(&g_txn_lock[txn]);
                        }
                    }
                }
                break;
            }
        pthread_mutex_unlock(&g_lock);
    }
    if (released_mi >= 0) vf_invalidate_mount(released_mi);
    if (released_dir[0]) LOG("fs unmount %s: released (%s)", name, released_dir);
    return found;
}

// APFS is case-insensitive by default, Horizon paths are case-sensitive: every component is looked up exactly by guest name.
// Ordinary host names are unchanged; only when a name collides on the host is a separate physical name chosen, with the guest name stored in an xattr.
// clonefile preserves xattr, so save Commit/remount needs no separate mapping table; enumeration must not leak physical aliases.
#define FS_GUEST_NAME "org.d2rmobile.guest-name"   // the name this host has always used: existing saves carry it, so it is kept
static int guest_name(const char *parent, const char *physical, char *out, size_t n) {
    // Only the physical names chosen on a case collision (.dm-case-N) carry the xattr (set_guest_name writes it only when the physical name differs from the guest name); any other physical name is the guest name,
    // so no per-entry getxattr is needed -- that was one system call per entry when listing, seconds for the 216,000 entries Engage walks in RomFS at boot
    if (strncmp(physical, ".dm-case-", 9)) { strlcpy(out, physical, n); return 1; }
    char p[1280]; snprintf(p, sizeof p, "%s/%s", parent, physical);
    ssize_t k = getxattr(p, FS_GUEST_NAME, out, n - 1, 0, XATTR_NOFOLLOW);
    if (k >= 0) { out[k] = 0; return 1; }
    if (errno != ENOATTR) return 0;
    strlcpy(out, physical, n); return 1;
}
// The next entry of a directory, without . and ..: NULL at its end with errno 0, NULL with errno set when reading failed. readdir answers both with NULL and only errno tells them apart:
// a failure read as the end gave a short listing, which a name index kept for the whole run (each later open of a name after it not found) and a clean reported as done
static struct dirent *dir_next(DIR *d) {
    struct dirent *e;
    do { errno = 0; e = readdir(d); } while (e && (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")));
    return e;
}
// Name index of the directories of immutable read-only mounts (RomFS, add-on content, system data): guest name → physical name, sorted by guest name.
// The mount table is resident and an immutable mount does not change for the whole process, whereas read-only save mounts can see sibling commits and scan live.
// The entry-by-entry comparison below calls getxattr on every entry of the parent directory for each path component:
// Engage's voice bank directories have 38,000 entries, and walking the whole RomFS at boot (9,680 directories) took about 17 s of black screen on the Mac and longer on the phone;
// in play every audio file Wwise opened also took tens of milliseconds, all while holding the global path lock. Callers all hold PATH_LOCK (like host_path_ex), so the index takes no lock of its own.
typedef struct { const char *guest, *phys; } name_ent;
typedef struct dir_index { struct dir_index *next; uint64_t hash; char *path; size_t n; name_ent *e; char *pool; } dir_index;
#define DIR_INDEX_SLOTS 8192
static dir_index *g_dir_index[DIR_INDEX_SLOTS];
static uint64_t fnv1a(const char *s) { uint64_t h = 1469598103934665603ull; while (*s) { h ^= (uint8_t)*s++; h *= 1099511628211ull; } return h; }
static int name_ent_cmp(const void *a, const void *b) { return strcmp(((const name_ent *)a)->guest, ((const name_ent *)b)->guest); }
// Returns NULL when it cannot be built (the directory cannot be opened or read, reading an entry's xattr fails), and nothing is kept: the caller then takes the original path, and the next lookup builds it again
static const dir_index *dir_index_get(const char *dir) {
    uint64_t h = fnv1a(dir); dir_index **slot = &g_dir_index[h % DIR_INDEX_SLOTS];
    for (dir_index *x = *slot; x; x = x->next) if (x->hash == h && !strcmp(x->path, dir)) return x;
    DIR *d = opendir(dir); if (!d) return NULL;
    // First gather the names into one pool (a physical name is stored separately only when it differs from the guest name), with offsets in off[]; they become pointers once the pool stops growing
    size_t n = 0, cap = 64, plen = 0, pcap = 4096; size_t (*off)[2] = malloc(cap * sizeof *off); char *pool = malloc(pcap);
    if (!off || !pool) die("directory index allocation failed");
    struct dirent *e; char guest[0x301]; int ok = 1;
    while ((e = dir_next(d))) {
        if (!guest_name(dir, e->d_name, guest, sizeof guest)) { ok = 0; break; }
        size_t gl = strlen(guest) + 1, same = !strcmp(guest, e->d_name), pl = same ? 0 : strlen(e->d_name) + 1;
        if (n == cap && !(off = realloc(off, (cap *= 2) * sizeof *off))) die("directory index allocation failed");
        while (plen + gl + pl > pcap) if (!(pool = realloc(pool, pcap *= 2))) die("directory index allocation failed");
        off[n][0] = plen; memcpy(pool + plen, guest, gl); plen += gl;
        off[n][1] = same ? off[n][0] : plen; if (!same) { memcpy(pool + plen, e->d_name, pl); plen += pl; }
        n++;
    }
    if (!e && errno) ok = 0;
    closedir(d);
    if (!ok) { free(off); free(pool); return NULL; }
    dir_index *x = calloc(1, sizeof *x); if (!x || !(x->path = strdup(dir)) || !(x->e = malloc((n ? n : 1) * sizeof *x->e))) die("directory index allocation failed");
    for (size_t i = 0; i < n; i++) { x->e[i].guest = pool + off[i][0]; x->e[i].phys = pool + off[i][1]; }
    free(off); qsort(x->e, n, sizeof *x->e, name_ent_cmp);
    x->hash = h; x->n = n; x->pool = pool; x->next = *slot; *slot = x;
    return x;
}
static int path_component(char *parent, size_t n, const char *name, int create, int immutable) {
    if (immutable && !create) {
        const dir_index *x = dir_index_get(parent);
        if (x) {
            name_ent key = {name, NULL}; const name_ent *hit = bsearch(&key, x->e, x->n, sizeof *x->e, name_ent_cmp);
            if (!hit) { errno = ENOENT; return 0; }
            size_t len = strlen(parent), k = strlen(hit->phys);
            if (len + k + 2 > n) { errno = ENAMETOOLONG; return 0; }
            parent[len] = '/'; memcpy(parent + len + 1, hit->phys, k + 1); return 1;
        }
    }
    DIR *d = opendir(parent); if (!d) return 0;
    struct dirent *e; char physical[0x301] = "", guest[0x301];
    while ((e = dir_next(d))) {
        if (!guest_name(parent, e->d_name, guest, sizeof guest)) { closedir(d); return 0; }
        if (!strcmp(guest, name)) { strlcpy(physical, e->d_name, sizeof physical); break; }
    }
    if (!e && errno) { int err = errno; closedir(d); errno = err; return 0; }   // not "not found": the name may be in what was not read
    closedir(d);
    if (!physical[0]) {
        if (!create) { errno = ENOENT; return 0; }
        strlcpy(physical, name, sizeof physical);
        char p[1280]; struct stat st;
        snprintf(p, sizeof p, "%s/%s", parent, physical);
        if (!lstat(p, &st)) { // the exact guest name does not exist, but APFS matched the physical name to another entry
            unsigned i = 0;
            do { snprintf(physical, sizeof physical, ".dm-case-%u", ++i);
                 snprintf(p, sizeof p, "%s/%s", parent, physical); } while (!lstat(p, &st));
        }
        if (errno != ENOENT) return 0;
    }
    size_t len = strlen(parent), k = strlen(physical);
    if (len + k + 2 > n) { errno = ENAMETOOLONG; return 0; }
    parent[len] = '/'; memcpy(parent + len + 1, physical, k + 1); return 1;
}
static int root_path(const char *root, const char *rest, char *out, size_t n) {
    strlcpy(out, root, n);
    while (*rest) {
        while (*rest == '/') rest++;
        if (!*rest) break;
        const char *end = strchr(rest, '/'); if (!end) end = rest + strlen(rest);
        size_t k = end - rest; char part[0x301];
        if (k >= sizeof part) { errno = ENAMETOOLONG; return 0; }
        memcpy(part, rest, k); part[k] = 0;
        if (!strcmp(part, "..")) { errno = ENOENT; return 0; }
        if (strcmp(part, ".") && !path_component(out, n, part, 0, 1)) return 0;   // overlay roots are all RomFS, read-only
        rest = end;
    }
    return 1;
}
static int rom_overlay_path(const mount_t *m, const char *rest, char *out, size_t n) {
    char *roots = strdup(m->overlay);
    if (!roots) die("rom overlay path allocation failed");
    char *save = NULL;
    for (char *root = strtok_r(roots, ":", &save); root; root = strtok_r(NULL, ":", &save)) {
        char candidate[1024];
        if (root_path(root, rest, candidate, sizeof candidate) && !access(candidate, F_OK)) {
            strlcpy(out, candidate, n); free(roots); return 1;
        }
    }
    int found = !m->img && root_path(m->dir, rest, out, n) && !access(out, F_OK);   // an image base is looked up by img_path
    free(roots);
    if (found) return 1;
    errno = ENOENT; return 0;
}
// The path after the mount name is normalized lexically as Horizon's PathNormalizer does: "." is dropped, ".." goes up one level, and going above the root is an error (ResultDirectoryUnobtainable on hardware, reported here as not found).
// Metroid Dread's stream sound paths are "rom:/system/snd/../../sounds/streams/...": ".." used to be reported as not found, and Atk's stream load task got an unexpected error code and aborted (main+0x1225a8c)
static int norm_rest(const char *rest, char *out, size_t n) {
    size_t len = 0; out[0] = 0;
    while (*rest) {
        while (*rest == '/') rest++;
        if (!*rest) break;
        const char *end = strchr(rest, '/'); if (!end) end = rest + strlen(rest);
        size_t k = end - rest;
        if (k == 2 && rest[0] == '.' && rest[1] == '.') {
            if (!len) { errno = ENOENT; return 0; }
            while (len && out[len - 1] != '/') len--;
            if (len) len--;
            out[len] = 0;
        } else if (!(k == 1 && rest[0] == '.')) {
            if (len + 1 + k + 1 > n) { errno = ENAMETOOLONG; return 0; }
            out[len++] = '/'; memcpy(out + len, rest, k); len += k; out[len] = 0;
        }
        rest = end;
    }
    return 1;
}
// Normalize a forward-slash guest path suffix after ':': returns rest unchanged when it has no dot components, out when normalized, or NULL with errno set on error.
static const char *normalize_rest(const char *rest, char *out, size_t n) {
    if (!strstr(rest, "/.") && strcmp(rest, ".") && strcmp(rest, "..") && strncmp(rest, "./", 2) && strncmp(rest, "../", 3))
        return rest;
    return norm_rest(rest, out, n) ? out : NULL;
}
// create only allows the last component to not exist yet; intermediate directories still need an exact match.
static int host_path_ex(const char *p, char *out, size_t n, int *ro, int create) {
    char fwd[1024]; p = fwd_slashes(p, fwd, sizeof fwd); const char *c = strchr(p, ':');
    if (!c) { errno = ENOENT; return 0; }
    size_t ln = c - p;
    for (int i = 0; i < g_nmnt; i++) {
        if (!mnt_is(&g_mnt[i], p, ln)) continue;
        if (ro) *ro = g_mnt[i].ro;
        char normed[1024]; const char *rest = normalize_rest(c + 1, normed, sizeof normed);
        if (!rest) return 0;
        if (g_mnt[i].overlay[0] && !create) return rom_overlay_path(&g_mnt[i], rest, out, n);
        strlcpy(out, g_mnt[i].dir, n);
        while (*rest) {
            while (*rest == '/') rest++;
            if (!*rest) break;
            const char *end = strchr(rest, '/'); if (!end) end = rest + strlen(rest);
            size_t k = end - rest; char part[0x301];
            if (k >= sizeof part) { errno = ENAMETOOLONG; return 0; }
            memcpy(part, rest, k); part[k] = 0;
            if (!strcmp(part, "..")) { errno = ENOENT; return 0; }
            const char *next = end; while (*next == '/') next++;
            if (strcmp(part, ".") && !path_component(out, n, part, create && !*next, g_mnt[i].immutable)) return 0;
            rest = end;
        }
        return 1;
    }
    errno = ENOENT; return 0;
}
static int set_guest_name(const char *hp, const char *path) {
    char fwd[1024]; path = fwd_slashes(path, fwd, sizeof fwd);
    const char *end = path + strlen(path); while (end > path && end[-1] == '/') end--;
    const char *start = end; while (start > path && start[-1] != '/' && start[-1] != ':') start--;
    char guest[0x301]; size_t k = end - start;
    if (k >= sizeof guest) { errno = ENAMETOOLONG; return -1; }
    memcpy(guest, start, k); guest[k] = 0;
    const char *physical = strrchr(hp, '/') + 1;
    if (strcmp(physical, guest)) return setxattr(hp, FS_GUEST_NAME, guest, strlen(guest), 0, XATTR_NOFOLLOW);
    if (!removexattr(hp, FS_GUEST_NAME, XATTR_NOFOLLOW) || errno == ENOATTR) return 0;
    return -1;
}
// Hosts before fwd_slashes took a backslash in a save path as part of the name: save:\savedata0.bin is the file "\savedata0.bin", and save:\dir\f the file "\dir\f" in the save's root.
// Such a name can no longer be reached, so the save reads as empty. At each mount of a committed save, every entry with one moves to the name the game asks for today: entries in from go to
// to, folders on the way are made, and a folder that already exists there is merged. A rename keeps the contents and is atomic, and a kill partway is finished by the next mount, so this needs
// no transaction and no record of what was done. An entry whose new name is taken (the game wrote a new save since), or that would leave its folder (".."), stays as it is.
static void save_old_names(const char *from, const char *to) {
    DIR *d = opendir(from); if (!d) return;
    char **names = NULL; size_t count = 0, cap = 0; struct dirent *e;   // read first: a directory that changes while it is read can skip entries
    while ((e = readdir(d))) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        if (count == cap) { char **w = realloc(names, (cap = cap ? cap * 2 : 16) * sizeof *names); if (!w) break; names = w; }
        if (!(names[count] = strdup(e->d_name))) break;
        count++;
    }
    closedir(d);
    int same = !strcmp(from, to);
    for (size_t i = 0; i < count; i++) {
        char src[1280], dst[1280], guest[0x301], part[0x301] = ""; struct stat st, ds;
        snprintf(src, sizeof src, "%s/%s", from, names[i]);
        if (lstat(src, &st) || !guest_name(from, names[i], guest, sizeof guest)) continue;
        int isdir = S_ISDIR(st.st_mode);
        if (same && !strchr(guest, '\\')) { if (isdir) save_old_names(src, src); continue; }   // nearly every entry: no lookup in a folder that may be large
        strlcpy(dst, to, sizeof dst);
        int ok = 1;
        for (const char *s = guest; ok && *s; ) {
            while (*s == '\\') s++;
            size_t k = strcspn(s, "\\"); if (!k) break;
            memcpy(part, s, k); part[k] = 0; s += k;
            while (*s == '\\') s++;
            ok = strcmp(part, ".") && strcmp(part, "..") && path_component(dst, sizeof dst, part, 1, 0);
            if (ok && *s) {   // a folder on the way
                if (!lstat(dst, &ds)) ok = S_ISDIR(ds.st_mode);
                else ok = !mkdir(dst, 0755) && !set_guest_name(dst, part);
            }
        }
        if (!ok) LOG("save: %s stays as it is: it has no place under today's path rules", src);
        else if (lstat(dst, &ds)) {
            if (rename(src, dst) || set_guest_name(dst, part)) LOG("save: %s could not become %s (errno=%d)", src, dst, errno);
            else { LOG("save: %s is now %s (a name from a host before backslashes separated paths)", src, dst); if (isdir) save_old_names(dst, dst); }
        } else if (isdir && S_ISDIR(ds.st_mode)) { save_old_names(src, dst); rmdir(src); }   // rmdir refuses a folder that still holds an entry that stayed
        else LOG("save: %s stays as it is: %s already exists (the game cannot see the old one)", src, dst);
    }
    for (size_t i = 0; i < count; i++) free(names[i]);
    free(names);
}
static Result err_res(const char *op, const char *path) {
    if (errno == ENOENT || errno == ENOTDIR) { if (g_flag.fs) LOG("fs %s not found: %s", op, path); return RES_PATH_NOT_FOUND; }   // Logged under DM_FS=1 (the game often probes with "not found", not logged by default)
    if (errno == EEXIST) return RES_PATH_EXISTS;
    LOG("fs %s %s failed errno=%d", op, path, errno); return RES_FAIL;
}
// Refuse the next commit of the save transaction behind a guest path's mount (aliases share it), found by the mount name, so a failure before any physical path exists counts too.
// Read-only and non-transactional mounts have none. Callers hold the path lock. Returns whether a transaction was marked.
static int save_poison_path(const char *path, int e) {
    const char *c = strchr(path, ':');
    for (int i = 0; c && i < g_nmnt; i++) if (mnt_is(&g_mnt[i], path, (size_t)(c - path))) {
        if (g_mnt[i].ro || g_mnt[i].txn_root < 0) return 0;
        save_poison_txn(g_mnt[i].txn_root, e); return 1;
    }
    return 0;
}
// What the guest asked for cannot be done (missing, existing, wrong type, not empty, a bad name or argument): Horizon answers these too, and the working copy is unchanged.
// Any other error (ENOSPC, EIO, EACCES, EMFILE...) is the host's, where Horizon's save storage never fails: the game does not check, and its next Commit would publish an incomplete save.
static int fs_guest_error(int e) { return e == ENOENT || e == ENOTDIR || e == EEXIST || e == EISDIR || e == ENOTEMPTY || e == ENAMETOOLONG || e == EILSEQ || e == EINVAL; }
// The result of a failed change in a writable mount: a host error also refuses the save's next commit (the committed version stays, the front end is told).
static Result save_path_error(const char *op, const char *path) {
    int e = errno;
    if (!fs_guest_error(e)) save_poison_path(path, e);
    errno = e; return err_res(op, path);
}
// Cap repeated read-only write errors: a save manager retrying failed writes in a tight loop (e.g. after ENOSPC or non-APFS fallback) can otherwise flood the log
static _Atomic uint64_t g_ro_write_logs;
static void log_ro_write(const char *path) {
    uint64_t k = atomic_fetch_add(&g_ro_write_logs, 1);
    if (k < 8) LOG("fs write to a read-only mount: %s", path);
    else if (k == 8) LOG("fs write to a read-only mount: %s (suppressing further messages)", path);
}
// Name resolution shares one lock with create/rename/enumerate, aliases and xattr are published to the guest together.
#define HP_ACCESS(path, create, mutating) PATH_LOCK(); char hp[1024]; int ro = 0; if (!host_path_ex(path, hp, sizeof hp, &ro, create)) return (mutating) ? save_path_error("path", path) : err_res("path", path)
#define HP_EX(path, create) HP_ACCESS(path, create, 0)
#define HP(path) HP_EX(path, 0)
#define RW() if (ro) { log_ro_write(hp); return RES_FAIL; }
// Create directory / create file: if the target exists, answer "already exists" as a writable mount would -- that is the only failure the game understands (the original save storage never fails to write); with a generic failure it carries on with a null handle
#define RW_CREATE() if (ro) { if (!access(hp, F_OK)) return RES_PATH_EXISTS; log_ro_write(hp); return RES_FAIL; }

// ---------- Mount ----------
HLE_FORCE("_ZN2nn2fs22QueryMountRomCacheSizeEPm", "fsp-srv; rom reads the host directory directly, the cache gets only the minimum size", Result, h_fs_QueryRomCache, size_t *out) { *out = 0x1000; return RES_OK; }
HLE_FORCE("_ZN2nn2fs8MountRomEPKcPvm", "fsp-srv; rom → host RomFS directory", Result, h_fs_MountRom, const char *name, void *cache, size_t sz) { dm_thread_service_request();
    (void)cache; (void)sz; char b[1024];
    return mount_impl(name, envdir("DM_ROMFS", "romfs", b, sizeof b), 1, 0, 0, 1, getenv("DM_ROMFS_OVERLAY"), -1);
}
// Add-on content (DLC) RomFS: DM_AOC_DIR/<index>/, extracted from the player's DLC NSPs by the packing script; mounted read-only, using the directory index like rom.
// The owned index list is reported by the aoc calls in hle_misc.c from the same directory; the game only mounts indices it was given, and a missing directory answers "target not found" (fs 2-1002, as on hardware without that DLC)
#define RES_TARGET_NOT_FOUND 0x7D402u   // fs module 2, description 1002
// The cache a Query…CacheSize asks for is, on Horizon, the RomFS's file table as RomFsFileSystem::GetRequiredWorkingMemorySize sizes it: the directory and file hash tables (4 bytes a bucket)
// and entries (0x18 / 0x20 bytes plus the name, padded to 4). The host reads the files directly and needs no cache, but games take it from heaps sized for the real answer:
// Mario Kart 8 Deluxe mounts its add-on content (two files) with a cache from its 0x3130-byte AocHeap, and with a 4 KB answer the decryption buffer that follows came back null (main+0x87376c).
static size_t romfs_buckets(size_t n) {   // the hash table size of the RomFS builder: 3 below 3 entries, odd below 19, else the next number with no prime factor up to 17
    if (n < 3) return 3;
    if (n < 19) return n | 1;
    while (!(n % 2 && n % 3 && n % 5 && n % 7 && n % 11 && n % 13 && n % 17)) n++;
    return n;
}
static void romfs_tables(const char *dir, size_t *ndir, size_t *dbytes, size_t *nfile, size_t *fbytes, int depth) {
    DIR *d = opendir(dir); struct dirent *e; char hp[1280], g[256];
    if (!d) return;
    while ((e = readdir(d))) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..") || !guest_name(dir, e->d_name, g, sizeof g)) continue;
        size_t name = (strlen(g) + 3) & ~(size_t)3;
        if (e->d_type == DT_DIR) {
            ++*ndir; *dbytes += 0x18 + name;
            if (depth < 64 && snprintf(hp, sizeof hp, "%s/%s", dir, e->d_name) < (int)sizeof hp) romfs_tables(hp, ndir, dbytes, nfile, fbytes, depth + 1);
        } else { ++*nfile; *fbytes += 0x20 + name; }
    }
    closedir(d);
}
static size_t romfs_work_size(const char *dir) {
    size_t ndir = 1, dbytes = 0x18, nfile = 0, fbytes = 0;   // the root directory has an entry with an empty name
    struct stat st;
    if (!stat(dir, &st) && S_ISREG(st.st_mode)) {
        romfs_img *m = img_open(dir);
        if (!m) return 0x1000;
        for (uint64_t k = 1; k < m->n; k++) {
            const img_ent *e = &m->e[k]; size_t name = (e->nlen + 3) & ~(size_t)3;
            if (e->type) { nfile++; fbytes += 0x20 + name; }
            else { ndir++; dbytes += 0x18 + name; }
        }
        romfs_image_close(m);
    } else romfs_tables(dir, &ndir, &dbytes, &nfile, &fbytes, 0);
    return 4 * romfs_buckets(ndir) + dbytes + 4 * romfs_buckets(nfile) + fbytes;
}
static int aoc_dir(char *dir, size_t n, int index) {
    const char *base = getenv("DM_AOC_DIR"); struct stat st;
    if (base && *base && snprintf(dir, n, "%s/%d.img", base, index) < (int)n && !stat(dir, &st) && S_ISREG(st.st_mode)) return 1;
    return base && *base && snprintf(dir, n, "%s/%d", base, index) < (int)n && !stat(dir, &st) && S_ISDIR(st.st_mode);
}
HLE_FORCE("_ZN2nn2fs31QueryMountAddOnContentCacheSizeEPmi", "fsp-srv; add-on content reads the host directory directly, the cache is the size of its RomFS file table", Result, h_fs_QueryAocCache, size_t *out, int index) {
    char dir[1024];
    *out = aoc_dir(dir, sizeof dir, index) ? romfs_work_size(dir) : 0x1000;   // an index the host does not have: the earlier minimum; the mount then fails
    return RES_OK;
}
// Add-on content mod folders: DM_AOC_OVERLAY_<index>=<dir>[:<dir>…] searched before DM_AOC_DIR/<index>, as DM_ROMFS_OVERLAY is for the base RomFS.
static const char *aoc_overlay_env(int index) {
    if (index < 0) return NULL;
    char key[40]; snprintf(key, sizeof key, "DM_AOC_OVERLAY_%d", index);
    return getenv(key);
}
HLE_FORCE("_ZN2nn2fs17MountAddOnContentEPKciPvm", "fsp-srv; add-on content → DM_AOC_DIR/<index> (read-only), with DM_AOC_OVERLAY_<index> first when set", Result, h_fs_MountAoc, const char *name, int index, void *cache, size_t sz) {
    (void)cache; (void)sz; char dir[1024];
    if (!aoc_dir(dir, sizeof dir, index)) {
        LOG("fs mount add-on content %s: index %d does not exist (DM_AOC_DIR=%s)", name, index, getenv("DM_AOC_DIR") ? getenv("DM_AOC_DIR") : "unset");
        return RES_TARGET_NOT_FOUND;
    }
    return mount_impl(name, dir, 1, 0, 1, 1, aoc_overlay_env(index), -1);
}
// System data archives are firmware content, which the host does not ship. A player can supply their own console's: <DM_SYSTEM_DIR>/sysdata/<id as 16 hex digits>/ holds an archive's
// RomFS files, mounted read-only. Without it, the Mii model archives are the host's stand-in, one directory of files in their shared layout with every part blank (hle_mii.c
// dm_mii_standin), written into <DM_TEMP>_sysdata/mii: the Switch's MiiModel, 0100000000000802 (Mario Kart 8 Deluxe mounts it as MiiResource: and builds Mii heads from it at boot, for
// the title screen's demo race), the Switch 2's Ounce archive, 0400000000000849 (Nintendo Switch Sports Resort mounts it as MiiResource:; refused, the game went on with an empty Mii
// resource and, minutes later in two-player Avioneta, read its texture file's part sizes through a null pointer, main+0x1cdcfb4 under main+0x1cd2e30), and the Switch 2's NX-format
// MiiModel archive, 0400000000000802 (Mario Kart 8 Deluxe Switch 2 mounts it at main+0xcdbe40; refused, CharModel::Initialize crashed calling nvnMemoryPoolMap on a null pool at
// main+0xcd9b58). Any other archive answers "target not found", as for a title that is not installed
#define SYSDATA_MIIMODEL 0x0100000000000802ull
#define SYSDATA_MIIMODEL_SW2 0x0400000000000849ull
#define SYSDATA_MIIMODEL_SW2_NX 0x0400000000000802ull
int dm_mii_standin(const char *dir);
// The player's own console files: $DM_SYSTEM_DIR (default $DM_ROOT/run/platform/system), shared by every game: system data here, the Mii databases in hle_mii.c
const char *dm_system_dir(char *buf, size_t n) { return envdir("DM_SYSTEM_DIR", "run/platform/system", buf, n); }
static int sysdata_own(char *dir, size_t n, uint64_t id) {
    char t[1024]; const char *sys = dm_system_dir(t, sizeof t); struct stat st;
    return *sys && snprintf(dir, n, "%s/sysdata/%016llx", sys, (unsigned long long)id) < (int)n && !stat(dir, &st) && S_ISDIR(st.st_mode);
}
static int sysdata_dir(char *dir, size_t n, uint64_t id) {
    char t[1024];
    if (sysdata_own(dir, n, id)) return 1;
    if ((id != SYSDATA_MIIMODEL && id != SYSDATA_MIIMODEL_SW2 && id != SYSDATA_MIIMODEL_SW2_NX) ||
        snprintf(dir, n, "%s_sysdata/mii", envdir("DM_TEMP", "run/platform/temp", t, sizeof t)) >= (int)n) return 0;
    return dm_mii_standin(dir);
}
HLE_FORCE("_ZN2nn2fs29QueryMountSystemDataCacheSizeEPmNS_3ncm12SystemDataIdE", "fsp-srv; system data reads the host directory directly, the cache is the size of its RomFS file table", Result, h_fs_QuerySysDataCache, size_t *out, uint64_t id) {
    char dir[1024];
    *out = sysdata_dir(dir, sizeof dir, id) ? romfs_work_size(dir) : 0x1000;
    return RES_OK;
}
HLE_FORCE("_ZN2nn2fs15MountSystemDataEPKcNS_3ncm12SystemDataIdEPvm", "fsp-srv; system data: the console's own from DM_SYSTEM_DIR, else the host's stand-in for the Switch's and the Switch 2's Mii model data", Result, h_fs_MountSysData, const char *name, uint64_t id, void *cache, size_t sz) {
    (void)cache; (void)sz; char dir[1024];
    if (!sysdata_dir(dir, sizeof dir, id)) { LOG("[RED] fs mount system data %s: the host has no %016llx (a console's own goes in <DM_SYSTEM_DIR>/sysdata/%016llx)", name, (unsigned long long)id, (unsigned long long)id); return RES_TARGET_NOT_FOUND; }
    char own[1024]; if (sysdata_own(own, sizeof own, id)) LOG("fs mount system data %s: %016llx from %s", name, (unsigned long long)id, dir);
    return mount(name, dir, 1);
}
static int host_mounted(const char *name) {
    PATH_LOCK();
    for (int i = 0; name && i < g_nmnt; i++) if (mnt_named(&g_mnt[i], name)) return 1;
    return 0;
}
// ---------- Mounts in the SDK's own table ----------
// A mount call the host does not take over (nn::fs::MountRamDisk) runs in the SDK and registers in the SDK's own table, which the host's file calls did not consult: every path on such a
// mount was "path not found". Nintendo Switch Sports Resort (04008E001F098000) mounts its VoiceText speech data as the RAM disk "vtapi" and aborted at boot on GetEntryType("vtapi:/VoiceText")
// (Result 0x202, main+0x414dbc). A path whose mount name the host does not hold but the SDK's IsMounted does goes to the SDK's own call (guest_sym: the module's definition, not the host's
// take-over), and the handles it opens are listed, so the calls that take them go to the SDK too. The host's own handles (an fd or an image entry shifted by FH_OUT, a dirh_t pointer) never
// enter the list, and a path on a host mount never asks the SDK. No host lock is held across an SDK call: the SDK takes its own locks
#define SDK_HANDLES 256
static uint64_t g_sdk_h[SDK_HANDLES];                      // file and directory handles the SDK opened (FileAccessor / DirectoryAccessor pointers); 0 = a free slot
static _Atomic int g_sdk_nh;                               // how many: 0 skips the lookup in every host file call
static pthread_mutex_t g_sdk_h_lock = PTHREAD_MUTEX_INITIALIZER;
static int sdk_handle_known(uint64_t h) {
    if (!h || !atomic_load(&g_sdk_nh)) return 0;
    pthread_mutex_lock(&g_sdk_h_lock);
    int found = 0; for (int i = 0; i < SDK_HANDLES && !found; i++) found = g_sdk_h[i] == h;
    pthread_mutex_unlock(&g_sdk_h_lock);
    return found;
}
static int sdk_handle_add(uint64_t h) {   // 0 when the list is full
    pthread_mutex_lock(&g_sdk_h_lock);
    int i = 0; while (i < SDK_HANDLES && g_sdk_h[i]) i++;
    if (i < SDK_HANDLES) { g_sdk_h[i] = h; atomic_fetch_add(&g_sdk_nh, 1); }
    pthread_mutex_unlock(&g_sdk_h_lock);
    return i < SDK_HANDLES;
}
static void sdk_handle_forget(uint64_t h) {
    pthread_mutex_lock(&g_sdk_h_lock);
    for (int i = 0; i < SDK_HANDLES; i++) if (g_sdk_h[i] == h) { g_sdk_h[i] = 0; atomic_fetch_sub(&g_sdk_nh, 1); break; }
    pthread_mutex_unlock(&g_sdk_h_lock);
}
static int sdk_mounted(const char *name) {
    int (*is_mounted)(const char *) = guest_sym("_ZN2nn2fs9IsMountedEPKc");
    return name && is_mounted && is_mounted(name);
}
static int path_mount_name(const char *path, char *name, size_t n) {   // the mount name, the part before ':' as in FindFileSystem; 0 without one
    const char *c = path ? strchr(path, ':') : NULL;
    if (!c || (size_t)(c - path) >= n) return 0;
    memcpy(name, path, (size_t)(c - path)); name[c - path] = 0;
    return 1;
}
// The SDK's own definition of sym when path is on a mount only the SDK holds, else NULL (the host's call goes on as before)
static void *sdk_path_call(const char *path, const char *sym) {
    char name[0x30];
    if (!path_mount_name(path, name, sizeof name) || host_mounted(name) || !sdk_mounted(name)) return NULL;
    void *f = guest_sym(sym);
    if (!f) LOG("[RED] fs %s is on the SDK's mount %s, but the SDK defines no %s", path, name, sym);
    return f;
}
// The SDK's own definition of sym for a handle the SDK opened (sdk_handle_known); NULL is reported, and the caller fails the call: the host's own code would take the SDK's pointer for its own handle
static void *sdk_handle_sym(uint64_t h, const char *sym) {
    void *f = guest_sym(sym);
    if (!f) LOG("[RED] fs handle %#llx is the SDK's, but the SDK defines no %s", (unsigned long long)h, sym);
    return f;
}
// After the SDK opened a file or a directory: list its handle, or close it in the SDK when the list is full
static Result sdk_opened(Result r, uint64_t *out, const char *close_sym) {
    if (r != RES_OK || sdk_handle_add(*out)) return r;
    LOG("[RED] fs: more than %d handles open on the SDK's own mounts, the open fails", SDK_HANDLES);
    void (*close_h)(uint64_t) = guest_sym(close_sym);
    if (close_h) close_h(*out);
    *out = 0; return RES_FAIL;
}
#define SDK_PATH(path, sym, type, ...) do { __typeof__(type) sdk_f = (__typeof__(type))sdk_path_call(path, sym); if (sdk_f) return sdk_f(__VA_ARGS__); } while (0)
#define SDK_HANDLE(h, sym, type, fail, ...) do { if (sdk_handle_known(h)) { __typeof__(type) sdk_f = (__typeof__(type))sdk_handle_sym(h, sym); return sdk_f ? sdk_f(__VA_ARGS__) : (fail); } } while (0)
// IsMounted: the original SDK checks its own mount table, which the host's mounts never enter. Engage (IL2CPP) uses it to check whether "rom:" is mounted before opening a file; a "no" fails with an invalid-parameter error (0x57) and global-metadata.dat cannot be opened
HLE_FORCE("_ZN2nn2fs9IsMountedEPKc", "fsp-srv; looks up the host mount table, then the SDK's own (a RAM disk)", int, h_fs_IsMounted, const char *name) { return host_mounted(name) || sdk_mounted(name); }   // bool in w0: 1 / 0
// IsPathMounted / GetPathLengthMax: the SDK's C library (nnmusl) checks every path with them before it calls nn::fs (sdk+0x8ef50, under open / stat / opendir), and the original SDK answers from
// its own empty mount table. Ace Attorney Investigations Collection (Unity 2022 IL2CPP): File.Exists → SystemNative_Stat → stat → open failed with no nn::fs call at all, so Addressables
// never found StreamingAssets/aa/settings.json and the game crashed on a null asset (main+0x31100ec; found by armyja, GitHub issue #18). The mount name is the part before ':', as in FindFileSystem
HLE_FORCE("_ZN2nn2fs13IsPathMountedEPKc", "fsp-srv; looks up the host mount table, then the SDK's own (a RAM disk)", int, h_fs_IsPathMounted, const char *path) {   // bool in w0: 1 / 0
    const char *c = path ? strchr(path, ':') : NULL;
    {   PATH_LOCK();
        for (int i = 0; c && i < g_nmnt; i++) if (mnt_is(&g_mnt[i], path, (size_t)(c - path))) return 1;
    }
    char name[0x30];   // the SDK is asked with no host lock held
    if (path_mount_name(path, name, sizeof name) && sdk_mounted(name)) return 1;
    if (g_flag.fs) LOG("fs path not mounted: %s", path ? path : "(null)");
    return 0;
}
// The length limits nnmusl checks next (sdk+0x8f17c..0x8f254): Horizon's 0x300 bytes for paths and entry names, and no separate UTF-16 limit (false skips that check)
HLE_FORCE("_ZN2nn2fs16GetPathLengthMaxEPmPKc", "fsp-srv; every host mount takes Horizon's 0x300-byte paths", Result, h_fs_GetPathLengthMax, uint64_t *out, const char *path) {
    (void)path; *out = 0x300; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs21GetEntryNameLengthMaxEPmPKc", "fsp-srv; every host mount takes Horizon's 0x300-byte entry names", Result, h_fs_GetEntryNameLengthMax, uint64_t *out, const char *path) {
    (void)path; *out = 0x300; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs21GetUtf16PathLengthMaxEPbPmPKc", "fsp-srv; host mounts have no UTF-16 path limit", Result, h_fs_GetUtf16PathLengthMax, uint8_t *limited, uint64_t *out, const char *path) {
    (void)path; *limited = 0; *out = 0x300; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs26GetUtf16EntryNameLengthMaxEPbPmPKc", "fsp-srv; host mounts have no UTF-16 entry name limit", Result, h_fs_GetUtf16EntryNameLengthMax, uint8_t *limited, uint64_t *out, const char *path) {
    (void)path; *limited = 0; *out = 0x300; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs21MountTemporaryStorageEPKc", "fsp-srv; temporary storage → host directory", Result, h_fs_MountTemp, const char *name) {
    char b[1024]; return mount(name, envdir("DM_TEMP", "run/platform/temp", b, sizeof b), 0);
}
static int mkdir_p(const char *path) {
    char buf[1024];
    if (!path || !*path || strlcpy(buf, path, sizeof buf) >= sizeof buf) { errno = ENAMETOOLONG; return -1; }
    size_t len = strlen(buf);
    while (len > 1 && buf[len - 1] == '/') buf[--len] = 0;
    for (char *p = buf + 1; *p; p++) {
        if (*p != '/') continue;
        *p = 0;
        if (mkdir(buf, 0755) && errno != EEXIST) return -1;
        *p = '/';
    }
    if (mkdir(buf, 0755) && errno != EEXIST) return -1;
    struct stat st;
    if (stat(buf, &st)) return -1;
    if (!S_ISDIR(st.st_mode)) { errno = ENOTDIR; return -1; }
    return 0;
}
static Result mount_sd_card(const char *name) {
    if (!name || !*name) return RES_FAIL;
    char b[1024];
    const char *dir = envdir("DM_SDCARD", "sdmc", b, sizeof b);
    if (mkdir_p(dir)) {
        LOG("[RED] fs mount SD card %s: cannot create %s (%s)", name, dir, strerror(errno));
        return RES_FAIL;
    }
    return mount_releasable(name, dir, 0);
}
// SD card (e.g. a mod or homebrew reading its files from sdmc:): host folder $DM_SDCARD (default $DM_ROOT/sdmc,
// created on first mount; iOS sets Documents/sdmc). Releasable so nn::fs::Unmount releases the mount name.
HLE_FORCE("_ZN2nn2fs11MountSdCardEPKc", "fsp-srv; SD card → host directory", Result, h_fs_MountSdCard, const char *name) {
    return mount_sd_card(name);
}
HLE_FORCE("_ZN2nn2fs19MountSdCardForDebugEPKc", "fsp-srv; SD card → host directory", Result, h_fs_MountSdCardDebug, const char *name) {
    return mount_sd_card(name);
}
HLE_FORCE("_ZN2nn2fs16IsSdCardInsertedEv", "fsp-srv; the SD card is the host directory, always inserted", int, h_fs_IsSdCardInserted, void) { return 1; }   // bool in w0
// Cache storage (Tears of the Kingdom; its first list call opened fsp-srv and aborted in sm::Initialize): storage <index> is the host folder <temporary storage>_cache<index>,
// created when it is created or mounted; creating an existing one succeeds
static const char *cache_dir(int index, char *b, size_t n) { char t[1024]; snprintf(b, n, "%s_cache%d", envdir("DM_TEMP", "run/platform/temp", t, sizeof t), index); return b; }
// The list is the cache storages that exist, as on Horizon: a fresh run has none, and a later one finds those an earlier run created (or a player copied in). Open takes a snapshot, one readdir of the
// temporary storage's parent for the folders cache_dir names (canonical decimal, index 0..65535), in index order; Read hands it out a page at a time, Close frees it. The handle the game holds
// is a list number, never a host pointer: a closed or foreign handle finds no list
typedef struct { uint64_t id; int n, next; uint16_t *index; } cache_list;
static cache_list g_cache_lists[16];
static uint64_t g_cache_list_id;
static pthread_mutex_t g_cache_list_lock = PTHREAD_MUTEX_INITIALIZER;
static int cmp_u16(const void *a, const void *b) { return (int)*(const uint16_t *)a - (int)*(const uint16_t *)b; }
static int cache_list_scan(uint16_t **out) {
    char path[1100]; cache_dir(0, path, sizeof path); path[strlen(path) - 1] = 0;   // "<temporary storage>_cache"
    char *leaf = strrchr(path, '/'); const char *dir = ".", *prefix = path;
    if (leaf) { *leaf = 0; dir = *path ? path : "/"; prefix = leaf + 1; }
    *out = NULL; DIR *d = opendir(dir); if (!d) return 0;
    size_t pl = strlen(prefix); int n = 0, cap = 0; struct dirent *e;
    while ((e = readdir(d))) {
        const char *s = e->d_name + pl; char *end; struct stat st;
        if (strncmp(e->d_name, prefix, pl) || *s < '0' || *s > '9' || (*s == '0' && s[1])) continue;
        unsigned long i = strtoul(s, &end, 10);
        if (*end || i > 0xFFFF || fstatat(dirfd(d), e->d_name, &st, 0) || !S_ISDIR(st.st_mode)) continue;
        if (n == cap) { uint16_t *v = realloc(*out, (size_t)(cap = cap ? cap * 2 : 16) * sizeof **out); if (!v) break; *out = v; }
        (*out)[n++] = (uint16_t)i;
    }
    closedir(d);
    if (n) qsort(*out, (size_t)n, sizeof **out, cmp_u16);
    return n;
}
static cache_list *cache_list_find(uint64_t h) {   // under g_cache_list_lock
    for (size_t i = 0; h && i < sizeof g_cache_lists / sizeof *g_cache_lists; i++) if (g_cache_lists[i].id == h) return &g_cache_lists[i];
    return NULL;
}
HLE_FORCE("_ZN2nn2fs20OpenCacheStorageListEPNS0_22CacheStorageListHandleE", "fsp-srv; cache storage list: the cache folders that exist", Result, h_fs_OpenCacheList, uint64_t *h) {
    uint16_t *index; int n = cache_list_scan(&index);
    pthread_mutex_lock(&g_cache_list_lock);
    cache_list *l = NULL; for (size_t i = 0; !l && i < sizeof g_cache_lists / sizeof *g_cache_lists; i++) if (!g_cache_lists[i].id) l = &g_cache_lists[i];
    if (l) { *l = (cache_list){.id = ++g_cache_list_id, .n = n, .index = index}; *h = l->id; }
    pthread_mutex_unlock(&g_cache_list_lock);
    if (!l) { free(index); LOG("[RED] fs::OpenCacheStorageList: %zu lists open, none closed", sizeof g_cache_lists / sizeof *g_cache_lists); return RES_FAIL; }
    LOG("fs cache storage list: %d", n); return RES_OK;
}
HLE_FORCE("_ZN2nn2fs20ReadCacheStorageListEPiPNS0_16CacheStorageInfoENS0_22CacheStorageListHandleEi", "fsp-srv; cache storage list: the cache folders that exist", Result, h_fs_ReadCacheList,
          int *n, void *info, uint64_t h, int max) {
    pthread_mutex_lock(&g_cache_list_lock);
    cache_list *l = cache_list_find(h); *n = 0;
    for (; l && l->next < l->n && *n < max; (*n)++) {   // CacheStorageInfo: 0x20 bytes, the index (s32) first, the rest reserved (zero)
        uint8_t *e = (uint8_t *)info + (size_t)*n * 0x20; int32_t i = l->index[l->next++];
        memset(e, 0, 0x20); memcpy(e, &i, sizeof i);
    }
    pthread_mutex_unlock(&g_cache_list_lock);
    if (!l) { LOG("[RED] fs::ReadCacheStorageList: handle %#llx is no open list", (unsigned long long)h); return RES_FAIL; }
    return RES_OK;
}
HLE_FORCE("_ZN2nn2fs21CloseCacheStorageListENS0_22CacheStorageListHandleE", "fsp-srv; cache storage list", void, h_fs_CloseCacheList, uint64_t h) {
    pthread_mutex_lock(&g_cache_list_lock);
    cache_list *l = cache_list_find(h); uint16_t *index = l ? l->index : NULL;
    if (l) *l = (cache_list){0};
    pthread_mutex_unlock(&g_cache_list_lock);
    free(index);
}
// A cache storage's size is the one it was created with (GetCacheStorageSize reports it, as Horizon does): CreateCacheStorage writes it beside the folder, <folder>.size = "<data> <journal>"
// (the list skips that name). Creating one that exists keeps its record, as its size does not change; a folder with no record (made by MountCacheStorage, an older host or the player) gets none
static const char *cache_size_path(int index, char *b, size_t n) { char d[1100]; snprintf(b, n, "%s.size", cache_dir(index, d, sizeof d)); return b; }
static void cache_size_put(int index, int64_t size, int64_t journal) {
    char p[1200], t[1300]; cache_size_path(index, p, sizeof p); snprintf(t, sizeof t, "%s.tmp", p);
    if (!access(p, F_OK)) return;
    FILE *f = fopen(t, "w"); int bad = !f || fprintf(f, "%lld %lld\n", (long long)size, (long long)journal) < 0;
    if (f && fclose(f)) bad = 1;
    if (bad || rename(t, p)) { LOG("[RED] fs cache storage %d: cannot record its size in %s (%s)", index, p, strerror(errno)); unlink(t); }
}
HLE_FORCE("_ZN2nn2fs18CreateCacheStorageEill", "fsp-srv; cache storage → host directory, its size recorded beside it", Result, h_fs_CreateCache, int index, int64_t size, int64_t journal) {
    char b[1100]; LOG("fs create cache storage %d (%lld bytes, journal %lld) → %s", index, (long long)size, (long long)journal, cache_dir(index, b, sizeof b));
    if (mkdir(b, 0755) && errno != EEXIST) { LOG("[RED] fs create cache storage %d: %s", index, strerror(errno)); return RES_FAIL; }
    cache_size_put(index, size, journal); return RES_OK;
}
HLE_FORCE("_ZN2nn2fs17MountCacheStorageEPKci", "fsp-srv; cache storage → host directory", Result, h_fs_MountCache, const char *name, int index) {
    char b[1100]; cache_dir(index, b, sizeof b); mkdir(b, 0755); return mount_releasable(name, b, 0);
}
HLE_FORCE("_ZN2nn2fs18DeleteCacheStorageEi", "fsp-srv; cache storage → deletes the host directory", Result, h_fs_DeleteCache, int index) {
    char b[1100]; rm_tree(cache_dir(index, b, sizeof b)); unlink(cache_size_path(index, b, sizeof b)); return RES_OK;
}
HLE_FORCE("_ZN2nn2fs17MountCacheStorageEPKc", "fsp-srv; cache storage 0 → host directory (SDK 11 one-argument form, Monster Hunter Rise)", Result, h_fs_MountCache0, const char *name) { return h_fs_MountCache(name, 0); }
// Stable per-user save paths (account_users.h). Unknown UIDs never fall back to user 1.
// User 1 syncs account + device save through save.dmsync; users 2..8 sync their account save through save_userN.dmsync.
static int user_save_dir(char *dd, size_t cap, const char *save, int user) {
    return dm_account_save_dir(dd, cap, save, user);
}
// Default fallback when neither an ExtendSaveData record nor control.nacp names a save size:
// 256 MB data and 16 MB journal (not equal: games such as Little Busters! Converted Edition compute
// usable save space as size - journal, which evaluated to 0 MB when both were 256 MB).
#define SAVE_FALLBACK_SIZE    ((int64_t)(256 << 20))
#define SAVE_FALLBACK_JOURNAL ((int64_t)(16 << 20))
#define SAVE_EXT_UNIT         ((int64_t)(1 << 20))   // nn::fs::SaveDataExtensionUnitSize (1 MiB)
static int nacp_size_pair(off_t off, int64_t *size, int64_t *journal) {
    int64_t c[2] = {0, 0}; char p[1100];
    int r = dm_control_read(off, c, sizeof c, p, sizeof p);
    if (r == -2) LOG("[RED] control data: %s is too short", p);
    if (r || c[0] <= 0 || c[1] < 0) return -1;
    *size = c[0]; *journal = c[1]; return 0;
}
// Maximum save size declared by control.nacp (0x3148/0x3150 account, 0x3158/0x3160 device).
// Returns 1 for an explicit max (clamped >= base so a partial NACP never puts max below base),
// 0 for the base NACP size when max is 0 (non-extendable beyond base), or -1 when NACP declares neither.
static int save_size_nacp_max(int device, int64_t *size, int64_t *journal) {
    int64_t bs = 0, bj = 0, ms = 0, mj = 0;
    int have_base = !nacp_size_pair(device ? 0x3090 : 0x3080, &bs, &bj);
    int have_max = !nacp_size_pair(device ? 0x3158 : 0x3148, &ms, &mj);
    if (!have_base && !have_max) return -1;
    if (have_max) {
        *size = have_base && bs > ms ? bs : ms;
        *journal = have_base && bj > mj ? bj : mj;
        return 1;
    }
    *size = bs; *journal = bj;
    return 0;
}
// Effective maximum save size shared by GetSaveDataSizeMax and ExtendSaveData/ExtendDeviceSaveData:
// explicit NACP max (clamped >= base), else NACP base, else fallback 256 MB / 16 MB.
static void save_size_max_limit(int device, int64_t *size, int64_t *journal, const char **from) {
    int m = save_size_nacp_max(device, size, journal);
    if (m < 0) {
        *size = SAVE_FALLBACK_SIZE;
        *journal = SAVE_FALLBACK_JOURNAL;
    }
    if (from) *from = m == 1 ? "the control data's max"
                    : m == 0 ? "the control data's base size"
                             : "no control data: 256 MB / 16 MB";
}
static int save_size_path(char *out, size_t cap, int device, int user) {
    const char *d = getenv("DM_SAVE");
    if (!d || !*d) return -1;
    char dd[1024];
    if (user_save_dir(dd, sizeof dd, d, device ? 0 : user)) return -1;
    int len = snprintf(out, cap, "%s%s.size", dd, device ? "_device" : "");
    return len < 0 || (size_t)len >= cap ? -1 : 0;
}
static int save_size_read_locked(const char *p, int64_t *size, int64_t *journal) {
    FILE *f = fopen(p, "r");
    long long s = 0, j = 0; char extra = 0;
    int ok = f && fscanf(f, "%lld %lld %c", &s, &j, &extra) == 2 && s > 0 && j >= 0 && !ferror(f);
    if (f) fclose(f);
    if (!ok) return -1;
    *size = (int64_t)s; *journal = (int64_t)j; return 0;
}
static int save_size_put_locked(const char *p, int device, int64_t size, int64_t journal) {
    char t[1200];
    if (snprintf(t, sizeof t, "%s.tmp", p) >= (int)sizeof t) {
        LOG("[RED] fs %s save: size record path is too long (%s)", device ? "device" : "account", p);
        return -1;
    }
    FILE *f = fopen(t, "w"); int bad = 0, err = 0;
    if (!f || fprintf(f, "%lld %lld\n", (long long)size, (long long)journal) < 0 || fflush(f) || fsync(fileno(f))) {
        bad = 1; err = errno;
    }
    if (f && fclose(f) && !bad) { bad = 1; err = errno; }
    if (!bad && rename(t, p)) { bad = 1; err = errno; }
    if (bad) {
        LOG("[RED] fs %s save: cannot record its size in %s (%s)", device ? "device" : "account", p, strerror(err));
        unlink(t);
        return -1;
    }
    return 0;
}
// Current save size under g_lock: at least control.nacp's base (or fallback 256 MB / 16 MB),
// grown monotonically by any valid .size record beside DM_SAVE.
static void save_size_current_locked(const char *p, int device, int64_t *size, int64_t *journal, const char **from) {
    int64_t bs = 0, bj = 0, rs = 0, rj = 0;
    int have_base = !nacp_size_pair(device ? 0x3090 : 0x3080, &bs, &bj);
    if (!have_base) { bs = SAVE_FALLBACK_SIZE; bj = SAVE_FALLBACK_JOURNAL; }
    int have_rec = p && !save_size_read_locked(p, &rs, &rj);
    if (have_rec && (rs > bs || rj > bj || (rs == bs && rj == bj))) {
        *size = rs > bs ? rs : bs;
        *journal = rj > bj ? rj : bj;
        if (from) *from = "its record";
    } else {
        *size = bs; *journal = bj;
        if (from) *from = have_base ? "the control data" : "no record and no control data: 256 MB / 16 MB";
    }
}
static Result save_size_get(int64_t *size, int64_t *journal, int device, int user) {
    char p[1100]; const char *path = save_size_path(p, sizeof p, device, user) ? NULL : p;
    int64_t s = 0, j = 0; const char *from = NULL;
    pthread_mutex_lock(&g_lock);
    save_size_current_locked(path, device, &s, &j, &from);
    pthread_mutex_unlock(&g_lock);
    if (size) *size = s;
    if (journal) *journal = j;
    LOG("fs %s save data size: %lld bytes, journal %lld (%s)", device ? "device" : "account", (long long)s, (long long)j, from);
    return RES_OK;
}
// Follows Horizon's ExtendApplicationSaveData + ExtendSaveDataIfNeeded:
// enforces the same limit GetSaveDataSizeMax reports (NACP max, else NACP base, else 256 MB / 16 MB)
// on any growing dimension (ResultExtensionSizeTooLarge) while grandfathering already-recorded oversized
// capacity as monotonic no-ops, grows monotonically per dimension without shrinking (so e.g. journal=0
// keeps the current journal), requires 1 MiB alignment on each growing dimension (ResultExtensionSizeInvalid),
// and fails if persisting the record fails.
static Result save_size_extend(int device, int user, int64_t size, int64_t journal) {
    if (size < 0 || journal < 0) return RES_INVALID_SIZE;
    const char *d = getenv("DM_SAVE");
    char lock_base[1024], p[1100];
    if (!d || !*d || user_save_dir(lock_base, sizeof lock_base, d, device ? 0 : user) || save_size_path(p, sizeof p, device, user)) {
        LOG("[RED] fs extend %s save data: DM_SAVE is unset or too long, cannot record size", device ? "device" : "account");
        return RES_FAIL;
    }
    uint64_t lock_tok = 0;
    int lr = save_store_acquire_temp(lock_base, &lock_tok);
    if (lr == SS_LOCK_BUSY) {
        LOG("[RED] fs extend %s save data: save %s is in use by another process", device ? "device" : "account", lock_base);
        return RES_TARGET_LOCKED;
    }
    if (lr != SS_LOCK_OK) {
        LOG("[RED] fs extend %s save data: cannot lock %s (errno=%d)", device ? "device" : "account", lock_base, errno);
        return RES_FAIL;
    }
    int64_t max_s = 0, max_j = 0;
    save_size_max_limit(device, &max_s, &max_j, NULL);
    pthread_mutex_lock(&g_lock);
    int64_t cur_s = 0, cur_j = 0;
    save_size_current_locked(p, device, &cur_s, &cur_j, NULL);
    if (size <= cur_s && journal <= cur_j) {
        pthread_mutex_unlock(&g_lock);
        save_store_release(lock_tok);
        LOG("fs extend %s save data to %lld bytes (journal %lld): already %lld / %lld",
            device ? "device" : "account", (long long)size, (long long)journal, (long long)cur_s, (long long)cur_j);
        return RES_OK;
    }
    if ((size > cur_s && size > max_s) || (journal > cur_j && journal > max_j)) {
        pthread_mutex_unlock(&g_lock);
        save_store_release(lock_tok);
        LOG("fs extend %s save data (%lld bytes, journal %lld) exceeds max (%lld, %lld)",
            device ? "device" : "account", (long long)size, (long long)journal, (long long)max_s, (long long)max_j);
        return RES_EXT_SIZE_TOO_LARGE;
    }
    if ((size > cur_s && size % SAVE_EXT_UNIT) || (journal > cur_j && journal % SAVE_EXT_UNIT)) {
        pthread_mutex_unlock(&g_lock);
        save_store_release(lock_tok);
        LOG("fs extend %s save data to %lld bytes (journal %lld): not aligned to 1 MiB",
            device ? "device" : "account", (long long)size, (long long)journal);
        return RES_EXT_SIZE_INVALID;
    }
    int64_t new_s = size > cur_s ? size : cur_s;
    int64_t new_j = journal > cur_j ? journal : cur_j;
    int bad = save_size_put_locked(p, device, new_s, new_j);
    pthread_mutex_unlock(&g_lock);
    save_store_release(lock_tok);
    if (bad) return RES_FAIL;
    save_sync_committed_user(device ? 0 : user);
    LOG("fs extend %s save data to %lld bytes (journal %lld)", device ? "device" : "account", (long long)new_s, (long long)new_j);
    return RES_OK;
}
// Save data size (Monster Hunter Rise, SDK 11; Little Busters! Converted Edition, SDK 8): an extended size recorded by ExtendSaveData, else the application's control data
// (UserAccountSaveDataSize / UserAccountSaveDataJournalSize, s64 at 0x3080 / 0x3088), else 256 MB data + 16 MB journal
HLE_FORCE("_ZN2nn2fs15GetSaveDataSizeEPlS1_RKNS_7account3UidE", "fsp-srv; save data size from ExtendSaveData record or control.nacp", Result, h_fs_SaveSize, int64_t *size, int64_t *journal, const void *uid) {
    int user = dm_account_user(uid);
    if (user < 0) return RES_TARGET_NOT_FOUND;
    return save_size_get(size, journal, 0, user);
}
// The largest account save data the game may extend to (Octopath Traveler 0, SDK 19: Unreal's save system asks before its first save, about 13 minutes in; the SDK's version read the
// fsp-srv object the host never made, SIGSEGV at GetSaveDataSizeMax+0xbc): UserAccountSaveDataSizeMax / JournalSizeMax (s64 at 0x3148 / 0x3150, clamped >= base), else
// UserAccountSaveDataSize / JournalSize (0x3080 / 0x3088) when the title declares no separate max, else 256 MB data + 16 MB journal
HLE_FORCE("_ZN2nn2fs18GetSaveDataSizeMaxEPlS1_", "fsp-srv; largest save data size from control.nacp", Result, h_fs_SaveSizeMax, int64_t *size, int64_t *journal) {
    int64_t s = 0, j = 0; const char *from = NULL;
    save_size_max_limit(0, &s, &j, &from);
    if (size) *size = s;
    if (journal) *journal = j;
    LOG("fs save data size max: %lld bytes, journal %lld (%s)", (long long)s, (long long)j, from);
    return RES_OK;
}
// The application's control data (control.nacp: nn::ns::ApplicationControlProperty, 0x4000 bytes, little-endian), which Horizon serves the SDK from the installed title: DM_CONTROL_NACP, else
// control.nacp beside the RomFS (the NSP script's extraction folder <version>/{RomFS,control.nacp}, the Mac app's Resources). 0 = len bytes read at off
static int control_read(off_t off, void *out, size_t len) {
    char p[1100]; int r = dm_control_read(off, out, len, p, sizeof p);
    if (r) { LOG("[RED] control data: %s %s", p, r == -1 ? "is missing" : "is too short"); return -1; }
    return 0;
}
// The cache storage limits the application declares: CacheStorageDataAndJournalSizeMax (s64 at 0x3180) and CacheStorageIndexMax (u16 at 0x3188). Without the SDK's service the call read a null
// object (Just Dance 25.0.3, SDK 14: SIGSEGV at sdk+0x34fb44, issue #1049). No control data: an error, not a guessed limit
HLE_FORCE("_ZN2nn2fs18GetCacheStorageMaxEPiPl", "fsp-srv; cache storage limits from the application's control data", Result, h_fs_CacheMax, int *index, int64_t *size) {
    uint8_t c[10]; if (control_read(0x3180, c, sizeof c)) return RES_TARGET_NOT_FOUND;
    int64_t sz; memcpy(&sz, c, sizeof sz); int i = c[8] | c[9] << 8;
    if (index) *index = i;
    if (size) *size = sz;
    LOG("fs cache storage max: index %d, %lld bytes of data and journal", i, (long long)sz); return RES_OK;
}
// The size a cache storage was created with (its record, CreateCacheStorage above). A folder without one: the application's default cache storage size from its control data (CacheStorageSize
// and CacheStorageJournalSize, s64 at 0x3170 / 0x3178), else 256 MB of each, more than a game asks for. No storage: ResultTargetNotFound, as on Horizon
HLE_FORCE("_ZN2nn2fs19GetCacheStorageSizeEPlS1_i", "fsp-srv; cache storage size: the size it was created with", Result, h_fs_CacheSize, int64_t *size, int64_t *journal, int index) {
    char b[1200]; struct stat st;
    if (stat(cache_dir(index, b, sizeof b), &st) || !S_ISDIR(st.st_mode)) { LOG("fs cache storage size %d: no such storage", index); return RES_TARGET_NOT_FOUND; }
    long long s = 0, j = 0; const char *from = "its record"; FILE *f = fopen(cache_size_path(index, b, sizeof b), "r");
    if (!f || fscanf(f, "%lld %lld", &s, &j) != 2) {
        int64_t c[2] = {0, 0}; from = "the control data's default";
        if (control_read(0x3170, c, sizeof c) || (!c[0] && !c[1])) { c[0] = c[1] = 256 << 20; from = "no record and no default: 256 MB"; }
        s = c[0]; j = c[1];
    }
    if (f) fclose(f);
    if (size) *size = s;
    if (journal) *journal = j;
    LOG("fs cache storage size %d: %lld bytes, journal %lld (%s)", index, s, j, from); return RES_OK;
}
HLE_FORCE("_ZN2nn2fs16GetFreeSpaceSizeEPlPKc", "fsp-srv; free space of a mount: 256 MB (the host directory has no size limit of its own)", Result, h_fs_FreeSpace, int64_t *out, const char *path) {
    (void)path; if (out) *out = 256 << 20; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs14ExtendSaveDataERKNS_7account3UidEll", "fsp-srv; extend save data: record the new size beside DM_SAVE", Result, h_fs_ExtendSave, const void *uid, int64_t size, int64_t journal) {
    int user = dm_account_user(uid);
    if (user < 0) return RES_TARGET_NOT_FOUND;
    return save_size_extend(0, user, size, journal);
}
HLE_FORCE("_ZN2nn2fs14EnsureSaveDataERKNS_7account3UidE", "fsp-srv; the save directory is created at mount time", Result, h_fs_EnsureSave, const void *uid) { (void)uid; return RES_OK; }
// An ApplicationId of 0 is the Horizon/SDK sentinel for the calling application, not another program:
// resolve 0 to this profile's program ID in both save-data calls that take an ApplicationId; any other
// non-zero ID still names another program's save data (the host has none)
static uint64_t save_app_self(uint64_t app) { return app ? app : DM_GAME_PROGRAM_ID; }
// Another application's save data (Tears of the Kingdom asks by application ID and would mount it read-only): the host keeps only this game's own save, which exists once mounted
HLE_FORCE("_ZN2nn2fs18IsSaveDataExistingENS_13ApplicationIdERKNS_7account3UidE", "fsp-srv; only this game's own save data exists (ApplicationId 0 is the calling application)", int, h_fs_SaveExisting, uint64_t app, const void *uid) {
    return save_app_self(app) == DM_GAME_PROGRAM_ID && dm_account_user(uid) >= 0;
}
HLE_FORCE("_ZN2nn2fs18IsSaveDataExistingERKNS_7account3UidE", "fsp-srv; this game's own save data exists for registered users (returns bool)", int, h_fs_SaveExists, const void *uid) {
    return h_fs_SaveExisting(DM_GAME_PROGRAM_ID, uid);
}
// A read-only mount of an application's save data. Another program's: the host has none. This game's own: its committed account save, read-only, as Horizon mounts the save
// data of that application and user (IsSaveDataExisting above says it exists, and on the console the system creates it at the first launch). Nintendo Switch Sports Resort mounts
// its own save as SaveReadOnly at boot; refused, the game aborted at the first boot that found an account save (main+0x349d880 checks that the mount it reads from is named
// SaveReadOnly, and calls the abort at main+0x3917260 otherwise), so every run after its first save stopped about 48 s in
// Without a save folder it answers TargetNotFound, as before, and the game's own MountSaveData stops the run with the reason
// The save sync of the first mount (save_sync.h). A save that a pull of the cloud's left half replaced and could not put back is not mounted: the game would play on, and
// commit and send, a save that is neither this device's nor the cloud's. What this device's save is made of stays where the log's [save-sync] lines say, and the next
// start tries again
static Result save_sync_or_stop(const char *dd, int user) {
    int r = save_sync_mount_user(dd, DM_GAME_ID, user, user == dm_account_preselected_user());
    if (r == SS_LOCK_BUSY) {
        LOG("[RED] save %s is in use by another process: not mounted", dd);
        return RES_TARGET_LOCKED;
    }
    if (r < 0) die("this game's save %s is not whole after a pull of the cloud's save that could not be undone: not mounted (the [save-sync] lines above say where this device's save is kept; the next start tries again)", dd);
    return RES_OK;
}
static Result mount_own_save_ro(const char *name, int user) {
    const char *d = getenv("DM_SAVE");
    if (!d || !*d) { LOG("[RED] fs read-only mount of this game's save data %s: DM_SAVE is not set, answered as no save data", name); return RES_TARGET_NOT_FOUND; }
    char dd[1024]; if (user_save_dir(dd, sizeof dd, d, user)) return RES_FAIL;
    // A first launch has no committed save yet: an empty one, as the console's new save data. The folder is checked here, since mount_ex would stop on a missing one as on missing game files
    struct stat st;
    if (!stat(dd, &st) && !S_ISDIR(st.st_mode)) { LOG("[RED] fs read-only mount of this game's save data %s: the save folder %s is not a folder, answered as no save data", name, dd); return RES_TARGET_NOT_FOUND; }
    int lr = save_store_acquire(dd);
    if (lr == SS_LOCK_BUSY) { LOG("[RED] fs read-only mount of this game's save data %s: save %s is in use by another process", name, dd); return RES_TARGET_LOCKED; }
    if (lr != SS_LOCK_OK) { LOG("[RED] fs read-only mount of this game's save data %s: cannot lock save %s (errno=%d), answered as no save data", name, dd, errno); return RES_TARGET_NOT_FOUND; }
    Result sr = save_sync_or_stop(dd, user);   // sync this user's save before reading its committed copy
    if (sr != RES_OK) return sr;
    if (mkdir(dd, 0755) && errno != EEXIST) { LOG("[RED] fs read-only mount of this game's save data %s: cannot create the save folder %s (errno=%d), answered as no save data", name, dd, errno); return RES_TARGET_NOT_FOUND; }
    if (stat(dd, &st) || !S_ISDIR(st.st_mode)) { LOG("[RED] fs read-only mount of this game's save data %s: the save folder %s is not a folder, answered as no save data", name, dd); return RES_TARGET_NOT_FOUND; }
    return mount_ex(name, dd, 1, 0);
}
HLE_FORCE("_ZN2nn2fs21MountSaveDataReadOnlyEPKcNS_13ApplicationIdERKNS_7account3UidE", "fsp-srv; this game's own save data read-only (the committed save; ApplicationId 0 is the calling application); another program's: none", Result, h_fs_MountSaveRO, const char *name, uint64_t app, const void *uid) { dm_thread_service_request();
    int user = dm_account_user(uid);
    if (save_app_self(app) == DM_GAME_PROGRAM_ID) return user >= 0 ? mount_own_save_ro(name, user) : 0x7d402u;
    LOG("[RED] fs read-only mount of another program's save data %s: program %016llx, the host has none", name, (unsigned long long)app); return 0x7d402u;   // fs ResultTargetNotFound
}
const char *dm_save_title(void) { return DM_GAME_ID; }   // save_sync.h: the iPhone launcher names the cloud file with it before the game runs
HLE_FORCE("_ZN2nn2fs13MountSaveDataEPKcRKNS_7account3UidE", "fsp-srv; each registered account has its own host save transaction", Result, h_fs_MountSave, const char *name, const void *uid) { dm_thread_service_request();
    // NULL is the host's internal primary/device-save route, not a guest UID.
    int user = uid ? dm_account_user(uid) : 0;
    if (user < 0) return 0x7d402u;
    // No default directory: silently landing on a directory with no characters distorts the "character select" measurement (this once caused a misjudgment). Runs always use a fresh copy of save_ref
    const char *d = getenv("DM_SAVE");
    if (!d) die("DM_SAVE is not set: point it at a writable copy of a save directory");
    char dd[1024]; if (user_save_dir(dd, sizeof dd, d, user)) return RES_FAIL;
    int lr = save_store_acquire(dd);
    if (lr == SS_LOCK_BUSY) { LOG("[RED] fs mount save data %s: save %s is in use by another process", name, dd); return RES_TARGET_LOCKED; }
    if (lr != SS_LOCK_OK) { LOG("[RED] fs mount save data %s: cannot lock save %s (errno=%d)", name, dd, errno); return RES_FAIL; }
    Result sr = save_sync_or_stop(dd, user);   // sync this user's save before cloning its work directory
    if (sr != RES_OK) return sr;
    return mount_save_ex(name, dd, 0, 1, user);
}
// Device save data: one save for the console instead of one per user. Animal Crossing: New Horizons keeps its island there (3.0.3's main mounts no account save data at all); the host
// has one player, so it is the host save directory with its transaction, as the account save. Its size and extension follow the account save's.
// A game that mounts both is given two saves, as on Horizon: the device save is <DM_SAVE>_device, a transaction of its own. Mario Kart 8 Deluxe mounts CommonSave (device) and then
// UserSave (account, main+0x8b0c84), and at boot its save manager deletes CommonSave:/userdata.dat (main+0x8b1910, through its file device's DeleteFile); in one shared directory that
// was UserSave's own userdata.dat, so every boot started a new save. Decided by main's imports: of the games on hand only this one imports both, and ACNH's islands stay where they are
HLE_FORCE("_ZN2nn2fs19MountDeviceSaveDataEPKc", "fsp-srv; device save data → the host save directory (one player, as the account save), or a save of its own when main mounts account save data too", Result, h_fs_MountDeviceSave, const char *name) { dm_thread_service_request();
    if (!dm_game_imports("_ZN2nn2fs13MountSaveData")) return h_fs_MountSave(name, NULL);
    const char *d = getenv("DM_SAVE");
    if (!d) die("DM_SAVE is not set: point it at a writable copy of a save directory");
    char dd[1024]; strlcpy(dd, d, sizeof dd); size_t L = strlen(dd); while (L > 1 && dd[L - 1] == '/') dd[--L] = 0;
    int lr = save_store_acquire(dd);
    if (lr == SS_LOCK_BUSY) { LOG("[RED] fs mount device save data %s: save %s is in use by another process", name, dd); return RES_TARGET_LOCKED; }
    if (lr != SS_LOCK_OK) { LOG("[RED] fs mount device save data %s: cannot lock save %s (errno=%d)", name, dd, errno); return RES_FAIL; }
    Result sr = save_sync_or_stop(dd, 0);   // the primary cloud save holds both, so it comes in at whichever of the two mounts first
    if (sr != RES_OK) return sr;
    if (strlcat(dd, "_device", sizeof dd) >= sizeof dd) return RES_FAIL;
    return mount_save_ex(name, dd, 0, 1, 0);
}
HLE_FORCE("_ZN2nn2fs21GetDeviceSaveDataSizeEPlS1_", "fsp-srv; device save data size from ExtendDeviceSaveData record or control.nacp", Result, h_fs_DeviceSaveSize, int64_t *size, int64_t *journal) { return save_size_get(size, journal, 1, 0); }
HLE_FORCE("_ZN2nn2fs20ExtendDeviceSaveDataEll", "fsp-srv; extend device save data: record the new size beside DM_SAVE", Result, h_fs_ExtendDeviceSave, int64_t size, int64_t journal) { return save_size_extend(1, 0, size, journal); }
// The restore flag marks save data the system restored from a backup (cloud save data backup), which a game may check once and then clear with the commit option below; the host never restores
HLE_FORCE("_ZN2nn2fs22GetSaveDataRestoreFlagEPbPKc", "fsp-srv; save data restored from a backup: never", Result, h_fs_RestoreFlag, uint8_t *out, const char *name) { (void)name; *out = 0; return RES_OK; }
static _Atomic uint64_t g_save_commits;   // number of successful commits (used by the front end when going to background to wait for "the game's current save has been committed")
uint64_t dm_fs_commit_count(void) { return atomic_load(&g_save_commits); }
// The cloud sender's copy of a committed save (save_sync.c): a Commit holds both locks for its clone and swap, and ExtendSaveData holds g_lock,
// so checking and cloning both save directories and both .size records under one lock acquisition produces one consistent committed snapshot.
int dm_fs_snapshot_committed(const char *save, const char *snap) {
    int r, e;
    {
        PATH_LOCK(); pthread_mutex_lock(&g_lock);
        r = ss_snapshot_committed_unlocked(save, snap);
        e = r ? errno : 0;
        pthread_mutex_unlock(&g_lock);
    }
    if (r) {
        errno = e;
        ss_discard_snapshot(snap);
        errno = e;
        return -1;
    }
    return 0;
}
// Both Commit overloads share this transaction engine. Caller holds the path
// and mount locks; front-end failure notification is delivered after unlocking.
static Result commit_mount_locked(int i, int *notify_error) {
    int txn = g_mnt[i].txn_root;
    if (txn < 0 || txn >= g_nmnt) return RES_FAIL;
    pthread_once(&g_txn_lock_once, txn_locks_init);
    pthread_rwlock_wrlock(&g_txn_lock[txn]);
    pthread_rwlock_t *txn_guard __attribute__((cleanup(txn_unlock))) = &g_txn_lock[txn];
    uint64_t tc1 = clock_gettime_nsec_np(CLOCK_MONOTONIC), tw0 = atomic_exchange(&g_mnt[txn].first_write_ns, 0);
    int perr = atomic_exchange(&g_mnt[txn].poison, 0);
    // Probe: files of this transaction still open at the commit. Horizon's fs client is believed to refuse a commit while a file is open for writing (WriteModeFileNotClosed;
    // not checked against the SDK); the host commits anyway. A refused commit below reclones the work directory, and a handle opened before it then points into the
    // discarded tree: what is written through it is lost at the next commit. Named so a game that does this shows itself before the host follows Horizon's rule (open)
    int nopen = 0, nwrite = 0; uint16_t token = (uint16_t)(txn + 1);
    uint64_t gen = atomic_load(&g_mnt[txn].work_gen);
    for (int k = 0; k < 65536; k++) if (atomic_load(&g_ftxn[k]) == token && atomic_load(&g_fgen[k]) == gen) { nopen++; nwrite += (g_fmode[k] & (MODE_WRITE | MODE_APPEND)) != 0; }
    if (nwrite) { static int red; if (red++ < 8) LOG("[RED] save commit with %d file(s) open for writing in this transaction (%d open in all); Horizon refuses such a commit, the host goes on", nwrite, nopen); }
    if (perr) {                                                         // a write failed in this transaction: refuse the commit, discard the working directory
        char torn[512] = ""; size_t tl = 0; DIR *d0 = opendir(g_mnt[i].dir); struct dirent *e0;   // record files truncated to 0 bytes (the damage that would enter the save if committed as usual)
        while (d0 && (e0 = readdir(d0))) {
            if (e0->d_name[0] == '.') continue;
            char sub[1300]; snprintf(sub, sizeof sub, "%s/%s", g_mnt[i].dir, e0->d_name); DIR *d1 = opendir(sub); struct dirent *e1;
            while (d1 && (e1 = readdir(d1))) { char f[1600]; struct stat st; snprintf(f, sizeof f, "%s/%s", sub, e1->d_name);
                if (e1->d_name[0] != '.' && !stat(f, &st) && S_ISREG(st.st_mode) && !st.st_size && tl + strlen(e0->d_name) + strlen(e1->d_name) + 3 < sizeof torn)
                    tl += snprintf(torn + tl, sizeof torn - tl, " %s/%s", e0->d_name, e1->d_name); }
            if (d1) closedir(d1);
        }
        if (d0) closedir(d0);
        // First clone the committed version into a sibling temporary directory; once that succeeds, atomically swap it with the tainted work directory and delete the swapped-out one. If any step fails, do not exit: the work directory stays and the "tainted" mark is put back
        // (the next commit is refused again and recloning is retried); the committed version is unchanged (before, the work directory was deleted first and then recloned, and a failed clone called die, so with a full disk the process exited and the work directory was gone)
        char re[1100]; snprintf(re, sizeof re, "%s.re", g_mnt[i].dir); int rerr = 0;
        if (!access(re, F_OK) && rm_tree(re)) rerr = errno ? errno : EIO;
        else if (dm_fs_test_fail("reclone") || clonefile(g_mnt[i].commit, re, 0)) { rerr = errno ? errno : EIO; rm_tree(re); }
        else if (renamex_np(re, g_mnt[i].dir, RENAME_SWAP)) { rerr = errno ? errno : EIO; rm_tree(re); }
        else { atomic_fetch_add(&g_mnt[txn].work_gen, 1); rm_tree(re); }   // invalidate handles opened in the swapped-out work tree
        if (rerr) { save_poison_txn(txn, perr); LOG("[RED] save transaction: recloning the work directory failed errno=%d -- the work directory is left as it is and stays tainted (the next commit is refused again and retries), the committed version is unchanged", rerr); }
        LOG("[RED] save commit refused: a save write failed in this transaction errno=%d (0-byte files in the work directory: %s); the committed version is unchanged, the work directory %s%s", perr, tl ? torn + 1 : "none", rerr ? "could not be recloned (see the previous line)" : "was recloned from the committed version",
            nopen && !rerr ? "; [RED] save files are still open: they point into the discarded work directory, and what is written through them is lost" : nopen ? "; [RED] save files are still open" : "");
        *notify_error = perr;
        return RES_FAIL;
    }
    char neu[1100]; snprintf(neu, sizeof neu, "%s.new", g_mnt[i].commit);
    Result r = RES_OK;
    if (!access(neu, F_OK) && rm_tree(neu)) {
        int err = errno ? errno : EIO;
        LOG("[RED] save commit: cannot clear the %s left over errno=%d (committed version unchanged)", neu, err);
        *notify_error = err; r = RES_FAIL;
    } else if (clonefile(g_mnt[i].dir, neu, 0)) {
        int err = errno ? errno : EIO;
        LOG("[RED] save commit: clonefile %s failed errno=%d (committed version unchanged)", neu, err);
        rm_tree(neu); *notify_error = err; r = RES_FAIL;
    } else if (renamex_np(neu, g_mnt[i].commit, RENAME_SWAP)) {
        int err = errno ? errno : EIO;
        LOG("[RED] save commit: atomic swap failed errno=%d (committed version unchanged)", err);
        rm_tree(neu); *notify_error = err; r = RES_FAIL;
    } else rm_tree(neu);                                                  // the old version that was swapped out
    // Timing readouts (integer microseconds, no floating point): how long the clone + atomic swap took; how long in total from this transaction's first save write to the end of the commit (the game writing files + the commit; 0 = no save write in this transaction)
    static int n; if (r == RES_OK) { uint64_t tc2 = clock_gettime_nsec_np(CLOCK_MONOTONIC);
        LOG("save commit #%d: %s swapped atomically into %s (%d save writes so far) (clone + swap %llu us, since this transaction's first write %llu us)", ++n, g_mnt[i].dir, g_mnt[i].commit, atomic_load(&g_save_writes),
            (unsigned long long)((tc2 - tc1) / 1000), (unsigned long long)(tw0 ? (tc2 - tw0) / 1000 : 0)); atomic_fetch_add(&g_save_commits, 1);
        if (g_mnt[txn].sync_user >= 0) save_sync_committed_user(g_mnt[txn].sync_user);   // wakes the cloud sender, which takes one consistent committed snapshot through dm_fs_snapshot_committed above (save_sync.h)
    }
    return r;
}
HLE_FORCE("_ZN2nn2fs6CommitEPKc", "fsp-srv; transactional save: the whole work directory tree is cloned, then swapped atomically with the committed directory (renamex_np RENAME_SWAP)", Result, h_fs_Commit, const char *name) { dm_thread_service_request();
    PATH_LOCK(); pthread_mutex_lock(&g_lock);
    int i = 0; while (i < g_nmnt && !mnt_named(&g_mnt[i], name)) i++;
    if (i == g_nmnt || !g_mnt[i].commit[0]) { pthread_mutex_unlock(&g_lock); return RES_OK; }   // non-transactional mount: nothing to commit
    int notify_error = 0; Result r = commit_mount_locked(i, &notify_error);
    pthread_mutex_unlock(&g_lock);
    if (notify_error) front_save_failed(notify_error);
    return r;
}
// A mount list is atomic only when every name addresses the same host backing
// transaction. Validate the whole list first. Independent save trees cannot be
// swapped atomically together, so refuse them without publishing either tree.
// Writable mounts without a transaction (cache / temporary storage, journaled on
// Horizon) are already on disk: skipped, as the single-name Commit returns OK.
HLE_FORCE("_ZN2nn2fs6CommitEPKPKci", "fsp-srv; commit a validated mount list sharing one host save transaction; independent multi-save commits are unsupported", Result, h_fs_CommitList, const char *const *names, int count) { dm_thread_service_request();
    if (count < 0 || count > MAX_MOUNT || (count && !names)) return RES_FAIL;
    if (!count) return RES_OK;
    PATH_LOCK(); pthread_mutex_lock(&g_lock);
    int target = -1, notify_error = 0; Result r = RES_FAIL;
    for (int k = 0; k < count; k++) {
        if (!names[k] || strnlen(names[k], sizeof g_mnt[0].name) == sizeof g_mnt[0].name) goto out;
        int i = 0; while (i < g_nmnt && !mnt_named(&g_mnt[i], names[k])) i++;
        if (i == g_nmnt || g_mnt[i].ro) goto out;
        if (!g_mnt[i].commit[0]) continue;
        if (target >= 0 && (strcmp(g_mnt[target].commit, g_mnt[i].commit) || strcmp(g_mnt[target].dir, g_mnt[i].dir))) {
            LOG("[RED] Commit mount list spans independent host saves; refused without a partial commit");
            goto out;
        }
        if (target < 0) target = i;
    }
    r = target < 0 ? RES_OK : commit_mount_locked(target, &notify_error);
out:
    pthread_mutex_unlock(&g_lock);
    if (notify_error) front_save_failed(notify_error);
    return r;
}
// The overload with a CommitOption (Animal Crossing: New Horizons 3.0.3): its only flag clears the restore flag, which the host never sets
HLE_FORCE("_ZN2nn2fs6CommitEPKcRKNS0_12CommitOptionE", "fsp-srv; same as Commit (the option only clears the restore flag)", Result, h_fs_CommitOpt, const char *name, const void *opt) { (void)opt; return h_fs_Commit(name); }
// SDK 11's old name: CommitSaveData(mount name) is the later Commit (Metroid Dread)
HLE_FORCE("_ZN2nn2fs14CommitSaveDataEPKc", "fsp-srv; same as Commit (SDK 11's old name)", Result, h_fs_CommitSaveData, const char *name) { return h_fs_Commit(name); }
// Save, add-on content and cache storage mounts release the name so the guest can reuse it. Permanent host mounts such as RomFS stay mounted.
// A mount call the host does not take over runs in the SDK and registers in the SDK's own table
// (nn::fs::MountRamDisk), and only the SDK can release it. Paper Mario: The Thousand-Year Door unmounts its "cache" RAM disk, frees the buffer and mounts it again, which with the entry left
// behind failed with MountNameAlreadyExists and aborted (main+0x303b74, GitHub issue #1012). The SDK's Unmount aborts on a name it does not hold, hence its IsMounted first; a name in
// neither table stays a no-op. No host lock is held across the SDK's calls, which take the SDK's own locks and free guest memory
HLE_FORCE("_ZN2nn2fs7UnmountEPKc", "fsp-srv; releases save, add-on content and cache storage names; SDK-owned mounts (RAM disks) are released in the SDK", void, h_fs_Unmount, const char *name) {
    if (!name || host_unmount(name)) return;
    int (*sdk_is_mounted)(const char *) = guest_sym("_ZN2nn2fs9IsMountedEPKc");
    void (*sdk_unmount)(const char *) = guest_sym("_ZN2nn2fs7UnmountEPKc");
    if (!sdk_is_mounted || !sdk_unmount || !sdk_is_mounted(name)) return;
    LOG("fs unmount %s: in the SDK's own mount table, released there", name);
    sdk_unmount(name);
}

// ---------- Archive members of mod folders ----------
// Monolith's games (Xenoblade Chronicles 2, Definitive Edition and 3, and their Switch 2 Editions) read nearly all their files from one archive, bf2.ard / bf3.ard, through its
// index, bf2.arh / bf3.arh (arh1.h); the RomFS holds no loose bdat/, chr/ or menu/ for an overlay folder to replace, so a mod's files were never read. When mod folders are set
// (DM_ROMFS_OVERLAY, DM_AOC_OVERLAY_<index>), opening an ARH1 index or its archive builds both on demand: each file of a mod folder that the RomFS does not have loose but the index
// names (its path relative to the index's folder) is appended past the archive's end, 16-byte aligned, and its member pointed there, stored as is. The first folder wins, as for loose
// files; a mount with no matching mod file keeps its archive as it was. Archives are cached in a bounded refcounted LRU cache (evicted without aborting, invalidated on Unmount),
// negative lookups use a bounded ring cache, and mod-file descriptors use a small bounded LRU cache so large mod packs never exhaust open file limits (docs/reference/services.md).
typedef struct {
    uint64_t at, n, src;
    int fd;               // base ARD fd (borrowed if base_is_img, owned by pair->base_fd if !base_is_img), or -1 for mod segments
    char *path;           // mod file host path (owned; NULL for base segment)
} vf_seg;

typedef struct vf_pair {
    struct vf_pair *next, *prev;
    int mount;
    uint64_t mount_gen, roots_hash;
    char mnt_name[32];
    char stem[512];
    uint8_t *idx;
    uint64_t idx_size;
    vf_seg *ard_seg;
    int nard_seg;
    uint64_t ard_size;
    int base_fd, base_is_img;
    int refs, in_cache;
} vf_pair_t;

typedef struct {
    int mount;
    uint64_t mount_gen, roots_hash;
    char stem[512];
} vf_neg_t;

typedef struct {
    vf_pair_t *pair;
    int is_arh;
    uint64_t gen;
} vf_handle_t;

typedef struct {
    char *path;
    int fd, refs;
    uint64_t use;
} vf_mod_fd_t;

#define VF_CACHE_MAX 16
#define VF_NEG_MAX 64
#define VF_MOD_FD_MAX 16
static pthread_mutex_t g_vf_lock = PTHREAD_MUTEX_INITIALIZER;
static vf_pair_t *g_vf_head, *g_vf_tail;
static int g_vf_ncache;
static vf_neg_t g_vf_neg[VF_NEG_MAX];
static int g_vf_nneg, g_vf_neg_next;
static vf_handle_t *g_vf_handles;
static uint32_t g_vf_hcap;
static uint64_t g_vf_hgen = 1;
static pthread_mutex_t g_vf_fd_lock = PTHREAD_MUTEX_INITIALIZER;
static vf_mod_fd_t g_vf_fds[VF_MOD_FD_MAX];
static uint64_t g_vf_fd_use;
static int g_vf_fds_init;

static void vf_mod_fd_ensure_init(void) {
    if (!g_vf_fds_init) {
        for (int i = 0; i < VF_MOD_FD_MAX; i++) { g_vf_fds[i].fd = -1; g_vf_fds[i].path = NULL; g_vf_fds[i].refs = 0; g_vf_fds[i].use = 0; }
        g_vf_fds_init = 1;
    }
}
static int vf_mod_fd_get(const char *path, int *slot_out) {
    *slot_out = -1;
    pthread_mutex_lock(&g_vf_fd_lock);
    vf_mod_fd_ensure_init();
    for (int i = 0; i < VF_MOD_FD_MAX; i++) {
        if (g_vf_fds[i].fd >= 0 && g_vf_fds[i].path && !strcmp(g_vf_fds[i].path, path)) {
            g_vf_fds[i].refs++; g_vf_fds[i].use = ++g_vf_fd_use;
            int fd = g_vf_fds[i].fd; *slot_out = i;
            pthread_mutex_unlock(&g_vf_fd_lock);
            return fd;
        }
    }
    pthread_mutex_unlock(&g_vf_fd_lock);
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    char *copy = strdup(path);
    if (!copy) return fd;   // fall back to uncached fd (closed by vf_mod_fd_put)
    pthread_mutex_lock(&g_vf_fd_lock);
    vf_mod_fd_ensure_init();
    int pick = -1; uint64_t best = UINT64_MAX;
    for (int i = 0; i < VF_MOD_FD_MAX; i++) {
        if (g_vf_fds[i].fd < 0) { pick = i; break; }
        if (g_vf_fds[i].refs == 0 && g_vf_fds[i].use < best) { best = g_vf_fds[i].use; pick = i; }
    }
    int old_fd = -1; char *old_path = NULL;
    if (pick >= 0) {
        old_fd = g_vf_fds[pick].fd; old_path = g_vf_fds[pick].path;
        g_vf_fds[pick].fd = fd; g_vf_fds[pick].path = copy; g_vf_fds[pick].refs = 1; g_vf_fds[pick].use = ++g_vf_fd_use;
        *slot_out = pick; copy = NULL;
    }
    pthread_mutex_unlock(&g_vf_fd_lock);
    free(copy);
    if (old_fd >= 0) close(old_fd);
    free(old_path);
    return fd;
}
static void vf_mod_fd_put(int fd, int slot) {
    if (slot < 0) { if (fd >= 0) close(fd); return; }
    pthread_mutex_lock(&g_vf_fd_lock);
    if (slot < VF_MOD_FD_MAX && g_vf_fds[slot].refs > 0) g_vf_fds[slot].refs--;
    pthread_mutex_unlock(&g_vf_fd_lock);
}
static void vf_mod_fd_flush_idle(void) {
    int to_close[VF_MOD_FD_MAX]; char *to_free[VF_MOD_FD_MAX]; int n = 0;
    pthread_mutex_lock(&g_vf_fd_lock);
    if (g_vf_fds_init) {
        for (int i = 0; i < VF_MOD_FD_MAX; i++) {
            if (g_vf_fds[i].fd >= 0 && g_vf_fds[i].refs == 0) {
                to_close[n] = g_vf_fds[i].fd; to_free[n] = g_vf_fds[i].path; n++;
                g_vf_fds[i].fd = -1; g_vf_fds[i].path = NULL; g_vf_fds[i].use = 0;
            }
        }
    }
    pthread_mutex_unlock(&g_vf_fd_lock);
    for (int i = 0; i < n; i++) { close(to_close[i]); free(to_free[i]); }
}

static void vf_pair_free(vf_pair_t *p) {
    if (!p) return;
    free(p->idx);
    if (p->ard_seg) {
        for (int i = 0; i < p->nard_seg; i++) free(p->ard_seg[i].path);
        free(p->ard_seg);
    }
    if (p->base_fd >= 0) close(p->base_fd);
    free(p);
}
static void vf_pair_unref(vf_pair_t *p) {
    if (!p) return;
    int dead = 0;
    pthread_mutex_lock(&g_vf_lock);
    if (--p->refs == 0) dead = 1;
    pthread_mutex_unlock(&g_vf_lock);
    if (dead) vf_pair_free(p);
}
// Unlink p from g_vf_head/tail under g_vf_lock. Returns p if its refcount reached 0 (caller frees after unlocking).
static vf_pair_t *vf_cache_unlink_locked(vf_pair_t *p) {
    if (!p->in_cache) return NULL;
    if (p->prev) p->prev->next = p->next; else g_vf_head = p->next;
    if (p->next) p->next->prev = p->prev; else g_vf_tail = p->prev;
    p->prev = p->next = NULL; p->in_cache = 0; g_vf_ncache--;
    return --p->refs == 0 ? p : NULL;
}
static void vf_cache_touch_locked(vf_pair_t *p) {
    if (!p->in_cache || g_vf_head == p) return;
    if (p->prev) p->prev->next = p->next;
    if (p->next) p->next->prev = p->prev; else g_vf_tail = p->prev;
    p->prev = NULL; p->next = g_vf_head;
    if (g_vf_head) g_vf_head->prev = p; else g_vf_tail = p;
    g_vf_head = p;
}
static vf_pair_t *vf_cache_insert_locked(vf_pair_t *p) {
    vf_pair_t *evicted = NULL;
    if (g_vf_ncache >= VF_CACHE_MAX) {
        vf_pair_t *victim = NULL;
        for (vf_pair_t *cur = g_vf_tail; cur; cur = cur->prev) if (cur->refs == 1) { victim = cur; break; }
        if (!victim) victim = g_vf_tail;   // even if all cached entries have open handles, detach LRU cleanly; handles keep it alive
        if (victim) evicted = vf_cache_unlink_locked(victim);
    }
    p->prev = NULL; p->next = g_vf_head;
    if (g_vf_head) g_vf_head->prev = p; else g_vf_tail = p;
    g_vf_head = p; p->in_cache = 1; p->refs++; g_vf_ncache++;
    return evicted;
}
static void vf_neg_add_locked(int mi, uint64_t mount_gen, const char *stem, uint64_t roots_hash) {
    for (int i = 0; i < g_vf_nneg; i++) {
        if (g_vf_neg[i].mount == mi && g_vf_neg[i].mount_gen == mount_gen && g_vf_neg[i].roots_hash == roots_hash && !strcmp(g_vf_neg[i].stem, stem)) return;
    }
    int slot = g_vf_nneg < VF_NEG_MAX ? g_vf_nneg++ : g_vf_neg_next;
    g_vf_neg_next = (slot + 1) % VF_NEG_MAX;
    g_vf_neg[slot].mount = mi; g_vf_neg[slot].mount_gen = mount_gen; g_vf_neg[slot].roots_hash = roots_hash;
    strlcpy(g_vf_neg[slot].stem, stem, sizeof g_vf_neg[slot].stem);
}
static int vf_neg_has_locked(int mi, uint64_t mount_gen, const char *stem, uint64_t roots_hash) {
    for (int i = 0; i < g_vf_nneg; i++) {
        if (g_vf_neg[i].mount == mi && g_vf_neg[i].mount_gen == mount_gen && g_vf_neg[i].roots_hash == roots_hash && !strcmp(g_vf_neg[i].stem, stem)) return 1;
    }
    return 0;
}
static void vf_invalidate_mount(int mi) {
    vf_pair_t *dead[VF_CACHE_MAX]; int ndead = 0;
    pthread_mutex_lock(&g_vf_lock);
    for (vf_pair_t *cur = g_vf_head, *nxt; cur; cur = nxt) {
        nxt = cur->next;
        if (cur->mount == mi) {
            vf_pair_t *d = vf_cache_unlink_locked(cur);
            if (d && ndead < VF_CACHE_MAX) dead[ndead++] = d;
        }
    }
    for (int i = 0; i < g_vf_nneg; i++) if (g_vf_neg[i].mount == mi) g_vf_neg[i].mount = -1;
    pthread_mutex_unlock(&g_vf_lock);
    for (int i = 0; i < ndead; i++) vf_pair_free(dead[i]);
    vf_mod_fd_flush_idle();
}
static int vf_handle_open_locked(vf_pair_t *p, int is_arh, uint64_t *out) {
    uint32_t slot = g_vf_hcap;
    for (uint32_t i = 0; i < g_vf_hcap; i++) if (!g_vf_handles[i].pair) { slot = i; break; }
    if (slot == g_vf_hcap) {
        uint32_t ncap = g_vf_hcap ? g_vf_hcap * 2 : 32;
        if (ncap > 0x1000000u) return 0;
        vf_handle_t *grown = realloc(g_vf_handles, (size_t)ncap * sizeof *grown);
        if (!grown) return 0;
        memset(grown + g_vf_hcap, 0, (size_t)(ncap - g_vf_hcap) * sizeof *grown);
        g_vf_handles = grown; g_vf_hcap = ncap;
    }
    uint64_t gen = (++g_vf_hgen) & 0x1ffffffffull;
    if (!gen) gen = (++g_vf_hgen) & 0x1ffffffffull;
    g_vf_handles[slot] = (vf_handle_t){ .pair = p, .is_arh = is_arh, .gen = gen };
    p->refs++;
    *out = FH_OUT(VF_HANDLE(slot, gen));
    return 1;
}
static int vf_handle_pin(uint64_t h, vf_pair_t **pair_out, int *is_arh_out) {
    uint32_t slot = VF_SLOT(h); uint64_t gen = VF_GEN(h);
    pthread_mutex_lock(&g_vf_lock);
    if (slot >= g_vf_hcap || !g_vf_handles[slot].pair || g_vf_handles[slot].gen != gen) {
        pthread_mutex_unlock(&g_vf_lock);
        return 0;
    }
    vf_pair_t *p = g_vf_handles[slot].pair;
    p->refs++;
    *pair_out = p; *is_arh_out = g_vf_handles[slot].is_arh;
    pthread_mutex_unlock(&g_vf_lock);
    return 1;
}
static void vf_handle_close(uint64_t h) {
    uint32_t slot = VF_SLOT(h); uint64_t gen = VF_GEN(h);
    vf_pair_t *p = NULL;
    pthread_mutex_lock(&g_vf_lock);
    if (slot < g_vf_hcap && g_vf_handles[slot].pair && g_vf_handles[slot].gen == gen) {
        p = g_vf_handles[slot].pair;
        g_vf_handles[slot].pair = NULL;
        g_vf_handles[slot].gen = 0;
    }
    pthread_mutex_unlock(&g_vf_lock);
    vf_pair_unref(p);
}
// Diagnostic/test snapshot of archive cache and handle state
static void vf_stats(int *ncache, int *nneg, int *nopen, int *nmod_fds) {
    pthread_mutex_lock(&g_vf_lock);
    if (ncache) *ncache = g_vf_ncache;
    if (nneg) { int c = 0; for (int i = 0; i < g_vf_nneg; i++) if (g_vf_neg[i].mount >= 0) c++; *nneg = c; }
    if (nopen) { int c = 0; for (uint32_t i = 0; i < g_vf_hcap; i++) if (g_vf_handles[i].pair) c++; *nopen = c; }
    pthread_mutex_unlock(&g_vf_lock);
    if (nmod_fds) {
        int c = 0;
        pthread_mutex_lock(&g_vf_fd_lock);
        if (g_vf_fds_init) for (int i = 0; i < VF_MOD_FD_MAX; i++) if (g_vf_fds[i].fd >= 0) c++;
        pthread_mutex_unlock(&g_vf_fd_lock);
        *nmod_fds = c;
    }
}

// Deterministic, deduplicated list of overlay directories searched for ARH1 archive members:
// the mount's own overlay first, then DM_ROMFS_OVERLAY, then DM_AOC_OVERLAY_<index> sorted numerically by index.
// Trailing slashes are stripped so fts_open paths always yield a clean "/..." relative member path.
extern char **environ;
typedef struct { char **dirs; size_t n, cap; uint64_t hash; } vf_root_list;
typedef struct { long idx; const char *val; } vf_aoc_env;
static int vf_aoc_env_cmp(const void *a, const void *b) {
    long x = ((const vf_aoc_env *)a)->idx, y = ((const vf_aoc_env *)b)->idx;
    return (x > y) - (x < y);
}
static void vf_roots_free(vf_root_list *l) {
    for (size_t i = 0; i < l->n; i++) free(l->dirs[i]);
    free(l->dirs); memset(l, 0, sizeof *l);
}
static int vf_roots_add_spec(vf_root_list *l, const char *spec) {
    if (!spec || !*spec) return 1;
    const char *p = spec;
    while (*p) {
        const char *col = strchr(p, ':');
        size_t len = col ? (size_t)(col - p) : strlen(p);
        while (len > 1 && p[len - 1] == '/') len--;
        if (len > 0) {
            int dup = 0;
            for (size_t i = 0; i < l->n; i++) if (strlen(l->dirs[i]) == len && !memcmp(l->dirs[i], p, len)) { dup = 1; break; }
            if (!dup) {
                if (l->n == l->cap) {
                    size_t ncap = l->cap ? l->cap * 2 : 8;
                    char **grown = realloc(l->dirs, ncap * sizeof *grown);
                    if (!grown) return 0;
                    l->dirs = grown; l->cap = ncap;
                }
                char *copy = malloc(len + 1);
                if (!copy) return 0;
                memcpy(copy, p, len); copy[len] = 0;
                l->dirs[l->n++] = copy;
                for (size_t k = 0; k <= len; k++) { l->hash ^= (uint8_t)copy[k]; l->hash *= 1099511628211ull; }
            }
        }
        p = col ? col + 1 : p + strlen(p);
    }
    return 1;
}
static int vf_roots_collect(const char *mnt_overlay, vf_root_list *l) {
    memset(l, 0, sizeof *l); l->hash = 1469598103934665603ull;
    if (!vf_roots_add_spec(l, mnt_overlay)) { vf_roots_free(l); return 0; }
    if (!vf_roots_add_spec(l, getenv("DM_ROMFS_OVERLAY"))) { vf_roots_free(l); return 0; }
    vf_aoc_env *aocs = NULL; int naoc = 0, caoc = 0;
    for (char **e = environ; e && *e; e++) {
        if (strncmp(*e, "DM_AOC_OVERLAY_", 15)) continue;
        const char *num = *e + 15; char *end = NULL;
        if (!isdigit((unsigned char)*num)) continue;
        long idx = strtol(num, &end, 10);
        if (!end || *end != '=' || idx < 0 || !end[1]) continue;
        if (naoc == caoc) {
            int ncap = caoc ? caoc * 2 : 8;
            vf_aoc_env *grown = realloc(aocs, (size_t)ncap * sizeof *grown);
            if (!grown) { free(aocs); vf_roots_free(l); return 0; }
            aocs = grown; caoc = ncap;
        }
        aocs[naoc++] = (vf_aoc_env){ idx, end + 1 };
    }
    if (naoc > 1) qsort(aocs, (size_t)naoc, sizeof *aocs, vf_aoc_env_cmp);
    int ok = 1;
    for (int i = 0; i < naoc && ok; i++) ok = vf_roots_add_spec(l, aocs[i].val);
    free(aocs);
    if (!ok || !l->n) { vf_roots_free(l); return 0; }
    return 1;
}
static int vf_overlay_has(const mount_t *m, const char *rest) {
    if (!m->overlay[0]) return 0;
    char *roots = strdup(m->overlay), *save = NULL, hp[1024]; int found = 0;
    if (!roots) return 0;
    for (char *root = strtok_r(roots, ":", &save); root && !found; root = strtok_r(NULL, ":", &save))
        found = root_path(root, rest, hp, sizeof hp) && !access(hp, F_OK);
    free(roots); return found;
}
static int vf_base_has_loose(const romfs_img *img, const char *mnt_dir, const char *full) {
    if (img) return img_find(img, full) >= 0;
    PATH_LOCK(); char hp[1024];
    return root_path(mnt_dir, full, hp, sizeof hp) && !access(hp, F_OK);
}
typedef struct { uint32_t eidx; char *path; uint64_t n; } vf_member;
static void vf_members_free(vf_member *mem, int nmem) {
    for (int i = 0; i < nmem; i++) free(mem[i].path);
    free(mem);
}
// Build a refcounted virtual archive pair off g_path_lock and g_vf_lock. Returns NULL when the archive is not ARH1, has no matching mod files, or fails validation.
static vf_pair_t *vf_build_pair(int mi, uint64_t mount_gen, const char *mnt_name, const char *mnt_dir, const romfs_img *img,
                                const char *stem, const char *arh_rest, const char *ard_rest,
                                const char *arh_hp, uint64_t asrc, uint64_t an,
                                const char *ard_hp, uint64_t dsrc, uint64_t dn,
                                const vf_root_list *roots) {
    int afd = -1;
    if (img) afd = img->fd;
    else {
        struct stat ast, dst;
        if ((afd = open(arh_hp, O_RDONLY)) < 0) return NULL;
        if (fstat(afd, &ast) || !S_ISREG(ast.st_mode) || stat(ard_hp, &dst) || !S_ISREG(dst.st_mode)) { close(afd); return NULL; }
        asrc = 0; an = (uint64_t)ast.st_size; dsrc = 0; dn = (uint64_t)dst.st_size;
    }
    // Check magic before allocating the full index buffer: non-ARH1 .arh files exit quietly without a large read
    uint8_t hdr[4];
    if (an < ARH1_HEADER || an > (1u << 30) || !romfs_image_read(afd, hdr, 4, (off_t)asrc) || memcmp(hdr, "arh1", 4)) {
        if (!img) close(afd);
        return NULL;
    }
    uint8_t *idx = malloc(an); arh1_t a;
    if (!idx) {
        LOG("[RED] fs archive %s:%s: out of memory reading index (%llu bytes)", mnt_name, arh_rest, (unsigned long long)an);
        if (!img) close(afd);
        return NULL;
    }
    if (!romfs_image_read(afd, idx, an, (off_t)asrc) || arh1_open(idx, an, &a)) {
        LOG("[RED] fs archive %s:%s: not an ARH1 index the host can read; its mod folders' files are not packed in", mnt_name, arh_rest);
        free(idx); if (!img) close(afd);
        return NULL;
    }
    if (!img) close(afd);

    char dir[512]; strlcpy(dir, stem, sizeof dir);
    char *sl = strrchr(dir, '/'); if (sl) *sl = 0; else dir[0] = 0;
    uint8_t *taken = calloc(a.nfiles ? a.nfiles : 1, 1);
    if (!taken) { arh1_free(&a); free(idx); return NULL; }
    vf_member *mem = NULL; int nmem = 0, nloose = 0, oom = 0; char first_loose[512] = "";
    for (size_t ri = 0; ri < roots->n && !oom; ri++) {
        char top[1024];
        {
            PATH_LOCK();
            if (!root_path(roots->dirs[ri], dir, top, sizeof top)) continue;
        }
        size_t tl = strlen(top);
        while (tl > 1 && top[tl - 1] == '/') top[--tl] = 0;
        char *argv[] = { top, NULL };
        FTS *f = fts_open(argv, FTS_LOGICAL | FTS_NOCHDIR, NULL); FTSENT *e;
        if (!f) continue;
        while ((e = fts_read(f))) {
            if (e->fts_info == FTS_D && e->fts_level > 0 && e->fts_name[0] == '.') { fts_set(f, e, FTS_SKIP); continue; }
            if (e->fts_info != FTS_F || e->fts_name[0] == '.' || strlen(e->fts_path) <= tl) continue;
            const char *raw_rel = e->fts_path + tl;
            char rel_buf[1024]; const char *rel = raw_rel;
            if (raw_rel[0] != '/') { snprintf(rel_buf, sizeof rel_buf, "/%s", raw_rel); rel = rel_buf; }
            char full[1024]; snprintf(full, sizeof full, "%s%s", dir, rel);
            if (!strcmp(full, arh_rest) || !strcmp(full, ard_rest)) continue;
            int64_t fid = arh1_find(&a, rel);
            if (fid < 0) {
                char low[1024] = ""; size_t i = 0;
                for (; rel[i] && i + 1 < sizeof low; i++) low[i] = (char)tolower((unsigned char)rel[i]);
                low[i] = 0; fid = arh1_find(&a, low);
            }
            if (fid < 0) { if (!nloose++) strlcpy(first_loose, rel, sizeof first_loose); continue; }
            int64_t eidx = arh1_entry_index(&a, idx, (uint32_t)fid);
            if (eidx < 0 || (uint64_t)eidx >= a.nfiles) { if (!nloose++) strlcpy(first_loose, rel, sizeof first_loose); continue; }
            if (taken[eidx]) continue;   // a folder before this one has it
            if (vf_base_has_loose(img, mnt_dir, full)) continue;   // a loose RomFS file: the overlay itself serves it
            struct stat st = { 0 };
            int sres = stat(e->fts_path, &st);
            if (sres || !S_ISREG(st.st_mode) || st.st_size < 0 || (uint64_t)st.st_size > UINT32_MAX) {
                LOG("[RED] fs archive %s:%s: cannot read %s (%s)", mnt_name, arh_rest, e->fts_path, !sres && st.st_size > (off_t)UINT32_MAX ? "over 4 GB" : strerror(errno));
                continue;
            }
            // An empty file is what an archive tool leaves when it cannot unpack an entry (7-Zip and RAR 7's compression: XC3's Ultimate Rebalance mod came out as nine
            // 0-byte bdat files, and the game, given empty tables, stayed on a black screen). No game file is empty where a mod replaces one: it is left out, named in red
            if (!st.st_size) {
                LOG("[RED] fs archive %s:%s: %s is empty (a mod download that did not unpack?); the game's own %s is kept", mnt_name, arh_rest, e->fts_path, rel);
                continue;
            }
            char *pcopy = strdup(e->fts_path);
            vf_member *grown = pcopy ? realloc(mem, ((size_t)nmem + 1) * sizeof *mem) : NULL;
            if (!pcopy || !grown) { free(pcopy); oom = 1; break; }
            mem = grown;
            taken[eidx] = 1; mem[nmem++] = (vf_member){ (uint32_t)eidx, pcopy, (uint64_t)st.st_size };
            if (g_flag.fs) LOG("fs archive %s:%s: %s from %s (%lld bytes)", mnt_name, arh_rest, rel, e->fts_path, (long long)st.st_size);
        }
        fts_close(f);
    }
    free(taken);
    if (nloose && g_flag.fs) LOG("fs archive %s:%s: %d file%s of the mod folders not in this archive (first: %s; another archive or the RomFS may have %s)",
                                 mnt_name, arh_rest, nloose, nloose == 1 ? "" : "s", first_loose, nloose == 1 ? "it" : "them");
    if (oom || !nmem) {
        if (oom) LOG("[RED] fs archive %s:%s: out of memory building mod member list", mnt_name, arh_rest);
        vf_members_free(mem, nmem); arh1_free(&a); free(idx);
        return NULL;
    }
    int base_fd = -1;
    if (!img) {
        base_fd = open(ard_hp, O_RDONLY);
        struct stat dst;
        if (base_fd < 0 || fstat(base_fd, &dst) || !S_ISREG(dst.st_mode)) {
            if (base_fd >= 0) close(base_fd);
            vf_members_free(mem, nmem); arh1_free(&a); free(idx);
            return NULL;
        }
        dn = (uint64_t)dst.st_size;
    }
    vf_pair_t *p = calloc(1, sizeof *p);
    vf_seg *segs = calloc((size_t)nmem + 1, sizeof *segs);
    if (!p || !segs) {
        free(p); free(segs);
        if (base_fd >= 0) close(base_fd);
        vf_members_free(mem, nmem); arh1_free(&a); free(idx);
        return NULL;
    }
    p->mount = mi; p->mount_gen = mount_gen; p->roots_hash = roots->hash;
    strlcpy(p->mnt_name, mnt_name, sizeof p->mnt_name);
    strlcpy(p->stem, stem, sizeof p->stem);
    p->idx = idx; p->idx_size = an;
    p->ard_seg = segs; p->nard_seg = nmem + 1;
    p->base_fd = base_fd; p->base_is_img = img != NULL;
    segs[0] = (vf_seg){ .at = 0, .n = dn, .src = dsrc, .fd = img ? img->fd : base_fd, .path = NULL };
    uint64_t at = (dn + 15) & ~15ull, added = 0;
    p->ard_size = dn;
    for (int i = 0; i < nmem; i++) {
        if (arh1_redirect_index(&a, idx, mem[i].eidx, at, (uint32_t)mem[i].n)) {
            // Unreachable since eidx was validated against a.nfiles; fail closed instead of aborting
            for (int j = i; j < nmem; j++) free(mem[j].path);
            free(mem); arh1_free(&a); vf_pair_free(p);
            return NULL;
        }
        segs[i + 1] = (vf_seg){ .at = at, .n = mem[i].n, .src = 0, .fd = -1, .path = mem[i].path };
        if (at + mem[i].n > p->ard_size) p->ard_size = at + mem[i].n;
        added += mem[i].n; at = (at + mem[i].n + 15) & ~15ull;
    }
    free(mem); arh1_free(&a);
    LOG("fs archive %s:%s: %d member%s replaced by files of the mod folders (%.1f MB, read past the archive's %.2f GB)", mnt_name, arh_rest, nmem, nmem == 1 ? "" : "s", added / 1e6, dn / 1e9);
    return p;
}
// 1 with *out a handle when path is an ARH1 index or archive the mod folders change; 0 to open it as usual
static int vf_open(const char *path, int mode, uint64_t *out) {
    if (!path || (mode & (MODE_WRITE | MODE_APPEND))) return 0;
    size_t pl = strlen(path);
    if (pl < 5 || (strcmp(path + pl - 4, ".arh") && strcmp(path + pl - 4, ".ard"))) return 0;
    char fwd[1024]; path = fwd_slashes(path, fwd, sizeof fwd);
    const char *c = strchr(path, ':'); if (!c) return 0;

    int mi = -1, is_arh = 0;
    uint64_t mount_gen = 0, asrc = 0, an = 0, dsrc = 0, dn = 0;
    const romfs_img *img = NULL;
    char stem[512], arh_rest[512], ard_rest[512], mnt_name[32], mnt_dir[1024], mnt_overlay[4096];
    char arh_hp[1024] = "", ard_hp[1024] = "";
    {
        PATH_LOCK();
        for (int i = 0; i < g_nmnt; i++) if (mnt_is(&g_mnt[i], path, (size_t)(c - path))) { mi = i; break; }
        if (mi < 0 || g_mnt[mi].commit[0] || !g_mnt[mi].ro) return 0;   // archives live on read-only mounts
        char normed[1024]; const char *rest = normalize_rest(c + 1, normed, sizeof normed);
        if (!rest) return 0;
        size_t rl = strlen(rest);
        if (rl < 5 || rl - 4 >= sizeof stem - 4) return 0;
        if (strcmp(rest + rl - 4, ".arh") && strcmp(rest + rl - 4, ".ard")) return 0;
        is_arh = rest[rl - 1] == 'h';
        char norm_stem[512];
        if (rest[0] != '/') {
            if (rl - 4 + 1 >= sizeof stem - 4) return 0;
            norm_stem[0] = '/'; memcpy(norm_stem + 1, rest, rl - 4); norm_stem[rl - 3] = 0;
        } else {
            memcpy(norm_stem, rest, rl - 4); norm_stem[rl - 4] = 0;
        }
        strlcpy(stem, norm_stem, sizeof stem);
        snprintf(arh_rest, sizeof arh_rest, "%s.arh", stem);
        snprintf(ard_rest, sizeof ard_rest, "%s.ard", stem);
        const mount_t *m = &g_mnt[mi];
        if (vf_overlay_has(m, arh_rest) || vf_overlay_has(m, ard_rest)) return 0;   // a mod folder replaces either file whole
        if (m->img) {
            int64_t ak = img_find(m->img, arh_rest), dk = img_find(m->img, ard_rest);
            if (ak < 0 || !m->img->e[ak].type || dk < 0 || !m->img->e[dk].type) return 0;
            img = m->img;
            asrc = m->img->e[ak].a; an = m->img->e[ak].b;
            dsrc = m->img->e[dk].a; dn = m->img->e[dk].b;
        } else {
            if (!root_path(m->dir, arh_rest, arh_hp, sizeof arh_hp) || !root_path(m->dir, ard_rest, ard_hp, sizeof ard_hp)) return 0;
        }
        mount_gen = atomic_load(&m->mount_gen);
        strlcpy(mnt_name, m->name, sizeof mnt_name);
        strlcpy(mnt_dir, m->dir, sizeof mnt_dir);
        strlcpy(mnt_overlay, m->overlay, sizeof mnt_overlay);
    }

    vf_root_list roots;
    if (!vf_roots_collect(mnt_overlay, &roots)) return 0;

    // Fast path: check cached pair or negative cache
    pthread_mutex_lock(&g_vf_lock);
    for (vf_pair_t *cur = g_vf_head; cur; cur = cur->next) {
        if (cur->mount == mi && cur->mount_gen == mount_gen && cur->roots_hash == roots.hash && !strcmp(cur->stem, stem)) {
            vf_cache_touch_locked(cur);
            int ok = vf_handle_open_locked(cur, is_arh, out);
            pthread_mutex_unlock(&g_vf_lock);
            vf_roots_free(&roots);
            if (ok) {
                fslog_init();
                if (g_flag.fs) LOG("fs open [%.2fs] %s mode=%d → archive with mod files (cached)", (now_ns() - g_t0_ns) / 1e9, path, mode);
            }
            return ok;
        }
    }
    if (vf_neg_has_locked(mi, mount_gen, stem, roots.hash)) {
        pthread_mutex_unlock(&g_vf_lock);
        vf_roots_free(&roots);
        return 0;
    }
    pthread_mutex_unlock(&g_vf_lock);

    vf_pair_t *built = vf_build_pair(mi, mount_gen, mnt_name, mnt_dir, img, stem, arh_rest, ard_rest, arh_hp, asrc, an, ard_hp, dsrc, dn, &roots);
    vf_pair_t *to_free_a = NULL, *to_free_b = NULL;
    int opened = 0;

    pthread_mutex_lock(&g_vf_lock);
    int still_valid = atomic_load(&g_mnt[mi].mount_gen) == mount_gen && !g_mnt[mi].released;
    if (!built) {
        if (still_valid) vf_neg_add_locked(mi, mount_gen, stem, roots.hash);
    } else if (!still_valid) {
        to_free_a = built;
    } else {
        vf_pair_t *existing = NULL;
        for (vf_pair_t *cur = g_vf_head; cur; cur = cur->next) {
            if (cur->mount == mi && cur->mount_gen == mount_gen && cur->roots_hash == roots.hash && !strcmp(cur->stem, stem)) { existing = cur; break; }
        }
        if (existing) {
            vf_cache_touch_locked(existing);
            opened = vf_handle_open_locked(existing, is_arh, out);
            to_free_a = built;
        } else {
            to_free_b = vf_cache_insert_locked(built);
            opened = vf_handle_open_locked(built, is_arh, out);
        }
    }
    pthread_mutex_unlock(&g_vf_lock);

    vf_pair_free(to_free_a);
    vf_pair_free(to_free_b);
    vf_roots_free(&roots);
    if (opened) {
        fslog_init();
        if (g_flag.fs) LOG("fs open [%.2fs] %s mode=%d → archive with mod files", (now_ns() - g_t0_ns) / 1e9, path, mode);
    }
    return opened;
}

// ---------- Files ----------
HLE_FORCE("_ZN2nn2fs8OpenFileEPNS0_10FileHandleEPKci", "fsp-srv → open(2)", Result, h_fs_OpenFile, uint64_t *out, const char *path, int mode) { dm_thread_service_request();
    Result (*sdk_open)(uint64_t *, const char *, int) = sdk_path_call(path, "_ZN2nn2fs8OpenFileEPNS0_10FileHandleEPKci");
    if (sdk_open) return sdk_opened(sdk_open(out, path, mode), out, "_ZN2nn2fs9CloseFileENS0_10FileHandleE");
    if (vf_open(path, mode, out)) return RES_OK;
    int mi; int64_t k;
    if (img_path(path, &mi, &k)) {
        if (k < 0) return err_res("open", path);
        if (!g_mnt[mi].img->e[k].type) return RES_PATH_NOT_FOUND;
        if (mode & (MODE_WRITE | MODE_APPEND)) { log_ro_write(path); return RES_FAIL; }
        img_ent *ent = &g_mnt[mi].img->e[k];   // a damaged file is named once, at its first open
        if ((ent->flags & IMG_ENT_DAMAGED) && !(__atomic_fetch_or(&ent->flags, IMG_ENT_REPORTED, __ATOMIC_RELAXED) & IMG_ENT_REPORTED))
            LOG("[RED] fs %s failed the NCA's hash check when it was extracted (a damaged NSP, --allow-damaged); its bytes may be wrong", path);
        *out = FH_OUT(IMG_HANDLE(mi, k));
        fslog_open(IMG_HANDLE(mi, k), path);
        if (g_flag.fs) LOG("fs open [%.2fs] %s mode=%d → image entry %lld", (now_ns() - g_t0_ns) / 1e9, path, mode, (long long)k);
        return RES_OK;
    }
    HP_ACCESS(path, 0, mode & (MODE_WRITE | MODE_APPEND));
    if (mode & (MODE_WRITE | MODE_APPEND)) RW();
    int fd = open(hp, (mode & (MODE_WRITE | MODE_APPEND)) ? ((mode & MODE_READ) ? O_RDWR : O_WRONLY) : O_RDONLY);
    if (fd < 0) return mode & (MODE_WRITE | MODE_APPEND) ? save_path_error("open", path) : err_res("open", hp);
    struct stat st; fstat(fd, &st);
    if (S_ISDIR(st.st_mode)) { close(fd); return RES_PATH_NOT_FOUND; }
    if (fd >= (int)sizeof g_fmode) die("fd beyond the table");
    g_fmode[fd] = (uint8_t)mode; *out = FH_OUT(fd);
    { const char *c = strchr(path, ':'); size_t ln = c ? (size_t)(c - path) : 0; uint16_t token = 0; uint64_t gen = 0;
      for (int i = 0; c && i < g_nmnt; i++) if (mnt_is(&g_mnt[i], path, ln) && g_mnt[i].txn_root >= 0) {
          int txn = g_mnt[i].txn_root; token = (uint16_t)(txn + 1); gen = atomic_load(&g_mnt[txn].work_gen); break;
      }
      atomic_store(&g_fgen[fd], gen); atomic_store(&g_ftxn[fd], token); }
    fslog_open((uint64_t)fd, path);
    if (g_flag.fs) LOG("fs open [%.2fs] %s mode=%d → fd %d", (now_ns() - g_t0_ns) / 1e9, path, mode, fd);
    return RES_OK;
}
// sz bytes of fd at pos into the guest's buf (prepared by the caller); *got_out: how many came before the end of the file
static Result read_at(int fd, int64_t pos, void *buf, size_t sz, size_t *got_out, int *reprep) {
    size_t got = 0;
    while (got < sz) {
        ssize_t r = pread(fd, (uint8_t *)buf + got, sz - got, pos + got);
        if (r < 0) { if (errno == EINTR) continue;
            // The graphics layer write-protects tracked pages again after each upload (nvn_dirty.c), so a page made writable above can be read-only again by the time pread
            // writes it: a plain write would fault into the tracker's handler, a system call gets EFAULT. Prepare the rest again (unprotect, mark dirty) and read on. Monster Train 2
            // at 60 fps lost one read this way in two of three runs on the Mac (0x2c000 bytes of pool pages, protection read-only), never at 30 fps, where uploads come half as often
            if (errno == EFAULT && (*reprep)++ < 8) {
                static _Atomic int once; if (!once++) LOG("[fs] ReadFile into %p+%#zx: the destination was write-protected again during the read, prepared again at +%#zx (first case)", buf, sz, got);
                dm_guest_write_prepare((uint8_t *)buf + got, sz - got); continue; }
            if (errno == EFAULT) {   // the destination is not writable host memory: say where, with the protection of its VM region
                int e = errno; vm_address_t ra = (vm_address_t)((uint8_t *)buf + got); vm_size_t rs = 0; vm_region_basic_info_data_64_t vi; mach_msg_type_number_t cnt = VM_REGION_BASIC_INFO_COUNT_64; mach_port_t obj = MACH_PORT_NULL;
                kern_return_t kr = vm_region_64(mach_task_self(), &ra, &rs, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&vi, &cnt, &obj);
                LOG("[RED] fs ReadFile into %p+%#zx failed at +%#zx (EFAULT): VM region %#lx+%#lx protection %d%s", buf, sz, got, (unsigned long)ra, (unsigned long)rs, kr == KERN_SUCCESS ? vi.protection : -1, kr == KERN_SUCCESS ? "" : " (none)");
                errno = e; }
            return err_res("pread", "fd"); }
        if (r == 0) break;
        got += r;
    }
    *got_out = got; return RES_OK;
}
// sz bytes at off of a virtualized ARD archive: its segments, and zeros between them
static Result vf_read_ard(const vf_pair_t *p, int64_t off, void *buf, size_t sz, size_t *got_out) {
    size_t got = 0; int reprep = 0;
    while (got < sz) {
        uint64_t pos = (uint64_t)off + got; int lo = 0, hi = p->nard_seg;   // the first segment that ends past pos
        while (lo < hi) { int mid = (lo + hi) / 2; if (p->ard_seg[mid].at + p->ard_seg[mid].n <= pos) lo = mid + 1; else hi = mid; }
        if (lo == p->nard_seg) break;
        const vf_seg *g = &p->ard_seg[lo];
        if (pos < g->at) { size_t z = g->at - pos < sz - got ? (size_t)(g->at - pos) : sz - got; memset((uint8_t *)buf + got, 0, z); got += z; continue; }
        size_t n = g->at + g->n - pos < sz - got ? (size_t)(g->at + g->n - pos) : sz - got, r = 0;
        if (g->path) {
            int fd_slot = -1, mfd = vf_mod_fd_get(g->path, &fd_slot);
            if (mfd < 0) return err_res("open", g->path);
            Result e = read_at(mfd, (int64_t)(pos - g->at), (uint8_t *)buf + got, n, &r, &reprep);
            vf_mod_fd_put(mfd, fd_slot);
            if (e != RES_OK) return e;
        } else {
            Result e = read_at(g->fd, (int64_t)(g->src + (pos - g->at)), (uint8_t *)buf + got, n, &r, &reprep);
            if (e != RES_OK) return e;
        }
        got += r;
        if (r < n) break;   // the file under the segment got shorter
    }
    *got_out = got; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs8ReadFileEPmNS0_10FileHandleElPvm", "fsp-srv → pread(2)", Result, h_fs_ReadFile, size_t *out, uint64_t h, int64_t off, void *buf, size_t sz) { dm_thread_service_request();
    SDK_HANDLE(h, "_ZN2nn2fs8ReadFileEPmNS0_10FileHandleElPvm", Result (*)(size_t *, uint64_t, int64_t, void *, size_t), RES_FAIL, out, h, off, buf, sz);
    h = FH_IN(h);
    if (!h) { *out = 0; return RES_FAIL; }   // a file handle is an fd; 0 is stdin and never a file the game opened: the null handle the game keeps using after a failed open
    size_t got = 0; int reprep = 0, fd = (int)h; int64_t base = 0;
    vf_pair_t *vfp = NULL; int vf_is_arh = 0; char vf_lpath[600] = "";
    if (IMG_H(h)) {   // an image entry: read the image's descriptor at the entry's offset, never past its end
        const img_ent *x = &g_mnt[IMG_M(h)].img->e[IMG_K(h)];
        fd = g_mnt[IMG_M(h)].img->fd; base = (int64_t)x->a;
        sz = off < 0 || (uint64_t)off >= x->b ? 0 : (size_t)(x->b - off) < sz ? (size_t)(x->b - off) : sz;
    } else if (VF_H(h)) {
        if (!vf_handle_pin(h, &vfp, &vf_is_arh)) { *out = 0; return RES_FAIL; }
        uint64_t vlen = vf_is_arh ? vfp->idx_size : vfp->ard_size;
        sz = off < 0 || (uint64_t)off >= vlen ? 0 : (size_t)(vlen - (uint64_t)off) < sz ? (size_t)(vlen - (uint64_t)off) : sz;
        if (g_fslog) snprintf(vf_lpath, sizeof vf_lpath, "%s:%s.%s", vfp->mnt_name, vfp->stem, vf_is_arh ? "arh" : "ard");
    }
    dm_guest_write_prepare(buf, sz);   // The destination may be a texture pool page write-protected by the graphics layer: a kernel write to a read-only page returns EFAULT instead of page-faulting, so unprotect and mark dirty first
    int stall_ms = atomic_load_explicit(&g_stall_ms, memory_order_relaxed); if (stall_ms < 0) stall_ms = stall_init();
    int timed = stall_ms && IMG_H(h) && stall_mount(IMG_M(h));   // DM_FS_STALL_MS=0: nothing past that load; a folder's fd is never an image handle, so its reads stay out
    uint64_t t0 = timed ? now_ns() : 0;
    Result rr;
    if (vfp) {
        if (vf_is_arh) { if (sz) memcpy(buf, vfp->idx + (uint64_t)off, sz); got = sz; rr = RES_OK; }
        else rr = vf_read_ard(vfp, off, buf, sz, &got);
        vf_pair_unref(vfp);
    } else {
        rr = read_at(fd, base + off, buf, sz, &got, &reprep);
    }
    if (rr != RES_OK) return rr;
    *out = got;
    if (timed) stall_note((uint64_t)base + (uint64_t)off, got, t0, now_ns(), stall_ms);
    if (g_fslog) { pthread_mutex_lock(&g_fslog_lock);
        static int hash_on = -1; if (hash_on < 0) hash_on = getenv("DM_FSLOG_HASH") != NULL;   // DM_FSLOG_HASH=1: append a column with the FNV-1a 64 of the content read (to compare whether the bytes read from two resource packs match)
        uint64_t fh = 0xcbf29ce484222325ull; if (hash_on) for (size_t i = 0; i < got; i++) fh = (fh ^ ((uint8_t *)buf)[i]) * 0x100000001b3ull;
        const char *lp = vf_lpath[0] ? vf_lpath : fslog_path(h);
        if (hash_on) fprintf(g_fslog, "%.4f\t%s\t%lld\t%zu\t%p\t%016llx\n", (now_ns() - g_t0_ns) / 1e9, lp, (long long)off, got, buf, (unsigned long long)fh);
        else fprintf(g_fslog, "%.4f\t%s\t%lld\t%zu\t%p\n", (now_ns() - g_t0_ns) / 1e9, lp, (long long)off, got, buf);
        pthread_mutex_unlock(&g_fslog_lock); }
    if (g_flag.fs) {   // Read metering: print a line every 64 MiB accumulated or every 1000 reads
        static uint64_t n, bytes, next_b = 64 << 20; static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER;
        pthread_mutex_lock(&m); n++; bytes += got;
        if (bytes >= next_b || n % 1000 == 0) { LOG("fs read total: %llu reads %.1f MiB (this one: fd %d offset %#llx length %#zx)", n, bytes / 1048576.0, (int)h, off, got); if (bytes >= next_b) next_b += 64 << 20; }
        pthread_mutex_unlock(&m);
    }
    return RES_OK;
}
// Acquire the transaction read lock for a writable fd and reject handles opened before a rollback.
static int txn_write_enter(int fd, const char *op, pthread_rwlock_t **guard, int *stale) {
    uint16_t token = atomic_load(&g_ftxn[fd]);
    uint64_t gen = atomic_load(&g_fgen[fd]);
    int txn = token ? token - 1 : -1;
    *stale = 0;
    if (txn >= 0) {
        *guard = &g_txn_lock[txn];
        pthread_rwlock_rdlock(*guard);
        if (gen != atomic_load(&g_mnt[txn].work_gen)) {
            static _Atomic int stale_red;
            if (atomic_fetch_add(&stale_red, 1) < 8) LOG("[RED] fs %s on fd %d rejected: handle opened before save rollback", op, fd);
            *stale = 1;
        }
    }
    return txn;
}
HLE_FORCE("_ZN2nn2fs9WriteFileENS0_10FileHandleElPKvmRKNS0_11WriteOptionE", "fsp-srv → pwrite(2)", Result, h_fs_WriteFile, uint64_t h, int64_t off, const void *buf, size_t sz, const void *opt) { dm_thread_service_request();
    SDK_HANDLE(h, "_ZN2nn2fs9WriteFileENS0_10FileHandleElPKvmRKNS0_11WriteOptionE", Result (*)(uint64_t, int64_t, const void *, size_t, const void *), RES_FAIL, h, off, buf, sz, opt);
    h = FH_IN(h);
    if (!h || IMG_H(h) || VF_H(h)) return RES_FAIL;
    pthread_rwlock_t *txn_guard __attribute__((cleanup(txn_unlock))) = NULL;
    int stale = 0, txn = txn_write_enter((int)h & 0xffff, "WriteFile", &txn_guard, &stale);
    if (stale) return RES_FAIL;
    (void)opt; size_t put = 0;
    if (txn >= 0) {                                                     // Save write injection point (for deterministic regression; only writes on the save mount are counted)
        pthread_once(&g_save_test_once, save_test_init);
        int n = atomic_fetch_add(&g_save_writes, 1) + 1;
        { uint64_t z = 0; atomic_compare_exchange_strong(&g_mnt[txn].first_write_ns, &z, clock_gettime_nsec_np(CLOCK_MONOTONIC)); }
        if (g_save_kill_n && n == g_save_kill_n) { LOG("DM_TEST_KILL_AT: save write #%d, calling _exit (simulates being killed mid-write)", n); _exit(9); }
        if (g_save_fail_n && n == g_save_fail_n) { LOG("DM_TEST_FS_FAIL: save write #%d returns failure errno=%d", n, g_save_fail_e); errno = g_save_fail_e; save_poison_txn(txn, g_save_fail_e); return err_res("pwrite (injected)", "fd"); }
    }
    while (put < sz) {
        ssize_t r = pwrite((int)h, (const uint8_t *)buf + put, sz - put, off + put);
        if (r < 0) { if (errno == EINTR) continue; if (txn >= 0) save_poison_txn(txn, errno); return err_res("pwrite", "fd"); }
        if (r == 0) { errno = ENOSPC; if (txn >= 0) save_poison_txn(txn, ENOSPC); return err_res("pwrite (wrote 0 bytes)", "fd"); }   // This used to loop forever here
        put += r;
    }
    return RES_OK;
}
HLE_FORCE("_ZN2nn2fs11GetFileSizeEPlNS0_10FileHandleE", "fsp-srv → fstat(2)", Result, h_fs_GetFileSize, int64_t *out, uint64_t h) { dm_thread_service_request();
    SDK_HANDLE(h, "_ZN2nn2fs11GetFileSizeEPlNS0_10FileHandleE", Result (*)(int64_t *, uint64_t), RES_FAIL, out, h);
    h = FH_IN(h);
    if (!h) return RES_FAIL;
    if (IMG_H(h)) { *out = (int64_t)g_mnt[IMG_M(h)].img->e[IMG_K(h)].b; return RES_OK; }
    if (VF_H(h)) {
        vf_pair_t *p = NULL; int is_arh = 0;
        if (!vf_handle_pin(h, &p, &is_arh)) return RES_FAIL;
        *out = (int64_t)(is_arh ? p->idx_size : p->ard_size);
        vf_pair_unref(p);
        return RES_OK;
    }
    struct stat st; if (fstat((int)h, &st)) return err_res("fstat", "fd");
    *out = st.st_size; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs11SetFileSizeENS0_10FileHandleEl", "fsp-srv → ftruncate(2)", Result, h_fs_SetFileSize, uint64_t h, int64_t sz) { dm_thread_service_request();
    SDK_HANDLE(h, "_ZN2nn2fs11SetFileSizeENS0_10FileHandleEl", Result (*)(uint64_t, int64_t), RES_FAIL, h, sz);
    h = FH_IN(h);
    if (!h || IMG_H(h) || VF_H(h)) return RES_FAIL;
    pthread_rwlock_t *txn_guard __attribute__((cleanup(txn_unlock))) = NULL;
    int stale = 0, txn = txn_write_enter((int)h & 0xffff, "SetFileSize", &txn_guard, &stale);
    if (stale) return RES_FAIL;
    if (!ftruncate((int)h, sz)) return RES_OK;
    if (txn >= 0) save_poison_txn(txn, errno);
    return err_res("ftruncate", "fd");
}
HLE_FORCE("_ZN2nn2fs9FlushFileENS0_10FileHandleE", "fsp-srv; host writes are already in the page cache, flushing is a no-op", Result, h_fs_FlushFile, uint64_t h) { dm_thread_service_request();
    SDK_HANDLE(h, "_ZN2nn2fs9FlushFileENS0_10FileHandleE", Result (*)(uint64_t), RES_FAIL, h);
    return RES_OK; }
HLE_FORCE("_ZN2nn2fs9CloseFileENS0_10FileHandleE", "fsp-srv → close(2)", void, h_fs_CloseFile, uint64_t h) { dm_thread_service_request();
    if (sdk_handle_known(h)) {   // forgotten first: the SDK frees the accessor, and its address may come back from the next open
        sdk_handle_forget(h);
        void (*sdk_close)(uint64_t) = sdk_handle_sym(h, "_ZN2nn2fs9CloseFileENS0_10FileHandleE");
        if (sdk_close) sdk_close(h);
        return;
    }
    h = FH_IN(h);
    if (!h || IMG_H(h)) return;   // the null handle after a failed open (see ReadFile): do not touch fd 0; an image entry holds no descriptor
    if (VF_H(h)) { vf_handle_close(h); return; }
    g_fmode[(int)h & 0xffff] = 0; atomic_store(&g_ftxn[(int)h & 0xffff], 0); atomic_store(&g_fgen[(int)h & 0xffff], 0);
    close((int)h); }
HLE_FORCE("_ZN2nn2fs15GetFileOpenModeENS0_10FileHandleE", "fsp-srv; the open mode is recorded by the host", int, h_fs_GetFileOpenMode, uint64_t h) {
    SDK_HANDLE(h, "_ZN2nn2fs15GetFileOpenModeENS0_10FileHandleE", int (*)(uint64_t), 0, h);
    h = FH_IN(h);
    if (IMG_H(h)) return MODE_READ;
    if (VF_H(h)) { vf_pair_t *p = NULL; int is_arh = 0; if (!vf_handle_pin(h, &p, &is_arh)) return 0; vf_pair_unref(p); return MODE_READ; }
    return g_fmode[(int)h & 0xffff]; }

// ---------- Path operations ----------
HLE_FORCE("_ZN2nn2fs10CreateFileEPKcl", "fsp-srv → open(O_CREAT|O_EXCL)+ftruncate", Result, h_fs_CreateFile, const char *path, int64_t sz) { dm_thread_service_request();
    SDK_PATH(path, "_ZN2nn2fs10CreateFileEPKcl", Result (*)(const char *, int64_t), path, sz);
    int mi; int64_t k; if (img_path(path, &mi, &k)) return k >= 0 ? RES_PATH_EXISTS : RES_FAIL;   // as RW_CREATE answers on a read-only folder
    HP_ACCESS(path, 1, 1); RW_CREATE();
    int fd = open(hp, O_WRONLY | O_CREAT | O_EXCL, 0644);
    if (fd < 0) return save_path_error("create", path);
    int rc = ftruncate(fd, sz); int e = errno; close(fd);
    if (!rc && set_guest_name(hp, path)) { rc = -1; e = errno; }
    if (rc) unlink(hp);
    errno = e; return rc ? save_path_error("create", path) : RES_OK;
}
HLE_FORCE("_ZN2nn2fs10DeleteFileEPKc", "fsp-srv → unlink(2)", Result, h_fs_DeleteFile, const char *path) { dm_thread_service_request();
    SDK_PATH(path, "_ZN2nn2fs10DeleteFileEPKc", Result (*)(const char *), path);
    HP_ACCESS(path, 0, 1); RW();
    if (!unlink(hp)) return RES_OK;
    // A directory is not a file to Horizon (save data keeps them in separate tables): DeleteFile finds no file there, answers PathNotFound and changes nothing. Apple's unlink(2)
    // gives EPERM for a directory (Linux EISDIR), which save_path_error would take for the host's error and so refuse the save's next commit
    int e = errno; struct stat st;
    if ((e == EPERM || e == EISDIR) && !lstat(hp, &st) && S_ISDIR(st.st_mode)) { if (g_flag.fs) LOG("fs unlink of a directory, not found as a file: %s", path); return RES_PATH_NOT_FOUND; }
    errno = e; return save_path_error("unlink", path); }
HLE_FORCE("_ZN2nn2fs15CreateDirectoryEPKc", "fsp-srv → mkdir(2)", Result, h_fs_CreateDirectory, const char *path) { dm_thread_service_request();
    SDK_PATH(path, "_ZN2nn2fs15CreateDirectoryEPKc", Result (*)(const char *), path);
    int mi; int64_t k; if (img_path(path, &mi, &k)) return k >= 0 ? RES_PATH_EXISTS : RES_FAIL;
    HP_ACCESS(path, 1, 1); RW_CREATE();
    if (mkdir(hp, 0755)) return save_path_error("mkdir", path);
    if (set_guest_name(hp, path)) { int e = errno; rmdir(hp); errno = e; return save_path_error("mkdir name", path); }
    return RES_OK; }
// Delete one directory entry: a directory with its tree, anything else (a symlink too, never followed) with unlink. lstat, not d_type: a filesystem may report DT_UNKNOWN
static int rm_entry(const char *c) {
    struct stat st; if (lstat(c, &st)) return -1;
    return S_ISDIR(st.st_mode) ? rm_tree(c) : unlink(c);
}
static int rm_tree(const char *p) {
    struct stat st; if (lstat(p, &st)) return -1;
    if (!S_ISDIR(st.st_mode)) { errno = ENOTDIR; return -1; }   // a symlink to a directory is not entered: opendir would follow it and empty its target
    DIR *d = opendir(p); if (!d) return -1;
    struct dirent *e; char c[1024]; int rc = 0;
    while ((e = dir_next(d))) {
        snprintf(c, sizeof c, "%s/%s", p, e->d_name);
        if ((rc = rm_entry(c))) break;   // keep the first failure, before readdir can clear errno
    }
    int err = errno; closedir(d);
    if (rc || err) { errno = err; return -1; }
    return rmdir(p);
}
HLE_FORCE("_ZN2nn2fs26DeleteDirectoryRecursivelyEPKc", "fsp-srv → recursive delete (only inside writable mounts)", Result, h_fs_DeleteDirRec, const char *path) { dm_thread_service_request();
    SDK_PATH(path, "_ZN2nn2fs26DeleteDirectoryRecursivelyEPKc", Result (*)(const char *), path);
    HP_ACCESS(path, 0, 1); RW(); return rm_tree(hp) ? save_path_error("rmtree", path) : RES_OK;
}
// empty a directory and keep the directory itself (13 Sentinels)
HLE_FORCE("_ZN2nn2fs25CleanDirectoryRecursivelyEPKc", "fsp-srv → recursively deletes the directory's contents and keeps the directory (only inside writable mounts)", Result, h_fs_CleanDirRec, const char *path) { dm_thread_service_request();
    SDK_PATH(path, "_ZN2nn2fs25CleanDirectoryRecursivelyEPKc", Result (*)(const char *), path);
    HP_ACCESS(path, 0, 1); RW();
    DIR *d = opendir(hp); if (!d) return save_path_error("cleandir", path);
    struct dirent *e; char c[1024]; int rc = 0;
    while ((e = dir_next(d))) {
        snprintf(c, sizeof c, "%s/%s", hp, e->d_name);
        if ((rc = rm_entry(c))) break;
    }
    int err = errno; closedir(d);
    if (rc || err) { errno = err; return save_path_error("cleandir", path); }
    return RES_OK;
}
// file data cache (a global read cache in the fs process): the host reads through the page cache and leaves the buffer unused
HLE_FORCE("_ZN2nn2fs25EnableGlobalFileDataCacheEPvm", "fsp-srv global read cache; unused by the host", void, h_fs_EnableGlobalCache, void *buf, size_t sz) { (void)buf; (void)sz; }
// the same cache for one file (SDK 11, Big Brain Academy: Brain vs. Brain; the game does not read the result)
HLE_FORCE("_ZN2nn2fs29EnableIndividualFileDataCacheEPKcPvm", "fsp-srv read cache for one file; unused by the host", Result, h_fs_EnableFileCache, const char *path, void *buf, size_t sz) {
    (void)path; (void)buf; (void)sz; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs30DisableIndividualFileDataCacheEPKc", "fsp-srv read cache for one file; unused by the host", void, h_fs_DisableFileCache, const char *path) { (void)path; }
HLE_FORCE("_ZN2nn2fs26DisableGlobalFileDataCacheEv", "fsp-srv global read cache; unused by the host (DRAGON QUEST XI S's nninitStartup turns it off again after its start-up thread)", void, h_fs_DisableGlobalCache, void) {}
// SDK 11 (Metroid Dread): delete an empty directory
HLE_FORCE("_ZN2nn2fs15DeleteDirectoryEPKc", "fsp-srv → rmdir(2) (the directory must be empty)", Result, h_fs_DeleteDir, const char *path) { dm_thread_service_request();
    SDK_PATH(path, "_ZN2nn2fs15DeleteDirectoryEPKc", Result (*)(const char *), path);
    HP_ACCESS(path, 0, 1); RW(); return rmdir(hp) ? save_path_error("rmdir", path) : RES_OK;
}
static Result rename_entry(const char *from, const char *to) {
    HP_ACCESS(from, 0, 1); RW(); char hp2[1024];
    if (!host_path_ex(to, hp2, sizeof hp2, NULL, 1)) return save_path_error("rename path", to);
    if (!access(hp2, F_OK)) return RES_PATH_EXISTS;
    if (errno != ENOENT && errno != ENOTDIR) return save_path_error("rename probe", to);
    if (rename(hp, hp2)) return save_path_error("rename", from);
    if (dm_fs_test_fail("guestname") || set_guest_name(hp2, to)) { int e = errno ? errno : EIO;
        if (dm_fs_test_fail("renameback") || rename(hp2, hp)) {   // the rollback fails too: the file stays at the new path with wrong guest-name metadata, whatever the first error was; do not exit -- inside a transactional save, its commit is refused (committed version unchanged; recloning restores it). rename_any keeps both paths on one mount
            int re = errno, saved = save_poison_path(from, e);
            LOG("[RED] fs rename: writing the name metadata failed and so did the rollback errno=%d: %s stays at the new path%s", re, hp2, saved ? ", the save's commit will be refused" : "");
        }
        errno = e; return save_path_error("rename name", from); }
    return RES_OK;
}
// Horizon's RenameFile and RenameDirectory find each path's file system by its mount name and refuse two before touching either (the two accessors must be one, ResultRenameToOtherFileSystem):
// so a rename never reaches a read-only mount from a writable one, and account and device saves, one folder on the host, are two mounts here as there. On one mount, the SDK's mount is the SDK's
static Result rename_any(const char *from, const char *to, const char *sym) {
    char a[0x30], b[0x30];
    if (path_mount_name(from, a, sizeof a) && path_mount_name(to, b, sizeof b) && strcmp(a, b)) { LOG("fs rename %s → %s: two mounts, refused", from, to); return RES_RENAME_OTHER_FS; }
    Result (*sdk_rename)(const char *, const char *) = sdk_path_call(from, sym);
    return sdk_rename ? sdk_rename(from, to) : rename_entry(from, to);
}
HLE_FORCE("_ZN2nn2fs10RenameFileEPKcS2_", "fsp-srv → rename(2)", Result, h_fs_RenameFile, const char *from, const char *to) { dm_thread_service_request(); return rename_any(from, to, "_ZN2nn2fs10RenameFileEPKcS2_"); }
// The Great Ace Attorney Chronicles (SDK 10) imports it; a directory carries its guest name the same way as a file
HLE_FORCE("_ZN2nn2fs15RenameDirectoryEPKcS2_", "fsp-srv → rename(2) of a directory", Result, h_fs_RenameDir, const char *from, const char *to) { dm_thread_service_request(); return rename_any(from, to, "_ZN2nn2fs15RenameDirectoryEPKcS2_"); }
HLE_FORCE("_ZN2nn2fs12GetEntryTypeEPNS0_18DirectoryEntryTypeEPKc", "fsp-srv → stat(2)", Result, h_fs_GetEntryType, int32_t *out, const char *path) { dm_thread_service_request();
    SDK_PATH(path, "_ZN2nn2fs12GetEntryTypeEPNS0_18DirectoryEntryTypeEPKc", Result (*)(int32_t *, const char *), out, path);
    int mi; int64_t k;
    if (img_path(path, &mi, &k)) { if (k < 0) return err_res("stat", path); *out = g_mnt[mi].img->e[k].type ? ENT_FILE : ENT_DIR; return RES_OK; }
    HP(path); struct stat st;
    if (stat(hp, &st)) return err_res("stat", hp);
    *out = S_ISDIR(st.st_mode) ? ENT_DIR : ENT_FILE; return RES_OK;
}

// ---------- Directories ----------
typedef struct {
    DIR *d; char path[1024];
    const romfs_img *img; uint64_t img_first, img_count, img_pos;
    DirectoryEntry *snap; int64_t nsnap, psnap;
    const char **snap_sorted;
    int mode;
} dirh_t;
static int cstr_ptr_cmp(const void *a, const void *b) {
    return strcmp(*(const char *const *)a, *(const char *const *)b);
}
static int snap_has_name(const dirh_t *h, const char *s, size_t len) {
    if (!h->snap_sorted) return 0;
    size_t lo = 0, hi = (size_t)h->nsnap;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        const char *m = h->snap_sorted[mid];
        int c = strncmp(m, s, len);
        if (!c) c = (m[len] != '\0');
        if (!c) return 1;
        if (c < 0) lo = mid + 1; else hi = mid;
    }
    return 0;
}
static int img_dir_has_name(const romfs_img *m, uint64_t first, uint64_t count, const char *name) {
    size_t len = strlen(name);
    uint64_t lo = first, hi = first + count;
    while (lo < hi) {
        uint64_t mid = lo + (hi - lo) / 2;
        const img_ent *x = &m->e[mid];
        int c = memcmp(m->names + x->name, name, x->nlen < len ? x->nlen : len);
        if (!c) c = (x->nlen > len) - (x->nlen < len);
        if (!c) return 1;
        if (c < 0) lo = mid + 1; else hi = mid;
    }
    return 0;
}
typedef struct { const char *name; size_t at; } name_at;
static int name_at_cmp(const void *a, const void *b) {
    const name_at *x = a, *y = b; int c = strcmp(x->name, y->name);
    return c ? c : (x->at > y->at) - (x->at < y->at);
}
// The first of each name in names[0..n), in the order they came (overlay folders, then the base); returns how many are left. One sort: a scan of the names so far
// for each name was quadratic, 722 million comparisons and 3.6 s of OpenDirectory under the path lock for a folder of 38,000 entries (synthetic; Engage's voice bank folders are this size), with DM_ROMFS_OVERLAY set
static size_t names_first(char (*names)[0x301], size_t n) {
    name_at *by = malloc((n ? n : 1) * sizeof *by); uint8_t *again = calloc(n ? n : 1, 1);
    if (!by || !again) die("rom overlay directory snapshot allocation failed");
    for (size_t i = 0; i < n; i++) by[i] = (name_at){names[i], i};
    qsort(by, n, sizeof *by, name_at_cmp);
    for (size_t k = 1; k < n; k++) if (!strcmp(by[k].name, by[k - 1].name)) again[by[k].at] = 1;
    size_t m = 0;
    for (size_t i = 0; i < n; i++) if (!again[i]) { if (m != i) memcpy(names[m], names[i], sizeof names[0]); m++; }
    free(again); free(by);
    return m;
}
// 0, or -1 with errno set when a folder of the overlay cannot be read: nothing is kept. rest is already forward-slash and parent-normalized.
// For an image base, only the physical overlay layers are materialized into h->snap; the sorted image child run is attached to h->img and streamed without copying or per-child lookups.
static int dir_snapshot(dirh_t *h, const mount_t *m, const char *rest) {
    char *roots = strdup(m->overlay);
    size_t cap = 64; char (*names)[0x301] = malloc(cap * sizeof *names);
    const char **all = calloc(65, sizeof *all);
    char *parent = malloc(1024), *guest = malloc(0x301), *rel = malloc(2048), *resolved = malloc(1024);
    if (!roots || !names || !all || !parent || !guest || !rel || !resolved) die("rom overlay directory snapshot allocation failed");
    size_t nn = 0; int nr = 0, err = 0;
    if (!m->img) all[nr++] = m->dir;
    char *save = NULL;
    for (char *root = strtok_r(roots, ":", &save); root && nr < 65; root = strtok_r(NULL, ":", &save)) all[nr++] = root;
    for (int ri = nr - 1; ri >= 0; ri--) {
        if (!root_path(all[ri], rest, parent, 1024)) continue;
        DIR *x = opendir(parent); if (!x) continue;
        struct dirent *e;
        while ((e = dir_next(x))) {
            if (!guest_name(parent, e->d_name, guest, 0x301)) continue;
            if (nn == cap && !(names = realloc(names, (cap *= 2) * sizeof *names))) die("rom overlay directory snapshot allocation failed");
            strlcpy(names[nn++], guest, sizeof names[0]);
        }
        err = errno; closedir(x);
        if (err) goto done;
    }
    if (nn) {
        nn = names_first(names, nn);
        h->snap = calloc(nn, sizeof *h->snap); h->nsnap = (int64_t)nn;
        if (!h->snap) die("rom overlay directory snapshot allocation failed");
        for (size_t j = 0; j < nn; j++) {
            strlcpy(h->snap[j].name, names[j], sizeof h->snap[j].name);
            snprintf(rel, 2048, "%s/%s", rest, names[j]);
            struct stat st;
            if (rom_overlay_path(m, rel, resolved, 1024) && !stat(resolved, &st)) {
                h->snap[j].type = S_ISDIR(st.st_mode) ? ENT_DIR : ENT_FILE;
                h->snap[j].size = S_ISDIR(st.st_mode) ? 0 : st.st_size;
            }
        }
    }
    if (m->img) {
        int64_t dk = img_find(m->img, rest);
        if (dk >= 0 && !m->img->e[dk].type) {
            h->img = m->img; h->img_first = m->img->e[dk].a; h->img_count = m->img->e[dk].b; h->img_pos = 0;
            if (nn) {
                h->snap_sorted = malloc(nn * sizeof *h->snap_sorted);
                if (!h->snap_sorted) die("rom overlay directory snapshot allocation failed");
                for (size_t j = 0; j < nn; j++) h->snap_sorted[j] = h->snap[j].name;
                qsort(h->snap_sorted, nn, sizeof *h->snap_sorted, cstr_ptr_cmp);
            }
        }
    }
done:
    free(resolved); free(rel); free(guest); free(parent); free(all); free(names); free(roots);
    errno = err; return err ? -1 : 0;
}
HLE_FORCE("_ZN2nn2fs13OpenDirectoryEPNS0_15DirectoryHandleEPKci", "fsp-srv → opendir(3)", Result, h_fs_OpenDirectory, uint64_t *out, const char *path, int mode) { dm_thread_service_request();
    if (!path) { errno = EINVAL; return RES_FAIL; }
    Result (*sdk_open)(uint64_t *, const char *, int) = sdk_path_call(path, "_ZN2nn2fs13OpenDirectoryEPNS0_15DirectoryHandleEPKci");
    if (sdk_open) return sdk_opened(sdk_open(out, path, mode), out, "_ZN2nn2fs14CloseDirectoryENS0_15DirectoryHandleE");
    char fwd[1024], normed[1024], norm_path[1024];
    const char *p = fwd_slashes(path, fwd, sizeof fwd), *c = strchr(p, ':'), *rest = NULL, *open_path = p;
    if (c) {
        rest = normalize_rest(c + 1, normed, sizeof normed);
        if (!rest) return err_res("opendir", path);
        if (rest != c + 1) {
            if (snprintf(norm_path, sizeof norm_path, "%.*s:%s", (int)(c - p), p, rest) >= (int)sizeof norm_path) {
                errno = ENAMETOOLONG; return err_res("opendir", path);
            }
            open_path = norm_path;
        }
    }
    int mi; int64_t k;
    if (img_path(open_path, &mi, &k)) {   // an image directory: its children are one immutable run in the image index, streamed by cursor without allocating a snapshot
        if (k >= 0 && g_mnt[mi].img->e[k].type) errno = ENOTDIR, k = -1;
        if (k < 0) return err_res("opendir", path);
        const romfs_img *m = g_mnt[mi].img; const img_ent *x = &m->e[k];
        dirh_t *h = calloc(1, sizeof *h);
        if (!h) return err_res("directory allocation", path);
        h->img = m; h->img_first = x->a; h->img_count = x->b; h->mode = mode; strlcpy(h->path, open_path, sizeof h->path);
        *out = (uint64_t)h; return RES_OK;
    }
    HP(open_path); DIR *d = opendir(hp);
    if (!d) return err_res("opendir", hp);
    dirh_t *h = calloc(1, sizeof *h);
    if (!h) { int e = errno; closedir(d); errno = e; return err_res("directory allocation", hp); }
    h->d = d; strlcpy(h->path, hp, sizeof h->path); h->mode = mode;
    if (c) for (int i = 0; i < g_nmnt; i++) if (g_mnt[i].overlay[0] && mnt_is(&g_mnt[i], p, (size_t)(c - p))) {
        if (dir_snapshot(h, &g_mnt[i], rest)) { int err = errno; closedir(d); free(h); errno = err; return err_res("opendir", hp); }
        closedir(d); h->d = NULL;
        break;
    }
    *out = (uint64_t)h; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs13ReadDirectoryEPlPNS0_14DirectoryEntryENS0_15DirectoryHandleEl", "fsp-srv → readdir(3)", Result, h_fs_ReadDirectory, int64_t *count, DirectoryEntry *ents, uint64_t hh, int64_t max) { dm_thread_service_request();
    SDK_HANDLE(hh, "_ZN2nn2fs13ReadDirectoryEPlPNS0_14DirectoryEntryENS0_15DirectoryHandleEl", Result (*)(int64_t *, DirectoryEntry *, uint64_t, int64_t), RES_FAIL, count, ents, hh, max);
    if (!hh) { *count = 0; return RES_FAIL; }
    PATH_LOCK(); dirh_t *h = (dirh_t *)hh; int64_t n = 0; struct dirent *e;
    if (!h->d) {
        while (n < max && h->psnap < h->nsnap) {
            DirectoryEntry *src = &h->snap[h->psnap++];
            if (!(h->mode & (src->type == ENT_DIR ? DIRMODE_DIR : DIRMODE_FILE))) continue;
            ents[n++] = *src;
        }
        while (n < max && h->img && h->img_pos < h->img_count) {
            const img_ent *c = &h->img->e[h->img_first + h->img_pos++];
            if (!(h->mode & (c->type ? DIRMODE_FILE : DIRMODE_DIR))) continue;
            size_t l = c->nlen < sizeof ents[0].name ? c->nlen : sizeof ents[0].name - 1;
            if (snap_has_name(h, h->img->names + c->name, l)) continue;
            DirectoryEntry *o = &ents[n++]; memset(o, 0, sizeof *o);
            memcpy(o->name, h->img->names + c->name, l);
            o->type = c->type ? ENT_FILE : ENT_DIR; o->size = c->type ? (int64_t)c->b : 0;
        }
        *count = n; return RES_OK;
    }
    int dfd = dirfd(h->d);
    while (n < max) {
        if (!(e = dir_next(h->d))) { if (errno) { *count = n; return err_res("readdir", h->path); } break; }
        // a directory's type comes from d_type without stat; files need a size, taken with fstatat relative to the directory fd (following links, like the old stat)
        struct stat st; int isdir;
        if (e->d_type == DT_DIR) isdir = 1;
        else { if (fstatat(dfd, e->d_name, &st, 0)) continue; isdir = S_ISDIR(st.st_mode); }
        if (!(h->mode & (isdir ? DIRMODE_DIR : DIRMODE_FILE))) continue;
        DirectoryEntry *o = &ents[n++]; memset(o, 0, sizeof *o);
        if (!guest_name(h->path, e->d_name, o->name, sizeof o->name)) { char c[1280]; snprintf(c, sizeof c, "%s/%s", h->path, e->d_name); *count = n - 1; return err_res("directory name", c); }
        o->type = isdir ? ENT_DIR : ENT_FILE; o->size = isdir ? 0 : st.st_size;
    }
    *count = n; return RES_OK;
}
HLE_FORCE("_ZN2nn2fs14CloseDirectoryENS0_15DirectoryHandleE", "fsp-srv → closedir(3)", void, h_fs_CloseDirectory, uint64_t hh) { dm_thread_service_request();
    if (sdk_handle_known(hh)) {   // forgotten first, as in CloseFile
        sdk_handle_forget(hh);
        void (*sdk_close)(uint64_t) = sdk_handle_sym(hh, "_ZN2nn2fs14CloseDirectoryENS0_15DirectoryHandleE");
        if (sdk_close) sdk_close(hh);
        return;
    }
    if (!hh) return;   // the game also closes after a failed open (handle 0): nothing to do in the original either
    dirh_t *h = (dirh_t *)hh; if (h->d) closedir(h->d); free(h->snap_sorted); free(h->snap); free(h);
}

// ---------- Overloads from newer SDKs (SDK 16: MountRom without a cache, ReadFile without the bytes-read output / with read options, directory entry count) ----------
HLE_FORCE("_ZN2nn2fs8MountRomEPKc", "fsp-srv; rom → host RomFS directory (overload without the cache arguments)", Result, h_fs_MountRom1, const char *name) { return h_fs_MountRom(name, NULL, 0); }
// MountRom and QueryMountRomCacheSize with an int after the first argument, the index of a program of the application (fsp-srv OpenDataStorageWithProgramIndex, HOS 7.0.0+;
// first hooked for Metroid Prime 4: Beyond on SDK 19, also used by SDK 17.5.3 ROMANCE OF THE THREE KINGDOMS 8 REMAKE program 1 mounting program 0 as "rom0"): any program can
// mount another's RomFS. Single-program NUPs (Switch 2 Editions, scripts/pack_nup.py) place the other programs' images as <index>.img in DM_ROMFS_PROGRAMS (default romfs_programs
// beside DM_ROMFS). Multi-program apps carry every program's RomFS in DM_PROGRAMS (programs.tsv on Mac and iOS), so a sibling index resolves directly to its DM_ROMFS without
// duplicating multi-GB images. The current program's index uses DM_ROMFS directly. For other indices, keep the fallback for builds with only this program's image and always log red.
static int program_romfs(int idx, char *out, size_t n) {
    if (idx < 0) return 0;
    char b[1024], dir[1100]; const char *e = getenv("DM_ROMFS_PROGRAMS");
    if (e && *e) snprintf(dir, sizeof dir, "%s", e);
    else {
        const char *rom = envdir("DM_ROMFS", "romfs", b, sizeof b); int k = (int)strlen(rom);
        while (k > 1 && rom[k - 1] == '/') k--;
        while (k > 0 && rom[k - 1] != '/') k--;
        snprintf(dir, sizeof dir, "%.*sromfs_programs", k, rom);
    }
    struct stat st;
    if (snprintf(out, n, "%s/%d.img", dir, idx) < (int)n && !stat(out, &st) && S_ISREG(st.st_mode)) return 1;
    if (dm_programs_lookup(idx, "DM_ROMFS", out, n) && !stat(out, &st) && (S_ISREG(st.st_mode) || S_ISDIR(st.st_mode))) return 1;
    return 0;
}
HLE_FORCE("_ZN2nn2fs8MountRomEPKciPvm", "fsp-srv; rom of the program with this index → its RomFS (romfs_programs/<index>.img or DM_PROGRAMS), else this program's", Result, h_fs_MountRomIdx, const char *name, int idx, void *cache, size_t sz) {
    if (idx == (int)(DM_GAME_PROGRAM_ID & 0xfff)) return h_fs_MountRom(name, cache, sz);
    char img[1200];
    if (program_romfs(idx, img, sizeof img)) { dm_thread_service_request(); return mount(name, img, 1); }   // mount_ex logs it
    LOG("[RED] fs::MountRom(%s, program index %d): no RomFS of program %d (romfs_programs/%d.img or DM_PROGRAMS): this program's own", name, idx, idx, idx);
    return h_fs_MountRom(name, cache, sz);
}
HLE_FORCE("_ZN2nn2fs22QueryMountRomCacheSizeEPmi", "fsp-srv; the cache gets only the minimum size (overload with a program index)", Result, h_fs_QueryRomCacheIdx, size_t *out, int idx) { (void)idx; return h_fs_QueryRomCache(out); }
// ReadFile without the bytes-read output: the read must be complete; a short read (past the end of file) is returned as a failure
HLE_FORCE("_ZN2nn2fs8ReadFileENS0_10FileHandleElPvm", "fsp-srv → pread(2), must read in full", Result, h_fs_ReadFileExact, uint64_t h, int64_t off, void *buf, size_t sz) {
    size_t got = 0; Result r = h_fs_ReadFile(&got, h, off, buf, sz);
    if (r != RES_OK) return r;
    if (got != sz) { LOG("fs ReadFile short read: fd %d offset %lld wanted %zu got %zu", (int)FH_IN(h), (long long)off, sz, got); return RES_FAIL; }
    return RES_OK;
}
HLE_FORCE("_ZN2nn2fs8ReadFileEPmNS0_10FileHandleElPvmRKNS0_10ReadOptionE", "fsp-srv → pread(2) (overload with read options, which the host ignores)", Result, h_fs_ReadFileOpt,
          size_t *out, uint64_t h, int64_t off, void *buf, size_t sz, const void *opt) { (void)opt; return h_fs_ReadFile(out, h, off, buf, sz); }
// With read options and no bytes-read output: must read in full, like h_fs_ReadFileExact. Unhooked, the SDK's own reads the host's handle as a FileAccessor* (SD GUNDAM G GENERATION CROSS RAYS)
HLE_FORCE("_ZN2nn2fs8ReadFileENS0_10FileHandleElPvmRKNS0_10ReadOptionE", "fsp-srv → pread(2), must read in full (overload with read options, which the host ignores)", Result, h_fs_ReadFileExactOpt,
          uint64_t h, int64_t off, void *buf, size_t sz, const void *opt) { (void)opt; return h_fs_ReadFileExact(h, off, buf, sz); }
HLE_FORCE("_ZN2nn2fs22GetDirectoryEntryCountEPlNS0_15DirectoryHandleE", "fsp-srv; directory entry count (filtered by the mode given at open, read position untouched)", Result, h_fs_DirCount, int64_t *out, uint64_t hh) { dm_thread_service_request();
    SDK_HANDLE(hh, "_ZN2nn2fs22GetDirectoryEntryCountEPlNS0_15DirectoryHandleE", Result (*)(int64_t *, uint64_t), RES_FAIL, out, hh);
    PATH_LOCK(); dirh_t *h = (dirh_t *)hh; int64_t n = 0;
    if (!h->d) {
        int want = h->mode & (DIRMODE_DIR | DIRMODE_FILE);
        if (want) {
            for (int64_t i = 0; i < h->nsnap; i++)
                if (want & (h->snap[i].type == ENT_DIR ? DIRMODE_DIR : DIRMODE_FILE)) n++;
            if (h->img) {
                if (want == (DIRMODE_DIR | DIRMODE_FILE)) {
                    int64_t dup = 0;
                    for (int64_t i = 0; i < h->nsnap; i++)
                        dup += img_dir_has_name(h->img, h->img_first, h->img_count, h->snap[i].name);
                    n += (int64_t)h->img_count - dup;
                } else {
                    for (uint64_t i = 0; i < h->img_count; i++) {
                        const img_ent *c = &h->img->e[h->img_first + i];
                        if (!(want & (c->type ? DIRMODE_FILE : DIRMODE_DIR))) continue;
                        size_t l = c->nlen < sizeof((DirectoryEntry *)0)->name ? c->nlen : sizeof((DirectoryEntry *)0)->name - 1;
                        if (snap_has_name(h, h->img->names + c->name, l)) continue;
                        n++;
                    }
                }
            }
        }
        *out = n; return RES_OK;
    }
    DIR *d = opendir(h->path); if (!d) return err_res("opendir", h->path);
    struct dirent *e;
    while ((e = dir_next(d))) {
        char c[1280]; snprintf(c, sizeof c, "%s/%s", h->path, e->d_name);
        struct stat st; if (stat(c, &st)) continue;
        if (h->mode & (S_ISDIR(st.st_mode) ? DIRMODE_DIR : DIRMODE_FILE)) n++;
    }
    int err = errno; closedir(d);
    if (err) { errno = err; return err_res("readdir", h->path); }
    *out = n; return RES_OK;
}
// File system access log and thread priority: on the real device both ask fsp-srv (the access log switch lives in the service); the host has no access log and priority does not affect pread
HLE_FORCE("_ZN2nn2fs26SetPriorityOnCurrentThreadENS0_8PriorityE", "fsp-srv; file read priority, ignored by the host", void, h_fs_SetPrio, int prio) { (void)prio; }
HLE_FORCE("_ZN2nn2fs6detail18IsEnabledAccessLogEj", "fsp-srv; access log always off (returns bool)", unsigned, h_fs_AccessLogMask, unsigned mask) { (void)mask; return 0; }
HLE_FORCE("_ZN2nn2fs6detail18IsEnabledAccessLogEv", "fsp-srv; access log always off (returns bool)", unsigned, h_fs_AccessLog, void) { return 0; }
