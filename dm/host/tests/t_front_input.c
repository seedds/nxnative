// Check the Mac input focus routing policy (../front_mac_input.h, GitHub issue #3206):
// opt-in pad-only background routing (DM_PAD_BACKGROUND=1), keyboard/mouse release on focus loss,
// and button-up delivery on focus loss, minimize, deminiaturize, and in-app modal dialogs.
#include "../front_mac_input.h"
#include <stdint.h>
#include <stdio.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

// Minimal harness mirroring front_mac.m's keyboard/controller state and GameController background event gate.
typedef struct {
    front_mac_input in;
    uint64_t kbd_held;
    uint64_t pad_held;
    int gc_bg_prop;
    int kbd_releases;
    int pad_releases;
    int pad_resumes;
} sim_front;

static void sim_init(sim_front *f, int pad_bg, int key, int miniaturized) {
    *f = (sim_front){0};
    front_mac_input_init(&f->in, pad_bg, key, miniaturized);
    f->gc_bg_prop = f->in.gc_bg;
}

static front_mac_input_diff sim_sync(sim_front *f, int key, int miniaturized, int modal) {
    front_mac_input_diff d = front_mac_input_sync(&f->in, key, miniaturized, modal);
    if (d.gc_bg_changed) f->gc_bg_prop = f->in.gc_bg;
    if (d.kbd_release) { f->kbd_held = 0; f->kbd_releases++; }
    if (d.pad_release) { f->pad_held = 0; f->pad_releases++; }
    if (d.pad_resume) f->pad_resumes++;
    return d;
}

// Simulate a GameController event arriving from macOS: delivered while app is key or shouldMonitorBackgroundEvents is YES.
static void sim_gc_event(sim_front *f, int app_active, uint64_t buttons) {
    if (!app_active && !f->gc_bg_prop) return;
    if (!f->in.pad_on) return;
    f->pad_held = buttons;
}

// Simulate a raw HID / BLE / USB pad event arriving from macOS (always delivered in background, gated by pad_on).
static void sim_hid_event(sim_front *f, uint64_t buttons) {
    if (!f->in.pad_on) return;
    f->pad_held = buttons;
}

int main(void) {
    // Environment variable parsing
    CHECK(front_mac_pad_background(NULL) == 0, "NULL -> off");
    CHECK(front_mac_pad_background("") == 0, "empty -> off");
    CHECK(front_mac_pad_background("0") == 0, "0 -> off");
    CHECK(front_mac_pad_background("1") == 1, "1 -> on");
    CHECK(front_mac_pad_background("2") == 1, "nonzero -> on");
    CHECK(front_mac_pad_background("bogus") == 0, "non-numeric -> off");
    CHECK(front_mac_keep_focus(NULL, NULL, NULL, 0) == 0, "interactive play follows window focus");
    CHECK(front_mac_keep_focus(NULL, "", "", 0) == 0, "empty input settings follow window focus");
    CHECK(front_mac_keep_focus(NULL, "24:A", NULL, 0) == 1, "a key script keeps guest focus");
    CHECK(front_mac_keep_focus(NULL, NULL, "/tmp/input", 0) == 1, "a control file keeps guest focus");
    CHECK(front_mac_keep_focus(NULL, NULL, NULL, 1) == 1, "background controllers keep guest focus");
    CHECK(front_mac_keep_focus("0", "24:A", "/tmp/input", 1) == 0, "explicit zero tests real window focus");
    CHECK(front_mac_keep_focus("0", NULL, NULL, 1) == 0, "explicit zero overrides background controllers");
    CHECK(front_mac_keep_focus("1", NULL, NULL, 0) == 1, "explicit one keeps focus without scripted input");
    CHECK(front_mac_pause_on_focus_loss(NULL, 0) == 0, "DM_PAUSE_ON_FOCUS_LOSS unset -> off");
    CHECK(front_mac_pause_on_focus_loss("0", 0) == 0, "DM_PAUSE_ON_FOCUS_LOSS=0 -> off");
    CHECK(front_mac_pause_on_focus_loss("1", 0) == 1, "DM_PAUSE_ON_FOCUS_LOSS=1 -> on");
    CHECK(front_mac_pause_on_focus_loss("1", 1) == 0, "DM_FOCUS_KEEP overrides DM_PAUSE_ON_FOCUS_LOSS");
    CHECK(front_mac_window_hold(0, 0, 0, 0, 0) == FRONT_MAC_WINDOW_RUNNING, "disabling focus pause resumes an unfocused window");
    CHECK(front_mac_window_hold(1, 0, 0, 0, 0) == FRONT_MAC_WINDOW_PAUSED, "enabling focus pause holds an unfocused window");
    CHECK(front_mac_window_hold(1, 1, 0, 0, 0) == FRONT_MAC_WINDOW_RUNNING, "a key window plays even with focus pause enabled");
    CHECK(front_mac_window_hold(1, 0, 0, 1, 0) == FRONT_MAC_WINDOW_RUNNING, "the game's own modal does not trigger a focus pause");
    CHECK(front_mac_window_hold(0, 0, 1, 0, 0) == FRONT_MAC_WINDOW_MINIMIZED, "disabling focus pause still holds a minimized window");
    CHECK(front_mac_window_hold(1, 0, 1, 0, 0) == FRONT_MAC_WINDOW_PAUSED, "enabling focus pause also stops the minimized audio sink");
    CHECK(front_mac_window_hold(1, 0, 0, 0, 1) == FRONT_MAC_WINDOW_RUNNING, "exit handling releases an unfocused focus pause");
    CHECK(front_mac_window_hold(0, 0, 1, 0, 1) == FRONT_MAC_WINDOW_RUNNING, "exit handling releases a minimized hold");
    CHECK(front_mac_window_hold(1, 0, 1, 0, 1) == FRONT_MAC_WINDOW_RUNNING, "exit handling releases a minimized focus pause");

    // 1. Default mode (DM_PAD_BACKGROUND=0): focus loss releases both keyboard/mouse and controllers (issue #128)
    {
        sim_front f;
        sim_init(&f, 0, 1, 0);
        CHECK(f.in.kbd_on == 1 && f.in.pad_on == 1 && f.in.gc_bg == 0 && f.gc_bg_prop == 0, "default start focused");
        f.kbd_held = 0x1;
        sim_gc_event(&f, 1, 0x2);
        CHECK(f.pad_held == 0x2, "default focused pad press delivered");

        // Resign key -> releases both keyboard and controller (immediate button-up), no background GC subscription
        front_mac_input_diff d = sim_sync(&f, 0, 0, 0);
        CHECK(d.kbd_release == 1 && d.pad_release == 1 && d.pad_resume == 0 && d.gc_bg_changed == 0, "default resign key diff");
        CHECK(f.in.kbd_on == 0 && f.in.pad_on == 0 && f.kbd_held == 0 && f.pad_held == 0, "default resign key releases held inputs");

        // Events while unfocused are dropped
        sim_gc_event(&f, 0, 0x4);
        sim_hid_event(&f, 0x4);
        CHECK(f.pad_held == 0, "default unfocused pad events ignored");

        // Minimize while already unfocused does not double-release
        d = sim_sync(&f, 0, 1, 0);
        CHECK(d.kbd_release == 0 && d.pad_release == 0 && d.pad_resume == 0 && d.gc_bg_changed == 0, "default minimize while unfocused no-op");

        // Deminiaturize while unfocused keeps everything off until BecomeKey
        d = sim_sync(&f, 0, 0, 0);
        CHECK(d.pad_resume == 0 && f.in.kbd_on == 0 && f.in.pad_on == 0, "default deminiaturize unfocused stays off");

        // Become key resumes both
        d = sim_sync(&f, 1, 0, 0);
        CHECK(d.pad_resume == 1 && f.in.kbd_on == 1 && f.in.pad_on == 1 && f.gc_bg_prop == 0, "default become key resumes");

        // Unfocused launch starts with both off and resumes on BecomeKey
        sim_init(&f, 0, 0, 0);
        CHECK(f.in.kbd_on == 0 && f.in.pad_on == 0 && f.in.gc_bg == 0, "default unfocused launch starts off");
        d = sim_sync(&f, 1, 0, 0);
        CHECK(d.pad_resume == 1 && f.in.kbd_on == 1 && f.in.pad_on == 1, "default unfocused launch resumes on become key");
    }

    // 2. Opt-in background mode (DM_PAD_BACKGROUND=1): pad-only routing across focus loss & button-up delivery
    {
        sim_front f;
        sim_init(&f, 1, 1, 0);
        CHECK(f.in.kbd_on == 1 && f.in.pad_on == 1 && f.in.gc_bg == 1 && f.gc_bg_prop == 1, "bg start focused enables shouldMonitorBackgroundEvents");
        f.kbd_held = 0x1;
        sim_gc_event(&f, 1, 0x2);
        CHECK(f.pad_held == 0x2, "bg focused pad press delivered");

        // Lose focus (another app active): keyboard/mouse released, controller stays active, GC stays subscribed
        front_mac_input_diff d = sim_sync(&f, 0, 0, 0);
        CHECK(d.kbd_release == 1 && d.pad_release == 0 && d.pad_resume == 0 && d.gc_bg_changed == 0, "bg resign key releases kbd only");
        CHECK(f.in.kbd_on == 0 && f.in.pad_on == 1 && f.kbd_held == 0 && f.pad_held == 0x2 && f.gc_bg_prop == 1, "bg resign key keeps pad held");

        // Button-up arrives from GameController while another app is active -> clears without sticking
        sim_gc_event(&f, 0, 0);
        CHECK(f.pad_held == 0, "bg button-up delivered out of focus");

        // Further controller presses & releases out of focus work normally
        sim_gc_event(&f, 0, 0x8);
        CHECK(f.pad_held == 0x8, "bg pad press delivered out of focus");
        sim_gc_event(&f, 0, 0);
        CHECK(f.pad_held == 0, "bg second button-up delivered out of focus");

        // Returning focus re-enables keyboard without spuriously rereading or releasing pads
        d = sim_sync(&f, 1, 0, 0);
        CHECK(d.kbd_release == 0 && d.pad_release == 0 && d.pad_resume == 0 && d.gc_bg_changed == 0, "bg become key is no-op for already-active pads");
        CHECK(f.in.kbd_on == 1 && f.in.pad_on == 1 && f.gc_bg_prop == 1, "bg become key restores kbd");
    }

    // 3. Minimize & deminiaturize under DM_PAD_BACKGROUND=1 (both notification orders)
    {
        // Order A: ResignKey fires first (miniaturized=0), then Miniaturize fires (miniaturized=1)
        sim_front f;
        sim_init(&f, 1, 1, 0);
        sim_gc_event(&f, 1, 0x10);
        sim_sync(&f, 0, 0, 0);   // ResignKey
        CHECK(f.pad_held == 0x10 && f.in.pad_on == 1, "before minimize pad still held");

        front_mac_input_diff d = sim_sync(&f, 0, 1, 0);   // Miniaturize
        CHECK(d.kbd_release == 0 && d.pad_release == 1 && d.gc_bg_changed == 1, "bg minimize releases pads and disables gc_bg");
        CHECK(f.in.kbd_on == 0 && f.in.pad_on == 0 && f.pad_held == 0 && f.gc_bg_prop == 0, "bg minimize delivers button-up immediately");

        // Background GC and HID events while minimized cannot re-press buttons
        sim_gc_event(&f, 0, 0x20);
        sim_hid_event(&f, 0x20);
        CHECK(f.pad_held == 0, "bg minimized drops pad events");

        // Deminiaturize without becoming key: pads and gc_bg resume immediately, keyboard stays off
        d = sim_sync(&f, 0, 0, 0);
        CHECK(d.pad_resume == 1 && d.gc_bg_changed == 1 && f.in.kbd_on == 0 && f.in.pad_on == 1 && f.gc_bg_prop == 1, "bg deminiaturize unfocused resumes pads");
        sim_gc_event(&f, 0, 0x40);
        CHECK(f.pad_held == 0x40, "bg pad works again after deminiaturize without focus");

        // Subsequent BecomeKey enables keyboard without duplicate pad resume
        d = sim_sync(&f, 1, 0, 0);
        CHECK(d.pad_resume == 0 && f.in.kbd_on == 1 && f.in.pad_on == 1, "bg become key after deminiaturize avoids duplicate pad resume");

        // Order B: Miniaturize fires while key is still 1
        sim_init(&f, 1, 1, 0);
        f.kbd_held = 0x1;
        sim_gc_event(&f, 1, 0x2);
        d = sim_sync(&f, 1, 1, 0);
        CHECK(d.kbd_release == 1 && d.pad_release == 1 && d.gc_bg_changed == 1, "bg direct minimize releases both");
        CHECK(f.kbd_held == 0 && f.pad_held == 0 && f.in.kbd_on == 0 && f.in.pad_on == 0 && f.gc_bg_prop == 0, "bg direct minimize clears all state");
    }

    // 4. In-app modal dialogs (front_user_select / front_text_input) release pads even under DM_PAD_BACKGROUND=1
    {
        sim_front f;
        sim_init(&f, 1, 0, 0);   // unfocused with DM_PAD_BACKGROUND=1
        CHECK(f.in.kbd_on == 0 && f.in.pad_on == 1 && f.gc_bg_prop == 1, "bg unfocused launch activates pads");
        sim_gc_event(&f, 0, 0x1);
        CHECK(f.pad_held == 0x1, "bg unfocused launch pad press delivered");

        // Modal opens -> pads release immediately (e.g. held A that opened swkbd does not stick) and gc_bg pauses
        front_mac_input_diff d = sim_sync(&f, 0, 0, 1);
        CHECK(d.pad_release == 1 && d.gc_bg_changed == 1 && f.pad_held == 0 && f.in.pad_on == 0 && f.gc_bg_prop == 0, "bg modal open releases pads");
        sim_gc_event(&f, 1, 0x1);
        sim_hid_event(&f, 0x1);
        CHECK(f.pad_held == 0, "bg modal open blocks pad input");

        // BecomeKey while modal is still open stays blocked
        d = sim_sync(&f, 1, 0, 1);
        CHECK(d.pad_resume == 0 && f.in.kbd_on == 0 && f.in.pad_on == 0, "become key during modal keeps input blocked");

        // Modal closes while unfocused -> pads and gc_bg resume; keyboard stays off
        d = sim_sync(&f, 0, 0, 0);
        CHECK(d.pad_resume == 1 && d.gc_bg_changed == 1 && f.in.kbd_on == 0 && f.in.pad_on == 1 && f.gc_bg_prop == 1, "bg modal close unfocused resumes pads");

        // Modal opens & closes while focused -> both release and resume cleanly
        f.kbd_held = 0x1;
        sim_sync(&f, 1, 0, 0);
        f.kbd_held = 0x1;
        sim_gc_event(&f, 1, 0x2);
        d = sim_sync(&f, 1, 0, 1);
        CHECK(d.kbd_release == 1 && d.pad_release == 1 && d.gc_bg_changed == 1 && f.kbd_held == 0 && f.pad_held == 0, "bg modal open focused releases both");
        d = sim_sync(&f, 1, 0, 0);
        CHECK(d.pad_resume == 1 && d.gc_bg_changed == 1 && f.in.kbd_on == 1 && f.in.pad_on == 1 && f.gc_bg_prop == 1, "bg modal close focused resumes both");
    }

    printf("front input policy: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
