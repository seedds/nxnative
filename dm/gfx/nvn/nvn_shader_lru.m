#import <Foundation/Foundation.h>
#include <CoreFoundation/CoreFoundation.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include "nvn_shader_lru.h"

@interface NvnLruWeakBox : NSObject { @public __weak id sh; } @end
@implementation NvnLruWeakBox @end

struct nvn_sh_lru_entry {
    void *shader; // __unsafe_unretained NvShader * (validated via weak_box->sh before evict/rehydrate)
    void *weak_box; // CFBridgingRetain(NvnLruWeakBox *) so trim/rehydrate hold a strong retain across callbacks
    struct nvn_sh_lru_entry *prev; // toward MRU head
    struct nvn_sh_lru_entry *next; // toward LRU tail
    uint32_t base_bytes;
    uint32_t side_bytes;
    uint32_t pin_count;
    uint8_t hydrated;
    uint8_t hydrating;
    uint8_t in_list;
    uint8_t dead;
};

static pthread_mutex_t g_lru_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_lru_cv = PTHREAD_COND_INITIALIZER;
static nvn_sh_lru_entry_t *g_lru_head; // MRU
static nvn_sh_lru_entry_t *g_lru_tail; // LRU
static uint64_t g_lru_bytes;
static uint32_t g_lru_hydrated_n;
static uint32_t g_lru_total_n;
static uint64_t g_lru_evictions;
static uint64_t g_lru_rehydrations;
static uint64_t g_lru_fn_detached;

// Shared MTLFunction identity tracking (resident_refs + async_pins).
typedef struct fn_ref_slot {
    uintptr_t key; // fn_ptr (0 = empty, 1 = tombstone)
    uint32_t res_cnt;
    uint32_t async_cnt;
    uint8_t owned; // 1 once nvn_fn_lru_retain saw an NvShader resident ref
} fn_ref_slot_t;

static pthread_mutex_t g_fn_ref_mu = PTHREAD_MUTEX_INITIALIZER;
static fn_ref_slot_t *g_fn_slots;
static uint32_t g_fn_cap;
static uint32_t g_fn_live;
static uint32_t g_fn_used; // live + tombstones

static inline uint64_t fn_ptr_hash(uintptr_t p) {
    uint64_t x = (uint64_t)p;
    x ^= x >> 30;
    x *= 0xbf58476d1ce4e5b9ull;
    x ^= x >> 27;
    x *= 0x94d049bb133111ebull;
    x ^= x >> 31;
    return x;
}

static void fn_table_rehash_locked(uint32_t new_cap) {
    fn_ref_slot_t *ns = (fn_ref_slot_t *)calloc(new_cap, sizeof(fn_ref_slot_t));
    if (!ns) return;
    uint32_t mask = new_cap - 1u;
    uint32_t live = 0;
    for (uint32_t i = 0; i < g_fn_cap; i++) {
        uintptr_t k = g_fn_slots[i].key;
        if (k <= 1u) continue;
        uint32_t idx = (uint32_t)fn_ptr_hash(k) & mask;
        while (ns[idx].key) idx = (idx + 1u) & mask;
        ns[idx] = g_fn_slots[i];
        live++;
    }
    free(g_fn_slots);
    g_fn_slots = ns;
    g_fn_cap = new_cap;
    g_fn_live = live;
    g_fn_used = live;
}

static fn_ref_slot_t *fn_table_find_or_add_locked(uintptr_t k, int add) {
    if (k <= 1u) return NULL;
    if (add && (!g_fn_cap || (g_fn_used + 1u) * 10u >= g_fn_cap * 7u)) {
        uint32_t nc = g_fn_cap ? (g_fn_live * 2u >= g_fn_cap ? g_fn_cap * 2u : g_fn_cap) : 1024u;
        if (nc < 1024u) nc = 1024u;
        fn_table_rehash_locked(nc);
    }
    if (!g_fn_cap) return NULL;
    uint32_t mask = g_fn_cap - 1u;
    uint32_t idx = (uint32_t)fn_ptr_hash(k) & mask;
    uint32_t tomb = UINT32_MAX;
    for (;;) {
        uintptr_t sk = g_fn_slots[idx].key;
        if (sk == k) return &g_fn_slots[idx];
        if (sk == 0) {
            if (!add) return NULL;
            uint32_t put = tomb != UINT32_MAX ? tomb : idx;
            if (g_fn_slots[put].key == 0) g_fn_used++;
            g_fn_live++;
            g_fn_slots[put] = (fn_ref_slot_t){.key = k, .res_cnt = 0, .async_cnt = 0};
            return &g_fn_slots[put];
        }
        if (sk == 1u && tomb == UINT32_MAX) tomb = idx;
        idx = (idx + 1u) & mask;
    }
}

uint64_t nvn_shlib_lru_cap_bytes(void) {
    const char *e = getenv("DM_NVN_SHLIB_LRU_MB");
    if (!e || !*e) return 64ull << 20;
    long long mb = atoll(e);
    if (mb <= 0) return 0;
    return (uint64_t)mb << 20;
}

int nvn_msl_img_dontneed_on(void) {
    const char *e = getenv("DM_MSL_IMG_DONTNEED");
    return !(e && !strcmp(e, "0"));
}

int nvn_arch_trim_on(void) {
    const char *e = getenv("DM_NVN_ARCH_TRIM");
    return !(e && !strcmp(e, "0"));
}

int nvn_c1_lazy_on(void) {
    const char *e = getenv("DM_NVN_C1_LAZY");
    return !(e && !strcmp(e, "0"));
}

static void lru_unlink_locked(nvn_sh_lru_entry_t *e) {
    if (!e->in_list) return;
    if (e->prev) e->prev->next = e->next;
    else g_lru_head = e->next;
    if (e->next) e->next->prev = e->prev;
    else g_lru_tail = e->prev;
    e->prev = e->next = NULL;
    e->in_list = 0;
}

static void lru_push_front_locked(nvn_sh_lru_entry_t *e) {
    if (e->in_list) lru_unlink_locked(e);
    e->prev = NULL;
    e->next = g_lru_head;
    if (g_lru_head) g_lru_head->prev = e;
    g_lru_head = e;
    if (!g_lru_tail) g_lru_tail = e;
    e->in_list = 1;
}

static uint32_t entry_total_bytes(const nvn_sh_lru_entry_t *e) {
    uint64_t s = (uint64_t)e->base_bytes + (uint64_t)e->side_bytes;
    return s > UINT32_MAX ? UINT32_MAX : (uint32_t)s;
}

nvn_sh_lru_entry_t *nvn_sh_lru_register(void *shader, uint32_t bytes, int hydrated) {
    nvn_sh_lru_entry_t *e = (nvn_sh_lru_entry_t *)calloc(1, sizeof(*e));
    if (!e) return NULL;
    e->shader = shader;
    NvnLruWeakBox *wb = [NvnLruWeakBox new];
    wb->sh = (__bridge id)shader;
    e->weak_box = (void *)CFBridgingRetain(wb);
    e->base_bytes = bytes ? bytes : 65536u;
    e->hydrated = hydrated ? 1 : 0;
    pthread_mutex_lock(&g_lru_mu);
    g_lru_total_n++;
    if (e->hydrated) {
        g_lru_hydrated_n++;
        g_lru_bytes += entry_total_bytes(e);
        lru_push_front_locked(e);
    }
    pthread_mutex_unlock(&g_lru_mu);
    return e;
}

void nvn_sh_lru_unregister(nvn_sh_lru_entry_t *e) {
    if (!e) return;
    pthread_mutex_lock(&g_lru_mu);
    while (e->hydrating) pthread_cond_wait(&g_lru_cv, &g_lru_mu);
    if (e->hydrated) {
        uint64_t b = entry_total_bytes(e);
        g_lru_bytes = g_lru_bytes >= b ? g_lru_bytes - b : 0;
        if (g_lru_hydrated_n) g_lru_hydrated_n--;
        e->hydrated = 0;
    }
    lru_unlink_locked(e);
    if (g_lru_total_n) g_lru_total_n--;
    e->dead = 1;
    void *wb = e->weak_box;
    e->weak_box = NULL;
    pthread_mutex_unlock(&g_lru_mu);
    if (wb) CFRelease(wb);
    free(e);
}

void nvn_sh_lru_add_bytes(nvn_sh_lru_entry_t *e, uint32_t extra_bytes) {
    if (!e || !extra_bytes) return;
    pthread_mutex_lock(&g_lru_mu);
    uint64_t ns = (uint64_t)e->side_bytes + extra_bytes;
    uint32_t add = ns > UINT32_MAX ? (UINT32_MAX - e->side_bytes) : extra_bytes;
    e->side_bytes += add;
    if (e->hydrated) g_lru_bytes += add;
    pthread_mutex_unlock(&g_lru_mu);
}

static void pin_capture_locked(nvn_shader_pin_t *pin, nvn_sh_lru_entry_t *e, void *shader,
                               const nvn_sh_lru_ops_t *ops) {
    if (!ops || !ops->snapshot_fns || !shader) return;
    int fn_room = (int)(sizeof(pin->fns) / sizeof(pin->fns[0])) - pin->n_fns;
    int lib_room = (int)(sizeof(pin->libs) / sizeof(pin->libs[0])) - pin->n_libs;
    int nf = 0, nl = 0;
    void *fbuf[32], *lbuf[16];
    int fmax = fn_room > 32 ? 32 : (fn_room > 0 ? fn_room : 0);
    int lmax = lib_room > 16 ? 16 : (lib_room > 0 ? lib_room : 0);
    if (!fmax && !lmax) return;
    ops->snapshot_fns(shader, fbuf, &nf, fmax, lbuf, &nl, lmax);
    for (int i = 0; i < nf && pin->n_fns < (int)(sizeof(pin->fns) / sizeof(pin->fns[0])); i++) {
        if (fbuf[i]) { CFRetain(fbuf[i]); pin->fns[pin->n_fns++] = fbuf[i]; }
    }
    for (int i = 0; i < nl && pin->n_libs < (int)(sizeof(pin->libs) / sizeof(pin->libs[0])); i++) {
        if (lbuf[i]) { CFRetain(lbuf[i]); pin->libs[pin->n_libs++] = lbuf[i]; }
    }
    (void)e;
}

void nvn_shader_pin_init(nvn_shader_pin_t *pin) {
    if (pin) memset(pin, 0, sizeof(*pin));
}

void nvn_shader_pin_add(nvn_shader_pin_t *pin, nvn_sh_lru_entry_t *e, void *shader,
                        const nvn_sh_lru_ops_t *ops, void *ctx) {
    if (!pin || !shader) return;
    if (!e) {
        // Untracked / synthetic shader: snapshot strong refs without LRU state.
        pthread_mutex_lock(&g_lru_mu);
        pin_capture_locked(pin, NULL, shader, ops);
        pthread_mutex_unlock(&g_lru_mu);
        return;
    }
    for (int i = 0; i < pin->n_entries; i++) {
        if (pin->entries[i] == e) return;
    }
    int need_trim = 0;
    uint64_t cap = nvn_shlib_lru_cap_bytes();
    pthread_mutex_lock(&g_lru_mu);
    e->pin_count++;
    while (e->hydrating) pthread_cond_wait(&g_lru_cv, &g_lru_mu);
    if (!e->hydrated && ops && ops->rehydrate) {
        e->hydrating = 1;
        pthread_mutex_unlock(&g_lru_mu);
        ops->rehydrate(shader, ctx);
        pthread_mutex_lock(&g_lru_mu);
        e->hydrated = 1;
        e->hydrating = 0;
        e->side_bytes = 0;
        g_lru_hydrated_n++;
        g_lru_bytes += entry_total_bytes(e);
        g_lru_rehydrations++;
        lru_push_front_locked(e);
        pthread_cond_broadcast(&g_lru_cv);
        need_trim = cap > 0 && g_lru_bytes > cap;
    } else if (e->hydrated) {
        lru_push_front_locked(e);
    }
    pin_capture_locked(pin, e, shader, ops);
    if (pin->n_entries < (int)(sizeof(pin->entries) / sizeof(pin->entries[0]))) {
        pin->entries[pin->n_entries++] = e;
    } else {
        // Should never happen (at most 4 shader stages per draw/dispatch), keep balanced.
        e->pin_count--;
    }
    pthread_mutex_unlock(&g_lru_mu);
    if (need_trim) nvn_sh_lru_trim(cap, ops, ctx);
}

void nvn_shader_pin_end(nvn_shader_pin_t *pin, const nvn_sh_lru_ops_t *ops, void *ctx) {
    if (!pin) return;
    for (int i = 0; i < pin->n_fns; i++) {
        if (pin->fns[i]) CFRelease(pin->fns[i]);
    }
    for (int i = 0; i < pin->n_libs; i++) {
        if (pin->libs[i]) CFRelease(pin->libs[i]);
    }
    if (pin->n_entries > 0) {
        pthread_mutex_lock(&g_lru_mu);
        for (int i = 0; i < pin->n_entries; i++) {
            nvn_sh_lru_entry_t *e = pin->entries[i];
            if (e && e->pin_count) e->pin_count--;
        }
        uint64_t cap = nvn_shlib_lru_cap_bytes();
        int need_trim = cap > 0 && g_lru_bytes > cap;
        pthread_mutex_unlock(&g_lru_mu);
        if (need_trim && ops && ops->evict) nvn_sh_lru_trim(cap, ops, ctx);
    }
    memset(pin, 0, sizeof(*pin));
}

uint32_t nvn_sh_lru_trim(uint64_t cap_bytes, const nvn_sh_lru_ops_t *ops, void *ctx) {
    if (cap_bytes == UINT64_MAX) cap_bytes = nvn_shlib_lru_cap_bytes();
    if (!cap_bytes || !ops || !ops->evict) return 0;
    uint32_t evicted = 0;
    for (;;) {
        pthread_mutex_lock(&g_lru_mu);
        if (g_lru_bytes <= cap_bytes) {
            pthread_mutex_unlock(&g_lru_mu);
            break;
        }
        nvn_sh_lru_entry_t *v = g_lru_tail;
        while (v && (!v->hydrated || v->pin_count > 0 || v->hydrating || v->dead)) {
            v = v->prev;
        }
        if (!v) {
            pthread_mutex_unlock(&g_lru_mu);
            break;
        }
        uint64_t b = entry_total_bytes(v);
        v->hydrated = 0;
        v->hydrating = 1;
        v->side_bytes = 0;
        g_lru_bytes = g_lru_bytes >= b ? g_lru_bytes - b : 0;
        if (g_lru_hydrated_n) g_lru_hydrated_n--;
        lru_unlink_locked(v);
        g_lru_evictions++;
        NvnLruWeakBox *wb = (__bridge NvnLruWeakBox *)v->weak_box;
        id strong_sh = wb ? wb->sh : nil;
        pthread_mutex_unlock(&g_lru_mu);

        if (strong_sh) ops->evict((__bridge void *)strong_sh, ctx);
        strong_sh = nil;

        pthread_mutex_lock(&g_lru_mu);
        v->hydrating = 0;
        pthread_cond_broadcast(&g_lru_cv);
        pthread_mutex_unlock(&g_lru_mu);
        evicted++;
    }
    return evicted;
}

void nvn_fn_lru_retain(const void *fn_ptr) {
    if (!fn_ptr) return;
    pthread_mutex_lock(&g_fn_ref_mu);
    fn_ref_slot_t *s = fn_table_find_or_add_locked((uintptr_t)fn_ptr, 1);
    if (s) { s->res_cnt++; s->owned = 1; }
    pthread_mutex_unlock(&g_fn_ref_mu);
}

void nvn_fn_lru_release(const void *fn_ptr, void (*on_zero)(const void *fn_ptr)) {
    if (!fn_ptr) return;
    int drop = 0;
    pthread_mutex_lock(&g_fn_ref_mu);
    fn_ref_slot_t *s = fn_table_find_or_add_locked((uintptr_t)fn_ptr, 0);
    if (s) {
        if (s->res_cnt) s->res_cnt--;
        if (!s->res_cnt && !s->async_cnt) {
            drop = s->owned;
            s->key = 1u; // tombstone
            if (g_fn_live) g_fn_live--;
        }
    }
    if (drop && on_zero) on_zero(fn_ptr);
    pthread_mutex_unlock(&g_fn_ref_mu);
    if (drop && on_zero) {
        pthread_mutex_lock(&g_lru_mu);
        g_lru_fn_detached++;
        pthread_mutex_unlock(&g_lru_mu);
    }
}

void nvn_fn_pin_async(const void *fn_ptr) {
    if (!fn_ptr) return;
    pthread_mutex_lock(&g_fn_ref_mu);
    fn_ref_slot_t *s = fn_table_find_or_add_locked((uintptr_t)fn_ptr, 1);
    if (s) s->async_cnt++;
    pthread_mutex_unlock(&g_fn_ref_mu);
}

void nvn_fn_unpin_async(const void *fn_ptr, void (*on_zero)(const void *fn_ptr)) {
    if (!fn_ptr) return;
    int drop = 0;
    pthread_mutex_lock(&g_fn_ref_mu);
    fn_ref_slot_t *s = fn_table_find_or_add_locked((uintptr_t)fn_ptr, 0);
    if (s) {
        if (s->async_cnt) s->async_cnt--;
        if (!s->res_cnt && !s->async_cnt) {
            drop = s->owned;
            s->key = 1u;
            if (g_fn_live) g_fn_live--;
        }
    }
    if (drop && on_zero) on_zero(fn_ptr);
    pthread_mutex_unlock(&g_fn_ref_mu);
    if (drop && on_zero) {
        pthread_mutex_lock(&g_lru_mu);
        g_lru_fn_detached++;
        pthread_mutex_unlock(&g_lru_mu);
    }
}

void nvn_sh_lru_stats(nvn_sh_lru_stats_t *out) {
    if (!out) return;
    memset(out, 0, sizeof(*out));
    out->cap_bytes = nvn_shlib_lru_cap_bytes();
    pthread_mutex_lock(&g_lru_mu);
    out->hydrated_bytes = g_lru_bytes;
    out->hydrated_count = g_lru_hydrated_n;
    out->total_count = g_lru_total_n;
    out->evictions = g_lru_evictions;
    out->rehydrations = g_lru_rehydrations;
    out->fn_tags_detached = g_lru_fn_detached;
    pthread_mutex_unlock(&g_lru_mu);
}

void nvn_sh_lru_reset_for_test(void) {
    pthread_mutex_lock(&g_lru_mu);
    g_lru_head = g_lru_tail = NULL;
    g_lru_bytes = 0;
    g_lru_hydrated_n = 0;
    g_lru_total_n = 0;
    g_lru_evictions = 0;
    g_lru_rehydrations = 0;
    g_lru_fn_detached = 0;
    pthread_mutex_unlock(&g_lru_mu);
    pthread_mutex_lock(&g_fn_ref_mu);
    free(g_fn_slots);
    g_fn_slots = NULL;
    g_fn_cap = g_fn_live = g_fn_used = 0;
    pthread_mutex_unlock(&g_fn_ref_mu);
}
