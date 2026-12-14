// The C interface of a game framework, DmGame.framework (dm/ios/tools/build_framework.sh, scripts/build_ipa_from_nsp.py --platform ios-framework): one game with
// its own host and game view, for an iOS app that hosts the engine. The app dlopens the framework and looks these up with dlsym; one game runs per
// process, and the process ends with it. What the app sets before dm_game_start and what it gets back: docs/frontends.md, "A game framework on iOS".
#pragma once

#ifdef __cplusplus
extern "C" {
#endif

#define DM_GAME_API 1

typedef enum {
    DM_GAME_EVENT_FIRST_FRAME = 1,   // the game's first frame is on screen: the session is playable (DM_EVENTS has its frame line)
    DM_GAME_EVENT_GPU_LOST = 2,      // iOS stopped running the game's GPU work: the saves went out and local play was left; the app tells the player and calls dm_game_stop
} dm_game_event;

int dm_game_api(void);   // DM_GAME_API of this framework: an app refuses a framework of another

// Reads the launch environment (DM_ROOT and DM_ROMFS at least), fills in what the framework carries, and starts loading the game in the background.
// NULL when it started; otherwise why it cannot (DM_EVENTS has boot_failed) and nothing runs. Main thread, once per process
const char *dm_game_start(void);

// The game's view controller (a UIViewController *): make it the root of a window; the game starts when it appears. NULL before dm_game_start succeeded
void *dm_game_view_controller(void);

// Called on the main thread. Set before dm_game_start
void dm_game_set_event_handler(void (*handler)(dm_game_event event, void *ctx), void *ctx);
// The touch controls' menu button opens the app's menu (its own panel over the game) instead of one of the engine's. Main thread
void dm_game_set_menu_handler(void (*handler)(void *ctx), void *ctx);

// The window scene's lifecycle: 0 will resign active, 1 entered the background, 2 will enter the foreground, 3 became active (the game pauses and resumes as on a Switch)
void dm_game_focus(int event);

// 1: a panel of the app over the game takes the controllers and touches; the game keeps running and keeps its focus. 0: they go back to the game
void dm_game_hold_input(int hold);

// Ends the game as a quit does: the saves go out, graphics drain, the pipeline archive is written, DM_EVENTS gets its end line, and the process exits with 0.
// Never returns. Any thread
void dm_game_stop(void);

// The settings a running game takes at once, the touch controls among them (DM_TOUCH_*), and a clean screenshot, for the app's menu, are dm_setting_live
// and front_screenshot_take of DmGameMenu.h, exported by the framework as well, and so are the virtual amiibo reader's dm_amiibo_scan, dm_amiibo_remove and
// dm_amiibo_name (dm/host/dm.h).

#ifdef __cplusplus
}
#endif
