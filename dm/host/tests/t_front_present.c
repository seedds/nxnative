// Check the Mac presentation policies (../front_mac_present.h): the layer's opacity (GitHub issue #1821), the screen's mode in fullscreen, the Display mode, the picture shape
// "auto" resolves to and the picture's rectangle in the view.
#include "../front_mac_present.h"
#include <math.h>
#include <stdio.h>
#include <string.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

int main(void) {
    // Environment variable parsing
    CHECK(front_mac_composited_mode(NULL) == FRONT_MAC_COMP_AUTO, "NULL -> auto");
    CHECK(front_mac_composited_mode("") == FRONT_MAC_COMP_AUTO, "empty -> auto");
    CHECK(front_mac_composited_mode("auto") == FRONT_MAC_COMP_AUTO, "auto -> auto");
    CHECK(front_mac_composited_mode("0") == FRONT_MAC_COMP_OFF, "0 -> forced opaque");
    CHECK(front_mac_composited_mode("1") == FRONT_MAC_COMP_ON, "1 -> forced non-opaque");
    CHECK(front_mac_composited_mode("2") == FRONT_MAC_COMP_ON, "nonzero -> forced non-opaque");
    CHECK(front_mac_composited_mode("bogus") == FRONT_MAC_COMP_AUTO, "invalid -> auto");

    // Auto mode: non-opaque only in native fullscreen on a mirrored display
    CHECK(front_mac_layer_opaque(FRONT_MAC_COMP_AUTO, 0, 0) == 1, "auto window unmirrored -> opaque");
    CHECK(front_mac_layer_opaque(FRONT_MAC_COMP_AUTO, 0, 1) == 1, "auto window mirrored -> opaque");
    CHECK(front_mac_layer_opaque(FRONT_MAC_COMP_AUTO, 1, 0) == 1, "auto fullscreen unmirrored -> opaque");
    CHECK(front_mac_layer_opaque(FRONT_MAC_COMP_AUTO, 1, 1) == 0, "auto fullscreen mirrored -> non-opaque");

    // Forced overrides apply in every display and window state
    for (int fs = 0; fs <= 1; fs++) {
        for (int mir = 0; mir <= 1; mir++) {
            CHECK(front_mac_layer_opaque(FRONT_MAC_COMP_ON, fs, mir) == 0, "DM_MAC_COMPOSITED=1 -> always non-opaque");
            CHECK(front_mac_layer_opaque(FRONT_MAC_COMP_OFF, fs, mir) == 1, "DM_MAC_COMPOSITED=0 -> always opaque");
        }
    }

    // Reason strings
    CHECK(!strcmp(front_mac_layer_opaque_why(FRONT_MAC_COMP_ON, 0, 0), "DM_MAC_COMPOSITED=1"), "why ON");
    CHECK(!strcmp(front_mac_layer_opaque_why(FRONT_MAC_COMP_OFF, 1, 1), "DM_MAC_COMPOSITED=0"), "why OFF");
    CHECK(!strcmp(front_mac_layer_opaque_why(FRONT_MAC_COMP_AUTO, 0, 1), "window"), "why window");
    CHECK(!strcmp(front_mac_layer_opaque_why(FRONT_MAC_COMP_AUTO, 1, 0), "fullscreen on an unmirrored display"), "why fullscreen unmirrored");
    CHECK(!strcmp(front_mac_layer_opaque_why(FRONT_MAC_COMP_AUTO, 1, 1), "fullscreen on a mirrored display"), "why fullscreen mirrored");

    // DM_SCREEN_MATCH parsing
    CHECK(front_mac_screen_match_mode(NULL) == FRONT_MAC_MATCH_AUTO, "unset -> auto");
    CHECK(front_mac_screen_match_mode("0") == FRONT_MAC_MATCH_OFF, "0 -> keeps every mode");
    CHECK(front_mac_screen_match_mode("1") == FRONT_MAC_MATCH_FIXED, "1 -> fixed-rate mode for variable-refresh screens too");
    CHECK(front_mac_screen_match_mode("") == FRONT_MAC_MATCH_AUTO, "empty -> auto");
    CHECK(front_mac_screen_match_mode("2") == FRONT_MAC_MATCH_AUTO, "other -> auto");

    // A variable-refresh mode is kept only by default, for 30/60 Hz requests, where the 120 Hz link paces it and no fixed >=120 Hz candidate exists
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_AUTO, 1, 60, 60, 1) == 1, "auto, VRR, 60 Hz req, fixed 60 candidate, 120 Hz link -> kept");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_AUTO, 1, 30, 60, 1) == 1, "auto, VRR, 30 Hz req, fixed 60 candidate, 120 Hz link -> kept");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_AUTO, 1, 60, 0, 1) == 1, "auto, VRR, 60 Hz req, no fixed candidate, 120 Hz link -> kept");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_AUTO, 1, 60, 120, 1) == 0, "240 Hz VRR with fixed 120 Hz candidate -> switches to fixed 120 Hz");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_AUTO, 1, 30, 120, 1) == 0, "240 Hz VRR at 30 Hz req with fixed 120 Hz candidate -> switches to fixed 120 Hz");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_AUTO, 1, 120, 60, 1) == 0, "120 Hz req -> handled by fixed/VRR mode search");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_FIXED, 1, 60, 60, 1) == 0, "DM_SCREEN_MATCH=1 -> switches to fixed-rate mode");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_FIXED, 1, 30, 60, 1) == 0, "DM_SCREEN_MATCH=1 at 30 Hz req -> switches to fixed-rate mode");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_AUTO, 0, 60, 60, 1) == 0, "fixed-rate mode -> not kept as VRR");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_AUTO, 1, 60, 60, 0) == 0, "no 120 Hz link (144 Hz or DM_PRESENT_LINK set) -> switches to fixed-rate mode");
    CHECK(front_mac_keep_vrr(FRONT_MAC_MATCH_AUTO, 1, 0, 60, 1) == 0, "zero request -> not kept");

    // DM_WINDOW_TOP parsing and startup DM_FULLSCREEN suppression
    CHECK(front_mac_window_top(NULL) == 0, "DM_WINDOW_TOP unset -> off");
    CHECK(front_mac_window_top("") == 0, "DM_WINDOW_TOP empty -> off");
    CHECK(front_mac_window_top("0") == 0, "DM_WINDOW_TOP=0 -> off");
    CHECK(front_mac_window_top("bogus") == 0, "DM_WINDOW_TOP non-numeric -> off");
    CHECK(front_mac_window_top("1") == 1, "DM_WINDOW_TOP=1 -> on");
    CHECK(front_mac_window_top("2") == 1, "DM_WINDOW_TOP nonzero -> on");

    CHECK(front_mac_want_fullscreen(NULL, 0) == 0, "DM_FULLSCREEN unset -> window");
    CHECK(front_mac_want_fullscreen("0", 0) == 0, "DM_FULLSCREEN=0 -> window");
    CHECK(front_mac_want_fullscreen("1", 0) == 1, "DM_FULLSCREEN=1 without top -> fullscreen");
    CHECK(front_mac_want_fullscreen("yes", 0) == 1, "DM_FULLSCREEN non-zero string without top -> fullscreen");
    CHECK(front_mac_want_fullscreen("1", 1) == 0, "DM_WINDOW_TOP=1 suppresses startup DM_FULLSCREEN=1");
    CHECK(front_mac_want_fullscreen("yes", 1) == 0, "DM_WINDOW_TOP=1 suppresses any startup DM_FULLSCREEN");

    // DM_FULLSCREEN parsing: 2 is the whole screen, any other value but 0 the native Space as before
    CHECK(front_mac_fullscreen_mode(NULL) == FRONT_MAC_FS_WINDOW, "unset -> window");
    CHECK(front_mac_fullscreen_mode("") == FRONT_MAC_FS_WINDOW, "empty -> window");
    CHECK(front_mac_fullscreen_mode("0") == FRONT_MAC_FS_WINDOW, "0 -> window");
    CHECK(front_mac_fullscreen_mode("1") == FRONT_MAC_FS_SPACE, "1 -> native fullscreen Space");
    CHECK(front_mac_fullscreen_mode("2") == FRONT_MAC_FS_WHOLE, "2 -> whole screen");
    CHECK(front_mac_fullscreen_mode("yes") == FRONT_MAC_FS_SPACE, "other -> native fullscreen Space");

    // The start mode: DM_FULLSCREEN's, a window under DM_WINDOW_TOP
    CHECK(front_mac_start_mode("2", 1) == FRONT_MAC_FS_WINDOW, "2 with DM_WINDOW_TOP -> window");
    CHECK(front_mac_start_mode("1", 1) == FRONT_MAC_FS_WINDOW, "1 with DM_WINDOW_TOP -> window");
    CHECK(front_mac_start_mode("2", 0) == FRONT_MAC_FS_WHOLE, "2 without DM_WINDOW_TOP -> whole screen");
    CHECK(front_mac_start_mode("1", 0) == FRONT_MAC_FS_SPACE, "1 without DM_WINDOW_TOP -> native fullscreen Space");
    CHECK(front_mac_start_mode(NULL, 0) == FRONT_MAC_FS_WINDOW, "unset -> window");
    CHECK(front_mac_start_mode("", 0) == FRONT_MAC_FS_WINDOW, "empty -> window");
    CHECK(front_mac_start_mode("0", 0) == FRONT_MAC_FS_WINDOW, "0 -> window");
    CHECK(front_mac_start_mode("yes", 0) == FRONT_MAC_FS_SPACE, "other without DM_WINDOW_TOP -> native fullscreen Space");
    CHECK(front_mac_start_mode(NULL, 1) == FRONT_MAC_FS_WINDOW, "unset with DM_WINDOW_TOP -> window");

    // Picture shape auto: the area the Display mode covers. A 16-inch MacBook Pro is 1728x1117 points; its Space drawable of 3456x2168 on the 3456x2234 panel
    // (docs/reference/rendering.md) leaves 1084 points, a 33-point camera housing. A 14-inch is 1512x982 points; the same housing is assumed there
    char v[16];
    front_mac_auto_shape(1728, 1117, 33, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "1.547"), "16-inch, whole screen -> the full frame, 1.547");
    front_mac_auto_shape(1728, 1117, 33, FRONT_MAC_FS_SPACE, v, sizeof v);
    CHECK(!strcmp(v, "1.594"), "16-inch, Space -> the frame below the housing, 1.594");
    CHECK(front_mac_auto_shape(1728, 1117, 33, FRONT_MAC_FS_WINDOW, v, sizeof v) == 0 && !strcmp(v, "0"), "16-inch, window -> 16:9");
    front_mac_auto_shape(1512, 982, 33, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "1.540"), "14-inch, whole screen -> 1.540");
    front_mac_auto_shape(1512, 982, 33, FRONT_MAC_FS_SPACE, v, sizeof v);
    CHECK(!strcmp(v, "1.593"), "14-inch, Space -> 1.593");
    front_mac_auto_shape(1680, 1050, 0, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "1.600"), "16:10 screen -> 1.600");
    front_mac_auto_shape(1680, 1050, 0, FRONT_MAC_FS_SPACE, v, sizeof v);
    CHECK(!strcmp(v, "1.600"), "16:10 screen without a housing, Space -> 1.600");
    front_mac_auto_shape(1920, 1080, 0, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "0"), "16:9 screen -> 0 (loader.c takes under 1.77)");
    front_mac_auto_shape(3440, 1440, 0, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "0"), "21:9 screen -> 0");
    front_mac_auto_shape(1024, 1024, 0, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "0"), "square screen -> 0 (loader.c takes 1.3 and up)");
    front_mac_auto_shape(0, 0, 0, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "0"), "no screen -> 0");
    // The ends of loader.c's range (strtof, a >= 1.3f && a < 1.77f), checked on the value written: 1.7694 is written 1.769, 1.7697 would be 1.770, which loader.c refuses;
    // 1.2996 is written 1.300, which loader.c takes, 1.2994 would be 1.299
    front_mac_auto_shape(17694, 10000, 0, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "1.769"), "1.7694 -> 1.769");
    front_mac_auto_shape(17697, 10000, 0, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "0"), "1.7697 -> 0, not 1.770");
    front_mac_auto_shape(12996, 10000, 0, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "1.300"), "1.2996 -> 1.300 (loader.c takes 1.3)");
    front_mac_auto_shape(12994, 10000, 0, FRONT_MAC_FS_WHOLE, v, sizeof v);
    CHECK(!strcmp(v, "0"), "1.2994 -> 0, not 1.299");

    // The picture's rectangle, as the present draws it: within 1 % the whole view, otherwise bars
    double r[4];
    front_mac_picture_rect(1728, 1117, 1920.0 / 1248, r);
    CHECK(r[0] == 0 && r[1] == 0 && r[2] == 1728 && r[3] == 1117, "1920x1248 on a 16-inch screen -> the whole view");
    front_mac_picture_rect(1728, 1117, 16.0 / 9, r);
    CHECK(r[0] == 0 && r[2] == 1728 && fabs(r[3] - 972) < 1e-9 && fabs(r[1] - 72.5) < 1e-9, "16:9 on a 16-inch screen -> bars above and below");
    front_mac_picture_rect(1920, 1080, 1920.0 / 1248, r);
    CHECK(r[1] == 0 && r[3] == 1080 && fabs(r[2] - 1661.538461538) < 1e-6 && fabs(r[0] - (1920 - r[2]) / 2) < 1e-9, "1920x1248 on a 16:9 view -> bars at the sides");
    front_mac_picture_rect(1280, 720, 16.0 / 9, r);
    CHECK(r[0] == 0 && r[1] == 0 && r[2] == 1280 && r[3] == 720, "16:9 in a 16:9 window -> the whole view");

    printf("front present policy: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
