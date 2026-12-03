// Unit test of the GPU clock keeper's decisions (../nvn/nvn_gpu_keep.h). Pure: no Metal, no clock.
#include "../nvn/nvn_gpu_keep.h"
#include <stdio.h>

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; printf("FAIL: %s\n", label); } } while (0)

static const double T1 = 1.0 / 60, T2 = 2.0 / 60, T3 = 3.0 / 60, T120 = 1.0 / 120;
static const uint64_t S = 1000000000ull;

static void feed(nvn_gpu_keep *k, double period, int n, uint64_t *t) {
    uint64_t dt = period > 0 ? (uint64_t)(period * 1e9) : 0;
    for (int i = 0; i < n; i++) { nvn_gpu_keep_period(k, period, *t); *t += dt; }
}

int main(void) {
    nvn_gpu_keep k = {0}; uint64_t t = 0;
    CHECK(!nvn_gpu_keep_longer(&k) && nvn_gpu_keep_step(&k, 0, 21, 1) == GPU_KEEP_EV_NONE, "no present yet: nothing");
    nvn_gpu_keep_period(&k, 0, 0);
    CHECK(k.p_min == 0, "period 0 (unlimited) is not a hold");
    feed(&k, T1, GPU_KEEP_SETTLE - 1, &t);
    CHECK(k.p_min == 0, "a period is not the shortest hold before GPU_KEEP_SETTLE presents in a row");
    nvn_gpu_keep_period(&k, T1, t);
    CHECK(k.p_min > T1 * 0.99 && k.p_min < T1 * 1.01, "after GPU_KEEP_SETTLE presents it is");

    // A game that only ever holds two vsyncs (a 30 fps game): its longer hold is its shortest, never probed
    k = (nvn_gpu_keep){0}; t = 0;
    feed(&k, T2, 300, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 30, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "a game whose only hold is two vsyncs: never probed, however heavy");

    // One stray short present must not pin the shortest hold (PR #3586's review: a 120 Hz present, then a healthy 60 fps for the rest of the session)
    k = (nvn_gpu_keep){0}; t = 0;
    feed(&k, T1, 60, &t); nvn_gpu_keep_period(&k, T120, t); t += (uint64_t)(T120 * 1e9); feed(&k, T1, 3600, &t);
    CHECK(!nvn_gpu_keep_longer(&k) && nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_NONE && k.probes == 0, "one 120 Hz present among 60 fps: not a shortest hold, no probe");
    k = (nvn_gpu_keep){0}; t = 0;
    nvn_gpu_keep_period(&k, T120, t); t += (uint64_t)(T120 * 1e9); feed(&k, T1, 3600, &t);
    CHECK(k.p_min > T1 * 0.99 && nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_NONE, "a stray short first present: the shortest hold is the steady 60 fps");

    // Bananza: starts at interval 2, sets 1, then its controller drops to 2 in a heavy scene
    k = (nvn_gpu_keep){0}; t = 0;
    feed(&k, T2, 60, &t); feed(&k, T1, 60, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "at the shortest hold: never spins (60 fps costs nothing)");
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_longer(&k) && !nvn_gpu_keep_scripted(&k), "interval 2 after interval 1 is a longer hold, and one the keeper probes");
    CHECK(nvn_gpu_keep_step(&k, t, 8, 1) == GPU_KEEP_EV_NONE, "a light GPU at the longer hold (8 ms, under 0.6 of 16.7): not the clock, no probe");
    CHECK(nvn_gpu_keep_step(&k, t, 21, 0) == GPU_KEEP_EV_NONE, "not allowed (covered, unfocused, hot): no probe");
    CHECK(nvn_gpu_keep_step(&k, t, -1, 1) == GPU_KEEP_EV_NONE, "GPU time not known: no probe");
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_START && nvn_gpu_keep_spin(&k) && k.probes == 1, "21 ms of GPU at interval 2: a probe starts and spins");
    t += 1 * S;
    CHECK(nvn_gpu_keep_step(&k, t, 14, 1) == GPU_KEEP_EV_NONE && nvn_gpu_keep_spin(&k), "within the probe time: keeps spinning");
    feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_WON && !nvn_gpu_keep_spin(&k) && k.won == 1, "the game goes back to interval 1: won, stops at once");

    // Repeated quick drops after real wins (losses == 0) still probe right away
    t += 1 * S;
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_START, "a second drop after a win: probes again without delay");
    t += 1 * S;
    CHECK(nvn_gpu_keep_step(&k, t, 21, 0) == GPU_KEEP_EV_STOPPED && !nvn_gpu_keep_spin(&k) && k.lost == 0, "the window goes away: stopped, not lost");
    t += 1 * S;
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_START, "and probes again once allowed");

    // A scene that really needs the longer hold: losses back off, then the keeper waits for a sustained shorter hold
    t += GPU_KEEP_PROBE_NS;
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_LOST && !nvn_gpu_keep_spin(&k) && k.cool_ns == GPU_KEEP_COOL_NS, "no shorter hold after the probe time: lost, first wait");
    // A brief 0.5 s return to interval 1 (e.g. an nvn_fstep probe) during COOL does not reset COOL or losses
    uint64_t t_cool_end = t + GPU_KEEP_COOL_NS;
    feed(&k, T1, 30, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_NONE && k.state == GPU_KEEP_COOL && k.losses == 1 && k.cool_ns == GPU_KEEP_COOL_NS, "brief shorter hold during COOL preserves wait and losses");
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t_cool_end - 1, 21, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "within the wait: no probe");
    t = t_cool_end;
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_NONE && k.state == GPU_KEEP_IDLE, "the wait ends");
    int lost = 1; uint64_t cool = GPU_KEEP_COOL_NS;
    for (int i = 1; i < GPU_KEEP_TRIES; i++) {
        CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_START, "the next try");
        t += GPU_KEEP_PROBE_NS;
        lost += nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_LOST;
        cool *= 2;
        if (i < GPU_KEEP_TRIES - 1) { CHECK(k.cool_ns == cool, "each loss doubles the wait"); t += k.cool_ns; nvn_gpu_keep_step(&k, t, 21, 1); }
    }
    CHECK(lost == GPU_KEEP_TRIES && k.state == GPU_KEEP_DONE, "GPU_KEEP_TRIES losses in a row: done");
    t += 1000 * S;
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "done: no probe however long the longer hold lasts");

    // Brief shorter holds (nvn_fstep's 0.5 s probe, or its 3 s FSTEP_PROBE_MAX, or a 5 s pause with 2 frames) do NOT clear DONE
    feed(&k, T1, 30, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_NONE && k.state == GPU_KEEP_DONE && k.losses == GPU_KEEP_TRIES, "0.5 s shorter hold does not clear DONE");
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "back to longer hold after 0.5 s probe: still DONE, no probe");
    feed(&k, T1, 180, &t);   // 3.0 s at 60 fps (< GPU_KEEP_HOLD_NS = 4.0 s)
    CHECK(nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_NONE && k.state == GPU_KEEP_DONE, "3.0 s shorter hold (< GPU_KEEP_HOLD_NS) does not clear DONE");
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_NONE, "still DONE after 3.0 s probe");
    nvn_gpu_keep_period(&k, T1, t); t += 5 * S; nvn_gpu_keep_period(&k, T1, t);   // 5 s pause with only 2 presents (< GPU_KEEP_SETTLE)
    CHECK(nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_NONE && k.state == GPU_KEEP_DONE, "5 s pause with only 2 short presents does not clear DONE");
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_NONE, "still DONE after pause");

    // Sustained shorter hold (>= GPU_KEEP_HOLD_NS and >= GPU_KEEP_SETTLE presents) clears DONE and losses
    feed(&k, T1, 250, &t);   // ~4.17 s at 60 fps
    CHECK(nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_NONE && k.state == GPU_KEEP_IDLE && k.losses == 0 && k.cool_ns == 0, "sustained shorter hold: a fresh start, not counted as won");
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_START, "the next drop probes again");

    // Flapping after a prior loss: a brief win stops spinning immediately but preserves losses until the shorter hold lasts GPU_KEEP_HOLD_NS
    t += GPU_KEEP_PROBE_NS;
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_LOST && k.losses == 1, "first loss");
    t += k.cool_ns; nvn_gpu_keep_step(&k, t, 21, 1);
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_START, "second try starts");
    feed(&k, T1, 30, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_WON && !nvn_gpu_keep_spin(&k) && k.losses == 1, "brief win stops spinning at once and keeps prior loss count");
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_START, "drops back after brief win: retries");
    t += GPU_KEEP_PROBE_NS;
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_LOST && k.losses == 2 && k.cool_ns == GPU_KEEP_COOL_NS * 2, "next loss ratchets from prior loss count instead of resetting");

    // Holds the game chose (PR #3586's review): 3 vsyncs against 1 is not probed; Bananza passes through it at a load and steps to 2, which is
    k = (nvn_gpu_keep){0}; t = 0;
    feed(&k, T1, 60, &t); feed(&k, T3, 1, &t);
    CHECK(nvn_gpu_keep_longer(&k) && nvn_gpu_keep_scripted(&k), "interval 3 after interval 1: longer, and a hold the game chose");
    CHECK(nvn_gpu_keep_step(&k, t, 20, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k) && k.probes == 0, "a heavy cutscene at interval 3: no probe");
    feed(&k, T3, 3600, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 20, 1) == GPU_KEEP_EV_NONE && k.probes == 0 && k.p_min < T1 * 1.01, "a minute of interval 3: still no probe, and the shortest hold stays 60 fps");
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 20, 1) == GPU_KEEP_EV_START, "3 -> 2: the controller's step, probed");
    feed(&k, T3, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 20, 1) == GPU_KEEP_EV_SCRIPTED && !nvn_gpu_keep_spin(&k) && k.won == 0 && k.lost == 0, "the game picks interval 3 during a probe: stopped, neither won nor lost");
    feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 12, 1) == GPU_KEEP_EV_NONE && k.won == 0, "and its return to interval 1 is not counted as won");

    // 120 Hz: a game held at 120 fps for a while (not one stray present) dropped to 60 is a longer hold, and probed
    k = (nvn_gpu_keep){0}; t = 0;
    feed(&k, T120, 120, &t); feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_longer(&k) && !nvn_gpu_keep_scripted(&k) && nvn_gpu_keep_step(&k, t, 7, 1) == GPU_KEEP_EV_START, "120 -> 60 fps with 7 ms of GPU (over 0.6 of 8.3 ms): probe");

    printf("t_gpu_keep: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}
