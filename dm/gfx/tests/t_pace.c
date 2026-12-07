// Pacer unit tests: given a clock sequence, the expected wait durations are hand-calculated. The period 16.666 ms is written as P = 16666667 ns.
#include "../nvn/nvn_pace.h"
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    const uint64_t P = 16666667, MS = 1000000;
    struct { uint64_t now, period, want; const char *why; } c[] = {
        {1000 * MS, P, 0, "first frame: starts the beat, no wait"},
        {1005 * MS, P, 1000 * MS + P - 1005 * MS, "5 ms early: wait until 1000+P"},
        {1000 * MS + 2 * P - 2 * MS, P, 2 * MS, "third frame 2 ms early: wait 2 ms"},
        {1000 * MS + 3 * P + 3 * MS, P, 0, "3 ms late (less than a period): present at once, beat point stays 1000+3P"},
        {1000 * MS + 4 * P - 1 * MS, P, 1 * MS, "next frame 1 ms early: wait until 1000+4P in the original phase"},
        {1000 * MS + 7 * P, P, 0, "two periods behind (stall): restart the beat now, no burst to catch up"},
        {1000 * MS + 7 * P + 4 * MS, P, P - 4 * MS, "next frame after the restart: wait until the new target"},
        {1000 * MS + 9 * P, 0, 0, "period 0 (DM_PRESENT_HZ=0): no wait"},
        {1000 * MS + 9 * P + 1 * MS, 2 * P, 2 * P - 1 * MS, "back to interval 2: beat point = previous frame time 9P + 2P"},
        {1000 * MS + 11 * P + 3 * MS, 2 * P, 2 * P - 3 * MS, "interval 2, next frame: beat point 13P"},
    };
    nvn_pacer p = {0}; int fail = 0, n = sizeof c / sizeof *c;
    for (int i = 0; i < n; i++) {
        uint64_t got = nvn_pace(&p, c[i].now, c[i].period);
        int ok = got == c[i].want;
        printf("%-52s expected wait %8.3f ms → got %8.3f ms %s\n", c[i].why, c[i].want / 1e6, got / 1e6, ok ? "✓" : "✗");
        fail += !ok;
    }
    // The acquire / present cycle of hle_nvn.c, replayed: acquire waits for its texture's slot time avail[i] (when the beat paces the frame), the frame takes `work`,
    // present schedules the slot (nvn_pace, or nvn_pace_follow for a frame the display link paced) and the texture comes free one period after it
    {
        // A caller that waits, 1 ms of work a frame: 60.0 fps with any swap chain. With three or four textures the slot runs two or three periods ahead of the present,
        // and a cap on that lead (one period) presented at 87 and 116 fps
        for (int ntex = 2; ntex <= 4; ntex++) {
            nvn_pacer q = {0}; uint64_t avail[4] = {0}, t = 1000 * MS, t100 = 0; int k;
            for (k = 0; k < 1100; k++) { if (k == 100) t100 = t; if (avail[k % ntex] > t) t = avail[k % ntex]; t += MS; avail[k % ntex] = t + nvn_pace(&q, t, P) + P; }
            double fps = 1000.0 / ((t - t100) / 1e9); int ok = fps > 59.9 && fps < 60.1; n++; fail += !ok;
            printf("%d textures, the beat paces, 1 ms of work             %6.2f fps (60) %s\n", ntex, fps, ok ? "✓" : "✗");
        }
        // The display link paces 18,000 frames 12.5 ms apart (Ocarina of Time on a 120 Hz variable-refresh link), then goes silent and the beat takes over: the first wait
        // for a slot is within one period of the last present (stepping the beat for the link's frames left it 75 s ahead), and the beat then runs at the period
        for (int ntex = 2; ntex <= 3; ntex++) {
            nvn_pacer q = {0}; uint64_t avail[4] = {0}, t = 5000 * MS, worst = 0, t0 = 0; int k;
            for (k = 0; k < 18000; k++) { t += 12500000ull; nvn_pace_follow(&q, t); avail[k % ntex] = t + P; }
            for (; k < 18000 + 600; k++) {
                uint64_t w = avail[k % ntex] > t ? avail[k % ntex] - t : 0; if (w > worst) worst = w;
                t += w + MS; if (k == 18100) t0 = t;
                avail[k % ntex] = t + nvn_pace(&q, t, P) + P;
            }
            double per = (t - t0) / 499.0 / 1e6; int ok = worst <= P && per > 16.66 && per < 16.67; n++; fail += !ok;
            printf("%d textures, link paces 18,000 early frames, then silent: worst wait %.3f ms (≤ P), then %.3f ms a frame %s\n", ntex, worst / 1e6, per, ok ? "✓" : "✗");
        }
        // Handing back and forth: the link paces at 12.5 ms, goes silent for 300 frames, comes back, goes silent again. Every wait stays within one period
        { nvn_pacer q = {0}; uint64_t avail[3] = {0}, t = 5000 * MS, worst = 0; int k = 0;
          for (int phase = 0; phase < 6; phase++)
              for (int j = 0; j < 300; j++, k++) {
                  if (phase % 2 == 0) { t += 12500000ull; nvn_pace_follow(&q, t); avail[k % 3] = t + P; continue; }
                  uint64_t w = avail[k % 3] > t ? avail[k % 3] - t : 0; if (w > worst) worst = w;
                  t += w + 4 * MS; avail[k % 3] = t + nvn_pace(&q, t, P) + P;
              }
          int ok = worst <= P; n++; fail += !ok;
          printf("%-52s worst wait %8.3f ms (≤ P) %s\n", "link paced / silent / paced ... (3 textures)", worst / 1e6, ok ? "✓" : "✗"); }
    }
    // The Frame rate row's 120 on the Mac (dm/games/settings.py FPS_CHOICE_ENV): DM_FPS_TARGET=0, DM_PRESENT_INTERVAL=display, DM_PRESENT_HZ=120, DM_PRESENT_LINK=0,
    // DM_PRESENT_SCREEN=0. present_period() (hle_nvn.c) is 1e9/120 ns with display mode and no cap, and the acquire's no-display-link branch (acq_pace_do) paces
    // the frame's START with nvn_pace.h's nvn_start_due. The other four variables only select that branch, which this file cannot link (hle_nvn.c is not linked
    // here), so what is pinned below is the deadline arithmetic the row's 120 runs on: one period a frame, and a restart a period out after a hitch.
    {
        setenv("DM_FPS_TARGET", "0", 1); setenv("DM_PRESENT_INTERVAL", "display", 1); setenv("DM_PRESENT_HZ", "120", 1);
        setenv("DM_PRESENT_LINK", "0", 1); setenv("DM_PRESENT_SCREEN", "0", 1);
        const uint64_t Q = 1000000000ull / (uint64_t)atoi(getenv("DM_PRESENT_HZ")), Q60 = 1000000000ull / 60;
        int ok = Q == 8333333 && 1e9 / Q > 119.9999 && 1e9 / Q < 120.0001; n++; fail += !ok;
        printf("%-52s period %8.6f ms, %7.3f fps %s\n", "the 120 row: DM_PRESENT_HZ=120 → 1/120 s", Q / 1e6, 1e9 / Q, ok ? "✓" : "✗");
        // 600 frames, 6 ms of work each (a frame that fits the period): every acquire lands exactly on its deadline, which advances by exactly one period a frame,
        // and the first frame of a fresh window starts a period out from the clock it arrived at
        { uint64_t due = 0, t = 3000 * MS, first = 0, last = 0; int drift = 0;
          for (int i = 0; i < 600; i++) {
              uint64_t d = nvn_start_due(due, i ? Q : 0, t, Q);
              if (!i) { if (d != t + Q) drift++; first = d; } else if (d - last != Q) drift++;
              last = d; due = d + Q; t = d + 6 * MS;
          }
          double fps = 599.0 / ((last - first) / 1e9); int ok = !drift && fps > 119.999 && fps < 120.001; n++; fail += !ok;
          printf("%-52s %6.3f fps, deadline +1 period a frame %s\n", "600 frames, 6 ms of work, 120 deadline", fps, ok ? "✓" : "✗"); }
        // Woken 1 to 4 ms early (a light frame's work finishes inside the period): still exactly on the deadline, no drift
        { uint64_t due = 0, prev = 0; int off = 0;
          for (int i = 0; i < 240; i++) {
              uint64_t t = i ? prev + (i % 4 + 1) * MS : 4000 * MS, d = nvn_start_due(due, i ? Q : 0, t, Q);
              if (d != (i ? prev + Q : t + Q)) off++;
              prev = d; due = d + Q;
          }
          int ok = !off; n++; fail += !ok;
          printf("%-52s all 240 on the deadline %s\n", "woken 1-4 ms early, 120 deadline", ok ? "✓" : "✗"); }
        // Late by less than a period (3 ms): present at once and keep the phase; the frame after it waits the period minus that lateness, so the lateness is paid
        // back once and never as a burst
        { uint64_t D = 6000 * MS, t = D + 3 * MS, d = nvn_start_due(D, Q, t, Q), e = nvn_start_due(d + Q, Q, t + MS, Q);
          int ok1 = d == D && d < t, ok2 = e == D + Q && e - (t + MS) == Q - 4 * MS;
          n++; fail += !ok1; n++; fail += !ok2;
          printf("%-52s wait %5.3f ms, phase kept %s\n", "late by 3 ms (under a period)", (d > t ? d - t : 0) / 1e6, ok1 ? "✓" : "✗");
          printf("%-52s wait %5.3f ms, deadline 1000+P %s\n", "the frame after it", (e - (t + MS)) / 1e6, ok2 ? "✓" : "✗"); }
        // A 40 ms hitch (more than one period behind): the cadence restarts a period out, and the four starts after it are exactly one period apart. Nothing is
        // presented back to back to pay the 40 ms back, which is what a burst would look like
        { uint64_t D = 5000 * MS, t = D + 40 * MS, d = nvn_start_due(D, Q, t, Q), prev = d, w0 = d - t; int burst = 0;
          int ok = d == t + Q;
          for (int i = 0; i < 4; i++) { uint64_t e = nvn_start_due(d + (i + 1) * Q, Q, t, Q); if (e - prev != Q) burst++; prev = e; t = e + MS; }
          n++; fail += !ok || burst;
          printf("%-52s wait %5.3f ms (one period), next 4 a period apart %s\n", "40 ms hitch: restart a period out, no burst", w0 / 1e6, ok && !burst ? "✓" : "✗"); }
        // The Frame rate row changed 120 → 60: the deadline was built with the other period, so it restarts a period out at the new rate, not on the old grid
        { uint64_t D = 7000 * MS, t = D + MS, d = nvn_start_due(D, Q, t, Q60);
          int ok = d == t + Q60; n++; fail += !ok;
          printf("%-52s %8.3f ms → %8.3f ms %s\n", "period 120 → 60 (a new Frame rate choice)", Q / 1e6, (d - t) / 1e6, ok ? "✓" : "✗"); }
    }
    printf("== %d checks, %d failed ==\n", n, fail);
    return fail != 0;
}
