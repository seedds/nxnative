// AppKit presentation flags for the Mac window. Keep front_mac_present.h usable by the Metal backend without AppKit.
#pragma once
#import <AppKit/NSApplication.h>

static inline NSApplicationPresentationOptions front_mac_fullscreen_options(NSApplicationPresentationOptions proposed, int immersive) {
    if (!immersive) return proposed;
    // HideMenuBar requires HideDock. Clear the incompatible auto-hide flags and keep AppKit's other options.
    proposed &= ~(NSApplicationPresentationAutoHideMenuBar | NSApplicationPresentationAutoHideDock | NSApplicationPresentationAutoHideToolbar);
    return proposed | NSApplicationPresentationHideMenuBar | NSApplicationPresentationHideDock;
}
