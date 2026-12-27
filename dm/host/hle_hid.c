// nn::hid (controller): on the real device shared memory is read through the hid service; the host takes the current state written by the front end (Mac keyboard / controller, iOS virtual gamepad / controller).
// Generic, game-independent version: player 1 is always connected, as the handheld controller (Npad id 0x20) with DM_OPMODE=0 (handheld), otherwise as the 1P full-key controller (id 0);
// players 2..8 are full-key controllers on No2..No8 (ids 1..7), in either mode. A controller on No1..No8 is shown as a dual Joy-Con pair instead when the game supports JoyDual but not
// full-key, or as one Joy-Con when the game takes only single Joy-Cons there (pad_style); the Handheld npad stays Handheld. Players 2..8 are on No2..No8 while the front end reports a controller for them (dm_pad_players; the Mac gives each physical controller a player
// of its own, front_mac.m). A player whose npad the game does not support (SetSupportedNpadIdType) is not reported: in a one-player game it feeds player 1, otherwise it is not used.
// Six-axis sensor: one per connected controller (two for handheld), at rest lying flat, player 1's shaken side to side while the front end holds DM_BTN_SHAKE (see the six-axis section below).
// Vibration follows the player assignments through hle_haptics.c. Mouse and keyboard: not connected; the controller applet reports the connected players with player 1 selected, and leaves out those past the game's maximum.
#include "hle.h"
#include "hle_haptics.h"
#include "dm_input.h"
#include "front.h"
#include <stdatomic.h>
#include <stdbool.h>
#include <unistd.h>
#include <strings.h>
#include <pthread.h>
#include <string.h>
#include <time.h>
#include <math.h>
#include "motion_fusion.h"

// The host exposes no external Joy-Con bus accessories. GetBusHandle leaves the output untouched when no bus is available
// (SDK 20.5.21, +0x53c478 checks the reply flag before the store). NES Classics 9.1.0 polls this once per frame.
HLE_FORCE("_ZN2nn6hidbus12GetBusHandleEPNS0_9BusHandleERKjNS0_7BusTypeE", "no external controller bus handle is available",
          bool, h_hidbus_GetBusHandle, void *out, const uint32_t *id, uint32_t bus_type) {
    (void)out; (void)id; (void)bus_type;
    return false;
}

enum { NPAD_NO1 = 0, NPAD_HANDHELD = 0x20 };
enum { STYLE_FULLKEY = 1u << 0, STYLE_HANDHELD = 1u << 1, STYLE_JOYDUAL = 1u << 2, STYLE_JOYLEFT = 1u << 3, STYLE_JOYRIGHT = 1u << 4 };
// The Joy-Con 2 forms of the Joy-Con styles (Switch 2 SDKs; inferred, not documented: Nintendo Switch 2 Welcome Tour's mouse exhibits support only 0x1000 and test a controller's style
// set with 0x1004 for a pair, 0x2008 for a left and 0x4000 beside JoyRight for a right one). A Joy-Con 2 pad (dm_joy_attach with DM_JOY_2) reports them beside the plain ones, to a game
// that supports them
enum { STYLE_JOYDUAL2 = 1u << 12, STYLE_JOYLEFT2 = 1u << 13, STYLE_JOYRIGHT2 = 1u << 14 };
enum { ATTR_CONNECTED = 1u << 0, ATTR_WIRED = 1u << 1, ATTR_LEFT_CONN = 1u << 2, ATTR_LEFT_WIRED = 1u << 3, ATTR_RIGHT_CONN = 1u << 4, ATTR_RIGHT_WIRED = 1u << 5 };
// Stick direction pseudo-buttons (NpadButton 16..23): derived from the stick values, threshold about half travel
enum { STICK_THRESH = 0x4000 };
enum { JOY_HOLD_HORIZONTAL = 1 };   // nn::hid::NpadJoyHoldType, whose default is Vertical (0)
static _Atomic uint32_t g_hold_type;

// nn::hid::NpadFullKeyState / Handheld / JoyDual / JoyLeft / JoyRight share one layout (0x28)
typedef struct { int64_t sampling; uint64_t buttons; int32_t lx, ly, rx, ry; uint32_t attributes, _pad; } NpadState;
_Static_assert(sizeof(NpadState) == 0x28, "NpadState");

// Front-end publishing: the keyboard / touch path (dm_input_set), player 1's physical controller path (dm_pad_set) and each player's scripted path (script_set_player: DM_KEYS and DM_CTL)
// are separate; players 2..8 each have a physical controller path (dm_pad_set_player) and scripted path of their own. Press edges are latched until the game's next read so short presses are
// not lost. Scripted presses have their own path because a connected controller publishes its whole state on every change (a DualShock 4's sticks change all the time), which overwrote them
// on the shared one; the separate paths also keep scripted input out of DM_REC, which records the physical ones (rec_read)
static _Atomic uint64_t g_btn, g_axes, g_latch, g_sc_btn[DM_PLAYERS], g_sc_axes[DM_PLAYERS], g_sc_latch[DM_PLAYERS], g_pad_btn[DM_PLAYERS], g_pad_axes[DM_PLAYERS], g_pad_latch[DM_PLAYERS];
static _Atomic uint64_t g_peek_latch;   // presses since the last dm_input_peek (the applet's reader)
static _Atomic uint64_t g_joy_btn[DM_PLAYERS][2], g_joy_latch[DM_PLAYERS][2], g_joy_axes[DM_PLAYERS][2];   // each Joy-Con of a pad (dm_joy_set), beside the pad's merged state
static _Atomic int g_hold;              // an applet holds the input (dm_input_hold)
static _Atomic int g_stick_motion_on;
static _Atomic int64_t g_sampling = 1 << 16;   // starts high so the history entries below the newest keep positive sampling numbers
static uint64_t pack(int32_t lx, int32_t ly, int32_t rx, int32_t ry) {
    return (uint64_t)(uint16_t)lx | (uint64_t)(uint16_t)ly << 16 | (uint64_t)(uint16_t)rx << 32 | (uint64_t)(uint16_t)ry << 48;
}
// Shake (DM_BTN_SHAKE on any player 1 path): whole side-to-side cycles on the guest clock, so the controller always comes back to rest. A press starts a shake (or continues one still
// finishing), holding keeps shaking, and a release lets the current cycle finish: a tap of one frame is still one whole shake
#define SHAKE_HZ 6.0
static const uint64_t SHAKE_CYCLE_NS = (uint64_t)(1e9 / SHAKE_HZ);
static _Atomic uint64_t g_shake_t0, g_shake_end;   // the current shake's start and end; end = UINT64_MAX while held
static _Atomic int g_shake_on;
static void shake_note(void) {
    int on = ((atomic_load(&g_btn) | atomic_load(&g_sc_btn[0]) | atomic_load(&g_pad_btn[0])) & DM_BTN_SHAKE) != 0;
    if (atomic_exchange(&g_shake_on, on) == on) return;
    uint64_t t = guest_ns();
    if (on) { if (t >= atomic_load(&g_shake_end)) atomic_store(&g_shake_t0, t); atomic_store(&g_shake_end, UINT64_MAX); }
    else { uint64_t t0 = atomic_load(&g_shake_t0); atomic_store(&g_shake_end, t0 + ((t - t0) / SHAKE_CYCLE_NS + 1) * SHAKE_CYCLE_NS); }
}
void dm_input_set(uint64_t buttons, int32_t lx, int32_t ly, int32_t rx, int32_t ry) {
    uint64_t old = atomic_exchange(&g_btn, buttons); atomic_fetch_or(&g_latch, buttons & ~old); atomic_fetch_or(&g_peek_latch, buttons & ~old); atomic_store(&g_axes, pack(lx, ly, rx, ry));
    shake_note();
}
void dm_pad_set_player(int p, uint64_t buttons, int32_t lx, int32_t ly, int32_t rx, int32_t ry) {
    if (p < 0 || p >= DM_PLAYERS) return;
    uint64_t old = atomic_exchange(&g_pad_btn[p], buttons); atomic_fetch_or(&g_pad_latch[p], buttons & ~old); atomic_fetch_or(&g_peek_latch, buttons & ~old); atomic_store(&g_pad_axes[p], pack(lx, ly, rx, ry));
    if (!p) shake_note();
}
static int32_t pick(int32_t a, int32_t b);
static int32_t ax(uint64_t v, int i);
void dm_input_hold(int on) {
    if (atomic_exchange(&g_hold, on) == on) return;
    atomic_store(&g_latch, 0);   // a press made for the applet is not the game's
    for (int p = 0; p < DM_PLAYERS; p++) { atomic_store(&g_sc_latch[p], 0); atomic_store(&g_pad_latch[p], 0); for (int s = 0; s < 2; s++) atomic_store(&g_joy_latch[p][s], 0); }
}
void dm_input_peek(uint64_t *buttons, int32_t axes[4]) {
    uint64_t b = atomic_load(&g_btn) | atomic_exchange(&g_peek_latch, 0), k = atomic_load(&g_axes);
    for (int i = 0; i < 4; i++) axes[i] = ax(k, i);
    for (int p = 0; p < DM_PLAYERS; p++) {
        b |= atomic_load(&g_sc_btn[p]) | atomic_load(&g_pad_btn[p]);
        uint64_t c = atomic_load(&g_sc_axes[p]), v = atomic_load(&g_pad_axes[p]);
        for (int i = 0; i < 4; i++) axes[i] = pick(axes[i], pick(ax(c, i), ax(v, i)));
    }
    *buttons = b & 0xffffull;
}
void dm_pad_set(uint64_t buttons, int32_t lx, int32_t ly, int32_t rx, int32_t ry) { dm_pad_set_player(0, buttons, lx, ly, rx, ry); }
static void script_set_player(int p, uint64_t buttons, int32_t lx, int32_t ly, int32_t rx, int32_t ry) {
    if (p < 0 || p >= DM_PLAYERS) return;
    uint64_t old = atomic_exchange(&g_sc_btn[p], buttons); atomic_fetch_or(&g_sc_latch[p], buttons & ~old); atomic_fetch_or(&g_peek_latch, buttons & ~old); atomic_store(&g_sc_axes[p], pack(lx, ly, rx, ry));
    if (!p) shake_note();
}
static void script_set(uint64_t buttons, int32_t lx, int32_t ly, int32_t rx, int32_t ry) { script_set_player(0, buttons, lx, ly, rx, ry); }
uint64_t dm_input_samples(void) { return (uint64_t)atomic_load(&g_sampling); }
// DM_KEYS scripted input (for tests): "[p<1..8>:]seconds:key[+key][~hold seconds][*count/interval seconds],...", e.g. "8:A,12:A,15:Down~0.5,16:A+B,p2:16:A,40:A*80/2" (A every 2 s from 40 s on, 80 times). Key names A B X Y LS RS L R ZL ZR (plus the sticks LLeft LUp LRight LDown and RLeft RUp RRight RDown) Plus Minus Left Up Right Down, left stick LLeft LUp LRight LDown,
//   L<x>/<y> and R<x>/<y> = a stick tilted part way (each -1 to 1, y up: a cursor that a full tilt sweeps past its target), T<x>x<y> = a touch at normalized picture coordinates (origin top left) for the hold time, and Shake = the controller shaken for the hold time (at least one whole shake);
//   held 0.15 s by default, at most KEY_STEPS steps (counted after repeats are expanded). Goes through each player's scripted path (script_set_player), ORed with that player's physical sources, none overrides another. An optional "p<1..8>:" (or "P<1..8>:") prefix targets that player (default player 1) and marks players > 1 connected (dm_pad_script_player). Times are counted from host start.
//   An f before the time means a presented frame number ("f7600:A", and the repeat interval counts frames too): when the machine is busy seconds drift from the game's progress, frame numbers do not (used for the Zelda BotW opening route)
//   An f before the hold counts presented frames too ("f7600:A~f12"): held until 12 frames after the step's frame, and a step that begins by then follows without a release in between (the buttons
//   go straight to its state, a held touch moves instead of lifting): DM_REC writes a run as such steps, one state after the other, and a list of only such steps is applied at the
//   game's reads (keys_sync) instead of by keys_player_main. Whitespace and newlines separate steps as commas do
typedef struct { double at, hold; uint64_t btn; int32_t lx, ly, rx, ry; int frame, fhold, tap, player; float tx, ty; } key_step;   // tap: a touch at (tx, ty), normalized; fhold: hold in frames
#define KEY_STEPS (1 << 20)
static key_step *g_steps; static int g_nsteps, g_cap_steps;
static uint32_t g_keys_players;   // bit p: g_steps contains at least one step for player p + 1
static struct timespec g_keys_t0;   // shared start clock for timed multi-player threads (hid_keys_init)
static int step_add(const key_step *st) {
    if (g_nsteps >= KEY_STEPS) return 0;
    if (g_nsteps == g_cap_steps) { int cap = g_cap_steps ? g_cap_steps * 2 : 64; key_step *n = realloc(g_steps, (size_t)cap * sizeof *n); if (!n) return 0; g_steps = n; g_cap_steps = cap; }
    g_steps[g_nsteps++] = *st; return 1;
}
static void *keys_player_main(void *arg) {
    // touching: the previous step handed its finger over to this one (player 1 only); released: the frame this player's previous step released in (a frame step presses in a later
    // frame, so the game reads the release between two presses even when the replay runs late and the next step is already due: two taps of A stay two presses, not one long one)
    int pl = (int)(intptr_t)arg;
    struct timespec t0 = g_keys_t0; if (!t0.tv_sec && !t0.tv_nsec) clock_gettime(CLOCK_MONOTONIC, &t0);
    int touching = 0; int64_t released = -1;
    for (int i = 0; i < g_nsteps; i++) {
        const key_step *s = &g_steps[i]; if (s->player != pl) continue;
        for (;;) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); double el = (t.tv_sec - t0.tv_sec) + (t.tv_nsec - t0.tv_nsec) / 1e9;
                   if (s->frame ? (double)dm_guest_frame() >= s->at && (int64_t)dm_guest_frame() > released : el >= s->at) break; usleep(5000); }
        if (pl) LOG("DM_KEYS: p%d %s%.2f press %#llx (hold %.2f %s)", pl + 1, s->frame ? "frame " : "", s->at, (unsigned long long)s->btn, s->hold, s->fhold ? "frames" : "s");
        else    LOG("DM_KEYS: %s%.2f press %#llx (hold %.2f %s)", s->frame ? "frame " : "", s->at, (unsigned long long)s->btn, s->hold, s->fhold ? "frames" : "s");
        if (!pl) { if (s->tap) { dm_touch t = {0, s->tx, s->ty}; dm_touch_script(&t, 1); } else if (touching) dm_touch_script(NULL, 0); }
        script_set_player(pl, s->btn, s->lx, s->ly, s->rx, s->ry);
        uint64_t end = 0;
        if (s->fhold) { end = (s->frame ? (uint64_t)s->at : dm_guest_frame()) + (uint64_t)s->hold; while (dm_guest_frame() < end) usleep(5000); }
        else usleep((useconds_t)(s->hold * 1e6));
        // Hand over without a release only to this player's next step when it begins where this hold ends (DM_REC's consecutive states), not to one that is merely due by now
        int j = i + 1; while (j < g_nsteps && g_steps[j].player != pl) j++;
        int next = s->fhold && j < g_nsteps && g_steps[j].frame && g_steps[j].at <= (double)end;
        touching = !pl && next && s->tap;
        if (!next) { script_set_player(pl, 0, 0, 0, 0, 0); if (!pl && s->tap) dm_touch_script(NULL, 0); released = (int64_t)dm_guest_frame(); }
    }
    return NULL;
}
static void *keys_main(void *arg) { (void)arg; return keys_player_main((void *)0); }
// A list of frame steps that are all held in frames (what DM_REC writes) is not played by keys_player_main, whose threads press within 5 ms after a present, before or after the game's
// read of that frame: controller reads (fill, the touch screen, gestures) call keys_sync first, which applies on the reading thread every step due in the frame the read is in, with an
// independent cursor per player so overlapping holds never block one another. Every read in frame N then sees the state stamped on frame N, as DM_REC stamps a state with the frame of
// the reads that saw it (rec_read). A list with a step in seconds goes through keys_player_main (one thread per active player)
static _Atomic int g_sync_on; static pthread_mutex_t g_sync_mu = PTHREAD_MUTEX_INITIALIZER;
static int g_sync_next[DM_PLAYERS], g_sync_held[DM_PLAYERS];   // per player: next step index to scan; held step index + 1 (0 if none)
static void keys_sync_reset(void) { memset(g_sync_next, 0, sizeof g_sync_next); memset(g_sync_held, 0, sizeof g_sync_held); }
static int keys_framed(void) { for (int i = 0; i < g_nsteps; i++) if (!g_steps[i].frame || !g_steps[i].fhold) return 0; return g_nsteps > 0; }
// Lockstep's read clock (DM_LOCKSTEP=1): player 1's reads counted from the process start. In lockstep the game reads in the same order in every run, so a read's number is the
// game's own time, finer than a frame (Tears of the Kingdom reads twice a frame) and the same through the title menu and every load. DM_REC stamps its steps with it
// ("r<read>:<keys>~r<reads>"), and DM_KEYS plays such steps at that read
static _Atomic uint64_t g_vread; static int g_keys_reads, g_keys_fsteps;   // the DM_KEYS steps are on the read clock; a frame step was parsed (the two do not mix)
static int keys_sync_player(int p, uint64_t f) {
    for (;;) {
        if (g_sync_held[p]) {
            const key_step *s = &g_steps[g_sync_held[p] - 1]; uint64_t end = (uint64_t)s->at + (uint64_t)s->hold;
            if (end > f) return 1;
            while (g_sync_next[p] < g_nsteps && g_steps[g_sync_next[p]].player != p) g_sync_next[p]++;
            if (g_sync_next[p] < g_nsteps && g_steps[g_sync_next[p]].at <= (double)end) {   // the next step begins where this hold ends: no release (buttons go to its state, a finger moves)
                int idx = g_sync_next[p]++; const key_step *n = &g_steps[idx];
                if (!p) { if (n->tap) { dm_touch t = {0, n->tx, n->ty}; dm_touch_script(&t, 1); } else if (s->tap) dm_touch_script(NULL, 0); }
                script_set_player(p, n->btn, n->lx, n->ly, n->rx, n->ry); g_sync_held[p] = idx + 1; continue;
            }
            script_set_player(p, 0, 0, 0, 0, 0); if (!p && s->tap) dm_touch_script(NULL, 0);   // let go (a hold of 0 frames is pressed and let go before one read: the press latch hands it to that read)
            g_sync_held[p] = 0; continue;
        }
        while (g_sync_next[p] < g_nsteps && g_steps[g_sync_next[p]].player != p) g_sync_next[p]++;
        if (g_sync_next[p] >= g_nsteps) return 0;
        const key_step *s = &g_steps[g_sync_next[p]];
        if (s->at > (double)f) return 1;
        int idx = g_sync_next[p]++;
        if (!p && s->tap) { dm_touch t = {0, s->tx, s->ty}; dm_touch_script(&t, 1); }
        script_set_player(p, s->btn, s->lx, s->ly, s->rx, s->ry); g_sync_held[p] = idx + 1;
    }
}
static void keys_sync(void) {
    // Lockstep: always under the lock, so a DM_CTL press stamped under it (ctl_press) lands before or after this read's scan, never between its count and its scan
    if (!atomic_load_explicit(&g_sync_on, memory_order_acquire) && !dm_lockstep()) return;
    pthread_mutex_lock(&g_sync_mu);
    if (atomic_load_explicit(&g_sync_on, memory_order_relaxed)) {
        uint64_t f = g_keys_reads ? atomic_load(&g_vread) : dm_guest_frame(); int active = 0;
        for (int p = 0; p < DM_PLAYERS; p++) if (g_keys_players >> p & 1) active |= keys_sync_player(p, f);
        if (!active) { atomic_store(&g_sync_on, 0); LOG("DM_KEYS: the %d frame steps were played, the last let go at frame %llu", g_nsteps, (unsigned long long)f); }
    }
    pthread_mutex_unlock(&g_sync_mu);
}
// DM_KEYS and DM_CTL read these NpadButton names, and DM_REC writes them. SL/SR follow the selected side of a single Joy-Con.
static const char *const key_names[] = {
    "A", "B", "X", "Y", "LS", "RS", "L", "R", "ZL", "ZR", "Plus", "Minus", "Left", "Up", "Right", "Down",
    [26] = "SL", [27] = "SR",
};
// The keys of one step, "key[+key]" (the hold and repeat already cut off), into st; cuts spec at each '+'. Returns how many names it did not know
static int parse_keys(char *spec, key_step *st) {
    int unknown = 0;
    for (char *k = spec; k && *k;) { char *plus = strchr(k, '+'); if (plus) *plus = 0;
        int found = 0; for (size_t b = 0; b < sizeof key_names / sizeof *key_names; b++) if (key_names[b] && !strcasecmp(k, key_names[b])) { st->btn |= 1ull << b; found = 1; }
        // left stick fully pushed: LLeft LUp LRight LDown (for games that move on the map by stick only, such as Super Mario 3D World)
        static const char *const sticks[4] = {"LLeft", "LUp", "LRight", "LDown"};
        static const int sx[4] = {-32767, 0, 32767, 0}, sy[4] = {0, 32767, 0, -32767};
        for (int d = 0; d < 4; d++) if (!strcasecmp(k, sticks[d])) { if (sx[d]) st->lx = sx[d]; if (sy[d]) st->ly = sy[d]; found = 1; }
        // right stick the same way: RLeft RUp RRight RDown (camera; Super Mario Odyssey's first hint asks for it)
        static const char *const rsticks[4] = {"RLeft", "RUp", "RRight", "RDown"};
        for (int d = 0; d < 4; d++) if (!strcasecmp(k, rsticks[d])) { if (sx[d]) st->rx = sx[d]; if (sy[d]) st->ry = sy[d]; found = 1; }
        // a stick tilted part way: L<x>/<y> or R<x>/<y>, each from -1 to 1 (y up), e.g. "L-0.6/-0.4". OCTOPATH TRAVELER II's traveler selection opens a traveler's card only while
        // its quill cursor rests on them; a fully tilted stick swept the cursor past every traveler (a tilt of 0.3 is inside its dead zone)
        float fx, fy; if ((k[0] == 'L' || k[0] == 'R') && strchr(k, '/') && sscanf(k + 1, "%f/%f", &fx, &fy) == 2 && fabsf(fx) <= 1 && fabsf(fy) <= 1) {
            int32_t vx = (int32_t)lrintf(fx * 32767), vy = (int32_t)lrintf(fy * 32767);
            if (k[0] == 'L') { st->lx = vx; st->ly = vy; } else { st->rx = vx; st->ry = vy; } found = 1; }
        // a touch: T<x>x<y> with x, y normalized on the picture, origin top left ("f3000:T0.31x0.62", Super Mario Galaxy's file select in handheld mode)
        float tx, ty; if ((k[0] == 'T' || k[0] == 't') && sscanf(k + 1, "%fx%f", &tx, &ty) == 2) { st->tap = 1; st->tx = tx; st->ty = ty; found = 1; }
        if (!strcasecmp(k, "Shake")) { st->btn |= DM_BTN_SHAKE; found = 1; }   // the six-axis sensor shaken (Super Mario Odyssey's cap throw)
        if (!found) { LOG("[RED] DM_KEYS unknown key name: %s", k); unknown++; }
        k = plus ? plus + 1 : NULL; }
    return unknown;
}
static int step_cmp(const void *a, const void *b) { double x = ((const key_step *)a)->at, y = ((const key_step *)b)->at; return (x > y) - (x < y); }
// A DM_KEYS list into g_steps, in time order
static void keys_parse(const char *spec) {
    if (!g_nsteps) g_keys_players = 0;
    char *buf = strdup(spec), *save = NULL; if (!buf) return;
    int full = 0;
    for (char *tok = strtok_r(buf, ", \t\r\n", &save); tok && !full; tok = strtok_r(NULL, ", \t\r\n", &save)) {
        int pl = 0;
        if ((tok[0] == 'p' || tok[0] == 'P') && tok[1] >= '0' && tok[1] <= '9' && tok[2] == ':') {
            if (tok[1] < '1' || tok[1] > '0' + DM_PLAYERS) { LOG("[RED] DM_KEYS player out of range (1..%d): %s", DM_PLAYERS, tok); continue; }
            pl = tok[1] - '1'; tok += 3;
        }
        char *c = strchr(tok, ':'); if (!c) { LOG("[RED] DM_KEYS step lacks 'seconds:': %s", tok); continue; }
        *c = 0; int rd = (tok[0] == 'r' || tok[0] == 'R'), fr = rd || tok[0] == 'f' || tok[0] == 'F'; key_step st = {atof(tok + fr), 0.15, 0}; st.frame = fr; st.player = pl;
        if (rd ? g_keys_fsteps : fr && g_keys_reads) { LOG("[RED] DM_KEYS step %s: frame steps (f) and lockstep's read steps (r) do not mix in one script; dropped", tok); continue; }
        if (rd && !g_keys_reads) { g_keys_reads = 1; if (!dm_lockstep()) LOG("[RED] DM_KEYS: the steps are on lockstep's read clock (r<read>): they play only with DM_LOCKSTEP=1"); }
        else if (fr && !rd) g_keys_fsteps = 1;
        int rep = 1; double every = 0;
        char *r = strchr(c + 1, '*'); if (r) { *r = 0; rep = atoi(r + 1); char *sl = strchr(r + 1, '/'); every = sl ? atof(sl + 1) : 1; if (rep < 1) rep = 1; }
        char *h = strchr(c + 1, '~'); if (h) { *h = 0; st.fhold = h[1] == 'f' || h[1] == 'F' || h[1] == 'r' || h[1] == 'R'; st.hold = atof(h + 1 + st.fhold); }
        if (rd && !st.fhold) {   // a read step is held in reads (10 when not given, as a DM_CTL press): a hold in seconds would send the script to the host-timed player threads
            if (h) { LOG("[RED] DM_KEYS step %s: a read step's hold is in reads (~r<reads>); dropped", tok); continue; }
            st.fhold = 1; st.hold = 10; }
        parse_keys(c + 1, &st);
        for (int i = 0; i < rep && !full; i++) {
            key_step one = st; one.at = st.at + i * every;
            if (!step_add(&one)) { LOG("[RED] DM_KEYS: more than %d steps, the rest is dropped", KEY_STEPS); full = 1; }
            else g_keys_players |= 1u << pl;
        }
    }
    free(buf);
    // Steps run in time order, so repeated groups interleave ("290:A*200/3,291:Left*200/3,291.5:A*200/3" = A, Left, A every 3 s): they used to run in list order, one group after the
    // other, and a group listed after a long repeat waited for all of it. A stable sort keeps the listed order of steps at the same time; times and frame numbers are not comparable, so a list
    // that mixes them keeps its listed order
    int mixed = 0; for (int i = 1; i < g_nsteps; i++) mixed |= g_steps[i].frame != g_steps[0].frame;
    if (!mixed && g_nsteps > 1) mergesort(g_steps, (size_t)g_nsteps, sizeof *g_steps, step_cmp);   // stable (BSD libc), and not quadratic for long interleaved repeats
}
static void keys_connect_players(void) {
    void dm_pad_script_player(int p);
    for (int p = 1; p < DM_PLAYERS; p++) if (g_keys_players >> p & 1) dm_pad_script_player(p);
}
// DM_KEYS=@<file>: the steps are read from the file (a DM_REC recording as it is). An environment value is capped by ARG_MAX (1 MiB for arguments and environment together on macOS,
// about 26,000 recorded steps of stick play, 40 bytes each), and iOS's env.txt takes one line per switch; a relative path is from the working directory (Documents on iOS)
static char *keys_file(const char *path) {
    FILE *f = fopen(path, "rb"); if (!f) return NULL;
    char *text = NULL; size_t len = 0, cap = 0, n;
    do { if (len + 65536 + 1 > cap) { cap = cap ? cap * 2 : 1 << 20; char *t = realloc(text, cap); if (!t) { free(text); fclose(f); return NULL; } text = t; }
         n = fread(text + len, 1, cap - len - 1, f); len += n; } while (n);
    fclose(f); text[len] = 0; return text;
}
static void ctl_start(void);
static void rec_start(void);
static FILE *g_cp_rec;   // DM_CTL_REC (below, at DM_CTL)
void hid_keys_init(void) {
    const char *stick_motion = getenv("DM_STICK_MOTION");
    if (stick_motion && !strcmp(stick_motion, "1")) dm_stick_motion_set(1);
    ctl_start();
    rec_start();
    const char *e = getenv("DM_KEYS"); if (!e || !*e) return;
    if (e[0] == '@') {
        char *text = keys_file(e + 1); if (!text) { LOG("[RED] DM_KEYS: cannot read %s", e + 1); return; }
        keys_parse(text); if (g_cp_rec) { size_t n = strlen(text); fputs(text, g_cp_rec); if (n && text[n - 1] != '\n') fputc('\n', g_cp_rec); fflush(g_cp_rec); } free(text);
    } else { keys_parse(e); if (g_cp_rec) { fprintf(g_cp_rec, "%s\n", e); fflush(g_cp_rec); } }
    keys_connect_players();
    if (keys_framed()) { keys_sync_reset(); atomic_store(&g_sync_on, 1); LOG("DM_KEYS: %d steps, all in frames: applied at the game's input reads of their frames", g_nsteps); return; }
    clock_gettime(CLOCK_MONOTONIC, &g_keys_t0);
    int started = 0;
    for (int p = 0; p < DM_PLAYERS; p++) if (g_keys_players >> p & 1) {
        pthread_t th; if (!pthread_create(&th, NULL, keys_player_main, (void *)(intptr_t)p)) { pthread_detach(th); started++; }
    }
    if (started) LOG("DM_KEYS: %d steps", g_nsteps);
}

// DM_CTL in lockstep (an agent that plays): the game stops at player 1's input read and stands there holding its turn, so no other game thread runs; "run" lets it go on, to a
// read or a frame, "look <path>" to its next picture. A press lands at the read the game stands at (its next read while it runs), or where the press before it lets go, as a read step on the path a DM_KEYS
// replay takes, and DM_CTL_REC=<file> writes it as one after the DM_KEYS script the run started with: the session replays exactly with DM_KEYS=@<file>
static pthread_mutex_t g_cp_mu = PTHREAD_MUTEX_INITIALIZER; static pthread_cond_t g_cp_cv = PTHREAD_COND_INITIALIZER;
static _Atomic int g_cp_armed, g_cp_paused;   // armed: a pause or a run target is set (the read looks only then); paused: the game stands at a read
static int g_cp_req; static uint64_t g_cp_read, g_cp_frame;   // pause at the next read; at that read; at the first read of that frame
int dm_ctl_paused(void) { return atomic_load(&g_cp_paused); }
static void ctl_pause_point(uint64_t r) {   // the game thread at player 1's read r, before the read's steps are played
    if (!atomic_load_explicit(&g_cp_armed, memory_order_acquire)) return;
    pthread_mutex_lock(&g_cp_mu);
    if (g_cp_req || (g_cp_read && r >= g_cp_read) || (g_cp_frame && dm_guest_frame() >= g_cp_frame)) {
        g_cp_req = 0; g_cp_read = g_cp_frame = 0; atomic_store(&g_cp_armed, 0); atomic_store(&g_cp_paused, 1);
        LOG("DM_CTL: the game stands at read %llu, frame %llu", (unsigned long long)r, (unsigned long long)dm_guest_frame());
        while (atomic_load(&g_cp_paused)) pthread_cond_wait(&g_cp_cv, &g_cp_mu);
    }
    pthread_mutex_unlock(&g_cp_mu);
}
static void ctl_pause(void) { pthread_mutex_lock(&g_cp_mu); g_cp_req = 1; atomic_store(&g_cp_armed, 1); pthread_mutex_unlock(&g_cp_mu); }
// "run": go on; "run r<N>" / "run +r<N>": to read N (or N reads on), "run f<N>" / "run +f<N>": to the first read of frame N (or N frames on), and stand there
static int ctl_run(const char *a) {
    while (*a == ' ') a++;
    int rel = *a == '+'; if (rel) a++;
    char u = *a; if (u && u != 'r' && u != 'f') return 0;
    uint64_t n = u ? strtoull(a + 1, NULL, 10) : 0;
    pthread_mutex_lock(&g_cp_mu);
    if (u == 'r') g_cp_read = rel ? atomic_load(&g_vread) + n : n;
    if (u == 'f') g_cp_frame = rel ? dm_guest_frame() + n : n;
    if (u) atomic_store(&g_cp_armed, 1);
    atomic_store(&g_cp_paused, 0); pthread_cond_broadcast(&g_cp_cv);
    pthread_mutex_unlock(&g_cp_mu);
    return 1;
}
// "status <path>": paused, read, frame and guest clock, written whole (a temporary file renamed), so a reader never sees half of it
static void ctl_status(const char *path) {
    char tmp[1100]; snprintf(tmp, sizeof tmp, "%s.tmp", path);
    FILE *f = fopen(tmp, "w"); if (!f) { LOG("[RED] DM_CTL: cannot write the status to %s", path); return; }
    fprintf(f, "paused %d\nread %llu\nframe %llu\nguest_ns %llu\n", dm_ctl_paused(), (unsigned long long)atomic_load(&g_vread), (unsigned long long)dm_guest_frame(), (unsigned long long)guest_ns());
    fclose(f); if (rename(tmp, path)) LOG("[RED] DM_CTL: cannot write the status to %s", path);
}
// A press in lockstep: "<keys>[~r<reads>]" (hold 10 reads when not given) as a read step at read r or where the last step lets go. r = CTL_LIVE: the read the game plays it
// at first, taken under g_sync_mu, which keys_sync holds across its scan in lockstep: standing, the game is at read r before its steps are played, so a step at r plays there;
// running, read r's steps were played or wait for the lock, so the press first plays at r + 1 (a replay plays a step at its own read). Only the DM_CTL thread lets a stood
// game go on, so the paused flag holds while the press is stamped. 1: added; 0: refused (said why)
#define CTL_LIVE UINT64_MAX
static int ctl_press_at(char *line, uint64_t r) {
    key_step st = {0, 10, 0}; char *h = strchr(line, '~');
    if (h) { *h = 0; if (h[1] != 'r' && h[1] != 'R') { LOG("[RED] DM_CTL: in lockstep a hold is in reads (~r<reads>): %s", line); return 0; }
             char *e; unsigned long long n = strtoull(h + 2, &e, 10);   // whole reads: a fraction would be recorded rounded and played cut
             if (h[2] < '0' || h[2] > '9' || *e) { LOG("[RED] DM_CTL: a hold is a whole number of reads (~r<reads>): %s~%s", line, h + 1); return 0; } st.hold = (double)n; }
    char keys[1100]; snprintf(keys, sizeof keys, "%s", line);   // parse_keys cuts its text at each '+': the log and the record keep the whole combination
    if (parse_keys(keys, &st)) { LOG("[RED] DM_CTL: the press %s is dropped", line); return 0; }
    pthread_mutex_lock(&g_sync_mu);
    if (g_keys_fsteps) { pthread_mutex_unlock(&g_sync_mu); LOG("[RED] DM_CTL: the run plays frame steps (DM_KEYS f...): a read-step press does not mix with them"); return 0; }
    if (r == CTL_LIVE) r = atomic_load(&g_vread) + !dm_ctl_paused();
    double at = (double)r; if (g_nsteps) { const key_step *p = &g_steps[g_nsteps - 1]; if (p->at + p->hold > at) at = p->at + p->hold; }
    st.at = at; st.frame = st.fhold = 1; int ok = step_add(&st);
    if (ok) { g_keys_reads = 1; g_keys_players |= 1u; atomic_store_explicit(&g_sync_on, 1, memory_order_release); }   // player 1's step: keys_sync plays only the players g_keys_players names
    pthread_mutex_unlock(&g_sync_mu);
    if (!ok) { LOG("[RED] DM_CTL: more than %d steps, the press is dropped", KEY_STEPS); return 0; }
    LOG("DM_CTL: press %s at read %.0f for %.0f reads", line, at, st.hold);
    if (g_cp_rec) { fprintf(g_cp_rec, "r%.0f:%s~r%.0f,\n", at, line, st.hold); fflush(g_cp_rec); }
    return 1;
}
// DM_CTL=<file> (for driving a game step by step from a shell on the Mac, or on an iPhone by pushing a longer copy over the file in Documents: it is opened again at
// every poll and read on from the last offset, docs/agents/05-debugging.md): the host reads the lines appended to the file (polled every 100 ms) and acts on each at once:
//   "key[+key][~hold]" presses as a DM_KEYS step does (hold 0.15 s by default), "shot <path>" saves the next presented frame as a PNG (dm_gfx_shot_at), "passdump <n>" dumps the
//   render passes of the next n frames as DM_NVN_PASSDUMP does (to stderr, the run's log), "texdump <path with %d>" saves the colour targets of the next frame as DM_NVN_TEXDUMP does,
//   "env KEY=VALUE" sets a switch read at the time of use (DM_NVN_SNAPRAW for the next texdump), "cvarf <main offset> <value>" sets an Unreal float console variable
//   (hle_fpslock.c dm_ctl_cvar_f32; "cvari" an int one), "peek <address> <count>" logs that many floats of guest memory, "memdump <address> <bytes> <path>" saves guest memory
//   to a file (a buffer texture's storage, which the pass dump's tbuf lines print, holds what the GPU wrote: buffer textures are views of the pool), "texlist <NVN target>" logs the
//   registered textures of that target (2 = 3D) with storage address and block-linear layout (nvn_mtl.m dm_gfx_texlist), "texraw <serial> <path>"
//   saves a host texture's level 0 raw, every slice (a cube's six faces, a 3D texture's depth slices) (nvn_mtl.m dm_gfx_texraw), "addr <hex address>" logs what the host knows of a guest
//   address (nvn_mtl.m dm_gfx_addr_note: its memory pool, a texture's storage, a recorded GPU write, the raw memory table, a sparse pool's page), "drag <x0> <y0> <x1> <y1> [seconds=0.3]" moves one finger in a straight line between the two normalized picture
//   points over that time and lifts it (the touch screen's pans and swipes, hle_touch.c gesture_sample), "dump" logs what each guest thread waits on and the graphics wait points
//   (crash_dump_now, as the iOS app's DM_LOG_PORT dump; scripts/regress.py asks for it before stopping a hung game), "program <n>" makes oe::ExecuteProgram(n) with no parameters (a multi-program application's way between its programs, headless), "webshot <path>" saves the offline page shown as a PNG, "#…" is ignored.
//   Look at a screen, decide, press, look again: menus whose timing moves from run to run (loading) need no blind timed script
__attribute__((weak)) void mtl_hdr_set_requested(int mode) { (void)mode; }   // nvn_mtl.m; host tests without graphics stay no-ops
static void *ctl_main(void *arg) {
    const char *path = arg; long off = 0; char line[1100];
    if (getenv("DM_PREV_PROGRAM") || getenv("DM_RELAUNCH")) {   // oe::ExecuteProgram or oe::RequestToRelaunchApplication started this program in the last one's place: that program acted on what the file holds
        FILE *f0 = fopen(path, "r"); if (f0) { if (!fseek(f0, 0, SEEK_END)) off = ftell(f0); fclose(f0); }
    }
    for (;;) {
        FILE *f = fopen(path, "r");
        if (f && !fseek(f, off, SEEK_SET)) {
            while (fgets(line, sizeof line, f)) {
                size_t n = strlen(line); if (!n || line[n - 1] != '\n') break;   // a line still being written: read it next time
                off += (long)n; line[--n] = 0; if (n && line[n - 1] == '\r') line[--n] = 0;
                if (!n || line[0] == '#') continue;
                if (!strncmp(line, "amiibo ", 7)) { int dm_amiibo_scan(const char *path); dm_amiibo_scan(line + 7); continue; }
                if (!strcmp(line, "amiibo-remove")) { void dm_amiibo_remove(void); dm_amiibo_remove(); continue; }
                if (!strcmp(line, "dump")) { crash_dump_now("DM_CTL dump"); continue; }
                if (!strncmp(line, "atrace ", 7)) { void probe_atrace(uint64_t lo, uint64_t n); char *e2; uint64_t a = strtoull(line + 7, &e2, 16); probe_atrace(a, strtoull(e2, NULL, 0)); continue; }   // probe.c
                if (!strncmp(line, "program ", 8)) { void dm_oe_execute(int index, const void *param, size_t n); LOG("DM_CTL: oe::ExecuteProgram(%d)", atoi(line + 8)); dm_oe_execute(atoi(line + 8), NULL, 0); continue; }
                if (!strncmp(line, "webshot ", 8)) { void front_web_shot(const char *path); front_web_shot(line + 8); continue; }
                if (!strncmp(line, "shot ", 5)) { dm_gfx_shot_at(1, line + 5); LOG("DM_CTL: screenshot of the next frame → %s", line + 5); continue; }
                if (!strncmp(line, "texlist ", 8)) { void dm_gfx_texlist(int target); dm_gfx_texlist(atoi(line + 8)); continue; }
                if (!strcmp(line, "restop")) { void dm_gfx_restop(void); dm_gfx_restop(); continue; }   // what the residency set holds (nvn_mtl.m res_top)
                if (!strcmp(line, "memtrim")) { void dm_gfx_memtrim(void); dm_gfx_memtrim(); continue; }   // a memory pressure trim at the next submission, as a warn asks on iOS (nvn_mtl.m mem_trim)
                if (!strncmp(line, "addr ", 5)) { void dm_gfx_addr_note(uint64_t a, char *note, size_t n); char note[600]; uint64_t a = strtoull(line + 5, NULL, 16);   // what the host knows of a guest address
                    dm_gfx_addr_note(a, note, sizeof note); LOG("DM_CTL: addr %#llx:%s", (unsigned long long)a, note[0] ? note : " nothing known"); continue; }
                if (!strncmp(line, "texraw ", 7)) { void dm_gfx_texraw(uint64_t serial, const char *path); char *e2; uint64_t s = strtoull(line + 7, &e2, 10); while (*e2 == ' ') e2++; dm_gfx_texraw(s, e2); continue; }
                if (!strncmp(line, "bufsnap ", 8)) {   // bufsnap <shader key> <hex address> <bytes> <path>: guest memory as the GPU left it right after that shader's next dispatch (nvn_mtl.m dm_gfx_bufsnap)
                    void dm_gfx_bufsnap(const char *key, uint64_t a, size_t n, const char *path); char key[32] = {0}, path[512] = {0}; unsigned long long a = 0, n = 0;
                    if (sscanf(line + 8, "%31s %llx %lli %511s", key, &a, &n, path) == 4) dm_gfx_bufsnap(key, a, (size_t)n, path); else LOG("DM_CTL: bufsnap <shader key> <hex address> <bytes> <path>"); continue; }
                if (!strncmp(line, "peek ", 5)) { void dm_ctl_peek(uint64_t a, int n); char *e2; uint64_t a = strtoull(line + 5, &e2, 16); dm_ctl_peek(a, (int)strtol(e2, NULL, 0)); continue; }
                if (!strncmp(line, "memdump ", 8)) { void dm_ctl_memdump(uint64_t a, uint64_t n, const char *path); char *e2, *e3; uint64_t a = strtoull(line + 8, &e2, 16), n = strtoull(e2, &e3, 0);
                                                     while (*e3 == ' ') e3++; dm_ctl_memdump(a, n, e3); continue; }
                if (!strncmp(line, "cvari ", 6)) { void dm_ctl_cvar_i32(uint64_t off, int32_t v); char *e2; uint64_t off = strtoull(line + 6, &e2, 16); dm_ctl_cvar_i32(off, (int32_t)strtol(e2, NULL, 0)); continue; }
                if (!strncmp(line, "cvarf ", 6)) { void dm_ctl_cvar_f32(uint64_t off, float v); char *e2; uint64_t off = strtoull(line + 6, &e2, 16); dm_ctl_cvar_f32(off, strtof(e2, NULL)); continue; }
                if (!strncmp(line, "env ", 4)) { char *eq = strchr(line + 4, '='); if (eq) { *eq = 0;
                                                     if (!strcmp(line + 4, "DM_HDR")) { int m = !strcmp(eq + 1, "1") ? 1 : !strcmp(eq + 1, "2") ? 2 : 0; mtl_hdr_set_requested(m); LOG("DM_CTL: env DM_HDR=%d", m); continue; }
                                                     setenv(line + 4, eq + 1, 1); LOG("DM_CTL: env %s=%s", line + 4, eq + 1);
                                                     if (!strncmp(line + 4, "DM_IMU_", 7) || !strcmp(line + 4, "DM_SIX_DELAY")) { void imu_env_reread(void); imu_env_reread(); } } continue; }   // the IMU's switches are read again
                if (!strncmp(line, "texdump ", 8)) { void dm_gfx_texdump_next(const char *path); dm_gfx_texdump_next(line + 8); LOG("DM_CTL: colour targets of the next frame → %s (as DM_NVN_TEXDUMP)", line + 8); continue; }
                if (!strncmp(line, "passdump ", 9)) { void dm_gfx_passdump_next(long n); dm_gfx_passdump_next(atol(line + 9)); LOG("DM_CTL: passes of the next %ld frames (as DM_NVN_PASSDUMP)", atol(line + 9)); continue; }
                if (!strncmp(line, "drag ", 5)) {   // one finger, a step every 8 ms
                    if (dm_lockstep()) { LOG("[RED] DM_CTL drag: host-timed, not exact in lockstep and not recorded; a touch press (T<x>x<y>~r<reads>) is"); continue; }
                    float x0, y0, x1, y1, s = 0.3f; if (sscanf(line + 5, "%f %f %f %f %f", &x0, &y0, &x1, &y1, &s) < 4) { LOG("[RED] DM_CTL drag wants x0 y0 x1 y1 [seconds]"); continue; }
                    int n = (int)(s / 0.008f); if (n < 2) n = 2;
                    LOG("DM_CTL: drag (%.3f,%.3f) → (%.3f,%.3f) over %.2f s", x0, y0, x1, y1, s);
                    for (int i = 0; i <= n; i++) { dm_touch t = {0, x0 + (x1 - x0) * (float)i / (float)n, y0 + (y1 - y0) * (float)i / (float)n}; dm_touch_script(&t, 1); usleep((useconds_t)(s * 1e6f / (float)n)); }
                    dm_touch_script(NULL, 0); continue;
                }
                if (!strcmp(line, "pause") || !strncmp(line, "run", 3) || !strncmp(line, "look ", 5) || !strncmp(line, "status ", 7) || dm_lockstep()) {   // lockstep's agent control
                    if (!strncmp(line, "status ", 7)) { ctl_status(line + 7); continue; }
                    if (!dm_lockstep()) { LOG("[RED] DM_CTL %s: wants DM_LOCKSTEP=1", line); continue; }
                    if (!strcmp(line, "pause")) { ctl_pause(); continue; }
                    if (!strncmp(line, "look ", 5)) { dm_gfx_shot_at(1, line + 5); ctl_run("+f1"); LOG("DM_CTL: look: the next frame → %s, then stand", line + 5); continue; }
                    if (!strncmp(line, "run", 3) && (!line[3] || line[3] == ' ')) { if (!ctl_run(line + 3)) LOG("[RED] DM_CTL: run [r<read> | +r<reads> | f<frame> | +f<frames>]: %s", line); continue; }
                    if (line[0] == 'P' && line[1] >= '2' && line[1] <= '0' + DM_PLAYERS && line[2] == ' ') {   // P<n> <keys>: a timed press, not a read step
                        LOG("[RED] DM_CTL: presses for player %c are not exact in lockstep; agent control drives player 1", line[1]); continue; }
                    ctl_press_at(line, CTL_LIVE); continue;
                }
                key_step st = {0, 0.15, 0}; char *h = strchr(line, '~'); if (h) { *h = 0; st.hold = atof(h + 1); }
                if (line[0] == 'P' && line[1] >= '2' && line[1] <= '0' + DM_PLAYERS && line[2] == ' ') {   // P<n> <keys>: player n's controller, for games that need a second player (Orbitals)
                    void dm_pad_script_player(int p); int p = line[1] - '1'; dm_pad_script_player(p);
                    parse_keys(line + 3, &st);
                    LOG("DM_CTL: player %d press %#llx (hold %.2f s)", p + 1, (unsigned long long)st.btn, st.hold);
                    script_set_player(p, st.btn, st.lx, st.ly, st.rx, st.ry); usleep((useconds_t)(st.hold * 1e6)); script_set_player(p, 0, 0, 0, 0, 0);
                    continue;
                }
                parse_keys(line, &st);
                LOG("DM_CTL: press %#llx (hold %.2f s)", (unsigned long long)st.btn, st.hold);
                if (st.tap) { dm_touch t = {0, st.tx, st.ty}; dm_touch_script(&t, 1); }
                script_set(st.btn, st.lx, st.ly, st.rx, st.ry); usleep((useconds_t)(st.hold * 1e6)); script_set(0, 0, 0, 0, 0);
                if (st.tap) dm_touch_script(NULL, 0);
            }
        }
        if (f) fclose(f);
        usleep(100000);
    }
    return NULL;
}
static void ctl_start(void) {
    const char *rec = getenv("DM_CTL_REC");
    if (rec && *rec) { if (!dm_lockstep()) LOG("[RED] DM_CTL_REC wants DM_LOCKSTEP=1"); else if (!(g_cp_rec = fopen(rec, "w"))) LOG("[RED] DM_CTL_REC: cannot write %s", rec);
                       else LOG("DM_CTL_REC: the run's DM_KEYS script and every DM_CTL press as read steps → %s", rec); }
    const char *e = getenv("DM_CTL"); if (!e || !*e) return;
    pthread_t th; if (!pthread_create(&th, NULL, ctl_main, strdup(e))) { pthread_detach(th); LOG("DM_CTL: reading key presses and screenshot requests from %s", e); }
}

// Handheld mode with player 1's controller off the console (rails_want_off): on No1, as in console mode, while the console mode, the screen and touch stay handheld
static _Atomic uint32_t g_rails_off;
static int on_rails(void) { return dm_opmode() == 0 && !atomic_load(&g_rails_off); }
static uint32_t connected_id(void) { return on_rails() ? NPAD_HANDHELD : NPAD_NO1; }
uint32_t hle_hid_connected_npad(void) { return connected_id(); }   // nfp's NFC device sits on player 1's controller (hle_sdk16.c)
// The logical seat (player index 0..7, or a split pair's second half) sitting on each docked npad No1..No8 (one nibble per npad id): player n on No n until the game swaps two
// (SwapNpadAssignment) or a split pair's second half has No n (seats_settle). Everything else in this file is keyed by logical seat / player, so buttons, sensors, motors, Joy-Con
// assignment mode and player lights move with the controller. The upper 32 bits: the second half of a split pair on each npad, 8 | its pad's player index, 0 for none; the seat below
// such an npad is one without a controller. A player 1 on Handheld has no swap (No1 stays empty)
#define SEATS_HOME 0x76543210ull
#define SEATS_PADS 0xfull          // seats_trade: the controllers alone, or with the halves on those npads
#define SEATS_ALL 0xf0000000full
_Static_assert(DM_PLAYERS == 8, "g_seats stores 8 3-bit player indices in nibbles");
static _Atomic uint64_t g_seats = SEATS_HOME;
static int seat_player(uint32_t id) { return (int)(atomic_load(&g_seats) >> (4 * id) & 7u); }   // id < DM_PLAYERS
static uint32_t seat_find(uint64_t s, int p) {
    for (uint32_t id = 0; id < DM_PLAYERS; id++) if ((int)(s >> (4 * id) & 7u) == p) return id;
    return (uint32_t)p;
}
static uint32_t player_seat(int p) { return seat_find(atomic_load(&g_seats), p); }
static uint64_t seats_trade(uint64_t s, uint32_t a, uint32_t b, uint64_t what) { uint64_t d = (s >> (4 * a) ^ s >> (4 * b)) & what; return s ^ d << (4 * a) ^ d << (4 * b); }
uint32_t dm_player_npad(int p) { return p <= 0 && on_rails() ? NPAD_HANDHELD : player_seat(p < 0 ? 0 : p); }
// The players with a controller (bit p = player p + 1, from the front end's dm_pad_players; player 1 always) and the npads the game supports (bit id for No1..No8, bit 8
// Handheld, bit 9 Other: all of them until SetSupportedNpadIdType, as the hid service starts)
static _Atomic uint32_t g_players = 1, g_ids_supported = 0x3ff;
// The players the controller applet left out (ctrl_support): those past the game's playerCountMax when it last opened, and whether that maximum was one. On a Switch the
// applet leaves no more controllers connected than the game takes; here such a player is not reported, as one on an npad the game does not support
static _Atomic uint32_t g_benched, g_bench_one;
static uint32_t id_bit(uint32_t id) { return id < DM_PLAYERS ? 1u << id : id == NPAD_HANDHELD ? 1u << 8 : id == 0x10 ? 1u << 9 : 0; }
static int reported(int p) {
    if (p == 0) return seat_player(NPAD_NO1) == 0 || (atomic_load(&g_ids_supported) & id_bit(player_seat(0))) != 0;
    return atomic_load(&g_players) >> p & 1 && atomic_load(&g_ids_supported) & id_bit(player_seat(p)) && !(atomic_load(&g_benched) >> p & 1);
}
// Players with a controller that the game does not see: their npad is not supported, or the controller applet left them out. A one-player game (no npad past No1 supported, or
// an applet opened for one player) gets them as player 1, so any controller plays it; in a game for fewer players than are connected (a fifth controller in a four-player game)
// they are not used, as on the Switch, where the system does not connect them
static uint32_t unsupported_players(void) {
    uint32_t m = 0; for (int p = 1; p < DM_PLAYERS; p++) if (atomic_load(&g_players) >> p & 1 && !reported(p)) m |= 1u << p;
    return m;
}
static int one_player(void) { return !(atomic_load(&g_ids_supported) & ((1u << DM_PLAYERS) - 2)); }
static uint32_t merged_players(void) { return one_player() ? unsupported_players() : atomic_load(&g_bench_one) ? atomic_load(&g_benched) & atomic_load(&g_players) : 0; }
static uint32_t pad_sources(int p) {
    if (p == 0) return 1u | merged_players();
    return (unsigned)p < DM_PLAYERS ? 1u << p : 0;
}
static int player_of(uint32_t id) {   // the reported player on npad id; -1 when none
    if (id == NPAD_HANDHELD) return on_rails() ? 0 : -1;
    if (id >= DM_PLAYERS || (id == NPAD_NO1 && on_rails())) return -1;
    int p = seat_player(id);
    return reported(p) ? p : -1;
}
// Joy-Cons as devices (dm_joy_attach, dm_joy_set): a pad that holds Joy-Cons is shown to the game in the way the game asked for. Docked (console mode):
// - Physical pair topology (g_pair_split, bit p): whether pad p's L + R pair is split across two npads (pad p's own and split_npad(p)).
// - Per-npad assignment mode (g_npad_single, bit npad_single_bit): 0 Dual, 1 Single (NpadJoyAssignmentMode). A single Joy-Con (lone or half of a split pair) in Single mode shows as
//   JoyLeft / JoyRight when supported; in Dual mode (or when only JoyDual is supported, e.g. Switch Sports Resort's 0x6 lobby) it shows as JoyDual with only its own half connected,
//   its own stick and rail buttons, and stays Dual when styles widen to include JoyLeft / JoyRight until the game assigns it single (SetNpadJoyAssignmentModeSingle) or opens the
//   controller applet. A game that supports neither its single style nor JoyDual falls back to KIND_PAD (merged state). In handheld mode player 1 is on Handheld until the controller applet takes it off the console (rails_want_off).
enum { KIND_NONE = 0, KIND_PAD, KIND_DUAL, KIND_LEFT, KIND_RIGHT };
typedef struct { int pad, kind, half; } npad_ref;   // half: the second half of the pad's split pair, on an npad of its own
static _Atomic uint32_t g_joy_sides[DM_PLAYERS];
static _Atomic uint32_t g_joy_two[DM_PLAYERS];   // the pad's Joy-Cons are Joy-Con 2s (DM_JOY_2)
static _Atomic uint32_t g_joy_color[DM_PLAYERS][2][3];   // each Joy-Con's body, buttons and accent (dm_joy_colors): R | G << 8 | B << 16 | 1 << 24, 0 when not known
static _Atomic uint32_t g_joy_paired[DM_PLAYERS];   // the pad has held both Joy-Cons since it last held none or an intentional SL+SR split (six_stream: a lost half lies flat)
static _Atomic uint32_t g_joy_reported[DM_PLAYERS];   // bit side: that Joy-Con has reported its own motion since it was attached (joy_own)
static _Atomic uint32_t g_pair_split;                // bit p: pad p's L + R pair is split into two npads
static _Atomic uint32_t g_npad_single;               // bit p: pad p's NpadJoyAssignmentMode is Single (1) vs Dual (0); bit 8 + p: that of its split pair's second half
#define SINGLE_BOTH(p) (0x101u << (p))
static _Atomic uint32_t g_single_keep[DM_PLAYERS];   // for a split pair on pad p: 1 left stays on pad p's seat, 2 right stays, 0 default (left)
static _Atomic uint32_t g_styles_supported = 0xffffffffu;   // SetSupportedNpadStyleSet; read by the input threads too (npad_resolve, pad_style)
// The styles the game supports for pad p's Joy-Cons: a Joy-Con 2 style counts as its plain one
static uint32_t joy_supported(int p) { uint32_t s = atomic_load(&g_styles_supported); if (p >= 0 && p < DM_PLAYERS && atomic_load(&g_joy_two[p])) s |= (s >> 10 & (STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT)); return s; }
static int joy_active(int p) { return p >= 0 && p < DM_PLAYERS && atomic_load(&g_joy_sides[p]) && !(p == 0 && on_rails()); }
// A pair the game split stays split into two npads while the game supports JoyLeft + JoyRight or JoyDual (so returning to 0x6 between sports keeps both players apart)
static int joy_split(int p) {
    if (atomic_load(&g_joy_sides[p]) != 3 || !(atomic_load(&g_pair_split) >> p & 1)) return 0;
    uint32_t s = joy_supported(p);
    return (s & (STYLE_JOYLEFT | STYLE_JOYRIGHT)) == (STYLE_JOYLEFT | STYLE_JOYRIGHT) || (s & STYLE_JOYDUAL) != 0;
}
// The npad the second half of pad p's split pair is on; -1 for none. seats_settle chose it when the pair was split, and it stays that Joy-Con's (SetNpadJoyAssignmentModeSingle told
// the game its id) while others come and go: until the pair is one controller again, one of its Joy-Cons leaves, the game swaps npads or no longer supports it
static int split_npad(int p) {
    uint32_t s = (uint32_t)(atomic_load(&g_seats) >> 32);
    for (uint32_t id = 0; id < DM_PLAYERS; id++) if ((s >> (4 * id) & 15u) == (8u | (uint32_t)p)) return atomic_load(&g_ids_supported) & id_bit(id) ? (int)id : -1;
    return -1;
}
static int half_on(uint64_t s, uint32_t id) {   // the pad whose split pair has its second half on npad id; -1 for none, or while the pair counts as one (handheld mode, a game without Joy-Con styles)
    uint32_t h = (uint32_t)(s >> (32 + 4 * id)) & 15u; int p = (int)(h & 7u);
    return h & 8u && joy_active(p) && joy_split(p) ? p : -1;
}
static npad_ref npad_resolve(uint32_t id) {
    npad_ref r = {-1, KIND_NONE, 0};
    int pl = player_of(id);
    if (pl >= 0) {
        r.pad = pl; r.kind = KIND_PAD;
        if (joy_active(pl)) {
            uint32_t s = atomic_load(&g_joy_sides[pl]), sup = joy_supported(pl);
            if (s == 3) r.kind = joy_split(pl) ? (atomic_load(&g_single_keep[pl]) == 2 ? KIND_RIGHT : KIND_LEFT) : (sup & STYLE_JOYDUAL ? KIND_DUAL : KIND_PAD);
            else {
                uint32_t ss = s == 1 ? STYLE_JOYLEFT : STYLE_JOYRIGHT;
                r.kind = (sup & (ss | STYLE_JOYDUAL)) ? (s == 1 ? KIND_LEFT : KIND_RIGHT) : KIND_PAD;
            }
        }
    } else if (id < DM_PLAYERS && !(id == NPAD_NO1 && on_rails()) && atomic_load(&g_ids_supported) & id_bit(id)) {   // the other half of a split pair
        int p = half_on(atomic_load(&g_seats), id);
        if (p >= 0) { r.pad = p; r.half = 1; r.kind = atomic_load(&g_single_keep[p]) == 2 ? KIND_LEFT : KIND_RIGHT; }
    }
    return r;
}
static uint32_t npad_single_bit(npad_ref r, uint32_t id) { return 1u << (r.half ? 8 + r.pad : seat_player(id)); }   // id < DM_PLAYERS
// The style of a whole controller (KIND_PAD: the keyboard, a Pro-like pad, a Joy-Con pair the game supports no Joy-Con style for): Handheld on the Handheld npad, full-key elsewhere.
// The hid service connects a controller only in a style the game supports (SetSupportedNpadStyleSet), and games test the style before anything else: Nintendo Switch Sports Resort
// supports Handheld | JoyDual (0x6) in its lobby (main+0xa9e940), and its player check (main+0x58d0f0) found no player 1 on a full-key No1, so it opened the controller applet
// again every frame (main+0x3f9d264), 7,162 times in 3 minutes. On No1..No8 (docked, and players 2..8 in handheld mode), a full-key controller the game does not support is shown as a
// JoyDual pair instead, the supported style that has all its buttons and both sticks. When the game takes only single Joy-Cons, use JoyRight first (it has the controller's own
// A / B / X / Y), then JoyLeft. A game with none of these styles keeps full-key. The Handheld npad stays Handheld.
static uint32_t pad_style(uint32_t id) {
    if (id == NPAD_HANDHELD) return STYLE_HANDHELD;
    uint32_t s = atomic_load(&g_styles_supported);
    if (s & STYLE_FULLKEY) return STYLE_FULLKEY;
    if (s & STYLE_JOYDUAL) return STYLE_JOYDUAL;
    if (s & STYLE_JOYRIGHT) return STYLE_JOYRIGHT;
    if (s & STYLE_JOYLEFT) return STYLE_JOYLEFT;
    return STYLE_FULLKEY;
}
static int single_joy_style(uint32_t style) { return style == STYLE_JOYLEFT || style == STYLE_JOYRIGHT; }
static uint32_t kind_style(npad_ref r, uint32_t id) {
    uint32_t two = r.pad >= 0 && r.pad < DM_PLAYERS && atomic_load(&g_joy_two[r.pad]) ? atomic_load(&g_styles_supported) : 0;
    if (r.kind == KIND_LEFT || r.kind == KIND_RIGHT) {
        uint32_t sup = joy_supported(r.pad);
        uint32_t ss = r.kind == KIND_LEFT ? STYLE_JOYLEFT : STYLE_JOYRIGHT;
        uint32_t ss2 = r.kind == KIND_LEFT ? STYLE_JOYLEFT2 : STYLE_JOYRIGHT2;
        int single = id < DM_PLAYERS && (atomic_load(&g_npad_single) & npad_single_bit(r, id));
        if ((sup & ss) && (single || !(sup & STYLE_JOYDUAL))) return ss | (two & ss2);
        return STYLE_JOYDUAL | (two & STYLE_JOYDUAL2);
    }
    switch (r.kind) {
    case KIND_PAD: return pad_style(id);
    case KIND_DUAL: return STYLE_JOYDUAL | (two & STYLE_JOYDUAL2);
    default: return 0;
    }
}
static uint32_t style_of(uint32_t id) { return kind_style(npad_resolve(id), id); }
static int32_t ax(uint64_t v, int i) { return (int16_t)(v >> (16 * i)); }
static int32_t pick(int32_t a, int32_t b) { return (a < 0 ? -a : a) >= (b < 0 ? -b : b) ? a : b; }   // whichever of two sources is deflected more

// Style update events bound per npad (BindNpadStyleSetUpdateEvent; slots No1..No8 by id, then Handheld): the hid service signals an npad's event when its controller comes,
// goes or changes kind, which here is whenever the npad's style (style_of) changes. styles_sync is the one place that does it: everything a style depends on calls it after its
// change (the players and their Joy-Cons, the console mode, the ids and styles the game supports, its Joy-Con assignment), and it signals each npad whose style is no longer
// the one the game was last told (g_style_told: by a signal, or by the bind, which reads the style). The front end reports from its own thread, where an event cannot be bound,
// so only a bound one is signalled (one the game destroyed is not bound any more). The lock keeps two reports from leaving a stale style in the table
enum { STYLE_SLOTS = DM_PLAYERS + 1 };
static void *g_style_ev[STYLE_SLOTS];
static uint32_t g_style_told[STYLE_SLOTS];
static pthread_mutex_t g_style_lock = PTHREAD_MUTEX_INITIALIZER;
// Physical pad slots backing a whole pad shown as JoyLeft or JoyRight. A change of assignment retires the old rumble before the style event.
// Keep this separate from the style last told to each npad: binding an event can update that style without changing the vibration assignment.
static uint32_t g_single_joy_rumble[2];
// Who sits where (g_seats), brought up to date with the controllers connected, the splits and the npads the game supports; players: the pads with a controller (dm_pad_players calls it
// just before it shows them to the game). Whoever is on an npad stays there. A pad that joins (or that the controller applet left out before) goes to its own npad, or when that is
// taken (by a split pair's second half) to the lowest free one the game supports. The second half of a new split takes the lowest free one, and so does a half or a pad off its own npad
// whose npad the game stops supporting. The pads of home go back to their own npad if it is free and supported (the controller applet numbers the players anew). Runs with g_style_lock held
static uint32_t g_seated = 1;
static int npad_free(uint64_t s, uint32_t here, uint32_t among) {   // the lowest npad of the set without a pad (of here) or a second half; -1 for none
    for (uint32_t id = 0; id < DM_PLAYERS; id++) if (among >> id & 1 && !(here >> (s >> (4 * id) & 7u) & 1) && half_on(s, id) < 0) return (int)id;
    return -1;
}
static int seats_settle(uint32_t players, uint32_t benched, uint32_t home) {   // returns whether someone moved
    uint32_t sup = atomic_load(&g_ids_supported) & 0xff, now = (players & ~benched) | 1u;
    uint64_t was = atomic_load(&g_seats), s;
    do {
        uint32_t here = now & g_seated; s = was;
        for (int p = 1; p < DM_PLAYERS; p++) if (now >> p & 1) {
            uint32_t at = seat_find(s, p); int joins = !(here >> p & 1), to = npad_free(s, here, (joins ? ~0u : home & sup) & 1u << p);
            if (to < 0 && (joins || (at != (uint32_t)p && !(sup >> at & 1)))) to = npad_free(s, here, sup);
            if (to < 0 && joins) to = npad_free(s, here, 0xff);
            if (to >= 0) s = seats_trade(s, at, (uint32_t)to, SEATS_PADS);
            here |= 1u << p;
        }
        for (int p = 0; p < DM_PLAYERS; p++) if (joy_active(p) && joy_split(p)) {
            int at = -1; for (uint32_t id = 0; id < DM_PLAYERS; id++) if (half_on(s, id) == p) at = (int)id;
            int pad_there = at >= 0 && here >> (s >> (4 * at) & 7u) & 1;
            if (at >= 0 && !pad_there && sup >> at & 1) continue;
            int to = npad_free(s, here, sup);
            if (at >= 0 && (to >= 0 || pad_there)) s &= ~(15ull << (32 + 4 * at));
            if (to >= 0) s = (s & ~(15ull << (32 + 4 * to))) | (8ull | (uint64_t)p) << (32 + 4 * to);
        }
        if (s == was) break;
    } while (!atomic_compare_exchange_weak(&g_seats, &was, s));
    g_seated = now;
    return s != was;
}
static int seats_sync(uint32_t home) {
    pthread_mutex_lock(&g_style_lock);
    int moved = seats_settle(atomic_load(&g_players), atomic_load(&g_benched), home);
    pthread_mutex_unlock(&g_style_lock);
    return moved;
}
static void bench_clear(uint32_t clear_mask) {   // unbench pads after moving them off any npad a split half took
    pthread_mutex_lock(&g_style_lock);
    uint32_t b = atomic_load(&g_benched);
    if (b & clear_mask) {
        seats_settle(atomic_load(&g_players), b & ~clear_mask, 0);
        atomic_fetch_and(&g_benched, ~clear_mask);
    }
    pthread_mutex_unlock(&g_style_lock);
}
static int style_slot(uint32_t id) { return id < DM_PLAYERS ? (int)id : id == NPAD_HANDHELD ? DM_PLAYERS : -1; }
static void styles_sync(void) {
    pthread_mutex_lock(&g_style_lock);
    seats_settle(atomic_load(&g_players), atomic_load(&g_benched), 0);
    uint32_t changed = 0, single_joy_rumble[2] = {0};
    for (int i = 0; i < STYLE_SLOTS; i++) {
        uint32_t id = i < DM_PLAYERS ? (uint32_t)i : NPAD_HANDHELD;
        npad_ref ref = npad_resolve(id);
        uint32_t st = kind_style(ref, id);
        if (ref.kind == KIND_PAD && single_joy_style(st)) single_joy_rumble[st == STYLE_JOYRIGHT] |= pad_sources(ref.pad);
        if (st == g_style_told[i]) continue;
        g_style_told[i] = st;
        changed |= 1u << i;
    }
    uint32_t reset = (single_joy_rumble[0] ^ g_single_joy_rumble[0]) | (single_joy_rumble[1] ^ g_single_joy_rumble[1]);
    memcpy(g_single_joy_rumble, single_joy_rumble, sizeof g_single_joy_rumble);
    for (int p = 0; p < DM_PLAYERS; p++) if (reset >> p & 1) dm_haptics_clear(p);
    for (int i = 0; i < STYLE_SLOTS; i++) if ((changed >> i & 1) && g_style_ev[i]) hle_signal_bound_system_event(g_style_ev[i]);
    pthread_mutex_unlock(&g_style_lock);
}
// The console mode changed (dm_set_opmode): player 1 moves between Handheld and No1 (connected_id), as taking the Joy-Cons off the console's rails or putting them back does,
// and Joy-Cons held as devices stop or start being npads of their own (joy_active). Hades II, sent to Handheld by the controller applet in handheld mode, kept reading that
// npad, empty once docked, and took no input again (GitHub issue #2143)
// The npad of one Joy-Con of player p's pad (dm_input.h): follows game splits and SwapNpadAssignment
uint32_t dm_joy_npad(int p, int side) {
    if (p >= 0 && p < DM_PLAYERS && joy_active(p) && joy_split(p) && side != (atomic_load(&g_single_keep[p]) == 2)) {
        int q = split_npad(p);
        if (q >= 0) return (uint32_t)q;
    }
    return dm_player_npad(p);
}
static int seats_home(void) {   // player 1 back on No1, trading places with whoever is there; every other player stays. Returns whether player 1 was elsewhere
    uint64_t s = atomic_load(&g_seats), n;
    do n = seats_trade(s, NPAD_NO1, seat_find(s, 0), SEATS_ALL); while (n != s && !atomic_compare_exchange_weak(&g_seats, &s, n));
    return n != s;
}
// A game that swapped npads and then lost No1's controller (or dropped player 1's swapped npad from supported ids): player 1 returns to No1, which is never left empty
static void seats_check(void) {
    if (player_seat(0) != NPAD_NO1 && !on_rails() && (npad_resolve(NPAD_NO1).kind == KIND_NONE || !reported(0)) && seats_home()) {
        LOG("hid: No1 or player 1's swapped seat was left empty: player 1 back on No1");
        styles_sync();
    }
}
void dm_hid_opmode_changed(void) { atomic_store(&g_rails_off, 0); if (dm_opmode() == 0) seats_home(); styles_sync(); }
static void rails_set(int off) {
    if (off && dm_opmode() != 0) return;   // only handheld mode has rails
    if ((int)atomic_exchange(&g_rails_off, (uint32_t)off) == off) return;
    if (!off) seats_home();
    LOG("hid: player 1's controller %s", off ? "off the console: on No1" : "back on the console: on Handheld");
    styles_sync();
}
// The styles a controller on No1 can take, and whether the game takes one there
#define STYLES_OFF_RAILS (STYLE_FULLKEY | STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT | STYLE_JOYDUAL2 | STYLE_JOYLEFT2 | STYLE_JOYRIGHT2)
static int no1_supported(void) { return (atomic_load(&g_styles_supported) & STYLES_OFF_RAILS) && (atomic_load(&g_ids_supported) & id_bit(NPAD_NO1)); }
// The controller applet in handheld mode: Handheld is a choice only in single mode (ControllerSupportArg's enableSingleMode, byte 5) and when the game supports that style.
// For any other request the applet has the player take the Joy-Cons off the console, so player 1 plays on No1 in a style the game supports. Answering Handheld all the same made
// Clubhouse Games 51's Mosaic Mode, which wants a single Joy-Con per console, open the applet again every 3 seconds. The next request that takes Handheld puts them back
static int rails_want_off(const int8_t *arg) {
    return arg && dm_opmode() == 0 && !(arg[5] && (atomic_load(&g_styles_supported) & STYLE_HANDHELD)) && no1_supported();
}
// SwapNpadAssignment: the controllers on two docked npads trade places
static void npad_swap(uint32_t a, uint32_t b) {
    if (a >= DM_PLAYERS || b >= DM_PLAYERS || a == b || on_rails()) return;
    uint64_t s = atomic_load(&g_seats), n;
    do n = seats_trade(s, a, b, SEATS_ALL); while (!atomic_compare_exchange_weak(&g_seats, &s, n));
    LOG("hid: swap npads %u and %u: seat %u on No%u, seat %u on No%u", a, b, (uint32_t)(n >> (4 * a) & 0xf) + 1, a + 1, (uint32_t)(n >> (4 * b) & 0xf) + 1, b + 1);
    styles_sync();
}
static void split_end(int p) {   // pad p's pair is not split any more: its second npad is free
    atomic_fetch_and(&g_pair_split, ~(1u << p));
    uint64_t s = atomic_load(&g_seats), n;
    do {
        n = s;
        for (uint32_t id = 0; id < DM_PLAYERS; id++) if ((n >> (32 + 4 * id) & 15u) == (8u | (uint32_t)p)) n &= ~(15ull << (32 + 4 * id));
    } while (n != s && !atomic_compare_exchange_weak(&g_seats, &s, n));
}
static int joy_assign(uint32_t id, int single, int keep);
// A pair the game split (single assignment) joins back when L on its left Joy-Con and R on its right one are held together (without rail buttons): immediately while the game
// has L/R assignment mode on (StartLrAssignmentMode, when the game supports JoyDual), or after JOY_REJOIN_NS otherwise — the gesture that pairs two single Joy-Cons
// (s2_gesture / jc1_gesture), here for a pair only the game had split, as the Switch's Change Grip/Order screen does. As after SetNpadJoyAssignmentModeDual, the pair is one
// dual npad again and the bound style update events are signalled
#ifndef JOY_REJOIN_NS
#define JOY_REJOIN_NS 3000000000ull
#endif
static _Atomic uint64_t g_joy_rejoin[DM_PLAYERS];   // since when both have been held (ns); 0 while not
static _Atomic int g_lr_assign;                     // StartLrAssignmentMode / StopLrAssignmentMode
void dm_joy_colors(int p, int side, const uint8_t rgb[9]) {
    if (p < 0 || p >= DM_PLAYERS || (side != 0 && side != 1)) return;
    for (int i = 0; i < 3; i++) atomic_store(&g_joy_color[p][side][i], rgb ? (uint32_t)rgb[3 * i] | (uint32_t)rgb[3 * i + 1] << 8 | (uint32_t)rgb[3 * i + 2] << 16 | 1u << 24 : 0u);
}
// Joy-Cons as devices (dm_input.h): which a pad holds, then each one's buttons and stick. The style events tell the game that its npads changed
void dm_joy_attach(int p, uint32_t sides) {
    if (p < 0 || p >= DM_PLAYERS) return;
    atomic_store(&g_joy_two[p], (sides & DM_JOY_2) && (sides & 3) ? 1u : 0u);
    int alone = (sides & DM_JOY_ALONE) != 0;
    sides &= 3;
    for (int s = 0; s < 2; s++) if (!(sides >> s & 1)) dm_joy_colors(p, s, NULL);
    int was_split = sides != 3 && joy_split(p);
    if (sides != 3) {
        atomic_store(&g_joy_rejoin[p], 0);
        split_end(p);
        atomic_fetch_and(&g_npad_single, ~(0x100u << p));
    }
    if (sides == 3 || !sides || alone) atomic_store(&g_joy_paired[p], sides == 3);
    atomic_fetch_and(&g_joy_reported[p], sides);   // a Joy-Con taken away has reported nothing yet when it comes back
    uint32_t prev = atomic_exchange(&g_joy_sides[p], sides);
    if (prev != sides) {
        if (!sides) {
            atomic_fetch_and(&g_npad_single, ~(1u << p));
            for (int s = 0; s < 2; s++) { atomic_store(&g_joy_btn[p][s], 0); atomic_store(&g_joy_axes[p][s], 0); }
        } else if (sides == 3) {
            atomic_fetch_and(&g_npad_single, ~(1u << p));
        } else {
            uint32_t sup = joy_supported(p), ss = sides == 1 ? STYLE_JOYLEFT : STYLE_JOYRIGHT;
            if (sup & ss) atomic_fetch_or(&g_npad_single, 1u << p);
            else atomic_fetch_and(&g_npad_single, ~(1u << p));
        }
    }
    if (was_split) seats_check();
    styles_sync();
}
void dm_joy_set(int p, int side, uint64_t buttons, int32_t sx, int32_t sy) {
    if (p < 0 || p >= DM_PLAYERS || (side != 0 && side != 1)) return;
    uint64_t old = atomic_exchange(&g_joy_btn[p][side], buttons); atomic_fetch_or(&g_joy_latch[p][side], buttons & ~old);
    atomic_store(&g_joy_axes[p][side], pack(sx, sy, 0, 0));
    uint64_t l = atomic_load(&g_joy_btn[p][0]), r = atomic_load(&g_joy_btn[p][1]);
    if (joy_active(p) && joy_split(p) &&
        (l & DM_BTN_L) && !(l & (DM_BTN_LSL | DM_BTN_LSR)) &&
        (r & DM_BTN_R) && !(r & (DM_BTN_RSL | DM_BTN_RSR))) {
        if (atomic_load(&g_lr_assign) && (joy_supported(p) & STYLE_JOYDUAL)) {
            atomic_store(&g_joy_rejoin[p], 0);
            if (joy_assign(player_seat(p), 0, 0)) {
                LOG("hid: player %d's Joy-Cons: L and R in LR assignment mode, the pair is one controller again", p + 1);
                seats_check();
            }
            return;
        }
        uint64_t now = now_ns(); if (!now) now = 1;
        uint64_t since = atomic_load(&g_joy_rejoin[p]);
        if (!since) atomic_compare_exchange_strong(&g_joy_rejoin[p], &since, now);
        else if (now >= since && now - since >= JOY_REJOIN_NS && atomic_compare_exchange_strong(&g_joy_rejoin[p], &since, 0)) {
            if (joy_assign(player_seat(p), 0, 0)) {
                LOG("hid: player %d's Joy-Cons: L and R held, the pair the game split is one controller again", p + 1);
                seats_check();
            }
        }
    } else atomic_store(&g_joy_rejoin[p], 0);
}
static void note_merged(void) {   // logs the players the game does not see, when they change
    static _Atomic uint32_t last; uint32_t m = unsupported_players(), one = (uint32_t)one_player(), b = atomic_load(&g_benched) & m, bone = atomic_load(&g_bench_one), key = m | b << 8 | bone << 30 | one << 31;
    if (atomic_exchange(&last, key) == key) return;
    for (int p = 1; p < DM_PLAYERS; p++) if (m >> p & 1) {
        if (b >> p & 1 && atomic_load(&g_ids_supported) & id_bit(player_seat(p))) LOG("hid: player %d's controller %s: the controller applet left it out (more players than the game asked for)", p + 1, one || bone ? "feeds player 1" : "is not used");
        else if (one) LOG("hid: player %d's controller feeds player 1: the game supports one player (no npad %u)", p + 1, player_seat(p));
        else LOG("hid: player %d's controller is not used: the game supports no npad %u", p + 1, player_seat(p));
    }
}
// Players a DM_CTL "P<n> <keys>" line or DM_KEYS "p<n>:" step connected (a scripted controller, kept connected): ORed into the front end's mask, so a front end's change does not drop them
static _Atomic uint32_t g_script_players, g_front_players = 1;
void dm_pad_script_player(int p) {
    if (p <= 0 || p >= DM_PLAYERS || atomic_fetch_or(&g_script_players, 1u << p) >> p & 1) return;
    LOG("DM_KEYS/DM_CTL: player %d's scripted controller connected", p + 1);
    void dm_pad_players(uint32_t mask); dm_pad_players(atomic_load(&g_front_players));
}
void dm_pad_players(uint32_t mask) {
    atomic_store(&g_front_players, mask);
    mask = (mask | 1u | atomic_load(&g_script_players)) & ((1u << DM_PLAYERS) - 1);
    pthread_mutex_lock(&g_style_lock);
    seats_settle(mask, atomic_load(&g_benched) & mask, 0);
    uint32_t old = atomic_exchange(&g_players, mask);
    atomic_fetch_and(&g_benched, mask);   // a controller that went away is no longer left out: the next one on its slot is a player until the applet says otherwise
    pthread_mutex_unlock(&g_style_lock);
    for (int p = 1; p < DM_PLAYERS; p++) if ((old ^ mask) >> p & 1 && !(mask >> p & 1)) {
        dm_pad_set_player(p, 0, 0, 0, 0, 0);   // a controller that went away leaves nothing pressed
        atomic_fetch_and(&g_npad_single, ~(1u << p));
    }
    for (int p = 1; p < DM_PLAYERS; p++) if ((mask & ~old) >> p & 1 && player_seat(p) != (uint32_t)p) LOG("hid: player %d's controller is on No%u: No%d is taken", p + 1, player_seat(p) + 1, p + 1);
    if (old & ~mask) seats_check();
    styles_sync();
    note_merged();
}

// DM_REC=<file>: each active player's physical input (player 1: keyboard / touch, its controller and controllers merged into it; players 2..8: each player's own controller path, as fill
// reads them) written as DM_KEYS steps, so a run plays again with DM_KEYS=@<file> from the same save and build: a bug report's path without the game's data, or a regress route recorded
// instead of written. DM_KEYS and DM_CTL have paths of their own (script_set_player, dm_touch_script) and are never recorded. Each step is one state of a player, from the presented
// frame it began to the frame it ended: "f<frame>:<keys>~f<frames>," for player 1 and "p<n>:f<frame>:<keys>~f<frames>," for players 2..8 on a line of its own, the idle states between
// them left out. Frames, not seconds: under DM_DETCLOCK the guest clock and the game follow the presents, while seconds from host start drift with load. A state is stamped with the
// frame of the game's reads that saw it (rec_read, called by fill for each player), not with the moment it arrived, and the replay applies it at the reads of that frame (keys_sync):
// frame N of the replay reads what frame N of the recording read. Within one frame the buttons of all its reads are ORed (a press that came and went between two reads reached the game
// through the press latch) and the sticks and the touch are the last read's.
// Sticks at the controller's full resolution (L<x>/<y>, R<x>/<y> in six decimals of full tilt, which DM_KEYS reads back to the same axis value), recorded again whenever
// an axis changes, so a replay gives each frame's reads the stick value the recorded frame's last read saw; the touchscreen as its first finger (T<x>x<y> in thousandths of the picture),
// recorded again when it moves REC_TOUCH_STEP thousandths, taken at player 1's controller reads
// (a touch that came and went between two of them counts once). The reading thread takes a mutex, compares and formats into memory; a writer thread appends that to the file every
// REC_FLUSH_MS (no file I/O on an input or guest thread). Off, a read costs one branch
enum { REC_TOUCH_STEP = 5, REC_FLUSH_MS = 250 };
typedef struct { uint64_t btn; int32_t q[4]; int touch; int32_t tx, ty; } rec_state;   // q: the sticks in axis units (±DM_STICK_MAX); tx, ty: thousandths
typedef struct { rec_state cur, frame; uint64_t from, at; int have; } rec_player;   // per player: open state + start frame, current frame's reads
static _Atomic int g_rec_on;
static pthread_mutex_t g_rec_mu = PTHREAD_MUTEX_INITIALIZER, g_rec_io = PTHREAD_MUTEX_INITIALIZER;
static rec_player g_rec[DM_PLAYERS];
static int g_rec_touch, g_rec_tlatch; static float g_rec_tx, g_rec_ty;   // the front end's first finger (rec_touch); tlatch: put down since the last read
static char *g_rec_buf; static size_t g_rec_len, g_rec_cap;   // text not written yet
static FILE *g_rec_file;
extern void (*_Atomic dm_touch_observer)(const dm_touch *t, int n);   // hle_touch.c: called by dm_touch_set (the front ends), not by dm_touch_script
static int rec_idle(const rec_state *s) { return !s->btn && !s->q[0] && !s->q[1] && !s->q[2] && !s->q[3] && !s->touch; }
static int rec_same(const rec_state *a, const rec_state *b) {   // within the recording's steps
    if (a->btn != b->btn || a->touch != b->touch) return 0;
    if (a->touch && (abs(a->tx - b->tx) >= REC_TOUCH_STEP || abs(a->ty - b->ty) >= REC_TOUCH_STEP)) return 0;
    for (int i = 0; i < 4; i++) if (a->q[i] != b->q[i]) return 0;
    return 1;
}
// One state as DM_KEYS keys ("A+ZR+L0.500015/-0.250008+T0.250x0.750"); returns the length
static int rec_keys(const rec_state *s, char *out, size_t cap) {
    int n = 0;
    #define PUT(fmt, ...) do { int w_ = snprintf(out + n, cap - (size_t)n, "%s" fmt, n ? "+" : "", ##__VA_ARGS__); if (w_ > 0 && (size_t)(n + w_) < cap) n += w_; } while (0)
    for (size_t b = 0; b < sizeof key_names / sizeof *key_names; b++) if (key_names[b] && (s->btn >> b & 1)) PUT("%s", key_names[b]);
    if (s->btn & DM_BTN_SHAKE) PUT("Shake");
    if (s->q[0] || s->q[1]) PUT("L%.6f/%.6f", s->q[0] / (double)DM_STICK_MAX, s->q[1] / (double)DM_STICK_MAX);
    if (s->q[2] || s->q[3]) PUT("R%.6f/%.6f", s->q[2] / (double)DM_STICK_MAX, s->q[3] / (double)DM_STICK_MAX);
    if (s->touch) PUT("T%.3fx%.3f", s->tx / 1000.0, s->ty / 1000.0);   // fixed decimals: "0x…" would read as a hexadecimal number
    #undef PUT
    return n;
}
static void rec_step(int pl, const rec_state *s, uint64_t from, uint64_t to) {   // appends one step to the text buffer (g_rec_mu held); player 1 has no prefix
    char keys[160], line[200]; rec_keys(s, keys, sizeof keys);
    const char *u = dm_lockstep() ? "r" : "f";   // lockstep: on its read clock
    int n = pl ? snprintf(line, sizeof line, "p%d:%s%llu:%s~%s%llu,\n", pl + 1, u, (unsigned long long)from, keys, u, (unsigned long long)(to - from))
               : snprintf(line, sizeof line, "%s%llu:%s~%s%llu,\n", u, (unsigned long long)from, keys, u, (unsigned long long)(to - from));
    if (n <= 0 || (size_t)n >= sizeof line) return;
    if (g_rec_len + (size_t)n > g_rec_cap) { size_t cap = g_rec_cap ? g_rec_cap * 2 : 4096; while (cap < g_rec_len + (size_t)n) cap *= 2; char *b = realloc(g_rec_buf, cap); if (!b) return; g_rec_buf = b; g_rec_cap = cap; }
    memcpy(g_rec_buf + g_rec_len, line, (size_t)n); g_rec_len += (size_t)n;
}
static void rec_frame_done(int pl) {   // the reads of frame g_rec[pl].at are over: its state ends the open one when it differs (g_rec_mu held)
    rec_player *r = &g_rec[pl];
    if (!r->have) return;
    if (!rec_same(&r->frame, &r->cur)) {
        if (!rec_idle(&r->cur)) rec_step(pl, &r->cur, r->from, r->at);
        r->cur = r->frame; r->from = r->at;
    }
    r->have = 0;
}
// A read of player pl + 1 (fill): btn and a are what it composed from the physical sources, before the scripted path joins
static void rec_read(int pl, uint64_t btn, const int32_t a[4]) {
    if (pl < 0 || pl >= DM_PLAYERS) return;
    rec_state s = {btn};
    for (int i = 0; i < 4; i++) s.q[i] = a[i] < -DM_STICK_MAX ? -DM_STICK_MAX : a[i] > DM_STICK_MAX ? DM_STICK_MAX : a[i];
    pthread_mutex_lock(&g_rec_mu);
    rec_player *r = &g_rec[pl];
    uint64_t f = dm_lockstep() ? atomic_load(&g_vread) : dm_guest_frame();   // lockstep: every read of player 1 is its own step unit
    if (r->have && f != r->at) rec_frame_done(pl);
    if (!pl) {
        if ((s.touch = g_rec_touch || g_rec_tlatch)) { s.tx = (int32_t)lrintf(g_rec_tx * 1000); s.ty = (int32_t)lrintf(g_rec_ty * 1000); }
        g_rec_tlatch = 0;
    }
    if (!r->have) { r->frame = s; r->at = f; r->have = 1; }
    else { s.btn |= r->frame.btn; r->frame = s; }   // buttons over all the frame's reads, the sticks and the touch as the last read saw them
    pthread_mutex_unlock(&g_rec_mu);
}
static void rec_touch(const dm_touch *t, int n) {
    pthread_mutex_lock(&g_rec_mu); g_rec_touch = n > 0; if (n > 0) { g_rec_tx = t[0].x; g_rec_ty = t[0].y; g_rec_tlatch = 1; } pthread_mutex_unlock(&g_rec_mu);
}
static void rec_flush(void) {   // the text so far to the file, outside the input lock
    pthread_mutex_lock(&g_rec_io);
    pthread_mutex_lock(&g_rec_mu); char *b = g_rec_buf; size_t n = g_rec_len; g_rec_buf = NULL; g_rec_len = g_rec_cap = 0; pthread_mutex_unlock(&g_rec_mu);
    if (n && g_rec_file) { fwrite(b, 1, n, g_rec_file); fflush(g_rec_file); }
    free(b);
    pthread_mutex_unlock(&g_rec_io);
}
// At exit (exit, SIGTERM through dm_host_shutdown): each player's open state ends at the current frame, or after its last frame read when that is later (a state its reads saw lasts
// through them), and everything goes to the file. A kill loses at most the last REC_FLUSH_MS
void dm_rec_finish(void) {
    if (!atomic_load(&g_rec_on)) return;
    pthread_mutex_lock(&g_rec_mu);
    uint64_t now_f = dm_lockstep() ? atomic_load(&g_vread) : dm_guest_frame();
    for (int p = 0; p < DM_PLAYERS; p++) {
        rec_player *r = &g_rec[p];
        uint64_t last = r->have ? r->at + 1 : 0; rec_frame_done(p);
        uint64_t f = now_f < last ? last : now_f;
        if (!rec_idle(&r->cur)) rec_step(p, &r->cur, r->from, f);
        r->cur = (rec_state){0}; r->from = f;
    }
    pthread_mutex_unlock(&g_rec_mu);
    rec_flush();
}
static void *rec_main(void *arg) { (void)arg; for (;;) { usleep(REC_FLUSH_MS * 1000); rec_flush(); } return NULL; }
static int rec_open(const char *path) {   // a new recording (the file starts empty: one file, one run's timeline)
    if (!(g_rec_file = fopen(path, "w"))) { LOG("[RED] DM_REC: cannot write %s", path); return 0; }
    pthread_mutex_lock(&g_rec_mu); memset(g_rec, 0, sizeof g_rec); g_rec_touch = g_rec_tlatch = 0; pthread_mutex_unlock(&g_rec_mu);
    atomic_store(&dm_touch_observer, rec_touch);
    atomic_store(&g_rec_on, 1);
    return 1;
}
static void rec_start(void) {
    const char *e = getenv("DM_REC"); if (!e || !*e || !rec_open(e)) return;
    pthread_t th; if (!pthread_create(&th, NULL, rec_main, NULL)) pthread_detach(th);
    atexit(dm_rec_finish);
    LOG("DM_REC: recording input to %s as DM_KEYS steps %s", e, dm_lockstep() ? "by input read (lockstep's read clock, r<read>)" : "in presented frames");
}

// Each stick held inside the circle of radius DM_STICK_MAX, as Horizon's hid reports it: a Switch stick's calibrated value never leaves that
// circle, while a Mac or iPhone controller's axes each reach ±1 on their own, so a diagonal read up to about 1.15 of full tilt (a DualSense
// through GameController). A game that takes the magnitude as at most full tilt got more than it could; the direction is kept
static void stick_circle(int32_t a[4]) {
    for (int i = 0; i < 4; i += 2) {
        double m = hypot((double)a[i], (double)a[i + 1]);
        if (m > DM_STICK_MAX) { a[i] = (int32_t)lrint(a[i] * DM_STICK_MAX / m); a[i + 1] = (int32_t)lrint(a[i + 1] * DM_STICK_MAX / m); }
    }
}
// Stick direction pseudo-buttons (NpadButton 16..23) from the sticks' values
static uint64_t stick_dirs(const int32_t a[4]) {
    uint64_t b = 0;
    if (a[0] < -STICK_THRESH) b |= 1u << 16;
    if (a[1] > STICK_THRESH) b |= 1u << 17;
    if (a[0] > STICK_THRESH) b |= 1u << 18;
    if (a[1] < -STICK_THRESH) b |= 1u << 19;
    if (a[2] < -STICK_THRESH) b |= 1u << 20;
    if (a[3] > STICK_THRESH) b |= 1u << 21;
    if (a[2] > STICK_THRESH) b |= 1u << 22;
    if (a[3] < -STICK_THRESH) b |= 1u << 23;
    return b;
}
// The front end stores a Joy-Con's press twice, in its pad's merged state (dm_pad_set_player) and in the Joy-Con's own (dm_joy_set), and an npad is read from one of them. The read
// drops the latches of the other: left there, every press since came out at once when the npad changed over (docked to handheld and back, the Joy-Cons leaving)
static void pad_latches_drop(int pl) {   // what fill reads for a whole controller of player pl
    if (!pl) atomic_store(&g_latch, 0);
    atomic_store(&g_sc_latch[pl], 0);
    uint32_t src = pad_sources(pl); for (int p = 0; p < DM_PLAYERS; p++) if (src >> p & 1) atomic_store(&g_pad_latch[p], 0);
}
// A Joy-Con style npad (JoyDual: both Joy-Cons of pad r.pad; JoyLeft / JoyRight: one): each Joy-Con's own buttons, rail buttons included, and its own stick, in the stick field of its side
static void fill_joy(NpadState *s, npad_ref r) {
    uint64_t b = 0; int32_t a[4] = {0}; int left = r.kind != KIND_RIGHT, right = r.kind != KIND_LEFT;
    for (int side = 0; side < 2; side++) if (side == 0 ? left : right) {
        b |= atomic_load(&g_joy_btn[r.pad][side]) | atomic_exchange(&g_joy_latch[r.pad][side], 0);
        uint64_t v = atomic_load(&g_joy_axes[r.pad][side]); a[2 * side] = ax(v, 0); a[2 * side + 1] = ax(v, 1);
    }
    pad_latches_drop(r.pad);
    if (atomic_load(&g_hold)) { b = 0; memset(a, 0, sizeof a); }   // an applet is in front: as in fill
    stick_circle(a);
    s->lx = a[0]; s->ly = a[1]; s->rx = a[2]; s->ry = a[3];
    s->buttons = (b & 0x0f00ffffull) | stick_dirs(a);
    s->attributes = ATTR_CONNECTED | (left ? ATTR_LEFT_CONN : 0) | (right ? ATTR_RIGHT_CONN : 0);
}
// Fold a whole controller's buttons and sticks onto one Joy-Con. In horizontal hold, also convert the sideways diamond and L/R shoulders back to upright Joy-Con buttons and SL/SR (inverse of pad_jc1.h jc1_sideways_buttons), matching the axis rotation below.
static uint64_t single_joy_fold(uint32_t style, uint64_t buttons, int32_t a[4]) {
    int side = style == STYLE_JOYRIGHT;
    int horiz = atomic_load_explicit(&g_hold_type, memory_order_relaxed) == JOY_HOLD_HORIZONTAL;
    uint64_t folded = 0;
    if (horiz) {
        static const struct { uint32_t src, out[2]; } hmap[] = {
            {DM_BTN_A | DM_BTN_RIGHT, {DM_BTN_DOWN, DM_BTN_X}},
            {DM_BTN_B | DM_BTN_DOWN,  {DM_BTN_LEFT, DM_BTN_A}},
            {DM_BTN_X | DM_BTN_UP,    {DM_BTN_RIGHT, DM_BTN_Y}},
            {DM_BTN_Y | DM_BTN_LEFT,  {DM_BTN_UP, DM_BTN_B}},
            {DM_BTN_LS | DM_BTN_RS,   {DM_BTN_LS, DM_BTN_RS}},
            {DM_BTN_L | DM_BTN_LSL | DM_BTN_RSL, {DM_BTN_LSL, DM_BTN_RSL}},
            {DM_BTN_R | DM_BTN_LSR | DM_BTN_RSR, {DM_BTN_LSR, DM_BTN_RSR}},
            {DM_BTN_ZL | DM_BTN_ZR,   {DM_BTN_ZL, DM_BTN_ZR}},
            {DM_BTN_MINUS | DM_BTN_PLUS, {DM_BTN_MINUS, DM_BTN_PLUS}},
        };
        for (size_t i = 0; i < sizeof hmap / sizeof hmap[0]; i++) {
            if (buttons & hmap[i].src) folded |= hmap[i].out[side];
        }
    } else {
        static const uint32_t pairs[][2] = {
            {DM_BTN_RIGHT, DM_BTN_A}, {DM_BTN_DOWN, DM_BTN_B}, {DM_BTN_UP, DM_BTN_X}, {DM_BTN_LEFT, DM_BTN_Y},
            {DM_BTN_LS, DM_BTN_RS}, {DM_BTN_L, DM_BTN_R}, {DM_BTN_ZL, DM_BTN_ZR}, {DM_BTN_MINUS, DM_BTN_PLUS},
            {DM_BTN_LSL, DM_BTN_RSL}, {DM_BTN_LSR, DM_BTN_RSR},
        };
        for (size_t i = 0; i < sizeof pairs / sizeof pairs[0]; i++) {
            if (buttons & (pairs[i][0] | pairs[i][1])) folded |= pairs[i][side];
        }
    }
    // ax() supplies signed 16-bit values. The sum of the squares can reach 2^31.
    int64_t left = (int64_t)a[0] * a[0] + (int64_t)a[1] * a[1];
    int64_t right = (int64_t)a[2] * a[2] + (int64_t)a[3] * a[3];
    int from = right > left ? 2 : 0;
    int32_t x = a[from], y = a[from + 1];
    // A physical Joy-Con reports upright axes even when held sideways. Convert the whole controller's axes back to that frame so the game's rotation restores the player's directions.
    if (horiz) {
        a[2 * side] = side ? -y : y;
        a[2 * side + 1] = side ? x : -x;
    } else {
        a[2 * side] = x;
        a[2 * side + 1] = y;
    }
    a[2 * !side] = 0; a[2 * !side + 1] = 0;
    return folded;
}
static void fill(NpadState *s, uint32_t id, uint32_t style) {
    memset(s, 0, sizeof *s);
    s->sampling = atomic_fetch_add(&g_sampling, 1) + 1;
    npad_ref ref = npad_resolve(id);
    uint32_t shown = kind_style(ref, id);
    if (!(shown & style) || ref.pad < 0 || ref.pad >= DM_PLAYERS) return;   // no controller of this id / style: attributes = 0
    if (ref.kind >= KIND_DUAL) { fill_joy(s, ref); return; }
    int pl = ref.pad;
    // Player 1: keyboard / touch, its controller, the players merged into it and its scripted path; another player: its own controller and scripted paths
    uint32_t src = pad_sources(pl);
    uint64_t b = 0; int32_t a[4] = {0};
    if (!pl && dm_lockstep()) ctl_pause_point(atomic_fetch_add(&g_vread, 1) + 1);   // lockstep's read clock: this read's number (player 1's reads); DM_CTL can stand the game here
    keys_sync();   // DM_KEYS frame steps due in this frame, before the read
    if (!pl) {
        b = atomic_load(&g_btn) | atomic_exchange(&g_latch, 0);
        uint64_t k = atomic_load(&g_axes); for (int i = 0; i < 4; i++) a[i] = ax(k, i);
    }
    for (int p = 0; p < DM_PLAYERS; p++) if (src >> p & 1) {
        b |= atomic_load(&g_pad_btn[p]) | atomic_exchange(&g_pad_latch[p], 0);
        for (int i = 0; i < 2; i++) atomic_store(&g_joy_latch[p][i], 0);   // the same presses, stored for its Joy-Cons (pad_latches_drop)
        uint64_t v = atomic_load(&g_pad_axes[p]); for (int i = 0; i < 4; i++) a[i] = pick(a[i], ax(v, i));
    }
    // The physical sources so far (DM_REC records them, DM_BTN_SHAKE only from player 1's own controller and the keyboard, as shake_note), then the scripted path
    if (atomic_load_explicit(&g_rec_on, memory_order_relaxed))
        rec_read(pl, (b & (0xffffull | DM_BTN_RSL | DM_BTN_RSR)) | (!pl ? ((atomic_load(&g_btn) | atomic_load(&g_pad_btn[0])) & DM_BTN_SHAKE) : 0), a);
    b |= atomic_load(&g_sc_btn[pl]) | atomic_exchange(&g_sc_latch[pl], 0);
    uint64_t c = atomic_load(&g_sc_axes[pl]); for (int i = 0; i < 4; i++) a[i] = pick(a[i], ax(c, i));
    if (atomic_load(&g_hold)) { b = 0; memset(a, 0, sizeof a); }   // an applet is in front: the game reads nothing (the latches were taken all the same)
    if (!pl && dm_stick_motion_enabled()) a[2] = a[3] = 0;
    uint32_t halves = ATTR_LEFT_CONN | ATTR_RIGHT_CONN;
    if (single_joy_style(shown)) {
        b = single_joy_fold(shown, b, a);
        halves = shown == STYLE_JOYRIGHT ? ATTR_RIGHT_CONN : ATTR_LEFT_CONN;
    } else b &= 0xffffull;
    stick_circle(a);
    s->lx = a[0]; s->ly = a[1]; s->rx = a[2]; s->ry = a[3];
    s->buttons = b | stick_dirs(a);
    s->attributes = ATTR_CONNECTED | halves;
    if (id == NPAD_HANDHELD) s->attributes |= ATTR_WIRED | ATTR_LEFT_WIRED | ATTR_RIGHT_WIRED;
}
// The cheat VM's key mask (hle_cheats.c "all keys of the mask held"): the OR of every player's controller buttons
// (the keyboard / touch source's bits included) plus the eight stick-direction pseudo buttons of the merged axes —
// one flat bitset, not exactly any one npad read (fill() publishes per-npad states with attributes, merges and
// latches), and nothing here consumes a latch or bumps the sampling: the game's own reads keep them both. Mask bits:
// the buttons 0..15 in NpadButton order and the sticks' directions 16..23. Rail buttons are excluded.
uint64_t dm_cheats_keys(void) {
    uint64_t b = 0; int32_t a[4] = {0};
    b |= atomic_load(&g_btn);
    for (int p = 0; p < DM_PLAYERS; p++) {
        b |= atomic_load(&g_pad_btn[p]);
        uint64_t v = atomic_load(&g_pad_axes[p]); for (int i = 0; i < 4; i++) a[i] = pick(a[i], ax(v, i));
    }
    uint64_t k = atomic_load(&g_axes); for (int i = 0; i < 4; i++) a[i] = pick(a[i], ax(k, i));
    return (b & 0xffffull) | stick_dirs(a);
}
// GetNpadStates(out, n, id): newest first, n entries: the current state repeated with consecutive sampling numbers. The host keeps no history, but on hardware the
// 16-entry history is always full, and games read all of it whatever count comes back: Super Mario Odyssey (main+0x93fc20) polls every controller slot each frame, which advances
// the shared sampling number by about 16 per frame, and with only entry 0 written neither stick did anything in play (the camera did not turn at its first hint) while buttons
// and menus (the stick's direction bits) worked; with every entry written the camera turns
static int states(NpadState *out, int n, uint32_t id, uint32_t style) {
    if (n <= 0) return 0;
    fill(out, id, style);
    for (int i = 1; i < n; i++) { out[i] = out[0]; out[i].sampling = out[0].sampling - i; }
    return n;
}

HLE_FORCE("_ZN2nn3hid14InitializeNpadEv", "connect to the hid service; the host takes input from the front-end state", void, h_hid_InitNpad, void) {}
// Supported npad ids: players 2..8 are reported only on supported npads; a one-player game ({No1, Handheld}) gets every controller as player 1 (merged_players); a four-player
// game ({No1..No4, Handheld}) gets players 1..4, and a fifth controller is not used
HLE_FORCE("_ZN2nn3hid22SetSupportedNpadIdTypeEPKjm", "supported controller ids; the host records them and reports further players only on supported ids", void, h_hid_SetIds, const uint32_t *ids, uint64_t n) {
    uint32_t m = 0; for (uint64_t i = 0; ids && i < n; i++) m |= id_bit(ids[i]);
    if (atomic_exchange(&g_ids_supported, m) == m) return;
    bench_clear(~0u);   // the game names its npads anew: whoever the controller applet left out counts again
    for (int p = 0; p < DM_PLAYERS; p++) dm_haptics_clear(p);
    LOG("hid supported controller ids %#x (bit n: No n+1, bit 8 Handheld, bit 9 Other)", m);
    if (!no1_supported()) rails_set(0);
    seats_check();
    styles_sync();
    note_merged();
}
HLE_FORCE("_ZN2nn3hid24SetSupportedNpadStyleSetENS_4util10BitFlagSetILi32ENS0_12NpadStyleTagEEE", "supported controller styles; the host records them and picks the reported style from them", void, h_hid_SetStyles, uint32_t styles) {
    if (styles == atomic_load(&g_styles_supported)) return;
    LOG("hid supported controller styles %#x", styles); atomic_store(&g_styles_supported, styles);
    // Align per-npad assignment mode when the new style set cannot express the previous mode:
    // - JoyDual only (single styles dropped): single Joy-Cons enter Dual mode (keeping split pairs apart).
    // - Single styles without JoyDual (or neither, e.g. FullKey): single Joy-Cons enter Single mode so they appear as JoyLeft / JoyRight when single styles are supported.
    // - Widening 0x6 -> 0x1e (JoyDual kept while single styles added): Dual-mode single Joy-Cons stay Dual until the game calls SetNpadJoyAssignmentModeSingle or opens the applet.
    for (int p = 0; p < DM_PLAYERS; p++) if (joy_active(p)) {
        uint32_t sup = joy_supported(p), s = atomic_load(&g_joy_sides[p]);
        if (s == 3) {
            if (joy_split(p)) {
                uint32_t bits = SINGLE_BOTH(p);
                if ((sup & (STYLE_JOYLEFT | STYLE_JOYRIGHT)) != (STYLE_JOYLEFT | STYLE_JOYRIGHT)) atomic_fetch_and(&g_npad_single, ~bits);
                else if (!(sup & STYLE_JOYDUAL)) atomic_fetch_or(&g_npad_single, bits);
            }
        } else {
            uint32_t ss = s == 1 ? STYLE_JOYLEFT : STYLE_JOYRIGHT;
            if (!(sup & ss) && (sup & STYLE_JOYDUAL)) atomic_fetch_and(&g_npad_single, ~(1u << p));
            else if (!(sup & STYLE_JOYDUAL)) atomic_fetch_or(&g_npad_single, 1u << p);
        }
    }
    if (!no1_supported()) rails_set(0);   // nothing off the console plays this game any more
    styles_sync();   // Joy-Cons show as the styles the game supports (npad_resolve), a controller in another style (pad_style) as the hid service reports it
}
HLE_FORCE("_ZN2nn3hid15GetNpadStyleSetERKj", "controller style query; follows DM_OPMODE", uint32_t, h_hid_GetStyle, const uint32_t *id) { return style_of(*id); }
HLE_FORCE("_ZN2nn3hid13GetNpadStatesEPNS0_16NpadFullKeyStateEiRKj", "full-key controller states", int, h_hid_StatesFullKey, NpadState *s, int n, const uint32_t *id) { return states(s, n, *id, STYLE_FULLKEY); }
HLE_FORCE("_ZN2nn3hid13GetNpadStatesEPNS0_17NpadHandheldStateEiRKj", "handheld controller states", int, h_hid_StatesHandheld, NpadState *s, int n, const uint32_t *id) { return states(s, n, *id, STYLE_HANDHELD); }
HLE_FORCE("_ZN2nn3hid13GetNpadStatesEPNS0_16NpadJoyDualStateEiRKj", "dual Joy-Con states (not connected on the host)", int, h_hid_StatesJoyDual, NpadState *s, int n, const uint32_t *id) { return states(s, n, *id, STYLE_JOYDUAL); }
HLE_FORCE("_ZN2nn3hid13GetNpadStatesEPNS0_16NpadJoyLeftStateEiRKj", "left Joy-Con states (not connected on the host)", int, h_hid_StatesJoyLeft, NpadState *s, int n, const uint32_t *id) { return states(s, n, *id, STYLE_JOYLEFT); }
HLE_FORCE("_ZN2nn3hid13GetNpadStatesEPNS0_17NpadJoyRightStateEiRKj", "right Joy-Con states (not connected on the host)", int, h_hid_StatesJoyRight, NpadState *s, int n, const uint32_t *id) { return states(s, n, *id, STYLE_JOYRIGHT); }
HLE_FORCE("_ZN2nn3hid14DisconnectNpadERKj", "disconnect a controller; ignored by the host", void, h_hid_Disconnect, const uint32_t *id) { (void)id; }
HLE_FORCE("_ZN2nn3hid18SetNpadJoyHoldTypeENS0_15NpadJoyHoldTypeE", "Joy-Con hold orientation used by the single Joy-Con fallback", void, h_hid_HoldType, int t) {
    if (atomic_exchange(&g_hold_type, (uint32_t)t) != (uint32_t)t) LOG("hid Joy-Con hold type %d", t);
}
// The game's choice of Joy-Con assignment mode (NpadJoyDeviceType: Left 0, Right 1; NpadJoyAssignmentMode: Dual 0, Single 1).
// Single on an intact pair splits it across two seats and marks both Single; single on an already-split half or lone Joy-Con marks only that seat Single.
// Dual on either half of a split pair rejoins the pair and clears Single on both seats; otherwise clears Single on that seat.
static int joy_assign(uint32_t id, int single, int keep) {
    if (id >= DM_PLAYERS) return 0;
    int seat = seat_player(id);
    if (seat < 0 || seat >= DM_PLAYERS) return 0;
    npad_ref r = npad_resolve(id);
    uint32_t bit = npad_single_bit(r, id);
    int changed = 0;
    if (single) {
        if (r.pad >= 0 && joy_active(r.pad) && atomic_load(&g_joy_sides[r.pad]) == 3) {
            int p = r.pad;
            if (!(atomic_load(&g_pair_split) >> p & 1)) {
                atomic_store(&g_single_keep[p], (uint32_t)keep);
                atomic_fetch_or(&g_pair_split, 1u << p);
                atomic_fetch_or(&g_npad_single, SINGLE_BOTH(p));
                changed = 1;
            } else if (!(atomic_fetch_or(&g_npad_single, bit) & bit)) {
                changed = 1;
            }
        } else {
            if (r.pad == seat) atomic_store(&g_single_keep[seat], (uint32_t)keep);
            if (!(atomic_fetch_or(&g_npad_single, bit) & bit)) changed = 1;
        }
    } else {
        if (r.pad >= 0 && joy_active(r.pad) && (atomic_load(&g_pair_split) >> r.pad & 1)) {
            int p = r.pad;
            split_end(p);
            atomic_store(&g_single_keep[p], 0);
            atomic_fetch_and(&g_npad_single, ~SINGLE_BOTH(p));
            changed = 1;
        } else {
            if (r.pad == seat) atomic_store(&g_single_keep[seat], 0);
            if (atomic_fetch_and(&g_npad_single, ~bit) & bit) changed = 1;
        }
    }
    if (changed) {
        LOG("hid: npad %u: %s Joy-Con assignment%s", id, single ? "single" : "dual", single && keep ? (keep == 1 ? " (left)" : " (right)") : "");
        styles_sync();
        return 1;
    }
    return 0;
}
// An npad shown as JoyLeft / JoyRight is in single assignment, whoever split it (the game, the controller applet, or SL + SR); otherwise its seat's assignment mode (dual by default)
static int joy_assignment(uint32_t id) {
    if (id >= DM_PLAYERS) return 0;
    npad_ref r = npad_resolve(id);
    if (kind_style(r, id) & (STYLE_JOYLEFT | STYLE_JOYRIGHT | STYLE_JOYLEFT2 | STYLE_JOYRIGHT2)) return 1;
    return (atomic_load(&g_npad_single) & npad_single_bit(r, id)) != 0;
}
HLE_FORCE("_ZN2nn3hid20GetNpadJoyAssignmentERKj", "Joy-Con assignment: single for an npad shown as JoyLeft / JoyRight or in single mode, else dual", int, h_hid_GetJoyAssign, const uint32_t *id) { return joy_assignment(*id); }
HLE_FORCE("_ZN2nn3hid30SetNpadJoyAssignmentModeSingleERKj", "Joy-Con single assignment: the pair splits, the left Joy-Con stays", void, h_hid_JoySingle, const uint32_t *id) { joy_assign(*id, 1, 0); }
HLE_FORCE("_ZN2nn3hid18SwapNpadAssignmentERKjS2_", "swap controller ids: the controllers of two docked npads trade places", void, h_hid_Swap, const uint32_t *a, const uint32_t *b) { if (a && b) npad_swap(*a, *b); }
// The npad ids the SDK's own checks accept (No1..No8, Other, Handheld), as an index 0..9; -1 otherwise
static int npad_id_slot(uint32_t id) { return id < 8 ? (int)id : id == 0x10 ? 8 : id == 0x20 ? 9 : -1; }
// Joy-Con icon decoration colour (Switch 2 SDKs; a 12-byte NpadJoyIconDecorationColor). Unhooked, the SDK read the npad's internal state from hid shared memory the host does not fill,
// found none and answered 0x58cca, which its wrapper aborts on (Nintendo Switch Sports Resort, sdk+0x6cab6c, once it draws). For an npad whose controller is no decorated Joy-Con (or whose
// active style does not match the overload: JoyLeft/2 or JoyRight/2 for the 1-arg call, Handheld or JoyDual/2 for the 2-arg call, SDK 22.2.8 detail::GetNpadJoyIconDecorationColor) the SDK
// answers 0x4b6ca without writing the colour (sdk+0x6be204), and its wrapper hands that to the game. An id that is no npad aborts in the SDK (0x58aca)
#define RES_NO_ICON_DECORATION 0x4b6cau
#define RES_INVALID_NPAD_ID 0x58acau
// The colour is three RGBA values: body, buttons, accent (confirmed in Super Mario Party Jamboree – Switch 2 Edition, main+0x18011c..0x1801e0). Nintendo Switch Sports Resort
// (main+0x3a467c, main+0x3a4dbc) never looks at the Result and paints its Joy-Con icons with the 12 bytes from its stack, so unwritten they were whatever lay there and the icons changed
// colour from draw to draw: the colour is always written (workaround for that game's unchecked read). A Joy-Con 2 in a matching Joy-Con style answers success with its own colours, as its
// front end read them from the controller (dm_joy_colors), or those of the black retail pair where it has none; any other controller or style gets the game's own colours for an absent
// half (main+0x3a4ecc) and the SDK's "not decorated"
static void icon_color(uint8_t *out, int p, int two, int side) {
    static const uint8_t plain[9] = {0x82, 0x82, 0x82, 0x0f, 0x0f, 0x0f, 0xff, 0xff, 0xff},
                         retail[2][9] = {{0x32, 0x32, 0x32, 0xaa, 0xaa, 0xaa, 0x9b, 0xe1, 0xe6}, {0x32, 0x32, 0x32, 0xaa, 0xaa, 0xaa, 0xff, 0x8c, 0x5f}};
    if (!out) return;
    const uint8_t *def = two ? retail[side] : plain;
    for (int i = 0; i < 3; i++) {
        uint32_t own = two ? atomic_load(&g_joy_color[p][side][i]) : 0;
        for (int k = 0; k < 3; k++) out[4 * i + k] = own ? (uint8_t)(own >> (8 * k)) : def[3 * i + k];
        out[4 * i + 3] = 0xff;
    }
}
static Result icon_decoration(uint8_t *one, uint8_t *left, uint8_t *right, const uint32_t *id) {
    if (npad_id_slot(*id) < 0) {
        LOG("[RED] hid GetNpadJoyIconDecorationColor: %#x is no npad id", *id);
        return RES_INVALID_NPAD_ID;
    }
    npad_ref r = npad_resolve(*id);
    uint32_t st = kind_style(r, *id);
    int joy = r.pad >= 0 && r.pad < DM_PLAYERS && r.kind != KIND_PAD && joy_active(r.pad);
    int two = joy && atomic_load(&g_joy_two[r.pad]);
    int match = two && (one ? (st & (STYLE_JOYLEFT | STYLE_JOYLEFT2 | STYLE_JOYRIGHT | STYLE_JOYRIGHT2)) != 0
                            : (st & (STYLE_HANDHELD | STYLE_JOYDUAL | STYLE_JOYDUAL2)) != 0);
    icon_color(one, r.pad, match, (st & (STYLE_JOYRIGHT | STYLE_JOYRIGHT2)) != 0);
    icon_color(left, r.pad, match, 0); icon_color(right, r.pad, match, 1);
    return match ? RES_OK : RES_NO_ICON_DECORATION;
}
HLE_FORCE("_ZN2nn3hid29GetNpadJoyIconDecorationColorEPNS0_26NpadJoyIconDecorationColorERKj", "Joy-Con icon colours: a Joy-Con 2's own, else plain grey and 'not decorated'",
          Result, h_hid_IconColor, void *out, const uint32_t *id) { return icon_decoration(out, NULL, NULL, id); }
HLE_FORCE("_ZN2nn3hid29GetNpadJoyIconDecorationColorEPNS0_26NpadJoyIconDecorationColorES2_RKj", "Joy-Con icon colours of both halves: a Joy-Con 2's own, else plain grey and 'not decorated'",
          Result, h_hid_IconColors, void *left, void *right, const uint32_t *id) { return icon_decoration(NULL, left, right, id); }
HLE_FORCE("_ZN2nn3hid21StartLrAssignmentModeEv", "L/R assignment mode on: L + R rejoins a split Joy-Con pair at once when JoyDual is supported", void, h_hid_LrStart, void) {
    if (!atomic_exchange(&g_lr_assign, 1)) LOG("hid: L/R assignment mode on");
}
HLE_FORCE("_ZN2nn3hid20StopLrAssignmentModeEv", "L/R assignment mode off", void, h_hid_LrStop, void) {
    if (atomic_exchange(&g_lr_assign, 0)) LOG("hid: L/R assignment mode off");
}
// Controller applet (system UI): report the connected players, with player 1's controller selected. ControllerSupportResultInfo = { int playerCount; uint32_t selectedId; };
// ControllerSupportArg starts with { int8 playerCountMin, playerCountMax }: the count is capped at the maximum. Fewer players than the minimum: on a Switch the applet stays open
// until enough controllers are there or the player closes it, and the SDK's ShowControllerSupportCore (Mario Kart 8 Deluxe 4.0.0 sdk+0x24eeb0) turns the applet's result into
// 0 success, 2 → 2202-3102, anything else → ResultControllerSupportCanceled (2202-3101). With a window the front end does the same (front_ctrl_support, ctrl_prompt.h): its prompt
// stays up on the game's thread while controllers join (a first button press with DM_PAD_PRESS_TO_JOIN, a connection without it) until enough are in or the player closes it
// (GitHub issue #1640: Mario Kart World's player screen closed when the second controller had not pressed yet). Without a window, or with scripted input (DM_KEYS, DM_CTL), nobody
// is at the controllers: the host answers at once, as the player closing it. An OK with fewer players is an answer a Switch never gives: Mario Kart 8 Deluxe asks for two in 2P
// and opened the applet again every few frames on it (GitHub issue #550)
// More players than the maximum: on a Switch the applet leaves no more controllers connected than the game takes. The host answered with the count capped and left every npad
// connected, so a game that takes one player saw two and opened the applet again, 1,671 times in one run of Ocarina of Time, with no input (GitHub issue #2237). The players
// past the maximum, the highest first, are now left out (g_benched) until the applet opens for more players, the game sets its supported npads again or their controller goes
// away; with a maximum of one their controllers feed player 1, as in a game that supports one npad, so whichever controller the player holds plays. No prompt asks which
// controller stays: a Switch's does, and with a maximum above one the lowest players stay here
// Both overloads run on the big host stack, as every HLE_FORCE take-over: with too few players the front end's prompt runs on the game's thread, and Drag x Drive opens the applet from a
// thread with less than a log line's worth of stack left (PR #1943; memory.md, Host calls on small guest stacks)
#define RES_CTRL_CANCELED (202u | 3101u << 9)
int dm_players_reported(void) {   // a pair of Joy-Cons split into two npads is two players
    int n = 0; for (int p = 0; p < DM_PLAYERS; p++) n += reported(p) + (reported(p) && joy_active(p) && joy_split(p) && split_npad(p) >= 0);
    return n;
}
static Result ctrl_support(int32_t *info, const int8_t *arg) {
    int count = dm_players_reported(), canceled = 0;
    int rails_was = (int)atomic_load(&g_rails_off), rails_split = 0;
    int rails_want = arg && dm_opmode() == 0 ? rails_want_off(arg) : rails_was;
    uint32_t bench_was = atomic_load(&g_benched), players_was = atomic_load(&g_players);
    // The game takes more players than it sees: those left out before count again, the lowest first
    for (int p = 1; arg && p < DM_PLAYERS && (arg[1] <= 0 || count < arg[1]); p++)
        if (atomic_load(&g_benched) >> p & 1) { bench_clear(1u << p); count = dm_players_reported(); }
    // Too few players, but a pair of Joy-Cons is two when each is held sideways (single assignment): the applet splits the pair, as the player does on a Switch, to reach the minimum.
    // In handheld mode, a request that takes player 1 off the rails frees player 1's Joy-Con pair to split too.
    if (arg && count < arg[0] && rails_want && !rails_was && dm_opmode() == 0 && atomic_load(&g_joy_sides[0]) == 3) {
        rails_set(1);
        rails_split = 1;
        count = dm_players_reported();
    }
    uint32_t split_by_applet = 0;
    for (int p = 0; arg && count < arg[0] && p < DM_PLAYERS; p++)
        if (reported(p) && joy_active(p) && atomic_load(&g_joy_sides[p]) == 3 && !(atomic_load(&g_pair_split) >> p & 1)) {
            joy_assign(player_seat(p), 1, 0);
            if (joy_split(p) && split_npad(p) >= 0) { split_by_applet |= 1u << p; count++; } else joy_assign(player_seat(p), 0, 0);
        }
    if (arg && arg[0] > count) {
        const char *keys = getenv("DM_KEYS"), *ctl = getenv("DM_CTL");
        int r = (keys && *keys) || (ctl && *ctl) ? -1 : front_ctrl_support(arg[0], arg[1]);   // blocks until the prompt closes; -1: no window
        if (r < 0) LOG("hid controller applet: %d to %d players wanted, %d connected: too few, closed as the player would (canceled)", arg[0], arg[1], count);
        else {
            int was = count; count = dm_players_reported();
            LOG("hid controller applet: %d to %d players wanted, %d connected: the prompt waited, %d now (%s)", arg[0], arg[1], was, count, r && arg[0] <= count ? "OK" : "canceled");
        }
        canceled = r <= 0 || arg[0] > count;
        if (canceled) {
            for (int p = 0; p < DM_PLAYERS; p++) if (split_by_applet >> p & 1) joy_assign(player_seat(p), 0, 0);
            if (split_by_applet && seats_sync(atomic_load(&g_players) & ~players_was)) styles_sync();   // who joined beside a half that is gone again
            if (rails_split && dm_opmode() == 0) rails_set(rails_was);
            count = dm_players_reported();
        }
    } else if (arg) LOG("hid controller applet: %d to %d players wanted, %d connected", arg[0], arg[1], count);
    if (!canceled && arg && dm_opmode() == 0) {
        rails_set(rails_want_off(arg));
        count = dm_players_reported();
    }
    // The controller applet assigns controllers anew in the styles the game supports now: any single Joy-Con whose single style is supported enters Single mode
    if (!canceled) {
        uint32_t single_sync = 0;
        for (int p = 0; p < DM_PLAYERS; p++) if (joy_active(p)) {
            uint32_t s = atomic_load(&g_joy_sides[p]), sup = joy_supported(p);
            if (s != 3) {
                uint32_t ss = s == 1 ? STYLE_JOYLEFT : STYLE_JOYRIGHT;
                if ((sup & ss) && !(atomic_fetch_or(&g_npad_single, 1u << p) >> p & 1)) single_sync = 1;
            } else if (joy_split(p) && (sup & (STYLE_JOYLEFT | STYLE_JOYRIGHT)) == (STYLE_JOYLEFT | STYLE_JOYRIGHT)) {
                uint32_t bits = SINGLE_BOTH(p);
                if ((atomic_fetch_or(&g_npad_single, bits) & bits) != bits) single_sync = 1;
            }
        }
        if (arg && arg[1] == 1 && seats_home()) single_sync = 1;
        if (seats_sync(~0u)) { single_sync = 1; count = dm_players_reported(); }
        if (single_sync) styles_sync();
    }
    for (int p = DM_PLAYERS - 1; arg && arg[1] > 0 && p > 0 && count > arg[1]; p--)
        if (reported(p)) { atomic_fetch_or(&g_benched, 1u << p); count = dm_players_reported(); }
    // Still too many: a split pair becomes one dual controller again when the game supports JoyDual
    for (int p = DM_PLAYERS - 1; arg && arg[1] > 0 && p >= 0 && count > arg[1]; p--)
        if (reported(p) && joy_active(p) && joy_split(p) && (joy_supported(p) & STYLE_JOYDUAL)) { joy_assign(player_seat(p), 0, 0); count = dm_players_reported(); }
    seats_check();
    // The lowest players stay: one left out before takes the place of a higher player that connected since
    for (int q = 1; arg && q < DM_PLAYERS; q++) if (atomic_load(&g_benched) >> q & 1)
        for (int p = DM_PLAYERS - 1; p > q; p--) if (reported(p)) {
            pthread_mutex_lock(&g_style_lock);
            uint32_t b = (atomic_load(&g_benched) | 1u << p) & ~(1u << q);
            seats_settle(atomic_load(&g_players), b, 0);
            atomic_store(&g_benched, b);
            pthread_mutex_unlock(&g_style_lock);
            break;
        }
    if (arg) {
        uint32_t bench_one = arg[1] == 1, bench_one_was = atomic_exchange(&g_bench_one, bench_one);
        if (atomic_load(&g_benched) != bench_was || bench_one != bench_one_was) { styles_sync(); note_merged(); }
    }
    if (arg && arg[1] > 0 && count > arg[1]) count = arg[1];   // a split pair of Joy-Cons on player 1 can still be one too many
    if (info) { info[0] = count; info[1] = (int32_t)connected_id(); }
    for (uint32_t id = 0; id < DM_PLAYERS; id++) { uint32_t st = style_of(id); if (st) LOG("hid controller applet: No%u: seat %d, style %#x, %s assignment", id + 1, seat_player(id) + 1, st, joy_assignment(id) ? "single" : "dual"); }
    return canceled ? RES_CTRL_CANCELED : RES_OK;
}
HLE_FORCE("_ZN2nn3hid21ShowControllerSupportEPNS0_27ControllerSupportResultInfoERKNS0_20ControllerSupportArgE", "controller applet; the host reports the connected players (fewer than the minimum: the front end's prompt waits for more, canceled without a window; more than the maximum: the highest are left out)",
          Result, h_hid_ShowCtrl, int32_t *info, const int8_t *arg) {
    DM_APPLET("controller support");
    return ctrl_support(info, arg);
}
// Six-axis sensor (accelerometer + gyroscope) of the connected controller. SixAxisSensorState (0x60): acceleration in G, angular velocity in revolutions / s, angle in revolutions,
// direction = the controller's three axes. At rest it lies flat: gravity (0, 0, -1), no rotation, the identity direction. While shaking (DM_BTN_SHAKE: the iPhone shaken, DmGamepad.m;
// Space on the Mac; DM_KEYS Shake) it moves side to side, x acceleration ±SHAKE_G with a yaw of ±SHAKE_REV, in whole cycles that end where they began. Samples are 5 ms apart on the
// guest clock, as the sensor's 200 Hz, and numbered by time, so a history read returns the samples at those times. Super Mario Odyssey reads all 16 entries of GetSixAxisSensorStates
// whatever count comes back (main+0x93fd84), takes the newest entry's acceleration for its swing detection (main+0x626244) and its angular velocity, angle and direction (main+0x5d72d4)
typedef struct { int64_t delta_ns, sampling; float acc[3], gyro[3], angle[3], dir[9]; uint32_t attributes, _pad; } SixAxisState;
_Static_assert(sizeof(SixAxisState) == 0x60, "SixAxisState");
enum { SIX_PERIOD_NS = 5000000 };
#define SHAKE_G 3.0
#define SHAKE_REV 1.5
static int shaking(uint64_t t) { return t >= atomic_load(&g_shake_t0) && t < atomic_load(&g_shake_end); }
// Live motion (dm_motion_set: a controller's gyro and accelerometer, front_mac.m / DmGamepad.m through motion_apple.h; dm_motion_set_switch: the iPhone's own, already in the
// Switch frame, DmGamepad.m): while a player's samples keep arriving (within
// MOTION_STALE_NS on the host clock) their six-axis sensor reports them (motion_fusion.h) instead of lying flat; a shake (DM_BTN_SHAKE) still adds its side-to-side acceleration.
// Each stream keeps its last LIVE_RING samples, stamped on the guest clock (live_ring): a history read or an IMU answer gives each 5 ms tick the sample at that tick's time,
// interpolated between the two around it, the IMU samples played back a sample interval late (DM_IMU_DELAY, six_source) so the ticks up to the clock's (answer_tick) lie between samples
// that have arrived, the newest held past its time only when a report stalls, so the SDK's sensor fusion gets a 200 Hz stream
// whatever the source's rate (GameController 60 to 1000 Hz, a Pro or Joy-Con 2 report's samples, the phone) and nothing made up beyond the newest sample. Before, every tick of an answer carried the newest
// sample, so the fusion saw a staircase of repeated samples. DM_MOTION=0 ignores live motion; DM_MOTION_AXES / DM_MOTION_ACC_SIGN map Apple's axes (motion_fusion.h);
// DM_MOTION_GAIN sets the tilt correction (default 0.5); DM_MOTION_LOG=1 logs player 1's mapped sample once a second, for checking the axes
enum { MOTION_STALE_NS = 300000000 };
#define MOTION_REST_GAP_NS 100000000ull   // motion_set_to: samples more than 100 ms apart break the rest window
// LIVE_RING samples cover 128 ms at 1 kHz and 1.28 s at 100 Hz, more than the 16 ticks (80 ms) an IMU answer reaches back at any source rate the host sees; 80 bytes each,
// about 340 KB for every stream of every player
enum { LIVE_RING = 128 };
#define LIVE_BLEND_MAX_NS 50000000ull   // live_at: past 50 ms between two samples, no blend of their directions
typedef struct { uint64_t t; float acc[3], gyro[3], angle[3], dir[9]; } motion_sample;   // t: the sample's host ns in the ring, guest ns once copied out (live_ring_copy); the SixAxisSensorState fields (motion_fill)
typedef struct { pthread_mutex_t mu; motion_state st; uint64_t last_ns, received_ns, logged; motion_sample ring[LIVE_RING]; unsigned head, count; motion_rest rest; motion_lag lag; } live_motion;
static live_motion g_motion[DM_PLAYERS] = {[0 ... DM_PLAYERS - 1] = {.mu = PTHREAD_MUTEX_INITIALIZER}};
static live_motion g_hid_motion[DM_PLAYERS] = {[0 ... DM_PLAYERS - 1] = {.mu = PTHREAD_MUTEX_INITIALIZER}};
static live_motion g_joy_motion[DM_PLAYERS][2] = {[0 ... DM_PLAYERS - 1] = {[0 ... 1] = {.mu = PTHREAD_MUTEX_INITIALIZER}}};   // each Joy-Con's own sensor (dm_motion_set_joy)
static live_motion g_phone_motion = {.mu = PTHREAD_MUTEX_INITIALIZER};
static live_motion g_stick_motion = {.mu = PTHREAD_MUTEX_INITIALIZER};
// Cross-source arbitration when GameController (g_motion) and paired passive HID (g_hid_motion) both stream for the same player (#4372):
// if HID shows sustained movement (rotation or tilt) for MOTION_HID_OVERRIDE_NS while GC stays static, prefer HID until GC moves or either stream clears.
#define MOTION_HID_OVERRIDE_NS 200000000ull
#define MOTION_HID_MOVE_GYRO 0.04f   // rev/s (~14.4 deg/s)
#define MOTION_HID_MOVE_ACC 0.15f    // G (~8.6 deg tilt)
#define MOTION_GC_STILL_GYRO 0.005f  // rev/s (~1.8 deg/s)
#define MOTION_GC_STILL_ACC 0.05f    // G
#define MOTION_GC_WAKE_GYRO 0.02f    // rev/s (~7.2 deg/s)
#define MOTION_GC_WAKE_ACC 0.10f     // G
typedef struct {
    pthread_mutex_t mu;
    _Atomic int gc_static;
    int gc_seen, hid_seen;
    uint64_t gc_ns, hid_ns, disagree_since;
    float gc_acc[3], gc_gyro[3], gc_ref_acc[3];
    float hid_acc[3], hid_ref_acc[3];
} motion_gc_arb;
static motion_gc_arb g_motion_arb[DM_PLAYERS] = {[0 ... DM_PLAYERS - 1] = {.mu = PTHREAD_MUTEX_INITIALIZER}};
static float motion_vec_norm(const float v[3]) { return sqrtf(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]); }
static float motion_vec_dist(const float a[3], const float b[3]) { float d[3] = {a[0] - b[0], a[1] - b[1], a[2] - b[2]}; return motion_vec_norm(d); }
static void motion_arb_reset(int p) {
    if (p < 0 || p >= DM_PLAYERS) return;
    motion_gc_arb *a = &g_motion_arb[p];
    pthread_mutex_lock(&a->mu);
    a->gc_seen = a->hid_seen = 0; a->gc_ns = a->hid_ns = a->disagree_since = 0;
    atomic_store_explicit(&a->gc_static, 0, memory_order_relaxed);
    pthread_mutex_unlock(&a->mu);
}
static void motion_arb_sample(int p, int is_hid, const float acc[3], const float gyro[3], uint64_t now) {
    motion_gc_arb *a = &g_motion_arb[p];
    pthread_mutex_lock(&a->mu);
    if (!is_hid) {
        int stale = !a->gc_seen || now < a->gc_ns || now - a->gc_ns > MOTION_STALE_NS;
        a->gc_seen = 1; a->gc_ns = now;
        memcpy(a->gc_acc, acc, sizeof a->gc_acc); memcpy(a->gc_gyro, gyro, sizeof a->gc_gyro);
        if (stale) {
            memcpy(a->gc_ref_acc, acc, sizeof a->gc_ref_acc);
            if (a->hid_seen) memcpy(a->hid_ref_acc, a->hid_acc, sizeof a->hid_ref_acc);
            a->disagree_since = 0;
            atomic_store_explicit(&a->gc_static, 0, memory_order_relaxed);
        } else {
            float gn = motion_vec_norm(gyro), ad = motion_vec_dist(acc, a->gc_ref_acc);
            if (atomic_load_explicit(&a->gc_static, memory_order_relaxed)) {
                if (gn >= MOTION_GC_WAKE_GYRO || ad >= MOTION_GC_WAKE_ACC) {
                    memcpy(a->gc_ref_acc, acc, sizeof a->gc_ref_acc);
                    if (a->hid_seen) memcpy(a->hid_ref_acc, a->hid_acc, sizeof a->hid_ref_acc);
                    a->disagree_since = 0;
                    atomic_store_explicit(&a->gc_static, 0, memory_order_relaxed);
                    LOG("[hid] motion player %d: GameController motion active again; returning to GameController", p + 1);
                }
            } else if (gn >= MOTION_GC_STILL_GYRO || ad >= MOTION_GC_STILL_ACC) {
                memcpy(a->gc_ref_acc, acc, sizeof a->gc_ref_acc);
                if (a->hid_seen) memcpy(a->hid_ref_acc, a->hid_acc, sizeof a->hid_ref_acc);
                a->disagree_since = 0;
            }
        }
    } else {
        int stale = !a->hid_seen || now < a->hid_ns || now - a->hid_ns > MOTION_STALE_NS;
        a->hid_seen = 1; a->hid_ns = now;
        memcpy(a->hid_acc, acc, sizeof a->hid_acc);
        if (stale) {
            memcpy(a->hid_ref_acc, acc, sizeof a->hid_ref_acc);
            a->disagree_since = 0;
            atomic_store_explicit(&a->gc_static, 0, memory_order_relaxed);
        } else if (a->gc_seen && now >= a->gc_ns && now - a->gc_ns <= MOTION_STALE_NS && !atomic_load_explicit(&a->gc_static, memory_order_relaxed)) {
            int hid_moving = motion_vec_norm(gyro) >= MOTION_HID_MOVE_GYRO || motion_vec_dist(acc, a->hid_ref_acc) >= MOTION_HID_MOVE_ACC;
            int gc_still = motion_vec_norm(a->gc_gyro) < MOTION_GC_STILL_GYRO && motion_vec_dist(a->gc_acc, a->gc_ref_acc) < MOTION_GC_STILL_ACC;
            if (hid_moving && gc_still) {
                if (!a->disagree_since) a->disagree_since = now;
                else if (now >= a->disagree_since && now - a->disagree_since >= MOTION_HID_OVERRIDE_NS) {
                    a->disagree_since = 0;
                    atomic_store_explicit(&a->gc_static, 1, memory_order_relaxed);
                    LOG("[hid] motion player %d: GameController motion stays static while controller HID moves; using controller HID", p + 1);
                }
            } else a->disagree_since = 0;
        }
    }
    pthread_mutex_unlock(&a->mu);
}
int dm_stick_motion_enabled(void) { return atomic_load(&g_stick_motion_on); }
void dm_stick_motion_set(int enabled) {
    live_motion *m = &g_stick_motion;
    pthread_mutex_lock(&m->mu);
    motion_reset(&m->st);
    m->last_ns = 0;
    m->count = 0;
    motion_lag_reset(&m->lag);
    atomic_store(&g_stick_motion_on, !!enabled);
    pthread_mutex_unlock(&m->mu);
}
// Called with the stream locked. Store the sample on the host clock; guest clock lag is applied when read.
static void motion_store(live_motion *m, uint64_t t, uint64_t now) {
    if (m->last_ns) motion_lag_add(&m->lag, now - m->last_ns);
    m->last_ns = t; m->received_ns = now;
    if (!m->count) m->head = 0;
    motion_sample *r = &m->ring[(m->head + m->count) % LIVE_RING];
    r->t = t; motion_fill(&m->st, r->acc, r->gyro, r->angle, r->dir);
    if (m->count < LIVE_RING) m->count++; else m->head = (m->head + 1) % LIVE_RING;
}
static float stick_motion_rate(int32_t axis) {
    const float deadzone = 0.15f;
    float travel = fminf(1.f, fabsf((float)axis / DM_STICK_MAX));
    float speed = fmaxf(0.f, (travel - deadzone) / (1.f - deadzone));
    return copysignf((float)M_PI * speed * speed, (float)axis);
}
// A deflected stick turns the virtual controller; neutral stops it at its current pose. This lets a motion puzzle hold a tilt or turn all the way over.
static live_motion *stick_motion_sample(motion_state *out) {
    live_motion *m = &g_stick_motion;
    pthread_mutex_lock(&m->mu);
    if (!dm_stick_motion_enabled()) { pthread_mutex_unlock(&m->mu); return NULL; }
    uint64_t now = now_ns();
    if (!m->last_ns || now > m->last_ns) {
        uint64_t keys = atomic_load(&g_axes), script = atomic_load(&g_sc_axes[0]);
        int32_t x = pick(ax(keys, 2), ax(script, 2)), y = pick(ax(keys, 3), ax(script, 3));
        uint32_t players = pad_sources(0);
        for (int p = 0; p < DM_PLAYERS; p++) if (players >> p & 1) {
            uint64_t pad = atomic_load(&g_pad_axes[p]);
            x = pick(x, ax(pad, 2)); y = pick(y, ax(pad, 3));
        }
        if (atomic_load(&g_hold)) x = y = 0;
        const float rate[3] = {-stick_motion_rate(y), stick_motion_rate(x), 0};
        const motion_map identity = {{0, 1, 2}, {1, 1, 1}, 1, 1};
        float dt = m->last_ns ? fminf((float)(now - m->last_ns) / 1e9f, 0.05f) : 0;
        motion_update(&m->st, &identity, m->st.acc, rate, dt, 0);
        for (int i = 0; i < 3; i++) m->st.acc[i] = -m->st.R[2][i];
        motion_store(m, now, now);
    }
    if (out) *out = m->st;
    pthread_mutex_unlock(&m->mu);
    return m;
}
static pthread_once_t g_motion_once = PTHREAD_ONCE_INIT;
static motion_map g_motion_map; static float g_motion_gain = 0.5f; static int g_motion_off, g_motion_log, g_phone_mode;
static void motion_env(void) {
    const char *e = getenv("DM_MOTION"); g_motion_off = e && !atoi(e);
    if (!motion_map_parse(&g_motion_map, getenv("DM_MOTION_AXES"))) LOG("[hid] DM_MOTION_AXES='%s' is not like \"x,-z,y\": using x,y,z", getenv("DM_MOTION_AXES"));
    if ((e = getenv("DM_MOTION_ACC_SIGN")) && atof(e) < 0) g_motion_map.acc_sign = -1;
    if ((e = getenv("DM_MOTION_GAIN"))) g_motion_gain = (float)atof(e);
    g_motion_log = (e = getenv("DM_MOTION_LOG")) && atoi(e);
    e = getenv("DM_PHONE_MOTION"); g_phone_mode = !e || !strcmp(e, "auto") ? -1 : !!atoi(e);
}
static void motion_set_to(live_motion *m, int p, const float acc[3], const float rot[3], int source, uint64_t sample_ns);
static void motion_set(int p, const float acc[3], const float rot[3], int source, uint64_t sample_ns) {
    if (p < 0 || p >= DM_PLAYERS || (source == 1 && p)) return;
    motion_set_to(source == 1 ? &g_phone_motion : source == 2 ? &g_hid_motion[p] : &g_motion[p], p, acc, rot, source, sample_ns);
}
// DM_IMU_LOG=<n> (diagnostic, for checking a real controller against the host's synthetic samples): every n-th raw motion sample as the host receives it, per stream (the source,
// player, the sample's host time, acceleration in G and rotation in rad/s as the front end gave them, before any axis map), every n-th GetNpadImuSamples answer (the handle,
// how many, their sampling numbers, the newest one's values in m/s^2 and rad/s, and whether live motion drove it), every n-th GetSixAxisSensorStates / GetSixAxisSensorState answer
// (connected and disconnected on separate counters: handle, count, sampling numbers, newest acc, gyro, angle, 3x3 direction, live/synthetic, held ticks and playout delay), and
// six-axis setup calls (GetSixAxisSensorHandles, StartSixAxisSensor, StopSixAxisSensor, SetGyroscopeZeroDriftMode: first IMU_LOG_SETUP_BURST calls, then every n-th). One line each
static _Atomic int g_imu_log = -1;   // -1 unread, 0 off, else n
static int imu_log_every(void) {
    int n = atomic_load(&g_imu_log);
    if (n < 0) { const char *e = getenv("DM_IMU_LOG"); n = e ? atoi(e) : 0; if (n < 0) n = 0; atomic_store(&g_imu_log, n); }
    return n;
}
static int imu_log_due(_Atomic uint64_t *count) { int n = imu_log_every(); return n > 0 && atomic_fetch_add(count, 1) % (uint64_t)n == 0; }
enum { IMU_LOG_SETUP_BURST = 8 };
static int imu_log_setup_due(_Atomic uint64_t *count) {
    int n = imu_log_every(); if (n <= 0) return 0;
    uint64_t c = atomic_fetch_add(count, 1);
    return c < IMU_LOG_SETUP_BURST || c % (uint64_t)n == 0;
}
static void motion_set_to(live_motion *m, int p, const float acc[3], const float rot[3], int source, uint64_t sample_ns) {
    static _Atomic uint64_t raw_count[5];   // per kind of stream: gc, phone, hid, joyL, joyR (a shared count logged every n-th of the HID and Joy-Con streams together, always one of them)
    int kind = source == 2 ? (m == &g_joy_motion[p][0] ? 3 : m == &g_joy_motion[p][1] ? 4 : 2) : source & 1;
    if (imu_log_due(&raw_count[kind]))
        LOG("imu raw %s p%d t=%.4f (%.1f ms before arrival) acc %+.4f %+.4f %+.4f G rot %+.4f %+.4f %+.4f rad/s", source == 1 ? "phone" : source == 2 ? (m == &g_joy_motion[p][0] ? "joyL" : m == &g_joy_motion[p][1] ? "joyR" : "hid") : "gc",
            p + 1, (double)(sample_ns ? sample_ns : now_ns()) / 1e9, sample_ns ? (double)((int64_t)(now_ns() - sample_ns)) / 1e6 : 0.0, acc[0], acc[1], acc[2], rot[0], rot[1], rot[2]);
    pthread_once(&g_motion_once, motion_env); if (g_motion_off) return;
    // A stream's first sample of all zeros is no reading yet (a sensor at rest reads 1 G): a Joy-Con 2's first report carries one, which put a 0 G sample into the history. Later
    // zeros can be a real free fall (motion_apple.h), so only a stream with nothing fresh drops them
    if (!acc[0] && !acc[1] && !acc[2] && !rot[0] && !rot[1] && !rot[2]) {
        pthread_mutex_lock(&m->mu); int fresh = m->last_ns && now_ns() - m->received_ns <= MOTION_STALE_NS; pthread_mutex_unlock(&m->mu);
        if (!fresh) return;
    }
    static motion_map identity = {{0, 1, 2}, {1, 1, 1}, 1, 1};
    // Each transport owns its orientation. HID batches carry three sample times; arrival time controls freshness, never their integration intervals.
    uint64_t now = now_ns(), t = sample_ns ? sample_ns : now;
    if (!t || t > now || now - t > MOTION_STALE_NS) return;
    pthread_mutex_lock(&m->mu);
    if (!m->last_ns || now - m->received_ns > MOTION_STALE_NS) { motion_reset(&m->st); m->last_ns = 0; m->count = 0; motion_lag_reset(&m->lag); if (m->received_ns) motion_rest_reset(&m->rest); }   // stale: forget the offset too
    else if (t - m->last_ns > MOTION_REST_GAP_NS) motion_rest_break(&m->rest);   // a gap: the rest window starts again
    if (m->last_ns && t <= m->last_ns) { pthread_mutex_unlock(&m->mu); return; }
    float dt = m->last_ns && t > m->last_ns ? (float)((double)(t - m->last_ns) / 1e9) : 0;
    // GameController reports the gyro with its rest offset (a DualSense: 0.34, 0.20, -0.66 deg/s): the host learns it while the controller rests and takes it off (motion_rest),
    // as the Joy-Con 2 front end does for its own (s2_rest); the HID and phone sources come corrected
    float rc[3]; if (!source) { motion_rest_update(&m->rest, acc, rot, (double)t / 1e9); motion_rest_apply(&m->rest, rot, (double)t / 1e9, rc); rot = rc; }
    motion_update(&m->st, source ? &identity : &g_motion_map, acc, rot, dt, g_motion_gain);
    if (g_motion_log && !p && t - m->logged > 1000000000ull) {
        m->logged = t;
        LOG("[hid] motion player 1 (%s): acc %+.2f %+.2f %+.2f G, gyro %+.3f %+.3f %+.3f rev/s (flat and still should read acc 0 0 -1)",
            source == 1 ? "phone" : source == 2 ? "controller HID" : "controller", m->st.acc[0], m->st.acc[1], m->st.acc[2], m->st.gyro[0], m->st.gyro[1], m->st.gyro[2]);
    }
    motion_store(m, t, now);
    float acc_cur[3], gyro_cur[3];
    memcpy(acc_cur, m->st.acc, sizeof acc_cur); memcpy(gyro_cur, m->st.gyro, sizeof gyro_cur);
    pthread_mutex_unlock(&m->mu);
    if (!source || m == &g_hid_motion[p]) motion_arb_sample(p, source == 2, acc_cur, gyro_cur, now);
}
void dm_motion_set(int p, const float acc[3], const float rot[3]) { motion_set(p, acc, rot, 0, 0); }
void dm_motion_set_switch(int p, const float acc[3], const float rot[3]) { motion_set(p, acc, rot, 1, 0); }
void dm_motion_set_hid(int p, const float acc[3], const float rot[3], uint64_t t) { if (t) motion_set(p, acc, rot, 2, t); }
void dm_motion_set_joy(int p, int side, const float acc[3], const float rot[3], uint64_t t) {
    if (t && p >= 0 && p < DM_PLAYERS && (side == 0 || side == 1)) { atomic_fetch_or(&g_joy_reported[p], 1u << side); motion_set_to(&g_joy_motion[p][side], p, acc, rot, 2, t); }
}
void dm_motion_clear_joy(int p, int side) {
    if (p < 0 || p >= DM_PLAYERS || (side != 0 && side != 1)) return;
    pthread_mutex_lock(&g_joy_motion[p][side].mu); g_joy_motion[p][side].last_ns = 0; pthread_mutex_unlock(&g_joy_motion[p][side].mu);
}
void dm_motion_clear(int p) {
    if (p < 0 || p >= DM_PLAYERS) return;
    pthread_mutex_lock(&g_motion[p].mu); g_motion[p].last_ns = 0; motion_rest_reset(&g_motion[p].rest); pthread_mutex_unlock(&g_motion[p].mu);   // another controller may take the player
    motion_arb_reset(p);
}
void dm_motion_clear_hid(int p) {
    if (p < 0 || p >= DM_PLAYERS) return;
    pthread_mutex_lock(&g_hid_motion[p].mu); g_hid_motion[p].last_ns = 0; pthread_mutex_unlock(&g_hid_motion[p].mu);
    motion_arb_reset(p);
}
static uint64_t motion_copy(live_motion *m, motion_state *out) {   // a source's timestamp while it is fresh (0 when not), and a copy of its state when out is given
    uint64_t t;
    pthread_mutex_lock(&m->mu);
    t = m->last_ns && now_ns() - m->received_ns <= MOTION_STALE_NS ? m->last_ns : 0;
    if (t && out) *out = m->st;
    pthread_mutex_unlock(&m->mu);
    return t;
}
// The live stream behind player p (its controller's GameController stream, else its HID one; in a one-player game the freshest of every merged player's; player 1 the phone as
// DM_PHONE_MOTION says), with a copy of its state when out is given; NULL while none is fresh
static live_motion *motion_pick(int p, motion_state *out) {
    if (p < 0 || p >= DM_PLAYERS) return NULL;
    if (!p && dm_stick_motion_enabled()) {
        live_motion *m = stick_motion_sample(out);
        if (m) return m;
    }
    pthread_once(&g_motion_once, motion_env);
    if (!p && g_phone_mode > 0) return motion_copy(&g_phone_motion, out) ? &g_phone_motion : NULL;
    // Match the button path: in a one-player game, a controller in another slot also drives player 1.
    uint32_t src = p ? 1u << p : 1u | merged_players(); uint64_t newest = 0; live_motion *best = NULL;
    for (int i = 0; i < DM_PLAYERS; i++) if (src >> i & 1) {
        int hid_first = atomic_load_explicit(&g_motion_arb[i].gc_static, memory_order_relaxed);
        live_motion *m = hid_first ? &g_hid_motion[i] : &g_motion[i]; uint64_t t = motion_copy(m, NULL);
        if (!t) { m = hid_first ? &g_motion[i] : &g_hid_motion[i]; t = motion_copy(m, NULL); }
        if (t > newest) { newest = t; best = m; }
    }
    if (!best && !p && g_phone_mode < 0 && motion_copy(&g_phone_motion, NULL)) best = &g_phone_motion;
    if (best && out && !motion_copy(best, out)) best = NULL;   // gone stale since: none
    return best;
}
static int motion_live(int p, motion_state *out) { return motion_pick(p, out) != NULL; }
// One Joy-Con's sensor: its own stream while fresh; NULL (the host's flat sensor) once it has reported its own motion and is still attached but its stream went quiet (a
// Joy-Con 2 skipping reports, for any length of time), as the pad's merged stream holds the controller in another frame (a sideways Joy-Con's, a quarter turn away); else
// the pad's merged one (a controller that reports no per-Joy-Con motion, or a Joy-Con not attached)
static int joy_own(int p, int side) {   // 1: its own stream is fresh, 0: it went quiet, -1: none
    pthread_once(&g_motion_once, motion_env); if (g_motion_off) return -1;
    if (motion_copy(&g_joy_motion[p][side], NULL)) return 1;
    return atomic_load(&g_joy_reported[p]) >> side & atomic_load(&g_joy_sides[p]) >> side & 1 ? 0 : -1;
}
static live_motion *motion_joy_pick(int p, int side, motion_state *out) {
    if (p < 0 || p >= DM_PLAYERS || (side != 0 && side != 1)) return motion_pick(p, out);
    int own = joy_own(p, side);
    if (own > 0 && (!out || motion_copy(&g_joy_motion[p][side], out))) return &g_joy_motion[p][side];
    return own == 0 ? NULL : motion_pick(p, out);
}
// A stream's history from guest time `from` on, copied under its lock while the stream is still fresh (the input thread holds that lock only to add a sample): the newest samples
// back to the first at or before `from` (one before the window, for interpolating its start), oldest first, their times turned into guest ns with the guest clock's lag now;
// *n of them, 0 when the stream went stale, and *lag the playout delay the stream needs (motion_lag). The times only shift by the current lag, so they stay in order through
// a change of lag. A frozen or DM_DETCLOCK guest clock (guest_clock_pinned) maps every sample to one time, so only the newest is copied: the state now
static void live_ring_copy(live_motion *m, uint64_t from, motion_sample *out, unsigned *n, uint64_t *lag) {
    int pinned = guest_clock_pinned();
    pthread_mutex_lock(&m->mu);
    unsigned k = 0; *lag = m->lag.delay_ns;
    if (m->last_ns && now_ns() - m->received_ns <= MOTION_STALE_NS) {
        while (k < m->count) { k++; if (pinned || guest_ns_at_host_time(m->ring[(m->head + m->count - k) % LIVE_RING].t) <= from) break; }
        for (unsigned i = 0; i < k; i++) out[i] = m->ring[(m->head + m->count - k + i) % LIVE_RING];
    }
    pthread_mutex_unlock(&m->mu);
    for (unsigned i = 0; i < k; i++) out[i].t = guest_ns_at_host_time(out[i].t);
    *n = k;
}
// The sample at guest time t from a history (oldest first, n >= 1): interpolated between the samples around t, the oldest before it, the newest held after it (never
// extrapolated)
// Returns 1 when the tick carries no change of its own: held (before the oldest or past the newest sample, or a single sample) or between two samples that read alike
static int live_at(const motion_sample *r, unsigned n, uint64_t t, motion_sample *o) {
    if (t <= r[0].t) { *o = r[0]; o->t = t; return 1; }
    if (t >= r[n - 1].t) { *o = r[n - 1]; o->t = t; return 1; }
    unsigned lo = 0, hi = n - 1;   // r[lo].t < t < r[hi].t: bisect
    while (hi - lo > 1) { unsigned mid = (lo + hi) / 2; if (r[mid].t <= t) lo = mid; else hi = mid; }
    const motion_sample *a = &r[lo], *b = &r[hi];
    float f = (float)((double)(t - a->t) / (double)(b->t - a->t));
    o->t = t;
    for (int i = 0; i < 3; i++) { o->acc[i] = a->acc[i] + (b->acc[i] - a->acc[i]) * f; o->gyro[i] = a->gyro[i] + (b->gyro[i] - a->gyro[i]) * f; o->angle[i] = a->angle[i] + (b->angle[i] - a->angle[i]) * f; }
    // direction: the two rotations blended and made a rotation again (normalized lerp; a 5 ms step turns far less than the angle where that departs from a slerp). Samples more
    // than LIVE_BLEND_MAX_NS apart, or a blend that nearly vanishes (rotations about half a turn apart: a column shorter than 0.5), take the nearer sample's direction instead,
    // so the direction is always a rotation
    const motion_sample *near = f < 0.5f ? a : b;
    memcpy(o->dir, near->dir, sizeof o->dir);
    int same = !memcmp(a->acc, b->acc, sizeof a->acc) && !memcmp(a->gyro, b->gyro, sizeof a->gyro);   // NOLINT(bugprone-suspicious-memory-comparison): a held sample is the same floats bit for bit, which is what "same" means here
    if (b->t - a->t > LIVE_BLEND_MAX_NS) return same;
    float R[3][3]; for (int i = 0; i < 3; i++) for (int j = 0; j < 3; j++) R[i][j] = a->dir[3 * i + j] + (b->dir[3 * i + j] - a->dir[3 * i + j]) * f;
    for (int j = 0; j < 3; j++) if (R[0][j] * R[0][j] + R[1][j] * R[1][j] + R[2][j] * R[2][j] < 0.25f) return same;
    m3_orthonormalize(R);
    for (int i = 0; i < 3; i++) for (int j = 0; j < 3; j++) o->dir[3 * i + j] = R[i][j];
    return same;
}
// The newest tick an answer reaches: the guest clock's current tick, live or not (a tick past the newest sample holds that sample: a source's latency of a few ticks), and never
// below the last tick answered for that handle (a high-water mark per handle and kind of answer), so the sampling numbers a game reads never go back: not when another thread
// read the clock a moment earlier, nor when the source changes. Before, a live answer ended at the newest sample's tick: a first sample stamped a few ticks late, or a switch
// between a controller's GameController and HID streams with different latencies, took the numbers back, and a game polling faster than its controller reported read the same
// numbers again, then a jump when the controller stopped. HWM_SLOTS handles per kind; an unknown handle past them goes by the clock alone
enum { HWM_SLOTS = 64, HWM_BACK_TICKS = 200 };   // 200 ticks: 1 s
// Each slot also keeps the playout delay last applied to that handle and when (answer_delay)
typedef struct { _Atomic uint32_t key[HWM_SLOTS]; _Atomic int64_t tick[HWM_SLOTS]; _Atomic uint64_t delay[HWM_SLOTS], delay_at[HWM_SLOTS]; } tick_hwm;
static tick_hwm g_hwm_states, g_hwm_imu;
static int hwm_slot(tick_hwm *w, uint32_t h) {   // the handle's slot, taken on first use; -1 when all are taken
    uint32_t key = h | 1u << 31;   // never 0 (a free slot)
    for (unsigned i = 0, at = (h * 2654435761u) % HWM_SLOTS; i < HWM_SLOTS; i++, at = (at + 1) % HWM_SLOTS) {
        uint32_t k = atomic_load(&w->key[at]);
        if (!k) { uint32_t z = 0; if (!atomic_compare_exchange_strong(&w->key[at], &z, key) && z != key) continue; k = key; }
        if (k == key) return (int)at;
    }
    return -1;
}
static int64_t answer_tick(tick_hwm *w, uint32_t h, int64_t now_tick) {
    int at = hwm_slot(w, h);
    if (at >= 0) {
        int64_t prev = atomic_load(&w->tick[at]);
        // a mark more than HWM_BACK_TICKS ahead of the clock means the clock went back (a reset, a restored state): start again from the clock, not pinned to the old mark
        while ((prev < now_tick || prev - now_tick > HWM_BACK_TICKS) && !atomic_compare_exchange_weak(&w->tick[at], &prev, now_tick)) {}
        return prev > now_tick && prev - now_tick <= HWM_BACK_TICKS ? prev : now_tick;
    }
    return now_tick;
}
// The playout delay an answer applies to a live stream's data (not to its sampling numbers): the target (DM_IMU_DELAY / DM_SIX_DELAY, else the stream's motion_lag) reached at
// no more than LIVE_DELAY_SLEW of the guest time passed since the handle's last answer. A delay that jumped between answers would replay or skip the stream's data (the numbers
// stay monotone, but data time minus tick time jumps: 25 ms at 300 deg/s is 7.5 degrees); slewed under 1, the data time of the ticks a game takes keeps going forward, 5% faster
// or slower while the delay settles (a new stream, a stale restart, another stream behind the handle). The first answer, one after a second without any, or one after the clock
// went back takes the target at once: nothing was fed just before it to jump from
#define LIVE_DELAY_SLEW 0.05
#define LIVE_DELAY_MAX_NS MOTION_LAG_MAX_NS   // the most either path delays (DM_IMU_DELAY / DM_SIX_DELAY are bounded by it too)
// DM_SIX_DELAY / DM_IMU_DELAY (imu_env_read): each path's delay in ns, -1 for the stream's own (motion_lag). GetSixAxisSensorStates [0] defaults to none: a Switch 1 game
// reads the newest state each frame (aiming, steering), so a delay only adds latency, and a few held ticks cost it nothing. GetNpadImuSamples [1] defaults to the stream's own:
// the SDK's sensor fusion integrates every tick
static _Atomic int64_t g_live_delay_cfg[2] = {0, -1};
#define LIVE_DELAY_IDLE_NS 1000000000ull
static uint64_t answer_delay(tick_hwm *w, uint32_t h, uint64_t target, uint64_t now) {
    int at = hwm_slot(w, h);
    if (at < 0) return target;
    uint64_t prev = atomic_load(&w->delay[at]), when = atomic_load(&w->delay_at[at]), d = target;
    if (when && now >= when && now - when <= LIVE_DELAY_IDLE_NS) {
        uint64_t step = (uint64_t)((double)(now - when) * LIVE_DELAY_SLEW);
        if (target > prev + step) d = prev + step;
        else if (target + step < prev) d = prev - step;
    }
    atomic_store(&w->delay[at], d); atomic_store(&w->delay_at[at], now ? now : 1);
    return d;
}
static void six_sample_live(SixAxisState *s, int64_t samp, const motion_sample *ms, int shakes) {
    memset(s, 0, sizeof *s);
    uint64_t t = (uint64_t)samp * SIX_PERIOD_NS;
    s->delta_ns = SIX_PERIOD_NS; s->sampling = samp; s->attributes = 1;
    memcpy(s->acc, ms->acc, sizeof s->acc); memcpy(s->gyro, ms->gyro, sizeof s->gyro); memcpy(s->angle, ms->angle, sizeof s->angle); memcpy(s->dir, ms->dir, sizeof s->dir);
    if (shakes && shaking(t)) s->acc[0] += (float)(SHAKE_G * sin(2 * M_PI * SHAKE_HZ * (double)(t - atomic_load(&g_shake_t0)) / 1e9));
}
static void six_sample(SixAxisState *s, int64_t samp, int shakes) {
    memset(s, 0, sizeof *s);
    uint64_t t = (uint64_t)samp * SIX_PERIOD_NS;
    s->delta_ns = SIX_PERIOD_NS; s->sampling = samp; s->attributes = 1;   // IsConnected
    s->acc[2] = -1;
    double yaw = 0;
    if (shakes && shaking(t)) {
        double ph = 2 * M_PI * SHAKE_HZ * (double)(t - atomic_load(&g_shake_t0)) / 1e9;
        s->acc[0] = (float)(SHAKE_G * sin(ph));
        s->gyro[2] = (float)(SHAKE_REV * sin(ph));
        yaw = SHAKE_REV / (2 * M_PI * SHAKE_HZ) * (1 - cos(ph)); s->angle[2] = (float)yaw;
    }
    float c = (float)cos(2 * M_PI * yaw), sn = (float)sin(2 * M_PI * yaw);
    s->dir[0] = c; s->dir[1] = sn; s->dir[3] = -sn; s->dir[4] = c; s->dir[8] = 1;
}
// SixAxisSensorHandle, as the console's SDK makes it (nn::hid::utility::GetSixAxisSensorHandle, sdk+0x6d8490 in Nintendo Switch Sports Resort's SDK 22; its GetSixAxisSensorHandles,
// GetNpadImuHandles and GetSensorFusionHandles all call it): byte 0 the NpadStyleIndex (3 full key or GameCube, 4 handheld, 5 Joy-Con pair, 6 left Joy-Con, 7 right Joy-Con), byte 1
// the npad id, byte 2 the device (0 the left and 1 the right sensor of two; SDK 22 gives a full-key or handheld controller's single sensor device 2). The host's own handles
// (GetSixAxisSensorHandles below) use the same numbering, so a handle from either reads the same everywhere. They used to carry the style's bit number in byte 0, and the SDK's IMU
// handles that the fusion passes to GetNpadImuSamples (0x5 / 0x10005 for a pair on No1) read as style bit 5, never connected: no samples, and Nintendo Switch Sports Resort's
// fusion never ran. six_style_bit: the style bit of a handle's style index, -1 for an index the host has no style for or a device past 2 (any style takes devices 0 to 2, as the
// host's check always did: SDKs differ in which device they give a style, and six_source picks a pair's side from bit 0 of the device). The styles made of two Joy-Cons (handheld, dual) have two sensors in the host's handles, the others one. A handle reads as connected while its controller is connected
// in that style; otherwise its entries are zero (not connected) and the count 0. Only player 1's controller shakes (DM_BTN_SHAKE comes from the keyboard, the iPhone and DM_KEYS,
// all player 1)
enum { SIX_IDX_FULLKEY = 3, SIX_IDX_HANDHELD = 4, SIX_IDX_JOYDUAL = 5, SIX_IDX_JOYLEFT = 6, SIX_IDX_JOYRIGHT = 7 };
static int six_style_bit(uint32_t h) {
    uint32_t idx = h & 0xff, dev = h >> 16 & 0xff;
    if (idx < SIX_IDX_FULLKEY || idx > SIX_IDX_JOYRIGHT || dev > 2) return -1;
    return (int)(idx - SIX_IDX_FULLKEY);   // FullKey .. JoyRight are style bits 0 .. 4
}
static int six_connected(uint32_t h) { int b = six_style_bit(h); return b >= 0 && (style_of(h >> 8 & 0xff) >> b & 1); }
// The style index of a style set as the SDK's utility picks it: the first of FullKey (or GameCube, bit 5), Handheld, JoyDual (or its Joy-Con 2 form, bit 12), JoyLeft (13), JoyRight (14);
// 0 (no sensor) for none of them
static uint32_t six_style_index(uint32_t style) {
    if (style & (STYLE_FULLKEY | 1u << 5)) return SIX_IDX_FULLKEY;
    if (style & STYLE_HANDHELD) return SIX_IDX_HANDHELD;
    if (style & (STYLE_JOYDUAL | STYLE_JOYDUAL2)) return SIX_IDX_JOYDUAL;
    if (style & (STYLE_JOYLEFT | STYLE_JOYLEFT2)) return SIX_IDX_JOYLEFT;
    if (style & (STYLE_JOYRIGHT | STYLE_JOYRIGHT2)) return SIX_IDX_JOYRIGHT;
    return 0;
}
// The motion behind a handle: a Joy-Con npad's own Joy-Con, else its player's controller. Fills src with that stream's history (live_ring_copy) and returns its count: 0 when no
// live stream is fresh (the sensor lies flat). Also whether it shakes
typedef struct { motion_sample r[LIVE_RING]; unsigned n; uint64_t delay; } live_hist;   // delay: the playout delay its times carry (six_source)
static pthread_once_t g_imu_once; static void imu_env_read(void);   // DM_IMU_DELAY and the rest (below, at the IMU state)
// The stream behind a handle (NULL: the host's flat sensor). A Joy-Con npad reads its own Joy-Con, a real L + R pair the game takes as a pair (KIND_DUAL) each handle its own
// half. A whole controller reads its player's merged stream, except Joy-Cons the game is shown as a pair (pad_style: a game such as Nintendo Switch Sports Resort supports JoyDual
// but no single Joy-Con style), which read the Joy-Cons' own streams in the frame of a Joy-Con of a pair (upright), as the game takes a JoyDual sensor to be; the merged stream
// holds a single Joy-Con in the frame of one held sideways, a quarter turn away. Both halves there (a pair in another player's slot of a one-player game, merged_players): each
// handle its own half. A single Joy-Con from the start: both handles read it, not one of them a flat sensor, as Switch Sports Resort read device 0 (the left half's) 50 times as
// often as device 1 with a right Joy-Con alone, so a flat device 0 would leave its racket still. A pair that lost a half: the missing half's handle lies flat, as its sensor is
// gone, rather than taking the other half's stream mid-game (a jump to another controller's frame)
static live_motion *six_stream(uint32_t h, npad_ref ref, int pl) {
    int dev = (int)(h >> 16 & 1);
    if (ref.kind >= KIND_DUAL) {
        int side = ref.kind == KIND_LEFT ? 0 : ref.kind == KIND_RIGHT ? 1 : dev;
        if (ref.kind != KIND_DUAL && side != dev && atomic_load(&g_joy_sides[ref.pad]) != 3 && atomic_load(&g_joy_paired[ref.pad])) return NULL;
        return motion_joy_pick(ref.pad, side, NULL);
    }
    if (pl >= 0 && pl < DM_PLAYERS && kind_style(ref, h >> 8 & 0xff) == STYLE_JOYDUAL) {
        uint32_t src = 1u << pl | (pl ? 0 : merged_players());
        pthread_once(&g_motion_once, motion_env);
        for (int q = 0; q < DM_PLAYERS; q++) if (src >> q & 1 && joy_active(q)) {
            uint32_t sides = atomic_load(&g_joy_sides[q]); int side = sides == 3 ? dev : sides == 2;
            if (sides != 3 && side != dev && atomic_load(&g_joy_paired[q])) return NULL;
            int own = joy_own(q, side);
            if (own > 0) return &g_joy_motion[q][side];
            if (!own) return NULL;   // it went quiet: flat, not the merged stream's frame
        }
    }
    return motion_pick(pl, NULL);
}
// The history behind a handle for an answer (w: g_hwm_states or g_hwm_imu, whose handle slots keep the delay), played back late by the path's delay (answer_delay): every
// time moved d later, so a tick at the present lies between two samples that have arrived. None on a pinned guest clock (live_ring_copy keeps only the newest sample)
static unsigned six_source(uint32_t h, uint64_t from, live_hist *src, int *shakes, tick_hwm *w) {   // from: the oldest tick's guest time the answer needs
    npad_ref ref = npad_resolve(h >> 8 & 0xff);
    int pl = ref.kind >= KIND_DUAL ? ref.pad : player_of(h >> 8 & 0xff);
    *shakes = pl == 0 && ref.kind < KIND_DUAL;
    live_motion *m = six_stream(h, ref, pl);
    src->n = 0; src->delay = 0;
    if (!m) return 0;
    pthread_once(&g_imu_once, imu_env_read);
    uint64_t lag; live_ring_copy(m, from > LIVE_DELAY_MAX_NS ? from - LIVE_DELAY_MAX_NS : 0, src->r, &src->n, &lag);
    if (!src->n) return 0;
    int64_t cfg = atomic_load(&g_live_delay_cfg[w == &g_hwm_imu]);
    uint64_t d = 0;
    if (guest_clock_pinned()) answer_delay(w, h, 0, 0);   // none, and the first answer after takes its target at once (nothing to slew from)
    else d = answer_delay(w, h, cfg >= 0 ? (uint64_t)cfg : lag, guest_ns());
    for (unsigned i = 0; i < src->n; i++) src->r[i].t += d;
    src->delay = d;
    return src->n;
}
// Whether the sensor behind a handle reads without a gyro offset: the host's own (no live source), a HID or Joy-Con 2 stream (their front ends take off the offset they
// learn or read from the controller), the phone (CoreMotion's rotation is corrected), or a GameController stream once the host has learned its rest offset (motion_rest)
static int six_offset_known(uint32_t h) {
    npad_ref ref = npad_resolve(h >> 8 & 0xff);
    int pl = ref.kind >= KIND_DUAL ? ref.pad : player_of(h >> 8 & 0xff);
    live_motion *m = six_stream(h, ref, pl);
    if (!m || m < g_motion || m >= g_motion + DM_PLAYERS) return 1;
    pthread_mutex_lock(&m->mu); int have = m->rest.have; pthread_mutex_unlock(&m->mu);
    return have;
}
// The state at a tick: from the live history (live_at) while there is one, else the host's own (flat or shaken)
static int six_at(SixAxisState *s, int64_t samp, const live_hist *src, int shakes) {   // returns live_at's "no change of its own" (0 for the host's own samples)
    if (src->n) { motion_sample ms; int held = live_at(src->r, src->n, (uint64_t)samp * SIX_PERIOD_NS, &ms); six_sample_live(s, samp, &ms, shakes); return held; }
    six_sample(s, samp, shakes); return 0;
}
static int six_states(SixAxisState *out, int n, uint32_t h) {
    if (!out || n <= 0) return 0;
    if (!six_connected(h)) {
        memset(out, 0, sizeof *out * (size_t)n);
        static _Atomic uint64_t disc_count;
        if (imu_log_due(&disc_count))
            LOG("six out h=%#x n=%d disconnected (style %#x)", h, n, style_of(h >> 8 & 0xff));
        return 0;
    }
    static _Thread_local live_hist src;   // 10 KB: off the guest thread's stack
    int64_t samp = answer_tick(&g_hwm_states, h, (int64_t)(guest_ns() / SIX_PERIOD_NS)), first = samp - n + 1;
    int shakes; unsigned live = six_source(h, first > 0 ? (uint64_t)first * SIX_PERIOD_NS : 0, &src, &shakes, &g_hwm_states);
    int held = 0;
    for (int i = 0; i < n; i++) held += six_at(&out[i], samp - i, &src, shakes);
    static _Atomic uint64_t out_count;
    if (imu_log_due(&out_count))
        LOG("six out h=%#x n=%d s=%lld..%lld acc %+.3f %+.3f %+.3f G gyro %+.3f %+.3f %+.3f rev/s ang %+.3f %+.3f %+.3f rev dir (%+.3f,%+.3f,%+.3f) (%+.3f,%+.3f,%+.3f) (%+.3f,%+.3f,%+.3f) %s (%d held, delay %.1f ms)",
            h, n, (long long)out[n - 1].sampling, (long long)out[0].sampling,
            out[0].acc[0], out[0].acc[1], out[0].acc[2],
            out[0].gyro[0], out[0].gyro[1], out[0].gyro[2],
            out[0].angle[0], out[0].angle[1], out[0].angle[2],
            out[0].dir[0], out[0].dir[1], out[0].dir[2],
            out[0].dir[3], out[0].dir[4], out[0].dir[5],
            out[0].dir[6], out[0].dir[7], out[0].dir[8],
            live ? "live" : "synthetic", live ? held : 0, (double)src.delay / 1e6);
    return n;
}
// A style set of several styles (FullKey | JoyDual, as a game that takes either passes) gets the style the npad's controller is shown in, when it is one of them (else the first, as
// the SDK's utility). A selected single Joy-Con has one sensor. For other styles the existing mixed-mask answer is two handles when the mask includes Handheld or JoyDual.
HLE_FORCE("_ZN2nn3hid23GetSixAxisSensorHandlesEPNS0_19SixAxisSensorHandleEiRKjNS_4util10BitFlagSetILi32ENS0_12NpadStyleTagEEE", "six-axis sensor handles: two for handheld / dual Joy-Cons, one otherwise",
          int, h_hid_SixHandles, uint32_t *h, int n, const uint32_t *id, uint32_t style) {
    uint32_t npad = *id & 0xff, active = style_of(npad);
    uint32_t shown = six_style_index(style & active), idx = shown ? shown : six_style_index(style);
    int k = 0;
    if (idx && h && n > 0) {
        k = idx != SIX_IDX_JOYLEFT && idx != SIX_IDX_JOYRIGHT && (style & (STYLE_HANDHELD | STYLE_JOYDUAL | STYLE_JOYDUAL2)) ? 2 : 1;
        if (k > n) k = n;
        uint32_t dev0 = idx == SIX_IDX_JOYRIGHT;   // a right Joy-Con's sensor is device 1, as the SDK's (0x10007)
        for (int i = 0; i < k; i++) h[i] = idx | npad << 8 | ((uint32_t)i + dev0) << 16;
    }
    static _Atomic uint64_t handles_count;
    if (imu_log_setup_due(&handles_count)) {
        if (k >= 2) LOG("six handles id=%#x style=%#x (active=%#x) n=%d -> k=%d [%#x, %#x]", npad, style, active, n, k, h[0], h[1]);
        else if (k == 1) LOG("six handles id=%#x style=%#x (active=%#x) n=%d -> k=1 [%#x]", npad, style, active, n, h[0]);
        else LOG("six handles id=%#x style=%#x (active=%#x) n=%d -> k=0", npad, style, active, n);
    }
    return k;
}
HLE_FORCE("_ZN2nn3hid18StartSixAxisSensorERKNS0_19SixAxisSensorHandleE", "six-axis sensor; always sampling on the host", void, h_hid_SixStart, const uint32_t *h) {
    static _Atomic uint64_t start_count;
    if (imu_log_setup_due(&start_count)) LOG("six start h=%#x (connected=%d)", h ? *h : 0u, h ? six_connected(*h) : 0);
}
// Merged mouse pointer (Nmouse, Switch 2 SDKs; Pokemon Pokopia, main+0x11251dc). The SDK opens the hid service itself in InitializeNmouse, which the host does not serve (abort 0xe15). No device
// reports here: GetNmouseHandles finds none and the merged handle, which exists without a device on the console, has no states. The game skips its mouse code on those answers (main+0x112638c, +0x11262b4)
static _Atomic uint32_t g_jcms_wanted;   // the game reads the mouse sensors (dm_joy_mouse_wanted, with InitializeJcms below)
HLE_FORCE("_ZN2nn3hid14FinalizeNmouseEv", "merged mouse: nothing to release", void, h_hid_NmouseFini, void) { atomic_fetch_and(&g_jcms_wanted, ~2u); }
HLE_FORCE("_ZN2nn3hid26SetMergedNmouseSourceTypesENS_4util10BitFlagSetILi32ENS0_10NmouseTypeEEE", "merged mouse sources: no device", void, h_hid_NmouseSources, uint32_t types) { (void)types; }
HLE_FORCE("_ZN2nn3hid21GetMergedNmouseHandleEPNS0_12NmouseHandleE", "merged mouse handle: 0, with no states", int, h_hid_NmouseMerged, uint64_t *out) { *out = 0; return 1; }
HLE_FORCE("_ZN2nn3hid16GetNmouseTypeSetEPNS_4util10BitFlagSetILi32ENS0_10NmouseTypeEEENS0_12NmouseHandleE", "mouse types: none", int, h_hid_NmouseTypes, uint32_t *out, uint64_t h) { (void)h; *out = 0; return 1; }
HLE_FORCE("_ZN2nn3hid15GetNmouseStatesEPiPNS0_11NmouseStateEiNS0_12NmouseHandleE", "mouse states: none", int, h_hid_NmouseStates, int *count, void *out, int n, uint64_t h) { (void)out; (void)n; (void)h; *count = 0; return 1; }

// Joy-Con 2 mouse sensor (JCMS, Switch 2 SDKs; Donkey Kong Bananza). The SDK opens the hid service itself in InitializeJcms, which the host does not serve. A handle is the npad id in
// byte 0 and the JcmsType in byte 1 (sdk hid::utility::MakeJcmsHandle); a JcmsState is 32 bytes, and GetJcmsStates returns 0 while its ring holds no samples, as here: no controller
// of the host has the sensor
// Whether the game reads the mouse sensors (bit 0: InitializeJcms, bit 1: InitializeNmouse, each until its Finalize): a front end turns a Joy-Con's sensor on only then (dm_joy_mouse_wanted)
int dm_joy_mouse_wanted(void) { return atomic_load(&g_jcms_wanted) != 0; }
HLE_FORCE("_ZN2nn3hid14InitializeJcmsEPvm", "Joy-Con mouse sensor: no hid service; front ends may turn the sensors on", void, h_hid_JcmsInit, void *work, uint64_t size) { (void)work; (void)size; atomic_fetch_or(&g_jcms_wanted, 1u); }
HLE_FORCE("_ZN2nn3hid12FinalizeJcmsEv", "Joy-Con mouse sensor: nothing to release", void, h_hid_JcmsFini, void) { atomic_fetch_and(&g_jcms_wanted, ~1u); }
HLE_FORCE("_ZN2nn3hid13GetJcmsHandleERKjRKNS0_8JcmsTypeE", "Joy-Con mouse sensor handle: npad id | type << 8, as the SDK makes it",
          uint32_t, h_hid_JcmsHandle, const uint32_t *id, const uint32_t *type) { return (*id & 0xff) | (*type & 0xff) << 8; }
// The sensor's states, from a front end that reads Joy-Con mouse sensors (dm_joy_mouse): a ring of 16 per player and Joy-Con. A JcmsState as Nintendo Switch 2 Welcome Tour reads it
// (main+0x253540, bex::InputModule::GetLastJcmsStateRight at main+0x2279a0): 8 bytes it does not read, the sampling number at 8 (states newest first; a state with a sampling
// number above 0 is a sample), the movement x and y at 0x10 and 0x14 (summed into its pointer), attributes at 0x18 (it keeps the low two bits: connected, on a surface). A JcmsType
// is 0 for the left Joy-Con and 1 for the right (sdk hid::utility::GetJcmsIndex: npad * 2 + type)
typedef struct { int64_t unk0, sampling; int32_t dx, dy; uint32_t attributes, pad; } JcmsState;
_Static_assert(sizeof(JcmsState) == 32, "JcmsState");
#define JCMS_RING 16
static pthread_mutex_t g_jcms_mu = PTHREAD_MUTEX_INITIALIZER;
static JcmsState g_jcms[DM_PLAYERS][2][JCMS_RING];
static int64_t g_jcms_n[DM_PLAYERS][2];   // samples so far (the newest is g_jcms[...][(n - 1) % JCMS_RING])
// The pointer each Joy-Con's sensor moves (Nmouse, below): its position on the game's pointer range, the movement and the state of the last sample
static float g_nm_pos[DM_PLAYERS][2][2]; static int32_t g_nm_d[DM_PLAYERS][2][2]; static uint32_t g_nm_state[DM_PLAYERS][2];
static int g_nm_last[DM_PLAYERS] = {[0 ... DM_PLAYERS - 1] = -1};   // the Joy-Con last used on a surface: the player's pointer, also while it is lifted
static int g_nmouse_range[2];
#define NMOUSE_SCALE 0.25f   // pointer pixels per sensor count (a slow 10 cm slide is about 6,000 counts: about 1,500 pixels)
void dm_joy_mouse(int p, int side, int32_t dx, int32_t dy, uint32_t state) {
    if (p < 0 || p >= DM_PLAYERS || (side != 0 && side != 1)) return;
    pthread_mutex_lock(&g_jcms_mu);
    int64_t n = ++g_jcms_n[p][side];
    g_jcms[p][side][(n - 1) % JCMS_RING] = (JcmsState){.sampling = n, .dx = dx, .dy = dy, .attributes = state & 3};
    int w = g_nmouse_range[0] > 0 ? g_nmouse_range[0] : 1920, hgt = g_nmouse_range[1] > 0 ? g_nmouse_range[1] : 1080;
    if (n == 1) { g_nm_pos[p][side][0] = w / 2.f; g_nm_pos[p][side][1] = hgt / 2.f; }
    float *xy = g_nm_pos[p][side];
    xy[0] = fminf((float)(w - 1), fmaxf(0.f, xy[0] + dx * NMOUSE_SCALE)); xy[1] = fminf((float)(hgt - 1), fmaxf(0.f, xy[1] + dy * NMOUSE_SCALE));
    g_nm_d[p][side][0] = (int32_t)lrintf(dx * NMOUSE_SCALE); g_nm_d[p][side][1] = (int32_t)lrintf(dy * NMOUSE_SCALE); g_nm_state[p][side] = state;
    if (state & DM_JOYMOUSE_ON_SURFACE) g_nm_last[p] = side;
    pthread_mutex_unlock(&g_jcms_mu);
}
// A handle's player and Joy-Con: the player the npad shows (a split pair's other half included), its Joy-Con of the handle's side
static int jcms_target(uint32_t h, int *side) {
    uint32_t id = h & 0xff, type = h >> 8 & 0xff; if (type > 1 || id >= DM_PLAYERS) return -1;
    npad_ref r = npad_resolve(id); if (r.pad < 0) return -1;
    *side = (int)type; return r.pad;
}
// DM_JCMS_LOG=1: the game's mouse sensor and pointer calls, at most once a second each kind
static int jcms_log_on(void) { static int on = -1; if (on < 0) { const char *e = getenv("DM_JCMS_LOG"); on = e && atoi(e); } return on; }
static int jcms_log_due(int kind) { static uint64_t last[8]; uint64_t t = now_ns(); if (!jcms_log_on() || kind < 0 || kind > 7 || t - last[kind] < 1000000000ull) return 0; last[kind] = t; return 1; }
static int jcms_copy(JcmsState *out, int n, uint32_t h) {
    int side, p = jcms_target(h, &side);
    if (p < 0 || !out || n <= 0) return 0;
    pthread_mutex_lock(&g_jcms_mu);
    int64_t have = g_jcms_n[p][side]; int k = 0;
    for (; k < n && k < JCMS_RING && have - k > 0; k++) out[k] = g_jcms[p][side][(have - 1 - k) % JCMS_RING];
    pthread_mutex_unlock(&g_jcms_mu);
    if (jcms_log_due(side)) LOG("hid jcms: handle %#x player %d: %d states, newest #%lld d %d,%d attr %u", h, p + 1, k, k ? (long long)out[0].sampling : 0ll, k ? out[0].dx : 0, k ? out[0].dy : 0, k ? out[0].attributes : 0);
    return k;
}
HLE_FORCE("_ZN2nn3hid9StartJcmsERKNS0_10JcmsHandleE", "Joy-Con mouse sensor: no sensor on the host", void, h_hid_JcmsStart, const uint32_t *h) { (void)h; }
HLE_FORCE("_ZN2nn3hid8StopJcmsERKNS0_10JcmsHandleE", "Joy-Con mouse sensor: no sensor on the host", void, h_hid_JcmsStop, const uint32_t *h) { (void)h; }
HLE_FORCE("_ZN2nn3hid13GetJcmsStatesEPNS0_9JcmsStateEiRKNS0_10JcmsHandleE", "Joy-Con mouse sensor states, newest first (none until a front end reports the sensor)",
          int, h_hid_JcmsStates, void *out, int n, const uint32_t *h) { return h ? jcms_copy(out, n, *h) : 0; }
// The newest state alone (Nintendo Switch 2 Welcome Tour reads it each frame; the SDK's own reads the hid service's ring, which the host does not map: a null read in
// hid::detail::GetJcmsState): with no sensor, a cleared state (sampling number 0, no movement, attributes 0: not connected)
HLE_FORCE("_ZN2nn3hid12GetJcmsStateEPNS0_9JcmsStateERKNS0_10JcmsHandleE", "Joy-Con mouse sensor state: the newest (cleared until a front end reports the sensor)",
          void, h_hid_JcmsState, void *out, const uint32_t *h) { if (out) { memset(out, 0, 32); if (h) jcms_copy(out, 1, *h); } }
// Private applications label their current scene in the hid service. Welcome Tour's flow NRO calls the setter at boot (SDK 20.5.29 sdk+0x65d3b0); its detail call
// dereferences the absent service at sdk+0x65c75c. Keep the service's setting here, shared by every module, and answer the paired getter without opening Horizon IPC.
static _Atomic int g_private_scene;
HLE_FORCE("_ZN2nn3hid23SetSceneIdForPrivateAppEi", "private application's HID scene: recorded", void, h_hid_SetPrivateScene, int scene) { atomic_store(&g_private_scene, scene); }
HLE_FORCE("_ZN2nn3hid23GetSceneIdForPrivateAppEv", "private application's HID scene: what the game set", int, h_hid_GetPrivateScene, void) { return atomic_load(&g_private_scene); }

// A Switch 2 SDK's guard against a Home press made by accident on a controller (Drag x Drive turns it on for player 1's Joy-Con 2 as they connect, main+0x2c80c4). The SDK's own
// opens the hid service, which the host does not serve, and calls through the null session (sdk+0x63ce10). It sets a flag in hid and returns nothing; the host handles Home itself
// (home_quit.h: a 2 s hold, then a confirm), so the setting is recorded for the question below and logged, and changes nothing else
static _Atomic uint32_t g_home_protect;   // the setting per npad, in id_bit's bits, as the game left it; off until it turns it on
HLE_FORCE("_ZN2nn3hid41EnableUnintendedHomeButtonInputProtectionERKjb", "Home button protection: recorded and logged, the host handles Home itself", void, h_hid_HomeProtect,
          const uint32_t *id, bool on) {
    uint32_t b = id ? id_bit(*id) : 0;
    if (on) atomic_fetch_or(&g_home_protect, b); else atomic_fetch_and(&g_home_protect, ~b);
    LOG("hid: EnableUnintendedHomeButtonInputProtection npad %#x %s", id ? *id : 0xffffffffu, on ? "on" : "off");
}
// The question (Nintendo Switch Sports Resort asks it at boot): the SDK's own asks the hid service, which the host does not serve, and aborted on its error (Result 0x58cca at
// sdk+0x6ca40c). The answer is what the game set, off by default
HLE_FORCE("_ZN2nn3hid44IsUnintendedHomeButtonInputProtectionEnabledERKj", "Home button protection: what the game set (off by default)", bool, h_hid_HomeProtectOn,
          const uint32_t *id) { return id && (atomic_load(&g_home_protect) & id_bit(*id)); }
// The system setting for the mouse pointer's speed (System Settings, Mouse): the default, 1
HLE_FORCE("_ZN2nn3hid25GetMousePointerSpeedScaleEv", "mouse pointer speed setting: the default, 1.0", float, h_hid_MouseSpeed, void) { return 1.0f; }
// Npad IMU (Switch 2 SDKs): the six-axis samples the SDK's own sensor fusion reads (Enable/UpdateSensorFusion → GetNpadImuSamples → nn::imu::FullSensorState). EnableNpadImu gives the
// hid service the game's buffer as transfer memory, which the host does not serve: Nintendo Switch Sports Resort aborted in InitializeSensorFusion (Result 0xe15, sdk+0x6d6948). These four
// calls are the only users of the SDK's IMU state (sdk+0x1056c48), so the host keeps that state here: on with the game's buffer, which no service writes; GetNpadImuSamples writes the
// samples straight into the caller's array instead (below)
#define RES_NPAD_IMU_ENABLED 0x2908cau   // what the SDK's EnableNpadImu answers while it is already on (sdk+0x6ca600)
static pthread_mutex_t g_imu_lock = PTHREAD_MUTEX_INITIALIZER;
static void *g_imu_buf;
static int g_imu_on;   // its own flag: the state does not hang on the buffer pointer
HLE_FORCE("_ZN2nn3hid13EnableNpadImuEPvm", "npad IMU on with the game's buffer; no hid service writes it", Result, h_hid_ImuEnable, void *buf, uint64_t size) {
    (void)size; pthread_mutex_lock(&g_imu_lock);
    Result r = g_imu_on ? RES_NPAD_IMU_ENABLED : 0;
    if (!r) { g_imu_buf = buf; g_imu_on = 1; }
    pthread_mutex_unlock(&g_imu_lock);
    return r;
}
HLE_FORCE("_ZN2nn3hid14DisableNpadImuEv", "npad IMU off", Result, h_hid_ImuDisable, void) {
    pthread_mutex_lock(&g_imu_lock); g_imu_buf = NULL; g_imu_on = 0; pthread_mutex_unlock(&g_imu_lock);
    return 0;
}
HLE_FORCE("_ZN2nn3hid16IsNpadImuEnabledEv", "npad IMU state as the host keeps it", int, h_hid_ImuIs, void) {
    pthread_mutex_lock(&g_imu_lock); int on = g_imu_on; pthread_mutex_unlock(&g_imu_lock);
    return on;
}
// The handle is the six-axis sensor handle (UpdateSensorFusion passes its SensorFusionHandle to both, sdk+0x6d6ea0 and +0x6d7078): byte 1 the npad id, byte 2 the device index. The SDK
// accepts npads No1..No8, Other and Handheld (else 0x58aca) and devices 0..2 (else 0xd6ca: VerifyValidSixAxisSensorHandle, sdk+0x6d8440). A refused handle gets a red line naming the
// call (who), except from GetNpadImuSamples, which the fusion calls each update only after that check of its own (sdk+0x6d6ff0)
#define RES_INVALID_SIX_DEVICE 0xd6cau
enum { SIX_DEVICES = 3, SIX_NPADS = 10 };   // npad_id_slot's ten npads
static Result six_handle_slot(const char *who, uint32_t h, int *slot, int *dev) {
    *slot = npad_id_slot(h >> 8 & 0xff); *dev = (int)(h >> 16 & 0xff);
    Result r = *slot < 0 ? RES_INVALID_NPAD_ID : *dev >= SIX_DEVICES ? RES_INVALID_SIX_DEVICE : RES_OK;
    if (r != RES_OK && who) LOG("[RED] hid %s: six-axis handle %#x refused (%#x)", who, h, r);
    return r;
}
// NpadImuSample (0x28, sdk+0x6ca8b8) as UpdateSensorFusion reads it: sampling number, ns since the previous sample, acceleration in m/s^2 at +0x10, angular velocity in rad/s at
// +0x1c. UpdateSensorFusion copies +0x10..+0x18 negated (fneg at sdk+0x6d7334, +0x6d734c, +0x6d7350) to nn::imu's SixAxisSensorSample +0x24 and +0x1c..+0x24 unchanged to its +0x18
// (sdk+0x6d7320..+0x6d7354); nerd's FeedSixAxisSensorValues (sdk+0x6ffac0) passes sample +0x24 on as the acceleration (GyroPointing::FeedImuSampleNoUpdate, sdk+0x700e90, takes off
// its offset in cm/s^2) and +0x18 as the angular velocity (sdk+0x700f84, less the bias). So the fusion's acceleration is the sample's negated, a specific force (+9.8 m/s^2 up for a
// controller lying face up), and its angular velocity the sample's own; it reports them as m/s^2 x (-1 / 9.80665) G (sdk+0x6d74a0) and rad/s x 57.2958 deg/s (sdk+0x6d74c8), the
// six-axis state's own signs. The host's six-axis state (acceleration in G, (0, 0, -1) at rest; angular velocity in revolutions / s, right-handed in the same axes) becomes acc =
// G x 9.80665 and gyro = rev/s x 2 pi. Before, the host wrote the angular velocity at +0x10 and the acceleration at +0x1c, each negated: the fusion took gravity (9.8 m/s^2) for an
// angular velocity of 9.8 rad/s, so its stable orientation turned about the vertical at 562 deg/s (probed at sdk+0x6d7118, GetUnbiasedAngularVelocity z = 561.9 deg/s with a flat
// controller) and the calibration never completed. DM_IMU_ACC_SIGN / DM_IMU_GYRO_SIGN = -1 negate either, for a test
// Samples are the sensor's 5 ms ticks on the guest clock (SIX_PERIOD_NS), each the six-axis state at that time (live motion, else flat with player 1's shake). As the console's ring in
// shared memory, the answer keeps no per-reader state: a call returns the newest min(n, 16) ticks up to the current one (16: the SDK's ring, EnableNpadImu's buffer holds 16 x 0x28 per
// device), oldest first, numbered by absolute tick + 1 (always >= 1). A tick a reader already took comes again in its next call and the fusion's skip rule drops it; ticks it read too
// late for are skipped numbers, a gap the fusion bridges or resets on. So several readers, or a fusion created again (or the IMU switched off and on), each get every tick, and a reader
// that read the clock before another (an older current tick) only gets numbers the fusion has taken or will skip. Off, or for a handle whose controller is not connected in that style,
// there are none. A device index of 2 (accepted by the SDK's check) reads the motion of index 0 for a Joy-Con pair, as six_source masks it to the pair's two sides
typedef struct { int64_t sampling, delta_ns; float acc[3], gyro[3]; } NpadImuSample;
_Static_assert(sizeof(NpadImuSample) == 0x28, "NpadImuSample");
enum { IMU_RING = 16 };
#define STANDARD_GRAVITY 9.80665
static float g_imu_acc_sign = 1, g_imu_gyro_sign = 1;
#define IMU_NOISE_DPS 0.1      // the default noise (see imu_sample)
#define IMU_NOISE_G 0.00005
#define IMU_DITHER_SCALE 0.1     // held live ticks: a tenth of the host noise (0.01 deg/s, 0.005 mG), under a real controller's floor; DM_IMU_NOISE scales or removes it too
static motion_map g_imu_axes = {{0, 1, 2}, {1, 1, 1}, 1, 1};   // DM_IMU_AXES (imu_sample)
static double g_imu_noise_g = -1, g_imu_noise_dps = -1;   // DM_IMU_NOISE (imu_sample): the spreads in use; set by imu_env_read
static pthread_once_t g_imu_once = PTHREAD_ONCE_INIT;
static int64_t live_delay_env(const char *name, int64_t dflt) {   // a delay switch: -1 auto, else ns; dflt when unset or not valid (with a log line)
    const char *e = getenv(name); double f; char tail;
    if (!e || !*e) return dflt;
    if (!strcmp(e, "auto")) return -1;
    if (sscanf(e, "%lf%c", &f, &tail) == 1 && f >= 0 && f * 1e6 <= (double)LIVE_DELAY_MAX_NS) return (int64_t)(f * 1e6);
    LOG("[RED] %s=%s is neither auto nor 0 to %llu ms: %s", name, e, (unsigned long long)(LIVE_DELAY_MAX_NS / 1000000), dflt < 0 ? "auto" : "none");
    return dflt;
}
static void imu_env_read(void) {
    const char *e;
    g_imu_acc_sign = (e = getenv("DM_IMU_ACC_SIGN")) && atof(e) < 0 ? -1 : 1;
    g_imu_gyro_sign = (e = getenv("DM_IMU_GYRO_SIGN")) && atof(e) < 0 ? -1 : 1;
    // DM_IMU_NOISE: "<deg/s>,<mG>" sets both spreads (for tuning); a single number scales the defaults (0 none, 1 the defaults); anything else keeps the defaults, with a log line
    double nd = IMU_NOISE_DPS, ng = IMU_NOISE_G * 1000, f; char tail;
    if ((e = getenv("DM_IMU_NOISE")) && *e) {
        double a, b;
        if (sscanf(e, "%lf,%lf%c", &a, &b, &tail) == 2 && a >= 0 && a < 100 && b >= 0 && b < 100) { nd = a; ng = b; }
        else if (!strchr(e, ',') && sscanf(e, "%lf%c", &f, &tail) == 1 && f >= 0 && f < 1000) { nd *= f; ng *= f; }
        else LOG("[RED] DM_IMU_NOISE=%s is neither <deg/s>,<mG> nor a scale (0 to 1000): the default noise (%g deg/s, %g mG)", e, nd, ng);
    }
    g_imu_noise_dps = nd; g_imu_noise_g = ng / 1000;
    // DM_IMU_AXES=<map> ("x,-z,y"): a signed permutation of the axes of every IMU sample the game gets, acceleration and rotation alike (rotation times its determinant, so
    // a mirror stays a proper rotation), for trying another frame with a real controller without a rebuild; default x,y,z
    if (!motion_map_parse(&g_imu_axes, getenv("DM_IMU_AXES"))) LOG("[RED] DM_IMU_AXES=%s is not like \"x,-z,y\": x,y,z", getenv("DM_IMU_AXES"));
    // DM_IMU_DELAY (GetNpadImuSamples, default auto) and DM_SIX_DELAY (GetSixAxisSensorStates, default 0): a live stream's playout delay (six_source); "auto" the stream's
    // own (motion_lag), 0 none (ticks past the newest sample hold it), <ms> fixed
    atomic_store(&g_live_delay_cfg[1], live_delay_env("DM_IMU_DELAY", -1));
    atomic_store(&g_live_delay_cfg[0], live_delay_env("DM_SIX_DELAY", 0));
    atomic_store(&g_imu_log, -1);
}
// Sensor noise. A real IC's samples are never all alike, and the SDK's fusion (NERD's gyro_pointing, sdk+0x700e60) is built for that. With samples that do not change at all
// (the host's flat controller), the fusion reset itself several times a second (its initialization, which asks GetSixAxisSensorIcInformation, ran 612 times in one Nintendo Switch
// Sports Resort session) and never calibrated its gyro bias (StoreSixAxisSensorCalibrationParameter never called), so the game's "place the Joy-Con on a flat surface" calibration
// failed. The noise has two bounds. The gyro's must be there: the fusion takes its bias only once the Kalman filter's bias deviation is under 0.01 rad/s on x and z
// (GyroPointingKalmanFilter::GetCalibrationState, thresholds 0.002 / 0.01 at sdk+0xbb85b8 / +0xbb7df8; IsGyroBiasCalibrationReady with axes 5, sdk+0x6d745c). The acceleration's
// must stay small: the stillness detector (GyroPointingStateDetector::UpdateMovingDetection, sdk+0x736260) calls the controller moving when the lag-1 autocovariance of the last 64
// accelerations on x and z (m/s^2) is beyond 1e-6 (threshold 0.001 squared, detector +0x11ec), and with 2 mG of white noise it read 5e-5: never still, never calibrated. So the gyro
// carries 0.1 deg/s (about one step of the IC at 2000 deg/s) and the acceleration 0.05 mG (under one step at 8 G, 0.24 mG), Gaussian, per axis: IMU_NOISE_DPS and IMU_NOISE_G. It is
// a function of the tick, the device and the axis (a hash), so a tick delivered again reads the same, and two Joy-Cons differ. DM_IMU_NOISE=0 leaves it out.
// A live controller carries its own noise, so its interpolated ticks are left as they are; a tick with no change of its own (live_at: held past the newest sample or before the
// oldest, a single sample, or between two samples that read alike) gets a tenth of it (IMU_DITHER_SCALE: 0.01 deg/s, 0.005 mG), so the game never reads a run of identical ticks.
// Held ticks are most of them: the game reads up to now and a sample lands only every 30 ms (Joy-Con 2) or 15 ms (DualSense), so in the first real-controller session 76 to 79% of
// the Joy-Con 2's ticks were held, in runs of 4 to 9, and 58% of the DualSense's
// (IMU_NOISE_DPS / IMU_NOISE_G are defined above, at the IMU state)
// On by default: the fusion is the SDK's own code, so every Switch 2 title on this SDK runs into it, and the noise touches only GetNpadImuSamples (GetSixAxisSensorStates keeps exact values)
static uint64_t imu_mix(uint64_t x) {   // splitmix64's finalizer
    x += 0x9e3779b97f4a7c15ull; x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ull; x = (x ^ (x >> 27)) * 0x94d049bb133111ebull; return x ^ (x >> 31);
}
static double imu_gauss(int64_t tick, uint32_t device, int channel) {   // a standard normal value, fixed for (tick, device, channel)
    uint64_t h = imu_mix((uint64_t)tick * 6 + (uint64_t)channel ^ imu_mix(device));
    double u1 = ((h >> 11) + 1) * (1.0 / 9007199254740993.0), u2 = (imu_mix(h) >> 11) * (1.0 / 9007199254740992.0);
    return sqrt(-2 * log(u1)) * cos(2 * M_PI * u2);
}
void imu_env_reread(void) { pthread_once(&g_imu_once, imu_env_read); imu_env_read(); }   // DM_CTL "env DM_IMU_…" (a race with a sample being made only mixes two settings for one tick)
static int imu_sample(NpadImuSample *o, int64_t tick, const live_hist *src, int shakes, uint32_t device) {   // returns whether the tick held a live sample
    SixAxisState s; int held = six_at(&s, tick, src, shakes);
    o->sampling = tick + 1; o->delta_ns = SIX_PERIOD_NS;
    for (int i = 0; i < 3; i++) {
        // The host's own samples get the full noise. A live controller's carry their own (a Joy-Con 2 at rest: 0.4..0.7 mG, 0.04..0.06 deg/s; a DualSense 3..5 mG, 0.05..0.2
        // deg/s) and keep it untouched where they are interpolated; a tick that holds a sample (past the newest: a stalled report, or DM_IMU_DELAY=0, when a 33 Hz Joy-Con 2
        // holds about six ticks; a single-sample history) or lies between two that read alike would repeat the same values, which the fusion is not made for: it gets a dither
        double fg = !src->n ? 1 : held ? IMU_DITHER_SCALE : 0;
        double na = fg > 0 && g_imu_noise_g > 0 ? fg * g_imu_noise_g * imu_gauss(tick, device, i) : 0, ng = fg > 0 && g_imu_noise_dps > 0 ? fg * g_imu_noise_dps / 360 * imu_gauss(tick, device, 3 + i) : 0;
        o->acc[i] = (float)(g_imu_acc_sign * (s.acc[i] + na) * STANDARD_GRAVITY);
        o->gyro[i] = (float)(g_imu_gyro_sign * (s.gyro[i] + ng) * 2 * M_PI);
    }
    float a[3] = {o->acc[0], o->acc[1], o->acc[2]}, g[3] = {o->gyro[0], o->gyro[1], o->gyro[2]};
    motion_map_apply(&g_imu_axes, a, o->acc, 1); motion_map_apply(&g_imu_axes, g, o->gyro, g_imu_axes.det);
    return src->n && held;
}
// The IMU handle is the SDK's own SixAxisSensorHandle (GetNpadImuHandles → utility::GetSixAxisSensorHandle), in the numbering six_style_bit reads
HLE_FORCE("_ZN2nn3hid17GetNpadImuSamplesEPNS0_13NpadImuSampleEiNS0_13NpadImuHandleE", "npad IMU samples: the device's six-axis state at the newest 5 ms ticks, oldest first",
          int, h_hid_ImuSamples, void *out, int n, uint32_t imu_handle) {
    pthread_once(&g_imu_once, imu_env_read);
    int slot, dev;
    if (!out || n <= 0 || six_handle_slot(NULL, imu_handle, &slot, &dev) != RES_OK || !six_connected(imu_handle) || !h_hid_ImuIs()) return 0;
    static _Thread_local live_hist src;
    int64_t now = answer_tick(&g_hwm_imu, imu_handle, (int64_t)(guest_ns() / SIX_PERIOD_NS)), k = n < IMU_RING ? n : IMU_RING;
    if (k > now + 1) k = now + 1;   // no tick before the guest clock's start
    if (k <= 0) return 0;
    int shakes; unsigned live = six_source(imu_handle, (uint64_t)(now - k + 1) * SIX_PERIOD_NS, &src, &shakes, &g_hwm_imu);
    NpadImuSample *o = out;
    int held = 0; for (int64_t i = 0; i < k; i++) held += imu_sample(&o[i], now - k + 1 + i, &src, shakes, imu_handle >> 8 & 0xffff);
    static _Atomic uint64_t out_count;
    if (k > 0 && imu_log_due(&out_count))
        LOG("imu out h=%#x k=%lld s=%lld..%lld acc %+.4f %+.4f %+.4f m/s2 gyro %+.4f %+.4f %+.4f rad/s %s (%d held, delay %.1f ms)", imu_handle, (long long)k, (long long)o[0].sampling, (long long)o[k - 1].sampling,
            o[k - 1].acc[0], o[k - 1].acc[1], o[k - 1].acc[2], o[k - 1].gyro[0], o[k - 1].gyro[1], o[k - 1].gyro[2], live ? "live" : "synthetic", held, (double)src.delay / 1e6);
    return (int)k;
}
// The fusion's initialization (sdk+0x6d7db0) asks GetSixAxisSensorIcInformation through the hid service (IHidServer +0x178, sdk+0x6c3768), which the host does not serve: on a failure it
// latches its error flag (+0x579, sdk+0x6d7e40) and never reads a sample. It copies the 0xc8 bytes (sdk+0x6d7e58) and builds nn::imu::SixAxisSensorInformation from them
// (sdk+0x6d7f18, built at sdk+0x6fed30): for each sensor its range, a zero-offset bound and sensitivity bounds (diagonal 1 ± e, cross-axis ± c), read at +0x00 / +0x64 (range, also the
// limit: a sample past twice the range resets the fusion), +0x10 / +0x74 (the offset's upper bound), +0x40 / +0xa4 (1 + e) and +0x44 / +0xa8 (c). The layout matches yuzu's
// SixAxisSensorIcInformation, whose values the host answers: 2000 deg/s and 8 G (the full scale of the Switch's six-axis IC), offsets within ±10 deg/s and ±0.0612 G, sensitivity
// 0.95..1.05 with ±0.003 cross-axis. The ranges are the Switch's; the bounds are yuzu's guesses, not read from a Switch 2 controller
typedef struct { float range, offset_min[3], offset_max[3], scale_min[9], scale_max[9]; } SixIcHalf;
typedef struct { SixIcHalf gyro, acc; } SixIcInformation;
_Static_assert(sizeof(SixIcInformation) == 0xc8, "SixAxisSensorIcInformation");
#define SIX_IC_SCALE_MIN {0.95f, -0.003f, -0.003f, -0.003f, 0.95f, -0.003f, -0.003f, -0.003f, 0.95f}
#define SIX_IC_SCALE_MAX {1.05f, 0.003f, 0.003f, 0.003f, 1.05f, 0.003f, 0.003f, 0.003f, 1.05f}
static const SixIcInformation SIX_IC_INFO = {
    .gyro = {2000.0f, {-10.0f, -10.0f, -10.0f}, {10.0f, 10.0f, 10.0f}, SIX_IC_SCALE_MIN, SIX_IC_SCALE_MAX},
    .acc = {8.0f, {-0.0612f, -0.0612f, -0.0612f}, {0.0612f, 0.0612f, 0.0612f}, SIX_IC_SCALE_MIN, SIX_IC_SCALE_MAX},
};
HLE_FORCE("_ZN2nn3hid29GetSixAxisSensorIcInformationEPNS0_26SixAxisSensorIcInformationERKNS0_19SixAxisSensorHandleE", "six-axis sensor IC: 2000 deg/s, 8 G (bounds as yuzu's)",
          Result, h_hid_SixIcInfo, void *out, const uint32_t *h) {
    int slot, dev; Result r = six_handle_slot("GetSixAxisSensorIcInformation", *h, &slot, &dev);
    if (r == RES_OK) memcpy(out, &SIX_IC_INFO, sizeof SIX_IC_INFO);
    return r;
}
// UpdateSensorFusion asks each update whether a new controller took the device (sdk+0x6d6f48), which resets the fusion; the SDK reads that from hid shared memory, which the host does
// not map (IsSixAxisSensorDeviceNewlyAssignedFromSharedMemory, sdk+0x6c1330), and clears it through the hid service (IHidServer +0x180, sdk+0x6c3870). The host's controllers keep
// their npads, so the answer is no and there is nothing to clear
HLE_FORCE("_ZN2nn3hid34IsSixAxisSensorDeviceNewlyAssignedERKNS0_19SixAxisSensorHandleE", "six-axis device newly assigned: no", unsigned, h_hid_SixNewly, const uint32_t *h) { (void)h; return 0; }
HLE_FORCE("_ZN2nn3hid39ResetIsSixAxisSensorDeviceNewlyAssignedERKNS0_19SixAxisSensorHandleE", "six-axis device newly assigned: nothing to clear", void, h_hid_SixNewlyReset, const uint32_t *h) { (void)h; }
// The fusion's gyro bias calibration (0x744 bytes, cleared at sdk+0x6d7f4c and +0x6d766c), kept by the hid service per device (IHidServer +0x170 Load, +0x168 Store). The fusion
// stores it once it has calibrated the bias at rest (sdk+0x6d7690, result unused) and loads it at initialization (sdk+0x6d7f64): on success it takes the parameter's first three floats
// as its initial gyro bias (FullSensorState::SetGyroscopeBiasInitialGuess, sdk+0x6d7f7c) and marks the bias calibrated (+0x538), which UpdateSensorFusion then reports as the
// calibration being ready (sdk+0x6d7464) and IsSensorFusionCalibrated reads. A console's controllers come with a stored calibration (their factory one, or the last the fusion
// stored); the host's controllers are ideal sensors whose bias is zero, so a device with nothing stored this run answers that: zeros, a zero bias. It used to fail (0xd8ca), and
// the fusion had to learn the bias itself, which it never finished on the host: its Kalman filter's parameter test kept failing and resetting the bias estimate
// (GyroPointingCore::Recover, sdk+0x712aa0, counted at core +0x3cc8: 10 to 25 times a minute), so Nintendo Switch Sports Resort's "place the Joy-Con on a flat surface"
// calibration failed after 30 s every time and the game warned that controls may lag. It still does: the fusion's stable orientation diverges at rest every 8 to 20 s, and that reset
// (sdk+0x6d7700) initializes it again without loading this (sdk+0x6d773c), and once the controller is still the flag is overwritten by the Kalman filter's own readiness
// (sdk+0x6d7460), which never comes; why the filter does not converge on the host's samples is open (docs/reference/services.md)
#define RES_SIX_CAL_NONE (202u | 108u << 9)   // hid 202-108: nothing stored for that device
enum { SIX_CAL_SIZE = 0x744 };
static pthread_mutex_t g_six_cal_mu = PTHREAD_MUTEX_INITIALIZER;
static uint8_t g_six_cal[SIX_NPADS][SIX_DEVICES][SIX_CAL_SIZE], g_six_cal_have[SIX_NPADS][SIX_DEVICES];
// One sensor, one stored parameter: the SDK names a full-key or handheld controller's sensor device 2 where the host's handles name it device 0, so device 2 keeps its parameter
// under device 0 (a store through either handle is what a load through the other reads)
static int six_cal_dev(int dev) { return dev == 2 ? 0 : dev; }
HLE_FORCE("_ZN2nn3hid37LoadSixAxisSensorCalibrationParameterEPNS0_33SixAxisSensorCalibrationParameterERKNS0_19SixAxisSensorHandleE",
          "six-axis calibration: what the game stored this run, else zero bias for a sensor whose offset is taken off (else none)", Result, h_hid_SixCalLoad, void *out, const uint32_t *h) {
    int slot, dev; Result r = six_handle_slot("LoadSixAxisSensorCalibrationParameter", *h, &slot, &dev);
    if (r != RES_OK) return r;
    int known = six_offset_known(*h);
    memset(out, 0, SIX_CAL_SIZE);   // written whatever the answer; the SDK's only caller (fusion init, sdk+0x6d7f64) tests the Result for 0 and reads nothing on a failure
    pthread_mutex_lock(&g_six_cal_mu);
    dev = six_cal_dev(dev);
    if (g_six_cal_have[slot][dev]) memcpy(out, g_six_cal[slot][dev], SIX_CAL_SIZE);
    else if (known) {}   // nothing stored: a sensor whose offset is taken off reads with zero bias (the zeros above)
    else r = RES_SIX_CAL_NONE;   // a GameController whose rest offset is not known yet: the fusion has to learn it (Switch Sports Resort then asks to calibrate). The host
    // answered this Result for every device before (Switch Sports Resort ran with it); the fusion's init only takes the bias on 0 (sdk+0x6d7f68: cset eq, cbnz skips it)
    pthread_mutex_unlock(&g_six_cal_mu);
    return r;
}
HLE_FORCE("_ZN2nn3hid38StoreSixAxisSensorCalibrationParameterERKNS0_19SixAxisSensorHandleERKNS0_33SixAxisSensorCalibrationParameterE",
          "six-axis calibration: kept for the run", Result, h_hid_SixCalStore, const uint32_t *h, const void *in) {
    int slot, dev; Result r = six_handle_slot("StoreSixAxisSensorCalibrationParameter", *h, &slot, &dev);
    if (r != RES_OK) return r;
    pthread_mutex_lock(&g_six_cal_mu);
    dev = six_cal_dev(dev);
    memcpy(g_six_cal[slot][dev], in, SIX_CAL_SIZE); g_six_cal_have[slot][dev] = 1;
    pthread_mutex_unlock(&g_six_cal_mu);
    return RES_OK;
}
// The Switch 2's pointer on top of those sensors (Nmouse; Fire Emblem Fortune's Weave initializes it at boot with the 1920x1080 screen it maps the pointer to, main+0x650a24). InitializeNmouse opens the
// hid service as InitializeJcms does (its Result aborts: sdk+0x6d5340). No controller of the host has the sensor, so there are no handles, and the calls on a handle have nothing to do
HLE_FORCE("_ZN2nn3hid16InitializeNmouseEPvmii", "Joy-Con mouse pointer: no hid service; front ends may turn the sensors on", void, h_hid_NmouseInit, void *work, uint64_t size, int w, int h) { (void)work; (void)size; (void)w; (void)h; atomic_fetch_or(&g_jcms_wanted, 2u); }
// A Joy-Con whose sensor reports (dm_joy_mouse) has a pointer handle on its npad: NMOUSE_TAG | npad id << 8 | side (the merged handle 0 stays the one without a device)
#define NMOUSE_TAG 0x4e4d0000ull
static int nmouse_of(uint64_t h, int *side) {
    if ((h & ~0xffffull) != NMOUSE_TAG) return -1;
    int p = jcms_target((uint32_t)(h >> 8 & 0xff) | (uint32_t)(h & 1) << 8, side);
    return p >= 0 && g_jcms_n[p][*side] ? p : -1;
}
HLE_FORCE("_ZN2nn3hid16GetNmouseHandlesEPNS0_12NmouseHandleEij", "Joy-Con mouse pointer handles: one per Joy-Con of the npad whose sensor reports", int, h_hid_NmouseHandles, void *out, int n, uint32_t id) {
    // The Joy-Con last used on a surface first, and it stays first while lifted (to press a button): Nintendo Switch 2 Welcome Tour moves its pointer by the first handle only
    uint64_t *o = out; int k = 0;
    for (int pass = 0; pass < 2; pass++)
        for (int side = 0; side < 2 && o && k < n; side++) {
            uint64_t h = NMOUSE_TAG | (uint64_t)(id & 0xff) << 8 | (uint64_t)side; int sd, p = nmouse_of(h, &sd); if (p < 0) continue;
            pthread_mutex_lock(&g_jcms_mu); int first = g_nm_last[p] < 0 ? sd == 1 : g_nm_last[p] == sd; pthread_mutex_unlock(&g_jcms_mu);
            if (first == !pass) o[k++] = h;
        }
    if (jcms_log_due(2 + (id & 1))) LOG("hid nmouse: GetNmouseHandles npad %u (up to %d): %d", id, n, k);
    return k; }
HLE_FORCE("_ZN2nn3hid32SetNmouseButtonConfigJoyLeftJcmsERKNS0_29NmouseButtonConfigJoyLeftJcmsE", "Joy-Con mouse pointer: no sensor on the host", void, h_hid_NmouseCfgL, const void *c) { (void)c; }
HLE_FORCE("_ZN2nn3hid33SetNmouseButtonConfigJoyRightJcmsERKNS0_30NmouseButtonConfigJoyRightJcmsE", "Joy-Con mouse pointer: no sensor on the host", void, h_hid_NmouseCfgR, const void *c) { (void)c; }
// SDK 21's forms (Mario Kart World 1.8.0 at boot, by pull request #1116: InitializeNmouse with a pointer type aborted on the hid service). The pointer settings are kept or dropped, with no
// device to apply them to. The calls on a handle return the SDK's bool (its Result is success: SDK 22.2.0 sdk+0x6d5510 and +0x6d5530): the merged handle 0 above is known, and with no device
// its pointer takes the settings and reports nothing (no state, no controller); the standard mouse has no handle, as no USB mouse is connected
HLE_FORCE("_ZN2nn3hid16InitializeNmouseEPvmiiNS0_17NmousePointerTypeE", "Joy-Con mouse pointer (with a pointer type): no hid service; no sensor on the host", void, h_hid_NmouseInitT,
          void *work, uint64_t size, int w, int h, int type) { (void)work; (void)size; (void)type; g_nmouse_range[0] = w; g_nmouse_range[1] = h; atomic_fetch_or(&g_jcms_wanted, 2u); }
HLE_FORCE("_ZN2nn3hid22SetNmousePointerRangesEii", "Joy-Con mouse pointer range: kept", void, h_hid_NmouseSetRange, int w, int h) { g_nmouse_range[0] = w; g_nmouse_range[1] = h; }
HLE_FORCE("_ZN2nn3hid22GetNmousePointerRangesEPiS1_", "Joy-Con mouse pointer range: the one set", void, h_hid_NmouseGetRange, int *w, int *h) { *w = g_nmouse_range[0]; *h = g_nmouse_range[1]; }
HLE_FORCE("_ZN2nn3hid28SetNmousePointerMovementAreaEiiii", "Joy-Con mouse pointer area: no device to apply it to", void, h_hid_NmouseArea, int x, int y, int w, int h) { (void)x; (void)y; (void)w; (void)h; }
HLE_FORCE("_ZN2nn3hid21RestrictNmousePointerEffff", "Joy-Con mouse pointer restriction: no device to apply it to", void, h_hid_NmouseRestrict, float a, float b, float c, float d) { (void)a; (void)b; (void)c; (void)d; }
HLE_FORCE("_ZN2nn3hid34SetNmouseButtonConfigStandardMouseERKNS0_31NmouseButtonConfigStandardMouseE", "USB mouse buttons: no mouse on the host", void, h_hid_NmouseCfgM, const void *c) { (void)c; }
HLE_FORCE("_ZN2nn3hid28GetStandardMouseNmouseHandleEPNS0_12NmouseHandleE", "USB mouse handle: none (no mouse on the host)", bool, h_hid_NmouseStd, uint64_t *out) { (void)out; return false; }
HLE_FORCE("_ZN2nn3hid19EnableNmousePointerENS0_12NmouseHandleEb", "mouse pointer on / off: the merged handle and a Joy-Con's take it", bool, h_hid_NmouseEnable, uint64_t h, unsigned on) { (void)on; int sd; return h == 0 || nmouse_of(h, &sd) >= 0; }
HLE_FORCE("_ZN2nn3hid24SetNmousePointerPositionENS0_12NmouseHandleEii", "mouse pointer position: a Joy-Con's pointer moves there; the merged handle takes it, with no device", bool, h_hid_NmousePos, uint64_t h, int x, int y) {
    int side, p = nmouse_of(h, &side);
    if (jcms_log_due(5)) LOG("hid nmouse: SetNmousePointerPosition %#llx %d,%d (%s)", (unsigned long long)h, x, y, p >= 0 ? "a Joy-Con's" : "no device");
    if (p < 0) return h == 0;
    pthread_mutex_lock(&g_jcms_mu); g_nm_pos[p][side][0] = (float)x; g_nm_pos[p][side][1] = (float)y; pthread_mutex_unlock(&g_jcms_mu);
    return true; }
// An NmouseState as Nintendo Switch 2 Welcome Tour reads it (main+0x253b2c): 48 bytes, 8 bytes first as in a JcmsState, then the Switch's MouseState fields (sampling number,
// position, movement, wheel), buttons at 0x28 (left 1, right 2: R / ZR on a right Joy-Con, L / ZL on a left one) and attributes at 0x2c (bit 1 connected, which the game
// requires; bit 0 here: on a surface)
typedef struct { int64_t unk0, sampling; int32_t x, y, dx, dy, wheel_x, wheel_y; uint32_t buttons, attributes; } NmouseState;
_Static_assert(sizeof(NmouseState) == 48, "NmouseState");
HLE_FORCE("_ZN2nn3hid14GetNmouseStateEPNS0_11NmouseStateENS0_12NmouseHandleE", "mouse state: a Joy-Con's pointer; none for the merged handle (no device)", bool, h_hid_NmouseState, void *out, uint64_t h) {
    int side, p = nmouse_of(h, &side);
    if (p < 0 && jcms_log_due(6)) LOG("hid nmouse: state %#llx: no device", (unsigned long long)h);
    if (p < 0 || !out) return false;
    NmouseState st = {0};
    uint64_t b = atomic_load(&g_joy_btn[p][side]);
    st.buttons = side ? ((b & DM_BTN_R) ? 1u : 0u) | ((b & DM_BTN_ZR) ? 2u : 0u) : ((b & DM_BTN_L) ? 1u : 0u) | ((b & DM_BTN_ZL) ? 2u : 0u);
    pthread_mutex_lock(&g_jcms_mu);
    st.sampling = g_jcms_n[p][side]; st.x = (int32_t)lrintf(g_nm_pos[p][side][0]); st.y = (int32_t)lrintf(g_nm_pos[p][side][1]);
    st.dx = g_nm_d[p][side][0]; st.dy = g_nm_d[p][side][1];
    st.attributes = 2u | ((g_nm_state[p][side] & DM_JOYMOUSE_ON_SURFACE) ? 1u : 0u);
    pthread_mutex_unlock(&g_jcms_mu);
    memcpy(out, &st, sizeof st);
    if (jcms_log_due(4)) LOG("hid nmouse: state %#llx: #%lld at %d,%d d %d,%d buttons %u attr %u", (unsigned long long)h, (long long)st.sampling, st.x, st.y, st.dx, st.dy, st.buttons, st.attributes);
    return true; }
HLE_FORCE("_ZN2nn3hid13GetNpadIdTypeEPjNS0_12NmouseHandleE", "mouse's controller: none (no device)", bool, h_hid_NmouseNpad, uint32_t *out, uint64_t h) { (void)out; (void)h; return false; }
HLE_FORCE("_ZN2nn3hid22GetSixAxisSensorStatesEPNS0_18SixAxisSensorStateEiRKNS0_19SixAxisSensorHandleE", "six-axis sensor states: every requested entry, newest first",
          int, h_hid_SixStates, SixAxisState *out, int n, const uint32_t *h) { return six_states(out, n, *h); }
// Vibration handles: byte 0 = SDK style index (FullKey 3, Handheld 4), byte 1 = npad id, byte 2 = motor.
// See libnx hid.c _hidGetVibrationDeviceHandles. Only the styles this host connects are exposed.
// A single Joy-Con's handle names its own device index (left 0, right 1) on any npad.
static bool vib_handle_channel(uint32_t h, int *motor) {
    unsigned type = h & 0xff, id = h >> 8 & 0xff, dev = h >> 16 & 0xff;
    if (h >> 24 || !id_bit(id) || dev > 1 || type < 3 || type > 7 || (type >= 6 && dev != (type == 7))) return false;
    *motor = (int)dev;
    return true;
}
// Mounting depends on the npad's reported controller. Sends also require a routed output (vib_targets).
static uint32_t vib_valid(uint32_t h, int *motor) {
    if (!vib_handle_channel(h, motor)) return 0;
    unsigned type = h & 0xff, id = h >> 8 & 0xff, dev = (unsigned)*motor;
    npad_ref r = npad_resolve(id);
    if (r.pad < 0) return 0;   // KIND_NONE: no controller on this npad; from here r.pad is a player, 0 to DM_PLAYERS - 1
    if (r.kind == KIND_PAD) {
        uint32_t st = pad_style(id);
        // A cached full-key handle still reaches a pair's motors or the exposed side of a single Joy-Con,
        // and a JoyDual handle reaches both motors of a whole controller (FullKey or Handheld).
        bool ok = st == (1u << (type - 3)) ||
                  (type == 3 && (st == STYLE_JOYDUAL || st == (dev ? STYLE_JOYRIGHT : STYLE_JOYLEFT))) ||
                  (type == 5 && (st == STYLE_FULLKEY || st == STYLE_HANDHELD));
        if (!ok) return 0;
        return pad_sources(r.pad);
    }
    if (type >= 5) {
        uint32_t st = kind_style(r, id);
        if (type == 5) {
            if (!(st & STYLE_JOYDUAL)) return 0;
            if (r.kind == KIND_LEFT && dev) return 0;
            if (r.kind == KIND_RIGHT && !dev) return 0;
            return 1u << r.pad;
        }
        if (type == 6 && (st & STYLE_JOYLEFT)) return 1u << r.pad;
        if (type == 7 && (st & STYLE_JOYRIGHT)) return 1u << r.pad;
        return 0;
    }
    // A full-key handle on an npad that now holds Joy-Cons still reaches them: a game keeps the handles it got before the Joy-Cons connected (Super Mario Odyssey asks for the
    // JoyDual handles when the pair connects, but keeps sending to its full-key ones). Its motor is the Joy-Con of that side; a single Joy-Con takes the handle of its side
    if (r.kind >= KIND_DUAL && type == 3 && id != NPAD_HANDHELD && player_of(id) >= 0) {
        if (r.kind == KIND_LEFT && dev) return 0;
        if (r.kind == KIND_RIGHT && !dev) return 0;
        return 1u << r.pad;
    }
    return 0;
}
static uint32_t vib_targets(uint32_t h, int *motor) {
    return vib_valid(h, motor) & dm_haptics_available();
}
static void vib_send(const uint32_t *handles, const dm_vibration *values, int n) {
    if (!handles || !values || n <= 0) return;
    dm_vibration_update updates[DM_PLAYERS * 2];
    uint32_t used = 0; int unrouted = 0;
    pthread_mutex_lock(&g_style_lock);   // finish writes using the old routing before styles_sync retires its motors
    for (int i = 0; i < n; i++) {
        int m; uint32_t targets = vib_targets(handles[i], &m);
        if (!targets) unrouted++;
        for (int p = 0; p < DM_PLAYERS; p++) if (targets >> p & 1) {
            int k = p * 2 + m;
            updates[k] = (dm_vibration_update){p, m, values[i]}; used |= 1u << k;
        }
    }
    int count = 0;
    for (int k = 0; k < DM_PLAYERS * 2; k++) if (used >> k & 1) updates[count++] = updates[k];
    dm_haptics_send(updates, count);
    pthread_mutex_unlock(&g_style_lock);
    if (getenv("DM_RUMBLE_LOG")) {   // Count input values before deduplicating motors, including partially routed batches.
        static pthread_mutex_t log_lock = PTHREAD_MUTEX_INITIALIZER;
        static uint64_t sends, dropped, t0; static float peak; struct timespec ts;
        pthread_mutex_lock(&log_lock);   // SDK sends can arrive from several game threads.
        clock_gettime(CLOCK_MONOTONIC, &ts);
        uint64_t now = ts.tv_sec; sends += n; dropped += unrouted;
        for (int i = 0; i < n; i++) peak = fmaxf(peak, fmaxf(values[i].amplitude_low, values[i].amplitude_high));
        if (now != t0) { LOG("rumble: %llu values sent, %llu with no output, peak amplitude %.2f, handle %#x", sends, dropped, peak, handles[0]); sends = dropped = 0; peak = 0; t0 = now; }
        pthread_mutex_unlock(&log_lock);
    }
}
HLE_FORCE("_ZN2nn3hid20IsVibrationPermittedEv", "vibration permission: the app's rumble setting with an output sink installed", unsigned, h_hid_VibPermit, void) {
    unsigned on = dm_haptics_enabled() != 0;
    if (getenv("DM_RUMBLE_LOG")) { static _Atomic int was = -1; if (atomic_exchange(&was, (int)on) != (int)on) LOG("rumble: IsVibrationPermitted -> %u", on); }
    return on;
}
// The SDK computes handles from the requested npad ID and style. Trails into Reverie caches them for all eight FullKey slots at boot, before most have a controller.
// Mounting and sending resolve the handle against the current controller and output. For callers passing a style mask, select the connected style in that mask.
HLE_FORCE("_ZN2nn3hid25GetVibrationDeviceHandlesEPNS0_21VibrationDeviceHandleEiRKjNS_4util10BitFlagSetILi32ENS0_12NpadStyleTagEEE", "vibration handles for an npad ID and style",
          int, h_hid_VibHandles, uint32_t *h, int n, const uint32_t *id, uint32_t style) {
    uint32_t st = style;
    if (id && (style & (style - 1))) st &= style_of(*id);
    const uint32_t supported = STYLE_FULLKEY | STYLE_HANDHELD | STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT |
                               STYLE_JOYDUAL2 | STYLE_JOYLEFT2 | STYLE_JOYRIGHT2;
    if (!h || !id || n <= 0 || !id_bit(*id) || !(st & supported)) {
        if (getenv("DM_RUMBLE_LOG") && id) LOG("rumble: game asked for vibration handles of npad %u style %#x: none", *id, style);
        return 0;
    }
    uint32_t type = st & (STYLE_JOYDUAL | STYLE_JOYDUAL2) ? 5u : st & (STYLE_JOYLEFT | STYLE_JOYLEFT2) ? 6u :
                    st & (STYLE_JOYRIGHT | STYLE_JOYRIGHT2) ? 7u : st & STYLE_HANDHELD ? 4u : 3u;
    uint32_t base = (*id << 8) | type;
    if (type == 7) base |= 1u << 16;
    int count = type >= 6 || n == 1 ? 1 : 2;
    for (int i = 0; i < count; i++) h[i] = base | (uint32_t)i << 16;
    if (getenv("DM_RUMBLE_LOG")) LOG("rumble: game asked for vibration handles of npad %u style %#x: %d, first %#x", *id, style, count, h[0]);
    return count;
}
HLE_FORCE("_ZN2nn3hid25InitializeVibrationDeviceERKNS0_21VibrationDeviceHandleE", "vibration: initialize one channel", void, h_hid_InitVib, const uint32_t *h) {
    const dm_vibration idle = {0, 160, 0, 320}; vib_send(h, &idle, 1);
}
HLE_FORCE("_ZN2nn3hid18SendVibrationValueERKNS0_21VibrationDeviceHandleERKNS0_14VibrationValueE", "vibration: update one channel", void, h_hid_SendVib, const uint32_t *h, const dm_vibration *v) { vib_send(h, v, 1); }
// Values queued by the vibration graph (VibrationNode::Update) reach it from the sdk's internal FlushEnqueuedVibrationValues through the PLT, into the hid service proxy (sm abort). Metroid Dread
// sets handles on its VibrationTargets even when the host reports 0 devices, so values get queued; return success and the flush clears its count as usual
HLE_FORCE("_ZN2nn3hid6detail19SendVibrationValuesEPKNS0_21VibrationDeviceHandleEPKNS0_14VibrationValueEi", "vibration batch: update all channels atomically", Result, h_hid_SendVibs, const uint32_t *h, const dm_vibration *v, int n) { vib_send(h, v, n); return RES_OK; }
// Mouse / keyboard: not connected
HLE_FORCE("_ZN2nn3hid15InitializeMouseEv", "mouse; not provided by the host", void, h_hid_InitMouse, void) {}
HLE_FORCE("_ZN2nn3hid14GetMouseStatesEPNS0_10MouseStateEi", "mouse states: 0 entries", int, h_hid_MouseStates, void *out, int n) { (void)out; (void)n; return 0; }
// SDK 20.5.3's MouseHandle overloads dispatch the ordinary mouse (GetMouseHandle returns 0) to the same operations.
// The debug mouse has no samples on the host either. GetMouseHandle itself makes a value without HID IPC and runs in the SDK.
HLE_FORCE("_ZN2nn3hid15InitializeMouseERKNS0_11MouseHandleE", "mouse initialization by handle", void, h_hid_InitMouseHandle, const uint32_t *handle) {
    (void)handle; h_hid_InitMouse();
}
HLE_FORCE("_ZN2nn3hid14GetMouseStatesEPNS0_10MouseStateEiRKNS0_11MouseHandleE", "mouse states by handle", int, h_hid_MouseStatesHandle,
          void *out, int n, const uint32_t *handle) { (void)handle; return h_hid_MouseStates(out, n); }
// Single state (13 Sentinels calls it every frame; without the hook the sdk aborts on its uninitialized mouse resource): MouseState is 0x28 bytes {sampling number i64, x, y, dx, dy, wheel dx, dy, buttons, attributes}; attributes 0 = not connected
HLE_FORCE("_ZN2nn3hid13GetMouseStateEPNS0_10MouseStateE", "mouse state: not connected (MouseState 0x28 bytes zeroed)", void, h_hid_MouseState, void *s) {
    memset(s, 0, 0x28); ((int64_t *)s)[0] = atomic_fetch_add(&g_sampling, 1) + 1;
}
HLE_FORCE("_ZN2nn3hid18InitializeKeyboardEv", "keyboard; not provided by the host", void, h_hid_InitKbd, void) {}
HLE_FORCE("_ZN2nn3hid16GetKeyboardStateEPNS0_13KeyboardStateE", "keyboard state: not connected (KeyboardState 0x30 bytes zeroed)", void, h_hid_KbdState, void *s) {
    memset(s, 0, 0x30); ((int64_t *)s)[0] = atomic_fetch_add(&g_sampling, 1) + 1;
}
// The history form (Monster Hunter Rise): every requested entry, newest first, with consecutive sampling numbers, as GetNpadStates fills them
HLE_FORCE("_ZN2nn3hid17GetKeyboardStatesEPNS0_13KeyboardStateEi", "keyboard state history: not connected (each 0x30-byte entry zeroed)", int, h_hid_KbdStates, uint8_t *s, int n) {
    int64_t top = atomic_fetch_add(&g_sampling, 1) + 1;
    for (int i = 0; i < n; i++) { memset(s + 0x30 * i, 0, 0x30); *(int64_t *)(s + 0x30 * i) = top - i; }
    return n > 0 ? n : 0;
}
// The key code map of the system keyboard layout, which the SDK asks the settings service for (settings::detail::GetKeyCodeMap, an abort without it). DRAGON QUEST VII Reimagined (Unreal Engine
// 4.27, main+0x1f0eb4) reads the keyboard state, then zeroes a 0x1000-byte map and fetches it before translating keys with kpr::GetKeyCode. With no keyboard the map stays as the game made it
HLE_FORCE("_ZN2nn3kpr13GetKeyCodeMapEPNS0_10KeyCodeMapE", "keyboard layout key code map: none (no keyboard; the caller's map is left as it is)", void, h_kpr_Map, void *map) { (void)map; }

// ---------- SDK 12 interfaces (Engage): single GetNpadState, mode queries / setters, touch screen, gestures, six-axis details, controller colors, etc. ----------
// In the original all of these read hid shared memory or go through the hid service; the host has no shared memory and answers from the same front-end state as above. Library functions that only modify the game's own buffers (vibration file parse / generate, ControllerSupportArg SetDefault / SetExplainText) keep running in the SDK
HLE_FORCE("_ZN2nn3hid12GetNpadStateEPNS0_16NpadFullKeyStateERKj", "full-key controller current state", void, h_hid_StateFullKey, NpadState *s, const uint32_t *id) { fill(s, *id, STYLE_FULLKEY); }
HLE_FORCE("_ZN2nn3hid12GetNpadStateEPNS0_17NpadHandheldStateERKj", "handheld controller current state", void, h_hid_StateHandheld, NpadState *s, const uint32_t *id) { fill(s, *id, STYLE_HANDHELD); }
HLE_FORCE("_ZN2nn3hid12GetNpadStateEPNS0_16NpadJoyDualStateERKj", "dual Joy-Con current state (not connected on the host)", void, h_hid_StateJoyDual, NpadState *s, const uint32_t *id) { fill(s, *id, STYLE_JOYDUAL); }
HLE_FORCE("_ZN2nn3hid12GetNpadStateEPNS0_16NpadJoyLeftStateERKj", "left Joy-Con current state (not connected on the host)", void, h_hid_StateJoyLeft, NpadState *s, const uint32_t *id) { fill(s, *id, STYLE_JOYLEFT); }
HLE_FORCE("_ZN2nn3hid12GetNpadStateEPNS0_17NpadJoyRightStateERKj", "right Joy-Con current state (not connected on the host)", void, h_hid_StateJoyRight, NpadState *s, const uint32_t *id) { fill(s, *id, STYLE_JOYRIGHT); }

static uint32_t g_comm_mode, g_hh_mode;
HLE_FORCE("_ZN2nn3hid18GetNpadJoyHoldTypeEv", "Joy-Con hold orientation: returns the value that was set", int, h_hid_GetHold, void) { return (int)atomic_load(&g_hold_type); }
HLE_FORCE("_ZN2nn3hid24GetSupportedNpadStyleSetEv", "supported controller styles: all", uint32_t, h_hid_GetStyles, void) { return atomic_load(&g_styles_supported); }
HLE_FORCE("_ZN2nn3hid24GetNpadCommunicationModeEv", "wireless communication mode: returns the value that was set", int, h_hid_GetComm, void) { return (int)g_comm_mode; }
HLE_FORCE("_ZN2nn3hid24SetNpadCommunicationModeENS0_21NpadCommunicationModeE", "wireless communication mode; the host only records it", void, h_hid_SetComm, int m) { g_comm_mode = (uint32_t)m; }
HLE_FORCE("_ZN2nn3hid29GetNpadHandheldActivationModeEv", "handheld activation mode: returns the value that was set", int, h_hid_GetHh, void) { return (int)g_hh_mode; }
HLE_FORCE("_ZN2nn3hid29SetNpadHandheldActivationModeENS0_26NpadHandheldActivationModeE", "handheld activation mode; the host only records it", void, h_hid_SetHh, int m) { g_hh_mode = (uint32_t)m; }
HLE_FORCE("_ZN2nn3hid28SetNpadJoyAssignmentModeDualERKj", "Joy-Con dual assignment: the Joy-Cons of the npad are one controller", void, h_hid_JoyDual, const uint32_t *id) { joy_assign(*id, 0, 0); seats_check(); }
HLE_FORCE("_ZN2nn3hid30SetNpadJoyAssignmentModeSingleERKjNS0_17NpadJoyDeviceTypeE", "Joy-Con single assignment (left or right given): that Joy-Con stays on the npad", void, h_hid_JoySingleT, const uint32_t *id, int t) { joy_assign(*id, 1, t == 1 ? 2 : 1); }
HLE_FORCE("_ZN2nn3hid30SetNpadJoyAssignmentModeSingleEPjRKjNS0_17NpadJoyDeviceTypeE", "Joy-Con single assignment (returning the other half's npad)", int, h_hid_JoySingleOut, uint32_t *out, const uint32_t *id, int t) {
    joy_assign(*id, 1, t == 1 ? 2 : 1);
    npad_ref r = *id < DM_PLAYERS ? npad_resolve(*id) : (npad_ref){-1, KIND_NONE, 0};
    int p = r.pad, q = p >= 0 && joy_active(p) && joy_split(p) ? split_npad(p) : -1;
    if (out) *out = q >= 0 ? (uint32_t)q : *id;
    return q >= 0; }
// Merging two single Joy-Cons: when they are the two halves of a pair the game split (single assignment on the pad's npad, the other half on split_npad), the pair is one dual
// npad again on the first npad named. Two Joy-Cons of different pads (split on the controllers, SL + SR) are joined there (s2_gesture / jc1_gesture), not here: left as they are,
// reported as merged. An npad without a controller returns the Switch's not-connected error (on which Switch Sports Resort swaps the other npad's controller in, main+0x3360f90)
#define RES_NPAD_NOT_CONNECTED 0x58ccau
HLE_FORCE("_ZN2nn3hid23MergeSingleJoyAsDualJoyERKjS2_", "merge single Joy-Cons: a pair the game split joins back into one dual npad", Result, h_hid_Merge, const uint32_t *a, const uint32_t *b) {
    if (!a || !b) return RES_OK;
    for (int p = 0; p < DM_PLAYERS; p++) if (joy_active(p) && joy_split(p)) {
        int q = split_npad(p);
        uint32_t ps = player_seat(p), qs = q >= 0 ? (uint32_t)q : 0;
        if (q >= 0 && ((ps == *a && qs == *b) || (ps == *b && qs == *a))) {
            LOG("hid: merge npads %u and %u: player %d's Joy-Cons are one controller again (npad %u)", *a, *b, p + 1, *a);
            joy_assign(ps, 0, 0);
            if (ps != *a) npad_swap(*a, *b);   // the pair sits on the first npad named, as the game continues with that one
            return RES_OK;
        }
    }
    npad_ref ra = npad_resolve(*a), rb = npad_resolve(*b);
    if (ra.kind == KIND_NONE || rb.kind == KIND_NONE) {
        LOG("hid: merge npads %u and %u: no controller on npad %#x", *a, *b, ra.kind == KIND_NONE ? *a : *b);
        return RES_NPAD_NOT_CONNECTED;
    }
    LOG("hid: merge npads %u and %u: not the two halves of one split pair here: left as they are", *a, *b);
    return RES_OK;
}
// Bound and signalled once when its controller is connected (the hid service reports the controller already attached at start the same way), and again whenever a player's controller
// comes or goes (dm_pad_players). Link's Awakening reads no controller state until this event has fired: without it GetNpadState was never called and the title's "Press L+R" never saw a press
HLE_FORCE("_ZN2nn3hid27BindNpadStyleSetUpdateEventERKjPNS_2os15SystemEventTypeENS3_14EventClearModeE", "controller style update event: bound, signaled once for a connected controller and on connect / disconnect", void, h_hid_BindStyleEv,
          const uint32_t *id, void *ev, int clear) {
    hle_bind_system_event(ev, clear);
    // The style is read under the lock: a controller that came between a read before it and the lock was reported by styles_sync to no bound event and told as seen, so
    // the bind would have told the style from before it and signalled nothing (t_hid t_bind_gap)
    int slot = style_slot(*id); uint32_t st;
    if (slot >= 0) { pthread_mutex_lock(&g_style_lock); g_style_ev[slot] = ev; g_style_told[slot] = st = style_of(*id); pthread_mutex_unlock(&g_style_lock); }
    else st = style_of(*id);
    if (st) hle_signal_system_event(ev);
}
// The Switch's player LEDs by npad (No1 1, No2 1-2, No3 1-3, No4 1-4, No5 1+4, No6 1+3, No7 1+3+4, No8 2+3; bit 0 = LED 1); Handheld and Other light LED 1 as before
HLE_FORCE("_ZN2nn3hid19GetPlayerLedPatternERKj", "player LED: the Switch's pattern of the npad", uint8_t, h_hid_Led, const uint32_t *id) {
    static const uint8_t led[DM_PLAYERS] = {0x1, 0x3, 0x7, 0xf, 0x9, 0x5, 0xd, 0x6};
    return *id < DM_PLAYERS ? led[*id] : 1;
}
// NpadControllerColor = { main RGBA, button RGBA }: grey body, black buttons
static void ctrl_color(uint32_t *c) { c[0] = 0xff828282u; c[1] = 0xff0f0f0fu; }
HLE_FORCE("_ZN2nn3hid22GetNpadControllerColorEPNS0_19NpadControllerColorERKj", "controller color", Result, h_hid_Color, uint32_t *c, const uint32_t *id) { (void)id; ctrl_color(c); return RES_OK; }
HLE_FORCE("_ZN2nn3hid22GetNpadControllerColorEPNS0_19NpadControllerColorES2_RKj", "left and right Joy-Con colors", Result, h_hid_Color2, uint32_t *l, uint32_t *r, const uint32_t *id) { (void)id; ctrl_color(l); ctrl_color(r); return RES_OK; }
HLE_FORCE("_ZN2nn3hid21ShowControllerSupportERKNS0_20ControllerSupportArgE", "controller applet (no result wanted); the host answers as the overload above", Result, h_hid_ShowCtrl0, const int8_t *arg) { DM_APPLET("controller support"); return ctrl_support(NULL, arg); }
HLE_FORCE("_ZN2nn3hid24ShowControllerStrapGuideEv", "strap guide applet; not shown by the host", Result, h_hid_Strap, void) { DM_APPLET("controller strap guide"); return RES_OK; }
HLE_FORCE("_ZN2nn3hid24ShowControllerStrapGuideERKNS0_13StrapGuideArgE", "strap guide applet with its argument (SDK 22); not shown by the host", Result, h_hid_StrapArg, const void *arg) { DM_APPLET("controller strap guide"); (void)arg; return RES_OK; }
HLE_FORCE("_ZN2nn3hid28ShowControllerFirmwareUpdateERKNS0_27ControllerFirmwareUpdateArgE", "controller firmware update applet; not shown by the host", Result, h_hid_FwUpd, const void *arg) { DM_APPLET("controller firmware update"); (void)arg; return RES_OK; }

// Touch screen: TouchScreenState<N> = { int64 sampling number; int32 count; int32 reserved; TouchState[N] }, filled from the front end's touch points (hle_touch.c touch_fill_n:
// the Mac's mouse, the iPhone touches no gamepad control takes, DM_KEYS taps) in handheld mode, as on the Switch, whose screen is out of reach when docked: a game may read touches
// without checking the mode, so in console mode the state has no touch points. Super Mario Galaxy's pointer is the touch screen in handheld mode. hle_touch.c numbers
// the states of both modes from its one count.
// A read makes a sample only when 4 ms have passed since the newest one (or the mode changed) and otherwise copies the newest, as the Switch's touch resource does: it writes the
// screen's LIFO every 4 ms (yuzu: GestureUpdatePeriod), so two reads within 4 ms see one sample and a Start / End edge sits in exactly one sampling number. The last 16 samples are kept
// and GetTouchScreenStates returns the newest min(n, 16) of them, newest first, as Unity's reader expects (Pokemon Friends main+0xb00670 walks them from index n - 1 down and takes each
// number above the last it took). Two games need this. Animal Crossing: New Horizons reads twice in one original frame (its input manager at main+0x1b65260 and its own keyboard's
// reader): a read that used up the edges let the second reader see only a held point, so the keyboard highlighted a key and entered nothing (issue #2567). Unity 2022.3 (Pokemon Friends
// 1.1.5) polls on its own thread at 60 Hz whatever the frame rate, and a poll that takes no new state while a finger is down (main+0x60d6a0) ends every live touch as cancelled: with one
// sample per presented frame, the second poll of a 30 fps frame cancelled every drag. Giving each read a new number instead made Unity take the same Start again on every state.
int touch_fill_n(void *out, int max, uint64_t now_ns, int points);
#define TOUCH_GRID_NS 4000000ull   // the touch sampler's period (250 Hz)
#define TOUCH_HIST 16              // samples kept: the most GetTouchScreenStates<16> returns
static pthread_mutex_t g_touch_mu = PTHREAD_MUTEX_INITIALIZER;   // guards the ring and the newest sample's time and mode; taken before hle_touch.c's g_tl
static uint8_t g_touch_hist[TOUCH_HIST][0x290];   // TouchScreenState<16>: 0x10 + 0x28 * 16
static int g_touch_kept, g_touch_newest, g_touch_points;   // samples kept (0-16), index of the newest, the points it was made with (1 handheld, 0 console)
static uint64_t g_touch_at, g_touch_started;   // now_ns() of the newest sample and of the first initialization
static void touch_push(uint64_t now, int points) {
    int next = g_touch_kept ? (g_touch_newest + 1) % TOUCH_HIST : 0;
    touch_fill_n(g_touch_hist[next], 16, now, points);
    g_touch_newest = next; g_touch_at = now; g_touch_points = points;
    if (g_touch_kept < TOUCH_HIST) g_touch_kept++;
}
// Copy the newest min(want, kept) samples, newest first, into a TouchScreenState<N> array and return how many; a sample is made first when the grid or the mode asks for one
static int touch_read(void *s, int N, int want) {
    keys_sync();   // DM_KEYS frame steps due in this frame (their touches), before the read
    size_t stride = 0x10 + 0x28 * (size_t)N;
    pthread_mutex_lock(&g_touch_mu);
    uint64_t now = now_ns();   // under the lock: read before it, another thread's newer sample would make now - g_touch_at wrap
    int handheld = dm_opmode() == 0;
    if (!g_touch_kept && g_touch_started) {
        // Horizon starts sampling at initialization. Brotato reads all 16 slots after its splash screens;
        // the history should already be full. Keep any latched finger edges for the newest sample.
        uint64_t elapsed = (now - g_touch_started) / TOUCH_GRID_NS;
        int older = elapsed < TOUCH_HIST ? (int)elapsed : TOUCH_HIST - 1;
        for (int i = older; i > 0; i--) touch_push(now - TOUCH_GRID_NS * (uint64_t)i, 0);
        touch_push(now, handheld);
    }
    if (!g_touch_kept || now - g_touch_at >= TOUCH_GRID_NS || g_touch_points != handheld) touch_push(now, handheld);
    int cnt = want < g_touch_kept ? want : g_touch_kept;
    for (int i = 0; i < cnt; i++) {
        uint8_t *d = (uint8_t *)s + stride * (size_t)i;
        memcpy(d, g_touch_hist[(g_touch_newest + TOUCH_HIST - i) % TOUCH_HIST], stride);
        if (((int32_t *)d)[2] > N) ((int32_t *)d)[2] = N;   // more fingers than this reader asked for: the rest stay unseen here
    }
    pthread_mutex_unlock(&g_touch_mu);
    return cnt;
}
HLE_FORCE("_ZN2nn3hid21InitializeTouchScreenEv", "connect to the hid touch screen; the host takes touch points from the front end", void, h_hid_InitTouch, void) {
    pthread_mutex_lock(&g_touch_mu);
    if (!g_touch_started) g_touch_started = now_ns();
    pthread_mutex_unlock(&g_touch_mu);
}
// SDK 18 overload with two ints (Super Mario Galaxy); the SDK's own one opens the hid service and aborts in sm::Initialize
HLE_FORCE("_ZN2nn3hid21InitializeTouchScreenEii", "connect to the hid touch screen (SDK 18 two-argument version); the host takes touch points from the front end", void, h_hid_InitTouch2, int a, int b) { (void)a; (void)b; h_hid_InitTouch(); }
#define TOUCH(N) \
    HLE_FORCE("_ZN2nn3hid19GetTouchScreenStateILm" #N "EEEvPNS0_16TouchScreenStateIXT_EEE", "touch screen current state (touch points only in handheld mode)", void, h_hid_Touch1_##N, void *s) { touch_read(s, N, 1); } \
    HLE_FORCE("_ZN2nn3hid20GetTouchScreenStatesILm" #N "EEEiPNS0_16TouchScreenStateIXT_EEEi", "touch screen states: the newest min(n, 16) of a 16-sample history, newest first (touch points only in handheld mode)", int, h_hid_TouchN_##N, void *s, int n) { return n <= 0 ? 0 : touch_read(s, N, n > TOUCH_HIST ? TOUCH_HIST : n); }
TOUCH(1) TOUCH(2) TOUCH(3) TOUCH(4) TOUCH(5) TOUCH(6) TOUCH(7) TOUCH(8) TOUCH(9) TOUCH(10) TOUCH(11) TOUCH(12) TOUCH(13) TOUCH(14) TOUCH(15) TOUCH(16)
// Gestures: recognized from the same touch points (hle_touch.c gesture_fill), so only in handheld mode too
int gesture_fill(void *out, int n, uint64_t now_ns);
HLE_FORCE("_ZN2nn3hid17InitializeGestureEv", "connect to the hid gesture recognizer; the host recognizes gestures from the touch points", void, h_hid_InitGesture, void) {}
// Two-argument overload (PRAGMATA, SDK 20.5.15): the SDK's own one opens the hid service and aborts in sm::Initialize (Result 0xe15), as the touch screen's above did
HLE_FORCE("_ZN2nn3hid17InitializeGestureEii", "connect to the hid gesture recognizer (two-argument version); the host recognizes gestures from the touch points", void, h_hid_InitGesture2, int a, int b) { (void)a; (void)b; }
HLE_FORCE("_ZN2nn3hid16GetGestureStatesEPNS0_12GestureStateEi", "gesture states, newest first (handheld mode: recognized from the touch points; console mode: none)", int, h_hid_Gestures, void *out, int n) {
    keys_sync();
    return dm_opmode() == 0 ? gesture_fill(out, n, now_ns()) : 0;
}

// Six-axis details: the current state, at rest unless shaking, fusion off
HLE_FORCE("_ZN2nn3hid17StopSixAxisSensorERKNS0_19SixAxisSensorHandleE", "six-axis sensor; always sampling on the host", void, h_hid_SixStop, const uint32_t *h) {
    static _Atomic uint64_t stop_count;
    if (imu_log_setup_due(&stop_count)) LOG("six stop h=%#x", h ? *h : 0u);
}
HLE_FORCE("_ZN2nn3hid21GetSixAxisSensorStateEPNS0_18SixAxisSensorStateERKNS0_19SixAxisSensorHandleE", "six-axis sensor current state", void, h_hid_SixState, SixAxisState *s, const uint32_t *h) { six_states(s, 1, *h); }
HLE_FORCE("_ZN2nn3hid21IsSixAxisSensorAtRestERKNS0_19SixAxisSensorHandleE", "six-axis sensor at rest: yes unless player 1's is shaking or a live controller is turning", unsigned, h_hid_SixRest, const uint32_t *h) {
    int pl = player_of(*h >> 8 & 0xff); motion_state ms;
    if (motion_live(pl, &ms)) return fabsf(ms.gyro[0]) + fabsf(ms.gyro[1]) + fabsf(ms.gyro[2]) < 0.01f && !(pl == 0 && shaking(guest_ns()));
    return pl != 0 || !shaking(guest_ns());
}
// SDK 4's ConsoleSixAxisSensor is the console's built-in sensor, separate from the Npad sensors.
// The SDK's standard getter writes the 32-bit handle 0x13. The host provides no console sensor to
// activate, so these calls leave Npad motion alone.
HLE_FORCE("_ZN2nn3hid30InitializeConsoleSixAxisSensorEv", "initialize the console's built-in motion sensor; not provided by the host", void, h_hid_ConsoleSensorInit, void) {}
HLE_FORCE("_ZN2nn3hid22GetSixAxisSensorHandleEPNS0_26ConsoleSixAxisSensorHandleE", "return the console's built-in motion sensor handle (0x13)", void, h_hid_ConsoleSensorHandle, uint32_t *out) { if (out) *out = 0x13; }
HLE_FORCE("_ZN2nn3hid18StartSixAxisSensorERKNS0_26ConsoleSixAxisSensorHandleE", "start the console's built-in motion sensor; not provided by the host", void, h_hid_ConsoleSensorStart, const uint32_t *handle) { (void)handle; }
HLE_FORCE("_ZN2nn3hid17StopSixAxisSensorERKNS0_26ConsoleSixAxisSensorHandleE", "stop the console's built-in motion sensor; not provided by the host", void, h_hid_ConsoleSensorStop, const uint32_t *handle) { (void)handle; }

// The console's own six-axis sensor (SevenSixAxisSensor, the body's orientation in handheld mode; The Legend of Zelda: Breath of the Wild): takes a work buffer and is switched through the hid service. The host provides none: switching succeeds, 0 states
HLE_FORCE("_ZN2nn3hid28InitializeSevenSixAxisSensorEPvm", "console six-axis sensor initialization; not provided by the host", Result, h_hid_SevenInit, void *buf, size_t n) { (void)buf; (void)n; return RES_OK; }
HLE_FORCE("_ZN2nn3hid26FinalizeSevenSixAxisSensorEv", "console six-axis sensor", Result, h_hid_SevenFini, void) { return RES_OK; }
HLE_FORCE("_ZN2nn3hid23StartSevenSixAxisSensorEv", "console six-axis sensor; not provided by the host", Result, h_hid_SevenStart, void) { return RES_OK; }
HLE_FORCE("_ZN2nn3hid22StopSevenSixAxisSensorEv", "console six-axis sensor", Result, h_hid_SevenStop, void) { return RES_OK; }
HLE_FORCE("_ZN2nn3hid32ResetSevenSixAxisSensorTimestampEv", "console six-axis sensor timestamp", void, h_hid_SevenReset, void) {}
HLE_FORCE("_ZN2nn3hid27GetSevenSixAxisSensorStatesEPNS0_23SevenSixAxisSensorStateEi", "console six-axis sensor states: 0 entries", int, h_hid_SevenStates, void *out, int n) { (void)out; (void)n; return 0; }
HLE_FORCE("_ZN2nn3hid26IsSevenSixAxisSensorAtRestEv", "console six-axis sensor at rest: yes (Super Mario Odyssey)", unsigned, h_hid_SevenRest, void) { return 1; }
// The development debug pad (Super Mario Odyssey initializes and polls it): never connected, all zero
HLE_FORCE("_ZN2nn3hid18InitializeDebugPadEv", "debug pad; the host has none", void, h_hid_DbgPadInit, void) {}
HLE_FORCE("_ZN2nn3hid16GetDebugPadStateEPNS0_13DebugPadStateE", "debug pad state: not connected (all 0)", void, h_hid_DbgPadState, void *st) { memset(st, 0, 32); }   // sampling number, attributes, buttons, two sticks
// The history form (Hollow Knight: Silksong, Unity 6, main+0x1296c60 every frame; the SDK's own aborts with Result 0x2aca on its uninitialized debug pad resource): every requested entry, newest first
HLE_FORCE("_ZN2nn3hid17GetDebugPadStatesEPNS0_13DebugPadStateEi", "debug pad state history: not connected (each 32-byte entry zeroed)", int, h_hid_DbgPadStates, uint8_t *s, int n) {
    int64_t top = atomic_fetch_add(&g_sampling, 1) + 1;
    for (int i = 0; i < n; i++) { memset(s + 32 * i, 0, 32); *(int64_t *)(s + 32 * i) = top - i; }
    return n > 0 ? n : 0;
}
HLE_FORCE("_ZN2nn3hid20FinalizeSensorFusionEv", "end of sensor fusion (SDK 22): the host keeps no IMU state to disable", void, h_hid_FusionFin, void) {}
HLE_FORCE("_ZN2nn3hid25EnableSixAxisSensorFusionERKNS0_19SixAxisSensorHandleEb", "six-axis sensor fusion; ignored by the host", void, h_hid_SixFusionOn, const uint32_t *h, uint32_t on) { (void)h; (void)on; }
HLE_FORCE("_ZN2nn3hid28IsSixAxisSensorFusionEnabledERKNS0_19SixAxisSensorHandleE", "six-axis sensor fusion: off", unsigned, h_hid_SixFusionQ, const uint32_t *h) { (void)h; return 0; }
// Unaltered six-axis passthrough (SDK 13 and later). The SDK asks the hid service (IHidServer EnableSixAxisSensorUnalteredPassthrough /
// IsSixAxisSensorUnalteredPassthroughEnabled), which the host does not serve, and reads its null service object (Nintendo Switch Sports 1.5.0 at boot, #3378: CRASH sig=11
// addr=0 in hid::detail::EnableSixAxisSensorPassthrough). By its name it hands the game the sensor's values without the user calibration; the host has no user calibration to
// leave out (the rest offset it takes off a GameController's gyro stays), so its values do not change: the setting is kept per sensor (device 2's under device 0, one
// sensor as for its calibration) and answered back
static _Atomic unsigned char g_six_pass[SIX_NPADS][SIX_DEVICES];
HLE_FORCE("_ZN2nn3hid30EnableSixAxisSensorPassthroughERKNS0_19SixAxisSensorHandleEb", "six-axis unaltered passthrough: kept; the host has no user calibration to leave out",
          Result, h_hid_SixPassOn, const uint32_t *h, uint32_t on) {
    int slot, dev; Result r = six_handle_slot("EnableSixAxisSensorPassthrough", *h, &slot, &dev);
    if (r == RES_OK) atomic_store_explicit(&g_six_pass[slot][six_cal_dev(dev)], (unsigned char)(on & 1), memory_order_relaxed);
    return r;
}
HLE_FORCE("_ZN2nn3hid33IsSixAxisSensorPassthroughEnabledERKNS0_19SixAxisSensorHandleE", "six-axis unaltered passthrough: as the game last set it",
          unsigned, h_hid_SixPassQ, const uint32_t *h) {
    int slot, dev; if (six_handle_slot("IsSixAxisSensorPassthroughEnabled", *h, &slot, &dev) != RES_OK) return 0;
    return atomic_load_explicit(&g_six_pass[slot][six_cal_dev(dev)], memory_order_relaxed);
}
HLE_FORCE("_ZN2nn3hid25GetGyroscopeZeroDriftModeERKNS0_19SixAxisSensorHandleE", "gyroscope zero-drift mode: standard", int, h_hid_GyroGet, const uint32_t *h) { (void)h; return 1; }
HLE_FORCE("_ZN2nn3hid25SetGyroscopeZeroDriftModeERKNS0_19SixAxisSensorHandleERKNS0_22GyroscopeZeroDriftModeE", "gyroscope zero-drift mode; ignored by the host", void, h_hid_GyroSet, const uint32_t *h, const int *m) {
    static _Atomic uint64_t zd_count;
    if (imu_log_setup_due(&zd_count)) LOG("six zerodrift h=%#x mode=%d", h ? *h : 0u, m ? *m : -1);
}
HLE_FORCE("_ZN2nn3hid32GetSixAxisSensorFusionParametersEPfS1_RKNS0_19SixAxisSensorHandleE", "six-axis sensor fusion parameters: 0", void, h_hid_FusionGet, float *a, float *b, const uint32_t *h) { (void)h; *a = 0; *b = 0; }
HLE_FORCE("_ZN2nn3hid32SetSixAxisSensorFusionParametersERKNS0_19SixAxisSensorHandleEff", "six-axis sensor fusion parameters; ignored by the host", void, h_hid_FusionSet, const uint32_t *h, float a, float b) { (void)h; (void)a; (void)b; }
HLE_FORCE("_ZN2nn3hid34ResetSixAxisSensorFusionParametersERKNS0_19SixAxisSensorHandleE", "six-axis sensor fusion parameters; ignored by the host", void, h_hid_FusionReset, const uint32_t *h) { (void)h; }
HLE_FORCE("_ZN2nn3hid41IsFirmwareUpdateAvailableForSixAxisSensorERKNS0_19SixAxisSensorHandleE", "six-axis sensor firmware update: none", unsigned, h_hid_SixFw, const uint32_t *h) { (void)h; return 0; }
// Device type and position describe the handle, including channels that have yet to be mounted.
HLE_FORCE("_ZN2nn3hid22GetVibrationDeviceInfoEPNS0_19VibrationDeviceInfoERKNS0_21VibrationDeviceHandleE", "vibration: linear resonant actuator, left or right", void, h_hid_VibInfo, uint32_t *info, const uint32_t *h) {
    int m;
    bool valid = h && vib_handle_channel(*h, &m);
    info[0] = valid ? 1 : 0; info[1] = valid ? 1 + m : 0;
    if (getenv("DM_RUMBLE_LOG")) { static _Atomic unsigned n; if (atomic_fetch_add(&n, 1) < 8) LOG("rumble: GetVibrationDeviceInfo %#x -> type %u, position %u", h ? *h : 0, info[0], info[1]); }
}
// The SDK's own call reaches the hid service (a null read in hid::detail::IsVibrationDeviceMounted; Super Mario Odyssey asks for each handle of a controller).
// Mounting follows the npad's reported controller independently of the rumble setting or a routed haptics output.
HLE_FORCE("_ZN2nn3hid24IsVibrationDeviceMountedERKNS0_21VibrationDeviceHandleE", "vibration: device mounted when the handle names a valid npad channel", unsigned, h_hid_VibMounted, const uint32_t *h) {
    int m = 0, on = h && vib_valid(*h, &m) != 0;
    if (getenv("DM_RUMBLE_LOG")) { static _Atomic unsigned n; if (atomic_fetch_add(&n, 1) < 8) LOG("rumble: IsVibrationDeviceMounted %#x -> %d", h ? *h : 0, on); }
    return on;
}
// A forced vibration session lets the application vibrate while the system's vibration setting is off (hid's Begin/EndPermitVibrationSession). The host has no such system setting: its own
// rumble switch is the player's and a session does not override it, so there is nothing to begin or end. The SDK's own calls read the null hid service object: Super Mario Party (SDK 9.4)
// crashed at sdk+0x3526bc in hid::detail::EndPermitVibrationSession while booting (issue #2513)
HLE_FORCE("_ZN2nn3hid27BeginForcedVibrationSessionEv", "forced vibration session: the host has no system vibration setting for it to override", void, h_hid_VibForceBegin, void) {}
HLE_FORCE("_ZN2nn3hid25EndForcedVibrationSessionEv", "forced vibration session ends: nothing to restore", void, h_hid_VibForceEnd, void) {}
// The Switch 2's form of the same question (Kirby Air Riders asks soon after boot in a run with a window, main+0x10709b0; its SDK's call reads the same null service object)
HLE_FORCE("_ZN2nn3hid29IsOunceVibrationDeviceMountedERKNS0_21VibrationDeviceHandleE", "vibration (Switch 2): device mounted when the handle names a valid npad channel", unsigned, h_hid_VibMountedOunce, const uint32_t *h) {
    int m; return h && vib_valid(*h, &m);
}
// GetActual returns the sanitized guest value accepted by the host, before output-device adaptation.
HLE_FORCE("_ZN2nn3hid23GetActualVibrationValueEPNS0_14VibrationValueERKNS0_21VibrationDeviceHandleE", "vibration: last accepted channel value", void, h_hid_VibActual, dm_vibration *v, const uint32_t *h) {
    int m = 0; uint32_t targets = h ? vib_targets(*h, &m) : 0;
    *v = targets ? dm_haptics_actual(__builtin_ctz(targets), m) : (dm_vibration){0, 160, 0, 320};
}

// Poké Ball Plus (Palma, Pokémon Sword / Shield, SDK 7.3.2): the host has none. The SDK's own calls reach the hid service (SetPalmaBoostMode, the first, at start-up: a null read in
// hid::detail::SetPalmaBoostMode, sdk+0x238eb0). No npad reports the Palma style, so the game never gets a connection handle; every call on a handle fails as for a handle that is not
// connected (hid 202-3302, ResultPalmaInvalidHandle in yuzu's hid errors), and the operation complete event is never bound
#define RES_PALMA_INVALID_HANDLE (202u | 3302u << 9)
HLE_FORCE("_ZN2nn3hid17SetPalmaBoostModeEb", "Poké Ball Plus boost mode; the host has no Poké Ball Plus", void, h_hid_PalmaBoost, unsigned on) { (void)on; }
HLE_FORCE("_ZN2nn3hid24EnableAnyPalmaConnectionEv", "Poké Ball Plus pairing; the host has none", Result, h_hid_PalmaAnyOn, void) { return RES_OK; }
HLE_FORCE("_ZN2nn3hid25DisableAnyPalmaConnectionEv", "Poké Ball Plus pairing; the host has none", Result, h_hid_PalmaAnyOff, void) { return RES_OK; }
HLE_FORCE("_ZN2nn3hid24GetPalmaConnectionHandleEPNS0_21PalmaConnectionHandleERKj", "Poké Ball Plus connection handle: none connected", Result, h_hid_PalmaHandle, uint64_t *h, const uint32_t *id) {
    (void)id; if (h) *h = 0; return RES_PALMA_INVALID_HANDLE;
}
#define PALMA_FAIL(sym, what, fn, ...) HLE_FORCE(sym, "Poké Ball Plus " what ": fails, none connected", Result, fn, __VA_ARGS__) { return RES_PALMA_INVALID_HANDLE; }
PALMA_FAIL("_ZN2nn3hid15InitializePalmaERKNS0_21PalmaConnectionHandleE", "initialization", h_hid_PalmaInit, const void *h)
PALMA_FAIL("_ZN2nn3hid31BindPalmaOperationCompleteEventERKNS0_21PalmaConnectionHandleEPNS_2os15SystemEventTypeENS4_14EventClearModeE", "operation complete event", h_hid_PalmaBind, const void *h, void *ev, int mode)
PALMA_FAIL("_ZN2nn3hid21GetPalmaOperationInfoEPNS0_18PalmaOperationInfoERKNS0_21PalmaConnectionHandleE", "operation result", h_hid_PalmaOpInfo, void *info, const void *h)
PALMA_FAIL("_ZN2nn3hid17PlayPalmaActivityERKNS0_21PalmaConnectionHandleERKt", "activity", h_hid_PalmaPlay, const void *h, const uint16_t *i)
PALMA_FAIL("_ZN2nn3hid18SetPalmaFrModeTypeERKNS0_21PalmaConnectionHandleERKNS0_15PalmaFrModeTypeE", "FR mode", h_hid_PalmaFr, const void *h, const void *t)
PALMA_FAIL("_ZN2nn3hid13ReadPalmaStepERKNS0_21PalmaConnectionHandleE", "step count", h_hid_PalmaStepRead, const void *h)
PALMA_FAIL("_ZN2nn3hid15EnablePalmaStepERKNS0_21PalmaConnectionHandleEb", "step counting", h_hid_PalmaStepOn, const void *h, unsigned on)
PALMA_FAIL("_ZN2nn3hid14ResetPalmaStepERKNS0_21PalmaConnectionHandleE", "step count reset", h_hid_PalmaStepReset, const void *h)
PALMA_FAIL("_ZN2nn3hid27ReadPalmaApplicationSectionERKNS0_21PalmaConnectionHandleEim", "application section read", h_hid_PalmaAppRead, const void *h, int off, uint64_t n)
PALMA_FAIL("_ZN2nn3hid28WritePalmaApplicationSectionERKNS0_21PalmaConnectionHandleEimRKNS0_35PalmaApplicationSectionAccessBufferE", "application section write", h_hid_PalmaAppWrite, const void *h, int off, uint64_t n, const void *buf)
PALMA_FAIL("_ZN2nn3hid19ReadPalmaUniqueCodeERKNS0_21PalmaConnectionHandleE", "unique code", h_hid_PalmaCode, const void *h)
PALMA_FAIL("_ZN2nn3hid25SetPalmaUniqueCodeInvalidERKNS0_21PalmaConnectionHandleE", "unique code reset", h_hid_PalmaCodeOff, const void *h)
PALMA_FAIL("_ZN2nn3hid23WritePalmaActivityEntryERKNS0_21PalmaConnectionHandleERKtPKNS0_18PalmaActivityEntryE", "activity entry write", h_hid_PalmaActWrite, const void *h, const uint16_t *i, const void *e)
PALMA_FAIL("_ZN2nn3hid28WritePalmaRgbLedPatternEntryERKNS0_21PalmaConnectionHandleERKtPKvm", "LED pattern write", h_hid_PalmaLed, const void *h, const uint16_t *i, const void *p, uint64_t n)
PALMA_FAIL("_ZN2nn3hid19WritePalmaWaveEntryERKNS0_21PalmaConnectionHandleERKNS0_12PalmaWaveSetERKtPKvmm", "sound write", h_hid_PalmaWave, const void *h, const void *set, const uint16_t *i, const void *p, uint64_t n, uint64_t m)
PALMA_FAIL("_ZN2nn3hid37GetPalmaDataBaseIdentificationVersionERKNS0_21PalmaConnectionHandleE", "database version", h_hid_PalmaDbGet, const void *h)
PALMA_FAIL("_ZN2nn3hid37SetPalmaDataBaseIdentificationVersionERKNS0_21PalmaConnectionHandleEi", "database version", h_hid_PalmaDbSet, const void *h, int v)
PALMA_FAIL("_ZN2nn3hid19SuspendPalmaFeatureERKNS0_21PalmaConnectionHandleERKNS_4util10BitFlagSetILi32ENS0_12PalmaFeatureEEE", "feature suspension", h_hid_PalmaSuspend, const void *h, const void *f)
PALMA_FAIL("_ZN2nn3hid16ReadPalmaPlayLogERKNS0_21PalmaConnectionHandleERKt", "play log read", h_hid_PalmaLogRead, const void *h, const uint16_t *i)
PALMA_FAIL("_ZN2nn3hid17ResetPalmaPlayLogERKNS0_21PalmaConnectionHandleERKt", "play log reset", h_hid_PalmaLogReset, const void *h, const uint16_t *i)
