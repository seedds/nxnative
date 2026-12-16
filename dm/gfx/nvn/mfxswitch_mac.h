// Called from mtl_init_once before creating MetalFX scalers.
#if DM_MFXSWITCH
#include <MFXSwitchRuntime.h>
#include <stdio.h>

static void mfxswitch_load(void) {
    MFXSwitchInitialize();
    fprintf(stderr, "MFXSwitch: %u provider models\n",
            MFXSwitchGetModelCountEx(MFXSwitchSourceProvider));
}
#else
static inline void mfxswitch_load(void) {}
#endif
