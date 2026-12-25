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

    // Sustain at the shortest hold (Tears of the Kingdom at 60 fps on an M3 Pro): the scene takes about 0.55 vsyncs of GPU at a raised clock, macOS lowers the clock within 2-3 s
    // of the keeper stopping, the same frames then take over a vsync and the game steps to 30 again. With sustain on, a relapse arms it, and the next won probe keeps the clock up
    k = (nvn_gpu_keep){0}; k.sustain = 1; t = 0;
    feed(&k, T1, 60, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 14, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "sustain on, no probe won yet: never spins at the shortest hold, however heavy");
    feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 16, 1) == GPU_KEEP_EV_START, "the lowered clock steps the game to 30: a probe");
    t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && !nvn_gpu_keep_spin(&k) && !k.armed && k.sustains == 0, "one won probe alone does not sustain (Mario Kart World at a race end's load)");
    feed(&k, T1, 60, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 14, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "not armed: a heavy GPU at the shortest hold does not sustain");
    t += 1 * S; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 16, 1) == GPU_KEEP_EV_START && k.armed && k.relapses == 1, "back at 30 within GPU_KEEP_RELAPSE_NS of the win: a relapse arms sustain, and a probe starts");
    t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && nvn_gpu_keep_spin(&k) && k.state == GPU_KEEP_SUSTAIN && k.sustains == 1 && !k.t_won, "armed, won: keeps spinning at the shortest hold");
    t += 1 * S; feed(&k, T1, 60, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 9.7, 1) == GPU_KEEP_EV_NONE && nvn_gpu_keep_spin(&k), "a loaded GPU at the raised clock (0.58 vsync): keeps sustaining");
    CHECK(nvn_gpu_keep_step(&k, t, 9.7, 0) == GPU_KEEP_EV_SUSTAIN_END && !nvn_gpu_keep_spin(&k), "not allowed (covered, hot, Low Power Mode): stops");
    t += 1 * S;
    CHECK(nvn_gpu_keep_step(&k, t, 9.7, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "allowed again with the GPU under GPU_KEEP_FIT of the period: does not restart");
    CHECK(nvn_gpu_keep_step(&k, t, -1, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "GPU time not known: does not restart");
    CHECK(nvn_gpu_keep_step(&k, t, 11, 1) == GPU_KEEP_EV_SUSTAIN && nvn_gpu_keep_spin(&k) && k.sustains == 2, "armed, over GPU_KEEP_FIT of the period: sustains again");
    CHECK(nvn_gpu_keep_step(&k, t, 5, 1) == GPU_KEEP_EV_NONE && nvn_gpu_keep_spin(&k), "a light moment: keeps sustaining for now");
    t += GPU_KEEP_LIGHT_NS - 1;
    CHECK(nvn_gpu_keep_step(&k, t, 5, 1) == GPU_KEEP_EV_NONE && nvn_gpu_keep_spin(&k), "light for less than GPU_KEEP_LIGHT_NS: still sustaining");
    CHECK(nvn_gpu_keep_step(&k, t, 9, 1) == GPU_KEEP_EV_NONE && nvn_gpu_keep_spin(&k), "a loaded frame ends the light stretch");
    t += 1 * S;
    CHECK(nvn_gpu_keep_step(&k, t, 5, 1) == GPU_KEEP_EV_NONE && nvn_gpu_keep_spin(&k), "a new light stretch starts");
    t += GPU_KEEP_LIGHT_NS;
    CHECK(nvn_gpu_keep_step(&k, t, 5, 1) == GPU_KEEP_EV_SUSTAIN_END && !nvn_gpu_keep_spin(&k) && k.state == GPU_KEEP_IDLE && k.armed, "light for GPU_KEEP_LIGHT_NS (a menu, an interior): stops, still armed");
    CHECK(nvn_gpu_keep_step(&k, t, 11, 1) == GPU_KEEP_EV_SUSTAIN && k.sustains == 3, "loaded again: sustains");

    // A scripted hold during sustain ends it cleanly without counting as a failed sustain
    t += 2 * S; feed(&k, T3, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_SUSTAIN_END && !nvn_gpu_keep_spin(&k) && k.armed && k.fails == 0, "scripted interval 3 within GPU_KEEP_RELAPSE_NS: ends sustain without failing or disarming");
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_NONE && k.state == GPU_KEEP_IDLE, "scripted interval 3 after sustain end: not probed");
    feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 11, 1) == GPU_KEEP_EV_SUSTAIN && k.sustains == 4, "back at 60 fps and loaded: sustains again");

    // A step up while sustaining ends the sustain with its own event (its line and its spinning total), and the next step is an ordinary probe
    t += GPU_KEEP_RELAPSE_NS; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_SUSTAIN_END && !nvn_gpu_keep_spin(&k) && k.armed && k.fails == 0, "stepped to 30 after sustaining GPU_KEEP_RELAPSE_NS: the sustain ends, not counted as failed");
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_START && k.state == GPU_KEEP_PROBE, "then an ordinary probe");
    feed(&k, T3, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_SCRIPTED && !nvn_gpu_keep_spin(&k), "a hold the game chose still stops it");

    // Sustains that do not hold: GPU_KEEP_SUSTAIN_TRIES stepped out of within GPU_KEEP_RELAPSE_NS disarm it, with a wait that doubles
    feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 18, 1); t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && k.state == GPU_KEEP_SUSTAIN, "armed: a won probe sustains");
    t += 2 * S; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_SUSTAIN_END && k.armed && k.fails == 1, "stepped out after 2 s: one failed sustain, still armed");
    nvn_gpu_keep_step(&k, t, 18, 1); t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && k.state == GPU_KEEP_SUSTAIN, "won again: sustains");
    t += 2 * S; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_SUSTAIN_END && !k.armed && k.block_ns == GPU_KEEP_SUSTAIN_COOL_NS && k.t_block == t + GPU_KEEP_SUSTAIN_COOL_NS,
          "GPU_KEEP_SUSTAIN_TRIES failed sustains in a row: disarmed for GPU_KEEP_SUSTAIN_COOL_NS");
    nvn_gpu_keep_step(&k, t, 18, 1); t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && !nvn_gpu_keep_spin(&k), "disarmed: a won probe stops at once");
    t += 1 * S; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_START && !k.armed && k.relapses == 1, "a relapse during the wait does not arm it");
    t = k.t_block; feed(&k, T1, 1, &t);
    nvn_gpu_keep_step(&k, t, 10, 1); t += 1 * S; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_START && k.armed && k.relapses == 2, "after the wait, a relapse arms it again");
    for (int r = 0; r < GPU_KEEP_SUSTAIN_TRIES; r++) {
        t += 1 * S; feed(&k, T1, 1, &t); nvn_gpu_keep_step(&k, t, 10, 1);
        t += 2 * S; feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 18, 1); nvn_gpu_keep_step(&k, t, 18, 1);
    }
    CHECK(!k.armed && k.block_ns == 2 * GPU_KEEP_SUSTAIN_COOL_NS, "failing again: the wait doubles");

    // A scripted hold or a light-GPU step soon after a won probe does not count as a GPU-clock relapse
    k = (nvn_gpu_keep){0}; k.sustain = 1; t = 0;
    feed(&k, T1, 60, &t); feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t); nvn_gpu_keep_step(&k, t, 10, 1);
    t += 2 * S; feed(&k, T3, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 16, 1) == GPU_KEEP_EV_NONE && !k.armed && k.relapses == 0, "scripted interval 3 soon after a win: not a relapse");
    feed(&k, T1, 1, &t); feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t); nvn_gpu_keep_step(&k, t, 10, 1);
    t += 2 * S; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 5, 1) == GPU_KEEP_EV_NONE && !k.armed && k.relapses == 0, "light-GPU step soon after a win: not a relapse");

    // A relapse must come soon after the win, and arming lapses at the shortest hold with nothing to keep up
    k = (nvn_gpu_keep){0}; k.sustain = 1; t = 0;
    feed(&k, T1, 60, &t); feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t); nvn_gpu_keep_step(&k, t, 10, 1);
    t += GPU_KEEP_RELAPSE_NS; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 16, 1) == GPU_KEEP_EV_START && !k.armed, "a longer hold GPU_KEEP_RELAPSE_NS or more after the win: not a relapse");
    t += 1 * S; feed(&k, T1, 1, &t); nvn_gpu_keep_step(&k, t, 10, 1);
    t += 1 * S; feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1);
    t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && k.state == GPU_KEEP_SUSTAIN, "a relapse, then a won probe: sustains");
    t += 1 * S; feed(&k, T1, 60, &t); nvn_gpu_keep_step(&k, t, 5, 1); t += GPU_KEEP_LIGHT_NS;
    CHECK(nvn_gpu_keep_step(&k, t, 5, 1) == GPU_KEEP_EV_SUSTAIN_END && k.armed, "the GPU goes light: the sustain stops");
    t += GPU_KEEP_ARMED_NS - 1;
    CHECK(nvn_gpu_keep_step(&k, t, 5, 1) == GPU_KEEP_EV_NONE && k.armed, "under GPU_KEEP_ARMED_NS at the shortest hold: still armed");
    t += 1;
    CHECK(nvn_gpu_keep_step(&k, t, 5, 1) == GPU_KEEP_EV_NONE && !k.armed, "GPU_KEEP_ARMED_NS with no sustain: lapses");
    CHECK(nvn_gpu_keep_step(&k, t, 14, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k), "lapsed: a heavy GPU at the shortest hold does not sustain");

    // After a lapse, the next won probe sustains at once: the relapse that armed it already showed the clock, not the scene, keeps the longer hold (Tears of the Kingdom on an M3 Pro:
    // after each of 5 lapses in a 219-minute session, a won probe, a relapse about 3 s later and a second probe: 11 of 13 probes, each a drop to 30 fps)
    t += 100 * S; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 16, 1) == GPU_KEEP_EV_START && !k.armed, "lapsed, then a longer hold: an ordinary probe");
    t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && k.state == GPU_KEEP_SUSTAIN && k.armed && k.rearms == 1 && !k.lapsed && !k.t_won,
          "lapsed, won: armed again and sustains at once, without waiting for a second relapse");
    t += 1 * S; feed(&k, T1, 60, &t); nvn_gpu_keep_step(&k, t, 5, 1); t += GPU_KEEP_LIGHT_NS; nvn_gpu_keep_step(&k, t, 5, 1); t += GPU_KEEP_ARMED_NS;
    CHECK(nvn_gpu_keep_step(&k, t, 5, 1) == GPU_KEEP_EV_NONE && !k.armed && k.lapsed, "lapses again");
    t += 1 * S; feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1);
    CHECK(nvn_gpu_keep_step(&k, t, 16, 0) == GPU_KEEP_EV_STOPPED && k.lapsed, "a probe stopped (not allowed) keeps the lapse remembered");
    nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 0) == GPU_KEEP_EV_WON && k.state == GPU_KEEP_IDLE && !k.armed && k.lapsed, "won while not allowed: does not sustain, the lapse stays remembered");

    // Re-armed from a lapse, then disarmed by failed sustains: forgets the lapse, so after the wait a won probe alone does not sustain
    t += GPU_KEEP_RELAPSE_NS; feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 18, 1);   // past relapse window: starts an ordinary probe while lapsed
    t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && k.state == GPU_KEEP_SUSTAIN && k.armed && k.rearms == 2 && !k.lapsed, "won after lapse: re-arms and sustains");
    for (int r = 0; r < GPU_KEEP_SUSTAIN_TRIES - 1; r++) {
        t += 2 * S; feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 18, 1); nvn_gpu_keep_step(&k, t, 18, 1);
        t += 1 * S; feed(&k, T1, 1, &t); nvn_gpu_keep_step(&k, t, 10, 1);
    }
    t += 2 * S; feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 18, 1) == GPU_KEEP_EV_SUSTAIN_END && !k.armed && !k.lapsed && k.t_block > t, "failed sustains disarm it and forget the lapse");
    nvn_gpu_keep_step(&k, t, 18, 1); t = k.t_block; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && k.state == GPU_KEEP_IDLE && !k.armed && !k.lapsed, "after the wait, a won probe alone does not sustain");

    // A game that never relapsed never re-arms: no lapse without an arming first
    k = (nvn_gpu_keep){0}; k.sustain = 1; t = 0;
    feed(&k, T1, 60, &t); feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t); nvn_gpu_keep_step(&k, t, 10, 1);
    t += GPU_KEEP_ARMED_NS + 1; feed(&k, T1, 60, &t); nvn_gpu_keep_step(&k, t, 14, 1);
    feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && k.state == GPU_KEEP_IDLE && !k.lapsed && k.rearms == 0, "never armed: a later win stops at once");

    // Sustain off (the default of a zeroed keeper and of the Mac): a won probe stops at once, as before
    k = (nvn_gpu_keep){0}; t = 0;
    feed(&k, T1, 60, &t); feed(&k, T2, 1, &t);
    nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && !nvn_gpu_keep_spin(&k) && k.state == GPU_KEEP_IDLE, "sustain off: won stops at once");
    CHECK(nvn_gpu_keep_step(&k, t, 14, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k) && k.sustains == 0, "sustain off: never spins at the shortest hold");

    // Host frame-rate cap (DM_FPS_TARGET=30 after a 60 fps movie lifts the cap temporarily, #3689):
    // once the cap returns to 30 fps (T2), the effective shortest hold is T2, so 30 fps gameplay is never probed against the movie's 60 fps hold.
    k = (nvn_gpu_keep){0}; t = 0;
    nvn_gpu_keep_cap(&k, T1); feed(&k, T1, 60, &t);   // 60 fps movie
    CHECK(k.p_min > T1 * 0.99 && k.p_min < T1 * 1.01, "movie settles p_min at 60 fps");
    nvn_gpu_keep_cap(&k, T2); feed(&k, T2, 1, &t);    // gameplay back at 30 fps cap
    CHECK(!nvn_gpu_keep_longer(&k) && nvn_gpu_keep_min(&k) > T2 * 0.99, "30 fps cap raises effective shortest hold to 33.3 ms");
    CHECK(nvn_gpu_keep_step(&k, t, 45, 1) == GPU_KEEP_EV_NONE && !nvn_gpu_keep_spin(&k) && k.probes == 0, "30 fps gameplay under 30 fps cap: never probed, however heavy");
    // Dropping to 15 fps (2x the 30 fps cap) can still probe against the 30 fps cap.
    feed(&k, 2 * T2, 1, &t);
    CHECK(nvn_gpu_keep_longer(&k) && !nvn_gpu_keep_scripted(&k) && nvn_gpu_keep_step(&k, t, 25, 1) == GPU_KEEP_EV_START, "15 fps under 30 fps cap still probes against 33.3 ms");

    // Raising the cap (60 -> 30) while a probe is active at 33.3 ms stops the probe without counting it as won.
    k = (nvn_gpu_keep){0}; t = 0;
    nvn_gpu_keep_cap(&k, T1); feed(&k, T1, 60, &t); feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_START && nvn_gpu_keep_spin(&k), "probe starts while 60 fps cap is active");
    nvn_gpu_keep_cap(&k, T2);
    CHECK(!nvn_gpu_keep_longer(&k) && k.cap_raised, "lowering cap to 30 fps clears longer and marks cap_raised");
    CHECK(nvn_gpu_keep_step(&k, t, 21, 1) == GPU_KEEP_EV_STOPPED && !nvn_gpu_keep_spin(&k) && k.won == 0 && k.lost == 0, "cap change stops probe without counting a win or loss");

    // Raising the cap (60 -> 30) while sustaining at 60 fps ends sustain cleanly and disarms it.
    k = (nvn_gpu_keep){0}; k.sustain = 1; t = 0;
    nvn_gpu_keep_cap(&k, T1); feed(&k, T1, 60, &t);
    feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t); nvn_gpu_keep_step(&k, t, 10, 1);
    t += 1 * S; feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 10, 1) == GPU_KEEP_EV_WON && k.state == GPU_KEEP_SUSTAIN && k.armed, "sustaining at 60 fps");
    nvn_gpu_keep_cap(&k, T2); feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 25, 1) == GPU_KEEP_EV_SUSTAIN_END && !nvn_gpu_keep_spin(&k) && !k.armed && !k.lapsed, "cap change ends sustain and disarms");
    // Raising the cap while sustaining and simultaneously hitting a slow frame still ends sustain cleanly without counting a sustain failure.
    k = (nvn_gpu_keep){0}; k.sustain = 1; t = 0;
    nvn_gpu_keep_cap(&k, T1); feed(&k, T1, 60, &t);
    feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t); nvn_gpu_keep_step(&k, t, 10, 1);
    t += 1 * S; feed(&k, T2, 1, &t); nvn_gpu_keep_step(&k, t, 16, 1); t += 1 * S; feed(&k, T1, 1, &t);
    nvn_gpu_keep_step(&k, t, 10, 1);
    nvn_gpu_keep_cap(&k, T2); feed(&k, 2 * T2, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 25, 1) == GPU_KEEP_EV_SUSTAIN_END && !nvn_gpu_keep_spin(&k) && k.fails == 0 && !k.armed, "cap change with a slow frame still ends sustain cleanly without counting a failure");

    // 40 fps (3/120 s = 25 ms) against 60 fps (2/120 s = 16.67 ms) is exactly 1.5x: must count as a longer hold and probe (DM_FPS_40_STEP),
    // and 30 fps (4/120 s = 33.3 ms) against a 40 fps cap (3/120 s = 25 ms, 1.33x) must also count as a longer hold and probe.
    const double T40 = 3.0 / 120.0;
    k = (nvn_gpu_keep){0}; t = 0;
    feed(&k, T1, 60, &t); feed(&k, T40, 1, &t);
    CHECK(nvn_gpu_keep_longer(&k) && !nvn_gpu_keep_scripted(&k) && nvn_gpu_keep_step(&k, t, 14.5, 1) == GPU_KEEP_EV_START && nvn_gpu_keep_spin(&k),
          "60 -> 40 fps (1.5x hold 3) counts as longer hold and starts GPU clock probe");
    t += 1 * S; feed(&k, T1, 1, &t);
    CHECK(nvn_gpu_keep_step(&k, t, 13.0, 1) == GPU_KEEP_EV_WON && !nvn_gpu_keep_spin(&k), "40 -> 60 fps return wins probe");
    k = (nvn_gpu_keep){0}; t = 0;
    nvn_gpu_keep_cap(&k, T40); feed(&k, T40, 60, &t); feed(&k, T2, 1, &t);
    CHECK(nvn_gpu_keep_longer(&k) && !nvn_gpu_keep_scripted(&k) && nvn_gpu_keep_step(&k, t, 20.0, 1) == GPU_KEEP_EV_START,
          "40 -> 30 fps (1.33x hold 4 vs 3) counts as longer hold and starts GPU clock probe");

    printf("t_gpu_keep: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}
