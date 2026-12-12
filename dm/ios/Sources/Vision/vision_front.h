// visionOS front: the C interface the Swift app (EngineBridge.swift) calls. front_vision.m implements it for the game;
// dm/ios/tests/vision/Sources/VisionShellFront.m implements it with a stub picture for the simulator harness. The iOS target does not include this header.
#pragma once
#include <TargetConditionals.h>
#if !TARGET_OS_VISION
#error vision_front.h is only for the visionOS target
#endif
#import <UIKit/UIKit.h>
#include <stdint.h>
#include "curve_geom.h"

#ifdef __cplusplus
extern "C" {
#endif

int front_player_prepare(void);   // main.m: environment, log and preload, once, before any view
UIViewController *vision_root_controller(void);   // the launcher, then the game's Metal view; posts dm.vision.play when the guest starts

// The Play window's SwiftUI scenePhase: 0 resign, 1 background, 2 foreground, 3 active. scenePhase has no separate will-enter-foreground, so active sends 2 then 3.
void vision_focus(int ev);
// UIScene.session.persistentIdentifier of the Play window. Empty leaves audio anchoring automatic.
void vision_set_scene_id(const char *ident);
// Freeze the Metal drawable at the window's pixel size when the game starts, so a later window resize scales the picture and leaves the guest's resolution alone.
void vision_lock_drawable(void);
// Register the present-thread copy (vision_present_mirror, defined in Swift) while the curved screen shows.
void vision_mirror_set(int on);
// The flat picture keeps presenting (the mirror copies from it) but is not shown, and takes no touches. Alpha 0, not hidden.
void vision_picture_hidden(int hidden);
int vision_controller_connected(void);
// The locked drawable. 0 until it has a size. hdr is 1 when the layer is RGBA16Float.
int vision_frame_desc(int *w, int *h, int *hdr);
// Replace the whole touch set. n = 0 lifts every finger. ids are 0..15. Ignored while the controller prompt is up.
void vision_touch_replace(const uint32_t *ids, const float *x, const float *y, int n);
void vision_log(const char *line);
// The frame-rate counter (DM_SHOW_FPS): 1 when it is shown. fps gets the latest rate, -1 before the first second has been counted. front_vision.m posts
// dm.vision.fpsShown (userInfo on) when the setting changes and dm.vision.fps (userInfo fps) when the rate changes.
int vision_fps_state(int *fps);
// Park (1) or release (0) the guest clock and its sound for the Play button's pause (DM_CLOCK_VISION_UI). PlayerModel calls it once per transition.
void vision_pause(int on);
// The Settings window is open (1) or closed (0). It does not pause the game; it keeps the game in focus while the Play window behind it reports inactive. Once per transition.
void vision_settings_open(int on);

#ifdef __cplusplus
}
#endif
