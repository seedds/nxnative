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

    // A modifier key as a key (main's 5566510f2): it holds its function, and as Shift it still turns the arrows into the right stick
    km_default(&k); km_release_all(&st);
    CHECK(ev(&k, &st, 56, 1, 1, &rx, &ry) == 0, "default: left Shift holds nothing");
    ev(&k, &st, 56, 0, 0, &rx, &ry);
    km_parse(&k, "ZR=56", NULL, 0);
    CHECK(ev(&k, &st, 56, 1, 1, &rx, &ry) == DM_BTN_ZR, "ZR=56: left Shift holds ZR");
    CHECK(ev(&k, &st, 126, 1, 1, &rx, &ry) == DM_BTN_ZR && ry == PM_MAX, "the bound Shift keeps ZR and still makes Up the right stick");
    CHECK(ev(&k, &st, 56, 0, 0, &rx, &ry) == 0 && ev(&k, &st, 126, 0, 0, &rx, &ry) == 0 && ry == 0, "releasing Shift, then Up, clears both");

    // flagsChanged: whether that very modifier key is down, from the event's device-dependent flags (left and right apart), with device-independent fallback
    CHECK(key_modifier_down(56, 0x20102) && !key_modifier_down(60, 0x20102) && key_modifier_down(60, 0x20104) && !key_modifier_down(56, 0x20104), "left and right Shift apart");
    CHECK(key_modifier_down(59, 0x40101) && key_modifier_down(62, 0x42100) && !key_modifier_down(59, 0x42100), "left and right Control apart");
    CHECK(key_modifier_down(58, 0x80120) && key_modifier_down(61, 0x80140) && !key_modifier_down(61, 0x80120), "left and right Option apart");
    CHECK(key_modifier_down(56, 0x20000) && key_modifier_down(60, 0x20000) && key_modifier_down(59, 0x40000) && key_modifier_down(62, 0x40000)
          && key_modifier_down(58, 0x80000) && key_modifier_down(61, 0x80000), "synthetic/remapped events without side bits fall back to device-independent modifier flags");
    CHECK(!key_modifier_down(56, 0x100) && !key_modifier_down(55, 0x100108) && !key_modifier_down(0, 0x20102), "a release, ⌘ and a non-modifier key are not down");

    // SL, SR, Shake, opposite directions
    km_default(&k); km_release_all(&st);
    ev(&k, &st, 33, 1, 0, &rx, &ry); ev(&k, &st, 30, 1, 0, &rx, &ry);
    CHECK(ev(&k, &st, 49, 1, 0, &rx, &ry) == (DM_BTN_RSL | DM_BTN_RSR | DM_BTN_SHAKE), "SL, SR and Shake set RSL, RSR and the shake");
    km_key(&k, &st, 13, 1, 0); km_key(&k, &st, 1, 1, 0); int32_t lx, ly; km_sticks(&st, &lx, &ly, &rx, &ry);
    CHECK(lx == 0 && ly == 0, "opposite stick directions cancel");

    // DM_PAD_MAP as a pad_map: the iOS front end's, and the Mac's Switch 2 paths (front_mac.m g_padmap)
    pad_map m; pad_map_default(&m);
    CHECK(pad_map_is_default(&m) && pad_map_apply(&m, DM_BTN_A | DM_BTN_ZR | DM_BTN_RSL | DM_BTN_SHAKE) == (DM_BTN_A | DM_BTN_ZR | DM_BTN_RSL | DM_BTN_SHAKE), "default: every button sends itself, rail and Shake bits pass through");
    CHECK(pad_map_apply(&m, DM_BTN_GL | DM_BTN_GR) == 0 && pad_map_apply(&m, DM_BTN_A | DM_BTN_GL | DM_BTN_RSL) == (DM_BTN_A | DM_BTN_RSL), "default: unassigned GL and GR send nothing");
    CHECK(pad_map_parse(&m, "A=B,B=A,X=Y,Y=X") == 0 && !pad_map_is_default(&m), "four-face-button swap parses");
    CHECK(pad_map_apply(&m, DM_BTN_A) == DM_BTN_B && pad_map_apply(&m, DM_BTN_B) == DM_BTN_A && pad_map_apply(&m, DM_BTN_X) == DM_BTN_Y && pad_map_apply(&m, DM_BTN_Y) == DM_BTN_X, "A/B and X/Y swap cleanly");
    CHECK(pad_map_apply(&m, DM_BTN_A | DM_BTN_B | DM_BTN_DOWN) == (DM_BTN_A | DM_BTN_B | DM_BTN_DOWN), "combined buttons and unnamed buttons preserve expected bits");
    CHECK(pad_map_parse(&m, "ZL=L,minus=none") == 0, "two buttons on one and none parse");
    CHECK(pad_map_apply(&m, DM_BTN_ZL) == DM_BTN_L && pad_map_apply(&m, DM_BTN_L | DM_BTN_ZL) == DM_BTN_L && pad_map_apply(&m, DM_BTN_MINUS) == 0, "ZL sends L, Minus sends nothing");
    // Switch 2 GL / GR back buttons (source-only, unassigned by default)
    pad_map_default(&m);
    CHECK(pad_map_parse(&m, "GL=B,GR=A") == 0 && !pad_map_is_default(&m), "GL and GR assignments parse and mark map non-default");
    CHECK(pad_map_apply(&m, DM_BTN_GL) == DM_BTN_B && pad_map_apply(&m, DM_BTN_GR) == DM_BTN_A && pad_map_apply(&m, DM_BTN_GL | DM_BTN_GR) == (DM_BTN_B | DM_BTN_A), "GL and GR map to assigned Switch buttons");
    CHECK(pad_map_parse(&m, "A=B,B=A,gl=A,gr=ZL") == 0, "case-insensitive gl/gr parse alongside standard swaps");
    CHECK(pad_map_apply(&m, DM_BTN_GL) == DM_BTN_A && pad_map_apply(&m, DM_BTN_A | DM_BTN_GL) == (DM_BTN_B | DM_BTN_A) && pad_map_apply(&m, DM_BTN_GR) == DM_BTN_ZL, "GL/GR map directly to target button without chaining");
    CHECK(pad_map_apply_back(&m, DM_BTN_A | DM_BTN_LSL | DM_BTN_GL | DM_BTN_GR) == (DM_BTN_A | DM_BTN_LSL | DM_BTN_ZL), "pad_map_apply_back resolves GL/GR while leaving standard and rail buttons untouched");
    CHECK(pad_map_parse(&m, "A=A,B=B,GL=none,GR=none") == 0 && pad_map_is_default(&m), "GL=none and GR=none restore unassigned default");
    CHECK(pad_map_apply(&m, DM_BTN_GL | DM_BTN_GR) == 0 && pad_map_apply_back(&m, DM_BTN_LSL | DM_BTN_GL) == DM_BTN_LSL, "unassigned GL/GR are stripped on both apply paths");
    pad_map_default(&m);
    CHECK(pad_map_parse(&m, "A=LUp,LUp=A,Shake=B,SL=A,A=SR,A=GL,GL=GR,GR=GL,GL=LUp,Y=X") == 9 && m.to[3] == 2 && m.to[0] == 0 && m.to[IM_PAD_GL] == -1 && m.to[IM_PAD_GR] == -1, "sticks, rail buttons, Shake, and GL/GR targets are rejected in pad map; Y=X applies");
    CHECK(km_parse(&k, "GL=40,GR=38,GL=none", NULL, 0) == 3 && key_of(&k, 40) == KM_B && key_of(&k, 38) == KM_A, "GL and GR are rejected in DM_KEYMAP (no targets; K and J keep B and A)");

    // DM_PAD_MAP: into a remap table (the host's map 0, every controller's without a map of its own), applied as the controller maps are (pm_apply)
    uint8_t to[PM_N]; pm_identity(to); int32_t ax[4] = {0};
    #define PM_BTN(x) (pb = (x), pm_apply(to, &pb, ax), pb)
    uint64_t pb;
    CHECK(PM_BTN(DM_BTN_A | DM_BTN_ZR | DM_BTN_RSL | DM_BTN_SHAKE) == (DM_BTN_A | DM_BTN_ZR | DM_BTN_RSL | DM_BTN_SHAKE), "default: every button sends itself, rail and Shake bits pass through");
    CHECK(pm_parse(to, "A=B,B=A,X=Y,Y=X") == 0 && !pm_is_identity(to), "four-face-button swap parses");
    CHECK(PM_BTN(DM_BTN_A) == DM_BTN_B && PM_BTN(DM_BTN_B) == DM_BTN_A && PM_BTN(DM_BTN_X) == DM_BTN_Y && PM_BTN(DM_BTN_Y) == DM_BTN_X, "A/B and X/Y swap cleanly");
    CHECK(PM_BTN(DM_BTN_A | DM_BTN_B | DM_BTN_DOWN) == (DM_BTN_A | DM_BTN_B | DM_BTN_DOWN), "combined buttons and unnamed buttons preserve expected bits");
    CHECK(pm_parse(to, "ZL=L,minus=none") == 0, "two buttons on one and none parse");
    CHECK(PM_BTN(DM_BTN_ZL) == DM_BTN_L && PM_BTN(DM_BTN_L | DM_BTN_ZL) == DM_BTN_L && PM_BTN(DM_BTN_MINUS) == 0, "ZL sends L, Minus sends nothing");
    pm_identity(to);
    CHECK(pm_parse(to, "A=LUp,LUp=A,Shake=B,SL=A,A=SR,Y=X") == 5 && to[3] == 2 && to[0] == 0, "sticks, rail buttons and Shake are rejected in pad map; Y=X applies");
    pm_identity(to);
    CHECK(PM_BTN(DM_BTN_GL | DM_BTN_GR | DM_BTN_A) == DM_BTN_A, "the remap table: unassigned GL and GR send nothing, even with no remap");
    CHECK(pm_parse(to, "GL=ZL,gr=A,A=B") == 0 && to[PM_GL] == KM_ZL && to[PM_GR] == KM_A, "GL and GR into the remap table");
    CHECK(PM_BTN(DM_BTN_GL) == DM_BTN_ZL && PM_BTN(DM_BTN_GR) == DM_BTN_A && PM_BTN(DM_BTN_A | DM_BTN_GR) == (DM_BTN_B | DM_BTN_A), "GL and GR press their buttons, without chaining through A=B");
    { pad_map pm; pm_pad_map(to, &pm); CHECK(pm.to[IM_PAD_GL] == KM_ZL && pm.to[IM_PAD_GR] == KM_A && pm.to[0] == KM_B, "map 0 as a pad_map for the Switch 2 paths: the same buttons, GL and GR"); }
    { uint32_t src = pm_sources(DM_BTN_GL | DM_BTN_A, ax); CHECK(src == ((1u << PM_GL) | 1u), "GL is a pad source to press-to-bind"); }
    CHECK(pm_parse(to, "A=GL,GL=LUp") == 2, "GL and GR are no targets, and take no stick");
    { keymap pk; km_default(&pk); char o[KM_FORMAT_MAX]; pm_parse(pk.pads[0], "A=B");
      CHECK(km_pad_find(&pk, "Pro Controller") == 0 && pk.pads[0][0] == KM_B && km_format(&pk, o, sizeof o) == 0, "in map 0: a controller without its own plays by it; not saved as part of DM_KEYMAP"); }
    #undef PM_BTN

    // input_map_valid (strict whole-value launcher check)
    CHECK(input_map_valid("A=40,B=38", 0) && input_map_valid("RUp=126,Up=none,SL=33,SR=30,Shake=49", 0) && input_map_valid("a=49,", 0), "keymap: valid swaps, sticks, SL/SR, none, trailing comma");
    CHECK(input_map_valid("A=0,B=53,X=64,Y=127", 0), "keymap: boundary codes valid");
    CHECK(input_map_valid("A=B,B=A,X=Y,Y=X", 1) && input_map_valid("ZL=L,minus=none", 1) && input_map_valid("GL=B,GR=A", 1) && input_map_valid("gl=ZL,gr=none,A=B", 1), "pad map: swaps, GL/GR and none valid");
    CHECK(!input_map_valid("Q=1", 0) && !input_map_valid("A=40,Q=1", 0) && !input_map_valid("GL=40", 0) && !input_map_valid("GR=none", 0), "keymap: unknown names and GL/GR (no target) invalid");
    CHECK(!input_map_valid("A=128", 0) && !input_map_valid("A=abc", 0) && !input_map_valid("A=-1", 0) && !input_map_valid("A=+1", 0) && !input_map_valid("A= 40", 0) && !input_map_valid("A", 0), "keymap: out-of-range, text, sign, space invalid");
    CHECK(input_map_valid("A=", 0) && input_map_valid("A=none", 0), "keymap: A= and A=none both leave A with no key");
    CHECK(!input_map_valid("A=LUp", 1) && !input_map_valid("Shake=B", 1) && !input_map_valid("SL=A", 1) && !input_map_valid("A=SR", 1) && !input_map_valid("A=Q", 1) && !input_map_valid("A=40", 1), "pad map: sticks, rail buttons, Shake, unknown names and key codes invalid");
    CHECK(!input_map_valid("A=GL", 1) && !input_map_valid("A=GR", 1) && !input_map_valid("GL=GR", 1) && !input_map_valid("GR=GL", 1) && !input_map_valid("GL=40", 1) && !input_map_valid("GL=LUp", 1), "pad map: GL/GR invalid as targets or with non-button values");
    CHECK(input_map_valid("A=B", 0) && !input_map_valid("A=40", 1) && !input_map_valid("A=40,B=38", 1), "DM_KEYMAP's A=B is A on the B key; DM_PAD_MAP takes no key codes");
    CHECK(input_map_valid("A=space RUP=shift+up DUP=1 pro-controller.A=pad:b MOUSERSTICKSPEED=2", 0) && input_map_valid("RUP=mouse:up,up", 0), "the controller mapping's full form");
    CHECK(!input_map_valid("", 0) && !input_map_valid("", 1) && !input_map_valid(NULL, 0) && !input_map_valid(NULL, 1), "empty and NULL invalid");
    CHECK(!input_map_valid(",", 0) && !input_map_valid("A=40,,B=38", 0) && !input_map_valid(",A=40", 0), "empty entries invalid");

    printf("input map: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
