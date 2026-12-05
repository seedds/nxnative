// Battery life predictor for the front ends' battery readout (front_ios.m, front_mac.m: DM_SHOW_BATTERY, DM_BATTERY_CRITICAL; docs/env_switches.tsv). Header only, so both
// front ends and tests/t_battery.c take the same code without a build list entry.
//
// The platforms report the charge in steps: iOS 17 and later round UIDevice.batteryLevel to 5 % (the iOS 17 release notes), macOS's power sources give whole percents. A
// reading changes when the true level crosses the middle between two steps, so each change is a point on the drain line: the level half way between the two readings, at
// the time half way between the two samples that saw it (it happened somewhere between them: uncertain by their spacing / sqrt(12)). A least-squares line through the
// recent changes gives the drain rate, and the time left is the level now over that rate, until empty at this rate.
//
// A time is shown only when the fit is sure enough:
//   - at least BFIT_MIN_EDGES changes, from the last BFIT_WINDOW seconds, widened to the last BFIT_WIDEN changes when the window holds fewer
//   - half the 80 % interval of the rate (Student's t at n - 2 degrees of freedom, on the larger of the residual scatter and the timing uncertainty) at most BFIT_REL_SHOW
//     of the rate; a time already shown stays up to BFIT_REL_KEEP, so it does not flicker at the edge
//   - the reading now agrees with the line: no step due by now (with BFIT_LATE seconds to see it) that has not come. The drain slowed (paused, a menu): no time until the
//     next change shows the new rate
// A gap of more than BFIT_GAP seconds between samples (the app in the background, the Mac asleep), BFIT_RISES rising samples in a row, or the front end's bfit_reset
// (plugged in) starts again. A single rising sample is the gauge's own noise and is passed over.
// Tuned on simulated play (5 % steps at 20-35 %/h, 1 % steps at 15-45 %/h, load varying by ±15 % every 2-15 minutes, pauses): the first time comes after 25-45 minutes
// on an iPhone and 6-15 minutes on a Mac, and 80-90 % of the times shown are within ±20 % of the time the battery then lasted.
#pragma once
#include <math.h>
#include <stdio.h>
#include <string.h>

#define BFIT_MAX 64           // changes kept since the start (64 % of the charge at 1 % steps)
#define BFIT_MIN_EDGES 3      // two intervals: one to fit, one to check it
#define BFIT_WINDOW 2700.0    // seconds of recent changes the fit takes
#define BFIT_WIDEN 4          // ... or the last this many, when that window holds fewer
#define BFIT_REL_SHOW 0.20
#define BFIT_REL_KEEP 0.30
#define BFIT_LATE 60.0        // the front ends sample every minute (and on each change)
#define BFIT_GAP 180.0
#define BFIT_RISES 3

typedef struct { double t, level, width; } bfit_edge;   // a change of the reading: when (s), the level it crossed (0-1), the spacing of the samples around it (s)
typedef struct {
    double hint;              // the platform's step (0.05 on iOS, 1 / max capacity on the Mac), until changes show a finer one
    double step;              // the smallest change seen since the start
    double t_last, l_last;    // the last sample's time and the reading it counts as (t_last < 0: none since the start)
    int rises;                // rising samples in a row
    int n, shown;
    bfit_edge e[BFIT_MAX];
} bfit;
typedef struct {
    int ok;                   // minutes is good to show
    double level;             // the reading now (0-1; < 0: none)
    double minutes;           // time left at the fitted rate (when ok)
    double rate_h;            // the fitted drain, charge per hour (0 when there was no fit)
    double rel;               // half the 80 % interval of the rate over the rate (0 when there was no fit)
    int edges;                // changes in the fit
    const char *why;          // why not ok: "no reading", "learning", "not draining", "slower than the fit", "uncertain"
} bfit_est;

static inline void bfit_reset(bfit *b) { double h = b->hint; memset(b, 0, sizeof *b); b->hint = b->step = h; b->t_last = -1; b->l_last = -1; }
static inline void bfit_init(bfit *b, double hint) { b->hint = hint > 0 ? hint : 0.01; bfit_reset(b); }

// One reading (0-1) at time t (seconds on a clock that runs on while the device sleeps). Returns 1 when the readings so far were dropped (a gap, a lasting rise)
static inline int bfit_sample(bfit *b, double t, double level) {
    int restarted = 0;
    if (b->t_last >= 0 && t - b->t_last > BFIT_GAP) { bfit_reset(b); restarted = 1; }
    if (b->t_last < 0) { b->t_last = t; b->l_last = level; return restarted; }
    if (level > b->l_last + 1e-9) {
        if (++b->rises < BFIT_RISES) { b->t_last = t; return restarted; }   // the reading it counts as stays: a step back down is no change
        bfit_reset(b); b->t_last = t; b->l_last = level; return 1;
    }
    b->rises = 0;
    if (level < b->l_last - 1e-9) {
        double d = b->l_last - level;
        if (d < b->step) b->step = d;
        if (b->n == BFIT_MAX) { memmove(b->e, b->e + 1, sizeof b->e[0] * (BFIT_MAX - 1)); b->n--; }
        b->e[b->n++] = (bfit_edge){ (b->t_last + t) / 2, (b->l_last + level) / 2, t - b->t_last };
    }
    b->t_last = t; b->l_last = level;
    return restarted;
}

static inline double bfit_t80(int dof) {   // Student's t, 0.9 quantile (a two-sided 80 % interval)
    static const double t[] = { 0, 3.078, 1.886, 1.638, 1.533, 1.476, 1.440, 1.415, 1.397, 1.383, 1.372 };
    return dof < 1 ? 1e9 : dof <= 10 ? t[dof] : 1.282 + 1.0 / dof;
}

static inline bfit_est bfit_estimate(bfit *b, double now) {
    bfit_est r = { 0 }; r.level = b->l_last; r.why = "learning";
    if (b->t_last < 0) { r.why = "no reading"; b->shown = 0; return r; }
    int lo = b->n;
    while (lo > 0 && b->e[lo - 1].t >= now - BFIT_WINDOW) lo--;
    if (b->n - lo < BFIT_WIDEN) lo = b->n > BFIT_WIDEN ? b->n - BFIT_WIDEN : 0;
    int n = b->n - lo; r.edges = n;
    if (n < BFIT_MIN_EDGES) { b->shown = 0; return r; }
    const bfit_edge *e = b->e + lo;
    double mt = 0, ml = 0, sxx = 0, sxy = 0, w2 = 0, ssr = 0;
    for (int i = 0; i < n; i++) { mt += e[i].t; ml += e[i].level; }
    mt /= n; ml /= n;
    for (int i = 0; i < n; i++) { double dt = e[i].t - mt; sxx += dt * dt; sxy += dt * (e[i].level - ml); w2 += e[i].width * e[i].width; }
    double slope = sxx > 0 ? sxy / sxx : 0, a = ml - slope * mt;
    if (!(slope < 0)) { r.why = "not draining"; b->shown = 0; return r; }
    for (int i = 0; i < n; i++) { double d = e[i].level - (a + slope * e[i].t); ssr += d * d; }
    double s_res = sqrt(ssr / (n - 2)), s_time = -slope * sqrt(w2 / n / 12), se = fmax(s_res, s_time) / sqrt(sxx);
    r.rate_h = -slope * 3600; r.rel = bfit_t80(n - 2) * se / -slope;
    double y = a + slope * now;
    if (y < b->l_last - b->step / 2 + slope * BFIT_LATE) { r.why = "slower than the fit"; b->shown = 0; return r; }
    if (r.rel > (b->shown ? BFIT_REL_KEEP : BFIT_REL_SHOW)) { r.why = "uncertain"; b->shown = 0; return r; }
    y = fmin(fmax(y, b->l_last - b->step / 2), b->l_last + b->step / 2);
    r.minutes = fmax(y, 0) / -slope / 60;
    if (r.minutes > 48 * 60) { r.why = "uncertain"; b->shown = 0; return r; }
    r.ok = 1; r.why = NULL; b->shown = 1;
    return r;
}

// The readout: "85%" while there is no time to show, "85% · 2h 10m" (5-minute steps from an hour), "85% · 18m", "85% · 10h+"
static inline void bfit_text(const bfit_est *r, char *buf, size_t size) {
    int pct = (int)lround(fmax(r->level, 0) * 100);
    if (!r->ok) { snprintf(buf, size, "%d%%", pct); return; }
    double m = r->minutes;
    if (m >= 600) snprintf(buf, size, "%d%% \xc2\xb7 10h+", pct);
    else if (m >= 57.5) { int k = (int)lround(m / 5) * 5; if (k % 60) snprintf(buf, size, "%d%% \xc2\xb7 %dh %dm", pct, k / 60, k % 60); else snprintf(buf, size, "%d%% \xc2\xb7 %dh", pct, k / 60); }
    else if (m >= 0.5) snprintf(buf, size, "%d%% \xc2\xb7 %ldm", pct, lround(m));
    else snprintf(buf, size, "%d%% \xc2\xb7 <1m", pct);
}

// Red and flashing: under `minutes` left at the fitted rate, or a reading of 5 % or less whatever the fit says; minutes <= 0 never
static inline int bfit_critical(const bfit_est *r, double minutes) {
    if (minutes <= 0 || r->level < 0) return 0;
    return (r->ok && r->minutes < minutes) || r->level <= 0.05 + 1e-6;
}
