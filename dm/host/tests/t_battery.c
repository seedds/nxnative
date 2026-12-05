// Battery life predictor (battery_fit.h): readings in 5 % steps (iOS) and 1 % steps (the Mac) sampled every minute, as the front ends do, from a known drain. It
// shows no time until enough changes agree, then the time left within a few percent at a steady drain; it withdraws the time when the drain slows, starts again after
// a gap, passes over one rising reading but not a lasting rise, and keeps fitting past BFIT_MAX changes. The readout's text and the critical rule are checked last.
#include "../battery_fit.h"
#include <assert.h>
#include <stdint.h>

static double rnd(double l, double step) { return round(l / step) * step; }
static uint64_t lcg = 12345;
static double urand(void) { lcg = lcg * 6364136223846793005ull + 1442695040888963407ull; return (double)(lcg >> 11) / 9007199254740992.0; }

// A steady drain of `per_h` (charge per hour) from `l0`, sampled every 60 s from t = 7 s; returns the first time (s) a time was shown, and its worst error after that
static double steady(double step, double per_h, double l0, double *worst, int *withdrawn) {
    bfit b; bfit_init(&b, step);
    double first = -1; *worst = 0; *withdrawn = 0;
    for (int k = 0; ; k++) {   // whole minutes count the samples (no floating-point loop counter)
        double t = 7 + 60.0 * k, l = l0 - per_h * t / 3600;
        if (l <= 0.01) break;
        bfit_sample(&b, t, rnd(l, step));
        bfit_est r = bfit_estimate(&b, t);
        double truth = l / per_h * 60;
        if (r.ok) {
            if (first < 0) first = t;
            double err = fabs(r.minutes - truth) / truth;
            if (truth > 10 && err > *worst) *worst = err;   // the last minutes are within one step's rounding: the error is relative to very little
        } else if (first >= 0) (*withdrawn)++;
    }
    return first;
}

int main(void) {
    double worst; int withdrawn;
    // iPhone: 5 % steps at 24 %/h: a change every 12.5 minutes, so the third comes after two intervals
    double first = steady(0.05, 0.24, 0.93, &worst, &withdrawn);
    printf("  5 %% steps, 24 %%/h: first time after %.0f min, worst error %.1f %%, withdrawn %d times\n", first / 60, worst * 100, withdrawn);
    assert(first > 20 * 60 && first < 45 * 60);
    assert(worst < 0.06);
    assert(withdrawn == 0);
    // Mac: 1 % steps at 45 %/h: a change every 80 s
    first = steady(0.01, 0.45, 0.87, &worst, &withdrawn);
    printf("  1 %% steps, 45 %%/h: first time after %.0f min, worst error %.1f %%, withdrawn %d times\n", first / 60, worst * 100, withdrawn);
    assert(first > 2 * 60 && first < 10 * 60);
    assert(worst < 0.10);   // the first time, from four changes 80 s apart sampled each minute, is the least sure (its interval just within ±20 %)
    assert(withdrawn == 0);
    puts("PASS: a steady drain shows its time once the changes agree, within 6 % at 5 % steps and 10 % at 1 % steps");

    {   // the drain drops to a third (paused): the time goes until the slower changes are fitted
        bfit b; bfit_init(&b, 0.05);
        double l = 0.95, back_rate = 0; int k = 0, ok_before = 0, gone = 0, back = 0;
        for (; k < 60; k++) { double t = 7 + 60.0 * k; l -= 0.30 / 60; bfit_sample(&b, t, rnd(l, 0.05)); ok_before = bfit_estimate(&b, t).ok; }
        assert(ok_before);
        for (; k < 300 && l > 0.06; k++) {
            double t = 7 + 60.0 * k;
            l -= 0.10 / 60; bfit_sample(&b, t, rnd(l, 0.05));
            bfit_est r = bfit_estimate(&b, t);
            if (!r.ok && !gone) { gone = 1; assert(!strcmp(r.why, "slower than the fit")); printf("  paused: time withdrawn %.0f min after the drain slowed\n", (t - 3600) / 60); assert(t - 3600 < 25 * 60); }
            if (gone && r.ok && !back) { back = 1; back_rate = r.rate_h; printf("  paused: shown again after %.0f min at %.1f %%/h\n", (t - 3600) / 60, r.rate_h * 100); }
        }
        assert(gone && back);
        assert(fabs(back_rate - 0.10) < 0.02);
        puts("PASS: a slower drain withdraws the time until its own changes are fitted");
    }
    {   // a gap of 10 minutes (the app in the background) starts again; so does a lasting rise, but not one rising reading
        bfit b; bfit_init(&b, 0.01);
        double l = 0.8;
        for (int k = 0; k < 20; k++) { l -= 0.006; bfit_sample(&b, 60.0 * k, rnd(l, 0.01)); }
        double t = 1200;
        assert(bfit_estimate(&b, t - 60).ok);
        int restarted = bfit_sample(&b, t + 600, rnd(l, 0.01));
        assert(restarted == 1);
        bfit_est r = bfit_estimate(&b, t + 600);
        assert(!r.ok && !strcmp(r.why, "learning") && r.edges == 0);
        bfit_init(&b, 0.05); t = 0;
        bfit_sample(&b, t, 0.80); bfit_sample(&b, t += 60, 0.85); bfit_sample(&b, t += 60, 0.80);   // one rising reading: no change either way
        assert(b.n == 0 && b.l_last == 0.80);
        bfit_sample(&b, t += 60, 0.75); assert(b.n == 1);
        int first_rise = bfit_sample(&b, t += 60, 0.80), second_rise = bfit_sample(&b, t += 60, 0.80);
        assert(first_rise == 0 && second_rise == 0);
        int third_rise = bfit_sample(&b, t += 60, 0.80);   // the third rising reading in a row
        assert(third_rise == 1 && b.n == 0 && b.l_last == 0.80);
        puts("PASS: a gap or a lasting rise starts again; one rising reading is passed over");
    }
    {   // more changes than BFIT_MAX: 1 % steps from 100 % at 30 %/h for three hours, with the load varying by ±15 % every 5 minutes
        bfit b; bfit_init(&b, 0.01);
        double l = 1.0, m = 1, worst_mid = 0; int shown = 0, samples = 0;
        for (int k = 0; l > 0.05; k++) {
            double t = 60.0 * k;
            if (k % 5 == 0) m = 0.85 + 0.30 * urand();
            l -= 0.30 * m / 60; bfit_sample(&b, t, rnd(l, 0.01));
            bfit_est r = bfit_estimate(&b, t); samples++;
            if (r.ok) { shown++; double truth = l / 0.30 * 60; if (fabs(r.minutes - truth) / truth > worst_mid && truth > 20) worst_mid = fabs(r.minutes - truth) / truth; }
        }
        printf("  varying load: %d changes kept, time shown in %d of %d minutes, worst error %.0f %% (against the mean drain)\n", b.n, shown, samples, worst_mid * 100);
        assert(b.n == BFIT_MAX);
        assert(shown > samples * 8 / 10);
        assert(worst_mid < 0.25);
        puts("PASS: past BFIT_MAX changes the fit goes on; a varying load stays within 25 %");
    }
    {   // the readout and the critical rule
        char s[40]; bfit_est r = { 0 };
        r.level = 0.85; r.ok = 0; bfit_text(&r, s, sizeof s); assert(!strcmp(s, "85%"));
        r.ok = 1; r.minutes = 131; bfit_text(&r, s, sizeof s); assert(!strcmp(s, "85% \xc2\xb7 2h 10m"));
        r.minutes = 58.9; bfit_text(&r, s, sizeof s); assert(!strcmp(s, "85% \xc2\xb7 1h"));
        r.minutes = 18.4; bfit_text(&r, s, sizeof s); assert(!strcmp(s, "85% \xc2\xb7 18m"));
        r.minutes = 0.2; bfit_text(&r, s, sizeof s); assert(!strcmp(s, "85% \xc2\xb7 <1m"));
        r.minutes = 900; bfit_text(&r, s, sizeof s); assert(!strcmp(s, "85% \xc2\xb7 10h+"));
        r.minutes = 19; assert(bfit_critical(&r, 20)); assert(!bfit_critical(&r, 0));
        r.minutes = 25; assert(!bfit_critical(&r, 20));
        r.ok = 0; r.level = 0.05; assert(bfit_critical(&r, 20));
        r.level = 0.10; assert(!bfit_critical(&r, 20));
        r.level = -1; assert(!bfit_critical(&r, 20));
        puts("PASS: the readout reads 85% / 85% · 2h 10m / 18m / <1m / 10h+; red under the critical minutes or at 5 %");
    }
    return 0;
}
