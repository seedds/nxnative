// Called from mtl_init_once before creating MetalFX scalers.
#if DM_MFXSWITCH
#include <MFXSwitchRuntime/MFXSwitchRuntime.h>

static void mfxswitch_load(void) {
    MFXSwitchInitialize();
}
#else
static inline void mfxswitch_load(void) {}
#endif
