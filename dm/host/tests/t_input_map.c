// The Mac controls' parser (input_map.h) in #386's form and DM_PAD_MAP: default map, DM_KEYMAP's key codes, which keys can be bound, per-key state with
// Shift+arrow compatibility, DM_PAD_MAP (into a remap table), and the launcher's silent check (input_map_valid). tests/t_keymap.c checks the controller mapping's form.
#include "../input_map.h"

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

// The key a target is on (plain layer), -1 none; a target's keys counted
static int key_of(const keymap *m, int code) { int t = km_get(m, 0, code); return t == KM_NONE ? -1 : t; }
static int keys_on(const keymap *m, int t) { int n = 0; for (int c = 0; c < KM_MOUSE; c++) n += km_get(m, 0, c) == t; return n; }
// A key event, then the buttons and sticks the keyboard holds
static uint64_t ev(const keymap *m, km_state *st, int code, int down, int shift, int32_t *rx, int32_t *ry) {
    km_key(m, st, code, down, shift ? KM_MOD_SHIFT : 0);
    int32_t lx, ly; km_sticks(st, &lx, &ly, rx, ry); return km_buttons(st);
}

int main(void) {
    keymap k; km_default(&k);
    CHECK(key_of(&k, 38) == KM_A && key_of(&k, 40) == KM_B && key_of(&k, 32) == KM_X && key_of(&k, 34) == KM_Y, "default: J K U I are A B X Y");
    CHECK(key_of(&k, 13) == KM_LUP && key_of(&k, 0) == KM_LLEFT && key_of(&k, 1) == KM_LDOWN && key_of(&k, 2) == KM_LRIGHT, "default: WASD is the left stick");
    CHECK(key_of(&k, 33) == KM_SL && key_of(&k, 30) == KM_SR, "default: [ ] are single Joy-Con SL and SR");
    CHECK(key_of(&k, 49) == KM_SHAKE && key_of(&k, 36) == KM_PLUS && key_of(&k, 125) == KM_DDOWN, "default: Space shakes, Return is +, Down arrow D-pad down");
    CHECK(km_get(&k, 0, KM_SHIFT * KM_KEYS + 126) == KM_RUP, "default: Shift+Up is the right stick");
    CHECK(key_of(&k, 50) == -1, "a key without a function is unbound");

    // #386's form: <name>=<key code>, in a list or alone
    CHECK(km_parse(&k, "A=40,B=38", NULL, 0) == 0 && key_of(&k, 40) == KM_A && key_of(&k, 38) == KM_B, "A=40,B=38 swaps A and B");
    CHECK(km_parse(&k, "A=40", NULL, 0) == 0 && key_of(&k, 40) == KM_A && keys_on(&k, KM_B) == 0, "a single #386 entry with a key code: A takes K, B is left unbound");
    CHECK(km_parse(&k, "a=49", NULL, 0) == 0 && key_of(&k, 49) == KM_A && key_of(&k, 38) == -1 && keys_on(&k, KM_SHAKE) == 0, "names are case-blind; Shake loses Space");
    CHECK(km_parse(&k, "RUp=126,RLeft=123,Up=none,SL=18,SR=none", NULL, 0) == 0, "right stick on arrows, Up/SR unbound");
    CHECK(key_of(&k, 126) == KM_RUP && key_of(&k, 123) == KM_RLEFT && key_of(&k, 18) == KM_SL && keys_on(&k, KM_DUP) == 0 && keys_on(&k, KM_SR) == 0, "the #386 remaps apply");
    CHECK(km_parse(&k, "A=0,B=53,X=64,Y=127", NULL, 0) == 0 && key_of(&k, 0) == KM_A && key_of(&k, 53) == KM_B && key_of(&k, 64) == KM_X && key_of(&k, 127) == KM_Y, "key codes 0..127");
    CHECK(km_parse(&k, "A=128", NULL, 0) == 1 && key_of(&k, 38) == KM_A, "#386's key codes stop at 127 (128.. are mouse buttons in this map, named click, rclick, ...)");
    // ⌘, Caps Lock and fn are never keys (the menus', and no key events); Shift, Option and Control are: this map reads them from flagsChanged (keyboard_mac.h), as #386's could not
    int mod_bad = 0; for (int mc = 54; mc <= 63; mc++) { char spec[16]; snprintf(spec, sizeof spec, "A=%d", mc); if (!input_map_valid(spec, 0)) mod_bad++; }
    CHECK(mod_bad == 4 && !input_map_valid("A=55", 0) && !input_map_valid("A=57", 0) && input_map_valid("A=56", 0), "⌘ (54, 55), Caps Lock (57) and fn (63) are rejected; Shift is a key");
    CHECK(km_parse(&k, "Q=1,ZL=abc,=5,X=7,Y=99999", NULL, 0) == 4 && key_of(&k, 7) == KM_X && key_of(&k, 38) == KM_A, "malformed entries are counted, the valid one applies");

    // Key state: repeats, Shift changing mid-hold, two keys on one function
    km_state st; int32_t rx, ry; km_default(&k); km_release_all(&st);
    CHECK(ev(&k, &st, 126, 1, 0, &rx, &ry) == DM_BTN_UP, "plain Up holds D-pad Up");
    CHECK(ev(&k, &st, 126, 1, 1, &rx, &ry) == DM_BTN_UP && rx == 0 && ry == 0, "a repeat with Shift now held does not turn Up into the right stick");
    CHECK(ev(&k, &st, 126, 0, 1, &rx, &ry) == 0, "releasing Up while Shift is held clears D-pad Up");
    CHECK(ev(&k, &st, 126, 1, 1, &rx, &ry) == 0 && ry == PM_MAX, "Shift+Up drives the right stick, not D-pad Up");
    CHECK(ev(&k, &st, 126, 1, 0, &rx, &ry) == 0 && ry == PM_MAX, "the right stick stays held across Shift's release");
    CHECK(ev(&k, &st, 126, 0, 0, &rx, &ry) == 0 && ry == 0, "releasing Up after Shift clears the right stick");
    km_parse(&k, "RUp=34", NULL, 0); km_release_all(&st);
    ev(&k, &st, 126, 1, 1, &rx, &ry); ev(&k, &st, 34, 1, 0, &rx, &ry);
    CHECK(ev(&k, &st, 126, 0, 0, &rx, &ry) == 0 && ry == PM_MAX, "two keys on RUp: releasing one keeps the other's");
    CHECK(ev(&k, &st, 34, 0, 0, &rx, &ry) == 0 && ry == 0, "releasing the last key clears RUp");

    // #386's form: Shift + an arrow is the right stick only while the arrow is still its D-pad direction
    km_parse(&k, "A=126,Up=18,Down=none,RLeft=123", NULL, 0); km_release_all(&st);
    CHECK(ev(&k, &st, 126, 1, 1, &rx, &ry) == DM_BTN_A && ry == 0, "Shift + a remapped arrow sends its new A, not the right stick");
    km_release_all(&st);
    CHECK(ev(&k, &st, 18, 1, 1, &rx, &ry) == DM_BTN_UP, "Shift + a non-arrow key bound to Up sends Up");
    km_release_all(&st);
    CHECK(ev(&k, &st, 125, 1, 1, &rx, &ry) == 0 && ry == 0, "Shift + an unbound arrow stays unbound");
    CHECK(ev(&k, &st, 123, 1, 0, &rx, &ry) == 0 && rx == -PM_MAX, "an arrow bound to RLeft drives the right stick without Shift");

    // SL, SR, Shake, opposite directions
    km_default(&k); km_release_all(&st);
    ev(&k, &st, 33, 1, 0, &rx, &ry); ev(&k, &st, 30, 1, 0, &rx, &ry);
    CHECK(ev(&k, &st, 49, 1, 0, &rx, &ry) == (DM_BTN_RSL | DM_BTN_RSR | DM_BTN_SHAKE), "SL, SR and Shake set RSL, RSR and the shake");
    km_key(&k, &st, 13, 1, 0); km_key(&k, &st, 1, 1, 0); int32_t lx, ly; km_sticks(&st, &lx, &ly, &rx, &ry);
    CHECK(lx == 0 && ly == 0, "opposite stick directions cancel");

    // DM_PAD_MAP: into a remap table (the host's map 0, every controller's without a map of its own), applied as the controller maps are (pm_apply)
    uint8_t to[PM_N]; pm_identity(to); int32_t ax[4] = {0};
    #define PM_BTN(x) (pb = (x), pm_apply(to, &pb, ax), pb)
    uint64_t pb;
    CHECK(PM_BTN(DM_BTN_A | DM_BTN_ZR | DM_BTN_RSL | DM_BTN_SHAKE) == (DM_BTN_A | DM_BTN_ZR | DM_BTN_RSL | DM_BTN_SHAKE), "default: every button sends itself, rail and Shake bits pass through");
    CHECK(pad_map_parse(to, "A=B,B=A,X=Y,Y=X") == 0 && !pm_is_identity(to), "four-face-button swap parses");
    CHECK(PM_BTN(DM_BTN_A) == DM_BTN_B && PM_BTN(DM_BTN_B) == DM_BTN_A && PM_BTN(DM_BTN_X) == DM_BTN_Y && PM_BTN(DM_BTN_Y) == DM_BTN_X, "A/B and X/Y swap cleanly");
    CHECK(PM_BTN(DM_BTN_A | DM_BTN_B | DM_BTN_DOWN) == (DM_BTN_A | DM_BTN_B | DM_BTN_DOWN), "combined buttons and unnamed buttons preserve expected bits");
    CHECK(pad_map_parse(to, "ZL=L,minus=none") == 0, "two buttons on one and none parse");
    CHECK(PM_BTN(DM_BTN_ZL) == DM_BTN_L && PM_BTN(DM_BTN_L | DM_BTN_ZL) == DM_BTN_L && PM_BTN(DM_BTN_MINUS) == 0, "ZL sends L, Minus sends nothing");
    pm_identity(to);
    CHECK(pad_map_parse(to, "A=LUp,LUp=A,Shake=B,SL=A,A=SR,Y=X") == 5 && to[3] == 2 && to[0] == 0, "sticks, rail buttons and Shake are rejected in pad map; Y=X applies");
    { keymap pk; km_default(&pk); char o[KM_FORMAT_MAX]; pad_map_parse(pk.pads[0], "A=B");
      CHECK(km_pad_find(&pk, "Pro Controller") == 0 && pk.pads[0][0] == KM_B && km_format(&pk, o, sizeof o) == 0, "in map 0: a controller without its own plays by it; not saved as part of DM_KEYMAP"); }
    #undef PM_BTN

    // input_map_valid (strict whole-value launcher check)
    CHECK(input_map_valid("A=40,B=38", 0) && input_map_valid("RUp=126,Up=none,SL=33,SR=30,Shake=49", 0) && input_map_valid("a=49,", 0), "keymap: valid swaps, sticks, SL/SR, none, trailing comma");
    CHECK(input_map_valid("A=0,B=53,X=64,Y=127", 0), "keymap: boundary codes valid");
    CHECK(input_map_valid("A=B,B=A,X=Y,Y=X", 1) && input_map_valid("ZL=L,minus=none", 1), "pad map: swaps and none valid");
    CHECK(!input_map_valid("Q=1", 0) && !input_map_valid("A=40,Q=1", 0), "keymap: unknown name invalid alone or mixed");
    CHECK(!input_map_valid("A=128", 0) && !input_map_valid("A=abc", 0) && !input_map_valid("A=-1", 0) && !input_map_valid("A=+1", 0) && !input_map_valid("A= 40", 0) && !input_map_valid("A", 0), "keymap: out-of-range, text, sign, space invalid");
    CHECK(input_map_valid("A=", 0) && input_map_valid("A=none", 0), "keymap: A= and A=none both leave A with no key");
    CHECK(!input_map_valid("A=LUp", 1) && !input_map_valid("Shake=B", 1) && !input_map_valid("SL=A", 1) && !input_map_valid("A=SR", 1) && !input_map_valid("A=Q", 1) && !input_map_valid("A=40", 1), "pad map: sticks, rail buttons, Shake, unknown names and key codes invalid");
    CHECK(input_map_valid("A=B", 0) && !input_map_valid("A=40", 1) && !input_map_valid("A=40,B=38", 1), "DM_KEYMAP's A=B is A on the B key; DM_PAD_MAP takes no key codes");
    CHECK(input_map_valid("A=space RUP=shift+up DUP=1 pro-controller.A=pad:b MOUSERSTICKSPEED=2", 0) && input_map_valid("RUP=mouse:up,up", 0), "the controller mapping's full form");
    CHECK(!input_map_valid("", 0) && !input_map_valid("", 1) && !input_map_valid(NULL, 0) && !input_map_valid(NULL, 1), "empty and NULL invalid");
    CHECK(!input_map_valid(",", 0) && !input_map_valid("A=40,,B=38", 0) && !input_map_valid(",A=40", 0), "empty entries invalid");

    printf("input map: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
