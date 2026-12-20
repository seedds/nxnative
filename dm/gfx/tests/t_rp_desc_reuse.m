// DM_NVN_RP_DESC_REUSE unit test: verifies rp_pd_reset clears every descriptor field to match a fresh
// MTL4RenderPassDescriptor, releases ARC texture/buffer references on rp_end_at and !any early return,
// and verifies ad_pass_mask / ad_note_mask preserve ad_sync_ext and g_rp_wrote_buf.
#include "../nvn/nvn_mtl.m"
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static void assert_pd_equals_fresh(MTL4RenderPassDescriptor *pd, const char *ctx) {
    MTL4RenderPassDescriptor *ref = [MTL4RenderPassDescriptor new];
    for (int i = 0; i < 8; i++) {
        MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i];
        MTLRenderPassColorAttachmentDescriptor *r = ref.colorAttachments[i];
        CHECK(ctx, c.texture == r.texture && c.level == r.level && c.slice == r.slice && c.depthPlane == r.depthPlane);
        CHECK(ctx, c.resolveTexture == r.resolveTexture && c.resolveLevel == r.resolveLevel && c.resolveSlice == r.resolveSlice && c.resolveDepthPlane == r.resolveDepthPlane);
        CHECK(ctx, c.loadAction == r.loadAction && c.storeAction == r.storeAction);
        CHECK(ctx, c.clearColor.red == r.clearColor.red && c.clearColor.green == r.clearColor.green &&
                   c.clearColor.blue == r.clearColor.blue && c.clearColor.alpha == r.clearColor.alpha);
    }
    MTLRenderPassDepthAttachmentDescriptor *da = pd.depthAttachment, *dr = ref.depthAttachment;
    CHECK(ctx, da.texture == dr.texture && da.level == dr.level && da.slice == dr.slice && da.depthPlane == dr.depthPlane);
    CHECK(ctx, da.resolveTexture == dr.resolveTexture && da.resolveLevel == dr.resolveLevel && da.resolveSlice == dr.resolveSlice && da.resolveDepthPlane == dr.resolveDepthPlane);
    CHECK(ctx, da.loadAction == dr.loadAction && da.storeAction == dr.storeAction && da.clearDepth == dr.clearDepth);

    MTLRenderPassStencilAttachmentDescriptor *sa = pd.stencilAttachment, *sr = ref.stencilAttachment;
    CHECK(ctx, sa.texture == sr.texture && sa.level == sr.level && sa.slice == sr.slice && sa.depthPlane == sr.depthPlane);
    CHECK(ctx, sa.resolveTexture == sr.resolveTexture && sa.resolveLevel == sr.resolveLevel && sa.resolveSlice == sr.resolveSlice && sa.resolveDepthPlane == sr.resolveDepthPlane);
    CHECK(ctx, sa.loadAction == sr.loadAction && sa.storeAction == sr.storeAction && sa.clearStencil == sr.clearStencil);

    CHECK(ctx, pd.renderTargetWidth == ref.renderTargetWidth && pd.renderTargetHeight == ref.renderTargetHeight);
    CHECK(ctx, pd.renderTargetArrayLength == ref.renderTargetArrayLength && pd.defaultRasterSampleCount == ref.defaultRasterSampleCount);
    CHECK(ctx, pd.visibilityResultBuffer == ref.visibilityResultBuffer && pd.supportColorAttachmentMapping == ref.supportColorAttachmentMapping);
}

int main(void) { @autoreleasepool {
    mtl_init();
    if (!g_dev) { fprintf(stderr, "FAIL: no Metal device\n"); return 1; }

    MTLTextureDescriptor *ctd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:32 height:32 mipmapped:YES];
    ctd.textureType = MTLTextureType2DArray; ctd.arrayLength = 4;
    ctd.storageMode = MTLStorageModePrivate; ctd.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    id<MTLTexture> ctex = [g_dev newTextureWithDescriptor:ctd];
    id<MTLTexture> rtex = [g_dev newTextureWithDescriptor:ctd];

    MTLTextureDescriptor *dtd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatDepth32Float_Stencil8 width:32 height:32 mipmapped:YES];
    dtd.textureType = MTLTextureType2DArray; dtd.arrayLength = 4;
    dtd.storageMode = MTLStorageModePrivate; dtd.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    id<MTLTexture> dtex = [g_dev newTextureWithDescriptor:dtd];
    id<MTLBuffer> vbuf = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    res_add(ctex); res_add(rtex); res_add(dtex); res_add(vbuf);

    // 1. Dirty every slot and extra property on g_rp_pd, then verify rp_pd_reset matches fresh descriptor.
    g_rp_pd = [MTL4RenderPassDescriptor new];
    for (int i = 0; i < 8; i++) {
        MTLRenderPassColorAttachmentDescriptor *c = g_rp_pd.colorAttachments[i];
        c.texture = ctex; c.level = 1; c.slice = (NSUInteger)(i & 3); c.depthPlane = 0;
        c.resolveTexture = rtex; c.resolveLevel = 1; c.resolveSlice = 2; c.resolveDepthPlane = 0;
        c.loadAction = MTLLoadActionClear; c.storeAction = MTLStoreActionStore;
        c.clearColor = MTLClearColorMake(0.25 * i, 0.5, 0.75, 1.0);
    }
    g_rp_pd_cmask = 0xff;
    MTLRenderPassDepthAttachmentDescriptor *da = g_rp_pd.depthAttachment;
    da.texture = dtex; da.level = 1; da.slice = 2; da.depthPlane = 0;
    da.resolveTexture = dtex; da.resolveLevel = 1; da.resolveSlice = 1; da.resolveDepthPlane = 0;
    da.loadAction = MTLLoadActionClear; da.storeAction = MTLStoreActionStore; da.clearDepth = 0.25;
    g_rp_pd_d = 1;
    MTLRenderPassStencilAttachmentDescriptor *sa = g_rp_pd.stencilAttachment;
    sa.texture = dtex; sa.level = 1; sa.slice = 2; sa.depthPlane = 0;
    sa.resolveTexture = dtex; sa.resolveLevel = 1; sa.resolveSlice = 1; sa.resolveDepthPlane = 0;
    sa.loadAction = MTLLoadActionClear; sa.storeAction = MTLStoreActionStore; sa.clearStencil = 0x5a;
    g_rp_pd_s = 1;
    g_rp_pd.renderTargetWidth = 32; g_rp_pd.renderTargetHeight = 32;
    g_rp_pd.renderTargetArrayLength = 4; g_rp_pd.defaultRasterSampleCount = 1;
    g_rp_pd.visibilityResultBuffer = vbuf; g_rp_pd.supportColorAttachmentMapping = YES;
    g_rp_pd_extra = 1;

    rp_pd_reset();
    CHECK("rp_pd_reset clears all masks", g_rp_pd_cmask == 0 && g_rp_pd_d == 0 && g_rp_pd_s == 0 && g_rp_pd_extra == 0);
    assert_pd_equals_fresh(g_rp_pd, "rp_pd_reset equals fresh descriptor");

    // 2. Verify rp_end_at clears g_rp_pd (resident texture so Metal 4 GPU commit is valid)
    // and rp_pd_reset releases ARC strong references to transient textures immediately.
    mtl_sub_begin();
    g_rp_pd.colorAttachments[0].texture = ctex;
    g_rp_pd.colorAttachments[0].loadAction = MTLLoadActionClear;
    g_rp_pd.colorAttachments[0].storeAction = MTLStoreActionStore;
    g_rp_pd_cmask = 1u << 0;
    g_enc = enc_r_begin_pass_ex(g_rp_pd, 0, 1u << 0);
    CHECK("enc_r_begin_pass_ex opened encoder", g_enc != nil);
    rp_end();
    CHECK("rp_end_at cleared g_rp_pd and masks", g_rp_pd_cmask == 0 && g_rp_pd.colorAttachments[0].texture == nil && g_ad_pd == nil);
    mtl_sub_commit();
    mtl_finish();

    __weak id<MTLTexture> weak_tex = nil;
    @autoreleasepool {
        MTLTextureDescriptor *ttd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:16 height:16 mipmapped:NO];
        ttd.storageMode = MTLStorageModePrivate; ttd.usage = MTLTextureUsageRenderTarget;
        id<MTLTexture> tmp = [g_dev newTextureWithDescriptor:ttd];
        weak_tex = tmp;
        g_rp_pd.colorAttachments[0].texture = tmp;
        g_rp_pd_cmask = 1u << 0;
        rp_pd_reset();
    }
    CHECK("rp_pd_reset released ARC strong reference to transient texture", g_rp_pd_cmask == 0 && g_rp_pd.colorAttachments[0].texture == nil && weak_tex == nil);

    // 3. Verify ad_pass_mask preserves ad_sync_ext() and ad_note_mask preserves g_rp_wrote_buf = 1.
    ad_clear();
    g_rp_wrote_buf = 0;
    atomic_store_explicit(&g_ad_ext_dirty, 1, memory_order_release);
    MTL4RenderPassDescriptor *pd_ext = [MTL4RenderPassDescriptor new];
    CHECK("ad_pass_mask syncs g_ad_ext_dirty", ad_pass_mask(pd_ext, 0) == 1 && g_ad_all == 1);

    ad_clear();
    g_rp_wrote_buf = 0;
    id<MTLBuffer> b = [g_dev newBufferWithLength:64 * 256 options:MTLResourceStorageModeShared];
    MTLTextureDescriptor *btd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
    btd.storageMode = MTLStorageModeShared; btd.usage = MTLTextureUsageRenderTarget;
    id<MTLTexture> btex = [b newTextureWithDescriptor:btd offset:0 bytesPerRow:256];
    MTL4RenderPassDescriptor *pd_buf = [MTL4RenderPassDescriptor new];
    pd_buf.colorAttachments[2].texture = btex;
    pd_buf.colorAttachments[2].storeAction = MTLStoreActionStore;
    ad_note_mask(pd_buf, 1u << 2);
    CHECK("ad_note_mask sets g_ad_all and g_rp_wrote_buf on buffer-backed target", g_ad_all == 1 && g_rp_wrote_buf == 1);

    printf("t_rp_desc_reuse: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
