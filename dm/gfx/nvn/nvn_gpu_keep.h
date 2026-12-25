// The GPU clock keeper's decisions (nvn_mtl.m gpu_keep_main runs them; t_gpu_keep tests them). Pure: no Metal, the caller passes the clock.
//
// macOS sets the GPU's clock from how busy the GPU was. When a game holds its frames for two vsyncs instead of one, the GPU idles half of each frame and the clock falls, so the
// same frame takes longer on the GPU: Donkey Kong Bananza at about 5,000 draws took 12 ms of GPU a frame at 60 fps and 20.4-22.4 ms at 30 fps (M-series Mac, main at e693bb89).
// A frame-rate controller that steps back to the shorter hold only once a frame fits it (Bananza's wants its frame under 1.2 vsyncs) then never does: at the longer hold the
// frames stay slow because the hold is longer. The Switch's GPU clock does not follow the load, so the game's rule is right there and only wrong here.
//
// The keeper breaks that loop with a probe: when the frames are held longer than the shortest hold seen and a frame's GPU time is a large part of that shortest period, it keeps
// the GPU busy for up to GPU_KEEP_PROBE_NS (the caller spins a small kernel while the game's queue is idle), so the clock rises and the game can see its frames fit. It stops as
// soon as the hold shortens (won), and gives up when it does not (lost): the scene really needs the longer hold, or something other than the GPU holds it. Each loss in a row
// doubles the wait before the next try, and after GPU_KEEP_TRIES losses the keeper waits until the hold shortens and holds for GPU_KEEP_HOLD_NS (and at least GPU_KEEP_SETTLE
// presents, so a brief failed probe from the host's frame step or a flapping edge scene does not reset the back-off). At the shortest hold it never runs, so a game at its full
// frame rate, a game whose only hold is the longer one, and a game whose GPU is light at the longer hold cost nothing. The caller also stops it (allowed = 0) when the window is
// not focused or is covered, while nothing is presented, while graphics are suspended or presents are discarded, when GPU access is revoked, at heavy thermal pressure (macOS
// slowing the Mac for heat) or a serious thermal state, and in Low Power Mode.
//
// The shortest hold is learned only from a period the game kept for GPU_KEEP_SETTLE presents in a row: one stray short present (a display-rate change, an early stamp) would
// otherwise make every later frame of a game at its full rate look held longer, for the rest of the session (PR #3586's review). And a hold of GPU_KEEP_SCRIPTED times the
// shortest or more is not probed: a game picks 3 vsyncs for a cutscene or passes through them at a load (Bananza: one to three frames at interval 3 between 1 and 2), while a
// frame-rate controller that falls back for performance steps one vsync (1 to 2). Such a hold still counts as longer, so passing through it neither wins nor resets a probe.
//
// Sustain (sustain = 1; DM_GPU_KEEP=sustain on the Mac, off by default until its GPU power is measured on more Macs): a won probe can show that the lowered clock, not the scene,
// kept the longer hold. Stopping at once lets macOS lower the clock again at the shortest hold, where the GPU idles part of each frame: Tears of the Kingdom at 60 fps on an M3 Pro
// took 0.55-0.75 vsyncs of GPU a frame after a won probe, the clock fell within 2-3 s, every pass of a frame then took about twice as long with the same work (16.4 ms against
// 7.9 ms), three late frames stepped the game to 30 again, and the keeper probed again: a drop to 30 fps every 10-25 s. One won probe alone does not show that (Mario Kart World
// wins one at a race end's load and stays at 60 fps after it), so sustain is armed only by a relapse: a GPU-bound controller step back to the longer hold within GPU_KEEP_RELAPSE_NS
// of a won probe (not a scripted hold or a light GPU). Once armed, the next won probe keeps the GPU busy at the shortest hold too while a frame's GPU time stays above GPU_KEEP_LIGHT
// of the period, and the keeper starts again there when it rises above GPU_KEEP_FIT; a sustain stops when the GPU stays under GPU_KEEP_LIGHT for GPU_KEEP_LIGHT_NS (a menu, an
// interior), under the same conditions as a probe (allowed = 0), and when the frames step to a longer hold anyway. Arming lapses after GPU_KEEP_ARMED_NS at the shortest hold with no
// sustain, so the keeper sleeps again until the next longer hold; the next won probe arms it again, as the relapse that armed it already showed the clock keeps the longer hold
// (Tears of the Kingdom on an M3 Pro: without that, after each of 5 lapses in 219 minutes the next relapse took a won probe, a relapse about 3 s later and a second probe: 11 of 13 probes). A sustain the game still steps out of within GPU_KEEP_RELAPSE_NS on a controller fallback did not hold the shortest
// hold: after GPU_KEEP_SUSTAIN_TRIES of those in a row, sustain is disarmed and cannot be armed for GPU_KEEP_SUSTAIN_COOL_NS, doubled after each further such run (a scripted hold ends
// the sustain cleanly without counting as a failure); a disarm forgets the lapse, so arming again takes a relapse. A game that never relapses after a won probe never sustains.
#pragma once
#include <stdint.h>

#define GPU_KEEP_LONGER 1.25                // a present period above this many times the shortest one seen is a longer hold (2 vsyncs against 1, 3 against 2 = 1.5x, 4 against 3 = 1.33x)
#define GPU_KEEP_SCRIPTED 2.5               // and at this many times or more, a hold the game chose: not probed (3 vsyncs against 1)
#define GPU_KEEP_SETTLE 30                  // presents in a row at one period before it can be the shortest hold (half a second at 60 fps)
#define GPU_KEEP_HOLD_NS 4000000000ull      // time (with >= GPU_KEEP_SETTLE presents) a shorter hold must last before clearing losses / DONE (longer than nvn_fstep's 3 s FSTEP_PROBE_MAX)
#define GPU_KEEP_FIT 0.6                    // a frame's GPU time above this share of the shortest period: the GPU's clock may be what keeps the longer hold
#define GPU_KEEP_PROBE_NS 4000000000ull     // macOS raises the clock over seconds; Bananza's controller then needs 6 frames that fit
#define GPU_KEEP_COOL_NS 8000000000ull      // the wait after the first loss, doubled after each further one
#define GPU_KEEP_TRIES 4                    // losses in a row before waiting for the hold to shorten and stay short
#define GPU_KEEP_LIGHT 0.4                  // sustain: a frame's GPU time under this share of the shortest period is light
#define GPU_KEEP_LIGHT_NS 3000000000ull     // sustain: light for this long stops it
#define GPU_KEEP_RELAPSE_NS 10000000000ull  // sustain: a longer hold this soon after a won probe arms it (nvn_fstep counts a run at the shorter hold under 8 s as a failed probe)
#define GPU_KEEP_ARMED_NS 60000000000ull    // sustain: armed this long at the shortest hold with no sustain lapses
#define GPU_KEEP_SUSTAIN_TRIES 2            // sustain: sustains in a row the game steps out of within GPU_KEEP_RELAPSE_NS before it is disarmed
#define GPU_KEEP_SUSTAIN_COOL_NS 60000000000ull // sustain: the wait before it can be armed again after that, doubled after each further such run

enum { GPU_KEEP_IDLE, GPU_KEEP_PROBE, GPU_KEEP_COOL, GPU_KEEP_DONE, GPU_KEEP_SUSTAIN };
enum { GPU_KEEP_EV_NONE, GPU_KEEP_EV_START, GPU_KEEP_EV_WON, GPU_KEEP_EV_LOST, GPU_KEEP_EV_STOPPED, GPU_KEEP_EV_SCRIPTED, GPU_KEEP_EV_SUSTAIN, GPU_KEEP_EV_SUSTAIN_END };

typedef struct {
    double p_min;       // the shortest present period kept for GPU_KEEP_SETTLE presents in a row, in seconds (0: none yet)
    double p_cap;       // the active host frame-rate cap's minimum period in seconds (0: uncapped)
    double period;      // the latest present's period, in seconds
    double run;         // the period of the current run of presents at one period, and its length
    uint32_t run_n;
    uint64_t t_short;   // when the current run of non-longer presents started (ns; valid while short_n > 0)
    uint32_t short_n;   // consecutive non-longer presents since the last longer hold
    int state;          // GPU_KEEP_*
    int cap_raised;     // p_cap raised the effective shortest hold while a probe or sustain was active (stops it without counting a win)
    int losses;         // probes lost in a row since the last sustained stay at the shortest hold
    uint64_t t_state;   // when state was entered (the caller's clock, ns)
    uint64_t cool_ns;   // the current wait in GPU_KEEP_COOL
    uint32_t probes, won, lost;
    int sustain;        // the caller's choice: keep the clock up at the shortest hold after a won probe (see above)
    uint64_t t_light;   // sustain: when the current light stretch started (0: none)
    uint32_t sustains;  // sustain: times it started
    int armed;          // sustain: armed by a relapse (see above)
    uint64_t t_won;     // sustain: when the last probe won, for a relapse (0: none pending)
    uint64_t t_armed;   // sustain: when it was armed, or the last sustain started or ended (for GPU_KEEP_ARMED_NS)
    int fails;          // sustain: sustains in a row the game stepped out of within GPU_KEEP_RELAPSE_NS
    uint64_t t_block;   // sustain: not armed again before this time (0: no wait)
    uint64_t block_ns;  // sustain: the current wait after GPU_KEEP_SUSTAIN_TRIES failed sustains
    uint32_t relapses;  // sustain: times it was armed
    double relapse_s;   // sustain: seconds from the won probe to the longer hold that armed it last
    int lapsed;         // sustain: arming lapsed (GPU_KEEP_ARMED_NS), so the next won probe arms it again; cleared when armed or disarmed by failed sustains
    uint32_t rearms;    // sustain: times a won probe armed it again after a lapse
} nvn_gpu_keep;

static inline double nvn_gpu_keep_min(const nvn_gpu_keep *k) { return k->p_min > 0 && k->p_cap > k->p_min ? k->p_cap : k->p_min; }
static inline int nvn_gpu_keep_longer(const nvn_gpu_keep *k) { double m = nvn_gpu_keep_min(k); return m > 0 && k->period > m * GPU_KEEP_LONGER; }
static inline int nvn_gpu_keep_scripted(const nvn_gpu_keep *k) { double m = nvn_gpu_keep_min(k); return m > 0 && k->period >= m * GPU_KEEP_SCRIPTED; }
static inline int nvn_gpu_keep_spin(const nvn_gpu_keep *k) { return k->state == GPU_KEEP_PROBE || k->state == GPU_KEEP_SUSTAIN; }
static inline void nvn_gpu_keep_sustain_start(nvn_gpu_keep *k, uint64_t now) { k->state = GPU_KEEP_SUSTAIN; k->t_state = now; k->t_light = 0; k->t_armed = now; k->sustains++; }
static inline void nvn_gpu_keep_sustain_end(nvn_gpu_keep *k, uint64_t now) { k->state = GPU_KEEP_IDLE; k->t_armed = now; }

// Active host frame-rate cap's minimum period (seconds; 0 = uncapped). Keeps a lower cap (e.g., DM_FPS_TARGET=30 after a 60 fps movie)
// from probing against a shorter hold learned while the cap was lifted, and stops an active probe/sustain without counting it as won.
static inline void nvn_gpu_keep_cap(nvn_gpu_keep *k, double cap_period) {
    if (!(cap_period > 0)) cap_period = 0;
    double old_m = nvn_gpu_keep_min(k);
    k->p_cap = cap_period;
    double new_m = nvn_gpu_keep_min(k);
    if (new_m > old_m * 1.01) {
        if (k->state == GPU_KEEP_PROBE || k->state == GPU_KEEP_SUSTAIN) k->cap_raised = 1;
        k->t_won = 0; k->t_light = 0; k->armed = 0; k->lapsed = 0;
    } else if (new_m < old_m * 0.99) {
        k->cap_raised = 0;
    }
}

static inline void nvn_gpu_keep_try_clear(nvn_gpu_keep *k, uint64_t now) {
    if (k->short_n >= GPU_KEEP_SETTLE && now >= k->t_short && now - k->t_short >= GPU_KEEP_HOLD_NS) {
        k->losses = 0; k->cool_ns = 0;
        if (k->state == GPU_KEEP_COOL || k->state == GPU_KEEP_DONE) k->state = GPU_KEEP_IDLE;
    }
}

// Each present's period (the minimum time it is shown; 0 = unlimited, not a hold) and the caller's clock (ns).
static inline void nvn_gpu_keep_period(nvn_gpu_keep *k, double period, uint64_t now) {
    if (!(period > 0)) return;
    k->period = period;
    if (k->run > 0 && period > k->run * 0.99 && period < k->run * 1.01) { if (k->run_n < UINT32_MAX) k->run_n++; }
    else { k->run = period; k->run_n = 1; }
    if (k->run_n >= GPU_KEEP_SETTLE && (!(k->p_min > 0) || k->run < k->p_min * 0.99)) k->p_min = k->run;
    if (nvn_gpu_keep_longer(k)) { k->short_n = 0; }
    else if (nvn_gpu_keep_min(k) > 0) {
        if (!k->short_n) k->t_short = now;
        if (k->short_n < UINT32_MAX) k->short_n++;
        nvn_gpu_keep_try_clear(k, now);
    }
}

// One step: now (ns), gpu_ms a frame's recent GPU time (< 0: not known), allowed (see above). Returns the event, GPU_KEEP_EV_*.
static inline int nvn_gpu_keep_step(nvn_gpu_keep *k, uint64_t now, double gpu_ms, int allowed) {
    double m = nvn_gpu_keep_min(k);
    int cap_raised = k->cap_raised; k->cap_raised = 0;
    if (cap_raised) {
        if (k->state == GPU_KEEP_PROBE) { k->state = GPU_KEEP_IDLE; return GPU_KEEP_EV_STOPPED; }
        if (k->state == GPU_KEEP_SUSTAIN) { nvn_gpu_keep_sustain_end(k, now); return GPU_KEEP_EV_SUSTAIN_END; }
    }
    if (!nvn_gpu_keep_longer(k)) {   // back at the shortest hold: an active probe has won; back-off clears only once the shorter hold lasts GPU_KEEP_HOLD_NS
        int ev = k->state == GPU_KEEP_PROBE ? GPU_KEEP_EV_WON : GPU_KEEP_EV_NONE;
        if (ev) {
            k->won++; k->state = GPU_KEEP_IDLE;
            if (k->sustain && k->lapsed && !k->armed && allowed && now >= k->t_block) { k->armed = 1; k->lapsed = 0; k->rearms++; }   // a lapse remembers the relapse that armed it
            if (k->sustain && k->armed && allowed) { k->t_won = 0; nvn_gpu_keep_sustain_start(k, now); }
            else k->t_won = now ? now : 1;
        }
        nvn_gpu_keep_try_clear(k, now);
        if (ev || !k->sustain || !k->armed) return ev;
        if (k->state == GPU_KEEP_SUSTAIN) {
            if (!allowed) { nvn_gpu_keep_sustain_end(k, now); return GPU_KEEP_EV_SUSTAIN_END; }
            if (gpu_ms < 0 || gpu_ms >= GPU_KEEP_LIGHT * m * 1e3) { k->t_light = 0; return GPU_KEEP_EV_NONE; }
            if (!k->t_light) { k->t_light = now ? now : 1; return GPU_KEEP_EV_NONE; }
            if (now < k->t_light || now - k->t_light < GPU_KEEP_LIGHT_NS) return GPU_KEEP_EV_NONE;
            k->fails = 0; k->block_ns = 0;   // it held the shortest hold until the GPU went light
            nvn_gpu_keep_sustain_end(k, now); return GPU_KEEP_EV_SUSTAIN_END;
        }
        if (k->state != GPU_KEEP_IDLE) return GPU_KEEP_EV_NONE;
        if (now >= k->t_armed && now - k->t_armed >= GPU_KEEP_ARMED_NS) { k->armed = 0; k->lapsed = 1; return GPU_KEEP_EV_NONE; }   // lapsed: nothing to keep up for a while; the next won probe arms it again
        if (allowed && gpu_ms > GPU_KEEP_FIT * m * 1e3) { nvn_gpu_keep_sustain_start(k, now); return GPU_KEEP_EV_SUSTAIN; }
        return GPU_KEEP_EV_NONE;
    }
    if (k->state == GPU_KEEP_SUSTAIN) {   // stepped up despite it (or a scripted hold): the sustain ends here, and an ordinary probe decides from the next step
        if (!nvn_gpu_keep_scripted(k)) {
            if (now >= k->t_state && now - k->t_state < GPU_KEEP_RELAPSE_NS) {
                if (++k->fails >= GPU_KEEP_SUSTAIN_TRIES) {   // it does not hold the shortest hold here: disarmed, with a growing wait
                    k->armed = 0; k->lapsed = 0; k->fails = 0;
                    k->block_ns = k->block_ns ? k->block_ns * 2 : GPU_KEEP_SUSTAIN_COOL_NS; k->t_block = now + k->block_ns;
                }
            } else k->fails = 0;
        }
        k->t_won = 0; nvn_gpu_keep_sustain_end(k, now);
        return GPU_KEEP_EV_SUSTAIN_END;
    }
    if (k->t_won) {   // the first longer hold after a won probe: a GPU-bound controller fallback soon after it arms sustain (not a scripted hold or a light GPU)
        if (k->sustain && !k->armed && !nvn_gpu_keep_scripted(k) && gpu_ms > GPU_KEEP_FIT * m * 1e3 && now >= k->t_won && now - k->t_won < GPU_KEEP_RELAPSE_NS && now >= k->t_block) {
            k->armed = 1; k->lapsed = 0; k->t_armed = now; k->relapses++; k->relapse_s = (now - k->t_won) / 1e9;
        }
        k->t_won = 0;
    }
    switch (k->state) {
    case GPU_KEEP_IDLE:
        if (allowed && !nvn_gpu_keep_scripted(k) && gpu_ms > GPU_KEEP_FIT * m * 1e3) { k->state = GPU_KEEP_PROBE; k->t_state = now; k->probes++; return GPU_KEEP_EV_START; }
        return GPU_KEEP_EV_NONE;
    case GPU_KEEP_PROBE:
        if (!allowed) { k->state = GPU_KEEP_IDLE; return GPU_KEEP_EV_STOPPED; }   // not a loss: the probe did not get its time
        if (nvn_gpu_keep_scripted(k)) { k->state = GPU_KEEP_IDLE; return GPU_KEEP_EV_SCRIPTED; }   // the game chose a much longer hold meanwhile: neither won nor lost
        if (now < k->t_state || now - k->t_state < GPU_KEEP_PROBE_NS) return GPU_KEEP_EV_NONE;
        k->lost++; k->losses++; k->t_state = now;
        k->cool_ns = k->cool_ns ? k->cool_ns * 2 : GPU_KEEP_COOL_NS;
        k->state = k->losses >= GPU_KEEP_TRIES ? GPU_KEEP_DONE : GPU_KEEP_COOL;
        return GPU_KEEP_EV_LOST;
    case GPU_KEEP_COOL:
        if (now >= k->t_state && now - k->t_state >= k->cool_ns) k->state = GPU_KEEP_IDLE;
        return GPU_KEEP_EV_NONE;
    default:   // GPU_KEEP_DONE: until the hold shortens and holds
        return GPU_KEEP_EV_NONE;
    }
}
