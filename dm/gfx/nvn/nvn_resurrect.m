// Pre-spawned resurrection worker for PG_PUNCHED guest texture pages.
// Fault handler path (nvn_resurrect_from_fault) is strictly async-signal-safe:
// pre-allocated 64-slot table + atomic CAS + Mach semaphore_signal/semaphore_wait.
#include "nvn_resurrect.h"
#include "nvn_dirty.h"
#include "nvn_pkg_residency.h"
#include "../tex/nvn_deswizzle.h"
#include "../../host/dm.h"
#include <errno.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <mach/mach_vm.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

enum { RESURRECT_SLOTS = 64 };
enum { RSLOT_FREE = 0, RSLOT_FILLING = 1, RSLOT_PENDING = 2, RSLOT_WORKING = 3, RSLOT_DONE = 4 };
typedef enum { RES_PREP_READ, RES_READ_FAULT, RES_WRITE } res_request_t;

typedef struct {
    _Atomic uint32_t status;
    uintptr_t page_addr;
    size_t npages;
    res_request_t request;
    int result;
    semaphore_t done_sem;
} resurrect_slot_t;

static resurrect_slot_t g_slots[RESURRECT_SLOTS];
static semaphore_t g_work_sem;
static _Atomic uint32_t g_rr;
static _Atomic int g_started;
static pthread_once_t g_init_once = PTHREAD_ONCE_INIT;
static mach_timebase_info_data_t g_tb;

static _Atomic uint64_t g_res_calls, g_res_count, g_res_reads, g_res_writes, g_res_ticks;

// Single-threaded worker-owned LRU cache of re-swizzled texture snapshots (capped at 32 MiB, auto-freed on 1 s idle
// or as soon as a texture's punched pages all return). Eliminates O(N^2) repeated full-texture GPU readbacks when
// multiple pages of the same texture fault sequentially or during a multi-thread fault storm.
enum { SWZ_CACHE_SLOTS = 4, SWZ_CACHE_MAX_BYTES = 32u << 20 };
typedef struct {
    uint64_t uid;
    uint64_t up_gen;
    CFTypeRef tex_cf;
    uintptr_t pkg_base;
    size_t pkg_size;
    uint8_t *swz;
    uint64_t ll_mask;
    uint8_t all_done;
    uint64_t use_seq;
    uintptr_t next_read; // Sequential fault hint, scoped to this uid, upload generation and texture.
} swz_cache_ent_t;
static swz_cache_ent_t g_swz_cache[SWZ_CACHE_SLOTS];
static size_t g_swz_cache_bytes;
static uint64_t g_swz_cache_seq;

static void swz_cache_drop_slot(int idx) {
    if (g_swz_cache[idx].swz) {
        free(g_swz_cache[idx].swz);
        if (g_swz_cache_bytes >= g_swz_cache[idx].pkg_size) g_swz_cache_bytes -= g_swz_cache[idx].pkg_size;
        else g_swz_cache_bytes = 0;
    }
    memset(&g_swz_cache[idx], 0, sizeof g_swz_cache[idx]);
}

static void swz_cache_clear_all(void) {
    for (int i = 0; i < SWZ_CACHE_SLOTS; i++) swz_cache_drop_slot(i);
}

static void swz_cache_evict_uid(uint64_t uid) {
    if (!uid) return;
    for (int i = 0; i < SWZ_CACHE_SLOTS; i++) {
        if (g_swz_cache[i].swz && g_swz_cache[i].uid == uid) swz_cache_drop_slot(i);
    }
}

static int swz_cache_find(const nvn_pkg_res_t *res) {
    for (int i = 0; i < SWZ_CACHE_SLOTS; i++) {
        swz_cache_ent_t *e = &g_swz_cache[i];
        if (e->swz && e->uid == res->uid && e->up_gen == res->up_gen &&
            e->tex_cf == res->tex_cf && e->pkg_base == res->pkg_base && e->pkg_size == res->pkg_size) {
            e->use_seq = ++g_swz_cache_seq;
            return i;
        }
    }
    return -1;
}

static int swz_cache_alloc(const nvn_pkg_res_t *res) {
    if (res->pkg_size > SWZ_CACHE_MAX_BYTES) return -1;
    // Evict stale entries for the same uid first (e.g. re-uploaded with a newer up_gen).
    swz_cache_evict_uid(res->uid);
    while (g_swz_cache_bytes + res->pkg_size > SWZ_CACHE_MAX_BYTES) {
        int victim = -1;
        for (int i = 0; i < SWZ_CACHE_SLOTS; i++) {
            if (!g_swz_cache[i].swz) continue;
            if (victim < 0 || g_swz_cache[i].use_seq < g_swz_cache[victim].use_seq) victim = i;
        }
        if (victim < 0) break;
        swz_cache_drop_slot(victim);
    }
    int slot = -1;
    for (int i = 0; i < SWZ_CACHE_SLOTS; i++) {
        if (!g_swz_cache[i].swz) { slot = i; break; }
    }
    if (slot < 0) {
        slot = 0;
        for (int i = 1; i < SWZ_CACHE_SLOTS; i++) {
            if (g_swz_cache[i].use_seq < g_swz_cache[slot].use_seq) slot = i;
        }
        swz_cache_drop_slot(slot);
    }
    uint8_t *buf = calloc(1, res->pkg_size);
    if (!buf) return -1;
    g_swz_cache[slot] = (swz_cache_ent_t){
        .uid = res->uid,
        .up_gen = res->up_gen,
        .tex_cf = res->tex_cf,
        .pkg_base = res->pkg_base,
        .pkg_size = res->pkg_size,
        .swz = buf,
        .ll_mask = 0,
        .all_done = 0,
        .use_seq = ++g_swz_cache_seq,
    };
    g_swz_cache_bytes += res->pkg_size;
    return slot;
}

__attribute__((weak)) void crash_thread_init(void) {}
__attribute__((weak)) int nvn_mtl_readback_tex_sync(CFTypeRef tex_cf, uint64_t up_gen, unsigned level, unsigned layer,
                                                    uint32_t w, uint32_t h, uint32_t slices, size_t pitch,
                                                    uint32_t rows, uint32_t bh, uint8_t *dst_lin, size_t dst_bytes) {
    (void)tex_cf; (void)up_gen; (void)level; (void)layer; (void)w; (void)h;
    (void)slices; (void)pitch; (void)rows; (void)bh; (void)dst_lin; (void)dst_bytes;
    return -1;
}

static int write_all_pwrite(int fd, const uint8_t *buf, size_t len, off_t off) {
    size_t done = 0;
    while (done < len) {
        ssize_t w = pwrite(fd, buf + done, len - done, off + (off_t)done);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (w == 0) return -1;
        done += (size_t)w;
    }
    return 0;
}

static int populate_swz_range(const nvn_pkg_res_t *res, uint8_t *swz, uint64_t *ll_mask, uint8_t *all_done,
                              size_t off_lo, size_t off_hi, size_t *available_hi) {
    if (all_done && *all_done) return 1;
    CFTypeRef tex_cf = res->tex_cf;
    const nvn_pkg_res_meta_t *meta = (const nvn_pkg_res_meta_t *)res->tex_meta;
    uint64_t up_gen = res->up_gen;
    unsigned levels = meta->d.levels ? meta->d.levels : 1u;
    unsigned layers = meta->L.layers ? meta->L.layers : 1u;
    int can_mask = (ll_mask != NULL && (uint64_t)levels * (uint64_t)layers <= 64u);
    int fill_all = (!can_mask && all_done != NULL);
    int is3d = meta->d.target == 2;
    int one_d = meta->d.target == 0 || meta->d.target == 3;
    int bw_px = 1, bh_px = 1;
    nvn_fmt_bpb(meta->d.format, &bw_px, &bh_px);

    for (unsigned layer = 0; layer < layers; layer++) {
        for (unsigned level = 0; level < levels; level++) {
            unsigned bit_idx = layer * levels + level;
            if (can_mask && (*ll_mask & (1ull << bit_idx))) continue;
            uint32_t row_bytes = 0, rows = 0, slices = 0, bpb = 0;
            uint64_t base = 0;
            unsigned th = 0, td = 0;
            if (nvn_deswizzle_geom(&meta->d, level, layer, &row_bytes, &rows, &slices, &base, &th, &td, &bpb)) {
                return 0;
            }
            if (!fill_all) {
                // A native read needs only its faulting page. Stop before any uncached mip
                // or layer beyond it rather than submitting a speculative GPU readback.
                if (base >= off_hi) {
                    if (base < *available_hi) *available_hi = (size_t)base;
                    continue;
                }
                uint32_t lb = nvn_tex_level_gobs(&meta->d, level) * 64u;
                if (lb < row_bytes) lb = row_bytes;
                uint32_t bh = 1u << th, bd = 1u << td;
                uint64_t block = 512ull * bh * bd;
                uint64_t gobs_x = (lb + 63u) >> 6;
                uint64_t blocks_y = ((uint64_t)rows + 8u * bh - 1u) >> (3 + th);
                uint64_t blocks_z = ((uint64_t)slices + bd - 1u) >> td;
                uint64_t swz_bytes = gobs_x * blocks_y * blocks_z * block;
                if (base + swz_bytes <= off_lo) continue;
            }

            uint32_t w = level < 32 && (meta->d.width >> level) ? (meta->d.width >> level) : 1u;
            uint32_t h = one_d ? 1u : (level < 32 && (meta->d.height >> level) ? (meta->d.height >> level) : 1u);
            size_t pitch = row_bytes;
            size_t lin_bytes = (size_t)slices * rows * pitch;
            uint8_t *lin = malloc(lin_bytes ? lin_bytes : 16);
            if (!lin) return 0;
            if (nvn_mtl_readback_tex_sync(tex_cf, up_gen, level, is3d ? 0 : layer,
                                          w, h, slices, pitch, rows, (uint32_t)bh_px, lin, lin_bytes) != 0) {
                free(lin);
                return 0;
            }
            if (nvn_swizzle(&meta->d, level, layer, lin, pitch, swz) != 0) {
                free(lin);
                return 0;
            }
            free(lin);
            if (can_mask) *ll_mask |= (1ull << bit_idx);
        }
    }
    if (fill_all && all_done) *all_done = 1;
    return 1;
}

static int map_swz_pages(uintptr_t cur_addr, const uint8_t *src, size_t nbytes, size_t pg, int want_prot) {
    int fd = -1;
    off_t foff = 0;
    if (dm_guest_file_backing(cur_addr, &fd, &foff)) {
        for (size_t off = 0; off < nbytes; off += pg) {
            if (!dm_guest_file_backing(cur_addr + off, &fd, &foff)) return -1;
            if (write_all_pwrite(fd, src + off, pg, foff) != 0) return -1;
        }
        return mprotect((void *)cur_addr, nbytes, want_prot) == 0 ? 0 : -1;
    }
    void *stage = mmap(NULL, nbytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (stage == MAP_FAILED) return -1;
    memcpy(stage, src, nbytes);
    int rc = -1;
    if (mprotect(stage, nbytes, want_prot) == 0) {
        mach_vm_address_t dst = (mach_vm_address_t)cur_addr;
        vm_prot_t cur_prot = 0, max_prot = 0;
        kern_return_t kr = mach_vm_remap(mach_task_self(), &dst, nbytes, 0,
                                         VM_FLAGS_FIXED | VM_FLAGS_OVERWRITE,
                                         mach_task_self(), (mach_vm_address_t)stage,
                                         FALSE, &cur_prot, &max_prot, VM_INHERIT_DEFAULT);
        if (kr == KERN_SUCCESS) rc = 0;
        else LOG("[RED] nvn_resurrect: mach_vm_remap(%p, %zu) failed kr=%d", (void *)cur_addr, nbytes, kr);
    }
    munmap(stage, nbytes);
    return rc;
}

// Return the mapped prefix. A speculative suffix always stays punched.
static int resurrect_chunk_for_res(nvn_pkg_res_t *res, uintptr_t cur_addr, size_t chunk_pages, int want_prot, int read_fault) {
    size_t pg = (size_t)getpagesize();
    if (!nvn_pkg_res_try_begin_resurrect(res)) {
        if (read_fault) chunk_pages = 1;
        return mprotect((void *)cur_addr, chunk_pages * pg, want_prot) == 0 ? (int)chunk_pages : -1;
    }

    uintptr_t pkg_base = res->pkg_base;
    size_t pkg_size = res->pkg_size;
    if (!res->tex_cf || !res->tex_meta || !pkg_size ||
        cur_addr < pkg_base || cur_addr + chunk_pages * pg > pkg_base + pkg_size) {
        nvn_pkg_res_abort_resurrect(res);
        return -1;
    }

    int slot = swz_cache_find(res);
    int cached = (slot >= 0);
    if (read_fault) {
        // The first access, a seek and the first access after cache eviction are lazy.
        // Grow only a forward stream and stay in the same texture-relative window.
        if (!cached || g_swz_cache[slot].next_read != cur_addr) chunk_pages = 1;
        size_t page = (cur_addr - res->punch_lo) / pg;
        size_t left = NVN_DIRTY_READ_WINDOW - page % NVN_DIRTY_READ_WINDOW;
        if (chunk_pages > left) chunk_pages = left;
    }
    uint8_t *swz = NULL;
    uint64_t *ll_mask = NULL;
    uint8_t *all_done = NULL;
    if (cached) {
        swz = g_swz_cache[slot].swz;
        ll_mask = &g_swz_cache[slot].ll_mask;
        all_done = &g_swz_cache[slot].all_done;
    } else {
        slot = swz_cache_alloc(res);
        if (slot >= 0) {
            cached = 1;
            swz = g_swz_cache[slot].swz;
            ll_mask = &g_swz_cache[slot].ll_mask;
            all_done = &g_swz_cache[slot].all_done;
        } else {
            swz = calloc(1, pkg_size);
        }
    }
    if (!swz) {
        nvn_pkg_res_abort_resurrect(res);
        return -1;
    }

    size_t off_lo = (size_t)(cur_addr - pkg_base);
    size_t available_hi = off_lo + chunk_pages * pg;
    size_t off_hi = read_fault ? off_lo + pg : available_hi;
    int rc = -1;
    if (populate_swz_range(res, swz, ll_mask, all_done, off_lo, off_hi, &available_hi)) {
        chunk_pages = (available_hi - off_lo) / pg;
        rc = map_swz_pages(cur_addr, swz + off_lo, chunk_pages * pg, pg, want_prot);
    } else if (cached) {
        swz_cache_drop_slot(slot);
        cached = 0;
        swz = NULL;
    }

    if (!cached && swz) free(swz);
    if (rc == 0) {
        if (cached) g_swz_cache[slot].next_read = read_fault ? cur_addr + chunk_pages * pg : 0;
        if (nvn_pkg_res_commit_resurrect_pages(res, (uint32_t)chunk_pages)) {
            swz_cache_evict_uid(res->uid);
        }
    } else {
        nvn_pkg_res_abort_resurrect(res);
    }
    return rc == 0 ? (int)chunk_pages : -1;
}

// Returns number of pages successfully resurrected [0..npages].
static int resurrect_pages_batch(uintptr_t page_addr, size_t npages, res_request_t request) {
    size_t pg = (size_t)getpagesize();
    int want_prot = request == RES_WRITE ? (PROT_READ | PROT_WRITE) : PROT_READ;
    size_t done = 0;
    while (done < npages) {
        uintptr_t cur = page_addr + done * pg;
        nvn_pkg_res_t *res = nvn_pkg_res_find_and_retain(cur);
        if (!res) {
            // Pool/texture was concurrently finalized; restore access without GPU readback.
            if (mprotect((void *)cur, pg, want_prot) != 0) break;
            done++;
            if (request == RES_READ_FAULT) break;
            continue;
        }
        size_t max_in_res = (res->punch_hi > cur) ? (size_t)((res->punch_hi - cur) / pg) : 1u;
        size_t chunk = npages - done;
        if (chunk > max_in_res) chunk = max_in_res;
        if (chunk == 0) chunk = 1;
        int mapped = resurrect_chunk_for_res(res, cur, chunk, want_prot, request == RES_READ_FAULT);
        nvn_pkg_res_release(res);
        if (mapped <= 0) break;
        done += (size_t)mapped;
        if (request == RES_READ_FAULT) break; // An adjacent punched texture has a different owner.
    }
    return (int)done;
}

static void *nvn_resurrect_worker(void *arg) {
    (void)arg;
    pthread_setname_np("dm-nvn-resurrect");
    crash_thread_init();
    for (;;) {
        kern_return_t kr;
        if (g_swz_cache_bytes > 0) {
            mach_timespec_t ts = { .tv_sec = 1, .tv_nsec = 0 };
            kr = semaphore_timedwait(g_work_sem, ts);
            if (kr == KERN_OPERATION_TIMED_OUT) {
                swz_cache_clear_all();
                continue;
            }
        } else {
            kr = semaphore_wait(g_work_sem);
        }
        if (kr == KERN_ABORTED) continue;
        if (kr != KERN_SUCCESS) break;

        int picked = -1;
        for (int spin = 0; spin < 64 && picked < 0; spin++) {
            for (int i = 0; i < RESURRECT_SLOTS; i++) {
                uint32_t expect = RSLOT_PENDING;
                if (atomic_compare_exchange_strong_explicit(&g_slots[i].status, &expect, RSLOT_WORKING,
                                                            memory_order_acq_rel, memory_order_relaxed)) {
                    picked = i;
                    break;
                }
            }
            if (picked < 0) sched_yield();
        }
        if (picked < 0) continue;

        uint64_t t0 = mach_absolute_time();
        uintptr_t pg_addr = g_slots[picked].page_addr;
        size_t npages = g_slots[picked].npages;
        res_request_t request = g_slots[picked].request;
        int done = resurrect_pages_batch(pg_addr, npages, request);
        uint64_t dt = mach_absolute_time() - t0;

        uint64_t cnt = (uint64_t)done;
        atomic_fetch_add_explicit(&g_res_calls, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_res_count, cnt, memory_order_relaxed);
        if (request == RES_WRITE) atomic_fetch_add_explicit(&g_res_writes, cnt, memory_order_relaxed);
        else atomic_fetch_add_explicit(&g_res_reads, cnt, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_res_ticks, dt, memory_order_relaxed);

        g_slots[picked].result = done;
        atomic_store_explicit(&g_slots[picked].status, RSLOT_DONE, memory_order_release);
        semaphore_signal(g_slots[picked].done_sem);
    }
    swz_cache_clear_all();
    return NULL;
}

static void init_worker_once(void) {
    mach_timebase_info(&g_tb);
    if (semaphore_create(mach_task_self(), &g_work_sem, SYNC_POLICY_FIFO, 0) != KERN_SUCCESS) {
        die("nvn_resurrect: semaphore_create work failed");
    }
    for (int i = 0; i < RESURRECT_SLOTS; i++) {
        atomic_init(&g_slots[i].status, RSLOT_FREE);
        if (semaphore_create(mach_task_self(), &g_slots[i].done_sem, SYNC_POLICY_FIFO, 0) != KERN_SUCCESS) {
            die("nvn_resurrect: semaphore_create slot failed");
        }
    }
    pthread_t th;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    if (pthread_create(&th, &attr, nvn_resurrect_worker, NULL) != 0) {
        die("nvn_resurrect: pthread_create failed");
    }
    pthread_attr_destroy(&attr);
    atomic_store_explicit(&g_started, 1, memory_order_release);
}

void nvn_resurrect_ensure_started(void) {
    pthread_once(&g_init_once, init_worker_once);
}

static int resurrect_request(uintptr_t page_addr, size_t npages, res_request_t request) {
    if (!atomic_load_explicit(&g_started, memory_order_acquire) || !npages) return -1;
    int idx = -1;
    for (;;) {
        uint32_t start = atomic_fetch_add_explicit(&g_rr, 1, memory_order_relaxed);
        for (uint32_t k = 0; k < RESURRECT_SLOTS; k++) {
            uint32_t i = (start + k) & (RESURRECT_SLOTS - 1);
            uint32_t expect = RSLOT_FREE;
            if (atomic_compare_exchange_strong_explicit(&g_slots[i].status, &expect, RSLOT_FILLING,
                                                        memory_order_acq_rel, memory_order_relaxed)) {
                idx = (int)i;
                break;
            }
        }
        if (idx >= 0) break;
        sched_yield();
    }
    g_slots[idx].page_addr = page_addr;
    g_slots[idx].npages = npages;
    g_slots[idx].request = request;
    g_slots[idx].result = 0;
    atomic_store_explicit(&g_slots[idx].status, RSLOT_PENDING, memory_order_release);
    semaphore_signal(g_work_sem);
    for (;;) {
        kern_return_t kr = semaphore_wait(g_slots[idx].done_sem);
        if (kr == KERN_SUCCESS) break;
        if (kr != KERN_ABORTED) {
            atomic_store_explicit(&g_slots[idx].status, RSLOT_FREE, memory_order_release);
            return -1;
        }
    }
    int done = g_slots[idx].result;
    atomic_store_explicit(&g_slots[idx].status, RSLOT_FREE, memory_order_release);
    return done;
}

static int resurrect_read_fault(uintptr_t page_addr, size_t max_pages) {
    return resurrect_request(page_addr, max_pages, RES_READ_FAULT);
}

int nvn_resurrect_pages_from_fault(uintptr_t page_addr, size_t npages, int is_write) {
    return resurrect_request(page_addr, npages, is_write ? RES_WRITE : RES_PREP_READ);
}

int nvn_resurrect_from_fault(uintptr_t page_addr, int is_write) {
    return resurrect_request(page_addr, 1u, is_write ? RES_WRITE : RES_READ_FAULT) == 1 ? 0 : -1;
}

uint64_t nvn_resurrect_calls(void) { return atomic_load_explicit(&g_res_calls, memory_order_relaxed); }

void nvn_resurrect_stats(uint64_t *count, uint64_t *read_faults, uint64_t *write_faults, uint64_t *ns_total) {
    if (count) *count = atomic_load_explicit(&g_res_count, memory_order_relaxed);
    if (read_faults) *read_faults = atomic_load_explicit(&g_res_reads, memory_order_relaxed);
    if (write_faults) *write_faults = atomic_load_explicit(&g_res_writes, memory_order_relaxed);
    if (ns_total) {
        uint64_t ticks = atomic_load_explicit(&g_res_ticks, memory_order_relaxed);
        *ns_total = g_tb.denom ? ticks * g_tb.numer / g_tb.denom : 0;
    }
}

static int punch_and_start(uintptr_t lo, size_t len) {
    nvn_resurrect_ensure_started();
    return dm_guest_reclaim_punch(lo, len);
}

__attribute__((constructor)) static void resurrect_hooks_reg(void) {
    nvn_dirty_set_resurrect_hooks(nvn_resurrect_from_fault, punch_and_start);
    nvn_dirty_set_resurrect_range_hook(nvn_resurrect_pages_from_fault);
    nvn_dirty_set_resurrect_read_hook(resurrect_read_fault);
}
