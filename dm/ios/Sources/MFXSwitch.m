// The launcher can enumerate before Play. Only publish a configured provider
// to the renderer once the player has enabled it.
#import <Foundation/Foundation.h>
#ifdef DM_MFX_IOS
#include <mfxswitch.h>
#include "provider_id.h"

static const MFXSwitchAPI *configured;
const MFXSwitchAPI *dm_mfx_api(void) { return configured; }

static const MFXSwitchAPI *provider(void) {
    const MFXSwitchAPI *api = mfxswitch_get_api(MFXSWITCH_ABI_V1);
    if (!api || api->abiVersion != MFXSWITCH_ABI_V1 ||
        !MFXSWITCH_HAS(api, encode) ||
        !MFXSWITCH_HAS(api, invalidateOwner) || !MFXSWITCH_HAS(api, releaseOwner)) return NULL;
    return api;
}

static uint32_t model_count(const MFXSwitchAPI *api) {
    if (!MFXSWITCH_HAS(api, upscalerModelCount) || !MFXSWITCH_HAS(api, upscalerModelAt) ||
        !MFXSWITCH_HAS(api, selectUpscalerModel)) return 0;
    return api->upscalerModelCount();
}

static NSString *choice(const MFXSwitchUpscalerModel *model) {
    if (!model || !model->identifier || !*model->identifier || !model->name || !*model->name) return nil;
    NSString *key = [NSString stringWithUTF8String:model->identifier];
    return key ? [@DM_PROVIDER_ID @"/" stringByAppendingString:key] : nil;
}
#endif

NSArray<NSArray<NSString *> *> *dm_mfx_choices(void) {
    NSMutableArray *options = [NSMutableArray arrayWithObject:@[@"", @"System MetalFX"]];
#ifdef DM_MFX_IOS
    const MFXSwitchAPI *api = provider();
    uint32_t n = api ? model_count(api) : 0;
    // A bare provider ID enables its built-in default. Explicit models always
    // use provider/model, so a stale selection cannot activate the default.
    if (api && !n) [options addObject:@[@DM_PROVIDER_ID, @"Custom Upscaler"]];
    for (uint32_t i = 0; i < n; ++i) {
        const MFXSwitchUpscalerModel *model = api->upscalerModelAt(i);
        NSString *key = choice(model);
        NSString *name = key ? [NSString stringWithUTF8String:model->name] : nil;
        if (name) [options addObject:@[key, name]];
    }
#endif
    return options;
}

NSString *dm_mfx_recommendation(void) {
#ifdef DM_MFX_HAS_RECOMMENDATION
    const MFXSwitchAPI *api = provider();
    if (api && MFXSWITCH_HAS(api, recommendedUpscalerModel) && model_count(api))
        return choice(api->recommendedUpscalerModel());
#endif
    return nil;
}

void dm_mfx_start(void) {
#ifdef DM_MFX_IOS
    const char *selected = getenv("DM_TEMPORAL_MODEL");
    if (configured || !selected || !*selected) return;
    const MFXSwitchAPI *api = provider();
    if (!api) return;
    uint32_t n = model_count(api);
    if (!n && !strcmp(selected, DM_PROVIDER_ID)) {
        configured = api;
        fprintf(stderr, "MFXSwitch: %s using provider default\n", selected);
        return;
    }
    for (uint32_t i = 0; i < n; ++i) {
        const MFXSwitchUpscalerModel *model = api->upscalerModelAt(i);
        if (![choice(model) isEqualToString:@(selected)]) continue;
        NSString *root = [NSBundle.mainBundle.resourcePath stringByAppendingPathComponent:@"dm/MFXSwitch"];
        if (api->selectUpscalerModel(root.fileSystemRepresentation, model->identifier) == 1) configured = api;
        fprintf(stderr, "MFXSwitch: %s %s\n", selected, configured ? "configured" : "unavailable, using MetalFX");
        break;
    }
#endif
}
