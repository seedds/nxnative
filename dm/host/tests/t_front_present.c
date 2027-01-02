// Check the Mac presentation policies (../front_mac_present.h): the layer's opacity (GitHub issue #1821) and the screen's mode in fullscreen.
#import "../front_mac_fullscreen.h"
#include "../front_mac_present.h"
#include <stdio.h>
#include <string.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

int main(void) {
    CHECK(front_mac_drawable_scale(1, 1, 5120, 2880, 3840, 2160) == 0.75, "scaled 4K desktop -> 4K fullscreen");
    CHECK(front_mac_drawable_scale(0, 1, 5120, 2880, 3840, 2160) == 1, "window keeps its backing size");
    CHECK(front_mac_drawable_scale(1, 0, 3840, 2160, 1920, 1080) == 1, "1x non-HiDPI mode keeps its backing size");
    CHECK(front_mac_drawable_scale(1, 1, 5120, 2880, 5120, 2880) == 1, "native 5K stays 5K");
    CHECK(front_mac_drawable_scale(1, 1, 2560, 1440, 3840, 2160) == 1, "smaller backing stays smaller");
    CHECK(front_mac_drawable_scale(1, 1, 5120, 2880, 0, 0) == 1, "unknown native size keeps backing");
    CHECK(front_mac_drawable_scale(1, 1, 5120, 2800, 3840, 2160) == 0.75, "shorter view fits by width");
    CHECK(front_mac_drawable_scale(1, 1, 2800, 5120, 2160, 3840) == 0.75, "portrait view fits by height");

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
    CHECK(front_mac_window_top(NULL) == FRONT_MAC_TOP_OFF, "DM_WINDOW_TOP unset -> off");
    CHECK(front_mac_window_top("") == FRONT_MAC_TOP_OFF, "DM_WINDOW_TOP empty -> off");
    CHECK(front_mac_window_top("0") == FRONT_MAC_TOP_OFF, "DM_WINDOW_TOP=0 -> off");
    CHECK(front_mac_window_top("bogus") == FRONT_MAC_TOP_OFF, "DM_WINDOW_TOP non-numeric -> off");
    CHECK(front_mac_window_top("spaces1") == FRONT_MAC_TOP_OFF, "DM_WINDOW_TOP prefix of spaces -> off");
    CHECK(front_mac_window_top("1") == FRONT_MAC_TOP_FLOAT, "DM_WINDOW_TOP=1 -> floating level only");
    CHECK(front_mac_window_top("2") == FRONT_MAC_TOP_FLOAT, "DM_WINDOW_TOP nonzero -> floating level only");
    CHECK(front_mac_window_top("spaces") == FRONT_MAC_TOP_SPACES, "DM_WINDOW_TOP=spaces -> on every Space");

    CHECK(front_mac_want_fullscreen(NULL, FRONT_MAC_TOP_OFF) == 0, "DM_FULLSCREEN unset -> window");
    CHECK(front_mac_want_fullscreen("0", FRONT_MAC_TOP_OFF) == 0, "DM_FULLSCREEN=0 -> window");
    CHECK(front_mac_want_fullscreen("1", FRONT_MAC_TOP_OFF) == 1, "DM_FULLSCREEN=1 without top -> fullscreen");
    CHECK(front_mac_want_fullscreen("yes", FRONT_MAC_TOP_OFF) == 1, "DM_FULLSCREEN non-zero string without top -> fullscreen");
    CHECK(front_mac_want_fullscreen("1", FRONT_MAC_TOP_FLOAT) == 1, "DM_WINDOW_TOP=1 keeps startup DM_FULLSCREEN=1");
    CHECK(front_mac_want_fullscreen("0", FRONT_MAC_TOP_FLOAT) == 0, "DM_WINDOW_TOP=1 with DM_FULLSCREEN=0 -> window");
    CHECK(front_mac_want_fullscreen("1", FRONT_MAC_TOP_SPACES) == 0, "DM_WINDOW_TOP=spaces suppresses startup DM_FULLSCREEN=1");
    CHECK(front_mac_want_fullscreen("yes", FRONT_MAC_TOP_SPACES) == 0, "DM_WINDOW_TOP=spaces suppresses any startup DM_FULLSCREEN");

    CHECK(front_mac_want_fullscreen("2", FRONT_MAC_TOP_OFF), "immersive starts in fullscreen");
    CHECK(front_mac_want_fullscreen("2", FRONT_MAC_TOP_FLOAT), "Keep on Top allows immersive fullscreen");
    CHECK(!front_mac_want_fullscreen("2", FRONT_MAC_TOP_SPACES), "all Spaces suppresses immersive fullscreen");

    NSApplicationPresentationOptions keep = NSApplicationPresentationFullScreen | NSApplicationPresentationDisableHideApplication;
    NSApplicationPresentationOptions proposed = keep | NSApplicationPresentationAutoHideDock | NSApplicationPresentationAutoHideMenuBar | NSApplicationPresentationAutoHideToolbar;
    const char *ordinary[] = { NULL, "0", "1", "yes", "2x" };
    for (size_t i = 0; i < sizeof ordinary / sizeof ordinary[0]; i++)
        CHECK(front_mac_fullscreen_options(proposed, front_mac_immersive(ordinary[i])) == proposed, "ordinary entry keeps AppKit's proposal intact");
    CHECK(front_mac_fullscreen_options(proposed, front_mac_immersive("2")) == (keep | NSApplicationPresentationHideDock | NSApplicationPresentationHideMenuBar),
          "immersive replaces only the auto-hide flags");

    // DM_SCREEN selection: all-ASCII digits = CGDirectDisplayID (NSScreenNumber), #<n> = 0-based index, else case-insensitive substring
    const front_mac_screen_info screens[] = {
        {1u, "Built-in Retina Display"},
        {3u, "DELL S2725QC"},
        {69734662u, "Studio Display #3"},
        {0u, NULL},
    };
    const int nscreens = (int)(sizeof screens / sizeof screens[0]);
    CHECK(front_mac_pick_screen(NULL, screens, nscreens) == -1, "DM_SCREEN unset -> none");
    CHECK(front_mac_pick_screen("", screens, nscreens) == -1, "DM_SCREEN empty -> none");
    CHECK(front_mac_pick_screen("1", screens, 0) == -1, "empty screen list -> none");
    CHECK(front_mac_pick_screen("1", NULL, nscreens) == -1, "NULL screen list -> none");

    // Display ID matching (NX2Apple compatibility: 1 picks display_id 1 at index 0, not index 1)
    CHECK(front_mac_pick_screen("1", screens, nscreens) == 0, "DM_SCREEN=1 -> display_id 1 (index 0)");
    CHECK(front_mac_pick_screen("3", screens, nscreens) == 1, "DM_SCREEN=3 -> display_id 3 (index 1)");
    CHECK(front_mac_pick_screen("69734662", screens, nscreens) == 2, "DM_SCREEN=69734662 -> large display_id (index 2)");
    CHECK(front_mac_pick_screen("0", screens, nscreens) == -1, "DM_SCREEN=0 (kCGNullDirectDisplay) -> none");
    CHECK(front_mac_pick_screen("2", screens, nscreens) == -1, "unmatched display ID does not fall through to S2725QC");
    CHECK(front_mac_pick_screen("27", screens, nscreens) == -1, "all-digit string does not fall through to substring match");
    CHECK(front_mac_pick_screen("4294967297", screens, nscreens) == -1, "uint32 overflow does not wrap to display_id 1");
    CHECK(front_mac_pick_screen("99999999999999999999999999", screens, nscreens) == -1, "huge digit string -> none");

    // Positional index (#<n>)
    CHECK(front_mac_pick_screen("#0", screens, nscreens) == 0, "DM_SCREEN=#0 -> index 0");
    CHECK(front_mac_pick_screen("#1", screens, nscreens) == 1, "DM_SCREEN=#1 -> index 1");
    CHECK(front_mac_pick_screen("#3", screens, nscreens) == 3, "DM_SCREEN=#3 -> index 3 (even with NULL name)");
    CHECK(front_mac_pick_screen("#4", screens, nscreens) == -1, "DM_SCREEN=#4 out of range -> none");
    CHECK(front_mac_pick_screen("#3", screens, 3) == -1, "out-of-range #<n> does not fall through to 'Studio Display #3'");
    CHECK(front_mac_pick_screen("#4294967296", screens, nscreens) == -1, "overflowed #<n> -> none");

    // Name substring matching (ASCII case-insensitive) and edge cases
    CHECK(front_mac_pick_screen("dell", screens, nscreens) == 1, "DM_SCREEN=dell -> DELL S2725QC");
    CHECK(front_mac_pick_screen("BUILT-IN", screens, nscreens) == 0, "DM_SCREEN=BUILT-IN -> Built-in Retina Display");
    CHECK(front_mac_pick_screen("s2725qc", screens, nscreens) == 1, "DM_SCREEN=s2725qc -> DELL S2725QC");
    CHECK(front_mac_pick_screen("display", screens, nscreens) == 0, "first matching screen wins");
    CHECK(front_mac_pick_screen("Studio", screens, nscreens) == 2, "DM_SCREEN=Studio -> Studio Display #3");
    CHECK(front_mac_pick_screen("nonexistent", screens, nscreens) == -1, "unmatched name -> none");
    CHECK(front_mac_pick_screen("#", screens, nscreens) == 2, "bare '#' treated as name substring");
    CHECK(front_mac_pick_screen("#foo", screens, nscreens) == -1, "non-digit '#foo' treated as name substring");
    CHECK(front_mac_pick_screen("\xff\xfe", screens, nscreens) == -1, "invalid UTF-8 -> none without crash");
    CHECK(front_mac_pick_screen("\xd9\xa1", screens, nscreens) == -1, "non-ASCII Unicode digit is not treated as index 0");

    // DM_PRESENT_QUEUE parsing and auto policy (#2362)
    CHECK(front_mac_present_queue_mode(NULL, 1) == FRONT_MAC_PQ_AUTO, "DM_PRESENT_QUEUE unset on Mac -> auto");
    CHECK(front_mac_present_queue_mode("", 1) == FRONT_MAC_PQ_AUTO, "DM_PRESENT_QUEUE empty on Mac -> auto");
    CHECK(front_mac_present_queue_mode(NULL, 0) == FRONT_MAC_PQ_OFF, "DM_PRESENT_QUEUE unset on iOS -> off");
    CHECK(front_mac_present_queue_mode("auto", 1) == FRONT_MAC_PQ_AUTO, "DM_PRESENT_QUEUE=auto on Mac -> auto");
    CHECK(front_mac_present_queue_mode("auto", 0) == FRONT_MAC_PQ_AUTO, "DM_PRESENT_QUEUE=auto on iOS -> auto");
    CHECK(front_mac_present_queue_mode("0", 1) == FRONT_MAC_PQ_OFF, "DM_PRESENT_QUEUE=0 -> off");
    CHECK(front_mac_present_queue_mode("1", 1) == FRONT_MAC_PQ_ON, "DM_PRESENT_QUEUE=1 -> on");
    CHECK(front_mac_present_queue_mode("1", 0) == FRONT_MAC_PQ_ON, "DM_PRESENT_QUEUE=1 on iOS -> on");
    CHECK(front_mac_present_queue_mode("2", 1) == FRONT_MAC_PQ_ON, "DM_PRESENT_QUEUE=2 -> on");
    CHECK(front_mac_present_queue_mode("ab", 1) == FRONT_MAC_PQ_AB, "DM_PRESENT_QUEUE=ab -> ab");
    CHECK(front_mac_present_queue_mode("ab:1/2", 0) == FRONT_MAC_PQ_AB, "DM_PRESENT_QUEUE=ab:1/2 -> ab");
    CHECK(front_mac_present_queue_mode("bogus", 1) == FRONT_MAC_PQ_AUTO, "DM_PRESENT_QUEUE invalid on Mac -> auto");
    CHECK(front_mac_present_queue_mode("bogus", 0) == FRONT_MAC_PQ_OFF, "DM_PRESENT_QUEUE invalid on iOS -> off");

    // Auto mode enables g_pq4 only for Mac NVN opaque fullscreen on an external display
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_AUTO, 1, 1, 0, 1, 0, 0) == 1, "auto: Mac external opaque fullscreen NVN -> on");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_AUTO, 1, 0, 0, 1, 0, 0) == 0, "auto: Mac external window -> off");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_AUTO, 1, 1, 1, 1, 0, 0) == 0, "auto: Mac built-in opaque fullscreen -> off");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_AUTO, 1, 1, 0, 0, 0, 0) == 0, "auto: Mac external composited fullscreen -> off");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_AUTO, 1, 1, 0, 1, 1, 0) == 0, "auto: Mac external opaque fullscreen Vulkan/GL -> off");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_AUTO, 0, 1, 0, 1, 0, 0) == 0, "auto: iOS -> off");
    // Explicit overrides (0/1/ab), with external Vulkan/GL producers always staying on g_q4
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_OFF, 1, 1, 0, 1, 0, 1) == 0, "DM_PRESENT_QUEUE=0 -> always off");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_ON, 1, 0, 1, 0, 0, 0) == 1, "DM_PRESENT_QUEUE=1 -> on for NVN in any window/screen");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_ON, 0, 0, 1, 1, 0, 0) == 1, "DM_PRESENT_QUEUE=1 on iOS -> on for NVN");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_ON, 1, 1, 0, 1, 1, 0) == 0, "DM_PRESENT_QUEUE=1 -> off for Vulkan/GL external producer");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_AB, 1, 0, 1, 1, 0, 0) == 0, "DM_PRESENT_QUEUE=ab phase off -> off");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_AB, 1, 0, 1, 1, 0, 1) == 1, "DM_PRESENT_QUEUE=ab phase on -> on");
    CHECK(front_mac_present_queue_want(FRONT_MAC_PQ_AB, 1, 1, 0, 1, 1, 1) == 0, "DM_PRESENT_QUEUE=ab phase on, Vulkan/GL -> off");

    printf("front present policy: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
