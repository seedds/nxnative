// Select a Metal queue for compute only on streams that repeatedly wait in both directions.
// The replay thread samples completed GPU intervals. A trial changes routing, never the
// guest synchronization, queue timelines, rendering resolution or frame-step inputs.
#pragma once
#include <stdint.h>
#include <stdlib.h>

enum { Q2_SAMPLES = 96, Q2_SETTLE = 16, Q2_RECHECK = 600 };
typedef struct {
    uint64_t wants, draws, passes;
    float gpu[Q2_SAMPLES], p50, p90;
    unsigned n;
} q2_window;
typedef struct {
    q2_window multi, trial;
    unsigned busy, age, cool, changed;
    int single, selected;
} q2_tuner;
enum { Q2_STAY, Q2_TRY_SINGLE, Q2_KEEP_SINGLE, Q2_RETURN_MULTI, Q2_NEW_STREAM };

static int q2_float_compare(const void *pa, const void *pb) {
    float a = *(const float *)pa, b = *(const float *)pb;
    return (a > b) - (a < b);
}
static void q2_percentiles(q2_window *w) {
    if (!w->n) return;
    qsort(w->gpu, w->n, sizeof(w->gpu[0]), q2_float_compare);
    w->p50 = w->gpu[(w->n - 1) / 2];
    w->p90 = w->gpu[(w->n * 9 - 1) / 10];
}
static int q2_similar(uint64_t a, uint64_t b) {
    return a * 4 <= b * 5 && b * 4 <= a * 5;
}
static int q2_tune_step(q2_tuner *s, uint64_t wants, uint64_t wait0, uint64_t wait1,
                        uint64_t draws, uint64_t passes, double gpu_ms) {
    if (s->selected) {
        // A new compute workload gets its own measurement. Camera motion can change the
        // draw count without changing the synchronization pattern.
        if (q2_similar(wants * Q2_SAMPLES, s->trial.wants)) s->changed = 0;
        else if (++s->changed >= 60) { *s = (q2_tuner){0}; return Q2_NEW_STREAM; }
        return Q2_STAY;
    }
    if (s->cool) { s->cool--; return Q2_STAY; }
    int coupled = wants >= 4 && wait0 >= 2 && wait1 >= 2 && (wait0 + wait1) * 2 >= wants;
    if (!s->single && !s->age && !coupled) return Q2_STAY;
    // Discard the first 16 frames, including the eight-frame lag in the GPU counter.
    if (++s->age <= Q2_SETTLE) return Q2_STAY;
    q2_window *w = s->single ? &s->trial : &s->multi;
    w->wants += wants; w->draws += draws; w->passes += passes;
    if (coupled) s->busy++;
    if (gpu_ms > 0 && gpu_ms < 1000) w->gpu[w->n++] = (float)gpu_ms;
    if (s->age < Q2_SETTLE + Q2_SAMPLES) return Q2_STAY;
    s->age = 0;
    if (!s->single) {
        // Leave sparse, independent and lightly loaded compute queues alone.
        if (s->busy >= Q2_SAMPLES * 3 / 4 && w->n >= Q2_SAMPLES * 7 / 8) {
            q2_percentiles(w);
            if (w->p90 >= 8) { s->single = 1; return Q2_TRY_SINGLE; }
        }
        *s = (q2_tuner){0};
        return Q2_STAY;
    }
    q2_percentiles(w);
    const q2_window *m = &s->multi;
    // Require a material reduction in slow frames and no median regression. A scene
    // change or missing timestamps must not be mistaken for faster scheduling.
    if (w->n >= Q2_SAMPLES * 7 / 8 && q2_similar(m->wants, w->wants) &&
        q2_similar(m->draws, w->draws) && q2_similar(m->passes, w->passes) &&
        w->p50 <= m->p50 && w->p90 < m->p90 * 0.94f) {
        s->selected = 1;
        return Q2_KEEP_SINGLE;
    }
    *s = (q2_tuner){.cool = Q2_RECHECK};
    return Q2_RETURN_MULTI;
}
