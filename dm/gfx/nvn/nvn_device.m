// Layer 0: Metal device, queues, residency sets, commit feedback wrappers, and slow-commit diagnostics (nvn_device.h).
#import "nvn_device.h"
#include "../../host/dm.h"
#include <errno.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#define DLOG(...) dm_log("[dm] [nvn-mtl] " __VA_ARGS__)
#define DDIE(...) do { DLOG("FATAL " __VA_ARGS__); abort(); } while (0)

__attribute__((weak)) void dm_session_events_end_boot_failed(void) {}   // session_events.c provides the strong definition

static void *dev_realloc_or_die(void *p, size_t bytes, const char *what) {
    void *grown = realloc(p, bytes);
    if (!grown) DDIE("no memory for %s (%zu bytes)", what, bytes);
    return grown;
}

// ---- Device and queues ----

_Atomic int g_red_once[211];

id<MTLDevice> g_dev;
id<MTLCommandQueue> g_q;
id<MTL4CommandQueue> g_q4;
dispatch_queue_t g_feedback_q;
char g_feedback_key;
_Atomic int g_classic_ok;
int g_classic;
_Atomic uint64_t g_fence;
_Atomic uint64_t g_done;
_Atomic uint64_t g_sub_open;
_Atomic uint64_t g_cur_frame;

static nvn_device_factory_fn g_device_factory;
void nvn_device_set_factory(nvn_device_factory_fn fn) { g_device_factory = fn; }

// ---- Commit feedback wrappers and slow-commit diagnostics ----

@implementation DmCommitFB
- (instancetype)init { if ((self = [super init])) blocks = [NSMutableArray array]; return self; }
- (void)addFeedbackHandler:(void (^)(id<MTL4CommitFeedback>))b { [blocks addObject:[b copy]]; }
@end

@implementation DmPartFB
- (CFTimeInterval)GPUStartTime { return t0; }
- (CFTimeInterval)GPUEndTime { return t1; }
- (NSError *)error { return err; }
@end

MTL4CommitOptions *commit_opts(DmCommitFB *fb) {
    if (!fb) return nil;
    MTL4CommitOptions *o = [MTL4CommitOptions new];
    NSArray *bl = fb->blocks;
    [o addFeedbackHandler:^(id<MTL4CommitFeedback> f) { for (void (^b)(id<MTL4CommitFeedback>) in bl) b(f); }];
    return o;
}

uint64_t g_slow_commit_ns = 100000000ull;
_Atomic uint64_t g_slow_res_commits, g_slow_queue_commits;

uint64_t commit_now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }

uint64_t slow_commit_log_number(_Atomic uint64_t *count) {
    uint64_t n = atomic_fetch_add_explicit(count, 1, memory_order_relaxed) + 1;
    return n <= 20 || n % 100 == 0 ? n : 0;
}

void commit_thread_name(char *th, size_t n) {
    if (!n) return;
    th[0] = 0; pthread_getname_np(pthread_self(), th, n);
    if (!th[0]) snprintf(th, n, "%#x", pthread_mach_thread_np(pthread_self()));
}

void q4_commit_slow(uint64_t dt, const char *site) {
    if (dt < g_slow_commit_ns) return;
    uint64_t k = slow_commit_log_number(&g_slow_queue_commits); if (!k) return;
    char th[64]; commit_thread_name(th, sizeof th);
    DLOG("[RED] slow queue commit: %.1f ms at %s on thread %s%s (#%llu)", dt / 1e6, site, th, on_feedback_q() ? ", on the feedback queue" : "", (unsigned long long)k);
}

// ---- Residency primitives and aliasing visibility ----

id<MTLResidencySet> g_res, g_tmp_res, g_snap_res;
os_unfair_lock g_res_mu = OS_UNFAIR_LOCK_INIT;
os_unfair_lock g_res_commit_mu = OS_UNFAIR_LOCK_INIT;
NSHashTable *g_res_objects, *g_tmp_res_objects;
_Atomic uint64_t g_res_alloc_bytes, g_tmp_res_alloc_bytes, g_snap_res_alloc_bytes;

typedef struct { CFTypeRef o; int add; } res_op;
static res_op *g_res_q; static size_t g_res_qn, g_res_qcap;           // under g_res_mu
static res_op *g_tmp_res_q; static size_t g_tmp_res_qn, g_tmp_res_qcap; // under g_res_mu
static _Atomic uint64_t g_res_want, g_res_done;
static _Atomic uint64_t g_res_names, g_res_name_ns, g_res_name_max;

_Atomic unsigned g_image_heap_n, g_image_heap_comp_n, g_big_n, g_pair_n, g_sparse_n, g_rows_alias_n;
void mtl_sparse_alias_delta(int delta) {
    if (delta > 0) atomic_fetch_add(&g_sparse_n, (unsigned)delta);
    else if (delta < 0) atomic_fetch_sub(&g_sparse_n, (unsigned)(-delta));
}

static struct { const char *file; int line; uint64_t n, bytes; } g_rs_site[RS_SITES];
static uint64_t g_rs_rm, g_rs_commit_ns;
uint64_t g_rs_commits;

static const char *res_site_name(const char *file) {
    if (!file) return "?";
    const char *s = strrchr(file, '/');
    return s ? s + 1 : file;
}

static inline int res_site_same(const char *a, const char *b) {
    return a == b || (a && b && !strcmp(a, b));
}

void snap_res_note(char *buf, size_t n) {
    uint64_t sb = atomic_load_explicit(&g_snap_res_alloc_bytes, memory_order_relaxed);
    if (sb) snprintf(buf, n, " (+%.1f MB snapshots)", sb / 1048576.0);
    else buf[0] = 0;
}

void res_name(id cb, id<MTLResidencySet> also) {
    uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    os_unfair_lock_lock(&g_res_commit_mu);
    if (g_res) [cb useResidencySet:g_res];
    if (g_tmp_res) [cb useResidencySet:g_tmp_res];
    if (g_snap_res) [cb useResidencySet:g_snap_res];
    if (also) [cb useResidencySet:also];
    os_unfair_lock_unlock(&g_res_commit_mu);
    uint64_t d = clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0, m = atomic_load(&g_res_name_max);
    atomic_fetch_add(&g_res_name_ns, d); atomic_fetch_add(&g_res_names, 1);
    while (d > m && !atomic_compare_exchange_weak(&g_res_name_max, &m, d)) {}
}

uint64_t res_bytes(id<MTLAllocation> o) {
    if ([(id)o conformsToProtocol:@protocol(MTLTexture)]) {
        id<MTLTexture> t = (id<MTLTexture>)o;
        if (t.buffer || t.heap) return 0;
    }
    return o.allocatedSize;
}

typedef struct { void *p; size_t n; } fwire_t;
static fwire_t *g_fwire; static size_t g_nfwire, g_cfwire;
uint64_t g_fwire_n;
static uint64_t g_fwire_bytes, g_fwire_ns;
static _Atomic uint64_t g_fwire_fail;

static int range_file_backed(const void *p, size_t n) {
    vm_address_t a = (vm_address_t)p, e = a + n; natural_t depth = 0;   // vm_region_recurse_64: mach_vm.h is not in the iOS SDK
    while (a < e) {
        vm_address_t r = a; vm_size_t sz = 0; vm_region_submap_info_data_64_t info; mach_msg_type_number_t c = VM_REGION_SUBMAP_INFO_COUNT_64;
        if (vm_region_recurse_64(mach_task_self(), &r, &sz, &depth, (vm_region_recurse_info_t)&info, &c) || !sz || r >= e) return 0;
        if (info.is_submap) { depth++; continue; }
        if (info.external_pager) return 1;
        if (sz >= e - r) break;
        a = r + sz;
    }
    return 0;
}

static fwire_t file_wire_prep(id<MTLAllocation> r, uint64_t *ns_out) {
    id<MTLBuffer> b = (id<MTLBuffer>)r;
    if (!b.contents) return (fwire_t){NULL, 0};
    uintptr_t pg = (uintptr_t)getpagesize(), lo = (uintptr_t)b.contents & ~(pg - 1), hi = ((uintptr_t)b.contents + b.length + pg - 1) & ~(pg - 1);
    if (!range_file_backed((void *)lo, hi - lo)) return (fwire_t){NULL, 0};
    uint64_t t0 = commit_now();
    if (mlock((void *)lo, hi - lo)) {
        if (!atomic_fetch_add(&g_fwire_fail, 1)) DLOG("[RED] residency: file pages under a buffer of %.1f MB could not be wired before the commit (mlock errno %d); the commit pages them in itself", (hi - lo) / 1048576.0, errno);
        return (fwire_t){NULL, 0};
    }
    *ns_out = commit_now() - t0;
    return (fwire_t){(void *)lo, hi - lo};
}

static void file_wire_record(fwire_t fw, uint64_t dt) {   // Caller holds g_res_mu
    g_fwire_ns += dt; g_fwire_n++; g_fwire_bytes += fw.n;
    if (g_nfwire == g_cfwire) {
        size_t n = g_cfwire ? 2 * g_cfwire : 64; void *grown = realloc(g_fwire, n * sizeof *g_fwire);
        if (!grown) { munlock(fw.p, fw.n); return; }
        g_fwire = grown; g_cfwire = n;
    }
    g_fwire[g_nfwire++] = fw;
}

static void file_unwire(fwire_t *fw, size_t n) { for (size_t i = 0; i < n; i++) munlock(fw[i].p, fw[i].n); free(fw); }

int res_has_locked(id<MTLAllocation> r) {
    return [g_res_objects containsObject:r] || [g_tmp_res_objects containsObject:r];
}

static void res_q_put(id<MTLAllocation> r, int add) {   // Caller holds g_res_mu
    if (g_res_qn == g_res_qcap) { g_res_qcap = g_res_qcap ? 2 * g_res_qcap : 256; g_res_q = dev_realloc_or_die(g_res_q, g_res_qcap * sizeof *g_res_q, "the residency changes"); }
    g_res_q[g_res_qn++] = (res_op){CFBridgingRetain(r), add};
    atomic_fetch_add_explicit(&g_res_want, 1, memory_order_release);
}

static void tmp_res_q_put(id<MTLAllocation> r, int add) {   // Caller holds g_res_mu
    if (g_tmp_res_qn == g_tmp_res_qcap) { g_tmp_res_qcap = g_tmp_res_qcap ? 2 * g_tmp_res_qcap : 64; g_tmp_res_q = dev_realloc_or_die(g_tmp_res_q, g_tmp_res_qcap * sizeof *g_tmp_res_q, "the transient residency changes"); }
    g_tmp_res_q[g_tmp_res_qn++] = (res_op){CFBridgingRetain(r), add};
    atomic_fetch_add_explicit(&g_res_want, 1, memory_order_release);
}

static void res_add_impl(id<MTLAllocation> allocation, const char *file, int line, int transient) { @autoreleasepool {
    if (!allocation) return;
    // A buffer-backed texture (texture buffer, 2D-row view, linear pool view) allocates 0 bytes of its own and
    // inherits GPU residency from its backing MTLBuffer (matching res_check_at, tbuf_rows_copy, and tbuf_shadow).
    // Redirecting to the backing buffer avoids adding/removing 0-byte transient views in g_res every frame.
    if ([(id)allocation respondsToSelector:@selector(parentTexture)]) {
        id<MTLTexture> t = (id<MTLTexture>)allocation;
        while (t.parentTexture) t = t.parentTexture;
        if (t.buffer) { res_add_impl(t.buffer, file, line, transient); return; }
    }
    if ([(id)allocation conformsToProtocol:@protocol(MTLResource)] && ((id<MTLResource>)allocation).heap)
        res_add_impl(((id<MTLResource>)allocation).heap, file, line, 0);
    id<MTLAllocation> r = allocation;
    if (transient && !g_tmp_res) transient = 0;
    int maybe_file = dm_guest_file_active()
                  && [(id)r conformsToProtocol:@protocol(MTLBuffer)]
                  && ((id<MTLBuffer>)r).storageMode == MTLStorageModeShared
                  && ((id<MTLBuffer>)r).length > 0;
    fwire_t fw = {NULL, 0}; uint64_t fw_ns = 0;
    os_unfair_lock_lock(&g_res_mu);
    if (!g_res_objects) g_res_objects = [NSHashTable weakObjectsHashTable];
    if (transient && !g_tmp_res_objects) g_tmp_res_objects = [NSHashTable weakObjectsHashTable];
    if (res_has_locked(r)) { os_unfair_lock_unlock(&g_res_mu); return; }
    if (maybe_file) {
        os_unfair_lock_unlock(&g_res_mu);
        fw = file_wire_prep(r, &fw_ns);
        os_unfair_lock_lock(&g_res_mu);
        if (res_has_locked(r)) {
            os_unfair_lock_unlock(&g_res_mu);
            if (fw.p) munlock(fw.p, fw.n);
            return;
        }
    }
    { const char *fname = res_site_name(file); int k = 0; while (k < RS_SITES - 1 && g_rs_site[k].line && !(g_rs_site[k].line == line && res_site_same(g_rs_site[k].file, fname))) k++; g_rs_site[k].file = fname; g_rs_site[k].line = line; g_rs_site[k].n++; g_rs_site[k].bytes += res_bytes(r); }
    if (fw.p) file_wire_record(fw, fw_ns);
    if (transient) { tmp_res_q_put(r, 1); [g_tmp_res_objects addObject:r]; }
    else { res_q_put(r, 1); [g_res_objects addObject:r]; }
    os_unfair_lock_unlock(&g_res_mu);
} }

void res_add_at(id<MTLAllocation> allocation, const char *file, int line) { res_add_impl(allocation, file, line, 0); }
void tmp_res_add_at(id<MTLAllocation> allocation, const char *file, int line) { res_add_impl(allocation, file, line, 1); }

void res_remove(id<MTLAllocation> r) { @autoreleasepool {
    if (!r) return;
    os_unfair_lock_lock(&g_res_mu);
    if ([g_res_objects containsObject:r]) {
        res_q_put(r, 0);
        [g_res_objects removeObject:r];
        g_rs_rm++;
    } else if ([g_tmp_res_objects containsObject:r]) {
        tmp_res_q_put(r, 0);
        [g_tmp_res_objects removeObject:r];
        g_rs_rm++;
    }
    os_unfair_lock_unlock(&g_res_mu);
} }

void res_commit_retiring(NSArray<id<MTLAllocation>> *staging) {
    if (!staging) {
        uint64_t w = atomic_load_explicit(&g_res_want, memory_order_acquire);
        if (atomic_load_explicit(&g_res_done, memory_order_acquire) == w) return;
    }
    @autoreleasepool {
    os_unfair_lock_lock(&g_res_commit_mu);
    if (staging) for (id<MTLAllocation> obj in staging) res_remove(obj);
    os_unfair_lock_lock(&g_res_mu);
    uint64_t want = atomic_load_explicit(&g_res_want, memory_order_relaxed);
    res_op *q = g_res_q; size_t n = g_res_qn; g_res_q = NULL; g_res_qn = g_res_qcap = 0;
    res_op *tq = g_tmp_res_q; size_t tn = g_tmp_res_qn; g_tmp_res_q = NULL; g_tmp_res_qn = g_tmp_res_qcap = 0;
    fwire_t *fw = g_fwire; size_t nfw = g_nfwire; g_fwire = NULL; g_nfwire = g_cfwire = 0;
    os_unfair_lock_unlock(&g_res_mu);
    uint64_t dt = 0;
    if (n || tn) {
        uint64_t t0 = commit_now();
        if (n) {
            for (size_t i = 0; i < n; i++) { if (q[i].add) [g_res addAllocation:(__bridge id<MTLAllocation>)q[i].o]; else [g_res removeAllocation:(__bridge id<MTLAllocation>)q[i].o]; }
            [g_res commit];
            atomic_store_explicit(&g_res_alloc_bytes, (uint64_t)g_res.allocatedSize, memory_order_relaxed);
        }
        if (tn && g_tmp_res) {
            for (size_t i = 0; i < tn; i++) { if (tq[i].add) [g_tmp_res addAllocation:(__bridge id<MTLAllocation>)tq[i].o]; else [g_tmp_res removeAllocation:(__bridge id<MTLAllocation>)tq[i].o]; }
            [g_tmp_res commit];
            atomic_store_explicit(&g_tmp_res_alloc_bytes, (uint64_t)g_tmp_res.allocatedSize, memory_order_relaxed);
        }
        dt = commit_now() - t0;
        os_unfair_lock_lock(&g_res_mu); g_rs_commits++; g_rs_commit_ns += dt; os_unfair_lock_unlock(&g_res_mu);
    }
    file_unwire(fw, nfw);
    uint64_t slow = (n || tn) && dt >= g_slow_commit_ns ? slow_commit_log_number(&g_slow_res_commits) : 0;
    uint64_t adds = 0, removes = 0, added_bytes = 0, removed_bytes = 0;
    if (slow) {
        for (size_t i = 0; i < n; i++) {
            uint64_t size = res_bytes((__bridge id<MTLAllocation>)q[i].o);
            if (q[i].add) { adds++; added_bytes += size; } else { removes++; removed_bytes += size; }
        }
        for (size_t i = 0; i < tn; i++) {
            uint64_t size = res_bytes((__bridge id<MTLAllocation>)tq[i].o);
            if (tq[i].add) { adds++; added_bytes += size; } else { removes++; removed_bytes += size; }
        }
    }
    @autoreleasepool {
        for (size_t i = 0; i < n; i++) CFRelease(q[i].o);
        for (size_t i = 0; i < tn; i++) CFRelease(tq[i].o);
    }
    free(q); free(tq);
    atomic_store_explicit(&g_res_done, want, memory_order_release);
    os_unfair_lock_unlock(&g_res_commit_mu);
    if (slow) {
        char th[64]; commit_thread_name(th, sizeof th);
        DLOG("[RED] slow residency commit: %.1f ms (adds %llu, %.1f MB; removes %llu, %.1f MB) on thread %s%s (#%llu)",
             dt / 1e6, (unsigned long long)adds, added_bytes / 1048576.0, (unsigned long long)removes, removed_bytes / 1048576.0,
             th, on_feedback_q() ? ", on the feedback queue" : "", (unsigned long long)slow);
    }
} }

void res_commit(void) { res_commit_retiring(nil); }

void snap_res_add_many(__unsafe_unretained id<MTLAllocation> const *objs, int n) {
    if (!g_snap_res || n <= 0) return;
    os_unfair_lock_lock(&g_res_commit_mu);
    int added = 0;
    for (int i = 0; i < n; i++) if (objs[i]) { [g_snap_res addAllocation:objs[i]]; added = 1; }
    if (added) {
        [g_snap_res commit];
        atomic_store_explicit(&g_snap_res_alloc_bytes, (uint64_t)g_snap_res.allocatedSize, memory_order_relaxed);
    }
    os_unfair_lock_unlock(&g_res_commit_mu);
}

void snap_res_add(id<MTLAllocation> o) {
    if (!o) return;
    __unsafe_unretained id<MTLAllocation> one = o;
    snap_res_add_many(&one, 1);
}

void snap_res_remove_many(NSArray<id<MTLAllocation>> *objs) {
    if (!g_snap_res || !objs.count) return;
    os_unfair_lock_lock(&g_res_commit_mu);
    for (id<MTLAllocation> o in objs) [g_snap_res removeAllocation:o];
    [g_snap_res commit];
    atomic_store_explicit(&g_snap_res_alloc_bytes, (uint64_t)g_snap_res.allocatedSize, memory_order_relaxed);
    os_unfair_lock_unlock(&g_res_commit_mu);
    (void)objs.count;
}

int res_pending(void) {
    os_unfair_lock_lock(&g_res_mu);
    int n = g_res_qn != 0 || g_tmp_res_qn != 0;
    os_unfair_lock_unlock(&g_res_mu);
    return n;
}

void mtl_res_stats(char *out, size_t n) {
    os_unfair_lock_lock(&g_res_commit_mu);
    unsigned long set_n = (g_res ? (unsigned long)g_res.allocationCount : 0ul) + (g_tmp_res ? (unsigned long)g_tmp_res.allocationCount : 0ul);
    double set_mb = ((g_res ? g_res.allocatedSize : 0ull) + (g_tmp_res ? g_tmp_res.allocatedSize : 0ull)) / 1048576.0;
    double snap_mb = g_snap_res ? g_snap_res.allocatedSize / 1048576.0 : 0;
    os_unfair_lock_unlock(&g_res_commit_mu);
    os_unfair_lock_lock(&g_res_mu);
    uint64_t tn = 0, tb = 0; for (int k = 0; k < RS_SITES; k++) { tn += g_rs_site[k].n; tb += g_rs_site[k].bytes; }
    size_t o = snprintf(out, n, "commits %llu / %.1f ms, added %llu, %.0f MB (", (unsigned long long)g_rs_commits, g_rs_commit_ns / 1e6, (unsigned long long)tn, tb / 1048576.0);
    for (int i = 0; i < 4 && o < n; i++) { int best = -1; for (int k = 0; k < RS_SITES; k++) if (g_rs_site[k].n && (best < 0 || g_rs_site[k].bytes > g_rs_site[best].bytes)) best = k;
        if (best < 0) break; o += snprintf(out + o, n - o, "%s%s:%d: %llu, %.0f MB", i ? ", " : "", g_rs_site[best].file ? g_rs_site[best].file : "?", g_rs_site[best].line, (unsigned long long)g_rs_site[best].n, g_rs_site[best].bytes / 1048576.0); g_rs_site[best].n = 0; }
    if (o < n) o += snprintf(out + o, n - o, "), removed %llu, %lu allocations in the set (%.0f MB)", (unsigned long long)g_rs_rm, set_n, set_mb);
    if (snap_mb > 0 && o < n) o += snprintf(out + o, n - o, " (+%.1f MB snapshots)", snap_mb);
    if (o < n) snprintf(out + o, n - o, ", named on %llu command buffers in %.2f ms, longest %.2f ms", (unsigned long long)atomic_exchange(&g_res_names, 0), atomic_exchange(&g_res_name_ns, 0) / 1e6, atomic_exchange(&g_res_name_max, 0) / 1e6);
    { uint64_t ffail = atomic_load(&g_fwire_fail);
      if (g_fwire_n + ffail) { o = strlen(out); if (o < n) snprintf(out + o, n - o, ", file-backed buffers wired before their commit %llu, %.0f MB, %.1f ms (refused %llu)", (unsigned long long)g_fwire_n, g_fwire_bytes / 1048576.0, g_fwire_ns / 1e6, (unsigned long long)ffail); }
      g_fwire_n = g_fwire_bytes = g_fwire_ns = 0; }
    memset(g_rs_site, 0, sizeof g_rs_site); g_rs_rm = g_rs_commits = g_rs_commit_ns = 0;
    os_unfair_lock_unlock(&g_res_mu);
}

int small_working_set(uint64_t working_set) { return working_set && working_set < (6ull << 30); }

int res_budget_pressure(uint64_t res_bytes_used, uint64_t working_set) {
    if (!working_set || !res_bytes_used) return 0;
    if (res_bytes_used >= (working_set / 100ull) * 92ull) return 3;
    if (res_bytes_used >= (working_set / 100ull) * 85ull) return 2;
    if (res_bytes_used >= (working_set / 100ull) * 75ull) return 1;
    return 0;
}

int g_res_check_on;
NSMapTable *g_res_last_use;
uint64_t g_res_late;
int g_res_missing;

void res_use_note_at(id o, uint64_t fence, const char *what) {
    if (!g_res_last_use) g_res_last_use = [NSMapTable weakToStrongObjectsMapTable];
    [g_res_last_use setObject:@[@(fence), @(what)] forKey:o];
}

void res_check_at(id r, uint64_t fence, const char *what, int reg) {
    if (!g_res_check_on || !r) return;
    os_unfair_lock_lock(&g_res_mu); res_use_note_at(r, fence, what); os_unfair_lock_unlock(&g_res_mu);
    if (g_res_missing >= 40) return;
    int is_tex = [r conformsToProtocol:@protocol(MTLTexture)], is_buf = [r conformsToProtocol:@protocol(MTLBuffer)];
    if (!is_tex && !is_buf) return;
    id<MTLResource> a = r; int hops = 0;
    if (is_tex) { id<MTLTexture> t = (id<MTLTexture>)a; while (t.parentTexture) { t = t.parentTexture; hops++; } a = t.buffer ? (id<MTLResource>)t.buffer : (id<MTLResource>)t; }
    if (a != r) { os_unfair_lock_lock(&g_res_mu); res_use_note_at(a, fence, what); os_unfair_lock_unlock(&g_res_mu); }
    os_unfair_lock_lock(&g_res_mu);
    id<MTLHeap> h = a.heap;
    int ok = h ? (res_has_locked(h) && (h.type != MTLHeapTypePlacement || res_has_locked(a)))
               : res_has_locked(a);
    os_unfair_lock_unlock(&g_res_mu);
    if (!ok) {
        g_res_missing++;
        id<MTLTexture> t = is_tex ? (id<MTLTexture>)r : nil;
        DLOG("[RED] missing residency #%d: %s slot %d %s %p (parent chain %d deep) allocated %lu B storage mode %lu%s", g_res_missing, what, reg, is_tex ? "texture" : "buffer", (__bridge void *)a, hops, (unsigned long)a.allocatedSize, (unsigned long)a.storageMode,
             t ? [NSString stringWithFormat:@" format %lu %lux%lu type %lu usage %#lx", (unsigned long)t.pixelFormat, (unsigned long)t.width, (unsigned long)t.height, (unsigned long)t.textureType, (unsigned long)t.usage].UTF8String : "");
    }
}

int nvn_device_init_core(void) {
    g_res_check_on = getenv("DM_RES_CHECK") != NULL;
    g_dev = g_device_factory ? g_device_factory() : MTLCreateSystemDefaultDevice();
    if (!g_dev) DDIE("no Metal device");
    if (!g_dev.hasUnifiedMemory) DDIE("needs a unified-memory device (zero-copy memory pools)");
    g_q = [g_dev newCommandQueue];
    NSError *re = nil; const char *no4 = NULL;
    if (getenv("DM_TEST_NO_METAL4")) no4 = "DM_TEST_NO_METAL4";
    else if (![g_dev supportsFamily:MTLGPUFamilyMetal4]) no4 = "no Metal 4 GPU family";
    else {
        MTLResidencySetDescriptor *rd = [MTLResidencySetDescriptor new];
        rd.initialCapacity = 4096;
        g_res = [g_dev newResidencySetWithDescriptor:rd error:&re];
        rd.initialCapacity = 32; if (g_res) g_tmp_res = [g_dev newResidencySetWithDescriptor:rd error:&re];
        rd.initialCapacity = 8; if (g_tmp_res) g_snap_res = [g_dev newResidencySetWithDescriptor:rd error:&re];
        if (!g_res || !g_tmp_res || !g_snap_res) no4 = "failed to create the MTLResidencySet";
    }
    if (!no4) {
        dispatch_queue_attr_t feedback_attr = dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INTERACTIVE, 0);
        g_feedback_q = dispatch_queue_create("dm.nvn.mtl4-feedback", feedback_attr);
        dispatch_queue_set_specific(g_feedback_q, &g_feedback_key, &g_feedback_key, NULL);
        MTL4CommandQueueDescriptor *q4d = [MTL4CommandQueueDescriptor new]; q4d.feedbackQueue = g_feedback_q;
        g_q4 = [g_dev newMTL4CommandQueueWithDescriptor:q4d error:&re];
        if (!g_q4) no4 = "failed to create the MTL4CommandQueue";
    }
    if (no4) {
        const char *why = re ? re.localizedDescription.UTF8String : NULL;
        if (!why) why = "";
        if (!atomic_load_explicit(&g_classic_ok, memory_order_relaxed)) {
            dm_session_events_end_boot_failed();
            DDIE("the Metal device %s has no Metal 4 (%s%s%s), which the NVN layer needs; a virtual Mac's paravirtualized GPU has none", g_dev.name.UTF8String, no4, *why ? ": " : "", why);
        }
        g_res = g_tmp_res = g_snap_res = nil; g_q4 = nil; g_classic = 1;
        DLOG("[RED] Metal device %s has no Metal 4 (%s%s%s): the classic part only, nothing is presented (enough for a run-time shader capture)", g_dev.name.UTF8String, no4, *why ? ": " : "", why);
        return 0;
    }
    if (!g_dev.supportsBCTextureCompression) {
        dm_session_events_end_boot_failed();
        DDIE("the Metal device %s has no BC texture formats, which the games' textures use and the host does not decompress: an iPhone needs an A17 Pro or later, an iPad an M1 or later", g_dev.name.UTF8String);
    }
    return 1;
}
