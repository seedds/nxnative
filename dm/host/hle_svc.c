// Horizon kernel system calls (triggered by the SDK runtime once the SDK is loaded). Only what the P1 boot chain needs is implemented: memory layout + heap + query + debug output + timing.
// Register convention: inputs w1.. / outputs w0=Result, x1=value (GetInfo / SetHeapSize), consistent with the public Horizon ABI.
#include "dm.h"
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <unistd.h>
#include <sched.h>
#include <time.h>
#include <stdatomic.h>
#include <mach/mach.h>
#include <mach/vm_param.h>
#include <TargetConditionals.h>
#include <CoreFoundation/CoreFoundation.h>   // the volume's free space with what the system can purge (guest_file_free_important)
#if TARGET_OS_IPHONE
#include <os/proc.h>   // os_proc_available_memory
#endif
__attribute__((weak)) void dm_session_events_end_crash_exit(int exit_code) { (void)exit_code; }   // session_events.c provides the strong definition (standalone tests include hle_svc.c alone)
// hle_lifecycle.c's graceful exit; a fixture that includes this file alone still ends the process cleanly on svcExitProcess
__attribute__((weak)) void dm_host_shutdown(const char *why) { (void)why; _exit(0); }

#define SWITCH_ALIAS  DM_SWITCH_ALIAS    // a Switch's alias region: 64 GB
#define SWITCH2_ALIAS DM_SWITCH2_ALIAS   // a Switch 2's alias region on Mac: 128 GB
// Reserve one whole block of guest address space, partitioned the Horizon way (address values are the real addresses returned by the host's mmap).
// It only takes address space, not memory.
// Size 5 GB: the game needs the first 1 GB (alias region, stacks) + one whole heap block (application memory pool of 3285 MiB, see APP_POOL below),
// about 4.2 GB in total; on iOS without the "extended virtual addressing" entitlement a single reservation can be at most 6 GB
// (read on a real device: 6 GB succeeds, 7 GB fails), so it cannot be made any wider --
// with an 8 GB reservation, builds from developer accounts that cannot sign that entitlement (free accounts) would exit at this step.
#define RESERVE DM_GAME_MEM_RESERVE   // SMBW: the heap needs only 1.47 GB, so the block stays at 5 GB (the total proven on a real device; a single 6 GB block can be reserved, but Metal etc. still need address space)
static uint8_t *g_as;              // ASLR region base = the whole block
static size_t g_reserve;           // its size: RESERVE less the profile's stack and alias regions plus the ones in use (mem_init_once)
static uint8_t *g_heap; static _Atomic size_t g_heap_cur; static size_t g_heap_cap;
static _Atomic size_t g_heap_seen; // the largest heap opened so far: with the guest in files, SetHeapSize zeroes a heap that grows back below it
// The address range lies entirely within the currently opened (readable and writable) part of the guest heap: such reads need no kernel trap to check, memcpy directly (used where guest memory is read every tick, such as diag.c tk_rd)
int dm_guest_heap_readable(uint64_t a, size_t n) { uint64_t b = (uint64_t)(uintptr_t)g_heap; size_t cur = g_heap_cur; return g_heap && a >= b && n <= cur && a - b <= cur - n; }
// The opened heap span for callers that address guest memory by region (hle_cheats.c region 1, like dmnt's heap extents): the
// reservation's base (guest address) and the length the game has actually opened with SetHeapSize right now, which grows and
// shrinks with it; both 0 until the game's first SetHeapSize. There is no lock: the caller uses the pair only to bounds-check and
// restarts the check on each access, so a concurrent resize can at worst give it an answer about the span a moment ago
void dm_guest_heap_range(uint64_t *base, size_t *open_len) {
    if (base) *base = (uint64_t)(uintptr_t)g_heap;
    if (open_len) *open_len = g_heap ? atomic_load(&g_heap_cur) : 0;
}
static uint8_t *g_alias; static size_t g_alias_cap;
static _Atomic uint64_t *g_alias_bits;   // alias region page bitmap (alias_pages)
static uint64_t *g_alias_exposed;   // one bit per host page ever opened; protected by g_map_lock
static uint64_t *g_alias_rel, *g_alias_aged;   // guest files: host pages of the alias region given back and not punched yet, and those of them already given back at the last sweep (g_map_lock)
static uint8_t *g_stack; static size_t g_stack_cap;
static _Atomic uint64_t g_alias_hw;   // how far into the alias region the game has mapped (its end's offset)
// The address lies in the guest address block (every guest thread stack is here: the game's own heap or the stack region); the big-stack entry (hle_bigstack.c) uses it to decide whether to switch stacks
int dm_guest_as_contains(uintptr_t a) { uintptr_t b = (uintptr_t)g_as; return g_as && a >= b && a - b < g_reserve; }

// A size switch: bytes (decimal or 0x hex), or whole K / M / G (DM_GUEST_FILE_CHUNK=1G); 0 when unset. At least min, in whole units of align
static size_t env_size(const char *name, size_t min, size_t align) {
    const char *s = getenv(name);
    if (!s || !*s) return 0;
    char *end; unsigned long long v = strtoull(s, &end, 0); int sh = 0;
    switch (*end) { case 'G': case 'g': sh = 30; end++; break; case 'M': case 'm': sh = 20; end++; break; case 'K': case 'k': sh = 10; end++; break; default: break; }
    if (*end || v > (~0ull >> sh) || (v << sh) < min || ((v << sh) & (align - 1)))
        die("%s=%s: at least %zu MB, in whole %zu KB units (bytes, or whole K / M / G)", name, s, min >> 20, align >> 10);
    return (size_t)(v << sh);
}
// The guest's memory in files (DM_GUEST_FILE): sparse files, unlinked at once, mapped shared over the reservation at the same addresses. File pages do not count in phys_footprint, the figure iOS
// ends an app at, which otherwise charges every page the game has touched; they take the same memory while they stay in it, and the kernel can write them to the files when it needs the room, which it
// cannot do with an iPhone app's anonymous pages. A page never written reads 0, and mprotect (dirty tracking), vm_remap (virtual pools) and Metal's no-copy buffers work on them as on anonymous pages.
// The cost is disk: the files take up to what the game has touched, and the kernel writes them back as it does any file (Mario Kart World on a 16 GB Mac: 5.6 GB on disk and 8-10 GB of logical writes
// in 5.5 minutes). So a game that fits stays anonymous: on iOS the files are on when the game's memory pool and the host's margin are larger than the room to the memory limit at start (guest_file_wanted), and on the Mac,
// which can swap, only when asked. DM_GUEST_FILE=1 forces them on and 0 off.
// DM_GUEST_FILE_CHUNK=<size> sets each file's size (default 1G, at least 64M, raised to make at most GF_MAX files; one file when it is not under the block's size). The stall at the system's periodic
// flush, about every 30 s, grows with the file: threads touching the memory stalled 130-432 ms on an iPhone with one 20 GB file, and on a 16 GB M5 Mac with 1 GB touched up to 148 ms with one 20 GB
// file and 4 ms with 20 files of 1 GB. A pool across two files still gets one no-copy Metal buffer (played on iPhones with 512 MB and 1 GB files; a refused buffer stops the host, mtl_pool_add).
// Any failure leaves the guest anonymous, with a [RED] line: a file that cannot be made, unlinked, given class C on iOS (in a class that closes when the phone locks, its pages could not be read or
// written out while it is locked), sized or mapped; and a disk with less free space than DM_GUEST_FILE_MIN_FREE (default 2G; counting what the system can purge, guest_file_free_important), on the
// Mac that and 8 GB, as it can swap instead. A file is unlinked before it is sized, so one left behind holds nothing. guest_file_thread stops the game when the room left falls under the minimum later.
// What the game gives back goes PROT_NONE in the files and its blocks are punched out (guest_release, guest_file_punch; DM_GUEST_FILE_PUNCH=0 keeps them), and it reads 0 when it is opened again
// (alias_initialize, SetHeapSize)
int proc_pid_rusage(int pid, int flavor, rusage_info_t *buffer);   // libproc.h, which the iOS SDK does not have
#define GF_MAX 1024
#define GF_BSS_MAX 8
typedef struct { uint8_t *base; size_t size, chunk; int nfds; int *fds; } gf_bss_t;
static int g_gf_tab[GF_MAX];       // the g_as files, open for reading and writing
static int g_gf_n;                 // how many g_as files, or 0 for anonymous g_as. Set before mem_init returns and before guest_file_thread starts
static gf_bss_t g_gf_bss[GF_BSS_MAX];   // file-backed giant module .bss spans (loader.c map_image)
static _Atomic int g_gf_nbss;
static pthread_mutex_t g_gf_bss_mu = PTHREAD_MUTEX_INITIALIZER;
int dm_guest_file_active(void) { return g_gf_n != 0 || atomic_load_explicit(&g_gf_nbss, memory_order_acquire) != 0; }
static int g_gf_decided, g_gf_want;   // single process-wide DM_GUEST_FILE decision (shared by giant module .bss and g_as)
static size_t g_gf_chunk;          // each g_as file's size; the last one holds the rest of the block
static size_t g_gf_chunk_pref;     // DM_GUEST_FILE_CHUNK (default 1G)
static uint64_t g_gf_min_free;     // DM_GUEST_FILE_MIN_FREE in bytes: the free space on the files' disk, less what the dirty pages may still take, under which the game is stopped; 0 = never
static int g_gf_punch = 1;         // DM_GUEST_FILE_PUNCH=0: what the game gives back keeps its disk blocks (only PROT_NONE), as before
static _Atomic uint64_t g_gf_punched;   // bytes given back as holes (guest_file_punch)

// Give the files' blocks under [lo, hi) (whole host pages, inside the block) back to the disk with F_PUNCHHOLE. Over a mapped range it also drops the pages, written out or still dirty, and they read 0
// again (measured on the Mac: a 64 MB shared mapping, half written out: blocks 32 MB → 16 MB after punching a written and a dirty quarter, both read 0, and a later msync writes nothing for them). A
// wired page (mlock, as under a Metal no-copy buffer the GPU still holds) keeps its bytes and is written back later, so the caller still zeroes the range when it is opened again (guest_zero, which
// leaves a page that reads 0 untouched). Without it a range the game unmaps keeps its blocks until the end, and a range mapped elsewhere takes new ones: on the iPad the files held 6.6 GB with
// 2.5 GB of the alias region mapped, mapped up to +3.8 GB
static void guest_file_punch(uintptr_t lo, uintptr_t hi) {
    while (lo < hi) {
        size_t off = lo - (uintptr_t)g_as, k = off / g_gf_chunk, in = off - k * g_gf_chunk, fsz = (int)k == g_gf_n - 1 ? g_reserve - k * g_gf_chunk : g_gf_chunk;
        size_t len = hi - lo < fsz - in ? hi - lo : fsz - in;
        fpunchhole_t ph = {0}; ph.fp_offset = (off_t)in; ph.fp_length = (off_t)len;
        if (!fcntl(g_gf_tab[k], F_PUNCHHOLE, &ph)) atomic_fetch_add(&g_gf_punched, len);
        else { static _Atomic int nred; if (atomic_fetch_add(&nred, 1) < 4) LOG("[RED] [mem] guest file: F_PUNCHHOLE file %zu +%#zx+%#zx failed (errno %d): the range keeps its disk blocks", k, in, len, errno); }
        lo += len;
    }
}
// What the dirty pages of the files may still take on disk: the bytes of the block's resident pages that are modified (mincore), each counted whole, though one written out before and
// dirtied again takes no new block (SEEK_DATA cannot tell them apart: once a file has dirty mapped pages, APFS reports all of it as data). On the Mac the kernel writes nothing back unless
// it needs the room (0 GB allocated after 30 minutes of Zelda), so there this is what the files hold in effect; the iPad wrote 4 GB out within 10 s of the game touching them.
// Monolithic mincore() over a 1 GiB guest-file chunk holds XNU's per-object lock across the whole chunk (~20 ms/GB on M4/M5, stalling concurrent page faults in that file for ~19 ms on Mac
// and longer on iPad). We therefore skip mincore() whenever free disk space clears min_free + a sound O(1) upper bound + 2 GiB, and scan in 16 MiB slices yielding between slices whenever
// mincore() is required (~0.03-0.06 ms max fault stall, with no multi-MB vec heap allocation). -1 when mincore fails
#define GF_MINCORE_SLICE_BYTES (16u << 20)
static uint64_t guest_file_opened_bytes(size_t pg) {
    uint64_t total = 0;
    if (g_gf_n) {
        size_t np = g_reserve / pg;
        struct { uint8_t *a; size_t n; } r[3] = {
            {g_as, (size_t)(g_heap - g_as) + atomic_load_explicit(&g_heap_seen, memory_order_relaxed)},
            {g_stack, g_stack_cap},
            {g_alias, (size_t)atomic_load_explicit(&g_alias_hw, memory_order_relaxed)}
        };
        for (int i = 0; i < 3; i++) {
            size_t lo = (size_t)(r[i].a - g_as) / pg, hi = ((size_t)(r[i].a - g_as) + r[i].n + pg - 1) / pg;
            if (hi > np) hi = np;
            if (hi > lo) total += (uint64_t)(hi - lo) * pg;
        }
    }
    pthread_mutex_lock(&g_gf_bss_mu);
    int nb = atomic_load_explicit(&g_gf_nbss, memory_order_relaxed);
    for (int b = 0; b < nb; b++) total += g_gf_bss[b].size;
    pthread_mutex_unlock(&g_gf_bss_mu);
    return total;
}
// Sound O(1) upper bound on dirty guest-file bytes in RAM: resident dirty pages cannot exceed either the opened guest spans or physical RAM (hw.memsize, 0 when unknown).
// Unlike task_vm_info.external, this remains valid when guest_release makes dirty alias pages PROT_NONE before guest_file_sweep punches them or when DM_GUEST_FILE_PUNCH=0 keeps them.
static uint64_t guest_file_dirty_upper(uint64_t opened_bytes, uint64_t mem_bytes) {
    return mem_bytes && mem_bytes < opened_bytes ? mem_bytes : opened_bytes;
}
// Whether a chunked mincore scan is required to guard g_gf_min_free: skipped when f_bavail clears min_free + upper + 2 GiB (covering the 1 GiB [RED] warning band and a 10 s burst).
static int guest_file_need_mincore(double avail, uint64_t min_free, uint64_t upper) {
    if (!min_free || avail < 0) return 0;
    return avail < (double)min_free + (double)upper + (double)(UINT64_C(2) << 30);
}
// Dirty-byte reserve for the disk-space check: when chunked mincore ran, preserve its exact count (including 0 when all pages are clean/flushed; < 0 means mincore failed); otherwise use upper.
static double guest_file_need_bytes(int mincore_ran, double dirty, uint64_t upper) {
    if (mincore_ran) return dirty >= 0 ? dirty : 0;
    return (double)upper;
}
static int guest_file_mincore_range(uint8_t *base, size_t len, size_t pg, size_t *dirty_pages) {
    char slice[4096];
    size_t max_pages = GF_MINCORE_SLICE_BYTES / pg;
    if (!max_pages) max_pages = 1;
    if (max_pages > sizeof slice) max_pages = sizeof slice;
    for (size_t off = 0; off < len; ) {
        size_t pages = (len - off + pg - 1) / pg;
        if (pages > max_pages) pages = max_pages;
        if (mincore(base + off, pages * pg, slice)) return -1;
        size_t d = 0;
        for (size_t i = 0; i < pages; i++) d += (slice[i] & MINCORE_MODIFIED) != 0;
        *dirty_pages += d;
        off += pages * pg;
        if (off < len) sched_yield();
    }
    return 0;
}
static int guest_file_bss_dirty(size_t pg, size_t *dirty_pages) {
    pthread_mutex_lock(&g_gf_bss_mu);
    int nb = atomic_load_explicit(&g_gf_nbss, memory_order_relaxed);
    for (int b = 0; b < nb; b++) {
        if (guest_file_mincore_range(g_gf_bss[b].base, g_gf_bss[b].size, pg, dirty_pages)) { pthread_mutex_unlock(&g_gf_bss_mu); return -1; }
    }
    pthread_mutex_unlock(&g_gf_bss_mu);
    return 0;
}
static double guest_file_dirty(size_t pg) {
    size_t all = 0;
    if (g_gf_n) {
        size_t np = g_reserve / pg;
        struct { uint8_t *a; size_t n; } r[3] = {
            {g_as, (size_t)(g_heap - g_as) + atomic_load_explicit(&g_heap_seen, memory_order_relaxed)},
            {g_stack, g_stack_cap},
            {g_alias, (size_t)atomic_load_explicit(&g_alias_hw, memory_order_relaxed)}
        };
        for (int i = 0; i < 3; i++) {
            size_t lo = (size_t)(r[i].a - g_as) / pg, hi = ((size_t)(r[i].a - g_as) + r[i].n + pg - 1) / pg;
            if (hi > np) hi = np;
            if (hi > lo && guest_file_mincore_range(g_as + lo * pg, (hi - lo) * pg, pg, &all)) return -1;
        }
    }
    if (guest_file_bss_dirty(pg, &all)) return -1;
    return (double)all * pg;
}
static double guest_file_dirty_timed(size_t pg, double *ms) {
    struct timespec t0, t1; clock_gettime(CLOCK_MONOTONIC, &t0);
    double dirty = guest_file_dirty(pg);
    clock_gettime(CLOCK_MONOTONIC, &t1); *ms = (t1.tv_sec - t0.tv_sec) * 1e3 + (t1.tv_nsec - t0.tv_nsec) / 1e6;
    return dirty;
}
static void guest_file_sweep(void);
// The free space on the files' disk with what the system can purge on demand (caches, offloadable data): NSURLVolumeAvailableCapacityForImportantUsageKey, through CFURL, the figure an app is
// meant to check before writing what the user asked for, and close to what Settings shows as available; f_bavail leaves that space out (on the iPad that stopped at 5.0 GB f_bavail).
// The query asks the system's cache-delete service: 4-65 ms on the Mac, where it gave 14.73 GB for 14.71 of f_bavail (little is purgeable there). -1 when it fails
static char g_gf_dir[1024];
static double guest_file_free_important(void) {
    CFURLRef u = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)g_gf_dir, (CFIndex)strlen(g_gf_dir), true);   // a new URL each time: one caches the values it gave
    double r = -1; int64_t x; CFTypeRef v = NULL;
    if (!u) return r;
    if (CFURLCopyResourcePropertyForKey(u, kCFURLVolumeAvailableCapacityForImportantUsageKey, &v, NULL) && v) {
        if (CFGetTypeID(v) == CFNumberGetTypeID() && CFNumberGetValue((CFNumberRef)v, kCFNumberSInt64Type, &x) && x >= 0) r = (double)x;
        CFRelease(v);
    }
    CFRelease(u); return r;
}
// Every second the room left on the files' disk (they all lie on one volume): its free space less what the files' dirty pages may take when the kernel writes them out. Under
// DM_GUEST_FILE_MIN_FREE (default 2G) the game is stopped (exit code 87; the memory watchdog's is 86, hle_nvn.c), before a full disk leaves the kernel no room to write the guest's pages out.
// What a full disk does, measured on the Mac (an APFS image of 300 MB, 600 MB of a shared file mapping written): msync returns 0 with 291 MB written, the other 309 MB stay dirty in memory
// (mincore), so the kernel can never drop them again (on the iPad, memory taken from everything else until something is killed), and every other write to the disk fails with ENOSPC
// (saves, Metal's shader cache, the system's own files). The room counts f_bavail first; only when that is short does it ask for the free space with what the system can purge
// (guest_file_free_important, at most every 10 s), and goes on on that while f_bavail's own room stays above half the minimum, since the system purges only as the disk fills.
// The free space is this second's, the dirty bytes up to 9 s old: what the kernel wrote out in between is gone from the free space and still in the count, so it is taken off twice.
// Before the game is stopped any older dirty-page or purgeable-space count is read again, and it is stopped only when they still say so. The purgeable space, up to 10 s old too, is
// less what the free space has lost since (guest_file_free_now), so that a disk that is filling stops the game in the second it falls short.
// Every 10th second one line, [RED] with under a gigabyte to the minimum: what the disk cost so far and the footprint's parts
static double guest_file_free_now(double imp, double avail_then, double avail) { return avail < avail_then ? imp - (avail_then - avail) : imp; }
static void *guest_file_thread(void *arg) {
    (void)arg; const double G = 1073741824.0; size_t pg = (size_t)getpagesize();
    uint64_t mem_bytes = 0; size_t msz = sizeof mem_bytes;
    if (sysctlbyname("hw.memsize", &mem_bytes, &msz, NULL, 0)) mem_bytes = 0;
    int purge_told = 0, mincore_ran = 0;
    double imp = -1, imp_avail = 0, dirty = -1, count_ms = 0; unsigned imp_at = 0, dirty_at = 0;   // imp_at, dirty_at: the second each was read in; imp_avail: f_bavail in that second
    pthread_set_qos_class_self_np(QOS_CLASS_UTILITY, 0);
    for (unsigned sec = 1;; sec++) {
        sleep(1);
        struct statfs fs; struct rusage_info_v4 ru; task_vm_info_data_t vi; mach_msg_type_number_t n = TASK_VM_INFO_COUNT; struct stat st;
        if (g_gf_n && sec % 10 == 0) guest_file_sweep();
        int fs_ok = 0;
        if (g_gf_n) fs_ok = !fstatfs(g_gf_tab[0], &fs);
        else {
            pthread_mutex_lock(&g_gf_bss_mu);
            int nb = atomic_load_explicit(&g_gf_nbss, memory_order_relaxed);
            if (nb > 0 && g_gf_bss[0].nfds > 0) fs_ok = !fstatfs(g_gf_bss[0].fds[0], &fs);
            pthread_mutex_unlock(&g_gf_bss_mu);
        }
        double avail = fs_ok ? (double)fs.f_bavail * fs.f_bsize : -1;
        uint64_t upper = guest_file_dirty_upper(guest_file_opened_bytes(pg), mem_bytes);
        if (sec % 10 == 1) {   // every 10 s, from the first second: only run chunked mincore when disk space approaches min_free + upper + 2 GiB
            if (guest_file_need_mincore(avail, g_gf_min_free, upper)) {
                dirty = guest_file_dirty_timed(pg, &count_ms); dirty_at = sec;
                mincore_ran = 1;
            } else {
                dirty = -1;
                count_ms = 0;
                mincore_ran = 0;
            }
        }
        double need = guest_file_need_bytes(mincore_ran, dirty, upper), held = 0;
        double room = avail - need;
        if (fs_ok && g_gf_min_free && !mincore_ran && room < (double)g_gf_min_free + G) {
            dirty = guest_file_dirty_timed(pg, &count_ms); dirty_at = sec;
            mincore_ran = 1;
            need = guest_file_need_bytes(mincore_ran, dirty, upper);
            room = avail - need;
        }
        if (fs_ok && g_gf_min_free && room < (double)g_gf_min_free) {
            if (imp < 0 || sec - imp_at >= 10) { imp = guest_file_free_important(); imp_at = sec; imp_avail = avail; }
            int stop = room < g_gf_min_free / 2.0 || guest_file_free_now(imp, imp_avail, avail) - need < (double)g_gf_min_free;
            if (stop && (dirty_at != sec || imp_at != sec)) {   // re-read any older count before stopping
                if (dirty_at != sec) {
                    dirty = guest_file_dirty_timed(pg, &count_ms); dirty_at = sec;
                    need = guest_file_need_bytes(mincore_ran, dirty, upper);
                    room = avail - need;
                }
                if (room < (double)g_gf_min_free && imp_at != sec) {
                    imp = guest_file_free_important(); imp_at = sec; imp_avail = avail;
                }
                stop = room < g_gf_min_free / 2.0 || (room < (double)g_gf_min_free && imp - need < (double)g_gf_min_free);
            }
            if (stop) {
                LOG("[RED] [mem] guest file: %.1f GB free on its disk (%.1f with what the system can purge), %.1f GB of it still to be taken by dirty pages: under %.1f GB left, stopping the game",
                    avail / G, imp / G, need / G, g_gf_min_free / G);
                dm_session_events_end_crash_exit(87);
                _exit(87);
            }
            if (!purge_told && room < (double)g_gf_min_free) { purge_told = 1; LOG("[mem] guest file: %.1f GB free on its disk, less %.1f GB for dirty pages, is under %.1f GB, but %.1f GB with what the system can purge: going on (stopping under %.1f GB of f_bavail)",
                                                    avail / G, need / G, g_gf_min_free / G, imp / G, g_gf_min_free / 2.0 / G); }
        }
        if (sec % 10) continue;
        if (sec - imp_at >= 10) { imp = guest_file_free_important(); imp_at = sec; imp_avail = avail; }
        for (int i = 0; i < g_gf_n; i++) if (!fstat(g_gf_tab[i], &st)) held += st.st_blocks * 512.0;
        pthread_mutex_lock(&g_gf_bss_mu);
        int nb = atomic_load_explicit(&g_gf_nbss, memory_order_relaxed);
        for (int b = 0; b < nb; b++) for (int i = 0; i < g_gf_bss[b].nfds; i++) if (!fstat(g_gf_bss[b].fds[i], &st)) held += st.st_blocks * 512.0;
        pthread_mutex_unlock(&g_gf_bss_mu);
        int ru_ok = !proc_pid_rusage(getpid(), RUSAGE_INFO_V4, (rusage_info_t *)&ru);
        if (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vi, &n) != KERN_SUCCESS) memset(&vi, 0, sizeof vi);
        char dirty_note[96];
        if (mincore_ran) snprintf(dirty_note, sizeof dirty_note, "%.2f GB dirty in memory (%.0f ms chunked, every 10 s)", dirty / G, count_ms);
        else snprintf(dirty_note, sizeof dirty_note, "<=%.2f GB upper bound (mincore skipped)", need / G);
        LOG("%s[mem] guest file: %.2f GB allocated on disk, %s, %.2f GB given back as holes; process read %.2f GB, %llu page-ins, logical writes %.2f GB; "
            "footprint %.2f GB (internal %.2f, compressed %.2f, peak so far %.2f), file pages mapped (external) %.2f GB; %.1f GB free on its disk (%.1f with what the system can purge)",
            g_gf_min_free && fs_ok && (imp > avail ? imp : avail) - need < g_gf_min_free + G ? "[RED] " : "", held / G, dirty_note, atomic_load(&g_gf_punched) / G,
            ru_ok ? ru.ri_diskio_bytesread / G : -1, ru_ok ? (unsigned long long)ru.ri_pageins : 0ull,
            ru_ok ? ru.ri_logical_writes / G : -1, vi.phys_footprint / G, vi.internal / G, vi.compressed / G, ru_ok ? ru.ri_lifetime_max_phys_footprint / G : -1, vi.external / G, avail / G, imp / G);
    }
    return NULL;
}
// The host's own memory to come, which the room at start (os_proc_available_memory, read before the game runs) has to hold beside the guest's pages: mostly graphics memory, Metal's
// copies of the game's textures (Metal cannot sample the guest's block-linear storage), render targets and upload staging, then malloc. It follows what the game keeps in its pool, from
// a tenth of the pool to all of it, while the guest touches only part of its pool; what has to fit is the two together. Their peak against the pool, measured with the guest in files (which
// leaves its pages out of phys_footprint; the host's own memory is the footprint less DM_MEMSTAT's guest class, the guest's its resident pages) on a 16 GB M6 Mac, 2026-11-15, about 5 minutes
// of play each: The Binding of Isaac 0.67 GB of a 3.21 GB pool (0.21: host 0.41), Mario Golf: Super Rush 3.93 GB (1.23: host 3.22, as much as its pool, 21,514 textures; guest 0.72),
// Fast Fusion at least 6.95 GB of 9 (0.77: host 4.90; guest 2.05), Ocarina of Time host 5.39 GB at an area load and 4.3-4.8 walking, with 6.4 GB of guest memory on that walk (about 1.24;
// its game note), and Mario Kart World at least 11.94 GB of 9 (1.33), where iOS ended it on an iPad with 11.97 GB of room after 28 minutes, the guest anonymous because its pool alone fitted
// (GitHub issue #1184). Half the pool covers them all, and with it a Switch game's 3.21 GB pool stays anonymous with 6 and 8 GB limits while every 9 GB pool goes in files on iOS.
// DM_GUEST_FILE_HOST=<size> sets the margin instead (0 for none, the rule before it)
#define GUEST_HOST_PCT 50
static uint64_t guest_host_margin(uint64_t pool) {
    const char *h = getenv("DM_GUEST_FILE_HOST");
    return h && *h ? env_size("DM_GUEST_FILE_HOST", 0, 0x100000) : pool * GUEST_HOST_PCT / 100;
}
// Whether the guest goes in files: DM_GUEST_FILE when it is set, otherwise when the game's memory pool and the host's margin (guest_host_margin) do not fit the room to the memory limit
// (room 0: no limit known, as on the Mac)
static int guest_file_wanted(const char *e, uint64_t pool, uint64_t host, uint64_t room) { return e && *e ? atoi(e) > 0 : room && pool + host > room; }
// A new file of this process's own, never a link's target (O_EXCL, O_NOFOLLOW): one a dead process with the same number left is replaced
static int guest_file_open(const char *path) {
    const int fl = O_RDWR | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC;
    for (int i = 0;; i++) {
#if TARGET_OS_IPHONE
        // Protection class C (PROTECTION_CLASS_C, which the SDK's headers do not name), whose key stays from the first unlock until the phone restarts; also the class an app's files get by default, hence the plain open
        int fd = open_dprotected_np(path, fl, 3, 0, 0600);
        if (fd < 0 && errno != EEXIST) fd = open(path, fl, 0600);
#else
        int fd = open(path, fl, 0600);
#endif
        if (fd >= 0 || errno != EEXIST || i) return fd;
        unlink(path);
    }
}
#if TARGET_OS_IPHONE
// Class C or D, setting C while the file is empty when it has another one; 0 with the class in why otherwise
static int guest_file_class(int fd, char *why, size_t nwhy) {
    int was = fcntl(fd, F_GETPROTECTIONCLASS), cls = was, err = 0;
    if (cls != 3 && cls != 4) {
#ifdef F_SETPROTECTIONCLASS
        err = fcntl(fd, F_SETPROTECTIONCLASS, 3) ? errno : 0;
        cls = fcntl(fd, F_GETPROTECTIONCLASS);
#else
        err = ENOTSUP;   // an SDK without F_SETPROTECTIONCLASS
#endif
    }
    if (cls == 3 || cls == 4) return 1;
    snprintf(why, nwhy, "protection class %d, not C (3) or D (4), and %d after setting C (errno %d)", was, cls, err);
    return 0;
}
#endif
// Decide once per process whether guest memory (both giant module .bss and g_as) goes in sparse files and load the shared settings
static int guest_file_decide(void) {
    pthread_mutex_lock(&g_gf_bss_mu);
    if (g_gf_decided) { int w = g_gf_want; pthread_mutex_unlock(&g_gf_bss_mu); return w; }
    const char *e = getenv("DM_GUEST_FILE"), *d = getenv("DM_GUEST_FILE_DIR"), *mf = getenv("DM_GUEST_FILE_MIN_FREE");
#if TARGET_OS_IPHONE
    const double G = 1073741824.0;
    uint64_t room = os_proc_available_memory(), host = guest_host_margin(DM_GAME_APP_POOL);
    int want = guest_file_wanted(e, DM_GAME_APP_POOL, host, room);
    LOG("[mem] guest memory: memory pool %.2f GB and the host's margin %.2f GB (%s), room to the memory limit %.2f GB, DM_GUEST_FILE %s: %s", DM_GAME_APP_POOL / G, host / G,
        getenv("DM_GUEST_FILE_HOST") && *getenv("DM_GUEST_FILE_HOST") ? "DM_GUEST_FILE_HOST" : "half the pool", room / G, e && *e ? e : "unset", want ? "in files" : "anonymous");
#else
    int want = guest_file_wanted(e, DM_GAME_APP_POOL, guest_host_margin(DM_GAME_APP_POOL), 0);   // no limit known: only the switch
#endif
    if (want) {
        g_gf_min_free = mf && *mf ? env_size("DM_GUEST_FILE_MIN_FREE", 0, 0x100000) : (uint64_t)2 << 30;
        g_gf_chunk_pref = env_size("DM_GUEST_FILE_CHUNK", (size_t)64 << 20, 0x100000);
        if (!g_gf_chunk_pref) g_gf_chunk_pref = (size_t)1 << 30;
        { const char *pu = getenv("DM_GUEST_FILE_PUNCH"); if (pu && *pu) g_gf_punch = atoi(pu) > 0; }
        if (d && *d) snprintf(g_gf_dir, sizeof g_gf_dir, "%s", d);
        else if (!confstr(_CS_DARWIN_USER_TEMP_DIR, g_gf_dir, sizeof g_gf_dir)) {
            LOG("[RED] [mem] guest memory: anonymous (DM_GUEST_FILE: no temporary folder, errno %d)", errno);
            want = 0;
        }
    }
    g_gf_want = want;
    g_gf_decided = 1;
    pthread_mutex_unlock(&g_gf_bss_mu);
    return want;
}
// Map [base, base + total) over n sparse unlinked files of chunk bytes (the last holding the rest) with protection prot:
// returns 1 with the open descriptors in fds; 0 with why filled in, every file closed, and any already-mapped prefix restored to anonymous memory with prot
static int guest_files_map_range(const char *tag, uint8_t *base, size_t total, int prot, size_t chunk, int n, int *fds, struct statfs *fs, char *why, size_t nwhy) {
    const double G = 1073741824.0; char path[1100]; int made = 0, ok = 1; size_t mapped = 0;
    const char *sep = g_gf_dir[0] && g_gf_dir[strlen(g_gf_dir) - 1] == '/' ? "" : "/";
    for (int k = 0; ok && k < n; k++) {
        if (tag && *tag) snprintf(path, sizeof path, "%s%sguest-%d-%s-%d.mem", g_gf_dir, sep, (int)getpid(), tag, k);
        else snprintf(path, sizeof path, "%s%sguest-%d-%d.mem", g_gf_dir, sep, (int)getpid(), k);
        if ((fds[k] = guest_file_open(path)) < 0) { snprintf(why, nwhy, "cannot create %s, errno %d", path, errno); ok = 0; break; }
        made++;
        if (unlink(path)) { snprintf(why, nwhy, "cannot unlink %s, errno %d", path, errno); ok = 0; break; }
#if TARGET_OS_IPHONE
        ok = guest_file_class(fds[k], why, nwhy);
#endif
    }
    if (ok && fstatfs(fds[0], fs)) { snprintf(why, nwhy, "cannot read their disk's free space, errno %d", errno); ok = 0; }
    if (ok) {
#if TARGET_OS_IPHONE
        uint64_t want = g_gf_min_free;   // under it guest_file_thread would stop the game at once
#else
        uint64_t want = g_gf_min_free + ((uint64_t)8 << 30);
#endif
        double avail = (double)fs->f_bavail * fs->f_bsize, imp = avail < want ? guest_file_free_important() : -1;   // the purgeable space counts as in guest_file_thread
        if (avail < want && (imp < want || avail < g_gf_min_free / 2.0)) { snprintf(why, nwhy, "%.1f GB free on their disk (%.1f with what the system can purge), under %.1f", avail / G, imp / G, want / G); ok = 0; }
    }
    for (int k = 0; ok && k < n; k++) {
        size_t sz = k == n - 1 ? total - (size_t)k * chunk : chunk; uint8_t *at = base + (size_t)k * chunk;
        if (ftruncate(fds[k], (off_t)sz)) { snprintf(why, nwhy, "cannot size file %d to %.2f GB, errno %d", k, sz / G, errno); ok = 0; }
        else if (mmap(at, sz, prot, MAP_SHARED | MAP_FIXED, fds[k], 0) != at) { snprintf(why, nwhy, "cannot map file %d, errno %d", k, errno); ok = 0; }
        else mapped += sz;
    }
    if (ok) return 1;
    for (int k = 0; k < made; k++) close(fds[k]);
    if (mapped && mmap(base, mapped, prot, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0) != base)
        die("restore anonymous range after DM_GUEST_FILE failure (errno %d)", errno);
    return 0;
}
static size_t guest_file_chunk_for(size_t total, int *n_out) {
    size_t chunk = g_gf_chunk_pref;
    if ((total + chunk - 1) / chunk > GF_MAX) chunk = ((total + GF_MAX - 1) / GF_MAX + 0xfffff) & ~(size_t)0xfffff;
    *n_out = (int)((total + chunk - 1) / chunk);
    return chunk;
}
// Back a front-patch module's giant .bss ([base, base + len), 16 KB host-page aligned) with sparse unlinked guest files when DM_GUEST_FILE is active.
// Games whose static heap lives in main's .bss (e.g. Metroid Dread 1.8 GB, Super Mario Galaxy 2.9 GB, Hatsune Miku: Project DIVA Mega Mix 2.98 GB; big_bss_bytes)
// otherwise charge every touched .bss page to iOS phys_footprint even when DM_GUEST_FILE backs the unused g_as block (issue #3773).
int dm_guest_file_map_bss(const char *name, void *base, size_t len) {
    if (!base || !len) return 0;
    size_t pg = (size_t)getpagesize();
    if (((uintptr_t)base & (pg - 1)) || (len & (pg - 1))) {
        LOG("[RED] [mem] guest memory (%s bss): anonymous (DM_GUEST_FILE: range %p+%#zx is not %zu-byte aligned)", name ? name : "mod", base, len, pg);
        return 0;
    }
    if (!guest_file_decide()) return 0;
    if (atomic_load_explicit(&g_gf_nbss, memory_order_acquire) >= GF_BSS_MAX) {
        LOG("[RED] [mem] guest memory (%s bss): anonymous (DM_GUEST_FILE: more than %d file-backed module bss ranges)", name ? name : "mod", GF_BSS_MAX);
        return 0;
    }
    int n = 0; size_t chunk = guest_file_chunk_for(len, &n);
    int *fds = calloc((size_t)n, sizeof *fds);
    if (!fds) { LOG("[RED] [mem] guest memory (%s bss): anonymous (DM_GUEST_FILE: out of memory)", name ? name : "mod"); return 0; }
    char tag[64], why[1400]; struct statfs fs;
    snprintf(tag, sizeof tag, "bss-%s", name && *name ? name : "mod");
    if (!guest_files_map_range(tag, (uint8_t *)base, len, PROT_READ | PROT_WRITE, chunk, n, fds, &fs, why, sizeof why)) {
        free(fds);
        LOG("[RED] [mem] guest memory (%s bss): anonymous (DM_GUEST_FILE: %s)", name ? name : "mod", why);
        return 0;
    }
    pthread_mutex_lock(&g_gf_bss_mu);
    int idx = atomic_load_explicit(&g_gf_nbss, memory_order_relaxed);
    g_gf_bss[idx] = (gf_bss_t){(uint8_t *)base, len, chunk, n, fds};
    atomic_store_explicit(&g_gf_nbss, idx + 1, memory_order_release);
    pthread_mutex_unlock(&g_gf_bss_mu);
    const double G = 1073741824.0;
    double avail = (double)fs.f_bavail * fs.f_bsize, imp = guest_file_free_important();
    size_t shown_chunk = (n == 1 && len < chunk) ? len : chunk;
    LOG("[mem] guest memory (%s bss): %d files of %.2f GB in %s (unlinked, sparse, shared), %.2f GB in all, on the %s volume, %.1f GB free on it (%.1f with what the system can purge)",
        name ? name : "mod", n, shown_chunk / G, g_gf_dir, len / G, fs.f_fstypename, avail / G, imp / G);
    return 1;
}
static void guest_file_bss_untrack(void *base) {
    pthread_mutex_lock(&g_gf_bss_mu);
    int nb = atomic_load_explicit(&g_gf_nbss, memory_order_relaxed);
    for (int i = 0; i < nb; i++) if (g_gf_bss[i].base == (uint8_t *)base) {
        for (int k = 0; k < g_gf_bss[i].nfds; k++) close(g_gf_bss[i].fds[k]);
        free(g_gf_bss[i].fds);
        for (int j = i + 1; j < nb; j++) g_gf_bss[j - 1] = g_gf_bss[j];
        atomic_store_explicit(&g_gf_nbss, nb - 1, memory_order_release);
        break;
    }
    pthread_mutex_unlock(&g_gf_bss_mu);
}
static void guest_file_init(void) {
    if (!guest_file_decide()) return;
    int n = 0; size_t chunk = guest_file_chunk_for(g_reserve, &n);
    char why[1400]; struct statfs fs;
    if (!guest_files_map_range(NULL, g_as, g_reserve, PROT_NONE, chunk, n, g_gf_tab, &fs, why, sizeof why)) {
        LOG("[RED] [mem] guest memory: anonymous (DM_GUEST_FILE: %s)", why);
        return;
    }
    g_gf_n = n; g_gf_chunk = chunk;
    const double G = 1073741824.0;
    double avail = (double)fs.f_bavail * fs.f_bsize, imp = guest_file_free_important(), most = avail > imp ? avail : imp;
    LOG("[mem] guest memory: %d files of %.2f GB in %s (unlinked, sparse, shared), %.2f GB in all, on the %s volume, %.1f GB free on it (%.1f with what the system can purge); holes punched where the game gives memory back: %s",
        n, chunk / G, g_gf_dir, g_reserve / G, fs.f_fstypename, avail / G, imp / G, g_gf_punch ? "on" : "off (DM_GUEST_FILE_PUNCH=0)");
    // The files take up to what the game touches, at most about its memory pool while what it gives back is punched out
    if (g_gf_min_free && most < DM_GAME_APP_POOL + g_gf_min_free)
        LOG("[RED] [mem] guest file: the files may take up to the memory pool, %.1f GB, and %.1f GB is free: the game is stopped if under %.1f GB is left", DM_GAME_APP_POOL / G, most / G, g_gf_min_free / G);
    if (strcmp(fs.f_fstypename, "apfs") || !(fs.f_flags & MNT_LOCAL)) LOG("[RED] [mem] guest file: not on a local APFS volume, where it may not be sparse, or be slow");
}

static void *alias_windows_thread(void *arg);
static void *regions_thread(void *arg);

// On iOS/iPadOS 27.2.1, com.apple.developer.kernel.increased-memory-limit (requested by build_ipa.sh by default)
// raises usable VA from ~6-7 GiB to 64 GiB (64-65 x 1 GiB chunks held at once; issue #3506), whereas unentitled
// builds top out at ~6 GiB single / ~7-8 GiB total VA (issue #3240). When large VA is available (verified by
// probing +16 GiB of contiguous VA headroom beyond the guest block and trimming it), expand the stack region to
// Horizon's 2 GiB (when DM_STACK_SIZE is unset) and, for virtual-address-memory profiles (sys_resource != 0 and
// mem_alias > 256 MB, DM_ALIAS_SIZE unset), the alias region to 16 GiB. If the probe fails, fall back cleanly to
// the profile's mem_stack and mem_alias so unentitled and smaller-VA devices keep their existing layout and headroom.
#define IOS_PROBE_ALIAS    UINT64_C(0x400000000)   // 16 GiB alias target when iOS provides large VA
#define IOS_PROBE_HEADROOM UINT64_C(0x400000000)   // 16 GiB contiguous VA headroom verified beside the guest block

static int ios_alias_expand_allowed(const char *alias_env, uint64_t sys_resource, size_t base_alias) {
    return !(alias_env && *alias_env) && sys_resource != 0 && base_alias > 0x10000000 && base_alias < IOS_PROBE_ALIAS;
}
static int ios_stack_expand_allowed(const char *stack_env, size_t base_stack) {
    return !(stack_env && *stack_env) && base_stack < DM_SWITCH_STACK;
}

static uint8_t *reserve_guest_as(size_t stack_offset, size_t base_stack, size_t base_alias, size_t padding,
                                 int expand_stack, int expand_alias, size_t *stack_out, size_t *alias_out) {
    size_t want_stack = expand_stack && base_stack < DM_SWITCH_STACK ? DM_SWITCH_STACK : base_stack;
    size_t want_alias = expand_alias && base_alias < IOS_PROBE_ALIAS ? IOS_PROBE_ALIAS : base_alias;
    if (want_stack > base_stack || want_alias > base_alias) {
        if (stack_offset <= SIZE_MAX - want_stack &&
            want_alias <= SIZE_MAX - (stack_offset + want_stack) &&
            padding <= SIZE_MAX - (stack_offset + want_stack + want_alias)) {
            size_t need = stack_offset + want_stack + want_alias + padding;
            if (IOS_PROBE_HEADROOM <= SIZE_MAX - need) {
                void *probe = mmap(NULL, need + IOS_PROBE_HEADROOM, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
                if (probe != MAP_FAILED) {
                    if (munmap((uint8_t *)probe + need, IOS_PROBE_HEADROOM))
                        die("trim iOS VA probe headroom (errno %d)", errno);
                    *stack_out = want_stack;
                    *alias_out = want_alias;
                    return probe;
                }
            }
        }
    }
    if (stack_offset > SIZE_MAX - base_stack ||
        base_alias > SIZE_MAX - (stack_offset + base_stack) ||
        padding > SIZE_MAX - (stack_offset + base_stack + base_alias))
        die("guest address-space reservation is too large");
    *stack_out = base_stack;
    *alias_out = base_alias;
    return mmap(NULL, stack_offset + base_stack + base_alias + padding, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
}

#if !TARGET_OS_IPHONE
// SDK 0 (36-bit process layout) omits address bits 36+ in HIPC descriptors, while macOS places >=2 GB reservations
// above 2^36 (>=0x7000000000). Place the guest block inside a single 64 GB window with low 36 bits >= 8 GB
// (0x200000000..0x1000000000) so it never wraps modulo 2^36 and never collides with loaded modules or host thread
// stacks (~0x100000000..0x180000000) when bits 36+ are stripped.
static uint8_t *reserve_sdk0_unambiguous(size_t total, uint64_t max_top) {
    const uint64_t low_floor = UINT64_C(8) << 30;
    const uint64_t low_mask = (UINT64_C(1) << 36) - 1;
    if (!total || (uint64_t)total > (UINT64_C(1) << 36) - low_floor) return MAP_FAILED;
    for (uint64_t h = 7; h < (max_top >> 36); h++) {
        uint64_t hint = (h << 36) | low_floor;
        if (hint > max_top - (uint64_t)total) break;
        uint8_t *p = mmap((void *)(uintptr_t)hint, total, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (p == MAP_FAILED) continue;
        uint64_t lo = (uint64_t)(uintptr_t)p, hi = lo + (uint64_t)total;
        if (hi >= lo && hi <= max_top && (lo >> 36) == ((hi - 1) >> 36) && (lo & low_mask) >= low_floor)
            return p;
        munmap(p, total);
    }
    return MAP_FAILED;
}

// mem_39bit: a game that keeps tags at bit 39 and above of its pointers (CryEngine's lock-free lists in Crysis 1-3 Remastered keep `pointer & 0x7fffffffff`
// beside a counter) cuts every address past 2^39. The console's 64 GB alias region cannot fit below 2^39 on macOS 27, so the block takes the largest alias
// region of `want`, 32, 16, 8, 4, 2 GB and `floor` (bounded by [floor, want]) that fits below 2^39. XNU's non-fixed mmap with a 4 GB hint returns the lowest
// free range at or above 4 GB, so one probe per candidate size suffices: if the lowest range ends past 2^39, no higher range can fit below it.
// Returns MAP_FAILED when none fits: the caller then reserves as usual and logs a red line.
static uint8_t *reserve_below_2_39(size_t front, size_t padding, size_t want, size_t floor, size_t *alias_out) {
    const uint64_t top = UINT64_C(1) << 39, lo_hint = UINT64_C(4) << 30;
    size_t sizes[] = {want, (size_t)32 << 30, (size_t)16 << 30, (size_t)8 << 30, (size_t)4 << 30, (size_t)2 << 30, floor};
    size_t tried = 0;
    for (size_t k = 0; k < sizeof sizes / sizeof *sizes; k++) {
        size_t a = sizes[k];
        if (a > want || a < floor || (tried && a >= tried)) continue;
        tried = a;
        if (front > SIZE_MAX - a || padding > SIZE_MAX - (front + a)) continue;
        size_t total = front + a + padding;
        if ((uint64_t)total > top - lo_hint) continue;
        uint8_t *p = mmap((void *)(uintptr_t)lo_hint, total, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (p == MAP_FAILED) continue;
        if ((uint64_t)(uintptr_t)p <= top - (uint64_t)total) { *alias_out = a; return p; }
        munmap(p, total);
    }
    return MAP_FAILED;
}
#endif

static void mem_init_once(void) {
    size_t pg = (size_t)getpagesize();
    if (g_is_arm32) {
        g_as = g_guest32_base;
        g_reserve = 0x100000000ULL;
        g_stack = g_as + ARM32_STACK_START; g_stack_cap = ARM32_STACK_SIZE;
        g_alias = g_as + ARM32_ALIAS_START; g_alias_cap = ARM32_ALIAS_SIZE;
        g_heap  = g_as + ARM32_HEAP_START;  g_heap_cap  = ARM32_HEAP_SIZE;
        if (!(g_alias_bits = calloc((g_alias_cap >> 18) + 1, sizeof *g_alias_bits))) die("alias region page bitmap calloc");
        if (!(g_alias_exposed = calloc(g_alias_cap / pg / 64 + 1, sizeof *g_alias_exposed))) die("alias exposure bitmap calloc");
        if (!(g_alias_rel = calloc(g_alias_cap / pg / 64 + 1, sizeof *g_alias_rel)) || !(g_alias_aged = calloc(g_alias_cap / pg / 64 + 1, sizeof *g_alias_aged))) die("alias release bitmap calloc");
        LOG("guest32 AS %p +4GiB  heap +%#x (+%#x) alias +%#x (+%#x) stack +%#x (+%#x)",
            g_as, ARM32_HEAP_START, ARM32_HEAP_SIZE, ARM32_ALIAS_START, ARM32_ALIAS_SIZE, ARM32_STACK_START, ARM32_STACK_SIZE);
        return;
    }
    size_t alignment = DM_GAME_MEM_ALIAS_ALIGN;
    if (RESERVE < 0x10000000 || DM_GAME_MEM_ALIAS > RESERVE - 0x10000000 ||
        DM_GAME_MEM_STACK > RESERVE - 0x10000000 - DM_GAME_MEM_ALIAS ||
        (alignment && ((alignment & (alignment - 1)) || (alignment & (pg - 1)))) ||
        ((RESERVE | DM_GAME_MEM_ALIAS | DM_GAME_MEM_STACK) & (pg - 1)))
        die("guest address-space profile has invalid native boundaries");
    // The alias and stack regions are the console's on the Mac (64 GB alias for Switch 1, 128 GB for Switch 2; 2 GB stacks; or the profile's when larger): games lay their regions
    // and live thread stacks out for that much, while unentitled iPhones cap one reservation at ~6 GB. It is address space, not memory: the application pool bounds what is mapped.
    // DM_ALIAS_SIZE=<bytes> and DM_STACK_SIZE=<bytes> set other sizes while keeping the heap as the profile says; the profile's values reproduce an unentitled iPhone's layout on the Mac.
    size_t heap_cap = RESERVE - DM_GAME_MEM_ALIAS - DM_GAME_MEM_STACK - 0x10000000;
    size_t stack_offset = 0x10000000 + heap_cap;
    int sdk0 = dm_sdk_major() == 0;
    size_t base_stack = dm_stack_size(), stack = base_stack;
    size_t base_alias = dm_alias_size_for(dm_sdk_ounce()), alias = base_alias;
#if !TARGET_OS_IPHONE
    if (sdk0) {
        const char *as_env = getenv("DM_ALIAS_SIZE");
        if (!(as_env && *as_env)) {
            // Horizon's 36-bit process layout (SDK 0) has a 4 GB alias region and a 64 GB total address space.
            // Keep the Mac block within 2^36 so no two guest allocations can collide modulo 2^36 when SDK 0
            // truncates HIPC buffer addresses to 36 bits.
            base_alias = DM_GAME_MEM_ALIAS > DM_SWITCH_ALIAS_36 ? DM_GAME_MEM_ALIAS : DM_SWITCH_ALIAS_36;
            size_t max_alias = stack_offset < (UINT64_C(1) << 36) && base_stack < (UINT64_C(1) << 36) - stack_offset
                ? ((UINT64_C(1) << 36) - stack_offset - base_stack) & ~(pg - 1) : 0;
            if (max_alias >= 0x10000000 && base_alias > max_alias) base_alias = max_alias;
            alias = base_alias;
        }
    }
#endif
    size_t padding = alignment ? alignment - pg : 0;
#if TARGET_OS_IPHONE
    int expand_stack = ios_stack_expand_allowed(getenv("DM_STACK_SIZE"), base_stack);
    int expand_alias = ios_alias_expand_allowed(getenv("DM_ALIAS_SIZE"), DM_GAME_SYS_RESOURCE, base_alias);
#else
    int expand_stack = 0, expand_alias = 0;
#endif
    g_as = MAP_FAILED;
    int below_39 = 0;
#if !TARGET_OS_IPHONE
    if (sdk0 && stack_offset <= SIZE_MAX - stack &&
        alias <= SIZE_MAX - (stack_offset + stack) &&
        padding <= SIZE_MAX - (stack_offset + stack + alias)) {
        uint64_t max_top = DM_GAME_MEM_39BIT ? (UINT64_C(1) << 39) : (UINT64_C(1) << 40);
        g_as = reserve_sdk0_unambiguous(stack_offset + stack + alias + padding, max_top);
        if (g_as != MAP_FAILED && DM_GAME_MEM_39BIT) below_39 = 1;
    }
    if (g_as == MAP_FAILED && DM_GAME_MEM_39BIT) {
        const char *as = getenv("DM_ALIAS_SIZE");
        size_t floor = (as && *as) ? base_alias : (DM_GAME_MEM_ALIAS < base_alias ? DM_GAME_MEM_ALIAS : base_alias);
        g_as = reserve_below_2_39(stack_offset + base_stack, padding, base_alias, floor, &alias);
        // The Mac's extra stack space can push even the smallest alias layout past bit 39.
        // Give up that extra space before giving up the address limit. Keep explicit sizes exact.
        const char *ss = getenv("DM_STACK_SIZE");
        for (size_t s = base_stack; g_as == MAP_FAILED && !(ss && *ss) && s > DM_GAME_MEM_STACK; ) {
            s = s / 2 < DM_GAME_MEM_STACK ? DM_GAME_MEM_STACK : s / 2;
            g_as = reserve_below_2_39(stack_offset + s, padding, floor, floor, &alias);
            if (g_as != MAP_FAILED) stack = s;
        }
        if (g_as == MAP_FAILED) LOG("[RED] [mem] mem_39bit: no room below 2^39 for the heap, stacks and a %.2f GB alias region; the block may cross the game's address limit", floor / 1073741824.0);
        else below_39 = 1, LOG("[mem] mem_39bit: the heap, stacks and a %.2f GB alias region (of %.2f GB) stay below 2^39, which the game's pointers need", alias / 1073741824.0, base_alias / 1073741824.0);
    }
#endif
    if (g_as == MAP_FAILED) g_as = reserve_guest_as(stack_offset, base_stack, base_alias, padding, expand_stack, expand_alias, &stack, &alias);
    size_t alias_offset = stack_offset + stack;
    g_reserve = alias_offset + alias;
    if (g_as == MAP_FAILED) {
#if TARGET_OS_IPHONE
        if (g_reserve > ((size_t)6 << 30))
            die("reserve guest AS (%.2f GiB, errno %d): on iOS reservations over 6 GiB require com.apple.developer.kernel.increased-memory-limit (up to 64 GiB on tested iOS 27.2 devices) or com.apple.developer.kernel.extended-virtual-addressing", g_reserve / 1073741824.0, errno);
#endif
        die("reserve guest AS (%.2f GiB, errno %d)", g_reserve / 1073741824.0, errno);
    }
    if (padding) {
        // Keep the heap and stack sizes while choosing the guest alias region's base alignment.
        size_t before = -(uintptr_t)(g_as + alias_offset) & (alignment - 1);
        size_t after = padding - before;
        if ((before && munmap(g_as, before)) ||
            (after && munmap(g_as + before + g_reserve, after)))
            die("trim aligned guest address-space reservation (errno %d)", errno);
        g_as += before;
    }
    guest_file_init();
    // Fixed partition (all inside the reserved block): 256 MB in front, the heap, the stacks, then the alias region. Mario: a heap region of 1.625 GB, stack 256 MB, alias 2.875 GB.
    // The alias region is last because a Switch's addresses stay below 2^39 and a 64 GB alias region cannot: macOS 27 reserves 0x1000000000-0x7000000000, which leaves exactly 64 GB below
    // 2^39, some of it taken by its own reservations at random addresses, and the block is larger than 64 GB. So the block crosses 2^39, at a place that changes per launch (docs/reference/memory.md,
    // The Mac's alias region is the Switch's 64 GB); with this order that is usually past the heap and stacks. The block's end stays below 2^40, the GPU's reach.
    // In newer SDKs the AddressRegionManager always takes 0x3fe00000 (~1 GB) at the start of the alias region as its node area (sdk 0x134728) before handing out regions; with a 512 MB alias region the very first AllocateAddressRegion fails (0x1803).
    // SMBW also defines a 1792000 KB (1.75 GB) VirtualAddressMemory in HeapDef (System/HeapSize): it is subtracted from the memory pool before the heap is opened (SetHeapSize asks for only 0x5be00000),
    //   and resource loading then MapPhysicalMemory's into the alias region after the node area on demand. With a 1.25 GB alias region only about 256 MB was left there, and 3 MB-class layout archives (WipeCourseIn / WipeWarp)
    //   got no address, were skipped, and crashed on a null pointer when used (main +0x373e04). So alias = node area + 1.75 GB + slack; the heap needs only 1.47 GB, and 2.625 GB is plenty.
    // The alias and stack sizes come from the platform sizing above (or the game profile's mem_alias / mem_stack); the heap takes the rest of the profile's mem_reserve.
    g_heap  = g_as + 0x10000000; g_heap_cap = heap_cap;
    g_stack = g_heap + g_heap_cap; g_stack_cap = stack;
    g_alias = g_stack + g_stack_cap; g_alias_cap = alias;
    if (!(g_alias_bits = calloc((g_alias_cap >> 18) + 1, sizeof *g_alias_bits))) die("alias region page bitmap calloc");
    if (!(g_alias_exposed = calloc(g_alias_cap / pg / 64 + 1, sizeof *g_alias_exposed))) die("alias exposure bitmap calloc");
    if (!(g_alias_rel = calloc(g_alias_cap / pg / 64 + 1, sizeof *g_alias_rel)) || !(g_alias_aged = calloc(g_alias_cap / pg / 64 + 1, sizeof *g_alias_aged))) die("alias release bitmap calloc");
    // The watcher's dirty-page scan reads the guest layout and file-backed module .bss spans, and its sweep reads the alias bitmaps.
    if (dm_guest_file_active()) {
        pthread_t th; int rc = pthread_create(&th, NULL, guest_file_thread, NULL);
        if (!rc) pthread_detach(th);
        else LOG("[RED] [mem] guest file: no thread to watch it (error %d): no 10-s line, and nothing stops the game when its disk fills", rc);
    }
    LOG("guest AS %p +%#llx  heap %p +%#llx alias %p +%#llx (%.2f GB) stack %p +%#llx (%.2f GB)",
        g_as, (unsigned long long)g_reserve, g_heap, (unsigned long long)g_heap_cap,
        g_alias, (unsigned long long)g_alias_cap, g_alias_cap / 1073741824.0,
        g_stack, (unsigned long long)g_stack_cap, g_stack_cap / 1073741824.0);
    if (alias != base_alias && !below_39)
        LOG("[mem] iOS alias region expanded %.2f GB -> %.2f GB (block %.2f GB; DM_ALIAS_SIZE overrides)",
            base_alias / 1073741824.0, alias / 1073741824.0, g_reserve / 1073741824.0);
    if (stack != base_stack && !below_39)
        LOG("[mem] iOS stack region expanded %.2f GB -> %.2f GB (block %.2f GB; DM_STACK_SIZE overrides)",
            base_stack / 1073741824.0, stack / 1073741824.0, g_reserve / 1073741824.0);
    if ((uint64_t)(uintptr_t)g_alias > UINT64_C(1) << 39) LOG("[mem] the heap and stacks reach past 2^39, which a Switch's addresses never do: a crash on a cut-off pointer points here (DM_ALIAS_SIZE=<profile's mem_alias> keeps them lower)");
    const char *aw = getenv("DM_ALIAS_WINDOWS");
    if (aw && atoi(aw) > 0) { pthread_t th; if (!pthread_create(&th, NULL, alias_windows_thread, (void *)(uintptr_t)atoi(aw))) pthread_detach(th); }
    const char *rf = getenv("DM_REGIONS");
    if (rf && *rf) { pthread_t th; if (!pthread_create(&th, NULL, regions_thread, (void *)rf)) pthread_detach(th); }
}
static void mem_init(void) {
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    pthread_once(&once, mem_init_once);
}

// Application memory pool = the 3285 MB the Switch (4 GB model) gives applications. At startup (main+0x1b66160) the game sets the whole total reported by QueryMemoryInfo as the heap, retrying with 2 MB less on failure,
// and hands the whole block to its own StandardAllocator (main+0x32137a0) -- so heap size = pool − image footprint, it has only as much as the host reports.
// Previously 3 GB was reported here and SetHeapSize never failed: the heap was about 150 MB smaller than on the real device, at the run entry peak the main heap had only about 18 MB left, and under high local load a timing shift made a 128 KB request return null,
// which the guest writes to without a null check (CRASH main+0x1b36138, re-verified after merge with inv_tap).
#define APP_POOL DM_GAME_APP_POOL   // game profile app_pool (Mario 0xCD500000)
// Giant bss (modules with the patch area before the base, patch_nso.py FAR): the image bytes beyond the file part. Used memory was reported as "heap + 64 MB", where the 64 MB covers ordinary modules' code and data (Mario's two modules are about 74 MB together,
// and the heap it opens = pool − 64 MB − 1.75 GB virtual address memory − 1 MB = 0x5be00000, as on hardware); Metroid Dread's main has about 1.8 GB of bss, the engine's static heap, which the Switch counts as used;
// without it the game asks for pool − 64 MB = 3.15 GB of heap
// NROs are left out: their buffers already belong to the game's heap. Counting every offline-mapped NRO's bss made FFX/X-2's used memory exceed its pool before any LoadModule.
static size_t big_bss_bytes(void) { size_t n = 0; for (int i = 0; i < g_nmod; i++) if (!g_mod[i].nro && g_mod[i].patch_off < 0) n += g_mod[i].size - g_mod[i].back_len - g_mod[i].file_image_len; return n; }
static _Atomic int64_t g_alias_mapped;   // bytes mapped in the alias region (page bitmap)
// The used memory beside the heap, one figure: GetInfo's UsedMemorySize is the heap plus this, and SetHeapSize and MapPhysicalMemory charge this against the pool, as Horizon charges a
// request against the pool less the used memory it reports. A game that asks for total − used (the SDK's nninitStartup, Age of Calamity, Monster Hunter Rise) therefore always gets it.
// SetHeapSize charged the rewritten modules' size instead (their patch areas and key pages included), which GetInfo never reported: a game whose modules were larger than mem_used was
// refused the heap the host had just offered (ResultLimitReached; MIO: Memories in Orbit, 68 MB of modules against the default 64 MB, aborted in nninitStartup, GitHub issue #941).
// mem_used only sets what the game sees (its heap size, as on hardware); the host's own module copies (patch areas, key pages) are not the Switch's to count
// Whether MapPhysicalMemory and GetInfo(UsedMemorySize) enforce the application pool limit (Horizon's limit, always on; DM_SVC_NO_MAP_LIMIT disables it for unit tests):
#ifdef DM_SVC_NO_MAP_LIMIT
static int mem_map_limit_on(void) { return 0; }
#else
static int mem_map_limit_on(void) { return 1; }
#endif
static uint64_t used_beside_heap(void) { return (uint64_t)DM_GAME_MEM_USED + big_bss_bytes() + (mem_map_limit_on() ? (uint64_t)atomic_load(&g_alias_mapped) : 0); }

// For memory accounting (memstat.m): the range of the whole guest address space block (base = NULL when not initialized)
void svc_guest_range(uint8_t **base, size_t *size) { *base = g_as; *size = g_reserve; }
void svc_alias_range(uint8_t **base, size_t *size) { *base = g_alias; *size = g_alias_cap; }   // the alias region (GetInfo's), NULL before mem_init

enum { I_CoreMask=0, I_PriorityMask=1, I_AliasAddr=2, I_AliasSize=3, I_HeapAddr=4, I_HeapSize=5,
       I_TotalMem=6, I_UsedMem=7, I_DebuggerAttached=8, I_ResourceLimit=9, I_IdleTick=10, I_RandomEntropy=11,
       I_AslrAddr=12, I_AslrSize=13, I_StackAddr=14, I_StackSize=15, I_SysResTotal=16, I_SysResUsed=17,
       I_ProgramId=18, I_InitProcIdRange=19, I_UserExcAddr=20, I_TotalNonSys=21, I_UsedNonSys=22, I_IsApplication=23, I_FreeThreadCount=24,
       I_ThreadTickCount=25, I_IsSvcPermitted=26, I_IoRegionHint=27, I_AliasExtraSize=28,
       I_RemoteAddr=29, I_RemoteSize=30, I_RemoteUsage0=31, I_RemoteUsage1=32, I_PageSize=33, I_TransferMemoryHint=34,
       I_AddressSpaceSize=36, I_ShadowStackAddr=37, I_ShadowStackSize=38, I_ThreadTickCountDeprecated=0xf0000002u };

static uint8_t g_seen[256];

// Stack destinations and their borrowed sources. Physical alias commits live in
// g_alias_bits. One lock covers memory validation, protections, copying, budgets
// and publication; QueryMemory and used-memory queries take the same snapshot.
// g_map_lock is held over a whole lookup + check + change (and over QueryMemory's reads): map_find's index is only valid under it, since map_del moves the last entry into the freed slot.
// The lock used to cover only the add and the delete, so two threads unmapping at once (stacks of exiting threads) could delete through a stale index and drop another live mapping
#define MAX_MAP 4096
static struct { uint64_t base, size, src; uint32_t state; } g_map[MAX_MAP];
enum { SHARED_MEMORY_STATE = 6, PROCESS_MEMORY_STATE = 0xF };   // ProcessMemory: an exlaunch plugin's view of module code (MapProcessMemory, hle_exl.c), which does not lock its source
static int g_nmap;
static hle_transfer_mapping *g_transfer_mappings;   // in-place service mappings, under g_map_lock
static pthread_mutex_t g_map_lock = PTHREAD_MUTEX_INITIALIZER;
// In-flight stack placements handed out by dm_stack_alloc before the caller's svcMapMemory adds them to g_map:
// prevents concurrent CreateThread / fiber setup from picking the same slot and hitting [RED] MapMemory refused.
// Cleared on svcMapMemory (success or refusal) and used only as a pass-1 avoidance hint so a stale entry never causes OOM.
#define STACK_PENDING_MAX 64
static struct { pthread_t tid; uint64_t base, size; int used; } g_stack_pending[STACK_PENDING_MAX];
static unsigned g_stack_pending_rr;

static void stack_pending_clear(pthread_t tid, uint64_t dst, uint64_t size) {
    for (int i = 0; i < STACK_PENDING_MAX; i++) {
        if (!g_stack_pending[i].used) continue;
        int same_tid = pthread_equal(g_stack_pending[i].tid, tid);
        int overlap = size && dst < g_stack_pending[i].base + g_stack_pending[i].size && g_stack_pending[i].base < dst + size;
        if (same_tid || overlap) g_stack_pending[i].used = 0;
    }
}
static void stack_pending_set(pthread_t tid, uint64_t base, uint64_t size) {
    int slot = -1;
    for (int i = 0; i < STACK_PENDING_MAX; i++) {
        if (g_stack_pending[i].used && pthread_equal(g_stack_pending[i].tid, tid)) { slot = i; break; }
        if (!g_stack_pending[i].used && slot < 0) slot = i;
    }
    if (slot < 0) slot = (int)(g_stack_pending_rr++ % STACK_PENDING_MAX);
    g_stack_pending[slot] = (typeof(g_stack_pending[0])){tid, base, size, 1};
}
// Punch the alias region's host pages that the game gave back before the last sweep and has not mapped again since (g_alias_aged), then age the ones given back since. Under g_map_lock,
// so no MapPhysicalMemory opens a page while it is punched. Called by guest_file_thread every 10 s
static void guest_file_sweep(void) {
    if (!g_gf_punch) return;
    size_t pg = (size_t)getpagesize(), nw = g_alias_cap / pg / 64 + 1;
    pthread_mutex_lock(&g_map_lock);
    for (size_t w = 0; w < nw; w++) {
        uint64_t a = g_alias_aged[w];
        while (a) {   // runs of set bits in the word, each punched as one range
            unsigned b = (unsigned)__builtin_ctzll(a), e = b; while (e < 64 && (a >> e & 1)) e++;
            guest_file_punch((uintptr_t)g_alias + (w * 64 + b) * pg, (uintptr_t)g_alias + (w * 64 + e) * pg);
            a &= e == 64 ? 0 : ~UINT64_C(0) << e;
        }
        g_alias_rel[w] &= ~g_alias_aged[w];
        g_alias_aged[w] = g_alias_rel[w];
    }
    pthread_mutex_unlock(&g_map_lock);
}
// A hole-free read / write of guest heap bytes for the cheat VM (hle_cheats.c): under g_map_lock no concurrent SetHeapSize
// can mprotect the span away between the bounds check and the copy (both hold this same lock), so a live heap address cannot
// turn into a fault while the cheat VM touches it. Both return 0 when every byte was inside the currently opened (readable
// and writable) span, 1 otherwise. The address is the guest heap address the cheat VM computed (heap base + rel + offset register)
int dm_guest_heap_write(uint64_t addr, const void *src, size_t len) {
    pthread_mutex_lock(&g_map_lock);
    int out = !dm_guest_heap_readable(addr, len);
    if (!out) { dm_guest_write_prepare((void *)(uintptr_t)addr, len); memcpy((void *)(uintptr_t)addr, src, len); }
    pthread_mutex_unlock(&g_map_lock);
    return out;
}
int dm_guest_heap_read(uint64_t addr, void *out, size_t len) {
    pthread_mutex_lock(&g_map_lock);
    int bad = !dm_guest_heap_readable(addr, len);
    if (!bad) memcpy(out, (void *)(uintptr_t)addr, len);
    pthread_mutex_unlock(&g_map_lock);
    return bad;
}
static int map_find(uint64_t a, uint64_t n) {       // returns a 1-based index, 0 = no overlap; caller holds g_map_lock
    for (int i = 0; i < g_nmap; i++) if (a < g_map[i].base + g_map[i].size && g_map[i].base < a + n) return i + 1;
    return 0;
}
static void map_add(uint64_t b, uint64_t n, uint64_t src, uint32_t st) {   // caller holds g_map_lock
    if (g_nmap >= MAX_MAP) die("mapping table full");
    g_map[g_nmap++] = (typeof(g_map[0])){b, n, src, st};
}
static void map_del(int i) { g_map[i] = g_map[--g_nmap]; }   // caller holds g_map_lock

// ---- Deterministic stack-region placement (hle_stack_alloc.c) ----
// Horizon gives a 39-bit process a 2 GB stack region, where the SDK's AddressSpaceAllocator probes up to 512 random addresses via QueryMemory with no fallback.
// In the host's compact guest block (256 MB default mem_stack, sized for iOS's 5 GB reservation limit), a few 8 MB Unity worker stacks plus dozens of 1 MB stacks fragment
// random placement until no 8 MB gap remains (issues #1809, #2012; Super Monkey Ball Banana Rumble). Placing stacks deterministically against g_map eliminates random
// fragmentation without shrinking mem_alias: large stacks (>= 2 MB) pack top-down and smaller stacks pack bottom-up so short-lived thread churn does not fragment large-stack room.
typedef struct { uint64_t lo, hi; } stack_span_t;
static int stack_span_cmp(const void *a, const void *b) {
    const stack_span_t *x = a, *y = b;
    if (x->lo != y->lo) return x->lo < y->lo ? -1 : 1;
    return x->hi < y->hi ? -1 : x->hi > y->hi ? 1 : 0;
}
static uint64_t stack_align_up(uint64_t lo, uint64_t align, uint64_t off) {
    uint64_t rem_off = off % align;
    if (lo <= off) return off;
    uint64_t rem = (lo - rem_off) % align;
    if (!rem) return lo;
    uint64_t add = align - rem;
    return lo > UINT64_MAX - add ? 0 : lo + add;
}
static uint64_t stack_align_down(uint64_t hi, uint64_t align, uint64_t off) {
    if (hi < off) return 0;
    return hi - ((hi - (off % align)) % align);
}
// Find a slot [cand, cand + size) in [sb, se) disjoint from sorted, merged occupied spans[0..n-1] with guard bytes free on both sides.
static uint64_t stack_find_gap(const stack_span_t *spans, int n, uint64_t sb, uint64_t se,
                               uint64_t size, uint64_t align, uint64_t off, uint64_t guard, int top_down) {
    if (se <= sb || guard > (se - sb) / 2 || se - sb - 2 * guard < size) return 0;
    uint64_t lo_lim = sb + guard, hi_lim = se - guard;
    if (off > lo_lim) lo_lim = off;
    if (lo_lim > hi_lim || hi_lim - lo_lim < size) return 0;
    if (!top_down) {
        uint64_t cur = lo_lim;
        for (int i = 0; i <= n; i++) {
            uint64_t gap_hi = hi_lim;
            if (i < n) {
                uint64_t edge = spans[i].lo > guard ? spans[i].lo - guard : 0;
                if (edge < gap_hi) gap_hi = edge;
            }
            if (cur <= gap_hi && gap_hi - cur >= size) {
                uint64_t cand = stack_align_up(cur, align, off);
                if (cand && cand <= gap_hi && gap_hi - cand >= size) return cand;
            }
            if (i < n) {
                uint64_t next = spans[i].hi > UINT64_MAX - guard ? UINT64_MAX : spans[i].hi + guard;
                if (next > cur) cur = next;
            }
        }
        return 0;
    }
    uint64_t cur = hi_lim;
    for (int i = n - 1; i >= -1; i--) {
        uint64_t gap_lo = lo_lim;
        if (i >= 0) {
            uint64_t edge = spans[i].hi > UINT64_MAX - guard ? UINT64_MAX : spans[i].hi + guard;
            if (edge > gap_lo) gap_lo = edge;
        }
        if (cur >= size && cur - size >= gap_lo) {
            uint64_t cand = stack_align_down(cur - size, align, off);
            if (cand >= gap_lo && cand <= cur - size) return cand;
        }
        if (i >= 0) {
            uint64_t next = spans[i].lo > guard ? spans[i].lo - guard : 0;
            if (next < cur) cur = next;
        }
    }
    return 0;
}
static uint64_t stack_try_place(uint64_t sb, uint64_t se, uint64_t sz, uint64_t align, uint64_t off,
                                uint64_t guard, int with_pending, int *live_out, uint64_t *bytes_out) {
    static stack_span_t spans[MAX_MAP + STACK_PENDING_MAX];   // caller holds g_map_lock
    int n = 0, live = 0; uint64_t live_bytes = 0;
    for (int i = 0; i < g_nmap; i++) {
        uint64_t lo = g_map[i].base, hi = lo + g_map[i].size;
        if (hi <= sb || lo >= se) continue;
        if (lo < sb) lo = sb;
        if (hi > se) hi = se;
        spans[n++] = (stack_span_t){lo, hi};
        live++; live_bytes += hi - lo;
    }
    if (live_out) *live_out = live;
    if (bytes_out) *bytes_out = live_bytes;
    if (with_pending) {
        pthread_t self = pthread_self();
        for (int i = 0; i < STACK_PENDING_MAX; i++) {
            if (!g_stack_pending[i].used || pthread_equal(g_stack_pending[i].tid, self)) continue;
            uint64_t lo = g_stack_pending[i].base, hi = lo + g_stack_pending[i].size;
            if (hi <= sb || lo >= se) continue;
            if (lo < sb) lo = sb;
            if (hi > se) hi = se;
            spans[n++] = (stack_span_t){lo, hi};
        }
    }
    if (n > 1) {
        qsort(spans, (size_t)n, sizeof spans[0], stack_span_cmp);
        int m = 0;
        for (int i = 1; i < n; i++) {
            if (spans[i].lo <= spans[m].hi) { if (spans[i].hi > spans[m].hi) spans[m].hi = spans[i].hi; }
            else spans[++m] = spans[i];
        }
        n = m + 1;
    }
    int top_down = sz >= (2u << 20);
    size_t pg = (size_t)getpagesize();
    // Prefer host-page (16 KB) alignment when compatible so UnmapMemory reclaims every host page cleanly without edge-page sharing.
    if (!off && align < pg && (pg % align) == 0) {
        uint64_t dst = stack_find_gap(spans, n, sb, se, sz, pg, 0, guard, top_down);
        if (dst) return dst;
    }
    return stack_find_gap(spans, n, sb, se, sz, align, off, guard, top_down);
}
void dm_guest_regions(uint64_t *as, uint64_t *as_n, uint64_t *stack, uint64_t *stack_n) {
    mem_init();
    if (as) *as = (uint64_t)(uintptr_t)g_as;
    if (as_n) *as_n = g_reserve;
    if (stack) *stack = (uint64_t)(uintptr_t)g_stack;
    if (stack_n) *stack_n = g_stack_cap;
}
int dm_stack_region_matches(uint64_t start, uint64_t end) {
    mem_init();
    uint64_t sb = (uintptr_t)g_stack;
    return g_stack && start == sb && end == sb + g_stack_cap;
}
uint64_t dm_stack_alloc(size_t size, size_t align, size_t align_offset, size_t guard_size) {
    mem_init();
    if (!size || size > UINT64_MAX - 0xfff || !align || (align & 0xfff) || (align_offset & 0xfff) || guard_size > UINT64_MAX - 0xfff) return 0;
    uint64_t sz = (size + 0xfffull) & ~0xfffull;
    uint64_t guard = (guard_size + 0xfffull) & ~0xfffull;
    uint64_t sb = (uintptr_t)g_stack, se = sb + g_stack_cap;
    int live = 0; uint64_t live_bytes = 0;
    pthread_mutex_lock(&g_map_lock);
    uint64_t dst = stack_try_place(sb, se, sz, align, align_offset, guard, 1, &live, &live_bytes);
    if (!dst) dst = stack_try_place(sb, se, sz, align, align_offset, guard, 0, &live, &live_bytes);
    if (dst) stack_pending_set(pthread_self(), dst, sz);
    pthread_mutex_unlock(&g_map_lock);
    if (!dst) {
        static _Atomic int nred;
        if (atomic_fetch_add(&nred, 1) < 8)
            LOG("[RED] [mem] stack region full: request %#llx bytes (align %#zx, guard %#llx) in %.1f MB stack region (%d live stacks, %.1f MB mapped)",
                (unsigned long long)sz, align, (unsigned long long)guard, g_stack_cap / 1048576.0, live, live_bytes / 1048576.0);
    }
    return dst;
}

// One bit per 4 KB page of the alias region (mapped = 1): Map sets bits, Unmap clears them; returns the number of pages whose state really changed (signed: positive for Map, negative for Unmap)
static int64_t alias_pages(uint64_t off, uint64_t n, int map) {
    int64_t ch = 0;
    for (uint64_t p = off >> 12, e = (off + n + 0xFFF) >> 12; p < e; ) {
        uint64_t sh = p & 63, k = 64 - sh < e - p ? 64 - sh : e - p, m = (k == 64 ? ~0ull : (1ull << k) - 1) << sh;
        uint64_t old = map ? atomic_fetch_or(&g_alias_bits[p >> 6], m) : atomic_fetch_and(&g_alias_bits[p >> 6], ~m);
        ch += __builtin_popcountll((map ? ~old : old) & m);
        p += k;
    }
    return map ? ch : -ch;
}
// Pages of the range not mapped yet (the bitmap is left alone)
static int64_t alias_unmapped(uint64_t off, uint64_t n) {
    int64_t c = 0;
    for (uint64_t p = off >> 12, e = (off + n + 0xFFF) >> 12; p < e; ) {
        uint64_t sh = p & 63, k = 64 - sh < e - p ? 64 - sh : e - p, m = (k == 64 ? ~0ull : (1ull << k) - 1) << sh;
        c += __builtin_popcountll(~atomic_load(&g_alias_bits[p >> 6]) & m);
        p += k;
    }
    return c;
}

// Word-at-a-time boundaries of the bitmap run containing p (guest page index).
static uint64_t alias_mask(unsigned n) { return n == 64 ? UINT64_MAX : (UINT64_C(1) << n) - 1; }
static uint64_t alias_run_end(uint64_t p, uint64_t end, int mapped) {
    for (uint64_t first = p + 1; first < end;) {
        unsigned shift = first & 63, n = (unsigned)(end - first < 64 - shift ? end - first : 64 - shift);
        uint64_t bits = atomic_load(&g_alias_bits[first >> 6]);
        uint64_t different = (mapped ? ~bits : bits) & (alias_mask(n) << shift);
        if (different) return (first & ~UINT64_C(63)) + __builtin_ctzll(different);
        first += n;
    }
    return end;
}
static void alias_query(uint64_t addr, uint64_t *base, uint64_t *size, int *mapped) {
    uint64_t p = (addr - (uintptr_t)g_alias) >> 12, lo = p;
    *mapped = (atomic_load(&g_alias_bits[p >> 6]) >> (p & 63)) & 1;
    while (lo) {
        uint64_t first = (lo - 1) & ~UINT64_C(63);
        uint64_t bits = atomic_load(&g_alias_bits[first >> 6]);
        uint64_t different = (*mapped ? ~bits : bits) & alias_mask((unsigned)(lo - first));
        if (different) { lo = first + 64 - __builtin_clzll(different); break; }
        lo = first;
    }
    uint64_t hi = alias_run_end(p, g_alias_cap >> 12, *mapped);
    *base = (uintptr_t)g_alias + (lo << 12); *size = (hi - lo) << 12;
}
// Give guest memory back to the system: a fresh inaccessible mapping over [lo, hi), whole host pages. mprotect(PROT_NONE) alone keeps every page resident and dirty, only
// out of phys_footprint, and madvise(MADV_FREE) does nothing to pages that are not writable, though it returns 0 (1 GiB on the Mac: 1,024 MiB still resident and dirty; this: 0).
// A memory pool's no-copy buffer over the range keeps the old pages for the GPU work still using it until the buffer goes. Returns 1 when the range now holds zero pages;
// on failure the range is only inaccessible, with its old bytes.
// With the guest in files (DM_GUEST_FILE), an anonymous mapping over the range would turn it into anonymous memory, which phys_footprint charges again as soon as the game maps
// it back, so the files' range goes PROT_NONE and its blocks are punched out (guest_file_punch): the pages are dropped and the disk gets the room back. A wired page can keep its old
// bytes, so the call returns 0 and alias_initialize zeroes what does not read 0 when they are mapped again
// alias: the range lies in the alias region, where the game maps and unmaps the same ranges every frame (Zelda: about 0.5 GB a second): punching those at once would make every page fault
// in again from a hole; they are only marked (g_alias_rel), and guest_file_sweep punches those still given back after a whole sweep interval. The heap's are punched at once
static int guest_release(uintptr_t lo, uintptr_t hi, int alias) {
    if (g_gf_n) {
        if (mprotect((void *)lo, hi - lo, PROT_NONE)) die("guest_release mprotect %#lx+%#lx errno=%d", (unsigned long)lo, (unsigned long)(hi - lo), errno);
        if (g_gf_punch && !alias) guest_file_punch(lo, hi);
        else if (g_gf_punch) { size_t pg = (size_t)getpagesize(); for (uint64_t h = (lo - (uintptr_t)g_alias) / pg, e = (hi - (uintptr_t)g_alias) / pg; h < e; h++) g_alias_rel[h >> 6] |= UINT64_C(1) << (h & 63); }
        return 0;
    }
    if (mmap((void *)lo, hi - lo, PROT_NONE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0) != MAP_FAILED) return 1;
    static _Atomic int nred; if (atomic_fetch_add(&nred, 1) < 8) LOG("[RED] guest memory %#lx+%#lx not given back (errno %d): it stays resident", (unsigned long)lo, (unsigned long)(hi - lo), errno);
    if (mprotect((void *)lo, hi - lo, PROT_NONE)) die("guest_release mprotect %#lx+%#lx errno=%d", (unsigned long)lo, (unsigned long)(hi - lo), errno);
    return 0;
}
// Zero the 4 KB pages [a, a + n) over the files: one that reads 0 already is left as it is, since reading a hole maps a clean zero page and dirties nothing, where the memset would dirty it and the
// kernel then write zeros back, as it would for all of a range the game mapped and unmapped without touching it
static void guest_zero(uint8_t *a, uint64_t n) {
    for (uint8_t *e = a + n; a < e; a += 4096) {
        uint64_t w[8], any = 0;
        for (size_t i = 0; !any && i < 4096; i += sizeof w) { memcpy(w, a + i, sizeof w); any = w[0] | w[1] | w[2] | w[3] | w[4] | w[5] | w[6] | w[7]; }
        if (any) memset(a, 0, 4096);
    }
}
static void alias_zero(uint64_t p, uint64_t q) {
    if (g_gf_n) guest_zero(g_alias + (p << 12), (q - p) << 12);
    else memset(g_alias + (p << 12), 0, (q - p) << 12);
}
// Initialize holes using the OLD commit bitmap. Fresh anonymous host pages stay
// lazy; after any exposure, even an untouched 4 KiB sibling may hold stale bytes.
static void alias_initialize(uint64_t off, size_t size) {
    size_t pg = (size_t)getpagesize(), ratio = pg >> 12;
    uint64_t end = (off + size) >> 12;
    for (uint64_t p = off >> 12; p < end;) {
        int mapped = (atomic_load(&g_alias_bits[p >> 6]) >> (p & 63)) & 1;
        uint64_t next = alias_run_end(p, end, mapped);
        if (!mapped) {
            uint64_t clear = p;
            for (uint64_t q = p; q < next;) {
                uint64_t host = q / ratio, stop = (host + 1) * ratio;
                if (stop > next) stop = next;
                if (!(g_alias_exposed[host >> 6] & (UINT64_C(1) << (host & 63)))) {
                    if (clear < q) alias_zero(clear, q);
                    clear = stop;
                }
                q = stop;
            }
            if (clear < next) alias_zero(clear, next);
        }
        p = next;
    }
    for (uint64_t h = off / pg, last = (off + size - 1) / pg; h <= last; ++h)
        g_alias_exposed[h >> 6] |= UINT64_C(1) << (h & 63);
}

static int memory_contains(uint64_t base, uint64_t capacity, uint64_t addr, uint64_t size) {
    return addr >= base && size <= capacity && addr - base <= capacity - size;
}
static uint32_t map_arguments(uint64_t dst, uint64_t src, uint64_t size) {
    if ((dst | src) & 0xfff) return 0xCC01;
    if (!size || (size & 0xfff)) return 0xCA01;
    if (size > UINT64_MAX - src || size > UINT64_MAX - dst) return 0xD401;
    return memory_contains((uintptr_t)g_stack, g_stack_cap, dst, size) ? 0 : 0xDC01;
}
static int map_source_borrowed(uint64_t addr, uint64_t size) { // g_map_lock held; nonwrapping ranges
    for (int i = 0; i < g_nmap; ++i)
        if (g_map[i].state != SHARED_MEMORY_STATE && g_map[i].state != PROCESS_MEMORY_STATE && addr < g_map[i].src + g_map[i].size && g_map[i].src < addr + size) return 1;
    return 0;
}
static int map_source_busy(uint64_t addr, uint64_t size) {
    for (const hle_transfer_mapping *m = g_transfer_mappings; m; m = m->next)
        if (addr < m->address + m->size && m->address < addr + size) return 1;
    return map_source_borrowed(addr, size);
}
// Device-shared memory. On Horizon, NVN gives a memory pool's storage to the GPU through nvmap, whose device mapping (svcMapDeviceAddressSpaceAligned, KPageTableBase::LockForMapDeviceAddressSpace)
// sets KMemoryAttribute_DeviceShared on those pages and counts each mapping. UnmapMemory, UnmapPhysicalMemory and a shrinking SetHeapSize refuse ranges with that attribute
// (ResultInvalidCurrentMemory, 0xD401), so the pages stay mapped until the pool is finalized. Without this, the host gave such pages back (guest_release put
// fresh pages under them) while the pool's zero-copy Metal buffer still held the old ones: the CPU then wrote one copy and the GPU read the other. PR #1616 found that on Monster Jam Steel Titans 2,
// whose light-grid compute shaders read stale counts from the pool and hung the GPU. hle_nvn.c registers each pool's storage at nvnMemoryPoolInitialize and removes it at nvnMemoryPoolFinalize;
// a range registered twice (two pools over the same storage) stays shared until both are gone
typedef struct { uint64_t lo, hi; uint32_t n; } dshare_t;
static dshare_t *g_dshare; static int g_ndshare, g_cdshare;
static pthread_mutex_t g_dshare_mu = PTHREAD_MUTEX_INITIALIZER;   // a leaf: taken under g_map_lock by the checks, alone by dm_device_share
void dm_device_share(const void *p, uint64_t size, int share) {
    uint64_t lo = (uintptr_t)p, hi = lo + size;
    if (!size || hi < lo) return;
    pthread_mutex_lock(&g_dshare_mu);
    int i = 0; while (i < g_ndshare && (g_dshare[i].lo != lo || g_dshare[i].hi != hi)) i++;
    if (share) {
        if (i == g_ndshare) {
            if (g_ndshare == g_cdshare) { g_cdshare = g_cdshare ? 2 * g_cdshare : 64; if (!(g_dshare = realloc(g_dshare, (size_t)g_cdshare * sizeof *g_dshare))) die("device-shared range table"); } // NOLINT(bugprone-suspicious-realloc-usage): die aborts on allocation failure
            g_dshare[g_ndshare++] = (dshare_t){lo, hi, 0};
        }
        g_dshare[i].n++;
    } else if (i < g_ndshare) { if (!--g_dshare[i].n) g_dshare[i] = g_dshare[--g_ndshare]; }
    else { static int nred; if (nred++ < 8) LOG("[RED] device-shared memory %#llx+%#llx removed but never registered", (unsigned long long)lo, (unsigned long long)size); }
    pthread_mutex_unlock(&g_dshare_mu);
}
// Whether [addr, addr + size) holds a device-shared page; says which (and what refused it) the first few times
static int device_shared(uint64_t addr, uint64_t size, const char *what) {
    uint64_t lo = 0, hi = 0;
    pthread_mutex_lock(&g_dshare_mu);
    for (int i = 0; i < g_ndshare && !hi; i++) if (addr < g_dshare[i].hi && g_dshare[i].lo < addr + size) { lo = g_dshare[i].lo; hi = g_dshare[i].hi; }
    pthread_mutex_unlock(&g_dshare_mu);
    static _Atomic int nlog;
    if (hi && atomic_fetch_add(&nlog, 1) < 8) LOG("[mem] %s %#llx+%#llx refused: it holds device-shared memory (an NVN memory pool's storage %#llx..%#llx), ResultInvalidCurrentMemory as on Horizon",
                                                  what, (unsigned long long)addr, (unsigned long long)size, (unsigned long long)lo, (unsigned long long)hi);
    return hi != 0;
}
// Loader text/patch seals use 16 KiB boundaries, independently of host page size.
static void module_readonly_run(uint64_t off, uint64_t start, uint64_t end,
                                uint64_t *lo, uint64_t *hi, uint64_t *perm) {
    if (start >= end) return;
    if (off < start) { if (start < *hi) *hi = start; }
    else if (off >= end) { if (end > *lo) *lo = end; }
    else { if (start > *lo) *lo = start; if (end < *hi) *hi = end; *perm &= ~UINT64_C(2); }
}
static void module_data_query(const module_t *m, uint64_t off, uint64_t *lo, uint64_t *hi, uint64_t *perm) {
    module_readonly_run(off, 0, (m->text_end + 0x3fff) & ~UINT64_C(0x3fff), lo, hi, perm);
    if (m->patch_off > 0) module_readonly_run(off, (uint64_t)m->patch_off & ~UINT64_C(0x3fff), m->size, lo, hi, perm);
    if (m->back_len) module_readonly_run(off, m->back_off, m->back_off + m->back_len, lo, hi, perm);
    module_readonly_run(off, m->key_page_off, m->key_page_off + m->key_page_size, lo, hi, perm);
}
static int map_source_backed(uint64_t src, uint64_t size) {
    if (memory_contains((uintptr_t)g_heap, g_heap_cur, src, size)) return 1;
    int dm_ue_heap_owns(uint64_t a, uint64_t n);   // Unreal's heap on a host malloc zone outside the guest block (hle_uemalloc.c): Unreal allocates its threads' stacks there
    if (dm_ue_heap_owns(src, size)) return 1;
    if (memory_contains((uintptr_t)g_alias, g_alias_cap, src, size))
        return !alias_unmapped(src - (uintptr_t)g_alias, size);
    module_t *m = module_of((void *)(uintptr_t)src);
    // Active NRO data is valid backing too (FFX/X-2's launcher allocates thread stacks from its bss). Deactivation below checks borrowers under this same lock before reload can restore it.
    if (!m || !m->loaded || !memory_contains((uintptr_t)m->base, m->size, src, size)) return 0;
    uint64_t lo = m->data_off ? m->data_off : (m->ro_off ? m->ro_off : m->text_end);
    uint64_t hi = m->patch_off > 0 ? (uint64_t)m->patch_off : m->back_len ? m->back_off : m->size;
    uint64_t off = src - (uintptr_t)m->base, perm = 3;
    module_data_query(m, off, &lo, &hi, &perm);
    return perm == 3 && hi >= lo && memory_contains(lo, hi - lo, off, size);
}

static int transfer_source_backed(uintptr_t address, size_t size) {
    pthread_mutex_lock(&g_map_lock);
    int backed = map_source_backed(address, size) && !map_source_busy(address, size);
    pthread_mutex_unlock(&g_map_lock);
    return backed;
}

static int guest_as_range_backed_locked(uint64_t cand, uint64_t len) {
    if (memory_contains((uintptr_t)g_heap, g_heap_cur, cand, len)) return 1;
    int k = map_find(cand, len);
    if (k && memory_contains(g_map[k - 1].base, g_map[k - 1].size, cand, len)) return 1;
    if (memory_contains((uintptr_t)g_alias, g_alias_cap, cand, len) && !alias_unmapped(cand - (uintptr_t)g_alias, len)) return 1;
    return 0;
}

// SDK 0 (36-bit process layout) omits address bits 36+ from HIPC buffer descriptors. Search every h<<36 slot
// overlapping [g_as, g_as + g_reserve) for backed guest memory (live heap, mapped stack/shared memory, or mapped
// alias pages). Returns 1 (*out = resolved) when a single backed candidate matches, 0 (*out = a36) when none does,
// or -1 (*out = 0) when multiple backed candidates share the same low 36 bits (ambiguous).
int dm_guest_as_resolve_36(uint64_t a36, uint64_t size, uint64_t *out) {
    if (out) *out = a36;
    if (!g_as || !g_reserve || !a36 || (a36 >> 36)) return 0;
    uint64_t as_lo = (uintptr_t)g_as, as_hi = as_lo + g_reserve;
    uint64_t h_lo = as_lo >> 36, h_hi = (as_hi - 1) >> 36;
    uint64_t check_len = size ? size : 1;
    int any_in_as = 0;
    for (uint64_t h = h_lo; h <= h_hi; h++) {
        uint64_t cand = a36 | (h << 36);
        if (memory_contains(as_lo, g_reserve, cand, check_len)) { any_in_as = 1; break; }
    }
    if (!any_in_as) return 0;
    uint64_t found = 0, second = 0;
    pthread_mutex_lock(&g_map_lock);
    for (uint64_t h = h_lo; h <= h_hi; h++) {
        uint64_t cand = a36 | (h << 36);
        if (!memory_contains(as_lo, g_reserve, cand, check_len)) continue;
        if (!guest_as_range_backed_locked(cand, check_len)) continue;
        if (!found) found = cand;
        else { second = cand; break; }
    }
    pthread_mutex_unlock(&g_map_lock);
    if (second) {
        static _Atomic int nred;
        if (atomic_fetch_add(&nred, 1) < 8)
            LOG("[RED] [mem] SDK 0 36-bit IPC address %#llx (+%#llx) is ambiguous between backed guest ranges %#llx and %#llx",
                (unsigned long long)a36, (unsigned long long)size, (unsigned long long)found, (unsigned long long)second);
        if (out) *out = 0;
        return -1;
    }
    if (found) {
        if (out) *out = found;
        return 1;
    }
    return 0;
}

int hle_map_transfer_memory(hle_transfer_mapping *mapping, uint32_t handle, uint64_t size, uint32_t owner_perm) {
    hle_transfer_memory memory;
    if (!size || !hle_get_transfer_memory(handle, &memory) || memory.size != size || memory.owner_perm != owner_perm)
        return 0;
    // The client and service share an address space. Keep the original backing in place until the service releases it.
    pthread_mutex_lock(&g_map_lock);
    int backed = map_source_backed(memory.address, memory.size) && !map_source_borrowed(memory.address, memory.size);
    if (backed) {
        if (!mapping->size) {
            mapping->next = g_transfer_mappings;
            g_transfer_mappings = mapping;
        }
        mapping->address = memory.address;
        mapping->size = memory.size;
    }
    pthread_mutex_unlock(&g_map_lock);
    return backed;
}

void hle_unmap_transfer_memory(hle_transfer_mapping *mapping) {
    pthread_mutex_lock(&g_map_lock);
    if (mapping->size) {
        hle_transfer_mapping **link = &g_transfer_mappings;
        while (*link != mapping) link = &(*link)->next;
        *link = mapping->next;
        *mapping = (hle_transfer_mapping){0};
    }
    pthread_mutex_unlock(&g_map_lock);
}
int svc_nro_deactivate(module_t *m) {
    pthread_mutex_lock(&g_map_lock);
    uint64_t base = (uintptr_t)m->base;
    int busy = map_source_busy(base, m->size);
    if (!busy) m->loaded = 0;
    pthread_mutex_unlock(&g_map_lock);
    return !busy;
}
static void map_source_query(uint64_t addr, uint64_t *base, uint64_t *size, uint32_t *attr, uint64_t *perm) {
    uint64_t lo = *base, remaining = *size; // the final free page can end at 2^64
    for (int i = 0; i < g_nmap; ++i) {
        if (g_map[i].state == SHARED_MEMORY_STATE || g_map[i].state == PROCESS_MEMORY_STATE) continue;
        uint64_t src = g_map[i].src, end = src + g_map[i].size;
        uint64_t lower = lo, upper = remaining;
        if (addr >= src && addr < end) {
            if (src > lower) lower = src;
            if (end - lo < upper) upper = end - lo;
            *attr = 1; *perm = 0; // Locked / IsBorrowed, not PermissionLocked (bit 4)
        } else if (end <= addr && end > lower) lower = end;
        else if (src > addr && src - lo < upper) upper = src - lo;
        remaining = upper - (lower - lo); lo = lower;
    }
    *base = lo; *size = remaining;
}

// Clip an unmapped interval to the regions on either side of the queried address.
static void query_gap_bound(uint64_t addr, uint64_t start, uint64_t end, uint64_t *lo, uint64_t *hi) {
    if (end <= addr && end > *lo) *lo = end;
    if (start > addr && start < *hi) *hi = start;
}

static void query_external_gap(uint64_t addr, uint64_t stack_lo, uint64_t stack_hi, const module_t *inactive,
                               uint64_t *base, uint64_t *size) {
    uint64_t lo = 0, hi = MACH_VM_MAX_ADDRESS;
    uint64_t guest = (uintptr_t)g_as;
    query_gap_bound(addr, guest, guest + g_reserve, &lo, &hi);
    query_gap_bound(addr, stack_lo, stack_hi, &lo, &hi);
    if (dm_exl_rtld_base()) query_gap_bound(addr, dm_exl_rtld_base(), dm_exl_rtld_base() + dm_exl_rtld_size(), &lo, &hi);
    for (int i = 0; i < g_nmod; ++i) {
        const module_t *m = &g_mod[i];
        if (m == inactive || !m->loaded) continue;
        uint64_t start = (uintptr_t)m->base;
        query_gap_bound(addr, start, start + m->size, &lo, &hi);
        if (m->patch_off < 0 && m->patch_len) {
            uint64_t patch = start + m->patch_off;
            query_gap_bound(addr, patch, patch + m->patch_len, &lo, &hi);
        }
    }
    *base = lo;
    *size = hi - lo;
}

// Diagnostic DM_ALIAS_WINDOWS=<window MB>: every 30 s, the mapped memory of each window of that size in the alias region (windows aligned to the size in absolute addresses, counted from the page
// bitmap; windows with nothing mapped are left out). For sizing an allocator that reserves fixed, aligned windows and commits pages from each window's start: Unreal's FMallocBinned3 takes
// 74 pools of 512 MB (Octopath Traveler 0, main+0x9f748)
static void *alias_windows_thread(void *arg) {
    uint64_t win = (uint64_t)(uintptr_t)arg << 20, a0 = (uint64_t)(uintptr_t)g_alias, a1 = a0 + g_alias_cap;
    for (;;) {
        sleep(30);
        char line[8192] = {0}; size_t o = 0; uint64_t tot = 0;
        pthread_mutex_lock(&g_map_lock);
        for (uint64_t w = a0 & ~(win - 1); w < a1 && o < sizeof line - 64; w += win) {
            uint64_t n = 0, p0 = (w > a0 ? w - a0 : 0) >> 12, p1 = ((w + win < a1 ? w + win : a1) - a0) >> 12;
            for (uint64_t p = p0; p < p1; p++) n += atomic_load(&g_alias_bits[p >> 6]) >> (p & 63) & 1;
            if (n) { o += snprintf(line + o, sizeof line - o, " +%#llx:%.1f", (unsigned long long)(w - (a0 & ~(win - 1))), n * 4096 / 1048576.0); tot += n; }
        }
        pthread_mutex_unlock(&g_map_lock);
        LOG("[mem] alias windows of %llu MB (window offset:MB mapped), %.1f MB in all:%s", (unsigned long long)(win >> 20), tot * 4096 / 1048576.0, line);
    }
    return NULL;
}

// ---- Address regions ----
// The SDK's VammManager hands out the alias region as address regions. The rewriter's observation gates in the sdk (patch_nso.py "Address regions", placed by its symbols in any
// build) show each one: its size, where the request returns to in the game (the first return address outside the sdk on the frame chain: the function that asked, or its caller
// when it tail-called the SDK API, whose frame is gone by then), the SDK API it came through (such as StandardAllocator) and its address. With the page bitmaps that gives how much of each region a game uses, which decides how its reservations can fit an iPhone's alias region.
// A region of 256 MB or more is logged when made; DM_REGIONS=<file> writes the live table every 2 s (the NSP script's heap check reads it, with a Switch-sized DM_ALIAS_SIZE)
typedef struct { uint64_t off, size, via; char who[40]; } region_t;   // via: the outermost sdk return address on the way (the SDK API the request came through)
static region_t *g_rgn; static int g_nrgn, g_rgn_cap; static pthread_mutex_t g_rgn_lock = PTHREAD_MUTEX_INITIALIZER;   // grows as needed: Unity 6 takes all its memory as regions
static _Thread_local uint64_t t_rgn_size, t_rgn_via; static _Thread_local char t_rgn_who[40];
// Where a request at an sdk function's entry gate returns to in the game: buf gets "main+0x…", *via the outermost sdk return address on the way (0 = none)
static void guest_caller(const uint64_t *r, char *buf, size_t n, uint64_t *via) {
    // at the function's entry the return address is the x30 the gate block pushed (at the block's sp, regs[99]: x29, x30; entry.S), x30 itself holds the gate's own
    uint64_t lr = ((const uint64_t *)(uintptr_t)r[99])[1], fp = r[29]; module_t *m = module_of((void *)(uintptr_t)lr);
    *via = 0;
    for (int i = 0; i < 32 && m && !strcmp(m->name, "sdk"); i++) {
        *via = lr - (uint64_t)(uintptr_t)m->base;   // AArch64 frame records: [fp] = the caller's fp, [fp + 8] = its return address
        uint64_t rec[2]; vm_size_t got = 0;   // read safely: static constructors run on the host's main thread, whose stack is outside the guest block
        if (!fp || (fp & 15) || vm_read_overwrite(mach_task_self(), (vm_address_t)fp, sizeof rec, (vm_address_t)rec, &got) || got != sizeof rec) break;
        lr = rec[1]; fp = rec[0]; m = module_of((void *)(uintptr_t)lr);
    }
    if (m) snprintf(buf, n, "%s+%#llx", m->name, (unsigned long long)(lr - (uint64_t)(uintptr_t)m->base));
    else snprintf(buf, n, "%#llx", (unsigned long long)lr);
}
static void region_ask(uint64_t *r, int param) {
    (void)param;
    t_rgn_size = r[2]; guest_caller(r, t_rgn_who, sizeof t_rgn_who, &t_rgn_via);
}
static void region_got(uint64_t *r, int param) {
    mem_init();
    uint64_t a = param >= 0 && param < 31 ? r[param] : 0, ab = (uint64_t)(uintptr_t)g_alias;
    if (a < ab || a - ab >= g_alias_cap) return;
    pthread_mutex_lock(&g_rgn_lock);
    if (g_nrgn == g_rgn_cap) {
        region_t *t = realloc(g_rgn, sizeof *t * (size_t)(g_rgn_cap ? 2 * g_rgn_cap : 256));
        if (t) { g_rgn = t; g_rgn_cap = g_rgn_cap ? 2 * g_rgn_cap : 256; }
    }
    int kept = g_nrgn < g_rgn_cap;
    if (kept) { g_rgn[g_nrgn].off = a - ab; g_rgn[g_nrgn].size = t_rgn_size; g_rgn[g_nrgn].via = t_rgn_via; memcpy(g_rgn[g_nrgn].who, t_rgn_who, sizeof t_rgn_who); g_nrgn++; }
    pthread_mutex_unlock(&g_rgn_lock);
    if (!kept) { static _Atomic int once; if (!atomic_fetch_add(&once, 1)) LOG("[RED] address region table: out of memory at %d regions, later ones are not in it", g_nrgn); }
    if (t_rgn_size >= 0x10000000) LOG("[mem] address region %.2f GB at alias +%.2f GB, returning to %s", t_rgn_size / 1073741824.0, (a - ab) / 1073741824.0, t_rgn_who);
}
static void region_free(uint64_t *r, int param) {
    (void)param;
    uint64_t off = r[1] - (uint64_t)(uintptr_t)g_alias;
    pthread_mutex_lock(&g_rgn_lock);
    for (int i = 0; i < g_nrgn; i++) if (g_rgn[i].off == off) { g_rgn[i] = g_rgn[--g_nrgn]; break; }
    pthread_mutex_unlock(&g_rgn_lock);
}
// ---- StandardAllocator's address space ----
// With virtual address memory, StandardAllocator::Initialize(nullptr, size) takes a region of size from the alias region and lays its heap out over all of it (CentralHeap), and
// games pass sizes made for the Switch's 64 GB alias region: Pokémon Legends: Z-A 12 GB, Pokémon Scarlet 12 GB, Paper Mario: The Thousand-Year Door 62 GB, Absolum 40 GB. Where the
// size is more than the alias region has room for, the request would fail (an nn::diag abort in nninitStartup), so the gate at the function's entry (patch_nso.py) gives it the room
// instead: the alias region less the regions already made (at least the SDK's 62 MB node area) and 256 MB for regions made later, in 32 MB steps; the profile key stdalloc_cap sets
// it instead (Absolum's .NET garbage collector takes 1.5 GB after it). The SDK lays the region out from that size, so it holds; the pool, not the region, bounds what the heap
// can map. A workaround for the iPhone's address space, not the game: with room for the request (the Mac's 64 GB) nothing changes. Found by symbol in every sdk
#define STDALLOC_LATER 0x10000000ull
// What the alias region has room for in one more region: past the end of the regions made so far, less STDALLOC_LATER for those made later, in 32 MB steps (0 = none)
static uint64_t alias_room(void) {
    mem_init();
    uint64_t reach = 0x3e00000;   // the node area with the SDK-wide cut (sdk_patches.py); a build without it keeps 1 GB, and a 12 GB request fails there as before
    pthread_mutex_lock(&g_rgn_lock);
    for (int i = 0; i < g_nrgn; i++) if (g_rgn[i].off + g_rgn[i].size > reach) reach = g_rgn[i].off + g_rgn[i].size;
    pthread_mutex_unlock(&g_rgn_lock);
    return g_alias_cap > reach + STDALLOC_LATER ? (g_alias_cap - reach - STDALLOC_LATER) & ~0x1ffffffull : 0;
}
static void stdalloc_init(uint64_t *r, int param) {
    (void)param;
    if (r[1]) return;   // a heap over memory the game passes in: no address region
    uint64_t cap = DM_GAME_STDALLOC_CAP ? DM_GAME_STDALLOC_CAP : alias_room();
    if (!cap || r[2] <= cap) return;
    char who[40]; uint64_t via; guest_caller(r, who, sizeof who, &via);
    LOG("[mem] StandardAllocator::Initialize(nullptr, %.2f GB) returning to %s: %.2f GB of address space, %s", r[2] / 1073741824.0, who, cap / 1073741824.0,
        DM_GAME_STDALLOC_CAP ? "the profile's stdalloc_cap" : "what the alias region has room for (the profile key stdalloc_cap sets it)");
    r[2] = cap;
}
// ---- Unreal's engine region ----
// Unreal Engine 4 / 5's nninitStartup reserves one address region for the engine, which the engine hands out itself: 62 GB by default (16 GB in Unreal Engine 4.18), made for the
// Switch's 64 GB alias region. The rewriter's gate on the store of its size right before the reservation (dm/tools/ue_region.py, in any Unreal main) gives it what the alias region
// has room for, as StandardAllocator's gate above: the size variable (the register the gate number names) and the request (x1) both take it, so the engine lays the region out from
// the size it got. -SwitchVirtualAddressSpaceSize= gives a size too, but UE 4.26 then skips the reservation (Pikmin 4); a smaller size given that way stays. A workaround for the
// iPhone's address space, not the game: with room for the request (the Mac's 64 GB) nothing changes
static void ue_region(uint64_t *r, int param) {
    if (param < 1 || param > 28 || param == 18) return;
    uint64_t cap = alias_room();
    if (!cap || r[param] <= cap) return;
    LOG("[mem] Unreal's engine region: %.2f GB asked, %.2f GB of address space, what the alias region has room for", r[param] / 1073741824.0, cap / 1073741824.0);
    r[param] = r[1] = cap;
}
// ---- Snowdrop's three-pool page allocator ----
// Snowdrop's constructor reserves one 12 GB region (4 GB large + 4 GB 512 KB + 4 GB 64 KB) and initializes the large allocator with a 65,536-page (4 GB) limit.
// Mac (64 GB alias) and entitled iOS (16 GB alias) hold the untouched 12 GB layout, where no pool can outgrow 4 GB against the 3.21 GB application pool. When the alias
// region cannot hold 12 GB (unentitled iOS's 4.375 GB, DM_ALIAS_SIZE, or region_check's DM_KEEP_ALIAS_CUTS=1), shrink the three stored range fields ([xS + field .. +0x10]:
// 64 KB, 512 KB, large), the reservation/end registers (x0, xB) and the large allocator's page count (w5) together to the profile's snowdrop_pools (default 2048 512 1280 MB).
#ifndef DM_GAME_SNOWDROP_LARGE
#define DM_GAME_SNOWDROP_LARGE (2048ull << 20)
#define DM_GAME_SNOWDROP_512K  (512ull << 20)
#define DM_GAME_SNOWDROP_64K   (1280ull << 20)
#endif
#define SNOWDROP_POOL_ORIG  UINT64_C(0x100000000)   // 4 GB per range
#define SNOWDROP_TOTAL_ORIG UINT64_C(0x300000000)   // 12 GB combined
static _Atomic uint64_t g_snowdrop_large_pages = SNOWDROP_POOL_ORIG >> 16;   // 65,536 pages (4 GB)
static void snowdrop_pools(uint64_t *r, int param) {
    unsigned xs = (unsigned)param & 31u, xb = ((unsigned)param >> 5) & 31u;
    size_t field = (size_t)((unsigned)param >> 10) << 3;
    if (xs < 19 || xs > 28 || xb < 19 || xb > 28) die("OBS_SNOWDROP_POOLS bad registers xs=%u xb=%u", xs, xb);
    const char *keep = getenv("DM_KEEP_ALIAS_CUTS");
    int force_compact = keep && *keep && strcmp(keep, "0") != 0;
    uint64_t room = alias_room();
    if (!force_compact && room >= SNOWDROP_TOTAL_ORIG) {
        r[0] = r[xb] = SNOWDROP_TOTAL_ORIG;
        atomic_store(&g_snowdrop_large_pages, SNOWDROP_POOL_ORIG >> 16);
        LOG("[mem] Snowdrop three-pool allocator: keeping native 12.00 GB (4 + 4 + 4 GB; %.2f GB alias room)", room / 1073741824.0);
        return;
    }
    uint64_t *sizes = (uint64_t *)(uintptr_t)(r[xs] + field);
    if (sizes[0] != SNOWDROP_POOL_ORIG || sizes[1] != SNOWDROP_POOL_ORIG || sizes[2] != SNOWDROP_POOL_ORIG) {
        LOG("[RED] [mem] Snowdrop three-pool allocator fields at +%#zx do not hold 4 GB (%#llx %#llx %#llx); keeping native 12.00 GB",
            field, (unsigned long long)sizes[0], (unsigned long long)sizes[1], (unsigned long long)sizes[2]);
        r[0] = r[xb] = SNOWDROP_TOTAL_ORIG;
        atomic_store(&g_snowdrop_large_pages, SNOWDROP_POOL_ORIG >> 16);
        return;
    }
    uint64_t large = DM_GAME_SNOWDROP_LARGE, p512 = DM_GAME_SNOWDROP_512K, p64 = DM_GAME_SNOWDROP_64K;
    uint64_t total = large + p512 + p64;
    sizes[0] = p64; sizes[1] = p512; sizes[2] = large;
    r[0] = r[xb] = total;
    atomic_store(&g_snowdrop_large_pages, large >> 16);
    LOG("[mem] Snowdrop three-pool allocator: %.2f GB (large %llu MB, 512 KB %llu MB, 64 KB %llu MB; %.2f GB alias room%s)",
        total / 1073741824.0, (unsigned long long)(large >> 20), (unsigned long long)(p512 >> 20), (unsigned long long)(p64 >> 20),
        room / 1073741824.0, force_compact ? ", DM_KEEP_ALIAS_CUTS" : "");
}
static void snowdrop_pages(uint64_t *r, int param) {
    (void)param;
    r[5] = atomic_load(&g_snowdrop_large_pages);
}
// ---- Monolith's 60 GB allocator ----
// Monolith's Switch 2 games (Xenoblade Chronicles 2, 3, X) pass 60 GB (0xf00000000) in x0 to their allocator initializer, which reserves that region via nn::os::AllocateAddressRegion,
// probes physical memory in 1 MB steps up to that size, stores it as the container's capacity, and bumps a 4 GB + 128 KB first arena inside it. Mac (128 GB Switch 2 alias) keeps the
// untouched 60 GB per container (XC2 SW2 calls it twice, reserving 120 GB). On entitled iOS (16 GB probed alias for single-container games, 34 GB alias for XC2 SW2's two containers),
// OBS_MONOLITH_REGION replaces mov x0,#0xf00000000 without replaying it and sizes each container from alias_room() divided across the remaining call sites, keeping the 4 GB first arena
// untouched and leaving STDALLOC_LATER (256 MB) for the separate 64 MB region.
#define MONOLITH_REGION_ORIG UINT64_C(0xf00000000)   // 60 GB
#define MONOLITH_FIRST_ARENA UINT64_C(0x100020000)   // 4 GB + 128 KB
static _Atomic int g_monolith_calls;
static _Atomic uint64_t g_monolith_reserved;
static void monolith_region(uint64_t *r, int param) {
    int total = param > 0 ? param : 1;
    int idx = atomic_fetch_add(&g_monolith_calls, 1);
    int remaining = total > idx ? total - idx : 1;
    uint64_t room = alias_room();
    // Fallback if SDK region gates did not record earlier containers in g_rgn (e.g. unit tests or unrecognized SDK).
    if (idx > 0) {
        pthread_mutex_lock(&g_rgn_lock);
        int nrgn = g_nrgn;
        pthread_mutex_unlock(&g_rgn_lock);
        if (nrgn == 0) {
            uint64_t prev = atomic_load(&g_monolith_reserved);
            room = room > prev ? (room - prev) & ~0x1ffffffull : 0;
        }
    }
    if (room >= MONOLITH_REGION_ORIG * (uint64_t)remaining) {
        r[0] = MONOLITH_REGION_ORIG;
        atomic_fetch_add(&g_monolith_reserved, MONOLITH_REGION_ORIG);
        LOG("[mem] Monolith allocator region: keeping native 60.00 GB (container %d/%d, %.2f GB alias room)",
            idx + 1, total, room / 1073741824.0);
        return;
    }
    uint64_t cap = (room / (uint64_t)remaining) & ~0x1ffffffull;
    if (cap > MONOLITH_REGION_ORIG) cap = MONOLITH_REGION_ORIG;
    if (cap <= MONOLITH_FIRST_ARENA + (256ULL << 20))
        LOG("[RED] [mem] Monolith allocator region: %.2f GB alias room (%d container%s -> %.2f GB each) leaves too little room beyond the 4.00 GB first arena (requires increased-memory-limit on iOS or a larger DM_ALIAS_SIZE)",
            room / 1073741824.0, total, total == 1 ? "" : "s", cap / 1073741824.0);
    else if (mem_map_limit_on() && cap <= DM_GAME_APP_POOL)
        LOG("[RED] [mem] Monolith allocator region: %.2f GB does not exceed the %.2f GB application pool (the startup physical-memory probe needs more alias room)",
            cap / 1073741824.0, DM_GAME_APP_POOL / 1073741824.0);
    if (!cap) {
        r[0] = MONOLITH_REGION_ORIG;
        return;
    }
    r[0] = cap;
    atomic_fetch_add(&g_monolith_reserved, cap);
    LOG("[mem] Monolith allocator region: 60.00 GB asked -> %.2f GB of address space (container %d/%d, %.2f GB alias room)",
        cap / 1073741824.0, idx + 1, total, room / 1073741824.0);
}
// ---- Switch 2 RE Engine virtual allocator (32 GB) and GPU pool budget cap (16 GB) ----
// Switch 2 RE Engine titles (Resident Evil Village, Resident Evil Requiem, PRAGMATA, Resident Evil 7, Devil May Cry 5, Monster Hunter Stories 3)
// reserve a 32 GB virtual-allocator region and a ~6.3-6.9 GB GPU pool computed by two QueryMemoryInfo functions clamping min(avail, 16 GB) to 4 MB
// (startup precomputed QMI fn 1 runs before the VA reservation; on-demand QMI fn 2 runs after). OBS_RE_ENGINE_REGION replaces all three mov loads
// without replaying them (param = reg | (is_gpu_cap << 5)) and decides both limits once from the initial alias_room():
//   - Mac / large alias (room >= 32 GB + app_pool, unless DM_KEEP_ALIAS_CUTS=1): untouched 32 GB VA and 16 GB GPU cap.
//   - Compact / unentitled iOS (4.375 GB alias or DM_KEEP_ALIAS_CUTS=1): 1.25 GB VA and 2.75 GB GPU cap (+4.14 GB reach).
//   - Entitled iOS / intermediate alias (e.g. 16 GB probed alias, room ~15.69 GB): split alias_room() (~7/15 to GPU cap aligned to 4 MB, clamped
//     to [2.75 GB, app_pool] and restored to 16 GB once it reaches app_pool; remainder to VA aligned to 32 MB, clamped to [1.25 GB, 32 GB]).
//     Inside 16 GB entitled iOS with 9 GB app_pool this gives 8.34 GB VA and a 7.32 GB GPU cap (above every title's native 6.27-6.92 GB).
#define RE_ENGINE_VA_ORIG      UINT64_C(0x800000000)   // 32 GB
#define RE_ENGINE_GPU_ORIG     UINT64_C(0x400000000)   // 16 GB
#define RE_ENGINE_VA_COMPACT   UINT64_C(0x50000000)    // 1.25 GB
#define RE_ENGINE_GPU_COMPACT  UINT64_C(0xb0000000)    // 2.75 GB
#define RE_ENGINE_COMPACT_ROOM UINT64_C(0x108000000)   // 4.125 GB (covers 4.375 GB alias room = 4.0625 GB)
static _Atomic uint64_t g_re_va_size;
static _Atomic uint64_t g_re_gpu_cap;
static void re_engine_region(uint64_t *r, int param) {
    unsigned reg = (unsigned)param & 31u;
    int is_gpu = ((unsigned)param >> 5) & 1;
    if (reg > 28 || reg == 18) die("OBS_RE_ENGINE_REGION bad register x%u", reg);
    uint64_t va = atomic_load_explicit(&g_re_va_size, memory_order_acquire);
    uint64_t gpu = atomic_load_explicit(&g_re_gpu_cap, memory_order_acquire);
    if (!va) {
        const char *keep = getenv("DM_KEEP_ALIAS_CUTS");
        int force_compact = keep && *keep && strcmp(keep, "0") != 0;
        uint64_t room = alias_room();
        uint64_t pool_bound = (uint64_t)DM_GAME_APP_POOL;
        if (!pool_bound || pool_bound > RE_ENGINE_GPU_ORIG) pool_bound = RE_ENGINE_GPU_ORIG;
        if (!force_compact && room >= RE_ENGINE_VA_ORIG + pool_bound) {
            va = RE_ENGINE_VA_ORIG;
            gpu = RE_ENGINE_GPU_ORIG;
        } else if (force_compact || room <= RE_ENGINE_COMPACT_ROOM) {
            va = RE_ENGINE_VA_COMPACT;
            gpu = RE_ENGINE_GPU_COMPACT;
        } else {
            uint64_t gpu_share = ((room * 7) / 15) & ~UINT64_C(0x3fffff);
            if (gpu_share < RE_ENGINE_GPU_COMPACT) gpu_share = RE_ENGINE_GPU_COMPACT;
            if (gpu_share >= pool_bound) {
                gpu = RE_ENGINE_GPU_ORIG;
                gpu_share = pool_bound;
            } else {
                gpu = gpu_share;
            }
            va = room > gpu_share ? ((room - gpu_share) & ~UINT64_C(0x1ffffff)) : RE_ENGINE_VA_COMPACT;
            if (va < RE_ENGINE_VA_COMPACT) va = RE_ENGINE_VA_COMPACT;
            if (va > RE_ENGINE_VA_ORIG) va = RE_ENGINE_VA_ORIG;
        }
        uint64_t expect = 0;
        // Publish gpu before va with release ordering so concurrent readers seeing va != 0 always read the decided gpu.
        pthread_mutex_lock(&g_rgn_lock);
        if (!atomic_load_explicit(&g_re_va_size, memory_order_relaxed)) {
            atomic_store_explicit(&g_re_gpu_cap, gpu, memory_order_relaxed);
            atomic_store_explicit(&g_re_va_size, va, memory_order_release);
            expect = 1;
        } else {
            va = atomic_load_explicit(&g_re_va_size, memory_order_acquire);
            gpu = atomic_load_explicit(&g_re_gpu_cap, memory_order_relaxed);
        }
        pthread_mutex_unlock(&g_rgn_lock);
        if (expect) {
            if (va == RE_ENGINE_VA_ORIG && gpu == RE_ENGINE_GPU_ORIG)
                LOG("[mem] RE Engine Switch 2 allocator: keeping native 32.00 GB VA and 16.00 GB GPU cap (%.2f GB alias room)",
                    room / 1073741824.0);
            else
                LOG("[mem] RE Engine Switch 2 allocator: %.2f GB VA and %.2f GB GPU cap (%.2f GB alias room%s)",
                    va / 1073741824.0, gpu / 1073741824.0, room / 1073741824.0,
                    force_compact ? ", DM_KEEP_ALIAS_CUTS" : "");
        }
    }
    r[reg] = is_gpu ? gpu : va;
}
__attribute__((constructor)) static void regions_attach(void) {
    gate_obs_set(OBS_REGION_ASK, region_ask); gate_obs_set(OBS_REGION_GOT, region_got); gate_obs_set(OBS_REGION_FREE, region_free);
    gate_obs_set(OBS_STDALLOC_INIT, stdalloc_init); gate_obs_set(OBS_UE_REGION, ue_region);
    gate_obs_set(OBS_SNOWDROP_POOLS, snowdrop_pools); gate_obs_set(OBS_SNOWDROP_PAGES, snowdrop_pages);
    gate_obs_set(OBS_MONOLITH_REGION, monolith_region);
    gate_obs_set(OBS_RE_ENGINE_REGION, re_engine_region);
}
// Pages set in a bitmap's bits [lo, hi), a word at a time: a 62 GB region is 16 million pages, counted under g_map_lock, which every MapPhysicalMemory takes
static uint64_t bits_set(_Atomic uint64_t *b, uint64_t lo, uint64_t hi) {
    uint64_t n = 0;
    for (; lo < hi && (lo & 63); lo++) n += atomic_load(&b[lo >> 6]) >> (lo & 63) & 1;
    for (; lo + 64 <= hi; lo += 64) n += (uint64_t)__builtin_popcountll(atomic_load(&b[lo >> 6]));
    for (; lo < hi; lo++) n += atomic_load(&b[lo >> 6]) >> (lo & 63) & 1;
    return n;
}
// The first and last bit set in [lo, hi) (-1 when none), skipping empty words
static void bits_span(const uint64_t *b, uint64_t lo, uint64_t hi, int64_t *first, int64_t *last) {
    *first = *last = -1;
    for (uint64_t i = lo; i < hi; ) {
        uint64_t w = b[i >> 6] >> (i & 63);
        if (!w) { i = (i | 63) + 1; continue; }
        i += (uint64_t)__builtin_ctzll(w);
        if (i >= hi) break;
        if (*first < 0) *first = (int64_t)i;
        *last = (int64_t)i; i++;
    }
}
// The table: alias offset, size, where the request returns to, bytes mapped now (4 KB pages), the part ever opened (host pages: from its first to its last, region-relative),
// the sdk offset it came through
static void *regions_thread(void *arg) {
    const char *path = arg; char tmp[1024]; snprintf(tmp, sizeof tmp, "%s.partial", path);
    uint64_t hpg = (uint64_t)getpagesize();
    for (;;) {
        FILE *f = fopen(tmp, "w");
        if (f) {
            fprintf(f, "# alias region %#llx; offset\tsize\treturns to\tmapped\tfirst opened\tend of the last opened (region-relative; - = none)\tvia (sdk offset)\n", (unsigned long long)g_alias_cap);
            pthread_mutex_lock(&g_rgn_lock); int n = g_nrgn; region_t *t = malloc(sizeof *t * (size_t)(n ? n : 1)); if (t && n) memcpy(t, g_rgn, sizeof *t * (size_t)n); pthread_mutex_unlock(&g_rgn_lock);
            pthread_mutex_lock(&g_map_lock);
            for (int i = 0; t && i < n; i++) {
                uint64_t lo = t[i].off, hi = t[i].off + t[i].size > g_alias_cap ? g_alias_cap : t[i].off + t[i].size, mapped = bits_set(g_alias_bits, lo >> 12, hi >> 12);
                int64_t first, last; bits_span(g_alias_exposed, lo / hpg, (hi + hpg - 1) / hpg, &first, &last);
                char fo[24] = "-", lo2[24] = "-";
                if (first >= 0) { snprintf(fo, sizeof fo, "%#llx", (unsigned long long)((uint64_t)first * hpg > lo ? (uint64_t)first * hpg - lo : 0));
                                  snprintf(lo2, sizeof lo2, "%#llx", (unsigned long long)((uint64_t)(last + 1) * hpg - lo)); }
                fprintf(f, "%#llx\t%#llx\t%s\t%#llx\t%s\t%s\t%#llx\n", (unsigned long long)t[i].off, (unsigned long long)t[i].size, t[i].who, (unsigned long long)mapped * 4096, fo, lo2,
                        (unsigned long long)t[i].via);
            }
            pthread_mutex_unlock(&g_map_lock); free(t);
            fclose(f); rename(tmp, path);
        }
        sleep(2);
    }
    return NULL;
}

int svc_thread(int num, uint64_t *regs);   // hle_thread.c: thread and synchronization kind

uint64_t svc_dispatch(int num, uint64_t *regs, uint64_t orig_addr) {
    { void hlecount_svc(int); hlecount_svc(num); }   // DM_HLECOUNT: svc counts by number
    mem_init();
    if (svc_thread(num, regs)) return regs[0];
    switch (num) {
    case 0x01: {  // SetHeapSize(out_addr*, size)  → x1 = heap base
        size_t size = regs[1];
        // Larger than the heap region: ResultOutOfMemory (0xD001), as Horizon's KPageTable::SetHeapSize returns. nn::os::SetMemoryHeapSize turns only that, 103 and LimitReached into
        // os::ResultOutOfMemory and aborts on anything else; Donkey Kong Country: Tropical Freeze finds its heap size by a binary search between 3 and 6 GB, which needs the error back
        if (size > g_heap_cap) { LOG("SetHeapSize OOM: req %#zx > cap %#zx", size, g_heap_cap); regs[0] = 0xD001; return 0; }
        pthread_mutex_lock(&g_map_lock);
        size_t previous = g_heap_cur;
        if (size < previous && (map_source_busy((uintptr_t)g_heap + size, previous - size) || device_shared((uintptr_t)g_heap + size, previous - size, "SetHeapSize shrinking over"))) {
            pthread_mutex_unlock(&g_map_lock); regs[0] = 0xD401; return 0;
        }
        uint64_t used = used_beside_heap();
        if (used > APP_POOL || size > APP_POOL - used) {   // ResultLimitReached: more than the total less the used memory GetInfo reports; games retry in 2 MB decrements
            // Logged once (Mario's retries would repeat it)
            static int once; if (!once++) LOG("[mem] SetHeapSize %#zx > app pool %#llx less used memory %#llx", size, (unsigned long long)APP_POOL, (unsigned long long)used);
            pthread_mutex_unlock(&g_map_lock); regs[0] = 0x10801; return 0;
        }
        int rc = 0;
        if (size > g_heap_cur) rc = mprotect(g_heap + g_heap_cur, size - g_heap_cur, PROT_READ | PROT_WRITE);
        else if (size < g_heap_cur) (void)guest_release((uintptr_t)g_heap + size, (uintptr_t)g_heap + g_heap_cur, 0);
        if (rc) die("SetHeapSize mprotect failed: req=%#zx errno=%d", size, errno);
        // With the guest in files a heap given back kept its old bytes (guest_release): one that grows back over them reads 0 there, as the fresh mapping reads without the files
        size_t seen = atomic_load_explicit(&g_heap_seen, memory_order_relaxed);
        if (size > g_heap_cur && seen > g_heap_cur && g_gf_n) guest_zero(g_heap + g_heap_cur, (size < seen ? size : seen) - g_heap_cur);
        if (size > seen) atomic_store_explicit(&g_heap_seen, size, memory_order_relaxed);
        if (g_flag.svc) LOG("SetHeapSize %#zx -> base %p mprotect=%d errno=%d", size, g_heap, rc, errno);
        else if (size > g_heap_cur) LOG("[mem] heap %.2f GB (heap region %.2f GB)", size / 1073741824.0, g_heap_cap / 1073741824.0);
        g_heap_cur = size;
        pthread_mutex_unlock(&g_map_lock);
        regs[0] = 0; regs[1] = (uint64_t)g_heap; return 0;
    }
    case 0x02: case 0x03: { // Permission/attribute stubs must not modify a borrowed source.
        uint64_t addr = regs[0], size = regs[1];
        pthread_mutex_lock(&g_map_lock);
        int busy = size > UINT64_MAX - addr || (size && map_source_busy(addr, size));
        pthread_mutex_unlock(&g_map_lock);
        regs[0] = busy ? 0xD401 : 0; return 0;
    }
    case 0x04: {  // MapMemory(dst, src, size): when creating a thread the SDK moves the stack on the heap into the stack region
        uint64_t dst = regs[0], src = regs[1], size = regs[2];
        uint32_t result = map_arguments(dst, src, size);
        if (result) { regs[0] = result; return 0; }
        pthread_mutex_lock(&g_map_lock);
        if (map_find(dst, size) || map_source_busy(src, size) || !map_source_backed(src, size)) result = 0xD401;
        else if (g_nmap == MAX_MAP) result = 0xCE01;
        if (result) { stack_pending_clear(pthread_self(), 0, 0); pthread_mutex_unlock(&g_map_lock); regs[0] = result; LOG("[RED] MapMemory refused (%#x): %#llx <- %#llx +%#llx", result, (unsigned long long)dst, (unsigned long long)src, (unsigned long long)size); return 0; }
        // Apple pages are 16K, Horizon pages 4K: the accessible region is extended to a 16K boundary (the extra pages opened are unused pages of the same region, semantics unaffected)
        uint64_t mask = (size_t)getpagesize() - 1;
        uint64_t lo = dst & ~mask, hi = (dst + size + mask) & ~mask;
        if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_WRITE)) die("MapMemory mprotect errno=%d", errno);
        dm_guest_write_prepare((void *)lo, hi - lo);
        memcpy((void *)dst, (void *)src, size);   // move semantics: the source region is not accessed while mapped (Horizon makes it inaccessible)
        map_add(dst, size, src, 0x0B /*MappedMemory*/);
        stack_pending_clear(pthread_self(), dst, size);
        pthread_mutex_unlock(&g_map_lock);
        if (g_flag.svc) LOG("MapMemory %#llx <- %#llx +%#llx", dst, src, size);
        regs[0] = 0; return 0;
    }
    case 0x05: {  // UnmapMemory(dst, src, size): copy the contents back to the source and discard eligible stack pages
        uint64_t dst = regs[0], src = regs[1], size = regs[2];
        uint32_t result = map_arguments(dst, src, size);
        if (result) { regs[0] = result; return 0; }
        pthread_mutex_lock(&g_map_lock);
        int k = map_find(dst, size);
        if (!k || g_map[k - 1].base != dst || g_map[k - 1].size != size || g_map[k - 1].src != src) {
            pthread_mutex_unlock(&g_map_lock); LOG("UnmapMemory does not match a mapping %#llx+%#llx", dst, size); regs[0] = 0xD401; return 0; }
        if (device_shared(dst, size, "UnmapMemory")) { pthread_mutex_unlock(&g_map_lock); regs[0] = 0xD401; return 0; }
        dm_guest_write_prepare((void *)src, size);
        memcpy((void *)src, (void *)dst, size);
        map_del(k - 1);
        // Random stack addresses leave dirty pages throughout the region. Reclaim whole anonymous host pages and preserve any 4 KiB neighbors
        // sharing an edge page. MapMemory reopens reclaimed pages. File-backed stacks retain their backing.
        if (!g_gf_n) {
            uintptr_t mask = (size_t)getpagesize() - 1;
            uintptr_t release_lo = (dst + mask) & ~mask, release_hi = (dst + size) & ~mask;
            if (release_hi > release_lo) (void)guest_release(release_lo, release_hi, 0);
        }
        pthread_mutex_unlock(&g_map_lock);
        regs[0] = 0; return 0;
    }
    // MapProcessMemory(dst, process, src, size) / UnmapProcessMemory(dst, process, src, size): an exlaunch plugin's writable view of module code (hle_exl.c). The view is a copy at dst
    // in the free ASLR region (disjoint from heap, stack and alias); what the plugin changes in it goes into the code on unmap and after each module's DT_INIT. The source stays as it is
    // (PROCESS_MEMORY_STATE: not locked, as on Horizon)
    case 0x74: case 0x75: {
        mem_init();
        uint64_t dst = regs[0], src = regs[2], size = regs[3];
        if ((uint32_t)regs[1] != dm_exl_process_handle) { regs[0] = 0xE401; return 0; }   // InvalidHandle
        if ((dst | src) & 0xfff) { regs[0] = 0xCC01; return 0; }
        if (!size || (size & 0xfff) || size > UINT64_MAX - dst || size > UINT64_MAX - src) { regs[0] = 0xCA01; return 0; }
        // View destination must lie in the guest ASLR region and outside the dedicated heap, stack and alias subregions
        uint64_t dend = dst + size;
        if (!memory_contains((uintptr_t)g_as, g_reserve, dst, size) ||
            (dst < (uintptr_t)g_heap + g_heap_cap && (uintptr_t)g_heap < dend) ||
            (dst < (uintptr_t)g_stack + g_stack_cap && (uintptr_t)g_stack < dend) ||
            (g_alias_cap && dst < (uintptr_t)g_alias + g_alias_cap && (uintptr_t)g_alias < dend)) {
            regs[0] = 0xDC01; return 0;   // InvalidMemoryRegion
        }
        if (!dm_exl_view_source_ok(src, size)) {
            LOG("[RED] %s of %#llx+%#llx: not guest image of one loaded module", num == 0x74 ? "MapProcessMemory" : "UnmapProcessMemory",
                (unsigned long long)src, (unsigned long long)size);
            regs[0] = 0xD401; return 0;
        }
        if (num == 0x74) dm_exl_code_prepare(src);   // prepare writable alias and changed.tsv outside g_map_lock
        pthread_mutex_lock(&g_map_lock);
        int k = map_find(dst, size);
        if (num == 0x75) {
            if (!k || g_map[k - 1].state != PROCESS_MEMORY_STATE || g_map[k - 1].base != dst || g_map[k - 1].size != size || g_map[k - 1].src != src) {
                pthread_mutex_unlock(&g_map_lock); regs[0] = 0xD401; return 0;
            }
            dm_exl_view_remove(dst, src, size);   // sync before removing the mapping so no concurrent map can reuse dst first
            map_del(k - 1);
            if (!g_gf_n) {
                uintptr_t mask = (size_t)getpagesize() - 1;
                uintptr_t release_lo = (dst + mask) & ~mask, release_hi = (dst + size) & ~mask;
                if (release_hi > release_lo) (void)guest_release(release_lo, release_hi, 0);
            }
            pthread_mutex_unlock(&g_map_lock);
            regs[0] = 0; return 0;
        }
        if (k) { pthread_mutex_unlock(&g_map_lock); regs[0] = 0xD401; return 0; }
        if (g_nmap == MAX_MAP) { pthread_mutex_unlock(&g_map_lock); regs[0] = 0xCE01; return 0; }
        uint64_t mask = (size_t)getpagesize() - 1, lo = dst & ~mask, hi = (dst + size + mask) & ~mask;
        if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_WRITE)) die("MapProcessMemory mprotect errno=%d", errno);
        dm_guest_write_prepare((void *)lo, hi - lo);
        memcpy((void *)dst, (void *)src, size);
        if (dm_exl_view_add(dst, src, size)) {
            if (!g_gf_n) {
                uintptr_t release_lo = (dst + mask) & ~mask, release_hi = (dst + size) & ~mask;
                if (release_hi > release_lo) (void)guest_release(release_lo, release_hi, 0);
            }
            pthread_mutex_unlock(&g_map_lock);
            regs[0] = 0xCE01; return 0;
        }
        map_add(dst, size, src, PROCESS_MEMORY_STATE);
        pthread_mutex_unlock(&g_map_lock);
        if (g_flag.svc) LOG("MapProcessMemory %#llx <- %#llx +%#llx", dst, src, size);
        regs[0] = 0; return 0;
    }
    case 0x06: {  // QueryMemory(MemoryInfo* out, PageInfo* pout, addr) → x1 = pageinfo
        uint64_t mi = regs[0], addr = regs[2];
        // MemoryInfo: base(0) size(8) state(0x10) attr(0x14) perm(0x18) ...
        uint8_t *a = (uint8_t *)addr;
        uint64_t base, size, state, perm;
        uint32_t attr = 0;
        int k;
        module_t *mm;
        pthread_mutex_lock(&g_map_lock);   // the registry branches read g_map; the other branches are cheap, so the lock simply spans the whole chain
        uint64_t ab = (uintptr_t)g_alias, ae = ab + g_alias_cap, rb = 0, rn = 0;
        int mapped = 0, in_alias = addr >= ab && addr < ae;
        if (in_alias) alias_query(addr, &rb, &rn, &mapped);
        if (a >= g_heap && a < g_heap + g_heap_cur) { base=(uint64_t)g_heap; size=g_heap_cur; state=5/*Heap*/; perm=3; }
        else if ((k = map_find(addr, 1))) { base=g_map[k-1].base; size=g_map[k-1].size; state=g_map[k-1].state; perm=state == SHARED_MEMORY_STATE ? 1 : 3; }
        else if (in_alias && mapped) { base=rb; size=rn; state=5; perm=3; }
        else if (a >= g_as && a < g_as + g_reserve) {   // free: up to the adjacent mapping/heap boundary
            uint64_t lo = (uint64_t)g_as, hi = (uint64_t)g_as + g_reserve;
            if (a >= g_heap) lo = (uint64_t)g_heap + g_heap_cur;
            else if (hi > (uint64_t)g_heap) hi = (uint64_t)g_heap;
            if (in_alias) {
                if (rb > ab && rb > lo) lo = rb;
                if (rb + rn < ae && rb + rn < hi) hi = rb + rn;
            } else if (g_alias_cap && addr < ab) {
                alias_query(ab, &rb, &rn, &mapped);
                uint64_t edge = mapped ? ab : rb + rn;
                if ((mapped || edge < ae) && edge < hi) hi = edge;
            } else if (g_alias_cap) {
                alias_query(ae - 1, &rb, &rn, &mapped);
                uint64_t edge = mapped ? ae : rb;
                if ((mapped || edge > ab) && edge > lo) lo = edge;
            }
            for (int i = 0; i < g_nmap; i++) {
                uint64_t e = g_map[i].base + g_map[i].size;
                if (e <= addr && e > lo) lo = e;
                if (g_map[i].base > addr && g_map[i].base < hi) hi = g_map[i].base;
            }
            base=lo; size=hi-lo; state=0; perm=0; }
        else if (dm_exl_rtld_query(addr, &base, &size, &state, &perm)) {}   // the stand-in rtld an exlaunch plugin looks for below main (hle_exl.c)
        else if ((mm = module_of(a)) && mm->loaded) {
            // Loaded module: report the regions in Horizon's layout -- code [0, ro) Code+RX, read-only [ro, data) Code+R, data and bss [data, patch area) CodeData+RW.
            // The SDK's C++ exception unwinding (nn::ro::detail::GetExceptionInfo) walks back from the PC over "Code+RX" regions to find the module start, forward over Code then CodeData to find its end, then reads MOD0 at the module start for .eh_frame_hdr.
            // Previously "the 4 KiB page around it, Code+RX" was reported: the backward walk ran on into other memory, found no MOD0 and aborted (Engage's IL2CPP throws a C++ exception for every managed exception).
            // The rewriter's patch area is reported as CodeData+RX: modules sit back to back in the host, and an executable patch area reported as Code+RX would merge the previous module into the backward walk
            // Modules with the patch area before the base (patch_off < 0): the patch area is reported alone as CodeData+RX, and data and bss run to the end of the image, or to a back patch area
            // (patch_nso.py TWO), which is reported as CodeData+RX like a patch area after the image
            uint64_t mb = (uintptr_t)mm->base, off = addr - mb;
            uint64_t ro = mm->ro_off ? mm->ro_off : mm->text_end, da = mm->data_off ? mm->data_off : ro, pa = mm->patch_off > 0 ? (uint64_t)mm->patch_off : mm->back_len ? mm->back_off : mm->size;
            if (addr < mb)     { base = mb + mm->patch_off; size = mm->patch_len; state = 4/*CodeData*/; perm = 5; }
            else if (off < ro) { base = mb;      size = ro;            state = 3/*Code*/;     perm = 5; }
            else if (off < da) { base = mb + ro; size = da - ro;       state = 3/*Code*/;     perm = 1; }
            else if (off < pa) { base = mb + da; size = pa - da;       state = 4/*CodeData*/; perm = 3; }
            else               { base = mb + pa; size = mm->size - pa; state = 4/*CodeData*/; perm = 5; }
            if (state == 4 && perm == 3) {
                uint64_t lo = base - mb, hi = lo + size;
                module_data_query(mm, off, &lo, &hi, &perm);
                base = mb + lo; size = hi - lo;
            }
        }
        else if (addr >= MACH_VM_MAX_ADDRESS) {
            // Horizon describes addresses past the process limit with a reserved block whose end wraps to zero.
            base = MACH_VM_MAX_ADDRESS; size = 0 - base; state = 0x10; perm = 0;
        } else {
            // The address lies in "the current host thread's stack": report the whole stack (state 0xB = stack). When the SDK initializes the main thread record it queries here with the sp at that moment and takes the reported range as the main thread stack;
            // later nn::os::GetCurrentStackInfo asserts that sp is still inside that range and aborts if not. Previously every address outside the guest address space was reported as "the 4 KiB page containing it",
            // so the main thread stack was recorded as one page. Whether the sp at init and a later sp share a page depends on the absolute position of the host stack top, which moves with the total length of environment variables / launch arguments (a different environment occasionally aborts at startup).
            uint64_t top = (uintptr_t)pthread_get_stackaddr_np(pthread_self()), ssz = pthread_get_stacksize_np(pthread_self());
            uint64_t bottom = top - ssz;
            if (addr < top && addr >= bottom) { base = bottom; size = ssz; state = 0xB/*Stack*/; perm = 3; }
            else { query_external_gap(addr, bottom, top, mm, &base, &size); state = 0/*Free*/; perm = 0; }
        }
        map_source_query(addr, &base, &size, &attr, &perm);
        pthread_mutex_unlock(&g_map_lock);
        if (mi) {
            struct { uint64_t base, size; uint32_t state, attr, perm, ipc, device, reserved; }
                out = {base, size, (uint32_t)state, attr, (uint32_t)perm, 0, 0, 0};
            _Static_assert(sizeof out == 40, "MemoryInfo ABI size");
            memcpy((void *)(uintptr_t)mi, &out, sizeof out);
        }
        regs[0] = 0; regs[1] = 0; return 0;
    }
    case 0x13: case 0x14: {  // MapSharedMemory / UnmapSharedMemory: immutable service data in free ASLR pages
        const hle_readonly_shmem *memory = hle_get_readonly_shmem((uint32_t)regs[0]);
        uintptr_t addr = regs[1]; size_t size = regs[2], pg = (size_t)getpagesize();
        if (g_flag.svc) LOG("%s handle %#x at %#lx +%#zx", num == 0x13 ? "MapSharedMemory" : "UnmapSharedMemory", (uint32_t)regs[0], (unsigned long)addr, size);
        if (!memory) { regs[0] = 0xe401u; return 0; }
        if (addr & (pg - 1)) { regs[0] = 0xcc01u; return 0; }
        if (size != memory->size || !size || (size & (pg - 1))) { regs[0] = 0xca01u; return 0; }
        if (num == 0x13 && regs[3] != 1) { regs[0] = 0xd801u; return 0; }
        // Horizon's Shared state uses the ASLR region and excludes the heap and physical-memory alias regions.
        // Free pages in the stack region are also eligible. Occupied stacks are already in g_map.
        if (!memory_contains((uintptr_t)g_as, g_heap - g_as, addr, size) &&
            !memory_contains((uintptr_t)g_stack, g_stack_cap, addr, size)) { regs[0] = 0xdc01u; return 0; }
        pthread_mutex_lock(&g_map_lock);
        int k = map_find(addr, size);
        uint32_t result = 0xd401u;
        if (num == 0x13 && !k && g_nmap < MAX_MAP) {
            void *dst = (void *)addr;
            if (mprotect(dst, size, PROT_READ | PROT_WRITE)) die("MapSharedMemory writable mapping: errno=%d", errno);
            dm_guest_write_prepare(dst, size);
            memcpy(dst, memory->bytes, size);
            if (mprotect(dst, size, PROT_READ)) die("MapSharedMemory read-only protection: errno=%d", errno);
            map_add(addr, size, (uintptr_t)memory, SHARED_MEMORY_STATE);
            result = 0;
        } else if (num == 0x14 && k && g_map[k-1].state == SHARED_MEMORY_STATE && g_map[k-1].base == addr &&
                   g_map[k-1].size == size && g_map[k-1].src == (uintptr_t)memory) {
            (void)guest_release(addr, addr + size, 0);
            map_del(k - 1);
            result = 0;
        }
        pthread_mutex_unlock(&g_map_lock);
        regs[0] = result;
        return 0;
    }
    case 0x2C: case 0x2D: {  // MapPhysicalMemory / UnmapPhysicalMemory(addr, size): only allowed inside the alias region (used by the SDK's VammManager)
        uintptr_t a = regs[0]; size_t size = regs[1];
        if (!size || ((a | size) & 0xfff) || !memory_contains((uintptr_t)g_alias, g_alias_cap, a, size)) {
            LOG("SVC %#x outside the alias region %p+%#zx", num, (void *)a, size); regs[0] = 0xD401; return 0;
        }
        pthread_mutex_lock(&g_map_lock);
        // The SDK extends committed windows across borrowed stack sources
        // (Raging Loop, StandardAllocator). Recommit preserves every live byte;
        // only decommit can invalidate backing required for eventual copyback.
        if (num == 0x2D && (map_source_busy(a, size) || device_shared(a, size, "UnmapPhysicalMemory"))) { pthread_mutex_unlock(&g_map_lock); regs[0] = 0xD401; return 0; }
        uint64_t off = a - (uintptr_t)g_alias;
        int64_t need = alias_unmapped(off, size) * 4096;
        // MapPhysicalMemory enforces the application pool: a map that would take the process past the pool fails with ResultLimitReached, as on Horizon.
        // Pokémon Legends: Z-A's nninitStartup allocates and frees everything allocatable (pool − 64 MB, mapped at the top of its StandardAllocator region: 12 GB, 4 GB after the cut in its patches.py); the SDK keeps the freed pages mapped
        // and maps new ones for later allocations, until a map fails: then it unmaps the cached block and retries (measured on the Mac: the refused 4 MB map at +0x43e2c000 was followed by
        // UnmapPhysicalMemory of the 3.15 GB block and the same map again). Without the limit the mapped total went past the pool in the first minute and the freed block stayed mapped.
        if (mem_map_limit_on() && num == 0x2C) {
            int64_t room = (int64_t)APP_POOL - (int64_t)(g_heap_cur + used_beside_heap());   // used_beside_heap holds the mapped pages with mem_map_limit
            if (need && need > room) {
                pthread_mutex_unlock(&g_map_lock);
                static _Atomic int nref; if (atomic_fetch_add(&nref, 1) < 8) LOG("[mem] MapPhysicalMemory +%#zx refused: %.2f GB mapped, the application pool is full (ResultLimitReached, the SDK frees cached pages and retries)",
                                                                       size, atomic_load(&g_alias_mapped) / 1073741824.0);
                regs[0] = 0x10801; return 0;
            }
        }
        // Host pages are 16 KB, Horizon pages 4 KB: a map is rounded out to host pages (the extra neighboring 4K pages are inside the alias region and merely become writable early, harmless);
        // An edge host page is reclaimed only when no live logical neighbor remains.
        uintptr_t pg = (uintptr_t)getpagesize(), lo = (uintptr_t)a, hi = (uintptr_t)a + size;
        uintptr_t mlo = lo & ~(pg - 1), mhi = (hi + pg - 1) & ~(pg - 1);
        int commit = num == 0x2C;
        int64_t changed = commit ? need : (int64_t)size - need;
        if (!commit) {
            if ((lo - mlo) / 4096 != (uint64_t)alias_unmapped(mlo - (uintptr_t)g_alias, lo - mlo)) mlo += pg;
            if ((mhi - hi) / 4096 != (uint64_t)alias_unmapped(hi - (uintptr_t)g_alias, mhi - hi)) mhi -= pg;
        }
        if (changed && mhi > mlo) {
            if (commit) {
                if (mprotect((void *)mlo, mhi - mlo, PROT_READ | PROT_WRITE))
                    die("SVC %#x mprotect %p+%#zx errno=%d", num, (void *)a, size, errno);
                dm_guest_write_prepare((void *)mlo, mhi - mlo);
                if (g_gf_n) for (uint64_t h = (mlo - (uintptr_t)g_alias) / pg, e = (mhi - (uintptr_t)g_alias) / pg; h < e; h++) {   // in use again: not to be punched
                    uint64_t m = ~(UINT64_C(1) << (h & 63)); g_alias_rel[h >> 6] &= m; g_alias_aged[h >> 6] &= m; }
            } else if (guest_release(mlo, mhi, 1)) {   // fresh zero pages: alias_initialize has nothing to clear when they are mapped again
                for (uint64_t h = (mlo - (uintptr_t)g_alias) / pg, last = (mhi - 1 - (uintptr_t)g_alias) / pg; h <= last; ++h)
                    g_alias_exposed[h >> 6] &= ~(UINT64_C(1) << (h & 63));
            }
        }
        if (commit && changed) alias_initialize(off, size);
        if (g_flag.svc) LOG("%sPhysicalMemory %p+%#zx", commit ? "Map" : "Unmap", (void *)a, size);
        // how deep the alias region is used (one line per 256 MB crossed): for sizing the reservation and alias region (iOS caps a single reservation at 6 GB)
        if (num == 0x2C) { _Atomic uint64_t *hw = &g_alias_hw; uint64_t end = off + size, old = atomic_load(hw);
            while (end > old && !atomic_compare_exchange_weak(hw, &old, end)) {}
            if (end > old && end >> 28 != old >> 28) LOG("[mem] alias region mapped up to +%.2f GB (alias region %.2f GB)", end / 1073741824.0, g_alias_cap / 1073741824.0); }
        // Total actually mapped in the alias region (one line per 256 MB crossed, up or down): how much physical memory the game uses and whether it keeps growing. Counted with a page bitmap, only pages whose state really changed --
        // the SDK maps pages that are already mapped and unmaps ranges larger than what it mapped (Engage unmaps 0x1000000 and then 0x103f000 at the same address), so counting requested sizes went negative
        { int64_t d = alias_pages(off, size, commit) * 4096, before = atomic_fetch_add(&g_alias_mapped, d), after = before + d;
          pthread_mutex_unlock(&g_map_lock);
          if (before >> 28 != after >> 28) LOG("[mem] alias region mapped %.2f GB (application pool %.2f GB)", after / 1073741824.0, APP_POOL / 1073741824.0); }
        regs[0] = 0; return 0;
    }
    case 0x15: {  // CreateTransferMemory(→w1 handle; x1 address, x2 size, w3 owner permission)
        hle_transfer_memory memory = { regs[1], regs[2], (uint32_t)regs[3] };
        if (memory.address & 0xfff) { regs[0] = 0xcc01u; return 0; }
        if (!memory.size || (memory.size & 0xfff)) { regs[0] = 0xca01u; return 0; }
        if (!memory.address || memory.size > UINTPTR_MAX - memory.address) { regs[0] = 0xd401u; return 0; }
        if (memory.owner_perm != 0 && memory.owner_perm != 1 && memory.owner_perm != 3) { regs[0] = 0xd801u; return 0; }
        if (!transfer_source_backed(memory.address, memory.size)) { regs[0] = 0xd401u; return 0; }
        uint32_t h = hle_new_transfer_memory(memory);
        if (!h) { regs[0] = 0xce01u; return 0; }
        regs[0] = 0; regs[1] = h; return 0;
    }
    case 0x07: {  // ExitProcess(): no arguments; the SDK's exit/_exit path ends with this call
        // Returning success let nro6's Sys_Error → Plat_ExitProcess → _exit fall through into nn::diag::Abort and crash the host; a guest exit ends the process cleanly
        LOG("svcExitProcess: the guest ended the process");
        dm_host_shutdown("svcExitProcess");
        for (;;) pause();   // dm_host_shutdown does not return
    }
    case 0x26: {  // Break(reason, ptr, size): SDK fatal abort
        uint32_t res = (regs[1] && regs[2] >= 4) ? *(uint32_t *)regs[1] : 0;
        module_t *mm = module_of((void *)regs[30]);
        static int nb;
        LOG("Break#%d reason=%#llx Result=%#x svc at %s+%#llx", ++nb, regs[0], res, mm ? mm->name : "?", orig_addr);
        dm_backtrace(regs[29]);
        if (regs[0] & 0x80000000ull) return 0;   // notification only, can continue
        dm_session_events_end_crash_exit(42);
        _exit(42);
    }
    // GetSystemTick: Horizon returns the 64-bit tick directly in x0 (libnx and the SDK's svc::GetSystemTick read x0). Returning 0 in x0 seeded exlaunch's
    // std::mt19937_64 identically on every draw, so virtmemFindAslr drew the same address forever (Pokémon Compass on Violet)
    case 0x1E: { guest_clock_read_wait(); dm_clock_poll(orig_addr, regs); regs[0] = guest_ticks(); return 0; }
    case 0x27: {  // OutputDebugString(str, len)
        if (g_flag.dbg) fprintf(stderr, "[guest] %.*s\n", (int)regs[1], (char *)regs[0]);
        regs[0] = 0; return 0;
    }
    case 0x29: {  // GetInfo(out*, id, handle, subid) → x1 = value
        uint32_t id = (uint32_t)regs[1]; uint64_t v = 0;
        switch (id) {
        // The application has cores 0–5 on Switch 2 and 0–2 on Switch (the NPDM thread capabilities).
        case I_CoreMask: v = dm_sdk_ounce() ? 0x3f : 0x7; break;
        case I_PriorityMask: v = 0; break;
        case I_AliasAddr: v = (uint64_t)g_alias; break;   case I_AliasSize: v = g_alias_cap; break;
        case I_HeapAddr:  v = (uint64_t)g_heap;  break;   case I_HeapSize:  v = g_heap_cap;  break;
        case I_AslrAddr:  v = (uint64_t)g_as;    break;   case I_AslrSize:  v = g_reserve;   break;
        case I_StackAddr: v = (uint64_t)g_stack; break;   case I_StackSize: v = g_stack_cap; break;
        case I_TotalMem: case I_TotalNonSys: v = APP_POOL; break;
        case I_UsedMem:  case I_UsedNonSys:  pthread_mutex_lock(&g_map_lock);
                                             // profile mem_used (64 MB unless the game's hardware heap needs more: mem_used in dm/games/README.md) and the giant bss; with mem_map_limit the pages
                                             // mapped in the alias region count too, as on Horizon. SetHeapSize and MapPhysicalMemory charge the same figure
                                             v = g_heap_cur + used_beside_heap();
                                             pthread_mutex_unlock(&g_map_lock); break;
        // the system resource the NPDM declares (profile sys_resource; 32 MB without the key). The SDK's IsVirtualAddressMemoryEnabled is "total != 0": Big Brain Academy's nninitStartup
        // asks StandardAllocator for 60 GB of virtual address memory when it is, and sets a heap only when it is not (its NPDM declares none)
        case I_SysResTotal: v = DM_GAME_SYS_RESOURCE; break; case I_SysResUsed: v = DM_GAME_SYS_RESOURCE ? 0x400000 : 0; break;
        case I_DebuggerAttached: v = 0; break;
        case I_RandomEntropy: { uint64_t dm_entropy64(void); v = dm_entropy64(); break; }   // a deterministic stream when DM_DETCLOCK is on (hle_os.c)
        case I_ProgramId: { static uint64_t pid; if (!pid) { const char *e = getenv("DM_PROGRAM_ID"); pid = e ? strtoull(e, NULL, 16) : DM_GAME_PROGRAM_ID; } v = pid; break; }   // default from the game profile's program_id; DM_PROGRAM_ID=hex overrides
        case I_IsApplication: v = 1; break;
        // nn::os::GetFreeThreadCount (SDK 11+): the thread resource limit less the threads alive, as the kernel answers it (Atmosphère kern_svc_info.cpp). pm gives an application a limit of
        // 96 threads (pm_spec.cpp BaseApplicationThreads; a boost raises it to 256). Monster Train 2's Unity 2022.3 player creates a thread only when this is at least 1: the 0 it got here
        // left its main thread waiting at boot for a thread it never created (main+0x3e1ac4)
        case I_FreeThreadCount: { int thr_limit_used(void); int u = thr_limit_used(); v = u < 96 ? 96 - u : 0; break; }
        case I_UserExcAddr: {
            if (g_is_arm32) { static uint32_t exc32; if (!exc32) exc32 = arm32_alloc_aux(0x1000, 0x1000); v = (uint64_t)(uintptr_t)arm32_ptr(exc32); }
            else { static _Alignas(0x1000) uint8_t ctx[0x1000]; v = (uint64_t)ctx; }
            break;
        }
        // The kernel's page size (Switch 2 SDKs): nn::ro::ProtectRelro takes it as the alignment of the RELRO bounds (value − 1 as a mask, 0 aborts), the VammManager maps that much up front.
        // Horizon's pages are 4 KB, the alignment of every module's segments (Donkey Kong Bananza)
        case I_PageSize: v = 0x1000; break;
        // Horizon's other types (Atmosphère kern_svc_info.cpp), answered 0 as before they were named: no thread tick count, no SVC permission bits, no I/O region, and no extra alias
        // region size (SDK 18 and later ask for it; only a process created with the extra-size flag has one)
        case I_ThreadTickCount: case I_IsSvcPermitted: case I_IoRegionHint: case I_AliasExtraSize: v = 0; break;
        // The Switch 2's remote region: nnosInitialize builds nn::os::detail::RemoteRegionManager's address space allocator over [type 29, type 29 + type 30), and
        // nn::os::GetRemoteMemoryUsage returns types 31 and 32. The SDK's only user is the GPU driver's boot (nv::InitializeGraphics → nn::gs::sdk::BootGraphicsSystem →
        // BootWithRemoteMemory), which the host's own nv::InitializeGraphics replaces (dm/gfx/hle_nv.c), so the process has no remote region and no remote memory (Donkey Kong Bananza)
        case I_RemoteAddr: case I_RemoteSize: case I_RemoteUsage0: case I_RemoteUsage1: v = 0; break;
        // Mesosphere's InfoType_MesosphereCurrentProcess (Atmosphère): a handle to the current process. An exlaunch plugin asks for it before falling back to an IPC trick
        // (cur_proc_handle.cpp) and passes it to MapProcessMemory (hle_exl.c)
        case 65001: v = dm_exl_process_handle; break;
        case I_ThreadTickCountDeprecated: v = 0; break;
        case I_ResourceLimit: case I_IdleTick: case I_InitProcIdRange: case I_TransferMemoryHint:
        case I_AddressSpaceSize: case I_ShadowStackAddr: case I_ShadowStackSize: {
            static uint8_t seen[I_ShadowStackSize + 1];
            if (!seen[id]) { seen[id] = 1; LOG("[RED] svc GetInfo: unimplemented info type %u (answered 0)", id); }
            break;
        }
        default:
            // Invalid info types fail before the kernel writes the value. The caller's x1 survives the SVC.
            regs[0] = 0xf001;   // ResultInvalidEnumValue (kernel module 1, description 120)
            return 0;
        }
        regs[0] = 0; regs[1] = v; return 0;
    }
    default:
        if (!g_seen[num & 0xff]) { g_seen[num & 0xff] = 1; LOG("[RED] SVC %#x x0=%#llx x1=%#llx x2=%#llx (placeholder returns success)", num, regs[0], regs[1], regs[2]); }
        regs[0] = 0; return 0;
    }
}
