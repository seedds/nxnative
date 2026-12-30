// MCSM's velocity buffer changes serial every frame. Identify both producers
// by the translated shader, not by an allocation or the post-process strength.
static id<MTLTexture> mc_velocity;
static id<MTLFunction> mc_vfn[2];
static int mc_vplan, mc_vloaded;
static uint64_t mc_vframe, mc_vtarget, mc_vdraws[2];
static int mc_vkey(const char *key) {
    if (!key) return 0;
    return !strcmp(key,"77cfb6906929b4c8_b") ? 1 : !strcmp(key,"b991e72f5ed02399_b") ? 2 : 0;
}
static int mc_vprepare(void);
static int mc_vattach(MTL4RenderPassDescriptor *pd) {
    if (!mc_vplan || !R.rt.color[0] || g_pass.cfmt[1] || g_pass.cfmt[0]!=MTLPixelFormatRGBA8Unorm ||
        g_pass.samples!=1 || pd.renderTargetArrayLength>1 || pd.colorAttachments[0].texture.width!=1280 ||
        pd.colorAttachments[0].texture.height!=720 || !mc_vprepare()) return 0;
    uint64_t frame=atomic_load(&g_cur_frame), target=R.rt.color[0]->serial;
    int fresh = frame!=mc_vframe || target!=mc_vtarget || pd.colorAttachments[0].loadAction==MTLLoadActionClear;
    MTLRenderPassColorAttachmentDescriptor *v=pd.colorAttachments[1];
    v.texture=mc_velocity;
    v.loadAction=fresh ? MTLLoadActionClear : MTLLoadActionLoad;
    v.storeAction=MTLStoreActionStore;
    // An uncovered pixel must not look like a valid stationary surface.
    v.clearColor=MTLClearColorMake(65504,65504,0,0);
    g_pass.cfmt[1]=MTLPixelFormatRG16Float;
    mc_vframe=frame; mc_vtarget=target;
    return 1;
}
