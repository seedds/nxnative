// visionOS front, called from DmVisionApp.swift. The iOS target does not include this header.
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

int front_player_prepare(void);   // main.m: environment, log and preload, once
UIViewController *vision_root_controller(void);

// SwiftUI scenePhase: 0 resign, 1 background, 2 foreground, 3 active. scenePhase has no separate will-enter-foreground, so active sends 2 then 3.
void vision_focus(int ev);
// UIScene.session.persistentIdentifier of the glass window. Empty leaves audio anchoring automatic.
void vision_set_scene_id(const char *ident);
// Freeze the Metal drawable at the window's current pixel size. A second call does nothing, so a later shrink does not change the guest's resolution.
void vision_lock_drawable(void);
// Register the present-thread copy while the curved mesh is showing. The copy is vision_present_mirror, defined in Swift.
void vision_mirror_set(int on);
// The flat picture stays presented (the layer has to vend drawables) but is not shown. Alpha 0, not hidden: a hidden layer is not a drawable source this front relies on.
void vision_picture_hidden(int hidden);
int vision_controller_connected(void);
// The locked drawable. 0 until it has a size. hdr is 1 when the layer is RGBA16Float.
int vision_frame_desc(int *w, int *h, int *hdr);
// Replace the whole touch set. n = 0 lifts every finger. ids are 0..15. Ignored while the controller prompt is up.
void vision_touch_replace(const uint32_t *ids, const float *x, const float *y, int n);
void vision_log(const char *line);
// Pause the guest while Settings is over the picture. The clock parks, as it does for a Mac focus pause. Graphics keep the last frame, so the curved preview can still change.
void vision_settings_pause(int on);

#ifdef __cplusplus
}
#endif
