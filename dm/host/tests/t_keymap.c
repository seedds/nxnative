// The Mac controller mapping (input_map.h, pad_map.h, keymap_mouse.h, keymap_presets.h): the default map, DM_KEYMAP over it (keys moved, a target left with none, errors skipped), the full form the settings window saves read back
// as the same map, chords (Shift + arrows the right stick by default, any modifier either side, a plain key's own binding while no chord is bound), several keys on
// one target, a key released as it went down, repeats; mouse buttons as keys; controller inputs remapped (pm_apply) and kept apart from the keys an entry names;
// mouse movement's directions as inputs, the mouse look's filter (and a late tick), the controller maps, a device's presets and their files
#include "../input_map.h"
#include "../keymap_mouse.h"
#include "../keymap_presets.h"
#include "../dm_input.h"
#include <unistd.h>
#include <math.h>
#include <stdio.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

static uint64_t press(const keymap *m, km_state *st, const char *key, int mods) { km_key(m, st, km_key_code(key), 1, mods); return km_buttons(st); }
static uint64_t lift(const keymap *m, km_state *st, const char *key) { km_key(m, st, km_key_code(key), 0, 0); return km_buttons(st); }

#define DM_TEST_A (1ull << KM_A)
#define DM_TEST_B (1ull << KM_B)

int main(void) {
    keymap m; km_state st = {0}; int32_t lx, ly, rx, ry; char err[256], out[1024];

    km_default(&m);
    CHECK(m.key[km_key_code("j")] == KM_A && m.key[km_key_code("k")] == KM_B && m.key[km_key_code("z")] == KM_ZL && m.key[km_key_code("space")] == KM_SHAKE, "default: J=A K=B Z=ZL Space=shake");
    CHECK(m.key[13] == KM_LUP && m.key[123] == KM_DLEFT && m.key[36] == KM_PLUS && m.key[48] == KM_MINUS, "default: W left stick up, ← D-pad left, Return +, Tab −");
    CHECK(m.key[KM_SHIFT * KM_KEYS + 126] == KM_RUP && m.key[KM_SHIFT * KM_KEYS + 123] == KM_RLEFT && km_key_code("shift+up") == KM_SHIFT * KM_KEYS + 126, "default: Shift+↑ right stick up, Shift+← left");
    CHECK(press(&m, &st, "j", 0) == 1u, "J presses A");
    CHECK(lift(&m, &st, "j") == 0, "and lets it go");
    CHECK(m.key[33] == KM_SL && m.key[30] == KM_SR, "default: [ SL, ] SR (a single Joy-Con's rail buttons, as main's fixed keys were)");
    CHECK(press(&m, &st, "lbracket", 0) == 1ull << 26 && press(&m, &st, "rbracket", 0) == (3ull << 26), "[ and ] press DM_BTN_RSL and DM_BTN_RSR (bits 26, 27)");
    lift(&m, &st, "lbracket"); CHECK(lift(&m, &st, "rbracket") == 0, "and let them go");
    { uint8_t to[PM_N]; pm_identity(to); to[KM_A] = KM_SL; to[KM_B] = KM_SHAKE; uint64_t b = DM_TEST_A | DM_TEST_B | 1ull << 27; int32_t ax[4] = {0};
      pm_apply(to, &b, ax); CHECK(b == (1ull << 26 | 1ull << 27 | PM_SHAKE), "a controller's A on SL, B on the shake; a rail bit it reported passes"); }
    CHECK(km_press_bits(KM_SR) == 1ull << 27 && km_press_bits(KM_LUP) == 0 && km_press_bits(KM_TLEFT) == 0 && km_press_bits(KM_ZR) == 1u << KM_ZR, "press bits: SR bit 27, none for a stick or a turn, a button its own");
    press(&m, &st, "w", 0); press(&m, &st, "d", 0); km_sticks(&st, &lx, &ly, &rx, &ry);
    CHECK(lx == 32767 && ly == 32767 && !rx && !ry, "W+D: the left stick up and right");
    press(&m, &st, "a", 0); km_sticks(&st, &lx, &ly, &rx, &ry);
    CHECK(lx == 0, "A+D cancel");
    km_release_all(&st); km_sticks(&st, &lx, &ly, &rx, &ry);
    CHECK(!lx && !ly && !km_buttons(&st), "release all: nothing held");

    CHECK(press(&m, &st, "left", KM_MOD_SHIFT) == 0, "Shift+←: not the D-pad");
    km_sticks(&st, &lx, &ly, &rx, &ry); CHECK(rx == -32767, "Shift+←: the right stick left");
    lift(&m, &st, "left"); km_sticks(&st, &lx, &ly, &rx, &ry); CHECK(rx == 0, "← up without Shift: the stick it pressed goes back");
    press(&m, &st, "up", 0); CHECK(km_buttons(&st) == 1u << KM_DUP, "↑ alone: D-pad up");
    lift(&m, &st, "up");
    CHECK(press(&m, &st, "j", 0) == 1u && press(&m, &st, "j", 0) == 1u && lift(&m, &st, "j") == 0, "a repeat counts once");
    CHECK(!km_key(&m, &st, km_key_code("h"), 1, 0), "H is no game key by default");
    CHECK(!km_bindable(55) && km_key_code("#55") < 0 && km_key_code("#56") == 56 && km_key_code("nope") < 0, "⌘ never bound, #<code> for other keys");

    // the Twilight Princess-like layout: camera on the arrows, D-pad on 1-4
    const char *tp = "RLEFT=left RUP=up RRIGHT=right RDOWN=down DUP=1 DDOWN=2 DLEFT=3 DRIGHT=4 A=space B=j X=k Y=l ZL=i SHAKE=";
    CHECK(km_parse(&m, tp, err, sizeof err) == 0 && !*err, "a valid map: no errors");
    CHECK(m.key[123] == KM_RLEFT && m.key[126] == KM_RUP && m.key[18] == KM_DUP && m.key[49] == KM_A && m.key[34] == KM_ZL, "arrows the right stick, 1 D-pad up, Space A, I ZL");
    CHECK(m.key[38] == KM_B && m.key[40] == KM_X && m.key[37] == KM_Y, "J K L moved to B X Y");
    CHECK(m.key[6] == KM_NONE && m.key[32] == KM_NONE, "Z (ZL's) and U (X's) lost their targets");
    { int any = 0; for (int c = 0; c < KM_KEYS; c++) any |= m.key[c] == KM_SHAKE; CHECK(!any, "SHAKE=: no key shakes"); }
    km_release_all(&st);
    press(&m, &st, "up", 0); km_sticks(&st, &lx, &ly, &rx, &ry); CHECK(ry == 32767 && !km_buttons(&st), "↑ is the right stick up");
    km_release_all(&st);

    // saved in full and read back: the same map
    CHECK(km_format(&m, out, sizeof out) < (int)sizeof out, "the full map fits");
    keymap m2; CHECK(km_parse(&m2, out, err, sizeof err) == 0 && !memcmp(m.key, m2.key, sizeof m.key), "the full form reads back as the same map");
    CHECK(strstr(out, "A=space ") && strstr(out, "SHAKE= ") && strstr(out, "RUP=up ") && strstr(out, "LUP=w ") && !strstr(out, "pad:"), "changed: the keys' part whole, every target (a controller keeps the default)");
    keymap d; km_default(&d); CHECK(km_format(&d, out, sizeof out) == 0, "the default is \"\"");

    // several keys on one target, held together
    km_parse(&m, "A=j,space", NULL, 0);
    press(&m, &st, "j", 0); press(&m, &st, "space", 0);
    CHECK(lift(&m, &st, "j") == 1u, "J up, Space still holds A");
    CHECK(lift(&m, &st, "space") == 0, "both up: A up");

    // a bound Shift is a button and still starts chords: with Shift's chords bound it does both; a key with no chord is its own (ZL + D-pad)
    km_parse(&m, "B=lshift", NULL, 0);
    km_key(&m, &st, 56, 1, 0); CHECK(km_buttons(&st) == 1u << KM_B, "Left Shift presses B");
    press(&m, &st, "left", 0); km_sticks(&st, &lx, &ly, &rx, &ry); CHECK(km_buttons(&st) == 1u << KM_B && rx == -32767, "Left Shift seen down, then ←: B and the right stick left");
    km_release_all(&st);
    km_parse(&m, "ZL=lshift DUP=1", NULL, 0);
    km_key(&m, &st, 56, 1, 0); press(&m, &st, "1", KM_MOD_SHIFT);
    CHECK(km_buttons(&st) == (1u << KM_ZL | 1u << KM_DUP), "ZL on Shift, D-pad up on 1: Shift+1 (no chord) is ZL and D-pad up");
    km_key(&m, &st, 56, 0, 0); CHECK(km_buttons(&st) == 1u << KM_DUP, "Shift up: 1 still holds D-pad up");
    km_release_all(&st);

    // errors: skipped, named, the rest applied
    CHECK(km_parse(&m, "A=space FOO=j B=nokey,k nonsense", err, sizeof err) == 3, "three errors");
    CHECK(strstr(err, "FOO") && strstr(err, "nokey") && strstr(err, "nonsense"), "each named");
    CHECK(m.key[49] == KM_A && m.key[40] == KM_B, "the good entries still apply");
    CHECK(!strcmp(km_key_label(123), "\xE2\x86\x90") && !strcmp(km_targets[KM_PLUS].label, "+"), "labels");

    // preset files: a short hand-written one over the default, the full one km_preset_write makes read back as the same map, wrong entries skipped and named
    char name[128]; int dev = -1;
    const char *pre = "# mine\nname: WASD + IJKL\ndevice: keyboard\n\nA=l,space\nRUP=up\nDUP=1\nSHAKE=\nzl=q\nX=#40\n";
    CHECK(km_preset_read(pre, name, sizeof name, &dev, &m, err, sizeof err) == 0 && !*err && dev == KM_DEV_KEYBOARD, "a hand-written file: no errors, a keyboard's");
    CHECK(!strcmp(name, "WASD + IJKL"), "its name");
    CHECK(m.key[37] == KM_A && m.key[49] == KM_A && m.key[126] == KM_RUP && m.key[18] == KM_DUP && m.key[12] == KM_ZL && m.key[40] == KM_X, "its keys (any case; #40 a key by its code, not a comment)");
    CHECK(m.key[38] == KM_NONE && m.key[13] == KM_LUP, "J lost A, the rest the default's");
    { int any = 0; for (int c = 0; c < KM_KEYS; c++) any |= m.key[c] == KM_SHAKE; CHECK(!any, "SHAKE= : no key"); }
    char file[KM_FORMAT_MAX]; km_preset_write(&m, KM_DEV_KEYBOARD, 0, "Mine", file, sizeof file);
    CHECK(strstr(file, "name: Mine\n") && strstr(file, "device: keyboard\n") && strstr(file, "A=l,space\n") && !strstr(file, "pad:") && strstr(file, "SHAKE=\n") && strstr(file, "# Right stick\n"), "the written file");
    keymap m3; CHECK(km_preset_read(file, name, sizeof name, &dev, &m3, err, sizeof err) == 0 && !strcmp(name, "Mine") && km_same(&m, &m3), "it reads back as the same map");
    CHECK(km_preset_read("A=space\nFOO=j\nB=nokey\njunk\n", name, sizeof name, &dev, &m3, err, sizeof err) == 3 && !*name, "three wrong entries, no name");
    CHECK(strstr(err, "FOO") && strstr(err, "nokey") && strstr(err, "junk") && m3.key[49] == KM_A, "each named, the good entry applied");

    // the presets folder: Default first, then files by name (from Name =, else the file's), a saved preset replaces one of its name
    char tmp[] = "/tmp/t_keymap_XXXXXX"; CHECK(mkdtemp(tmp) != NULL, "a temporary HOME");
    setenv("HOME", tmp, 1);
    static km_preset list[KM_MAX_PRESETS];
    CHECK(km_presets_load(list, KM_MAX_PRESETS, KM_DEV_KEYBOARD, err, sizeof err) == 1 && !strcmp(list[0].name, "Default"), "no folder: Default only");
    char path[1024];
    CHECK(km_preset_save(&m, KM_DEV_KEYBOARD, 0, "WASD + IJKL", path, sizeof path) == 0 && strstr(path, "/Library/Application Support/nxnative/keymaps/wasd-ijkl.txt"), "saved as wasd-ijkl.txt");
    keymap d2; km_default(&d2); CHECK(km_preset_save(&d2, KM_DEV_KEYBOARD, 0, "Another", path, sizeof path) == 0, "another saved");
    { char dir[1024]; km_preset_dir(dir, sizeof dir); char f2[1100]; snprintf(f2, sizeof f2, "%s/zz.txt", dir); FILE *f = fopen(f2, "w"); fputs("B=space\n", f); fclose(f); }
    int n = km_presets_load(list, KM_MAX_PRESETS, KM_DEV_KEYBOARD, err, sizeof err);
    CHECK(n == 4 && !strcmp(list[1].name, "Another") && !strcmp(list[2].name, "WASD + IJKL") && !strcmp(list[3].name, "zz") && !*err, "Default, Another, WASD + IJKL, zz (no name: the file's)");
    CHECK(km_same(&list[2].map, &m), "the preset's map is the saved one");
    km_bind(&m, 0, KM_Y, 4); CHECK(km_preset_save(&m, KM_DEV_KEYBOARD, 0, "wasd + ijkl", path, sizeof path) == 0 && km_presets_load(list, KM_MAX_PRESETS, KM_DEV_KEYBOARD, err, sizeof err) == 4, "the same name again: replaced, not added");

    // the mouse: its buttons are keys, its movement's directions inputs (mouse:left ... mouse:down), each output its speed
    km_default(&m);
    CHECK(!km_mouse_on(&m) && km_mouse_dest(&m) == -1, "default: the mouse no game input");
    CHECK(m.mouse_speed[0] == 1 && m.mouse_speed[1] == 1 && m.mouse_speed[2] == 1, "default sensitivities: 1 everywhere");
    CHECK(km_key_code("click") == KM_MOUSE && km_key_code("mouse5") == KM_MOUSE + 4 && km_bindable(KM_MOUSE + 4) && !km_bindable(KM_MOUSE + 5), "mouse buttons 128..132");
    CHECK(km_parse(&m, "ZR=click RS=rclick RLEFT=mouse:left RUP=mouse:up RRIGHT=mouse:right RDOWN=mouse:down MOUSERSTICKSPEED=1.5", err, sizeof err) == 0 &&
          m.key[KM_MOUSE] == KM_ZR && m.key[KM_MOUSE + 1] == KM_RS, "ZR=click RS=rclick");
    CHECK(km_mouse_on(&m) && km_mouse_dest(&m) == KM_OUT_RSTICK && !km_mouse_inverted(&m, KM_OUT_RSTICK) && m.mouse_speed[0] == 1.5f && km_mouse_moves(&m, KM_OUT_RSTICK) &&
          !km_mouse_moves(&m, KM_OUT_MOTION), "the mouse's four directions on the right stick, its speed");
    CHECK(m.key[KM_SHIFT * KM_KEYS + 123] == KM_RLEFT && m.pads[0][PM_BUTTONS + 4] == KM_RLEFT, "a mouse direction kept apart from the keys and the controller's input");
    km_release_all(&st); CHECK(km_key(&m, &st, KM_MOUSE, 1, 0) && km_buttons(&st) == 1u << KM_ZR, "a click presses ZR");
    km_key(&m, &st, KM_MOUSE, 0, 0); CHECK(!km_buttons(&st), "and lets it go");
    st.mbtn = DM_BTN_X; CHECK(km_buttons(&st) == DM_BTN_X, "a press the mouse movement holds"); km_release_all(&st);
    km_format(&m, out, sizeof out); CHECK(strstr(out, "ZR=click ") && strstr(out, "RLEFT=shift+left,mouse:left ") && strstr(out, "MOUSERSTICKSPEED=1.5 MOUSELSTICKSPEED=1 MOUSEMOTIONSPEED=1"), "the saved form names them");
    CHECK(km_parse(&m2, out, NULL, 0) == 0 && km_same(&m, &m2), "and reads back as the same map");
    km_preset_write(&m, KM_DEV_KEYBOARD, 0, "Mouse", file, sizeof file);
    CHECK(strstr(file, "ZR=click\n") && strstr(file, "RLEFT=shift+left,mouse:left\n") && strstr(file, "MOUSERSTICKSPEED=1.5\n") && strstr(file, "MOUSEMOTIONSPEED=1\n"), "the preset file names them");
    CHECK(km_preset_read(file, name, sizeof name, &dev, &m3, err, sizeof err) == 0 && km_same(&m, &m3), "and reads back as the same map");
    km_mouse_invert(&m, KM_OUT_RSTICK, 1);
    CHECK(km_mouse_inverted(&m, KM_OUT_RSTICK) && m.mouse[1] == KM_RDOWN && km_mouse_dest(&m) == KM_OUT_RSTICK, "Invert Y: mouse up is the stick's down");
    km_format(&m, out, sizeof out); CHECK(strstr(out, "RDOWN=shift+down,mouse:up ") && km_parse(&m2, out, NULL, 0) == 0 && km_same(&m, &m2), "in the full form and back");
    km_mouse_use(&m, KM_OUT_MOTION);
    CHECK(km_mouse_dest(&m) == KM_OUT_MOTION && m.mouse[0] == KM_TLEFT && m.mouse[1] == KM_TUP && !km_mouse_moves(&m, KM_OUT_RSTICK), "the mouse on the motion controls instead");
    m.mouse[1] = KM_NONE; CHECK(km_mouse_dest(&m) == -2 && km_mouse_on(&m), "three directions bound: another arrangement");
    km_mouse_use(&m, -1); CHECK(!km_mouse_on(&m), "and none");
    CHECK(km_parse(&m3, "MOUSERSTICKSPEED=fast MOUSEMOTIONSPEED=0 MOUSERSTICK=both TURNLEFT=j TILTUP=pad:a", err, sizeof err) == 5 && strstr(err, "fast") && strstr(err, "MOUSERSTICK'") &&
          strstr(err, "j cannot drive TURNLEFT") && strstr(err, "pad:a") && m3.mouse_speed[0] == 1 && m3.mouse_speed[2] == 1 && !km_mouse_on(&m3), "wrong ones named (a key or a controller on the motion), the defaults kept");
    { keymap k2; km_default(&k2); km_bind(&k2, 0, KM_TLEFT, km_key_code("j")); CHECK(k2.key[38] == KM_A, "km_bind leaves a key off the motion controls"); }
    km_release_all(&st); st.mrx = 20000; st.mry = -100;
    km_parse(&m3, "RUP=up", NULL, 0); km_key(&m3, &st, km_key_code("up"), 1, 0);
    km_sticks(&st, &lx, &ly, &rx, &ry); CHECK(rx == 20000 && ry == 32767, "the mouse's x (the keys' 0), the key's y (over further)");
    km_release_all(&st); st.mlx = -9000; km_key(&m3, &st, km_key_code("w"), 1, 0); km_sticks(&st, &lx, &ly, &rx, &ry); CHECK(lx == -9000 && ly == 32767, "the mouse's left stick likewise");
    km_release_all(&st); CHECK(!st.mrx && !st.mry, "release all: the mouse's stick too");

    // a map naming only keys (every target, as a hand-written env.txt might) keeps each target's controller input: an entry replaces only the kinds of input it names
    { keymap def; km_default(&def);
      const char *keys = "A=j B=k X=u Y=i LS=f RS=g L=q R=e ZL=z ZR=c PLUS=return MINUS=tab DLEFT=left DUP=up DRIGHT=right DDOWN=down SHAKE=space LLEFT=a LUP=w LRIGHT=d LDOWN=s "
                         "RLEFT=shift+left RUP=shift+up RRIGHT=shift+right RDOWN=shift+down";
      CHECK(km_parse(&m, keys, err, sizeof err) == 0 && km_same(&m, &def), "the default's keys alone are the default: the controller's inputs kept"); }
    km_default(&m); km_release_all(&st); km_key(&m, &st, km_key_code("h"), 1, 0); CHECK(st.down[km_key_code("h")] && !km_buttons(&st), "an unbound key's down is seen, the game gets nothing");
    km_key(&m, &st, km_key_code("h"), 0, 0); CHECK(!st.down[km_key_code("h")], "and its up");
    CHECK(km_parse(&m, "ZR=shift+click", NULL, 0) == 0 && (km_key(&m, &st, KM_MOUSE, 1, KM_MOD_SHIFT), km_buttons(&st) == 1u << KM_ZR), "a chord of a mouse button: Shift + click");
    km_release_all(&st);

    // a controller's inputs: every one itself by default; a controller map's entry (pro.) replaces only the kinds it names; the remap they make (pm_apply); the form before
    // controller maps (A=j,pad:a) reads, its controller inputs left out
    { uint8_t to[PM_N], id[PM_N]; pm_identity(id);
      km_default(&m); memcpy(to, m.pads[0], PM_N); CHECK(!memcmp(to, id, PM_N) && pm_is_identity(to), "default: every controller input is itself");
      CHECK(km_key_code("pad:b") == KM_PAD + 1 && km_key_code("PAD:RUP") == KM_PAD + PM_BUTTONS + 5 && km_key_code("pad:nope") < 0 && km_key_code("mouse:up") == KM_MAXIS + 1, "pad: and mouse: names");
      char lb2[64]; CHECK(!strcmp(km_slot_label(KM_PAD + 1, lb2, sizeof lb2), "Pad B (bottom)") && !strcmp(km_slot_label(KM_MAXIS, lb2, sizeof lb2), "Mouse \xE2\x86\x90"), "their labels");
      CHECK(km_parse(&m, "pro.A=pad:b pro.B=pad:a", err, sizeof err) == 0 && m.key[38] == KM_A && m.key[40] == KM_B, "pro.A=pad:b pro.B=pad:a: the keys stay");
      memcpy(to, m.pads[1], PM_N); CHECK(to[0] == KM_B && to[1] == KM_A && to[2] == KM_X, "the table: A and B swapped");
      uint64_t b = DM_BTN_A | DM_BTN_X | DM_BTN_LSL | DM_BTN_SHAKE; int32_t a4[4] = {100, -200, 300, 400};
      pm_apply(to, &b, a4); CHECK(b == (DM_BTN_B | DM_BTN_X | DM_BTN_LSL | DM_BTN_SHAKE) && a4[0] == 100 && a4[1] == -200 && a4[2] == 300 && a4[3] == 400, "pm_apply: A sends B; X, the rail button, the shake and the sticks pass");
      CHECK(km_parse(&m, "A=space", NULL, 0) == 0 && m.key[49] == KM_A && m.pads[0][0] == KM_A && m.key[38] == KM_NONE, "A=space: the key moved, the controller's A kept");
      CHECK(km_parse(&m, "A=space pro.A=pad:none", NULL, 0) == 0 && m.pads[1][0] == KM_NONE && m.key[49] == KM_A, "pad:none: A has no controller input");
      km_format(&m, out, sizeof out); CHECK(strstr(out, " pro.A=pad:none") && km_parse(&m2, out, NULL, 0) == 0 && km_same(&m, &m2), "pad:none in the full form, and back");
      CHECK(km_parse(&m, "A=pad:a", NULL, 0) == 0 && m.key[38] == KM_A, "A=pad:a: J kept");
      CHECK(km_parse(&m, "A=", NULL, 0) == 0 && m.key[38] == KM_NONE && m.pads[0][0] == KM_A, "A=: no key, the controller's A kept");
      km_format(&m, out, sizeof out); CHECK(strstr(out, "A= ") && km_parse(&m2, out, NULL, 0) == 0 && km_same(&m, &m2), "no key: A=");
      km_default(&d); CHECK(km_parse(&m, "A=j,pad:x B=k,pad:none X=pad:a", err, sizeof err) == 0 && km_same(&m, &d), "the form before controller maps: its controller inputs left out");
      // a stick as buttons, a button as a stick, the sticks swapped, the motion controls refused
      CHECK(km_parse(&m, "pro.DLEFT=pad:lleft pro.DRIGHT=pad:lright pro.LLEFT=pad:dleft pro.LRIGHT=pad:dright", err, sizeof err) == 0, "the left stick on the D-pad and back");
      memcpy(to, m.pads[1], PM_N); b = 0; int32_t s1[4] = {-30000, 0, 0, 0}; pm_apply(to, &b, s1);
      CHECK(b == DM_BTN_LEFT && s1[0] == 0, "the stick pushed left: D-pad left, the stick at rest");
      b = DM_BTN_RIGHT; int32_t s2[4] = {-10000, 0, 0, 0}; pm_apply(to, &b, s2); CHECK(b == 0 && s2[0] == 32767, "D-pad right: the stick fully right; a stick short of half no press");
      CHECK(km_parse(&m, "pro.LLEFT=pad:rleft pro.LUP=pad:rup pro.LRIGHT=pad:rright pro.LDOWN=pad:rdown pro.RLEFT=pad:lleft pro.RUP=pad:lup pro.RRIGHT=pad:lright pro.RDOWN=pad:ldown", NULL, 0) == 0, "the sticks swapped");
      memcpy(to, m.pads[1], PM_N); b = 0; int32_t s3[4] = {1000, -2000, -3000, 4000}; pm_apply(to, &b, s3); CHECK(s3[0] == -3000 && s3[1] == 4000 && s3[2] == 1000 && s3[3] == -2000, "each takes the other's");
      CHECK(km_parse(&m, "pro.RUP=pad:lup,pad:rup", NULL, 0) == 0, "two sticks on one direction");
      memcpy(to, m.pads[1], PM_N); b = 0; int32_t s4[4] = {0, 9000, 0, 20000}; pm_apply(to, &b, s4); CHECK(s4[3] == 20000 && s4[1] == 0, "the further wins; the left stick's up moved away");
      b = 0; int32_t s5[4] = {0, 0, 0, 0}; CHECK(pm_sources(DM_BTN_B, s5) == 2u && (s5[2] = 30000, pm_sources(0, s5) == 1u << (PM_BUTTONS + 6)), "pm_sources: a button, a stick past half");
    }

    // PR #386's form (NX2Apple ships it): entries separated by ',', keys by their codes, its names; none is no key
    CHECK(km_parse(&m, "A=40,B=38", err, sizeof err) == 0 && m.key[40] == KM_A && m.key[38] == KM_B, "A=40,B=38: A and B swapped (K and J)");
    CHECK(km_parse(&m, "Up=13,Down=1,Left=0,Right=2,LUp=126,Plus=49,Shake=none", err, sizeof err) == 0 && m.key[13] == KM_DUP && m.key[1] == KM_DDOWN && m.key[0] == KM_DLEFT &&
          m.key[2] == KM_DRIGHT && m.key[126] == KM_LUP && m.key[49] == KM_PLUS, "its D-pad names, LUp, Plus; codes below 10 are codes there");
    { int any = 0; for (int c = 0; c < KM_KEYS; c++) any |= m.key[c] == KM_SHAKE; CHECK(!any, "Shake=none: no key shakes"); }
    CHECK(km_parse(&m, "LDown=1", NULL, 0) == 0 && m.key[18] == KM_LDOWN, "one entry alone is ours: 1 is the 1 key");
    CHECK(km_parse(&m, "A=40,B=55,Foo=3", err, sizeof err) == 2 && strstr(err, "55") && strstr(err, "Foo") && m.key[40] == KM_A, "a code never bound (Command) and a wrong name named, the rest applied");

    // chords: either side, Control and Option, labels and names, the full form and keymap files, a modifier takes no chord, the key alone stays its own
    km_parse(&m, "RLEFT= RUP= RRIGHT= RDOWN=", NULL, 0); CHECK(press(&m, &st, "left", KM_MOD_SHIFT) == 1u << KM_DLEFT, "Shift's chords cleared: Shift+← is the D-pad");
    km_release_all(&st);
    CHECK(km_parse(&m, "Y=ctrl+j X=option+j LS=opt+#4", err, sizeof err) == 0, "ctrl+, option+, opt+#<code>");
    km_key(&m, &st, 62, 1, 0); CHECK(press(&m, &st, "j", 0) == 1u << KM_Y, "Right Control seen down, then J: Y");
    lift(&m, &st, "j"); km_key(&m, &st, 62, 0, 0); CHECK(press(&m, &st, "j", KM_MOD_OPT) == 1u << KM_X && lift(&m, &st, "j") == 0, "Option (the event's flag) + J: X, and back");
    CHECK(press(&m, &st, "j", 0) == 1u << KM_A, "J alone: A");
    km_release_all(&st);
    CHECK(km_key_code("shift+lshift") < 0 && km_key_code("shift+") < 0 && km_key_code("cmd+j") < 0 && km_key_code("shift+#55") < 0, "no chord of a modifier, nothing, ⌘");
    char lb[64]; CHECK(!strcmp(km_slot_label(km_key_code("shift+up"), lb, sizeof lb), "\xE2\x87\xA7\xE2\x86\x91") && !strcmp(km_slot_label(km_key_code("opt+#4"), lb, sizeof lb), "\xE2\x8C\xA5H"), "labels: ⇧↑, ⌥H");
    km_format(&m, out, sizeof out); CHECK(strstr(out, "Y=ctrl+j") && strstr(out, "X=opt+j") && strstr(out, "LS=opt+h") && strstr(out, "RUP=shift+up ") && km_parse(&m2, out, NULL, 0) == 0 && km_same(&m, &m2), "in the full form and back");
    km_preset_write(&m, KM_DEV_KEYBOARD, 0, "C", file, sizeof file); CHECK(strstr(file, "Y=ctrl+j\n") && km_preset_read(file, name, sizeof name, &dev, &m3, NULL, 0) == 0 && km_same(&m, &m3), "in a preset file and back");
    CHECK(km_preset_read("RUP=shift+w\n", name, sizeof name, &dev, &m3, NULL, 0) == 0 && m3.key[KM_SHIFT * KM_KEYS + 13] == KM_RUP && m3.key[13] == KM_LUP, "a hand-written chord; W alone stays the left stick");
    km_default(&d); km_key(&d, &st, 126, 1, KM_MOD_SHIFT); km_key(&d, &st, 60, 0, 0); km_sticks(&st, &lx, &ly, &rx, &ry); CHECK(ry == 32767, "Shift let go before ↑: the right stick held");
    km_key(&d, &st, 126, 0, 0); km_sticks(&st, &lx, &ly, &rx, &ry); CHECK(ry == 0 && !km_buttons(&st), "↑ up: the right stick back, no D-pad");

    // the controller maps: the default (map 0), a kind of controller's own by its name's key (<key>.<target>= in the full form), the one a controller plays by;
    // presets of a device: a keyboard's leaves the controllers alone, a controller's is applied to one controller map
    { uint8_t to[PM_N], id[PM_N]; pm_identity(id); char k[KM_PAD_NAME];
      km_default(&m); for (int p = 0; p < KM_PADS; p++) { memcpy(to, m.pads[p], PM_N); CHECK(!memcmp(to, id, PM_N) && !m.pad_name[p][0], "default: every controller as itself, no controller map"); }
      km_format(&m, out, sizeof out); CHECK(!strchr(out, '.'), "the default names no controller map");
      CHECK(!strcmp(km_pad_key("Xbox Wireless Controller", k, sizeof k), "xbox-wireless-controller") && !strcmp(km_pad_key("  DualSense (R)  ", k, sizeof k), "dualsense-r") && !*km_pad_key(NULL, k, sizeof k), "a name's key");
      CHECK(km_parse(&m, "xbox-wireless-controller.A=pad:b xbox-wireless-controller.B=pad:a pro-controller.ZR=pad:zr,pad:r pro-controller.R=pad:none", err, sizeof err) == 0, "two controller maps");
      int xb = km_pad_find(&m, "Xbox Wireless Controller"), pro = km_pad_own(&m, "pro-controller");
      CHECK(xb == 1 && pro == 2 && km_pad_find(&m, "DualSense Wireless Controller") == 0 && km_pad_own(&m, "DualSense Wireless Controller") == -1 && km_pad_find(&m, NULL) == 0, "found by name or key; another controller plays by the default");
      memcpy(to, m.pads[xb], PM_N); CHECK(to[0] == KM_B && to[1] == KM_A && to[2] == KM_X, "the Xbox map: A and B swapped");
      memcpy(to, m.pads[pro], PM_N); CHECK(to[KM_R] == KM_ZR && to[KM_ZR] == KM_ZR, "the Pro map: R presses ZR too");
      memcpy(to, m.pads[0], PM_N); CHECK(!memcmp(to, id, PM_N), "the default unchanged");
      km_format(&m, out, sizeof out); CHECK(strstr(out, "xbox-wireless-controller.A=pad:b") && strstr(out, " pro-controller.R=pad:none") && km_parse(&m2, out, err, sizeof err) == 0 && km_same(&m, &m2), "in the full form and back");
      CHECK(km_parse(&m2, "xbox.A=space xbox.TURNLEFT=pad:a xbox.MOUSERSTICKSPEED=2", err, sizeof err) == 3 && strstr(err, "no controller input"), "a key, a motion turn, a speed on a controller map: named");
      km_parse(&m2, "a.A=pad:a b.A=pad:a c.A=pad:a d.A=pad:a e.A=pad:a f.A=pad:a g.A=pad:a", NULL, 0);
      CHECK(km_parse(&m2, "a.A=pad:a b.A=pad:a c.A=pad:a d.A=pad:a e.A=pad:a f.A=pad:a g.A=pad:a h.A=pad:b", err, sizeof err) == 1 && strstr(err, "no controller map for 'h'") && km_pad_add(&m2, "h", 0) == -1, "7 controller maps at most");
      km_default(&m2); CHECK(km_pad_add(&m2, "Pro Controller", 0) == 1 && pm_is_identity(m2.pads[1]) && km_pad_add(&m2, "pro-controller", 0) == 1, "a new map is the default; made once");
      km_format(&m2, out, sizeof out); CHECK(!*out && km_parse(&m3, out, NULL, 0) == 0 && km_pad_own(&m3, "pro-controller") == -1, "a map the same as the default is not kept");
      km_pad_remove(&m, xb); CHECK(km_pad_own(&m, "pro-controller") == 1 && !m.pad_name[2][0] && km_pad_find(&m, "Xbox Wireless Controller") == 0, "one dropped: the rest move up");
      km_clear(&m, 1, KM_ZR, KM_CLASS_PAD); memcpy(to, m.pads[1], PM_N); CHECK(to[KM_R] != KM_ZR && to[KM_ZR] != KM_ZR, "km_clear: the Pro map's ZR has no controller input");
      // a controller preset: its file, read back, applied to one controller map only; a keyboard preset leaves the controllers
      km_parse(&m, "pro.A=pad:b pro.B=pad:a Y=space", NULL, 0);
      km_preset_write(&m, KM_DEV_CONTROLLER, 1, "Swap", file, sizeof file);
      CHECK(strstr(file, "device: controller\n") && strstr(file, "\nA=pad:b\n") && strstr(file, "SHAKE=pad:none\n") && !strstr(file, "space") && !strstr(file, "TURN"), "a controller preset's file: its inputs only");
      CHECK(km_preset_read(file, name, sizeof name, &dev, &m3, err, sizeof err) == 0 && dev == KM_DEV_CONTROLLER && m3.pads[0][0] == KM_B && m3.key[49] == KM_SHAKE, "read back: a controller's, the keys the default's");
      keymap g; km_default(&g); km_preset_apply(&g, &m3, KM_DEV_CONTROLLER, 3);
      memcpy(to, g.pads[3], PM_N); CHECK(to[0] == KM_B && to[1] == KM_A && km_preset_is(&g, &m3, KM_DEV_CONTROLLER, 3) && !km_preset_is(&g, &m3, KM_DEV_CONTROLLER, 0), "applied to one controller map alone");
      memcpy(to, g.pads[0], PM_N); CHECK(!memcmp(to, id, PM_N) && km_keys_same(&g, &d), "the default and the keys untouched");
      km_preset_write(&m, KM_DEV_KEYBOARD, 0, "Mine", file, sizeof file);
      CHECK(strstr(file, "device: keyboard\n") && strstr(file, "\nY=space\n") && km_preset_read(file, name, sizeof name, &dev, &m3, NULL, 0) == 0 && dev == KM_DEV_KEYBOARD, "a keyboard preset's file");
      km_default(&g); km_bind(&g, 0, KM_A, KM_PAD + 5); km_preset_apply(&g, &m3, KM_DEV_KEYBOARD, 0);
      CHECK(g.key[49] == KM_Y && g.pads[0][5] == KM_A && km_preset_is(&g, &m3, KM_DEV_KEYBOARD, 0), "applied: the keys, the default kept");
      setenv("HOME", tmp, 1);
      CHECK(km_preset_save(&m, KM_DEV_CONTROLLER, 0, "Swap", path, sizeof path) == 0 && strstr(path, "/swap-controller.txt"), "a controller preset's file name");
      int nk = km_presets_load(list, KM_MAX_PRESETS, KM_DEV_KEYBOARD, err, sizeof err), nc = km_presets_load(list, KM_MAX_PRESETS, KM_DEV_CONTROLLER, err, sizeof err);
      CHECK(nk == 4 && nc == 2 && !strcmp(list[0].name, "Default") && !strcmp(list[1].name, "Swap") && list[1].device == KM_DEV_CONTROLLER, "each device lists its own presets, after Default");
    }

    // the trackpad as a stick (km_touch_sticks): the finger's offset from its centre is the push of the sticks the mouse drives, full at the radius, Invert Y and the
    // sensitivity followed, nothing for a map whose mouse drives no stick
    { int32_t ts[4]; int dr[2]; const double r = KM_TP_RADIUS;
      km_default(&m); km_mouse_use(&m, KM_OUT_RSTICK);
      CHECK(fabs(km_touch_radius(&m) - r) < 1e-9, "the right stick at sensitivity 1: the radius is KM_TP_RADIUS");
      km_touch_sticks(&m, r / 2, 0, ts, dr);
      CHECK(dr[1] && !dr[0] && abs(ts[2] - 16384) < 2 && !ts[3] && !ts[0] && !ts[1], "half the radius right: the right stick half right, the left stick not the finger's");
      km_touch_sticks(&m, 0, r * 3, ts, dr);
      CHECK(ts[3] == 32767 && !ts[2], "past the radius up: the right stick fully up");
      km_touch_sticks(&m, r, r, ts, dr);
      CHECK(abs(ts[2] - 23170) < 2 && abs(ts[3] - 23170) < 2, "diagonally past the radius: fully over, on the diagonal (not 100% each way)");
      km_touch_sticks(&m, 0, 0, ts, dr);
      CHECK(dr[1] && !ts[2] && !ts[3], "at the centre: the stick in the middle (the game's own dead zone applies, nothing is lifted)");
      km_mouse_invert(&m, KM_OUT_RSTICK, 1); km_touch_sticks(&m, 0, r / 2, ts, dr);
      CHECK(abs(ts[3] + 16384) < 2, "Invert Y: the finger up pushes the stick down");
      km_mouse_invert(&m, KM_OUT_RSTICK, 0); m.mouse_speed[KM_OUT_RSTICK] = 2; km_touch_sticks(&m, r / 4, 0, ts, dr);
      CHECK(fabs(km_touch_radius(&m) - r / 2) < 1e-9 && abs(ts[2] - 16384) < 2, "sensitivity 2: half the radius, a quarter of KM_TP_RADIUS is half over");
      km_default(&m); km_mouse_use(&m, KM_OUT_LSTICK); km_touch_sticks(&m, -r, 0, ts, dr);
      CHECK(dr[0] && !dr[1] && ts[0] == -32767, "the left stick: the finger left pushes it fully left");
      km_default(&m); km_mouse_use(&m, KM_OUT_MOTION);
      CHECK(km_touch_radius(&m) == 0, "the mouse on the motion controls: no trackpad stick (the turns stay with the pointer's movement)");
      km_mouse ms; memset(&ms, 0, sizeof ms); km_mouse_out mo; km_default(&m); km_mouse_use(&m, KM_OUT_RSTICK);
      for (int i = 0; i < 10; i++) km_mouse_step(&m, &ms, 3, 0, 1.0 / 120, &mo);
      km_mouse_still(&ms); km_mouse_step(&m, &ms, 0, 0, 1.0 / 120, &mo);
      CHECK(!mo.sticks[2], "the finger lifted: the movement that went with it is forgotten, no flick after");
      CHECK(km_touch_same(1, 0.017, 0.016, 2), "a key, the touch ends 16 ms later and begins again 17 ms after, 2 points off: the same finger, its push kept");
      CHECK(km_touch_same(1, 0.115, 0.002, 0.4), "the slowest restart measured, 115 ms: still the same finger");
      CHECK(!km_touch_same(1, KM_TP_GRACE + 0.01, 0.01, 2), "a touch beginning after the grace: a new finger, centred where it lands");
      CHECK(!km_touch_same(1, 0.01, 0.01, KM_TP_SAME + 5), "a touch beginning in time but elsewhere on the trackpad: another finger");
      CHECK(!km_touch_same(1, 0.01, 0.5, 2), "no key just before the end: the finger was lifted, and one put down at once is a new centre");
      CHECK(!km_touch_same(1, 0.01, -1, 2), "no key at all: lifted");
      CHECK(km_touch_grace(0.5) == 0 && km_touch_grace(-1) == 0, "lifted with no key just before: the stick goes back at once, no grace");
      CHECK(!km_touch_same(0, 0.01, 0.01, 2), "no finger held before: a new one");

      // edge spin (km_es_spin): begun as the finger reaches an edge moving outward, at its speed (KM_ES_MIN at least), kept while it stays there, stopped as it leaves
      double sx = 0, sy = 0;
      CHECK(km_es_edges(0.5, 0.5) == 0 && km_es_edges(0.5, 0.97) == KM_ES_TOP && km_es_edges(0.02, 0.02) == (KM_ES_LEFT | KM_ES_BOTTOM), "the edges: none in the middle, the top, a corner");
      km_es_spin(KM_ES_TOP, 0, -400, &sx, &sy);
      CHECK(sx == 0 && sy == -400, "the finger reaches the top moving up at 400 points/s (the pointer's y down): it spins up at 400");
      km_es_spin(KM_ES_TOP, 0, 0, &sx, &sy);
      CHECK(sy == -400, "the finger stopped at the top: the spin goes on");
      km_es_spin(0, 0, 50, &sx, &sy);
      CHECK(sy == 0, "the finger moves back in: the spin stops");
      sx = sy = 0; km_es_spin(KM_ES_TOP, 0, 300, &sx, &sy);
      CHECK(sy == 0, "a finger at the top moving down (coming in): no spin");
      sx = sy = 0; km_es_spin(KM_ES_RIGHT, 20, 0, &sx, &sy);
      CHECK(sx == KM_ES_MIN, "a finger creeping to the right edge: it spins at KM_ES_MIN");
      sx = sy = 0; km_es_spin(KM_ES_LEFT | KM_ES_TOP, -5000, -200, &sx, &sy);
      CHECK(sx == -KM_ES_MAX && sy == -200, "the top left corner, fast left and up: both ways, the fast one at KM_ES_MAX");
      km_es_spin(KM_ES_TOP, 0, 0, &sx, &sy);
      CHECK(sx == 0 && sy == -200, "the finger slid off the left edge along the top: the left spin stops, the upward one goes on");

      // the finger as the front ends follow it (km_tp): a key's restart keeps its push, a lift lets go at once, an edge spins the pointer's movement on
      km_tp tp; int32_t st4[4]; double ddx, ddy; const double tk = 1.0 / 120;
      km_default(&m); km_mouse_use(&m, KM_OUT_RSTICK); km_tp_init(&tp, 1, 1);
      CHECK(km_tp_touch(&tp, 1, 100, 100, 0.3, 0.5, 10.0) == 1, "a finger lands: a new finger, centred there");
      km_tp_touch(&tp, 0, 100 + r / 2, 100, 0.35, 0.5, 10.1); memset(st4, 0, sizeof st4); km_tp_sticks(&m, &tp, st4);
      CHECK(abs(st4[2] - 16384) < 2, "it moves half the radius right: the right stick half right");
      km_tp_key(&tp, 10.200); CHECK(km_tp_end(&tp, 10.210) == 0, "a key goes down and the touch ends 10 ms later: not a lift");
      memset(st4, 0, sizeof st4); km_tp_sticks(&m, &tp, st4); CHECK(abs(st4[2] - 16384) < 2, "meanwhile the stick keeps its push");
      ddx = ddy = 0; CHECK(km_tp_tick(&tp, &ddx, &ddy, tk, 10.300) == 0, "90 ms on, within the grace: still held");
      CHECK(km_tp_touch(&tp, 1, 100 + r / 2 + 1, 100, 0.35, 0.5, 10.325) == 0, "the touch begins again 115 ms after, a point off: the same finger");
      memset(st4, 0, sizeof st4); km_tp_sticks(&m, &tp, st4); CHECK(abs(st4[2] - (int32_t)lrint((r / 2 + 1) / r * 32767)) < 2, "its centre kept: the push goes on (a point further)");
      CHECK(km_tp_end(&tp, 12.0) == 1, "the touch ends with no key just before: lifted, at once");
      memset(st4, 0, sizeof st4); km_tp_sticks(&m, &tp, st4); CHECK(!st4[2] && !st4[3], "lifted: the stick is the pointer's again (nothing held)");
      km_tp_key(&tp, 13.000); km_tp_end(&tp, 13.010); ddx = ddy = 0;
      CHECK(km_tp_tick(&tp, &ddx, &ddy, tk, 13.5) == 0, "no finger held: no lift to report");
      km_tp_touch(&tp, 1, 50, 50, 0.2, 0.5, 14.0); km_tp_key(&tp, 14.1); km_tp_end(&tp, 14.11); ddx = ddy = 0;
      CHECK(km_tp_tick(&tp, &ddx, &ddy, tk, 14.5) == 1, "a key's end and nothing begins again within the grace: lifted on the tick after it");
      km_tp_init(&tp, 1, 1); km_tp_touch(&tp, 1, 100, 100, 0.5, 0.8, 20.0);
      for (int i = 0; i < 12; i++) { ddx = 0; ddy = -400 * tk; km_tp_tick(&tp, &ddx, &ddy, tk, 20.0 + i * tk); }   // moving up at 400 points/s
      km_tp_touch(&tp, 0, 100, 150, 0.5, 0.97, 20.1);   // reaches the top
      ddx = ddy = 0; km_tp_tick(&tp, &ddx, &ddy, tk, 20.11);
      CHECK(ddy < -2.5 && ddy > -4, "the finger reaches the top moving up and rests there: the pointer goes on up, about 400 points/s");
      km_tp_touch(&tp, 0, 100, 140, 0.5, 0.85, 20.2); ddx = ddy = 0; km_tp_tick(&tp, &ddx, &ddy, tk, 20.21);
      CHECK(ddy == 0, "it moves back in: the spin stops");
      km_tp_init(&tp, 0, 1); km_tp_touch(&tp, 1, 100, 100, 0.3, 0.5, 30.0); km_tp_touch(&tp, 0, 100 + r, 100, 0.4, 0.5, 30.1);
      memset(st4, 0, sizeof st4); km_tp_sticks(&m, &tp, st4); CHECK(!st4[2], "the finger stick off (TRACKPAD=swipe): the sticks stay the pointer's speed");

      // the trackpad's mode and the mode shift (TRACKPAD, MOTIONHOLD): parsed, saved with the keyboard's part, and the shift turning the movement to the motion controls
      { keymap a; char o[KM_FORMAT_MAX], err[128];
        km_default(&a); CHECK(a.tp_mode == KM_TP_STICK && a.motion_hold == KM_NONE && km_format(&a, o, sizeof o) == 0, "the default: a finger stick, no mode shift, nothing saved");
        CHECK(km_parse(&a, "TRACKPAD=swipe MOTIONHOLD=zr", err, sizeof err) == 0 && a.tp_mode == KM_TP_SWIPE && a.motion_hold == KM_ZR, "TRACKPAD=swipe MOTIONHOLD=zr");
        km_format(&a, o, sizeof o); keymap b; km_parse(&b, o, NULL, 0);
        CHECK(strstr(o, " TRACKPAD=swipe MOTIONHOLD=ZR") && km_same(&a, &b), "saved with the keyboard's part, and read back the same");
        CHECK(km_parse(&a, "MOTIONHOLD=RUP", NULL, 0) == 1 && a.motion_hold == KM_NONE, "MOTIONHOLD takes a button, not a stick direction");
        CHECK(km_parse(&a, "TRACKPAD=fast", NULL, 0) == 1 && a.tp_mode == KM_TP_STICK, "TRACKPAD takes stick or swipe");
        CHECK(km_parse(&a, "pro-controller.TRACKPAD=swipe", NULL, 0) == 1, "neither is a controller map's");
        km_parse(&a, "MOTIONHOLD=ZR MOTIONHOLD=none", NULL, 0); CHECK(a.motion_hold == KM_NONE, "MOTIONHOLD=none: no mode shift");
      }
      { keymap a; km_default(&a); km_mouse_use(&a, KM_OUT_RSTICK); a.motion_hold = KM_ZR;
        km_mouse s1, s2; memset(&s1, 0, sizeof s1); memset(&s2, 0, sizeof s2); int sh = 0; km_mouse_out mo;
        for (int i = 0; i < 30; i++) km_mouse_tick(&a, &s1, &s2, &sh, 0, 150 * tk, 0, tk, &mo);
        CHECK(!sh && mo.sticks[2] > 0 && !mo.motion, "ZR up: the mouse moves the right stick");
        for (int i = 0; i < 30; i++) km_mouse_tick(&a, &s1, &s2, &sh, DM_BTN_ZR, 150 * tk, 0, tk, &mo);
        CHECK(sh && !mo.sticks[2] && mo.motion && mo.yaw < -0.05, "ZR held: the right stick rests, the movement turns the motion controls (right)");
        km_mouse_tick(&a, &s1, &s2, &sh, 0, 0, 0, tk, &mo);
        CHECK(!sh && !mo.sticks[2], "ZR let go with the pointer still: back to the stick, at rest (nothing carried over)");
        a.motion_hold = KM_NONE; km_mouse_tick(&a, &s1, &s2, &sh, DM_BTN_ZR, 150 * tk, 0, tk, &mo);
        CHECK(!sh && !mo.motion, "no MOTIONHOLD: ZR changes nothing");
        km_mouse_use(&a, KM_OUT_MOTION); a.motion_hold = KM_ZR; km_mouse_tick(&a, &s1, &s2, &sh, DM_BTN_ZR, 150 * tk, 0, tk, &mo);
        CHECK(!sh && mo.motion, "the mouse on the motion controls already: no shift, the same motion");
      }
    }

    // mouse movement through the map (km_mouse_step), as the game ticks it at 120 Hz: a steady speed holds the stick steady where the formula puts it, the stick goes back once the
    // pointer stops, a trackpad's uneven reports stay near the mean, Invert Y, the left stick, a fast flick pressing a button, the motion turns
    { const double dt = 1.0 / 120; km_mouse ms; km_mouse_out mo;
      km_default(&m); km_mouse_use(&m, KM_OUT_RSTICK);   // right stick, sensitivity 1: 300 points/s full over
      memset(&ms, 0, sizeof ms); for (int i = 0; i < 60; i++) km_mouse_step(&m, &ms, 150 * dt, 0, dt, &mo);   // 150 points/s right, half a second
      int32_t want = (int32_t)lrint((KM_ML_DEAD + (1 - KM_ML_DEAD) * 0.5) * 32767);   // 0.5 over, lifted past the dead zone: about 19300
      CHECK(abs(mo.sticks[2] - want) < 200 && mo.sticks[3] == 0 && !mo.sticks[0] && !mo.sticks[1], "150 points/s right: the right stick right, about 59%");
      int32_t lo = 32767, hi = 0; for (int i = 0; i < 30; i++) { km_mouse_step(&m, &ms, 150 * dt, 0, dt, &mo); if (mo.sticks[2] < lo) lo = mo.sticks[2]; if (mo.sticks[2] > hi) hi = mo.sticks[2]; }
      CHECK(hi - lo < 50, "a steady speed: a steady stick");
      km_mouse_step(&m, &ms, 150 * 0.5, 0, 0.5, &mo);   // a late tick: half a second of the same movement (the main thread was busy)
      CHECK(abs(mo.sticks[2] - want) < 200, "a tick half a second late: the same speed, no jump");
      int stopped = 0; for (int i = 0; i < 30 && !stopped; i++) { km_mouse_step(&m, &ms, 0, 0, dt, &mo); if (!mo.sticks[2]) stopped = i + 1; }
      CHECK(stopped && stopped <= 12, "the pointer stops: the stick back within a tenth of a second");
      memset(&ms, 0, sizeof ms); lo = 32767; hi = 0;   // a trackpad reporting every other tick (60 Hz): 150 points/s on average
      for (int i = 0; i < 90; i++) { km_mouse_step(&m, &ms, i % 2 ? 0 : 150 * 2 * dt, 0, dt, &mo); if (i > 60) { if (mo.sticks[2] < lo) lo = mo.sticks[2]; if (mo.sticks[2] > hi) hi = mo.sticks[2]; } }
      CHECK(lo > want * 97 / 100 && hi < want * 103 / 100, "a trackpad at 60 Hz: the stick steady (the window takes the speed over its reports)");
      memset(&ms, 0, sizeof ms); lo = 32767; hi = 0;   // a mouse reporting every fourth tick (30 Hz)
      for (int i = 0; i < 120; i++) { km_mouse_step(&m, &ms, i % 4 ? 0 : 150 * 4 * dt, 0, dt, &mo); if (i > 60) { if (mo.sticks[2] < lo) lo = mo.sticks[2]; if (mo.sticks[2] > hi) hi = mo.sticks[2]; } }
      CHECK(lo > want * 8 / 10 && hi < want * 12 / 10, "a mouse at 30 Hz: within 20%, never back to the middle between reports");
      memset(&ms, 0, sizeof ms); for (int i = 0; i < 60; i++) km_mouse_step(&m, &ms, 0, -1000 * dt, dt, &mo);   // fast up
      CHECK(mo.sticks[3] == 32767 && !mo.sticks[2], "fast up: the right stick fully up");
      km_mouse_invert(&m, KM_OUT_RSTICK, 1); memset(&ms, 0, sizeof ms); for (int i = 0; i < 60; i++) km_mouse_step(&m, &ms, 0, -150 * dt, dt, &mo);
      CHECK(mo.sticks[3] < -want + 200 && mo.sticks[3] > -want - 200, "Invert Y: up is the stick down");
      memset(&ms, 0, sizeof ms); for (int i = 0; i < 60; i++) km_mouse_step(&m, &ms, 100 * dt, -100 * dt, dt, &mo);   // diagonal: both axes, the same length
      CHECK(mo.sticks[2] > 0 && mo.sticks[3] < 0 && abs(mo.sticks[2] + mo.sticks[3]) < 100, "a diagonal (inverted): right and down, equal");
      km_mouse_use(&m, KM_OUT_LSTICK); memset(&ms, 0, sizeof ms); for (int i = 0; i < 60; i++) km_mouse_step(&m, &ms, -150 * dt, 0, dt, &mo);
      CHECK(abs(mo.sticks[0] + want) < 200 && !mo.sticks[2], "on the left stick: left");
      km_mouse_use(&m, -1); km_bind(&m, 0, KM_ZR, KM_MAXIS + 2); memset(&ms, 0, sizeof ms);
      km_mouse_step(&m, &ms, 100 * dt, 0, dt, &mo); CHECK(!mo.press, "Mouse → on ZR: slow, no press");
      for (int i = 0; i < 10; i++) km_mouse_step(&m, &ms, 1500 * dt, 0, dt, &mo); CHECK(mo.press == DM_BTN_ZR, "a fast flick presses ZR");
      for (int i = 0; i < 20; i++) km_mouse_step(&m, &ms, 0, 0, dt, &mo); CHECK(!mo.press, "and lets it go");
      km_mouse_use(&m, KM_OUT_MOTION); memset(&ms, 0, sizeof ms);   // motion, sensitivity 1: 0.0025 rad a point
      for (int i = 0; i < 120; i++) km_mouse_step(&m, &ms, 200 * dt, 0, dt, &mo);   // 200 points right in a second: about 0.5 rad turned right
      CHECK(mo.motion && mo.yaw < -0.4 && mo.yaw > -0.5 && mo.turn_rate < -0.45 && !mo.sticks[2], "right: the controller turned right, about 0.5 rad");
      for (int i = 0; i < 240; i++) km_mouse_step(&m, &ms, 0, -400 * dt, dt, &mo);   // up, far
      CHECK(mo.tilt > 1.19 && mo.tilt <= 1.2, "up: tilted up, held at 1.2 rad");
      for (int i = 0; i < 60; i++) km_mouse_step(&m, &ms, 0, 0, dt, &mo);
      CHECK(mo.motion && fabs(mo.turn_rate) < 1e-3 && fabs(mo.tilt_rate) < 1e-3 && mo.tilt > 1.19, "the pointer stops: still, the tilt kept");
    }

    // the largest map (every binding on a target) fits the buffers sized for it; a save that fails before its path is known leaves the path empty
    { static keymap big; km_default(&big);
      for (int p = 1; p < KM_PADS; p++) { char nm[16]; snprintf(nm, sizeof nm, "Controller %d", p); km_pad_add(&big, nm, 1);
          for (int c = 0; c < KM_SLOTS; c++) km_bind(&big, p, km_fits(c % KM_N, c) ? c % KM_N : c % KM_TLEFT, c); }
      static char f1[KM_FORMAT_MAX], f2[KM_FORMAT_MAX];
      CHECK(km_format(&big, f1, sizeof f1) < (int)sizeof f1 && km_preset_write(&big, KM_DEV_KEYBOARD, 0, "Every key", f2, sizeof f2) < (int)sizeof f2, "every input of every controller map: the full form and the file fit");
      keymap back; CHECK(km_parse(&back, f1, NULL, 0) == 0 && km_same(&big, &back), "and read back"); }
    unsetenv("HOME"); path[0] = 'x'; CHECK(km_preset_save(&m, KM_DEV_KEYBOARD, 0, "No home", path, sizeof path) == -1 && !path[0], "no HOME: -1, no path");
    printf("t_keymap: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
