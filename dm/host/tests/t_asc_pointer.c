// Standalone policy checks. Does not start AppKit, attach a controller or run the game.
#include "../asc_pointer.h"
#include <assert.h>
#include <stdio.h>

int main(void) {
    asc_layout m = {0};
    char config[1024] = "100,0,1";
    for (int i = 0; i < ASC_COUNT; ++i) {
        int fn = -1;
        if (i == 13) fn = IM_LUP;
        if (i == ASC_PRIMARY) fn = 1;
        if (i == ASC_SECONDARY) fn = 7;
        if (i == ASC_MIDDLE) fn = 8;
        if (i == ASC_NEXT) fn = 14;
        if (i == ASC_PREV) fn = 12;
        size_t n = strlen(config);
        snprintf(config+n, sizeof config-n, ",%d", fn);
    }
    assert(asc_layout_read(&m, config));
    assert(m.keys.fn[13] == IM_LUP && m.keys.fn[12] == -1);
    assert(m.sensitivity == 100 && !m.flip_x && m.flip_y);
    assert(!asc_layout_read(&m, NULL) && !asc_layout_read(&m, "100,1,0"));
    assert(!asc_layout_read(&m, "100,0,1,27"));
    assert(!asc_layout_read(&m, "401,0,1"));
    assert(asc_mouse_mask(&m, 7) == (DM_BTN_B | DM_BTN_R | DM_BTN_ZL));
    assert(asc_mouse_mask(&m, 8) == DM_BTN_RIGHT);
    assert(asc_mouse_mask(&m, 16) == DM_BTN_LEFT);
    m.mouse[1] = 1;
    assert(asc_mouse_mask(&m, 3) == DM_BTN_B && asc_mouse_mask(&m, 2) == DM_BTN_B);
    assert(asc_camera_axis(0, 100, 0) == 0);
    assert(asc_camera_axis(1, 100, 0) == -asc_camera_axis(1, 100, 1));
    assert(asc_camera_axis(-1000, 100, 1) == DM_STICK_MAX);
    assert(asc_camera_axis(2, 200, 0) > asc_camera_axis(2, 100, 0));
    asc_pad_watch pad = {0};
    assert(!asc_pad_intent(&pad, 0, 1800, -1000, 2000, 0));
    assert(asc_pad_intent(&pad, DM_BTN_A, 0, 0, 0, 0));
    assert(!asc_pad_intent(&pad, DM_BTN_A, 0, 0, 0, 0));
    assert(!asc_pad_intent(&pad, 0, 0, 0, 0, 0));
    assert(asc_pad_intent(&pad, 0, 0, 0, 15000, 0));
    assert(!asc_pad_intent(&pad, 0, 0, 0, 8500, 0));
    assert(!asc_pad_intent(&pad, 0, 0, 0, 16000, 0));
    assert(!asc_pad_intent(&pad, 0, 0, 0, 0, 0));
    assert(asc_pad_intent(&pad, 0, -20000, 0, 0, 0));
    assert(asc_pad_intent(&pad, 0, -20000, 0, 8500, 8500));
    assert(!asc_pad_intent(&pad, 0, -20000, 0, 8500, 8500));
    assert(asc_pad_intent(&pad, DM_BTN_A, -20000, 0, 8500, 8500));
    assert(!asc_pad_intent(&pad, DM_BTN_A, -20000, 0, 8500, 8500));
    assert(asc_motion_weight(0) == 1 && asc_motion_weight(.029) == 1);
    assert(fabs(asc_motion_weight(.040) - .5) < .001);
    assert(asc_motion_weight(.050) == 0 && asc_motion_weight(10) == 0);
    assert(asc_camera_axis(NAN, 90, 0) == 0 && asc_camera_axis(INFINITY, 90, 1) == 0);
    key_state keys = {0};
    assert(key_state_event(&keys, &m.keys, 13, 1, 0));
    uint32_t combined = keys.held | asc_mouse_mask(&m, 1);
    assert(key_state_buttons(combined) == DM_BTN_B);
    int32_t lx,ly,rx,ry;
    key_state_sticks(combined, &lx, &ly, &rx, &ry);
    assert(!lx && ly == DM_STICK_MAX && !rx && !ry);
    key_state_clear(&keys);
    assert(!keys.held && !asc_mouse_mask(&m, 0));
    asc_source owner = ASC_UNCLAIMED;
    assert(asc_route_pad(&owner, 0) && owner == ASC_UNCLAIMED);
    assert(asc_route_pad(&owner, 1) && owner == ASC_GAMEPAD);
    owner = ASC_DESKTOP;
    assert(!asc_route_pad(&owner, 0) && owner == ASC_DESKTOP);
    assert(asc_route_pad(&owner, 1) && owner == ASC_GAMEPAD);
    assert(asc_route_pad(&owner, 0) && owner == ASC_GAMEPAD);
    key_map_default(&m.keys);
    assert(asc_shift_camera(&m.keys, 1));
    m.keys.fn[56] = 8;
    assert(!asc_shift_camera(&m.keys, 1));
    assert(key_state_event(&keys, &m.keys, 56, 1, 1));
    assert(key_state_event(&keys, &m.keys, 123, 1, asc_shift_camera(&m.keys, 1)));
    assert(key_state_buttons(keys.held) == (DM_BTN_LEFT | DM_BTN_ZL));
    puts("Desktop input policy checks passed");
}
