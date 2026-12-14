// MFXSwitch v1 adapter. One owner per cached scaler, retained by recorded
// blocks and retired behind the same GPU fence as the scaler. Only the
// encoding thread changes history, in actual command buffer order.
#include <mfxswitch.h>
extern const MFXSwitchAPI *dm_mfx_api(void);

@interface DmLiveOwner : NSObject {
@public
    id<MTLDevice> device;
    BOOL outputMV, autoExposure;
    NSUInteger width, height;
    BOOL live;
}
@end

@implementation DmLiveOwner
- (void)dealloc {
    dm_mfx_api()->releaseOwner((__bridge void *)device, (__bridge void *)self);
}
@end

static MFXSwitchSurface live_surface(id<MTLTexture> t, int x, int y) {
    if (!t) return (MFXSwitchSurface){0};
    return (MFXSwitchSurface){(__bridge void *)t, (uint32_t)t.width, (uint32_t)t.height, x, y};
}

// Run in command-buffer order. Earlier recorded blocks may still use the
// old history when replay encounters a gap. New or declined owners have none.
static void live_resume(DmLiveOwner *owner) {
    if (!owner->live) return;
    dm_mfx_api()->invalidateOwner((__bridge void *)owner->device, (__bridge void *)owner);
    owner->live = NO;
}

static BOOL live_encode(DmLiveOwner *owner, id<MTL4FXTemporalScaler> sc, id<MTL4CommandBuffer> cb,
                        const p_dlss *a, BOOL staged, id<MTLTexture> mask) {
    NSUInteger w = sc.inputContentWidth, h = sc.inputContentHeight;
    BOOL reset = sc.reset || w != owner->width || h != owner->height;
    owner->width = w;
    owner->height = h;
    MFXSwitchFrameV1 v = {
        .structSize = sizeof v, .abiVersion = MFXSWITCH_ABI_V1,
        .device = (__bridge void *)owner->device, .owner = (__bridge void *)owner,
        .commandBuffer = (__bridge void *)cb,
        .color = live_surface(sc.colorTexture, a->base[DLSS_COLOR][0], a->base[DLSS_COLOR][1]),
        .depth = live_surface(sc.depthTexture, a->base[DLSS_DEPTH][0], a->base[DLSS_DEPTH][1]),
        .motion = live_surface(sc.motionTexture, a->base[DLSS_MOTION][0], a->base[DLSS_MOTION][1]),
        .output = live_surface(sc.outputTexture, staged ? 0 : a->base[DLSS_OUTPUT][0], staged ? 0 : a->base[DLSS_OUTPUT][1]),
        .reactiveMask = live_surface(mask, a->base[DLSS_BIAS][0], a->base[DLSS_BIAS][1]),
        .exposure = (__bridge void *)sc.exposureTexture,
        .inputWidth = w, .inputHeight = h, .outputWidth = sc.outputWidth, .outputHeight = sc.outputHeight,
        .maxInputWidth = sc.inputWidth, .maxInputHeight = sc.inputHeight,
        .jitterX = sc.jitterOffsetX, .jitterY = sc.jitterOffsetY,
        .mvScaleX = sc.motionVectorScaleX, .mvScaleY = sc.motionVectorScaleY,
        .preExposure = sc.preExposure, .depthReversed = sc.depthReversed,
        .jitteredMV = 0, .outputResMV = owner->outputMV, .autoExposure = owner->autoExposure,
        .inputContentProperties = 1, .reset = reset || !owner->live,
    };
    const MFXSwitchAPI *api = dm_mfx_api();
    BOOL encoded = api->encode(&v) == 1;
    if (!encoded) {
        api->invalidateOwner(v.device, v.owner);
        sc.reset = reset || owner->live;
    }
    if (encoded != owner->live || reset)
        fprintf(stderr, "MFXSwitch: %s %lux%lu -> %ux%u reset=%d\n", encoded ? "live" : "MetalFX",
                (unsigned long)w, (unsigned long)h, v.outputWidth, v.outputHeight, encoded ? v.reset : sc.reset);
    owner->live = encoded;
    return encoded;
}
