#include <dlfcn.h>
#include <stdio.h>

void mfxswitch_load(void) {
    // The standalone provider installs MetalFX hooks on load. Keep it loaded for the process lifetime.
    const char *path = "/Library/Application Support/MFXSwitch/default/lib/libMFXSwitchProvider.dylib";
    if (!dlopen(path, RTLD_NOW | RTLD_LOCAL | RTLD_FIRST))
        fprintf(stderr, "MFXSwitch: %s\n", dlerror());
}
