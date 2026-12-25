// Shared atomic residency & anti-double-eviction registry for uploaded textures.
#include "nvn_pkg_residency.h"
#include <pthread.h>
#include <sched.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef struct pkg_res_slot {
    nvn_pkg_res_t pub; // Must stay first so (nvn_pkg_res_t *) == (pkg_res_slot_t *)
    _Atomic uint32_t refs;
    _Atomic uint32_t punched_pages;
    uint32_t tab_idx;
    uint8_t in_table;
} pkg_res_slot_t;

// Leaf mutex: NEVER acquired inside g_slot_mu, g_rmu, g_smu, g_res_mu, or g_res_commit_mu,
// and NEVER held across GPU work, VM syscalls, or BUSY waits.
static pthread_mutex_t g_pkg_res_mu = PTHREAD_MUTEX_INITIALIZER;
static pkg_res_slot_t **g_tab;
static size_t g_ntab, g_ctab;

static inline pkg_res_slot_t *slot_of(nvn_pkg_res_t *res) {
    return (pkg_res_slot_t *)res;
}

static size_t host_pg(void) {
    static size_t pg;
    if (!pg) pg = (size_t)getpagesize();
    return pg;
}

static void slot_destroy(pkg_res_slot_t *s) {
    if (!s) return;
    if (s->pub.tex_cf) {
        CFRelease(s->pub.tex_cf);
        s->pub.tex_cf = NULL;
    }
    free(s->pub.tex_meta);
    s->pub.tex_meta = NULL;
    free(s);
}

void nvn_pkg_res_retain(nvn_pkg_res_t *res) {
    if (!res) return;
    atomic_fetch_add_explicit(&slot_of(res)->refs, 1, memory_order_relaxed);
}

void nvn_pkg_res_release(nvn_pkg_res_t *res) {
    if (!res) return;
    pkg_res_slot_t *s = slot_of(res);
    if (atomic_fetch_sub_explicit(&s->refs, 1, memory_order_acq_rel) == 1) {
        nvn_pkg_res_wait_idle(res);
        slot_destroy(s);
    }
}

void nvn_pkg_res_wait_idle(nvn_pkg_res_t *res) {
    if (!res) return;
    while (atomic_load_explicit(&res->state, memory_order_acquire) & PKG_RES_BUSY) {
        sched_yield();
    }
}

nvn_pkg_res_t *nvn_pkg_res_register(uintptr_t pkg_base, size_t pkg_size, uint64_t up_gen,
                                    CFTypeRef tex_cf, const nvn_pkg_res_meta_t *meta, uint32_t extra_flags) {
    pkg_res_slot_t *s = calloc(1, sizeof *s);
    if (!s) return NULL;
    size_t pg = host_pg();
    uintptr_t plo = 0, phi = 0;
    if (pkg_base && pkg_size >= pg) {
        uintptr_t end = pkg_base <= UINTPTR_MAX - pkg_size ? pkg_base + pkg_size : UINTPTR_MAX;
        uintptr_t lo = (pkg_base + pg - 1) & ~(pg - 1);
        uintptr_t hi = end & ~(pg - 1);
        if (hi > lo) { plo = lo; phi = hi; }
    }
    nvn_pkg_res_meta_t *mcopy = NULL;
    if (meta) {
        mcopy = malloc(sizeof *mcopy);
        if (!mcopy) { free(s); return NULL; }
        *mcopy = *meta;
    }
    uint32_t st = PKG_RES_GUEST_RESIDENT | (tex_cf ? PKG_RES_GPU_RESIDENT : 0u) | (extra_flags & PKG_RES_PERMANENT);
    if (!plo || !phi || !tex_cf || !mcopy) st |= PKG_RES_PERMANENT;

    static _Atomic uint64_t g_next_uid;
    s->pub.uid = atomic_fetch_add_explicit(&g_next_uid, 1, memory_order_relaxed) + 1u;
    s->pub.punch_lo = plo;
    s->pub.punch_hi = phi;
    s->pub.pkg_base = pkg_base;
    s->pub.pkg_size = pkg_size;
    s->pub.up_gen = up_gen;
    s->pub.last_use_fence = 0;
    s->pub.tex_meta = mcopy;
    s->pub.tex_cf = tex_cf ? CFRetain(tex_cf) : NULL;
    atomic_init(&s->refs, 1);
    atomic_init(&s->punched_pages, 0);

    pthread_mutex_lock(&g_pkg_res_mu);
    if (plo < phi) {
        for (size_t i = 0; i < g_ntab; i++) {
            pkg_res_slot_t *e = g_tab[i];
            if (e->pub.punch_lo < phi && e->pub.punch_hi > plo) {
                atomic_fetch_or_explicit(&e->pub.state, PKG_RES_PERMANENT, memory_order_release);
                st |= PKG_RES_PERMANENT;
            }
        }
    }
    atomic_init(&s->pub.state, st);
    if (g_ntab == g_ctab) {
        size_t ncap = g_ctab ? g_ctab * 2 : 256;
        pkg_res_slot_t **grown = realloc(g_tab, ncap * sizeof *g_tab);
        if (!grown) {
            pthread_mutex_unlock(&g_pkg_res_mu);
            slot_destroy(s);
            return NULL;
        }
        g_tab = grown;
        g_ctab = ncap;
    }
    s->tab_idx = (uint32_t)g_ntab;
    s->in_table = 1;
    g_tab[g_ntab++] = s;
    pthread_mutex_unlock(&g_pkg_res_mu);
    return &s->pub;
}

void nvn_pkg_res_unregister(nvn_pkg_res_t *res) {
    if (!res) return;
    pkg_res_slot_t *s = slot_of(res);
    pthread_mutex_lock(&g_pkg_res_mu);
    if (s->in_table) {
        uint32_t idx = s->tab_idx;
        pkg_res_slot_t *last = g_tab[--g_ntab];
        if (idx < g_ntab) {
            g_tab[idx] = last;
            last->tab_idx = idx;
        }
        s->in_table = 0;
    }
    pthread_mutex_unlock(&g_pkg_res_mu);
    atomic_fetch_or_explicit(&res->state, PKG_RES_PERMANENT, memory_order_release);
    nvn_pkg_res_wait_idle(res);
    nvn_pkg_res_release(res);
}

void nvn_pkg_res_detach_range(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo) return;
    for (;;) {
        pkg_res_slot_t *wait_buf[64];
        size_t nwait = 0;
        int more = 0;
        pthread_mutex_lock(&g_pkg_res_mu);
        for (size_t i = 0; i < g_ntab; ) {
            pkg_res_slot_t *s = g_tab[i];
            uintptr_t e_end = s->pub.pkg_base <= UINTPTR_MAX - s->pub.pkg_size
                              ? s->pub.pkg_base + s->pub.pkg_size : UINTPTR_MAX;
            if (s->pub.pkg_base < hi && e_end > lo) {
                pkg_res_slot_t *last = g_tab[--g_ntab];
                if (i < g_ntab) {
                    g_tab[i] = last;
                    last->tab_idx = (uint32_t)i;
                }
                s->in_table = 0;
                atomic_fetch_or_explicit(&s->pub.state, PKG_RES_PERMANENT, memory_order_release);
                if (nwait < 64) {
                    atomic_fetch_add_explicit(&s->refs, 1, memory_order_relaxed);
                    wait_buf[nwait++] = s;
                }
                if (nwait == 64) { more = 1; break; }
            } else {
                i++;
            }
        }
        pthread_mutex_unlock(&g_pkg_res_mu);
        for (size_t i = 0; i < nwait; i++) {
            nvn_pkg_res_wait_idle(&wait_buf[i]->pub);
            nvn_pkg_res_release(&wait_buf[i]->pub);
        }
        if (!more) break;
    }
}

nvn_pkg_res_t *nvn_pkg_res_find_and_retain(uintptr_t page_addr) {
    pkg_res_slot_t *found = NULL;
    pthread_mutex_lock(&g_pkg_res_mu);
    for (size_t i = 0; i < g_ntab; i++) {
        pkg_res_slot_t *e = g_tab[i];
        if (page_addr >= e->pub.punch_lo && page_addr < e->pub.punch_hi) {
            atomic_fetch_add_explicit(&e->refs, 1, memory_order_relaxed);
            found = e;
            break;
        }
    }
    pthread_mutex_unlock(&g_pkg_res_mu);
    return found ? &found->pub : NULL;
}

void nvn_pkg_res_mark_permanent(nvn_pkg_res_t *res) {
    if (!res) return;
    atomic_fetch_or_explicit(&res->state, PKG_RES_PERMANENT, memory_order_release);
}

void nvn_pkg_res_mark_permanent_range(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo) return;
    pthread_mutex_lock(&g_pkg_res_mu);
    for (size_t i = 0; i < g_ntab; i++) {
        pkg_res_slot_t *e = g_tab[i];
        uintptr_t e_end = e->pub.pkg_base <= UINTPTR_MAX - e->pub.pkg_size ? e->pub.pkg_base + e->pub.pkg_size : UINTPTR_MAX;
        if (e->pub.pkg_base < hi && e_end > lo) {
            atomic_fetch_or_explicit(&e->pub.state, PKG_RES_PERMANENT, memory_order_release);
        }
    }
    pthread_mutex_unlock(&g_pkg_res_mu);
}

void nvn_pkg_res_update_tex(nvn_pkg_res_t *res, CFTypeRef new_tex_cf, uint64_t up_gen, const nvn_pkg_res_meta_t *meta) {
    if (!res) return;
    // Acquire PKG_RES_BUSY so concurrent readers/workers wait before tex_cf / tex_meta swap.
    for (;;) {
        uint32_t s = atomic_load_explicit(&res->state, memory_order_acquire);
        if (s & PKG_RES_BUSY) { sched_yield(); continue; }
        if (atomic_compare_exchange_weak_explicit(&res->state, &s, s | PKG_RES_BUSY,
                                                  memory_order_acq_rel, memory_order_acquire))
            break;
    }
    const void *old_cf = res->tex_cf;
    res->tex_cf = new_tex_cf ? CFRetain(new_tex_cf) : NULL;
    res->up_gen = up_gen;
    if (meta && res->tex_meta) *(nvn_pkg_res_meta_t *)res->tex_meta = *meta;
    uint32_t cur = atomic_load_explicit(&res->state, memory_order_relaxed);
    uint32_t next = (cur & ~(PKG_RES_GPU_VOLATILE | PKG_RES_BUSY));
    if (res->tex_cf) next |= PKG_RES_GPU_RESIDENT;
    else next &= ~PKG_RES_GPU_RESIDENT;
    atomic_store_explicit(&res->state, next, memory_order_release);
    if (old_cf) CFRelease(old_cf);
}

void nvn_pkg_res_note_use(nvn_pkg_res_t *res, uint64_t fence) {
    if (!res) return;
    if (fence > res->last_use_fence) res->last_use_fence = fence;
}

bool nvn_pkg_res_try_begin_punch(nvn_pkg_res_t *res) {
    if (!res || res->punch_hi <= res->punch_lo) return false;
    uint32_t s = atomic_load_explicit(&res->state, memory_order_acquire);
    const uint32_t want = PKG_RES_GUEST_RESIDENT | PKG_RES_GPU_RESIDENT;
    const uint32_t mask = PKG_RES_GUEST_RESIDENT | PKG_RES_GPU_RESIDENT | PKG_RES_GUEST_PUNCHED |
                          PKG_RES_GPU_VOLATILE | PKG_RES_BUSY | PKG_RES_PERMANENT;
    if ((s & mask) != want) return false;
    return atomic_compare_exchange_strong_explicit(&res->state, &s, s | PKG_RES_BUSY,
                                                   memory_order_acq_rel, memory_order_acquire);
}

void nvn_pkg_res_commit_punch(nvn_pkg_res_t *res, uint32_t punched_pages) {
    if (!res) return;
    pkg_res_slot_t *sl = slot_of(res);
    atomic_store_explicit(&sl->punched_pages, punched_pages, memory_order_release);
    uint32_t s = atomic_load_explicit(&res->state, memory_order_relaxed);
    uint32_t next = (s & ~(PKG_RES_GUEST_RESIDENT | PKG_RES_BUSY)) | PKG_RES_GUEST_PUNCHED;
    atomic_store_explicit(&res->state, next, memory_order_release);
}

void nvn_pkg_res_abort_punch(nvn_pkg_res_t *res) {
    if (!res) return;
    atomic_fetch_and_explicit(&res->state, ~PKG_RES_BUSY, memory_order_release);
}

bool nvn_pkg_res_try_begin_resurrect(nvn_pkg_res_t *res) {
    if (!res) return false;
    for (;;) {
        uint32_t s = atomic_load_explicit(&res->state, memory_order_acquire);
        if (s & PKG_RES_BUSY) { sched_yield(); continue; }
        if ((s & (PKG_RES_GPU_RESIDENT | PKG_RES_GUEST_PUNCHED | PKG_RES_GPU_VOLATILE)) !=
            (PKG_RES_GPU_RESIDENT | PKG_RES_GUEST_PUNCHED))
            return false;
        if (atomic_compare_exchange_weak_explicit(&res->state, &s, s | PKG_RES_BUSY,
                                                  memory_order_acq_rel, memory_order_acquire))
            return true;
    }
}

int nvn_pkg_res_commit_resurrect_pages(nvn_pkg_res_t *res, uint32_t npages) {
    if (!res) return 1;
    if (!npages) npages = 1;
    pkg_res_slot_t *sl = slot_of(res);
    uint32_t prev = atomic_fetch_sub_explicit(&sl->punched_pages, npages, memory_order_acq_rel);
    uint32_t s = atomic_load_explicit(&res->state, memory_order_relaxed);
    uint32_t next = s & ~PKG_RES_BUSY;
    int all_done = (prev <= npages);
    if (all_done) {
        atomic_store_explicit(&sl->punched_pages, 0, memory_order_relaxed);
        next = (next & ~PKG_RES_GUEST_PUNCHED) | PKG_RES_GUEST_RESIDENT;
    }
    atomic_store_explicit(&res->state, next, memory_order_release);
    return all_done;
}

void nvn_pkg_res_commit_resurrect_page(nvn_pkg_res_t *res) {
    (void)nvn_pkg_res_commit_resurrect_pages(res, 1);
}

void nvn_pkg_res_abort_resurrect(nvn_pkg_res_t *res) {
    if (!res) return;
    atomic_fetch_and_explicit(&res->state, ~PKG_RES_BUSY, memory_order_release);
}

bool nvn_pkg_res_try_begin_volatile(nvn_pkg_res_t *res) {
    if (!res) return false;
    uint32_t s = atomic_load_explicit(&res->state, memory_order_acquire);
    const uint32_t want = PKG_RES_GUEST_RESIDENT | PKG_RES_GPU_RESIDENT;
    const uint32_t mask = PKG_RES_GUEST_RESIDENT | PKG_RES_GPU_RESIDENT | PKG_RES_GUEST_PUNCHED |
                          PKG_RES_GPU_VOLATILE | PKG_RES_BUSY | PKG_RES_PERMANENT;
    if ((s & mask) != want) return false;
    return atomic_compare_exchange_strong_explicit(&res->state, &s, s | PKG_RES_BUSY,
                                                   memory_order_acq_rel, memory_order_acquire);
}

void nvn_pkg_res_commit_volatile(nvn_pkg_res_t *res) {
    if (!res) return;
    uint32_t s = atomic_load_explicit(&res->state, memory_order_relaxed);
    uint32_t next = (s & ~(PKG_RES_GPU_RESIDENT | PKG_RES_BUSY)) | PKG_RES_GPU_VOLATILE;
    atomic_store_explicit(&res->state, next, memory_order_release);
}

void nvn_pkg_res_abort_volatile(nvn_pkg_res_t *res) {
    if (!res) return;
    atomic_fetch_and_explicit(&res->state, ~PKG_RES_BUSY, memory_order_release);
}

bool nvn_pkg_res_try_restore_gpu(nvn_pkg_res_t *res) {
    if (!res) return false;
    for (;;) {
        uint32_t s = atomic_load_explicit(&res->state, memory_order_acquire);
        if (s & PKG_RES_BUSY) { sched_yield(); continue; }
        if (!(s & PKG_RES_GPU_VOLATILE)) return false;
        if (atomic_compare_exchange_weak_explicit(&res->state, &s, s | PKG_RES_BUSY,
                                                  memory_order_acq_rel, memory_order_acquire))
            return true;
    }
}

void nvn_pkg_res_commit_restore_gpu(nvn_pkg_res_t *res, int was_purged) {
    if (!res) return;
    uint32_t s = atomic_load_explicit(&res->state, memory_order_relaxed);
    uint32_t next;
    if (was_purged) {
        // Keep GPU_RESIDENT cleared (and BUSY cleared so mark_gpu_fresh or caller handles re-upload;
        // GUEST_RESIDENT is guaranteed set, preserving the quiescent invariant).
        next = s & ~(PKG_RES_GPU_VOLATILE | PKG_RES_GPU_RESIDENT | PKG_RES_BUSY);
    } else {
        next = (s & ~(PKG_RES_GPU_VOLATILE | PKG_RES_BUSY)) | PKG_RES_GPU_RESIDENT;
    }
    atomic_store_explicit(&res->state, next, memory_order_release);
}

void nvn_pkg_res_mark_gpu_fresh(nvn_pkg_res_t *res) {
    if (!res) return;
    uint32_t s = atomic_load_explicit(&res->state, memory_order_acquire);
    uint32_t next;
    do {
        next = (s & ~(PKG_RES_GPU_VOLATILE | PKG_RES_BUSY)) | PKG_RES_GPU_RESIDENT;
    } while (!atomic_compare_exchange_weak_explicit(&res->state, &s, next,
                                                    memory_order_release, memory_order_acquire));
}

size_t nvn_pkg_res_snapshot(nvn_pkg_res_t **out, size_t max_out) {
    if (!out || !max_out) return 0;
    size_t n = 0;
    pthread_mutex_lock(&g_pkg_res_mu);
    n = g_ntab < max_out ? g_ntab : max_out;
    for (size_t i = 0; i < n; i++) {
        pkg_res_slot_t *e = g_tab[i];
        atomic_fetch_add_explicit(&e->refs, 1, memory_order_relaxed);
        out[i] = &e->pub;
    }
    pthread_mutex_unlock(&g_pkg_res_mu);
    return n;
}

nvn_pkg_res_t **nvn_pkg_res_snapshot_all(size_t *count_out) {
    if (count_out) *count_out = 0;
    pthread_mutex_lock(&g_pkg_res_mu);
    size_t n = g_ntab;
    nvn_pkg_res_t **arr = n ? malloc(n * sizeof *arr) : NULL;
    if (arr) {
        for (size_t i = 0; i < n; i++) {
            pkg_res_slot_t *e = g_tab[i];
            atomic_fetch_add_explicit(&e->refs, 1, memory_order_relaxed);
            arr[i] = &e->pub;
        }
        if (count_out) *count_out = n;
    }
    pthread_mutex_unlock(&g_pkg_res_mu);
    return arr;
}

void nvn_pkg_res_snapshot_release(nvn_pkg_res_t **arr, size_t n) {
    if (!arr) return;
    for (size_t i = 0; i < n; i++) nvn_pkg_res_release(arr[i]);
}

bool nvn_pkg_res_has_volatile_candidates(void) {
    const uint32_t want = PKG_RES_GUEST_RESIDENT | PKG_RES_GPU_RESIDENT;
    const uint32_t mask = PKG_RES_GUEST_RESIDENT | PKG_RES_GPU_RESIDENT | PKG_RES_GUEST_PUNCHED |
                          PKG_RES_GPU_VOLATILE | PKG_RES_BUSY | PKG_RES_PERMANENT;
    bool found = false;
    pthread_mutex_lock(&g_pkg_res_mu);
    for (size_t i = 0; i < g_ntab; i++) {
        uint32_t s = atomic_load_explicit(&g_tab[i]->pub.state, memory_order_relaxed);
        if ((s & mask) == want) { found = true; break; }
    }
    pthread_mutex_unlock(&g_pkg_res_mu);
    return found;
}

void nvn_pkg_res_stats(uint64_t *live_count, uint64_t *punched_bytes, uint64_t *volatile_count) {
    uint64_t lc = 0, pb = 0, vc = 0;
    pthread_mutex_lock(&g_pkg_res_mu);
    lc = g_ntab;
    for (size_t i = 0; i < g_ntab; i++) {
        pkg_res_slot_t *e = g_tab[i];
        uint32_t s = atomic_load_explicit(&e->pub.state, memory_order_relaxed);
        if (s & PKG_RES_GUEST_PUNCHED) {
            pb += (uint64_t)atomic_load_explicit(&e->punched_pages, memory_order_relaxed) * host_pg();
        }
        if (s & PKG_RES_GPU_VOLATILE) vc++;
    }
    pthread_mutex_unlock(&g_pkg_res_mu);
    if (live_count) *live_count = lc;
    if (punched_bytes) *punched_bytes = pb;
    if (volatile_count) *volatile_count = vc;
}
