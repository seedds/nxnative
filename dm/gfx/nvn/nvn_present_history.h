// Drawable callbacks and queue-drop paths publish presentation history on different threads
// while guest timing readers inspect it. Keep each sequence number and its timing fields as
// one coherent snapshot under a private leaf mutex (never acquires renderer or queue locks).
#pragma once
#include <pthread.h>
#include <stdint.h>

#define NVN_PRESENT_HISTORY_CAP 1024
// Negative receipt from the drawable callback. A queue merge/discard is a known drop (-1).
#define NVN_PRESENT_UNTIMED (-2.0)
typedef struct { uint64_t n; double t; } nvn_present_time;
typedef struct { uint64_t n; double target, lead_ms, gap_ms; int ticks; } nvn_link_time;
typedef struct {
    pthread_mutex_t mutex;
    uint64_t last_timed;   // most recent ticket with a positive drawable presentation timestamp
    nvn_present_time presented[NVN_PRESENT_HISTORY_CAP];
    nvn_link_time link[NVN_PRESENT_HISTORY_CAP];
    nvn_present_time queued[NVN_PRESENT_HISTORY_CAP];   // t: ms from the present command buffer's commit to its GPU start
} nvn_present_history;
#define NVN_PRESENT_HISTORY_INIT {.mutex = PTHREAD_MUTEX_INITIALIZER}

static inline void nvn_present_history_put(nvn_present_history *h, uint64_t n, double t) {
    if (!n) return;
    pthread_mutex_lock(&h->mutex);
    nvn_present_time *e = &h->presented[n % NVN_PRESENT_HISTORY_CAP];
    // A delayed callback for an old wrap must not evict a newer generation.
    if (n >= e->n) {
        *e = (nvn_present_time){n, t};
        if (t > 0 && n > h->last_timed) h->last_timed = n;
    }
    pthread_mutex_unlock(&h->mutex);
}

static inline double nvn_present_history_get(nvn_present_history *h, uint64_t n) {
    if (!n) return 0;
    pthread_mutex_lock(&h->mutex);
    nvn_present_time e = h->presented[n % NVN_PRESENT_HISTORY_CAP];
    pthread_mutex_unlock(&h->mutex);
    return e.n == n ? (e.t < 0 ? -1 : e.t) : 0;
}

// The hold controller needs evidence that a particular frame missed the screen.
// Some virtual displays compose visible windows but return zero for every drawable.
// A callback without a timestamp can establish a miss once this display has supplied
// a positive timestamp. Explicit queue drops remain evidence on any display.
static inline void nvn_present_history_pacing(nvn_present_history *h, uint64_t n, uint64_t since, double *current, double *previous) {
    pthread_mutex_lock(&h->mutex);
    nvn_present_time a = h->presented[n % NVN_PRESENT_HISTORY_CAP];
    nvn_present_time b = h->presented[(n - 1) % NVN_PRESENT_HISTORY_CAP];
    *current = a.n == n && n >= since ? a.t : 0;
    if (*current == NVN_PRESENT_UNTIMED) *current = h->last_timed && h->last_timed >= since ? -1 : 0;
    *previous = n > since && b.n == n - 1 && b.t > 0 ? b.t : 0;
    pthread_mutex_unlock(&h->mutex);
}

static inline void nvn_link_history_put(nvn_present_history *h, nvn_link_time value) {
    if (!value.n) return;
    pthread_mutex_lock(&h->mutex);
    nvn_link_time *e = &h->link[value.n % NVN_PRESENT_HISTORY_CAP];
    if (value.n >= e->n) *e = value;
    pthread_mutex_unlock(&h->mutex);
}

static inline int nvn_link_history_get(nvn_present_history *h, uint64_t n, nvn_link_time *out) {
    if (!n) return 0;
    pthread_mutex_lock(&h->mutex);
    nvn_link_time e = h->link[n % NVN_PRESENT_HISTORY_CAP];
    pthread_mutex_unlock(&h->mutex);
    if (e.n != n) return 0;
    *out = e;
    return 1;
}

static inline void nvn_queue_history_put(nvn_present_history *h, uint64_t n, double ms) {
    if (!n) return;
    pthread_mutex_lock(&h->mutex);
    nvn_present_time *e = &h->queued[n % NVN_PRESENT_HISTORY_CAP];
    if (n >= e->n) *e = (nvn_present_time){n, ms};
    pthread_mutex_unlock(&h->mutex);
}

static inline int nvn_queue_history_get(nvn_present_history *h, uint64_t n, double *ms) {
    if (!n) return 0;
    pthread_mutex_lock(&h->mutex);
    nvn_present_time e = h->queued[n % NVN_PRESENT_HISTORY_CAP];
    pthread_mutex_unlock(&h->mutex);
    if (e.n != n) return 0;
    *ms = e.t;
    return 1;
}
