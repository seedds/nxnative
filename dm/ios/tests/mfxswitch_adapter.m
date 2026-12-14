// Exercise the iOS adapter against the SDK headers and a deterministic test
// encoder. This does not load an iOS archive into a Mac process.
#import <MetalFX/MetalFX.h>
#include <assert.h>
#include "nvn_obj.h"
#include "mfxswitch_live.h"
#define DM_MFX_IOS 1
#include "../Sources/MFXSwitch.m"

static int selected, invalidated, released, accept = 1;
static MFXSwitchFrameV1 last;
static uint32_t models = 2;
uint32_t count(void) { return models; }
const MFXSwitchUpscalerModel *modelAt(uint32_t i) {
    static const MFXSwitchUpscalerModel options[] = {{"a", "First"}, {"opaque", "Second"}};
    return &options[models == 1 ? 1 : i];
}
#ifdef DM_MFX_HAS_RECOMMENDATION
static int recommend;
static const MFXSwitchUpscalerModel *suggestion(void) {
    return recommend ? modelAt(1) : NULL;
}
#endif
int selectModel(const char *path, const char *key) {
    assert(strstr(path, "/dm/MFXSwitch") && !strcmp(key, "opaque"));
    return ++selected;
}
int encodeFrame(const MFXSwitchFrameV1 *v) {
    assert(v->structSize == sizeof *v && v->abiVersion == MFXSWITCH_ABI_V1);
    last = *v;
    return accept;
}
void releaseOwner(void *d, void *o) { assert(o == last.owner); released++; }
void invalidateOwner(void *d, void *o) { assert(o == last.owner); invalidated++; }

static MFXSwitchAPI table = {
    sizeof(MFXSwitchAPI), MFXSWITCH_ABI_V1, count, modelAt, selectModel, encodeFrame, invalidateOwner, releaseOwner
};
const MFXSwitchAPI *mfxswitch_get_api(uint32_t version) {
    assert(version == MFXSWITCH_ABI_V1);
    return &table;
}

@interface TestScaler : NSObject
@property NSUInteger inputContentWidth;
@property BOOL reset, masked;
@end
@implementation TestScaler
- (NSUInteger)inputContentHeight { return 540; }
- (NSUInteger)inputWidth { return 1024; }
- (NSUInteger)inputHeight { return 576; }
- (NSUInteger)outputWidth { return 1920; }
- (NSUInteger)outputHeight { return 1080; }
- (id)colorTexture { return self; }
- (NSUInteger)width { return 1280; }
- (NSUInteger)height { return 720; }
- (id)depthTexture { return nil; }
- (id)motionTexture { return self; }
- (id)outputTexture { return self; }
- (id)exposureTexture { return self; }
- (id)reactiveMaskTexture { return self.masked ? self : nil; }
- (float)jitterOffsetX { return -0.25f; }
- (float)jitterOffsetY { return 0.5f; }
- (float)motionVectorScaleX { return -960; }
- (float)motionVectorScaleY { return 540; }
- (float)preExposure { return 2; }
- (BOOL)isDepthReversed { return YES; }
- (BOOL)isReset { return self.reset; }
@end

int main(void) {
    @autoreleasepool {
        table.structSize = offsetof(MFXSwitchAPI, releaseOwner);
        assert(dm_mfx_choices().count == 1);
        table.structSize = sizeof table;
        table.encode = NULL;
        assert(dm_mfx_choices().count == 1);
        table.encode = encodeFrame;
        table.abiVersion++;
        assert(dm_mfx_choices().count == 1);
        table.abiVersion--;
        assert(!dm_mfx_recommendation());
#ifdef DM_MFX_HAS_RECOMMENDATION
        table.recommendedUpscalerModel = suggestion;
        assert(!dm_mfx_recommendation());
        recommend = 1;
        table.structSize = offsetof(MFXSwitchAPI, recommendedUpscalerModel);
        assert(!dm_mfx_recommendation());
        table.structSize = sizeof table;
        assert([dm_mfx_recommendation() isEqual:@DM_PROVIDER_ID "/opaque"] && !selected);
#endif
        MFXSwitchAPI complete = table;
        for (int missing = 0; missing < 4; ++missing) {
            table = complete;
            if (missing == 0) table.upscalerModelCount = NULL;
            if (missing == 1) table.upscalerModelAt = NULL;
            if (missing == 2) table.selectUpscalerModel = NULL;
            if (missing == 3) models = 0;
            assert(!dm_mfx_recommendation());
            NSArray *defaults = dm_mfx_choices();
            assert(defaults.count == 2 && [defaults[1][0] isEqual:@DM_PROVIDER_ID]);
            assert([defaults[1][1] isEqual:@"Custom Upscaler"]);
            setenv("DM_TEMPORAL_MODEL", DM_PROVIDER_ID "/opaque", 1); dm_mfx_start();
            assert(!dm_mfx_api());
            setenv("DM_TEMPORAL_MODEL", DM_PROVIDER_ID, 1); dm_mfx_start();
            assert(dm_mfx_api() == &table && !selected);
            configured = NULL;
        }
        table = complete;
        models = 1;
        NSArray *single = dm_mfx_choices();
        assert(single.count == 2 && [single[1][1] isEqual:@"Second"]);
        dm_mfx_start();
        assert(!dm_mfx_api());
        setenv("DM_TEMPORAL_MODEL", [single[1][0] UTF8String], 1); dm_mfx_start();
        assert(selected == 1 && dm_mfx_api());
        configured = NULL;
        selected = 0;
        models = 2;
        NSArray *options = dm_mfx_choices();
        assert(options.count == 3 && [options[2][1] isEqual:@"Second"]);
        setenv("DM_TEMPORAL_MODEL", "", 1); dm_mfx_start();
        setenv("DM_TEMPORAL_MODEL", "missing", 1); dm_mfx_start();
        assert(!selected && !dm_mfx_api());
        setenv("DM_TEMPORAL_MODEL", [options[2][0] UTF8String], 1); dm_mfx_start();
        dm_mfx_start();
        assert(selected == 1 && dm_mfx_api());

        TestScaler *sc = [TestScaler new];
        sc.inputContentWidth = 960;
        DmLiveOwner *owner = [DmLiveOwner new];
        p_dlss a = {0};
        a.base[DLSS_COLOR][0] = 4;
        a.base[DLSS_MOTION][1] = 2;
        a.base[DLSS_OUTPUT][0] = 8;
        a.base[DLSS_BIAS][0] = 3;
        a.base[DLSS_BIAS][1] = 5;
        BOOL (^encode)(void) = ^{ return live_encode(owner, (id)sc, (id)sc, &a, NO, sc.reactiveMaskTexture); };
        assert(encode() && last.reset);
        assert(last.inputWidth == 960 && last.outputHeight == 1080 && last.color.width == 1280);
        assert(last.maxInputWidth == 1024 && last.color.offsetX == 4 && last.output.offsetX == 8);
        assert(last.exposure && last.commandBuffer && last.depthReversed && last.preExposure == 2);
        assert(last.mvScaleX == -960 && last.jitterX == -0.25f && last.motion.offsetY == 2);
        assert(encode() && !last.reset);
        sc.reset = YES;
        assert(encode() && last.reset);
        sc.reset = NO;
        sc.inputContentWidth = 900;
        assert(encode() && last.reset);
        assert(!last.reactiveMask.texture && !last.reactiveMask.offsetX);
        assert(live_encode(owner, (id)sc, (id)sc, &a, YES, (id)sc));
        assert(last.reactiveMask.texture && !sc.reactiveMaskTexture && !last.output.offsetX);
        sc.masked = YES;
        assert(encode() && last.reactiveMask.texture == (__bridge void *)sc);
        assert(last.reactiveMask.width == 1280 && last.reactiveMask.height == 720);
        assert(last.reactiveMask.offsetX == 3 && last.reactiveMask.offsetY == 5);
        accept = 0;
        assert(!encode() && sc.reset && invalidated == 1);
        sc.reset = NO;
        assert(!encode() && !sc.reset && invalidated == 2 && sc.reactiveMaskTexture);
        accept = 1;
        assert(encode() && last.reset);
        assert(encode() && !last.reset);
        live_resume(owner);
        live_resume(owner);
        assert(invalidated == 3);
        assert(encode() && last.reset && invalidated == 3);
        assert(encode() && !last.reset);
    }
    assert(released == 1);
}
