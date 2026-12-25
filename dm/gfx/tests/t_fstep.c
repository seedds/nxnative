// Frame step controller unit tests (nvn_fstep.h): frames are simulated in vsyncs. A frame whose work w fits its hold k stays on screen k vsyncs; a longer one takes w
// (the next frame starts at once, as the display-link wait does when behind). Game time is the sum of the steps, real time the sum of the frame times.
#include "../nvn/nvn_fstep.h"
#include "../nvn/nvn_rt.h"
#include <stdio.h>
#include <string.h>

static int fail, checks;
static void check(int ok, const char *what) { checks++; fail += !ok; printf("%-78s %s\n", what, ok ? "✓" : "✗"); }

typedef struct { nvn_fstep s; double real, game; int next, slow; } sim;
// n frames of work w (vsyncs) each; GPU-or-CPU cost = w; slow: the CPU is reported slowed for reasons other than heat (probes)
static void run(sim *m, int n, double w, int kmin, int kmax, int fixed) {
    for (int i = 0; i < n; i++) {
        int k = m->s.k ? m->s.k : kmin, step = m->next ? m->next : kmin;
        double shown = w > k ? w : k;
        m->real += shown; m->game += step;
        m->next = nvn_fstep_next(&m->s, shown, w, kmin, kmax, fixed, m->slow);
    }
}

// A hitch that steps hold 1 up: seven frames of 1.6 vsyncs (pipeline compiles), 4.2 vsyncs behind in the last 30 frames and 3.6 without the longest, more than FSTEP_LATE a frame on average. Three such
// frames among frames on time are paid back by the step and keep hold 1 (below)
static void hitch(sim *m) { run(m, 7, 1.6, 1, 3, 0); }

// The GPU clock of an M1 Pro (Ocarina of Time, 2026-11-24): a scene takes at1 vsyncs at the clock a probe reaches, at2 at hold 2 and at3 at hold 3, where macOS lowers the clock
// until the work fills about two thirds of the frame; the first 20 frames back at hold 1 run as slowly as the hold before. ±0.04 of jitter
typedef struct { int k0, ramp; double prev; uint32_t r; } m1clock;
static double m1_gpu(m1clock *c, int k, double at1, double at2, double at3) {
    if (k == 1 && c->k0 > 1) c->ramp = 20;
    double t = k == 1 ? at1 : k == 2 ? at2 : at3;
    if (k > 1) c->prev = t; else if (c->ramp > 0) { c->ramp--; t = c->prev; }
    c->k0 = k; c->r = c->r * 1664525u + 1013904223u;
    return t + ((c->r >> 8) % 1000) / 1000.0 * 0.08 - 0.04;
}
// One frame of a GPU-bound game on it: the GPU's state and the hold between kmin and k it may probe (hle_nvn.c fstep_tick)
static void gpu_frame_at(sim *m, nvn_fgpu *g, double gpu, double w, int kmin, int kmax) {
    m->slow = nvn_fstep_gpu_slowed(g, gpu, &m->s, kmin); m->s.gpu_to = nvn_fgpu_between(g, &m->s);
    run(m, 1, w, kmin, kmax, 0);
}
static void gpu_frame(sim *m, nvn_fgpu *g, double gpu, double w) { gpu_frame_at(m, g, gpu, w, 1, 3); }

int main(void) {
    {   // 120 fps (hle_nvn.c fps_high): kmin 1, kmax 2, in ticks of 1/120 s. The target follows the hold, so a hold above what frames take is the game at the right speed
        sim m = {0}; m.s.per_vsync = 2; m.s.no_payback = 1;
        run(&m, 120, 0.7, 1, 2, 0); check(m.s.k == 1, "120 fps: frames of 5.8 ms hold 120");
        check(m.s.hold == FSTEP_HOLD0 * 2, "120 fps: the wait before a trial is the same real time");
        run(&m, 10, 1.6, 1, 2, 0); check(m.s.k == 2, "120 fps: frames of 13 ms step down to 60");
        run(&m, 600, 1.6, 1, 2, 0); check(m.s.k == 2, "120 fps: they stay at 60 while they do not fit");
        run(&m, 60, 4.0, 1, 2, 0); check(m.s.k == 2, "120 fps: 33 ms frames stop at 60, never a longer hold");
        run(&m, 1200, 0.7, 1, 2, 0); check(m.s.k == 1, "120 fps: frames that fit return to 120");
        sim c = {0}; c.s.per_vsync = 2; c.s.no_payback = 1;
        run(&c, 120, 0.7, 1, 2, 0); run(&c, 30, 0.7, 2, 2, 0); check(c.s.k == 2, "120 fps: a cap of 60 (a movie, a 60 Hz screen) holds two ticks");
        run(&c, 120, 0.7, 1, 2, 0); check(c.s.k == 1, "120 fps: the cap's end returns to 120");
    }
    char b[160];
    {   // fps_hold off at 120 (hle_nvn.c fstep_kmax: kmax is the cap's vsyncs, 1 tick): frames 11 % over the tick (9.25 ms, just past FSTEP_LATE) stay at 120, each shown late rather than stepping the hold to 60
        sim f = {0}; f.s.per_vsync = 2; f.s.no_payback = 1;
        run(&f, 600, 1.11, 1, 1, 0);
        snprintf(b, sizeof b, "120 fps, fps_hold off: frames of 9.2 ms hold 120, no step to 60 (k %d, ups %llu, late %llu)", f.s.k, (unsigned long long)f.s.ups, (unsigned long long)f.s.late);
        check(f.s.k == 1 && f.s.ups == 0 && f.s.late > 100, b);
    }
    {   sim m = {0}; run(&m, 600, 0.5, 1, 3, 0);
        check(m.s.k == 1 && m.s.ups == 0 && m.s.paid == 0 && m.game == m.real, "steady 60: hold 1, step 1, game time = real time");
    }
    {   sim m = {0}; run(&m, 120, 0.5, 1, 3, 0); run(&m, 600, 1.32, 1, 3, 0);   // 22 ms frames
        snprintf(b, sizeof b, "steady 22 ms frames: 30 fps after three late frames, no flapping (k %d, ups %llu, downs %llu)", m.s.k, (unsigned long long)m.s.ups, (unsigned long long)m.s.downs);
        check(m.s.k == 2 && m.s.ups == 1 && m.s.downs == 0, b);
        snprintf(b, sizeof b, "  game time %.0f against real time %.2f (debt %.2f)", m.game, m.real, m.s.debt);
        check(m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01 && m.s.debt < 1, b);
    }
    {   // Mario Kart World on an M4 Max (issue #1823): frames scattered around one vsync, three in a row late by 4 ms every 20 frames, the rest on time. The rate holds 60
        // and the step pays the late frames back, so hold 1 stays (three late frames alone stepped to 30 every second)
        sim m = {0}; run(&m, 120, 0.5, 1, 3, 0);
        for (int i = 0; i < 3000; i++) run(&m, 1, i % 20 < 3 ? 1.25 : 0.9, 1, 3, 0);
        snprintf(b, sizeof b, "near-misses, 3 of every 20 frames late by 4 ms: hold 1 (k %d, ups %llu, late %llu)", m.s.k, (unsigned long long)m.s.ups, (unsigned long long)m.s.late);
        check(m.s.k == 1 && m.s.ups == 0 && m.s.late >= 400, b);
        snprintf(b, sizeof b, "  game time %.0f against real time %.2f (debt %.2f, paid %llu)", m.game, m.real, m.s.debt, (unsigned long long)m.s.paid);
        check(m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01 && m.s.paid > 0, b);
        sim h = {0}; run(&h, 120, 0.5, 1, 3, 0); run(&h, 600, 0.9, 1, 3, 0); run(&h, 3, 1.6, 1, 3, 0); run(&h, 60, 0.9, 1, 3, 0);
        check(h.s.k == 1 && h.s.ups == 0, "  a hitch of three 27 ms frames among frames on time: hold 1");
    }
    {   // Lone stalls among near-misses (issue #1823, the reporter's M4 Max retest of 2026-11-12, defaults): every frame costs 0.45 vsyncs (GPU 6.7-7.8 ms) and the screen
        // shows three in a row 5 ms late once every 20 (15% late, 57.4 fps over 30 frames, 1.35 vsyncs short of the hold there), which keeps hold 1. Then one long frame
        // at each present of the report: 67.7 ms (693 first texture uploads), 57.7 and 43.1 ms (shader libraries, a hybrid pipeline), 54.9 and 65.4 ms (nothing listed).
        // Each counted FSTEP_SHORT_MAX (2) of the 30 frames' limit of 3, so the next three late frames stepped to 30 for 30 presents, 60 once (the probe's run before it
        // had not lasted 8 s). The step pays a stall back (game time = real time either way): one long frame is not a rate, so hold 1 throughout
        static const struct { int at; double ms; } st[] = {{1913, 67.7}, {10267, 57.7}, {10286, 43.1}, {10454, 54.9}, {11396, 65.4}};
        nvn_fstep s = {0}; s.smax = 2; int next = 1, at2 = 0; double real = 0, game = 0;
        for (int p = 0; p < 12000; p++) {
            int k = s.k ? s.k : 1; double shown = k == 1 && p % 20 >= 5 && p % 20 < 8 ? 1.3 : k;
            for (unsigned i = 0; i < sizeof st / sizeof *st; i++) if (p == st[i].at) shown = st[i].ms / (1000.0 / 60);
            real += shown; game += next; next = nvn_fstep_next(&s, shown, 0.45, 1, 3, 0, 0); at2 += s.k > 1;
        }
        snprintf(b, sizeof b, "lone stalls of 43-68 ms among near-misses (MKW, M4 Max): hold 1 (ups %llu, %d frames at hold 2)", (unsigned long long)s.ups, at2);
        check(s.ups == 0 && at2 == 0, b);
        snprintf(b, sizeof b, "  game time %.0f against real time %.2f (debt %.2f)", game, real, s.debt);
        check(real - game - s.debt > -1.01 && real - game - s.debt < 1.01, b);
    }
    {   // a scene at 1.3 vsyncs whose twelfth late frame is a 50 ms hitch: the step goes to the cheapest of the last three (2), not to the hitch (3)
        sim m = {0}; run(&m, 120, 0.5, 1, 3, 0); run(&m, 11, 1.3, 1, 3, 0);
        check(m.s.k == 1, "scene at 1.3 vsyncs: eleven late frames are 3 vsyncs behind without the longest, not yet short of hold 1");
        run(&m, 1, 3.0, 1, 3, 0);
        snprintf(b, sizeof b, "  a 3-vsync frame then: hold 2, not 3 (k %d)", m.s.k);
        check(m.s.k == 2 && m.s.ups == 1, b);
    }
    {   // a game whose stub takes steps up to 2 (Mario Kart World's STEP_MAX): frames of 2.6 vsyncs stop at hold 2, and no step above 2 is handed out
        sim m = {0}; m.s.smax = 2; int over = 0;
        run(&m, 120, 0.5, 1, 3, 0);
        for (int i = 0; i < 600; i++) { run(&m, 1, i < 300 ? 2.6 : 1.3, 1, 3, 0); over += m.next > 2; }
        snprintf(b, sizeof b, "step cap 2: frames of 2.6 then 1.3 vsyncs hold 2 at most, steps at most 2 (k %d, steps over 2: %d)", m.s.k, over);
        check(m.s.k == 2 && over == 0, b);
        sim f = {0}; f.s.smax = 2; run(&f, 10, 0.5, 1, 3, 3);
        check(f.s.k == 2 && f.next == 2, "  a step the game fixes at 3 is held at the cap");
    }
    {   // 120 fps (no payback: the game steps by its target, so a late frame is slow motion): three late frames step down to 60 whatever the average
        sim m = {0}; m.s.per_vsync = 2; m.s.no_payback = 1; run(&m, 120, 0.7, 1, 2, 0); run(&m, 3, 1.25, 1, 2, 0);
        check(m.s.k == 2, "120 fps, no payback: three frames late by 2 ms step down to 60");
    }
    {   sim m = {0}; run(&m, 120, 0.5, 1, 3, 0); run(&m, 300, 1.12, 1, 3, 0);   // 18.7 ms frames: 53 fps
        check(m.s.k == 2 && m.s.ups == 1, "steady 18.7 ms frames (53 fps): 30 fps, not 53 with a payback every 8 frames");
    }
    {   sim m = {0}; run(&m, 120, 0.5, 1, 3, 0);   // present snapshots: the caller judges lateness by the screen
        for (int i = 0; i < 20; i++) { m.s.screen = 1; m.next = nvn_fstep_next(&m.s, 1.0, 1.3, 1, 3, 0, 0); }
        check(m.s.k == 1 && m.s.ups == 0, "snapshots: costly frames the screen shows on time keep hold 1");
        for (int i = 0; i < 3; i++) { m.s.screen = 2; m.next = nvn_fstep_next(&m.s, 1.0, 0.8, 1, 3, 0, 0); }
        check(m.s.k == 2 && m.s.ups == 1, "  three frames late on screen step up, whatever their cost");
        m.next = nvn_fstep_next(&m.s, 2.0, 0.5, 1, 3, 0, 0);
        check(m.s.screen == 0, "  the screen verdict holds for one call");
    }
    {   sim m = {0}; run(&m, 120, 0.5, 1, 3, 0);   // snapshots, a game steadily too slow: frames shown on time keep the cost they do not fit out of the probes' reference
        for (int i = 0; i < 600; i++) { m.s.screen = 1; m.next = nvn_fstep_next(&m.s, 1.0, 1.12, 1, 3, 0, 0); }
        for (int i = 0; i < 3; i++) { m.s.screen = 2; m.next = nvn_fstep_next(&m.s, 1.0, 1.12, 1, 3, 0, 0); }
        for (int i = 0; i < 600; i++) { m.s.screen = 1; m.next = nvn_fstep_next(&m.s, 2.0, 1.12, 1, 3, 0, 0); }
        snprintf(b, sizeof b, "snapshots, 18.7 ms work shown on time at hold 1, then late: hold 2 stays, no probes (k %d, probes %llu)", m.s.k, (unsigned long long)m.s.probes);
        check(m.s.k == 2 && m.s.probes == 0 && m.s.downs == 0, b);
    }
    {   sim m = {0}; run(&m, 60, 0.5, 1, 3, 0);
        m.real += 6; m.game += m.next; m.next = nvn_fstep_next(&m.s, 6, 6, 1, 3, 0, 0);   // one 100 ms hitch
        check(m.next == 2 && m.s.k == 1, "100 ms hitch: the next step pays back one vsync, hold stays 1");
        int two = 0; for (int i = 0; i < 20; i++) { int st = m.next; run(&m, 1, 0.5, 1, 3, 0); two += st == 2; }
        snprintf(b, sizeof b, "  five steps of 2, then 1 (%d steps of 2); game time %.0f = real time %.0f", two, m.game, m.real);
        check(two == 5 && m.game == m.real && m.s.k == 1, b);
    }
    {   sim m = {0}; run(&m, 60, 0.5, 1, 3, 0);
        m.real += 30; m.game += m.next; m.next = nvn_fstep_next(&m.s, 30, 30, 1, 3, 0, 0);   // a 0.5 s stall
        run(&m, 60, 0.5, 1, 3, 0);
        snprintf(b, sizeof b, "0.5 s stall: 15 vsyncs paid back, %.0f dropped, not replayed (paid %llu)", m.s.dropped, (unsigned long long)m.s.paid);
        check(m.s.dropped == 14 && m.s.paid == 15 && m.real - m.game == 14 && m.s.k == 1, b);
    }
    {   sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 300, 1.3, 1, 3, 0);   // a heavy scene: 30 fps
        check(m.s.k == 2, "heavy scene: hold 2");
        run(&m, 29, 0.6, 1, 3, 0);
        check(m.s.k == 2, "  cost drops: 29 frames that fit 1 are not enough");
        run(&m, 1, 0.6, 1, 3, 0);
        check(m.s.k == 1 && m.s.trial == FSTEP_RUN, "  the 30th starts a trial at hold 1");
        run(&m, FSTEP_RUN + 10, 0.6, 1, 3, 0);
        check(m.s.k == 1 && m.s.trial == 0 && m.s.hold == FSTEP_HOLD0 && m.s.failed == 0, "  the trial holds: 60 fps again");
    }
    {   // the cost says 0.6, but frames at hold 1 take 1.5 (the cost misses something): each trial fails, and the trials spread out 1 → 2 → 4 → 8 s
        sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 30, 1.5, 1, 3, 0);
        check(m.s.k == 2, "frames at hold 1 take 1.5 vsyncs: hold 2");
        double last = m.real, gaps[4]; int ng = 0; uint64_t downs = m.s.downs;
        for (int i = 0; i < 4000 && ng < 4; i++) {
            double w = m.s.k == 1 ? 1.5 : 0.6;
            run(&m, 1, w, 1, 3, 0);
            if (m.s.downs != downs) { downs = m.s.downs; gaps[ng++] = m.real - last; last = m.real; }
        }
        snprintf(b, sizeof b, "  trials %.0f, %.0f, %.0f, %.0f vsyncs apart; %llu failed", gaps[0], gaps[1], gaps[2], gaps[3], (unsigned long long)m.s.failed);
        check(ng == 4 && gaps[0] >= 60 && gaps[1] >= 120 && gaps[2] >= 240 && gaps[3] >= 480 && gaps[3] < 560 && m.s.failed >= 3, b);
    }
    {   sim m = {0}; run(&m, 300, 0.5, 2, 2, 0);
        check(m.s.k == 2 && m.next == 2 && m.game == m.real, "30 fps cap: hold 2, step 2");
        m.real += 6; m.game += m.next; m.next = nvn_fstep_next(&m.s, 6, 6, 2, 2, 0, 0);
        int three = 0; for (int i = 0; i < 10; i++) { int st = m.next; run(&m, 1, 0.5, 2, 2, 0); three += st == 3; }
        snprintf(b, sizeof b, "  a hitch at the 30 cap is paid back with steps of 3 (%d), hold stays 2", three);
        check(three == 4 && m.s.k == 2 && m.game == m.real, b);
        run(&m, 300, 3.5, 2, 2, 0);
        check(m.s.k == 2, "  frames longer than the hold at the 30 cap: hold stays 2 (the 30 Hz link holds only even counts)");
    }
    {   sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 1, 0.5, 2, 3, 0);
        check(m.s.k == 2, "movie flag (kmin 2): hold 2 at once");
        run(&m, 120, 0.5, 2, 3, 0); run(&m, 1, 0.5, 1, 3, 0);
        check(m.s.k == 1 && m.s.ups == 0 && m.s.late == 0, "  movie ends (kmin 1): hold 1 at once");
    }
    {   sim m = {0}; run(&m, 600, 0.86, 1, 3, 0); run(&m, 600, 1.5, 2, 2, 0); run(&m, 1, 1.5, 1, 3, 0);
        check(m.s.k == 1 && m.s.grace == FSTEP_GRACE && m.s.trial == FSTEP_RUN && m.s.probes == 1,
              "cap release: count a probe, with all grace frames left for hold 1");
        int frames = 0;
        while (m.s.k == 1 && frames < 100) { run(&m, 1, 1.3, 1, 3, 0); frames++; }
        check(frames == FSTEP_GRACE + 3 && m.s.k == 2 && m.s.failed == 1 && m.s.hold == 2 * FSTEP_HOLD0,
              "  recovery fails after 30 grace frames plus 3 late frames, then doubles the hold-off");
    }
    {   sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 120, 0.5, 1, 3, 2);
        check(m.s.k == 2 && m.next == 2 && m.s.debt == 0, "the game fixes its step at 2 (BotW's VFR override): hold 2, step 2");
        run(&m, 2, 0.5, 1, 3, 0);
        check(m.s.k == 1 && m.next == 1 && m.s.late == 0, "  the override ends: hold 1, step 1, no late frame counted");
    }
    {   // a parked CPU: 20 ms frames at hold 2 never fit hold 1, and without the slow report nothing tries it
        sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 300, 1.3, 1, 3, 0); run(&m, 2000, 1.2, 1, 3, 0);
        check(m.s.k == 2 && m.s.downs == 0 && m.s.probes == 0, "not slowed: 1.2-vsync frames at hold 2 stay at hold 2, no probe");
    }
    {   // the same with the CPU reported slowed: the probe goes to hold 1, its frames take 1.5 vsyncs for 20 frames while the clock rises, then 0.6
        sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 300, 1.3, 1, 3, 0); m.slow = 1;
        int at1 = 0, up_during_grace = 0; uint64_t ups = m.s.ups;
        for (int i = 0; i < 400; i++) {
            double w = m.s.k == 1 ? (at1++ < 20 ? 1.5 : 0.6) : 1.2;
            run(&m, 1, w, 1, 3, 0);
            if (m.s.grace > 0 && m.s.ups != ups) up_during_grace = 1;
        }
        snprintf(b, sizeof b, "slowed, the clock rises: one probe to hold 1 that holds (k %d, probes %llu, failed %llu)", m.s.k, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed);
        check(m.s.k == 1 && m.s.probes == 1 && m.s.failed == 0 && m.s.ups == ups && !up_during_grace && m.s.trial == 0 && m.s.probe == 2 && m.s.hold == FSTEP_HOLD0, b);
        snprintf(b, sizeof b, "  20 late frames in the grace are paid back: game time %.0f against real time %.2f (debt %.2f)", m.game, m.real, m.s.debt);
        check(m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01 && m.s.dropped == 0, b);
    }
    {   // slowed, but hold 1 really does not fit: each probe fails after its grace, and the probes spread out 1 → 2 → 4 → 8 s
        sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 300, 1.3, 1, 3, 0); m.slow = 1;
        double last = m.real, gaps[5]; int ng = 0, at1 = 0, first_len = -1; uint64_t probes = m.s.probes;
        for (int i = 0; i < 6000 && ng < 5; i++) {
            run(&m, 1, m.s.k == 1 ? 1.5 : 1.2, 1, 3, 0);
            if (m.s.k == 1) at1++; else if (at1 && first_len < 0) first_len = at1;
            if (m.s.probes != probes) { probes = m.s.probes; gaps[ng++] = m.real - last; last = m.real; }
        }
        snprintf(b, sizeof b, "slowed, hold 1 does not fit: the first probe lasts its grace + 3 late frames (%d frames at hold 1)", first_len);
        check(first_len == FSTEP_GRACE + 3, b);
        snprintf(b, sizeof b, "  probes %.0f, %.0f, %.0f, %.0f vsyncs apart; %llu failed", gaps[1], gaps[2], gaps[3], gaps[4], (unsigned long long)m.s.failed);
        check(ng == 5 && gaps[1] >= 120 && gaps[2] >= 240 && gaps[3] >= 480 && gaps[4] >= 480 && gaps[4] < 600 && m.s.failed >= 4, b);
        snprintf(b, sizeof b, "  game time %.0f against real time %.2f (debt %.2f, dropped %.0f)", m.game, m.real, m.s.debt, m.s.dropped);
        check(m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01 && m.s.dropped == 0, b);
    }
    {   // slowed, hold 1 holds for a while: a probe that holds but whose run at hold 1 ends within 8 s counts as failed, and the next waits twice as long
        sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 300, 1.3, 1, 3, 0); m.slow = 1;
        for (int i = 0; i < 1000 && m.s.probe != 2; i++) run(&m, 1, m.s.k == 1 ? 0.6 : 1.2, 1, 3, 0);
        double hold0 = m.s.hold; uint64_t failed = m.s.failed;
        run(&m, 120, 0.6, 1, 3, 0); hitch(&m);
        snprintf(b, sizeof b, "slowed, hold 1 lasts 2 s after the probe: counted as failed (failed %llu, hold-off %.0f → %.0f vsyncs)", (unsigned long long)m.s.failed, hold0, m.s.hold);
        check(m.s.k == 2 && m.s.failed == failed + 1 && m.s.hold == 2 * hold0 && m.s.probe == 0, b);
        for (int i = 0; i < 2000 && m.s.probe != 2; i++) run(&m, 1, m.s.k == 1 ? 0.6 : 1.2, 1, 3, 0);
        hold0 = m.s.hold; failed = m.s.failed;
        run(&m, 600, 0.6, 1, 3, 0); hitch(&m);
        snprintf(b, sizeof b, "  hold 1 lasts 10 s after the next probe: the hold-off returns to 1 s (failed %llu, hold-off %.0f → %.0f vsyncs)", (unsigned long long)m.s.failed, hold0, m.s.hold);
        check(m.s.k == 2 && m.s.failed == failed && hold0 == 120 && m.s.hold == FSTEP_HOLD0, b);
    }
    {   sim m = {0}; m.slow = 1; run(&m, 600, 0.5, 1, 3, 0);
        check(m.s.k == 1 && m.s.probes == 0 && m.s.downs == 0 && m.game == m.real, "slowed at hold 1 already: nothing to probe");
        sim c = {0}; c.slow = 1; run(&c, 300, 0.5, 2, 2, 0);
        check(c.s.k == 2 && c.s.probes == 0, "  slowed at the 30 cap (kmin 2): nothing to probe");
    }
    {   // Breath of the Wild on an iPhone: GPU 0.86 at hold 1, three heavy frames step to 2, where the GPU clock falls (1.5); after the probe it rises again within 20 frames
        sim m = {0}; nvn_fgpu g = {0}; int at1 = 0, stepped = 0;
        for (int i = 0; i < 2000; i++) {
            double w = i < 600 ? 0.86 : i < 603 ? 1.25 : m.s.k >= 2 ? 1.5 : at1++ < 20 ? 1.5 : 0.86;
            stepped |= i >= 603 && m.s.k == 2;
            m.slow = nvn_fstep_gpu_slowed(&g, w, &m.s, 1);
            run(&m, 1, w, 1, 3, 0);
        }
        snprintf(b, sizeof b, "GPU clock follows the hold (BotW): one probe back to hold 1 that holds (k %d, probes %llu, failed %llu)", m.s.k, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed);
        check(stepped && m.s.k == 1 && m.s.probes == 1 && m.s.failed == 0, b);
        snprintf(b, sizeof b, "  game time %.0f against real time %.2f (debt %.2f, dropped %.0f)", m.game, m.real, m.s.debt, m.s.dropped);
        check(m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01 && m.s.dropped == 0, b);
    }
    {   // a heavier scene at the same clock: 0.9 at hold 1, then 1.12 (19 ms) for good, 1.24 times it, less than enough to call the GPU slowed. At 1.3 times (0.86 before it) it
        // is slowed: the reference learns only frames hold 1 holds, not the heavier scene's late ones there (before, they moved it to 1.01 and kept 1.12 under 1.3 times it).
        // Two probes fail and set the ratio (1), after which bounded re-probes back off (16 → 32 → 64 → 120 s)
        for (int v = 0; v < 2; v++) {
            sim m = {0}; nvn_fgpu g = {0};
            for (int i = 0; i < 4000; i++) { double w = i < 600 ? (v ? 0.86 : 0.9) : 1.12; m.slow = nvn_fstep_gpu_slowed(&g, w, &m.s, 1); run(&m, 1, w, 1, 3, 0); }
            snprintf(b, sizeof b, v ? "  0.86 → 1.12, 1.3 times: ratio learned, bounded re-probes (k %d, probes %llu, failed %llu)" : "heavier scene, GPU 0.9 → 1.12 at hold 2: not slowed, no probe (k %d, probes %llu)",
                     m.s.k, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed);
            check(m.s.k == 2 && (v ? m.s.probes >= FSTEP_GPU_FAILS && m.s.probes <= 4 && g.ratio_n[1][2] >= FSTEP_GPU_FAILS : m.s.probes == 0) && m.s.failed == m.s.probes, b);
        }
    }
    {   // a loading screen: the GPU at 0.03, then lag on the CPU steps to 2, where the GPU takes 0.17 (5.7 times as much but 3 ms): the CPU holds the frame back, not the GPU
        sim m = {0}; nvn_fgpu g = {0}; int slowed = 0;
        for (int i = 0; i < 1200; i++) { double gp = i < 600 || m.s.k == 1 ? 0.03 : 0.17, w = i < 600 ? 0.5 : 1.3; m.slow = nvn_fstep_gpu_slowed(&g, gp, &m.s, 1); slowed |= m.slow; run(&m, 1, w, 1, 3, 0); }
        check(m.s.k == 2 && !slowed && m.s.probes == 0, "GPU 0.03 → 0.17 under CPU lag: a GPU at 3 ms is not called slowed, no probe");
    }
    {   // Ocarina of Time on a Mac: GPU 0.75 at hold 1, an area's load steps to 3, where the clock falls: 1.3 with a frame of 2.0 in every 12 (no 30 frames in a row fit hold 2), and 1.0 at hold 2
        sim m = {0}; nvn_fgpu g = {0}; int at1 = 0, at3 = 0, at2 = 0;
        for (int i = 0; i < 3000; i++) {
            int k = m.s.k ? m.s.k : 1;
            double w = i < 600 ? 0.75 : i < 603 ? 3.4 : k == 3 ? (i % 12 ? 1.3 : 2.0) : k == 2 ? 1.0 : at1++ < 20 ? 1.0 : 0.75;
            at3 += i >= 603 && k == 3; at2 += i >= 603 && k == 2;
            m.slow = nvn_fstep_gpu_slowed(&g, i >= 600 && i < 603 ? 0.75 : w, &m.s, 1);   // the load's late frames are the CPU's
            run(&m, 1, w, 1, 3, 0);
        }
        snprintf(b, sizeof b, "frames over the fit at hold 3 (OoT): a trial to 2, a probe to 1 (k %d, failed %llu, %d frames at hold 3, %d at hold 2)", m.s.k, (unsigned long long)m.s.failed, at3, at2);
        check(m.s.k == 1 && m.s.probes == 1 && m.s.failed == 0 && at3 <= 40 && at2 <= 70, b);
        sim c = {0};   // a mean that does not fit hold 2 keeps hold 3
        run(&c, 600, 0.75, 1, 3, 0); run(&c, 3, 3.4, 1, 3, 0);
        for (int i = 0; i < 2400; i++) run(&c, 1, i % 12 ? 1.92 : 2.0, 1, 3, 0);
        check(c.s.k == 3 && c.s.downs == 0, "  a mean of 1.93 at hold 3 does not fit hold 2: no trial");
    }
    {   // a scene at the edge that holds 60 (0.8, one frame in 10 at 1.05, none late at hold 1): a load's ten late frames step to 2 with nothing learned at hold 1 and the GPU as fast as before
        sim m = {0}; int at2 = 0;
        for (int i = 0; i < 3000; i++) {
            double w = i >= 300 && i < 310 ? 1.4 : i % 10 ? 0.8 : 1.05;
            at2 += i >= 310 && m.s.k == 2;
            run(&m, 1, w, 1, 3, 0);
        }
        snprintf(b, sizeof b, "edge scene after a hitch (OoT): frames of 1.05 among 0.8 do not keep hold 2 (k %d, ups %llu, failed %llu, %d frames at hold 2)", m.s.k, (unsigned long long)m.s.ups, (unsigned long long)m.s.failed, at2);
        check(m.s.k == 1 && m.s.ups == 1 && m.s.failed == 0 && at2 <= 70, b);
    }
    {   // issue #2400 (OoT on an M4): 26 ms frames at hold 3 with every sixth at 30 or 31.7 ms, over the fit of hold 2 (28.3 ms) but all on time there
        for (int v = 0; v < 2; v++) {
            sim m = {0}; int at3 = 0; run(&m, 60, 0.5, 1, 3, 0); run(&m, 3, 3.5, 1, 3, 0);
            for (int i = 0; i < 600; i++) { at3 += m.s.k == 3; run(&m, 1, i % 6 == 5 ? (v ? 1.9 : 1.8) : 1.56, 1, 3, 0); }
            snprintf(b, sizeof b, "1.56 at hold 3, every sixth %.1f: hold 2 and it holds (k %d, %d frames at hold 3, failed %llu)", v ? 1.9 : 1.8, m.s.k, at3, (unsigned long long)m.s.failed);
            check(m.s.k == 2 && at3 <= 120 && m.s.failed == 0, b);
        }
    }
    {   // issue #2400 (OoT on a base M5 and an M4 Pro, whose GPU clock barely follows the hold): a scene at 0.90 vsyncs (15 ms, ±0.03) at either hold after a heavier moment
        // stepped up from a light one. Hold 1 keeps it (none late), but with a fit of 0.85 it stayed at hold 2 for good: the GPU reference was the light scene's (0.76, and
        // 0.90 is not 1.3 times it), and a scene that fits starts no probe that fails, so no ratio. A scene at 1.14 (19 ms, the M5's frame time walking in Kokiri Forest with
        // the hold off: GPU 17.7 ms, 53 fps) stays at 30
        for (int v = 0; v < 2; v++) {
            sim m = {0}; nvn_fgpu g = {0}; uint32_t r = 3; int at1 = 0; double c = v ? 1.14 : 0.90;
            for (int i = 0; i < 6700; i++) {
                r = r * 1664525u + 1013904223u; double j = ((r >> 8) % 1000) / 1000.0 * 0.06 - 0.03;
                double w = i < 600 ? 0.5 + j / 3 : i < 700 ? 1.2 + j : c + j;
                at1 += i >= 700 && m.s.k == 1;
                m.slow = nvn_fstep_gpu_slowed(&g, w, &m.s, 1);
                run(&m, 1, w, 1, 3, 0);
            }
            snprintf(b, sizeof b, "%s at either hold after a heavier moment: %s (frames at hold 1 %d of 6000, failed %llu)", v ? "  1.14" : "0.90", v ? "30 fps" : "back to 60",
                     at1, (unsigned long long)m.s.failed);
            check(v ? at1 <= 200 && m.s.k == 2 : at1 >= 5900 && m.s.k == 1 && m.s.failed <= 1, b);
        }
    }
    {   // the cost of the mean: a scene at the edge whose mean fits hold 1 (0.7, a quarter of its frames at 1.3, late there) goes back and forth between holds 1 and 2,
        // its trials held and the hold stepping up again later, about once per FSTEP_HOLD_MAX (the per-frame rule kept hold 2 for good); this pins that rate
        sim m = {0}; uint32_t r = 1; run(&m, 10, 1.6, 1, 3, 0);
        double t0 = m.real;
        for (int i = 0; i < 36000; i++) { r = r * 1664525u + 1013904223u; run(&m, 1, (r >> 8) % 4 ? 0.7 : 1.3, 1, 3, 0); }
        double cap = (m.real - t0) / FSTEP_HOLD_MAX;
        snprintf(b, sizeof b, "  edge scene with a heavy tail: steps down at most once per 8 s (downs %llu, at most %.0f, failed %llu)", (unsigned long long)m.s.downs, cap, (unsigned long long)m.s.failed);
        check(m.s.downs <= cap, b);
    }
    {   // the GPU stays slow at hold 1 too (1.5 at either hold): the probes fail after their grace, and their frames there give the ratio 1: the scene does not fit hold 1 at hold 1's
        // clock, so bounded re-probes back off (16 → 32 → 64 → 120 s; before the ratio, one every 1, 2, 4, 8 s). A lighter scene (0.95 at either hold) fits hold 1 by that ratio and holds
        sim m = {0}; nvn_fgpu g = {0}; uint64_t p1 = 0, f1 = 0;
        for (int i = 0; i < 9000; i++) {
            double w = i < 600 ? 0.86 : i < 603 ? 1.25 : i < 6000 ? 1.5 : 0.95;
            m.slow = nvn_fstep_gpu_slowed(&g, w, &m.s, 1);
            run(&m, 1, w, 1, 3, 0);
            if (i == 5999) { p1 = m.s.probes; f1 = m.s.failed; }
        }
        snprintf(b, sizeof b, "GPU slow at hold 1 too: ratio 1 learned, bounded re-probes (probes %llu, failed %llu, ratio %.2f)", (unsigned long long)p1, (unsigned long long)f1, g.ratio_at[1][2]);
        check(p1 >= FSTEP_GPU_FAILS && p1 <= 5 && f1 == p1 && g.ratio_at[1][2] == 1, b);
        snprintf(b, sizeof b, "  a lighter scene that fits hold 1 by the ratio: its probe holds (k %d, probes %llu, failed %llu)", m.s.k, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed);
        check(m.s.k == 1 && m.s.probes == p1 + 1 && m.s.failed == f1, b);
        snprintf(b, sizeof b, "  game time %.0f against real time %.2f (debt %.2f)", m.game, m.real, m.s.debt);
        check(m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01, b);
    }
    {   // Ocarina of Time on an M4 Pro at render scale 1.333 (2026-11-15), a clock that barely moves: Hyrule Field takes 1.00 vsyncs at hold 2 and more at hold 1 (frames back to back:
        // GPU 1.03-1.09, cost 1.13-1.26 at the failures; 1.12 here), stepped up by a hitch. Two failed probes give a ratio under 1, so the estimate at hold 1 is over it and only bounded re-probes follow (with the ratio taken as 1 the estimate was 1.00, and they
        // went on failing every 8 s); a lighter scene after it (0.90 at hold 2, 0.94 at hold 1) fits hold 1: a trial, which holds, with no probe and no failure
        sim m = {0}; nvn_fgpu g = {0}; uint64_t p1 = 0, f1 = 0; uint32_t r = 7;
        for (int i = 0; i < 9600; i++) {
            int k = m.s.k ? m.s.k : 1; r = r * 1664525u + 1013904223u; double j = ((r >> 8) % 1000) / 1000.0 * 0.06 - 0.03;
            double w = i < 600 ? 0.25 : i < 603 ? 3.0 : i < 6600 ? (k == 1 ? 1.12 : 1.00) + j : (k == 1 ? 0.94 : 0.90) + j / 3;
            m.slow = nvn_fstep_gpu_slowed(&g, w, &m.s, 1);
            run(&m, 1, w, 1, 3, 0);
            if (i == 6599) { p1 = m.s.probes; f1 = m.s.failed; }
        }
        snprintf(b, sizeof b, "GPU a little slower at hold 1 (OoT, M4 Pro): %llu probes, %llu failed, backed off (ratio %.2f)", (unsigned long long)p1, (unsigned long long)f1, g.ratio_at[1][2]);
        check(p1 >= FSTEP_GPU_FAILS && p1 <= 5 && f1 == p1 && g.ratio_at[1][2] < 1, b);
        snprintf(b, sizeof b, "  a lighter scene after it: a trial back to hold 1 that holds (k %d, probes %llu, failed %llu)", m.s.k, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed);
        check(m.s.k == 1 && m.s.probes == p1 && m.s.failed == f1, b);
    }
    {   // probes failed by a stall (a load: GPU 5 vsyncs for 10 frames after the grace, Ocarina of Time on an M4 Pro gave 4.4 and 5.7) give no ratio: a scene of 0.84 at hold 1
        // and 1.34 at hold 2 (the clock lowered, over the fit, so no trial) is probed again after them, and holds; taken as the smallest ratio (0.75) they made it 1.79 at hold 1
        sim m = {0}; nvn_fgpu g = {0}; int stalls = 0, at1 = 0, post = 0;
        for (int i = 0; i < 4000; i++) {
            int k = m.s.k ? m.s.k : 1; at1 = k == 1 ? at1 + 1 : 0;
            post = m.s.probe == 1 && k == 1 && m.s.grace == 0 ? post + 1 : 0;
            double w = i < 600 ? 0.25 : i < 603 ? 3.0 : k > 1 ? 1.34 : stalls < 2 && m.s.probe == 1 && post >= 1 && post <= 10 ? 5.0 : at1 <= 20 ? 1.34 : 0.84;
            uint64_t f = m.s.failed;
            m.slow = nvn_fstep_gpu_slowed(&g, w, &m.s, 1);
            run(&m, 1, w, 1, 3, 0);
            stalls += m.s.failed != f;
        }
        snprintf(b, sizeof b, "two probes failed by a stall give no ratio, the next probe holds (k %d, probes %llu, failed %llu, ratios %d)", m.s.k, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed, g.ratio_n[1][2] + g.ratio_n[1][3]);
        check(m.s.k == 1 && m.s.failed == 2 && m.s.probes == 3 && g.ratio_n[1][2] + g.ratio_n[1][3] == 0, b);
    }
    {   // Ocarina of Time on an M1 Pro (2026-11-24, m1_gpu): a scene of 1.8 vsyncs at hold 1, 1.9 at hold 2, 2.0 at hold 3 (over the fit of hold 2) holds 30 fps. A hitch at hold 2
        // (six frames of 2.8: a controller joining) steps to 3; the probes back to hold 1 fail there and give hold 3 its ratio (1.11), by which the scene takes 1.8 at hold 1: not
        // slowed, so from the third such hitch on nothing tried hold 2, which holds it (20 fps for minutes). With the probe to the hold between, each hitch costs seconds at hold 3
        sim m = {0}; nvn_fgpu g = {0}; m1clock c = {.r = 5}; int at3 = 0; uint64_t f0 = 0;
        for (int i = 0; i < 12600; i++) {
            int k = m.s.k ? m.s.k : 1, h = i >= 1500 && (i - 1500) % 1800 < 6;
            double gt = i < 600 ? 0.5 : h ? 2.8 : m1_gpu(&c, k, 1.8, 1.9, 2.0);
            if (g.ratio_n[1][3] < FSTEP_GPU_FAILS) f0 = m.s.failed; else at3 += k == 3;
            gpu_frame(&m, &g, gt, gt);
        }
        snprintf(b, sizeof b, "GPU 2.0 at hold 3, 1.9 at 2, 1.8 at 1 (OoT, M1 Pro): hold 2 after each hitch (k %d, %d frames at hold 3 after the ratio, failed %llu)", m.s.k, at3,
                 (unsigned long long)(m.s.failed - f0));
        check(g.ratio_n[1][3] >= FSTEP_GPU_FAILS && g.ratio_at[1][3] > 1.05 && m.s.k == 2 && at3 <= 600 && m.s.failed == f0, b);
    }
    {   // the same in ticks of 1/120 s (nvn_fstep.t120: Ocarina of Time's FRAME_STEP_120 stubs): holds of 2 / 4 / 6 ticks, the scene 3.6 / 3.8 / 4.0 ticks there;
        // the probe goes to 4 ticks, the hold between that whole vsyncs give (never 3 or 5 at a kmin of 2)
        sim m = {0}; m.s.t120 = 1; m.s.per_vsync = 2; nvn_fgpu g = {0}; m1clock c = {.r = 5}; int at6 = 0, odd = 0; uint64_t f0 = 0;
        for (int i = 0; i < 12600; i++) {
            int k = m.s.k ? m.s.k : 2, h = i >= 1500 && (i - 1500) % 1800 < 6;
            double gt = i < 600 ? 1.0 : h ? 5.6 : 2 * m1_gpu(&c, k / 2, 1.8, 1.9, 2.0);
            if (g.ratio_n[2][6] < FSTEP_GPU_FAILS) f0 = m.s.failed; else at6 += k == 6;
            odd += k % 2;
            gpu_frame_at(&m, &g, gt, gt, 2, 6);
        }
        snprintf(b, sizeof b, "  in ticks of 1/120 s: 4 ticks after each hitch (k %d, %d frames at 6 after the ratio, failed %llu, odd holds %d)", m.s.k, at6,
                 (unsigned long long)(m.s.failed - f0), odd);
        check(g.ratio_n[2][6] >= FSTEP_GPU_FAILS && m.s.k == 4 && at6 <= 600 && m.s.failed == f0 && !odd, b);
    }
    {   // the same Mac, a fresh start (2026-11-24): a light scene (0.85), a load (0.15), then the heavy scene's first frames at hold 1 take 2.5 vsyncs (2.0–2.7 in the run) at the
        // clock the load left, among stalls (592, 177 and 152 ms frames) whose grace kept them from stepping up for about 75 frames (100 here); three late frames then step to 3,
        // where the clock falls until the work fills two thirds of the frame (2.5 → 2.0 over 200 frames). Learned, those frames make the GPU's reference at hold 1 about 2.4,
        // against which hold 3 is not slowed: no probe came in the run's 25 s. The reference learns only frames hold 1 holds: the probes come, two fail, and hold 2 holds
        sim m = {0}; nvn_fgpu g = {0}; m1clock c = {.r = 9}; int at3 = 0, n3 = 0;
        for (int i = 0; i < 6000; i++) {
            int k = m.s.k ? m.s.k : 1; n3 += k == 3;
            double gt = i < 600 ? 0.85 : i < 900 ? 0.15 : k == 1 && !m.s.ups ? 2.5 : m1_gpu(&c, k, 1.8, 1.9, fmax(2.0, 2.5 - n3 * 0.0025));
            at3 += i >= 3000 && k == 3;
            gpu_frame(&m, &g, gt, i >= 900 && i < 1000 && i % 20 == 0 ? 10 : gt);   // the stalls
        }
        snprintf(b, sizeof b, "  a load, then 2.5 at hold 1 among stalls, 1 → 3: hold 2 (k %d, %d of the last 3000 frames at hold 3, failed %llu, reference %.2f)", m.s.k, at3,
                 (unsigned long long)m.s.failed, g.ref_at[1]);
        check(m.s.k == 2 && at3 == 0 && m.s.failed <= 6 && g.ref_at[1] < 0.5, b);
    }
    {   // a scene the clock cannot bring under hold 2 (2.4 at every hold): two probes back to hold 1 fail and give the ratio 1, by which it fits no hold between: hold 3, no probe to hold 2, bounded re-probes only
        sim m = {0}; nvn_fgpu g = {0}; m1clock c = {.r = 11}; int at2 = 0;
        for (int i = 0; i < 6000; i++) { int k = m.s.k ? m.s.k : 1; double gt = i < 600 ? 0.5 : m1_gpu(&c, k, 2.4, 2.4, 2.4); gpu_frame(&m, &g, gt, gt); at2 += m.s.k == 2; }
        snprintf(b, sizeof b, "  2.4 at every hold: hold 3, no probe to hold 2 (k %d, at2 %d, probes %llu, failed %llu)", m.s.k, at2, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed);
        check(m.s.k == 3 && at2 == 0 && m.s.probes >= FSTEP_GPU_FAILS && m.s.probes <= 6 && m.s.failed == m.s.probes, b);
    }
    {   // the GPU fits hold 2 by the ratio (as above) but the CPU needs 2.3 vsyncs at every hold: each probe to hold 2 fails, and they wait as the unpaced ones do (uhold), 1 s doubled
        // up to 60 s, not the 8 s of a probe to hold 1
        sim m = {0}; nvn_fgpu g = {0}; m1clock c = {.r = 13}; uint64_t p = 0; double last = 0, gap = 1e9; int late_probes = 0;
        for (int i = 0; i < 36000; i++) {
            int k = m.s.k ? m.s.k : 1; double gt = i < 600 ? 0.5 : m1_gpu(&c, k, 1.8, 1.9, 2.0);
            gpu_frame(&m, &g, gt, i < 600 ? gt : fmax(gt, 2.3));
            if (m.s.probes != p) { p = m.s.probes; if (m.real >= 18000 * 3) { late_probes++; if (last) gap = fmin(gap, m.real - last); } last = m.real; }
        }
        snprintf(b, sizeof b, "  the CPU needs hold 3 (2.3): probes to hold 2 fail at most once a minute (%d in the last %.0f min, %.0f s apart at least)", late_probes, (m.real - 18000 * 3) / 3600,
                 gap / 60);
        check(m.s.k == 3 && late_probes >= 2 && gap >= FSTEP_UHOLD_MAX, b);
    }
    {   // genuinely overloaded GPU under strong DVFS (2.1 at hold 1, 3.0 at hold 2, 3.4 at hold 3: ~1.6x slowdown): cur / ratio is ~2.1 > FSTEP_FIT * 2, so after two failed
        // probes to hold 1 learn hold 3's ratio there is no probe to hold 2 (only backed-off re-probes to hold 1), and game time stays paced at hold 3
        sim m = {0}; nvn_fgpu g = {0}; m1clock c = {.r = 17}; int at2 = 0;
        for (int i = 0; i < 6000; i++) { int k = m.s.k ? m.s.k : 1; double gt = i < 600 ? 0.5 : m1_gpu(&c, k, 2.1, 3.0, 3.4); gpu_frame(&m, &g, gt, gt); at2 += m.s.k == 2; }
        snprintf(b, sizeof b, "  overloaded GPU under 1.6x DVFS (2.1 / 3.0 / 3.4): hold 3, no probe to hold 2 (k %d, at2 %d, probes %llu, failed %llu)", m.s.k, at2, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed);
        check(m.s.k == 3 && at2 == 0 && m.s.probes >= FSTEP_GPU_FAILS && m.s.probes <= 6 && m.s.failed == m.s.probes && g.ratio_at[1][3] > 1.5, b);
    }
    {   // borderline GPU-overloaded scene: hold 1's clock reaches 1.85 (<= FSTEP_FIT * 2) and hold 3 takes 2.15 (ratio ~1.16), yet hold 2 itself cannot hold (2.20 > 2.1):
        // probes to hold 2 fail, back off via uhold to at most once a minute, and stay paced (game time = real time within debt)
        sim m = {0}; nvn_fgpu g = {0}; m1clock c = {.r = 19}; uint64_t p = 0; double last = 0, gap = 1e9; int late_probes = 0;
        for (int i = 0; i < 36000; i++) {
            int k = m.s.k ? m.s.k : 1; double gt = i < 600 ? 0.5 : m1_gpu(&c, k, 1.85, 2.20, 2.15);
            gpu_frame(&m, &g, gt, gt);
            if (m.s.probes != p) { p = m.s.probes; if (m.real >= 18000 * 3) { late_probes++; if (last) gap = fmin(gap, m.real - last); } last = m.real; }
        }
        snprintf(b, sizeof b, "  borderline GPU-overloaded at hold 2 (1.85 / 2.20 / 2.15): backs off to 60 s (%d in last %.0f min, gap %.0f s)", late_probes, (m.real - 18000 * 3) / 3600, gap / 60);
        check(m.s.k == 3 && late_probes >= 2 && gap >= FSTEP_UHOLD_MAX && fabs(m.real - m.game - m.s.debt) < 1.01, b);
    }
    {   // intermediate-hold probe that holds (probe == 2, uprobe == 2 at hold 2) resets hold/uhold after 8 s, and a later fit trial 2 → 1 clears probe/uprobe cleanly
        // (neither doubling uhold on failure nor leaving probe == 2 on success)
        for (int fail_fit = 0; fail_fit < 2; fail_fit++) {
            sim m = {0}; nvn_fgpu g = {0}; m1clock c = {.r = 5};
            for (int i = 0; i < 8000 && (g.ratio_n[1][2] < FSTEP_GPU_FAILS || g.ratio_n[1][3] < FSTEP_GPU_FAILS); i++) {
                int k = m.s.k ? m.s.k : 1, h = i >= 1500 && (i - 1500) % 1800 < 6;
                double gt = i < 600 ? 0.5 : h ? 2.8 : m1_gpu(&c, k, 1.8, 1.9, 2.0);
                gpu_frame(&m, &g, gt, gt);
            }
            // Step to hold 3 and fail one hold-2 probe (CPU 2.3) so uhold doubles above FSTEP_HOLD0, then let the next hold-2 probe hold
            run(&m, 6, 2.8, 1, 3, 0);
            uint64_t f0 = m.s.failed;
            for (int i = 0; i < 600 && m.s.failed == f0; i++) { int k = m.s.k ? m.s.k : 1; double gt = m1_gpu(&c, k, 1.8, 1.9, 2.0); gpu_frame(&m, &g, gt, fmax(gt, 2.3)); }
            int uhold_raised = m.s.uhold > FSTEP_HOLD0;
            for (int i = 0; i < 1200 && !(m.s.k == 2 && m.s.probe == 2); i++) { int k = m.s.k ? m.s.k : 1; double gt = m1_gpu(&c, k, 1.8, 1.9, 2.0); gpu_frame(&m, &g, gt, gt); }
            int at2_p2 = m.s.k == 2 && m.s.probe == 2 && m.s.uprobe == 2;
            // After 8 s at hold 2, hold and uhold return to FSTEP_HOLD0 without needing a step-up
            if (fail_fit) for (int i = 0; i < 300; i++) { double gt = m1_gpu(&c, 2, 1.8, 1.9, 2.0); gpu_frame(&m, &g, gt, gt); }
            int reset_ok = !fail_fit || (m.s.k == 2 && m.s.hold == FSTEP_HOLD0 && m.s.uhold == FSTEP_HOLD0);
            // Scene becomes light (0.6) with GPU probes gated off (e.g. LPM / thermal): fit trial 2 → 1 starts with probe and uprobe cleared
            m.slow = 0; m.s.gpu_to = 0;
            for (int i = 0; i < 600 && m.s.k != 1; i++) run(&m, 1, 0.6, 1, 3, 0);
            int trial_clean = m.s.k == 1 && m.s.trial == FSTEP_RUN && m.s.probe == 0 && m.s.uprobe == 0;
            double uhold_before = m.s.uhold;
            if (fail_fit) {
                run(&m, 15, 1.5, 1, 3, 0);   // fail the fit trial: uhold must not double
                snprintf(b, sizeof b, "  hold-2 probe held > 8 s then failed fit trial 2 → 1: uhold stays %.0f (k %d)", m.s.uhold, m.s.k);
                check(uhold_raised && at2_p2 && reset_ok && trial_clean && m.s.k == 2 && m.s.uhold == uhold_before, b);
            } else {
                run(&m, FSTEP_RUN + 5, 0.6, 1, 3, 0);   // fit trial holds: enters tpend, not probe == 2
                snprintf(b, sizeof b, "  hold-2 probe then held fit trial 2 → 1: enters tpend (k %d, tpend %d, probe %d, uprobe %d)", m.s.k, m.s.tpend, m.s.probe, m.s.uprobe);
                check(uhold_raised && at2_p2 && trial_clean && m.s.k == 1 && m.s.tpend == 1 && m.s.probe == 0 && m.s.uprobe == 0, b);
            }
        }
    }
    // A GPU clock that follows the hold (dvfs): w is the scene's GPU time at hold 1's clock; at a longer hold it takes drop times as long, and the first 20 frames back at hold 1
    // still do. Each case starts on a title screen (0.25), whose reference the heavy scene's few frames at hold 1 move only part of the way before it steps up
    for (int c = 0; c < 4; c++)
        for (int d = 0; d < 3; d++) {
            static const double drops[] = {1.6, 2.0, 3.0};
            sim m = {0}; nvn_fgpu g = {0}; int ramp = 0, k0 = 1, at1 = 0, n = c == 3 ? 12000 : 7800, from = c == 3 ? 6000 : 600; uint64_t p0 = 0, f0 = 0;
            for (int i = 0; i < n; i++) {
                int k = m.s.k ? m.s.k : 1;
                if (k == 1 && k0 > 1) ramp = 20;
                k0 = k;
                // c 0: Kokiri Forest (Ocarina of Time on an Android port): 1.25 at hold 1, 2.05 for 60 frames in every 400 as the camera turns; c 1: Hyrule Field at night
                // (OoT on an M2 Pro): 1.12; c 2: a scene at 0.6 after 1.25 from the start (the heavy scene's reference, over hold 1); c 3: Kokiri Forest, then 0.6
                double w = c == 2 ? (i < 1800 ? 1.25 : 0.6) : i < 600 ? 0.25 : c == 1 ? 1.12 : c == 3 && i >= 6000 ? 0.6 : i % 400 >= 340 ? 2.05 : 1.25;
                if (c == 2 && i == 0) from = 1800;
                double gt = k > 1 || ramp-- > 0 ? w * drops[d] : w;
                if (i == from) { p0 = m.s.probes; f0 = m.s.failed; }
                at1 += i >= from && k == 1;
                m.slow = nvn_fstep_gpu_slowed(&g, gt, &m.s, 1);
                run(&m, 1, gt, 1, 3, 0);
            }
            unsigned long long pr = m.s.probes - p0, fl = m.s.failed - f0;
            if (c < 2) {
                snprintf(b, sizeof b, "%s, GPU %.1fx at a longer hold: %llu probes, all failed (frames at hold 1: %d)", c ? "  Hyrule Field 1.12 (OoT, M2 Pro)" : "Kokiri Forest 1.25 / 2.05 (OoT)", drops[d], pr, at1);
                check(pr <= 8 && fl == pr && at1 <= 280, b);   // two failed probes give a hold its ratio, then bounded re-probes back off 16 → 32 → 64 → 120 s (vs 15-48 before ratio_at)
            } else {
                snprintf(b, sizeof b, "  %s, GPU %.1fx: back to hold 1 (k %d, frames at hold 1 %d of %d, probes %llu, failed %llu)", c == 2 ? "1.25 from the start, then 0.6" : "Kokiri Forest, then 0.6", drops[d], m.s.k, at1, n - from, pr, fl);
                check(m.s.k == 1 && at1 >= n - from - 600 && fl == 0, b);
            }
        }
    {   // Breath of the Wild on an iPhone (2026-10-21): frames of 0.80 / 0.92 vsyncs at hold 1 for 20 s, pipeline compiles step to 2, and the scene costs the same there:
        // the cost that held hold 1 starts one probe, which holds (both frames fit FSTEP_FIT too, but the probe starts before 30 of them in a row)
        sim m = {0};
        for (int i = 0; i < 1200; i++) run(&m, 1, i % 2 ? 0.92 : 0.80, 1, 3, 0);
        hitch(&m);
        int stepped = m.s.k == 2; double ref = m.s.cref;
        for (int i = 0; i < 600; i++) run(&m, 1, i % 2 ? 0.92 : 0.80, 1, 3, 0);
        snprintf(b, sizeof b, "hitch after 20 s at hold 1, same cost at hold 2 (BotW): one probe back that holds (k %d, probes %llu, failed %llu)", m.s.k, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed);
        check(stepped && ref > 0.84 && ref < 0.88 && m.s.k == 1 && m.s.probes == 1 && m.s.failed == 0 && m.s.probe == 2 && m.s.downs == 1, b);
        snprintf(b, sizeof b, "  game time %.0f against real time %.2f (debt %.2f, dropped %.0f)", m.game, m.real, m.s.debt, m.s.dropped);
        check(m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01 && m.s.dropped == 0, b);
    }
    {   // the scene gets heavier (1.15 / 1.25 at hold 1, 1.4 times what held): hold 2 and no probe; back to the old scene, the cost that held starts one
        sim m = {0};
        for (int i = 0; i < 1200; i++) run(&m, 1, i % 2 ? 0.92 : 0.80, 1, 3, 0);
        for (int i = 0; i < 1200; i++) run(&m, 1, i % 2 ? 1.25 : 1.15, 1, 3, 0);
        check(m.s.k == 2 && m.s.probes == 0 && m.s.downs == 0, "heavier scene, cost 1.4 times what held hold 1: hold 2, no probe");
        for (int i = 0; i < 600; i++) run(&m, 1, i % 2 ? 0.92 : 0.80, 1, 3, 0);
        check(m.s.k == 1 && m.s.probes == 1 && m.s.failed == 0, "  the scene gets lighter again, back to the cost that held: one probe back that holds");
    }
    {   // hold 1 held only 5 s before the hitch: that run proves nothing (a device that steps up every few seconds keeps 30 rather than flap). Frames of 0.92 / 1.02,
        // whose mean is over FSTEP_FIT, so no trial either
        sim m = {0};
        for (int i = 0; i < 300; i++) run(&m, 1, i % 2 ? 1.02 : 0.92, 1, 3, 0);
        hitch(&m);
        for (int i = 0; i < 2000; i++) run(&m, 1, i % 2 ? 1.02 : 0.92, 1, 3, 0);
        check(m.s.k == 2 && m.s.probes == 0 && m.s.cref == 0, "hitch after 5 s at hold 1: no cost that held, no probe");
    }
    {   // the cost at hold 2 is what held, but hold 1 no longer fits (1.3 there): each probe fails, the probes spread out 1 → 2 → 4 → 8 s, and the cost that held is kept
        sim m = {0}; double last = 0, gaps[5]; int ng = 0; uint64_t probes = 0;
        run(&m, 1200, 0.97, 1, 3, 0); hitch(&m);
        for (int i = 0; i < 6000 && ng < 5; i++) {
            run(&m, 1, m.s.k == 1 ? 1.3 : 0.97, 1, 3, 0);
            if (m.s.probes != probes) { probes = m.s.probes; gaps[ng++] = m.real - last; last = m.real; }
        }
        snprintf(b, sizeof b, "same cost at hold 2 but hold 1 does not fit: probes fail (%llu of %llu), cost that held kept at %.2f", (unsigned long long)m.s.failed, (unsigned long long)m.s.probes, m.s.cref);
        check(ng == 5 && m.s.failed >= 4 && m.s.cref > 0.96 && m.s.cref < 0.98, b);
        snprintf(b, sizeof b, "  probes %.0f, %.0f, %.0f, %.0f vsyncs apart; game time %.0f against real time %.2f (debt %.2f)", gaps[1], gaps[2], gaps[3], gaps[4], m.game, m.real, m.s.debt);
        check(gaps[1] >= 120 && gaps[2] >= 240 && gaps[3] >= 480 && gaps[4] >= 480 && gaps[4] < 600 && m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01, b);
    }
    for (int sustained = 0; sustained < 2; sustained++) {
        // The first movie follows an uninterrupted run: no earlier hitch has saved cref. Only a run of at least 8 s proves that this cost held 60.
        sim m = {0}; run(&m, sustained ? 1200 : 300, 0.97, 1, 3, 0);
        run(&m, 600, 0.5, 2, 2, 0);
        check(sustained ? m.s.cref_at[1] > 0.96 && m.s.cref_at[1] < 0.98 : m.s.cref_at[1] == 0,
              sustained ? "first movie after 20 s at 60: save the sustained run without an earlier hitch"
                        : "first movie after only 5 s at 60: no proven cost to save");
        run(&m, 60, 0.97, 1, 3, 0); uint64_t probes = m.s.probes; hitch(&m);
        for (int i = 0; i < 1200; i++) run(&m, 1, m.s.k == 1 ? 0.97 : 1.0, 1, 3, 0);   // over FSTEP_FIT at hold 2: no trial
        check(sustained ? m.s.k == 1 && m.s.probes > probes : m.s.k == 2 && m.s.probes == probes,
              sustained ? "  hitch 1 s after the first movie: the saved run brings 60 back"
                        : "  hitch after a short unproven run: keep 30 without a same-cost probe");
    }
    {   // Later movies keep the last proven cost through short runs, and replace it after another sustained run at a different cost.
        sim m = {0}; run(&m, 1200, 0.86, 1, 3, 0); run(&m, 120, 0.5, 2, 2, 0);
        run(&m, 120, 0.6, 1, 3, 0); run(&m, 120, 0.5, 2, 2, 0);
        check(m.s.cref_at[1] > 0.85 && m.s.cref_at[1] < 0.87, "second movie after only 2 s: keep the earlier proven cost");
        run(&m, 1200, 0.6, 1, 3, 0); run(&m, 120, 0.5, 2, 2, 0);
        check(m.s.cref_at[1] > 0.59 && m.s.cref_at[1] < 0.61, "  another sustained run before a movie: update the proven cost");
    }
    {   sim m = {0}; run(&m, 1200, 0.86, 1, 3, 0); hitch(&m); double held = m.s.cref; run(&m, 1, 0.5, 2, 3, 0);
        check(held > 0.85 && m.s.cref == 0 && m.s.run <= 2, "movie flag (kmin 2): the cost that held kmin 1 is set aside");
        run(&m, 120, 0.5, 2, 3, 0); run(&m, 1, 0.5, 1, 3, 0);
        check(m.s.cref == held, "  movie ends (kmin 1): the cost that held kmin 1 comes back");
    }
    {   // Tears of the Kingdom's prerendered movies set a 30 cap (kmin 2). A GPU-bound game at 0.86 vsyncs at hold 1 and 0.9 at hold 2 (the clock lowered for the longer hold)
        // has learned the cost that held hold 1 from a hitch; after a 10 s movie, pipeline compiles 1 s in (hitch) step it up before 8 s at hold 1 relearn it
        sim m = {0}; run(&m, 1200, 0.86, 1, 3, 0); hitch(&m);
        for (int i = 0; i < 1200; i++) run(&m, 1, m.s.k == 1 ? 0.86 : 0.9, 1, 3, 0);
        double held = m.s.cref; int at1 = 0;
        run(&m, 600, 0.5, 2, 2, 0); run(&m, 60, 0.86, 1, 3, 0); hitch(&m);
        for (int i = 0; i < 1200; i++) { run(&m, 1, m.s.k == 1 ? 0.86 : 0.9, 1, 3, 0); at1 += i >= 600 && m.s.k == 1; }
        snprintf(b, sizeof b, "  a hitch 1 s after a movie: the cost that held hold 1 starts a probe (k %d, at hold 1 %d of the last 600)", m.s.k, at1);
        check(held > 0.85 && m.s.k == 1 && at1 == 600, b);
    }
    // The iOS thermal cap (hle_nvn.c thermal_capped): 30 fps from frame 600 for 30 s. Breath of the Wild on an iPhone, GPU-bound: 0.86 vsyncs (14.4 ms) at hold 1, 1.5 (25 ms)
    // at hold 2, where the clock follows the hold. After the cap and after each run at hold 2, the first 10 frames at hold 1 take 1.5 until the clock rises again; c = 1: the
    // first 60 frames after the cap (a clock slower to come back), so the probe at the cap's end fails; c = 2: hold 1 takes 1.3 for good after the cap (a heavier scene)
    for (int c = 0; c < 3; c++) {
        static const char *const what[] = {"thermal cap ends: the probe's grace covers the clock, hold 1 at once and it stays (k %d, %d steps up after the cap, at hold 1 %d of the last 600)",
                                           "  the clock takes 1 s: the probe fails, the GPU against hold 1's own reference starts another (k %d, %d steps up, at hold 1 %d of the last 600)",
                                           "  hold 1 no longer fits (1.3): a probe at most every 8 s, at hold 1 %d of the last 600; game time %.0f against real time %.2f (probes %llu)"};
        int rise = 600 + 1800, since1 = 0, at1 = 0, n = rise + 3600; uint64_t probes = 0, ups = 0; double last = 0, gap = 1e9;
        sim m = {0}; nvn_fgpu g = {0};
        for (int i = 0; i < n; i++) {
            int kmin = i >= 600 && i < rise ? 2 : 1, kmax = kmin == 2 ? 2 : 3, k = m.s.k ? m.s.k : kmin;
            since1 = k == 1 ? since1 + 1 : 0;
            double w = k >= 2 ? 1.5 : i < rise ? 0.86 : c == 2 ? 1.3 : since1 <= 10 || (c == 1 && i < rise + 60) ? 1.5 : 0.86;
            m.slow = nvn_fstep_gpu_slowed(&g, w, &m.s, kmin);
            run(&m, 1, w, kmin, kmax, 0);
            if (i == rise - 1) ups = m.s.ups;
            if (i >= n - 600) at1 += m.s.k == 1;
            if (i > rise + 1200 && m.s.probes != probes) { if (last) gap = gap < m.real - last ? gap : m.real - last; last = m.real; }
            probes = m.s.probes;
        }
        int up = (int)(m.s.ups - ups);
        if (c < 2) { snprintf(b, sizeof b, what[c], m.s.k, up, at1); check(m.s.k == 1 && at1 == 600 && (c || !up), b); }
        else {
            snprintf(b, sizeof b, what[c], at1, m.game, m.real, (unsigned long long)m.s.probes);
            check(at1 < 100 && gap >= FSTEP_HOLD_MAX && m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01, b);
        }
    }
    {   // 165 Hz with virtual ticks (nvn_mtl.m link_range): cheap frames show on the refreshes nearest their slots, 12.1 / 18.2 ms at hold 1, 30.3 / 36.4 at 2, 48.5 / 54.5 at 3
        for (int sl = 1; sl >= 0; sl--) {
            nvn_fstep s = {.k = 3, .step = 3, .kmin = 1, .hold = FSTEP_HOLD0, .shown_slack = sl ? 60.0 / 165 : 0};
            for (int i = 0; i < 360; i++) {
                double ms = s.k == 3 ? (i % 4 ? 48.485 : 54.545) : s.k == 2 ? (i % 2 ? 30.303 : 36.364) : (i % 4 ? 18.182 : 12.121);
                nvn_fstep_next(&s, ms * 60 / 1000, 0.6, 1, 3, 0, 0);
            }
            snprintf(b, sizeof b, sl ? "165 Hz, cheap frames at hold 3, one refresh of slack: trials back to 2 and 1 (k %d, downs %llu)"
                                     : "  without the slack the 54.5 ms frames count as late: hold 3 (20 fps) for good (k %d, downs %llu)", s.k, (unsigned long long)s.downs);
            check(sl ? s.k == 1 && s.downs == 2 : s.k == 3 && s.downs == 0, b);
        }
        sim m = {0}; m.s.shown_slack = 60.0 / 165; run(&m, 60, 0.5, 1, 3, 0); run(&m, 300, 1.32, 1, 3, 0);
        check(m.s.k == 2, "  the slack does not hide work: 22 ms frames still step to hold 2");
    }
    {   // A controller that raises the clock slowly (the Mac): the probe's frames at hold 1 start at 1.5 vsyncs and get 0.6% cheaper each frame, so they fit only after about 52 frames.
        // Without the ramp rule the probe fails after its 30 grace frames and 3 late ones; with it (nvn_fstep.ramp) the grace is renewed while the frames keep getting cheaper and the probe holds
        for (int ramp = 0; ramp <= 1; ramp++) {
            sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 300, 1.3, 1, 3, 0); m.slow = 1; m.s.ramp = ramp;
            int at1 = 0, first_len = -1;
            for (int i = 0; i < 400; i++) {
                double w = m.s.k == 1 ? fmax(0.6, 1.5 * pow(0.994, at1)) : 1.2;
                run(&m, 1, w, 1, 3, 0);
                if (m.s.k == 1) at1++; else if (at1 && first_len < 0) first_len = at1;
            }
            if (!ramp) {
                snprintf(b, sizeof b, "slowed, the clock rises slowly: without the ramp rule the probe fails after grace + 3 frames (%d frames at hold 1, failed %llu)", first_len, (unsigned long long)m.s.failed);
                check(first_len == FSTEP_GRACE + 3 && m.s.failed >= 1, b);
            } else {
                snprintf(b, sizeof b, "  with it the grace is renewed twice and the probe holds (k %d, probes %llu, failed %llu, grace frames %d)", m.s.k, (unsigned long long)m.s.probes, (unsigned long long)m.s.failed, m.s.ptotal);
                check(m.s.k == 1 && m.s.probes == 1 && m.s.failed == 0 && m.s.probe == 2 && m.s.trial == 0 && m.s.ptotal == 3 * FSTEP_GRACE && first_len < 0, b);
                snprintf(b, sizeof b, "  its late frames are paid back: game time %.0f against real time %.2f (debt %.2f)", m.game, m.real, m.s.debt);
                check(m.real - m.game - m.s.debt > -1.01 && m.real - m.game - m.s.debt < 1.01 && m.s.dropped == 0, b);
            }
        }
    }
    {   // The ramp rule with a cost that does not fall (1.5 flat), one that falls and then stops short of the hold (1.6 down to 1.3), and one that keeps falling but never reaches it (3.0 at 0.5% a frame):
        // the probe lasts grace + 3, two windows + 3, and FSTEP_PROBE_MAX + 3 frames
        static const char *const what[] = {"ramp rule, the cost does not fall: the probe lasts its grace + 3 late frames as before (%d frames at hold 1)",
                                           "  the cost falls, then holds at 1.3: one more window, then the probe fails (%d frames at hold 1)",
                                           "  the cost keeps falling without reaching the hold: the grace ends at FSTEP_PROBE_MAX (%d frames at hold 1, failed %llu)"};
        static const int want[] = {FSTEP_GRACE + 3, 2 * FSTEP_GRACE + 3, FSTEP_PROBE_MAX + 3};
        for (int c = 0; c < 3; c++) {
            sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 300, 1.3, 1, 3, 0); m.slow = 1; m.s.ramp = 1;
            int at1 = 0, first_len = -1;
            for (int i = 0; i < 600 && first_len < 0; i++) {
                double w = m.s.k != 1 ? 1.2 : c == 0 ? 1.5 : c == 1 ? fmax(1.3, 1.6 * pow(0.99, at1)) : 3.0 * pow(0.995, at1);
                run(&m, 1, w, 1, 3, 0);
                if (m.s.k == 1) at1++; else if (at1 && first_len < 0) first_len = at1;
            }
            snprintf(b, sizeof b, what[c], first_len, (unsigned long long)m.s.failed);
            check(first_len == want[c] && m.s.k == 2 && m.s.failed == 1, b);
        }
    }
    {   // A drain of standing frames (nvn_fstep_drain_cut), in ms against a 16.7 ms hold
        uint64_t pw = 20; check(nvn_fstep_drain_cut(33, 17, 16, 0, &pw) == 17 && pw == 4, "a drain of one tick: the frame shows its hold, the pacing wait loses the tick");
        pw = 10; check(nvn_fstep_drain_cut(17, 17, 6, 0, &pw) == 17 && pw == 10, "a drain inside the hold is pacing: nothing cut");
        pw = 10; check(nvn_fstep_drain_cut(30, 17, 6, 0, &pw) == 24 && pw == 4, "a late frame keeps its lateness beyond the drain");
        pw = 12; check(nvn_fstep_drain_cut(34, 33, 5, 0, &pw) == 33 && pw == 11, "only the part past the hold is cut (hold 2)");
        pw = 2; check(nvn_fstep_drain_cut(33, 17, 0, 16, &pw) == 17 && pw == 2, "a drain in a later acquire of the previous frame: the time, not the pacing wait");
        pw = 3; check(nvn_fstep_drain_cut(40, 17, 9, 0, &pw) == 37 && pw == 0, "a drain counted no larger than the pacing wait it was part of");
        pw = 0; check(nvn_fstep_drain_cut(0, 17, 0, 5, &pw) == 0, "the first frame (no previous start): nothing to cut");
    }
    {   // Idle-GPU late frames (#1942): a warm-start progress screen (GPU 0.02 vsyncs) with 10 late frames does not step up, while FSTEP_RUN (30) late frames in a row still step up
        sim m = {0}; run(&m, 60, 0.5, 1, 3, 0);
        for (int i = 0; i < 10; i++) { m.s.gpu_on = 1; m.s.gpu = 0.02; run(&m, 1, 2.5, 1, 3, 0); }
        check(m.s.k == 1 && m.s.ups == 0, "idle GPU (0.02 vsyncs): 10 late frames on a progress screen keep hold 1");
        for (int i = 0; i < FSTEP_RUN; i++) { m.s.gpu_on = 1; m.s.gpu = 0.02; run(&m, 1, 2.5, 1, 3, 0); }
        check(m.s.k > 1 && m.s.ups == 1 && m.s.up_idle == 1, "idle GPU: FSTEP_RUN late frames in a row still step up (CPU-heavy scene)");
    }
    {   // Unpaced hold probe (#1942): a game that waits outside acquire shows cost == shown == hold at hold 3 while GPU fits k - 1 (0.75 vsyncs); probe brings it back to hold 1
        sim m = {0}; run(&m, 60, 0.5, 1, 3, 0);
        for (int i = 0; i < 10; i++) { m.s.gpu_on = 1; m.s.gpu = 2.5; run(&m, 1, 2.5, 1, 3, 0); }
        int at3 = m.s.k == 3;
        for (int i = 0; i < 300; i++) {
            double k = m.s.k; double w = k == 1 ? 0.75 : k;   // at hold 3, game's own wait makes cost == shown == 3, GPU 0.75
            m.s.gpu_on = 1; m.s.gpu = 0.75; run(&m, 1, w, 1, 3, 0);
        }
        check(at3 && m.s.k == 1 && m.s.probes >= 1 && m.s.failed == 0, "unpaced hold at hold 3 with GPU 0.75: unpaced probe returns to hold 1");
    }
    // OoT at 120 Hz: a short-lived return to 60 failed at present 1224. GPU p50 15.3 ms, p95 16.6 ms: every tenth sample here misses
    // the 15.83 ms fit margin. Neither the full 25 ms hold nor 18–19 ms excluding the acquire wait fits 60 without trying it.
    for (int c = 0; c < 3; c++) {
        sim m = {0}; nvn_fgpu g = {0};
        m.s.t120 = m.s.allow_odd_hold = 1;
        for (int i = 0; i < 60; i++) gpu_frame_at(&m, &g, 1.83, 2, 2, 6);
        m.s.cref = 0.77; m.s.probe = 2; m.s.hold = FSTEP_HOLD_MAX;   // 4 s in ticks, doubled to 8 s when this run fails
        for (int i = 0; i < 3; i++) {
            m.s.screen = 2; m.s.gpu_on = 1; m.s.gpu = 1.97;
            gpu_frame_at(&m, &g, m.s.gpu, 2.27, 2, 6);
        }
        int at3 = m.s.k == 3 && m.s.failed == 1, first = 0;
        for (int i = 1; i <= 1200; i++) {
            m.s.screen = c == 2 ? 0 : 1; m.s.gpu_on = 1; m.s.gpu = i % 10 ? 1.83 : 1.99;
            double cost = c && m.s.k == 3 ? 2.27 : m.s.k;
            gpu_frame_at(&m, &g, m.s.gpu, cost, 2, 6);
            if (!first && m.s.k == 2) first = i;
        }
        const char *path[] = {"unpaced", "paced", "paced without screen times"};
        snprintf(b, sizeof b, "%s 40 fps, GPU 15.3–16.6 ms: one probe back to 60 after the 8 s hold-off (frame %d)", path[c], first);
        check(at3 && first == 320 && m.s.probes == 1 && m.s.uprobe == 1 && m.s.probe == 2 && m.s.k == 2, b);
    }
    for (int c = 0; c < 5; c++) {
        nvn_fstep s = {.k = 3, .step = 3, .kmin = 2, .t120 = 1, .allow_odd_hold = 1}; nvn_fgpu g = {0};
        for (int i = 1; i <= 300; i++) {
            double gpu = c == 0 && (i & 1) ? 2.1 : c == 2 ? 0 : 1.83;
            int slow = nvn_fstep_gpu_slowed(&g, gpu, &s, 2);
            s.gpu_on = gpu > 0; s.gpu = gpu; s.settle = c >= 3 && i % FSTEP_RUN == 0;
            nvn_fstep_next(&s, 3, c == 4 ? 3 : 2.27, 2, 6, 0, c == 1 ? FSTEP_SLOW_NONE : slow);
        }
        const char *why[] = {"over-budget GPU mean", "thermal gate", "no GPU samples", "stalls", "unpaced stalls"};
        snprintf(b, sizeof b, "  %s: no speculative probe at 40 fps", why[c]);
        check(s.k == 3 && !s.probes, b);
    }
    {   // CPU really needs 19 ms even after the probe's grace: it returns to 40 and backs off to a probe a minute.
        sim m = {0}; nvn_fgpu g = {0};
        m.s.t120 = m.s.allow_odd_hold = 1;
        for (int i = 0; i < 6000; i++) {
            m.s.gpu_on = 1; m.s.gpu = 1.83;
            gpu_frame_at(&m, &g, m.s.gpu, 2.27, 2, 6);
        }
        check(m.s.k == 3 && m.s.failed >= 5 && m.s.uhold == 2 * FSTEP_UHOLD_MAX && !g.ratio_n[2][3],
              "  CPU-bound at 40 fps despite GPU fit: failed probes back off to 60 s without learning a GPU ratio");
    }
    {   // Unpaced hold probe on a genuinely CPU-bound game (CPU needs hold 2 even when probed): uhold backs off up to FSTEP_UHOLD_MAX (60 s)
        sim m = {0}; run(&m, 60, 0.5, 1, 3, 0);
        for (int i = 0; i < 10; i++) { m.s.gpu_on = 1; m.s.gpu = 0.5; run(&m, 1, 1.8, 1, 3, 0); }
        int at2 = m.s.k == 2;
        for (int i = 0; i < 6000; i++) {
            double w = m.s.k == 1 ? 1.8 : 2.0;   // CPU really needs 1.8 vsyncs, GPU is only 0.5
            m.s.gpu_on = 1; m.s.gpu = 0.5; run(&m, 1, w, 1, 3, 0);
        }
        check(at2 && m.s.k == 2 && m.s.failed >= 2 && m.s.uhold > FSTEP_HOLD_MAX, "unpaced probe when CPU really needs hold 2: uhold doubles past 8 s toward 60 s");
    }
    {   // Late frames at a 30 fps cap's hold 2 (kmin == kmax == 2): 3 late frames set fine (60 Hz link at next vsync); 8 s on time clears it; fixed step or cap rise clears it
        sim m = {0}; run(&m, 60, 1.5, 2, 2, 0);
        check(m.s.k == 2 && !m.s.fine && m.s.fines == 0, "30 fps cap on time: fine stays off");
        for (int i = 0; i < 3; i++) { m.s.gpu_on = 1; m.s.gpu = 2.0; run(&m, 1, 2.2, 2, 2, 0); }
        check(m.s.k == 2 && m.s.fine == 1 && m.s.fines == 1, "30 fps cap, 3 late frames at hold 2: fine turns on");
        // An idle-GPU late frame does not reset fine_ok; 8 s (480 vsyncs = 240 frames at hold 2) on time ends fine
        for (int i = 0; i < 250; i++) { m.s.gpu_on = 1; m.s.gpu = 1.5; run(&m, 1, 1.5, 2, 2, 0); }
        check(m.s.fine == 0 && m.s.fines == 1, "30 fps cap, 8 s with no late frame: fine turns off");
        // Re-enter fine, then fixed step clears it
        for (int i = 0; i < 3; i++) { m.s.gpu_on = 1; m.s.gpu = 2.0; run(&m, 1, 2.2, 2, 2, 0); }
        int was_fine = m.s.fine == 1 && m.s.fines == 2;
        run(&m, 1, 1.5, 2, 2, 2);
        check(was_fine && m.s.fine == 0, "30 fps cap: a game-fixed step clears fine");
        // Re-enter fine, then raising the cap (kmax > k) clears it
        for (int i = 0; i < 3; i++) { m.s.gpu_on = 1; m.s.gpu = 2.0; run(&m, 1, 2.2, 2, 2, 0); }
        int was_fine2 = m.s.fine == 1;
        run(&m, 1, 1.5, 1, 3, 0);
        check(was_fine2 && m.s.fine == 0, "30 fps cap: raising the cap clears fine");
    }
    {   // Stalls (FSTEP_STALL) and host-named pauses / window changes (settle):
        // A pause followed by severe cold-GPU / link-recovery frames (which cross over_sum - omax > 3.0 on main) keeps hold 1
        sim m = {0}; run(&m, 600, 0.9, 1, 3, 0); uint64_t late0 = m.s.late;
        run(&m, 1, 114, 1, 3, 0); run(&m, 1, 3.0, 1, 3, 0); run(&m, 1, 2.5, 1, 3, 0); run(&m, 1, 2.0, 1, 3, 0); run(&m, 60, 0.9, 1, 3, 0);
        snprintf(b, sizeof b, "stall: a pause and severe late frames keep hold 1 (k %d, ups %llu, stalls %llu)", m.s.k, (unsigned long long)m.s.ups, (unsigned long long)m.s.stalls);
        check(m.s.k == 1 && m.s.ups == 0 && m.s.stalls == 1 && m.s.late == late0 + 3, b);
        check(m.s.crun < 0.95, "  the stall's time stays out of the cost that held hold 1");
        // Fullscreen switch: two display-link stalls (10 and 17 vsyncs) with late frames around them keep hold 1
        run(&m, 2, 1.3, 1, 3, 0); run(&m, 1, 10, 1, 3, 0); run(&m, 3, 1.4, 1, 3, 0); run(&m, 1, 17, 1, 3, 0); run(&m, 6, 1.3, 1, 3, 0); run(&m, 120, 0.9, 1, 3, 0);
        check(m.s.k == 1 && m.s.ups == 0 && m.s.stalls == 3, "  a fullscreen switch (two stalls, late frames around them) keeps hold 1");
        // A scene that really is heavier after a stall steps up once stall grace is over
        sim h = {0}; run(&h, 600, 0.9, 1, 3, 0); run(&h, 1, 114, 1, 3, 0);
        int n = 0; while (h.s.k == 1 && n < 600) { run(&h, 1, 1.32, 1, 3, 0); n++; }
        snprintf(b, sizeof b, "  22 ms frames after a stall step up once its grace is over (%d frames)", n);
        check(h.s.k == 2 && n == FSTEP_GRACE + 3, b);
        // Long frames below FSTEP_STALL still step up as before
        sim l = {0}; run(&l, 600, 0.9, 1, 3, 0); run(&l, 3, 5.0, 1, 3, 0);
        check(l.s.k == 3 && l.s.ups == 1 && l.s.stalls == 0, "  three 83 ms frames in a row are not stalls: they step up as before");
        // 120 fps (per_vsync = 2, no_payback = 1): same 133 ms real-time threshold
        sim f = {0}; f.s.per_vsync = 2; f.s.no_payback = 1; run(&f, 240, 0.7, 1, 2, 0); run(&f, 3, 10, 1, 2, 0);
        check(f.s.k == 2 && f.s.stalls == 0, "  120 fps: 83 ms frames are not stalls");
        sim g = {0}; g.s.per_vsync = 2; g.s.no_payback = 1; run(&g, 240, 0.7, 1, 2, 0); run(&g, 1, 200, 1, 2, 0); run(&g, 3, 1.5, 1, 2, 0); run(&g, 60, 0.7, 1, 2, 0);
        check(g.s.k == 1 && g.s.ups == 0 && g.s.stalls == 1, "  120 fps: a pause and three late frames keep 120");
        // Host-named pause (settle): not paid back; unnamed stall still pays back FSTEP_DEBT_MAX (15)
        sim p = {0}; run(&p, 600, 0.9, 1, 3, 0); uint64_t paid0 = p.s.paid;
        p.s.settle = 1; run(&p, 1, 114, 1, 3, 0); run(&p, 60, 0.9, 1, 3, 0);
        snprintf(b, sizeof b, "  a host-named pause is not paid back (paid %llu, debt %.2f)", (unsigned long long)(p.s.paid - paid0), p.s.debt);
        check(p.s.paid == paid0 && p.s.debt < 1 && p.s.k == 1 && p.s.settle == 0, b);
        // Named pause on a frame already stepping 2 to pay back prior jitter: accounts for that step without double-paying
        sim pb = {0}; run(&pb, 60, 0.9, 1, 3, 0); run(&pb, 1, 2.2, 1, 3, 0); uint64_t paid_b = pb.s.paid;
        pb.s.settle = 1; run(&pb, 1, 114, 1, 3, 0); run(&pb, 30, 0.9, 1, 3, 0);
        check(pb.s.paid == paid_b && pb.s.debt < 1, "  named pause on a payback frame drops only the pause, no double-pay");
        sim q = {0}; run(&q, 600, 0.9, 1, 3, 0); paid0 = q.s.paid; run(&q, 1, 114, 1, 3, 0); run(&q, 60, 0.9, 1, 3, 0);
        check(q.s.paid - paid0 == 15, "  an unnamed stall pays back 15 vsyncs as before");
        // Named window change: mildly late animation frames keep hold 1; unnamed they step up
        sim w = {0}; run(&w, 600, 0.9, 1, 3, 0);
        w.s.settle = 1; run(&w, 20, 1.34, 1, 3, 0); w.s.settle = 1; run(&w, 20, 1.34, 1, 3, 0); run(&w, 120, 0.9, 1, 3, 0);
        check(w.s.k == 1 && w.s.ups == 0, "  a host-named window change: 40 mildly late frames keep hold 1");
        sim x = {0}; run(&x, 600, 0.9, 1, 3, 0); run(&x, 20, 1.34, 1, 3, 0);
        check(x.s.k == 2 && x.s.ups == 1, "  the same frames with no window change step up as before");
        // 30 fps cap (fine mode): a pause + 3 late frames do not turn fine on; a 10 s pause while fine is on does not clear fine
        sim fn = {0}; run(&fn, 60, 1.5, 2, 2, 0);
        fn.s.settle = 1; run(&fn, 1, 114, 2, 2, 0); run(&fn, 3, 2.5, 2, 2, 0); run(&fn, 60, 1.5, 2, 2, 0);
        check(fn.s.fine == 0 && fn.s.fines == 0, "  30 fps cap: pause + 3 late frames do not flip fine on");
        for (int i = 0; i < 3; i++) { fn.s.gpu_on = 1; fn.s.gpu = 2.0; run(&fn, 1, 2.2, 2, 2, 0); }
        int fine_on = fn.s.fine == 1;
        fn.s.settle = 1; run(&fn, 1, 600, 2, 2, 0); run(&fn, 5, 1.5, 2, 2, 0);
        check(fine_on && fn.s.fine == 1, "  30 fps cap: a 10 s pause does not clear fine early");
        // Pause duration does not inflate run / tsince, and a stall during a trial does not let late frames pass the trial
        sim ti = {0}; run(&ti, 5, 0.9, 1, 3, 0); ti.s.settle = 1; run(&ti, 1, 600, 1, 3, 0);
        check(ti.s.run < 20 && ti.s.cref == 0, "  a 10 s pause does not inflate run into an 8 s proven hold");
        sim tr = {0}; run(&tr, 60, 0.5, 1, 3, 0); run(&tr, 300, 1.3, 1, 3, 0); run(&tr, FSTEP_RUN, 0.6, 1, 3, 0);
        int in_trial = tr.s.k == 1 && tr.s.trial == FSTEP_RUN;
        tr.s.settle = 1; run(&tr, 1, 600, 1, 3, 0); run(&tr, FSTEP_GRACE, 1.5, 1, 3, 0);
        check(in_trial && tr.s.trial == FSTEP_RUN && !tr.s.tpend, "  a stall during a trial pauses trial countdown across stall grace");
        // Idle-GPU late frames during stall grace do not accumulate ilate_run
        sim ig = {0}; run(&ig, 60, 0.5, 1, 3, 0); ig.s.settle = 1; run(&ig, 1, 114, 1, 3, 0);
        for (int i = 0; i < FSTEP_GRACE; i++) { ig.s.gpu_on = 1; ig.s.gpu = 0.02; run(&ig, 1, 2.5, 1, 3, 0); }
        check(ig.s.k == 1 && ig.s.ilate_run == 0, "  idle-GPU late frames during stall grace do not advance ilate_run");
        // Early returns (!s->k, fixed > 0) clear settle so it does not leak onto a later frame
        sim er = {0}; er.s.settle = 1; nvn_fstep_next(&er.s, 0, 0, 1, 3, 0, 0);
        int clr1 = er.s.settle == 0;
        er.s.settle = 1; nvn_fstep_next(&er.s, 1, 0.5, 1, 3, 2, 0);
        int clr2 = er.s.settle == 0;
        nvn_fstep_next(&er.s, 1, 0.5, 1, 3, 0, 0);
        check(clr1 && clr2 && er.s.stalls == 0, "  settle is cleared on first-frame and fixed-step early returns");
    }
    {   // Ticks of 1/120 s (nvn_fstep.t120: a page whose unit at +0x38 is 120, a FRAME_STEP_120 stub): 2 / 3 / 4 ticks are 60 / 40 / 30 fps
        _Alignas(8) uint8_t page[64] = {0}; nvn_fstep_target_put(page, 60);
        check(!nvn_fstep_t120(page) && !nvn_fstep_t120(NULL), "a page in vsyncs (+0x38 0) is not in 1/120 s ticks");
        uint32_t unit = 120; memcpy(page + FSTEP_UNIT_OFF, &unit, 4);
        check(nvn_fstep_t120(page), "  a page whose unit is 120 counts in ticks of 1/120 s");
        check(nvn_fstep_cap(40, 0, 0) == 40 && nvn_fstep_cap(40, 30, 0) == 30 && nvn_fstep_cap(40, 0, 1) == 30 && nvn_fstep_cap(40, 60, 0) == 60,
              "  cap at 40: 40 normally, 30 for a 30 fps movie or thermal cap, 60 for a 60 fps movie");
        check(nvn_fstep_cap(0, 0, 0) == 0 && nvn_fstep_cap(30, 60, 0) == 60 && nvn_fstep_cap(30, 60, 1) == 30,
              "  cap at 0 / 30: target 0 stays off; 60 fps movie overrides 30 unless thermally capped");
    }
    {   // 40 fps: kmin 3, kmax 4 (hle_nvn.c fstep_tick). Frames that fit hold 3 ticks (25 ms) and step 3: game time = real time
        sim m = {0}; m.s.t120 = 1; m.s.per_vsync = 2;
        run(&m, 600, 2.0, 3, 4, 0);
        snprintf(b, sizeof b, "40 fps: 16.7 ms frames hold 3 ticks and step 3, game time %.0f = real time %.0f ticks (k %d, ups %llu)", m.game, m.real, m.s.k, (unsigned long long)m.s.ups);
        check(m.s.k == 3 && m.next == 3 && m.s.ups == 0 && m.s.paid == 0 && m.game == m.real, b);
        int seen[8] = {0}; double real0 = m.real, game0 = m.game;
        for (int i = 0; i < 600; i++) { run(&m, 1, 3.6, 3, 4, 0); seen[m.s.k]++; }   // 30 ms frames: 40 does not hold
        snprintf(b, sizeof b, "  30 ms frames: back to 30 (4 ticks) once the rate falls short over the window, never 5 or 6 (k %d: 3 %d / 4 %d / 5 %d / 6 %d frames)", m.s.k, seen[3], seen[4], seen[5], seen[6]);
        check(m.s.k == 4 && !seen[5] && !seen[6] && seen[3] == 11 && seen[4] == 589, b);
        snprintf(b, sizeof b, "  game time %.1f against real time %.1f ticks (debt %.2f)", m.game - game0, m.real - real0, m.s.debt);
        check(fabs((m.real - real0) - (m.game - game0) - m.s.debt) < 2.01 && m.s.debt < 2.01, b);
        run(&m, 1200, 2.0, 3, 4, 0);
        snprintf(b, sizeof b, "  frames that fit 3 ticks again: a trial back to 40 holds (k %d, downs %llu)", m.s.k, (unsigned long long)m.s.downs);
        check(m.s.k == 3 && m.s.downs >= 1, b);
        uint64_t paid = m.s.paid; real0 = m.real; game0 = m.game;
        m.real += 12; m.game += m.next; m.next = nvn_fstep_next(&m.s, 12, 12, 3, 4, 0, 0);   // one 100 ms hitch
        run(&m, 60, 2.0, 3, 4, 0);
        snprintf(b, sizeof b, "  a 100 ms hitch: %llu ticks paid back one a frame (steps of 4), hold stays 3; game time %.0f = real time %.0f", (unsigned long long)(m.s.paid - paid), m.game - game0, m.real - real0);
        check(m.s.k == 3 && m.s.paid - paid == 9 && m.game - game0 == m.real - real0, b);
    }
    {   // 60 and 30 in ticks: holds stay whole vsyncs (even ticks), margins and limits stay the same real time as in vsyncs (including idle-GPU, unpaced probes and fine mode)
        sim m = {0}; m.s.t120 = 1; m.s.per_vsync = 2; int odd = 0;
        for (int i = 0; i < 600; i++) { run(&m, 1, i < 120 ? 1.0 : 2.6, 2, 6, 0); odd += m.s.k % 2; }   // 21.7 ms frames at a 60 cap
        snprintf(b, sizeof b, "ticks at 60: 21.7 ms frames step to 4 ticks (30 fps), not 3 (k %d, odd holds %d)", m.s.k, odd);
        check(m.s.k == 4 && !odd, b);
        for (int i = 0; i < 300; i++) { run(&m, 1, 4.6, 2, 6, 0); odd += m.s.k % 2; }
        snprintf(b, sizeof b, "  38 ms frames: 6 ticks (20 fps), not 5 (k %d, odd holds %d)", m.s.k, odd);
        check(m.s.k == 6 && !odd, b);
        for (int i = 0; i < 2400; i++) { run(&m, 1, 1.0, 2, 6, 0); odd += m.s.k % 2; }
        snprintf(b, sizeof b, "  cheap frames again: trials back down by whole vsyncs to 2 ticks (k %d, odd holds %d)", m.s.k, odd);
        check(m.s.k == 2 && !odd, b);
        sim s = {0}; s.s.t120 = 1; s.s.per_vsync = 2; run(&s, 60, 1.0, 2, 6, 0);
        s.real += 60; s.game += s.next; s.next = nvn_fstep_next(&s.s, 60, 60, 2, 6, 0, 0);   // a 0.5 s stall (not settle: debt capped at 30 ticks = 0.25 s)
        run(&s, 60, 1.0, 2, 6, 0);
        snprintf(b, sizeof b, "  0.5 s stall: 30 ticks (0.25 s) paid back, %.0f dropped, as 15 / 14 vsyncs in vsyncs (paid %llu)", s.s.dropped, (unsigned long long)s.s.paid);
        check(s.s.dropped == 28 && s.s.paid == 30 && s.real - s.game == 28 && s.s.k == 2, b);
        sim t = {0}; t.s.t120 = 1; t.s.per_vsync = 2; run(&t, 600, 1.0, 2, 6, 0);
        run(&t, 20, 2.15, 2, 6, 0);   // 17.9 ms: late by 0.15 ticks, within the 0.2-tick (1.7 ms) margin of a vsync
        check(t.s.k == 2 && t.s.ups == 0, "  17.9 ms frames at 60 are on time: the late margin is 1.7 ms, as in vsyncs");
        // Idle GPU scaled to ticks: 0.08 ticks (0.67 ms < 0.1 ticks = 0.83 ms) counts as idle and does not step up in 10 frames
        sim ig = {0}; ig.s.t120 = 1; run(&ig, 60, 1.0, 2, 6, 0);
        for (int i = 0; i < 10; i++) { ig.s.gpu_on = 1; ig.s.gpu = 0.08; run(&ig, 1, 5.0, 2, 6, 0); }
        check(ig.s.k == 2 && ig.s.ups == 0, "  idle GPU in ticks (0.08 ticks < 0.1): 10 late frames keep hold 2");
        // Unpaced hold probe in ticks: at hold 4 (kmin 2, q 2), GPU 1.5 ticks (< 0.95 * 2) triggers probe back to hold 2
        sim up = {0}; up.s.t120 = 1; run(&up, 60, 1.0, 2, 6, 0);
        for (int i = 0; i < 12; i++) { up.s.gpu_on = 1; up.s.gpu = 3.5; run(&up, 1, 3.5, 2, 6, 0); }
        int at4 = up.s.k == 4;
        for (int i = 0; i < 300; i++) {
            double k = up.s.k, w = k == 2 ? 1.5 : k;
            up.s.gpu_on = 1; up.s.gpu = 1.5; run(&up, 1, w, 2, 6, 0);
        }
        check(at4 && up.s.k == 2 && up.s.probes >= 1 && up.s.failed == 0, "  unpaced hold at 4 ticks with GPU 1.5 ticks: probe returns to 2 ticks");
        // 30 fps cap in ticks (kmin 4, kmax 4): 3 late frames turn fine on; 8 s (960 ticks = 240 frames) on time clears it
        sim fn = {0}; fn.s.t120 = 1; run(&fn, 60, 3.0, 4, 4, 0);
        for (int i = 0; i < 3; i++) { fn.s.gpu_on = 1; fn.s.gpu = 4.0; run(&fn, 1, 4.4, 4, 4, 0); }
        int fine_on = fn.s.fine == 1 && fn.s.fines == 1;
        for (int i = 0; i < 250; i++) { fn.s.gpu_on = 1; fn.s.gpu = 3.0; run(&fn, 1, 3.0, 4, 4, 0); }
        check(fine_on && fn.s.fine == 0, "  30 fps cap in ticks (hold 4): 3 late frames set fine, 8 s on time clears it");
    }
    {   // Movie / thermal cap transitions in ticks: 40 → 30 (movie) → 40 (cap_probe), 40 → 60 (60 fps movie) → 40
        sim m = {0}; m.s.t120 = 1; m.s.per_vsync = 2;
        run(&m, 300, 1.5, 3, 4, 0); int k40 = m.s.k;
        run(&m, 1, 1.5, 4, 4, 0); int k30 = m.s.k;
        run(&m, 300, 1.5, 4, 4, 0);
        run(&m, 1, 1.5, 3, 4, 0); int k40b = m.s.k, probe = m.s.probe;
        run(&m, 300, 1.5, 3, 4, 0);
        run(&m, 1, 1.5, 2, 6, 0); int k60 = m.s.k;
        run(&m, 300, 1.5, 2, 6, 0);
        run(&m, 1, 1.5, 3, 4, 0); int k40c = m.s.k;
        snprintf(b, sizeof b, "cap transitions in ticks (40 → 30 → 40 → 60 → 40): holds %d → %d → %d (probe %d) → %d → %d", k40, k30, k40b, probe, k60, k40c);
        check(k40 == 3 && k30 == 4 && k40b == 3 && probe == 1 && k60 == 2 && k40c == 3 && m.s.ups == 0, b);
    }
    {   // The GPU reference keeps a slot for each kmin up to 4 ticks (30 fps in ticks), and its ratios one for each hold up to 6 ticks (20 fps); a hold compares against kmin
        nvn_fgpu g = {0}; nvn_fstep at = {0}; at.t120 = 1; at.k = 4;
        for (int i = 0; i < 40; i++) nvn_fstep_gpu_slowed(&g, 1.0, &at, 4);
        check(g.ref_at[4] > 0.99 && g.ref_at[4] < 1.01, "GPU reference at kmin 4 ticks is kept (30 fps in ticks)");
        nvn_fgpu h = {0}; nvn_fstep s = {0}; s.t120 = 1; s.k = 2;
        for (int i = 0; i < 40; i++) nvn_fstep_gpu_slowed(&h, 1.0, &s, 2);
        s.k = 4; int sl = 0; for (int i = 0; i < 40; i++) sl = nvn_fstep_gpu_slowed(&h, 2.2, &s, 2);
        check(sl, "  60 in ticks, hold 4: a GPU 2.2× its hold-2 time that does not fit 2 ticks counts as slowed");
        nvn_fgpu r = {0}; nvn_fstep p = {0}; p.t120 = 1;
        for (int n = 0; n < 2; n++) {
            p.k = 6; p.probe = 0; for (int i = 0; i < 40; i++) nvn_fstep_gpu_slowed(&r, 4.4, &p, 2);
            p.k = 2; p.probe = 1; p.grace = FSTEP_GRACE / 2; for (int i = 0; i < 10; i++) nvn_fstep_gpu_slowed(&r, 2.2, &p, 2);
            p.k = 6; p.probe = 0; for (int i = 0; i < 40; i++) nvn_fstep_gpu_slowed(&r, 4.4, &p, 2);
        }
        snprintf(b, sizeof b, "  two failed probes from 6 ticks give the hold-6 ratio %.2f (%d probes) and it decides (%.2f)", r.ratio_at[2][6], r.ratio_n[2][6], nvn_fgpu_ratio(&r));
        check(r.ratio_n[2][6] >= FSTEP_GPU_FAILS && r.ratio_at[2][6] > 1.9 && r.ratio_at[2][6] < 2.1 && nvn_fgpu_ratio(&r) > 1.9, b);
    }
    {   // Issue #3083 (120 fps constant-occupancy DVFS trap): GPU 0.83 at hold 1, a transient load where hold 1 costs 1.25 and macOS pins hold 2 near 78% busy (1.55 ticks)
        // during AND after the load. Two GPU-failed probes during the load learn ratio_at[1][2] ≈ 1.24; bounded suppression re-probes once the load ends, returns to hold 1,
        // and clears the contradicted ratio after 8 s so a second brief hitch recovers promptly instead of waiting 16 s
        sim m = {0}; m.s.per_vsync = 2; m.s.no_payback = 1; nvn_fgpu g = {0};
        int at1_after = 0, trap_frames = 0, seen_ratio = 0, cleared_ratio = 0, at2_second = 0;
        for (int i = 0; i < 9000; i++) {
            int k = m.s.k ? m.s.k : 1;
            double gt = i < 600 ? 0.83 : i < 1500 ? (k == 1 ? 1.25 : 1.55) : i >= 6000 && i < 6005 ? 1.6 : (k == 1 ? 0.83 : 1.55);
            if (g.ratio_n[1][2] >= FSTEP_GPU_FAILS) seen_ratio = 1;
            if (seen_ratio && i >= 1500 && i < 6000 && g.ratio_n[1][2] == 0) cleared_ratio = 1;
            if (i >= 1500 && i < 6000) { at1_after += k == 1; if (k > 1 && !at1_after) trap_frames++; }
            if (i >= 6005) at2_second += k > 1;
            gpu_frame_at(&m, &g, gt, gt, 1, 2);
        }
        snprintf(b, sizeof b, "120 fps constant-occupancy DVFS (issue #3083): breaks load trap in %d frames, %d/4500 at 120, stale ratio cleared (%d), 2nd hitch %d frames at hold 2",
                 trap_frames, at1_after, cleared_ratio, at2_second);
        check(seen_ratio && cleared_ratio && m.s.k == 1 && at1_after >= 3200 && at2_second <= 200, b);
    }
    {   // Issue #3083 (60 fps constant-occupancy DVFS trap, both vsyncs and t120 ticks): heavy 1.20 → light 0.80 with hold 2 pinned at 1.55 (or 2.40 → 1.60 / 3.10 in ticks)
        for (int t120 = 0; t120 <= 1; t120++) {
            sim m = {0}; m.s.t120 = t120; m.s.per_vsync = t120 ? 2 : 1; nvn_fgpu g = {0};
            const int u = t120 ? 2 : 1, kmin = u, kmax = 3 * u;
            int at_kmin = 0, seen_ratio = 0, cleared = 0;
            for (int i = 0; i < 6600; i++) {
                int k = m.s.k ? m.s.k : kmin;
                double gt = i < 600 ? 0.80 * u : i < 1600 ? (k == kmin ? 1.20 : 1.55) * u : (k == kmin ? 0.80 : 1.55) * u;
                if (g.ratio_n[kmin][2 * u] >= FSTEP_GPU_FAILS) seen_ratio = 1;
                if (seen_ratio && i >= 1600 && g.ratio_n[kmin][2 * u] == 0) cleared = 1;
                if (i >= 1600) at_kmin += k == kmin;
                gpu_frame_at(&m, &g, gt, gt, kmin, kmax);
            }
            snprintf(b, sizeof b, "60 fps constant-occupancy DVFS (%s): breaks trap (%d/5000 at hold %d, cleared %d)", t120 ? "t120 ticks" : "vsyncs", at_kmin, kmin, cleared);
            check(seen_ratio && cleared && m.s.k == kmin && at_kmin >= 4000 && fabs(m.real - m.game - m.s.debt) < 2.01, b);
        }
    }
    {   // Issue #3083 (Frnib M5 Max 60 fps in t120 ticks): CPU-failed probes (post GPU 1.30–1.48 <= kmin 2) must not poison ratio_at[2][4]; once the CPU spike ends, hold 2
        // recovers promptly even while hold-4 DVFS pins GPU at 3.0 ticks (> 1.35 * 2)
        sim m = {0}; m.s.t120 = 1; m.s.per_vsync = 2; nvn_fgpu g = {0};
        int at2_after = 0, max_rn = 0; uint64_t f_during = 0;
        for (int i = 0; i < 4200; i++) {
            int k = m.s.k ? m.s.k : 2;
            double gt = i < 600 ? 1.0 : k == 2 ? 1.40 : i < 1200 ? 2.0 : 3.0;
            double w = i >= 600 && i < 1200 ? 2.7 : gt;   // CPU spike for 600 frames while GPU fits hold 2 (1.40 <= 2.0)
            gpu_frame_at(&m, &g, gt, w, 2, 6);
            if (g.ratio_n[2][4] > max_rn) max_rn = g.ratio_n[2][4];
            if (i == 1199) f_during = m.s.failed;
            if (i >= 1200) at2_after += k == 2;
        }
        snprintf(b, sizeof b, "CPU-failed probes (OoT M5 Max, t120): ratio_n stays %d (%llu CPU-failed probes), recovers hold 2 (%d/3000 frames)", max_rn, (unsigned long long)f_during, at2_after);
        check(f_during >= 2 && max_rn == 0 && g.ratio_at[2][4] == 0 && m.s.k == 2 && at2_after >= 2700, b);
    }
    {   // Sustained CPU bottleneck with DVFS-slowed GPU: CPU-failed probes never poison ratio_at and back off via uhold up to FSTEP_UHOLD_MAX (60 s), not every 8 s
        sim m = {0}; m.s.t120 = 1; m.s.per_vsync = 2; nvn_fgpu g = {0};
        uint64_t p = 0; double last = 0, gap = 1e9; int late_probes = 0;
        for (int i = 0; i < 24000; i++) {
            int k = m.s.k ? m.s.k : 2;
            double gt = i < 600 ? 1.0 : k == 2 ? 1.3 : 2.8;
            double w = i < 600 ? 1.0 : fmax(gt, 2.7);   // CPU permanently needs hold 4 while GPU fits hold 2
            gpu_frame_at(&m, &g, gt, w, 2, 6);
            if (m.s.probes != p) { p = m.s.probes; if (m.real >= 12000 * 4) { late_probes++; if (last) gap = fmin(gap, m.real - last); } last = m.real; }
        }
        snprintf(b, sizeof b, "sustained CPU bottleneck with DVFS GPU: ratio_n %d, backs off to %.0f s (%d probes in last half)", g.ratio_n[2][4], gap / 120, late_probes);
        check(m.s.k == 4 && g.ratio_n[2][4] == 0 && late_probes >= 2 && gap >= FSTEP_UHOLD_MAX * 2, b);
    }
    {   // Ratio-suppressed re-probes in a permanently GPU-overloaded scene back off 16 → 32 → 64 → 120 s (FSTEP_RHOLD_MAX)
        sim m = {0}; nvn_fgpu g = {0}; uint64_t p = 0; double last = 0, gap = 1e9; int late_probes = 0;
        for (int i = 0; i < 36000; i++) {
            int k = m.s.k ? m.s.k : 1;
            double gt = i < 600 ? 0.80 : k == 1 ? 1.25 : 1.55;
            gpu_frame_at(&m, &g, gt, gt, 1, 3);
            if (m.s.probes != p) { p = m.s.probes; if (m.real >= 18000 * 2) { late_probes++; if (last) gap = fmin(gap, m.real - last); } last = m.real; }
        }
        snprintf(b, sizeof b, "permanently GPU-overloaded DVFS scene: re-probes back off to %.0f s (%d in last half)", gap / 60, late_probes);
        check(m.s.k == 2 && g.ratio_n[1][2] == FSTEP_GPU_FAILS && late_probes >= 2 && gap >= FSTEP_RHOLD_MAX, b);
    }
    {   // Uncontradicted menu visit (fit trial) preserves ratio_at, and a flapping re-probe (< 8 s at hold 1) preserves ratio_at and doubles rhold
        sim m = {0}; nvn_fgpu g = {0};
        for (int i = 0; i < 1600; i++) { int k = m.s.k ? m.s.k : 1; double gt = i < 600 ? 0.80 : k == 1 ? 1.25 : 1.55; gpu_frame_at(&m, &g, gt, gt, 1, 3); }
        double r0 = g.ratio_at[1][2]; int n0 = g.ratio_n[1][2];
        // Light menu (0.40 -> fit trial to hold 1 for 10 s): does not contradict ratio_at
        for (int i = 0; i < 700; i++) gpu_frame_at(&m, &g, 0.40, 0.40, 1, 3);
        int kept_after_menu = m.s.k == 1 && g.ratio_n[1][2] == n0 && g.ratio_at[1][2] == r0;
        // Return to heavy scene, let a bounded re-probe hold 30 frames then fail after 2 s (< 8 s): ratio_at stays and rhold doubles
        for (int i = 0; i < 30; i++) gpu_frame_at(&m, &g, 1.55, 1.55, 1, 3);   // step back to hold 2
        double rh0 = m.s.rhold; int in_p2 = 0, p2_frames = 0; uint64_t f0 = m.s.failed;
        for (int i = 0; i < 2000 && m.s.failed == f0; i++) {
            int k = m.s.k ? m.s.k : 1;
            if (m.s.probe == 2) { in_p2 = 1; p2_frames++; }
            double gt = k > 1 ? 1.55 : (in_p2 && p2_frames >= 120) ? 1.40 : 0.80;
            gpu_frame_at(&m, &g, gt, gt, 1, 3);
        }
        snprintf(b, sizeof b, "menu visit keeps ratio_at (%d); short held re-probe (< 8 s) keeps ratio_at (%d) and doubles rhold (%.0f → %.0f)",
                 kept_after_menu, g.ratio_n[1][2] == n0, rh0 / 60, m.s.rhold / 60);
        check(kept_after_menu && in_p2 && g.ratio_n[1][2] == n0 && g.ratio_at[1][2] == r0 && m.s.rhold == 2 * rh0, b);
    }
    {   // Snapshot screen-lag epoch boundary (nvn_fstep_screen_verdict): hold change at present P guards pre-step intervals (pn < P) and the straddling interval P − 1 → P (pn == P),
        // and judges the first wholly post-step interval P → P + 1 (pn == P + 1). Also checks startup (P = 1), dropped frames (a < 0), and slow_bits reset/trigger
        nvn_fstep_screen sc = {0};
        nvn_fstep_screen_note_hold(&sc, 1, 1);   // initial hold at present 1: pn = 2 at present 10 is already fresh
        int v_start_ok = nvn_fstep_screen_verdict(&sc, 2, 1.0167, 1.0, 16.67, 0);
        int v_start_late = nvn_fstep_screen_verdict(&sc, 3, 1.0334, 1.0, 16.67, 0);
        int v_start_drop = nvn_fstep_screen_verdict(&sc, 4, -1.0, 1.0, 16.67, 0);
        for (uint64_t i = 0; i < 11; i++) nvn_fstep_screen_verdict(&sc, 5 + i, 1.0167, 1.0, 16.67, 1);   // 11 late starts before step
        nvn_fstep_screen_note_hold(&sc, 2, 100);   // hold changed 1 → 2 at present 100
        int v_pre_late = nvn_fstep_screen_verdict(&sc, 99, 1.0500, 1.0, 16.67, 1);      // pn < P: late pre-step interval guarded; 1st late start after reset does not hit 12
        int v_pre_drop = nvn_fstep_screen_verdict(&sc, 99, -1.0, 1.0, 16.67, 0);        // pn < P: dropped pre-step present guarded
        int v_strad_late = nvn_fstep_screen_verdict(&sc, 100, 1.0500, 1.0, 33.33, 0);   // pn == P: straddling P − 1 → P interval guarded
        int v_strad_drop = nvn_fstep_screen_verdict(&sc, 100, -1.0, 1.0, 33.33, 0);     // pn == P: dropped transition present guarded
        int v_post_ok = nvn_fstep_screen_verdict(&sc, 101, 1.0333, 1.0, 33.33, 0);      // pn == P + 1: first clean post-step interval (on time)
        int v_post_late = nvn_fstep_screen_verdict(&sc, 101, 1.0500, 1.0, 33.33, 0);    // pn == P + 1: first clean post-step interval (late)
        int v_post_drop = nvn_fstep_screen_verdict(&sc, 101, -1.0, 1.0, 33.33, 0);      // pn == P + 1: first clean post-step interval (dropped)
        nvn_fstep_screen_note_hold(&sc, 1, 200);   // reset slow_bits on new hold
        int v_slow11 = 0, v_slow12 = 0;
        for (uint64_t i = 0; i < 12; i++) {
            int v = nvn_fstep_screen_verdict(&sc, 201 + i, 1.0167, 1.0, 16.67, 1);
            if (i == 10) v_slow11 = v;
            if (i == 11) v_slow12 = v;
        }
        check(v_start_ok == 1 && v_start_late == 2 && v_start_drop == 2 && v_pre_late == 1 && v_pre_drop == 1
              && v_strad_late == 1 && v_strad_drop == 1 && v_post_ok == 1 && v_post_late == 2 && v_post_drop == 2
              && v_slow11 == 1 && v_slow12 == 2,
              "snapshot screen epoch: guards pn < P and straddling pn == P, evaluates pn == P + 1, resets/triggers slow_bits");
    }
    {   // End-to-end 8-present snapshot lag pipeline: both 60 Hz vsyncs (1 → 2) and 120 Hz t120 ticks (2 → 4, OoT control route) must not cascade to 3 / 6 on stale pre-step
        // late intervals, while genuine post-step lateness once P + 1 reaches the screen still steps up cleanly
        for (int t120 = 0; t120 <= 1; t120++) {
            nvn_fstep s = {0}; s.t120 = t120; s.per_vsync = t120 ? 2 : 1;
            nvn_fstep_screen sc = {0};
            const int u = t120 ? 2 : 1, kmin = u, kmax = 3 * u;
            const double tick_ms = t120 ? (1000.0 / 120.0) : (1000.0 / 60.0);
            double pres_t[256] = {0}; int hold_at[256] = {0};
            double now_s = 1.0; int max_k_phase1 = 0, step1_p = 0, step2_p = 0;
            for (int p = 1; p <= 120; p++) {
                int k = s.k ? s.k : kmin;
                // Presents 1..20: on time at kmin; 21..60: 28 ms work (late at kmin, fits 2*u -> must step once to 2*u and hold there without cascading to 3*u);
                // 61..120: 46 ms work (genuinely late at 2*u -> must step 2*u → 3*u once post-step intervals reach the screen)
                double work_ms = p <= 20 ? 12.0 : p <= 60 ? 28.0 : 46.0;
                double shown_ms = work_ms > k * tick_ms ? work_ms : k * tick_ms;
                double shown = shown_ms / tick_ms, cost = work_ms / tick_ms;
                if (p > 9) {
                    uint64_t pn = (uint64_t)(p - 8);
                    int ek = hold_at[pn] > hold_at[pn - 1] ? hold_at[pn] : hold_at[pn - 1];
                    double expect_ms = (ek ? ek : kmin) * tick_ms;
                    s.screen = nvn_fstep_screen_verdict(&sc, pn, pres_t[pn], pres_t[pn - 1], expect_ms, shown > k + FSTEP_LATE * u);
                }
                int k0 = s.k;
                nvn_fstep_next(&s, shown, cost, kmin, kmax, 0, 0);
                nvn_fstep_screen_note_hold(&sc, s.k, (uint64_t)p);
                if (k0 && s.k > k0) { if (!step1_p) step1_p = p; else if (!step2_p) step2_p = p; }
                if (p <= 60 && s.k > max_k_phase1) max_k_phase1 = s.k;
                now_s += shown_ms / 1e3;
                pres_t[p] = now_s;
                hold_at[p] = s.k;
            }
            snprintf(b, sizeof b, "snapshot lag pipeline (%s): steps to %d at p=%d without cascading (max %d in phase 1), then steps to %d at p=%d on real post-step lag",
                     t120 ? "t120 ticks" : "vsyncs", 2 * u, step1_p, max_k_phase1, 3 * u, step2_p);
            check(step1_p > 20 && max_k_phase1 == 2 * u && step2_p > 60 && s.k == 3 * u, b);
        }
    }
    {   // Unconditional epoch recording: a hold change during a stalled display link (when screen verdict is skipped) still guards pre-step and straddling intervals once active again
        nvn_fstep_screen sc = {0};
        nvn_fstep_screen_note_hold(&sc, 1, 1);
        nvn_fstep_screen_note_hold(&sc, 2, 50);   // changed at P = 50 while link stalled (no verdict called at P = 51..54)
        int v55 = nvn_fstep_screen_verdict(&sc, 47, 1.0500, 1.0, 16.67, 0);   // P = 55, pn = 47 < 50: guarded
        int v58 = nvn_fstep_screen_verdict(&sc, 50, 1.0500, 1.0, 33.33, 0);   // P = 58, pn = 50 == 50 (straddling): guarded
        int v59 = nvn_fstep_screen_verdict(&sc, 51, 1.0500, 1.0, 33.33, 0);   // P = 59, pn = 51 > 50: evaluated (late)
        check(v55 == 1 && v58 == 1 && v59 == 2, "snapshot screen epoch: hold change during link stall still guards until pn == P + 1");
    }
    {   // A failed probe from hold 2 must return at most to hold 2 (pk clamp), never jump 2 → 1 → 3 on a cold GPU or spike; sustained 2.4-vsync frames then step 2 → 3 at hold 2
        sim m = {0}; run(&m, 60, 0.5, 1, 3, 0); run(&m, 30, 1.4, 1, 3, 0);
        m.slow = 1;
        for (int i = 0; i < 400 && !m.s.probe; i++) run(&m, 1, 1.4, 1, 3, 0);
        int probed = m.s.probe == 1 && m.s.k == 1;
        run(&m, FSTEP_GRACE + 3, 2.4, 1, 3, 0);
        int ret2 = m.s.k == 2 && m.s.failed >= 1;
        run(&m, 30, 2.4, 1, 3, 0);   // if hold 2 truly cannot hold 2.4 vsyncs, it still steps cleanly 2 → 3
        snprintf(b, sizeof b, "failed probe from hold 2 with 2.4-vsync frames returns to hold 2 (%d), then steps to 3 if sustained (k %d)", ret2, m.s.k);
        check(probed && ret2 && m.s.k == 3, b);
    }
    {   // Failed probe pk clamp in t120 ticks: 4 → 2 returns at most to 4; cap_probe from 40 fps (odd 3 ticks) to 60 fps (kmin 2, q 2) rounds pk up to even 4 ticks, never odd 3 or 6
        sim m = {0}; m.s.t120 = 1; m.s.per_vsync = 2;
        run(&m, 60, 1.0, 2, 6, 0); run(&m, 30, 2.8, 2, 6, 0);
        m.slow = 1;
        for (int i = 0; i < 400 && !m.s.probe; i++) run(&m, 1, 2.8, 2, 6, 0);
        int p4 = m.s.probe == 1 && m.s.k == 2;
        run(&m, FSTEP_GRACE + 3, 5.0, 2, 6, 0);
        int ret4 = m.s.k == 4;
        sim c = {0}; c.s.t120 = 1; c.s.per_vsync = 2;
        run(&c, 60, 2.0, 3, 4, 0);   // steady at 40 fps (3 ticks)
        run(&c, 1, 2.0, 2, 6, 0);    // 60 fps movie starts: cap_probe 3 → 2 (q = 2)
        int pc = c.s.probe == 1 && c.s.k == 2 && c.s.pk == 3;
        run(&c, FSTEP_GRACE + 3, 5.0, 2, 6, 0);   // fails at 5.0 ticks: must land on even 4, not odd 3 or 6
        snprintf(b, sizeof b, "failed probe pk clamp in t120 ticks: 4→2→%d and 40→60 cap_probe 3→2→%d (even, never 3 or 6)", m.s.k, c.s.k);
        check(p4 && ret4 && pc && c.s.k == 4, b);
    }
    {   // allow_odd_hold (ProMotion 120 Hz 60 -> 40 -> 30 fallback in 1/120 s ticks, 4 -> 3 -> 2 recovery, nvn_fgpu_between -> 3, and clamp when disabled)
        sim m = {0}; m.s.t120 = 1; m.s.per_vsync = 2; m.s.allow_odd_hold = 1;
        run(&m, 120, 1.0, 2, 6, 0);
        check(m.s.k == 2 && m.s.ups == 0, "allow_odd_hold: steady 60 fps holds 2 ticks");
        run(&m, 30, 2.6, 2, 6, 0);   // 21.7 ms fits 3 ticks (25.0 ms)
        snprintf(b, sizeof b, "  21.7 ms frames step 2 -> 3 (40 fps, k %d, ups %llu)", m.s.k, (unsigned long long)m.s.ups);
        check(m.s.k == 3 && m.s.ups == 1, b);
        run(&m, 30, 3.6, 2, 6, 0);   // 30.0 ms exceeds 3 ticks -> steps 3 -> 4 (30 fps)
        snprintf(b, sizeof b, "  30.0 ms frames step 3 -> 4 (30 fps, k %d, ups %llu)", m.s.k, (unsigned long long)m.s.ups);
        check(m.s.k == 4 && m.s.ups == 2, b);
        run(&m, 240, 2.0, 2, 6, 0);   // 16.7 ms fits 3 ticks (<= 2.55) but not 2 ticks (> 1.70) -> recovers 4 -> 3
        snprintf(b, sizeof b, "  16.7 ms frames recover 4 -> 3 (40 fps, k %d, downs %llu)", m.s.k, (unsigned long long)m.s.downs);
        check(m.s.k == 3 && m.s.downs >= 1, b);
        run(&m, 360, 1.0, 2, 6, 0);   // 8.3 ms fits 2 ticks -> recovers 3 -> 2
        snprintf(b, sizeof b, "  8.3 ms frames recover 3 -> 2 (60 fps, k %d, downs %llu)", m.s.k, (unsigned long long)m.s.downs);
        check(m.s.k == 2 && m.s.downs >= 2, b);

        // nvn_fgpu_between: with ratio=1.0, cur=2.4 at k=4 (kmin=2) > 2.0 and fits 3 ticks (<= 2.55) -> returns 3 iff allow_odd_hold=1
        nvn_fgpu g = {0}; g.kmin = 2; g.k = 4; g.n = FSTEP_GPU_N; g.cur = 2.4; g.ratio_n[2][4] = FSTEP_GPU_FAILS; g.ratio_at[2][4] = 1.0;
        nvn_fstep fs_odd = {.t120 = 1, .per_vsync = 2, .allow_odd_hold = 1, .k = 4};
        int bet_on = nvn_fgpu_between(&g, &fs_odd);
        fs_odd.allow_odd_hold = 0;
        int bet_off = nvn_fgpu_between(&g, &fs_odd);
        check(bet_on == 3 && bet_off == 0, "  nvn_fgpu_between probes hold 3 when allow_odd_hold=1 and skips odd hold when 0");

        // Clamp when allow_odd_hold is disabled mid-run while at hold 3: rounds 3 -> 4 cleanly
        sim cl = {0}; cl.s.t120 = 1; cl.s.per_vsync = 2; cl.s.allow_odd_hold = 1;
        run(&cl, 120, 1.0, 2, 6, 0); run(&cl, 30, 2.6, 2, 6, 0);
        int was3 = cl.s.k == 3;
        cl.s.allow_odd_hold = 0;
        run(&cl, 1, 2.6, 2, 6, 0);
        check(was3 && cl.s.k == 4, "  disabling allow_odd_hold while at hold 3 clamps cleanly to even hold 4");

        // Never land on invalid hold 5 (24 fps): 4.5-tick frames step straight to 6, recovery steps 6 -> 4 -> 3 -> 2,
        // and nvn_fgpu_between skips j == 5.
        sim n5 = {0}; n5.s.t120 = 1; n5.s.per_vsync = 2; n5.s.allow_odd_hold = 1;
        int hit5 = 0, saw4 = 0, saw3 = 0;
        run(&n5, 120, 1.0, 2, 6, 0);
        for (int i = 0; i < 30; i++) { run(&n5, 1, 4.5, 2, 6, 0); if (n5.s.k == 5) hit5++; }
        int at6 = n5.s.k == 6;
        for (int i = 0; i < 240; i++) { run(&n5, 1, 3.0, 2, 6, 0); if (n5.s.k == 5) hit5++; if (n5.s.k == 4) saw4++; }
        for (int i = 0; i < 240; i++) { run(&n5, 1, 2.0, 2, 6, 0); if (n5.s.k == 5) hit5++; if (n5.s.k == 3) saw3++; }
        for (int i = 0; i < 360; i++) { run(&n5, 1, 1.0, 2, 6, 0); if (n5.s.k == 5) hit5++; }
        nvn_fgpu g5 = {0}; g5.kmin = 2; g5.k = 6; g5.n = FSTEP_GPU_N; g5.cur = 4.2; g5.ratio_n[2][6] = FSTEP_GPU_FAILS; g5.ratio_at[2][6] = 1.0;
        nvn_fstep fs5 = {.t120 = 1, .per_vsync = 2, .allow_odd_hold = 1, .k = 6};
        check(at6 && saw4 > 0 && saw3 > 0 && n5.s.k == 2 && !hit5 && nvn_fgpu_between(&g5, &fs5) == 0,
              "  allow_odd_hold skips invalid hold 5 (24 fps) on step-up, recovery (6->4->3->2), and nvn_fgpu_between");

        // Transient CPU spike (4.75 ticks) at hold 3 while GPU fits 30 fps (1.80 ticks = 15 ms):
        // step 3 -> 4 (30 fps) first instead of cliff-diving straight to 6 (20 fps), then recover smoothly to 60 fps.
        sim cpu_hitch = {0}; cpu_hitch.s.t120 = 1; cpu_hitch.s.per_vsync = 2; cpu_hitch.s.allow_odd_hold = 1;
        run(&cpu_hitch, 120, 1.0, 2, 6, 0);
        run(&cpu_hitch, 30, 2.6, 2, 6, 0);   // settle at hold 3 (40 fps)
        int at3_before = cpu_hitch.s.k == 3;
        for (int i = 0; i < 6 && cpu_hitch.s.k == 3; i++) { cpu_hitch.s.gpu_on = 1; cpu_hitch.s.gpu = 1.80; run(&cpu_hitch, 1, 4.75, 2, 6, 0); }
        int landed_4 = cpu_hitch.s.k == 4;
        // Heavy GPU (> 4.2 ticks) at hold 3 still jumps straight to hold 6 (20 fps)
        sim gpu_heavy = {0}; gpu_heavy.s.t120 = 1; gpu_heavy.s.per_vsync = 2; gpu_heavy.s.allow_odd_hold = 1;
        run(&gpu_heavy, 120, 1.0, 2, 6, 0);
        run(&gpu_heavy, 30, 2.6, 2, 6, 0);
        for (int i = 0; i < 6 && gpu_heavy.s.k == 3; i++) { gpu_heavy.s.gpu_on = 1; gpu_heavy.s.gpu = 4.60; run(&gpu_heavy, 1, 4.75, 2, 6, 0); }
        check(at3_before && landed_4 && gpu_heavy.s.k == 6,
              "  t120 want==5 steps 3->4 on transient CPU spike (GPU 15 ms), but 3->6 when GPU itself >33 ms");
    }
    {   // Apple Silicon CLPC per-RT-thread clock-collapse detection (nvn_rt_clk_sample)
        nvn_rt_clk c = {0};
        // Sub-50 ms chunks accumulate until RT_CLK_WIN_NS (50 ms), learning 3.80 GHz P-core peak without triggering collapse
        int trig = 0;
        for (int i = 0; i < 5; i++) trig |= nvn_rt_clk_sample(&c, 10000000ull, 38000000ull);
        check(!trig && c.peak_mhz == 3800 && c.cur_mhz == 3800 && c.low_run == 0,
              "nvn_rt_clk_sample: learns 3.80 GHz P-core peak across sub-50 ms chunks");

        // Single collapsed window ignored; 2 consecutive <65% windows flag collapse
        int low1_seen = 0, trig_at_low1 = 0, collapsed = 0;
        for (int i = 0; i < 12; i++) {
            int s = nvn_rt_clk_sample(&c, RT_CLK_WIN_NS, RT_CLK_WIN_NS / 1000ull * 1800ull);
            if (c.low_run == 1) { low1_seen = 1; trig_at_low1 |= s; }
            if (s) { collapsed = 1; break; }
        }
        check(low1_seen && !trig_at_low1 && collapsed && c.low_run == 2,
              "  hysteresis ignores 1st low window and flags collapse on 2nd consecutive <65% window");

        // Sustained collapse saturates low_run cleanly at 8
        int still_on = 1;
        for (int i = 0; i < 20; i++) still_on &= nvn_rt_clk_sample(&c, RT_CLK_WIN_NS, RT_CLK_WIN_NS / 1000ull * 1800ull);
        check(still_on && c.low_run == 8, "  sustained 1.80 GHz collapse holds active and saturates low_run at 8");

        // Clock recovery back to 3.60 GHz clears collapse as soon as EMA crosses >= 65% of peak (2470 MHz)
        int recovered = 0;
        for (int i = 0; i < 8; i++) {
            if (!nvn_rt_clk_sample(&c, RT_CLK_WIN_NS, RT_CLK_WIN_NS / 1000ull * 3600ull)) { recovered = 1; break; }
        }
        check(recovered && c.low_run == 0, "  recovery to 3.60 GHz immediately clears collapse and resets low_run");

        // Zero and out-of-range (<0.2 or >10 GHz) counter samples are safely ignored
        uint32_t saved_cur = c.cur_mhz, saved_peak = c.peak_mhz;
        check(!nvn_rt_clk_sample(&c, 0, 1000000ull) && !nvn_rt_clk_sample(&c, RT_CLK_WIN_NS, 0) &&
              !nvn_rt_clk_sample(&c, RT_CLK_WIN_NS, RT_CLK_WIN_NS / 1000ull * 50ull) &&
              !nvn_rt_clk_sample(&c, RT_CLK_WIN_NS, RT_CLK_WIN_NS / 1000ull * 25000ull) &&
              c.cur_mhz == saved_cur && c.peak_mhz == saved_peak && c.low_run == 0,
              "  zero and out-of-range (<0.2 or >10 GHz) counter samples are safely ignored");
    }
    printf("== %d checks, %d failed ==\n", checks, fail);
    return fail != 0;
}
