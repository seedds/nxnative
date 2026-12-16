// The runtime intercepts ordinary MetalFX calls. Configure it before dm_main.
#import <Foundation/Foundation.h>
#ifdef DM_MFX_IOS
#include <MFXSwitchRuntime/MFXSwitchRuntime.h>
#include "provider_id.h"

static void initialize_runtime(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{ MFXSwitchInitialize(); });
}

static NSString *choice(const MFXSwitchModel *model) {
    if (!model || !model->identifier || !*model->identifier || !model->name || !*model->name) return nil;
    NSString *key = [NSString stringWithUTF8String:model->identifier];
    return key ? [@DM_PROVIDER_ID @"/" stringByAppendingString:key] : nil;
}
#endif

NSArray<NSArray<NSString *> *> *dm_mfx_choices(void) {
    NSMutableArray *options = [NSMutableArray arrayWithObject:@[@"", @"System MetalFX"]];
#ifdef DM_MFX_IOS
    initialize_runtime();
    uint32_t count = MFXSwitchGetModelCount();
    for (uint32_t i = 0; i < count; ++i) {
        const MFXSwitchModel *model = MFXSwitchGetModel(i);
        NSString *key = choice(model);
        NSString *name = key ? [NSString stringWithUTF8String:model->name] : nil;
        if (name) [options addObject:@[key, name]];
    }
#endif
    return options;
}

void dm_mfx_start(void) {
#ifdef DM_MFX_IOS
    initialize_runtime();
    // An empty, stale or foreign selection must explicitly select system MetalFX.
    const char *selected = getenv("DM_TEMPORAL_MODEL");
    const char *identifier = MFXSWITCH_MODEL_SYSTEM;
    if (selected && *selected) {
        uint32_t count = MFXSwitchGetModelCount();
        for (uint32_t i = 0; i < count; ++i) {
            const MFXSwitchModel *model = MFXSwitchGetModel(i);
            if ([choice(model) isEqualToString:@(selected)]) {
                identifier = model->identifier;
                break;
            }
        }
    }
    if (!MFXSwitchSelectModel(identifier)) {
        identifier = MFXSWITCH_MODEL_SYSTEM;
        if (!MFXSwitchSelectModel(identifier)) {
            fprintf(stderr, "[RED] MFXSwitch: failed to select system MetalFX\n");
            return;
        }
    }
    fprintf(stderr, "MFXSwitch: %s selected %s\n", DM_PROVIDER_ID, identifier);
#endif
}
