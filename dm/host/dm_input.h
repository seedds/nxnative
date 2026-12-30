// Front end (Mac keyboard / iOS touchscreen) -> nn::hid input state. Button bits match nn::hid::NpadButton:
// A0 B1 X2 Y3 StickL4 StickR5 L6 R7 ZL8 ZR9 Plus10 Minus11 Left12 Up13 Right14 Down15; sticks ±32767.
#pragma once
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
// Button bits (= nn::hid::NpadButton bit order; the DM_KEYS key-name table in hle_hid.c is generated from here). Frontends always compose buttons from these names.
enum {
    DM_BTN_A = 1u << 0, DM_BTN_B = 1u << 1, DM_BTN_X = 1u << 2, DM_BTN_Y = 1u << 3,
    DM_BTN_LS = 1u << 4, DM_BTN_RS = 1u << 5, DM_BTN_L = 1u << 6, DM_BTN_R = 1u << 7,
    DM_BTN_ZL = 1u << 8, DM_BTN_ZR = 1u << 9, DM_BTN_PLUS = 1u << 10, DM_BTN_MINUS = 1u << 11,
    DM_BTN_LEFT = 1u << 12, DM_BTN_UP = 1u << 13, DM_BTN_RIGHT = 1u << 14, DM_BTN_DOWN = 1u << 15,
    // Joy-Con rail buttons (NpadButton 24..27). For whole controllers, use RSL/RSR to request SL/SR on the single Joy-Con shown to the game.
    DM_BTN_LSL = 1u << 24, DM_BTN_LSR = 1u << 25, DM_BTN_RSL = 1u << 26, DM_BTN_RSR = 1u << 27,
};
#define DM_BTN_GL    (1ull << 61)   // not an NpadButton: Switch 2 GL back button, assigned via DM_PAD_MAP (input_map.h); never reaches the game's buttons directly
#define DM_BTN_GR    (1ull << 62)   // not an NpadButton: Switch 2 GR back button, assigned via DM_PAD_MAP (input_map.h); never reaches the game's buttons directly
#define DM_BTN_SHAKE (1ull << 63)   // not an NpadButton: the controller is shaken while set (its six-axis sensor, hle_hid.c); never reaches the game's buttons
// Face buttons by position (the default): right A, bottom B, top X, left Y, as on a Switch controller, so the game's prompts point at the right place but an Xbox pad's letters
// differ. DM_PAD_LETTERS=1 (the Buttons by letter setting): a pad with an Xbox pad's letters (A bottom, B right, X left, Y top) presses the Switch button of the letter it shows.
// Nintendo's pads have the Switch's letters at the Switch's places and do not change. Cached atomically (0 uncached, 1 off, 2 on; dm_pad_letters_reset clears it for tests).
// dm_face_by_letter turns the buttons of the positions into those of the letters (A and B, X and Y trade places); the non-Nintendo pad readers call it:
// GameController (pad_apple.h), raw HID (pad_hid.h), Steam Controllers (pad_steam.h, pad_triton.h), USB Xbox One GIP (pad_gip.h), and USB Xbox 360 XUSB (pad_xusb.h).
static inline _Atomic int *dm_pad_letters_cache_(void) {
    static _Atomic int cached;
    return &cached;
}
static inline int dm_pad_letters(void) {
    _Atomic int *cached = dm_pad_letters_cache_();
    int raw = atomic_load_explicit(cached, memory_order_relaxed);
    if (!raw) {
        const char *e = getenv("DM_PAD_LETTERS");
        raw = (e && atoi(e) > 0) ? 2 : 1;
        atomic_store_explicit(cached, raw, memory_order_relaxed);
    }
    return raw == 2;
}
static inline void dm_pad_letters_reset(void) {
    atomic_store_explicit(dm_pad_letters_cache_(), 0, memory_order_relaxed);
}
static inline uint64_t dm_face_by_letter(uint64_t m) {
    return (m & ~(uint64_t)(DM_BTN_A | DM_BTN_B | DM_BTN_X | DM_BTN_Y)) |
           ((m & (DM_BTN_A | DM_BTN_X)) << 1) | ((m & (DM_BTN_B | DM_BTN_Y)) >> 1);
}
#define DM_STICK_MAX 32767
void dm_input_set(uint64_t buttons, int32_t lx, int32_t ly, int32_t rx, int32_t ry);
uint64_t dm_input_samples(void);   // Cumulative number of times the game has sampled the controller
// The cheat VM's key mask (hle_cheats.c): every input source's button bits (0..15 in the enum above) ORed and the
// merged axes' eight stick-direction bits (16..23), one flat bitset. Rail buttons are excluded, and the game's own reads keep their latches.
uint64_t dm_cheats_keys(void);
// Physical controller path (Mac / iOS GameController): stored separately from keyboard / touch and scripted input (DM_KEYS / DM_CTL); when the game reads player 1,
// buttons are ORed bitwise and each stick axis takes whichever source is deflected more. All 0 when no controller is connected.
// dm_pad_set is player 1's controller (DM_BTN_SHAKE counts there only); dm_pad_set_player sets player n + 1's, which the game reads on its own npad (hle_hid.c) while
// dm_pad_players has its bit set; a player whose npad the game does not support (SetSupportedNpadIdType) feeds player 1 instead, so a one-player game sees every controller
#define DM_PLAYERS 8   // npads No1..No8; player 1 is the Handheld npad in handheld mode (DM_OPMODE=0)
void dm_pad_set(uint64_t buttons, int32_t lx, int32_t ly, int32_t rx, int32_t ry);
void dm_pad_set_player(int player, uint64_t buttons, int32_t lx, int32_t ly, int32_t rx, int32_t ry);   // player 0..DM_PLAYERS-1 (player 1..8)
void dm_pad_players(uint32_t mask);   // bit p: player p + 1 has a controller; player 1 always counts as connected (the keyboard, the touch gamepad, DM_KEYS)
int dm_players_reported(void);   // the players the game sees: player 1 and each player whose npad it supports, a split pair of Joy-Cons as two (hle_hid.c), as the controller applet counts them (ctrl_prompt.h). Any thread
// Live controller motion (hle_hid.c, motion_fusion.h): player 0..DM_PLAYERS-1's gyro and accelerometer as GameController reports them, acceleration in G (gravity direction,
// (0, 0, -1) face up) and rotation rate in rad/s, in Apple's controller frame. While samples keep coming the player's six-axis sensor follows the controller; dm_motion_clear stops it
void dm_motion_set(int player, const float acc[3], const float rot[3]);
void dm_motion_set_switch(int player, const float acc[3], const float rot[3]);   // player 0 only: the phone's own sensors in the Switch frame, kept separate; DM_MOTION_AXES does not apply
void dm_motion_clear(int player);   // clears GameController motion; another fresh source can take over
// Player 1's right stick drives the six-axis sensor while enabled. Changing the mode resets its pose to level.
int dm_stick_motion_enabled(void);
void dm_stick_motion_set(int enabled);
// Passive controller HID, already in the Switch frame (G, rad/s). sample_ns is the sample's host now_ns() time, not the packet's arrival; stale / reordered samples are ignored.
// Kept separate from GameController and the phone; used while GameController supplies no fresh motion for that player. DM_MOTION_AXES / ACC_SIGN apply only to GameController.
void dm_motion_set_hid(int player, const float acc[3], const float rot[3], uint64_t sample_ns);
void dm_motion_clear_hid(int player);
// Joy-Cons as devices of their own (a front end that reads Joy-Cons one by one: Switch 2 Joy-Cons, pad_switch2_apple.m): pad p (the same index as dm_pad_set_player's player) holds a left Joy-Con (sides bit 0), a right one (bit 1) or both;
// sides 0 is a Pro-style pad again. Each Joy-Con reports its own buttons (NpadButton bits, including the rail buttons) and stick, and its own sensor; the pad's merged state of dm_pad_set_player
// stays the fallback for a game that supports no Joy-Con style. The game decides how the Joy-Cons of a pair are used (dual: one npad with two sensors; single: two npads, hle_hid.c)
void dm_joy_attach(int pad, uint32_t sides);   // sides | DM_JOY_2: they are Joy-Con 2s (the Switch 2 styles, the mouse sensor)
#define DM_JOY_2 4u
#define DM_JOY_ALONE 8u   // with one side: the player chose to play that Joy-Con on its own (SL + SR held), so it is a single Joy-Con, not a pair that lost a half
// A Joy-Con's own colours, RGB each: body, buttons, accent (a Joy-Con 2 keeps them in its memory, s2_info_colors); NULL: not known. The game paints its Joy-Con icons with them
// (GetNpadJoyIconDecorationColor, hle_hid.c). Set before the dm_joy_attach that shows the Joy-Con, which forgets those of a side the pad does not hold
void dm_joy_colors(int pad, int side, const uint8_t rgb[9]);
void dm_joy_set(int pad, int side, uint64_t buttons, int32_t sx, int32_t sy);   // side 0 left, 1 right
void dm_motion_set_joy(int pad, int side, const float acc[3], const float rot[3], uint64_t sample_ns);   // like dm_motion_set_hid, for one Joy-Con's sensor
void dm_motion_clear_joy(int pad, int side);
// A Joy-Con's mouse sensor (the Joy-Con 2's, on its rail side): the movement since the last report, in sensor counts (x right, y toward the player), and its state (DM_JOYMOUSE_*).
// The game reads it as that Joy-Con's JcmsState ring (hle_hid.c); nothing is reported for a Joy-Con that never calls this
enum { DM_JOYMOUSE_CONNECTED = 1u << 0, DM_JOYMOUSE_ON_SURFACE = 1u << 1 };
void dm_joy_mouse(int pad, int side, int32_t dx, int32_t dy, uint32_t state);
int dm_joy_mouse_wanted(void);   // 1 once the game has set up the mouse sensors or pointer (InitializeJcms / InitializeNmouse): a front end turns a Joy-Con's sensor on only then. Any thread
uint32_t dm_joy_npad(int player, int side);   // the npad id of one Joy-Con of player + 1's pad (side 0 left, 1 right): each half of a split pair has its own npad
uint32_t dm_player_npad(int player);  // the npad id the game reads player p + 1 on: Handheld (0x20) or No1 (0) for player 1, No n (id n - 1) for player n, unless the game swapped npads (SwapNpadAssignment) or the other half of a split Joy-Con pair has that one
// A library applet in front of the game (the offline web page, hle_web.c / web_apple.m; the front end's box for the software keyboard, the user selector and the error applet, hle_swkbd.c,
// hle_account.c, hle_err.c). Each one holds the input and gives it back once; while any holds it, the game reads no buttons and centred sticks on every npad, as an application
// out of focus does. When the hold ends, presses made meanwhile are dropped, and a button still down (the one that closed the page) counts again only once its source has reported
// it let go; the sticks are the game's at once. dm_input_peek reads what the applet sees: every path ORed (any controller drives it), each stick axis the most deflected one, plus
// the presses since the last peek (a tap between two peeks is reported once). Any thread
void dm_input_hold(int on);
void dm_input_peek(uint64_t *buttons, int32_t axes[4]);

// Optional diagnostic DM_HID_RECEIPT_LOG=<writable JSONL path>: received samples of real GetNpadState returns.
// Fields read_start_ns/time_ns use the same host now_ns(); the front-end publish window must use the same helper, and a read interval that spans a publish must not be force-matched.
// State changes + at most one activity witness per second, limit_reached after 1024 entries; no file is written when the environment variable is not set.
// The actual return includes id/style/sampling/buttons/four axes/attributes/script_mask; front-end output is not treated as received.
// No new line does not prove that a blank touch point was read; a valid connection / sampling activity / evidence from the original UI and command packets is required; the log has IO overhead and is not used for timing.

// Private skill-aim-v1: takes only paired received samples of the right axis that GetNpad has actually returned, not values the front end has not yet had consumed.
void dm_input_sampled_right(int32_t *rx,int32_t *ry);

// Controller state injection point: called after GetNpadState has filled in the original state and before the pseudo-key override. The Mac host touch point script (touch_mac.c, Mac only, kept out of the iOS app by the _mac convention) registers at startup; iOS does not carry that file and it stays empty
extern void (*dm_pad_hook)(uint64_t now, uint64_t *buttons, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry);
