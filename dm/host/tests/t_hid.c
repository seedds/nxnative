// Players and controllers (GitHub issue #74): the Mac front end's slot assignment (pad_slots.h) and the npads hle_hid.c reports for each player, docked and handheld, with the
// game's supported npad ids; no controller, window or guest exists in this test (the hid take-overs are called directly, events are recorded by the stubs)
#include <time.h>
#include <unistd.h>
#include <sched.h>
#include <pthread.h>
static int hid_clock_gettime(clockid_t clock, struct timespec *ts);
static int hid_usleep(useconds_t usec);
static int hid_mutex_lock(pthread_mutex_t *m);
#define clock_gettime hid_clock_gettime
#define usleep hid_usleep
#define pthread_mutex_lock hid_mutex_lock
#include "../hle_hid.c"
#undef clock_gettime
#undef usleep
#undef pthread_mutex_lock
// Another thread's turn just before the chosen mutex is taken: run once, before the lock
static pthread_mutex_t *turn_mutex;
static void (*lock_turn)(void);
static int hid_mutex_lock(pthread_mutex_t *m) {
    if (m == turn_mutex && lock_turn) { void (*f)(void) = lock_turn; lock_turn = NULL; f(); }
    return pthread_mutex_lock(m);
}
#include "../pad_slots.h"
#include "../input_map.h"
#include "../front.h"
#include "../account_users.h"
#include <mach-o/getsect.h>
#include <mach-o/ldsyms.h>
void dm_oe_execute(int index, const void *param, size_t n) { (void)index; (void)param; (void)n; }   // DM_CTL "program", "webshot", "amiibo": not exercised here
void front_web_shot(const char *path) { (void)path; }
int dm_amiibo_scan(const char *path) { (void)path; return 0; }
void dm_amiibo_remove(void) {}
// The controller applet's prompt (front.h): -1 is no window; a test sets the answer and the players that join while it is up
static int g_prompt_answer = -1, g_prompt_calls, g_prompt_min, g_prompt_max; static uint32_t g_prompt_join; static void (*g_prompt_check)(void);
int front_ctrl_support(int min, int max) { g_prompt_calls++; g_prompt_min = min; g_prompt_max = max; if (g_prompt_check) g_prompt_check(); if (g_prompt_join) dm_pad_players(g_prompt_join); return g_prompt_answer; }

static int checks, fails, g_mode = 1, g_signals;
static void *g_signalled;
static time_t rumble_second = 1;
static uint64_t motion_now = 1000000000ull;
static void (*script_hold)(void);
static int hid_clock_gettime(clockid_t clock, struct timespec *ts) { (void)clock; *ts = (struct timespec){.tv_sec = rumble_second}; return 0; }
static int hid_usleep(useconds_t usec) { (void)usec; if (script_hold) script_hold(); return 0; }
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)
int dm_opmode(void) { return g_mode; }
static uint64_t guest_now = 1000000000ull;   // the guest clock (t_npad_imu_samples moves it)
uint64_t guest_ns(void) { return guest_now; }
// The answers' high-water marks (answer_tick) follow the real clock, which never goes back; the tests move the guest clock back and forth, so a test that sets it starts them again
static void hwm_clear(void) { memset((void *)&g_hwm_states, 0, sizeof g_hwm_states); memset((void *)&g_hwm_imu, 0, sizeof g_hwm_imu); }
uint64_t now_ns(void) { return motion_now; }
static _Atomic uint64_t g_test_lag;   // t_live_edges: the guest clock behind the host one (a freeze), as hle_os.c's g_glag
static int g_test_pinned;   // t_live_pinned: a frozen or DM_DETCLOCK guest clock, every host time mapped to the guest's now
uint64_t guest_ns_at_host_time(uint64_t host_ns) { return g_test_pinned ? guest_now : host_ns + guest_now - motion_now; }   // the two test clocks: host now is guest now
int guest_clock_pinned(void) { return g_test_pinned; }
static uint64_t test_frame;   // presented frames (t_rec moves it)
uint64_t dm_guest_frame(void) { return test_frame; }
// The touchscreen as the game would read it: the first finger, and whether one was put down since the last read (a touch's Start is reported once, hle_touch.c)
static int touch_down, touch_new, touch_downs; static float touch_x, touch_y;
static void touch_to(const dm_touch *t, int n) { if (n > 0) { touch_new |= !touch_down; touch_downs += !touch_down; touch_x = t[0].x; touch_y = t[0].y; } touch_down = n > 0; }
void (*_Atomic dm_touch_observer)(const dm_touch *t, int n);
void dm_touch_set(const dm_touch *t, int n) { touch_to(t, n); void (*o)(const dm_touch *, int) = atomic_load(&dm_touch_observer); if (o) o(t, n); }
void dm_touch_script(const dm_touch *t, int n) { touch_to(t, n); }
static int64_t touch_samp; static int touch_points = -1;   // hle_touch.c numbers every sample from 1; the last sample's points argument
static int touch_stub_n; static uint32_t touch_stub_attr[16];   // handheld samples carry this many fingers (finger i: attributes touch_stub_attr[i], x 100 + i)
int touch_fill_n(void *out, int max, uint64_t now, int points) {
    (void)now; touch_points = points; if (max < 1) max = 1; else if (max > 16) max = 16;
    uint8_t *o = out; memset(o, 0, 0x10 + 0x28 * (size_t)max);
    int32_t k = points ? (touch_stub_n < max ? touch_stub_n : max) : 0; int64_t s = ++touch_samp;
    memcpy(o, &s, 8); memcpy(o + 8, &k, 4);
    for (int32_t i = 0; i < k; i++) { int32_t v[4] = {(int32_t)touch_stub_attr[i], i, 100 + i, 0}; memcpy(o + 0x10 + 0x28 * i + 0x08, v, 16); }
    return k;
}
int gesture_fill(void *out, int n, uint64_t now) { (void)out; (void)n; (void)now; return 0; }
void dm_gfx_shot_at(long frame, const char *path) { (void)frame; (void)path; }
void hle_bind_system_event(void *g, int autoclear) { (void)g; (void)autoclear; }
void hle_signal_system_event(void *g) { g_signalled = g; g_signals++; }
int hle_signal_bound_system_event(void *g) { g_signalled = g; g_signals++; return 1; }
void dm_gfx_texlist(int target) { (void)target; }
// the guest address space (hle_svc.c): the unit test has none, so every stack is a host stack and the big-stack take-overs (the controller applet) run on it directly (hle_bigstack.c)
int dm_guest_as_contains(uintptr_t a) { (void)a; return 0; }
void dm_gfx_restop(void) {}
void dm_gfx_memtrim(void) {}
static int texraw_calls; static uint64_t texraw_serial; static unsigned texraw_level; static char texraw_path[256];
void dm_gfx_texraw(uint64_t serial, unsigned level, const char *path) {
    texraw_calls++; texraw_serial = serial; texraw_level = level;
    snprintf(texraw_path, sizeof texraw_path, "%s", path ? path : "");
}
void dm_ctl_peek(uint64_t a, int n) { (void)a; (void)n; }
void crash_dump_now(const char *why) { (void)why; }
void dm_ctl_memdump(uint64_t a, uint64_t n, const char *path) { (void)a; (void)n; (void)path; }
void dm_ctl_cvar_i32(uint64_t off, int32_t v) { (void)off; (void)v; }
void dm_ctl_cvar_f32(uint64_t off, float v) { (void)off; (void)v; }
void dm_gfx_texdump_next(const char *path) { (void)path; }
void dm_gfx_passdump_next(long n) { (void)n; }
void dm_gfx_addr_note(uint64_t a, char *note, size_t n) { (void)a; if (n) note[0] = 0; }   // DM_CTL "addr" (nvn_mtl.m)
void dm_gfx_bufsnap(const char *key, uint64_t a, size_t n, const char *path) { (void)key; (void)a; (void)n; (void)path; }   // DM_CTL "bufsnap" (nvn_mtl.m)
void probe_atrace(uint64_t lo, uint64_t n) { (void)lo; (void)n; }   // DM_CTL "atrace" (probe.c)
static int applet_depth, applet_opens, applet_closes_at_depth0;   // hle_oe.c: the applet stand-ins open and close their applet around the answer
void dm_applet_enter(const char *name) { (void)name; applet_depth++; applet_opens++; }
void dm_applet_leave(void) { applet_closes_at_depth0 += --applet_depth == 0; }

static uint64_t buttons_of(uint32_t id, uint32_t style) { NpadState s; fill(&s, id, style); return s.attributes ? s.buttons & 0xffff : 0; }
static int32_t lx_of(uint32_t id) { NpadState s; fill(&s, id, STYLE_FULLKEY); return s.lx; }
static void ids(const uint32_t *v, uint64_t n) { h_hid_SetIds(v, n); }
static NpadState npad_of(uint32_t id, uint32_t style) { NpadState s; fill(&s, id, style); return s; }   // all of it, the rail buttons (bits 24..27) included

static void t_slots(void) {
    pad_slots s; memset(&s, 0, sizeof s);
    static char a, b, c, d, b2, kbd;   // controllers stand in as distinct addresses
    CHECK(pad_slot_take(&s, &a, "Xbox Wireless Controller") == 0, "the first controller is player 1");
    CHECK(pad_slot_take(&s, &b, "DualSense Wireless Controller") == 1, "the second controller is player 2");
    CHECK(pad_slot_take(&s, &a, "Xbox Wireless Controller") == 0, "taking again keeps the slot");
    CHECK(pad_slot_mask(&s) == 0x3, "two slots held");
    CHECK(pad_slot_free(&s, &b) == 1 && pad_slot_of(&s, &b) < 0, "a disconnected controller frees its slot");
    CHECK(pad_slot_take(&s, &c, "Pro Controller") == 2, "another controller does not take the slot kept for the one that went away");
    CHECK(pad_slot_take(&s, &b2, "DualSense Wireless Controller") == 1, "the same controller reconnected gets its player back");
    CHECK(pad_slot_free(&s, &a) == 0, "player 1's controller goes away");
    CHECK(pad_slot_take(&s, &d, "8BitDo") == 0, "a new controller fills player 1 first");
    CHECK(pad_slot_free(&s, &d) == 0 && pad_slot_take(&s, &a, "Xbox Wireless Controller") == 0, "player 1's slot goes back to its name before any other");
    static char many[DM_PLAYERS];
    for (int i = 0; i < DM_PLAYERS - 3; i++) CHECK(pad_slot_take(&s, &many[i], "Pro Controller") == 3 + i, "the lowest unused slot");
    CHECK(pad_slot_mask(&s) == (1u << DM_PLAYERS) - 1, "every slot held");
    CHECK(pad_slot_take(&s, &many[DM_PLAYERS - 3], "Pro Controller") == -1, "a ninth controller gets no player");
    CHECK(pad_slot_take(&s, NULL, "x") == -1 && pad_slot_free(&s, NULL) == -1, "no owner, no slot");
    memset(&s, 0, sizeof s);   // DM_KBD_PLAYER=own: the keyboard holds player 1 for good
    CHECK(pad_slot_take(&s, &kbd, "keyboard") == 0 && pad_slot_take(&s, &a, "Xbox Wireless Controller") == 1, "with the keyboard on its own the first controller is player 2");
}

static void t_npads(void) {
    // One player (the keyboard, or one controller): as before, everything is player 1 on No1 docked
    g_mode = 1; dm_pad_players(0);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_FULLKEY && h_hid_GetStyle(&(uint32_t){1}) == 0 && h_hid_GetStyle(&(uint32_t){NPAD_HANDHELD}) == 0, "one player: No1 only");
    CHECK(dm_player_npad(0) == 0 && dm_player_npad(1) == 1 && dm_player_npad(7) == 7, "player n on No n docked");
    dm_input_set(DM_BTN_X, 100, 0, 0, 0); dm_pad_set(DM_BTN_A, -200, 0, 0, 0);
    CHECK(buttons_of(0, STYLE_FULLKEY) == (DM_BTN_X | DM_BTN_A) && lx_of(0) == -200, "keyboard and player 1's controller are ORed, the stick deflected more wins");
    dm_input_set(0, 0, 0, 0, 0); dm_pad_set(0, 0, 0, 0, 0); buttons_of(0, STYLE_FULLKEY);

    // Two controllers: player 2 on No2 with its own input, the style event of No2 signalled
    static uint8_t ev1[0x40];
    h_hid_BindStyleEv(&(uint32_t){1}, ev1, 0);
    CHECK(g_signals == 0, "no signal on binding an npad with no controller");
    dm_pad_players(0x3);
    CHECK(g_signals == 1 && g_signalled == ev1, "No2's style event signalled when player 2's controller connects");
    CHECK(h_hid_GetStyle(&(uint32_t){1}) == STYLE_FULLKEY, "player 2 is a full-key controller on No2");
    dm_pad_set_player(1, DM_BTN_B, 0, 0, 0, 0);
    dm_pad_set_player(1, DM_BTN_RSL, -STICK_THRESH - 1, STICK_THRESH, 0, 0);
    dm_pad_set(DM_BTN_Y, 100, 0, 0, STICK_THRESH + 1);
    CHECK(dm_cheats_keys() == (DM_BTN_Y | (1u << 16) | (1u << 21)), "cheats merge stick directions and omit rail buttons and released presses");
    CHECK(buttons_of(1, STYLE_FULLKEY) == DM_BTN_B, "the cheat read leaves player 2's latched press for the game");
    dm_pad_set_player(1, DM_BTN_B, 300, 0, 0, 0); dm_pad_set(DM_BTN_Y, 0, 0, 0, 0);
    CHECK(buttons_of(1, STYLE_FULLKEY) == DM_BTN_B && lx_of(1) == 300, "player 2 reads its own controller");
    CHECK(buttons_of(0, STYLE_FULLKEY) == DM_BTN_Y && lx_of(0) == 0, "player 1 does not see player 2");
    CHECK(buttons_of(1, STYLE_HANDHELD) == 0, "player 2 is not a handheld controller");
    CHECK(h_hid_Led(&(uint32_t){0}) == 0x1 && h_hid_Led(&(uint32_t){1}) == 0x3 && h_hid_Led(&(uint32_t){7}) == 0x6, "player LED patterns");
    {   // Home button protection: what the game set, per npad, off by default (Nintendo Switch Sports Resort asks at boot)
        uint32_t no1 = 0, no8 = 7, other = 0x10, handheld = 0x20, bad = 9;
        CHECK(!h_hid_HomeProtectOn(&no1) && !h_hid_HomeProtectOn(&handheld), "Home protection starts off");
        h_hid_HomeProtect(&no1, true); h_hid_HomeProtect(&handheld, true);
        CHECK(h_hid_HomeProtectOn(&no1) && h_hid_HomeProtectOn(&handheld) && !h_hid_HomeProtectOn(&no8) && !h_hid_HomeProtectOn(&other), "on for the npads the game turned it on for");
        h_hid_HomeProtect(&no1, false);
        CHECK(!h_hid_HomeProtectOn(&no1) && h_hid_HomeProtectOn(&handheld), "off again for No1, Handheld kept");
        h_hid_HomeProtect(&bad, true); CHECK(!h_hid_HomeProtectOn(&bad) && !h_hid_HomeProtectOn(NULL), "an id that is no npad: off");
        h_hid_HomeProtect(&handheld, false);
    }
    int32_t info[2]; int8_t arg[8] = {1, 4};
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 2 && info[1] == 0, "the controller applet reports two players, player 1 selected");
    CHECK(applet_opens == 1 && applet_depth == 0 && applet_closes_at_depth0 == 1, "the controller applet opens and closes once around its answer (focus 2, then 1)");
    arg[1] = 1; h_hid_ShowCtrl(info, arg);
    CHECK(info[0] == 1, "the applet's count is capped at the game's maximum");
    arg[0] = 3; arg[1] = 4;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_CTRL_CANCELED && info[0] == 2, "fewer players than the game's minimum: canceled (2202-3101), as the player closing the applet");
    CHECK(h_hid_ShowCtrl0(arg) == RES_CTRL_CANCELED, "the overload without a result: canceled too");
    arg[0] = 2; CHECK(h_hid_ShowCtrl0(arg) == RES_OK, "the overload without a result: OK when the minimum is met");
    CHECK(g_prompt_calls == 2 && g_prompt_min == 3 && g_prompt_max == 4, "below the minimum the front end's prompt is asked, with the game's minimum and maximum");
    {   // GitHub issue #1640: with a window the prompt waits for players to join
        int calls = g_prompt_calls; arg[0] = 3; arg[1] = 4;
        g_prompt_answer = 1; g_prompt_join = 0x7;
        CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 3, "a third player joins while the prompt is up: OK with three");
        g_prompt_join = 0x3; dm_pad_players(0x3);
        CHECK(h_hid_ShowCtrl(info, arg) == RES_CTRL_CANCELED && info[0] == 2, "the prompt done with fewer than the minimum: canceled all the same");
        g_prompt_answer = 0; g_prompt_join = 0x7;
        CHECK(h_hid_ShowCtrl(info, arg) == RES_CTRL_CANCELED && info[0] == 3, "the player closes the prompt (B): canceled, whoever joined");
        dm_pad_players(0x3); g_prompt_answer = 1; g_prompt_join = 0;
        setenv("DM_CTL", "/nonexistent", 1);
        CHECK(h_hid_ShowCtrl(info, arg) == RES_CTRL_CANCELED && g_prompt_calls == calls + 3, "scripted input (DM_CTL): no prompt, canceled at once");
        unsetenv("DM_CTL");
        arg[0] = 2; CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && g_prompt_calls == calls + 3, "the minimum met: no prompt");
        g_prompt_answer = -1;
    }
    CHECK(h_hid_Strap() == RES_OK && h_hid_StrapArg(arg) == RES_OK, "both strap guide overloads answer as the player closing the guide");
    CHECK(applet_opens == 12 && applet_depth == 0, "every answer opened and closed its applet");
    arg[0] = 1;
    CHECK(six_connected(0x0100 | 3) && !six_connected(0x0200 | 3), "player 2 has a six-axis sensor, No3 none");
    {   // GitHub issue #2237: more players than the game's maximum. The applet leaves the players past it out, so the game does not see them and open it again
        arg[0] = 1; arg[1] = 1; g_signals = 0;
        CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 1 && dm_players_reported() == 1, "two players, one wanted: the applet answers one and one is reported");
        CHECK(h_hid_GetStyle(&(uint32_t){1}) == 0 && buttons_of(1, STYLE_FULLKEY) == 0, "No2 reads as not connected");
        CHECK(g_signals == 1 && g_signalled == ev1, "No2's style event tells the game");
        CHECK(buttons_of(0, STYLE_FULLKEY) == (DM_BTN_Y | DM_BTN_B) && lx_of(0) == 300, "a maximum of one: the controller left out feeds player 1");
        g_signals = 0;
        CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 1 && g_signals == 0, "asked again: the same answer, nothing changes");
        h_hid_ShowCtrl(info, NULL); CHECK(info[0] == 1, "the applet without arguments reports the players the game sees");
        dm_pad_players(0x1); dm_pad_players(0x3); dm_pad_set_player(1, DM_BTN_B, 300, 0, 0, 0);
        CHECK(h_hid_GetStyle(&(uint32_t){1}) == STYLE_FULLKEY, "a controller that went away and came back is a player again, until the applet says otherwise");
        CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && h_hid_GetStyle(&(uint32_t){1}) == 0, "and the applet leaves it out again");
        dm_pad_players(0x7); dm_pad_set_player(2, DM_BTN_X, 0, 0, 0, 0);
        CHECK(h_hid_GetStyle(&(uint32_t){2}) == STYLE_FULLKEY, "a third controller connects: a player of its own, on No3");
        arg[1] = 2;
        CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 2, "one to two players wanted, three connected: two");
        CHECK(h_hid_GetStyle(&(uint32_t){1}) == STYLE_FULLKEY && h_hid_GetStyle(&(uint32_t){2}) == 0, "the lowest players stay: player 2 is back, player 3 is left out");
        CHECK(buttons_of(0, STYLE_FULLKEY) == DM_BTN_Y && buttons_of(1, STYLE_FULLKEY) == DM_BTN_B, "a maximum above one: the controller left out feeds nobody");
        arg[1] = 4;
        CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 3 && buttons_of(2, STYLE_FULLKEY) == DM_BTN_X, "the applet opened for up to four: all three play");
        arg[1] = 1; h_hid_ShowCtrl(info, arg);
        CHECK(h_hid_GetStyle(&(uint32_t){1}) == 0 && h_hid_GetStyle(&(uint32_t){2}) == 0, "one wanted: players 2 and 3 left out");
        CHECK(buttons_of(0, STYLE_FULLKEY) == (DM_BTN_Y | DM_BTN_B | DM_BTN_X), "and both feed player 1");
        ids((const uint32_t[]){0, 1, 2, NPAD_HANDHELD}, 4);
        CHECK(h_hid_GetStyle(&(uint32_t){1}) == STYLE_FULLKEY && h_hid_GetStyle(&(uint32_t){2}) == STYLE_FULLKEY, "the game sets its supported npads again: everyone counts again");
        ids((const uint32_t[]){0, 1, 2, 3, 4, 5, 6, 7, NPAD_HANDHELD}, 9);
        dm_pad_players(0x3); arg[1] = 4;
    }

    // A one-player game ({No1, Handheld}): player 2's controller plays as player 1, No2 reads as not connected
    g_signals = 0; ids((const uint32_t[]){0, NPAD_HANDHELD}, 2);
    CHECK(g_signals == 1 && g_signalled == ev1, "No2's style event signalled when the game stops supporting it");
    CHECK(h_hid_GetStyle(&(uint32_t){1}) == 0 && buttons_of(1, STYLE_FULLKEY) == 0, "No2 not reported");
    CHECK(buttons_of(0, STYLE_FULLKEY) == (DM_BTN_Y | DM_BTN_B) && lx_of(0) == 300, "player 2's controller feeds player 1");
    h_hid_ShowCtrl(info, NULL);
    CHECK(info[0] == 1, "the applet reports one player");

    // A four-player game: a fifth controller is not used, nor merged into player 1
    ids((const uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5);
    dm_pad_players(0x1f); dm_pad_set_player(4, DM_BTN_ZR, 0, 0, 0, 0);
    CHECK(h_hid_GetStyle(&(uint32_t){3}) == STYLE_FULLKEY && h_hid_GetStyle(&(uint32_t){4}) == 0, "players 1..4 reported, player 5 not");
    CHECK(!(buttons_of(0, STYLE_FULLKEY) & DM_BTN_ZR), "player 5 does not feed player 1 in a game for four");
    h_hid_ShowCtrl(info, NULL);
    CHECK(info[0] == 4, "the applet reports four players");

    // Each pad contributes only its mapped targets. A click between reads arrives once, a held paddle leaves with its controller.
    pad_map map; pad_map_default(&map);
    CHECK(!pad_map_parse(&map, "Paddle1=A,A=B,Touchpad=Minus"), "extra button map");
    uint64_t paddle = pad_map_target(&map, IM_PAD_PADDLE1);
    dm_pad_set_player(1, paddle | pad_map_target(&map, IM_PAD_TOUCHPAD), 0, 0, 0, 0);
    dm_pad_set_player(1, paddle, 0, 0, 0, 0);
    CHECK(npad_of(1, STYLE_FULLKEY).buttons == (DM_BTN_A | DM_BTN_MINUS) && npad_of(1, STYLE_FULLKEY).buttons == DM_BTN_A,
          "player 2 receives the click once and the held paddle directly, without source bits");
    CHECK(buttons_of(0, STYLE_FULLKEY) == DM_BTN_Y, "player 1 still has only its own button");
    // Player 2 goes away: No2 disconnected, its input released
    dm_pad_players(0x1);
    CHECK(h_hid_GetStyle(&(uint32_t){1}) == 0 && atomic_load(&g_pad_btn[1]) == 0, "a disconnected player's npad and input are cleared");

    // Handheld mode: player 1 on Handheld, player 2 on No2 (No1 stays empty)
    g_mode = 0; dm_pad_players(0x3); dm_pad_set_player(1, DM_BTN_L, 0, 0, 0, 0);
    CHECK(dm_player_npad(0) == NPAD_HANDHELD && dm_player_npad(1) == 1, "handheld: player 1 on Handheld, player 2 on No2");
    CHECK(h_hid_GetStyle(&(uint32_t){NPAD_HANDHELD}) == STYLE_HANDHELD && h_hid_GetStyle(&(uint32_t){0}) == 0 && h_hid_GetStyle(&(uint32_t){1}) == STYLE_FULLKEY, "handheld styles");
    CHECK(buttons_of(NPAD_HANDHELD, STYLE_HANDHELD) == DM_BTN_Y && buttons_of(1, STYLE_FULLKEY) == DM_BTN_L, "handheld: each player its own input");
    h_hid_ShowCtrl(info, NULL);
    CHECK(info[0] == 2 && info[1] == NPAD_HANDHELD, "handheld: the applet selects the handheld controller");
}


// The console mode at run time (dm_set_opmode → dm_hid_opmode_changed): player 1 moves between No1 and Handheld and both npads' style events are signalled, Handheld's too
// (GitHub issue #2143); a pair of Joy-Cons split over two npads gives up the second one in handheld mode, and that npad's event is signalled as well
static void t_opmode(void) {
    static uint8_t e0[0x40], e1[0x40], eh[0x40];
    g_mode = 1; ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); dm_pad_players(1); h_hid_SetStyles(0xffffffffu);
    g_signals = 0; h_hid_BindStyleEv(&(uint32_t){0}, e0, 0);
    CHECK(g_signals == 1 && g_signalled == e0, "binding No1 docked: signalled once for its controller");
    h_hid_BindStyleEv(&(uint32_t){NPAD_HANDHELD}, eh, 0); h_hid_BindStyleEv(&(uint32_t){1}, e1, 0);
    CHECK(g_signals == 1, "binding Handheld and No2 docked: no controller, no signal");
    dm_hid_opmode_changed(); CHECK(g_signals == 1, "no mode change, no style change: no signal");
    g_signals = 0; g_signalled = NULL; g_mode = 0; dm_hid_opmode_changed();
    CHECK(g_signals == 2 && g_signalled == eh, "to handheld: No1 and Handheld signalled");
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == 0 && h_hid_GetStyle(&(uint32_t){NPAD_HANDHELD}) == STYLE_HANDHELD, "player 1 is on Handheld");
    g_signals = 0; g_mode = 1; dm_hid_opmode_changed();
    CHECK(g_signals == 2 && h_hid_GetStyle(&(uint32_t){0}) == STYLE_FULLKEY && h_hid_GetStyle(&(uint32_t){NPAD_HANDHELD}) == 0, "back to console: both signalled again, player 1 on No1");
    // A split pair: left on No1, right on No2 while docked; handheld takes both back
    dm_joy_attach(0, 3); h_hid_JoySingle(&(uint32_t){0});
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYLEFT && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT, "a split pair docked: JoyLeft on No1, JoyRight on No2");
    g_signals = 0; g_mode = 0; dm_hid_opmode_changed();
    CHECK(g_signals == 3 && h_hid_GetStyle(&(uint32_t){1}) == 0, "to handheld with a split pair: No1, No2 and Handheld signalled, No2 empty");
    g_signals = 0; g_mode = 1; dm_hid_opmode_changed();
    CHECK(g_signals == 3 && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT, "back to console: the three again, the right Joy-Con on No2");
    h_hid_JoyDual(&(uint32_t){0}); dm_joy_attach(0, 0);
    // An npad bound while its controller is there is told that style by the bind: the next report signals nothing for it
    static uint8_t e0b[0x40]; h_hid_BindStyleEv(&(uint32_t){0}, e0b, 0);
    g_signals = 0; dm_pad_players(1); dm_hid_opmode_changed(); CHECK(g_signals == 0, "nothing changed since the bind: no signal");
}

// Joy-Cons as devices of their own (dm_joy_attach / dm_joy_set): nothing changes until a front end reports a Joy-Con half; then the pair is a JoyDual npad, splits into JoyLeft and
// JoyRight when the game asks for single assignment (or the controller applet needs another player), keeps the rail buttons, and has vibration handles per Joy-Con. Handheld: unchanged.
static void t_joycons(void) {
    g_mode = 1; ids((uint32_t[]){0, 1, 2, 3}, 4); dm_pad_players(1);
    h_hid_SetStyles(STYLE_FULLKEY | STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_FULLKEY, "no Joy-Con reported: player 1 is full-key, as before");
    { int m; CHECK(vib_targets(0x0003, &m) && m == 0, "and its full-key vibration handle reaches it"); }
    dm_haptics_route(0, 1);
    static uint8_t ev0[0x40]; h_hid_BindStyleEv(&(uint32_t){0}, ev0, 0);
    g_signals = 0; dm_joy_attach(0, 3);
    CHECK(g_signals == 1 && g_signalled == ev0 && h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL, "a left and a right Joy-Con on player 1: one JoyDual npad, No1's style event signalled and no other");
    g_signals = 0; dm_joy_attach(0, 3); CHECK(g_signals == 0, "the same Joy-Cons reported again: no signal");
    dm_joy_set(0, 0, DM_BTN_UP | DM_BTN_LSL, -20000, 0); dm_joy_set(0, 1, DM_BTN_A | DM_BTN_RSR, 0, 15000);
    NpadState st = npad_of(0, STYLE_JOYDUAL);
    CHECK((st.buttons & (DM_BTN_UP | DM_BTN_A | DM_BTN_LSL | DM_BTN_RSR)) == (DM_BTN_UP | DM_BTN_A | DM_BTN_LSL | DM_BTN_RSR), "JoyDual: both Joy-Cons' buttons, the rail buttons kept");
    CHECK(st.lx == -20000 && st.ry == 15000 && (st.attributes & (ATTR_LEFT_CONN | ATTR_RIGHT_CONN)) == (ATTR_LEFT_CONN | ATTR_RIGHT_CONN), "JoyDual: each Joy-Con's stick on its side, both halves connected");
    uint32_t h[2], id = 0;
    CHECK(h_hid_VibHandles(h, 2, &id, STYLE_JOYDUAL) == 2 && (h[0] & 0xff) == 5 && h[1] == (h[0] | 1u << 16), "JoyDual vibration handles: type 5, a motor per Joy-Con");
    { int m; CHECK(vib_targets(h[1], &m) == 1 && m == 1, "the right Joy-Con's JoyDual handle reaches motor 1"); }
    { int m; CHECK(vib_targets(0x10003, &m) == 1 && m == 1 && vib_targets(0x0003, &m) == 1 && m == 0, "the full-key handles the game got before the pair connected still reach both Joy-Cons"); }

    // The game supports no Joy-Con style: the pad's merged state as full-key, as before
    h_hid_SetStyles(STYLE_FULLKEY);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_FULLKEY, "no Joy-Con style supported: full-key");
    h_hid_SetStyles(STYLE_FULLKEY | STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT);

    // Single assignment: the left Joy-Con stays on No1, the right one takes No2 (no player of its own there)
    h_hid_JoySingle(&(uint32_t){0});
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 1 && h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYLEFT && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT, "single: JoyLeft on No1, JoyRight on No2");
    st = npad_of(1, STYLE_JOYRIGHT);
    CHECK((st.buttons & (DM_BTN_A | DM_BTN_RSR)) == (DM_BTN_A | DM_BTN_RSR) && !(st.buttons & DM_BTN_UP) && st.ry == 15000 && st.attributes == (ATTR_CONNECTED | ATTR_RIGHT_CONN), "the right half on No2: its own buttons and stick only");
    id = 1; CHECK(h_hid_VibHandles(h, 2, &id, STYLE_JOYRIGHT) == 1 && (h[0] & 0xff) == 7, "JoyRight: one vibration handle, type 7");
    { int m; CHECK(vib_targets(h[0], &m) == 1 && m == 1, "it reaches player 1's right motor, on No2"); }
    uint32_t other = 9; CHECK(h_hid_JoySingleOut(&other, &(uint32_t){0}, 0) == 1 && other == 1, "single assignment with the other half: No2");
    h_hid_JoyDual(&(uint32_t){0});
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL && h_hid_GetStyle(&(uint32_t){1}) == 0, "dual again: one JoyDual npad, No2 empty");

    // The controller applet asks for two players with one pair connected: it splits the pair, as holding the Joy-Cons sideways does on a Switch
    int32_t info[2]; int8_t arg[8] = {2, 4};
    { int calls = g_prompt_calls;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 2 && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT, "the applet splits the pair for a second player");
    CHECK(g_prompt_calls == calls && dm_players_reported() == 2, "the split pair is enough: no controller prompt, and the prompt's count (dm_players_reported) sees two players"); }
    h_hid_JoyDual(&(uint32_t){0});

    // Joining a pair the game split back into one controller. MergeSingleJoyAsDualJoy on its two npads, either way round; npads that are not the halves of one split pair: no change
    h_hid_JoySingle(&(uint32_t){0});
    CHECK(h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT, "split for the merge");
    g_signals = 0;
    CHECK(h_hid_Merge(&(uint32_t){0}, &(uint32_t){1}) == RES_OK && h_hid_GetJoyAssign(&(uint32_t){0}) == 0 && h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL && h_hid_GetStyle(&(uint32_t){1}) == 0 && g_signals >= 1,
          "merge: one JoyDual npad again, No2 empty, style event signalled");
    h_hid_JoySingle(&(uint32_t){0});
    CHECK(h_hid_Merge(&(uint32_t){1}, &(uint32_t){0}) == RES_OK && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYDUAL && h_hid_GetStyle(&(uint32_t){0}) == 0 && dm_player_npad(0) == 1,
          "merge with the npads the other way round: the pair is on the first one named");
    h_hid_Swap(&(uint32_t){0}, &(uint32_t){1});
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL && h_hid_GetStyle(&(uint32_t){1}) == 0, "and back on No1 by a swap");
    h_hid_JoySingle(&(uint32_t){0});
    CHECK(h_hid_Merge(&(uint32_t){2}, &(uint32_t){3}) == RES_NPAD_NOT_CONNECTED && h_hid_GetJoyAssign(&(uint32_t){0}) == 1 && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT, "merge of other npads: still split");
    CHECK(h_hid_Merge(&(uint32_t){0}, &(uint32_t){2}) == RES_NPAD_NOT_CONNECTED && h_hid_GetJoyAssign(&(uint32_t){0}) == 1 && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT, "merge with one half and a wrong partner: still split");
    // L on the left Joy-Con and R on the right one held for 3 s (without rail buttons, while docked) join a pair the game split
    dm_joy_set(0, 0, DM_BTN_L, 0, 0); dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    motion_now -= 1000ull; dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 1, "clock earlier than start timestamp: no underflow rejoin");
    motion_now += 2000001000ull; dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 1, "L + R for 2 s: still split");
    dm_joy_set(0, 0, DM_BTN_L | DM_BTN_LSL, 0, 0); motion_now += 2000000000ull; dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 1, "rail button held with L + R: does not rejoin");
    dm_joy_set(0, 0, DM_BTN_L, 0, 0); motion_now += 2000000000ull; dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 1, "after rail button cleared: the 3 s start again");
    g_mode = 0; motion_now += 2000000000ull; dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 1, "handheld mode: L + R does not change docked split assignment");
    g_mode = 1; dm_joy_set(0, 0, DM_BTN_L, 0, 0); dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    dm_joy_set(0, 0, 0, 0, 0); motion_now += 2000000000ull; dm_joy_set(0, 0, DM_BTN_L, 0, 0); motion_now += 2000000000ull; dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 1, "let go in between: the 3 s start again");
    g_signals = 0; motion_now += 1500000000ull; dm_joy_set(0, 0, DM_BTN_L, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 0 && h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL && h_hid_GetStyle(&(uint32_t){1}) == 0 && g_signals >= 1,
          "L + R held 3 s: one JoyDual npad again, style event signalled");
    dm_joy_set(0, 0, 0, 0, 0); dm_joy_set(0, 1, 0, 0, 0);
    // StartLrAssignmentMode: L + R rejoins a split pair immediately when JoyDual is supported (and not once stopped or when JoyDual is unsupported)
    h_hid_JoySingle(&(uint32_t){0}); h_hid_LrStart();
    h_hid_SetStyles(STYLE_JOYLEFT | STYLE_JOYRIGHT);
    dm_joy_set(0, 0, DM_BTN_L, 0, 0); dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 1, "LR assignment mode without JoyDual supported: stays split");
    dm_joy_set(0, 0, 0, 0, 0); dm_joy_set(0, 1, 0, 0, 0);
    h_hid_SetStyles(STYLE_FULLKEY | STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT);
    g_signals = 0; dm_joy_set(0, 0, DM_BTN_L, 0, 0); dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 0 && h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL && h_hid_GetStyle(&(uint32_t){1}) == 0 && g_signals >= 1,
          "LR assignment mode: L + R rejoins immediately and signals style event");
    dm_joy_set(0, 0, 0, 0, 0); dm_joy_set(0, 1, 0, 0, 0);
    h_hid_LrStop(); h_hid_JoySingle(&(uint32_t){0});
    dm_joy_set(0, 0, DM_BTN_L, 0, 0); dm_joy_set(0, 1, DM_BTN_R, 0, 0);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 1, "after StopLrAssignmentMode: quick L + R stays split");
    dm_joy_set(0, 0, 0, 0, 0); dm_joy_set(0, 1, 0, 0, 0); h_hid_JoyDual(&(uint32_t){0});

    // Handheld mode: player 1's Joy-Cons count as attached to the console (the Handheld npad), and are never split
    g_mode = 0; ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3);
    CHECK(h_hid_GetStyle(&(uint32_t){NPAD_HANDHELD}) == STYLE_HANDHELD && h_hid_GetStyle(&(uint32_t){0}) == 0, "handheld: player 1's Joy-Cons are the Handheld npad");
    g_mode = 1; ids((uint32_t[]){0, 1, 2, 3}, 4);

    // One Joy-Con alone on player 2: JoyRight on No2; leaving: full-key again
    dm_pad_players(3); dm_joy_attach(1, 2);
    CHECK(h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT, "one right Joy-Con alone: JoyRight on its own npad");
    dm_joy_attach(1, 0); dm_joy_attach(0, 0);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_FULLKEY && h_hid_GetStyle(&(uint32_t){1}) == STYLE_FULLKEY, "no Joy-Con reported any more: full-key controllers, as before");
    dm_haptics_route(0, 0); dm_pad_players(1); h_hid_SetStyles(0xffffffffu);
}

// A Joy-Con's mouse sensor (dm_joy_mouse): its JcmsState ring by handle (npad id, JcmsType 0 left / 1 right), newest first; none for a Joy-Con that never reported
static void t_jcms(void) {
    g_mode = 1; ids((uint32_t[]){0, 1}, 2); dm_pad_players(1); dm_joy_attach(0, 3);
    JcmsState st[4]; uint32_t hl = h_hid_JcmsHandle(&(uint32_t){0}, &(uint32_t){0}), hr = h_hid_JcmsHandle(&(uint32_t){0}, &(uint32_t){1});
    CHECK(hl == 0x000 && hr == 0x100 && h_hid_JcmsStates(st, 4, &hr) == 0, "no mouse samples before a front end reports them");
    CHECK(!dm_joy_mouse_wanted(), "the sensors stay off until the game sets them up");
    h_hid_JcmsInit(NULL, 0); CHECK(dm_joy_mouse_wanted(), "InitializeJcms asks for the sensors");
    h_hid_NmouseInit(NULL, 0, 1920, 1080); h_hid_JcmsFini(); CHECK(dm_joy_mouse_wanted(), "the pointer still wants them after FinalizeJcms");
    h_hid_NmouseFini(); CHECK(!dm_joy_mouse_wanted(), "off again once both are finalized");
    dm_joy_mouse(0, 1, 5, -3, DM_JOYMOUSE_CONNECTED | DM_JOYMOUSE_ON_SURFACE); dm_joy_mouse(0, 1, 7, 2, DM_JOYMOUSE_CONNECTED | DM_JOYMOUSE_ON_SURFACE);
    CHECK(h_hid_JcmsStates(st, 4, &hr) == 2 && st[0].sampling == 2 && st[0].dx == 7 && st[1].dy == -3 && st[0].attributes == 3, "the right Joy-Con's samples, newest first");
    CHECK(h_hid_JcmsStates(st, 4, &hl) == 0, "the left Joy-Con has reported none");
    memset(st, 0xff, sizeof st); h_hid_JcmsState(st, &hr);
    CHECK(st[0].sampling == 2 && st[0].dx == 7 && st[0].unk0 == 0, "GetJcmsState: the newest");
    for (int i = 0; i < 40; i++) dm_joy_mouse(0, 1, i, 0, 1);
    CHECK(h_hid_JcmsStates(st, 4, &hr) == 4 && st[0].dx == 39 && st[3].dx == 36, "a full ring keeps the newest");
    uint32_t bad = 0x200; CHECK(h_hid_JcmsStates(st, 4, &bad) == 0, "a JcmsType past 1 has no states");
    // The pointer: a handle per Joy-Con whose sensor reports, the one last used on a surface first, kept first while lifted
    uint64_t nh[4]; CHECK(h_hid_NmouseHandles(nh, 4, 0) == 1 && (nh[0] & 0xffff) == 0x0001, "one pointer handle: the right Joy-Con, the only one that reported");
    dm_joy_mouse(0, 0, 1, 1, DM_JOYMOUSE_CONNECTED | DM_JOYMOUSE_ON_SURFACE);
    CHECK(h_hid_NmouseHandles(nh, 4, 0) == 2 && (nh[0] & 1) == 0 && (nh[1] & 1) == 1, "the left Joy-Con, last on a surface, comes first");
    dm_joy_mouse(0, 0, 0, 0, DM_JOYMOUSE_CONNECTED);
    CHECK(h_hid_NmouseHandles(nh, 4, 0) == 2 && (nh[0] & 1) == 0, "it stays first while lifted");
    NmouseState ns; CHECK(h_hid_NmouseState(&ns, nh[0]) && (ns.attributes & 2) && !(ns.attributes & 1) && !h_hid_NmouseState(&ns, 0), "its state: connected, off the surface; the merged handle has none");
    // The Joy-Con 2 styles: a Joy-Con 2 pair shows JoyDual's Joy-Con 2 form to a game that supports only that
    h_hid_SetStyles(STYLE_JOYDUAL2); dm_joy_attach(0, 3 | DM_JOY_2);
    CHECK((h_hid_GetStyle(&(uint32_t){0}) & (STYLE_JOYDUAL | STYLE_JOYDUAL2)) == (STYLE_JOYDUAL | STYLE_JOYDUAL2), "a Joy-Con 2 pair: JoyDual with its Joy-Con 2 bit");
    dm_joy_attach(0, 3); CHECK(!(h_hid_GetStyle(&(uint32_t){0}) & STYLE_JOYDUAL2), "a plain pair: no Joy-Con 2 bit");
    h_hid_SetStyles(0xffffffffu); dm_joy_attach(0, 0);
}

static dm_haptic_state vibration[DM_PLAYERS];
static int vibration_calls;
static void vibration_sink(dm_haptic_state s) { vibration[s.player] = s; vibration_calls++; }
static void t_vibration(void) {
    uint32_t h[2] = {0}, id = 0, info[2];
    dm_vibration v = {0.25, 160, 0.5, 320}, got;
    g_mode = 1; ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); dm_pad_players(3);
    uint32_t hh[2] = {0}, disconnected[2] = {0};
    CHECK(!h_hid_VibPermit() && h_hid_VibHandles(h, 2, &id, STYLE_FULLKEY) == 2, "no sink: handles exist, vibration is not permitted");
    CHECK(h_hid_VibHandles(hh, 2, &(uint32_t){NPAD_HANDHELD}, STYLE_HANDHELD) == 2 &&
          hh[0] == 0x2004 && hh[1] == 0x12004 && !h_hid_VibMounted(&hh[0]), "inactive handheld handles while docked");
    CHECK(h_hid_VibHandles(disconnected, 2, &(uint32_t){7}, STYLE_FULLKEY) == 2 &&
          disconnected[0] == 0x703 && disconnected[1] == 0x10703 && !h_hid_VibMounted(&disconnected[0]),
          "disconnected player has two FullKey handles with no mounted device");
    h_hid_VibInfo(info, &disconnected[0]); CHECK(info[0] == 1 && info[1] == 1, "disconnected FullKey left motor type and position");
    h_hid_VibInfo(info, &disconnected[1]); CHECK(info[0] == 1 && info[1] == 2, "disconnected FullKey right motor type and position");
    h_hid_VibInfo(info, &(uint32_t){0x20003}); CHECK(info[0] == 0 && info[1] == 0, "invalid motor has unknown device info");
    CHECK(h_hid_VibHandles(hh, 2, &(uint32_t){8}, STYLE_FULLKEY) == 0 && hh[0] == 0x2004,
          "invalid npad ID leaves the output alone");
    dm_haptics_init(vibration_sink, 1);
    CHECK(h_hid_VibPermit() && h_hid_VibHandles(h, 2, &id, STYLE_FULLKEY) == 2,
          "rumble on with no controller routed: permitted, handles exist");
    CHECK(h_hid_VibMounted(&h[0]) && h_hid_VibMounted(&h[1]),
          "both channels are mounted before a haptics output is routed");
    CHECK(h_hid_VibMountedOunce(&h[0]) && h_hid_VibMountedOunce(&h[1]), "Switch 2 channels are mounted before routing too");
    h_hid_VibInfo(info, &h[0]); CHECK(info[0] == 1 && info[1] == 1, "left motor answers before routing");
    h_hid_VibInfo(info, &h[1]); CHECK(info[0] == 1 && info[1] == 2, "right motor answers before routing");
    h_hid_SendVib(&h[0], &v);
    CHECK(dm_haptics_actual(0, 0).amplitude_low == 0, "a value before routing is not retained");
    dm_haptics_route(0, 1); dm_haptics_route(1, 1);
    h_hid_SendVib(&h[0], &v);
    CHECK(!memcmp(&vibration[0].motor[0], &v, sizeof v), "cached startup handles reach an output routed later");
    CHECK(h_hid_VibPermit() && h_hid_VibHandles(h, 2, &id, STYLE_FULLKEY) == 2, "two vibration motors available");
    CHECK(h[0] == 3 && h[1] == 0x10003, "SDK vibration handle bytes: style 3, npad 0, motors 0 and 1");
    CHECK(h_hid_VibHandles(hh, 2, &id, STYLE_HANDHELD) == 2 && hh[0] == 4 && !h_hid_VibMounted(&hh[0]),
          "handles use the requested style even when the connected style differs");
    CHECK(h_hid_VibHandles(h, 1, &id, STYLE_FULLKEY) == 1, "handle count respects caller capacity");
    h_hid_SendVib(&h[0], &v); h_hid_VibActual(&got, &h[0]);
    CHECK(!memcmp(&got, &v, sizeof v) && vibration[1].motor[0].amplitude_low == 0, "game value is retained for the addressed player only");
    h_hid_VibInfo(info, &h[1]); CHECK(info[0] == 1 && info[1] == 2, "right motor is a right LRA");
    CHECK(h_hid_VibMounted(&h[0]) && h_hid_VibMounted(&h[1]), "both motors of a routed controller are mounted");
    CHECK(h_hid_VibMountedOunce(&h[0]) && h_hid_VibMountedOunce(&h[1]) && !h_hid_VibMountedOunce(NULL), "the Switch 2's form answers the same");
    uint32_t invalid[] = {0, 0x20003, 0x1000003, 0x203};
    int mounted = 0;
    for (unsigned i = 0; i < sizeof invalid / sizeof *invalid; i++) mounted |= h_hid_VibMounted(&invalid[i]);
    CHECK(!mounted && !h_hid_VibMounted(NULL), "invalid style, motor, reserved byte, disconnected player and no handle are not mounted");
    vibration_calls = 0;
    for (unsigned i = 0; i < sizeof invalid / sizeof *invalid; i++) h_hid_SendVib(&invalid[i], &v);
    CHECK(!vibration_calls, "invalid style, motor, reserved byte and disconnected player are ignored");
    dm_vibration pair[] = {{0.1, 160, 0, 320}, {0.6, 160, 0, 320}};
    h_hid_SendVibs(h, pair, 2);
    CHECK(vibration_calls == 1 && vibration[0].motor[0].amplitude_low == 0.1f && vibration[0].motor[1].amplitude_low == 0.6f, "HID batch publishes one complete pair");
    h_hid_InitVib(&h[0]);
    CHECK(dm_haptics_actual(0, 0).amplitude_low == 0 && dm_haptics_actual(0, 1).amplitude_low == 0.6f, "initializing one motor leaves its partner intact");
    ids((uint32_t[]){0, NPAD_HANDHELD}, 2);
    h_hid_SendVib(&h[0], &v);
    CHECK(dm_haptics_actual(1, 0).amplitude_low == 0.25f, "one-player rumble reaches controllers whose input is merged into player 1");
    dm_haptics_route(0, 0);
    CHECK(h_hid_VibHandles(h, 2, &id, STYLE_FULLKEY) == 2, "merged controller supplies rumble when player 1 has no physical output");
    g_mode = 0; id = NPAD_HANDHELD;
    CHECK(h_hid_VibHandles(h, 2, &id, STYLE_HANDHELD) == 2 && h[0] == 0x2004 && h[1] == 0x12004, "handheld SDK vibration handles");
    { int m; CHECK(!vib_targets(3, &m), "old docked handle is not valid in handheld mode"); }
    CHECK(!h_hid_VibMounted(&(uint32_t){3}) && h_hid_VibMounted(&h[0]), "mounted follows the connected controller's style");
    dm_haptics_route(1, 0);
    CHECK(h_hid_VibPermit(), "disconnecting controllers does not change the system's vibration setting");
    dm_haptics_init(vibration_sink, 0); dm_haptics_route(0, 1);
    CHECK(!h_hid_VibPermit() && h_hid_VibHandles(h, 2, &id, STYLE_HANDHELD) == 2, "rumble disabled: not permitted, but the handles exist, as on a Switch");
    h_hid_VibInfo(info, &h[1]);
    CHECK(h_hid_VibMounted(&h[1]) && h_hid_VibMountedOunce(&h[1]) && info[0] == 1 && info[1] == 2, "rumble off does not remove a channel or its actuator info");
    h_hid_SendVib(&h[0], &v);
    CHECK(dm_haptics_actual(0, 0).amplitude_low == 0, "rumble off still drops values for a routed channel");
    dm_haptics_set_enabled(1);
    CHECK(h_hid_VibPermit(), "rumble turned on while the game runs: the handles it took work");

    // JoyDual handles (type 5) reach both motors of a whole controller (FullKey docked or Handheld),
    // including merged controllers and controllers that connect after handles were cached at boot.
    uint32_t jd[2] = {0}, jdh[2] = {0}, jd2[2] = {0};
    g_mode = 1; ids((uint32_t[]){0, 1, 2, NPAD_HANDHELD}, 4); dm_pad_players(1);
    dm_haptics_init(vibration_sink, 1); dm_haptics_route(0, 1);
    CHECK(h_hid_VibHandles(jd, 2, &(uint32_t){0}, STYLE_JOYDUAL) == 2 && jd[0] == 5 && jd[1] == 0x10005,
          "JoyDual handles on player 1 FullKey pad");
    CHECK(h_hid_VibMounted(&jd[0]) && h_hid_VibMounted(&jd[1]) && h_hid_VibMountedOunce(&jd[0]),
          "JoyDual handles are mounted on a docked FullKey controller");
    CHECK(!h_hid_VibMounted(&(uint32_t){6}) && !h_hid_VibMounted(&(uint32_t){0x10007}),
          "single Joy-Con handles are not mounted on a FullKey controller");
    h_hid_SendVibs(jd, pair, 2);
    CHECK(vibration[0].motor[0].amplitude_low == 0.1f && vibration[0].motor[1].amplitude_low == 0.6f,
          "JoyDual handles drive left and right motors of a FullKey controller");
    CHECK(h_hid_VibHandles(jd2, 2, &(uint32_t){2}, STYLE_JOYDUAL) == 2 && !h_hid_VibMounted(&jd2[0]),
          "cached JoyDual handles on a disconnected slot start unmounted");
    vibration_calls = 0; h_hid_SendVibs(jd2, pair, 2);
    CHECK(!vibration_calls, "disconnected JoyDual handles drive no output");
    dm_pad_players(5); dm_haptics_route(2, 1);
    CHECK(h_hid_VibMounted(&jd2[0]) && h_hid_VibMounted(&jd2[1]), "JoyDual handles mount once player 3 joins as FullKey");
    h_hid_SendVibs(jd2, pair, 2);
    CHECK(dm_haptics_actual(2, 0).amplitude_low == 0.1f && dm_haptics_actual(2, 1).amplitude_low == 0.6f,
          "cached JoyDual handles drive player 3 once connected");
    dm_pad_players(1); dm_haptics_route(2, 0);
    CHECK(h_hid_VibHandles(jdh, 2, &(uint32_t){NPAD_HANDHELD}, STYLE_JOYDUAL) == 2 && jdh[0] == 0x2005 && jdh[1] == 0x12005 && !h_hid_VibMounted(&jdh[0]),
          "handheld JoyDual handles stay unmounted while docked");
    g_mode = 0;
    CHECK(h_hid_VibMounted(&jdh[0]) && h_hid_VibMounted(&jdh[1]) && !h_hid_VibMounted(&jd[0]),
          "handheld mode mounts handheld JoyDual handles and unmounts docked ones");
    dm_vibration hh_pair[] = {{0.3f, 160, 0, 320}, {0.8f, 160, 0, 320}};
    vibration_calls = 0; h_hid_SendVibs(jdh, hh_pair, 2);
    CHECK(vibration_calls == 1 && vibration[0].motor[0].amplitude_low == 0.3f && vibration[0].motor[1].amplitude_low == 0.8f,
          "handheld JoyDual handles drive left and right motors in handheld mode");
    g_mode = 1;
}

static void t_joycon_vibration_lifetime(void) {
    g_mode = 1; ids((uint32_t[]){0, 1}, 2); dm_pad_players(1);
    h_hid_SetStyles(STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT);
    dm_joy_attach(0, 3); h_hid_JoyDual(&(uint32_t){0}); dm_haptics_route(0, 1);
    uint32_t dual[2] = {0}, left = 0, right = 0;
    dm_vibration values[] = {{0.2f, 160, 0, 320}, {0.7f, 160, 0, 320}};
    CHECK(h_hid_VibHandles(dual, 2, &(uint32_t){0}, STYLE_JOYDUAL) == 2, "rumbling pair: one handle per physical motor");
    h_hid_SendVibs(dual, values, 2);
    h_hid_JoySingle(&(uint32_t){0});
    CHECK(h_hid_VibHandles(&left, 1, &(uint32_t){0}, STYLE_JOYLEFT) == 1 &&
          h_hid_VibHandles(&right, 1, &(uint32_t){1}, STYLE_JOYRIGHT) == 1, "split while rumbling: a handle on each npad");
    CHECK(dm_haptics_actual(0, 0).amplitude_low == 0.2f && dm_haptics_actual(0, 1).amplitude_low == 0.7f,
          "assignment changes keep the physical motors' persistent state");
    h_hid_SendVib(&left, &(dm_vibration){0.4f, 160, 0, 320});
    CHECK(vibration[0].motor[0].amplitude_low == 0.4f && vibration[0].motor[1].amplitude_low == 0.7f,
          "left npad updates motor 0 without changing the right npad's motor");
    h_hid_SendVib(&right, &(dm_vibration){0.6f, 160, 0, 320});
    CHECK(vibration[0].motor[0].amplitude_low == 0.4f && vibration[0].motor[1].amplitude_low == 0.6f,
          "right npad updates motor 1 on the same physical pair");
    h_hid_JoyDual(&(uint32_t){0});
    vibration_calls = 0;
    h_hid_SendVib(&left, &values[0]); h_hid_SendVib(&right, &values[1]);
    CHECK(!vibration_calls && !h_hid_VibMounted(&left) && !h_hid_VibMounted(&right), "rejoin invalidates both single-npad handles");
    h_hid_SendVibs(dual, values, 2);
    CHECK(vibration_calls == 1 && vibration[0].motor[0].amplitude_low == 0.2f && vibration[0].motor[1].amplitude_low == 0.7f,
          "rejoined pair accepts its original dual handles, still one per motor");
    h_hid_JoySingleT(&(uint32_t){0}, 1);   // the right half stays on No1 this time
    CHECK(h_hid_VibHandles(&right, 1, &(uint32_t){0}, STYLE_JOYRIGHT) == 1 &&
          h_hid_VibHandles(&left, 1, &(uint32_t){1}, STYLE_JOYLEFT) == 1, "split keeping the right half: the npads swap");
    h_hid_SendVib(&left, &(dm_vibration){0.3f, 160, 0, 320});
    h_hid_SendVib(&right, &(dm_vibration){0.8f, 160, 0, 320});
    CHECK(vibration[0].motor[0].amplitude_low == 0.3f && vibration[0].motor[1].amplitude_low == 0.8f,
          "swapping logical npads does not swap the physical motors");
    h_hid_JoyDual(&(uint32_t){0}); dm_joy_attach(0, 0); dm_haptics_route(0, 0);
    h_hid_SetStyles(0xffffffffu);
}

static void *vibration_sender(void *arg) {
    (void)arg;
    const uint32_t handles[] = {3, 0};
    const dm_vibration values[] = {{0.25, 160, 0, 320}, {0.8, 160, 0, 320}};
    for (int i = 0; i < 1000; i++) h_hid_SendVibs(handles, values, 2);
    return NULL;
}
static void *vibration_query(void *arg) {
    (void)arg;
    uint32_t h = 3, info[2];
    for (int i = 0; i < 1000; i++) {
        dm_haptics_set_enabled(i & 1);
        h_hid_VibPermit();
        h_hid_VibInfo(info, &h);
        h_hid_VibMounted(&h);
        h_hid_VibMountedOunce(&h);
    }
    return NULL;
}
static void t_rumble_log(void) {
    g_mode = 1; ids((uint32_t[]){0}, 1); dm_pad_players(1);
    dm_haptics_init(vibration_sink, 1); dm_haptics_route(0, 1);
    FILE *capture = tmpfile(); int saved = dup(STDERR_FILENO);
    CHECK(capture && saved >= 0, "capture rumble diagnostics");
    if (!capture || saved < 0) {
        if (capture) fclose(capture);
        if (saved >= 0) close(saved);
        unsetenv("DM_RUMBLE_LOG"); return;
    }
    fflush(stderr); int redirected = dup2(fileno(capture), STDERR_FILENO);
    CHECK(redirected >= 0, "redirect rumble diagnostics");
    if (redirected >= 0) {
        // Start a reporting interval, then send a batch with one routed and one invalid handle.
        rumble_second++;
        h_hid_SendVib(&(uint32_t){3}, &(dm_vibration){0, 160, 0, 320});
        rumble_second++;
        vibration_sender(NULL);
        rumble_second++;
        h_hid_SendVib(&(uint32_t){3}, &(dm_vibration){0, 160, 0, 320});
        fflush(stderr); dup2(saved, STDERR_FILENO);
        rewind(capture); char log[1024]; size_t n = fread(log, 1, sizeof log - 1, capture); log[n] = 0;
        CHECK(strstr(log, "2 values sent, 1 with no output, peak amplitude 0.80") != NULL,
              "a mixed batch counts unroutable values individually");
        CHECK(strstr(log, "1999 values sent, 999 with no output, peak amplitude 0.80") != NULL,
              "diagnostic totals reset once per second and retain the interval peak");
    }
    close(saved); fclose(capture);
    // Game threads may send and query independently while the rumble setting changes; TSan checks all diagnostic state.
    pthread_t threads[8]; int started = 0;
    for (int i = 0; i < 8; i++) {
        int rc = pthread_create(&threads[started], NULL, i < 4 ? vibration_sender : vibration_query, NULL);
        CHECK(!rc, "start concurrent vibration sender or query"); if (!rc) started++;
    }
    for (int i = 0; i < started; i++) pthread_join(threads[i], NULL);
    unsetenv("DM_RUMBLE_LOG");
}

// Run the actual scripted publisher without waiting: the controller updates during its hold, after which the game reads twice (the first read consumes the press latch).
static void t_script_hold(void) {
    dm_pad_set(DM_BTN_B, 120, 0, 0, 0);
    CHECK(buttons_of(0, STYLE_FULLKEY) == (DM_BTN_A | DM_BTN_B | DM_BTN_X), "script, controller and keyboard buttons are combined");
    CHECK(buttons_of(0, STYLE_FULLKEY) == (DM_BTN_A | DM_BTN_B | DM_BTN_X), "a scripted hold survives controller updates after the press latch is consumed");
    CHECK(lx_of(0) == -0x7000, "the scripted stick wins over controller drift");
    CHECK(atomic_load(&g_shake_on), "controller updates do not stop a scripted shake");
}
static void t_script(void) {
    g_mode = 1; dm_pad_players(1);
    dm_pad_set(0, 0, 0, 0, 0); buttons_of(0, STYLE_FULLKEY);
    dm_input_set(DM_BTN_X, 0, 0, 0, 0);
    static key_step one[1]; g_steps = one; g_cap_steps = 0;
    g_nsteps = 1; g_steps[0] = (key_step){.btn = DM_BTN_A | DM_BTN_SHAKE, .lx = -0x7000, .hold = 0.15};
    script_hold = t_script_hold; keys_main(NULL); script_hold = NULL;
    CHECK(buttons_of(0, STYLE_FULLKEY) == (DM_BTN_B | DM_BTN_X), "script release preserves the controller and keyboard buttons");
    CHECK(lx_of(0) == 120, "script release preserves the controller stick");
    CHECK(!atomic_load(&g_shake_on), "script release ends its shake hold");
    dm_input_set(0, 0, 0, 0, 0); dm_pad_set(0, 0, 0, 0, 0); buttons_of(0, STYLE_FULLKEY);
    g_steps[0] = (key_step){.btn = DM_BTN_Y}; keys_main(NULL);
    CHECK(buttons_of(0, STYLE_FULLKEY) == DM_BTN_Y, "a short scripted press is latched until the game reads");
    CHECK(buttons_of(0, STYLE_FULLKEY) == 0, "the short scripted press is read once");
    g_mode = 0; dm_pad_players(3);
    script_set(DM_BTN_A, 100, -200, 300, -400);
    CHECK(buttons_of(1, STYLE_FULLKEY) == 0, "player 2 does not receive or consume scripted presses");
    NpadState s; fill(&s, NPAD_HANDHELD, STYLE_HANDHELD);
    CHECK(s.buttons == DM_BTN_A && s.lx == 100 && s.ly == -200 && s.rx == 300 && s.ry == -400, "scripted buttons and all four axes reach player 1 in handheld mode");
    script_set(0, DM_STICK_MAX, DM_STICK_MAX, -DM_STICK_MAX, 20000);   // a Mac controller's diagonal: each axis at full tilt on its own
    fill(&s, NPAD_HANDHELD, STYLE_HANDHELD);
    CHECK(hypot(s.lx, s.ly) <= DM_STICK_MAX + 1 && hypot(s.rx, s.ry) <= DM_STICK_MAX + 1, "a diagonal past full tilt is held inside the stick's circle");
    CHECK(s.lx == s.ly && s.lx > 23000 && s.rx < 0 && s.ry > 0 && abs(s.rx * 20000 + s.ry * DM_STICK_MAX) < DM_STICK_MAX, "the held diagonal keeps its direction and reaches the circle");
    script_set(0, 0, 0, 0, 0); buttons_of(NPAD_HANDHELD, STYLE_HANDHELD);
    g_mode = 1; dm_pad_players(1);
    g_nsteps = 0; g_steps = NULL;
}

// DM_REC (GitHub issue #313): player 1's physical input written as DM_KEYS steps, read back by the DM_KEYS parser and played on the scripted path at the game's reads (keys_sync);
// the game's view of every frame (buttons with their press latch, the shake, sticks, the touchscreen) is the same in the recording and the replay, sticks exactly and the touch
// to the recorder's touch steps, also for input that arrived after a frame's read
typedef struct { uint64_t btn; int32_t q[4]; int touch; int32_t tx, ty; } frame_view;
enum { REC_FRAMES = 64, REC_END = 62 };
static frame_view rec_live[REC_FRAMES], rec_replay[REC_FRAMES];
static frame_view game_reads(void) {   // what the game reads in this frame (and consumes: the press latches, a new touch)
    NpadState s; fill(&s, 0, STYLE_FULLKEY);
    frame_view v = {(s.buttons & 0xffff) | ((atomic_load(&g_btn) | atomic_load(&g_sc_btn[0]) | atomic_load(&g_pad_btn[0])) & DM_BTN_SHAKE)};
    v.q[0] = s.lx; v.q[1] = s.ly; v.q[2] = s.rx; v.q[3] = s.ry;
    if ((v.touch = touch_down || touch_new)) { v.tx = (int32_t)lrintf(touch_x * 1000); v.ty = (int32_t)lrintf(touch_y * 1000); }
    touch_new = 0;
    return v;
}
static void live_to(uint64_t f) { while (test_frame < f) { rec_live[test_frame] = game_reads(); test_frame++; } }   // the game reads, then the next frame is presented
static void replay_frame(void) { if (test_frame < REC_FRAMES) rec_replay[test_frame] = game_reads(); test_frame++; }   // keys_main waits: a frame goes by
static void replay_late(void) { replay_frame(); replay_frame(); }   // keys_main waits and wakes late: two frames go by
static _Atomic int mp_at_hold, mp_overlap_ok;
static void mp_hold_sync(void) {
    atomic_fetch_add(&mp_at_hold, 1);
    while (atomic_load(&mp_at_hold) < 2) sched_yield();
    if ((atomic_load(&g_sc_btn[0]) & DM_BTN_A) && (atomic_load(&g_sc_btn[1]) & DM_BTN_B)) atomic_store(&mp_overlap_ok, 1);
    atomic_fetch_add(&mp_at_hold, 1);
    while (atomic_load(&mp_at_hold) < 4) sched_yield();
}
static void t_rec(void) {
    g_mode = 1; dm_pad_players(1);
    dm_input_set(0, 0, 0, 0, 0); dm_pad_set(0, 0, 0, 0, 0); script_set(0, 0, 0, 0, 0); game_reads();
    char path[512]; snprintf(path, sizeof path, "%s/t_hid_rec.keys", getenv("TMPDIR") ? getenv("TMPDIR") : "/tmp");
    test_frame = 0;
    CHECK(rec_open(path), "DM_REC opens its file");
    live_to(10); dm_input_set(DM_BTN_A, 0, 0, 0, 0);                         // the keyboard's A
    live_to(12); dm_pad_set(0, 16384, -8192, 0, 0);                          // the controller's left stick half right, a quarter down
    live_to(13); dm_pad_set(0, 16400, -8200, 0, 0);                          // a small move: a new step, the game read the new value
    live_to(15); dm_input_set(0, 0, 0, 0, 0);
    live_to(20); dm_pad_set(0, 0, 0, 0, 0);
    live_to(22); dm_input_set(DM_BTN_B, 0, 0, 0, 0); dm_input_set(0, 0, 0, 0, 0);   // B tapped between two reads: the latch hands it to frame 22's read, recorded there
                 dm_pad_set(0, 0, 0, DM_STICK_MAX, 0); dm_pad_set(0, 0, 0, 0, 0);    // a stick flicked between two reads: the game cannot see it, not recorded
    live_to(30); dm_touch_set(&(dm_touch){0, .25f, .75f}, 1);                 // the mouse on the touchscreen, dragged, lifted
    live_to(31); dm_touch_set(&(dm_touch){0, .3f, .75f}, 1);
    live_to(32); dm_touch_set(&(dm_touch){0, .302f, .75f}, 1);               // moved within a step
    live_to(33); dm_touch_set(NULL, 0);
    live_to(35); dm_pad_set(0, 40, -3, 0, 0);                                // a deflection far below a hundredth of full tilt: recorded and replayed as it is
    live_to(37); dm_pad_set(0, 0, 0, 0, 0);
    live_to(40); dm_input_set(DM_BTN_ZR | DM_BTN_SHAKE, 0, 0, 0, 0);
    live_to(41); script_set(DM_BTN_X, 0, 0, 0, 0); dm_touch_script(&(dm_touch){0, .5f, .5f}, 1);   // scripted input (DM_KEYS, DM_CTL) is never recorded
                 game_reads(); script_set(0, 0, 0, 0, 0); dm_touch_script(NULL, 0);
    live_to(45); dm_input_set(0, 0, 0, 0, 0);
    live_to(50); rec_live[50] = game_reads(); dm_input_set(DM_BTN_X, 0, 0, 0, 0); test_frame = 51;   // X arrives after frame 50's read: the game sees it from frame 51, stamped there
    live_to(55); dm_input_set(0, 0, 0, 0, 0);
    live_to(60); dm_input_set(DM_BTN_Y, 0, 0, 0, 0);                         // still held at exit: ends at the exit's frame
    live_to(REC_END); dm_rec_finish();
    atomic_store(&g_rec_on, 0); atomic_store(&dm_touch_observer, NULL); fclose(g_rec_file); g_rec_file = NULL;
    dm_input_set(0, 0, 0, 0, 0); game_reads();

    char text[1024] = {0}; FILE *f = fopen(path, "r"); size_t n = f ? fread(text, 1, sizeof text - 1, f) : 0; if (f) fclose(f); text[n] = 0; unlink(path);
    const char *want = "f10:A~f2,\nf12:A+L0.500015/-0.250008~f1,\nf13:A+L0.500504/-0.250252~f2,\nf15:L0.500504/-0.250252~f5,\nf22:B~f1,\nf30:T0.250x0.750~f1,\nf31:T0.300x0.750~f2,\nf35:L0.001221/-0.000092~f2,\nf40:ZR+Shake~f5,\nf51:X~f4,\nf60:Y~f2,\n";
    CHECK(!strcmp(text, want), "DM_REC writes the expected DM_KEYS steps");
    if (strcmp(text, want)) fprintf(stderr, "recorded:\n%s", text);

    keys_parse(text);
    CHECK(g_nsteps == 11, "the DM_KEYS parser reads every recorded step");
    if (g_nsteps == 11) {
        CHECK(g_steps[1].frame && g_steps[1].at == 12 && g_steps[1].fhold && g_steps[1].hold == 1 && g_steps[1].btn == DM_BTN_A && g_steps[1].lx == 16384 && g_steps[1].ly == -8192,
              "a recorded step reads back as its frame, frame hold, buttons and stick");
        CHECK(g_steps[2].lx == 16400 && g_steps[2].ly == -8200, "a small stick move reads back to the same axis values");
        CHECK(g_steps[5].tap && g_steps[5].tx == .25f && g_steps[5].ty == .75f && g_steps[8].btn == (DM_BTN_ZR | DM_BTN_SHAKE), "touches and the shake read back");
        CHECK(g_steps[7].lx == 40 && g_steps[7].ly == -3, "a deflection far below a hundredth of full tilt reads back exactly");
    }
    CHECK(keys_framed(), "a recording is all frame steps held in frames: it is played at the game's reads");
    {   // every axis value, written as the recorder writes it, reads back as the same value (the left stick's x and y, the right stick's y)
        int wrong = 0, first = 0; char keys[160], line[200];
        for (int32_t v = -DM_STICK_MAX; v <= DM_STICK_MAX; v++) {
            if (!v) continue;
            rec_state rs = {0}; rs.q[0] = v; rs.q[1] = -v; rs.q[3] = v; rec_keys(&rs, keys, sizeof keys);
            snprintf(line, sizeof line, "f1:%s~f1,", keys); g_nsteps = 0; keys_parse(line);
            if (g_nsteps != 1 || g_steps[0].lx != v || g_steps[0].ly != -v || g_steps[0].rx || g_steps[0].ry != v) { if (!wrong++) first = v; }
        }
        CHECK(!wrong, "every stick value the recorder writes reads back exactly");
        if (wrong) fprintf(stderr, "%d stick values read back differently, the first %d\n", wrong, first);
        g_nsteps = 0; keys_parse(text);
    }
    touch_downs = 0; keys_sync_reset(); atomic_store(&g_sync_on, 1);
    for (test_frame = 0; test_frame <= REC_END; test_frame++) rec_replay[test_frame] = game_reads();
    CHECK(touch_downs == 1, "a recorded drag replays as one finger that moves, not as taps");
    CHECK(rec_replay[REC_END - 1].btn == DM_BTN_Y && !rec_replay[REC_END].btn && !atomic_load(&g_sync_on), "the replay ends at the frame the recording ended");
    int bad = -1;
    for (int i = 0; i < REC_END && bad < 0; i++) {
        const frame_view *a = &rec_live[i], *b = &rec_replay[i]; int same = a->btn == b->btn && a->touch == b->touch;
        for (int k = 0; k < 4; k++) same &= a->q[k] == b->q[k];
        if (a->touch) same &= abs(a->tx - b->tx) < REC_TOUCH_STEP && abs(a->ty - b->ty) < REC_TOUCH_STEP;
        if (!same) bad = i;
    }
    CHECK(bad < 0, "the replay gives the game the recorded input in every frame");
    if (bad >= 0) fprintf(stderr, "frame %d: recorded %#llx L%d/%d touch %d, replayed %#llx L%d/%d touch %d\n", bad, (unsigned long long)rec_live[bad].btn, rec_live[bad].q[0], rec_live[bad].q[1],
                          rec_live[bad].touch, (unsigned long long)rec_replay[bad].btn, rec_replay[bad].q[0], rec_replay[bad].q[1], rec_replay[bad].touch);
    CHECK(rec_live[22].btn == DM_BTN_B && rec_replay[22].btn == DM_BTN_B && !rec_replay[23].btn, "a tap between two reads reaches the game once, live and replayed");
    CHECK(!rec_live[50].btn && !rec_replay[50].btn && rec_replay[51].btn == DM_BTN_X, "input that came after a frame's read reaches the replay's next frame, as it did live");
    CHECK(!atomic_load(&g_sc_btn[0]) && !touch_down, "the replay releases everything at its end");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0;
    // With the step limit raised for long recordings the steps are ordered by a merge sort: repeated groups still interleave, and steps at one time keep their listed order
    keys_parse("290:A*3/3,291:Left*3/3 291.5:B*3/3\n300:X,300:Y");
    static const uint64_t order[11] = {DM_BTN_A, DM_BTN_LEFT, DM_BTN_B, DM_BTN_A, DM_BTN_LEFT, DM_BTN_B, DM_BTN_A, DM_BTN_LEFT, DM_BTN_B, DM_BTN_X, DM_BTN_Y};
    int ordered = g_nsteps == 11; for (int i = 0; ordered && i < 11; i++) ordered = g_steps[i].btn == order[i];
    CHECK(ordered, "repeats interleave in time order and equal times keep their listed order; spaces and newlines separate steps");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0;
    // A recording of the earlier format (stamped when input arrived: a press within one frame as ~f0) still plays at the reads: the press latch hands it to its frame's read
    keys_parse("f5:B~f0,\nf6:A~f1,\n");
    keys_sync_reset(); atomic_store(&g_sync_on, 1); memset(rec_replay, 0, sizeof rec_replay);
    for (test_frame = 0; test_frame < 9; test_frame++) rec_replay[test_frame] = game_reads();
    CHECK(rec_replay[5].btn == DM_BTN_B && rec_replay[6].btn == DM_BTN_A && !rec_replay[4].btn && !rec_replay[7].btn, "a hold of 0 frames reaches its frame's read once");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0;
    // A list with a step in seconds is played by keys_main. A replay that runs late: two frames go by each time keys_main waits, so the first tap is pressed a frame late and the second is already due when the first is let go. A gap
    // in the list is a release the game must read, so the second tap is a press of its own (it used to follow without a release, and the game saw one long press)
    keys_parse("f11:A~f2,\nf14:A~f2,\n");
    memset(rec_replay, 0, sizeof rec_replay); test_frame = 0; script_hold = replay_late; keys_main(NULL); script_hold = NULL; replay_frame();   // the game reads the last frame
    int presses = 0; for (int i = 1; i < REC_FRAMES; i++) presses += (rec_replay[i].btn & DM_BTN_A) && !(rec_replay[i - 1].btn & DM_BTN_A);
    CHECK(presses == 2, "a late replay keeps the release between two taps: the game reads two presses");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0;
    // DM_KEYS=@<file>: a recording too long for the environment is read from its file as it is
    FILE *kf = fopen(path, "w"); CHECK(kf != NULL, "the steps file is written");
    if (kf) { for (int i = 0; i < 50000; i++) fprintf(kf, "f%d:A+L0.50/-0.25~f1,\n", 2 * i); fclose(kf); }
    char *kt = keys_file(path); CHECK(kt && strlen(kt) > 1000000, "keys_file reads a recording of more than 1 MiB whole");
    if (kt) keys_parse(kt); free(kt); unlink(path);
    CHECK(g_nsteps == 50000 && g_steps[49999].at == 99998, "all 50,000 steps of the file are parsed");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0;
    CHECK(!keys_file(path), "a missing steps file reads as none");

    // Multi-player DM_REC + DM_KEYS: P1 (unprefixed) and P2 (p2: prefix) recorded simultaneously and replayed independently
    g_mode = 1; ids((const uint32_t[]){0, 1, 2, NPAD_HANDHELD}, 4);
    atomic_store(&g_script_players, 0); dm_pad_players(0x3);   // P1 (keyboard) + P2 (controller)
    dm_input_set(0, 0, 0, 0, 0); dm_pad_set_player(0, 0, 0, 0, 0, 0); dm_pad_set_player(1, 0, 0, 0, 0, 0);
    script_set_player(0, 0, 0, 0, 0, 0); script_set_player(1, 0, 0, 0, 0, 0);
    buttons_of(0, STYLE_FULLKEY); buttons_of(1, STYLE_FULLKEY);
    test_frame = 0;
    CHECK(rec_open(path), "DM_REC opens its file for 2P recording");
    frame_view live_p1[32] = {0}, live_p2[32] = {0}, rep_p1[32] = {0}, rep_p2[32] = {0};
    for (uint64_t f = 0; f < 30; f++) {
        test_frame = f;
        if (f == 5)  dm_input_set(DM_BTN_A, 0, 0, 0, 0);                          // P1 holds A (frames 5..15)
        if (f == 7)  dm_pad_set_player(1, DM_BTN_B, 16384, -8192, 0, 0);          // P2 presses B + stick while P1 is still holding A (frames 7..10)
        if (f == 10) dm_pad_set_player(1, 0, 0, 0, 0, 0);                         // P2 releases while P1 keeps holding A
        if (f == 12) dm_pad_set_player(1, DM_BTN_X, 0, 0, 0, 0);                  // P2 presses X (frames 12..14)
        if (f == 14) dm_pad_set_player(1, 0, 0, 0, 0, 0);
        if (f == 15) dm_input_set(0, 0, 0, 0, 0);                                 // P1 releases A
        if (f == 18) script_set_player(1, DM_BTN_Y, 0, 0, 0, 0);                  // scripted P2 input must never be recorded
        if (f == 19) script_set_player(1, 0, 0, 0, 0, 0);
        if (f == 20) dm_pad_set_player(1, DM_BTN_ZR, 0, 0, 0, 0);                 // P2 still held at exit (frames 20..30)
        NpadState s1, s2; fill(&s1, 0, STYLE_FULLKEY); fill(&s2, 1, STYLE_FULLKEY);
        live_p1[f] = (frame_view){s1.buttons & 0xffff, {s1.lx, s1.ly, s1.rx, s1.ry}};
        live_p2[f] = (frame_view){s2.buttons & 0xffff, {s2.lx, s2.ly, s2.rx, s2.ry}};
    }
    test_frame = 30; dm_rec_finish();
    atomic_store(&g_rec_on, 0); atomic_store(&dm_touch_observer, NULL); fclose(g_rec_file); g_rec_file = NULL;
    dm_input_set(0, 0, 0, 0, 0); dm_pad_set_player(1, 0, 0, 0, 0, 0);
    buttons_of(0, STYLE_FULLKEY); buttons_of(1, STYLE_FULLKEY);

    // Replay with 0 physical controllers (dm_pad_players(1)): keys_connect_players() auto-connects P2
    atomic_store(&g_script_players, 0); dm_pad_players(0x1);
    CHECK(h_hid_GetStyle(&(uint32_t){1}) == 0, "before DM_KEYS connects scripted players, P2 is disconnected");
    char *t2 = keys_file(path); CHECK(t2 != NULL, "2P recording file read via keys_file (@<file> path)");
    if (t2) {
        CHECK(strstr(t2, "f5:A~f10,") != NULL, "2P recording writes P1 without prefix");
        CHECK(strstr(t2, "p2:f7:B+L0.500015/-0.250008~f3,") != NULL, "2P recording writes P2 with p2: prefix and exact stick");
        CHECK(strstr(t2, "p2:f12:X~f2,") != NULL && strstr(t2, "p2:f20:ZR~f10,") != NULL, "2P recording writes P2 subsequent and exit-closed steps");
        CHECK(strstr(t2, "Y") == NULL, "2P scripted input is never recorded");
        keys_parse(t2); free(t2);
    }
    unlink(path);
    CHECK(h_hid_GetStyle(&(uint32_t){1}) == 0, "keys_parse alone does not mutate connected players");
    keys_connect_players();
    CHECK(h_hid_GetStyle(&(uint32_t){1}) == STYLE_FULLKEY, "DM_KEYS with p2: steps auto-connects P2 even with 0 physical controllers");
    CHECK(g_nsteps == 4 && keys_framed(), "all 4 P1+P2 steps parsed as frame steps");
    keys_sync_reset(); atomic_store(&g_sync_on, 1);
    for (uint64_t f = 0; f <= 30; f++) {
        test_frame = f;
        NpadState s1, s2; fill(&s1, 0, STYLE_FULLKEY); fill(&s2, 1, STYLE_FULLKEY);
        rep_p1[f] = (frame_view){s1.buttons & 0xffff, {s1.lx, s1.ly, s1.rx, s1.ry}};
        rep_p2[f] = (frame_view){s2.buttons & 0xffff, {s2.lx, s2.ly, s2.rx, s2.ry}};
    }
    int p12_ok = 1;
    for (int f = 0; f < 30; f++) {
        if (f == 18) continue;   // frame 18 had scripted Y during live run (not recorded)
        if (live_p1[f].btn != rep_p1[f].btn || live_p2[f].btn != rep_p2[f].btn) p12_ok = 0;
        for (int k = 0; k < 4; k++) if (live_p1[f].q[k] != rep_p1[f].q[k] || live_p2[f].q[k] != rep_p2[f].q[k]) p12_ok = 0;
    }
    CHECK(p12_ok && !rep_p1[30].btn && !rep_p2[30].btn && !atomic_load(&g_sync_on), "2P replay matches P1 and P2 every frame including overlapping holds and releases at end");
    CHECK(!atomic_load(&g_sc_btn[0]) && !atomic_load(&g_sc_btn[1]), "both players' scripted state cleared at end");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0;

    // Uppercase P1:/P2: prefixes work and out-of-range p0:/p9: prefixes are rejected
    keys_parse("P1:f2:A~f1,P2:f2:B~f1,p0:f3:X~f1,p9:f4:Y~f1");
    CHECK(g_nsteps == 2 && g_steps[0].player == 0 && g_steps[0].btn == DM_BTN_A && g_steps[1].player == 1 && g_steps[1].btn == DM_BTN_B && g_keys_players == 0x3,
          "uppercase P1:/P2: prefixes parse cleanly and out-of-range player prefixes are rejected");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0;

    // Timed / mixed multi-player playback (keys_player_main): consecutive P1 frame steps hand over across an interleaved P2 step, and concurrent P1+P2 timed holds overlap
    keys_parse("f10:A~f2,p2:f11:B~f2,f12:X~f2");
    memset(rec_replay, 0, sizeof rec_replay); test_frame = 0; script_hold = replay_frame; keys_main(NULL); script_hold = NULL; replay_frame();
    CHECK(rec_replay[10].btn == DM_BTN_A && rec_replay[11].btn == DM_BTN_A && rec_replay[12].btn == DM_BTN_X && rec_replay[13].btn == DM_BTN_X && !rec_replay[14].btn,
          "keys_player_main hands over consecutive P1 frame steps across an interleaved P2 step without a false release");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0;

    keys_parse("0:A~0.5,p2:0:B~0.5");
    atomic_store(&mp_at_hold, 0); atomic_store(&mp_overlap_ok, 0);
    script_hold = mp_hold_sync;
    pthread_t th1, th2;
    int r1 = pthread_create(&th1, NULL, keys_player_main, (void *)0);
    int r2 = pthread_create(&th2, NULL, keys_player_main, (void *)1);
    CHECK(!r1 && !r2, "start concurrent P1 and P2 timed script threads");
    if (!r1) pthread_join(th1, NULL);
    if (!r2) pthread_join(th2, NULL);
    script_hold = NULL;
    CHECK(atomic_load(&mp_overlap_ok) && !atomic_load(&g_sc_btn[0]) && !atomic_load(&g_sc_btn[1]), "concurrent timed P1 and P2 holds overlap and release cleanly");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0;

    // Applet peek and hold cover player 2's scripted path too
    uint64_t pb = 0; int32_t pa[4] = {0};
    dm_input_peek(&pb, pa);   // drain any earlier peek latch
    script_set_player(1, DM_BTN_Y, 0, 12000, 0, 0);
    dm_input_peek(&pb, pa);
    CHECK((pb & DM_BTN_Y) && pa[1] == 12000, "dm_input_peek sees player 2's scripted buttons and stick");
    script_set_player(1, 0, 0, 0, 0, 0);
    dm_input_hold(1); dm_input_hold(0);
    CHECK(buttons_of(1, STYLE_FULLKEY) == 0, "dm_input_hold clears player 2's scripted press latch");
    atomic_store(&g_script_players, 0); dm_pad_players(0x1);
}

// Live controller motion (dm_motion_set): player 1's six-axis sensor reports the controller's tilt and rotation instead of lying flat, and goes back to flat when cleared
static _Atomic int motion_ready, motion_go;
static void *motion_sender(void *arg) {
    int p = (int)(intptr_t)arg;
    atomic_fetch_add(&motion_ready, 1);
    while (!atomic_load(&motion_go)) sched_yield();
    for (int i = 0; i < 100; i++) {
        dm_motion_set(p, (float[]){0, 0, -1}, (float[]){0, 0, 1});
        dm_motion_set_hid(p, (float[]){0, 0, -1}, (float[]){0, 0, 1}, motion_now);
        if (!p) dm_motion_set_switch(0, (float[]){0, 0, -1}, (float[]){0, 0, 0});
        dm_motion_clear(p);
        dm_motion_clear_hid(p);
    }
    return NULL;
}
static void t_motion_threads(void) {
    pthread_t threads[DM_PLAYERS];
    for (int p = 0; p < DM_PLAYERS; p++) CHECK(!pthread_create(&threads[p], NULL, motion_sender, (void *)(intptr_t)p), "start concurrent first motion sample");
    while (atomic_load(&motion_ready) != DM_PLAYERS) sched_yield();
    atomic_store(&motion_go, 1);
    for (int p = 0; p < DM_PLAYERS; p++) pthread_join(threads[p], NULL);
    g_phone_motion.last_ns = 0;   // the following test starts with no live source
}
static void t_motion_live(void) {
    g_mode = 1; dm_pad_players(1);
    atomic_store(&g_shake_t0, 0); atomic_store(&g_shake_end, 0);   // no shake: the clocks here stand at 1 s, so the cycle t_script's shake finishes would never end

    uint32_t h; uint32_t id = 0;
    CHECK(h_hid_SixHandles(&h, 1, &id, STYLE_FULLKEY) == 1, "one six-axis handle for player 1");
    SixAxisState st[2];
    CHECK(h_hid_SixStates(st, 2, &h) == 2 && st[0].acc[2] == -1 && st[0].acc[0] == 0, "no live motion: flat");
    float a[3] = {0.5f, 0, -0.8660254f}, w[3] = {0, 0, 3.14159265f};
    dm_motion_set(0, a, w);
    CHECK(h_hid_SixStates(st, 2, &h) == 2, "live: every entry");
    CHECK(fabsf(st[0].acc[0] - 0.5f) < 1e-4f && fabsf(st[1].acc[0] - 0.5f) < 1e-4f, "live: the controller's acceleration");
    CHECK(fabsf(st[0].gyro[2] - 0.5f) < 1e-4f, "live: rad/s to revolutions/s");
    CHECK(fabsf(-st[0].dir[2] - 0.5f) < 0.01f, "live: primed tilted with the measured gravity");
    CHECK(st[0].sampling == st[1].sampling + 1, "live: numbered by time");
    CHECK(!h_hid_SixRest(&h), "live and turning: not at rest");
    dm_motion_clear(0);
    CHECK(h_hid_SixStates(st, 1, &h) == 1 && st[0].acc[0] == 0 && st[0].acc[2] == -1, "cleared: flat again");
    CHECK(h_hid_SixRest(&h), "cleared: at rest");

    // Auto uses fresh controller data ahead of the phone, including when the phone publishes last.
    dm_motion_set(0, a, w);
    dm_motion_set_switch(0, (float[]){0, -1, 0}, (float[]){0, 0, 0});
    h_hid_SixStates(st, 1, &h);
    CHECK(fabsf(st[0].acc[0] - 0.5f) < 1e-4f, "auto: phone samples do not replace a fresh controller");
    dm_motion_clear(0);
    h_hid_SixStates(st, 1, &h);
    CHECK(st[0].acc[1] == -1 && fabsf(st[0].dir[5] - 1) < 1e-4f, "auto: disconnect falls back to the phone's own upright orientation");
    motion_now += MOTION_STALE_NS + 1;
    h_hid_SixStates(st, 1, &h);
    CHECK(st[0].acc[2] == -1 && st[0].acc[1] == 0, "stale phone data falls back to flat");

    dm_motion_set_switch(0, (float[]){0, -1, 0}, (float[]){0, 0, 0});
    dm_motion_set(0, a, w);
    g_phone_mode = 1;
    h_hid_SixStates(st, 1, &h);
    CHECK(st[0].acc[1] == -1, "forced phone: a controller publishing last cannot replace it");
    g_phone_mode = 0;
    h_hid_SixStates(st, 1, &h);
    CHECK(st[0].acc[0] == a[0], "phone off: controller remains live");
    dm_motion_clear(0);
    h_hid_SixStates(st, 1, &h);
    CHECK(st[0].acc[2] == -1 && st[0].acc[1] == 0, "phone off: a fresh phone cannot take over");

    // The same controller slot must drive buttons and motion when a game supports only one player.
    dm_pad_players(3); ids((uint32_t[]){0, NPAD_HANDHELD}, 2);
    dm_motion_set(1, a, w);
    h_hid_SixStates(st, 1, &h);
    CHECK(st[0].acc[0] == a[0] && !h_hid_SixRest(&h), "one-player game: player 2's controller also drives player 1's motion");
    ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3);
    h_hid_SixStates(st, 1, &h);
    CHECK(st[0].acc[2] == -1 && h_hid_SixRest(&h), "co-op: player 2's motion stays on its own sensor");
    dm_motion_clear(1); dm_pad_players(1); g_phone_mode = -1;
}
static void t_stick_motion(void) {
    g_mode = 1; dm_pad_players(3); ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3);
    hwm_clear(); guest_now = motion_now = 10000000000ull;
    uint32_t h = 3; SixAxisState sensor; NpadState pad;
    dm_pad_set(DM_BTN_A, 4000, 5000, DM_STICK_MAX, 0);
    fill(&pad, NPAD_NO1, STYLE_FULLKEY);
    CHECK(!dm_stick_motion_enabled() && pad.rx == DM_STICK_MAX, "stick motion: off by default");
    dm_stick_motion_set(1);
    fill(&pad, NPAD_NO1, STYLE_FULLKEY);
    CHECK(pad.rx == 0 && pad.ry == 0 && !(pad.buttons & (1u << 22)), "stick motion: right stick and its direction bits are consumed");
    CHECK(pad.lx == 4000 && pad.ly == 5000 && (pad.buttons & DM_BTN_A), "stick motion: other inputs still reach the game");
    h_hid_SixStates(&sensor, 1, &h);
    for (int i = 0; i < 40; i++) {
        guest_now = motion_now += 25000000ull;
        h_hid_SixStates(&sensor, 1, &h);
    }
    CHECK(sensor.acc[2] > .99f && sensor.dir[8] < -.99f && fabsf(sensor.gyro[1] - .5f) < .01f && !h_hid_SixRest(&h), "stick motion: full right can flip the sensor through 180 degrees");
    dm_pad_set(0, 0, 0, DM_STICK_MAX / 10, 0);
    guest_now = motion_now += 25000000ull;
    h_hid_SixStates(&sensor, 1, &h);
    CHECK(sensor.acc[2] > .99f && sensor.gyro[1] == 0 && h_hid_SixRest(&h), "stick motion: the dead zone holds the pose without turning");
    // Focus loss releases the physical controller to zero; the pose holds without drifting.
    dm_pad_set(0, 0, 0, 0, 0);
    guest_now = motion_now += 25000000ull;
    h_hid_SixStates(&sensor, 1, &h);
    CHECK(sensor.acc[2] > .99f && sensor.gyro[1] == 0 && h_hid_SixRest(&h), "stick motion: focus release holds the pose at rest");
    // Applet hold freezes turning even with a deflected stick; resuming after a long pause clamps dt to 50 ms.
    dm_pad_set(0, 0, 0, DM_STICK_MAX, 0);
    dm_input_hold(1);
    guest_now = motion_now += 25000000ull;
    h_hid_SixStates(&sensor, 1, &h);
    CHECK(sensor.acc[2] > .99f && sensor.gyro[1] == 0 && h_hid_SixRest(&h), "stick motion: applet hold freezes turning");
    dm_input_hold(0);
    guest_now = motion_now += 1000000000ull;
    h_hid_SixStates(&sensor, 1, &h);
    CHECK(sensor.acc[2] > .95f && sensor.acc[0] < -.1f && sensor.acc[0] > -.25f && !h_hid_SixRest(&h), "stick motion: resuming after a pause clamps dt");
    // Single-Joy-Con fallback folds the left stick into the right slot after right-stick motion consumes the physical right stick.
    h_hid_SetStyles(STYLE_JOYRIGHT);
    dm_pad_set(0, 12000, -8000, DM_STICK_MAX, 0);
    fill(&pad, NPAD_NO1, STYLE_JOYRIGHT);
    CHECK(pad.lx == 0 && pad.ly == 0 && pad.rx == 12000 && pad.ry == -8000, "stick motion: single Joy-Con keeps the folded left stick");
    h_hid_SetStyles(0xffffffffu);
    dm_pad_set_player(1, 0, 0, 0, 0, DM_STICK_MAX);
    fill(&pad, 1, STYLE_FULLKEY);
    CHECK(pad.ry == DM_STICK_MAX, "stick motion: a separate player keeps their right stick");
    // Disabling while actively deflected restores the right stick and hands six-axis back to a live gyro or flat rest.
    dm_motion_set(0, (float[]){0.5f, 0, -0.8660254f}, (float[]){0, 0, 0});
    h_hid_SixStates(&sensor, 1, &h);
    CHECK(sensor.acc[2] > .95f, "stick motion: stays ahead of hardware gyro while enabled");
    dm_stick_motion_set(0);
    fill(&pad, NPAD_NO1, STYLE_FULLKEY);
    h_hid_SixStates(&sensor, 1, &h);
    CHECK(pad.rx == DM_STICK_MAX && (pad.buttons & (1u << 22)), "stick motion: disabling while deflected restores the right stick and direction bits");
    CHECK(fabsf(sensor.acc[0] - 0.5f) < 1e-4f, "stick motion: disabling hands six-axis back to a live controller gyro");
    dm_motion_clear(0);
    h_hid_SixStates(&sensor, 1, &h);
    CHECK(sensor.acc[2] == -1 && h_hid_SixRest(&h), "stick motion: without a hardware gyro, disabling returns to flat rest");
    dm_stick_motion_set(1);
    h_hid_SixStates(&sensor, 1, &h);
    CHECK(sensor.acc[2] == -1, "stick motion: starts level when re-enabled");
    dm_stick_motion_set(0); dm_pad_set(0, 0, 0, 0, 0); dm_pad_set_player(1, 0, 0, 0, 0, 0); dm_pad_players(1); hwm_clear();
}
static void t_motion_hid(void) {
    g_mode = 1; dm_pad_players(3); ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); g_phone_mode = 0;
    uint32_t h = 3; SixAxisState st;   // full key on No1: style index 3, as the SDK numbers six-axis and vibration handles
    float flat[3] = {0, 0, -1}, tilted[3] = {.5f, 0, -.8660254f}, turn[3] = {0, 0, 2 * (float)M_PI};
    motion_now += 1000000000;
    dm_motion_clear(0);
    for (int i = 0; i < 3; i++) dm_motion_set_hid(0, flat, turn, motion_now - (2 - i) * 5000000);
    h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == 0 && fabsf(st.angle[2] - .01f) < 1e-6f, "HID: batch integrates two 5 ms intervals, independently of GC arrival time");
    dm_motion_set_hid(0, tilted, (float[]){0, 0, 0}, motion_now - 5000000);
    dm_motion_set_hid(0, tilted, turn, motion_now + 1);
    dm_motion_set_hid(0, tilted, turn, motion_now - MOTION_STALE_NS - 1);
    h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == 0 && st.gyro[2] > .99f && fabsf(st.angle[2] - .01f) < 1e-6f, "HID: reordered, future and stale samples cannot rewind or replace the orientation");
    motion_now += 1000000; dm_motion_set(0, tilted, turn);
    h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == .5f && st.angle[2] == 0, "HID: usable GC motion takes over with its independent orientation");
    dm_motion_clear(0); h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == 0 && fabsf(st.angle[2] - .01f) < 1e-6f, "HID: GC removal reveals raw source's independent orientation");
    dm_motion_clear_hid(0); h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == 0 && st.acc[2] == -1 && st.angle[2] == 0, "HID: removing both controller sources returns to flat");
    dm_motion_set_hid(0, flat, turn, motion_now); h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == 0 && st.angle[2] == 0, "HID: reconnect starts a new orientation");
    motion_now += MOTION_STALE_NS + 1; dm_motion_set(0, tilted, turn); h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == .5f, "HID: stale raw stream yields to live GC motion");
    dm_motion_set_hid(1, flat, turn, motion_now); h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == .5f, "HID: another player's raw data stays on its own sensor");
    dm_motion_set_hid(0, flat, turn, motion_now); dm_motion_set_switch(0, (float[]){0, -1, 0}, (float[]){0, 0, 0}); g_phone_mode = 1;
    h_hid_SixStates(&st, 1, &h); CHECK(st.acc[1] == -1, "HID: forced phone selection still wins");
    dm_motion_clear_hid(0); dm_motion_clear_hid(1); dm_motion_clear(0); g_phone_motion.last_ns = 0;
    // Cross-source static-GC vs live-HID arbitration (#4372):
    // 1) Static GC (exact zero or sub-milli-rev/s noise) stays in charge while HID is stationary or moves briefly (< 200 ms).
    g_phone_mode = 0;
    float zero[3] = {0, 0, 0}, tiny[3] = {0, 0, 0.005f};   // 0.005 rad/s (~0.0008 rev/s) < MOTION_GC_STILL_GYRO
    motion_now += 1000000000;
    dm_motion_set(0, flat, zero); dm_motion_set_hid(0, flat, zero, motion_now);
    for (int i = 0; i < 20; i++) {   // stationary for 300 ms: GC stays in charge
        motion_now += 15000000;
        dm_motion_set(0, flat, i & 1 ? tiny : zero); dm_motion_set_hid(0, flat, zero, motion_now);
    }
    h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == 0 && fabsf(st.gyro[2]) < 0.002f, "HID arb: stationary HID keeps GC");
    for (int i = 0; i < 10; i++) {   // 150 ms (< 200 ms) of HID tilt/turn: not long enough to override GC
        motion_now += 15000000;
        dm_motion_set(0, flat, zero); dm_motion_set_hid(0, tilted, turn, motion_now);
    }
    h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == 0, "HID arb: brief HID motion (< 200 ms) keeps GC");
    // 2) Sustained HID movement (>= 200 ms) while GC stays static (including tiny noise) switches to HID,
    //    and remains on HID even when the controller later holds that tilted pose stationary.
    for (int i = 0; i < 6; i++) {   // reaches >= 200 ms continuous disagreement
        motion_now += 15000000;
        dm_motion_set(0, flat, i & 1 ? tiny : zero); dm_motion_set_hid(0, tilted, turn, motion_now);
    }
    h_hid_SixStates(&st, 1, &h);
    CHECK(fabsf(st.acc[0] - 0.5f) < 1e-4f && st.gyro[2] > 0.99f, "HID arb: static GC yields to sustained moving HID");
    for (int i = 0; i < 10; i++) {   // user holds tilted pose still: HID stays selected while GC remains static
        motion_now += 15000000;
        dm_motion_set(0, flat, zero); dm_motion_set_hid(0, tilted, zero, motion_now);
    }
    h_hid_SixStates(&st, 1, &h);
    CHECK(fabsf(st.acc[0] - 0.5f) < 1e-4f, "HID arb: holding tilted pose still keeps HID while GC stays static");
    // 3) Real GC motion returns control to GameController.
    motion_now += 15000000;
    float gc_tilted[3] = {0, 0.5f, -0.8660254f};
    dm_motion_set(0, gc_tilted, turn); dm_motion_set_hid(0, tilted, zero, motion_now);
    h_hid_SixStates(&st, 1, &h);
    CHECK(fabsf(st.acc[1] - 0.5f) < 1e-4f, "HID arb: real GC motion returns control to GC");
    // 4) Working GC moving alongside HID stays on GC even across long sustained turns.
    for (int i = 0; i < 25; i++) {
        motion_now += 15000000;
        dm_motion_set(0, gc_tilted, turn); dm_motion_set_hid(0, tilted, turn, motion_now);
    }
    h_hid_SixStates(&st, 1, &h);
    CHECK(fabsf(st.acc[1] - 0.5f) < 1e-4f, "HID arb: moving GC alongside moving HID stays on GC");
    // 5) Tilt-only HID change (zero gyro, >= 0.15 G tilt) against static GC also switches after 200 ms, and clear resets it.
    dm_motion_clear(0); dm_motion_clear_hid(0);
    motion_now += 15000000;
    dm_motion_set(0, flat, zero); dm_motion_set_hid(0, flat, zero, motion_now);
    for (int i = 0; i < 16; i++) {
        motion_now += 15000000;
        dm_motion_set(0, flat, zero); dm_motion_set_hid(0, tilted, zero, motion_now);
    }
    h_hid_SixStates(&st, 1, &h);
    CHECK(fabsf(st.acc[0] - 0.5f) < 1e-4f, "HID arb: sustained HID tilt alone overrides static GC");
    dm_motion_clear(0); dm_motion_clear_hid(0);
    motion_now += 15000000;
    dm_motion_set(0, flat, zero); dm_motion_set_hid(0, tilted, zero, motion_now);
    h_hid_SixStates(&st, 1, &h);
    CHECK(st.acc[0] == 0, "HID arb: clear resets static override");
    dm_motion_clear_hid(0); dm_motion_clear(0);
    dm_pad_players(1); g_phone_mode = -1;
}
// Touch screen reads across docked <-> handheld: every state comes from a hle_touch.c sample, which numbers the states of both modes from one count (t_touch checks the numbers), with
// touch points asked for only in handheld mode. Numbered apart (docked from the npad counter, 65536; handheld from 1), a game started docked dropped every touch after
// leaving the dock: Unity's touch reader (Aokana main+0xd2bde0) takes a state only if its sampling number is above the last one it took, empty states included.
// A read makes a sample only 4 ms after the newest one (or on a mode change) and keeps the last 16, newest first (the touch resource's 4 ms LIFO); the clock only moves forward here.
static void touch_hist_clear(void) { g_touch_kept = 0; g_touch_started = 0; }
static int64_t touch_num(const uint8_t *p) { int64_t v; memcpy(&v, p, 8); return v; }
static int32_t touch_cnt(const uint8_t *p) { int32_t v; memcpy(&v, p + 8, 4); return v; }
static int touch_guard(const uint8_t *buf, size_t from, size_t to) { for (size_t i = from; i < to; i++) if (buf[i] != 0xA5) return 0; return 1; }
static void t_touch_sampling(void) {
    uint8_t s[0x10 + 0x28 * 16 + 64]; int64_t prev = 0, v;
    touch_hist_clear(); touch_stub_n = 0; memset(touch_stub_attr, 0, sizeof touch_stub_attr);
    const int modes[] = {1, 1, 0, 0, 1, 0};
    for (int i = 0; i < 6; i++) {
        g_mode = modes[i]; memset(s, 0, sizeof s);
        motion_now += TOUCH_GRID_NS;   // one read per grid step: a new sample each
        if (i & 1) CHECK(h_hid_TouchN_16(s, 1) == 1, "touch: GetTouchScreenStates gives one state");
        else h_hid_Touch1_16(s);
        v = touch_num(s);
        CHECK(touch_points == !modes[i], "touch: touch points are asked for in handheld mode only");
        CHECK(v > prev, i == 2 ? "touch: handheld after docked continues the sampling numbers" : i == 4 ? "touch: docked after handheld continues the sampling numbers"
                                : i == 5 ? "touch: handheld again continues the sampling numbers" : "touch: sampling numbers increase");
        prev = v;
    }
    // Two reads within 4 ms, either API in either order, share the sample: the same number and edges (issue #2567: Animal Crossing's input manager and its own keyboard both
    // read; the second used to see a held point), and the sampler runs once. Exactly 4 ms after the newest sample is a new one.
    uint8_t s2[sizeof s]; int64_t a, b;
    g_mode = 0; motion_now += TOUCH_GRID_NS; memset(s, 0xA5, sizeof s); memset(s2, 0xA5, sizeof s2);
    int64_t before = touch_samp; touch_stub_n = 1; touch_stub_attr[0] = 1;   // the sample carries a finger's Start
    h_hid_Touch1_16(s); motion_now += 1; CHECK(h_hid_TouchN_16(s2, 1) == 1, "touch: a states read within 4 ms gives one state");
    a = touch_num(s); b = touch_num(s2); int32_t sa; memcpy(&sa, s2 + 0x10 + 0x08, 4);
    CHECK(a == b && touch_samp == before + 1, "touch: two reads within 4 ms share the sampling number and make one sample");
    CHECK(memcmp(s, s2, 0x10 + 0x28 * 16) == 0 && touch_cnt(s2) == 1 && sa == 1, "touch: two reads within 4 ms get the same sample, the Start in both");
    touch_stub_n = 0; touch_stub_attr[0] = 0;
    memset(s2, 0xA5, sizeof s2); motion_now += TOUCH_GRID_NS - 2; h_hid_TouchN_16(s2, 1);   // 4 ms - 1 after the sample
    CHECK(touch_num(s2) == a && touch_samp == before + 1, "touch: 4 ms - 1 after the newest sample still shares it");
    memset(s2, 0xA5, sizeof s2); motion_now += 1; h_hid_Touch1_16(s2);   // exactly 4 ms after
    CHECK(touch_num(s2) > a && touch_samp == before + 2, "touch: exactly 4 ms after the newest sample makes a new one");
    CHECK(touch_guard(s2, 0x10 + 0x28 * 16, sizeof s2), "touch: a one-state read writes only its state");
    touch_hist_clear(); before = touch_samp;   // within 4 ms of the newest sample, but none is kept
    CHECK(h_hid_TouchN_16(s2, 1) == 1 && touch_samp == before + 1, "touch: with no sample kept, a read makes one whatever the clock");
    // The history: the newest min(n, 16), newest first, one sample per 4 ms
    uint8_t h[20 * 0x290 + 64];
    touch_hist_clear(); g_mode = 0; touch_stub_n = 0; int64_t base = touch_samp;
    for (int k = 1; k <= 20; k++) {
        motion_now += TOUCH_GRID_NS; memset(h, 0xA5, sizeof h);
        int r = h_hid_TouchN_16(h, 20); int want = k < 16 ? k : 16;
        CHECK(r == want, "touch: GetTouchScreenStates returns min(samples kept, 16) states");
        int ok = touch_guard(h, 0x290 * (size_t)want, sizeof h);
        for (int i = 0; i < want; i++) ok &= touch_num(h + 0x290 * (size_t)i) == base + k - i;
        CHECK(ok, "touch: states are the newest samples, newest first, the oldest dropped after 16");
    }
    CHECK(touch_guard(h, 0x290 * 16, sizeof h), "touch: a read for 20 states writes 16 and leaves the rest");
    // The LIFO fills after initialization even if the game waits before reading it.
    touch_hist_clear();
    h_hid_InitTouch2(0, 0);
    motion_now += 2 * TOUCH_GRID_NS;
    memset(h, 0xA5, sizeof h);
    CHECK(h_hid_TouchN_16(h, 16) == 3 && touch_guard(h, 3 * 0x290, sizeof h), "touch: a first read during startup only writes the elapsed samples");
    touch_hist_clear();
    h_hid_InitTouch();
    motion_now += TOUCH_HIST * TOUCH_GRID_NS;
    h_hid_InitTouch();   // reinitializing must not restart sampling
    touch_stub_n = 1; touch_stub_attr[0] = 1;
    memset(h, 0xA5, sizeof h);
    CHECK(h_hid_TouchN_16(h, 16) == 16 && touch_cnt(h) == 1, "touch: the first read after startup has a full history and reports the current finger");
    int startup_ok = touch_guard(h, 16 * 0x290, sizeof h);
    for (int i = 1; i < 16; i++) startup_ok &= touch_num(h + i * 0x290) == touch_num(h) - i && touch_cnt(h + i * 0x290) == 0;
    int32_t first_attr; memcpy(&first_attr, h + 0x10 + 8, 4);
    CHECK(startup_ok && first_attr == 1, "touch: startup history is numbered, idle, and leaves the Start for the newest sample");
    touch_stub_attr[0] = 0;
    // A smaller reader: n below the samples kept returns n, each state at the reader's own stride with its count clamped to N
    touch_stub_n = 3; motion_now += TOUCH_GRID_NS; h_hid_TouchN_16(h, 1);   // one sample with 3 fingers, then more
    for (int k = 0; k < 4; k++) { motion_now += TOUCH_GRID_NS; h_hid_TouchN_16(h, 1); }
    int64_t top = touch_samp; memset(h, 0xA5, sizeof h);
    const size_t st2 = 0x10 + 0x28 * 2;
    CHECK(h_hid_TouchN_2(h, 4) == 4, "touch: n below the samples kept returns n");
    int ok = 1; for (int i = 0; i < 4; i++) ok &= touch_num(h + st2 * (size_t)i) == top - i && touch_cnt(h + st2 * (size_t)i) == 2;
    CHECK(ok, "touch: each state is at the reader's stride, numbered newest first, its count clamped to N");
    CHECK(touch_guard(h, st2 * 4, sizeof h), "touch: n states are written, no more");
    memset(h, 0xA5, sizeof h); h_hid_Touch1_2(h);
    CHECK(touch_cnt(h) == 2 && touch_num(h) == top, "touch: a one-state read clamps the count to N too");
    motion_now += TOUCH_GRID_NS; h_hid_Touch1_2(h); memset(h, 0xA5, sizeof h); h_hid_TouchN_16(h, 1);   // a small reader makes the sample, a 16-finger reader follows within 4 ms
    CHECK(touch_cnt(h) == 3 && touch_num(h) == touch_samp, "touch: a sample a small reader makes holds every finger for the next reader");
    // An edge made at one read is still found in the history by a later reader
    touch_hist_clear(); touch_stub_n = 1; touch_stub_attr[0] = 1; motion_now += TOUCH_GRID_NS; memset(h, 0xA5, sizeof h);
    h_hid_TouchN_16(h, 2); int64_t start_no = touch_num(h);
    touch_stub_attr[0] = 0; motion_now += TOUCH_GRID_NS; memset(h, 0xA5, sizeof h);
    CHECK(h_hid_TouchN_16(h, 2) == 2, "touch: the history holds the Start sample and the next one");
    int32_t at0, at1; memcpy(&at0, h + 0x10 + 0x08, 4); memcpy(&at1, h + 0x290 + 0x10 + 0x08, 4);
    CHECK(at0 == 0 && at1 == 1 && touch_num(h + 0x290) == start_no && touch_num(h) > start_no, "touch: a later reader finds the Start at index 1 of the history");
    // A mode change within 4 ms still makes a sample asked for in the new mode; two console reads within 4 ms share one
    touch_stub_n = 0; touch_stub_attr[0] = 0; motion_now += TOUCH_GRID_NS; g_mode = 0; h_hid_Touch1_16(s);
    int64_t n0 = touch_samp; g_mode = 1; motion_now += 1; h_hid_Touch1_16(s);
    CHECK(touch_samp == n0 + 1 && touch_points == 0, "touch: handheld to docked within 4 ms makes a sample without points");
    motion_now += 1; h_hid_Touch1_16(s2);
    CHECK(touch_samp == n0 + 1 && touch_num(s2) == touch_num(s), "touch: two docked reads within 4 ms share a sampling number");
    g_mode = 0; motion_now += 1; h_hid_Touch1_16(s);
    CHECK(touch_samp == n0 + 2 && touch_points == 1 && touch_num(s) > touch_num(s2), "touch: docked to handheld within 4 ms makes a sample asking for points");
    // n <= 0 returns 0, writes nothing and makes no sample
    memset(h, 0xA5, sizeof h); motion_now += TOUCH_GRID_NS; int64_t n1 = touch_samp;
    CHECK(h_hid_TouchN_16(h, 0) == 0 && h_hid_TouchN_16(h, -1) == 0, "touch: n <= 0 returns 0");
    CHECK(touch_samp == n1 && touch_guard(h, 0, sizeof h), "touch: n <= 0 makes no sample and writes nothing");
    // A read applies the DM_KEYS frame steps due in its frame first (keys_sync), so a replayed touch reaches the sample made at that read
    keys_parse("f3:T0.5x0.25~f1,\n"); keys_sync_reset(); atomic_store(&g_sync_on, 1); touch_down = 0;
    test_frame = 3; motion_now += TOUCH_GRID_NS; h_hid_Touch1_16(s);
    CHECK(touch_down && touch_x == .5f && touch_y == .25f, "touch: a read applies the DM_KEYS frame steps due in its frame first");
    test_frame = 4; motion_now += TOUCH_GRID_NS; h_hid_Touch1_16(s);
    CHECK(!touch_down && !atomic_load(&g_sync_on), "touch: the step is let go at the read of the frame its hold ends");
    free(g_steps); g_steps = NULL; g_nsteps = g_cap_steps = 0; test_frame = 0; touch_new = 0;
    g_mode = 1; touch_stub_n = 0; memset(touch_stub_attr, 0, sizeof touch_stub_attr);
}

// Unintended Home button input protection: one flag per npad, on until the game turns it off (Nintendo Switch Sports Resort asks, then turns it off for each npad)

// Npad IMU (Switch 2): the host serves the layer the SDK's sensor fusion reads from. Enabled with the game's buffer, disabled again; no samples yet (the buffer is never written)
static void t_npad_imu(void) {
    uint8_t buf[64], samples[2][40]; memset(buf, 0xCD, sizeof buf); memset(samples, 0xAB, sizeof samples);
    CHECK(!h_hid_ImuIs(), "npad imu: off at first");
    CHECK(h_hid_ImuEnable(buf, sizeof buf) == 0 && h_hid_ImuIs(), "npad imu: enabled with the game's buffer");
    CHECK(h_hid_ImuEnable(buf, sizeof buf) != 0 && h_hid_ImuIs(), "npad imu: enabling twice fails, as the SDK's does, and it stays on");
    CHECK(h_hid_ImuSamples(samples, 2, 0x20) == 0 && samples[0][0] == 0xAB && buf[0] == 0xCD, "npad imu: a handle with no sensor (style bit 32) has no samples, nothing written");
    CHECK(h_hid_ImuDisable() == 0 && !h_hid_ImuIs() && h_hid_ImuSamples(samples, 2, 0) == 0, "npad imu: disabled, still no samples");
    CHECK(h_hid_ImuEnable(NULL, 0) == 0 && h_hid_ImuIs() && h_hid_ImuDisable() == 0 && !h_hid_ImuIs(), "npad imu: the state is its own, not the buffer pointer");
}

// Npad IMU samples (Switch 2): stateless, as the console's ring in shared memory. A call returns the newest min(n, 16) 5 ms ticks on the guest clock, oldest first, numbered by absolute
// tick + 1; the SDK's fusion skips numbers it has taken (sdk+0x6d7198), so a repeated tick is harmless and every reader gets every tick. Units are the fusion's: m/s^2 and rad/s, with the
// six-axis state's signs: the SDK negates the acceleration (sdk+0x6d7334) and takes the angular velocity as it is
typedef struct { int64_t sampling, delta_ns; float acc[3], gyro[3]; } TestImuSample;   // acceleration at +0x10, angular velocity at +0x1c (sdk+0x6d7320)
_Static_assert(sizeof(TestImuSample) == 0x28, "NpadImuSample");
static int imu_numbered(const TestImuSample *s, int k, int64_t first) {   // k samples numbered first, first + 1, ... each 5 ms apart
    for (int i = 0; i < k; i++) if (s[i].sampling != first + i || s[i].delta_ns != 5000000) return 0;
    return 1;
}
static uint32_t imu_handle; static _Atomic int imu_reader_ok;
static void *imu_reader(void *arg) {   // reads the newest 16 at a fixed guest time: ticks 585..600, numbers 586..601
    (void)arg; TestImuSample s[16]; int ok = 1;
    for (int r = 0; r < 50; r++) ok &= h_hid_ImuSamples(s, 16, imu_handle) == 16 && imu_numbered(s, 16, 586);
    if (ok) atomic_fetch_add(&imu_reader_ok, 1);
    return NULL;
}
static void t_npad_imu_samples(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0;
    setenv("DM_IMU_NOISE", "0", 1); unsetenv("DM_IMU_ACC_SIGN"); unsetenv("DM_IMU_GYRO_SIGN"); imu_env_read();   // exact values and the host's own signs here; t_imu_noise checks the noise
    atomic_store(&g_shake_t0, 0); atomic_store(&g_shake_end, 0);
    uint32_t h = 0x20003;   // the SDK's own handle (utility::GetSixAxisSensorHandle, sdk+0x6d8490): full key (style index 3) on No1, the whole controller (device 2)
    imu_handle = h;
    TestImuSample s[40], t[40]; memset(s, 0xAB, sizeof s);
    hwm_clear(), guest_now = 2000000000ull;   // tick 400
    CHECK(h_hid_ImuSamples(s, 16, h) == 0 && s[0].sampling == (int64_t)0xABABABABABABABABull, "imu: off, no samples and nothing written");
    uint8_t ring[64]; CHECK(h_hid_ImuEnable(ring, sizeof ring) == 0, "imu: on");
    CHECK(h_hid_ImuSamples(s, 1, h) == 1 && imu_numbered(s, 1, 401), "imu: numbered by absolute tick + 1");
    CHECK(s[0].acc[0] == 0 && s[0].acc[1] == 0 && fabsf(s[0].acc[2] + 9.80665f) < 1e-5f, "imu: at rest (0, 0, -1) G reads (0, 0, -9.80665) m/s^2");
    {   // the layout the fusion reads: acceleration at +0x10, angular velocity at +0x1c
        float raw[10]; memcpy(raw, &s[0], sizeof raw);
        CHECK(sizeof(TestImuSample) == 0x28 && fabsf(raw[(0x10 + 8) / 4] + 9.80665f) < 1e-5f && raw[(0x1c + 8) / 4] == 0, "imu: acceleration at +0x10 (z at +0x18), angular velocity at +0x1c");
    }
    CHECK(s[0].gyro[0] == 0 && s[0].gyro[1] == 0 && s[0].gyro[2] == 0, "imu: at rest no rotation");
    CHECK(h_hid_ImuSamples(s, 16, h) == 16 && imu_numbered(s, 16, 386), "imu: the newest 16 ending at the current tick, oldest first");
    CHECK(h_hid_ImuSamples(t, 16, h) == 16 && !memcmp(s, t, 16 * sizeof *s), "imu: the same tick again gives the same numbers (the fusion skips them)");   // NOLINT(bugprone-suspicious-memory-comparison): the same tick read again is the same bytes, padding included (both buffers zeroed by the host)
    CHECK(h_hid_ImuSamples(s, 4, h) == 4 && imu_numbered(s, 4, 398), "imu: at most n: the newest 4");
    CHECK(h_hid_ImuSamples(s, 40, h) == 16 && imu_numbered(s, 16, 386), "imu: never more than the 16 the SDK's ring holds");
    guest_now += 4000000; CHECK(h_hid_ImuSamples(s, 1, h) == 1 && imu_numbered(s, 1, 401), "imu: less than a tick later: the same newest tick");
    guest_now += 1000000 + 2 * 5000000; CHECK(h_hid_ImuSamples(s, 16, h) == 16 && imu_numbered(s, 16, 389), "imu: three ticks later the window moves by three");
    CHECK(h_hid_ImuSamples(s, 0, h) == 0 && h_hid_ImuSamples(NULL, 4, h) == 0, "imu: no room: none");
    hwm_clear(), guest_now = 2000000; CHECK(h_hid_ImuSamples(s, 16, h) == 1 && imu_numbered(s, 1, 1), "imu: at the clock's start, the first tick only, number 1");
    hwm_clear(), guest_now = 2015000000ull;

    // A live controller: its acceleration and rotation, converted. 0.5 rev/s about z is pi rad/s; G x 9.80665 m/s^2 (the fusion negates it into a specific force)
    float a[3] = {0.5f, 0, -0.8660254f}, w[3] = {0, 0, 3.14159265f};
    dm_motion_set(0, a, w);
    CHECK(h_hid_ImuSamples(s, 2, h) == 2 && imu_numbered(s, 2, 403), "imu: live motion keeps the numbering");
    CHECK(fabsf(s[1].acc[0] - 0.5f * 9.80665f) < 1e-4f && fabsf(s[1].acc[2] + 0.8660254f * 9.80665f) < 1e-4f, "imu: live acceleration, G x 9.80665");
    CHECK(fabsf(s[1].gyro[2] - 3.14159265f) < 1e-4f && s[1].gyro[0] == 0, "imu: live rotation, rev/s x 2 pi");
    // DM_IMU_ACC_SIGN / DM_IMU_GYRO_SIGN = -1 negate either
    setenv("DM_IMU_ACC_SIGN", "-1", 1); setenv("DM_IMU_GYRO_SIGN", "-1", 1); imu_env_read();
    CHECK(h_hid_ImuSamples(s, 1, h) == 1 && fabsf(s[0].acc[0] + 0.5f * 9.80665f) < 1e-4f && fabsf(s[0].gyro[2] + 3.14159265f) < 1e-4f, "imu: both signs flipped by the switches");
    setenv("DM_IMU_GYRO_SIGN", "1", 1); imu_env_read();
    CHECK(h_hid_ImuSamples(s, 1, h) == 1 && s[0].acc[0] < 0 && s[0].gyro[2] > 0, "imu: each sign on its own");
    setenv("DM_IMU_GYRO_SIGN", "-1", 1); imu_env_read();   // the rest of the tests: negated (main)
    dm_motion_clear(0);

    // Another device reads the same clock; a handle whose controller is not connected has no samples
    uint32_t right = 0x10003;   // another device index of the same controller
    CHECK(h_hid_ImuSamples(s, 2, right) == 2 && imu_numbered(s, 2, 403), "imu: another device index, the same absolute numbers");
    uint32_t no4 = 0x20003 | 3u << 8; memset(s, 0xAB, sizeof s);
    CHECK(h_hid_ImuSamples(s, 16, no4) == 0 && s[0].delta_ns == (int64_t)0xABABABABABABABABull, "imu: an npad with no controller: no samples, nothing written");

    // Two readers each get the same newest ticks, also at once from two threads
    hwm_clear(), guest_now = 3000000000ull;   // tick 600
    CHECK(h_hid_ImuSamples(s, 16, h) == 16 && h_hid_ImuSamples(t, 16, h) == 16 && !memcmp(s, t, 16 * sizeof *s) && imu_numbered(s, 16, 586), "imu: two readers, the same ticks");   // NOLINT(bugprone-suspicious-memory-comparison): two reads of one tick are the same bytes
    atomic_store(&imu_reader_ok, 0);
    pthread_t th[2]; for (int i = 0; i < 2; i++) pthread_create(&th[i], NULL, imu_reader, NULL);
    for (int i = 0; i < 2; i++) pthread_join(th[i], NULL);
    CHECK(atomic_load(&imu_reader_ok) == 2, "imu: concurrent readers each get every tick");

    // Off: none; on again, numbering goes on from absolute time
    CHECK(h_hid_ImuDisable() == 0 && h_hid_ImuSamples(s, 16, h) == 0, "imu: disabled, no samples");
    guest_now += 30 * 5000000ull; h_hid_ImuEnable(ring, sizeof ring);
    CHECK(h_hid_ImuSamples(s, 16, h) == 16 && imu_numbered(s, 16, 616), "imu: on again, numbered by absolute time");
    h_hid_ImuDisable(); hwm_clear(), guest_now = 1000000000ull; dm_pad_players(1); g_phone_mode = -1;
}

// The IMU handles the SDK makes itself (GetNpadImuHandles → utility::GetSixAxisSensorHandle, sdk+0x6d8490, not taken over): NpadStyleIndex in byte 0, device in byte 2. Nintendo
// Switch Sports Resort supports Handheld | JoyDual (0x6), so the keyboard's player 1 is a Joy-Con pair on No1 and its fusion reads 0x5 and 0x10005: those must have samples
static void t_imu_sdk_handles(void) {
    g_mode = 1; ids((uint32_t[]){0, 1, 2, 3}, 4); dm_pad_players(1); g_phone_mode = 0;
    setenv("DM_IMU_NOISE", "0", 1); imu_env_read();
    // The handle numbering (six_style_bit): style index 3..7 → style bits 0..4; device 2 only for full key and handheld (SDK 22's single sensor)
    CHECK(six_style_bit(0x20003) == 0 && six_style_bit(0x20004) == 1 && six_style_bit(0x10005) == 2 && six_style_bit(0x6) == 3 && six_style_bit(0x10007) == 4, "handles: style index to style bit");
    CHECK(six_style_bit(0x20005) == 2 && six_style_bit(0x20006) == 3 && six_style_bit(0x20007) == 4, "handles: device 2 is taken for every style (SDKs differ in the device they give)");
    CHECK(six_style_bit(0x0) < 0 && six_style_bit(0x2) < 0 && six_style_bit(0x8) < 0 && six_style_bit(0x30003) < 0, "handles: no style index the host knows, or device 3: none");
    {   // ConsoleSixAxisSensor is distinct from Npad motion: handle 0x13 is not an Npad handle and its lifecycle leaves Npad motion untouched
        uint32_t console = 0, npad_h = 0, id0 = 0;
        SixAxisState cst = { .sampling = 99 }, nst_before = {0}, nst_after = {0};
        CHECK(h_hid_SixHandles(&npad_h, 1, &id0, STYLE_FULLKEY) == 1 && six_connected(npad_h) && h_hid_SixStates(&nst_before, 1, &npad_h) == 1, "console sensor: Npad six-axis active before");
        h_hid_ConsoleSensorInit();
        h_hid_ConsoleSensorHandle(NULL);
        h_hid_ConsoleSensorHandle(&console);
        CHECK(console == 0x13 && six_style_bit(console) < 0 && !six_connected(console), "console sensor handle is 0x13 and distinct from Npad handles");
        CHECK(six_states(&cst, 1, console) == 0 && cst.sampling == 0, "console sensor handle does not read Npad six-axis states");
        h_hid_ConsoleSensorStart(&console);
        h_hid_ConsoleSensorStop(&console);
        CHECK(console == 0x13 && six_connected(npad_h) && h_hid_SixStates(&nst_after, 1, &npad_h) == 1 && nst_after.acc[2] == nst_before.acc[2], "console sensor lifecycle preserves handle and Npad motion state");
    }
    // The host's own handles (GetSixAxisSensorHandles) are in the same numbering, so either kind reaches the IMU
    uint32_t h[2], id = 0;
    CHECK(h_hid_SixHandles(h, 2, &id, STYLE_FULLKEY) == 1 && h[0] == 0x3, "host handles: full key on No1 is style index 3");
    CHECK(h_hid_SixHandles(h, 2, &id, STYLE_JOYDUAL) == 2 && h[0] == 0x5 && h[1] == 0x10005, "host handles: a pair is 0x5 and 0x10005, as the SDK's");
    CHECK(h_hid_SixHandles(h, 2, &(uint32_t){0x20}, STYLE_HANDHELD) == 2 && h[0] == 0x2004 && h[1] == 0x12004, "host handles: handheld on 0x20, two sensors");
    CHECK(h_hid_SixHandles(h, 2, &id, STYLE_JOYLEFT) == 1 && h[0] == 0x6 && h_hid_SixHandles(h, 2, &(uint32_t){1}, STYLE_JOYRIGHT) == 1 && h[0] == 0x10107, "host handles: left 0x6, right device 1");
    CHECK(h_hid_SixHandles(h, 2, &id, STYLE_JOYDUAL2) == 2 && h[0] == 0x5 && h_hid_SixHandles(h, 2, &id, 1u << 9) == 0, "host handles: a Joy-Con 2 pair as a pair; a style without a sensor: none");
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    TestImuSample s[4];
    CHECK(h_hid_SixHandles(h, 1, &id, STYLE_FULLKEY) == 1 && h_hid_ImuSamples(s, 4, h[0]) == 4 && h_hid_ImuSamples(s, 4, 0x20003) == 4, "imu: the host's full-key handle and the SDK's (device 2) both have samples");
    h_hid_SetStyles(STYLE_HANDHELD | STYLE_JOYDUAL);   // the game's lobby (main+0xa9e940): the keyboard is shown as a pair
    CHECK(h_hid_ImuSamples(s, 4, 0x5) == 4 && h_hid_ImuSamples(s, 4, 0x10005) == 4, "imu: the pair's two SDK handles have samples");
    CHECK(h_hid_ImuSamples(s, 4, 0x20003) == 0, "imu: no full-key controller then: none");
    {   // an SDK-built pair handle with device 2 reads as the pair's device 0 (six_source takes the side from bit 0), through the six-axis states as through the IMU
        SixAxisState st6[2];
        CHECK(h_hid_ImuSamples(s, 4, 0x20005) == 4 && six_states(st6, 2, 0x20005) == 2 && st6[0].acc[2] == -1, "six-axis: a pair's device-2 handle has states and samples");
        uint32_t two = 0x20005; CHECK(h_hid_SixStates(st6, 1, &two) == 1, "GetSixAxisSensorStates through it");
    }
    // Several styles in one set: the style the npad is shown in, two handles when the set holds a two-sensor style
    CHECK(h_hid_SixHandles(h, 2, &id, STYLE_FULLKEY | STYLE_JOYDUAL) == 2 && h[0] == 0x5 && h[1] == 0x10005 && six_connected(h[0]), "host handles: FullKey | JoyDual while shown as a pair: the pair's two");
    CHECK(h_hid_SixHandles(h, 1, &id, STYLE_FULLKEY | STYLE_JOYDUAL) == 1, "host handles: never more than asked");
    g_mode = 0;
    CHECK(h_hid_ImuSamples(s, 4, 0x20004 | 0x20u << 8) == 4 && h_hid_ImuSamples(s, 4, 0x4 | 0x20u << 8) == 4, "imu: handheld on 0x20, the SDK's device 2 and the host's device 0");
    g_mode = 1; h_hid_SetStyles(0xffffffffu);
    CHECK(h_hid_ImuSamples(s, 4, 0x20003) == 4 && h_hid_ImuSamples(s, 4, 0x5) == 0, "imu: full key supported: the full-key handle, not the pair's");
    CHECK(h_hid_SixHandles(h, 2, &id, STYLE_FULLKEY | STYLE_JOYDUAL) == 2 && h[0] == 0x3 && h[1] == 0x10003 && six_connected(h[0]) && six_connected(h[1]), "host handles: FullKey | JoyDual while shown as full key: full key, two handles as before");
    // Player 2 on No2 with a live controller: its own motion; No3 without a player: none
    dm_pad_players(3);
    float a2[3] = {0, 0, -1}, w2[3] = {0, 0, 3.14159265f}; dm_motion_set(1, a2, w2);
    CHECK(h_hid_ImuSamples(s, 1, 0x20103) == 1 && fabsf(s[0].gyro[2] + 3.14159265f) < 1e-3f, "imu: player 2's npad (No2) reads player 2's motion");
    CHECK(h_hid_ImuSamples(s, 1, 0x20003) == 1 && s[0].gyro[2] == 0, "imu: player 1's npad does not");
    CHECK(h_hid_ImuSamples(s, 1, 0x20203) == 0, "imu: No3 has no controller: none");
    dm_motion_clear(1); dm_pad_players(1);
    // A pair split by single assignment: the left Joy-Con on No1 (JoyLeft, 0x6), the right one on No2 (JoyRight, 0x10107), each with its own sensor
    h_hid_SetStyles(STYLE_FULLKEY | STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT);
    dm_joy_attach(0, 3); h_hid_JoySingle(&(uint32_t){0});
    float al[3] = {0, 0, -1}, wl[3] = {1, 0, 0}, wr[3] = {0, 1, 0};
    dm_motion_set_joy(0, 0, al, wl, motion_now); dm_motion_set_joy(0, 1, al, wr, motion_now);
    CHECK(h_hid_ImuSamples(s, 1, 0x6) == 1 && fabsf(s[0].gyro[0] + 1) < 1e-3f && fabsf(s[0].gyro[1]) < 1e-3f, "imu: JoyLeft on No1 reads the left Joy-Con's sensor");
    CHECK(h_hid_ImuSamples(s, 1, 0x10107) == 1 && fabsf(s[0].gyro[1] + 1) < 1e-3f && fabsf(s[0].gyro[0]) < 1e-3f, "imu: JoyRight on No2 reads the right Joy-Con's sensor");
    CHECK(h_hid_ImuSamples(s, 1, 0x5) == 0, "imu: no pair on No1 then");
    h_hid_JoyDual(&(uint32_t){0}); dm_motion_clear_joy(0, 0); dm_motion_clear_joy(0, 1); dm_joy_attach(0, 0);
    h_hid_SetStyles(0xffffffffu); ids((uint32_t[]){0, 1, 2, 3, 4, 5, 6, 7}, 8);
    unsetenv("DM_IMU_NOISE"); imu_env_read();
    h_hid_ImuDisable(); g_phone_mode = -1;
}

// The IMU samples' white noise (the SDK's stillness detector tests the gyro for it, sdk+0x736fb0): on by default, the same for a tick read again, different per device, zero mean
// with the intended spread, uncorrelated from one tick to the next; DM_IMU_NOISE=0 leaves it out
static void t_imu_noise(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0;
    atomic_store(&g_shake_t0, 0); atomic_store(&g_shake_end, 0);
    unsetenv("DM_IMU_NOISE"); imu_env_read();
    uint32_t h[2] = {0x20003, 0x10003};   // the SDK's handles of player 1's full-key controller, two device indexes
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    enum { N = 4000 }; static float gx[N], az[N];
    double sg = 0, sg2 = 0, sa = 0, sa2 = 0, lag = 0; int differ = 0, again = 1;
    TestImuSample s[16], t[16];
    for (int i = 0; i < N; i++) {
        hwm_clear(), guest_now = 5000000000ull + (uint64_t)i * SIX_PERIOD_NS;
        if (h_hid_ImuSamples(s, 1, h[0]) != 1) { CHECK(0, "imu noise: a sample each tick"); break; }
        gx[i] = s[0].gyro[0]; az[i] = s[0].acc[2];
        sg += gx[i]; sg2 += (double)gx[i] * gx[i]; sa += az[i] - 9.80665; sa2 += (az[i] - 9.80665) * (az[i] - 9.80665);
        if (i) lag += (double)gx[i] * gx[i - 1];
        if (i < 50) { h_hid_ImuSamples(t, 1, h[1]); differ += t[0].gyro[0] != s[0].gyro[0]; }
    }
    double gsd = sqrt(sg2 / N), asd = sqrt(sa2 / N), want_g = 0.1 * M_PI / 180, want_a = 0.00005 * 9.80665;
    CHECK(fabs(sg / N) < 4 * want_g / sqrt(N) && fabs(gsd - want_g) < 0.1 * want_g, "imu noise: the gyro's is zero-mean, 0.1 deg/s per axis");
    CHECK(fabs(sa / N) < 4 * want_a / sqrt(N) && fabs(asd - want_a) < 0.1 * want_a, "imu noise: the acceleration's is zero-mean, 0.05 mG per axis");
    CHECK(fabs(lag / (N - 1) / (gsd * gsd)) < 0.08, "imu noise: white (no correlation from one tick to the next)");
    {   // the SDK's stillness test (sdk+0x736850): the lag-1 autocovariance of 64 accelerations (m/s^2) on x and z within 1e-6, for every window of a still controller
        int still = 1;
        for (int w = 0; w + 64 <= N; w += 16) {
            double m = 0, c = 0; for (int i = w; i < w + 64; i++) m += az[i]; m /= 64;
            for (int i = w; i < w + 63; i++) c += (az[i] - m) * (az[i + 1] - m);
            still &= fabs(c / 63) < 1e-6;
        }
        CHECK(still, "imu noise: small enough that the SDK's stillness detector finds a still controller still");
    }
    CHECK(differ >= 48, "imu noise: each device has its own");
    hwm_clear(), guest_now = 6000000000ull;
    h_hid_ImuSamples(s, 16, h[0]); guest_now += 3 * SIX_PERIOD_NS; h_hid_ImuSamples(t, 16, h[0]);
    for (int i = 3; i < 16; i++) again &= !memcmp(&s[i], &t[i - 3], sizeof s[i]);   // NOLINT(bugprone-suspicious-memory-comparison): a tick read again is the same bytes
    CHECK(again, "imu noise: a tick read again reads the same");
    setenv("DM_IMU_NOISE", "0", 1); imu_env_read();
    CHECK(h_hid_ImuSamples(s, 1, h[0]) == 1 && s[0].gyro[0] == 0 && s[0].acc[2] == 9.80665f, "imu noise: DM_IMU_NOISE=0 leaves it out");
    setenv("DM_IMU_NOISE", "0.5", 1); imu_env_reread();
    CHECK(g_imu_noise_dps == 0.05 && g_imu_noise_g == IMU_NOISE_G / 2, "imu noise: a single number scales the defaults");
    setenv("DM_IMU_NOISE", "lots", 1); imu_env_reread();
    CHECK(g_imu_noise_dps == IMU_NOISE_DPS && g_imu_noise_g == IMU_NOISE_G, "imu noise: a value that is no number keeps the defaults (and logs)");
    setenv("DM_IMU_NOISE", "1,-2", 1); imu_env_reread();
    CHECK(g_imu_noise_dps == IMU_NOISE_DPS && g_imu_noise_g == IMU_NOISE_G, "imu noise: a negative spread keeps the defaults");
    setenv("DM_IMU_NOISE", "1,0", 1); imu_env_reread();
    CHECK(h_hid_ImuSamples(s, 1, h[0]) == 1 && s[0].gyro[0] != 0 && s[0].acc[2] == 9.80665f, "imu noise: DM_IMU_NOISE=<deg/s>,<mG> sets each spread (gyro only here), read again on DM_CTL's env");
    setenv("DM_IMU_NOISE", "0,0.2", 1); imu_env_reread();
    CHECK(h_hid_ImuSamples(s, 1, h[0]) == 1 && s[0].gyro[0] == 0 && s[0].acc[2] != 9.80665f && fabsf(s[0].acc[2] - 9.80665f) < 0.02f, "imu noise: acceleration only");
    unsetenv("DM_IMU_NOISE"); imu_env_read();
    {   // DM_IMU_LOG=<n>: every n-th raw sample and IMU answer is logged (read once); unset or 0: none
        _Atomic uint64_t c = 0;
        atomic_store(&g_imu_log, -1); unsetenv("DM_IMU_LOG");
        CHECK(!imu_log_due(&c) && !imu_log_due(&c), "imu log: off by default");
        atomic_store(&g_imu_log, -1); setenv("DM_IMU_LOG", "3", 1); c = 0;
        int due[6]; for (int i = 0; i < 6; i++) due[i] = imu_log_due(&c);
        CHECK(due[0] && !due[1] && !due[2] && due[3] && !due[4] && !due[5], "imu log: every third");
        TestImuSample q[2]; CHECK(h_hid_ImuSamples(q, 2, h[0]) == 2, "imu log: answers unchanged while logging");
        float a1[3] = {0, 0, -1}, r1[3] = {0}; dm_motion_set(0, a1, r1); dm_motion_clear(0);
        atomic_store(&g_imu_log, -1); unsetenv("DM_IMU_LOG");
    }
    h_hid_ImuDisable(); hwm_clear(), guest_now = 1000000000ull; g_phone_mode = -1;
}

// Live motion through the history ring (live_ring): a source at 100 / 125 / 200 / 833 Hz with jittered sample times drives player 1; the IMU answers a game reads once a frame
// (60 Hz) number their ticks consecutively at 5 ms, end at the clock's tick (the newest sample held past its time), and carry the source's signal at each tick's own time,
// interpolated (a ramp in the gyro comes out as that ramp, without steps); GetSixAxisSensorStates' history follows the same ticks, newest first
void *writer(void *arg) {   // t_live_ring's input thread: 1,000 samples 0.1 ms apart, all at or before the fixed host clock
    (void)arg; float a[3] = {0, 0, -1};
    for (int i = 0; i < 1000; i++) { float w[3] = {0, 0, (float)i * 1e-3f}; dm_motion_set_hid(0, a, w, 90000000000ull - 100000000ull + (uint64_t)i * 100000ull); }
    return NULL;
}
static double ramp_rads(uint64_t t_ns) { return 0.5 + 2.0 * (double)(t_ns % 4000000000ull) / 1e9; }   // rad/s, rising 2 rad/s every second
static void t_live_ring(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0;
    setenv("DM_IMU_NOISE", "0", 1); imu_env_read();
    uint32_t h = 0x20003; uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    static const double rates[4] = {100, 125, 200, 833};
    for (int ri = 0; ri < 4; ri++) {
        uint64_t t0 = 20000000000ull + (uint64_t)ri * 10000000000ull, period = (uint64_t)(1e9 / rates[ri]);
        dm_motion_clear_hid(0); dm_motion_clear(0);
        uint64_t next_sample = t0, next_frame = t0 + 50000000, last_sample_t = 0, rng = 12345 + (uint64_t)ri;
        int64_t prev_last = -1; int ok_num = 1, ok_future = 1, ok_value = 1, ok_mono = 1, ok_delta = 1, ok_states = 1, answers = 0;
        for (uint64_t t = t0; t < t0 + 1000000000ull; t += 250000) {   // 0.25 ms steps of both clocks
            motion_now = t; guest_now = t;
            if (t >= next_sample) {
                rng = rng * 6364136223846793005ull + 1442695040888963407ull;
                uint64_t ts = t - (rng >> 33) % (period / 5 + 1);   // stamped up to a fifth of a period before it arrives
                if (ts > last_sample_t) {
                    float a[3] = {0, 0, -1}, w[3] = {0, 0, (float)ramp_rads(ts)};
                    dm_motion_set_hid(0, a, w, ts); last_sample_t = ts;
                }
                next_sample += period;
            }
            if (t >= next_frame) {
                next_frame += 16666667; answers++;
                TestImuSample o[16]; int k = h_hid_ImuSamples(o, 16, h);
                if (k <= 0) { ok_num = 0; continue; }
                for (int i = 0; i < k; i++) {
                    if (i && o[i].sampling != o[i - 1].sampling + 1) ok_num = 0;
                    if (o[i].delta_ns != 5000000) ok_delta = 0;
                    uint64_t tick_t = (uint64_t)(o[i].sampling - 1) * 5000000ull;
                    // inside the data the gyro is the ramp at the tick's own time (the IMU negates it: -rad/s); past the newest sample, that sample held
                    double want = ramp_rads(tick_t <= last_sample_t ? tick_t : last_sample_t);
                    if (tick_t > t0 + 100000000ull && fabs(o[i].gyro[2] + want) > 1e-3) ok_value = 0;
                }
                if (o[k - 1].sampling != (int64_t)(t / 5000000) + 1) ok_future = 0;   // the answer ends at the clock's tick
                if (o[k - 1].sampling < prev_last) ok_mono = 0;
                prev_last = o[k - 1].sampling;
                SixAxisState st[4]; uint32_t hh = 0x3;
                if (h_hid_SixStates(st, 4, &hh) != 4 || st[0].sampling != o[k - 1].sampling - 1 || st[1].sampling != st[0].sampling - 1 ||
                    fabs(st[0].gyro[2] * 2 * M_PI - ramp_rads((uint64_t)st[0].sampling * 5000000ull <= last_sample_t ? (uint64_t)st[0].sampling * 5000000ull : last_sample_t)) > 1e-3) ok_states = 0;
            }
        }
        char what[96];
        snprintf(what, sizeof what, "live ring at %.0f Hz: %d answers, consecutive 5 ms ticks", rates[ri], answers); CHECK(ok_num && ok_delta && answers > 50, what);
        snprintf(what, sizeof what, "live ring at %.0f Hz: answers end at the clock's tick, never going back", rates[ri]); CHECK(ok_future && ok_mono, what);
        snprintf(what, sizeof what, "live ring at %.0f Hz: each tick carries the signal at its own time (interpolated, no steps)", rates[ri]); CHECK(ok_value, what);
        snprintf(what, sizeof what, "live ring at %.0f Hz: the six-axis history follows the same ticks, newest first", rates[ri]); CHECK(ok_states, what);
    }
    {   // the input thread adds samples while a game thread reads answers (ThreadSanitizer checks the ring's lock in t_hid_tsan); fixed clocks, sample times below them
        static _Atomic int stop; atomic_store(&stop, 0);
        motion_now = guest_now = 90000000000ull; dm_motion_clear_hid(0);
        pthread_t wr; void *writer(void *); CHECK(!pthread_create(&wr, NULL, writer, NULL), "live ring: writer thread");
        int good = 1; for (int i = 0; i < 2000; i++) { TestImuSample q[16]; int k = h_hid_ImuSamples(q, 16, h); for (int j = 1; j < k; j++) good &= q[j].sampling == q[j - 1].sampling + 1; }
        pthread_join(wr, NULL);
        CHECK(good, "live ring: answers stay consecutive while samples arrive");
    }
    // A stream gone stale: back to the flat synthetic sensor at the current tick
    motion_now += MOTION_STALE_NS + 1; guest_now = motion_now;
    TestImuSample o[2]; CHECK(h_hid_ImuSamples(o, 2, h) == 2 && o[1].gyro[2] == 0 && o[1].sampling == (int64_t)(guest_now / 5000000) + 1, "live ring: stale, synthetic again at the current tick");
    // The ring keeps only LIVE_RING samples: memory is bounded however long a source runs
    CHECK(g_hid_motion[0].count <= LIVE_RING, "live ring: bounded");
    dm_motion_clear_hid(0); h_hid_ImuDisable(); unsetenv("DM_IMU_NOISE"); imu_env_read();
    guest_now = 1000000000ull; motion_now = 1000000000ull; g_phone_mode = -1;
}

// The sampling numbers a game reads never go back and keep up with the clock, whatever the live source does: synthetic → live with a first sample stamped late, a player's
// GameController and HID streams with different latencies taking turns, a game polling faster than the source, a source going stale and coming back, the guest clock's lag
// changing mid-stream (a freeze), equal and out-of-order stamps. Each read checks: IMU answers and six-axis histories consecutive, ending at the clock's tick or above the last
// one, and the newest number never below the previous read's
typedef struct { int64_t imu_last, st_last; int ok_mono, ok_consec, ok_clock, ok_finite; } edge_watch;
static void edge_read(edge_watch *w) {
    TestImuSample o[16]; int k = h_hid_ImuSamples(o, 16, 0x20003);
    int64_t clock_tick = (int64_t)(guest_now / 5000000) + 1;
    if (k <= 0) { w->ok_consec = 0; return; }
    for (int i = 1; i < k; i++) if (o[i].sampling != o[i - 1].sampling + 1) w->ok_consec = 0;
    for (int i = 0; i < k; i++) for (int a = 0; a < 3; a++) if (!isfinite(o[i].acc[a]) || !isfinite(o[i].gyro[a])) w->ok_finite = 0;
    if (o[k - 1].sampling < w->imu_last) w->ok_mono = 0;
    if (o[k - 1].sampling < clock_tick) w->ok_clock = 0;
    w->imu_last = o[k - 1].sampling;
    SixAxisState st[4]; uint32_t hh = 0x3;
    if (h_hid_SixStates(st, 4, &hh) != 4 || st[1].sampling != st[0].sampling - 1) w->ok_consec = 0;
    if (st[0].sampling < w->st_last) w->ok_mono = 0;
    if (st[0].sampling < clock_tick - 1) w->ok_clock = 0;
    w->st_last = st[0].sampling;
}
static void edge_clocks(uint64_t t) { motion_now = t; guest_now = t - (atomic_load(&g_test_lag)); }
static void t_live_edges(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; setenv("DM_IMU_NOISE", "0", 1); imu_env_read();
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    dm_motion_clear(0); dm_motion_clear_hid(0); hwm_clear();
    edge_watch w = {0, 0, 1, 1, 1, 1};
    float a[3] = {0, 0, -1}, w0[3] = {0, 0, 1};
    uint64_t t = 200000000000ull; atomic_store(&g_test_lag, 0);
    // synthetic, then a first live sample stamped 15 ms (3 ticks) late
    for (int i = 0; i < 10; i++) { edge_clocks(t += 1000000); edge_read(&w); }
    dm_motion_set_hid(0, a, w0, t - 15000000); edge_read(&w);
    for (int i = 0; i < 20; i++) { edge_clocks(t += 4000000); dm_motion_set_hid(0, a, w0, t - 15000000); edge_read(&w); }
    CHECK(w.ok_mono && w.ok_consec && w.ok_clock, "edges: synthetic to live with a late first sample, numbers never go back");
    // GameController (2 ms late) and HID (20 ms late) streams of player 1 taking turns
    for (int i = 0; i < 40; i++) {
        edge_clocks(t += 8000000);
        if (i % 10 < 5) dm_motion_set(0, a, w0); else dm_motion_clear(0);
        dm_motion_set_hid(0, a, w0, t - 20000000); edge_read(&w);
    }
    CHECK(w.ok_mono && w.ok_consec && w.ok_clock, "edges: GameController and HID streams with different latencies taking turns");
    dm_motion_clear(0);
    // polling every 1 ms against a 100 Hz source: the numbers follow the clock, not the source
    int64_t first = w.imu_last;
    for (int i = 0; i < 100; i++) { edge_clocks(t += 1000000); if (i % 10 == 0) dm_motion_set_hid(0, a, w0, t - 2000000); edge_read(&w); }
    CHECK(w.ok_mono && w.ok_clock && w.imu_last - first >= 19, "edges: a game polling faster than its source reads numbers that keep up with the clock");
    // live → stale (no samples for 400 ms) → live again
    for (int i = 0; i < 100; i++) { edge_clocks(t += 4000000); edge_read(&w); }
    for (int i = 0; i < 10; i++) { edge_clocks(t += 4000000); dm_motion_set_hid(0, a, w0, t - 10000000); edge_read(&w); }
    CHECK(w.ok_mono && w.ok_consec && w.ok_clock, "edges: live, stale, live again");
    // the guest clock frozen for 50 ms (its lag grows), samples arriving meanwhile, then running again
    uint64_t frozen = guest_now;
    for (int i = 0; i < 10; i++) { motion_now = (t += 5000000); dm_motion_set_hid(0, a, w0, t - 3000000); edge_read(&w); }
    atomic_store(&g_test_lag, motion_now - frozen);
    for (int i = 0; i < 20; i++) { edge_clocks(t += 4000000); dm_motion_set_hid(0, a, w0, t - 3000000); edge_read(&w); }
    CHECK(w.ok_mono && w.ok_consec && w.ok_clock && w.ok_finite, "edges: a lag change mid-stream (a freeze) keeps the numbers going");
    // equal and out-of-order stamps: dropped, nothing goes back
    edge_clocks(t += 4000000); uint64_t st0 = t - 2000000;
    dm_motion_set_hid(0, a, w0, st0); dm_motion_set_hid(0, a, w0, st0); dm_motion_set_hid(0, a, w0, st0 - 1000000); edge_read(&w);
    edge_clocks(t += 4000000); dm_motion_set_hid(0, a, w0, t - 1000000); edge_read(&w);
    CHECK(w.ok_mono && w.ok_consec && w.ok_clock && w.ok_finite, "edges: equal and out-of-order stamps");
    // the direction between two samples is a rotation (normalized lerp): orthonormal rows
    {
        motion_sample r2[2] = {{.t = 0, .dir = {1, 0, 0, 0, 1, 0, 0, 0, 1}}, {.t = 10, .dir = {0, 1, 0, -1, 0, 0, 0, 0, 1}}}, o2;
        live_at(r2, 2, 5, &o2);
        float n0 = o2.dir[0] * o2.dir[0] + o2.dir[1] * o2.dir[1] + o2.dir[2] * o2.dir[2], d01 = o2.dir[0] * o2.dir[3] + o2.dir[1] * o2.dir[4] + o2.dir[2] * o2.dir[5];
        CHECK(fabsf(n0 - 1) < 1e-4f && fabsf(d01) < 1e-4f && fabsf(o2.dir[0] - 0.7071f) < 1e-3f && fabsf(o2.dir[1] - 0.7071f) < 1e-3f, "edges: the direction halfway between a quarter turn is the eighth turn, a rotation");
    }
    {   // half a turn apart (the blend vanishes) or 60 ms apart: the nearer sample's direction, a rotation
        motion_sample r3[2] = {{.t = 0, .dir = {1, 0, 0, 0, 1, 0, 0, 0, 1}}, {.t = 10, .dir = {-1, 0, 0, 0, -1, 0, 0, 0, 1}}}, o3;
        live_at(r3, 2, 4, &o3); CHECK(o3.dir[0] == 1 && o3.dir[4] == 1 && o3.dir[8] == 1, "edges: half a turn apart, the nearer direction (the earlier one)");
        live_at(r3, 2, 6, &o3); CHECK(o3.dir[0] == -1 && o3.dir[4] == -1, "edges: and the later one past halfway");
        motion_sample r4[2] = {{.t = 0, .dir = {1, 0, 0, 0, 1, 0, 0, 0, 1}}, {.t = 60000000, .dir = {0, 1, 0, -1, 0, 0, 0, 0, 1}}};
        live_at(r4, 2, 20000000, &o3); CHECK(o3.dir[0] == 1 && o3.dir[1] == 0, "edges: samples 60 ms apart: no blend, the nearer direction");
    }
    {   // the clock going back by more than a second (a reset): the marks start again from it instead of pinning the old numbers
        uint64_t was = guest_now;
        guest_now += 10000000000ull; edge_read(&w);
        guest_now = was; TestImuSample q[2];
        CHECK(h_hid_ImuSamples(q, 2, 0x20003) == 2 && q[1].sampling == (int64_t)(guest_now / 5000000) + 1, "edges: the clock 10 s back: the IMU numbers follow it");
        SixAxisState st5; uint32_t h5 = 0x3; CHECK(h_hid_SixStates(&st5, 1, &h5) == 1 && st5.sampling == (int64_t)(guest_now / 5000000), "edges: and the six-axis history's");
        guest_now += 3000000; CHECK(h_hid_ImuSamples(q, 2, 0x20003) == 2 && q[1].sampling == (int64_t)(guest_now / 5000000) + 1, "edges: then they follow it on");
        TestImuSample q2[2]; guest_now -= 500000000; CHECK(h_hid_ImuSamples(q2, 2, 0x20003) == 2 && q2[1].sampling == q[1].sampling, "edges: back by half a second only: held at the mark");
    }
    atomic_store(&g_test_lag, 0); dm_motion_clear_hid(0); h_hid_ImuDisable(); unsetenv("DM_IMU_NOISE"); imu_env_read();
    guest_now = 1000000000ull; motion_now = 1000000000ull; g_phone_mode = -1;
}

// What the real-controller session showed (Joy-Con 2 pair, DualSense): a first all-zero sample is no reading; a GameController's gyro offset is learned at rest and taken off;
// LoadSixAxisSensorCalibrationParameter claims a zero bias only for a sensor whose offset is taken off
static void t_live_rest(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; hwm_clear();
    uint64_t t = 300000000000ull; motion_now = guest_now = t;
    dm_motion_clear(0); dm_motion_clear_hid(0);
    float z[3] = {0, 0, 0}, a[3] = {0, 0, -1}, off[3] = {0.006f, 0.0035f, -0.0115f};
    unsigned before = g_motion[0].count; dm_motion_set(0, z, z); CHECK(g_motion[0].count == before && !motion_pick(0, NULL), "session: an all-zero sample is dropped");
    uint8_t cal[0x744]; uint32_t h = 0x3; memset(cal, 0xAB, sizeof cal);
    dm_motion_set(0, a, off);
    CHECK(h_hid_SixCalLoad(cal, &h) == RES_SIX_CAL_NONE && cal[0] == 0 && cal[0x743] == 0, "session: a GameController with its offset not learned: no stored calibration (the buffer zeroed)");
    for (int i = 0; i < 150; i++) { motion_now = guest_now = (t += 15000000); dm_motion_set(0, a, off); }
    CHECK(g_motion[0].rest.have, "session: the GameController's offset learned at rest (two agreeing seconds)");
    for (int i = 0; i < 60; i++) { motion_now = guest_now = (t += 15000000); dm_motion_set(0, a, off); }   // past the ramp
    SixAxisState st; CHECK(six_states(&st, 1, h) == 1 && fabsf(st.gyro[0]) < 1e-4f && fabsf(st.gyro[2]) < 1e-4f, "session: and taken off its six-axis state");
    // a gap of 150 ms breaks the rest window; a stale stream forgets the offset
    unsigned n_before = g_motion[0].rest.n; motion_now = guest_now = (t += 150000000); dm_motion_set(0, a, off);
    CHECK(g_motion[0].rest.n <= 1 && n_before >= 1 && g_motion[0].rest.have, "session: a gap starts the rest window again, the offset kept");
    motion_now = guest_now = (t += MOTION_STALE_NS + 1); dm_motion_set(0, a, off);
    CHECK(!g_motion[0].rest.have, "session: a stale stream forgets the offset");
    for (int i = 0; i < 150; i++) { motion_now = guest_now = (t += 15000000); dm_motion_set(0, a, off); }
    memset(cal, 0xAB, sizeof cal); CHECK(h_hid_SixCalLoad(cal, &h) == 0 && cal[0] == 0 && cal[0x743] == 0, "session: then a zero bias");
    // a later all-zero sample on a fresh stream is a reading (a free fall), kept
    unsigned c0 = g_motion[0].count; motion_now = guest_now = (t += 15000000); dm_motion_set(0, z, z);
    CHECK(g_motion[0].count == c0 + 1 || g_motion[0].count == LIVE_RING, "session: zeros on a live stream are kept (free fall)");
    dm_motion_clear(0);
    CHECK(!g_motion[0].rest.have, "session: a controller leaving forgets the offset (another may take the player)");
    dm_motion_set_hid(0, a, off, t); CHECK(h_hid_SixCalLoad(cal, &h) == 0, "session: a HID stream (its front end takes the offset off): zero bias");
    dm_motion_clear_hid(0); CHECK(h_hid_SixCalLoad(cal, &h) == 0, "session: no live source: zero bias");
    {   // DM_IMU_AXES: the IMU samples' axes permuted, rotation times the map's determinant
        setenv("DM_IMU_NOISE", "0", 1); setenv("DM_IMU_AXES", "y,-x,z", 1); imu_env_read();
        float tilt[3] = {0.5f, 0, -0.8660254f}, turn[3] = {0, 0, 3.14159265f}; uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
        motion_now = guest_now = (t += 5000000); dm_motion_set_hid(0, tilt, turn, t);
        TestImuSample q[1];
        CHECK(h_hid_ImuSamples(q, 1, 0x20003) == 1 && fabsf(q[0].acc[1] - 0.5f * 9.80665f) < 1e-3f && fabsf(q[0].acc[0]) < 1e-3f && fabsf(q[0].gyro[2] + 3.14159265f) < 1e-3f,
              "imu axes: y,-x,z puts -x on y (+4.9 m/s2 there) and keeps the turn about z");
        setenv("DM_IMU_AXES", "y,x,z", 1); imu_env_read();
        CHECK(h_hid_ImuSamples(q, 1, 0x20003) == 1 && fabsf(q[0].gyro[2] - 3.14159265f) < 1e-3f, "imu axes: a mirror (y,x,z) turns the rotation's sign, so it stays a proper rotation");
        unsetenv("DM_IMU_AXES"); unsetenv("DM_IMU_NOISE"); imu_env_read(); h_hid_ImuDisable(); dm_motion_clear_hid(0);
    }
    guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// A single Joy-Con the game is shown as a pair (Switch Sports Resort supports Handheld | JoyDual): both pair handles read that Joy-Con's own stream (upright, a pair's frame), not
// the merged pad stream (a sideways Joy-Con's frame); shown as full key it reads the merged stream; a right Joy-Con split as JoyRight reads its own
static void t_single_joy_as_pair(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; hwm_clear(); setenv("DM_IMU_NOISE", "0", 1); imu_env_read();
    uint64_t t = 400000000000ull; motion_now = guest_now = t;
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    dm_joy_attach(0, 2);   // the right Joy-Con alone
    float a[3] = {0, 0, -1}, side[3] = {0.5f, 0, 0}, own[3] = {0, 0.7f, 0};
    dm_motion_set_hid(0, a, side, t); dm_motion_set_joy(0, 1, a, own, t);
    TestImuSample q[1];
    h_hid_SetStyles(STYLE_HANDHELD | STYLE_JOYDUAL);
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f && fabsf(q[0].gyro[0]) < 1e-4f, "single Joy-Con as a pair: device 0 reads the Joy-Con's own stream");
    CHECK(h_hid_ImuSamples(q, 1, 0x10005) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f, "and device 1 too");
    h_hid_SetStyles(STYLE_FULLKEY);
    CHECK(h_hid_ImuSamples(q, 1, 0x20003) == 1 && fabsf(q[0].gyro[0] + 0.5f) < 1e-4f, "shown as full key: the merged stream (a sideways Joy-Con)");
    h_hid_SetStyles(STYLE_FULLKEY | STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYRIGHT && h_hid_ImuSamples(q, 1, 0x10007) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f, "a game with JoyRight: its own stream, as before");
    unsetenv("DM_IMU_NOISE"); imu_env_read();
    {   // interpolated live ticks are untouched; held ones (past the newest sample) get a dither under the real floor, so no two ticks in a row are alike
        dm_motion_clear_joy(0, 1); float w1[3] = {0, 0.7f, 0}, w2[3] = {0, 0.8f, 0};
        motion_now = guest_now = (t += 1000000000ull); dm_motion_set_joy(0, 1, a, w1, t - 20000000); dm_motion_set_joy(0, 1, a, w2, t - 10000000);
        TestImuSample r[4]; CHECK(h_hid_ImuSamples(r, 4, 0x10007) == 4, "dither: four ticks");
        // ticks at t-15, -10 (the newest sample), -5, 0 ms: the first is interpolated exactly, the newest-sample tick and those after it are held and dithered
        CHECK(fabsf(r[0].gyro[1] + 0.75f) < 1e-6f, "dither: an interpolated tick is the controller's own value, untouched");
        int alike = 0; for (int i = 1; i < 4; i++) alike |= !memcmp(&r[i].gyro, &r[i - 1].gyro, sizeof r[i].gyro) || !memcmp(&r[i].acc, &r[i - 1].acc, sizeof r[i].acc);   // NOLINT(bugprone-suspicious-memory-comparison): held ticks must differ in their bits (the dither)
        CHECK(!alike && fabsf(r[3].gyro[1] + 0.8f) < 1e-3f && fabsf(r[3].acc[2] - 9.80665f) < 1e-3f, "dither: held ticks differ from each other, and stay at the held value");
    }
    dm_motion_clear_joy(0, 1); dm_motion_clear_hid(0); dm_joy_attach(0, 0); h_hid_SetStyles(0xffffffffu); h_hid_ImuDisable(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// An intact pair whose one half pauses (a Joy-Con 2 skipping reports past the stale time): that half's handle lies flat, not the pad's merged stream (a sideways frame); a pad
// whose Joy-Cons never reported their own motion still gets the merged one
static void t_pair_half_pause(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; hwm_clear(); setenv("DM_IMU_NOISE", "0", 1); imu_env_read();
    uint64_t t = 800000000000ull; motion_now = guest_now = t;
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    h_hid_SetStyles(STYLE_HANDHELD | STYLE_JOYDUAL);
    float a[3] = {0, 0, -1}, wl[3] = {0, 0.3f, 0}, wr[3] = {0, 0.7f, 0}, side[3] = {0.5f, 0, 0};
    TestImuSample q[1];
    dm_joy_attach(0, 3); dm_motion_set_joy(0, 0, a, wl, t); dm_motion_set_joy(0, 1, a, wr, t); dm_motion_set_hid(0, a, side, t);
    motion_now = guest_now = (t += 400000000ull);   // 400 ms on: the right one and the merged stream go on, the left one paused
    dm_motion_set_joy(0, 1, a, wr, t); dm_motion_set_hid(0, a, side, t);
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[0]) < 1e-4f && fabsf(q[0].gyro[1]) < 1e-4f, "paused half: flat, not the merged stream's sideways frame");
    CHECK(h_hid_ImuSamples(q, 1, 0x10005) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f, "paused half: the other half keeps its own");
    for (int i = 0; i < 50; i++) { motion_now = guest_now = (t += 100000000ull); dm_motion_set_joy(0, 1, a, wr, t); dm_motion_set_hid(0, a, side, t); }   // 5 s more
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[0]) < 1e-4f && fabsf(q[0].gyro[1]) < 1e-4f, "paused half: still flat after 5 s, no cliff to the merged stream");
    dm_motion_set_joy(0, 0, a, wl, t);
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[1] + 0.3f) < 1e-4f, "paused half: its own again once it reports");
    dm_joy_attach(0, 1); motion_now = guest_now = (t += 1000000);   // the right one detached: the left alone (no single style, shown as a pair), its own stream on both handles
    dm_motion_set_joy(0, 0, a, wl, t); dm_motion_set_hid(0, a, side, t);
    CHECK(h_hid_ImuSamples(q, 1, 0x10005) == 1 && fabsf(q[0].gyro[0]) < 1e-4f, "a detached half: not the merged stream either (the pair lost it: flat)");
    dm_joy_attach(0, 0); dm_motion_clear_joy(0, 0); dm_motion_clear_joy(0, 1);
    dm_joy_attach(0, 3); motion_now = guest_now = (t += 1000000);   // Joy-Cons whose controller gives no per-Joy-Con motion: the merged stream
    dm_motion_set_hid(0, a, side, t);
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[0] + 0.5f) < 1e-4f, "no per-Joy-Con motion at all: the merged stream, as before");
    dm_joy_attach(0, 0); dm_motion_clear_hid(0); unsetenv("DM_IMU_NOISE"); imu_env_read();
    h_hid_SetStyles(0xffffffffu); h_hid_ImuDisable(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// Playout delay (DM_IMU_DELAY, motion_lag): a live stream at 33 Hz (Joy-Con 2: sample times from the controller's clock, arrivals up to 4 ms late) or 67 Hz (GameController:
// sample times are the jittered arrivals). The signal is a ramp of the gyro (1 rad/s per second of sample time), so a tick reads its data time: exactly the ramp at its time
// minus the delay when it lies between two real samples, less when it holds one. The game reads 16 ticks every 16.7 ms and takes each tick once (by sampling number), as the
// fusion does
typedef struct { unsigned total, held, bad_seq, back, jump; uint64_t delay_min, delay_max; } delay_stats;
static uint32_t delay_rng(uint32_t *x) { *x = *x * 1664525u + 1013904223u; return *x >> 8; }
static uint64_t applied_delay(tick_hwm *w, uint32_t h) { int at = hwm_slot(w, h); return at < 0 ? 0 : atomic_load(&w->delay[at]); }
// delays: the DM_IMU_DELAY values to switch through, one per segment of seg_s seconds ("" for auto); counts the ticks after the first settle_s of each segment
static delay_stats live_delay_run(double hz, int joy_clock, const char *const *delays, int nd, double seg_s, double settle_s, uint64_t t0) {
    delay_stats st = {0, 0, 0, 0, 0, ~0ull, 0};
    const uint64_t period = (uint64_t)(1e9 / hz), jitter = 4000000, frame = 16666667, seg_ns = (uint64_t)(seg_s * 1e9);
    uint32_t rng = 12345; uint64_t stamp = t0, arr = t0 + (joy_clock ? delay_rng(&rng) % jitter : 0), nf = t0 + frame;
    if (!joy_clock) stamp = arr;
    dm_motion_clear_hid(0); hwm_clear();
    float a[3] = {0, 0, -1};
    int64_t last = 0; int seg = -1; double prev_data = -1; int prev_interp = 0;
    for (uint64_t t = t0; t < t0 + (uint64_t)nd * seg_ns; t += 500000) {
        int now_seg = (int)((t - t0) / seg_ns);
        if (now_seg >= nd) break;   // the loop's bound already ends at the last segment; said here so that delays[] is never read past it
        if (now_seg != seg) { seg = now_seg; if (*delays[seg]) setenv("DM_IMU_DELAY", delays[seg], 1); else unsetenv("DM_IMU_DELAY"); imu_env_read(); }
        motion_now = guest_now = t;
        while (arr <= t) {
            float w[3] = {0, (float)((double)(stamp - t0) / 1e9), 0}; dm_motion_set_hid(0, a, w, stamp);
            uint64_t nominal = t0 + (uint64_t)((stamp - t0 + period / 2) / period + 1) * period, late = delay_rng(&rng) % jitter;
            if (joy_clock) { stamp = nominal; arr = nominal + late; } else { stamp = arr = nominal + late; }
        }
        if (t < nf) continue;
        nf += frame;
        TestImuSample q[16]; int k = h_hid_ImuSamples(q, 16, 0x20003);
        uint64_t d = applied_delay(&g_hwm_imu, 0x20003);
        for (int i = 0; i < k; i++) {
            if (q[i].sampling <= last) continue;
            if (last && q[i].sampling != last + 1) st.bad_seq++;
            last = q[i].sampling;
            uint64_t tau = (uint64_t)(q[i].sampling - 1) * SIX_PERIOD_NS;
            double data = -q[i].gyro[1], expect = ((double)(tau - d) - (double)t0) / 1e9;
            int interp = fabs(data - expect) < 2e-5;
            if (prev_data >= 0 && data < prev_data - 2e-5) st.back++;   // the data a game takes never goes back (replayed)
            if (prev_data >= 0 && interp && prev_interp && data - prev_data > 0.006) st.jump++;   // nor skips ahead: 5 ms a tick, 5% more while the delay settles
            prev_data = data; prev_interp = interp;
            if (tau < t0 + (uint64_t)seg * seg_ns + (uint64_t)(settle_s * 1e9)) continue;
            st.total++; if (!interp) st.held++;
            if (d < st.delay_min) st.delay_min = d;
            if (d > st.delay_max) st.delay_max = d;
        }
    }
    dm_motion_clear_hid(0);
    return st;
}
static void t_live_delay(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; setenv("DM_IMU_NOISE", "0", 1);
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    char what[160];
    static const double rates[2] = {33, 67};
    for (int ri = 0; ri < 2; ri++) {
        const char *autod[] = {""};
        delay_stats st = live_delay_run(rates[ri], ri == 0, autod, 1, 3, 1, 700000000000ull + (uint64_t)ri * 10000000000ull);
        snprintf(what, sizeof what, "delay auto at %.0f Hz: %u of %u ticks held (under 2%%), the rest exactly between their two samples", rates[ri], st.held, st.total);
        CHECK(st.total > 350 && st.held * 50 < st.total, what);
        snprintf(what, sizeof what, "delay auto at %.0f Hz: %.3f..%.3f ms, about one sample interval, at most 40", rates[ri], st.delay_min / 1e6, st.delay_max / 1e6);
        CHECK(st.delay_min >= (uint64_t)(1e9 / rates[ri]) && st.delay_max <= 40000000ull && st.delay_max <= (uint64_t)(1e9 / rates[ri]) + 4500000ull, what);   // the spacing, the 4 ms jitter, the test's 0.5 ms step
        CHECK(!st.bad_seq && !st.back && !st.jump, "delay auto: the ticks contiguous, their data never replayed nor skipped (the delay slews in from the stream's start)");
        const char *off[] = {"0"};
        delay_stats so = live_delay_run(rates[ri], ri == 0, off, 1, 1, 0.5, 720000000000ull + (uint64_t)ri * 10000000000ull);
        snprintf(what, sizeof what, "DM_IMU_DELAY=0 at %.0f Hz: read at the present, %u of %u ticks hold the newest sample (the staircase)", rates[ri], so.held, so.total);
        CHECK(so.held * 3 > so.total, what);
    }
    const char *fixed[] = {"40"};
    delay_stats sf = live_delay_run(33, 1, fixed, 1, 1, 0.5, 740000000000ull);
    snprintf(what, sizeof what, "DM_IMU_DELAY=40: every tick reads the signal 40 ms late (%u of %u)", sf.total - sf.held, sf.total);
    CHECK(sf.total > 50 && !sf.held && sf.delay_min == 40000000ull, what);
    const char *sw[] = {"", "0", "40", "", "12"};
    delay_stats ss = live_delay_run(67, 0, sw, 5, 1, 0.9, 760000000000ull);
    CHECK(ss.total > 50 && !ss.bad_seq, "switching the delay (auto, 0, 40, auto, 12) keeps the sampling numbers contiguous, never back");
    CHECK(!ss.back && !ss.jump, "switching the delay: the data a game takes never goes back nor jumps ahead (slewed at 5%)");
    snprintf(what, sizeof what, "switching the delay: slewed to the last setting within its second (%.1f ms)", applied_delay(&g_hwm_imu, 0x20003) / 1e6);
    CHECK(applied_delay(&g_hwm_imu, 0x20003) == 12000000ull, what);
    setenv("DM_IMU_DELAY", "0", 1); unsetenv("DM_IMU_NOISE"); imu_env_read();
    h_hid_ImuDisable(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}
// A stream swapped behind a handle (a one-player game: player 2's controller takes over from player 1's, motion_pick) with a different delay (33 Hz Joy-Con-like, then 67 Hz),
// the game reading on through the swap, or pausing its reads for just under or just over LIVE_DELAY_IDLE_NS (1 s): the data it takes never goes back, and while it reads on,
// never jumps ahead (the delay slews from 34 to 17 ms)
static void swap_run(double pause_s, delay_stats *st) {
    const uint64_t t0 = 820000000000ull + (uint64_t)(pause_s * 1e10), frame = 16666667, swap = t0 + 2000000000ull, pause_end = swap + (uint64_t)(pause_s * 1e9), end = pause_end + 1000000000ull;
    dm_motion_clear_hid(0); dm_motion_clear_hid(1); hwm_clear();
    float a[3] = {0, 0, -1};
    uint32_t rng = 777; uint64_t next = t0, nf = t0 + frame, prev_d = 0, prev_t = 0; int64_t last = 0; double prev_data = -1;
    for (uint64_t t = t0; t < end; t += 500000) {
        motion_now = guest_now = t;
        if (t >= next) {   // the sample's time: up to 4 ms before now (its transport)
            uint64_t stamp = t - delay_rng(&rng) % 4000000; float w[3] = {0, (float)((double)(int64_t)(stamp - t0) / 1e9), 0};
            dm_motion_set_hid(t < swap ? 0 : 1, a, w, stamp); next += t < swap ? 30303030ull : 14925373ull;
        }
        if (t < nf) continue;
        nf += frame;
        if (t >= swap && t < pause_end) continue;   // the game reads nothing
        TestImuSample q[16]; int k = h_hid_ImuSamples(q, 16, 0x20003);
        uint64_t d = applied_delay(&g_hwm_imu, 0x20003);
        // the delay moves at most 5% of the time since the last read (a read after more than 1 s takes its target at once)
        if (prev_t && t - prev_t <= 1000000000ull && (d > prev_d ? d - prev_d : prev_d - d) > (uint64_t)((double)(t - prev_t) * 0.05) + 1000) st->jump++;
        if (d < st->delay_min) st->delay_min = d;
        if (d > st->delay_max) st->delay_max = d;
        prev_d = d; prev_t = t;
        for (int i = 0; i < k; i++) {
            if (q[i].sampling <= last) continue;
            last = q[i].sampling;
            if (-q[i].gyro[1] < prev_data - 2e-5) st->back++;
            prev_data = -q[i].gyro[1]; st->total++;
        }
    }
    dm_motion_clear_hid(0); dm_motion_clear_hid(1);
}
static void t_live_delay_swap(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; setenv("DM_IMU_NOISE", "0", 1); unsetenv("DM_IMU_DELAY"); imu_env_read();
    uint32_t ids_was = atomic_load(&g_ids_supported);
    ids((const uint32_t[]){0, NPAD_HANDHELD}, 2); dm_pad_players(0x3);
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    static const double pauses[3] = {0, 0.99, 1.01};
    for (int i = 0; i < 3; i++) {
        delay_stats st = {0, 0, 0, 0, 0, ~0ull, 0}; swap_run(pauses[i], &st);
        char what[200]; snprintf(what, sizeof what, "stream swapped behind the handle, reads paused %.2f s: the data never goes back (%u), the delay (%.1f..%.1f ms) slewed between reads (%u jumps)",
                                 pauses[i], st.back, st.delay_min / 1e6, st.delay_max / 1e6, st.jump);
        CHECK(st.total > 100 && !st.back && !st.jump && st.delay_max > 30000000ull && applied_delay(&g_hwm_imu, 0x20003) < 20000000ull, what);
    }
    dm_pad_players(1); atomic_store(&g_ids_supported, ids_was);
    setenv("DM_IMU_DELAY", "0", 1); unsetenv("DM_IMU_NOISE"); imu_env_read();
    h_hid_ImuDisable(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// The IMU conversion end to end, as the SDK's fusion takes it (UpdateSensorFusion feeds nn::imu the sample's acceleration, at +0x10, negated and its angular velocity, at +0x1c, as it is):
// a controller lying still, then tilted slowly about x (30 deg/s for 1.5 s), then still again. Integrating the fusion's angular velocity turns the first acceleration into the last
// one (no drift: the gyro and the accelerometer agree in axes, sign and scale), and the still stretches carry no rotation. DM_IMU_GYRO_SIGN=-1 (the other sign) shows as drift
static double imu_conversion_drift(int *still_ok) {
    hwm_clear(); dm_motion_clear_hid(0);
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    const uint64_t t0 = 840000000000ull, period = 15000000;   // a 67 Hz controller
    const double w = 30 * M_PI / 180, tilt0 = 1.0, tilt1 = 2.5, end = 3.5;
    uint64_t next = t0, nf = t0 + 16666667; int64_t last = 0; int have = 0; double f[3] = {0}, f_end[3] = {0};
    *still_ok = 1;
    for (uint64_t t = t0; t < t0 + (uint64_t)(end * 1e9); t += 500000) {
        motion_now = guest_now = t;
        if (t >= next) {
            double s = (double)(t - t0) / 1e9, th = s < tilt0 ? 0 : s < tilt1 ? w * (s - tilt0) : w * (tilt1 - tilt0);
            float acc[3] = {0, (float)-sin(th), (float)-cos(th)}, rot[3] = {s >= tilt0 && s < tilt1 ? (float)w : 0, 0, 0};
            dm_motion_set_hid(0, acc, rot, t); next += period;
        }
        if (t < nf) continue;
        nf += 16666667;
        TestImuSample q[16]; int k = h_hid_ImuSamples(q, 16, 0x20003);
        for (int i = 0; i < k; i++) {
            if (q[i].sampling <= last) continue;
            last = q[i].sampling;
            double a[3] = {q[i].acc[0], q[i].acc[1], q[i].acc[2]}, n = sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2]);
            double om[3] = {q[i].gyro[0], q[i].gyro[1], q[i].gyro[2]};   // what nn::imu gets: the angular velocity as it is (its acceleration is the sample's negated)
            for (int j = 0; j < 3; j++) a[j] = -a[j];
            double tick_s = (double)((uint64_t)(q[i].sampling - 1) * SIX_PERIOD_NS - t0) / 1e9;
            if ((tick_s > 0.3 && tick_s < tilt0 - 0.1) || tick_s > tilt1 + 0.3) *still_ok &= fabs(om[0]) < 1e-3 && fabs(om[1]) < 1e-3 && fabs(om[2]) < 1e-3;
            if (!have) { for (int j = 0; j < 3; j++) f[j] = a[j] / n; have = 1; continue; }
            double dt = q[i].delta_ns / 1e9, c[3] = {f[1] * om[2] - f[2] * om[1], f[2] * om[0] - f[0] * om[2], f[0] * om[1] - f[1] * om[0]};   // a world-fixed vector in the body: f' = f x w
            for (int j = 0; j < 3; j++) f[j] += c[j] * dt;
            double fn = sqrt(f[0] * f[0] + f[1] * f[1] + f[2] * f[2]); for (int j = 0; j < 3; j++) f[j] /= fn;
            for (int j = 0; j < 3; j++) f_end[j] = a[j] / n;
        }
    }
    dm_motion_clear_hid(0); h_hid_ImuDisable();
    double dot = f[0] * f_end[0] + f[1] * f_end[1] + f[2] * f_end[2];
    return acos(dot > 1 ? 1 : dot < -1 ? -1 : dot) * 180 / M_PI;
}
static void t_imu_conversion(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; unsetenv("DM_IMU_NOISE"); unsetenv("DM_IMU_DELAY"); unsetenv("DM_IMU_ACC_SIGN"); unsetenv("DM_IMU_GYRO_SIGN"); imu_env_read();
    int still_ok; double drift = imu_conversion_drift(&still_ok);
    char what[160]; snprintf(what, sizeof what, "IMU conversion: a 45 degree tilt integrated from the fusion's gyro ends on the accelerometer's (drift %.2f deg)", drift);
    CHECK(drift < 1.0, what);
    CHECK(still_ok, "IMU conversion: the still stretches carry no rotation");
    setenv("DM_IMU_GYRO_SIGN", "-1", 1); imu_env_read();
    double flipped = imu_conversion_drift(&still_ok);
    snprintf(what, sizeof what, "IMU conversion: the other gyro sign shows as drift (%.0f deg)", flipped);
    CHECK(flipped > 60, what);
    setenv("DM_IMU_ACC_SIGN", "-1", 1); setenv("DM_IMU_GYRO_SIGN", "-1", 1); setenv("DM_IMU_DELAY", "0", 1); imu_env_read();   // main's for the rest
    guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// The six-axis states path (GetSixAxisSensorStates) reads the newest state each frame: no delay by default (DM_SIX_DELAY=0), only the IMU path's; DM_SIX_DELAY sets its own
static void t_live_delay_paths(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; hwm_clear(); setenv("DM_IMU_NOISE", "0", 1);
    unsetenv("DM_IMU_DELAY"); unsetenv("DM_SIX_DELAY"); imu_env_read();
    CHECK(atomic_load(&g_live_delay_cfg[0]) == 0 && atomic_load(&g_live_delay_cfg[1]) == -1, "delay defaults: the states path none, the IMU path the stream's own");
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    uint64_t t0 = 780000000000ull; float a[3] = {0, 0, -1};
    for (int i = 0; i < 40; i++) { uint64_t t = t0 + (uint64_t)i * 30000000ull; motion_now = guest_now = t; float w[3] = {0, (float)(i * 0.03), 0}; dm_motion_set_hid(0, a, w, t); }
    motion_now = guest_now += 20000000;   // 20 ms after the newest sample (1.17 rad/s at its time)
    SixAxisState six[1]; TestImuSample q[1];
    const float rev = (float)(1 / (2 * M_PI));   // the states carry revolutions a second
    CHECK(six_states(six, 1, 0x20003) == 1 && fabsf(six[0].gyro[1] - 1.17f * rev) < 1e-5f, "states path: the newest sample, no delay");
    CHECK(h_hid_ImuSamples(q, 1, 0x20003) == 1 && q[0].gyro[1] > -1.17f + 1e-3f, "IMU path: delayed (data from before the newest sample)");
    setenv("DM_SIX_DELAY", "30", 1); setenv("DM_IMU_DELAY", "0", 1); imu_env_read(); hwm_clear();
    // 30 ms late: 10 ms before the newest sample, two thirds of the way from 1.14 to 1.17
    CHECK(six_states(six, 1, 0x20003) == 1 && fabsf(six[0].gyro[1] - 1.16f * rev) < 1e-4f, "DM_SIX_DELAY=30: the states path 30 ms late");
    CHECK(h_hid_ImuSamples(q, 1, 0x20003) == 1 && fabsf(q[0].gyro[1] + 1.17f) < 1e-4f, "DM_IMU_DELAY=0: the IMU path at the present (the newest sample)");
    setenv("DM_SIX_DELAY", "x", 1); imu_env_read();
    CHECK(atomic_load(&g_live_delay_cfg[0]) == 0, "DM_SIX_DELAY not a number: none, with a log line");
    unsetenv("DM_SIX_DELAY"); setenv("DM_IMU_DELAY", "0", 1); unsetenv("DM_IMU_NOISE"); imu_env_read();
    dm_motion_clear_hid(0); h_hid_ImuDisable(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}
// A frozen or DM_DETCLOCK guest clock maps every sample to one time: the answers carry the newest sample, not the oldest, whatever the delay
static void t_live_pinned(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; hwm_clear(); setenv("DM_IMU_NOISE", "0", 1); unsetenv("DM_IMU_DELAY"); imu_env_read();
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    uint64_t t0 = 790000000000ull; float a[3] = {0, 0, -1};
    for (int i = 0; i < 20; i++) { uint64_t t = t0 + (uint64_t)i * 30000000ull; motion_now = guest_now = t; float w[3] = {0, (float)i, 0}; dm_motion_set_hid(0, a, w, t); }
    TestImuSample q[16]; h_hid_ImuSamples(q, 16, 0x20003);
    CHECK(applied_delay(&g_hwm_imu, 0x20003) > 0, "pinned: the delay was in use before the freeze");
    g_test_pinned = 1; motion_now += 10000000;   // the host goes on, the guest clock stays
    int k = h_hid_ImuSamples(q, 16, 0x20003), newest = 1;
    for (int i = 0; i < k; i++) newest &= fabsf(q[i].gyro[1] + 19.f) < 1e-4f;
    CHECK(k > 0 && newest, "pinned: every tick carries the newest sample, not the oldest");
    CHECK(applied_delay(&g_hwm_imu, 0x20003) == 0, "pinned: no delay");
    setenv("DM_IMU_DELAY", "40", 1); imu_env_read();
    k = h_hid_ImuSamples(q, 16, 0x20003); newest = 1;
    for (int i = 0; i < k; i++) newest &= fabsf(q[i].gyro[1] + 19.f) < 1e-4f;
    CHECK(k > 0 && newest, "pinned with DM_IMU_DELAY=40: still the newest sample");
    g_test_pinned = 0;
    setenv("DM_IMU_DELAY", "0", 1); unsetenv("DM_IMU_NOISE"); imu_env_read();
    dm_motion_clear_hid(0); h_hid_ImuDisable(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// Joy-Cons shown as a pair (Switch Sports Resort's styles: Handheld | JoyDual). A real pair is KIND_DUAL, each handle its own half; a pair that loses a half leaves the missing
// half's handle flat (no jump to the other controller); a pair in another slot of a one-player game (merged into player 1) also gives each handle its own half
static void t_pair_halves(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; hwm_clear(); setenv("DM_IMU_NOISE", "0", 1); imu_env_read();
    uint32_t ids_was = atomic_load(&g_ids_supported);
    uint64_t t = 600000000000ull; motion_now = guest_now = t;
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    h_hid_SetStyles(STYLE_HANDHELD | STYLE_JOYDUAL);
    float a[3] = {0, 0, -1}, wl[3] = {0, 0.3f, 0}, wr[3] = {0, 0.7f, 0};
    TestImuSample q[1];
    dm_joy_attach(0, 3); dm_motion_set_joy(0, 0, a, wl, t); dm_motion_set_joy(0, 1, a, wr, t);
    CHECK(npad_resolve(0).kind == KIND_DUAL, "a real L + R pair in a JoyDual game resolves as KIND_DUAL");
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[1] + 0.3f) < 1e-4f, "pair: device 0 reads the left Joy-Con");
    CHECK(h_hid_ImuSamples(q, 1, 0x10005) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f, "pair: device 1 reads the right Joy-Con");
    dm_joy_attach(0, 2);   // the left one goes away
    CHECK(h_hid_ImuSamples(q, 1, 0x10005) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f, "lost half: the right handle keeps its own Joy-Con");
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[1]) < 1e-4f && fabsf(q[0].acc[2] - 9.80665f) < 1e-3f, "lost half: the left handle lies flat, not the right Joy-Con's stream");
    dm_joy_attach(0, 0); dm_joy_attach(0, 2);   // a right Joy-Con alone from the start
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f, "single Joy-Con from the start: both handles read it again");
    dm_joy_attach(0, 0); dm_motion_clear_joy(0, 0); dm_motion_clear_joy(0, 1);
    // A one-player game with the pair on player 2: player 1 (no Joy-Cons) is shown as JoyDual, each handle reads its half
    ids((const uint32_t[]){0, NPAD_HANDHELD}, 2); dm_pad_players(0x3);
    dm_joy_attach(1, 3); dm_motion_set_joy(1, 0, a, wl, t); dm_motion_set_joy(1, 1, a, wr, t); dm_motion_set_hid(1, a, (float[3]){0.5f, 0, 0}, t);
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[1] + 0.3f) < 1e-4f && fabsf(q[0].gyro[0]) < 1e-4f, "merged pair: device 0 reads player 2's left Joy-Con");
    CHECK(h_hid_ImuSamples(q, 1, 0x10005) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f, "merged pair: device 1 reads its right Joy-Con");
    dm_joy_attach(1, 2);   // the left one goes away there too
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[1]) < 1e-4f && fabsf(q[0].gyro[0]) < 1e-4f, "merged pair that lost a half: the left handle lies flat");
    dm_joy_attach(1, 0); dm_joy_attach(1, 2);   // a single right Joy-Con in player 2's slot: both handles read it, not the sideways merged stream
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f && fabsf(q[0].gyro[0]) < 1e-4f, "merged single Joy-Con: its own stream (the upright frame), not the merged one");
    dm_joy_attach(1, 0); dm_motion_clear_joy(1, 0); dm_motion_clear_joy(1, 1); dm_motion_clear_hid(1);
    dm_pad_players(1); atomic_store(&g_ids_supported, ids_was);
    unsetenv("DM_IMU_NOISE"); imu_env_read();
    h_hid_SetStyles(0xffffffffu); h_hid_ImuDisable(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// IsSixAxisSensorAtRest queries the same per-handle stream as GetSixAxisSensorStates / GetNpadImuSamples: split halves, independent pair halves, paused or detached halves,
// merged 1P pairs, disconnected handles and player 1's shake eligibility.
static void t_six_rest_joycon(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; hwm_clear();
    uint32_t ids_was = atomic_load(&g_ids_supported);
    atomic_store(&g_shake_t0, 0); atomic_store(&g_shake_end, 0);
    uint64_t t = 900000000000ull; motion_now = guest_now = t;
    const uint32_t no1 = NPAD_NO1, fk = 0x3, jd_l = 0x5, jd_r = 0x10005, jl = 0x6, jr = 0x10107, con = 0x13;
    float a[3] = {0, 0, -1}, zero[3] = {0, 0, 0}, turn[3] = {0, 1, 0}, side[3] = {1, 0, 0};

    // Null, console and disconnected handles report at rest even while player 1 is turning.
    h_hid_SetStyles(0xffffffffu);
    dm_motion_set(0, a, turn);
    CHECK(h_hid_SixRest(NULL), "six rest: null handle is at rest");
    CHECK(!h_hid_SixRest(&fk), "six rest: connected FullKey handle is turning");
    CHECK(h_hid_SixRest(&jd_l) && h_hid_SixRest(&jl) && h_hid_SixRest(&con), "six rest: disconnected and console handles stay at rest");
    dm_motion_clear(0);

    // Split pair: left on No1 (0x6) and right on No2 (0x10107, no player 2); each handle checks its own Joy-Con and old pair handles stay disconnected.
    ids((const uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5);
    h_hid_SetStyles(STYLE_FULLKEY | STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT);
    dm_joy_attach(0, 3); h_hid_JoySingle(&no1);
    dm_motion_set_joy(0, 0, a, zero, t); dm_motion_set_joy(0, 1, a, turn, t); dm_motion_set_hid(0, a, zero, t);
    CHECK(h_hid_SixRest(&jl) && !h_hid_SixRest(&jr), "six rest: split right on No2 reports turning while left on No1 is still");
    motion_now = guest_now = (t += 10000000ull);
    dm_motion_set_joy(0, 0, a, turn, t); dm_motion_set_joy(0, 1, a, zero, t); dm_motion_set_hid(0, a, zero, t);
    CHECK(!h_hid_SixRest(&jl) && h_hid_SixRest(&jr), "six rest: split left on No1 reports turning while right and merged stream are still");
    CHECK(h_hid_SixRest(&jd_l) && h_hid_SixRest(&jd_r) && h_hid_SixRest(&fk), "six rest: disconnected pair/FullKey handles stay at rest while split");
    h_hid_JoyDual(&no1);

    // Intact pair: each half checks its own stream; a paused or detached half is at rest even while the other half and merged stream turn.
    h_hid_SetStyles(STYLE_HANDHELD | STYLE_JOYDUAL);
    motion_now = guest_now = (t += 10000000ull);
    dm_motion_set_joy(0, 0, a, zero, t); dm_motion_set_joy(0, 1, a, turn, t); dm_motion_set_hid(0, a, side, t);
    CHECK(h_hid_SixRest(&jd_l) && !h_hid_SixRest(&jd_r), "six rest: intact pair left at rest while right and merged stream turn");
    motion_now = guest_now = (t += 10000000ull);
    dm_motion_set_joy(0, 0, a, turn, t); dm_motion_set_joy(0, 1, a, zero, t); dm_motion_set_hid(0, a, zero, t);
    CHECK(!h_hid_SixRest(&jd_l) && h_hid_SixRest(&jd_r), "six rest: intact pair left turning while right and merged stream are still");
    motion_now = guest_now = (t += 400000000ull);   // left pauses past MOTION_STALE_NS
    dm_motion_set_joy(0, 1, a, turn, t); dm_motion_set_hid(0, a, side, t);
    CHECK(h_hid_SixRest(&jd_l) && !h_hid_SixRest(&jd_r), "six rest: paused left half is at rest while right and merged stream turn");
    dm_joy_attach(0, 2);   // left detached from paired L+R
    CHECK(h_hid_SixRest(&jd_l) && !h_hid_SixRest(&jd_r), "six rest: detached left half is at rest while right turns");
    dm_joy_attach(0, 0); dm_joy_attach(0, 2);   // right Joy-Con alone from the start: both pair handles read it
    CHECK(!h_hid_SixRest(&jd_l) && !h_hid_SixRest(&jd_r), "six rest: single right Joy-Con from the start drives both pair handles");
    motion_now = guest_now = (t += 10000000ull);
    dm_motion_set_joy(0, 1, a, zero, t);
    CHECK(h_hid_SixRest(&jd_l) && h_hid_SixRest(&jd_r), "six rest: single right Joy-Con at rest reports at rest on both pair handles");
    dm_joy_attach(0, 0); dm_motion_clear_joy(0, 0); dm_motion_clear_joy(0, 1); dm_motion_clear_hid(0);

    // Merged 1P game with a Joy-Con pair on player 2: each handle checks player 2's corresponding half.
    ids((const uint32_t[]){0, NPAD_HANDHELD}, 2); dm_pad_players(0x3);
    motion_now = guest_now = (t += 10000000ull);
    dm_joy_attach(1, 3); dm_motion_set_joy(1, 0, a, turn, t); dm_motion_set_joy(1, 1, a, zero, t); dm_motion_set_hid(1, a, side, t);
    CHECK(!h_hid_SixRest(&jd_l) && h_hid_SixRest(&jd_r), "six rest: merged 1P pair checks each Joy-Con half separately");
    dm_joy_attach(1, 2);
    CHECK(h_hid_SixRest(&jd_l) && h_hid_SixRest(&jd_r), "six rest: merged 1P pair with lost left half is at rest");
    dm_joy_attach(1, 0); dm_motion_clear_joy(1, 0); dm_motion_clear_joy(1, 1); dm_motion_clear_hid(1);
    dm_pad_players(1); atomic_store(&g_ids_supported, ids_was);

    // Scripted shake on player 1 affects FullKey (KIND_PAD) but not Joy-Con handles (KIND_DUAL), matching six_source.
    atomic_store(&g_shake_t0, t - 1000000ull); atomic_store(&g_shake_end, t + 100000000ull);
    h_hid_SetStyles(0xffffffffu);
    CHECK(!h_hid_SixRest(&fk), "six rest: player 1 FullKey is not at rest while shaking");
    h_hid_SetStyles(STYLE_HANDHELD | STYLE_JOYDUAL);
    dm_joy_attach(0, 3);
    CHECK(h_hid_SixRest(&jd_l) && h_hid_SixRest(&jd_r), "six rest: Joy-Con pair ignores player 1 shake, matching its samples");
    atomic_store(&g_shake_t0, 0); atomic_store(&g_shake_end, 0);
    dm_joy_attach(0, 0); h_hid_SetStyles(0xffffffffu); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// A still, clean live source (identical samples, as a quantized sensor at rest) at 33 and 67 Hz: the game never gets two identical ticks in a row, and the values stay within the dither
static void t_live_still_dither(void) {
    g_mode = 1; dm_pad_players(1); g_phone_mode = 0; hwm_clear(); unsetenv("DM_IMU_NOISE"); imu_env_read();
    uint8_t ring[64]; h_hid_ImuEnable(ring, sizeof ring);
    static const double rates[2] = {33, 67};
    for (int ri = 0; ri < 2; ri++) {
        uint64_t t0 = 500000000000ull + (uint64_t)ri * 10000000000ull, period = (uint64_t)(1e9 / rates[ri]), next = t0, nf = t0 + 50000000;
        dm_motion_clear_hid(0); hwm_clear();
        float a[3] = {0.01f, -0.11f, -0.99f}, w[3] = {0.001f, -0.002f, 0.0005f};
        int run_ok = 1, val_ok = 1; TestImuSample prev; int have = 0; int64_t last_num = 0;
        for (uint64_t t = t0; t < t0 + 1000000000ull; t += 500000) {
            motion_now = guest_now = t;
            if (t >= next) { dm_motion_set_hid(0, a, w, t - 8000000); next += period; }
            if (t >= nf) {
                nf += 16666667; TestImuSample q[16]; int k = h_hid_ImuSamples(q, 16, 0x20003);
                for (int i = 0; i < k; i++) {
                    if (q[i].sampling <= last_num) continue;   // a tick the fusion took already
                    if (have && !memcmp(q[i].acc, prev.acc, sizeof prev.acc) && !memcmp(q[i].gyro, prev.gyro, sizeof prev.gyro)) run_ok = 0;   // NOLINT(bugprone-suspicious-memory-comparison): two ticks with the same bits are what the fusion counts as a held sample
                    // the rest learner may take the gyro offset away (an HID source), so check each tick against the one before: the dither is all that moves
                    if (have && (fabsf(q[i].acc[2] - prev.acc[2]) > 1e-3f || fabsf(q[i].gyro[0] - prev.gyro[0]) > 1e-3f)) val_ok = 0;
                    prev = q[i]; have = 1; last_num = q[i].sampling;
                }
            }
        }
        char what[96];
        snprintf(what, sizeof what, "still clean source at %.0f Hz: never two identical ticks in a row", rates[ri]); CHECK(run_ok, what);
        snprintf(what, sizeof what, "still clean source at %.0f Hz: ticks move by no more than the dither", rates[ri]); CHECK(val_ok, what);
    }
    dm_motion_clear_hid(0); h_hid_ImuDisable(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// Six-axis sensor information the fusion's initialization reads (sdk+0x6d7e28): 0xc8 bytes (sdk+0x6d7e58 copies them), gyro half then acceleration half
static void t_six_ic_info(void) {
    uint8_t ic[0xd0]; memset(ic, 0xAB, sizeof ic); uint32_t h = 0;
    float f[0xc8 / 4];
    CHECK(h_hid_SixIcInfo(ic, &h) == 0, "ic information: success");
    memcpy(f, ic, sizeof f);
    CHECK(f[0] == 2000 && f[0x64 / 4] == 8, "ic information: gyro range 2000 deg/s, acceleration range 8 G");
    CHECK(f[0x04 / 4] == -10 && f[0x10 / 4] == 10 && f[0x68 / 4] == -0.0612f && f[0x74 / 4] == 0.0612f, "ic information: zero-offset bounds");
    CHECK(f[0x1c / 4] == 0.95f && f[0x20 / 4] == -0.003f && f[0x40 / 4] == 1.05f && f[0x44 / 4] == 0.003f && f[0x60 / 4] == 1.05f, "ic information: gyro sensitivity bounds");
    CHECK(f[0x80 / 4] == 0.95f && f[0xa4 / 4] == 1.05f && f[0xa8 / 4] == 0.003f && f[0xc4 / 4] == 1.05f, "ic information: acceleration sensitivity bounds");
    CHECK(ic[0xc8] == 0xAB, "ic information: nothing past 0xc8 written");
    CHECK(!h_hid_SixNewly(&h), "newly assigned: no");
    h_hid_SixNewlyReset(&h);
    // Calibration: nothing stored reads the ideal sensor's (all zero: zero bias, so the fusion counts its bias as calibrated); a stored parameter reads back for its device only
    uint8_t cal[0x744], back[0x744], zero[0x744] = {0}; memset(back, 0xAB, sizeof back);
    for (size_t i = 0; i < sizeof cal; i++) cal[i] = (uint8_t)i;
    CHECK(h_hid_SixCalLoad(back, &h) == 0 && !memcmp(back, zero, sizeof zero), "calibration: none stored, the ideal sensor's (zero bias), all 0x744 bytes");
    CHECK(h_hid_SixCalStore(&h, cal) == 0, "calibration: stored");
    CHECK(h_hid_SixCalLoad(back, &h) == 0 && !memcmp(back, cal, sizeof cal), "calibration: reads back");
    uint32_t other = 1u << 16; memset(back, 0xAB, sizeof back);
    CHECK(h_hid_SixCalLoad(back, &other) == 0 && !memcmp(back, zero, sizeof zero), "calibration: another device has its own (none stored: zero bias)");
    memset(back, 0xAB, sizeof back);
    {   // one sensor, one parameter: the host's full-key handle (device 0) and the SDK's (device 2) store and load the same
        uint32_t host0 = 0x3, sdk2 = 0x20003; uint8_t cal2[0x744]; memset(cal2, 0x5A, sizeof cal2);
        CHECK(h_hid_SixCalStore(&sdk2, cal2) == 0 && h_hid_SixCalLoad(back, &host0) == 0 && !memcmp(back, cal2, sizeof cal2), "calibration: stored through device 2, loaded through device 0");
        CHECK(h_hid_SixCalStore(&host0, cal) == 0 && h_hid_SixCalLoad(back, &sdk2) == 0 && !memcmp(back, cal, sizeof cal), "calibration: and the other way");
        memset(back, 0xAB, sizeof back);
    }
    uint32_t bad = 9u << 8, dev3 = 3u << 16;   // as the SDK's VerifyValidSixAxisSensorHandle (sdk+0x6d8440)
    CHECK(h_hid_SixCalStore(&bad, cal) == 0x58aca && h_hid_SixCalLoad(back, &bad) == 0x58aca, "calibration: an id that is no npad is refused");
    CHECK(h_hid_SixCalStore(&dev3, cal) == 0xd6ca && back[0] == 0xAB, "calibration: a device index past 2 is refused");
    // Unaltered passthrough (Nintendo Switch Sports 1.5.0 turns it on at boot, #3378): off until set, then as set, per sensor, device 2 the same sensor as device 0
    CHECK(!h_hid_SixPassQ(&h), "passthrough: off before the game sets it");
    CHECK(h_hid_SixPassOn(&h, 1) == 0 && h_hid_SixPassQ(&h), "passthrough: on as set");
    CHECK(!h_hid_SixPassQ(&other), "passthrough: another device keeps its own");
    CHECK(h_hid_SixPassOn(&h, 0) == 0 && !h_hid_SixPassQ(&h), "passthrough: off again");
    {   uint32_t host0 = 0x103, sdk2 = 0x20103;   // No2's sensor, which nothing above set: device 2 is the same sensor as device 0
        CHECK(h_hid_SixPassOn(&sdk2, 1) == 0 && h_hid_SixPassQ(&host0), "passthrough: on through device 2 reads on through device 0");
        CHECK(h_hid_SixPassOn(&sdk2, 0) == 0 && !h_hid_SixPassQ(&host0), "passthrough: and off");
        CHECK(h_hid_SixPassOn(&host0, 1) == 0 && h_hid_SixPassQ(&sdk2), "passthrough: on through device 0 reads on through device 2");
        CHECK(h_hid_SixPassOn(&host0, 0) == 0 && !h_hid_SixPassQ(&sdk2), "passthrough: and off the other way"); }
    CHECK(h_hid_SixPassOn(&bad, 1) == 0x58aca && !h_hid_SixPassQ(&bad), "passthrough: an id that is no npad is refused");
    CHECK(h_hid_SixPassOn(&dev3, 1) == 0xd6ca && !h_hid_SixPassQ(&dev3), "passthrough: a device index past 2 is refused");
}

// Joy-Con icon decoration colour (Switch 2): a plain controller answers 0x4b6ca, which the SDK's own wrapper returns to the game, and the colours are
// written all the same (a game paints with them unchecked); an id that is no npad is refused
static void t_icon_decoration(void) {
    uint8_t a[12], b[12]; memset(a, 0xAB, sizeof a); memset(b, 0xAB, sizeof b); const uint32_t no1 = 0, no2 = 1, handheld = 0x20, bad = 9;
    CHECK(h_hid_IconColor(a, &no1) == 0x4b6ca && h_hid_IconColor(a, &handheld) == 0x4b6ca && a[0] == 0x82 && a[3] == 0xff && a[4] == 0x0f && a[11] == 0xff, "icon decoration: none for a plain controller, the colour is written all the same");
    CHECK(h_hid_IconColors(a, b, &no1) == 0x4b6ca && a[11] == 0xff && b[0] == 0x82 && b[11] == 0xff, "icon decoration: none for either half, both written"); memset(a, 0xAB, sizeof a);
    CHECK(h_hid_IconColor(a, &bad) != 0x4b6ca && h_hid_IconColor(a, &bad) != 0 && a[0] == 0xAB, "icon decoration: an id that is no npad is refused");
    // Joy-Con 2s whose colours are not known: the black retail pair's, for a pair, then a right and a left one alone
    static const uint8_t left2[12] = {0x32, 0x32, 0x32, 0xff, 0xaa, 0xaa, 0xaa, 0xff, 0x9b, 0xe1, 0xe6, 0xff}, right2[12] = {0x32, 0x32, 0x32, 0xff, 0xaa, 0xaa, 0xaa, 0xff, 0xff, 0x8c, 0x5f, 0xff};
    uint8_t c[12]; memset(c, 0xAB, sizeof c); int mode = g_mode; g_mode = 1;
    dm_joy_attach(0, 3 | DM_JOY_2);
    CHECK(h_hid_IconColors(a, b, &no1) == RES_OK && !memcmp(a, left2, 12) && !memcmp(b, right2, 12), "icon colours: a Joy-Con 2 pair with no colours of its own, the retail ones");
    CHECK(h_hid_IconColor(c, &no1) == 0x4b6ca && c[0] == 0x82 && c[11] == 0xff, "icon colours: 1-arg overload on a dual pair stays plain and 'not decorated'");
    dm_joy_attach(0, 2 | DM_JOY_2); CHECK(h_hid_IconColor(c, &no1) == RES_OK && !memcmp(c, right2, 12), "icon colours: a right Joy-Con 2");
    CHECK(h_hid_IconColors(a, b, &no1) == 0x4b6ca && a[0] == 0x82 && b[0] == 0x82, "icon colours: 2-arg overload on a single Joy-Con 2 stays plain and 'not decorated'");
    dm_joy_attach(0, 1 | DM_JOY_2); CHECK(h_hid_IconColor(c, &no1) == RES_OK && !memcmp(c, left2, 12), "icon colours: a left Joy-Con 2");
    // The controllers' own colours (dm_joy_colors), black included, each half its own; one that leaves takes its colours along, and a plain controller never shows them
    static const uint8_t own_l[9] = {1, 2, 3, 4, 5, 6, 7, 8, 9}, own_r[9] = {0, 0, 0, 14, 15, 16, 17, 18, 19};
    static const uint8_t own_l4[12] = {1, 2, 3, 0xff, 4, 5, 6, 0xff, 7, 8, 9, 0xff}, own_r4[12] = {0, 0, 0, 0xff, 14, 15, 16, 0xff, 17, 18, 19, 0xff};
    dm_joy_colors(0, 0, own_l); dm_joy_colors(0, 1, own_r); dm_joy_attach(0, 3 | DM_JOY_2);
    CHECK(h_hid_IconColors(a, b, &no1) == RES_OK && !memcmp(a, own_l4, 12) && !memcmp(b, own_r4, 12), "icon colours: each half of a pair its controller's own");
    // Split by the game (single assignment): each npad keeps its own half's colours
    ids((uint32_t[]){0, 1}, 2); h_hid_JoySingle(&no1);
    CHECK(h_hid_IconColor(a, &no1) == RES_OK && !memcmp(a, own_l4, 12) && h_hid_IconColor(b, &no2) == RES_OK && !memcmp(b, own_r4, 12), "icon colours: a game-split pair keeps each half's own");
    h_hid_JoyDual(&no1);
    // A Joy-Con 2 pair in a full-key-only game is shown as full-key, not a Joy-Con
    h_hid_SetStyles(STYLE_FULLKEY);
    CHECK(h_hid_IconColors(a, b, &no1) == 0x4b6ca && a[0] == 0x82 && b[0] == 0x82, "icon colours: a Joy-Con 2 pair shown as full-key stays plain");
    h_hid_SetStyles(0xffffffffu);
    dm_joy_attach(0, 2 | DM_JOY_2); CHECK(h_hid_IconColor(c, &no1) == RES_OK && !memcmp(c, own_r4, 12), "icon colours: the right one left alone keeps its own");
    // A single Joy-Con 2 in a JoyDual-only lobby answers the 2-arg call with its own half's colours
    h_hid_SetStyles(STYLE_HANDHELD | STYLE_JOYDUAL | STYLE_JOYDUAL2);
    CHECK(h_hid_IconColors(a, b, &no1) == RES_OK && !memcmp(b, own_r4, 12), "icon colours: a single right Joy-Con 2 shown as JoyDual keeps its own");
    h_hid_SetStyles(0xffffffffu);
    dm_joy_attach(0, 3 | DM_JOY_2); CHECK(h_hid_IconColors(a, b, &no1) == RES_OK && !memcmp(a, left2, 12) && !memcmp(b, own_r4, 12), "icon colours: the half that left took its colours along");
    dm_joy_colors(0, 1, NULL); CHECK(h_hid_IconColors(a, b, &no1) == RES_OK && !memcmp(b, right2, 12), "icon colours: no longer known, the retail ones");
    dm_joy_colors(0, 1, own_r); dm_joy_attach(0, 2); CHECK(h_hid_IconColor(c, &no1) == 0x4b6ca && c[0] == 0x82 && c[8] == 0xff, "icon colours: an original Joy-Con stays plain");
    dm_joy_colors(-1, 0, own_l); dm_joy_colors(DM_PLAYERS, 0, own_l); dm_joy_colors(0, 2, own_l);   // out of range: ignored
    dm_joy_attach(0, 0); ids((uint32_t[]){0, 1, 2, 3}, 4); g_mode = mode;
}

// A game that supports no full-key style (Nintendo Switch Sports Resort's lobby: Handheld | JoyDual, 0x6): a controller that is not a Joy-Con pair (the keyboard, a Pro-like pad)
// is shown on No1..No8 as a dual Joy-Con pair, the supported style that has its buttons and both sticks, so GetNpadStyleSet only answers supported styles; the states, six-axis
// sensors and IMU samples, vibration handles and the controller applet's answer follow, and a style change signals the npad's style event. The Handheld npad and a game that
// supports full-key: unchanged
static void t_unsupported_style(void) {
    static uint8_t ev0[0x40];
    g_mode = 1; ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); dm_pad_players(1);
    h_hid_SetStyles(0xffffffffu);
    g_signals = 0; h_hid_SetStyles(0x1f);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_FULLKEY && g_signals == 0, "full-key supported (0xffffffff, then 0x1f): player 1 is full-key, as before, and no style event");
    h_hid_BindStyleEv(&(uint32_t){0}, ev0, 0);
    g_signals = 0; h_hid_SetStyles(STYLE_HANDHELD | STYLE_JOYDUAL);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL, "full-key not supported: player 1's controller is a JoyDual npad on No1");
    CHECK(g_signals == 1 && g_signalled == ev0, "No1's style event signalled when its style changes with the supported styles");
    dm_input_set(DM_BTN_A, -12000, 0, 0, 9000);
    NpadState st = npad_of(0, STYLE_JOYDUAL);
    CHECK((st.buttons & DM_BTN_A) && st.lx == -12000 && st.ry == 9000 && st.attributes == (ATTR_CONNECTED | ATTR_LEFT_CONN | ATTR_RIGHT_CONN), "its JoyDual state: the keyboard's buttons and both sticks, both halves connected");
    CHECK(!npad_of(0, STYLE_FULLKEY).attributes, "no full-key state for it");
    dm_input_set(0, 0, 0, 0, 0); npad_of(0, STYLE_JOYDUAL);

    // Six-axis sensors and the npad IMU: a sensor per half, each with samples
    uint32_t h[2], id = 0;
    CHECK(h_hid_SixHandles(h, 2, &id, STYLE_JOYDUAL) == 2 && six_connected(h[0]) && six_connected(h[1]), "two six-axis sensors, connected");
    { uint64_t was = guest_now; guest_now = 2000000000ull; uint8_t ring[64]; TestImuSample s[4];
      h_hid_ImuEnable(ring, sizeof ring);
      CHECK(h_hid_ImuSamples(s, 4, 0x5) == 4 && imu_numbered(s, 4, 398) && h_hid_ImuSamples(s, 4, 0x10005) == 4 && imu_numbered(s, 4, 398), "IMU samples for the SDK's pair handles (style index 5), device index 0 and 1");
      h_hid_ImuDisable(); guest_now = was; }

    // Vibration: type 5 handles, routed to player 1's motors, as are the full-key handles it got before
    dm_haptics_init(vibration_sink, 1); dm_haptics_route(0, 1);
    CHECK(h_hid_VibHandles(h, 2, &id, STYLE_JOYDUAL) == 2 && (h[0] & 0xff) == 5 && h[1] == (h[0] | 1u << 16), "JoyDual vibration handles: type 5, two motors");
    { int m; CHECK(vib_targets(h[1], &m) == 1 && m == 1 && vib_targets(0x0003, &m) == 1 && m == 0, "they reach player 1's motors, and so do the full-key handles it got before"); }
    dm_haptics_init(NULL, 0);

    int32_t info[2]; int8_t arg[8] = {1, 1};
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 1 && (h_hid_GetStyle(&(uint32_t){(uint32_t)info[1]}) & h_hid_GetStyles()), "the controller applet selects an npad whose style the game supports");
    dm_pad_players(3);
    CHECK(h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYDUAL, "player 2's controller: JoyDual on No2 too");
    g_mode = 0;
    CHECK(h_hid_GetStyle(&(uint32_t){NPAD_HANDHELD}) == STYLE_HANDHELD && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYDUAL, "handheld mode: the Handheld npad stays Handheld, player 2 is JoyDual on No2");
    g_mode = 1; dm_pad_players(1);

    // Back to a set with full-key: full-key again, the event signalled again
    g_signals = 0; h_hid_SetStyles(0x1f);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_FULLKEY && g_signals == 1 && g_signalled == ev0, "0x6 back to 0x1f: full-key again, No1's style event signalled again");
    // Other sets: Handheld only, and the Joy-Con styles without full-key
    h_hid_SetStyles(STYLE_HANDHELD);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_FULLKEY, "Handheld only: docked No1 keeps full-key (no supported style has a whole controller's buttons on No1)");
    g_mode = 0; CHECK(h_hid_GetStyle(&(uint32_t){NPAD_HANDHELD}) == STYLE_HANDHELD, "Handheld only, handheld mode: the Handheld npad"); g_mode = 1;
    h_hid_SetStyles(STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL, "JoyDual | JoyLeft | JoyRight: JoyDual");
    h_hid_SetStyles(0xffffffffu); pthread_mutex_lock(&g_style_lock); g_style_ev[0] = NULL; pthread_mutex_unlock(&g_style_lock);
}

// A whole controller on No1 for a game that takes a single Joy-Con (Let's Go, Eevee!: 0x5a).
static void t_single_joy_fallback(void) {
    const uint32_t id = 0, styles = 0x5a;
    g_mode = 1; ids((uint32_t[]){id, NPAD_HANDHELD}, 2); dm_pad_players(3);
    h_hid_SetStyles(STYLE_FULLKEY);
    dm_haptics_init(vibration_sink, 1); dm_haptics_route(0, 1); dm_haptics_route(1, 1);
    uint32_t full[2] = {0}, h[2] = {0};
    CHECK(h_hid_VibHandles(full, 2, &id, STYLE_FULLKEY) == 2, "start with the whole pad's two motors");
    const dm_vibration buzz = {0.5f, 160, 0.5f, 320};
    h_hid_SendVib(&full[0], &buzz);
    CHECK(dm_haptics_actual(0, 0).amplitude_low == 0.5f && dm_haptics_actual(1, 0).amplitude_low == 0.5f, "the left motor vibrates on both merged pads");

    h_hid_SetStyles(styles);
    CHECK(h_hid_GetStyle(&id) == STYLE_JOYRIGHT, "0x5a: pick JoyRight on No1");
    CHECK(dm_haptics_actual(0, 0).amplitude_low == 0 && dm_haptics_actual(1, 0).amplitude_low == 0, "changing the style retires the left motor on both pads");
    h_hid_SendVib(&full[0], &buzz);
    CHECK(dm_haptics_actual(0, 0).amplitude_low == 0 && dm_haptics_actual(1, 0).amplitude_low == 0, "the old left handle cannot restart the motor");
    CHECK(h_hid_VibHandles(h, 2, &id, styles) == 1 && h[0] == 0x10007, "one right vibration handle with device index 1, even with a mixed style mask");
    h_hid_SendVib(&h[0], &buzz);
    CHECK(dm_haptics_actual(0, 1).amplitude_low == 0.5f && dm_haptics_actual(1, 1).amplitude_low == 0.5f, "the right handle reaches each pad's right motor");
    { int m; CHECK(vib_targets(full[1], &m) == 3 && m == 1, "the old full-key handle can still reach the exposed motor"); }
    { int m; CHECK(!vib_targets(5, &m) && !vib_targets(0x10005, &m), "JoyDual handles do not bypass single-Joy-Con exposure"); }
    CHECK(h_hid_SixHandles(h, 2, &id, styles) == 1 && h[0] == 0x10007 && six_connected(h[0]), "one connected right sensor with the mixed style mask");

    dm_input_set(DM_BTN_A | DM_BTN_MINUS | DM_BTN_ZL, -20000, 5000, 0, 0);
    NpadState st = npad_of(id, STYLE_JOYRIGHT);
    CHECK((st.buttons & 0xffffff) == (DM_BTN_A | DM_BTN_PLUS | DM_BTN_ZR | 1u << 20) &&
          !st.lx && !st.ly && st.rx == -20000 && st.ry == 5000 && st.attributes == (ATTR_CONNECTED | ATTR_RIGHT_CONN),
          "JoyRight state has the folded buttons, stick and direction on the right");
    CHECK(!npad_of(id, STYLE_FULLKEY).attributes, "no FullKey state while JoyRight is shown");
    g_mode = 0; dm_hid_opmode_changed();
    CHECK(h_hid_GetStyle(&(uint32_t){NPAD_HANDHELD}) == STYLE_HANDHELD, "Handheld still has its own style");
    CHECK(dm_haptics_actual(0, 1).amplitude_low == 0 && dm_haptics_actual(1, 1).amplitude_low == 0, "moving off the single Joy-Con state retires its rumble");

    g_mode = 1; dm_hid_opmode_changed();
    h_hid_SetStyles(STYLE_HANDHELD | STYLE_JOYLEFT);
    dm_input_set(DM_BTN_A | DM_BTN_R, 0, 0, DM_STICK_MAX, -DM_STICK_MAX);
    st = npad_of(id, STYLE_JOYLEFT);
    CHECK(h_hid_GetStyle(&id) == STYLE_JOYLEFT && (st.buttons & 0xffff) == (DM_BTN_RIGHT | DM_BTN_L) &&
          st.lx > 0 && st.ly == -st.lx && hypot(st.lx, st.ly) <= DM_STICK_MAX + 0.5 && !st.rx && !st.ry && st.attributes == (ATTR_CONNECTED | ATTR_LEFT_CONN),
          "JoyLeft folds a diagonal into the left stick and keeps the circular range");
    CHECK(h_hid_SixHandles(h, 2, &id, STYLE_HANDHELD | STYLE_JOYLEFT) == 1 && h[0] == 6 && six_connected(h[0]), "one connected left sensor with the mixed style mask");
    CHECK(h_hid_VibHandles(h, 2, &id, STYLE_JOYLEFT) == 1 && h[0] == 6, "one left vibration handle");
    dm_input_set(0, 0, 0, 0, 0); npad_of(id, STYLE_JOYLEFT);
    key_step rails = {0}; char keys[] = "SL+SR", recorded[32];
    parse_keys(keys, &rails);
    CHECK(rails.btn == (DM_BTN_RSL | DM_BTN_RSR), "script rail inputs use the whole controller's SL/SR buttons");
    rec_keys(&(rec_state){.btn = rails.btn}, recorded, sizeof recorded);
    CHECK(!strcmp(recorded, "SL+SR"), "recorded SL/SR round-trip through the script format");
    h_hid_HoldType(JOY_HOLD_HORIZONTAL);
    script_set(rails.btn, 12000, -9000, 0, 0);
    st = npad_of(id, STYLE_JOYLEFT);
    CHECK(st.buttons == (DM_BTN_LSL | DM_BTN_LSR), "both rail buttons reach the left Joy-Con");
    CHECK(st.lx == -9000 && st.ly == -12000 && !st.rx && !st.ry, "sideways left Joy-Con receives the inverse stick rotation");
    h_hid_SetStyles(STYLE_JOYRIGHT);
    st = npad_of(id, STYLE_JOYRIGHT);
    CHECK(st.buttons == (DM_BTN_RSL | DM_BTN_RSR), "both rail buttons reach the right Joy-Con");
    CHECK(!st.lx && !st.ly && st.rx == 9000 && st.ry == 12000, "sideways right Joy-Con receives the inverse stick rotation");
    script_set(0, 0, 0, 0, 0);
    // Horizontal hold maps whole-controller L/R shoulders to SL/SR and rotates the sideways diamond back to upright Joy-Con buttons (no spurious L/R).
    static const struct { uint64_t in, left, right; } hcases[] = {
        {DM_BTN_L, DM_BTN_LSL, DM_BTN_RSL}, {DM_BTN_R, DM_BTN_LSR, DM_BTN_RSR},
        {DM_BTN_L | DM_BTN_R, DM_BTN_LSL | DM_BTN_LSR, DM_BTN_RSL | DM_BTN_RSR},
        {DM_BTN_ZL, DM_BTN_ZL, DM_BTN_ZR}, {DM_BTN_ZR, DM_BTN_ZL, DM_BTN_ZR},
        {DM_BTN_A, DM_BTN_DOWN, DM_BTN_X}, {DM_BTN_B, DM_BTN_LEFT, DM_BTN_A},
        {DM_BTN_X, DM_BTN_RIGHT, DM_BTN_Y}, {DM_BTN_Y, DM_BTN_UP, DM_BTN_B},
        {DM_BTN_RIGHT, DM_BTN_DOWN, DM_BTN_X}, {DM_BTN_DOWN, DM_BTN_LEFT, DM_BTN_A},
        {DM_BTN_UP, DM_BTN_RIGHT, DM_BTN_Y}, {DM_BTN_LEFT, DM_BTN_UP, DM_BTN_B},
        {DM_BTN_LS | DM_BTN_PLUS, DM_BTN_LS | DM_BTN_MINUS, DM_BTN_RS | DM_BTN_PLUS},
    };
    for (size_t i = 0; i < sizeof hcases / sizeof hcases[0]; i++) {
        dm_pad_set_player(0, hcases[i].in, 0, 0, 0, 0);
        h_hid_SetStyles(STYLE_JOYLEFT);
        CHECK(npad_of(id, STYLE_JOYLEFT).buttons == hcases[i].left, "horizontal JoyLeft maps sideways shoulders and face buttons");
        h_hid_SetStyles(STYLE_JOYRIGHT);
        CHECK(npad_of(id, STYLE_JOYRIGHT).buttons == hcases[i].right, "horizontal JoyRight maps sideways shoulders and face buttons");
    }
    dm_pad_set_player(0, 0, 0, 0, 0, 0);
    h_hid_SetStyles(STYLE_FULLKEY);
    script_set(rails.btn, 12000, -9000, 0, 0);
    st = npad_of(id, STYLE_FULLKEY);
    CHECK(!st.buttons && st.lx == 12000 && st.ly == -9000 && !st.rx && !st.ry, "full-key state keeps its axes and omits the rail buttons");
    h_hid_HoldType(0);
    script_set(0, 0, 0, 0, 0);
    dm_haptics_init(NULL, 0); dm_pad_players(1); h_hid_SetStyles(0xffffffffu);
}

static void show_right_joycon(void) { h_hid_SetStyles(STYLE_JOYRIGHT); }
static void t_style_read_snapshot(void) {
    h_hid_SetStyles(STYLE_FULLKEY);
    dm_input_set(DM_BTN_A, -12000, 0, 0, 0);
    // The style changes while fill() advances the keyboard script, after validating the caller's FullKey request.
    keys_sync_reset(); g_keys_players = 0; atomic_store(&g_sync_on, 1);
    turn_mutex = &g_sync_mu; lock_turn = show_right_joycon;
    NpadState st = npad_of(0, STYLE_FULLKEY);
    CHECK(!lock_turn && h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYRIGHT, "the style changed during the state read");
    CHECK(st.lx == -12000 && !st.rx && st.attributes == (ATTR_CONNECTED | ATTR_LEFT_CONN | ATTR_RIGHT_CONN), "one read still uses its original FullKey style");
    dm_input_set(0, 0, 0, 0, 0); h_hid_SetStyles(0xffffffffu);
}

// A controller that arrives while the game binds its npad's style event: the front end's report (dm_pad_players → styles_sync) runs on its own thread, here just before the bind
// takes g_style_lock. The report finds no event bound and signals nothing, so the bind must read the style under the lock and signal it; a style read before the lock was
// the one before the controller came, and the game heard nothing of player 3 until some later change
static void third_player_comes(void) { dm_pad_players(0x7); }
static void t_bind_gap(void) {
    g_mode = 1; ids((uint32_t[]){0, 1, 2, 3}, 4); h_hid_SetStyles(STYLE_FULLKEY); dm_pad_players(0x1);
    static uint8_t ev2[0x40]; g_signals = 0; g_signalled = NULL;
    turn_mutex = &g_style_lock; lock_turn = third_player_comes;
    h_hid_BindStyleEv(&(uint32_t){2}, ev2, 0);
    CHECK(!lock_turn, "the report ran inside the bind");
    CHECK(h_hid_GetStyle(&(uint32_t){2}) == STYLE_FULLKEY, "player 3 is on No3");
    CHECK(g_signalled == ev2, "a controller that came during the bind: No3's style event signalled by the bind (after the report's signal of No2's)");
    g_signals = 0; dm_hid_opmode_changed();
    CHECK(g_signals == 0, "the bind told No3's style: a report with no change signals nothing");
    dm_pad_players(0x1); g_signals = 0; g_signalled = NULL;
}

// A single Joy-Con in a game that supports JoyDual and no single style: a JoyDual npad with only its own half connected, its own buttons (SL and SR too), stick (not rotated),
// single motor routing, and Switch 2 JoyDual style bit preserved for Joy-Con 2s
static void t_lone_joydual(void) {
    g_mode = 1; ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); h_hid_SetStyles(0x6 | STYLE_JOYDUAL2); dm_pad_players(3); dm_joy_attach(1, 2 | DM_JOY_2);
    CHECK((h_hid_GetStyle(&(uint32_t){1}) & (STYLE_JOYDUAL | STYLE_JOYDUAL2)) == (STYLE_JOYDUAL | STYLE_JOYDUAL2), "single right Joy-Con 2 as JoyDual: keeps Joy-Con 2 style bit");
    { uint32_t h[2]; uint32_t id = 1; int m;
      CHECK(h_hid_VibHandles(h, 2, &id, STYLE_JOYDUAL) == 2 && vib_valid(h[0], &m) == 0 && vib_valid(h[1], &m) == 2 && m == 1,
            "single right Joy-Con as JoyDual: only the right motor handle routes"); }
    for (int hold = 0; hold < 2; hold++) {
        h_hid_HoldType(hold);
        dm_joy_set(1, 1, DM_BTN_X | DM_BTN_A | DM_BTN_R | DM_BTN_PLUS | DM_BTN_RS | DM_BTN_RSL | DM_BTN_RSR, 0, 20000);
        NpadState r = npad_of(1, STYLE_JOYDUAL);
        CHECK((r.buttons & 0x0f00ffffull) == (DM_BTN_X | DM_BTN_A | DM_BTN_R | DM_BTN_PLUS | DM_BTN_RS | DM_BTN_RSL | DM_BTN_RSR), "single right Joy-Con as JoyDual: its own buttons, SL and SR included");
        CHECK(r.lx == 0 && r.ly == 0 && r.rx == 0 && r.ry == 20000 && (r.buttons & (1u << 21)), "single right Joy-Con as JoyDual: its stick is the right one, not turned");
        CHECK(r.attributes == (ATTR_CONNECTED | ATTR_RIGHT_CONN), "single right Joy-Con as JoyDual: only the right half is connected");
    }
    dm_joy_attach(1, 1); dm_joy_set(1, 0, DM_BTN_UP | DM_BTN_LSL, 20000, 0);
    NpadState st = npad_of(1, STYLE_JOYDUAL);
    CHECK(st.lx == 20000 && st.rx == 0 && (st.buttons & 0x0f00ffffull) == (DM_BTN_UP | DM_BTN_LSL) && st.attributes == (ATTR_CONNECTED | ATTR_LEFT_CONN), "single left Joy-Con as JoyDual: the left half");
    { uint32_t h[2]; uint32_t id = 1; int m;
      CHECK(h_hid_VibHandles(h, 2, &id, STYLE_JOYDUAL) == 2 && vib_valid(h[0], &m) == 2 && m == 0 && vib_valid(h[1], &m) == 0,
            "single left Joy-Con as JoyDual: only the left motor handle routes"); }
    dm_joy_attach(1, 0); dm_pad_players(1); h_hid_HoldType(0); h_hid_SetStyles(0xffffffffu); ids((uint32_t[]){0, 1, 2, 3}, 4);
}

// Nintendo Switch Sports Resort's one-Joy-Con-per-player setup (main+0x33608b0): styles 0x1e, each JoyDual npad's connected half made single, npads ordered with
// SwapNpadAssignment so want_first comes first, styles 0x1a. Returns the number of npads handled
static int resort_one_each(uint32_t want_first) {
    int32_t q[4]; int n = 0;
    h_hid_SetStyles(0x1e);
    for (uint32_t id = 0; id < 2; id++) {
        if (!(h_hid_GetStyle(&id) & STYLE_JOYDUAL)) continue;
        NpadState s; h_hid_StateJoyDual(&s, &id);
        int l = !!(s.attributes & ATTR_LEFT_CONN), r = !!(s.attributes & ATTR_RIGHT_CONN); if (!l && !r) continue;
        int32_t other = -1; for (uint32_t o = !id; o < 4; o++) if (o != id && !h_hid_GetStyle(&o)) { other = (int32_t)o; break; }
        h_hid_JoySingleT(&id, l ? 0 : 1);
        if (l) { q[n++] = (int32_t)id; if (r) q[n++] = other; } else q[n++] = (int32_t)id;
        if (other >= 0) h_hid_JoySingle(&(uint32_t){(uint32_t)other});
    }
    int32_t place[4];
    for (uint32_t id = 0; id < 4; id++) {
        uint32_t st = h_hid_GetStyle(&id) & (STYLE_JOYLEFT | STYLE_JOYRIGHT); int seen = 0; for (int i = 0; i < n; i++) seen |= q[i] == (int32_t)id;
        place[id] = !st ? -1 : (seen ? 0 : 2) + (st != want_first);
    }
    for (int32_t k = 0; k < 4; k++) for (uint32_t i = 0; i < 4; i++) if (place[i] == k) { if (i != (uint32_t)k) { h_hid_Swap(&i, &(uint32_t){(uint32_t)k}); int32_t t = place[k]; place[k] = k; place[i] = t; } break; }
    h_hid_SetStyles(0x1a);
    return n;
}
static void t_resort_split(void) {
    g_mode = 1; ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); h_hid_SetStyles(0x6); h_hid_HoldType(1);
    // Two players, right Joy-Con on player 1 and left on player 2 (SL + SR split from a pair)
    dm_pad_players(1); dm_joy_attach(0, 3 | DM_JOY_2); dm_joy_attach(0, 2 | DM_JOY_2 | DM_JOY_ALONE); dm_pad_players(3); dm_joy_attach(1, 1 | DM_JOY_2 | DM_JOY_ALONE);
    CHECK(resort_one_each(STYLE_JOYRIGHT) == 2, "one Joy-Con each: the game handles both players");
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYRIGHT && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYLEFT && !h_hid_GetStyle(&(uint32_t){2}) && !h_hid_GetStyle(&(uint32_t){3}), "right first: both stay, none moved to No3 / No4");
    h_hid_SetStyles(0x6);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYDUAL && !h_hid_GetJoyAssign(&(uint32_t){0}) && !h_hid_GetJoyAssign(&(uint32_t){1}), "back in the lobby: two dual-assigned JoyDual npads");
    CHECK(resort_one_each(STYLE_JOYLEFT) == 2, "again, left first");
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYLEFT && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT && dm_player_npad(0) == 1 && dm_player_npad(1) == 0, "left first: the npads are swapped");
    dm_joy_set(0, 1, DM_BTN_A, 0, 9000); dm_joy_set(1, 0, DM_BTN_UP, 9000, 0);
    NpadState l = npad_of(0, STYLE_JOYLEFT), r = npad_of(1, STYLE_JOYRIGHT);
    CHECK((l.buttons & 0xffff) == DM_BTN_UP && l.lx == 9000 && (r.buttons & 0xffff) == DM_BTN_A && r.ry == 9000, "and each Joy-Con's input goes with it");
    { uint32_t h[2]; uint32_t id = 0; int m; CHECK(h_hid_VibHandles(h, 2, &id, STYLE_JOYLEFT) == 1 && vib_valid(h[0], &m) == 2 && m == 0, "and its rumble: No1 is player 2's left motor"); }
    // Narrowing supported ids to {No1, Handheld} while player 1 is swapped onto No2 brings player 1 back to No1
    ids((uint32_t[]){0, NPAD_HANDHELD}, 2);
    CHECK(dm_player_npad(0) == 0 && h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYRIGHT && !h_hid_GetStyle(&(uint32_t){1}), "dropping player 1's swapped npad restores player 1 onto No1");
    ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); h_hid_Swap(&(uint32_t){0}, &(uint32_t){1});
    dm_joy_attach(1, 0); dm_pad_players(1);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYRIGHT && dm_player_npad(0) == 0, "the controller swapped onto No1 goes away: player 1 is back on No1");
    // Two players on one Joy-Con each go from 0x6 to 0x1a and the controller applet without explicit SetNpadJoyAssignmentModeSingle: each answers single
    h_hid_SetStyles(0x6); dm_pad_players(3); h_hid_JoyDual(&(uint32_t){0}); h_hid_JoyDual(&(uint32_t){1});
    dm_joy_attach(0, 0); dm_joy_attach(0, 2 | DM_JOY_2 | DM_JOY_ALONE); dm_joy_attach(1, 1 | DM_JOY_2 | DM_JOY_ALONE);
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 0 && h_hid_GetJoyAssign(&(uint32_t){1}) == 0, "in the lobby: dual");
    h_hid_SetStyles(0x1a);
    { int32_t two[2]; int8_t ask[8] = {2, 2}; CHECK(h_hid_ShowCtrl(two, ask) == RES_OK && two[0] == 2, "the applet for two players: both there"); }
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYRIGHT && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYLEFT && h_hid_GetJoyAssign(&(uint32_t){0}) == 1 && h_hid_GetJoyAssign(&(uint32_t){1}) == 1,
          "JoyRight and JoyLeft: single assignment, though the game set none");
    CHECK(h_hid_GetJoyAssign(&(uint32_t){5}) == 0, "an empty npad: dual, the default");
    CHECK(h_hid_Merge(&(uint32_t){2}, &(uint32_t){3}) == RES_NPAD_NOT_CONNECTED, "merge of empty npads: not connected");
    // One pair of Joy-Cons: split, stays split across 0x6, survives a second resort_one_each without polluting player 2's pair state, and rejoins via Dual on a swapped half or Merge
    dm_joy_attach(1, 0); dm_pad_players(1); h_hid_JoyDual(&(uint32_t){0}); h_hid_JoyDual(&(uint32_t){1}); h_hid_SetStyles(0x6); dm_joy_attach(0, 3 | DM_JOY_2);
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL && npad_of(0, STYLE_JOYDUAL).attributes == 0x15 && !h_hid_GetStyle(&(uint32_t){1}), "a pair: one JoyDual npad");
    CHECK(resort_one_each(STYLE_JOYRIGHT) == 2 && h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYRIGHT && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYLEFT, "a pair, right first: the right half on No1, the left one on No2");
    CHECK(dm_joy_npad(0, 1) == 0 && dm_joy_npad(0, 0) == 1, "the player lights follow each half");
    h_hid_SetStyles(0x6);
    r = npad_of(0, STYLE_JOYDUAL); l = npad_of(1, STYLE_JOYDUAL);
    CHECK(r.attributes == (ATTR_CONNECTED | ATTR_RIGHT_CONN) && l.attributes == (ATTR_CONNECTED | ATTR_LEFT_CONN) && dm_players_reported() == 2, "back in the lobby: still two players, each with its half");
    CHECK(h_hid_GetJoyAssign(&(uint32_t){0}) == 0 && h_hid_GetJoyAssign(&(uint32_t){1}) == 0, "back in the lobby: both split halves answer dual consistently");
    CHECK(resort_one_each(STYLE_JOYLEFT) == 2 && h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYLEFT && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT, "second split round from 0x6: left first, swapped cleanly");
    CHECK((atomic_load(&g_pair_split) & ~1u) == 0, "second split round does not pollute player 2's pair-split state");
    // Rejoin via SetNpadJoyAssignmentModeDual on No1 (which holds the swapped second half)
    h_hid_SetStyles(0x1e); h_hid_Swap(&(uint32_t){0}, &(uint32_t){1});   // now No1 holds the second half (seat 1), No2 holds player 1 (seat 0)
    h_hid_JoyDual(&(uint32_t){0});
    CHECK(h_hid_GetStyle(&(uint32_t){0}) == STYLE_JOYDUAL && !h_hid_GetStyle(&(uint32_t){1}) && dm_player_npad(0) == 0, "SetNpadJoyAssignmentModeDual on a swapped split half rejoins the pair onto No1");
    // Split again and merge back via MergeSingleJoyAsDualJoy
    h_hid_SetStyles(0x6);
    CHECK(resort_one_each(STYLE_JOYRIGHT) == 2, "split pair again for merge");
    h_hid_SetStyles(0x6);
    CHECK(h_hid_Merge(&(uint32_t){0}, &(uint32_t){1}) == RES_OK && npad_of(0, STYLE_JOYDUAL).attributes == 0x15 && !h_hid_GetStyle(&(uint32_t){1}), "merge: the pair on No1");
    int32_t info[2]; int8_t arg[8] = {2, 2};
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 2 && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYDUAL, "the controller applet for two players splits a pair in a JoyDual-only game");
    arg[0] = arg[1] = 1;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 1 && npad_of(0, STYLE_JOYDUAL).attributes == 0x15 && !h_hid_GetStyle(&(uint32_t){1}), "for one player: a pair again");
    // A Joy-Con the player split off reads its own motion on both handles; one that lost its partner leaves the missing half's handle flat (t_pair_half_pause)
    uint8_t ring[64]; g_phone_mode = 0; hwm_clear(); setenv("DM_IMU_NOISE", "0", 1); imu_env_read(); h_hid_ImuEnable(ring, sizeof ring);
    uint64_t t = 900000000000ull; motion_now = guest_now = t; float a[3] = {0, 0, -1}, w[3] = {0, 0.7f, 0}; TestImuSample q[1];
    dm_joy_attach(0, 2 | DM_JOY_2 | DM_JOY_ALONE); dm_motion_set_joy(0, 1, a, w, t);
    CHECK(h_hid_ImuSamples(q, 1, 0x5) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f, "split off by the player: device 0 reads the Joy-Con left");
    CHECK(h_hid_ImuSamples(q, 1, 0x10005) == 1 && fabsf(q[0].gyro[1] + 0.7f) < 1e-4f, "and device 1");
    dm_motion_clear_joy(0, 1); unsetenv("DM_IMU_NOISE"); imu_env_read(); h_hid_ImuDisable(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
    dm_joy_attach(0, 0); dm_pad_players(1); h_hid_HoldType(0); h_hid_SetStyles(0xffffffffu); ids((uint32_t[]){0, 1, 2, 3}, 4);
    CHECK(atomic_load(&g_seats) == SEATS_HOME, "every player on their own npad at the end");
}

// The npad each half of a split Joy-Con pair is on, while other controllers come and go. SetNpadJoyAssignmentModeSingle tells the game that npad once, so it must stay the same
// person's until the pair is one controller again or that Joy-Con leaves. The controllers take their players from the front ends' own slots (pad_slots.h), each holds a button of its
// own, and what counts is the npad on which the game reads that button
static pad_slots g_fe;
static char g_fe_pad[DM_PLAYERS + 1];   // controllers stand in as distinct addresses; 0 is the Joy-Con pair
enum { BTN_LEFT_HALF = DM_BTN_UP, BTN_RIGHT_HALF = DM_BTN_A };
static const uint64_t fe_btn[DM_PLAYERS + 1] = {BTN_LEFT_HALF | BTN_RIGHT_HALF, DM_BTN_ZL, DM_BTN_ZR, DM_BTN_PLUS, DM_BTN_MINUS, DM_BTN_LS, DM_BTN_RS, DM_BTN_L, DM_BTN_B};
static int fe_join(int n) {
    char name[16]; snprintf(name, sizeof name, "Pad %d", n);
    int p = pad_slot_take(&g_fe, &g_fe_pad[n], name);
    dm_pad_players(pad_slot_mask(&g_fe));
    if (p >= 0) dm_pad_set_player(p, fe_btn[n], 0, 0, 0, 0);
    return p;
}
static void fe_leave(int n) { int p = pad_slot_free(&g_fe, &g_fe_pad[n]); dm_pad_set_player(p, 0, 0, 0, 0, 0); dm_pad_players(pad_slot_mask(&g_fe)); }
static int npad_pressing(uint64_t b) {   // the No. (from 1) of the npad the game reads button b on; 0 for none, -1 for two
    int no = 0;
    for (uint32_t id = 0; id < DM_PLAYERS; id++) {
        uint32_t st = h_hid_GetStyle(&id) & (STYLE_FULLKEY | STYLE_JOYDUAL | STYLE_JOYLEFT | STYLE_JOYRIGHT);
        if (st && (npad_of(id, st & -st).buttons & b)) no = no ? -1 : (int)id + 1;
    }
    return no;
}
static int seen_at(int left, int right, int a, int b) { return npad_pressing(BTN_LEFT_HALF) == left && npad_pressing(BTN_RIGHT_HALF) == right && npad_pressing(fe_btn[1]) == a && npad_pressing(fe_btn[2]) == b; }
static void fe_pair_split(void) {   // a pair on player 1, split by the game
    dm_joy_attach(0, 0); dm_pad_players(1); pad_slots_reset(&g_fe); fe_join(0);
    dm_joy_attach(0, 3); dm_joy_set(0, 0, BTN_LEFT_HALF, 0, 0); dm_joy_set(0, 1, BTN_RIGHT_HALF, 0, 0);
    h_hid_JoySingle(&(uint32_t){0});
}
// What the game reads on No2 between the front end's report of a new controller and the style events that follow it (dm_pad_players takes g_style_lock for each)
static uint32_t g_mid_style, g_mid_calls;
static void mid_read(void) { g_mid_calls++; g_mid_style = h_hid_GetStyle(&(uint32_t){1}); }
static void mid_join(void) { lock_turn = mid_read; }
static int g_prompt_seen_ok;
static void prompt_check_unbench(void) { g_prompt_seen_ok = seen_at(1, 2, 3, 0); }
static _Atomic int g_swap_stop;
static void *swap_seats_thread(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_swap_stop, memory_order_relaxed)) {
        uint64_t s = atomic_load(&g_seats), n;
        do n = seats_trade(s, 0, 1, SEATS_ALL); while (!atomic_compare_exchange_weak(&g_seats, &s, n));
    }
    return NULL;
}
static void t_split_half_npad(void) {
    static uint8_t ev[4][0x40]; uint32_t no2 = 1, other = 9;
    g_mode = 1; ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); h_hid_SetStyles(0x1f); h_hid_HoldType(1);
    // Two people share a pair, then a third controller joins
    fe_pair_split();
    CHECK(h_hid_JoySingleOut(&other, &(uint32_t){0}, 0) && other == 1 && seen_at(1, 2, 0, 0), "a split pair: the left Joy-Con on No1, the right one on No2, and the game is told No2");
    for (uint32_t i = 0; i < 4; i++) h_hid_BindStyleEv(&i, ev[i], 0);
    uint32_t style = h_hid_GetStyle(&no2); g_signals = 0; g_signalled = NULL;
    turn_mutex = &g_style_lock; lock_turn = mid_join;
    CHECK(fe_join(1) == 1, "a third controller: the front end's second slot");
    lock_turn = NULL; CHECK(g_mid_calls == 1 && g_mid_style == style, "a game thread that reads No2 while it joins never sees another controller there");
    CHECK(seen_at(1, 2, 3, 0), "a third controller joins: the right Joy-Con stays on No2, the new controller is on No3");
    CHECK(h_hid_GetStyle(&no2) == style && h_hid_GetJoyAssign(&no2) == 1 && h_hid_GetJoyAssign(&(uint32_t){2}) == 0, "and No2 is still a single JoyRight, No3 a whole controller");
    CHECK(g_signals == 1 && g_signalled == ev[2], "and only No3's style event is signalled");
    CHECK(dm_joy_npad(0, 1) == 1 && dm_player_npad(1) == 2 && dm_players_reported() == 3, "and the numbers for the player lights say so");
    // A controller that was there first leaves
    fe_leave(1); fe_pair_split(); h_hid_JoyDual(&(uint32_t){0}); fe_join(1); h_hid_JoySingle(&(uint32_t){0});
    CHECK(seen_at(1, 3, 2, 0), "a pair split beside a second controller: the right Joy-Con on No3");
    style = h_hid_GetStyle(&(uint32_t){2}); g_signals = 0; g_signalled = NULL;
    fe_leave(1);
    CHECK(seen_at(1, 3, 0, 0) && h_hid_GetStyle(&(uint32_t){2}) == style, "the second controller leaves: the right Joy-Con stays on No3");
    CHECK(g_signals == 1 && g_signalled == ev[1], "and only No2's style event is signalled");
    fe_join(1);
    CHECK(seen_at(1, 3, 2, 0), "it comes back: on No2 again");
    // The pair is one controller again: the others stay, and the next one to join gets the free npad
    fe_leave(1); fe_pair_split(); fe_join(1); fe_join(2);
    CHECK(seen_at(1, 2, 3, 4), "a third and a fourth controller: No3 and No4");
    h_hid_JoyDual(&(uint32_t){0});
    CHECK(seen_at(1, 1, 3, 4), "the pair is one controller again: the others stay on No3 and No4");
    fe_join(3); CHECK(npad_pressing(fe_btn[3]) == 2 && seen_at(1, 1, 3, 4), "the next controller takes No2, the free one");
    fe_leave(3); int32_t info[2]; int8_t arg[8] = {1, 4};
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 3 && seen_at(1, 1, 2, 3), "the controller applet numbers the players anew: No1 to No3");
    fe_leave(2); fe_leave(1); fe_join(1); CHECK(seen_at(1, 1, 2, 0), "and a controller that comes back after the pair joined is on its own npad again");
    // Both pairs of two players are split, and a controller joins
    fe_leave(1); fe_pair_split(); fe_join(1); dm_pad_set_player(1, 0, 0, 0, 0, 0); dm_joy_attach(1, 3); dm_joy_set(1, 0, DM_BTN_MINUS, 0, 0); dm_joy_set(1, 1, DM_BTN_PLUS, 0, 0);
    h_hid_JoySingle(&(uint32_t){2});
    CHECK(seen_at(1, 2, 0, 0) && npad_pressing(DM_BTN_MINUS) == 3 && npad_pressing(DM_BTN_PLUS) == 4, "two split pairs: No1 and No2, No3 and No4");
    ids((uint32_t[]){0, 1, 2, 3, 4, NPAD_HANDHELD}, 6); fe_join(2);
    CHECK(seen_at(1, 2, 0, 5) && npad_pressing(DM_BTN_MINUS) == 3 && npad_pressing(DM_BTN_PLUS) == 4, "a fifth controller: on No5, the halves stay");
    // Handheld mode and back: player 1's pair is on the console, the others keep their npads
    g_mode = 0; dm_hid_opmode_changed();
    CHECK(npad_pressing(DM_BTN_MINUS) == 3 && npad_pressing(DM_BTN_PLUS) == 4 && seen_at(0, 0, 0, 5) && !h_hid_GetStyle(&(uint32_t){1}), "handheld mode: the others stay, player 1's pair is one controller on Handheld");
    g_mode = 1; dm_hid_opmode_changed();
    CHECK(npad_pressing(DM_BTN_MINUS) == 3 && npad_pressing(DM_BTN_PLUS) == 4 && seen_at(1, 2, 0, 5), "docked again: everyone where they were");
    dm_joy_attach(1, 0); dm_joy_set(1, 0, 0, 0, 0); dm_joy_set(1, 1, 0, 0, 0); fe_leave(1); fe_leave(2);
    // While the pair counts as one its second npad is free: whoever took it stays, and the half gets the next one
    fe_pair_split(); h_hid_SetStyles(0x1); fe_join(1);
    CHECK(seen_at(1, 1, 2, 0), "a game without Joy-Con styles: the pair is one controller, the next one on No2");
    h_hid_SetStyles(0x1f); CHECK(seen_at(1, 3, 2, 0), "with Joy-Con styles again: the right Joy-Con on No3");
    // Fewer npads supported: a controller that finds no free one is not used until there is one, and the half stays
    fe_leave(1); fe_pair_split(); ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); fe_join(1);
    CHECK(seen_at(1, 2, 0, 0) && dm_players_reported() == 2, "a game for two: the split pair is both players, a third controller is not used");
    h_hid_JoyDual(&(uint32_t){0}); CHECK(seen_at(1, 1, 2, 0), "the pair is one controller again: the third controller is player 2");
    ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); fe_leave(1); fe_pair_split(); fe_join(1); fe_join(2); h_hid_JoyDual(&(uint32_t){0}); fe_leave(1);
    CHECK(seen_at(1, 1, 0, 4), "a controller that joined beside two halves and another one: on No4");
    ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); CHECK(seen_at(1, 1, 0, 2), "a game for two: it is player 2 on No2");
    arg[1] = 2; CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 2 && seen_at(1, 1, 0, 2), "and still is after the controller applet");
    ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); fe_leave(2); fe_join(1); h_hid_JoySingle(&(uint32_t){0}); fe_leave(1);
    ids((uint32_t[]){0, NPAD_HANDHELD}, 2); CHECK(seen_at(1, 0, 0, 0), "one npad supported: the right Joy-Con is not shown");
    ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); CHECK(seen_at(1, 3, 0, 0), "four again: it is back on No3");
    ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); CHECK(seen_at(1, 2, 0, 0), "No3 not supported and No2 free: on No2");
    ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); CHECK(seen_at(1, 2, 0, 0), "and it stays there");
    // The game swaps the halves (SwapNpadAssignment), then a controller joins and one leaves
    h_hid_Swap(&(uint32_t){0}, &(uint32_t){1}); fe_join(1); CHECK(seen_at(2, 1, 3, 0), "swapped halves, a controller joins: both stay");
    fe_leave(1); CHECK(seen_at(2, 1, 0, 0), "and when it leaves");
    h_hid_Swap(&(uint32_t){0}, &(uint32_t){3}); CHECK(seen_at(2, 4, 0, 0), "the half swapped onto an empty npad: it goes there");
    // The person on the right Joy-Con holds SL + SR: it is a controller of its own (the front end takes it out of the pair, then gives it a slot), still No2
    fe_pair_split(); dm_joy_set(0, 1, 0, 0, 0); dm_joy_attach(0, 1 | DM_JOY_ALONE); int own = pad_slot_take(&g_fe, &g_fe_pad[1], "Pad 1"); dm_pad_players(pad_slot_mask(&g_fe));
    dm_joy_attach(own, 2 | DM_JOY_ALONE); dm_joy_set(own, 1, BTN_RIGHT_HALF, 0, 0); CHECK(seen_at(1, 2, 0, 0), "split on the controllers: the same two npads");
    dm_joy_attach(own, 0); dm_joy_set(own, 1, 0, 0, 0); fe_leave(1);
    // The controller applet: it splits a pair for more players and waits, a controller joins its prompt; canceled, the pair is one again and the controller player 2
    fe_pair_split(); arg[0] = 3; arg[1] = 4; h_hid_JoyDual(&(uint32_t){0}); pad_slot_take(&g_fe, &g_fe_pad[1], "Pad 1"); g_prompt_join = pad_slot_mask(&g_fe); g_prompt_answer = 1;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 3, "the applet for three: a split pair and a controller that joined the prompt");
    dm_pad_set_player(1, fe_btn[1], 0, 0, 0, 0); CHECK(seen_at(1, 2, 3, 0), "the halves on No1 and No2, the controller on No3");
    arg[0] = arg[1] = 1; g_prompt_join = 0; CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 1 && !h_hid_GetStyle(&(uint32_t){1}), "for one player: the pair is one controller, the other is left out");
    arg[0] = arg[1] = 2; CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 2 && seen_at(1, 1, 2, 0), "for two: the controller left out before is player 2 on No2");
    fe_leave(1); arg[0] = 4; arg[1] = 4; pad_slot_take(&g_fe, &g_fe_pad[1], "Pad 1"); g_prompt_join = pad_slot_mask(&g_fe); g_prompt_answer = 0;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_CTRL_CANCELED, "the applet for four, canceled after a controller joined");
    dm_pad_set_player(1, fe_btn[1], 0, 0, 0, 0); CHECK(seen_at(1, 1, 2, 0), "the pair is one controller again, the other is on No2");
    g_prompt_join = 0; g_prompt_answer = -1;
    // Unbenching a controller while a split half sits on its old npad moves the controller first (no collision during the prompt, no inflated count in a 2-player game)
    fe_leave(1); ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); fe_pair_split(); h_hid_JoyDual(&(uint32_t){0}); fe_join(1);
    arg[0] = arg[1] = 1; CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 1, "2-player game: bench player 2");
    h_hid_JoySingle(&(uint32_t){0}); CHECK(seen_at(1, 2, 0, 0), "split half takes No2 while player 2 is benched");
    arg[0] = 3; arg[1] = 4; g_prompt_answer = 0;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_CTRL_CANCELED && info[0] == 2 && seen_at(1, 2, 0, 0), "unbenching on 2 supported npads does not double-count No2 or displace the split half");
    ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); fe_leave(1); fe_pair_split(); h_hid_JoyDual(&(uint32_t){0}); fe_join(1);
    arg[0] = arg[1] = 1; CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 1, "4-player game: bench player 2");
    h_hid_JoySingle(&(uint32_t){0}); CHECK(seen_at(1, 2, 0, 0), "4-player game: split half takes No2");
    arg[0] = 4; arg[1] = 4; g_prompt_seen_ok = 0; g_prompt_check = prompt_check_unbench; g_prompt_answer = 0;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_CTRL_CANCELED && g_prompt_seen_ok && seen_at(1, 2, 3, 0), "unbenching settles player 2 onto No3 before the controller prompt runs");
    g_prompt_check = NULL; g_prompt_answer = -1;
    // split_end clears all matching half nibbles atomically even while npads swap concurrently
    h_hid_JoyDual(&(uint32_t){0});
    {
        pthread_t th; int stranded = 0; atomic_store(&g_swap_stop, 0);
        pthread_create(&th, NULL, swap_seats_thread, NULL);
        for (int i = 0; i < 2000; i++) {
            uint64_t s = atomic_load(&g_seats), n;
            do n = (s & ~(15ull << 36)) | (8ull << 36); while (!atomic_compare_exchange_weak(&g_seats, &s, n));
            split_end(0);
            if (atomic_load(&g_seats) >> 32) { stranded = 1; break; }
        }
        atomic_store(&g_swap_stop, 1); pthread_join(th, NULL);
        atomic_store(&g_seats, SEATS_HOME);
        CHECK(!stranded, "split_end never leaves a split half stranded under concurrent npad swaps");
    }
    // Eight players: every npad is taken
    fe_leave(1); fe_pair_split(); ids((uint32_t[]){0, 1, 2, 3, 4, 5, 6, 7}, 8);
    for (int i = 1; i < DM_PLAYERS - 1; i++) { fe_join(i); CHECK(npad_pressing(fe_btn[i]) == i + 2, "a controller beside a split pair: the next npad"); }
    CHECK(npad_pressing(BTN_RIGHT_HALF) == 2, "six controllers and a split pair: the right Joy-Con on No2");
    for (int i = 1; i < DM_PLAYERS - 1; i++) fe_leave(i);
    CHECK(npad_pressing(BTN_RIGHT_HALF) == 2, "all gone again: still on No2");

    h_hid_JoyDual(&(uint32_t){0}); dm_joy_attach(0, 0); dm_joy_set(0, 0, 0, 0, 0); dm_joy_set(0, 1, 0, 0, 0); dm_pad_players(1);
    for (int i = 0; i < 4; i++) g_style_ev[i] = NULL;
    CHECK(!((uint64_t)atomic_load(&g_seats) >> 32), "no half is left on an npad");
    h_hid_HoldType(0); h_hid_SetStyles(0xffffffffu); ids((uint32_t[]){0, 1, 2, 3}, 4);
}

static int count_substr(const char *hay, const char *needle) {
    int n = 0; size_t len = strlen(needle);
    if (!len) return 0;
    for (const char *p = hay; (p = strstr(p, needle)) != NULL; p += len) n++;
    return n;
}
// DM_IMU_LOG=<n> also logs Switch 1 six-axis setup calls (handles, start, stop, zero-drift: first 8 each, then every n-th) and GetSixAxisSensorStates / GetSixAxisSensorState
// answers (connected and disconnected on separate counters), and imu_env_reread() reloads DM_IMU_LOG live (as DM_CTL "env DM_IMU_LOG=..." does).
static void t_six_log(void) {
    g_mode = 1; dm_pad_players(1); ids((uint32_t[]){0, NPAD_HANDHELD}, 2); h_hid_SetStyles(0x7); g_phone_mode = 0;
    dm_motion_clear(0); dm_motion_clear_hid(0); hwm_clear();
    guest_now = motion_now = 50000000000ull;

    FILE *capture = tmpfile(); int saved = dup(STDERR_FILENO);
    CHECK(capture && saved >= 0, "six log: capture stderr");
    if (!capture || saved < 0) { if (capture) fclose(capture); if (saved >= 0) close(saved); return; }

    uint32_t id = 0, hh_id = NPAD_HANDHELD, hs[2] = {0}, h_disc = 0x2004;
    SixAxisState st[2]; int mode = 2;

    // 1) Off by default: no six-axis lines emitted.
    unsetenv("DM_IMU_LOG"); imu_env_reread();
    fflush(stderr); int redir = dup2(fileno(capture), STDERR_FILENO);
    CHECK(redir >= 0, "six log: redirect stderr (off)");
    if (redir >= 0) {
        CHECK(h_hid_SixHandles(hs, 1, &id, STYLE_FULLKEY) == 1, "six log off: handles unchanged");
        h_hid_SixStart(&hs[0]); h_hid_GyroSet(&hs[0], &mode);
        CHECK(h_hid_SixStates(st, 2, &hs[0]) == 2, "six log off: states unchanged");
        CHECK(h_hid_SixStates(st, 2, &h_disc) == 0, "six log off: disconnected unchanged");
        h_hid_SixStop(&hs[0]);
        fflush(stderr); CHECK(dup2(saved, STDERR_FILENO) >= 0, "six log off: restore stderr");
        int rewound = fseek(capture, 0, SEEK_SET) == 0;
        CHECK(rewound, "six log off: seek capture");
        if (rewound) {
            char buf[4096]; size_t n = fread(buf, 1, sizeof buf - 1, capture); buf[n] = 0;
            CHECK(!strstr(buf, "six "), "six log off: emits no six-axis diagnostic lines");
        }
    }
    fclose(capture);

    // 2) Enabled via imu_env_reread() (DM_IMU_LOG=3): startup burst + throttling, connected live/synthetic + disconnected on independent counters, null safety.
    capture = tmpfile(); CHECK(capture != NULL, "six log: second capture file");
    if (capture) {
        setenv("DM_IMU_LOG", "3", 1); imu_env_reread();
        fflush(stderr); redir = dup2(fileno(capture), STDERR_FILENO);
        CHECK(redir >= 0, "six log: redirect stderr (on)");
        if (redir >= 0) {
            // Setup burst (8) + throttling (calls 8..13 -> only 9 and 12 log -> 8 + 2 = 10 lines total).
            CHECK(h_hid_SixHandles(hs, 1, &id, STYLE_FULLKEY) == 1 && hs[0] == 0x3, "six log: 1 handle for FullKey");
            CHECK(h_hid_SixHandles(hs, 2, &id, STYLE_JOYDUAL) == 2 && hs[0] == 0x5 && hs[1] == 0x10005, "six log: 2 handles for JoyDual");
            CHECK(h_hid_SixHandles(hs, 1, &id, 0) == 0, "six log: 0 handles for empty style");
            CHECK(h_hid_SixHandles(NULL, 1, &id, STYLE_FULLKEY) == 0, "six log: null handle buffer safe");
            for (int i = 0; i < 10; i++) h_hid_SixHandles(hs, 1, &hh_id, STYLE_HANDHELD);
            uint32_t fk = 0x3;
            h_hid_SixStart(&fk); h_hid_SixStart(NULL);
            h_hid_GyroSet(&fk, &mode); h_hid_GyroSet(NULL, NULL);
            h_hid_SixStop(&fk); h_hid_SixStop(NULL);

            // Synthetic connected read #0 (logged), then disconnected reads #0..#2 (#0 logged, must not shift connected cadence),
            // then connected reads #1, #2 (skipped) and live connected read #3 (logged with non-zero yaw + pitch).
            CHECK(h_hid_SixStates(st, 2, &fk) == 2, "six log: synthetic states");
            for (int i = 0; i < 3; i++) CHECK(h_hid_SixStates(st, 2, &h_disc) == 0, "six log: disconnected states");
            CHECK(h_hid_SixStates(st, 2, &fk) == 2, "six log: connected #1");
            h_hid_SixState(&st[0], &fk);   // connected #2 via singular GetSixAxisSensorState
            float a[3] = {0, 0, -1}, w[3] = {0, 0, (float)M_PI};   // +0.5 rev/s yaw
            for (int i = 0; i < 4; i++) {
                motion_now += 5000000ull; guest_now = motion_now;
                dm_motion_set_hid(0, a, w, motion_now);
            }
            CHECK(h_hid_SixStates(st, 2, &fk) == 2 && fabsf(st[0].gyro[2] - 0.5f) < 1e-3f, "six log: live connected #3");
            CHECK(h_hid_SixStates(NULL, 1, &fk) == 0, "six log: null state buffer safe");

            // Reload DM_IMU_LOG=0 live via imu_env_reread(): stops emitting.
            setenv("DM_IMU_LOG", "0", 1); imu_env_reread();
            h_hid_SixHandles(hs, 1, &id, STYLE_FULLKEY);
            h_hid_SixStates(st, 2, &fk);

            fflush(stderr); CHECK(dup2(saved, STDERR_FILENO) >= 0, "six log: restore stderr");
            int rewound = fseek(capture, 0, SEEK_SET) == 0;
            CHECK(rewound, "six log: seek capture");
            if (rewound) {
                char buf[8192]; size_t n = fread(buf, 1, sizeof buf - 1, capture); buf[n] = 0;
                CHECK(count_substr(buf, "six handles ") == 10, "six log: handles logs first 8 calls then every 3rd (10 of 14)");
                CHECK(strstr(buf, "six handles id=0 style=0x1 (active=0x1) n=1 -> k=1 [0x3]") != NULL, "six log: 1-handle line");
                CHECK(strstr(buf, "six handles id=0 style=0x4 (active=0x1) n=2 -> k=2 [0x5, 0x10005]") != NULL, "six log: 2-handle line");
                CHECK(strstr(buf, "six handles id=0 style=0 (active=0x1) n=1 -> k=0") != NULL, "six log: 0-handle line");
                CHECK(strstr(buf, "six start h=0x3 (connected=1)") != NULL && strstr(buf, "six start h=0 (connected=0)") != NULL, "six log: start logged and null-safe");
                CHECK(strstr(buf, "six zerodrift h=0x3 mode=2") != NULL && strstr(buf, "six zerodrift h=0 mode=-1") != NULL, "six log: zerodrift logged and null-safe");
                CHECK(strstr(buf, "six stop h=0x3") != NULL && strstr(buf, "six stop h=0") != NULL, "six log: stop logged and null-safe");
                CHECK(count_substr(buf, "six out h=0x2004 n=2 disconnected (style 0)") == 1, "six log: disconnected logs every 3rd on its own counter");
                CHECK(count_substr(buf, "six out h=0x3 ") == 2, "six log: connected logs calls #0 and #3 (unaffected by disconnected calls)");
                CHECK(strstr(buf, "six out h=0x3 n=2 s=9999..10000 acc +0.000 +0.000 -1.000 G gyro +0.000 +0.000 +0.000 rev/s ang +0.000 +0.000 +0.000 rev dir (+1.000,+0.000,+0.000) (-0.000,+1.000,+0.000) (+0.000,+0.000,+1.000) synthetic (0 held, delay 0.0 ms)") != NULL,
                      "six log: synthetic six out fields and format");
                CHECK(strstr(buf, "gyro +0.000 +0.000 +0.500 rev/s") != NULL && strstr(buf, " live (") != NULL,
                      "six log: live six out carries yaw gyro and live tag");
            }
        }
        fclose(capture);
    }
    close(saved);
    unsetenv("DM_IMU_LOG"); imu_env_reread();
    dm_motion_clear_hid(0); h_hid_SetStyles(0xffffffffu); ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5);
    hwm_clear(); guest_now = motion_now = 1000000000ull; g_phone_mode = -1;
}

// Handheld mode: a controller applet request outside single mode, or for styles without Handheld, takes player 1 off the console and onto No1; one that takes Handheld puts it back
static void t_off_rails(void) {
    static uint8_t e0[0x40], eh[0x40]; int32_t info[2]; int8_t arg[8] = {1, 1, 0, 1}; const uint32_t no1 = 0, hh = NPAD_HANDHELD;
    g_mode = 0; ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); dm_pad_players(1); h_hid_SetStyles(0x1a); dm_hid_opmode_changed();
    h_hid_BindStyleEv(&no1, e0, 0); h_hid_BindStyleEv(&hh, eh, 0);
    arg[5] = 1; g_signals = 0;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 1 && info[1] == NPAD_HANDHELD && g_signals == 0, "single mode takes Handheld: nothing moves");
    arg[5] = 0;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 1 && info[1] == 0, "outside single mode: player 1 is selected on No1");
    CHECK(g_signals == 2 && h_hid_GetStyle(&hh) == 0 && h_hid_GetStyle(&no1) == STYLE_JOYRIGHT, "Handheld is empty and No1 holds a single Joy-Con, both signalled");
    CHECK(dm_player_npad(0) == 0, "player 1's npad is No1");
    dm_pad_set_player(0, DM_BTN_A, 0, 0, 0, 0);
    CHECK(npad_of(0, STYLE_JOYRIGHT).attributes && buttons_of(0, STYLE_JOYRIGHT), "its buttons are read there");
    dm_pad_set_player(0, 0, 0, 0, 0, 0); buttons_of(0, STYLE_JOYRIGHT);
    CHECK(!six_connected(0x4 | NPAD_HANDHELD << 8) && six_connected(0x10007), "six-axis follows player 1 to No1; disconnected Handheld sensor is not connected");
    g_signals = 0; CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[1] == 0 && g_signals == 0, "asked again: the same answer, nothing changes");
    h_hid_SetStyles(0x1f); CHECK(h_hid_GetStyle(&no1) == STYLE_FULLKEY && h_hid_GetStyle(&hh) == 0, "wider styles: still off the console, a whole controller");
    arg[5] = 1; CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[1] == NPAD_HANDHELD && h_hid_GetStyle(&no1) == 0, "single mode again: back on Handheld");
    h_hid_SetStyles(0x18); CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[1] == 0, "styles without Handheld: No1, in single mode too");
    h_hid_SetStyles(STYLE_HANDHELD); CHECK(h_hid_GetStyle(&hh) == STYLE_HANDHELD, "a game that takes only Handheld: back on the console");
    arg[5] = 0; CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[1] == NPAD_HANDHELD, "and it stays there whatever the applet asks");
    h_hid_SetStyles(0x1f); arg[0] = arg[1] = 2; g_signals = 0;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_CTRL_CANCELED && info[1] == NPAD_HANDHELD && g_signals == 0, "too few players, canceled: player 1 keeps its npad without spurious signals");
    // Tabletop 2P with a physical Joy-Con pair: moves off rails and splits; canceled 3P request restores Handheld and rejoins
    dm_joy_attach(0, 3);
    arg[0] = arg[1] = 3;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_CTRL_CANCELED && info[1] == NPAD_HANDHELD && h_hid_GetStyle(&hh) == STYLE_HANDHELD && !atomic_load(&g_pair_split),
          "too few players even after pair split, canceled: back on Handheld and pair rejoined");
    arg[0] = arg[1] = 2;
    CHECK(h_hid_ShowCtrl(info, arg) == RES_OK && info[0] == 2 && info[1] == 0 && h_hid_GetStyle(&no1) == STYLE_JOYLEFT && h_hid_GetStyle(&(uint32_t){1}) == STYLE_JOYRIGHT,
          "tabletop 2P with a Joy-Con pair: off rails and split across No1 and No2");
    dm_joy_attach(0, 0);
    arg[0] = arg[1] = 1; h_hid_ShowCtrl(info, arg); g_mode = 1; dm_hid_opmode_changed(); g_mode = 0; dm_hid_opmode_changed();
    CHECK(h_hid_GetStyle(&hh) == STYLE_HANDHELD && h_hid_GetStyle(&no1) == 0, "docked and back: on Handheld again");
    h_hid_ShowCtrl(info, arg); ids((uint32_t[]){NPAD_HANDHELD}, 1); CHECK(h_hid_GetStyle(&hh) == STYLE_HANDHELD, "No1 no longer supported: back on Handheld");
    g_mode = 1; dm_hid_opmode_changed(); ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); h_hid_SetStyles(0xffffffffu);
}

// A Joy-Con's report as the front ends give it (pad_jc1_mac.h, pad_switch2_apple.m): the pad's merged state and the Joy-Con's own
static void joycon_report(int p, int side, uint64_t buttons, int32_t x, int32_t y) {
    dm_pad_set_player(p, buttons, side ? 0 : x, side ? 0 : y, side ? x : 0, side ? y : 0);
    dm_joy_set(p, side, buttons, x, y);
}
static uint64_t joycon_tap(int side, uint64_t button, uint32_t id, uint32_t style) {   // pressed, read, released, read: what the press's read saw
    joycon_report(0, side, button, 0, 0); uint64_t b = buttons_of(id, style);
    joycon_report(0, side, 0, 0, 0); return buttons_of(id, style) ? ~0ull : b;
}
// Every press reaches the game once: a Joy-Con's is stored in the pad's state and in its own, and the one that is not read must not come out when the pad is read the other way
static void t_joycon_presses_once(void) {
    const uint32_t no1 = NPAD_NO1, hh = NPAD_HANDHELD;
    g_mode = 1; ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); dm_pad_players(1); h_hid_SetStyles(0xffffffffu); dm_hid_opmode_changed(); dm_joy_attach(0, 3);
    joycon_report(0, 0, 0, 0, 0); joycon_report(0, 1, 0, 0, 0); dm_input_hold(1); buttons_of(no1, STYLE_JOYDUAL); dm_input_hold(0); buttons_of(no1, STYLE_JOYDUAL);
    CHECK(h_hid_GetStyle(&no1) == STYLE_JOYDUAL, "docked: the pair is JoyDual on No1");
    CHECK(joycon_tap(1, DM_BTN_A, no1, STYLE_JOYDUAL) == DM_BTN_A && joycon_tap(1, DM_BTN_X, no1, STYLE_JOYDUAL) == DM_BTN_X && joycon_tap(0, DM_BTN_UP, no1, STYLE_JOYDUAL) == DM_BTN_UP,
          "docked: three presses, each read once");
    dm_input_set(DM_BTN_PLUS, 0, 0, 0, 0); dm_input_set(0, 0, 0, 0, 0); buttons_of(no1, STYLE_JOYDUAL);   // the keyboard is not a source of a pad shown as Joy-Cons
    g_mode = 0; dm_hid_opmode_changed();
    CHECK(h_hid_GetStyle(&hh) == STYLE_HANDHELD, "to handheld: the pair is on the console");
    CHECK(buttons_of(hh, STYLE_HANDHELD) == 0, "to handheld: no old press comes again");
    CHECK(joycon_tap(1, DM_BTN_B, hh, STYLE_HANDHELD) == DM_BTN_B && joycon_tap(0, DM_BTN_LEFT, hh, STYLE_HANDHELD) == DM_BTN_LEFT, "handheld: two presses, each read once");
    g_mode = 1; dm_hid_opmode_changed();
    CHECK(buttons_of(no1, STYLE_JOYDUAL) == 0, "docked again: no old press comes again");
    CHECK(joycon_tap(1, DM_BTN_Y, no1, STYLE_JOYDUAL) == DM_BTN_Y, "docked again: a new press is read");
    dm_joy_attach(0, 0);
    CHECK(h_hid_GetStyle(&no1) == STYLE_FULLKEY && buttons_of(no1, STYLE_FULLKEY) == 0, "the Joy-Cons leave: the controller that follows reads no old press");
    dm_joy_attach(0, 3);
    joycon_report(0, 1, DM_BTN_A, 0, 0); joycon_report(0, 1, 0, 0, 0);
    uint64_t first = buttons_of(no1, STYLE_JOYDUAL), second = buttons_of(no1, STYLE_JOYDUAL);
    CHECK(first == DM_BTN_A && second == 0, "a press between two reads still reaches the game, once");
    dm_joy_attach(0, 0); buttons_of(no1, STYLE_FULLKEY); dm_pad_players(1);
}
// Presses made while no npad delivers the controller are not the game's: it reads that player from the moment they join, or from when it supports their npad. What the front end reports
// is kept until a read takes it (a press shorter than a frame), so without a reader every button since came out in the first one
static void stale_taps(int p, uint64_t buttons) {   // one after another, each let go before a read
    for (int i = 0; i < 32; i++) if (buttons >> i & 1) { dm_pad_set_player(p, 1ull << i, 0, 0, 0, 0); dm_pad_set_player(p, 0, 0, 0, 0, 0); }
}
static int stale_n, stale_wrong;
static void stale(const char *what, uint64_t first) {
    char m[160]; snprintf(m, sizeof m, "%s: the first read has no old press", what); stale_n++;
    if (first) { stale_wrong++; fprintf(stderr, "%s: the first read has %#llx\n", what, (unsigned long long)first); }
    CHECK(!first, m);
}
static void t_unread_presses(void) {
    const uint32_t no1 = NPAD_NO1; const uint64_t four = DM_BTN_A | DM_BTN_B | DM_BTN_X | DM_BTN_Y; uint64_t b; int32_t info[2];
    g_mode = 1; g_prompt_answer = -1; dm_joy_attach(0, 0); dm_joy_attach(1, 0); ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); h_hid_SetStyles(0xffffffffu); dm_hid_opmode_changed();
    dm_pad_players(1); buttons_of(no1, STYLE_FULLKEY); dm_pad_players(3); buttons_of(1, STYLE_FULLKEY);

    // The game takes two players and has a menu that reads player 1 only
    stale_taps(1, four); dm_pad_players(1); dm_pad_players(3);
    stale("player 2 left and another controller took the slot", buttons_of(1, STYLE_FULLKEY));
    dm_pad_set_player(1, DM_BTN_A, 0, 0, 0, 0); dm_pad_set_player(1, 0, 0, 0, 0, 0);
    CHECK(buttons_of(1, STYLE_FULLKEY) == DM_BTN_A, "a tap of the new player 2 is read");
    stale_taps(1, four); dm_pad_players(1); dm_pad_players(3); dm_pad_set_player(1, DM_BTN_B, 0, 0, 0, 0); dm_pad_set_player(1, 0, 0, 0, 0, 0);
    b = buttons_of(1, STYLE_FULLKEY); stale("player 2 joins with a press (DM_PAD_PRESS_TO_JOIN)", b & ~(uint64_t)DM_BTN_B); CHECK(b & DM_BTN_B, "and that press is the game's too");

    dm_pad_players(7); buttons_of(2, STYLE_FULLKEY); stale_taps(2, DM_BTN_B | DM_BTN_PLUS); CHECK(!npad_of(2, STYLE_FULLKEY).attributes, "a third controller in a game for two is not used");
    ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); stale("the game takes four players now", buttons_of(2, STYLE_FULLKEY));
    ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); dm_pad_set_player(2, DM_BTN_X, 0, 0, 0, 0); ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5);
    CHECK(buttons_of(2, STYLE_FULLKEY) == DM_BTN_X, "a button still down as the game takes the player is read, as on the Switch"); dm_pad_set_player(2, 0, 0, 0, 0, 0); buttons_of(2, STYLE_FULLKEY);

    int8_t arg[64] = {1, 2}; h_hid_ShowCtrl(info, arg); CHECK(!npad_of(2, STYLE_FULLKEY).attributes, "the controller applet leaves player 3 out"); stale_taps(2, four);
    arg[1] = 4; h_hid_ShowCtrl(info, arg); stale("the controller applet takes player 3 in again", buttons_of(2, STYLE_FULLKEY));

    // The game reads player 1 and 2's npads by turns of its menus: from two players to one, where every controller plays as player 1, and back
    dm_pad_players(3); buttons_of(1, STYLE_FULLKEY); buttons_of(no1, STYLE_FULLKEY);
    stale_taps(1, four); ids((uint32_t[]){0, NPAD_HANDHELD}, 2); stale("one player only now: player 2's controller plays as player 1", buttons_of(no1, STYLE_FULLKEY));
    stale_taps(1, DM_BTN_A); CHECK(buttons_of(no1, STYLE_FULLKEY) == DM_BTN_A, "a tap there is player 1's");
    ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); buttons_of(1, STYLE_FULLKEY);

    // Joy-Cons: a pair that left, and the half of a split pair that has no npad in a game for one player
    dm_joy_attach(1, 3); buttons_of(1, STYLE_JOYDUAL); joycon_report(1, 1, DM_BTN_A | DM_BTN_RSL, 0, 0); joycon_report(1, 0, DM_BTN_UP, 0, 0); joycon_report(1, 1, 0, 0, 0); joycon_report(1, 0, 0, 0, 0);
    dm_joy_attach(1, 0); dm_pad_players(1); dm_pad_players(3); dm_joy_attach(1, 3); stale("a Joy-Con pair left and another took the slot", buttons_of(1, STYLE_JOYDUAL)); dm_joy_attach(1, 0); dm_pad_players(1);
    dm_joy_attach(0, 3); joycon_report(0, 0, 0, 0, 0); joycon_report(0, 1, 0, 0, 0); h_hid_JoySingle(&no1); buttons_of(no1, STYLE_JOYLEFT); buttons_of(1, STYLE_JOYRIGHT);
    ids((uint32_t[]){0, NPAD_HANDHELD}, 2); joycon_report(0, 1, DM_BTN_A, 0, 0); joycon_report(0, 1, DM_BTN_RSR, 0, 0); joycon_report(0, 1, 0, 0, 0); buttons_of(no1, STYLE_JOYLEFT);
    ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); NpadState half = npad_of(1, STYLE_JOYRIGHT); CHECK(half.attributes, "the second half of the split pair has its npad again");
    stale("the second half of a split Joy-Con pair gets an npad again", half.buttons);
    h_hid_JoyDual(&no1); dm_joy_attach(0, 0); buttons_of(no1, STYLE_FULLKEY);

    // A player who is read all along loses no press to a change around them
    dm_pad_players(3); buttons_of(1, STYLE_FULLKEY); buttons_of(no1, STYLE_FULLKEY);
    stale_taps(0, DM_BTN_X); stale_taps(1, DM_BTN_A); dm_pad_players(7); ids((uint32_t[]){0, 1, 2, 3, NPAD_HANDHELD}, 5); dm_pad_players(3);
    CHECK(buttons_of(no1, STYLE_FULLKEY) == DM_BTN_X && buttons_of(1, STYLE_FULLKEY) == DM_BTN_A, "taps of players 1 and 2 as player 3 joins, the game takes four and player 3 leaves: both read");
    stale_taps(0, DM_BTN_B); g_mode = 0; dm_hid_opmode_changed(); CHECK(buttons_of(NPAD_HANDHELD, STYLE_HANDHELD) == DM_BTN_B, "a tap of player 1 as the console leaves the dock: read");
    g_mode = 1; dm_hid_opmode_changed(); stale_taps(0, DM_BTN_Y); dm_joy_attach(0, 3); dm_joy_attach(0, 0); CHECK(buttons_of(no1, STYLE_FULLKEY) == DM_BTN_Y, "a tap of player 1 as its Joy-Cons come and go: read");
    dm_pad_players(1); ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3);
    printf("old presses in the first read: %d of %d ways to become a player\n", stale_wrong, stale_n);
}
// An applet in front (dm_input_hold: an offline web page, hle_web.c): Joy-Cons shown as Joy-Cons are held as every other controller is
static void t_joycon_hold(void) {
    const uint32_t no1 = NPAD_NO1;
    g_mode = 1; ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); dm_pad_players(1); h_hid_SetStyles(0xffffffffu); dm_hid_opmode_changed(); dm_joy_attach(0, 3);
    joycon_report(0, 0, 0, 0, 0); joycon_report(0, 1, 0, 0, 0); buttons_of(no1, STYLE_JOYDUAL);
    dm_input_hold(1);
    joycon_report(0, 1, DM_BTN_A, 0, 0); joycon_report(0, 0, DM_BTN_UP, 20000, 0);
    NpadState st = npad_of(no1, STYLE_JOYDUAL);
    CHECK(st.buttons == 0 && !st.lx && !st.ly && !st.rx && !st.ry, "an applet in front: the game reads no Joy-Con button or stick");
    CHECK(st.attributes == (ATTR_CONNECTED | ATTR_LEFT_CONN | ATTR_RIGHT_CONN), "and the pair stays connected");
    joycon_report(0, 1, 0, 0, 0); joycon_report(0, 0, 0, 0, 0); buttons_of(no1, STYLE_JOYDUAL);
    joycon_report(0, 1, DM_BTN_B, 0, 0); joycon_report(0, 1, 0, 0, 0);   // tapped for the applet, and the game does not read meanwhile
    dm_input_hold(0);
    CHECK(buttons_of(no1, STYLE_JOYDUAL) == 0, "the applet closed: a press made for it is not the game's");
    joycon_report(0, 1, DM_BTN_A, 0, 0); CHECK(buttons_of(no1, STYLE_JOYDUAL) == DM_BTN_A, "and the next press is");
    joycon_report(0, 1, 0, 0, 0); buttons_of(no1, STYLE_JOYDUAL);
    // The two halves of a split pair are held too
    h_hid_JoySingle(&no1); dm_input_hold(1);
    joycon_report(0, 1, DM_BTN_A, 0, 0); joycon_report(0, 0, DM_BTN_UP, 0, 0);
    CHECK(npad_of(no1, STYLE_JOYLEFT).attributes && npad_of(1, STYLE_JOYRIGHT).attributes && !npad_of(no1, STYLE_JOYLEFT).buttons && !npad_of(1, STYLE_JOYRIGHT).buttons, "a split pair: both halves are held");
    joycon_report(0, 1, 0, 0, 0); joycon_report(0, 0, 0, 0, 0); dm_input_hold(0);
    h_hid_JoyDual(&no1); dm_joy_attach(0, 0); buttons_of(no1, STYLE_FULLKEY); dm_pad_players(1);
}
// An offline web page closes on the press (web_apple.m), and dm_input_hold(0) comes while the player's thumb is still on the button: the game must not read that button until it was
// let go once. Every source on its own, as its front end reports it: whole state at each event, so the button still held comes again with every move of a stick
static void src_keyboard(uint64_t b, int32_t x) { dm_input_set(b, x, 0, 0, 0); }
static void src_pad(uint64_t b, int32_t x) { dm_pad_set(b, x, 0, 0, 0); }
static void src_pad2(uint64_t b, int32_t x) { dm_pad_set_player(1, b, x, 0, 0, 0); }
static void src_script(uint64_t b, int32_t x) { script_set(b, x, 0, 0, 0); }
static void src_script2(uint64_t b, int32_t x) { script_set_player(1, b, x, 0, 0, 0); }
static void src_joy_left(uint64_t b, int32_t x) { joycon_report(0, 0, b, x, 0); }
static void src_joy_right(uint64_t b, int32_t x) { joycon_report(0, 1, b, x, 0); }
static void hold_over(void) { dm_input_hold(0); }
static void t_hold_end(void) {
    enum { WHOLE, PAIR, SPLIT, HALF };   // player 1's controller: a whole one, a Joy-Con pair on one npad or on two, one Joy-Con on its own
    static const struct { const char *name; void (*report)(uint64_t, int32_t); int joy; uint32_t id, style; uint64_t closes, other; } src[] = {
        {"keyboard / touch gamepad", src_keyboard, WHOLE, NPAD_NO1, STYLE_FULLKEY, DM_BTN_B, DM_BTN_A},
        {"player 1's controller", src_pad, WHOLE, NPAD_NO1, STYLE_FULLKEY, DM_BTN_B, DM_BTN_A},
        {"player 2's controller", src_pad2, WHOLE, 1, STYLE_FULLKEY, DM_BTN_B, DM_BTN_A},
        {"DM_KEYS / DM_CTL", src_script, WHOLE, NPAD_NO1, STYLE_FULLKEY, DM_BTN_B, DM_BTN_A},
        {"DM_KEYS / DM_CTL, player 2", src_script2, WHOLE, 1, STYLE_FULLKEY, DM_BTN_B, DM_BTN_A},
        {"Joy-Con pair, right", src_joy_right, PAIR, NPAD_NO1, STYLE_JOYDUAL, DM_BTN_B, DM_BTN_A},
        {"Joy-Con pair, left", src_joy_left, PAIR, NPAD_NO1, STYLE_JOYDUAL, DM_BTN_DOWN, DM_BTN_RIGHT},
        {"split pair, second half", src_joy_right, SPLIT, 1, STYLE_JOYRIGHT, DM_BTN_RSR, DM_BTN_RSL},
        {"split pair, first half", src_joy_left, SPLIT, NPAD_NO1, STYLE_JOYLEFT, DM_BTN_DOWN, DM_BTN_LSL},
        {"one Joy-Con", src_joy_right, HALF, NPAD_NO1, STYLE_JOYRIGHT, DM_BTN_B, DM_BTN_RSL},
    };
    const uint32_t no1 = NPAD_NO1; int leaks = 0;
    #define GAME() (npad_of(src[i].id, src[i].style).buttons & 0x0f00ffffull)
    #define SRC(c, what) do { char m_[160]; snprintf(m_, sizeof m_, "%s: %s", src[i].name, what); CHECK(c, m_); } while (0)
    g_mode = 1; ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); dm_pad_players(3); h_hid_SetStyles(0xffffffffu); dm_hid_opmode_changed();
    for (size_t i = 0; i < sizeof src / sizeof *src; i++) {
        const uint64_t b = src[i].closes, o = src[i].other; void (*report)(uint64_t, int32_t) = src[i].report;
        if (src[i].joy) { dm_pad_players(1); dm_joy_attach(0, src[i].joy == HALF ? 2 | DM_JOY_ALONE : 3); if (src[i].joy == SPLIT) h_hid_JoySingle(&no1); }
        report(0, 0); GAME();
        SRC(npad_of(src[i].id, src[i].style).attributes & ATTR_CONNECTED, "the game sees this controller");
        dm_input_hold(1); report(b, 0); uint64_t behind = GAME();
        dm_input_hold(0); uint64_t closed = GAME();
        report(b, 300); uint64_t moved = GAME();
        if (closed | moved) { leaks++; fprintf(stderr, "%s: the page is up: the game reads %#llx; closed: %#llx; the stick moves: %#llx\n", src[i].name, (unsigned long long)behind, (unsigned long long)closed, (unsigned long long)moved); }
        SRC(!behind, "nothing while the page is up");
        SRC(!closed, "the button that closed the page is still down and not the game's");
        SRC(!moved, "nor when the controller reports it again");
        report(b | o, 300); SRC(GAME() == o, "another button pressed meanwhile is the game's at once");
        report(b, 0); SRC(!GAME(), "that one let go");
        report(0, 0); SRC(!GAME(), "let go: nothing");
        report(b, 0); SRC(GAME() == b, "pressed again: the game's");
        report(0, 0); GAME();
        dm_input_hold(1); report(b, 0); dm_input_hold(0); report(0, 0); report(b, 0);
        SRC(GAME() == b && GAME() == b, "let go and pressed again between two reads: a press, held");
        report(0, 0); SRC(!GAME(), "and let go");
        dm_input_hold(1); report(b, 0); dm_input_hold(0); report(0, 0); report(b, 0); report(0, 0);
        uint64_t tap = GAME(); SRC(tap == b && !GAME(), "let go and tapped between two reads: one press");
        report(b, 0); GAME(); dm_input_hold(1); GAME(); dm_input_hold(0);
        SRC(!GAME(), "a button held since before the page: not a new press when it closes");
        report(0, 0); GAME();
        dm_input_hold(1); report(0, 20000); dm_input_hold(0);
        NpadState s = npad_of(src[i].id, src[i].style);
        SRC(s.lx == 20000 || s.rx == 20000, "a tilted stick is the game's as soon as the page closes");
        report(0, 0); GAME();
        if (src[i].joy) { if (src[i].joy == SPLIT) h_hid_JoyDual(&no1); dm_joy_attach(0, 0); dm_pad_players(3); buttons_of(no1, STYLE_FULLKEY); }
    }
    printf("the button that closes the page reached the game from %d of %zu sources\n", leaks, sizeof src / sizeof *src);

    // A one-player game reads every controller as player 1: player 2's held button waits, the same button of player 1's controller does not
    ids((uint32_t[]){0, NPAD_HANDHELD}, 2);
    dm_input_hold(1); dm_pad_set_player(1, DM_BTN_B, 0, 0, 0, 0); dm_input_hold(0);
    CHECK(!buttons_of(no1, STYLE_FULLKEY), "a one-player game: the second controller's button that closed the page is not player 1's press");
    dm_pad_set(DM_BTN_B, 0, 0, 0, 0); CHECK(buttons_of(no1, STYLE_FULLKEY) == DM_BTN_B, "a one-player game: the first controller's B is");
    dm_pad_set(0, 0, 0, 0, 0); CHECK(!buttons_of(no1, STYLE_FULLKEY), "a one-player game: let go there, still held here: nothing");
    dm_pad_set_player(1, 0, 0, 0, 0, 0); buttons_of(no1, STYLE_FULLKEY);
    ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3);

    // The page's end opens another one while the button is down: that page takes it as a press once it was let go, as the game does
    uint64_t pb; int32_t pa[4];
    dm_input_hold(1); dm_pad_set(DM_BTN_B, 0, 0, 0, 0); dm_input_hold(0); dm_input_hold(1); dm_input_peek(&pb, pa);   // as web_apple.m startInput, which leaves out what this returns
    dm_input_peek(&pb, pa); CHECK(!pb, "a second page: the button that closed the first is no press in it");
    dm_pad_set(0, 0, 0, 0, 0); dm_pad_set(DM_BTN_B, 0, 0, 0, 0); dm_input_peek(&pb, pa); CHECK(pb == DM_BTN_B, "a second page: pressed again it is");
    dm_input_hold(0); CHECK(!buttons_of(no1, STYLE_FULLKEY), "a second page: and closes that one without reaching the game");
    dm_pad_set(0, 0, 0, 0, 0); buttons_of(no1, STYLE_FULLKEY);

    // The controller goes away with the button down; the one that takes its slot starts fresh
    dm_input_hold(1); dm_pad_set_player(1, DM_BTN_B, 0, 0, 0, 0); dm_input_hold(0);
    dm_pad_players(1); dm_pad_players(3); dm_pad_set_player(1, DM_BTN_B, 0, 0, 0, 0);
    CHECK(buttons_of(1, STYLE_FULLKEY) == DM_BTN_B, "a controller that left with the button down: the next one's first press is the game's");
    dm_pad_set_player(1, 0, 0, 0, 0, 0); buttons_of(1, STYLE_FULLKEY);

    // The page ends on the front end's thread while the game's is in the middle of a read, after it took the buttons (DM_REC's lock is a point in between)
    dm_input_hold(1); dm_pad_set(DM_BTN_B, 0, 0, 0, 0);
    atomic_store(&g_rec_on, 1); turn_mutex = &g_rec_mu; lock_turn = hold_over; uint64_t during = buttons_of(no1, STYLE_FULLKEY);
    turn_mutex = NULL; atomic_store(&g_rec_on, 0); memset(g_rec, 0, sizeof g_rec);
    CHECK(!lock_turn && !during && !buttons_of(no1, STYLE_FULLKEY), "a read under way as the page ends does not see the button either");
    dm_pad_set(0, 0, 0, 0, 0); buttons_of(no1, STYLE_FULLKEY);
    // An unmatched dm_input_hold(0) neither drops held gameplay buttons nor underflows g_hold
    dm_pad_set(DM_BTN_A, 0, 0, 0, 0); dm_input_hold(0);
    CHECK(buttons_of(no1, STYLE_FULLKEY) == DM_BTN_A, "unmatched dm_input_hold(0) is a no-op and does not underflow");
    dm_pad_set(0, 0, 0, 0, 0); buttons_of(no1, STYLE_FULLKEY); dm_pad_players(1);
    #undef GAME
    #undef SRC
}
// The host's own boxes over the game (front.h): the software keyboard, the user selector and an error. The box blocks the thread that opened it; the game's other threads read their
// controllers on, and an iPhone reports the controllers all the while. None of it is the game's. The three services are the real ones, linked in and called through their
// take-overs; the front end's part is box_up below, in which a controller is used while the box is up, as DmGamepad.m reports it: all released as the box comes up, then whole states
int dm_sdk_major(void) { return 18; }
size_t dm_sdk_swkbd_workbuf_offset(void) { return 0; }
void guest_clock_freeze_for(int reason, int on) { (void)reason; (void)on; }
void dm_thread_native_wait(int entering) { (void)entering; }
int dm_account_create_user(int user) { (void)user; return -1; }
void dm_account_nickname(int user, char *out, size_t cap) { snprintf(out, cap, "Player %d", user + 1); }
int dm_account_preselected_user(void) { return 0; }
int dm_account_user(const void *uid) { return dm_uid_user(uid); }
unsigned dm_account_users(void) { return 3; }
static int box_window = 1, box_calls; static uint64_t box_read; static void (*box_inside)(void);
void *front_metal_layer(void) { return box_window ? &box_window : NULL; }
static uint64_t box_game(void) { return npad_of(NPAD_NO1, STYLE_FULLKEY).buttons & 0x0f00ffffull; }
static void box_up(void) {
    box_calls++;
    if (!box_window) return;
    dm_pad_set(0, 0, 0, 0, 0);
    dm_pad_set(DM_BTN_DOWN, 0, 0, 0, 0); box_read |= box_game();   // down is held, B tapped, then
    dm_pad_set(0, 0, 0, 0, 0); dm_pad_set(DM_BTN_B, 0, 0, 0, 0); dm_pad_set(0, 0, 0, 0, 0);
    if (box_inside) { box_inside(); dm_pad_set(0, 0, 0, 0, 0); }
    dm_pad_set(DM_BTN_A, 0, 0, 0, 0); box_read |= box_game();      // A pressed, and the box closes with A down
}
int front_text_input(const char *title, const char *sub, const char *guide, const char *initial, int min_chars, int max_chars, char *out, int out_cap) {
    (void)title; (void)sub; (void)guide; (void)initial; (void)min_chars; (void)max_chars; box_up(); if (!box_window) return -1;
    snprintf(out, (size_t)out_cap, "Link"); return 1; }
int front_message(const char *title, const char *text) { (void)title; (void)text; box_up(); return box_window ? 1 : -1; }
int front_user_select(const front_user *users, int count, int allow_create, int allow_skip) { (void)users; (void)count; (void)allow_create; (void)allow_skip; box_up(); return 1; }
static void *box_hook(const char *name) {
    unsigned long bytes = 0; const hle_force_ent *e = (const hle_force_ent *)getsectiondata(&_mh_execute_header, "__DATA", "swforce", &bytes);
    for (size_t i = 0; e && i < bytes / sizeof *e; i++) if (!strcmp(e[i].name, name)) return e[i].fn;
    fprintf(stderr, "t_hid: %s is not taken over\n", name); exit(1);
}
static char box_text[32]; static int box_entered;
static void box_enter(const void *arg) { (void)arg; box_entered++; }
static int box_keyboard(void) {
    static uint8_t arg[0x600]; struct { void *buf; uint64_t cap; } str = {box_text, sizeof box_text}; int32_t max = 8; memcpy(arg + 0x3ac, &max, 4);   // the buffer and the most characters
    return ((Result (*)(void *, const void *))box_hook("_ZN2nn5swkbd12ShowKeyboardEPNS0_6StringERKNS0_15ShowKeyboardArgE"))(&str, arg) == 0;
}
static int box_inline_keyboard(void) {
    static uint64_t kb[64]; static const uint8_t arg[0x80]; int entered = box_entered;
    ((unsigned (*)(void *, void *))box_hook("_ZN2nn5swkbd14InlineKeyboard10InitializeEPv"))(kb, NULL);
    ((void (*)(void *, void (*)(const void *)))box_hook("_ZN2nn5swkbd14InlineKeyboard23SetDecidedEnterCallbackEPFvPKNS0_15DecidedEnterArgEE"))(kb, box_enter);
    ((void (*)(void *, const void *))box_hook("_ZN2nn5swkbd14InlineKeyboard6AppearERKNS0_9AppearArgE"))(kb, arg);
    for (int i = 0; i < 4 && box_entered == entered; i++) ((int (*)(void *))box_hook("_ZN2nn5swkbd14InlineKeyboard4CalcEv"))(kb);   // shown first, asked on a later frame
    ((void (*)(void *))box_hook("_ZN2nn5swkbd14InlineKeyboard8FinalizeEv"))(kb);
    return box_entered == entered + 1;
}
static int box_users(void) {
    uint64_t uid[2] = {0}; static const uint8_t settings[0x98];
    return ((Result (*)(void *, const void *))box_hook("_ZN2nn7account16ShowUserSelectorEPNS0_3UidERKNS0_21UserSelectionSettingsE"))(uid, settings) == 0 && dm_uid_user(uid) == 1;
}
static int box_error(void) { ((void (*)(Result))box_hook("_ZN2nn3err9ShowErrorENS_6ResultE"))(0x2a2); return 1; }
static void box_over_error(void) { box_inside = NULL; box_keyboard(); }   // each service shows one box at a time
static void box_over(void) { box_inside = NULL; box_error(); }
static void t_applet_boxes(void) {
    static const struct { const char *name; int (*open)(void); } box[] = {
        {"software keyboard", box_keyboard}, {"inline keyboard", box_inline_keyboard}, {"user selector", box_users}, {"error", box_error}};
    int leaks = 0;
    #define BOX(c, what) do { char m_[160]; snprintf(m_, sizeof m_, "%s: %s", box[i].name, what); CHECK(c, m_); } while (0)
    unsetenv("DM_KBD"); unsetenv("DM_KEYS"); unsetenv("DM_CTL");
    g_mode = 1; ids((uint32_t[]){0, 1, NPAD_HANDHELD}, 3); dm_pad_players(1); h_hid_SetStyles(0xffffffffu); dm_hid_opmode_changed(); dm_pad_set(0, 0, 0, 0, 0); box_game();
    for (size_t i = 0; i < sizeof box / sizeof *box; i++) {
        box_read = 0; box_calls = 0;
        BOX(box[i].open() && box_calls == 1, "it is shown and answered");
        uint64_t closed = box_game(); dm_pad_set(DM_BTN_A, 300, 0, 0, 0); closed |= box_game();
        if (box_read | closed) { leaks++; fprintf(stderr, "%s: the game reads %#llx while the box is up, %#llx after it\n", box[i].name, (unsigned long long)box_read, (unsigned long long)closed); }
        BOX(!box_read, "no press in it reaches the game's other threads");
        BOX(!closed, "nor once it is closed: a tap in it, or the A still down");
        dm_pad_set(0, 0, 0, 0, 0); box_game(); dm_pad_set(DM_BTN_A, 0, 0, 0, 0); BOX(box_game() == DM_BTN_A, "the next A is the game's");
        dm_pad_set(0, 0, 0, 0, 0); box_game();
        box_read = 0; box_calls = 0; box_inside = box[i].open == box_error ? box_over_error : box_over; BOX(box[i].open() && box_calls == 2, "a second one comes up over it");
        BOX(!box_read && !box_game(), "the input is still held once that one is closed");
        dm_pad_set(0, 0, 0, 0, 0); box_game(); dm_pad_set(DM_BTN_A, 0, 0, 0, 0); BOX(box_game() == DM_BTN_A, "and given back once both are");
        dm_pad_set(0, 0, 0, 0, 0); box_game();
    }
    printf("presses made while a box was over the game reached it from %d of %zu boxes\n", leaks, sizeof box / sizeof *box);

    // Without a window nothing is shown: a held button stays the game's (scripted or not)
    box_window = 0; dm_pad_set(DM_BTN_A, 0, 0, 0, 0); CHECK(box_game() == DM_BTN_A, "windowless non-scripted: A is down");
    box_error(); CHECK(box_game() == DM_BTN_A, "windowless non-scripted: error dialog holds nothing");
    dm_pad_set(0, 0, 0, 0, 0); box_game();
    setenv("DM_KEYS", "A:1", 1); script_set(DM_BTN_A, 0, 0, 0, 0); CHECK(box_game() == DM_BTN_A, "a scripted run: A is down");
    box_keyboard(); CHECK(box_game() == DM_BTN_A, "a scripted run without a window: A is still down after ShowKeyboard");
    box_users(); box_error(); CHECK(box_game() == DM_BTN_A, "a scripted run without a window: and after the user selector and an error");
    box_window = 1; box_calls = 0; box_users(); box_error(); CHECK(!box_calls && box_game() == DM_BTN_A, "a scripted run with a window: the selector and the error show nothing and hold nothing");
    setenv("DM_KBD", "Zelda", 1); box_keyboard(); CHECK(!box_calls && box_game() == DM_BTN_A && !memcmp(box_text, "Z\0e\0l", 5), "DM_KBD answers the keyboard, which holds nothing");
    unsetenv("DM_KBD"); unsetenv("DM_KEYS"); script_set(0, 0, 0, 0, 0); box_game();
    #undef BOX
}

static void run_ctl_texraw(const char *arg) {
    char buf[256];
    snprintf(buf, sizeof buf, "%s", arg);
    ctl_texraw(buf);
}
static void t_ctl_texraw(void) {
    texraw_calls = 0; texraw_serial = 0; texraw_level = 99; texraw_path[0] = 0;
    run_ctl_texraw("37 /tmp/a.raw");
    CHECK(texraw_calls == 1 && texraw_serial == 37 && texraw_level == 0 && !strcmp(texraw_path, "/tmp/a.raw"),
          "ctl_texraw: bare serial defaults to level 0");
    run_ctl_texraw("37.4 /tmp/mip.raw");
    CHECK(texraw_calls == 2 && texraw_serial == 37 && texraw_level == 4 && !strcmp(texraw_path, "/tmp/mip.raw"),
          "ctl_texraw: serial.level parses explicit mip level");
    run_ctl_texraw(" \t 42.12\t/tmp/my mip.raw");
    CHECK(texraw_calls == 3 && texraw_serial == 42 && texraw_level == 12 && !strcmp(texraw_path, "/tmp/my mip.raw"),
          "ctl_texraw: leading/tab whitespace and spaces in path are handled");
    const char *bad[] = {
        "", "   ", "-1 /tmp/a", "37. /tmp/a", "37.a /tmp/a", "37.4x /tmp/a", "37x /tmp/a",
        "37 ", "37.4 ", "37.4294967296 /tmp/a", "999999999999999999999 /tmp/a",
    };
    int before = texraw_calls;
    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) run_ctl_texraw(bad[i]);
    CHECK(texraw_calls == before, "ctl_texraw: malformed, missing-path, and overflow inputs are rejected");
}

int main(void) {
    CHECK(setenv("DM_RUMBLE_LOG", "1", 1) == 0, "enable rumble diagnostics");
    setenv("DM_IMU_DELAY", "0", 1);   // the tests of the live history read it at the present; t_live_delay checks the playout delay
    // The plumbing tests (streams, interpolation, dither, pairs) were written with the samples negated: they keep that (DM_IMU_*_SIGN=-1); t_npad_imu_samples and
    // t_imu_conversion check the host's own signs
    setenv("DM_IMU_ACC_SIGN", "-1", 1); setenv("DM_IMU_GYRO_SIGN", "-1", 1);
    t_npad_imu();
    t_icon_decoration();
    t_slots();
    t_npads();
    t_script();
    t_vibration();
    t_opmode();
    t_off_rails();
    t_joycons();
    t_joycon_presses_once();
    t_unread_presses();
    t_joycon_hold();
    t_hold_end();
    t_applet_boxes();
    t_joycon_vibration_lifetime();
    t_unsupported_style();
    t_single_joy_fallback();
    t_style_read_snapshot();
    t_jcms();
    t_rumble_log();
    t_motion_threads();
    t_motion_live();
    t_stick_motion();
    t_motion_hid();
    t_npad_imu_samples();
    t_imu_noise();
    t_imu_sdk_handles();
    t_live_ring();
    t_live_edges();
    t_live_rest();
    t_single_joy_as_pair();
    t_live_still_dither();
    t_pair_halves();
    t_six_rest_joycon();
    t_live_delay();
    t_live_delay_paths();
    t_live_delay_swap();
    t_imu_conversion();
    t_live_pinned();
    t_pair_half_pause();
    t_six_ic_info();
    t_six_log();
    t_touch_sampling();
    t_rec();
    {
        const uint32_t id = NPAD_NO1;
        uint64_t handle = UINT64_MAX;
        CHECK(!h_hidbus_GetBusHandle(&handle, &id, 2), "an external controller bus handle is unavailable");
        CHECK(handle == UINT64_MAX, "a failed bus lookup leaves the handle untouched");
    }
    {   // Mouse history by handle, as polled by Cyberpunk 2077.
        const uint32_t handle = 0;
        uint64_t state[5] = {1, 2, 3, 4, 5};
        h_hid_InitMouseHandle(&handle);
        CHECK(h_hid_MouseStatesHandle(state, 1, &handle) == 0, "a disconnected mouse has no history by handle");
        CHECK(!memcmp(state, (uint64_t[]){1, 2, 3, 4, 5}, sizeof state), "zero mouse samples leave the caller's history untouched");
    }
    {   // Single mouse state by handle (SDK 22, e.g. Ooe / libunas.nro): zeroes 0x28 bytes and advances the sampling number.
        const uint32_t handle = 0;
        uint64_t first[5] = {1, 2, 3, 4, 5}, second[5] = {9, 9, 9, 9, 9};
        h_hid_MouseStateHandle(first, &handle);
        h_hid_MouseStateHandle(second, &handle);
        CHECK(first[0] > 0 && second[0] == first[0] + 1, "single mouse state by handle advances the sampling number");
        CHECK(!first[1] && !first[2] && !first[3] && !first[4] && !second[1] && !second[2] && !second[3] && !second[4],
              "single mouse state by handle zeroes all fields after the sampling number");
    }
    {   // Nmouse with no device (SDK 21's forms): the pointer range is kept, the merged handle 0 takes settings, the standard mouse and the handle queries report nothing
        int w = 0, h = 0; uint64_t std = 7; uint32_t npad = 9;
        h_hid_NmouseInitT(NULL, 0, 1920, 1080, 1); h_hid_NmouseGetRange(&w, &h);
        CHECK(w == 1920 && h == 1080, "InitializeNmouse with a pointer type keeps the range");
        h_hid_NmouseSetRange(1280, 720); h_hid_NmouseGetRange(&w, &h);
        CHECK(w == 1280 && h == 720, "SetNmousePointerRanges is what GetNmousePointerRanges reads");
        CHECK(!h_hid_NmouseStd(&std) && std == 7, "no standard mouse handle");
        uint64_t merged = 1; CHECK(h_hid_NmouseMerged(&merged) && merged == 0, "the merged handle is 0");
        CHECK(h_hid_NmouseEnable(merged, 0x101) && h_hid_NmousePos(merged, 10, 10), "the merged handle takes the pointer settings (a bool argument's high bits ignored)");
        CHECK(!h_hid_NmouseEnable(5, 1) && !h_hid_NmousePos(5, 0, 0), "an unknown handle does not");
        CHECK(!h_hid_NmouseState(NULL, merged) && !h_hid_NmouseNpad(&npad, merged) && npad == 9, "no state and no controller behind the merged handle");
    }
    {   // DM_PAD_PRESS_TO_JOIN=1: the lowest free slot at the first press, not the slot a controller of that name held before
        pad_slots q = {0}; static char x, y, z;   // distinct addresses
        CHECK(pad_slot_take_lowest(&q, &x, "Pro Controller") == 0, "press: the first to press is player 1");
        CHECK(pad_slot_take_lowest(&q, &y, "Pro Controller") == 1, "press: the next is player 2, even of the same model");
        CHECK(pad_slot_take_lowest(&q, &x, "Pro Controller") == 0, "press: pressing again keeps the slot");
        pad_slot_free(&q, &x);
        CHECK(pad_slot_take_lowest(&q, &z, "Xbox Wireless Controller") == 0, "press: a freed player 1 goes to whoever presses next, whatever its name");
        pad_slots f = {0}; static char o[DM_PLAYERS + 1];
        for (int i = 0; i < DM_PLAYERS; i++) pad_slot_take_lowest(&f, &o[i], "pad");
        CHECK(pad_slot_take_lowest(&f, &o[DM_PLAYERS], "pad") == -1, "press: none left when every player is held");
        CHECK(pad_slot_take_lowest(&f, NULL, "pad") == -1, "press: no owner, no slot");
        // Reassign Players clears slots and remembered names, and waits for a held button to release before rejoining
        pad_slots r = {0};
        CHECK(pad_slot_take(&r, &x, "Xbox 1") == 0 && pad_slot_take(&r, &y, "Xbox 2") == 1, "reassign: initial slots 1 and 2");
        pad_slots_reset(&r);
        pad_slot_hold_until_release(&r, &x);
        CHECK(!pad_slot_mask(&r) && !pad_slot_ready(&r, &x, DM_BTN_A), "reassign: held button on old P1 does not immediately rejoin");
        CHECK(pad_slot_ready(&r, &y, DM_BTN_A) && pad_slot_take_lowest(&r, &y, "Xbox 2") == 0, "reassign: second pad takes player 1");
        CHECK(!pad_slot_ready(&r, &x, 0) && pad_slot_ready(&r, &x, DM_BTN_A) && pad_slot_take_lowest(&r, &x, "Xbox 1") == 1, "reassign: released then pressed pad takes player 2");
        pad_slots_reset(&r);
        pad_slot_hold_until_release(&r, &x);
        CHECK(pad_slot_free(&r, &x) == -1 && pad_slot_ready(&r, &x, DM_BTN_A), "reassign: disconnect clears held-until-release entry so a reused address is not blocked");
    }
    t_bind_gap();
    t_lone_joydual();
    t_resort_split();
    t_split_half_npad();
    t_ctl_texraw();
    printf("hid players: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
