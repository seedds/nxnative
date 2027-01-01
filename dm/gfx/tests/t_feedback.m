// Feedback snapshots and their per-draw argument substitution include separate texture slots and read-only fragment images; a snapshot is reused until the game's next barrier,
// and a draw that only samples an attachment nothing in its pass has written reads it directly. With the directory test_dmsh_fetch.py --fixture writes (folded readable-tile library, entry main0_f), a draw that samples the
// attachment at its own pixel through a projective sample reads it from the tile (fb_tile_plan): a snapshot while its pipeline builds, then none after a barrier, the pass stays
// open, and the GPU reads what an earlier draw of the pass wrote; not with a viewport smaller than the target. The same for a sample at the draw's pixel position times a uniform
// 1 / the target's size, set by an inline update (Splatoon Raiders' ink stamps), on an RG8 attachment sampled through (red, green, zero, one): the tile read fills the missing
// channels as a sample does.
#include "../nvn/nvn_mtl.m"
// This white-box test mutates S.tex/S.img/rf.b/R.rt directly without state_op or OP_SET_RT;
// bump g_fbc_gen around fb_prepare here (t_scan_cache.m covers the live cache and invalidations).
#define fb_prepare(pr) (fbc_gen_bump(), fb_prepare(pr))
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static id<MTLTexture> target_format(tex_t *t, uint64_t serial, int format, int levels) {
    *t = (tex_t){.magic=MAGIC('T','E','X',0), .serial=serial};
    t->d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=format,
        .width=4, .height=4, .depth=1, .levels=levels, .samples=1, .flags=format == NVN_FORMAT_R32UI ? NVN_TEXTURE_FLAGS_IMAGE : 0};
    MTLTextureDescriptor *d = tex_desc(t, 0); d.storageMode = MTLStorageModeShared;
    if (format == NVN_FORMAT_R32UI) d.usage |= MTLTextureUsagePixelFormatView;
    id<MTLTexture> texture = [g_dev newTextureWithDescriptor:d];
    CHECK(texture != nil, "render target created");
    res_add(texture); mtl_tex_init(t); serial_put(serial, texture);
    return texture;
}
static id<MTLTexture> target(tex_t *t, uint64_t serial) {
    return target_format(t, serial, NVN_FORMAT_RGBA8, 1);
}
static void exec_barrier(int32_t bits);
static void tex_bar(void) { g_fb_bar++; g_fb_tex_bar++; }
static void clear(MTLClearColor color) {
    R.clear_c[0] = 1; R.cc[0] = color;
    CHECK(rp_begin() != nil, "production render pass opens");
}
static void sample(NvShader *fs, id<MTLRenderPipelineState> pipeline) {
    clear(MTLClearColorMake(0, 0, 0, 1));
    enc_r_pso(g_enc, pipeline);
    enc_r_viewport(g_enc, (MTLViewport){0, 0, 4, 4, 0, 1});
    CHECK(encode_args((id<MTLCommandEncoder>)g_enc, fs, 1, 0), "production fragment arguments encoded");
    enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3);
    rp_end();
}
static void readback(id<MTLTexture> t, id<MTLBuffer> b, unsigned offset) {
    enc_b_copy_texture_buffer(blit(), t, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), b, offset, 256, 1024);
}
static void pixels(id<MTLBuffer> b, unsigned offset, const uint8_t want[4], const char *label) {
    int valid = 1;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++)
        valid &= !memcmp((const uint8_t *)b.contents + offset + y * 256 + x * 4, want, 4);
    CHECK(valid, label);
}
static uint32_t *g_ubo_words;   // a pool page: the uniform buffer that holds the handle of the TEXU case
// slot: a texture or image slot, or for a TEXU binding the uniform-buffer slot whose word 0 holds the handle (encode_args and fb_prepare read it through ubo_bind_handle)
static void slot_case(NvProg *pr, id<MTLRenderPipelineState> pipeline, int slot, int index) {
    int before = failed, tid = 600 + index;
    NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = slot;
    int image = fs->rf.b[0].kind == NVN_RB_IMG, texu = fs->rf.b[0].kind == NVN_RB_TEXU;
    tex_t source, output;
    id<MTLTexture> original = target_format(&source, 99700 + index * 2, image ? NVN_FORMAT_R32UI : NVN_FORMAT_RGBA8, 1);
    id<MTLTexture> destination = target(&output, 99701 + index * 2);
    mtl_reg_tex(tid, &source, NULL);
    id<MTLBuffer> result = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared]; res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source;
    if (image) S.img[1][slot] = tid;
    else if (texu) { g_ubo_words[0] = (uint32_t)tid; S.ubo[1][slot] = (p_bind_buf){.addr=(uint64_t)(uintptr_t)g_ubo_words, .size=16}; }
    else S.tex[1][slot] = tid;
    clear(MTLClearColorMake(image ? 17 : 1, 0, 0, 1));
    if (image) {
        fs->rf.b[0].rw = 1; fb_prepare(pr);
        CHECK(!g_fb_n && g_enc, "writes stay on the original attachment");
        fs->rf.b[0].rw = 0; fs->rf.b[0].atom = 1; fb_prepare(pr);
        CHECK(!g_fb_n && g_enc, "atomics stay on the original attachment");
        fs->rf.b[0].atom = 0;
    }
    fb_prepare(pr);
    CHECK(!g_enc, "snapshot closes the preceding render pass");
    CHECK(g_fb_n == 1, "feedback attachment receives a snapshot");
    CHECK(g_fb_n == 1 && g_fb_src[0] == original && g_fb_use[0] != original,
          "snapshot substitutes a distinct texture for the registered source");
    if (image) {
        uint64_t ic = g_fb_count;
        CHECK(rp_begin() != nil, "image pass reopens after snapshot");
        exec_barrier(NVN_BARRIER_INVALIDATE_SHADER_BIT);
        fb_prepare(pr);
        CHECK(!g_enc && g_fb_n == 1 && g_fb_count == ic + 1, "a shader-cache barrier (0x20) invalidates a read-only image snapshot");
    }
    rp_end();
    // Overwrite the attachment after the snapshot, then render the sampled value
    // into a distinct target. This makes a missing snapshot fail deterministically
    // even on GPUs that happen to tolerate sampling an attached render target.
    clear(MTLClearColorMake(image ? 29 : 0, 1, 0, 1)); rp_end();
    R.rt.color[0] = &output;
    sample(fs, pipeline);
    uint64_t bound = *(uint64_t *)((uint8_t *)fs->ab_buf.contents + fs->ab_off);
    CHECK(g_fb_n == 1 && bound == g_fb_rid[0] && bound != original.gpuResourceID._impl,
          "production argument buffer contains the snapshot resource ID");
    readback(destination, result, 0);
    if (image) {
        // A different slot can write the same resource: a snapshot already available for a reader must never redirect a writer.
        fs->rf.b[0].rw = 1; args_dirty_all();
        sample(fs, pipeline);
        bound = *(uint64_t *)((uint8_t *)fs->ab_buf.contents + fs->ab_off);
        CHECK(bound == original.gpuResourceID._impl, "a writable image bypasses an available snapshot");
        fs->rf.b[0].rw = 0; args_dirty_all();
    }
    // With a different attachment the following draw restores the original binding.
    fb_prepare(pr);
    CHECK(g_fb_n == 0, "following draw needs no snapshot");
    sample(fs, pipeline);
    bound = *(uint64_t *)((uint8_t *)fs->ab_buf.contents + fs->ab_off);
    CHECK(bound == original.gpuResourceID._impl, "following draw restores the original resource ID");
    readback(destination, result, 1024);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "GPU submission completed");
    CHECK(!mtl_last_commit_error(), "GPU submission has no error");
    pixels(result, 0, (const uint8_t[]){255, 0, 0, 255}, "first draw reads the red pre-overwrite snapshot");
    pixels(result, 1024, (const uint8_t[]){0, 255, 0, 255}, "following draw reads the green original attachment");
    printf("feedback %s %d: %s\n", texu ? "handle in uniform slot" : "slot", slot, before == failed ? "PASS" : "FAIL");
    mtl_tex_release(&source); mtl_tex_release(&output);
}
// A registered image view names its own level. A shader that needs a different pixel class keeps its normal image binding.
static void image_view_case(NvProg *pr) {
    const int tid = 661;
    tex_t source;
    id<MTLTexture> original = target_format(&source, 99796, NVN_FORMAT_R32UI, 2);
    view_t level1 = {.set_levels=1, .base_level=1, .nlevels=1};
    mtl_reg_image(tid, &source, &level1);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    nvn_rbind *b = &pr->sh[1]->rf.b[0];
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source; S.img[1][b->reg] = tid;
    clear(MTLClearColorMake(11, 0, 0, 1));
    fb_prepare(pr);
    CHECK(g_fb_n == 0 && g_enc, "a level-1 image does not snapshot a level-0 attachment");
    rp_end();
    R.rt.has_cview[0] = 1; R.rt.cview[0] = level1;
    clear(MTLClearColorMake(17, 0, 0, 1));
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_src[0].parentTexture == original &&
          g_fb_src[0].parentRelativeLevel == 1 && g_fb_use[0].width == 2,
          "a level-1 image snapshots its level-1 attachment");
    rp_end();
    b->dpf = NVN_DPF_SINT;
    clear(MTLClearColorMake(29, 0, 0, 1));
    os_unfair_lock_lock(&g_rmu);
    int real; uint64_t rid; id<MTLTexture> signed_view = img_binding(tid, b, &rid, &real);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(real && signed_view.pixelFormat == MTLPixelFormatR32Sint, "the image binding can reinterpret R32Uint as SINT");
    fb_prepare(pr);
    CHECK(g_fb_n == 0 && g_enc, "a SINT-class read of the R32Uint attachment keeps its reinterpreted image binding");
    rp_end(); b->dpf = NVN_DPF_UINT;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "image view submission completed without error");
    CHECK(serial_get(source.serial) == original, "the serial table still holds the image target");
    mtl_tex_release(&source);
    CHECK(serial_get(source.serial) == nil, "releasing the image target removes its serial entry");
}
// Mip-chain passes: a draw rendering one level of a texture whose view it samples reads by the levels its sampler's clamp lets it fetch (fb_reach). A clamp to one level other than the
// attachment's reads that level alone, on either side (an upsample: level n from n + 1); a clamp from below the attachment's, or no mip filter, reads the levels below (a downsample);
// a clamp starting at the attachment's level (a pin there, a range or a fractional LOD from there up) and the view's base level rendered with no level pinned read a snapshot of the
// whole view; a range wholly above the attachment's reads the view as it is
static void mip_chain_case(NvProg *pr) {
    const int tid = 671, sid = 672; NvShader *fs = pr->sh[1]; nvn_rbind keep[2] = {fs->rf.b[0], fs->rf.b[1]}; int keep_nb = fs->rf.nb;
    fs->rf.nb = 2; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2D}; fs->rf.b[1] = (nvn_rbind){.kind=NVN_RB_SAMPT, .reg=0, .aid=1};
    tex_t chain; id<MTLTexture> original = target_format(&chain, 99800, NVN_FORMAT_RGBA8, 3);   // 4x4, 2x2, 1x1
    mtl_reg_tex(tid, &chain, NULL);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &chain; R.rt.has_cview[0] = 1; S.tex[1][0] = tid | (uint64_t)sid << 20;
    enum { NONE, VIEW, SNAP };
    struct { int level; float lod_min, lod_max; int minf, want, want_level, want_levels; const char *label; } c[] = {
        {1, 2, 2, 5, VIEW, 2, 1, "an upsample's sampler pins the level above: that level alone"},
        {1, 0, 0, 5, VIEW, 0, 1, "a sampler pinning the level below: that level alone"},
        {1, -1000, 1000, 5, VIEW, 0, 1, "a sampler that clamps nothing: the levels below"},
        {1, 2, 2, 1, VIEW, 0, 1, "no mip filter: the levels below"},
        {0, 1, 1, 5, VIEW, 1, 1, "rendering the base level, the sampler pins level 1: that level alone"},
        {0, 1, 2, 5, NONE, 0, 0, "rendering the base level, a range above it: the view as it is"},
        {0, -1000, 1000, 5, SNAP, 0, 3, "rendering the base level, a clamp from it up: a snapshot of the view"},
        {1, 1, 1, 5, SNAP, 0, 3, "a sampler pinning the attachment's level: a snapshot of the view"},
        {1, 1, 2, 5, SNAP, 0, 3, "a range from the attachment's level up: a snapshot of the view"},
        {1, 1.5f, 1.5f, 3, SNAP, 0, 3, "a fractional pin above the attachment's level: a snapshot of the view"},
    };
    for (unsigned i = 0; i < sizeof c / sizeof *c; i++) {
        samp_par sp = {.minf = (uint8_t)c[i].minf, .magf = 1, .ws = 2, .wt = 2, .wr = 2, .lod_min = c[i].lod_min, .lod_max = c[i].lod_max, .aniso = 1}; mtl_reg_samp(sid, &sp);
        R.rt.cview[0] = (view_t){.set_levels=1, .base_level=c[i].level, .nlevels=1};
        clear(MTLClearColorMake(0, 0, 0, 1)); fb_prepare(pr);
        id<MTLTexture> use = g_fb_n ? g_fb_use[0] : nil;
        printf("%s: %d views, level %lu+%lu\n", c[i].label, g_fb_n, (unsigned long)use.parentRelativeLevel, (unsigned long)use.mipmapLevelCount);
        int ok = c[i].want == NONE ? g_fb_n == 0
               : c[i].want == VIEW ? g_fb_n == 1 && use.parentTexture == original && (int)use.parentRelativeLevel == c[i].want_level && (int)use.mipmapLevelCount == c[i].want_levels
               : g_fb_n == 1 && use != original && use.parentTexture != original && (int)use.mipmapLevelCount == c[i].want_levels && use.width == 4;
        CHECK(ok, c[i].label);
        rp_end(); tex_bar();
    }
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "mip-chain submission completed without error");
    fs->rf.nb = keep_nb; fs->rf.b[0] = keep[0]; fs->rf.b[1] = keep[1];
    mtl_tex_release(&chain);
}
// The same clamps read by a draw, with the attachment's level overwritten after its snapshot: each reads the levels its clamp names as they were before this pass
// (red, green, blue for levels 0, 1, 2); the clamps that need no snapshot take none
static void mip_pixels_case(id<MTLLibrary> lib) {
    const int tid = 673, sid = 674;
    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs;
    fs->stage = 1; strcpy(fs->key, "1122334455667788"); fs->fn = [lib newFunctionWithName:@"fmp"];
    fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len = fs->ae.encodedLength;
    fs->rf.nb = 2; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2D}; fs->rf.b[1] = (nvn_rbind){.kind=NVN_RB_SAMPT, .reg=0, .aid=1};
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [lib newFunctionWithName:@"v"]; pd.fragmentFunction = fs->fn; pd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    NSError *error = nil; id<MTLRenderPipelineState> pipeline = [g_dev newRenderPipelineStateWithDescriptor:pd error:&error];
    CHECK(pipeline != nil, "mip-chain sampling pipeline compiles"); if (!pipeline) return;
    tex_t chain, output; id<MTLTexture> original = target_format(&chain, 99802, NVN_FORMAT_RGBA8, 3); id<MTLTexture> destination = target(&output, 99803);
    id<MTLBuffer> result = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared]; res_add(result);
    mtl_reg_tex(tid, &chain, NULL);
    static const uint8_t colors[3][4] = {{255, 0, 0, 255}, {0, 255, 0, 255}, {0, 0, 255, 255}};
    struct { int level; float lo, hi; int direct; uint8_t want[4]; const char *label; } c[] = {   // the shader asks for LOD 2; the clamp decides
        {1, 2, 2, 1, {0, 0, 255, 255}, "a pin above the attachment reads that level, no snapshot"},
        {1, 0, 0, 1, {255, 0, 0, 255}, "a pin below the attachment reads that level, no snapshot"},
        {0, 1, 1, 1, {0, 255, 0, 255}, "a pin above the base attachment reads that level, no snapshot"},
        {0, 1, 2, 1, {0, 0, 255, 255}, "a range above the attachment reads the view as it is, no snapshot"},
        {1, 1, 1, 0, {0, 255, 0, 255}, "a pin at the attachment reads its level as it was before the pass"},
        {1, 1, 2, 0, {0, 0, 255, 255}, "a range from the attachment up reads the level the shader asks for"},
        {1, 1.5f, 1.5f, 0, {0, 128, 128, 255}, "a fractional pin blends the attachment's level as it was and the one above"},
    };
    for (unsigned i = 0; i < sizeof c / sizeof *c; i++) {
        for (int m = 0; m < 3; m++) { uint8_t data[4 * 4 * 4]; int width = 4 >> m;
            for (int q = 0; q < width * width; q++) memcpy(data + q * 4, colors[m], 4);
            [original replaceRegion:MTLRegionMake2D(0, 0, width, width) mipmapLevel:m withBytes:data bytesPerRow:width * 4]; }
        samp_par sp = {.minf = 5, .magf = 1, .ws = 2, .wt = 2, .wr = 2, .lod_min = c[i].lo, .lod_max = c[i].hi, .aniso = 1}; mtl_reg_samp(sid, &sp);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); tex_bar();
        R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &chain; R.rt.has_cview[0] = 1; R.rt.cview[0] = (view_t){.set_levels=1, .base_level=c[i].level, .nlevels=1};
        S.tex[1][0] = tid | (uint64_t)sid << 20;
        const uint8_t *k = colors[c[i].level]; clear(MTLClearColorMake(k[0] / 255., k[1] / 255., k[2] / 255., 1));
        uint64_t copies = g_fb_count;
        fb_prepare(pr); rp_end();
        clear(MTLClearColorMake(1, 0, 1, 1)); rp_end();   // the pass's write to the attachment's level after the snapshot
        R.rt.color[0] = &output; R.rt.has_cview[0] = 0;
        sample(fs, pipeline); readback(destination, result, 0);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "mip-chain sampling submission completed without error");
        int valid = 1;
        for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) for (int q = 0; q < 4; q++) valid &= abs((int)((const uint8_t *)result.contents)[y * 256 + x * 4 + q] - c[i].want[q]) <= 1;
        CHECK(valid, c[i].label);
        CHECK(c[i].direct ? g_fb_count == copies : g_fb_count == copies + 1, c[i].direct ? "no snapshot" : "one snapshot");
        printf("feedback mip clamp %g..%g at level %d: %s\n", c[i].lo, c[i].hi, c[i].level, valid ? "PASS" : "FAIL");
    }
    S.tex[1][0] = 0; mtl_tex_release(&chain); mtl_tex_release(&output);
}
// A pass rendering the base level of the view it samples through a sampler not known here (no combined handle's): a snapshot of the whole view, its levels and layers (2D, a 2D-array
// view of layers 1-2, a cube), keyed by serial, base level and layer, so a contracted view of the same key takes a snapshot of its own shape and the full one again its own
static void base_level_case(id<MTLLibrary> lib, int first, int sampled, int index, int shape) {
    int before = failed, tid = 780 + index, layers = shape == 2 ? 6 : shape == 1 ? 3 : 1, layer = shape == 2 ? 4 : shape == 1 ? 2 : 0;
    tex_t source = {.magic=MAGIC('T','E','X',0), .serial=99900 + index}, output;
    source.d = (nvn_texdesc){.target=shape == 2 ? NVN_TEXTURE_TARGET_CUBEMAP : shape == 1 ? NVN_TEXTURE_TARGET_2D_ARRAY : NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_RGBA8,
        .width=16, .height=16, .depth=layers, .levels=4, .samples=1};
    MTLTextureDescriptor *td = tex_desc(&source, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> texture = [g_dev newTextureWithDescriptor:td];
    CHECK(texture != nil, "base-level feedback target created"); if (!texture) return;
    res_add(texture); mtl_tex_init(&source); serial_put(source.serial, texture);
    static const uint8_t colors[4][4] = {{255, 0, 0, 255}, {0, 255, 0, 255}, {0, 0, 255, 255}, {255, 255, 0, 255}};
    for (int m = 0; m < 4; m++) { uint8_t data[16 * 16 * 4]; int width = 16 >> m;
        for (int q = 0; q < layers; q++) {
            for (int p = 0; p < width * width; p++) memcpy(data + p * 4, q == layer ? colors[m] : (const uint8_t[]){0, 0, 0, 255}, 4);
            [texture replaceRegion:MTLRegionMake2D(0, 0, width, width) mipmapLevel:m slice:q withBytes:data bytesPerRow:width * 4 bytesPerImage:width * width * 4]; } }
    view_t view = {.set_levels=1, .base_level=first, .nlevels=4 - first};
    if (shape == 1) { view.set_layers = 1; view.min_layer = 1; view.nlayers = 2; }
    mtl_reg_tex(tid, &source, &view);
    id<MTLTexture> destination = target(&output, 99910 + index);
    id<MTLBuffer> result = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared]; res_add(result);
    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs;
    fs->stage = 1; strcpy(fs->key, "aabbccddeeff0011");
    fs->fn = [lib newFunctionWithName:shape == 2 ? @"fmc2" : shape == 1 ? @"fma2" : sampled == 1 ? @"fm1" : @"fm2"];
    fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len = fs->ae.encodedLength;
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .aid=0, .dtt=shape == 2 ? MTLTextureTypeCube : shape == 1 ? MTLTextureType2DArray : MTLTextureType2D};
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [lib newFunctionWithName:@"v"]; pd.fragmentFunction = fs->fn; pd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    NSError *error = nil; id<MTLRenderPipelineState> pipeline = [g_dev newRenderPipelineStateWithDescriptor:pd error:&error];
    CHECK(pipeline != nil, "base-level feedback pipeline compiles"); if (!pipeline) return;
    view_t attached = {.set_levels=1, .base_level=first, .nlevels=1, .set_layers=1, .min_layer=layer, .nlayers=1};
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); tex_bar();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source; S.tex[1][0] = tid; R.rt.has_cview[0] = 1; R.rt.cview[0] = attached;
    const uint8_t *k = colors[first]; clear(MTLClearColorMake(k[0] / 255., k[1] / 255., k[2] / 255., 1));
    fb_prepare(pr); CHECK(g_fb_n == 1 && g_fb_use[0].mipmapLevelCount == 4u - first && g_fb_use[0].textureType == (MTLTextureType)fs->rf.b[0].dtt, "the draw samples a snapshot of the whole view, as the type the shader declares"); rp_end();
    view_t one = view; one.nlevels = 1;   // the same serial, base level and layer, one level
    mtl_reg_tex(tid, &source, &one); fb_prepare(pr); rp_end();
    R.rt.color[0] = &output; R.rt.has_cview[0] = 0;
    sample(fs, pipeline); readback(destination, result, 0);
    R.rt.color[0] = &source; R.rt.has_cview[0] = 1; R.rt.cview[0] = attached;
    mtl_reg_tex(tid, &source, &view); fb_prepare(pr); rp_end();
    for (int m = 0; m < 4; m++) for (int q = 0; q < layers; q++) {   // the pass and later ones overwrite every level and layer
        R.rt.cview[0].base_level = m; R.rt.cview[0].min_layer = q; clear(MTLClearColorMake(1, 0, 1, 1)); rp_end(); }
    R.rt.color[0] = &output; R.rt.has_cview[0] = 0;
    sample(fs, pipeline); readback(destination, result, 1024);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "base-level feedback submission completed without error");
    pixels(result, 0, colors[first], "a one-level view of the same key reads its own snapshot");
    pixels(result, 1024, colors[first + sampled], "the whole view's snapshot holds the level the shader asks for as it was");
    printf("feedback base level, shape %d, view base %d, sampled %d: %s\n", shape, first, sampled, before == failed ? "PASS" : "FAIL");
    S.tex[1][0] = 0; mtl_tex_release(&source); mtl_tex_release(&output);
}
// The rule without a listed shader: copy once, reuse within an open pass (or across unwritten passes) until a barrier or a closed writing pass, end the pass when an earlier draw of it read the attachment directly.
static void reuse_case(NvProg *pr) {
    int before = failed, tid = 650; NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = 0;
    tex_t source; target(&source, 99790);
    mtl_reg_tex(tid, &source, NULL);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source; S.tex[1][0] = tid;
    S.chmask.mask = 0; clear(MTLClearColorMake(1, 0, 0, 1));
    uint64_t copies = g_fb_count;
    fb_prepare(pr);
    CHECK(g_fb_n == 0 && g_enc, "a draw that writes nothing reads an unwritten attachment directly");
    S.chmask.mask = 0xffffffffu;
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 1, "a writing draw takes a snapshot");
    id<MTLTexture> first = g_fb_use[0];
    CHECK(rp_begin() != nil, "production render pass opens");
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_enc && g_fb_count == copies + 1 && g_fb_use[0] == first, "the next writing draw reuses the snapshot without ending the pass");
    S.chmask.mask = 0; rp_end(); CHECK(rp_begin() != nil, "production render pass opens");
    fb_prepare(pr);
    CHECK(g_fb_n == 0 && g_enc, "a reading draw first in a pass reads directly");
    S.chmask.mask = 0xffffffffu;
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 1, "a writing draw after a direct read ends the pass and reuses the snapshot");
    // A shader-cache-only barrier (0x20) keeps colour texture-sampled snapshots (NVN_RB_TEX) live, while ending read-only image snapshots (NVN_RB_IMG).
    {
        uint64_t b0 = g_fb_bar, tb0 = g_fb_tex_bar;
        exec_barrier(NVN_BARRIER_INVALIDATE_SHADER_BIT);
        CHECK(g_fb_bar == b0 + 1 && g_fb_tex_bar == tb0, "0x20 advances g_fb_bar without g_fb_tex_bar");
        CHECK(rp_begin() != nil, "colour pass opens after 0x20");
        id enc_c = g_enc;
        fb_prepare(pr);
        CHECK(g_enc == enc_c && g_fb_n == 1 && g_fb_use[0] == first && g_fb_count == copies + 1, "colour NVN_RB_TEX snapshot survives 0x20");
        rp_end();
    }
    tex_bar();
    clear(MTLClearColorMake(0, 0, 1, 1));
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 2, "a game barrier makes the next writing draw take a fresh snapshot");
    rp_end();
    // The depth attachment read, then written in the same pass (only serials matter to the rule: the attachment is named after the pass opens)
    { tex_t output, depth; target(&output, 99791); target(&depth, 99792); mtl_reg_tex(651, &depth, NULL);
      R.rt.color[0] = &output; R.rt.depth = NULL; S.tex[1][0] = 651; S.chmask.mask = 0xffffffffu; S.ds.dt = 1; S.ds.dw = 0;
      clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth;
      fb_prepare(pr);
      CHECK(g_enc != nil, "a draw that reads the depth attachment stays in its pass");
      fb_prepare(pr);
      CHECK(g_enc != nil, "so does the next one, which writes no depth");
      S.ds.dw = 1; fb_prepare(pr);
      CHECK(!g_enc, "a draw writing depth after a read of it ends the pass");
      R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); rp_end();   // that draw read it too, and began the pass it would open: the next pass is a clean one
      clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth; S.tex[1][0] = 0;
      fb_prepare(pr);
      CHECK(g_enc != nil, "a draw writing depth with no read of it in its pass stays");
      R.rt.depth = NULL; S.ds.dt = S.ds.dw = 0; rp_end(); mtl_tex_release(&output); mtl_tex_release(&depth); }
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "GPU submission completed");
    CHECK(!mtl_last_commit_error(), "GPU submission has no error");
    printf("feedback reuse: %s\n", before == failed ? "PASS" : "FAIL");
    mtl_tex_release(&source);
}
// A closed pass that wrote a color attachment (or a direct color clear) invalidates any cached color snapshot of that target even without an explicit barrier (Mario Tennis Fever #4058).
static void pass_write_invalidation_case(NvProg *pr, id<MTLRenderPipelineState> pipeline) {
    int before = failed, tid = 652; NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = 0;
    NSError *e = nil;
    id<MTLLibrary> gl = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint i[[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        "fragment float4 f() { return float4(0, 1, 0, 1); }\n" options:nil error:&e];
    MTLRenderPipelineDescriptor *gd = [MTLRenderPipelineDescriptor new];
    gd.vertexFunction = [gl newFunctionWithName:@"v"]; gd.fragmentFunction = [gl newFunctionWithName:@"f"]; gd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    id<MTLRenderPipelineState> green = gl ? [g_dev newRenderPipelineStateWithDescriptor:gd error:&e] : nil;
    CHECK(green != nil, "green fill pipeline compiles"); if (!green) return;
    tex_t source, output; target(&source, 99793); id<MTLTexture> destination = target(&output, 99794);
    mtl_reg_tex(tid, &source, NULL);
    id<MTLBuffer> result = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared]; res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); tex_bar();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source; S.tex[1][0] = tid; S.chmask.mask = 0xffffffffu;
    // Pass 0: seed source with red.
    clear(MTLClearColorMake(1, 0, 0, 1)); rp_end();
    uint64_t copies = g_fb_count;
    // Pass 1: writing feedback pass takes snapshot #1 (red), writes green into source, reuses snapshot #1 for draw 2, then ends with NO barrier.
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 1, "Pass 1 draw 1 takes a snapshot of pre-pass red");
    id<MTLTexture> first = g_fb_use[0];
    CHECK(rp_begin() != nil, "Pass 1 opens");
    udc_note_draw(pr, 1);
    enc_r_pso(g_enc, green); enc_r_viewport(g_enc, (MTLViewport){0, 0, 4, 4, 0, 1});
    enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3);
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_enc && g_fb_count == copies + 1 && g_fb_use[0] == first, "Pass 1 draw 2 reuses snapshot #1 while Pass 1 is open");
    rp_end();
    // Pass 2 (NO g_fb_bar++): must take a fresh snapshot #2 of post-Pass-1 green, not reuse stale red.
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 2, "Pass 2 after a closed writing pass takes a fresh snapshot without a barrier");
    R.rt.color[0] = &output;
    sample(fs, pipeline); readback(destination, result, 0);
    // Direct color clear (clear_tex) with NO barrier must also invalidate snapshot #2 so the next pass reads blue.
    R.rt.color[0] = &source;
    p_clear_tex ct = {.tex = &source, .r = {0, 0, 0, 4, 4, 1}, .mask = 0xf, .c.f = {0, 0, 1, 1}};
    clear_tex(&ct);
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 3, "direct color clear_tex invalidates cached snapshot without a barrier");
    R.rt.color[0] = &output;
    sample(fs, pipeline); readback(destination, result, 1024);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "pass-write invalidation submission completed without error");
    pixels(result, 0, (const uint8_t[]){0, 255, 0, 255}, "Pass 2 snapshot reads Pass 1's green output instead of stale red");
    pixels(result, 1024, (const uint8_t[]){0, 0, 255, 255}, "post-clear_tex snapshot reads blue instead of stale green");
    printf("feedback pass-write invalidation: %s\n", before == failed ? "PASS" : "FAIL");
    S.tex[1][0] = 0; mtl_tex_release(&source); mtl_tex_release(&output);
}
static id<MTLLibrary> lib_file(NSString *path) {
    NSError *e = nil; NSString *src = [NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:&e];
    id<MTLLibrary> l = src ? [g_dev newLibraryWithSource:src options:nil error:&e] : nil;
    if (!l) fprintf(stderr, "%s: %s\n", path.UTF8String, e.localizedDescription.UTF8String);
    return l;
}
// Breath of the Wild's decals: the G-buffer target cleared red, an earlier draw of the pass writes green into its left half, then a draw that samples the target at its screen varying
// writes the sample's channels rotated (green from blue, blue from red, red from green): red where it read green, blue where it read red
static void tile_case(const char *dir) {
    int before = failed, tid = 660; NSString *d = @(dir);
    g_msl_dir = d;   // bf_fn loads <key>_bf.metallib from here and specializes @"main0_f"
    NSData *fj = [NSData dataWithContentsOfFile:[d stringByAppendingPathComponent:@"facts.json"]];
    NSDictionary *facts = fj ? [NSJSONSerialization JSONObjectWithData:fj options:0 error:nil] : nil;
    id<MTLLibrary> vl = lib_file([d stringByAppendingPathComponent:@"fb_vs.metal"]), fl = lib_file([d stringByAppendingPathComponent:@"fb_fs.metal"]);
    CHECK(facts && vl && fl, "the fixture's shaders compile");
    if (!facts || !vl || !fl) return;
    NSError *bfe = nil;
    id<MTLLibrary> bfl = lib_from_file([d stringByAppendingPathComponent:@"fedcba9876543210_bf.metallib"], &bfe);
    CHECK(bfl && [bfl.functionNames containsObject:@"main0_f"], "the folded tile-read library exposes main0_f");
    CHECK(bfl && [bfl.label isEqualToString:@"fedcba9876543210_bf"], "a loaded library's Metal label is its filename stem");
    CHECK(lib_mark_file(vl, @"/shaders/rt_library_b.metallib") == vl && [vl.label isEqualToString:@"rt_library_b"] &&
          lib_mark_file(vl, @"/shaders/0123456789abcdef_1122334455667788_m3.metallib") == vl && [vl.label isEqualToString:@"0123456789abcdef_1122334455667788_m3"] &&
          lib_mark_file(vl, @"/shaders/.metallib") == vl && [vl.label isEqualToString:@".metallib"],
          "lib_mark_file strips .metallib for guest and RT libraries without producing an empty label");
    NvProg *pr = [NvProg new]; NvShader *vs = [NvShader new], *fs = [NvShader new]; pr->sh[0] = vs; pr->sh[1] = fs;
    vs->stage = 0; strcpy(vs->key, "0123456789abcdef_b"); vs->fn = [vl newFunctionWithName:@"main0"]; vs->rf.pos_attr = -1;
    for (NSNumber *k in facts[@"screen"]) vs->rf.scr_locn |= 1u << k.intValue;
    fs->stage = 1; strcpy(fs->key, "fedcba9876543210_b"); fs->fn = [fl newFunctionWithName:@"main0"];
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2D};
    for (NSDictionary *c in facts[@"calls"]) { int i = fs->rf.nfc++; fs->rf.bf->fc_reg[i] = (uint8_t)[c[@"tex_reg"] intValue]; fs->rf.bf->fc_locn[i] = (uint8_t)[c[@"varying_locn"] intValue]; if ([c[@"proj"] intValue]) fs->rf.fc_proj |= 1u << i; }
    for (NSDictionary *o in facts[@"outputs"]) fs->rf.bf->fo_color[fs->rf.nfo++] = (uint8_t)[o[@"color"] intValue];
    fs->rf.color_known = 1; fs->rf.color_mask = 1;
    CHECK((vs->rf.scr_locn >> 4 & 1) && fs->rf.nfc == 1 && fs->rf.fc_proj == 1 && fs->rf.bf->fc_locn[0] == 4, "the fixture's facts: screen varying 4 (and 5), one projective sample of 4");
    NSError *e = nil;
    id<MTLLibrary> gl = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint i[[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        "fragment float4 f() { return float4(0, 1, 0, 1); }\n" options:nil error:&e];
    MTLRenderPipelineDescriptor *gd = [MTLRenderPipelineDescriptor new];
    gd.vertexFunction = [gl newFunctionWithName:@"v"]; gd.fragmentFunction = [gl newFunctionWithName:@"f"]; gd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    id<MTLRenderPipelineState> green = gl ? [g_dev newRenderPipelineStateWithDescriptor:gd error:&e] : nil;
    CHECK(green != nil, "the green pipeline compiles");
    tex_t source; id<MTLTexture> attachment = target(&source, 99795);
    mtl_reg_tex(tid, &source, NULL);
    id<MTLBuffer> zero = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared]; res_add(zero);   // the variant's argument buffer: the tile read leaves its texture and sampler unread
    id<MTLBuffer> result = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared]; res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source; S.tex[1][0] = tid; S.chmask.mask = 0xffffffffu;
    S.has_vp = 1; S.vp[0][0] = 0; S.vp[0][1] = 0; S.vp[0][2] = 4; S.vp[0][3] = 4;
    uint64_t copies = g_fb_count, waits = g_fb_tile_wait, tiles = g_fb_tile_draws;
    int tp0 = g_fb_tp_n;
    clear(MTLClearColorMake(1, 0, 0, 1));
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 1 && g_fb_tile_wait == waits + 1 && g_fb_tseq != g_draw_seq, "while its pipeline builds, the draw takes a snapshot");
    for (int i = 0; i < 1000; i++) { os_unfair_lock_lock(&g_fb_tp_lock); int done = g_fb_tp_n > tp0 && g_fb_tp[tp0].done; os_unfair_lock_unlock(&g_fb_tp_lock); if (done) break; usleep(10000); }
    CHECK(g_fb_tp_n == tp0 + 1 && g_fb_tp[tp0].done && g_fb_tp[tp0].ps, "the tile-reading pipeline is built in the background");
    tex_bar();   // a game barrier: a snapshot would have to be taken again
    clear(MTLClearColorMake(1, 0, 0, 1));
    id first = g_enc;
    enc_r_pso(g_enc, green); enc_r_viewport(g_enc, (MTLViewport){0, 0, 4, 4, 0, 1}); enc_r_scissor(g_enc, (MTLScissorRect){0, 0, 2, 4});
    enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3);
    fb_prepare(pr);
    CHECK(g_enc == first && g_fb_n == 0 && g_fb_count == copies + 1 && g_fb_tseq == g_draw_seq && g_fb_tfn && g_fb_tile_draws == tiles + 1 && g_fb_tdesc.fbmask == 1 && g_fb_tdesc.fx[0] == 0,
          "after a barrier the draw reads the tile: no snapshot, the pass stays open");
    {   // bf_fn's numeric memo: the same shader, redirections, mask and map give the function the draw got; another mask is another specialization, not the remembered one
        int fx[32] = {0}; for (int i = 0; i < 32; i++) fx[i] = g_fb_tdesc.fx[i]; uint8_t lm[8]; memcpy(lm, g_fb_tlmap, 8); // NOLINT(bugprone-signed-char-misuse): these numeric int8_t redirects include the sentinel -1
        id<MTLFunction> a = bf_fn(fs, fx, g_fb_tdesc.fbmask, lm), b = bf_fn(fs, fx, g_fb_tdesc.fbmask, lm), c = bf_fn(fs, fx, (uint8_t)(g_fb_tdesc.fbmask | 2), lm);
        CHECK(a && a == g_fb_tfn && b == a && c != a, "the readable-tile function is remembered by its numbers, and a different attachment mask is not taken for it");
    }
    g_pso_lmap = g_fb_tlmap; g_pso_fsfn = g_fb_tfn; g_pso_fz = g_fb_tdesc;
    id<MTLRenderPipelineState> ps = pso_get(pr, nil);
    g_pso_lmap = NULL; g_pso_fsfn = nil; memset(&g_pso_fz, 0, sizeof g_pso_fz);
    CHECK(ps == g_fb_tp[tp0].ps, "the draw's pipeline is the one built in the background");
    if (ps) { enc_r_pso(g_enc, ps); enc_r_scissor(g_enc, (MTLScissorRect){0, 0, 4, 4}); enc_r_args(g_enc, MTLRenderStageFragment, zero.gpuAddress, 0); enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3); }
    rp_end();
    enc_b_copy_texture_buffer(blit(), attachment, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), result, 0, 256, 1024);
    // An image and a sampled texture can share a slot number. Only the sampled binding reads the tile.
    fs->rf.b[1] = (nvn_rbind){.kind=NVN_RB_IMG, .reg=0, .aid=1, .dtt=MTLTextureType2D};
    fs->rf.nb = 2; S.img[1][0] = tid; tex_bar();
    clear(MTLClearColorMake(1, 0, 0, 1)); fb_prepare(pr);
    CHECK(g_fb_tseq == g_draw_seq && g_fb_n == 1 && g_fb_src[0] == attachment && g_fb_count == copies + 2,
          "sampled slot 0 reads the tile while image slot 0 snapshots the same attachment");
    rp_end(); fs->rf.nb = 1; S.img[1][0] = 0;
    // A draw that opens its pass: the first learns the formats of the pass that opens for it and takes a snapshot, the next plans its tile read with no pass open and the pass loads what it reads
    id<MTLBuffer> result2 = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared]; res_add(result2);
    tex_bar(); clear(MTLClearColorMake(1, 0, 0, 1));
    enc_r_pso(g_enc, green); enc_r_viewport(g_enc, (MTLViewport){0, 0, 4, 4, 0, 1}); enc_r_scissor(g_enc, (MTLScissorRect){0, 0, 2, 4}); enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3);
    rp_end();
    uint64_t ecopies = g_fb_count, eok = g_fb_early_n;
    S.chmask.mask = 0; fb_prepare(pr); S.chmask.mask = 0xffffffffu;
    CHECK(!g_fb_n && g_fb_count == ecopies && g_fb_learn_seq != g_draw_seq && g_fb_early_seq != g_draw_seq, "a draw that opens its pass and writes no attachment it samples learns nothing");
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 1 && g_fb_count == ecopies + 1 && g_fb_learn_seq == g_draw_seq && g_fb_tseq != g_draw_seq, "the first draw that opens its pass takes a snapshot");
    CHECK(rp_begin_ex(0) != nil && fb_early_after() && g_fb_el[g_fb_early_key & 63].ok && g_fb_el[g_fb_early_key & 63].pi.cfmt[0] == MTLPixelFormatRGBA8Unorm && g_fb_el[g_fb_early_key & 63].pi.tw == 4, "and the pass that opened is noted");
    rp_end(); tex_bar();
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 0 && g_fb_count == ecopies + 1 && g_fb_early_seq == g_draw_seq && g_fb_tseq == g_draw_seq && g_fb_tfn, "the next one plans its tile read with no pass open: no snapshot");
    CHECK(rp_begin_ex(0) != nil && fb_early_after() && g_fb_early_n == eok + 1, "the pass that opens is the one it planned for");
    g_pso_lmap = g_fb_tlmap; g_pso_fsfn = g_fb_tfn; g_pso_fz = g_fb_tdesc;
    id<MTLRenderPipelineState> eps = pso_get(pr, nil);
    g_pso_lmap = NULL; g_pso_fsfn = nil; memset(&g_pso_fz, 0, sizeof g_pso_fz);
    CHECK(eps == g_fb_tp[tp0].ps, "its pipeline is the one built for the open-pass case");
    udc_note_draw(pr, 1);   // the draw path's note that this draw writes attachment 0: a pass that loaded it and wrote nothing stores nothing
    if (eps && g_enc) { enc_r_pso(g_enc, eps); enc_r_viewport(g_enc, (MTLViewport){0, 0, 4, 4, 0, 1}); enc_r_scissor(g_enc, (MTLScissorRect){0, 0, 4, 4}); enc_r_args(g_enc, MTLRenderStageFragment, zero.gpuAddress, 0); enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3); }
    rp_end();
    enc_b_copy_texture_buffer(blit(), attachment, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), result2, 0, 256, 1024);
    tex_bar(); fb_prepare(pr);
    CHECK(g_fb_early_seq == g_draw_seq, "planned again");
    g_fb_el[g_fb_early_key & 63].pi.dfmt = 1;   // as if the pass it planned for had a depth attachment
    CHECK(rp_begin_ex(0) != nil && !fb_early_after() && g_fb_el[g_fb_early_key & 63].fails == 1 && !g_fb_el[g_fb_early_key & 63].pi.dfmt, "a pass other than the planned one is refused, counted and noted");
    rp_end(); ecopies = g_fb_count; g_fb_noearly = 1; fb_prepare(pr); g_fb_noearly = 0;
    CHECK(!g_enc && g_fb_n == 1 && g_fb_count == ecopies + 1 && g_fb_tseq != g_draw_seq, "and the draw goes back to a snapshot");
    g_fb_el[g_fb_early_key & 63].fails = 3; tex_bar(); ecopies = g_fb_count; fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_fb_count == ecopies + 1 && g_fb_early_seq != g_draw_seq, "after three such passes it plans no more");
    S.vp[0][2] = 2; tex_bar();
    clear(MTLClearColorMake(1, 0, 0, 1));
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_tseq != g_draw_seq, "with a viewport smaller than the target the draw takes a snapshot");
    rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "GPU submission completed");
    CHECK(!mtl_last_commit_error(), "GPU submission has no error");
    int left = 1, right = 1;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) { const uint8_t *p = (const uint8_t *)result.contents + y * 256 + x * 4;
        if (x < 2) left &= p[0] == 255 && p[1] == 0 && p[2] == 0; else right &= p[0] == 0 && p[1] == 0 && p[2] == 255; }
    CHECK(left, "where the earlier draw of the pass wrote green, the tile read gives green");
    CHECK(right, "elsewhere it gives the cleared red");
    left = right = 1;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) { const uint8_t *p = (const uint8_t *)result2.contents + y * 256 + x * 4;
        if (x < 2) left &= p[0] == 255 && p[1] == 0 && p[2] == 0; else right &= p[0] == 0 && p[1] == 0 && p[2] == 255; }
    CHECK(left && right, "the draw that opened its pass read what the pass loaded: green on the left, red on the right");
    printf("feedback tile read: %s\n", before == failed ? "PASS" : "FAIL");
    mtl_tex_release(&source);
}
// Integer attachments are never read from the tile (main0_f declares float4 [[color(k)]]), and a pass whose integer attachment mismatches main0's declared output class
// stays off main0_f so pso_desc can still select main0_u (typed_fn) (#3741).
static void int_tile_case(void) {
    int before = failed, tid_flt = 665, tid_int = 666;
    NSError *e = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "constant int FX_0 [[function_constant(0)]];\n"
         "constant bool FB_0 [[function_constant(32)]], FB_1 [[function_constant(33)]], FB_2 [[function_constant(34)]], FB_3 [[function_constant(35)]];\n"
         "constant bool FB_4 [[function_constant(36)]], FB_5 [[function_constant(37)]], FB_6 [[function_constant(38)]], FB_7 [[function_constant(39)]];\n"
         "constant bool OM_0_0 [[function_constant(64)]], OM_0_1 [[function_constant(65)]], OM_0_2 [[function_constant(66)]], OM_0_3 [[function_constant(67)]];\n"
         "constant bool OM_0_4 [[function_constant(68)]], OM_0_5 [[function_constant(69)]], OM_0_6 [[function_constant(70)]], OM_0_7 [[function_constant(71)]];\n"
         "constant bool OM_1_0 [[function_constant(72)]], OM_1_1 [[function_constant(73)]], OM_1_2 [[function_constant(74)]], OM_1_3 [[function_constant(75)]];\n"
         "constant bool OM_1_4 [[function_constant(76)]], OM_1_5 [[function_constant(77)]], OM_1_6 [[function_constant(78)]], OM_1_7 [[function_constant(79)]];\n"
         "struct VOut { float4 pos [[position]]; float4 m_4 [[user(locn4)]]; };\n"
         "vertex VOut vs(uint i [[vertex_id]]) { VOut o; o.pos = float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); o.m_4 = float4((o.pos.x + 1.0) * 0.5, (1.0 - o.pos.y) * 0.5, 0, 1); return o; }\n"
         "struct FOut { float4 c0 [[color(0)]]; uint4 c1 [[color(1)]]; };\n"
         "fragment FOut fs() { return {float4(1, 0, 0, 1), uint4(7, 0, 0, 0)}; }\n"
         "struct FOutF { float4 c0 [[color(0), function_constant(OM_0_0)]]; uint4 c1 [[color(1), function_constant(OM_1_1)]]; };\n"
         "fragment FOutF main0_f(float4 fb0 [[color(0), function_constant(FB_0)]]) {\n"
         "    FOutF o = {};\n"
         "    if (OM_0_0) o.c0 = (FX_0 == 0 && FB_0) ? fb0 : float4(1, 0, 0, 1);\n"
         "    if (OM_1_1) o.c1 = uint4(7, 0, 0, 0);\n"
         "    return o;\n"
         "}\n" options:nil error:&e];
    CHECK(lib != nil, "int_tile_case inline shader compiles");
    if (!lib) { fprintf(stderr, "int_tile_case shader error: %s\n", e.localizedDescription.UTF8String); return; }
    NvProg *pr = [NvProg new]; NvShader *vs = [NvShader new], *fs = [NvShader new]; pr->sh[0] = vs; pr->sh[1] = fs;
    vs->stage = 0; strcpy(vs->key, "0123456789abcdf0_b"); vs->fn = [lib newFunctionWithName:@"vs"]; vs->rf.pos_attr = -1; vs->rf.scr_locn = 1u << 4;
    fs->stage = 1; strcpy(fs->key, "fedcba9876543219_b"); fs->fn = [lib newFunctionWithName:@"fs"];
    fs->bflib = lib; fs->bflib_state = 1;
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2D};
    fs->rf.nfc = 1; fs->rf.bf->fc_reg[0] = 0; fs->rf.bf->fc_locn[0] = 4; fs->rf.fc_proj = 1;
    fs->rf.nfo = 2; fs->rf.bf->fo_color[0] = 0; fs->rf.bf->fo_color[1] = 1;
    fs->rf.color_known = 1; fs->rf.color_mask = 0x3;
    tex_t flt, u32;
    target(&flt, 99796);
    target_format(&u32, 99797, NVN_FORMAT_R32UI, 1);
    mtl_reg_tex(tid_flt, &flt, NULL); mtl_reg_tex(tid_int, &u32, NULL);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 2; R.rt.color[0] = &flt; R.rt.color[1] = &u32; S.chmask.mask = 0xffffffffu;
    S.has_vp = 1; S.vp[0][0] = 0; S.vp[0][1] = 0; S.vp[0][2] = 4; S.vp[0][3] = 4;
    // 1. Shader output classes match (target 0 float, target 1 uint), sampling integer target 1 -> fb_tile_plan refuses integer tile read (never builds a float read of R32Uint).
    fs->rf.fcols_known = 1; fs->rf.fcols = 0x1; fs->rf.ucols = 0x2; fs->rf.scols = 0;
    S.tex[1][0] = tid_int;
    clear(MTLClearColorMake(1, 0, 0, 1));
    uint64_t tile[4] = {0}; uint64_t waits = g_fb_tile_wait;
    CHECK(fb_tile_plan(pr, 0x3, tile) == 0 && tile[0] == 0 && g_fb_tile_wait == waits,
          "fb_tile_plan refuses an integer attachment even when output classes match");
    // 2. Sampling float target 0 while main0 declares float for integer target 1 -> pso_cls_cfmt rejects main0_f so typed_fn (main0_u) stays reachable.
    fs->rf.fcols = 0x3; fs->rf.ucols = 0;
    S.tex[1][0] = tid_flt;
    CHECK(fb_tile_plan(pr, 0x3, tile) == 0 && tile[0] == 0 && g_fb_tile_wait == waits,
          "fb_tile_plan rejects main0_f when an integer target mismatches main0's declared output class");
    // 3. When main0 declares uint for target 1 and only float target 0 is sampled -> tile read planning proceeds and its background pipeline builds cleanly.
    fs->rf.fcols = 0x1; fs->rf.ucols = 0x2;
    int tp0 = g_fb_tp_n;
    CHECK(fb_tile_plan(pr, 0x3, tile) == 0 && g_fb_tile_wait == waits + 1,
          "fb_tile_plan allows float target 0 tile read when target 1 output class matches");
    for (int i = 0; i < 1000; i++) { os_unfair_lock_lock(&g_fb_tp_lock); int done = g_fb_tp_n > tp0 && g_fb_tp[tp0].done; os_unfair_lock_unlock(&g_fb_tp_lock); if (done) break; usleep(10000); }
    CHECK(g_fb_tp_n > tp0 && g_fb_tp[tp0].done && g_fb_tp[tp0].ps != nil,
          "float tile-read pipeline beside matched uint target compiles cleanly");
    CHECK(fb_tile_plan(pr, 0x3, tile) == 1 && (tile[0] & 1) && g_fb_tdesc.fbmask == 0x1,
          "fb_tile_plan activates float target 0 tile read once built");
    rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "int_tile_case GPU submission completed");
    CHECK(!mtl_last_commit_error(), "int_tile_case GPU submission has no error");
    printf("feedback integer tile guard: %s\n", before == failed ? "PASS" : "FAIL");
    mtl_tex_release(&flt); mtl_tex_release(&u32);
}
// The channel mappings a tile read can stand for: the format's channels in place, the missing ones as they are or as the 0, 0, 1 a sample fills in
static void swizzle_case(void) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRG8Unorm width:4 height:4 mipmapped:NO]; d.usage = MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView;
    id<MTLTexture> rg = [g_dev newTextureWithDescriptor:d]; d.pixelFormat = MTLPixelFormatRGBA8Unorm; id<MTLTexture> rgba = [g_dev newTextureWithDescriptor:d];
    #define SW(t, r, g, b, a) [t newTextureViewWithPixelFormat:t.pixelFormat textureType:MTLTextureType2D levels:NSMakeRange(0, 1) slices:NSMakeRange(0, 1) swizzle:MTLTextureSwizzleChannelsMake(MTLTextureSwizzle##r, MTLTextureSwizzle##g, MTLTextureSwizzle##b, MTLTextureSwizzle##a)]
    CHECK(sw_tile(rg) && sw_tile(SW(rg, Red, Green, Zero, One)) && sw_tile(SW(rg, Red, Green, Blue, One)), "an RG8 view through (red, green, zero, one) reads like the tile");
    CHECK(!sw_tile(SW(rg, Red, Green, One, One)) && !sw_tile(SW(rg, Green, Red, Zero, One)) && !sw_tile(SW(rgba, Red, Green, Blue, One)), "not with other channels, swapped ones or alpha 1 of RGBA8");
    #undef SW
}
// Splatoon Raiders' ink stamps (GitHub #1063): the RG8 map cleared red, an earlier draw of the pass writes green into its left half, then a draw that samples the map at gl_FragCoord
// times c[6].xy writes red where it read green, black where it read red, and green where a missing channel read other than 0, 0, 1. Memory holds a scale of 1/8; the inline update
// of this submission sets 1/4, the map's size: the draw is proven only once that update is queued
static void fpos_case(const char *dir) {
    int before = failed, tid = 661; NSString *d = @(dir);
    g_msl_dir = d;
    NSData *fj = [NSData dataWithContentsOfFile:[d stringByAppendingPathComponent:@"pos.json"]];
    NSDictionary *facts = fj ? [NSJSONSerialization JSONObjectWithData:fj options:0 error:nil] : nil;
    id<MTLLibrary> vl = lib_file([d stringByAppendingPathComponent:@"fb_vs.metal"]), fl = lib_file([d stringByAppendingPathComponent:@"fb_pos.metal"]);
    CHECK(facts && vl && fl, "the pixel-position fixture compiles");
    if (!facts || !vl || !fl) return;
    NSError *bfe = nil;
    id<MTLLibrary> bfl = lib_from_file([d stringByAppendingPathComponent:@"fedcba9876543211_bf.metallib"], &bfe);
    CHECK(bfl && [bfl.functionNames containsObject:@"main0_f"], "the folded pixel-position library exposes main0_f");
    NvProg *pr = [NvProg new]; NvShader *vs = [NvShader new], *fs = [NvShader new]; pr->sh[0] = vs; pr->sh[1] = fs;
    vs->stage = 0; strcpy(vs->key, "0123456789abcdee_b"); vs->fn = [vl newFunctionWithName:@"main0"]; vs->rf.pos_attr = -1;
    fs->stage = 1; strcpy(fs->key, "fedcba9876543211_b"); fs->fn = [fl newFunctionWithName:@"main0"];
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2D};
    for (NSDictionary *c in facts[@"calls"]) { int i = fs->rf.nfc++; NSArray *f = c[@"frag_pos"]; fs->rf.bf->fc_reg[i] = (uint8_t)[c[@"tex_reg"] intValue]; fs->rf.bf->fc_locn[i] = 0xff;
        if (f.count == 2) { fs->rf.fc_fpos |= 1u << i; for (int q = 0; q < 2; q++) fs->rf.bf->fc_scale[i][q] = (uint32_t)([f[q][0] intValue] << 16 | [f[q][1] intValue] << 2 | [f[q][2] intValue]); } }
    for (NSDictionary *o in facts[@"outputs"]) fs->rf.bf->fo_color[fs->rf.nfo++] = (uint8_t)[o[@"color"] intValue];
    fs->rf.color_known = 1; fs->rf.color_mask = 1;
    CHECK(fs->rf.nfc == 1 && fs->rf.fc_fpos == 1 && fs->rf.bf->fc_scale[0][0] == (6 << 2) && fs->rf.bf->fc_scale[0][1] == (6 << 2 | 1), "the fixture's facts: one sample at the pixel position times c[6].xy");
    NSError *e = nil;
    id<MTLLibrary> gl = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint i[[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        "fragment float4 f() { return float4(0, 1, 0, 1); }\n" options:nil error:&e];
    MTLRenderPipelineDescriptor *gd = [MTLRenderPipelineDescriptor new];
    gd.vertexFunction = [gl newFunctionWithName:@"v"]; gd.fragmentFunction = [gl newFunctionWithName:@"f"]; gd.colorAttachments[0].pixelFormat = MTLPixelFormatRG8Unorm;
    id<MTLRenderPipelineState> green = gl ? [g_dev newRenderPipelineStateWithDescriptor:gd error:&e] : nil;
    CHECK(green != nil, "the green pipeline compiles");
    tex_t source; id<MTLTexture> attachment = target_format(&source, 99796, NVN_FORMAT_RG8, 1);
    mtl_reg_tex(tid, &source, NULL);
    { void *tv = NULL; tex_fast_rid(tid, &tv); id<MTLTexture> t = (__bridge id<MTLTexture>)tv; MTLTextureSwizzleChannels w = t.swizzle;
      printf("feedback pixel position: the RG8 map is sampled through channel mapping %d %d %d %d\n", (int)w.red, (int)w.green, (int)w.blue, (int)w.alpha); }
    float *mem = NULL; if (posix_memalign((void **)&mem, (size_t)getpagesize(), (size_t)getpagesize())) abort(); memset(mem, 0, (size_t)getpagesize());
    mem[24] = mem[25] = 0.125f; mtl_pool_add(mem, (uint64_t)getpagesize());   // c[6].xy in memory: 1/8
    id<MTLBuffer> ub = [g_dev newBufferWithLength:4096 options:MTLResourceStorageModeShared]; res_add(ub); ((float *)ub.contents)[20] = 1;   // the support buffer's render scale (_m5[0].x), and c[6] read by the GPU
    ((float *)ub.contents)[24] = ((float *)ub.contents)[25] = 0.25f;
    id<MTLArgumentEncoder> ae = [fs->fn newArgumentEncoderWithBufferIndex:0];
    id<MTLBuffer> args = [g_dev newBufferWithLength:MAX(ae.encodedLength, 256ul) options:MTLResourceStorageModeShared]; res_add(args);
    [ae setArgumentBuffer:args offset:0]; [ae setBuffer:ub offset:0 atIndex:2]; [ae setBuffer:ub offset:0 atIndex:3]; [ae setBuffer:ub offset:0 atIndex:4];
    id<MTLBuffer> result = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared]; res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source; S.tex[1][0] = tid; S.chmask.mask = 0xffffffffu;
    S.ubo[1][0] = (p_bind_buf){.stage=1, .index=0, .addr=(uint64_t)mem, .size=256};
    S.has_vp = 1; S.vp[0][0] = 0; S.vp[0][1] = 0; S.vp[0][2] = 2; S.vp[0][3] = 2;   // a viewport smaller than the target does not matter to gl_FragCoord
    uint64_t copies = g_fb_count, waits = g_fb_tile_wait, tiles = g_fb_tile_draws;
    clear(MTLClearColorMake(1, 0, 0, 1)); fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 1 && g_fb_tile_wait == waits, "with a scale of 1/8 the draw is not its pixel's: a snapshot, no tile-reading pipeline");
    float quarter[2] = {0.25f, 0.25f}; mtl_sub_update(quarter, (uint64_t)(mem + 24), 8);
    tex_bar(); clear(MTLClearColorMake(1, 0, 0, 1)); fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 2 && g_fb_tile_wait == waits + 1, "the inline update's 1/4 proves it; while the pipeline builds, a snapshot");
    for (int i = 0; i < 1000; i++) { os_unfair_lock_lock(&g_fb_tp_lock); int done = 1; for (int k = 0; k < g_fb_tp_n; k++) done &= g_fb_tp[k].done; os_unfair_lock_unlock(&g_fb_tp_lock); if (done) break; usleep(10000); }
    tex_bar();
    clear(MTLClearColorMake(1, 0, 0, 1));
    id first = g_enc;
    enc_r_pso(g_enc, green); enc_r_viewport(g_enc, (MTLViewport){0, 0, 4, 4, 0, 1}); enc_r_scissor(g_enc, (MTLScissorRect){0, 0, 2, 4});
    enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3);
    fb_prepare(pr);
    CHECK(g_enc == first && g_fb_n == 0 && g_fb_tseq == g_draw_seq && g_fb_tfn && g_fb_tile_draws == tiles + 1 && g_fb_tdesc.fbmask == 1 && g_fb_tdesc.fx[0] == 0,
          "after a barrier the draw reads the tile: no snapshot, the pass stays open");
    g_pso_lmap = g_fb_tlmap; g_pso_fsfn = g_fb_tfn; g_pso_fz = g_fb_tdesc;
    id<MTLRenderPipelineState> ps = pso_get(pr, nil);
    g_pso_lmap = NULL; g_pso_fsfn = nil; memset(&g_pso_fz, 0, sizeof g_pso_fz);
    CHECK(ps != nil, "the tile-reading pipeline is there");
    if (ps) { enc_r_pso(g_enc, ps); enc_r_viewport(g_enc, (MTLViewport){0, 0, 4, 4, 0, 1}); enc_r_scissor(g_enc, (MTLScissorRect){0, 0, 4, 4}); enc_r_args(g_enc, MTLRenderStageFragment, args.gpuAddress, 0); enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3); }
    rp_end();
    enc_b_copy_texture_buffer(blit(), attachment, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), result, 0, 256, 1024);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "GPU submission completed");
    CHECK(!mtl_last_commit_error(), "GPU submission has no error");
    int left = 1, right = 1;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) { const uint8_t *p = (const uint8_t *)result.contents + y * 256 + x * 2;
        if (x < 2) left &= p[0] == 255 && p[1] == 0; else right &= p[0] == 0 && p[1] == 0; }
    CHECK(left, "where the earlier draw wrote green, the tile read gives green, and blue 0 and alpha 1");
    CHECK(right, "elsewhere the cleared red, with blue 0 and alpha 1");
    printf("feedback pixel-position tile read: %s\n", before == failed ? "PASS" : "FAIL");
    mtl_tex_release(&source); mtl_pool_del(mem); mtl_drain(); free(mem);
}
static void exec_barrier(int32_t bits) {
    uint8_t ops[32] = {0}; op_hdr bh = {OP_BARRIER, 16}, eh = {OP_END, 8};
    memcpy(ops, &bh, 8); memcpy(ops + 8, &bits, 4); memcpy(ops + 16, &eh, 8);
    mtl_exec(ops);
}
// Samples after ORDER_FRAGMENTS_TILED barriers (DM_NVN_FB_TILED): an unprovable sample marked 'tiled' reads the tile only while the last fragment-ordering barrier
// in this target sequence had ORDER_FRAGMENTS_TILED without ORDER_FRAGMENTS or ORDER_PRIMITIVES, and clears on stronger barriers, target changes, clears, and resets.
static void tiled_case(const char *dir) {
    int before = failed, tid = 662; NSString *d = @(dir);
    g_msl_dir = d;
    NSData *fj = [NSData dataWithContentsOfFile:[d stringByAppendingPathComponent:@"tiled.json"]];
    NSDictionary *facts = fj ? [NSJSONSerialization JSONObjectWithData:fj options:0 error:nil] : nil;
    id<MTLLibrary> vl = lib_file([d stringByAppendingPathComponent:@"fb_vs.metal"]), fl = lib_file([d stringByAppendingPathComponent:@"fb_tiled.metal"]);
    CHECK(facts && vl && fl, "the tiled fixture's shaders compile");
    if (!facts || !vl || !fl) return;
    NSError *bfe = nil;
    id<MTLLibrary> bfl = lib_from_file([d stringByAppendingPathComponent:@"fedcba9876543213_bf.metallib"], &bfe);
    CHECK(bfl && [bfl.functionNames containsObject:@"main0_f"], "the folded tiled library exposes main0_f");
    NvProg *pr = [NvProg new]; NvShader *vs = [NvShader new], *fs = [NvShader new]; pr->sh[0] = vs; pr->sh[1] = fs;
    vs->stage = 0; strcpy(vs->key, "0123456789abcde0_b"); vs->fn = [vl newFunctionWithName:@"main0"]; vs->rf.pos_attr = -1;
    fs->stage = 1; strcpy(fs->key, "fedcba9876543213_b"); fs->fn = [fl newFunctionWithName:@"main0"];
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2D};
    for (NSDictionary *c in facts[@"calls"]) { int i = fs->rf.nfc++; fs->rf.bf->fc_reg[i] = (uint8_t)[c[@"tex_reg"] intValue];
        if ([c[@"tiled"] intValue]) { fs->rf.fc_tiled |= 1u << i; fs->rf.bf->fc_locn[i] = 0xfe; } }
    for (NSDictionary *o in facts[@"outputs"]) fs->rf.bf->fo_color[fs->rf.nfo++] = (uint8_t)[o[@"color"] intValue];
    fs->rf.color_known = 1; fs->rf.color_mask = 1;
    CHECK(fs->rf.nfc == 1 && fs->rf.fc_tiled == 1 && !fs->rf.fc_proj && !fs->rf.fc_fpos, "the tiled fixture's facts: one tiled sample on slot 0");
    NSError *e = nil;
    id<MTLLibrary> gl = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint i[[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        "fragment float4 f() { return float4(0, 1, 0, 1); }\n" options:nil error:&e];
    MTLRenderPipelineDescriptor *gd = [MTLRenderPipelineDescriptor new];
    gd.vertexFunction = [gl newFunctionWithName:@"v"]; gd.fragmentFunction = [gl newFunctionWithName:@"f"]; gd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    id<MTLRenderPipelineState> green = gl ? [g_dev newRenderPipelineStateWithDescriptor:gd error:&e] : nil;
    CHECK(green != nil, "the tiled green pipeline compiles");
    tex_t source, other; id<MTLTexture> attachment = target(&source, 99797); target(&other, 99798);
    mtl_reg_tex(tid, &source, NULL);
    id<MTLBuffer> zero = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared]; res_add(zero);
    id<MTLBuffer> result = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared]; res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source; S.tex[1][0] = tid; S.chmask.mask = 0xffffffffu;
    S.has_vp = 1; S.vp[0][0] = 0; S.vp[0][1] = 0; S.vp[0][2] = 4; S.vp[0][3] = 4;
    uint64_t copies = g_fb_count, waits = g_fb_tile_wait, tiles = g_fb_tile_draws;
    // Without a tiled barrier: snapshot, no tile pipeline started
    clear(MTLClearColorMake(1, 0, 0, 1));
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 1 && g_fb_tile_wait == waits && g_fb_tseq != g_draw_seq, "without ORDER_FRAGMENTS_TILED, a tiled call takes a snapshot");
    // After ORDER_FRAGMENTS_TILED | INVALIDATE_TEXTURE: starts building the tile pipeline in the background
    clear(MTLClearColorMake(1, 0, 0, 1));
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
    CHECK(g_fb_tiled_bar == 1, "ORDER_FRAGMENTS_TILED sets g_fb_tiled_bar");
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_count == copies + 2 && g_fb_tile_wait == waits + 1, "after ORDER_FRAGMENTS_TILED, the draw starts building its tile pipeline");
    for (int i = 0; i < 1000; i++) { os_unfair_lock_lock(&g_fb_tp_lock); int done = 1; for (int k = 0; k < g_fb_tp_n; k++) done &= g_fb_tp[k].done; os_unfair_lock_unlock(&g_fb_tp_lock); if (done) break; usleep(10000); }
    // Once built: draw green on the left, tiled barrier, draw reads tile in the same open pass
    clear(MTLClearColorMake(1, 0, 0, 1));
    id first = g_enc;
    enc_r_pso(g_enc, green); enc_r_viewport(g_enc, (MTLViewport){0, 0, 4, 4, 0, 1}); enc_r_scissor(g_enc, (MTLScissorRect){0, 0, 2, 4});
    enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3);
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
    fb_prepare(pr);
    CHECK(g_enc == first && g_fb_n == 0 && g_fb_tseq == g_draw_seq && g_fb_tfn && g_fb_tile_draws == tiles + 1 && g_fb_tdesc.fbmask == 1 && g_fb_tdesc.fx[0] == 0,
          "after ORDER_FRAGMENTS_TILED, the tiled call reads the tile: no snapshot, pass stays open");
    g_pso_lmap = g_fb_tlmap; g_pso_fsfn = g_fb_tfn; g_pso_fz = g_fb_tdesc;
    id<MTLRenderPipelineState> ps = pso_get(pr, nil);
    g_pso_lmap = NULL; g_pso_fsfn = nil; memset(&g_pso_fz, 0, sizeof g_pso_fz);
    CHECK(ps != nil, "the tiled tile-reading pipeline is ready");
    if (ps) { enc_r_pso(g_enc, ps); enc_r_scissor(g_enc, (MTLScissorRect){0, 0, 4, 4}); enc_r_args(g_enc, MTLRenderStageFragment, zero.gpuAddress, 0); enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3); }
    // Non-ordering INVALIDATE_TEXTURE preserves g_fb_tiled_bar
    exec_barrier(NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
    CHECK(g_fb_tiled_bar == 1, "INVALIDATE_TEXTURE alone preserves g_fb_tiled_bar");
    rp_end();
    enc_b_copy_texture_buffer(blit(), attachment, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), result, 0, 256, 1024);
    // Stronger barriers (ORDER_FRAGMENTS, ORDER_PRIMITIVES, and combined ORDER_FRAGMENTS | ORDER_FRAGMENTS_TILED) must clear g_fb_tiled_bar
    const int32_t clear_bars[3] = {
        NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT,
        NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT,
        NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT,
    };
    for (int bi = 0; bi < 3; bi++) {
        clear(MTLClearColorMake(1, 0, 0, 1));
        exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
        exec_barrier(clear_bars[bi]);
        CHECK(g_fb_tiled_bar == 0, "full fragment/primitive barrier clears g_fb_tiled_bar");
        fb_prepare(pr);
        CHECK(g_fb_n == 1 && g_fb_tseq != g_draw_seq, "after full barrier, tiled call falls back to snapshot");
    }
    // Target switch via OP_SET_RT clears g_fb_tiled_bar
    clear(MTLClearColorMake(1, 0, 0, 1));
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
    { uint8_t ops[512] = {0}; p_set_rt rt = {0}; rt.n = 1; rt.color[0] = &other;
      op_hdr sh = {OP_SET_RT, 8 + sizeof(p_set_rt)}, eh = {OP_END, 8};
      memcpy(ops, &sh, 8); memcpy(ops + 8, &rt, sizeof(p_set_rt)); memcpy(ops + sh.size, &eh, 8); mtl_exec(ops); }
    CHECK(g_fb_tiled_bar == 0, "non-continued OP_SET_RT clears g_fb_tiled_bar");
    R.rt.n = 1; R.rt.color[0] = &source;
    // DM_NVN_FB_TILED=0 turns tiled reads off
    clear(MTLClearColorMake(1, 0, 0, 1));
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
    int saved_mode = g_fb_tiled_mode; g_fb_tiled_mode = 0;
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_fb_tseq != g_draw_seq, "DM_NVN_FB_TILED=0 disables tiled reads");
    g_fb_tiled_mode = saved_mode;
    // Plain varying_locn and unproven proj calls also read from the tile only under ORDER_FRAGMENTS_TILED
    fs->rf.fc_tiled = 0; fs->rf.fc_proj = 0; fs->rf.bf->fc_locn[0] = 4;
    clear(MTLClearColorMake(1, 0, 0, 1));
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_BIT);
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_fb_tseq != g_draw_seq, "plain varying_locn takes a snapshot without ORDER_FRAGMENTS_TILED");
    clear(MTLClearColorMake(1, 0, 0, 1));
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
    fb_prepare(pr);
    CHECK(g_fb_n == 0 && g_fb_tseq == g_draw_seq, "plain varying_locn reads the tile after ORDER_FRAGMENTS_TILED");
    fs->rf.fc_proj = 1;   // vs has scr_locn == 0 so scr_proof fails
    clear(MTLClearColorMake(1, 0, 0, 1));
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_BIT);
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_fb_tseq != g_draw_seq, "unproven proj takes a snapshot without ORDER_FRAGMENTS_TILED");
    clear(MTLClearColorMake(1, 0, 0, 1));
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
    fb_prepare(pr);
    CHECK(g_fb_n == 0 && g_fb_tseq == g_draw_seq, "unproven proj falls back to tile read after ORDER_FRAGMENTS_TILED");
    // OP_CLEAR_COLOR clears g_fb_tiled_bar
    { uint8_t ops[64] = {0}; p_clear_color cc = {.index = 0, .mask = 0xf, .rgba = {1, 0, 0, 1}};
      op_hdr ch = {OP_CLEAR_COLOR, 8 + sizeof(p_clear_color)}, eh = {OP_END, 8};
      memcpy(ops, &ch, 8); memcpy(ops + 8, &cc, sizeof(p_clear_color)); memcpy(ops + ch.size, &eh, 8); mtl_exec(ops); }
    CHECK(g_fb_tiled_bar == 0, "OP_CLEAR_COLOR clears g_fb_tiled_bar");
    fs->rf.fc_proj = 0; fs->rf.fc_tiled = 1; fs->rf.bf->fc_locn[0] = 0xfe;
    // Geometry stage refuses tiled reads
    clear(MTLClearColorMake(1, 0, 0, 1));
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
    pr->sh[4] = vs;
    fb_prepare(pr);
    pr->sh[4] = nil;
    CHECK(g_fb_n == 1 && g_fb_tseq != g_draw_seq, "geometry stage refuses tiled reads");
    // state_reset clears g_fb_tiled_bar
    exec_barrier(NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT);
    CHECK(g_fb_tiled_bar == 1, "tiled barrier set before state_reset");
    state_reset();
    CHECK(g_fb_tiled_bar == 0, "state_reset clears g_fb_tiled_bar");
    rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "tiled GPU submission completed");
    CHECK(!mtl_last_commit_error(), "tiled GPU submission has no error");
    int left = 1, right = 1;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) { const uint8_t *p = (const uint8_t *)result.contents + y * 256 + x * 4;
        if (x < 2) left &= p[0] == 255 && p[1] == 0 && p[2] == 0; else right &= p[0] == 0 && p[1] == 0 && p[2] == 255; }
    CHECK(left, "tiled read gives green where the earlier draw wrote green");
    CHECK(right, "tiled read gives cleared red elsewhere");
    printf("feedback tiled-barrier tile read: %s\n", before == failed ? "PASS" : "FAIL");
    mtl_tex_release(&source); mtl_tex_release(&other);
}
// A frame that snapshots more keys than the cache has entries, in several sizes (Tears of the Kingdom: 4-5 a frame), makes no texture once each size has one: a new key takes an entry
// whose texture has its format and size. Taking the entries in turn made one for nearly every snapshot (GitHub #931). Entries a later draw can still reuse are taken last
static void shape_case(void) {
    for (int i = 0; i < FB_CACHE_MAX; i++) { g_fbc[i] = (fb_cache_t){0}; } g_fbc_use = 0;
    static const NSUInteger size[5][2] = {{64, 32}, {32, 16}, {16, 8}, {64, 32}, {8, 4}};
    NSMutableSet *made = [NSMutableSet set]; int fresh, bad = 0;
    for (int frame = 0; frame < 6; frame++) {
        tex_bar();   // the game's barrier before each snapshot draw, as in Tears of the Kingdom's shrines
        for (int k = 0; k < 5; k++, tex_bar()) {
            g_draw_seq++;   // each snapshot a draw of its own: an entry handed to the current draw is not taken for another key
            fb_cache_t *e = fb_snap(1000 + frame * 5 + k, 0, 0, MTLPixelFormatRGBA8Unorm, size[k][0], size[k][1], 0, &fresh);
            bad += !e || !fresh || e->snap.width != size[k][0] || e->snap.height != size[k][1];
            if (e) [made addObject:[NSValue valueWithPointer:(__bridge void *)e->snap]];
        }
    }
    CHECK(!bad, "every new key gets a texture of its size");
    CHECK(made.count == 4, "30 snapshots of 4 sizes over 6 frames make one texture per size, not one each");
    g_draw_seq++; fb_cache_t *a = fb_snap(1, 0, 0, MTLPixelFormatRGBA8Unorm, 64, 32, 0, &fresh);
    g_draw_seq++; fb_cache_t *b = fb_snap(2, 0, 0, MTLPixelFormatRGBA8Unorm, 64, 32, 0, &fresh);
    CHECK(a != b, "a live snapshot is not taken for another key while a stale entry is free");
    fb_cache_t *a2 = fb_snap(1, 0, 0, MTLPixelFormatRGBA8Unorm, 64, 32, 0, &fresh);
    CHECK(a2 == a && !fresh, "the live snapshot is reused until the next barrier");
    for (int i = 0; i < FB_CACHE_MAX; i++) { g_fbc[i] = (fb_cache_t){0}; } g_fbc_use = 0;
}
// One draw samples two attachments of one format and size while every snapshot entry is live (FB_CACHE_MAX keys since the last barrier, in this submission) and only one entry has that shape:
// the first attachment's, cached from an earlier draw or copied for this one. Each binding must get a snapshot of its own; the second key took the first one's entry and copied its
// attachment over it, so both bindings sampled the second attachment (PR #813)
static void same_draw_case(int cached_first) {
    int before = failed, tid = 760 + cached_first * 2, fresh;
    for (int i = 0; i < FB_CACHE_MAX; i++) { g_fbc[i] = (fb_cache_t){0}; } g_fbc_use = 0;
    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs; fs->stage = 1; strcpy(fs->key, "fedcba9876543210");
    fs->rf.nb = 2; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2D}; fs->rf.b[1] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=1, .aid=1, .dtt=MTLTextureType2D};
    tex_t a, b; id<MTLTexture> ta = target(&a, 99850 + cached_first * 2), tb = target(&b, 99851 + cached_first * 2);
    mtl_reg_tex(tid, &a, NULL); mtl_reg_tex(tid + 1, &b, NULL);
    id<MTLBuffer> result = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared]; res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1;
    R.rt.color[0] = &a; clear(MTLClearColorMake(1, 0, 0, 1)); rp_end();
    R.rt.color[0] = &b; clear(MTLClearColorMake(0, 1, 0, 1)); rp_end();
    for (int i = 0; i < FB_CACHE_MAX; i++) {   // earlier draws of this submission: the first attachment's snapshot (or another key's of its shape), then other shapes
        g_draw_seq++;
        fb_cache_t *e = fb_snap(i == 0 && cached_first ? a.serial : 5000 + (uint64_t)i, 0, 0, ta.pixelFormat, 4 + (NSUInteger)i, 4, 0, &fresh);
        CHECK(e && fresh, "an earlier draw takes a snapshot entry");
        if (e && i == 0 && cached_first) enc_b_copy_texture(blit(), ta, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), e->snap, 0, 0, MTLOriginMake(0, 0, 0));
    }
    R.rt.n = 2; R.rt.color[0] = &a; R.rt.color[1] = &b; S.tex[1][0] = tid; S.tex[1][1] = tid + 1; S.chmask.mask = 0xffffffffu;
    uint64_t copies = g_fb_count;
    fb_prepare(pr);
    CHECK(g_fb_n == 2 && g_fb_src[0] == ta && g_fb_src[1] == tb, "the draw samples snapshots of both attachments");
    CHECK(g_fb_count == copies + 2 - (uint64_t)cached_first, cached_first ? "the cached snapshot is reused and the other copied" : "both are copied");
    CHECK(g_fb_n == 2 && g_fb_use[0] != g_fb_use[1], "each attachment gets a snapshot of its own");
    if (g_fb_n == 2) { readback(g_fb_use[0], result, 0); readback(g_fb_use[1], result, 1024); }
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "GPU submission completed");
    CHECK(!mtl_last_commit_error(), "GPU submission has no error");
    pixels(result, 0, (const uint8_t[]){255, 0, 0, 255}, "the first attachment's snapshot holds its red");
    pixels(result, 1024, (const uint8_t[]){0, 255, 0, 255}, "the second attachment's snapshot holds its green");
    printf("feedback snapshots of one draw (%s first): %s\n", cached_first ? "cached" : "fresh", before == failed ? "PASS" : "FAIL");
    mtl_tex_release(&a); mtl_tex_release(&b);
    for (int i = 0; i < FB_CACHE_MAX; i++) { g_fbc[i] = (fb_cache_t){0}; } g_fbc_use = 0;
}
// A pool shader may name any registered texture, the depth attachment too, so it counts as reading the attachment (and a later draw writing depth ends the pass) only once a shader has read that
// texture through a pool, under whichever object: Ocarina of Time keeps its depth textures in the pool every material shader reads, and read none of them there, at about 100 extra passes a frame
static void pool_depth_case(void) {
    tex_t colour, depth, same, other;
    target(&colour, 99800);
    depth = (tex_t){.magic=MAGIC('T','E','X',0), .serial=99801};
    depth.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_DEPTH32F, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    id<MTLTexture> dt = [g_dev newTextureWithDescriptor:tex_desc(&depth, 0)]; res_add(dt); mtl_tex_init(&depth); serial_put(depth.serial, dt);
    static pool_t pool; depth.pool = &pool; depth.off = 0x1000;
    same = depth; same.serial = 99802; same.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;   // a second object over the same storage, one Metal texture (alias_key)
    other = depth; other.serial = 99803; other.off = 0x2000;
    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs; fs->rf.pool = 1; fs->rf.bindless = 1;
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour; R.rt.depth = &depth; S.ds.dt = S.ds.dw = 1;
    clear(MTLClearColorMake(0, 0, 0, 1));
    fb_prepare(pr); fb_prepare(pr);
    CHECK(g_enc, "a pool shader that has read no depth texture leaves the pass open");
    mtl_reg_tex(710, &other, NULL); pool_ds_note(710);
    fb_prepare(pr); fb_prepare(pr);
    CHECK(g_enc, "nor does reading another depth texture end it");
    CHECK(pool_ds_read(&other) && !pool_ds_read(&depth), "the set answers for the texture read");
    mtl_reg_tex(711, &same, NULL); pool_ds_note(711);
    CHECK(pool_ds_read(&depth), "another object over the same storage counts as the attachment");
    fb_prepare(pr);
    CHECK(g_enc && g_fb_dread, "a draw that may read it marks the pass");
    fb_prepare(pr);
    CHECK(!g_enc, "and the next draw writing depth ends it, as a tile-based store would show it the write");
    rp_end(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "that submission completed");
}
static void pool_depth_snapshot_case(void) {
    id<MTLBuffer> result = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared];
    CHECK(result != nil, "pool feedback readback buffer allocates");
    if (!result) return;
    tex_t colour, depth, unrelated;
    target(&colour, 99810);
    depth = (tex_t){.magic=MAGIC('T','E','X',0), .serial=99811, .mem=(uint8_t *)g_ubo_words,
        .d={.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_DEPTH32F_STENCIL8, .width=4, .height=4, .depth=1, .levels=1, .samples=1}};
    id<MTLTexture> original = [g_dev newTextureWithDescriptor:tex_desc(&depth, 0)];
    CHECK(original != nil, "pool feedback depth/stencil attachment allocates");
    if (!original) return;
    res_add(original); mtl_tex_init(&depth); serial_put(depth.serial, original);
    tex_t alias = depth; alias.serial++;
    serial_put(alias.serial, original);
    id<MTLTexture> other = target(&unrelated, 99813); unrelated.mem = (uint8_t *)g_ubo_words; unrelated.off = 4096;
    tex_t old = depth; old.serial = 99814;
    id<MTLTexture> previous = [g_dev newTextureWithDescriptor:tex_desc(&old, 0)];
    CHECK(previous != nil, "the previous lifetime of the depth texture allocates separately");
    res_add(previous); mtl_tex_init(&old); serial_put(old.serial, previous);
    const view_t stencil = {.set_dsmode=1, .dsmode=NVN_TEXTURE_DEPTH_STENCIL_MODE_STENCIL};
    mtl_reg_tex(712, &depth, NULL);
    mtl_reg_tex(713, &alias, &stencil);
    mtl_reg_tex(714, &unrelated, NULL);
    mtl_reg_tex(715, &old, NULL);
    pool_ds_note(712);
    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs;
    fs->rf.pool = fs->rf.bindless = 1; fs->rf.nb = 2;
    fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEXP, .dtt=MTLTextureType2D, .dpf=NVN_DPF_FLOAT};
    fs->rf.b[1] = (nvn_rbind){.kind=NVN_RB_TEXP, .dtt=MTLTextureTypeCube, .dpf=NVN_DPF_FLOAT};
    const nvn_rbind *binding = &fs->rf.b[0];
    res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    g_fb_pass = UINT64_MAX;
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour; R.rt.depth = &depth;
    S.ds.dt = S.ds.dw = 1;
    R.clear_d = 1; R.cd = 0.375;
    fb_prepare(pr);
    id<MTLBuffer> first = fb_pool_table(binding);
    id<MTLTexture> snap = g_fb_pool_snapshot;
    CHECK(first && !g_enc && g_fb_pool_copied, "the pending depth clear lands before copying the pool attachment");
    CHECK(!fb_pool_table(&fs->rf.b[1]) && !g_fb_dread, "a cube table neither needs replacement nor prevents a 2D depth snapshot");
    if (first) {
        const uint64_t *rid = (const uint64_t *)((const uint8_t *)first.contents + DMSH_POOL_HEAD);
        id<MTLTexture> view = g_fb_pool_views[@(g_treg[713].view_rid)];
        CHECK(rid[712] == snap.gpuResourceID._impl && snap != original, "pool depth uses the copied attachment");
        CHECK(view.pixelFormat == MTLPixelFormatX32_Stencil8 && view.parentTexture == snap && rid[713] == view.gpuResourceID._impl,
              "an aliased stencil view uses the stencil plane of the same copy");
        CHECK(rid[714] == other.gpuResourceID._impl, "other textures still use their original pool entries");
        CHECK(rid[715] == previous.gpuResourceID._impl, "a separate allocation with the same guest description keeps its pool entry");
        blit_barrier();
        enc_b_copy_texture_buffer_opt(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), result, 0, 256, 1024,
            MTLBlitOptionDepthFromDepthStencil);
    }
    clear(MTLClearColorMake(0, 0, 0, 1));
    fb_prepare(pr); fb_prepare(pr);
    CHECK(g_enc && first && fb_pool_table(binding) == first && !g_fb_dread, "consecutive depth-writing draws reuse the copied table in one pass");
    rp_end();
    // Ordering-only barrier (0x3) does not advance g_fb_bar; a cache-invalidating barrier with no depth write reuses the snapshot without copying.
    uint64_t bar0 = g_fb_bar, tbar0 = g_fb_tex_bar;
    exec_barrier(NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_FRAGMENTS_BIT);
    CHECK(g_fb_bar == bar0 && g_fb_tex_bar == tbar0, "ordering-only (0x3) barrier does not advance g_fb_bar or g_fb_tex_bar");
    g_fb_pool_snap_dw_seq = g_fb_pool_dw_seq;   // simulate clean depth (no depth write since last snapshot)
    uint64_t enc0 = g_cm_enc;
    tex_bar();
    fb_prepare(pr);
    CHECK(g_cm_enc == enc0 && g_fb_pool_copied && g_fb_pool_bar == g_fb_tex_bar, "barrier without depth write skips redundant pool depth snapshot copy");
    R.clear_d = 1; R.cd = 0.75;
    tex_bar();
    fb_prepare(pr);
    CHECK(first && fb_pool_table(binding) == first && g_fb_pool_copied, "the next barrier refreshes the depth snapshot in the same immutable pool table");
    if (snap) {
        blit_barrier();
        enc_b_copy_texture_buffer_opt(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), result, 1024, 256, 1024,
            MTLBlitOptionDepthFromDepthStencil);
    }
    R.rt.depth = NULL;
    fb_prepare(pr);
    CHECK(!fb_pool_table(binding), "the pool binding is restored when the attachment changes");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the two pool copies complete under Metal validation");
    int exact = 1;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) {
        const float *row = (const float *)((const uint8_t *)result.contents + y * 256);
        exact &= row[x] == 0.375f && row[256 + x] == 0.75f;
    }
    CHECK(exact, "the pool copy holds the depth visible at each barrier");
    mtl_tex_release(&colour); mtl_tex_release(&depth); mtl_tex_release(&alias); mtl_tex_release(&unrelated); mtl_tex_release(&old);
}
// A replaced pool table comes back only once the submission that may read it has completed, and only at its own size; the readback cache makes room with its oldest buffers instead of turning new sizes away
static void reuse_tables_case(void) {
    uint64_t made0 = g_pool_made, reused0 = g_pool_reused;
    id<MTLBuffer> a = pool_table_take(1000);
    CHECK(a && a.length == 0x10000 && g_pool_made == made0 + 1, "a new table, its size rounded up to 64 KB");
    pool_table_give(a, -1, 0);
    id<MTLBuffer> b = pool_table_take(1000);
    CHECK(b != a && g_pool_made == made0 + 2, "not while the submission that may read it runs");
    // Advance the fence through a real submission rather than writing g_done = g_fence + 1: an async feedback handler
    // from an earlier submission could otherwise read that fake g_done and permanently raise g_ev.signaledValue past g_fence.
    mtl_sub_begin();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the submission that may read the table completes");
    id<MTLBuffer> c = pool_table_take(1000);
    CHECK(c == a && g_pool_reused == reused0 + 1, "the same buffer once its fence has passed");
    id<MTLBuffer> d = pool_table_take(0x10001);
    CHECK(d != a && d.length == 0x20000, "a larger table is its own buffer");
    pool_table_give(b, -1, 0); pool_table_give(c, -1, 0); pool_table_give(d, -1, 0);
}
// A cut with earlier work up to cut_busy_limit() stays a boundary for the game's timestamps and does not commit until the GPU has room (read from g_q4's shared event, not stale
// commit feedback); a report after it takes that boundary's time. With the encode thread on, the segment is split on the submit thread and held on the encode thread until the GPU has room
static void cut_boundary_case(void) {
    tex_t colour; target(&colour, 99810);
    id<MTLBuffer> rep = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared]; res_add(rep);
    CHECK(ts_on(), "segment mode has a timestamp heap");
    rec_drain();
    for (int i = 0; i < 20000 && (atomic_load(&g_seg_inflight) || atomic_load(&g_rx_fly)); i++) usleep(100);
    for (int i = 0; i < 20000 && rx_inflight(); i++) usleep(100);
    int lim = cut_busy_limit();
    if (!rec_on() || !rx_merge_on()) {
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour;
        clear(MTLClearColorMake(0, 0, 0, 1)); rp_end();
        id cb0 = g_cb;
        mtl_sub_counter((uint64_t)rep.contents, 0x10);
        if (lim > 0) {
            atomic_fetch_add(&g_rx_busy_hold, lim);
            g_stat_draw += (uint64_t)cut_draws(); sub_cut();
            CHECK(g_cb == cb0 && g_seg == 1, "at the busy limit: a boundary, no commit");
            CHECK(g_sclk && g_sclk->nb == 2, "and its timestamp slot");
            clear(MTLClearColorMake(0, 1, 0, 1)); rp_end();
            mtl_sub_counter((uint64_t)rep.contents + 16, 0x10);
            atomic_fetch_sub(&g_rx_busy_hold, 1);   // now lim - 1 in flight: room for a commit
            atomic_fetch_add(&g_seg_inflight, 1);   // stale feedback must not block the shared-event check
            g_stat_draw += (uint64_t)cut_draws(); sub_cut();
            atomic_fetch_sub(&g_seg_inflight, 1);
            CHECK(g_cb != cb0 && g_seg == 2, "below the busy limit: a commit (shared event, not stale feedback)");
            if (lim > 1) atomic_fetch_sub(&g_rx_busy_hold, lim - 1);
        } else {
            atomic_fetch_add(&g_rx_busy_hold, 1);
            g_stat_draw += (uint64_t)cut_draws(); sub_cut();
            CHECK(g_cb != cb0 && g_seg == 1, "with DM_NVN_CUT_BUSY=0: a commit even while busy");
            clear(MTLClearColorMake(0, 1, 0, 1)); rp_end();
            mtl_sub_counter((uint64_t)rep.contents + 16, 0x10);
            atomic_fetch_sub(&g_rx_busy_hold, 1);
        }
        clear(MTLClearColorMake(0, 0, 1, 1)); rp_end();
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the segments completed");
        uint64_t r0[2], r1[2]; memcpy(r0, rep.contents, 16); memcpy(r1, (uint8_t *)rep.contents + 16, 16);
        CHECK(r0[1] && r1[1] > r0[1], "two reports across a boundary read two times");
        return;
    }
    // Encode thread with submission merging: sub_cut splits the recorded CB and the encode thread holds it while rx_inflight() >= lim, flushing on RO_END once room opens
    uint64_t cbs0 = g_rx_cbs;
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour;
    clear(MTLClearColorMake(0, 0, 0, 1)); rp_end();
    mtl_sub_counter((uint64_t)rep.contents, 0x10);
    if (lim > 0) {
        __block int held_after_cut = -1, held_after_end = -1;
        __block uint64_t cbs_after_cut = ~0ull, cbs_after_end = ~0ull;
        dispatch_semaphore_t gate = dispatch_semaphore_create(0);
        atomic_fetch_add(&g_rx_busy_hold, lim);
        rec_cb_block(g_cb, ^(id<MTL4CommandBuffer> cb) { (void)cb; dispatch_semaphore_wait(gate, DISPATCH_TIME_FOREVER); });
        g_stat_draw += (uint64_t)cut_draws(); sub_cut();
        rec_cb_block(g_cb, ^(id<MTL4CommandBuffer> cb) { (void)cb; held_after_cut = atomic_load(&g_rx_held); cbs_after_cut = g_rx_cbs; atomic_fetch_sub(&g_rx_busy_hold, 1); });
        clear(MTLClearColorMake(0, 1, 0, 1)); rp_end();
        rec_cb_block(g_cb, ^(id<MTL4CommandBuffer> cb) { (void)cb; held_after_end = atomic_load(&g_rx_held); cbs_after_end = g_rx_cbs; });
        mtl_sub_counter((uint64_t)rep.contents + 16, 0x10);
        clear(MTLClearColorMake(0, 0, 1, 1)); rp_end();
        uint64_t f = mtl_sub_commit();
        dispatch_semaphore_signal(gate);
        CHECK(mtl_wait(f, 5000000000ull), "the encode-thread segments completed");
        rec_drain();
        if (lim > 1) atomic_fetch_sub(&g_rx_busy_hold, lim - 1);
        CHECK(held_after_cut == 1 && cbs_after_cut == cbs0, "encode thread: segment at busy limit is held, not committed");
        CHECK(cbs_after_end == cbs0 + 1 && held_after_end == 0, "encode thread: held segment flushes at the next RO_END once GPU has room");
    } else {
        __block uint64_t cbs_after_cut = ~0ull;
        atomic_fetch_add(&g_rx_busy_hold, 1);
        g_stat_draw += (uint64_t)cut_draws(); sub_cut();
        rec_cb_block(g_cb, ^(id<MTL4CommandBuffer> cb) { (void)cb; cbs_after_cut = g_rx_cbs; });
        clear(MTLClearColorMake(0, 1, 0, 1)); rp_end();
        mtl_sub_counter((uint64_t)rep.contents + 16, 0x10);
        clear(MTLClearColorMake(0, 0, 1, 1)); rp_end();
        uint64_t f = mtl_sub_commit();
        CHECK(mtl_wait(f, 5000000000ull), "the encode-thread segments completed");
        rec_drain();
        atomic_fetch_sub(&g_rx_busy_hold, 1);
        CHECK(cbs_after_cut == cbs0 + 1, "encode thread with DM_NVN_CUT_BUSY=0: segment commits immediately");
    }
    uint64_t r0[2], r1[2]; memcpy(r0, rep.contents, 16); memcpy(r1, (uint8_t *)rep.contents + 16, 16);
    CHECK(r0[1] && r1[1] > r0[1], "encode thread: two reports across a segment boundary read two times");
}

// ReportValue writes a 16-byte NVNcounterData { (uint64_t)value, timestamp } (matching NVN sdk's
// SET_REPORT_SEMAPHORE_D = 0x0000f002). A pre-work report before the first encoder takes the
// segment-start boundary, so bracketing GPU work in an uncut submission measures non-zero GPU
// time, while an empty submission reads zero elapsed time.
static void report_value_bracket_case(void) {
    tex_t colour; target(&colour, 99815);
    id<MTLBuffer> rep = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared]; res_add(rep);
    memset(rep.contents, 0xff, 64);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour;
    mtl_sub_report_value((uint64_t)rep.contents, 0);
    clear(MTLClearColorMake(0.25, 0.5, 0.75, 1)); rp_end();
    mtl_sub_report_value((uint64_t)rep.contents + 16, 0x10);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "report_value bracket submission completed");
    uint64_t r0[2], r1[2]; memcpy(r0, rep.contents, 16); memcpy(r1, (uint8_t *)rep.contents + 16, 16);
    CHECK(r0[0] == 0 && r1[0] == 0x10, "ReportValue writes zero-extended 64-bit value (clearing upper 32 bits)");
    CHECK(r0[1] && r1[1] > r0[1], "ReportValue before and after GPU work in one uncut submission reads start and end timestamps");

    memset(rep.contents, 0xff, 64);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    mtl_sub_report_value((uint64_t)rep.contents, 1);
    mtl_sub_report_value((uint64_t)rep.contents + 16, 2);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "empty report_value submission completed");
    memcpy(r0, rep.contents, 16); memcpy(r1, (uint8_t *)rep.contents + 16, 16);
    CHECK(r0[0] == 1 && r1[0] == 2 && r0[1] && r1[1] == r0[1], "ReportValue pair with no GPU work in between reads equal timestamps");
}

// With Metal encoding on its own thread, submissions that reach it while the GPU still runs an earlier command buffer are held and go to the queue in one commit call (nvn_rec.h,
// held submissions): their notes and signals follow it, and each one's reports still read its own part of the GPU time. Anything else for the queue recorded inside a later
// submission (an upload batch, here a queue block) goes after the held ones and before that submission's own command buffer, as when each was committed on its own: the first
// version continued the next submission in the held command buffer, and an upload recorded inside it went to the GPU after the draws recorded before it. The encode thread is held
// by a queue block until the submissions are recorded, and "an earlier command buffer runs" is the counter raised by hand
static void merge_case(void) {
    if (!rec_on()) return;
    tex_t colour; target(&colour, 99820);
    id<MTLBuffer> rep = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared]; res_add(rep);
    int hold_lim = (int)rx_hold_limit();
    rec_drain(); for (int i = 0; i < 20000 && (atomic_load(&g_rx_fly) || atomic_load(&g_seg_inflight)); i++) usleep(100);
    uint64_t cbs0 = g_rx_cbs, merged0 = g_rx_merged;
    dispatch_semaphore_t gate = dispatch_semaphore_create(0);
    atomic_fetch_add(&g_rx_busy_hold, hold_lim);
    rec_queue_block(^{ dispatch_semaphore_wait(gate, DISPATCH_TIME_FOREVER); }); rec_publish();
    uint64_t f[3];
    for (int k = 0; k < 3; k++) {
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour;
        clear(MTLClearColorMake(k == 0, k == 1, k == 2, 1)); rp_end();
        mtl_sub_counter((uint64_t)rep.contents + 16 * (uint64_t)k, 0);   // a timestamp at the end of its (only) segment: its command buffer's end, or its own part of a shared one
        f[k] = mtl_sub_commit();
    }
    dispatch_semaphore_signal(gate);
    // (polled, not waited for: a waiter that wakes on the queue's signal completes the records itself, with its own clock for every report: post_early)
    for (int i = 0; i < 50000 && g_done < f[2]; i++) usleep(100);
    CHECK(g_done >= f[2], "three submissions behind running work complete");
    atomic_fetch_sub(&g_rx_busy_hold, hold_lim);
    rec_drain();
    CHECK(g_rx_merged - merged0 == 3 && g_rx_cbs - cbs0 == 1, "they went to the queue in one commit");
    CHECK(atomic_load(&g_sub_cmt) >= f[2], "their commit notes are passed");
    uint64_t r[3][2]; memcpy(r, rep.contents, sizeof r);
    CHECK(r[0][1] && r[1][1] >= r[0][1] && r[2][1] >= r[1][1] && r[2][1] > r[0][1], "each one's report reads its own end, not the shared command buffer's");
    // a queue operation recorded inside the next submission, after its first pass: the held submission goes to the queue before it, and that submission's own command buffer,
    // which holds the pass, after it (an upload batch flushed in the middle of a submission is committed before the draws it serves, wherever in the submission they were recorded)
    rec_drain(); for (int i = 0; i < 20000 && (atomic_load(&g_rx_fly) || atomic_load(&g_seg_inflight)); i++) usleep(100);
    cbs0 = g_rx_cbs; merged0 = g_rx_merged; __block uint64_t held_at_block = ~0ull; __block int pend_at_block = -1, nb_at_block = -1;
    atomic_fetch_add(&g_rx_busy_hold, hold_lim);
    rec_queue_block(^{ dispatch_semaphore_wait(gate, DISPATCH_TIME_FOREVER); }); rec_publish();
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour; clear(MTLClearColorMake(1, 1, 0, 1)); rp_end(); uint64_t fa = mtl_sub_commit();
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour; clear(MTLClearColorMake(0, 1, 1, 1)); rp_end();
    rec_queue_block(^{ held_at_block = g_rx_cbs; pend_at_block = g_rx_npend; nb_at_block = g_rx_last_nb; }); rec_publish();
    clear(MTLClearColorMake(1, 0, 1, 1)); rp_end(); uint64_t fb2 = mtl_sub_commit();
    dispatch_semaphore_signal(gate);
    CHECK(mtl_wait(fb2, 5000000000ull), "the submissions around a queue operation complete");
    rec_drain();
    atomic_fetch_sub(&g_rx_busy_hold, hold_lim);
    CHECK(pend_at_block == 0 && held_at_block == cbs0 + 1 && g_rx_merged - merged0 >= 1 && fa < fb2, "the held submission was committed before the queue operation ran");
    CHECK(nb_at_block == 1, "and alone: the next submission's pass recorded before the queue operation was not in that commit");
    // the GPU has run out of work but the commit feedback has not reported it yet (its count held up here): the next submission is not held, as the GPU is read through the
    // encode thread's event
    rec_drain(); for (int i = 0; i < 20000 && (atomic_load(&g_rx_fly) || atomic_load(&g_seg_inflight)); i++) usleep(100);
    for (int i = 0; i < 20000 && rx_inflight(); i++) usleep(100);
    cbs0 = g_rx_cbs; merged0 = g_rx_merged;
    atomic_fetch_add(&g_rx_fly, hold_lim);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour; clear(MTLClearColorMake(0, 0, 1, 1)); rp_end(); uint64_t fi = mtl_sub_commit();
    for (int i = 0; i < 50000 && g_done < fi; i++) usleep(100);   // (polled: a drain would send it at once either way)
    CHECK(g_done >= fi, "a submission after the GPU's work ended completes");
    atomic_fetch_sub(&g_rx_fly, hold_lim);
    CHECK(g_rx_merged == merged0 && g_rx_cbs == cbs0 + 1, "the GPU is idle before its feedback reports it: the submission went at once, not held");
    // A blocking mtl_wait on a held final submission wakes the encode thread's idle wait (rec_wake_for_fence) instead of sitting 450 us while the waiter blocks,
    // while still letting queued submissions before it merge into one commit
    rec_drain(); for (int i = 0; i < 20000 && (atomic_load(&g_rx_fly) || atomic_load(&g_seg_inflight)); i++) usleep(100);
    for (int i = 0; i < 20000 && rx_inflight(); i++) usleep(100);
    cbs0 = g_rx_cbs; merged0 = g_rx_merged;
    atomic_fetch_add(&g_rx_busy_hold, hold_lim);
    rec_queue_block(^{ dispatch_semaphore_wait(gate, DISPATCH_TIME_FOREVER); }); rec_publish();
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour; clear(MTLClearColorMake(1, 0, 0, 1)); rp_end();
    mtl_sub_commit();
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour; clear(MTLClearColorMake(1, 1, 1, 1)); rp_end();
    uint64_t fw = mtl_sub_commit();
    rec_wake_for_fence(fw);
    dispatch_semaphore_signal(gate);
    CHECK(mtl_wait(fw, 5000000000ull), "blocking mtl_wait completes merged final submission behind busy GPU");
    rec_drain();
    atomic_fetch_sub(&g_rx_busy_hold, hold_lim);
    CHECK(g_rx_merged - merged0 == 2 && g_rx_cbs == cbs0 + 1 && atomic_load(&g_rx_need_fence) >= fw, "blocking waiter keeps queued submissions merged in one commit and wakes flush");
    CHECK(atomic_load(&g_rx_queued) == 0, "merged commits clear g_rx_queued");
}

// Under Metal encoding on its own thread, pass_split_try() must count main command buffers already queued to the encode thread
// (g_rx_queued), not only commits that have reached g_q4 (rx_inflight()): otherwise draw 512 sees rx_inflight() == 0 before
// the encode thread has committed split #1 and blindly triggers a second pass split.
static void pass_split_queued_case(void) {
    if (!rec_on()) return;
    tex_t colour; target(&colour, 99830);
    rec_drain();
    for (int i = 0; i < 20000 && (atomic_load(&g_seg_inflight) || atomic_load(&g_rx_fly)); i++) usleep(100);
    for (int i = 0; i < 20000 && rx_work_pending(); i++) usleep(100);
    CHECK(atomic_load(&g_rx_queued) == 0, "pass split: no main commits queued at start");
    uint64_t splits0 = g_pass_splits;
    int step = pass_split_draws();
    if (step < cut_draws()) step = cut_draws();
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    g_setrt_n++;
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour;
    // Gate the encode thread inside the first segment so RO_COMMIT stays queued in the ring buffer with rx_inflight() == 0.
    dispatch_semaphore_t gate = dispatch_semaphore_create(0);
    rec_cb_block(g_cb, ^(id<MTL4CommandBuffer> cb) { (void)cb; dispatch_semaphore_wait(gate, DISPATCH_TIME_FOREVER); });
    clear(MTLClearColorMake(1, 0, 0, 1));
    g_stat_draw += (uint64_t)step;
    pass_split_try();
    CHECK(g_pass_splits == splits0 + 1 && g_split_n == 1 && !g_enc, "pass split: first split fires while GPU is idle");
    CHECK(atomic_load(&g_rx_queued) == 1 && rx_inflight() == 0 && rx_work_pending(), "pass split: first split stays counted as queued before encode thread commits it");
    // Reopen the same NVN pass (g_setrt_n unchanged) and reach the next split threshold while split #1 is still queued on the encode thread.
    clear(MTLClearColorMake(0, 1, 0, 1));
    g_stat_draw += (uint64_t)step;
    pass_split_try();
    CHECK(g_pass_splits == splits0 + 1 && g_split_n == 1 && g_enc != nil, "pass split: second split does not fire while split #1 is still queued on the encode thread");
    // Release split #1, wait for it to commit and complete on the GPU, then verify a second split fires once the GPU is genuinely idle again.
    dispatch_semaphore_signal(gate);
    for (int i = 0; i < 50000 && rx_work_pending(); i++) usleep(100);
    CHECK(!rx_work_pending() && atomic_load(&g_rx_queued) == 0, "pass split: queued count clears once split #1 commits and completes");
    pass_split_try();
    CHECK(g_pass_splits == splits0 + 2 && g_split_n == 2 && !g_enc, "pass split: second split fires once split #1 has drained and GPU is idle again");
    clear(MTLClearColorMake(0, 0, 1, 1)); rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "pass split: submission completes");
    rec_drain();
    CHECK(atomic_load(&g_rx_queued) == 0, "pass split: queued count returns to zero after submission");
    mtl_tex_release(&colour);
}

// Output-mapping-only fixture (no rewritable sample): main0 writes magenta to color(0); main0_f remaps
// that output through OM_0_k. Specialized with OM_0_1, attachment 1 is magenta and attachment 0 stays the clear colour.
static void om_case(const char *dir) {
    int before = failed; NSString *d = @(dir);
    NSData *oj = [NSData dataWithContentsOfFile:[d stringByAppendingPathComponent:@"om.json"]];
    NSDictionary *facts = oj ? [NSJSONSerialization JSONObjectWithData:oj options:0 error:nil] : nil;
    NSArray *calls = facts[@"calls"], *outputs = facts[@"outputs"];
    CHECK(facts && calls.count == 0 && outputs.count == 1, "the om-only fixture has no samples and one colour output");
    NSError *e = nil;
    id<MTLLibrary> bfl = lib_from_file([d stringByAppendingPathComponent:@"fedcba9876543212_bf.metallib"], &e);
    CHECK(bfl && [bfl.functionNames containsObject:@"main0_f"], "the folded om-only library exposes main0_f");
    if (!bfl) { printf("feedback output-mapping-only: %s\n", before == failed ? "PASS" : "FAIL"); return; }
    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
    bool no = false;
    for (int k = 0; k < 8; k++) {
        [cv setConstantValue:&no type:MTLDataTypeBool atIndex:32 + k];
        bool om = (k == 1);
        [cv setConstantValue:&om type:MTLDataTypeBool atIndex:64 + k];
    }
    id<MTLFunction> ff = [bfl newFunctionWithName:@"main0_f" constantValues:cv error:&e];
    CHECK(ff != nil, "main0_f specializes with OM_0_1");
    if (!ff) { fprintf(stderr, "om specialize: %s\n", e.localizedDescription.UTF8String); printf("feedback output-mapping-only: FAIL\n"); return; }
    id<MTLLibrary> vl = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint i[[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        options:nil error:&e];
    CHECK(vl != nil, "the om-only vertex shader compiles");
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [vl newFunctionWithName:@"v"]; pd.fragmentFunction = ff;
    pd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    pd.colorAttachments[1].pixelFormat = MTLPixelFormatRGBA8Unorm;
    id<MTLRenderPipelineState> ps = vl ? [g_dev newRenderPipelineStateWithDescriptor:pd error:&e] : nil;
    CHECK(ps != nil, "the om-only remap pipeline compiles");
    if (!ps) { fprintf(stderr, "om pipeline: %s\n", e.localizedDescription.UTF8String); printf("feedback output-mapping-only: FAIL\n"); return; }
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    td.storageMode = MTLStorageModeShared;
    id<MTLTexture> t0 = [g_dev newTextureWithDescriptor:td], t1 = [g_dev newTextureWithDescriptor:td];
    id<MTLCommandQueue> q = [g_dev newCommandQueue];
    id<MTLCommandBuffer> cb = [q commandBuffer];
    MTLRenderPassDescriptor *rpd = [MTLRenderPassDescriptor renderPassDescriptor];
    rpd.colorAttachments[0].texture = t0; rpd.colorAttachments[0].loadAction = MTLLoadActionClear; rpd.colorAttachments[0].storeAction = MTLStoreActionStore;
    rpd.colorAttachments[0].clearColor = MTLClearColorMake(0, 1, 0, 1);
    rpd.colorAttachments[1].texture = t1; rpd.colorAttachments[1].loadAction = MTLLoadActionClear; rpd.colorAttachments[1].storeAction = MTLStoreActionStore;
    rpd.colorAttachments[1].clearColor = MTLClearColorMake(0, 1, 0, 1);
    id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rpd];
    [enc setRenderPipelineState:ps];
    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [enc endEncoding];
    [cb commit]; [cb waitUntilCompleted];
    CHECK(cb.error == nil, "om-only GPU submission has no error");
    uint8_t px0[64], px1[64];
    [t0 getBytes:px0 bytesPerRow:16 fromRegion:MTLRegionMake2D(0, 0, 4, 4) mipmapLevel:0];
    [t1 getBytes:px1 bytesPerRow:16 fromRegion:MTLRegionMake2D(0, 0, 4, 4) mipmapLevel:0];
    int att0 = 1, att1 = 1;
    for (int i = 0; i < 16; i++) {
        const uint8_t *a = px0 + i * 4, *b = px1 + i * 4;
        att0 &= a[0] == 0 && a[1] == 255 && a[2] == 0 && a[3] == 255;
        att1 &= b[0] == 255 && b[1] == 0 && b[2] == 255 && b[3] == 255;
    }
    CHECK(att0, "attachment 0 stays the clear green; output 0 did not write there");
    CHECK(att1, "attachment 1 is magenta: OM_0_1 moved colour 0");
    printf("feedback output-mapping-only: %s\n", before == failed ? "PASS" : "FAIL");
}
// A draw that writes depth and samples its own depth attachment through a bound slot reads a copy taken after its pass ends (fb_depth_snap), reused without ending the pass until the
// game's next barrier; a draw that leaves depth alone reads the attachment directly, as before. Only serials matter to the rule, as in reuse_case: the stand-in depth texture is RGBA8,
// filled from the CPU
static void depth_snap_case(NvProg *pr) {
    int before = failed; NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = 0;
    tex_t output, depth; target(&output, 99920); id<MTLTexture> dtex = target(&depth, 99921); mtl_reg_tex(652, &depth, NULL);
    uint8_t px[64]; for (int i = 0; i < 16; i++) { px[4 * i] = 10; px[4 * i + 1] = 20; px[4 * i + 2] = 30; px[4 * i + 3] = 40; }
    [dtex replaceRegion:MTLRegionMake2D(0, 0, 4, 4) mipmapLevel:0 withBytes:px bytesPerRow:16];
    id<MTLBuffer> result = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared]; res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &output; S.tex[1][0] = 652; S.chmask.mask = 0xffffffffu; S.ds.dt = 1; S.ds.dw = 1;
    clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth;
    uint64_t copies = g_fb_dsnaps;
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 1 && g_fb_use[0] && g_fb_use[0] != dtex && g_fb_dsnaps == copies + 1, "a draw that writes depth and samples it reads a copy, taken after its pass ends");
    CHECK(!g_fb_dread, "and does not count as reading the attachment");
    id<MTLTexture> first = g_fb_use[0];
    blit_barrier(); readback(first, result, 0);
    R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth;   // the pass that draw opens
    fb_prepare(pr);
    CHECK(g_enc && g_fb_n == 1 && g_fb_use[0] == first && g_fb_dsnaps == copies + 1, "the next such draw reuses the copy without ending the pass");
    fbd_written(dtex);   // simulate that draw writing depth before the barrier (real draws call fbd_note_draw)
    tex_bar();
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 1 && g_fb_dsnaps == copies + 2, "a game barrier makes the next one take a fresh copy");
    R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); rp_end();   // that draw writes depth in the pass it opens: the next case starts in a clean one
    clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth; S.ds.dw = 0;
    fb_prepare(pr);
    CHECK(g_enc && g_fb_n == 0 && g_fb_dread && g_fb_dsnaps == copies + 2, "a draw that leaves depth alone reads the attachment directly");
    R.rt.depth = NULL; rp_end(); clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth; S.ds.dw = 1; g_fb_depth_m = 0;
    fb_prepare(pr);
    CHECK(g_enc && g_fb_n == 0 && g_fb_dsnaps == copies + 2, "with DM_NVN_FB_DEPTH=0 a draw that writes depth reads it directly, as before");
    g_fb_depth_m = 1; R.rt.depth = NULL; S.ds.dt = S.ds.dw = 0; S.tex[1][0] = 0; rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "depth copy submission completed without error");
    uint8_t want[4] = {10, 20, 30, 40}; pixels(result, 0, want, "the copy holds the attachment's content");
    mtl_tex_release(&output); mtl_tex_release(&depth);
    printf("depth copy: %s\n", before == failed ? "PASS" : "FAIL");
}
// A closed pass that wrote depth invalidates any cached depth snapshot without needing a barrier (Kirby #4115), while intra-pass reuse and unwritten passes keep the snapshot live.
static void depth_pass_write_invalidation_case(NvProg *pr) {
    int before = failed, tid = 656; NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = 0;
    NSError *err = nil;
    id<MTLLibrary> dl = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint i[[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0.25, 1.0); }\n" options:nil error:&err];
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [dl newFunctionWithName:@"v"];
    pd.depthAttachmentPixelFormat = MTLPixelFormatDepth32Float_Stencil8;
    pd.stencilAttachmentPixelFormat = MTLPixelFormatDepth32Float_Stencil8;
    id<MTLRenderPipelineState> zfill = dl ? [g_dev newRenderPipelineStateWithDescriptor:pd error:&err] : nil;
    MTLDepthStencilDescriptor *dd = [MTLDepthStencilDescriptor new];
    dd.depthCompareFunction = MTLCompareFunctionAlways; dd.depthWriteEnabled = YES;
    id<MTLDepthStencilState> zwrite = [g_dev newDepthStencilStateWithDescriptor:dd];
    CHECK(zfill != nil && zwrite != nil, "depth write pipeline compiles");
    if (!zfill || !zwrite) return;
    tex_t depth = {.magic=MAGIC('T','E','X',0), .serial=99928};
    depth.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_DEPTH32F_STENCIL8, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    id<MTLTexture> dt = [g_dev newTextureWithDescriptor:tex_desc(&depth, 0)];
    CHECK(dt != nil, "depth pass-write invalidation target allocates");
    if (!dt) return;
    res_add(dt); mtl_tex_init(&depth); serial_put(depth.serial, dt);
    mtl_reg_tex(tid, &depth, NULL);
    id<MTLBuffer> rb = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared];
    CHECK(rb != nil, "depth pass-write invalidation readback buffer allocates");
    if (!rb) { mtl_tex_release(&depth); return; }
    res_add(rb);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); tex_bar();
    R.has_rt = 1; R.rt.n = 0; R.rt.depth = &depth; S.tex[1][0] = tid; S.ds.dt = 1; S.ds.dw = 1;
    // Pass 0: seed depth with 0.75.
    R.clear_d = 1; R.cd = 0.75; CHECK(rp_begin() != nil, "Pass 0 depth clear opens"); rp_end();
    uint64_t copies = g_fb_dsnaps;
    // Pass 1: initial depth-sampling+writing draw snapshots 0.75, writes 0.25, reuses the snapshot intra-pass, then closes with NO barrier.
    fb_prepare(pr);
    id<MTLTexture> first = g_fb_n == 1 ? g_fb_use[0] : nil;
    CHECK(!g_enc && first != nil && g_fb_dsnaps == copies + 1, "Pass 1 draw 1 takes initial depth snapshot (0.75)");
    CHECK(rp_begin() != nil, "Pass 1 opens");
    udc_note_draw(pr, 0);
    fbd_draw_note(pr, MTLPrimitiveTypeTriangle, (MTLScissorRect){0, 0, 4, 4}, 0);
    enc_r_pso(g_enc, zfill); enc_r_dss(g_enc, zwrite); enc_r_viewport(g_enc, (MTLViewport){0, 0, 4, 4, 0, 1});
    enc_r_draw(g_enc, MTLPrimitiveTypeTriangle, 0, 3);
    fb_prepare(pr);
    CHECK(g_enc != nil && g_fb_n == 1 && g_fb_use[0] == first && g_fb_dsnaps == copies + 1, "Pass 1 draw 2 reuses depth snapshot while Pass 1 stays open");
    rp_end();
    // After Pass 1 closes with NO barrier, the next depth-sampling+writing draw must take a fresh snapshot holding 0.25 (not stale 0.75).
    fb_prepare(pr);
    id<MTLTexture> second = g_fb_n == 1 ? g_fb_use[0] : nil;
    CHECK(!g_enc && second != nil && g_fb_dsnaps == copies + 2, "closed depth-writing pass invalidates cached depth snapshot without a barrier");
    if (second) { blit_barrier(); enc_b_copy_texture_buffer_opt(blit(), second, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), rb, 0, 256, 1024, MTLBlitOptionDepthFromDepthStencil); }
    // An unwritten pass closing with NO barrier keeps snapshot #2 live.
    CHECK(rp_begin() != nil, "unwritten Pass 2 opens"); rp_end();
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 1 && g_fb_use[0] == second && g_fb_dsnaps == copies + 2, "closed unwritten depth pass does not invalidate snapshot #2");
    // Inside Pass 3 after a depth write, a read-only depth reader still reuses snapshot #2 with zero extra copies or pass splits.
    CHECK(rp_begin() != nil, "Pass 3 opens");
    id enc3 = g_enc;
    fb_ds_note_write(FB_DS_DEPTH); S.ds.dw = 0;
    fb_prepare(pr);
    CHECK(g_enc == enc3 && g_fb_n == 1 && g_fb_use[0] == second && g_fb_dsnaps == copies + 2, "read-only depth reader in Pass 3 reuses fresh snapshot #2 without splitting");
    rp_end();
    R.rt.depth = NULL; S.ds.dt = S.ds.dw = 0; S.tex[1][0] = 0;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "depth pass-write invalidation submission completed without error");
    int ok = second != nil;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) ok &= *(const float *)((const uint8_t *)rb.contents + y * 256 + x * 4) == 0.25f;
    CHECK(ok, "post-Pass-1 depth snapshot reads 0.25 written by Pass 1 instead of stale 0.75");
    mtl_tex_release(&depth);
    printf("depth pass-write invalidation: %s\n", before == failed ? "PASS" : "FAIL");
}
// Interleaved depth-writing and read-only depth-sampling draws separated only by ordering barriers (0x3) reuse the live depth snapshot instead of splitting the pass twice per read-only
// draw; a cache-invalidating barrier (0x10) or an unbarriered depth clear invalidates the snapshot so a read-only draw ends the pass and sees the newly written depth.
static void depth_readonly_reuse_case(NvProg *pr) {
    int before = failed; NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = 0;
    tex_t output, depth; target(&output, 99924); id<MTLTexture> dtex = target(&depth, 99925); mtl_reg_tex(653, &depth, NULL);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &output; S.tex[1][0] = 653; S.chmask.mask = 0xffffffffu; S.ds.dt = 1; S.ds.dw = 1;
    clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth;
    uint64_t copies = g_fb_dsnaps, dsplits = g_fb_dsplit, splits = g_fb_split;
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 1 && g_fb_dsnaps == copies + 1, "initial depth writer takes a live snapshot");
    id<MTLTexture> first = g_fb_use[0];
    // Open the pass that the depth writer renders into (depth written in this pass).
    R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth; fb_ds_note_write(FB_DS_DEPTH);
    uint64_t reuse0 = g_fb_dsnap_reuse;
    // Pure ordering barrier (0x3) does not invalidate the live depth snapshot.
    uint8_t bar_ops[64] = {0};
    { op_hdr h = {OP_BARRIER, 16}; int32_t bits = NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_FRAGMENTS_BIT;
      memcpy(bar_ops, &h, 8); memcpy(bar_ops + 8, &bits, 4); op_hdr end = {OP_END, 8}; memcpy(bar_ops + 16, &end, 8); mtl_exec(bar_ops); }
    S.ds.dw = 0;
    fb_prepare(pr);
    CHECK(g_enc && g_fb_n == 1 && g_fb_use[0] == first && !g_fb_dread && g_fb_dsnaps == copies + 1 && g_fb_dsnap_reuse == reuse0 + 1 && g_fb_dsplit == dsplits && g_fb_split == splits + 1,
          "read-only depth reader after a depth write reuses the live snapshot without splitting the pass");
    // A following depth writer stays in the same pass (no fb_ds_before_write split) and reuses the same snapshot.
    S.ds.dw = 1;
    fb_prepare(pr);
    CHECK(g_enc && g_fb_n == 1 && g_fb_use[0] == first && g_fb_dsnaps == copies + 1 && g_fb_dsnap_reuse == reuse0 + 2 && g_fb_split == splits + 1,
          "following depth writer stays in the same pass and reuses the live snapshot");
    // A cache-invalidating barrier (0x10) makes the snapshot stale: the next read-only draw splits the pass.
    { op_hdr h = {OP_BARRIER, 16}; int32_t bits = NVN_BARRIER_INVALIDATE_TEXTURE_BIT;
      memcpy(bar_ops, &h, 8); memcpy(bar_ops + 8, &bits, 4); op_hdr end = {OP_END, 8}; memcpy(bar_ops + 16, &end, 8); mtl_exec(bar_ops); }
    S.ds.dw = 0;
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 0 && g_fb_dread && g_fb_dsplit == dsplits + 1,
          "after a cache-invalidating barrier, a read-only depth reader ends the pass instead of reusing the stale snapshot");
    // An unbarriered depth clear invalidates the live snapshot so a later read-only draw splits rather than reading pre-clear data.
    R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth; S.ds.dw = 1; fbd_written(dtex);
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 1 && g_fb_dsnaps == copies + 2, "fresh depth writer takes a new live snapshot");
    { uint8_t clr_ops[64] = {0}; op_hdr h = {OP_CLEAR_DS, 8 + sizeof(p_clear_ds)}; p_clear_ds cd = {.depth = 1.0f, .depth_mask = 1};
      memcpy(clr_ops, &h, 8); memcpy(clr_ops + 8, &cd, sizeof cd); op_hdr end = {OP_END, 8}; memcpy(clr_ops + h.size, &end, 8); mtl_exec(clr_ops); }
    R.clear_d = 0; R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth; fb_ds_note_write(FB_DS_DEPTH); S.ds.dw = 0;
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 0 && g_fb_dsplit == dsplits + 2,
          "an unbarriered depth clear invalidates the live snapshot");
    // Repeated read-after-write ping-pong at the same barrier (with non-sampling depth writers in between) promotes on the second split to a live snapshot so later draws stay in one pass.
    tex_bar(); g_fb_pass = UINT64_MAX;
    R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth; S.ds.dw = 1; S.tex[1][0] = 0; g_args_gen[1]++;
    fb_prepare(pr); fbd_written(dtex);   // non-sampling depth writer
    S.ds.dw = 0; S.tex[1][0] = 653; g_args_gen[1]++;
    fb_prepare(pr);   // split #1 at this barrier: no live snapshot yet, reads directly
    CHECK(!g_enc && g_fb_n == 0 && g_fb_dread && g_fb_dsplit == dsplits + 3 && g_fb_dsnaps == copies + 2,
          "first read-after-write split at a barrier still reads directly without copying");
    g_fb_pass = UINT64_MAX;
    R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth; S.ds.dw = 1; S.tex[1][0] = 0; g_args_gen[1]++;
    fb_prepare(pr); fbd_written(dtex);   // non-sampling depth writer in next pass (same barrier, no 0x10)
    S.ds.dw = 0; S.tex[1][0] = 653; g_args_gen[1]++;
    fb_prepare(pr);   // split #2 at same barrier: promotes to a live snapshot
    CHECK(!g_enc && g_fb_n == 1 && !g_fb_dread && g_fb_dsnaps == copies + 3,
          "second read-after-write split at the same barrier promotes to a live depth snapshot");
    id<MTLTexture> promoted = g_fb_use[0];
    g_fb_pass = UINT64_MAX;
    R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth;
    S.ds.dw = 1; S.tex[1][0] = 0; g_args_gen[1]++;
    fb_prepare(pr);   // subsequent non-sampling depth writer stays in the open pass
    CHECK(g_enc && !g_fb_dread, "non-sampling depth writer stays in the same pass after promotion");
    S.ds.dw = 0; S.tex[1][0] = 653; g_args_gen[1]++;
    fb_prepare(pr);   // subsequent depth reader reuses the promoted snapshot with zero splits
    CHECK(g_enc && g_fb_n == 1 && g_fb_use[0] == promoted && !g_fb_dread && g_fb_dsnaps == copies + 3,
          "subsequent depth reader reuses the promoted snapshot with zero pass splits");
    R.rt.depth = NULL; S.ds.dt = S.ds.dw = 0; S.tex[1][0] = 0; rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "read-only depth reuse submission completed without error");
    mtl_tex_release(&output); mtl_tex_release(&depth);
    printf("depth read-only live reuse: %s\n", before == failed ? "PASS" : "FAIL");
}
// A draw that samples the depth attachment after an earlier draw of its pass wrote depth, and writes none itself, ends the pass first (Red Dead Redemption's cloud fog); one that samples
// it first in its pass leaves the pass open, and a later draw that writes depth then ends it (g_fb_dread)
static void depth_rebind(NvProg *pr) {
    uint8_t ops[1024]={0}; size_t off=0; p_set_rt targets[2]={{0},R.rt};
    for (int i=0;i<2;i++) { op_hdr h={OP_SET_RT,8+sizeof(p_set_rt)}; memcpy(ops+off,&h,8); memcpy(ops+off+8,&targets[i],sizeof(p_set_rt)); off+=h.size; }
    op_hdr end={OP_END,8}; memcpy(ops+off,&end,8); mtl_exec(ops);
    CHECK(g_enc && g_rp.rt_merged,"empty unbind/rebind preserves the open depth-feedback pass");
    g_samples_fb_left=1; CHECK(!draw_samples_rt(pr),"continued-pass guard hands exact depth reads to the depth feedback rule"); g_samples_fb_left=0;
}
static void depth_binding(int texu, int tid) { if (texu) g_ubo_words[0]=(uint32_t)tid; else S.tex[1][0]=(uint64_t)tid; }
static void depth_after_write_case(NvProg *pr, int texu) {
    int before = failed; NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = 0;
    tex_t output, depth; target(&output, 99940); target(&depth, 99941); mtl_reg_tex(654, &depth, NULL);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &output; S.chmask.mask = 0xffffffffu;
    clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth;
    uint64_t splits = g_fb_dsplit;
    fs->rf.bindless=texu; fs->rf.b[0].kind=texu ? NVN_RB_TEXU : NVN_RB_TEX;
    if (texu) { fs->rf.b[0].reg=2; S.ubo[1][2]=(p_bind_buf){.addr=(uint64_t)(uintptr_t)g_ubo_words,.size=16}; }
    S.ds.dt = S.ds.dw = 1; depth_binding(texu,0);
    fb_prepare(pr);
    CHECK(g_enc && g_fb_dwrote && !g_fb_dread, "a draw that writes depth and samples nothing leaves the pass open");
    S.ds.dw = 0; depth_binding(texu,654); depth_rebind(pr);
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 0 && g_fb_dsplit == splits + 1, "a draw that samples the depth an earlier draw of its pass wrote ends the pass first");
    R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth;   // the pass that draw opens
    fb_prepare(pr);
    CHECK(g_enc && g_fb_dread && g_fb_dsplit == splits + 1, "one that samples it first in its pass reads it there");
    S.ds.dw = 1; depth_binding(texu,0); depth_rebind(pr);
    fb_prepare(pr);
    CHECK(!g_enc, "and a later draw that writes depth ends that pass");
    g_fb_pass=UINT64_MAX; R.rt.depth=NULL; clear(MTLClearColorMake(0,0,0,1)); R.rt.depth=&depth; S.ds.dw=0; depth_binding(texu,654); fb_prepare(pr);
    S.ds.st=1; S.ds.zpass_f=NVN_STENCIL_OP_REPLACE; S.st_wmask[0]=255; depth_binding(texu,0); depth_rebind(pr); fb_prepare(pr);
    CHECK(!g_enc,"a stencil writer after a depth read still ends the continued pass"); S.ds.st=0;
    g_fb_pass=UINT64_MAX; R.rt.depth = NULL; clear(MTLClearColorMake(0, 0, 0, 1)); R.rt.depth = &depth; g_fb_depth_m = 0;
    fb_prepare(pr); S.ds.dw = 0; depth_binding(texu,654);
    fb_prepare(pr);
    CHECK(g_enc && g_fb_dsplit == splits + 1, "with DM_NVN_FB_DEPTH=0 it reads it in the pass, as before");
    g_fb_depth_m = 1; R.rt.depth = NULL; S.ds.dt = S.ds.dw = 0; depth_binding(texu,0); rp_end();
    fs->rf.bindless=0; fs->rf.b[0].kind=NVN_RB_TEX; fs->rf.b[0].reg=0;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "that submission completed without error");
    mtl_tex_release(&output); mtl_tex_release(&depth);
    printf("depth after a write: %s\n", before == failed ? "PASS" : "FAIL");
}
// The copy of an actual private Depth32Float attachment, or a Depth32Float_Stencil8 one (Octopath Traveler II's), cleared through the production render pass, in a pass with a colour
// attachment and in a depth-only one: the stand-in above checks the rule, not a depth format, its store or its copy (the colour pass's case from akratch's review of PR #1917).
// pending: the attachment holds 0.75 from an earlier pass, and the clear to 0.375 still waits to be the load action of the pass the draw opens (no pass is open): the copy lands it first
static void real_depth_snap_case(NvProg *pr, int colour_pass, int stencil, int pending) {
    int before = failed; NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = 0;
    tex_t colour, depth;
    if (colour_pass) target(&colour, 99930);
    depth = (tex_t){.magic=MAGIC('T','E','X',0), .serial=99931 + (uint64_t)colour_pass + 2 * (uint64_t)stencil};
    depth.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=stencil ? NVN_FORMAT_DEPTH32F_STENCIL8 : NVN_FORMAT_DEPTH32F, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    id<MTLTexture> dt = [g_dev newTextureWithDescriptor:tex_desc(&depth, 0)];
    CHECK(dt != nil, "real depth attachment allocates");
    if (!dt) { if (colour_pass) mtl_tex_release(&colour); return; }
    res_add(dt); mtl_tex_init(&depth); serial_put(depth.serial, dt);
    mtl_reg_tex(655, &depth, NULL);
    id<MTLBuffer> result = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared];
    CHECK(result != nil, "the readback buffer allocates");
    if (!result) { mtl_tex_release(&depth); if (colour_pass) mtl_tex_release(&colour); return; }
    res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = colour_pass; if (colour_pass) R.rt.color[0] = &colour; R.rt.depth = &depth;
    S.ds.dt = S.ds.dw = 1; S.tex[1][0] = 655;
    if (pending) { R.clear_d = 1; R.cd = 0.75; CHECK(rp_begin() != nil, "the earlier clearing pass opens"); rp_end(); }
    R.clear_d = 1; R.cd = 0.375;
    if (pending) CHECK(!g_enc, "no pass is open: the clear waits for the draw's pass");
    else if (colour_pass) clear(MTLClearColorMake(0, 0, 0, 1)); else CHECK(rp_begin() != nil, "production depth-only render pass opens");
    uint64_t copies = g_fb_dsnaps;
    if (colour_pass && !pending) depth_rebind(pr);
    fb_prepare(pr);
    id<MTLTexture> snap = g_fb_n == 1 ? g_fb_use[0] : nil;
    CHECK(!g_enc && snap && snap != dt && snap.pixelFormat == dt.pixelFormat && g_fb_dsnaps == copies + 1,
          colour_pass ? "real depth feedback substitutes a snapshot in the attachment's format" : "in a depth-only pass too");
    if (snap) { blit_barrier(); enc_b_copy_texture_buffer_opt(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), result, 0, 256, 1024, stencil ? MTLBlitOptionDepthFromDepthStencil : MTLBlitOptionNone); }
    R.rt.depth = NULL; S.ds.dt = S.ds.dw = 0; S.tex[1][0] = 0;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "real depth copy and readback complete under Metal validation");
    int valid = snap != nil;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) valid &= *(const float *)((const uint8_t *)result.contents + y * 256 + x * 4) == 0.375f;
    CHECK(valid, pending ? "every real depth sample holds the clear that was still waiting, not the earlier content" : "every real depth sample holds the attachment's clear");
    if (colour_pass) mtl_tex_release(&colour);
    mtl_tex_release(&depth);
    printf("real depth copy (%s, %s%s): %s\n", stencil ? "Depth32Float_Stencil8" : "Depth32Float", colour_pass ? "colour pass" : "depth-only pass", pending ? ", clear waiting" : "", before == failed ? "PASS" : "FAIL");
}
// A 2D depth attachment sampled through a texture2d_array<float> slot (Link's Awakening's grass-particle shadow caster c84eaa287598c61e_b) snapshots into a cached 1-slice 2D-array
// view and reuses it across draws without per-draw fb_ds_before_write pass splits. Also covers: dual 2D + 2D-array bindings of the same depth attachment in one draw, a 1-slice
// 2D-array depth attachment sampled as 2D, and an unbridgeable cube/3D slot (replaced by a zero dummy in encode_args) which must not trigger depth feedback or pass splits.
static void depth_array_snap_case(id<MTLLibrary> lib) {
    int before = failed;
    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs;
    fs->stage = 1; strcpy(fs->key, "c84eaa287598c61e"); fs->fn = [lib newFunctionWithName:@"fd2a"];
    fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len = fs->ae.encodedLength;
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=15, .aid=0, .dtt=MTLTextureType2DArray};
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [lib newFunctionWithName:@"v"]; pd.fragmentFunction = fs->fn;
    pd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    NSError *error = nil; id<MTLRenderPipelineState> pipe = [g_dev newRenderPipelineStateWithDescriptor:pd error:&error];
    CHECK(pipe != nil, "2D-array depth sampling pipeline compiles"); if (!pipe) return;
    tex_t output, depth = {.magic=MAGIC('T','E','X',0), .serial=99970};
    id<MTLTexture> dst = target(&output, 99971);
    depth.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_DEPTH32F_STENCIL8, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    id<MTLTexture> dt = [g_dev newTextureWithDescriptor:tex_desc(&depth, 0)];
    CHECK(dt != nil, "Depth32Float_Stencil8 attachment allocates"); if (!dt) { mtl_tex_release(&output); return; }
    res_add(dt); mtl_tex_init(&depth); serial_put(depth.serial, dt);
    mtl_reg_tex(658, &depth, NULL);
    id<MTLBuffer> result = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared]; res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 0; R.rt.depth = &depth;
    S.ds.dt = S.ds.dw = 1; S.tex[1][15] = 658;
    // Clear depth to 0.5 in a depth-only shadow pass, then draw twice with the 2D-array depth sampler.
    R.clear_d = 1; R.cd = 0.5; CHECK(rp_begin() != nil, "depth-only shadow pass opens");
    uint64_t copies = g_fb_dsnaps, splits = g_fb_split;
    fb_prepare(pr);
    id<MTLTexture> view1 = g_fb_n == 1 ? g_fb_use[0] : nil;
    CHECK(!g_enc && g_fb_n == 1 && view1 && view1.textureType == MTLTextureType2DArray && view1.arrayLength == 1 && !g_fb_dread && g_fb_dsnaps == copies + 1 && g_fb_split == splits + 1,
          "2D depth attachment sampled as 2D array takes a single 2D-array snapshot view and leaves g_fb_dread clear");
    // Overwrite the real depth target to 0.25 in the reopened shadow pass, then issue a second depth-writing draw: it must reuse the cached view without splitting.
    R.clear_d = 0; CHECK(rp_begin() != nil, "shadow pass reopens after initial snapshot");
    id enc1 = g_enc;
    fb_prepare(pr);
    CHECK(g_enc == enc1 && g_fb_n == 1 && g_fb_use[0] == view1 && !g_fb_dread && g_fb_dsnaps == copies + 1 && g_fb_split == splits + 1,
          "second depth-writing draw reuses the cached 2D-array snapshot view with zero pass splits");
    // A barrier that invalidates shader caches alone (0x20) keeps texture-sampled snapshots (both depth-only and colour passes), ends shader-image snapshots (sh_cache=1),
    // and never resurrects a snapshot invalidated by fb_snap_invalidate (~0ull); a texture-cache barrier (0x10) ends all of them.
    {
        uint64_t bar0 = g_fb_bar, tbar0 = g_fb_tex_bar; exec_barrier(NVN_BARRIER_INVALIDATE_SHADER_BIT); fb_prepare(pr);
        CHECK(g_fb_bar == bar0 + 1 && g_fb_tex_bar == tbar0 && g_enc == enc1 && g_fb_n == 1 && g_fb_use[0] == view1 && g_fb_dsnaps == copies + 1,
              "a shader-cache barrier (0x20) keeps the depth snapshot and the pass");
        fb_cache_t *live = NULL; for (int i = 0; i < FB_CACHE_MAX; i++) if (g_fbc[i].ser == depth.serial && fb_live(&g_fbc[i], 0)) live = &g_fbc[i];
        R.rt.n = 1; CHECK(live && fb_live(live, 0), "the same barrier keeps texture-sampled snapshots in a pass with colour too"); R.rt.n = 0;
        CHECK(live && !fb_live(live, 1), "the same barrier ends shader-image snapshots (sh_cache=1)");
        uint64_t bar1 = g_fb_bar, tbar1 = g_fb_tex_bar;
        exec_barrier(NVN_BARRIER_INVALIDATE_TEXTURE_BIT);
        CHECK(g_fb_bar == bar1 + 1 && g_fb_tex_bar == tbar1 + 1 && live && !fb_live(live, 0), "a texture-cache barrier (0x10) ends it");
        g_fb_bar = bar1; g_fb_tex_bar = tbar1;
        // Invalidated snapshots (~0ull) must never be treated as live after a 0x20 barrier or when g_fb_bar == 0.
        uint64_t save_bar = live ? live->bar : 0, save_tbar = live ? live->tbar : 0;
        fb_snap_invalidate(depth.serial);
        CHECK(live && !fb_live(live, 0) && !fb_live(live, 1), "fb_snap_invalidate stays dead after a 0x20 barrier");
        exec_barrier(NVN_BARRIER_INVALIDATE_SHADER_BIT);
        CHECK(live && !fb_live(live, 0) && !fb_live(live, 1), "fb_snap_invalidate stays dead across a subsequent 0x20 barrier");
        g_fb_bar = 0; g_fb_tex_bar = 0;
        CHECK(live && !fb_live(live, 0) && !fb_live(live, 1), "fb_snap_invalidate stays dead when g_fb_bar == 0");
        g_fb_bar = bar1; g_fb_tex_bar = tbar1;
        if (live) { live->bar = save_bar; live->tbar = save_tbar; }
    }
    rp_end();
    // Overwrite real depth to 0.25, then sample through encode_args with g_fb_seq active to verify the GPU reads the 0.5 snapshot via texture2d_array.
    R.clear_d = 1; R.cd = 0.25; CHECK(rp_begin() != nil, "overwrite pass opens"); rp_end();
    R.rt.n = 1; R.rt.color[0] = &output; R.rt.depth = NULL;
    sample(fs, pipe);
    uint64_t bound = *(uint64_t *)((uint8_t *)fs->ab_buf.contents + fs->ab_off);
    CHECK(bound == view1.gpuResourceID._impl, "encode_args binds the 2D-array snapshot resource ID");
    readback(dst, result, 0);
    // Same draw binding the same depth texture to both a 2D slot and a 2D-array slot gets distinct typed views from one copy.
    R.rt.n = 0; R.rt.color[0] = NULL; R.rt.depth = &depth;
    fs->rf.nb = 2;
    fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=15, .aid=0, .dtt=MTLTextureType2DArray};
    fs->rf.b[1] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=14, .aid=1, .dtt=MTLTextureType2D};
    fs->lists_nb = 0;
    S.tex[1][14] = 658; S.tex[1][15] = 658;
    tex_bar();
    CHECK(rp_begin() != nil, "dual-slot depth pass opens");
    fb_prepare(pr);
    CHECK(!g_enc && g_fb_n == 2 && !g_fb_dread && g_fb_dsnaps == copies + 2 &&
          g_fb_use[0].textureType == MTLTextureType2DArray && g_fb_use[1].textureType == MTLTextureType2D,
          "same draw sampling depth as both 2D array and 2D gets matching typed views from one snapshot");
    // Unbridgeable mismatch (2D depth bound to a cube or 3D slot): encode_args binds a zero dummy, so fb_depth_rule must neither snapshot nor split.
    fs->rf.nb = 1;
    fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=13, .aid=0, .dtt=MTLTextureTypeCube};
    fs->lists_nb = 0;
    S.tex[1][13] = 658; S.tex[1][14] = 0; S.tex[1][15] = 0;
    CHECK(rp_begin() != nil, "cube-mismatch pass opens");
    id enc_cube = g_enc;
    uint64_t snaps_before = g_fb_dsnaps, splits_before = g_fb_split;
    fb_prepare(pr);
    CHECK(g_enc == enc_cube && g_fb_n == 0 && !g_fb_dread && g_fb_dsnaps == snaps_before && g_fb_split == splits_before,
          "2D depth in a cube slot (dummy-replaced) triggers neither snapshot nor g_fb_dread");
    fb_prepare(pr);
    CHECK(g_enc == enc_cube && g_fb_n == 0 && !g_fb_dread && g_fb_split == splits_before,
          "subsequent depth-writing draw stays in the same pass with no fb_ds_before_write split");
    rp_end();
    // 1-slice 2D-array depth attachment sampled as 2D.
    tex_t depth_arr = {.magic=MAGIC('T','E','X',0), .serial=99972};
    depth_arr.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D_ARRAY, .format=NVN_FORMAT_DEPTH32F, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    id<MTLTexture> dta = [g_dev newTextureWithDescriptor:tex_desc(&depth_arr, 0)];
    CHECK(dta != nil, "1-slice 2D-array Depth32Float attachment allocates");
    if (dta) {
        res_add(dta); mtl_tex_init(&depth_arr); serial_put(depth_arr.serial, dta);
        mtl_reg_tex(659, &depth_arr, NULL);
        R.rt.depth = &depth_arr;
        fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=15, .aid=0, .dtt=MTLTextureType2D};
        fs->lists_nb = 0;
        S.tex[1][13] = 0; S.tex[1][15] = 659;
        R.clear_d = 1; R.cd = 0.75; CHECK(rp_begin() != nil, "1-slice array depth pass opens");
        fb_prepare(pr);
        CHECK(!g_enc && g_fb_n == 1 && g_fb_use[0].textureType == MTLTextureType2D && !g_fb_dread,
              "1-slice 2D-array depth attachment sampled as 2D snapshots into a 2D view");
        mtl_tex_release(&depth_arr);
    }
    R.rt.depth = NULL; S.ds.dt = S.ds.dw = 0; S.tex[1][13] = S.tex[1][14] = S.tex[1][15] = 0;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "2D-array depth snapshot submission completed under Metal validation");
    const uint8_t want[4] = {128, 0, 0, 255};
    int ok = 1;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) {
        const uint8_t *px = (const uint8_t *)result.contents + y * 256 + x * 4;
        ok &= abs((int)px[0] - (int)want[0]) <= 1 && px[1] == 0 && px[2] == 0 && px[3] == 255;
    }
    CHECK(ok, "2D-array depth snapshot samples the pre-overwrite 0.5 depth value");
    mtl_tex_release(&depth); mtl_tex_release(&output);
    printf("depth 2D-array snapshot & mismatch: %s\n", before == failed ? "PASS" : "FAIL");
}
// A colour snapshot taken while the attachment's clear still waits to be the load action of the pass the draw opens holds the clear: the attachment holds (10, 20, 30, 40) from the CPU,
// the clear is red, and the draw writes the attachment it samples
static void pending_clear_case(NvProg *pr) {
    int before = failed; NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = 0;
    tex_t source; id<MTLTexture> st = target(&source, 99950); mtl_reg_tex(656, &source, NULL);
    uint8_t px[64]; for (int i = 0; i < 16; i++) { px[4 * i] = 10; px[4 * i + 1] = 20; px[4 * i + 2] = 30; px[4 * i + 3] = 40; }
    [st replaceRegion:MTLRegionMake2D(0, 0, 4, 4) mipmapLevel:0 withBytes:px bytesPerRow:16];
    id<MTLBuffer> result = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared]; res_add(result);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source; S.tex[1][0] = 656; S.chmask.mask = 0xffffffffu;
    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    uint64_t snaps = g_fb_count;
    fb_prepare(pr);
    id<MTLTexture> snap = g_fb_n == 1 ? g_fb_use[0] : nil;
    CHECK(!g_enc && snap && snap != st && g_fb_count == snaps + 1 && !R.clear_c[0], "a draw writing the attachment it samples takes a snapshot after the waiting clear lands");
    if (snap) { blit_barrier(); readback(snap, result, 0); }
    S.tex[1][0] = 0;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "pending clear submission completed without error");
    pixels(result, 0, (const uint8_t[]){255, 0, 0, 255}, "the snapshot holds the red clear, not the content before it");
    mtl_tex_release(&source);
    printf("snapshot after a waiting clear: %s\n", before == failed ? "PASS" : "FAIL");
}
// Bounded depth snapshots (DM_NVN_FB_DEPTH_RECT): tracks tile-aligned dirty rectangles across barriers, skips copies when nothing wrote depth, and falls back to whole copies on untracked writes.
static void depth_rect_case(NvProg *pr) {
    int before = failed; NvShader *fs = pr->sh[1]; fs->rf.b[0].reg = 0;
    tex_t depth = {.magic=MAGIC('T','E','X',0), .serial=99960};
    depth.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_DEPTH32F, .width=64, .height=64, .depth=1, .levels=1, .samples=1};
    tex_t depth_alias = depth; depth_alias.serial = 99961;
    tex_t src_depth = depth; src_depth.serial = 99962;
    id<MTLTexture> dt = [g_dev newTextureWithDescriptor:tex_desc(&depth, 0)];
    id<MTLTexture> sdt = [g_dev newTextureWithDescriptor:tex_desc(&src_depth, 0)];
    MTLTextureDescriptor *md = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatDepth32Float width:64 height:64 mipmapped:NO];
    md.textureType = MTLTextureType2DMultisample; md.sampleCount = 4; md.storageMode = MTLStorageModePrivate; md.usage = MTLTextureUsageRenderTarget;
    id<MTLTexture> msaa = [g_dev newTextureWithDescriptor:md];
    CHECK(dt && sdt && msaa, "bounded depth rect textures allocate");
    if (!dt || !sdt || !msaa) return;
    res_add(dt); res_add(sdt); res_add(msaa);
    mtl_tex_init(&depth); serial_put(depth.serial, dt);
    mtl_tex_init(&depth_alias); serial_put(depth_alias.serial, dt);
    mtl_tex_init(&src_depth); serial_put(src_depth.serial, sdt);
    mtl_reg_tex(657, &depth, NULL);
    const NSUInteger row = 64 * 4, img = row * 64;
    id<MTLBuffer> rb = [g_dev newBufferWithLength:img * 7 options:MTLResourceStorageModeShared];
    CHECK(rb != nil, "bounded depth rect readback buffer allocates");
    if (!rb) { mtl_tex_release(&depth); mtl_tex_release(&depth_alias); mtl_tex_release(&src_depth); return; }
    res_add(rb);
    int save_mode = g_fbd_mode, save_any = g_fbd_any;
    g_fbd_mode = 1;
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 0; R.rt.depth = &depth; S.ds.dt = S.ds.dw = 1; S.tex[1][0] = 657;
    // Initial full clear to 0.75 -> first snapshot must be a whole copy.
    R.clear_d = 1; R.cd = 0.75; CHECK(rp_begin() != nil, "initial depth pass opens"); rp_end();
    uint64_t whole0 = g_fbd_whole, rects0 = g_fbd_rects, none0 = g_fbd_none, bytes0 = g_fbd_bytes, dsnaps0 = g_fb_dsnaps;
    fb_prepare(pr);
    id<MTLTexture> snap = g_fb_n == 1 ? g_fb_use[0] : nil;
    CHECK(snap && snap != dt && g_fbd_whole == whole0 + 1 && g_fb_dsnaps == dsnaps0 + 1, "first bounded depth snapshot is a whole copy");
    if (snap) { blit_barrier(); enc_b_copy_texture_buffer(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(64, 64, 1), rb, 0, row, img); }
    // Barrier with no depth write since the snapshot -> skip copy and keep pass open.
    CHECK(rp_begin() != nil, "load depth pass opens");
    tex_bar();
    fb_prepare(pr);
    CHECK(g_enc != nil && g_fb_n == 1 && g_fb_use[0] == snap && g_fbd_none == none0 + 1 && g_fb_dsnaps == dsnaps0 + 1,
          "no depth write since snapshot skips copy and leaves pass open");
    rp_end();
    // Bounded write via scissored clear_ds_tri on [0,0,16,16) to 0.25 -> copies only that 16x16 tile.
    R.has_sc = 1; R.sc = (p_scissor){0, 0, 16, 16};
    p_clear_ds cd = {.depth = 0.25f, .depth_mask = 1};
    clear_ds_tri(&cd);
    uint64_t b1 = g_fbd_bytes;
    tex_bar();
    fb_prepare(pr);
    CHECK(!g_enc && g_fbd_rects == rects0 + 1 && g_fbd_bytes == b1 + 16 * 16 * 4, "single scissored write copies only its 16x16 tile");
    if (snap) { blit_barrier(); enc_b_copy_texture_buffer(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(64, 64, 1), rb, img, row, img); }
    // Overlapping [8,0,24,16) (snaps to [0,0,32,16)) and disjoint [48,48,64,64) -> merged into 2 disjoint tile-aligned rects.
    R.sc = (p_scissor){8, 0, 16, 16}; cd.depth = 0.125f; clear_ds_tri(&cd);
    R.sc = (p_scissor){48, 48, 16, 16}; cd.depth = 0.375f; clear_ds_tri(&cd);
    fb_cache_t *ent = NULL; for (int i = 0; i < FB_CACHE_MAX; i++) if (g_fbc[i].inc && g_fbc[i].ser == depth.serial) ent = &g_fbc[i];
    CHECK(ent && ent->nr == 2, "overlapping write snaps and merges cleanly while disjoint tile stays separate");
    uint64_t b2 = g_fbd_bytes;
    tex_bar();
    fb_prepare(pr);
    CHECK(!g_enc && g_fbd_rects == rects0 + 2 && g_fbd_bytes == b2 + (32 * 16 + 16 * 16) * 4, "disjoint tile-aligned rectangles copy only their union");
    if (snap) { blit_barrier(); enc_b_copy_texture_buffer(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(64, 64, 1), rb, img * 2, row, img); }
    // Aliased tex_t serial sharing the same MTLTexture writes [32,0,48,16) to 0.625 -> tracked via root MTLTexture.
    R.rt.depth = &depth_alias; R.sc = (p_scissor){32, 0, 16, 16}; cd.depth = 0.625f; clear_ds_tri(&cd);
    R.rt.depth = &depth; R.has_sc = 0;
    tex_bar();
    fb_prepare(pr);
    CHECK(!g_enc && g_fbd_rects == rects0 + 3, "aliased serial write into same MTLTexture is tracked");
    if (snap) { blit_barrier(); enc_b_copy_texture_buffer(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(64, 64, 1), rb, img * 3, row, img); }
    // Point primitive with small viewport [0,0,8,8] and full scissor [0,0,64,64] must bound by scissor, not viewport +/- 8.
    CHECK(rp_begin() != nil, "point primitive pass opens");
    S.has_vp = 1; S.vp[0][0] = 0; S.vp[0][1] = 0; S.vp[0][2] = 8; S.vp[0][3] = 8;
    fbd_draw_note(pr, MTLPrimitiveTypePoint, (MTLScissorRect){0, 0, 64, 64}, 0);
    CHECK(ent && ent->nr == 1 && ent->r[0][0] == 0 && ent->r[0][1] == 0 && ent->r[0][2] == 64 && ent->r[0][3] == 64,
          "point primitive ignores narrow viewport clamp and bounds by full scissor");
    S.has_vp = 0; if (ent) ent->nr = 0;
    // Unbounded draw (e.g. mesh-task) forces full-copy fallback.
    fbd_draw_note(pr, MTLPrimitiveTypeTriangle, (MTLScissorRect){0, 0, 16, 16}, 1);
    CHECK(ent && ent->dfull == 1, "unbounded draw marks snapshot entry for whole copy");
    rp_end();
    tex_bar();
    fb_prepare(pr);
    CHECK(g_fbd_whole == whole0 + 2, "unbounded draw falls back to whole copy");
    // MSAA resolveTexture via enc_r_begin writes dt -> must invalidate and copy whole (0.5).
    rp_end(); if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
    rp.depthAttachment.texture = msaa; rp.depthAttachment.resolveTexture = dt;
    rp.depthAttachment.loadAction = MTLLoadActionClear; rp.depthAttachment.clearDepth = 0.5;
    rp.depthAttachment.storeAction = MTLStoreActionMultisampleResolve;
    rp.depthAttachment.depthResolveFilter = MTLMultisampleDepthResolveFilterSample0;
    enc_r_end(enc_r_begin(rp));
    CHECK(ent && ent->dfull == 1, "MSAA resolveTexture into depth invalidates incremental snapshot");
    tex_bar();
    fb_prepare(pr);
    CHECK(g_fbd_whole == whole0 + 3, "MSAA resolve falls back to whole copy");
    if (snap) { blit_barrier(); enc_b_copy_texture_buffer(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(64, 64, 1), rb, img * 4, row, img); }
    // Blit into dt from sdt (0.875) -> must invalidate and copy whole.
    rp_end(); if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    MTL4RenderPassDescriptor *sp = [MTL4RenderPassDescriptor new];
    sp.depthAttachment.texture = sdt; sp.depthAttachment.loadAction = MTLLoadActionClear; sp.depthAttachment.clearDepth = 0.875; sp.depthAttachment.storeAction = MTLStoreActionStore;
    enc_r_end(enc_r_begin(sp));
    enc_b_copy_texture(blit(), sdt, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(64, 64, 1), dt, 0, 0, MTLOriginMake(0, 0, 0));
    CHECK(ent && ent->dfull == 1, "blit into depth texture invalidates incremental snapshot");
    tex_bar();
    fb_prepare(pr);
    CHECK(g_fbd_whole == whole0 + 4, "blit write falls back to whole copy");
    if (snap) { blit_barrier(); enc_b_copy_texture_buffer(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(64, 64, 1), rb, img * 5, row, img); }
    // Waiting clear (R.clear_d = 1, no pass open) -> must fall back to whole copy of 0.25.
    R.clear_d = 1; R.cd = 0.25;
    tex_bar();
    fb_prepare(pr);
    CHECK(g_fbd_whole == whole0 + 5 && !R.clear_d, "waiting depth clear falls back to whole copy");
    if (snap) { blit_barrier(); enc_b_copy_texture_buffer(blit(), snap, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(64, 64, 1), rb, img * 6, row, img); }
    // Switch off (DM_NVN_FB_DEPTH_RECT=0) takes ordinary whole copies and does not bump fbd counters.
    uint64_t fbd_snaps_before = g_fbd_snaps, dsnaps_before = g_fb_dsnaps;
    g_fbd_mode = 0; tex_bar();
    fb_prepare(pr);
    CHECK(g_fbd_snaps == fbd_snaps_before && g_fb_dsnaps == dsnaps_before + 1, "with DM_NVN_FB_DEPTH_RECT=0 whole copies run as before");
    R.rt.depth = NULL; S.ds.dt = S.ds.dw = 0; S.tex[1][0] = 0; rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "bounded depth rect submission completed under Metal validation");
    // Verify GPU readback pixels for all 7 snapshots.
    const uint8_t *base = rb.contents;
    int ok0 = 1, ok1 = 1, ok2 = 1, ok3 = 1, ok4 = 1, ok5 = 1, ok6 = 1;
    for (int y = 0; y < 64; y++) for (int x = 0; x < 64; x++) {
        size_t o = (size_t)y * row + (size_t)x * 4;
        float v0 = *(const float *)(base + o), v1 = *(const float *)(base + img + o), v2 = *(const float *)(base + img * 2 + o);
        float v3 = *(const float *)(base + img * 3 + o), v4 = *(const float *)(base + img * 4 + o), v5 = *(const float *)(base + img * 5 + o), v6 = *(const float *)(base + img * 6 + o);
        ok0 &= v0 == 0.75f;
        ok1 &= v1 == ((x < 16 && y < 16) ? 0.25f : 0.75f);
        float want2 = (x >= 8 && x < 24 && y < 16) ? 0.125f : (x < 8 && y < 16) ? 0.25f : (x >= 48 && y >= 48) ? 0.375f : 0.75f;
        ok2 &= v2 == want2;
        float want3 = (x >= 32 && x < 48 && y < 16) ? 0.625f : want2;
        ok3 &= v3 == want3;
        ok4 &= v4 == 0.5f;
        ok5 &= v5 == 0.875f;
        ok6 &= v6 == 0.25f;
    }
    CHECK(ok0, "readback 0: initial whole depth snapshot matches 0.75");
    CHECK(ok1, "readback 1: single 16x16 dirty tile updated to 0.25 while rest stayed 0.75");
    CHECK(ok2, "readback 2: merged overlapping tile + disjoint tile updated cleanly");
    CHECK(ok3, "readback 3: aliased serial tile write updated cleanly");
    CHECK(ok4, "readback 4: MSAA resolve fallback updated whole snapshot to 0.5");
    CHECK(ok5, "readback 5: blit fallback updated whole snapshot to 0.875");
    CHECK(ok6, "readback 6: waiting clear fallback updated whole snapshot to 0.25");
    (void)bytes0;
    g_fbd_mode = save_mode; g_fbd_any = save_any;
    mtl_tex_release(&depth); mtl_tex_release(&depth_alias); mtl_tex_release(&src_depth);
    printf("bounded depth rect snapshots: %s\n", before == failed ? "PASS" : "FAIL");
}
static void read_only_depth_case(void) {
    NvShader *fs = [NvShader new];
    fs->early_read_only = 1;
    const tex_t *saved_attachment = R.rt.depth;
    tex_t depth = {0};
    __typeof__(S.ds) saved_depth = S.ds;
    int saved_counting = g_vis_counting, saved_need = g_vis_need;
    S.ds.dt = 1; S.ds.dw = 0; S.ds.df = NVN_DEPTH_FUNC_LESS; S.ds.st = 0;
    g_vis_counting = 0; g_vis_need = 1;
    R.rt.depth = NULL;
    CHECK(!pso_early_read_only(fs), "no early rejection without a bound depth target");
    R.rt.depth = &depth;
    CHECK(pso_early_read_only(fs), "discard can test read-only depth early");
    S.ds.dw = 1;
    CHECK(!pso_early_read_only(fs), "discard must precede depth writes");
    S.ds.dw = 0; S.ds.st = 1;
    CHECK(!pso_early_read_only(fs), "discard must precede stencil tests and writes");
    S.ds.st = 0; S.ds.df = NVN_DEPTH_FUNC_ALWAYS;
    CHECK(!pso_early_read_only(fs), "always-pass depth cannot reject fragments");
    S.ds.df = NVN_DEPTH_FUNC_LESS; g_vis_counting = 1;
    CHECK(!pso_early_read_only(fs), "occlusion reports must exclude discarded fragments");
    g_vis_need = 0;
    CHECK(pso_early_read_only(fs), "an unobserved occlusion query permits early rejection");
    R.rt.depth = saved_attachment;
    S.ds = saved_depth;
    g_vis_counting = saved_counting;
    g_vis_need = saved_need;
}
static void probe_split_depth_case(id<MTLLibrary> lib) {
    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs;
    __typeof__(S.ds) saved_ds = S.ds;
    __typeof__(S.ms) saved_ms = S.ms;
    __typeof__(S.color) saved_color = S.color;
    __typeof__(g_pass) saved_pass = g_pass;
    const tex_t *saved_attachment = R.rt.depth;
    tex_t depth = {0};
    R.rt.depth = &depth;
    g_pass.hd = 1; g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm;
    S.ds.dt = 1; S.ds.dw = 1; S.ds.df = NVN_DEPTH_FUNC_LESS; S.ds.st = 0;
    S.ms.a2c = 0; S.color.alpha_func = NVN_ALPHA_FUNC_ALWAYS; S.color.logic_op = NVN_LOGIC_OP_COPY; S.color.blend_en = 0;
    fs->rf.pool = 1; fs->rf.tex_pool = 0;
    CHECK(!pm_depth_late(pr, 0), "sampler/image-only pool shader does not split");
    fs->rf.tex_pool = 1; fs->rf.early_z = 1; fs->has_alpha = 1; fs->has_logic = 1;
    CHECK(!pm_depth_late(pr, 0), "main0 with baked [[early_fragment_tests]] never splits even with has_alpha/has_logic");
    fs->rf.early_z = 0; fs->rf.writes_depth = 1;
    CHECK(!pm_depth_late(pr, 0), "shader writing custom [[depth(...)]] does not split");
    fs->rf.writes_depth = 0; fs->early_fn = [lib newFunctionWithName:@"f"]; fs->early_read_only = 0;
    CHECK(!pm_depth_late(pr, 0), "opaque early_fn shader does not split when alpha/logic/a2c are off");
    S.ms.a2c = 1;
    CHECK(pm_depth_late(pr, 0), "alpha-to-coverage disables early_fn so probe splits");
    S.ms.a2c = 0; S.color.alpha_func = NVN_ALPHA_FUNC_GREATER;
    CHECK(pm_depth_late(pr, 0), "active alpha test disables early_fn so probe splits");
    S.color.alpha_func = NVN_ALPHA_FUNC_ALWAYS; S.color.logic_op = NVN_LOGIC_OP_XOR;
    CHECK(pm_depth_late(pr, 0), "active logic op disables early_fn so probe splits");
    S.color.logic_op = NVN_LOGIC_OP_COPY;
    // Discarding pool shader (early_read_only = 1): OoT Lens wall writes depth -> must split.
    fs->early_read_only = 1;
    CHECK(pm_depth_late(pr, pso_early_read_only(fs)), "discarding depth-writing pool draw splits");
    // Read-only EQUAL redraw: uses early_fn when stencil/occlusion are off (no split), splits when stencil blocks early_fn.
    S.ds.dw = 0; S.ds.df = NVN_DEPTH_FUNC_EQUAL;
    CHECK(!pm_depth_late(pr, pso_early_read_only(fs)), "read-only EQUAL draw with early_fn active does not split");
    S.ds.st = 1;
    CHECK(pm_depth_late(pr, pso_early_read_only(fs)), "read-only EQUAL draw blocked from early_fn by stencil splits");
    // The Metal pass can retain depth after the game unbinds it.
    R.rt.depth = NULL;
    CHECK(!pm_depth_late(pr, 0), "a retained pass attachment alone does not split the probe");
    R.rt.depth = &depth;
    S.ds.df = NVN_DEPTH_FUNC_ALWAYS;
    CHECK(!pm_depth_late(pr, pso_early_read_only(fs)), "read-only ALWAYS depth draw does not split");
    S.ds.df = NVN_DEPTH_FUNC_LESS; S.ds.dw = 1; g_pass.hd = 0;
    CHECK(!pm_depth_late(pr, 0), "depthless render pass does not split");
    R.rt.depth = saved_attachment;
    S.ds = saved_ds; S.ms = saved_ms; S.color = saved_color; g_pass = saved_pass;
}
// A vertex stage that samples an attachment of its open pass (Tears of the Kingdom's Ultrahand pick: a point draw copies one texel of the target the pass has just drawn into a buffer) reads
// the texture, which gets the pass's results only when the pass ends: the pass ends first once it cleared or drew into the attachment, and stays open otherwise.
static void vertex_read_case(void) {
    const int tid = 663, tid_other = 664, tid_depth = 665;
    tex_t source, other, depth = {.magic=MAGIC('T','E','X',0), .serial=99953};
    target(&source, 99951); target(&other, 99952);
    depth.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_DEPTH32F, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    id<MTLTexture> dt = [g_dev newTextureWithDescriptor:tex_desc(&depth, 0)]; CHECK(dt != nil, "vertex read depth target allocates"); if (!dt) return;
    res_add(dt); mtl_tex_init(&depth); serial_put(depth.serial, dt);
    mtl_reg_tex(tid, &source, NULL); mtl_reg_tex(tid_other, &other, NULL); mtl_reg_tex(tid_depth, &depth, NULL);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &source;
    NvProg *vp = [NvProg new], *fp = [NvProg new], *plain = [NvProg new];
    NvShader *v = [NvShader new]; v->stage = 0; v->rf.nb = 1; v->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .dtt=MTLTextureType2D}; vp->sh[0] = v;
    NvShader *f = [NvShader new]; f->stage = 1; f->rf.nb = 1; f->rf.b[0] = v->rf.b[0]; fp->sh[1] = f;
    plain->sh[0] = [NvShader new];
    ad_prog_build(vp); ad_prog_build(fp); ad_prog_build(plain);
    CHECK((vp->ad_ltex & 0x1du) != 0 && (fp->ad_ltex & 0x1du) == 0 && (plain->ad_ltex & 0x1du) == 0, "only a pre-fragment texture slot is looked at");
    uint64_t n = g_vtx_split;
    S.tex[0][0] = tid;
    clear(MTLClearColorMake(1, 0, 0, 1)); vtx_feedback_split(vp);
    CHECK(!g_enc && g_vtx_split == n + 1, "a vertex read of an attachment the pass cleared ends the pass");
    CHECK(rp_begin() != nil, "the pass reopens"); vtx_feedback_split(vp);
    CHECK(g_enc && g_vtx_split == n + 1, "a read of an attachment the pass only loaded keeps it open");
    clr_note(0, 0, 0); vtx_feedback_split(vp);
    CHECK(!g_enc && g_vtx_split == n + 2, "a vertex read of an attachment an earlier draw wrote ends the pass");
    // The read is the pass's first draw: the clear waits for the pass it would open. A new texture under the target read (1, 1, 0, 1) here, an invalid object pointer to the game.
    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 0); vtx_feedback_split(vp);
    CHECK(!g_enc && !R.clear_c[0] && g_vtx_split == n + 3, "a clear waiting for the reading draw's pass gets its own pass first");
    vtx_feedback_split(vp); CHECK(!g_enc && g_vtx_split == n + 3, "and only one");
    S.tex[0][0] = tid_other; clear(MTLClearColorMake(1, 0, 0, 1)); vtx_feedback_split(vp);
    CHECK(g_enc && g_vtx_split == n + 3, "a vertex read of another texture keeps the pass open");
    rp_end();
    R.rt.depth = &depth; S.tex[0][0] = tid_depth;
    CHECK(rp_begin() != nil, "a pass with a loaded depth target opens"); vtx_feedback_split(vp);
    CHECK(g_enc && g_vtx_split == n + 3, "a vertex read of a loaded depth attachment keeps the pass open");
    clr_note(-1, 1, 0); vtx_feedback_split(vp);
    CHECK(!g_enc && g_vtx_split == n + 4, "a vertex read of a depth attachment the pass wrote ends the pass");
    R.clear_d = 1; R.cd = 0.5; CHECK(rp_begin() != nil, "a depth clearing pass opens"); vtx_feedback_split(vp);
    CHECK(!g_enc && g_vtx_split == n + 5, "and one it cleared");
    R.rt.depth = NULL; S.tex[0][0] = tid;
    // Native task / mesh and lean geometry draws come with a stand-in raster program that names none of their own stages.
    const struct { int stage; const char *what; } own[] = {{3, "a task stage"}, {4, "a mesh stage"}, {2, "a lean geometry stage"}};
    for (int i = 0; i < 3; i++) {
        S.tex[0][0] = tid_other; S.tex[own[i].stage][0] = tid;
        g_mtk.on = i < 2; g_mtk.ts = i == 0 ? v : nil; g_mtk.ms = i == 1 ? v : nil; g_geo_mesh.on = i == 2; g_geo_mesh.lean = i == 2 ? v : nil;
        clear(MTLClearColorMake(1, 0, 0, 1)); vtx_feedback_split(plain);
        CHECK(!g_enc && g_vtx_split == n + 6 + (uint64_t)i, own[i].what);
        g_mtk.on = 0; g_mtk.ts = g_mtk.ms = nil; g_geo_mesh.on = 0; g_geo_mesh.lean = nil; S.tex[own[i].stage][0] = 0;
    }
    // A draw under rasterizer discard writes no attachment: neither path of fb_prepare records one.
    fp->sh[1]->rf.nb = 0; CHECK(rp_begin() != nil, "a loading pass opens"); S.rast_discard = 1;
    fb_prepare(fp); fb_prepare(fp); CHECK(g_enc && !(g_fb_wmask & 1), "a discarding draw records no colour write");
    S.rast_discard = 0; fb_prepare(fp); CHECK(g_fb_wmask & 1, "and the next rasterized one does");
    rp_end();
    // Pre-fragment depth self-feedback while writing depth (e.g. Pre-Z geometry culling):
    // fb_prepare snapshots the depth attachment once and reuses it across draws until a texture-cache barrier,
    // so vtx_feedback_split keeps the pass open while read-only pre-fragment reads still split.
    R.rt.n = 0; R.rt.depth = &depth; g_setrt_n++;
    S.tex[0][0] = tid_other; S.tex[2][0] = tid_depth;
    S.ds.dt = 1; S.ds.dw = 1;
    g_geo_mesh.on = 1; g_geo_mesh.lean = v;
    uint64_t ds0 = g_fb_dsnaps, vs0 = g_vtx_split, vgen0 = g_args_gen[0];
    fb_prepare(plain);
    CHECK(!g_enc && g_fb_n == 1 && (g_fb_stages & (1u << 2)) != 0 && g_fb_dsnaps == ds0 + 1, "pre-fragment depth writer takes one depth snapshot");
    CHECK(fb_snapshot_slot(2, dt, MTLTextureType2D) == 0 && fb_snapshot_slot(0, dt, MTLTextureType2D) < 0, "snapshot substitution is scoped to the sampling stage");
    CHECK(g_args_gen[0] == vgen0, "per-stage feedback rebind does not dirty unrelated stages");
    vtx_feedback_split(plain);
    CHECK(g_vtx_split == vs0, "substituted pre-fragment depth snapshot prevents vtx_feedback_split");
    CHECK(rp_begin() != nil, "depth-only pass opens after pre-fragment snapshot");
    id<MTLTexture> first_snap = g_fb_use[0];
    clr_note(-1, 1, 0);
    fb_prepare(plain);
    CHECK(g_enc != nil && g_fb_n == 1 && g_fb_use[0] == first_snap && g_fb_dsnaps == ds0 + 1, "next pre-fragment depth writer reuses live snapshot without ending the pass");
    vtx_feedback_split(plain);
    CHECK(g_enc != nil && g_vtx_split == vs0, "reused pre-fragment depth snapshot keeps pass open across vtx_feedback_split");
    fbd_written(dt);   // simulate depth write before barrier (real draws call fbd_draw_note)
    g_fb_tex_bar++;
    fb_prepare(plain);
    CHECK(!g_enc && g_fb_n == 1 && g_fb_dsnaps == ds0 + 2, "texture-cache barrier refreshes pre-fragment depth snapshot");
    CHECK(rp_begin() != nil, "pass reopens after barriered pre-fragment depth snapshot");
    clr_note(-1, 1, 0);
    S.ds.dw = 0;
    fb_prepare(plain);
    CHECK(g_enc != nil && g_fb_n == 0 && g_fb_dsnaps == ds0 + 2, "read-only pre-fragment depth draw takes no writer snapshot");
    vtx_feedback_split(plain);
    CHECK(!g_enc && g_vtx_split == vs0 + 1, "read-only pre-fragment depth draw still splits after a pass write");
    g_geo_mesh.on = 0; g_geo_mesh.lean = nil; S.tex[2][0] = 0; S.ds.dt = 0;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "vertex read submission completed");
    mtl_tex_release(&source); mtl_tex_release(&other); mtl_tex_release(&depth);
}
// Only a view that includes the level and layer being drawn is feedback: a mip chain built by a vertex stage from the level above keeps its pass.
static void vertex_read_view_case(void) {
    tex_t t = {.magic=MAGIC('T','E','X',0), .serial=99954};
    t.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D_ARRAY, .format=NVN_FORMAT_RGBA8, .width=8, .height=8, .depth=4, .levels=2, .samples=1};
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:tex_desc(&t, 0)]; CHECK(mt != nil, "vertex read array target allocates"); if (!mt) return;
    res_add(mt); mtl_tex_init(&t); serial_put(t.serial, mt);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    NvProg *vp = [NvProg new]; vp->sh[0] = [NvShader new]; vp->sh[0]->rf.nb = 1; vp->sh[0]->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .dtt=MTLTextureType2DArray};
    const struct { int ala, ana, lv, nl, la, na, split; const char *what; } c[] = {
        {1, 1, 0, 1, 1, 1, 0, "the level above the attached one keeps the pass"}, {1, 1, 1, 1, 0, 1, 0, "another layer keeps the pass"},
        {0, 2, 1, 1, 2, 1, 0, "a layer past a multi-layer attachment view keeps the pass"},
        {1, 1, 1, 1, 1, 1, 1, "the attached level and layer end it"}, {1, 1, 0, 2, 0, 2, 1, "a view of everything ends it"}};
    for (int i = 0; i < 5; i++) {
        view_t v = {.set_levels=1, .set_layers=1, .base_level=(uint8_t)c[i].lv, .nlevels=(uint8_t)c[i].nl, .min_layer=(uint16_t)c[i].la, .nlayers=(uint16_t)c[i].na};
        mtl_reg_tex(670 + i, &t, &v); S.tex[0][0] = 670 + i;
        memset(&R, 0, sizeof R); g_setrt_n++; R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &t; R.rt.has_cview[0] = 1;
        R.rt.cview[0] = (view_t){.set_levels=1, .set_layers=1, .base_level=1, .nlevels=1, .min_layer=(uint16_t)c[i].ala, .nlayers=(uint16_t)c[i].ana};
        uint64_t n = g_vtx_split; clear(MTLClearColorMake(1, 0, 0, 1)); vtx_feedback_split(vp);
        CHECK(g_vtx_split - n == (uint64_t)c[i].split && (g_enc == nil) == c[i].split, c[i].what);
        if (g_enc) rp_end();
    }
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "vertex read view submission completed");
    mtl_tex_release(&t);
}
// The whole path, through the commands a game records: a point draw's vertex shader copies a texel of its pass's target to a buffer the CPU reads.
static uint8_t *g_vr_cmd; static size_t g_vr_used;
static void vr_op(unsigned op, const void *p, size_t n) {
    op_hdr h = {op, (uint32_t)((8 + n + 7) & ~7ull)}; memcpy(g_vr_cmd + g_vr_used, &h, 8); if (n) memcpy(g_vr_cmd + g_vr_used + 8, p, n); g_vr_used += h.size;
}
static void vr_clear(float r, float g, float b, int mask) { p_clear_color c = {.rgba={r, g, b, 1}, .mask=mask}; vr_op(OP_CLEAR_COLOR, &c, sizeof c); }
static void vr_draw(prog_t *p, int prim, int count) {
    p_bind_program bp = {.prog=p, .stages=3}; vr_op(OP_BIND_PROGRAM, &bp, sizeof bp);
    p_draw d = {.prim=prim, .count=count, .instances=1}; vr_op(OP_DRAW, &d, sizeof d);
}
static void vertex_read_draw_case(void) {
    void *memory = NULL; if (posix_memalign(&memory, getpagesize(), 65536)) abort(); memset(memory, 0, 65536); mtl_pool_add(memory, 65536);
    g_vr_cmd = memory; g_vr_used = 0; float *out = (float *)((uint8_t *)memory + 32768);
    NSError *e = nil; id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct A { texture2d<float> t [[id(0)]]; device float4 *o [[id(1)]]; };\n"
        "vertex float4 tri(uint i[[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        "fragment float4 red() { return float4(1, 0, 0, 1); }\n"
        "struct V { float4 p [[position]]; float s [[point_size]]; };\n"
        "vertex V rd(constant A &a [[buffer(0)]]) { a.o[0] = a.t.read(uint2(1, 1)); return {float4(0, 0, 0, 1), 1.0}; }\n"
        "fragment void none() {}\n" options:nil error:&e];
    CHECK(lib != nil, "vertex read shaders compile"); if (!lib) { fprintf(stderr, "%s\n", e.localizedDescription.UTF8String); return; }
    static prog_t wp = {.serial=99956}, rp = {.serial=99957}; NvProg *w = [NvProg new], *r = [NvProg new];
    w->sh[0] = [NvShader new]; w->sh[0]->fn = [lib newFunctionWithName:@"tri"];
    w->sh[1] = [NvShader new]; w->sh[1]->fn = [lib newFunctionWithName:@"red"]; w->sh[1]->stage = 1;
    r->sh[0] = [NvShader new]; r->sh[0]->fn = [lib newFunctionWithName:@"rd"]; r->sh[0]->ae = [r->sh[0]->fn newArgumentEncoderWithBufferIndex:0]; r->sh[0]->arg_len = r->sh[0]->ae.encodedLength;
    r->sh[0]->rf.nb = 2; r->sh[0]->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .dtt=MTLTextureType2D}; r->sh[0]->rf.b[1] = (nvn_rbind){.kind=NVN_RB_SBUFP, .rw=1, .aid=1};
    r->sh[1] = [NvShader new]; r->sh[1]->fn = [lib newFunctionWithName:@"none"]; r->sh[1]->stage = 1; r->sh[1]->rf.color_known = 1;
    serial_put(wp.serial, w); serial_put(rp.serial, r);
    tex_t t; target(&t, 99955); mtl_reg_tex(680, &t, NULL); state_reset(); memset(&R, 0, sizeof R);
    const struct { int first, then_red, mask, no_fb; float want[3]; const char *what; } c[] = {   // first: a full clear (blue); mask: then a partial green clear
        {1, 0, 0, 0, {0, 0, 1}, "a vertex shader reads the clear its own draw would have opened the pass with"},
        {1, 1, 0, 0, {1, 0, 0}, "a vertex shader reads what an earlier draw of the pass wrote"},
        {0, 0, 2, 0, {1, 1, 0}, "a vertex shader reads a partial clear drawn into a loaded pass"},
        {0, 1, 0, 1, {1, 0, 0}, "a vertex shader reads a draw write even with DM_NVN_FB_SNAP=0"}};
    for (int i = 0; i < 4; i++) {
        int saved_fb = g_fb_mode; if (c[i].no_fb) g_fb_mode = 0;
        p_set_rt rt = {.n=1}; rt.color[0] = &t; vr_op(OP_SET_RT, &rt, sizeof rt);
        p_bind_buf buf = {.stage=0, .index=0, .addr=(uint64_t)out, .size=256}; vr_op(OP_BIND_SSBO, &buf, sizeof buf);
        if (c[i].first) vr_clear(0, 0, 1, 15);
        if (c[i].then_red) vr_draw(&wp, NVN_DRAW_PRIMITIVE_TRIANGLES, 3);
        if (c[i].mask) vr_clear(0, 1, 0, c[i].mask);
        vr_draw(&rp, 0, 1); vr_draw(&rp, 0, 1); vr_op(OP_END, NULL, 0);
        out[0] = out[1] = out[2] = -1; uint64_t n = g_vtx_split;
        mtl_sub_begin(); S.tex[0][0] = 680; mtl_exec(g_vr_cmd); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "vertex read draw submission completed"); g_vr_used = 0;
        g_fb_mode = saved_fb;
        CHECK(out[0] == c[i].want[0] && out[1] == c[i].want[1] && out[2] == c[i].want[2], c[i].what);
        CHECK(g_vtx_split == n + 1, "one split serves both reads");
        if (out[0] != c[i].want[0] || out[1] != c[i].want[1] || g_vtx_split != n + 1) fprintf(stderr, "  case %d read %g,%g,%g splits %llu\n", i, out[0], out[1], out[2], (unsigned long long)(g_vtx_split - n));
    }
    mtl_tex_release(&t);
}
// Aliased NVNtexture serials over the same {pool, off} and root MTLTexture (own_alias, sRGB/linear twins, mip-prefix views):
// depth/stencil slot and TEXU feedback, color snapshot + cross-alias invalidation, pre-fragment vertex split, and non-matching separate backing at the same {pool, off}.
static void aliased_feedback_case(id<MTLLibrary> lib) {
    int before = failed;
    static pool_t pool;
    tex_t colour; target(&colour, 99820);
    tex_t depth_att = {.magic=MAGIC('T','E','X',0), .serial=99821, .pool=&pool, .off=0x1000};
    depth_att.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_DEPTH32F_STENCIL8, .width=16, .height=16, .depth=1, .levels=1, .samples=1};
    id<MTLTexture> dt = [g_dev newTextureWithDescriptor:tex_desc(&depth_att, 0)];
    CHECK(dt != nil, "aliased depth/stencil attachment allocates"); if (!dt) return;
    res_add(dt); mtl_tex_init(&depth_att); serial_put(depth_att.serial, dt);
    tex_t depth_alias = depth_att; depth_alias.serial = 99822;
    mtl_tex_init(&depth_alias); serial_put(depth_alias.serial, dt);
    tex_t depth_other = depth_att; depth_other.serial = 99823;
    id<MTLTexture> dt_other = [g_dev newTextureWithDescriptor:tex_desc(&depth_other, 0)];
    CHECK(dt_other != nil, "separate depth allocation at same pool+off allocates"); if (!dt_other) return;
    res_add(dt_other); mtl_tex_init(&depth_other); serial_put(depth_other.serial, dt_other);

    const view_t stencil_v = {.set_dsmode=1, .dsmode=NVN_TEXTURE_DEPTH_STENCIL_MODE_STENCIL};
    mtl_reg_tex(720, &depth_alias, NULL);
    mtl_reg_tex(721, &depth_alias, &stencil_v);
    mtl_reg_tex(722, &depth_other, NULL);

    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs;
    fs->stage = 1; strcpy(fs->key, "a11a5ed000000001");
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2D};

    id<MTLBuffer> readback = [g_dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];
    CHECK(readback != nil, "aliased feedback readback buffer allocates"); if (!readback) return;
    res_add(readback);

    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    for (int i = 0; i < FB_CACHE_MAX; i++) g_fbc[i] = (fb_cache_t){0}; g_fbc_use = 0;
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour; R.rt.depth = &depth_att;
    S.ds.dt = 1; S.ds.dw = 1;

    // 1. Same {pool, off} but separate Metal allocation: must NOT trigger a depth snapshot.
    S.tex[1][0] = 722; args_dirty(1);
    clear(MTLClearColorMake(0, 0, 0, 1));
    fb_prepare(pr);
    CHECK(g_fb_n == 0 && g_enc != nil, "separate allocation at same pool+off takes no depth snapshot");
    rp_end();

    // 2. Dual-serial depth attachment (ser=99821) + depth view alias (ser=99822) with dw=1: must land clear and snapshot.
    R.clear_d = 1; R.cd = 0.25;
    S.tex[1][0] = 720; args_dirty(1);
    uint64_t dsnaps0 = g_fb_dsnaps;
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_use[0] && g_fb_use[0] != dt && g_fb_dsnaps == dsnaps0 + 1,
          "aliased depth view snapshots attachment when writing depth");
    if (g_fb_n == 1 && g_fb_use[0]) {
        blit_barrier();
        enc_b_copy_texture_buffer_opt(blit(), g_fb_use[0], 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(16, 16, 1),
            readback, 0, 256, 4096, MTLBlitOptionDepthFromDepthStencil);
    }

    // 3. Stencil-only view on aliased serial (tid=721): depth-only write must not snapshot stencil, stencil write must.
    S.tex[1][0] = 721; args_dirty(1);
    S.ds.dt = 1; S.ds.dw = 1; S.ds.st = 0;
    clear(MTLClearColorMake(0, 0, 0, 1));
    fb_prepare(pr);
    CHECK(g_fb_n == 0 && g_enc != nil, "aliased stencil-only view ignores depth-only write");
    S.ds.dw = 0; S.ds.st = 1; S.st_wmask[0] = 0xff; S.ds.zpass_f = NVN_STENCIL_OP_REPLACE;
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_fb_use[0] && g_fb_use[0].pixelFormat == MTLPixelFormatX32_Stencil8,
          "aliased stencil-only view snapshots as X32_Stencil8 when writing stencil");
    S.ds.st = 0; S.st_wmask[0] = 0; S.ds.zpass_f = NVN_STENCIL_OP_KEEP;

    // 4. Cross-alias invalidation: invalidating via alias serial (99822) forces a fresh copy for attachment (99821).
    S.tex[1][0] = 720; args_dirty(1); S.ds.dt = 1; S.ds.dw = 1;
    uint64_t dsnaps1 = g_fb_dsnaps;
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_fb_dsnaps == dsnaps1, "subsequent aliased depth draw reuses live snapshot");
    fbd_written(dt);   // simulate depth write before invalidation (real draws call fbd_draw_note)
    fb_snap_invalidate(depth_alias.serial);
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_fb_dsnaps == dsnaps1 + 1, "invalidating by alias serial invalidates live depth snapshot");

    // 5. Uniform-buffer handle (TEXU) pointing to aliased depth serial marks direct depth read and splits on write.
    NvProg *upr = [NvProg new]; NvShader *ufs = [NvShader new]; upr->sh[1] = ufs;
    ufs->stage = 1; strcpy(ufs->key, "a11a5ed000000002");
    ufs->rf.bindless = 1; ufs->rf.nb = 1;
    ufs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEXU, .reg=0, .off=0, .dtt=MTLTextureType2D};
    g_ubo_words[0] = 720; g_ubo_words[1] = 0;
    S.ubo[1][0] = (p_bind_buf){.addr=(uint64_t)g_ubo_words, .size=64};
    args_dirty(1); S.ds.dt = 1; S.ds.dw = 0;
    clear(MTLClearColorMake(0, 0, 0, 1));
    fb_prepare(upr);
    CHECK((g_fb_dread & FB_DS_DEPTH) != 0 && !(g_fb_dread & FB_DS_STENCIL), "aliased TEXU depth handle marks depth read only");
    S.ds.dw = 1;
    fb_prepare(upr);
    CHECK(g_enc == nil, "later depth write splits pass after aliased TEXU depth read");

    // 6. Dual-serial color feedback with sRGB twin view + cross-alias invalidation.
    tex_t col_att = {.magic=MAGIC('T','E','X',0), .serial=99824, .pool=&pool, .off=0x4000};
    col_att.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_RGBA8, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    id<MTLTexture> ct = [g_dev newTextureWithDescriptor:tex_desc(&col_att, 0)];
    CHECK(ct != nil, "aliased color attachment allocates"); if (!ct) return;
    res_add(ct); mtl_tex_init(&col_att); serial_put(col_att.serial, ct);
    id<MTLTexture> ct_srgb = [ct newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
    CHECK(ct_srgb != nil, "sRGB twin view allocates"); if (!ct_srgb) return;
    res_add(ct_srgb);
    tex_t col_alias = col_att; col_alias.serial = 99825; col_alias.d.format = NVN_FORMAT_RGBA8_SRGB;
    mtl_tex_init(&col_alias); serial_put(col_alias.serial, ct_srgb);
    mtl_reg_tex(723, &col_alias, NULL);

    R.rt.color[0] = &col_att; R.rt.depth = NULL; g_setrt_n++;
    S.tex[1][0] = 723; args_dirty(1); S.chmask.mask = 0xf;
    uint64_t csnaps0 = g_fb_count;
    clear(MTLClearColorMake(1, 0, 0, 1));
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && g_fb_use[0] && g_fb_use[0].pixelFormat == MTLPixelFormatRGBA8Unorm_sRGB && g_fb_count == csnaps0 + 1,
          "sRGB twin alias snapshots color attachment with sRGB view");
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_fb_count == csnaps0 + 1, "subsequent draw reuses sRGB twin snapshot");
    fb_snap_invalidate(col_alias.serial);
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && g_fb_count == csnaps0 + 2, "invalidating by sRGB twin alias serial forces fresh color snapshot");

    // 7. Dual-serial pre-fragment (vertex) feedback split.
    NvProg *vp = [NvProg new]; vp->sh[0] = [NvShader new];
    vp->sh[0]->rf.nb = 1; vp->sh[0]->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .dtt=MTLTextureType2D};
    R.rt.color[0] = &colour; R.rt.depth = &depth_att; g_setrt_n++;
    S.tex[0][0] = 722; args_dirty(0);
    clear(MTLClearColorMake(0, 0, 0, 1)); g_rp.att_wrote |= FB_DS_DEPTH;
    uint64_t vs0 = g_vtx_split;
    vtx_feedback_split(vp);
    CHECK(g_enc != nil && g_vtx_split == vs0, "vertex read of separate allocation at same pool+off keeps pass open");
    S.tex[0][0] = 720; args_dirty(0);
    vtx_feedback_split(vp);
    CHECK(g_enc == nil && g_vtx_split == vs0 + 1, "vertex read of aliased depth serial ends open pass");

    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "aliased feedback submission completed");
    CHECK(!mtl_last_commit_error(), "aliased feedback submission has no error");
    float d0 = *(const float *)readback.contents;
    CHECK(fabsf(d0 - 0.25f) < 1e-4f, "aliased depth snapshot holds cleared depth 0.25");
    printf("aliased-backing feedback: %s\n", before == failed ? "PASS" : "FAIL");
    mtl_tex_release(&colour); mtl_tex_release(&depth_att); mtl_tex_release(&depth_alias);
    mtl_tex_release(&depth_other); mtl_tex_release(&col_att); mtl_tex_release(&col_alias);
    (void)lib;
}
// Layered render target feedback: a fragment read of layer 1 while layers 0..1 are attached must be detected as feedback
// (flushing a pending direct clear and snapshotting layer 1), including for a 1-slice 2D-array view, and an unlanded
// pending depth clear must flush on a direct TEXU depth read even when the draw also writes depth.
static void layered_attachment_feedback_case(id<MTLLibrary> lib) {
    int before = failed;
    tex_t arr = {.magic=MAGIC('T','E','X',0), .serial=99835};
    arr.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D_ARRAY, .format=NVN_FORMAT_RGBA8, .width=4, .height=4, .depth=2, .levels=1, .samples=1};
    MTLTextureDescriptor *ad = tex_desc(&arr, 0); ad.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:ad];
    CHECK(mt != nil && mt.arrayLength == 2, "layered feedback 2-layer target allocates");
    if (!mt) return;
    res_add(mt); mtl_tex_init(&arr); serial_put(arr.serial, mt);

    const int tid_2d_l1 = 730, tid_arr1_l1 = 731;
    view_t v2d_l1 = {.set_target=1, .target=NVN_TEXTURE_TARGET_2D, .set_layers=1, .min_layer=1, .nlayers=1};
    view_t varr1_l1 = {.set_target=1, .target=NVN_TEXTURE_TARGET_2D_ARRAY, .set_layers=1, .min_layer=1, .nlayers=1};
    mtl_reg_tex(tid_2d_l1, &arr, &v2d_l1);
    mtl_reg_tex(tid_arr1_l1, &arr, &varr1_l1);

    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs;
    fs->stage = 1; strcpy(fs->key, "1a7e2fb000000001");
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2D};
    fs->rf.color_known = 1; fs->rf.color_mask = 1;

    id<MTLBuffer> out = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared]; res_add(out);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    for (int i = 0; i < FB_CACHE_MAX; i++) g_fbc[i] = (fb_cache_t){0}; g_fbc_use = 0;

    // Seed both layers green.
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &arr;
    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 1, 0, 1);
    rp_flush();

    // Direct (non-lazy) red clear on layers 0..1, then fragment shader reads layer 1 via 2D view.
    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1);
    S.chmask.mask = 0xfu; S.tex[1][0] = tid_2d_l1; args_dirty(1);
    fb_prepare(pr);
    CHECK(g_fb_n == 1 && !g_enc && !R.clear_c[0] && g_fb_use[0] != nil,
          "layered attachment feedback detects layer 1 read and flushes direct clear");
    if (g_fb_n == 1 && g_fb_use[0]) readback(g_fb_use[0], out, 0);

    // 1-slice 2DArray view of layer 1 also snapshots cleanly (no RED_ONCE(80) skip).
    NvProg *pr_a = [NvProg new]; NvShader *fs_a = [NvShader new]; pr_a->sh[1] = fs_a;
    fs_a->stage = 1; strcpy(fs_a->key, "1a7e2fb000000002");
    fs_a->rf.nb = 1; fs_a->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .reg=0, .aid=0, .dtt=MTLTextureType2DArray};
    fs_a->rf.color_known = 1; fs_a->rf.color_mask = 1;
    tex_bar();
    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1);
    S.tex[1][0] = tid_arr1_l1; args_dirty(1);
    fb_prepare(pr_a);
    CHECK(g_fb_n == 1 && !g_enc && !R.clear_c[0] && g_fb_use[0] && g_fb_use[0].textureType == MTLTextureType2DArray,
          "1-slice 2DArray view of layer 1 flushes pending clear and takes 2DArray snapshot");
    if (g_fb_n == 1 && g_fb_use[0]) {
        blit_barrier();
        enc_b_copy_texture_buffer(blit(), g_fb_use[0], 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(4, 4, 1), out, 1024, 256, 1024);
    }

    // Unlanded R.clear_d + direct TEXU depth read while writing depth (dsw != 0) must flush R.clear_d.
    tex_t dtex = {.magic=MAGIC('T','E','X',0), .serial=99836};
    dtex.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_DEPTH32F, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    MTLTextureDescriptor *dd = tex_desc(&dtex, 0); dd.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> dt = [g_dev newTextureWithDescriptor:dd];
    CHECK(dt != nil, "direct TEXU depth clear target allocates");
    if (dt) {
        res_add(dt); mtl_tex_init(&dtex); serial_put(dtex.serial, dt);
        const int tid_d = 732;
        mtl_reg_tex(tid_d, &dtex, NULL);
        NvProg *upr = [NvProg new]; NvShader *ufs = [NvShader new]; upr->sh[1] = ufs;
        ufs->stage = 1; strcpy(ufs->key, "1a7e2fb000000003");
        ufs->rf.bindless = 1; ufs->rf.nb = 1;
        ufs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEXU, .reg=0, .off=0, .dtt=MTLTextureType2D};
        g_ubo_words[0] = (uint32_t)tid_d; g_ubo_words[1] = 0;
        S.ubo[1][0] = (p_bind_buf){.addr=(uint64_t)(uintptr_t)g_ubo_words, .size=64};
        R.rt.n = 0; R.rt.depth = &dtex; R.clear_d = 1; R.cd = 0.25; g_setrt_n++;
        S.ds.dt = 1; S.ds.dw = 1; args_dirty(1);
        fb_prepare(upr);
        CHECK(!g_enc && !R.clear_d, "unlanded R.clear_d flushes on direct TEXU depth read even when dsw != 0");
    }

    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "layered feedback submission completed");
    CHECK(!mtl_last_commit_error(), "layered feedback submission has no error");
    pixels(out, 0, (const uint8_t[]){255, 0, 0, 255}, "layer 1 snapshot holds flushed red clear (not stale green)");
    pixels(out, 1024, (const uint8_t[]){0, 0, 255, 255}, "1-slice 2DArray layer 1 snapshot holds flushed blue clear");
    printf("layered attachment feedback: %s\n", before == failed ? "PASS" : "FAIL");
    mtl_tex_release(&arr);
    if (dt) mtl_tex_release(&dtex);
    (void)lib;
}
// Direct pending clears and open-pass writes after 4 mip-chain reads (and past FB_SUB_MAX) must never be skipped.
static void sub_overflow_flush_case(void) {
    int before = failed;
    tex_t mips[4], tgt;
    id<MTLTexture> mmt[4] = {nil}, tmt;
    for (int i = 0; i < 4; i++) {
        mips[i] = (tex_t){.magic = MAGIC('T','E','X',0), .serial = 99970ull + (uint64_t)i,
            .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 2, .samples = 1}};
        MTLTextureDescriptor *md = tex_desc(&mips[i], 0); md.storageMode = MTLStorageModeShared;
        mmt[i] = [g_dev newTextureWithDescriptor:md];
        CHECK(mmt[i] != nil, "mip-chain target created");
        if (!mmt[i]) return;
        res_add(mmt[i]); mtl_tex_init(&mips[i]); serial_put(mips[i].serial, mmt[i]);
        mtl_reg_tex(780 + i, &mips[i], NULL);
    }
    tmt = target_format(&tgt, 99974, NVN_FORMAT_RGBA8, 1);
    const int tid_tgt = 784;
    mtl_reg_tex(tid_tgt, &tgt, NULL);
    const uint8_t swz_r[4] = {NVN_TEXTURE_SWIZZLE_R, NVN_TEXTURE_SWIZZLE_G, NVN_TEXTURE_SWIZZLE_B, NVN_TEXTURE_SWIZZLE_A};
    for (int i = 0; i < FB_SUB_MAX; i++) {
        view_t sv = {.set_swizzle = 1, .swz = {swz_r[i >> 2], NVN_TEXTURE_SWIZZLE_G, NVN_TEXTURE_SWIZZLE_B, NVN_TEXTURE_SWIZZLE_A}};
        mtl_reg_tex(790 + i, &mips[i & 3], &sv);
    }
    id<MTLBuffer> out = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared]; res_add(out);
    for (int i = 0; i < FB_CACHE_MAX; i++) g_fbc[i] = (fb_cache_t){0}; g_fbc_use = 0;
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();

    // 1. Seed tgt green, then set direct pending red clear on color[4] with 4 mip-chain reads ahead of it:
    //    all 5 substitutions fit in FB_SUB_MAX and the 5th snapshots red (not stale green).
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &tgt;
    clear(MTLClearColorMake(0, 1, 0, 1)); rp_end();
    R.rt.n = 5;
    for (int i = 0; i < 4; i++) {
        R.rt.color[i] = &mips[i]; R.rt.has_cview[i] = 1;
        R.rt.cview[i] = (view_t){.set_levels = 1, .base_level = 1, .nlevels = 1};
        S.tex[1][i] = 780ull + (uint64_t)i;
    }
    R.rt.color[4] = &tgt; R.rt.has_cview[4] = 0;
    S.tex[1][4] = (uint64_t)tid_tgt;
    R.clear_c[4] = 1; R.cc[4] = MTLClearColorMake(1, 0, 0, 1); g_setrt_n++;
    NvProg *pr5 = [NvProg new]; NvShader *fs5 = [NvShader new]; pr5->sh[1] = fs5;
    fs5->stage = 1; strcpy(fs5->key, "fb50000000000001");
    fs5->rf.nb = 5; fs5->rf.color_known = 1; fs5->rf.color_mask = 0x1fu;
    for (int i = 0; i < 5; i++) fs5->rf.b[i] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = (uint16_t)i, .aid = (uint16_t)i, .dtt = MTLTextureType2D};
    fb_prepare(pr5);
    CHECK(g_fb_n == 5 && !g_enc && !R.clear_c[4] && g_fb_src[4] == tmt && g_fb_use[4] != nil,
          "5th color binding after 4 mip-chain reads flushes direct pending clear and takes snapshot");
    if (g_fb_n == 5 && g_fb_use[4]) readback(g_fb_use[4], out, 0);

    // 2. Overflow past FB_SUB_MAX (16 distinct mip views + 17th binding reading direct-cleared color[4]):
    //    must still flush R.clear_c[4], record g_fb_rmask for read-only slot 4, and avoid caching g_fbsc.
    R.rt.n = 1; R.rt.color[0] = &tgt; R.rt.has_cview[0] = 0;
    clear(MTLClearColorMake(0, 1, 0, 1)); rp_end();
    R.rt.n = 5;
    for (int i = 0; i < 4; i++) {
        R.rt.color[i] = &mips[i]; R.rt.has_cview[i] = 1;
        R.rt.cview[i] = (view_t){.set_levels = 1, .base_level = 1, .nlevels = 1};
    }
    R.rt.color[4] = &tgt; R.rt.has_cview[4] = 0;
    for (int i = 0; i < FB_SUB_MAX; i++) S.tex[1][i] = 790ull + (uint64_t)i;
    S.tex[1][FB_SUB_MAX] = (uint64_t)tid_tgt;
    R.clear_c[4] = 1; R.cc[4] = MTLClearColorMake(0, 0, 1, 1); g_setrt_n++;
    NvProg *pr17 = [NvProg new]; NvShader *fs17 = [NvShader new]; pr17->sh[1] = fs17;
    fs17->stage = 1; strcpy(fs17->key, "fb17000000000002");
    fs17->rf.nb = FB_SUB_MAX + 1; fs17->rf.color_known = 1; fs17->rf.color_mask = 0x0fu;   // read-only color[4]
    for (int i = 0; i <= FB_SUB_MAX; i++) fs17->rf.b[i] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = (uint16_t)i, .aid = (uint16_t)i, .dtt = MTLTextureType2D};
    fb_prepare(pr17);
    CHECK(g_fb_n == FB_SUB_MAX && !g_enc && !R.clear_c[4] && (g_fb_rmask & (1u << 4)) != 0 && g_fbsc.fs == NULL,
          "overflow past FB_SUB_MAX still flushes direct pending clear, marks g_fb_rmask, and does not cache g_fbsc");
    readback(tmt, out, 1024);

    // 3. Open pass with earlier writes to color[4] + FB_SUB_MAX mip views + read-only 17th binding must end the pass.
    CHECK(rp_begin() != nil, "open pass for FB_SUB_MAX overflow write test");
    fb_pass_sync(); g_fb_wmask |= 1u << 4;
    fb_prepare(pr17);
    CHECK(!g_enc && (g_fb_rmask & (1u << 4)) != 0, "overflow past FB_SUB_MAX ends open pass that wrote color[4]");

    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "sub_overflow_flush_case submission completes");
    pixels(out, 0, (const uint8_t[]){255, 0, 0, 255}, "5th binding snapshot holds flushed red clear");
    pixels(out, 1024, (const uint8_t[]){0, 0, 255, 255}, "overflow past FB_SUB_MAX flushes blue clear to DRAM");
    printf("feedback substitution overflow flush: %s\n", before == failed ? "PASS" : "FAIL");
    for (int i = 0; i < 4; i++) mtl_tex_release(&mips[i]);
    mtl_tex_release(&tgt);
}
int main(int argc, char **argv) { @autoreleasepool {
    setenv("DM_NVN_GPU_TS", "segment", 1);
    mtl_init(); NSError *error = nil;
    read_only_depth_case();
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint i[[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        "struct A {texture2d<float, access::read> source[[id(0)]];};\n"
        "fragment float4 f(float4 p[[position]], constant A&a[[buffer(0)]]) {return a.source.read(uint2(p.xy));}\n"
        "struct I {texture2d<uint, access::read> source[[id(0)]];};\n"
        "fragment float4 mask(float4 p[[position]], constant I&a[[buffer(0)]]) {uint v = a.source.read(uint2(p.xy)).x; return float4(v==17u, v==29u, 0, 1);}\n"
        "struct AM {texture2d<float> source[[id(0)]];};\n"
        "fragment float4 fm1(constant AM&a[[buffer(0)]]) {constexpr sampler s(coord::normalized,filter::linear,mip_filter::linear); return a.source.sample(s,float2(.5),level(1));}\n"
        "fragment float4 fm2(constant AM&a[[buffer(0)]]) {constexpr sampler s(coord::normalized,filter::linear,mip_filter::linear); return a.source.sample(s,float2(.5),level(2));}\n"
        "struct AMP {texture2d<float> source[[id(0)]]; sampler filter[[id(1)]];};\n"
        "fragment float4 fmp(constant AMP&a[[buffer(0)]]) {return a.source.sample(a.filter,float2(.5),level(2));}\n"
        "struct AMA {texture2d_array<float> source[[id(0)]];};\n"
        "fragment float4 fma2(constant AMA&a[[buffer(0)]]) {constexpr sampler s(coord::normalized,filter::linear,mip_filter::linear); return a.source.sample(s,float2(.5),1,level(2));}\n"
        "fragment float4 fd2a(constant AMA&a[[buffer(0)]]) {constexpr sampler s(coord::normalized,filter::nearest); float d = a.source.sample(s,float2(.5),0).x; return float4(d,0,0,1);}\n"
        "struct AMC {texturecube<float> source[[id(0)]];};\n"
        "fragment float4 fmc2(constant AMC&a[[buffer(0)]]) {constexpr sampler s(coord::normalized,filter::linear,mip_filter::linear); return a.source.sample(s,float3(0,0,1),level(2));}\n"
        options:nil error:&error];
    CHECK(lib != nil, "synthetic shader compiles");
    if (!lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 1; }
    probe_split_depth_case(lib);
    NvProg *pr = [NvProg new]; NvShader *fs = [NvShader new]; pr->sh[1] = fs;
    fs->stage = 1; strcpy(fs->key, "0123456789abcdef"); fs->fn = [lib newFunctionWithName:@"f"];
    fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len = fs->ae.encodedLength;
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .aid=0, .dtt=MTLTextureType2D};
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = [lib newFunctionWithName:@"v"]; d.fragmentFunction = fs->fn;
    d.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    id<MTLRenderPipelineState> pipeline = [g_dev newRenderPipelineStateWithDescriptor:d error:&error];
    CHECK(pipeline != nil, "synthetic render pipeline compiles");
    if (!pipeline) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 1; }
    if (posix_memalign((void **)&g_ubo_words, getpagesize(), getpagesize())) abort(); memset(g_ubo_words, 0, getpagesize()); mtl_pool_add(g_ubo_words, getpagesize());
    const int slots[] = {0, 128, 255};
    for (int i = 0; i < 3; i++) slot_case(pr, pipeline, slots[i], i);
    reuse_case(pr);
    pass_write_invalidation_case(pr, pipeline);
    depth_snap_case(pr);
    depth_pass_write_invalidation_case(pr);
    depth_readonly_reuse_case(pr);
    depth_rect_case(pr);
    depth_after_write_case(pr,0); depth_after_write_case(pr,1);
    for (int pending = 0; pending < 2; pending++) for (int stencil = 0; stencil < 2; stencil++) { real_depth_snap_case(pr, 1, stencil, pending); real_depth_snap_case(pr, 0, stencil, pending); }
    depth_array_snap_case(lib);
    pending_clear_case(pr);
    shape_case();
    same_draw_case(0); same_draw_case(1);
    mip_chain_case(pr);
    mip_pixels_case(lib);
    base_level_case(lib, 0, 1, 0, 0); base_level_case(lib, 1, 2, 1, 0); base_level_case(lib, 0, 2, 2, 1); base_level_case(lib, 0, 2, 3, 2);
    // A texture named by one handle in a uniform buffer (FINAL FANTASY XII THE ZODIAC AGE's limit-break echo): before fb_prepare took TEXU bindings, the draw read the attachment itself
    fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEXU, .aid=0, .dtt=MTLTextureType2D}; slot_case(pr, pipeline, 2, 4);
    fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_TEX, .aid=0, .dtt=MTLTextureType2D};
    fs->fn = [lib newFunctionWithName:@"mask"];
    fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len = fs->ae.encodedLength;
    fs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_IMG, .aid=0, .dtt=MTLTextureType2D, .dpf=NVN_DPF_UINT};
    d.fragmentFunction = fs->fn;
    pipeline = [g_dev newRenderPipelineStateWithDescriptor:d error:&error];
    CHECK(pipeline != nil, "integer image pipeline compiles");
    if (pipeline) slot_case(pr, pipeline, 3, 3);
    image_view_case(pr);
    swizzle_case();
    int_tile_case();
    if (argc == 2) { tile_case(argv[1]); fpos_case(argv[1]); tiled_case(argv[1]); om_case(argv[1]); }
    pool_depth_case();
    reuse_tables_case();
    pool_depth_snapshot_case();
    cut_boundary_case();
    report_value_bracket_case();
    merge_case();
    pass_split_queued_case();
    vertex_read_case();
    vertex_read_view_case();
    vertex_read_draw_case();
    aliased_feedback_case(lib);
    layered_attachment_feedback_case(lib);
    sub_overflow_flush_case();
    printf("feedback snapshot: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
