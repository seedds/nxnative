// Mac front end button/key maps and physical key state (input_map.h): default map, DM_KEYMAP, modifier-keycode rejection,
// per-key state tracking with Shift+arrow compatibility, DM_PAD_MAP, and silent launcher validation (input_map_valid).
#include "../input_map.h"

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

int main(void) {
    key_map k; key_map_default(&k);
    CHECK(key_map_fn(&k, 38) == 0 && key_map_fn(&k, 40) == 1 && key_map_fn(&k, 32) == 2 && key_map_fn(&k, 34) == 3, "default: J K U I are A B X Y");
    CHECK(key_map_fn(&k, 13) == IM_LUP && key_map_fn(&k, 0) == IM_LLEFT && key_map_fn(&k, 1) == IM_LDOWN && key_map_fn(&k, 2) == IM_LRIGHT, "default: W A S D are the left stick");
    CHECK(key_map_fn(&k, 33) == IM_SL && key_map_fn(&k, 30) == IM_SR, "default: [ ] are single Joy-Con SL and SR");
    CHECK(key_map_fn(&k, 49) == IM_SHAKE && key_map_fn(&k, 36) == 10 && key_map_fn(&k, 125) == 15, "default: Space shakes, Return is +, down arrow is Down");
    int right = 0; for (int c = 0; c < IM_KEYS; c++) if (k.fn[c] >= IM_RUP && k.fn[c] <= IM_RRIGHT) right++;
    CHECK(right == 0, "default: the right stick is on no dedicated key");
    CHECK(key_map_fn(&k, 200) == -1 && key_map_fn(&k, 50) == -1, "a key code past the table or without a function holds none");

    CHECK(key_map_parse(&k, "A=40,B=38") == 0, "a swap parses");
    CHECK(key_map_fn(&k, 40) == 0 && key_map_fn(&k, 38) == 1, "A=40,B=38 swaps A and B");
    key_map_default(&k);
    CHECK(key_map_parse(&k, "a=49") == 0 && key_map_fn(&k, 49) == 0 && key_map_fn(&k, 38) == -1, "names are case-insensitive; A leaves J, Space leaves Shake");
    int shake = 0; for (int c = 0; c < IM_KEYS; c++) if (k.fn[c] == IM_SHAKE) shake++;
    CHECK(shake == 0, "the function a key held before is left unbound");
    CHECK(key_map_parse(&k, "RUp=126,RLeft=123,Up=none,SL=18,SR=none") == 0, "right stick on arrows, Up/SR unbound, SL moved");
    CHECK(key_map_fn(&k, 126) == IM_RUP && key_map_fn(&k, 123) == IM_RLEFT && key_map_fn(&k, 18) == IM_SL && key_map_fn(&k, 33) == -1 && key_map_fn(&k, 30) == -1, "remapped arrows and SL/SR apply");
    int up = 0; for (int c = 0; c < IM_KEYS; c++) if (k.fn[c] == 13) up++;
    CHECK(up == 0, "Up=none leaves Up on no key");

    // Boundary key codes and modifier-only keycode rejection (54..63)
    key_map_default(&k);
    CHECK(key_map_parse(&k, "A=0,B=53,X=64,Y=127") == 0 && key_map_fn(&k, 0) == 0 && key_map_fn(&k, 53) == 1 && key_map_fn(&k, 64) == 2 && key_map_fn(&k, 127) == 3, "boundary codes 0, 53, 64, 127 are accepted");
    key_map_default(&k);
    int mod_bad = 0;
    for (int mc = 54; mc <= 63; mc++) {
        char spec[16]; snprintf(spec, sizeof spec, "A=%d", mc);
        if (key_map_parse(&k, spec) == 1 && !input_map_valid(spec, 0)) mod_bad++;
    }
    CHECK(mod_bad == 10 && key_map_fn(&k, 38) == 0, "all modifier-only keycodes 54..63 are rejected and leave A on J");

    key_map_default(&k);
    CHECK(key_map_parse(&k, "Q=1,ZL=abc,A=128,A=56,B=,=5,X=7,Y=99999") == 7, "seven malformed entries are counted");
    CHECK(key_map_fn(&k, 7) == 2 && key_map_fn(&k, 6) == 8 && key_map_fn(&k, 38) == 0 && key_map_fn(&k, 34) == 3, "valid entry applies, malformed entries change nothing");
    CHECK(key_map_parse(&k, "") == 0 && key_map_parse(&k, NULL) == 0 && key_map_parse(&k, "L=12,") == 0, "empty lists and trailing comma are accepted by parser");

    // Per-physical-key state tracking and Shift+arrow camera handling
    key_map_default(&k);
    key_state st; key_state_clear(&st);
    int32_t lx, ly, rx, ry;
    CHECK(key_state_event(&st, &k, 126, 1, 0) == 1 && key_state_buttons(st.held) == DM_BTN_UP, "plain Up holds D-pad Up");
    CHECK(key_state_event(&st, &k, 126, 1, 1) == 0 && key_state_buttons(st.held) == DM_BTN_UP, "repeat with Shift pressed does not rebind Up to RUp");
    key_state_sticks(st.held, &lx, &ly, &rx, &ry);
    CHECK(rx == 0 && ry == 0, "repeat with Shift pressed adds no stuck right stick");
    CHECK(key_state_event(&st, &k, 126, 0, 1) == 1 && st.held == 0, "releasing Up while Shift is held clears D-pad Up cleanly");

    CHECK(key_state_event(&st, &k, 126, 1, 1) == 1, "Shift+Up engages right stick");
    key_state_sticks(st.held, &lx, &ly, &rx, &ry);
    CHECK(key_state_buttons(st.held) == 0 && ry == DM_STICK_MAX, "Shift+Up drives RUp without D-pad Up");
    CHECK(key_state_event(&st, &k, 126, 1, 0) == 0, "repeat after releasing Shift does not rebind to D-pad Up");
    key_state_sticks(st.held, &lx, &ly, &rx, &ry);
    CHECK(key_state_buttons(st.held) == 0 && ry == DM_STICK_MAX, "RUp stays held across Shift release");
    CHECK(key_state_event(&st, &k, 126, 0, 0) == 1 && st.held == 0, "releasing Up after Shift release clears RUp");

    // Two physical keys driving the same function (Shift+Up and explicit RUp=34) must not collide on release
    key_map_parse(&k, "RUp=34");
    key_state_clear(&st);
    CHECK(key_state_event(&st, &k, 126, 1, 1) == 1 && key_state_event(&st, &k, 34, 1, 0) == 1, "Shift+Up and explicit RUp key can both be held");
    CHECK(key_state_event(&st, &k, 126, 0, 0) == 1, "releasing Shift+Up recomputes held from remaining keys");
    key_state_sticks(st.held, &lx, &ly, &rx, &ry);
    CHECK(ry == DM_STICK_MAX, "explicit RUp key keeps RUp active after Shift+Up releases");
    CHECK(key_state_event(&st, &k, 34, 0, 0) == 1 && st.held == 0, "releasing the last key clears RUp");

    // Explicit arrow remaps take precedence over Shift+arrow
    key_map_default(&k); key_map_parse(&k, "A=126,Up=18,Down=none,RLeft=123");
    key_state_clear(&st);
    CHECK(key_state_event(&st, &k, 126, 1, 1) == 1 && key_state_buttons(st.held) == DM_BTN_A, "Shift+remapped arrow sends explicit A, not RUp");
    key_state_clear(&st);
    CHECK(key_state_event(&st, &k, 18, 1, 1) == 1 && key_state_buttons(st.held) == DM_BTN_UP, "Shift+non-arrow key bound to Up sends Up, not RUp");
    key_state_clear(&st);
    CHECK(key_state_event(&st, &k, 125, 1, 1) == 0 && st.held == 0, "Shift+unbound arrow stays unbound");
    CHECK(key_state_event(&st, &k, 123, 1, 0) == 1, "arrow explicitly bound to RLeft fires without Shift");
    key_state_sticks(st.held, &lx, &ly, &rx, &ry);
    CHECK(rx == -DM_STICK_MAX && key_state_buttons(st.held) == 0, "RLeft drives negative rx");

    // SL, SR, Shake, opposing stick cancel, clear, and out-of-range/unpressed releases
    key_map_default(&k); key_state_clear(&st);
    CHECK(key_state_event(&st, &k, 33, 1, 0) == 1 && key_state_event(&st, &k, 30, 1, 0) == 1 && key_state_event(&st, &k, 49, 1, 0) == 1, "SL, SR and Shake press");
    CHECK(key_state_buttons(st.held) == (DM_BTN_RSL | DM_BTN_RSR | DM_BTN_SHAKE), "SL, SR and Shake map to RSL, RSR and SHAKE bits");
    CHECK(key_state_event(&st, &k, 13, 1, 0) == 1 && key_state_event(&st, &k, 1, 1, 0) == 1, "opposing W+S left stick press");
    key_state_sticks(st.held, &lx, &ly, &rx, &ry);
    CHECK(lx == 0 && ly == 0, "opposing stick directions cancel to 0");
    key_state_clear(&st);
    CHECK(st.held == 0 && key_state_event(&st, &k, 38, 0, 0) == 0 && key_state_event(&st, &k, 200, 1, 0) == 0, "clear resets all keys; unpressed release and out-of-range keycode are no-ops");

    // DM_PAD_MAP
    pad_map m; pad_map_default(&m);
    CHECK(pad_map_is_default(&m) && pad_map_apply(&m, DM_BTN_A | DM_BTN_ZR | DM_BTN_RSL | DM_BTN_SHAKE) == (DM_BTN_A | DM_BTN_ZR | DM_BTN_RSL | DM_BTN_SHAKE), "default: every button sends itself, rail and Shake bits pass through");
    CHECK(pad_map_parse(&m, "A=B,B=A,X=Y,Y=X") == 0 && !pad_map_is_default(&m), "four-face-button swap parses");
    CHECK(pad_map_apply(&m, DM_BTN_A) == DM_BTN_B && pad_map_apply(&m, DM_BTN_B) == DM_BTN_A && pad_map_apply(&m, DM_BTN_X) == DM_BTN_Y && pad_map_apply(&m, DM_BTN_Y) == DM_BTN_X, "A/B and X/Y swap cleanly");
    CHECK(pad_map_apply(&m, DM_BTN_A | DM_BTN_B | DM_BTN_DOWN) == (DM_BTN_A | DM_BTN_B | DM_BTN_DOWN), "combined buttons and unnamed buttons preserve expected bits");
    CHECK(pad_map_parse(&m, "ZL=L,minus=none") == 0, "two buttons on one and none parse");
    CHECK(pad_map_apply(&m, DM_BTN_ZL) == DM_BTN_L && pad_map_apply(&m, DM_BTN_L | DM_BTN_ZL) == DM_BTN_L && pad_map_apply(&m, DM_BTN_MINUS) == 0, "ZL sends L, Minus sends nothing");
    pad_map_default(&m);
    CHECK(pad_map_parse(&m, "A=LUp,LUp=A,Shake=B,SL=A,A=SR,Y=X") == 5 && m.to[3] == 2 && m.to[0] == 0, "sticks, rail buttons and Shake are rejected in pad map; Y=X applies");

    // input_map_valid (strict whole-value launcher check)
    CHECK(input_map_valid("A=40,B=38", 0) && input_map_valid("RUp=126,Up=none,SL=33,SR=30,Shake=49", 0) && input_map_valid("a=49,", 0), "keymap: valid swaps, sticks, SL/SR, none, trailing comma");
    CHECK(input_map_valid("A=0,B=53,X=64,Y=127", 0), "keymap: boundary codes valid");
    CHECK(input_map_valid("A=B,B=A,X=Y,Y=X", 1) && input_map_valid("ZL=L,minus=none", 1), "pad map: swaps and none valid");
    CHECK(!input_map_valid("Q=1", 0) && !input_map_valid("A=40,Q=1", 0), "keymap: unknown name invalid alone or mixed");
    CHECK(!input_map_valid("A=128", 0) && !input_map_valid("A=abc", 0) && !input_map_valid("A=-1", 0) && !input_map_valid("A=+1", 0) && !input_map_valid("A= 40", 0) && !input_map_valid("A=", 0) && !input_map_valid("A", 0), "keymap: out-of-range, text, sign, space, empty value invalid");
    CHECK(!input_map_valid("A=LUp", 1) && !input_map_valid("Shake=B", 1) && !input_map_valid("SL=A", 1) && !input_map_valid("A=SR", 1) && !input_map_valid("A=Q", 1) && !input_map_valid("A=40", 1), "pad map: sticks, rail buttons, Shake, unknown names and key codes invalid");
    CHECK(!input_map_valid("A=B", 0) && !input_map_valid("A=40", 1) && !input_map_valid("A=40,B=38", 1), "the two maps are not interchangeable");
    CHECK(!input_map_valid("", 0) && !input_map_valid("", 1) && !input_map_valid(NULL, 0) && !input_map_valid(NULL, 1), "empty and NULL invalid");
    CHECK(!input_map_valid(",", 0) && !input_map_valid("A=40,,B=38", 0) && !input_map_valid(",A=40", 0), "empty entries invalid");

    printf("input map: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
