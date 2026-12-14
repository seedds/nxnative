// The in-game menu: GameMenu.swift builds it, and the gamepad's menu button opens it (DmGamepad.m). It holds the controller layout and the launcher
// settings the running game takes at once (front_ios.m dm_setting_live); the other settings stay on the settings screen before the game starts.
#pragma once
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif
void *dm_game_menu(void);   // GameMenu.swift: a retained UIMenu, rebuilt each time it opens; NULL in a game framework (dm/ios/framework), whose app draws the menu
void front_menu_open(void);   // a game framework: the menu button opens the app's menu (dm_game_set_menu_handler)
void front_screenshot_take(void);   // front_ios.m: clean async screenshot of the next presented frame → Photos (fallback: DM_ALBUM_DIR / Documents/album)
bool dm_pad_tap(void);   // DmGamepad.m: Tap mode (no controls, every touch to the game)
bool dm_pad_tap_offered(void);   // Tap only in handheld mode
void dm_pad_tap_set(bool on);   // releases every touch first, and is saved for the next start
bool dm_pad_custom_offered(void);   // touch controls are active (not in Tap, no controller connected, not hidden by keyboard use)
bool dm_pad_swap_face(void);   // A/B and X/Y swapped on the touch diamond
void dm_pad_swap_face_set(bool on);
bool dm_pad_control_shown(int control);   // 0 = left stick, 1 = D-pad, 2 = right stick, 3 = L3 / R3
void dm_pad_control_set(int control, bool on);
int dm_pad_scale(void);   // 80, 100 or 120 (percent)
void dm_pad_scale_set(int pct);
int dm_pad_opacity(void);   // 25, 50, 75 or 100 (percent)
void dm_pad_opacity_set(int pct);
int dm_pad_setting(const char *env, const char *value);   // a DM_TOUCH_* launcher setting, as dm_setting_live takes it: -1 not one, 0 not live now (docked, Tap, a controller), 1 live (and applied when value is set)
bool dm_pad_custom_changed(void);   // any touch customization differs from default
void dm_pad_custom_reset(void);   // restores all touch customizations to defaults
void dm_gamepad_touch_feedback(bool on);   // DM_TOUCH_HAPTICS
bool dm_setting_live(const char *env, const char *value);   // front_ios.m: value NULL asks whether the running game takes env at once; otherwise applies it
#ifdef __cplusplus
}
#endif
