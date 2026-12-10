// Apple TV: included before every source of the tvOS target (project_tv.yml OTHER_CFLAGS -include). The shared iPhone front end names the interface-orientation types, which
// the tvOS SDK marks unavailable; a TV has one orientation, so here they are plain numbers and the code that asks for a rotation does nothing.
#pragma once
#if defined(__OBJC__) && TARGET_OS_TV
#import <UIKit/UIKit.h>
#define UIInterfaceOrientationMask NSUInteger
#define UIInterfaceOrientationMaskPortrait (1u << 1)
#define UIInterfaceOrientationMaskPortraitUpsideDown (1u << 2)
#define UIInterfaceOrientationMaskLandscapeRight (1u << 3)
#define UIInterfaceOrientationMaskLandscapeLeft (1u << 4)
#define UIInterfaceOrientationMaskLandscape (UIInterfaceOrientationMaskLandscapeLeft | UIInterfaceOrientationMaskLandscapeRight)
#define UIInterfaceOrientationMaskAll (UIInterfaceOrientationMaskPortrait | UIInterfaceOrientationMaskPortraitUpsideDown | UIInterfaceOrientationMaskLandscape)
#define UIInterfaceOrientationMaskAllButUpsideDown (UIInterfaceOrientationMaskPortrait | UIInterfaceOrientationMaskLandscape)
#endif
