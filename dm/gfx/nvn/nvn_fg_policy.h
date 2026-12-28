// Frame-generation admission and ownership rules, independent of Metal or game state.
// These helpers do not predict a display deadline: the presenter must supply one
// from its actual cadence. NSScreen.maximumFramesPerSecond is not such a deadline.
#ifndef NVN_FG_POLICY_H
#define NVN_FG_POLICY_H

#include <stdint.h>
#include <math.h>
#include <stdatomic.h>

// The captured Ocarina camera metadata is verified only for the original 16:9
// scene. Expanded-aspect guest patches can change projection matrices without
// updating the scalar aspect/FOV consumed by MetalFX. Permit ordinary DRS pixel
// rounding, but do not infer a new camera contract from texture dimensions.
static inline int dm_fg_camera_shape_verified(uint64_t width, uint64_t height) {
    if (!width || !height) return 0;
    double relative = ((double)width / (double)height) / (16.0 / 9.0);
    return relative >= 0.99 && relative <= 1.01;
}

// loader.c rounds expanded layouts to 48-line increments. Use the actual
// projection scales, since the guest's scalar FOV can predate the patch.
static inline int dm_fg_expanded_camera(uint64_t shape, uint64_t w, uint64_t h,
                                        uint64_t ow, uint64_t oh, float sx, float sy,
                                        float *aspect, float *vertical) {
    uint32_t width = (uint32_t)shape, height = (uint32_t)(shape >> 32);
    if (width != 1920 || height < 1104 || height > 1488 || height % 48 ||
        !w || !h || !ow || !oh || !isfinite(sx) || !isfinite(sy) ||
        fabsf(sx) < 1e-5f || fabsf(sy) < 1e-5f) return 0;
    double target = (double)width / height;
    double ratio = fabs((double)sy / sx);
    if (fabs(((double)w/h)/target - 1) > .01 ||
        fabs(((double)ow/oh)/target - 1) > .01 ||
        fabs(ratio/target - 1) > .01) return 0;
    *aspect = (float)ratio;
    *vertical = 2.f * atanf(1.f / fabsf(sy));
    return *vertical > 0 && *vertical < 3.141593f;
}

// A display epoch changes on route/refresh reconfiguration. A frame pair owns
// immutable absolute targets; acquiring a drawable must never retarget just one
// half of it. The genuine frame keeps its ordinary path if generation expires.
typedef struct { uint64_t epoch, next_tick_ns, interval_ns; } dm_fg_cadence;
typedef struct {
    uint64_t epoch, phase_ns, interval_ns, generated_ns, real_ns;
} dm_fg_pair;

static inline uint64_t dm_fg_distance(uint64_t a, uint64_t b) { return a > b ? a-b : b-a; }

static inline int dm_fg_pair_plan(const dm_fg_cadence *c, uint64_t now,
                                  uint64_t latest_generated, uint64_t previous_real,
                                  uint64_t frame_period, uint64_t tolerance,
                                  dm_fg_pair *out) {
    if (!c || !out || !c->epoch || !c->interval_ns || c->next_tick_ns <= now ||
        latest_generated < c->next_tick_ns || !frame_period) return 0;
    uint64_t half=frame_period/2, steps=half/c->interval_ns;
    if (half%c->interval_ns > c->interval_ns/2) steps++;
    if (!steps || steps > UINT64_MAX/c->interval_ns) return 0;
    uint64_t separation=steps*c->interval_ns;
    if (dm_fg_distance(separation,half)>tolerance) return 0;
    uint64_t g=c->next_tick_ns+((latest_generated-c->next_tick_ns)/c->interval_ns)*c->interval_ns;
    if (g<=now || g<=previous_real || g>UINT64_MAX-separation) return 0;
    *out=(dm_fg_pair){c->epoch,c->next_tick_ns,c->interval_ns,g,g+separation};
    return 1;
}

static inline int dm_fg_pair_valid(const dm_fg_pair *p, const dm_fg_cadence *c,
                                   uint64_t now, uint64_t tolerance) {
    if (!p || !c || !p->epoch || p->epoch!=c->epoch || !c->interval_ns ||
        c->next_tick_ns<=now || p->generated_ns<=now || p->real_ns<=p->generated_ns ||
        dm_fg_distance(p->interval_ns,c->interval_ns)>tolerance) return 0;
    uint64_t phase=dm_fg_distance(p->generated_ns,c->next_tick_ns)%c->interval_ns;
    return phase<=tolerance || c->interval_ns-phase<=tolerance;
}

// A missed generated deadline leaves a reusable drawable only if the
// presenter hasn't handed it to a GPU queue. The real frame revalidates
// the display path after its own HDR update, with no generated target.
static inline int dm_fg_drawable_reusable(uint64_t acquired_epoch, uint64_t current_epoch,
                                          int active, int same_layer_device, int same_format_route,
                                          uint64_t width, uint64_t height, double layer_w, double layer_h) {
    return acquired_epoch && acquired_epoch == current_epoch && active && same_layer_device &&
           same_format_route && width && height && width == layer_w && height == layer_h;
}

// Zero means ordinary genuine presentation, with no added buffering. In
// particular a rejected/expired generated frame never reserves a delayed real.
static inline uint64_t dm_fg_pair_real_target(const dm_fg_pair *p, int generated_submitted, uint64_t now) {
    return p && generated_submitted && p->real_ns>now ? p->real_ns : 0;
}

// SDK contract: prevColorTexture must be the colour passed on the previous
// interpolation encode when reset is false. Capturing a colour alone is not an
// interpolation encode and cannot establish that history.
static inline int dm_fg_history_reset(uint64_t frame, uint64_t captured_previous,
                                      uint64_t encoded_previous, int previous_valid) {
    return !frame || !previous_valid || captured_previous!=frame-1 || encoded_previous!=frame-1;
}

// Measurements identify an actual completed scope, never an Off/On difference
// or the configured safety reserve. Missing/expired samples remain unknown.
typedef struct { uint64_t attempt, begin_ns, end_ns, duration_ns; } dm_fg_cost;
static inline int dm_fg_cost_record(dm_fg_cost *c, uint64_t attempt, uint64_t begin, uint64_t end) {
    if (!c || !attempt || !begin || end<=begin) return 0;
    if (c->end_ns>end) return 0; // callbacks can arrive out of order
    *c=(dm_fg_cost){attempt,begin,end,end-begin}; return 1;
}
static inline int dm_fg_cost_fresh(const dm_fg_cost *c, uint64_t now, uint64_t max_age) {
    return c && c->attempt && c->duration_ns && c->end_ns<=now && max_age && now-c->end_ns<=max_age;
}

// The caller must supply measured remaining work and an actual queue frontier.
// Adding a whole historical frame to a mid-frame CPU timestamp is not this
// estimate. Overflow or unavailable inputs produce no prediction.
static inline int dm_fg_remaining_ready(uint64_t now, uint64_t queue_ready,
                                       uint64_t remaining_ns, int measured, uint64_t *ready) {
    if (!ready || !measured || !queue_ready) return 0;
    uint64_t start=queue_ready>now?queue_ready:now;
    if (remaining_ns>UINT64_MAX-start) return 0;
    *ready=start+remaining_ns; return 1;
}

// A tagged sum counts overlapping command buffers twice. Their enclosing
// span can instead include idle gaps. The smaller of the two still bounds
// the union from above. Invalid or incomplete timings have no budget value.
static inline uint64_t dm_fg_gpu_bound(uint64_t sum, uint64_t first, uint64_t last) {
    if (!first || last <= first) return 0;
    return sum < last-first ? sum : last-first;
}

// Compute the union of complete command-buffer intervals. Feedback from
// multiple queues is not ordered. Sort only the bounded local snapshot, and
// leave gaps (CPU translation, idle time) out. A GPU interval can itself
// contain idle time, so this remains an upper bound on active GPU work.
enum { DM_FG_SPANS = 64 };
typedef struct { uint64_t start, end; } dm_fg_span;
static inline uint64_t dm_fg_union_ns(dm_fg_span *v, unsigned count) {
    if (!v || !count || count > DM_FG_SPANS) return 0;
    for (unsigned i=0; i<count; i++) {
        dm_fg_span x = v[i];
        if (!x.start || x.end <= x.start || x.end == UINT64_MAX) return 0;
        unsigned j=i;
        while (j && v[j-1].start > x.start) { v[j]=v[j-1]; j--; }
        v[j]=x;
    }
    uint64_t end=0, ns=0;
    for (unsigned i=0; i<count; i++) {
        if (v[i].end <= end) continue;
        ns += v[i].end - (v[i].start > end ? v[i].start : end);
        end = v[i].end;
    }
    return ns;
}
// Keep 125 us of slack on the union and never move the prior bound by
// over 1.5 ms. Prefix credit is a separate, deadline-only calculation.
static inline uint64_t dm_fg_union_bound(uint64_t prior, uint64_t covered) {
    if (!covered || prior <= covered || prior-covered <= 125000) return prior;
    uint64_t overlap = prior-covered-125000;
    return prior - (overlap > 1500000 ? 1500000 : overlap);
}

// Only a stable series of measured, scaled MetalFX pairs can bridge a
// short gap between probes. Use the slowest of the last three, with extra
// margin. The caller validates the input, output and display identity.
typedef struct { uint64_t end, ns; } dm_fg_probe;
static inline uint64_t dm_fg_reserve_ns(const dm_fg_probe p[3], uint64_t now,
                                        uint64_t fallback, int *bridged) {
    *bridged=0;
    if (!p || !p[0].end || p[0].end > now || !p[0].ns || p[0].ns >= 1000000000) return fallback;
    if (now-p[0].end <= 1000000000) return p[0].ns + 500000;
    if (fallback != 8000000 || now-p[0].end > 4000000000ull) return fallback;
    uint64_t lo=p[0].ns, hi=lo;
    for (unsigned i=1; i<3; i++) {
        if (!p[i].end || p[i].end >= p[i-1].end || p[0].end-p[i].end > 3000000000ull ||
            !p[i].ns || p[i].ns >= 1000000000) return fallback;
        if (p[i].ns < lo) lo=p[i].ns;
        if (p[i].ns > hi) hi=p[i].ns;
    }
    if (hi-lo > 500000 || hi+750000 >= fallback) return fallback;
    *bridged=1;
    return hi < 6500000 ? 7250000 : hi+750000;
}

// The work seen before fg_frame is a subset of the completed sample.
// Deduct at most the *smaller* of the two same-phase observations, only
// for the deadline. Never deduct from the sustained 30 Hz budget, or
// from the reserve for work downstream of this hook.
static inline uint64_t dm_fg_phase_credit(uint64_t sample_prefix, uint64_t live_prefix,
                                          uint64_t total, uint64_t downstream) {
    uint64_t n = sample_prefix < live_prefix ? sample_prefix : live_prefix;
    if (total <= downstream) return 0;
    return n < total-downstream ? n : total-downstream;
}

// Sample only work already admitted. When scaled frames are sparse,
// refresh on the next opportunity after the one-second cost window.
static inline int dm_fg_sample_due(uint64_t attempt, uint64_t next, uint64_t now, uint64_t last) {
    if (next == UINT64_MAX || now < last) return 0;
    return attempt >= next || (last && now - last >= 1000000000ull);
}

// Timing markers use a GPU counter clock. Keep durations separate from
// absolute presentation times. Reject invalidated and unwritten counters.
static inline int dm_fg_phase_ns(uint64_t a, uint64_t b, uint64_t hz, uint64_t *duration) {
    if (!duration || !hz || !a || b <= a || b == UINT64_MAX || b-a >= hz) return 0;
    *duration = (uint64_t)((b-a)*(1e9/(double)hz));
    return *duration != 0;
}

typedef enum {
    DM_FG_ADMIT,
    DM_FG_NO_CAPABILITY,
    DM_FG_NO_CADENCE,
    DM_FG_NO_BASE_TIMING,
    DM_FG_STALE_TIMING,
    DM_FG_GPU_BUDGET,
    DM_FG_QUEUE_BUSY,
    DM_FG_NO_DEADLINE,
    DM_FG_MISSED_DEADLINE
} dm_fg_admission_reason;

typedef struct {
    uint64_t now_ns, target_period_ns;
    // Measured display ticks, not the interval between genuine game frames.
    uint64_t display_interval_ns, cadence_tolerance_ns;
    uint64_t sample_end_ns, max_sample_age_ns, sample_total_ns;
    // Either compare the measured total of the same generated path (additional=0),
    // or subtract separately measured generation work in this SAME sample. A
    // baseline-only sample may add a conservative estimate in additional_gpu_ns;
    // the caller must identify that estimate honestly in telemetry.
    uint64_t sample_generation_ns, additional_gpu_ns;
    // Separate commits excluded from every tagged sample (composition
    // and presentation), plus the absent spatial pass on a warmup sample.
    uint64_t excluded_gpu_ns;
    uint64_t predicted_ready_ns, deadline_ns;
    unsigned queued_real_frames, max_queued_real_frames;
    int capable, cadence_valid, deadline_valid;
    int sample_has_generation, sample_generation_measured, sample_is_same_generated_path;
} dm_fg_admission;

// Only a genuine 30 Hz simulation cap is supported. Presentation can
// independently use a faster display clock to recover from missed vsyncs.
static inline int dm_fg_base_eligible(int cap) { return cap == 30; }

static inline dm_fg_admission_reason dm_fg_admit(const dm_fg_admission *a) {
    if (!a || !a->capable) return DM_FG_NO_CAPABILITY;
    if (!a->cadence_valid || !a->display_interval_ns || !a->target_period_ns ||
        // Subtraction avoids overflow for invalid or synthetic timestamps.
        (a->display_interval_ns > a->target_period_ns / 2 &&
         a->display_interval_ns - a->target_period_ns / 2 > a->cadence_tolerance_ns))
        return DM_FG_NO_CADENCE;
    if (!a->sample_total_ns || !a->sample_end_ns ||
        (a->sample_is_same_generated_path && (!a->sample_has_generation || a->additional_gpu_ns)) ||
        (a->sample_has_generation && !a->sample_is_same_generated_path && (!a->sample_generation_measured ||
         !a->sample_generation_ns || a->sample_generation_ns >= a->sample_total_ns)))
        return DM_FG_NO_BASE_TIMING;
    if (a->sample_end_ns > a->now_ns || !a->max_sample_age_ns ||
        a->now_ns - a->sample_end_ns > a->max_sample_age_ns)
        return DM_FG_STALE_TIMING;
    uint64_t base = a->sample_total_ns - (a->sample_has_generation && !a->sample_is_same_generated_path ? a->sample_generation_ns : 0);
    if (a->excluded_gpu_ns >= a->target_period_ns ||
        a->additional_gpu_ns >= a->target_period_ns - a->excluded_gpu_ns ||
        base > a->target_period_ns - a->excluded_gpu_ns - a->additional_gpu_ns)
        return DM_FG_GPU_BUDGET;
    if (a->queued_real_frames > a->max_queued_real_frames) return DM_FG_QUEUE_BUSY;
    if (!a->deadline_valid || !a->deadline_ns || !a->predicted_ready_ns)
        return DM_FG_NO_DEADLINE;
    if (a->deadline_ns <= a->now_ns || a->predicted_ready_ns < a->now_ns ||
        a->predicted_ready_ns > a->deadline_ns)
        return DM_FG_MISSED_DEADLINE;
    return DM_FG_ADMIT;
}

// Capture plus the first two MetalFX encodes cannot yield a displayed
// image. They still need headroom within one genuine frame, but a missed
// intermediate tick alone need not keep discarding the new history.
static inline uint64_t dm_fg_work_deadline(uint64_t generated, uint64_t now,
                                          uint64_t period, int warm) {
    if (!generated || generated <= now || !period || period > UINT64_MAX-now) return 0;
    return warm < 2 && generated < now+period ? now+period : generated;
}

// A narrow miss after a measured interpolation can still afford the
// genuine colour/depth copy. Retain the entire measured GPU cost (including
// interpolation), omit only the extra passes we will skip, and keep 1 ms
// free. Never reuse the interpolator history across this capture-only frame.
static inline int dm_fg_capture_only(const dm_fg_admission *a, dm_fg_admission_reason reason,
                                     uint64_t frame, uint64_t last_copy, int warm) {
    const uint64_t margin = 1000000;
    if (!a || !frame || (last_copy && (frame <= last_copy || frame-last_copy < 8)) ||
        warm < 2 || !a->sample_has_generation || !a->sample_is_same_generated_path ||
        (reason != DM_FG_GPU_BUDGET && reason != DM_FG_MISSED_DEADLINE) ||
        !a->deadline_ns || a->deadline_ns <= a->now_ns || a->target_period_ns <= margin ||
        a->excluded_gpu_ns >= a->target_period_ns ||
        a->sample_total_ns > a->target_period_ns-margin ||
        (a->excluded_gpu_ns > margin && a->excluded_gpu_ns-margin > a->target_period_ns-a->sample_total_ns) ||
        (a->predicted_ready_ns > a->deadline_ns && a->predicted_ready_ns-a->deadline_ns > 2*margin) ||
        a->predicted_ready_ns < a->excluded_gpu_ns) return 0;
    dm_fg_admission copy = *a;
    copy.predicted_ready_ns -= copy.excluded_gpu_ns;
    copy.excluded_gpu_ns = 0;
    copy.deadline_ns = dm_fg_work_deadline(a->deadline_ns,a->now_ns,a->target_period_ns,0);
    return dm_fg_admit(&copy) == DM_FG_ADMIT;
}

// Snapshot under the owning queue lock. A genuine-frame ticket becoming done is
// insufficient: failed/dropped genuine presentation does not complete these uses.
typedef struct {
    uint64_t composition_submitted, composition_done;
    uint64_t reader_submitted, reader_done;
    int queued;
} dm_fg_slot;

static inline int dm_fg_slot_reusable(const dm_fg_slot *s) {
    return s && !s->queued && s->composition_done >= s->composition_submitted &&
           s->reader_done >= s->reader_submitted;
}

// Called under the presentation queue lock. Never recycle a pending GPU reader.
static inline int dm_fg_find_slot(const dm_fg_slot *slots, int count, unsigned start) {
    if (!slots || count <= 0) return -1;
    unsigned k = start % (unsigned)count;
    for (int i = 0; i < count; i++, k = (k + 1) % (unsigned)count)
        if (dm_fg_slot_reusable(&slots[k])) return (int)k;
    return -1;
}

// Supplied drawables are already timed by CAMetalDisplayLink. Only classic
// presentation owns the absolute timestamp of the real half of a pair.
static inline int dm_fg_schedule_real(int supplied, double target, double now) {
    return !supplied && isfinite(target) && target > now && now > 0;
}

static inline int dm_fg_capture_contiguous(uint64_t then, uint64_t now,
                                            uint64_t prior_epoch, uint64_t epoch) {
    return then && now > then && now - then < 100000000 && epoch && prior_epoch == epoch;
}

typedef enum {
    DM_FG_PENDING,
    DM_FG_PRESENTED,
    DM_FG_DROPPED,
    DM_FG_REJECTED_LATE,
    DM_FG_REJECTED_QUEUE,
    DM_FG_REJECTED_UNAVAILABLE,
    DM_FG_FAILED,
    DM_FG_OUTCOME_COUNT
} dm_fg_outcome;

// One terminal outcome per encoded candidate. Ordinary frames without generation
// never own this token. IDs also prevent a delayed callback finishing a reused slot.
#define DM_FG_ATTEMPT_MAX (UINT64_MAX >> 8)
static inline int dm_fg_attempt_begin(_Atomic uint64_t *state, uint64_t id) {
    if (!state || !id || id > DM_FG_ATTEMPT_MAX) return 0;
    uint64_t old = atomic_load(state);
    for (;;) {
        // Never lose an unresolved outcome, or reuse an ID a delayed callback knows.
        if (old && (!(old & 255) || id <= (old >> 8))) return 0;
        if (atomic_compare_exchange_weak(state, &old, id << 8)) return 1;
    }
}

static inline int dm_fg_finish_once(_Atomic uint64_t *state, uint64_t id, dm_fg_outcome outcome) {
    if (!state || !id || id > DM_FG_ATTEMPT_MAX || outcome <= DM_FG_PENDING || outcome >= DM_FG_OUTCOME_COUNT) return 0;
    uint64_t expected = id << 8;
    return atomic_compare_exchange_strong(state, &expected, expected | (uint64_t)outcome);
}

// Only refine an already budgeted capture-only recovery. The preceding
// measured frame included both interpolation and scaling. Require proof
// of recent display from this uninterrupted sequence before spending GPU
// time on an unpublished interpolation. Keep a full 1 ms timing margin.
static inline int dm_fg_keep_history(const dm_fg_admission *a, int recovery, int scaled,
                                     int warm, uint64_t id, uint64_t latest, uint64_t prior) {
    if (!a || !recovery || !scaled || warm < 3 || !id || id > DM_FG_ATTEMPT_MAX ||
        a->queued_real_frames || !a->sample_end_ns || a->sample_end_ns > a->now_ns ||
        a->now_ns-a->sample_end_ns > a->target_period_ns ||
        a->predicted_ready_ns < a->excluded_gpu_ns ||
        a->predicted_ready_ns-a->excluded_gpu_ns < a->now_ns ||
        a->target_period_ns <= 1000000 ||
        a->predicted_ready_ns-a->excluded_gpu_ns-a->now_ns > a->target_period_ns-1000000) return 0;
    if (latest == ((id<<8) | DM_FG_PRESENTED)) return 1;
    return warm >= 4 && id > 1 && latest == (id<<8) &&
           prior == (((id-1)<<8) | DM_FG_PRESENTED);
}

// nextDrawable also blocks the native presenter. Two consecutive waits
// that each consume >=4 ms and run past the target in a short burst
// pause speculative work for three native ticks. A timely request or a
// route change clears the evidence. Never extrapolate an old wait.
typedef struct { uint64_t epoch, last_late, pause_until; } dm_fg_draw_wait;
static inline void dm_fg_note_draw_wait(dm_fg_draw_wait *w, uint64_t epoch,
                                        uint64_t start, uint64_t end, uint64_t target) {
    if (!w) return;
    if (!epoch || !start || target <= start || end < target || end-start < 4000000) {
        *w = (dm_fg_draw_wait){0}; return;
    }
    int repeated = w->epoch == epoch && w->last_late && start >= w->last_late &&
                   start-w->last_late <= 250000000 && end <= UINT64_MAX-100000000;
    *w = (dm_fg_draw_wait){epoch,end,repeated ? end+100000000 : 0};
}
static inline int dm_fg_draw_paused(const dm_fg_draw_wait *w, uint64_t epoch, uint64_t now) {
    return w && epoch && epoch == w->epoch && now >= w->last_late && now < w->pause_until;
}

// Missing timestamps mean unknown latency. Failure deliberately leaves the output
// untouched, so callers must test the return value before reporting a measurement.
static inline int dm_fg_latency_ns(uint64_t enqueue_ns, uint64_t presented_ns, uint64_t *latency_ns) {
    if (!latency_ns || !enqueue_ns || !presented_ns || presented_ns < enqueue_ns) return 0;
    *latency_ns = presented_ns - enqueue_ns;
    return 1;
}

#endif
