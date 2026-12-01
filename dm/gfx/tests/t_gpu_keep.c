// Unit test of the GPU clock keeper's decisions (../nvn/nvn_gpu_keep.h). Pure: no Metal, no clock.
#include "../nvn/nvn_gpu_keep.h"
#include <stdio.h>

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; printf("FAIL: %s\n", label); } } while (0)

static const double T1 = 1.0 / 60, T2 = 2.0 / 60, T3 = 3.0 / 60;
static const uint64_t S = 1000000000ull;

int main(void) {
    nvn_gpu_keep k = {0};
    CHECK(!nvn_gpu_keep_longer(&k) && nvn_gpu_keep_step(&k, 0, 21, 1) == GPU_KEEP_EV_NONE, "no present yet: nothing");
    nvn_gpu_keep_period(&k, 0);
    CHECK(k.p_min == 0, "period 0 (unlimited) is not a hold");

    // A game that only ever holds two vsyncs (a 30 fps game): its longer hold is its shortest, never probed
    nvn_gpu_keep_period(&k, T2);
    CHECK(nvn_gpu_keep_step(&k, 1 * S, 30, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "a game whose only hold is two vsyncs: never probed, however heavy");

    // Bananza: starts at interval 2, sets 1, then its controller drops to 2 in a heavy scene
    k = (nvn_gpu_keep){0};
    nvn_gpu_keep_period(&k, T2); nvn_gpu_keep_period(&k, T1);
    CHECK(nvn_gpu_keep_step(&k, 1 * S, 12, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "at the shortest hold: never spins (60 fps costs nothing)");
    nvn_gpu_keep_period(&k, T2);
    CHECK(nvn_gpu_keep_longer(&k), "interval 2 after interval 1 is a longer hold");
    CHECK(nvn_gpu_keep_step(&k, 2 * S, 8, 1) == GPU_KEEP_EV_NONE, "a light GPU at the longer hold (8 ms, under 0.6 of 16.7): not the clock, no probe");
    CHECK(nvn_gpu_keep_step(&k, 2 * S, 21, 0) == GPU_KEEP_EV_NONE, "not allowed (covered, unfocused, hot): no probe");
    CHECK(nvn_gpu_keep_step(&k, 2 * S, -1, 1) == GPU_KEEP_EV_NONE, "GPU time not known: no probe");
    CHECK(nvn_gpu_keep_step(&k, 2 * S, 21, 1) == GPU_KEEP_EV_START && nvn_gpu_keep_spin(&k) && k.probes == 1, "21 ms of GPU at interval 2: a probe starts and spins");
    CHECK(nvn_gpu_keep_step(&k, 3 * S, 14, 1) == GPU_KEEP_EV_NONE && nvn_gpu_keep_spin(&k), "within the probe time: keeps spinning");
    nvn_gpu_keep_period(&k, T1);
    CHECK(nvn_gpu_keep_step(&k, 3 * S + 1, 12, 1) == GPU_KEEP_EV_WON && !nvn_gpu_keep_spin(&k) && k.won == 1, "the game goes back to interval 1: won, stops at once");

    // A probe stopped by the window going away is not a loss
    nvn_gpu_keep_period(&k, T2);
    CHECK(nvn_gpu_keep_step(&k, 10 * S, 21, 1) == GPU_KEEP_EV_START, "a second drop: probe");
    CHECK(nvn_gpu_keep_step(&k, 11 * S, 21, 0) == GPU_KEEP_EV_STOPPED && !nvn_gpu_keep_spin(&k) && k.lost == 0, "the window goes away: stopped, not lost");
    CHECK(nvn_gpu_keep_step(&k, 12 * S, 21, 1) == GPU_KEEP_EV_START, "and probes again once allowed");

    // A scene that really needs the longer hold: losses back off, then the keeper waits for the hold to shorten by itself
    uint64_t t = 12 * S;
    t += GPU_KEEP_PROBE_NS;
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_LOST && !nvn_gpu_keep_spin(&k) && k.cool_ns == GPU_KEEP_COOL_NS, "no shorter hold after the probe time: lost, first wait");
    CHECK(nvn_gpu_keep_step(&k, t + GPU_KEEP_COOL_NS - 1, 21, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "within the wait: no probe");
    t += GPU_KEEP_COOL_NS;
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
    CHECK(nvn_gpu_keep_step(&k, t + 1000 * S, 21, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "done: no probe however long the longer hold lasts");
    nvn_gpu_keep_period(&k, T1);
    CHECK(nvn_gpu_keep_step(&k, t + 1001 * S, 12, 1) == GPU_KEEP_EV_NONE && k.state == GPU_KEEP_IDLE && k.losses == 0 && k.cool_ns == 0, "the hold shortens by itself: a fresh start, not counted as won");
    nvn_gpu_keep_period(&k, T2);
    CHECK(nvn_gpu_keep_step(&k, t + 1002 * S, 21, 1) == GPU_KEEP_EV_START, "the next drop probes again");

    // Cutscenes at interval 3: a probe while held longer, still a probe at interval 2 (not the shortest)
    k = (nvn_gpu_keep){0};
    nvn_gpu_keep_period(&k, T1); nvn_gpu_keep_period(&k, T3);
    CHECK(nvn_gpu_keep_step(&k, 1 * S, 9, 1) == GPU_KEEP_EV_NONE, "a light cutscene at interval 3: no probe");
    CHECK(nvn_gpu_keep_step(&k, 1 * S, 20, 1) == GPU_KEEP_EV_START, "a heavy one: probe");
    nvn_gpu_keep_period(&k, T2);
    CHECK(nvn_gpu_keep_step(&k, 2 * S, 20, 1) == GPU_KEEP_EV_NONE && nvn_gpu_keep_spin(&k), "3 -> 2 is still longer than the shortest: the probe goes on");

    // 120 Hz: a game at 120 fps (period 1/120) dropped to 60 is a longer hold too
    k = (nvn_gpu_keep){0};
    nvn_gpu_keep_period(&k, 1.0 / 120); nvn_gpu_keep_period(&k, T1);
    CHECK(nvn_gpu_keep_longer(&k) && nvn_gpu_keep_step(&k, 1 * S, 7, 1) == GPU_KEEP_EV_START, "120 -> 60 fps with 7 ms of GPU (over 0.6 of 8.3 ms): probe");

    printf("t_gpu_keep: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}
